# KEL-257 and KEL-266

Use disposable loopback databases named identity and billing, an empty Redis
on 16379 and the service revisions in pins.json. Run the Go migrate commands
twice and the identity seed command twice with
`-file seeders/000001_default_permissions_and_roles.sql`. Verify clean
migration heads 17 and 20261006000000. For the legacy arm, start with the
migration sets excluding the last two migrations in each service. Insert
a legacy user and an unrelated tenant wallet before upgrading. Load fixture.sql
in identity and ../finance/billing.sql in billing. Reset both databases for
each arm.

Build the Go servers and platform-admin using `go build` from each service.
Build the Go clients in ../operators/{academic,billing} from their respective
service modules. Build both Rust services with `cargo build --locked`.
Use absolute binary paths and an empty capture directory. The runner starts
the servers, an email sink and a payment simulator. All identities are synthetic.

```sh
export KEL_FIXTURE_PG_PORT=55462
KEL_CAPTURE="$capture/freshgo.json" python3 -B exercise.py "$go_identity" "$go_billing" "$academic_client" "$billing_client" "$go_admin"
python3 -B readback.py "$rust_identity" "$rust_billing"
# Reset both databases and reload the fixtures.
KEL_CAPTURE="$capture/freshrust.json" python3 -B exercise.py "$rust_identity" "$rust_billing" "$academic_client" "$billing_client" "$rust_admin"
python3 -B readback.py "$go_identity" "$go_billing"
# Repeat on upgraded databases using legacygo.json and legacyrust.json.
python3 -B compare.py "$capture" > evidence.json
```

The comparison checks HTTP response bodies and status codes against Go. It
normalizes generated UUIDs, timestamp precision and time zones. The exercise
checks the winner and persisted effects of the cancellation race separately.
It also checks the last voucher use, one email, the ledger and audit rows,
and cross-runtime refund retry. Keep raw captures local. The evidence file
contains only revisions, contract identifiers, fixture names and status codes.
