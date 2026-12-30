# VW T6 Digital Twin — twin-server PostgreSQL design

## Overview

Single telemetry pipeline on the twin-server (Proxmox LXC CT 200):

```
Pi (collector) → rsync-ssh → /var/lib/twin/incoming/telemetry.db
                                      ↓ twin-ingest (every 5 min)
                    PostgreSQL DB "twin": table telemetry (source column)
                                      ↓ twin-export (every 5 min, manual)
                              data/latest.json → gh-pages → GitHub Pages
```

One pipeline only. All OBD and GPS data flows through the same path; the
`source` column separates `gps`, `synthetic`, and `obd`.

Schema is defined in `server/schema.sql` and applied by `server/install.sh`.

## Database

- Server: PostgreSQL 15 on Debian 12 (bookworm)
- Role: `twin` (local peer auth, no password, no network access)
- Database: `twin` (UTF-8, `C.UTF-8` locale, `template0` template)
- Schema: `server/schema.sql` — tables `telemetry`, `diagnostics`,
  `ingest_state`

### The `source` column

| Source | Meaning | Produced by |
|---|---|---|
| `gps` | Real GPS positions from the G-Mouse via gpsd | Pi collector |
| `synthetic` | Simulated OBD values (test data) | Pi collector |
| `obd` | Real OBD-II values via ELM327 (future) | Pi collector |

The `source` column is part of the primary key `(source, ts)`, so each source
writes its own row per timestamp without clobbering others.

GPS rows may have `lat`/`lon`/`alt_m` populated; `rpm`/`speed_kmh`/etc. are NULL.
OBD rows have `rpm`/`speed_kmh`/etc. populated; `lat`/`lon`/`alt_m` are NULL.
A row can carry both if the collector merges them.

## Roles

- `twin` — owns the database and tables, reads/writes telemetry
- `grafana_ro` — SELECT-only role on `telemetry` and `diagnostics` for
  dashboard queries; no INSERT/UPDATE/DELETE privileges

## Retention

- Raw telemetry rows: kept 90 days
- After 90 days: downsampled to 1-minute averages (min/max/avg per metric)
- Raw rows older than 90 days: purged

Retention is applied by a nightly maintenance job (not yet implemented).

## Backup and restore

- Daily `pg_dump` of the `twin` database to `/var/lib/twin/backups/`
- Restore: `dropdb --if-exists twin`, `createdb -O twin -T template0
  -E UTF8 --locale=C.UTF-8 twin`, then `psql -d twin -f backup.sql`

## Services

| Service | User | Type | Enabled? | Purpose |
|---|---|---|---|---|
| `twin-ingest.service` | `twin` | oneshot | via timer | Merges incoming Pi SQLite DB into PostgreSQL |
| `twin-ingest.timer` | — | timer | **no** | Installed; enabled manually after schema verify |
| `twin-export.service` | `twin` | oneshot | via timer | Exports to `data/latest.json`, pushes to gh-pages |
| `twin-export.timer` | — | timer | **no** | Installed; enabled manually by operator |

Both timers are installed but **not enabled** by `install.sh`. The operator
enables them after verifying the schema and data flow.

`twin-export.service` additionally requires `/etc/twin-publish-enabled` to
exist (`ConditionPathExists`), providing a second gate before publishing to
GitHub Pages.

## Ingest (`twin-ingest.py`)

Reads `*.db` files from `/var/lib/twin/incoming/` (SQLite, read-only via
URI), merges rows into the PostgreSQL `telemetry` table with
`ON CONFLICT (source, ts) DO UPDATE`. Uses `ingest_state` to track
`last_rowid` per file so only new rows are read. If a file's max rowid
drops below `last_rowid`, the Pi DB was recreated and ingest restarts from
rowid 0 for that file. All writes happen in a single transaction.

Environment:
- `TWIN_MASTER_DB` — PostgreSQL connection string (default: `dbname=twin`)
- `TWIN_INCOMING` — incoming directory (default: `/var/lib/twin/incoming`)

## Export (`twin-export.py`)

Reads from PostgreSQL, writes `data/latest.json`, pushes to `gh-pages`.

**No GPS/position data is published.** The export contains only OBD telemetry
(rpm, speed_kmh, coolant_c, battery_v, fuel_pct) and diagnostics. GPS
coordinates (lat/lon/alt_m) remain in PostgreSQL only.

## Data flow

```
                 rsync-ssh (ssh key, BatchMode=yes)
Pi collector ───────────────────────────────────────────────────────►
/var/lib/twin/telemetry.db      /var/lib/twin/incoming/telemetry.db
(SQLite, WAL)                   (SQLite, read-only by ingest)
                                  │
                                  │ twin-ingest (5 min, User=twin)
                                  ▼
                    PostgreSQL: twin.telemetry (source, ts, ...)
                                  │
                                  │ twin-export (5 min, User=twin, MANUAL)
                                  ▼
                          data/latest.json (OBD + diagnostics only)
                                  │
                                  ▼
                            git push → gh-pages → GitHub Pages
```

## Retiring the old synthetic generator

Legacy paths (present on the server, **do not remove yet**):
- `/opt/twin-synthetic/gen_synthetic_pi_db.py`
- `/var/lib/twin/incoming-synthetic/telemetry_synthetic.db`
- `/var/lib/twin/telemetry-synthetic.db`

These were used before the Pi produced its own data. Retire once the
Pi → incoming → PostgreSQL pipeline is proven:
1. Confirm `twin-ingest.service` uses `/var/lib/twin/telemetry.db` and `/var/lib/twin/incoming`.
2. Verify the `twin` database receives rows via `incoming/`.
3. Remove the legacy paths.

## Privacy

Real GPS coordinates are collected on the Pi and stored in PostgreSQL, but
never exported to GitHub Pages. `twin-export.py` omits `lat`/`lon`/`alt_m`
from `data/latest.json`.

## Security

- PostgreSQL: local peer authentication, no password, no network access.
- Role `twin` and database `twin` owned by system user `twin`.
- `grafana_ro` has SELECT-only access; no INSERT/UPDATE/DELETE.
- No secrets, private keys, or credentials in this repository.
