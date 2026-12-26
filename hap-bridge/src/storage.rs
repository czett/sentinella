use std::fs;
use std::io::{self, Write};
use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;

use async_trait::async_trait;
use hap::pairing::Pairing;
use hap::storage::Storage;
use hap::{Config, Error, Result};
use serde::{Deserialize, Serialize};
use uuid::Uuid;

use crate::config::{generate_setup_id, AidMap};

/// Writes bytes atomically to `path` (`tmp` + `sync_all` + `rename`) with the
/// requested UNIX mode, **skipping the flash write entirely** if the existing
/// regular file already contains identical bytes.
pub fn atomic_write_if_changed(path: &Path, data: &[u8], mode: u32) -> io::Result<bool> {
    if let Some(parent) = path.parent() {
        if !parent.exists() {
            fs::create_dir_all(parent)?;
        }
    }
    if let Ok(meta) = fs::symlink_metadata(path) {
        if meta.file_type().is_symlink() {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                format!("refusing to overwrite symlink: {}", path.display()),
            ));
        }
        if meta.is_file() {
            if let Ok(existing) = fs::read(path) {
                if existing == data {
                    return Ok(false);
                }
            }
        }
    }

    let tmp_name = format!(
        ".{}.tmp.{}",
        path.file_name().and_then(|n| n.to_str()).unwrap_or("state"),
        std::process::id()
    );
    let tmp_path = path.with_file_name(tmp_name);

    let mut file = fs::File::create(&tmp_path)?;
    file.set_permissions(fs::Permissions::from_mode(mode))?;
    file.write_all(data)?;
    file.sync_all()?;
    drop(file);

    if let Err(e) = fs::rename(&tmp_path, path) {
        let _ = fs::remove_file(&tmp_path);
        return Err(e);
    }
    Ok(true)
}

pub fn ensure_private_dir(path: &Path) -> io::Result<()> {
    if !path.exists() {
        fs::create_dir_all(path)?;
    }
    let meta = fs::symlink_metadata(path)?;
    if meta.file_type().is_symlink() || !meta.is_dir() {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            format!("refusing non-directory path: {}", path.display()),
        ));
    }
    fs::set_permissions(path, fs::Permissions::from_mode(0o700))?;
    Ok(())
}

#[derive(Serialize, Deserialize)]
struct PersistedConfig {
    #[serde(flatten)]
    hap_config: Config,
    #[serde(default)]
    setup_id: String,
    #[serde(default)]
    schema_fingerprint: u64,
}

#[derive(Clone)]
pub struct SentinellaStorage {
    state_dir: PathBuf,
    pairings_dir: PathBuf,
    setup_id: String,
    schema_fingerprint: u64,
    pairing_dirty: Arc<AtomicBool>,
}

impl SentinellaStorage {
    pub fn open(state_dir: &Path, pairing_dirty: Arc<AtomicBool>) -> io::Result<Self> {
        let pairings_dir = state_dir.join("pairings");
        ensure_private_dir(state_dir)?;
        ensure_private_dir(&pairings_dir)?;

        let mut setup_id = generate_setup_id();
        let mut schema_fingerprint = 0u64;
        let cfg_path = state_dir.join("config.json");
        if let Ok(meta) = fs::symlink_metadata(&cfg_path) {
            if !meta.file_type().is_symlink() && meta.is_file() {
                if let Ok(bytes) = fs::read(&cfg_path) {
                    if let Ok(pc) = serde_json::from_slice::<PersistedConfig>(&bytes) {
                        if pc.setup_id.len() == 4 {
                            setup_id = pc.setup_id;
                        }
                        schema_fingerprint = pc.schema_fingerprint;
                    }
                }
            }
        }

        Ok(Self {
            state_dir: state_dir.to_path_buf(),
            pairings_dir,
            setup_id,
            schema_fingerprint,
            pairing_dirty,
        })
    }

    pub fn setup_id(&self) -> &str {
        &self.setup_id
    }

    pub fn schema_fingerprint(&self) -> u64 {
        self.schema_fingerprint
    }

    pub fn set_schema_fingerprint(&mut self, fp: u64) {
        self.schema_fingerprint = fp;
    }

    pub fn save_aid_map(&self, aid_map: &AidMap) -> io::Result<bool> {
        let bytes = serde_json::to_vec_pretty(aid_map)
            .map_err(|e| io::Error::new(io::ErrorKind::InvalidData, e))?;
        atomic_write_if_changed(&self.state_dir.join("aid_map.json"), &bytes, 0o600)
    }

    fn config_path(&self) -> PathBuf {
        self.state_dir.join("config.json")
    }

    fn aid_cache_path(&self) -> PathBuf {
        self.state_dir.join("aid_cache.json")
    }

    fn pairing_path(&self, id: &Uuid) -> PathBuf {
        self.pairings_dir.join(format!("{id}.json"))
    }

    fn bytes_path(&self, key: &str) -> Result<PathBuf> {
        if key.is_empty()
            || key.len() > 64
            || !key
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-')
        {
            return Err(Error::from(io::Error::new(
                io::ErrorKind::InvalidInput,
                "invalid storage key",
            )));
        }
        Ok(self.state_dir.join(format!("kv_{key}.bin")))
    }

    fn read_regular_file(path: &Path) -> Result<Vec<u8>> {
        let meta = fs::symlink_metadata(path).map_err(Error::from)?;
        if meta.file_type().is_symlink() || !meta.is_file() {
            return Err(Error::from(io::Error::new(
                io::ErrorKind::InvalidInput,
                "refusing symlink or non-regular file",
            )));
        }
        fs::read(path).map_err(Error::from)
    }
}

#[async_trait]
impl Storage for SentinellaStorage {
    async fn load_config(&self) -> Result<Config> {
        let bytes = Self::read_regular_file(&self.config_path())?;
        let pc: PersistedConfig = serde_json::from_slice(&bytes)
            .map_err(|e| Error::from(io::Error::new(io::ErrorKind::InvalidData, e)))?;
        Ok(pc.hap_config)
    }

    async fn save_config(&mut self, config: &Config) -> Result<()> {
        // Clone via serde JSON round-trip (Config does not implement Clone in edgelink-hap).
        let raw_cfg = serde_json::to_value(config)
            .map_err(|e| Error::from(io::Error::new(io::ErrorKind::InvalidData, e)))?;
        let mut obj = match raw_cfg {
            serde_json::Value::Object(m) => m,
            _ => {
                return Err(Error::from(io::Error::new(
                    io::ErrorKind::InvalidData,
                    "unexpected config representation",
                )));
            }
        };
        obj.insert(
            "setup_id".to_string(),
            serde_json::Value::String(self.setup_id.clone()),
        );
        obj.insert(
            "schema_fingerprint".to_string(),
            serde_json::Value::Number(self.schema_fingerprint.into()),
        );
        let bytes = serde_json::to_vec(&obj)
            .map_err(|e| Error::from(io::Error::new(io::ErrorKind::InvalidData, e)))?;
        atomic_write_if_changed(&self.config_path(), &bytes, 0o600).map_err(Error::from)?;
        Ok(())
    }

    async fn delete_config(&mut self) -> Result<()> {
        let p = self.config_path();
        if p.exists() {
            fs::remove_file(p).map_err(Error::from)?;
        }
        Ok(())
    }

    async fn load_aid_cache(&self) -> Result<Vec<u64>> {
        let bytes = Self::read_regular_file(&self.aid_cache_path())?;
        serde_json::from_slice(&bytes)
            .map_err(|e| Error::from(io::Error::new(io::ErrorKind::InvalidData, e)))
    }

    async fn save_aid_cache(&mut self, aid_cache: &[u64]) -> Result<()> {
        let bytes = serde_json::to_vec(aid_cache)
            .map_err(|e| Error::from(io::Error::new(io::ErrorKind::InvalidData, e)))?;
        atomic_write_if_changed(&self.aid_cache_path(), &bytes, 0o600).map_err(Error::from)?;
        Ok(())
    }

    async fn delete_aid_cache(&mut self) -> Result<()> {
        let p = self.aid_cache_path();
        if p.exists() {
            fs::remove_file(p).map_err(Error::from)?;
        }
        Ok(())
    }

    async fn load_pairing(&self, id: &Uuid) -> Result<Pairing> {
        let bytes = Self::read_regular_file(&self.pairing_path(id))?;
        let pairing = Pairing::from_bytes(&bytes)?;
        Ok(pairing)
    }

    async fn save_pairing(&mut self, pairing: &Pairing) -> Result<()> {
        let bytes = pairing.as_bytes()?;
        atomic_write_if_changed(&self.pairing_path(&pairing.id), &bytes, 0o600)
            .map_err(Error::from)?;
        self.pairing_dirty.store(true, Ordering::Release);
        Ok(())
    }

    async fn delete_pairing(&mut self, id: &Uuid) -> Result<()> {
        let p = self.pairing_path(id);
        if p.exists() {
            fs::remove_file(p).map_err(Error::from)?;
            self.pairing_dirty.store(true, Ordering::Release);
        }
        Ok(())
    }

    async fn list_pairings(&self) -> Result<Vec<Pairing>> {
        let mut out = Vec::new();
        let entries = fs::read_dir(&self.pairings_dir).map_err(Error::from)?;
        for entry in entries.flatten() {
            let p = entry.path();
            if p.extension().and_then(|e| e.to_str()) != Some("json") {
                continue;
            }
            if let Ok(bytes) = Self::read_regular_file(&p) {
                if let Ok(pairing) = Pairing::from_bytes(&bytes) {
                    out.push(pairing);
                }
            }
        }
        Ok(out)
    }

    async fn count_pairings(&self) -> Result<usize> {
        let mut count = 0usize;
        let Ok(entries) = fs::read_dir(&self.pairings_dir) else {
            return Ok(0);
        };
        for entry in entries.flatten() {
            let p = entry.path();
            if p.extension().and_then(|e| e.to_str()) != Some("json") {
                continue;
            }
            if let Ok(meta) = fs::symlink_metadata(&p) {
                if !meta.file_type().is_symlink() && meta.is_file() {
                    count += 1;
                }
            }
        }
        Ok(count)
    }

    async fn load_bytes(&self, key: &str) -> Result<Vec<u8>> {
        Self::read_regular_file(&self.bytes_path(key)?)
    }

    async fn save_bytes(&mut self, key: &str, value: &[u8]) -> Result<()> {
        atomic_write_if_changed(&self.bytes_path(key)?, value, 0o600).map_err(Error::from)?;
        Ok(())
    }

    async fn delete_bytes(&mut self, key: &str) -> Result<()> {
        let p = self.bytes_path(key)?;
        if p.exists() {
            fs::remove_file(p).map_err(Error::from)?;
        }
        Ok(())
    }
}
