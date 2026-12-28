"""Run against fresh, isolated Go-migrated billing and academic databases."""
import concurrent.futures
import hashlib
import hmac
import http.client
import json
import os
import sys
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from checkout import parity as fixture

sql, uid, service = fixture.sql, fixture.uid, fixture.service
fixture.PORTS["academic"] = 18081
fixture.ENV.update(
    DB_PASSWORD=os.getenv("PGPASSWORD", ""),
    ACADEMIC_SERVICE_URL="http://127.0.0.1:18081",
    BILLING_SERVICE_URL="http://127.0.0.1:18082",
    SESSION_GENERATION_WORKER_ENABLED="false",
    SESSION_REMINDER_WORKER_ENABLED="false",
    PARENT_NOTIFICATION_WORKER_ENABLED="false",
    PRIVATE_REQUEST_CHAT_WORKER_ENABLED="false",
    PAYMENT_RECONCILIATION_MAX_ATTEMPTS="2",
)
CREDENTIAL = fixture.ENV["INTERNAL_SERVICE_CREDENTIAL"]
WEBHOOK = "/api/v1/billing/webhooks/duitku"
REQUEUE = "/internal/billing/reconciliations/requeue"


def signature(message):
    return hmac.new(b"fixture", message.encode(), hashlib.sha256).hexdigest()


class Provider(fixture.Sink):
    def do_POST(self):
        if self.path != "/sandbox/transactionStatus":
            return super().do_POST()
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        order = data["merchantOrderId"]
        assert data == dict(merchantCode="fixture", merchantOrderId=order,
                            signature=signature("fixture" + order))
        if order.endswith("-slow"):
            time.sleep(1.6)
        result = dict(merchantOrderId=order, amount="10000", reference="ref-" + order,
                      statusCode="00")
        if order.endswith("-wrong"):
            result["reference"] = "unexpected"
        if order.endswith("-pending"):
            result["statusCode"] = "01"
        body = json.dumps(result).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except BrokenPipeError:
            pass


def post(path, data, status, form=False, credential=None, *, port=18082):
    headers = {"Content-Type": "application/x-www-form-urlencoded" if form else "application/json",
               "X-Request-ID": "callback-test"}
    if credential:
        headers["X-Internal-Service-Credential"] = credential
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    conn.request("POST", path, urlencode(data) if form else json.dumps(data), headers)
    response = conn.getresponse()
    payload = json.loads(response.read())
    conn.close()
    assert response.status == status, (path, data.get("merchantOrderId"), status, response.status, payload)
    if path == WEBHOOK:
        messages = {200: "Webhook processed successfully", 400: "Invalid webhook payload",
                    401: "Invalid Duitku callback signature", 404: "Transaction not found",
                    500: "Failed to process webhook"}
        assert payload == dict(status="success" if status == 200 else "error", message=messages[status]), payload
    return payload.get("data")


def callback(order, code="00", status=200, form=False, amount="10000", invalid=False, *, port=18082):
    payload = dict(merchantCode="fixture", merchantOrderId=order, amount=amount, resultCode=code,
                   signature="bad" if invalid else signature("fixture" + amount + order),
                   paymentCode="NQ", reference="ref-" + order)
    post(WEBHOOK, payload, status, form, port=port)


def seed(n, suffix="", status="pending", sandbox=False, missing=False):
    order = "order-" + str(n) + suffix
    if not missing:
        sql("academic", f"""INSERT INTO students(id,parent_id,first_name,last_name)
            VALUES ('{uid(n)}','{uid(1)}','Fixture','Student');
            INSERT INTO enrollments(id,tenant_id,student_id,class_id,status)
            VALUES ('{uid(n)}','{uid(2)}','{uid(n)}','{uid(3)}','pending')""")
    sql("billing", f"""INSERT INTO transactions(id,merchant_order_id,tenant_id,parent_id,student_id,
            enrollment_id,subtotal_amount,gross_amount,platform_fee,net_amount,currency,status,
            is_sandbox,billing_email,payment_intent_id,expired_at)
            VALUES ('{uid(n)}','{order}','{uid(2)}','{uid(1)}','{uid(n)}','{uid(n)}',
            10000,10000,100,9900,'IDR','{status}',{sandbox},'fixture@example.test','ref-{order}',
            CASE WHEN '{status}'='expired' THEN now() END)""")
    return order


def state(n):
    return sql("billing", f"""SELECT t.status,coalesce(r.kind,'-'),coalesce(r.status,'-'),
        coalesce(r.attempt_count,0),count(l.id) FROM transactions t
        LEFT JOIN payment_reconciliations r ON t.id=r.transaction_id
        LEFT JOIN ledger_entries l ON t.id=l.reference_id WHERE t.id='{uid(n)}'
        GROUP BY t.status,r.kind,r.status,r.attempt_count""")


def exercise(billing, academic, other, offset):
    start = len(fixture.EMAILS)
    balance = int(sql("billing", "SELECT coalesce(sum(available_balance),0) FROM wallets"))
    with service("academic", academic, SERVER_SHUTDOWN_TIMEOUT_SECONDS="45"):
        with service("billing", billing):
            order = seed(offset)
            post(WEBHOOK, {}, 400)
            callback(order, invalid=True, status=401)
            callback(order, amount="99", status=500)
            callback("missing", status=404)
            for suffix in ("-wrong", "-pending", "-slow"):
                rejected = seed(offset + {"-wrong": 1, "-pending": 2, "-slow": 3}[suffix], suffix)
                callback(rejected, status=500)
            callback(order, "99")
            assert state(offset) == "pending|-|-|0|0"
            callback(order, form=True)
            callback(order, "02")
            assert state(offset) == "paid|activation|active|1|1", state(offset)
            assert sql("academic", f"SELECT status FROM enrollments WHERE id='{uid(offset)}'") == "active"
            late = seed(offset+4, status="expired")
            callback(late, "01")
            callback(late)
            assert state(offset+4) == "paid|activation|active|1|1"
            assert sql("billing", f"SELECT expired_at IS NOT NULL FROM transactions WHERE id='{uid(offset+4)}'") == "t"
            failed = seed(offset+5)
            callback(failed, "01")
            callback(failed, "02")
            assert state(offset+5) == "failed|release|pending|0|0"
            sandbox = seed(offset+6, sandbox=True)
            callback(sandbox)
            assert state(offset+6) == "paid|activation|active|1|0"
            refunded = seed(offset+7, status="refunded")
            callback(refunded, "02")
            assert state(offset+7) == "refunded|-|-|0|0"
            unavailable = seed(offset+8, missing=True)
            callback(unavailable)
            assert state(offset+8) == "paid|activation|pending|1|1", state(offset+8)
            sql("billing", f"""UPDATE payment_reconciliations SET status='processing',
                last_attempt_at=now()-interval '6 minutes' WHERE transaction_id='{uid(offset+8)}'""")
        with service("billing", other):
            callback(order)
            assert state(offset) == "paid|activation|active|1|1"
            callback(unavailable)
            assert state(offset+8) == "paid|activation|terminal_failed|2|1", state(offset+8)
            post(REQUEUE, {}, 401, credential="wrong")
            assert post(REQUEUE, {}, 200, credential=CREDENTIAL)["requeued"] == 1
            assert post(REQUEUE, {}, 200, credential=CREDENTIAL)["requeued"] == 0
            parallel = seed(offset+9)
            with concurrent.futures.ThreadPoolExecutor(6) as pool:
                list(pool.map(lambda _: callback(parallel), range(6)))
            assert state(offset+9).endswith("|1") and state(offset+9).startswith("paid|activation|active|")
            assert int(sql("billing", "SELECT sum(available_balance) FROM wallets")) == balance+39600
            assert len(fixture.EMAILS)-start == 6, len(fixture.EMAILS)-start
            renewal = seed(offset+10, sandbox=True)
            sql("billing", f"""INSERT INTO subscriptions(id,enrollment_id,tenant_id,parent_id,student_id,
                billing_cycle,next_billing_date,status,billing_email,parent_name,class_name,amount)
                VALUES ('{uid(offset+11)}','{uid(offset+12)}','{uid(2)}','{uid(1)}','{uid(offset+10)}',
                'monthly','2026-01-31','suspended','fixture@example.test','Parent','Class',10000);
                UPDATE transactions SET enrollment_id='{uid(offset+12)}',subscription_id='{uid(offset+11)}',
                billing_period_start='2026-01-31' WHERE id='{uid(offset+10)}'""")
            callback(renewal)
            assert state(offset+10) == "paid|-|-|0|0"
            assert sql("billing", f"""SELECT s.status,s.next_billing_date,r.desired_action,r.status FROM subscriptions s
                JOIN subscription_lifecycle_reconciliations r ON r.subscription_id=s.id WHERE s.id='{uid(offset+11)}'""") == "active|2026-03-03|resume|pending"
    print("Callback", offset, "OK: signed, invalid, timeout, late, replay, refund, sandbox, lease, requeue, parallel", flush=True)


def main(go, rust, academic_go, academic_rust):
    sql("academic", f"""INSERT INTO categories(id,tenant_id,name) VALUES ('{uid(4)}','{uid(2)}','Fixture');
        INSERT INTO classes(id,tenant_id,category_id,name,type,price)
        VALUES ('{uid(3)}','{uid(2)}','{uid(4)}','Fixture','group',10000)""")
    with ThreadingHTTPServer(("127.0.0.1", 19091), Provider) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            for i, (billing, academic) in enumerate(((go, academic_go), (rust, academic_go),
                                                       (go, academic_rust), (rust, academic_rust))):
                exercise(billing, academic, rust if billing == go else go, 1000+i*20)
        finally:
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    main(*sys.argv[1:])
