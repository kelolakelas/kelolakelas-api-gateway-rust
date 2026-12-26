# Identity and Billing local comparison

Use a disposable network with PostgreSQL 16 on loopback and Redis on 127.0.0.1:16379.
Keep 16378 unused for the degraded probe. The runner uses ports 18080, 18082 and
50051 and requires Python 3, pg_dump and the five local binaries below.

1. Apply each Go service's ordered up migrations to fresh databases named
   `identity` and `billing`. Load the matching SQL file in this directory once.
2. Build each Go peer with `go build -o <output> ./cmd/server` at the SHA in
   `pins.json`. From the Go Identity module build `health.go` with
   `go build -o <probe> <gateway>/ops/local/finance/health.go`.
3. Build both Rust binaries with `cargo build --locked`. From the Gateway
   checkout run the following with the actual local paths.

```sh
KEL_FIXTURE_PG_PORT=5432 python3 ops/local/finance/parity.py \
  /tmp/go-identity /tmp/identity-server /tmp/go-billing /tmp/billing-server /tmp/health
```

The runner switches the two Identity implementations on the same listeners,
then leaves Go Identity serving permissions for both Billing implementations.
It compares HTTP status, media type, disposition, decoded JSON and raw CSV,
checks the gRPC health status, and hashes the Billing data before and after
each run. The script uses synthetic identities, disables the configurable
workers and makes no provider calls. For the database outage case, pause the
disposable PostgreSQL instance while the Identity listener is running and
probe /ready and /health. Resume the instance before the next run.

`launcher --abi kelolakelas.local-fixture/v1 leaf-inputs --issue 243` and
`--issue 256` expose the contract IDs to the isolated collector. The runner
is separate from the input-only launcher.
