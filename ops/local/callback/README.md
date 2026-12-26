# KEL-265 callback fixture

Run with fresh, disposable PostgreSQL 16 databases named `academic` and
`billing` on loopback. Apply ordered Go migrations for each. The script
seeds its own transactions, students and classes. Set `PGPASSWORD` when
required. Keep 18081, 18082 and 19091 free. Recreate both databases before
each replay. Use only synthetic data.

| Peer | Go | Rust |
| --- | --- | --- |
| Billing | `147226cd1640d2baa21eb80302303cbdb48e3232` | `ee1e3799f12ac2c27e7b11c94387c2035f9c86c1` |
| Academic | `b5b197a062971e165b73ff9163ca4483514251ac` | `594d553986cd48c16a3c8544b5535d4d992fdf90` |

Build each Go peer with `go build -o <output> ./cmd/server` and each Rust peer
with `cargo build --locked`. Run from the Gateway checkout.

```sh
KEL_FIXTURE_PG_PORT=5432 python3 -B ops/local/callback/parity.py \
  /tmp/go-billing /tmp/billing-server /tmp/go-academic /tmp/academic-server
```

The loopback simulator verifies the signed status request, replies with the
stored order and reference, and counts the outcome emails. The runner uses
the opt-in invoice profile with workers disabled. It checks both wire formats,
invalid signatures, timeout and mismatched confirmation, terminal outcomes,
late payment, sandbox, renewal, a stale lease, manual requeue, replay after
switching Billing runtimes and concurrent delivery. It compares persisted
ledger, balance and enrollment effects across all four peer combinations.
