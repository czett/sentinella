#!/usr/bin/env python3
"""Integration tests for Sentinella.

Runs the real POSIX scripts against a local mock of the SMA WebConnect API
(HTTPS, self-signed) and the CCU3 ReGa endpoint (HTTP). No CCU or inverter is
needed.

Requirements: Python 3.8+, curl, openssl. Run from the repository root:

    python3 tests/integration.py
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent
SMA_SOC_KEY = "6100_00295A00"
SMA_CHARGE_KEY = "6100_00417800"
SMA_DISCHARGE_KEY = "6100_00417900"
PASSWORD = "test-secret"
DEFAULT_UUID = "98526357-0cec-4e7f-9d60-d854432414d3"
UPDATED_UUID = "123e4567-e89b-12d3-a456-426614174000"


class State:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.soc = 96
        self.charge = 0
        self.discharge = 0
        self.fail_login = False
        self.fail_get = False
        self.get_delay = 0.0
        self.sid = ""
        self.logins = 0
        self.logouts = 0
        self.get_requests = 0
        self.rega_bodies: list[str] = []
        self.signal_requests: list[str] = []
        self.forecast_requests: list[str] = []
        self.renault_login_calls = 0
        self.renault_jwt_calls = 0
        self.renault_person_calls = 0
        self.renault_battery_calls = 0
        self.renault_hvac_calls = 0
        self.renault_hvac_bodies: list[str] = []
        self.renault_cockpit_calls = 0
        self.renault_mileage: float | None = 45210
        self.renault_hvac_status: str | None = None
        self.renault_battery_level = 78
        self.renault_autonomy = 214
        self.renault_plug_status = 1
        self.renault_charging_status = 1.0
        self.renault_force_401_once = False
        self.renault_rate_limit = False
        self.renault_login_rate_limit = False
        self.renault_cockpit_fail = False
        self.renault_cockpit_v2_calls = 0
        self.renault_rate_limited_calls = 0

    def reset_requests(self) -> None:
        with self.lock:
            self.logins = 0
            self.logouts = 0
            self.get_requests = 0
            self.rega_bodies = []
            self.signal_requests = []
            self.forecast_requests = []
            self.renault_login_calls = 0
            self.renault_jwt_calls = 0
            self.renault_person_calls = 0
            self.renault_battery_calls = 0
            self.renault_hvac_calls = 0
            self.renault_hvac_bodies = []
            self.renault_cockpit_calls = 0
            self.renault_cockpit_v2_calls = 0
            self.renault_rate_limited_calls = 0


class SmaHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args) -> None:
        pass

    def _json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:  # noqa: N802
        state: State = self.server.state  # type: ignore[attr-defined]
        parsed = urlparse(self.path)
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length else b""
        try:
            body = json.loads(raw.decode() or "{}")
        except json.JSONDecodeError:
            body = {}

        if parsed.path == "/dyn/login.json":
            with state.lock:
                state.logins += 1
                if state.fail_login or body.get("pass") != PASSWORD:
                    self._json(200, {"err": 401, "result": {}})
                    return
                state.sid = "test-sid-001"
                self._json(200, {"result": {"sid": state.sid}})
            return

        if parsed.path == "/dyn/getValues.json":
            with state.lock:
                state.get_requests += 1
                delay = state.get_delay
            if delay:
                time.sleep(delay)
            sid = parse_qs(parsed.query).get("sid", [""])[0]
            if state.fail_get or sid != state.sid:
                self._json(200, {"err": 503, "result": {}})
                return
            keys = body.get("keys", [])
            values = {}
            if SMA_SOC_KEY in keys:
                values[SMA_SOC_KEY] = {"1": [{"val": state.soc}]}
            if SMA_CHARGE_KEY in keys:
                values[SMA_CHARGE_KEY] = {"1": [{"val": state.charge}]}
            if SMA_DISCHARGE_KEY in keys:
                values[SMA_DISCHARGE_KEY] = {"1": [{"val": state.discharge}]}
            self._json(200, {"result": {"data": {"device": values}}})
            return

        if parsed.path == "/dyn/logout.json":
            with state.lock:
                state.logouts += 1
                state.sid = ""
            self._json(200, {"result": {}})
            return

        self._json(404, {"err": 404})


class RegaHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args) -> None:
        pass

    def do_POST(self) -> None:  # noqa: N802
        state: State = self.server.state  # type: ignore[attr-defined]
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length else b""
        with state.lock:
            state.rega_bodies.append(raw.decode("utf-8", "replace"))
        body = b"SMA_SETUP_OK\nSMA_SOC_OK\n"
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class ForecastHandler(BaseHTTPRequestHandler):
    """Minimal forecast.solar estimate endpoint using live-relative dates."""

    protocol_version = "HTTP/1.1"

    def log_message(self, *_args) -> None:
        pass

    def do_GET(self) -> None:  # noqa: N802
        state: State = self.server.state  # type: ignore[attr-defined]
        with state.lock:
            state.forecast_requests.append(self.path)
        today = date.today()
        tomorrow = today + timedelta(days=1)
        payload = {
            "result": {
                "watt_hours_day": {
                    today.isoformat(): 18400,
                    tomorrow.isoformat(): 15200,
                }
            },
            "message": {"code": 0, "type": "success", "text": ""},
        }
        body = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class SignalHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args) -> None:
        pass

    def do_GET(self) -> None:  # noqa: N802
        state: State = self.server.state  # type: ignore[attr-defined]
        with state.lock:
            state.signal_requests.append(self.path)
        body = b"OK\n"
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class RenaultHandler(BaseHTTPRequestHandler):
    """Mock Gigya + Kamereon endpoints for Renault Zoe plugin tests."""

    protocol_version = "HTTP/1.1"

    def log_message(self, *_args) -> None:
        pass

    def _json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:  # noqa: N802
        state: State = self.server.state  # type: ignore[attr-defined]
        parsed = urlparse(self.path)
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length).decode("utf-8", "replace") if length else ""

        if parsed.path == "/accounts.login":
            with state.lock:
                state.renault_login_calls += 1
                login_rate_limited = state.renault_login_rate_limit
                if login_rate_limited:
                    state.renault_rate_limited_calls += 1
            if login_rate_limited:
                self._json(429, {"errorCode": 429001, "errorDetails": "rate limit exceeded"})
                return
            params = parse_qs(raw)
            user = params.get("loginID", [""])[0]
            pw = params.get("password", [""])[0]
            if user != "zoe@example.com" or pw != "renault-secret-42":
                self._json(200, {"errorCode": 403042, "errorDetails": "invalid loginID or password"})
                return
            self._json(200, {"sessionInfo": {"cookieName": "gmid", "cookieValue": "gigya-login-token-xyz"}})
            return

        if parsed.path == "/accounts.getJWT":
            with state.lock:
                state.renault_jwt_calls += 1
            content_type = self.headers.get("Content-Type", "")
            if (
                not content_type.startswith("multipart/form-data")
                or 'name="ApiKey"' not in raw
                or "3_VgdkgtIRH3AdHvJm-cjV2ug2EFE0lxt0IJzMC4MFqZjFpn_GYFXVdNZ19L7wZX0N" not in raw
                or "gigya-login-token-xyz" not in raw
                or "data.personId,data.gigyaDataCenter" not in raw
                or 'name="expiration"' not in raw
            ):
                self._json(400, {"errorCode": 400006})
                return
            self._json(
                200,
                {
                    "id_token": "jwt-id-token-valid-999",
                    "data.personId": "person-de-001",
                    "data.gigyaDataCenter": "eu1",
                },
            )
            return

        expected_hvac_path = (
            "/commerce/v1/accounts/acc-myrenault-777/kamereon/kca/"
            "car-adapter/v1/cars/VF1AG000012345678/actions/hvac-start"
        )
        if parsed.path == expected_hvac_path:
            id_token = self.headers.get("x-gigya-id_token", "")
            api_key = self.headers.get("apikey", "")
            ct = self.headers.get("Content-Type", "")
            with state.lock:
                state.renault_hvac_calls += 1
                state.renault_hvac_bodies.append(raw)
                if state.renault_force_401_once:
                    state.renault_force_401_once = False
                    self._json(401, {"error": "token expired"})
                    return
            if id_token != "jwt-id-token-valid-999" or not api_key or "application/vnd.api+json" not in ct:
                self._json(401, {"error": "unauthorized or bad content-type"})
                return
            try:
                hvac_doc = json.loads(raw)
            except json.JSONDecodeError:
                hvac_doc = {}
            data_obj = hvac_doc.get("data") or {}
            attrs = data_obj.get("attributes") or {}
            is_cancel = attrs.get("action") == "cancel"
            if (
                data_obj.get("type") != "HvacStart"
                or not (
                    is_cancel
                    or (
                        attrs.get("action") == "start"
                        and float(attrs.get("targetTemperature", 0)) == 21.0
                    )
                )
            ):
                self._json(400, {"error": "invalid hvac payload"})
                return
            self._json(200, {"data": {"type": "HvacStart", "id": "hvac-req-1"}})
            return

        self._json(404, {"err": 404})

    def do_GET(self) -> None:  # noqa: N802
        state: State = self.server.state  # type: ignore[attr-defined]
        parsed = urlparse(self.path)
        id_token = self.headers.get("x-gigya-id_token", "")
        api_key = self.headers.get("apikey", "")

        with state.lock:
            rate_limited = state.renault_rate_limit
            if rate_limited:
                state.renault_rate_limited_calls += 1
        if rate_limited:
            self._json(429, {"error": "rate limit exceeded"})
            return

        if parsed.path == "/commerce/v1/persons/person-de-001":
            with state.lock:
                state.renault_person_calls += 1
            if id_token != "jwt-id-token-valid-999" or not api_key:
                self._json(401, {"error": "unauthorized"})
                return
            self._json(
                200,
                {
                    "accounts": [
                        {"accountId": "acc-dacia-ignore", "accountType": "MYDACIA"},
                        {"accountId": "acc-myrenault-777", "accountType": "MYRENAULT"},
                    ]
                },
            )
            return

        kam_base = "/commerce/v1/accounts/acc-myrenault-777/kamereon/kca/car-adapter"
        if parsed.path == f"{kam_base}/v2/cars/VF1AG000012345678/cockpit":
            with state.lock:
                state.renault_cockpit_v2_calls += 1
            self._json(400, {"error": "unsupported API version"})
            return
        if parsed.path == f"{kam_base}/v1/cars/VF1AG000012345678/cockpit":
            with state.lock:
                state.renault_cockpit_calls += 1
                mileage = state.renault_mileage
                cockpit_fail = state.renault_cockpit_fail
            if id_token != "jwt-id-token-valid-999" or not api_key:
                self._json(401, {"error": "unauthorized"})
                return
            if cockpit_fail:
                self._json(400, {"error": "temporarily unavailable"})
                return
            attrs = {} if mileage is None else {"totalMileage": mileage}
            self._json(200, {"data": {"type": "Car", "attributes": attrs}})
            return
        if parsed.path == f"{kam_base}/v1/cars/VF1AG000012345678/hvac-status":
            with state.lock:
                hvac_status = state.renault_hvac_status
            if hvac_status is None:
                self._json(404, {"error": "not supported"})
                return
            self._json(200, {"data": {"attributes": {"hvacStatus": hvac_status}}})
            return

        expected_bat_path = (
            "/commerce/v1/accounts/acc-myrenault-777/kamereon/kca/"
            "car-adapter/v2/cars/VF1AG000012345678/battery-status"
        )
        if parsed.path == expected_bat_path:
            with state.lock:
                state.renault_battery_calls += 1
                if state.renault_force_401_once:
                    state.renault_force_401_once = False
                    self._json(401, {"error": "token expired"})
                    return
                if id_token != "jwt-id-token-valid-999" or not api_key:
                    self._json(401, {"error": "invalid token"})
                    return
                level = state.renault_battery_level
                autonomy = state.renault_autonomy
                plug = state.renault_plug_status
                charging = state.renault_charging_status
            self._json(
                200,
                {
                    "data": {
                        "type": "Car",
                        "id": "VF1AG000012345678",
                        "attributes": {
                            "timestamp": "2026-11-07T14:30:00Z",
                            "batteryLevel": level,
                            "batteryAutonomy": autonomy,
                            "plugStatus": plug,
                            "chargingStatus": charging,
                        },
                    }
                },
            )
            return

        self._json(404, {"err": 404})


def start_server(handler, state: State, tls: tuple[str, str] | None = None):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server.state = state  # type: ignore[attr-defined]
    if tls:
        cert, key = tls
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(certfile=cert, keyfile=key)
        server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


def make_cert(directory: Path) -> tuple[str, str]:
    cert = directory / "cert.pem"
    key = directory / "key.pem"
    subprocess.run(
        [
            "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
            "-keyout", str(key), "-out", str(cert), "-days", "1",
            "-subj", "/CN=127.0.0.1",
        ],
        check=True,
        capture_output=True,
    )
    return str(cert), str(key)


def write_config(addon: Path, sma_port: int, rega_port: int,
                 signal_port: int | None, signal_enabled: bool) -> None:
    config = f"""\
SMA_IP="127.0.0.1"
SMA_PORT="{sma_port}"
SMA_ROLE="usr"
SMA_PASS='{PASSWORD}'
BATTERY_SOC_KEY="{SMA_SOC_KEY}"
BATTERY_CHARGE_POWER_KEY="{SMA_CHARGE_KEY}"
BATTERY_DISCHARGE_POWER_KEY="{SMA_DISCHARGE_KEY}"
SMA_TLS_VERIFY="false"
SMA_CONNECT_TIMEOUT="3"
SMA_MAX_TIME="5"
SMA_RETRIES="1"
SMA_RETRY_DELAY="0"
CCU_IP="127.0.0.1"
CCU_REGA_PORT="{rega_port}"
SV_SOC_NAME="SV_Batterie_SoC"
SV_SIGNAL_NAME="SV_Batterie_95_Signal"
THRESHOLD_TRIGGER="95"
THRESHOLD_RESET="90"
UI_LANGUAGE="en"
SIGNAL_ENABLED="{'true' if signal_enabled else 'false'}"
SIGNAL_PHONE="{DEFAULT_UUID}"
SIGNAL_APIKEY="test-key"
SIGNAL_API_URL="http://127.0.0.1:{signal_port or 1}/signal"
SIGNAL_TEXT_TRIGGER="Battery full: SoC %SOC% on %HOST%"
SIGNAL_TEXT_RESET="Battery OK: SoC %SOC% on %HOST%"
SIGNAL_NOTIFY_ON_START="false"
SIGNAL_TIMEOUT="5"
SIGNAL_RETRIES="1"
WEB_ENABLED="true"
WEB_STATUS_FILE="{addon}/www/status.json"
WEB_HISTORY_POINTS="288"
LOG_FILE="{addon}/state/test.log"
LOG_MAX_BYTES="262144"
"""
    path = addon / ".env"
    path.write_text(config)
    path.chmod(0o600)


def make_addon(tmp: Path, sma_port: int, rega_port: int,
               signal_port: int | None = None, signal_enabled: bool = False,
               name: str = "addon") -> Path:
    addon = tmp / name
    (addon / "bin").mkdir(parents=True)
    (addon / "lib").mkdir(parents=True)
    shutil.copy2(ROOT / "bin" / "check_soc.sh", addon / "bin" / "check_soc.sh")
    shutil.copy2(ROOT / "lib" / "notify_signal.sh", addon / "lib" / "notify_signal.sh")
    shutil.copy2(ROOT / "setup_variables.sh", addon / "setup_variables.sh")
    (addon / "bin" / "check_soc.sh").chmod(0o700)
    (addon / "lib" / "notify_signal.sh").chmod(0o700)
    (addon / "setup_variables.sh").chmod(0o700)
    write_config(addon, sma_port, rega_port, signal_port, signal_enabled)
    return addon


def run_check(addon: Path, timeout: float = 20) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["SMA_MONITOR_ENV"] = str(addon / ".env")
    return subprocess.run(
        [str(addon / "bin" / "check_soc.sh")],
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def read_status(addon: Path) -> dict:
    return json.loads((addon / "www" / "status.json").read_text())


def wait_until(predicate, timeout: float = 8.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


def force_local_time(hour: int, minute: int = 0) -> tuple[str, datetime]:
    """Return a fixed POSIX TZ string and the matching local datetime.

    The TZ value shifts the wall clock for a child process without touching
    the system clock, which makes the CCU alert window deterministic in tests.
    """
    now_utc = datetime.now(timezone.utc)
    utc_min = now_utc.hour * 60 + now_utc.minute
    delta = (hour * 60 + minute) - utc_min
    if delta > 720:
        delta -= 1440
    elif delta < -720:
        delta += 1440
    offset = -delta
    if offset >= 0:
        sign = ""
    else:
        sign = "-"
        offset = -offset
    offset_h, offset_m = divmod(offset, 60)
    tz_value = f"XXX{sign}{offset_h}" + (f":{offset_m:02d}" if offset_m else "")
    return tz_value, now_utc + timedelta(minutes=delta)


def run_notify(addon: Path, *args: str, timeout: float = 20) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["SMA_MONITOR_ENV"] = str(addon / ".env")
    return subprocess.run(
        [str(addon / "lib" / "notify_signal.sh"), *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def run_cgi(addon: Path, method: str = "GET", action: str = "config",
            body: str = "", prefix: str = "sentinella",
            timeout: float = 20) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env.update(
        {
            "REQUEST_METHOD": method,
            "SCRIPT_NAME": f"/addons/{prefix}/api/{action}.cgi",
            "PATH_INFO": "",
            "CONTENT_LENGTH": str(len(body.encode())),
            "CONTENT_TYPE": "application/json",
            "SMA_MONITOR_ADDON_DIR": str(addon),
            "SMA_MONITOR_ENV": str(addon / ".env"),
        }
    )
    script_name = f"{action}.cgi"
    script_path = ROOT / "web" / "api" / script_name
    return subprocess.run(
        ["sh", str(script_path)],
        input=body,
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def parse_cgi(result: subprocess.CompletedProcess) -> tuple[str, dict]:
    head, _, payload = result.stdout.partition("\n\n")
    first = head.splitlines()[0] if head else ""
    status = first.split(" ", 1)[1] if first.startswith("Status: ") else first
    return status, json.loads(payload)


def check(condition: bool, label: str, failures: list[str]) -> None:
    if condition:
        print(f"  ok   {label}")
    else:
        print(f"  FAIL {label}")
        failures.append(label)


def reset_state(addon: Path) -> None:
    state = addon / "state"
    if state.exists():
        shutil.rmtree(state)


def main() -> int:
    failures: list[str] = []
    tmp = Path(tempfile.mkdtemp(prefix="sma-monitor-test-"))
    print(f"workdir: {tmp}")

    cert, key = make_cert(tmp)
    sma_state = State()
    sma = start_server(SmaHandler, sma_state, tls=(cert, key))
    rega_state = State()
    rega = start_server(RegaHandler, rega_state)
    signal_state = State()
    sig = start_server(SignalHandler, signal_state)
    forecast_state = State()
    fc = start_server(ForecastHandler, forecast_state)
    renault_state = State()
    rn = start_server(RenaultHandler, renault_state)
    sma_port = sma.server_address[1]
    rega_port = rega.server_address[1]
    signal_port = sig.server_address[1]
    forecast_port = fc.server_address[1]
    renault_port = rn.server_address[1]

    try:
        print("\n1. trigger at 96 %")
        addon = make_addon(tmp, sma_port, rega_port)
        reset_state(addon)
        sma_state.soc = 96
        sma_state.reset_requests()
        rega_state.reset_requests()
        result = run_check(addon)
        body = "\n".join(rega_state.rega_bodies)
        check(result.returncode == 0, f"exit 0 (got {result.returncode})", failures)
        check("s.State(96)" in body, "SoC written to CCU", failures)
        check("b.State(true)" in body, "signal written true", failures)
        check(sma_state.logouts >= 1, "SMA session logged out", failures)
        check((addon / "state" / "signal").read_text().strip() == "1", "hysteresis state persisted", failures)
        status = read_status(addon)
        check(status["soc"] == 96, "status.json SoC", failures)
        check(status["signal"] is True, "status.json signal", failures)
        check(status["signal_state"] == "triggered", "status.json signal state", failures)
        check(status["ccu_status"] == "ok", "status.json CCU status", failures)
        check(
            status.get("signal_gateway") == "CallMeBot (aktiv)",
            "status.json reports an active CallMeBot gateway",
            failures,
        )

        print("\n2. hold at 92 %")
        sma_state.soc = 92
        sma_state.reset_requests()
        rega_state.reset_requests()
        result = run_check(addon)
        body = "\n".join(rega_state.rega_bodies)
        check(result.returncode == 0, "exit 0", failures)
        check("b.State(true)" in body, "held signal stays true", failures)
        status = read_status(addon)
        check(status["signal_state"] == "held", "status.json held", failures)

        print("\n3. reset at 89 %")
        sma_state.soc = 89
        sma_state.reset_requests()
        rega_state.reset_requests()
        result = run_check(addon)
        body = "\n".join(rega_state.rega_bodies)
        check(result.returncode == 0, "exit 0", failures)
        check("b.State(false)" in body, "signal written false", failures)
        check((addon / "state" / "signal").read_text().strip() == "0", "state persisted false", failures)

        print("\n4. unknown state inside the dead band")
        reset_state(addon)
        sma_state.soc = 92
        sma_state.reset_requests()
        rega_state.reset_requests()
        result = run_check(addon)
        body = "\n".join(rega_state.rega_bodies)
        check(result.returncode == 0, "exit 0", failures)
        check("s.State(92)" in body, "SoC still written", failures)
        check("b.State(" not in body, "boolean left untouched", failures)
        status = read_status(addon)
        check(status["signal"] is None, "status.json signal null", failures)

        print("\n5. null SoC keeps the last value")
        sma_state.soc = None
        sma_state.reset_requests()
        rega_state.reset_requests()
        result = run_check(addon)
        check(result.returncode == 1, f"exit 1 (got {result.returncode})", failures)
        check(not rega_state.rega_bodies, "no CCU write", failures)
        check(sma_state.logouts >= 1, "session still logged out", failures)

        print("\n6. out-of-range SoC is rejected")
        sma_state.soc = 101
        sma_state.reset_requests()
        rega_state.reset_requests()
        result = run_check(addon)
        check(result.returncode == 1, "exit 1", failures)
        check(not rega_state.rega_bodies, "no CCU write", failures)

        print("\n7. login failure is handled")
        sma_state.soc = 95
        sma_state.fail_login = True
        sma_state.reset_requests()
        rega_state.reset_requests()
        result = run_check(addon)
        check(result.returncode == 1, "exit 1", failures)
        check(not rega_state.rega_bodies, "no CCU write", failures)
        sma_state.fail_login = False

        print("\n8. live lock prevents overlap")
        reset_state(addon)
        lock = addon / "state" / ".lock"
        lock.mkdir(parents=True)
        sleeper = subprocess.Popen(["sleep", "30"])
        (lock / "pid").write_text(str(sleeper.pid))
        sma_state.reset_requests()
        rega_state.reset_requests()
        result = run_check(addon)
        check(result.returncode == 0, "exit 0", failures)
        check(sma_state.logins == 0, "no SMA login", failures)
        check(not rega_state.rega_bodies, "no CCU write", failures)
        sleeper.kill()
        sleeper.wait()
        reset_state(addon)

        print("\n9. SIGTERM logs out and removes the lock")
        sma_state.soc = 95
        sma_state.get_delay = 8.0
        sma_state.reset_requests()
        rega_state.reset_requests()
        env = os.environ.copy()
        env["SMA_MONITOR_ENV"] = str(addon / ".env")
        proc = subprocess.Popen(
            [str(addon / "bin" / "check_soc.sh")],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        deadline = time.time() + 5
        while time.time() < deadline and sma_state.get_requests == 0:
            time.sleep(0.05)
        os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            failures.append("SIGTERM test did not exit")
        check(proc.returncode == 143, f"exit 143 (got {proc.returncode})", failures)
        check(sma_state.logouts >= 1, "logout after SIGTERM", failures)
        check(not (addon / "state" / ".lock").exists(), "lock removed after SIGTERM", failures)
        sma_state.get_delay = 0.0

        print("\n10. Signal notification is detached and sent")
        addon2 = make_addon(tmp, sma_port, rega_port, signal_port, True, name="addon2")
        reset_state(addon2)
        (addon2 / "state").mkdir(parents=True)
        (addon2 / "state" / "signal").write_text("0\n")
        sma_state.soc = 96
        sma_state.reset_requests()
        rega_state.reset_requests()
        signal_state.reset_requests()
        result = run_check(addon2)
        check(result.returncode == 0, "main run exits 0", failures)
        deadline = time.time() + 8
        while time.time() < deadline and not signal_state.signal_requests:
            time.sleep(0.05)
        check(bool(signal_state.signal_requests), "notification request received", failures)
        if signal_state.signal_requests:
            query = parse_qs(urlparse(signal_state.signal_requests[0]).query)
            text = query.get("text", [""])[0]
            check("96" in text, "message contains the SoC", failures)
            check(query.get("phone", [""])[0] == DEFAULT_UUID, "UUID passed directly", failures)
            check(query.get("apikey", [""])[0] == "test-key", "api key passed", failures)

        print("\n10a. duplicate trigger inside the 60 minute window is suppressed")
        notify_state = addon2 / "state" / "notify_trigger"
        check(wait_until(notify_state.exists), "cooldown timestamp written", failures)
        first_timestamp = notify_state.read_text().strip() if notify_state.exists() else ""
        (addon2 / "state" / "signal").write_text("0\n")
        signal_state.reset_requests()
        result = run_check(addon2)
        time.sleep(1.5)
        check(result.returncode == 0, "main run exits 0", failures)
        check(not signal_state.signal_requests, "duplicate request suppressed", failures)
        check(
            notify_state.read_text().strip() == first_timestamp,
            "cooldown timestamp unchanged",
            failures,
        )

        print("\n10b. --test validates credentials without touching state")
        signal_before = (addon2 / "state" / "signal").read_text()
        signal_state.reset_requests()
        result = run_notify(addon2, "--test")
        check(result.returncode == 0, f"--test exits 0 (got {result.returncode})", failures)
        check(
            wait_until(lambda: bool(signal_state.signal_requests)),
            "test request received",
            failures,
        )
        if signal_state.signal_requests:
            query = parse_qs(urlparse(signal_state.signal_requests[0]).query)
            text = query.get("text", [""])[0]
            check(
                text == "[SMA] Connection test OK",
                "test message uses the compact English default",
                failures,
            )
            check("Überschuss" not in text, "test is not an overflow alert", failures)
            check("http" not in text, "test message contains no URL", failures)
        check(
            (addon2 / "state" / "signal").read_text() == signal_before,
            "state/signal unchanged by --test",
            failures,
        )
        check(
            notify_state.read_text().strip() == first_timestamp,
            "cooldown timestamp unchanged by --test",
            failures,
        )

        print("\n10c. German umlauts and spaces are URL-encoded")
        addon3 = make_addon(tmp, sma_port, rega_port, signal_port, True, name="addon3")
        reset_state(addon3)
        (addon3 / "state").mkdir(parents=True)
        (addon3 / "state" / "signal").write_text("0\n")
        with (addon3 / ".env").open("a") as env_file:
            env_file.write(
                'SIGNAL_MESSAGE_OVERFLOW="Achtung: Batteriespeicher hat {SOC}% '
                'erreicht! Überschuss verfügbar. Größe ß."\n'
            )
        sma_state.soc = 96
        sma_state.reset_requests()
        signal_state.reset_requests()
        result = run_check(addon3)
        check(result.returncode == 0, "main run exits 0", failures)
        check(
            wait_until(lambda: bool(signal_state.signal_requests)),
            "encoded request received",
            failures,
        )
        if signal_state.signal_requests:
            raw = signal_state.signal_requests[0]
            query = parse_qs(urlparse(raw).query)
            text = query.get("text", [""])[0]
            raw_lower = raw.lower()
            check(" " not in raw, "no literal spaces in URL", failures)
            check("%c3%9c" in raw_lower, "Ü is percent-encoded UTF-8", failures)
            check("%c3%9f" in raw_lower, "ß is percent-encoded UTF-8", failures)
            check(
                text
                == "Achtung: Batteriespeicher hat 96% erreicht! "
                "Überschuss verfügbar. Größe ß.",
                "decoded German message matches",
                failures,
            )

        print("\n10d. built-in messages follow UI_LANGUAGE=de")
        addon4 = make_addon(tmp, sma_port, rega_port, signal_port, True, name="addon4")
        reset_state(addon4)
        (addon4 / "state").mkdir(parents=True)
        (addon4 / "state" / "signal").write_text("0\n")
        with (addon4 / ".env").open("a") as env_file:
            env_file.write(
                'UI_LANGUAGE="de"\n'
                'SIGNAL_TEXT_TRIGGER=""\n'
                'SIGNAL_TEXT_RESET=""\n'
            )
        sma_state.soc = 96
        sma_state.reset_requests()
        signal_state.reset_requests()
        result = run_check(addon4)
        check(result.returncode == 0, "main run exits 0", failures)
        check(
            wait_until(lambda: bool(signal_state.signal_requests)),
            "German trigger request received",
            failures,
        )
        if signal_state.signal_requests:
            query = parse_qs(urlparse(signal_state.signal_requests[0]).query)
            text = query.get("text", [""])[0]
            check(
                text == "[SMA] Überschuss-Signal: 96%",
                "German trigger message matches",
                failures,
            )

        signal_state.reset_requests()
        result = run_notify(addon4, "--test")
        check(result.returncode == 0, "German --test exits 0", failures)
        check(
            wait_until(lambda: bool(signal_state.signal_requests)),
            "German test request received",
            failures,
        )
        if signal_state.signal_requests:
            query = parse_qs(urlparse(signal_state.signal_requests[0]).query)
            text = query.get("text", [""])[0]
            check(
                text == "[SMA] Verbindungstest OK",
                "German test message matches",
                failures,
            )

        print("\n10e. --message and NOTIFY_CUSTOM_TEXT dispatch one-off alerts")
        signal_state.reset_requests()
        result = run_notify(addon4, "--message", "Sentinella: custom --message test")
        check(result.returncode == 0, f"--message exits 0 (got {result.returncode})", failures)
        check(
            wait_until(lambda: bool(signal_state.signal_requests)),
            "custom --message request received",
            failures,
        )
        if signal_state.signal_requests:
            query = parse_qs(urlparse(signal_state.signal_requests[0]).query)
            check(query.get("text", [""])[0] == "Sentinella: custom --message test",
                  "custom --message text passed verbatim", failures)

        signal_state.reset_requests()
        custom_env = os.environ.copy()
        custom_env["SMA_MONITOR_ENV"] = str(addon4 / ".env")
        custom_env["NOTIFY_CUSTOM_TEXT"] = "Sentinella: custom env test"
        result = subprocess.run(
            [str(addon4 / "lib" / "notify_signal.sh")],
            env=custom_env, capture_output=True, text=True, timeout=20,
        )
        check(result.returncode == 0, f"NOTIFY_CUSTOM_TEXT exits 0 (got {result.returncode})", failures)
        check(
            wait_until(lambda: bool(signal_state.signal_requests)),
            "NOTIFY_CUSTOM_TEXT request received",
            failures,
        )
        if signal_state.signal_requests:
            query = parse_qs(urlparse(signal_state.signal_requests[0]).query)
            check(query.get("text", [""])[0] == "Sentinella: custom env test",
                  "NOTIFY_CUSTOM_TEXT text passed verbatim", failures)

        print("\n11. setup_variables.sh builds the ReGa payload")
        rega_state.reset_requests()
        env = os.environ.copy()
        env["SMA_MONITOR_ENV"] = str(addon2 / ".env")
        result = subprocess.run(
            ["sh", str(addon2 / "setup_variables.sh")],
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        body = "\n".join(rega_state.rega_bodies)
        check(result.returncode == 0, "setup exits 0", failures)
        check("OT_VARDP" in body, "variable type declared", failures)
        check("ivtFloat" in body, "SoC is a float", failures)
        check("ivtBinary" in body, "signal is binary", failures)
        check("ID_SYSTEM_VARIABLES" in body, "variables registered", failures)
        check("SV_Batterie_SoC" in body and "SV_Batterie_95_Signal" in body, "names in payload", failures)

        print("\n12. status.json is valid, published JSON")
        status = read_status(addon2)
        required = {
            "soc", "signal", "signal_state", "thresholds", "history",
            "ccu_status", "generated_at", "variables", "charging",
            "signal_gateway",
        }
        check(required.issubset(status.keys()), "all required fields present", failures)
        check(status.get("ui_language") == "en", "status.json reports the UI language", failures)
        check(isinstance(status["history"], list) and status["history"], "history present", failures)

        print("\n13. settings API returns the current configuration")
        result = run_cgi(addon2, "GET")
        status_code, config = parse_cgi(result)
        check(status_code == "200 OK", f"GET config returns 200 (got {status_code})", failures)
        legacy_status, legacy_config = parse_cgi(run_cgi(addon2, "GET", prefix="sma_battery"))
        check(
            legacy_status == "200 OK" and legacy_config.get("signal_phone") == DEFAULT_UUID,
            "GET config works identically under legacy /addons/sma_battery/ path",
            failures,
        )
        check(config.get("trigger_soc") == 95, "trigger level returned", failures)
        check(config.get("reset_soc") == 90, "reset level returned", failures)
        check(config.get("signal_phone") == DEFAULT_UUID, "UUID returned", failures)
        check(config.get("signal_apikey_set") is True, "API key presence reported", failures)
        check(config.get("sma_password_set") is True, "inverter password presence reported", failures)
        check(config.get("ui_language") == "en", "UI language returned", failures)
        check("test-key" not in result.stdout, "API key is never returned", failures)
        check("test-secret" not in result.stdout, "inverter password is never returned", failures)

        print("\n14. invalid settings are rejected before writing")
        env_path = addon2 / ".env"
        env_before = env_path.read_text()
        invalid_cases = [
            ({"trigger_soc": 150}, "trigger_soc"),
            ({"reset_soc": -1}, "reset_soc"),
            ({"trigger_soc": 80, "reset_soc": 90}, "trigger_soc"),
            ({"signal_phone": "not-a-uuid"}, "signal_phone"),
            ({"signal_phone": "0171 1234567"}, "signal_phone"),
            ({"sma_ip": "192.168.1.1/24"}, "sma_ip"),
            ({"sma_port": 70000}, "sma_port"),
            ({"ui_language": "fr"}, "ui_language"),
        ]
        for payload, field in invalid_cases:
            result = run_cgi(addon2, "POST", body=json.dumps(payload))
            status_code, error = parse_cgi(result)
            check(
                status_code.startswith("400") and error.get("field") == field,
                f"rejects {field}={payload.get(field)!r}",
                failures,
            )
        check(env_path.read_text() == env_before, "rejected input leaves .env unchanged", failures)

        result = run_cgi(addon2, "POST", body=json.dumps({
            "signal_phone": "+491701234567",
            "signal_api_key": "alias-key-99",
        }))
        status_code, saved = parse_cgi(result)
        env_text = env_path.read_text()
        check(
            status_code == "200 OK" and saved.get("signal_phone") == "+491701234567",
            "accepts an E.164 phone number as Signal recipient",
            failures,
        )
        check(
            "SIGNAL_APIKEY='alias-key-99'" in env_text,
            "signal_api_key alias is persisted to .env",
            failures,
        )
        # Restore the fixture key for the later atomic-write assertions.
        run_cgi(addon2, "POST", body=json.dumps({"signal_apikey": "test-key"}))

        print("\n15. valid settings are written atomically")
        env_path.write_text("# preserved comment\n" + env_path.read_text())
        env_path.chmod(0o600)
        payload = {
            "trigger_soc": 96,
            "reset_soc": 91,
            "signal_enabled": True,
            "signal_phone": UPDATED_UUID,
            "sma_ip": "10.1.2.3",
            "sma_port": 8443,
        }
        result = run_cgi(addon2, "POST", body=json.dumps(payload))
        status_code, saved = parse_cgi(result)
        env_text = env_path.read_text()
        check(status_code == "200 OK", f"POST config returns 200 (got {status_code})", failures)
        check(saved.get("trigger_soc") == 96 and saved.get("reset_soc") == 91, "new thresholds returned", failures)
        check(saved.get("signal_apikey_set") is True, "API key kept when field omitted", failures)
        check(saved.get("sma_password_set") is True, "password kept when field omitted", failures)
        check("THRESHOLD_TRIGGER='96'" in env_text, "threshold written to .env", failures)
        check(f"SIGNAL_PHONE='{UPDATED_UUID}'" in env_text, "UUID written to .env", failures)
        check("# preserved comment" in env_text, "comments preserved during rewrite", failures)
        check("SMA_PASS='test-secret'" in env_text, "existing secret preserved", failures)
        check(
            "SIGNAL_APIKEY='test-key'" in env_text or 'SIGNAL_APIKEY="test-key"' in env_text,
            "existing API key preserved",
            failures,
        )
        check((env_path.stat().st_mode & 0o777) == 0o600, ".env stays mode 600", failures)
        check(not list(addon2.glob(".env.tmp*")), "no temporary files left behind", failures)
        check(not (addon2 / "state" / ".config.lock").exists(), "config lock released", failures)

        print("\n15a. UI language is persisted through the settings API")
        result = run_cgi(addon4, "POST", body=json.dumps({"ui_language": "en"}))
        status_code, saved = parse_cgi(result)
        check(status_code == "200 OK", f"language POST returns 200 (got {status_code})", failures)
        check(saved.get("ui_language") == "en", "language returned in the response", failures)
        check('UI_LANGUAGE=\'en\'' in (addon4 / ".env").read_text(), "language written to .env", failures)
        status_code, config = parse_cgi(run_cgi(addon4, "GET"))
        check(status_code == "200 OK" and config.get("ui_language") == "en",
              "language survives a settings reload", failures)

        print("\n15b. Signal Account UUID is trimmed and passed directly to CallMeBot without phone normalization")
        result = run_cgi(addon4, "POST", body=json.dumps({"signal_phone": f"  {UPDATED_UUID}  "}))
        status_code, saved = parse_cgi(result)
        check(
            status_code == "200 OK" and saved.get("signal_phone") == UPDATED_UUID,
            "trims whitespace around Signal Account UUID on save",
            failures,
        )
        check(
            f"SIGNAL_PHONE='{UPDATED_UUID}'" in (addon4 / ".env").read_text(),
            "writes exact UUID with hyphens intact to .env",
            failures,
        )
        signal_state.reset_requests()
        result = run_notify(addon4, "--test")
        check(result.returncode == 0, "notify_signal.sh --test with UUID exits 0", failures)
        check(
            wait_until(lambda: bool(signal_state.signal_requests)),
            "UUID test request received",
            failures,
        )
        if signal_state.signal_requests:
            raw_req = signal_state.signal_requests[0]
            query = parse_qs(urlparse(raw_req).query)
            check(
                f"phone={UPDATED_UUID}" in raw_req,
                "UUID is passed directly in query string with hyphens intact",
                failures,
            )
            check(
                query.get("phone", [""])[0] == UPDATED_UUID,
                "gateway receives exact UUID",
                failures,
            )

        print("\n15c. status.json gateway state follows stored credentials")
        addon5 = make_addon(tmp, sma_port, rega_port, signal_port, True, name="addon5")
        reset_state(addon5)
        env5 = addon5 / ".env"
        lines = []
        for line in env5.read_text().splitlines():
            if line.startswith("SIGNAL_PHONE="):
                line = 'SIGNAL_PHONE=""'
            elif line.startswith("SIGNAL_APIKEY="):
                line = 'SIGNAL_APIKEY=""'
            elif line.startswith("SIGNAL_ENABLED="):
                line = 'SIGNAL_ENABLED="false"'
            lines.append(line)
        env5.write_text("\n".join(lines) + "\n")
        sma_state.soc = 90
        wait_until(lambda: not (addon4 / "state" / ".lock").exists(), timeout=5.0)
        result = run_check(addon5)
        check(result.returncode == 0, "run without Signal credentials exits 0", failures)
        check(
            read_status(addon5).get("signal_gateway") == "Deaktiviert",
            "status.json reports the gateway as disabled without credentials",
            failures,
        )
        with env5.open("a") as env_file:
            env_file.write(f'SIGNAL_PHONE="{DEFAULT_UUID}"\nSIGNAL_APIKEY="test-key"\n')
        result = run_check(addon5)
        check(result.returncode == 0, "run with Signal credentials exits 0", failures)
        check(
            read_status(addon5).get("signal_gateway") == "CallMeBot (aktiv)",
            "status.json reports the gateway as active with credentials",
            failures,
        )

        print("\n15d. signal_enabled accepts on/off/1/0 and empty API keys never erase the stored key")
        addon6 = make_addon(tmp, sma_port, rega_port, signal_port, True, name="addon6")
        reset_state(addon6)
        env6 = addon6 / ".env"
        for raw, expected in (("on", "true"), ("1", "true"), ("off", "false"), ("0", "false")):
            result = run_cgi(addon6, "POST", body=json.dumps({"signal_enabled": raw}))
            status_code, saved = parse_cgi(result)
            env_text = env6.read_text()
            check(
                status_code == "200 OK" and saved.get("signal_enabled") == (expected == "true"),
                f"signal_enabled={raw!r} normalizes to {expected}",
                failures,
            )
            check(
                f"SIGNAL_ENABLED='{expected}'" in env_text
                or f'SIGNAL_ENABLED="{expected}"' in env_text,
                f"SIGNAL_ENABLED written as {expected} for {raw!r}",
                failures,
            )
        result = run_cgi(addon6, "POST", body=json.dumps({
            "signal_phone": DEFAULT_UUID,
            "signal_api_key": "",
            "signal_enabled": "on",
        }))
        status_code, saved = parse_cgi(result)
        env_text = env6.read_text()
        check(status_code == "200 OK", "empty signal_api_key payload is accepted", failures)
        check(saved.get("signal_apikey_set") is True, "stored API key still reported as set", failures)
        check(
            "test-key" in env_text,
            "empty signal_api_key does not erase the stored key",
            failures,
        )

        print("\n15e. notify_disabled persists to .env and config/config.env")
        for raw, expected in ((True, "1"), (False, "0")):
            result = run_cgi(addon6, "POST", body=json.dumps({"notify_disabled": raw}))
            status_code, saved = parse_cgi(result)
            env_text = env6.read_text()
            plugin_env = addon6 / "config" / "config.env"
            plugin_text = plugin_env.read_text() if plugin_env.exists() else ""
            check(
                status_code == "200 OK" and saved.get("notify_disabled") is raw,
                f"notify_disabled={raw} round-trips through the API",
                failures,
            )
            check(
                f"NOTIFY_DISABLED='{expected}'" in env_text,
                f"NOTIFY_DISABLED written as {expected} in .env",
                failures,
            )
            check(
                f"NOTIFY_DISABLED='{expected}'" in plugin_text,
                f"NOTIFY_DISABLED written as {expected} in config/config.env",
                failures,
            )
        result = run_cgi(addon6, "POST", body=json.dumps({"notify_disabled": "maybe"}))
        status_code, _ = parse_cgi(result)
        check(status_code == "400 Bad Request", "invalid notify_disabled is rejected", failures)

        print("\n16. test notification is dispatched in the background")
        signal_before = (addon2 / "state" / "signal").read_text()
        signal_state.reset_requests()
        result = run_cgi(addon2, "POST", "test_signal", body="{}")
        status_code, started = parse_cgi(result)
        check(status_code.startswith("202"), f"test queued (got {status_code})", failures)
        check(started.get("status") == "queued", "test endpoint reports queued", failures)
        check(
            wait_until(lambda: bool(signal_state.signal_requests)),
            "test notification reached the gateway",
            failures,
        )
        if signal_state.signal_requests:
            query = parse_qs(urlparse(signal_state.signal_requests[0]).query)
            text = query.get("text", [""])[0]
            check(
                text == "[SMA] Connection test OK",
                "test message is clearly marked",
                failures,
            )
            check(query.get("phone", [""])[0] == UPDATED_UUID, "test uses the saved UUID", failures)

        deadline = time.time() + 8
        test_status = ""
        while time.time() < deadline:
            status_code, reported = parse_cgi(run_cgi(addon2, "GET", "test_signal"))
            test_status = reported.get("status", "")
            if test_status in {"sent", "failed"}:
                break
            time.sleep(0.1)
        check(test_status == "sent", f"test result reported as sent (got {test_status})", failures)
        check(
            (addon2 / "state" / "signal").read_text() == signal_before,
            "test does not change the battery signal state",
            failures,
        )

        if shutil.which("node"):
            print("\n17. CallMeBot onboarding message parser in web/app.js")
            node_script = """
const fs = require("fs");
const code = fs.readFileSync(process.argv[1], "utf8");
const uuidMatch = code.match(/function isSignalUuid\\([\\s\\S]*?\\n    \\}/);
const parseMatch = code.match(/function parseCallMeBotMessage\\([\\s\\S]*?\\n    \\}/);
if (!uuidMatch || !parseMatch) {
    process.exit(2);
}
const fn = new Function(uuidMatch[0] + "\\n" + parseMatch[0] + "\\nreturn parseCallMeBotMessage;")();
const samples = [
    {
        input: "APIKey created for Signal CallMeBot!!\\nThe APIKey created for you is: 653590\\nYou can now send messages using the API.\\nhttps://signal.callmebot.com/signal/send.php?phone=98526357-0cec-4a2b-8f1d-123456789abc&apikey=653590&text=This+is+a+test",
        phone: "98526357-0cec-4a2b-8f1d-123456789abc",
        apikey: "653590"
    },
    {
        input: "https://signal.callmebot.com/signal/send.php?phone=98526357-0cec-4e7f-9d60-d854432414d3&apikey=abc123XYZ&text=Hello",
        phone: "98526357-0cec-4e7f-9d60-d854432414d3",
        apikey: "abc123XYZ"
    },
    {
        input: "The APIKey created for you is:   998877  \\nYour UUID is 123e4567-e89b-12d3-a456-426614174000",
        phone: "123e4567-e89b-12d3-a456-426614174000",
        apikey: "998877"
    },
    {
        input: "apikey: 445566\\nphone=+491711234567",
        phone: "+491711234567",
        apikey: "445566"
    },
    {
        input: "ApiKey: '778899'\\nPhone: '+49 171 1234567'",
        phone: "+491711234567",
        apikey: "778899"
    },
    {
        input: "{ \\"apikey\\": \\"123456\\", \\"phone\\": \\"+491701234567\\" }",
        phone: "+491701234567",
        apikey: "123456"
    },
    {
        input: "apikey=445566&phone=98526357-0cec-4e7f-9d60-d854432414d3&text=Hello",
        phone: "98526357-0cec-4e7f-9d60-d854432414d3",
        apikey: "445566"
    },
    {
        input: "apikey: 445566.\\nphone: +491711234567!",
        phone: "+491711234567",
        apikey: "445566"
    },
    {
        input: "Send to 98526357-0cec-4e7f-9d60-d854432414d3:abc123XYZ, thanks",
        phone: "98526357-0cec-4e7f-9d60-d854432414d3",
        apikey: "abc123XYZ"
    }
];
for (const s of samples) {
    const res = fn(s.input);
    if (res.phone !== s.phone || res.apikey !== s.apikey) {
        console.error("Mismatch:", s, "got:", res);
        process.exit(1);
    }
}
"""
            node_res = subprocess.run(
                ["node", "-e", node_script, str(ROOT / "web" / "app.js")],
                capture_output=True,
                text=True,
                timeout=10,
            )
            check(
                node_res.returncode == 0,
                f"parseCallMeBotMessage extracts UUID & API key across CallMeBot formats ({node_res.stderr.strip() or 'ok'})",
                failures,
            )

            print("\n18. Streamlined EN/DE UI terminology, title, UUID-only labels, and footer in web/")
            i18n_script = """
const fs = require("fs");
const code = fs.readFileSync(process.argv[1], "utf8");
const html = fs.readFileSync(process.argv[2], "utf8");
const i18nMatch = code.match(/var I18N = (\\{[\\s\\S]*?\\n    \\});/);
if (!i18nMatch) process.exit(2);
const I18N = new Function("return " + i18nMatch[1])();
const assertEq = (actual, expected, label) => {
    if (actual !== expected) {
        console.error(label + ": expected " + JSON.stringify(expected) + ", got " + JSON.stringify(actual));
        process.exit(1);
    }
};
assertEq(I18N.en.pageTitle, "SENTINELLA · CCU3 Energy & System Monitor", "EN pageTitle");
assertEq(I18N.de.pageTitle, "SENTINELLA · CCU3 Energie- & Systemwächter", "DE pageTitle");
assertEq(I18N.en.brandSub, "Energy & System Monitor for CCU3", "EN brandSub");
assertEq(I18N.de.brandSub, "Energie- & Systemstatus für CCU3", "DE brandSub");
assertEq(I18N.en.notifyMute, "Mute all notifications", "EN notify mute label");
assertEq(I18N.de.notifyMute, "Benachrichtigungen stummschalten (Mute)", "DE notify mute label");
assertEq(I18N.en.hysteresisSignal, "Excess Signal", "EN signal box label");
assertEq(I18N.de.hysteresisSignal, "Überschuss-Signal", "DE signal box label");
assertEq(I18N.en.thresholdCorridor, "Thresholds", "EN slider title");
assertEq(I18N.de.thresholdCorridor, "Schaltschwellen", "DE slider title");
assertEq(I18N.en.legendBounds, "Thresholds", "EN chart bounds");
assertEq(I18N.de.legendBounds, "Schaltschwellen", "DE chart bounds");
assertEq(I18N.en.phoneLabel, "Signal Account UUID / Phone", "EN phoneLabel");
assertEq(I18N.de.phoneLabel, "Signal Account UUID / Phone", "DE phoneLabel");
assertEq(I18N.en.quickSetupLabel, "CallMeBot Onboarding Message", "EN quickSetupLabel");
assertEq(I18N.en.quickSetupHint, "Paste activation message from CallMeBot to automatically extract UUID and API key.", "EN quickSetupHint");
assertEq(I18N.de.quickSetupHint, "Nachricht vom CallMeBot hier einfügen, um UUID und API-Key automatisch zu übernehmen.", "DE quickSetupHint");
assertEq(I18N.de.signalCopyActive, "Aktiv. Schaltet ab unter {reset}%.", "DE active signal copy");
assertEq(I18N.de.signalCopyHeld, "Aktiv. Schaltet ab unter {reset}%.", "DE held signal copy");
assertEq(I18N.de.signalCopyInactive, "Inaktiv. Schaltet ein ab {trigger}%.", "DE inactive signal copy");
assertEq(I18N.en.signalCopyActive, "Active. Turns off below {reset}%.", "EN active signal copy");
assertEq(I18N.en.signalCopyInactive, "Inactive. Turns on at {trigger}%.", "EN inactive signal copy");
if (!html.includes("<title>SENTINELLA · CCU3 Energie- &amp; Systemwächter</title>")) {
    console.error("HTML title does not carry the CCU3 energy and system monitor branding");
    process.exit(1);
}
if (!/id="notify_disabled"/.test(html) || !/for="notify_disabled"/.test(html)) {
    console.error("NOTIFY_DISABLED mute toggle missing in HTML");
    process.exit(1);
}
if (!html.includes('placeholder="98526357-0cec-4e7f-9d60-d854432414d3"')) {
    console.error("UUID placeholder missing in HTML");
    process.exit(1);
}
if (!html.includes("<span>SENTINELLA · CCU3</span>") || html.includes("footerTagline")) {
    console.error("Footer not simplified properly");
    process.exit(1);
}
"""
            i18n_res = subprocess.run(
                ["node", "-e", i18n_script, str(ROOT / "web" / "app.js"), str(ROOT / "web" / "index.html")],
                capture_output=True,
                text=True,
                timeout=10,
            )
            check(
                i18n_res.returncode == 0,
                f"EN/DE UI strings and footer match streamlined copy ({i18n_res.stderr.strip() or 'ok'})",
                failures,
            )

            print("\n19. Signal notifications toggle locks credentials until enabled")
            toggle_script = """
const fs = require("fs");
const code = fs.readFileSync(process.argv[1], "utf8");
const html = fs.readFileSync(process.argv[2], "utf8");
const fail = (label) => { console.error(label); process.exit(1); };
if (!/id="signal_enabled"/.test(html)) fail("signal_enabled toggle id missing");
if (!/for="signal_enabled"/.test(html)) fail("signal_enabled label target missing");
if (!/id="signal_credentials_group"/.test(html)) fail("signal_credentials_group container missing");
const groupMatch = html.match(/id="signal_credentials_group"[\\s\\S]*?<\\/fieldset>/);
if (!groupMatch) fail("signal_credentials_group is not closed before the fieldset ends");
for (const id of ["callmebot-paste", "signal-phone", "signal-apikey"]) {
    if (!groupMatch[0].includes('id="' + id + '"')) fail(id + " is outside the locked group");
}
if (!/data-signal-control/.test(html)) fail("test notification is not marked as a Signal control");
if (!/function setSignalLocked\\(/.test(code)) fail("setSignalLocked missing");
if (!/group\\.querySelectorAll\\("input, textarea, button, select"\\)/.test(code)) fail("lock does not disable grouped controls");
if (!/signal_enabled:\\s*true/.test(code)) fail("auto-save does not force signal_enabled true");
if (!/isMaskedApiKey\\(/.test(code)) fail("masked API key guard missing");
if (/payload\\.signal_enabled = el\\.signalEnabled\\.checked/.test(code)) fail("auto-save still copies an unchecked toggle");
"""
            toggle_res = subprocess.run(
                ["node", "-e", toggle_script, str(ROOT / "web" / "app.js"), str(ROOT / "web" / "index.html")],
                capture_output=True,
                text=True,
                timeout=10,
            )
            check(
                toggle_res.returncode == 0,
                f"toggle gates credentials, auto-save forces enabled and preserves masked keys ({toggle_res.stderr.strip() or 'ok'})",
                failures,
            )

        print("\n20. plugins API returns concatenated JSON array of modular plugins")
        # Subcase A: No plugins exist -> returns []
        empty_plugins_res = run_cgi(addon2, "GET", "plugins")
        status_line, empty_plugins = parse_cgi(empty_plugins_res)
        check(status_line == "Content-Type: application/json; charset=utf-8", "plugins headers correct", failures)
        check(empty_plugins == [], f"empty plugins dir returns [] (got {empty_plugins})", failures)

        # Subcase B: test fixtures are copied into the isolated test add-on only,
        # never into the repository's production state/plugins directory.
        fixture_dir = ROOT / "tests" / "fixtures" / "plugins"
        fixture_names = ["01_zoe.json", "02_forecast.json", "03_wallbox.json"]
        plugins_state = addon2 / "state" / "plugins"
        plugins_state.mkdir(parents=True, exist_ok=True)
        fixture_payloads = {}
        for name in fixture_names:
            source = fixture_dir / name
            check(source.is_file(), f"test fixture {name} exists", failures)
            if not source.is_file():
                continue
            shutil.copy2(source, plugins_state / name)
            fixture_payloads[name] = json.loads(source.read_text())

        plugins_res = run_cgi(addon2, "GET", "plugins")
        status_line, plugins_array = parse_cgi(plugins_res)
        check(isinstance(plugins_array, list), "plugins response is a JSON list", failures)
        check(
            len(plugins_array) == len(fixture_payloads),
            f"plugins response has {len(fixture_payloads)} entries (got {len(plugins_array)})",
            failures,
        )
        plugin_ids = {p.get("id") for p in plugins_array if isinstance(p, dict)}
        expected_ids = {p.get("id") for p in fixture_payloads.values()}
        check(plugin_ids == expected_ids, f"plugin IDs match fixtures (got {plugin_ids})", failures)
        for payload in fixture_payloads.values():
            check(
                any(entry == payload for entry in plugins_array),
                f"fixture {payload.get('id')} JSON matches original object",
                failures,
            )
        check(
            not any((ROOT / "state" / "plugins" / name).exists() for name in fixture_names),
            "plugins.cgi test does not pollute production state/plugins",
            failures,
        )

        if shutil.which("node"):
            print("\n21. web/app.js and web/index.html plugins grid validation")
            frontend_plugin_script = r"""
const fs = require("fs");
const appCode = fs.readFileSync(process.argv[1], "utf8");
const htmlCode = fs.readFileSync(process.argv[2], "utf8");
const fail = (msg) => { console.error(msg); process.exit(1); };

// 1. Verify HTML anchor
if (!htmlCode.includes('id="plugins-section"')) fail("missing plugins-section in index.html");
if (!htmlCode.includes('class="plugins-section"')) fail("missing class plugins-section in index.html");
if (!htmlCode.includes('id="plugins-grid"')) fail("missing plugins-grid in index.html");
if (!htmlCode.includes('class="plugins-grid"')) fail("missing class plugins-grid in index.html");
if (!htmlCode.includes('data-i18n="pluginsTitle"')) fail("missing data-i18n pluginsTitle in index.html");

// 2. Verify JS functions & templates
if (!appCode.includes("fetchAndRenderPlugins")) fail("fetchAndRenderPlugins missing in app.js");
if (!appCode.includes("renderPluginCard")) fail("renderPluginCard missing in app.js");
if (!appCode.includes("escapeHtml")) fail("escapeHtml missing in app.js");

// 3. Test renderPluginCard logic in a mocked DOM environment
const pluginI18nMatch = appCode.match(/var PLUGIN_I18N = \{[\s\S]*?\n    \};/);
const translatePluginMatch = appCode.match(/function translatePluginText\([\s\S]*?\n    \}/);
const escapeHtmlMatch = appCode.match(/function escapeHtml\([\s\S]*?\n    \}/);
const secondaryMetricsMatch = appCode.match(/function renderSecondaryMetrics\([\s\S]*?\n    \}/);
const renderPluginCardMatch = appCode.match(/function renderPluginCard\([\s\S]*?\n    \}/);

if (!pluginI18nMatch || !translatePluginMatch || !escapeHtmlMatch || !secondaryMetricsMatch || !renderPluginCardMatch) {
    fail("could not extract plugin functions from app.js");
}

const mockEnv = `
var currentLanguage = "de";
const document = {
    createElement: function(tag) {
        return {
            tagName: tag,
            className: "",
            innerHTML: "",
            setAttribute: function(k, v) { this[k] = v; }
        };
    }
};
` + pluginI18nMatch[0] + "\n" + translatePluginMatch[0] + "\n" + escapeHtmlMatch[0] + "\n" + secondaryMetricsMatch[0] + "\n" + renderPluginCardMatch[0] + "\n" + `

// Test Layout: stat
const statCard = renderPluginCard({
    layout: "stat",
    title: "Solar Production",
    status_badge: "AKTIV",
    status_color: "green",
    primary: { value: 4.8, unit: "kW", label: "Peak Generation" },
    secondary_metrics: [{ label: "Daily Total", value: 24.5, unit: "kWh" }]
});
if (!statCard.innerHTML.includes("Solar Production")) throw new Error("statCard title missing");
if (!statCard.innerHTML.includes("4.8")) throw new Error("statCard value missing");
if (!statCard.innerHTML.includes("kW")) throw new Error("statCard unit missing");
if (!statCard.innerHTML.includes("AKTIV")) throw new Error("statCard badge missing");
if (!statCard.innerHTML.includes("Daily Total")) throw new Error("statCard secondary metrics missing");

// Test Layout: delta
const deltaCard = renderPluginCard({
    layout: "delta",
    title: "Grid Feed-In",
    status_badge: "EXPORT",
    status_color: "blue",
    primary: { value: 3.2, unit: "kW" },
    delta: { direction: "up", value: "+1.2 kW", comparison: "vs. Yesterday: +3.2 kWh" }
});
if (!deltaCard.innerHTML.includes("Grid Feed-In")) throw new Error("deltaCard title missing");
if (!deltaCard.innerHTML.includes("+1.2 kW")) throw new Error("deltaCard delta value missing");
if (!deltaCard.innerHTML.includes("vs. Yesterday: +3.2 kWh")) throw new Error("deltaCard comparison missing");

// Test Layout: list
const listCard = renderPluginCard({
    layout: "list",
    title: "SG-Ready Heat Pump",
    status_badge: "BOOST",
    status_color: "green",
    secondary_metrics: [
        { label: "Compressor", value: "Active", unit: "" },
        { label: "Target Temp", value: 55, unit: "°C" }
    ]
});
if (!listCard.innerHTML.includes("SG-Ready Heat Pump")) throw new Error("listCard title missing");
if (!listCard.innerHTML.includes("Compressor")) throw new Error("listCard row 1 missing");
if (!listCard.innerHTML.includes("Target Temp")) throw new Error("listCard row 2 missing");

// Test XSS safety
const xssCard = renderPluginCard({
    layout: "stat",
    title: "<script>alert('xss')</script>",
    primary: { value: "\\"><img src=x onerror=1>", unit: "" }
});
if (xssCard.innerHTML.includes("<script>")) throw new Error("XSS script tag not escaped");
if (xssCard.innerHTML.includes("<img")) throw new Error("XSS img tag not escaped");
`;

eval(mockEnv);
"""
            fe_res = subprocess.run(
                ["node", "-e", frontend_plugin_script, str(ROOT / "web" / "app.js"), str(ROOT / "web" / "index.html")],
                capture_output=True,
                text=True,
                timeout=10,
            )
            check(
                fe_res.returncode == 0,
                f"web/app.js & web/index.html plugin layout and XSS checks pass ({fe_res.stderr.strip() or 'ok'})",
                failures,
            )

        print("\n22. forecast.solar plugin and test fixtures")
        plugin_path = ROOT / "plugins.d" / "30_forecast_solar.sh"
        check(plugin_path.is_file(), "plugins.d/30_forecast_solar.sh exists", failures)
        syntax_res = subprocess.run(
            ["sh", "-n", str(plugin_path)],
            capture_output=True,
            text=True,
            timeout=10,
        )
        check(
            syntax_res.returncode == 0,
            f"30_forecast_solar.sh passes sh -n ({syntax_res.stderr.strip() or 'ok'})",
            failures,
        )

        fc_addon = tmp / "forecast-addon"
        (fc_addon / "plugins.d").mkdir(parents=True)
        (fc_addon / "config" / "plugins").mkdir(parents=True)
        fc_script = fc_addon / "plugins.d" / "30_forecast_solar.sh"
        shutil.copy2(plugin_path, fc_script)
        fc_script.chmod(0o755)
        # Optional plugin, disabled on clean installs: enable explicitly for the
        # functional forecast tests.
        (fc_addon / "config" / "plugins.env").write_text("PLUGIN_FORECAST_SOLAR='1'\n")
        fc_json_path = fc_addon / "state" / "plugins" / "forecast_solar.json"

        fc_env = os.environ.copy()
        fc_env["FORECAST_API_URL"] = f"http://127.0.0.1:{forecast_port}/estimate"
        fc_env.pop("FORECAST_STATE_DIR", None)

        # Unconfigured forecast_solar must NOT query the API and must emit a SETUP card.
        forecast_state.reset_requests()
        fc_unconf_res = subprocess.run(
            [str(fc_script)], env=fc_env, capture_output=True, text=True, timeout=20
        )
        check(fc_unconf_res.returncode == 0, "unconfigured forecast plugin exits 0", failures)
        check(not forecast_state.forecast_requests, "unconfigured forecast plugin does not query API", failures)
        check(fc_json_path.is_file(), "unconfigured forecast plugin writes setup card", failures)
        fc_unconf_data = json.loads(fc_json_path.read_text()) if fc_json_path.is_file() else {}
        check(fc_unconf_data.get("title") == "PV-PROGNOSE (EXP)", f"unconfigured title is PV-PROGNOSE (EXP) (got {fc_unconf_data.get('title')!r})", failures)
        check(fc_unconf_data.get("status_badge") == "SETUP", f"unconfigured badge is SETUP (got {fc_unconf_data.get('status_badge')!r})", failures)
        check(fc_unconf_data.get("status_color") == "blue", f"unconfigured color is blue (got {fc_unconf_data.get('status_color')!r})", failures)
        check(
            fc_unconf_data.get("primary") == {"value": "KONFIG", "unit": "", "label": "Parameter in Einstellungen definieren"},
            f"unconfigured primary is KONFIG / Parameter in Einstellungen definieren (got {fc_unconf_data.get('primary')})",
            failures,
        )

        # Now configure explicit parameters and verify live forecast
        (fc_addon / "config" / "plugins" / "forecast_solar.env").write_text(
            'FORECAST_LAT="51.43"\n'
            'FORECAST_LON="7.76"\n'
            'FORECAST_DEC="35"\n'
            'FORECAST_AZ="0"\n'
            'FORECAST_KWP="10"\n'
        )

        forecast_state.reset_requests()
        fc_result = subprocess.run(
            [str(fc_script)], env=fc_env, capture_output=True, text=True, timeout=20
        )
        check(
            fc_result.returncode == 0,
            f"forecast plugin exits 0 (got {fc_result.returncode})",
            failures,
        )
        check(bool(forecast_state.forecast_requests), "forecast API queried once", failures)
        check(fc_json_path.is_file(), "forecast_solar.json written", failures)
        fc_data = json.loads(fc_json_path.read_text()) if fc_json_path.is_file() else {}
        check(fc_data.get("layout") == "delta", "forecast card uses delta layout", failures)
        check(fc_data.get("id") == "forecast_solar", "forecast card id", failures)
        check(fc_data.get("title") == "PV-PROGNOSE (EXP)", "forecast card title (DE default)", failures)
        check(
            fc_data.get("status_badge") in {"SONNIG [EXP]", "MODERAT [EXP]", "BEWÖLKT [EXP]"},
            f"forecast badge set with [EXP] (got {fc_data.get('status_badge')!r})",
            failures,
        )
        check(
            fc_data.get("status_color") in {"green", "blue", "neutral"},
            "forecast badge color valid",
            failures,
        )
        fc_primary = fc_data.get("primary") or {}
        fc_delta = fc_data.get("delta") or {}
        fc_metrics = fc_data.get("secondary_metrics") or []
        check(
            isinstance(fc_primary.get("value"), (int, float))
            and abs(float(fc_primary["value"]) - 18.4) < 0.06,
            f"today's yield is 18.4 kWh (got {fc_primary.get('value')!r})",
            failures,
        )
        check(fc_primary.get("unit") == "kWh", "primary unit is kWh", failures)
        check(fc_primary.get("label") == "PROGNOSE HEUTE", "primary label is PROGNOSE HEUTE", failures)
        check(fc_delta.get("direction") == "down", "delta points down vs. tomorrow", failures)
        check(fc_delta.get("value") == "-3.2 kWh", "delta value is -3.2 kWh", failures)
        check(fc_delta.get("comparison") == "von gestern", "delta comparison label (DE)", failures)
        fc_labels = {m.get("label") for m in fc_metrics if isinstance(m, dict)}
        check({"MORGEN", "SPITZE"}.issubset(fc_labels), "secondary metrics present (DE)", failures)

        # Offline must keep the last good card byte-for-byte.
        before = fc_json_path.read_text()
        fc_env_offline = os.environ.copy()
        fc_env_offline["FORECAST_API_URL"] = "http://127.0.0.1:1/estimate"
        fc_env_offline.pop("FORECAST_STATE_DIR", None)
        offline_res = subprocess.run(
            [str(fc_script)], env=fc_env_offline, capture_output=True, text=True, timeout=20
        )
        check(offline_res.returncode == 0, "offline run still exits 0", failures)
        check(fc_json_path.read_text() == before, "existing card kept when offline", failures)

        # Without a previous card the plugin publishes a neutral badge instead.
        fc_json_path.unlink()
        offline_res = subprocess.run(
            [str(fc_script)], env=fc_env_offline, capture_output=True, text=True, timeout=20
        )
        check(offline_res.returncode == 0, "offline fallback exits 0", failures)
        check(fc_json_path.is_file(), "offline fallback writes a card", failures)
        neutral = json.loads(fc_json_path.read_text()) if fc_json_path.is_file() else {}
        check(neutral.get("status_badge") == "OFFLINE", "offline badge is neutral", failures)
        check(neutral.get("layout") == "delta", "offline card keeps the delta layout", failures)
        check(
            isinstance(neutral.get("secondary_metrics"), list),
            "offline card has a metrics list",
            failures,
        )

        fixtures_dir = ROOT / "tests" / "fixtures" / "plugins"
        expected_fixtures = {
            "01_zoe.json": ("stat", "LÄDT"),
            "02_forecast.json": ("delta", "OPTIMAL"),
            "03_wallbox.json": ("list", "BEREIT"),
        }
        for name, (layout, badge) in expected_fixtures.items():
            fixture = fixtures_dir / name
            check(fixture.is_file(), f"{name} exists in tests/fixtures/plugins", failures)
            if not fixture.is_file():
                continue
            payload = json.loads(fixture.read_text())
            check(payload.get("layout") == layout, f"{name} layout is {layout}", failures)
            check(payload.get("status_badge") == badge, f"{name} badge is {badge}", failures)
            check(
                isinstance(payload.get("secondary_metrics"), list),
                f"{name} has secondary metrics",
                failures,
            )
            check(
                not (ROOT / "state" / "plugins" / name).exists(),
                f"{name} is not shipped in production state/plugins",
                failures,
            )
        check(
            (ROOT / "state" / "plugins" / ".gitkeep").is_file(),
            "state/plugins keeps only .gitkeep",
            failures,
        )
        check(
            not (ROOT / "fixtures" / "dev").exists(),
            "legacy fixtures/dev directory is gone",
            failures,
        )

        print("\n23. Renault Zoe plugin, token caching, settings API & WebUI integration")
        zoe_plugin_path = ROOT / "plugins.d" / "20_renault_zoe.sh"
        renault_example_path = ROOT / "config" / "plugins" / "renault.env.example"
        check(zoe_plugin_path.is_file(), "plugins.d/20_renault_zoe.sh exists", failures)
        check(renault_example_path.is_file(), "config/plugins/renault.env.example exists", failures)
        if renault_example_path.is_file():
            ex_text = renault_example_path.read_text()
            for expected_line in ('RENAULT_USER=""', 'RENAULT_PASS=""', 'RENAULT_VIN=""'):
                check(
                    expected_line in ex_text,
                    f"renault.env.example contains {expected_line}",
                    failures,
                )

        zoe_syntax = subprocess.run(
            ["sh", "-n", str(zoe_plugin_path)],
            capture_output=True,
            text=True,
            timeout=10,
        )
        check(
            zoe_syntax.returncode == 0,
            f"20_renault_zoe.sh passes sh -n ({zoe_syntax.stderr.strip() or 'ok'})",
            failures,
        )

        zoe_addon = make_addon(tmp, sma_port, rega_port, signal_port, False, name="zoe-addon")
        (zoe_addon / "plugins.d").mkdir(parents=True, exist_ok=True)
        (zoe_addon / "config" / "plugins").mkdir(parents=True, exist_ok=True)
        (zoe_addon / "state" / "plugins").mkdir(parents=True, exist_ok=True)
        zoe_script = zoe_addon / "plugins.d" / "20_renault_zoe.sh"
        shutil.copy2(zoe_plugin_path, zoe_script)
        zoe_script.chmod(0o755)
        # Optional plugin, disabled on clean installs: enable explicitly for the
        # functional Renault tests.
        (zoe_addon / "config" / "plugins.env").write_text("PLUGIN_RENAULT_ZOE='1'\n")
        check(
            (zoe_script.stat().st_mode & 0o777) == 0o755,
            "20_renault_zoe.sh has mode 755",
            failures,
        )

        zoe_card_path = zoe_addon / "state" / "plugins" / "renault_zoe.json"
        zoe_session_path = zoe_addon / "state" / "plugins" / ".renault_session"

        # 23a. Missing / empty credentials -> clean exit 0 without writing card or error
        noop_res = subprocess.run(
            [str(zoe_script)],
            capture_output=True,
            text=True,
            timeout=10,
        )
        check(noop_res.returncode == 0, "unconfigured Renault plugin exits 0", failures)
        check(not zoe_card_path.exists(), "unconfigured Renault plugin writes no card", failures)
        check(not zoe_session_path.exists(), "unconfigured Renault plugin writes no session", failures)

        # 23b. Settings API saves Renault credentials with mode 600 and masks password on GET
        post_renault = run_cgi(
            zoe_addon,
            "POST",
            "settings",
            body=json.dumps(
                {
                    "renault_user": "zoe@example.com",
                    "renault_pass": "renault-secret-42",
                    "renault_vin": "vf1ag000012345678",
                }
            ),
        )
        r_status, r_saved = parse_cgi(post_renault)
        renault_env_file = zoe_addon / "config" / "plugins" / "renault.env"
        check(r_status == "200 OK", f"POST settings.cgi returns 200 (got {r_status})", failures)
        check(renault_env_file.is_file(), "config/plugins/renault.env created", failures)
        check(
            (renault_env_file.stat().st_mode & 0o777) == 0o600,
            "config/plugins/renault.env has mode 600",
            failures,
        )
        check(
            r_saved.get("renault_user") == "zoe@example.com",
            "renault_user returned in settings response",
            failures,
        )
        check(
            r_saved.get("renault_vin") == "VF1AG000012345678",
            "renault_vin normalized to uppercase",
            failures,
        )
        check(
            r_saved.get("renault_pass_set") is True,
            "renault_pass_set is True",
            failures,
        )
        check(
            "renault-secret-42" not in post_renault.stdout,
            "Renault password is never returned in CGI response",
            failures,
        )

        # Verify subsequent save with empty password keeps stored password
        post_keep = run_cgi(
            zoe_addon,
            "POST",
            "settings",
            body=json.dumps(
                {
                    "renault_user": "zoe@example.com",
                    "renault_pass": "",
                    "renault_vin": "VF1AG000012345678",
                }
            ),
        )
        _, keep_data = parse_cgi(post_keep)
        check(
            keep_data.get("renault_pass_set") is True
            and "renault-secret-42" in renault_env_file.read_text(),
            "empty renault_pass preserves stored password in renault.env",
            failures,
        )

        # 23c. Full 4-step auth chain + telemetry parse (chargingStatus=1.0 -> LÄDT / green when UI_LANGUAGE=de)
        (zoe_addon / "config" / "config.env").write_text('UI_LANGUAGE="de"\n')
        (zoe_addon / "config" / "config.env").chmod(0o600)
        zoe_env = os.environ.copy()
        zoe_env["RENAULT_GIGYA_URL"] = f"http://127.0.0.1:{renault_port}"
        zoe_env["RENAULT_KAMEREON_URL"] = f"http://127.0.0.1:{renault_port}"
        renault_state.reset_requests()
        renault_state.renault_battery_level = 78
        renault_state.renault_autonomy = 214
        renault_state.renault_plug_status = 1
        renault_state.renault_charging_status = 1.0

        zoe_res = subprocess.run(
            [str(zoe_script)], env=zoe_env, capture_output=True, text=True, timeout=20
        )
        check(zoe_res.returncode == 0, f"Renault plugin exits 0 (got {zoe_res.returncode})", failures)
        check(renault_state.renault_login_calls == 1, "Gigya accounts.login called once", failures)
        check(renault_state.renault_jwt_calls == 1, "Gigya accounts.getJWT called once", failures)
        check(renault_state.renault_person_calls == 1, "Kamereon persons called once", failures)
        check(renault_state.renault_battery_calls == 1, "Kamereon battery-status called once", failures)
        check(zoe_session_path.is_file(), ".renault_session cache file written", failures)
        check(
            (zoe_session_path.stat().st_mode & 0o777) == 0o600,
            ".renault_session has mode 600",
            failures,
        )
        session_text = zoe_session_path.read_text()
        check(
            "ID_TOKEN=" in session_text and "ACCOUNT_ID=" in session_text and "TOKEN_TS=" in session_text,
            ".renault_session stores ID_TOKEN, ACCOUNT_ID, TOKEN_TS",
            failures,
        )
        check(zoe_card_path.is_file(), "renault_zoe.json card written", failures)
        zoe_card = json.loads(zoe_card_path.read_text()) if zoe_card_path.is_file() else {}
        check(zoe_card.get("layout") == "stat", "Renault card layout is stat", failures)
        check(zoe_card.get("status_badge") == "LÄDT", "chargingStatus 1.0 -> badge LÄDT", failures)
        check(zoe_card.get("status_color") == "green", "chargingStatus 1.0 -> color green", failures)
        check(
            zoe_card.get("primary") == {"value": 78, "unit": "%", "label": "BATTERIE SOC"},
            f"primary stat matches expected structure (got {zoe_card.get('primary')})",
            failures,
        )
        check(
            zoe_card.get("secondary_metrics")
            == [
                {"label": "REICHWEITE", "value": "214 km"},
                {"label": "STECKER", "value": "Gesteckt"},
                {"label": "KILOMETERSTAND", "value": "45.210 km"},
            ],
            f"secondary_metrics match expected values (got {zoe_card.get('secondary_metrics')})",
            failures,
        )

        # 23d. Cache hit (< 6h): reuses ID_TOKEN and ACCOUNT_ID without re-authenticating
        renault_state.reset_requests()
        renault_state.renault_battery_level = 82
        renault_state.renault_autonomy = 225
        renault_state.renault_plug_status = 1
        renault_state.renault_charging_status = 0.0
        zoe_res2 = subprocess.run(
            [str(zoe_script)], env=zoe_env, capture_output=True, text=True, timeout=20
        )
        check(zoe_res2.returncode == 0, "cached Renault poll exits 0", failures)
        check(
            renault_state.renault_login_calls == 0
            and renault_state.renault_jwt_calls == 0
            and renault_state.renault_person_calls == 0,
            "cached poll skips Gigya and persons auth calls",
            failures,
        )
        check(renault_state.renault_battery_calls == 1, "cached poll queries battery-status", failures)
        zoe_card2 = json.loads(zoe_card_path.read_text())
        check(
            zoe_card2.get("status_badge") == "VERBUNDEN"
            and zoe_card2.get("status_color") == "blue",
            "plugStatus 1 & chargingStatus 0.0 -> VERBUNDEN / blue",
            failures,
        )

        # 23e. HTTP 401 on cached token triggers automatic re-auth and retry; unplugged -> BEREIT / neutral
        renault_state.reset_requests()
        renault_state.renault_force_401_once = True
        renault_state.renault_battery_level = 65
        renault_state.renault_autonomy = 180
        renault_state.renault_plug_status = 0
        renault_state.renault_charging_status = -1.0
        zoe_res3 = subprocess.run(
            [str(zoe_script)], env=zoe_env, capture_output=True, text=True, timeout=20
        )
        check(zoe_res3.returncode == 0, "401 recovery poll exits 0", failures)
        check(renault_state.renault_login_calls == 1, "401 triggers fresh Gigya login", failures)
        check(renault_state.renault_battery_calls == 2, "battery-status retried after 401", failures)
        zoe_card3 = json.loads(zoe_card_path.read_text())
        check(
            zoe_card3.get("status_badge") == "BEREIT"
            and zoe_card3.get("status_color") == "neutral"
            and zoe_card3.get("secondary_metrics")
            == [
                {"label": "REICHWEITE", "value": "180 km"},
                {"label": "STECKER", "value": "Getrennt"},
                {"label": "KILOMETERSTAND", "value": "45.210 km"},
            ],
            "unplugged Zoe card reports BEREIT / neutral / Getrennt",
            failures,
        )

        # 23e2. Cockpit is polled through the v1 endpoint only
        renault_state.reset_requests()
        renault_state.renault_battery_level = 70
        renault_state.renault_autonomy = 200
        renault_state.renault_plug_status = 1
        renault_state.renault_charging_status = 1.0
        zoe_res_v1 = subprocess.run(
            [str(zoe_script)], env=zoe_env, capture_output=True, text=True, timeout=20
        )
        check(zoe_res_v1.returncode == 0, "v1 cockpit poll exits 0", failures)
        check(
            renault_state.renault_cockpit_calls == 1
            and renault_state.renault_cockpit_v2_calls == 0,
            "cockpit poll uses /v1/ and never /v2/",
            failures,
        )

        # 23e2b. A failing optional endpoint must not invalidate a valid session
        session_before = zoe_session_path.read_text()
        renault_state.reset_requests()
        renault_state.renault_cockpit_fail = True
        zoe_res_ckfail = subprocess.run(
            [str(zoe_script)], env=zoe_env, capture_output=True, text=True, timeout=20
        )
        check(zoe_res_ckfail.returncode == 0, "cockpit 4xx poll exits 0", failures)
        check(
            renault_state.renault_login_calls == 0
            and renault_state.renault_jwt_calls == 0
            and zoe_session_path.is_file()
            and zoe_session_path.read_text() == session_before,
            "cockpit 4xx keeps the valid session and never re-authenticates",
            failures,
        )
        card_ckfail = json.loads(zoe_card_path.read_text())
        check(
            card_ckfail.get("primary", {}).get("value") == 70
            and all(m.get("label") != "KILOMETERSTAND" for m in card_ckfail.get("secondary_metrics", [])),
            "cockpit 4xx omits only the odometer metric",
            failures,
        )
        renault_state.renault_cockpit_fail = False

        # 23e3. HTTP 429 arms the 1h circuit breaker and stops all requests
        rate_file = zoe_addon / "state" / "plugins" / ".renault_rate_limited"
        rate_file.unlink(missing_ok=True)
        renault_state.reset_requests()
        renault_state.renault_rate_limit = True
        rl_res = subprocess.run(
            [str(zoe_script)], env=zoe_env, capture_output=True, text=True, timeout=20
        )
        check(rl_res.returncode == 0, f"rate-limited poll exits 0 (got {rl_res.returncode})", failures)
        check(rate_file.is_file(), "HTTP 429 arms .renault_rate_limited", failures)
        check(
            renault_state.renault_rate_limited_calls == 1,
            "rate-limited battery request is not retried",
            failures,
        )
        check(
            renault_state.renault_login_calls == 0,
            "HTTP 429 does not trigger a fresh login",
            failures,
        )

        renault_state.reset_requests()
        rl_skip = subprocess.run(
            [str(zoe_script)], env=zoe_env, capture_output=True, text=True, timeout=20
        )
        check(
            rl_skip.returncode == 0
            and "circuit breaker active" in (rl_skip.stdout + rl_skip.stderr).lower(),
            "fresh circuit breaker skips execution with a warning",
            failures,
        )
        check(
            renault_state.renault_battery_calls == 0
            and renault_state.renault_login_calls == 0
            and renault_state.renault_cockpit_calls == 0,
            "circuit breaker performs no network I/O",
            failures,
        )

        rate_file.write_text(f"{int(time.time()) - 3601}\n")
        renault_state.renault_rate_limit = False
        renault_state.reset_requests()
        rl_expired = subprocess.run(
            [str(zoe_script)], env=zoe_env, capture_output=True, text=True, timeout=20
        )
        check(
            rl_expired.returncode == 0
            and not rate_file.exists()
            and renault_state.renault_battery_calls == 1,
            "expired circuit breaker is removed and polling resumes",
            failures,
        )

        # 23e4. A 429 from Gigya on a cold start arms the breaker too
        rl_addon = tmp / "rl-addon"
        (rl_addon / "plugins.d").mkdir(parents=True)
        (rl_addon / "config" / "plugins").mkdir(parents=True)
        (rl_addon / "state" / "plugins").mkdir(parents=True)
        shutil.copy2(zoe_plugin_path, rl_addon / "plugins.d" / "20_renault_zoe.sh")
        (rl_addon / "plugins.d" / "20_renault_zoe.sh").chmod(0o755)
        (rl_addon / "config" / "plugins.env").write_text("PLUGIN_RENAULT_ZOE='1'\n")
        rl_env_file = rl_addon / "config" / "plugins" / "renault.env"
        rl_env_file.write_text(
            "RENAULT_USER='zoe@example.com'\n"
            "RENAULT_PASS='renault-secret-42'\n"
            "RENAULT_VIN='VF1AG000012345678'\n"
        )
        rl_env_file.chmod(0o600)
        renault_state.reset_requests()
        renault_state.renault_login_rate_limit = True
        rl_login = subprocess.run(
            [str(rl_addon / "plugins.d" / "20_renault_zoe.sh")],
            env=zoe_env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        rl_login_lock = rl_addon / "state" / "plugins" / ".renault_rate_limited"
        check(
            rl_login.returncode == 0
            and rl_login_lock.is_file()
            and renault_state.renault_login_calls == 1
            and renault_state.renault_battery_calls == 0,
            "Gigya 429 arms the circuit breaker and aborts the run",
            failures,
        )
        renault_state.renault_login_rate_limit = False

        # 23f. test_renault.cgi connection test endpoint
        test_rn_env = os.environ.copy()
        test_rn_env.update(
            {
                "REQUEST_METHOD": "POST",
                "SCRIPT_NAME": "/addons/sentinella/api/test_renault.cgi",
                "PATH_INFO": "",
                "CONTENT_LENGTH": "2",
                "CONTENT_TYPE": "application/json",
                "SMA_MONITOR_ADDON_DIR": str(zoe_addon),
                "SMA_MONITOR_ENV": str(zoe_addon / ".env"),
                "RENAULT_GIGYA_URL": f"http://127.0.0.1:{renault_port}",
                "RENAULT_KAMEREON_URL": f"http://127.0.0.1:{renault_port}",
            }
        )
        test_rn_res = subprocess.run(
            ["sh", str(ROOT / "web" / "api" / "test_renault.cgi")],
            input="{}",
            env=test_rn_env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        rn_test_status, rn_test_body = parse_cgi(test_rn_res)
        check(
            rn_test_status == "200 OK" and rn_test_body.get("status") == "connected",
            f"test_renault.cgi verifies live connection (got {rn_test_status}: {rn_test_body})",
            failures,
        )

        # 23g. WebUI & deploy.sh checks for Renault Zoe
        deploy_text = (ROOT / "deploy.sh").read_text()
        check(
            "plugins.d/20_renault_zoe.sh" in deploy_text
            and (
                'install -m 755 "$ROOT/plugins.d/20_renault_zoe.sh"' in deploy_text
                or 'install -m 755 "$_plugin_src" "$STAGE/plugins.d/$(basename "$_plugin_src")"' in deploy_text
            ),
            "deploy.sh stages 20_renault_zoe.sh with mode 755",
            failures,
        )
        html_text = (ROOT / "web" / "index.html").read_text()
        app_text = (ROOT / "web" / "app.js").read_text()
        check(
            'id="renault-user"' in html_text
            and 'id="renault-pass"' in html_text
            and 'id="renault-vin"' in html_text
            and 'id="renault-test"' in html_text,
            "web/index.html includes Renault Zoe settings fields and test button",
            failures,
        )
        check(
            "test_renault.cgi" in app_text
            and "settings.cgi" in app_text
            and "••••••••" in app_text,
            "web/app.js wires settings.cgi, test_renault.cgi, and masked password placeholder",
            failures,
        )
        print("\n24. security hardening (SEN-01..SEN-11)")

        sec_addon = make_addon(
            tmp, sma_port, rega_port, signal_port, False, name="sec-addon"
        )
        sec_env_path = sec_addon / ".env"

        def cgi_sec(method, action, body="", extra=None):
            env = os.environ.copy()
            for key in ("HTTP_ORIGIN", "HTTP_REFERER", "HTTP_HOST",
                        "HTTP_X_REQUESTED_WITH"):
                env.pop(key, None)
            env.update(
                {
                    "REQUEST_METHOD": method,
                    "SCRIPT_NAME": f"/addons/sentinella/api/{action}.cgi",
                    "PATH_INFO": "",
                    "CONTENT_LENGTH": str(len(body.encode())),
                    "CONTENT_TYPE": "application/json",
                    "SMA_MONITOR_ADDON_DIR": str(sec_addon),
                    "SMA_MONITOR_ENV": str(sec_env_path),
                }
            )
            env.update(extra or {})
            return subprocess.run(
                ["sh", str(ROOT / "web" / "api" / f"{action}.cgi")],
                input=body,
                env=env,
                capture_output=True,
                text=True,
                timeout=20,
            )

        # 24a. CSRF / Origin / Content-Type enforcement
        original_env = sec_env_path.read_text()
        r_bad_origin = cgi_sec(
            "POST", "config", json.dumps({"trigger_soc": 80}),
            {"HTTP_HOST": "ccu.local", "HTTP_ORIGIN": "http://evil.example"},
        )
        st, _ = parse_cgi(r_bad_origin)
        check(st == "403 Forbidden", f"cross-origin POST rejected (got {st})", failures)
        r_bad_ref = cgi_sec(
            "POST", "config", json.dumps({"trigger_soc": 80}),
            {"HTTP_HOST": "ccu.local", "HTTP_REFERER": "http://evil.example/x"},
        )
        st, _ = parse_cgi(r_bad_ref)
        check(st == "403 Forbidden", f"cross-origin Referer rejected (got {st})", failures)
        r_bad_type = cgi_sec(
            "POST", "config", json.dumps({"trigger_soc": 80}),
            {"CONTENT_TYPE": "text/plain"},
        )
        st, _ = parse_cgi(r_bad_type)
        check(st == "400 Bad Request", f"non-JSON POST rejected (got {st})", failures)
        check(
            sec_env_path.read_text() == original_env,
            "rejected requests leave .env untouched",
            failures,
        )
        r_good_origin = cgi_sec(
            "POST", "config", json.dumps({"ui_language": "de"}),
            {"HTTP_HOST": "ccu.local", "HTTP_ORIGIN": "http://ccu.local"},
        )
        st, _ = parse_cgi(r_good_origin)
        check(st == "200 OK", f"same-origin POST accepted (got {st})", failures)
        check(
            'UI_LANGUAGE=\'de\'' in sec_env_path.read_text(),
            "same-origin POST persisted the change",
            failures,
        )
        r_custom_header = cgi_sec(
            "POST", "config", json.dumps({"ui_language": "en"}),
            {"HTTP_HOST": "ccu.local", "HTTP_X_REQUESTED_WITH": "XMLHttpRequest"},
        )
        st, _ = parse_cgi(r_custom_header)
        check(st == "200 OK", f"X-Requested-With POST accepted (got {st})", failures)

        # 24b. Flat JSON parsing: commas in values and key spoofing
        r_comma = cgi_sec(
            "POST", "config", json.dumps({"sma_password": "pa,ss"}),
            {"HTTP_HOST": "ccu.local", "HTTP_ORIGIN": "http://ccu.local"},
        )
        st, _ = parse_cgi(r_comma)
        check(st == "200 OK", f"password containing a comma accepted (got {st})", failures)
        check(
            "SMA_PASS='pa,ss'" in sec_env_path.read_text(),
            "comma inside a JSON string is preserved",
            failures,
        )
        cgi_sec(
            "POST", "config", json.dumps({"sma_password": "xxui_language"}),
            {"HTTP_HOST": "ccu.local", "HTTP_ORIGIN": "http://ccu.local"},
        )
        check(
            'UI_LANGUAGE=\'en\'' in sec_env_path.read_text(),
            "key name embedded in a value does not spoof another key",
            failures,
        )
        pwn_path = tmp / "sen24-pwned"
        cgi_sec(
            "POST", "config", json.dumps({"sma_password": f"$(touch {pwn_path})"}),
            {"HTTP_HOST": "ccu.local", "HTTP_ORIGIN": "http://ccu.local"},
        )
        sourced_password = subprocess.run(
            ["sh", "-c", '. "$1"; printf %s "$SMA_PASS"', "sh", str(sec_env_path)],
            capture_output=True, text=True, timeout=10,
        ).stdout
        check(
            not pwn_path.exists() and sourced_password == f"$(touch {pwn_path})",
            "shell metacharacters in a password stay literal after sourcing",
            failures,
        )

        # 24c. plugins.cgi method, symlink and envelope guards
        r_plugin_post = cgi_sec("POST", "plugins", "{}")
        st, _ = parse_cgi(r_plugin_post)
        check(st == "405 Method Not Allowed", f"plugins.cgi rejects POST (got {st})", failures)
        sec_plugins = sec_addon / "state" / "plugins"
        sec_plugins.mkdir(parents=True, exist_ok=True)
        os.symlink(sec_env_path, sec_plugins / "leak.json")
        (sec_plugins / "bad.json").write_text("SMA_PASS='leaked'\n")
        (sec_plugins / "ok.json").write_text('{"id":"ok"}\n')
        r_plugin_get = cgi_sec("GET", "plugins")
        check(
            "test-secret" not in r_plugin_get.stdout
            and "SMA_PASS='leaked'" not in r_plugin_get.stdout
            and '"id":"ok"' in r_plugin_get.stdout,
            "plugins.cgi skips symlinks and non-JSON files",
            failures,
        )

        # 24d. secrets never in curl argv; private log/history modes
        check_soc_text = (ROOT / "bin" / "check_soc.sh").read_text()
        notify_text = (ROOT / "lib" / "notify_signal.sh").read_text()
        renault_text = (ROOT / "plugins.d" / "20_renault_zoe.sh").read_text()
        forecast_text = (ROOT / "plugins.d" / "30_forecast_solar.sh").read_text()
        check(
            '--data-binary @-' in check_soc_text.split("sma_login()", 1)[1]
            .split("sma_logout()", 1)[0]
            and '--data-binary "$_body"' not in check_soc_text.split("sma_login()", 1)[1]
            .split("sma_logout()", 1)[0],
            "SMA_PASS is streamed to curl via stdin",
            failures,
        )
        check(
            '--config -' in notify_text
            and '--data-urlencode "apikey=' not in notify_text,
            "Signal phone/apikey do not appear in curl argv",
            failures,
        )
        check(
            '--config -' in renault_text
            and '--data-urlencode "password=' not in renault_text
            and '-H "x-gigya-id_token:' not in renault_text,
            "Renault password and token do not appear in curl argv",
            failures,
        )
        check(
            "/tmp/sentinella_" not in renault_text
            and "/tmp/sentinella_" not in forecast_text,
            "plugins no longer use predictable /tmp scratch files",
            failures,
        )
        reset_state(sec_addon)
        write_config(sec_addon, sma_port, rega_port, signal_port, False)
        run_check(sec_addon)
        sec_log = sec_addon / "state" / "test.log"
        sec_hist = sec_addon / "state" / "history.csv"
        check(
            sec_log.is_file() and (sec_log.stat().st_mode & 0o777) == 0o600,
            "check_soc.log is mode 600",
            failures,
        )
        check(
            sec_hist.is_file() and (sec_hist.stat().st_mode & 0o777) == 0o600,
            "history.csv is mode 600",
            failures,
        )

        # 24e. Renault VIN / session path traversal
        trav_addon = tmp / "trav-addon"
        (trav_addon / "plugins.d").mkdir(parents=True)
        (trav_addon / "config" / "plugins").mkdir(parents=True)
        (trav_addon / "state" / "plugins").mkdir(parents=True)
        trav_script = trav_addon / "plugins.d" / "20_renault_zoe.sh"
        shutil.copy2(ROOT / "plugins.d" / "20_renault_zoe.sh", trav_script)
        trav_script.chmod(0o755)
        trav_env_file = trav_addon / "config" / "plugins" / "renault.env"
        trav_env_file.write_text(
            "RENAULT_USER='zoe@example.com'\n"
            "RENAULT_PASS='renault-secret-42'\n"
            "RENAULT_VIN='../../etc/passwd'\n"
        )
        trav_env_file.chmod(0o600)
        (trav_addon / "config" / "plugins.env").write_text("PLUGIN_RENAULT_ZOE='1'\n")
        trav_env = os.environ.copy()
        trav_env["RENAULT_GIGYA_URL"] = f"http://127.0.0.1:{renault_port}"
        trav_env["RENAULT_KAMEREON_URL"] = f"http://127.0.0.1:{renault_port}"
        renault_state.reset_requests()
        trav_res = subprocess.run(
            [str(trav_script)], env=trav_env, capture_output=True, text=True, timeout=20
        )
        check(
            trav_res.returncode == 0
            and not (trav_addon / "state" / "plugins" / "renault_zoe.json").exists()
            and renault_state.renault_login_calls == 0,
            "invalid RENAULT_VIN is rejected before any request",
            failures,
        )
        trav_env_file.write_text(
            "RENAULT_USER='zoe@example.com'\n"
            "RENAULT_PASS='renault-secret-42'\n"
            "RENAULT_VIN='VF1AG000012345678'\n"
        )
        trav_env_file.chmod(0o600)
        trav_session = trav_addon / "state" / "plugins" / ".renault_session"
        trav_session.write_text(
            "ID_TOKEN='jwt-id-token-valid-999'\n"
            "ACCOUNT_ID='../../pwn'\n"
            f"TOKEN_TS='{int(time.time())}'\n"
        )
        trav_session.chmod(0o600)
        renault_state.reset_requests()
        trav_res2 = subprocess.run(
            [str(trav_script)], env=trav_env, capture_output=True, text=True, timeout=20
        )
        check(
            trav_res2.returncode == 0
            and renault_state.renault_login_calls >= 1,
            "poisoned session ACCOUNT_ID is rejected and re-authentication happens",
            failures,
        )

        # 24f. frontend defence in depth
        app_sec = (ROOT / "web" / "app.js").read_text()
        html_sec = (ROOT / "web" / "index.html").read_text()
        check(
            '"X-Requested-With": "XMLHttpRequest"' in app_sec,
            "app.js sends X-Requested-With on API calls",
            failures,
        )
        check(
            'rawLayout === "delta"' in app_sec
            and 'rawColor === "green"' in app_sec
            and 'rawDir === "up"' in app_sec,
            "plugin layout/color/direction values are allowlisted",
            failures,
        )
        check(
            'http-equiv="Content-Security-Policy"' in html_sec,
            "index.html ships a Content Security Policy",
            failures,
        )

        print("\n25. Plugin i18n (DE / EN), charging pulse animation, benchmark & CONTRIBUTING.md")
        # 25a. Renault Zoe plugin i18n: UI_LANGUAGE=en vs UI_LANGUAGE=de in config/config.env
        (zoe_addon / "config" / "config.env").write_text('UI_LANGUAGE="en"\n')
        (zoe_addon / "config" / "config.env").chmod(0o600)
        renault_state.reset_requests()
        renault_state.renault_battery_level = 84
        renault_state.renault_autonomy = 230
        renault_state.renault_plug_status = 1
        renault_state.renault_charging_status = 1.0
        zoe_en_res = subprocess.run(
            [str(zoe_script)], env=zoe_env, capture_output=True, text=True, timeout=20
        )
        check(zoe_en_res.returncode == 0, "Renault Zoe EN run exits 0", failures)
        zoe_en_card = json.loads(zoe_card_path.read_text())
        check(zoe_en_card.get("title") == "RENAULT E-TECH", "Renault EN title is RENAULT E-TECH", failures)
        check(zoe_en_card.get("status_badge") == "CHARGING", "Renault EN charging badge is CHARGING", failures)
        check(
            zoe_en_card.get("primary") == {"value": 84, "unit": "%", "label": "BATTERY SOC"},
            f"Renault EN primary is BATTERY SOC (got {zoe_en_card.get('primary')})",
            failures,
        )
        check(
            zoe_en_card.get("secondary_metrics")
            == [
                {"label": "RANGE", "value": "230 km"},
                {"label": "CONNECTOR", "value": "Connected"},
                {"label": "ODOMETER", "value": "45,210 km"},
            ],
            f"Renault EN secondary metrics match RANGE / CONNECTOR / Connected (got {zoe_en_card.get('secondary_metrics')})",
            failures,
        )

        # Renault Zoe EN: CONNECTED & READY states
        renault_state.renault_plug_status = 1
        renault_state.renault_charging_status = 0.0
        subprocess.run([str(zoe_script)], env=zoe_env, capture_output=True, text=True, timeout=20)
        zoe_en_conn = json.loads(zoe_card_path.read_text())
        check(
            zoe_en_conn.get("status_badge") == "CONNECTED"
            and zoe_en_conn.get("secondary_metrics")[1] == {"label": "CONNECTOR", "value": "Connected"},
            "Renault EN plugged idle -> CONNECTED / Connected",
            failures,
        )

        renault_state.renault_plug_status = 0
        renault_state.renault_charging_status = 0.0
        subprocess.run([str(zoe_script)], env=zoe_env, capture_output=True, text=True, timeout=20)
        zoe_en_ready = json.loads(zoe_card_path.read_text())
        check(
            zoe_en_ready.get("status_badge") == "READY"
            and zoe_en_ready.get("secondary_metrics")[1] == {"label": "CONNECTOR", "value": "Disconnected"},
            "Renault EN unplugged -> READY / Disconnected",
            failures,
        )

        # Switch back to DE via config/config.env and verify DE outputs
        (zoe_addon / "config" / "config.env").write_text('UI_LANGUAGE="de"\n')
        renault_state.renault_plug_status = 1
        renault_state.renault_charging_status = 1.0
        subprocess.run([str(zoe_script)], env=zoe_env, capture_output=True, text=True, timeout=20)
        zoe_de_card = json.loads(zoe_card_path.read_text())
        check(
            zoe_de_card.get("title") == "RENAULT E-TECH"
            and zoe_de_card.get("status_badge") == "LÄDT"
            and zoe_de_card.get("primary", {}).get("label") == "BATTERIE SOC"
            and zoe_de_card.get("secondary_metrics")
            == [
                {"label": "REICHWEITE", "value": "230 km"},
                {"label": "STECKER", "value": "Gesteckt"},
                {"label": "KILOMETERSTAND", "value": "45.210 km"},
            ],
            "Renault DE card matches BATTERIE SOC / REICHWEITE / STECKER / LÄDT / Gesteckt",
            failures,
        )

        # 25b. forecast.solar plugin i18n: UI_LANGUAGE=en vs UI_LANGUAGE=de in config/config.env
        (fc_addon / "config" / "config.env").write_text('UI_LANGUAGE="en"\n')
        (fc_addon / "config" / "config.env").chmod(0o600)
        fc_en_res = subprocess.run(
            [str(fc_script)], env=fc_env, capture_output=True, text=True, timeout=20
        )
        check(fc_en_res.returncode == 0, "forecast.solar EN run exits 0", failures)
        fc_en_card = json.loads(fc_json_path.read_text())
        check(fc_en_card.get("title") == "SOLAR FORECAST (EXP)", "forecast EN title is SOLAR FORECAST (EXP)", failures)
        check(
            fc_en_card.get("status_badge") in {"SUNNY [EXP]", "MODERATE [EXP]", "CLOUDY [EXP]"},
            f"forecast EN badge is localized with [EXP] (got {fc_en_card.get('status_badge')!r})",
            failures,
        )
        check(
            fc_en_card.get("primary", {}).get("label") == "TODAY FORECAST",
            f"forecast EN primary label is TODAY FORECAST (got {fc_en_card.get('primary')})",
            failures,
        )
        check(
            fc_en_card.get("delta", {}).get("comparison") == "vs yesterday",
            f"forecast EN comparison is 'vs yesterday' (got {fc_en_card.get('delta')})",
            failures,
        )
        fc_en_labels = [m.get("label") for m in fc_en_card.get("secondary_metrics", [])]
        check(
            fc_en_labels == ["TOMORROW", "PEAK"],
            f"forecast EN secondary metrics are TOMORROW / PEAK (got {fc_en_labels})",
            failures,
        )

        # Switch forecast_solar to DE via config/config.env
        (fc_addon / "config" / "config.env").write_text('UI_LANGUAGE="de"\n')
        subprocess.run([str(fc_script)], env=fc_env, capture_output=True, text=True, timeout=20)
        fc_de_card = json.loads(fc_json_path.read_text())
        fc_de_labels = [m.get("label") for m in fc_de_card.get("secondary_metrics", [])]
        check(
            fc_de_card.get("title") == "PV-PROGNOSE (EXP)"
            and fc_de_card.get("status_badge") in {"SONNIG [EXP]", "MODERAT [EXP]", "BEWÖLKT [EXP]"}
            and fc_de_card.get("primary", {}).get("label") == "PROGNOSE HEUTE"
            and fc_de_card.get("delta", {}).get("comparison") == "von gestern"
            and fc_de_labels == ["MORGEN", "SPITZE"],
            "forecast DE card matches PV-PROGNOSE (EXP) / PROGNOSE HEUTE / von gestern / MORGEN / SPITZE",
            failures,
        )

        # 25c. CSS pulse-charge animation & JS .is-charging + frontend plugin i18n dictionary
        style_css = (ROOT / "web" / "style.css").read_text()
        check("@keyframes pulse-charge" in style_css, "style.css defines @keyframes pulse-charge", failures)
        check("will-change: opacity" in style_css, "style.css uses will-change: opacity", failures)
        check("is-charging" in style_css, "style.css defines .is-charging rules", failures)

        if shutil.which("node"):
            pulse_i18n_js = r"""
const fs = require("fs");
const code = fs.readFileSync(process.argv[1], "utf8");
const pluginI18nMatch = code.match(/var PLUGIN_I18N = \{[\s\S]*?\n    \};/);
const translateMatch = code.match(/function translatePluginText\([\s\S]*?\n    \}/);
const chargingMatch = code.match(/function isTelemetryCharging\([\s\S]*?\n    \}/);
const escapeHtmlMatch = code.match(/function escapeHtml\([\s\S]*?\n    \}/);
const secondaryMetricsMatch = code.match(/function renderSecondaryMetrics\([\s\S]*?\n    \}/);
const renderPluginCardMatch = code.match(/function renderPluginCard\([\s\S]*?\n    \}/);
if (!pluginI18nMatch || !translateMatch || !chargingMatch || !renderPluginCardMatch) {
    console.error("Missing required functions in web/app.js");
    process.exit(1);
}
const runner = new Function(
    "var currentLanguage = 'en';\n" +
    "const document = { createElement: (t) => ({ tagName: t, className: '', innerHTML: '', attrs: {}, setAttribute: function(k, v) { this.attrs[k] = v; } }) };\n" +
    pluginI18nMatch[0] + "\n" +
    translateMatch[0] + "\n" +
    chargingMatch[0] + "\n" +
    escapeHtmlMatch[0] + "\n" +
    secondaryMetricsMatch[0] + "\n" +
    renderPluginCardMatch[0] + "\n" +
    "return { setLang: (l) => { currentLanguage = l; }, translatePluginText, isTelemetryCharging, renderPluginCard };"
)();

const pairs = [
    ["BATTERIE SOC", "BATTERY SOC"],
    ["REICHWEITE", "RANGE"],
    ["STECKER", "CONNECTOR"],
    ["LÄDT", "CHARGING"],
    ["VERBUNDEN", "CONNECTED"],
    ["BEREIT", "READY"],
    ["Gesteckt", "Connected"],
    ["Getrennt", "Disconnected"],
    ["PV-PROGNOSE", "SOLAR FORECAST"],
    ["PROGNOSE HEUTE", "TODAY FORECAST"],
    ["von gestern", "vs yesterday"],
    ["SONNIG", "SUNNY"],
    ["MODERAT", "MODERATE"],
    ["BEWÖLKT", "CLOUDY"],
    ["MORGEN", "TOMORROW"],
    ["SPITZE", "PEAK"]
];
for (const [deStr, enStr] of pairs) {
    if (runner.translatePluginText(deStr, "en") !== enStr) {
        throw new Error("DE->EN failed for " + deStr);
    }
    if (runner.translatePluginText(enStr, "de") !== deStr) {
        throw new Error("EN->DE failed for " + enStr);
    }
}

if (!runner.isTelemetryCharging({ charging: "charging" })) throw new Error("charging string not detected");
if (!runner.isTelemetryCharging({ charging: true })) throw new Error("charging boolean not detected");
if (!runner.isTelemetryCharging({ chargingStatus: 1 })) throw new Error("chargingStatus 1 not detected");
if (!runner.isTelemetryCharging({ status_badge: "LÄDT" })) throw new Error("status_badge LÄDT not detected");
if (!runner.isTelemetryCharging({ status_badge: "CHARGING" })) throw new Error("status_badge CHARGING not detected");
if (runner.isTelemetryCharging({ charging: "discharging", chargingStatus: 0, status_badge: "BEREIT" })) {
    throw new Error("discharging/idle wrongly marked as charging");
}
if (runner.isTelemetryCharging({ charging: "idle" })) {
    throw new Error("idle wrongly marked as charging");
}

// Verify dynamic card translation DE -> EN and EN -> DE
runner.setLang("en");
const cardEn = runner.renderPluginCard({
    layout: "stat",
    title: "RENAULT ZOE",
    status_badge: "LÄDT",
    status_color: "green",
    primary: { value: 78, unit: "%", label: "BATTERIE SOC" },
    secondary_metrics: [
        { label: "REICHWEITE", value: "214 km" },
        { label: "STECKER", value: "Gesteckt" }
    ]
});
if (!cardEn.innerHTML.includes("CHARGING") || !cardEn.innerHTML.includes("BATTERY SOC") ||
    !cardEn.innerHTML.includes("RANGE") || !cardEn.innerHTML.includes("CONNECTOR") ||
    !cardEn.innerHTML.includes("Connected") || !cardEn.innerHTML.includes("is-charging")) {
    throw new Error("EN translation or .is-charging failed: " + cardEn.innerHTML);
}

runner.setLang("de");
const cardDe = runner.renderPluginCard({
    layout: "delta",
    title: "SOLAR FORECAST",
    status_badge: "SUNNY",
    status_color: "green",
    primary: { value: 18.4, unit: "kWh", label: "TODAY FORECAST" },
    delta: { direction: "up", value: "+3.2 kWh", comparison: "vs yesterday" },
    secondary_metrics: [
        { label: "TOMORROW", value: "15.2", unit: "kWh" },
        { label: "PEAK", value: "1.84", unit: "kWh/kWp" }
    ]
});
if (!cardDe.innerHTML.includes("PV-PROGNOSE") || !cardDe.innerHTML.includes("SONNIG") ||
    !cardDe.innerHTML.includes("von gestern") || !cardDe.innerHTML.includes("MORGEN") ||
    !cardDe.innerHTML.includes("SPITZE")) {
    throw new Error("DE translation failed: " + cardDe.innerHTML);
}
"""
            pulse_res = subprocess.run(
                ["node", "-e", pulse_i18n_js, str(ROOT / "web" / "app.js")],
                capture_output=True,
                text=True,
                timeout=10,
            )
            check(
                pulse_res.returncode == 0,
                f"isTelemetryCharging and dynamic plugin i18n dictionary pass ({pulse_res.stderr.strip() or 'ok'})",
                failures,
            )

        # 25d. tools/benchmark_footprint.sh execution and budget guard
        bench_script = ROOT / "tools" / "benchmark_footprint.sh"
        check(bench_script.is_file(), "tools/benchmark_footprint.sh exists", failures)
        check(os.access(bench_script, os.X_OK), "tools/benchmark_footprint.sh is executable", failures)
        bench_syntax = subprocess.run(
            ["sh", "-n", str(bench_script)], capture_output=True, text=True, timeout=10
        )
        check(bench_syntax.returncode == 0, "benchmark_footprint.sh passes sh -n", failures)
        bench_run = subprocess.run(
            [str(bench_script)], capture_output=True, text=True, timeout=60
        )
        check(
            bench_run.returncode == 0,
            f"benchmark_footprint.sh passes budget guards (exit {bench_run.returncode})",
            failures,
        )
        check(
            "| Release Tarball Package Size |" in bench_run.stdout
            and "| Installed Add-on Footprint |" in bench_run.stdout
            and "bin/check_soc.sh --dry-run" in bench_run.stdout
            and "plugins.d/20_renault_zoe.sh" in bench_run.stdout,
            "benchmark_footprint.sh prints Markdown table with all required rows",
            failures,
        )
        check(
            "<= 200 KB (Informational)" in bench_run.stdout
            and "<= 400 KB (409600 B)" in bench_run.stdout
            and "PASS (<= 400 KB)" in bench_run.stdout
            and "<= 150 ms" in bench_run.stdout
            and "<= 250 ms" in bench_run.stdout,
            "benchmark_footprint.sh enforces 200 KB tarball, 400 KB (409600 B) install, 150 ms core, and 250 ms plugin guards",
            failures,
        )

        # 25e. CONTRIBUTING.md completeness check
        contrib_path = ROOT / "CONTRIBUTING.md"
        check(contrib_path.is_file(), "CONTRIBUTING.md exists", failures)
        contrib_text = contrib_path.read_text() if contrib_path.is_file() else ""
        for marker in (
            "BusyBox",
            "/state/plugins/*.json",
            "stat",
            "delta",
            "list",
            "--config -",
            "chmod 600",
            "umask 077",
            "is_safe_id",
            "python3 tests/integration.py",
        ):
            check(
                marker in contrib_text,
                f"CONTRIBUTING.md documents {marker}",
                failures,
            )

        print("\n26. Renault Zoe read-only telemetry (active HVAC controls disabled)")

        # 26a. CLI HVAC actions are refused before any network I/O.
        renault_state.reset_requests()
        for flag in ("--start-hvac", "--stop-hvac"):
            hvac_cli_res = subprocess.run(
                [str(zoe_script), flag],
                env=zoe_env,
                capture_output=True,
                text=True,
                timeout=20,
            )
            try:
                hvac_cli_json = json.loads(hvac_cli_res.stdout.strip())
            except json.JSONDecodeError:
                hvac_cli_json = {}
            check(
                hvac_cli_res.returncode != 0
                and hvac_cli_json == {
                    "ok": False,
                    "error": "HVAC feature temporarily disabled",
                },
                f"20_renault_zoe.sh {flag} reports HVAC disabled (got {hvac_cli_res.stdout.strip()!r})",
                failures,
            )
        check(
            renault_state.renault_hvac_calls == 0
            and renault_state.renault_login_calls == 0,
            "disabled HVAC actions perform no login or hvac request",
            failures,
        )

        # 26b. The card is read-only telemetry: no active state, odometer intact.
        renault_state.reset_requests()
        renault_state.renault_mileage = 45210
        subprocess.run([str(zoe_script)], env=zoe_env, capture_output=True, text=True, timeout=20)
        card_readonly = json.loads(zoe_card_path.read_text())
        check(
            card_readonly.get("hvac_active") is False,
            "Renault card pins hvac_active=false",
            failures,
        )
        check(
            {"label": "KILOMETERSTAND", "value": "45.210 km"} in card_readonly.get("secondary_metrics", [])
            and renault_state.renault_cockpit_calls >= 1,
            "read-only card still renders cockpit odometer",
            failures,
        )
        check(
            renault_state.renault_hvac_calls == 0,
            "telemetry poll performs no hvac request",
            failures,
        )

        # 26c. action_zoe.cgi keeps its security checks but refuses to execute.
        hvac_lock = zoe_addon / "state" / ".zoe_hvac.lock"
        hvac_lock.unlink(missing_ok=True)

        def call_action_zoe(method="POST", body='{"action":"start_hvac"}', extra_env=None):
            env = os.environ.copy()
            for k in ("HTTP_ORIGIN", "HTTP_REFERER", "HTTP_HOST", "HTTP_X_REQUESTED_WITH"):
                env.pop(k, None)
            env.update(
                {
                    "REQUEST_METHOD": method,
                    "SCRIPT_NAME": "/addons/sentinella/api/action_zoe.cgi",
                    "PATH_INFO": "",
                    "CONTENT_LENGTH": str(len(body.encode())),
                    "CONTENT_TYPE": "application/json",
                    "HTTP_HOST": "ccu.local",
                    "HTTP_ORIGIN": "http://ccu.local",
                    "SMA_MONITOR_ADDON_DIR": str(zoe_addon),
                    "SMA_MONITOR_ENV": str(zoe_addon / ".env"),
                    "RENAULT_GIGYA_URL": f"http://127.0.0.1:{renault_port}",
                    "RENAULT_KAMEREON_URL": f"http://127.0.0.1:{renault_port}",
                }
            )
            if extra_env:
                env.update(extra_env)
            return subprocess.run(
                ["sh", str(ROOT / "web" / "api" / "action_zoe.cgi")],
                input=body,
                env=env,
                capture_output=True,
                text=True,
                timeout=20,
            )

        st_get, _ = parse_cgi(call_action_zoe(method="GET", body=""))
        check(st_get == "405 Method Not Allowed", f"action_zoe.cgi rejects GET with 405 (got {st_get})", failures)

        st_csrf, _ = parse_cgi(
            call_action_zoe(extra_env={"HTTP_ORIGIN": "http://attacker.example"})
        )
        check(st_csrf == "403 Forbidden", f"action_zoe.cgi rejects cross-origin POST with 403 (got {st_csrf})", failures)

        renault_state.reset_requests()
        st_disabled, body_disabled = parse_cgi(call_action_zoe())
        check(
            st_disabled in ("200 OK", "503 Service Unavailable")
            and body_disabled == {"ok": False, "error": "HVAC feature temporarily disabled"},
            f"action_zoe.cgi returns HVAC-disabled JSON (got {st_disabled}: {body_disabled})",
            failures,
        )
        check(
            renault_state.renault_hvac_calls == 0 and not hvac_lock.exists(),
            "disabled action_zoe.cgi performs no hvac call and creates no lock",
            failures,
        )

        # 26c2. Plugin and UI surface: no active button or hvac polling.
        app_hvac_text = (ROOT / "web" / "app.js").read_text()
        check(
            "+ hvacActionHtml" not in app_hvac_text
            and "action_zoe.cgi" in app_hvac_text
            and "KILOMETERSTAND" in app_hvac_text
            and "ODOMETER" in app_hvac_text,
            "web/app.js renders Zoe as read-only telemetry (no HVAC action appended)",
            failures,
        )
        plugin_hvac_text = zoe_plugin_path.read_text()
        hvac_poll_lines = [
            line.strip()
            for line in plugin_hvac_text.splitlines()
            if "hvac-status" in line and "kamereon_get" in line
        ]
        check(
            hvac_poll_lines
            and all(line.startswith("#") for line in hvac_poll_lines),
            "20_renault_zoe.sh keeps hvac-status polling commented out",
            failures,
        )
        check(
            '"hvac_active": $HVAC_ACTIVE' in plugin_hvac_text
            and "HVAC_ACTIVE=false" in plugin_hvac_text,
            "20_renault_zoe.sh pins hvac_active to false",
            failures,
        )

        # 26d. Production packaging (tools/build_addon.sh) and update_check.cgi
        build_script = ROOT / "tools" / "build_addon.sh"
        check(build_script.is_file() and os.access(build_script, os.X_OK), "tools/build_addon.sh exists and is executable", failures)
        build_syntax = subprocess.run(["sh", "-n", str(build_script)], capture_output=True, text=True, timeout=10)
        check(build_syntax.returncode == 0, "tools/build_addon.sh passes sh -n", failures)

        dist_dir = tmp / "dist"
        build_env = os.environ.copy()
        build_env["SENTINELLA_DIST_DIR"] = str(dist_dir)
        build_res = subprocess.run([str(build_script)], env=build_env, capture_output=True, text=True, timeout=30)
        check(build_res.returncode == 0, f"tools/build_addon.sh builds archive cleanly (exit {build_res.returncode})", failures)

        version_str = (ROOT / "VERSION").read_text().strip()
        tarball_path = dist_dir / f"sentinella-{version_str}.tar.gz"
        check(tarball_path.is_file() and tarball_path.stat().st_size > 10000, f"dist/sentinella-{version_str}.tar.gz created", failures)

        unpack_dir = tmp / "unpacked_addon"
        unpack_dir.mkdir(parents=True, exist_ok=True)
        unpack_res = subprocess.run(
            ["tar", "-xzf", str(tarball_path), "-C", str(unpack_dir)],
            capture_output=True,
            text=True,
            timeout=15,
        )
        check(unpack_res.returncode == 0, "tarball unpacks without errors", failures)
        check(
            (unpack_dir / "update_script").is_file()
            and (unpack_dir / " update_script" if False else (unpack_dir / "update_script")).stat().st_mode & 0o777 == 0o755,
            "update_script is present in archive with mode 755",
            failures,
        )
        check(
            (unpack_dir / "rc.d" / "sentinella").is_file()
            and ((unpack_dir / "rc.d" / "sentinella").stat().st_mode & 0o777) == 0o755,
            "rc.d/sentinella is present in archive with mode 755",
            failures,
        )
        check(
            ((unpack_dir / "web" / "index.html").stat().st_mode & 0o777) == 0o644
            and ((unpack_dir / "web" / "api" / "action_zoe.cgi").stat().st_mode & 0o777) == 0o755
            and ((unpack_dir / "web" / "api" / "update_check.cgi").stat().st_mode & 0o777) == 0o755,
            "archive enforces 644 on static files and 755 on CGI endpoints",
            failures,
        )

        # 26d2. Lifecycle: idempotent uninstaller and remote wipe helper.
        uninstall_script = ROOT / "package" / "uninstall.sh"
        check(
            uninstall_script.is_file() and os.access(uninstall_script, os.X_OK),
            "package/uninstall.sh exists and is executable",
            failures,
        )
        uninstall_syntax = subprocess.run(
            ["sh", "-n", str(uninstall_script)],
            capture_output=True,
            text=True,
            timeout=10,
        )
        check(uninstall_syntax.returncode == 0, "package/uninstall.sh passes sh -n", failures)
        check(
            (unpack_dir / "uninstall.sh").is_file()
            and ((unpack_dir / "uninstall.sh").stat().st_mode & 0o777) == 0o755,
            "uninstall.sh is packaged in the archive root with mode 755",
            failures,
        )
        check(
            "uninstall.sh" in (unpack_dir / "update_script").read_text(),
            "update_script installs uninstall.sh into the add-on",
            failures,
        )
        check("--wipe" in (ROOT / "deploy.sh").read_text(), "deploy.sh exposes --wipe", failures)
        check(
            (ROOT / "tools" / "remote_wipe.sh").is_file()
            and os.access(ROOT / "tools" / "remote_wipe.sh", os.X_OK),
            "tools/remote_wipe.sh helper exists and is executable",
            failures,
        )

        wipe_root = tmp / "uninstall-root"
        wipe_addon = wipe_root / "usr/local/addons/sentinella"
        (wipe_addon / "bin").mkdir(parents=True)
        (wipe_addon / "state" / "notifications").mkdir(parents=True)
        (wipe_addon / "bin" / "check_soc.sh").write_text("#!/bin/sh\n")
        (wipe_addon / "uninstall.sh").write_text("#!/bin/sh\n")
        wipe_rcd = wipe_root / "usr/local/etc/config/rc.d"
        wipe_rcd_legacy = wipe_root / "etc/config/rc.d"
        wipe_web = wipe_root / "usr/local/etc/config/addons/www/sentinella"
        wipe_www = wipe_root / "www/addons"
        for directory in (wipe_rcd, wipe_rcd_legacy, wipe_web, wipe_www):
            directory.mkdir(parents=True, exist_ok=True)
        (wipe_rcd / "sentinella").write_text("#!/bin/sh\n")
        (wipe_rcd_legacy / "sentinella").write_text("#!/bin/sh\n")
        (wipe_web / "index.html").write_text("dashboard\n")
        (wipe_www / "sentinella").symlink_to(wipe_web)
        wipe_cron_user = wipe_root / "usr/local/crontabs/root"
        wipe_cron_system = wipe_root / "etc/crontabs/root"
        wipe_cron_user.parent.mkdir(parents=True)
        wipe_cron_system.parent.mkdir(parents=True)
        wipe_cron_user.write_text(
            "*/2 * * * * /usr/local/addons/sentinella/bin/check_soc.sh\nkeep-me\n"
        )
        wipe_cron_system.write_text("keep-system\n")
        wipe_cfg = wipe_root / "usr/local/etc/config/addons.cfg"
        wipe_cfg_legacy = wipe_root / "etc/config/addons.cfg"
        wipe_cfg.write_text("sentinella;Sentinella;1.1.0\nother;Other;1.0\n")
        wipe_cfg_legacy.write_text("other;Other;1.0\n")

        wipe_env = os.environ.copy()
        wipe_env["SENTINELLA_ROOT"] = str(wipe_root)
        wipe_run = subprocess.run(
            ["sh", str(uninstall_script)],
            env=wipe_env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        check(wipe_run.returncode == 0, f"uninstaller exits 0 (got {wipe_run.returncode})", failures)
        check("uninstall complete" in wipe_run.stdout.lower(), "uninstaller prints a completion message", failures)
        check(not wipe_addon.exists(), "uninstaller removes the add-on directory", failures)
        check(
            not (wipe_rcd / "sentinella").exists()
            and not (wipe_rcd_legacy / "sentinella").exists(),
            "uninstaller removes both rc.d init scripts",
            failures,
        )
        check(
            not os.path.lexists(wipe_www / "sentinella") and not wipe_web.exists(),
            "uninstaller removes WebUI link and dashboard",
            failures,
        )
        check(
            "keep-me" in wipe_cron_user.read_text()
            and "sentinella" not in wipe_cron_user.read_text()
            and "keep-system" in wipe_cron_system.read_text(),
            "uninstaller strips only Sentinella cron lines",
            failures,
        )
        check(
            "other;Other;1.0" in wipe_cfg.read_text()
            and "sentinella" not in wipe_cfg.read_text()
            and "other;Other;1.0" in wipe_cfg_legacy.read_text(),
            "uninstaller keeps unrelated add-on registry entries",
            failures,
        )

        wipe_again = subprocess.run(
            ["sh", str(uninstall_script)],
            env=wipe_env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        check(
            wipe_again.returncode == 0
            and "uninstall complete" in wipe_again.stdout.lower(),
            "uninstaller is idempotent on an already removed installation",
            failures,
        )

        # Verify update_check.cgi returns installed version
        upd_env = os.environ.copy()
        upd_env.update(
            {
                "REQUEST_METHOD": "GET",
                "SCRIPT_NAME": "/addons/sentinella/api/update_check.cgi",
                "SMA_MONITOR_ADDON_DIR": str(ROOT),
                "SENTINELLA_OFFLINE": "1",
            }
        )
        upd_res = subprocess.run(
            ["sh", str(ROOT / "web" / "api" / "update_check.cgi")],
            env=upd_env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        upd_status, upd_body = parse_cgi(upd_res)
        check(
            upd_status == "200 OK"
            and upd_body.get("ok") is True
            and upd_body.get("version") == version_str,
            f"update_check.cgi returns current installed version {version_str} (got {upd_status}: {upd_body})",
            failures,
        )

        print("\n27. CCU3 health telemetry plugin (10_ccu_health.sh)")
        ccu_plugin = ROOT / "plugins.d" / "10_ccu_health.sh"
        check(ccu_plugin.is_file(), "plugins.d/10_ccu_health.sh exists", failures)
        check(os.access(ccu_plugin, os.X_OK), "plugins.d/10_ccu_health.sh is executable", failures)

        ccu_syntax = subprocess.run(["sh", "-n", str(ccu_plugin)], capture_output=True, text=True, timeout=10)
        check(ccu_syntax.returncode == 0, "plugins.d/10_ccu_health.sh passes sh -n", failures)

        # 27a. Test clean fallback when run on host system without CCU hardware
        ccu_test_dir = tmp / "ccu_health_test"
        ccu_state_dir = ccu_test_dir / "state" / "plugins"
        ccu_state_dir.mkdir(parents=True, exist_ok=True)
        ccu_env = os.environ.copy()
        ccu_env["CCU_HEALTH_STATE_DIR"] = str(ccu_state_dir)
        ccu_env["UI_LANGUAGE"] = "de"

        host_res = subprocess.run([str(ccu_plugin)], env=ccu_env, capture_output=True, text=True, timeout=10)
        check(host_res.returncode == 0, f"ccu_health on host exits 0 (got {host_res.returncode})", failures)
        host_card_path = ccu_state_dir / "ccu_health.json"
        check(host_card_path.is_file(), "ccu_health.json generated on host run", failures)
        host_card = json.loads(host_card_path.read_text()) if host_card_path.is_file() else {}
        check(host_card.get("id") == "ccu_health", "host card id is ccu_health", failures)
        check(host_card.get("layout") == "stat", "host card layout is stat", failures)
        check(host_card.get("title") == "CCU3 SYSTEM", "host card title is CCU3 SYSTEM", failures)
        check(
            host_card.get("status_badge") in {"OPTIMAL", "WARNUNG", "KRITISCH"},
            f"host status_badge valid (got {host_card.get('status_badge')!r})",
            failures,
        )
        check(
            host_card.get("status_color") in {"green", "blue", "red"},
            f"host status_color valid (got {host_card.get('status_color')!r})",
            failures,
        )
        check(
            len(host_card.get("secondary_metrics", [])) == 3,
            "host card has 3 secondary metrics (RAM, LOAD, UPTIME)",
            failures,
        )

        # 27b. Test mock procfs and mock duty cycle (Optimal: DC=14%, Load=0.24 0.18 0.15)
        mock_proc = ccu_test_dir / "mock_proc"
        mock_proc.mkdir(parents=True, exist_ok=True)
        (mock_proc / "loadavg").write_text("0.24 0.18 0.15 1/150 1234\n")
        (mock_proc / "meminfo").write_text(
            "MemTotal:        1003520 kB\n"
            "MemFree:          120000 kB\n"
            "MemAvailable:     650000 kB\n"
            "Buffers:           20000 kB\n"
            "Cached:           510000 kB\n"
        )
        # 14 days, 6 hours: 14 * 86400 + 6 * 3600 = 1209600 + 21600 = 1231200
        (mock_proc / "uptime").write_text("1231200.50 2400000.00\n")

        mock_var_status = ccu_test_dir / "var_status"
        mock_var_status.mkdir(parents=True, exist_ok=True)
        mock_dc_file = mock_var_status / "dutycycle"
        mock_dc_file.write_text("CCU2: 14%\n")

        ccu_env["CCU_HEALTH_PROC_DIR"] = str(mock_proc)
        ccu_env["CCU_DUTYCYCLE_FILE"] = str(mock_dc_file)
        ccu_env["UI_LANGUAGE"] = "de"

        mock_res = subprocess.run([str(ccu_plugin)], env=ccu_env, capture_output=True, text=True, timeout=10)
        check(mock_res.returncode == 0, f"ccu_health mock run exits 0 (got {mock_res.returncode})", failures)
        mock_card = json.loads(host_card_path.read_text())
        check(mock_card.get("status_badge") == "OPTIMAL", f"mock badge is OPTIMAL (got {mock_card.get('status_badge')!r})", failures)
        check(mock_card.get("status_color") == "green", f"mock color is green (got {mock_card.get('status_color')!r})", failures)
        check(
            mock_card.get("primary") == {"value": 14, "unit": "%", "label": "DUTY CYCLE"},
            f"mock primary matches DC 14% (got {mock_card.get('primary')})",
            failures,
        )
        sec_map = {m["label"]: m["value"] for m in mock_card.get("secondary_metrics", [])}
        check(
            sec_map.get("LOAD") == "0.24, 0.18, 0.15",
            f"mock LOAD matches 0.24, 0.18, 0.15 (got {sec_map.get('LOAD')!r})",
            failures,
        )
        check(
            "MB /" in sec_map.get("RAM", "") and "%" in sec_map.get("RAM", ""),
            f"mock RAM formatted properly (got {sec_map.get('RAM')!r})",
            failures,
        )
        check(
            sec_map.get("UPTIME") == "14 T. 6 Std.",
            f"mock UPTIME matches 14 T. 6 Std. (got {sec_map.get('UPTIME')!r})",
            failures,
        )

        # 27c. Test warning condition (Duty Cycle 65% -> WARNUNG)
        mock_dc_file.write_text("65\n")
        subprocess.run([str(ccu_plugin)], env=ccu_env, capture_output=True, text=True, timeout=10)
        warn_card = json.loads(host_card_path.read_text())
        check(warn_card.get("status_badge") == "WARNUNG", f"badge at 65% DC is WARNUNG (got {warn_card.get('status_badge')})", failures)
        check(warn_card.get("status_color") == "blue", f"color at 65% DC is blue (got {warn_card.get('status_color')})", failures)
        check(warn_card.get("primary", {}).get("value") == 65, "primary value is 65", failures)

        # 27d. Test critical condition (Duty Cycle 85% -> KRITISCH / red)
        mock_dc_file.write_text("dutycycle=85\n")
        subprocess.run([str(ccu_plugin)], env=ccu_env, capture_output=True, text=True, timeout=10)
        crit_card = json.loads(host_card_path.read_text())
        check(crit_card.get("status_badge") == "KRITISCH", f"badge at 85% DC is KRITISCH (got {crit_card.get('status_badge')})", failures)
        check(crit_card.get("status_color") == "red", f"color at 85% DC is red (got {crit_card.get('status_color')})", failures)
        check(crit_card.get("primary", {}).get("value") == 85, "primary value is 85", failures)

        # 27e. Test English localization (UI_LANGUAGE=en)
        ccu_env["UI_LANGUAGE"] = "en"
        mock_dc_file.write_text("65\n")
        subprocess.run([str(ccu_plugin)], env=ccu_env, capture_output=True, text=True, timeout=10)
        en_card = json.loads(host_card_path.read_text())
        check(en_card.get("status_badge") == "WARNING", f"EN badge is WARNING (got {en_card.get('status_badge')})", failures)
        en_sec_map = {m["label"]: m["value"] for m in en_card.get("secondary_metrics", [])}
        check(
            en_sec_map.get("UPTIME") == "14d 6h",
            f"EN UPTIME matches 14d 6h (got {en_sec_map.get('UPTIME')!r})",
            failures,
        )

        # 27f. Test mock /bin/hm_sysinfo binary execution
        mock_bin_dir = ccu_test_dir / "bin"
        mock_bin_dir.mkdir(parents=True, exist_ok=True)
        mock_sysinfo = mock_bin_dir / "hm_sysinfo"
        mock_sysinfo.write_text("#!/bin/sh\necho 'Duty-Cycle: 42%'\n")
        mock_sysinfo.chmod(0o755)
        ccu_env["CCU_SYSINFO_BIN"] = str(mock_sysinfo)
        ccu_env.pop("CCU_DUTYCYCLE_FILE", None)
        subprocess.run([str(ccu_plugin)], env=ccu_env, capture_output=True, text=True, timeout=10)
        sysinfo_card = json.loads(host_card_path.read_text())
        check(
            sysinfo_card.get("primary", {}).get("value") == 42,
            f"hm_sysinfo parsed 42% (got {sysinfo_card.get('primary')})",
            failures,
        )

        print("\n28. Open-Meteo weather telemetry plugin (15_weather.sh)")
        weather_plugin = ROOT / "plugins.d" / "15_weather.sh"
        check(weather_plugin.is_file(), "plugins.d/15_weather.sh exists", failures)
        check(os.access(weather_plugin, os.X_OK), "plugins.d/15_weather.sh is executable", failures)
        weather_syntax = subprocess.run(["sh", "-n", str(weather_plugin)], capture_output=True, text=True)
        check(weather_syntax.returncode == 0, "plugins.d/15_weather.sh passes sh -n", failures)

        weather_test_dir = tmp / "weather_test"
        weather_state_dir = weather_test_dir / "state" / "plugins"
        weather_state_dir.mkdir(parents=True, exist_ok=True)
        weather_card_path = weather_state_dir / "weather.json"

        # 28a. Mock parsing of full Open-Meteo response
        mock_weather_json = weather_test_dir / "mock_weather.json"
        mock_weather_json.write_text(json.dumps({
            "latitude": 51.51,
            "longitude": 7.46,
            "current": {
                "time": "2026-11-08T15:45",
                "temperature_2m": 14.2,
                "relative_humidity_2m": 68,
                "weather_code": 0,
                "wind_speed_10m": 18.4
            },
            "daily": {
                "temperature_2m_max": [16.1, 15.0],
                "temperature_2m_min": [8.2, 7.0]
            }
        }))

        weather_env = dict(os.environ)
        weather_env["WEATHER_ADDON_DIR"] = str(weather_test_dir)
        weather_env["WEATHER_STATE_DIR"] = str(weather_state_dir)
        weather_env["WEATHER_MOCK_JSON"] = str(mock_weather_json)
        weather_env["WEATHER_AUTO_LOCATION"] = "0"
        weather_env["UI_LANGUAGE"] = "de"

        w_res = subprocess.run([str(weather_plugin)], env=weather_env, capture_output=True, text=True, timeout=10)
        check(w_res.returncode == 0, f"15_weather.sh mock run exits 0 (got {w_res.returncode})", failures)
        check(weather_card_path.is_file(), "weather.json generated on mock run", failures)

        w_card = json.loads(weather_card_path.read_text())
        check(w_card.get("id") == "weather", f"card id is weather (got {w_card.get('id')!r})", failures)
        check(w_card.get("layout") == "stat", f"card layout is stat (got {w_card.get('layout')!r})", failures)
        check(w_card.get("title") == "WETTER", f"DE title is WETTER (got {w_card.get('title')!r})", failures)
        check(w_card.get("status_badge") == "KLAR", f"WMO 0 is KLAR (got {w_card.get('status_badge')!r})", failures)
        check(w_card.get("status_color") == "ok", f"WMO 0 color is ok (got {w_card.get('status_color')!r})", failures)
        check(
            w_card.get("primary") == {"value": "14.2", "unit": "°C", "label": "TEMPERATUR"},
            f"primary metric formatted properly (got {w_card.get('primary')})",
            failures,
        )

        w_sec_map = {m["label"]: m["value"] for m in w_card.get("secondary_metrics", [])}
        check(w_card.get("city") == "LOKAL", f"weather card city defaults to LOKAL (got {w_card.get('city')!r})", failures)
        check("STANDORT" not in w_sec_map,
              f"location is not duplicated as a secondary metric (got {list(w_sec_map)})", failures)
        check(len(w_card.get("secondary_metrics", [])) == 3,
              "weather card has 3 secondary metrics (MIN/MAX, FEUCHTE, WIND)", failures)
        check(w_sec_map.get("MIN / MAX") == "8°C / 16°C", f"MIN / MAX matches 8°C / 16°C (got {w_sec_map.get('MIN / MAX')!r})", failures)
        check(w_sec_map.get("FEUCHTE") == "68%", f"FEUCHTE matches 68% (got {w_sec_map.get('FEUCHTE')!r})", failures)
        check(w_sec_map.get("WIND") == "18 km/h", f"WIND matches 18 km/h (got {w_sec_map.get('WIND')!r})", failures)

        # 28b. WMO weather code translations (cloudy, rain, snow, thunderstorm)
        wmo_cases = [
            (2, "BEWÖLKT", "neutral"),
            (63, "REGEN", "neutral"),
            (71, "SCHNEE", "warning"),
            (95, "GEWITTER", "warning"),
        ]
        for code, exp_badge, exp_color in wmo_cases:
            mock_weather_json.write_text(json.dumps({
                "current": {"temperature_2m": 5.0, "relative_humidity_2m": 80, "weather_code": code, "wind_speed_10m": 10},
                "daily": {"temperature_2m_max": [8.0], "temperature_2m_min": [2.0]}
            }))
            subprocess.run([str(weather_plugin)], env=weather_env, capture_output=True, text=True, timeout=10)
            c = json.loads(weather_card_path.read_text())
            check(c.get("status_badge") == exp_badge, f"WMO {code} translates to {exp_badge} (got {c.get('status_badge')!r})", failures)
            check(c.get("status_color") == exp_color, f"WMO {code} color is {exp_color} (got {c.get('status_color')!r})", failures)

        # 28c. English localization (UI_LANGUAGE=en)
        weather_env["UI_LANGUAGE"] = "en"
        mock_weather_json.write_text(json.dumps({
            "current": {"temperature_2m": 14.2, "relative_humidity_2m": 68, "weather_code": 0, "wind_speed_10m": 18.4},
            "daily": {"temperature_2m_max": [16.1], "temperature_2m_min": [8.2]}
        }))
        subprocess.run([str(weather_plugin)], env=weather_env, capture_output=True, text=True, timeout=10)
        en_w = json.loads(weather_card_path.read_text())
        check(en_w.get("title") == "WEATHER", f"EN title is WEATHER (got {en_w.get('title')!r})", failures)
        check(en_w.get("status_badge") == "CLEAR", f"EN WMO 0 badge is CLEAR (got {en_w.get('status_badge')!r})", failures)
        check(en_w.get("primary", {}).get("label") == "TEMPERATURE", "EN primary label is TEMPERATURE", failures)
        en_sec_map = {m["label"]: m["value"] for m in en_w.get("secondary_metrics", [])}
        check("HUMIDITY" in en_sec_map, "EN secondary metric contains HUMIDITY", failures)

        # 28d. Offline fallback preserves existing card
        weather_env["WEATHER_MOCK_JSON"] = str(weather_test_dir / "non_existent_mock.json")
        # Point API URL to unreachable port so curl fails
        weather_env["WEATHER_CONNECT_TIMEOUT"] = "1"
        weather_env["WEATHER_MAX_TIME"] = "1"
        offline_res = subprocess.run([str(weather_plugin)], env=weather_env, capture_output=True, text=True, timeout=10)
        check(offline_res.returncode == 0, f"offline run with existing card exits 0 (got {offline_res.returncode})", failures)
        preserved_card = json.loads(weather_card_path.read_text())
        check(preserved_card.get("title") == "WEATHER", "existing card preserved on network failure", failures)

        # 28e. Offline fallback emits neutral card when no card exists yet
        weather_card_path.unlink()
        subprocess.run([str(weather_plugin)], env=weather_env, capture_output=True, text=True, timeout=10)
        check(weather_card_path.is_file(), "neutral offline card created when none existed", failures)
        neutral_card = json.loads(weather_card_path.read_text())
        check(neutral_card.get("status_badge") == "OFFLINE", "neutral card status is OFFLINE", failures)
        check(neutral_card.get("status_color") == "neutral", "neutral card color is neutral", failures)
        check(neutral_card.get("primary", {}).get("value") == "--", "neutral primary value is --", failures)

        # 28f. Fallback to forecast_solar.env coordinates
        weather_env.pop("WEATHER_MOCK_JSON", None)
        fc_env_file = weather_test_dir / "config" / "plugins" / "forecast_solar.env"
        fc_env_file.parent.mkdir(parents=True, exist_ok=True)
        fc_env_file.write_text("FORECAST_LAT=52.20\nFORECAST_LON=8.10\n")
        # Verify fallback detection in script
        sh_check = subprocess.run(
            [str(weather_plugin), "--print-coords"],
            env={"WEATHER_ADDON_DIR": str(weather_test_dir), "UI_LANGUAGE": "de"},
            capture_output=True, text=True
        )
        check("52.20,8.10" in sh_check.stdout, f"fell back to forecast_solar.env coords (got {sh_check.stdout.strip()!r})", failures)

        # 28h. IP auto-location: resolve once, cache in weather.env, keep overrides
        auto_dir = tmp / "weather_auto"
        auto_state_dir = auto_dir / "state" / "plugins"
        auto_state_dir.mkdir(parents=True, exist_ok=True)
        auto_card_path = auto_state_dir / "weather.json"
        auto_cache_path = auto_dir / "config" / "plugins" / "weather.env"
        auto_mock = auto_dir / "mock_weather.json"
        auto_mock.write_text(mock_weather_json.read_text())
        auto_ip = auto_dir / "ip.json"
        auto_ip.write_text(json.dumps({
            "city": "Musterstadt",
            "latitude": 48.12,
            "longitude": 11.55,
        }))

        auto_env = dict(os.environ)
        auto_env["WEATHER_ADDON_DIR"] = str(auto_dir)
        auto_env["WEATHER_STATE_DIR"] = str(auto_state_dir)
        auto_env["WEATHER_MOCK_JSON"] = str(auto_mock)
        auto_env["WEATHER_IP_URL"] = auto_ip.as_uri()
        auto_env["WEATHER_AUTO_LOCATION"] = "1"
        auto_env["UI_LANGUAGE"] = "de"

        subprocess.run([str(weather_plugin)], env=auto_env, capture_output=True, text=True, timeout=10)
        auto_card = json.loads(auto_card_path.read_text())
        check(auto_card.get("city") == "Musterstadt",
              f"IP city is used when weather.env is missing (got {auto_card.get('city')!r})", failures)
        check(auto_cache_path.is_file(), "auto-detected location is cached in weather.env", failures)
        cached_env = auto_cache_path.read_text()
        for expected in ('WEATHER_CITY="Musterstadt"', 'WEATHER_LAT="48.12"', 'WEATHER_LON="11.55"'):
            check(expected in cached_env, f"weather.env caches {expected} (got {cached_env!r})", failures)
        check((auto_cache_path.stat().st_mode & 0o777) == 0o600, "weather.env mode is 600", failures)

        # A second run must reuse the cache instead of querying IP again.
        auto_ip.write_text(json.dumps({"city": "Other", "latitude": 1.0, "longitude": 2.0}))
        subprocess.run([str(weather_plugin)], env=auto_env, capture_output=True, text=True, timeout=10)
        auto_card = json.loads(auto_card_path.read_text())
        check(auto_card.get("city") == "Musterstadt", "cached location is reused on the next run", failures)

        # Explicit settings-drawer values are hard overrides.
        auto_cache_path.write_text(
            'WEATHER_CITY="Eigene Stadt"\nWEATHER_LAT=50.0\nWEATHER_LON=8.0\n'
        )
        subprocess.run([str(weather_plugin)], env=auto_env, capture_output=True, text=True, timeout=10)
        auto_card = json.loads(auto_card_path.read_text())
        check(auto_card.get("city") == "Eigene Stadt",
              f"user city override wins over IP lookup (got {auto_card.get('city')!r})", failures)
        check('WEATHER_CITY="Eigene Stadt"' in auto_cache_path.read_text(),
              "user override is not overwritten in weather.env", failures)
        auto_sec_map = {m["label"]: m["value"] for m in auto_card.get("secondary_metrics", [])}
        check("STANDORT" not in auto_sec_map, "auto-located card keeps location out of secondary metrics", failures)

        # 28g. WebUI I18N dictionary coverage
        app_js_text = (ROOT / "web" / "app.js").read_text()
        for term in ["WETTER", "WEATHER", "TEMPERATUR", "FEUCHTE", "HUMIDITY", "WIND", "MIN / MAX", "KLAR", "CLEAR", "REGEN", "RAIN", "SCHNEE", "SNOW"]:
            check(f'"{term}"' in app_js_text, f"web/app.js PLUGIN_I18N contains {term}", failures)

        print("\n29. Plugin manager: persistence, CGI, execution guards & UI filtering")
        pm_addon = tmp / "plugin_manager"
        (pm_addon / "state" / "plugins").mkdir(parents=True)
        pm_cards = pm_addon / "state" / "plugins"
        pm_env = pm_addon / "config" / "plugins.env"
        all_ids = {"10_ccu_health", "15_weather", "20_renault_zoe", "30_forecast_solar", "40_ccu_sensors"}

        def pm_post(payload: str, **extra: str) -> subprocess.CompletedProcess:
            env = os.environ.copy()
            env.update({
                "REQUEST_METHOD": "POST",
                "CONTENT_TYPE": "application/json",
                "CONTENT_LENGTH": str(len(payload.encode())),
                "SMA_MONITOR_ADDON_DIR": str(pm_addon),
            })
            env.update(extra)
            return subprocess.run(["sh", str(ROOT / "web" / "api" / "plugin_manager.cgi")],
                                  input=payload, env=env, capture_output=True, text=True, timeout=20)

        st, pm_get = parse_cgi(run_cgi(pm_addon, "GET", "plugin_manager"))
        check(st == "Content-Type: application/json; charset=utf-8", "plugin_manager GET headers", failures)
        expected_defaults = {
            "10_ccu_health": True,
            "15_weather": True,
            "20_renault_zoe": False,
            "30_forecast_solar": False,
            "40_ccu_sensors": False,
            "homekit": False,
        }
        check(pm_get.get("plugins") == expected_defaults,
              f"clean defaults enable only CCU3 Health and Weather (got {pm_get.get('plugins')})", failures)

        (pm_cards / "weather.json").write_text('{"id":"weather"}')
        st, pm_res = parse_cgi(pm_post('{"id":"15_weather","enabled":false}'))
        check(pm_res.get("ok") is True and pm_res["plugins"]["15_weather"] is False,
              "POST disables 15_weather", failures)
        check("PLUGIN_WEATHER='0'" in pm_env.read_text(), "plugins.env persists PLUGIN_WEATHER='0'", failures)
        check("PLUGIN_CCU_HEALTH='1'" in pm_env.read_text(), "other plugin flags preserved", failures)
        check(not (pm_cards / "weather.json").exists(), "disabling removes the stale weather card", failures)
        _, pm_get2 = parse_cgi(run_cgi(pm_addon, "GET", "plugin_manager"))
        check(pm_get2["plugins"]["15_weather"] is False, "GET reflects persisted disabled state", failures)

        # Enabling immediately triggers the plugin script in the background
        fake_plugins_d = pm_addon / "plugins.d"
        fake_plugins_d.mkdir(parents=True, exist_ok=True)
        fake_script = fake_plugins_d / "15_weather.sh"
        fake_script.write_text('#!/bin/sh\necho \'{"id":"weather","regenerated":true}\' > "$SMA_MONITOR_ADDON_DIR/state/plugins/weather.json"\n')
        fake_script.chmod(0o755)

        _, pm_res = parse_cgi(pm_post('{"id":"15_weather","enabled":true}'))
        check(pm_res["plugins"]["15_weather"] is True, "POST re-enables 15_weather", failures)
        time.sleep(0.2)
        check((pm_cards / "weather.json").exists(), "re-enabling immediately regenerates state card via plugin script", failures)

        for bad_body, label in [
            ('{"id":"../../etc/passwd","enabled":false}', "path traversal id"),
            ('{"id":"PLUGIN_WEATHER","enabled":false}', "env variable name as id"),
            ('{"id":"15_weather;rm -rf /","enabled":false}', "shell metacharacters"),
            ('{"id":"15_weather","enabled":"yes"}', "non-boolean enabled"),
        ]:
            st, res = parse_cgi(pm_post(bad_body))
            check(st == "400 Bad Request" and res.get("ok") is False, f"rejects {label} (got {st})", failures)
        st, _ = parse_cgi(pm_post('{"id":"15_weather","enabled":false}', CONTENT_TYPE="text/plain"))
        check(st == "400 Bad Request", "rejects non-JSON content type", failures)
        st, _ = parse_cgi(pm_post('{"id":"15_weather","enabled":false}', HTTP_HOST="ccu3", HTTP_ORIGIN="http://evil.example"))
        check(st == "403 Forbidden", "rejects cross-origin POST", failures)
        st, _ = parse_cgi(pm_post('{"id":"15_weather","enabled":false}', HTTP_HOST="ccu3"))
        check(st == "403 Forbidden", "rejects HTTP POST without X-Requested-With", failures)
        st, _ = parse_cgi(pm_post('{"id":"15_weather","enabled":false}', HTTP_HOST="ccu3",
                                  HTTP_ORIGIN="http://ccu3", HTTP_X_REQUESTED_WITH="XMLHttpRequest"))
        check(st == "Content-Type: application/json; charset=utf-8", "accepts same-origin XHR POST", failures)
        check("PLUGIN_WEATHER='0'" in pm_env.read_text(), "same-origin POST persisted", failures)
        check(not list((pm_addon / "config").glob("plugins.env.tmp.*")), "no temp files left behind", failures)
        check(not (pm_addon / "config" / ".plugins.lock").exists(), "lock released", failures)

        # Execution bypass: every disabled plugin exits 0 without writing a card.
        guard_env_file = pm_addon / "config" / "plugins_all_off.env"
        guard_env_file.write_text(
            "PLUGIN_CCU_HEALTH='0'\nPLUGIN_WEATHER='0'\nPLUGIN_FORECAST_SOLAR='0'\nPLUGIN_RENAULT_ZOE='0'\n"
        )
        for script, card in [("10_ccu_health.sh", "ccu_health.json"), ("15_weather.sh", "weather.json"),
                             ("20_renault_zoe.sh", "renault_zoe.json"), ("30_forecast_solar.sh", "forecast_solar.json")]:
            (pm_cards / card).write_text('{"id":"stale"}')
            genv = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                    "SMA_MONITOR_ADDON_DIR": str(pm_addon),
                    "SENTINELLA_PLUGINS_ENV": str(guard_env_file)}
            gres = subprocess.run(["sh", str(ROOT / "plugins.d" / script)], env=genv,
                                  capture_output=True, text=True, timeout=10)
            check(gres.returncode == 0, f"disabled {script} exits 0", failures)
            check(not (pm_cards / card).exists(), f"disabled {script} removes its card and skips I/O", failures)

        # Deploy ships the new endpoint.
        check("plugin_manager.cgi" in (ROOT / "deploy.sh").read_text(), "deploy.sh installs plugin_manager.cgi", failures)

        # UI: settings drawer section and card filtering.
        html_text = (ROOT / "web" / "index.html").read_text()
        check('id="plugin-manager-group"' in html_text, "settings drawer has plugin manager fieldset", failures)
        for pid in all_ids:
            check(f'data-plugin-id="{pid}"' in html_text, f"switch row for {pid}", failures)
        for term in ["ERWEITERUNGEN", "CCU3 System-Status", "Wetter (Open-Meteo)",
                     "PV-Prognose (Experimentell)", "Renault E-Tech"]:
            check(f'"{term}"' in app_js_text, f"web/app.js i18n contains {term}", failures)
        if shutil.which("node"):
            filter_script = r"""
const fs = require("fs");
const code = fs.readFileSync(process.argv[1], "utf8");
const m = code.match(/function filterEnabledPlugins\([\s\S]*?\n    \}\n/);
if (!m) { console.error("filterEnabledPlugins not found"); process.exit(1); }
const f = new Function(m[0] + "; return filterEnabledPlugins;")();
const cards = [{id:"ccu_health"},{id:"weather"},{id:"forecast_solar"},{id:"renault_zoe"},null];
const out = f(cards, {"15_weather": false, "10_ccu_health": true, "30_forecast_solar": true}).map(c => c.id);
if (JSON.stringify(out) !== JSON.stringify(["ccu_health","forecast_solar"])) {
    console.error("unexpected " + JSON.stringify(out)); process.exit(1);
}
const defOut = f(cards, {}).map(c => c.id);
if (JSON.stringify(defOut) !== JSON.stringify(["ccu_health","weather"])) {
    console.error("default should hide forecast_solar and renault_zoe: " + JSON.stringify(defOut)); process.exit(1);
}
const allOn = f(cards, {"10_ccu_health": true, "15_weather": true, "20_renault_zoe": true, "30_forecast_solar": true}).map(c => c.id);
if (JSON.stringify(allOn) !== JSON.stringify(["ccu_health","weather","forecast_solar","renault_zoe"])) {
    console.error("explicitly enabled plugins should render: " + JSON.stringify(allOn)); process.exit(1);
}
"""
            fres = subprocess.run(["node", "-e", filter_script, str(ROOT / "web" / "app.js")],
                                  capture_output=True, text=True, timeout=20)
            check(fres.returncode == 0, f"disabled plugin cards are omitted from grid ({fres.stderr.strip() or 'ok'})", failures)

        print("\n30. Modular stateful plugin threshold notifications (Renault E-Tech & CCU3 Health)")
        notif_addon = make_addon(tmp, sma_port, rega_port, signal_port, True, name="notif-addon")
        (notif_addon / "lib").mkdir(parents=True, exist_ok=True)
        (notif_addon / "config" / "plugins").mkdir(parents=True, exist_ok=True)
        (notif_addon / "state" / "plugins").mkdir(parents=True, exist_ok=True)
        (notif_addon / "state" / "notifications").mkdir(parents=True, exist_ok=True)
        (notif_addon / "plugins.d").mkdir(parents=True, exist_ok=True)

        shutil.copy2(ROOT / "lib" / "notify_signal.sh", notif_addon / "lib" / "notify_signal.sh")
        (notif_addon / "lib" / "notify_signal.sh").chmod(0o755)
        shutil.copy2(ROOT / "lib" / "plugin_notify.sh", notif_addon / "lib" / "plugin_notify.sh")
        (notif_addon / "lib" / "plugin_notify.sh").chmod(0o755)
        shutil.copy2(ROOT / "lib" / "notify.sh", notif_addon / "lib" / "notify.sh")
        (notif_addon / "lib" / "notify.sh").chmod(0o755)
        shutil.copy2(ROOT / "plugins.d" / "20_renault_zoe.sh", notif_addon / "plugins.d" / "20_renault_zoe.sh")
        (notif_addon / "plugins.d" / "20_renault_zoe.sh").chmod(0o755)
        shutil.copy2(ROOT / "plugins.d" / "10_ccu_health.sh", notif_addon / "plugins.d" / "10_ccu_health.sh")
        (notif_addon / "plugins.d" / "10_ccu_health.sh").chmod(0o755)
        (notif_addon / "config" / "plugins.env").write_text(
            "PLUGIN_CCU_HEALTH='1'\nPLUGIN_RENAULT_ZOE='1'\n"
        )

        notif_env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "APP_DIR": str(notif_addon),
            "SMA_MONITOR_ADDON_DIR": str(notif_addon),
            "SMA_MONITOR_ENV": str(notif_addon / ".env"),
            "STATE_DIR": str(notif_addon / "state"),
            "NOTIFY_ASYNC": "0",
        }

        def run_notify_fn(plugin_id, metric, cur, thresh, direction, msg, margin="2"):
            cmd = [
                "sh", str(notif_addon / "lib" / "plugin_notify.sh"),
                plugin_id, metric, str(cur), str(thresh), direction, msg, str(margin)
            ]
            return subprocess.run(cmd, env=notif_env, capture_output=True, text=True, timeout=10)

        # 30a0. First run seeds the current state silently (no stale alert)
        state_file_init = notif_addon / "state" / "notifications" / "renault_zoe_soc_init.state"
        with signal_state.lock:
            signal_state.signal_requests = []
        run_notify_fn("renault_zoe", "soc_init", 10, 20, "below",
                      "[RENAULT] SoC niedrig: 10% (Schwelle: 20%)")
        check(state_file_init.is_file() and state_file_init.read_text().strip() == "1",
              "first run seeds an active state as 1", failures)
        check(len(signal_state.signal_requests) == 0,
              "first run dispatches no notification", failures)

        run_notify_fn("renault_zoe", "soc_init", 25, 20, "below",
                      "[RENAULT] SoC niedrig: 25% (Schwelle: 20%)")
        check(state_file_init.read_text().strip() == "0",
              "safe recovery rearms the seeded state", failures)
        run_notify_fn("renault_zoe", "soc_init", 19, 20, "below",
                      "[RENAULT] SoC niedrig: 19% (Schwelle: 20%)")
        check(len(signal_state.signal_requests) == 1,
              "a real 0 -> 1 transition after seeding dispatches", failures)
        with signal_state.lock:
            signal_state.signal_requests = []

        # 30a1. NOTIFY_DISABLED=1 mutes the gateway but keeps the state machine
        (notif_addon / "config" / "config.env").write_text("NOTIFY_DISABLED='1'\n")
        run_notify_fn("renault_zoe", "soc_init", 25, 20, "below", "mute reset")
        run_notify_fn("renault_zoe", "soc_init", 19, 20, "below", "mute trigger")
        check(state_file_init.read_text().strip() == "1",
              "muted run still records the edge state", failures)
        check(len(signal_state.signal_requests) == 0,
              "NOTIFY_DISABLED suppresses the dispatch", failures)
        (notif_addon / "config" / "config.env").unlink()

        # 30a. Edge-trigger & hysteresis: direction "below" (e.g. low SoC threshold 20, margin 2)
        state_file_low = notif_addon / "state" / "notifications" / "renault_zoe_soc_low.state"
        with signal_state.lock:
            signal_state.signal_requests = []

        # Run 1: current 25 (above threshold 20) -> untriggered, no request
        run_notify_fn("renault_zoe", "soc_low", 25, 20, "below", "Low SoC 25%")
        check(not state_file_low.exists() or state_file_low.read_text().strip() == "0", "initial 25% untriggered", failures)
        check(len(signal_state.signal_requests) == 0, "no notification at 25% SoC", failures)

        # Run 2: current 20 (crossing boundary <= 20) -> triggers once!
        run_notify_fn("renault_zoe", "soc_low", 20, 20, "below", "[RENAULT] SoC niedrig: 20% (Schwelle: 20%)")
        check(state_file_low.is_file() and state_file_low.read_text().strip() == "1", "state file set to 1 on trigger", failures)
        check(len(signal_state.signal_requests) == 1, "notification sent on crossing below threshold", failures)
        if signal_state.signal_requests:
            q = parse_qs(urlparse(signal_state.signal_requests[0]).query)
            check("[RENAULT] SoC niedrig: 20% (Schwelle: 20%)" in q.get("text", [""])[0], f"notification text matches ({q.get('text')})", failures)
        with signal_state.lock:
            signal_state.signal_requests = []

        # Run 3: current 18 (condition remains active <= 20) -> suppressed duplicate!
        run_notify_fn("renault_zoe", "soc_low", 18, 20, "below", "[RENAULT] SoC niedrig: 18% (Schwelle: 20%)")
        check(state_file_low.read_text().strip() == "1", "state file stays 1 on subsequent active run", failures)
        check(len(signal_state.signal_requests) == 0, "no duplicate notification sent while active", failures)

        # Run 4: current 21 (inside deadband / hysteresis margin 20-22) -> remains active (1), no duplicate!
        run_notify_fn("renault_zoe", "soc_low", 21, 20, "below", "[RENAULT] SoC niedrig: 21% (Schwelle: 20%)")
        check(state_file_low.read_text().strip() == "1", "state remains 1 inside hysteresis deadband (21%)", failures)
        check(len(signal_state.signal_requests) == 0, "no notification inside hysteresis deadband", failures)

        # Run 5: current 22 (safely returns >= 20 + 2 = 22) -> resets/re-arms state to 0!
        run_notify_fn("renault_zoe", "soc_low", 22, 20, "below", "[RENAULT] SoC niedrig: 22% (Schwelle: 20%)")
        check(state_file_low.read_text().strip() == "0", "state file reset to 0 after safe recovery >= 22%", failures)
        check(len(signal_state.signal_requests) == 0, "no notification on recovery", failures)

        # Run 6: current 19 (crosses boundary <= 20 again) -> triggers again!
        run_notify_fn("renault_zoe", "soc_low", 19, 20, "below", "[RENAULT] SoC niedrig: 19% (Schwelle: 20%)")
        check(state_file_low.read_text().strip() == "1", "re-armed state triggers again on second crossing", failures)
        check(len(signal_state.signal_requests) == 1, "notification sent on second crossing", failures)
        with signal_state.lock:
            signal_state.signal_requests = []

        # 30b. Edge-trigger & hysteresis: direction "above" (e.g. Duty Cycle threshold 80, margin 2)
        state_file_dc = notif_addon / "state" / "notifications" / "ccu_health_duty_cycle.state"

        # Run 1: current 75 (below threshold 80) -> untriggered
        run_notify_fn("ccu_health", "duty_cycle", 75, 80, "above", "DC 75%")
        check(not state_file_dc.exists() or state_file_dc.read_text().strip() == "0", "initial DC 75% untriggered", failures)
        check(len(signal_state.signal_requests) == 0, "no notification at 75% DC", failures)

        # Run 2: current 85 (crosses boundary >= 80) -> triggers!
        run_notify_fn("ccu_health", "duty_cycle", 85, 80, "above", "[CCU3] Duty Cycle hoch: 85% (Limit: 80%)")
        check(state_file_dc.is_file() and state_file_dc.read_text().strip() == "1", "state file set to 1 on DC trigger", failures)
        check(len(signal_state.signal_requests) == 1, "notification sent on DC threshold crossing", failures)
        if signal_state.signal_requests:
            q = parse_qs(urlparse(signal_state.signal_requests[0]).query)
            check("[CCU3] Duty Cycle hoch: 85% (Limit: 80%)" in q.get("text", [""])[0], f"DC notification text matches ({q.get('text')})", failures)
        with signal_state.lock:
            signal_state.signal_requests = []

        # Run 3: current 88 (subsequent run, condition still active) -> suppressed!
        run_notify_fn("ccu_health", "duty_cycle", 88, 80, "above", "[CCU3] Duty Cycle hoch: 88% (Limit: 80%)")
        check(state_file_dc.read_text().strip() == "1", "DC state file stays 1 on subsequent run", failures)
        check(len(signal_state.signal_requests) == 0, "no duplicate DC notification sent", failures)

        # Run 4: current 79 (inside deadband, 78-80) -> remains 1, no duplicate
        run_notify_fn("ccu_health", "duty_cycle", 79, 80, "above", "DC 79%")
        check(state_file_dc.read_text().strip() == "1", "DC state remains 1 inside hysteresis deadband (79%)", failures)
        check(len(signal_state.signal_requests) == 0, "no notification inside DC deadband", failures)

        # Run 5: current 78 (safely returns <= 80 - 2 = 78) -> resets to 0!
        run_notify_fn("ccu_health", "duty_cycle", 78, 80, "above", "DC 78%")
        check(state_file_dc.read_text().strip() == "0", "DC state file reset to 0 after safe recovery <= 78%", failures)

        # Run 6: current 81 (crosses boundary >= 80 again) -> triggers again!
        run_notify_fn("ccu_health", "duty_cycle", 81, 80, "above", "[CCU3] Duty Cycle hoch: 81% (Limit: 80%)")
        check(state_file_dc.read_text().strip() == "1", "re-armed DC state triggers again on second crossing", failures)
        check(len(signal_state.signal_requests) == 1, "DC notification sent on second crossing", failures)
        with signal_state.lock:
            signal_state.signal_requests = []

        # 30c. Plugin end-to-end integration: Renault Zoe plugin notifications
        state_file_low.write_text("0\n")
        (notif_addon / "state" / "notifications" / "renault_zoe_soc_high.state").write_text("0\n")
        renault_notif_env_file = notif_addon / "config" / "plugins" / "renault.env"
        renault_notif_env_file.write_text(
            "RENAULT_USER='zoe@example.com'\n"
            "RENAULT_PASS='secret'\n"
            "RENAULT_VIN='VF1AG000012345678'\n"
            "RENAULT_NOTIFY_LOW_ENABLED='1'\n"
            "RENAULT_NOTIFY_LOW_SOC='20'\n"
            "RENAULT_NOTIFY_HIGH_ENABLED='1'\n"
            "RENAULT_NOTIFY_HIGH_SOC='80'\n"
        )
        renault_notif_env_file.chmod(0o600)

        # Low SoC trigger (18%)
        mock_low_battery = notif_addon / "state" / "mock_low.json"
        mock_low_battery.write_text(
            '{"data":{"type":"Car","id":"VF1AG000012345678","attributes":{"timestamp":"2026-11-09T10:00:00Z","batteryLevel":18,"batteryAutonomy":50,"plugStatus":0,"chargingStatus":0.0}}}'
        )
        r_env = dict(notif_env)
        r_env["RENAULT_MOCK_BATTERY_JSON"] = str(mock_low_battery)
        r_env["RENAULT_ENV"] = str(renault_notif_env_file)
        subprocess.run(["sh", str(notif_addon / "plugins.d" / "20_renault_zoe.sh")],
                       env=r_env, capture_output=True, text=True, timeout=10)
        wait_until(lambda: bool(signal_state.signal_requests))
        check(len(signal_state.signal_requests) == 1, "Renault low SoC push notification sent", failures)
        if signal_state.signal_requests:
            q = parse_qs(urlparse(signal_state.signal_requests[0]).query)
            check("[RENAULT] SoC niedrig: 18% (Schwelle: 20%)" in q.get("text", [""])[0],
                  f"Renault low SoC message matches ({q.get('text')})", failures)
        with signal_state.lock:
            signal_state.signal_requests = []

        # High SoC trigger (85%)
        mock_high_battery = notif_addon / "state" / "mock_high.json"
        mock_high_battery.write_text(
            '{"data":{"type":"Car","id":"VF1AG000012345678","attributes":{"timestamp":"2026-11-09T10:00:00Z","batteryLevel":85,"batteryAutonomy":250,"plugStatus":1,"chargingStatus":1.0}}}'
        )
        r_env["RENAULT_MOCK_BATTERY_JSON"] = str(mock_high_battery)
        subprocess.run(["sh", str(notif_addon / "plugins.d" / "20_renault_zoe.sh")],
                       env=r_env, capture_output=True, text=True, timeout=10)
        wait_until(lambda: bool(signal_state.signal_requests))
        check(len(signal_state.signal_requests) == 1, "Renault target SoC push notification sent", failures)
        if signal_state.signal_requests:
            q = parse_qs(urlparse(signal_state.signal_requests[0]).query)
            check("[RENAULT] Ladeziel erreicht: 85% (Ziel: 80%)" in q.get("text", [""])[0],
                  f"Renault high SoC message matches ({q.get('text')})", failures)
        with signal_state.lock:
            signal_state.signal_requests = []

        # 30d. Plugin end-to-end integration: CCU3 Health plugin notifications
        state_file_dc.write_text("0\n")
        ccu_notif_env_file = notif_addon / "config" / "plugins" / "ccu_health.env"
        ccu_notif_env_file.write_text(
            "CCU_NOTIFY_DC_ENABLED='1'\n"
            "CCU_NOTIFY_DC_THRESHOLD='80'\n"
        )
        ccu_notif_env_file.chmod(0o600)

        # Mock /proc sysinfo with Duty Cycle 85%
        mock_proc_dir = notif_addon / "proc"
        mock_proc_dir.mkdir(parents=True, exist_ok=True)
        (mock_proc_dir / "loadavg").write_text("0.10 0.15 0.20 1/100 12345\n")
        (mock_proc_dir / "meminfo").write_text("MemTotal: 1000000 kB\nMemFree: 500000 kB\nBuffers: 50000 kB\nCached: 200000 kB\n")
        (mock_proc_dir / "uptime").write_text("86400.00 80000.00\n")
        (mock_proc_dir / "dutycycle").write_text("dutycycle=85\n")

        c_env = dict(notif_env)
        c_env["CCU_HEALTH_PROC_DIR"] = str(mock_proc_dir)
        c_env["CCU_DUTYCYCLE_FILE"] = str(mock_proc_dir / "dutycycle")
        c_env["CCU_HEALTH_ENV"] = str(ccu_notif_env_file)
        subprocess.run(["sh", str(notif_addon / "plugins.d" / "10_ccu_health.sh")],
                       env=c_env, capture_output=True, text=True, timeout=10)
        wait_until(lambda: bool(signal_state.signal_requests))
        check(len(signal_state.signal_requests) == 1, "CCU3 Health duty cycle push notification sent", failures)
        if signal_state.signal_requests:
            q = parse_qs(urlparse(signal_state.signal_requests[0]).query)
            check("[CCU3] Duty Cycle hoch: 85% (Limit: 80%)" in q.get("text", [""])[0],
                  f"CCU3 Health DC message matches ({q.get('text')})", failures)
        with signal_state.lock:
            signal_state.signal_requests = []

        # 30e. Settings API persistence and atomic file writes
        st_get, cfg_get = parse_cgi(run_cgi(notif_addon, "GET", "config"))
        check(st_get == "200 OK", f"GET config returns 200 (got {st_get})", failures)
        check(cfg_get.get("renault_notify_low_enabled") is True, "GET reflects renault_notify_low_enabled", failures)
        check(cfg_get.get("renault_notify_low_soc") == 20, "GET reflects renault_notify_low_soc", failures)
        check(cfg_get.get("renault_notify_high_enabled") is True, "GET reflects renault_notify_high_enabled", failures)
        check(cfg_get.get("renault_notify_high_soc") == 80, "GET reflects renault_notify_high_soc", failures)
        check(cfg_get.get("ccu_notify_dc_enabled") is True, "GET reflects ccu_notify_dc_enabled", failures)
        check(cfg_get.get("ccu_notify_dc_threshold") == 80, "GET reflects ccu_notify_dc_threshold", failures)
        check(cfg_get.get("ccu_auto_ack_enabled") is False, "GET defaults ccu_auto_ack_enabled to False (opt-in)", failures)
        check(cfg_get.get("ccu_auto_ack_interval_min") == 120, "GET defaults ccu_auto_ack_interval_min to 120", failures)

        # POST update new values via settings.cgi
        st_post, cfg_post = parse_cgi(run_cgi(
            notif_addon,
            "POST",
            "settings",
            body=json.dumps({
                "renault_notify_low_enabled": True,
                "renault_notify_low_soc": 15,
                "renault_notify_high_enabled": True,
                "renault_notify_high_soc": 85,
                "ccu_notify_dc_enabled": True,
                "ccu_notify_dc_threshold": 75,
                "ccu_auto_ack_enabled": True,
                "ccu_auto_ack_interval_min": 90,
            })
        ))
        check(st_post == "200 OK", f"POST settings returns 200 (got {st_post})", failures)
        check(cfg_post.get("renault_notify_low_soc") == 15, "POST response returns new renault_notify_low_soc", failures)
        check(cfg_post.get("renault_notify_high_soc") == 85, "POST response returns new renault_notify_high_soc", failures)
        check(cfg_post.get("ccu_notify_dc_threshold") == 75, "POST response returns new ccu_notify_dc_threshold", failures)
        check(cfg_post.get("ccu_auto_ack_enabled") is True, "POST response returns ccu_auto_ack_enabled=True", failures)
        check(cfg_post.get("ccu_auto_ack_interval_min") == 90, "POST response returns ccu_auto_ack_interval_min=90", failures)

        check("RENAULT_NOTIFY_LOW_SOC='15'" in renault_notif_env_file.read_text(), "renault.env persisted low_soc=15", failures)
        check("RENAULT_NOTIFY_HIGH_SOC='85'" in renault_notif_env_file.read_text(), "renault.env persisted high_soc=85", failures)
        check((renault_notif_env_file.stat().st_mode & 0o777) == 0o600, "renault.env mode stays 600", failures)

        check("CCU_NOTIFY_DC_THRESHOLD='75'" in ccu_notif_env_file.read_text(), "ccu_health.env persisted dc_threshold=75", failures)
        check("CCU_AUTO_ACK_ENABLED='1'" in ccu_notif_env_file.read_text(), "ccu_health.env persisted auto_ack_enabled=1", failures)
        check("CCU_AUTO_ACK_INTERVAL_MIN='90'" in ccu_notif_env_file.read_text(), "ccu_health.env persisted auto_ack_interval_min=90", failures)
        check((ccu_notif_env_file.stat().st_mode & 0o777) == 0o600, "ccu_health.env mode stays 600", failures)

        # 30f. Validation guards: non-numeric and out-of-range thresholds rejected
        for bad_body, label in [
            ('{"renault_notify_low_soc": "abc"}', "non-numeric renault_notify_low_soc"),
            ('{"renault_notify_low_soc": 150}', "out-of-range renault_notify_low_soc > 100"),
            ('{"renault_notify_low_soc": -5}', "negative renault_notify_low_soc"),
            ('{"renault_notify_high_soc": "not-a-number"}', "non-numeric renault_notify_high_soc"),
            ('{"renault_notify_high_soc": 105}', "out-of-range renault_notify_high_soc > 100"),
            ('{"ccu_notify_dc_threshold": "bad"}', "non-numeric ccu_notify_dc_threshold"),
            ('{"ccu_notify_dc_threshold": -1}', "negative ccu_notify_dc_threshold"),
            ('{"ccu_notify_dc_threshold": 120}', "out-of-range ccu_notify_dc_threshold > 100"),
            ('{"ccu_notify_dc_enabled": "maybe"}', "non-boolean ccu_notify_dc_enabled"),
            ('{"ccu_auto_ack_enabled": "maybe"}', "non-boolean ccu_auto_ack_enabled"),
            ('{"ccu_auto_ack_interval_min": "bad"}', "non-numeric ccu_auto_ack_interval_min"),
            ('{"ccu_auto_ack_interval_min": 4}', "out-of-range ccu_auto_ack_interval_min < 5"),
            ('{"ccu_auto_ack_interval_min": 10081}', "out-of-range ccu_auto_ack_interval_min > 10080"),
            ('{"renault_notify_low_enabled": "invalid"}', "non-boolean renault_notify_low_enabled"),
        ]:
            st_err, res_err = parse_cgi(run_cgi(notif_addon, "POST", "settings", body=bad_body))
            check(st_err == "400 Bad Request" and res_err.get("ok") is False, f"settings API rejects {label} (got {st_err})", failures)

        # Stored values must remain completely unchanged after rejected payloads
        check("RENAULT_NOTIFY_LOW_SOC='15'" in renault_notif_env_file.read_text(), "rejected payloads leave renault.env unchanged", failures)
        check("CCU_NOTIFY_DC_THRESHOLD='75'" in ccu_notif_env_file.read_text(), "rejected payloads leave ccu_health.env unchanged", failures)
        check("CCU_AUTO_ACK_INTERVAL_MIN='90'" in ccu_notif_env_file.read_text(), "rejected payloads leave auto_ack_interval unchanged", failures)

        # 30f2. Runtime auto-ack execution and throttling against a mock ReGa server
        rega_hits = []
        class MockRegaHandler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length).decode("utf-8", "replace")
                rega_hits.append(body)
                resp = b"OK|1|2|3\r\n<xml></xml>\n"
                self.send_response(200)
                self.send_header("Content-Type", "text/xml")
                self.send_header("Content-Length", str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)
            def log_message(self, fmt, *args):
                pass

        rega_srv = ThreadingHTTPServer(("127.0.0.1", 0), MockRegaHandler)
        rega_thread = threading.Thread(target=rega_srv.serve_forever, daemon=True)
        rega_thread.start()
        try:
            rega_url = f"http://127.0.0.1:{rega_srv.server_address[1]}/tclrega.exe"
            ccu_ack_state = notif_addon / "state" / "plugins_ack_test"
            ccu_ack_state.mkdir(parents=True, exist_ok=True)
            ccu_ack_env = notif_addon / "config" / "plugins" / "ccu_health_ack_test.env"
            base_env = os.environ.copy()
            base_env.update({
                "CCU_HEALTH_ADDON_DIR": str(notif_addon),
                "CCU_HEALTH_STATE_DIR": str(ccu_ack_state),
                "CCU_HEALTH_ENV": str(ccu_ack_env),
                "CCU_DUTY_CYCLE_OVERRIDE": "21",
                "CCU_REGA_URL": rega_url,
            })

            # Disabled by default -> 0 ReGa calls
            ccu_ack_env.write_text("CCU_AUTO_ACK_ENABLED='0'\nCCU_AUTO_ACK_INTERVAL_MIN='120'\n")
            subprocess.run(["sh", str(ROOT / "plugins.d" / "10_ccu_health.sh")], env=base_env, check=True, capture_output=True)
            check(len(rega_hits) == 0, "auto-ack makes 0 ReGa calls when disabled", failures)

            # Enabled -> 1 ReGa call with AlReceipt & OPERATION_WRITE guard, writes stamp file
            ccu_ack_env.write_text("CCU_AUTO_ACK_ENABLED='1'\nCCU_AUTO_ACK_INTERVAL_MIN='120'\n")
            subprocess.run(["sh", str(ROOT / "plugins.d" / "10_ccu_health.sh")], env=base_env, check=True, capture_output=True)
            check(len(rega_hits) == 1, f"auto-ack makes 1 ReGa call when enabled (got {len(rega_hits)})", failures)
            if rega_hits:
                check("OPERATION_WRITE" in rega_hits[0] and "AlReceipt()" in rega_hits[0],
                      "auto-ack ReGa script checks OPERATION_WRITE before AlReceipt()", failures)
            check((ccu_ack_state / ".ccu_auto_ack_last").is_file(), "auto-ack writes timestamp stamp file", failures)

            # Immediate rerun -> throttled (still 1 ReGa call)
            subprocess.run(["sh", str(ROOT / "plugins.d" / "10_ccu_health.sh")], env=base_env, check=True, capture_output=True)
            check(len(rega_hits) == 1, f"auto-ack throttles reruns inside interval (got {len(rega_hits)})", failures)

            # Expired stamp -> runs again (2 ReGa calls)
            (ccu_ack_state / ".ccu_auto_ack_last").write_text("1000\n")
            subprocess.run(["sh", str(ROOT / "plugins.d" / "10_ccu_health.sh")], env=base_env, check=True, capture_output=True)
            check(len(rega_hits) == 2, f"auto-ack runs again after interval expires (got {len(rega_hits)})", failures)
        finally:
            rega_srv.shutdown()
            rega_srv.server_close()

        # 30g. UI & deployment coverage
        html_text = (ROOT / "web" / "index.html").read_text()
        app_js_text = (ROOT / "web" / "app.js").read_text()
        check('id="ccu-notify-settings"' in html_text, "index.html has CCU notify controls", failures)
        check('id="renault-notify-settings"' in html_text, "index.html has Renault notify controls", failures)
        check('id="ccu-notify-dc-enabled"' in html_text, "index.html has ccu-notify-dc-enabled switch", failures)
        check('id="ccu-auto-ack-enabled"' in html_text, "index.html has ccu-auto-ack-enabled switch", failures)
        check('id="ccu-auto-ack-interval-min"' in html_text, "index.html has ccu-auto-ack-interval-min input", failures)
        check('id="renault-notify-low-enabled"' in html_text, "index.html has renault-notify-low-enabled switch", failures)
        check('id="renault-notify-high-enabled"' in html_text, "index.html has renault-notify-high-enabled switch", failures)
        check("Warnung bei niedrigem SoC" in app_js_text, "app.js has German label Warnung bei niedrigem SoC", failures)
        check("Benachrichtigung bei Ladeziel" in app_js_text, "app.js has German label Benachrichtigung bei Ladeziel", failures)
        check("Duty-Cycle-Warnung" in app_js_text, "app.js has German label Duty-Cycle-Warnung", failures)
        check("Servicemeldungen automatisch bestätigen" in app_js_text, "app.js has German label Servicemeldungen automatisch bestätigen", failures)
        check("Auto-acknowledge service messages" in app_js_text, "app.js has English label Auto-acknowledge service messages", failures)
        check("lib/plugin_notify.sh" in (ROOT / "deploy.sh").read_text(), "deploy.sh stages lib/plugin_notify.sh", failures)
        check("ccu_health.env.example" in (ROOT / "deploy.sh").read_text(), "deploy.sh stages ccu_health.env.example", failures)

        # 30h. Weather & PV Forecast settings persistence via settings.cgi
        st_wf, cfg_wf = parse_cgi(run_cgi(
            notif_addon,
            "POST",
            "settings",
            body=json.dumps({
                "weather_city": "Muenster",
                "weather_lat": "51.96",
                "weather_lon": "7.62",
                "forecast_kwp": "12.5",
                "forecast_dec": "30",
                "forecast_az": "-15",
                "forecast_lat": "51.96",
                "forecast_lon": "7.62",
            }, ensure_ascii=False)
        ))
        check(st_wf == "200 OK", f"POST weather & forecast settings returns 200 (got {st_wf})", failures)
        check(cfg_wf.get("weather_city") == "Muenster", f"weather_city persisted (got {cfg_wf.get('weather_city')!r})", failures)
        check(cfg_wf.get("weather_lat") == "51.96", f"weather_lat persisted (got {cfg_wf.get('weather_lat')!r})", failures)
        check(cfg_wf.get("weather_lon") == "7.62", f"weather_lon persisted (got {cfg_wf.get('weather_lon')!r})", failures)
        check(cfg_wf.get("forecast_kwp") == "12.5", f"forecast_kwp persisted (got {cfg_wf.get('forecast_kwp')!r})", failures)
        check(cfg_wf.get("forecast_dec") == "30", f"forecast_dec persisted (got {cfg_wf.get('forecast_dec')!r})", failures)
        check(cfg_wf.get("forecast_az") == "-15", f"forecast_az persisted (got {cfg_wf.get('forecast_az')!r})", failures)
        check(cfg_wf.get("forecast_lat") == "51.96", f"forecast_lat persisted (got {cfg_wf.get('forecast_lat')!r})", failures)
        check(cfg_wf.get("forecast_lon") == "7.62", f"forecast_lon persisted (got {cfg_wf.get('forecast_lon')!r})", failures)

        print("\n31. CCU3 Contact & Tilt Sensors plugin (40_ccu_sensors.sh), mock ReGaHSS & injection guard")
        ccu_sens_plugin = ROOT / "plugins.d" / "40_ccu_sensors.sh"
        ccu_sens_example = ROOT / "config" / "plugins" / "ccu_sensors.env.example"
        check(ccu_sens_plugin.is_file(), "plugins.d/40_ccu_sensors.sh exists", failures)
        check((ccu_sens_plugin.stat().st_mode & 0o777) == 0o755, "40_ccu_sensors.sh has mode 755", failures)
        check(ccu_sens_example.is_file(), "config/plugins/ccu_sensors.env.example exists", failures)
        sh_n_cs = subprocess.run(["sh", "-n", str(ccu_sens_plugin)], capture_output=True, text=True)
        check(sh_n_cs.returncode == 0, "40_ccu_sensors.sh passes sh -n", failures)

        cs_addon = tmp / "ccu_sensors_test"
        cs_state = cs_addon / "state" / "plugins"
        cs_cfg_dir = cs_addon / "config" / "plugins"
        cs_state.mkdir(parents=True, exist_ok=True)
        cs_cfg_dir.mkdir(parents=True, exist_ok=True)
        cs_card = cs_state / "ccu_sensors.json"
        cs_plugins_env = cs_addon / "config" / "plugins.env"
        cs_env_file = cs_cfg_dir / "ccu_sensors.env"

        # Disabled by default -> exits 0, writes no card
        res_dis = subprocess.run(
            [str(ccu_sens_plugin)],
            env={**os.environ, "CCU_SENSORS_ADDON_DIR": str(cs_addon), "CCU_SENSORS_STATE_DIR": str(cs_state)},
            capture_output=True, text=True, timeout=10,
        )
        check(res_dis.returncode == 0, "disabled 40_ccu_sensors.sh exits 0", failures)
        check(not cs_card.exists(), "disabled 40_ccu_sensors.sh writes no card", failures)

        # Mock ReGaHSS HTTP server for /rega.exe
        mock_rega_state = {
            "BidCos-RF.KEQ0000000:1": {"name": "Terrassentür", "state": "false", "ts": "2026-11-24 09:15:00", "lowbat": "false"},
            "HmIP-RF.0000D000000000:1": {"name": "Garagentor", "state": "false", "ts": "2026-11-24 08:00:00", "lowbat": "false"},
        }

        class MockSensorRegaHandler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length).decode("utf-8", errors="replace")
                lines = []
                seen_idx = set()
                # Parse each channel query generated by 40_ccu_sensors.sh
                for m in re.finditer(r'SENSOR\|(\d+)\|', body):
                    idx = m.group(1)
                    if idx in seen_idx:
                        continue
                    seen_idx.add(idx)
                    # Determine whether explicit or short auto-detect
                    m_exp = re.search(rf'dpS{idx}=dom\.GetObject\("((?:BidCos-RF|HmIP-RF)\.[^"]+)\.STATE"\)', body)
                    m_short = re.search(rf'if{idx}="BidCos-RF";var dpS{idx}=dom\.GetObject\("BidCos-RF\.([^"]+)\.STATE"\)', body)
                    if m_short:
                        addr = m_short.group(1)
                        if f"BidCos-RF.{addr}" in mock_rega_state:
                            full = f"BidCos-RF.{addr}"
                        elif f"HmIP-RF.{addr}" in mock_rega_state:
                            full = f"HmIP-RF.{addr}"
                        else:
                            full = addr
                    elif m_exp:
                        full = m_exp.group(1)
                    else:
                        continue
                    if full in mock_rega_state:
                        d = mock_rega_state[full]
                        lines.append(f"SENSOR|{idx}|{full}|{d['name']}|{d['state']}|{d['ts']}|{d['lowbat']}")
                    else:
                        lines.append(f"SENSOR|{idx}|{full}||MISSING||0")
                resp = ("\n".join(lines) + "\n<xml><exec>/rega.exe</exec></xml>\n").encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)

            def log_message(self, format, *args):
                return

        mock_rega_srv = ThreadingHTTPServer(("127.0.0.1", 0), MockSensorRegaHandler)
        mock_rega_thread = threading.Thread(target=mock_rega_srv.serve_forever, daemon=True)
        mock_rega_thread.start()
        try:
            mock_rega_url = f"http://127.0.0.1:{mock_rega_srv.server_address[1]}/rega.exe"
            cs_plugins_env.write_text("PLUGIN_CCU_SENSORS='1'\n")

            # 31a. Single-channel stat card (closed, DE)
            cs_env_file.write_text('CCU_SENSOR_CHANNELS="BidCos-RF.KEQ0000000:1"\nCCU_SENSOR_TITLE=""\n')
            cs_run_env = {
                **os.environ,
                "CCU_SENSORS_ADDON_DIR": str(cs_addon),
                "CCU_SENSORS_STATE_DIR": str(cs_state),
                "CCU_SENSORS_ENV": str(cs_env_file),
                "SENTINELLA_PLUGINS_ENV": str(cs_plugins_env),
                "CCU_REGA_URL": mock_rega_url,
                "UI_LANGUAGE": "de",
            }
            r1 = subprocess.run([str(ccu_sens_plugin)], env=cs_run_env, capture_output=True, text=True, timeout=10)
            check(r1.returncode == 0, "1-channel closed run exits 0", failures)
            c1 = json.loads(cs_card.read_text())
            check(c1.get("id") == "ccu_sensors", "card id is ccu_sensors", failures)
            check(c1.get("layout") == "stat", f"1-channel layout is stat (got {c1.get('layout')})", failures)
            check(c1.get("title") == "Terrassentür", f"1-channel title resolved from ReGa (got {c1.get('title')!r})", failures)
            check(c1.get("status_color") == "green", "closed sensor has green status_color", failures)
            check(c1.get("primary", {}).get("value") == "ZU", f"DE closed value is ZU (got {c1.get('primary', {}).get('value')!r})", failures)
            sec1 = {m["label"]: m["value"] for m in c1.get("secondary_metrics", [])}
            check(sec1.get("LETZTE ÄNDERUNG") == "2026-11-24 09:15:00", "DE timestamp metric matches", failures)
            check(sec1.get("BATTERIE") == "OK", "DE battery metric is OK", failures)
            check(sec1.get("KANAL") == "BidCos-RF.KEQ0000000:1", "DE channel metric matches", failures)

            # 31b. Single-channel stat card (open + lowbat + title override, EN)
            mock_rega_state["BidCos-RF.KEQ0000000:1"]["state"] = "true"
            mock_rega_state["BidCos-RF.KEQ0000000:1"]["lowbat"] = "true"
            cs_env_file.write_text('CCU_SENSOR_CHANNELS="BidCos-RF.KEQ0000000:1"\nCCU_SENSOR_TITLE="PATIO DOOR"\n')
            cs_run_env["UI_LANGUAGE"] = "en"
            subprocess.run([str(ccu_sens_plugin)], env=cs_run_env, capture_output=True, text=True, timeout=10)
            c2 = json.loads(cs_card.read_text())
            check(c2.get("title") == "PATIO DOOR", f"CCU_SENSOR_TITLE overrides title (got {c2.get('title')!r})", failures)
            check(c2.get("status_color") == "red", "open sensor has red status_color", failures)
            check(c2.get("primary", {}).get("value") == "OPEN", "EN open value is OPEN", failures)
            sec2 = {m["label"]: m["value"] for m in c2.get("secondary_metrics", [])}
            check(sec2.get("BATTERY") == "LOW", f"EN lowbat is LOW (got {sec2.get('BATTERY')!r})", failures)

            # 31c. HmIP-RF fallback for short address (no prefix)
            cs_env_file.write_text('CCU_SENSOR_CHANNELS="0000D000000000:1"\nCCU_SENSOR_TITLE=""\n')
            subprocess.run([str(ccu_sens_plugin)], env=cs_run_env, capture_output=True, text=True, timeout=10)
            c3 = json.loads(cs_card.read_text())
            check(c3.get("title") == "Garagentor", f"HmIP-RF fallback resolved channel name (got {c3.get('title')!r})", failures)
            sec3 = {m["label"]: m["value"] for m in c3.get("secondary_metrics", [])}
            check(sec3.get("CHANNEL") == "HmIP-RF.0000D000000000:1", f"HmIP-RF fallback resolved full addr (got {sec3.get('CHANNEL')!r})", failures)

            # 31d. Multi-channel list layout (1 open + 1 closed)
            cs_env_file.write_text('CCU_SENSOR_CHANNELS="BidCos-RF.KEQ0000000:1,0000D000000000:1"\nCCU_SENSOR_TITLE=""\n')
            cs_run_env["UI_LANGUAGE"] = "de"
            subprocess.run([str(ccu_sens_plugin)], env=cs_run_env, capture_output=True, text=True, timeout=10)
            c4 = json.loads(cs_card.read_text())
            check(c4.get("layout") == "list", f"multi-channel layout is list (got {c4.get('layout')})", failures)
            check(c4.get("status_badge") == "1 OFFEN", f"multi-channel badge is '1 OFFEN' (got {c4.get('status_badge')!r})", failures)
            check(c4.get("status_color") == "red", "multi-channel with 1 open is red", failures)
            sec4 = {m["label"]: m["value"] for m in c4.get("secondary_metrics", [])}
            check(sec4.get("Terrassentür") == "OFFEN", "list row 1 shows OFFEN", failures)
            check(sec4.get("Garagentor") == "ZU", "list row 2 shows ZU", failures)

            # Multi-channel all closed -> ALLE ZU (green)
            mock_rega_state["BidCos-RF.KEQ0000000:1"]["state"] = "false"
            subprocess.run([str(ccu_sens_plugin)], env=cs_run_env, capture_output=True, text=True, timeout=10)
            c5 = json.loads(cs_card.read_text())
            check(c5.get("status_badge") == "ALLE ZU", f"all closed badge is 'ALLE ZU' (got {c5.get('status_badge')!r})", failures)
            check(c5.get("status_color") == "green", "all closed list card is green", failures)

            # 31e. Stateful open-incident Signal alerts (window + dedupe + reset)
            (cs_addon / "lib").mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / "lib" / "notify_signal.sh", cs_addon / "lib" / "notify_signal.sh")
            (cs_addon / "lib" / "notify_signal.sh").chmod(0o700)
            cs_notify_env = cs_addon / ".env"
            cs_notify_env.write_text(
                'SIGNAL_ENABLED="true"\n'
                f'SIGNAL_PHONE="{DEFAULT_UUID}"\n'
                'SIGNAL_APIKEY="test-key"\n'
                f'SIGNAL_API_URL="http://127.0.0.1:{signal_port}/signal"\n'
                'SIGNAL_TIMEOUT="5"\n'
                'SIGNAL_RETRIES="1"\n'
            )
            cs_alert_state = cs_state / ".ccu_sensors_alert_state"
            cs_env_file.write_text(
                'CCU_SENSOR_CHANNELS="HmIP-RF.0000D000000000:1"\n'
                'CCU_SENSOR_TITLE=""\n'
                'CCU_SENSOR_ALERT_ENABLED=true\n'
                'CCU_SENSOR_ALERT_AFTER="20:00"\n'
                'CCU_SENSOR_ALERT_OPEN_MIN=0\n'
                'CCU_SENSOR_ALERT_NOTIFY_CLOSE=false\n'
            )
            cs_run_env["UI_LANGUAGE"] = "de"
            cs_run_env["SMA_MONITOR_ENV"] = str(cs_notify_env)
            mock_rega_state["HmIP-RF.0000D000000000:1"]["state"] = "true"

            tz_before, local_before = force_local_time(19, 30)
            mock_rega_state["HmIP-RF.0000D000000000:1"]["ts"] = (
                local_before.strftime("%Y-%m-%d 19:14:00")
            )
            signal_state.reset_requests()
            cs_alert_state.unlink(missing_ok=True)
            subprocess.run(
                [str(ccu_sens_plugin)], env={**cs_run_env, "TZ": tz_before},
                capture_output=True, text=True, timeout=15,
            )
            check(not signal_state.signal_requests,
                  "open sensor before alert window sends no Signal message", failures)
            check(not cs_alert_state.exists(),
                  "no alert marker before alert window", failures)

            tz_after, local_after = force_local_time(20, 30)
            mock_rega_state["HmIP-RF.0000D000000000:1"]["ts"] = (
                local_after.strftime("%Y-%m-%d 20:14:00")
            )
            signal_state.reset_requests()
            subprocess.run(
                [str(ccu_sens_plugin)], env={**cs_run_env, "TZ": tz_after},
                capture_output=True, text=True, timeout=15,
            )
            check(len(signal_state.signal_requests) == 1,
                  f"open sensor inside window sends one Signal message (got {len(signal_state.signal_requests)})",
                  failures)
            check(cs_alert_state.exists(), "alert marker persisted after dispatch", failures)
            if signal_state.signal_requests:
                q_alert = parse_qs(urlparse(signal_state.signal_requests[0]).query)
                alert_text = q_alert.get("text", [""])[0]
                check(alert_text == "Sentinella: Garagentor ist seit 20:14 offen.",
                      f"alert message contains sensor name and open time (got {alert_text!r})",
                      failures)

            subprocess.run(
                [str(ccu_sens_plugin)], env={**cs_run_env, "TZ": tz_after},
                capture_output=True, text=True, timeout=15,
            )
            check(len(signal_state.signal_requests) == 1,
                  "repeated poll while open does not duplicate the alert", failures)

            mock_rega_state["HmIP-RF.0000D000000000:1"]["state"] = "false"
            subprocess.run(
                [str(ccu_sens_plugin)], env={**cs_run_env, "TZ": tz_after},
                capture_output=True, text=True, timeout=15,
            )
            check(not cs_alert_state.exists(), "alert marker cleared after sensor closes", failures)
            check(len(signal_state.signal_requests) == 1,
                  "closing without notify-close sends no extra message", failures)
        finally:
            mock_rega_srv.shutdown()
            mock_rega_srv.server_close()

        # 31e. plugin_manager.cgi clears .disabled & pre-seeds SETUP card on enable
        pm_cs_addon = tmp / "pm_ccu_sensors"
        (pm_cs_addon / "state" / "plugins").mkdir(parents=True)
        (pm_cs_addon / "plugins.d").mkdir(parents=True)
        disabled_marker = pm_cs_addon / "plugins.d" / "40_ccu_sensors.sh.disabled"
        disabled_marker.write_text("")
        cs_enable_payload = '{"id":"40_ccu_sensors","enabled":true}'
        res_pm_cs = subprocess.run(
            ["sh", str(ROOT / "web" / "api" / "plugin_manager.cgi")],
            input=cs_enable_payload,
            env={
                **os.environ,
                "REQUEST_METHOD": "POST",
                "CONTENT_TYPE": "application/json",
                "CONTENT_LENGTH": str(len(cs_enable_payload)),
                "SMA_MONITOR_ADDON_DIR": str(pm_cs_addon),
            },
            capture_output=True, text=True, timeout=10,
        )
        st_pm_cs, pm_cs_json = parse_cgi(res_pm_cs)
        check(pm_cs_json.get("ok") is True and pm_cs_json["plugins"].get("40_ccu_sensors") is True,
              "plugin_manager.cgi enables 40_ccu_sensors", failures)
        check(not disabled_marker.exists(), "plugin_manager.cgi clears .disabled marker on enable", failures)
        seeded_card = pm_cs_addon / "state" / "plugins" / "ccu_sensors.json"
        check(seeded_card.is_file(), "plugin_manager.cgi pre-seeds ccu_sensors.json on enable", failures)
        if seeded_card.is_file():
            sc = json.loads(seeded_card.read_text())
            check(sc.get("status_badge") == "SETUP", f"pre-seeded card has SETUP badge (got {sc.get('status_badge')!r})", failures)

        # 31f. config.cgi persistence & ReGa injection rejection
        st_cs_post, res_cs_post = parse_cgi(run_cgi(
            notif_addon, "POST", "settings",
            body=json.dumps({
                "ccu_sensor_channels": "BidCos-RF.KEQ0000000:1, HmIP-RF.0000D000000000:1",
                "ccu_sensor_title": "Fenster",
                "ccu_sensor_alert_enabled": True,
                "ccu_sensor_alert_after": "21:30",
                "ccu_sensor_alert_open_min": 15,
            }),
        ))
        check(st_cs_post == "200 OK", f"POST ccu_sensor settings returns 200 (got {st_cs_post})", failures)
        check(res_cs_post.get("ccu_sensor_channels") == "BidCos-RF.KEQ0000000:1,HmIP-RF.0000D000000000:1",
              f"ccu_sensor_channels normalized & persisted (got {res_cs_post.get('ccu_sensor_channels')!r})", failures)
        check(res_cs_post.get("ccu_sensor_title") == "Fenster", "ccu_sensor_title persisted", failures)
        check(res_cs_post.get("ccu_sensor_alert_enabled") is True,
              "ccu_sensor_alert_enabled persisted", failures)
        check(res_cs_post.get("ccu_sensor_alert_after") == "21:30",
              f"ccu_sensor_alert_after persisted (got {res_cs_post.get('ccu_sensor_alert_after')!r})", failures)
        check(res_cs_post.get("ccu_sensor_alert_open_min") == 15,
              f"ccu_sensor_alert_open_min persisted (got {res_cs_post.get('ccu_sensor_alert_open_min')!r})", failures)

        for inj_payload, inj_label in [
            ('{"ccu_sensor_channels": "BidCos-RF.KEQ0000000:1\\\");system.Exec(\\\"id\\\");"}', "ReGa quote+exec injection"),
            ('{"ccu_sensor_channels": "KEQ0000000:1;rm -rf /"}', "semicolon injection"),
            ('{"ccu_sensor_channels": "$(id):1"}', "subshell injection"),
            ('{"ccu_sensor_channels": "BidCos-RF.KEQ0000000"}', "missing channel index"),
            ('{"ccu_sensor_title": "Bad\\"Title"}', "quote in ccu_sensor_title"),
            ('{"ccu_sensor_alert_after": "25:00"}', "invalid alert time"),
            ('{"ccu_sensor_alert_after": "8:00"}', "non-padded alert time"),
            ('{"ccu_sensor_alert_open_min": 1441}', "alert delay above 1440"),
            ('{"ccu_sensor_alert_open_min": -1}', "negative alert delay"),
            ('{"ccu_sensor_alert_enabled": "maybe"}', "invalid alert boolean"),
        ]:
            st_inj, res_inj = parse_cgi(run_cgi(notif_addon, "POST", "settings", body=inj_payload))
            check(st_inj == "400 Bad Request" and res_inj.get("ok") is False,
                  f"config.cgi rejects {inj_label} (got {st_inj})", failures)

        # Verify UI wiring
        check('id="plugin-toggle-40_ccu_sensors"' in html_text, "index.html has 40_ccu_sensors toggle", failures)
        check('id="ccu-sensor-channels"' in html_text, "index.html has ccu-sensor-channels input", failures)
        check('id="ccu-sensor-title"' in html_text, "index.html has ccu-sensor-title input", failures)
        check('id="ccu-sensor-alert-enabled"' in html_text, "index.html has ccu-sensor-alert-enabled toggle", failures)
        check('id="ccu-sensor-alert-after"' in html_text and 'type="time"' in html_text,
              "index.html has CCU alert time input", failures)
        check('id="ccu-sensor-alert-open-min"' in html_text,
              "index.html has CCU minimum-open-minutes input", failures)
        check("CCU3 Sensoren" in app_js_text and "CCU3 Sensors" in app_js_text,
              "app.js has EN & DE labels for CCU3 Sensors", failures)
        check("ccuSensorAlertAfter" in app_js_text and "ccu_sensor_alert_after" in app_js_text,
              "app.js wires the CCU alert window setting", failures)

        print("\n32. Time-based history retention & CCU3 rc.d cron persistence")
        # 32a. History retention: 24h window, custom HISTORY_WINDOW_HOURS, and 720-entry cap
        hist_addon = make_addon(tmp, sma_port, rega_port, name="hist_addon")
        hist_state = hist_addon / "state"
        hist_state.mkdir(parents=True, exist_ok=True)
        hist_csv = hist_state / "history.csv"
        now_ts = int(time.time())
        stale_25h = now_ts - 90000
        stale_24h_plus = now_ts - 86405
        fresh_1h = now_ts - 3600
        fresh_10m = now_ts - 600
        hist_csv.write_text(
            f"{stale_25h},40\n"
            f"{stale_24h_plus},45\n"
            f"{fresh_1h},80\n"
            f"{fresh_10m},85\n"
        )
        hist_csv.chmod(0o600)
        with sma_state.lock:
            sma_state.soc = 88
        res_hist = run_check(hist_addon)
        check(res_hist.returncode == 0, f"history retention run exits 0 (got {res_hist.returncode})", failures)
        kept_lines = [ln for ln in hist_csv.read_text().splitlines() if ln.strip()]
        kept_ts = [int(ln.split(",")[0]) for ln in kept_lines]
        check(stale_25h not in kept_ts and stale_24h_plus not in kept_ts,
              "stale entries older than 24h pruned from history.csv", failures)
        check(fresh_1h in kept_ts and fresh_10m in kept_ts,
              "fresh entries within 24h retained in history.csv", failures)
        check(len(kept_lines) == 3, f"history.csv has 3 entries after pruning (got {len(kept_lines)})", failures)
        check(not (hist_state / "history.csv.tmp").exists() and not (hist_state / "history.csv.tail.tmp").exists(),
              "atomic history write leaves no .tmp files behind", failures)
        st_hist = read_status(hist_addon)
        st_hist_ts = [p["t"] for p in st_hist.get("history", [])]
        check(stale_25h not in st_hist_ts and fresh_1h in st_hist_ts and len(st_hist_ts) == 3,
              "status.json history matches pruned 24h window", failures)

        # Custom HISTORY_WINDOW_HOURS=2 prunes entries older than 2h
        env_path = hist_addon / ".env"
        env_path.write_text(env_path.read_text() + 'HISTORY_WINDOW_HOURS="2"\n')
        now_ts2 = int(time.time())
        stale_3h = now_ts2 - 10800
        fresh_30m = now_ts2 - 1800
        hist_csv.write_text(f"{stale_3h},50\n{fresh_30m},82\n")
        res_hist2 = run_check(hist_addon)
        check(res_hist2.returncode == 0, "custom HISTORY_WINDOW_HOURS=2 run exits 0", failures)
        kept_ts2 = [int(ln.split(",")[0]) for ln in hist_csv.read_text().splitlines() if ln.strip()]
        check(stale_3h not in kept_ts2 and fresh_30m in kept_ts2,
              "HISTORY_WINDOW_HOURS=2 prunes 3h-old entry and keeps 30m-old entry", failures)

        # 720-entry cap on fresh entries
        env_path.write_text(env_path.read_text().replace('HISTORY_WINDOW_HOURS="2"\n', 'HISTORY_WINDOW_HOURS="24"\n'))
        now_ts3 = int(time.time())
        seed_725 = "".join(f"{now_ts3 - 800 + i},{i % 101}\n" for i in range(725))
        hist_csv.write_text(seed_725)
        res_hist3 = run_check(hist_addon)
        check(res_hist3.returncode == 0, "720-cap run exits 0", failures)
        cap_lines = [ln for ln in hist_csv.read_text().splitlines() if ln.strip()]
        check(len(cap_lines) == 720, f"history.csv capped at 720 entries (got {len(cap_lines)})", failures)
        st_cap = read_status(hist_addon)
        check(len(st_cap.get("history", [])) == 720,
              f"status.json history capped at 720 entries (got {len(st_cap.get('history', []))})", failures)
        check(int(cap_lines[0].split(",")[0]) == now_ts3 - 800 + 6,
              "720-cap drops oldest entries and keeps newest", failures)

        # 32b. rc.d/sentinella idempotent cron restoration & deploy.sh wiring
        rcd_script = ROOT / "rc.d" / "sentinella"
        check(rcd_script.is_file(), "rc.d/sentinella exists", failures)
        check(bool(rcd_script.stat().st_mode & 0o111), "rc.d/sentinella is executable", failures)
        cron_file = tmp / "crontabs" / "root"
        cron_file.parent.mkdir(parents=True, exist_ok=True)
        cron_file.write_text("# existing system cron\n0 3 * * * /sbin/reboot\n")
        rcd_env = {
            **os.environ,
            "SENTINELLA_CRON_FILE": str(cron_file),
            "SENTINELLA_ADDON_DIR": "/usr/local/addons/sentinella",
        }
        res_rcd1 = subprocess.run([str(rcd_script), "start"], env=rcd_env, capture_output=True, text=True, timeout=10)
        check(res_rcd1.returncode == 0, f"rc.d/sentinella start exits 0 (got {res_rcd1.returncode})", failures)
        cron_text1 = cron_file.read_text()
        expected_cron = "*/2 * * * * /usr/local/addons/sentinella/bin/check_soc.sh >/dev/null 2>&1"
        check(cron_text1.count(expected_cron) == 1,
              "rc.d/sentinella start restores missing cron entry", failures)
        check("0 3 * * * /sbin/reboot" in cron_text1,
              "rc.d/sentinella start preserves existing cron entries", failures)

        res_rcd2 = subprocess.run([str(rcd_script), "start"], env=rcd_env, capture_output=True, text=True, timeout=10)
        check(res_rcd2.returncode == 0, "second rc.d/sentinella start exits 0", failures)
        cron_text2 = cron_file.read_text()
        check(cron_text2.count(expected_cron) == 1,
              "rc.d/sentinella start does not duplicate existing cron entry", failures)
        deploy_text = (ROOT / "deploy.sh").read_text()
        check('install -m 755 "$ROOT/rc.d/sentinella"' in deploy_text
              and "/usr/local/etc/config/rc.d" in deploy_text,
              "deploy.sh stages and installs rc.d/sentinella with mode 755", failures)

        # ------------------------------------------------------------------
        # 33. Default poll-time plugin execution & per-plugin throttling
        # ------------------------------------------------------------------
        print("\n33. Default poll-time plugin execution & per-plugin throttling")
        poll_addon = make_addon(tmp, sma.server_port, rega.server_port, name="poll_addon")
        poll_plugins_d = poll_addon / "plugins.d"
        poll_plugins_d.mkdir(parents=True, exist_ok=True)
        poll_marker = poll_addon / "state" / "poll_marker.log"
        probe_plugin = poll_plugins_d / "99_probe.sh"
        probe_plugin.write_text(
            "#!/bin/sh\n"
            f'printf "from_poll=%s\\n" "${{SENTINELLA_FROM_POLL:-unset}}" >> "{poll_marker}"\n'
        )
        probe_plugin.chmod(0o755)

        sma_state.reset_requests()
        sma_state.soc = 55
        clean_env = {k: v for k, v in os.environ.items() if k != "SENTINELLA_RUN_PLUGINS"}
        clean_env["SMA_MONITOR_ENV"] = str(poll_addon / ".env")
        res_poll_default = subprocess.run(
            [str(poll_addon / "bin" / "check_soc.sh")],
            env=clean_env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        check(res_poll_default.returncode == 0,
              f"check_soc.sh default poll exits 0 (got {res_poll_default.returncode})", failures)
        marker_lines = poll_marker.read_text().splitlines() if poll_marker.exists() else []
        check(marker_lines == ["from_poll=1"],
              f"check_soc.sh runs plugins by default with SENTINELLA_FROM_POLL=1 (got {marker_lines})",
              failures)

        # Opt-out via SENTINELLA_RUN_PLUGINS=0 skips plugin execution
        poll_marker.unlink(missing_ok=True)
        optout_env = dict(clean_env)
        optout_env["SENTINELLA_RUN_PLUGINS"] = "0"
        res_poll_optout = subprocess.run(
            [str(poll_addon / "bin" / "check_soc.sh")],
            env=optout_env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        check(res_poll_optout.returncode == 0 and not poll_marker.exists(),
              "SENTINELLA_RUN_PLUGINS=0 skips poll-time plugin execution", failures)

        # SMA read failure still runs plugins before exiting 1
        poll_marker.unlink(missing_ok=True)
        sma_state.reset_requests()
        sma_state.soc = None
        res_poll_sma_fail = subprocess.run(
            [str(poll_addon / "bin" / "check_soc.sh")],
            env=clean_env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        fail_marker_lines = poll_marker.read_text().splitlines() if poll_marker.exists() else []
        check(res_poll_sma_fail.returncode == 1 and fail_marker_lines == ["from_poll=1"],
              f"SMA failure exits 1 and still runs plugins (rc={res_poll_sma_fail.returncode}, marker={fail_marker_lines})",
              failures)
        sma_state.soc = 55

        # Renault poll throttling under SENTINELLA_FROM_POLL=1
        th_addon = tmp / "throttle_addon"
        (th_addon / "config" / "plugins").mkdir(parents=True, exist_ok=True)
        (th_addon / "state" / "plugins").mkdir(parents=True, exist_ok=True)
        (th_addon / "config" / "plugins.env").write_text(
            "PLUGIN_WEATHER='1'\nPLUGIN_RENAULT_ZOE='1'\nPLUGIN_FORECAST_SOLAR='1'\nPLUGIN_TIBBER='1'\n"
        )
        (th_addon / "config" / "plugins" / "renault.env").write_text(
            'RENAULT_USER="test@example.com"\nRENAULT_PASS="secret"\nRENAULT_VIN="VF1AG000012345678"\n'
        )
        (th_addon / "config" / "plugins" / "weather.env").write_text(
            'WEATHER_CITY="Dortmund"\nWEATHER_LAT="51.51"\nWEATHER_LON="7.46"\nWEATHER_AUTO_LOCATION="0"\n'
        )
        (th_addon / "config" / "plugins" / "forecast_solar.env").write_text(
            'FORECAST_LAT="51.51"\nFORECAST_LON="7.46"\nFORECAST_DEC="35"\nFORECAST_AZ="0"\nFORECAST_KWP="10"\n'
        )
        (th_addon / "config" / "plugins" / "tibber.env").write_text(
            'TARIFF_ENABLED="true"\nTARIFF_PROVIDER="awattar_de"\nTARIFF_INTERVAL="900"\n'
        )
        mock_rn_json = th_addon / "mock_rn.json"
        mock_rn_json.write_text('{"data":{"attributes":{"batteryLevel":42,"batteryAutonomy":120,"plugStatus":0,"chargingStatus":0.0}}}')
        rn_card = th_addon / "state" / "plugins" / "renault_zoe.json"
        rn_stamp = th_addon / "state" / "plugins" / ".renault_last_poll"
        rn_base_env = {
            **os.environ,
            "RENAULT_ADDON_DIR": str(th_addon),
            "RENAULT_ENV": str(th_addon / "config" / "plugins" / "renault.env"),
            "SENTINELLA_PLUGINS_ENV": str(th_addon / "config" / "plugins.env"),
            "RENAULT_MOCK_BATTERY_JSON": str(mock_rn_json),
            "SENTINELLA_FROM_POLL": "1",
        }
        res_rn1 = subprocess.run([str(ROOT / "plugins.d" / "20_renault_zoe.sh")],
                                 env=rn_base_env, capture_output=True, text=True, timeout=10)
        check(res_rn1.returncode == 0 and rn_card.exists() and rn_stamp.exists()
              and json.loads(rn_card.read_text())["primary"]["value"] == 42,
              "20_renault_zoe.sh runs first poll when card missing and records stamp", failures)

        mock_rn_json.write_text('{"data":{"attributes":{"batteryLevel":99,"batteryAutonomy":300,"plugStatus":1,"chargingStatus":1.0}}}')
        res_rn2 = subprocess.run([str(ROOT / "plugins.d" / "20_renault_zoe.sh")],
                                 env=rn_base_env, capture_output=True, text=True, timeout=10)
        check(res_rn2.returncode == 0 and json.loads(rn_card.read_text())["primary"]["value"] == 42,
              "20_renault_zoe.sh throttles repeat SENTINELLA_FROM_POLL=1 run inside interval", failures)

        rn_direct_env = {k: v for k, v in rn_base_env.items() if k != "SENTINELLA_FROM_POLL"}
        res_rn3 = subprocess.run([str(ROOT / "plugins.d" / "20_renault_zoe.sh")],
                                 env=rn_direct_env, capture_output=True, text=True, timeout=10)
        check(res_rn3.returncode == 0 and json.loads(rn_card.read_text())["primary"]["value"] == 99,
              "20_renault_zoe.sh direct run bypasses poll throttle", failures)

        mock_rn_json.write_text('{"data":{"attributes":{"batteryLevel":77,"batteryAutonomy":220,"plugStatus":0,"chargingStatus":0.0}}}')
        rn_stamp.write_text(str(int(time.time()) - 901) + "\n")
        res_rn4 = subprocess.run([str(ROOT / "plugins.d" / "20_renault_zoe.sh")],
                                 env=rn_base_env, capture_output=True, text=True, timeout=10)
        check(res_rn4.returncode == 0 and json.loads(rn_card.read_text())["primary"]["value"] == 77,
              "20_renault_zoe.sh refreshes once poll interval has elapsed", failures)

        # Weather throttling under SENTINELLA_FROM_POLL=1
        mock_w_json = th_addon / "mock_weather.json"
        mock_w_json.write_text('{"current":{"temperature_2m":11.5,"relative_humidity_2m":60,"weather_code":0,"wind_speed_10m":8},"daily":{"temperature_2m_min":[6],"temperature_2m_max":[15]}}')
        w_card = th_addon / "state" / "plugins" / "weather.json"
        w_base_env = {
            **os.environ,
            "WEATHER_ADDON_DIR": str(th_addon),
            "WEATHER_ENV": str(th_addon / "config" / "plugins" / "weather.env"),
            "SENTINELLA_PLUGINS_ENV": str(th_addon / "config" / "plugins.env"),
            "WEATHER_MOCK_JSON": str(mock_w_json),
            "SENTINELLA_FROM_POLL": "1",
        }
        res_w1 = subprocess.run([str(ROOT / "plugins.d" / "15_weather.sh")],
                                env=w_base_env, capture_output=True, text=True, timeout=10)
        check(res_w1.returncode == 0 and w_card.exists()
              and json.loads(w_card.read_text())["primary"]["value"] == "11.5",
              "15_weather.sh runs first poll when card missing", failures)
        mock_w_json.write_text('{"current":{"temperature_2m":24.0,"relative_humidity_2m":40,"weather_code":0,"wind_speed_10m":5},"daily":{"temperature_2m_min":[12],"temperature_2m_max":[26]}}')
        res_w2 = subprocess.run([str(ROOT / "plugins.d" / "15_weather.sh")],
                                env=w_base_env, capture_output=True, text=True, timeout=10)
        check(res_w2.returncode == 0 and json.loads(w_card.read_text())["primary"]["value"] == "11.5",
              "15_weather.sh throttles repeat SENTINELLA_FROM_POLL=1 run inside interval", failures)

        # Forecast, tariff & Shelly throttling under SENTINELLA_FROM_POLL=1 (HTTP hit counter)
        (th_addon / "config" / "plugins.env").write_text(
            "PLUGIN_WEATHER='1'\nPLUGIN_RENAULT_ZOE='1'\nPLUGIN_FORECAST_SOLAR='1'\nPLUGIN_TIBBER='1'\nPLUGIN_SHELLY_EM='1'\n"
        )
        class ThrottleCountHandler(BaseHTTPRequestHandler):
            hits = 0
            def log_message(self, format, *args):
                pass
            def do_GET(self):
                type(self).hits += 1
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                if "awattar" in self.path:
                    now_ms = (int(time.time()) // 3600) * 3600000
                    body = json.dumps({"data": [{"start_timestamp": now_ms, "marketprice": 120.0}]})
                elif "Shelly.GetStatus" in self.path:
                    body = json.dumps({"total_act_power": 420.5})
                else:
                    body = json.dumps({"result": {"watt_hours_day": {"2026-12-25": 5000, "2026-12-26": 8000}}})
                self.wfile.write(body.encode())

        th_server = ThreadingHTTPServer(("127.0.0.1", 0), ThrottleCountHandler)
        th_thread = threading.Thread(target=th_server.serve_forever, daemon=True)
        th_thread.start()
        try:
            fc_env = {
                **os.environ,
                "FORECAST_ADDON_DIR": str(th_addon),
                "FORECAST_SOLAR_ENV": str(th_addon / "config" / "plugins" / "forecast_solar.env"),
                "SENTINELLA_PLUGINS_ENV": str(th_addon / "config" / "plugins.env"),
                "FORECAST_API_URL": f"http://127.0.0.1:{th_server.server_port}/estimate",
                "SENTINELLA_FROM_POLL": "1",
            }
            subprocess.run([str(ROOT / "plugins.d" / "30_forecast_solar.sh")], env=fc_env, timeout=10, check=True)
            subprocess.run([str(ROOT / "plugins.d" / "30_forecast_solar.sh")], env=fc_env, timeout=10, check=True)
            check(ThrottleCountHandler.hits == 1,
                  f"30_forecast_solar.sh throttles second SENTINELLA_FROM_POLL=1 call (hits={ThrottleCountHandler.hits})",
                  failures)

            tib_env = {
                **os.environ,
                "TIBBER_ADDON_DIR": str(th_addon),
                "SENTINELLA_PLUGINS_ENV": str(th_addon / "config" / "plugins.env"),
                "AWATTAR_API_URL": f"http://127.0.0.1:{th_server.server_port}/awattar",
                "SENTINELLA_FROM_POLL": "1",
            }
            subprocess.run([str(ROOT / "plugins.d" / "35_tibber.sh")], env=tib_env, timeout=10, check=True)
            subprocess.run([str(ROOT / "plugins.d" / "35_tibber.sh")], env=tib_env, timeout=10, check=True)
            check(ThrottleCountHandler.hits == 2,
                  f"35_tibber.sh throttles second SENTINELLA_FROM_POLL=1 call (hits={ThrottleCountHandler.hits})",
                  failures)

            (th_addon / "config" / "plugins" / "shelly_em.env").write_text(
                f'SHELLY_ENABLED="true"\nSHELLY_BASE_URL="http://127.0.0.1:{th_server.server_port}"\nSHELLY_INTERVAL=300\n'
            )
            sh_env = {
                **os.environ,
                "SHELLY_ADDON_DIR": str(th_addon),
                "SENTINELLA_PLUGINS_ENV": str(th_addon / "config" / "plugins.env"),
                "SENTINELLA_FROM_POLL": "1",
            }
            subprocess.run([str(ROOT / "plugins.d" / "25_shelly_em.sh")], env=sh_env, timeout=10, check=True)
            subprocess.run([str(ROOT / "plugins.d" / "25_shelly_em.sh")], env=sh_env, timeout=10, check=True)
            check(ThrottleCountHandler.hits == 3,
                  f"25_shelly_em.sh throttles second SENTINELLA_FROM_POLL=1 call (hits={ThrottleCountHandler.hits})",
                  failures)
        finally:
            th_server.shutdown()
            th_server.server_close()

        # ------------------------------------------------------------------
        # 34. HomeKit Bridge (HAP) CGI, security, lifecycle & packaging
        # ------------------------------------------------------------------
        print("\n34. HomeKit Bridge (HAP) CGI, security, lifecycle & packaging")
        hk_addon = make_addon(tmp, sma.server_port, rega.server_port, name="hk_addon")
        hk_state = hk_addon / "state" / "hap"
        hk_pairings = hk_state / "pairings"
        hk_run = tmp / "hk_run"
        hk_pairings.mkdir(parents=True, exist_ok=True)
        hk_run.mkdir(parents=True, exist_ok=True)
        (hk_addon / "config").mkdir(parents=True, exist_ok=True)
        (hk_addon / "config" / "plugins.env").write_text("PLUGIN_HOMEKIT='0'\n")

        # Seed fake config with sensitive Ed25519 key material + fake pairing LTPK.
        secret_ed = "SUPER_SECRET_ED25519_PRIVATE_KEY_MATERIAL"
        secret_ltpk = "SUPER_SECRET_CONTROLLER_LTPK_KEY"
        (hk_state / "config.json").write_text(json.dumps({
            "pin": {"pin": [4, 7, 2, 9, 1, 5, 8, 3]},
            "name": "Sentinella",
            "port": 32000,
            "configuration_number": 7,
            "setup_id": "ABCD",
            "device_ed25519_keypair": {"secret": secret_ed, "public": "PUB_KEY"},
        }))
        (hk_pairings / "11111111-1111-1111-1111-111111111111.json").write_text(
            json.dumps({"id": "11111111-1111-1111-1111-111111111111", "public_key": secret_ltpk})
        )
        (hk_state / "aid_map.json").write_text(json.dumps({"map": {"HmIP-RF.0001:1": 2}}))

        hk_env = {
            **os.environ,
            "SENTINELLA_ADDON_DIR": str(hk_addon),
            "SENTINELLA_HAP_STATE_DIR": str(hk_state),
            "SENTINELLA_HAP_RUN_DIR": str(hk_run),
            "SENTINELLA_HAP_BIN": str(hk_addon / "bin" / "sentinella-hap"),
            "SENTINELLA_HAP_RCD": str(ROOT / "rc.d" / "sentinella-hap"),
            "SENTINELLA_PLUGINS_ENV": str(hk_addon / "config" / "plugins.env"),
            "CCU_REGA_URL": f"http://127.0.0.1:{rega.server_port}/rega.exe",
        }

        def run_hk_cgi(method="GET", query="", body=None, extra_env=None):
            env = {**hk_env, "REQUEST_METHOD": method, "QUERY_STRING": query}
            inp = b""
            if body is not None:
                inp = body.encode("utf-8") if isinstance(body, str) else body
                env["CONTENT_LENGTH"] = str(len(inp))
                env["CONTENT_TYPE"] = "application/json"
            if extra_env:
                env.update(extra_env)
            res = subprocess.run(
                [str(ROOT / "web" / "api" / "homekit.cgi")],
                input=inp,
                env=env,
                capture_output=True,
                timeout=10,
            )
            raw = res.stdout.decode("utf-8", errors="replace")
            head, _, payload = raw.partition("\r\n\r\n")
            if not payload:
                head, _, payload = raw.partition("\n\n")
            return head, json.loads(payload) if payload.strip() else {}, raw

        # 34a. plugin_manager.cgi defaults homekit to false & rejects missing binary with 409
        pm_get = subprocess.run(
            [str(ROOT / "web" / "api" / "plugin_manager.cgi")],
            env={**hk_env, "REQUEST_METHOD": "GET", "SMA_MONITOR_ADDON_DIR": str(hk_addon)},
            capture_output=True, text=True, timeout=10,
        )
        pm_json = json.loads(pm_get.stdout.split("\n\n", 1)[1])
        check(pm_json.get("plugins", {}).get("homekit") is False,
              "plugin_manager.cgi defaults homekit to false", failures)

        pm_body = json.dumps({"id": "homekit", "enabled": True}).encode()
        pm_post = subprocess.run(
            [str(ROOT / "web" / "api" / "plugin_manager.cgi")],
            input=pm_body,
            env={
                **hk_env,
                "REQUEST_METHOD": "POST",
                "SMA_MONITOR_ADDON_DIR": str(hk_addon),
                "CONTENT_TYPE": "application/json",
                "CONTENT_LENGTH": str(len(pm_body)),
                "HTTP_HOST": "ccu3.local",
                "HTTP_ORIGIN": "http://ccu3.local",
            },
            capture_output=True, timeout=10,
        )
        pm_post_txt = pm_post.stdout.decode("utf-8", errors="replace")
        check("409 Conflict" in pm_post_txt,
              "plugin_manager.cgi returns 409 when sentinella-hap binary is missing", failures)

        # 34b. GET status NEVER leaks Ed25519 keys or controller pairing LTPKs
        st_head, st_body, st_raw = run_hk_cgi("GET", "action=status")
        check(st_body.get("ok") is True and st_body.get("paired") is True
              and st_body.get("setup_code") == "472-91-583"
              and st_body.get("configuration_number") == 7
              and st_body.get("setup_uri", "").startswith("X-HM://")
              and st_body.get("installed") is False,
              f"homekit.cgi GET status returns safe public metadata (got {st_body})", failures)
        check(secret_ed not in st_raw and secret_ltpk not in st_raw and "ed25519" not in st_raw.lower(),
              "homekit.cgi never leaks Ed25519 private keys or pairing LTPKs", failures)

        # 34c. CSRF enforcement on POST
        csrf_head, _, _ = run_hk_cgi(
            "POST", "", json.dumps({"action": "reload"}),
            {"HTTP_HOST": "ccu3.local", "HTTP_ORIGIN": "http://evil.example"},
        )
        check("403 Forbidden" in csrf_head, "homekit.cgi rejects cross-origin Origin", failures)

        csrf_ref_head, _, _ = run_hk_cgi(
            "POST", "", json.dumps({"action": "reload"}),
            {"HTTP_HOST": "ccu3.local", "HTTP_REFERER": "http://evil.example/pwn.html"},
        )
        check("403 Forbidden" in csrf_ref_head, "homekit.cgi rejects cross-origin Referer", failures)

        csrf_hdr_head, _, _ = run_hk_cgi(
            "POST", "", json.dumps({"action": "reload"}),
            {"HTTP_HOST": "ccu3.local"},
        )
        check("403 Forbidden" in csrf_hdr_head,
              "homekit.cgi rejects POST without Origin/Referer/X-Requested-With", failures)

        csrf_ct_head, _, _ = run_hk_cgi(
            "POST", "", json.dumps({"action": "reload"}),
            {"CONTENT_TYPE": "text/plain", "HTTP_HOST": "ccu3.local", "HTTP_ORIGIN": "http://ccu3.local"},
        )
        check("400 Bad Request" in csrf_ct_head,
              "homekit.cgi rejects non-JSON Content-Type", failures)

        same_origin = {"HTTP_HOST": "ccu3.local", "HTTP_ORIGIN": "http://ccu3.local"}

        # 34d. ReGa injection & schema validation on save_whitelist
        for label, bad_ch in [
            ("ReGa injection", {"address": 'BidCos-RF.KEQ1:1");system.Exec("id");//', "name": "Bad", "kind": "contact"}),
            ("invalid interface", {"address": "VirtualDevices.INT0001:1", "name": "Bad", "kind": "outlet"}),
            ("path traversal", {"address": "HmIP-RF.../etc/passwd:1", "name": "Bad", "kind": "contact"}),
            ("invalid kind", {"address": "HmIP-RF.0001ABC:1", "name": "Garage", "kind": "garage_door_opener"}),
        ]:
            h, _, _ = run_hk_cgi("POST", "", json.dumps({"action": "save_whitelist", "channels": [bad_ch]}), same_origin)
            check("400 Bad Request" in h, f"homekit.cgi rejects {label}", failures)

        # > 149 accessories rejected
        too_many = [
            {"address": f"HmIP-RF.DEV{i:04d}:1", "name": f"Ch {i}", "kind": "contact", "dimmable": False}
            for i in range(150)
        ]
        tm_head, _, _ = run_hk_cgi("POST", "", json.dumps({"action": "save_whitelist", "channels": too_many}), same_origin)
        check("400 Bad Request" in tm_head, "homekit.cgi rejects > 149 accessories", failures)

        # Valid save_whitelist writes mode 600, deduplicates, coerces non-light dimmable=false
        good_payload = {
            "action": "save_whitelist",
            "channels": [
                {"address": "HmIP-RF.0001:1", "name": "Tor Garage", "kind": "contact", "dimmable": True},
                {"address": "BidCos-RF.KEQ0002:1", "name": "Rollo Galerie", "kind": "cover", "dimmable": False},
                {"address": "HmIP-RF.0001:1", "name": "Duplicate", "kind": "outlet", "dimmable": False},
                {"address": "HmIP-RF.0003:1", "name": "Deckenlicht", "kind": "light", "dimmable": True},
            ],
        }
        sv_head, sv_body, _ = run_hk_cgi("POST", "", json.dumps(good_payload), same_origin)
        wl_path = hk_state / "whitelist.json"
        check(sv_body.get("ok") is True and sv_body.get("exported") == 3
              and (wl_path.stat().st_mode & 0o777) == 0o600,
              "homekit.cgi save_whitelist persists deduped whitelist with mode 600", failures)
        saved_chs = {c["address"]: c for c in sv_body.get("channels", [])}
        check(saved_chs.get("HmIP-RF.0001:1", {}).get("dimmable") is False
              and saved_chs.get("HmIP-RF.0001:1", {}).get("name") == "Tor Garage"
              and saved_chs.get("HmIP-RF.0003:1", {}).get("dimmable") is True,
              "homekit.cgi preserves exact 1:1 names and clears dimmable on contact sensors", failures)

        # 34e. Symlink rejection: config.json symlink pointing at .env must not leak secrets
        env_secret_file = hk_addon / ".env"
        env_secret_file.write_text('{"setup_id":"LEAK","pin":"999-99-999"}\n')
        sym_cfg = hk_state / "config.json"
        real_cfg_backup = sym_cfg.read_text()
        sym_cfg.unlink()
        sym_cfg.symlink_to(env_secret_file)
        _, sym_body, sym_raw = run_hk_cgi("GET", "action=status")
        check("LEAK" not in sym_raw and sym_body.get("setup_id") != "LEAK",
              "homekit.cgi refuses to follow config.json symlink", failures)
        sym_cfg.unlink()
        sym_cfg.write_text(real_cfg_backup)

        # 34f. reset_pairing removes pairings + config.json while preserving whitelist + aid_map
        _, rst_body, _ = run_hk_cgi("POST", "", json.dumps({"action": "reset_pairing"}), same_origin)
        check(rst_body.get("ok") is True and rst_body.get("paired") is False
              and not (hk_state / "config.json").exists()
              and not list(hk_pairings.glob("*.json"))
              and (hk_state / "whitelist.json").exists()
              and (hk_state / "aid_map.json").exists(),
              "homekit.cgi reset_pairing clears keys/pairings while keeping whitelist & aid_map", failures)

        # 34g. build_addon.sh --with-hap bundles binary + rc.d/sentinella-hap with mode 755
        hap_dist = tmp / "hap-dist"
        fake_bin = tmp / "fake-sentinella-hap"
        fake_bin.write_text("#!/bin/sh\nexit 0\n")
        fake_bin.chmod(0o755)
        b_hap = subprocess.run(
            [str(ROOT / "tools" / "build_addon.sh"), "--with-hap", str(fake_bin)],
            env={**os.environ, "SENTINELLA_DIST_DIR": str(hap_dist)},
            capture_output=True, text=True, timeout=20,
        )
        check(b_hap.returncode == 0, f"build_addon.sh --with-hap succeeds (got {b_hap.returncode})", failures)
        hap_tars = list(hap_dist.glob("sentinella-*-with-hap.tar.gz"))
        check(len(hap_tars) == 1, "build_addon.sh --with-hap produces *-with-hap.tar.gz", failures)
        if hap_tars:
            hk_unpack = tmp / "hk-unpack"
            hk_unpack.mkdir(parents=True, exist_ok=True)
            subprocess.run(["tar", "-xzf", str(hap_tars[0]), "-C", str(hk_unpack)], check=True)
            check((hk_unpack / "bin" / "sentinella-hap").is_file()
                  and (hk_unpack / "rc.d" / "sentinella-hap").is_file()
                  and (hk_unpack / "web" / "homekit.html").is_file()
                  and (hk_unpack / "web" / "api" / "homekit.cgi").is_file(),
                  "with-hap archive contains binary, rc.d script, homekit.html, and homekit.cgi", failures)


    finally:
        sma.shutdown()
        rega.shutdown()
        sig.shutdown()
        fc.shutdown()
        rn.shutdown()
        sma.server_close()
        rega.server_close()
        sig.server_close()
        fc.server_close()
        rn.server_close()
        if not failures:
            shutil.rmtree(tmp, ignore_errors=True)

    print()
    if failures:
        print(f"FAILED: {len(failures)} check(s)")
        for failure in failures:
            print(f"  - {failure}")
        print(f"artifacts kept in {tmp}")
        return 1
    print("All integration checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
