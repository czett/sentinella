use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::io::{self, Read};
use std::path::{Path, PathBuf};
use std::time::Duration;

use serde::{Deserialize, Serialize};

pub const MAX_ACCESSORIES: usize = 149;
pub const MIN_BRIDGE_AID: u64 = 2;
pub const MAX_BRIDGE_AID: u64 = 150;
pub const DEFAULT_PORT: u16 = 32000;
pub const DEFAULT_BRIDGE_NAME: &str = "Sentinella";
pub const DEFAULT_REGA_URL: &str = "http://127.0.0.1:8181/rega.exe";
pub const DEFAULT_POLL_MS: u64 = 3000;
pub const DEFAULT_DEBOUNCE_MS: u64 = 400;
pub const BRIDGE_CATEGORY_ID: u64 = 2;
pub const IP_PAIRING_FLAG: u64 = 2;

#[derive(Debug, Clone)]
pub struct RuntimeArgs {
    pub addon_dir: PathBuf,
    pub state_dir: PathBuf,
    pub run_dir: PathBuf,
    pub rega_url: String,
    pub port: u16,
    pub bridge_name: String,
    pub poll_interval: Duration,
    pub debounce_delay: Duration,
    pub print_setup: bool,
}

impl RuntimeArgs {
    pub fn from_env_and_cli() -> Result<Self, String> {
        let addon_dir = env_path("SENTINELLA_ADDON_DIR", "/usr/local/addons/sentinella");
        let mut args = Self {
            state_dir: env_path_or(
                "SENTINELLA_HAP_STATE_DIR",
                addon_dir.join("state").join("hap"),
            ),
            run_dir: env_path("SENTINELLA_HAP_RUN_DIR", "/tmp/sentinella-hap"),
            addon_dir,
            rega_url: std::env::var("CCU_REGA_URL")
                .unwrap_or_else(|_| DEFAULT_REGA_URL.to_string()),
            port: std::env::var("SENTINELLA_HAP_PORT")
                .ok()
                .and_then(|v| v.parse().ok())
                .filter(|&p| p > 0)
                .unwrap_or(DEFAULT_PORT),
            bridge_name: std::env::var("SENTINELLA_HAP_NAME")
                .ok()
                .map(|s| sanitize_name(&s, DEFAULT_BRIDGE_NAME))
                .unwrap_or_else(|| DEFAULT_BRIDGE_NAME.to_string()),
            poll_interval: Duration::from_millis(
                std::env::var("SENTINELLA_HAP_POLL_MS")
                    .ok()
                    .and_then(|v| v.parse().ok())
                    .filter(|&ms| (500..=60_000).contains(&ms))
                    .unwrap_or(DEFAULT_POLL_MS),
            ),
            debounce_delay: Duration::from_millis(
                std::env::var("SENTINELLA_HAP_DEBOUNCE_MS")
                    .ok()
                    .and_then(|v| v.parse().ok())
                    .filter(|&ms| (100..=2000).contains(&ms))
                    .unwrap_or(DEFAULT_DEBOUNCE_MS),
            ),
            print_setup: false,
        };

        let mut it = std::env::args().skip(1);
        while let Some(flag) = it.next() {
            match flag.as_str() {
                "--addon-dir" => {
                    args.addon_dir = PathBuf::from(next_arg(&mut it, "--addon-dir")?);
                }
                "--state-dir" => {
                    args.state_dir = PathBuf::from(next_arg(&mut it, "--state-dir")?);
                }
                "--run-dir" => {
                    args.run_dir = PathBuf::from(next_arg(&mut it, "--run-dir")?);
                }
                "--rega-url" => {
                    args.rega_url = next_arg(&mut it, "--rega-url")?;
                }
                "--port" => {
                    let p: u16 = next_arg(&mut it, "--port")?
                        .parse()
                        .map_err(|_| "invalid --port value".to_string())?;
                    if p == 0 {
                        return Err("--port must be > 0".to_string());
                    }
                    args.port = p;
                }
                "--bridge-name" => {
                    let raw = next_arg(&mut it, "--bridge-name")?;
                    args.bridge_name = sanitize_name(&raw, DEFAULT_BRIDGE_NAME);
                }
                "--poll-ms" => {
                    let ms: u64 = next_arg(&mut it, "--poll-ms")?
                        .parse()
                        .map_err(|_| "invalid --poll-ms value".to_string())?;
                    args.poll_interval = Duration::from_millis(ms.clamp(500, 60_000));
                }
                "--debounce-ms" => {
                    let ms: u64 = next_arg(&mut it, "--debounce-ms")?
                        .parse()
                        .map_err(|_| "invalid --debounce-ms value".to_string())?;
                    args.debounce_delay = Duration::from_millis(ms.clamp(100, 2000));
                }
                "--print-setup" => {
                    args.print_setup = true;
                }
                "--help" | "-h" => {
                    return Err(
                        "Usage: sentinella-hap [--addon-dir DIR] [--state-dir DIR] [--run-dir DIR] [--rega-url URL] [--port PORT] [--bridge-name NAME] [--poll-ms MS] [--debounce-ms MS] [--print-setup]"
                            .to_string(),
                    );
                }
                other => {
                    return Err(format!("unknown argument: {other}"));
                }
            }
        }
        Ok(args)
    }

    pub fn whitelist_path(&self) -> PathBuf {
        self.state_dir.join("whitelist.json")
    }

    pub fn aid_map_path(&self) -> PathBuf {
        self.state_dir.join("aid_map.json")
    }

    pub fn plugin_card_path(&self) -> PathBuf {
        self.addon_dir.join("state").join("plugins").join("homekit.json")
    }
}

fn env_path(key: &str, default: &str) -> PathBuf {
    std::env::var(key)
        .ok()
        .filter(|s| !s.is_empty())
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from(default))
}

fn env_path_or(key: &str, default: PathBuf) -> PathBuf {
    std::env::var(key)
        .ok()
        .filter(|s| !s.is_empty())
        .map(PathBuf::from)
        .unwrap_or(default)
}

fn next_arg(it: &mut impl Iterator<Item = String>, flag: &str) -> Result<String, String> {
    it.next().ok_or_else(|| format!("missing value for {flag}"))
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum ChannelKind {
    Contact,
    Cover,
    Light,
    Outlet,
}

impl ChannelKind {
    pub fn as_str(&self) -> &'static str {
        match self {
            ChannelKind::Contact => "contact",
            ChannelKind::Cover => "cover",
            ChannelKind::Light => "light",
            ChannelKind::Outlet => "outlet",
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ChannelEntry {
    pub address: String,
    #[serde(default)]
    pub name: String,
    pub kind: ChannelKind,
    #[serde(default)]
    pub dimmable: bool,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct Whitelist {
    #[serde(default = "default_wl_version")]
    pub version: u32,
    #[serde(default)]
    pub channels: Vec<ChannelEntry>,
}

fn default_wl_version() -> u32 {
    1
}

/// Strictly validates a Homematic RF channel address:
/// `(BidCos-RF|HmIP-RF).<serial>:<ch>` where serial is `[A-Za-z0-9_-]{1,32}`
/// and channel is `[0-9]{1,3}`. Defends against ReGa script injection.
pub fn is_valid_channel_address(addr: &str) -> bool {
    let rest = if let Some(r) = addr.strip_prefix("BidCos-RF.") {
        r
    } else if let Some(r) = addr.strip_prefix("HmIP-RF.") {
        r
    } else {
        return false;
    };
    let (serial, ch) = match rest.split_once(':') {
        Some(pair) => pair,
        None => return false,
    };
    if serial.is_empty() || serial.len() > 32 {
        return false;
    }
    if !serial
        .bytes()
        .all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-')
    {
        return false;
    }
    if ch.is_empty() || ch.len() > 3 {
        return false;
    }
    ch.bytes().all(|b| b.is_ascii_digit())
}

pub fn sanitize_name(raw: &str, fallback: &str) -> String {
    let cleaned: String = raw
        .chars()
        .filter(|c| !c.is_control() && *c != '"' && *c != '\\')
        .collect::<String>()
        .trim()
        .chars()
        .take(64)
        .collect();
    if cleaned.is_empty() {
        fallback.to_string()
    } else {
        cleaned
    }
}

pub fn load_whitelist(path: &Path) -> Vec<ChannelEntry> {
    let Ok(meta) = fs::symlink_metadata(path) else {
        return Vec::new();
    };
    if meta.file_type().is_symlink() || !meta.is_file() {
        log::warn!("refusing non-regular whitelist path: {}", path.display());
        return Vec::new();
    }
    let Ok(bytes) = fs::read(path) else {
        return Vec::new();
    };
    let Ok(parsed) = serde_json::from_slice::<Whitelist>(&bytes) else {
        log::warn!("failed to parse whitelist JSON: {}", path.display());
        return Vec::new();
    };

    let mut seen = BTreeSet::new();
    let mut out = Vec::new();
    for mut ch in parsed.channels {
        if !is_valid_channel_address(&ch.address) {
            log::warn!("skipping invalid channel address: {}", ch.address);
            continue;
        }
        if !seen.insert(ch.address.clone()) {
            continue;
        }
        ch.name = sanitize_name(&ch.name, &ch.address);
        if ch.kind != ChannelKind::Light {
            ch.dimmable = false;
        }
        out.push(ch);
        if out.len() >= MAX_ACCESSORIES {
            break;
        }
    }
    out
}

/// Stable `address -> aid` mapping persisted in `state/hap/aid_map.json`.
/// Never reassigns an existing channel's `aid` when other channels are added,
/// removed, or reordered, preserving Apple Home rooms, scenes, and automations.
#[derive(Debug, Clone, Default, Serialize, Deserialize, PartialEq, Eq)]
pub struct AidMap {
    #[serde(default)]
    pub map: BTreeMap<String, u64>,
}

impl AidMap {
    pub fn load(path: &Path) -> Self {
        let Ok(meta) = fs::symlink_metadata(path) else {
            return Self::default();
        };
        if meta.file_type().is_symlink() || !meta.is_file() {
            return Self::default();
        }
        fs::read(path)
            .ok()
            .and_then(|b| serde_json::from_slice::<Self>(&b).ok())
            .unwrap_or_default()
    }

    /// Assigns stable AIDs in `2..=150` for all channels. Returns `true` if any
    /// new mapping was created (indicating `aid_map.json` must be persisted).
    pub fn ensure_aids(&mut self, channels: &[ChannelEntry]) -> (Vec<(u64, ChannelEntry)>, bool) {
        let mut changed = false;
        let mut used: BTreeSet<u64> = self
            .map
            .values()
            .copied()
            .filter(|aid| (MIN_BRIDGE_AID..=MAX_BRIDGE_AID).contains(aid))
            .collect();

        let mut assigned = Vec::with_capacity(channels.len());
        for ch in channels {
            let aid = if let Some(&existing) = self.map.get(&ch.address) {
                if (MIN_BRIDGE_AID..=MAX_BRIDGE_AID).contains(&existing) {
                    existing
                } else {
                    match first_free_aid(&used) {
                        Some(next) => {
                            used.insert(next);
                            self.map.insert(ch.address.clone(), next);
                            changed = true;
                            next
                        }
                        None => continue,
                    }
                }
            } else {
                match first_free_aid(&used) {
                    Some(next) => {
                        used.insert(next);
                        self.map.insert(ch.address.clone(), next);
                        changed = true;
                        next
                    }
                    None => continue,
                }
            };
            assigned.push((aid, ch.clone()));
        }
        (assigned, changed)
    }
}

fn first_free_aid(used: &BTreeSet<u64>) -> Option<u64> {
    (MIN_BRIDGE_AID..=MAX_BRIDGE_AID).find(|aid| !used.contains(aid))
}

/// Computes a deterministic schema fingerprint over the active bridged
/// accessories. Used to decide whether `c#` (configuration number) must be
/// incremented on reload or restart.
pub fn compute_schema_fingerprint(assigned: &[(u64, ChannelEntry)]) -> u64 {
    let mut items: Vec<String> = assigned
        .iter()
        .map(|(aid, ch)| {
            format!(
                "{}|{}|{}|{}|{}",
                aid,
                ch.address,
                ch.kind.as_str(),
                if ch.dimmable { 1 } else { 0 },
                ch.name
            )
        })
        .collect();
    items.sort();
    // FNV-1a 64-bit: stable across Rust versions and platforms (unlike DefaultHasher).
    let mut hash: u64 = 0xcbf29ce484222325;
    for item in items {
        for b in item.bytes() {
            hash ^= u64::from(b);
            hash = hash.wrapping_mul(0x100000001b3);
        }
        hash ^= u64::from(b'\n');
        hash = hash.wrapping_mul(0x100000001b3);
    }
    hash
}

/// Reads cryptographically random bytes from `/dev/urandom` without adding an
/// extra RNG crate dependency.
pub fn os_random_bytes(buf: &mut [u8]) -> io::Result<()> {
    let mut f = fs::File::open("/dev/urandom")?;
    f.read_exact(buf)
}

const INVALID_PINS: [[u8; 8]; 12] = [
    [1, 2, 3, 4, 5, 6, 7, 8],
    [8, 7, 6, 5, 4, 3, 2, 1],
    [0, 0, 0, 0, 0, 0, 0, 0],
    [1, 1, 1, 1, 1, 1, 1, 1],
    [2, 2, 2, 2, 2, 2, 2, 2],
    [3, 3, 3, 3, 3, 3, 3, 3],
    [4, 4, 4, 4, 4, 4, 4, 4],
    [5, 5, 5, 5, 5, 5, 5, 5],
    [6, 6, 6, 6, 6, 6, 6, 6],
    [7, 7, 7, 7, 7, 7, 7, 7],
    [8, 8, 8, 8, 8, 8, 8, 8],
    [9, 9, 9, 9, 9, 9, 9, 9],
];

pub fn generate_random_pin() -> [u8; 8] {
    let mut raw = [0u8; 8];
    loop {
        if os_random_bytes(&mut raw).is_err() {
            // Deterministic non-trivial fallback only if /dev/urandom is unavailable.
            return [4, 7, 2, 9, 1, 5, 8, 3];
        }
        let mut digits = [0u8; 8];
        for (i, b) in raw.iter().enumerate() {
            digits[i] = b % 10;
        }
        if !INVALID_PINS.contains(&digits) {
            return digits;
        }
    }
}

pub fn format_pin(digits: [u8; 8]) -> String {
    format!(
        "{}{}{}-{}{}-{}{}{}",
        digits[0], digits[1], digits[2], digits[3], digits[4], digits[5], digits[6], digits[7]
    )
}

pub fn generate_setup_id() -> String {
    const ALPHABET: &[u8] = b"0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ";
    let mut raw = [0u8; 4];
    if os_random_bytes(&mut raw).is_err() {
        return "SNTL".to_string();
    }
    raw.iter()
        .map(|b| ALPHABET[(*b as usize) % ALPHABET.len()] as char)
        .collect()
}

/// Computes an Apple HomeKit `X-HM://` setup URI (Bridge category `ci = 2`,
/// IP pairing flag `2`).
pub fn compute_setup_uri(pin_digits: [u8; 8], setup_id: &str) -> String {
    let mut pin_num: u64 = 0;
    for d in pin_digits {
        pin_num = pin_num * 10 + u64::from(d);
    }
    let payload: u64 = (BRIDGE_CATEGORY_ID << 31) | (IP_PAIRING_FLAG << 27) | pin_num;

    const BASE36: &[u8] = b"0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ";
    let mut chars = [b'0'; 9];
    let mut val = payload;
    for i in (0..9).rev() {
        chars[i] = BASE36[(val % 36) as usize];
        val /= 36;
    }
    let encoded = std::str::from_utf8(&chars).unwrap_or("000000000");
    let sid: String = setup_id
        .chars()
        .filter(|c| c.is_ascii_alphanumeric())
        .map(|c| c.to_ascii_uppercase())
        .take(4)
        .collect();
    let sid = if sid.len() == 4 { sid } else { "SNTL".to_string() };
    format!("X-HM://{encoded}{sid}")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn channel_validation_blocks_injection() {
        assert!(is_valid_channel_address("BidCos-RF.KEQ0123456:1"));
        assert!(is_valid_channel_address("HmIP-RF.0001D8A990ABCD:12"));
        assert!(!is_valid_channel_address("BidCos-RF.KEQ123:1\");WriteLine(\"pwn"));
        assert!(!is_valid_channel_address("VirtualDevices.INT0000001:1"));
        assert!(!is_valid_channel_address("HmIP-RF../etc/passwd:1"));
        assert!(!is_valid_channel_address("BidCos-RF.KEQ123"));
        assert!(!is_valid_channel_address("BidCos-RF.:1"));
        assert!(!is_valid_channel_address("BidCos-RF.KEQ123:1234"));
    }

    #[test]
    fn aid_map_is_stable_across_reorders_and_removals() {
        let mut map = AidMap::default();
        let a = ChannelEntry {
            address: "HmIP-RF.AAA:1".into(),
            name: "Fenster Bad".into(),
            kind: ChannelKind::Contact,
            dimmable: false,
        };
        let b = ChannelEntry {
            address: "HmIP-RF.BBB:1".into(),
            name: "Rollo Galerie".into(),
            kind: ChannelKind::Cover,
            dimmable: false,
        };
        let (first, changed1) = map.ensure_aids(&[a.clone(), b.clone()]);
        assert!(changed1);
        assert_eq!(first[0].0, 2);
        assert_eq!(first[1].0, 3);

        // Reorder and drop `a`: `b` keeps aid=3!
        let (second, changed2) = map.ensure_aids(std::slice::from_ref(&b));
        assert!(!changed2);
        assert_eq!(second[0].0, 3);

        // Re-add `a`: keeps aid=2!
        let (third, changed3) = map.ensure_aids(&[b, a]);
        assert!(!changed3);
        assert_eq!(third[0].0, 3);
        assert_eq!(third[1].0, 2);
    }

    #[test]
    fn setup_uri_has_valid_hm_format() {
        let uri = compute_setup_uri([1, 1, 1, 2, 2, 3, 3, 3], "ABCD");
        assert!(uri.starts_with("X-HM://"));
        assert_eq!(uri.len(), 7 + 9 + 4);
        assert!(uri.ends_with("ABCD"));
        assert_eq!(format_pin([1, 1, 1, 2, 2, 3, 3, 3]), "111-22-333");
    }

    #[test]
    fn schema_fingerprint_ignores_order() {
        let a = (
            2,
            ChannelEntry {
                address: "HmIP-RF.AAA:1".into(),
                name: "A".into(),
                kind: ChannelKind::Contact,
                dimmable: false,
            },
        );
        let b = (
            3,
            ChannelEntry {
                address: "HmIP-RF.BBB:1".into(),
                name: "B".into(),
                kind: ChannelKind::Light,
                dimmable: true,
            },
        );
        assert_eq!(
            compute_schema_fingerprint(&[a.clone(), b.clone()]),
            compute_schema_fingerprint(&[b, a])
        );
    }
}
