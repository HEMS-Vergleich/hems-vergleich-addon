# HEMS-Vergleich, Add-on

Home-Assistant-Add-on (Ingress, Seitenleiste), das misst, wie gut dein Heimenergiemanagement die
Möglichkeiten eines Tages ausschöpft.

**Effizienz** = (Kosten ohne Optimierung − tatsächliche Kosten) / (Kosten ohne Optimierung − optimale Kosten).

Alles wird lokal gerechnet. Nach außen gehen nur Abfragen der Börsenpreise (energy-charts.info) und
des Wetters (open-meteo.com, Standort auf zwei Nachkommastellen gerundet).

## So wird gerechnet

Je Tag (lokale Zeit, 15-Minuten-Schritte) ein gemischt-ganzzahliges lineares Programm (HiGHS):
minimiere Bezugskosten minus Einspeiseerlös. Perfekte Voraussicht für den Tag.

- **Wärmepumpe:** 30 % ihres Tagesstroms laufen als Grundlast durch, 70 % sind verschiebbar.
- **Haushaltslast:** aus den Messwerten abgeleitet, nicht verschiebbar. PV darf abgeregelt werden.
  Mit Wärmepumpe gibt es dafür keinen eigenen Messwert: Vom gemessenen Verbrauch wird der modellierte
  Tagesbedarf der Wärmepumpe abgezogen und der Rest nach dem Standardlastprofil BDEW H25 verteilt
  (Daten über [demandlib](https://github.com/oemof/demandlib), oemof, MIT). Abweichungen davon im
  Tagesverlauf, auch durch Kochen oder Waschen, zählen damit für oder gegen das HEMS. Feiertage werden
  nicht erkannt.
- **Heimspeicher:** 0 bis 100 % der nutzbaren Kapazität, Laden/Entladen mit 0,5 C, 92 % je Richtung,
  keine Einspeisung aus dem Speicher. Start- und Endstand wie gemessen.
- **E-Auto:** bis 11 kW, 93 %. Deutlich sinkender Ladestand = unterwegs. Ladestand nie unter 0.
  Schnellladen und Laden auswärts werden erkannt und als extern übernommen. Endstand wie gemessen.
- **Wärmepumpe:** Wärmebedarf aus Jahresstromverbrauch und Außentemperatur (Heizgrenze 17 °C,
  18 % Warmwasser). COP = 5,5 − (Zieltemperatur − Außentemperatur)/20, Heizkurve Niveau 0, Steigung 1,2.
  Die Wärme eines Tages darf in beliebige Zeitschritte gelegt werden, bis zur maximalen Leistung.
  Gebäudeträgheit und Komfortgrenzen sind **nicht** modelliert.
- **Ohne Optimierung:** Auto lädt sofort, Speicher nur Eigenverbrauch, Wärmepumpe nach Bedarf.

Ergebnisse liegen unter `/data/days` und bleiben auch erhalten, wenn Home Assistant die Historie löscht.
Gerechnet wird auf Knopfdruck, beim Öffnen des Dashboards und nachts für den Vortag.

## Installation
In Home Assistant: Einstellungen, Apps, App-Store, Repositories,
`https://github.com/HEMS-Vergleich/hems-vergleich-addon` eintragen, "HEMS-Vergleich" installieren.

## Entwicklung
`python3 -m pytest tests` prüft den Optimierer und die Messwertauswertung.

## Neue Version veröffentlichen
Version in `.release-version` ändern und auf `main` pushen. GitHub Actions baut die Images und trägt die
Version danach in `config.yaml` ein. `version` dort nicht von Hand ändern.
