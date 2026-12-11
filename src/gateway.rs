mod assets;
mod proxy;

use std::{collections::BTreeMap, net::IpAddr, sync::Arc, time::Duration};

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
use reqwest::{Client, Url, redirect::Policy};

use crate::gateway_config::Config;

const PROBE_TIMEOUT: Duration = Duration::from_secs(1);
const REQUEST_ID: &str = "x-request-id";
const HTML: &str = "text/html; charset=utf-8";
const JSON: &str = "application/json; charset=utf-8";

struct Gateway {
    cfg: Config,
    http: Client,
}

pub(crate) async fn router(cfg: Config) -> Result<Router, reqwest::Error> {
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
    let state = Arc::new(Gateway { cfg, http });
    // Explicit GET instead of axum's get(): Gin does not auto-enable HEAD or
    // emit Allow/405. All business and protected routes remain unmounted.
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
    if request.method() == Method::GET {
        let path = match request.uri().path() {
            "/health/" => Some("/health"),
            "/ready/" => Some("/ready"),
            "/identity/swagger" => Some("/identity/swagger/"),
            "/academic/swagger" => Some("/academic/swagger/"),
            "/billing/swagger" => Some("/billing/swagger/"),
            _ => None,
        };
        if let Some(path) = path {
            let mut location = path.to_owned();
            if let Some(query) = request.uri().query().filter(|q| !q.is_empty()) {
                location.push('?');
                location.push_str(query);
            }
            return moved(&location);
        }
    }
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
    let id = HeaderValue::from_str(&id).expect("validated or generated request ID");
    let headers = request.headers_mut();
    headers.insert(REQUEST_ID, id.clone());
    headers.remove("x-tenant-id");
    headers.remove("x-internal-service-credential");
    let origin = headers
        .get(header::ORIGIN)
        .filter(|value| !value.is_empty());
    let allowed = origin
        .filter(|v| {
            state
                .cfg
                .origin
                .as_deref()
                .is_some_and(|configured| v.as_bytes() == configured.as_bytes())
        })
        .cloned();
    let mut response = if origin.is_some() && allowed.is_none() {
        body(StatusCode::FORBIDDEN, None, Body::empty())
    } else if request.method() == Method::OPTIONS {
        body(StatusCode::NO_CONTENT, None, Body::empty())
    } else if request.method() != Method::GET {
        // Axum derives HEAD and an Allow header from GET even with a
        // method fallback. Gin's GET-only routes treat both as not found.
        not_found(request).await
    } else {
        next.run(request).await
    };
    if let Some(origin) = allowed {
        let h = response.headers_mut();
        h.insert(header::ACCESS_CONTROL_ALLOW_ORIGIN, origin);
        h.insert(
            header::ACCESS_CONTROL_ALLOW_METHODS,
            HeaderValue::from_static("GET, POST, PUT, PATCH, DELETE, OPTIONS"),
        );
        h.insert(
            header::ACCESS_CONTROL_ALLOW_HEADERS,
            HeaderValue::from_static("Origin, Content-Type, Accept, Authorization"),
        );
        h.append(header::VARY, HeaderValue::from_static("Origin"));
    }
    // ReverseProxy copies the downstream header as a second value when supplied.
    response.headers_mut().append(REQUEST_ID, id);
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
