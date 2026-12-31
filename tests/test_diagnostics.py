import json
import shutil
import sqlite3
import subprocess
import threading
import unittest
import uuid
from pathlib import Path
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import Mock, patch

from pi import collector
from server import export_json

SQLITE_SCHEMA = """
CREATE TABLE IF NOT EXISTS telemetry (
  ts INTEGER NOT NULL,
  source TEXT NOT NULL,
  rpm REAL, speed_kmh REAL, coolant_c REAL,
  battery_v REAL, fuel_pct REAL,
  lat REAL, lon REAL, alt_m REAL,
  PRIMARY KEY (ts, source)
);
"""

SQLITE_DIAGNOSTIC_SCHEMA = """
CREATE TABLE IF NOT EXISTS diagnostics (
  ts INTEGER NOT NULL,
  source TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('ok', 'unavailable', 'error')),
  mil INTEGER CHECK (mil IN (0, 1)),
  codes_json TEXT,
  error TEXT,
  PRIMARY KEY (ts, source)
);
"""

class DiagnosticsTests(unittest.TestCase):
    def setUp(self):
        # Keep all test DBs and WAL sidecars inside the project.
        self.root = Path(__file__).resolve().parent / (
            ".runtime-" + uuid.uuid4().hex)
        self.root.mkdir()
        self.addCleanup(shutil.rmtree, self.root)
        self.path = str(self.root / "telemetry.db")
        self.db = collector.open_db(self.path)
        self.addCleanup(self.db.close)

    def snapshot(self, ts=123, status="ok", codes=None, mil=None, error=None):
        collector.store_diagnostics(
            self.db, ts, status, codes=codes, mil=mil, error=error)
        return export_json.fetch_diagnostics(self.db)

    def fake_obd(self, codes, mil=True, supports=True, query_error=None):
        commands = SimpleNamespace(GET_DTC=object(), STATUS=object())
        connection = Mock()
        connection.supports.return_value = supports
        dtc = Mock()
        dtc.is_null.return_value = codes is None
        dtc.value = codes
        status = Mock()
        status.is_null.return_value = False
        status.value = SimpleNamespace(MIL=mil)
        connection.query.side_effect = query_error or [dtc, status]
        return SimpleNamespace(commands=commands), connection

    # --- collector tests (use SQLite directly) ---

    def test_collector_and_master_migrate_old_database_without_changing_telemetry(self):
        old_path = str(self.root / "old.db")
        with closing(sqlite3.connect(old_path)) as conn, conn:
            conn.execute(SQLITE_SCHEMA)
            conn.execute(
                "INSERT INTO telemetry (ts, source, rpm) VALUES (1, 'obd', 850)")
        for opener in (collector.open_db, collector.open_db):
            conn = opener(old_path)
            try:
                self.assertEqual(conn.execute(
                    "SELECT ts, source, rpm FROM telemetry").fetchall(),
                    [(1, "obd", 850.0)])
                self.assertEqual(conn.execute(
                    "SELECT COUNT(*) FROM diagnostics").fetchone()[0], 0)
                self.assertEqual(conn.execute(
                    "PRAGMA journal_mode").fetchone()[0], "wal")
            finally:
                conn.close()

    def test_legacy_database_exports_unavailable(self):
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.execute(SQLITE_SCHEMA)
        self.assertEqual(export_json.fetch_diagnostics(conn), {
            "status": "unavailable", "checked_at": None, "mil": None,
            "codes": [], "error": None})

    def test_empty_diagnostics_table_is_not_empty_success(self):
        self.assertEqual(export_json.fetch_diagnostics(self.db)["status"],
                         "unavailable")

    def test_successful_empty_codes_and_false_mil(self):
        result = self.snapshot(codes=[], mil=False)
        self.assertEqual(result, {
            "status": "ok", "checked_at": 123, "mil": False,
            "codes": [], "error": None, "source": "obd"})

    def test_null_codes_never_export_success(self):
        result = self.snapshot(codes=None)
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["checked_at"], 123)
        self.assertEqual(result["codes"], [])

    def test_freshest_failure_is_not_masked_by_older_success(self):
        self.snapshot(ts=120, codes=[{"code": "P0301", "description": "From ECU"}])
        for status in ("unavailable", "error"):
            with self.subTest(status=status):
                result = self.snapshot(ts=123, status=status, error="No response")
                self.assertEqual(result["status"], status)
                self.assertEqual(result["checked_at"], 123)
                self.assertEqual(result["codes"], [])
                self.assertEqual(result["error"], "No response")
                self.assertIsNone(result["mil"])

    def test_descriptions_are_preserved_and_missing_description_is_not_invented(self):
        result = self.snapshot(codes=[
            {"code": "P0301", "description": "Library description"},
            {"code": "P1234", "description": ""}])
        self.assertEqual(result["codes"], [
            {"code": "P0301", "description": "Library description",
             "component": "engine"},
            {"code": "P1234", "description": "", "component": "unknown"}])

    def test_component_mapping_is_conservative(self):
        expected = {
            "P0301": "engine", "P0700": "transmission", "P0171": "fuel",
            "P0118": "cooling", "P0128": "cooling", "P0420": "exhaust",
            "P2002": "exhaust", "P2201": "exhaust", "P0562": "electrical",
            "P1234": "unknown", "P1301": "unknown", "P242F": "unknown",
            "P3001": "unknown", "B0301": "unknown", "C0301": "unknown",
            "U0100": "unknown", "P0480": "unknown", "P0234": "unknown",
            "P0A80": "unknown", "P030A": "unknown", "invalid": "unknown",
        }
        for code, component in expected.items():
            with self.subTest(code=code):
                self.assertEqual(export_json.diagnostic_component(code), component)

    def test_malformed_snapshot_exports_error_with_attempt_timestamp(self):
        for codes in ('not json', '{}', '[{"code": "bad", "description": ""}]'):
            with self.subTest(codes=codes):
                self.db.execute(
                    "INSERT OR REPLACE INTO diagnostics VALUES (?, ?, ?, ?, ?, ?)",
                    (123, "obd", "ok", None, codes, None))
                result = export_json.fetch_diagnostics(self.db)
                self.assertEqual(result["status"], "error")
                self.assertEqual(result["checked_at"], 123)
                self.assertTrue(result["error"])
                self.assertEqual(result["codes"], [])

    def test_collect_reads_only_mode03_and_status(self):
        obd, connection = self.fake_obd([("P0301", "Library description")])
        with patch.object(collector, "obd", obd), patch.object(
                collector.time, "time", return_value=456):
            collector.collect_diagnostics(self.db, connection)
        self.assertEqual(connection.query.call_args_list,
                         [unittest.mock.call(obd.commands.GET_DTC),
                          unittest.mock.call(obd.commands.STATUS)])
        result = export_json.fetch_diagnostics(self.db)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["checked_at"], 456)
        self.assertIs(result["mil"], True)

    def test_collect_confirms_empty_codes(self):
        obd, connection = self.fake_obd([], mil=False)
        with patch.object(collector, "obd", obd):
            collector.collect_diagnostics(self.db, connection)
        result = export_json.fetch_diagnostics(self.db)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["codes"], [])
        self.assertIs(result["mil"], False)

    def test_collect_null_unsupported_errors_and_invalid_data_never_succeed(self):
        cases = [
            (None, True, None, "unavailable"),
            ([], False, None, "unavailable"),
            ([], True, RuntimeError("Adapter timeout"), "error"),
            ("unexpected", True, None, "error"),
            ([("bad", "description")], True, None, "error"),
            ([("P0301", object())], True, None, "error"),
        ]
        for codes, supported, exc, expected in cases:
            with self.subTest(codes=codes, supported=supported, exc=exc):
                obd, connection = self.fake_obd(
                    codes, supports=supported, query_error=exc)
                with patch.object(collector, "obd", obd), self.assertLogs(
                        "collector", level="ERROR"):
                    collector.collect_diagnostics(self.db, connection)
                result = export_json.fetch_diagnostics(self.db)
                self.assertEqual(result["status"], expected)
                self.assertIsInstance(result["checked_at"], int)
                self.assertTrue(result["error"])
                self.assertEqual(result["codes"], [])

    def test_optional_mil_failure_does_not_hide_confirmed_codes(self):
        for failure in ("unsupported", "null", "exception", "invalid"):
            with self.subTest(failure=failure):
                obd, connection = self.fake_obd([], mil=None)
                if failure == "unsupported":
                    connection.supports.side_effect = [True, False]
                elif failure == "null":
                    response = Mock(value=None)
                    response.is_null.return_value = True
                    dtc = Mock(value=[])
                    dtc.is_null.return_value = False
                    connection.query.side_effect = [dtc, response]
                elif failure == "exception":
                    dtc = Mock(value=[])
                    dtc.is_null.return_value = False
                    connection.query.side_effect = [dtc, RuntimeError("STATUS timeout")]
                with patch.object(collector, "obd", obd), self.assertLogs("collector"):
                    collector.collect_diagnostics(self.db, connection)
                result = export_json.fetch_diagnostics(self.db)
                self.assertEqual(result["status"], "ok")
                self.assertIsNone(result["mil"])
                self.assertIsNone(result["error"])

    def test_worker_connection_is_created_in_its_own_thread(self):
        errors = []

        def worker(conn):
            try:
                collector.store_diagnostics(conn, 777, "ok", codes=[])
            except Exception as exc:
                errors.append(exc)

        with patch.object(collector, "DB_PATH", self.path):
            thread = threading.Thread(target=collector.run_worker, args=(worker,))
            thread.start()
            thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(export_json.fetch_diagnostics(self.db)["checked_at"], 777)

    def test_worker_schedules_diagnostics_independently_of_telemetry_polling(self):
        commands = SimpleNamespace(**{
            name: SimpleNamespace(name=name) for name in
            ("RPM", "SPEED", "COOLANT_TEMP", "ELM_VOLTAGE", "FUEL_LEVEL")})
        connection = Mock()
        connection.is_connected.side_effect = [True, True, True, True, False]
        connection.query.return_value.is_null.return_value = True
        obd = SimpleNamespace(
            commands=commands, OBD=Mock(side_effect=[connection, KeyboardInterrupt]))
        with patch.object(collector, "obd", obd), patch.object(
                collector, "collect_diagnostics") as collect, patch.object(
                collector, "DIAGNOSTIC_INTERVAL_S", 60), patch.object(
                collector.time, "monotonic", side_effect=[0, 0, 59, 60, 60]), patch.object(
                collector.time, "sleep"), self.assertRaises(KeyboardInterrupt):
            collector.obd_worker(self.db)
        self.assertEqual(collect.call_count, 2)
        self.assertEqual(connection.query.call_count, 15)

    def test_invalid_snapshot_timestamp_never_exports_ok(self):
        result = self.snapshot(ts=0, codes=[])
        self.assertEqual(result["status"], "error")
        self.assertIsNone(result["checked_at"])

    # --- collector clock sync tests ---

    def test_wait_for_clock_sync_syncs_at_once(self):
        """chronyc waitsync succeeds on first call."""
        mock_run = Mock()
        mock_run.return_value.returncode = 0
        with patch.object(collector.shutil, "which", return_value="/usr/bin/chronyc"), \
             patch.object(collector.subprocess, "run", mock_run), \
             patch.object(collector.time, "sleep"):
            result = collector.wait_for_clock_sync(retry_s=0.01, log_every_s=60)
        self.assertTrue(result)
        mock_run.assert_called_once_with(["chronyc", "waitsync", "1"],
                                         capture_output=True, timeout=30)

    def test_wait_for_clock_sync_retries_after_timeout(self):
        """chronyc times out once, then succeeds."""
        mock_run = Mock()
        mock_run.return_value.returncode = 0
        mock_run.side_effect = [subprocess.TimeoutExpired("chronyc", 30),
                                mock_run.return_value]
        with patch.object(collector.shutil, "which", return_value="/usr/bin/chronyc"), \
             patch.object(collector.subprocess, "run", mock_run), \
             patch.object(collector.time, "sleep"):
            result = collector.wait_for_clock_sync(retry_s=0.01, log_every_s=60)
        self.assertTrue(result)
        self.assertEqual(mock_run.call_count, 2)

    def test_wait_for_clock_sync_chronyc_missing(self):
        """chronyc not installed -> returns False without calling subprocess."""
        mock_run = Mock()
        with patch.object(collector.shutil, "which", return_value=None), \
             patch.object(collector.subprocess, "run", mock_run), \
             patch.object(collector.time, "sleep"):
            result = collector.wait_for_clock_sync(retry_s=0.01, log_every_s=60)
        self.assertFalse(result)
        mock_run.assert_not_called()

    # --- read_fix tests ---

    def test_read_fix_mode1_returns_none(self):
        """mode 1 (no fix) returns None, does not call altitude."""
        pkt = Mock()
        pkt.mode = 1
        pkt.speed.return_value = 10.0
        pkt.position = Mock(side_effect=AssertionError("position() must not be called"))
        pkt.altitude = Mock(side_effect=AssertionError("altitude() must not be called"))
        self.assertIsNone(collector.read_fix(pkt))

    def test_read_fix_mode2_returns_position_no_altitude(self):
        """mode 2 returns lat/lon with alt None, calls position() but not altitude()."""
        pkt = Mock()
        pkt.mode = 2
        pkt.speed.return_value = 10.0
        pkt.position.return_value = (48.1476, 11.5755)
        pkt.altitude = Mock(side_effect=AssertionError("altitude() must not be called"))
        result = collector.read_fix(pkt)
        self.assertEqual(result, (36.0, 48.1476, 11.5755, None))
        pkt.position.assert_called_once()
        pkt.altitude.assert_not_called()

    def test_read_fix_mode3_returns_position_with_altitude(self):
        """mode 3 returns lat/lon with rounded altitude."""
        pkt = Mock()
        pkt.mode = 3
        pkt.speed.return_value = 10.0
        pkt.position.return_value = (48.1476, 11.5755)
        pkt.altitude.return_value = 510.25
        result = collector.read_fix(pkt)
        self.assertEqual(result, (36.0, 48.1476, 11.5755, 510.2))
        pkt.position.assert_called_once()
        pkt.altitude.assert_called_once()

    # --- export_json tests (use SQLite directly) ---

    def test_export_main_retains_telemetry_fields_and_adds_contract(self):
        self.db.execute(
            "INSERT INTO telemetry (ts, source, rpm) VALUES (?, 'obd', 850)",
            (int(collector.time.time()),))
        self.snapshot(codes=[], mil=False)
        with patch.object(export_json, "MASTER_DB", self.path), patch.object(
                export_json, "DATA_DIR", str(self.root)), patch.object(
                export_json, "GIT_PUSH", False):
            export_json.main()
        payload = json.loads((self.root / "latest.json").read_text())
        self.assertEqual(set(payload), {
            "generated_at", "obd_last_24h",
            "obd_last_7d", "diagnostics"})
        self.assertEqual(set(payload["obd_last_24h"][0]), {
            "ts", "rpm", "speed_kmh", "coolant_c", "battery_v",
            "fuel_pct"})
        self.assertEqual(payload["obd_last_24h"][0]["rpm"], 850)
        self.assertEqual(payload["diagnostics"]["status"], "ok")


if __name__ == "__main__":
    unittest.main()
