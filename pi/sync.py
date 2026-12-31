#!/usr/bin/env python3
"""
VW T6 Digital Twin — send new rows to the twin server.

Only rows added since the last confirmed transfer are sent, gzipped over SSH,
to twin-receive.py. The server confirms after its database commit; only then
the position is saved here. If anything fails in between, the same rows are
sent again next time, which is harmless.

Rows that are confirmed and older than TWIN_KEEP_DAYS are deleted locally.
"""

import gzip
import json
import logging
import os
import sqlite3
import subprocess
import sys
import time

DB = os.environ.get("TWIN_DB", "/var/lib/twin/telemetry.db")
# "user@host"; an old value of the form "user@host:/path" still works.
REMOTE = os.environ.get("TWIN_REMOTE", "twin@100.126.182.125").split(":", 1)[0]
SSH_KEY = os.environ.get("TWIN_SSH_KEY", "/root/.ssh/twin-sync")
KEEP_DAYS = float(os.environ.get("TWIN_KEEP_DAYS", "14"))
BATCH = 5000
MAX_BATCHES = 20  # per run; the rest follows in the next run
SSH_TIMEOUT_S = 90
RECEIVER = "/usr/local/bin/twin-receive.py"

COLUMNS = {
    "telemetry": "ts, source, rpm, speed_kmh, coolant_c, battery_v, fuel_pct, "
                 "lat, lon, alt_m",
    "diagnostics": "ts, source, status, mil, codes_json, error",
}

log = logging.getLogger("sync")


def open_db(path):
    conn = sqlite3.connect(path, isolation_level=None, timeout=30)
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("CREATE TABLE IF NOT EXISTS sync_state "
                 "(table_name TEXT PRIMARY KEY, last_rowid INTEGER NOT NULL)")
    return conn


def position(conn, table):
    row = conn.execute("SELECT last_rowid FROM sync_state WHERE table_name = ?",
                       (table,)).fetchone()
    last = row[0] if row else 0
    newest = conn.execute(f"SELECT max(rowid) FROM {table}").fetchone()[0] or 0
    return last if last <= newest else 0  # table was recreated: start over


def read_batch(conn):
    """Return (rows per table, new position per table)."""
    rows, new_pos = {}, {}
    for table, cols in COLUMNS.items():
        found = conn.execute(
            f"SELECT rowid, {cols} FROM {table} WHERE rowid > ? "
            "ORDER BY rowid LIMIT ?", (position(conn, table), BATCH)).fetchall()
        if found:
            rows[table] = [r[1:] for r in found]
            new_pos[table] = found[-1][0]
    return rows, new_pos


def send(rows):
    """Send one batch; raise unless the server confirmed every row."""
    cmd = ["ssh", "-T", "-o", "StrictHostKeyChecking=accept-new",
           "-o", "ConnectTimeout=10", "-o", "BatchMode=yes",
           "-o", "ServerAliveInterval=10", "-o", "ServerAliveCountMax=3",
           "-o", "IdentitiesOnly=yes", "-o", "IdentityFile=" + SSH_KEY,
           REMOTE, RECEIVER]
    payload = gzip.compress(json.dumps(rows).encode())
    r = subprocess.run(cmd, input=payload, capture_output=True,
                       timeout=SSH_TIMEOUT_S)
    if r.returncode != 0:
        raise RuntimeError(f"ssh rc={r.returncode}: "
                           f"{r.stderr.decode(errors='replace').strip()[-300:]}")
    answer = json.loads(r.stdout)
    expected = {t: len(v) for t, v in rows.items()}
    if answer.get("received") != expected:
        raise RuntimeError(f"server confirmed {answer}, expected {expected}")
    if answer.get("skipped"):
        log.warning("server skipped %d invalid rows", answer["skipped"])
    return len(payload)


def save_position(conn, new_pos):
    conn.execute("BEGIN IMMEDIATE")
    for table, rowid in new_pos.items():
        conn.execute("INSERT OR REPLACE INTO sync_state VALUES (?, ?)",
                     (table, rowid))
    conn.execute("COMMIT")


def prune(conn):
    """Delete old confirmed rows, but always keep the last confirmed one.

    SQLite restarts rowids in an empty table; new rows would then be missed.
    """
    limit = int(time.time() - KEEP_DAYS * 86400)
    return sum(conn.execute(f"DELETE FROM {t} WHERE ts < ? AND rowid < ?",
                            (limit, position(conn, t))).rowcount
               for t in COLUMNS)


def main():
    logging.basicConfig(level=logging.INFO,
                        format="%(levelname)s %(name)s: %(message)s")
    if not os.path.exists(DB):
        log.info("no database yet")
        return 0
    conn = open_db(DB)
    try:
        total = size = 0
        for _ in range(MAX_BATCHES):
            rows, new_pos = read_batch(conn)
            if not rows:
                break
            size += send(rows)
            save_position(conn, new_pos)
            total += sum(map(len, rows.values()))
            if max(map(len, rows.values())) < BATCH:
                break  # rows recorded meanwhile are sent in the next run
        pruned = prune(conn)
        log.info("sync ok -> %s: %d rows, %d bytes, %d old rows deleted",
                 REMOTE, total, size, pruned)
        return 0
    except (OSError, RuntimeError, ValueError, sqlite3.Error,
            subprocess.SubprocessError) as exc:
        # No traceback: being offline on the road is normal.
        log.warning("sync failed, will retry: %s", str(exc)[:400])
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
