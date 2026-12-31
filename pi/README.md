# VW T6 Digital Twin — Raspberry Pi 2 setup

Software that runs on the Raspberry Pi 2 Model B in the VW T6 bus: GPS (real,
via gpsd), OBD (synthetic for now, switchable to ELM327), continuous sync to
the twin server, and an ignition watchdog for graceful shutdown.

## Hardware

- **Raspberry Pi 2 Model B** (NOT a 3B+), armv7l
- **Raspberry Pi OS Legacy (Bookworm) Lite, 32-bit**
- **Wi-Fi:** Edimax EW-7811Un USB dongle (Realtek RTL8188CUS)
- **GPS:** USB G-Mouse (u-blox 7, NMEA 9600 baud), usually `/dev/ttyACM0`
  with a stable `/dev/serial/by-id/usb-u-blox_...` path
- **No Bluetooth, no ADS1115, no GPS HAT**
- **Ignition signal:** optocoupler on GPIO3 (physical pin 5)
  - LOW = ignition on, HIGH = ignition off
- **Power:** from the leisure battery via a 12V→5V converter

## Installation on the Pi

The Pi is reachable as `ssh t6-pi` (user `clemens`, passwordless sudo). A
DHCP reservation for `t6-pi` (192.168.68.104) exists on the TP-Link router.

Use a sparse checkout so only `pi/` is fetched (the Pi is slow and has limited
storage):

```bash
git clone --filter=blob:none --no-checkout \
    --branch main https://github.com/go34iwb/vw-t6-twin.git ~/vw-t6-twin
cd ~/vw-t6-twin
git sparse-checkout set pi
git checkout main
```

Then run the bootstrap:

```bash
cd ~/vw-t6-twin/pi
sudo ./install.sh
```

`install.sh` is idempotent and safe to run repeatedly.

### Updating

```bash
cd ~/vw-t6-twin
git pull
git checkout main        # if not already on the branch
cd pi
sudo ./install.sh
```

## Services, config and data flow

### Config file

All settings live in `/etc/default/vw-t6-twin` (installed from
`pi/config/vw-t6-twin`). Edit it, then restart the affected service:

```bash
sudo systemctl restart collector.service   # after OBD/GPS changes
sudo systemctl restart sync.timer          # after sync changes
```

Key settings:

| Setting | Meaning |
|---|---|
| `TWIN_OBD_SOURCE` | `synthetic` (default) or `elm327` — switch without touching code |
| `TWIN_REMOTE` | Sync target `user@host`; Tailscale address, works at home and on the road |
| `TWIN_KEEP_DAYS` | Confirmed rows are deleted on the Pi after this many days (default 14) |
| `TWIN_IGN_DELAY` | Ignition-off → shutdown delay in seconds (default 180) |
| `TWIN_IGN_DRYRUN` | `1` = log only, no shutdown |

### Services

| Service | Enabled? | Purpose |
|---|---|---|
| `collector.service` | yes | Merges real GPS (gpsd) + switchable OBD into SQLite DB |
| `sync.timer` | yes | Triggers `sync.service` every 1 min |
| `sync.service` | — | Sends new rows to the twin server (oneshot) |
| `ignition_watch.service` | **no** | Ignition watchdog — install only, enable after testing |

The collector service unit name on disk is `collector.service`; systemd exposes
it as `vw-t6-collector.service` only if renamed — here it stays
`collector.service`. Use `systemctl status collector.service sync.timer
ignition_watch.service`.

### Data flow

```
G-Mouse GPS → gpsd → collector.py ──┐
                                   ├─► /var/lib/twin/telemetry.db (SQLite, WAL)
synthetic/ELM327 OBD ───────────────┘                                               │
                                                                    new rows over SSH (1 min)
                                                                                  ▼
                                                                        twin-server: twin-receive.py
                                                                                  │
                                                                              PostgreSQL → Grafana, autoencoder
```

Without a GPS fix no GPS rows are written; OBD values are still written.

### Transfer

`sync.py` sends only rows added since the last confirmed transfer. The server
confirms after its database commit; only then the position (`sync_state` table)
moves on. Offline is no problem: everything stays on the Pi and follows later,
up to 100,000 rows per table and run. Confirmed rows are deleted after `TWIN_KEEP_DAYS`.

## Switching from synthetic to real OBD

1. Install hardware: USB Bluetooth dongle + ELM327 adapter, **or** a USB OBD
   adapter directly.
2. Pair the ELM327 once (`bluetoothctl`: power on, scan on, pair <MAC>, trust
   <MAC>, bind rfcomm).
3. Edit `/etc/default/vw-t6-twin`: set `TWIN_OBD_SOURCE=elm327`.
4. Restart the collector: `sudo systemctl restart collector.service`.
5. Verify: `journalctl -u collector.service -f` should show real OBD values.

## Ignition test

The ignition watchdog is **installed but not enabled** — do not enable it until
you have a test jumper, otherwise the Pi shuts down after 180 s.

- **Ignition ON:** Dupont jumper between pin 5 (GPIO3) and pin 6 (GND) → GPIO3
  reads LOW.
- **Ignition OFF:** jumper removed → GPIO3 reads HIGH (internal pull-up).

Dry-run test (log only, no shutdown):

```bash
sudo systemctl stop ignition_watch.service 2>/dev/null || true
TWIN_IGN_DELAY=10 TWIN_IGN_DRYRUN=1 \
    sudo python3 /opt/vw-t6-twin/ignition_watch.py
```

Then remove the jumper; after 10 s you should see a "DRYRUN: would poweroff"
log line but no shutdown. With a real jumper cycle (insert → wait <10 s →
remove) the shutdown is cancelled.

To enable for real (after successful testing):

```bash
sudo systemctl enable --now ignition_watch.service
```

## Access

- **At home:** `ssh t6-pi` → LAN IP 192.168.68.104 (DHCP reservation on the
  TP-Link router), key-based login for user `clemens`; password login will be
  disabled.
- **On the road:** `t6-pi` is in the Tailnet (`tailscale up --accept-dns=false`,
  key expiry disabled) and is reachable whenever it has internet, e.g. through a
  phone hotspot stored in NetworkManager with a lower priority than the home Wi-Fi.

## Troubleshooting

- **gpsd:** `systemctl status gpsd`, `gpspipe -w -n 10` or `cgps -s` (indoors
  a fix may not happen — report the status). Check `/dev/serial/by-id/` and
  `/etc/default/gpsd` (`DEVICES`, `GPSD_OPTIONS="-n"`, `USBAUTO="true"`).
- **Collector:** `systemctl status collector.service`,
  `journalctl -u collector.service -f`.
- **Sync:** `systemctl status sync.timer sync.service`,
  `journalctl -u sync.service -f`, `TWIN_REMOTE` points at the right address.
- **Database:** `sqlite3 /var/lib/twin/telemetry.db "SELECT * FROM telemetry
  ORDER BY ts DESC LIMIT 10;"`
- **Ignition:** `journalctl -u ignition_watch.service -f`, verify GPIO3 with
  `gpio read 3` or `raspi-gpio get 3`.

## SD card wear reduction

`log2ram` is not available in the Raspbian Bookworm repositories and was
deliberately not installed. SD wear is instead reduced with persistent
journald logging capped at 50 M, installed by `install.sh`:

```
/etc/systemd/journald.conf.d/vw-t6-twin.conf:
  [Journal]
  Storage=persistent
  SystemMaxUse=50M
  SyncIntervalSec=5m
```

`systemd-journald` is restarted after the drop-in is written. The drop-in is
idempotent: rerunning `install.sh` rewrites the same file and restarts the
service, which is safe.

## Systemd watchdog

`install.sh` also installs a systemd runtime watchdog:

```
[Manager]
RuntimeWatchdogSec=1min
```

If the system hangs and cannot service the watchdog for 1 minute, systemd
reboots the Pi automatically. This takes effect after the next reboot —
`install.sh` does not run `systemctl daemon-reexec`, so no running service is
interrupted.

## Clock synchronisation (chrony + GPS)

`chrony` keeps the system clock in sync. It uses the system's default internet
NTP servers plus the GPS receiver as an additional time source via shared
memory (`/dev/shm`) — `refclock SHM 0`, configured in
`/etc/chrony/conf.d/gps.conf`. The GPS provides a stable NMEA time reference;
chrony combines it with internet servers and selects the best source
automatically.

`collector.py` waits for chrony to report a synchronised clock
(`chronyc waitsync 1`) before starting the OBD/GPS workers, so no telemetry
rows are written with an unsynchronised timestamp.

Check synchronisation:

```bash
chronyc sources        # GPS should be listed with Reach > 0
chronyc tracking       # shows "Leap status: Normal" when synced
```

**Warning:** Never restart or stop `gpsd` on the Pi 2 — it hangs the system or its USB Wi-Fi. Restarting `chrony` alone is safe.



