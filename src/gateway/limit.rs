//! Fixed-window Redis rate limiter and client-IP resolution, mirroring the
//! pinned Go `RateLimitMiddleware` and gin's `Context.ClientIP` with the
//! gateway's `ClientIPTrust` policy (KEL-62).

use std::{net::IpAddr, time::Duration};

use axum::http::HeaderMap;
use redis::{AsyncConnectionConfig, aio::MultiplexedConnection};
use tokio::sync::Mutex;

use crate::gateway_config::ClientIpTrust;

use super::log;

const SCRIPT: &str = "
local current = redis.call('INCR', KEYS[1])
if current == 1 then
  redis.call('EXPIRE', KEYS[1], ARGV[1])
end
return tostring(current) .. ':' .. tostring(redis.call('TTL', KEYS[1]))
";

/// go-redis defaults: 5 s dial, 3 s read/write.
const CONNECT_TIMEOUT: Duration = Duration::from_secs(5);
const RESPONSE_TIMEOUT: Duration = Duration::from_secs(3);

pub(super) struct Limiter {
    client: Option<redis::Client>,
    connection: Mutex<Option<MultiplexedConnection>>,
}

pub(super) enum Verdict {
    /// Remaining requests in the window; `Retry-After` seconds when limited.
    Counted {
        remaining: i64,
        retry_after: Option<i64>,
    },
    /// Redis absent or failing: the request proceeds (fail-open).
    FailOpen,
}

impl Limiter {
    pub(super) fn new(client: Option<redis::Client>) -> Self {
        Self {
            client,
            connection: Mutex::new(None),
        }
    }

    /// Count one request against `key` and decide like the Go middleware.
    pub(super) async fn count(&self, key: &[u8], limit: i64, window: u64) -> Verdict {
        let key_text = String::from_utf8_lossy(key);
        let Some(client) = &self.client else {
            log::error(
                "rate limiter Redis client is unavailable",
                &[("mode", log::Field::Str("fail-open"))],
            );
            return Verdict::FailOpen;
        };
        let reply = match self.eval(client, key, window).await {
            Ok(reply) => reply,
            Err(error) => {
                log::error(
                    "rate limiter Redis request failed",
                    &[
                        ("error", log::Field::Str(error)),
                        ("key", log::Field::Str(&key_text)),
                        ("mode", log::Field::Str("fail-open")),
                    ],
                );
                return Verdict::FailOpen;
            }
        };
        let Some((count, ttl)) = parse_result(&reply) else {
            log::error(
                "rate limiter returned an invalid Redis result",
                &[
                    ("key", log::Field::Str(&key_text)),
                    ("mode", log::Field::Str("fail-open")),
                ],
            );
            return Verdict::FailOpen;
        };
        let remaining = limit.saturating_sub(count).max(0);
        let retry_after = (count > limit).then_some(if ttl < 1 { window as i64 } else { ttl });
        Verdict::Counted {
            remaining,
            retry_after,
        }
    }

    async fn eval(
        &self,
        client: &redis::Client,
        key: &[u8],
        window: u64,
    ) -> Result<String, &'static str> {
        let mut slot = self.connection.lock().await;
        let mut connection = match slot.as_ref() {
            Some(connection) => connection.clone(),
            None => {
                let config = AsyncConnectionConfig::new()
                    .set_connection_timeout(Some(CONNECT_TIMEOUT))
                    .set_response_timeout(Some(RESPONSE_TIMEOUT));
                let connection = client
                    .get_multiplexed_async_connection_with_config(&config)
                    .await
                    .map_err(|_| "Redis connection setup failed")?;
                slot.insert(connection).clone()
            }
        };
        drop(slot);
        let reply = redis::cmd("EVAL")
            .arg(SCRIPT)
            .arg(1)
            .arg(key)
            .arg(window)
            .query_async::<String>(&mut connection)
            .await;
        if let Err(error) = &reply
            && (error.is_io_error() || error.is_connection_dropped() || error.is_timeout())
        {
            // Reconnect on the next request instead of reusing a dead socket.
            *self.connection.lock().await = None;
        }
        // A Redis error can carry server-supplied text; keep it out of logs.
        reply.map_err(|_| "Redis rate-limit command failed")
    }
}

/// Go `parseRateLimitResult`: exactly `count:ttl`, both base-10 int64.
fn parse_result(value: &str) -> Option<(i64, i64)> {
    let (count, ttl) = value.split_once(':')?;
    if ttl.contains(':') {
        return None;
    }
    Some((go_int(count)?, go_int(ttl)?))
}

/// `strconv.ParseInt(s, 10, 64)`: optional sign, ASCII digits only.
fn go_int(s: &str) -> Option<i64> {
    let digits = s.strip_prefix(['+', '-']).unwrap_or(s);
    (!digits.is_empty() && digits.bytes().all(|b| b.is_ascii_digit()))
        .then(|| s.parse().ok())
        .flatten()
}

/// The fixed-window key Go writes: `rate_limit:<ip>:<method>:<path>:<window>`.
pub(super) fn key(client_ip: &str, method: &str, path: &[u8], window: u64, now: u64) -> Vec<u8> {
    let mut key = format!("rate_limit:{client_ip}:{method}:").into_bytes();
    key.extend_from_slice(path);
    key.extend_from_slice(format!(":{}", now / window).as_bytes());
    key
}

/// gin `ClientIP` with `TrustedPlatform` empty, never a unix socket listener.
pub(super) fn client_ip(
    trust: Option<&ClientIpTrust>,
    peer: Option<IpAddr>,
    headers: &HeaderMap,
) -> String {
    let Some(peer) = peer else {
        return String::new();
    };
    let peer = peer.to_canonical();
    if let Some(trust) = trust.filter(|t| t.trusts(peer)) {
        let joined = headers
            .get_all(&trust.header)
            .iter()
            .map(|v| String::from_utf8_lossy(v.as_bytes()).into_owned())
            .collect::<Vec<_>>()
            .join(",");
        if let Some(ip) = forwarded(trust, &joined) {
            return ip;
        }
    }
    peer.to_string()
}

/// gin `validateHeader`: right to left, the first entry that is not itself a
/// trusted proxy wins, and the leftmost entry wins when all are trusted.
fn forwarded(trust: &ClientIpTrust, header: &str) -> Option<String> {
    if header.is_empty() {
        return None;
    }
    let items: Vec<_> = header.split(',').collect();
    for (i, item) in items.iter().enumerate().rev() {
        let text = item.trim();
        let ip = go_parse_ip(text)?;
        if i == 0 || !trust.trusts(ip) {
            return Some(text.to_owned());
        }
    }
    None
}

/// `net.ParseIP`: plain IPv4 dotted quad or IPv6 text, no zone or brackets.
fn go_parse_ip(text: &str) -> Option<IpAddr> {
    if text.contains('%') {
        return None;
    }
    text.parse().ok()
}

#[cfg(test)]
mod tests {
    use axum::http::{HeaderName, HeaderValue};

    use super::*;

    fn trust() -> ClientIpTrust {
        ClientIpTrust {
            proxies: vec![
                ("127.0.0.2".parse().unwrap(), 32),
                ("10.0.0.0".parse().unwrap(), 8),
            ],
            header: HeaderName::from_static("x-forwarded-for"),
        }
    }

    fn headers(values: &[&str]) -> HeaderMap {
        let mut map = HeaderMap::new();
        for value in values {
            map.append("x-forwarded-for", HeaderValue::from_str(value).unwrap());
        }
        map
    }

    #[test]
    fn client_ip_follows_gin_trust_rules() {
        let t = trust();
        let trusted = Some("127.0.0.2".parse().unwrap());
        let untrusted = Some("127.0.0.1".parse().unwrap());
        let xff = headers(&["192.0.2.11, 127.0.0.2"]);
        assert_eq!(client_ip(Some(&t), trusted, &xff), "192.0.2.11");
        assert_eq!(client_ip(Some(&t), untrusted, &xff), "127.0.0.1");
        assert_eq!(client_ip(None, trusted, &xff), "127.0.0.2");
        // Repeated header lines join with a comma; a forged left entry loses.
        let multi = headers(&["203.0.113.9", "198.51.100.7 , 10.1.2.3"]);
        assert_eq!(client_ip(Some(&t), trusted, &multi), "198.51.100.7");
        // All trusted: the leftmost wins. Garbage stops the scan.
        assert_eq!(
            client_ip(Some(&t), trusted, &headers(&["10.0.0.1,10.0.0.2"])),
            "10.0.0.1"
        );
        assert_eq!(
            client_ip(Some(&t), trusted, &headers(&["junk, 192.0.2.1"])),
            "192.0.2.1"
        );
        assert_eq!(
            client_ip(Some(&t), trusted, &headers(&["192.0.2.1, junk"])),
            "127.0.0.2"
        );
        assert_eq!(
            client_ip(Some(&t), trusted, &headers(&["fe80::1%eth0"])),
            "127.0.0.2"
        );
        assert_eq!(client_ip(Some(&t), trusted, &HeaderMap::new()), "127.0.0.2");
        // The returned text is the header text, not a re-serialized address.
        assert_eq!(
            client_ip(Some(&t), trusted, &headers(&["2001:DB8::1"])),
            "2001:DB8::1"
        );
        assert_eq!(
            client_ip(Some(&t), Some("::ffff:127.0.0.2".parse().unwrap()), &xff),
            "192.0.2.11"
        );
        assert_eq!(client_ip(Some(&t), None, &xff), "");
    }

    #[test]
    fn key_and_result_follow_go() {
        assert_eq!(
            key("192.0.2.11", "GET", b"/api/v1/x", 120, 1_000_000),
            b"rate_limit:192.0.2.11:GET:/api/v1/x:8333".to_vec()
        );
        assert_eq!(parse_result("3:117"), Some((3, 117)));
        assert_eq!(parse_result("+3:-2"), Some((3, -2)));
        for bad in ["3", "3:1:1", "a:1", "3:", " 3:1", "3:1 "] {
            assert_eq!(parse_result(bad), None, "{bad}");
        }
    }
}
