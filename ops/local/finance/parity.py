"""Run in a disposable, migrated PostgreSQL 16 fixture with identity.sql and billing.sql loaded."""
import base64
import contextlib
import concurrent.futures
import hashlib
import hmac
import http.client
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time

SECRET = b"isolated-parity-fixture"
DB_PORT = os.environ["KEL_FIXTURE_PG_PORT"]
ENV = dict(PATH=os.environ["PATH"], DB_HOST="127.0.0.1", DB_PORT=DB_PORT, DB_USER="postgres", DB_PASSWORD=os.getenv("PGPASSWORD", ""),
           DB_SSLMODE="disable", JWT_SECRET=SECRET.decode(), PLATFORM_FACTOR_KEY="a"*64,
           INTERNAL_SERVICE_CREDENTIAL="isolated-fixture", IDENTITY_GRPC_HOST="127.0.0.1:50051",
           SUBSCRIPTION_WORKER_ENABLED="false", PAYMENT_RECONCILIATION_WORKER_ENABLED="false",
           TRANSACTION_EXPIRY_WORKER_ENABLED="false", GIN_MODE="release",
           REDIS_HOST="127.0.0.1", REDIS_PORT="16379", SERVER_READ_HEADER_TIMEOUT_SECONDS="1",
           SERVER_IDLE_TIMEOUT_SECONDS="1", SERVER_SHUTDOWN_TIMEOUT_SECONDS="2")
PORTS = {"identity": 18080, "billing": 18082}


def uid(n):
    return f"00000000-0000-4000-8000-{n:012}"


def token(**claims):
    def encode(data):
        return base64.urlsafe_b64encode(data).rstrip(b"=")
    message = b".".join(encode(json.dumps(x).encode()) for x in ({"alg":"HS256"}, claims))
    return (message+b"."+encode(hmac.digest(SECRET, message, "sha256"))).decode()


@contextlib.contextmanager
def service(name, binary, *, capture=None, **extra):
    port = PORTS[name]
    env = dict(ENV, PORT=str(port), DB_NAME=name)
    env.update(extra)
    with tempfile.TemporaryFile() as log, tempfile.TemporaryDirectory() as cwd:
        proc = subprocess.Popen([binary], env=env, cwd=cwd, stdout=log, stderr=log)
        try:
            for _ in range(100):
                if proc.poll() is not None:
                    log.seek(0)
                    raise RuntimeError(log.read().decode()[-600:])
                try:
                    with socket.create_connection(("127.0.0.1",port),timeout=.2):
                        break
                except OSError:
                    time.sleep(.05)
            else:
                raise TimeoutError(name)
            yield
        finally:
            proc.terminate()
            try:
                proc.wait(4)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                raise
        assert proc.returncode == 0, (name,proc.returncode)
        log.seek(0)
        logs = log.read()
        if capture is not None:
            capture.extend(logs.decode().splitlines())
        assert SECRET not in logs and b"never-log-this" not in logs
        if name=="identity":
            assert b"fixture-http" in logs


def get(name, path, auth=None):
    conn = http.client.HTTPConnection("127.0.0.1", PORTS[name], timeout=5)
    headers = {"X-Request-ID":"fixture-http"}
    if auth:
        headers["Authorization"] = "Bearer "+auth
    conn.request("GET",path,headers=headers)
    response = conn.getresponse()
    body = response.read()
    content = response.getheader("Content-Type")
    disposition = response.getheader("Content-Disposition")
    if name=="identity":
        assert response.getheader("X-Request-ID")=="fixture-http"
    conn.close()
    return [response.status,content,disposition,body.decode() if disposition else json.loads(body)]


def bind_failure(binary, port):
    with socket.socket() as busy, tempfile.TemporaryDirectory() as cwd:
        busy.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
        busy.bind(("0.0.0.0", port))
        busy.listen()
        result = subprocess.run([binary], cwd=cwd, env=dict(ENV, PORT="18080", DB_NAME="identity"),
                                capture_output=True, timeout=8)
        assert result.returncode != 0
    for address in (50051,18080):
        with socket.socket() as listener:
            listener.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
            listener.bind(("0.0.0.0",address))


def forced_drain(binary, probe):
    env = dict(ENV, PORT="18080", DB_NAME="identity", SERVER_SHUTDOWN_TIMEOUT_SECONDS="1")
    with tempfile.TemporaryDirectory() as cwd:
        server = subprocess.Popen([binary], cwd=cwd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for _ in range(100):
                try:
                    with socket.create_connection(("127.0.0.1", 50051), timeout=.2):
                        break
                except OSError:
                    time.sleep(.05)
            with subprocess.Popen([probe, "watch"], stdout=subprocess.PIPE, text=True) as watch:
                assert watch.stdout.readline().strip() == "SERVING"
                start = time.monotonic()
                server.terminate()
                assert server.wait(4) != 0 and .8 < time.monotonic() - start < 3
                assert watch.wait(3) == 0
        finally:
            if server.poll() is None:
                server.kill()
                server.wait()


def identity(binary,probe):
    forced_drain(binary, probe)
    for port in (18080,50051):
        bind_failure(binary,port)
    for key,value in (("JWT_SECRET"," "),("PLATFORM_FACTOR_KEY","ab"),("RESEND_BASE_URL","http://example.org")):
        with tempfile.TemporaryDirectory() as cwd:
            env=dict(ENV,PORT="18080",DB_NAME="identity")
            env[key]=value
            result=subprocess.run([binary],cwd=cwd,env=env,capture_output=True,timeout=8)
            assert result.returncode!=0
    with service("identity",binary):
        healthy=get("identity","/ready")
        assert healthy[3]["status"]=="healthy"

    with service("identity",binary,REDIS_PORT="16378"):
        result = {"healthy":healthy,"health":get("identity","/health?secret=never-log-this"),
                  "ready":get("identity","/ready"),
                  "grpc":subprocess.check_output([probe],text=True,timeout=5).strip()}
        assert result["ready"][3]["status"]=="degraded"
        assert result["grpc"]=="SERVING"
        assert result["health"][0]==200 and result["ready"][0]==200
        with socket.create_connection(("127.0.0.1", PORTS["identity"]),timeout=4) as sock:
            sock.sendall(b"GET /health HTTP/1.1\r\nHost: x\r\n")
            start=time.monotonic()
            assert sock.recv(1)==b"" and .75<time.monotonic()-start<3
        conn = http.client.HTTPConnection("127.0.0.1", PORTS["identity"], timeout=4)
        conn.request("GET","/health")
        conn.getresponse().read()
        time.sleep(1.3)
        assert conn.sock.recv(1)==b""
        conn.close()
        return result


def snapshot():
    data=subprocess.check_output(["pg_dump","--data-only","--no-owner","--no-privileges",
        "--host=127.0.0.1","--port="+DB_PORT,"--username=postgres","billing"])
    return hashlib.sha256(b"\n".join(x for x in data.splitlines() if not x.startswith(b"\\restrict") and not x.startswith(b"\\unrestrict"))).hexdigest()


def billing(binary, empty=False, balance=9007199254740993, **extra):
    tenant=token(tenant_id=uid(1),role_id=uid(20),member_id=uid(41))
    other=token(tenant_id=uid(2),role_id=uid(20),member_id=uid(42))
    parent=token(is_parent=True,user_id=uid(11))
    denied=token(tenant_id=uid(1),role_id=uid(20),member_id=uid(42))
    base="/api/v1/billing/"
    cases={
        "transactions":[("transactions",tenant,200),("transactions?page_size=2",parent,200),
          ("transactions?search=intent-1&date_by=paid_at&date_to=2026-01-02",tenant,200),
          ("transactions?date_to=2026-01-01&status=pending",tenant,200),
          ("transactions?date_by=other",tenant,400),("transactions?page_size=101",tenant,400),
          ("transactions",denied,403),("transactions",None,401),("transactions","bad",401)],
        "detail":[("transactions/"+uid(n),tenant,200) for n in (1,503,504)]+[
          ("transactions/"+uid(505),tenant,404),("transactions/"+uid(506),tenant,404),
          ("transactions/"+uid(2),parent,404),("transactions/"+uid(1),parent,200),
          ("transactions/bad",tenant,400)],
        "summary":[("transactions/summary?from=2026-01-02&to=2026-01-02",tenant,200),
          ("transactions/summary?from=2026-01-03&to=2026-01-03",tenant,200),
          ("transactions/summary?from=2024-01-01&to=2026-01-02",tenant,400),
          ("transactions/summary",parent,403)],
        "export":[("transactions/export?date_from=2026-01-02&date_to=2026-01-02",tenant,200),
          ("transactions/export?date_by=created_at&status=pending&date_from=2026-01-01&date_to=2026-01-01",tenant,200),
          ("transactions/export?date_from=",tenant,400),("transactions/export",parent,403)],
        "wallet":[("wallet",tenant,200),("wallet",other,200),("wallet",parent,403)],
        "ledger":[("ledger?page_size=1",tenant,200),("ledger?page=2&page_size=1",tenant,200),
          ("ledger",other,200),("ledger",parent,403)]}
    result={}
    with service("billing",binary,**extra):
        if empty:
            cases.pop("detail")
        for name,requests in cases.items():
            result[name]=[]
            for path,auth,status in requests:
                response=get("billing",base+path,auth)
                assert response[0]==status,(path,response)
                result[name].append(response)
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
            requests_in_flight=[executor.submit(get,"billing",base+"wallet",tenant) for _ in range(4)]
            assert all(f.result()==result["wallet"][0] for f in requests_in_flight)
    if empty:
        return result
    assert len(result["export"][0][3].splitlines())==503
    assert result["wallet"][0][3]["data"]["available_balance"]==balance
    return result


def compare(issue, expected,actual):
    for key,value in expected.items():
        assert actual[key]==value,(key,str(value)[:400],str(actual[key])[:400])
        digest=hashlib.sha256(json.dumps(value,sort_keys=True).encode()).hexdigest()
        print(issue,key,"expected=actual",digest,flush=True)


if __name__=="__main__":
    go_id,rust_id,go_bill,rust_bill,probe=map(lambda p:str(Path(p).resolve()),sys.argv[1:])
    compare("KEL-243",identity(go_id,probe),identity(rust_id,probe))
    before=snapshot()
    for binary in (go_bill,rust_bill):
        with service("billing",binary,IDENTITY_GRPC_HOST="127.0.0.1:50051"):
            response=get("billing","/api/v1/billing/wallet",token(tenant_id=uid(1),role_id=uid(20),member_id=uid(41)))
            assert response[0]==503
    with service("identity",go_id):
        expected=billing(go_bill)
        assert before==snapshot()
        actual=billing(rust_bill)
        assert before==snapshot()
    compare("KEL-256",expected,actual)
    print("Billing state unchanged",before)
