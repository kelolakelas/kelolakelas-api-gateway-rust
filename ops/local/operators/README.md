# Identity RPC and Billing operator comparisons

Use a disposable fixture network and the pinned Go and Rust sources in
`pins.json`. The SHA-256 pin covers the Identity projection
`proto/identity.rpc.json` copied at the specified Rust revision. The two
typed methods retain the existing tenant descriptor, and the five other
methods use bare protobuf Struct messages.

1. Follow [the finance fixture](../finance/README.md) to prepare both
   databases and Redis. Load `identity.sql` and `billing.sql` here after the
   corresponding finance fixtures. The synthetic private invoice has a
   prior email delivery timestamp to keep it outside Go's startup poller.
2. Build each peer as in the finance instructions. From each pinned Go
   module build its probe using `go build -o <output> <gateway>/ops/local/operators/<name>/main.go`.
   Use the Identity module for wire, and the Academic, Billing and Chat
   modules for their respective probes.
3. Run the comparison from Gateway Rust with the actual fixture port and
   binary paths.

```sh
KEL_FIXTURE_PG_PORT=5432 python3 -B ops/local/operators/parity.py \
  /tmp/go-identity /tmp/identity-server /tmp/go-billing /tmp/billing-server \
  /tmp/wire /tmp/academic /tmp/billing-probe /tmp/chat
```

The runner changes synthetic assignments, membership and policy records
while the listeners run, restores the fixture, and checks SQL counts and
Redis key counts. The Billing comparisons use both Identity peers. The
data-only Billing dump is hashed before and after each run. The internal
POSTs are captured from the Go baseline for the later invoice work.
The launcher provides input-only contract lists for 278 and 261.
