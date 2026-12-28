# Local backend fixtures

For KEL-235 see the [all-Rust switch and rollback runbook](final/README.md).
The original KEL-244 profile below remains a Go-only bootstrap.

## Isolated Go bootstrap fixture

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

## KEL-247 differential harness (Go-vs-Go on identical fixtures)

The adapter additionally serves seven fixed sandbox-only operations used by the
audited `kel_harness_collect` measurement (phase `harness`, KEL-247). None of
them runs on the host; the collector executes them inside the isolated runtime
container only, alongside its independent two-boot equality check. Each
operation prints one JSON report `{"result": ..., "casePairs": {...}}`:

| Operation | Exit | Report |
|---|---|---|
| `harness-go-vs-go` | 0 / `PASS` | two independent SQL snapshots agree; paired `equal` + `independent-reset` observation with measured SQL/Redis/sink digests |
| `harness-corrupt-golden` | 1 / `EXPECTED_REJECTION` | intentional golden corruption is detected (negative control) |
| `harness-missing-coverage` | 1 / `EXPECTED_REJECTION` | live manifest is fully covered and a tampered copy is detected (negative control) |
| `harness-sql` | 0 / `PASS` | `rows` + `types` + `transactions` observation from migration ledger, table/column types, row counts, dirty-ledger guard |
| `harness-redis` | 0 / `PASS` | `keys` + `ttl` + `ownership` observation from the fixture instance scan |
| `harness-sink` | 0 / `PASS` | `payload` + `count` + `no-external-delivery` observation; only the trusted loopback sink is accepted |
| `harness-acceptance` | 0 / `PASS` | one `acceptance-satisfied` pair per `AC-` contract ID in `pins/harness.json`, sharing the measured SQL/Redis/sink digests |

Observations are `kelolakelas.fixture-observation/v1` objects: the collector
validates the exact required assertion set per case plus SQL/Redis/sink digests,
so labels alone can never authorize evidence. SQL snapshots come from the four
fixture databases (identity, academic, billing, chat); Redis state from the
fixture instance; the sink digest from a signed probe of the trusted loopback
sink. Phases beyond 247 stay denied (`unsupported phase; no fallback`).

`python3 ops/local/test_harness.py` (run with `PYTHONPATH=ops/local`) covers
the offline comparator: equal/differing artifacts per observable, corrupt
golden reported with the stable ID, missing owner/evidence rejected, scenario
gaps and duplicate IDs rejected, invalid revisions refused, manifest AC
coverage, and the static declaration of the seven fixed operations (never
executed on the host by tests).

## Gateway WebSocket and local listener cutover

The Rust Gateway forwards the pinned manifest to the configured services. This
is a Gateway forwarding contract, not evidence of downstream Rust parity. For
chat, `POST /api/v1/chat/ws-tickets` requires the existing tenant/session guard
(parent callers are allowed). `GET /api/v1/chat/ws` rejects foreign Origin and
forwards the ticket query unchanged to Chat, which alone authorizes it. With no
`CHAT_SERVICE_URL`, chat routes return 503 after their usual guards.

Only that GET path can relay an HTTP/1.1 upgrade. Like Go, this route does not
apply the REST exchange deadline to the handshake or tunnel. The relay preserves
negotiated headers, propagates backpressure and socket closure, and does not log
the ticket query.
On SIGTERM, the gateway stops listening and drains in-flight HTTP; upgraded
sockets can continue during that drain but do not delay process exit.

Regenerate `inventory.json` and `src/gateway/routes.rs` with `inventory.py`
using the existing `goSha` and a read-only Go checkout (pass `--rust-routes` for
the Rust table). `leaf-inputs --issue 251` supplies only the binary and 16 contract
IDs inside the audited sandbox. The independent collector compares fresh and
legacy fixtures, measures all 155 routes, and verifies Go → Rust → Go rollback
with one downstream arrival per callback/mutation. Browser smoke uses the same
published listener and an unchanged Next.js build through the sanctioned
`kel_e2e_stack.py --mode gateway-cutover` workflow.
