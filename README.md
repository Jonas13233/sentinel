# SENTINEL

SENTINEL soll einen Raspberry Pi 4 zur programmierbaren Steuerung für dezentrale Siemens-ET-200L-Stationen machen. Der Pi führt die Steuerlogik aus; die Stationen liefern digitale Eingänge und schalten Ausgänge über PROFIBUS-DP. Eine separate Siemens-CPU ist dafür nicht vorgesehen.

## Geplanter Aufbau

- **Browser:** Projektbaum, ST-Arbeitsblatt, Symboltabelle, ST-Diagnose und Stationsstatus für den Simulator.
- **Laufzeit auf dem Pi:** Eingänge einlesen, Steuerprogramm ausführen, Ausgänge übertragen. Der Zyklus soll unabhängig vom Browser laufen.
- **Mehrere Stationen:** Jede Station erhält eine eindeutige Busadresse. Im Simulator benennen BOOL-Symbole ein Ein- oder Ausgangsbit einer Station.
- **Diagnose:** RUN/STOP, Zykluszeit und Busstatus je Station anzeigen. Ein befohlener Ausgangswert ist keine physische Rückmeldung eines Aktors.

## Simulator starten

Python 3, keine Zusatzpakete. Im Projektverzeichnis:

    python3 -m unittest -v
    python3 server.py

Im Pi-Browser http://127.0.0.1:8080 öffnen. Von einem anderen Rechner:
`ssh -N -L 8080:127.0.0.1:8080 BENUTZER@PI`, dann dieselbe lokale URL öffnen.
Standard ist Loopback. Für direkten Zugriff von Geräten im **vertrauenswürdigen Heimnetz**
stattdessen `python3 server.py --bind <IPv4-Adresse-des-Pi>` starten und
`http://<IPv4-Adresse-des-Pi>:8080` öffnen (kein Tunnel nötig). Der Simulator hat
keine Benutzeranmeldung: Erreichbare Clients können den Simulationszustand ändern.
Keine Portweiterleitung am Router einrichten.

## Ein Programm ausprobieren

In STOP dieses Programm in den Editor übernehmen und speichern:

    S5.Q0 := S5.I0;
    S6.Q1 := NOT S5.I0;

RUN wählen und den simulierten Eingang S5.I0 umschalten. Im nächsten Zyklus
folgt S5.Q0 dem Eingang, S6.Q1 verhält sich umgekehrt. STOP setzt alle
Sollausgänge auf null. Die Anzeige in ms misst die Rechenzeit eines Durchlaufs;
die Laufzeit taktet ungefähr alle 50 ms, unabhängig von geöffneten Browsern.

Der Editor unterstützt boolesche Zuweisungen mit Semikolon, Eingänge I0–I15,
Ausgänge Q0–Q15, TRUE, FALSE, NOT, AND, XOR, OR, Klammern und Kommentare
wie `(* Freigabe *)`. Beispiel: `S6.Q0 := S5.I0 AND NOT S6.I1;`.
Das ist **kein vollständiges IEC‑61131‑3‑ST**.
Der grafische Logik-Assistent verknüpft zwei Eingänge mit einem Gatter,
zeigt die Vorschau und fügt die daraus erzeugte Anweisung ausschließlich
dem Entwurf hinzu. Er startet keine Steuerung.

## Symbolik und ST-Diagnose ausprobieren

1. Im Simulator **STOP** wählen und über **JSON als Entwurf importieren**
   [`examples/symbolik.json`](examples/symbolik.json) öffnen. Der Import ersetzt
   den Entwurf, nicht das gespeicherte Projekt. In der Symboltabelle stehen
   `Start` für `S5.I0` und `Lampe` für `S5.Q0`.
2. **ST prüfen** wählen: Der Entwurf ist gültig. Im ST-Arbeitsblatt `Start`
   durch `Unbekannt` ersetzen und erneut prüfen: Die ST-Diagnose meldet einen
   Fehler in Zeile 1. `Start` wiederherstellen und **Projekt speichern** wählen.
3. **RUN** wählen und im E/A-Monitor `S5.I0` ein- und ausschalten. Der
   simulierte Sollausgang `S5.Q0` folgt dem Eingang, ebenso die BOOL-Werte der
   gespeicherten Zuordnungen in der Symboltabelle. **ST prüfen** funktioniert
   auch in RUN, ohne das Projekt zu speichern oder den Zyklus anzuhalten.
   Zum Schluss **STOP** wählen: Der Sollausgang geht auf 0.

Symbole und direkte Adressen können im selben ST-Programm stehen. Symbole
müssen dem ASCII-Muster `[A-Za-z_][A-Za-z0-9_]*` entsprechen und ohne Beachtung
von Groß-/Kleinschreibung eindeutig sein. ST-Schlüsselwörter und Namen wie `S5`
(`S` gefolgt von Ziffern) sind reserviert. Jede Signaladresse (Station, Port,
Bit) darf nur einmal in der Symboltabelle vorkommen. Wie bei direkten Adressen
sind `I`-Symbole nur lesbar und `Q`-Symbole nur als Zuweisungsziel erlaubt.

## Projektverwaltung und Neustart

Stationen haben eindeutige Adressen von 0 bis 125; die 2 ist für den Master
reserviert. Stationsadressen, Programm und Symbole werden gemeinsam in STOP gespeichert.
Eine erfolgreiche Speicherung ersetzt atomar `data/project.json` (alternativ:
`--project PFAD`). Export und Import verwenden dasselbe JSON-Format. Nach einem
Serverneustart bleibt das Projekt erhalten, der Simulator startet in STOP mit
leeren E/A-Abbildern. Ein Browser-Reload stoppt den Zyklus nicht.

JSON-Projekte ohne Symbole bleiben unverändert in Version 1 (`version`,
`addresses`, `program`). Projekte mit Symbolen verwenden `version: 2` und
zusätzlich `symbols`, z. B. `[{"name":"Start","address":5,"port":"I","bit":0}]`.
`port` ist `I` oder `Q`, `bit` liegt zwischen 0 und 15.

### Simulator-API

- `GET /api/state` und POST-Antworten, die den Zustand liefern, enthalten bei
  vorhandenen Symbolen `symbols`; sonst darf das Feld leer sein oder fehlen.
- `POST /api/project` speichert in STOP mit
  `{addresses, program, symbols, expected: {addresses, program, symbols}}`.
  `expected` ist der erwartete bisherige Projektstand für die Konfliktprüfung.
  Fehlendes `symbols` in alten Anfragen zählt als leere Liste.
- `POST /api/mode` mit `{mode: "RUN", expected: {addresses, program, symbols}}`
  vergleicht den erwarteten mit dem gespeicherten Projektstand unter derselben
  Sperre (`lock`), die auch den Moduswechsel schützt. Bei Abweichung antwortet der Server mit HTTP 409,
  ohne den Modus zu ändern. Ältere RUN-Anfragen ohne `expected` funktionieren
  weiterhin nur bei Projekten ohne Symbole. `{mode: "STOP"}` bleibt jederzeit
  ohne `expected` möglich.
- `POST /api/program` akzeptiert in `expected` den vollständigen bisherigen
  Projektstand `{addresses, program, symbols}`. Nur bei symbolfreien V1-Projekten
  ist wie bisher auch der bisherige ST-Text als `expected` zulässig. Bei Projekten
  mit Symbolen antwortet der Server auf eine reine ST-Erwartung mit HTTP 409.
- `POST /api/validate` prüft `{addresses, program, symbols}` schreibgeschützt
  in STOP und RUN. Das Prüfergebnis kommt als HTTP 200 mit `valid` (Boolean)
  und `diagnostics` (Liste). Jeder Eintrag enthält `message` (Text) und
  `field` (`program`, `symbols`, `addresses` oder `project`), bei verfügbarer
  Position auch `line` und `column`. Positionen sind 1-basiert und zählen
  Unicode-Codepoints im LF-normalisierten Editortext. Die Prüfung kann beim
  ersten Fehler enden.

## Heimnetz-Betrieb als Benutzerdienst

Für einen Checkout unter `~/SENTINEL`, ohne Root-Rechte:

    mkdir -p ~/.config/systemd/user ~/.config/sentinel
    cp deploy/sentinel-web.service ~/.config/systemd/user/
    echo SENTINEL_BIND=192.168.1.130 > ~/.config/sentinel/web.env
    systemctl --user daemon-reload
    systemctl --user enable --now sentinel-web.service

IP vorab an die eigene Netzwerkkarte anpassen. DHCP-Reservierung empfohlen.
Status und Protokoll: `systemctl --user status sentinel-web` und
`journalctl --user -u sentinel-web`. Ohne systemd-Linger startet der Dienst
mit der Benutzer-Sitzung, nicht zwingend schon beim Booten ohne Anmeldung.
Zum Abschalten: `systemctl --user disable --now sentinel-web`.

## Simulation und realer Bus

RUN im Projekteditor startet **nur die Simulation**. Über den Link
**Separaten Hardware-Prüfstand öffnen (HTTPS)** ist der separat laufende Dienst auf Port 8443
erreichbar. Er erkennt reale Stationen per PROFIBUS-Diagnose und kann am
bestätigten Prüfstand genau einen Schütztest ausführen. Editorprogramme werden
nicht automatisch auf den Bus übertragen. Symboltabelle, V2-Import und
Entwurfsprüfung ändern weder reale Hardware noch den separaten Bus-Runner.
Für das Symbolik-Beispiel den Hardware-Prüfstand nicht öffnen; es sind weder
Hardware noch neue externe Abhängigkeiten nötig. Details: [LIVE.md](LIVE.md).
Kein Internet-Portforwarding, kein Hardware-Autostart und keine Eignung als
sicherheitsgerichtete Steuerung. Vorgehen am Prüfstand: [PROFIBUS.md](PROFIBUS.md).

## Abnahmetests

- `python3 -m unittest -v`: Parser, E/A-Zyklen, STOP, Projektdateien,
  Konfliktbehandlung und Runner-Fehlerpfade. Mit pyprofibus 1.13 und pySerial
  im Interpreter zusätzlich DPM1 mit zwei virtuellen ET 200L auf einer
  rein emulierten seriellen Leitung (keine echten Geräte).
- Gezielt `python3 -m unittest -v test_engineering`: Symbolik,
  Projektformate und Validierungs-API.
- `node --test logic-builder.test.cjs`: grafischer Assistent.
- `node --test engineering-ui.test.cjs`: Projektverwaltung und Bedienabläufe im Simulator.
- `node --test st-editor.test.cjs`: ST-Editor.
- Optional `node browser-smoke.cjs` mit installiertem jsdom 26 im Node-Modulpfad:
  headless DOM-Test gegen einen temporären Loopback-Server, ohne Schreibzugriff
  auf das laufende Webprojekt.
