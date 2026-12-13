#![cfg(unix)]

use std::{net::SocketAddr, path::PathBuf, process::Stdio, time::Duration};

use axum::{
    Router,
    extract::Request,
    http::{HeaderMap, StatusCode},
    routing::get,
};
use reqwest::{Client, Method, Response, redirect::Policy};
use tokio::{
    io::{AsyncBufReadExt, AsyncWriteExt, BufReader},
    net::TcpListener,
    process::{Child, Command},
    sync::{Notify, oneshot},
    time::timeout,
};

struct Fixture {
    temp: PathBuf,
    peer: SocketAddr,
    gateway: SocketAddr,
    client: Client,
}

impl Fixture {
    async fn new(peer: SocketAddr) -> Self {
        let port = listener().await.local_addr().unwrap();
        let mut random = [0_u8; 16];
        getrandom::fill(&mut random).unwrap();
        let temp = std::env::temp_dir().join(format!(
            "kel-gateway-live-{:032x}",
            u128::from_be_bytes(random)
        ));
        std::fs::create_dir(&temp).unwrap();
        Self {
            temp,
            peer,
            gateway: port,
            client: Client::builder()
                .no_proxy()
                .redirect(Policy::none())
                .timeout(Duration::from_secs(3))
                .build()
                .unwrap(),
        }
    }

    fn command(&self) -> Command {
        let mut cmd = Command::new(env!("CARGO_BIN_EXE_kel-gateway"));
        let peer = format!("http://{}", self.peer);
        cmd.env_clear()
            .envs([
                ("PORT", self.gateway.port().to_string()),
                ("JWT_SECRET", "gateway-fixture-only".into()),
                ("APP_URL", "http://localhost:3000".into()),
                ("IDENTITY_SERVICE_URL", peer.clone()),
                ("ACADEMIC_SERVICE_URL", peer.clone()),
                ("BILLING_SERVICE_URL", peer),
                ("REDIS_HOST", "127.0.0.1".into()),
                ("REDIS_PORT", "0".into()),
                ("SERVER_SHUTDOWN_TIMEOUT_SECONDS", "2".into()),
            ])
            .current_dir(&self.temp)
            .kill_on_drop(true)
            .stderr(Stdio::null());
        cmd
    }

    async fn listening(&self) {
        timeout(Duration::from_secs(5), async {
            loop {
                if let Ok(res) = self
                    .client
                    .get(format!("http://{}/health", self.gateway))
                    .send()
                    .await
                {
                    assert_eq!(res.status(), StatusCode::OK);
                    return;
                }
                tokio::time::sleep(Duration::from_millis(10)).await;
            }
        })
        .await
        .expect("live gateway listener");
    }

    async fn request(&self, method: Method, path: &str, origin: Option<&str>) -> Response {
        let mut req = self
            .client
            .request(method, format!("http://{}{path}", self.gateway));
        if let Some(origin) = origin {
            req = req.header("origin", origin);
        }
        req.send().await.unwrap()
    }
}

impl Drop for Fixture {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir(&self.temp);
    }
}

async fn listener() -> TcpListener {
    TcpListener::bind("127.0.0.1:0").await.unwrap()
}

async fn signal(child: &mut Child) {
    let pid = child
        .id()
        .expect("owned test process still running")
        .to_string();
    assert!(
        Command::new("/bin/kill")
            .args(["-TERM", &pid])
            .status()
            .await
            .unwrap()
            .success()
    );
}

async fn exit(child: &mut Child) -> std::process::ExitStatus {
    timeout(Duration::from_secs(6), child.wait())
        .await
        .expect("bounded process exit")
        .unwrap()
}

#[tokio::test]
async fn public_methods_redirects_cors_and_swagger_are_wire_compatible() {
    let peer_listener = listener().await;
    let f = Fixture::new(peer_listener.local_addr().unwrap()).await;
    let (seen_tx, seen_rx) = oneshot::channel();
    let seen = std::sync::Arc::new(std::sync::Mutex::new(Some(seen_tx)));
    let peer = Router::new()
        .route("/ready", get(|| async { StatusCode::OK }))
        .route(
            "/swagger/doc.json",
            get(move |req: Request| async move {
                assert_eq!(req.uri().query(), Some("group=one"));
                seen.lock()
                    .unwrap()
                    .take()
                    .unwrap()
                    .send(req.into_parts().0.headers)
                    .unwrap();
                (
                    [("content-type", "application/json")],
                    "{\"from\":\"local-peer\"}",
                )
            }),
        );
    let upstream = tokio::spawn(async move { axum::serve(peer_listener, peer).await.unwrap() });
    let mut child = f.command().spawn().unwrap();
    f.listening().await;

    for path in [
        "/health",
        "/ready",
        "/swagger",
        "/swagger/index.html",
        "/identity/swagger/doc.json",
        "/academic/swagger/",
        "/billing/swagger/",
    ] {
        let head = f.request(Method::HEAD, path, None).await;
        assert_eq!(head.status(), 404, "{path}");
        assert_eq!(head.headers()["content-length"], "18");
        assert!(head.bytes().await.unwrap().is_empty());
        let post = f.request(Method::POST, path, None).await;
        assert_eq!(post.status(), 404, "{path}");
        assert!(post.headers().get("allow").is_none());
        assert_eq!(post.text().await.unwrap(), "404 page not found");
    }
    let redirect = f
        .request(
            Method::GET,
            "/health/?q=a&b=c",
            Some("http://disallowed.test"),
        )
        .await;
    assert_eq!(redirect.status(), 301);
    assert_eq!(redirect.headers()["location"], "/health?q=a&b=c");
    assert!(!redirect.headers().contains_key("x-request-id"));
    assert!(redirect.text().await.unwrap().contains("q=a&amp;b=c"));
    let cors = f
        .request(Method::OPTIONS, "/unknown", Some("http://localhost:3000"))
        .await;
    assert_eq!(cors.status(), 204);
    assert_eq!(
        cors.headers()["access-control-allow-origin"],
        "http://localhost:3000"
    );
    let denied = f
        .request(Method::GET, "/health", Some("http://disallowed.test"))
        .await;
    assert_eq!(denied.status(), 403);
    assert!(!denied.headers().contains_key("access-control-allow-origin"));
    let live = f.request(Method::GET, "/health", None).await;
    let id = live.headers()["x-request-id"].to_str().unwrap().to_owned();
    assert!(id.len() == 32 && id.bytes().all(|b| b.is_ascii_hexdigit()));
    assert_eq!(
        live.json::<serde_json::Value>().await.unwrap()["status"],
        "healthy"
    );
    assert_ne!(
        id.as_str(),
        f.request(Method::GET, "/health", None).await.headers()["x-request-id"]
    );
    let ready = f.request(Method::GET, "/ready", None).await;
    assert_eq!(ready.status(), 200);
    let ready = ready.json::<serde_json::Value>().await.unwrap();
    assert_eq!(ready["status"], "degraded");
    assert_eq!(ready["components"]["identity"], "healthy");
    assert!(ready["components"].get("chat").is_none());
    let root = f.request(Method::GET, "/swagger", None).await;
    assert_eq!(root.headers()["location"], "/swagger/index.html");
    let index = f.request(Method::GET, "/swagger/index.html", None).await;
    assert!(
        index
            .text()
            .await
            .unwrap()
            .contains("/identity/swagger/doc.json")
    );
    let missing = f.request(Method::GET, "/swagger/doc.json", None).await;
    assert_eq!(missing.headers()["x-content-type-options"], "nosniff");
    assert_eq!(missing.status(), 404);
    let css = f
        .request(Method::GET, "/swagger/swagger-ui.css", None)
        .await;
    assert_eq!(css.headers()["content-type"], "text/css; charset=utf-8");
    assert!(css.bytes().await.unwrap().starts_with(b".swagger-ui"));
    let proxy = f
        .client
        .get(format!(
            "http://{}/identity/swagger/doc.json?group=one",
            f.gateway
        ))
        .header("x-request-id", "caller-42")
        .header("x-tenant-id", "untrusted")
        .header("x-internal-service-credential", "untrusted")
        .send()
        .await
        .unwrap();
    assert_eq!(proxy.headers()["x-request-id"], "caller-42");
    assert_eq!(
        proxy.json::<serde_json::Value>().await.unwrap()["from"],
        "local-peer"
    );
    let seen: HeaderMap = timeout(Duration::from_secs(1), seen_rx)
        .await
        .unwrap()
        .unwrap();
    assert_eq!(seen["x-request-id"], "caller-42");
    assert!(
        !seen.contains_key("x-tenant-id") && !seen.contains_key("x-internal-service-credential")
    );
    assert_eq!(
        f.request(Method::GET, "/api/v1/billing/wallet", None)
            .await
            .status(),
        404
    );
    signal(&mut child).await;
    assert!(exit(&mut child).await.success());
    upstream.abort();
}

#[tokio::test]
async fn api_relay_failure_logs_omit_query_and_keep_access_correlation() {
    const PATH: &str = "/api/v1/invitations/verify";
    const MARKER: &str = "benign-relay-query-marker";
    let cases = [
        (
            "send-failed",
            None,
            false,
            502,
            Some("upstream request failed"),
        ),
        (
            "send-timeout",
            None,
            true,
            504,
            Some("upstream request timed out"),
        ),
        (
            "body-failed",
            Some("HTTP/1.1 200 OK\r\nContent-Length: 10\r\n\r\nx"),
            false,
            200,
            None,
        ),
        (
            "body-timeout",
            Some("HTTP/1.1 200 OK\r\nContent-Length: 10\r\n\r\nx"),
            true,
            200,
            None,
        ),
    ];
    let peer = listener().await;
    let f = Fixture::new(peer.local_addr().unwrap()).await;
    let upstream = tokio::spawn(async move {
        let mut held = Vec::new();
        for (id, prefix, stall, ..) in cases {
            let (stream, _) = peer.accept().await.unwrap();
            let mut stream = BufReader::new(stream);
            let mut line = String::new();
            stream.read_line(&mut line).await.unwrap();
            assert_eq!(line, format!("GET {PATH}?token={MARKER}-{id} HTTP/1.1\r\n"));
            loop {
                line.clear();
                assert_ne!(stream.read_line(&mut line).await.unwrap(), 0);
                if line == "\r\n" {
                    break;
                }
            }
            let mut stream = stream.into_inner();
            if let Some(prefix) = prefix {
                stream.write_all(prefix.as_bytes()).await.unwrap();
            }
            // Keep stalled streams open until the gateway has answered. The
            // other cases see EOF either before headers or during the body.
            if stall {
                held.push(stream);
            }
        }
        held
    });
    let mut child = f
        .command()
        .env("PROXY_UPSTREAM_TIMEOUT_SECONDS", "1")
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    f.listening().await;

    for (id, _, _, status, _) in cases {
        let res = f
            .client
            .get(format!("http://{}{PATH}?token={MARKER}-{id}", f.gateway))
            .header("x-request-id", id)
            .send()
            .await
            .unwrap();
        assert_eq!(res.status(), status, "{id}");
        assert_eq!(res.headers()["x-request-id"], id);
        if status == 200 {
            let mut res = res;
            assert_eq!(res.headers()["content-length"], "10");
            assert_eq!(res.chunk().await.unwrap().unwrap(), &b"x"[..]);
            assert!(res.chunk().await.is_err(), "{id}: incomplete response");
        } else {
            let message = if status == 504 {
                "Upstream service timed out"
            } else {
                "Upstream service is unavailable"
            };
            assert_eq!(
                res.json::<serde_json::Value>().await.unwrap(),
                serde_json::json!({"status":"error", "message":message, "data":null}),
                "{id}"
            );
        }
    }
    drop(upstream.await.unwrap());
    signal(&mut child).await;
    let output = timeout(Duration::from_secs(6), child.wait_with_output())
        .await
        .expect("bounded process exit")
        .unwrap();
    assert!(output.status.success());
    let stdout = String::from_utf8(output.stdout).unwrap();
    let stderr = String::from_utf8(output.stderr).unwrap();
    assert!(
        !stdout.contains(MARKER) && !stderr.contains(MARKER),
        "query marker reached the gateway logs"
    );
    let events: Vec<serde_json::Value> = stdout
        .lines()
        .map(|line| serde_json::from_str(line).unwrap())
        .collect();
    for (id, _, _, status, classification) in cases {
        let event = |msg| {
            let mut matching = events
                .iter()
                .filter(|line| line["msg"] == msg && line["request_id"] == id);
            let line = matching
                .next()
                .unwrap_or_else(|| panic!("missing {msg} for {id}"));
            assert!(matching.next().is_none(), "duplicate {msg} for {id}");
            assert_eq!(line["method"], "GET");
            assert_eq!(line["path"], PATH);
            assert_eq!(line["status"], status);
            line
        };
        if let Some(classification) = classification {
            assert_eq!(
                event("gateway proxy request failed")["error"],
                classification
            );
        }
        assert_eq!(event("gateway access")["target"], "identity-service");
    }
}

#[tokio::test]
async fn startup_rejects_config_and_occupied_listener() {
    // Occupy the port exactly as the gateway binds it (wildcard). Tokio sets
    // SO_REUSEADDR, so on macOS/BSD a wildcard bind beside a 127.0.0.1-only
    // listener succeeds; only an identical wildcard address conflicts on every
    // platform, matching Go's net.Listen behaviour.
    let occupied = TcpListener::bind("0.0.0.0:0").await.unwrap();
    let occupied_port = occupied.local_addr().unwrap().port();
    let mut f = Fixture::new(SocketAddr::from(([127, 0, 0, 1], occupied_port))).await;
    let mut invalid = f.command().env("JWT_SECRET", "").spawn().unwrap();
    assert_eq!(exit(&mut invalid).await.code(), Some(1));
    assert!(tokio::net::TcpStream::connect(f.gateway).await.is_err());
    f.gateway = SocketAddr::from(([127, 0, 0, 1], occupied_port));
    let mut conflicting = f.command().spawn().unwrap();
    assert_eq!(exit(&mut conflicting).await.code(), Some(1));
    assert!(
        tokio::net::TcpStream::connect(f.gateway).await.is_ok(),
        "foreign listener still belongs to its owner"
    );
}

#[tokio::test]
async fn sigterm_stops_accepting_and_finishes_live_readiness() {
    let upstream = listener().await;
    let f = Fixture::new(upstream.local_addr().unwrap()).await;
    let entered = std::sync::Arc::new(Notify::new());
    let release = std::sync::Arc::new(Notify::new());
    let app = Router::new()
        .route(
            "/hold/ready",
            get({
                let entered = entered.clone();
                let release = release.clone();
                move || async move {
                    entered.notify_one();
                    release.notified().await;
                    StatusCode::OK
                }
            }),
        )
        .route("/ready", get(|| async { StatusCode::OK }));
    let task = tokio::spawn(async move { axum::serve(upstream, app).await.unwrap() });
    let mut child = f
        .command()
        .env("IDENTITY_SERVICE_URL", format!("http://{}/hold", f.peer))
        .spawn()
        .unwrap();
    f.listening().await;
    let client = f.client.clone();
    let address = f.gateway;
    let inflight =
        tokio::spawn(async move { client.get(format!("http://{address}/ready")).send().await });
    timeout(Duration::from_secs(2), entered.notified())
        .await
        .expect("live probe entered configured peer");
    signal(&mut child).await;
    timeout(Duration::from_millis(500), async {
        while tokio::net::TcpStream::connect(address).await.is_ok() {
            tokio::time::sleep(Duration::from_millis(5)).await;
        }
    })
    .await
    .expect("listener stopped accepting before readiness completed");
    assert!(child.try_wait().unwrap().is_none());
    release.notify_one();
    let res = inflight.await.unwrap().expect("in-flight request drained");
    assert_eq!(res.status(), 200);
    assert_eq!(
        res.json::<serde_json::Value>().await.unwrap()["components"]["identity"],
        "healthy"
    );
    assert!(exit(&mut child).await.success());
    task.abort();
}
