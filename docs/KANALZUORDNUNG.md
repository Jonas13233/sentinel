# ET 200L · Kanalzuordnung

Dieses Werkzeug verbindet **im lokalen Entwurf** die BOOL-Symbole eines
ST-Projekts mit den Prozessbits des [DP-Runner-Festplans](BUSPLAN.md).
Der Simulator führt weiterhin die ursprünglichen Adressen aus. Die Zuordnung
allein zeigt keine Signalwerte an und übersetzt oder startet kein ST.
Eine getrennte Prüfanfrage kann den Entwurf auf dem Simulatorserver übersetzen.
Ein Bit ist keine Klemmenbezeichnung. Eine Zuordnung belegt weder eine passende
Siemens-Baugruppe noch deren tatsächliche Verdrahtung.

## Zwei Kanäle von Hand planen

1. Im **PROFIBUS-Busentwurf** den [Runner-Plan](../examples/et200l-runner.bus.json)
   laden und **Datei übernehmen und Busentwurf ersetzen** wählen. Master 2,
   Stations-ID 1 mit Adresse 5, Stations-ID 2 mit Adresse 9. Die ID ist **nicht**
   die Busadresse. Die steckplatzbasierte [Lernzuordnung](EA-ZUORDNUNG.md)
   bleibt gesperrt.
2. Im ST-Arbeitsbereich [symbolik.json](../examples/symbolik.json) über
   **JSON als Entwurf importieren** öffnen. **Nicht speichern oder starten.**
   Die Quelle ist der lokale Entwurf, auch mit ungespeicherten Eingaben,
   kein Vergleich mit einem installierten Programm. Sowohl das geladene
   Projekt als auch der Editor müssen im ST-Modus sein.
3. Im Projektbaum **ET 200L · Kanalzuordnung** öffnen und **Neu verbinden**
   drücken. Auch an Adresse 5 ist kein Kanal vorbelegt. **Station 2 ·
   Busadresse 9** wählen. Die 32 Kacheln zeigen I0–I15 und Q0–Q15,
   jeweils frei oder mit Symbolnamen. Kein Steckplatz ist erforderlich.
4. Jeweils die Kachel, dann im Auswahlfeld das passende Symbol und zuletzt
   **Zuordnen** wählen. Unter **Alle Zuordnungen** die beiden Paare prüfen:

   | Busoperand | Symbol | Simulatoroperand |
   | --- | --- | --- |
   | S9.I3 | Start | S5.I0 |
   | S9.Q5 | Lampe | S5.Q0 |

   Es bleiben 62 freie Kanäle im Gesamtplan. Die Liste der nicht zugeordneten
   ST-Symbole ist jetzt leer. Das ist keine Prüfung, welche Signale das
   Programm tatsächlich verwendet. Das Auswahlfeld bietet nur
   passende Richtungen an. Verschieben oder Ersetzen erfordert Bestätigung.
   Zum Entfernen die belegte Kachel wählen und **Zuordnung lösen** drücken.
5. Über **Zuordnung als JSON herunterladen** den Entwurf sichern. Der
   Download enthält beide vollständigen Entwürfe einschließlich ST-Quelltext.
   Die Speicherung im Browser überprüfen; die Warnung beim Verlassen der Seite
   bleibt bei Änderungen gegenüber dem Ausgangsstand auch nach dem Klick aktiv.
6. Zum Wiederherstellen dieselben Entwürfe verbinden, **Zuordnungsdatei wählen**
   und den Download oder [das Beispiel](../examples/et200l-runner.map.json)
   öffnen. Die Vorschau zeigt alle Paare. **Auswahl verwerfen** lässt den
   vorherigen Stand unverändert. Erst **Vorschau übernehmen** ersetzt die
   Bindungen, bei ungesicherten Änderungen nach zusätzlicher Bestätigung.

## Fehlerfälle und Rückweg

- Eine Teilnehmeradresse ändern, ohne sie zu übernehmen. Die Zuordnung wird
  gesperrt. Die Eingabe zurücksetzen, dann **Erneut prüfen** wählen. Gleiches
  gilt nach einer ST-Änderung und ihrer exakten Rücknahme. Bei abweichendem Stand
  lässt sich die alte Zuordnung nicht reaktivieren. **Alten Stand als JSON retten**
  exportiert nach Bestätigung nur die ursprünglichen Daten. **Neu verbinden**
  verwirft nach Bestätigung den alten Stand und startet wieder ohne Bindungen.
- In einer Kopie den ersten Link von Stations-ID 2 auf 9 ändern: Unbekannte
  ID, keine Übernahme. Ebenso unzulässig sind Bit 16, ein Ausgangssymbol an
  einem Eingang, ein mehrfach gebundenes Symbol oder ein mehrfach belegter Kanal.
- Auch eine Änderung an einer unbenutzten Station oder anderer ST-Leerraum
  lässt den Dateiimport scheitern. Ein Quellenwechsel verwirft offene Vorschauen
  und verspätete Dateiergebnisse. Die Datei ist kein Weg zum Laden eines anderen
  Busplans oder Programms.

## Aktuellen Entwurf am Simulatorserver prüfen

1. Nach den beiden manuellen Bindungen oder der Dateiübernahme unten auf
   **Am Simulatorserver prüfen** klicken. Abbrechen sendet nichts.
   Erst die Bestätigung sendet **den vollständigen lokalen Stand** einschließlich
   ST-Quelltext, ungespeicherter Änderungen, Symbolen, Busplan und Bindungen an
   den Simulatorserver dieser Seite. Im LAN ist das **kein lokaler Dateivorgang**
   und keine verschlüsselte Übertragung. Nur an einem dafür autorisierten
   Simulator verwenden. Für eine rein lokale Prüfung siehe unten.
2. Der Bericht muss die Teilnehmer 5 und 9, die Mehrstationssperre, das
   Null-Eingangsabbild mit allen Sollausgängen AUS und den V1-Zieltext
   `S9.Q5 := S9.I3;` zeigen. Der Server prüft nur den eingesendeten Entwurf.
   Er liest oder ersetzt kein laufendes Projekt und öffnet keinen Bus.
   Ein erfolgreicher Bericht ist **kein Abgleich mit einem installierten
   Projekt, keine Bedienberechtigung und keine Hardwarefreigabe**.
3. Die Bindung für Start lösen: Das Ergebnis verschwindet. Erneut prüfen
   muss die fehlende Zuordnung melden, ohne einen Teil des Zielprogramms
   anzuzeigen. Bei `Lampe := NOT Start;` die geänderten Entwürfe neu
   verbinden und beide Links erneut anlegen. Jetzt muss die Warnung
   **bereits EIN: S9.Q5** erscheinen.

Änderungen an den Quellen, eine neue Zuordnungsdatei und Änderungen der Links
verwerfen die Anzeige und entwerten ausstehende Antworten. Bei Abbruch,
Zeitüberschreitung oder inkonsistentem Ergebnis gibt es keine automatische
Wiederholung. Nach einem Fehler ist eine neue ausdrückliche Prüfung nötig.
Die Anzeige vergleicht Stationsfolge und Kanalpaare und rechnet das Nullbild
des erzeugten BOOL-Zieltexts nach. Sie ist kein zweiter Quellprogramm-Compiler.

**API:** Nur am Simulator, `POST /api/runner-preview`, exakt das unten
beschriebene JSON-Dokument als UTF-8 ohne zusätzliche Verpackung,
`Content-Type: application/json`, höchstens **1 MiB pro Anfrage**.
Das Panel versendet das kompakte Modell, keine rohen Datei-Bytes. Der
2-MiB-Grenzwert gilt nur für den Dateiweg. Erfolg: HTTP 200 mit `target`
(V1), `channels` (Symbol, Quell- und Zieloperand), `starts_on` (bei Null
aktive Sollausgänge) und `multi_station`. Bei ungültigem Entwurf: 400 mit
`error`, bei ST-Prüffehlern ggf. zusätzlich `diagnostic`. Kein Änderungs-,
Start- oder Upload-Endpunkt zum Prüfstand.

## V1-Ziel mit der DP-Meldung vergleichen

Nach erfolgreicher Vorschau auf **Mit DP-Meldung vergleichen** klicken.
Der Browser braucht WebCrypto (SHA-256 in einem sicheren Kontext). Auf einer
unverschlüsselten LAN-Seite kann die Funktion deshalb fehlen. Kein Versand
an einen Ersatzdienst: Die Vorschau bleibt auch ohne Vergleich lesbar.

Der Vergleich nutzt die vorhandene [lokale Runner-Meldung](PROFIBUS.md#lokale-runner-meldung-lesen).
Der Klick sendet nichts, liest keine Signalwerte und fordert keine weitere
Meldung an. Beispiel für die obige Zuordnung mit Stationen **5, 9**:

- **Ziel stimmt überein:** Für `S9.Q5 := S9.I3;` mit abschließendem LF lautet
  der Zielhash `9a9288d6dd0c5066263d31e063b1c6f1d7b687e9b0a66da09f278c4c1d7ea29c`.
  Die STOP-Konsole unten verwendet für **Runner-Ziel** denselben Vergleichswert.
- **Ziel weicht ab:** Bei **9, 5** ist die Stationsfolge verschieden.
  Bei **5, 9** und `S9.Q5 := NOT S9.I3;` ist die Zielprüfsumme verschieden.
  Auch ein zusätzlicher Kommentar oder ein fehlender Zeilenumbruch reicht aus.
- **Kein aktueller V1-Zielstand:** Es gibt keinen verwertbaren Beleg,
  etwa bei einer alten Dateiversion, einem Lesefehler oder abgelaufenen Daten.
  Der Vorschauhash allein ist kein positives Ergebnis.

Die Anzeige folgt den neuen Meldungen. Bei Änderung der Quellen, der Links
oder einer neuen Prüfung erlischt der Vergleich. Die angegebene UTC-Zeit
gehört zur Meldung, nicht zum Klick. Auch der inaktive Abschluss kann ein
passendes geladenes Ziel melden. Das beweist weder RUN noch die Identität
von Zuordnungsdatei, Quellprojekt, RAM-Installation oder physischem Aufbau.
Die Meldung ist nicht authentifiziert. Keine Freigabe und kein Startbefehl.

## Zuordnung aus dem ST-Original erstellen

Ohne Browser lässt sich derselbe Stand aus drei lokalen Dateien erzeugen.
Für das Beispiel im Projektordner unter Linux mit vertrauenswürdigem procfs
und einem Dateisystem mit `O_TMPFILE`:

```sh
mkdir -m 700 beispiel-zuordnung &&
python3 -B runner_preview.py --aus-original examples/symbolik.json \
  e680230aa028b366bee00b962235d078471aa692371f1ba0bb38b46bccea5809 \
  examples/et200l-runner.bus.json examples/et200l-runner.links.json beispiel-zuordnung
```

Der Sollwert gilt für die **exakten Bytes** von [symbolik.json](../examples/symbolik.json).
Bei eigenen Projekten die separat notierte SHA-256 des freigegebenen Originals
verwenden (64 kleine Hexzeichen). Selbst ein zusätzlicher Zeilenumbruch
ändert den Wert. Er bestätigt weder die Herkunft noch den Plan oder die
Verdrahtung. Den [Festplan](../examples/et200l-runner.bus.json) und die
[Linkliste](../examples/et200l-runner.links.json) deshalb gesondert prüfen.
Die Liste enthält pro Bindung Stations-ID, Richtung, Bit und Symbol. Hier
steht ID 2 für Adresse 9: `Start → S9.I3`, `Lampe → S9.Q5`.

Alle drei Eingaben müssen reguläre Dateien sein, kein Symlink am Endpunkt.
V2-ST bis 64 KiB, Plan und Liste je bis 2 MiB. Anders als beim Speichern
eines Entwurfs müssen bereits alle Bedingungen der
[Zielvorschau](#zieltext-offline-prüfen) erfüllt sein. Unvollständige oder
überzählige Bindungen, ein Mischprofil und zustandsbehaftete Programme
wie TON werden abgewiesen. Die Dateiprüfung verwendet denselben Python-Parser
und Übersetzungsvergleich wie die Vorschau. Es gibt keinen Scan oder Buslauf.

Die neue `runner.map.json` (0600) im eigenen Ordner (0700) enthält den
ST-Text und den Plan. Privat aufbewahren. Keine bestehende Datei wird ersetzt.
Bei Abbruch oder fehlender Exportbestätigung zuerst den Zielordner prüfen:
Die Datei kann bereits vorliegen. Die gemeldete SHA-256 gehört zur **Zuordnung**,
nicht zum ST-Original oder zum späteren V1-Ziel. Die kompakte JSON-Schreibweise
weicht byteweise von der formatierten Beispieldatei ab.

In der [STOP-Konsole](#lokalen-ram-stand-vergleichen) mit
`pruefen beispiel-zuordnung/runner.map.json` fortfahren. Vor der Übernahme
die Prüfsumme der Zuordnung, Stationsfolge 5, 9, `S9.Q5 := S9.I3;` und
die Mehrstationssperre kontrollieren. Zum Standvergleich dieselbe Datei verwenden.

## Lokalen RAM-Stand vergleichen

Die **Projektkonsole** läuft unabhängig vom Browser im lokalen Terminal.
Sie lädt keinen früheren Stand, öffnet keinen Bus und hat keinen RUN-Befehl.
Sie steuert weder den HTTPS-Prüfstand noch die DP-CLI. Eine Übernahme
ändert **nur diesen Prozess**. Allein `dp-vergleichen PFAD` liest ausdrücklich
eine lokale DP-Meldung zum Vergleich.

1. Im Projektordner `python3 -B runner_service.py` ausführen. Voraussetzung:
   Linux mit vertrauenswürdigem procfs, eigene lokale Konsole und geschützter
   Projektordner. Die Eingabe ist nur für den berechtigten lokalen Nutzer
   gedacht, nicht als Netzwerk- oder Mehrbenutzerzugang.
2. In der Konsole `pruefen examples/et200l-runner.map.json` eingeben.
   Alternativ den Pfad zur gespeicherten Zuordnung nach dem Leerzeichen
   einsetzen, auch bei Leerzeichen im Pfad **ohne** Anführungszeichen.
   Die Datei muss regulär sein, höchstens 2 MiB, kein Symlink am Endpunkt.
   Die Konsole liest nicht den offenen Browserentwurf.
3. Adressen, Kanalpaare, Zieltext, Meldung zum Null-Eingangsabbild und
   Mehrstationssperre prüfen. Bei einer erneuten Prüfung steht auch dort,
   welchen RAM-Stand die Übernahme ersetzen würde.
4. Nur bei Übereinstimmung direkt als nächsten Befehl die angezeigte Zeile
   `uebernehmen CODE` mit dem aktuellen Code eingeben. Die Konsole liest und
   prüft die Datei nochmals. **Alle Bytes und der gesamte Prüfbericht**
   müssen übereinstimmen. Erst dann ersetzt die Konsole den alten Stand
   in einem Schritt durch Originaldatei und übersetztes V1-Ziel.
   Jede Übernahme erhält eine neue Kennung, auch bei identischem Inhalt.
   Der Einmalcode ist eine Bedienbestätigung, kein Berechtigungsnachweis.
5. `stand` zeigt die Kennung, SHA-256-Prüfsummen, Stationsfolge und den
   tatsächlich im RAM gehaltenen Zieltext, im Beispiel `S9.Q5 := S9.I3;`.
   `vergleichen examples/et200l-runner.map.json` muss zweimal **gleich**
   melden. Die erste Zeile vergleicht die vollständige Datei bytegenau,
   die zweite das neu übersetzte V1-Ziel einschließlich Stationsreihenfolge.
   Verglichen werden die Inhalte, nicht nur Prüfsummen. Kein Vergleich mit
   einem laufenden Gerät.

**Gegenprobe:** Nur in einer Kopie JSON-Leerraum ergänzen und diese Datei
vergleichen: Zuordnungsdatei abweichend, Runner-Ziel gleich. Bei Änderung
von `Lampe := Start;` zu `Lampe := NOT Start;` weichen beide ab. Die Prüfung
zeigt jetzt die EIN-Warnung. Zum Abbrechen `stop` eingeben. Der bisherige
RAM-Stand bleibt erhalten. Auch `stand`, ein Vergleich, eine neue Prüfung,
ein falscher Code oder ein Lesefehler machen die alte Bestätigung ungültig.
Kein Befehl schreibt in die Quelldatei.

**Sitzungsende:** `ende`, EOF oder Prozessabbruch verwerfen den RAM-Stand.
Maximal 4096 Zeichen pro Befehlszeile einschließlich Zeilenende. Bei
abgebrochener oder zu langer Eingabe oder einem Ein-/Ausgabefehler der
Konsole die Sitzung neu starten und erneut prüfen. Eine ausgebliebene
Bestätigung ist kein Beleg für eine erfolgreiche Übernahme. `stop`
bezieht sich nur auf diese Konsole und stoppt **keinen** anderen Prozess.

## RAM-Ziel mit einer lokalen DP-Meldung vergleichen

Nach der [Übernahme](#lokalen-ram-stand-vergleichen) in derselben STOP-Konsole
zum Beispiel `dp-vergleichen Statuskopie.json` eingeben. Den Pfad zur bereits
vorliegenden lokalen [Runner-Meldung](PROFIBUS.md#lokale-runner-meldung-lesen)
auch bei Leerzeichen ohne Anführungszeichen angeben. Kein Browser, Server
oder Export erforderlich. Der Befehl verwirft auch bei Fehler eine offene
Übernahmebestätigung, ändert aber den installierten Stand nicht.

Die Konsole übersetzt die übernommene Zuordnung **aus dem RAM** erneut und
prüft das Ergebnis bytegenau gegen das gehaltene V1-Ziel. Erst danach liest
sie die Meldung einmal. Für das [Beispiel mit S5 und S9](#v1-ziel-mit-der-dp-meldung-vergleichen)
müssen **Stationsfolge** und **Zielprüfsumme** jeweils **gleich** sein.
Selbst beim passenden Hash ergibt die Folge 9, 5 **V1-Ziel: abweichend**.
Die Prüfsumme der Zuordnungsdatei ist nicht die Zielprüfsumme.

Die UTC-Zeit und das aufgerundete Alter beziehen sich auf den Zeitstempel
in der Meldung, nicht auf den Kopierzeitpunkt. Nur reguläre UTF-8-JSON-Dateien
bis 65 536 Byte, kein Symlink am Endpunkt. Bei fehlendem `target_sha256`,
ungültigen Daten, Zeitstempel in der Zukunft oder Alter ab 3000 ms beim Lesen
ist der Vergleich **nicht bestätigt**. Eine alte Kopie bleibt alt. Die
Terminalausgabe aktualisiert sich nicht und belegt keinen späteren Zustand.

**STOP** bezeichnet nur die Konsole. Die Angabe zu freigegebenen Sollausgängen
gibt getrennt das Feld `active` zur Meldezeit wieder. Das Ziel kann auch im
Nullbetrieb oder nach Abschluss passen. Weder RUN noch sichere Abschaltung,
physische Rückmeldung oder Herkunft sind damit nachgewiesen. Nur geschützte
lokale Dateien verwenden: Die Meldung ist nicht authentifiziert.

## Stand mit dem ST-Original vergleichen

**Gespeicherte Zuordnung:** Im Projektordner ausführen. Die letzte Datei
kann auch ein Browserexport sein. Es wird keine neue Datei angelegt.

```sh
python3 -B runner_preview.py --original-vergleichen examples/symbolik.json \
  e680230aa028b366bee00b962235d078471aa692371f1ba0bb38b46bccea5809 \
  examples/et200l-runner.bus.json examples/et200l-runner.links.json examples/et200l-runner.map.json
```

Exitcode **0** bedeutet gleicher Gesamtstand, **2** eine festgestellte
Abweichung, **1** keine Bestätigung (z. B. falscher Sollhash oder ungültige
Zuordnung). Die SHA-256 im Bericht bezeichnet die tatsächlich gelesene
Zuordnungsdatei. Für das ST-Original gelten derselbe separate Sollhash und
dieselben Eingabegrenzen wie [beim Erstellen](#zuordnung-aus-dem-st-original-erstellen).
Die Prüfung vergleicht die gelesenen Stände; Dateien währenddessen nicht ändern.

**Übernommener Stand:** Nach der [Übernahme in der STOP-Konsole](#lokalen-ram-stand-vergleichen)
diese Zeile eingeben:

```text
original-vergleichen examples/symbolik.json e680230aa028b366bee00b962235d078471aa692371f1ba0bb38b46bccea5809 examples/et200l-runner.bus.json examples/et200l-runner.links.json
```

Bei diesem Befehl Pfade mit Leerzeichen einzeln in Anführungszeichen setzen.
Die Konsole prüft den RAM-Stand einschließlich des dort gehaltenen V1-Ziels,
ohne die früher übernommene Datei erneut zu öffnen. Maßgeblich sind die
angezeigte Standkennung und der Bericht, nicht der Exitcode der Sitzung.
Auch ein abgelehnter Vergleich verwirft eine offene Übernahmebestätigung.
Er ändert weder den installierten Stand noch eine Datei und startet nichts.

Beide Wege prüfen die zwei Zuordnungen vollständig und vergleichen **ST-Entwurf**,
**Festplan**, **Bindungen** und **Runner-Ziel** getrennt. Nur vier Treffer
ergeben **Gesamtstand: gleich**. JSON-Einrückung und Reihenfolge der Objektfelder
sind unerheblich, Listenreihenfolge und ST-Text zählen. Anders als bei
`vergleichen PFAD` ist dies kein Bytevergleich der Zuordnungsdateien.

**Gegenprobe:** In Kopien von Festplan und Linkliste die Stations-ID 2
auf 42 ändern (im Plan nur das Feld `id`, in beiden Links `stationId`).
Adresse 9 und Master 2 bleiben unverändert. Gegen die ursprüngliche Zuordnung
sind jetzt Festplan, Bindungen und Gesamtstand abweichend, ST-Entwurf und
Runner-Ziel gleich. Das ist keine Prüfung eines angeschlossenen Geräts.

## V1-Datei aus dem RAM exportieren

Der Export ist ein eigener Schritt **nach** der bestätigten Übernahme.
Er schreibt nur das V1-Ziel des festen Runners. Weder der Simulator noch
ein anderer Prozess lädt oder startet es dadurch.

1. Vor dem Start der Konsole einen **neuen**, eigenen Zielordner mit Modus
   0700 anlegen, außerhalb von Quellcode, Archiven und Betriebsverzeichnissen.
   Für eine vorübergehende lokale Probe in der Shell:
   `ziel=$(mktemp -d --tmpdir 'sentinel-v1.XXXXXXXX') && echo "$ziel"`.
   Nur bei Erfolg fortfahren. Erforderlich sind Linux, vertrauenswürdiges
   procfs und ein Dateisystem mit `O_TMPFILE` und Hardlinks.
2. Wie oben die Zuordnung prüfen und übernehmen. Mit `stand` Zieltext,
   Stationsfolge und **Runner-Ziel SHA-256** kontrollieren. Danach in der
   Konsole eingeben: `exportieren STAND ORDNER`. Für `STAND` die
   **vollständige 32-stellige RAM-Kennung** einsetzen, nicht den
   Übernahmecode oder die Prüfsumme. Für `ORDNER` den ausgegebenen Pfad
   einsetzen, nicht den Variablennamen. Je ein Leerzeichen als Trenner,
   keine Anführungszeichen. Innere Leerzeichen im Pfad sind erlaubt.
3. Die Konsole übersetzt die gespeicherten **RAM-Bytes** erneut, prüft über
   den V1-Decoder und vergleicht das Ergebnis bytegenau mit dem übernommenen
   Ziel. Änderungen oder Löschen der ursprünglichen Zuordnungsdatei wirken
   nicht auf den Export. Eine noch offene Übernahme sperrt den Export und
   wird verworfen. Auch eine erneute Übernahme desselben Projekts macht
   die vorige RAM-Kennung ungültig.
4. Bei Erfolg stehen nach dem Bericht **runner-v1.json neu angelegt** und
   der Hinweis auf die fehlende Gerätefreigabe. Die Datei enthält ausschließlich
   `addresses`, `program` und `version` als kompaktes UTF-8-JSON, ohne
   zusätzliche Schlusszeile. Nach `ende` in derselben Shell prüfen:
   `sha256sum -- "$ziel/runner-v1.json"`. Erwartet wird **Runner-Ziel
   SHA-256**, für das Beispiel der [oben angegebene Hash](#v1-ziel-mit-der-dp-meldung-vergleichen),
   nicht der Hash der Zuordnungsdatei. Die Datei bleibt nach Sitzungsende erhalten.

**Gegenprobe:** Ein zweiter Export in denselben Ordner muss mit
„existiert bereits“ scheitern und die Datei unverändert lassen. Die Konsole
legt das Ziel erst nach Synchronisierung und Rücklesen unter einem neuen Namen
an (0600), ersetzt keinen bestehenden Eintrag und prüft anschließend nochmals
Datei und Ordner. Das ist keine Sperre gegen parallele Änderungen. Nur einen
eigenen, nicht gleichzeitig bearbeiteten Ordner verwenden.

Nach einer Exportablehnung bleibt der RAM-Stand erhalten. Der Prozess meldet
bei `ende` oder EOF dann Exitcode 1, auch nach einer späteren erfolgreichen
Korrektur. Bei unklarer Veröffentlichung oder Konsolenausfall endet die
Sitzung sofort. **Die Datei kann bereits existieren.** Auch eine teilweise
ausgegebene Meldung ist keine Bestätigung. Nicht automatisch wiederholen,
löschen oder starten; zuerst das Ziel prüfen.

Offline-Nachweis: `python3 -B -m unittest tests.projects.test_runner_service tests.projects.test_runner_export`.
Die Konsole führt keinen Scan aus. Die Tests laden das Ergebnis separat im
STOP und prüfen am Speicherbus unter anderem `0 → 65535 → 32769 → 0` als
berechnete Wörter bei durchgehend null gesendeten Sollwörtern. Die Rust-Variante
benötigt den [lokal gebauten Scankern](RUST.md).

## Exportiertes Ziel offline prüfen

Nach dem Export des Beispiels aus `examples/et200l-runner.map.json` in
derselben Shell den Wert **Runner-Ziel SHA-256** aus dem zuvor geprüften
RAM-Stand verwenden. Nicht aus der jetzt vorliegenden Datei ableiten:
Sonst würde auch ein versehentlich ausgetauschtes Ziel zu sich selbst passen.

```sh
python3 -B dp_runner.py "$ziel/runner-v1.json" --check-target \
  --expected-target-sha256 9a9288d6dd0c5066263d31e063b1c6f1d7b687e9b0a66da09f278c4c1d7ea29c
```

Erwartet: **V1-Ziel stimmt überein**, STOP, Stationen **5, 9**, derselbe
Hash und Exitcode 0. Für die Gegenprobe nur die erste Ziffer des
vorgegebenen Werts von `9` auf `8` ändern: **V1-Ziel weicht ... ab**,
Exitcode 2. Beide Aufrufe lassen die Datei und eine etwaige Startsperre
unverändert. Kein Port, kein Scan, keine Statusmeldung.

Anders als `sha256sum` prüft der Runner das [geladene Ziel](PROFIBUS.md#geladenes-v1-ziel):
JSON-Einrückung und Zeilenendungen im ST dürfen sich unterscheiden.
Die Prüfung gilt nur für diesen Aufruf. Sie überträgt keinen Stand und
gibt keinen späteren Start frei. Für einen separat freigegebenen Buslauf
den [Sollwert erneut vorgeben](PROFIBUS.md#v1-ziel-vor-dem-start-prüfen).

## Zieltext offline prüfen

Für den **gespeicherten** Entwurfsstand im Projektordner:

```sh
python3 -B runner_preview.py < examples/et200l-runner.map.json
```

Für den eigenen Stand die Beispieldatei durch den Pfad zum überprüften
Download ersetzen. Das Werkzeug liest UTF-8 von der Standardeingabe.
Es hat keinen Zugriff auf spätere Änderungen im Editor oder auf den
installierten Dienststand. Es öffnet keinen Bus, schreibt keine Projektdatei
und startet keine Laufzeit. Den Bericht nicht als V1-JSON verwenden.

Das Beispiel ergibt die DP-Adressen `5, 9` in Planreihenfolge (auch die
unbenutzte Station 5 bleibt enthalten), die zwei obigen Kanalpaare und
`S9.Q5 := S9.I3;`. Bei Eingangswörtern 0 sind alle Sollausgänge AUS.
Die Mehrstationsmeldung bedeutet: **Reale Nichtnull-Ausgaben bleiben
gesperrt.** Auch ein Einzelstationsplan ist keine Schaltfreigabe.

Prüfumfang: mindestens eine zustandslose BOOL-Ausgangszuweisung, keine
lokalen Variablen, Bausteine oder Grafiken. Jeder verwendete Operand benötigt
ein eindeutiges Symbol mit einem expliziten Link. Auch eine direkte Adresse
wie `S5.I0` wird nur über den passenden Symboltabelleneintrag übersetzt.
Ein unbenutztes Symbol darf frei bleiben, eine unbenutzte Bindung ist ein
Fehler. Mehrfaches Schreiben desselben Ausgangs ist nicht zulässig.
Der Übersetzer arbeitet auf den kompilierten Ausdrücken statt auf Texttreffern.
Er prüft den erzeugten V1-Stand mit dem echten Projektdecoder des Runners
(64 KiB) und vergleicht Stationsfolge, Ausgänge und Operatoren samt
Eingangsreferenzen mit der übersetzten Quelllogik.

Gegenproben in einer Kopie:

- `Lampe := NOT Start;` ergibt die Warnung **bereits EIN: S9.Q5**.
  Sie bezieht sich nur auf das rechnerische Null-Eingangsabbild, nicht auf
  die reale Anfahrsequenz, Kontakte oder elektrische Rückmeldungen.
- Den Start-Link entfernen, die Stations-ID 2 mit der Adresse 9 verwechseln,
  den Master auf 0 ändern oder `Lampe := ;` einsetzen. Jeder Fall muss die
  Vorschau ablehnen. Bei Prüffehlern: Exit 1, Diagnose auf stderr und
  kein Zieltext auf stdout. Bei Erfolg: Exit 0 und UTF-8-Bericht auf stdout.

## Dateivertrag und Tests

`sentinel-runner.map.json` ist striktes UTF-8-JSON bis 2 MiB. Genau die Felder
`format: "sentinel-runner-map"`, `version: 1`, `plan`, `project`, `links`:
`plan` ist ein vollständiger Runner-Busplan V2; `project` enthält genau
`addresses`, `program` und `symbols` (1–256), ohne ST-Dateiversion. Das
entsprechende V2-ST-Projekt darf serialisiert höchstens 64 KiB belegen.
Bis zu 256 Links der Form
`{"stationId":2,"port":"I","bit":3,"symbol":"Start"}` sind möglich,
auch ein leerer oder unvollständiger Entwurf. Die gemeinsame Prüfung von
Plan und ST vergleicht validierte Inhalte, einschließlich Listenreihenfolge,
Symbolschreibung und Text ab Editor-Schnittstelle. Der Editor vereinheitlicht
Zeilenenden bereits vor der Übergabe. Die Reihenfolge von JSON-Objektfeldern
ist unerheblich. Doppelte Schlüssel sind unzulässig.

Die Datei kann weder vom DP-Runner noch vom Live-Prüfstand als Projekt
gestartet werden. Es gibt keine automatische Verbindung zum Prüfstand mit
Master 0 und keine Aussage über zulässige reale Ausgänge.

Offline-Tests: `node --test tests/web/runner-map.test.cjs tests/web/runner-map-panel.test.cjs`
und `python3 -B -m unittest tests.services.test_engineering tests.projects.test_runner_preview tests.projects.test_runner_original tests.projects.test_runner_service tests.services.test_runner_preview_service tests.profibus.test_hardware_report`
(Asset-Auslieferung und Prüfanfragen im Speicher ohne Listener).
