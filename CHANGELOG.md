# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [1.4.0] - 2026-12-26

### Fixed

- **HomeKit Live CCU3 Fixes (`hap-bridge/`, `rc.d/sentinella-hap`, `web/api/homekit.cgi`)**:
  - Added `PollGuard` to suppress `on_update` callbacks during poll updates so polled values never echo back to CCU3 as write commands.
  - Tracked Homematic `BLIND` `WORKING` datapoint alongside `LEVEL` and pinned `TargetPosition` while moving (plus a 5 s command grace window), eliminating shutter bouncing and restoring clean open/close control.
  - Synced live `configuration_number` (`c#`) from the HAP server into `/tmp/sentinella-hap/status.json`.
  - Vendored patched `edgelink-hap` and `edgelink-libmdns` to emit the standard `sh=` setup hash TXT record and skip `tun*`/`tap*`/`ppp*`/`wg*`/virtual VPN interfaces in mDNS `A` records (fixing pairing when CloudMatic VPN is active).
  - Managed LAN-only (RFC1918 + `224.0.0.251`/`ff02::fb` multicast) `iptables`/`ip6tables` rules for TCP `32000` and UDP `5353` inside `rc.d/sentinella-hap` (`start`/`stop`), and changed `reload` to perform a clean `stop`+`start` so `edgelink-libmdns` never leaks stale `SO_REUSEPORT` UDP `5353` sockets.
  - Filtered virtual/non-v1 channel types (`VIRTUAL_KEY`, `KEY`, `MAINTENANCE`, `SMOKE_DETECTOR`) and converted raw CCU3 ISO-8859-1 umlauts to valid UTF-8 in `web/api/homekit.cgi?action=devices`.
- **Unified `rc.d/sentinella` Packaging (`tools/build_addon.sh`)**: Removed the stale inline `rc.d/sentinella` heredoc that overwrote the real cron-persistence script during tarball builds; `package/uninstall.sh` and `deploy.sh` wipe fallback now also stop and clean up `sentinella-hap`, `rc.d/sentinella-hap`, and `/tmp/sentinella-hap`.
- **Cron Plugin Refresh Enabled by Default (`bin/check_soc.sh`)**: `run_plugins()` was previously gated behind opt-in `SENTINELLA_RUN_PLUGINS=1`, which neither `deploy.sh`, `rc.d/sentinella`, nor `examples/crontab.txt` configured. All plugins (including `40_ccu_sensors.sh` and `20_renault_zoe.sh`) now run automatically on every cron run unless explicitly disabled with `SENTINELLA_RUN_PLUGINS=0`.
- **Plugins Continue on SMA Failure**: `bin/check_soc.sh` now executes `run_plugins()` before exiting `1` on failed or invalid inverter reads, and after dispatching Signal notifications on success so slow plugins cannot delay alerts.
- **Immediate Refresh on Shelly / Tariff Settings Save (`web/api/config.cgi`)**: Saving Shelly EM or Dynamic Tariff settings now triggers `25_shelly_em.sh` / `35_tibber.sh` directly, matching weather, forecast, and sensor saves.

### Added

- **Optional Apple HomeKit Bridge (`hap-bridge/`, `sentinella-hap`)**: Standalone static Rust (`musl`) HAP bridge on `edgelink-hap` with zero Node.js/Python/Docker/`libssl`/`glibc` dependencies, supporting read-only `ContactSensor` (including `Tor Garage`), debounced `WindowCovering`, `Lightbulb` (on/off and optional dimmable `LEVEL`), and `Outlet`. See [`docs/HOMEKIT.md`](docs/HOMEKIT.md).
- **HomeKit Configuration UI & CGI (`web/homekit.html`, `web/homekit.js`, `web/homekit.css`, `web/api/homekit.cgi`)**: Swiss Poster configuration page linked from both a quick **Configure →** button on the `HOMEKIT BRIDGE` dashboard card and `05 Extensions` in Settings, with opt-in per-channel ReGaHSS selection, `kind` overrides, stable `aid` persistence, `x / 149` cap, inline zero-dependency ISO/IEC 18004 SVG QR code, pairing reset, and clean reload.
- **Daemon-Aware `plugin_manager.cgi` & `rc.d/sentinella-hap`**: Added `PLUGIN_HOMEKIT='0'` (off by default) controlling `rc.d/sentinella-hap start|stop` with graceful HTTP `409` handling when the optional binary is absent.
- **Cross-Compile CI, Deploy & Packaging Flags**: Added `.github/workflows/build-hap.yml` (`armv7`, `aarch64`, `x86_64` static `musl` assets via `cargo-zigbuild`), `--with-hap` support in `tools/build_addon.sh` and `deploy.sh`, and section 34 HomeKit security/integration checks in `tests/integration.py`.
- **Per-Plugin Poll Interval Throttling**: During cron runs (`SENTINELLA_FROM_POLL=1`), cloud and interval-configured plugins skip redundant requests when their card exists and their stamp file is still fresh (`15_weather.sh`: `900` s via `WEATHER_POLL_INTERVAL`, `20_renault_zoe.sh`: `900` s via `RENAULT_POLL_INTERVAL`, `25_shelly_em.sh`: `60` s via `SHELLY_INTERVAL`, `30_forecast_solar.sh`: `1800` s via `FORECAST_POLL_INTERVAL`, `35_tibber.sh`: `900` s via `TARIFF_INTERVAL`). Direct CLI runs, Settings saves, plugin toggles, `--test`, and `SENTINELLA_FORCE_PLUGIN=1` bypass throttling. Local plugins (`10_ccu_health.sh`, `40_ccu_sensors.sh`) continue refreshing every two minutes.
- **Integration Coverage**: Added section 33 in `tests/integration.py` covering default-on `run_plugins()`, `SENTINELLA_RUN_PLUGINS=0` opt-out, plugin execution on SMA failure, and `SENTINELLA_FROM_POLL=1` throttling across `20_renault_zoe.sh`, `15_weather.sh`, `30_forecast_solar.sh`, and `35_tibber.sh`.

## [1.3.0] - 2026-12-01

### Added

- **CCU3 Contact & Tilt Sensors Plugin (`40_ccu_sensors.sh`)**: Reads `BidCos-RF` and `HmIP-RF` contact/tilt sensors locally via ReGaHSS (`127.0.0.1:8181/rega.exe`) with zero RF Duty Cycle, adaptive `stat` (single sensor) and `list` (multi-sensor) card layouts, `config/plugins/ccu_sensors.env.example`, and full settings drawer integration.
- **Time-Window Signal Alerts for Sensors**: Stateful open-incident Signal notifications (`CCU_SENSOR_ALERT_ENABLED`, `CCU_SENSOR_ALERT_AFTER` window until `06:00`, `CCU_SENSOR_ALERT_OPEN_MIN`, `CCU_SENSOR_ALERT_NOTIFY_CLOSE`) backed by `NOTIFY_CUSTOM_TEXT` support in `lib/notify_signal.sh`.
- **Reboot Cron Persistence (`rc.d/sentinella`)**: Installed to `/usr/local/etc/config/rc.d/sentinella` by `deploy.sh` to idempotently restore `*/2 * * * * /usr/local/addons/sentinella/bin/check_soc.sh` after CCU3 reboots or firmware updates.
- **Configurable History Window (`HISTORY_WINDOW_HOURS`)**: Rolling SoC history window in `bin/check_soc.sh` (default `24` h / `86400` s), capped at `720` entries with atomic `.tmp` + `mv -f` file updates.

### Changed

- **Gap-Aware SoC History Chart**: `web/app.js` breaks the SVG history path whenever consecutive samples are more than `900` s (15 minutes) apart instead of bridging outages with a straight line.
- **Release Footprint**: Updated `v1.3.0` measurements to `121 KB` tarball and `293 KB` installed.

### Security

- **`curl --config -` Secret Passing**: `25_shelly_em.sh` and `35_tibber.sh` pass authentication headers/credentials via `stdin` (`curl --config -`) instead of command-line arguments.
- **`HTTP_REFERER` Same-Origin Fallback**: `web/api/plugin_manager.cgi` falls back to validating `HTTP_REFERER` against `HTTP_HOST` when `Origin` is omitted by the client.
- **ReGa Channel Validation**: `40_ccu_sensors.sh` validates channel identifiers (`BidCos-RF.*`, `HmIP-RF.*`, `<serial>:<ch>`) before interpolating them into the ReGa script.

### Fixed

- **Plugin Re-Enable & Card Seeding**: `web/api/plugin_manager.cgi` removes stale `.disabled` markers when enabling a plugin and seeds an initial `SETUP` card for `40_ccu_sensors` when no state file exists yet.
- **History Cleanup**: `bin/check_soc.sh` cleans up temporary `.tail.tmp` files on exit and prunes out-of-window entries atomically.

## [1.2.0] - 2026-11-12

### Added

- **CCU-Only Mode & Symmetric SMA Module (`SMA_ENABLED`)**: `SMA_IP` is now optional and SMA Battery Storage can be toggled cleanly via `SMA_ENABLED`. When SMA is disabled or unconfigured, Tiles `03` (SoC History) and `04` (System Register) automatically hide; when active alongside another Hero source, SMA renders symmetrically in `05 Extensions`.
- **Configurable Hero Tile (`HERO_SOURCE`)**: Choose between `auto`, `sma`, `ccu`, and `shelly` for the primary hero tile with instant auto-save in the Settings Drawer and automatic deduplication against `05 Extensions`.
- **Shelly EM Plugin (`25_shelly_em.sh`)**: Supports Shelly EM (Gen1) and Shelly Pro EM / 3EM (Gen2/Pro) for real-time grid power, phase telemetry, and energy counters using the `stat` card layout.
- **Dynamic Electricity Tariff Plugin (`35_tibber.sh`)**: Zero-config aWATTar (DE/AT) hourly electricity prices out of the box, with optional Tibber API token support and `stat` card layout.
- **Responsive 3-Column Extension Grid & Live Plugin Sync**: `.plugins-grid` caps at 3 cards per row on desktop (`>= 900px`), `deploy.sh` stages all `plugins.d/*.sh` dynamically, and plugin toggles refresh immediately.
- **Atomic state writes**: All state and JSON writes use `.tmp` + `mv -f` to prevent partial reads on the CCU3.
- `UI_LANGUAGE` (`en`/`de`, default `en`) for the dashboard and the built-in
  Signal messages. The header `EN / DE` switch updates the interface
  immediately and persists the choice through `api/config.cgi`.
- Built-in, URL-free notification texts for trigger, reset and test events in
  English and German.
- `SIGNAL_MESSAGE_OVERFLOW` and `SIGNAL_MESSAGE_RESET` templates with
  `{SOC}`, `{TRIGGER_SOC}`, `{RESET_SOC}` and `{HOST}` placeholders.
- `notify_signal.sh --test` for credential/delivery checks without touching
  the battery state; `deploy.sh` runs it when notifications are enabled.
- Per-event `SIGNAL_COOLDOWN` (default 3600 s) suppresses duplicate alerts.
- Browser settings drawer for thresholds, Signal phone/UUID, API key and
  inverter address/password. No `.env` editing after the first deployment.
- `web/api/config.cgi` and `web/api/test_signal.cgi` with validation, atomic
  `.env` writes, masked secrets and a same-origin POST check.
- Background test notification from the drawer with an async result toast.
- Saving the settings with Signal enabled immediately sends a verification
  message in the background and reports success or a credential warning.
- `deploy.sh` patches a tclsh-only `.cgi` mapping in
  `/etc/lighttpd/conf.d/cgi.conf` to the POSIX shebang handler on first install.
- Integration coverage for cooldown, `--test`, UTF-8 URL encoding, config
  reading, validation rejection, atomic save and test dispatch.

### Changed

- Project rebrand to **Sentinella**, with the dashboard title, masthead,
  footer, settings feedback and documentation carrying the new identity. The
  Signal Red square remains the visual mark, and all backend paths, CGI
  contracts and `status.json` polling are unchanged.
- Dashboard redesign: warm paper field, full-bleed ultramarine SoC hero, heavy
  Helvetica figures, hairline hysteresis rail with bold threshold labels, stark
  two-tone history chart and a 2×2 telemetry grid. Flat colour blocks replace
  dot badges, glow effects and the live-age indicator; freshness is carried by
  the values and a plain notice strip. The mobile layout stacks the colour
  blocks, keeps 48 px touch targets and pull-to-refresh. The demo mode is
  labelled "Sentinella Preview Data". Settings drawer and API contract are
  unchanged.
- Notification hook is launched with `setsid`/`nohup`, fully detached from the
  cron polling loop.
- Redeployments keep the existing remote `.env` instead of overwriting live
  credentials.
- `deploy.sh` installs the CGI endpoints with mode `755` and probes the
  settings API through lighttpd after copying.
- Legacy `SIGNAL_TEXT_*` variables and `%SOC%`-style placeholders remain
  supported.

### Security

- The settings API never returns `SIGNAL_APIKEY` or `SMA_PASS`; it reports
  only whether a secret is stored. Empty secret fields keep the old value.
- Every value is validated in POSIX shell before it reaches `.env`; the file is
  replaced atomically and stays mode `600`.

## [1.0.0] - 2026-11-06

### Added

- POSIX/BusyBox-compatible `bin/check_soc.sh` core engine.
- SMA WebConnect login, `getValues` and guaranteed logout flow.
- Optional battery charge/discharge power keys for the dashboard.
- Hysteresis with persisted state and an explicit "unknown state" hold.
- Single-instance PID lock with stale-lock recovery.
- Retry, timeout and conservative fault handling.
- Atomic `status.json` publication and history samples.
- Detached CallMeBot Signal notification hook.
- Self-contained dark dashboard with gauge, hysteresis rail and history chart.
- Idempotent ReGa system-variable setup.
- SSH deployment helper using `tar` streaming (no remote `rsync`).
- English and German documentation, protocol notes and troubleshooting guide.
- Mock SMA/ReGa integration test suite.
- Optional Speedwire diagnostic helper under `tools/`.

### Security

- `.env` is ignored by Git and installed with mode `600`.
- Dashboard output contains no credentials or session ids.
- SMA TLS verification is configurable and defaults to the self-signed device setup.
