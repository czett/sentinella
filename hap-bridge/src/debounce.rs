use std::collections::HashMap;
use std::time::{Duration, Instant};

use tokio::sync::mpsc;

use crate::rega::{build_write_script, RegaEndpoint, WriteValue};

#[derive(Debug, Clone)]
pub struct WriteCommand {
    pub address: String,
    pub value: WriteValue,
}

/// Coalesces rapid per-channel write commands (e.g. HomeKit WindowCovering or
/// Lightbulb slider drags) within `delay` (default 400 ms) so only the final
/// target value triggers a Homematic RF transmission.
pub async fn run_debounce_loop(
    mut rx: mpsc::UnboundedReceiver<WriteCommand>,
    endpoint: RegaEndpoint,
    delay: Duration,
) {
    let mut pending: HashMap<String, (WriteValue, Instant)> = HashMap::new();
    let mut tick = tokio::time::interval(Duration::from_millis(50));
    tick.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);

    loop {
        tokio::select! {
            cmd = rx.recv() => {
                match cmd {
                    Some(c) => {
                        pending.insert(c.address, (c.value, Instant::now() + delay));
                    }
                    None => {
                        // Flush remaining pending commands before exiting.
                        for (addr, (val, _)) in pending.drain() {
                            dispatch_write(&endpoint, &addr, &val).await;
                        }
                        break;
                    }
                }
            }
            _ = tick.tick() => {
                if pending.is_empty() {
                    continue;
                }
                let now = Instant::now();
                let due: Vec<String> = pending
                    .iter()
                    .filter(|(_, (_, deadline))| *deadline <= now)
                    .map(|(k, _)| k.clone())
                    .collect();
                for addr in due {
                    if let Some((val, _)) = pending.remove(&addr) {
                        dispatch_write(&endpoint, &addr, &val).await;
                    }
                }
            }
        }
    }
}

async fn dispatch_write(endpoint: &RegaEndpoint, address: &str, value: &WriteValue) {
    let script = match build_write_script(address, value) {
        Ok(s) => s,
        Err(e) => {
            log::warn!("write rejected: {e}");
            return;
        }
    };
    if let Err(e) = endpoint.post_script(&script).await {
        log::warn!("ReGa write failed for {address}: {e}");
    } else {
        log::debug!("ReGa write sent for {address}");
    }
}
