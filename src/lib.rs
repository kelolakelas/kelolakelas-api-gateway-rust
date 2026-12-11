//! KelolaKelas API Gateway Rust — local Gateway leaf and Identity proto client.
//!
//! The tenant contract is transcribed from its pinned descriptor projection;
//! this crate never reads across checkouts at build time.

pub mod client;
pub mod contract;
pub mod gateway;
pub mod gateway_config;
pub mod gateway_server;

pub use contract::tenant;

/// Pinned descriptor digest the gateway consumes.
pub const PINNED_DESCRIPTOR_DIGEST: &str =
    "801ea85a74e01c1e1de6481e493e5324e6af7337bf82d360395a39c50c08c830";

/// Spike version marker.
pub const SPIKE_VERSION: &str = env!("CARGO_PKG_VERSION");
