"""Check grace, stale claims and late payment on an independent operator fixture."""
import json
import sys
import threading
from http.server import ThreadingHTTPServer

from workers import fixture, query, wait, service, Sink, cb, uid


def run(binary):
    fixture.ENV.update(ACADEMIC_SERVICE_URL="http://127.0.0.1:19091",
                       BILLING_WORKERS_ENABLED="true", SUBSCRIPTION_WORKER_ENABLED="true")
    query(f"""UPDATE subscriptions SET status='active',next_billing_date=current_date-8;
        DELETE FROM subscription_lifecycle_reconciliations;
        UPDATE transactions SET subscription_id='{uid(90)}',billing_period_start=current_date-8,
            payment_intent_id='ref-order-504' WHERE id='{uid(504)}'""")
    result = {}
    with service("billing", binary):
        wait("SELECT status FROM subscriptions", "suspended")
        result["overdue"] = query("SELECT status FROM subscriptions")
        assert query("SELECT desired_action FROM subscription_lifecycle_reconciliations") == "suspend"
        assert not fixture.CALLS
        cb.callback("order-504")
        result["latePayment"] = query("SELECT status FROM subscriptions")
        assert result["latePayment"] == "active"
        assert query("SELECT desired_action FROM subscription_lifecycle_reconciliations") == "resume"
        assert query("SELECT count(*) FROM payment_reconciliations WHERE transaction_id='%s'" % uid(504)) == "0"
        assert query("SELECT count(*) FROM ledger_entries") == "3"
    query(f"""UPDATE subscriptions SET next_billing_date=current_date;
        UPDATE transactions SET subscription_id='{uid(90)}',billing_period_start=current_date,
            status='creating',invoice_claimed_at=now(),checkout_session_url=NULL,payment_intent_id=NULL
            WHERE id='{uid(503)}'""")
    with service("billing", binary):
        assert not fixture.CALLS
    query("UPDATE transactions SET invoice_claimed_at=now()-interval '11 minutes' WHERE status='creating'")
    with service("billing", binary):
        wait("SELECT status FROM transactions WHERE merchant_order_id='order-503'", "pending")
        assert len(fixture.CALLS) == 1
    result["staleClaim"] = query("SELECT status FROM transactions WHERE merchant_order_id='order-503'")
    result["inquiries"] = len(fixture.CALLS)
    print(json.dumps(result))


if __name__ == "__main__":
    sink = ThreadingHTTPServer(("127.0.0.1", 19091), Sink)
    threading.Thread(target=sink.serve_forever, daemon=True).start()
    try:
        run(sys.argv[1])
    finally:
        sink.shutdown()
        sink.server_close()
