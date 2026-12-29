"""Identity bootstrap on disposable databases, using the migration suite's helpers."""
from concurrent.futures import ThreadPoolExecutor
import subprocess
import time

from migrations import cli, isolated, sql


def snapshot(db):
    return sql(db, """
        SELECT r.id, r.tenant_id, r.name, r.description, p.id, p.name, p.description, rp.assigned_at
        FROM roles r LEFT JOIN role_permissions rp ON rp.role_id=r.id
        LEFT JOIN permissions p ON p.id=rp.permission_id ORDER BY r.id,p.id
    """)


def seed(db, error=None):
    return cli(db, "identity", error, command="seed")


def test_bootstrap(db):
    seed(db, "migrate identity")
    cli(db, "identity")
    cli(db, "chat", "only available for identity", command="seed")
    sql(db, "INSERT INTO permissions(name) VALUES ('schedule:custom')")
    seed(db)
    assert sql(db, "SELECT count(*) FROM permissions") == "50"
    assert sql(db, """
        SELECT r.name,count(*) FROM roles r JOIN role_permissions rp ON rp.role_id=r.id
        GROUP BY r.name ORDER BY 1
    """) == "Creator|49\nTeacher|15"
    assert sql(db, """
        SELECT count(*) FROM roles r JOIN role_permissions rp ON r.id=rp.role_id
        JOIN permissions p ON p.id=rp.permission_id
        WHERE p.name='schedule:custom' OR (r.name='Teacher' AND
            split_part(p.name,':',1) NOT IN ('schedule','attendance','student_note','report'))
    """) == "0"
    assert sql(db, "SELECT count(*) FROM users") == "0"
    before = snapshot(db)
    seed(db)
    assert snapshot(db) == before
    sql(db, "UPDATE schema_migrations SET dirty=true")
    seed(db, "dirty migration ledger")


def test_existing_roles(db):
    cli(db, "identity")
    seed(db)
    sql(db, """
        INSERT INTO tenants(name) VALUES ('Fixture');
        INSERT INTO roles(tenant_id,name) SELECT id,'Creator' FROM tenants;
        INSERT INTO roles(tenant_id,name) SELECT id,'Custom' FROM tenants;
        INSERT INTO role_permissions(role_id,permission_id)
        SELECT r.id,p.id FROM roles r,permissions p WHERE r.tenant_id IS NOT NULL AND p.name='role:read';
        UPDATE permissions SET description='existing' WHERE name='role:read';
        DELETE FROM role_permissions WHERE role_id=(SELECT id FROM roles WHERE name='Teacher')
            AND permission_id=(SELECT id FROM permissions WHERE name='report:delete');
    """)
    before = snapshot(db)
    seed(db)
    assert snapshot(db) == before
    sql(db, "INSERT INTO roles(name) VALUES ('Teacher')")
    seed(db, "ambiguous system roles")


def test_failure(db):
    cli(db, "identity")
    sql(db, """
        CREATE FUNCTION fail_grant() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN RAISE EXCEPTION 'fixture'; END $$;
        CREATE TRIGGER fail_grant BEFORE INSERT ON role_permissions
        FOR EACH ROW EXECUTE FUNCTION fail_grant()
    """)
    before = sql(db, "SELECT count(*) FROM permissions")
    seed(db, "identity seed failed")
    assert sql(db, "SELECT count(*) FROM permissions") == before
    assert snapshot(db) == ""
    sql(db, "DROP TRIGGER fail_grant ON role_permissions")
    seed(db)
    assert sql(db, "SELECT count(*) FROM role_permissions") == "64"


def test_concurrent(db):
    cli(db, "identity")
    # Pause the first seed at the role table after it acquires the advisory lock.
    with subprocess.Popen(["psql", "-XqAt", "-d", db], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, text=True) as holder:
        holder.stdin.write("BEGIN; LOCK TABLE roles IN ACCESS EXCLUSIVE MODE; SELECT 'locked';\n")
        holder.stdin.flush()
        assert holder.stdout.readline().strip() == "locked"
        with ThreadPoolExecutor(max_workers=1) as executor:
            first = executor.submit(seed, db)
            try:
                deadline = time.monotonic() + 5
                while sql(db, "SELECT count(*) FROM pg_locks WHERE locktype='advisory' "
                              "AND database=(SELECT oid FROM pg_database WHERE datname=current_database())") != "1":
                    assert time.monotonic() < deadline
                    time.sleep(0.05)
                seed(db, "database busy")
            finally:
                holder.stdin.close()
            first.result()
    seed(db)
    assert sql(db, "SELECT count(*) FROM roles") == "2"
    assert sql(db, "SELECT count(*) FROM role_permissions") == "64"


if __name__ == "__main__":
    for test in (test_bootstrap, test_existing_roles, test_failure, test_concurrent):
        isolated(test)
