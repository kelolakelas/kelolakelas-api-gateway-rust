//! Typed tenant messages reconstructed from the pinned Go descriptor projection.
//!
//! Field names, tags and types are transcribed from
//! `proto/tenant.descriptor.json`, which is itself a projection of the pinned
//! Go source at `0f8eae42`. Nothing here reads another checkout at build time.

pub mod tenant {
    /// `tenant.ValidateTenantRequest` — `tenant_id = 1:string`
    #[derive(Clone, PartialEq, ::prost::Message)]
    pub struct ValidateTenantRequest {
        #[prost(string, tag = "1")]
        pub tenant_id: ::prost::alloc::string::String,
    }

    /// `tenant.ValidateTenantResponse` — `is_active = 1:bool`, `message = 2:string`
    #[derive(Clone, PartialEq, ::prost::Message)]
    pub struct ValidateTenantResponse {
        #[prost(bool, tag = "1")]
        pub is_active: bool,
        #[prost(string, tag = "2")]
        pub message: ::prost::alloc::string::String,
    }

    /// `tenant.TenantPublicInfoRequest` — `tenant_ids = 1:repeated string`
    #[derive(Clone, PartialEq, ::prost::Message)]
    pub struct TenantPublicInfoRequest {
        #[prost(string, repeated, tag = "1")]
        pub tenant_ids: ::prost::alloc::vec::Vec<::prost::alloc::string::String>,
    }

    /// `tenant.TenantPublicInfo` — seven fields, tags 1..=7.
    ///
    /// `latitude`/`longitude` are `fixed64 double` in the Go descriptor; the
    /// projection is preserved exactly, including the absence of `optional`.
    #[derive(Clone, PartialEq, ::prost::Message)]
    pub struct TenantPublicInfo {
        #[prost(string, tag = "1")]
        pub tenant_id: ::prost::alloc::string::String,
        #[prost(string, tag = "2")]
        pub name: ::prost::alloc::string::String,
        #[prost(string, tag = "3")]
        pub address_formatted: ::prost::alloc::string::String,
        #[prost(double, tag = "4")]
        pub latitude: f64,
        #[prost(double, tag = "5")]
        pub longitude: f64,
        #[prost(bool, tag = "6")]
        pub has_location: bool,
        #[prost(bool, tag = "7")]
        pub is_active: bool,
    }

    /// `tenant.TenantPublicInfoResponse` — `tenants = 1:repeated TenantPublicInfo`
    #[derive(Clone, PartialEq, ::prost::Message)]
    pub struct TenantPublicInfoResponse {
        #[prost(message, repeated, tag = "1")]
        pub tenants: ::prost::alloc::vec::Vec<TenantPublicInfo>,
    }

    /// `tenant.TenantService` — two unary methods, transcribed from the
    /// pinned `tenant_grpc.pb.go`.
    #[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, PartialOrd, Ord, ::prost::Enumeration)]
    #[repr(i32)]
    pub enum TenantRpc {
        ValidateTenantStatus = 0,
        GetTenantPublicInfo = 1,
    }

    impl TenantRpc {
        /// Full method names exactly as the Go service registers them.
        pub const fn full_method(self) -> &'static str {
            match self {
                TenantRpc::ValidateTenantStatus => "/tenant.TenantService/ValidateTenantStatus",
                TenantRpc::GetTenantPublicInfo => "/tenant.TenantService/GetTenantPublicInfo",
            }
        }
    }

    /// Struct RPC payload used by the spike in both directions.
    ///
    /// The Go contract carries a `google.protobuf.Struct`-shaped attribute bag
    /// on the academic side; the spike exercises one Struct RPC per direction
    /// so the wire compatibility of `prost_types::Struct` is measured rather
    /// than assumed.
    #[derive(Clone, PartialEq, ::prost::Message)]
    pub struct TenantAttributes {
        #[prost(message, optional, tag = "1")]
        pub attributes: ::core::option::Option<::prost_types::Struct>,
    }
}

#[cfg(test)]
mod tests {
    use super::tenant::*;
    use ::prost::Message;

    fn roundtrip<M: Message + Default + PartialEq + std::fmt::Debug>(value: M) {
        let encoded = value.encode_to_vec();
        let decoded = M::decode(encoded.as_slice()).expect("decode");
        assert_eq!(value, decoded);
    }

    #[test]
    fn validate_request_field_tag_is_one() {
        let msg = ValidateTenantRequest {
            tenant_id: "t-1".into(),
        };
        let encoded = msg.encode_to_vec();
        // field 1, wire type 2 (length-delimited) => tag byte 0x0A
        assert_eq!(encoded[0], 0x0A);
        roundtrip(msg);
    }

    #[test]
    fn tenant_public_info_preserves_every_field_and_tag() {
        let info = TenantPublicInfo {
            tenant_id: "t-1".into(),
            name: "Sekolah".into(),
            address_formatted: "Jl. Satu".into(),
            latitude: -6.2,
            longitude: 106.8,
            has_location: true,
            is_active: true,
        };
        let encoded = info.encode_to_vec();
        // latitude is fixed64 (wire type 1) at field 4 => tag byte 0x21
        assert!(encoded.contains(&0x21), "latitude must be fixed64 at tag 4");
        roundtrip(info);
    }

    #[test]
    fn repeated_tenants_roundtrip() {
        let resp = TenantPublicInfoResponse {
            tenants: vec![TenantPublicInfo {
                tenant_id: "a".into(),
                name: "A".into(),
                address_formatted: String::new(),
                latitude: 0.0,
                longitude: 0.0,
                has_location: false,
                is_active: true,
            }],
        };
        roundtrip(resp);
    }

    #[test]
    fn struct_rpc_carries_typed_attributes_both_ways() {
        let mut map = ::prost_types::Struct::default().fields;
        map.insert(
            "role".to_string(),
            ::prost_types::Value {
                kind: Some(::prost_types::value::Kind::StringValue("admin".into())),
            },
        );
        let msg = TenantAttributes {
            attributes: Some(::prost_types::Struct { fields: map }),
        };
        roundtrip(msg);
    }

    #[test]
    fn full_method_names_match_the_go_service() {
        assert_eq!(
            TenantRpc::ValidateTenantStatus.full_method(),
            "/tenant.TenantService/ValidateTenantStatus"
        );
        assert_eq!(
            TenantRpc::GetTenantPublicInfo.full_method(),
            "/tenant.TenantService/GetTenantPublicInfo"
        );
    }
}
