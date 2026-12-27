"""KEL-268. Run on independent, disposable finance + operator fixtures."""
import json
import sys
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from callback import parity as cb
from checkout import parity as fixture

sql, service, uid = fixture.sql, fixture.service, fixture.uid
events = []


class Sink(cb.Provider):
    def do_PUT(self):
        assert self.headers["X-Internal-Service-Credential"] == cb.CREDENTIAL
        assert json.loads(self.rfile.read(int(self.headers["Content-Length"]))) == {}
        _, enrollment, action = self.path.rsplit("/", 2)
        events.append([enrollment, action])
        code = 200
        if action == "end" and enrollment in (uid(3), uid(4)):
            code = 409
        if action == "release" and enrollment == uid(4):
            code = 409
        if action == "resume" and sum(e[1] == "resume" for e in events) == 1:
            code = 503
        body = json.dumps({"data": {"status": "dropped"}}).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def query(statement):
    return sql("billing", statement)


def wait(statement, target):
    for _ in range(100):
        value = query(statement)
        if value == target:
            return
        time.sleep(.05)
    raise AssertionError((statement, value, target, events))


def state():
    result = {}
    for name, statement in {
        "expiry": "SELECT merchant_order_id,status,expired_at IS NOT NULL,voucher_use_released_at IS NOT NULL FROM transactions WHERE merchant_order_id IN ('order-5','order-6','order-504') ORDER BY 1",
        "voucher": "SELECT current_uses FROM vouchers WHERE code='SAVE'",
        "recovery": "SELECT kind,status,attempt_count,last_error,next_attempt_at IS NOT NULL FROM payment_reconciliations ORDER BY transaction_id",
        "lifecycle": "SELECT desired_action,status,attempt_count,last_error,next_attempt_at IS NOT NULL FROM subscription_lifecycle_reconciliations",
        "refund": "SELECT status,attempt_count,last_error FROM transaction_refunds ORDER BY transaction_id",
        "renewal": "SELECT status,gross_amount,discount_amount,platform_fee,net_amount,reminder_count,payment_link_sent_at IS NOT NULL,invoice_claimed_at IS NULL FROM transactions WHERE merchant_order_id LIKE 'renewal-%'",
        "private": "SELECT private_payment_email_sent_at IS NOT NULL,private_payment_email_claimed_at IS NULL FROM transactions WHERE private_schedule_request",
        "ledger": "SELECT available_balance,pending_balance,(SELECT count(*) FROM ledger_entries) FROM wallets ORDER BY tenant_id",
        "subscription": "SELECT status,next_billing_date-current_date FROM subscriptions",
    }.items():
        result[name] = query(statement).splitlines()
    result["academic"] = sorted(events)
    result["email"] = sorted([msg["subject"], key] for msg, key in fixture.EMAILS)
    result["provider"] = [[c["paymentAmount"], c["paymentMethod"], c["expiryPeriod"]] for c in fixture.CALLS]
    return result


def run(identity, first, second):
    fixture.ENV.update(ACADEMIC_SERVICE_URL="http://127.0.0.1:19091", BILLING_WORKERS_ENABLED="true",
                       SUBSCRIPTION_WORKER_ENABLED="true", TRANSACTION_EXPIRY_WORKER_ENABLED="true",
                       PAYMENT_RECONCILIATION_WORKER_ENABLED="true")
    logs = []
    with service("identity", identity):
        fixture.get("identity", "/health")
        with service("billing", first, capture=logs):
            wait("SELECT count(*) FROM transactions WHERE status='expired'", "3")
            wait("SELECT count(*) FROM transaction_refunds WHERE status='completed'", "3")
            wait("SELECT count(*) FROM transactions WHERE payment_link_sent_at IS NOT NULL", "1")
            wait("SELECT count(*) FROM transactions WHERE private_payment_email_sent_at IS NOT NULL", "1")
            wait("SELECT count(*) FROM subscription_lifecycle_reconciliations WHERE attempt_count=1", "1")
            wait("SELECT count(*) FROM payment_reconciliations WHERE status='active'", "3")
            fixture.request("billing", cb.REQUEUE, {}, credential=cb.CREDENTIAL)
            assert query("SELECT count(*) FROM payment_reconciliations WHERE status='pending'") == "1"
        # The first owner has stopped. Make the failed call due for the next owner.
        initial = state()
        assert initial["voucher"] == ["0"]
        query("UPDATE subscription_lifecycle_reconciliations SET next_attempt_at=now(),last_attempt_at=now()-interval '6 minutes'")
        with service("billing", second, capture=logs):
            wait("SELECT count(*) FROM payment_reconciliations WHERE status='active'", "4")
            wait("SELECT count(*) FROM subscription_lifecycle_reconciliations WHERE attempt_count=2", "1")
            wait("SELECT count(*) FROM transactions WHERE reminder_count=1", "1")
            cb.callback("order-5")
            cb.callback("order-5")
        handoff = state()
        if handoff["lifecycle"][0].startswith("resume|processing|"):
            # Go compares a nanosecond timestamp with a PostgreSQL microsecond timestamp.
            query("UPDATE subscription_lifecycle_reconciliations SET last_attempt_at=now()-interval '6 minutes'")
            with service("billing", first, capture=logs):
                wait("SELECT count(*) FROM subscription_lifecycle_reconciliations WHERE status='active'", "1")
        assert len(fixture.CALLS) == 1
        assert len(fixture.EMAILS) == 4
        assert query("SELECT current_uses FROM vouchers WHERE code='SAVE'") == "1"
        assert query("SELECT count(*) FROM payment_reconciliations WHERE transaction_id='%s'" % uid(6)) == "0"
        assert query("SELECT count(*) FROM ledger_entries") == "3"
    return {"initial": initial, "handoff": handoff, "state": state(), "metrics": [line for line in logs if line.startswith("billing worker=")]}


if __name__ == "__main__":
    sink = ThreadingHTTPServer(("127.0.0.1", 19091), Sink)
    threading.Thread(target=sink.serve_forever, daemon=True).start()
    try:
        print(json.dumps(run(*sys.argv[1:]), indent=2, sort_keys=True))
    finally:
        sink.shutdown()
        sink.server_close()
