# HEMS-Vergleich, Add-on v0.2

Erstes Gerüst eines Home-Assistant-Add-ons mit zwei Seiten (Ingress, Seitenleiste):

- **Dashboard:** Netzbezug, Einspeisung, PV und Netto-Stromkosten aus der in Home Assistant gespeicherten Historie (7, 30 oder 90 Tage), Tagesdiagramm und Tabelle. Baseline und Optimum sind als Platzhalter vorbereitet.
- **Konfiguration:** Zähler zuordnen, Tarif (fest oder dynamisch), Anlagendaten. Einstellungen liegen in `/data/settings.json`.

Es wird nichts gesendet. Das Teilen ist in dieser Version bewusst deaktiviert.

## Installation
1. Dieses Verzeichnis ist das Repo für das Add-on (https://hems-vergleich.org).
2. In Home Assistant: Einstellungen, Add-ons, Add-on-Store, Repositories, die Repo-URL eintragen.
3. Add-on "HEMS-Vergleich" installieren und starten.

Alternativ lokal: Ordner `hems_vergleich` nach `/addons/` kopieren.

## Stand
Die API-Logik ist gegen eine simulierte Home-Assistant-API getestet. Der Docker-Build und der Betrieb unter Ingress in einem echten Home Assistant sind noch nicht geprüft.

## Neue Version veröffentlichen
Version in `.release-version` ändern und auf `main` pushen. GitHub Actions baut die Images und trägt die Version danach in `config.yaml` ein. `version` dort nicht von Hand ändern.
