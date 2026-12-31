#!/usr/bin/env python3
"""
VW T6 Digital Twin — Pi ignition watchdog.

Watches GPIO3 (physical pin 5) with internal pull-up:
  LOW  = ignition on
  HIGH = ignition off

If GPIO3 stays HIGH longer than TWIN_IGN_DELAY (default 180 s), shut down cleanly:
  1. stop the collector service
  2. SQLite WAL checkpoint
  3. final sync attempt (with timeout)
  4. systemctl poweroff

If ignition returns (LOW) within the delay: cancel the shutdown.

TWIN_IGN_DRYRUN=1  -> log only, no shutdown (for testing)
Logs to journald (logging to stdout/stderr, captured by systemd).

Installed but NOT enabled by install.sh — otherwise the Pi shuts down after
180 s without the test jumper.
"""

import os
import time
import logging
import subprocess
import threading

try:
    import RPi.GPIO as GPIO
except ImportError:
    GPIO = None

GPIO_PIN = int(os.environ.get("TWIN_IGN_GPIO", "3"))  # BCM 3 = physical pin 5
IGN_DELAY = float(os.environ.get("TWIN_IGN_DELAY", "180"))
IGN_DRYRUN = os.environ.get("TWIN_IGN_DRYRUN", "0") == "1"
COLLECTOR_SERVICE = os.environ.get("TWIN_COLLECTOR_SERVICE", "collector.service")
SYNC_SERVICE = os.environ.get("TWIN_SYNC_SERVICE", "sync.service")
SYNC_TIMEOUT = float(os.environ.get("TWIN_SYNC_TIMEOUT", "60"))
DB_PATH = os.environ.get("TWIN_DB", "/var/lib/twin/telemetry.db")
POLL_INTERVAL_S = float(os.environ.get("TWIN_IGN_POLL_INTERVAL", "2"))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("ignition_watch")

_state = {"timer": None, "high_since": None, "shutting_down": False}
_lock = threading.Lock()


def _cancel_timer():
    with _lock:
        t = _state["timer"]
        if t is not None:
            t.cancel()
            _state["timer"] = None


def _run_shutdown():
    with _lock:
        if _state["shutting_down"]:
            return
        _state["shutting_down"] = True
    log.warning("Ignition off for %.0fs — initiating clean shutdown", IGN_DELAY)

    # 1. stop collector
    try:
        subprocess.run(["/usr/bin/systemctl", "stop", COLLECTOR_SERVICE],
                       capture_output=True, timeout=15)
    except (OSError, subprocess.SubprocessError) as e:
        log.warning("Stopping the collector did not finish: %s", e)

    # 2. SQLite WAL checkpoint
    try:
        import sqlite3
        conn = sqlite3.connect(DB_PATH, timeout=10)
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.close()
        log.info("SQLite WAL checkpoint done")
    except Exception as e:
        log.warning("WAL checkpoint failed: %s", e)

    # 3. final sync attempt (with timeout)
    if not IGN_DRYRUN:
        log.info("Running final sync (timeout %ss)…", SYNC_TIMEOUT)
        try:
            subprocess.run(["/usr/bin/systemctl", "start", SYNC_SERVICE],
                           capture_output=True, timeout=SYNC_TIMEOUT)
        except (OSError, subprocess.SubprocessError) as e:
            # Must never prevent the poweroff; the rows stay on the Pi.
            log.warning("Final sync did not finish: %s", e)

    # 4. poweroff
    if IGN_DRYRUN:
        log.info("DRYRUN: would poweroff now (shutdown cancelled in dry-run)")
    else:
        log.error("Powering off now")
        subprocess.run(["/usr/bin/systemctl", "poweroff"], capture_output=True)


def _start_shutdown_timer():
    """Start (or restart) the shutdown timer if ignition is off."""
    with _lock:
        if _state["high_since"] is not None:
            return  # already timing a shutdown
        _state["high_since"] = time.time()
    log.info("Ignition off (GPIO3 HIGH). Shutdown in %.0fs unless ignition returns.",
             IGN_DELAY)
    t = threading.Timer(IGN_DELAY, _run_shutdown)
    with _lock:
        _state["timer"] = t
    t.start()


def _on_edge(channel):
    """Called on both rising and falling edges of GPIO3."""
    if GPIO is None:
        return
    level = GPIO.input(GPIO_PIN)  # HIGH = ignition off, LOW = ignition on
    if level:  # rising edge -> ignition went off
        _start_shutdown_timer()
    else:  # falling edge -> ignition back on
        _cancel_timer()
        with _lock:
            _state["high_since"] = None
            _state["shutting_down"] = False
        log.info("Ignition back on (GPIO3 LOW). Shutdown cancelled.")


def _poll_once():
    """Single poll iteration: fallback in case an edge is missed."""
    if GPIO is None:
        return
    level = GPIO.input(GPIO_PIN)
    with _lock:
        high_since = _state["high_since"]
        shutting_down = _state["shutting_down"]
    if level:  # HIGH = ignition off
        if high_since is None and not shutting_down:
            _start_shutdown_timer()
    else:  # LOW = ignition on
        if high_since is not None:
            _cancel_timer()
            with _lock:
                _state["high_since"] = None
                _state["shutting_down"] = False
            log.info("Ignition back on (GPIO3 LOW, poll). Shutdown cancelled.")


def _poll_loop():
    """Fallback: poll the pin periodically in case an edge is missed."""
    while True:
        try:
            _poll_once()
        except Exception as e:
            log.warning("GPIO poll failed: %s", e)
        time.sleep(POLL_INTERVAL_S)


def main():
    if GPIO is None:
        log.error("RPi.GPIO not available; ignition_watch disabled")
        return

    GPIO.setmode(GPIO.BCM)
    GPIO.setup(GPIO_PIN, GPIO.IN, pull_up_down=GPIO.PUD_UP)
    GPIO.add_event_detect(GPIO_PIN, GPIO.BOTH, callback=_on_edge, bouncetime=200)

    level = GPIO.input(GPIO_PIN)
    log.info("Ignition watch started on GPIO%d (pin 5), delay %.0fs, dryrun=%s",
             GPIO_PIN, IGN_DELAY, IGN_DRYRUN)
    if level:
        _start_shutdown_timer()  # already HIGH at startup: arm the timer

    # Start the poll fallback thread
    poll_thread = threading.Thread(target=_poll_loop, daemon=True)
    poll_thread.start()

    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass
    finally:
        GPIO.cleanup()


if __name__ == "__main__":
    main()
