use std::{io::Read, sync::LazyLock, time::SystemTime};

use axum::{
    extract::Request,
    http::{HeaderValue, StatusCode, header},
    response::Response,
};
use flate2::read::GzDecoder;
use percent_encoding::percent_decode_str;

use super::{HTML, body, redirect};

static MODIFIED: LazyLock<SystemTime> = LazyLock::new(SystemTime::now);

pub(super) fn initialize() {
    LazyLock::force(&MODIFIED);
}

macro_rules! assets {
    ($($file:literal),+ $(,)?) => {
        fn asset(name: &str) -> Option<&'static [u8]> {
            match name {
                $($file => {
                    static DATA: LazyLock<Vec<u8>> = LazyLock::new(|| {
                        let compressed = include_bytes!(concat!("../swagger/", $file, ".gz"));
                        let mut bytes = Vec::new();
                        GzDecoder::new(&compressed[..]).read_to_end(&mut bytes).expect("embedded Swagger asset");
                        bytes
                    });
                    Some(DATA.as_slice())
                }),+
                _ => None,
            }
        }
    }
}

assets!(
    "identity-index.html",
    "billing-index.html",
    "identity.json",
    "academic.json",
    "billing.json",
    "favicon-16x16.png",
    "favicon-32x32.png",
    "index.css",
    "oauth2-redirect.html",
    "swagger-initializer.js",
    "swagger-ui-bundle.js",
    "swagger-ui-bundle.js.map",
    "swagger-ui-es-bundle-core.js",
    "swagger-ui-es-bundle-core.js.map",
    "swagger-ui-es-bundle.js",
    "swagger-ui-es-bundle.js.map",
    "swagger-ui-standalone-preset.js",
    "swagger-ui-standalone-preset.js.map",
    "swagger-ui.css",
    "swagger-ui.css.map",
    "swagger-ui.js",
    "swagger-ui.js.map",
);

pub(super) async fn serve(request: Request) -> Response {
    let raw = request
        .uri()
        .path()
        .strip_prefix("/swagger/")
        .expect("owned Swagger route");
    serve_asset(&request, raw)
}

// The isolated all-Rust profile uses pinned service specifications and the
// existing Swagger UI assets. Mixed profiles still proxy the peer's own docs.
pub(super) fn service_docs(request: &Request, service: &str, path: &str) -> Response {
    let name = path
        .strip_prefix("/swagger/")
        .expect("validated Swagger path");
    let (index, spec) = match service {
        "identity" => (
            asset("identity-index.html").expect("embedded index"),
            "identity.json",
        ),
        "academic" => (
            asset("identity-index.html").expect("embedded index"),
            "academic.json",
        ),
        "billing" => (
            asset("billing-index.html").expect("embedded index"),
            "billing.json",
        ),
        _ => return body(StatusCode::NOT_FOUND, None, axum::body::Body::empty()),
    };
    match name {
        "" | "index.html" => body(StatusCode::OK, Some(HTML), index),
        "doc.json" => body(
            StatusCode::OK,
            Some(super::JSON),
            asset(spec).expect("embedded spec"),
        ),
        _ => serve_asset(request, name),
    }
}

fn serve_asset(request: &Request, raw: &str) -> Response {
    let path = percent_decode_str(raw).decode_utf8_lossy();
    if matches!(path.as_ref(), "" | "index.html") {
        let html = include_str!("../swagger/index.html");
        return body(
            StatusCode::OK,
            Some(HTML),
            html.strip_suffix('\n').unwrap_or(html),
        );
    }
    // File-server paths resolve against a closed, embedded set, not the process filesystem.
    let mut normalized = Vec::new();
    for part in path.split('/') {
        match part {
            "" | "." => (),
            ".." => {
                normalized.pop();
            }
            other => normalized.push(other),
        }
    }
    let mut location = match normalized.as_slice() {
        ["index.html"] if path.ends_with('/') => "../index.html".to_owned(),
        ["index.html"] => "./".to_owned(),
        [name] if path.ends_with('/') && asset(name).is_some() => format!("../{name}"),
        _ => String::new(),
    };
    if !location.is_empty() {
        if let Some(query) = request.uri().query().filter(|q| !q.is_empty()) {
            location.push('?');
            location.push_str(query);
        }
        return redirect(&location, None, axum::body::Body::empty());
    }
    if let [name] = normalized.as_slice()
        && !name.ends_with(".json")
        && !name.ends_with("-index.html")
        && let Some(bytes) = asset(name)
    {
        let content_type = match name.rsplit_once('.').map(|(_, ext)| ext) {
            Some("css") => "text/css; charset=utf-8",
            Some("js") => "text/javascript; charset=utf-8",
            Some("png") => "image/png",
            Some("html") => HTML,
            _ => "text/plain; charset=utf-8",
        };
        let modified = httpdate::fmt_http_date(*MODIFIED);
        let not_modified = request
            .headers()
            .get(header::IF_MODIFIED_SINCE)
            .and_then(|v| httpdate::parse_http_date(v.to_str().ok()?).ok())
            .is_some_and(|since| *MODIFIED < since + std::time::Duration::from_secs(1));
        let mut res = if not_modified {
            body(StatusCode::NOT_MODIFIED, None, axum::body::Body::empty())
        } else {
            let mut res = body(StatusCode::OK, Some(content_type), bytes);
            res.headers_mut()
                .insert(header::ACCEPT_RANGES, HeaderValue::from_static("bytes"));
            res
        };
        res.headers_mut().insert(
            header::LAST_MODIFIED,
            HeaderValue::from_str(&modified).expect("HTTP date"),
        );
        return res;
    }
    let mut res = body(
        StatusCode::NOT_FOUND,
        Some("text/plain; charset=utf-8"),
        "404 page not found\n",
    );
    res.headers_mut().insert(
        header::X_CONTENT_TYPE_OPTIONS,
        HeaderValue::from_static("nosniff"),
    );
    res
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn service_docs_serves_embedded_index_and_spec_with_content_types() {
        initialize();
        let req = Request::builder()
            .uri("/identity/swagger/doc.json")
            .body(axum::body::Body::empty())
            .unwrap();
        let doc = service_docs(&req, "identity", "/swagger/doc.json");
        assert_eq!(doc.status(), StatusCode::OK);
        assert_eq!(
            doc.headers().get(header::CONTENT_TYPE).unwrap(),
            super::super::JSON
        );

        let idx = service_docs(&req, "academic", "/swagger/index.html");
        assert_eq!(idx.status(), StatusCode::OK);
        assert_eq!(idx.headers().get(header::CONTENT_TYPE).unwrap(), HTML);

        let missing_svc = service_docs(&req, "unknown", "/swagger/doc.json");
        assert_eq!(missing_svc.status(), StatusCode::NOT_FOUND);
    }

    #[test]
    fn missing_asset_returns_404_with_nosniff() {
        let req = Request::builder()
            .uri("/swagger/does-not-exist.js")
            .body(axum::body::Body::empty())
            .unwrap();
        let res = serve_asset(&req, "does-not-exist.js");
        assert_eq!(res.status(), StatusCode::NOT_FOUND);
        assert_eq!(
            res.headers().get(header::X_CONTENT_TYPE_OPTIONS).unwrap(),
            "nosniff"
        );
    }
}
