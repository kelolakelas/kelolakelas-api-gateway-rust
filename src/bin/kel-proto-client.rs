//! `kel-proto-client <tenant-id>`: gateway-side gRPC probe of the Identity
//! contract at `KEL_PROTO_GRPC_TARGET`. Exits 0 only when all four calls
//! return the validated Go answers. Stdout is not evidence; the collector's
//! relay records the actual frames.

use std::time::Duration;

use kelolakelas_api_gateway_rust::client::probe;
use tonic::transport::Endpoint;

#[tokio::main]
async fn main() -> Result<(), Box<dyn std::error::Error + Send + Sync>> {
    let mut args = std::env::args().skip(1);
    let (Some(tenant_id), None) = (args.next(), args.next()) else {
        return Err("usage: kel-proto-client <tenant-id>".into());
    };
    let target =
        std::env::var("KEL_PROTO_GRPC_TARGET").map_err(|_| "KEL_PROTO_GRPC_TARGET is required")?;
    let channel = Endpoint::from_shared(target)?
        .connect_timeout(Duration::from_secs(2))
        .timeout(Duration::from_secs(5))
        .connect()
        .await?;
    probe::run(channel, &tenant_id).await?;
    Ok(())
}
