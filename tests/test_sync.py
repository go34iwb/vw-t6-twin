import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, ROOT)

try:
    import psycopg2  # noqa: F401
except ImportError:  # validation can be tested without a database
    extras = types.ModuleType("psycopg2.extras")
    extras.execute_values = None
    pkg = types.ModuleType("psycopg2")
    pkg.extras = extras
    sys.modules.update({"psycopg2": pkg, "psycopg2.extras": extras})

from pi import ignition_watch, sync  # noqa: E402
from server import receive  # noqa: E402

NOW = int(time.time())


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = os.path.join(self.dir.name, "telemetry.db")
        self.db = sync.open_db(self.path)
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE telemetry (ts INTEGER, source TEXT, rpm REAL, "
                        "speed_kmh REAL, coolant_c REAL, battery_v REAL, fuel_pct REAL, "
                        "lat REAL, lon REAL, alt_m REAL, PRIMARY KEY (ts, source))")
        self.db.execute("CREATE TABLE diagnostics (ts INTEGER, source TEXT, status TEXT, "
                        "mil INTEGER, codes_json TEXT, error TEXT, PRIMARY KEY (ts, source))")
        self.sent = []

    def add(self, ts, rpm=800.0):
        self.db.execute("INSERT INTO telemetry (ts, source, rpm) VALUES (?, 'obd', ?)",
                        (ts, rpm))

    def run_sync(self, fail=False):
        def fake(cmd, input, **kw):
            import gzip
            rows = json.loads(gzip.decompress(input))
            self.sent.append(rows)
            if fail:
                return subprocess.CompletedProcess(cmd, 255, b"", b"no route")
            answer = {"received": {t: len(r) for t, r in rows.items()}, "skipped": 0}
            return subprocess.CompletedProcess(cmd, 0, json.dumps(answer).encode(), b"")
        with mock.patch.object(sync, "DB", self.path), \
                mock.patch.object(sync.subprocess, "run", side_effect=fake):
            self.assertEqual(sync.main(), 0)

    def test_only_new_rows_are_sent(self):
        self.add(NOW - 10)
        self.run_sync()
        self.run_sync()
        self.assertEqual(len(self.sent), 1)
        self.add(NOW)
        self.run_sync()
        self.assertEqual([r[0] for r in self.sent[1]["telemetry"]], [NOW])

    def test_failed_transfer_is_repeated(self):
        self.add(NOW)
        self.run_sync(fail=True)
        self.run_sync()
        self.assertEqual(self.sent[0], self.sent[1])

    def test_large_backlog_is_sent_in_batches(self):
        for i in range(25):
            self.add(NOW - i)
        with mock.patch.object(sync, "BATCH", 10):
            self.run_sync()
        self.assertEqual([len(s["telemetry"]) for s in self.sent], [10, 10, 5])

    def test_rows_recorded_while_sending_wait_for_next_run(self):
        self.add(NOW - 100)
        real_send = sync.send

        def slow_send(rows):
            self.add(NOW - 99 + len(self.sent))  # the collector keeps recording
            return real_send(rows)
        with mock.patch.object(sync, "send", side_effect=slow_send):
            self.run_sync()
        self.assertEqual(len(self.sent), 1)

    def test_old_rows_deleted_only_when_confirmed(self):
        old = NOW - 100 * 86400
        self.add(old)
        self.add(old + 1)
        self.run_sync(fail=True)
        count = "SELECT count(*) FROM telemetry"
        self.assertEqual(self.db.execute(count).fetchone()[0], 2)
        self.run_sync()  # keeps the last confirmed row
        self.assertEqual(self.db.execute(count).fetchone()[0], 1)
        self.add(NOW)
        self.run_sync()
        self.assertEqual([r[0] for r in self.sent[-1]["telemetry"]], [NOW])


class ReceiveValidationTests(unittest.TestCase):
    def test_telemetry(self):
        ok = [NOW, "obd", 800.0, None, 90, 14.1, None, None, None, None]
        self.assertTrue(receive.valid("telemetry", ok))
        for i, bad in ((0, 0), (0, NOW + 10 * 86400), (0, "x"), (1, "other"),
                       (1, []), (2, "fast"), (2, float("nan"))):
            row = list(ok)
            row[i] = bad
            self.assertFalse(receive.valid("telemetry", row), (i, bad))
        self.assertFalse(receive.valid("telemetry", ok[:-1]))

    def test_diagnostics(self):
        self.assertTrue(receive.valid("diagnostics", [NOW, "obd", "ok", 0, "[]", None]))
        self.assertFalse(receive.valid("diagnostics", [NOW, "obd", "ok", 0, "{", None]))
        self.assertFalse(receive.valid("diagnostics", [NOW, "obd", "bad", 0, "[]", None]))


class ShutdownTests(unittest.TestCase):
    def test_poweroff_even_if_final_sync_hangs(self):
        calls = []

        def fake(cmd, **kw):
            calls.append(cmd[1])
            if cmd[1] in ("start", "stop"):
                raise subprocess.TimeoutExpired(cmd, 30)

        state = {"timer": None, "high_since": None, "shutting_down": False}
        with mock.patch.object(ignition_watch.subprocess, "run", side_effect=fake), \
                mock.patch.object(ignition_watch, "_state", state), \
                mock.patch.object(ignition_watch, "DB_PATH", ":memory:"):
            ignition_watch._run_shutdown()
        self.assertEqual(calls, ["stop", "start", "poweroff"])


if __name__ == "__main__":
    unittest.main()
