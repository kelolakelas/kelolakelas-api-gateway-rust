//! Explicit `/api/v1` proxy routes with Go's session, platform and tenant guards.
//! Other leaves own their additional routes and WebSocket upgrades.

use std::{sync::Arc, time::SystemTime};

use axum::{
    extract::Request,
    http::{HeaderMap, HeaderValue, Method, StatusCode, header},
    response::Response,
};
use reqwest::Url;

use super::{
    Gateway, jwt,
    proxy::{self, envelope},
};

const INTERNAL_SESSION_CHECK: &str = "/api/v1/internal/session/check";
const ZERO_TENANT: &str = "00000000-0000-0000-0000-000000000000";

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub(super) enum Guard {
    Public,
    Session,
    Platform,
    Tenant,
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub(super) enum Upstream {
    Identity,
    Academic,
    Billing,
}

/// Route lookup on the decoded path, as gin matches `URL.Path`.
pub(super) fn route(method: &Method, path: &[u8]) -> Option<(Guard, Upstream)> {
    use Guard::{Platform, Public, Session, Tenant};
    use Upstream::{Academic, Billing, Identity};
    Some(match (method, path) {
        (&Method::POST, b"/api/v1/auth/login" | b"/api/v1/invitations/register") => {
            (Public, Identity)
        }
        (&Method::GET, b"/api/v1/invitations/verify") => (Public, Identity),
        (&Method::POST, b"/api/v1/invitations/accept") => (Session, Identity),
        (&Method::GET | &Method::POST, b"/api/v1/invitations") => (Tenant, Identity),
        (&Method::DELETE, path)
            if path
                .strip_prefix(b"/api/v1/invitations/")
                .is_some_and(|id| {
                    !id.is_empty()
                        && !matches!(id, b"." | b"..")
                        && !id.iter().any(|b| matches!(b, b'/' | b'\\' | b'%' | 0))
                }) =>
        {
            (Tenant, Identity)
        }
        (&Method::GET, b"/api/v1/catalog/classes") => (Public, Academic),
        (&Method::GET, b"/api/v1/auth/memberships") => (Session, Identity),
        (&Method::GET, b"/api/v1/platform/me") => (Platform, Identity),
        (&Method::GET, b"/api/v1/members/me/membership") => (Tenant, Identity),
        (&Method::GET, b"/api/v1/enrollments") => (Tenant, Academic),
        (&Method::GET, b"/api/v1/billing/transactions/export") => (Tenant, Billing),
        (&Method::POST, b"/api/v1/billing/webhooks/duitku") => (Public, Billing),
        _ => return None,
    })
}

pub(super) async fn serve(
    state: &Arc<Gateway>,
    mut request: Request,
    guard: Guard,
    upstream: Upstream,
) -> Response {
    if guard != Guard::Public {
        let claims = match authenticate(state, request.headers()).await {
            Ok(claims) => claims,
            Err(response) => return response,
        };
        if guard == Guard::Platform && !claims.is_platform_admin {
            return envelope(StatusCode::FORBIDDEN, "Platform access required");
        }
        if guard == Guard::Tenant && absent_tenant(&claims.tenant_id) && !claims.is_parent {
            return envelope(StatusCode::FORBIDDEN, "Tenant access required");
        }
        // The tenant comes from the verified claim only; the front door has
        // already removed every caller-supplied copy.
        if !absent_tenant(&claims.tenant_id) {
            match HeaderValue::from_str(&claims.tenant_id) {
                Ok(value) => {
                    request.headers_mut().insert("x-tenant-id", value);
                }
                Err(_) => {
                    return envelope(StatusCode::BAD_GATEWAY, "Upstream service is unavailable");
                }
            }
        }
    }
    let (base, target) = match upstream {
        Upstream::Identity => (&state.cfg.peers[0], "identity-service"),
        Upstream::Academic => (&state.cfg.peers[1], "academic-service"),
        Upstream::Billing => (&state.cfg.peers[2], "billing-service"),
    };
    proxy::forward(state, request, base.url.as_ref(), target, None).await
}

fn absent_tenant(tenant: &str) -> bool {
    tenant.is_empty() || tenant == ZERO_TENANT
}

async fn authenticate(state: &Gateway, headers: &HeaderMap) -> Result<jwt::Claims, Response> {
    let unauthorized = |message: &str| Err(envelope(StatusCode::UNAUTHORIZED, message));
    let value = headers
        .get(header::AUTHORIZATION)
        .map_or(&[][..], HeaderValue::as_bytes);
    if value.is_empty() {
        return unauthorized("Unauthorized: Authorization header is required");
    }
    let Some(token) = value.strip_prefix(b"Bearer ") else {
        return unauthorized("Unauthorized: Authorization header format must be Bearer {token}");
    };
    let claims = match jwt::parse(token, state.cfg.jwt_secret.as_bytes(), SystemTime::now()) {
        Ok(claims) => claims,
        Err(jwt::Failure::Rejected(message)) => {
            return unauthorized(&format!("Unauthorized: {message}"));
        }
    };
    if claims.user_id.is_empty()
        || claims.platform_pending
        || (claims.is_platform_admin && claims.platform_factor_version <= 0)
        || (!claims.is_parent && !claims.is_platform_admin && absent_tenant(&claims.tenant_id))
    {
        return unauthorized("Unauthorized: Invalid token");
    }
    match check_session(state, token).await {
        Some(204) => Ok(claims),
        Some(status) if status < 500 => unauthorized("Unauthorized: Invalid session"),
        _ => Err(envelope(
            StatusCode::SERVICE_UNAVAILABLE,
            "Session validation unavailable",
        )),
    }
}

/// Identity's durable session boundary (Go `ProxyHandler.CheckSession`).
/// `None` is an outage; it is never cached.
async fn check_session(state: &Gateway, token: &[u8]) -> Option<u16> {
    // Go concatenates onto the configured base string, not a joined URL.
    let url = Url::parse(&format!(
        "{}{INTERNAL_SESSION_CHECK}",
        state.cfg.identity_base
    ))
    .ok()?;
    let mut authorization = b"Bearer ".to_vec();
    authorization.extend_from_slice(token);
    let authorization = HeaderValue::from_bytes(&authorization).ok()?;
    let response = state
        .session
        .get(url)
        .header(header::AUTHORIZATION, authorization)
        .send()
        .await
        .ok()?;
    Some(response.status().as_u16())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn route_guards_and_methods_are_explicit() {
        assert_eq!(
            route(&Method::GET, b"/api/v1/platform/me"),
            Some((Guard::Platform, Upstream::Identity))
        );
        assert_eq!(
            route(&Method::GET, b"/api/v1/enrollments"),
            Some((Guard::Tenant, Upstream::Academic))
        );
        assert_eq!(
            route(&Method::POST, b"/api/v1/invitations/accept"),
            Some((Guard::Session, Upstream::Identity))
        );
        assert_eq!(
            route(&Method::DELETE, b"/api/v1/invitations/123"),
            Some((Guard::Tenant, Upstream::Identity))
        );
        assert_eq!(
            route(&Method::GET, b"/api/v1/billing/transactions/export"),
            Some((Guard::Tenant, Upstream::Billing))
        );
        assert_eq!(
            route(&Method::POST, b"/api/v1/billing/webhooks/duitku"),
            Some((Guard::Public, Upstream::Billing))
        );
        assert_eq!(route(&Method::POST, b"/api/v1/invitations/verify"), None);
        assert_eq!(route(&Method::HEAD, b"/api/v1/catalog/classes"), None);
        assert_eq!(route(&Method::GET, INTERNAL_SESSION_CHECK.as_bytes()), None);
        assert_eq!(route(&Method::GET, b"/api/v1/enrollments/"), None);
        assert_eq!(route(&Method::DELETE, b"/api/v1/invitations/a/b"), None);
        assert_eq!(route(&Method::GET, b"/api/v1/chat/ws"), None);
    }

    #[test]
    fn tenant_absence_matches_go() {
        assert!(absent_tenant(""));
        assert!(absent_tenant(ZERO_TENANT));
        assert!(!absent_tenant("00000000-0000-4000-8000-000000000101"));
    }
}
