#!/usr/bin/env python3
"""KEL-318: Cross-service E2E suite for all 5 Rust servers (non-Duitku).

Python 3 standard library only. Provisions disposable PostgreSQL databases,
runs canonical migrations + Identity seed, launches all 5 Rust binaries with a
loopback Resend sink and Redis 7, and verifies 5 business flows through
`kel-gateway`.

Environment:
  PGHOST, PGPORT, PGUSER, PGDATABASE (default: 127.0.0.1, 55493, keltest, postgres)
  REDIS_HOST, REDIS_PORT (default: 127.0.0.1, 16379)
  KEL_E2E_BIN_DIR   Directory containing all 5 compiled binaries, OR pass
                    individual KEL_E2E_{IDENTITY,ACADEMIC,BILLING,CHAT,GATEWAY}_BIN.
  KEL_PG_DOCKER     Optional Docker container name for running createdb/dropdb/psql.
"""
from __future__ import annotations

import base64
from contextlib import ExitStack, contextmanager
import glob
import http.client
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import quote
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS = ROOT / "ops/database/migrations"
IDENTITY_SEED = ROOT / "ops/database/src/identity_seed.sql"

PORTS = {
    "gateway": 18100,
    "identity": 18180,
    "academic": 18181,
    "billing": 18182,
    "chat": 18183,
    "identity_grpc": 50151,
    "email_sink": 19190,
}

BINS = {
    "identity": "identity-server",
    "academic": "academic-server",
    "billing": "billing-server",
    "chat": "chat-server",
    "gateway": "kel-gateway",
}


def pg_env() -> tuple[str, str, str]:
    return (
        os.environ.get("PGHOST", "127.0.0.1"),
        os.environ.get("PGPORT", "55493"),
        os.environ.get("PGUSER", "keltest"),
    )


def db_url(db_name: str) -> str:
    host, port, user = pg_env()
    pw = os.environ.get("PGPASSWORD", "")
    cred = quote(user, safe="")
    if pw:
        cred += ":" + quote(pw, safe="")
    return f"postgres://{cred}@{host}:{port}/{db_name}?sslmode=disable"


def pg_cmd(tool: str, *args: str, stdin_bytes: bytes | None = None, capture: bool = False) -> str:
    host, port, user = pg_env()
    docker = os.environ.get("KEL_PG_DOCKER", "")
    if docker:
        cmd = ["docker", "exec", "-i", docker, tool, "-U", user, *args]
        env = None
    else:
        cmd = [tool, *args]
        env = dict(os.environ, PGHOST=host, PGPORT=port, PGUSER=user)
    if capture:
        res = subprocess.run(cmd, env=env, input=stdin_bytes, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        return res.stdout.decode("utf-8").strip()
    subprocess.run(cmd, env=env, input=stdin_bytes, check=True, stdout=subprocess.DEVNULL)
    return ""


def sql(db: str, query: str) -> str:
    return pg_cmd("psql", "-XqAt", "-v", "ON_ERROR_STOP=1", "-d", db, "-c", query, capture=True)


def run_migrations(db: str, service: str) -> None:
    files = glob.glob(str(MIGRATIONS / service / "*.up.sql"))
    files.sort(key=lambda p: int(os.path.basename(p).split("_")[0]))
    assert files, f"no migrations found for {service}"
    for path in files:
        pg_cmd("psql", "-Xq", "-v", "ON_ERROR_STOP=1", "-d", db, stdin_bytes=Path(path).read_bytes())
    if service == "identity":
        pg_cmd("psql", "-1", "-Xq", "-v", "ON_ERROR_STOP=1", "-d", db, stdin_bytes=IDENTITY_SEED.read_bytes())


class EmailSink:
    def __init__(self, port: int) -> None:
        self.emails: list[dict] = []
        self.lock = threading.Lock()
        sink = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length) if length > 0 else b"{}"
                try:
                    data = json.loads(raw.decode("utf-8"))
                except Exception:
                    data = {"raw": raw.decode("utf-8", errors="replace")}
                with sink.lock:
                    sink.emails.append(data)
                body = json.dumps({"id": f"e2e-mail-{len(sink.emails)}"}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args) -> None:  # noqa: A002
                return

        self.server = HTTPServer(("127.0.0.1", port), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def find_invite_token(self, recipient: str, timeout_s: float = 5.0) -> str:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            with self.lock:
                for mail in self.emails:
                    to_list = mail.get("to", [])
                    if recipient.lower() in [str(x).lower() for x in to_list]:
                        html = str(mail.get("html", ""))
                        m = re.search(r"token=([A-Za-z0-9_\-]+)", html)
                        if m:
                            return m.group(1)
            time.sleep(0.05)
        raise AssertionError(f"invite email for {recipient} not received")


def binary_path(service: str) -> Path:
    override = os.environ.get(f"KEL_E2E_{service.upper()}_BIN")
    if override:
        return Path(override)
    bin_dir = os.environ.get("KEL_E2E_BIN_DIR")
    if bin_dir:
        return Path(bin_dir) / BINS[service]
    raise RuntimeError(f"set KEL_E2E_BIN_DIR or KEL_E2E_{service.upper()}_BIN")


def http_req(
    port: int,
    method: str,
    path: str,
    payload: dict | None = None,
    token: str | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], str]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    hdrs = dict(headers or {})
    body = None
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    if token:
        hdrs["Authorization"] = f"Bearer {token}"
    try:
        conn.request(method, path, body=body, headers=hdrs)
        res = conn.getresponse()
        raw = res.read().decode("utf-8", errors="replace")
        return res.status, {k.lower(): v for k, v in res.getheaders()}, raw
    finally:
        conn.close()


def json_req(
    port: int,
    method: str,
    path: str,
    payload: dict | None = None,
    token: str | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], dict]:
    st, hdrs, raw = http_req(port, method, path, payload=payload, token=token, headers=headers)
    try:
        parsed = json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        parsed = {"_raw": raw}
    return st, hdrs, parsed


def wait_ready(service: str, proc: subprocess.Popen) -> None:
    port = PORTS[service]
    path = "/health" if service == "chat" else "/ready"
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"{service} exited prematurely with {proc.returncode}")
        try:
            st, _, _ = http_req(port, "GET", path)
            if st == 200:
                return
        except OSError:
            pass
        time.sleep(0.15)
    raise TimeoutError(f"{service} did not become ready on :{port}{path}")


def ws_open(port: int, path: str, origin: str) -> socket.socket:
    sock = socket.create_connection(("127.0.0.1", port), timeout=10)
    key = base64.b64encode(os.urandom(16)).decode("ascii")
    req = (
        f"GET {path} HTTP/1.1\r\n"
        f"Host: 127.0.0.1:{port}\r\n"
        f"Origin: {origin}\r\n"
        "Connection: Upgrade\r\n"
        "Upgrade: websocket\r\n"
        "Sec-WebSocket-Version: 13\r\n"
        f"Sec-WebSocket-Key: {key}\r\n\r\n"
    )
    sock.sendall(req.encode("ascii"))
    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = sock.recv(4096)
        if not chunk:
            raise AssertionError(f"WS handshake closed early: {buf!r}")
        buf += chunk
    status_line = buf.split(b"\r\n", 1)[0].decode("ascii", errors="replace")
    assert " 101 " in status_line, f"expected 101, got: {status_line}"
    return sock


def ws_read_text(sock: socket.socket, timeout_s: float = 5.0) -> str:
    sock.settimeout(timeout_s)
    data = b""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        chunk = sock.recv(4096)
        if not chunk:
            break
        data += chunk
        # Decode minimal RFC6455 unmasked server text frame
        if len(data) >= 2:
            length = data[1] & 0x7F
            offset = 2
            if length == 126 and len(data) >= 4:
                length = int.from_bytes(data[2:4], "big")
                offset = 4
            elif length == 127 and len(data) >= 10:
                length = int.from_bytes(data[2:10], "big")
                offset = 10
            if len(data) >= offset + length:
                return data[offset : offset + length].decode("utf-8", errors="replace")
    raise AssertionError(f"timed out waiting for WS frame, got {len(data)} bytes")


def service_env(service: str, dbs: dict[str, str], run_id: str, internal_cred: str) -> dict[str, str]:
    redis_host = os.environ.get("REDIS_HOST", "127.0.0.1")
    redis_port = os.environ.get("REDIS_PORT", "16379")
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "PORT": str(PORTS[service]),
        "GRPC_PORT": str(PORTS["identity_grpc"]),
        "IDENTITY_GRPC_HOST": f"127.0.0.1:{PORTS['identity_grpc']}",
        "IDENTITY_SERVICE_URL": f"http://127.0.0.1:{PORTS['identity']}",
        "ACADEMIC_SERVICE_URL": f"http://127.0.0.1:{PORTS['academic']}",
        "BILLING_SERVICE_URL": f"http://127.0.0.1:{PORTS['billing']}",
        "CHAT_SERVICE_URL": f"http://127.0.0.1:{PORTS['chat']}",
        "CHAT_WEBSOCKET_ENABLED": "true",
        "REDIS_HOST": redis_host,
        "REDIS_PORT": redis_port,
        "REDIS_DB": "14",
        "CHAT_REDIS_CHANNEL": f"kel:e2e:{run_id}:chat",
        "CHAT_REDIS_TICKET_PREFIX": f"kel:e2e:{run_id}:ticket:",
        "JWT_SECRET": f"kel-e2e-jwt-{run_id}",
        "PLATFORM_FACTOR_KEY": "a" * 64,
        "INTERNAL_SERVICE_CREDENTIAL": internal_cred,
        "PERMISSION_REQUIRE_TENANT_ID": "true",
        "APP_URL": "http://127.0.0.1:3000",
        "RESEND_BASE_URL": f"http://127.0.0.1:{PORTS['email_sink']}",
        "RESEND_API_KEY": "re_e2e_local_sink",
        "RESEND_FROM_EMAIL": "noreply@kelolakelas.test",
        "BILLING_INVOICE_ENABLED": "true",
        "BILLING_WORKERS_ENABLED": "false",
        "SESSION_GENERATION_WORKER_ENABLED": "false",
        "SESSION_REMINDER_WORKER_ENABLED": "false",
        "PARENT_NOTIFICATION_WORKER_ENABLED": "false",
        "PRIVATE_REQUEST_CHAT_WORKER_ENABLED": "false",
        "RATE_LIMIT_LOGIN_REQUESTS": "12",
        "RATE_LIMIT_PROTECTED_REQUESTS": "200",
        "SERVER_SHUTDOWN_TIMEOUT_SECONDS": "10",
        "DB_MAX_CONNECTIONS": "8",
        "DB_WRITER_MAX_CONNECTIONS": "8",
    }
    if service != "gateway":
        env["DATABASE_URL"] = db_url(dbs[service])
    return env


@contextmanager
def launch_server(service: str, dbs: dict[str, str], run_id: str, internal_cred: str):
    exe = binary_path(service)
    env = service_env(service, dbs, run_id, internal_cred)
    with tempfile.TemporaryDirectory() as cwd, tempfile.TemporaryFile() as log:
        proc = subprocess.Popen([str(exe)], env=env, cwd=cwd, stdout=log, stderr=log)
        try:
            wait_ready(service, proc)
            print(f"[UP] {service} :{PORTS[service]}", flush=True)
            yield proc
        except Exception:
            log.seek(0)
            print(f"=== {service} logs ===\n{log.read().decode(errors='replace')[-2500:]}", flush=True)
            raise
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
            assert proc.returncode == 0, f"{service} exited with {proc.returncode} on SIGTERM"
            print(f"[DOWN] {service} exited 0", flush=True)


def run_flows(gw: int, billing_port: int, dbs: dict[str, str], internal_cred: str, sink: EmailSink) -> None:
    run_tag = uuid4().hex[:8]

    # Flow 1: Identity, Tenant & RBAC
    creator_email = f"creator-{run_tag}@e2e.test"
    st, _, reg = json_req(
        gw,
        "POST",
        "/api/v1/tenants/register",
        {
            "email": creator_email,
            "password": "Password123!",
            "first_name": "E2E",
            "last_name": "Creator",
            "tenant_name": f"Bimbel E2E {run_tag}",
        },
    )
    assert st == 201, f"tenant register: {st} {reg}"
    tenant_id = reg["data"]["tenant"]["id"]

    st, _, login = json_req(gw, "POST", "/api/v1/auth/login", {"email": creator_email, "password": "Password123!"})
    assert st == 200, f"creator login: {st} {login}"
    creator_tok = login["data"]["token"]
    refresh_tok = login["data"]["refresh_token"]

    st, _, me = json_req(gw, "GET", "/api/v1/auth/me", token=creator_tok)
    assert st == 200, f"/auth/me: {st} {me}"

    st, _, ref = json_req(gw, "POST", "/api/v1/auth/refresh", {"refresh_token": refresh_tok})
    assert st == 200 and ref["data"]["refresh_token"] != refresh_tok, f"refresh: {st} {ref}"

    st, _, roles = json_req(gw, "GET", "/api/v1/roles", token=creator_tok)
    assert st == 200, f"roles: {st} {roles}"
    teacher_role_id = next(r["id"] for r in roles["data"] if r["name"] == "Teacher")

    teacher_email = f"teacher-{run_tag}@e2e.test"
    st, _, inv = json_req(
        gw,
        "POST",
        "/api/v1/invitations",
        {"role_id": teacher_role_id, "email": teacher_email},
        token=creator_tok,
    )
    assert st == 201, f"invite teacher: {st} {inv}"
    invite_token = sink.find_invite_token(teacher_email)

    st, _, t_reg = json_req(
        gw,
        "POST",
        "/api/v1/invitations/register",
        {
            "token": invite_token,
            "password": "Password123!",
            "first_name": "E2E",
            "last_name": "Teacher",
        },
    )
    assert st == 201, f"teacher register: {st} {t_reg}"

    st, _, t_login = json_req(gw, "POST", "/api/v1/auth/login", {"email": teacher_email, "password": "Password123!"})
    assert st == 200, f"teacher login: {st} {t_login}"
    teacher_tok = t_login["data"]["token"]

    # RBAC via Gateway
    st, _, _ = json_req(gw, "GET", "/api/v1/billing/wallet")
    assert st == 401, f"unauth wallet expected 401, got {st}"
    st, _, _ = json_req(gw, "GET", "/api/v1/billing/wallet", token=creator_tok)
    assert st == 200, f"creator wallet expected 200, got {st}"
    st, _, _ = json_req(gw, "GET", "/api/v1/billing/wallet", token=teacher_tok)
    assert st == 403, f"teacher wallet expected 403, got {st}"
    print("[PASS] Flow 1: Identity, Tenant & RBAC", flush=True)

    # Flow 2: Academic Core (Non-Payment)
    st, _, cat = json_req(
        gw,
        "POST",
        "/api/v1/categories",
        {"name": f"Matematika {run_tag}", "description": "E2E category"},
        token=creator_tok,
    )
    assert st == 201, f"category: {st} {cat}"
    cat_id = cat["data"]["id"]

    st, _, cls = json_req(
        gw,
        "POST",
        "/api/v1/classes",
        {"category_id": cat_id, "name": f"Kelas E2E {run_tag}", "type": "group", "price": 150000, "is_published": True},
        token=creator_tok,
    )
    assert st == 201, f"class: {st} {cls}"
    class_id = cls["data"]["id"]

    st, _, pub = json_req(gw, "PATCH", f"/api/v1/classes/{class_id}/published", {"is_published": True}, token=creator_tok)
    assert st == 200, f"publish: {st} {pub}"

    st, _, sched = json_req(
        gw,
        "POST",
        "/api/v1/schedules",
        {"class_id": class_id, "schedules": [{"day_of_week": 1, "start_time": "09:00", "end_time": "10:30", "capacity": 10}]},
        token=creator_tok,
    )
    assert st == 201, f"schedule: {st} {sched}"

    st, _, catalog = json_req(gw, "GET", f"/api/v1/catalog/classes?tenant_id={tenant_id}")
    assert st == 200 and any(i["id"] == class_id for i in catalog["data"]["items"]), f"catalog: {st} {catalog}"

    parent_email = f"parent-{run_tag}@e2e.test"
    st, _, p_reg = json_req(
        gw,
        "POST",
        "/api/v1/auth/register",
        {"email": parent_email, "password": "Password123!", "first_name": "E2E", "last_name": "Parent", "is_parent": True},
    )
    assert st == 201, f"parent register: {st} {p_reg}"
    parent_id = p_reg["data"]["id"]

    st, _, stu = json_req(
        gw,
        "POST",
        "/api/v1/students",
        {"parent_id": parent_id, "first_name": "Andi", "last_name": "E2E", "date_of_birth": "2012-05-10"},
        token=creator_tok,
    )
    assert st == 201, f"student: {st} {stu}"
    student_id = stu["data"]["id"]
    print("[PASS] Flow 2: Academic Core (Non-Payment)", flush=True)

    # Flow 3: Billing Core (Non-Duitku)
    st, _, b1 = json_req(
        gw,
        "POST",
        "/api/v1/billing/bank-accounts",
        {"bank_code": "BCA", "account_number": "1234567890", "account_name": "E2E Satu"},
        token=creator_tok,
    )
    assert st == 201 and b1["data"]["is_primary"] is True, f"bank1: {st} {b1}"

    st, _, b2 = json_req(
        gw,
        "POST",
        "/api/v1/billing/bank-accounts",
        {"bank_code": "MANDIRI", "account_number": "9876543210", "account_name": "E2E Dua"},
        token=creator_tok,
    )
    assert st == 201 and b2["data"]["is_primary"] is False, f"bank2: {st} {b2}"

    st, _, prom = json_req(gw, "POST", f"/api/v1/billing/bank-accounts/{b2['data']['id']}/set-primary", token=creator_tok)
    assert st == 200, f"set-primary: {st} {prom}"

    voucher_code = f"E2E{run_tag.upper()}"
    st, _, vch = json_req(
        gw,
        "POST",
        "/api/v1/billing/vouchers",
        {
            "code": voucher_code,
            "discount_type": "percentage",
            "discount_value": 10,
            "max_discount_amount": 20000,
            "min_transaction_amount": 50000,
            "is_active": True,
        },
        token=creator_tok,
    )
    assert st == 201, f"voucher: {st} {vch}"

    st, _, prev = json_req(
        billing_port,
        "POST",
        "/internal/billing/vouchers/preview",
        {"tenant_id": tenant_id, "subtotal_amount": 150000, "voucher_code": voucher_code},
        headers={"x-internal-service-credential": internal_cred},
    )
    assert st == 200 and prev["data"]["discount_amount"] == 15000, f"voucher preview: {st} {prev}"

    # Seed wallet + paid transaction directly (non-Duitku!)
    sql(dbs["billing"], f"INSERT INTO wallets(tenant_id, available_balance, pending_balance) VALUES ('{tenant_id}', 200000, 0)")
    tx_id = sql(
        dbs["billing"],
        f"INSERT INTO transactions(merchant_order_id, tenant_id, parent_id, student_id, enrollment_id, billing_email, "
        f"subtotal_amount, discount_amount, gross_amount, platform_fee, payment_gateway_fee, net_amount, currency, status, payment_gateway_provider, paid_at) "
        f"VALUES ('ORD-E2E-{run_tag}', '{tenant_id}', '{parent_id}', '{student_id}', '{uuid4()}', '{parent_email}', "
        f"150000, 0, 150000, 5000, 1000, 144000, 'IDR', 'paid', 'e2e-seeded', now()) RETURNING id",
    ).splitlines()[0].strip()

    st, _, wd = json_req(
        gw,
        "POST",
        "/api/v1/billing/withdrawals",
        {"amount": 150000, "idempotency_key": f"e2e-wd-{run_tag}"},
        token=creator_tok,
    )
    assert st == 201, f"withdrawal request: {st} {wd}"
    wd_id = wd["data"]["id"]

    st, _, wallet_held = json_req(gw, "GET", "/api/v1/billing/wallet", token=creator_tok)
    assert st == 200 and wallet_held["data"]["available_balance"] == 50000 and wallet_held["data"]["pending_balance"] == 150000

    st, _, _ = json_req(gw, "DELETE", f"/api/v1/billing/withdrawals/{wd_id}", token=creator_tok)
    assert st == 200, f"withdrawal cancel: {st}"

    st, _, wallet_restored = json_req(gw, "GET", "/api/v1/billing/wallet", token=creator_tok)
    assert st == 200 and wallet_restored["data"]["available_balance"] == 200000

    st, _, ledger = json_req(gw, "GET", "/api/v1/billing/ledger", token=creator_tok)
    assert st == 200 and ledger["data"]["pagination"]["total_items"] >= 2

    st, _, summary = json_req(gw, "GET", "/api/v1/billing/transactions/summary", token=creator_tok)
    assert st == 200 and summary["data"]["totals"][0]["gross_amount"] == 150000

    st, hdrs, csv_body = http_req(gw, "GET", "/api/v1/billing/transactions/export", token=creator_tok)
    assert st == 200 and "text/csv" in hdrs.get("content-type", "") and "150000" in csv_body

    st, _, ref_res = json_req(
        gw,
        "POST",
        f"/api/v1/billing/transactions/{tx_id}/refund",
        {"reason": "E2E manual refund", "transfer_reference": f"REF-E2E-{run_tag}"},
        token=creator_tok,
    )
    assert st == 200 and ref_res["data"]["transaction_id"] == tx_id, f"refund: {st} {ref_res}"
    print("[PASS] Flow 3: Billing Core (Non-Duitku)", flush=True)

    # Flow 4: Chat REST + Realtime WebSocket via Gateway
    st, _, conv = json_req(gw, "POST", "/api/v1/chat/conversations", {"kind": "staff"}, token=creator_tok)
    assert st in (200, 201), f"chat conv: {st} {conv}"
    conv_id = conv["data"]["id"]

    st, _, ticket_res = json_req(gw, "POST", "/api/v1/chat/ws-tickets", token=creator_tok)
    assert st == 200, f"ws ticket: {st} {ticket_res}"
    ticket = ticket_res["data"]["ticket"]

    ws = ws_open(gw, f"/api/v1/chat/ws?ticket={ticket}", origin="http://127.0.0.1:3000")
    try:
        st, _, msg = json_req(
            gw,
            "POST",
            f"/api/v1/chat/conversations/{conv_id}/messages",
            {"body": "Halo E2E realtime!", "client_message_id": f"e2e-msg-{run_tag}"},
            token=creator_tok,
        )
        assert st == 201, f"chat msg: {st} {msg}"
        frame = ws_read_text(ws)
        assert "Halo E2E realtime!" in frame, f"unexpected WS frame: {frame}"
    finally:
        ws.close()

    st, _, _ = json_req(gw, "POST", f"/api/v1/chat/conversations/{conv_id}/read", token=creator_tok)
    assert st == 200, f"mark read: {st}"

    st, _, _ = json_req(gw, "GET", f"/api/v1/chat/conversations/{conv_id}", token=teacher_tok)
    assert st == 404, f"non-member teacher expected 404, got {st}"
    print("[PASS] Flow 4: Chat REST + Realtime WebSocket via Gateway", flush=True)

    # Flow 5: Gateway Redis Rate-Limit 429
    # RATE_LIMIT_LOGIN_REQUESTS=12 across a 60s fixed-window minute boundary can
    # allow up to 12 + 12 = 24 requests before triggering 429.
    saw_429 = False
    for _ in range(26):
        st, hdrs, _ = json_req(gw, "POST", "/api/v1/auth/login", {"email": "rate@e2e.test", "password": "wrong"})
        if st == 429:
            assert hdrs.get("retry-after"), "429 missing Retry-After"
            saw_429 = True
            break
    assert saw_429, "expected Redis rate limit 429 on auth burst"
    print("[PASS] Flow 5: Gateway Redis Rate-Limit 429", flush=True)


def main() -> int:
    run_id = uuid4().hex[:10]
    internal_cred = f"kel-e2e-internal-{run_id}"
    sink = EmailSink(PORTS["email_sink"])
    sink.start()
    try:
        with ExitStack() as stack:
            dbs: dict[str, str] = {}
            for service in ("identity", "academic", "billing", "chat"):
                name = f"kel_e2e_{service}_{run_id}"
                pg_cmd("createdb", name)
                stack.callback(pg_cmd, "dropdb", "--if-exists", name)
                run_migrations(name, service)
                dbs[service] = name
                print(f"[DB] migrated {name}", flush=True)

            # Start services in dependency order; ExitStack stops them in reverse order with SIGTERM exit 0 assertion.
            for service in ("identity", "billing", "academic", "chat", "gateway"):
                stack.enter_context(launch_server(service, dbs, run_id, internal_cred))

            run_flows(PORTS["gateway"], PORTS["billing"], dbs, internal_cred, sink)
        print("[OK] All 5 cross-service E2E flows and SIGTERM shutdowns passed!", flush=True)
        return 0
    finally:
        sink.stop()


if __name__ == "__main__":
    raise SystemExit(main())
