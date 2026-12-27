# KEL-238 Identity integration

Build the peers from [pins.json](pins.json). Use a disposable loopback
PostgreSQL cluster and Redis instance as in [finance](../finance/README.md).
The fixtures use isolated credentials, local sinks and the same listener
addresses on each handoff. Use KEL_FIXTURE_PG_PORT and absolute binary paths.
Keep raw captures outside the repository. They include synthetic test tokens.

Run each case with a fresh database for each direction and history. Apply
Go migrations twice. For the legacy arm, first migrate through Identity 15,
insert an unrelated synthetic user and then upgrade. Check the clean ledger
at 17. On tenant and platform fixtures run the Go seeder twice with
`-file seeders/000001_default_permissions_and_roles.sql`. Use a fresh Redis
namespace per case. Keep the same SQL and Redis state within a handoff.

From Gateway Rust, use these commands for each history. Replace the prefix
fresh with legacy for the upgraded fixture.

- Operators use finance/identity.sql followed by operators/identity.sql.
  Compile the Go probes in operators/{wire,academic,billing,chat} in
  their service modules. Compile finance/health.go from Identity Go.
- Checkout uses finance/identity.sql followed by checkout/identity.sql.
- Tenant uses the default RBAC seed. It runs both directions in one process.
- Platform uses platform-finance/fixture.sql and the corresponding Go or
  Rust platform-admin command. It checks applied and desired versions,
  Creator decisions and the operator's factor version.
- Clients use the operators fixture with class:read and chat:manage added
  to role 20. Migrate empty Academic and Chat databases and load
  finance/billing.sql into Billing.

```sh
python3 -B ops/local/identity/parity.py operators "$capture/fresh-operators.json" "$go" "$rust" "$wire" "$academic_probe" "$billing_probe" "$chat_probe" "$health"
python3 -B ops/local/identity/parity.py checkout "$capture/fresh-checkout.json" "$go" "$rust" "$gateway"
python3 -B ops/local/identity/parity.py checkout "$capture/fresh-checkout-reverse.json" "$rust" "$go" "$gateway"
python3 -B ops/local/identity/parity.py tenant "$capture/fresh-tenant.json" "$go" "$rust" "$gateway"
python3 -B ops/local/identity/parity.py platform-finance "$capture/fresh-platform-finance.json" "$go" "$gateway" "$go_admin" "$academic_probe" "$billing_probe"
python3 -B ops/local/identity/parity.py platform-finance "$capture/fresh-platform-finance-reverse.json" "$rust" "$gateway" "$rust_admin" "$academic_probe" "$billing_probe"
python3 -B ops/local/identity/clients.py "$capture/fresh-clients.json" "$go" "$rust" "$academic" "$billing" "$chat"
python3 -B ops/local/identity/compare.py "$capture" > evidence.json
```

The comparator checks HTTP statuses and decoded objects. It normalizes
generated IDs, timestamps, token values, unordered role and permission
collections, and the winner of a concurrent approval. The handoff exercises
the issued credentials against the opposite runtime. The internal session
check runs directly on Identity. The public API goes through Gateway Rust.

The runtime and RPC entries reference grouped probe digests, including the
strict tenant mode, Go clients and malformed Struct calls. The Rust callers
probe member access, revocation and service outage. The negative scope matrix
covers parent, Teacher, foreign tenant, inactive membership, expired and
replayed invitations, pending or stale platform claims, and revocation at
the password reset boundary.
