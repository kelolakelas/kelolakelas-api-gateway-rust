use std::sync::Arc;

use axum::{
    body::to_bytes,
    extract::{Request, State},
    http::{HeaderValue, StatusCode, header},
    response::Response,
};
use percent_encoding::percent_decode_str;
use reqwest::Url;

use super::{Gateway, SocketPeer, Target, body, not_found, strip_hop_headers};

const TOO_LARGE: &str = "Request body exceeds the configured limit";

pub(super) async fn serve(State(state): State<Arc<Gateway>>, request: Request) -> Response {
    let mut target = None;
    let mut response = relay(&state, request, &mut target).await;
    // Go records the target (the upstream host) once the body limit passed;
    // the access log and the header merge both depend on it.
    if let Some(target) = target {
        response.extensions_mut().insert(Target(target));
    }
    response
}

async fn relay(state: &Gateway, request: Request, mark: &mut Option<String>) -> Response {
    let path = request.uri().path();
    let Some((index, suffix)) = [("/identity", 0), ("/academic", 1), ("/billing", 2)]
        .into_iter()
        .find_map(|(prefix, i)| path.strip_prefix(prefix).map(|s| (i, s)))
    else {
        return not_found(request).await;
    };
    if !safe_swagger_path(suffix) {
        return not_found(request).await;
    }
    let Some(target) = &state.cfg.peers[index].url else {
        return envelope(StatusCode::BAD_GATEWAY, "Upstream service is unavailable");
    };
    let mut url = target.clone();
    // Keep the configured authority and base path. An absolute URL, dot
    // segment or encoded path separator from a caller cannot reach another
    // upstream route. Redirects are returned to the client, never followed.
    url.set_path(&format!("{}{suffix}", target.path().trim_end_matches('/')));
    url.set_query(merge_query(target, request.uri().query()).as_deref());
    let (parts, request_body) = request.into_parts();
    let mut headers = parts.headers;
    strip_hop_headers(&mut headers);
    for name in [
        "host",
        "forwarded",
        "x-forwarded-for",
        "x-forwarded-host",
        "x-forwarded-proto",
        "x-forwarded-prefix",
        "authorization",
        "cookie",
    ] {
        headers.remove(name);
    }
    if let Some(peer) = parts.extensions.get::<SocketPeer>() {
        headers.insert(
            "x-forwarded-for",
            HeaderValue::from_str(&peer.0.to_string()).expect("socket IP"),
        );
    }
    if !headers.contains_key(header::USER_AGENT) {
        headers.insert(header::USER_AGENT, HeaderValue::from_static(""));
    }
    let limit = state.cfg.max_body_bytes;
    let has_body = headers
        .get(header::CONTENT_LENGTH)
        .and_then(|v| v.to_str().ok())
        .and_then(|s| s.parse::<usize>().ok())
        .unwrap_or_default();
    if has_body > limit {
        return envelope(StatusCode::PAYLOAD_TOO_LARGE, TOO_LARGE);
    }
    *mark = Some(target.host_str().unwrap_or_default().to_owned());
    let start = tokio::time::Instant::now();
    let deadline = start + state.cfg.upstream_timeout;
    let read_deadline = parts
        .extensions
        .get::<crate::gateway_server::ReadTimeout>()
        .map_or(deadline, |timeout| deadline.min(start + timeout.0));
    let data = match tokio::time::timeout_at(read_deadline, to_bytes(request_body, limit)).await {
        Ok(Ok(data)) => data,
        Ok(Err(_)) => return envelope(StatusCode::PAYLOAD_TOO_LARGE, TOO_LARGE),
        Err(_) => return envelope(StatusCode::GATEWAY_TIMEOUT, "Upstream service timed out"),
    };
    let mut upstream = state
        .http
        .get(url)
        .headers(headers)
        .timeout(deadline.saturating_duration_since(tokio::time::Instant::now()));
    if !data.is_empty() {
        upstream = upstream.body(data);
    }
    let reply = match upstream.send().await {
        Ok(reply) => reply,
        Err(err) if err.is_timeout() => {
            return envelope(StatusCode::GATEWAY_TIMEOUT, "Upstream service timed out");
        }
        Err(_) => return envelope(StatusCode::BAD_GATEWAY, "Upstream service is unavailable"),
    };
    let status = reply.status();
    let mut hdrs = reply.headers().clone();
    strip_hop_headers(&mut hdrs);
    // Swagger is bounded, read-only documentation. Streaming for arbitrary
    // gateway routes is owned by a later leaf.
    let mut reply = reply;
    let mut bytes = Vec::new();
    const MAX_RESPONSE: usize = 16 * 1024 * 1024;
    loop {
        match reply.chunk().await {
            Ok(Some(chunk)) if bytes.len() + chunk.len() <= MAX_RESPONSE => {
                bytes.extend_from_slice(&chunk)
            }
            Ok(None) => break,
            Err(err) if err.is_timeout() => {
                return envelope(StatusCode::GATEWAY_TIMEOUT, "Upstream service timed out");
            }
            _ => return envelope(StatusCode::BAD_GATEWAY, "Upstream service is unavailable"),
        }
    }
    // An unsized body keeps the upstream framing: Go's ReverseProxy relays a
    // chunked reply chunked and copies an upstream Content-Length verbatim.
    let unsized_body = axum::body::Body::from_stream(futures_util::stream::iter([Ok::<
        _,
        std::convert::Infallible,
    >(
        bytes::Bytes::from(bytes),
    )]));
    let mut response = body(status, None, unsized_body);
    *response.headers_mut() = hdrs;
    response
}

fn safe_swagger_path(path: &str) -> bool {
    path.strip_prefix("/swagger/").is_some_and(|suffix| {
        suffix.split('/').all(|part| {
            let decoded = percent_decode_str(part).decode_utf8_lossy();
            !matches!(decoded.as_ref(), "." | "..") && !decoded.contains(['/', '\\', '%', '\0'])
        })
    })
}

pub(super) fn merge_query(target: &Url, query: Option<&str>) -> Option<String> {
    match (target.query(), query) {
        (Some(a), Some(b)) if !a.is_empty() && !b.is_empty() => Some(format!("{a}&{b}")),
        (a, b) => b.filter(|v| !v.is_empty()).or(a).map(str::to_owned),
    }
}

fn envelope(status: StatusCode, message: &str) -> Response {
    super::json(
        status,
        serde_json::json!({"status":"error", "message":message, "data":null}),
    )
}
