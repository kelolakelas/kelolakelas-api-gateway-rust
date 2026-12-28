"""Run the browser smoke with a clean, migrated and seeded all-Rust fixture."""
from contextlib import ExitStack
from http.server import ThreadingHTTPServer
from pathlib import Path
import subprocess
import sys
import threading
import time

from gate import Provider, deliver, fixture, reconcile, service, sql, uid


def run(identity, gateway, academic, billing, chat):
    with ExitStack() as stack:
        sink = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", 19091), Provider))
        threading.Thread(target=sink.serve_forever, daemon=True).start()
        stack.callback(sink.shutdown)
        for name, binary in [("identity", identity), ("academic", academic), ("billing", billing),
                             ("chat", chat), ("gateway", gateway)]:
            stack.enter_context(service(name, binary))
        fixture.get("identity", "/health")
        fixture.auth("auth/register", dict(email=fixture.EMAIL, password=fixture.PASSWORD,
                     first_name="Fixture", last_name="Parent", is_parent=True), status=201)
        sql("identity", f"""UPDATE users SET password_hash=(SELECT password_hash FROM users
            WHERE email='{fixture.EMAIL}') WHERE id='{uid(11)}'""")
        now = int(time.time())
        creator = fixture.token(iat=now, exp=now+3600, user_id=uid(10), tenant_id=uid(1),
                                member_id=uid(41), role_id=sql("identity", "SELECT id FROM roles WHERE name='Creator' AND tenant_id IS NULL"))
        parent = fixture.token(iat=now, exp=now+3600, user_id=uid(11), is_parent=True)
        group = fixture.request("gateway", "/api/v1/classes/with-category", {
            "category": {"name": "Fixture"},
            "class": dict(name="Group", type="group", price=10000, is_published=True, enrollment_status="open"),
            "schedules": [dict(tutor_id=uid(42), capacity=2, day_of_week=1, start_time="15:00:00", end_time="16:00:00")],
            "teacher_ids": [uid(42)]}, creator, 201, key="fixture-wizard")
        student = fixture.request("gateway", "/api/v1/students", dict(first_name="One", parent_id=uid(11),
                                  date_of_birth="2016-01-01"), parent, 201)
        fixture.request("chat", "/internal/notifications", dict(tenant_id=uid(1), parent_user_id=uid(11),
                        body="Fixture notification", idempotency_key="academic-notification/fixture"),
                        expected=201, credential=fixture.ENV["INTERNAL_SERVICE_CREDENTIAL"])
        with subprocess.Popen(["node", Path(__file__).with_suffix(".cjs"), group["class"]["id"],
                               student["id"], group["schedules"][0]["id"]], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, text=True) as browser:
            try:
                for line in browser.stdout:
                    print(line, end="", flush=True)
                    if line.startswith("Catalog and checkout OK"):
                        order = sql("billing", "SELECT merchant_order_id FROM transactions")
                        deliver(order, "VA", 200)
                        deliver(order, "VA", 200)
                        reconcile(1)
                        browser.stdin.write("paid\n")
                        browser.stdin.flush()
                        browser.stdin.close()
                assert browser.wait(timeout=10) == 0
            finally:
                if browser.poll() is None:
                    browser.kill()


if __name__ == "__main__":
    run(*sys.argv[1:])
