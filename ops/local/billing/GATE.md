# KEL-242 local Billing handoff

Use the [tested revisions](gate-pins.json) and [observations](gate-evidence.json).
Billing Go is the PR 45 head. The older [read and worker results](evidence.json)
record the earlier Go lifecycle discrepancy. Keep the two runs separate.

Use an isolated checkout, a disposable PostgreSQL 18 cluster in UTC, an empty
Redis on 127.0.0.1:16379 and synthetic credentials. Export KEL_FIXTURE_PG_PORT
and PGPASSWORD for the fixture. Keep ports 18000, 18080–18083, 18300, 19091
and 50051 free. Build all Go peers and migration tools from their respective
modules. Build each Rust peer with cargo build --locked. Use absolute binary
paths. Use a clean Next.js checkout with its locked dependencies, Node 26,
Playwright and Chromium. Start Next.js on 127.0.0.1:18300 with
GATEWAY_API_URL=http://127.0.0.1:18000. Set NODE_PATH for Playwright if needed
and KEL_CHROMIUM for a custom binary.

Recreate the four databases and reset the dedicated Redis before every run.
Run each Go migration CLI twice and verify schema_migrations version and
dirty=false for identity 17, academic 1790900007, billing 20261006000000 and
chat 4. For the upgraded arm, first apply all but the last two Identity and
Billing migrations, insert a synthetic user and unrelated zero-balance wallet,
then upgrade. Seed the default Identity roles and permissions before loading
[the gate fixture](gate.sql) for the handoff and browser runs.

Run from ops/local. Use fresh and legacy as the history values. Keep each
capture directory private. These commands require separate fixture resets.

```sh
python3 -B billing/gate.py "$rust_id" "$gateway" "$go_academic" "$rust_academic" "$go_bill" "$rust_bill" "$rust_chat" > "$capture/$history-gate.jsonl"
python3 -B billing/browser.py "$rust_id" "$gateway" "$rust_academic" "$rust_bill" "$rust_chat" > "$capture/$history-browser.log"
python3 -B callback/parity.py "$go_bill" "$rust_bill" "$go_academic" "$rust_academic" > "$capture/$history-callback.log"
python3 -B checkout/parity.py "$go_id" "$rust_id" "$go_bill" "$rust_bill" > "$capture/$history-checkout.log"
```

The callback runner seeds its own records. Use the [checkout setup](../checkout/README.md)
for the last command. Follow the [read and worker setup](README.md) with the
new pins. Capture restart.py stdout as $history-restart-go.log and
$history-restart-rust.log, with the first owner named in the filename.
Use the [finance setup](../platform-finance/README.md) with Go Identity and
Go platform-admin for both Billing peers. Run the readback against the other
Billing peer after each write run. Save the output of platform-finance/compare.py
as platform.json in the capture directory. The gate report uses the current
pins and checks the observed results independently of the historical labels.

```sh
python3 -B billing/gate_report.py "$capture" > "$capture/gate-evidence.json"
```

## Local switch and rollback

Keep the gateway and callback URL stable. Stop the first owner with SIGTERM
and wait for process exit before starting the next owner. Go starts the
private email worker even when the other jobs are disabled. Rust requires
BILLING_INVOICE_ENABLED=true and BILLING_WORKERS_ENABLED=true for the
writable profile with jobs. Use one owner for the listener and all jobs.
On rollback stop Rust, wait for drain and restart Go on the existing database.

The runner sends a signed callback during each gap and expects HTTP 502.
It retries the same order after startup and repeats the callback after rollback.
It checks the provider request, the invoice method and reference, the wallet
credit, ledger amount, enrollment and email count. The fixture uses a loopback
provider URL without the sandbox marker to exercise wallet credits. The
separate callback runner checks sandbox suppression and failure paths.
