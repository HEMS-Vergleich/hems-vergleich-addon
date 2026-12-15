# Änderungen

## 0.4.22
- Community-Vergleich ohne Teilen: gleiche Struktur wie mit geteilten Daten, aber alle Zahlen als „?“, dazu die Aufforderung zum Aktivieren
- „Leaderboard“ heißt jetzt „Dein Rang“, Texte gekürzt (Rang, Boxplot-Kopf, Effizienz-Kachel „x € gespart, möglich sind y €“)
- Boxplot: Antippen zeigt auf dem Handy die Details wie das Mouse-over
- Dashboard: Überschrift „Kennzahlen, heute bis 08:45“, Zeitraum-Leiste mobil in zwei Zeilen, Hinweis bei über 100 % neu formuliert, „Optimum erreicht“ statt negativem Sparpotential, Legende zum Vorzeichen im Diagramm entfernt

## 0.4.21
- Community: Hinweis zur Auswertung nach Gerätekonfiguration auf hems-vergleich.org umformuliert

## 0.4.20
- Neu: Umschalter Tag, Woche, Monat und Jahr. Mit den Pfeilen blätterst du durch Wochen, Monate und Jahre. Kennzahlen, Effizienz (bei Monat und Jahr) und Ø Strompreis werden aus den gespeicherten Tagen berechnet, dazu Diagramme mit den Kosten je Tag bzw. Monat
- Die Tagesleiste bleibt beim Scrollen sichtbar
- Über den Kacheln steht, für welchen Zeitraum sie gelten („Heute bis 12:00 Uhr“, „Gestern“, Datum)
- Optimum: „Sparpotential“ in Grün, Ohne Optimierung: „bereits gespart“
- Community: Leaderboard mit Abzeichen (Gold ab 95 %, Silber ab 85 %, Bronze ab 70 %, darunter neutral bzw. Trostpreis) in den Community-Vergleich integriert
- Dein Sparpotential als große Zahl, kürzere Texte bei Boxplot und Testdaten-Hinweis

## 0.4.19
- Community-Vergleich: Solange es weniger als 20 echte Installationen gibt, zählen die Testinstallationen auch für die Vergleichsgruppen. Du siehst deine Position also von Anfang an, eine Fußnote nennt die Testsysteme. Die Texte „Noch zu wenige vergleichbare Systeme“ und „x von y Installationen sind in der Auswertung“ entfallen

## 0.4.18
- Dashboard: Boxplot passt auf dem Handy ins Layout
- „Netzbezug“ heißt jetzt „Strombezug“, Erläuterung zum Vorzeichen beim Sensor entfernt
- Verbrauch: „Auto“ bei einem Auto, „Auto 1“ und „Auto 2“ bei zwei Autos
- Tages-Effizienz: Hinweis „Einzeltage schwanken stärker als der 7-Tage-Wert“ entfernt

## 0.4.17
- § 14a Modul 3: Netzbetreiber auswählen, Preise (inklusive MwSt.) und Zeitfenster werden aus der Par14a-Database ausgefüllt
- Zum Jahreswechsel erscheint eine Aufforderung, die Netzentgelte neu abzurufen und zu prüfen
- Community: kürzerer Hinweistext, was gesendet wird

## 0.4.16
- Dashboard und Konfiguration: dezenter Hinweis mit der Bitte, die Kennzahlen anonym zu teilen, solange das Teilen aus ist
- Konfiguration: Hinweis „Schließe jetzt die Konfiguration ab“ bleibt beim Scrollen sichtbar, neben „Berechnung anstoßen“ steht der Zeitpunkt der letzten Berechnung
- Sendevorschau wartet nach dem Einrichten auf die ersten berechneten Tage und aktualisiert sich selbst, statt eine Fehlermeldung zu zeigen
- HEMS-Auswahl: Eigenbau / DIY und Sonstige zuerst, danach alle Systeme alphabetisch ohne Gruppen
- Einspeisevergütung: Pfeile in 0,5-ct-Schritten
- Community-Boxplot ohne Sternchen und Fußnote (die Anzahl steht im Mouse-over), Anonymitätstext gekürzt

## 0.4.15
- Community: Boxplot „Welches HEMS schneidet gut ab?“ jetzt immer sichtbar, ohne eigene Position, solange nicht geteilt wird. Dafür liest das Add-on die öffentlichen Vergleichsdaten (höchstens alle 6 Stunden, es wird nichts gesendet)
- Community: neue Kachel mit der möglichen Mehr-Ersparnis gegenüber den besten 5 % (nur nach Opt-in), sonst „Glückwunsch, dein HEMS ist effizient“. Link zu hems-vergleich.org
- „Vergleich aktivieren“ ist erst klickbar, wenn die Konfiguration abgeschlossen ist

## 0.4.14
- Hinweis beim Teilen: Die Webseite zeigt jeden geteilten Datensatz als einzelnen Punkt (ohne ID).

## 0.4.12
- Community: Teilen jetzt als Schalter am Ende der Kachel, ohne „(optional)“ und ohne „Jetzt senden“. Beim Einschalten wird sofort gesendet, danach einmal täglich
- Dashboard: Zusatz „100 % = Optimum, 0 % = ohne Optimierung“ unter dem 7-Tage-Wert entfernt

## 0.4.11
- Konfiguration: „(W oder kW)“ bei den Sensoren des Netzanschlusses entfernt

## 0.4.10
- Konfiguration: Quellenhinweis unter der HEMS-Auswahl entfernt

## 0.4.9
- Effizienz von heute: Hinweis jetzt schlicht „Vorläufig: 0:00 bis XX Uhr“
- 7-Tage-Wert: Fehlt eine aktuelle Berechnung, startet das Add-on sie von selbst (höchstens alle 10 Minuten) und zeigt bis dahin „Wird neu berechnet“ statt eines irreführenden Hinweises

## 0.4.8
- Konfiguration: Der Mauszeiger über „Sendevorschau“ wird zur Hand, die Zeile ist damit als klickbar erkennbar

## 0.4.7
- Fehler behoben: Die Sendevorschau in der Konfiguration zeigte „Keine Verbindung zum Add-on“, weil im Add-on ein Import fehlte
- „Meine Daten löschen“ aus der Konfiguration entfernt

## 0.4.6
- Wärmepumpe: Nur 50 % des Tagesstroms gelten als verschiebbar (bisher 70 %), 50 % laufen gleichmäßig durch. Die Effizienzwerte der letzten Tage werden dadurch neu berechnet und fallen meist höher aus

## 0.4.5
- Konfiguration: Das Feld für die Autobatterie heißt jetzt „Nutzbare Batteriegröße“; die Annahmen zum Laden stehen unter „Wie wir rechnen“ im Dashboard

## 0.4.4
- Effizienz von heute: Hinweis „0:00 bis XX Uhr, noch nicht belastbar“, damit klar ist, dass der Tag noch nicht vollständig ist

## 0.4.3
- Dashboard: aufklappbarer Abschnitt „Wie wir rechnen“ mit den Annahmen des Optimums, Hinweis zur Aussagekraft von 100 % und Quellen

## 0.4.2
- Nach einer geänderten Einstellung rechnet das Add-on die letzten Tage automatisch im Hintergrund neu, die Effizienzzahl fehlt nicht mehr bis zum nächsten Stundenlauf; bis dahin zeigt das Dashboard „Wird neu berechnet“
- Strompreis-Diagramm: Hinweis zur Achse entfernt

## 0.4.1
- Konfiguration: EMHASS ist jetzt unter „Häufig“ in der Auswahl des Energiemanagements wählbar; Eigenbau / DIY steht ganz oben, alle übrigen Einträge sind alphabetisch sortiert

## 0.4.0
- Zweites E-Auto: eigene Batteriegröße und Ladestand-Sensor, Auswahl „ein oder zwei Wallboxen“ für die Optimierung (mit einer Wallbox laden die Autos nacheinander, höchstens ein Wechsel pro Tag)
- Community-Vergleich (optional, standardmäßig aus): anonymes Teilen der Konfiguration und Tageskennzahlen, Vergleich mit ähnlichen Systemen, Sendevorschau mit genau den gesendeten Daten
- Leaderboard unten im Dashboard: Platz in der Vergleichsgruppe und Entwicklung gegenüber früher
- Missbrauchsschutz beim Senden (kleine Rechenaufgabe, Begrenzung pro Absender)

## 0.3.4
- Berechnung läuft im Hintergrund mit Fortschrittsanzeige; kein „Failed to fetch“ mehr, wenn die Verbindung kurz abreißt

## 0.3.3
- Konfiguration: Die Sensor-Auswahl zeigt den aktuellen Wert in Klammern

## 0.3.2
- Wärmepumpe: Nur 70 % des Tagesstroms sind verschiebbar, 30 % laufen gleichmäßig durch
- Neue feste Benchmark für 0 %: Haushalt nach BDEW H25, Auto 18–24 Uhr, Wärmepumpe gleichmäßig, Speicher Eigenverbrauch
- Dashboard: groß die Effizienz der letzten 7 Tage, klein der gewählte Tag
- Optimum-Fläche entspricht bis jetzt genau der Kennzahl, danach Plan ab den aktuellen Ladeständen
- Chart: Optimum als Fläche mit Rand; Strompreis höher und mit abgeschnittener Achse

## 0.3.1
- Behoben: „429 Too Many Requests“ beim Abruf der Börsenpreise. Eine Abfrage holt jetzt alle benötigten Tage; lehnt energy-charts.info ab, wartet das Add-on und meldet das verständlich

## 0.3.0
- Effizienz in Prozent: gemessene Stromkosten gegen den kostenoptimalen Tagesfahrplan (Optimum) und den Betrieb ohne Optimierung
- Dashboard mit 24-Stunden-Verlauf, Strompreis und Blättern durch frühere Tage
- Konfiguration je Anlage (PV, Heimspeicher, Wärmepumpe, E-Auto), jede Eingabe wird sofort gespeichert
- Sensorauswahl mit Suche, Filter nach Einheit und Vorschlägen
- Behoben: Die Sensorliste blieb leer, weil das Zugriffstoken nicht gelesen wurde
- Börsenpreise automatisch (energy-charts.info), § 14a Modul 3, Stufentarif mit Zeitfenstern
- Auswahl des eingesetzten HEMS
- Feste Navigation, Hinweis bei unvollständiger Konfiguration
- Nach dem Update bitte die Sensoren neu zuordnen (jetzt Leistungssensoren in W/kW statt Zähler)
- Wärmepumpe ohne eigenen Sensor: Tagesbedarf aus dem Modell, übriger Verbrauch nach Standardlastprofil BDEW H25

## 0.2.1
- Fertig gebaute Images: Installation und Update ohne Bau auf dem Gerät

## 0.2.0
- Neues Erscheinungsbild: Logo, Farben, Schriften (lokal ausgeliefert), helles und dunkles Theme
- Add-on-Icon und -Logo
- Diagramm mit Legende und Werten beim Überfahren
