mod accessories;
mod config;
mod debounce;
mod rega;
mod status;
mod storage;

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::Duration;

use hap::accessory::bridge::BridgeAccessory;
use hap::accessory::{AccessoryCategory, AccessoryInformation};
use hap::server::{IpServer, Server};
use hap::storage::Storage;
use hap::{Config, Pin};
use tokio::signal::unix::{signal, SignalKind};
use tokio::sync::mpsc;

use crate::accessories::{apply_readings, register_accessories};
use crate::config::{
    compute_schema_fingerprint, compute_setup_uri, format_pin, generate_random_pin, load_whitelist,
    AidMap, RuntimeArgs,
};
use crate::debounce::{run_debounce_loop, WriteCommand};
use crate::rega::{build_batch_read_script, parse_batch_read_response, RegaEndpoint};
use crate::status::{write_plugin_card_if_changed, write_run_status, RuntimeStatus, StatusSnapshot};
use crate::storage::{ensure_private_dir, SentinellaStorage};

fn pin_digits(pin: &Pin) -> [u8; 8] {
    let val = serde_json::to_value(pin).unwrap_or_default();
    let arr = val
        .get("pin")
        .and_then(|v| v.as_array())
        .or_else(|| val.as_array());
    let mut digits = [1, 1, 1, 2, 2, 3, 3, 3];
    if let Some(items) = arr {
        if items.len() == 8 {
            for (i, item) in items.iter().enumerate() {
                if let Some(n) = item.as_u64() {
                    digits[i] = (n % 10) as u8;
                }
            }
        }
    }
    digits
}

#[tokio::main(flavor = "current_thread")]
async fn main() {
    let args = match RuntimeArgs::from_env_and_cli() {
        Ok(a) => a,
        Err(msg) => {
            eprintln!("{msg}");
            std::process::exit(if msg.starts_with("Usage:") { 0 } else { 2 });
        }
    };

    let rega_endpoint = match RegaEndpoint::parse(&args.rega_url) {
        Ok(ep) => ep,
        Err(e) => {
            eprintln!("invalid ReGa URL: {e}");
            std::process::exit(2);
        }
    };

    if let Err(e) = ensure_private_dir(&args.state_dir) {
        eprintln!("cannot create state dir {}: {e}", args.state_dir.display());
        std::process::exit(1);
    }
    if let Err(e) = ensure_private_dir(&args.run_dir) {
        eprintln!("cannot create run dir {}: {e}", args.run_dir.display());
        std::process::exit(1);
    }

    // Signal flags: signal handlers NEVER perform I/O or take locks.
    let reload_flag = Arc::new(AtomicBool::new(false));
    let shutdown_flag = Arc::new(AtomicBool::new(false));
    let pairing_dirty = Arc::new(AtomicBool::new(false));

    let mut sig_hup = signal(SignalKind::hangup()).expect("install SIGHUP handler");
    let mut sig_term = signal(SignalKind::terminate()).expect("install SIGTERM handler");
    let mut sig_int = signal(SignalKind::interrupt()).expect("install SIGINT handler");

    let reload_sig = reload_flag.clone();
    tokio::spawn(async move {
        while sig_hup.recv().await.is_some() {
            reload_sig.store(true, Ordering::Release);
        }
    });

    let shutdown_sig = shutdown_flag.clone();
    tokio::spawn(async move {
        tokio::select! {
            _ = sig_term.recv() => {}
            _ = sig_int.recv() => {}
        }
        shutdown_sig.store(true, Ordering::Release);
    });

    let mut last_card_sig = String::new();
    let mut last_status: Option<RuntimeStatus> = None;

    // Outer loop supports clean in-process reload on SIGHUP.
    loop {
        if shutdown_flag.load(Ordering::Acquire) {
            break;
        }
        reload_flag.store(false, Ordering::Release);

        let mut storage = match SentinellaStorage::open(&args.state_dir, pairing_dirty.clone()) {
            Ok(s) => s,
            Err(e) => {
                eprintln!("failed to open HAP storage: {e}");
                std::process::exit(1);
            }
        };

        let channels = load_whitelist(&args.whitelist_path());
        let mut aid_map = AidMap::load(&args.aid_map_path());
        let (assigned, aid_map_changed) = aid_map.ensure_aids(&channels);
        if aid_map_changed {
            if let Err(e) = storage.save_aid_map(&aid_map) {
                log::warn!("failed to persist aid_map.json: {e}");
            }
        }

        let new_fp = compute_schema_fingerprint(&assigned);
        let prev_fp = storage.schema_fingerprint();

        let mut cfg = match storage.load_config().await {
            Ok(mut c) => {
                c.redetermine_local_ip();
                c.port = args.port;
                c.name = args.bridge_name.clone();
                c
            }
            Err(_) => {
                let digits = generate_random_pin();
                let pin = Pin::new(digits).expect("generated pin is valid");
                let c = Config {
                    pin,
                    name: args.bridge_name.clone(),
                    port: args.port,
                    category: AccessoryCategory::Bridge,
                    ..Default::default()
                };
                storage.set_schema_fingerprint(new_fp);
                if let Err(e) = storage.save_config(&c).await {
                    eprintln!("failed to persist initial config: {e}");
                    std::process::exit(1);
                }
                c
            }
        };

        // Increment c# strictly when the active accessory schema actually changed.
        if prev_fp != 0 && prev_fp != new_fp {
            cfg.configuration_number = if cfg.configuration_number >= 65535 {
                1
            } else {
                cfg.configuration_number + 1
            };
            storage.set_schema_fingerprint(new_fp);
            let _ = storage.save_config(&cfg).await;
        } else if prev_fp == 0 && new_fp != 0 {
            storage.set_schema_fingerprint(new_fp);
            let _ = storage.save_config(&cfg).await;
        }

        let digits = pin_digits(&cfg.pin);
        let setup_code = format_pin(digits);
        let setup_id = storage.setup_id().to_string();
        let setup_uri = compute_setup_uri(digits, &setup_id);
        let c_num = cfg.configuration_number;
        let port = cfg.port;
        let bridge_name = cfg.name.clone();
        let pairings_count = storage.count_pairings().await.unwrap_or(0);

        // Expose setup_id and chosen LAN IP to the patched HAP mDNS responder so
        // Apple Home receives `sh=` (setup hash) and never resolves VPN/tun0 IPs.
        std::env::set_var("SENTINELLA_HAP_SETUP_ID", &setup_id);
        std::env::set_var("SENTINELLA_HAP_MDNS_IP", cfg.host.to_string());

        if args.print_setup {
            println!("setup_code={setup_code}");
            println!("setup_id={setup_id}");
            println!("setup_uri={setup_uri}");
            println!("configuration_number={c_num}");
            println!("exported={}", assigned.len());
            break;
        }

        let mut server = match IpServer::new(cfg, storage).await {
            Ok(s) => s,
            Err(e) => {
                let err_status = RuntimeStatus::build(StatusSnapshot {
                    running: false,
                    pairings_count,
                    exported: assigned.len(),
                    configuration_number: c_num,
                    port,
                    bridge_name,
                    setup_code,
                    setup_id,
                    setup_uri,
                    last_error: format!("server init failed: {e}"),
                });
                write_run_status(&args.run_dir, &err_status);
                write_plugin_card_if_changed(
                    &args.plugin_card_path(),
                    &err_status,
                    &mut last_card_sig,
                );
                std::process::exit(1);
            }
        };

        let bridge = match BridgeAccessory::new(
            1,
            AccessoryInformation {
                name: args.bridge_name.clone(),
                manufacturer: "Sentinella".into(),
                model: "CCU3 HAP Bridge".into(),
                serial_number: "SENTINELLA-BRIDGE-1".into(),
                firmware_revision: Some(env!("CARGO_PKG_VERSION").into()),
                ..Default::default()
            },
        ) {
            Ok(b) => b,
            Err(e) => {
                eprintln!("failed to create bridge accessory: {e}");
                std::process::exit(1);
            }
        };
        if let Err(e) = server.add_accessory(bridge).await {
            eprintln!("failed to register bridge accessory: {e}");
            std::process::exit(1);
        }

        let (write_tx, write_rx) = mpsc::unbounded_channel::<WriteCommand>();
        let mut bound = match register_accessories(&mut server, &assigned, &write_tx).await {
            Ok(b) => b,
            Err(e) => {
                eprintln!("failed to register accessories: {e}");
                std::process::exit(1);
            }
        };

        let debounce_task = tokio::spawn(run_debounce_loop(
            write_rx,
            rega_endpoint.clone(),
            args.debounce_delay,
        ));

        let c_num = server.config_pointer().lock().await.configuration_number;
        let status = RuntimeStatus::build(StatusSnapshot {
            running: true,
            pairings_count,
            exported: assigned.len(),
            configuration_number: c_num,
            port,
            bridge_name: bridge_name.clone(),
            setup_code: setup_code.clone(),
            setup_id: setup_id.clone(),
            setup_uri: setup_uri.clone(),
            last_error: String::new(),
        });
        write_run_status(&args.run_dir, &status);
        write_plugin_card_if_changed(&args.plugin_card_path(), &status, &mut last_card_sig);
        last_status = Some(status);

        let read_script = build_batch_read_script(&channels);
        let server_handle = server.run_handle();
        tokio::pin!(server_handle);

        let mut poll_tick = tokio::time::interval(args.poll_interval);
        poll_tick.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
        let mut sig_tick = tokio::time::interval(Duration::from_millis(200));
        sig_tick.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);

        let mut server_died = false;
        loop {
            tokio::select! {
                res = &mut server_handle => {
                    if let Err(e) = res {
                        log::error!("HAP server exited with error: {e}");
                        server_died = true;
                    }
                    break;
                }
                _ = sig_tick.tick() => {
                    if shutdown_flag.load(Ordering::Acquire) || reload_flag.load(Ordering::Acquire) {
                        break;
                    }
                    if pairing_dirty.swap(false, Ordering::AcqRel) {
                        if let Ok(s) = SentinellaStorage::open(&args.state_dir, pairing_dirty.clone()) {
                            let pc = s.count_pairings().await.unwrap_or(0);
                            let st = RuntimeStatus::build(StatusSnapshot {
                                running: true,
                                pairings_count: pc,
                                exported: assigned.len(),
                                configuration_number: c_num,
                                port,
                                bridge_name: bridge_name.clone(),
                                setup_code: setup_code.clone(),
                                setup_id: setup_id.clone(),
                                setup_uri: setup_uri.clone(),
                                last_error: String::new(),
                            });
                            write_run_status(&args.run_dir, &st);
                            write_plugin_card_if_changed(
                                &args.plugin_card_path(),
                                &st,
                                &mut last_card_sig,
                            );
                            last_status = Some(st);
                        }
                    }
                }
                _ = poll_tick.tick() => {
                    if read_script.is_empty() {
                        continue;
                    }
                    if let Ok(resp) = rega_endpoint.post_script(&read_script).await {
                        let readings = parse_batch_read_response(&resp);
                        apply_readings(&mut bound, &readings).await;
                    }
                }
            }
        }

        // Clean teardown before exit or reload (retract mDNS & flush pending writes).
        drop(write_tx);
        let _ = server.stop().await;
        let _ = debounce_task.await;

        if server_died {
            break;
        }
        if shutdown_flag.load(Ordering::Acquire) {
            break;
        }
        // Otherwise reload_flag was set: loop around cleanly!
    }

    if let Some(mut st) = last_status {
        st.running = false;
        st.state = "STOPPED".to_string();
        write_run_status(&args.run_dir, &st);
        write_plugin_card_if_changed(&args.plugin_card_path(), &st, &mut last_card_sig);
    }
}
