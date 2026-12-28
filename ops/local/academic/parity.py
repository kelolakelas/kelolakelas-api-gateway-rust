"""KEL-240 and KEL-242 local peers. Use independent disposable fixture databases."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import datetime
from zoneinfo import ZoneInfo
from http.server import ThreadingHTTPServer
import http.client
import json
from pathlib import Path
import sys
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from callback import parity as cb
from checkout import parity as fixture

sql, uid, service = fixture.sql, fixture.uid, fixture.service
fixture.PORTS.update(gateway=18000, chat=18083)
fixture.ENV.update(
    APP_URL="http://127.0.0.1:18300", IDENTITY_SERVICE_URL="http://127.0.0.1:18080",
    ACADEMIC_SERVICE_URL="http://127.0.0.1:18081", BILLING_SERVICE_URL="http://127.0.0.1:18082",
    CHAT_SERVICE_URL="http://127.0.0.1:18083", SERVER_SHUTDOWN_TIMEOUT_SECONDS="45",
    RATE_LIMIT_PUBLIC_REQUESTS="1000", RATE_LIMIT_PROTECTED_REQUESTS="1000",
    DUITKU_CALLBACK_URL="http://127.0.0.1:18000/api/v1/billing/webhooks/duitku",
)
BASE = "/api/v1/"
now = int(time.time())
claims = dict(iat=now, exp=now+3600)


def member(role, user, mid):
    role_id = sql("identity", f"SELECT id FROM roles WHERE name='{role}' AND tenant_id IS NULL")
    return fixture.token(**claims, user_id=uid(user), tenant_id=uid(1), member_id=uid(mid), role_id=role_id)


def request(path, auth, body=None, method=None, expected=200, key=None):
    client = http.client.HTTPConnection("127.0.0.1", 18000, timeout=45)
    headers = {"X-Request-ID": "fixture-http", "Authorization": "Bearer "+auth,
               "Content-Type": "application/json"}
    if key:
        headers["Idempotency-Key"] = key
    method = method or ("GET" if body is None else "POST")
    client.request(method, BASE+path, json.dumps(body) if body is not None else None, headers)
    response = client.getresponse()
    raw = response.read()
    client.close()
    data = json.loads(raw) if raw else {}
    if response.status != expected:
        raise RequestError(method, path, response.status, data.get("message"))
    return data.get("data")


def prepare(creator, parent):
    today = datetime.now(ZoneInfo("Asia/Jakarta")).date()
    schedule = dict(tutor_id=uid(42), capacity=1, day_of_week=today.isoweekday(),
                    start_time="15:00:00", end_time="16:00:00")
    payload = dict(category={"name": "Fixture"}, class_=dict(name="Group", type="group", price=10000,
                   is_published=True, enrollment_status="open"), schedules=[schedule], teacher_ids=[uid(42)])
    payload["class"] = payload.pop("class_")
    group = request("classes/with-category", creator, payload, expected=201, key="wizard")
    same = request("classes/with-category", creator, payload, expected=201, key="wizard")
    assert same["class"]["id"] == group["class"]["id"]
    category = group["class"]["category_id"]
    private = request("classes/with-category", creator, dict(category_id=category,
            teacher_ids=[uid(42)], **{"class": dict(name="Private", type="private", price=10000,
                    is_published=True, enrollment_status="open", private_slot_limit=1)}), expected=201, key="private")
    students = [request("students", parent, dict(first_name=name, parent_id=uid(11), date_of_birth="2016-01-01"), expected=201)["id"]
                for name in ("One", "Two", "Three")]
    return group, private, students


class RequestError(AssertionError):
    pass


def race(path, parent, payload, students):
    def buy(index):
        body = dict(payload, student_id=students[index])
        try:
            return request(path, parent, body, expected=201, key=f"seat-{index}"), body
        except RequestError as error:
            if error.args[2:] != (409, "schedule capacity is full"):
                raise
            return None

    with ThreadPoolExecutor(2) as pool:
        winners = [result for result in pool.map(buy, (0, 1)) if result]
    assert len(winners) == 1
    return winners[0]


def run(identity, gateway, go, rust, billing, chat):
    creator = member("Creator", 10, 41)
    teacher = member("Teacher", 12, 42)
    parent = fixture.token(**claims, user_id=uid(11), is_parent=True, email="parent@example.test")
    with ExitStack() as stack:
        sink = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", 19091), cb.Provider))
        threading.Thread(target=sink.serve_forever, daemon=True).start()
        stack.callback(sink.shutdown)
        for name, binary in [("identity", identity), ("billing", billing), ("chat", chat), ("gateway", gateway)]:
            stack.enter_context(service(name, binary))
            if name == "identity":
                fixture.get("identity", "/health")
        worker = dict(RESEND_API_KEY="", RESEND_FROM_EMAIL="", PRIVATE_REQUEST_CHAT_WORKER_ENABLED="false",
                      PARENT_NOTIFICATION_WORKER_ENABLED="false", SESSION_GENERATION_WORKER_ENABLED="false",
                      SESSION_REMINDER_WORKER_ENABLED="false")
        with service("academic", go, **worker):
            group, private, students = prepare(creator, parent)
            print("wizard, private and students OK", flush=True)
            group_path = "catalog/classes/"+group["class"]["id"]+"/enrollments"
            payload = dict(student_id=students[0], billing_cycle="monthly", payment_method="VA",
                           schedule_id=group["schedules"][0]["id"])
            first, payload = race(group_path, parent, payload, students)
            key = f"seat-{students.index(payload['student_id'])}"
            assert first["payment"]["transaction_id"] == first["enrollment"]["id"]
            private_path = "catalog/classes/"+private["class"]["id"]+"/schedule-requests"
            slots = [dict(day_of_week=n, start_time="08:00:00", end_time="09:00:00") for n in (1, 2)]
            pending = request(private_path, parent, dict(student_id=students[2], slots=slots,
                              billing_cycle="monthly", payment_method="SP"), expected=201)
            print("group and private request OK", flush=True)
        with service("academic", rust, **worker):
            assert request("classes/"+group["class"]["id"], creator)["id"] == group["class"]["id"]
            assert request(group_path, parent, payload, expected=201, key=key)["payment"] == first["payment"]
            approval = dict(proposal_snapshot=slots, expected_private_slot_limit=1, selected_slot_indexes=[1])
            path = "schedule-requests/"+pending["id"]+"/approve"
            approved = request(path, creator, approval)
            assert request(path, creator, approval)["payment"] == approved["payment"]
            assert len(fixture.CALLS) == 2
            assert [call["paymentMethod"] for call in fixture.CALLS] == ["VA", "SP"]
            assert sql("academic", "SELECT count(*) FROM class_schedules WHERE enrollment_id IS NOT NULL") == "1"
            assert sql("academic", "SELECT approved_slots->0->>'day_of_week' FROM private_schedule_requests") == "2"
            print("readback OK", flush=True)
            for transaction in (first, approved):
                cb.callback(transaction["payment"]["transaction_id"], port=18000)
                cb.callback(transaction["payment"]["transaction_id"], port=18000, form=True)
            assert sql("academic", "SELECT count(*) FROM enrollments WHERE status='active'") == "2"
            assert sql("billing", "SELECT count(*) FROM transactions WHERE status='paid'") == "2"
            assert sql("billing", "SELECT count(*) FROM transactions") == "2"
            assert sql("academic", "SELECT count(*) FROM enrollments") == "2"
            assert sql("billing", "SELECT count(*) FROM payment_reconciliations WHERE status='active'") == "2"
            assert sql("billing", "SELECT count(*) FROM ledger_entries") == "0"
            assert sql("billing", f"SELECT count(*) FROM wallets WHERE tenant_id='{uid(1)}'") == "0"
            enrollment = first["enrollment"]["id"]
            session = group["sessions"][0]["id"]
            att = request("attendance", teacher, dict(enrollment_id=enrollment, session_id=session, status="present"), expected=201)
            report = request("reports", teacher, dict(enrollment_id=enrollment, title="Report", score=85), expected=201)
            print("attendance and report OK", flush=True)
        with service("academic", go, **worker):
            assert request("attendance/"+att["id"], teacher)["status"] == "present"
            assert request("reports/"+report["id"], teacher)["score"] == 85
            assert request("enrollments/"+enrollment, parent)["status"] == "active"
            print("rollback OK", flush=True)


if __name__ == "__main__":
    run(*sys.argv[1:])
