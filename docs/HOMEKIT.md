# Sentinella HomeKit Bridge (HAP)

Optional, standalone Apple HomeKit Accessory Protocol (HAP) bridge for Homematic CCU3 and RaspberryMatic. Runs as a statically linked Rust binary (`sentinella-hap`) against `musl` with zero runtime dependencies on Node.js, Python, Docker, `libssl`, or system `glibc`.

The Sentinella POSIX shell core remains untouched and stays within its `<= 400 KB` installed footprint budget.

## Architecture

- **Crate:** `hap-bridge/` (`sentinella-hap`), built on vendored patched copies of `edgelink-hap` and `edgelink-libmdns` (adding `sh=` setup hash TXT record and skipping `tun*`/`tap*`/`ppp*`/`wg*`/virtual VPN interfaces in mDNS `A` records). Stripped static binaries: **1.3 MB** (`armv7-unknown-linux-musleabihf`), **1.6 MB** (`x86_64-unknown-linux-musl`). Measured live CCU3 runtime memory: **~1.5 MB RSS** (`VmRSS: 1532 kB`).
- **HTTP client:** Minimal raw HTTP/1.1 client over `tokio::net::TcpStream` to `127.0.0.1:8181/rega.exe` (no `reqwest`, no `rustls`).
- **Control script:** `/usr/local/etc/config/rc.d/sentinella-hap` (`start|stop|restart|reload|status|info`).
- **Toggle:** Disabled by default (`PLUGIN_HOMEKIT='0'` in `config/plugins.env`), managed by daemon-aware `web/api/plugin_manager.cgi`. When disabled: `0 MB` RAM, `0%` CPU.
- **Configuration UI:** `web/homekit.html` + `web/homekit.js` + `web/homekit.css`, reached via the quick **Configure →** button directly on the `HOMEKIT BRIDGE` dashboard card or under `05 Extensions` in the Settings drawer. Uses Sentinella's Swiss Poster `style.css` tokens, light/dark themes, EN/DE translations, and a self-contained zero-dependency ISO/IEC 18004 inline SVG QR encoder (no CDN, matches strict CSP).
- **Dashboard card:** Optional `state/plugins/homekit.json` (`stat` layout, `x / 149` exported accessories, badge `PAIRED` / `READY` / `STOPPED`, direct **Configure → / Konfigurieren →** button), written atomically only when state, count, or `c#` changes.

## Supported v1 Accessory Types

Exact ReGaHSS channel names are preserved 1:1. Channels are **opt-in** (unchecked by default in `web/homekit.html`).

| Kind override | HomeKit Service | CCU3 Datapoint | Access | Notes |
| :--- | :--- | :--- | :--- | :--- |
| `contact` | `ContactSensor` (+ `StatusLowBattery`) | `STATE` | Read-only | Doors, windows, `Tor Garage` (kept strictly read-only, never `GarageDoorOpener`) |
| `cover` | `WindowCovering` | `LEVEL` (`0.0–1.0`) | Read/Write | Debounced writes (`400 ms` default) to protect RF duty cycle |
| `light` | `Lightbulb` (`PowerState`, optional `Brightness`) | `STATE` or `LEVEL` | Read/Write | `dimmable: true` maps `LEVEL` (`0–100%`) |
| `outlet` | `Outlet` | `STATE` | Read/Write | Switched plugs and sockets |

Non-native energy metrics (Watts, kWh, dynamic tariffs) are intentionally skipped in v1.

## Pairing & QR Setup

1. Install the matching release asset (`sentinella-hap-<version>-<arch>.tar.gz`) into `/usr/local/addons/sentinella/bin/sentinella-hap` (mode `755`) and `/usr/local/etc/config/rc.d/sentinella-hap` (mode `755`), or build with `./tools/build_addon.sh --with-hap`.
2. Open Sentinella Settings → `05 Extensions` → enable **HomeKit Bridge (HAP)**.
3. Click **Configure →** to open `web/homekit.html`.
4. Select the CCU3 channels to bridge, adjust `kind` overrides if needed, and click **Save & Reload**.
5. Scan the inline SVG QR code in Apple Home (or enter the 8-digit setup code manually).

Note: `sentinella-hap` emits the standard 9th mDNS TXT record `sh=` (setup hash) and filters out `tun*`/`tap*`/`ppp*`/`wg*` interfaces so Apple Home resolves the real LAN IPv4 address (e.g. `eth0`) instead of a CloudMatic VPN tunnel address. On CCU3 firmware with `MODE = RESTRICTIVE` firewall, `rc.d/sentinella-hap` automatically opens LAN-only (RFC1918 + `224.0.0.251`/`ff02::fb` multicast) rules for TCP `32000` and UDP `5353` on `start` and removes them on `stop`.

### Stable IDs & `c#`

- `state/hap/aid_map.json` persists `address -> aid` (`2..=150`, max `149` bridged accessories; `aid = 1` is the bridge).
- Existing channels never change `aid` when other channels are added, removed, or reordered, preserving Apple Home rooms, scenes, and automations.
- `c#` (configuration number) is incremented only when the active schema fingerprint changes (channel added, removed, renamed, or changed kind/dimmable).

## Flash Memory Protection

- **Persistent (mode `700` dir / `600` files):** `state/hap/config.json`, `state/hap/aid_cache.json`, `state/hap/aid_map.json`, `state/hap/whitelist.json`, `state/hap/pairings/*.json`.
- **Write-on-change + atomic replace:** Every flash write compares serialized bytes first and skips writing if identical. Changes write to a temporary file, call `sync_all()`, and `rename()` atomically into place.
- **Volatile tmpfs only:** `/tmp/sentinella-hap/sentinella-hap.pid` and `/tmp/sentinella-hap/status.json` live purely in RAM.
- **Dashboard card deduplication:** `state/plugins/homekit.json` ignores timestamp-only differences and is rewritten only on status/count/`c#` changes.
- **RF duty cycle protection:** Read polling queries ReGaHSS locally (`0%` RF duty cycle). Writable slider updates (`WindowCovering`, dimmable `Lightbulb`) are debounced per channel (`SENTINELLA_HAP_DEBOUNCE_MS`, default `400 ms`), and `PollGuard` suppresses `on_update` callbacks during poll updates so polled values never echo back to CCU3. For `WindowCovering`, `TargetPosition` stays pinned while `WORKING=true` (or within a 5 s command grace window) so moving shutters do not bounce.
- **ReGaHSS encoding & filtering:** `web/api/homekit.cgi?action=devices` filters out virtual/non-v1 channel types (`VIRTUAL_KEY`, `KEY`, `MAINTENANCE`, `SMOKE_DETECTOR`) and converts raw CCU3 ISO-8859-1 umlauts to valid UTF-8.

## Signals & Lifecycle

- **`rc.d/sentinella-hap reload`:** performs a clean `stop` + `start` (`< 1 s`) so `edgelink-libmdns` never leaks stale `SO_REUSEPORT` UDP `5353` sockets across accessory schema reloads.
- `SIGHUP`: still handled in-process via an atomic flag (no I/O inside the signal handler).
- `SIGTERM` / `SIGINT` (`rc.d/sentinella-hap stop`): flushes pending debounced writes, calls `server.stop().await` to send mDNS goodbye packets, updates `status.json` to `STOPPED`, and exits cleanly.

## Troubleshooting

- **Bridge will not enable in Settings:** Verify `/usr/local/addons/sentinella/bin/sentinella-hap` exists and is executable (`chmod 755`). `plugin_manager.cgi` returns HTTP `409` if the binary is absent.
- **Apple Home stuck on "Connecting…":** Check that `sentinella-hap` is running, LAN firewall rules for TCP `32000` and UDP `5353` are present (`iptables -L INPUT -n | grep -E "32000|5353"`), and mDNS advertises your LAN IP rather than a VPN tunnel (`avahi-browse -rt _hap._tcp`). On CCU3 with `MODE = RESTRICTIVE`, `rc.d/sentinella-hap start` inserts those LAN-only rules automatically.
- **New devices do not show up after saving:** Run `/usr/local/etc/config/rc.d/sentinella-hap restart` (the `reload` action already does a clean `stop` + `start` to avoid stale `SO_REUSEPORT` sockets), and force-close/reopen the Apple Home app if iOS caches the accessory list.
- **ReGaHSS devices list is empty:** Ensure ReGaHSS is reachable at `http://127.0.0.1:8181/rega.exe`. Existing saved whitelist entries remain editable even if ReGaHSS is temporarily unreachable.
- **Re-pairing after deleting the bridge in Apple Home:** Click **Reset Pairing** in `web/homekit.html`. This removes `state/hap/pairings/` and `state/hap/config.json` (generating a fresh `device_id`, Ed25519 keypair, and PIN) while preserving `whitelist.json` and `aid_map.json`.

## Cross-Compilation & Packaging

GitHub Actions (`.github/workflows/build-hap.yml`) builds and packages static `musl` binaries via `cargo-zigbuild`:

- `sentinella-hap-<version>-armv7.tar.gz` (`armv7-unknown-linux-musleabihf`, CCU3 / Raspberry Pi 3)
- `sentinella-hap-<version>-aarch64.tar.gz` (`aarch64-unknown-linux-musl`, Raspberry Pi 4 / 5)
- `sentinella-hap-<version>-x86_64.tar.gz` (`x86_64-unknown-linux-musl`, RaspberryMatic OVA / x86_64)

To bundle the binary directly into an add-on archive:

```sh
./tools/build_addon.sh --with-hap /path/to/sentinella-hap
```
