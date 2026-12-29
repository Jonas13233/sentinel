# Kontaktplan (KOP) · Simulator und Offline-Vergleich

Projektversion 3 (V3) ist das erste ausführbare KOP-Profil von SENTINEL. Es ist eine begrenzte, zustandslose Kontaktlogik, kein vollständiger IEC‑61131‑3-Kontaktplan. Jedes Netzwerk hat rechts genau eine Endspule für einen simulierten Ausgang. Die Abschnitte des Netzwerks liegen in Reihe (UND), die Zweige innerhalb eines Abschnitts parallel (ODER), die Kontakte eines Zweigs wieder in Reihe (UND). Ein Schließer leitet bei Eingang 1, ein Öffner bei Eingang 0. Die Spule schreibt das Ergebnis des Netzwerks in jedem RUN-Scan neu; nicht belegte Sollausgänge bleiben 0.

## Beispiel laden und bedienen

1. Im Simulator **STOP** wählen. Über **JSON als Entwurf importieren** [`examples/kontaktplan.json`](../examples/kontaktplan.json) öffnen, einen eventuellen Ersatz des bisherigen Entwurfs bewusst bestätigen. Unter **Projekteditor** erscheint **Kontaktplan (KOP) · Nur Simulator**. Der Import allein ersetzt nicht das gespeicherte Projekt und startet nichts.
2. Den Kontaktplan nur in **STOP** bearbeiten. Im Plan einen Kontakt oder die Endspule anklicken. Im Detailbereich **Operand (Adresse oder Symbol)** ändern und mit **Operand übernehmen** oder Eingabetaste bestätigen. Ein nur eingetippter Operand ist noch nicht Teil des Entwurfs. Offene Eingaben zuerst übernehmen oder mit **Eingabe verwerfen** zurücksetzen: Bis dahin sind Prüfen, Speichern, Export und RUN-Start gesperrt. **STOP** bleibt möglich. Bei mehreren Netzwerken über **Netzwerk** zum gewünschten Plan wechseln; breite Pläne lassen sich seitlich scrollen.
3. In der **Kontaktpalette** einen **Schließer** oder **Öffner** auf ein **+** im Zielzweig ziehen. Ohne Ziehen: erst die Kontaktart anklicken, dann das gewünschte **+**. Ein vorhandener Kontakt lässt sich ebenfalls auf ein **+** ziehen; alternativ bei einem Zweig mit mehreren Kontakten **Kontakt verschieben** und dann das Ziel-**+** wählen. Der Quellzweig darf nicht leer werden. Die Endspule wird nicht gezogen; ihre Adresse lässt sich im Detailbereich ändern.
4. **KOP prüfen** prüft den Entwurf, ohne zu speichern oder den Modus zu ändern (auch in RUN). Korrekturen übernehmen und erneut prüfen. In **STOP** über **Projekt speichern** den vollständigen Entwurf übernehmen. Speichern prüft nochmals; **KOP prüfen** ist ein eigener, schreibgeschützter Prüfschritt, keine Freigabe und keine Pflichtschaltfläche vor dem Speichern. **RUN (Start)** startet das gespeicherte Projekt, keinen ungespeicherten Entwurf. **STOP** hält die Logikausführung an und setzt alle simulierten Sollausgänge auf 0.

## Beispiel im Editor nachbauen

1. In **STOP** von einem ST-Entwurf beginnen. Ist bereits KOP geöffnet, bei Bedarf zuerst exportieren und dann **Zu ST wechseln** und bestätigen. Das öffnet einen leeren ST-Entwurf; ein Zwischenspeichern als ST ist zum Nachbauen nicht nötig. Unter **Simulierte Stationsadressen** nur `5` eintragen. Unter **Symboltabelle → Symbol hinzufügen** diese Zuordnungen anlegen oder vorhandene Zeilen entsprechend anpassen:

   | Name | Station | Port | Bit |
   | --- | --- | --- | ---: |
   | Start | S5 | I | 0 |
   | Freigabe | S5 | I | 1 |
   | Hand | S5 | I | 2 |
   | Sperre | S5 | I | 3 |
   | Lampe | S5 | Q | 0 |

2. **Neuer Kontaktplan** wählen und das Verwerfen eines vorhandenen ST-Texts bestätigen, wenn gefragt. Der neue Entwurf beginnt mit einem Schließer `S5.I0` und der Endspule `S5.Q0`. Den Schließer auf `Start`, die Spule auf `Lampe` setzen, jeweils mit **Operand übernehmen**.
3. In der Palette **Schließer** wählen. `Start` im Plan auswählen und **Abschnitt dahinter hinzufügen** wählen. Den vorbelegten Kontakt auf `Freigabe` ändern. Mit diesem Kontakt ausgewählt **Parallelen Zweig hinzufügen** wählen und den neuen Kontakt auf `Hand` ändern. `Freigabe` und `Hand` müssen im selben Abschnitt übereinander liegen, nicht hintereinander.
4. Bei ausgewähltem Kontakt im parallelen Abschnitt in der Palette **Öffner**, dann **Abschnitt dahinter hinzufügen** wählen. Der neue Abschnitt enthält einen Öffner. Dessen Operand ist `Sperre`. Alternativ einen Schließer anlegen und im Detailbereich **Zu Öffner ändern** wählen. Es bleibt bei einem Netzwerk: Start UND (Freigabe ODER Hand) UND NICHT Sperre → Lampe.
5. **KOP prüfen**, in **STOP** **Projekt speichern** und die folgende Signalfolge ausführen.

### Referenzsignalfolge

Im **E/A-Monitor** an **Station 5** vor RUN die vier Eingänge auf 0 setzen. **RUN (Start)** wählen und die Eingänge gemäß Tabelle einzeln umschalten; nach jedem Schritt den nächsten Simulatorzyklus abwarten. Beobachtet wird `Q0` unter **Sollausgänge**, keine Rückmeldung einer echten Lampe. Im **Projekteditor** zeigt **Online-Stromfluss · Scan #…** den bestätigten Pfad über Kontakte, Zweige, Sammelpunkt und Spule. Ein Kontakt zeigt seinen Rohwert auch ohne ankommende Versorgung; beim Öffner ist `FALSE` daher nicht automatisch Durchgang. Die [Stromfluss-Referenzfolge mit den Eingangswörtern 0, 3, 5 und 13](STROMFLUSS.md#kontaktplan-öffner-mit-und-ohne-einspeisung) trennt diese Fälle.

| Schritt | Start I0 | Freigabe I1 | Hand I2 | Sperre I3 | Lampe Q0 |
| --- | ---: | ---: | ---: | ---: | ---: |
| RUN mit allen Eingängen aus | 0 | 0 | 0 | 0 | 0 |
| Start ein | 1 | 0 | 0 | 0 | 0 |
| Freigabe ein | 1 | 1 | 0 | 0 | 1 |
| Hand zusätzlich ein | 1 | 1 | 1 | 0 | 1 |
| Freigabe aus (Hand übernimmt) | 1 | 0 | 1 | 0 | 1 |
| Sperre ein (Öffner unterbricht) | 1 | 0 | 1 | 1 | 0 |
| Sperre aus | 1 | 0 | 1 | 0 | 1 |
| STOP | 1 | 0 | 1 | 0 | 0 |

## Export, Import und Profilwechsel

**Entwurf als JSON exportieren** lädt `sentinel-projekt.json` herunter. Bei KOP enthält die Datei den aktuellen Entwurf als V3, nicht E/A-Werte oder Betriebsmodus. Ein Export ist kein Nachweis einer erfolgreichen Prüfung. **JSON als Entwurf importieren** liest die Datei und ersetzt nach einer gegebenenfalls nötigen Bestätigung nur den Browserentwurf. Ein KOP-Projekt importieren oder per Import ersetzen ist nur in **STOP** möglich. Die Importprüfung ist nicht die vollständige serverseitige Prüfung: anschließend **KOP prüfen**, in **STOP** speichern und erst bei Bedarf RUN starten. **Serverstand laden** holt bei einem Konflikt den gespeicherten Stand in den Editor; vorher bei Bedarf den eigenen Entwurf exportieren. Import, Profilwechsel und Laden des Serverstands verwerfen offene Operandeingaben nur nach ausdrücklicher Bestätigung. Wer eine Eingabe behalten will, übernimmt sie vorher.

V1 (ST ohne Symbole) und V2 (ST mit Symbolen) bleiben unverändert. [V4 (FUP)](FUP.md) und [V5 (SFC)](SFC.md) sind eigene Grafikprofile. V3 wird ausschließlich aus dem strukturierten Graphen ausgeführt: `program` ist immer der leere String; im V3-Projekt gibt es keinen parallelen ST-Quelltext und keine automatische Umwandlung. **Zu ST wechseln** verwirft nach Bestätigung nur den Kontaktplan des Entwurfs und öffnet einen leeren ST-Entwurf. Erst das Speichern des vollständigen Projekts in STOP wechselt das Serverprojekt. Dasselbe gilt in Gegenrichtung und beim Import eines anderen Profils. Stationsadressen, Symbole und Logik werden dabei gemeinsam übernommen, nie einzeln oder teilweise. Wer den alten Plan behalten will, exportiert ihn vor dem Wechsel.

KOP läuft nur in diesem Simulatorprofil. Keine Kopplung an DP-CLI, PROFIBUS-Geräte oder Hardware-Prüfstand (auch keine Prüfstandsvorschau), keine ST-Bibliothek, kein **Grafischer Logik-Assistent** und keine **Virtuelle E/A-Zuordnung** für ST. KOP unterstützt keine lokalen Werte, Remanenz, Timer, Zähler, Bausteine oder Ausgänge als Kontakte. RUN und STOP hier sind keine Hardwarebefehle; nicht am Live-Prüfstand ausprobieren.

## Getrennter Offline-Vergleich mit dem Mischprofil

Unter **ET 200L · Mischprofil → ST-, KOP-, FUP- und SFC-Symbole auf Mischprofilkanäle
legen → KOP V3 öffnen** eine gespeicherte Datei wählen. Für die Kanaldatei
braucht auch eine direkte Adresse wie `S5.I0` ein Symbol. Mehrfach benutzte
Kontakte am selben Eingang benötigen nur eine Verbindung. Der Browser zeigt
offene Signale und die Reihenfolge der Maskenbits an. Die Anzahl der
Eingangsbilder ist noch kein Prüfergebnis.

`python3 -B profile_map.py --kop examples/kontaktplan.json examples/kontaktplan.kanaele.json`
prüft am Terminal alle 16 Eingangsbilder des Beispiels. Nur die Kombinationen
3, 5 und 7 ergeben eine aktive Lampe. Dafür ist eine eigene, ausdrücklich
geprüfte [Zuordnung zum Mischprofil](PROFIBUS.md#kontaktplan-als-mischprofil-prüfen)
nötig. Der dort erzeugte ST-Text gehört zu einem **anderen Ziel**, nicht zum
V3-Projekt. Die private KOP-Auswertung bleibt eine Simulation. Der Vergleich
ändert weder den Editor noch den Betriebsmodus eines laufenden Dienstes.
Mit `kop-vergleichen ID examples` lässt sich diese Übersetzung in der
[STOP-Konsole mit dem RAM-Ziel vergleichen](PROFIBUS.md#kop-und-fup-mit-dem-ram-ziel-vergleichen).
Mit `kop-paket-pruefen ORDNER` lassen sich darüber hinaus Projekt,
Kanaldatei und ST-Export als [Grafikpaket in STOP](PROFIBUS.md#grafikpaket-in-der-stop-konsole)
prüfen und anschließend ausdrücklich in den RAM übernehmen. Kein automatischer Start.
Für die Übergabe als **eine Datei** nach der Vorprüfung
[`--paket-export ORDNER PRÜFSUMME`](PROFIBUS.md#grafikrevision-aus-projekt-und-kanaldatei-erzeugen)
statt `--export` verwenden. Die STOP-Konsole prüft das Paket mit
`kop-revision-pruefen PFAD` erneut.

## Dateiformat und Fehlergrenzen

V3 ist eine UTF-8-JSON-Projektdatei ohne BOM bis 64 KiB (65.536 Bytes), einschließlich JSON-Hülle und Symbolen. Simulator und Browser schreiben V3 beim Speichern bzw. Export kompakt, ohne Einrückung, zusätzliche Leerzeichen oder abschließenden Zeilenumbruch (LF). Eingerückte Eingabedateien sind zulässig; ihre Leerzeichen und Zeilenumbrüche zählen zur Dateigröße. Doppelte Schlüssel im selben JSON-Objekt werden auf jeder Ebene abgewiesen, auch wenn sie erst nach dem Auflösen von JSON-Escapes gleich sind. Auf der obersten Ebene stehen genau `version` (Ganzzahl 3), `addresses` (konfigurierte Stationsadressen), `symbols` (Liste, auch leer), `program` (leerer String) und `graph`. Im Beispiel ist `addresses` die Liste mit der einzigen Adresse 5. Symbole enthalten genau `name`, `address`, `port` und `bit`.

| Ebene | Felder und Grenzen |
| --- | --- |
| `graph` | Genau `language` mit dem Wert `KOP` und `rungs`, eine Liste mit 1–16 Netzwerken. |
| Netzwerk | Genau `coil` (Operand der Endspule) und `sections`, eine Liste mit 1–16 Abschnitten. Insgesamt höchstens 64 Kontakte je Netzwerk. |
| Abschnitt | Genau `branches`, eine Liste mit 1–8 parallelen Zweigen. |
| Zweig | Liste mit 1–8 Kontakten in Reihe. |
| Kontakt | Genau `operand` und `negated`; letzteres ist ein JSON-Boolean: `false` für Schließer, `true` für Öffner. Weder Zahlen noch Zeichenketten gelten als Boolean. |

Leere Gruppen und zusätzliche Felder sind ungültig. Ein Kontakt bezeichnet genau einen Eingang (`I`), eine Endspule genau einen Ausgang (`Q`) einer ausdrücklich konfigurierten Station. Zulässig sind direkte Adressen der Form `S` + Stationsnummer (0–125) + Punkt + `I` oder `Q` + Bitnummer (0–15), ohne führende Nullen, oder gültige Aliase aus der Symboltabelle. Die Stationsadresse 2 ist reserviert und nicht konfigurierbar. Operanden bestehen aus 1–64 ASCII-Zeichen, Groß-/Kleinschreibung ist unerheblich. Keine Ausdrücke oder ST-Fragmente. Ein physischer Ausgang darf nur einmal als Endspule verwendet werden, auch wenn ein Netzwerk ihn per Alias und ein anderes direkt adressiert.

**Fehlerprobe am Entwurf:** In der Symboltabelle `Sperre` beispielsweise zu `SperreNeu` umbenennen, ohne den Öffner anzupassen. Der Plan markiert den betroffenen Bezug mit `!`. **KOP prüfen** meldet den unbekannten Alias an Netzwerk 1, Abschnitt 3, Zweig 1, Kontakt 1. Den Namen wiederherstellen und erneut prüfen. Entsprechend werden etwa ein Ausgang als Kontakt, eine nicht konfigurierte Station, eine doppelt belegte Endspule oder eine überschrittene Strukturgrenze abgewiesen. Ein fehlgeschlagenes Speichern übernimmt nichts, auch keine bereits gültigen Teile des Entwurfs.

## Simulator-API

Ein V3-API-Projekt enthält kein `version`-Feld, sondern genau `addresses`, `symbols`, `program` (leer) und `graph`. `Runtime.state()` und damit `/api/state` liefern für V3 zusätzlich `graph` und `symbols` (auch wenn die Liste leer ist); `program` bleibt leer. Die Stationen stehen wie bisher im Zustandsfeld `stations`. Das Zustandsobjekt ist nicht das API-Projektobjekt. Nach erfolgreicher RUN-Auswertung kann oben `observation` mit dem KOP-Feld `rungs` erscheinen. `value` am Kontakt ist das Rohbit; `flow` ist der Durchgang hinter dem Kontakt bzw. am Abschnittsausgang. Siehe [Probenformat, Zeitbasis und GET-Frist](STROMFLUSS.md#zustands-api-und-zeitbasis). Die Anzeige wird nicht im Graphen oder im Export gespeichert.

- `POST /api/validate` prüft das API-Projekt schreibgeschützt in STOP und RUN. Graphfehler stehen in `diagnostics` unter `field: "graph"` mit deutscher `message` und 1-basiertem Netzwerk, Abschnitt, Zweig und Kontakt, soweit der Fehler einem Element zugeordnet werden kann. Spulenfehler nennen Netzwerk und Spule. Andere Fehler behalten ihr Feld (z. B. `symbols`, `addresses` oder `project` bei Überschreiten der Dateigröße). Die Prüfung kann beim ersten Fehler enden.
- `POST /api/project` nimmt zum vollständigen neuen API-Projekt zusätzlich `expected` entgegen und speichert nur in STOP, ohne Teilübernahme. `expected` beschreibt den bisherigen Serverstand, nicht den neuen Entwurf. ST → V3 erfordert alle V3-Felder und den bisherigen ST-Stand in `expected`. V3 → ST erfordert ein vollständiges ST-Projekt mit expliziter Symbolliste (ggf. leer), ohne `graph`, und das vollständige bisherige V3-Projekt in `expected`. `/api/program` ist für ein gespeichertes V3-Projekt gesperrt.
- Erfolgreiche Antworten von `GET /api/state` sowie erfolgreiche Zustandsantworten auf Projekt-, Eingabe- und Modusänderungen enthalten auf oberster Ebene `run_epoch`. Der Simulator erzeugt den Wert pro Prozess mit `uuid4().hex` (32 kleingeschriebene Hexzeichen) und bindet ihn unter `server.lock` an die aktuelle Runtime und deren STOP-Generation. Jedes STOP (auch in STOP), ein Scanfehler und jeder erfolgreiche Projektersatz (auch mit identischem Inhalt) entwerten die bisherige Epoche vor der nächsten Zustandsantwort oder Prüfung. `run_epoch` ist kein Geheimnis und keine Authentifizierung; es gehört nicht zum Projektobjekt, zur V3-Datei, zu `Runtime.state()`, zur Persistenz oder zu `expected`.
- `POST /api/mode` benötigt für RUN bei V3 ein vollständig passendes `expected` einschließlich `graph`, leerem `program` und `symbols` (auch `[]`). Listenreihenfolge und JSON-Werttypen müssen übereinstimmen; die Reihenfolge von Objektschlüsseln ist unerheblich. Zusätzlich muss V3 `run_epoch` neben `mode` und `expected` mitsenden. Der Server prüft beide Werte vor dem Wechsel unter derselben Sperre: Fehlt einer oder weicht er ab, bleibt der Modus unverändert und der Server antwortet mit HTTP 409. STOP benötigt keines der beiden Felder; eine veraltete Epoch blockiert STOP nicht. Für V1/V2 bleiben Anfragen ohne Epoch nach den bisherigen Regeln zulässig und haben diesen Ordnungsschutz nicht. Senden sie eine Epoch mit, wird sie bei RUN geprüft.
- Der Browser bindet RUN an die vor dem Klick sichtbare Epoch, übernimmt für diesen Klick keinen neueren Wert aus einem nachgeholten GET und wiederholt nach STOP kein RUN automatisch. Bei Alt- oder Mock-Antworten ohne Epoch bietet er für V3 kein RUN an; für V1/V2 bleibt das bisherige Verhalten erhalten. STOP bleibt bei blockiertem RUN und nach einem Timeout möglich. Ein an eine alte Epoch gebundenes RUN wird nach STOP, Scanfehler oder Projektersatz abgelehnt, auch ohne dazwischenliegenden GET. Die Regel verhindert kein RUN, das der Server bereits vor STOP ausgeführt hat.

Auch in API-Anfragen werden doppelte JSON-Schlüssel abgewiesen. Bei `/api/validate` können doppelte Felder innerhalb von `graph` als Graphdiagnose mit Fundstelle gemeldet werden; doppelte Felder außerhalb des Graphen sind Anfragefehler.

## Offline-Tests

Im Projektverzeichnis ausführen:

- `python3 -B -m unittest -v tests.languages.test_kop` – Auswertung, Dateiformat und 64-KiB-Grenze, API-Konflikte und Profilwechsel; mit temporären Dateien und HTTP-Handlern ohne Listener.
- `node --test tests/web/kop.test.cjs tests/web/engineering-ui.test.cjs` – KOP-Editor und Projektverwaltung mit simulierter Browser-API, ohne Server oder Geräte.

Siehe auch [Simulator-API](../README.md#simulator-api) und [Abnahmetests](../README.md#abnahmetests) im README.
