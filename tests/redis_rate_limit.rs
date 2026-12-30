//! Real Redis 7 rate-limiter integration tests against the live `kel-gateway` binary.
#![cfg(unix)]

use std::{path::PathBuf, process::Stdio, time::Duration};

use axum::{Json, Router, http::StatusCode, routing::any};
use reqwest::Client;
use serde_json::json;
use tokio::{net::TcpListener, process::Command, time::timeout};
use url::Url;

fn redis_addr() -> Option<(String, u16)> {
    let raw = std::env::var("TEST_REDIS_URL")
        .ok()
        .filter(|v| !v.trim().is_empty());
    let Some(raw) = raw else {
        if std::env::var("CI_REQUIRE_REDIS_TESTS").as_deref() == Ok("1") {
            panic!("CI_REQUIRE_REDIS_TESTS=1 but TEST_REDIS_URL is not set");
        }
        return None;
    };
    let parsed = Url::parse(&raw).expect("valid TEST_REDIS_URL");
    let host = parsed.host_str().expect("redis host").to_string();
    let port = parsed.port().unwrap_or(6379);
    Some((host, port))
}

fn sign_hs256(secret: &[u8], payload: &str) -> String {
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
    let body = b64url(payload.as_bytes());
    let signing = format!("{header}.{body}");
    let sig = ring::hmac::sign(
        &ring::hmac::Key::new(ring::hmac::HMAC_SHA256, secret),
        signing.as_bytes(),
    );
    format!("{signing}.{}", b64url(sig.as_ref()))
}

struct TempDir(PathBuf);
impl TempDir {
    fn new() -> Self {
        let mut random = [0_u8; 16];
        getrandom::fill(&mut random).unwrap();
        let path = std::env::temp_dir().join(format!(
            "kel-gw-redis-test-{:032x}",
            u128::from_be_bytes(random)
        ));
        std::fs::create_dir(&path).unwrap();
        Self(path)
    }
}
impl Drop for TempDir {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.0);
    }
}

#[tokio::test]
#[ignore = "requires Redis"]
async fn real_redis_rate_limits_public_ip_and_protected_user_buckets() {
    let Some((redis_host, redis_port)) = redis_addr() else {
        return;
    };

    let upstream = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let upstream_addr = upstream.local_addr().unwrap();
    let peer_task = tokio::spawn(async move {
        axum::serve(
            upstream,
            Router::new()
                .route(
                    "/api/v1/internal/session/check",
                    any(|| async { StatusCode::NO_CONTENT }),
                )
                .fallback(any(|| async { Json(json!({"ok": true})) })),
        )
        .await
        .unwrap();
    });

    let gw_port = TcpListener::bind("127.0.0.1:0")
        .await
        .unwrap()
        .local_addr()
        .unwrap()
        .port();
    let temp = TempDir::new();
    let secret = "gw-redis-fixture-secret";
    let peer = format!("http://{upstream_addr}");
    // Use isolated Redis DB index 15 and flush-free unique users/IPs.
    let mut child = Command::new(env!("CARGO_BIN_EXE_kel-gateway"))
        .env_clear()
        .envs([
            ("PORT", gw_port.to_string()),
            ("JWT_SECRET", secret.into()),
            ("APP_URL", "http://localhost:3000".into()),
            ("IDENTITY_SERVICE_URL", peer.clone()),
            ("ACADEMIC_SERVICE_URL", peer.clone()),
            ("BILLING_SERVICE_URL", peer),
            ("REDIS_HOST", redis_host),
            ("REDIS_PORT", redis_port.to_string()),
            ("REDIS_DB", "15".into()),
            ("TRUSTED_PROXY_CIDRS", "127.0.0.1/32".into()),
            ("TRUSTED_CLIENT_IP_HEADER", "X-Real-IP".into()),
            ("RATE_LIMIT_LOGIN_REQUESTS", "2".into()),
            ("RATE_LIMIT_PROTECTED_REQUESTS", "2".into()),
            ("SERVER_SHUTDOWN_TIMEOUT_SECONDS", "2".into()),
        ])
        .current_dir(&temp.0)
        .kill_on_drop(true)
        .stderr(Stdio::inherit())
        .spawn()
        .unwrap();

    let client = Client::builder()
        .no_proxy()
        .timeout(Duration::from_secs(3))
        .build()
        .unwrap();
    let base = format!("http://127.0.0.1:{gw_port}");
    timeout(Duration::from_secs(5), async {
        loop {
            if let Ok(r) = client.get(format!("{base}/health")).send().await
                && r.status() == StatusCode::OK
            {
                return;
            }
            tokio::time::sleep(Duration::from_millis(20)).await;
        }
    })
    .await
    .expect("gateway ready");

    // 1. Public login bucket scoped by trusted X-Forwarded-For IP.
    let mut rand = [0_u8; 4];
    getrandom::fill(&mut rand).unwrap();
    let ip_a = format!("198.51.100.{}", (rand[0] % 200) + 1);
    let ip_b = format!("203.0.113.{}", (rand[1] % 200) + 1);
    for expected in [
        StatusCode::OK,
        StatusCode::OK,
        StatusCode::TOO_MANY_REQUESTS,
    ] {
        let res = client
            .post(format!("{base}/api/v1/auth/login"))
            .header("x-real-ip", &ip_a)
            .send()
            .await
            .unwrap();
        assert_eq!(res.status(), expected, "public bucket ip_a");
        if expected == StatusCode::TOO_MANY_REQUESTS {
            assert!(res.headers().get("retry-after").is_some());
        }
    }
    // Distinct client IP gets its own fresh bucket.
    let other_ip = client
        .post(format!("{base}/api/v1/auth/login"))
        .header("x-real-ip", &ip_b)
        .send()
        .await
        .unwrap();
    assert_eq!(other_ip.status(), StatusCode::OK);

    // 2. Protected bucket isolates two verified users behind the same IP.
    let exp = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap()
        .as_secs()
        + 300;
    let uid_a = format!("redis-user-a-{}", u32::from_be_bytes(rand));
    let uid_b = format!("redis-user-b-{}", u32::from_be_bytes(rand));
    let tok_a = sign_hs256(
        secret.as_bytes(),
        &format!(
            r#"{{"user_id":"{uid_a}","tenant_id":"11111111-1111-4111-8111-111111111111","exp":{exp}}}"#
        ),
    );
    let tok_b = sign_hs256(
        secret.as_bytes(),
        &format!(
            r#"{{"user_id":"{uid_b}","tenant_id":"11111111-1111-4111-8111-111111111111","exp":{exp}}}"#
        ),
    );
    for expected in [
        StatusCode::OK,
        StatusCode::OK,
        StatusCode::TOO_MANY_REQUESTS,
    ] {
        let res = client
            .get(format!("{base}/api/v1/categories"))
            .header("x-real-ip", &ip_a)
            .bearer_auth(&tok_a)
            .send()
            .await
            .unwrap();
        assert_eq!(res.status(), expected, "protected bucket user_a");
    }
    let user_b_res = client
        .get(format!("{base}/api/v1/categories"))
        .header("x-real-ip", &ip_a)
        .bearer_auth(&tok_b)
        .send()
        .await
        .unwrap();
    assert_eq!(user_b_res.status(), StatusCode::OK);

    let pid = child.id().unwrap().to_string();
    let _ = Command::new("/bin/kill")
        .args(["-TERM", &pid])
        .status()
        .await;
    assert!(
        timeout(Duration::from_secs(5), child.wait())
            .await
            .unwrap()
            .unwrap()
            .success()
    );
    peer_task.abort();
}
