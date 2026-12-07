# Isolated Go bootstrap fixture

This phase starts the existing Go stack, not Rust replacements. No production
route, worker or schema is changed. Mixed/all-Rust modes are deliberately refused
until their parity phases deliver implementations. Web is a consumer at port 3000,
not part of this backend bootstrap measurement. No login/business seed is added:
the deterministic seed is the exact empty business state produced by Go migrations
(including their permission/configuration metadata).

## Safe entrypoint

Do not run `launcher` on the host, source developer `.env` files, or start an
ad-hoc Docker stack. The automation-owned isolated collector builds/validates
sealed Go executables from pinned `origin/main` git archives and injects them
alongside read-only migration sources. It owns PostgreSQL 15/16, Redis, a negative
provider sink, resource labels, internal network, egress denial and cleanup.
No Docker socket, host mount, provider credentials or external route is supplied.
`compose.yaml` documents dependency topology only; it is not the isolation runner.
All dependencies are ephemeral and issue-owned; there is no production restore.

From the KelolaKelas workspace, after selection has created run N:

    python3 /home/faridzam/.hermes/profiles/junior-engineer-kelolakelas/scripts/kel_execution_collect.py refresh --run N --issue 244
    python3 /home/faridzam/.hermes/profiles/junior-engineer-kelolakelas/scripts/kel_execution_collect.py prove --run N --issue 244

A clean checkout requires the reviewed local immutable images, pinned Go/Rust
and cargo-audit versions from `pins/`, the automation's verified Go binary cache
(or isolated build), and selection/dossier inputs. Missing inputs fail closed,
not downloaded from arbitrary hosts. Refresh snapshots tracked AND untracked
candidate bytes; rerun refresh and prove after any change. The collector writes
`execution-plan/v1` and `execution-evidence/v2` with oracle/candidate SHA+content,
fixture/image/tool pins, exact contract IDs and paired expected/actual artifacts.
CI `gate` still must pass at the PR's exact head before merge; local proof is not CI.

Only inside that runner, the adapter interface is:

    ops/local/launcher --abi kelolakelas.local-fixture/v1 capabilities --issue 244
    ops/local/launcher --abi kelolakelas.local-fixture/v1 up --issue 244
    ops/local/launcher --abi kelolakelas.local-fixture/v1 reset --issue 244
    ops/local/launcher --abi kelolakelas.local-fixture/v1 down --issue 244

`up` first checks both DBs and Redis, stops only verified owned executable PIDs,
checks occupied/duplicate ports, runs the existing Go migration CLIs (retaining
schema_migrations), then waits for each actual health/readiness endpoint. Failure
after launch cleans partial starts. Repeated `up` restarts without clearing data.
`reset` stops services before recreating the four literal fixture databases and
flushing the dedicated Redis DB 0, reruns migrations and restarts the stack.
`down` is idempotent and verifies `/proc/<pid>/exe` before signalling; no foreign
PID or container is stopped. Logs are in `/tmp/kel244-runtime` inside the sandbox.
The collector owns dependency teardown, including on errors/timeouts.

## Runtime and ownership map

| Component | Runtime owner | HTTP probe | Dependency/migration owner |
|---|---|---|---|
| Identity | Go | 8080 `/ready` | PG16 `fixture_identity`; identity-migrate; gRPC 50051 |
| Billing | Go | 8082 `/ready` | PG16 `fixture_billing`; billing-migrate |
| Academic | Go | 8081 `/ready` | PG15 port 5433 `fixture_academic`; academic-migrate |
| Chat | Go | 8083 `/health` (liveness, not a new readiness contract) | PG16 `fixture_chat`; chat-migrate |
| Gateway | Go | 8000 `/ready` | Redis 6379; upstream Go services |
| Web | not launched | consumer 3000 | no bootstrap migration |

Start order: dependencies → migrations → Identity → Billing → Academic → Chat →
Gateway. Shutdown reverses dependants first. All processes receive an allowlisted
`env -i` environment and an empty working directory; migration cwd is the sealed
oracle source (no `.env`). Real provider keys are never inherited. Payment workers
and geocoding are disabled; Duitku points only at the trusted loopback sink.

## Overrides and validation

`fixture.env.example` lists fixture inputs, not secrets and not a host launch file.
The runner may set `DB_PORT`, `KEL_FIXTURE_ACADEMIC_DB_PORT` (fallback
`ACADEMIC_DB_PORT`), `REDIS_PORT`, and `KEL_FIXTURE_{IDENTITY,ACADEMIC,BILLING,CHAT,GATEWAY}_PORT`.
Ports must be integers in 1..65535; HTTP/RPC port collisions are rejected.
Upstream URLs and gateway callback URL follow HTTP overrides. Identity's existing
Go gRPC listener remains 50051; web remains 3000. The standard collector expects
default service ports. Override examples for a runner configuration: gateway 18000,
identity 18080; do not export them to a host launcher. DB host/user/password/name
and DATABASE_URL are not arbitrary overrides: remote targets or ambient credentials
are rejected before side effects. An unreachable local DB is rejected promptly
with PGCONNECT_TIMEOUT=1, including the collector's DB_PORT=1 negative control.

## Acceptance and tests

`cargo test --locked --all-features` includes packaging, executable-bit and shell
syntax regressions without executing the adapter on the host. The trusted
`prove` integration suite is the runtime happy/error/regression test: two clean
boot/reset/down cycles, pinned Go process→kernel socket ownership, HTTP probes,
fresh-versus-legacy migrations, ledger head/dirty checks, table-by-table SQL and
schema comparisons, injected SQL/Redis marker removal, zero unexpected provider
requests, invalid-DB actual-up rejection, and foreign-container preservation.
It independently checks results rather than trusting launcher PASS prose.
The empty-state fixture does not validate application route/business parity;
those contract/harness/proto cases remain later phases, with no pins fabricated here.
