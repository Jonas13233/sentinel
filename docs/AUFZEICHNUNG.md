# Signalaufzeichnung · Nur Simulator

Die **Signalaufzeichnung** zeigt eine historische Momentaufnahme der vom Simulator übernommenen Ein- und Sollausgänge. Sie ist vom E/A-Monitor und vom Online-Stromfluss im Projekteditor getrennt. `Q` ist ein berechneter Sollwert, keine Rückmeldung eines Aktors. Es werden keine Sensoren, PROFIBUS-DP-Stationen oder Prüfstandssignale erfasst; die Aufzeichnung ist kein Hardware- oder Echtzeitnachweis.

## Bedienen und Werte ablesen

1. Im Simulator im Navigationsmenü **Signalaufzeichnung** öffnen. Unter **Bestätigte Simulatorstation** eine Station aus dem zuletzt bestätigten Serverzustand wählen. Änderungen am Editorentwurf ändern diese Liste nicht.
2. Unter **BOOL-Kanäle wählen** einen bis acht Kanäle aus `I0`–`I15` und `Q0`–`Q15` auswählen. Voreingestellt sind `I0` und `Q0`. **Aufzeichnung abrufen** klicken. Nur dieser Klick sendet die Abfrage. Kanalwahl, Tickauswahl und Zoom arbeiten lokal; die Ansicht aktualisiert sich nicht von selbst und speichert nichts am Server.
3. Die Übersicht nennt den enthaltenen Tickbereich, die Zahl der Fehl-Ticks darin und getrennt davon `discarded`, die Zahl der seit Ringbeginn überschriebenen Einträge. Die Kanäle stehen links am Diagramm, jeweils mit Pegel `0` oder `1`. Die Achse verwendet echte relative Zeitabstände; der Fensterausschnitt nennt seinen Bezugspunkt und die Einheit. Bei Bedarf im Diagramm horizontal scrollen oder unter **Zeitfenster um den gewählten Tick** beispielsweise **Bis zu 8 Ticks** wählen.
4. Für exakte Werte im Feld **Tick** per Tastatur oder Tipp eine Sequenznummer wählen. Darunter stehen Modus, STOP-Generation, relative Zeit in µs und die ausgewählten Bitwerte. Bei einem gültigen Tick zeigt der Infotext zusätzlich beide 16-Bit-Wörter als vierstellige Hexwerte entsprechend den Messdaten, zum Beispiel `Eingangswort 0x8001 · Sollausgangswort 0x8001`. Bei `ERROR` wird keines der beiden Wörter angezeigt. Ein Klick oder Tipp ins Diagramm wählt den nächstgelegenen Tick mit bekannter Zeit. Für Ticks mit identischer Zeit und für Fehl-Ticks das Auswahlfeld verwenden. `—` bedeutet unbekannt, nicht `0`.

Stufen verbinden nur benachbarte Messwerte im selben Modus und in derselben STOP-Generation; zwischen den Ticks wurde nichts gemessen. Gestrichelte Markierungen zeigen Segmentwechsel. Ein `STOP`→`RUN` zwischen zwei Ticks trennt über die STOP-Generation auch zwei `RUN`-Proben. Orange Schraffur zwischen gültigen Nachbarproben begrenzt eine Fehlerlücke, verrät aber weder die Zeit noch den Pegel des Fehl-Ticks. Fehler ohne gültige Randprobe werden als Fehl-Ticks am Fensterrand oder in der Tickauswahl sichtbar. Blaue Balken und eckige Pegelmarker kennzeichnen Ticks mit identischer Messzeit in µs statt übereinander gezeichneter Stufen. Ticks mit unterschiedlichen Messzeiten bleiben auch dann an ihrer jeweiligen Position auf der Zeitachse, wenn sie eng benachbart sind. Für die genaue Zuordnung enger zoomen oder die Ticks einzeln anwählen. Fallen mehrere Ticks auf denselben Zeitpunkt, sind ihre einzelnen Werte über **Tick** ablesbar.

## Zyklusstatistik im angezeigten Zeitfenster

Vor dem Diagramm zeigt die Zyklusstatistik den dargestellten Tickbereich und, sofern gültige Intervalle vorliegen, die Zahl der ausgewerteten RUN-Startabstände. Bei leerem Ring steht dort **Tickbereich: keine Ticks im Ring.** Beim Zoomen oder Verschieben des Fensters über die Tickauswahl wird sie lokal neu berechnet, ohne weiteren Abruf. Ausgewertet werden die Originalproben, nicht die gezeichneten Punkte: Beide Ticks müssen im Fenster liegen, direkt aufeinanderfolgende Sequenznummern haben, im Modus `RUN` sein und dieselbe STOP-Generation haben. `ERROR`, `STOP`, Generationswechsel, verworfene Einträge und Fensterränder werden nicht überbrückt.

Ein Startabstand ist die Differenz der gespeicherten `t_us`-Werte (Auflösung 1 µs). Zwei gleiche Zeitwerte ergeben einen gültigen Abstand von 0 µs. Minimum, arithmetisches Mittel und Maximum werden ohne Vorabrundung berechnet und erst für die Anzeige in Millisekunden mit deutschem Dezimalkomma und bis zu drei Nachkommastellen formatiert. Gibt es kein gültiges Intervall, auch bei leerem Ring, steht dort **Keine auswertbaren RUN-Startabstände**.

Die hervorgehobene Zahl der **Überschreitungen über 100 ms** zählt nur Abstände strikt größer als 100 000 µs. Das ist eine rein informative Diagnosegrenze, weder Watchdog noch harte Frist; sie wirkt sich nicht auf den Betrieb aus. Gemessen wird die Zeit zwischen zwei Scanstarts, nicht die Ausführungsdauer `cycle_ms` und nicht die nominelle Wartezeit von etwa 50 ms. Die Statistik gehört ausschließlich zur dargestellten Simulatoraufnahme und ist von der Live-Statistik getrennt.

Bei einem ungültigen Abruf bleibt die Statistik bei der weiterhin gezeigten Historie; neue und alte Proben werden nicht vermischt. Wird die Aufnahme bei einem Stations- oder erkannten Projektwechsel ausgeblendet, wird auch ihre Statistik zurückgesetzt. Recorderwarnungen bleiben sichtbar.

## Speicher, Zeit und Projektgrenzen

- Der gemeinsame Ring hält pro geladener Runtime die letzten **512 Ticks**, bis zur Füllung entsprechend weniger. Er läuft serverseitig im RAM auch ohne offenen Browser und zeichnet an jedem tatsächlichen Simulator-Tick alle konfigurierten Stationen auf (maximal 125), nicht nur die gerade ausgewählten Kanäle. Der Abruf liefert davon genau eine Station. Weder `GET` noch `POST /api/input` lösen einen Tick aus; ein direktes `Runtime.scan()` zeichnet ebenfalls nicht auf. Es gibt keinen separaten Aufzeichnungstakt.
- Ein erfolgreicher Tick übernimmt die vollständigen 16-Bit-Eingangs- und Sollausgangswörter aus genau diesem Scan, nicht aus einem späteren Zustandsabruf. In `STOP` werden Eingänge übernommen und alle Sollausgänge sind null. Auch nach einem Scanfehler sind erfolgreiche Folgeticks in `STOP` normale `STOP`-Proben, selbst wenn die Scanfehlermeldung noch sichtbar ist.
- `t_us` ist die monotone Zeit **am Scanbeginn**, bezogen auf die erste gültige Ringzeit und ganzzahlig auf µs abgerundet. Solange nichts überschrieben wurde (`discarded = 0`), hat der erste gültige Tick zwingend `t_us = 0`, auch nach führenden `ERROR`-Einträgen. Die Zeit bleibt auch nach Ringüberlauf auf denselben Ursprung bezogen. Gleiche Werte sind möglich. `t_us` ist weder Kalenderzeit noch die Ausführungsdauer `cycle_ms`. Die etwa 50 ms Wartezeit des Hintergrundthreads ist **kein** gemessener Abstand und wird nicht in die Aufzeichnung eingesetzt.
- Ein fehlgeschlagener Tick belegt eine Sequenz als `ERROR`, ohne Zeit oder E/A-Werte. Läuft die rohe Uhr aus Sicht des Rings rückwärts (auch über STOP hinweg) oder ist die relative Zeit nicht als sichere Ganzzahl darstellbar, wird die Probe ebenfalls zur Fehlerlücke. Diese Prüfung der Aufzeichnung erzwingt keinen Runtime-STOP.
- STOP und RUN behalten denselben Ring. Ein erfolgreich übernommener Projektersatz beginnt einen neuen Ring mit neuer `project_id` und Sequenz ab 1, auch bei identischem Projektinhalt. Eine fehlgeschlagene Übernahme lässt den alten Ring unberührt. Prozessneustart und Runtime-Ersatz verlieren die alte Aufzeichnung; der Ring ist weder Teil des Projekts noch eines Exports oder RETAIN-Checkpoints. Live/DP und Projektformat bleiben unverändert.

Ein interner Recorderfehler darf keine scheinbar durchgehende Messung erzeugen. Ist der Tick noch nicht im Ring gebucht, trägt der Server genau eine `ERROR`-Lücke ohne Zeit und Werte nach. Ist der Tick bereits gebucht, bleibt dieser Eintrag unverändert und wird nicht doppelt gezählt. Lässt sich nicht sicher feststellen, was gebucht wurde, bleibt der Ring bis zum nächsten erfolgreichen Projektersatz nicht abrufbar. Die normale Simulator-Runtime und STOP bleiben davon unberührt.

Bei Stationswechsel oder erkanntem Projektwechsel wird ein offener Abruf abgebrochen und die vorangegangene Anzeige ausgeblendet. Ein Wechsel der `run_epoch` zwischen zwei gültigen Serverstatusmeldungen bricht für sich genommen nur einen noch offenen Abruf ab. Das schützt auch bei einem inhaltsgleichen Projektersatz in einem anderen Fenster. Eine bereits geladene Aufnahme bleibt dabei als Historie lesbar; ein normales STOP belegt keinen Projektwechsel. Liefert ein späterer manueller Abruf eine neue `project_id`, ersetzt die neue Aufnahme die alte; Aufnahmen werden nicht zusammengefügt.

Auch Verbindungsverlust bricht einen offenen Abruf ab. Eine bereits angezeigte Aufnahme bleibt als Historie lesbar, der Abruf ist bis zu einem bestätigten Simulatorstand gesperrt. Abbrüche werden gemeldet, nicht automatisch wiederholt; verspätete Antworten werden nicht angezeigt. HTTP-Fehler, ungültige oder widersprüchliche Daten und die eigene Abruffrist von **5 s** werden im Abschnitt gemeldet, ohne eine vorhandene Aufnahme zu überschreiben oder STOP zu sperren. Einen internen Recorderfehler weist der Abschnitt ausdrücklich aus, auch in der historischen Ansicht und ohne technische Fehlerdetails. Meldet der Server HTTP `503`, kennzeichnet die Ansicht die Aufzeichnung als wegen eines Recorderfehlers nicht verfügbar. Gewöhnliche `ERROR`-Einträge bei Scanfehlern oder Messlücken lösen für sich genommen keinen Recorderfehler-Hinweis aus.

Auch beim Verlassen der Seite (`pagehide`) bricht der Browser einen offenen
Abruf ab. Nach der Rückkehr aus dem Zurück-/Vorwärts-Cache (`pageshow`)
oder einem **Offline-Ereignis** bleibt **Aufzeichnung abrufen**
gesperrt, bis ein danach gestarteter GET auf `/api/state` einen gültigen
Stand liefert. Eine ältere Statusantwort darf die Historie bei einem
erkannten Projektwechsel verwerfen, aber den Abruf nicht freigeben.
Auch die Online-Meldung des Browsers und ein bestätigtes STOP ersetzen
diesen GET nicht. Es gibt keinen automatischen Trace-Abruf.

Erkennt die [Taktüberwachung](../README.md#taktüberwachung-und-wiederanlauf)
erst am Ende eines Ticks eine Überschreitung, ersetzt der Server die
noch nicht veröffentlichte Probe unter derselben Sperre durch `ERROR`.
Die Sequenz bleibt erhalten; ein verworfener erster Messpunkt legt den
Zeitursprung nicht fest. Für gänzlich ausgebliebene Ticks werden keine
Proben erfunden. Die Wiederkehr beginnt mit einem STOP-Tick.

## Lese-API

`GET /api/trace?address=5` verlangt genau einen Parameter `address` mit kanonischer Dezimalzahl (`0` oder ohne führende Null), im Bereich `0` bis `125`, außer `2`, und als Station konfiguriert. Fehlanfragen zur Adresse erhalten HTTP `400`, etwa `address=05`, eine doppelte Angabe oder eine nicht konfigurierte Station. Der Server erstellt unter seinem Lock eine unabhängige Momentaufnahme; die JSON-Kodierung und das Senden erfolgen außerhalb des Locks. `/api/state` wird nicht um Verlaufsdaten erweitert.

```json
{
  "version": 1,
  "project_id": "0123456789abcdef0123456789abcdef",
  "address": 5,
  "capacity": 512,
  "discarded": 0,
  "samples": [
    {"seq": 1, "t_us": 0, "mode": "STOP", "stop_generation": 0, "inputs": 0, "outputs": 0},
    {"seq": 2, "t_us": 51042, "mode": "RUN", "stop_generation": 0, "inputs": 1, "outputs": 1},
    {"seq": 3, "t_us": null, "mode": "ERROR", "stop_generation": 1, "inputs": null, "outputs": null}
  ]
}
```

`project_id` hat 32 kleingeschriebene Hexzeichen und identifiziert die geladene Runtime, nicht deren Projektinhalt oder `run_epoch`. `seq` zählt lückenlos einschließlich Fehlern; der erste enthaltene Tick hat `seq = discarded + 1`. Bei `discarded > 0` enthält `samples` genau 512 Einträge. Ein neuer Ring kann leer sein. `stop_generation` fällt nicht und bezieht sich ebenso wie `mode` auf den Zustand nach dem Tick (`ERROR` kennzeichnet die unbrauchbare Probe). `inputs` und `outputs` liegen bei gültigen Proben zwischen `0` und `65535`; Bit 0 ist `I0` bzw. `Q0`. Bei `ERROR` sind `t_us`, `inputs` und `outputs` immer `null`.

Die normale erfolgreiche Antwort enthält genau die gezeigten Felder. Solange für die Runtime ein interner Recorderfehler vermerkt ist, enthält eine weiterhin abrufbare Antwort zusätzlich das oberste Feld `"recorder_error": true`. Nur der JSON-Wert `true` ist zulässig; ohne internen Recorderfehler fehlt das Feld. Ist der Buchungsstand nicht sicher, liefert der Server stattdessen HTTP `503`, bis ein erfolgreicher Projektersatz einen neuen Ring startet.

Für dieselbe `project_id` darf eine Antwort mit gleichem oder neuerem letzten `seq` bei vergleichbaren Zeitwerten und STOP-Generationen nicht hinter eine zuvor angenommene Aufnahme zurückfallen. Das gilt auch bei nicht überlappenden Tickfenstern und nach einem Stationswechsel, soweit Zeit und Generation vergleichbar sind. Widersprechen sich die Werte überlappender Ticks derselben Station, wird die neue Antwort abgelehnt.

### Aufbereitung und STOP

Unter der gemeinsamen Sperre hält der Simulator nur die unveränderlichen
Ringeinträge, den zugehörigen Warnzustand und die Projektkennung fest.
Das Auswählen der Stationswerte und der Aufbau der JSON-Zeilen blockieren
die Sperre nicht. Ticks, STOP und Projektwechsel dürfen weiterlaufen.
Eine begonnene Antwort bleibt die historische Aufnahme des damaligen
Projekts, auch wenn der Ring inzwischen überschrieben wurde.

Mit `python3 server.py --rust-trace` kann der Simulator die JSON-Antwort
in Rust bilden. Dieser Start öffnet wie üblich den HTTP-Listener.
Die Option ist standardmäßig aus und unabhängig von `--rust-scan`.
Bedienung, V1-Format, Aufzeichnungstakt und Berechtigungen bleiben gleich.
Fehlt der angeforderte Codec, startet der Server nicht. Ein Fehler bei
der Aufbereitung ergibt HTTP 503 ohne automatische Wiederholung und
ohne den intakten Ring zu löschen oder dauerhaft zu sperren. Der Browser
behält die letzte gültige Aufnahme. [Bau, Offline-Prüfung und Messwerte](RUST.md#signalaufzeichnung-als-json).

## Reproduzierbare Referenzfolge

Für einen groben Bediencheck im Simulator das [ST-Beispiel](../README.md#ein-st-programm-ausprobieren) speichern, in RUN `S5.I0` umschalten und im Abschnitt **Signalaufzeichnung** Station 5 abrufen. `Q0` folgt `I0` in den zugehörigen RUN-Ticks. Danach STOP wählen und erneut abrufen: `Q0` bleibt in STOP-Ticks `0`, auch bei gesetztem `I0`. Zwei schnelle Browserklicks erzeugen **keinen** reproduzierbaren Einzel-Scan-Impuls; beide Änderungen können im selben Tickfenster liegen.

Für einen gezielten Einzel-Scan-Impuls und eine Fehlerlücke im Projektverzeichnis diese Folge mit injizierter Uhr erzeugen. Sie startet keinen Server, verwendet kein Netzwerk und keine Geräte und schreibt keine Projektdatei:

```sh
python3 -B - <<'PY'
import json
from runtime import Runtime
from sentinel.monitoring.trace_store import TraceStore

origin = 8_500_000_123
stamps = iter([0, 50_123_456, 60_001_999, 121_544_800, 121_545_001,
               None, 300_002_000, 300_002_500] + [351_000_000] * 505)

def clock():
    offset = next(stamps)
    if offset is None:
        raise OSError("synthetischer Uhrfehler")
    return origin + offset

rt = Runtime((5,), clock_ns=clock)
rt.set_program("S5.Q0 := S5.I0;")
ring = TraceStore((5,))

def tick():
    rt.tick(record=ring.record)

tick()                           # 1: STOP
rt.set_mode("RUN")
tick()                           # 2: RUN, Eingang aus
rt.set_input(5, 0, True)
tick()                           # 3: genau ein Tick mit Eingang an
rt.set_input(5, 0, False)
tick()                           # 4: RUN, Eingang aus
rt.set_mode("STOP")
rt.set_mode("RUN")                # Kein Tick zwischen den Moduswechseln
rt.set_input(5, 0, True)
tick()                           # 5: neuer RUN-Abschnitt
for _ in range(3):
    tick()                       # 6: Fehler, 7 und 8: STOP trotz Fehlermeldung
print(json.dumps(ring.snapshot(5), indent=2))

for _ in range(505):
    tick()
snapshot = ring.snapshot(5)
print("verworfen / Anzahl / erste / letzte Sequenz:", snapshot["discarded"],
      len(snapshot["samples"]), snapshot["samples"][0]["seq"], snapshot["samples"][-1]["seq"])
PY
```

Erwartete Ablesung für `I0` und `Q0`:

| Tick | `t_us` | Modus | STOP-Generation | `I0` | `Q0` |
| ---: | ---: | :--- | ---: | ---: | ---: |
| 1 | 0 | STOP | 0 | 0 | 0 |
| 2 | 50 123 | RUN | 0 | 0 | 0 |
| 3 | 60 001 | RUN | 0 | 1 | 1 |
| 4 | 121 544 | RUN | 0 | 0 | 0 |
| 5 | 121 545 | RUN | 1 | 1 | 1 |
| 6 | – | ERROR | 2 | – | – |
| 7 | 300 002 | STOP | 2 | 1 | 0 |
| 8 | 300 002 | STOP | 2 | 1 | 0 |

Im vollständigen Fenster (Ticks 1–8) zählen nur 2→3 und 3→4. Die Differenzen sind `60 001 − 50 123 = 9 878 µs` und `121 544 − 60 001 = 61 543 µs`; ihr Mittel ist `35 710,5 µs`. Angezeigt werden zwei Intervalle mit Minimum **9,878 ms**, Mittel **35,711 ms**, Maximum **61,543 ms** und keiner Überschreitung. 4→5 zählt trotz zweier RUN-Ticks wegen der geänderten STOP-Generation nicht.

Eine zweite Referenz sind fünf aufeinanderfolgende RUN-Ticks derselben STOP-Generation mit `t_us` von `0`, `0`, `50 000`, `150 000` und `270 000`. Die vier Abstände sind **0 / 50 / 100 / 120 ms**; Minimum, Mittel und Maximum sind **0 / 67,5 / 120 ms**, mit **einer** Überschreitung. Separater Grenzcheck: Ein einzelnes Intervall von `100 001 µs` zählt als Überschreitung, eines von exakt `100 000 µs` nicht.

Das letzte Zahlentupel ist `1 512 2 513`: Nur Tick 1 wurde überschrieben. Tick 6 bleibt als Fehlerlücke erhalten, und die Zeitachse wird nicht auf Tick 2 umgestellt.

Für eine kontrollierte Browser-Prüfung bei bestätigter Station 5 das ausgegebene JSON als lokale Mock-Antwort auf den manuellen Trace-GET einsetzen. Tick 3 muss bei `I0` und `Q0` den Einzel-Scan-Impuls zeigen; zwischen 4 und 5 darf keine fortlaufende Stufe liegen. Bei Tick 6 müssen Zeit und Werte fehlen, bei 7 und 8 muss dieselbe Zeit einzeln anwählbar sein. Danach dieselbe Ansicht mit HTTP-Fehler, falscher Antwortadresse oder einer Antwort nach Fristablauf prüfen: Die bestehende Aufnahme bleibt erhalten. Einen offenen Abruf vor einem Stations- oder bestätigten Projektwechsel starten und erst danach beantworten: Die alte Antwort darf nicht mehr erscheinen. Anschließend einen Abruf mit neuer `project_id` für dieselbe Station liefern: Nur die neue Aufnahme darf sichtbar sein.

Für die serverseitigen Fälle enthält [`tests/monitoring/test_trace.py`](../tests/monitoring/test_trace.py) Offline-Regressionen, unter anderem für 125 Stationen und exakten Ringüberlauf, strikt adressierte GETs sowie erfolgreichen inhaltsgleichen und fehlgeschlagenen Projektersatz. Referenzfolge und Browser-Prüfschritte sind Sollverhalten, kein Testprotokoll.
