# Simulator-Fehlerhistorie

Die Fehlerhistorie zeigt, was der **Server im Simulator** beobachtet hat. Sie
wird weder aus dem Browserpolling oder der aktuellen Diagnose noch aus der
[Signalaufzeichnung](AUFZEICHNUNG.md) rekonstruiert. Sie ist kein Live-Status
und kein dauerhaftes Fehlerprotokoll.

## Bedienung im Simulator

1. Im Projektbaum **Fehlerhistorie** öffnen. Nach bestätigter Verbindung
   **Historie abrufen** klicken. Nur dieser Knopf fragt die Historie ab;
   der normale Statusabruf aktualisiert diese Liste nicht.
2. Die neueste Zeile steht oben. Jede Zeile zeigt Ereignisnummer, UTC-Datum
   und -Uhrzeit mit Millisekunden (oder **Zeit unbekannt**), Ereignisart,
   Modus und Meldung. Die Arten **Scanfehler**, **Moduswechsel** und
   **Wiederkehr** sind beschriftet. Der Status über der Liste nennt die
   Anzahl der Einträge und die Zahl der durch Ringüberlauf verworfenen
   Ereignisse. Eine leere Momentaufnahme bedeutet: Für diesen Ring waren
   zum Abrufzeitpunkt noch keine Ereignisse erfasst.
3. Nach weiteren Simulatorzyklen erneut **Historie abrufen** klicken. Der
   Abruf startet keinen Zyklus und ändert weder Eingänge, Projekt noch
   RUN/STOP. Die Historie hat keinen Lösch- oder Exportknopf.

Bei Offline-Meldung oder Abruffehler bleibt eine bereits sichtbare Liste als
**bisherige historische Momentaufnahme** gekennzeichnet. Bestätigt der Server
mit dem Zustand eine andere Historien-ID, leert der Browser die Anzeige und
verwirft einen laufenden Abruf. Das gilt auch bei einem Projektersatz mit
identischem Inhalt. Ein lokaler Entwurf ist kein bestätigtes Serverprojekt.
Der Browser merkt sich bis zu 32 abgelöste IDs, aber keine zugehörigen
Ereignisse. Taucht eine noch gemerkte ID erneut auf (`A → B → A`), wird ihre
Historie nicht wieder angezeigt.

Ein bestätigter STOP mit derselben Historien-ID erhält die Historie. Wechselt
dabei die Betriebsepoche, wird ein offener Abruf trotzdem abgebrochen. Auch
beim Offline-Wechsel, beim Verlassen der Seite oder nach fünf Sekunden wird
ein offener Abruf abgebrochen; verspätete Antworten werden nicht übernommen.
Nach einer Offline-Meldung oder der Rückkehr zur Seite bleibt **Historie abrufen**
gesperrt, bis ein danach gestarteter GET auf `/api/state` einen gültigen Stand
bestätigt. Eine STOP-Antwort ersetzt diesen GET nicht. Die Liste wird nicht
automatisch neu geladen.
Bei derselben Historien-ID lehnt der Browser einen Rückschritt oder
widersprüchliche Einträge im überlappenden Sequenzbereich ab.

## Was als Ereignis zählt

| Art (`kind`) | Modus (`mode`) | Wann der Server bucht |
| --- | --- | --- |
| `RUN` | `RUN` | Ein erfolgreicher RUN-Befehl wechselt tatsächlich von STOP nach RUN. |
| `STOP` | `STOP` | Ein erfolgreicher STOP-Befehl wechselt tatsächlich von RUN nach STOP. Stoppt ein Scanfehler einen RUN-Zyklus, folgt auf `SCAN_ERROR` ein zusätzliches `STOP` mit „durch Scanfehler“. |
| `SCAN_ERROR` | `STOP` | Ein Simulator-Tick schlägt fehl. Das gilt auch, wenn der Simulator vorher schon in STOP war. Unmittelbar folgende identische, sicher klassifizierte STOP-Fehler können zusammengefasst werden. |
| `RECOVERED` | `RUN` | Der erste tatsächlich erfolgreiche RUN-Tick nach einem oder mehreren Scanfehlern. Er wird genau einmal nach der Störung gebucht. |

Doppelte RUN-/STOP-Befehle, abgewiesene Befehle und GET-Abrufe sind selbst
keine Ereignisse. Wird dabei oder unabhängig vom Browser ein
[Taktausfall](../README.md#taktüberwachung-und-wiederanlauf) erkannt, zählt
dieser als `SCAN_ERROR` mit „Zyklusüberwachung: Simulatortakt ausgefallen.“
und in RUN zusätzlich als STOP. Das ist von einer ungültigen Scanzeit
zu unterscheiden. Eine stehen gebliebene aktuelle Diagnose nach einem anschließend
fehlerfreien STOP-Tick zählt nicht als neuer Fehler. RUN kann diese Diagnose
löschen, ist aber keine Wiederkehr. Auch nach RUN und anschließendem STOP
ohne erfolgreichen RUN-Tick bleibt die Wiederkehr ausstehend. Scheitert der
nächste RUN-Tick erneut, zählt er als neuer Scanfehler, selbst bei derselben
Ursache. Der Simulator startet nach einem Fehler nicht selbst wieder.

Die Historie verwendet kurze, feste Meldungen. Eine konkrete Ursache wie
ungültige oder rückläufige Scanzeit, ungültiges Eingangsabbild oder ungültiger
Modus wird nur genannt, wenn die entsprechende Prüfung des Simulators
fehlgeschlagen ist. Ein gleichlautender Text aus einer anderen Fehlerquelle
reicht dafür nicht. Unbekannte Ursachen bleiben allgemein: Rohdiagnosen,
Programminhalte, Pfade und Ausnahmetexte gelangen nicht in die Historie.
Die aktuelle Laufzeitdiagnose bleibt unverändert.

Eine defekte [Signalaufzeichnung](AUFZEICHNUNG.md) ist kein Scanfehler: Ihr
Abruf liefert HTTP `503`, aber der Simulator führt weiterhin genau einen Tick
pro Zyklus aus und erfasst weiterhin Ereignisse. Die Historie enthält keine
Meldungen von PROFIBUS-DP oder vom [Hardware-Prüfstand (Live)](LIVE.md).
Ein Fehler im Ereignisring oder in der Anzeige ändert weder die
Scanverarbeitung noch das RUN-/STOP-Verhalten.

## RAM-Ring, UTC und API

Der Simulator beginnt in STOP mit einem leeren Ring. Der Ring hält höchstens
128 Ereignisse für die installierte Laufzeit. Jedes weitere Ereignis
überschreibt den ältesten Eintrag und erhöht `discarded`. Jeder erfolgreiche
Projektersatz installiert einen neuen leeren Ring mit neuer `project_id`,
auch beim Speichern identischer Projektinhalte. Eine fehlgeschlagene Übernahme
ersetzt den bisherigen Ring nicht. Der Ring wird nicht in der Projektdatei
oder in einem Checkpoint gespeichert und überlebt keinen Serverneustart.

`seq` beginnt je Ring bei 1 und steigt lückenlos pro gebuchtem Ereignis. Auch
bei gleicher oder rückläufiger UTC-Zeit bestimmt allein `seq` die Reihenfolge.
Die separate Ereignisuhr wird pro Buchung abgefragt, nicht pro Tick und nicht
beim Abruf. `utc_ms` ist serverseitige UTC-Unixzeit in ganzen Millisekunden
(`0` bis `253402300799999`); bei fehlerhafter oder ungültiger Uhr liefert der
Server `null` statt eines Ersatzzeitpunkts. Diese Uhr ist nicht die monotone
Scanzeit.

`GET /api/state` und erfolgreiche POST-Antworten, die einen Simulatorzustand
zurückgeben, liefern zusätzlich den Response-Header
`X-Sentinel-Event-Project`. Sein Wert ist die zum zurückgegebenen Zustand
gehörende 32-stellige kleingeschriebene Hex-ID der Ereignishistorie. Andere
Antworten erhalten diesen Header nicht. Das JSON-Schema von `/api/state`
bleibt unverändert, ebenso die Struktur der Projekt- und Laufzeitdaten
und von `expected`. Der Statusabruf liefert keine Momentaufnahme der Historie.

`GET /api/events` verwendet die bestehende Simulator-Zugriffskontrolle
(`local()`). Der Abruf akzeptiert keine Abfrageparameter und ändert weder
Projekt noch Betriebszustand. Bei nicht verfügbarer oder beschädigter
Historie antwortet der Server mit HTTP `503` und einer Fehlermeldung statt
einer Teilhistorie.

Der Browser übernimmt Ereignisse nur, wenn `project_id` zur bestätigten
Historien-ID der Zustandsantwort passt. Bei einer Abweichung zeigt er die
abgerufenen Ereignisse nicht an und weist darauf hin, dass der Projektstand
nicht bestätigt ist. War der Header bereits bekannt, wird eine fehlende oder
ungültige Bindung ebenfalls als unbestätigt gemeldet; der Browser fällt nicht
auf einen Abruf ohne diese Prüfung zurück. Ältere Zustandsantworten ohne
Header bleiben kompatibel, solange noch keine Historien-ID bekannt war.

Beispiel für eine gültige Antwort (Projekt-ID und Zeitwert sind Beispielwerte):

```json
{
  "version": 1,
  "project_id": "0123456789abcdef0123456789abcdef",
  "capacity": 128,
  "discarded": 0,
  "events": [
    {
      "seq": 1,
      "utc_ms": 1798000000123,
      "kind": "RUN",
      "mode": "RUN",
      "message": "Simulator auf RUN geschaltet."
    }
  ]
}
```

Die Antwort enthält die erhaltenen Ereignisse vom ältesten zum neuesten.
`project_id` ist die ID der Ereignishistorie, keine Prüfsumme des
Projektinhalts. `message` ist auf 240 Zeichen begrenzt. Der Browser prüft das
Schema und zeigt Meldungen als Text, nicht als HTML. Ein `STOP` „durch
Scanfehler“ muss direkt auf `SCAN_ERROR` folgen. Er darf nur dann ohne
sichtbaren Vorgänger am Anfang der Antwort stehen, wenn `discarded > 0`
anzeigt, dass ältere Ereignisse bereits verworfen wurden.

## Gleichzeitiger STOP oder Projektwechsel

Der Server hält die Historien-ID, den Überlaufzähler und die unveränderlichen
Zeilen gemeinsam fest. Prüfung und JSON-Aufbereitung halten die Simulatorsperre
nicht. STOP, neue Einträge und ein Projektwechsel können währenddessen
fortschreiten. Die Antwort bleibt eine **historische Kopie** mit ihrer alten
ID, keine Bestätigung des aktuellen Projekts. Ein Defekt dieser Kopie darf
den neuen Ring nicht abschalten.

Zwei unmittelbar aufeinanderfolgende RUN-Einträge, STOP-Einträge oder
Wiederkehrmeldungen sind keine gültigen Wechsel. Sie sperren die betroffene
Historie (503). Mehrere Scanfehler hintereinander sind möglich. Eine reine
Störung der JSON-Ausgabe liefert ebenfalls 503, beschädigt den Ring aber nicht.
Nachweise: `python3 -B -m unittest tests.monitoring.test_events tests.monitoring.test_ring_poll` und
[lokale Messung](RUST.md#ereignis--und-alarmringe).

## Beispiel: Wiederkehr nach einem Scanfehler

Die Tabelle zeigt neu gebuchte Ereignisse in API-Reihenfolge:

| Schritt | Neu gebuchte Ereignisse |
| --- | --- |
| Start in STOP, fehlerfreier STOP-Tick | keine |
| RUN, dann fehlerfreier RUN-Tick ohne vorherigen Fehler | `#1 RUN` |
| Fehler im RUN-Tick | `#2 SCAN_ERROR` (STOP), danach `#3 STOP` durch Scanfehler |
| Zwei gültige STOP-Ticks trotz anstehender Diagnose | keine |
| RUN-Befehl, dann Tick mit identischem Fehler | `#4 RUN`, `#5 SCAN_ERROR` (STOP), `#6 STOP` durch Scanfehler |
| RUN und expliziter STOP vor dem nächsten Tick, danach STOP-Tick | `#7 RUN`, `#8 STOP` (keine Wiederkehr) |
| RUN-Befehl, danach erster erfolgreicher RUN-Tick und weitere erfolgreiche Ticks | `#9 RUN`, `#10 RECOVERED`; danach keine weiteren Einträge |
