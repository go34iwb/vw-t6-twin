# VW T6 Digital Twin — Architektur

## Übersicht

```
[VW T6]                                    [Zuhause, Proxmox auf Intel NUC]

USB-GPS ──► gpsd ──┬─► collector.py        twin-server (CT 200)
                   └─► chrony (Uhrzeit)     ├─ twin-receive (bei jeder Übertragung)
OBD-II ──────────────► collector.py         │     └─► PostgreSQL 15
                        │                   ├─ twin-anomaly (alle 5 min) ─► Tabelle anomaly
                        ▼                   └─ twin-export  (ausgeschaltet)
                   SQLite (WAL)                      │
                        │                            ▼
                     sync.py ──neue Zeilen/SSH──►  Grafana (eigener Container, nur lesend)
                     (jede Minute)
```

## Stand

| Teil | Status |
|---|---|
| Aufzeichnung, Übertragung, PostgreSQL, Grafana | in Betrieb |
| OBD-Werte | **simuliert**; echter Adapter geplant |
| Uhrzeit über GPS | installiert, noch nicht mit GPS-Empfang bestätigt |
| Autoencoder | installiert, wartet auf 10 Stunden echte Fahrt |
| Zündungserkennung | installiert, nicht aktiviert (Verkabelung fehlt) |
| Export auf die öffentliche Webseite | ausgeschaltet, `export_json.py` liest noch SQLite |
| Aufbewahrung (Rohdaten 90 Tage) | geplant |
| Automatische Datensicherung | geplant |
| Übertragung über Tailscale, auch per Handy-Hotspot | getestet |

## Raspberry Pi

**`collector.py`** (`collector.service`)

- Wartet beim Start, bis `chrony` eine gültige Uhrzeit meldet, und speichert vorher nichts. Der Pi 2 hat keine Uhr mit Batterie, sonst entstünden Messwerte mit falscher Zeit.
- OBD-Werte alle 5 s: Drehzahl, Geschwindigkeit, Kühlmitteltemperatur, Batteriespannung, Tankfüllstand. `TWIN_OBD_SOURCE` schaltet zwischen `synthetic` und `elm327` um.
- Gespeicherte Fehlercodes alle 60 s, ausschließlich lesend.
- GPS alle 10 s, aber nur mit Empfang. Ohne Empfang entsteht keine Zeile.

**`sync.py`** (`sync.timer`, jede Minute) schickt nur die Zeilen, die seit der letzten bestätigten Übertragung dazugekommen sind. Ohne Verbindung bleiben die Daten auf dem Pi und werden später nachgeholt. Bestätigte Zeilen löscht der Pi nach 14 Tagen.

**`ignition_watch.py`** überwacht GPIO3. Bleibt die Zündung 3 Minuten aus, stoppt es die Aufzeichnung, überträgt ein letztes Mal und fährt den Pi herunter.

**Watchdog:** Hängt sich das System auf, startet der Pi nach etwa einer Minute neu.

**Bekanntes Problem:** `gpsd` darf im laufenden Betrieb nicht neu gestartet werden, der Pi 2 verschwindet sonst aus dem Netz. Beim normalen Herunterfahren tritt das nicht auf.

## Twin-Server

PostgreSQL 15, Datenbank `twin`, Zeitzone UTC. Verbindliches Schema: [`server/schema.sql`](../server/schema.sql) und [`server/anomaly/anomaly.sql`](../server/anomaly/anomaly.sql).

| Tabelle | Inhalt |
|---|---|
| `telemetry` | Messwerte und Positionen, Schlüssel `(source, ts)` |
| `diagnostics` | Fehlercodes und Motorkontrollleuchte |
| `ingest_state` | Stand des Imports von Hand |
| `anomaly_model` | trainierte Modelle |
| `anomaly` | Abweichung je Signal, 1,0 ist die Schwelle |

**Die Spalte `source`** trennt die Herkunft und verhindert, dass Testdaten mit echten vermischt werden:

| Wert | Bedeutung |
|---|---|
| `gps` | echte Positionen |
| `synthetic` | simulierte OBD-Werte |
| `obd` | echte OBD-Werte |

**`receive.py`** nimmt die Zeilen vom Pi an, speichert sie in einer Transaktion und bestätigt erst danach. Doppelt gesendete Zeilen ändern nichts, ungültige werden übersprungen und gezählt.

**`ingest.py`** importiert bei Bedarf von Hand eine vollständige `telemetry.db`.

**`anomaly.py`** sagt jedes Signal aus den übrigen voraus und vergleicht es mit dem gemessenen Wert, jeweils in Fenstern von 30 s bei laufendem Motor. Alarm gibt es, wenn mindestens 6 der letzten 10 Fenster über der Schwelle liegen. Trainiert wird von Hand und nur mit echten Fahrten, damit Fehler nicht als normal gelernt werden.

## Rollen und Sicherheit

| Rolle | Rechte | Zugang |
|---|---|---|
| `twin` | Eigentümer der Datenbank | nur lokal auf dem Twin-Server |
| `grafana_ro` | nur lesen | nur vom Grafana-Container, mit Passwort |

- Keine Portfreigabe im Router; Grafana ist nur im Heimnetz erreichbar.
- Der Pi überträgt mit einem eigenen SSH-Schlüssel.
- Positionen verlassen die Datenbank nicht in Richtung GitHub.
- Der Export braucht zwei Schalter: den Timer und die Datei `/etc/twin-publish-enabled`.

## Gespeicherte OBD-II-Diagnosen (read-only)

Der Collector legt auf dem Pi neben `telemetry` diese SQLite-Tabelle an:

```sql
CREATE TABLE diagnostics (
  ts INTEGER NOT NULL,       -- Unix-Sekunden: Zeitpunkt des letzten Versuchs
  source TEXT NOT NULL,      -- 'obd' oder 'synthetic'
  status TEXT NOT NULL CHECK (status IN ('ok', 'unavailable', 'error')),
  mil INTEGER CHECK (mil IN (0, 1)),  -- NULL: nicht verfügbar
  codes_json TEXT,           -- JSON [{code, description}], [] bei bestätigtem Leerresultat
  error TEXT,               -- NULL bei erfolgreicher Code-Abfrage
  PRIMARY KEY (ts, source)
);
```

Jeder Diagnoseversuch erzeugt einen Snapshot, auch bei fehlender Verbindung,
nicht unterstütztem Mode 03, Nullantwort oder Ausnahme. Nur eine erfolgreich
gelesene, gültige Codeliste ergibt `ok`; eine bestätigte leere Liste ist ein
gültiges Ergebnis, `NULL` dagegen nicht. Fehlende Unterstützung und Nullantworten
ergeben `unavailable`, Ausnahmen/ungültige Antworten `error`; Fehler werden
explizit protokolliert. Die optionale MIL-Abfrage darf fehlschlagen: Dann bleibt
bei erfolgreicher Code-Abfrage `status: "ok"`, aber `mil: null`, mit Logeintrag.
Beschreibungen stammen unverändert aus python-OBD; bei fehlendem Text wird `""`
ausgegeben, keine erfundene Fehlerbeschreibung.

In PostgreSQL heißt die Spalte `codes` (`jsonb`) statt `codes_json`, und `mil`
ist ein `boolean`. Pro Quelle und Sekunde bleibt nur der letzte Versuch erhalten.

### JSON-Vertrag

`data/latest.json` enthält für die öffentliche Webseite einen Abschnitt `diagnostics`:

```json
{
  "status": "ok",
  "checked_at": 1792420000,
  "mil": false,
  "codes": [
    {"code": "P0301", "description": "", "component": "engine"}
  ],
  "error": null,
  "source": "obd"
}
```

- `status`: `"ok" | "unavailable" | "error"`.
- `checked_at`: Unix-Sekunden des neuesten Versuchs, auch bei Fehlern; `null`,
  wenn noch kein Versuch vorliegt.
- `mil`: `true | false | null`; unabhängig von der Codeliste.
- `codes`: Liste `{code: string, description: string, component: string}`.
  `component` ist ausschließlich `"engine" | "transmission" | "fuel" |
  "cooling" | "exhaust" | "electrical" | "unknown"`.
- `error`: Fehlertext oder `null`; `source` ist optional.

Ohne Tabelle/Zeilen wird
`{"status":"unavailable","checked_at":null,"mil":null,"codes":[],"error":null}`
exportiert. Bei fehlgeschlagenen Versuchen bleiben Codes leer und MIL unbekannt.
Ein neuer Fehler verdrängt einen älteren Erfolg; der Export sucht **nicht** den
letzten erfolgreichen Snapshot. Die zeitliche Aktualität muss anhand von
`checked_at` bewertet werden, besonders nach Offline-Phasen.

Die Komponentenzuordnung ist eine **vorläufige System-/Ortsklassifikation**,
keine Diagnose eines defekten Bauteils. Nur ausgewählte bekannte generische
P0/P2-Familien werden gruppiert (z.B. P0300–P0314 Motor, P07xx Getriebe,
P0170–P0175 Kraftstoff, P0115–P0119 Kühlung, P0420 Abgas, P0560–P0563 Elektrik).
Nicht abgedeckte generische Codes sowie herstellerspezifische/unverifizierte
Codes bleiben `unknown`; insbesondere wird aus einem P1/P3-Code keine
VW-spezifische Bedeutung abgeleitet. Gespeicherte Codes können historisch sein
und sind **kein Beweis für einen derzeit aktiven Fehler**. Es werden weder
Pending/Permanent-Codes noch Freeze-Frames oder herstellerspezifische
Steuergeräteabfragen ergänzt.
