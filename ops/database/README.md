# KelolaKelas database CLI

Build from this directory with `cargo build --locked --release`. The binary embeds the forward migrations documented in [SOURCES.md](SOURCES.md). It needs no source checkout or external SQL files at runtime.

Set `DATABASE_URL` from a secret for **one** database, then run `kel-db migrate <service> <database>`. For example, `kel-db migrate identity kelolakelas_identity` requires the URL to name `kelolakelas_identity`. Use a separate invocation and URL for each of identity, academic, billing and chat. Check the service-to-database mapping before provisioning an empty database. The CLI checks the explicit name against the URL and the server, then validates existing public schema anchors. Use a dedicated database per service.

Use `sslmode=verify-full` for direct TLS, with `sslrootcert` if necessary. Only a Unix socket or loopback proxy may use `sslmode=disable`. Do not pass a password in CLI arguments. The migration role needs DDL permissions and permission to install pgcrypto where required.

The CLI takes a session advisory lock compatible with the legacy PostgreSQL migration driver for a standard public-schema URL. It exits nonzero on contention, dirty or unknown versions, mismatched schemas and failed SQL. Each version and the single clean `schema_migrations` row commit together. A clean head is a no-op. Stop rollout on any nonzero exit. Inspect the ledger and reconcile the cause before retry. For a legacy dirty ledger or uncertain commit, check the schema and backup before recovery. Never force a version based on the error alone.

Run `cargo build --locked` and `python3 -B tests/migrations.py` with `PGHOST`, `PGPORT`, `PGUSER` and `PGDATABASE=postgres` set for a disposable PostgreSQL cluster. The tests create and drop isolated databases.

## Identity bootstrap

After a successful Identity migration, run `kel-db seed identity <database>` against the same target for first-time bootstrap. The command requires a clean target ledger and shares the migration lock. It creates missing catalog entries and default system roles, granting only the reviewed defaults to newly created roles. Existing role grants, descriptions and tenant assignments are preserved. Duplicate system roles stop the command. Check existing roles separately if the database has already been customized.

Run `python3 -B tests/seed.py` with the same disposable database settings to exercise bootstrap, replay, concurrency, rollback and tenant isolation.
