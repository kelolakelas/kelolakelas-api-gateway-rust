"""Run against a disposable PostgreSQL cluster with createdb and dropdb on PATH."""
import os
from pathlib import Path
import subprocess
from urllib.parse import quote
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "target/debug/kel-db"
HEADS = {"identity": 19, "academic": 1790900007, "billing": 20261006000000, "chat": 5}


def sql(db, query):
    return subprocess.check_output(
        ["psql", "-XAt", "-v", "ON_ERROR_STOP=1", "-d", db, "-c", query], text=True
    ).strip()


def database_url(db):
    host = quote(os.environ["PGHOST"], safe="")
    user = quote(os.environ["PGUSER"], safe="")
    password = os.getenv("PGPASSWORD")
    if password:
        user += ":" + quote(password, safe="")
    return f"postgres://{user}@{host}:{os.environ['PGPORT']}/{db}?sslmode=disable"


def cli(db, service, expected=None, command="migrate", target=None):
    result = subprocess.run(
        [BIN, command, service, target or db], env=dict(os.environ, DATABASE_URL=database_url(db)),
        text=True, capture_output=True, timeout=60,
    )
    if expected:
        assert result.returncode != 0 and expected in result.stderr, result
    else:
        assert result.returncode == 0, result
    return result.stdout


def ledger(db):
    return sql(db, "SELECT version, dirty FROM schema_migrations")


def test_migrations(db, service, head):
    cli(db, service, "database mismatch", target="wrong")
    assert sql(db, "SELECT count(*) FROM pg_tables WHERE schemaname='public'") == "0"
    cli(db, service)
    assert ledger(db) == f"{head}|f"
    assert "applying" not in cli(db, service)
    other = "identity" if service != "identity" else "academic"
    cli(db, other, "unexpected service schema")
    sql(db, "UPDATE schema_migrations SET dirty=true")
    cli(db, service, "dirty migration ledger")
    assert ledger(db) == f"{head}|t"
    sql(db, "UPDATE schema_migrations SET dirty=false")
    sql(db, "UPDATE schema_migrations SET version=99999999999999")
    cli(db, service, "unknown or inconsistent")
    assert ledger(db) == "99999999999999|f"


def test_recovery(db):
    # Fail the ledger write after v12 creates its index. Both must roll back.
    files = sorted((ROOT / "migrations/identity").glob("*.up.sql"),
                   key=lambda p: int(p.name.split("_")[0]))
    for path in files[:12]:
        sql(db, path.read_text())
    sql(db, "CREATE TABLE schema_migrations(version bigint PRIMARY KEY, dirty boolean NOT NULL);"
            "INSERT INTO schema_migrations VALUES (11,false)")
    sql(db, "CREATE FUNCTION reject_version() RETURNS trigger LANGUAGE plpgsql AS $$"
            "BEGIN RAISE EXCEPTION 'test'; END $$;"
            "CREATE TRIGGER reject_version BEFORE INSERT ON schema_migrations "
            "FOR EACH ROW EXECUTE FUNCTION reject_version()")
    cli(db, "identity", "ledger update failed")
    assert ledger(db) == "11|f"
    assert sql(db, "SELECT count(*) FROM pg_indexes WHERE tablename='tenant_members' AND indexname='idx_tenant_members_user_id'") == "0"
    sql(db, "DROP TRIGGER reject_version ON schema_migrations")
    cli(db, "identity")
    assert ledger(db) == f"{HEADS['identity']}|f"


def test_sql_failure(db):
    # v11 rejects duplicate email addresses after case folding.
    files = sorted((ROOT / "migrations/identity").glob("*.up.sql"),
                   key=lambda p: int(p.name.split("_")[0]))
    for path in files[:11]:
        sql(db, path.read_text())
    sql(db, "CREATE TABLE schema_migrations(version bigint PRIMARY KEY, dirty boolean NOT NULL);"
            "INSERT INTO schema_migrations VALUES (10,false);"
            "INSERT INTO users(email,password_hash,first_name,last_name) VALUES "
            "('A@example.test','x','a','b'),('a@example.test','x','a','b')")
    cli(db, "identity", "migration failed")
    assert ledger(db) == "10|f"
    sql(db, "UPDATE users SET email='b@example.test' WHERE email='A@example.test'")
    cli(db, "identity")
    assert ledger(db) == f"{HEADS['identity']}|f"


def test_lock(db):
    import zlib
    key = (zlib.crc32(f"public\0schema_migrations\0/{db}".encode()) * 1486364155) & 0xffffffff
    with subprocess.Popen(["psql", "-XAt", "-d", db], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, text=True) as holder:
        holder.stdin.write(f"SELECT pg_advisory_lock({key}); SELECT 'locked';\n")
        holder.stdin.flush()
        try:
            assert holder.stdout.readline().strip() == ""
            assert holder.stdout.readline().strip() == "locked"
            cli(db, "chat", "database busy")
            assert sql(db, "SELECT to_regclass('schema_migrations') IS NULL") == "t"
        finally:
            holder.stdin.close()
    cli(db, "chat")


def isolated(test, *args):
    db = "kel_test_" + uuid4().hex
    subprocess.run(["createdb", db], check=True)
    try:
        test(db, *args)
        print(test.__name__, *args, "passed", flush=True)
    finally:
        subprocess.run(["dropdb", db], check=True)


if __name__ == "__main__":
    for name, version in HEADS.items():
        isolated(test_migrations, name, version)
    isolated(test_recovery)
    isolated(test_sql_failure)
    isolated(test_lock)
