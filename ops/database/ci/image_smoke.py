#!/usr/bin/env python3
"""Verify the kel-db image layout and migrate/seed four empty PostgreSQL databases."""
import json
import os
import subprocess
import sys
import tarfile
import time
from contextlib import ExitStack
from pathlib import PurePosixPath
from uuid import uuid4

BINARY = "kel-db"
SERVICES = [
    ("identity", "kelolakelas_identity", 20),
    ("academic", "kelolakelas_academic", 1790900007),
    ("billing", "kelolakelas_billing", 20261006000000),
    ("chat", "kelolakelas_chat", 5),
]


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True).strip()


def check_layout(image):
    config = json.loads(docker("image", "inspect", image))[0]["Config"]
    assert config["User"] == "65532:65532", config.get("User")
    assert config["Entrypoint"] == [f"/usr/local/bin/{BINARY}"], config.get("Entrypoint")
    assert not any(
        key.startswith(("DATABASE_URL=", "PGPASSWORD=", "JWT_SECRET="))
        for key in config.get("Env") or []
    )
    container = docker("create", image)
    try:
        files = set()
        with subprocess.Popen(["docker", "export", container], stdout=subprocess.PIPE) as export:
            with tarfile.open(fileobj=export.stdout, mode="r|") as archive:
                for entry in archive:
                    if entry.isfile():
                        files.add(PurePosixPath(entry.name))
            export.stdout.read()
            assert export.wait() == 0
    finally:
        docker("rm", "-f", container)

    assert PurePosixPath("usr/local/bin", BINARY) in files
    assert PurePosixPath("etc/ssl/certs/ca-certificates.crt") in files
    for path in files:
        assert not {"fixtures", "tests", "src", "migrations", ".git", ".cargo", "go"}.intersection(path.parts), path
        assert not path.name.startswith(".env") and path.suffix not in {".key", ".p12", ".pfx"}, path
        assert path.name not in {"go", "gofmt", "cargo", "rustc"}, path
    print(f"{image}: layout verified (non-root 65532, CA bundle, no Go/source/fixtures)", flush=True)


def wait_for_pg(container):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        # Query over TCP 127.0.0.1 so initdb's temporary Unix-socket-only server does not satisfy readiness.
        proc = subprocess.run(
            [
                "docker",
                "exec",
                container,
                "psql",
                "-h",
                "127.0.0.1",
                "-U",
                "keltest",
                "-d",
                "postgres",
                "-Atc",
                "SELECT 1",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if proc.returncode == 0:
            return
        time.sleep(0.25)
    raise RuntimeError("disposable postgres did not become ready")


def psql(pg_container, database, sql):
    return docker("exec", pg_container, "psql", "-U", "keltest", "-d", database, "-Atc", sql)


def main():
    image = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("KEL_DB_IMAGE", "kel290-db")
    check_layout(image)

    with ExitStack() as cleanup:
        pg = f"kel290-pg-{uuid4().hex[:8]}"
        docker(
            "run",
            "-d",
            "--name",
            pg,
            "-e",
            "POSTGRES_USER=keltest",
            "-e",
            "POSTGRES_HOST_AUTH_METHOD=trust",
            "postgres:18",
        )
        cleanup.callback(docker, "rm", "-f", pg)
        wait_for_pg(pg)

        for service, db_name, expected_head in SERVICES:
            psql(pg, "postgres", f"CREATE DATABASE {db_name};")
            url = f"postgres://keltest@127.0.0.1:5432/{db_name}?sslmode=disable"
            for attempt in range(2):
                subprocess.check_call(
                    [
                        "docker",
                        "run",
                        "--rm",
                        "--read-only",
                        f"--network=container:{pg}",
                        "-e",
                        f"DATABASE_URL={url}",
                        image,
                        "migrate",
                        service,
                        db_name,
                    ]
                )
            row = psql(pg, db_name, "SELECT version || ':' || dirty FROM public.schema_migrations;")
            assert row == f"{expected_head}:false", f"{service}: unexpected ledger {row}"
            print(f"{service} ({db_name}): migrated cleanly to {expected_head} (idempotent)", flush=True)

        id_url = "postgres://keltest@127.0.0.1:5432/kelolakelas_identity?sslmode=disable"
        for attempt in range(2):
            subprocess.check_call(
                [
                    "docker",
                    "run",
                    "--rm",
                    "--read-only",
                    f"--network=container:{pg}",
                    "-e",
                    f"DATABASE_URL={id_url}",
                    image,
                    "seed",
                    "identity",
                    "kelolakelas_identity",
                ]
            )
            print(f"identity seed run #{attempt + 1} passed", flush=True)

        perms = psql(pg, "kelolakelas_identity", "SELECT count(*) FROM permissions;")
        grants = psql(pg, "kelolakelas_identity", "SELECT count(*) FROM role_permissions;")
        assert perms == "49", perms
        assert grants == "64", grants
        print("identity seed verified: 49 permissions, 64 role grants", flush=True)


if __name__ == "__main__":
    main()
