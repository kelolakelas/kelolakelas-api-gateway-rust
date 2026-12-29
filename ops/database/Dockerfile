# syntax=docker/dockerfile:1
FROM rust:1.100.1-slim AS build
WORKDIR /build
COPY Cargo.toml Cargo.lock ./
COPY src/ src/
COPY migrations/ migrations/
RUN --mount=type=cache,target=/usr/local/cargo/registry \
    cargo build --locked --release --bin kel-db

FROM gcr.io/distroless/cc-debian13:nonroot AS runtime
USER 65532:65532
COPY --from=build /build/target/release/kel-db /usr/local/bin/kel-db
ENTRYPOINT ["/usr/local/bin/kel-db"]
