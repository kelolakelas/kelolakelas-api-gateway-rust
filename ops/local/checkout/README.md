# Auth and checkout comparisons

Run inside a disposable environment with PostgreSQL 16 and Redis on loopback.
Use [the finance setup](../finance/README.md) with the source revisions in
`pins.json`, then apply `identity.sql` and `billing.sql` here to the fresh
finance databases. The runner mutates synthetic accounts and payments.
Start with fresh databases for every replay.

Build each Go peer with `go build -o <output> ./cmd/server` and each Rust
peer with `cargo build --locked`. The runner supplies synthetic environment
settings, a loopback HTTP simulator for Duitku and Resend, and an explicit
writable Billing invoice profile. It uses ports 18080, 18082, 50051, 16379
and 19091. Leave 16378 unused for the Redis outage case.

```sh
KEL_FIXTURE_PG_PORT=5432 python3 -B ops/local/checkout/parity.py \
  /tmp/go-identity /tmp/identity-server /tmp/go-billing /tmp/billing-server
```

The comparisons include reading Go-issued credentials in Rust, consuming
Rust-issued credentials in Go, both directions of password reset, TOTP
enrollment and verification, and invitation acceptance by Go. The payment
cases exercise the existing voucher trigger, credential scope, six-way
concurrency, timeouts, reissue, cancellation, and provider request identity.
No production accounts, keys or provider endpoints are needed.
