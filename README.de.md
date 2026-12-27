# Sentinella

![Sentinella: modularer Energie- und Systemmonitor für die CCU3](docs/assets/readme-hero-banner.png)

**Sentinella: ein schlanker Energie- und Systemmonitor für die HomeMatic CCU3.**

Sentinella ist eine POSIX-Shell-Monitoring-Plattform für CCU3 und RaspberryMatic. Eine einzige cron-gesteuerte Engine sammelt Telemetrie von SMA-Speichern, Shelly-EM-Zählern, Renault-E-Tech-Fahrzeugen, dynamischen Stromtarifen, dem CCU3-Host und Open-Meteo-Wetterdaten. Sie veröffentlicht `status.json`, schreibt CCU3-Systemvariablen und versendet zustandsbehaftete Push-Benachrichtigungen. Auf der CCU3 laufen kein Daemon, kein Node.js, kein Python, kein `jq` und kein externes CDN.

## Funktionsumfang

1. **SMA Solar und Heimspeicher (optional)**: SoC, Lade-/Entladeleistung und Überschuss-Signal über HTTPS-WebConnect. `SMA_IP` weglassen oder `SMA_ENABLED=0` setzen für den CCU-Only-Modus.
2. **CCU3-Host-Telemetrie**: Duty Cycle über XML-RPC auf Port `2001`/`2010`, Load, RAM, Uptime.
3. **Shelly-EM-Netztelemetrie**: Netzleistung, Phasenwerte und Energiezähler über lokales HTTP (Gen1 & Gen2/Pro).
4. **Dynamische Stromtarife**: Zero-Config-Stundenpreise über aWATTar (DE/AT) oder Tibber mit API-Token.
5. **EV-Telemetrie** (Renault E-Tech): SoC, Reichweite, Steckerstatus, Ladestatus und Kilometerstand für Zoe, Megane und R5.
6. **Wetter und PV-Prognose**: schlüsselfreies Open-Meteo-Wetter und eine optionale experimentelle Ertragsprognose von forecast.solar.
7. **Zustandsbehaftete Push-Benachrichtigungen**: Signal / CallMeBot mit Hysterese, Cooldowns und Stille beim Erstlauf.
8. **CCU3-Kontakt- & Neigungssensoren**: lokale Abfrage von BidCos-RF / HmIP-RF über ReGaHSS (ohne RF-Duty-Cycle) mit optionalen Nacht-Signal-Alarmen.
9. **Plugin-Manager & konfigurierbare Hero-Kachel**: WebUI-Schalter mit sofortigem Auto-Save; `auto`, `sma`, `ccu` oder `shelly` als primäre Hero-Kachel wählbar.

| Modul | Standard | Daten | Quelle |
|---|---|---|---|
| **SMA-Speicher** (Kern, optional) | aktiv wenn `SMA_IP` gesetzt | SoC, Lade-/Entladeleistung, Überschuss-Signal | HTTPS-WebConnect |
| **CCU3 Health** (`10_ccu_health.sh`) | aktiv | Duty Cycle, Load, RAM, Uptime | `tclrpc.so`-XML-RPC auf `127.0.0.1:2001`, Fallback `2010`; `/proc` |
| **Wetter** (`15_weather.sh`) | aktiv | Temperatur, Luftfeuchte, WMO-Zustand, Wind, Tages-Min/Max | Open-Meteo, ohne API-Schlüssel |
| **Renault E-Tech** (`20_renault_zoe.sh`) | inaktiv bis zur Konfiguration | SoC, Reichweite, Steckerstatus, Ladestatus, Kilometerstand | MY Renault Cloud |
| **Shelly EM** (`25_shelly_em.sh`) | inaktiv bis zur Konfiguration | Netzleistung, Phasenwerte, Energiezähler | Shelly Gen1 & Gen2/Pro lokal über HTTP |
| **PV-Prognose** (`30_forecast_solar.sh`) | inaktiv (experimentell) | Ertrag heute und morgen in `kWh` und `kWh/kWp` | forecast.solar, ohne API-Schlüssel |
| **Dynamischer Stromtarif** (`35_tibber.sh`) | inaktiv bis zur Aktivierung | Stundenpreis, Min/Max/Schnitt | aWATTar (DE/AT, ohne Schlüssel) oder Tibber |
| **CCU3 Sensoren** (`40_ccu_sensors.sh`) | inaktiv bis zur Konfiguration | Kontakt-/Neigungsstatus, Batterie, letzte Änderung, Nacht-Alarme | Lokales ReGaHSS (`127.0.0.1:8181/rega.exe`, 0 % RF) |

Sentinella unterstützt den **CCU-Only-Modus** (`SMA_IP` optional, oder `SMA_ENABLED=0` zum Pausieren der SMA-Abfrage bei Erhalt der Zugangsdaten; blendet die Batteriekacheln **03** und **04** aus) sowie eine **konfigurierbare Hero-Kachel** (`HERO_SOURCE`: `auto`, `sma`, `ccu`, `shelly`) mit sofortigem Auto-Save im Einstellungs-Menü. Alle Status- und JSON-Dateien werden atomar über `.tmp` + `mv -f` geschrieben.

Der Plugin-Manager speichert die Schalter in `config/plugins.env` (`PLUGIN_<NAME>='0|1'`). Die Schalter im Einstellungs-Menü rufen `api/plugin_manager.cgi` auf; der Endpunkt akzeptiert nur bekannte IDs, schreibt die Datei atomar und entfernt die Karte beim Deaktivieren. `web/app.js` filtert die aktuelle Kartenliste sofort, ohne auf den nächsten Lauf zu warten. Zusätzlich beachtet jedes Plugin eine `.disabled`-Datei neben dem Skript.

Aktivierte Plugins laufen automatisch bei jedem `bin/check_soc.sh`-Abruf mit, auch wenn das Auslesen des SMA-Wechselrichters fehlschlägt. Mit `SENTINELLA_RUN_PLUGINS=0` in der Cron-Umgebung lässt sich die Ausführung im Poll-Lauf abschalten. Cloud-Plugins drosseln sich selbst über ihr Abrufintervall (`900` s für Wetter, Renault E-Tech und Stromtarif; `1800` s für forecast.solar), während lokale Plugins (`10_ccu_health.sh`, `40_ccu_sensors.sh`) bei jedem Zwei-Minuten-Lauf aktualisiert werden. Direkte CLI-Aufrufe, das Speichern in den Einstellungen und Plugin-Schalter umgehen die Drosselung. Das Dashboard ist ein abhängigkeitsfreies CSS-Grid mit hellem und dunklem Design, tabellarischen Monospace-Ziffern und sofortigem DE/EN-Wechsel.

## Architektur

- Läuft auf unveränderter CCU3- oder RaspberryMatic-Firmware mit `/bin/sh` (BusyBox `ash`), `curl`, `sed`, `awk` und `lighttpd`.
- Kein Python, Node.js, `jq`, kompiliertes Programm oder externes CDN auf der CCU3.
- Getrennte Bereiche: Root-Backend (`$ADDON_DIR`, Modus `700`) und eigener `lighttpd`-Dokumentenroot (`$WEB_DIR`, Modus `755`).
- CGI-Endpunkte laufen bei Bedarf; zwischen den Abfragen existiert kein dauerhafter Prozess.

### Verzeichnisse

```
┌──────────────────────────────────────────────────────────────────────────────┐
│ HomeMatic CCU3 / RaspberryMatic (Buildroot, BusyBox ash, lighttpd)           │
├──────────────────────────────────────┬───────────────────────────────────────┤
│ Root-Backend ($ADDON_DIR, Modus 700) │ Web-Root ($WEB_DIR, Modus 755)        │
│ /usr/local/addons/sentinella/        │ /usr/local/etc/config/addons/www/     │
│                                      │   sentinella/                         │
│ ├── bin/check_soc.sh (Cron */2 min)  │ ├── index.html, style.css, app.js     │
│ ├── lib/notify_signal.sh             │ ├── status.json (atomar)              │
│ ├── rc.d/sentinella (Boot-Cron-Hook) │ └── api/                              │
│ ├── plugins.d/                       │     ├── config.cgi & settings.cgi     │
│ │   ├── 10_ccu_health.sh             │     ├── plugin_manager.cgi            │
│ │   ├── 15_weather.sh                │     ├── plugins.cgi                   │
│ │   ├── 20_renault_zoe.sh            │     ├── action_zoe.cgi (HVAC aus)     │
│ │   ├── 25_shelly_em.sh              │     ├── test_signal.cgi               │
│ │   ├── 30_forecast_solar.sh         │     ├── test_renault.cgi              │
│ │   ├── 35_tibber.sh                 │     └── update_check.cgi              │
│ │   └── 40_ccu_sensors.sh            │                                       │
│ │   ├── config.env                   │                                       │
│ │   ├── plugins.env                  │                                       │
│ │   └── plugins/*.env                │                                       │
│ └── state/ (Modus 700)               │  Karten:                              │
│     ├── plugins/*.json               │   [ stat ]   [ delta ]   [ list ]     │
│     └── .renault_session (Modus 600) │                                       │
└──────────────────────────────────────┴───────────────────────────────────────┘
```

### Ablauf eines Abrufs

1. `bin/check_soc.sh` lädt `.env`, prüft die Parameter und legt die Sperre in `state/` an.
2. Das Skript meldet sich am Wechselrichter an (`POST /dyn/login.json`, Zugangsdaten über `stdin`), liest SoC und Leistungskanäle und meldet sich ab (`POST /dyn/logout.json`).
3. Ist der Wert keine ganze Zahl zwischen `0` und `100`, endet der Lauf mit Exit-Code `1`; die CCU3-Variablen bleiben unverändert.
4. `SV_Batterie_95_Signal` schaltet ab `THRESHOLD_TRIGGER` (Standard `95`) auf `true`, ab `THRESHOLD_RESET` (Standard `90`) auf `false` und behält dazwischen den vorherigen Zustand.
5. Beide Variablen werden in einem `tclrega.exe`-Aufruf geschrieben. `status.json` wird atomar veröffentlicht; bei einem Schwellenwechsel startet `lib/notify_signal.sh` im Hintergrund.
6. Sofern `SENTINELLA_RUN_PLUGINS=0` nicht gesetzt ist, laufen aktivierte Plugins nach dem Auslösen von Benachrichtigungen (auch bei einem SMA-Fehler). Cloud-Plugins beachten unter `SENTINELLA_FROM_POLL=1` ihr Abrufintervall; jedes Plugin schreibt eine JSON-Karte nach `state/plugins/`.

### Hardware-Korridor

Gemessen mit `BENCHMARK_RUNS=20 ./tools/benchmark_footprint.sh` auf dem Entwicklungsrechner. Die Laufzeiten gelten für lokale Dry-Run- und Mock-Plugin-Läufe ohne Netzwerk-I/O und ohne Schreibzeit auf dem CCU3-Flash.

| Metrik | Messwert / Grenze | Budget | Status |
| :--- | :---: | :---: | :---: |
| **Release-Tarball** (`sentinella-<version>.tar.gz`) | **121 KB** | `<= 200 KB` | Informational |
| **Installationsgröße** | **293 KB** | `<= 400 KB` | **PASS** |
| **Kern-Laufzeit** (`bin/check_soc.sh --dry-run`) | **17 ms** (Mittel aus 5 Läufen) | `<= 150 ms` | **PASS** |
| **Plugin-Laufzeit** (`plugins.d/20_renault_zoe.sh`) | **28 ms** (Mittel aus 5 Läufen) | `<= 250 ms` | **PASS** |
| **Peak-RSS** | **~1,2 MB** auf ash (< 0,25 % von 1 GB) | `<= 2,5 MB` | **PASS** |
| **Funk-/RF-Duty-Cycle** | **0 %** (nur HTTPS und lokales XML-RPC) | `0 % Hard Cap` | **PASS** |

Die Tabelle zeigt Budgets, keine Momentaufnahme. Aktuelle Byte-Zahlen werden mit jedem Release neu gemessen. Die `<= 400 KB`-Grenze ist ein selbst auferlegtes Projekt-Budget, damit das Add-on auf der CCU3-Speicherpartition klein bleibt.

## Voraussetzungen

- **CCU3 / RaspberryMatic:** ReGaHSS auf Port `8181`, Root-SSH oder WebUI-Add-on-Installer und `<= 400 KB` freier Speicher unter `/usr/local/`.
- **SMA-Wechselrichter:** HTTPS-WebConnect von der CCU3 erreichbar, WebUI-Passwort mit Leserechten (`usr` oder `user`) und Batteriekanal `6100_00295A00` (siehe [docs/PROTOCOL.md](docs/PROTOCOL.md)).
- **Arbeitsplatz** für `deploy.sh`, `tools/build_addon.sh` und Tests: `sh`/`bash`, `ssh`, `tar`, `curl`, `openssl`, Python 3.8+.

## Installation

### Variante A: CCU3-Release-Paket

```sh
./tools/build_addon.sh
# Ausgabe: dist/sentinella-1.3.0.tar.gz
```

Das Archiv in der CCU3-WebUI unter **Einstellungen → Systemsteuerung → Zusatzsoftware** hochladen oder per SSH mit `./deploy.sh` installieren.

### Variante B: SSH-Deploy

```sh
git clone https://github.com/czett/sentinella.git
cd sentinella
cp .env.example .env
chmod 600 .env
${EDITOR:-vi} .env
```

Mindestens `SMA_IP` und `SMA_PASS` setzen, dann deployen:

```sh
./deploy.sh -H 192.168.178.10
```

`deploy.sh` kopiert das Add-on nach `/usr/local/addons/sentinella`, installiert die Oberfläche unter `/usr/local/etc/config/addons/www/sentinella/`, setzt die Rechte (`600` für `.env` und Plugin-Konfigurationen, `700` für private Verzeichnisse, `755` für Skripte und CGI), trägt den Zwei-Minuten-Cron-Job ein, legt beide Systemvariablen an und führt einen ersten Lauf aus.

Optionen:

```sh
./deploy.sh --dry-run                  # geplante Schritte anzeigen, nichts ändern
./deploy.sh -H ccu3.local --skip-vars  # Systemvariablen nicht anlegen
./deploy.sh -H ccu3.local --skip-cron  # Cron-Eintrag nicht ändern
```

Cron-Eintrag (`crontab -e`, Vorlage in [`examples/crontab.txt`](examples/crontab.txt)):

```
*/2 * * * * /usr/local/addons/sentinella/bin/check_soc.sh >/dev/null 2>&1
```

`deploy.sh` installiert (sofern `--skip-cron` nicht gesetzt ist) zusätzlich `rc.d/sentinella` nach `/usr/local/etc/config/rc.d/sentinella`, sodass CCU3-Neustarts und Firmware-Updates den Eintrag `*/2 * * * * /usr/local/addons/sentinella/bin/check_soc.sh` idempotent wiederherstellen.

## Dashboard und Einstellungen

Unter `http://<ccu-ip>/addons/sentinella/` erreichbar (`?demo=1` lädt lokale Beispieldaten).

Das Dashboard aktualisiert `status.json` alle 30 Sekunden und zeigt die gewählte Hero-Kachel, Telemetrie-Details, SoC-Verlauf & Systemregister (wenn SMA aktiv ist) sowie Plugin-Karten in einem dreispaltigen Desktop-Raster unter **05 Erweiterungen**. Das SoC-Verlaufs-SVG-Diagramm ist lückenbewusst und unterbricht die Linie bei Abständen von mehr als `900` s (15 Minuten) zwischen aufeinanderfolgenden Messwerten. Das Einstellungs-Menü verwaltet `HERO_SOURCE`, SMA-Aktivierung, Schwellen, CallMeBot, Wechselrichter-Zugang, Shelly EM, dynamische Tarife, CCU3-Sensoren, Renault-Zugang und Plugin-Schalter. Sprachwechsel wirken sofort und werden über `api/config.cgi` gespeichert.

Aufbau von `status.json`:

```json
{
  "schema": 1,
  "ui_language": "de",
  "mode": "sma",
  "sma_configured": true,
  "sma_enabled": true,
  "hero_source": "auto",
  "generated_at": "2026-11-12T12:00:00Z",
  "generated_epoch": 1762603200,
  "host": "192.168.178.123",
  "soc": 91,
  "previous_soc": 92,
  "delta": -1,
  "charging": "discharging",
  "charge_power_w": 0,
  "discharge_power_w": 620,
  "signal": true,
  "signal_state": "held",
  "signal_notifications": true,
  "thresholds": { "trigger": 95, "reset": 90 },
  "variables": { "soc": "SV_Batterie_SoC", "signal": "SV_Batterie_95_Signal" },
  "ccu_status": "ok",
  "history": [{ "t": 1762603200, "soc": 91 }]
}
```

## Schaltlogik

```
SoC
100 ┤
 95 ┤──────────── Ein (Trigger) ───────  → true
 92 ┤            bleibt                   (vorheriger Zustand unverändert)
 90 ┤──────────── Aus (Reset) ─────────  → false
  0 ┤
```

*(Standard: 95/90 %, Schwellen frei über WebUI oder `.env` wählbar, z. B. 90/35 % für PV-Überschussladung).*

Fehlt `state/signal` beim ersten Lauf und liegt der SoC zwischen `THRESHOLD_RESET` und `THRESHOLD_TRIGGER`, bleibt `SV_Batterie_95_Signal` unverändert, bis eine Schwelle erreicht wird.

| Situation | `SV_Batterie_SoC` | `SV_Batterie_95_Signal` | Exit-Code |
|---|---|---|---|
| Gültig `0..100` | aktualisiert | aktualisiert oder gehalten | `0` |
| `null`, fehlend oder außerhalb `0..100` | unverändert | unverändert | `1` |
| Wechselrichter- oder ReGaHSS-Fehler | unverändert | unverändert | `1` |
| Vorheriger Lauf noch aktiv | unverändert | unverändert | `0` |

## Konfiguration (`.env`)

### Wechselrichter

| Schlüssel | Standard | Beschreibung |
|---|---|---|
| `SMA_ENABLED` | `true` | SMA-Abfrage aktivieren/deaktivieren (`false` behält Zugangsdaten und blendet Kacheln 03/04 aus) |
| `SMA_IP` | - | IPv4-Adresse oder Hostname des Wechselrichters (optional im CCU-Only-Modus) |
| `SMA_PORT` | `443` | HTTPS-Port |
| `SMA_ROLE` | `usr` | Benutzerrolle (`usr` oder `user`) |
| `SMA_PASS` | - | Passwort der Wechselrichter-WebUI |
| `BATTERY_SOC_KEY` | `6100_00295A00` | Kanalschlüssel für den Batterie-SoC |
| `BATTERY_CHARGE_POWER_KEY` | `6100_00417800` | Ladeleistung in W (leer deaktiviert) |
| `BATTERY_DISCHARGE_POWER_KEY` | `6100_00417900` | Entladeleistung in W (leer deaktiviert) |
| `SMA_TLS_VERIFY` | `false` | TLS-Zertifikat prüfen (`false` nutzt `curl -k`) |
| `SMA_CONNECT_TIMEOUT` | `5` | Verbindungs-Timeout in Sekunden |
| `SMA_MAX_TIME` | `15` | Gesamt-Timeout pro Anfrage in Sekunden |
| `SMA_RETRIES` | `2` | Login-/Lese-/Logout-Versuche |
| `SMA_RETRY_DELAY` | `5` | Pause zwischen Versuchen in Sekunden |

### CCU3 und Schaltschwellen

| Schlüssel | Standard | Beschreibung |
|---|---|---|
| `CCU_IP` | `127.0.0.1` | CCU3-Adresse |
| `CCU_REGA_PORT` | `8181` | ReGaHSS-HTTP-Port |
| `SV_SOC_NAME` | `SV_Batterie_SoC` | Numerische Systemvariable (`0..100 %`) |
| `SV_SIGNAL_NAME` | `SV_Batterie_95_Signal` | Boolesche Systemvariable |
| `THRESHOLD_TRIGGER` | `95` | Einschaltschwelle in `%` |
| `THRESHOLD_RESET` | `90` | Ausschaltschwelle in `%` |
| `UI_LANGUAGE` | `en` | `en` oder `de` für Oberfläche, Plugin-Karten und Signal-Texte |
| `HERO_SOURCE` | `auto` | Primäre Hero-Kachel: `auto`, `sma`, `ccu` oder `shelly` |
| `HISTORY_WINDOW_HOURS` | `24` | Rollierendes SoC-Verlaufsfenster in Stunden (Standard `86400` s, auf `720` Einträge begrenzt, atomares Schreiben) |

### Signal-Benachrichtigungen

Sentinella nutzt die [CallMeBot-Signal-API](https://www.callmebot.com/blog/free-api-signal-send-messages/):

1. `I allow callmebot to send me messages` per Signal an CallMeBot senden.
2. Die Antwort in das Feld **CallMeBot-Aktivierungsnachricht** im Einstellungs-Menü einfügen. Sentinella liest Signal-UUID und API-Schlüssel aus dem Text.

Testzustellung ohne Änderung des Batteriestatus:

```sh
/usr/local/addons/sentinella/lib/notify_signal.sh --test; echo "exit=$?"
```

## Plugin-Konfiguration

Plugins sind optional. Ein nicht konfiguriertes Plugin endet mit `0`, bevor es eine Netzwerkanfrage stellt. Die Konfiguration liegt in `config/plugins/<name>.env` (Modus `600`), die Schalter in `config/plugins.env`.

### CCU3 Health

Standardmäßig aktiv und rein lokal. Liest den BidCoS-Duty-Cycle über `tclrpc.so`-XML-RPC auf Port `2001`, mit Fallback auf HmIP-Port `2010`; Load, RAM und Uptime kommen aus `/proc`. Antwortet kein XML-RPC-Endpunkt, folgen `CCU_SYSINFO_BIN` (Standard `/bin/hm_sysinfo`) und `CCU_DUTYCYCLE_FILE` (Standard `/var/status/dutycycle`, `/tmp/dutycycle`, `/var/run/dutycycle`).

Der Status-Badge folgt dem Duty Cycle: unter `50 %` OPTIMAL, `50-80 %` WARNING, über `80 %` KRITISCH.

Optionale Einstellungen im Einstellungs-Menü oder in `config/plugins/ccu_health.env` (siehe [`config/plugins/ccu_health.env.example`](config/plugins/ccu_health.env.example)):

| Schlüssel | Standard | Beschreibung |
|---|---|---|
| `CCU_NOTIFY_DC_ENABLED` | `0` | Signal-Warnung senden, sobald der Duty Cycle `CCU_NOTIFY_DC_THRESHOLD` überschreitet |
| `CCU_NOTIFY_DC_THRESHOLD` | `80` | Duty-Cycle-Schwellenwert in Prozent (`0..100`) |
| `CCU_AUTO_ACK_ENABLED` | `0` | Opt-in: quittierbare CCU3-Servicemeldungen regelmäßig über lokales ReGa (`127.0.0.1:8181/tclrega.exe`) bestätigen — entspricht *Alle bestätigen* in der WebUI (`OPERATION_WRITE` oder ohne Trigger-Datenpunkt) |
| `CCU_AUTO_ACK_INTERVAL_MIN` | `120` | Mindestintervall zwischen automatischen Bestätigungen in Minuten (`5..10080`) |

### Wetter (Open-Meteo)

Standardmäßig aktiv. Kein API-Schlüssel. `WEATHER_CITY`, `WEATHER_LAT` und `WEATHER_LON` in `config/plugins/weather.env` setzen, um den Standort zu überschreiben. Fehlt einer der Werte, löst das Plugin ihn einmalig über `https://ipapi.co/json/` auf und speichert das Ergebnis in `weather.env`; explizite Werte aus dem Einstellungs-Menü werden nie ersetzt.

### Shelly EM (`25_shelly_em.sh`)

Standardmäßig deaktiviert; im Einstellungs-Menü aktivieren. Unterstützt Shelly EM (Gen1 `/status`) und Shelly Pro EM / 3EM (Gen2/Pro `/rpc/Shelly.GetStatus`) über lokales HTTP. `SHELLY_IP` (sowie optional `SHELLY_USER` / `SHELLY_PASS`) im Einstellungs-Menü oder in `config/plugins/shelly_em.env` setzen.

### Dynamischer Stromtarif (`35_tibber.sh`)

Standardmäßig deaktiviert; im Einstellungs-Menü aktivieren. Nutzt aWATTar (`awattar_de` oder `awattar_at`) ohne API-Schlüssel oder Tibber, sobald `TIBBER_TOKEN` in `config/plugins/tibber.env` hinterlegt ist. `TARIFF_SURCHARGE_CT` addiert optional Netzentgelte/Steuern in `ct/kWh`.

### CCU3 Kontakt- & Neigungssensoren (`40_ccu_sensors.sh`)

Standardmäßig deaktiviert; im Einstellungs-Menü oder in `config/plugins/ccu_sensors.env` (siehe [`config/plugins/ccu_sensors.env.example`](config/plugins/ccu_sensors.env.example)) aktivieren und konfigurieren. Liest `BidCos-RF`- und `HmIP-RF`-Kontakt-/Neigungssensoren lokal über ReGaHSS (`127.0.0.1:8181/rega.exe`) ohne RF-Duty-Cycle und zeigt eine `stat`-Karte bei einem Sensor oder eine `list`-Karte bei mehreren Sensoren.

| Schlüssel | Standard | Beschreibung |
|---|---|---|
| `CCU_SENSOR_CHANNELS` | - | Kommagetrennte Kanäle (`BidCos-RF.<serial>:<ch>`, `HmIP-RF.<serial>:<ch>` oder `<serial>:<ch>` mit Auto-Erkennung) |
| `CCU_SENSOR_TITLE` | - | Optionaler Kartentitel (Standard: ReGa-Kanalname bei 1 Sensor, sonst `CCU3 SENSORS` / `CCU3 SENSOREN`) |
| `CCU_SENSOR_ALERT_ENABLED` | `false` | Einmalige Signal-Benachrichtigung pro offenem Vorfall innerhalb des Nachtfensters |
| `CCU_SENSOR_ALERT_AFTER` | `20:00` | Beginn des Nacht-Alarmfensters (`HH:MM`; endet um `06:00` am nächsten Morgen) |
| `CCU_SENSOR_ALERT_OPEN_MIN` | `0` | Mindestöffnungsdauer in Minuten vor dem Alarm (`0..1440`; `0` alarmiert beim nächsten Lauf) |
| `CCU_SENSOR_ALERT_NOTIFY_CLOSE` | `false` | Kurze Signal-Bestätigung senden, sobald alle Sensoren wieder geschlossen sind |

Im Einstellungs-Menü stehen der Plugin-Schalter sowie `CCU_SENSOR_CHANNELS`, `CCU_SENSOR_TITLE`, `CCU_SENSOR_ALERT_ENABLED`, `CCU_SENSOR_ALERT_AFTER` und `CCU_SENSOR_ALERT_OPEN_MIN` zur Verfügung.

### PV-Prognose (forecast.solar)

Kein API-Schlüssel. Standardmäßig deaktiviert; im Einstellungs-Menü aktivieren. `FORECAST_LAT`, `FORECAST_LON`, `FORECAST_DEC`, `FORECAST_AZ` und `FORECAST_KWP` in `config/plugins/forecast_solar.env` überschreiben.

### Renault E-Tech

Schreibgeschützte Telemetrie für MY-Renault-E-Tech-Modelle, darunter Megane, Zoe und R5. Standardmäßig deaktiviert; im Einstellungs-Menü aktivieren. `RENAULT_USER`, `RENAULT_PASS` und `RENAULT_VIN` im Einstellungs-Menü oder in `config/plugins/renault.env` (Modus `600`) setzen. Das Plugin speichert Gigya-`id_token` und Kamereon-`accountId` für sechs Stunden in `state/plugins/.renault_session` und erneuert sie bei `401`/`403`.

```sh
/usr/local/addons/sentinella/plugins.d/20_renault_zoe.sh --test; echo "exit=$?"
```

Die Karte zeigt Batterie-SoC, Reichweite, Steckerstatus, Ladestatus und, wenn der Cockpit-Endpunkt ihn liefert, den Kilometerstand. Aktive HVAC-Befehle (`--start-hvac`, `--stop-hvac`, `api/action_zoe.cgi`) liefern derzeit `HVAC feature temporarily disabled`; das Plugin ist schreibgeschützt.

## Fehlerbehebung

Details in [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md). Schnellprüfung auf der CCU3:

```sh
/usr/local/addons/sentinella/bin/check_soc.sh; echo "exit=$?"
tail -n 50 /usr/local/addons/sentinella/state/check_soc.log
logread | grep sentinella
curl -sS -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8181/tclrega.exe
```

| Symptom | Ursache / Lösung |
|---|---|
| `login failed` / `err 401` | `SMA_PASS` und `SMA_ROLE` prüfen; WebUI-Konto eventuell gesperrt. |
| Wiederholte `getValues`-Fehler | Sitzungslimit am Wechselrichter; offene Browser-Sitzungen schließen und doppelte Cron-Einträge prüfen. |
| `no numeric value` | Batterie im Standby oder abweichender Kanalschlüssel; siehe [docs/PROTOCOL.md](docs/PROTOCOL.md). |
| `CCU3 ReGa request failed` | ReGaHSS auf Port `8181` nicht erreichbar oder Systemvariablen fehlen (`sh setup_variables.sh`). |
| Keine Signal-Nachricht | `lib/notify_signal.sh --test` ausführen; `SIGNAL_PHONE` und `SIGNAL_APIKEY` prüfen. |
| Plugin-Karte fehlt | Schalter in `config/plugins.env` prüfen, Plugin direkt ausführen und dessen Exit-Code sowie `state/plugins/` kontrollieren. |

## Optionale HomeKit-Bridge (HAP)

Sentinella bietet eine optionale, eigenständige Rust-Bridge (`musl`) für Apple HomeKit unter `hap-bridge/`. Sie ist standardmäßig deaktiviert (`0 MB` RAM, `0%` CPU; `~1,5 MB` RSS aktiv auf einer CCU3) und wird separat ausgeliefert, damit der Kern unter `400 KB` bleibt. Deployment per `./deploy.sh -H <ccu-ip> --with-hap <pfad-zu-sentinella-hap>` oder Paketierung per `./tools/build_addon.sh --with-hap <pfad>`. Ist die Bridge aktiv, führt der Button **Konfigurieren →** direkt auf der `HOMEKIT BRIDGE`-Kachel zur Konfigurationsseite. Details zu Architektur, Gerätetypen, Pairing, Flash-Schutz und Cross-Compilation stehen in [docs/HOMEKIT.md](docs/HOMEKIT.md).

## Tests und Entwicklung

```sh
sh -n bin/check_soc.sh lib/notify_signal.sh setup_variables.sh \
      rc.d/sentinella rc.d/sentinella-hap \
      plugins.d/10_ccu_health.sh plugins.d/15_weather.sh \
      plugins.d/20_renault_zoe.sh plugins.d/25_shelly_em.sh \
      plugins.d/30_forecast_solar.sh plugins.d/35_tibber.sh \
      plugins.d/40_ccu_sensors.sh \
      web/api/config.cgi web/api/plugin_manager.cgi web/api/plugins.cgi \
      web/api/homekit.cgi web/api/action_zoe.cgi web/api/update_check.cgi \
      tools/benchmark_footprint.sh tools/build_addon.sh
node --check web/app.js
node --check web/homekit.js
./tools/benchmark_footprint.sh
# CCU3-Release-Archiv (dist/sentinella-<version>.tar.gz; optional mit --with-hap)
./tools/build_addon.sh
python3 tests/integration.py
# Optionale HomeKit-Bridge (Rust)
(cd hap-bridge && cargo test && cargo clippy --all-targets -- -D warnings)
```

Optionaler Speedwire-Multicast-Sniffer für den Arbeitsplatz (`239.12.255.254:9524`):

```sh
python3 tools/speedwire_sniffer.py --interface 192.168.178.10 --count 5
```

## Lizenz

MIT (siehe [LICENSE](LICENSE)).
