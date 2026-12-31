#!/usr/bin/env python3
"""
VW T6 Digital Twin — Pi collector service.

Single service that merges GPS (real, via gpsd) and OBD (switchable via
TWIN_OBD_SOURCE=synthetic|elm327) into one SQLite DB
(/var/lib/twin/telemetry.db, same schema as before).

GPS is always read from gpsd (G-Mouse USB receiver). When there is no fix,
lat/lon are left empty but OBD values are still written.

OBD source is selected by TWIN_OBD_SOURCE in /etc/default/vw-t6-twin:
  synthetic  -> simulated values (no hardware needed, default for now)
  elm327     -> real ELM327 via python-OBD (Bluetooth rfcomm)
"""

import os
import re
import json
import time
import sqlite3
import logging
import threading
import random
import math
import subprocess
import shutil

try:
    import obd  # python-OBD
except ImportError:
    obd = None

try:
    import gpsd  # gpsd-py3
except ImportError:
    gpsd = None

DB_PATH = os.environ.get("TWIN_DB", "/var/lib/twin/telemetry.db")
OBD_SOURCE = os.environ.get("TWIN_OBD_SOURCE", "synthetic")
POLL_INTERVAL_S = float(os.environ.get("TWIN_OBD_INTERVAL", "5"))
GPS_INTERVAL_S = float(os.environ.get("TWIN_GPS_INTERVAL", "10"))
MOVE_MIN_KMH = float(os.environ.get("TWIN_MOVE_MIN_KMH", "5"))
DIAGNOSTIC_INTERVAL_S = float(os.environ.get("TWIN_DIAGNOSTIC_INTERVAL", "60"))

BASE_LAT = float(os.environ.get("TWIN_BASE_LAT", "48.1476"))
BASE_LON = float(os.environ.get("TWIN_BASE_LON", "11.5755"))

IDLE_RPM = 800.0
COOLANT_HOT_C = 91.0
CHARGE_V = 14.4
REST_V = 12.6
FUEL_PER_100KM = 6.5

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("collector")

SCHEMA = """
CREATE TABLE IF NOT EXISTS telemetry (
  ts INTEGER NOT NULL,
  source TEXT NOT NULL,
  rpm REAL, speed_kmh REAL, coolant_c REAL,
  battery_v REAL, fuel_pct REAL,
  lat REAL, lon REAL, alt_m REAL,
  PRIMARY KEY (ts, source)
);
"""
DIAGNOSTIC_SCHEMA = """
CREATE TABLE IF NOT EXISTS diagnostics (
  ts INTEGER NOT NULL,
  source TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('ok','unavailable','error')),
  mil INTEGER CHECK (mil IN (0,1)),
  codes_json TEXT,
  error TEXT,
  PRIMARY KEY (ts, source)
);
"""


def open_db(path):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    conn = sqlite3.connect(path, isolation_level=None, timeout=10)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute(SCHEMA)
    conn.execute(DIAGNOSTIC_SCHEMA)
    return conn


def store_diagnostics(conn, ts, status, codes=None, mil=None, error=None,
                      source="obd"):
    conn.execute(
        "INSERT OR REPLACE INTO diagnostics "
        "(ts, source, status, mil, codes_json, error) VALUES (?,?,?,?,?,?)",
        (ts, source, status, mil,
         json.dumps(codes) if codes is not None else None, error),
    )
    if status != "ok":
        log.error("stored DTC diagnostics %s: %s", status, error)


# ---------------------------------------------------------------------------
# Diagnostics (Mode 03 stored DTCs + STATUS/MIL) — ELM327 path only
# ---------------------------------------------------------------------------

def collect_diagnostics(conn, connection):
    """Read stored Mode 03 codes; never issue clear or actuator commands."""
    ts = int(time.time())
    try:
        command = obd.commands.GET_DTC
        if not connection.supports(command):
            store_diagnostics(conn, ts, "unavailable",
                              error="Stored DTC retrieval (Mode 03) is unsupported")
            return
        response = connection.query(command)
        if response.is_null() or response.value is None:
            store_diagnostics(conn, ts, "unavailable",
                              error="Stored DTC retrieval (Mode 03) returned no data")
            return
        if not isinstance(response.value, (list, tuple)):
            raise ValueError("Invalid stored DTC response")
        codes = []
        for item in response.value:
            if not isinstance(item, (list, tuple)) or len(item) != 2:
                raise ValueError("Invalid stored DTC entry")
            code, description = item
            if (not isinstance(code, str)
                    or not re.fullmatch(r"[PCBU][0-3][0-9A-F]{3}", code)
                    or (description is not None and not isinstance(description, str))):
                raise ValueError("Invalid stored DTC code or description")
            codes.append({"code": code, "description": description or ""})
    except Exception as exc:
        log.exception("Stored DTC retrieval failed")
        store_diagnostics(conn, ts, "error", error=str(exc))
        return

    mil = None
    try:
        status_command = obd.commands.STATUS
        if connection.supports(status_command):
            status = connection.query(status_command)
            if not status.is_null() and status.value is not None:
                value = getattr(status.value, "MIL", None)
                if isinstance(value, bool):
                    mil = value
                else:
                    log.warning("OBD STATUS returned no valid MIL flag")
            else:
                log.warning("OBD STATUS returned no data; MIL unavailable")
        else:
            log.warning("OBD STATUS unsupported; MIL unavailable")
    except Exception:
        log.exception("OBD STATUS failed; MIL unavailable")
    store_diagnostics(conn, ts, "ok", codes=codes, mil=mil)


# ---------------------------------------------------------------------------
# OBD worker — real ELM327 (python-OBD over Bluetooth rfcomm)
# ---------------------------------------------------------------------------

def obd_worker(conn):
    if obd is None:
        log.error("python-OBD not installed; obd worker disabled")
        store_diagnostics(conn, int(time.time()), "unavailable",
                          error="python-OBD is not installed")
        return
    while True:
        try:
            conn_obd = obd.OBD()  # auto-detects rfcomm0 after pairing
            if not conn_obd.is_connected():
                log.warning("OBD not connected, retrying in 15s")
                store_diagnostics(conn, int(time.time()), "unavailable",
                                  error="OBD is not connected")
                time.sleep(15)
                continue
            log.info("OBD connected: %s", conn_obd.port_name())
            cmds = [obd.commands.RPM, obd.commands.SPEED,
                    obd.commands.COOLANT_TEMP, obd.commands.ELM_VOLTAGE,
                    obd.commands.FUEL_LEVEL]
            next_diagnostics = 0.0
            while conn_obd.is_connected():
                if time.monotonic() >= next_diagnostics:
                    collect_diagnostics(conn, conn_obd)
                    next_diagnostics = time.monotonic() + DIAGNOSTIC_INTERVAL_S
                vals = {}
                for c in cmds:
                    r = conn_obd.query(c)
                    if not r.is_null() and r.value is not None:
                        v = r.value
                        vals[c.name.lower()] = getattr(v, "magnitude", v)
                ts = int(time.time())
                conn.execute(
                    "INSERT OR REPLACE INTO telemetry "
                    "(ts, source, rpm, speed_kmh, coolant_c, battery_v, fuel_pct) "
                    "VALUES (?,?,?,?,?,?,?)",
                    (ts, "obd",
                     vals.get("rpm"), vals.get("speed"),
                     vals.get("coolant_temp"), vals.get("elm_voltage"),
                     vals.get("fuel_level")),
                )
                time.sleep(POLL_INTERVAL_S)
            log.warning("OBD disconnected, reconnecting…")
            store_diagnostics(conn, int(time.time()), "unavailable",
                              error="OBD disconnected")
        except Exception as e:
            log.exception("obd worker: %s", e)
            store_diagnostics(conn, int(time.time()), "error", error=str(e))
            time.sleep(15)


# ---------------------------------------------------------------------------
# Synthetic OBD values (test data; used when TWIN_OBD_SOURCE=synthetic)
# ---------------------------------------------------------------------------

class Trip:
    """Fahr-State-Machine: parken → kalt → anfahren → fahrt → anhalten → parken."""

    def __init__(self):
        self.state = "parked"
        self.t_state = 0.0
        self._dur = 0.0
        self.rpm = 0.0
        self.speed = 0.0
        self.coolant = 20.0
        self.fuel = 78.0
        self.heading = random.uniform(0, 360)
        self.lat = BASE_LAT
        self.lon = BASE_LON
        self.moving = False
        self.battery = REST_V

    def _transition(self):
        nxt = {
            "parked": ("cold_start", 60),
            "cold_start": ("idle", 120),
            "idle": ("accelerate", 20),
            "accelerate": ("cruise", random.uniform(60, 180)),
            "cruise": ("decelerate", 12),
            "decelerate": ("idle", random.choice([120, 300])),
        }[self.state]
        self.state, self._dur = nxt
        self.t_state = 0.0

    def step(self, dt):
        self.t_state += dt
        if self.t_state >= self._dur:
            self._transition()

        if self.state == "parked":
            self.rpm = 0.0
            self.speed = 0.0
            self.moving = False
            self.coolant += (22.0 - self.coolant) * 0.002 * dt
            self.battery = REST_V + random.uniform(-0.05, 0.05)
            return

        self.battery = CHARGE_V + random.uniform(-0.15, 0.15)

        if self.state == "cold_start":
            self.rpm = min(IDLE_RPM + 400, self.rpm + 900 * dt)
            self.speed = 0.0
            self.moving = False
            self.coolant += (COOLANT_HOT_C - self.coolant) * 0.01 * dt
        elif self.state == "idle":
            self.rpm = IDLE_RPM + random.uniform(-25, 25)
            self.speed = max(0.0, self.speed - 12 * dt)
            self.moving = self.speed > MOVE_MIN_KMH
            self.coolant += (COOLANT_HOT_C - self.coolant) * 0.02 * dt
        elif self.state == "accelerate":
            self.speed = min(110.0, self.speed + 9 * dt)
            self.rpm = 1800 + (self.speed / 110.0) * 1800 + random.uniform(-60, 60)
            self.moving = True
            self.coolant += (95.0 - self.coolant) * 0.02 * dt
        elif self.state == "cruise":
            target = random.uniform(60, 110)
            self.speed += (target - self.speed) * 0.1 * dt
            self.speed = max(40.0, min(128.0, self.speed))
            self.rpm = 1300 + (self.speed / 128.0) * 1400 + random.uniform(-40, 40)
            self.moving = True
            self.coolant += (94.0 - self.coolant) * 0.01 * dt
        elif self.state == "decelerate":
            self.speed = max(0.0, self.speed - 14 * dt)
            self.rpm = max(IDLE_RPM + 100, 1300 - (128.0 - self.speed) / 128.0 * 900)
            self.moving = self.speed > MOVE_MIN_KMH
            self.coolant += (COOLANT_HOT_C - self.coolant) * 0.01 * dt

        if self.moving and self.speed > 0.5:
            self.heading = (self.heading + random.uniform(-2, 2)) % 360
            dkm = self.speed * dt / 3600.0
            rad = math.radians(self.heading)
            self.lat += dkm / 111.0 * math.sin(rad)
            self.lon += dkm / (111.0 * math.cos(math.radians(self.lat))) * math.cos(rad)

        if self.moving:
            self.fuel -= (FUEL_PER_100KM / 100.0) * (self.speed * dt / 3600.0) * 100.0 / 60.0
            self.fuel = max(8.0, min(99.0, self.fuel))

    @property
    def obd_row(self):
        return (self.rpm, self.speed, self.coolant, self.battery, self.fuel)

    @property
    def gps_row(self):
        return (self.speed, self.lat, self.lon, 510.0)


def pick_dtcs(t_now):
    codes = [{"code": "P0128",
              "description": "Coolant thermostat (coolant temperature below regulating temperature)",
              "component": "cooling"}]
    if (t_now // 3600) % 3 == 0:
        codes.append({"code": "P0456",
                      "description": "Evaporative emission control system leak (small)",
                      "component": "evap"})
    mil = 1
    return codes, mil


def synthetic_obd_worker(conn):
    trip = Trip()
    next_diag = 0.0
    log.info("SYNTHETIC OBD started (interval %ss). ALLE DATEN ERFUNDEN.", POLL_INTERVAL_S)
    while True:
        now = time.time()
        trip.step(POLL_INTERVAL_S)
        ts = int(now)
        rpm, speed, coolant, batt, fuel = trip.obd_row
        conn.execute(
            "INSERT OR REPLACE INTO telemetry "
            "(ts, source, rpm, speed_kmh, coolant_c, battery_v, fuel_pct) "
            "VALUES (?,?,?,?,?,?,?)",
            (ts, "synthetic", round(rpm, 1), round(speed, 1),
             round(coolant, 1), round(batt, 2), round(fuel, 1)),
        )
        if now >= next_diag:
            codes, mil = pick_dtcs(ts)
            store_diagnostics(conn, ts, "ok", codes=codes, mil=mil,
                              source="synthetic")
            next_diag = now + DIAGNOSTIC_INTERVAL_S
        time.sleep(POLL_INTERVAL_S)


# ---------------------------------------------------------------------------
# GPS worker — always real, via gpsd
# ---------------------------------------------------------------------------

def read_fix(pkt):
    """Return (speed_kmh, lat, lon, alt_m), or None without a GPS fix."""
    if pkt.mode < 2:
        return None
    lat, lon = pkt.position()
    alt = round(pkt.altitude(), 1) if pkt.mode >= 3 else None  # needs a 3D fix
    return round(pkt.speed() * 3.6, 1), lat, lon, alt

def gps_worker(conn):
    if gpsd is None:
        log.error("gpsd-py3 not installed; gps worker disabled")
        return
    had_fix = None
    while True:
        try:
            gpsd.connect()
            log.info("gpsd connected")
            while True:
                fix = read_fix(gpsd.get_current())
                if (fix is not None) != had_fix:
                    had_fix = fix is not None
                    log.info("GPS fix acquired" if had_fix
                             else "no GPS fix; storing no positions")
                if fix is not None:
                    conn.execute(
                        "INSERT OR REPLACE INTO telemetry "
                        "(ts, source, speed_kmh, lat, lon, alt_m) "
                        "VALUES (?,?,?,?,?,?)",
                        (int(time.time()), "gps", *fix),
                    )
                time.sleep(GPS_INTERVAL_S)
        except Exception as e:
            log.warning("gps worker: %s: %s", type(e).__name__, e)
            time.sleep(10)


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------

def run_worker(worker):
    # SQLite connections must be created in the thread that uses them.
    conn = open_db(DB_PATH)
    try:
        worker(conn)
    finally:
        conn.close()

def wait_for_clock_sync(retry_s=5, log_every_s=60):
    """Block until chrony reports a synchronised clock (GPS or internet)."""
    if shutil.which("chronyc") is None:
        log.warning("chronyc not installed; starting without clock check")
        return False
    last_log = None
    while True:
        try:
            result = subprocess.run(["chronyc", "waitsync", "1"],
                                    capture_output=True, timeout=30)
            if result.returncode == 0:
                log.info("clock synchronised")
                return True
        except (OSError, subprocess.SubprocessError) as exc:
            log.debug("chronyc failed: %s", exc)
        now = time.monotonic()
        if last_log is None or now - last_log >= log_every_s:
            log.warning("clock not synchronised yet; storing nothing")
            last_log = now
        time.sleep(retry_s)

def main():
    conn = open_db(DB_PATH)
    conn.close()
    log.info("DB at %s (OBD_SOURCE=%s)", DB_PATH, OBD_SOURCE)
    wait_for_clock_sync()
    obd_fn = obd_worker if OBD_SOURCE == "elm327" else synthetic_obd_worker
    threading.Thread(target=run_worker, args=(obd_fn,), daemon=True).start()
    threading.Thread(target=run_worker, args=(gps_worker,), daemon=True).start()
    while True:
        time.sleep(3600)


if __name__ == "__main__":
    main()
