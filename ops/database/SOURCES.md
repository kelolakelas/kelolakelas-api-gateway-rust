# Migration ownership

The Rust deployment CLI owns the forward SQL under `migrations/<service>`. Each file is copied byte for byte from `migrations/` at the revision below. Keep the numeric prefix, never edit released SQL, and add new versions to `src/catalog.rs` in numeric order. The migration CLI only upgrades. Restore a verified backup for a schema rollback.

| Service | Source repository | Revision | Files | Target version |
| --- | --- | --- | ---: | ---: |
| identity | kelolakelas-identity-service | `b38991a1c95295262061973f97867901958c135c` | 18 | 17 |
| academic | kelolakelas-academic-service | `164f20071811de59d62381ea31a517ee9943090b` | 19 | 1790900007 |
| billing | kelolakelas-billing-service | `42a86cf19ec515fc97f37c3f54059c24312e6d13` | 20 | 20261006000000 |
| chat | kelolakelas-chat-service | `2ddc1be448accd14353ec82a534e4eab6d2faa03` | 4 | 4 |
