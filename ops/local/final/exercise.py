"""KEL-235. Run on an isolated migrated fixture with billing/gate.sql loaded."""
from contextlib import ExitStack, contextmanager
import hashlib
from http.server import ThreadingHTTPServer
import http.client
import json
from pathlib import Path
import re
import statistics
import subprocess
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from billing import gate

fixture = gate.fixture
sql, uid = fixture.sql, fixture.uid
names = ("identity", "billing", "academic", "chat", "gateway")
fixture.ENV.update(
    TZ="UTC", CATALOG_TENANT_INFO_TTL_MINUTES="30",
    SUBSCRIPTION_WORKER_ENABLED="true", TRANSACTION_EXPIRY_WORKER_ENABLED="true",
    SESSION_GENERATION_WORKER_ENABLED="true", SESSION_REMINDER_WORKER_ENABLED="true",
    PARENT_NOTIFICATION_WORKER_ENABLED="true", PRIVATE_REQUEST_CHAT_WORKER_ENABLED="true",
)


def observe_routes():
    inventory = json.loads((ROOT / "inventory.json").read_text())
    results = {}
    for row in inventory["contracts"]:
        path = re.sub(r":[a-zA-Z_]+", uid(999), row["path"]).replace("*any", "index.html")
        conn = http.client.HTTPConnection("127.0.0.1", 18000, timeout=8)
        try:
            conn.request(row["method"], path, None if row["method"] == "GET" else "{}",
                         {"Content-Type": "application/json", "X-Request-ID": "fixture-http"})
            response = conn.getresponse()
            raw = response.read()
            try:
                body = json.loads(raw)
            except ValueError:
                body = hashlib.sha256(raw).hexdigest()
            results[row["id"]] = [response.status, response.getheader("Content-Type"),
                                  response.getheader("Location"), body]
        finally:
            conn.close()
    return results


@contextmanager
def stack(binaries, timings, rust=False):
    with ExitStack() as processes:
        for name, binary in zip(names, binaries, strict=True):
            mode = "all-rust" if rust else "all-go"
            processes.enter_context(fixture.service(name, binary, KEL_FIXTURE_MODE=mode))
            status, _, _, body = fixture.get(name, "/health" if name == "chat" else "/ready")
            assert status == 200 and body["status"] == "healthy", (name, status, body)
        for _ in range(30):
            start = time.monotonic()
            status, _, _, body = fixture.get("gateway", "/api/v1/catalog/classes")
            timings.append((time.monotonic() - start) * 1000)
            assert status == 200, (status, body)
        yield


def chat(parent):
    base = "/api/v1/chat/"
    fixture.request("gateway", base+"conversations", auth=parent)
    ticket = fixture.request("gateway", base+"ws-tickets", {}, parent)["ticket"]
    # Keep the single-use ticket out of process arguments and logs.
    subprocess.run(["node", "-e", """
        const ticket = require('node:fs').readFileSync(0, 'utf8')
        const ws = new WebSocket('ws://127.0.0.1:18000/api/v1/chat/ws?ticket='+ticket)
        ws.onopen = () => { console.log("open"); ws.close(1000) }
        ws.onclose = event => { console.log("close",event.code); if (event.code !== 1000) process.exitCode = 1 }
        ws.onerror = () => { process.exitCode = 1 }
    """], input=ticket, text=True, check=True, timeout=10)
    fixture.request("gateway", base+"ws?ticket="+ticket, auth=parent, expected=401)


def state():
    return {
        "invoices": sql("billing", "SELECT merchant_order_id,status,currency,gross_amount,net_amount FROM transactions ORDER BY 1"),
        "ledger": sql("billing", "SELECT reference_id,entry_type,amount FROM ledger_entries ORDER BY 1"),
        "wallet": sql("billing", "SELECT tenant_id,available_balance,pending_balance FROM wallets ORDER BY 1"),
        "activation": sql("billing", "SELECT enrollment_id,status FROM payment_reconciliations ORDER BY 1"),
        "enrollment": sql("academic", "SELECT id,status FROM enrollments ORDER BY 1"),
        "provider": [(c["merchantOrderId"], c["paymentMethod"], c["paymentAmount"]) for c in fixture.CALLS],
        "email": sorted([e[0]["subject"] for e in fixture.EMAILS]),
    }


def run(go, rust, baseline):
    # Separate resets are required between the control and the actual handoff.
    middle = "go-control" if baseline else "rust"
    timings = {"go": [], middle: []}
    parent = fixture.token(user_id=uid(11), is_parent=True, iat=int(time.time()), exp=int(time.time())+3600)
    with ExitStack() as services:
        sink = services.enter_context(ThreadingHTTPServer(("127.0.0.1", 19091), gate.Provider))
        threading.Thread(target=sink.serve_forever, daemon=True).start()
        services.callback(sink.shutdown)
        with stack(go, timings["go"]):
            sql("academic", f"""INSERT INTO categories(id,tenant_id,name) VALUES ('{uid(4)}','{uid(1)}','Fixture');
                INSERT INTO classes(id,tenant_id,category_id,name,type,price)
                VALUES ('{uid(3)}','{uid(1)}','{uid(4)}','Fixture','group',10000)""")
            first, payment = gate.invoice(1000, "VA")
            chat(parent)
        with stack(rust, timings[middle], rust=not baseline):
            assert fixture.billing("transactions", first, 201) == payment
            gate.deliver(uid(1000), "VA", 200)
            gate.reconcile(1)
            second, payment = gate.invoice(1001, "SP")
            chat(parent)
        with stack(go, timings["go"]):
            assert fixture.billing("transactions", second, 201) == payment
            gate.deliver(uid(1001), "SP", 200)
            gate.deliver(uid(1000), "VA", 200)
            gate.reconcile(2)
            chat(parent)
            result = state()
        digest = hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()
        print(json.dumps(dict(digest=digest, p95_ms={
            name: round(statistics.quantiles(samples, n=100)[94], 2)
            for name, samples in timings.items()}, requests=90, errors=0)))


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("fixture assertions must be enabled")
    action, *args = sys.argv[1:]
    if action in ("routes-go", "routes-rust"):
        assert len(args) == len(names)
        with stack(args, [], rust=action == "routes-rust"):
            print(json.dumps(observe_routes(), sort_keys=True))
    elif action in ("baseline", "switch"):
        assert len(args) == 2 * len(names)
        run(args[:5], args[5:], action == "baseline")
    else:
        raise SystemExit("expected routes-go, routes-rust, baseline or switch")
