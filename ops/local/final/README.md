# KEL-235 local stack

Use a disposable, isolated network and synthetic data. Use the sealed
collector for the launcher. Keep the host environment, production
credentials, databases and external providers outside the sandbox.

## Build and start

Build from clean checkouts. The Go reference revisions for the service
specifications and switch are Identity `b38991a1c95295262061973f97867901958c135c`,
Academic `164f20071811de59d62381ea31a517ee9943090b`, Billing
`42a86cf19ec515fc97f37c3f54059c24312e6d13`, Chat
`2ddc1be448accd14353ec82a534e4eab6d2faa03` and Gateway
`656b584193615cbe175dabc6ed96e6c20565e638`.
Use the [Academic pins](../academic/pins.json) for Rust Academic and Chat.
Use the Billing readiness and Identity validation revisions from KEL-235
and this Gateway checkout. Build each Rust server with
`cargo build --locked --all-features`. Build Next.js with its locked
dependencies and `GATEWAY_API_URL=http://127.0.0.1:8000`.

The comparison fixes the process timezone to UTC and the catalog snapshot
TTL to 30 minutes, matching the Academic read fixtures. This keeps a host
timezone or snapshot expiry from changing the response between arms.

Supply Go servers and migration tools at `/tmp/bin` and their read-only
sources at `/tmp/oracle` following the [bootstrap](../README.md).
Include `identity-seed` and the `identity-health` binary built from
`finance/health.go` in the Go Identity module. Mount the built app at
`/tmp/web`. Supply `/tmp/rust-bin` and a read-only manifest built by the
collector from the five verified binaries in this order.

```sh
cd /tmp/rust-bin
sha256sum identity-server billing-server academic-server chat-server kel-gateway > /tmp/rust-manifest.sha256
```

Use dedicated PostgreSQL databases named `fixture_identity`, `fixture_billing`,
`fixture_academic` and `fixture_chat`, a dedicated Redis instance and a loopback
provider and email sink on port 19090. Set the fixture environment from
`fixture.env.example`. Set `KEL_FIXTURE_MODE` explicitly to `all-go` or
`all-rust`. Inside the sandbox call the launcher with
`--abi kelolakelas.local-fixture/v1 up --issue 235`. The launcher starts
Identity (8080 and gRPC 50051), Billing (8082), Academic (8081), Chat
(8083), Gateway (8000) and Next.js (3000). Check the executable behind each
PID and the gRPC health result. The Rust profile uses embedded service
Swagger snapshots and enables workers and invoice handling.

Use `down` to stop and drain. For a switch, use `up` with the other mode
and the same database, Redis and sink. Wait for the previous owner to exit.
Reconcile outstanding callbacks and worker claims before accepting traffic.
Keep the same idempotency keys. Never replay a failed mutation automatically.
Use `reset` only on disposable fixtures. It drops all four fixture databases,
flushes Redis and seeds default permissions. For the upgrade case apply the
older migrations first, then use `up` and check clean ledgers.

## Differential checks

Use a separate disposable fixture for each command below. Follow the
[Billing gate setup](../billing/GATE.md) and [Academic fixture](../academic/README.md)
for the loopback tests on ports 18000 and 18080–18083. Load
`academic/fixture.sql` into Identity after the role seed. Run once per
history with `history=fresh` and `history=legacy`. The five arguments in
each group are Identity, Billing, Academic, Chat and Gateway, in that order.

```sh
python3 -B final/exercise.py routes-go "$go_id" "$go_bill" "$go_academic" "$go_chat" "$go_gateway" > "$capture/$history-routes-go.log"
python3 -B final/exercise.py routes-rust "$rust_id" "$rust_bill" "$rust_academic" "$rust_chat" "$rust_gateway" > "$capture/$history-routes-rust.log"
python3 -B final/exercise.py baseline "$go_id" "$go_bill" "$go_academic" "$go_chat" "$go_gateway" "$go_id" "$go_bill" "$go_academic" "$go_chat" "$go_gateway" > "$capture/$history-baseline.log"
python3 -B final/exercise.py switch "$go_id" "$go_bill" "$go_academic" "$go_chat" "$go_gateway" "$rust_id" "$rust_bill" "$rust_academic" "$rust_chat" "$rust_gateway" > "$capture/$history-switch.log"
python3 -B final/compare.py "$capture" > "$capture/summary.json"
```

The route probe sends anonymous requests and empty JSON. It compares status,
content type, redirect and body. The switch checks paid invoices, activation,
wallet, ledger, email and simulator effects, Chat REST and WebSocket ticket
replay. The p95 sample covers catalog reads only. Run the separate
[Identity](../identity/README.md), [Chat](../chat/README.md), [Billing](../billing/README.md),
[Academic](../academic/README.md) and [browser](../billing/GATE.md) suites
for authenticated and worker cases. Retain their observations with the
source revisions and fixture IDs. Route probes alone do not establish parity
for internal contracts or worker effects.
