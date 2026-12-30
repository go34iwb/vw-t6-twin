#!/usr/bin/env python3
"""Merge new rows from the Pi's SQLite copy into PostgreSQL.

Per file and table, only rows with rowid > last_rowid are read. Data and
ingest_state are written in one transaction, so a failed run changes nothing.
"""
import logging
import os
import sqlite3
import sys
from pathlib import Path

import psycopg2
from psycopg2.extras import execute_values

DSN = os.environ.get("TWIN_PG_DSN", "dbname=twin")
INCOMING = os.environ.get("TWIN_INCOMING", "/var/lib/twin/incoming")
BATCH = 5000
log = logging.getLogger("ingest")

TABLES = {
    "telemetry": (
        "ts, source, rpm, speed_kmh, coolant_c, battery_v, fuel_pct, lat, lon, alt_m",
        "ts, source, rpm, speed_kmh, coolant_c, battery_v, fuel_pct, lat, lon, alt_m",
        "(to_timestamp(%s), %s, %s, %s, %s, %s, %s, %s, %s, %s)",
    ),
    "diagnostics": (
        "ts, source, status, mil, codes_json, error",
        "ts, source, status, mil, codes, error",
        "(to_timestamp(%s), %s, %s, %s::int::boolean, %s::jsonb, %s)",
    ),
}


def merge_table(src, cur, key, table):
    src_cols, dst_cols, template = TABLES[table]
    if not src.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                       (table,)).fetchone():
        return 0
    max_rowid = src.execute(f"SELECT max(rowid) FROM {table}").fetchone()[0] or 0
    cur.execute("SELECT last_rowid FROM ingest_state WHERE table_name = %s", (key,))
    row = cur.fetchone()
    last = row[0] if row else 0
    if max_rowid < last:
        log.info("%s: Pi database was recreated, reading from the start", key)
        last = 0
    updates = ", ".join(f"{c} = EXCLUDED.{c}" for c in dst_cols.split(", ")[2:])
    sql = (f"INSERT INTO {table} ({dst_cols}) VALUES %s "
           f"ON CONFLICT (source, ts) DO UPDATE SET {updates}")
    count = 0
    rows = src.execute(f"SELECT {src_cols} FROM {table} "
                       "WHERE rowid > ? AND rowid <= ? ORDER BY rowid", (last, max_rowid))
    while batch := rows.fetchmany(BATCH):
        execute_values(cur, sql, batch, template=template, page_size=1000)
        count += len(batch)
    cur.execute("INSERT INTO ingest_state (table_name, last_rowid) VALUES (%s, %s) "
                "ON CONFLICT (table_name) DO UPDATE SET "
                "last_rowid = EXCLUDED.last_rowid, updated_at = now()", (key, max_rowid))
    return count


def merge(pg, path):
    src = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=10)
    try:
        src.execute("BEGIN")
        with pg, pg.cursor() as cur:  # commits on success, rolls back on error
            return {t: merge_table(src, cur, f"{Path(path).name}:{t}", t) for t in TABLES}
    finally:
        src.close()


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    failed = False
    pg = psycopg2.connect(DSN)
    try:
        for path in sorted(Path(INCOMING).glob("telemetry*.db")):
            try:
                log.info("%s: new rows %s", path.name, merge(pg, path))
            except Exception:
                failed = True
                log.exception("%s: import failed, nothing changed", path.name)
    finally:
        pg.close()
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
