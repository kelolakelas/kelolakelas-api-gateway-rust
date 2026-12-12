//! The `/api/v1` routes the auth leaf mounts: Go's protected-group guards
//! (`AuthMiddlewareWithSessionCheck`, `RequirePlatform`, `RequireTenant`)
//! in front of minimal single-host forwarding.
//!
//! Only the representative routes are mounted. The complete per-route
//! upstream table, streaming and callbacks belong to a later leaf, so every
//! other `/api` path still answers the router's 404 after the limiter.

use std::{sync::Arc, time::SystemTime};

use axum::{
    body::{Body, to_bytes},
    extract::Request,
    http::{HeaderMap, HeaderValue, Method, StatusCode, header},
    response::Response,
};
use reqwest::Url;

use super::{
    Gateway, SocketPeer, Target, body, json, jwt, log, proxy::merge_query, strip_hop_headers,
};

const INTERNAL_SESSION_CHECK: &str = "/api/v1/internal/session/check";
const ZERO_TENANT: &str = "00000000-0000-0000-0000-000000000000";
const MAX_RESPONSE: usize = 16 * 1024 * 1024;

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
}

/// Route lookup on the decoded path, as gin matches `URL.Path`.
pub(super) fn route(method: &Method, path: &[u8]) -> Option<(Guard, Upstream)> {
    if method != Method::GET {
        return None;
    }
    Some(match path {
        b"/api/v1/invitations/verify" => (Guard::Public, Upstream::Identity),
        b"/api/v1/catalog/classes" => (Guard::Public, Upstream::Academic),
        b"/api/v1/auth/memberships" => (Guard::Session, Upstream::Identity),
        b"/api/v1/platform/me" => (Guard::Platform, Upstream::Identity),
        b"/api/v1/members/me/membership" => (Guard::Tenant, Upstream::Identity),
        b"/api/v1/enrollments" => (Guard::Tenant, Upstream::Academic),
        _ => return None,
    })
}

/// Paths whose trailing-slash form gin redirects for GET before middleware.
pub(super) const REDIRECTS: [(&str, &str); 6] = [
    ("/api/v1/invitations/verify/", "/api/v1/invitations/verify"),
    ("/api/v1/catalog/classes/", "/api/v1/catalog/classes"),
    ("/api/v1/auth/memberships/", "/api/v1/auth/memberships"),
    ("/api/v1/platform/me/", "/api/v1/platform/me"),
    (
        "/api/v1/members/me/membership/",
        "/api/v1/members/me/membership",
    ),
    ("/api/v1/enrollments/", "/api/v1/enrollments"),
];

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
                // Go's transport refuses such a header: a proxy failure.
                Err(_) => {
                    return envelope(StatusCode::BAD_GATEWAY, "Upstream service is unavailable");
                }
            }
        }
    }
    let (base, target) = match upstream {
        Upstream::Identity => (&state.cfg.peers[0], "identity-service"),
        Upstream::Academic => (&state.cfg.peers[1], "academic-service"),
    };
    forward(state, request, base.url.as_ref(), target).await
}

fn absent_tenant(tenant: &str) -> bool {
    tenant.is_empty() || tenant == ZERO_TENANT
}

fn envelope(status: StatusCode, message: &str) -> Response {
    json(
        status,
        serde_json::json!({"status":"error", "message":message, "data":null}),
    )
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

/// Single-host forwarding with Go `httputil.ReverseProxy` header semantics.
async fn forward(state: &Gateway, request: Request, base: Option<&Url>, target: &str) -> Response {
    let limit = state.cfg.max_body_bytes;
    let declared = request
        .headers()
        .get(header::CONTENT_LENGTH)
        .and_then(|v| v.to_str().ok())
        .and_then(|v| v.parse::<u64>().ok());
    if declared.is_some_and(|n| n > limit as u64) {
        return envelope(StatusCode::PAYLOAD_TOO_LARGE, super::TOO_LARGE);
    }
    let mut response = relay(state, request, base).await;
    response.extensions_mut().insert(Target(target.to_owned()));
    response
}

async fn relay(state: &Gateway, request: Request, base: Option<&Url>) -> Response {
    let request_id = request
        .headers()
        .get(super::REQUEST_ID)
        .and_then(|v| v.to_str().ok())
        .unwrap_or_default()
        .to_owned();
    let path = request.uri().path().to_owned();
    let method = request.method().as_str().to_owned();
    // Transport errors can include the full upstream URL (and its query).
    // Log fixed classifications, never dependency error text.
    let failure = |status: StatusCode, message: &str, error: &'static str| {
        log::error(
            "gateway proxy request failed",
            &[
                ("request_id", log::Field::Str(&request_id)),
                ("method", log::Field::Str(&method)),
                ("path", log::Field::Str(&decoded(&path))),
                ("status", log::Field::Int(i64::from(status.as_u16()))),
                ("error", log::Field::Str(error)),
            ],
        );
        envelope(status, message)
    };
    let Some(base) = base else {
        return failure(
            StatusCode::BAD_GATEWAY,
            "Upstream service is unavailable",
            "upstream URL is not configured",
        );
    };
    let mut url = base.clone();
    url.set_path(&format!("{}{path}", base.path().trim_end_matches('/')));
    url.set_query(merge_query(base, request.uri().query()).as_deref());
    let (parts, request_body) = request.into_parts();
    let mut headers = parts.headers;
    strip_hop_headers(&mut headers);
    headers.remove(header::HOST);
    if let Some(peer) = parts.extensions.get::<SocketPeer>() {
        let prior: Vec<_> = headers
            .get_all("x-forwarded-for")
            .iter()
            .map(|v| String::from_utf8_lossy(v.as_bytes()).into_owned())
            .collect();
        let mut chain = prior.join(", ");
        if !chain.is_empty() {
            chain.push_str(", ");
        }
        chain.push_str(&peer.0.to_canonical().to_string());
        if let Ok(value) = HeaderValue::from_str(&chain) {
            headers.insert("x-forwarded-for", value);
        }
    }
    if !headers.contains_key(header::USER_AGENT) {
        headers.insert(header::USER_AGENT, HeaderValue::from_static(""));
    }
    let deadline = tokio::time::Instant::now() + state.cfg.upstream_timeout;
    let data =
        match tokio::time::timeout_at(deadline, to_bytes(request_body, state.cfg.max_body_bytes))
            .await
        {
            Ok(Ok(data)) => data,
            Ok(Err(_)) => return envelope(StatusCode::PAYLOAD_TOO_LARGE, super::TOO_LARGE),
            Err(_) => {
                return failure(
                    StatusCode::GATEWAY_TIMEOUT,
                    "Upstream service timed out",
                    "request body deadline",
                );
            }
        };
    let mut upstream = state
        .http
        .request(parts.method, url)
        .headers(headers)
        .timeout(deadline.saturating_duration_since(tokio::time::Instant::now()));
    if !data.is_empty() {
        upstream = upstream.body(data);
    }
    let mut reply = match upstream.send().await {
        Ok(reply) => reply,
        Err(error) if error.is_timeout() => {
            return failure(
                StatusCode::GATEWAY_TIMEOUT,
                "Upstream service timed out",
                "upstream request timed out",
            );
        }
        Err(_) => {
            return failure(
                StatusCode::BAD_GATEWAY,
                "Upstream service is unavailable",
                "upstream request failed",
            );
        }
    };
    let status = reply.status();
    let mut headers = reply.headers().clone();
    strip_hop_headers(&mut headers);
    let mut bytes = Vec::new();
    loop {
        match reply.chunk().await {
            Ok(Some(chunk)) if bytes.len() + chunk.len() <= MAX_RESPONSE => {
                bytes.extend_from_slice(&chunk)
            }
            Ok(None) => break,
            Err(error) if error.is_timeout() => {
                return failure(
                    StatusCode::GATEWAY_TIMEOUT,
                    "Upstream service timed out",
                    "upstream response read timed out",
                );
            }
            Ok(Some(_)) => {
                return failure(
                    StatusCode::BAD_GATEWAY,
                    "Upstream service is unavailable",
                    "upstream response exceeds the relay bound",
                );
            }
            Err(_) => {
                return failure(
                    StatusCode::BAD_GATEWAY,
                    "Upstream service is unavailable",
                    "upstream response read failed",
                );
            }
        }
    }
    // net/http drops framing headers on statuses that carry no body.
    if status == StatusCode::NOT_MODIFIED {
        headers.remove(header::CONTENT_TYPE);
    }
    if status.is_informational()
        || status == StatusCode::NO_CONTENT
        || status == StatusCode::NOT_MODIFIED
    {
        headers.remove(header::CONTENT_LENGTH);
        headers.remove(header::TRANSFER_ENCODING);
    }
    let mut response = body(status, None, Body::from(bytes));
    *response.headers_mut() = headers;
    response
}

fn decoded(path: &str) -> String {
    percent_encoding::percent_decode_str(path)
        .decode_utf8_lossy()
        .into_owned()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn routes_match_decoded_get_paths_only() {
        assert_eq!(
            route(&Method::GET, b"/api/v1/platform/me"),
            Some((Guard::Platform, Upstream::Identity))
        );
        assert_eq!(
            route(&Method::GET, b"/api/v1/enrollments"),
            Some((Guard::Tenant, Upstream::Academic))
        );
        assert_eq!(route(&Method::POST, b"/api/v1/invitations/verify"), None);
        assert_eq!(route(&Method::HEAD, b"/api/v1/catalog/classes"), None);
        assert_eq!(route(&Method::GET, INTERNAL_SESSION_CHECK.as_bytes()), None);
        assert_eq!(route(&Method::GET, b"/api/v1/enrollments/"), None);
    }

    #[test]
    fn tenant_absence_matches_go() {
        assert!(absent_tenant(""));
        assert!(absent_tenant(ZERO_TENANT));
        assert!(!absent_tenant("00000000-0000-4000-8000-000000000101"));
    }
}
