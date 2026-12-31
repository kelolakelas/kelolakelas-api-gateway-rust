use std::{
    future::Future,
    io::{self, Write},
    pin::Pin,
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
    },
    task::{Context, Poll},
    time::Duration,
};

use axum::{
    body::Body,
    extract::{Request, State},
    http::{HeaderMap, HeaderValue, Method, StatusCode, Uri, Version, header},
    response::Response,
};
use bytes::Bytes;
use flate2::write::MultiGzDecoder;
use futures_util::stream;
use http_body_util::{BodyExt, LengthLimitError, Limited};
use hyper::{
    body::{Body as HttpBody, Frame, Incoming, SizeHint},
    upgrade::{self, OnUpgrade},
};
use hyper_rustls::{HttpsConnector, HttpsConnectorBuilder};
use hyper_util::{
    client::legacy::{Client, connect::HttpConnector},
    rt::{TokioExecutor, TokioIo, TokioTimer},
};
use percent_encoding::percent_decode_str;
use tokio::time::{Instant, timeout_at};
use url::{Position, Url};

use super::{Gateway, SocketPeer, TOO_LARGE, Target, body, log, not_found, strip_hop_headers};

type Pool = Client<HttpsConnector<HttpConnector>, Body>;

pub(super) struct Transport {
    http: Pool,
    websocket: Pool,
}

impl Transport {
    pub(super) fn new() -> io::Result<Self> {
        let mut http_connector = HttpConnector::new();
        http_connector.set_nodelay(true);
        http_connector.enforce_http(false);
        let http = HttpsConnectorBuilder::new()
            .with_native_roots()?
            .https_or_http()
            .enable_http1()
            .enable_http2()
            .wrap_connector(http_connector);
        // An HTTP/1.1 Upgrade must not negotiate h2 via TLS ALPN.
        let mut ws_connector = HttpConnector::new();
        ws_connector.set_nodelay(true);
        ws_connector.enforce_http(false);
        let websocket = HttpsConnectorBuilder::new()
            .with_native_roots()?
            .https_or_http()
            .enable_http1()
            .wrap_connector(ws_connector);
        Ok(Self {
            http: pool(http),
            websocket: pool(websocket),
        })
    }
}

fn pool(connector: HttpsConnector<HttpConnector>) -> Pool {
    Client::builder(TokioExecutor::new())
        .pool_timer(TokioTimer::new())
        .pool_idle_timeout(Duration::from_secs(90))
        .retry_canceled_requests(false)
        .build(connector)
}

#[derive(Clone, Copy)]
pub(super) enum Route<'a> {
    Rest,
    Swagger(&'a str),
    ChatWebSocket,
}

pub(super) async fn serve(State(state): State<Arc<Gateway>>, request: Request) -> Response {
    let Some((index, suffix)) = [("/identity", 0), ("/academic", 1), ("/billing", 2)]
        .into_iter()
        .find_map(|(prefix, i)| request.uri().path().strip_prefix(prefix).map(|s| (i, s)))
    else {
        return not_found(request).await;
    };
    if !safe_swagger_path(suffix) {
        return not_found(request).await;
    }
    if state.cfg.local_service_docs {
        return super::assets::service_docs(&request, state.cfg.peers[index].name, suffix);
    }
    let base = state.cfg.peers[index].url.as_ref();
    let target = base.map_or("", |url| &url[Position::BeforeHost..Position::AfterPort]);
    let path = suffix.to_owned();
    forward(&state, request, base, target, Route::Swagger(&path)).await
}

pub(super) async fn forward(
    state: &Gateway,
    request: Request,
    base: Option<&Url>,
    target: &str,
    route: Route<'_>,
) -> Response {
    let limit = state.cfg.max_body_bytes;
    if request
        .headers()
        .get(header::CONTENT_LENGTH)
        .and_then(|v| v.to_str().ok())
        .and_then(|v| v.parse::<u64>().ok())
        .is_some_and(|n| n > limit as u64)
    {
        return envelope(StatusCode::PAYLOAD_TOO_LARGE, TOO_LARGE);
    }
    let target = Target(target.to_owned());
    let mut response = exchange(state, request, base, route).await;
    response.extensions_mut().insert(target);
    response
}

async fn exchange(
    state: &Gateway,
    mut request: Request,
    base: Option<&Url>,
    route: Route<'_>,
) -> Response {
    let swagger_path = match route {
        Route::Swagger(path) => Some(path),
        _ => None,
    };
    let chat = matches!(route, Route::ChatWebSocket);
    let start = Instant::now();
    // Go exempts the Chat WebSocket route from the REST exchange deadline,
    // including the handshake, not just the upgraded socket.
    let deadline = (!chat).then(|| start + state.cfg.upstream_timeout);
    let caller = if chat && request.version() == Version::HTTP_11 && websocket(request.headers()) {
        request.extensions_mut().remove::<OnUpgrade>()
    } else {
        None
    };
    let request_id = request
        .headers()
        .get(super::REQUEST_ID)
        .and_then(|v| v.to_str().ok())
        .unwrap_or_default()
        .to_owned();
    let method = request.method().clone();
    let path = request.uri().path();
    let log_path = percent_decode_str(path).decode_utf8_lossy().into_owned();
    let failure = |status: StatusCode, message: &str, reason: &'static str| {
        log::error(
            "gateway proxy request failed",
            &[
                ("request_id", log::Field::Str(&request_id)),
                ("method", log::Field::Str(method.as_str())),
                ("path", log::Field::Str(&log_path)),
                ("status", log::Field::Int(i64::from(status.as_u16()))),
                ("error", log::Field::Str(reason)),
            ],
        );
        envelope(status, message)
    };
    let unavailable = |reason| {
        failure(
            StatusCode::BAD_GATEWAY,
            "Upstream service is unavailable",
            reason,
        )
    };
    let timed_out = || {
        failure(
            StatusCode::GATEWAY_TIMEOUT,
            "Upstream service timed out",
            "upstream request timed out",
        )
    };
    let Some(uri) = base
        .and_then(|base| upstream_uri(base, swagger_path.unwrap_or(path), request.uri().query()))
    else {
        return unavailable("upstream URL is not configured or invalid");
    };
    let (parts, request_body) = request.into_parts();
    let mut headers = parts.headers;
    strip_hop_headers(&mut headers);
    headers.remove(header::HOST);
    if caller.is_some() {
        set_websocket_headers(&mut headers);
    }
    if swagger_path.is_some() {
        for name in [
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
    }
    if let Some(peer) = parts.extensions.get::<SocketPeer>() {
        let mut chain = headers
            .get_all("x-forwarded-for")
            .iter()
            .map(|v| String::from_utf8_lossy(v.as_bytes()))
            .collect::<Vec<_>>()
            .join(", ");
        if !chain.is_empty() {
            chain.push_str(", ");
        }
        chain.push_str(&peer.0.to_canonical().to_string());
        if let Ok(value) = HeaderValue::from_str(&chain) {
            headers.insert("x-forwarded-for", value);
        }
    }
    // Go asks for gzip only when the caller did not choose an encoding and
    // this is not a range or HEAD request. Only that implicit gzip is decoded.
    let implicit_gzip = headers
        .get(header::ACCEPT_ENCODING)
        .is_none_or(HeaderValue::is_empty)
        && headers.get(header::RANGE).is_none_or(HeaderValue::is_empty)
        && method != Method::HEAD;
    if implicit_gzip {
        headers.insert(header::ACCEPT_ENCODING, HeaderValue::from_static("gzip"));
    }

    let exceeded = Arc::new(AtomicBool::new(false));
    let server_read_deadline = parts
        .extensions
        .get::<crate::gateway_server::ReadTimeout>()
        .map(|timeout| start + timeout.0);
    // Go's server read deadline fails the body read and cancels the request
    // context (context.Canceled), which classifyProxyError maps to 502. Only
    // the exchange deadline (context.DeadlineExceeded) is a 504.
    let caller_stall =
        server_read_deadline.is_some_and(|read| deadline.is_none_or(|at| read <= at));
    let read_deadline = server_read_deadline.into_iter().chain(deadline).min();
    let read_timeout = Arc::new(AtomicBool::new(false));
    let upload = Upload {
        body: Limited::new(request_body, state.cfg.max_body_bytes),
        deadline: read_deadline.map(|at| Box::pin(tokio::time::sleep_until(at))),
        timed_out: Arc::clone(&read_timeout),
        exceeded: Arc::clone(&exceeded),
    };
    let mut upstream = Request::new(Body::new(upload));
    *upstream.method_mut() = parts.method;
    *upstream.uri_mut() = uri;
    *upstream.headers_mut() = headers;
    let transport = if chat {
        &state.proxy.websocket
    } else {
        &state.proxy.http
    };
    let reply = within_deadline(deadline, transport.request(upstream)).await;
    // Hyper can observe an upstream close near the same time as the body
    // error. Classify an observed breach before any pre-commit response.
    if exceeded.load(Ordering::Acquire) {
        let mut response = failure(
            StatusCode::PAYLOAD_TOO_LARGE,
            TOO_LARGE,
            "request body limit",
        );
        response
            .headers_mut()
            .insert(header::CONNECTION, HeaderValue::from_static("close"));
        return response;
    }
    if read_timeout.load(Ordering::Acquire) {
        if !caller_stall {
            return timed_out();
        }
        // The partial request body leaves the connection unusable.
        let mut response = unavailable("request body read timed out");
        response
            .headers_mut()
            .insert(header::CONNECTION, HeaderValue::from_static("close"));
        return response;
    }
    let mut reply = match reply {
        Ok(Ok(reply)) => reply,
        Ok(Err(_)) => return unavailable("upstream request failed"),
        Err(_) => return timed_out(),
    };
    if reply.status() == StatusCode::SWITCHING_PROTOCOLS {
        let Some(caller) = caller.filter(|_| websocket(reply.headers())) else {
            return unavailable("unsupported upstream upgrade");
        };
        let Ok(peer) = upgrade::on(&mut reply).await else {
            return unavailable("upstream upgrade failed");
        };
        // Hyper hands over both sockets with any bytes read ahead of the
        // handshake. Copy opaque bytes with bounded buffers and half-close;
        // on failure both streams drop together, with no producer left behind.
        tokio::spawn(async move {
            if let Ok(caller) = caller.await {
                let _ = tokio::io::copy_bidirectional(
                    &mut TokioIo::new(caller),
                    &mut TokioIo::new(peer),
                )
                .await;
            }
        });
        let mut response = body(StatusCode::SWITCHING_PROTOCOLS, None, Body::empty());
        let headers = response.headers_mut();
        *headers = reply.into_parts().0.headers;
        strip_hop_headers(headers);
        headers.remove(header::CONTENT_LENGTH);
        set_websocket_headers(headers);
        return response;
    }
    let (parts, incoming) = reply.into_parts();
    let mut headers = parts.headers;
    strip_hop_headers(&mut headers);
    let status = parts.status;
    if status == StatusCode::NOT_MODIFIED {
        headers.remove(header::CONTENT_TYPE);
    }
    let response_body = if status == StatusCode::NO_CONTENT || status == StatusCode::NOT_MODIFIED {
        headers.remove(header::CONTENT_LENGTH);
        Body::empty()
    } else {
        let decode = implicit_gzip
            && headers
                .get(header::CONTENT_ENCODING)
                .is_some_and(|v| v.as_bytes().eq_ignore_ascii_case(b"gzip"));
        if decode {
            headers.remove(header::CONTENT_ENCODING);
            headers.remove(header::CONTENT_LENGTH);
        }
        stream_response(
            incoming,
            deadline,
            decode,
            headers.contains_key(header::CONTENT_LENGTH),
        )
    };
    let mut response = body(status, None, response_body);
    *response.headers_mut() = headers;
    response
}

fn websocket(headers: &HeaderMap) -> bool {
    let mut protocols = headers.get_all(header::UPGRADE).iter();
    protocols
        .next()
        .is_some_and(|v| v.as_bytes().eq_ignore_ascii_case(b"websocket"))
        && protocols.next().is_none()
        && headers
            .get_all(header::CONNECTION)
            .iter()
            .filter_map(|value| value.to_str().ok())
            .flat_map(|value| value.split(','))
            .any(|token| token.trim().eq_ignore_ascii_case("upgrade"))
}

fn set_websocket_headers(headers: &mut HeaderMap) {
    headers.insert(header::CONNECTION, HeaderValue::from_static("Upgrade"));
    headers.insert(header::UPGRADE, HeaderValue::from_static("websocket"));
}

async fn within_deadline<F: Future>(
    deadline: Option<Instant>,
    future: F,
) -> Result<F::Output, tokio::time::error::Elapsed> {
    match deadline {
        Some(at) => timeout_at(at, future).await,
        None => Ok(future.await),
    }
}

struct Upload {
    body: Limited<Body>,
    deadline: Option<Pin<Box<tokio::time::Sleep>>>,
    timed_out: Arc<AtomicBool>,
    exceeded: Arc<AtomicBool>,
}

impl HttpBody for Upload {
    type Data = Bytes;
    type Error = axum::BoxError;

    fn poll_frame(
        self: Pin<&mut Self>,
        cx: &mut Context<'_>,
    ) -> Poll<Option<Result<Frame<Bytes>, Self::Error>>> {
        let this = self.get_mut();
        if this
            .deadline
            .as_mut()
            .is_some_and(|timer| timer.as_mut().poll(cx).is_ready())
        {
            this.timed_out.store(true, Ordering::Release);
            return Poll::Ready(Some(Err(io::Error::from(io::ErrorKind::TimedOut).into())));
        }
        loop {
            match std::task::ready!(Pin::new(&mut this.body).poll_frame(cx)) {
                Some(Ok(frame)) if frame.is_trailers() => continue,
                Some(Err(error)) => {
                    if error.is::<LengthLimitError>() {
                        this.exceeded.store(true, Ordering::Release);
                    }
                    return Poll::Ready(Some(Err(error)));
                }
                frame => return Poll::Ready(frame),
            }
        }
    }

    fn is_end_stream(&self) -> bool {
        self.body.is_end_stream()
    }

    fn size_hint(&self) -> SizeHint {
        self.body.size_hint()
    }
}

/// Own the upstream body in the downstream body: a caller disconnect drops it
/// immediately. No detached producer, unbounded queue or complete CSV buffer.
fn stream_response(
    incoming: Incoming,
    deadline: Option<Instant>,
    decode: bool,
    fixed_length: bool,
) -> Body {
    use hyper::body::Body as _;
    if incoming.is_end_stream() {
        return Body::empty();
    }
    let decoder = decode.then(|| MultiGzDecoder::new(Vec::new()));
    Body::from_stream(stream::try_unfold(
        (incoming, decoder, Bytes::new()),
        move |(mut incoming, mut decoder, mut pending)| async move {
            loop {
                // Keep expansion bounded independently of hyper's input frame size.
                if let Some(gzip) = decoder.as_mut()
                    && !pending.is_empty()
                {
                    let piece = pending.split_to(pending.len().min(1024));
                    gzip.write_all(&piece)?;
                    let output = std::mem::take(gzip.get_mut());
                    if !output.is_empty() {
                        return Ok(Some((Bytes::from(output), (incoming, decoder, pending))));
                    }
                    continue;
                }
                match within_deadline(deadline, incoming.frame()).await {
                    Ok(Some(Ok(frame))) => {
                        if let Ok(data) = frame.into_data() {
                            if decoder.is_some() {
                                pending = data;
                            } else {
                                return Ok(Some((data, (incoming, decoder, pending))));
                            }
                        }
                    }
                    Ok(None) => {
                        if let Some(decoder) = decoder {
                            decoder.finish()?;
                        }
                        return Ok(None);
                    }
                    // Gin's recovery ends a committed chunked response without
                    // changing its status. A fixed-length prefix stays incomplete.
                    Ok(Some(Err(_))) | Err(_) if !fixed_length => return Ok(None),
                    Ok(Some(Err(_))) | Err(_) => {
                        return Err(io::Error::other("upstream response interrupted"));
                    }
                }
            }
        },
    ))
}

fn upstream_uri(base: &Url, path: &str, query: Option<&str>) -> Option<Uri> {
    let path = format!("{}{path}", base.path().trim_end_matches('/'));
    let mut url = format!("{}{path}", &base[..Position::BeforePath]);
    match (base.query().filter(|q| !q.is_empty()), query) {
        (Some(base), Some(query)) if !query.is_empty() => {
            url.push('?');
            url.push_str(base);
            url.push('&');
            url.push_str(query);
        }
        (Some(query), _) | (None, Some(query)) => {
            url.push('?');
            url.push_str(query);
        }
        (None, None) => {}
    }
    url.parse().ok()
}

fn safe_swagger_path(path: &str) -> bool {
    path.strip_prefix("/swagger/").is_some_and(|suffix| {
        suffix.split('/').all(|part| {
            let decoded = percent_decode_str(part).decode_utf8_lossy();
            !matches!(decoded.as_ref(), "." | "..") && !decoded.contains(['/', '\\', '%', '\0'])
        })
    })
}

pub(super) fn envelope(status: StatusCode, message: &str) -> Response {
    super::json(
        status,
        serde_json::json!({"status":"error", "message":message, "data":null}),
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn upstream_uri_merges_base_path_and_query() {
        let base = Url::parse("http://127.0.0.1:8081/prefix/?a=1").unwrap();
        let uri = upstream_uri(&base, "/api/v1/classes", Some("page=2")).unwrap();
        assert_eq!(
            uri.to_string(),
            "http://127.0.0.1:8081/prefix/api/v1/classes?a=1&page=2"
        );

        let plain = Url::parse("http://127.0.0.1:8081").unwrap();
        assert_eq!(
            upstream_uri(&plain, "/health", None).unwrap().to_string(),
            "http://127.0.0.1:8081/health"
        );
        assert_eq!(
            upstream_uri(&plain, "/health", Some("v=1"))
                .unwrap()
                .to_string(),
            "http://127.0.0.1:8081/health?v=1"
        );
    }

    #[test]
    fn safe_swagger_path_rejects_traversal_and_encoded_separators() {
        assert!(safe_swagger_path("/swagger/index.html"));
        assert!(safe_swagger_path("/swagger/doc.json"));
        assert!(!safe_swagger_path("/api/v1/classes"));
        assert!(!safe_swagger_path("/swagger/../secret"));
        assert!(!safe_swagger_path("/swagger/%2e%2e/secret"));
        assert!(!safe_swagger_path("/swagger/foo%2fbar"));
        assert!(!safe_swagger_path("/swagger/foo\\bar"));
    }

    #[test]
    fn envelope_uses_requested_status() {
        let res = envelope(StatusCode::BAD_GATEWAY, "Upstream unavailable");
        assert_eq!(res.status(), StatusCode::BAD_GATEWAY);
    }
}
