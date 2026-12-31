# syntax=docker/dockerfile:1
FROM rust:1.100.1-slim AS build
WORKDIR /build
COPY Cargo.toml Cargo.lock ./
COPY src/ src/
RUN --mount=type=cache,target=/usr/local/cargo/registry \
    --mount=type=cache,id=kel284-api-git,target=/usr/local/cargo/git \
    --mount=type=cache,id=kel284-api-target,target=/build/target,sharing=locked \
    cargo build --locked --release --bin kel-gateway \
    && install -D target/release/kel-gateway /out/kel-gateway

FROM gcr.io/distroless/cc-debian13:nonroot AS runtime
USER 65532:65532

# Only CI builds this target. Exercise the runtime CA store with the locked HTTP client.
FROM build AS check-build
COPY examples/https_check.rs examples/
RUN --mount=type=cache,target=/usr/local/cargo/registry \
    --mount=type=cache,id=kel284-api-git,target=/usr/local/cargo/git \
    --mount=type=cache,id=kel284-api-target,target=/build/target,sharing=locked \
    cargo build --locked --release --example https_check \
    && install -D target/release/examples/https_check /out/https_check

FROM runtime AS https-check
COPY --from=check-build /out/https_check /https_check
ENTRYPOINT ["/https_check"]

FROM runtime AS server
COPY --from=build /out/kel-gateway /usr/local/bin/kel-gateway
EXPOSE 8000
ENTRYPOINT ["/usr/local/bin/kel-gateway"]
