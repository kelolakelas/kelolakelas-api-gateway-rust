"""Crash after provider acceptance and before acknowledgement, then take over the lease."""
import subprocess
import sys
import tempfile
import threading
from http.server import ThreadingHTTPServer

from workers import fixture, query, wait, service, Sink, uid

accepted = threading.Event()
release = threading.Event()


class Mail(Sink):
    def do_POST(self):
        if self.path == "/emails" and not accepted.is_set():
            size = int(self.headers["Content-Length"])
            self.rfile.read(size)
            fixture.EMAILS.append(({}, self.headers["Idempotency-Key"]))
            accepted.set()
            release.wait(10)
        else:
            super().do_POST()


def run(first, second):
    env = dict(fixture.ENV, PORT="18082", DB_NAME="billing", BILLING_WORKERS_ENABLED="true")
    with tempfile.TemporaryDirectory() as cwd:
        proc = subprocess.Popen([first], cwd=cwd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            assert accepted.wait(8)
            assert query("SELECT count(*) FROM transactions WHERE private_payment_email_claimed_at IS NOT NULL") == "1"
        finally:
            proc.kill()
            proc.wait()
            release.set()
    with service("billing", second, BILLING_WORKERS_ENABLED="true"):
        assert query("SELECT count(*) FROM transactions WHERE private_payment_email_sent_at IS NOT NULL") == "0"
    query("UPDATE transactions SET private_payment_email_claimed_at=now()-interval '11 minutes' WHERE private_schedule_request")
    with service("billing", second, BILLING_WORKERS_ENABLED="true"):
        wait("SELECT count(*) FROM transactions WHERE private_payment_email_sent_at IS NOT NULL", "1")
    keys = [key for _, key in fixture.EMAILS]
    assert len(keys) == 2 and keys[0] == keys[1] and keys[0].startswith("private-payment/"+uid(503)+"/")
    print("private-email: two requests, one idempotency key, one persisted acknowledgement")


if __name__ == "__main__":
    sink = ThreadingHTTPServer(("127.0.0.1", 19091), Mail)
    threading.Thread(target=sink.serve_forever, daemon=True).start()
    try:
        run(*sys.argv[1:])
    finally:
        sink.shutdown()
        sink.server_close()
