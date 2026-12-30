//! HMAC JWT verification with the observable semantics of the pinned Go
//! gateway (`golang-jwt/jwt/v5` v5.3.1 `ParseWithClaims` into its `Claims`).
//!
//! The 401 body carries the library error text, so the order of checks and
//! the error wording follow the Go parser: segment split, header decode,
//! claim decode, `alg` lookup, signature decode, key selection, signature
//! verification, then `exp`/`nbf` validation (`iat` is not verified).
//!
//! JSON follows `encoding/json`: the `checkValid` scanner (with its syntax
//! error wording) runs first, then a decoder that keeps number literals and
//! raw string tokens and coerces invalid UTF-8 and unpaired surrogates to
//! U+FFFD. The one known approximation is `strconv.Quote`'s printability
//! table for non-ASCII runes echoed in an error (unassigned code points).

use std::{collections::BTreeMap, time::SystemTime};

use ring::hmac;

/// The claims the gateway reads, as the Go `middleware.Claims` struct.
#[derive(Debug, Default, Clone, PartialEq, Eq)]
pub(crate) struct Claims {
    pub user_id: String,
    pub tenant_id: String,
    pub is_parent: bool,
    pub is_platform_admin: bool,
    pub platform_factor_version: i64,
    pub platform_pending: bool,
    exp: Option<i64>,
    nbf: Option<i64>,
}

#[derive(Debug, PartialEq, Eq)]
pub(crate) enum Failure {
    /// Library error text; the caller prefixes `Unauthorized: `.
    Rejected(String),
}

const ALGORITHMS: [&str; 14] = [
    "HS256", "HS384", "HS512", "RS256", "RS384", "RS512", "ES256", "ES384", "ES512", "PS256",
    "PS384", "PS512", "EdDSA", "none",
];

pub(crate) fn parse_with_fallback(
    token: &[u8],
    secret: &[u8],
    previous_secret: Option<&[u8]>,
    now: SystemTime,
) -> Result<Claims, Failure> {
    match parse(token, secret, now) {
        Err(Failure::Rejected(ref message))
            if message == "token signature is invalid: signature is invalid" =>
        {
            if let Some(prev) = previous_secret.filter(|p| !p.is_empty() && *p != secret) {
                parse(token, prev, now)
            } else {
                Err(Failure::Rejected(message.clone()))
            }
        }
        other => other,
    }
}

pub(crate) fn parse(token: &[u8], secret: &[u8], now: SystemTime) -> Result<Claims, Failure> {
    let reject = |message: String| Failure::Rejected(message);
    let parts = split(token).ok_or_else(|| {
        reject("token is malformed: token contains an invalid number of segments".into())
    })?;
    let header = decode_segment(parts[0]).map_err(|at| {
        reject(format!(
            "token is malformed: could not base64 decode header: illegal base64 data at input byte {at}"
        ))
    })?;
    let header = decode_header(&header).map_err(|e| {
        reject(format!(
            "token is malformed: could not JSON decode header: {e}"
        ))
    })?;
    let claims = decode_segment(parts[1]).map_err(|at| {
        reject(format!(
            "token is malformed: could not base64 decode claim: illegal base64 data at input byte {at}"
        ))
    })?;
    let claims = decode_claims(&claims).map_err(|e| {
        reject(format!(
            "token is malformed: could not JSON decode claim: {e}"
        ))
    })?;
    let algorithm = match header.as_ref().and_then(|h| h.get("alg")) {
        Some(Json::Str(alg, _)) if ALGORITHMS.contains(&alg.as_str()) => alg.clone(),
        Some(Json::Str(..)) => {
            return Err(reject(
                "token is unverifiable: signing method (alg) is unavailable".into(),
            ));
        }
        _ => {
            return Err(reject(
                "token is unverifiable: signing method (alg) is unspecified".into(),
            ));
        }
    };
    let signature = decode_segment(parts[2]).map_err(|at| {
        reject(format!(
            "token is malformed: could not base64 decode signature: illegal base64 data at input byte {at}"
        ))
    })?;
    let method = match algorithm.as_str() {
        "HS256" => hmac::HMAC_SHA256,
        "HS384" => hmac::HMAC_SHA384,
        "HS512" => hmac::HMAC_SHA512,
        _ => {
            return Err(reject(
                "token is unverifiable: error while executing keyfunc: unexpected signing method"
                    .into(),
            ));
        }
    };
    let signed = &token[..parts[0].len() + 1 + parts[1].len()];
    if hmac::verify(&hmac::Key::new(method, secret), signed, &signature).is_err() {
        return Err(reject(
            "token signature is invalid: signature is invalid".into(),
        ));
    }
    let claims = claims.unwrap_or_default();
    let now = now
        .duration_since(SystemTime::UNIX_EPOCH)
        .map_or(0, |d| d.as_nanos() as i128);
    let mut errors = Vec::new();
    // NumericDate keeps whole seconds: valid while now < exp, from nbf on.
    if claims
        .exp
        .is_some_and(|exp| now >= i128::from(exp) * 1_000_000_000)
    {
        errors.push("token is expired");
    }
    if claims
        .nbf
        .is_some_and(|nbf| now < i128::from(nbf) * 1_000_000_000)
    {
        errors.push("token is not valid yet");
    }
    if !errors.is_empty() {
        return Err(reject(format!(
            "token has invalid claims: {}",
            errors.join(", ")
        )));
    }
    Ok(claims)
}

fn split(token: &[u8]) -> Option<[&[u8]; 3]> {
    let mut parts = token.splitn(3, |&b| b == b'.');
    let header = parts.next()?;
    let claims = parts.next()?;
    let signature = parts.next()?;
    (!signature.contains(&b'.')).then_some([header, claims, signature])
}

/// Go `base64.RawURLEncoding.DecodeString` (non-strict). The error value is
/// the byte offset Go reports in `illegal base64 data at input byte N`.
fn decode_segment(src: &[u8]) -> Result<Vec<u8>, usize> {
    fn value(c: u8) -> Option<u8> {
        match c {
            b'A'..=b'Z' => Some(c - b'A'),
            b'a'..=b'z' => Some(c - b'a' + 26),
            b'0'..=b'9' => Some(c - b'0' + 52),
            b'-' => Some(62),
            b'_' => Some(63),
            _ => None,
        }
    }
    let mut out = Vec::with_capacity(src.len() * 3 / 4);
    let mut si = 0;
    loop {
        let mut quantum = [0_u8; 4];
        let mut len = 4;
        let mut j = 0;
        while j < 4 {
            if si == src.len() {
                match j {
                    0 => return Ok(out),
                    1 => return Err(si - j),
                    _ => {}
                }
                len = j;
                break;
            }
            let c = src[si];
            si += 1;
            match value(c) {
                Some(v) => quantum[j] = v,
                None if c == b'\n' || c == b'\r' => continue,
                None => return Err(si - 1),
            }
            j += 1;
        }
        let bits = u32::from(quantum[0]) << 18
            | u32::from(quantum[1]) << 12
            | u32::from(quantum[2]) << 6
            | u32::from(quantum[3]);
        let bytes = [(bits >> 16) as u8, (bits >> 8) as u8, bits as u8];
        out.extend_from_slice(&bytes[..len - 1]);
        if len < 4 {
            return Ok(out);
        }
    }
}

/// `json.Unmarshal` into `map[string]interface{}`; `None` is JSON `null`.
fn decode_header(bytes: &[u8]) -> Result<Option<BTreeMap<String, Json<'_>>>, String> {
    match parse_json(bytes)? {
        Json::Null => Ok(None),
        Json::Object(pairs) => {
            if let Some(lit) = pairs.iter().find_map(|(_, v)| out_of_range(v)) {
                return Err(format!(
                    "json: cannot unmarshal number {lit} into Go value of type float64"
                ));
            }
            Ok(Some(pairs.into_iter().collect()))
        }
        other => Err(format!(
            "json: cannot unmarshal {} into Go value of type map[string]interface {{}}",
            kind(&other)
        )),
    }
}

/// `json.Unmarshal` into `middleware.Claims`; `None` is JSON `null`.
fn decode_claims(bytes: &[u8]) -> Result<Option<Claims>, String> {
    match parse_json(bytes)? {
        Json::Null => Ok(None),
        Json::Object(pairs) => claims_from(pairs).map(Some),
        other => Err(format!(
            "json: cannot unmarshal {} into Go value of type middleware.Claims",
            kind(&other)
        )),
    }
}

/// `encoding/json` `checkValid`: the scanner state machine, reporting the
/// first invalid byte with Go's context wording. Go validates the whole
/// document before decoding, so a syntax error wins over any type error.
fn scan(bytes: &[u8]) -> Result<(), String> {
    #[derive(Clone, Copy, PartialEq)]
    enum Parse {
        ObjectKey,
        ObjectValue,
        ArrayValue,
    }
    #[derive(Clone, Copy, PartialEq)]
    enum Step {
        BeginValueOrEmpty,
        BeginValue,
        BeginStringOrEmpty,
        BeginString,
        EndValue,
        EndTop,
        InString,
        InStringEsc,
        EscU(u8),
        Neg,
        One,
        Zero,
        Dot,
        Dot0,
        E,
        ESign,
        E0,
        Lit(&'static [u8], u8, &'static str),
    }
    fn quote(c: u8) -> String {
        match c {
            b'\'' => r"'\''".into(),
            b'"' => r#"'"'"#.into(),
            b'\\' => r"'\\'".into(),
            0x07 => r"'\a'".into(),
            0x08 => r"'\b'".into(),
            0x0c => r"'\f'".into(),
            b'\n' => r"'\n'".into(),
            b'\r' => r"'\r'".into(),
            b'\t' => r"'\t'".into(),
            0x0b => r"'\v'".into(),
            0x20..=0x7e => format!("'{}'", c as char),
            // `string(c)` makes the rune U+0080..U+00FF; strconv.Quote keeps
            // printable Latin-1 and escapes the rest.
            0xa1..=0xff if c != 0xad => format!("'{}'", char::from(c)),
            0x80.. => format!(r"'\u{c:04x}'"),
            _ => format!(r"'\x{c:02x}'"),
        }
    }
    let space = |c: u8| matches!(c, b' ' | b'\t' | b'\r' | b'\n');
    let error = |c: u8, context: &str| {
        Err(if context.is_empty() {
            format!("invalid character {} ", quote(c))
        } else {
            format!("invalid character {} {context}", quote(c))
        })
    };
    let mut stack: Vec<Parse> = Vec::new();
    let mut step = Step::BeginValue;
    let mut i = 0;
    // `eof` feeds one trailing space, which ends a pending number.
    while i <= bytes.len() {
        let eof = i == bytes.len();
        let c = if eof { b' ' } else { bytes[i] };
        let mut current = step;
        // Several states hand the byte on to the next state (Go tail calls).
        loop {
            match current {
                Step::BeginValueOrEmpty if !space(c) && c == b']' => {
                    current = Step::EndValue;
                    continue;
                }
                Step::BeginValueOrEmpty | Step::BeginValue => {
                    if space(c) {
                        break;
                    }
                    step = match c {
                        b'{' | b'[' => {
                            if stack.len() >= 10_000 {
                                return error(c, "exceeded max depth");
                            }
                            if c == b'{' {
                                stack.push(Parse::ObjectKey);
                                Step::BeginStringOrEmpty
                            } else {
                                stack.push(Parse::ArrayValue);
                                Step::BeginValueOrEmpty
                            }
                        }
                        b'"' => Step::InString,
                        b'-' => Step::Neg,
                        b'0' => Step::Zero,
                        b'1'..=b'9' => Step::One,
                        b't' => Step::Lit(b"rue", 0, "true"),
                        b'f' => Step::Lit(b"alse", 0, "false"),
                        b'n' => Step::Lit(b"ull", 0, "null"),
                        _ => return error(c, "looking for beginning of value"),
                    };
                }
                Step::BeginStringOrEmpty if !space(c) && c == b'}' => {
                    if let Some(top) = stack.last_mut() {
                        *top = Parse::ObjectValue;
                    }
                    current = Step::EndValue;
                    continue;
                }
                Step::BeginStringOrEmpty | Step::BeginString => {
                    if space(c) {
                        break;
                    }
                    if c != b'"' {
                        return error(c, "looking for beginning of object key string");
                    }
                    step = Step::InString;
                }
                Step::EndValue => {
                    let Some(top) = stack.last().copied() else {
                        step = Step::EndTop;
                        current = Step::EndTop;
                        continue;
                    };
                    if space(c) {
                        step = Step::EndValue;
                        break;
                    }
                    let n = stack.len() - 1;
                    match (top, c) {
                        (Parse::ObjectKey, b':') => {
                            stack[n] = Parse::ObjectValue;
                            step = Step::BeginValue;
                        }
                        (Parse::ObjectKey, _) => return error(c, "after object key"),
                        (Parse::ObjectValue, b',') => {
                            stack[n] = Parse::ObjectKey;
                            step = Step::BeginString;
                        }
                        (Parse::ArrayValue, b',') => step = Step::BeginValue,
                        (Parse::ObjectValue, b'}') | (Parse::ArrayValue, b']') => {
                            stack.pop();
                            step = if stack.is_empty() {
                                Step::EndTop
                            } else {
                                Step::EndValue
                            };
                        }
                        (Parse::ObjectValue, _) => {
                            return error(c, "after object key:value pair");
                        }
                        (Parse::ArrayValue, _) => return error(c, "after array element"),
                    }
                }
                Step::EndTop => {
                    if !space(c) {
                        return error(c, "after top-level value");
                    }
                }
                Step::InString => match c {
                    b'"' => step = Step::EndValue,
                    b'\\' => step = Step::InStringEsc,
                    0..0x20 => return error(c, "in string literal"),
                    _ => {}
                },
                Step::InStringEsc => match c {
                    b'b' | b'f' | b'n' | b'r' | b't' | b'\\' | b'/' | b'"' => step = Step::InString,
                    b'u' => step = Step::EscU(0),
                    _ => return error(c, "in string escape code"),
                },
                Step::EscU(k) => {
                    if c.is_ascii_hexdigit() {
                        step = if k == 3 {
                            Step::InString
                        } else {
                            Step::EscU(k + 1)
                        };
                    } else {
                        return error(c, "in \\u hexadecimal character escape");
                    }
                }
                Step::Neg => match c {
                    b'0' => step = Step::Zero,
                    b'1'..=b'9' => step = Step::One,
                    _ => return error(c, "in numeric literal"),
                },
                Step::One if c.is_ascii_digit() => {}
                Step::One | Step::Zero => match c {
                    b'.' => step = Step::Dot,
                    b'e' | b'E' => step = Step::E,
                    _ => {
                        current = Step::EndValue;
                        continue;
                    }
                },
                Step::Dot => {
                    if c.is_ascii_digit() {
                        step = Step::Dot0;
                    } else {
                        return error(c, "after decimal point in numeric literal");
                    }
                }
                Step::Dot0 => match c {
                    b'0'..=b'9' => {}
                    b'e' | b'E' => step = Step::E,
                    _ => {
                        current = Step::EndValue;
                        continue;
                    }
                },
                Step::E if (c == b'+' || c == b'-') => step = Step::ESign,
                Step::E | Step::ESign => {
                    if c.is_ascii_digit() {
                        step = Step::E0;
                    } else {
                        return error(c, "in exponent of numeric literal");
                    }
                }
                Step::E0 if c.is_ascii_digit() => {}
                Step::E0 => {
                    current = Step::EndValue;
                    continue;
                }
                Step::Lit(rest, k, name) => {
                    if c == rest[k as usize] {
                        step = if k as usize + 1 == rest.len() {
                            Step::EndValue
                        } else {
                            Step::Lit(rest, k + 1, name)
                        };
                    } else {
                        return error(
                            c,
                            &format!(
                                "in literal {name} (expecting '{}')",
                                rest[k as usize] as char
                            ),
                        );
                    }
                }
            }
            break;
        }
        if eof {
            return if step == Step::EndTop {
                Ok(())
            } else {
                Err("unexpected end of JSON input".into())
            };
        }
        i += 1;
    }
    Ok(())
}

/// A JSON value already accepted by [`scan`]. Numbers keep their literal
/// text and strings keep their raw token, because Go echoes both in errors.
#[derive(Debug, Clone, PartialEq)]
enum Json<'a> {
    Null,
    Bool(bool),
    Number(&'a str),
    Str(String, &'a [u8]),
    Array(Vec<Json<'a>>),
    Object(Vec<(String, Json<'a>)>),
}

/// `checkValid` then decode; only valid documents reach the reader.
fn parse_json(bytes: &[u8]) -> Result<Json<'_>, String> {
    scan(bytes)?;
    Ok(Reader { b: bytes, i: 0 }.value())
}

struct Reader<'a> {
    b: &'a [u8],
    i: usize,
}

impl<'a> Reader<'a> {
    fn ws(&mut self) {
        while matches!(self.b.get(self.i), Some(b' ' | b'\t' | b'\r' | b'\n')) {
            self.i += 1;
        }
    }

    fn next(&mut self) -> u8 {
        self.ws();
        let c = self.b[self.i];
        self.i += 1;
        c
    }

    fn value(&mut self) -> Json<'a> {
        self.ws();
        let start = self.i;
        match self.next() {
            b'{' => {
                let mut pairs = Vec::new();
                self.ws();
                if self.b[self.i] == b'}' {
                    self.i += 1;
                    return Json::Object(pairs);
                }
                loop {
                    let Json::Str(key, _) = self.value() else {
                        unreachable!("scanner accepted a non-string key")
                    };
                    self.next(); // ':'
                    pairs.push((key, self.value()));
                    if self.next() == b'}' {
                        return Json::Object(pairs);
                    }
                }
            }
            b'[' => {
                let mut items = Vec::new();
                self.ws();
                if self.b[self.i] == b']' {
                    self.i += 1;
                    return Json::Array(items);
                }
                loop {
                    items.push(self.value());
                    if self.next() == b']' {
                        return Json::Array(items);
                    }
                }
            }
            b'"' => {
                while self.b[self.i] != b'"' {
                    self.i += if self.b[self.i] == b'\\' { 2 } else { 1 };
                }
                self.i += 1;
                let raw = &self.b[start..self.i];
                Json::Str(unquote(&raw[1..raw.len() - 1]), raw)
            }
            b't' => {
                self.i += 3;
                Json::Bool(true)
            }
            b'f' => {
                self.i += 4;
                Json::Bool(false)
            }
            b'n' => {
                self.i += 3;
                Json::Null
            }
            _ => {
                while matches!(
                    self.b.get(self.i),
                    Some(b'0'..=b'9' | b'-' | b'+' | b'.' | b'e' | b'E')
                ) {
                    self.i += 1;
                }
                // The scanner admits only ASCII number bytes here.
                Json::Number(std::str::from_utf8(&self.b[start..self.i]).unwrap_or_default())
            }
        }
    }
}

/// `utf8.DecodeRune`: one rune, or `None` for an invalid byte.
fn decode_rune(bytes: &[u8]) -> Option<(char, usize)> {
    let len = match bytes.first()? {
        0x00..=0x7f => 1,
        0xc2..=0xdf => 2,
        0xe0..=0xef => 3,
        0xf0..=0xf4 => 4,
        _ => return None,
    };
    let s = std::str::from_utf8(bytes.get(..len)?).ok()?;
    s.chars().next().map(|c| (c, len))
}

/// `encoding/json` `unquoteBytes` on a validated string body: invalid UTF-8
/// and unpaired surrogates become U+FFFD instead of failing.
fn unquote(s: &[u8]) -> String {
    fn hex4(s: &[u8]) -> Option<u32> {
        let digits = s.get(..4)?;
        u32::from_str_radix(std::str::from_utf8(digits).ok()?, 16).ok()
    }
    let mut out = String::with_capacity(s.len());
    let mut r = 0;
    while r < s.len() {
        if s[r] == b'\\' {
            let escape = s[r + 1];
            r += 2;
            match escape {
                b'b' => out.push('\u{8}'),
                b'f' => out.push('\u{c}'),
                b'n' => out.push('\n'),
                b'r' => out.push('\r'),
                b't' => out.push('\t'),
                b'u' => {
                    let rr = hex4(&s[r..]).unwrap_or(0xfffd);
                    r += 4;
                    let decoded = if (0xd800..0xdc00).contains(&rr) {
                        // A high surrogate pairs only with an escaped low one.
                        match (s.get(r..r + 2), s.get(r + 2..).and_then(hex4)) {
                            (Some(b"\\u"), Some(low)) if (0xdc00..0xe000).contains(&low) => {
                                r += 6;
                                char::from_u32(0x10000 + ((rr - 0xd800) << 10) + (low - 0xdc00))
                            }
                            _ => None,
                        }
                    } else {
                        char::from_u32(rr)
                    };
                    out.push(decoded.unwrap_or('\u{fffd}'));
                }
                other => out.push(char::from(other)),
            }
            continue;
        }
        match decode_rune(&s[r..]) {
            Some((c, size)) => {
                out.push(c);
                r += size;
            }
            None => {
                out.push('\u{fffd}');
                r += 1;
            }
        }
    }
    out
}

/// `strconv.Quote`, as `%q` prints a byte string.
fn go_quote(bytes: &[u8]) -> String {
    let mut out = String::from("\"");
    let mut i = 0;
    while i < bytes.len() {
        let Some((c, size)) = decode_rune(&bytes[i..]) else {
            out.push_str(&format!(r"\x{:02x}", bytes[i]));
            i += 1;
            continue;
        };
        i += size;
        match c {
            '"' => out.push_str(r#"\""#),
            '\\' => out.push_str(r"\\"),
            '\u{7}' => out.push_str(r"\a"),
            '\u{8}' => out.push_str(r"\b"),
            '\u{c}' => out.push_str(r"\f"),
            '\n' => out.push_str(r"\n"),
            '\r' => out.push_str(r"\r"),
            '\t' => out.push_str(r"\t"),
            '\u{b}' => out.push_str(r"\v"),
            ' '..='~' => out.push(c),
            '\0'..='\u{1f}' | '\u{7f}' => out.push_str(&format!(r"\x{:02x}", c as u32)),
            // unicode.IsPrint, approximated: Go additionally escapes
            // unassigned and private-use code points.
            c if !c.is_control() && !c.is_whitespace() && !is_format(c) => out.push(c),
            c if (c as u32) < 0x10000 => out.push_str(&format!(r"\u{:04x}", c as u32)),
            c => out.push_str(&format!(r"\U{:08x}", c as u32)),
        }
    }
    out.push('"');
    out
}

fn is_format(c: char) -> bool {
    matches!(c as u32, 0xad | 0x600..=0x605 | 0x61c | 0x6dd | 0x70f | 0x180e | 0x200b..=0x200f
        | 0x202a..=0x202e | 0x2060..=0x2064 | 0x2066..=0x206f | 0xfeff | 0xfff9..=0xfffb)
}

fn kind(value: &Json) -> &'static str {
    match value {
        Json::Null => "null",
        Json::Bool(_) => "bool",
        Json::Number(_) => "number",
        Json::Str(..) => "string",
        Json::Array(_) => "array",
        Json::Object(_) => "object",
    }
}

/// The first number literal, in document order, that `strconv.ParseFloat`
/// rejects when Go decodes into `interface{}` (`convertNumber`).
fn out_of_range(value: &Json<'_>) -> Option<String> {
    match value {
        Json::Number(lit) if !lit.parse::<f64>().is_ok_and(f64::is_finite) => {
            Some((*lit).to_owned())
        }
        Json::Array(items) => items.iter().find_map(out_of_range),
        Json::Object(pairs) => pairs.iter().find_map(|(_, v)| out_of_range(v)),
        _ => None,
    }
}

/// `json.Unmarshal` into the `middleware.Claims` struct, an object's fields.
fn claims_from(pairs: Vec<(String, Json<'_>)>) -> Result<Claims, String> {
    let mut claims = Claims::default();
    // Go keeps decoding after a type error and reports the first one; a
    // `json.Unmarshaler` field error stops decoding and wins.
    let mut saved: Option<String> = None;
    for (key, value) in pairs {
        let field = fold(&key);
        let type_error = |ty: &str, value: &str| {
            // Embedded `jwt.RegisteredClaims` fields carry its name in the path.
            let embedded = if matches!(field.as_str(), "iss" | "sub" | "jti" | "aud") {
                "RegisteredClaims."
            } else {
                ""
            };
            format!(
                "json: cannot unmarshal {value} into Go struct field Claims.{embedded}{field} of type {ty}"
            )
        };
        let error = match field.as_str() {
            "user_id" | "email" | "tenant_id" | "role_id" | "member_id" | "iss" | "sub" | "jti" => {
                match value {
                    Json::Null => None,
                    // The gateway reads two of these; the rest are only type-checked.
                    Json::Str(s, _) => {
                        match field.as_str() {
                            "user_id" => claims.user_id = s,
                            "tenant_id" => claims.tenant_id = s,
                            _ => {}
                        }
                        None
                    }
                    other => Some(type_error("string", kind(&other))),
                }
            }
            "is_parent" | "is_platform_admin" | "platform_pending" => match value {
                Json::Null => None,
                Json::Bool(set) => {
                    match field.as_str() {
                        "is_parent" => claims.is_parent = set,
                        "is_platform_admin" => claims.is_platform_admin = set,
                        _ => claims.platform_pending = set,
                    }
                    None
                }
                other => Some(type_error("bool", kind(&other))),
            },
            "platform_factor_version" => match value {
                Json::Null => None,
                Json::Number(lit) => match lit.parse::<i64>() {
                    Ok(v) => {
                        claims.platform_factor_version = v;
                        None
                    }
                    Err(_) => Some(type_error("int64", &format!("number {lit}"))),
                },
                other => Some(type_error("int64", kind(&other))),
            },
            "exp" | "nbf" | "iat" => {
                let date = numeric_date(&value)?;
                match field.as_str() {
                    "exp" => claims.exp = date,
                    "nbf" => claims.nbf = date,
                    _ => {}
                }
                None
            }
            // `ClaimStrings.UnmarshalJSON`: its inner decode error gains the
            // outer field context; a wrong shape is `ErrInvalidType`.
            "aud" => {
                if let Some(lit) = out_of_range(&value) {
                    return Err(type_error("float64", &format!("number {lit}")));
                }
                match value {
                    Json::Null | Json::Str(..) => None,
                    Json::Array(items) if items.iter().all(|i| matches!(i, Json::Str(..))) => None,
                    _ => return Err("invalid type for claim".into()),
                }
            }
            _ => None,
        };
        if let Some(error) = error {
            saved.get_or_insert(error);
        }
    }
    saved.map_or(Ok(claims), Err)
}

/// encoding/json folds keys with Unicode simple folding; these two code
/// points are the non-ASCII characters that fold onto ASCII letters.
fn fold(key: &str) -> String {
    key.chars()
        .map(|c| match c {
            '\u{17f}' => 's',
            '\u{212a}' => 'k',
            c => c.to_ascii_lowercase(),
        })
        .collect()
}

/// `jwt.NumericDate.UnmarshalJSON` followed by `Truncate(time.Second)`.
fn numeric_date(value: &Json<'_>) -> Result<Option<i64>, String> {
    let literal = match value {
        Json::Null => return Ok(None),
        Json::Number(lit) => (*lit).to_owned(),
        Json::Str(s, _) if valid_number(s) => s.clone(),
        Json::Str(_, raw) => {
            return Err(format!(
                "could not parse NumericData: json: invalid number literal, trying to unmarshal {} into Number",
                go_quote(raw)
            ));
        }
        other => {
            return Err(format!(
                "could not parse NumericData: json: cannot unmarshal {} into Go value of type json.Number",
                kind(other)
            ));
        }
    };
    let seconds = literal.parse::<f64>().unwrap_or(f64::NAN);
    if !seconds.is_finite() {
        return Err(format!(
            "could not convert json number value to float: strconv.ParseFloat: parsing {}: value out of range",
            go_quote(literal.as_bytes())
        ));
    }
    // math.Modf, then int64(round): amd64 yields MinInt64 when out of range.
    let whole = seconds.trunc();
    let secs = if (-9.223_372_036_854_776e18..9.223_372_036_854_776e18).contains(&whole) {
        whole as i64
    } else {
        i64::MIN
    };
    let nanos = ((seconds - whole) * 1e9) as i64;
    let total = i128::from(secs) * 1_000_000_000 + i128::from(nanos);
    Ok(Some(
        i64::try_from(total.div_euclid(1_000_000_000)).unwrap_or(i64::MIN),
    ))
}

/// encoding/json `isValidNumber`.
fn valid_number(s: &str) -> bool {
    let s = s.strip_prefix('-').unwrap_or(s).as_bytes();
    let digits = |s: &[u8]| s.iter().take_while(|b| b.is_ascii_digit()).count();
    let rest = match s.first() {
        Some(b'0') => &s[1..],
        Some(b'1'..=b'9') => &s[digits(s)..],
        _ => return false,
    };
    let rest = match rest.strip_prefix(b".") {
        Some(frac) if digits(frac) > 0 => &frac[digits(frac)..],
        Some(_) => return false,
        None => rest,
    };
    let rest = match rest.first() {
        Some(b'e' | b'E') => {
            let exp = &rest[1..];
            let exp = exp
                .strip_prefix(b"+")
                .or_else(|| exp.strip_prefix(b"-"))
                .unwrap_or(exp);
            if digits(exp) == 0 {
                return false;
            }
            &exp[digits(exp)..]
        }
        _ => rest,
    };
    rest.is_empty()
}

#[cfg(test)]
pub(crate) mod tests {
    use std::time::Duration;

    use super::*;

    const SECRET: &[u8] = b"gateway-fixture-secret";

    fn b64(bytes: &[u8]) -> String {
        const ALPHABET: &[u8] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";
        let mut out = String::new();
        for chunk in bytes.chunks(3) {
            let b = [
                chunk[0],
                *chunk.get(1).unwrap_or(&0),
                *chunk.get(2).unwrap_or(&0),
            ];
            let n = u32::from(b[0]) << 16 | u32::from(b[1]) << 8 | u32::from(b[2]);
            for i in 0..=chunk.len() {
                out.push(ALPHABET[(n >> (18 - 6 * i) & 63) as usize] as char);
            }
        }
        out
    }

    pub(crate) fn sign_with(header: &str, claims: &str, secret: &[u8]) -> String {
        let body = format!("{}.{}", b64(header.as_bytes()), b64(claims.as_bytes()));
        let tag = hmac::sign(&hmac::Key::new(hmac::HMAC_SHA256, secret), body.as_bytes());
        format!("{body}.{}", b64(tag.as_ref()))
    }

    pub(crate) fn sign(claims: &str) -> String {
        sign_with(r#"{"typ":"JWT","alg":"HS256"}"#, claims, SECRET)
    }

    fn at(secs: u64) -> SystemTime {
        SystemTime::UNIX_EPOCH + Duration::from_secs(secs)
    }

    fn check(token: &str, now: u64) -> Result<Claims, Failure> {
        parse(token.as_bytes(), SECRET, at(now))
    }

    fn rejected(token: &str, now: u64) -> String {
        match check(token, now) {
            Err(Failure::Rejected(message)) => message,
            other => panic!("expected rejection, got {other:?}"),
        }
    }

    #[test]
    fn decodes_claims_like_go() {
        let claims = check(
            &sign(
                r#"{"user_id":"u","USER_ID":"u2","Tenant_Id":"t","is_parent":true,
                    "platform_factor_version":2,"exp":200.9,"nbf":100,"iat":"5","aud":["a"],"x":{}}"#,
            ),
            150,
        )
        .unwrap();
        assert_eq!(claims.user_id, "u2");
        assert_eq!(claims.tenant_id, "t");
        assert!(claims.is_parent);
        assert_eq!(claims.platform_factor_version, 2);
        assert_eq!(claims.exp, Some(200));
        assert!(check(&sign(r#"{"user_id":"u","exp":200.9}"#), 199).is_ok());
    }

    #[test]
    fn time_claims_follow_numeric_date() {
        let token = sign(r#"{"exp":200,"nbf":100}"#);
        assert_eq!(
            rejected(&token, 200),
            "token has invalid claims: token is expired"
        );
        assert_eq!(
            rejected(&token, 99),
            "token has invalid claims: token is not valid yet"
        );
        assert_eq!(
            rejected(&sign(r#"{"exp":50,"nbf":100}"#), 75),
            "token has invalid claims: token is expired, token is not valid yet"
        );
        // Out of int64 range Go's conversion yields MinInt64: always expired.
        assert_eq!(
            rejected(&sign(r#"{"exp":1e30}"#), 1),
            "token has invalid claims: token is expired"
        );
        assert!(check(&sign(r#"{"exp":null,"iat":1e30}"#), 1).is_ok());
    }

    #[test]
    fn rejections_keep_go_error_text() {
        let good = sign(r#"{"user_id":"u"}"#);
        assert_eq!(
            rejected("a.b", 0),
            "token is malformed: token contains an invalid number of segments"
        );
        assert_eq!(
            rejected(&format!("{good}.x"), 0),
            "token is malformed: token contains an invalid number of segments"
        );
        assert_eq!(
            rejected("a=.b.c", 0),
            "token is malformed: could not base64 decode header: illegal base64 data at input byte 1"
        );
        assert_eq!(
            rejected("eyJ.b.c", 0),
            "token is malformed: could not JSON decode header: unexpected end of JSON input"
        );
        assert_eq!(
            rejected(
                &sign_with(
                    r#"{"alg":"HS256"}"#,
                    r#"{"exp":"1e400","user_id":"u"}"#,
                    SECRET
                ),
                0
            ),
            "token is malformed: could not JSON decode claim: could not convert json number value to float: strconv.ParseFloat: parsing \"1e400\": value out of range"
        );
        assert_eq!(
            rejected(
                &sign_with(r#"{"alg":"HS256"}"#, r#"{"user_id":1}"#, SECRET),
                0
            ),
            "token is malformed: could not JSON decode claim: json: cannot unmarshal number into Go struct field Claims.user_id of type string"
        );
        assert_eq!(
            rejected(&sign_with(r#"{"alg":"HS256"}"#, "[]", SECRET), 0),
            "token is malformed: could not JSON decode claim: json: cannot unmarshal array into Go value of type middleware.Claims"
        );
        assert_eq!(
            rejected(
                &sign_with(r#"{"alg":"HS256"}"#, r#"{"exp":true}"#, SECRET),
                0
            ),
            "token is malformed: could not JSON decode claim: could not parse NumericData: json: cannot unmarshal bool into Go value of type json.Number"
        );
        assert_eq!(
            rejected(
                &sign_with(r#"{"alg":"HS256"}"#, r#"{"aud":[1]}"#, SECRET),
                0
            ),
            "token is malformed: could not JSON decode claim: invalid type for claim"
        );
        assert_eq!(
            rejected(&sign_with(r#"{"typ":"JWT"}"#, "{}", SECRET), 0),
            "token is unverifiable: signing method (alg) is unspecified"
        );
        assert_eq!(
            rejected(&sign_with(r#"{"alg":"HS1"}"#, "{}", SECRET), 0),
            "token is unverifiable: signing method (alg) is unavailable"
        );
        assert_eq!(
            rejected(&sign_with(r#"{"alg":"none"}"#, "{}", SECRET), 0),
            "token is unverifiable: error while executing keyfunc: unexpected signing method"
        );
        assert_eq!(
            rejected(&sign_with(r#"{"alg":"HS256"}"#, "{}", b"other"), 0),
            "token signature is invalid: signature is invalid"
        );
        // Go leaves the claims at their zero value for a signed `null`.
        assert_eq!(
            check(&sign_with(r#"{"alg":"HS256"}"#, "null", SECRET), 0),
            Ok(Claims::default())
        );
    }

    #[test]
    fn base64_matches_go_raw_url_decoding() {
        assert_eq!(decode_segment(b"").unwrap(), b"");
        assert_eq!(decode_segment(b"YWI").unwrap(), b"ab");
        // Non-strict: non-zero trailing bits are accepted.
        assert_eq!(decode_segment(b"YWJ").unwrap(), b"ab");
        assert_eq!(decode_segment(b"YWJjZ"), Err(4));
        assert_eq!(decode_segment(b"YW+j"), Err(2));
        assert_eq!(decode_segment(b"YWI="), Err(3));
    }

    #[test]
    fn json_errors_follow_encoding_json() {
        let claim = |raw: &str| {
            rejected(&sign_with(r#"{"alg":"HS256"}"#, raw, SECRET), 0)
                .trim_start_matches("token is malformed: could not JSON decode claim: ")
                .to_owned()
        };
        assert_eq!(
            claim(r#"{"a":1,}"#),
            "invalid character '}' looking for beginning of object key string"
        );
        assert_eq!(
            claim(r#"{"a" 1}"#),
            "invalid character '1' after object key"
        );
        assert_eq!(
            claim(r#"[1 2]"#),
            "invalid character '2' after array element"
        );
        assert_eq!(
            claim(r#"{"a":nul}"#),
            "invalid character '}' in literal null (expecting 'l')"
        );
        assert_eq!(
            claim(r#"{"a":"\x"}"#),
            "invalid character 'x' in string escape code"
        );
        assert_eq!(
            claim("{\"a\":\"\u{1}\"}"),
            r"invalid character '\x01' in string literal"
        );
        assert_eq!(
            claim(r#"{"a":1}x"#),
            "invalid character 'x' after top-level value"
        );
        assert_eq!(claim(r#"{"a":"#), "unexpected end of JSON input");
        assert_eq!(
            claim(r#"{"sub":1}"#),
            "json: cannot unmarshal number into Go struct field Claims.RegisteredClaims.sub of type string"
        );
        assert_eq!(
            claim(r#"{"exp":1e999}"#),
            "could not convert json number value to float: strconv.ParseFloat: parsing \"1e999\": value out of range"
        );
        // Go coerces an unpaired surrogate instead of rejecting the token.
        let ok = check(&sign(r#"{"user_id":"\ud800x"}"#), 0).unwrap();
        assert_eq!(ok.user_id, "\u{fffd}x");
    }

    #[test]
    fn number_literals_follow_encoding_json() {
        for ok in ["0", "-1", "1.5", "1e9", "1E+2", "-0.0e-1"] {
            assert!(valid_number(ok), "{ok}");
        }
        for bad in ["", "-", "01", "1.", ".1", "1e", "+1", "1x", "0x1"] {
            assert!(!valid_number(bad), "{bad}");
        }
    }

    #[test]
    fn dual_key_verification_supports_rotation_window() {
        let old_secret = b"old-signing-secret";
        let valid_old = sign_with(
            r#"{"typ":"JWT","alg":"HS256"}"#,
            r#"{"user_id":"u1","exp":200}"#,
            old_secret,
        );
        let valid_new = sign(r#"{"user_id":"u2","exp":200}"#);
        let unknown = sign_with(
            r#"{"typ":"JWT","alg":"HS256"}"#,
            r#"{"user_id":"u3","exp":200}"#,
            b"unknown-secret",
        );

        assert_eq!(
            parse_with_fallback(valid_new.as_bytes(), SECRET, Some(old_secret), at(100))
                .unwrap()
                .user_id,
            "u2"
        );
        assert_eq!(
            parse_with_fallback(valid_old.as_bytes(), SECRET, Some(old_secret), at(100))
                .unwrap()
                .user_id,
            "u1"
        );
        assert_eq!(
            parse_with_fallback(valid_old.as_bytes(), SECRET, None, at(100)),
            Err(Failure::Rejected(
                "token signature is invalid: signature is invalid".into()
            ))
        );
        assert_eq!(
            parse_with_fallback(unknown.as_bytes(), SECRET, Some(old_secret), at(100)),
            Err(Failure::Rejected(
                "token signature is invalid: signature is invalid".into()
            ))
        );
        // Expired tokens signed with the previous secret remain rejected.
        assert_eq!(
            parse_with_fallback(valid_old.as_bytes(), SECRET, Some(old_secret), at(250)),
            Err(Failure::Rejected(
                "token has invalid claims: token is expired".into()
            ))
        );
    }

    #[test]
    fn accepts_optional_sid_claim_from_identity() {
        let ok = check(
            &sign(
                r#"{"user_id":"11111111-1111-4111-8111-111111111111","sid":"22222222-2222-4222-8222-222222222222","is_parent":true}"#,
            ),
            0,
        )
        .unwrap();
        assert_eq!(ok.user_id, "11111111-1111-4111-8111-111111111111");
        assert!(ok.is_parent);
    }
}
