# VW T6 Digital Twin

Digitaler Zwilling eines VW T6 Transporter/Caravelle, Bj. 2017.

## Aufbau

```
pi/         Software, die auf dem Raspberry Pi 2 im Bus läuft (Details: pi/README.md)
server/     Ingest + Export-Skripte für den twin-server (Intel NUC, Proxmox LXC)
dashboard/  Statisches GitHub-Pages-Dashboard (Chart.js + Three.js)
docs/       Architektur, BOM
grafana/    Grafana-Dashboard (PostgreSQL-Datenquelle)
```

## Quickstart

1. **Pi (Pi 2) vorbereiten** — siehe `pi/install.sh` und `pi/README.md`
2. **twin-server (NUC/LXC) einrichten** — siehe `server/install.sh`
3. **Dashboard** — `dashboard/index.html` wird per `server/export_json.py` mit `data/latest.json` versorgt und nach GitHub Pages gepusht.

Details: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), [docs/BOM.md](docs/BOM.md)

## Dashboard

[Dashboard auf GitHub Pages öffnen](https://go34iwb.github.io/vw-t6-twin/)

- Schwarzes Cockpit mit den Reitern **Cockpit**, **Diagnose**, **Telemetrie**, **System** und **3D-Garage**; Navigation auch per Pfeiltasten und Direktlink (`#cockpit`, `#diagnose`, `#telemetrie`, `#system`, `#garage`).
- Transparente VW-T6-Caravelle-Draufsicht mit schematischem Frontantrieb und **8 Sitzen (2 + 3 + 3)**: zwei Einzelsitze vorn und zwei nachfolgende 3er-Reihen.
- Grün pulsierend: Kraftstoffversorgung und Kraftübertragung. Gelb pulsierend: Informationswege von Motor/Steuergerät über OBD-II zum Raspberry Pi und NUC.
- Rote transparente Pulse zeigen Systeme mit gespeicherten OBD-II-Fehlercodes aus dem letzten Diagnose-Snapshot. Graue Ringe markieren mögliche Diagnosebereiche, nicht bestätigte Fehler. Herstellerabhängige oder nicht eindeutig zuordenbare Codes werden als **unverortet** angezeigt; die Systemzuordnung ist keine Bauteildiagnose.
- Die 3D-Garage enthält ein eigenständig modelliertes Caravelle-Modell mit acht Sitzen, Röntgenmodus, Perspektiv-/Drauf-/Seitenansicht, Drehen und Zoomen sowie denselben Fluss- und Diagnosezuständen wie die Draufsicht.
- Beide Flussebenen sind zwischen Cockpit und 3D synchron schaltbar. Die Animation lässt sich pausieren, respektiert reduzierte Bewegung und stoppt im unsichtbaren 3D-Tab.
- Messwerte, GPS-Karte und 24-Stunden-Verläufe verwenden ausschließlich den letzten JSON-Export. Fehlende Daten werden nicht durch erfundene Messwerte ersetzt. Die Flussanimation ist illustrativ, kein Live-Stream und kein Nachweis einer fahrzeugspezifischen Antriebsausstattung.
- GPS-Positionsdaten (lat/lon/alt_m) werden **nicht** auf GitHub Pages veröffentlicht. Sie bleiben in der PostgreSQL-Datenbank auf dem twin-server und können lokal über das Grafana-Dashboard eingesehen werden.
- Die Diagnose unterscheidet erfolgreiche leere Auslesung, fehlende Unterstützung, Auslesefehler und veraltete Snapshots. Es werden nur gespeicherte Standard-OBD-II-DTCs und der MIL-Status gelesen, niemals Fehler gelöscht oder Stellglieder angesteuert. Dies ersetzt keinen vollständigen VW-Steuergeräte-Scan und keine Werkstattprüfung.

Die erweiterte Diagnose-Pipeline muss auch auf Pi und Twin-Server ausgerollt werden; ein Dashboard-Push allein aktualisiert diese Geräte nicht. Migration, Datenformat und Deployment sind in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) beschrieben.
Die öffentliche Page und ihr Datenexport können Diagnosedaten offenlegen, aber keine GPS-Positionsdaten.

Die statische Oberfläche besteht aus `dashboard/index.html`, `dashboard/dashboard.css`, `dashboard/dashboard.js` und `dashboard/garage.js`. Zum Veröffentlichen alle vier Dateien in das Wurzelverzeichnis des Branches `gh-pages` übernehmen; dessen vorhandenes `data/`-Verzeichnis erhalten. Der Server aktualisiert weiterhin nur `data/latest.json`. GitHub Pages veröffentlicht den Branch `gh-pages` (Verzeichnis `/`). Die vorherige, nur auf `gh-pages` vorhandene Oberfläche bleibt dort als `technik.html` erhalten und ist im Footer über „Bisherige Ansicht“ verlinkt. Ihre Ressourcen (`drivetrain.js`, `assets/` und Dokumentation) beim Veröffentlichen ebenfalls erhalten. Beim erstmaligen Umstieg die bisherige Root-`index.html` vor dem Ersetzen nach `technik.html` kopieren; bei späteren Veröffentlichungen diese Datei nicht überschreiben.

## Services, config und Datenfluss

- **Pi (Pi 2):** `collector.py` liest GPS via gpsd und synthetische OBD-Werte, schreibt in `/var/lib/twin/telemetry.db` (SQLite, WAL). `sync.py` pusht per rsync-ssh alle 60 Sekunden zum twin-server.
- **twin-server (Intel NUC, Proxmox LXC):** PostgreSQL 15 Master-DB `twin`. `twin-ingest` merged eingehende Pi-DBs idempotent in die Master-DB. `twin-export` baut `data/latest.json` (nur OBD + Diagnose, keine GPS-Positionen) und pusht nach GitHub Pages.
- **Dashboard:** GitHub Pages lädt `data/latest.json` und rendert Chart.js-Grafiken.

## Datenfluss

```
G-Mouse GPS → gpsd → collector.py ──┐
                                   ├─► /var/lib/twin/telemetry.db (SQLite, WAL)
synthetic/ELM327 OBD ───────────────┘                                               │
                                                                                  rsync (1 min)
                                                                                  ▼
                                                                        twin-server: /var/lib/twin/incoming/telemetry.db
                                                                                  │
                                                                              twin-ingest → PostgreSQL master DB → export_json → dashboard → GitHub Pages
```

GPS hat kein Fix → `lat`/`lon` bleiben leer; OBD-Werte werden trotzdem geschrieben. GPS-Positionsdaten werden **nicht** nach GitHub Pages veröffentlicht, sondern bleiben in der PostgreSQL-Datenbank auf dem twin-server.

## Services, Konfiguration und Datenfluss

Alle Einstellungen für den Pi leben in `/etc/default/vw-t6-twin` (installiert aus `pi/config/vw-t6-twin`). Alle Einstellungen für den twin-server leben in `server/install.sh`.

### Pi (Raspberry Pi 2)

| Setting | Bedeutung |
|---------|-----------|
| `TWIN_OBD_SOURCE` | `synthetic` (Standard) oder `elm327` — Wechsel ohne Code-Änderung |
| `TWIN_REMOTE` | Sync-Ziel; LAN-Adresse zu Hause, Tailsdale-IP unterwegs |
| `TWIN_SYNC_INTERVAL` | Sync-Takt in Sekunden (Standard 60) |
| `TWIN_IGN_DELAY` | Zündungs-Aus → Verzögerung bis zum Herunterfahren (Standard 60) |
| `TWIN_IGN_DRYRUN` | `1` = nur loggen, kein Herunterfahren |

| Dienst | Aktiviert? | Zweck |
|--------|------------|-------|
| `collector.service` | ja | Mergt echtes GPS (gpsd) + wechselbare OBD in die SQLite-DB |
| `sync.timer` | ja | Löst `sync.service` jede Minute aus |
| `sync.service` | — | Pusht `telemetry.db` zum twin-server (einmalig) |
| `ignition_watch.service` | **nein** | Zündungs-Watchdog — nur installiert, erst nach Test aktivieren |

## Zugang

- **Zu Hause:** `ssh t6-pi` → LAN-IP 192.168.68.104 (DHCP-Reservierung auf dem TP-Link Router), schlüsselbasiertes Login für Nutzer `clemens`; Passwort-Login wird deaktiviert.
- **Unterwegs:** geplant via Tailscale (noch nicht eingerichtet). Geplante Schritte:
  1. Tailscale auf dem Pi und dem twin-server installieren.
  2. `tailscale up` mit einem Auth-Key auf beiden Seiten.
  3. `TWIN_REMOTE` in `/etc/default/vw-t6-twin` auf die Twin-Server-Tailscale-IP ändern und `sync.timer` neu starten.
  4. Sync über das Tailnet testen.

## Fehlerbehebung

- **gpsd:** `systemctl status gpsd`, `gpspipe -w -n 10` oder `cgps -s` (innenräume passiert eventuell kein Fix — Status melden). `/dev/serial/by-id/` und `/etc/default/gpsd` (`DEVICES`, `GPSD_OPTIONS="-n"`, `USBAUTO="true"`) prüfen.
- **Collector:** `systemctl status collector.service`, `journalctl -u collector.service -f`.
- **Sync:** `systemctl status sync.timer sync.service`, `journalctl -u sync.service -f`, `TWIN_REMOTE` zeigt auf die richtige Adresse.
- **Datenbank:** `sqlite3 /var/lib/twin/telemetry.db "SELECT * FROM telemetry ORDER BY ts DESC LIMIT 10;"`
- **Zündung:** `journalctl -u ignition_watch.service -f`, GPIO3 prüfen mit `gpio read 3` oder `raspi-gpio get 3`.

## SD-Karten-Schonung

`log2ram` ist nicht in den Raspbian Bookworm-Repositorys verfügbar und wurde bewusst nicht installiert. SD-Karten-Verschleiß wird stattdessen mit persistentem journald-Logging reduziert, begrenzt auf 50 MB, installiert durch `install.sh`:

```
/etc/systemd/journald.conf.d/vw-t6-twin.conf:
  [Journal]
  Storage=persistent
  SystemMaxUse=50M
  SyncIntervalSec=5m
```

`systemd-journald` wird nach dem Schreiben der Drop-in-Datei neu gestartet. Die Drop-in-Datei ist idempotent: wiederholtes Ausführen von `install.sh` schreibt dieselbe Datei und startet den Dienst neu — das ist sicher.

## Systemd-Watchdog

`install.sh` installiert auch einen systemd-Laufzeit-Watchdog:

```
[Manager]
RuntimeWatchdogSec=1min
```

Wenn das System hängen bleibt und die Watchdog innerhalb einer Minute nicht bedient wird, startet der Pi neu. Dies tritt erst nach dem nächsten Neustart in Kraft — `install.sh` führt kein `systemctl daemon-reexec` aus, daher wird kein laufender Dienst unterbrochen.

## Uhrzeitsynchronisation (chrony + GPS)

`chrony` hält die Systemuhr synchron. Es nutzt die System-eigenen Internet-NTP-Server plus den GPS-Empfänger als zusätzliche Zeitquelle über Shared Memory (`/dev/shm`) — `refclock SHM 0`, konfiguriert in `/etc/chrony/conf.d/gps.conf`. Der GPS liefert eine stabile NMEA-Zeitreferenz; chrony kombiniert sie mit den Internet-Servern und wählt automatisch die beste Quelle aus.

`collector.py` wartet, bis chrony eine synchronisierte Uhr meldet (`chronyc waitsync 1`), bevor die OBD/GPS-Worker gestartet werden, sodass keine Telemetrie-Zeilen mit nicht synchronisiertem Zeitstempel geschrieben werden.

Synchronisation prüfen:

```bash
chronyc sources        # GPS sollte mit Reach > 0 gelistet sein
chronyc tracking       # zeigt „Leap status: Normal“ wenn synchronisiert
```

**Warnung:** Niemals `gpsd` auf dem Pi 2 neu starten oder anhalten — das hängt das System oder das USB-WLAN ab. `chrony` allein neu zu starten ist sicher.
