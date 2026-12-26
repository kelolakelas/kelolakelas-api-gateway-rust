# KEL-255 tenant fixture

Use a disposable PostgreSQL 16 instance on loopback with a fresh `identity`
database. Apply the ordered Go migrations and
`seeders/000001_default_permissions_and_roles.sql` before each run. Use a
dedicated empty Redis at 127.0.0.1:16379. The runner uses 18080, 50051 and a
local email sink on 19091. Set `PGPASSWORD` if the database requires a password.

Build the Go server from `b38991a1c95295262061973f97867901958c135c` with
`go build -o /tmp/go-identity ./cmd/server`. At Rust revision
`c936ccfa9f61dfa044a3c0a9755ef2aabe455ddd`, use `cargo build --locked`.

```sh
KEL_FIXTURE_PG_PORT=5432 python3 -B ops/local/tenant/parity.py \
  /tmp/go-identity /tmp/identity-server
```

The runner exercises both directions of the handoff against one database.
It checks the invitation email outcome, role and membership scope, Redis
permissions and TTL, replay after revocation and expiry, wallet creation and
the number of memberships. All accounts are synthetic. Recreate the database
before replaying, since the fixture persists users and roles.
