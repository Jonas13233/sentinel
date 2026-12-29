# Virtuelle E/A-Zuordnung (3d-V)

Die **Virtuelle E/A-Zuordnung** im Simulator verbindet Kanäle des lokalen PROFIBUS-Busentwurfs mit BOOL-Symbolen des aktuellen ST-Entwurfs. Die Verbindungen beschreiben nur eine virtuelle Zuordnung. Sie übertragen weder Werte noch Kanäle, ändern weder den Plan noch ST oder den Betriebsmodus und sind kein Prüfstands-, Geräte- oder Transferformat. Das Panel macht keine API-Aufrufe und ordnet nichts automatisch zu.

## Bedienung und Positivprüfung

Für den Beispielaufbau eine Simulatorseite mit verfügbarem Projekteditor verwenden. **JSON als Entwurf importieren** ist erst nach dem erstmaligen Laden eines Simulatorzustands verfügbar; das Zuordnungspanel selbst benötigt danach bei lokal vorhandenen Entwürfen keinen Serverstand.

1. In der Simulatorseite **PROFIBUS-Busentwurf → Busentwurf laden (.json)** wählen und [`examples/lernstation.bus.json`](../examples/lernstation.bus.json) öffnen. Mit **Datei übernehmen und Busentwurf ersetzen** bestätigen. Ein Eintrag im Sitzungskatalog ist nicht nötig. Über **JSON als Entwurf importieren** [`examples/symbolik.json`](../examples/symbolik.json) öffnen. Im ST-Arbeitsblatt steht `Lampe := Start;`, in der Symboltabelle `Start` an `S5.I0` und `Lampe` an `S5.Q0`. Für die Zuordnung weder **Projekt speichern** noch **RUN/STOP** betätigen.
2. Im Projektbaum **Virtuelle E/A-Zuordnung** aufrufen und **Aktuellen Bus- und ST-Entwurf koppeln** wählen. Das koppelt bewusst genau die beiden aktuellen Entwürfe. Erwartet: **Teilstand mit Lücken.** 0 Zuordnungen, 48 freie Kanäle und 2 nicht zugeordnete ST-Symbole. Unter **Nicht zugeordnete ST-Symbole** stehen die beiden Namen mit Simulatoradresse; freie Kanäle dagegen tragen auf ihren Kacheln **Frei**.
3. Unter **Busstation** `Station 2 · Busadresse 9` wählen, dann als **Bestückter Steckplatz** `Steckplatz 2 · 16 DI / 16 DO`. Unter **Digitale Eingänge** die Kachel `DI3 · BOOL` wählen, `Start · S5.I0` auswählen und **Zuordnen** klicken. Unter **Digitale Ausgänge** `DO5 · BOOL` mit `Lampe · S5.Q0` ebenso zuordnen. Kanalnummer und Symbolbit sind unabhängig: `DI3` verweist hier auf `I0`, `DO5` auf `Q0`. Auch die Busadresse `9` muss nicht der virtuellen Symboladresse `5` entsprechen.
4. Erwartet: 2 Zuordnungen, 46 freie Kanäle, 0 nicht zugeordnete ST-Symbole. Die Kacheln zeigen `Start` und `Lampe`. Auf einem weiteren DI-Kanal ist `Start` nicht erneut wählbar; `Lampe` wird dort gar nicht angeboten. **Signalprobe · Nur Anzeige** listet beide Verbindungen auch ohne verfügbare Werte. **Teilstand mit Lücken** bleibt sichtbar: Alle ST-Symbole zugeordnet heißt nicht, dass alle Kanäle belegt sind. Auch eine Anzeige ohne Zuordnungslücken ist **keine Freigabe**.
5. `DI3` auswählen und **Zuordnung lösen** klicken. Erwartet: `DI3` ist wieder frei, `Start` erscheint wieder in der Liste der nicht zugeordneten Symbole, und die Probe enthält nur noch `DO5 → Lampe`. Mit **Zuordnung als JSON herunterladen** lässt sich auch dieser Teilstand explizit als `sentinel-io-map.json` sichern. Die Zuordnung bleibt auf der Seite nur im Arbeitsspeicher. Nach dem Ändern von Links (Zuordnen, Ersetzen oder Lösen) warnt der Browser beim Verlassen der Seite vor möglichem Verlust, auch nach einem gestarteten Download. Ein Downloadstart bestätigt keine Speicherung; prüfen, ob die Datei tatsächlich gespeichert wurde.
6. Über **Zuordnungsdatei wählen** [`examples/lernstation.io.json`](../examples/lernstation.io.json) öffnen. Die Vorschau meldet den passenden Kontext und 2 Zuordnungen, übernimmt aber noch nichts. Mit **Dateiauswahl verwerfen** prüfen, dass der Teilstand unverändert bleibt. Datei erneut wählen und **Geprüfte Datei übernehmen und bisherige Zuordnung ersetzen** klicken. Jetzt sind die beiden Beispielverbindungen wieder vorhanden; der Busentwurf und der ST-Entwurf bleiben unverändert. Für einen Rundlauf die in Schritt 5 heruntergeladene Datei auf demselben Stand laden und ausdrücklich übernehmen: Erwartet ist wieder genau eine Verbindung. Eine bestehende Einzelzuordnung kann nur durch **Zuordnen** mit einem anderen freien, passenden Symbol und anschließende Bestätigung ersetzt werden.

## Signalprobe und Sperren

- **Runner-Plan V2:** Beim Übernehmen eines [DP-Runner-Festprofils](BUSPLAN.md#festes-runner-profil-als-eigenen-plan-anlegen) meldet das Panel, dass virtuelle E/A-Zuordnung, Dateiimport und Signalprobe dem steckplatzbasierten Lernprofil vorbehalten sind. Koppeln, Import und Änderungen an Links sind gesperrt; alte Signalwerte werden nicht angezeigt, eine laufende Dateilesung oder Vorschau wird verworfen. Vorhandene Lernlinks bleiben nur als gesperrter alter Stand erhalten (Rettungsdownload siehe unten). Das feste Prozessdatenabbild ist keine Zuordnung zu ST-Symbolen oder Klemmen. Die [Kanalzuordnung für den Runner](KANALZUORDNUNG.md) verwendet ein eigenes Panel und Dateiformat ohne Signalprobe.
- **Nur Anzeige:** Die Probe liest das bereits vorhandene Simulator-Abbild, soweit es eindeutig zum unveränderten Entwurf und zum bestätigten Server-Projektstand passt (Adressen, Programm und Symbole). Sie liest je Link an der **Simulatoradresse des Symbols** aus `inputs` (I) bzw. `outputs` (Q) das Symbolbit und zeigt `TRUE` oder `FALSE`. Sie schreibt nicht in den Simulator und bedient keine Steuerung. Simulierte Eingänge und virtuelle Sollausgänge sind keine physischen Rückmeldungen. Ein angezeigtes `RUN` oder `STOP` ist eine Zustandsanzeige, kein Schalter.
- **Frische:** Ein akzeptiertes Abbild ist höchstens 1,5 s ab Start der vorhandenen Simulator-Zustandsabfrage nutzbar; Lese- und Auswertungsdauer zählen mit. Bei fehlendem, verspätetem, mehrdeutigem oder nicht passendem Abbild gibt es `—`, kein ersatzweises `FALSE` und keine alten Werte. Ein ausgeblendeter Tab entwertet die Bestätigung; nach Rückkehr ist eine neue frische Zustandsantwort nötig. Auch bei Offline-Zustand, laufendem Simulator-Schreibvorgang oder Projektimport, Scanfehler oder Abweichung vom bestätigten Server-Projektstand werden keine Werte angezeigt. Die Simulatorseite kann unabhängig vom Mapping weiter ihre üblichen Zustandsabfragen ausführen.
- **Lokale Arbeit bleibt möglich:** Wenn gültiger Plan und ST-Entwurf bereits lokal vorliegen, sind Koppeln, Zuordnen, Lösen und Dateioperationen ohne Laufzeitprobe oder Netzverbindung möglich. Das Mapping stellt beim Öffnen einer Zuordnungsdatei fehlende Entwürfe nicht wieder her. Während **JSON als Entwurf importieren** noch läuft, sind Koppeln, Bearbeiten der Zuordnung und Signalprobe gesperrt. Eine vorhandene Dateivorschau und eine laufende Lesung der Zuordnungsdatei werden verworfen. Nach dem ST-Import eine zuvor gekoppelte Zuordnung bewusst wieder koppeln; für Signalwerte ist eine frische, passende GET-Antwort aus einer nach dem Import gestarteten Zustandsabfrage nötig.
- **Entwurfswechsel:** Eine Änderung am Busplan oder an ST, Simulatoradressliste oder Symbolen sperrt die alte Zuordnung und die Probe sofort. Das gilt auch, wenn der Busentwurf bei offenen Eingaben oder einer ausstehenden Auswahl keinen gültigen Stand liefert. Erneut **Aktuellen Bus- und ST-Entwurf koppeln** wählen und den Dialog bestätigen: Ist der frühere Stand exakt wiederhergestellt, kann die gesperrte Zuordnung reaktiviert werden. Bei einem anderen gültigen Stand wird nach Bestätigung eine neue leere Zuordnung erstellt. Ohne Bestätigung gibt es keinen Wechsel; ausstehende oder verspätete Dateilesungen ersetzen keine Zuordnung. Nach einem Wechsel des Simulatorentwurfs (ST, Adressen oder Symbole) ist für Signalwerte eine neue frische, passende GET-Bestätigung nötig, auch wenn der frühere Entwurf exakt wiederhergestellt wurde. Eine vor dem Wechsel gestartete Abfrage kann diese Bestätigung nicht liefern.
- **Alten Stand retten:** Bei gesperrter Zuordnung **Alten Stand als JSON herunterladen** wählen und den Dialog bestätigen. Die vollständige Datei enthält den ursprünglichen Busplan und ST-Quelltext sowie die ursprünglichen Adressen und Symbole und die Links des gesperrten Stands. Sie wird nicht mit dem neuen Entwurf abgeglichen; der Download übernimmt oder reaktiviert nichts. Beim Abbrechen startet kein Download. Die Meldung bestätigt nur den Downloadstart, nicht die Speicherung.

## Kanalprofil und Prüfumfang

`lernstation-v1` akzeptiert ausschließlich den vollständigen Typ-Snapshot aus [`examples/lernstation.gsd`](../examples/lernstation.gsd) nach `BusPlan.validate`. Gleiche Identnummer, Namen oder Konfigurationsbytes allein reichen nicht. Andere Typen oder Typrevisionen werden auch dann abgelehnt, wenn sie nicht für einen Link verwendet werden. Die Kanalzahlen sind Festlegungen dieses synthetischen Profils, keine Ableitung aus GSD-Bytes und keine Aussage über reale Geräte.

| Modulindex im Typ | Modulname | Virtuelle BOOL-Kanäle |
| --- | --- | --- |
| `0` | `8 DI` | `DI0`–`DI7` |
| `1` | `8 DO` | `DO0`–`DO7` |
| `2` | `16 DI / 16 DO` | `DI0`–`DI15` und `DO0`–`DO15`, je Richtung ab `0` |

Die UI zeigt `station.id`, `station.address` und den Modulnamen aus `type.modules[slot.module].name`. Nur bestückte Steckplätze liefern Kanäle; die Steckplatznummer `slot` ist die Position ab `1`, nicht der Modulindex. Ein Kanal ist durch Stations-ID, Steckplatz, Richtung und Kanalnummer eindeutig. DI benötigt ein V2-Symbol am Port `I`, DO eines am Port `Q`. Jeder Kanal und jedes Symbol kann höchstens einmal zugeordnet sein. ASCII-Symbolnamen werden ohne Beachtung der Groß-/Kleinschreibung verglichen und in der Schreibweise des ST-Entwurfs angezeigt. Symboladressen müssen in der Simulatoradressliste stehen; die Bits liegen bei `0`–`15`.

Das Mapping unterstützt 1–256 Symbole, 0–256 Links und höchstens 65.536 Unicode-Zeichen ST nach LF-Normalisierung. Die übrigen Struktur- und Adressgrenzen des [Busentwurfs](BUSPLAN.md#format-prüfumfang-und-grenzen) und des Simulators gelten weiter (u. a. eindeutige Simulatoradressen `0`–`125`, ohne `2`). Gültige Entwurfsdaten im Mapping bedeuten **nicht**, dass ST syntaktisch oder fachlich korrekt ist. Dafür weiterhin **ST prüfen** und die serverseitige Prüfung beim Speichern verwenden, jeweils getrennt von der Zuordnung.

## Datei und Modell-Schnittstelle

`sentinel-io-map.json` ist eigenständiges UTF-8-JSON, maximal 2 MiB (2.097.152 Bytes). Exakt die folgenden Felder sind zulässig; `plan` steht für den vollständigen validierten Busentwurf und `addresses`, `program`, `symbols` für den vollständigen ausgewählten ST-Entwurf ohne `version`. Die tatsächliche JSON-Struktur mit allen Daten zeigt [`examples/lernstation.io.json`](../examples/lernstation.io.json).

```text
{
  format: "sentinel-io-map",
  version: 1,
  profile: "lernstation-v1",
  plan,
  project: {addresses, program, symbols},
  links: [{stationId: 2, slot: 2, direction: "DI", channel: 3, type: "BOOL", symbol: "Start"}]
}
```

Der Download enthält **vollständige Kopien beider Entwürfe**, nicht nur die Links: Busstruktur und Parameter, Simulatoradressen, ST-Quelltext und alle Symbole, auch unbenutzte. Datei entsprechend vertraulich behandeln und vor einer Weitergabe prüfen. Der Import prüft zuerst Format, Daten und Kontext. Im ST-Text werden CRLF und CR zu LF normalisiert; ansonsten müssen beide Snapshots nach kanonischer Objektschlüsselreihenfolge exakt übereinstimmen. Array-Reihenfolgen bleiben signifikant. Es gibt keine Teilübernahme, keine Übernahme des eingebetteten ST-Texts in den Editor und keine Ausführung des Textes beim Import. Doppelte JSON-Schlüssel, fehlende oder zusätzliche Eigenschaften, falsche Typen und ungültige Zuordnungen werden abgewiesen.

[`web/io-map.js`](../web/io-map.js) exportiert dasselbe Modell als CommonJS `module.exports` und als `window.SentinelIOMap`. Die reine Modellschnittstelle verändert keine Argumente und meldet Eingabefehler auf Deutsch:

| Export | Vertrag |
| --- | --- |
| `MAX_BYTES` | Dateigrenze in UTF-8-Bytes (`2097152`). |
| `create(plan, project)` | Erstellt eine validierte Kopie beider Stände mit leerer Linkliste. |
| `validate(map)` | Liefert eine tiefe validierte Kopie. Zuordnen oder Lösen erfolgt über `validate({...map, links: neueLinks})`. |
| `encode(map)` | Validiert und liefert den JSON-String für den Download. |
| `decode(bytes, plan, project)` | Liest ein `Uint8Array`; liefert das vollständige validierte Mapping nur bei passendem Kontext. |
| `channels(map)` | Liefert alle verfügbaren Kanäle flach als `{stationId, slot, direction, channel, type: "BOOL"}`. |

Die UI bezieht den gültigen Plan über `SentinelBusPanel.getDiagnosisPlan()` und beobachtet ihn über `SentinelBusPanel.onDiagnosisPlanChange(...)`. Den aktuellen Simulatorentwurf und gegebenenfalls das lesbare Abbild liefert der Simulatoradapter; das Entwurfsobjekt entspricht `readDraft()` (`{addresses, program, symbols}`, ohne `version`).

## Fehler- und Grenzprüfungen

Für Dateifehler je eine separate **Kopie** von `examples/lernstation.io.json` bearbeiten, lokal über **Zuordnungsdatei wählen** öffnen und die Originaldateien unverändert lassen. Sofern nicht anders angegeben, bleiben die beiden Beispielentwürfe gekoppelt. Erwartet sind eine deutschsprachige Meldung, keine Übernahme und unveränderte bisherige Links.

| Versuch | Erwartung |
| --- | --- |
| In der Datei `project.program` um ein Leerzeichen ergänzen oder die zwei `project.symbols` vertauschen. Separat die zweite Busadresse in `plan.stations` von `9` auf `10` ändern. | Anderer ST-/Symbolstand bzw. anderer Planstand, obwohl die geänderten Daten für sich plausibel sind. Nur anders sortierte Objektschlüssel oder ein ST-Zeilenende `\r\n` statt `\n` verhindern den Import dagegen nicht. |
| `version` doppelt schreiben, `approved: true` als zusätzliches Feld eintragen, `version` als String angeben, `profile` ändern oder die Datei auf mehr als 2 MiB vergrößern. | Ablehnung wegen ungültigem JSON-Aufbau, Format/Version/Profil oder Größe; keine Teilübernahme. |
| Beim DI-Link `Lampe` statt `Start` eintragen; alternativ `type` auf `BYTE` oder das Bit des ersten Symbols auf `16` setzen. | Richtungs-, Typ- oder Bitfehler. |
| Beim ersten Link `stationId: 9`, `slot: 1` oder `channel: 16` setzen (jeweils einzeln). | Stations-ID ist nicht die Busadresse; an Station 2 ist Platz 1 leer; `DI16` ist am Kombimodul nicht vorhanden. |
| Den ersten Link duplizieren; separat einen weiteren Link an `DI4` mit `symbol: "sTaRt"` hinzufügen. | Doppelter Kanal bzw. bereits verwendetes Symbol trotz anderer Groß-/Kleinschreibung. |
| Bei aktiver Lernzuordnung den [Runner-Beispielplan](../examples/et200l-runner.bus.json) laden und übernehmen. | Das Panel nennt das Runner-Festprofil als Sperrgrund. Es lassen sich weder Links ändern noch Zuordnungen importieren oder Signalwerte anzeigen. Zur Lernzuordnung nur über ihren passenden V1- und ST-Stand und bewusstes erneutes Koppeln zurückkehren. |
| In einer Kopie des **Busentwurfs** nur `types[0].revision` erhöhen, ihn laden und übernehmen. | Der Plan kann strukturell gültig sein, aber der Typ-Snapshot ist nicht exakt der Lernstationsstand; Koppeln bleibt gesperrt. |
| Bei gekoppelter Zuordnung ein Leerzeichen in ST ergänzen. Separat im Busentwurf eine Steckplatzauswahl ändern, ohne sie zu übernehmen. | Die bestehende Zuordnung und Probe werden sofort gesperrt; der normale Download ist nicht verfügbar. Änderung rückgängig machen bzw. **Eingabe zurücksetzen**, dann bewusst erneut koppeln und die Wiederaktivierung bestätigen. Beim ST-Wechsel bleiben die Werte bis zu einer neuen passenden GET-Bestätigung ausgeblendet. |
| Bei gesperrter Zuordnung **Alten Stand als JSON herunterladen** wählen, zuerst abbrechen und dann erneut wählen und bestätigen. | Abbruch startet keinen Download. Nach Bestätigung enthält die Datei den ursprünglichen Busplan, ST-Quelltext, Adressen, Symbole und die bisherigen Links. Die Zuordnung bleibt gesperrt; die Meldung bestätigt keine Speicherung. |
| Einen Link ändern, den Download starten und danach die Seite verlassen wollen. | Die Verlustwarnung bleibt auch nach dem Downloadstart aktiv. Für die Prüfung den Seitenwechsel abbrechen. |
| Bei gekoppelter Zuordnung und offener Dateivorschau oder laufender Lesung der Zuordnungsdatei einen ST-Import starten. | Während des Imports sind Zuordnung und Probe gesperrt. Vorschau und laufende Lesung werden ungültig und kehren auch nach erneutem Koppeln nicht zurück. Signalwerte benötigen danach eine frische passende GET-Antwort. |
| Eine noch laufende Dateilesung verwerfen oder währenddessen den ST- oder Planstand ändern. | Eine später fertig lesende Datei taucht nicht als übernahmebereite Vorschau auf. Nach erneutem Koppeln muss sie neu gewählt werden. |
| In einem separaten Entwurf ein zweites I-Symbol an `S5.I1` anlegen, neu koppeln und `DI3` zunächst `Start` zuordnen. Dann für `DI3` das zweite Symbol wählen und **Zuordnen** drücken. | Dialog fordert den Ersatz der bestehenden Zuordnung an. Abbrechen behält `Start`; erst Bestätigen ersetzt es und macht `Start` wieder frei. |
| Im Beispielentwurf das abschließende Semikolon entfernen und bewusst neu koppeln, ohne zu speichern. | Das Koppeln ist bei gültigen Adressen und Symbolen möglich, meldet aber **ST-Syntax ungeprüft**. Die separate Funktion **ST prüfen** muss den Syntaxfehler melden; die Zuordnung ist kein Ersatz dafür. |
| Die Zuordnung mit lokal verfügbaren Entwürfen, aber ohne frisches passendes Abbild prüfen. | Die Zeilen für `Start` und `Lampe` zeigen `—`; Zuordnen, Lösen und Download bleiben im gekoppelten Stand nutzbar. |

Für einen gezielten **Probe-Test mit simulierten Zustandsdaten**: Beim passenden Beispielstand liefert ein frisches Abbild an Simulatoradresse `5` mit `inputs: 1`, `outputs: 0` für `Start` den Wert `TRUE` und für `Lampe` `FALSE`. Bei fehlender Übereinstimmung oder nach Ablauf der Frist müssen beide Werte verschwinden (`—`); eine zu spät gelieferte Zustandsantwort darf sie nicht wieder einblenden. Die Probe erfordert dafür weder einen Moduswechsel noch einen Zugriff auf Geräte.

Modell-, Panel- und Snapshot-Regressionen lassen sich im Repository-Stamm offline mit `node --test tests/web/io-map.test.cjs tests/web/io-map-panel.test.cjs tests/web/engineering-ui.test.cjs` prüfen (kein Server, Netzwerk oder Gerät nötig). `tests/web/io-map-panel.test.cjs` prüft unter anderem die Bestätigung und Originaldaten des Rettungsdownloads, die Verlustwarnung nach Downloadstart und die Dateisperre beim ST-Import. `tests/web/engineering-ui.test.cjs` prüft mit simulierten Zustandsantworten die frische GET-Bestätigung und die Entwertung älterer Abfragen. Die obigen Bedienprüfungen ergänzen diese Tests.
