"""KEL-242. Use only disposable, freshly migrated databases and loopback peers."""
from contextlib import ExitStack
import http.client
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sys
import threading
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from callback import parity as cb

fixture = cb.fixture
sql, uid, service = fixture.sql, fixture.uid, fixture.service
fixture.PORTS.update(gateway=18000, chat=18083)
callback_path = "/api/v1/billing/webhooks/duitku"
fixture.ENV.update(
    APP_URL="http://127.0.0.1:18300", IDENTITY_SERVICE_URL="http://127.0.0.1:18080",
    CHAT_SERVICE_URL="http://127.0.0.1:18083",
    DUITKU_CALLBACK_URL="http://127.0.0.1:18000" + callback_path,
    DUITKU_API_BASE_URL="http://127.0.0.1:19091/local",
    SERVER_SHUTDOWN_TIMEOUT_SECONDS="45", RATE_LIMIT_PUBLIC_REQUESTS="1000",
    RATE_LIMIT_PROTECTED_REQUESTS="1000", BILLING_WORKERS_ENABLED="true",
    PAYMENT_RECONCILIATION_WORKER_ENABLED="true",
)


class Provider(cb.Provider):
    def do_POST(self):
        # Exercise the credit path against the loopback provider. Only a URL
        # containing "sandbox" suppresses the wallet credit in the services.
        self.path = self.path.replace("/local/", "/sandbox/")
        super().do_POST()


def deliver(order, method, expected):
    fields = dict(merchantCode="fixture", merchantOrderId=order, amount="10000",
                  resultCode="00", signature=cb.signature("fixture10000" + order),
                  paymentCode=method, reference="ref-" + order)
    client = http.client.HTTPConnection("127.0.0.1", 18000, timeout=15)
    client.request("POST", callback_path, urlencode(fields),
                   {"Content-Type": "application/x-www-form-urlencoded", "X-Request-ID": "fixture-http"})
    response = client.getresponse()
    response.read()
    client.close()
    assert response.status == expected, (order, response.status, expected)


def invoice(n, method):
    order = uid(n)
    sql("academic", f"""INSERT INTO students(id,parent_id,first_name,last_name)
        VALUES ('{order}','{uid(12)}','Fixture','Student');
        INSERT INTO enrollments(id,tenant_id,student_id,class_id,status)
        VALUES ('{order}','{uid(1)}','{order}','{uid(3)}','pending')""")
    body = dict(fixture.payment(n, method), student_id=order, class_id=uid(3))
    result = fixture.billing("transactions", body, 201)
    assert result["transaction_id"] == order
    return body, result


def reconcile(count):
    expected = f"IDR|{count}|{count * 10000}|{count * 10000}|{count * 10000}|{count * 10000}"
    observed = sql("billing", f"""SELECT t.currency,count(*),sum(t.gross_amount),sum(t.net_amount),
        sum(l.amount),w.available_balance FROM transactions t
        JOIN wallets w ON w.tenant_id=t.tenant_id
        JOIN ledger_entries l ON l.wallet_id=w.id AND l.reference_id=t.id
        WHERE t.tenant_id='{uid(1)}' AND t.status='paid' AND l.entry_type='payment_received'
        GROUP BY t.currency,w.available_balance""")
    assert observed == expected, (observed, expected)
    assert sql("billing", "SELECT count(*) FROM transactions") == str(count)
    assert sql("billing", "SELECT count(*) FROM ledger_entries") == str(count)
    assert sql("academic", "SELECT count(*) FROM enrollments WHERE status='active'") == str(count)
    assert sql("billing", "SELECT count(*) FROM payment_reconciliations WHERE status='active'") == str(count)
    assert len(fixture.CALLS) == len(fixture.EMAILS) == count
    print(json.dumps(dict(currency="IDR", invoices=count, ledger=count, available=count * 10000,
                          enrollment=count, inquiries=len(fixture.CALLS), emails=len(fixture.EMAILS))), flush=True)


def switch(go, rust, start):
    # Wait for process exit before starting the next owner. The gateway stays up.
    with service("billing", go):
        first = [invoice(start + i, method) for i, method in enumerate(("VA", "NQ"))]
    deliver(uid(start), "VA", 502)
    with service("billing", rust):
        for body, result in first:
            assert fixture.billing("transactions", dict(body, payment_method="VC"), 201) == result
            deliver(body["enrollment_id"], body["payment_method"], 200)
        second = [invoice(start + i, method) for i, method in enumerate(("SP", "VC"), 2)]
    deliver(uid(start + 2), "SP", 502)
    with service("billing", go):
        for body, result in second:
            assert fixture.billing("transactions", body, 201) == result
            deliver(body["enrollment_id"], body["payment_method"], 200)
        for body, _ in first + second:
            deliver(body["enrollment_id"], body["payment_method"], 200)
        for call, (body, _) in zip(fixture.CALLS[start-1000:], first + second, strict=True):
            assert call["paymentMethod"] == body["payment_method"]
            assert call["merchantOrderId"] == body["enrollment_id"]
            assert call["paymentAmount"] == 10000 and call["callbackUrl"] == fixture.ENV["DUITKU_CALLBACK_URL"]
        reconcile(start - 996)


def run(identity, gateway, academic_go, academic_rust, go, rust, chat):
    sql("academic", f"""INSERT INTO categories(id,tenant_id,name) VALUES ('{uid(4)}','{uid(1)}','Fixture');
        INSERT INTO classes(id,tenant_id,category_id,name,type,price)
        VALUES ('{uid(3)}','{uid(1)}','{uid(4)}','Fixture','group',10000)""")
    with ExitStack() as stack:
        sink = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", 19091), Provider))
        threading.Thread(target=sink.serve_forever, daemon=True).start()
        stack.callback(sink.shutdown)
        for name, binary in [("identity", identity), ("chat", chat), ("gateway", gateway)]:
            stack.enter_context(service(name, binary))
            if name == "identity":
                fixture.get("identity", "/health")
        for start, academic in [(1000, academic_go), (1004, academic_rust)]:
            with service("academic", academic):
                switch(go, rust, start)


if __name__ == "__main__":
    run(*sys.argv[1:])
