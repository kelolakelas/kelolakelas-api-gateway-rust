"""Compare all GET contracts across Go → Rust → Go on a disposable database."""
import hashlib
import http.client
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from finance import parity as finance
from operators import parity as operator

uid, token, service, get = finance.uid, finance.token, finance.service, finance.get
inventory = json.loads((ROOT / "inventory.json").read_text())
contracts = inventory["billingReadGate"]


def digest(data):
    # JSON numbers 10 and 10.0 are equal. Preserve integer minor units and raw CSV.
    normalized = json.loads(json.dumps(data), parse_float=lambda s: int(float(s)) if float(s).is_integer() else float(s))
    return hashlib.sha256(json.dumps(normalized, sort_keys=True).encode()).hexdigest()


def web(gateway):
    finance.PORTS["gateway"] = 18000
    now = int(time.time())
    claims = dict(user_id=uid(10), iat=now, exp=now+300)
    member = token(**claims, tenant_id=uid(1), role_id=uid(20), member_id=uid(41))
    admin = token(**claims, is_platform_admin=True, platform_factor_version=2)
    with service("gateway", gateway, APP_URL="http://127.0.0.1:18300",
                 IDENTITY_SERVICE_URL="http://127.0.0.1:18080",
                 BILLING_SERVICE_URL="http://127.0.0.1:18082"):
        for path, auth, expected in [
            ("/dashboard/tenant/finance", member, ["******7890", "******3210", "Keuangan"]),
            ("/dashboard/tenant/transactions?date_from=2026-01-02&date_to=2026-01-02", member, ["order-502", "9.900"]),
            ("/platform/withdrawals", admin, ["9876543210", "Pending tenant withdrawals"]),
        ]:
            client = http.client.HTTPConnection("127.0.0.1", 18300, timeout=60)
            client.request("GET", path, headers={"Cookie": f"auth_token={auth}; tenant_id={uid(1)}"})
            response = client.getresponse()
            html = response.read().decode()
            client.close()
            assert response.status == 200, (path, response.status)
            assert all(item in html for item in expected), path
            if path.endswith("finance"):
                assert "1234567890" not in html and "9876543210" not in html
                assert "Data keuangan tidak dapat dimuat" not in html
        client = http.client.HTTPConnection("127.0.0.1", 18300, timeout=30)
        client.request("GET", "/dashboard/tenant/transactions/export?status=paid&date_from=2026-01-02&date_to=2026-01-02",
                       headers={"Cookie": f"auth_token={member}; tenant_id={uid(1)}"})
        response = client.getresponse()
        data = response.read()
        client.close()
        assert response.status == 200 and len(data.splitlines()) == 503 and b"order-502" in data


def read(binary, gateway=None, empty=False):
    logs = []
    opts = dict(capture=logs, BILLING_INVOICE_ENABLED="false")
    result = finance.billing(binary, empty=empty, balance=900000 if gateway else 9007199254740993, **opts)
    if not empty:
        result.update(operator.billing(binary, False, **opts))
    with service("billing", binary, **opts):
        tenant = token(tenant_id=uid(1), role_id=uid(20), member_id=uid(41))
        for key, path in [
            ("transactions", "transactions?status=cancelled"),
            ("summary", "transactions/summary?from=2026-01-02&to=2026-01-02"),
            ("export", "transactions/export?status=cancelled&date_by=created_at&date_from=2026-01-01&date_to=2026-01-02"),
        ]:
            result[key].append(get("billing", "/api/v1/billing/"+path, tenant))
        for name, path in [("wallet", "wallet"), ("accounts", "bank-accounts")]:
            if empty and name == "accounts":
                continue
            user = token(tenant_id=uid(1), role_id=uid(23), member_id=uid(41))
            response = get("billing", "/api/v1/billing/"+path, user)
            assert response[0] == 403
            result[name].append(response)
        if gateway:
            web(gateway)
    assert not any("billing worker=" in line for line in logs)
    return result


def run(go_identity, rust_identity, go, rust, gateway=None):
    results = []
    for name, identity in [("go", go_identity), ("rust", rust_identity)]:
        with service("identity", identity):
            get("identity", "/health")
            before = finance.snapshot()
            expected = read(go, gateway)
            assert before == finance.snapshot()
            actual = read(rust, gateway)
            assert before == finance.snapshot()
            assert read(go, gateway) == expected
            assert before == finance.snapshot()
            assert set(expected) == set(contracts)
            for key, contract in contracts.items():
                assert expected[key] == actual[key], key
                results.append(dict(id=contract, identity=name, expected=digest(expected[key]),
                                    actual=digest(actual[key]), requests=len(actual[key]), result="pass"))
    return results


def empty(go_identity, go, rust):
    with service("identity", go_identity):
        get("identity", "/health")
        before = finance.snapshot()
        assert read(go, empty=True) == read(rust, empty=True)
        assert before == finance.snapshot()


if __name__ == "__main__":
    print(json.dumps(run(*sys.argv[1:]), indent=2))
