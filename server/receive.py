#!/usr/bin/env python3
"""Receive new rows from the Pi and store them in PostgreSQL.

Started through SSH by the Pi's sync.py. Reads gzipped JSON from stdin:
  {"telemetry": [[...], ...], "diagnostics": [[...], ...]}
Writes everything in one transaction and only then confirms on stdout. Rows
that can never be stored are skipped and counted, so that a single bad row
does not block the transfer forever.
"""
import gzip
import json
import math
import os
import sys
import time

import psycopg2
from psycopg2.extras import execute_values

DSN = os.environ.get("TWIN_PG_DSN", "dbname=twin")
MAX_BYTES = 50_000_000
FIRST_TS = 1_735_689_600  # 2025-01-01; older means the clock was wrong
SOURCES = {"gps", "synthetic", "obd"}

SQL = {
    "telemetry": (
        "ts, source, rpm, speed_kmh, coolant_c, battery_v, fuel_pct, lat, lon, alt_m",
        "(to_timestamp(%s), %s, %s, %s, %s, %s, %s, %s, %s, %s)"),
    "diagnostics": (
        "ts, source, status, mil, codes, error",
        "(to_timestamp(%s), %s, %s, %s::int::boolean, %s::jsonb, %s)"),
}


def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def is_number(v):
    return v is None or (isinstance(v, (int, float)) and not isinstance(v, bool)
                         and math.isfinite(v) and abs(v) < 1e9)


def is_text(v):
    return v is None or (isinstance(v, str) and "\0" not in v)


def valid(table, row):
    if len(row) != len(SQL[table][0].split(",")):
        return False
    ts, source = row[:2]
    if not is_int(ts) or not FIRST_TS <= ts <= time.time() + 86400:
        return False
    if not isinstance(source, str) or source not in SOURCES:
        return False
    if table == "telemetry":
        return all(map(is_number, row[2:]))
    status, mil, codes, error = row[2:]
    if status not in ("ok", "unavailable", "error") or mil not in (None, 0, 1):
        return False
    if not is_text(codes) or not is_text(error):
        return False
    if codes is not None:
        try:
            if not isinstance(json.loads(codes), list) or "\\u0000" in codes:
                return False
        except ValueError:
            return False
    return True


def store(pg, data):
    if not isinstance(data, dict) or not set(data) <= set(SQL):
        raise ValueError("unexpected data")
    received, skipped = {}, 0
    with pg, pg.cursor() as cur:  # commits on success, rolls back on error
        for table, rows in data.items():
            cols, template = SQL[table]
            good = {(r[1], r[0]): r for r in rows
                    if isinstance(r, list) and valid(table, r)}
            received[table] = len(rows)
            skipped += len(rows) - len(good)
            values = cols.split(", ")[2:]
            if good:
                execute_values(
                    cur,
                    f"INSERT INTO {table} AS t ({cols}) VALUES %s "
                    "ON CONFLICT (source, ts) DO UPDATE SET "
                    + ", ".join(f"{c} = EXCLUDED.{c}" for c in values)
                    + f" WHERE ({', '.join('t.' + c for c in values)}) IS DISTINCT FROM "
                      f"({', '.join('EXCLUDED.' + c for c in values)})",
                    list(good.values()), template=template, page_size=1000)
    return {"received": received, "skipped": skipped}


def main():
    with gzip.GzipFile(fileobj=sys.stdin.buffer) as f:
        raw = f.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("too much data")
    data = json.loads(raw)
    pg = psycopg2.connect(DSN)
    try:
        answer = store(pg, data)
    finally:
        pg.close()
    print(json.dumps(answer), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
