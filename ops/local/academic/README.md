# KEL-240 Academic checkout handoff

Run in a disposable loopback environment with [these peer revisions](pins.json).
Use the Gateway built from this checkout. Follow the [finance setup](../finance/README.md)
for PostgreSQL and Redis. Use only synthetic credentials and a dedicated Redis
instance. The script binds the local Duitku and email simulator to port 19091.

Create databases named identity, academic, billing and chat. Apply each Go
migration set twice. For the upgraded fixture first apply all except the last
two migrations per service, then upgrade. Check `schema_migrations` for clean
heads 17, 1790900007, 20261006000000 and 4 respectively. Seed Identity twice
with `seeders/000001_default_permissions_and_roles.sql` and load
[fixture.sql](fixture.sql) once into Identity. Reset the databases and Redis
between runs. Keep them intact across the handoff.

From the Gateway root, with absolute paths and KEL_FIXTURE_PG_PORT set to the
disposable cluster, run the following for both histories.

```sh
python3 -B ops/local/academic/parity.py "$rust_identity" "$gateway" "$go_academic" "$rust_academic" "$go_billing" "$rust_chat"
```

The script starts Academic Go, stops it before starting Rust on the same port
and stops Rust before restarting Go. Academic workers are disabled. The test
races two students for one seat, retries the winning checkout in Rust and
approves the second of two private slots. It replays each signed callback as
JSON and form data through the Gateway. Two invoices, two active enrollments,
two completed activations and one private schedule must remain. The sandbox
simulator must produce zero wallet credits and ledger entries. Go reads the
attendance and report written by Rust and the activated enrollment.

For worker handoff and recovery use the separate KEL-267 worker suite. For
non-sandbox credit and reconciliation checks use the [callback suite](../callback/README.md).
