# Rezepte im Simulator

Hier geht es um den Engineering-Simulator. Im **getrennten** HMI-Dienst
steht derselbe Editor [unterhalb des HMI-Bilds](HMI-DIENST.md#rezepte-auf-der-bedienseite).
Dort gilt die eigene HMI-Rezept-API mit Rollenprüfung und Einzelangebot je Abruf.
Das Einschalten eines Dienstes erteilt keine Freigabe für den anderen.

Ein Rezept ist ein benannter Satz von Sollwerten für **alle symbolischen BOOL-Eingänge** eines V2-ST-Projekts. **Rezepte** ist eine eigene Seite im Projektbaum, kein Element des [HMI-Bilds](HMI.md). Ohne Freischaltung lassen sich Rezepte lokal im Browser bearbeiten, importieren und herunterladen. Das allein ändert weder das ST-Projekt noch den Simulatorzustand.

## Beispiel: vom Import zur Übernahme

Für diese manuelle Probe einen separaten Simulator und eine Arbeitskopie verwenden, nicht das laufende Projekt. Wenn Port 8080 belegt ist, die Probe nicht parallel starten. Im Projektverzeichnis:

```sh
probe_dir=$(mktemp -d ./rezepte-demo.XXXXXX) &&
  cp examples/symbolik.json "$probe_dir/project.json" &&
  python3 -B server.py --bind 127.0.0.1 --local-recipes --project "$probe_dir/project.json"
```

1. Im Browser `http://127.0.0.1:8080` öffnen. Der Simulator startet in **STOP** und lädt das V2-Projekt. `Lampe := Start;` verbindet `Start` (`S5.I0`) mit dem simulierten Sollausgang `Lampe` (`S5.Q0`). Kein erneutes Speichern ist nötig.
2. Im Projektbaum **Rezepte** öffnen. Unter **Rezeptdatei auswählen** [`examples/symbolik.recipes.json`](../examples/symbolik.recipes.json) auswählen. Die Importvorschau zeigt die Projektbindung und die enthaltenen Rezepte: **Ruhe** (`Start = FALSE`) und **Startsignal** (`Start = TRUE`). **Datei lokal übernehmen** übernimmt sie nur in den Browser; **Import abbrechen** lässt den bisherigen lokalen Stand unverändert.
3. **Startsignal** auswählen, auf einen frischen STOP-Stand warten und **Übernahme vorprüfen** wählen. Die Tabelle zeigt Name und Adresse jedes benannten Eingangs und **Alt (GET) → Neu (Rezept)**, hier zunächst `FALSE → TRUE`. Gleiche Werte sind als **Unverändert** gekennzeichnet. Die Vorprüfung sendet noch keinen Auftrag.
4. Erst **Im Simulator übernehmen** sendet den Auftrag. Bei Erfolg meldet die Seite **Serverantwort: … im STOP bestätigt**. Das ist keine neue Istwertabfrage. Bis zum nächsten passenden frischen GET bleiben die Zahlen im E/A-Monitor unbestätigt und die Eingangsbuttons gesperrt. Der GET bestätigt das dann aktuelle Eingangsabbild, nicht zwingend die gerade geschriebenen Rezeptwerte: Eine andere Bedienung kann die Eingänge inzwischen geändert haben. Der Simulator bleibt in STOP; die Übernahme setzt keinen Ausgang und führt keinen Zyklus aus.
5. Erst wenn anschließend **RUN (Start)** separat gewählt wird, verarbeitet das Programm den Eingang. Beim Beispiel folgt der simulierte Sollausgang `S5.Q0` im RUN dem gesetzten `Start`. Für die Gegenrichtung wieder separat **STOP** wählen, dessen Bestätigung abwarten und **Ruhe** erneut vorprüfen und bestätigen. Nach der Probe den gestarteten Simulator mit `Ctrl+C` beenden; anschließend kann die Arbeitskopie entfernt werden.

## Rezepte lokal bearbeiten

- **Rezept anlegen** bindet die erste Rezeptdatei an den aktuellen V2-ST-Entwurf mit mindestens einem Eingangssymbol. Name eingeben und die Checkboxen neben Symbol und Adresse setzen (`markiert = TRUE`, `nicht markiert = FALSE`). **Rezept lokal speichern** übernimmt nur den Browserentwurf. **Rezept bearbeiten** erlaubt auch das Umbenennen; **Rezept löschen** fragt nach, bevor es den lokalen Eintrag entfernt.
- **Neue Rezeptdatei zum ST-Entwurf** erstellt eine neue Bindung erst nach bestätigtem Ersetzen. Eine importierte Datei mit abweichender Bindung bleibt lokal editierbar, wird aber nicht automatisch umgebunden. Der eingebettete ST-Text wird weder geladen noch ausgeführt. Beim Ersetzen eines bestehenden lokalen Satzes oder Verwerfen offener Änderungen fragt die Oberfläche nach.
- **Rezeptdatei herunterladen** bietet `sentinel.recipes.json` an. Das ist keine Speicherbestätigung und hebt den Schutz vor Verlust beim Verlassen der Seite nicht auf. Es gibt keine automatische Ablage oder Wiederherstellung; nach dem Neuladen die Datei bewusst erneut auswählen und übernehmen.

Die UTF-8-JSON-Datei (bis 1 MiB) enthält genau `format: "sentinel-recipes"`, `version: 1`, `project` mit `addresses`, `program` und `symbols` sowie `recipes` mit 1–32 Einträgen. Der Projektstand unterliegt derselben V2-Prüfung und 64-KiB-Speichergrenze wie im [HMI-Dateimodell](HMI.md#bilddatei-und-lokale-tests). Relevant sind der exakte ST-Text, die Stations- und Symbolreihenfolge und die Symbolschreibweise. Rezeptnamen haben 1–48 Unicode-Codepoints ohne Rand-Leerraum, Steuerzeichen, Zeilenwechsel oder isolierte Surrogate und sind unabhängig von Groß-/Kleinschreibung eindeutig. Jeder Eintrag enthält `name` und `values`: alle `I`-Symbole exakt einmal in Projekt-Reihenfolge und mit exakt geschriebenem `name` sowie echtem JSON-BOOL `value`. `Q`-Symbole dürfen im Projekt stehen, nicht in der Werteliste; direkte Operanden sind keine Rezeptwerte. Zusatzfelder, doppelte JSON-Schlüssel, ungültiges UTF-8 und zu tiefe Strukturen werden abgewiesen.

## Wann eine Übernahme möglich ist

- **Standardmäßig aus.** `--local-recipes` verlangt beim Start ausdrücklich `--bind 127.0.0.1`. Die Übernahme gehört nur zum Simulator, nicht zum LAN-, Live-, Hardware- oder PROFIBUS-DP-Pfad. `--local-alarms` ist davon unabhängig; keine der beiden Optionen aktiviert die andere.
- Nur im bestätigten **STOP** ohne Scanfehler am exakt passenden, aktiven symbolischen V2-ST-Projekt mit mindestens einem `I`-Symbol. Ein ungespeicherter abweichender ST-Entwurf, ein Graphprojekt oder ein nicht bestätigter Zustand reicht nicht. Ohne passende Freischaltung oder Browser-Bridge bleibt der lokale Editor verfügbar.
- Beim Bestätigen wird der aktuelle Stand erneut geprüft. Ein lückenloser frischer Folgeabruf mit gleichem Inhalt kann die Vorprüfung erhalten. Änderungen oder Bestätigungslücken, etwa durch Entwurfsänderung, Import, RUN, Projektwechsel, Offline oder Ausblenden der Seite, machen eine neue Vorprüfung nötig. Ein noch laufender GET kann den Schreibauftrag bereits im Browser ablehnen.
- Bei einer laufenden Anfrage ist keine zweite Rezeptübernahme möglich; **STOP** bleibt separat bedienbar und hat Vorrang. Bei Fehler, Timeout oder nicht passender Antwort lautet das Ergebnis **unbestätigt**. Der Auftrag könnte serverseitig bereits angekommen sein. Der Browser übernimmt aus einem unbestätigten POST keine Werte, löst keine weiteren Eingabeänderungen aus und wiederholt den POST nicht stillschweigend. Ein späterer, maßgeblicher GET darf den aktuellen Stand auch mit derselben weiterhin gültigen Epoche wieder anzeigen. Erst seine Istwerte prüfen und bei Bedarf neu vorprüfen und bestätigen.

## API und Abgrenzung

Der freigeschaltete Server verlangt Loopback (`127.0.0.1`) als Bind- und Peer-Adresse und prüft den `Host`. Für `POST /api/recipe` ist zusätzlich genau ein passender `Origin` erforderlich. Das ist keine Benutzeranmeldung, Rolle oder Anlagenfreigabe. `GET /api/state` liefert den lokalen Clients nur für den passenden STOP-Stand ein `recipe_token` (32 kleine Hexzeichen). Es ist an Runtime und `run_epoch` gebunden, nicht an einen Benutzer. Erfolgreiche Eingabe- und Modusbefehle (auch gleiche Eingabewerte), Projektersatz, STOP, Scanfehler und eine Rezeptübernahme entwerten die bisherige Bestätigung.

`POST /api/recipe` nimmt höchstens 1 MiB striktes UTF-8-JSON entgegen: `expected` ist der exakte V2-Projektstand (`addresses`, `program`, `symbols`), dazu kommen `run_epoch`, `recipe_token`, `inputs` (vollständiges erwartetes Eingangsabbild als Liste `{address, inputs}` in Stationsreihenfolge mit 16-Bit-Ganzzahlen) und `values` (die vollständige Liste `{name, value}` aus dem Rezept). Der Server prüft unter seiner Sperre aktiven Dienst, Projekt, STOP, Bestätigung und vollständiges Abbild. Dann setzt er nur die benannten Eingangsbits durch einen atomaren Austausch des Eingangsabbilds. Nicht benannte Bits, andere Stationswörter, Ausgänge, Modus, STOP-Generation und RETAIN bleiben unverändert. Bei `400` (ungültige Anfrage), `403` (nicht zugelassen) oder `409` (Stand veraltet/Konflikt) wird das Rezept nicht angewendet. `503` kann etwa beim Herunterfahren oder beim Fehlschlagen der Vorbereitung der neuen Epoche auftreten.

`200` liefert den vollständigen Zustand mit neuer `run_epoch`, auch wenn sich kein Bit geändert hat, aber kein neues Rezept-Token. Die Browser-Bridge bestätigt nur eine passende Antwort mit STOP, neuem gültigem Epochenwert, identischem Projekt und erwartetem Eingangsabbild. Für die Browseranzeige nach einem Rezept-POST gelten drei Regeln:

1. Solange der E/A-Monitor unbestätigt ist (z. B. `I0: —`), sind die Eingangsbuttons gesperrt. Auch der Klickhandler prüft die Sperre und sendet keinen Eingabeauftrag. RUN und STOP ändern sich dadurch nicht.
2. Nach bestätigtem Erfolg ist die vor dem Klick gültige Epoche abgelöst. Die Freigabe wartet nicht zwingend auf die POST-Epoche: Ein frischer maßgeblicher GET darf den aktuellen Monitor auch nach externem STOP oder Projektwechsel mit einer anderen gültigen, nicht abgelösten Epoche freigeben (selbst bei identischem Projektinhalt), ebenso nach externem Moduswechsel, etwa in RUN. Er bestätigt nur den aktuellen Zustand, keinen früheren Rezeptstand. Bei neuem Projekt bleiben Konfliktprüfung, Behandlung eines abweichenden Entwurfs und Alarmbindung unverändert.
3. Ein GET mit der eindeutig abgelösten Epoche gibt weder Monitorwerte noch einen frischen HMI-/Rezept-Snapshot oder ein `recipeToken` frei. Bis zur neuen Bestätigung dürfen auch alle anderen vom Monitor als zu alt abgelehnten GETs keine frischen HMI-/Rezeptwerte oder `recipeToken` freigeben. Ein neues Rezept-Token liefert nur ein passender GET in geeignetem STOP.

Die Browser-Bridge merkt sich bis zu 32 Epochen, die tatsächlich durch erfolgreiche Rezept-POSTs abgelöst wurden. Sie speichert dafür nur Epochenkennungen, keine vollständigen Zustände. Nach den Übernahmen A→B und B→C kann ein frischer GET für C den aktuellen Stand wieder bestätigen. Auch danach dürfen verspätete GETs aus A oder B weder Monitorwerte noch den HMI- oder Rezept-Snapshot aktualisieren noch ein Rezept-Token liefern. Das ist ein begrenzter Schutz: Für nicht (mehr) gespeicherte Epochen bietet die Liste keine Garantie. Die übrigen Prüfungen und die Graphlogik bleiben unverändert. Der Schutz löst keine zusätzlichen POSTs aus und ändert das RUN-/STOP-Verhalten nicht.

Mit `--local-recipes` brauchen **alle** RUN-Aufträge die aktuelle `run_epoch`, auch für V1 und V2. Alte ST-Clients ohne Epochenfeld erhalten dann `409` (vorausgesetzt die übrige RUN-Anfrage passt); ohne Opt-in gelten die bisherigen ST-Regeln. STOP braucht nie eine Epoche; bestehende Aufrufe brauchen kein Rezept-Token.

## Lokale Tests

Im Projektverzeichnis, ohne Server oder Geräte:

```sh
python3 -B -m unittest tests.services.test_recipes
node --test tests/web/recipe-model.test.cjs tests/web/recipes.test.cjs tests/web/recipe-host.test.cjs
```

Die Prüfpunkte sind Dateimodell und Beispielbindung, Editor und Vorprüfung, Browser-Schreibpfad sowie Servervalidierung, atomare Bitübernahme und Epochenwechsel. Prüffälle für `tests/web/recipe-host.test.cjs` sind die Sperre im Eingangs-Klickhandler und die Freigabe bzw. Ablehnung von GETs bei Epochenwechseln, einschließlich verspäteter GETs aus A und B nach Bestätigung von C. Das sind lokale Browser-Tests mit simulierten Antworten, keine Prüfung externer Zugriffe. Die Browser-Schritte oben sind eine separate manuelle Probe.
