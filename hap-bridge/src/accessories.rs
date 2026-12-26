use std::collections::HashMap;
use std::sync::atomic::{AtomicBool, AtomicU64, AtomicU8, Ordering};
use std::sync::Arc;
use std::time::{SystemTime, UNIX_EPOCH};

use hap::accessory::contact_sensor::ContactSensorAccessory;
use hap::accessory::lightbulb::LightbulbAccessory;
use hap::accessory::outlet::OutletAccessory;
use hap::accessory::window_covering::WindowCoveringAccessory;
use hap::accessory::AccessoryInformation;
use hap::characteristic::{CharacteristicCallbacks, HapCharacteristic};
use hap::pointer;
use hap::server::{IpServer, Server};
use hap::Result;
use tokio::sync::mpsc;

use crate::config::{ChannelEntry, ChannelKind};
use crate::debounce::WriteCommand;
use crate::rega::{ChannelReading, WriteValue};

/// After a HomeKit WindowCovering command, keep TargetPosition pinned while the
/// motor reports `WORKING=true` or during this grace window (ms) so the blind
/// has time to start moving before poll sync resumes.
const COVER_CMD_GRACE_MS: u64 = 5000;
const TARGET_UNSET: u8 = 255;

fn now_epoch_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis() as u64)
        .unwrap_or(0)
}

/// RAII guard that suppresses `on_update` callbacks while polled CCU3 state is
/// pushed into HAP characteristics, preventing write-back feedback loops.
struct PollGuard(Arc<AtomicBool>);

impl PollGuard {
    fn enter(flag: &Arc<AtomicBool>) -> Self {
        flag.store(true, Ordering::Release);
        Self(flag.clone())
    }
}

impl Drop for PollGuard {
    fn drop(&mut self) {
        self.0.store(false, Ordering::Release);
    }
}

pub enum BoundAccessory {
    Contact {
        pointer: pointer::Accessory,
        last_open: Option<bool>,
        last_lowbat: Option<bool>,
    },
    Cover {
        pointer: pointer::Accessory,
        applying_poll: Arc<AtomicBool>,
        last_target_cmd: Arc<AtomicU8>,
        last_cmd_epoch_ms: Arc<AtomicU64>,
        last_pos: Option<u8>,
        last_pos_state: Option<u8>,
    },
    Light {
        pointer: pointer::Accessory,
        applying_poll: Arc<AtomicBool>,
        dimmable: bool,
        last_on: Option<bool>,
        last_brightness: Option<u8>,
    },
    Outlet {
        pointer: pointer::Accessory,
        applying_poll: Arc<AtomicBool>,
        last_on: Option<bool>,
    },
}

fn info_for(ch: &ChannelEntry) -> AccessoryInformation {
    AccessoryInformation {
        name: ch.name.clone(),
        manufacturer: "Sentinella / Homematic".into(),
        model: format!("CCU3 {}", ch.kind.as_str()),
        serial_number: ch.address.clone(),
        ..Default::default()
    }
}

pub async fn register_accessories(
    server: &mut IpServer,
    assigned: &[(u64, ChannelEntry)],
    write_tx: &mpsc::UnboundedSender<WriteCommand>,
) -> Result<HashMap<String, BoundAccessory>> {
    let mut bound = HashMap::with_capacity(assigned.len());

    for (aid, ch) in assigned {
        let info = info_for(ch);
        match ch.kind {
            ChannelKind::Contact => {
                // Strictly read-only ContactSensor (including Tor Garage).
                let mut acc = ContactSensorAccessory::new(*aid, info)?;
                acc.contact_sensor
                    .contact_sensor_state
                    .set_value(serde_json::json!(0))
                    .await?;
                if let Some(ref mut lb) = acc.contact_sensor.status_low_battery {
                    lb.set_value(serde_json::json!(0)).await?;
                }
                let ptr = server.add_accessory(acc).await?;
                bound.insert(
                    ch.address.clone(),
                    BoundAccessory::Contact {
                        pointer: ptr,
                        last_open: None,
                        last_lowbat: None,
                    },
                );
            }
            ChannelKind::Cover => {
                let mut acc = WindowCoveringAccessory::new(*aid, info)?;
                let applying_poll = Arc::new(AtomicBool::new(false));
                let last_target_cmd = Arc::new(AtomicU8::new(TARGET_UNSET));
                let last_cmd_epoch_ms = Arc::new(AtomicU64::new(0));

                // Initialize values before attaching the write callback.
                acc.window_covering
                    .current_position
                    .set_value(serde_json::json!(0))
                    .await?;
                acc.window_covering
                    .target_position
                    .set_value(serde_json::json!(0))
                    .await?;
                acc.window_covering
                    .position_state
                    .set_value(serde_json::json!(2))
                    .await?; // Stopped

                let tx = write_tx.clone();
                let addr = ch.address.clone();
                let poll_flag = applying_poll.clone();
                let target_ref = last_target_cmd.clone();
                let cmd_ts_ref = last_cmd_epoch_ms.clone();
                acc.window_covering
                    .target_position
                    .on_update(Some(move |_old: &u8, new: &u8| {
                        if poll_flag.load(Ordering::Acquire) {
                            return Ok(());
                        }
                        let clamped = (*new).min(100);
                        target_ref.store(clamped, Ordering::Release);
                        cmd_ts_ref.store(now_epoch_ms(), Ordering::Release);
                        let lvl = f64::from(clamped) / 100.0;
                        let _ = tx.send(WriteCommand {
                            address: addr.clone(),
                            value: WriteValue::Level(lvl),
                        });
                        Ok(())
                    }));
                let ptr = server.add_accessory(acc).await?;
                bound.insert(
                    ch.address.clone(),
                    BoundAccessory::Cover {
                        pointer: ptr,
                        applying_poll,
                        last_target_cmd,
                        last_cmd_epoch_ms,
                        last_pos: None,
                        last_pos_state: None,
                    },
                );
            }
            ChannelKind::Light => {
                let mut acc = LightbulbAccessory::new(*aid, info)?;
                let applying_poll = Arc::new(AtomicBool::new(false));
                let tx_on = write_tx.clone();
                let addr_on = ch.address.clone();
                let dimmable = ch.dimmable;
                let poll_flag_on = applying_poll.clone();
                acc.lightbulb
                    .power_state
                    .on_update(Some(move |_old: &bool, new: &bool| {
                        if poll_flag_on.load(Ordering::Acquire) {
                            return Ok(());
                        }
                        let val = if dimmable {
                            WriteValue::Level(if *new { 1.0 } else { 0.0 })
                        } else {
                            WriteValue::Bool(*new)
                        };
                        let _ = tx_on.send(WriteCommand {
                            address: addr_on.clone(),
                            value: val,
                        });
                        Ok(())
                    }));
                if ch.dimmable {
                    if let Some(ref mut br) = acc.lightbulb.brightness {
                        let tx_b = write_tx.clone();
                        let addr_b = ch.address.clone();
                        let poll_flag_b = applying_poll.clone();
                        br.on_update(Some(move |_old: &i32, new: &i32| {
                            if poll_flag_b.load(Ordering::Acquire) {
                                return Ok(());
                            }
                            let lvl = f64::from((*new).clamp(0, 100)) / 100.0;
                            let _ = tx_b.send(WriteCommand {
                                address: addr_b.clone(),
                                value: WriteValue::Level(lvl),
                            });
                            Ok(())
                        }));
                    }
                } else {
                    acc.lightbulb.brightness = None;
                }
                let ptr = server.add_accessory(acc).await?;
                bound.insert(
                    ch.address.clone(),
                    BoundAccessory::Light {
                        pointer: ptr,
                        applying_poll,
                        dimmable: ch.dimmable,
                        last_on: None,
                        last_brightness: None,
                    },
                );
            }
            ChannelKind::Outlet => {
                let mut acc = OutletAccessory::new(*aid, info)?;
                let applying_poll = Arc::new(AtomicBool::new(false));
                let tx = write_tx.clone();
                let addr = ch.address.clone();
                let poll_flag = applying_poll.clone();
                acc.outlet
                    .power_state
                    .on_update(Some(move |_old: &bool, new: &bool| {
                        if poll_flag.load(Ordering::Acquire) {
                            return Ok(());
                        }
                        let _ = tx.send(WriteCommand {
                            address: addr.clone(),
                            value: WriteValue::Bool(*new),
                        });
                        Ok(())
                    }));
                let ptr = server.add_accessory(acc).await?;
                bound.insert(
                    ch.address.clone(),
                    BoundAccessory::Outlet {
                        pointer: ptr,
                        applying_poll,
                        last_on: None,
                    },
                );
            }
        }
    }

    Ok(bound)
}

/// Pushes only changed values into HAP characteristics (triggers `EVENT/1.0`
/// notifications to paired controllers without redundant updates).
pub async fn apply_readings(
    bound: &mut HashMap<String, BoundAccessory>,
    readings: &HashMap<String, ChannelReading>,
) {
    for (addr, reading) in readings {
        let Some(entry) = bound.get_mut(addr) else {
            continue;
        };
        match entry {
            BoundAccessory::Contact {
                pointer,
                last_open,
                last_lowbat,
            } => {
                if let Some(open) = reading.state {
                    if *last_open != Some(open) {
                        let v = if open { 1u8 } else { 0u8 };
                        let mut acc = pointer.lock().await;
                        if let Some(svc) = acc.get_mut_service(hap::HapType::ContactSensor) {
                            if let Some(c) =
                                svc.get_mut_characteristic(hap::HapType::ContactSensorState)
                            {
                                let _ = c.set_value(serde_json::json!(v)).await;
                            }
                        }
                        *last_open = Some(open);
                    }
                }
                if let Some(lb) = reading.low_battery {
                    if *last_lowbat != Some(lb) {
                        let v = if lb { 1u8 } else { 0u8 };
                        let mut acc = pointer.lock().await;
                        if let Some(svc) = acc.get_mut_service(hap::HapType::ContactSensor) {
                            if let Some(c) =
                                svc.get_mut_characteristic(hap::HapType::StatusLowBattery)
                            {
                                let _ = c.set_value(serde_json::json!(v)).await;
                            }
                        }
                        *last_lowbat = Some(lb);
                    }
                }
            }
            BoundAccessory::Cover {
                pointer,
                applying_poll,
                last_target_cmd,
                last_cmd_epoch_ms,
                last_pos,
                last_pos_state,
            } => {
                if let Some(lvl) = reading.level {
                    let pos = (lvl * 100.0).round().clamp(0.0, 100.0) as u8;
                    let is_working = reading.working == Some(true);
                    let last_cmd_ms = last_cmd_epoch_ms.load(Ordering::Acquire);
                    let in_grace = last_cmd_ms > 0
                        && now_epoch_ms().saturating_sub(last_cmd_ms) < COVER_CMD_GRACE_MS;
                    let active_target = last_target_cmd.load(Ordering::Acquire);

                    let pos_state: u8 = if (is_working || in_grace) && active_target != TARGET_UNSET {
                        if active_target < pos {
                            0 // Decreasing (closing)
                        } else if active_target > pos {
                            1 // Increasing (opening)
                        } else {
                            2 // Stopped at target
                        }
                    } else {
                        2 // Stopped
                    };

                    if *last_pos != Some(pos) || *last_pos_state != Some(pos_state) || (!is_working && !in_grace && active_target != TARGET_UNSET) {
                        let _guard = PollGuard::enter(applying_poll);
                        let mut acc = pointer.lock().await;
                        if let Some(svc) = acc.get_mut_service(hap::HapType::WindowCovering) {
                            if *last_pos != Some(pos) {
                                if let Some(c) =
                                    svc.get_mut_characteristic(hap::HapType::CurrentPosition)
                                {
                                    let _ = c.set_value(serde_json::json!(pos)).await;
                                }
                            }
                            if !is_working && !in_grace {
                                // Motor stopped and grace window elapsed: safe to sync TargetPosition.
                                if let Some(c) =
                                    svc.get_mut_characteristic(hap::HapType::TargetPosition)
                                {
                                    let _ = c.set_value(serde_json::json!(pos)).await;
                                }
                                last_target_cmd.store(TARGET_UNSET, Ordering::Release);
                            }
                            if *last_pos_state != Some(pos_state) {
                                if let Some(c) =
                                    svc.get_mut_characteristic(hap::HapType::PositionState)
                                {
                                    let _ = c.set_value(serde_json::json!(pos_state)).await;
                                }
                            }
                        }
                        *last_pos = Some(pos);
                        *last_pos_state = Some(pos_state);
                    }
                }
            }
            BoundAccessory::Light {
                pointer,
                applying_poll,
                dimmable,
                last_on,
                last_brightness,
            } => {
                if *dimmable {
                    if let Some(lvl) = reading.level {
                        let br = (lvl * 100.0).round().clamp(0.0, 100.0) as u8;
                        let on = br > 0;
                        if *last_on != Some(on) || *last_brightness != Some(br) {
                            let _guard = PollGuard::enter(applying_poll);
                            let mut acc = pointer.lock().await;
                            if let Some(svc) = acc.get_mut_service(hap::HapType::Lightbulb) {
                                if let Some(c) =
                                    svc.get_mut_characteristic(hap::HapType::PowerState)
                                {
                                    let _ = c.set_value(serde_json::json!(on)).await;
                                }
                                if let Some(c) =
                                    svc.get_mut_characteristic(hap::HapType::Brightness)
                                {
                                    let _ = c.set_value(serde_json::json!(br)).await;
                                }
                            }
                            *last_on = Some(on);
                            *last_brightness = Some(br);
                        }
                    }
                } else if let Some(on) = reading.state {
                    if *last_on != Some(on) {
                        let _guard = PollGuard::enter(applying_poll);
                        let mut acc = pointer.lock().await;
                        if let Some(svc) = acc.get_mut_service(hap::HapType::Lightbulb) {
                            if let Some(c) = svc.get_mut_characteristic(hap::HapType::PowerState) {
                                let _ = c.set_value(serde_json::json!(on)).await;
                            }
                        }
                        *last_on = Some(on);
                    }
                }
            }
            BoundAccessory::Outlet {
                pointer,
                applying_poll,
                last_on,
            } => {
                if let Some(on) = reading.state {
                    if *last_on != Some(on) {
                        let _guard = PollGuard::enter(applying_poll);
                        let mut acc = pointer.lock().await;
                        if let Some(svc) = acc.get_mut_service(hap::HapType::Outlet) {
                            if let Some(c) = svc.get_mut_characteristic(hap::HapType::PowerState) {
                                let _ = c.set_value(serde_json::json!(on)).await;
                            }
                        }
                        *last_on = Some(on);
                    }
                }
            }
        }
    }
}
