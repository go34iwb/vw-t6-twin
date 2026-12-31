# Grafana Dashboard — VW T6 Digital Twin

Grafana-Dashboard für die VW T6 Digital Twin Telemetrie. Liest aus der PostgreSQL-Datenbank `twin` auf dem twin-server über den Read-only-DB-User `grafana_ro`.

## Dateien

| Datei | Zweck |
|-------|-------|
| `grafana/vw-t6-grafana-dashboard.json` | Dashboard-Export (Grafana JSON-Format) |

## Datenbankzugriff

Das Dashboard liest aus der PostgreSQL-Datenbank `twin` auf dem twin-server. Der Zugriff erfolgt über den dedizierten, schreibgeschützten Datenbank-User `grafana_ro`:

- Rolle: `grafana_ro` — SELECT nur auf `telemetry` und `diagnostics`
- Connection Limit: 8 gleichzeitige Verbindungen
- Authentifizierung: scram-sha-256 (Passwort nicht im Repository)
- Netzwerkzugriff: nur von 192.168.68.120/32 erlaubt (`pg_hba.conf`)

Der `grafana_ro`-Passwort wird nicht im Repository gespeichert und muss separat am Grafana-Server eingetragen werden.

## Import in Grafana

1. Grafana öffnen (z. B. `http://<grafana-host>:3000`)
2. Menü: **Dashboards → Import**
3. Datei `grafana/vw-t6-grafana-dashboard.json` auswählen und hochladen
4. Datenquelle `twin` (PostgreSQL) zuweisen — muss als `grafana_ro` konfiguriert sein
5. Dashboard speichern

## Was das Dashboard zeigt

Das Dashboard visualisiert Telemetriedaten aus der Tabelle `telemetry` der Master-DB `twin` auf dem twin-server:

- OBD-Daten (rpm, speed_kmh, coolant_c, battery_v, fuel_pct) als Zeitreihen
- GPS-Daten (lat, lon, alt_m) als Karten-Layer (sofern ein Fix vorliegt)
- Diagnosen (DTCs, MIL-Status)

GPS-Positionsdaten werden **nicht** auf GitHub Pages veröffentlicht, können aber lokal über dieses Dashboard eingesehen werden.
