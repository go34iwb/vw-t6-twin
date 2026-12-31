# Grafana

Das Dashboard liest direkt aus der PostgreSQL-Datenbank auf dem Twin-Server. Grafana läuft in einem eigenen Container und ist nur im Heimnetz erreichbar.

## Inhalt

- **Immer sichtbar:** aktuelle Werte, Draufsicht des Fahrzeugs, Route, Fehlercodes
- **Zum Aufklappen:** Fahrten und Positionen, Verläufe, Autoencoder

In der Draufsicht heißt Grün in Ordnung, Orange Warnung oder Auffälligkeit, Rot Fehlercode oder Grenzwert, Grau kein Sensor vorhanden.

## Datenquelle anlegen

**Connections → Data sources → Add → PostgreSQL**

| Feld | Wert |
|---|---|
| Host | `192.168.68.118:5432` |
| Database | `twin` |
| User | `grafana_ro` |
| Password | liegt nur auf dem Twin-Server, nicht in diesem Repository |
| TLS/SSL Mode | `disable` (nur Heimnetz) |

`grafana_ro` darf nur lesen und sich nur vom Grafana-Container aus anmelden. Benötigt wird `SELECT` auf `telemetry`, `diagnostics`, `anomaly` und `anomaly_model`.

## Dashboard importieren

1. **Dashboards → New → Import**
2. `vw-t6-grafana-dashboard.json` hochladen
3. Unter „Twin-Datenbank“ die Datenquelle auswählen
4. **Import**, bei einer neuen Version **Import (Overwrite)**

Änderungen am besten hier in der Datei nachziehen, sonst gehen sie beim nächsten Import verloren.

Das Dashboard zeigt Positionen. Screenshots deshalb nicht ungeprüft weitergeben.
