# VW T6 Digital Twin — twin-server setup

Server-side component: PostgreSQL 15 master DB, `twin-ingest` (merges Pi
telemetry into the master DB), `twin-export` (exports `data/latest.json` to
GitHub Pages), and their systemd timers.

## Proxmox LXC settings (twin-server / CT 200)

| Setting | Value |
|---|---|
| Template | `debian-12-standard` |
| vCPU | 1 |
| Memory | 1024 MB (raised from 512 MB) |
| Disk | 20 GB (raised from 8 GB) |
| onboot | enabled |
| Network | DHCP via `vmbr0` |

These settings are applied on the Proxmox host, not inside the container. They
are documented here for rebuild-from-scratch; the install script does not
touch Proxmox.

## Rebuild from scratch

1. Create the LXC on Proxmox (run from the Proxmox shell):

   ```bash
   pct create 200 local:vztmpl/debian-12-standard_12.7-1_amd64.tar.zst \
     --hostname twin-server --memory 1024 --cores 1 --rootfs local-lvm:20 \
     --net0 name=eth0,bridge=vmbr0,ip=dhcp --unprivileged 1 --start 1
   pct enter 200
   ```

2. Inside the container, fetch and run the install script:

   ```bash
   git clone --filter=blob:none --no-checkout --branch server-setup \
       https://github.com/go34iwb/vw-t6-twin.git ~/vw-t6-twin
   cd ~/vw-t6-twin
   git sparse-checkout set server
   git checkout server-setup
   sudo ./server/install.sh
   ```

   `install.sh` is idempotent and safe to run repeatedly.

**Database encoding:** The LXC container has no system locale configured, so a
plain `createdb` would produce a `SQL_ASCII` database. `install.sh` therefore
creates the database explicitly with UTF-8 encoding and the `C.UTF-8` locale:

```bash
createdb -O twin -T template0 -E UTF8 --locale=C.UTF-8 twin
```

Restore must use the same settings to avoid encoding mismatches.

## How to check that it works

```bash
# Services active?
systemctl is-active postgresql twin-ingest.timer
# twin-export.timer is installed but NOT enabled by default.
# Enable it manually when you are ready to publish:
#   systemctl enable --now twin-export.timer

# Ingest ran successfully?
journalctl -u twin-ingest.service -n 10 --no-pager

# Export ran successfully (only if twin-export.timer is enabled)?
journalctl -u twin-export.service -n 10 --no-pager

# Master DB exists and is owned by twin?
ls -ld /var/lib/twin /var/lib/twin/incoming
sudo -u twin psql -d twin -c "\dt"
sudo -u twin psql -d twin -c "SELECT count(*) FROM telemetry;"

# Incoming directory writable by twin?
sudo -u twin test -w /var/lib/twin/incoming && echo "incoming writable"
```

## Backup and restore

### Backup

```bash
# On twin-server:
sudo -u twin pg_dump -d twin > /var/lib/twin/twin_backup_$(date +%F).sql
# Copy the SQL dump off the host (e.g. to the Hermes machine):
scp twin-server:/var/lib/twin/twin_backup_*.sql /local/backup/path/
```

### Restore

```bash
# On twin-server, as root:
sudo -u postgres dropdb --if-exists twin
sudo -u postgres createdb -O twin -T template0 -E UTF8 --locale=C.UTF-8 twin
sudo -u twin psql -d twin -f /var/lib/twin/twin_backup_*.sql
```

## Files installed by install.sh

| File | Purpose |
|---|---|
| `/etc/postgresql/15/main/conf.d/twin.conf` | PostgreSQL tuning (shared_buffers, work_mem, timezone UTC, max_connections) |
| `/usr/local/bin/twin-ingest.py` | Merges incoming Pi SQLite DB into master DB |
| `/usr/local/bin/twin-export.py` | Exports master DB to `data/latest.json`, pushes to GitHub Pages |
| `/etc/systemd/system/twin-ingest.service` | Ingest service (User=twin, oneshot) |
| `/etc/systemd/system/twin-ingest.timer` | Runs ingest every 5 minutes |
| `/etc/systemd/system/twin-export.service` | Export service (User=twin, oneshot) |
| `/etc/systemd/system/twin-export.timer` | Runs export every 5 minutes |
| `/var/lib/twin/` | Master DB directory (owned by twin) |
| `/var/lib/twin/incoming/` | Incoming Pi sync directory (owned by twin) |

## Data flow

```
Pi (collector) → rsync → /var/lib/twin/incoming/ (twin-server)
                                      ↓ twin-ingest (every 5 min)
                    /var/lib/twin/telemetry.db (master DB, PostgreSQL-backed schema)
                                      ↓ twin-export (every 5 min)
                              data/latest.json → gh-pages → GitHub Pages
```

## Privacy

No GPS/position data is published to GitHub Pages. `twin-export.py` writes only
OBD telemetry (rpm, speed_kmh, coolant_c, battery_v, fuel_pct) and diagnostics
to `data/latest.json`. Real GPS coordinates (lat/lon/alt_m) are collected on the
Pi and stored in the master DB on the twin server, but never exported to the
public dashboard.

## Retiring the old synthetic generator (do not remove yet)

The server still carries the legacy synthetic test-data setup from before the
Pi produced its own OBD data. It can be retired once the Pi-to-PostgreSQL
pipeline is fully proven:

| Path | Owner | Purpose |
|---|---|---|
| `/opt/twin-synthetic/gen_synthetic_pi_db.py` | root | Legacy synthetic DB generator |
| `/var/lib/twin/incoming-synthetic/` | twin | Legacy incoming directory |
| `/var/lib/twin/incoming-synthetic/telemetry_synthetic.db` | root | Legacy synthetic telemetry DB |
| `/var/lib/twin/telemetry-synthetic.db` | twin | Legacy master DB |

Retirement steps (not yet performed):
1. Stop and disable `twin-ingest.timer` if it points at the synthetic paths.
2. Confirm `twin-ingest.service` now uses `/var/lib/twin/telemetry.db` and `/var/lib/twin/incoming`.
3. Verify the new `twin` database receives real/synthetic Pi data via `incoming/`.
4. Remove `/opt/twin-synthetic/`, `/var/lib/twin/incoming-synthetic/`, and `/var/lib/twin/telemetry-synthetic.db`.

## Testing the ingest

`twin-ingest.py` must be tested against a real PostgreSQL instance (mock
tests miss real type adaptation and transaction behavior). This was done
manually on 2026-12-30 for server/ingest.py sha256 `e4a133d3`. An automated
integration test is still to do.

Manual test checklist:
1. Import: Place a SQLite telemetry.db in `/var/lib/twin/incoming/`, run
   `twin-ingest.service`, verify rows appear in `twin.telemetry`.
2. Second run writes 0 rows: Re-run the service, confirm no duplicate rows
   are inserted (`last_rowid` in `ingest_state` prevents re-ingestion).
3. Recreated Pi database: Replace the SQLite file with a new one (lower
   max rowid), re-run, confirm the service starts from rowid 0 without
   duplicating existing rows.
4. Damaged file: Replace the SQLite file with garbage, re-run, confirm the
   service rolls back and changes nothing.

## Anomaly detection

Anomaly detection runs on the twin-server via `twin-anomaly.py`. Training is a
**manual** step and must only use real trips (`source=obd`) — never synthetic
test data, since faults must not be learned as "normal". At least 10 h of
engine-running time is required before training.

Manual training flow:

```bash
# 1. Check data availability (hours with engine running)
sudo -u twin python3 /usr/local/bin/twin-anomaly.py status

# 2. Train on real trips only (manual decision; faults must not be learned as normal)
sudo -u twin python3 /usr/local/bin/twin-anomaly.py train --source obd

# 3. Score new windows (runs automatically every 5 min via twin-anomaly.timer)
sudo -u twin python3 /usr/local/bin/twin-anomaly.py score
```

- `twin-anomaly.py train --source obd` — trains a masked autoencoder on normal
  trips and activates the model. Requires ≥10 h of engine-running data.
- `twin-anomaly.py score` — scores new windows against the active model and
  writes results to the `anomaly` table. Runs via `twin-anomaly.timer` (3 min
  initial delay, every 5 min thereafter).
- `twin-anomaly.py status` — reports engine-running hours per source and the
  active model.

Schema: `server/anomaly/anomaly.sql` creates `anomaly_model` and `anomaly`
tables. The `grafana_ro` role (if it exists) is granted SELECT on both tables.

## Security

- PostgreSQL listens on the network (`listen_addresses = '*'`), but only the
  read-only role `grafana_ro` may connect, and only from 192.168.68.120
  (`pg_hba.conf`: `host twin grafana_ro 192.168.68.120/32 scram-sha-256`).
  Local peer authentication is used for the `twin` system user — no password,
  no direct network access for `twin`.
- Role `twin` and database `twin` are owned by the `twin` system user.
- `grafana_ro` is a read-only role: SELECT only on `telemetry` and `diagnostics`,
  connection limit 8, no password in the repo.
- Grafana access (already configured on the server, do not change there):
  - `/etc/postgresql/15/main/conf.d/network.conf` with `listen_addresses = '*'`
  - `pg_hba.conf` line: `host twin grafana_ro 192.168.68.120/32 scram-sha-256`
  - Role `grafana_ro` has SELECT on `telemetry` and `diagnostics`, read-only,
    connection limit 8. The password is not stored in this repository.
- No secrets, private keys, or credentials are stored in this repository.
