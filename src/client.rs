//! Gateway-side spike client.
//!
//! Proves the contract works in the other direction: the gateway encodes the
//! typed messages and a Struct RPC payload, and an in-process echo server
//! decodes them. This is a stamp-level wire compatibility check — the real
//! cross-language parity is measured by the collector inside the sandbox.

use crate::contract::tenant::*;
use prost::Message;

/// Encode a validate request exactly as the gateway would put it on the wire.
pub fn encode_validate(tenant_id: &str) -> Vec<u8> {
    ValidateTenantRequest {
        tenant_id: tenant_id.to_string(),
    }
    .encode_to_vec()
}

/// Decode a validate response produced by the Identity peer.
pub fn decode_validate(bytes: &[u8]) -> Result<ValidateTenantResponse, prost::DecodeError> {
    ValidateTenantResponse::decode(bytes)
}

/// Build the Struct RPC attribute bag the gateway sends upward.
pub fn attributes(pairs: &[(&str, &str)]) -> TenantAttributes {
    let mut fields = std::collections::BTreeMap::new();
    for (k, v) in pairs {
        fields.insert(
            (*k).to_string(),
            prost_types::Value {
                kind: Some(prost_types::value::Kind::StringValue((*v).to_string())),
            },
        );
    }
    TenantAttributes {
        attributes: Some(prost_types::Struct { fields }),
    }
}

/// Round-trip a Struct RPC payload through the wire format.
pub fn roundtrip_attributes(value: TenantAttributes) -> Option<TenantAttributes> {
    let bytes = value.encode_to_vec();
    TenantAttributes::decode(bytes.as_slice()).ok()
}

/// Full gRPC method path for the validate call, from the pinned descriptor.
pub const VALIDATE_METHOD: &str = "/tenant.TenantService/ValidateTenantStatus";

/// Full gRPC method path for the public-info call.
pub const PUBLIC_INFO_METHOD: &str = "/tenant.TenantService/GetTenantPublicInfo";

/// Full gRPC method path of the Identity membership check (bare Struct).
pub const MEMBERSHIP_METHOD: &str = "/tenant.MembershipService/CheckActiveMembership";

/// Full gRPC method path of the standard health check.
pub const HEALTH_METHOD: &str = "/grpc.health.v1.Health/Check";

/// Member id that the spike asks about and that no fixture tenant contains.
pub const ABSENT_MEMBER: &str = "00000000-0000-4000-8000-000000000099";

/// Wire-level Identity probe used by the `kel-proto-client` bin.
///
/// Issues exactly four unary calls, in this order, and validates each decoded
/// response before the next one: typed `ValidateTenantStatus`, membership for
/// an absent member, membership with an empty Struct (must be
/// InvalidArgument), and health for the empty service (must be SERVING).
pub mod probe {
    use super::*;
    use prost_types::{Struct, Value, value::Kind};
    use tonic::{
        Code, Request, Status, client::Grpc, codegen::http::uri::PathAndQuery, transport::Channel,
    };
    use tonic_health::pb::{
        HealthCheckRequest, HealthCheckResponse, health_check_response::ServingStatus,
    };

    #[derive(Debug, PartialEq)]
    pub enum ProbeError {
        /// A call that had to succeed returned a gRPC error.
        Rpc {
            step: &'static str,
            code: Code,
            message: String,
        },
        /// A call returned OK but the decoded response is not the expected one.
        Unexpected { step: &'static str, detail: String },
    }

    impl std::fmt::Display for ProbeError {
        fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
            match self {
                ProbeError::Rpc {
                    step,
                    code,
                    message,
                } => {
                    write!(f, "{step}: gRPC {code:?}: {message}")
                }
                ProbeError::Unexpected { step, detail } => write!(f, "{step}: {detail}"),
            }
        }
    }

    impl std::error::Error for ProbeError {}

    fn unexpected(step: &'static str, detail: impl Into<String>) -> ProbeError {
        ProbeError::Unexpected {
            step,
            detail: detail.into(),
        }
    }

    fn rpc(step: &'static str, status: Status) -> ProbeError {
        ProbeError::Rpc {
            step,
            code: status.code(),
            message: status.message().to_string(),
        }
    }

    pub fn membership_lookup(tenant_id: &str, member_id: &str) -> Struct {
        Struct {
            fields: [("tenant_id", tenant_id), ("member_id", member_id)]
                .into_iter()
                .map(|(key, value)| {
                    (
                        key.to_string(),
                        Value {
                            kind: Some(Kind::StringValue(value.to_string())),
                        },
                    )
                })
                .collect(),
        }
    }

    pub fn check_tenant(response: &ValidateTenantResponse) -> Result<(), ProbeError> {
        if response.is_active && response.message == "Tenant is active" {
            Ok(())
        } else {
            Err(unexpected(
                "tenant",
                format!(
                    "expected active tenant, got is_active={} message={:?}",
                    response.is_active, response.message
                ),
            ))
        }
    }

    pub fn check_absent_member(response: &Struct) -> Result<(), ProbeError> {
        let active = response.fields.get("active").and_then(|v| v.kind.as_ref());
        if response.fields.len() == 1 && active == Some(&Kind::BoolValue(false)) {
            Ok(())
        } else {
            Err(unexpected(
                "membership",
                format!("expected exactly {{active:false}}, got {response:?}"),
            ))
        }
    }

    pub fn check_rejected(result: Result<Struct, Status>) -> Result<(), ProbeError> {
        match result {
            Err(status) if status.code() == Code::InvalidArgument => Ok(()),
            Err(status) => Err(rpc("empty-membership", status)),
            Ok(response) => Err(unexpected(
                "empty-membership",
                format!("empty Struct must be InvalidArgument, got OK {response:?}"),
            )),
        }
    }

    pub fn check_health(response: &HealthCheckResponse) -> Result<(), ProbeError> {
        if response.status == ServingStatus::Serving as i32 {
            Ok(())
        } else {
            Err(unexpected(
                "health",
                format!("expected SERVING, got status {}", response.status),
            ))
        }
    }

    async fn unary<In, Out>(
        grpc: &mut Grpc<Channel>,
        path: &'static str,
        input: In,
    ) -> Result<Out, Status>
    where
        In: prost::Message + Send + Sync + 'static,
        Out: prost::Message + Default + Send + Sync + 'static,
    {
        grpc.ready()
            .await
            .map_err(|error| Status::unavailable(error.to_string()))?;
        grpc.unary(
            Request::new(input),
            PathAndQuery::from_static(path),
            tonic_prost::ProstCodec::default(),
        )
        .await
        .map(|response| response.into_inner())
    }

    /// Run the four calls in order; stop at the first failed validation.
    pub async fn run(channel: Channel, tenant_id: &str) -> Result<(), ProbeError> {
        let mut grpc = Grpc::new(channel);

        let tenant: ValidateTenantResponse = unary(
            &mut grpc,
            VALIDATE_METHOD,
            ValidateTenantRequest {
                tenant_id: tenant_id.to_string(),
            },
        )
        .await
        .map_err(|status| rpc("tenant", status))?;
        check_tenant(&tenant)?;

        let member: Struct = unary(
            &mut grpc,
            MEMBERSHIP_METHOD,
            membership_lookup(tenant_id, ABSENT_MEMBER),
        )
        .await
        .map_err(|status| rpc("membership", status))?;
        check_absent_member(&member)?;

        check_rejected(unary(&mut grpc, MEMBERSHIP_METHOD, Struct::default()).await)?;

        let health: HealthCheckResponse = unary(
            &mut grpc,
            HEALTH_METHOD,
            HealthCheckRequest {
                service: String::new(),
            },
        )
        .await
        .map_err(|status| rpc("health", status))?;
        check_health(&health)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn encoded_validate_request_uses_tag_one_length_delimited() {
        let bytes = encode_validate("t-42");
        assert_eq!(bytes[0], 0x0A, "field 1, wire type 2");
        let decoded = ValidateTenantRequest::decode(bytes.as_slice()).unwrap();
        assert_eq!(decoded.tenant_id, "t-42");
    }

    #[test]
    fn gateway_decodes_identity_response() {
        let original = ValidateTenantResponse {
            is_active: true,
            message: "active".into(),
        };
        let decoded = decode_validate(&original.encode_to_vec()).unwrap();
        assert_eq!(original, decoded);
    }

    #[test]
    fn struct_rpc_survives_the_wire_both_ways() {
        let built = attributes(&[("role", "admin"), ("tenant", "t-42")]);
        let back = roundtrip_attributes(built.clone()).expect("decode");
        assert_eq!(built, back);
        let fields = back.attributes.unwrap().fields;
        assert_eq!(fields.len(), 2);
    }

    #[test]
    fn method_paths_match_the_pinned_descriptor() {
        assert_eq!(
            VALIDATE_METHOD,
            "/tenant.TenantService/ValidateTenantStatus"
        );
        assert_eq!(
            PUBLIC_INFO_METHOD,
            "/tenant.TenantService/GetTenantPublicInfo"
        );
    }

    #[test]
    fn probe_validators_accept_only_the_go_answers() {
        use probe::*;
        use prost_types::{Struct, Value, value::Kind};
        use tonic::{Code, Status};
        use tonic_health::pb::HealthCheckResponse;

        let active = ValidateTenantResponse {
            is_active: true,
            message: "Tenant is active".into(),
        };
        assert_eq!(check_tenant(&active), Ok(()));
        for wrong in [
            ValidateTenantResponse::default(),
            ValidateTenantResponse {
                is_active: true,
                message: "active".into(),
            },
            ValidateTenantResponse {
                is_active: false,
                message: "Tenant is active".into(),
            },
        ] {
            assert!(check_tenant(&wrong).is_err());
        }

        let reply = |kind| Struct {
            fields: [("active".to_string(), Value { kind: Some(kind) })].into(),
        };
        assert_eq!(check_absent_member(&reply(Kind::BoolValue(false))), Ok(()));
        assert!(check_absent_member(&reply(Kind::BoolValue(true))).is_err());
        assert!(check_absent_member(&reply(Kind::StringValue("false".into()))).is_err());
        assert!(check_absent_member(&Struct::default()).is_err());

        assert_eq!(
            check_rejected(Err(Status::invalid_argument("tenant_id is required"))),
            Ok(())
        );
        assert!(matches!(
            check_rejected(Err(Status::internal("db"))),
            Err(ProbeError::Rpc {
                code: Code::Internal,
                ..
            })
        ));
        assert!(check_rejected(Ok(Struct::default())).is_err());

        assert_eq!(check_health(&HealthCheckResponse { status: 1 }), Ok(()));
        assert!(check_health(&HealthCheckResponse { status: 2 }).is_err());
        assert!(check_health(&HealthCheckResponse { status: 0 }).is_err());

        let lookup = membership_lookup("t", ABSENT_MEMBER);
        assert_eq!(lookup.fields.len(), 2);
        assert_eq!(
            lookup.fields["member_id"].kind,
            Some(Kind::StringValue(ABSENT_MEMBER.into()))
        );
    }

    #[test]
    fn pinned_transport_families_construct() {
        // tonic endpoint construction proves the pinned transport family
        // links; no connection is opened.
        let _endpoint = tonic::transport::Endpoint::from_static("http://127.0.0.1:50051");
        // reqwest with the pinned rustls-manual-roots stack builds offline.
        let _http = reqwest::Client::builder().build().expect("reqwest client");
        // redis client construction only parses the URL; no connection opens.
        let _redis = redis::Client::open("redis://127.0.0.1:6379/").expect("redis client");
        let _id = uuid::Uuid::new_v4();
    }
}
