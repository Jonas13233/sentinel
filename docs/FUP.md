# Funktionsplan (FUP) · Nur Simulator

Projektversion 4 (V4) führt einen zustandslosen BOOL-Funktionsplan aus. Der Graph ist die einzige Programmquelle; `program` bleibt leer. Im RUN-Scan werden `IN`-Blöcke aus dem aktuellen Eingangsabbild gelesen, Gatter in Abhängigkeitsreihenfolge ausgewertet und die Ergebnisse über `OUT` in das simulierte Sollausgangsabbild geschrieben. Rasterpositionen sowie die Reihenfolge der Block- und Leitungslisten ändern die Logik nicht. Nicht belegte Sollausgänge bleiben 0. Das ist kein vollständiger IEC‑61131‑3-Funktionsplan.

## Beispiel laden und bedienen

1. Im Simulator **STOP** wählen und [`examples/funktionsplan.json`](../examples/funktionsplan.json) über **JSON als Entwurf importieren** öffnen. Einen gegebenenfalls nötigen Ersatz des bisherigen Entwurfs bewusst bestätigen. Unter **Projekteditor** erscheint **Funktionsplan (FUP) · Nur Simulator**. Importieren startet nichts und ändert den gespeicherten Stand nicht.
2. Mit **FUP prüfen** den Entwurf prüfen und in STOP über **Projekt speichern** übernehmen. Speichern prüft nochmals; die separate Prüfung speichert nichts und ist keine Voraussetzung fürs Speichern. **RUN (Start)** startet das gespeicherte Projekt. Bei einem abweichenden Entwurf bietet der Browser keinen RUN-Start an.
3. Im **E/A-Monitor** an **Station 5** die Eingänge entsprechend der [Wahrheitstabelle](#wahrheitstabelle) schalten und nach jeder Einstellung den nächsten Simulatorzyklus abwarten. **STOP** hält die Logik an und setzt alle simulierten Sollausgänge sofort auf 0, auch wenn die Eingänge unverändert bleiben. Die Sollausgänge sind keine physischen Rückmeldungen. Im **Projekteditor** zeigt **Online-Stromfluss · Scan #…** die bestätigten BOOL-Werte der Blöcke und die Signale auf Leitungen, Pins und Abzweigen. Die [Stromfluss-Referenzfolge mit den Masken 2, 3, 4 und 5](STROMFLUSS.md#funktionsplan-abzweig-not-und-out) zeigt den Abzweig von `Wahl`, den negierten NOT-Ausgang und `OUT`.

## Beispiel grafisch nachbauen

1. In **STOP** unter **Simulierte Stationsadressen** nur `5` einstellen. In der **Symboltabelle** über **Symbol hinzufügen** diese Zuordnungen anlegen oder vorhandene Zeilen anpassen: `Wahl` → `S5.I0`, `Links` → `S5.I1`, `Rechts` → `S5.I2`, `Lampe` → `S5.Q0`. Andere, nicht benötigte Symbolzeilen bei Bedarf über **Entfernen** löschen, damit keine ungültigen oder doppelten Zuordnungen übrig bleiben.
2. **Neuer Funktionsplan** wählen und das Verwerfen des bisherigen Plans oder ST-Texts bestätigen, falls gefragt. Bei bereits geöffnetem FUP den alten Entwurf bei Bedarf exportieren und zunächst **Zu ST wechseln** wählen; dazu muss der leere ST-Zwischenentwurf nicht gespeichert werden. Der neue FUP beginnt mit `#1 IN` bei (0,0) und `#2 OUT` bei (1,0), bereits verbunden. `#2 OUT` im Raster anklicken oder unter **Blockdetails** im Feld **Block wählen** auswählen. Dann **Block samt Leitungen löschen** wählen. `#1 IN` bleibt stehen; neue Blöcke erhalten jeweils die kleinste freie ID. Der nächste Block (`Links`) bekommt daher `#2`.
3. `#1 IN` nach Spalte 0, Zeile 1 ziehen oder in den **Blockdetails** **Block verschieben** wählen, **Spalte** und **Zeile** einstellen und **Block hierher verschieben** wählen. Für den Nachbau per Ziehen ggf. zuerst **Gesamtes Raster anzeigen** wählen. Die übrigen Blöcke in Tabellenreihenfolge aus der **Blockpalette** auf freie Rasterzellen ziehen. Ohne Ziehen: Den gewünschten Blocktyp in der Palette anklicken, dann die freie **+**-Zelle anklicken oder **Spalte** und **Zeile** einstellen und **Block hier einsetzen** wählen. Für `IN` und `OUT` den Block anklicken oder **Block wählen** nutzen, den **Operand** eingeben und mit **Operand übernehmen** oder Eingabetaste bestätigen. **Eingabe verwerfen** setzt nicht übernommenen Text zurück. Solange dieser offen ist, sind Prüfen, Speichern, Export und RUN-Start gesperrt.

   | Block | Typ | Spalte | Zeile | Operand |
   | ---: | --- | ---: | ---: | --- |
   | 1 | IN | 0 | 1 | Wahl |
   | 2 | IN | 0 | 0 | Links |
   | 3 | IN | 0 | 3 | Rechts |
   | 4 | NOT | 1 | 2 | – |
   | 5 | AND | 2 | 0 | – |
   | 6 | AND | 2 | 3 | – |
   | 7 | OR | 3 | 1 | – |
   | 8 | OUT | 4 | 1 | Lampe |

4. Leitungen vom rechten Ausgang zum linken Eingangspin ziehen. Alternativ erst den Ausgang anklicken, dann den freien Zielpin; mit Tastatur oder ohne Ziehen geht es auch über **Ausgang verbinden**, den freien Eingangspin in der Zielliste und **Leitung verbinden**. Ein Punkt auf der Leitung kennzeichnet einen Abzweig. Für `#1` den Ausgang für beide Ziele verwenden. In den Blockdetails zeigt **Trennen** neben einer Verbindung, welche Leitung sich entfernen lässt.

   | Quelle | Ziel | Zielpin |
   | ---: | ---: | ---: |
   | 1 | 4 | 0 |
   | 1 | 5 | 0 |
   | 2 | 5 | 1 |
   | 4 | 6 | 0 |
   | 3 | 6 | 1 |
   | 5 | 7 | 0 |
   | 6 | 7 | 1 |
   | 7 | 8 | 0 |

5. **FUP prüfen**, **Projekt speichern**, dann **RUN (Start)**. Die Lampe soll bei `Wahl = 1` dem Eingang `Links`, sonst dem Eingang `Rechts` folgen: `(Wahl AND Links) OR ((NOT Wahl) AND Rechts)`.

### Wahrheitstabelle

Die Maske ist das Eingangsabbild von S5 mit allen übrigen Bits auf 0: `I0 + 2·I1 + 4·I2`. In RUN ist `Q0` bei den Masken 3, 4, 6 und 7 gesetzt.

| Maske | Wahl I0 | Links I1 | Rechts I2 | Lampe Q0 in RUN |
| ---: | ---: | ---: | ---: | ---: |
| 0 | 0 | 0 | 0 | 0 |
| 1 | 1 | 0 | 0 | 0 |
| 2 | 0 | 1 | 0 | 0 |
| 3 | 1 | 1 | 0 | 1 |
| 4 | 0 | 0 | 1 | 1 |
| 5 | 1 | 0 | 1 | 0 |
| 6 | 0 | 1 | 1 | 1 |
| 7 | 1 | 1 | 1 | 1 |

STOP-Probe: Bei Maske 7 **STOP** wählen. `Q0` und alle übrigen Sollausgänge sind dann 0; die simulierten Eingänge bleiben gesetzt.

## Entwürfe, Diagnose und Profilwechsel

- **Entwurf als JSON exportieren** lädt `sentinel-projekt.json` mit dem Browserentwurf herunter, ohne E/A-Abbilder oder Modus. Ein strukturell gültiger, azyklischer FUP bleibt auch mit fehlenden Anschlüssen, ohne `OUT`, mit ungenutzten Blöcken, unaufgelösten Operandenbezügen oder mehrfach belegtem physischem Ausgang sichtbar. Sind die Projektadressen und die Symbolzeilen abgesehen von den unten beschriebenen verwaisten Stationsbezügen gültig, lässt sich der Entwurf exportieren und erneut importieren. **Unfertiger Entwurf** und `!` am Block zeigen offene Punkte im Graphen; ein anklickbarer Hinweis führt zum betroffenen Block oder Pin. Ein solcher Entwurf ist nicht speicher- oder ausführbar. Strukturell ungültige Pläne weist der Browser bereits beim Import oder bei der Bearbeitung zurück.
- Wird eine Station aus **Simulierte Stationsadressen** entfernt, bleiben in V4 ansonsten gültige Symbolzeilen mit Bezug auf diese Station als verwaiste Referenzen erhalten. Die Stationsauswahl der Zeile zeigt die alte Adresse als **nicht in der Adressliste** an. Beim lokalen JSON-Export und -Reimport bleiben die ursprüngliche Zuordnung und die Operanden unverändert; nichts wird automatisch auf eine andere Station umgebogen. Solange ein solcher Bezug besteht, meldet **FUP prüfen** den Entwurf als ungültig. Er lässt sich weder speichern noch in RUN ausführen – auch wenn kein Block das betroffene Symbol verwendet. Zur Korrektur die Station wieder aufnehmen oder die Symbolzeile gezielt umstellen bzw. entfernen und nötigenfalls betroffene Operanden anpassen.
- **FUP prüfen** zeigt bei erkennbar unfertigen Plänen zunächst eine lokale Diagnose; vollständige Entwürfe werden serverseitig geprüft. Die Prüfung speichert nichts und ändert den Modus nicht. Fehlerprobe: In STOP in den **Blockdetails** von `#8` die Leitung an Eingang 0 mit **Trennen** entfernen. **FUP prüfen** meldet den offenen Pin. Erneut `#7` mit `#8`, Pin 0, verbinden und prüfen. Bei einem Konflikt den eigenen Entwurf gegebenenfalls erst exportieren und dann **Serverstand laden** wählen.
- V1 und V2 bleiben ST, V3 ist ausschließlich [KOP](KOP.md), V4 ausschließlich FUP und V5 ausschließlich [SFC](SFC.md). **Neuer Kontaktplan**, **Neuer Funktionsplan**, **Neue Schrittkette**, **Zu ST wechseln** oder der Import eines anderen Profils ersetzen nur den Entwurf, bei Verlust nach ausdrücklicher Bestätigung. Nicht übernommener Operandentext wird ebenfalls nicht stillschweigend verworfen. Ein Wechsel zu ST erzeugt einen leeren ST-Entwurf; es gibt keine automatische Übersetzung zwischen den Profilen und keinen parallelen ST-Text. Erst das Speichern des vollständigen Projekts in STOP wechselt den Serverstand. FUP wird in STOP bearbeitet, importiert oder ersetzt; in RUN ist der Plan nur lesbar.
- FUP ist nur im Simulator verfügbar: kein Hardwarepfad, keine DP-CLI, kein Live-Prüfstand und keine Prüfstandsvorschau. ST-Bibliothek, grafischer ST-Logik-Assistent und virtuelle E/A-Zuordnung für ST stehen für FUP nicht zur Verfügung. Keine Timer, Zähler, lokale Werte, Remanenz, frei definierbaren Bausteine oder Ausgänge als Signalquelle.

## Getrennter Offline-Vergleich mit dem Mischprofil

Unter **ET 200L · Mischprofil → ST-, KOP-, FUP- und SFC-Symbole auf
Mischprofilkanäle legen → FUP V4 öffnen** eine vollständige V4-Datei
auswählen. Die [Schrittfolge zum Beispiel](PROFIBUS.md#funktionsplan-als-mischprofil-prüfen)
zeigt die Bitwahl für Wahl, Links, Rechts und Lampe. Auch direkte Operanden
benötigen ein Symbol. Die Anzeige nennt je Eingang die angeschlossenen
Pins und die über Leitungen erreichbaren OUT-Blöcke. Mehrere IN-Blöcke
derselben Adresse teilen sich eine Zuordnung. Der normale Import im
Editor bleibt davon unabhängig und erlaubt weiterhin unfertige Entwürfe.

`python3 -B profile_map.py --fup examples/funktionsplan.json examples/funktionsplan.kanaele.json`
prüft am Terminal alle acht Eingangsbilder des Beispiels. Die Lampe ist
bei den Masken 3, 4, 6 und 7 EIN. Der Abzweig von `Wahl` verwendet dieselbe
Eingangsbindung an beiden Pins. Das [separat exportierbare Zielprofil](PROFIBUS.md#funktionsplan-als-mischprofil-prüfen)
enthält nur ST, keinen FUP-Graphen. Der Vergleich benutzt zwei private
Kerne, nicht das Projekt im Browser oder einen laufenden Dienst.
Mit `fup-vergleichen ID examples` lässt sich diese Übersetzung in der
[STOP-Konsole mit dem RAM-Ziel vergleichen](PROFIBUS.md#kop-und-fup-mit-dem-ram-ziel-vergleichen).
Mit `fup-paket-pruefen ORDNER` lassen sich darüber hinaus Projekt,
Kanaldatei und ST-Export als [Grafikpaket in STOP](PROFIBUS.md#grafikpaket-in-der-stop-konsole)
prüfen und anschließend ausdrücklich in den RAM übernehmen. Kein automatischer Start.
Für die Übergabe als **eine Datei** nach der Vorprüfung
[`--paket-export ORDNER PRÜFSUMME`](PROFIBUS.md#grafikrevision-aus-projekt-und-kanaldatei-erzeugen)
statt `--export` verwenden. Die STOP-Konsole prüft das Paket mit
`fup-revision-pruefen PFAD` erneut.

## Dateiformat und Grenzen

Eine V4-Datei ist UTF-8-JSON ohne BOM, höchstens 65.536 Bytes einschließlich Hülle und Symbolen. Export und Speicherung schreiben sie kompakt ohne Schluss-LF. Eingerücktes JSON ist beim Import zulässig; seine Leerzeichen und Zeilenumbrüche zählen zum Limit. Doppelte Schlüssel, auch nach Auflösen von Escapes, und zusätzliche Felder sind auf keiner Ebene zulässig. Ganzzahlen müssen auch im Browserimport ohne Nachkomma oder Exponent geschrieben sein (`1`, nicht `1.0` oder `1e0`); Text in JSON-Zeichenketten wird dabei nicht als Zahl behandelt. Bei fehlerhaftem JSON oder einem strukturell ungültigen Graphen übernimmt der Import den Entwurf nicht. Soweit zuordenbar, nennen Strukturdiagnosen die Block-ID (sonst die Position in `nodes`) oder die Position in `wires`; Listenpositionen beginnen bei 1.

Minimalbeispiel:

```json
{"version":4,"addresses":[5],"program":"","symbols":[],"graph":{"language":"FUP","nodes":[{"id":1,"type":"IN","x":0,"y":0,"operand":"S5.I0"},{"id":2,"type":"OUT","x":1,"y":0,"operand":"S5.Q0"}],"wires":[{"from":1,"to":2,"pin":0}]}}
```

| Ebene | Exakte Felder und Grenzen |
| --- | --- |
| Projekt | `version` (Ganzzahl 4), `addresses` (konfigurierte Stationsadressen), `program` (leerer String), `symbols` (Liste, auch leer), `graph`. Symbole enthalten genau `name`, `address`, `port`, `bit`. |
| `graph` | `language` (`"FUP"`), `nodes` (1–64 Blöcke), `wires` (0–128 Leitungen). |
| Block | `id` (eindeutig, 1–65.535), `type` (`IN`, `OUT`, `NOT`, `AND`, `OR`), `x` (Spalte) und `y` (Zeile), beide 0–15. Pro Rasterzelle höchstens ein Block. Zusätzlich `operand` nur und zwingend bei `IN` und `OUT`. |
| Leitung | `from` (Quell-ID), `to` (Ziel-ID), `pin` (Eingang am Ziel), alles Ganzzahlen. IDs müssen auf vorhandene Blöcke verweisen. `NOT` und `OUT` haben nur Pin 0, `AND` und `OR` Pin 0 und 1, `IN` keinen Eingang. |

`OUT` ist eine reine Senke. Jeder andere Block hat einen Ausgang, dessen Signal mehrere Eingangspins speisen darf, auch beide Pins desselben Gatters. Mehrfachtreiber an einem Pin, Selbstverbindungen und Zyklen sind unzulässig. Für ein gültiges Serverprojekt muss jeder Eingangspin genau einen Treiber haben, mindestens ein `OUT` vorhanden sein und jeder Block zu einem `OUT` beitragen.

Wie bei KOP benennt ein Operand mit 1–64 ASCII-Zeichen entweder direkt einen Kanal (`S5.I0`, `S5.Q0`) oder einen Alias aus der Symboltabelle. Groß-/Kleinschreibung ist unerheblich. Direkte Stationsnummern liegen bei 0–125, Bitnummern bei 0–15, ohne führende Nullen. Die Station muss konfiguriert sein; Adresse 2 ist reserviert. `IN` darf nur `I`, `OUT` nur `Q` bezeichnen. Keine Ausdrücke oder ST-Fragmente. Ein physischer Ausgang darf nur einmal belegt sein, unabhängig davon, ob direkt oder per Alias adressiert wird.

## Simulator-API

V4 verwendet dieselben Simulatorrouten wie V3. Das API-Projekt hat genau `addresses`, `program` (leer), `symbols` (auch `[]`) und `graph`, **ohne** `version`. `GET /api/state` liefert diese Programmdaten außer `addresses`: Die Stationsadressen stehen in `stations`. Das Zustandsobjekt ist kein API-Projektobjekt. Nach erfolgreicher RUN-Auswertung kann oben `observation` mit dem FUP-Feld `nodes` erscheinen. Die Liste enthält die Block-IDs und berechneten BOOL-Werte in Graphreihenfolge, einschließlich `OUT`. Siehe [Probenformat, Zeitbasis und GET-Frist](STROMFLUSS.md#zustands-api-und-zeitbasis). Die Anzeige wird nicht im Graphen oder im Export gespeichert.

- `POST /api/validate` prüft das API-Projekt schreibgeschützt in STOP und RUN. Graphfehler stehen in `diagnostics` mit `field: "graph"` und deutscher `message`, möglichst mit Block-ID und Pin oder 1-basierter Leitungsposition. Die Prüfung kann beim ersten Fehler enden. Adress-, Symbol- oder Größenfehler können andere Felder betreffen. Doppelte JSON-Schlüssel sind auch in API-Anfragen unzulässig. Betrifft der doppelte Schlüssel den Graphen, kann die Meldung den FUP-Graphen, den Block (mit ID, sonst ggf. mit 1-basierter Position in `nodes`) oder die 1-basierte Position in `wires` nennen. Duplikate außerhalb des Graphen bleiben allgemeine Anfragefehler.
- `POST /api/project` nimmt zusätzlich `expected` mit dem vollständigen bisherigen Serverprojekt entgegen. Nur in STOP wird das neue Projekt vollständig oder gar nicht gespeichert. Für einen Wechsel von FUP zu ST muss der neue Stand eine explizite Symbolliste (ggf. leer), aber keinen `graph` enthalten. `/api/program` ist für ein gespeichertes FUP-Projekt gesperrt.
- `POST /api/mode` mit `mode: "RUN"` benötigt das vollständige gespeicherte FUP-Projekt als `expected` und die aktuelle `run_epoch` daneben. Bei `expected` zählen Listenreihenfolge und JSON-Werttypen, nicht die Reihenfolge der Objektschlüssel. Fehlt eine der beiden Angaben oder weicht sie ab, antwortet der Server mit HTTP 409, ohne den Modus zu ändern. STOP benötigt keines der Felder. `run_epoch` steht auf oberster Ebene der HTTP-Zustandsantworten, nicht in der Projektdatei, in `Runtime.state()` oder in `expected`. Unter `server.lock` ist sie an die aktuelle Runtime und deren STOP-Generation gebunden. Jedes STOP (auch in STOP), ein Scanfehler und jeder erfolgreiche Projektersatz (auch mit identischem Inhalt) entwerten die bisherige Epoche vor der nächsten Zustandsantwort oder Prüfung, auch ohne dazwischenliegenden GET. Der Browser bindet RUN an die vor dem Klick sichtbare Epoch, bietet ohne Epoch für FUP kein RUN an und wiederholt nach STOP kein RUN automatisch.

Offline-Prüfroutine im Projektverzeichnis: `python3 -B -m unittest -v tests.languages.test_fup` (Scan und STOP, Format und Grenzen, API und Profilwechsel; HTTP-Handler ohne Listener und ohne Geräte). Für die manuelle Simulatorprobe siehe [Wahrheitstabelle](#wahrheitstabelle).
