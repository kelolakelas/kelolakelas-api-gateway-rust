[KEL-242 handoff and browser instructions](GATE.md)

# Billing local verification

Use the peer revisions in [pins.json](pins.json), disposable PostgreSQL and
loopback Redis from [finance](../finance/README.md). Never share the worker
database or sink with another owner. Use synthetic credentials only. The
[results](evidence.json) contain normalized response digests, SQL outcomes
and simulator counts for the two histories.

## KEL-241

The inventory maps 12 public and two internal GETs to their existing
KEL-256 and KEL-261 contract IDs. Internal POST preview and private invoice
proof belong to KEL-260 under KEL-242, together with generate and cancel.
KEL-265 owns the callback and requeue. KEL-266 owns the remaining finance
writes. Go health, readiness and Swagger are operational endpoints outside
the business router. No new Gateway route is required.

Build the Go and Rust Identity and Billing peers and Gateway Rust with the
pinned toolchains. Set KEL_FIXTURE_PG_PORT to the disposable database port.
Use fresh Go migrations for the first run. For the legacy arm, apply all
except the last two migrations per service, insert a synthetic user and
unrelated wallet, then upgrade through Identity 17 and Billing 20261006000000.
Load finance and operators SQL in that order for both databases. Apply
reads.sql to billing. Start the pinned Next.js checkout on 127.0.0.1:18300
with GATEWAY_API_URL set to http://127.0.0.1:18000. Use absolute paths.

```sh
python3 -B ops/local/billing/reads.py "$go_id" "$rust_id" "$go_bill" "$rust_bill" "$gateway" > "$capture/reads.json"
```

Repeat with legacy-reads.json. The runner compares Go → Rust → Go with
each Identity peer. It checks the entire Billing data dump after each run,
including pending jobs and expired invoices. It compares HTTP status, media
type, CSV disposition and bytes, and decoded JSON. Integral JSON numbers
such as 10 and 10.0 share a digest. The web check uses a safe JavaScript
integer for the wallet. The original finance fixture checks the larger
integer directly over HTTP. For empty reads use the empty function in
reads.py with a migrated, empty Billing database.

## KEL-268

Reset Billing to the finance and operators fixtures before **each**
command. For workers.py only, also apply workers.sql. Keep port 19091 free
for the local simulator. Use the same history for both directions.

```sh
python3 -B ops/local/billing/workers.py "$go_id" "$go_bill" "$rust_bill" > "$capture/go.json"
python3 -B ops/local/billing/workers.py "$go_id" "$rust_bill" "$go_bill" > "$capture/rust.json"
python3 -B ops/local/billing/grace.py "$rust_bill" > "$capture/grace-rust.json"
python3 -B ops/local/billing/grace.py "$go_bill" > "$capture/grace-go.json"
```

For restart.py, set private_payment_email_sent_at to NULL for the private
invoice after resetting. The simulator holds the first response until the
sending process is killed. The second peer must wait for lease expiry and
reuse the same idempotency key. This measures attempts and acknowledgements.
Provider deduplication depends on the provider's retention window.

```sh
python3 -B ops/local/billing/restart.py "$rust_bill" "$go_bill"
python3 -B ops/local/billing/restart.py "$go_bill" "$rust_bill"
```

Repeat workers.py and grace.py on the legacy arm with a legacy- prefix.
Run `python3 -B ops/local/billing/compare.py "$capture"` to regenerate the
summary. The callback fixture covers four Academic/Billing peer pairings
with worker polling disabled. The worker fixture uses a local Academic sink.

The lifecycle result exposes a difference. Go compares an in-memory timestamp
to the stored claim at microsecond precision. The failed resume remained
processing in Go and was pending for retry in Rust. When Go handled the
successful retry it again left the job processing. After lease expiry Rust
recovered it, with an extra resume request. Both paths ended active. The
fixture retains the observed attempt counts rather than treating them as equal.
