#!/bin/bash
# VW T6 Digital Twin — twin-server bootstrap (Proxmox LXC, Debian 12)
# Hardware-as-configured: 1 vCPU, 1024 MB RAM, 20 GB disk, onboot enabled.
# PostgreSQL 15 (Debian 12), local peer auth, role 'twin', database 'twin'.
#
# Idempotent: safe to run repeatedly.
# Do not change or run anything on the server manually — this script is the
# single source of truth for the server configuration.
set -euo pipefail

echo "=== VW T6 Digital Twin — twin-server install ==="

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Ensure the twin system user exists before anything uses sudo -u twin
id twin >/dev/null 2>&1 || sudo useradd -m -s /bin/bash twin

echo "[1/8] Packages (apt)"
sudo apt-get update
sudo apt-get install -y \
    postgresql python3 python3-psycopg2 python3-numpy rsync sqlite3 git openssh-server curl

echo "[2/8] PostgreSQL configuration"
PG_CONF_DIR="/etc/postgresql/15/main/conf.d"
PG_CONF_FILE="$PG_CONF_DIR/twin.conf"
sudo mkdir -p "$PG_CONF_DIR"
sudo tee "$PG_CONF_FILE" >/dev/null <<'EOF'
shared_buffers = 128MB
work_mem = 4MB
maintenance_work_mem = 64MB
max_connections = 20
timezone = 'UTC'
EOF
echo "   -> $PG_CONF_FILE installed"

echo "[3/8] Restart PostgreSQL to apply configuration"
sudo systemctl enable --now postgresql
sudo systemctl restart postgresql
echo "   -> postgresql enabled and running"

echo "[4/8] PostgreSQL role and database (only if missing)"
sudo -u postgres psql -tAc "SELECT 1 FROM pg_roles WHERE rolname='twin'" | grep -q 1 || \
    sudo -u postgres createuser twin
echo "   -> role 'twin' ensured"
sudo -u postgres psql -tAc "SELECT 1 FROM pg_database WHERE datname='twin'" | grep -q 1 || \
    sudo -u postgres createdb -O twin -T template0 -E UTF8 --locale=C.UTF-8 twin
echo "   -> database 'twin' owned by 'twin' ensured"

echo "[5/8] Twin data directory"
sudo mkdir -p /var/lib/twin/incoming /var/lib/twin
sudo chown -R twin:twin /var/lib/twin
echo "   -> /var/lib/twin and /var/lib/twin/incoming owned by twin:twin"

echo "[6/8] Apply schema"
sudo -u twin psql -d twin -f "$SCRIPT_DIR/schema.sql"
echo "   -> schema applied"

echo "[7/8] Apply anomaly schema"
sudo -u twin psql -d twin -f "$SCRIPT_DIR/anomaly/anomaly.sql"
echo "   -> anomaly schema applied"

echo "[8/8] Install twin-ingest.py, twin-anomaly.py, systemd units, timers"
sudo install -m 0755 "$SCRIPT_DIR/ingest.py" /usr/local/bin/twin-ingest.py
sudo install -m 0755 "$SCRIPT_DIR/receive.py" /usr/local/bin/twin-receive.py
sudo install -m 0755 "$SCRIPT_DIR/export_json.py" /usr/local/bin/twin-export.py
sudo install -m 0755 "$SCRIPT_DIR/anomaly/anomaly.py" /usr/local/bin/twin-anomaly.py
sudo cp "$SCRIPT_DIR/systemd/twin-ingest.service" "$SCRIPT_DIR/systemd/twin-ingest.timer" \
      "$SCRIPT_DIR/systemd/twin-export.service" "$SCRIPT_DIR/systemd/twin-export.timer" \
      "$SCRIPT_DIR/systemd/twin-anomaly.service" "$SCRIPT_DIR/systemd/twin-anomaly.timer" /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now twin-anomaly.timer
# twin-ingest.timer is no longer enabled: the Pi sends rows straight to
# twin-receive.py. It stays installed for importing a complete telemetry.db.
# twin-export.timer installed but NOT enabled: publishing is manual
if sudo -u postgres psql -tAc "SELECT 1 FROM pg_roles WHERE rolname='grafana_ro'" | grep -q 1; then
  sudo -u twin psql -d twin -c "GRANT SELECT ON TABLE anomaly, anomaly_model TO grafana_ro" >/dev/null
  echo "   -> granted SELECT on anomaly, anomaly_model to grafana_ro"
fi
echo "   -> twin-anomaly.timer enabled; twin-ingest.timer and twin-export.timer installed but NOT enabled"

echo
echo "=== Install done ==="
echo "Services: systemctl status twin-ingest.timer twin-export.timer postgresql"
echo "Logs:     journalctl -u twin-ingest.service -f | journalctl -u twin-export.service -f"
echo "Master DB: /var/lib/twin/telemetry.db (owned by twin)"
echo "Incoming:  /var/lib/twin/incoming/ (owned by twin)"
echo "Config:    /etc/postgresql/15/main/conf.d/twin.conf"
echo "Ingest:    /usr/local/bin/twin-ingest.py"
