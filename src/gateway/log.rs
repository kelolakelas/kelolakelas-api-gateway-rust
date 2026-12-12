//! One-line JSON logs on stdout in the shape of Go's `slog.NewJSONHandler`.
//!
//! Callers pass only values that are already safe to log: the request path
//! without its query, never headers, bodies or credentials.

use std::{
    io::Write,
    time::{SystemTime, UNIX_EPOCH},
};

pub(crate) enum Field<'a> {
    Str(&'a str),
    Int(i64),
}

pub(crate) fn info(message: &str, fields: &[(&str, Field<'_>)]) {
    write("INFO", message, fields);
}

pub(crate) fn error(message: &str, fields: &[(&str, Field<'_>)]) {
    write("ERROR", message, fields);
}

fn write(level: &str, message: &str, fields: &[(&str, Field<'_>)]) {
    let mut line = format!(
        "{{\"time\":{},\"level\":\"{level}\",\"msg\":{}",
        quote(&timestamp(SystemTime::now())),
        quote(message)
    );
    for (key, value) in fields {
        line.push(',');
        line.push_str(&quote(key));
        line.push(':');
        match value {
            Field::Str(text) => line.push_str(&quote(text)),
            Field::Int(number) => line.push_str(&number.to_string()),
        }
    }
    line.push_str("}\n");
    // A single write keeps concurrent lines whole; a closed stdout is ignored.
    let _ = std::io::stdout().lock().write_all(line.as_bytes());
}

fn quote(text: &str) -> String {
    serde_json::Value::from(text).to_string()
}

/// RFC 3339 with milliseconds in UTC.
fn timestamp(now: SystemTime) -> String {
    let since = now.duration_since(UNIX_EPOCH).unwrap_or_default();
    let secs = since.as_secs();
    let (days, rest) = (secs / 86_400, secs % 86_400);
    // Civil-from-days (Howard Hinnant), valid for the Unix era.
    let z = days as i64 + 719_468;
    let era = z.div_euclid(146_097);
    let doe = z - era * 146_097;
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let day = doy - (153 * mp + 2) / 5 + 1;
    let month = if mp < 10 { mp + 3 } else { mp - 9 };
    let year = yoe + era * 400 + i64::from(month <= 2);
    format!(
        "{year:04}-{month:02}-{day:02}T{:02}:{:02}:{:02}.{:03}Z",
        rest / 3600,
        rest % 3600 / 60,
        rest % 60,
        since.subsec_millis()
    )
}

#[cfg(test)]
mod tests {
    use std::time::Duration;

    use super::*;

    #[test]
    fn timestamp_is_rfc3339_utc() {
        let at = UNIX_EPOCH + Duration::from_millis(1_797_033_600_123);
        assert_eq!(timestamp(at), "2026-12-12T00:00:00.123Z");
        assert_eq!(timestamp(UNIX_EPOCH), "1970-01-01T00:00:00.000Z");
        assert_eq!(quote("a\"\n<"), r#""a\"\n<""#);
    }
}
