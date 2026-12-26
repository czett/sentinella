use std::path::Path;
use std::time::{SystemTime, UNIX_EPOCH};

use serde::Serialize;

use crate::config::MAX_ACCESSORIES;
use crate::storage::{atomic_write_if_changed, ensure_private_dir};

#[derive(Debug, Clone, Serialize)]
pub struct RuntimeStatus {
    pub running: bool,
    pub state: String,
    pub paired: bool,
    pub pairings_count: usize,
    pub exported: usize,
    pub max_accessories: usize,
    pub configuration_number: u64,
    pub port: u16,
    pub bridge_name: String,
    pub setup_code: String,
    pub setup_id: String,
    pub setup_uri: String,
    pub last_error: String,
    pub updated_epoch: u64,
}

pub struct StatusSnapshot {
    pub running: bool,
    pub pairings_count: usize,
    pub exported: usize,
    pub configuration_number: u64,
    pub port: u16,
    pub bridge_name: String,
    pub setup_code: String,
    pub setup_id: String,
    pub setup_uri: String,
    pub last_error: String,
}

impl RuntimeStatus {
    pub fn build(snap: StatusSnapshot) -> Self {
        let paired = snap.pairings_count > 0;
        let state = if !snap.running {
            "STOPPED"
        } else if paired {
            "PAIRED"
        } else {
            "READY"
        }
        .to_string();

        let updated_epoch = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_secs())
            .unwrap_or(0);

        Self {
            running: snap.running,
            state,
            paired,
            pairings_count: snap.pairings_count,
            exported: snap.exported,
            max_accessories: MAX_ACCESSORIES,
            configuration_number: snap.configuration_number,
            port: snap.port,
            bridge_name: snap.bridge_name,
            setup_code: snap.setup_code,
            setup_id: snap.setup_id,
            setup_uri: snap.setup_uri,
            last_error: snap.last_error,
            updated_epoch,
        }
    }
}

/// Writes live runtime metadata to tmpfs (`/tmp/sentinella-hap/status.json`,
/// mode `600`). Never contains Ed25519 keys or controller pairing LTPKs.
pub fn write_run_status(run_dir: &Path, status: &RuntimeStatus) {
    if let Err(e) = ensure_private_dir(run_dir) {
        log::warn!("cannot prepare run dir {}: {e}", run_dir.display());
        return;
    }
    let Ok(bytes) = serde_json::to_vec(status) else {
        return;
    };
    if let Err(e) = atomic_write_if_changed(&run_dir.join("status.json"), &bytes, 0o600) {
        log::warn!("cannot write runtime status: {e}");
    }
}

/// Writes the optional `state/plugins/homekit.json` dashboard stat card
/// (mode `644`, non-symlink, valid RFC 8259 JSON <= 64 KiB) **only when
/// state, exported count, or configuration number actually changed**.
pub fn write_plugin_card_if_changed(card_path: &Path, status: &RuntimeStatus, last_sig: &mut String) {
    let color = match status.state.as_str() {
        "PAIRED" => "green",
        "READY" => "blue",
        _ => "neutral",
    };
    let sig = format!(
        "{}|{}|{}",
        status.state, status.exported, status.configuration_number
    );
    if *last_sig == sig {
        return;
    }
    let card = serde_json::json!({
        "id": "homekit",
        "layout": "stat",
        "title": "HOMEKIT BRIDGE",
        "status_badge": status.state,
        "status_color": color,
        "timestamp": status.updated_epoch.to_string(),
        "primary": {
            "value": status.exported.to_string(),
            "unit": format!("/ {}", status.max_accessories),
            "label": "ACCESSORIES"
        },
        "secondary_metrics": [
            { "label": "STATUS", "value": status.state },
            { "label": "CONFIG", "value": format!("c#{}", status.configuration_number) }
        ]
    });
    let Ok(mut bytes) = serde_json::to_vec(&card) else {
        return;
    };
    bytes.push(b'\n');
    if atomic_write_if_changed(card_path, &bytes, 0o644).is_ok() {
        *last_sig = sig;
    }
}
