mod api;
mod assets;
mod jwt;
mod limit;
pub(crate) mod log;
mod proxy;

use std::{
    collections::BTreeMap,
    net::IpAddr,
    sync::Arc,
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};

use axum::{
    Router,
    body::Body,
    extract::{Request, State},
    http::{HeaderMap, HeaderValue, Method, StatusCode, header},
    middleware::{self, Next},
    response::Response,
    routing::MethodFilter,
    routing::on,
};
use percent_encoding::percent_decode_str;
use reqwest::{Client, Url, redirect::Policy};

use crate::gateway_config::Config;

const PROBE_TIMEOUT: Duration = Duration::from_secs(1);
/// Go `ProxyHandler.CheckSession` uses a 3 s client timeout.
const SESSION_TIMEOUT: Duration = Duration::from_secs(3);
const TOO_LARGE: &str = "Request body exceeds the configured limit";
const REQUEST_ID: &str = "x-request-id";
const HTML: &str = "text/html; charset=utf-8";
const JSON: &str = "application/json; charset=utf-8";

struct Gateway {
    cfg: Config,
    http: Client,
    proxy: proxy::Transport,
    /// Session checks follow redirects like Go's default `http.Client`.
    session: Client,
    limiter: limit::Limiter,
}

/// The upstream a proxied response came from, for the access log.
#[derive(Clone)]
struct Target(String);

pub(crate) async fn router(cfg: Config) -> Result<Router, Box<dyn std::error::Error>> {
    assets::initialize();
    if !tokio::time::timeout(PROBE_TIMEOUT, redis_ping(cfg.redis.as_ref()))
        .await
        .unwrap_or(false)
    {
        eprintln!("Redis is unavailable; readiness will report degradation");
    }
    let http = Client::builder()
        .redirect(Policy::none())
        .no_proxy()
        .build()?;
    let session = Client::builder()
        .timeout(SESSION_TIMEOUT)
        .no_proxy()
        .build()?;
    let limiter = limit::Limiter::new(cfg.redis.clone());
    let state = Arc::new(Gateway {
        cfg,
        http,
        proxy: proxy::Transport::new()?,
        session,
        limiter,
    });
    // Explicit GET instead of axum's get(): Gin does not auto-enable HEAD or
    // emit Allow/405. Business routes use the separate API dispatcher below.
    let routes = Router::new()
        .route("/health", on(MethodFilter::GET, health))
        .route("/ready", on(MethodFilter::GET, ready))
        .route(
            "/swagger",
            on(MethodFilter::GET, || async { moved("/swagger/index.html") }),
        )
        .route("/swagger/", on(MethodFilter::GET, assets::serve))
        .route("/swagger/{*asset}", on(MethodFilter::GET, assets::serve))
        .route("/identity/swagger/", on(MethodFilter::GET, proxy::serve))
        .route(
            "/identity/swagger/{*asset}",
            on(MethodFilter::GET, proxy::serve),
        )
        .route("/academic/swagger/", on(MethodFilter::GET, proxy::serve))
        .route(
            "/academic/swagger/{*asset}",
            on(MethodFilter::GET, proxy::serve),
        )
        .route("/billing/swagger/", on(MethodFilter::GET, proxy::serve))
        .route(
            "/billing/swagger/{*asset}",
            on(MethodFilter::GET, proxy::serve),
        )
        .fallback(not_found)
        .method_not_allowed_fallback(not_found)
        .with_state(state.clone());
    // Match trailing slash redirects before the middleware (Gin redirects
    // during route lookup). Ordinary OPTIONS and 404 do run middleware.
    Ok(Router::new()
        .fallback_service(routes)
        .layer(middleware::from_fn_with_state(state, front_door)))
}

async fn front_door(
    State(state): State<Arc<Gateway>>,
    mut request: Request,
    next: Next,
) -> Response {
    // gin redirects trailing slashes during route lookup, before any
    // middleware: no request ID, CORS, limiter or access log.
    let raw_path = request.uri().path();
    let redirect_to = match (request.method(), raw_path) {
        (&Method::GET, "/health/") => Some("/health"),
        (&Method::GET, "/ready/") => Some("/ready"),
        (&Method::GET, "/identity/swagger") => Some("/identity/swagger/"),
        (&Method::GET, "/academic/swagger") => Some("/academic/swagger/"),
        (&Method::GET, "/billing/swagger") => Some("/billing/swagger/"),
        (method, path) => path.strip_suffix('/').filter(|candidate| {
            let candidate = percent_decode_str(candidate).collect::<Vec<_>>();
            api::route(method, &candidate).is_some()
        }),
    };
    if let Some(path) = redirect_to {
        let mut location = path.to_owned();
        if let Some(query) = request.uri().query().filter(|q| !q.is_empty()) {
            location.push('?');
            location.push_str(query);
        }
        if request.method() == Method::GET {
            return moved(&location);
        }
        let mut response = redirect(&location, None, Body::empty());
        *response.status_mut() = StatusCode::TEMPORARY_REDIRECT;
        return response;
    }
    let started = Instant::now();
    // RequestIDMiddleware: caller value when valid, else a fresh one.
    let inbound_id = request
        .headers()
        .get(REQUEST_ID)
        .and_then(|id| id.to_str().ok())
        .map(str::trim)
        .filter(|id| {
            !id.is_empty()
                && id.len() <= 64
                && id
                    .bytes()
                    .all(|b| b.is_ascii_alphanumeric() || b"-_.".contains(&b))
        });
    let id = inbound_id.map(str::to_owned).unwrap_or_else(request_id);
    let id_value = HeaderValue::from_str(&id).expect("validated or generated request ID");
    let headers = request.headers_mut();
    headers.insert(REQUEST_ID, id_value.clone());
    // StripUntrustedContextHeaders.
    headers.remove("x-tenant-id");
    headers.remove("x-internal-service-credential");
    // Headers the Go middleware writes before the handler, in order. A
    // handler's own headers replace these; a relayed upstream adds to them.
    let mut early = HeaderMap::new();
    early.insert(REQUEST_ID, id_value);
    let method = request.method().clone();
    let raw_path = request.uri().path().to_owned();
    let path = percent_decode_str(&raw_path).collect::<Vec<u8>>();
    let peer = request.extensions().get::<SocketPeer>().map(|p| p.0);
    let client_ip = limit::client_ip(state.cfg.trust.as_ref(), peer, request.headers());
    let response = respond(
        &state, request, next, &method, &path, &client_ip, &mut early,
    )
    .await;
    let target = response.extensions().get::<Target>().cloned();
    let response = merge(early, response, target.is_some());
    // AccessLogMiddleware: request path without its query, never headers.
    let path_text = String::from_utf8_lossy(&path);
    let latency = i64::try_from(started.elapsed().as_millis()).unwrap_or(i64::MAX);
    let mut fields = vec![
        ("request_id", log::Field::Str(&id)),
        ("method", log::Field::Str(method.as_str())),
        ("path", log::Field::Str(&path_text)),
        (
            "status",
            log::Field::Int(i64::from(response.status().as_u16())),
        ),
        ("latency_ms", log::Field::Int(latency)),
        ("client_ip", log::Field::Str(&client_ip)),
    ];
    if let Some(Target(target)) = &target {
        fields.push(("target", log::Field::Str(target)));
    }
    log::info("gateway access", &fields);
    response
}

/// CORS, the limiter and routing: everything inside the access log.
async fn respond(
    state: &Arc<Gateway>,
    request: Request,
    next: Next,
    method: &Method,
    path: &[u8],
    client_ip: &str,
    early: &mut HeaderMap,
) -> Response {
    // CORSMiddleware.
    let origin = request
        .headers()
        .get(header::ORIGIN)
        .filter(|value| !value.is_empty())
        .cloned();
    if let Some(origin) = origin {
        let configured = state.cfg.origin.as_deref().unwrap_or_default();
        if configured.is_empty() || origin.as_bytes() != configured.as_bytes() {
            return body(StatusCode::FORBIDDEN, None, Body::empty());
        }
        early.insert(header::ACCESS_CONTROL_ALLOW_ORIGIN, origin);
        early.insert(
            header::ACCESS_CONTROL_ALLOW_METHODS,
            HeaderValue::from_static("GET, POST, PUT, PATCH, DELETE, OPTIONS"),
        );
        early.insert(
            header::ACCESS_CONTROL_ALLOW_HEADERS,
            HeaderValue::from_static("Origin, Content-Type, Accept, Authorization"),
        );
        early.insert(header::VARY, HeaderValue::from_static("Origin"));
    }
    if *method == Method::OPTIONS {
        return body(StatusCode::NO_CONTENT, None, Body::empty());
    }
    // RateLimitMiddleware: every /api/ request, matched route or not.
    let matched = api::route(method, path);
    if path.starts_with(b"/api/") {
        let (limit, window) = limit_for(&state.cfg.rate, path);
        let limit = i64::try_from(limit).unwrap_or(i64::MAX);
        set_rate_headers(early, limit, limit);
        let now = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap_or_default()
            .as_secs();
        let subject = rate_limit_subject(
            matched,
            request.headers(),
            state.cfg.jwt_secret.as_bytes(),
            state.cfg.jwt_secret_previous.as_deref().map(str::as_bytes),
            client_ip,
        );
        let key = limit::key(&subject, method.as_str(), path, window, now);
        if let limit::Verdict::Counted {
            remaining,
            retry_after,
        } = state.limiter.count(&key, limit, window).await
        {
            set_rate_headers(early, limit, remaining);
            if let Some(retry) = retry_after {
                early.insert(header::RETRY_AFTER, HeaderValue::from(retry));
                return json(
                    StatusCode::TOO_MANY_REQUESTS,
                    serde_json::json!({"status":"error", "message":"Rate limit exceeded", "data":null}),
                );
            }
        }
    }
    if let Some((guard, upstream)) = matched {
        return api::serve(state, request, guard, upstream).await;
    }
    if *method != Method::GET {
        // Axum derives HEAD and an Allow header from GET even with a
        // method fallback. Gin's GET-only routes treat both as not found.
        return not_found(request).await;
    }
    next.run(request).await
}

/// Derive the rate-limit bucket subject. Protected routes use `user:<user_id>`
/// only after the Bearer JWT signature and `exp`/`nbf` claims verify; public
/// routes, unmatched paths, and invalid/missing tokens stay scoped to client IP.
fn rate_limit_subject(
    matched: Option<(api::Guard, api::Upstream)>,
    headers: &HeaderMap,
    jwt_secret: &[u8],
    jwt_secret_previous: Option<&[u8]>,
    client_ip: &str,
) -> String {
    if let Some((api::Guard::Tenant | api::Guard::Session | api::Guard::Platform, _)) = matched
        && let Some(token) = headers
            .get(header::AUTHORIZATION)
            .and_then(|value| value.as_bytes().strip_prefix(b"Bearer "))
        && let Ok(claims) =
            jwt::parse_with_fallback(token, jwt_secret, jwt_secret_previous, SystemTime::now())
        && !claims.user_id.is_empty()
        && !claims.platform_pending
    {
        return format!("user:{}", claims.user_id);
    }
    client_ip.to_owned()
}

/// Go `RateLimitConfig.limitFor` on the decoded path.
fn limit_for(rate: &crate::gateway_config::RateLimits, path: &[u8]) -> (u64, u64) {
    match path {
        b"/api/v1/auth/login"
        | b"/api/v1/auth/password-reset/request"
        | b"/api/v1/auth/password-reset/confirm" => (rate.login, rate.window),
        b"/api/v1/auth/register" => (rate.register, rate.window),
        b"/api/v1/billing/webhooks/duitku" => (rate.webhook, rate.webhook_window),
        b"/api/v1/tenants/register"
        | b"/api/v1/auth/refresh"
        | b"/api/v1/invitations/verify"
        | b"/api/v1/invitations/register" => (rate.public, rate.window),
        _ => (rate.protected, rate.window),
    }
}

fn set_rate_headers(headers: &mut HeaderMap, limit: i64, remaining: i64) {
    headers.insert("x-ratelimit-limit", HeaderValue::from(limit));
    headers.insert("x-ratelimit-remaining", HeaderValue::from(remaining));
}

/// Combine the middleware headers with the handler's. Go handlers `Set`
/// their headers (replacing), while `ReverseProxy` `Add`s upstream headers
/// after the ones the middleware already wrote.
fn merge(early: HeaderMap, mut response: Response, relayed: bool) -> Response {
    let handler = std::mem::replace(response.headers_mut(), early);
    let headers = response.headers_mut();
    let mut last = None;
    for (name, value) in handler {
        let name = name
            .or(last.clone())
            .expect("first header entry has a name");
        if relayed || last.as_ref() == Some(&name) {
            headers.append(name.clone(), value);
        } else {
            headers.insert(name.clone(), value);
        }
        last = Some(name);
    }
    response
}

fn request_id() -> String {
    let mut buf = [0_u8; 16];
    if getrandom::fill(&mut buf).is_err() {
        let nanos = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap_or_default()
            .as_nanos();
        return format!("req-{nanos:x}");
    }
    format!("{:032x}", u128::from_be_bytes(buf))
}

async fn not_found(request: Request) -> Response {
    let message = "404 page not found";
    if request.method() == Method::HEAD {
        let mut response = body(StatusCode::NOT_FOUND, Some("text/plain"), Body::empty());
        response
            .headers_mut()
            .insert(header::CONTENT_LENGTH, HeaderValue::from_static("18"));
        response
    } else {
        body(StatusCode::NOT_FOUND, Some("text/plain"), message)
    }
}

fn body(status: StatusCode, content_type: Option<&'static str>, data: impl Into<Body>) -> Response {
    let mut response = Response::new(data.into());
    *response.status_mut() = status;
    if let Some(ct) = content_type {
        response
            .headers_mut()
            .insert(header::CONTENT_TYPE, HeaderValue::from_static(ct));
    }
    response
}

fn redirect(location: &str, content_type: Option<&'static str>, data: impl Into<Body>) -> Response {
    let mut response = body(StatusCode::MOVED_PERMANENTLY, content_type, data);
    if let Ok(value) = HeaderValue::from_str(location) {
        response.headers_mut().insert(header::LOCATION, value);
    }
    response
}

fn moved(location: &str) -> Response {
    let escape = location
        .replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
        .replace('"', "&#34;")
        .replace('\'', "&#39;");
    redirect(
        location,
        Some(HTML),
        format!("<a href=\"{escape}\">Moved Permanently</a>.\n\n"),
    )
}

fn json(status: StatusCode, value: serde_json::Value) -> Response {
    body(status, Some(JSON), value.to_string())
}

async fn health() -> Response {
    json(
        StatusCode::OK,
        serde_json::json!({"status":"healthy", "service":"api-gateway"}),
    )
}

async fn ready(State(state): State<Arc<Gateway>>) -> Response {
    let mut components = BTreeMap::new();
    let deadline = tokio::time::Instant::now() + PROBE_TIMEOUT;
    let mut unavailable = false;
    for (name, base, path) in state
        .cfg
        .peers
        .iter()
        .map(|p| (p.name, p.url.as_ref(), "/ready"))
        .chain(
            state
                .cfg
                .chat
                .iter()
                .map(|p| (p.name, p.url.as_ref(), "/health")),
        )
    {
        let ok = tokio::time::timeout_at(deadline, http_probe(&state.http, base, path))
            .await
            .unwrap_or(false);
        components.insert(
            name,
            if ok {
                "healthy"
            } else {
                unavailable = true;
                "unavailable"
            },
        );
    }
    let redis = tokio::time::timeout_at(deadline, redis_ping(state.cfg.redis.as_ref()))
        .await
        .unwrap_or(false);
    components.insert("redis", if redis { "healthy" } else { "degraded" });
    let (code, status) = if unavailable {
        (StatusCode::SERVICE_UNAVAILABLE, "unavailable")
    } else {
        (StatusCode::OK, if redis { "healthy" } else { "degraded" })
    };
    json(
        code,
        serde_json::json!({"status":status, "service":"api-gateway", "components":components}),
    )
}

async fn http_probe(client: &Client, base: Option<&Url>, path: &str) -> bool {
    let Some(mut url) = base.cloned() else {
        return false;
    };
    url.set_path(&format!("{}{path}", url.path().trim_end_matches('/')));
    url.set_query(None);
    let Ok(mut response) = client.get(url).send().await else {
        return false;
    };
    let ok = response.status() == StatusCode::OK;
    // Go drains up to 4 KiB before closing, still within the shared budget.
    let mut bytes = 0;
    while bytes < 4096 {
        match response.chunk().await {
            Ok(Some(chunk)) => bytes += chunk.len(),
            _ => break,
        }
    }
    ok
}

async fn redis_ping(client: Option<&redis::Client>) -> bool {
    let Some(client) = client else {
        return false;
    };
    let Ok(mut conn) = client.get_multiplexed_async_connection().await else {
        return false;
    };
    let reply = redis::cmd("PING").query_async::<String>(&mut conn).await;
    matches!(reply.as_deref(), Ok("PONG"))
}

/// The actual socket peer, never a user-supplied forwarding header.
#[derive(Clone, Copy)]
pub struct SocketPeer(pub IpAddr);

fn strip_hop_headers(headers: &mut HeaderMap) {
    let extra: Vec<_> = headers
        .get_all(header::CONNECTION)
        .iter()
        .filter_map(|h| h.to_str().ok())
        .flat_map(|h| h.split(','))
        .filter_map(|name| header::HeaderName::from_bytes(name.trim().as_bytes()).ok())
        .collect();
    for name in extra {
        headers.remove(name);
    }
    for name in [
        "connection",
        "proxy-connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
    ] {
        headers.remove(name);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn auth_refresh_uses_public_rate_limit_bucket() {
        let rate = crate::gateway_config::RateLimits {
            login: 5,
            register: 10,
            public: 60,
            protected: 120,
            window: 60,
            webhook: 60,
            webhook_window: 60,
        };
        assert_eq!(limit_for(&rate, b"/api/v1/auth/refresh"), (60, 60));
        assert_eq!(limit_for(&rate, b"/api/v1/auth/login"), (5, 60));
        assert_eq!(limit_for(&rate, b"/api/v1/auth/logout"), (120, 60));
        assert_eq!(limit_for(&rate, b"/api/v1/auth/me"), (120, 60));
    }

    fn sign_test_jwt(secret: &[u8], payload: &str) -> String {
        fn b64url(bytes: &[u8]) -> String {
            const TABLE: &[u8; 64] =
                b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";
            let mut out = String::with_capacity(bytes.len().div_ceil(3) * 4);
            for chunk in bytes.chunks(3) {
                let b0 = u32::from(chunk[0]);
                let b1 = u32::from(*chunk.get(1).unwrap_or(&0));
                let b2 = u32::from(*chunk.get(2).unwrap_or(&0));
                let bits = (b0 << 16) | (b1 << 8) | b2;
                out.push(TABLE[((bits >> 18) & 63) as usize] as char);
                out.push(TABLE[((bits >> 12) & 63) as usize] as char);
                if chunk.len() > 1 {
                    out.push(TABLE[((bits >> 6) & 63) as usize] as char);
                }
                if chunk.len() > 2 {
                    out.push(TABLE[(bits & 63) as usize] as char);
                }
            }
            out
        }
        let header = b64url(br#"{"alg":"HS256","typ":"JWT"}"#);
        let claims = b64url(payload.as_bytes());
        let signed = format!("{header}.{claims}");
        let tag = ring::hmac::sign(
            &ring::hmac::Key::new(ring::hmac::HMAC_SHA256, secret),
            signed.as_bytes(),
        );
        format!("{signed}.{}", b64url(tag.as_ref()))
    }

    fn bearer(token: &str) -> HeaderMap {
        let mut map = HeaderMap::new();
        map.insert(
            header::AUTHORIZATION,
            HeaderValue::from_str(&format!("Bearer {token}")).unwrap(),
        );
        map
    }

    #[test]
    fn rate_limit_subject_uses_verified_user_id_only_on_protected_routes() {
        let secret = b"unit-test-secret";
        let now = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_secs();
        let valid = sign_test_jwt(
            secret,
            &format!(r#"{{"user_id":"user-123","exp":{}}}"#, now + 300),
        );
        let expired = sign_test_jwt(
            secret,
            &format!(r#"{{"user_id":"user-123","exp":{}}}"#, now - 10),
        );
        let wrong_sig = sign_test_jwt(
            b"other-secret",
            &format!(r#"{{"user_id":"user-123","exp":{}}}"#, now + 300),
        );
        let pending = sign_test_jwt(
            secret,
            &format!(
                r#"{{"user_id":"user-123","platform_pending":true,"exp":{}}}"#,
                now + 300
            ),
        );

        let tenant_route = Some((api::Guard::Tenant, api::Upstream::Academic));
        let session_route = Some((api::Guard::Session, api::Upstream::Identity));
        let platform_route = Some((api::Guard::Platform, api::Upstream::Identity));
        let public_route = Some((api::Guard::Public, api::Upstream::Identity));

        assert_eq!(
            rate_limit_subject(tenant_route, &bearer(&valid), secret, None, "203.0.113.1"),
            "user:user-123"
        );
        assert_eq!(
            rate_limit_subject(session_route, &bearer(&valid), secret, None, "203.0.113.1"),
            "user:user-123"
        );
        assert_eq!(
            rate_limit_subject(platform_route, &bearer(&valid), secret, None, "203.0.113.1"),
            "user:user-123"
        );
        assert_eq!(
            rate_limit_subject(
                tenant_route,
                &bearer(&wrong_sig),
                secret,
                Some(b"other-secret"),
                "203.0.113.1"
            ),
            "user:user-123"
        );
        // Public routes, unmatched routes, and unverified/expired/pending tokens fall back to IP.
        assert_eq!(
            rate_limit_subject(public_route, &bearer(&valid), secret, None, "203.0.113.1"),
            "203.0.113.1"
        );
        assert_eq!(
            rate_limit_subject(None, &bearer(&valid), secret, None, "203.0.113.1"),
            "203.0.113.1"
        );
        assert_eq!(
            rate_limit_subject(tenant_route, &HeaderMap::new(), secret, None, "203.0.113.1"),
            "203.0.113.1"
        );
        assert_eq!(
            rate_limit_subject(tenant_route, &bearer(&expired), secret, None, "203.0.113.1"),
            "203.0.113.1"
        );
        assert_eq!(
            rate_limit_subject(
                tenant_route,
                &bearer(&wrong_sig),
                secret,
                None,
                "203.0.113.1"
            ),
            "203.0.113.1"
        );
        assert_eq!(
            rate_limit_subject(tenant_route, &bearer(&pending), secret, None, "203.0.113.1"),
            "203.0.113.1"
        );
    }
}
