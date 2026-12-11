use std::process::ExitCode;

use kelolakelas_api_gateway_rust::{gateway_config::Config, gateway_server};

#[tokio::main]
async fn main() -> ExitCode {
    let config = match Config::load() {
        Ok(config) => config,
        Err(error) => {
            eprintln!("Failed to load configuration: {error}");
            return ExitCode::FAILURE;
        }
    };
    if let Err(error) = gateway_server::run(config).await {
        eprintln!("API Gateway stopped with error: {error}");
        return ExitCode::FAILURE;
    }
    ExitCode::SUCCESS
}
