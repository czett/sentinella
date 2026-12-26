use std::collections::HashMap;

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

pub enum BoundAccessory {
    Contact {
        pointer: pointer::Accessory,
        last_open: Option<bool>,
        last_lowbat: Option<bool>,
    },
    Cover {
        pointer: pointer::Accessory,
        last_pos: Option<u8>,
    },
    Light {
        pointer: pointer::Accessory,
        dimmable: bool,
        last_on: Option<bool>,
        last_brightness: Option<u8>,
    },
    Outlet {
        pointer: pointer::Accessory,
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
                let tx = write_tx.clone();
                let addr = ch.address.clone();
                acc.window_covering
                    .target_position
                    .on_update(Some(move |_old: &u8, new: &u8| {
                        let lvl = f64::from(*new) / 100.0;
                        let _ = tx.send(WriteCommand {
                            address: addr.clone(),
                            value: WriteValue::Level(lvl),
                        });
                        Ok(())
                    }));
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
                let ptr = server.add_accessory(acc).await?;
                bound.insert(
                    ch.address.clone(),
                    BoundAccessory::Cover {
                        pointer: ptr,
                        last_pos: None,
                    },
                );
            }
            ChannelKind::Light => {
                let mut acc = LightbulbAccessory::new(*aid, info)?;
                let tx_on = write_tx.clone();
                let addr_on = ch.address.clone();
                let dimmable = ch.dimmable;
                acc.lightbulb
                    .power_state
                    .on_update(Some(move |_old: &bool, new: &bool| {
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
                        br.on_update(Some(move |_old: &i32, new: &i32| {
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
                        dimmable: ch.dimmable,
                        last_on: None,
                        last_brightness: None,
                    },
                );
            }
            ChannelKind::Outlet => {
                let mut acc = OutletAccessory::new(*aid, info)?;
                let tx = write_tx.clone();
                let addr = ch.address.clone();
                acc.outlet
                    .power_state
                    .on_update(Some(move |_old: &bool, new: &bool| {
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
            BoundAccessory::Cover { pointer, last_pos } => {
                if let Some(lvl) = reading.level {
                    let pos = (lvl * 100.0).round().clamp(0.0, 100.0) as u8;
                    if *last_pos != Some(pos) {
                        let mut acc = pointer.lock().await;
                        if let Some(svc) = acc.get_mut_service(hap::HapType::WindowCovering) {
                            if let Some(c) =
                                svc.get_mut_characteristic(hap::HapType::CurrentPosition)
                            {
                                let _ = c.set_value(serde_json::json!(pos)).await;
                            }
                            if let Some(c) =
                                svc.get_mut_characteristic(hap::HapType::TargetPosition)
                            {
                                let _ = c.set_value(serde_json::json!(pos)).await;
                            }
                            if let Some(c) =
                                svc.get_mut_characteristic(hap::HapType::PositionState)
                            {
                                let _ = c.set_value(serde_json::json!(2u8)).await;
                            }
                        }
                        *last_pos = Some(pos);
                    }
                }
            }
            BoundAccessory::Light {
                pointer,
                dimmable,
                last_on,
                last_brightness,
            } => {
                if *dimmable {
                    if let Some(lvl) = reading.level {
                        let br = (lvl * 100.0).round().clamp(0.0, 100.0) as u8;
                        let on = br > 0;
                        if *last_on != Some(on) || *last_brightness != Some(br) {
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
            BoundAccessory::Outlet { pointer, last_on } => {
                if let Some(on) = reading.state {
                    if *last_on != Some(on) {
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
