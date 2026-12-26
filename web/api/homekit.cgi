#!/bin/sh
# =============================================================================
#  Sentinella - HomeKit Bridge (HAP) API (CGI)
# =============================================================================
#  BusyBox ash only: no jq, no python, no external JSON library.
#  Reads/writes HomeKit bridge status, ReGaHSS device discovery, and opt-in
#  channel whitelist with strict validation, CSRF protection, symlink checks,
#  and atomic 600 writes.
#
#  Security invariant: Ed25519 keypairs and controller pairing LTPKs stored
#  under state/hap/ are NEVER emitted by this endpoint.
#
#  Endpoints:
#    GET  /addons/sentinella/api/homekit.cgi[?action=status]
#    GET  /addons/sentinella/api/homekit.cgi?action=devices
#    POST /addons/sentinella/api/homekit.cgi
#         {"action":"save_whitelist","channels":[{"address":"...","name":"...","kind":"contact","dimmable":false}]}
#         {"action":"reload"}
#         {"action":"reset_pairing"}
#         {"action":"start"}
#         {"action":"stop"}
# =============================================================================

PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
export PATH
umask 077
set -f

SCRIPT_DIR=$(cd "$(dirname "$0")" 2>/dev/null && pwd)
[ -n "$SCRIPT_DIR" ] || SCRIPT_DIR=.

resolve_addon_dir() {
    _dir=${SENTINELLA_ADDON_DIR:-${SMA_MONITOR_ADDON_DIR:-}}
    if [ -z "$_dir" ] && [ -r "$SCRIPT_DIR/addon_dir" ]; then
        _dir=$(sed -n '1p' "$SCRIPT_DIR/addon_dir" 2>/dev/null)
    fi
    if [ -z "$_dir" ]; then
        _candidate=$(cd "$SCRIPT_DIR/../.." 2>/dev/null && pwd)
        if [ -n "$_candidate" ] && [ -d "$_candidate/state" ]; then
            _dir=$_candidate
        fi
    fi
    case "$_dir" in
        /?*) ;;
        *) _dir=/usr/local/addons/sentinella ;;
    esac
    case "$_dir" in
        *..*) _dir=/usr/local/addons/sentinella ;;
    esac
    printf '%s\n' "$_dir"
}

ADDON_DIR=$(resolve_addon_dir)
HAP_BIN=${SENTINELLA_HAP_BIN:-$ADDON_DIR/bin/sentinella-hap}
HAP_RCD=${SENTINELLA_HAP_RCD:-/usr/local/etc/config/rc.d/sentinella-hap}
if [ ! -x "$HAP_RCD" ] && [ -x "$ADDON_DIR/rc.d/sentinella-hap" ]; then
    HAP_RCD="$ADDON_DIR/rc.d/sentinella-hap"
fi
PLUGINS_ENV=${SENTINELLA_PLUGINS_ENV:-$ADDON_DIR/config/plugins.env}
STATE_DIR=$ADDON_DIR/state
HAP_STATE_DIR=${SENTINELLA_HAP_STATE_DIR:-$STATE_DIR/hap}
HAP_RUN_DIR=${SENTINELLA_HAP_RUN_DIR:-/tmp/sentinella-hap}
CONFIG_JSON="$HAP_STATE_DIR/config.json"
WHITELIST_JSON="$HAP_STATE_DIR/whitelist.json"
PAIRINGS_DIR="$HAP_STATE_DIR/pairings"
RUN_STATUS_JSON="$HAP_RUN_DIR/status.json"
PID_FILE="$HAP_RUN_DIR/sentinella-hap.pid"
PLUGIN_CARD_JSON="$STATE_DIR/plugins/homekit.json"
LOCK_DIR="$HAP_STATE_DIR/.whitelist.lock"
REGA_URL=${CCU_REGA_URL:-http://127.0.0.1:8181/rega.exe}
MAX_ACCESSORIES=149

headers() {
    [ -n "$1" ] && printf 'Status: %s\r\n' "$1"
    printf 'Content-Type: application/json; charset=utf-8\r\n'
    printf 'Cache-Control: no-store, max-age=0\r\n'
    printf 'Pragma: no-cache\r\n'
    printf 'X-Content-Type-Options: nosniff\r\n'
    printf 'Referrer-Policy: same-origin\r\n\r\n'
}

fail() {
    headers "$1"
    printf '{"ok":false,"error":"%s"}\n' "$2"
    exit 0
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
        gsub(/[[:cntrl:]]/, "")
        printf "%s", $0
    }'
}

is_same_origin() {
    _ct=$(printf '%s' "${CONTENT_TYPE:-}" | tr '[:upper:]' '[:lower:]')
    case "$_ct" in
        application/json|application/json\;*|application/json\ *) ;;
        *) fail "400 Bad Request" "Content-Type must be application/json." ;;
    esac

    _host=$(printf '%s' "${HTTP_HOST:-}" | tr '[:upper:]' '[:lower:]')
    case "$_host" in
        *:80) _host_http=${_host%:80}; _host_https=$_host ;;
        *:443) _host_http=$_host; _host_https=${_host%:443} ;;
        *) _host_http=$_host; _host_https=$_host ;;
    esac

    if [ -n "${HTTP_ORIGIN:-}" ]; then
        [ -n "$_host" ] || fail "403 Forbidden" "Cross-origin request rejected."
        _origin=$(printf '%s' "$HTTP_ORIGIN" | tr '[:upper:]' '[:lower:]')
        _origin=${_origin%/}
        case "$_origin" in
            http://*:80) _origin=${_origin%:80} ;;
            https://*:443) _origin=${_origin%:443} ;;
        esac
        case "$_origin" in
            "http://$_host"|"http://$_host_http"|"https://$_host"|"https://$_host_https") return 0 ;;
        esac
        fail "403 Forbidden" "Cross-origin request rejected."
    fi

    if [ -n "${HTTP_REFERER:-}" ]; then
        [ -n "$_host" ] || fail "403 Forbidden" "Cross-origin request rejected."
        _ref=$(printf '%s' "$HTTP_REFERER" | tr '[:upper:]' '[:lower:]')
        _ref_scheme=${_ref%%://*}
        _ref_auth=${_ref#*://}
        _ref_auth=${_ref_auth%%/*}
        case "$_ref_scheme:$_ref_auth" in
            http:*:80) _ref_auth=${_ref_auth%:80} ;;
            https:*:443) _ref_auth=${_ref_auth%:443} ;;
        esac
        case "$_ref_scheme:$_ref_auth" in
            "http:$_host"|"http:$_host_http"|"https:$_host"|"https:$_host_https") return 0 ;;
        esac
        fail "403 Forbidden" "Cross-origin request rejected."
    fi

    if [ -n "$_host" ] && [ "${HTTP_X_REQUESTED_WITH:-}" != "XMLHttpRequest" ]; then
        fail "403 Forbidden" "Cross-origin request rejected."
    fi
    return 0
}

is_enabled() {
    [ -f "$PLUGINS_ENV" ] && [ ! -L "$PLUGINS_ENV" ] || { printf '0'; return; }
    _v=$(sed -n 's/^[[:space:]]*PLUGIN_HOMEKIT[[:space:]]*=[[:space:]]*//p' "$PLUGINS_ENV" 2>/dev/null \
        | tail -n 1 | tr -d "\"' \r")
    case "$_v" in
        1|true|TRUE|on|ON|yes|YES) printf '1' ;;
        *) printf '0' ;;
    esac
}

is_installed() {
    [ -f "$HAP_BIN" ] && [ ! -L "$HAP_BIN" ] && [ -x "$HAP_BIN" ]
}

is_running() {
    [ -f "$PID_FILE" ] && [ ! -L "$PID_FILE" ] || return 1
    _pid=$(sed -n '1p' "$PID_FILE" 2>/dev/null | tr -d '[:space:]')
    case "$_pid" in
        ''|*[!0-9]*) return 1 ;;
    esac
    kill -0 "$_pid" 2>/dev/null
}

# Validate a Homematic channel address: (BidCos-RF|HmIP-RF).<serial>:<ch>
is_valid_channel() {
    _ch=$1
    case "$_ch" in
        BidCos-RF.*) _rest=${_ch#BidCos-RF.} ;;
        HmIP-RF.*)   _rest=${_ch#HmIP-RF.} ;;
        *) return 1 ;;
    esac
    case "$_rest" in
        *:*)
            _ser=${_rest%%:*}
            _num=${_rest#*:}
            ;;
        *) return 1 ;;
    esac
    [ -n "$_ser" ] && [ "${#_ser}" -le 32 ] || return 1
    case "$_ser" in
        *[!A-Za-z0-9_-]*) return 1 ;;
    esac
    [ -n "$_num" ] && [ "${#_num}" -le 3 ] || return 1
    case "$_num" in
        *[!0-9]*) return 1 ;;
    esac
    return 0
}

count_pairings() {
    if [ -d "$PAIRINGS_DIR" ] && [ ! -L "$PAIRINGS_DIR" ]; then
        find "$PAIRINGS_DIR" -maxdepth 1 -type f -name '*.json' 2>/dev/null | wc -l | tr -d '[:space:]'
    else
        printf '0'
    fi
}

# Extracts ONLY non-secret public metadata from config.json / runtime status.json.
# Ed25519 keys and pairing records are never extracted or emitted.
extract_safe_str() {
    _file=$1
    _key=$2
    [ -f "$_file" ] && [ ! -L "$_file" ] || return 0
    awk -v key="$_key" '
    BEGIN { RS = "\001" }
    {
        s = $0
        pat = "\"" key "\"[ \t\r\n]*:[ \t\r\n]*\"([^\"]*)\""
        if (match(s, pat)) {
            m = substr(s, RSTART, RLENGTH)
            sub(/^"[^"]*"[ \t\r\n]*:[ \t\r\n]*"/, "", m)
            sub(/"$/, "", m)
            gsub(/[[:cntrl:]]/, "", m)
            printf "%s", m
        }
    }' "$_file" 2>/dev/null
}

extract_safe_uint() {
    _file=$1
    _key=$2
    [ -f "$_file" ] && [ ! -L "$_file" ] || return 0
    awk -v key="$_key" '
    BEGIN { RS = "\001" }
    {
        s = $0
        pat = "\"" key "\"[ \t\r\n]*:[ \t\r\n]*[0-9]+"
        if (match(s, pat)) {
            m = substr(s, RSTART, RLENGTH)
            sub(/^"[^"]*"[ \t\r\n]*:[ \t\r\n]*/, "", m)
            printf "%s", m
        }
    }' "$_file" 2>/dev/null
}

format_pin_from_array() {
    # hap-rs serializes Pin as [1,1,1,2,2,3,3,3] or string "111-22-333".
    [ -f "$CONFIG_JSON" ] && [ ! -L "$CONFIG_JSON" ] || return 0
    awk '
    BEGIN { RS = "\001" }
    {
        s = $0
        if (match(s, /"pin"[ \t\r\n]*:[ \t\r\n]*"([0-9]{3}-[0-9]{2}-[0-9]{3})"/)) {
            m = substr(s, RSTART, RLENGTH)
            match(m, /[0-9]{3}-[0-9]{2}-[0-9]{3}/)
            printf "%s", substr(m, RSTART, RLENGTH)
            exit 0
        }
        if (match(s, /"pin"[ \t\r\n]*:[ \t\r\n]*\{[ \t\r\n]*"pin"[ \t\r\n]*:[ \t\r\n]*\[[0-9, \t\r\n]+\]/)) {
            m = substr(s, RSTART, RLENGTH)
            gsub(/[^0-9]/, "", m)
            if (length(m) == 8) {
                printf "%s-%s-%s", substr(m, 1, 3), substr(m, 4, 2), substr(m, 6, 3)
                exit 0
            }
        }
        if (match(s, /"pin"[ \t\r\n]*:[ \t\r\n]*\[[0-9, \t\r\n]+\]/)) {
            m = substr(s, RSTART, RLENGTH)
            gsub(/[^0-9]/, "", m)
            if (length(m) == 8) {
                printf "%s-%s-%s", substr(m, 1, 3), substr(m, 4, 2), substr(m, 6, 3)
            }
        }
    }' "$CONFIG_JSON" 2>/dev/null
}

# Compute Apple HomeKit X-HM:// setup URI (Bridge ci=2, IP flags=2).
compute_setup_uri() {
    _pin_raw=$(printf '%s' "$1" | tr -cd '0-9')
    _sid=$(printf '%s' "$2" | tr '[:lower:]' '[:upper:]' | tr -cd '0-9A-Z')
    [ "${#_pin_raw}" -eq 8 ] || return 0
    [ "${#_sid}" -eq 4 ] || _sid="SNTL"
    awk -v pin="$_pin_raw" -v sid="$_sid" '
    BEGIN {
        # Strip leading zeros so awk treats as decimal.
        sub(/^0+/, "", pin); if (pin == "") pin = 0
        # Bridge category ci=2 (bits 31..38), IP flag=2 (bits 27..30).
        # Use float arithmetic safely: max value < 2^45 < 2^53.
        val = (2 * 2147483648) + (2 * 134217728) + (pin + 0)
        chars = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
        out = ""
        for (i = 0; i < 9; i++) {
            d = val % 36
            out = substr(chars, d + 1, 1) out
            val = int(val / 36)
        }
        printf "X-HM://%s%s", out, sid
    }'
}

# Read whitelist.json and emit normalized JSON array of valid channels.
# Rejects symlinks, invalid addresses, invalid kinds, and enforces max 149.
emit_whitelist_channels() {
    if [ ! -f "$WHITELIST_JSON" ] || [ -L "$WHITELIST_JSON" ]; then
        printf '[]'
        return 0
    fi
    awk '
    function unesc(s,    out, i, c, n) {
        out = ""; i = 1; n = length(s)
        while (i <= n) {
            c = substr(s, i, 1)
            if (c == "\\" && i < n) {
                i++
                c = substr(s, i, 1)
                if (c == "n" || c == "r" || c == "t") out = out " "
                else if (c == "\"" || c == "\\" || c == "/") out = out c
                else out = out c
            } else if (c >= " ") {
                out = out c
            }
            i++
        }
        return out
    }
    function jesc(s) {
        gsub(/\\/, "\\\\", s)
        gsub(/"/, "\\\"", s)
        gsub(/[[:cntrl:]]/, "", s)
        return s
    }
    function parse_str(    res, c) {
        if (substr(src, p, 1) != "\"") return ""
        p++
        res = ""
        while (p <= len) {
            c = substr(src, p, 1)
            if (c == "\"") { p++; return res }
            if (c == "\\" && p < len) {
                res = res c substr(src, p + 1, 1)
                p += 2
                continue
            }
            res = res c
            p++
        }
        return ""
    }
    function skip_ws() {
        while (p <= len && index(" \t\r\n", substr(src, p, 1))) p++
    }
    function skip_val(    c, d) {
        skip_ws()
        c = substr(src, p, 1)
        if (c == "\"") { parse_str(); return }
        if (c == "{" || c == "[") {
            d = 1; p++
            while (p <= len && d > 0) {
                c = substr(src, p, 1)
                if (c == "\"") { parse_str(); continue }
                if (c == "{" || c == "[") d++
                else if (c == "}" || c == "]") d--
                p++
            }
            return
        }
        while (p <= len && !index(",}] \t\r\n", substr(src, p, 1))) p++
    }
    function valid_addr(a) {
        return (a ~ /^(BidCos-RF|HmIP-RF)\.[A-Za-z0-9_-]{1,32}:[0-9]{1,3}$/)
    }
    function valid_kind(k) {
        return (k == "contact" || k == "cover" || k == "light" || k == "outlet")
    }
    BEGIN { RS = "\001" }
    { src = src $0 }
    END {
        len = length(src); p = 1; out = ""; cnt = 0
        # Locate "channels": [
        if (!match(src, /"channels"[ \t\r\n]*:[ \t\r\n]*\[/)) {
            printf "[]"
            exit 0
        }
        p = RSTART + RLENGTH
        while (p <= len && cnt < 149) {
            skip_ws()
            c = substr(src, p, 1)
            if (c == "]") break
            if (c == ",") { p++; continue }
            if (c != "{") break
            p++
            addr = ""; name = ""; kind = ""; dim = "false"
            while (p <= len) {
                skip_ws()
                c = substr(src, p, 1)
                if (c == "}") { p++; break }
                if (c == ",") { p++; continue }
                if (c != "\"") break
                k = unesc(parse_str())
                skip_ws()
                if (substr(src, p, 1) != ":") break
                p++
                skip_ws()
                if (k == "address" && substr(src, p, 1) == "\"") addr = unesc(parse_str())
                else if (k == "name" && substr(src, p, 1) == "\"") name = unesc(parse_str())
                else if (k == "kind" && substr(src, p, 1) == "\"") kind = unesc(parse_str())
                else if (k == "dimmable") {
                    if (substr(src, p, 4) == "true") { dim = "true"; p += 4 }
                    else if (substr(src, p, 5) == "false") { dim = "false"; p += 5 }
                    else skip_val()
                } else {
                    skip_val()
                }
            }
            if (!valid_addr(addr) || !valid_kind(kind)) continue
            if (seen[addr]) continue
            seen[addr] = 1
            if (length(name) > 128) name = substr(name, 1, 128)
            if (kind != "light") dim = "false"
            if (cnt > 0) out = out ","
            out = out sprintf("{\"address\":\"%s\",\"name\":\"%s\",\"kind\":\"%s\",\"dimmable\":%s}", jesc(addr), jesc(name), kind, dim)
            cnt++
        }
        printf "[%s]", out
    }' "$WHITELIST_JSON" 2>/dev/null
}

count_whitelist_channels() {
    emit_whitelist_channels | awk '
    BEGIN { RS = "\001" }
    {
        s = $0; c = 0
        while (match(s, /"address":/)) {
            c++
            s = substr(s, RSTART + RLENGTH)
        }
        printf "%d", c
    }'
}

update_plugin_card() {
    _badge=$1
    _color=$2
    _exp=$3
    _cnum=$4
    _plugins_dir="$STATE_DIR/plugins"
    mkdir -p "$_plugins_dir" 2>/dev/null || return 0
    _ts=$(date -u '+%Y-%m-%dT%H:%M:%SZ' 2>/dev/null || printf '')
    _new_json=$(printf '{"id":"homekit","layout":"stat","title":"HOMEKIT BRIDGE","status_badge":"%s","status_color":"%s","timestamp":"%s","primary":{"value":"%s","unit":"/ 149","label":"ACCESSORIES"},"secondary_metrics":[{"label":"STATUS","value":"%s"},{"label":"CONFIG","value":"c#%s"}]}' \
        "$_badge" "$_color" "$_ts" "$_exp" "$_badge" "$_cnum")
    # Write only if non-timestamp content actually changed (flash protection).
    if [ -f "$PLUGIN_CARD_JSON" ] && [ ! -L "$PLUGIN_CARD_JSON" ]; then
        _old_sig=$(sed 's/"timestamp":"[^"]*"//g' "$PLUGIN_CARD_JSON" 2>/dev/null)
        _new_sig=$(printf '%s' "$_new_json" | sed 's/"timestamp":"[^"]*"//g')
        [ "$_old_sig" = "$_new_sig" ] && return 0
    fi
    _tmp="$PLUGIN_CARD_JSON.tmp.$$"
    printf '%s\n' "$_new_json" > "$_tmp" 2>/dev/null || { rm -f "$_tmp" 2>/dev/null; return 0; }
    chmod 644 "$_tmp" 2>/dev/null || true
    mv -f "$_tmp" "$PLUGIN_CARD_JSON" 2>/dev/null || rm -f "$_tmp" 2>/dev/null || true
}

emit_status() {
    _inst=false
    is_installed && _inst=true
    _en_num=$(is_enabled)
    [ "$_en_num" = "1" ] && _en=true || _en=false
    _run=false
    is_running && _run=true

    _pair_cnt=$(count_pairings)
    _paired=false
    [ "$_pair_cnt" -gt 0 ] && _paired=true

    _channels=$(emit_whitelist_channels)
    _exported=$(printf '%s' "$_channels" | awk '
        BEGIN { RS = "\001" }
        { s=$0; c=0; while (match(s, /"address":/)) { c++; s=substr(s, RSTART+RLENGTH) } printf "%d", c }')

    _cnum=$(extract_safe_uint "$RUN_STATUS_JSON" "configuration_number")
    [ -n "$_cnum" ] || _cnum=$(extract_safe_uint "$CONFIG_JSON" "configuration_number")
    [ -n "$_cnum" ] || _cnum=1

    _port=$(extract_safe_uint "$RUN_STATUS_JSON" "port")
    [ -n "$_port" ] || _port=$(extract_safe_uint "$CONFIG_JSON" "port")
    [ -n "$_port" ] || _port=32000

    _bname=$(extract_safe_str "$RUN_STATUS_JSON" "bridge_name")
    [ -n "$_bname" ] || _bname=$(extract_safe_str "$CONFIG_JSON" "name")
    [ -n "$_bname" ] || _bname="Sentinella"

    _setup_code=$(extract_safe_str "$RUN_STATUS_JSON" "setup_code")
    [ -n "$_setup_code" ] || _setup_code=$(format_pin_from_array)

    _setup_id=$(extract_safe_str "$RUN_STATUS_JSON" "setup_id")
    [ -n "$_setup_id" ] || _setup_id=$(extract_safe_str "$CONFIG_JSON" "setup_id")
    [ -n "$_setup_id" ] || _setup_id="SNTL"

    _setup_uri=$(extract_safe_str "$RUN_STATUS_JSON" "setup_uri")
    if [ -z "$_setup_uri" ] && [ -n "$_setup_code" ]; then
        _setup_uri=$(compute_setup_uri "$_setup_code" "$_setup_id")
    fi

    _last_err=$(extract_safe_str "$RUN_STATUS_JSON" "last_error")

    if [ "$_run" = "true" ]; then
        if [ "$_paired" = "true" ]; then
            _state="PAIRED"
        else
            _state="READY"
        fi
    else
        _state="STOPPED"
    fi

    headers ""
    printf '{"ok":true,"installed":%s,"enabled":%s,"running":%s,"state":"%s","paired":%s,"pairings_count":%s,"exported":%s,"max_accessories":%s,"configuration_number":%s,"port":%s,"bridge_name":"%s","setup_code":"%s","setup_uri":"%s","setup_id":"%s","channels":%s,"last_error":"%s"}\n' \
        "$_inst" "$_en" "$_run" "$_state" "$_paired" "$_pair_cnt" "$_exported" "$MAX_ACCESSORIES" \
        "$_cnum" "$_port" "$(json_escape "$_bname")" "$(json_escape "$_setup_code")" \
        "$(json_escape "$_setup_uri")" "$(json_escape "$_setup_id")" "$_channels" \
        "$(json_escape "$_last_err")"
}

# Query ReGaHSS for BidCos-RF / HmIP-RF channels matching our v1 types.
emit_devices() {
    _rega_script='string cid;
foreach(cid, dom.GetObject(ID_CHANNELS).EnumUsedIDs()) {
  object ch = dom.GetObject(cid);
  if (ch) {
    string addr = ch.Address();
    string hss = ch.HssType();
    string ifName = "";
    object iface = dom.GetObject(ch.Interface());
    if (iface) { ifName = iface.Name(); }
    if ((ifName == "BidCos-RF") || (ifName == "HmIP-RF")) {
      if ((hss != "VIRTUAL_KEY") && (hss != "KEY") && (hss != "MAINTENANCE") && (hss != "SMOKE_DETECTOR") && (hss != "SMOKE_DETECTOR_TEAM") && (hss != "WEATHER_TRANSMIT")) {
        object dpLvl = ch.DPByHssDP("LEVEL");
        object dpSt = ch.DPByHssDP("STATE");
        if (dpLvl || dpSt) {
          string dpName = "";
          if (dpLvl) { dpName = "LEVEL"; } else { dpName = "STATE"; }
          string nm = ch.Name();
          WriteLine("DEV|" # ifName # "." # addr # "|" # ifName # "|" # hss # "|" # dpName # "|" # nm);
        }
      }
    }
  }
}'
    _raw=$(printf '%s' "$_rega_script" | curl -fsS --connect-timeout 3 --max-time 8 -X POST \
        -H "Content-Type: application/x-www-form-urlencoded" \
        --data-binary @- "$REGA_URL" 2>/dev/null || true)

    if [ -z "$_raw" ]; then
        headers ""
        printf '{"ok":true,"rega_ok":false,"devices":[]}\n'
        return 0
    fi

    _wl_addrs=$(emit_whitelist_channels | awk '
    BEGIN { RS = "\001" }
    {
        s = $0
        while (match(s, /"address":"[^"]*"/)) {
            m = substr(s, RSTART + 11, RLENGTH - 12)
            print m
            s = substr(s, RSTART + RLENGTH)
        }
    }')

    _devs=$(printf '%s\n' "$_raw" | LC_ALL=C awk -F'|' -v wl="$_wl_addrs" '
    function latin1_to_utf8(s,    out, i, n, c, b, c2, b2) {
        out = ""; i = 1; n = length(s)
        while (i <= n) {
            c = substr(s, i, 1)
            b = ord[c]
            if (b == "") { out = out c; i++; continue }
            if (b < 128) {
                out = out c
                i++
            } else if (b >= 194 && b <= 223 && i < n) {
                # Preserve already-valid 2-byte UTF-8 sequence.
                c2 = substr(s, i + 1, 1); b2 = ord[c2]
                if (b2 >= 128 && b2 <= 191) {
                    out = out c c2
                    i += 2
                } else {
                    out = out sprintf("%c%c", 192 + int(b / 64), 128 + (b % 64))
                    i++
                }
            } else {
                out = out sprintf("%c%c", 192 + int(b / 64), 128 + (b % 64))
                i++
            }
        }
        return out
    }
    function jesc(s) {
        gsub(/\\/, "\\\\", s)
        gsub(/"/, "\\\"", s)
        gsub(/\r/, "", s)
        gsub(/\n/, " ", s)
        gsub(/\t/, " ", s)
        gsub(/[[:cntrl:]]/, "", s)
        return s
    }
    function valid_addr(a) {
        return (a ~ /^(BidCos-RF|HmIP-RF)\.[A-Za-z0-9_-]{1,32}:[0-9]{1,3}$/)
    }
    function suggest_kind(hss, dp, nm,    h, n) {
        h = toupper(hss)
        n = tolower(nm)
        if (h ~ /BLIND|SHUTTER_TRANSMITTER|SHUTTER_VIRTUAL|JALOUSIE|WINDOW_COVER/) return "cover"
        if (h ~ /CONTACT|TILT|SHUTTER_CONTACT|ROTARY_HANDLE|DOOR|WINDOW/) return "contact"
        if (h ~ /DIMMER|LIGHT|LAMP|SWITCH_VIRTUAL_RECEIVER/) {
            if (dp == "LEVEL") return "light"
            if (n ~ /licht|lamp|light|led|decken|wand|spot|flur|bad|kueche|küche|wohn/) return "light"
            if (n ~ /steckdose|dose|outlet|socket|plug|pumpe|tv|lad/) return "outlet"
            return "light"
        }
        if (dp == "LEVEL") {
            if (n ~ /rollo|rolladen|jalousie|markise|cover|blind|shutter/) return "cover"
            return "light"
        }
        if (n ~ /tor|garage|fenster|tür|tuer|door|window|kontakt|contact/) return "contact"
        if (n ~ /licht|lamp|light|led|spot/) return "light"
        if (n ~ /steckdose|dose|outlet|socket|plug/) return "outlet"
        return "contact"
    }
    BEGIN {
        for (bi = 0; bi < 256; bi++) ord[sprintf("%c", bi)] = bi
        n_wl = split(wl, arr, "\n")
        for (i = 1; i <= n_wl; i++) {
            if (arr[i] != "") selected[arr[i]] = 1
        }
        cnt = 0
    }
    /^DEV\|/ {
        addr = $2; iface = $3; hss = $4; dp = $5; nm = $6
        # Re-join name in case channel name itself contained "|".
        if (NF > 6) {
            for (j = 7; j <= NF; j++) nm = nm "|" $j
        }
        gsub(/\r/, "", addr); gsub(/\r/, "", iface); gsub(/\r/, "", hss)
        gsub(/\r/, "", dp); gsub(/\r/, "", nm)
        if (!valid_addr(addr)) next
        if (hss == "VIRTUAL_KEY" || hss == "KEY" || hss == "MAINTENANCE" || hss == "SMOKE_DETECTOR" || hss == "SMOKE_DETECTOR_TEAM" || hss == "WEATHER_TRANSMIT") next
        if (seen[addr]) next
        seen[addr] = 1
        nm = latin1_to_utf8(nm)
        if (nm == "") nm = addr
        if (length(nm) > 128) nm = substr(nm, 1, 128)
        kind = suggest_kind(hss, dp, nm)
        dim = (kind == "light" && dp == "LEVEL") ? "true" : "false"
        sel = selected[addr] ? "true" : "false"
        if (cnt > 0) printf ","
        printf "{\"address\":\"%s\",\"name\":\"%s\",\"interface\":\"%s\",\"hss_type\":\"%s\",\"suggested_kind\":\"%s\",\"dimmable\":%s,\"datapoint\":\"%s\",\"selected\":%s}",
            jesc(addr), jesc(nm), jesc(iface), jesc(hss), kind, dim, jesc(dp), sel
        cnt++
    }')

    headers ""
    printf '{"ok":true,"rega_ok":true,"devices":[%s]}\n' "$_devs"
}

QUERY_ACTION=$(printf '%s' "${QUERY_STRING:-}" | sed -n 's/.*action=\([a-z_]*\).*/\1/p')
REQUEST_METHOD=${REQUEST_METHOD:-GET}

case "$REQUEST_METHOD" in
    HEAD)
        headers ""
        exit 0
        ;;
    GET)
        case "${QUERY_ACTION:-status}" in
            status|"") emit_status; exit 0 ;;
            devices) emit_devices; exit 0 ;;
            *) fail "400 Bad Request" "Unknown action." ;;
        esac
        ;;
    POST) ;;
    *)
        fail "405 Method Not Allowed" "Use GET or POST."
        ;;
esac

is_same_origin

CONTENT_LENGTH=${CONTENT_LENGTH:-0}
case "$CONTENT_LENGTH" in
    ''|*[!0-9]*) fail "400 Bad Request" "Invalid Content-Length." ;;
esac
# Up to 149 channels (~32 KB max) — cap at 64 KiB.
[ "$CONTENT_LENGTH" -gt 0 ] && [ "$CONTENT_LENGTH" -le 65536 ] \
    || fail "400 Bad Request" "Invalid request body size."
BODY=$(dd bs=1 count="$CONTENT_LENGTH" 2>/dev/null)

ACTION=$(printf '%s' "$BODY" | awk '
BEGIN { RS = "\001" }
{
    if (match($0, /"action"[ \t\r\n]*:[ \t\r\n]*"[a-z_]+"/)) {
        m = substr($0, RSTART, RLENGTH)
        sub(/.*:[ \t\r\n]*"/, "", m)
        sub(/"$/, "", m)
        printf "%s", m
    }
}')

[ -n "$ACTION" ] || fail "400 Bad Request" "Missing action field."

case "$ACTION" in
    save_whitelist)
        # Validate and normalize channels array strictly in awk (max 149).
        PARSED=$(printf '%s' "$BODY" | awk '
        function unesc(s,    out, i, c, n) {
            out = ""; i = 1; n = length(s)
            while (i <= n) {
                c = substr(s, i, 1)
                if (c == "\\" && i < n) {
                    i++
                    c = substr(s, i, 1)
                    if (c == "n" || c == "r" || c == "t") out = out " "
                    else if (c == "\"" || c == "\\" || c == "/") out = out c
                    else out = out c
                } else if (c >= " ") {
                    out = out c
                }
                i++
            }
            return out
        }
        function jesc(s) {
            gsub(/\\/, "\\\\", s)
            gsub(/"/, "\\\"", s)
            gsub(/[[:cntrl:]]/, "", s)
            return s
        }
        function parse_str(    res, c) {
            if (substr(src, p, 1) != "\"") { ok = 0; return "" }
            p++
            res = ""
            while (p <= len) {
                c = substr(src, p, 1)
                if (c == "\"") { p++; return res }
                if (c == "\\" && p < len) {
                    res = res c substr(src, p + 1, 1)
                    p += 2
                    continue
                }
                if (c < " ") { ok = 0; return "" }
                res = res c
                p++
            }
            ok = 0
            return ""
        }
        function skip_ws() {
            while (p <= len && index(" \t\r\n", substr(src, p, 1))) p++
        }
        function skip_val(    c, d) {
            skip_ws()
            c = substr(src, p, 1)
            if (c == "\"") { parse_str(); return }
            if (c == "{" || c == "[") {
                d = 1; p++
                while (p <= len && d > 0) {
                    c = substr(src, p, 1)
                    if (c == "\"") { parse_str(); continue }
                    if (c == "{" || c == "[") d++
                    else if (c == "}" || c == "]") d--
                    p++
                }
                if (d != 0) ok = 0
                return
            }
            while (p <= len && !index(",}] \t\r\n", substr(src, p, 1))) p++
        }
        function valid_addr(a) {
            return (a ~ /^(BidCos-RF|HmIP-RF)\.[A-Za-z0-9_-]{1,32}:[0-9]{1,3}$/)
        }
        function valid_kind(k) {
            return (k == "contact" || k == "cover" || k == "light" || k == "outlet")
        }
        BEGIN { RS = "\001" }
        { src = src $0 }
        END {
            len = length(src); p = 1; ok = 1; out = ""; cnt = 0
            if (!match(src, /"channels"[ \t\r\n]*:[ \t\r\n]*\[/)) {
                print "ERR:Missing channels array."
                exit 1
            }
            p = RSTART + RLENGTH
            while (p <= len) {
                skip_ws()
                c = substr(src, p, 1)
                if (c == "]") { p++; break }
                if (c == ",") { p++; continue }
                if (c != "{") { print "ERR:Malformed channel entry."; exit 1 }
                p++
                addr = ""; name = ""; kind = ""; dim = "false"
                while (p <= len) {
                    skip_ws()
                    c = substr(src, p, 1)
                    if (c == "}") { p++; break }
                    if (c == ",") { p++; continue }
                    if (c != "\"") { print "ERR:Malformed channel field."; exit 1 }
                    k = unesc(parse_str())
                    if (!ok) { print "ERR:Invalid JSON string."; exit 1 }
                    skip_ws()
                    if (substr(src, p, 1) != ":") { print "ERR:Expected colon."; exit 1 }
                    p++
                    skip_ws()
                    if (k == "address") addr = unesc(parse_str())
                    else if (k == "name") name = unesc(parse_str())
                    else if (k == "kind") kind = unesc(parse_str())
                    else if (k == "dimmable") {
                        if (substr(src, p, 4) == "true") { dim = "true"; p += 4 }
                        else if (substr(src, p, 5) == "false") { dim = "false"; p += 5 }
                        else { print "ERR:dimmable must be boolean."; exit 1 }
                    } else {
                        skip_val()
                    }
                    if (!ok) { print "ERR:Invalid JSON value."; exit 1 }
                }
                if (!valid_addr(addr)) { print "ERR:Invalid channel address."; exit 1 }
                if (!valid_kind(kind)) { print "ERR:Invalid channel kind."; exit 1 }
                if (seen[addr]) continue
                seen[addr] = 1
                cnt++
                if (cnt > 149) { print "ERR:Maximum 149 accessories allowed."; exit 1 }
                if (name == "") name = addr
                if (length(name) > 128) name = substr(name, 1, 128)
                if (kind != "light") dim = "false"
                if (cnt > 1) out = out ","
                out = out sprintf("{\"address\":\"%s\",\"name\":\"%s\",\"kind\":\"%s\",\"dimmable\":%s}", jesc(addr), jesc(name), kind, dim)
            }
            printf "{\"version\":1,\"channels\":[%s]}\n", out
        }') || {
            _err=$(printf '%s' "$PARSED" | sed -n 's/^ERR://p' | head -n 1)
            fail "400 Bad Request" "${_err:-Invalid whitelist payload.}"
        }

        mkdir -p "$HAP_STATE_DIR" 2>/dev/null || fail "500 Internal Server Error" "Cannot create state directory."
        chmod 700 "$HAP_STATE_DIR" 2>/dev/null || true

        _tries=0
        until mkdir "$LOCK_DIR" 2>/dev/null; do
            _tries=$((_tries + 1))
            [ "$_tries" -lt 20 ] || fail "503 Service Unavailable" "HomeKit config is locked."
            sleep 1
        done
        trap 'rmdir "$LOCK_DIR" 2>/dev/null' EXIT INT TERM

        # Write atomically ONLY when content actually changed (flash protection).
        _changed=1
        if [ -f "$WHITELIST_JSON" ] && [ ! -L "$WHITELIST_JSON" ]; then
            _existing=$(cat "$WHITELIST_JSON" 2>/dev/null || printf '')
            [ "$_existing" = "$PARSED" ] && _changed=0
        fi
        if [ "$_changed" -eq 1 ]; then
            _tmp="$WHITELIST_JSON.tmp.$$"
            printf '%s\n' "$PARSED" > "$_tmp" 2>/dev/null || { rm -f "$_tmp"; fail "500 Internal Server Error" "Cannot write whitelist."; }
            chmod 600 "$_tmp" 2>/dev/null || true
            mv -f "$_tmp" "$WHITELIST_JSON" 2>/dev/null || { rm -f "$_tmp"; fail "500 Internal Server Error" "Cannot commit whitelist."; }
            sync 2>/dev/null || true
        fi

        if [ "$_changed" -eq 1 ] && is_running && [ -x "$HAP_RCD" ]; then
            SENTINELLA_ADDON_DIR="$ADDON_DIR" SENTINELLA_HAP_STATE_DIR="$HAP_STATE_DIR" \
                SENTINELLA_HAP_RUN_DIR="$HAP_RUN_DIR" "$HAP_RCD" reload >/dev/null 2>&1 || true
        fi

        emit_status
        ;;
    reload)
        if ! is_running; then
            fail "409 Conflict" "HomeKit bridge is not running."
        fi
        if [ -x "$HAP_RCD" ]; then
            SENTINELLA_ADDON_DIR="$ADDON_DIR" SENTINELLA_HAP_STATE_DIR="$HAP_STATE_DIR" \
                SENTINELLA_HAP_RUN_DIR="$HAP_RUN_DIR" "$HAP_RCD" reload >/dev/null 2>&1 \
                || fail "500 Internal Server Error" "Failed to send reload signal."
        else
            _pid=$(sed -n '1p' "$PID_FILE" 2>/dev/null | tr -d '[:space:]')
            kill -HUP "$_pid" 2>/dev/null || fail "500 Internal Server Error" "Failed to send SIGHUP."
        fi
        emit_status
        ;;
    reset_pairing)
        if is_running && [ -x "$HAP_RCD" ]; then
            SENTINELLA_ADDON_DIR="$ADDON_DIR" SENTINELLA_HAP_STATE_DIR="$HAP_STATE_DIR" \
                SENTINELLA_HAP_RUN_DIR="$HAP_RUN_DIR" "$HAP_RCD" stop >/dev/null 2>&1 || true
        fi
        if [ -d "$PAIRINGS_DIR" ] && [ ! -L "$PAIRINGS_DIR" ]; then
            rm -rf "$PAIRINGS_DIR" 2>/dev/null || true
        fi
        # Remove config.json so next start generates a fresh device_id, Ed25519 keypair, and PIN.
        # Keep whitelist.json and aid_map.json so channel selection and IDs stay intact.
        if [ -f "$CONFIG_JSON" ] && [ ! -L "$CONFIG_JSON" ]; then
            rm -f "$CONFIG_JSON" 2>/dev/null || true
        fi
        if [ -f "$RUN_STATUS_JSON" ] && [ ! -L "$RUN_STATUS_JSON" ]; then
            rm -f "$RUN_STATUS_JSON" 2>/dev/null || true
        fi
        if [ "$(is_enabled)" = "1" ] && is_installed && [ -x "$HAP_RCD" ]; then
            SENTINELLA_ADDON_DIR="$ADDON_DIR" SENTINELLA_HAP_STATE_DIR="$HAP_STATE_DIR" \
                SENTINELLA_HAP_RUN_DIR="$HAP_RUN_DIR" "$HAP_RCD" start >/dev/null 2>&1 || true
        else
            _exp=$(count_whitelist_channels)
            update_plugin_card "STOPPED" "neutral" "$_exp" "1"
        fi
        emit_status
        ;;
    start)
        is_installed || fail "409 Conflict" "HomeKit bridge binary is not installed."
        [ "$(is_enabled)" = "1" ] || fail "409 Conflict" "Enable HomeKit Bridge in Settings first."
        if [ -x "$HAP_RCD" ]; then
            SENTINELLA_ADDON_DIR="$ADDON_DIR" SENTINELLA_HAP_STATE_DIR="$HAP_STATE_DIR" \
                SENTINELLA_HAP_RUN_DIR="$HAP_RUN_DIR" "$HAP_RCD" start >/dev/null 2>&1 \
                || fail "500 Internal Server Error" "Failed to start HomeKit bridge."
        fi
        emit_status
        ;;
    stop)
        if [ -x "$HAP_RCD" ]; then
            SENTINELLA_ADDON_DIR="$ADDON_DIR" SENTINELLA_HAP_STATE_DIR="$HAP_STATE_DIR" \
                SENTINELLA_HAP_RUN_DIR="$HAP_RUN_DIR" "$HAP_RCD" stop >/dev/null 2>&1 || true
        fi
        emit_status
        ;;
    *)
        fail "400 Bad Request" "Unknown action."
        ;;
esac
exit 0
