# Embedded Swagger assets

`index.html` is the Gateway page from `internal/delivery/http/handler/swagger_handler.go`
at Go oracle commit `656b584193615cbe175dabc6ed96e6c20565e638`. The Rust
handler omits the final source newline, matching the Go string literal.

The `.gz` files are the unchanged contents of the public file system exported by
`github.com/swaggo/files` v1.0.1 (as locked by that oracle's `go.sum`), excluding
the upstream index replaced by the Gateway page. They are compressed at rest
for source transport; the Gateway decompresses them locally. No dependency on
Go, a CDN, or a filesystem path supplied by a request exists at runtime.

Upstream module checksum: `h1:J1bVJ4XHZNq0I46UU90611i9/YzdrF7x92oX1ig5IdE=`.
The Swagger UI project is Apache-2.0 licensed; Swaggo's distribution wrapper is
MIT licensed. Copies of both licenses are included alongside these assets.
