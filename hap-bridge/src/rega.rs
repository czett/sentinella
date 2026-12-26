use std::collections::HashMap;
use std::time::Duration;

use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpStream;
use tokio::time::timeout;

use crate::config::{is_valid_channel_address, ChannelEntry, ChannelKind};

const CONNECT_TIMEOUT: Duration = Duration::from_secs(3);
const IO_TIMEOUT: Duration = Duration::from_secs(5);
const MAX_RESPONSE_BYTES: usize = 512 * 1024;

#[derive(Debug, Clone)]
pub struct RegaEndpoint {
    host: String,
    port: u16,
    path: String,
}

impl RegaEndpoint {
    /// Parses a local ReGaHSS HTTP URL (e.g. `http://127.0.0.1:8181/rega.exe`).
    pub fn parse(url: &str) -> Result<Self, String> {
        let rest = url
            .strip_prefix("http://")
            .ok_or_else(|| "ReGa URL must start with http://".to_string())?;
        let (host_port, path) = match rest.split_once('/') {
            Some((hp, p)) => (hp, format!("/{p}")),
            None => (rest, "/rega.exe".to_string()),
        };
        let (host, port_str) = match host_port.rsplit_once(':') {
            Some((h, p)) => (h.to_string(), p),
            None => (host_port.to_string(), "8181"),
        };
        if host.is_empty() {
            return Err("empty ReGa host".to_string());
        }
        let port: u16 = port_str
            .parse()
            .map_err(|_| "invalid ReGa port".to_string())?;
        Ok(Self { host, port, path })
    }

    pub async fn post_script(&self, script: &str) -> Result<String, String> {
        let addr = format!("{}:{}", self.host, self.port);
        let mut stream = timeout(CONNECT_TIMEOUT, TcpStream::connect(&addr))
            .await
            .map_err(|_| "ReGa connect timeout".to_string())?
            .map_err(|e| format!("ReGa connect error: {e}"))?;

        let body = script.as_bytes();
        let req = format!(
            "POST {} HTTP/1.1\r\nHost: {}:{}\r\nContent-Type: application/x-www-form-urlencoded\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
            self.path,
            self.host,
            self.port,
            body.len()
        );

        timeout(IO_TIMEOUT, async {
            stream.write_all(req.as_bytes()).await?;
            stream.write_all(body).await?;
            stream.flush().await
        })
        .await
        .map_err(|_| "ReGa write timeout".to_string())?
        .map_err(|e| format!("ReGa write error: {e}"))?;

        let mut raw = Vec::with_capacity(4096);
        let mut chunk = [0u8; 4096];
        loop {
            let n = timeout(IO_TIMEOUT, stream.read(&mut chunk))
                .await
                .map_err(|_| "ReGa read timeout".to_string())?
                .map_err(|e| format!("ReGa read error: {e}"))?;
            if n == 0 {
                break;
            }
            if raw.len() + n > MAX_RESPONSE_BYTES {
                return Err("ReGa response exceeded size limit".to_string());
            }
            raw.extend_from_slice(&chunk[..n]);
        }

        decode_http_response(&raw)
    }
}

fn decode_http_response(raw: &[u8]) -> Result<String, String> {
    let sep = raw
        .windows(4)
        .position(|w| w == b"\r\n\r\n")
        .ok_or_else(|| "malformed HTTP response".to_string())?;
    let headers = String::from_utf8_lossy(&raw[..sep]);
    let status_line = headers.lines().next().unwrap_or("");
    if !status_line.contains(" 200 ") && !status_line.ends_with(" 200") {
        return Err(format!("ReGa returned non-200 status: {status_line}"));
    }
    let body = &raw[sep + 4..];
    let is_chunked = headers
        .lines()
        .any(|l| l.to_ascii_lowercase().starts_with("transfer-encoding:") && l.to_ascii_lowercase().contains("chunked"));

    let decoded = if is_chunked {
        decode_chunked(body)?
    } else {
        body.to_vec()
    };
    Ok(String::from_utf8_lossy(&decoded).into_owned())
}

fn decode_chunked(mut data: &[u8]) -> Result<Vec<u8>, String> {
    let mut out = Vec::with_capacity(data.len());
    loop {
        let crlf = data
            .windows(2)
            .position(|w| w == b"\r\n")
            .ok_or_else(|| "truncated chunk header".to_string())?;
        let size_line = String::from_utf8_lossy(&data[..crlf]);
        let hex_part = size_line.split(';').next().unwrap_or("").trim();
        let size = usize::from_str_radix(hex_part, 16)
            .map_err(|_| "invalid chunk size".to_string())?;
        data = &data[crlf + 2..];
        if size == 0 {
            break;
        }
        if data.len() < size {
            return Err("truncated chunk body".to_string());
        }
        out.extend_from_slice(&data[..size]);
        data = &data[size..];
        if data.starts_with(b"\r\n") {
            data = &data[2..];
        }
    }
    Ok(out)
}

#[derive(Debug, Clone, Default)]
pub struct ChannelReading {
    pub state: Option<bool>,
    pub level: Option<f64>,
    pub working: Option<bool>,
    pub low_battery: Option<bool>,
}

/// Builds a batch ReGa script to read all whitelisted channels in one local
/// HTTP call (0% RF duty cycle). Every address is strictly re-validated.
pub fn build_batch_read_script(channels: &[ChannelEntry]) -> String {
    let mut script = String::with_capacity(channels.len() * 384);
    for (idx, ch) in channels.iter().enumerate() {
        if !is_valid_channel_address(&ch.address) {
            continue;
        }
        let (iface, addr) = match ch.address.split_once('.') {
            Some(pair) => pair,
            None => continue,
        };
        let serial = addr.split(':').next().unwrap_or("");
        let dp = match ch.kind {
            ChannelKind::Cover => "LEVEL",
            ChannelKind::Light if ch.dimmable => "LEVEL",
            _ => "STATE",
        };
        script.push_str(&format!(
            "var dpV{idx}=dom.GetObject(\"{iface}.{addr}.{dp}\");\
             var dpW{idx}=dom.GetObject(\"{iface}.{addr}.WORKING\");\
             var dpB{idx}=dom.GetObject(\"{iface}.{serial}:0.LOWBAT\");\
             var v{idx}=\"MISSING\";\
             var w{idx}=\"0\";\
             var b{idx}=\"0\";\
             if(dpV{idx}){{v{idx}=dpV{idx}.Value();}}\
             if(dpW{idx}){{w{idx}=dpW{idx}.Value();}}\
             if(dpB{idx}){{b{idx}=dpB{idx}.Value();}}\
             WriteLine(\"HAP|{iface}.{addr}|{dp}|\"#v{idx}#\"|\"#b{idx}#\"|\"#w{idx});\n"
        ));
    }
    script
}

pub fn parse_batch_read_response(resp: &str) -> HashMap<String, ChannelReading> {
    let mut map = HashMap::new();
    for line in resp.lines() {
        let line = line.trim_end_matches('\r');
        let Some(rest) = line.strip_prefix("HAP|") else {
            continue;
        };
        let mut parts = rest.splitn(5, '|');
        let Some(addr) = parts.next() else { continue };
        let Some(dp) = parts.next() else { continue };
        let Some(val) = parts.next() else { continue };
        let lowbat_raw = parts.next().unwrap_or("0");
        let working_raw = parts.next().unwrap_or("0");

        if !is_valid_channel_address(addr) || val == "MISSING" {
            continue;
        }
        let val_lc = val.trim().to_ascii_lowercase();
        let low_battery = match lowbat_raw.trim().to_ascii_lowercase().as_str() {
            "true" | "1" => Some(true),
            "false" | "0" => Some(false),
            _ => None,
        };
        let working = match working_raw.trim().to_ascii_lowercase().as_str() {
            "true" | "1" => Some(true),
            "false" | "0" => Some(false),
            _ => None,
        };

        let reading = if dp == "LEVEL" {
            let level = val_lc.parse::<f64>().ok().map(|v| v.clamp(0.0, 1.0));
            ChannelReading {
                state: level.map(|l| l > 0.0),
                level,
                working,
                low_battery,
            }
        } else {
            let st = match val_lc.as_str() {
                "true" | "1" | "open" | "offen" => Some(true),
                "false" | "0" | "closed" | "zu" | "" | "null" => Some(false),
                _ => None,
            };
            ChannelReading {
                state: st,
                level: None,
                working,
                low_battery,
            }
        };
        map.insert(addr.to_string(), reading);
    }
    map
}

#[derive(Debug, Clone)]
pub enum WriteValue {
    Bool(bool),
    Level(f64),
}

/// Builds a strictly validated single-channel ReGa write script.
pub fn build_write_script(address: &str, value: &WriteValue) -> Result<String, String> {
    if !is_valid_channel_address(address) {
        return Err(format!("rejected invalid channel address: {address}"));
    }
    match value {
        WriteValue::Bool(on) => {
            let lit = if *on { "true" } else { "false" };
            Ok(format!(
                "var dp=dom.GetObject(\"{address}.STATE\");if(dp){{dp.State({lit});WriteLine(\"OK\");}}else{{WriteLine(\"MISSING\");}}\n"
            ))
        }
        WriteValue::Level(lvl) => {
            if !lvl.is_finite() {
                return Err("level must be finite".to_string());
            }
            let clamped = lvl.clamp(0.0, 1.0);
            Ok(format!(
                "var dp=dom.GetObject(\"{address}.LEVEL\");if(dp){{dp.State({clamped:.3});WriteLine(\"OK\");}}else{{WriteLine(\"MISSING\");}}\n"
            ))
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn write_script_blocks_injection() {
        let bad = "HmIP-RF.0001:1\");system.Exec(\"id\");//";
        assert!(build_write_script(bad, &WriteValue::Bool(true)).is_err());
        let ok = build_write_script("HmIP-RF.0001ABC:1", &WriteValue::Level(1.5)).unwrap();
        assert!(ok.contains("dp.State(1.000)"));
        assert!(ok.contains("HmIP-RF.0001ABC:1.LEVEL"));
    }

    #[test]
    fn parses_chunked_http_response() {
        let raw = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n1b\r\nHAP|HmIP-RF.A:1|STATE|1|0|1\r\n0\r\n\r\n";
        let text = decode_http_response(raw).unwrap();
        let parsed = parse_batch_read_response(&text);
        assert_eq!(parsed.get("HmIP-RF.A:1").and_then(|r| r.state), Some(true));
        assert_eq!(
            parsed.get("HmIP-RF.A:1").and_then(|r| r.low_battery),
            Some(false)
        );
        assert_eq!(
            parsed.get("HmIP-RF.A:1").and_then(|r| r.working),
            Some(true)
        );
    }

    #[test]
    fn batch_read_skips_invalid_addresses() {
        let entries = vec![
            ChannelEntry {
                address: "BidCos-RF.KEQ0001:1".into(),
                name: "Rollo".into(),
                kind: ChannelKind::Cover,
                dimmable: false,
            },
            ChannelEntry {
                address: "BAD;DROP".into(),
                name: "Evil".into(),
                kind: ChannelKind::Outlet,
                dimmable: false,
            },
        ];
        let script = build_batch_read_script(&entries);
        assert!(script.contains("BidCos-RF.KEQ0001:1.LEVEL"));
        assert!(!script.contains("BAD;DROP"));
    }
}
