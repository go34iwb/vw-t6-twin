#!/usr/bin/env python3
"""
Syncs the local SQLite WAL DB to the twin server via rsync-ssh.
The server-side ingest script merges rows idempotently.

Target is configurable via TWIN_REMOTE (default: twin server's LAN address
at home, no Tailscale). On the road, point TWIN_REMOTE at the Tailscale IP.
"""

import os
import subprocess
import logging

DB = os.environ.get("TWIN_DB", "/var/lib/twin/telemetry.db")
DEST = os.environ.get("TWIN_REMOTE",
                      "twin@192.168.68.118:/var/lib/twin/incoming/telemetry.db")
SSH_KEY = os.environ.get("TWIN_SSH_KEY", "/root/.ssh/twin-sync")
SSH_OPTS = ["-o", "StrictHostKeyChecking=accept-new",
            "-o", "ConnectTimeout=10",
            "-o", "BatchMode=yes",
            "-o", "IdentityFile=" + SSH_KEY]

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("sync")


def main():
    # ensure no open writer blocks copy: force WAL checkpoint
    import sqlite3
    conn = sqlite3.connect(DB, timeout=10)
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()

    cmd = ["rsync", "-az", "-e", "ssh " + " ".join(SSH_OPTS), DB, DEST]
    log.info("running: %s", " ".join(cmd))
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if r.returncode == 0:
        log.info("sync ok -> %s", DEST)
    else:
        log.error("sync failed rc=%d stderr=%s", r.returncode, r.stderr)


if __name__ == "__main__":
    main()
