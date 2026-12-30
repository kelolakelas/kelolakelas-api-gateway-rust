"""KEL-288. Disposable PostgreSQL and Redis only. No Go toolchain or binaries."""
from contextlib import ExitStack, contextmanager
import http.client
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
from uuid import uuid4

from migrations import HEADS, ROOT, cli, database_url, ledger, sql
from seed import seed, snapshot

GATEWAY = ROOT.parents[1]
SERVERS = {
    "identity": ("identity-server", 18080),
    "billing": ("billing-server", 18082),
    "academic": ("academic-server", 18081),
    "chat": ("chat-server", 18083),
    "gateway": ("kel-gateway", 18000),
}
TENANT = "10000000-0000-4000-8000-000000000001"
LEGACY = {"identity": 15, "academic": 1790900005, "billing": 20261002030000, "chat": 2}
DATA = {
    "identity": f"""
        INSERT INTO tenants(id,name) VALUES ('{TENANT}','Fixture tenant');
        INSERT INTO users(email,password_hash,first_name,last_name)
        VALUES ('legacy@example.test','fixture','Legacy','Member');
        INSERT INTO roles(tenant_id,name) VALUES ('{TENANT}','Custom');
        INSERT INTO role_permissions(role_id,permission_id)
        SELECT r.id,p.id FROM roles r,permissions p WHERE r.name='Custom' AND p.name='role:read';
        INSERT INTO tenant_members(tenant_id,user_id,role_id)
        SELECT '{TENANT}',u.id,r.id FROM users u,roles r WHERE r.name='Custom';
    """,
    "academic": f"INSERT INTO categories(tenant_id,name) VALUES ('{TENANT}','Fixture category')",
    "billing": f"INSERT INTO wallets(tenant_id,available_balance) VALUES ('{TENANT}',1234)",
    "chat": f"""INSERT INTO conversations(id,tenant_id,kind,subject_id,member_user_id,created_by_user_id)
        VALUES (gen_random_uuid(),'{TENANT}','staff',gen_random_uuid(),gen_random_uuid(),gen_random_uuid())""",
}
READ = {
    "identity": """SELECT u.id,u.email,m.id,m.tenant_id,r.id,r.name,p.name FROM users u
        JOIN tenant_members m ON m.user_id=u.id JOIN roles r ON r.id=m.role_id
        JOIN role_permissions rp ON rp.role_id=r.id JOIN permissions p ON p.id=rp.permission_id""",
    "academic": "SELECT id,tenant_id,name FROM categories",
    "billing": "SELECT id,tenant_id,available_balance,pending_balance FROM wallets",
    "chat": "SELECT id,tenant_id,kind,subject_id,member_user_id,created_by_user_id FROM conversations",
}


def database(stack):
    name = "kel_ci_" + uuid4().hex
    subprocess.run(["createdb", name], check=True)
    stack.callback(subprocess.run, ["dropdb", name], check=True)
    return name


def baseline(db, service, version, previous=None):
    # Independent execution of the reviewed SQL using psql and the old ledger layout.
    if previous is None:
        sql(db, "CREATE TABLE schema_migrations(version bigint NOT NULL PRIMARY KEY, dirty boolean NOT NULL)")
    files = sorted((ROOT / "migrations" / service).glob("*.up.sql"),
                   key=lambda p: int(p.name.split("_")[0]))
    for path in files:
        number = int(path.name.split("_")[0])
        if (previous is None or number > previous) and number <= version:
            subprocess.run(["psql", "-Xq", "-v", "ON_ERROR_STOP=1", "-d", db, "-f", path], check=True)
    sql(db, f"DELETE FROM schema_migrations; INSERT INTO schema_migrations VALUES ({version},false)")


def pg_tool(*args):
    image = os.getenv("KEL_PG_IMAGE")
    if not image:
        return list(args)
    return ["docker", "run", "--rm", "-i", "--network=host", "-e", "PGHOST", "-e", "PGPORT",
            "-e", "PGUSER", "-e", "PGPASSWORD", image, *args]


def schema(db):
    # pg_dump includes columns, defaults, indexes, triggers, functions and constraints.
    dump = subprocess.check_output(pg_tool("pg_dump", "--schema-only", "--no-owner", "--no-privileges", db), text=True)
    # Each dump has its own key. Some PostgreSQL builds also emit physical column versions.
    return [line for line in dump.splitlines()
            if not line.startswith(("\\restrict ", "\\unrestrict ")) and " SET (pg_attver=" not in line]


def prepare(stack, service, legacy):
    reference = database(stack)
    db = database(stack)
    if legacy:
        old = database(stack)
        baseline(old, service, LEGACY[service])
        if service == "identity":
            # Replay the old catalog before the head-only bootstrap command is available.
            sql(old, (ROOT / "src/identity_seed.sql").read_text())
        sql(old, DATA[service])
        before = sql(old, READ[service])
        assert before
        archive = subprocess.check_output(pg_tool("pg_dump", "-Fc", old))
        # Compare two restores of the same snapshot. Dump/restore can rewrite equivalent casts.
        for target in (reference, db):
            subprocess.run(pg_tool("pg_restore", "--exit-on-error", "-d", target), input=archive, check=True)
        assert ledger(db) == f"{LEGACY[service]}|f"
    baseline(reference, service, HEADS[service], LEGACY[service] if legacy else None)
    expected = schema(reference)
    changes = cli(db, service)
    if legacy:
        expected_applied = sum(
            1
            for path in (ROOT / "migrations" / service).glob("*.up.sql")
            if LEGACY[service] < int(path.name.split("_")[0]) <= HEADS[service]
        )
        assert changes.count("applying version") == expected_applied
        assert sql(db, READ[service]) == before
    assert ledger(db) == f"{HEADS[service]}|f"
    assert schema(db) == expected, f"{service} schema differs from baseline"
    assert "applying" not in cli(db, service)
    if service == "identity":
        before = snapshot(db)
        seed(db)
        if legacy:
            assert snapshot(db) == before
        assert sql(db, "SELECT count(*) FROM permissions") == "49"
        assert sql(db, """SELECT r.name,count(*) FROM roles r JOIN role_permissions rp
            ON rp.role_id=r.id WHERE r.tenant_id IS NULL GROUP BY r.name ORDER BY 1""") == "Creator|49\nTeacher|15"
        before = snapshot(db)
        seed(db)
        assert snapshot(db) == before
    if not legacy:
        sql(db, DATA[service])
    print(service, ledger(db), "schema and data verified", flush=True)
    return db


def actors(db):
    sql(db, f"""
        INSERT INTO users(email,password_hash,first_name,last_name)
        SELECT lower(name)||'@example.test', crypt('FixturePassword1!', gen_salt('bf',4)),name,'Fixture'
        FROM roles WHERE tenant_id IS NULL;
        INSERT INTO tenant_members(tenant_id,user_id,role_id)
        SELECT '{TENANT}',u.id,r.id FROM users u JOIN roles r ON r.name=u.first_name
        WHERE r.tenant_id IS NULL
    """)


def request(service, path, payload=None, token=None):
    conn = http.client.HTTPConnection("127.0.0.1", SERVERS[service][1], timeout=5)
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    try:
        conn.request("POST" if payload else "GET", path, json.dumps(payload) if payload else None, headers)
        response = conn.getresponse()
        return response.status, json.loads(response.read())
    finally:
        conn.close()


def wait_ready(service, proc):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"{service} exited with {proc.returncode}")
        try:
            health = request(service, "/health")
            ready = health if service == "chat" else request(service, "/ready")
            if health[0] == ready[0] == 200 and ready[1]["status"] == "healthy":
                return
        except (OSError, http.client.HTTPException):
            pass
        time.sleep(0.2)
    raise TimeoutError(service)


def environment(service, databases):
    env = {
        "PORT": str(SERVERS[service][1]),
        "RATE_LIMIT_LOGIN_REQUESTS": "100", "RATE_LIMIT_PROTECTED_REQUESTS": "100",
        "REDIS_HOST": "127.0.0.1", "REDIS_PORT": os.environ["REDIS_PORT"],
        "IDENTITY_GRPC_HOST": "127.0.0.1:50051", "PERMISSION_REQUIRE_TENANT_ID": "true",
        "JWT_SECRET": "isolated-fixture-" + RUN, "PLATFORM_FACTOR_KEY": "a" * 64,
        "INTERNAL_SERVICE_CREDENTIAL": "isolated-fixture-" + RUN,
        "APP_URL": "http://127.0.0.1:3000", "BILLING_INVOICE_ENABLED": "true",
        "BILLING_WORKERS_ENABLED": "false", "SESSION_GENERATION_WORKER_ENABLED": "false",
        "SESSION_REMINDER_WORKER_ENABLED": "false", "PARENT_NOTIFICATION_WORKER_ENABLED": "false",
        "PRIVATE_REQUEST_CHAT_WORKER_ENABLED": "false",
        "RESEND_BASE_URL": "http://127.0.0.1:19090",
        "DUITKU_API_BASE_URL": "http://127.0.0.1:19090/webapi/api/merchant",
        "DUITKU_CALLBACK_URL": "http://127.0.0.1:18000/api/v1/billing/webhooks/duitku",
        "DUITKU_RETURN_URL": "http://127.0.0.1:3000",
    }
    for peer, (_, port) in SERVERS.items():
        env[f"{peer.upper()}_SERVICE_URL"] = f"http://127.0.0.1:{port}"
    if service != "gateway":
        env["DATABASE_URL"] = database_url(databases[service])
    return env


@contextmanager
def server(service, databases, previous):
    binary = SERVERS[service][0]
    env = environment(service, databases)
    name = f"kel-ci-{RUN}-{service}"
    if previous:
        command = ["docker", "run", "--rm", "--network=host", "--name", name]
        for key in env:
            command.extend(["--env", key])
        command.append(f"{os.environ['KEL_PREVIOUS_IMAGES']}:{binary}")
        env = dict(env, PATH=os.environ["PATH"])
    else:
        directory = GATEWAY if service == "gateway" else Path(os.environ["KEL_BACKEND_ROOT"]) / service
        command = [directory / "target/debug" / binary]
    with tempfile.TemporaryDirectory() as cwd, tempfile.TemporaryFile() as log:
        proc = subprocess.Popen(command, env=env, cwd=cwd, stdout=log, stderr=log)
        try:
            wait_ready(service, proc)
            yield
        except Exception:
            log.seek(0)
            print(service, log.read().decode(errors="replace")[-1600:], flush=True)
            raise
        finally:
            if proc.poll() is None:
                if previous:
                    subprocess.run(["docker", "stop", "-t", "10", name], check=True, stdout=subprocess.DEVNULL)
                else:
                    proc.terminate()
                proc.wait(timeout=20)
            assert proc.returncode == 0, (service, proc.returncode)


def check_stack(databases, previous):
    with ExitStack() as stack:
        for service in SERVERS:
            stack.enter_context(server(service, databases, previous))
        subprocess.run([GATEWAY / "target/debug/kel-proto-client", TENANT],
                       env={"KEL_PROTO_GRPC_TARGET": "http://127.0.0.1:50051"}, check=True, timeout=10)
        for role, expected in [("creator", 200), ("teacher", 403)]:
            status, body = request("gateway", "/api/v1/auth/login",
                                   {"email": f"{role}@example.test", "password": "FixturePassword1!"})
            assert status == 200, (role, status)
            token = body["data"]["token"]
            assert request("gateway", "/api/v1/billing/wallet", token=token)[0] == expected, role
        print("previous images" if previous else "current binaries",
              "health, readiness, gRPC, Creator 200 and Teacher 403 passed", flush=True)


def release(databases):
    for service, db in databases.items():
        cli(db, service)
    seed(databases["identity"])
    actors(databases["identity"])
    check_stack(databases, False)
    check_stack(databases, True)


def test_blocked_release():
    with ExitStack() as stack:
        db = database(stack)
        baseline(db, "identity", 10)
        sql(db, """INSERT INTO users(email,password_hash,first_name,last_name)
            VALUES ('A@example.test','x','a','b'),('a@example.test','x','a','b')""")
        try:
            release({"identity": db})
        except AssertionError as error:
            assert "migration failed" in str(error), error
        else:
            raise AssertionError("migration failure did not block rollout")
        assert ledger(db) == "10|f"
        sql(db, "UPDATE users SET email='b@example.test' WHERE email='A@example.test'")
        cli(db, "identity")
        assert ledger(db) == f"{HEADS['identity']}|f"
        print("failed migration blocked rollout, retry passed", flush=True)


if __name__ == "__main__":
    assert os.environ["PGHOST"] == "127.0.0.1", "local disposable PostgreSQL required"
    RUN = uuid4().hex[:12]
    test_blocked_release()
    for legacy in (False, True):
        print("legacy" if legacy else "fresh", flush=True)
        with ExitStack() as stack:
            release({service: prepare(stack, service, legacy) for service in HEADS})
