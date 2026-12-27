"""KEL-238. Run on disposable databases with the matching fixture loaded."""
import contextlib
import hashlib
import json
import re
import sys
import time
import subprocess
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from checkout import parity as auth
from tenant import parity as tenant
from finance import parity as runtime
from operators import parity as rpc

inventory = json.loads((ROOT / "inventory.json").read_text())
routes = [row for row in inventory["contracts"] if row["owner"] == "identity-rust"]
routes.extend(inventory["identityInternalContracts"])
observations = {}


def observe(method, path, status, body):
    matches = [row for row in routes if row["method"] == method and
               re.fullmatch(re.sub(r":[^/]+", "[^/]+", row["path"]), path.split("?")[0])]
    assert len(matches) == 1, (method, path)
    observations.setdefault(matches[0]["id"], []).append([status, body])


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


@contextlib.contextmanager
def gateway(binary):
    auth.PORTS["gateway"] = 18000
    with auth.service("gateway", binary, APP_URL="http://127.0.0.1:18300",
                      IDENTITY_SERVICE_URL="http://127.0.0.1:18080",
                      RATE_LIMIT_LOGIN_REQUESTS="100", RATE_LIMIT_REGISTER_REQUESTS="100"):
        yield


def sessions(go, rust, gateway_binary, suite):
    auth.auth_observer = tenant.observer = observe
    with gateway(gateway_binary):
        if suite == "tenant":
            tenant.main(go, rust)
        else:
            with ThreadingHTTPServer(("127.0.0.1", 19091), auth.Sink) as server:
                threading.Thread(target=server.serve_forever, daemon=True).start()
                try:
                    auth.identity(go, rust)
                finally:
                    server.shutdown()
    return observations


def platform(binary, gateway_binary, grant, academic, billing):
    sys.path.insert(0, str(ROOT / "platform-finance"))
    import exercise as p
    now = int(time.time())
    p.admin = auth.token(user_id=p.uid(10), is_platform_admin=True, platform_factor_version=2, iat=now, exp=now+600)
    p.member = auth.token(user_id=p.uid(10), tenant_id=p.uid(1), role_id=p.uid(20), member_id=p.uid(41), iat=now, exp=now+600)
    p.contracts = [row for row in routes if row["issue"] == "KEL-257"]
    for _ in range(2):
        subprocess.run([grant, "--user-id", p.uid(10)], env=dict(auth.ENV, DB_NAME="identity"), check=True)
    assert auth.sql("identity", "SELECT factor_version FROM platform_admin_assignments") == "2"
    auth.sql("identity", "UPDATE platform_admin_assignments SET factor_secret=decode('abcd','hex'),enrollment_allowed=false")
    with gateway(gateway_binary), ThreadingHTTPServer(("127.0.0.1", 19091), auth.Sink) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with auth.service("identity", binary):
                auth.get("identity", "/health")
                p.policy(academic, billing)
                p.creators()
        finally:
            server.shutdown()
    assert set(p.observations) == {row["id"] for row in p.contracts}
    return dict(http=p.observations, factor_version=int(auth.sql("identity", "SELECT factor_version FROM platform_admin_assignments")),
                policy=auth.sql("identity", "SELECT count(*) FROM configuration_reports WHERE status='applied'"))


def operators(go, rust, wire, academic, billing, chat, health):
    peers = (go, rust)
    results = [runtime.identity(peer, health) for peer in peers]
    assert results[0] == results[1]
    records = {key: [digest(row[key]) for row in results] for key in results[0]}
    for strict in (False, True):
        results = [rpc.identity(peer, [wire, academic, billing, chat], strict) for peer in peers]
        assert results[0] == results[1]
        for key in results[0]:
            records[str(strict)+"-"+key] = [digest(row[key]) for row in results]
    return records


if __name__ == "__main__":
    suite, output, *args = sys.argv[1:]
    if suite == "operators":
        result = operators(*args)
    elif suite == "platform-finance":
        result = platform(*args)
    else:
        result = sessions(*args, suite)
    state = dict(migration=auth.sql("identity", "SELECT version,dirty FROM schema_migrations"),
                 roles=auth.sql("identity", "SELECT count(*) FROM roles WHERE name IN ('Creator','Teacher') AND tenant_id IS NULL"))
    assert state["migration"] == "17|f"
    if suite == "tenant":
        assert state["roles"] == "2"
    Path(output).write_text(json.dumps(dict(result=result, state=state)))
