# KelolaKelas database CLI

Build from this directory with `cargo build --locked --release`. The binary embeds the forward migrations documented in [SOURCES.md](SOURCES.md). It needs no source checkout or external SQL files at runtime.

Set `DATABASE_URL` from a secret for **one** database, then run `kel-db migrate <service> <database>`. For example, `kel-db migrate identity kelolakelas_identity` requires the URL to name `kelolakelas_identity`. Use a separate invocation and URL for each of identity, academic, billing and chat. Check the service-to-database mapping before provisioning an empty database. The CLI checks the explicit name against the URL and the server, then validates existing public schema anchors. Use a dedicated database per service.

Use `sslmode=verify-full` for direct TLS, with `sslrootcert` if necessary. Only a Unix socket or loopback proxy may use `sslmode=disable`. Do not pass a password in CLI arguments. The migration role needs DDL permissions and permission to install pgcrypto where required.

The CLI takes a session advisory lock compatible with the legacy PostgreSQL migration driver for a standard public-schema URL. It exits nonzero on contention, dirty or unknown versions, mismatched schemas and failed SQL. Each version and the single clean `schema_migrations` row commit together. A clean head is a no-op. Stop rollout on any nonzero exit. Inspect the ledger and reconcile the cause before retry. For a legacy dirty ledger or uncertain commit, check the schema and backup before recovery. Never force a version based on the error alone.

Run `cargo build --locked` and `python3 -B tests/migrations.py` with `PGHOST`, `PGPORT`, `PGUSER` and `PGDATABASE=postgres` set for a disposable PostgreSQL cluster. The tests create and drop isolated databases.

## Identity bootstrap

After a successful Identity migration, run `kel-db seed identity <database>` against the same target for first-time bootstrap. The command requires a clean target ledger and shares the migration lock. It creates missing catalog entries and default system roles, granting only the reviewed defaults to newly created roles. Existing role grants, descriptions and tenant assignments are preserved. Duplicate system roles stop the command. Check existing roles separately if the database has already been customized.

Run `python3 -B tests/seed.py` with the same disposable database settings to exercise bootstrap, replay, concurrency, rollback and tenant isolation.

## Five-server compatibility check

Use a dedicated Linux test environment with Docker, PostgreSQL 18 on loopback, a disposable Redis instance and unused ports 18000, 18080–18083 and 50051. Set the PostgreSQL variables above, `REDIS_PORT`, `KEL_BACKEND_ROOT` (directory containing the four service checkouts named identity, academic, billing and chat), `KEL_PREVIOUS_GATEWAY` (checkout of Gateway at the KEL-235 revision) and `KEL_PREVIOUS_IMAGES` (local test image repository). Pin the revisions from `.github/workflows/ci.yml`. Set `KEL_PG_IMAGE=postgres:18` to use matching dump and restore tools in Docker.

Build the gateway and CLI with `cargo build --locked` in their respective directories. From this directory run `python3 -B tests/previous_images.py` and then `python3 -B tests/compatibility.py`. The first builds pinned Rust binaries and packages local test images. The second verifies a failed migration blocks rollout, compares a fresh schema and a restored synthetic legacy schema to independent psql execution, then tests current binaries and previous images using the same databases. It checks health, readiness where supported, Identity gRPC and login through Gateway with allowed and denied wallet access. Chat has only a health endpoint. Use only disposable credentials and data.
