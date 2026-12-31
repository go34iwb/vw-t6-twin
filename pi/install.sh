#!/bin/bash
# VW T6 Digital Twin — Pi 2 bootstrap (Raspberry Pi OS Legacy Bookworm Lite 32-bit)
# Hardware: Pi 2 Model B, Edimax USB Wi-Fi, u-blox G-Mouse GPS (USB, /dev/ttyACM0),
#           no Bluetooth, no ADS1115, ignition via optocoupler on GPIO3 (pin 5).
#
# Idempotent: safe to run repeatedly.
# Never touches an active Wi-Fi connection.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"

# --- Source default config if present -------------------------------------
CONFIG_FILE="${TWIN_CONFIG_FILE:-/etc/default/vw-t6-twin}"
if [ -f "$CONFIG_FILE" ]; then
  # shellcheck disable=SC1090
  . "$CONFIG_FILE"
fi

# Defaults
TWIN_DB="${TWIN_DB:-/var/lib/twin/telemetry.db}"
TWIN_REMOTE="${TWIN_REMOTE:-twin@192.168.68.118:/var/lib/twin/incoming/telemetry.db}"
OPT_DIR="/opt/vw-t6-twin"

echo "=== VW T6 Digital Twin — Pi 2 install ==="

echo "[1/8] Packages (apt; prefer apt over pip on the slow Pi 2)"
sudo apt-get update
sudo apt-get install -y --no-install-recommends \
    python3 python3-venv git rsync gpsd sqlite3 python3-rpi.gpio python3-pip chrony

echo "[2/8] Python dependencies (apt first, pip only when no apt package)"
if ! dpkg -s python3-gpsd >/dev/null 2>&1; then
  sudo python3 -m pip install --break-system-packages gpsd-py3 || \
    echo "   !! pip install gpsd-py3 failed (gpsd-py3 may arrive via apt instead)"
fi

echo "[3/8] Wi-Fi — skip if an active Wi-Fi connection already exists"
ACTIVE_WIFI=$(nmcli -t -f ACTIVE,NAME connection show 2>/dev/null \
              | grep '^yes:' | head -1 | cut -d: -f2 || true)
if [ -n "$ACTIVE_WIFI" ]; then
  echo "   -> SKIP: active Wi-Fi connection '$ACTIVE_WIFI' exists, leaving it untouched"
else
  echo "   -> No active Wi-Fi connection found; not configuring Wi-Fi"
  echo "      (no credentials supplied — add a connection manually with nmcli if needed)"
fi

echo "[4/8] gpsd — USB G-Mouse via /dev/serial/by-id (fallback /dev/ttyACM0)"
GPS_DEV=""
BY_ID=$(ls -1 /dev/serial/by-id/*u-blox* 2>/dev/null | head -1 || true)
if [ -n "$BY_ID" ]; then
  GPS_DEV="$BY_ID"
  echo "   -> Using stable by-id path: $GPS_DEV"
else
  GPS_DEV="/dev/ttyACM0"
  echo "   -> No by-id path found, using fallback: $GPS_DEV"
fi
sudo sed -i "s|^DEVICES=.*|DEVICES=\"$GPS_DEV\"|" /etc/default/gpsd
sudo sed -i 's/^GPSD_OPTIONS=.*/GPSD_OPTIONS="-n"/' /etc/default/gpsd
if grep -q '^USBAUTO=' /etc/default/gpsd; then
  sudo sed -i 's/^USBAUTO=.*/USBAUTO="true"/' /etc/default/gpsd
else
  echo 'USBAUTO="true"' | sudo tee -a /etc/default/gpsd >/dev/null
fi
sudo usermod -aG dialout clemens 2>/dev/null || true
sudo usermod -aG dialout gpsd 2>/dev/null || true
sudo systemctl enable --now gpsd
echo "   -> gpsd on $GPS_DEV, GPSD_OPTIONS='-n', USBAUTO='true'"

echo "[5/8] chrony GPS time source via SHM"
sudo mkdir -p /etc/chrony/conf.d
sudo tee /etc/chrony/conf.d/gps.conf >/dev/null <<'EOF'
refclock SHM 0 refid GPS poll 4 precision 1e-1 offset 0.1 delay 0.2
EOF
sudo sed -i 's/^makestep .*/makestep 1 -1/' /etc/chrony/chrony.conf
sudo systemctl enable chrony
# Do not restart gpsd here: on the Pi 2 this hangs the system or its USB Wi-Fi.
sudo systemctl restart chrony
echo "   -> chrony enabled with GPS refclock; internet NTP servers unchanged"

echo "[6/8] journald persistent logs (SD card wear reduction, replaces log2ram)"
sudo mkdir -p /etc/systemd/journald.conf.d
sudo tee /etc/systemd/journald.conf.d/vw-t6-twin.conf >/dev/null <<'EOF'
[Journal]
Storage=persistent
SystemMaxUse=50M
SyncIntervalSec=5m
EOF
sudo systemctl restart systemd-journald
echo "   -> journald: Storage=persistent, SystemMaxUse=50M, SyncIntervalSec=5m"

echo "[6b/8] systemd watchdog (reboots on hang)"
sudo mkdir -p /etc/systemd/system.conf.d
sudo tee /etc/systemd/system.conf.d/watchdog.conf >/dev/null <<'EOF'
[Manager]
RuntimeWatchdogSec=1min
EOF
echo "   -> watchdog: RuntimeWatchdogSec=1min (takes effect after next reboot)"

echo "[7/8] Skipped for Pi 2 (no Tailscale, no Bluetooth/ELM327, no ADS1115)"
echo "   -> SKIP: Tailscale (added later for road use)"
echo "   -> SKIP: Bluetooth pairing / ELM327 (no BT hardware; synthetic OBD for now)"
echo "   -> SKIP: adafruit-ads1x15 / power_watch.service (no ADS1115 on Pi 2)"

echo "[8/8] Install software, config, services, SSH key"
sudo mkdir -p "$OPT_DIR" /var/lib/twin
sudo cp collector.py sync.py ignition_watch.py "$OPT_DIR/"
sudo chown -R root:root "$OPT_DIR"
sudo chmod +x "$OPT_DIR"/*.py

# Config file — only install on first run; never overwrite an existing config.
CONFIG_DEST="/etc/default/vw-t6-twin"
if [ -f "$CONFIG_DEST" ]; then
  sudo install -m 0644 config/vw-t6-twin "${CONFIG_DEST}.new"
  echo "   -> Existing config kept; new template written to ${CONFIG_DEST}.new"
else
  sudo install -m 0644 config/vw-t6-twin "$CONFIG_DEST"
  echo "   -> Config installed: $CONFIG_DEST"
fi

# Systemd units
sudo cp systemd/collector.service systemd/sync.service systemd/sync.timer \
      systemd/ignition_watch.service /etc/systemd/system/
sudo systemctl daemon-reload

# Enable collector + sync timer. ignition_watch.service is installed but
# intentionally NOT enabled (no test jumper yet).
sudo systemctl enable --now collector.service
sudo systemctl enable --now sync.timer
sudo systemctl restart collector.service

# Dedicated SSH key for syncing to the twin server (private key stays on the Pi)
KEY_FILE="/root/.ssh/twin-sync"
sudo mkdir -p /root/.ssh
sudo chmod 700 /root/.ssh
if [ ! -f "$KEY_FILE" ]; then
  ssh-keygen -t ed25519 -f "$KEY_FILE" -N "" -C "t6-pi-sync"
  echo "   -> Generated dedicated sync key: $KEY_FILE"
  echo "   -> PUBLIC KEY (install on twin server for user 'twin' in Part B):"
  sudo cat "${KEY_FILE}.pub"
else
  echo "   -> Sync key already present: $KEY_FILE"
fi
sudo chmod 600 "$KEY_FILE"
sudo chmod 644 "${KEY_FILE}.pub"

echo
echo "=== Install done ==="
echo "Services: systemctl status collector.service sync.timer ignition_watch.service"
echo "Logs:     journalctl -u collector.service -f  |  journalctl -u sync.service -f"
echo "Config:   /etc/default/vw-t6-twin (edit TWIN_OBD_SOURCE to switch synthetic->elm327)"
echo "DB:       $TWIN_DB"
echo "Sync:     systemctl start sync.service   (manual test)"
echo "WARNING: ignition_watch.service is installed but NOT enabled."
echo "         Do not enable until you have a test jumper on GPIO3/pin 5."
