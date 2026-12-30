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
`source` column separates `gps`, `synthetic`, and later `obd2`.

## Database

- Server: PostgreSQL 15 on Debian 12 (bookworm)
- Role: `twin` (local peer auth, no password, no network access)
- Database: `twin` (UTF-8, `C.UTF-8` locale, `template0` template)
- Schema: single `telemetry` table owned by `twin`

```sql
CREATE TABLE IF NOT EXISTS telemetry (
  ts INTEGER NOT NULL,
  source TEXT NOT NULL,
  rpm REAL, speed_kmh REAL, coolant_c REAL,
  battery_v REAL, fuel_pct REAL,
  lat REAL, lon REAL, alt_m REAL,
  PRIMARY KEY (ts, source)
);
```

### The `source` column

| Source | Meaning | Produced by |
|---|---|---|
| `gps` | Real GPS positions from the G-Mouse via gpsd | Pi collector |
| `synthetic` | Simulated OBD values (test data) | Pi collector |
| `obd2` | Real OBD-II values via ELM327 (future) | Pi collector |

The `source` column is part of the primary key `(ts, source)`, so each source
writes its own row per timestamp without clobbering others.

GPS rows may have `lat`/`lon`/`alt_m` populated; `rpm`/`speed_kmh`/etc. are NULL.
OBD rows have `rpm`/`speed_kmh`/etc. populated; `lat`/`lon`/`alt_m` are NULL.
A row can carry both if the collector merges them.

## Services

| Service | User | Type | Enabled? | Purpose |
|---|---|---|---|---|
| `twin-ingest.service` | `twin` | oneshot | via timer | Merges incoming Pi SQLite DB into PostgreSQL |
| `twin-ingest.timer` | — | timer | **yes** | Runs ingest every 5 minutes |
| `twin-export.service` | `twin` | oneshot | via timer | Exports to `data/latest.json`, pushes to gh-pages |
| `twin-export.timer` | — | timer | **no** | Installed; enabled manually by operator |

`twin-export.timer` is installed but **not enabled**. Publishing to GitHub
Pages is a manual decision.

## Ingest (`twin-ingest.py`)

Reads `*.db` files from `/var/lib/twin/incoming/` (SQLite, read-only via
URI), merges rows into the PostgreSQL `telemetry` table with
`ON CONFLICT (ts, source) DO UPDATE`. Idempotent: re-running is safe.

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
                    PostgreSQL: twin.telemetry (ts, source, ...)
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
- No secrets, private keys, or credentials in this repository.
