use ed25519_dalek::Keypair as Ed25519Keypair;
//use eui48::MacAddress;
use macaddr::MacAddr6 as MacAddress;
use rand::{rngs::OsRng, Rng};
use serde::{Deserialize, Serialize};
use std::net::IpAddr;

use crate::{accessory::AccessoryCategory, BonjourFeatureFlag, BonjourStatusFlag, Pin};

/// The `Config` struct is used to store configuration options for the HomeKit Accessory Server.
///
/// # Examples
///
/// ```
/// use hap::{accessory::AccessoryCategory, Config, MacAddress, Pin};
///
/// let config = Config {
///     pin: Pin::new([1, 1, 1, 2, 2, 3, 3, 3]).unwrap(),
///     name: "Acme Lightbulb".into(),
///     device_id: MacAddress::from([10, 20, 30, 40, 50, 60]),
///     category: AccessoryCategory::Lightbulb,
///     ..Default::default()
/// };
/// ```
#[derive(Debug, Serialize, Deserialize)]
pub struct Config {
    /// Socket IP address to serve on. Defaults to the IP of the system's first non-loopback network interface.
    pub host: IpAddr,
    /// Port to serve on. Defaults to `32000`.
    pub port: u16,
    /// 8 digit pin used for pairing. Defaults to `11122333`.
    ///
    /// The following pins are considered too easy and are therefore not allowed:
    /// - `12345678`
    /// - `87654321`
    /// - `00000000`
    /// - `11111111`
    /// - `22222222`
    /// - `33333333`
    /// - `44444444`
    /// - `55555555`
    /// - `66666666`
    /// - `77777777`
    /// - `88888888`
    /// - `99999999`
    pub pin: Pin,
    /// Model name of the accessory. E.g. "Acme Lightbulb".
    pub name: String,
    /// Device ID of the accessory. Generated randomly if not specified. This value is also used as the accessory's
    /// Pairing Identifier. Must be a unique random number generated at every factory reset and must persist across
    /// reboots.
    pub device_id: MacAddress, // Bonjour: id
    ///
    pub device_ed25519_keypair: Ed25519Keypair,
    /// Current configuration number. Is updated when an accessory, service, or characteristic is added or removed on
    /// the accessory server. Accessories must increment the config number after a firmware update.
    pub configuration_number: u64, // Bonjour: c#
    /// Current state number. This must have a value of `1`.
    pub state_number: u8, // Bonjour: s#
    /// Accessory category. Indicates the category that best describes the primary function of the accessory.
    pub category: AccessoryCategory, // Bonjour: ci
    /// Protocol version string `<major>.<minor>` (e.g. `"1.0"`). Defaults to `"1.0"` Required if value is not `"1.0"`.
    pub protocol_version: String, // Bonjour: pv
    /// Bonjour Status Flag. Defaults to `StatusFlag::NotPaired` and is changed to `StatusFlag::Zero` after a
    /// successful pairing.
    pub status_flag: BonjourStatusFlag, // Bonjour: sf
    /// Bonjour Feature Flag. Currently only used to indicate MFi compliance.
    pub feature_flag: BonjourFeatureFlag, // Bonjour: ff
    /// Optional maximum number of paired controllers.
    pub max_peers: Option<usize>,
}

impl Config {
    /// Redetermines the `host` field to the IP of the system's first non-loopback network interface.
    pub fn redetermine_local_ip(&mut self) {
        self.host = get_local_ip();
    }

    /// Derives mDNS TXT records from the `Config`.
    pub(crate) fn txt_records(&self) -> Vec<String> {
        let mut records = vec![
            format!("c#={}", self.configuration_number),
            format!("ff={}", self.feature_flag as u8),
            format!("id={}", self.device_id.to_string()),
            format!("md={}", self.name),
            format!("pv={}", self.protocol_version),
            format!("s#={}", self.state_number),
            format!("sf={}", self.status_flag as u8),
            format!("ci={}", self.category as u8),
        ];
        if let Ok(setup_id) = std::env::var("SENTINELLA_HAP_SETUP_ID") {
            let sid = setup_id.trim().to_ascii_uppercase();
            if sid.len() == 4 && sid.bytes().all(|b| b.is_ascii_alphanumeric()) {
                records.push(format!("sh={}", compute_setup_hash(&sid, &self.device_id.to_string())));
            }
        }
        records
    }
}

fn compute_setup_hash(setup_id: &str, device_id: &str) -> String {
    use sha2::{Digest, Sha512};
    let mut hasher = Sha512::new();
    hasher.update(setup_id.as_bytes());
    hasher.update(device_id.as_bytes());
    let digest = hasher.finalize();
    base64_encode_4(&[digest[0], digest[1], digest[2], digest[3]])
}

fn base64_encode_4(bytes: &[u8; 4]) -> String {
    const T: &[u8] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let b0 = bytes[0] as usize;
    let b1 = bytes[1] as usize;
    let b2 = bytes[2] as usize;
    let b3 = bytes[3] as usize;
    let out = [
        T[b0 >> 2],
        T[((b0 & 0x03) << 4) | (b1 >> 4)],
        T[((b1 & 0x0f) << 2) | (b2 >> 6)],
        T[b2 & 0x3f],
        T[b3 >> 2],
        T[(b3 & 0x03) << 4],
        b'=',
        b'=',
    ];
    String::from_utf8(out.to_vec()).unwrap_or_default()
}

impl Default for Config {
    fn default() -> Config {
        Config {
            host: get_local_ip(),
            port: 32000,
            pin: Pin::new([1, 1, 1, 2, 2, 3, 3, 3]).unwrap(),
            name: "Accessory".into(),
            device_id: generate_random_mac_address(),
            device_ed25519_keypair: generate_ed25519_keypair(),
            configuration_number: 1,
            state_number: 1,
            category: AccessoryCategory::Other,
            protocol_version: "1.0".into(),
            status_flag: BonjourStatusFlag::NotPaired,
            feature_flag: BonjourFeatureFlag::Zero,
            max_peers: None,
        }
    }
}

/// Generates a random MAC address.
fn generate_random_mac_address() -> MacAddress {
    let mut csprng = OsRng {};
    let eui = csprng.gen::<[u8; 6]>();
    MacAddress::from(eui)
}

/// Generates an Ed25519 keypair.
fn generate_ed25519_keypair() -> Ed25519Keypair {
    let mut csprng = OsRng {};
    Ed25519Keypair::generate(&mut csprng)
}

/// Returns the IP of the system's preferred non-loopback, non-VPN LAN IPv4 interface or defaults to `127.0.0.1`.
fn get_local_ip() -> IpAddr {
    if let Ok(override_ip) = std::env::var("SENTINELLA_HAP_HOST") {
        if let Ok(ip) = override_ip.trim().parse::<IpAddr>() {
            return ip;
        }
    }
    let Ok(ifaces) = if_addrs::get_if_addrs() else {
        return "127.0.0.1".parse().unwrap();
    };
    let is_virtual = |name: &str| {
        name.starts_with("tun")
            || name.starts_with("tap")
            || name.starts_with("ppp")
            || name.starts_with("wg")
            || name.starts_with("docker")
            || name.starts_with("br-")
            || name.starts_with("veth")
            || name.starts_with("tailscale")
    };
    for iface in &ifaces {
        if !iface.is_loopback() && !is_virtual(&iface.name) && iface.ip().is_ipv4() {
            return iface.ip();
        }
    }
    for iface in &ifaces {
        if !iface.is_loopback() && !is_virtual(&iface.name) {
            return iface.ip();
        }
    }
    "127.0.0.1".parse().unwrap()
}
