# VW T6 Digital Twin — Stückliste

Fahrzeug: VW T6, Bj. 2017

## Im Bus

| Bauteil | Ausführung | Status |
|---|---|---|
| Raspberry Pi 2 Model B | Raspberry Pi OS Legacy (Bookworm) Lite, 32 Bit | vorhanden |
| microSD-Karte | High Endurance empfohlen | vorhanden |
| WLAN-Stick | Edimax EW-7811Un (USB) | vorhanden |
| GPS-Empfänger | u-blox 7 G-Mouse (USB) | vorhanden |
| Spannungswandler | 12 V auf 5 V, 3 A, Micro-USB, Eingang 8 bis 22 V | vorhanden, Test unter Last offen |
| Sicherung | 3 A, in der Plusleitung nah an der Batterie | noch einzubauen |
| Kabel zur Batterie | 0,75 bis 1,5 mm² | noch einzubauen |
| Optokoppler | Zündungssignal an GPIO3 (Pin 5) und GND (Pin 6) | noch einzubauen |
| OBD-II-Adapter | noch offen: USB (bevorzugt) oder Bluetooth | noch zu entscheiden |
| Bluetooth-Stick | nur bei einem Bluetooth-Adapter nötig | noch zu entscheiden |

Der Pi 2 hat weder WLAN noch Bluetooth eingebaut.

### Stromversorgung prüfen

Ein zu dünnes USB-Kabel hat beim Aufbau Unterspannung verursacht, obwohl das Netzteil 3 A liefern konnte. Deshalb jede neue Versorgung unter Last testen:

```bash
vcgencmd get_throttled
```

- `0x0`: in Ordnung
- `0x50000`: seit dem Start gab es Einbrüche
- `0x50005`: gerade jetzt zu wenig Spannung

Die 5-V-Seite kurz halten und lieber die 12-V-Seite verlängern.

## Zu Hause

| Bauteil | Ausführung |
|---|---|
| Intel NUC mit Proxmox | 8 GB RAM |
| Container `twin-server` | Debian 12, 1 vCPU, 1 GB RAM, 20 GB Speicher |
| Container `grafana` | 2 vCPU, 1 GB RAM, 8 GB Speicher |

## Mögliche Erweiterungen

- Spannung und Strom der Zweitbatterie: INA226 über I²C. Der I²C-Bus muss auf andere Pins gelegt werden, weil GPIO3 schon für die Zündung belegt ist.
- Temperatur der Standheizung: DS18B20
- Schutz vor Tiefentladung: Unterspannungsrelais
