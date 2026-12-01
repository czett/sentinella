#!/bin/sh
# =============================================================================
#  Sentinella - plugin: CCU3 Contact & Tilt Sensors (40_ccu_sensors.sh)
# =============================================================================
#  Reads BidCoS (BidCos-RF) and Homematic IP (HmIP-RF) contact/tilt sensors
#  locally via ReGaHSS (127.0.0.1:8181/rega.exe) with zero RF Duty Cycle.
#
#  Target : Homematic CCU3 / RaspberryMatic (Buildroot, BusyBox ash)
#  Needs  : /bin/sh, curl, sed, awk, tr, date, mv
#  Install: <addon>/plugins.d/40_ccu_sensors.sh, mode 755, owner root
#  Config : <addon>/config/plugins/ccu_sensors.env
# =============================================================================

PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
export PATH
umask 077

ADDON_DIR=${CCU_SENSORS_ADDON_DIR:-${SMA_MONITOR_ADDON_DIR:-}}
if [ -z "$ADDON_DIR" ]; then
    ADDON_DIR=$(cd "$(dirname "$0")/.." 2>/dev/null && pwd)
fi
[ -n "$ADDON_DIR" ] || ADDON_DIR=/usr/local/addons/sentinella
APP_DIR=$ADDON_DIR
STATE_DIR=${CCU_SENSORS_STATE_DIR:-$APP_DIR/state/plugins}
OUT_FILE=$STATE_DIR/ccu_sensors.json
ALERT_STATE_FILE=$STATE_DIR/.ccu_sensors_alert_state

# ---------------------------------------------------------------------------
# Plugin Manager Execution Guard (config/plugins.env or .disabled marker)
# ---------------------------------------------------------------------------
PLUGIN_CCU_SENSORS=0
for _pm_env in \
    "${SENTINELLA_PLUGINS_ENV:-}" \
    "$ADDON_DIR/config/plugins.env" \
    /usr/local/addons/sentinella/config/plugins.env
do
    if [ -n "$_pm_env" ] && [ -r "$_pm_env" ]; then
        # shellcheck source=/dev/null
        . "$_pm_env" 2>/dev/null || true
        break
    fi
done
case "${PLUGIN_CCU_SENSORS:-0}" in
    0|false|FALSE|off|OFF|no|NO)
        rm -f "$OUT_FILE" 2>/dev/null || true
        exit 0
        ;;
esac
if [ -f "$ADDON_DIR/plugins.d/40_ccu_sensors.sh.disabled" ]; then
    rm -f "$OUT_FILE" 2>/dev/null || true
    exit 0
fi

# ---------------------------------------------------------------------------
# UI Language & Localized String Maps (DE / EN)
# ---------------------------------------------------------------------------
load_ui_language() {
    _lang=${UI_LANGUAGE:-}
    if [ -z "$_lang" ]; then
        for _env_cand in \
            "${SMA_MONITOR_ENV:-}" \
            "$ADDON_DIR/config/config.env" \
            "$ADDON_DIR/.env" \
            "$ADDON_DIR/config.env" \
            /usr/local/addons/sentinella/config/config.env \
            /usr/local/addons/sentinella/.env
        do
            [ -n "$_env_cand" ] && [ -r "$_env_cand" ] || continue
            _raw=$(sed -n 's/^[[:space:]]*UI_LANGUAGE[[:space:]]*=[[:space:]]*//p' "$_env_cand" 2>/dev/null | tail -n 1)
            _raw=$(printf '%s' "$_raw" | sed -e "s/^['\"]//" -e "s/['\"][[:space:]]*$//")
            if [ -n "$_raw" ]; then
                _lang=$_raw
                break
            fi
        done
    fi
    case "$_lang" in
        en|EN|en_US|en-US|en_GB|en-GB) UI_LANGUAGE=en ;;
        *) UI_LANGUAGE=de ;;
    esac
}

load_ui_language

# ---------------------------------------------------------------------------
# Configuration (first readable file wins)
# ---------------------------------------------------------------------------
CCU_SENSOR_CHANNELS=
CCU_SENSOR_TITLE=

CONFIG_FILE=${CCU_SENSORS_ENV:-}
if [ -z "$CONFIG_FILE" ]; then
    for _candidate in \
        "$ADDON_DIR/config/plugins/ccu_sensors.env" \
        /usr/local/addons/sentinella/config/plugins/ccu_sensors.env
    do
        if [ -r "$_candidate" ]; then
            CONFIG_FILE=$_candidate
            break
        fi
    done
fi
if [ -n "$CONFIG_FILE" ] && [ -r "$CONFIG_FILE" ]; then
    chmod 600 "$CONFIG_FILE" 2>/dev/null || true
    # shellcheck source=/dev/null
    . "$CONFIG_FILE" 2>/dev/null || true
fi

# ---------------------------------------------------------------------------
# Alert settings (open incident notifications)
# ---------------------------------------------------------------------------
CCU_SENSOR_ALERT_ENABLED=${CCU_SENSOR_ALERT_ENABLED:-false}
CCU_SENSOR_ALERT_AFTER=${CCU_SENSOR_ALERT_AFTER:-20:00}
CCU_SENSOR_ALERT_OPEN_MIN=${CCU_SENSOR_ALERT_OPEN_MIN:-0}
CCU_SENSOR_ALERT_NOTIFY_CLOSE=${CCU_SENSOR_ALERT_NOTIFY_CLOSE:-false}

case "$CCU_SENSOR_ALERT_ENABLED" in
    1|true|TRUE|on|ON|yes|YES) CCU_SENSOR_ALERT_ENABLED=true ;;
    *) CCU_SENSOR_ALERT_ENABLED=false ;;
esac
case "$CCU_SENSOR_ALERT_NOTIFY_CLOSE" in
    1|true|TRUE|on|ON|yes|YES) CCU_SENSOR_ALERT_NOTIFY_CLOSE=true ;;
    *) CCU_SENSOR_ALERT_NOTIFY_CLOSE=false ;;
esac
case "$CCU_SENSOR_ALERT_AFTER" in
    [01][0-9]:[0-5][0-9]|2[0-3]:[0-5][0-9]) ;;
    *) CCU_SENSOR_ALERT_AFTER=20:00 ;;
esac
case "$CCU_SENSOR_ALERT_OPEN_MIN" in
    ''|*[!0-9]*) CCU_SENSOR_ALERT_OPEN_MIN=0 ;;
    *) [ "$CCU_SENSOR_ALERT_OPEN_MIN" -le 1440 ] || CCU_SENSOR_ALERT_OPEN_MIN=0 ;;
esac

case "${UI_LANGUAGE:-}" in
    en|EN|en_US|en-US|en_GB|en-GB) UI_LANGUAGE=en ;;
    *) UI_LANGUAGE=de ;;
esac

if [ "$UI_LANGUAGE" = "en" ]; then
    I18N_DEFAULT_TITLE="CCU3 SENSORS"
    I18N_OPEN="OPEN"
    I18N_CLOSED="CLOSED"
    I18N_ALL_CLOSED="ALL CLOSED"
    I18N_LAST_CHANGE="LAST CHANGE"
    I18N_BATTERY="BATTERY"
    I18N_BAT_OK="OK"
    I18N_BAT_LOW="LOW"
    I18N_CHANNEL="CHANNEL"
    I18N_NOT_CONFIGURED="Not configured"
    I18N_UNREACHABLE="ReGaHSS unreachable"
    I18N_ALERT_OPEN_ONE="Sentinella: %s has been open since %s."
    I18N_ALERT_OPEN_MANY="Sentinella: %s have been open since %s."
    I18N_ALERT_CLOSED_ONE="Sentinella: %s is closed again."
    I18N_ALERT_CLOSED_MANY="Sentinella: %s are closed again."
else
    I18N_DEFAULT_TITLE="CCU3 SENSOREN"
    I18N_OPEN="OFFEN"
    I18N_CLOSED="ZU"
    I18N_ALL_CLOSED="ALLE ZU"
    I18N_LAST_CHANGE="LETZTE ÄNDERUNG"
    I18N_BATTERY="BATTERIE"
    I18N_BAT_OK="OK"
    I18N_BAT_LOW="SCHWACH"
    I18N_CHANNEL="KANAL"
    I18N_NOT_CONFIGURED="Nicht konfiguriert"
    I18N_UNREACHABLE="ReGaHSS nicht erreichbar"
    I18N_ALERT_OPEN_ONE="Sentinella: %s ist seit %s offen."
    I18N_ALERT_OPEN_MANY="Sentinella: %s sind seit %s offen."
    I18N_ALERT_CLOSED_ONE="Sentinella: %s ist wieder geschlossen."
    I18N_ALERT_CLOSED_MANY="Sentinella: %s sind wieder geschlossen."
fi

cleanup() {
    rm -f "$OUT_FILE.tmp.$$" "$ALERT_STATE_FILE.tmp.$$" 2>/dev/null || true
}
trap cleanup EXIT HUP INT TERM

log() {
    _log_ts=$(date '+%Y-%m-%d %H:%M:%S' 2>/dev/null)
    [ -n "$_log_ts" ] || _log_ts=-
    printf '%s %s\n' "$_log_ts" "$*" >&2
    if command -v logger >/dev/null 2>&1; then
        logger -t sentinella_ccu_sensors "$*" 2>/dev/null || true
    fi
}

mkdir -p "$STATE_DIR" 2>/dev/null || exit 0
chmod 755 "$STATE_DIR" 2>/dev/null || true

write_json() {
    _tmp="$OUT_FILE.tmp.$$"
    printf '%s\n' "$1" > "$_tmp" 2>/dev/null || { rm -f "$_tmp" 2>/dev/null || true; return 1; }
    chmod 644 "$_tmp" 2>/dev/null || true
    mv -f "$_tmp" "$OUT_FILE" 2>/dev/null || { rm -f "$_tmp" 2>/dev/null || true; return 1; }
}

json_escape() {
    printf '%s' "$1" | awk '
    BEGIN { RS = "\001" }
    {
        gsub(/\\/, "\\\\")
        gsub(/"/, "\\\"")
        gsub(/\r/, "")
        gsub(/\n/, " ")
        gsub(/\t/, " ")
        printf "%s", $0
    }'
}

NOW_ISO=$(date -u '+%Y-%m-%dT%H:%M:%SZ' 2>/dev/null || printf '')
TITLE_TRIMMED=$(printf '%s' "${CCU_SENSOR_TITLE:-}" | sed 's/^[[:space:]]*//;s/[[:space:]]*$//')
CARD_TITLE_DEFAULT=${TITLE_TRIMMED:-$I18N_DEFAULT_TITLE}
CARD_TITLE_DEFAULT_ESC=$(json_escape "$CARD_TITLE_DEFAULT")

# ---------------------------------------------------------------------------
# Parse & validate channels (defense in depth against ReGa script injection)
# ---------------------------------------------------------------------------
is_valid_channel() {
    _ch=$1
    case "$_ch" in
        BidCos-RF.*) _rest=${_ch#BidCos-RF.} ;;
        HmIP-RF.*)   _rest=${_ch#HmIP-RF.} ;;
        *)           _rest=$_ch ;;
    esac
    case "$_rest" in
        *:*)
            _ser=${_rest%%:*}
            _num=${_rest#*:}
            ;;
        *) return 1 ;;
    esac
    case "$_ser" in
        ''|*[!A-Za-z0-9_-]*) return 1 ;;
    esac
    case "$_num" in
        ''|*[!0-9]*) return 1 ;;
    esac
    return 0
}

REGA_SCRIPT=""
CHAN_COUNT=0
_old_ifs=$IFS
IFS=','
for _raw_ch in ${CCU_SENSOR_CHANNELS:-}; do
    _ch=$(printf '%s' "$_raw_ch" | sed 's/^[[:space:]]*//;s/[[:space:]]*$//')
    [ -n "$_ch" ] || continue
    is_valid_channel "$_ch" || continue

    case "$_ch" in
        BidCos-RF.*)
            _iface="BidCos-RF"
            _addr=${_ch#BidCos-RF.}
            _ser=${_addr%%:*}
            _explicit=1
            ;;
        HmIP-RF.*)
            _iface="HmIP-RF"
            _addr=${_ch#HmIP-RF.}
            _ser=${_addr%%:*}
            _explicit=1
            ;;
        *)
            _iface=""
            _addr=$_ch
            _ser=${_addr%%:*}
            _explicit=0
            ;;
    esac

    if [ "$_explicit" -eq 1 ]; then
        REGA_SCRIPT="${REGA_SCRIPT}var dpS${CHAN_COUNT}=dom.GetObject(\"${_iface}.${_addr}.STATE\");if(dpS${CHAN_COUNT}){var chO${CHAN_COUNT}=dom.GetObject(dpS${CHAN_COUNT}.Channel());var chN${CHAN_COUNT}=\"\";if(chO${CHAN_COUNT}){chN${CHAN_COUNT}=chO${CHAN_COUNT}.Name();}var dpB${CHAN_COUNT}=dom.GetObject(\"${_iface}.${_ser}:0.LOWBAT\");var bV${CHAN_COUNT}=\"0\";if(dpB${CHAN_COUNT}){bV${CHAN_COUNT}=dpB${CHAN_COUNT}.Value();}WriteLine(\"SENSOR|${CHAN_COUNT}|${_iface}.${_addr}|\"#chN${CHAN_COUNT}#\"|\"#dpS${CHAN_COUNT}.Value()#\"|\"#dpS${CHAN_COUNT}.Timestamp()#\"|\"#bV${CHAN_COUNT});}else{WriteLine(\"SENSOR|${CHAN_COUNT}|${_iface}.${_addr}||MISSING||0\");}
"
    else
        REGA_SCRIPT="${REGA_SCRIPT}var if${CHAN_COUNT}=\"BidCos-RF\";var dpS${CHAN_COUNT}=dom.GetObject(\"BidCos-RF.${_addr}.STATE\");if(!dpS${CHAN_COUNT}){if${CHAN_COUNT}=\"HmIP-RF\";dpS${CHAN_COUNT}=dom.GetObject(\"HmIP-RF.${_addr}.STATE\");}if(dpS${CHAN_COUNT}){var chO${CHAN_COUNT}=dom.GetObject(dpS${CHAN_COUNT}.Channel());var chN${CHAN_COUNT}=\"\";if(chO${CHAN_COUNT}){chN${CHAN_COUNT}=chO${CHAN_COUNT}.Name();}var dpB${CHAN_COUNT}=dom.GetObject(if${CHAN_COUNT}#\".${_ser}:0.LOWBAT\");var bV${CHAN_COUNT}=\"0\";if(dpB${CHAN_COUNT}){bV${CHAN_COUNT}=dpB${CHAN_COUNT}.Value();}WriteLine(\"SENSOR|${CHAN_COUNT}|\"#if${CHAN_COUNT}#\".${_addr}|\"#chN${CHAN_COUNT}#\"|\"#dpS${CHAN_COUNT}.Value()#\"|\"#dpS${CHAN_COUNT}.Timestamp()#\"|\"#bV${CHAN_COUNT});}else{WriteLine(\"SENSOR|${CHAN_COUNT}|${_addr}||MISSING||0\");}
"
    fi
    CHAN_COUNT=$((CHAN_COUNT + 1))
done
IFS=$_old_ifs

if [ "$CHAN_COUNT" -eq 0 ]; then
    write_json "{\"id\":\"ccu_sensors\",\"layout\":\"stat\",\"title\":\"$CARD_TITLE_DEFAULT_ESC\",\"status_badge\":\"SETUP\",\"status_color\":\"neutral\",\"timestamp\":\"$NOW_ISO\",\"primary\":{\"value\":\"--\",\"unit\":\"\",\"label\":\"STATUS\"},\"secondary_metrics\":[{\"label\":\"$I18N_CHANNEL\",\"value\":\"$I18N_NOT_CONFIGURED\"}]}"
    exit 0
fi

# ---------------------------------------------------------------------------
# Open-incident alert state machine (stateful, once per open incident)
# ---------------------------------------------------------------------------
is_uint_local() {
    case "$1" in
        ''|*[!0-9]*) return 1 ;;
    esac
    return 0
}

hm_to_min() {
    _hm_h=${1%%:*}
    _hm_m=${1#*:}
    _hm_h=${_hm_h#0}
    _hm_m=${_hm_m#0}
    [ -n "$_hm_h" ] || _hm_h=0
    [ -n "$_hm_m" ] || _hm_m=0
    printf '%s' "$((_hm_h * 60 + _hm_m))"
}

sensor_ts_epoch() {
    case "$1" in
        [0-9][0-9][0-9][0-9]-[01][0-9]-[0-3][0-9]\ [0-2][0-9]:[0-5][0-9]:[0-5][0-9]) ;;
        *) return 1 ;;
    esac
    _ts_e=$(date -d "$1" +%s 2>/dev/null) || return 1
    is_uint_local "$_ts_e" || return 1
    printf '%s' "$_ts_e"
}

send_sensor_message() {
    _ssm_text=$1
    for _ssm_cand in \
        "${NOTIFY_SIGNAL_SCRIPT:-}" \
        "$ADDON_DIR/lib/notify_signal.sh" \
        "$APP_DIR/lib/notify_signal.sh" \
        /usr/local/addons/sentinella/lib/notify_signal.sh
    do
        [ -n "$_ssm_cand" ] || continue
        if [ -x "$_ssm_cand" ]; then
            "$_ssm_cand" --message "$_ssm_text" >/dev/null 2>&1
            return $?
        fi
        if [ -f "$_ssm_cand" ]; then
            sh "$_ssm_cand" --message "$_ssm_text" >/dev/null 2>&1
            return $?
        fi
    done
    return 1
}

write_alert_marker() {
    _wam_now=${1:-0}
    mkdir -p "$STATE_DIR" 2>/dev/null || return 1
    if printf '%s\n' "$_wam_now" > "$ALERT_STATE_FILE.tmp.$$" 2>/dev/null \
        && mv -f "$ALERT_STATE_FILE.tmp.$$" "$ALERT_STATE_FILE" 2>/dev/null; then
        chmod 600 "$ALERT_STATE_FILE" 2>/dev/null || true
        return 0
    fi
    rm -f "$ALERT_STATE_FILE.tmp.$$" 2>/dev/null || true
    return 1
}

check_sensor_alerts() {
    [ "$CCU_SENSOR_ALERT_ENABLED" = "true" ] || return 0

    _alert_now=$(date +%s 2>/dev/null)
    is_uint_local "$_alert_now" || return 0

    _alert_rows=$(printf '%s\n' "$RAW_RESP" | awk -F'|' '
        /^SENSOR\|/ {
            name = $4; state = $5; ts = $6; addr = $3
            gsub(/\r/, "", name); gsub(/\r/, "", state)
            gsub(/\r/, "", ts); gsub(/\r/, "", addr)
            printf "%s|%s|%s|%s\n", name, state, ts, addr
        }')

    _open_count=0
    _missing_count=0
    _eligible=0
    _open_names=
    _all_names=
    _total=0
    _earliest_epoch=
    _earliest_hm=

    while IFS='|' read -r _s_name _s_state _s_ts _s_addr; do
        [ -n "$_s_name$_s_state$_s_ts$_s_addr" ] || continue
        _total=$((_total + 1))
        [ -n "$_s_name" ] || _s_name=$_s_addr
        if [ -n "$_all_names" ]; then
            _all_names="$_all_names, $_s_name"
        else
            _all_names=$_s_name
        fi

        if [ "$_s_state" = "MISSING" ]; then
            _missing_count=$((_missing_count + 1))
            continue
        fi

        _s_state_lc=$(printf '%s' "$_s_state" | tr 'A-Z' 'a-z')
        case "$_s_state_lc" in
            ''|false|0|null|closed|zu) continue ;;
        esac

        _open_count=$((_open_count + 1))
        if [ -n "$_open_names" ]; then
            _open_names="$_open_names, $_s_name"
        else
            _open_names=$_s_name
        fi

        _s_epoch=$(sensor_ts_epoch "$_s_ts" 2>/dev/null) || _s_epoch=
        if [ -n "$_s_epoch" ]; then
            if [ "$_alert_now" -ge "$_s_epoch" ]; then
                _s_age=$((_alert_now - _s_epoch))
            else
                _s_age=0
            fi
            if [ "$_s_age" -ge "$((CCU_SENSOR_ALERT_OPEN_MIN * 60))" ]; then
                _eligible=1
            fi
            if [ -z "$_earliest_epoch" ] || [ "$_s_epoch" -lt "$_earliest_epoch" ]; then
                _earliest_epoch=$_s_epoch
                _s_time=${_s_ts#* }
                _earliest_hm=${_s_time%:*}
            fi
        else
            # An unparseable ReGa timestamp must not silence an alert.
            _eligible=1
        fi
    done <<EOF
$_alert_rows
EOF

    # All configured sensors closed (no missing/offline rows): re-arm for the
    # next incident and optionally confirm the closure.
    if [ "$_open_count" -eq 0 ]; then
        if [ "$_missing_count" -eq 0 ] && [ -f "$ALERT_STATE_FILE" ]; then
            if [ "$CCU_SENSOR_ALERT_NOTIFY_CLOSE" = "true" ] && [ -n "$_all_names" ]; then
                if [ "$_total" -eq 1 ]; then
                    _close_msg=$(printf "$I18N_ALERT_CLOSED_ONE" "$_all_names")
                else
                    _close_msg=$(printf "$I18N_ALERT_CLOSED_MANY" "$_all_names")
                fi
                send_sensor_message "$_close_msg" || true
            fi
            rm -f "$ALERT_STATE_FILE" "$ALERT_STATE_FILE.tmp.$$" 2>/dev/null || true
        fi
        return 0
    fi

    # Alert window: from CCU_SENSOR_ALERT_AFTER until 06:00 the next morning.
    _alert_now_hm=$(date +%H:%M 2>/dev/null)
    _alert_now_min=$(hm_to_min "$_alert_now_hm")
    _alert_start_min=$(hm_to_min "$CCU_SENSOR_ALERT_AFTER")
    _alert_in_window=0
    if [ "$_alert_start_min" -ge 360 ]; then
        if [ "$_alert_now_min" -ge "$_alert_start_min" ] || [ "$_alert_now_min" -lt 360 ]; then
            _alert_in_window=1
        fi
    else
        if [ "$_alert_now_min" -ge "$_alert_start_min" ] && [ "$_alert_now_min" -lt 360 ]; then
            _alert_in_window=1
        fi
    fi
    [ "$_alert_in_window" = "1" ] || return 0

    # Already alerted for this incident.
    [ -f "$ALERT_STATE_FILE" ] && return 0
    [ "$_eligible" = "1" ] || return 0

    [ -n "$_earliest_hm" ] || _earliest_hm=$_alert_now_hm
    if [ "$_open_count" -eq 1 ]; then
        _alert_msg=$(printf "$I18N_ALERT_OPEN_ONE" "$_open_names" "$_earliest_hm")
    else
        _alert_msg=$(printf "$I18N_ALERT_OPEN_MANY" "$_open_names" "$_earliest_hm")
    fi

    if send_sensor_message "$_alert_msg"; then
        log "open sensor alert sent: $_alert_msg"
    else
        log "WARNING: open sensor alert could not be sent: $_alert_msg"
    fi
    # Mark the incident even after a failed send: notify_signal already
    # retried, and repeated plugin runs must not spam the gateway.
    write_alert_marker "$_alert_now" || \
        log "WARNING: cannot persist alert marker $ALERT_STATE_FILE"
    return 0
}


# ---------------------------------------------------------------------------
# Query ReGaHSS locally (127.0.0.1:8181/rega.exe)
# ---------------------------------------------------------------------------
REGA_URL=${CCU_REGA_URL:-http://127.0.0.1:8181/rega.exe}
RAW_RESP=$(printf '%s' "$REGA_SCRIPT" | curl -fsS --connect-timeout 3 --max-time 8 -X POST \
    -H "Content-Type: application/x-www-form-urlencoded" \
    --data-binary @- "$REGA_URL" 2>/dev/null || true)

if [ -z "$RAW_RESP" ]; then
    write_json "{\"id\":\"ccu_sensors\",\"layout\":\"stat\",\"title\":\"$CARD_TITLE_DEFAULT_ESC\",\"status_badge\":\"OFFLINE\",\"status_color\":\"red\",\"timestamp\":\"$NOW_ISO\",\"primary\":{\"value\":\"--\",\"unit\":\"\",\"label\":\"STATUS\"},\"secondary_metrics\":[{\"label\":\"STATUS\",\"value\":\"$I18N_UNREACHABLE\"}]}"
    exit 0
fi

# ---------------------------------------------------------------------------
# Build Adaptive JSON Card (1 channel -> stat, 2+ channels -> list)
# ---------------------------------------------------------------------------
CARD_JSON=$(printf '%s\n' "$RAW_RESP" | awk -F'|' \
    -v count="$CHAN_COUNT" \
    -v now_iso="$NOW_ISO" \
    -v title_override="$TITLE_TRIMMED" \
    -v default_title="$I18N_DEFAULT_TITLE" \
    -v txt_open="$I18N_OPEN" \
    -v txt_closed="$I18N_CLOSED" \
    -v txt_all_closed="$I18N_ALL_CLOSED" \
    -v txt_last_change="$I18N_LAST_CHANGE" \
    -v txt_battery="$I18N_BATTERY" \
    -v txt_bat_ok="$I18N_BAT_OK" \
    -v txt_bat_low="$I18N_BAT_LOW" \
    -v txt_channel="$I18N_CHANNEL" '
function jesc(s) {
    gsub(/\\/, "\\\\", s)
    gsub(/"/, "\\\"", s)
    gsub(/\r/, "", s)
    gsub(/\n/, " ", s)
    gsub(/\t/, " ", s)
    return s
}
function is_open_val(v) {
    v_lc = tolower(v)
    if (v_lc == "" || v_lc == "false" || v_lc == "0" || v_lc == "null") return 0
    return 1
}
BEGIN { n = 0 }
/^SENSOR\|/ {
    idx = $2 + 0
    addr[n] = $3
    name[n] = $4
    state[n] = $5
    ts[n] = $6
    lowbat[n] = $7
    n++
}
END {
    if (n == 0) {
        printf "{\"id\":\"ccu_sensors\",\"layout\":\"stat\",\"title\":\"%s\",\"status_badge\":\"OFFLINE\",\"status_color\":\"red\",\"timestamp\":\"%s\",\"primary\":{\"value\":\"--\",\"unit\":\"\",\"label\":\"STATUS\"},\"secondary_metrics\":[{\"label\":\"STATUS\",\"value\":\"Parse error\"}]}\n", jesc(title_override != "" ? title_override : default_title), jesc(now_iso)
        exit 0
    }
    if (count == 1 || n == 1) {
        ch_addr = addr[0]
        ch_name = (name[0] != "") ? name[0] : ch_addr
        card_title = (title_override != "") ? title_override : ch_name
        if (state[0] == "MISSING") {
            badge = "OFFLINE"
            color = "neutral"
            pri_val = "--"
            ts_str = "--"
            bat_str = "--"
        } else {
            if (is_open_val(state[0])) {
                badge = txt_open
                color = "red"
                pri_val = txt_open
            } else {
                badge = txt_closed
                color = "green"
                pri_val = txt_closed
            }
            ts_str = (ts[0] != "") ? ts[0] : "--"
            bat_str = is_open_val(lowbat[0]) ? txt_bat_low : txt_bat_ok
        }
        printf "{\"id\":\"ccu_sensors\",\"layout\":\"stat\",\"title\":\"%s\",\"status_badge\":\"%s\",\"status_color\":\"%s\",\"timestamp\":\"%s\",\"primary\":{\"value\":\"%s\",\"unit\":\"\",\"label\":\"STATUS\"},\"secondary_metrics\":[{\"label\":\"%s\",\"value\":\"%s\"},{\"label\":\"%s\",\"value\":\"%s\"},{\"label\":\"%s\",\"value\":\"%s\"}]}\n",
            jesc(card_title), jesc(badge), color, jesc(now_iso), jesc(pri_val),
            jesc(txt_last_change), jesc(ts_str),
            jesc(txt_battery), jesc(bat_str),
            jesc(txt_channel), jesc(ch_addr)
    } else {
        open_cnt = 0
        metrics_json = ""
        for (i = 0; i < n; i++) {
            row_label = (name[i] != "") ? name[i] : addr[i]
            if (state[i] == "MISSING") {
                row_val = "OFFLINE"
            } else if (is_open_val(state[i])) {
                row_val = txt_open
                open_cnt++
            } else {
                row_val = txt_closed
            }
            if (i > 0) metrics_json = metrics_json ","
            metrics_json = metrics_json sprintf("{\"label\":\"%s\",\"value\":\"%s\"}", jesc(row_label), jesc(row_val))
        }
        card_title = (title_override != "") ? title_override : default_title
        if (open_cnt > 0) {
            badge = sprintf("%d %s", open_cnt, txt_open)
            color = "red"
        } else {
            badge = txt_all_closed
            color = "green"
        }
        printf "{\"id\":\"ccu_sensors\",\"layout\":\"list\",\"title\":\"%s\",\"status_badge\":\"%s\",\"status_color\":\"%s\",\"timestamp\":\"%s\",\"secondary_metrics\":[%s]}\n",
            jesc(card_title), jesc(badge), color, jesc(now_iso), metrics_json
    }
}')

write_json "$CARD_JSON" || exit 1
check_sensor_alerts
exit 0
