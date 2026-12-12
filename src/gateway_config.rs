use std::{collections::HashMap, env, io, net::IpAddr, time::Duration};

use axum::http::HeaderName;
use reqwest::Url;

pub struct Config {
    pub port: u16,
    pub origin: Option<String>,
    /// HMAC key for gateway JWT verification, used byte-for-byte like Go.
    pub jwt_secret: String,
    /// Identity base exactly as configured: Go concatenates the session-check
    /// path onto the configured string rather than onto a normalized URL.
    pub identity_base: String,
    pub peers: [Peer; 3],
    pub chat: Option<Peer>,
    pub redis: Option<redis::Client>,
    pub rate: RateLimits,
    pub trust: Option<ClientIpTrust>,
    pub upstream_timeout: Duration,
    pub max_body_bytes: usize,
    pub read_header_timeout: Duration,
    pub read_timeout: Duration,
    pub write_timeout: Duration,
    pub idle_timeout: Duration,
    pub shutdown_timeout: Duration,
}

pub struct Peer {
    pub name: &'static str,
    pub url: Option<Url>,
}

/// Fixed-window limits after Go's defaulting (non-positive means default).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct RateLimits {
    pub window: u64,
    pub public: u64,
    pub protected: u64,
    pub login: u64,
    pub register: u64,
    pub webhook: u64,
    pub webhook_window: u64,
}

impl RateLimits {
    /// Limit and window for a decoded request path, mirroring Go `limitFor`.
    pub fn limit_for(&self, path: &str) -> (u64, u64) {
        match path {
            "/api/v1/auth/login"
            | "/api/v1/auth/password-reset/request"
            | "/api/v1/auth/password-reset/confirm" => (self.login, self.window),
            "/api/v1/auth/register" => (self.register, self.window),
            "/api/v1/billing/webhooks/duitku" => (self.webhook, self.webhook_window),
            "/api/v1/tenants/register"
            | "/api/v1/invitations/verify"
            | "/api/v1/invitations/register" => (self.public, self.window),
            _ => (self.protected, self.window),
        }
    }
}

/// Proxies allowed to name the client in `header` (Gin ClientIP semantics).
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ClientIpTrust {
    pub proxies: Vec<(IpAddr, u8)>,
    pub header: HeaderName,
}

impl ClientIpTrust {
    pub fn trusts(&self, ip: IpAddr) -> bool {
        let ip = ip.to_canonical();
        self.proxies
            .iter()
            .any(|&(net, bits)| match (net.to_canonical(), ip) {
                (IpAddr::V4(n), IpAddr::V4(a)) => prefix(&n.octets(), &a.octets(), bits),
                (IpAddr::V6(n), IpAddr::V6(a)) => prefix(&n.octets(), &a.octets(), bits),
                _ => false,
            })
    }
}

fn prefix(net: &[u8], addr: &[u8], bits: u8) -> bool {
    let bits = usize::from(bits);
    let (whole, rest) = (bits / 8, bits % 8);
    if net[..whole] != addr[..whole] {
        return false;
    }
    rest == 0 || {
        let mask = 0xff_u8 << (8 - rest);
        net[whole] & mask == addr[whole] & mask
    }
}

impl Config {
    pub fn load() -> Result<Self, String> {
        // Do not mutate process-wide environment once the async runtime exists.
        // A non-empty environment value takes precedence over the local file.
        let file = match dotenvy::from_path_iter(".env") {
            Ok(entries) => entries
                .collect::<Result<HashMap<_, _>, _>>()
                .map_err(|_| "invalid .env configuration")?,
            Err(dotenvy::Error::Io(err)) if err.kind() == io::ErrorKind::NotFound => HashMap::new(),
            Err(_) => return Err("unable to read .env configuration".into()),
        };
        Self::parse(|key| {
            env::var(key)
                .ok()
                .filter(|s| !s.is_empty())
                .or_else(|| file.get(key).cloned())
        })
    }

    fn parse(get: impl Fn(&str) -> Option<String>) -> Result<Self, String> {
        let value = |k| get(k).unwrap_or_default();
        let default = |k, d: &str| {
            get(k)
                .filter(|s| !s.is_empty())
                .unwrap_or_else(|| d.to_owned())
        };
        let integer = |k, d| {
            let raw = value(k);
            if raw.is_empty() {
                return Ok(d);
            }
            raw.parse::<i64>()
                .map(|n| if n > 0 { n } else { d })
                .map_err(|_| format!("{k} must be an integer"))
        };
        let seconds = |k, d| integer(k, d).map(|n| Duration::from_secs(n as u64));

        if value("JWT_SECRET").trim().is_empty() {
            return Err("JWT_SECRET is required".into());
        }
        let port = default("PORT", "8000")
            .parse()
            .map_err(|_| "PORT must be a TCP port")?;
        let origin = app_origin(&value("APP_URL"))?;
        let upstream_timeout = seconds("PROXY_UPSTREAM_TIMEOUT_SECONDS", 30)?;
        let max_body_bytes = usize::try_from(integer("PROXY_MAX_BODY_BYTES", 1 << 20)?)
            .map_err(|_| "PROXY_MAX_BODY_BYTES is too large")?;
        let read_header_timeout = seconds("SERVER_READ_HEADER_TIMEOUT_SECONDS", 5)?;
        let read_timeout = seconds("SERVER_READ_TIMEOUT_SECONDS", 30)?;
        let write_timeout = seconds("SERVER_WRITE_TIMEOUT_SECONDS", 60)?;
        let idle_timeout = seconds("SERVER_IDLE_TIMEOUT_SECONDS", 120)?;
        let shutdown_timeout = seconds("SERVER_SHUTDOWN_TIMEOUT_SECONDS", 15)?;
        if shutdown_timeout.as_secs() > i64::MAX as u64 / 1_000_000_000 {
            return Err("SERVER_SHUTDOWN_TIMEOUT_SECONDS is too large for a duration".into());
        }
        if write_timeout <= upstream_timeout {
            return Err(
                "SERVER_WRITE_TIMEOUT_SECONDS must be greater than PROXY_UPSTREAM_TIMEOUT_SECONDS"
                    .into(),
            );
        }

        let trust = parse_trust(
            &value("TRUSTED_PROXY_CIDRS"),
            &value("TRUSTED_CLIENT_IP_HEADER"),
        )?;
        // Go applies these defaults in config and again in the middleware:
        // a non-positive value always falls back, PUBLIC to REQUESTS and the
        // webhook window to the general window.
        let requests = integer("RATE_LIMIT_REQUESTS", 60)?;
        let window = integer("RATE_LIMIT_WINDOW_SECONDS", 60)?;
        let rate = RateLimits {
            window: window as u64,
            public: integer("RATE_LIMIT_PUBLIC_REQUESTS", requests)? as u64,
            protected: integer("RATE_LIMIT_PROTECTED_REQUESTS", 120)? as u64,
            login: integer("RATE_LIMIT_LOGIN_REQUESTS", 5)? as u64,
            register: integer("RATE_LIMIT_REGISTER_REQUESTS", 10)? as u64,
            webhook: integer("RATE_LIMIT_WEBHOOK_REQUESTS", 120)? as u64,
            webhook_window: integer("RATE_LIMIT_WEBHOOK_WINDOW_SECONDS", window)? as u64,
        };

        let redis_tls = match value("REDIS_TLS").as_str() {
            "1" | "t" | "T" | "true" | "TRUE" | "True" => true,
            "" | "0" | "f" | "F" | "false" | "FALSE" | "False" => false,
            _ => return Err("REDIS_TLS must be a boolean".into()),
        };
        let db = default("REDIS_DB", "0")
            .parse()
            .ok()
            .filter(|&n| n >= 0)
            .ok_or("REDIS_DB must be a non-negative integer")?;
        let redis = default("REDIS_PORT", "6379").parse().ok().and_then(|port| {
            let host = default("REDIS_HOST", "localhost");
            let host = host
                .strip_prefix('[')
                .and_then(|h| h.strip_suffix(']'))
                .unwrap_or(&host)
                .to_owned();
            let address = if redis_tls {
                redis::ConnectionAddr::TcpTls {
                    host,
                    port,
                    insecure: false,
                    tls_params: None,
                }
            } else {
                redis::ConnectionAddr::Tcp(host, port)
            };
            use redis::IntoConnectionInfo;
            let mut options = redis::RedisConnectionInfo::default()
                .set_db(db)
                .set_protocol(redis::ProtocolVersion::RESP2)
                .set_skip_set_lib_name();
            if let Some(password) = get("REDIS_PASSWORD").filter(|s| !s.is_empty()) {
                options = options
                    .set_username(default("REDIS_USERNAME", "default"))
                    .set_password(password);
            }
            redis::Client::open(
                address
                    .into_connection_info()
                    .ok()?
                    .set_redis_settings(options),
            )
            .ok()
        });

        Ok(Self {
            port,
            origin,
            jwt_secret: value("JWT_SECRET"),
            identity_base: default("IDENTITY_SERVICE_URL", "http://localhost:8080"),
            redis,
            rate,
            trust,
            upstream_timeout,
            max_body_bytes,
            read_header_timeout,
            read_timeout,
            write_timeout,
            idle_timeout,
            shutdown_timeout,
            peers: [
                Peer {
                    name: "identity",
                    url: http_url(&default("IDENTITY_SERVICE_URL", "http://localhost:8080")),
                },
                Peer {
                    name: "academic",
                    url: http_url(&default("ACADEMIC_SERVICE_URL", "http://localhost:8081")),
                },
                Peer {
                    name: "billing",
                    url: http_url(&default("BILLING_SERVICE_URL", "http://localhost:8082")),
                },
            ],
            chat: (!value("CHAT_SERVICE_URL").trim().is_empty()).then(|| Peer {
                name: "chat",
                url: http_url(&value("CHAT_SERVICE_URL")),
            }),
        })
    }
}

fn http_url(raw: &str) -> Option<Url> {
    let (scheme, rest) = raw.split_once("://")?;
    if !(scheme.eq_ignore_ascii_case("http") || scheme.eq_ignore_ascii_case("https"))
        || rest.starts_with('/')
        || raw.contains(['\\', ' ', '\r', '\n', '\t'])
    {
        return None;
    }
    Url::parse(raw).ok().filter(|url| url.has_host())
}

fn app_origin(raw: &str) -> Result<Option<String>, String> {
    if raw.is_empty() {
        return Ok(None);
    }
    let error = "APP_URL must be a valid origin without a path";
    let (_, rest) = raw.split_once("://").ok_or(error)?;
    let authority = rest.strip_suffix('/').unwrap_or(rest);
    if authority.contains(['/', '?', '#', '@']) {
        return Err(error.into());
    }
    let url = http_url(raw).ok_or(error)?;
    Ok(Some(format!("{}://{authority}", url.scheme())))
}

fn parse_trust(raw_cidrs: &str, raw_header: &str) -> Result<Option<ClientIpTrust>, String> {
    let header = raw_header.trim();
    let mut proxies = Vec::new();
    for entry in raw_cidrs
        .split(',')
        .map(str::trim)
        .filter(|v| !v.is_empty())
    {
        let (ip, bits) = entry
            .split_once('/')
            .map_or((entry, None), |(ip, bits)| (ip, Some(bits)));
        let invalid = || {
            format!("TRUSTED_PROXY_CIDRS entry {entry:?} is not a valid IP address or CIDR range")
        };
        let addr: IpAddr = ip.parse().map_err(|_| invalid())?;
        let limit = if addr.is_ipv4() { 32 } else { 128 };
        let bits = match bits {
            Some(bits) => bits
                .parse::<u8>()
                .ok()
                .filter(|&bits| bits <= limit)
                .ok_or_else(invalid)?,
            None => limit,
        };
        if bits == 0 {
            return Err(format!(
                "TRUSTED_PROXY_CIDRS entry {entry:?} trusts every address"
            ));
        }
        proxies.push((addr, bits));
    }
    if proxies.is_empty() != header.is_empty() {
        return Err("TRUSTED_PROXY_CIDRS and TRUSTED_CLIENT_IP_HEADER must be set together".into());
    }
    if header.is_empty() {
        return Ok(None);
    }
    let header = HeaderName::from_bytes(header.as_bytes())
        .map_err(|_| "TRUSTED_CLIENT_IP_HEADER is not a valid HTTP header name")?;
    Ok(Some(ClientIpTrust { proxies, header }))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn fixture(values: &[(&str, &str)]) -> Result<Config, String> {
        let mut env = HashMap::from([("JWT_SECRET", "fixture")]);
        env.extend(values.iter().copied());
        Config::parse(|key| env.get(key).map(|v| v.to_string()))
    }

    #[test]
    fn defaults_and_operators_overrides() {
        let config = fixture(&[
            ("PORT", ""),
            ("APP_URL", "http://localhost:80/"),
            ("SERVER_SHUTDOWN_TIMEOUT_SECONDS", "-1"),
            ("TRUSTED_PROXY_CIDRS", "127.0.0.1, 2001:db8::1/64"),
            ("TRUSTED_CLIENT_IP_HEADER", "X-Real-IP"),
        ])
        .unwrap();
        assert_eq!(config.port, 8000);
        assert_eq!(config.origin.as_deref(), Some("http://localhost:80"));
        assert_eq!(
            config.peers[1].url.as_ref().unwrap().as_str(),
            "http://localhost:8081/"
        );
        assert!(config.chat.is_none());
        assert_eq!(config.shutdown_timeout, Duration::from_secs(15));
        assert_eq!(config.max_body_bytes, 1 << 20);
    }

    #[test]
    fn rejects_invalid_configuration() {
        for (key, value) in [
            ("JWT_SECRET", "   "),
            ("PORT", "-1"),
            ("APP_URL", "http://origin/a/.."),
            ("APP_URL", "https://user@origin"),
            ("APP_URL", "http:///origin"),
            ("REDIS_TLS", "maybe"),
            ("REDIS_DB", "-1"),
            ("SERVER_WRITE_TIMEOUT_SECONDS", "30"),
            ("SERVER_SHUTDOWN_TIMEOUT_SECONDS", "9223372037"),
            ("TRUSTED_CLIENT_IP_HEADER", "X-Real-IP"),
            ("TRUSTED_PROXY_CIDRS", "::/0"),
            ("TRUSTED_PROXY_CIDRS", "2001:db8::1/129"),
        ] {
            assert!(fixture(&[(key, value)]).is_err(), "accepted {key}={value}");
        }
    }
}
