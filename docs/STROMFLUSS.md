# Online-Stromfluss für KOP und FUP · Nur Simulator

Der Projekteditor zeigt eine Momentaufnahme der letzten erfolgreichen RUN-Auswertung des gespeicherten Plans. Das ist logischer Durchgang (KOP) bzw. ein BOOL-Signal (FUP), kein gemessener Strom und keine physische Rückmeldung. Der E/A-Monitor kann nach einer Eingangsänderung bereits den neuen Eingabewert anzeigen, obwohl der nächste Scan ihn noch nicht ausgewertet hat. Der Plan bleibt beim belegten Scan oder zeigt vorübergehend keine Probe; er berechnet nichts aus den aktuellen Monitorwerten nach.

## Bedienung und Referenzfolge

1. Im Simulator **STOP** wählen, eines der unten verlinkten Beispiele über **JSON als Entwurf importieren** öffnen, **KOP prüfen** bzw. **FUP prüfen** und **Projekt speichern** wählen. Dann **RUN (Start)**. Import und Prüfung allein übernehmen oder starten das Projekt nicht.
2. Im **E/A-Monitor → Station 5** die Eingänge für den jeweiligen Schritt einstellen. Zwischenwerte beim Umschalten mehrerer Bits sind möglich. Auf die nächste Anzeige **Online-Stromfluss · Scan #…** im **Projekteditor** warten und Plan sowie simulierten Sollausgang `Q0` vergleichen. Die Eingangsmaske `I` ist das 16-Bit-Wort von S5 (`I0` zählt 1, `I1` zählt 2 usw.; alle nicht genannten Bits aus).
3. Die Legende und die Texte `TRUE`/`FALSE` beachten, nicht nur die Farbe. Im KOP bezeichnen blau/dick und grau/dünn den Durchgang; der Text am Kontakt ist der Rohwert vor der Negation. Anklicken unterscheidet Auswahl von Stromfluss: Beim Öffner `Sperre` etwa kann der Rohwert `FALSE` sein, während der Kontakt je nach Einspeisung Durchgang hat oder nicht. Im FUP bedeutet blau/durchgezogen `TRUE`, grau/gestrichelt `FALSE`; der Abzweigpunkt und seine Leitungen zeigen das Signal des Quellblocks. Die Anzeige lässt sich auch bei ausgewählten Elementen lesen. Ein lokaler Wechsel des angezeigten KOP-Netzwerks erhält eine noch gültige Probe; er startet keinen Scan.
4. **STOP** wählen. Schon beim Klick, auch bei vorgemerktem STOP, wird der Plan neutral; der Simulator setzt bei Ausführung des STOP alle Sollausgänge auf 0. Für ein erneutes Monitoring ausdrücklich RUN starten. Ohne gültige Probe zeigt der Editor im verbundenen RUN **Kein aktueller Stromfluss**; neutral bedeutet nicht `FALSE`.

### Kontaktplan: Öffner mit und ohne Einspeisung

Beispiel: [`examples/kontaktplan.json`](../examples/kontaktplan.json). Der Netzwerkeingang links ist immer gespeist. In dieser Reihenfolge jeweils den nächsten passenden Scan beobachten:

| `I` | Eingänge an | `Sperre`: Rohwert | Vor / nach dem Öffner | Pfad und `Lampe` (`Q0`) |
| ---: | --- | --- | --- | --- |
| 0 | – | `FALSE` | `FALSE` / `FALSE` | `Start` unterbricht, `Sperre` ist nicht gespeist; Spule `FALSE`. |
| 3 | `Start`, `Freigabe` | `FALSE` | `TRUE` / `TRUE` | `Freigabe` speist den Sammelpunkt; der Öffner leitet bis zur Spule `TRUE`. |
| 5 | `Start`, `Hand` | `FALSE` | `TRUE` / `TRUE` | Statt `Freigabe` speist `Hand` den Sammelpunkt; Spule `TRUE`. |
| 13 | `Start`, `Hand`, `Sperre` | `TRUE` | `TRUE` / `FALSE` | Der linke Teil bleibt gespeist; erst der Öffner unterbricht, Spule `FALSE`. |

### Funktionsplan: Abzweig, NOT und OUT

Beispiel: [`examples/funktionsplan.json`](../examples/funktionsplan.json). `#1 Wahl` verzweigt zu `#4 NOT` und `#5 AND`; dessen weiterer Eingang ist `#2 Links`. `#4 NOT` speist `#6 AND` neben `#3 Rechts`. `#7 OR` verbindet die beiden AND-Ergebnisse und speist `#8 OUT`.

| `I` | Eingänge an | `#1` und beide Abzweigleitungen | `#4 NOT` | `#5 AND` / `#6 AND` | `#8 OUT` / `Q0` |
| ---: | --- | --- | --- | --- | --- |
| 2 | `Links` | `FALSE` | `TRUE` | `FALSE` / `FALSE` | `FALSE` / 0 |
| 3 | `Wahl`, `Links` | `TRUE` | `FALSE` | `TRUE` / `FALSE` | `TRUE` / 1 |
| 4 | `Rechts` | `FALSE` | `TRUE` | `FALSE` / `TRUE` | `TRUE` / 1 |
| 5 | `Wahl`, `Rechts` | `TRUE` | `FALSE` | `FALSE` / `FALSE` | `FALSE` / 0 |

## Zustands-API und Zeitbasis

Die optionale `observation` steht auf oberster Ebene von `Runtime.state()` und damit auch in `GET /api/state`. HTTP-POST-Antworten, die den Zustand liefern, können dieselbe Probe enthalten; sie bestätigen keine Anzeige im Browser. `run_epoch` kommt aus der HTTP-Hülle, nicht aus `Runtime.state()`. Die folgenden JSON-Objekte zeigen nur den Inhalt von `observation` für je einen Minimalgraphen:

```json
{"language":"KOP","scan_seq":1,"age_ms":0,"rungs":[{"sections":[{"branches":[[{"value":true,"flow":true},{"value":false,"flow":false}]],"flow":false}],"coil":false}]}
```

```json
{"language":"FUP","scan_seq":1,"age_ms":0,"nodes":[{"id":1,"value":true},{"id":2,"value":true}]}
```

- **KOP:** Netzwerke, Abschnitte, Zweige und Kontakte entsprechen genau Reihenfolge und Länge des Graphen. Jeder Kontakt enthält das gelesene Eingangsbit `value` vor Negation, auch hinter einer Unterbrechung. `flow` ist der Durchgang **nach** dem Kontakt: ankommende Versorgung UND Schaltbedingung (Schließer: `value`; Öffner: NICHT `value`). Der erste Abschnitt jedes Netzwerks ist gespeist. Alle Zweige eines Abschnitts beginnen mit seiner Einspeisung; ihr jeweiliges Ende ist der Durchgang hinter dem letzten Kontakt. Abschnitts-`flow` ist das ODER der Zweigenden am Sammelpunkt und speist den nächsten Abschnitt. `coil` ist der Durchgang des letzten Abschnitts.
- **FUP:** `nodes` enthält alle Blöcke einschließlich `OUT` in der ursprünglichen Reihenfolge des Graphen. `id` identifiziert den Block; `value` ist sein im gleichen Scan berechneter BOOL-Wert. Leitungen, Eingangspins und Abzweige übernehmen den Wert ihres Quellblocks aus der Probe.
- **Runtime:** E/A-Abbild und Probe werden gemeinsam nach erfolgreichem RUN-Scan übernommen. `scan_seq` ist pro Runtime strikt positiv und steigt bei jedem erfolgreichen RUN-Scan; der Browser darf Scans überspringen. GET und `set_input` lösen keinen Scan aus und ändern das zuletzt übernommene Ergebnis nicht. Ausgegebene Proben sind unabhängige Kopien. Vor dem ersten erfolgreichen RUN-Scan für den Plan, nach STOP, Scanfehler oder Projektersatz fehlt `observation`. Ändert sich während der Auswertung die STOP-Generation, wird das Ergebnis verworfen, auch wenn der Modus inzwischen wieder RUN ist.
- **Alter:** `age_ms` ist eine nichtnegative Ganzzahl in Millisekunden. `Runtime.state()` berechnet sie seit der Scanzeit mit derselben monotonen Nanosekunden-Zeitbasis (`monotonic_ns`, in Tests injizierbar über `clock_ns`) und rundet nach oben. Ein explizites `Runtime.scan(..., now_ns=...)` muss daher für das Probenalter dieselbe Zeitbasis wie `clock_ns` verwenden. Ist die Altersmessung nicht verfügbar, rückläufig oder fehlerhaft, fehlt die Probe, ohne Modus oder E/A-Zustand zu ändern. Für die Anzeige gibt es keinen zusätzlichen Uhrabruf im Scan.

## Statusaufnahme und STOP

`GET /api/state` ist eine Momentaufnahme. Der Simulator hält Projekt, aktuelles
Eingangsbild, letzte übernommene Ergebnisse und Probenalter unter derselben
Sperre fest. Die Projektion der Grafik, ST-Werte und Stationslisten sowie
die JSON-Kodierung laufen danach **ohne** diese Sperre. Ein regulärer
Folgetakt im selben Lauf mit gleichem Eingangswort darf die Antwort überholen.
Dabei bleiben z. B. Schrittnummer, Spulen, Scan-Nummer und gegebenenfalls
Alarmrevision beim aufgenommenen Stand. Der nächste GET sieht die Änderungen.
Das Probenalter gilt bei der Aufnahme; der Browser zählt die ganze Abfragedauer dazu.

Nach Kodierung und Vorbereitung der HTTP-Header prüft der Server nochmals
unter der Sperre. Bei [Taktausfall](../README.md#taktüberwachung-und-wiederanlauf)
liefert er **503**, eine überholte Kopie trotz frischer Folgetakte ergibt
ab 1.500 ms seit dem zur Kopie gehörenden Takt **409**. Bei Wechsel
des Projekts (auch identischem Neuladen), STOP (auch mit sofortigem RUN),
Moduswechsel, abweichendem Eingangsbild oder entwerteter Rezeptbestätigung
folgt **409** statt der vorbereiteten Antwort. Ein Darstellungsfehler
ergibt **503**. Beides liefert keine Prozesswerte oder Ereigniskennung.
Der Browser verwirft die Bestätigung und wartet auf eine neue Abfrage.
Anders als beim [historischen Trace](AUFZEICHNUNG.md) soll ein abgelöster
Lauf nicht als aktueller Stand angezeigt werden.

Die Prüfung und der anschließende Versand sind nicht atomar. Ein Wechsel
nach der Prüfung kann eine bereits ausgehende Antwort überholen. Der
Wortvergleich erkennt kein zwischenzeitliches Hin- und Zurückschalten.
POST-Antworten, der getrennte HMI-Dienst und der Live-Prüfstand haben
eigene Abläufe. Weder der Python-Interpreter noch andere Sperren oder
der Netzwerkweg haben eine garantierte Reaktionszeit. Siehe
[Messungen und Grenzen](RUST.md#statusabfrage-und-stop).

Optional kann der Simulator mit [`--rust-kop-flow`](RUST.md#kop-stromfluss-als-json)
die Liste `observation.rungs` ab 128 Kontakten in Rust kodieren. Bedienung,
Format, Alter und Prüfung bleiben gleich. Auch bei einer Änderung der
Eingänge zwischen zwei Scans zeigt der Stromfluss die **übernommene**
Probe, nicht eine neue Auswertung. Ein Encoderfehler verwirft den GET
(503), nicht den Scan. STOP benötigt diesen Encoder nicht.

## Wann der Browser eine Probe zeigt

- Nur ein frisches `GET /api/state` kann bestätigen: sichtbare Seite, erreichbarer Simulator, `RUN` mit `run_epoch` und ohne Scanfehler, exakt übereinstimmender Serverstand, bestätigter Basisstand und Entwurf. Kein Import, Schreibauftrag, offener Operand, ungespeicherte Änderung oder Projektkonflikt. Der Browser prüft Struktur und Konsistenz gegen den Graphen und das tatsächliche **Sollausgangsabbild** der Antwort, nicht gegen deren möglicherweise neuere Eingangswörter. Dargestellt werden nur die bestätigten Probenwerte.
- Die Frist endet bei **GET-Start + 1500 ms − `age_ms`** auf der monotonen Browseruhr. Netzwerk- und Verarbeitungszeit zählen ab GET-Start mit. Innerhalb derselben `run_epoch` gilt für jede beobachtete `scan_seq` die früheste ermittelte Frist. Eine niedrigere Sequenz als die höchste bereits beobachtete bleibt unsichtbar. Widersprechen sich die Daten derselben Sequenz, bleibt diese gesperrt, auch wenn eine der widersprüchlichen Proben später unverändert wiederholt wird. Unterschiedliches `age_ms` allein ist kein Widerspruch. Das gilt auch für GETs, die wegen Tabwechsel, Offline-Ereignis oder Kontextwechsel nicht zur Anzeige berechtigen: Sie können die Anzeige nicht freigeben, zählen aber für Frist, Sequenzuntergrenze und Widersprüche. Eine neue gültige Sequenz kann wieder angezeigt werden.
- Fristablauf, eine rückläufige oder fehlerhafte Browseruhr, ein Offline-Ereignis, STOP-Klick bzw. -Vormerkung, Scanfehler oder Projekt- bzw. Entwurfsabweichung neutralisieren die Anzeige. Nach Entwurfsänderung und Rückkehr, Verlassen bzw. Ausblenden der Seite oder einem Schreibauftrag zählt zur Bestätigung nur ein danach begonnener GET. Auch nach einem Browser-Offline-Ereignis genügt ein neuer erfolgreicher lokaler GET unter den übrigen Bedingungen. Beim ersten Laden darf der erste GET bereits bestätigen. Danach ist ein Folge-GET nötig, wenn die Antwort einen externen Projektersatz (auch mit identischem Inhalt) oder einen neuen Basisstand meldet oder ihre `run_epoch` von der bei GET-Start bekannten abweicht. Ein POST allein färbt den Plan nie.
- Ohne gültige Probe verschwinden BOOL-Werte, Stromflussfarben und probenspezifische ARIA-Beschriftungen. Auch wenn der Editor nach Fristablauf neu zeichnet, bevor die zeitgesteuerte Neutralisierung ausgeführt wurde, erscheinen diese Informationen nicht erneut. Fokus und Auswahl sind davon unabhängig. Eine ungültige Probe darf die Bedienung, insbesondere STOP, nicht sperren.

Der Browser führt kein Archiv. Für die Plausibilitätskontrolle hält er jeweils nur eine aktuelle vollständige Probe vor. Höchstens 32 frühere `run_epoch`-Kennungen bleiben als begrenzter Schutz vor verspäteten Antworten aus früheren Läufen im Speicher. Das ist weder ein dauerhafter Verlauf noch ein manipulationssicherer Schutz und ändert weder das Projekt noch den Server. `observation` ist weder Teil von `expected`, Projektdatei, Export oder Persistenz noch ein DP- oder Prüfstandssignal. Es gibt keine neue Netzwerkroute. ST-E/A-Anzeige und SFC-Folgeschrittstatus bleiben getrennt. Das Monitoring ist **kein vollständiges oder persistentes Recording**: Polling kann kurze Pulse und ganze Scans überspringen.

## Reproduzierbare Browser-Prüfung

Für eine kontrollierte Firefox-Prüfung die Zustände pro Beispiel aus echten `Runtime.scan`-Aufrufen mit steuerbarer `clock_ns` gewinnen und als Mock-Antwort von `/api/state` mit stabiler HTTP-`run_epoch` für denselben Lauf einsetzen. So sind die beiden Referenzfolgen im echten Editor prüfbar, ohne reale Geräte einzubinden. Zuerst pro Beispiel ohne Eingriff im Editor Scan-Nr., Legende und die Referenzwerte prüfen. Dann im selben Lauf ein Eingangsbit ohne neuen Scan ändern: Bei einem bestätigenden GET innerhalb der Frist bleiben die angezeigten Werte die der ursprünglichen Probe, auch wenn der E/A-Monitor bereits das neue Wort zeigt.

Für beide Editoren zusätzlich prüfen:

1. Der erste GET beim Laden darf unter den übrigen Bedingungen sofort bestätigen. Danach einen externen Projektersatz mit identischem Inhalt melden. Separat einen GET mit einer anderen `run_epoch` als bei GET-Start beantworten. In beiden Fällen bleibt die Anzeige zunächst neutral; erst ein danach begonnener erfolgreicher Folge-GET darf bestätigen.
2. Einen GET bei Browserzeit `0 ms` starten, vor der Antwort die Anzeigeberechtigung entziehen (z. B. Tab ausblenden) und mit `age_ms=400` antworten: Der Plan bleibt neutral, die Frist ist `1100 ms`. Nach Rückkehr bei `750 ms` einen berechtigten GET starten und für dieselbe Sequenz `age_ms=750` liefern. Die Probe darf nur vor `1100 ms` erscheinen, nicht bis zur späteren Frist von `1500 ms`. Auch eine Wiederholung mit kleinerem `age_ms` verlängert die früheste Frist nicht.
3. In derselben `run_epoch` einen Anzeige-unberechtigten GET mit `scan_seq=11` beantworten und danach sichtbar `scan_seq=10` liefern: Die Anzeige bleibt neutral. Getrennt davon für dieselbe Sequenz zwei widersprüchliche Proben liefern, eine davon über einen Anzeige-unberechtigten GET. Danach eine der beiden Proben unverändert und innerhalb der Frist wiederholen: Sie bleibt gesperrt. Eine neuere gültige Sequenz muss wieder angezeigt werden können.
4. Eine gültige Probe zeigen, dann die Browseruhr zurückspringen oder fehlschlagen lassen: neutral erwarten. Separat die Frist ablaufen lassen und per Auswahl oder KOP-Netzwerkwechsel lokal neu zeichnen, noch bevor die zeitgesteuerte Neutralisierung ausgeführt wurde: keine alten BOOL-Werte, Stromflussfarben oder ARIA-Beschriftungen. Auswahl muss getrennt erkennbar bleiben.
5. STOP (auch vorgemerkt), Scanfehler und Projektkonflikt jeweils aus einer sichtbaren Probe heraus prüfen: keine veralteten Werte oder ARIA-Beschriftungen. Export vor und nach dem Monitoring vergleichen: Der Projektgraph bleibt unverändert.

Dies sind Prüfschritte, kein Testprotokoll.
