"""Run on disposable migrated identity and billing databases with fixture.sql and finance/billing.sql."""
import concurrent.futures
import http.client
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
from http.server import ThreadingHTTPServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from checkout import parity as fixture

uid, sql, token, service = fixture.uid, fixture.sql, fixture.token, fixture.service
admin = token(user_id=uid(10), is_platform_admin=True, platform_factor_version=2)
member = token(user_id=uid(10), tenant_id=uid(1), role_id=uid(20), member_id=uid(41))
other = token(user_id=uid(10), tenant_id=uid(2), role_id=uid(20), member_id=uid(42))
parent = token(user_id=uid(10), is_parent=True)
contracts = [c for c in json.loads((ROOT / "inventory.json").read_text())["contracts"]
             if c.get("issue") in ("KEL-257", "KEL-266")]
observations = {}


def call(path, body=None, status=200, method=None, jwt=None, service_name="identity"):
    method = method or ("POST" if body is not None else "GET")
    url = "/api/v1/" + path
    headers = {"X-Request-ID": "fixture-http", "Content-Type": "application/json", "Authorization": "Bearer " + (jwt or admin)}
    target = "gateway" if service_name == "identity" and "gateway" in fixture.PORTS else service_name
    conn = http.client.HTTPConnection("127.0.0.1", fixture.PORTS[target], timeout=10)
    conn.request(method, url, json.dumps(body) if body is not None else None, headers)
    res = conn.getresponse()
    data = json.loads(res.read())
    conn.close()
    if target == "gateway" and path == "platform/fee-policy" and status == 403:
        status = 401
    expected = status if isinstance(status, tuple) else (status,)
    assert res.status in expected, (method, path, status, res.status, data.get("message"))
    for entry in contracts:
        pattern = re.sub(r":[^/]+", "[^/]+", entry["path"])
        if entry["method"] == method and re.fullmatch(pattern, url.split("?")[0]):
            observations.setdefault(entry["id"], []).append([res.status, data])
    return data.get("data"), res.status


def platform(path, *args, **kwargs):
    return call("platform/" + path, *args, **kwargs)[0]


def billing(path, *args, jwt=member, **kwargs):
    return call("billing/" + path, *args, jwt=jwt, service_name="billing", **kwargs)[0]


def parallel(*jobs):
    with concurrent.futures.ThreadPoolExecutor(len(jobs)) as pool:
        return list(pool.map(lambda fn: fn(), jobs))


def policy(academic, billing_client):
    platform("me")
    platform("configurations?environment=platform", jwt=member, status=403)
    platform("fee-policy", jwt=token(user_id=uid(10), is_platform_admin=True, platform_factor_version=1), status=403)
    platform("configurations/identity/JWT_SECRET/history?environment=platform", status=400)
    platform("configurations/identity/JWT_SECRET/versions", dict(environment="platform", expected_version=0, value="fixture"), 400)
    inventory = platform("configurations?environment=platform")["configurations"]
    assert all("value" not in x and not x["definition"]["default"] for x in inventory if x["definition"]["sensitive"])
    assert platform("registration-policy")["open"]
    assert platform("catalog-policy")["open"]
    assert platform("fee-policy")["applied"]
    platform("fee-policy", dict(percent_bps=2001, fixed_fee=0), 400)
    platform("fee-policy", dict(percent_bps=0, fixed_fee=None), 400)
    for path, key, value in (("registration-policy", "identity/TENANT_REGISTRATION_OPEN", False),
                             ("catalog-policy", "academic/PUBLIC_CATALOG_OPEN", False),
                             ("fee-policy", "billing/PLATFORM_FEE_POLICY", "percent_bps=125,fixed_fee=300")):
        data = platform(path, dict(percent_bps=125, fixed_fee=300)) if path == "fee-policy" else platform(path+"/close", {})
        assert data["desired_version"] == 1 and data["applied_version"] == 0
        url = "configurations/" + key
        history = platform(url + "/history?environment=platform")
        version = history["versions"][0]
        assert version["value"] == value and version["created_by"] == uid(10)
        platform("configurations/reports", dict(version_id=version["id"], status="applied"), 201)
        data = platform(path)
        assert data["applied_version"] == 1
        if path != "fee-policy":
            assert not data["open"]
            assert not platform(path + "/open", {})["open"]
    base = "configurations/academic/PUBLIC_CATALOG_OPEN"
    platform(base + "/versions", dict(environment="platform", expected_version=1, value=True), 409)
    platform(base + "/versions", dict(environment="platform", expected_version=2, value=None), 400)
    first = platform(base + "/history?environment=platform")["versions"][-1]
    rolled = platform(base + "/versions", dict(environment="platform", expected_version=2, rollback_version_id=first["id"]), 201)
    assert rolled["value"] is False and rolled["version"] == 3
    platform("configurations/reports", dict(version_id=rolled["id"], status="failed"), 201)
    assert not platform("catalog-policy")["open"]
    assert not platform("registration-policy")["open"]
    for binary, key in ((academic, "catalog"), (billing_client, "fee")):
        data = json.loads(subprocess.check_output([binary], timeout=8))[key]
        expected = {"Open": False, "AppliedVersion": 1, "DesiredVersion": 3} if key == "catalog" else {"Version": 1, "PercentBps": 125, "FixedFee": 300}
        assert data == expected, (key, data)


def creators():
    assert len(platform("creator-requests")) == 4
    path = "creator-requests/" + uid(71) + "/approve"
    responses = parallel(*[lambda: call("platform/" + path, {}, (200, 409))[1]] * 2)
    assert sorted(responses) == [200, 409]
    platform(path, {}, 409)
    platform("creator-requests/" + uid(72) + "/approve", {}, 409)
    invite = platform("creator-requests/" + uid(73) + "/approve", {})
    assert "invitation_id" in invite and "token" not in invite
    platform("creator-requests/" + uid(74) + "/reject", {}, 400)
    platform("creator-requests/" + uid(74) + "/reject", {"reason": " denied "})
    assert sql("identity", "SELECT count(*) FROM creator_request_audit") == "3"
    assert sql("identity", "SELECT count(*) FROM tenant_members m JOIN roles r ON r.id=m.role_id WHERE r.name='Creator' AND m.deleted_at IS NULL") == "1"
    assert len(fixture.EMAILS) == 1
    assert sql("identity", "SELECT count(*) FROM tenant_invitations") == "1"


def finance():
    accounts = "bank-accounts"
    bank = dict(bank_code="ABC", account_number="123456789", account_name="Fixture")
    billing(accounts, bank, 403, jwt=parent)
    billing(accounts, bank, 403, jwt=token(user_id=uid(10), tenant_id=uid(1), role_id=uid(20), member_id=uid(42)))
    first = billing(accounts, bank, 201)
    assert first["is_primary"] and first["account_number"] == "*****6789"
    a = accounts + "/" + first["id"]
    b = accounts + "/" + billing(accounts, dict(bank, account_number="11112222"), 201)["id"]
    billing(a, dict(account_name="Test"), method="PATCH", jwt=other, status=404)
    billing(a, dict(account_name="Test"), method="PATCH")
    parallel(*[lambda path=path: billing(path + "/set-primary", {}, (200, 409)) for path in (a, b)])
    assert sql("billing", "SELECT count(*) FROM bank_accounts WHERE is_primary AND deleted_at IS NULL") == "1"
    billing(a + "/set-primary", {})
    billing(b, method="DELETE")
    v = dict(code=" save ", discount_type="percentage", discount_value=12.5, max_uses=1)
    voucher = billing("vouchers", v, 201)
    assert voucher["code"] == "SAVE"
    billing("vouchers", v, 409)
    url = "vouchers/" + voucher["id"]
    billing(url, dict(discount_value=101), 400, method="PATCH")
    billing(url, dict(discount_value=10), method="PATCH")
    billing(url, method="DELETE", jwt=other, status=404)
    billing(url, method="DELETE")
    limited = billing("vouchers", dict(v, code="LIMITED"), 201)
    def checkout(n):
        try:
            fixture.billing("transactions", fixture.payment(n, "VA", voucher_code="LIMITED"), 201)
            return 201
        except AssertionError as exc:
            assert exc.args[0][2] == 422, exc
            return 422
    assert sorted(parallel(lambda: checkout(810), lambda: checkout(811))) == [201, 422]
    assert sql("billing", "SELECT current_uses FROM vouchers WHERE code='LIMITED'") == "1"
    billing("vouchers/" + limited["id"], method="DELETE", status=409)
    assert len(fixture.CALLS) == 1
    hold = dict(amount=50000, idempotency_key="once")
    billing("withdrawals", dict(hold, amount=49999), 422)
    billing("withdrawals", dict(hold, amount=9999999999999999), 422)
    requests = parallel(*[lambda: billing("withdrawals", hold, 201)] * 2)
    assert requests[0] == requests[1]
    wid = requests[0]["id"]
    billing("withdrawals", dict(hold, amount=60000), 409)
    billing(a, method="DELETE", status=409)
    billing("withdrawals/"+wid, method="DELETE", status=404, jwt=other)
    paid = "platform/withdrawals/" + wid + "/paid"
    winners = parallel(lambda: call(paid, dict(transfer_reference="ref"), (200, 409), service_name="billing")[1],
                       lambda: call("billing/withdrawals/"+wid, status=(200, 409), method="DELETE", jwt=member, service_name="billing")[1])
    assert sorted(winners) == [200, 409]
    assert sql("billing", "SELECT status FROM withdrawals WHERE id='" + wid + "'") == ("paid" if winners[0] == 200 else "cancelled")
    assert sql("billing", "SELECT pending_balance FROM wallets WHERE tenant_id='00000000-0000-4000-8000-000000000001'") == "12"
    second = billing("withdrawals", dict(hold, idempotency_key="second"), 201)["id"]
    reject = "platform/withdrawals/" + second + "/reject"
    call(reject, dict(reason="declined"), service_name="billing")
    call(reject, dict(reason="declined"), 409, service_name="billing")
    third = billing("withdrawals", dict(hold, idempotency_key="third"), 201)["id"]
    billing("withdrawals/"+third, method="DELETE")
    fourth = billing("withdrawals", dict(hold, idempotency_key="fourth"), 201)["id"]
    pay = "platform/withdrawals/" + fourth + "/paid"
    paid_result, _ = call(pay, dict(transfer_reference="paid-ref"), service_name="billing")
    assert paid_result["account_number"] == bank["account_number"] and paid_result["decided_by"] == uid(10)
    call(pay, dict(transfer_reference="paid-ref"), 409, service_name="billing")
    fifth = billing("withdrawals", dict(hold, idempotency_key="fifth"), 201)["id"]
    call("platform/withdrawals/" + fifth + "/paid", dict(transfer_reference="paid-ref"), 409, service_name="billing")
    billing("withdrawals/"+fifth, method="DELETE")
    assert sql("billing", "SELECT count(*) FROM ledger_entries WHERE entry_type='withdrawal_hold'") == "5"
    assert sql("billing", "SELECT count(*) FROM ledger_entries WHERE entry_type='withdrawal_release'") == "5"
    paid_count = int(sql("billing", "SELECT count(*) FROM ledger_entries WHERE entry_type='withdrawal_paid'"))
    assert paid_count == 1 + int(winners[0] == 200)
    assert int(sql("billing", "SELECT available_balance FROM wallets WHERE tenant_id='00000000-0000-4000-8000-000000000001'")) == 9007199254740993 - 50000 * paid_count
    # Reuse the checkout subscription to exercise the cancellation and cleanup path.
    sql("billing", """UPDATE transactions SET status='paid' WHERE voucher_id IS NOT NULL;
        UPDATE transactions SET subscription_id=(SELECT subscription_id FROM transactions WHERE voucher_id IS NOT NULL)
        WHERE id='00000000-0000-4000-8000-000000000503'""")
    refund = dict(reason="manual", transfer_reference="refund")
    for n, status in ((504, 409), (505, 404), (506, 404)):
        billing("transactions/"+uid(n)+"/refund", refund, status)
    tx = "transactions/"+uid(1)+"/refund"
    refunds = parallel(*[lambda: billing(tx, refund)] * 2)
    for refund in refunds:
        assert refund["actor_id"] == uid(10)
        assert refund["status"] == "pending"
    assert all(refunds[0][key] == refunds[1][key] for key in ("transaction_id", "actor_id", "reason", "transfer_reference"))
    assert sql("billing", "SELECT count(*) FROM transaction_refunds") == "1"
    assert sql("billing", "SELECT status FROM transactions WHERE id='" + uid(1) + "'") == "refunded"
    assert sql("billing", "SELECT count(*) FROM payment_reconciliations WHERE kind='activation'") == "0"
    paid_tx = sql("billing", "SELECT id FROM transactions WHERE voucher_id IS NOT NULL")
    billing("transactions/"+paid_tx+"/refund", refund)
    assert sql("billing", "SELECT status FROM subscriptions") == "cancelled"
    assert sql("billing", "SELECT status FROM transactions WHERE id='" + uid(503) + "'") == "cancelled"
    assert sql("billing", "SELECT count(*) FROM transaction_refunds") == "2"


def main():
    identity, billing_binary, academic, billing_client, grant = map(lambda path: str(Path(path).resolve()), sys.argv[1:])
    fixture.ENV.update(DB_PASSWORD="fixture")
    for _ in range(2):
        subprocess.run([grant, "--user-id", uid(10)], env=dict(fixture.ENV, DB_NAME="identity"), check=True)
    assert sql("identity", "SELECT factor_version FROM platform_admin_assignments") == "2"
    sql("identity", "UPDATE platform_admin_assignments SET factor_secret=decode('abcd','hex'),enrollment_allowed=false")
    with ThreadingHTTPServer(("127.0.0.1", 19091), fixture.Sink) as sink:
        threading.Thread(target=sink.serve_forever, daemon=True).start()
        with service("identity", identity):
            policy(academic, billing_client)
            creators()
            with service("billing", billing_binary):
                finance()
        sink.shutdown()
    assert {c["id"] for c in contracts} == observations.keys()
    if os.getenv("KEL_CAPTURE"):
        Path(os.environ["KEL_CAPTURE"]).write_text(json.dumps(observations, sort_keys=True))
    print("PASS", len(observations), "contracts")


if __name__ == "__main__":
    main()
