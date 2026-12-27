"""Compare pinned peers in a disposable, migrated PostgreSQL 16 and Redis fixture."""
import hashlib
import http.client
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "finance"))
from parity import DB_PORT, ENV, PORTS, compare, get, service, snapshot, token, uid


def sql(statement):
    return subprocess.check_output(["psql", "-X", "-qAt", "-v", "ON_ERROR_STOP=1",
        "-h", "127.0.0.1", "-p", DB_PORT, "-U", "postgres", "-d", "identity",
        "-c", statement], text=True).strip()


def counters():
    sql_rows = sql("SELECT count(*) FROM tenant_members UNION ALL SELECT count(*) FROM role_permissions UNION ALL SELECT count(*) FROM platform_admin_assignments UNION ALL SELECT count(*) FROM configuration_reports")
    redis = subprocess.check_output(["redis-cli", "-h", "127.0.0.1", "-p", ENV["REDIS_PORT"], "DBSIZE"], text=True).strip()
    return sql_rows.splitlines(), redis


def probe(binary):
    return json.loads(subprocess.check_output([binary], timeout=10))


def identity(binary, clients, strict):
    wire, academic, billing, chat = clients
    result = {}
    with service("identity", binary, PERMISSION_REQUIRE_TENANT_ID=str(strict).lower()):
        get("identity", "/health")
        result["initial"] = probe(wire)
        assert result["initial"]["scoped"] == {"allowed": True}
        assert result["initial"]["missing-tenant"] == ["InvalidArgument", "tenant_id is required when member_id is set"]
        if strict:
            assert result["initial"]["legacy"] == ["InvalidArgument", "tenant_id is required"]
            return result
        assert result["initial"]["legacy"] == {"allowed": True}
        result["clients"] = [probe(client) for client in (academic, billing, chat)]
        try:
            sql("UPDATE tenant_members SET is_active=false WHERE id='%s'" % uid(41))
            result["revoked"] = probe(wire)
            assert result["revoked"]["scoped"] == {"allowed": False}
            assert result["revoked"]["active"] == {"active": False}
            sql("UPDATE tenant_members SET is_active=true,role_id='%s' WHERE id='%s'" % (uid(23), uid(41)))
            result["role"] = probe(wire)
            assert result["role"]["scoped"] == {"allowed": False}
            sql("UPDATE platform_admin_assignments SET is_active=false")
            result["inactive"] = probe(wire)
            assert result["inactive"]["admin"] == {"allowed": False}
            sql("UPDATE configuration_heads SET latest_version=2 WHERE config_key IN ('PUBLIC_CATALOG_OPEN','PLATFORM_FEE_POLICY')")
            result["desired"] = probe(wire)
            assert result["desired"]["fee"][0] == "FailedPrecondition"
            assert result["desired"]["catalog"]["open"] is False
            sql("INSERT INTO configuration_reports(version_id,status,reported_by) SELECT id,'applied','%s' FROM configuration_versions WHERE version=1" % uid(10))
            result["applied"] = probe(wire)
            assert result["applied"]["fee"]["applied_version"] == 1
            assert result["applied"]["fee"]["desired_version"] == 2
            assert result["applied"]["fee"]["fixed_fee"] == 300
            sql("UPDATE configuration_versions SET value='false' WHERE config_key='PLATFORM_FEE_POLICY' AND version=1")
            result["invalid"] = probe(wire)
            assert result["invalid"]["fee"][0] == "Unavailable"
        finally:
            sql("UPDATE tenant_members SET is_active=true,role_id='%s' WHERE id='%s'" % (uid(20), uid(41)))
            sql("UPDATE platform_admin_assignments SET is_active=true")
            sql("UPDATE configuration_heads SET latest_version=0 WHERE config_key IN ('PUBLIC_CATALOG_OPEN','PLATFORM_FEE_POLICY')")
            sql("DELETE FROM configuration_reports WHERE reported_by='%s'" % uid(10))
            sql("""UPDATE configuration_versions SET value='"percent_bps=125,fixed_fee=300"' WHERE config_key='PLATFORM_FEE_POLICY' AND version=1""")
    return result


def internal(path, credential, body=None):
    conn = http.client.HTTPConnection("127.0.0.1", PORTS["billing"], timeout=5)
    headers = {"Content-Type": "application/json", "X-Internal-Service-Credential": credential}
    conn.request("GET" if body is None else "POST", "/internal/billing/" + path,
                 None if body is None else json.dumps(body), headers)
    response = conn.getresponse()
    result = [response.status, response.getheader("Cache-Control"), json.loads(response.read())]
    conn.close()
    return result


def billing(binary, include_posts, **extra):
    member = token(tenant_id=uid(1), member_id=uid(41), role_id=uid(20))
    other = token(tenant_id=uid(2), member_id=uid(42), role_id=uid(20))
    parent = token(is_parent=True, user_id=uid(11))
    admin = token(user_id=uid(10), is_platform_admin=True, platform_factor_version=2)
    stale = token(user_id=uid(10), is_platform_admin=True, platform_factor_version=1)
    credential = ENV["INTERNAL_SERVICE_CREDENTIAL"]
    result = {}
    with service("billing", binary, **extra):
        for name, path in (("accounts", "bank-accounts"), ("vouchers", "vouchers"), ("withdrawals", "withdrawals")):
            route = "/api/v1/billing/" + path
            result[name] = [get("billing", route, auth) for auth in (member, other, parent)]
            assert [x[0] for x in result[name]] == [200, 200, 403]
            if name != "accounts":
                result[name].extend(get("billing", route + suffix, member) for suffix in ("?page=100", "?page_size=1", "?page_size=101"))
                assert result[name][3][3]["data"]["pagination"]["total_items"] > 0
            else:
                assert [x["account_number"] for x in result[name][0][3]["data"]["items"]] == ["******7890", "****"]
        for name, number in (("vouchers", 60), ("withdrawals", 80)):
            route = "/api/v1/billing/" + name + "/"
            result[name + "-detail"] = [get("billing", route + uid(number), auth) for auth in (member, other, parent)]
            result[name + "-detail"].append(get("billing", route + "bad", member))
            assert [x[0] for x in result[name + "-detail"]] == [200, 404, 403, 400]
        assert result["withdrawals-detail"][0][3]["data"]["account_number"] == "******3210"
        route = "/api/v1/platform/withdrawals"
        result["platform"] = [get("billing", route + suffix, admin) for suffix in ("", "?status=decided", "?status=", "?status=paid")]
        result["platform"].extend(get("billing", route, auth) for auth in (stale, member, parent))
        assert [x[0] for x in result["platform"]] == [200, 200, 400, 400, 403, 403, 403]
        assert result["platform"][0][3]["data"]["items"][0]["account_number"] == "9876543210"
        try:
            sql("UPDATE platform_admin_assignments SET is_active=false")
            assert get("billing", route, admin)[0] == 403
        finally:
            sql("UPDATE platform_admin_assignments SET is_active=true")
        for name in ("reconciliations", "subscription-lifecycle"):
            result[name] = [internal(name + suffix, credential) for suffix in ("", "?status=pending", "?status=active", "?status=wrong")]
            result[name].append(internal(name, "wrong"))
            assert [x[0] for x in result[name]] == [200, 200, 200, 400, 401]
        if include_posts:
            preview = dict(tenant_id=uid(1), subtotal_amount=10000, voucher_code="SAVE")
            invoice = dict(transaction_id=uid(503), enrollment_id=uid(503), tenant_id=uid(1), student_id=uid(21), parent_id=uid(12))
            for route, body in (("vouchers/preview", preview), ("private-request-invoice", invoice)):
                result[route] = [internal(route, credential, body), internal(route, "wrong", body),
                    internal(route, credential, dict(body, tenant_id=uid(2)))]
                assert [x[0] for x in result[route]] == [200, 401, 422 if route == "vouchers/preview" else 404], result[route]
                print("Go-only", route, hashlib.sha256(json.dumps(result.pop(route), sort_keys=True).encode()).hexdigest())
    return result


if __name__ == "__main__":
    go_id, rust_id, go_bill, rust_bill, *clients = [str(Path(p).resolve()) for p in sys.argv[1:]]
    assert len(clients) == 4
    state = snapshot()
    counts = counters()
    print("Identity members, grants, assignments, reports and Redis keys", counts)
    for strict in (False, True):
        compare("KEL-278", identity(go_id, clients, strict), identity(rust_id, clients, strict))
    assert counts == counters()
    for peer in (go_id, rust_id):
        with service("identity", peer):
            get("identity", "/health")
            expected = billing(go_bill, True)
            assert state == snapshot()
            actual = billing(rust_bill, False)
            assert state == snapshot()
            compare("KEL-261", expected, actual)
    assert counts == counters()
    print("Billing state unchanged", state)
