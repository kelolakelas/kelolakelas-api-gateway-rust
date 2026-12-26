# KEL-237 local cutover

The fixture owns a single Chat listener behind one Gateway. Use disposable
databases, loopback services and synthetic users. Never run against shared
databases. The runner changes a membership and starts and stops the servers.
Use a fresh database for each replay.

| Component | Go | Rust |
| --- | --- | --- |
| Chat | `2ddc1be448accd14353ec82a534e4eab6d2faa03` | `c5480fd97b78da0faa39c5ffc64ba8e7126796a0` |
| Identity | `b38991a1c95295262061973f97867901958c135c` | — |
| Academic | `b5b197a062971e165b73ff9163ca4483514251ac` | `594d553986cd48c16a3c8544b5535d4d992fdf90` |
| Gateway | `656b584193615cbe175dabc6ed96e6c20565e638` | `91ababcfe006aa97845dc2132cad134ddf8d4323` |
| Web | `2ca20fabe286e35d9872da3f80224b299a925076` | — |

## Live switch with the web helpers

Apply the ordered Go migrations to fresh PostgreSQL 16 databases named
`identity`, `academic` and `chat`. Load `ops/local/finance/identity.sql` and
then `ops/local/chat/identity.sql` into Identity. Load `ops/local/chat/academic.sql`
into Academic. Start a dedicated Redis at 127.0.0.1:16379. Leave ports
18000, 18080, 18081, 18083 and 50051 free. Use Node 24+ and `psql`.
Set `PGPASSWORD` if required. Build Go binaries with `go build -o <output> ./cmd/server`
and Rust binaries with `cargo build --locked` at the listed revisions.

```sh
KEL_FIXTURE_PG_PORT=5432 node ops/local/chat/cutover.mjs \
  /tmp/go-identity /tmp/kel-gateway /tmp/go-academic \
  /tmp/go-chat /tmp/chat-server /path/to/kelolakelas-web/lib/chat.ts
```

Repeat with the Rust Academic binary. The browser-compatible WebSocket
client and the web module's URL, event and merge helpers exercise the
same host across a graceful Go → Rust → Go switch. The runner discards
a send response, checks stale and replayed tickets, replays the exact
Academic event, verifies system and parent actors, and reads the stored
timeline. Expect three rooms, four messages, one read marker and one
non-null source event. No background workers are needed.

## Sealed comparison

Use the reviewed C7 collector work copy. The scripts and their Go seals
are external inputs. The isolated collector runs the integration, REST,
internal and WebSocket arms on both fresh and v3-to-v4 legacy fixtures.
Use the respective `kel_chat_*_collect.arm` functions with independent
Go and Rust processes, a reset per case, and the collector's egress
probe on every arm. Install the REST driver in the tools container along
with the internal and WebSocket drivers. Write the unmodified arm JSON
as `capture-<fixture>-<side>.json` for the integration and
`{rest,internal,ws}-<fixture>-<side>.json` for the three other families.
Record `teardown.json` with `ownedAbsent` and `networkAbsent` after cleanup.

```sh
PYTHONPATH=/path/to/C7/repo/scripts python3 -B ops/local/chat/proof.py \
  --fresh /path/to/fresh-cutover /path/to/fresh-leaves \
  --legacy /path/to/legacy-cutover /path/to/legacy-leaves
```

The proof rebuilds the projections against the four existing Go seals
and checks inventory coverage. Only publish the 34 normalized rows.
Keep raw captures and sandbox journals private.
