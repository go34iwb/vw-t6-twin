# VW T6 Digital Twin

Digitaler Zwilling eines VW T6 (Bj. 2017): Ein Raspberry Pi im Bus zeichnet Fahrzeugdaten und GPS auf, ein Server zu Hause speichert sie, Grafana zeigt sie an, und ein Autoencoder sucht nach Auffälligkeiten.

> **Stand:** Die gesamte Strecke läuft im Heimnetz. Die OBD-Werte sind noch **simuliert** (`source = synthetic`), der Pi ist noch nicht im Bus eingebaut.

## Datenfluss

```
OBD-II (noch simuliert) ─┐
                         ├─► Raspberry Pi 2 ──SSH────► Twin-Server ──► Grafana (Heimnetz)
USB-GPS ─────────────────┘   SQLite          1 min     PostgreSQL  └─► Autoencoder
```

## Ordner

| Ordner | Inhalt |
|---|---|
| `pi/` | Software auf dem Raspberry Pi: Aufzeichnung, Übertragung, Zündungserkennung |
| `server/` | Twin-Server: Import nach PostgreSQL, Datenbankschema, Export |
| `server/anomaly/` | Autoencoder zur Erkennung von Auffälligkeiten |
| `grafana/` | Grafana-Dashboard und Anleitung zum Import |
| `dashboard/` | Öffentliche Webseite (GitHub Pages) |
| `docs/` | Architektur und Stückliste |
| `tests/` | Automatische Tests |

## Einrichtung

1. **Twin-Server:** [server/README.md](server/README.md)
2. **Raspberry Pi:** [pi/README.md](pi/README.md)
3. **Grafana:** [grafana/README.md](grafana/README.md)
4. **Autoencoder trainieren:** nach mindestens 10 Stunden echter Fahrt, siehe [server/README.md](server/README.md#anomaly-detection)

Hintergründe stehen in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), die Hardware in [docs/BOM.md](docs/BOM.md).

## Datenschutz

- **Positionen werden nie veröffentlicht.** Sie liegen nur auf dem Pi und in der Datenbank auf dem Twin-Server.
- Grafana ist nur im Heimnetz erreichbar.
- Der automatische Export auf die öffentliche Webseite ist **ausgeschaltet**.
- Passwörter und Schlüssel gehören nicht in dieses Repository.

## Öffentliche Webseite

[go34iwb.github.io/vw-t6-twin](https://go34iwb.github.io/vw-t6-twin/) zeigt den letzten Export. Ändert sich `dashboard/` auf `main`, veröffentlicht eine GitHub Action die Seite von selbst auf dem Branch `gh-pages`. `data/` und die ältere Ansicht `technik.html` bleiben dabei erhalten.

Fehlercodes sind gespeicherte Standard-OBD-II-Codes. Die Seite liest nur, löscht nichts und ersetzt keine Diagnose in der Werkstatt.

## Tests

```bash
python3 -m unittest discover -s tests
```
