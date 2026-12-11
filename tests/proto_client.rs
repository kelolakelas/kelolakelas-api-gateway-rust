//! Loopback wire tests for the `kel-proto-client` probe against an in-test
//! gRPC peer that answers like the Go Identity service (or deliberately not).

use std::{
    convert::Infallible,
    task::{Context, Poll},
    time::Duration,
};

use kelolakelas_api_gateway_rust::{
    client::{ABSENT_MEMBER, MEMBERSHIP_METHOD, VALIDATE_METHOD, probe},
    tenant::{ValidateTenantRequest, ValidateTenantResponse},
};
use prost_types::{Struct, Value, value::Kind};
use tokio::net::TcpListener;
use tonic::{
    Code, Request, Response, Status,
    body::Body,
    codegen::{BoxFuture, Service, http},
    server::{Grpc, NamedService, UnaryService},
    transport::{Endpoint, Server, server::TcpIncoming},
};

const TENANT: &str = "11111111-1111-4111-8111-111111111111";

#[derive(Clone, Copy)]
enum Peer {
    Go,
    AcceptsEmptyStruct,
    InactiveTenant,
}

#[derive(Clone)]
struct TenantSvc(Peer);
#[derive(Clone)]
struct MembershipSvc(Peer);

impl NamedService for TenantSvc {
    const NAME: &'static str = "tenant.TenantService";
}
impl NamedService for MembershipSvc {
    const NAME: &'static str = "tenant.MembershipService";
}

impl UnaryService<ValidateTenantRequest> for TenantSvc {
    type Response = ValidateTenantResponse;
    type Future = BoxFuture<Response<Self::Response>, Status>;
    fn call(&mut self, request: Request<ValidateTenantRequest>) -> Self::Future {
        let active =
            request.get_ref().tenant_id == TENANT && !matches!(self.0, Peer::InactiveTenant);
        Box::pin(async move {
            Ok(Response::new(ValidateTenantResponse {
                is_active: active,
                message: if active {
                    "Tenant is active"
                } else {
                    "Tenant not found"
                }
                .into(),
            }))
        })
    }
}

impl UnaryService<Struct> for MembershipSvc {
    type Response = Struct;
    type Future = BoxFuture<Response<Self::Response>, Status>;
    fn call(&mut self, request: Request<Struct>) -> Self::Future {
        let input = request.into_inner();
        let peer = self.0;
        Box::pin(async move {
            let member = input.fields.get("member_id").and_then(|v| v.kind.clone());
            if input.fields.is_empty() && !matches!(peer, Peer::AcceptsEmptyStruct) {
                return Err(Status::invalid_argument("tenant_id is required"));
            }
            let active =
                member != Some(Kind::StringValue(ABSENT_MEMBER.into())) && !input.fields.is_empty();
            Ok(Response::new(Struct {
                fields: [(
                    "active".to_string(),
                    Value {
                        kind: Some(Kind::BoolValue(active)),
                    },
                )]
                .into(),
            }))
        })
    }
}

macro_rules! route {
    ($svc:ty, $path:expr) => {
        impl Service<http::Request<Body>> for $svc {
            type Response = http::Response<Body>;
            type Error = Infallible;
            type Future = BoxFuture<Self::Response, Self::Error>;
            fn poll_ready(&mut self, _: &mut Context<'_>) -> Poll<Result<(), Self::Error>> {
                Poll::Ready(Ok(()))
            }
            fn call(&mut self, request: http::Request<Body>) -> Self::Future {
                let svc = self.clone();
                Box::pin(async move {
                    if request.uri().path() != $path {
                        return Ok(Status::unimplemented("").into_http());
                    }
                    Ok(Grpc::new(tonic_prost::ProstCodec::default())
                        .unary(svc, request)
                        .await)
                })
            }
        }
    };
}
route!(TenantSvc, VALIDATE_METHOD);
route!(MembershipSvc, MEMBERSHIP_METHOD);

async fn run_against(peer: Peer) -> Result<(), probe::ProbeError> {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    let (_reporter, health) = tonic_health::server::health_reporter();
    let server = tokio::spawn(
        Server::builder()
            .add_service(health)
            .add_service(TenantSvc(peer))
            .add_service(MembershipSvc(peer))
            .serve_with_incoming(TcpIncoming::from(listener)),
    );
    let channel = Endpoint::from_shared(format!("http://{addr}"))
        .unwrap()
        .connect_timeout(Duration::from_secs(2))
        .connect()
        .await
        .unwrap();
    let result = probe::run(channel, TENANT).await;
    server.abort();
    result
}

#[tokio::test]
async fn probe_passes_against_a_go_shaped_peer() {
    assert_eq!(run_against(Peer::Go).await, Ok(()));
}

#[tokio::test]
async fn probe_fails_when_the_peer_accepts_an_empty_struct() {
    let error = run_against(Peer::AcceptsEmptyStruct).await.unwrap_err();
    assert!(matches!(
        error,
        probe::ProbeError::Unexpected {
            step: "empty-membership",
            ..
        }
    ));
}

#[tokio::test]
async fn probe_fails_when_the_tenant_is_not_active() {
    let error = run_against(Peer::InactiveTenant).await.unwrap_err();
    assert!(matches!(
        error,
        probe::ProbeError::Unexpected { step: "tenant", .. }
    ));
}

#[tokio::test]
async fn probe_reports_unreachable_methods_as_rpc_errors() {
    // A peer without the membership service: the second call must fail with
    // the actual gRPC status rather than a guessed answer.
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    let server = tokio::spawn(
        Server::builder()
            .add_service(TenantSvc(Peer::Go))
            .serve_with_incoming(TcpIncoming::from(listener)),
    );
    let channel = Endpoint::from_shared(format!("http://{addr}"))
        .unwrap()
        .connect()
        .await
        .unwrap();
    let error = probe::run(channel, TENANT).await.unwrap_err();
    server.abort();
    assert!(matches!(
        error,
        probe::ProbeError::Rpc {
            step: "membership",
            code: Code::Unimplemented,
            ..
        }
    ));
}
