"""Exercise the three Rust callers with healthy, revoked and unavailable Identity."""
from contextlib import ExitStack
from pathlib import Path
import json
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from identity.parity import auth, runtime, rpc


def run(go, rust, academic, billing, chat):
    auth.PORTS.update(academic=18081, chat=18083)
    runtime.PORTS.update(auth.PORTS)
    user = auth.token(user_id=auth.uid(10), tenant_id=auth.uid(1), role_id=auth.uid(20), member_id=auth.uid(41))
    queries = [
        ("academic", "/api/v1/classes/" + auth.uid(99)),
        ("billing", "/api/v1/billing/wallet"),
        ("chat", "/api/v1/chat/conversations"),
    ]
    def calls():
        return [runtime.get(service, path, user)[0] for service, path in queries]

    with ExitStack() as stack:
        stack.enter_context(auth.service("academic", academic, SESSION_GENERATION_WORKER_ENABLED="false",
                                        SESSION_REMINDER_WORKER_ENABLED="false",
                                        PARENT_NOTIFICATION_WORKER_ENABLED="false",
                                        PRIVATE_REQUEST_CHAT_WORKER_ENABLED="false"))
        stack.enter_context(auth.service("billing", billing, BILLING_INVOICE_ENABLED="false"))
        stack.enter_context(auth.service("chat", chat, ACADEMIC_SERVICE_URL="http://127.0.0.1:18081"))
        reports = []
        for binary in (go, rust):
            with auth.service("identity", binary):
                auth.get("identity", "/health")
                assert runtime.get("academic", "/ready")[3]["status"] == "healthy"
                assert runtime.get("academic", "/api/v1/catalog/classes")[0] == 200
                allowed = calls()
                assert allowed == [404, 200, 200], allowed
                rpc.sql("UPDATE tenant_members SET is_active=false WHERE id='%s'" % auth.uid(41))
                try:
                    denied = calls()
                    assert denied == [403, 403, 403], denied
                finally:
                    rpc.sql("UPDATE tenant_members SET is_active=true WHERE id='%s'" % auth.uid(41))
                reports.append(dict(allowed=allowed, denied=denied))
        assert reports[0] == reports[1]
        outage = calls()
        assert outage == [503, 503, 503], outage
        return dict(go=reports[0], rust=reports[1], outage=outage)


if __name__ == "__main__":
    Path(sys.argv[1]).write_text(json.dumps(run(*sys.argv[2:])))
