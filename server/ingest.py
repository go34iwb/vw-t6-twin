#!/usr/bin/env python3
"""
Merges incoming Pi SQLite db into the master PostgreSQL DB.
Reads only rows with rowid > last_rowid (per ingest_state), upserts,
and updates ingest_state in the same transaction.
If the file's max rowid is lower than last_rowid, the Pi database was
recreated: start again from 0.
"""
import os
import sqlite3
import logging
from pathlib import Path

MASTER_DSN = os.environ.get("TWIN_MASTER_DB", "dbname=twin")
INCOMING_DIR = os.environ.get("TWIN_INCOMING", "/var/lib/twin/incoming")

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("ingest")


def _connect():
    import psycopg2
    return psycopg2.connect(MASTER_DSN)


def get_last_rowid(pg_conn, table_name):
    with pg_conn.cursor() as cur:
        cur.execute(
            "SELECT last_rowid FROM ingest_state WHERE table_name = %s",
            (table_name,))
        row = cur.fetchone()
        return row[0] if row else 0


def upsert_telemetry(pg_conn, rows):
    if not rows:
        return 0
    from psycopg2.extras import execute_values
    with pg_conn.cursor() as cur:
        execute_values(cur, """
            INSERT INTO telemetry (ts, source, rpm, speed_kmh, coolant_c,
                                   battery_v, fuel_pct, lat, lon, alt_m)
            VALUES %s
            ON CONFLICT (source, ts) DO UPDATE SET
              rpm = EXCLUDED.rpm,
              speed_kmh = EXCLUDED.speed_kmh,
              coolant_c = EXCLUDED.coolant_c,
              battery_v = EXCLUDED.battery_v,
              fuel_pct = EXCLUDED.fuel_pct,
              lat = EXCLUDED.lat,
              lon = EXCLUDED.lon,
              alt_m = EXCLUDED.alt_m,
              received_at = now()
        """, rows)
        return cur.rowcount


def update_ingest_state(pg_conn, table_name, last_rowid):
    with pg_conn.cursor() as cur:
        cur.execute("""
            INSERT INTO ingest_state (table_name, last_rowid, updated_at)
            VALUES (%s, %s, now())
            ON CONFLICT (table_name) DO UPDATE SET
              last_rowid = EXCLUDED.last_rowid,
              updated_at = now()
        """, (table_name, last_rowid))


def merge(pg_conn, incoming_path):
    """Merge rows from incoming SQLite DB into PostgreSQL.

    Only reads rows with rowid > last_rowid for this file.
    If max rowid < last_rowid, the Pi database was recreated: start from 0.
    All writes happen in a single transaction.
    """
    if not os.path.exists(incoming_path):
        log.warning("missing %s", incoming_path)
        return 0

    # Get max rowid from the incoming SQLite file
    src = sqlite3.connect(
        Path(incoming_path).resolve().as_uri() + "?mode=ro",
        uri=True, timeout=10)
    try:
        max_rowid = src.execute(
            "SELECT MAX(rowid) FROM telemetry").fetchone()[0] or 0
    finally:
        src.close()

    table_name = os.path.basename(incoming_path)
    last_rowid = get_last_rowid(pg_conn, table_name)

    if max_rowid < last_rowid:
        # Pi database was recreated: start from 0
        log.info("Pi DB %s recreated (max_rowid=%d < last_rowid=%d), "
                 "starting from 0", incoming_path, max_rowid, last_rowid)
        last_rowid = 0

    # Read only new rows (rowid > last_rowid)
    src = sqlite3.connect(
        Path(incoming_path).resolve().as_uri() + "?mode=ro",
        uri=True, timeout=10)
    try:
        rows = src.execute(
            "SELECT rowid, ts, source, rpm, speed_kmh, coolant_c, "
            "battery_v, fuel_pct, lat, lon, alt_m FROM telemetry "
            "WHERE rowid > %s ORDER BY rowid" % last_rowid).fetchall()
    finally:
        src.close()

    # Convert rowid-based rows to telemetry rows (drop rowid)
    telemetry_rows = [(r[1], r[2], r[3], r[4], r[5], r[6], r[7],
                       r[8], r[9], r[10]) for r in rows]

    try:
        n = upsert_telemetry(pg_conn, telemetry_rows)
        update_ingest_state(pg_conn, table_name, max_rowid)
        pg_conn.commit()
    except Exception:
        pg_conn.rollback()
        raise

    log.info("merged %d rows from %s into PostgreSQL", n, incoming_path)
    return n


def main():
    pg_conn = _connect()
    try:
        for fname in sorted(os.listdir(INCOMING_DIR)):
            if fname.startswith("telemetry") and fname.endswith(".db"):
                p = os.path.join(INCOMING_DIR, fname)
                try:
                    merge(pg_conn, p)
                except Exception:
                    log.exception("failed merging %s", p)
    finally:
        pg_conn.close()


if __name__ == "__main__":
    main()
