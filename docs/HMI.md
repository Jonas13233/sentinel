# HMI-Bild im Simulator

Hier ist die lokale Bildbearbeitung im Engineering-Simulator beschrieben.
Die getrennte [HMI-Bedienschnittstelle](HMI-DIENST.md) hat ein eigenes
Projekt im RAM und eine eigene Rollenprüfung.

Das HMI-Bild zeigt simulierte BOOL-Signale eines symbolischen ST-Projekts, keine physische Rückmeldung. In der **Bedienansicht** lässt sich das Layout nicht ändern. Im Engineering-Simulator sendet das Bild keine POSTs und startet keinen eigenen Abruf. Es gehört nicht zum Live-/Hardwarepfad.

- **Taster** führt **Verläufe leeren** aus – nur im aktuellen Browserbild, ohne Einfluss auf die serverseitige **Signalaufzeichnung**.
- **Eingangstaster** zeigt einen simulierten Eingang. In der Engineering-Ansicht bleiben **EIN** und **AUS** gesperrt. Nur auf der [getrennten Bedienseite](HMI-DIENST.md#bedienseite-im-browser) können berechtigte Nutzer die Vorgabe ändern.

Die optionale [Simulator-Alarmanzeige](ALARME.md) ist eine eigene Seite, kein HMI-Bildelement. Ihre Quittierung markiert ausschließlich die Bearbeitung eines Scanfehler-Vorkommnisses und ändert weder HMI-Verläufe noch Signalwerte.

Auch [Rezepte](REZEPTE.md) sind eine eigene Seite. Nur mit `--local-recipes` im lokalen Simulator lassen sich dort nach Vorprüfung und Bestätigung benannte simulierte Eingänge in STOP ändern. Das HMI-Bild bleibt lesend und übernimmt die neuen Signalwerte erst aus einem frischen passenden GET, nicht aus der Rezeptantwort. Die Rezeptübernahme startet kein RUN.

## Beispiel laden und bedienen

Für diese manuellen Sollbeobachtungen einen separaten lokalen Simulator mit einer Arbeitskopie verwenden, nicht das laufende Projekt. Ist Port 8080 bereits belegt, diese Probe nicht parallel starten. Im Projektverzeichnis:

```sh
probe_dir=$(mktemp -d ./hmi-demo.XXXXXX) &&
  cp examples/symbolik.json "$probe_dir/project.json" &&
  python3 -B server.py --bind 127.0.0.1 --project "$probe_dir/project.json"
```

Nach erfolgreichem Start im lokalen Browser `http://127.0.0.1:8080` öffnen (siehe [Simulatorstart](../README.md#simulator-starten)). Nicht das Originalbeispiel als `--project` übergeben: **Projekt speichern** schreibt auf den angegebenen Projektpfad. Nach der Probe den gestarteten Simulator mit `Ctrl+C` beenden; die Arbeitskopie kann anschließend entfernt werden.

1. Der Simulator startet in **STOP** und lädt die Kopie von [`examples/symbolik.json`](../examples/symbolik.json) direkt; Import und erneutes Speichern sind nicht nötig. Das Programm `Lampe := Start;` verbindet `Start` (`S5.I0`) mit dem Sollausgang `Lampe` (`S5.Q0`).
2. Im Projektbaum **HMI-Bild** öffnen. Unter **HMI-Bilddatei auswählen** [`examples/symbolik.hmi.json`](../examples/symbolik.hmi.json) wählen. Die Vorschau zeigt vier Kacheln in der ersten Rasterzeile und meldet die passende Projektbindung, aber keine Werte. Erst **Bild übernehmen** öffnet die Bedienansicht mit dem importierten Bild; **Import abbrechen** lässt das bisherige Bild unverändert. Das ST-Projekt wird in beiden Fällen nicht geändert.
3. Außerhalb des HMI **RUN (Start)** wählen. Im **E/A-Monitor** an Station 5 `I0` erst aus-, dann ein- und wieder ausschalten; nach jedem Wechsel den nächsten bestätigten Zustand abwarten. **Startsignal** zeigt `FALSE → TRUE → FALSE` samt `S5.I0`, **Betrieb** zeigt `AUS → EIN → AUS` für `S5.Q0`. Im **Lampenverlauf** zeigt **Empfangszeiten, Werte und Lücken** die beobachteten BOOL-Werte, lokale Empfangszeiten und den Modus. Kurze Impulse zwischen Abrufen können fehlen.
4. `I0` erneut einschalten und bei **EIN** außerhalb des HMI **STOP** wählen. Nach dem nächsten gültigen GET bleibt das eingeschaltete Eingangssignal `TRUE`, der Sollausgang zeigt `AUS`; der Verlauf trennt RUN und STOP. **Verläufe leeren** verwirft nur die bisherigen HMI-Proben; erst der nächste geeignete GET liefert eine neue Probe. Betriebsart und Signalzustände werden durch den Taster nicht geändert. Laufendes Einlesen einer Bilddatei wird nicht abgebrochen, und eine fertige Importvorschau bleibt übernehmbar. Eine zur Gegenprobe vorher separat abgerufene **Signalaufzeichnung** bleibt unverändert. Wer die Requests im Browser-Netzwerkprotokoll mitverfolgt, lässt dabei die übrigen Simulatorbedienelemente in Ruhe: Beim HMI-Tasterklick darf kein POST oder zusätzlicher Abruf erscheinen; der bestehende Statuspoll läuft weiter.

## Bild bauen, ändern oder mitnehmen

- **Neues Bild** bindet ein leeres Raster ausdrücklich an den aktuellen symbolischen ST-Entwurf (1–256 Symbole). In der **Entwurfsansicht** ein freies Feld antippen/anklicken oder **Element hinzufügen** für das erste freie Feld wählen. Mit der Tastatur per Tab ins Raster, per Pfeiltasten zum Feld und per Eingabe oder Leertaste auswählen.
- Im Formular **Typ**, **Beschriftung**, **BOOL-Signal** sowie **Spalte** und **Zeile** wählen, dann mit **Element hinzufügen** bestätigen. Für den Nachbau in Zeile 1: Spalte 1 **Lampe** „Betrieb“ → `Lampe`, Spalte 2 **Textanzeige** „Startsignal“ → `Start`, Spalte 3 **Diagramm** „Lampenverlauf“ → `Lampe`, Spalte 4 **Taster** „Verläufe leeren“ ohne Signal.
- Für eine Bedienkachel **Eingangstaster** statt **Textanzeige** wählen und `Start` zuordnen. Ein Sollausgang wie `Lampe` wird abgewiesen. Siehe auch [Beispiel mit Eingangstaster](../examples/symbolik.bedienung.hmi.json).
- Ein belegtes Feld öffnet sein Formular. Zum Verschieben eine freie Spalte/Zeile einstellen und **Änderungen übernehmen**; zum Entfernen **Element löschen** und bestätigen. **Bearbeiten** und **Bedienen** wechseln die Ansichten. Offene Formularänderungen zuerst übernehmen oder das Verwerfen bestätigen.
- **Bilddatei herunterladen** bietet `bild.hmi.json` an. Ein Download bestätigt nicht, dass die Datei gespeichert wurde, und hebt den Schutz vor Verlust beim Ersetzen oder Verlassen nicht auf. Das HMI lädt oder speichert nichts automatisch; nach Neuladen die Datei bewusst wieder auswählen und übernehmen.

## Gegenproben und Grenzen

- **Projekt stimmt nicht überein:** Im ST-Arbeitsblatt beispielsweise den Kommentar `(* HMI-Gegenprobe *)` ergänzen, nicht speichern. Das Bild bleibt bearbeitbar, die Werte werden **Unbekannt**, nicht `AUS` oder `FALSE`. Den exakten Projekttext wiederherstellen und auf einen frischen GET warten. Schon Reihenfolge der Stationsadressen/Symbole, Symbolschreibweise oder Unterschiede im ST-Quelltext zählen. Eine abweichende Bilddatei lässt sich bewusst übernehmen, bindet sich aber nicht neu und ändert keinen Projektinhalt.
- **Quelle unterbrochen:** In der Bedienansicht mit laufendem Lampenverlauf zu einem anderen Browser-Tab wechseln und zurückkehren. Die Bestätigung erlischt beim Ausblenden, ebenso bei Offline oder `pagehide`; schon vorher gestartete GETs können sie nicht erneuern. Bis zu einem frischen späteren GET sind die Werte unbekannt (bei schneller Wiederkehr eventuell nur kurz sichtbar). Die nächste Probe im Verlauf ist von der vorigen getrennt; die Begründung steht unter **Trennung davor**. Ohne frische Bestätigung wird der Verlauf ausgeblendet. Wenn ein GET länger als die Frist braucht, zählt er nicht: Frische gilt höchstens 1.500 ms **ab Start** des GET, nicht ab Empfang oder Klick.
- **Verspäteter Ablauf-Timer:** Ist die letzte GET-Bestätigung bereits abgelaufen, darf auch bei verspätetem Timer keine lokale Aktion alte Stationswerte erneut als frisch anzeigen. Das gilt auch beim Übernehmen eines passend gebundenen Bildes, beim Klick ins Raster oder beim Ansichtswechsel, beim Hinzufügen einer Kachel und beim Leeren der Verläufe. Vor solchen Aktionen wird die Quelle erneut lokal über `source.get()` geprüft. Ohne frische Bestätigung stehen die Werte auf **Unbekannt** und der Verlauf bleibt ausgeblendet. Die Prüfung löst keinen Request aus und erfasst keine Probe doppelt. Der Browser garantiert nicht, dass der Ablauf-Timer pünktlich läuft oder die Anzeige zum exakten Fristende umspringt.
- **Serverstand laden:** Das Laden des Serverstands allein bestätigt keine HMI-Livewerte. Auch bei wieder passender Bindung ist dafür ein neuer gültiger GET nötig.
- **Kontrast im hellen Simulator:** Kacheln, Formular und Importvorschau müssen zur hellen Simulatoroberfläche passen. Beschriftungen, Signaladressen, TRUE-Punkte sowie Diagramme mit ihren Begrenzungen müssen sich gut vom Hintergrund abheben. Beim Durchgehen mit Tab und beim Wechsel der Rasterfelder mit den Pfeiltasten muss der Tastaturfokus klar sichtbar sein.
- **Ungültige Datei und Rasterkonflikt:** In einer Kopie der HMI-Datei beim Taster `"point": null` in `"point": "Start"` ändern, oder dem ersten Element zusätzlich `"\u0069d":1` neben `"id":1` geben. Der Import meldet einen Fehler, bietet keine Übernahme an und hält das bisherige Bild. Im Editor eine Kachel auf ein anderes belegtes Feld verschieben und **Änderungen übernehmen** wählen: Die Kachel bleibt am alten Platz.
- **Kein stiller Verlust:** Eine Beschriftung ändern, nicht übernehmen und **Bedienen** wählen. Das Verwerfen ablehnen: Das Formular bleibt offen. Beim Ersetzen eines veränderten Bildes die Rückfrage ablehnen: Das bisherige Bild bleibt erhalten.

Das Diagramm sammelt pro BOOL-Signal höchstens 64 frische erfolgreiche Beobachtungen aus dem vorhandenen Simulator-GET. Eine GET-Kennung zählt nur einmal, auch beim Ansichtswechsel oder bei erneuter Benachrichtigung. Die Punkte stehen in der tatsächlichen lokalen Empfangsreihenfolge, nicht auf einer Zeitachse: Ihre Abstände stellen keine verstrichene Zeit dar, und es gibt keine erfundenen Zwischenwerte. Lokale Empfangszeiten dienen nur als Zusatzinformation; fehlende oder ungültige Proben, rückläufige Empfangszeiten sowie Modus- und Epochenwechsel trennen die Punkte, ohne sie umzusortieren. Ohne vollständiges Stationsabbild mit 16-Bit-Wörtern und gültige Simulator-Epoche gibt es keine HMI-Livewerte, auch wenn die virtuelle E/A-Zuordnung einen älteren Simulator noch lesen kann. Entwurfsabweichungen, Import, laufendes Schreiben, Konflikte oder Fehler können eine Bestätigung verhindern. Der zeitweise fehlende Wert ist kein Signalzustand. Für die Ringgrenze das Bild bei stabiler Quelle gut eine Minute sichtbar lassen: Der Zähler stoppt bei 64, während die jüngste Empfangszeit weiterläuft und ältere Zeilen wegfallen.

## Bilddatei und lokale Tests

Eine UTF-8-JSON-Datei enthält genau ein Bild (`format: "sentinel-hmi"`, `version: 1` oder `2`), den gebundenen Projektinhalt (`addresses`, `program`, `symbols`) und `items`. Der erste Eingangstaster (`type: "input"`, `point` exakt ein I-Symbol) hebt die Bildversion beim Übernehmen auf 2. Sie bleibt auch nach dem Löschen erhalten. V1-Bilder ohne solche Änderungen bleiben V1; `button` behält in beiden Versionen `point: null`. Die Datei enthält weder Verlauf noch Live-Werte oder Rechte. Es gelten zwei unabhängige Größenlimits:

- Die HMI-Rohdatei darf höchstens 1.048.576 Bytes (1 MiB) umfassen, einschließlich ihres JSON-Layouts.
- Das eingebettete Projekt darf in der tatsächlichen V2-Speicherform des Servers höchstens 65.536 Bytes (64 KiB) umfassen. Gemessen wird das Projekt-JSON mit `version: 2`, zwei Leerzeichen Einrückung, regulärer UTF-8-Kodierung (`ensure_ascii=False`) und genau einem abschließenden LF. Nur für diese Messung werden CRLF und einzelne CR im ST-Text zu LF normalisiert. Das Originalprojekt bleibt für die Bindung unverändert. Die Größenprüfung kompiliert oder startet kein ST. Maßgeblich sind [Projektfelder](../sentinel/projects/project_store.py#L142-L148), [Normalisierung](../sentinel/projects/project_store.py#L174-L179) und [V2-Kodierung](../sentinel/projects/project_store.py#L208-L222).

Das Raster hat vier Spalten und acht Zeilen (im JSON `x` 0–3, `y` 0–7), höchstens eine Kachel je Feld, eindeutige IDs 1–65.535 und Beschriftungen mit 1–48 Unicode-Codepunkten ohne Rand-Leerraum oder Steuerzeichen. Ein Signalbezug muss exakt zum gespeicherten Symbolnamen passen; dasselbe Signal kann mehrfach angezeigt werden. Wo eine Ganzzahl gefordert ist, zählt der mathematisch exakte Wert der JSON-Zahl: `1.0` und `10e-1` sind als `1` zulässig, `1.00000000000000001` nicht. Unbekannte Felder, doppelte Schlüssel (auch mit unterschiedlichen Escapes), ungültiges UTF-8 und zu tiefe Strukturen werden abgewiesen. Der Import ist unabhängig von Busplan und Gerätekatalog.

Im Projektverzeichnis, ohne Server oder Geräte:

```sh
node --test tests/web/hmi-model.test.cjs tests/web/hmi-panel.test.cjs tests/web/engineering-ui.test.cjs tests/web/io-map-panel.test.cjs
python3 -B -m unittest tests.services.test_engineering
```

Die Node-Tests prüfen Dateimodell und Beispielbindung, die HMI-Oberfläche mit simulierter Browser-API, den gemeinsamen ST-Snapshot (GET-Frische, Abbildgrenzen und Entwertung) sowie die Kompatibilität der virtuellen E/A-Zuordnung. Die Python-Tests rufen u. a. die HTTP-Handler im Speicher auf: Der Simulator liefert die HMI-Assets aus, der Live-/Hardware-Handler nicht. Dabei wird kein Listener gestartet. Die Bedienproben oben sind separat im Simulator nachzustellen.
