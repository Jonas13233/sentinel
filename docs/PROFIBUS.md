# ET 200L am Prüfstand

Diese Seite beschreibt die lokale DP-CLI `dp_runner.py`. RUN/STOP im
**Simulationseditor** startet oder stoppt keinen Hardwarelauf. Der Simulator
hat keine Web-Route zum Schalten realer Ausgänge; seine Hardwarediagnose liest
nur die lokale Statusdatei. Der separate HTTPS-Live-Prüfstand auf Port 8443
hat dagegen eigene Bedienelemente für seinen fest verdrahteten Schütz-Prüfpfad.
Er nutzt `Runtime.scan()` für das feste Prüfstandsprofil, aber nicht den
DP-Runner: Der Live-Dienst verwendet fest Master 0 statt Master 2 und startet
nur aus seinem separat [übernommenen V1-Dienststand im RAM](LIVE.md#dienststand-im-ram).
Der [Soll/Ist-Vergleich](LIVE.md#sollist-vergleich-am-prüfstand) ist
nur eine Diagnose des Live-Dienstes, keine Funktion der DP-CLI.
Sein Programm und damit auch ein dauerhafter EIN-Befehl haben keine feste
Laufzeitgrenze: Das Programm läuft unabhängig vom Browser bis STOP oder
Schutzabschaltung; Zyklusüberwachung, Kontaktprüfung und Gerätewatchdog
bleiben aktiv. Siehe [docs/LIVE.md](LIVE.md).

Für die Prüfung einer Kanaldatei **ohne Busöffnung** dienen z. B. die
[lokale Zielvorschau](KANALZUORDNUNG.md#zieltext-offline-prüfen) und die
[Projektkonsole in STOP](KANALZUORDNUNG.md#lokalen-ram-stand-vergleichen).
Eine exportierte V1-Datei lässt sich mit [`--check-target`](#v1-ziel-vor-dem-start-prüfen)
offline prüfen. **Mit `--port` ist der Aufruf aktiv:** Auch Nullbetrieb
kann am realen Bus aktive Ausgänge abschalten.

## Voraussetzungen

- Isolierter Prüfstand mit genau einem Master (Adresse 2), 19 200 Baud, 8E1.
- Unterstützt ist der ET‑200L‑Typ mit Identnummer 0x0017, Konfiguration
  21 11 und fünf User-Parameterbytes 00. Jede Station braucht eine **eigene**
  Adresse (Projektliste, Drehschalter und tatsächliche Verdrahtung abgleichen).
- PROFIBUS-Abschluss an den Segmentenden; separat versorgte Lastgruppen.
  Vor Tests Aktoren und Lastkreise trennen. Physische Abschaltung muss
  unabhängig von Pi, Browser und Bus möglich sein.
- Der Pi benötigt pyprofibus **1.13**, pySerial und Zugriff auf den
  bestätigten seriellen Adapter. Auf dem bisherigen Prüfstand ist die Umgebung
  unter `/home/a/ET200L-PROFIBUS/.venv` installiert. Keine zwei Masterprozesse
  gleichzeitig auf denselben Adapter starten.
- Für alle Busläufe des festen Runners ist der
  [geschützte Sperrordner](#wiederanlaufsperre-des-festen-runners)
  erforderlich. Die Offline-Vorschau und die STOP-Konsole benötigen ihn nicht.

## 32 Eingänge einer reinen Eingangsstation prüfen

`python3 -B dp_inputs.py` zeigt nur den Plan, ohne Adapterzugriff. Dies ist
ein eigener, zeitlich begrenzter Test, kein SPS-Start, Live-Reset oder
Suchlauf. Fester Aufbau: freier Master 0, 19 200 Baud 8E1, S1 und S2
je 0x0017 **nur für Diagnose**, S3 0x0015 mit vier Eingangsbytes und
keinen Ausgangsbytes. Nicht den Runner mit Master 2 an diesem Bus starten.

Für einen **aktiven** Versuch müssen genau diese Adressen, Typen,
Verdrahtung und der konkrete Adapter vor Ort abgeglichen sein. Nur am
isolierten Prüfstand mit getrennten Lasten, ohne andere Master, Dienste
oder Verbraucher, mit zugänglicher unabhängiger Abschaltung und gesonderter
Freigabe für alle Schritte. Auch ohne Ausgangsbytes wird S3 umparametriert.

1. Linux mit procfs, pyprofibus 1.13, pySerial 3.5 und die [Rust-Bibliothek](RUST.md)
   verwenden. Im geschützten, unveränderten Installationsverzeichnis neben
   `dp_inputs.py` einmalig `mkdir -m 700 .sentinel-eingang` als ausführender
   Benutzer. Nur eine feste Installation verwenden: Die Sperre gilt nicht
   für andere Kopien, Geräte oder Dienste.
2. Nur mit Freigabe `--port` und den absoluten, geprüften Adapterpfad
   ergänzen. Plan und Port lesen, dann die neue Bestätigungszeile vollständig
   am lokalen Terminal eingeben. Erst danach legt das Werkzeug exklusiv
   `.sentinel-eingang/eingang.lockout` an und hält den aufgelösten
   Zeichengerätepfad beim Öffnen fest. Kein automatischer Versuch beim Start.
3. Nach 300 ms Busruhe fünf Diagnoserunden zum Anlauf und zwei Kontrollen
   in der Folge S1, S2, S3. Nur im Vorlauf dürfen Antworten fehlen.
   Jede Antwort muss zum Typ passen und ungebunden sein (Master FF,
   Standardstatus 00/02, 04/05, 00). Nur S3 erhält anschließend
   `Set_Prm` (Watchdog 1 s, minTSDR 30, fünf Nullparameter) und
   `Chk_Cfg` (00 13). Beide benötigen eine einzelne Kurzquittung.
   Danach muss S3 Master 0 und Status 00 0C 00 bestätigen.
4. Zwei Eingangsrunden verwerfen, dann 256 Bilder mit je vier Bytes lesen.
   Die Anforderung ist SD1 **ohne Nutzdaten**. Den Schalter während
   der Erfassung von Hand einmal betätigen und zurückstellen. Bit 0 des
   ersten Bytes ist S3.I0, Bit 7 des vierten S3.I31. Der Bericht nennt
   Anfangs- und Endbild, Richtungen erkannter Wechsel und Min/Mittel/Max
   der Abstände nach geprüften Antworten. Keine Erkennung von Impulsen
   zwischen Bildern, keine Aussage über die Klemme ohne Vergleich vor Ort.
5. Keine weiteren Eingangsanfragen. Nach mindestens 1,25 s beobachteter
   Ruhe nochmals fünf Voranfragen und zwei Kontrollen **nur S3**;
   ungebundenen Zustand verlangen. Das ist keine Messung der exakten
   Watchdogzeit und kein Beweis einer physischen Abschaltung. Erst nach
   bestätigtem Abschluss und Schließen des Adapters erscheint der Bericht.
   Ein neuer Versuch benötigt einen neuen Prozess und eine neue Bestätigung.

Für Einrichtung und Abschluss gelten jeweils weniger als vier Sekunden,
ab Bereitschaftsanfrage zunächst zusätzlich unter 300 ms, für alle
Eingangsrunden zusammen unter zehn Sekunden und je Bild unter 300 ms.
Ein bereits begonnener Systemaufruf lässt sich nicht zurückrufen. Ctrl+C,
SIGTERM, SIGHUP, Fremdverkehr, unklare Antworten oder Fristfehler beenden
den Versuch ohne weitere Aufträge. Bei Fehler nach dem Anlegen bleibt die
Sperre normalerweise bestehen; ein später Fehler etwa beim Synchronisieren
nach dem Löschen kann die Sperre bereits aufgehoben haben. Prüfstand
unabhängig sichern, Zustand und Ursache vor Ort prüfen. Erst nach Klärung
darf der zuständige Bediener den eigenen Sperreintrag manuell entfernen.
Keine automatische Entsperrung nach Absturz, keine Wiederholung bei Timeout.

`tests.profibus.test_dp_inputs` prüft den Ablauf mit echtem Codec und
Rust am Speichertreiber. `tests.profibus.test_input_report` prüft die
Bit- und Zeitauswertung. Beide sind keine Geräteabnahme.

## Festes Profil der DP-CLI

Die folgenden Werte stammen aus [`dp_runner.py`](../dp_runner.py), nicht aus
Herstellerunterlagen, einer GSD oder einer Geräteerkennung:

| Feld | Wert | Fundstelle |
| --- | --- | --- |
| Masteradresse, Identnummer | `2`, `0x0017` | `MASTER`, `IDENT` |
| Übertragungsrate | 19 200 Baud | `BAUD`, `open_bus → phy.setConfig` |
| Konfigurations- und User-Parameterbytes | `21 11` und `00 00 00 00 00` (hex) | `CONFIG_BYTES`, `USER_PARAMS`, `setCfgDataElements`, `setUserPrmData` |
| Prozessdaten je Station | 2 Byte Eingang (`I0`–`I15`), 2 Byte Sollausgang (`Q0`–`Q15`), Little Endian | `ZERO`, `inputSize`, `outputSize`, `DPBus.poll → to_bytes`, `run → from_bytes` |
| Gerätewatchdog, minTSDR | `1000 ms`, `30` | `WATCHDOG_MS`, `MIN_TSDR`, `setWatchdog`, `minTSDR` |

Die Bitbereiche bezeichnen das Datenabbild, nicht physische Klemmen. Die
Sollausgänge sind keine Messwerte. Das Profil ist nicht mit dem getrennten
Live-Prüfstand gleichzusetzen: Dort sind [Master `0` und Stationen `2`
(`0x0017`) und `3` (`0x0015`)](../sentinel/profibus/live_wire.py#L16-L18) festgelegt. Eine
Übereinstimmung einzelner Werte ist kein Nachweis der Eignung oder Freigabe.

Der Simulator kann diese Quellwerte als [separaten Offline-Busentwurf V2](BUSPLAN.md#festes-runner-profil-als-eigenen-plan-anlegen)
darstellen. Die Teilnehmeradressen werden dort von Hand gewählt; `5` und `9`
in der [Beispieldatei](../examples/et200l-runner.bus.json) sind Planadressen,
keine fest im Runner vorgegebenen Adressen oder Gerätebefunde. Der Plan ist
keine Eingabe für die DP-CLI oder den Live-Dienst. Er ändert weder Runner- noch
Live-Konfiguration und legt keine Zuordnung zum ST- oder Simulatorprojekt an.

## Mischprofil im Browser

Im Projektbaum **ET 200L · Mischprofil** wählen. Das ist ein eigener
Entwurf ohne Verbindung zu einem laufenden Projekt. Änderungen gelten
weder für die grafische V2-/V3-Kanalzuordnung noch für den Live-Dienst.

1. **Beispiel laden** und Ersatz bestätigen. Alternativ **Profil öffnen**
   und [mischprofil.shadow.json](../examples/mischprofil.shadow.json)
   auswählen. Beim Laden sind alle Prüfbytes 0.
2. Master 0, Stationen 5 und 6 mit **0x0017**, Station 7 mit **0x0015**
   kontrollieren. Für einen eigenen Plan Stationen hinzufügen oder entfernen,
   Adressen und Typen direkt in den Karten ändern. Adress- und Typwechsel
   setzen die Bytefolge der betroffenen Station zurück. ST-Referenzen werden
   **nicht** automatisch umgeschrieben. Ein Masterkonflikt wie Master 5
   im Beispiel blockiert Prüfung und Download.
3. Die drei Felder **Prüfbytes** in Stationsreihenfolge auf `0000`, `0100`,
   `01000080` setzen. **Beispielrunde am Simulatorserver prüfen** sendet
   nach Bestätigung das vollständige Profil samt ST und Bytefolgen an den
   Simulatorserver der Seite. Nur mit einem dafür freigegebenen Server
   verwenden. Ablehnen sendet nichts. Es gibt keinen Buszugriff.
4. Ergebnis im Beispiel: S5 berechnet 32768, S6 berechnet 1, S7 hat
   keine Ausgänge. Die Spalte „bei Eingängen 0“ bezieht sich auf ein
   zweites, vollständig auf 0 gesetztes Eingangsbild. Als Gegenprobe
   `S6.Q0 := NOT S7.I0;` einsetzen: bei Null wäre S6.Q0 EIN. Änderungen
   löschen die Anzeige, verspätete Antworten gelten nicht für den neuen
   Stand. Eine ungültige Zuweisung wie `S7.Q0 := TRUE;` wird abgewiesen.
5. **Entwurf herunterladen** erzeugt `sentinel.shadow.json` mit ST, ohne
   Prüfbytes oder Resultate. Auch unvollständiger ST ist als Entwurf
   zulässig. Eine gestartete Downloadaktion bestätigt keine Speicherung.
   Die Datei kann man wieder öffnen oder mit dem folgenden CLI prüfen.
   Beim Öffnen im Editor werden ST-Zeilenenden zu LF vereinheitlicht.

Nur der Simulator nimmt `POST /api/profile-check` an. UTF-8-JSON bis
1 MiB mit genau `profile` (Inhalt der Profildatei als Text, max. 64 KiB)
und `inputs` (z. B. `["S5:0000","S6:0100","S7:01000080"]`). Der Server
prüft vollständige Eingänge, kompiliert einmal und führt auf einem separaten
Kern zwei zustandslose Scans aus. Die Antwort enthält `master` und
`stations` in Planreihenfolge, jeweils `address`, `ident`, `input`
(kleine Hexziffern), `computed` und `at_zero` (Ganzzahlen, bei reinen
Eingängen beide `null`). Keine Speicherung, keine Bedienroute und kein
Zugriff auf den Laufzustand des Simulators. Fehler ergeben keinen Teilbericht.

### Wann ist eine Vorschau bestätigt?

Für die Profilprüfung (`/api/profile-check`), die V2-Vorschau
(`/api/profile-map-preview`) und die Signalprobe (`/api/profile-map-probe`)
verwendet der Simulator private Prüfkerne. Die Profilprüfung rechnet erst
mit Nulleingängen und dann mit den gewählten Eingängen, auch wenn beide
Bilder gleich sind. Die Vorschau rechnet einmal mit Nulleingängen, die
Signalprobe einmal je Kern mit den gewählten Symbolen.

Jede Runde muss tatsächlich übernommen sein. Der Server vergleicht die
Eingänge mit den vorgegebenen Bytes und die berechneten Ausgänge mit den
im Kern gehaltenen Wörtern. Bei der Signalprobe dürfen auch in der Quelle
keine zusätzlichen, nicht zugeordneten Ausgänge aktiv sein. Vor der Antwort
muss jeder verwendete Kern genau einmal in STOP gegangen sein: alle QW
sind jetzt null, die letzten IW bleiben erhalten. Die Antwort zeigt die
**Berechnung vor STOP**, nicht die genullten Ausgänge danach.

Fehlt die Bestätigung, antwortet der Server mit HTTP 400 ohne Teilergebnis.
Bei einem Abbruch kann die Antwort ganz ausbleiben. Es gibt keinen
automatischen Ersatzscan. Auch ein bestätigter STOP betrifft nur den
jeweiligen Prüfkern, weder die laufende Simulation noch physische Stationen.

Offline-Test ohne Listener: `python3 -B -m unittest tests.services.test_runner_preview_service`.

### Kanalbelegung im ST prüfen

Im geladenen Beispiel **Kanalbelegung am Simulatorserver prüfen** wählen
und das Senden des aktuellen Mischprofils bestätigen. Die Prüfung
kompiliert den ST-Entwurf ohne Scan. Sie benötigt weder Prüfbytes noch
eine vorgeschlagene, noch nicht angehängte Zeile.

| Station | Gelesen | Nicht gelesen | Beschrieben | Nicht beschrieben |
|---|---|---|---|---|
| S5 | keine | I0–I15 | Q15 | Q0–Q14 |
| S6 | I0 | I1–I15 | Q0 | Q1–Q15 |
| S7 | I0, I31 | I1–I30 | keine Ausgänge | – |

Die Anzeige zählt Zugriffe, keine Signalwerte: Auch `S6.Q0 := FALSE;`
belegt Q0. Wiederholte Leser erscheinen nur einmal, Kommentare zählen
nicht. Ein ungenutztes Bit sagt nichts über die Verdrahtung aus. Ein
ungültiges Programm ergibt eine Fehlermeldung statt einer Teilbelegung.
Änderungen an Entwurf oder Prüfbytes löschen die Anzeige.

Bei der anschließenden Kanalwahl erscheint zu beiden gewählten Bits
die Belegung im **bisherigen** ST. Im Beispiel ist S6.Q0 schon beschrieben,
S6.Q15 hingegen nicht. Die Belegungsanzeige ersetzt die separate Prüfung
der neuen Zeile nicht.

Nur der Simulator unterstützt `POST /api/profile-usage`. Der Body ist das
UTF-8-Mischprofil selbst (maximal 64 KiB), ohne Hülle. Die Antwort enthält
`master` und `stations` in Planreihenfolge mit `address`, `ident`,
`read_mask` (16 bzw. 32 Bit) und `write_mask` (16 Bit bzw. `null` für
0x0015). In den vorzeichenlosen Ganzzahlen entspricht Bit n dem Kanal n.

### Direkte E/A-Verbindung entwerfen

1. Im unveränderten Beispiel **Direkte E/A-Verbindung als ST-Zeile
   entwerfen** öffnen. Als Eingangsstation **S7** und das Bit **I31** wählen.
   Als Ausgangsstation **S6** und **Q15** wählen. Die Vorschau zeigt
   `S6.Q15 := S7.I31;`. S7 ist eine reine Eingangsstation und erscheint
   deshalb nicht in der Ausgangsauswahl.
2. **Vorschlag am Simulatorserver prüfen** sendet nach Bestätigung das
   vollständige Profil einschließlich der zusätzlichen Zeile an denselben
   Prüfendpunkt wie die Beispielrunde. Die manuellen Prüfbytes bleiben
   unverändert und werden hierfür nicht gesendet. Stattdessen gilt
   `S5:0000 S6:0000 S7:00000080`. Der Server prüft auch das Nullbild.
   Erwartet: S6.Q15 ist bei Null 0 und bei gesetztem S7.I31 1
   (Ausgangswort 32768). Andere bei Null aktive Ausgänge ergeben eine Warnung.
3. Erst **Geprüfte Zeile anhängen** ergänzt den ST-Text. Die Zeile bleibt
   über den normalen Profildownload erhalten, nicht die Auswahl der Kacheln.
   Bei erneuter Prüfung derselben Verbindung muss der Server den zweiten
   Schreiber für S6.Q15 ablehnen. Der ST-Text bleibt dann unverändert.

Änderungen am Entwurf, den Prüfbytes oder der Auswahl machen die Probe
ungültig. Ein Planwechsel setzt die Kanalauswahl zurück, schreibt aber bei
Adress- und Typänderungen keine bestehenden Zuweisungen um. Für andere
Ausdrücke oder zum Entfernen einer Zeile den ST-Text direkt bearbeiten.
Die Kacheln bezeichnen Bits im logischen Prozessabbild, keine physischen
Klemmen. Die Probe belegt weder die Verdrahtung noch das Verhalten des
gesamten Programms bei anderen Eingängen. Keine Installation oder Busöffnung.

## Mischprofil ohne Bus prüfen

Für unterschiedliche Stationen gibt es ein eigenes **Offline-Format**.
Die Masteradresse wird im Dokument ausdrücklich gewählt; eine Kollision
mit einer Station ist ein Fehler. Das ändert weder den festen Master 2 der
DP-CLI noch den Master 0 des Live-Prüfstands. **Eine erfolgreiche Prüfung
ist kein Grund, den DP-Runner auf einen gemischten Bus loszulassen.**

Das [synthetische Beispiel](../examples/mischprofil.shadow.json) nutzt Master 0,
zwei kombinierte Stationen und eine reine Eingangsstation. Im Projektordner:

```sh
python3 -B dp_profile.py < examples/mischprofil.shadow.json
python3 -B dp_profile.py S5:0000 S6:0100 S7:01000080 < examples/mischprofil.shadow.json
```

Ohne Argumente setzt die Prüfung alle Eingänge auf 0 und warnt bei
berechneten EIN-Bits. Andernfalls genau eine vollständige Runde als Hexbytes
in Empfangsreihenfolge angeben. Im zweiten Beispiel sind an S7 sowohl I0
als auch I31 gesetzt, an S6 ist I0 gesetzt. Die Logik ergibt S5.Q15
(32768) und S6.Q0 (1). Mit `S7:01000000` entfällt nur S5.Q15.
Bei `S7:0100` wird die ganze Runde abgelehnt, nicht mit Nullen ergänzt.

| Ident (JSON-Zahl) | Konfigurationsbytes | Eingänge | Ausgänge | Nullanforderung, nur Nutzdaten |
|---|---|---|---|---|
| 23 (`0x0017`) | `21 11` | 2 Byte, I0–I15 | 2 Byte, Q0–Q15 | `00 00` |
| 21 (`0x0015`) | `00 13` | 4 Byte, I0–I31 | keine | leer, **nicht** `00 00` |

Grundlage sind die Formate in [sentinel/profibus/live_wire.py](../sentinel/profibus/live_wire.py), dort
`_IDS`, `_CFG` und `Wire._io`. Der feste Live-Pfad verwendet nur das erste
Antwortbyte. Die Offline-Prüfung dekodiert alle Bytes (Little Endian).
Weder die Identnummer noch der Anschluss wird aus der Adresse abgeleitet.
Das ist kein Hersteller- oder Verdrahtungsnachweis.

UTF-8-JSON bis 64 KiB, genau `format: "sentinel-dp-shadow"`, `version: 1`,
`master`, `stations` und `program`. 1–32 Einträge mit je `address` und `ident`;
alle Adressen sind verschiedene ganze Zahlen 0–125. Nur zustandslose
BOOL-Zuweisungen mit direkten Adressen, mindestens eine, keine doppelten
Schreiber. Für den gewählten Master ist keine Stationsreferenz zulässig.
Das Programm läuft auf einem getrennten Kern für die Beispielrunde und
endet in STOP. Fehler liefern Exitcode 1 ohne Teilbericht. Keine Übernahme
in Simulator, Live-Dienst, Projektkonsole oder die V1-DP-CLI.

## Vollständige Nullfolge am Speicherbus

Anders als die reine Eingangsprobe oben prüft der
[Speicherbus](../sentinel/profibus/memory_bus.py) auch die Anfragen, die
Einrichtung und den Abschluss. Er hat **keine Portoption** und verwendet
weder pySerial noch pyprofibus. Alle Antworten stammen aus der
[synthetischen Folge](../examples/mischprofil.speicherbus.json), nicht von
Stationen. Auf Linux im vertrauenswürdigen Projektordner:

```sh
rustc --edition=2021 -D warnings -O --crate-type cdylib rust/scan_kernel.rs -o libsentinel_scan.so
python3 -B -m sentinel.profibus.memory_bus examples/mischprofil.shadow.json examples/mischprofil.speicherbus.json
python3 -B -m unittest tests.profibus.test_memory_bus_flow
```

Nur bei Exit 0 und vollständiger Schlusszeile **Kern-STOP · beide
Abschlussrunden bestätigt · nur Speicher** auswerten. Im Beispiel:
36 Paare, drei Scans, S5 berechnet 32768 → 0 → 0, S6 berechnet 1 → 0 → 1,
S7 nur Eingang. Min/Mittel/Max der virtuellen Startabstände:
48 / 49,5 / 51 ms. Die DX-Anfragen enthalten unabhängig davon nur Nullen
oder bei reinen Eingängen keine Nutzdaten. Kein Signal wird geschaltet.

### V2-ST-Original am Speicherbus

Nach dem Rust-Bau oben lässt sich ein Original mit Merkern, Timern oder
Zählern auf genau denselben virtuellen Rechenrunden prüfen:

```sh
python3 -B -m sentinel.profibus.memory_bus \
  examples/mischprofil.shadow.json examples/mischprofil.speicherbus.json \
  --ea-probe examples/zeitzaehler.json examples/zeitzaehler.kanaele.json
```

Die **36 Paare** und die Berechnungen des Mischprofils bleiben unverändert.
Zusätzlich zeigt der Bericht **Kern Rust, E/A Rust**, beide SHA-256-Werte,
die Signalwege und drei Zeilen **E/A #** bei 0, 48 und 99 ms. Im
[Original](../examples/zeitzaehler.json) wird der Start an S7.I31 nicht
eine Sekunde gehalten und S5.I0 liefert keine Zählimpulse. Deshalb bleiben
S5.Q3 und S6.Q15 aus, obwohl das getrennte Mischprofil bereits in Runde 1
von null verschiedene Werte berechnet. Es gibt keine Rückführung der
berechneten Werte in die Anfragen.

Einmal `--ea-probe PROJEKT KANALDATEI` angeben. Wie beim
[V2-Originalpaar](#v2-originalpaar-im-nullversuch) sind je Datei höchstens
64 KiB erlaubt, kein RETAIN. Die Kanaldatei bindet die Projektbytes;
Master, Reihenfolge und Stationstypen müssen zum Mischprofil passen.
Beide Dateien werden vor der ersten Anfrage erneut bytegenau geprüft,
danach gelten die Kopien im Speicher. Die Profilprüfsumme der Folge
bestätigt weder das Originalpaar noch seine Ergebnisse.

Nur bei **E/A-STOP**, der anschließenden **Kern-STOP**-Schlusszeile und
Exit 0 auswerten. Bei Fehler die gesamte Ausgabe verwerfen. Gegenprobe:
Mit `examples/impulszeit.kanaele.json` statt der Kanaldatei des Beispiels
muss der Aufruf vor der ersten Anfrage mit Exit 1 abbrechen.

Der Offline-Test `tests.profibus.test_memory_bus_flow.FlowTests.test_ea_probe_at_round_limit`
ändert nur die synthetischen Antwortdaten der Rechenrunden einer
256-Runden-Folge mit 30,003 ms Abstand: Der CTU setzt S5.Q3 in Runde 8,
Reset löscht es in Runde 10, in Runde 256 ist es erneut gesetzt. Der TON
setzt S6.Q15 bei durchgehendem Start erstmals in Runde 35 (1020,102 ms).

### SFC-Schrittkette am Speicherbus

Nach demselben Rust-Bau statt `--ea-probe` genau einmal `--sfc-probe`
mit dem V5-Original und seiner Kanaldatei angeben:

```sh
python3 -B -m sentinel.profibus.memory_bus \
  examples/mischprofil.shadow.json examples/mischprofil.speicherbus.json \
  --sfc-probe examples/schrittkette.json examples/schrittkette.kanaele.json
```

Die beiden Dateien (je höchstens 64 KiB) müssen wie bei der
[SFC-Nebenrechnung](#sfc-nebenrechnung-im-nullversuch) zusammen und zum
Stationsplan passen. Vor der ersten synthetischen Anfrage werden beide
Dateien erneut gelesen und ihre SHA-256-Werte mit den geladenen Ständen
verglichen. Danach zählen die Kopien im Speicher. Die Profilprüfsumme
der Folge ist kein Beleg für die Schrittkette.

**SFC #1** zeigt bei 0 ms **1 → 2**: S7.I31 wählt den linken Zweig.
Der linke Schritt der Anzeige bestimmt die Aktion, deshalb bleibt S6
zunächst bei 0. Bei 48 und 99 ms zeigt **2 → 2** das Warten auf S5.I0;
S6 hat jeweils Soll-QW 32768. Die 36 Anfragen bleiben unverändert.
Nur bei **SFC-STOP · Schritt 1 · alle berechneten Ausgänge 0**, der
anschließenden **Kern-STOP**-Schlusszeile und Exit 0 auswerten.
Eine fehlende Rust-Schritttabelle, ein unbestätigtes Bild oder eine
fehlende Abschlussantwort entwerten die gesamte Folge.

Gegenprobe: Die V2-Dateien der E/A-Probe an `--sfc-probe` übergeben
(Exit 1). Der Test `tests.profibus.test_memory_bus_flow.FlowTests.test_sfc_probe_at_round_limit`
prüft auch den rechten Zweig (S6.Q0), den Endschritt (S5.Q3), Reset
über S7.I16 und alle Zeitstempel über 256 Runden.

### Eigene synthetische Folge

Zwei lokale reguläre Dateien, keine symbolischen Endpunkte. Das Profil
wie oben, hier mit 1–3 Stationen. Zweite Datei: UTF-8-JSON bis 128 KiB mit
genau `format: "sentinel-memory-bus"`, `version: 1`, `profile_sha256`
(kleiner Hexwert von `sha256sum` über die exakten Profilbytes, einschließlich
Zeilenenden), `rounds` (1–256 Rechenrunden) und `pairs`. Keine doppelten
Felder. Die Prüfsumme bindet die Eingabedatei, nicht die Herkunft.

- Jedes Paar ist `[Anfrage, Verzögerung_us, Antwort]`. Vollständige
  FDL-Rahmen als kleine Hexziffern ohne Trenner; Verzögerung ganzzahlig
  1–1 000 000 µs. Die Anfrage muss bytegleich dem unabhängig aus dem
  Profil erstellten Auftrag einschließlich Steuerfeld und FCS sein.
  `""` als Antwort bedeutet Ausfall, nicht ein Nullbild.
- Reihenfolge: zweimal Slave_Diag über alle Stationen in Planreihenfolge.
  Dann je Station Set_Prm und Chk_Cfg mit je E5 sowie Slave_Diag mit
  Masterbindung und Watchdog. Nur sechs Standarddiagnosebytes. Danach
  je zwei DX-Vorrunden, die Rechenrunden und zwei DX-Abschlussrunden
  nach Kern-STOP, jeweils in Planreihenfolge. Pro Station insgesamt
  `rounds + 9` Paare. Nur die Rechenrunden liefern Programmwerte.
- Virtuelle Uhr: 300 ms anfängliche Ruhe. Jede Antwort kommt in einem
  Stück vor 55 ms, danach 10 ms Nachlauf (außerhalb der Diagnose
  höchstens bis zum Fensterende). Bei Ausfall verstreicht das gesamte
  Fenster. Die erste Bereitschaftsanforderung startet bereits das
  300-ms-Frischefenster. Für Vor- und Rechenrunden zusammen gelten
  zusätzlich 10 s, für den Abschluss 600 ms. Fristgleichheit genügt nicht.
- Fehlerprobe auf einer Kopie: in Paar 24 die Verzögerung auf 55000
  ändern. Der Befehl muss mit Fehler statt Scanbericht enden. Bei einem
  Abbruch können die nun erforderlichen Abschlussanfragen von der
  verbleibenden Folge abweichen. Keine automatische Ergänzung oder
  Wiederholung; auch für einen neuen Versuch beide Dateien neu laden.

Die virtuelle Zeit enthält weder Rechnerlaufzeit noch reale Leitungszeiten.
Das Modell prüft keine Teilrahmen, elektrische Busruhe, Treiber,
physische Rückmeldung oder Abschaltung. Es erzeugt keine Startfreigabe.
Eigene Folgen mit Prozesswerten nicht veröffentlichen.

## Stationstypen mit dem Mischprofil vergleichen

Die **Plananzeige** ist offline. Sie prüft das Mischprofil einschließlich
ST und zeigt die erwarteten Typen, ohne den Adapter zu öffnen:

```sh
python3 -B dp_identify.py examples/mischprofil.shadow.json
```

Für **nur eine Station** ist kein ausführbares ST-Profil erforderlich.
Das ist insbesondere für reine Eingangsstationen sinnvoll, die keine
Ausgangszuweisung zulassen. Beispiel einer **Offline-Plananzeige**:

```sh
python3 -B dp_identify.py --einzelstation 0 7 21
```

Die drei Dezimalzahlen stehen für die freie Masteradresse, die eindeutige
Zieladresse (je 0–125, verschieden) und die erwartete Identnummer
(21 für `0x0015` oder 23 für `0x0017`). Der Modus akzeptiert weder eine
Profildatei noch `--replay` oder `--dpdiag`. Er erzeugt keine Vergleichszeile
für ein ST-Projekt. Die Option allein öffnet keinen Port.
Im gesondert freigegebenen aktiven Betrieb gelten dieselben Voraussetzungen
und Prüfungen wie unten. Die Bestätigungszeile enthält zusätzlich `EINZEL`.
Eine Einzelabfrage umfasst standardmäßig zwei Diagnosefenster **nur für diese Adresse**.
Sie liest keinen Schalterzustand und erfüllt keine Parametrieranforderung.

**Optionaler AutoBaud-Vorlauf:** Manche Teilnehmer antworten nicht im
ersten Fenster. Für die Einzelstation lässt sich mit `--autobaud-vorlauf`
ein gesondert zu bestätigender Versuch mit fünf zusätzlichen `Slave_Diag`
vor den beiden Kontrollabfragen planen. Die Baudrate bleibt fest. Anders
als die Suche des [Live-Dienstes](../sentinel/profibus/live_wire.py)
fragt der Vorlauf keine weiteren Adressen ab. Er ändert weder Zeitgrenzen
noch Telegrammfolge bei ausbleibender Antwort: erst nach einer gültigen
Antwort wechselt das Steuerbyte. Ein Timeout allein belegt keine Ursache.

Mit Port sind dafür bis zu sieben Anfragen an das eine Ziel freizugeben;
die Bestätigungszeile enthält dann auch `VORLAUF5`. Der Bericht trennt
alle fünf Voranfragen von der Wertung. Eine abweichende Identnummer
bricht diesen Versuch sofort ab, auch im Vorlauf. Eine fehlende Antwort
in einem der letzten beiden Fenster lässt sich nicht durch frühere
Antworten ausgleichen. Nur wenn **beide** Kontrollantworten passen,
ist der Typabgleich bestanden, auch wenn die Station noch Parametrierung
anfordert.

**Davon getrennt: aktive Diagnose.** Die Zusatzoption `--port` mit einem
absoluten, vor Ort geprüften Adapterpfad ist nur nach gesonderter Freigabe
für diesen Adapter und die konkret aufgeführten Stationen zulässig.
Das Programm sendet auf dem Bus, auch wenn es keinen Ausgang anfordert.
Keinen Beispielplan ungeprüft verwenden. Exklusiver, sicherer Prüfaufbau
wie oben, jedoch mit der **im jeweiligen Plan angegebenen freien Masteradresse**;
keinen parallelen Live-Dienst, DP-Runner oder anderen Master betreiben.

1. Eigenen Plan zuerst ohne Port prüfen. Adapter, Verdrahtung, eindeutige
   Busadressen, Trennung der Lasten und unabhängige Abschaltung vor Ort
   prüfen. Der Pfad muss durchgängig stabil und vertrauenswürdig sein.
   Erforderlich ist Linux mit `O_PATH` und procfs.
2. Erst nach Freigabe im lokalen Terminal die Portoption ergänzen.
   Die Anzeige von Adapter, Master, Adressen und Soll-Identnummern abgleichen.
   Die angezeigte Bestätigungszeile gilt nur für diesen Aufruf; eine
   abweichende Eingabe bricht vor dem Öffnen ab. Kein automatischer Versuch
   per Pipe. Diese Bedienbestätigung ist keine Benutzeranmeldung.
   Erst danach löst der Prozess den Adapterpfad auf. Wie beim
   Mischprofil-Prüflauf öffnet er das geprüfte Zeichengerät über einen
   gehaltenen Dateideskriptor statt erneut über den ursprünglichen Pfad.
   Das erkennt weder einen falschen Adapter noch einen Austausch vor der
   Pfadauflösung. Ein bis zur letzten Softwareprüfung vor dem seriellen
   Öffnen erkannter Abbruch verhindert den Aufruf. Ein bereits begonnener
   Systemaufruf lässt sich damit nicht zurücknehmen.
3. Der Versuch sendet ausschließlich `Slave_Diag` an die im Plan genannten
   Adressen in zwei Runden, ggf. mit dem oben beschriebenen Vorlauf.
   Keine Suche außerhalb des Plans, keine
   Adressvergabe, Parametrierung, Konfiguration oder Prozessdaten.
   Bei Abbruch, unerwartetem Verkehr oder uneindeutigen Rahmen gibt es
   keinen Teilbefund. Ein bereits begonnener Schreibvorgang ist nicht
   rückrufbar. Ctrl+C fordert Abbruch an, keinen STOP eines anderen Dienstes.
4. Pro Antwortfenster stehen Identnummer, Masterbindung und drei rohe
   Statusbytes (hexadezimal, `FF` als Master bedeutet nicht zugeordnet)
   oder Timeout im Bericht. Die [Bedeutung der Statusbytes](DIAGNOSE.md#standardbytes)
   ist **getrennt** zu bewerten. Eine passende ID ist keine Betriebsfreigabe.
   Der aktive Versuch liefert Exitcode 0 nur bei passender ID in beiden
   Antwortfenstern aller Planadressen. Fehlende, einmalige, wechselnde oder
   abweichende Antworten sind kein positiver Typabgleich. Stiller Empfang
   beweist keine Busisolation. Verspätete Duplikate oder doppelte Adressen
   lassen sich nicht sicher ausschließen.

Der Typabgleich startet kein Folgeprogramm und legt keine Zuordnung an.
Die separaten Werkzeuge für [aufgezeichnete Diagnosen](DIAGNOSE.md)
bleiben rein offline. `tests.profibus.test_dp_identify` prüft die
Einzelstation mit einem Speichertreiber und, falls installiert, auch
mit dem echten pyprofibus-Codec. Das ist kein physischer Busnachweis.

### Beide Diagnoserunden aufzeichnen

Für den **separat freigegebenen aktiven Typabgleich** kann man zusätzlich
`--dpdiag ORDNER` angeben. Ohne diese Option bleibt der Ablauf unverändert.
Nur mit `--port`, nicht bei Plananzeige oder `--replay`. Keine zusätzliche
Anfrage, kein weiterer Teilnehmer und kein Zugriff auf Prozessdaten.
Vorher die [Rust-Bibliothek bauen](RUST.md): Die Aufzeichnung schaltet
die FDL-Gegenprüfung einschließlich der Empfangslängen ein und benötigt
die [Blockprüfung](RUST.md#diagnoseblöcke-der-aufzeichnung). Die Optionen
`--rust-diagnosis` und `--rust-diag-request` bleiben davon unabhängig.

1. Einen eigenen lokalen Ordner (Modus `0700`) mit absolutem Pfad angeben.
   Der Name `typabgleich.dpdiag` muss frei sein. Linux mit echtem procfs,
   `O_TMPFILE` und Hardlinks sowie vertrauenswürdige, unveränderte Pfade
   ohne konkurrierende Schreiber sind erforderlich. Die Datei enthält
   potentiell vertrauliche Gerätedaten. Nicht hochladen.
2. Zielpfad und Prüfaufbau kontrollieren. Die Bestätigungszeile enthält
   zusätzlich **DPDIAG** vor dem Zufallswert. Nach der Bestätigung wird
   vor dem Adapterzugriff eine unbenannte leere Datei probeweise geöffnet
   und geschlossen. Das garantiert noch keine spätere Veröffentlichung.
3. Beide Runden werden im Speicher gesammelt. Erst nach dem Schließen des
   Adapters, Freigabe des Portdeskriptors und abschließender Abbruchprüfung
   folgt der Typbericht. Die Zeile `SENTINEL-MISCHDIAG` bestätigt **nicht**
   den Export. Danach prüft das Programm die Aufzeichnung gegen den Bericht
   und die Formatgrenzen und veröffentlicht die vollständige Datei über
   einen Hardlink ohne Ersetzen (Modus `0600`, Synchronisation und Rücklesen).
4. **Speicherbestätigung, SHA-256 der Datei und Prozessende** kontrollieren.
   Mit `--dpdiag` gilt: **0** = gespeichert und alle Typ-IDs in beiden Runden
   passend, **3** = gespeichert, aber Typabgleich negativ (auch bei Timeout),
   **1** = Fehler oder Abbruch, **2** = Aufruffehler. Ohne Export bleibt ein
   negativer Typabgleich bei Code 1. Kein anderer oder fehlender Abschluss
   bestätigt eine Datei. Nicht allein aufgrund einer sichtbaren Zeile oder
   Datei von Erfolg ausgehen. Nach dem Verlinken kann trotz Fehler oder
   Abbruch die Datei bereits vorliegen. Ziel vor jedem neuen Versuch prüfen.
   Ein erneuter aktiver Versuch erfordert erneut eine Freigabe.
5. Im [Diagnosepanel die Dateiprüfsumme vergleichen](DIAGNOSE.md#dateiprüfsumme-vergleichen):
   Nach der Dateiauswahl die 64 Hexzeichen der Speicherbestätigung einfügen.
   Bei leerem Feld wird ausdrücklich **ohne** Prüfsummenvergleich ausgewertet.

Bei uneindeutiger Antwort, Fremdbindung, widersprüchlichem Decoder,
Abbruch während der Diagnose oder Schließfehler gibt es keinen Teilexport.
Ein gültiger Typbericht kann dagegen vorliegen, obwohl z. B. ein unbekannter
Erweiterungsblock den Export verhindert. Es werden weder Bytes entfernt noch
ersatzweise `INVALID`-Zeilen erzeugt. [Offline im Engineering auswerten](DIAGNOSE.md#aufzeichnung-aus-dem-typabgleich).

### Stationsbefund vor der Übernahme im Editor prüfen

Der Vergleich funktioniert ohne Bus. Für das **synthetische Beispiel** im
Editor unter **ET 200L · Mischprofil** auf **Beispiel laden** klicken.
Die eine Zeile aus [mischprofil.typabgleich.txt](../examples/mischprofil.typabgleich.txt)
unter **Entwurf mit Typabgleich, RAM-Stand oder Prüflauf vergleichen**
einfügen und **Entwurf lokal vergleichen** wählen. Im Browser wird
WebCrypto benötigt. Weder der Entwurf noch die Diagnose werden gesendet.

- **S5**: beide Identnummern passen. Im ersten Fenster meldet die Station
  trotzdem einen Konfigurationsfehler (Status `04 04 00`).
- **S6**: zweimal `0x0015` statt `0x0017`. Keine automatische Änderung der
  geplanten Bauart oder der E/A-Zuordnung.
- **S7**: erst Timeout, dann `0x0015`. Eine passende Antwort reicht nicht.
  Ein Timeout beweist nicht, dass die Station fehlt.

Nur ein vollständig abgeschlossener Typabgleich mit `dp_identify.py`
liefert die Vergleichszeile, auch bei Typabweichungen (ohne Export
Exitcode 1, mit bestätigtem Export Exitcode 3).
Die reine Plananzeige und abgebrochene Versuche liefern keine Zeile.

```text
SENTINEL-MISCHDIAG 1 DATEIHASH PLANHASH S5=040400FF0017/000400FF0017 S6=000400FF0015/000400FF0015 S7=-/000400FF0015
```

In Planreihenfolge steht pro Adresse genau ein Paar aus zwei Antwortfenstern.
Jedes enthält `-` für Timeout oder sechs Standardbytes in Hex: drei Statusbytes,
Masteradresse, Identnummer High/Low. Erweiterte Diagnosedaten sind **nicht**
enthalten, auch wenn ExtDiag gesetzt war. Keine Modul- oder Kanaldiagnose.
Die Statusmeldungen folgen der [Auswertung der Standardbytes](DIAGNOSE.md#standardbytes).

Die beiden Hashes beziehen sich wie beim [Laufvergleich](#entwurf-mit-abgeschlossenem-lauf-vergleichen)
auf die verwendete Datei und den vollständigen Plan samt ST, **nicht auf die
Antworten**. Abweichende JSON-Formatierung ist zulässig. Geänderte Reihenfolge,
Masteradresse oder ST verhindern die Anzeige aller Stationsbefunde. Das gilt
auch nach der im Editor gemeldeten Umwandlung von CR oder CRLF **im ST** in LF.
Für einen späteren Vergleich den aus dem Editor exportierten Entwurf verwenden.
Änderungen löschen das Ergebnis. Die Kopie ist nicht authentifiziert, kann
veraltet sein und gibt weder Übernahme noch Start frei.

Eine Profildatei lässt sich [getrennt versionieren und wiederherstellen](PROJEKTVERSIONEN.md#eigenes-archiv-für-mischprofile).
Das Archivieren startet weder den Scanner noch einen Dienst.

### Gespeicherten Typabgleich am Terminal prüfen

Der folgende Aufruf liest nur zwei Dateien. Er benötigt weder einen
Adapter noch pyprofibus oder eine laufende Weboberfläche:

```sh
python3 -B dp_identify.py examples/mischprofil.shadow.json \
  --replay examples/mischprofil.typabgleich.txt
```

Erwartet: **Exitcode 1**. S5 passt in beiden Fenstern (trotz Status
`04 04 00` im ersten), S6 meldet einen anderen Typ, S7 antwortet
nur einmal. Exitcode 0 bedeutet ausschließlich, dass jede geplante Station
zweimal die passende Identnummer hatte. Er bestätigt keine Betriebsbereitschaft.

- Genau eine vollständige `SENTINEL-MISCHDIAG 1`-Zeile, höchstens
  1200 ASCII-Bytes, optional mit LF oder CRLF. Nur reguläre Dateien.
  `--replay` und `--port` schließen sich aus.
- Die CLI vergleicht den Dateihash mit den tatsächlichen Profilbytes,
  der Editor mit seinem neu erzeugten Download. Unterschiedliche
  JSON-Formatierung ist zulässig. Der Planhash muss in beiden Fällen
  zu Master, Stationsreihenfolge, Typen und vollständigem ST passen.
  Bei ungültigen Fenstern, Fremdbindung oder Planabweichung gibt es
  keine Stationsauswertung. Eine Kopie erzeugt keine neue Abschlusszeile.
- Die Hashes decken die Diagnoseantworten **nicht** ab. Eine geänderte,
  aber plausible Kopie kann den Vergleich bestehen. Keine aktuelle
  Beobachtung, Herkunftsbestätigung oder Freigabe.
- Für die unabhängige [Rust-Gegenprüfung](RUST.md#dp-standarddiagnose)
  nach lokalem Neubau `--rust-diagnosis` ergänzen. Das prüft bei
  gespeicherten Zeilen nur die sechs wiedergegebenen Standardbytes,
  nicht den FDL-Rahmen oder erweiterte Blöcke.

### Diagnoseanforderungen vor dem Schreiben prüfen

Beim Typabgleich und im Mischprofil prüft SENTINEL **jede** serialisierte
`Slave_Diag`-Anfrage vor der Übergabe an den Treiber. Das gilt auch
für das zweite Diagnosefenster und die Bereitschaftsprüfung nach der
Konfiguration. Die Bytes müssen zum geplanten Master, zur gerade
angefragten Station, zum erwarteten Steuerfeld und zum Diagnosedienst
passen. Zusätzliche Nutzdaten sind unzulässig. Eine passende Prüfsumme
allein reicht nicht.

Die Pflichtprüfung läuft auch ohne Rust. `--rust-diag-request` prüft
denselben unveränderlichen Puffer [zusätzlich in Rust](RUST.md#diagnoseanforderungen).
Nach dem lokalen Bau die Option **ohne Port** prüfen:

```sh
python3 -B dp_identify.py examples/mischprofil.shadow.json --rust-diag-request
python3 -B dp_shadow.py examples/mischprofil.shadow.json --rust-diag-request
```

Erwartet: **Rust-Prüfung der Diagnoseanforderungen geladen** und **Nur
Plananzeige**. Das weist die Verfügbarkeit nach, keine Gerätekommunikation.
Die Wahl gilt auch im begrenzten Mischprofildienst und ist unabhängig
von `--rust-fdl` (Antworten), `--rust-diagnosis` (Standarddiagnose),
`--rust-zero-dx` (Nullanforderungen) und `--rust-scan`. Ein historischer
`--replay`-Befund enthält keine Anfragen und erlaubt die Option nicht.

Bei einem Widerspruch wird der Puffer nicht geschrieben. Der Typabgleich
bricht ohne Befundzeile ab. Im Mischprofil bleibt nach einem solchen
Fehler die Wiederanlaufsperre bestehen. Nur schon bestätigte Stationen
kommen für die bisherigen Abschluss-Nullversuche infrage, nur bei
eindeutigem Bus und innerhalb der Frist. Die vorbereitete Anfrage ist
kein Nachweis für Übertragung, Teilnehmeridentität oder sichere Ausgänge.

Die Diagnoseprüfung gilt nicht für den festen Live-Prüfstand oder
den DPM1-Runner. Keine neue Sendefunktion oder Freigabe.

### Diagnoseanfragen in STOP vorbereiten

`dp_shadow.py --rust-diag-plan` lässt Rust die drei `Slave_Diag`-Anfragen
je Station für den Mischprofilversuch vorbereiten. Ohne diese Option
erzeugt der bisherige DP-Codec jede Anfrage einzeln. Nach dem
[lokalen Bau](RUST.md#vorbereitete-diagnoseanfragen) **ohne Port** prüfen:

```sh
python3 -B dp_shadow.py examples/mischprofil.shadow.json --rust-diag-plan
python3 -B dp_shadow.py examples/mischprofil.shadow.json --rust-diag-plan --rust-diag-request --rust-setup-plan --rust-dx-plan
```

Beide Aufrufe melden **Rust-Diagnoseplan · 9 Anfragen vorbereitet und
geprüft.** und **Nur Plananzeige. Kein Adapter geöffnet.** Der zweite
Aufruf prüft die Anfragen zusätzlich mit Rust und bereitet auch sechs
Einrichtungsaufträge und neun Null-DX-Vorlagen vor. Das sind keine
Sendungen. `--rust-diagnosis` betrifft dagegen die empfangene
Standarddiagnose. Keine der Optionen ersetzt die Python-Pflichtprüfung.

- Die beiden Typabgleiche je Station benötigen nacheinander die
  Steuerfelder `6D` und `5D` (hex). Die Bereitschaftsprüfung benötigt
  `7D` nach bestätigtem `Set_Prm` und `Chk_Cfg`. Nur wenn das aktuelle
  Steuerfeld zur Phase passt, kommt die vorbereitete Anfrage infrage.
  Die Bytes werden vor der Übergabe erneut geprüft. Bei fehlender
  Antwort gibt es keine Wiederholung.
- Die Option gilt nur für den [begrenzten Mischprofilversuch](#begrenzter-mischprofil-prüflauf),
  nicht für `dp_identify.py`, den Live-Prüfstand oder den DPM1-Runner.
  Für einen gesondert freigegebenen Versuch kommt zur Bestätigung
  `RUST-DIAG` hinzu, in Kombination vor `RUST-SETUP RUST-DX`.
  Der bisherige Treiber bleibt für Empfang und Transport erforderlich.
- Doppelte Option: Exit 2. Fehlendes Bibliothekssymbol oder ungültiger
  Plan: kein Startdialog, kein Adapterzugriff. Kein Rückfall auf den
  bisherigen Codec bei Fehlern. STOP, Fristen, Startsperre und Regeln
  für Abschlussversuche bleiben unverändert.

### Parametrierung und Konfiguration vor dem Schreiben prüfen

Im begrenzten Mischprofilversuch prüft SENTINEL bei jeder Station die
fertigen Bytes von `Set_Prm` und `Chk_Cfg` vor der Übergabe an den
Treiber. Das gilt auch im Vordergrunddienst und **ohne Rust**. Neben
Master, Teilnehmer, Steuerfeld, Dienst, Länge und Prüfsumme müssen diese
Felder zum ausgewählten Profil passen:

- `Set_Prm`: Stationsstatus `88` hex (Masterbindung und Watchdog),
  Faktoren 100 und 1, minTSDR 30, geplante Identnummer, Gruppe 0 und fünf
  Nullbytes. Auch andere Faktoren mit gleichem Produkt werden abgelehnt.
- `Chk_Cfg`: genau `21 11` für `0x0017` oder `00 13` für `0x0015`
  (hex, Reihenfolge verbindlich).

Nach dem lokalen Bau die [zusätzliche Rust-Prüfung](RUST.md#einrichtung-im-mischprofil)
ohne Port laden:

```sh
python3 -B dp_shadow.py examples/mischprofil.shadow.json --rust-setup
```

Erwartet: **Rust-Prüfung für Set_Prm und Chk_Cfg geladen** und **Nur
Plananzeige**. Das prüft die Verfügbarkeit, nicht die Kommunikation.
Die Option ist unabhängig von den übrigen Rust-Prüfungen. Fehlt das
gewählte Symbol, scheitert der Aufruf vor dem Öffnen.

Ein abgelehnter Puffer wird nicht geschrieben. Der nächste Schritt
erfordert eine Kurzquittung: genau ein empfangenes Byte `E5` und eine
dazu passende Decodierung. Ein Widerspruch sperrt die Verbindung auch
für Abschlussversuche. Bei einem reinen Vorbereitungsfehler oder einer
ausgebliebenen Antwort bleiben die bisherigen Abschluss-Nullversuche
für **bereits bestätigte** Stationen bei eindeutiger Busruhe und innerhalb
der Frist möglich. Der Lauf scheitert dennoch, die Startsperre bleibt.

Ein einzelnes `E5` trägt keine Adresse. Es beweist weder die Herkunft
noch die Wirksamkeit der Parameter. Die anschließende Diagnose und die
unabhängige Abschaltung bleiben erforderlich. Kein neuer Sendeweg,
keine Änderung am festen DPM1-Runner oder Live-Prüfstand.

### Einrichtungsaufträge in STOP vorbereiten

`--rust-setup-plan` bereitet für jede Station genau ein `Set_Prm` und ein
`Chk_Cfg` vor. Das ist etwas anderes als `--rust-setup`: Diese Option
**prüft** die Bytes zusätzlich in Rust, erzeugt sie aber nicht. Beide
Optionen lassen sich einzeln oder zusammen verwenden. Ohne Planoption
bleibt der bisherige DP-Codec für die Erzeugung zuständig.

Nach dem [lokalen Bau](RUST.md#vorbereitete-einrichtungsaufträge) ohne Port:

```sh
python3 -B dp_shadow.py examples/mischprofil.shadow.json --rust-setup-plan
python3 -B dp_shadow.py examples/mischprofil.shadow.json --rust-setup-plan --rust-setup
```

Beide Aufrufe melden **Rust-Einrichtungsplan · 6 Aufträge vorbereitet und
geprüft.** und **Nur Plananzeige. Kein Adapter geöffnet.** Die sechs
Vorlagen sind keine Sendungen. Eine doppelte Angabe von
`--rust-setup-plan` ist ein Aufruffehler (Exit 2). Fehlt die neue
Bibliotheksfunktion oder stimmt auch nur ein Auftrag nicht, kommt es
weder zum Startdialog noch zum Öffnen des Adapters.

Im [gesondert freizugebenden Nullversuch](#begrenzter-mischprofil-prüflauf)
ergänzt die Planoption die einmalige Bestätigung um `RUST-SETUP`, bei
Kombination vor `RUST-DX`. Sie erweitert keine Freigabe. Erst nach zwei
erfolgreichen Diagnoserunden passt das Steuerfeld der Station zu
`Set_Prm` (hex `7D`). Erst nach dessen Kurzquittung passt es zu
`Chk_Cfg` (hex `5D`). Die Vorlagen schalten kein Steuerfeld weiter.

Python prüft die Bytes sowohl beim Vorbereiten als auch unmittelbar
vor der Übergabe. `--rust-setup` ergänzt an beiden Stellen die zweite
Prüfung. Bei Abweichung gibt es keinen Ersatzversuch mit dem bisherigen
Codec. Es gelten dieselben STOP-, Zeit-, Empfangs- und Abschlussregeln
wie [ohne Plan](#parametrierung-und-konfiguration-vor-dem-schreiben-prüfen).
Für den übrigen Busdialog ist der DP-Treiber weiterhin nötig.

### Nullanforderungen im Mischprofil prüfen

Vor jedem `Data_Exchange` prüft `dp_shadow.py` die tatsächlich serialisierten
Bytes – **auch ohne Rust**. Maßgeblich sind der bestätigte Teilnehmer, der
geplante Master, das zu dieser Anfrage gehörende Steuerfeld und das
Stationsformat. Für `0x0017` müssen genau zwei Nullbytes enthalten sein,
für `0x0015` darf kein Ausgangsbyte mitgeschickt werden. Auch die beiden
Vorrunden und beide Abschlussrunden folgen dieser Regel. Berechnete
Sollwerte werden nicht als Ausgangsdaten verwendet.

`--rust-zero-dx` wählt zusätzlich die [unabhängige Rust-Prüfung](RUST.md#nullanforderungen-im-mischprofil)
für dieselben Bytes, auch beim begrenzten Vordergrunddienst. Sie ist
unabhängig von `--rust-fdl` (Empfang), `--rust-diagnosis` und `--rust-scan`.
Nach dem lokalen Bau die Verfügbarkeit ohne Port prüfen:

```sh
python3 -B dp_shadow.py examples/mischprofil.shadow.json --rust-zero-dx
```

Erwartet: **Rust-Prüfung der Nullanforderungen geladen** und **Nur
Plananzeige**. Das lädt die Prüfung, erzeugt aber keinen Busverkehr.
Fehlt das gewählte Symbol, scheitert der Aufruf vor dem Öffnen.

Bei einem Widerspruch wird der betreffende Puffer weder repariert noch
geschrieben. Der Versuch scheitert, die Sperre bleibt bestehen. Ein
Vorbereitungsfehler allein bedeutet keinen Fremdempfang: Bei eindeutiger
Busruhe und innerhalb der Frist bleiben separate, ebenfalls geprüfte
Abschlussversuche für bestätigte Stationen möglich. Scheitert die Prüfung
im Abschluss selbst, wird er nicht bestätigt. Bei unklarem Empfang folgt
auf dieser Verbindung kein weiteres Telegramm.

Die Prüfung gilt **nur für den Null-Datenaustausch** im Mischprofil, nicht
für Diagnose-, Parametrier- oder Konfigurationsanfragen, Live-Schütztest
oder festen DPM1-Runner. Sie bestätigt weder die tatsächliche Übertragung
noch AUS am Gerät. Keine neue Freigabe; unabhängig abschalten können.

### Eingangsdaten der DX-Antwort

`--rust-dx-input` prüft die empfangenen Eingangsdaten zusätzlich in Rust.
Die Option ist standardmäßig aus. Nach dem [Bau](RUST.md#dx-eingangsdaten)
zuerst **ohne Port** prüfen:

```sh
python3 -B dp_shadow.py examples/mischprofil.shadow.json --rust-dx-input
```

**Rust-DX-Empfang geladen** und **Nur Plananzeige** bestätigen allein
die Verfügbarkeit. Bei fehlendem Symbol scheitert die Auswahl vor dem
Öffnen. Der Zusatz `RUST-DX-IN` gehört bei einem gesondert freigegebenen
Nullversuch zum einmaligen Bestätigungstext, auch im Vordergrunddienst.
Unabhängig von `--rust-fdl` (allgemeine Rahmenprüfung), `--rust-dx-plan`
und `--rust-zero-dx` (Sendeweg). Nicht mit `--speicher`: Dort kommen
bereits Eingangsbytes ohne Empfangsrahmen an.

Vor-, Rechen- und Abschlussrunden prüfen dieselben zwei oder vier
Eingangsbytes. Ein Widerspruch zwischen Rahmen, Treiber und Rust sperrt
weitere Sendungen. Ist die Antwort dagegen eindeutig, aber die Bytezahl
für die Station falsch, wird kein Eingangsbild übernommen. Die bisherigen
Abschluss-Nullversuche bleiben bei eindeutigem Bus innerhalb der Frist
möglich. Keine Wiederholung mit einem anderen Decoder. Der Empfang
bestätigt weder physische Ausgänge noch eine sichere Abschaltung.

### Nulltelegramme vor dem Start vorbereiten

`dp_shadow.py --rust-dx-plan` lässt Rust die Nullanforderungen einmal im
STOP vorbereiten. Ohne diese Option bleibt die bisherige Bildung je
Anfrage erhalten. Nach dem [lokalen Bau](RUST.md) **ohne Port** prüfen:

```sh
python3 -B dp_shadow.py examples/mischprofil.shadow.json --rust-dx-plan
python3 -B dp_shadow.py examples/mischprofil.shadow.json --rust-dx-plan --rust-zero-dx
```

Beide Aufrufe melden **Rust-DX-Plan · 9 Nullanforderungen vorbereitet und
geprüft.** und **Nur Plananzeige. Kein Adapter geöffnet.** Drei Stationen
mal drei mögliche Steuerfelder ergeben neun Vorlagen, nicht neun
Übertragungen. Die zweite Variante prüft die vorbereiteten Bytes zusätzlich
mit dem Rust-Prüfer. Sie ersetzt nicht die Python-Pflichtprüfung.

- Die Vorlagen hängen nur von Master, Stationsadresse, Ausgangsbreite
  und Steuerfeld ab. Ein Rechenergebnis wird dem Encoder nie übergeben.
  Bei der Vorbereitung muss jede Variante stimmen, auch eine später
  nicht benutzte. Fehlt das neue Bibliothekssymbol oder ist der Plan
  fehlerhaft, gibt es keinen Startdialog und keinen Adapterzugriff.
- Für einen **separat freigegebenen** Nullversuch ergänzt die Wahl die
  einmalige Bestätigungszeile um
  `RUST-DX`, auch in der RAM-Konsole und im Vordergrunddienst. Alle
  [Voraussetzungen und Grenzen](#begrenzter-mischprofil-prüflauf)
  bleiben bestehen. Die Option allein startet nichts.
- Erst im jeweiligen Austausch wählt der Busarbeiter die Variante für
  die gerade bestätigte Station und das aktuelle Steuerfeld. Er prüft
  die ausgewählten Bytes erneut, auch nach Zurücksetzen der Steuerfelder
  für den Abschluss. `--rust-zero-dx` ergänzt auch hier die zweite Prüfung.
  Keine zusätzliche Schreibstelle, kein Wechsel zum alten Encoder bei
  einem Fehler. Die Regeln zu STOP, Fristen, unklarem Empfang und
  zulässigen Abschlussnullen gelten unverändert.

Der [Speichervergleich](RUST.md#vorbereitete-nulltelegramme) nutzt
synthetische Telegramme. Er bestätigt keine Übertragung oder Kompatibilität
mit einem installierten Treiber oder konkreten Gerät.

### Busruhe und FDL-Empfangsfenster

Typabgleich, Mischprofil und [Live-Prüfstand](LIVE.md) teilen sich den
Leser in `sentinel/profibus/live_wire.py`. Das gilt mit und ohne
Rust-Gegenprüfung, nicht für den separaten DPM1-Runner.

- Vor dem Start sind 300 ms Busruhe vorgesehen. Ein Fenster, das schon
  vor dem ersten Lesen abgelaufen ist, zählt weder als Busruhe noch
  als ausgebliebene Antwort. Die Fristen für [Antworten und Teilrahmen](#fdl-antworten-im-mischprofil-gegenprüfen)
  bleiben unverändert. Ein leerer Lesevorgang allein ist kein Timeout.
- Die Uhr muss lesbar, endlich, nicht negativ und monoton sein. Vier
  leere Lesevorgänge in Folge ohne messbaren Zeitfortschritt oder
  640 leere Rückgaben im noch offenen Fenster führen zum Abbruch.
  Ein Fragment setzt das Gesamtlimit nicht zurück. Das sind zusätzliche
  Abbruchgrenzen, **keine** Umrechnung von Leseaufrufen in Millisekunden.
  Vorwärtssprünge lassen sich nicht allgemein von verstrichener Zeit unterscheiden.
- Bei STOP während der anfänglichen Busruhe wird kein Auftrag gestartet.
  Nach dem Senden wird das offene Fenster noch ausgewertet. Sonst könnte
  die alte Antwort dem Abschaltversuch zugeordnet werden. Bei eindeutiger
  Zuordnung bleiben die vorgesehenen Abschlussprüfungen möglich. Beliebig
  verspätete Doppelantworten lassen sich so nicht ausschließen.
- Bei unzuverlässiger Empfangszeit oder mehrdeutigem Empfang wird **auf
  dieser Verbindung nichts mehr gesendet**, auch keine Abschaltnull.
  Ein vorheriges EIN kann weiter wirken. Unabhängig physisch abschalten.

Die Grenzen greifen zwischen zurückkehrenden Aufrufen. Sie unterbrechen
weder einen blockierten Treiber noch eine laufende Rahmenprüfung und
garantieren keine STOP-Latenz oder physische Busisolation.

Gezielte Offline-Tests ohne Gerät:
`python3 -B -m unittest tests.profibus.test_dp_identify tests.profibus.test_dp_shadow tests.services.test_wire_stop`.
Für optionale native Fälle ist die lokal gebaute Bibliothek erforderlich.

### FDL-Antworten im Mischprofil gegenprüfen

Die optionale [Rust-FDL-Prüfung](RUST.md#fdl-antworten) vergleicht den
empfangenen Rahmen mit den Feldern des FDL-Decoders, **bevor** der
Typabgleich oder Nullversuch sie verwendet. Das ist eine andere Prüfung
als `--rust-diagnosis`: Diese vergleicht die sechs Standardbytes mit der
DP-Diagnose. Beide Optionen sind unabhängig voneinander und von
`--rust-scan`. Sie ersetzen keine Freigabe und schalten keinen Adapter ein.

**Teilantworten:** Mit `--rust-fdl` wird bereits nach jedem nichtleeren
Leseergebnis geprüft, ob der bisherige Anfang zu einer einzelnen Antwort
passt und die Größenangabe des Decoders stimmt. Für eine Diagnose darf
nur ein noch unvollständiges SD2-Telegramm (`68`) das längere Fenster
nutzen. Bei einem oder zwei Bytes ist die Länge noch nicht bestätigt;
ein bereits erkennbar ungültiges Längenbyte wird trotzdem abgelehnt.
Die Gesamtgrenze bleibt 205 ms ab Beginn des Empfangs, sonst 55 ms.
Bei vollständiger Antwort oder ohne verlängerte Diagnose gilt zusätzlich
der Nachlauf von 10 ms ab der letzten Datenrückgabe, höchstens bis zur
Gesamtgrenze. Ein Prüfschritt startet keine dieser Fristen neu.

Bei **FDL-Länge nicht durch Rust bestätigt** oder **FDL-Längenprüfung
fehlgeschlagen** gilt dieselbe Bussperre wie bei einem widersprüchlichen
Gesamtrahmen. Auch ein gültiger Rest kann zu spät kommen, etwa wenn die
Auswertung zu lange dauert. STOP kann einen blockierenden Treiber- oder
Prüfaufruf nicht unterbrechen. Nach einem Update für `--rust-fdl` die
Bibliothek vor dem Einsatz [neu bauen](RUST.md#fdl-antworten).

Nach dem lokalen Bau die Verfügbarkeit ohne Port prüfen:

```sh
python3 -B dp_identify.py examples/mischprofil.shadow.json --rust-fdl
python3 -B dp_shadow.py examples/mischprofil.shadow.json --rust-fdl
```

Erwartet: **Rust-FDL-Prüfung geladen** und **Nur Plananzeige**. Dabei
wird keine Antwort empfangen. Die historische `--replay`-Zeile enthält
keinen FDL-Rahmen und lässt sich nicht mit `--rust-fdl` kombinieren.

Bei einem separat freigegebenen Versuch gilt die Option auch für die
Kurzquittungen, die Vorrunden und den Abschluss des Mischprofils. Eine
Kurzquittung hat weiterhin **keine Adresse**. Übereinstimmung beweist
weder die Herkunft einer Antwort noch ihre Aktualität. Ein Widerspruch
oder Ausfall der gewählten Prüfung beendet den Versuch ohne Erfolgsbeleg.
Auf dieser Verbindung folgt dann **kein weiteres Telegramm**, auch
kein Abschluss-Nulltransfer. Vor Ort unabhängig abschalten und prüfen.
Ein formal eindeutiger, aber für die Station zu kurzer DX-Datenbereich
bleibt dagegen ein Fehler des Datenaustauschs: Soweit der Bus eindeutig
bleibt, werden die vorgesehenen Abschlussrunden weiterhin versucht.

Die gemeinsame Empfangsprüfung von Typabgleich, Mischprofil und Live
berücksichtigt auch die Rückkehr aus dem Leseaufruf. Empfangene Bytes
müssen **vor** Ende des jeweiligen Fensters vorliegen. Ein verspäteter
Rest kann nicht nachträglich eine gültige Antwort vervollständigen.
Das gilt auch ohne Rust. Ein leerer Leseaufruf ist kein Fremdverkehr.

### Prüfung der Standardbytes im Mischprofil

`dp_identify.py` und `dp_shadow.py` sichern vor dem DP-Decoder die ersten
sechs Nutzbytes des erhaltenen FDL-Objekts. Status, Masteradresse und
Identnummer (High/Low) müssen exakt mit seinen Feldern übereinstimmen.
Die Prüfung des Adressrahmens, der Dienstzugänge und des Pflichtbits
bleibt erforderlich. Nur der Typabgleich darf zusätzliche Diagnosedaten
enthalten. Der Nullversuch verlangt weiterhin genau sechs Bytes und die
zur jeweiligen Phase passenden Zustände. Fremdbindung oder Master-Sperre
in den Standardbytes oder im Decoder sperrt auch Abschlussübertragungen.
Bei anderem Teilabbruch bleiben die bisherigen Abschlussregeln für schon
bestätigte Stationen bestehen.

Der gemeinsame Transport von Typabgleich, Nullversuch und getrenntem
[Live-Prüfstand](LIVE.md) prüft unmittelbar nach der Sendevorbereitung
erneut, ob bereits Empfang ansteht. Bei einem solchen Hinweis auf
Fremdverkehr wird nicht geschrieben. Auch nach der FDL-Auswertung
dürfen keine weiteren Bytes anstehen, sonst wird die Antwort nicht
übernommen. Die Prüfungen schließen die Lücke
zwischen letzter Prüfung und einem bereits begonnenen Systemaufruf nicht.
Weder diese Änderungen noch `--rust-diagnosis` erteilen eine Freigabe
für einen aktiven Versuch.

## V2-Symbole im Mischprofil zuordnen

1. Im Projektbaum **ET 200L · Mischprofil → Beispiel laden** wählen und
   den Ersatz des lokalen Entwurfs bestätigen. Prüfen: Master 0, S5 und S6
   mit je 16 DI/16 DO, danach S7 mit 32 DI. Das ist ein synthetischer Plan.
2. **ST-, KOP-, FUP- und SFC-Symbole auf Mischprofilkanäle legen → V2-Projekt öffnen**.
   [symbolik.json](../examples/symbolik.json) wählen. Die Bestätigung bindet
   die Originaldatei an diesen Plan und leert die bisherige Zuordnung.
   Weder der aktuelle ST-Editor noch der Text unter der Zuordnung ist die Quelle.
3. **Start · S5.I0 → S7 → I31** wählen, danach **Lampe · S5.Q0 → S6 → Q15**.
   Der Klick auf das Bit verbindet. S7 ist kein Ausgangsziel. Zum Ändern
   **Lösen** und das Symbol neu verbinden. Alternativ nach Schritt 2 über
   **Kanaldatei öffnen** die [Beispieldatei](../examples/mischprofil.kanaele.json)
   laden und den Ersatz bestätigen.
4. **Kanaldatei herunterladen** speichert nur die Zuordnung, auch als
   unvollständigen Entwurf. Die gespeicherte Datei kontrollieren. Zum
   Wiederöffnen denselben geordneten Plan und dieselbe V2-Datei auswählen.
   Schon andere Zeilenenden der Projektdatei verhindern die Bindung. Ein
   geänderter Plan sperrt die Zuordnung, statt Kanäle still umzustellen.
5. **Übersetzung vorprüfen** sendet erst nach Bestätigung beide vollständigen
   Dateitexte an den Simulatorserver dieser Seite. Nur mit einem vertrauten
   Server verwenden. Die manuell eingegebenen Prüfbytes werden nicht gesendet.
   Der Server prüft das zustandslose BOOL-Programm, alle verwendeten Ein- und
   Ausgänge und die Rückübersetzung in kompilierte Anweisungen. Fehlende,
   überzählige oder doppelte Bindungen und mehrfache Schreiber werden abgelehnt.
6. Erwartet: `S6.Q15 := S7.I31;`, bei Eingängen 0 die Wörter S5: 0 und S6: 0,
   S7 ohne Ausgänge. Ein bei Nulleingängen berechnetes EIN wird hervorgehoben.
   Das sind Rechenwerte, keine Rückmeldungen. Die Vorschau ersetzt **kein**
   Programm. Für den [separaten Export](#symbolisches-st-als-mischprofil-exportieren)
   die tatsächlich gespeicherte Kanaldatei statt der Beispieldatei angeben
   und die vollständige Prüfsumme vergleichen.

Beide Dateien sind UTF-8-JSON mit jeweils höchstens 64 KiB. Der Browser
benötigt WebCrypto für SHA-256 (sicherer Browserkontext). Ein unveränderter
Import behält die Dateibytes. Nach dem Bearbeiten wird die Kanaldatei kompakt
geschrieben: Bei gleicher Zuordnung bleibt der Zielhash gleich, die
Exportprüfsumme kann sich wegen der Formatierung ändern. Änderungen an Plan,
Projekt oder Zuordnung verwerfen die Vorschau. Die Prüfsummen vergleichen Daten, sie bestätigen
keine Herkunft.

`POST /api/profile-map-preview` erwartet genau `source` und `mapping` als
Dateitexte. Antwort: kanonischer Zieltext als JSON-Datei `target`,
CLI-Prüfsumme `review`, geordnete Ausgangswörter `at_zero` (ohne Ausgänge:
`null`) und `zero_sha256` für den Abgleich von Prüfsumme und Nullbild.
Keine Dateipfade, keine Übernahme, kein Buszugriff.

### V2-Original und Kanäle ohne Übersetzung prüfen

Für ST mit Zustand, etwa mit TON, CTU oder eigenen Funktionsbausteinen,
**Original und Kanäle prüfen** wählen, nicht **Übersetzung vorprüfen**.
Der Simulator kompiliert das Original in einem eigenen, unbenutzten
STOP-Kern. Er führt **keinen Scan** aus, auch nicht mit Nulleingängen.

1. Im Projektbaum **ET 200L · Mischprofil → Beispiel laden** wählen und
   den Stationsplan kontrollieren: Master 0, S5 und S6 mit je 16 DI/DO,
   S7 mit 32 DI. Unter **ST-, KOP-, FUP- und SFC-Symbole auf
   Mischprofilkanäle legen** das [V2-Projekt](../examples/zeitzaehler.json)
   und dann die [Kanaldatei](../examples/zeitzaehler.kanaele.json) öffnen.
   Alternativ die Bits von Hand zuordnen. Maßgeblich sind diese beiden
   Dateitexte, nicht der offene ST-Editor oder die Prüfbytes.
2. **Original und Kanäle prüfen** anklicken. Erst nach Bestätigung gehen
   beide vollständigen Texte an den Simulatorserver dieser Seite. Nur mit
   einem vertrauten Server verwenden. Die Anzeige vergleicht beide SHA-256,
   den Master, die geordneten E/A-Bytebreiten und jede Signalrichtung.
   Für das Beispiel müssen folgende Verbindungen erscheinen:

   | Mischprofil → Programm | Programm → Mischprofil |
   |---|---|
   | S7.I31 → Start (S5.I0) | ZeitFertig (S5.Q0) → S6.Q15 |
   | S5.I0 → Zaehlimpuls (S5.I1) | ZaehlerFertig (S5.Q1) → S5.Q3 |
   | S6.I15 → Reset (S5.I2) | |

3. Bei **Reset** auf **Lösen** klicken: Das Ergebnis verschwindet.
   Erneutes Prüfen meldet `Zuordnung für Reset (S5.I2) fehlt.` Den Eingang
   wieder mit S6.I15 verbinden, neu prüfen und die Kanaldatei herunterladen.
   Die Prüfsumme kann sich durch die neue Formatierung ändern. Für den
   [separaten Speicherlauf](../README.md#v2-st-direkt-am-gemischten-ea-abbild-prüfen)
   immer die tatsächlich gespeicherten Dateien abgleichen.

Jedes im kompilierten Hauptprogramm verwendete BOOL-Bit braucht genau
ein Symbol und eine Verbindung. Funktionsargumente und Bausteinanschlüsse
zählen mit. Nicht verwendete Symbole dürfen unverbunden bleiben; überzählige
Verbindungen, mehrere Schreiber auf dasselbe Bit, RETAIN und Wortoperationen
sind nicht zulässig. Keine Aussage über zeitliches Verhalten, Verdrahtung
oder reale Ausgänge. Kein Ziel-ST, Paket, Versand an einen Empfänger, RUN
oder Buszugriff. Die Prüfung ersetzt weder den Vergleich vor der Übernahme
noch die separate Startentscheidung.

`POST /api/profile-map-original` erwartet ausschließlich `source` und
`mapping` als UTF-8-Dateitexte (je 1 Byte bis 64 KiB). Die Antwort enthält
`project_sha256`, `mapping_sha256`, `master`, `stations` als geordnete
Tripel aus Adresse und E/A-Bytezahlen sowie `inputs` und `outputs` als
Adresspaare in Signalrichtung, je Richtung in der Reihenfolge der Kanaldatei.
Eine fehlerhafte Zuordnung ergibt HTTP 400 ohne Teilergebnis. Änderungen
am Plan, Original oder an den Verbindungen verwerfen das Prüfergebnis.

### V2-Paket im Engineering herunterladen

Die [V2-Vorprüfung](#v2-symbole-im-mischprofil-zuordnen) muss erfolgreich
sein. Für das Beispiel **Beispiel laden**, dann **V2-Projekt öffnen**
mit [symbolik.json](../examples/symbolik.json), **Kanaldatei öffnen** mit
[mischprofil.kanaele.json](../examples/mischprofil.kanaele.json) und
**Übersetzung vorprüfen**. Diese Vorprüfung sendet beide Dateien nach
Rückfrage an den Simulatorserver. Die statische Originalprüfung reicht
für ein Paket nicht aus. Zum Paketexport ist keine weitere Anfrage nötig.

1. Master, Stationen, Zuordnung, Ziel-ST und Nullbild prüfen. Bei
   **Warnung: Ausgänge EIN!** die Ursache klären. Der Download ist keine
   Einschaltfreigabe. Unter **V2-Paket für die STOP-Konsole** auf
   **Paket vorbereiten** klicken. Das erzeugt im Browser eine einzelne
   Revision 0001 mit dem vollständigen Quellprojekt, der zugehörigen
   Kanaldatei und dem geprüften ST-Zielprofil. Nicht enthalten sind der
   aktuelle Editorentwurf, Prüfbytes, Signalproben oder Betriebszustände.
2. **0001.sentinel-rev herunterladen** wählen. Die Bestätigung zeigt
   Stationen, Nullbild und beide SHA-256-Werte. Die Datei enthält auch
   Programmkommentare und Symbolnamen. Nur in einem neuen privaten Ordner
   speichern, nicht in einem bestehenden Archiv. Unveränderten Namen und
   Speicherung prüfen. Der Browser kann weder Ordnerrechte noch eine
   erfolgreiche Speicherung bestätigen.
3. [STOP-Konsole ohne Port](#eine-v2-paketrevision-direkt-in-stop-übernehmen)
   starten und mit `v2-revision-pruefen PFAD` genau diese Datei prüfen.
   Vor `uebernehmen CODE` **beide** SHA-256-Werte aus dem Browser,
   Quelltext, Zuordnung, Zieltext, Nullbild und Exportprüfsumme abgleichen.
   Die Konsole übersetzt selbst erneut. Nach der Übernahme mit `stand`
   die RAM-ID lesen, `v2-revision-vergleichen ID PFAD` muss fünfmal
   **gleich** ergeben. Die Zeile `SENTINEL-MISCHPAKET` lässt sich
   [direkt unter der Signalprobe vergleichen](#v2-paket-im-browser-vergleichen).
   Kein automatischer Transfer an einen Pi, keine Aktivierung.

Mit den beiden unveränderten Beispieldateien lautet **Mischpaket SHA-256**
`9af4c44db330460433cd27e95c211b3f703104bc87ce214d739a1b2e165f998f`.
Eine manuell erstellte Zuordnung kann andere Dateibytes ergeben.
**Revisionsdatei SHA-256** bezieht zusätzlich die Metadaten einschließlich
UTC-Zeit der Browseruhr und die Containerprüfsumme ein. Erneutes Vorbereiten
kann deshalb einen anderen Dateihash ergeben. Die Prüfsummen belegen keine
Herkunft. Bei Änderungen am Plan, an der Quelle oder der Zuordnung erneut
vorprüfen. Für KOP und FUP bleibt die vollständige Signalbildprüfung am
Terminal erforderlich.

### Signalbild von Quelle und Ziel vergleichen

Nach **Übersetzung vorprüfen** im [Beispiel mit Start und Lampe](#v2-symbole-im-mischprofil-zuordnen)
erscheint unter dem Zieltext die **Signalprobe**. Sie ist vom direkten ST
und den Prüfbytes weiter oben unabhängig. Keine Online-Anzeige, kein
Schalten und keine Rückmeldung vom Bus.

1. **Start · S7.I31** auf **AUS** lassen. **Signalbild vergleichen**
   drücken und das Senden an den vertrauten Simulatorserver bestätigen.
2. **Start** anklicken. Das stellt nur das künstliche Eingangsbild um
   und löscht das alte Ergebnis. Den Vergleich erneut auslösen.
3. **Start** wieder ausschalten und nochmals vergleichen.

| Start (Quelle S5.I0) | Prüfbytes S7 | Lampe (Quelle S5.Q0 → Ziel S6.Q15) | S6 QW |
|---|---|---|---:|
| AUS | 00000000 | AUS | 0 |
| EIN | 00000080 | EIN | 32768 |
| AUS | 00000000 | AUS | 0 |

Alle nicht gewählten Eingänge sind 0. Bei mehreren Eingangssymbolen
kann man beliebige Kombinationen wählen. Konstante Programme brauchen
keinen Eingang. Änderungen an Plan, Quelle oder Zuordnung verwerfen die
Probe. Es gibt keine automatische Wiederholung.

Jeder bestätigte Vergleich sendet die vollständige V2-Datei, die Kanaldatei,
die Prüfsumme und die Liste der eingeschalteten Eingangssymbole als
`source`, `mapping`, `review`, `active` an `POST /api/profile-map-probe`.
Der Server übersetzt erneut. Die Prüfsumme muss zur Web- oder CLI-Vorschau
passen. Sie bindet die Dateien und das Ziel, ist aber **kein Ticket**.
Der zustandslose Rechenweg benötigt keine vorherige Browsersitzung.

Zwei getrennte, temporäre Laufzeitkerne berechnen je einen Scan mit
demselben symbolischen Bild. Der Vergleich prüft das übernommene
Ziel-Eingangsbild und sämtliche Ziel-Ausgangswörter gegen die umgelegten
Quellwerte. Beide Kerne gehen anschließend in STOP. Nur bei Übereinstimmung
liefert der Server je Station Adresse, Eingangsbytes und berechnetes
Ausgangswort (ohne Ausgänge: `null`). Der Browser prüft den Bezug zur
Vorschau und zum ausgewählten Bild und zeigt die Ausgangssymbole an.
Ein übereinstimmendes Bild belegt weder alle Kombinationen noch die
Verdrahtung. Das Simulatorprojekt und der RAM-Stand bleiben unverändert.

## Kontaktplan als Mischprofil prüfen

Mit `--kop` liest **nur die lokale Übersetzung** ein V3-Projekt statt
V2-ST. Der Kontaktplan bleibt unverändert. Ziel ist ein separates
Einzelprofil mit neu kompiliertem, zustandslosem ST, kein KOP-Programm
für den Bus. Es wird nichts installiert oder gesendet.

**Kanaldatei im Browser erstellen**

1. Unter **ET 200L · Mischprofil → Beispiel laden** den synthetischen
   Plan bestätigen: Master 0, S5 und S6 mit je 16 DI/16 DO, S7 mit 32 DI.
   **ST-, KOP-, FUP- und SFC-Symbole auf Mischprofilkanäle legen → KOP V3 öffnen**
   wählen und [kontaktplan.json](../examples/kontaktplan.json) bestätigen.
   Maßgeblich ist diese Datei, nicht der aktuelle Editor oder das direkte ST.
   Eine neue Projektauswahl leert nach Bestätigung die Zuordnung.
2. Für jede Tabellenzeile unten das Symbol und die Zielstation wählen,
   dann das gewünschte Bit anklicken. Beispielsweise **Start · S5.I0 → S7 → I31**.
   Nur verwendete Kanäle stehen zur Auswahl. Belegte Bits sind gesperrt,
   für die Spule wird S7 nicht angeboten. Mit **Lösen** lässt sich eine
   Verbindung ändern. Alternativ die [Kanaldatei](../examples/kontaktplan.kanaele.json)
   über **Kanaldatei öffnen** laden und die Ersetzung bestätigen.
3. **Kanalentwurf herunterladen** sichert auch Zwischenstände. Zum Fortsetzen
   denselben geordneten Plan und die bytegleiche Projektdatei wählen.
   Bei einem abweichenden Plan ist die Bearbeitung gesperrt.
   Erst wenn kein Signal mehr offen ist, **Kanaldatei herunterladen** wählen.
   Den Speicherort und den tatsächlichen Dateinamen kontrollieren.
4. Die Anzeige **5 von 5** bedeutet nur, dass alle Signale verbunden sind.
   Die KOP-Datei und ihre Zuordnung bleiben im Browser. Es gibt hier keine
   V2-Servervorschau, Signalprobe oder Paketübernahme. Die vollständige
   Prüfung erfolgt separat am Terminal. Bei einem Download ins Projektverzeichnis:

   ```sh
   python3 -B profile_map.py --kop examples/kontaktplan.json kontaktplan.kanaele.json
   ```

   Dieselbe Zuordnung ergibt denselben Zieltext. Die kompakte Browserdatei
   hat aber andere Bytes als die eingerückte Beispieldatei. Für einen Export
   immer die tatsächlich geprüfte Datei und **deren** Prüfsumme verwenden.
   Ein unveränderter Import behält seine Originalbytes. Beide Dateien sind
   jeweils auf 64 KiB begrenzt; SHA-256 benötigt WebCrypto im sicheren Kontext.

**Vollständiger Vergleich und separater Export mit den Beispieldateien**

1. [Kontaktplan](../examples/kontaktplan.json) und [Kanaldatei](../examples/kontaktplan.kanaele.json)
   vergleichen. Das Beispiel verwendet Master 0 und die synthetischen
   Stationen S5, S6 und S7, keine ermittelten Geräte. Vorprüfung ohne Port:

   ```sh
   python3 -B profile_map.py --kop examples/kontaktplan.json examples/kontaktplan.kanaele.json
   ```

   | Maskenbit | Symbol | KOP-Quelle | Ziel |
   |---|---|---|---|
   | 0 | Start | S5.I0 | S7.I31 |
   | 1 | Freigabe | S5.I1 | S5.I0 |
   | 2 | Hand | S5.I2 | S7.I16 |
   | 3 | Sperre | S5.I3 | S6.I15 |
   | – | Lampe | S5.Q0 | S6.Q15 |

   Erwartet: **16 von 16 Eingangsbildern gleich**. Die Lampe ist nur
   bei den Masken 3, 5 und 7 EIN. Der Öffner unterbricht beide Zweige.
   Zieltext: `S6.Q15 := S7.I31 AND (S5.I0 OR S7.I16) AND NOT S6.I15;`
   Bei Eingängen null bleiben beide Ausgangswörter null. Eine Warnung
   bei einem anderen Plan bedeutet, dass bereits das Nullbild EIN ergibt.
   Optional nach [lokalem Rust-Bau](RUST.md#bauen-und-prüfen)
   `--rust-scan` ergänzen. Das kleine Beispiel bleibt auf beiden Seiten
   bei Python. Die [gewählten Kerne](RUST.md#kop-und-mischprofil-vergleichen)
   stehen im Bericht.

2. Nur nach Prüfung von Projekt, Stationen, Kanalbelegung, Zieltext
   und Nullbild exportieren. Dazu **PRÜFSUMME** durch die vollständige
   **Prüfsumme für Export** der Vorschau ersetzen. Es gelten dieselben
   [Datei- und Ordnerbedingungen wie bei V2](#symbolisches-st-als-mischprofil-exportieren).

   ```sh
   ziel=$(mktemp -d)
   python3 -B profile_map.py --kop examples/kontaktplan.json examples/kontaktplan.kanaele.json \
       --export "$ziel" PRÜFSUMME
   ```

   Der Export prüft beide Dateien und **alle** Kombinationen erneut.
   Die Prüfsumme bindet die drei Dateiinhalte, nicht die Kernwahl oder
   eine Person. Bei Änderung der Bytes erneut vorprüfen. Die neue Datei
   `mischprofil.shadow.json` enthält nur den Zielplan und das Ziel-ST.
   Sie ersetzt keine bestehende Datei. Quelle und Kanaldatei separat
   aufbewahren. Webvorschau, Paketkonsole und Paketarchiv für V2 nehmen
   keine V3-Quelle an.

3. Nur die exportierte Datei mit vorgegebenen **künstlichen** Eingängen
   nachrechnen, im selben Terminal:

   ```sh
   python3 -B dp_profile.py S5:0100 S6:0000 S7:00000080 < "$ziel/mischprofil.shadow.json"
   python3 -B dp_profile.py S5:0100 S6:0080 S7:00000080 < "$ziel/mischprofil.shadow.json"
   ```

   Die Bytes stehen in Empfangsreihenfolge. Maske 3 ergibt für S6
   **32768**, Maske 11 mit Sperre **0**. S5 berechnet jeweils 0, S7
   hat keine Ausgänge. Das ist keine physische Rückmeldung.

**Eigene Pläne:** Das Format der [V2-Kanaldatei](#symbolisches-st-als-mischprofil-exportieren)
bleibt gleich. `project_sha256` muss zu den exakten V3-Dateibytes passen
(z. B. lokal mit `sha256sum` prüfen). Ein neu exportierter Browserentwurf
kann andere Leerzeichen als die Beispieldatei haben. Für jeden benutzten
Eingang und jede Spule muss es ein Symbol und genau einen expliziten
Link geben, auch bei direkten Adressen. Mehrere Kontakte am gleichen
Eingang zählen einmal. Unbenutzte Symbole dürfen bleiben, unbenutzte
Links nicht. Keine automatische Übernahme gleich nummerierter Kanäle.

Der Abgleich ist auf zwölf verschiedene benutzte Eingänge begrenzt.
Bei mehr Eingängen wird abgebrochen, nicht stichprobenartig geprüft.
Die Maskenbits folgen der aufsteigenden Quellstation und Bitnummer.
Bis vier Eingänge zeigt der Bericht jede Maske, sonst die Anzahl der
EIN-Bilder pro Spule. Unbelegte Eingänge sind immer null. Eine aus den
KOP-Zweigen berechnete Wahrheitstabelle gibt die erwarteten Spulenwerte
vor, auch wenn beide Scans in Rust laufen. Geprüft werden die Eingänge
und die vollständigen Sollwörter, kein Stromfluss im Ziel-ST und keine
reale Verdrahtung. Beide privaten Kerne gehen
nach dem Vergleich in STOP. Fehler oder Abweichungen verhindern den Export.

## Funktionsplan als Mischprofil prüfen

Das Engineering erstellt die Kanaldatei lokal. Erst `--fup` am Terminal
vergleicht den vollständigen Funktionsplan mit dem übersetzten Ziel.
Wie bei [KOP](#kontaktplan-als-mischprofil-prüfen) entsteht
ein separates, zustandsloses ST-Profil. Der Funktionsplan bleibt unverändert.
Kein Port, keine Installation und keine Freigabe. Die Webvorschau und die
Paketfunktionen für V2 akzeptieren keine V4-Quelle.

1. [Funktionsplan](../examples/funktionsplan.json) mit der
   [Kanaldatei](../examples/funktionsplan.kanaele.json) vergleichen.
   Der synthetische Plan verwendet Master 0, S5 und S6 mit je 16 DI/16 DO
   sowie S7 mit 32 DI. Keine ermittelten Geräte.

   | Maskenbit | Symbol | FUP-Quelle | Ziel |
   |---|---|---|---|
   | 0 | Wahl | S5.I0 | S7.I31 |
   | 1 | Links | S5.I1 | S5.I0 |
   | 2 | Rechts | S5.I2 | S7.I16 |
   | – | Lampe | S5.Q0 | S6.Q15 |

   **Kanaldatei selbst erstellen:** Unter **ET 200L · Mischprofil → Beispiel
   laden** den Plan bestätigen. Dann **ST-, KOP-, FUP- und SFC-Symbole auf
   Mischprofilkanäle legen → FUP V4 öffnen** wählen. Die Originaldatei
   `funktionsplan.json` öffnen und Master, Stationen und Dateihash prüfen.
   Nur die gewählte Datei zählt, nicht der Editor oder das direkte ST.
   Ein unfertiger Plan mit offenem Pin lässt sich im FUP-Editor nacharbeiten,
   aber hier nicht zuordnen.

   Für jede Zeile der Tabelle erst das Symbol und die Zielstation wählen,
   dann das freie Bit anklicken. Bei `Wahl` zeigt die Oberfläche **IN #1**
   mit Pin 0 an #4 und #5 und dem erreichbaren **OUT #8**. Die Anzeige
   beschreibt Leitungswege, keine Messwerte. Für `Lampe` steht S7 nicht zur
   Wahl. **Lösen** gibt ein Bit wieder frei. **Kanalentwurf herunterladen**
   und **Kanaldatei öffnen** erlauben eine Pause; der Entwurf passt nur
   zur bytegleichen Quelle und zum selben geordneten Plan.

   Nach der vierten Verbindung **Kanaldatei herunterladen** wählen.
   „Noch nicht geprüft“ bedeutet: Die Zuordnung ist vollständig, die
   Übersetzung und die Signalbilder sind noch offen. Bei mehr als zwölf
   verwendeten Eingängen ist nur ein Entwurf möglich, keine Prüfung.
   Die FUP-Dateien werden nicht zur V2-Vorschau gesendet. SHA-256 erfordert
   WebCrypto in einem sicheren Browserkontext.

2. Beide Dateien vorprüfen. Die vier Verbindungen sind ausdrücklich
   vorgegeben. Der Abzweig von `Wahl` braucht nur **eine** Zuordnung.
   Bei eigener Zuordnung hier und beim Export in Schritt 3 den Pfad zur
   heruntergeladenen `funktionsplan.kanaele.json` einsetzen. Auch bloß
   andere Leerzeichen ändern die Prüfsumme für den Export.

   ```sh
   python3 -B profile_map.py --fup examples/funktionsplan.json examples/funktionsplan.kanaele.json
   ```

   Erwartet: **8 von 8 Eingangsbildern gleich**, beide Prüfkerne in STOP.
   Die Lampe folgt bei Wahl = 1 dem Eingang Links, sonst Rechts. Sie ist
   nur bei den Masken **3, 4, 6 und 7** EIN. Bei Nulleingängen bleiben beide
   Ausgangswörter null. Zieltext (UND bindet stärker als ODER):

   ```st
   S6.Q15 := S7.I31 AND S5.I0 OR NOT S7.I31 AND S7.I16;
   ```

   Optional nach [lokalem Rust-Bau](RUST.md#bauen-und-prüfen)
   `--rust-scan` ergänzen. Beide [Kerne](RUST.md#fup-und-mischprofil-vergleichen)
   werden unabhängig ausgewählt. Dieses kleine Beispiel bleibt bei Python.

3. Nur nach Abgleich der Dateien, Kanalbelegung, Ergebnisse, Nullbildwarnung
   und des Zieltexts exportieren. **PRÜFSUMME** durch die vollständige
   **Prüfsumme für Export** aus Schritt 2 ersetzen. Es gelten dieselben
   [Anforderungen an den Zielordner](#symbolisches-st-als-mischprofil-exportieren).
   Der Export liest beide Dateien erneut, wiederholt alle Vergleiche und legt
   nur eine neue `mischprofil.shadow.json` an. Die Prüfsumme bindet die
   Dateibytes von Quelle, Zuordnung und Ziel, bestätigt aber keine Herkunft.

   ```sh
   ziel=$(mktemp -d)
   python3 -B profile_map.py --fup examples/funktionsplan.json examples/funktionsplan.kanaele.json \
       --export "$ziel" PRÜFSUMME
   ```

4. Im selben Terminal nur die Zieldatei mit künstlichen Eingängen prüfen:

   ```sh
   python3 -B dp_profile.py S5:0000 S6:0000 S7:00000100 < "$ziel/mischprofil.shadow.json"
   python3 -B dp_profile.py S5:0000 S6:0000 S7:00000180 < "$ziel/mischprofil.shadow.json"
   ```

   S7.I16 ist in beiden Bildern EIN. S7.I31 wechselt von 0 auf 1.
   Bei Links = 0 muss S6 deshalb von **32768** (Maske 4) auf **0**
   (Maske 5) wechseln. Kein Nachweis einer physischen Rückmeldung.

**Eigene Pläne:** Dieselbe Kanaldateistruktur wie für KOP verwenden.
`project_sha256` muss zu den exakten V4-Dateibytes passen. Jede verwendete
Eingangsadresse und jeder OUT braucht ein Symbol und eine eindeutige Bindung,
auch bei direkten Operanden. Kein zusätzlicher Link für ungenutzte Symbole.
Die Maskenbits folgen der aufsteigenden Quellstation und Bitnummer; bis zu
zwölf verschiedene Eingänge werden vollständig geprüft, mehr werden abgewiesen.
Bis vier zeigt der Bericht jede Maske, sonst die EIN-Anzahl je OUT.

Nicht jeder gültige Simulatorgraph ist als ST-Profil darstellbar. Mehrere
Abnehmer können im ST wiederholte Teilausdrücke erfordern. Die Übersetzung
begrenzt bereits jeden Zwischenausdruck auf 256 Schritte und hebt unmittelbar
aufeinanderfolgende Negationen paarweise auf. Der ST-Parser begrenzt die
Schachtelung weiterhin auf 32 Ebenen. Quelle, Kanaldatei und Ziel dürfen
jeweils höchstens 64 KiB groß sein. Fehler im Vergleich verhindern den Export.

Für V2, KOP und FUP gilt: Vor dem Anlegen der Zieldatei muss die vollständige
Berichtsausgabe gelungen sein. Fehlt die Standardausgabe oder scheitert sie,
gibt es keine Erfolgsbestätigung. Scheitert erst die abschließende Ausgabe,
kann die Datei schon vorhanden sein. Ziel prüfen, nicht blind wiederholen.

Das Mischprofil prüft vor der Anzeige der berechneten Wörter auch reine
Eingangsstationen. Ein unerwartetes Sollbit dort ist ein Scanfehler und
beendet den Prüflauf. Im getrennten Nullversuch gelten weiterhin die
Abschlussregeln und die Wiederanlaufsperre.

## Schrittkette mit Mischprofilkanälen prüfen

Mit [**SFC V5 öffnen**](SFC.md#kanaldatei-im-browser-erstellen) lassen sich
die verwendeten Ein- und Ausgänge im Browser ausdrücklich zuordnen.
Für **SFC V5** gibt es eine [separate Offline-Bildfolge](SFC.md#sfc-mit-mischprofilkanälen-erproben)
mit `sfc_profile.py` und `examples/schrittkette.kanaele.json`. Die Kanaldatei
verwendet dasselbe Format wie KOP/FUP, aber der Zustand bleibt über alle
Bilder im V5-Kern erhalten. Die berechneten Zielwörter sind reine
Vergleichswerte. Kein ST-Export, keine Übernahme in die STOP-Konsole und
keine Übertragung von SFC-Ausgängen. Der Mischprofildienst kann die Kette
optional [mit denselben Eingängen auswerten](#sfc-nebenrechnung-im-nullversuch).

## Symbolisches ST als Mischprofil exportieren

Nur Offline-Übersetzung. Anders als beim [festen Runner](KANALZUORDNUNG.md)
werden die Ziele nach Stationsadresse, Richtung und Bit angegeben.
Keine Übernahme eines gleich nummerierten Simulatoranschlusses und
keine Aussage über die reale Verdrahtung.

1. Im Projektordner das [V2-Projekt](../examples/symbolik.json) und die
   [Kanaldatei](../examples/mischprofil.kanaele.json) prüfen:

   ```sh
   python3 -B profile_map.py examples/symbolik.json examples/mischprofil.kanaele.json
   ```

   Erwartet: Start von S5.I0 auf S7.I31, Lampe von S5.Q0 auf S6.Q15.
   Der Zieltext lautet `S6.Q15 := S7.I31;`. Der Plan enthält weiter
   S5, S6 und S7 in dieser Reihenfolge, Master 0. Bei Nulleingängen
   sind beide berechneten Ausgangswörter 0. **Vor dem Export** alle
   Kanäle, Typen, Reihenfolge, Zieltext und Nullbild prüfen, besonders
   die Warnung bei einem schon für Nulleingänge berechneten EIN.
2. Nur wenn das Ergebnis stimmt, die vollständige **Prüfsumme für Export**
   aus der letzten Zeile einsetzen, nicht den Hash der Zieldatei:

   ```sh
   ziel=$(mktemp -d)
   python3 -B profile_map.py examples/symbolik.json examples/mischprofil.kanaele.json \
       --export "$ziel" PRÜFSUMME
   printf '%s\n' "$ziel/mischprofil.shadow.json"
   ```

   Beide Eingaben werden erneut gelesen und kompiliert. Jede Byteänderung
   an Projekt, Zuordnung oder Ziel erfordert eine neue Vorschau. Die
   Prüfsumme ist kein Berechtigungsnachweis. Der Export legt ausschließlich
   eine neue Datei `mischprofil.shadow.json` an. Bestehende Ziele werden
   nicht ersetzt. Nach unbestätigter Veröffentlichung zuerst das Ziel prüfen.
3. Für [Projekt, Kanaldatei und Ziel als Paket](#v2-paket-in-der-stop-konsole)
   stattdessen dort fortfahren. Für das **Einzelprofil** ohne Port
   `python3 -B dp_shadow.py --console` starten. Mit
   `pruefen PFAD` den ausgegebenen Dateipfad angeben. Dateihash und
   Vorschau vergleichen, dann ausdrücklich `uebernehmen CODE`. In
   `probe ID S5:0000 S6:0000 S7:00000080` die übernommene RAM-ID
   einsetzen. S6 berechnet 32768, mit `S7:00000000` wieder 0. S5 bleibt
   bei 0, S7 hat keine Ausgänge. Die Konsole bleibt in STOP. Mit
   `ende` schließen. Der Export enthält nur Zielplan und Ziel-ST;
   Quellprojekt und Kanaldatei separat aufbewahren. Spätere Änderungen
   daran ändern weder die exportierte Datei noch die RAM-Kopie.

**Eigene Zuordnung:** `sentinel-profile-map` Version 1 enthält genau
`format`, `version`, `project_sha256` (kleingeschriebener SHA-256 der
originalen Projektdatei, einschließlich Zeilenenden), `master`,
`stations` wie im Mischprofil und `links`. Bei einem geänderten Projekt
alle Bindungen erneut prüfen, bevor der Hash angepasst wird. Jeder
Link enthält `symbol` in exakter Schreibweise, `address`, `port` (I oder Q)
und `bit`. Ident 23: I0–15 und Q0–15; Ident 21: I0–31, keine Ausgänge.
Bis 32 Stationen offline, keine Erweiterung der aktiven Grenze von drei.

Nur zustandsloses BOOL-ST in V2 mit 1–256 Symbolen. Jeder verwendete
Kanal, auch eine direkte Adresse, braucht ein Symbol und genau einen
Link. Doppelte Zielkanäle, mehrfache Schreiber, unbenutzte Links, nicht
passende Richtungen, VAR, Bausteine und Grafik werden abgewiesen.
Der Übersetzer vergleicht den geordneten Plan und alle neu kompilierten
Zuweisungen mit der umgesetzten Quelllogik, nicht nur das Nullbild.

Je Datei maximal 64 KiB, UTF-8. Lokales Linux mit vertrauenswürdigem
procfs, regulären Eingabedateien, stabilen Pfaden und eigenem privatem
Zielordner (0700). Keine Symlinks als Endpunkte. Das Zieldateisystem
muss unbenannte Dateien (`O_TMPFILE`) und Hardlinks unterstützen.
Erst nach Synchronisation und Bytevergleich wird die Datei (0600)
über ihren offenen Deskriptor sichtbar gemacht. Anschließend werden
Ordner, Dateiname, Rechte und Inhalt nochmals geprüft. Kein Buszugriff,
kein automatischer Start und kein Schreibzugriff auf bestehende Projekte.

## Mischprofil in den RAM übernehmen

Mit `python3 -B dp_shadow.py --console` startet eine eigene lokale
STOP-Konsole ohne Port. Sie liest das im Mischprofil-Editor gespeicherte
JSON, keine Zuordnungsdatei des Festplans. Ein Beispiel für den Dialog:

1. `pruefen examples/mischprofil.shadow.json` zeigt Master, Typen,
   Nullbild samt möglicher EIN-Warnung, ST als JSON-Text, Dateihash und
   gegebenenfalls den Stand, der ersetzt würde. Noch kein Austausch.
2. Nach Abgleich die angezeigte Zeile `uebernehmen CODE` als nächsten
   Befehl eingeben. Die Konsole liest die reguläre Datei erneut und prüft
   sämtliche Bytes und das Prüfergebnis. Bei Fehler bleibt der alte
   RAM-Stand erhalten. Auch eine identische Neuübernahme bekommt eine
   neue ID. Jeder andere Befehl verwirft den offenen Code.
3. `stand` zeigt den übernommenen Stand samt ID, Hashes und Vorschau.
   `vergleichen examples/mischprofil.shadow.json` unterscheidet
   **Dateibytes** von **Plan und ST**. JSON-Einrückung und Reihenfolge der
   Objektschlüssel ändern nur die Bytes. Stationsreihenfolge, Master,
   Typen und jedes Zeichen im ST zählen zum Plan mit Programm.
4. In `probe ID S5:0000 S6:0100 S7:01000080` die ID aus Schritt 3
   einsetzen. Erwartet: S5 = 32768, S6 = 1, S7 ohne Ausgänge. Die Probe
   verlangt alle Eingänge und liest nur den RAM-Stand, nicht die Datei.
   Mit der optionalen Startoption `--rust-scan` zeigt sie den gewählten
   Kern und die Eingangsdekodierung an. Vorschau und Zweitprüfung für die
   Übernahme bleiben in Python.
5. `stop` verwirft nur eine offene Übernahme. `ende`, EOF oder
   Prozessende löschen den flüchtigen Stand. Kein Dienst, keine
   Wiederaufnahme und kein Upload auf einen anderen Rechner.

Nur bei **zusätzlichen** Port- und Rundenoptionen gelten alle Bedingungen
des [aktiven Versuchs](#begrenzter-mischprofil-prüflauf). Dann kann
`nulllauf ID` mit der aktuellen ID und ohne offene Übernahme den
separaten Startdialog aufrufen. Erst dessen vollständige Bestätigung
mit Stand-ID, Hashpräfix und neuer Zufallszahl erlaubt einen einmaligen
Versuch mit genau den übernommenen Bytes. Danach endet die Konsole.
Ohne den optionalen Vordergrunddienst gibt es während des Versuchs
keine Befehlseingabe, Abbruch über Ctrl+C.
Das erfolgreiche Ergebnis nennt ID und Dateihash. Die ID ist kein
Berechtigungsnachweis. Nur ein vertrauenswürdiger lokaler Bediener;
kein Netzwerkzugang. `tests/projects/test_profile_console.py` prüft Dateitausch,
veraltete IDs, Dialogabbruch und Nullanforderungen am Speichertransport.

### Eingangsfolge am installierten Ziel simulieren

`python3 -B dp_shadow.py --console` **ohne Port** starten. Wie
[oben](#mischprofil-in-den-ram-übernehmen) das Beispiel
`examples/mischprofil.shadow.json` prüfen, übernehmen und die ID mit
`stand` kontrollieren. Diese Zeile **in der Konsole**, nicht in der
Shell, mit der vollständigen ID eingeben:

```text
simuliere ID 40 S5:0000 S6:0000 S7:00000000 | S5:0000 S6:0100 S7:01000080 | S5:0000 S6:0000 S7:00000000
```

| Runde | Simulierter Start | S6.IW | S7.IW | S5 berechnet | S6 berechnet |
|---|---:|---:|---:|---:|---:|
| 1 | 0 ms | 0 | 0 | 0 | 0 |
| 2 | 40 ms | 1 | 2147483649 | 32768 | 1 |
| 3 | 80 ms | 0 | 0 | 0 | 0 |

S7 hat keine Ausgänge. Die Eingaben sind Bytes in Empfangsreihenfolge,
also niederwertiges Byte zuerst. Die Stationsreihenfolge beim Eingeben
ist frei, die Anzeige folgt dem Plan. Pro Bild jede Station genau einmal
und vollständig angeben, auch bei unverändertem Wert. Kein Fortschreiben
fehlender Wörter. Bei einem Fehler in Bild 3 startet **keine** Runde der
Folge. `Abgelehnt:` ist ein Befehlsfehler, auch wenn die Sitzung später
mit Exit 0 endet.

- Der erste Wert nach der ID ist der ganzzahlige Takt in Millisekunden
  (1–299, ohne führende Null). 2–256 Bilder mit `|` trennen. Letzter
  Start vor 10000 ms. Für diesen Befehl nur ASCII und höchstens **4095
  Byte einschließlich Zeilenende** verwenden. Bei 4096 Byte könnte das
  Terminal bereits weitere Bilder verworfen haben. Die Konsole beendet
  dann die Sitzung, statt nur den Anfang zu simulieren. Die Zeilenlänge
  begrenzt die Bildzahl zusätzlich: Bei drei Stationen wie im Beispiel,
  Takt 40 und `|` ohne umgebende Leerzeichen passen 144 Bilder in eine
  Zeile. Keine Wartezeit zwischen den Runden, keine Laufzeitmessung.
- Anders als bei wiederholtem `probe` läuft die Folge auf **einem**
  privaten Kern. Jedes Bild ergibt genau einen Scan. Die Folge ist nur
  gültig mit vollständiger Ausgabe bis
  **Simulation beendet · Kern-STOP · alle Sollwörter 0**. Die berechneten
  Werte sind keine Busbefehle oder Rückmeldungen. Kein Zustandsübertrag
  zum nächsten Befehl, kein Laufbeleg und keine automatische Wiederholung.
- Auch nach Paket- oder Revisionsübernahme, einschließlich
  `profile_transfer.py`, wird die aktuelle ID verlangt. Ein offener
  Übernahmevorschlag verfällt und die Simulation wird abgelehnt. Die
  Konsole prüft zuerst alle Eingaben, dann das vollständige Paket
  einschließlich seiner Prüfscans. Simuliert wird danach nur
  das übernommene Ziel-ST, nicht separat das Quellprojekt oder der
  KOP-/FUP-Graph. `--rust-scan` erlaubt wie bei `probe` die automatische
  Kernwahl. Der Befehl erteilt keine Start- oder Gerätefreigabe.
- Ein Befehlsleser: `stop` in der nächsten Zeile unterbricht die endliche
  Berechnung nicht. Erst nach ihrem STOP wird die Folge ausgegeben und
  anschließend der nächste Befehl gelesen. Mit `ende` die Sitzung verlassen.

Offline-Prüfung mit synthetischen Eingängen und lokal gebauter Bibliothek:

```sh
python3 -B -m unittest tests.projects.test_profile_simulation tests.projects.test_profile_console \
  tests.profibus.test_dp_profile tests.projects.test_profile_replay tests.projects.test_profile_transfer
```

### Speicherlauf mit einzelnen Eingaben und STOP

Mit `python3 -B dp_shadow.py --speicher` öffnest du eine **eigene
Offline-Konsole**. Für den manuellen Lauf ist nur `--rust-scan` optional.
Kein Port, kein Projektkanal und kein Start eines Busversuchs. Hier
bestimmst du den Zeitpunkt jedes einzelnen Scans. Anders als bei
[`simuliere`](#eingangsfolge-am-installierten-ziel-simulieren) müssen
die Bilder nicht im Voraus feststehen oder zusammen in eine Zeile passen.

1. `pruefen examples/mischprofil.shadow.json` eingeben, Ziel und
   Vorschau prüfen, dann mit dem angezeigten `uebernehmen CODE` bestätigen.
   Alternativ ist eine [geprüfte Paketrevision](#eine-v2-paketrevision-direkt-in-stop-übernehmen)
   möglich. Das Ziel ist immer das übernommene Mischprofil-ST.
2. Mit `stand` die RAM-ID und beide Prüfsummen abgleichen. Diese ID in
   `speicher-start ID` einsetzen. Der Befehl verbraucht den einzigen
   Startversuch der Sitzung. Falsche ID oder offene Übernahme: Abbruch.
3. **Speicher bereit** abwarten. Dann jede folgende Zeile einzeln mit
   Enter abschließen. Während des Laufs gibt es keine weitere Aufforderung:

   ```text
   bild S5:0000 S6:0000 S7:00000000
   bild S5:0000 S6:0100 S7:01000080
   bild S5:0000 S6:0000 S7:00000000
   stop
   ```

4. Erst nach `stop` erscheint die Folge. Erwartet: S5 berechnet
   **0 → 32768 → 0**, S6 **0 → 1 → 0**, S7 nur Eingänge.
   Bei mindestens zwei Bildern zusätzlich Min/Mittel/Max der tatsächlichen
   Scan-Startabstände **einschließlich Bedienzeit**. Ein gültiger Abschluss
   erfordert die vollständige Ausgabe bis **Speicherlauf beendet ·
   Kern-STOP · alle Sollwörter 0** und Exit 0. Das Programm endet, auch
   wenn noch weitere Eingaben warten. Keine automatische Wiederaufnahme.

Das erste vollständige Bild startet RUN auf dem privaten Kern. Jedes
`bild` erfordert die vollständigen Eingangsbytes aller Stationen wie bei
`simuliere` und löst genau einen Scan aus. Beim Warten wird kein Bild
wiederholt. Zwischen den Scans bleibt nur der letzte private Zustand
erhalten. `stop` ohne Bild ist zulässig und ergibt null Scans. Es werden
höchstens 256 Bilder angenommen; danach ist **nur noch** `stop` erlaubt.
Vor dem Start sind Projektprüfung, Übernahme und Vergleich möglich,
aber keine Einzelproben oder `simuliere`. Mit `ende` verlässt du die
Konsole ohne Lauf. Ein erfolgreicher Prozessabschluss allein belegt
daher keinen ausgeführten Lauf.

- Ab Beginn der Bereitschaftsmeldung gelten insgesamt **weniger als
  60 Sekunden** einschließlich Ausgabe dieser Meldung, Eingabewartezeit,
  Prüfungen, Scans, STOP und Aufbereitung des Abschlussberichts. Abgelaufene
  Frist, ungültige Uhr, anderes Kommando, unvollständiges Bild, EOF statt
  `stop`, Scanfehler oder Standwechsel: Abbruch ohne erfolgreichen Bericht.
  Keine neue Frist durch weitere Eingaben. Nur die abschließende Ausgabe
  selbst liegt außerhalb des Zeitfensters.
- Linux, genau ein Leser, unverändertes Terminal im kanonischen Zeilenmodus
  oder eigene lokale Pipe. UTF-8, pro Zeile höchstens 4095 Byte einschließlich
  LF; im Lauf nur ASCII mit LF. Reihenfolge der Befehle zählt, keine
  Vorrangwarteschlange. Im Terminal Enter drücken, nicht Strg+D als
  Zeilenabschluss verwenden.
- Die Prüfung setzt eine zuverlässige monotone Uhr, unveränderte Deskriptoren
  und zurückkehrende Aufrufe voraus. Sie kann einen blockierenden Schreib-,
  System- oder nativen Aufruf nicht abbrechen. Bei Ausgabefehlern können
  Teile des Berichts sichtbar sein. Kein Echtzeitbetrieb, kein elektrischer
  AUS-Nachweis, keine Gerätefreigabe. Keine Laufbelege oder Messwerte vom Bus.

Offline mit lokal gebauter Bibliothek: `python3 -B -m unittest
tests.projects.test_profile_memory tests.projects.test_profile_simulation
tests.projects.test_profile_console tests.profibus.test_dp_shadow`.
Die Prozessprüfung verwendet anonyme Pipes, die Terminalprüfung ein
Testdoppel. [Messweg und Rust-Auswahl](RUST.md#einzelbilder-im-speicherlauf).

### Zyklischer Speicherlauf ohne Browser

Der Befehl `takt-start ID TAKT_MS ANZAHL` lässt das übernommene Ziel-ST
selbsttätig laufen. Er ist **nur** in `python3 -B dp_shadow.py --speicher`
verfügbar, wahlweise mit `--rust-scan`, `--rust-takt` oder beiden.
Kein Port, keine Busfreigabe.
Wie beim [manuellen Speicherlauf](#speicherlauf-mit-einzelnen-eingaben-und-stop)
zuerst das Projekt prüfen, übernehmen und die RAM-ID mit `stand` abgleichen.
Dann **anstelle** von `speicher-start` zum Beispiel:

1. `takt-start ID 500 20` mit der aktuellen ID eingeben, **Speicher bereit**
   abwarten. Das erste vollständige Bild startet den ersten Scan sofort:
   `bild S5:0000 S6:0000 S7:00000000`.
2. Ohne weitere Eingaben wird dasselbe Bild alle 500 ms neu berechnet.
   Für `examples/mischprofil.shadow.json` sind S5 und S6 zunächst 0.
   Etwa zur Hälfte der Laufzeit
   `bild S5:0000 S6:0100 S7:01000080` mit Enter abschicken. Ab dem
   nächsten Scan mit diesem Bild berechnet S5 **32768**, S6 **1**.
   S7 hat keine Ausgänge. Der genaue Umschaltpunkt hängt von der Eingabe ab.
3. Nach 20 Scans (letzter Sollstart bei +9500 ms) folgt automatisch
   Kern-STOP. Alternativ mit `stop` früher beenden, auch vor dem ersten
   Bild. Erst nach bestätigtem STOP erscheinen Grund (**Anzahl erreicht**
   oder **Bediener-STOP**), tatsächliche Startabstände und Rechenwerte.
   Die vollständige Schlusszeile und Exit 0 sind weiterhin erforderlich.
   Für einen neuen Lauf Sitzung neu starten, prüfen und übernehmen.

**Taktregeln:** 10–1000 ms, 2–256 Scans, nur ganze Dezimalzahlen ohne
führende Nullen. `(ANZAHL − 1) × TAKT_MS` muss unter 60000 ms liegen.
Die 60-s-Gesamtfrist läuft bereits ab Bereitschaftsausgabe, nicht erst
ab dem ersten Bild. Eingabe- und Abschlusszeit einplanen.

- Pro Intervall höchstens ein neues vollständiges Bild. Ein gelesenes
  `stop` verwirft auch eine vorgemerkte Änderung. Eine zweite Änderung,
  ein ungültiges Bild, eine am Takt nur teilweise gelesene Pipe-Zeile oder
  EOF während der Eingabewartezeit bricht den Lauf ohne Erfolgsbericht ab.
  Eine Pipe deshalb bis zum Abschluss offen halten oder `stop` senden.
- Alle Solltermine beziehen sich auf den ersten Scanstart. Es gibt keine
  nachträgliche Verschiebung des Rasters. Jeder Scan muss im eigenen
  Intervall beginnen und **vor** dessen Ende bestätigt sein. Bei einem
  verpassten Intervall: Abbruch und STOP statt Nachholen. Ein verspäteter
  Start kann den Abstand zum nächsten Scan verkürzen.
- STOP wird in den Wartezeiten gelesen. Bereits gestartete Aufrufe lassen
  sich damit nicht unterbrechen. Zwischen letzter Eingabeprüfung und Scan
  können neue Befehle eintreffen. Das ist weder ein unabhängiger Watchdog
  noch ein Nachweis für reale Zykluszeiten oder eine elektrische Abschaltung.

**Zeitfenster zusätzlich in Rust prüfen:** Nach dem [lokalen Bau](RUST.md#bauen-und-prüfen)
die Konsole mit `python3 -B dp_shadow.py --speicher --rust-takt` öffnen.
Die Schritte oben bleiben gleich. Bei **Speicher bereit** muss
**Taktprüfung Rust** stehen. Der Scankern darf dabei Python sein.
Nach jedem bestätigten Bild prüft Rust die Zeitstempel gegen das feste
Raster. Auch die Prüfung selbst muss vor dem nächsten Termin enden.
Fehlt die Funktion in der Bibliothek oder weichen die Prüfungen
voneinander ab, endet der Versuch ohne Ersatzlauf und ohne Ergebnisbericht.
Fehlerprobe in einer eigenen Sitzung: Mit `--rust-takt` nach der Übernahme
`speicher-start ID` statt `takt-start` eingeben. Erwartet: Abbruch vor
Bereitschaft mit `Rust-Taktprüfung erfordert takt-start.` und Exit 1.
Die Zusatzprüfung ist kein eigener Taktgeber.
[Verfahren, Grenzen und Messung](RUST.md#absolute-taktprüfung-im-speicherlauf).

Prüfung: `python3 -B -m unittest tests.projects.test_profile_memory.CyclicTests`
mit lokaler Rust-Bibliothek. [Messweg und Grenzen](RUST.md#zyklischer-speicherlauf).

### KOP und FUP mit dem RAM-Ziel vergleichen

Ist das installierte Mischprofil noch das Ziel des aktuellen Kontakt- oder
Funktionsplans? Dazu die beiden Quelldateien erneut prüfen. Ein früherer
Export auf der Festplatte wird nicht für den Vergleich benötigt.

1. Zum Nachspielen zunächst den [FUP-Export](#funktionsplan-als-mischprofil-prüfen)
   in einem eigenen Ordner erstellen. Im Projektverzeichnis
   `python3 -B dp_shadow.py --console` starten. Mit `pruefen PFAD` den
   tatsächlichen Pfad zur exportierten `mischprofil.shadow.json` angeben.
   Erst nach Sichtprüfung `uebernehmen CODE` eingeben, dann `stand`.
2. Im folgenden Dialog `ID` durch die vollständige RAM-Stand-ID ersetzen.
   Es ist **nicht** der Übernahmecode oder eine Prüfsumme.

   ```text
   fup-vergleichen ID examples
   kop-vergleichen ID examples
   stand
   ende
   ```

3. Beim FUP-Beispiel müssen **Profilbytes: gleich** und **Plan und ST:
   gleich** stehen. Die Übersetzung ergibt 8 von 8 gleiche Eingangsbilder.
   Beim anschließenden KOP-Vergleich bleiben dieselben Stationen, aber der
   Kontaktplan erzeugt anderen ST-Text: **Plan und ST: abweichend**,
   **Abweichung: ST-Text**. Die 16 von 16 gleichen Eingangsbilder belegen
   nur die Übereinstimmung von KOP mit **seiner eigenen** Übersetzung.
   `stand` zeigt unverändert die ID und die Hashes des übernommenen FUP-Ziels.
   Mit einem [KOP-Export](#kontaktplan-als-mischprofil-prüfen) im RAM sind
   entsprechend der KOP-Vergleich positiv und der FUP-Vergleich negativ.

Für eigene Dateien `examples` durch einen vertrauenswürdigen, während des
Lesens unveränderten Quellordner ersetzen. Leerzeichen im Pfad sind ohne
Anführungszeichen möglich. Die Dateinamen sind fest:

| Befehl | Projekt | Zuordnung |
|---|---|---|
| `kop-vergleichen ID ORDNER` | `kontaktplan.json` (V3) | `kontaktplan.kanaele.json` |
| `fup-vergleichen ID ORDNER` | `funktionsplan.json` (V4) | `funktionsplan.kanaele.json` |

Jeweils zwei reguläre Dateien bis 64 KiB, keine symbolischen Links als
Datei oder letzter Ordner. Das Lesen über denselben geöffneten Ordner
ist kein atomarer Schnappschuss. Beide Befehle verlangen die aktuelle ID,
verwerfen eine offene Übernahme und lehnen in diesem Fall den Vergleich ab.
Die Option `--rust-scan` der Konsole gilt auch für die privaten Prüfkerne.
Es gelten dieselben Grenzen wie bei der Terminalprüfung mit `profile_map.py`.

**Profilbytes** vergleicht den neu errechneten Export mit den ursprünglich
übernommenen Profilbytes. **Plan und ST** ignoriert nur die JSON-Darstellung;
Master, Stationsfolge mit Typen und ST-Text müssen exakt übereinstimmen.
Es geht nicht um logische Gleichwertigkeit. Auch aus einem anderen Projekt
kann derselbe Zieltext entstehen. Der Vergleich installiert weder Grafik
noch Zuordnung, bestätigt keine Herkunft und ersetzt keinen V2-Paketvergleich.
Er schreibt keine Datei, erteilt keine Freigabe und öffnet keinen Adapter.

Nur einen vollständigen Bericht bis **Ende Zielvergleich** mit passender
ID auswerten. Bei erkannter kurzer oder fehlgeschlagener Konsolenausgabe
endet die Sitzung vor dem nächsten Befehl. Eine erfolgreiche Ausgabe
beweist nicht, dass der Bediener den Bericht gelesen hat.

### Grafikziel im Engineering vergleichen

Nach dem [Zielvergleich in STOP](#kop-und-fup-mit-dem-ram-ziel-vergleichen)
kannst du die Kopie des Ergebnisses den geöffneten Dateien zuordnen.
Dafür ist kein erneuter Export nötig.

1. In der Konsole den vollständigen Bericht bis **Ende Zielvergleich** lesen.
   Die RAM-ID mit `stand` abgleichen. Nur die anschließende Zeile
   `SENTINEL-GRAFIKZIEL 1 …` kopieren. Sie erscheint auch bei einem
   abweichenden Ziel, nicht bei einer abgelehnten Prüfung.
2. Unter **ET 200L · Mischprofil → ST-, KOP-, FUP- und SFC-Symbole auf
   Mischprofilkanäle legen** denselben Master und dieselben Stationen in
   derselben Reihenfolge verwenden. Für die Beispiele **Beispiel laden**.
   Mit **FUP V4 öffnen** oder **KOP V3 öffnen** genau die im Quellordner
   geprüfte Grafik wählen. Unter **Kanaldatei öffnen** die zugehörige Datei
   laden. Ein im Browser erstellter Stand passt ebenfalls, wenn genau diese
   heruntergeladenen Bytes in der Konsole verwendet wurden.
3. Bei vollständiger Zuordnung mit höchstens zwölf verwendeten Eingängen
   erscheint **Zielvergleich aus der STOP-Konsole**. Die Zeile einfügen
   und **Kopie lokal vergleichen** wählen. WebCrypto benötigt einen
   sicheren Browserkontext. Die Seite sendet weder die Zeile noch die
   Grafik oder die Kanaldatei an den Server.
4. Bei passender Sprache und bytegleichen Dateien zeigt die Seite die
   RAM-ID der Kopie und zwei getrennte Vergleiche der damaligen Übersetzung
   mit dem damaligen RAM-Stand. **Profilbytes: abweichend** bei **Plan
   und ST: gleich** ist etwa bei anderer JSON-Einrückung möglich. **Plan
   und ST: abweichend** bedeutet, dass mindestens Master, Stationsfolge,
   Typ oder ST-Text anders war. Für Details den Terminalbericht prüfen.
   Ein fremdes Projekt, eine anders formatierte Kanaldatei oder eine
   beschädigte Zeile liefern **kein** Zielurteil. Änderungen an Plan oder
   Zuordnung verwerfen das Ergebnis.

**Nur eine Kopie.** Die Seite führt weder die Übersetzung noch den Scan
erneut aus. Eine frühere ID kann inzwischen ersetzt sein. Der Vergleich
beweist nicht, dass die Grafik die Quelle des installierten Programms war.
Kein Live-Status, keine Start- oder Schaltfreigabe. Die Prüfsumme erkennt
Kopierfehler, bestätigt aber nicht den Absender. Die Zeile wie die übrigen
Projektinformationen schützen.

Format: `SENTINEL-GRAFIKZIEL 1 KOP|FUP ID PROJEKT KANAL EXPORT PROFIL ZIEL SUMME`.
Genau eine Sprache, einfache Leerzeichen, 32 kleine Hexzeichen für die
RAM-ID, anschließend sechs SHA-256-Werte in Kleinbuchstaben. Die ersten
drei betreffen die Projekt-, Kanal- und neu berechneten Exportbytes. Die
nächsten zwei betreffen die übernommenen Profilbytes und das kanonische
RAM-Ziel. Der letzte Wert prüft den ASCII-Text bis einschließlich ZIEL
ohne nachfolgendes Leerzeichen. Ein abschließender Zeilenumbruch
(LF oder CRLF) ist zulässig. Keine weiteren Zeilen einfügen.

### Grafikpaket in der STOP-Konsole

Mit einem Grafikpaket bleiben **Quellprojekt, Kanaldatei und übersetztes
ST-Profil** zusammen im RAM. So lässt sich später auch ein anders
verdrahteter oder neu gespeicherter Graph mit demselben Zieltext erkennen.
Anders als beim [reinen Zielvergleich](#kop-und-fup-mit-dem-ram-ziel-vergleichen)
müssen hier alle drei Dateien vorliegen. Das Ziel bleibt das ST-Profil.
Eine Übernahme startet weder den Graphen noch einen Buszugriff.
Die drei Dateien lassen sich auch ohne Übernahme
[gemeinsam versionieren und wiederherstellen](PROJEKTVERSIONEN.md#kop--und-fup-pakete-gemeinsam-sichern).

1. Das Beispiel [KOP](#kontaktplan-als-mischprofil-prüfen) oder
   [FUP](#funktionsplan-als-mischprofil-prüfen) wie dort beschrieben prüfen
   und mit der vollständigen Prüfsumme in einen neuen Ordner exportieren.
   Im selben Terminal den tatsächlich verwendeten Quell- und Kanalstand
   zu `mischprofil.shadow.json` legen. Für das **FUP-Beispiel**:

   ```sh
   test -n "$ziel" && test -f "$ziel/mischprofil.shadow.json" &&
   cp -n examples/funktionsplan.json examples/funktionsplan.kanaele.json "$ziel/" &&
   printf 'Paketordner: %s\n' "$ziel" &&
   python3 -B dp_shadow.py --console
   ```

   Für **KOP** beide Vorkommen von `funktionsplan` durch `kontaktplan`
   ersetzen. Bei eigenen Dateien gelten dieselben Namen. Nicht die
   gleichnamige Profildatei aus `examples/` verwenden. Der Ordner muss
   vertrauenswürdig sein und während beider Prüfungen unverändert bleiben.
   Linux mit procfs, reguläre Dateien bis je 64 KiB, keine symbolischen
   Links am letzten Ordner oder an den Dateien. Ein geöffneter Ordner
   pro Durchgang schützt vor einem Pfadwechsel zwischen den Lesezugriffen,
   liefert aber keinen atomaren Schnappschuss.

2. Die Befehle **einzeln** eingeben. `ORDNER` ist der ausgegebene Pfad
   ohne Anführungszeichen oder Shell-Variablen, auch bei Leerzeichen.
   Für KOP jeweils `kop-` statt `fup-` verwenden.

   ```text
   fup-paket-pruefen ORDNER
   uebernehmen CODE
   stand
   fup-paket-vergleichen ORDNER
   probe ID S5:0100 S6:0000 S7:00000000
   probe ID S5:0100 S6:0000 S7:00000080
   probe ID S5:0100 S6:0000 S7:00000000
   ende
   ```

   Vor `uebernehmen` Projekt- und Kanalhash, Signalzuordnung, Stationen,
   Ziel-ST, Nullbild und Exportprüfsumme prüfen. Erwartet: FUP **8 von 8**,
   KOP **16 von 16** Eingangsbilder gleich, beide Prüfkerne in STOP.
   Die Konsole prüft alle Kombinationen der benutzten Eingänge (höchstens
   zwölf), keine Stichprobe. `--rust-scan` wählt wie bei der Übersetzung
   die Kerne je nach Größe. Die Warnung **Bei Eingängen 0 wären Ausgänge
   EIN** betrifft die berechneten Sollwerte, keine gesendeten Ausgänge.

3. Nur bei Übereinstimmung den angezeigten Einmalcode für `CODE` einsetzen.
   Die Konsole liest alle drei Dateien neu, übersetzt und prüft erneut.
   Alle Bytes, der Bericht und die Prüfsumme müssen unverändert sein.
   Ein Fehler lässt das bisherige Paket bestehen. Jeder Zwischenbefehl
   einschließlich `stop` verwirft das Angebot. Alle Paketarten und das
   Einzelprofil teilen sich **einen** Angebotsplatz und **einen** RAM-Stand.
   Ein bestätigter Wechsel ersetzt diesen Stand samt Quellen.

4. `stand` zeigt nach erneuter RAM-Prüfung die Vorschau. Die vollständige
   RAM-ID für `ID` verwenden. Beim Paketvergleich werden Projektbytes,
   Kanaldateibytes, Profilbytes sowie Plan und ST jeweils als **gleich**
   erwartet. Eine bloß neu formatierte Kanaldatei kann trotz gleicher
   Übersetzung abweichen. Bei einer geänderten Masteradresse und altem
   Export können die Profilbytes noch gleich sein, das **neu übersetzte
   Ziel gegen RAM** aber abweichen. Das Paket wird dann abgelehnt.
   Bei ungültiger Projektbindung werden nur die drei Dateistände verglichen,
   nicht die Übersetzung. Nach einem Lesefehler steht bei nicht gelesenen
   Dateien **nicht geprüft**. Der Vergleich ändert den RAM-Stand nicht.

5. Die drei künstlichen Proben ergeben bei beiden Beispielen an S6
   **0 → 32768 → 0**. Die Auswahl für eine Probe oder einen separat
   freizugebenden Nullversuch prüft erneut die **RAM-Bytes**, keine
   späteren Dateistände. Der Einmalcode erlaubt keinen Start. Ohne Port
   gibt es keinen Buszugriff. `ende` verwirft den RAM-Stand.

`SENTINEL-MISCHSTAND` aus `stand` und `SENTINEL-GRAFIKZIEL` aus dem
separaten Zielvergleich bleiben reine Zielvergleiche. Sie bestätigen
nicht die im Paket enthaltenen Quellen. `paket-pruefen`,
`paket-vergleichen`, `SENTINEL-MISCHPAKET` und der Archivmodus
`project_versions.py --mischpaket` bleiben ausschließlich für V2. Keine der Prüfsummen
authentifiziert Absender oder Bediener.

Offline-Prüfung: `python3 -B -m unittest tests.projects.test_graph_package tests.projects.test_graph_comparison tests.projects.test_profile_package tests.profibus.test_shadow_service`.
Für die optionalen nativen Fälle vorher die [Bibliothek bauen](RUST.md).

### KOP und FUP symbolisch im RAM prüfen

Mit `kop-probe` oder `fup-probe` lässt sich ein künstliches Eingangsbild
an der Originalgrafik **und** am übernommenen ST-Ziel prüfen. Dazu das
[vollständige Grafikpaket](#grafikpaket-in-der-stop-konsole) übernehmen.
Auch eine einzeln übernommene Revision oder ein bestätigter Empfang im
lokalen Projektkanal genügt. Ein ST-Profil allein genügt nicht.

Vor `ende` die Befehle für das **jeweils installierte** Beispiel
einzeln eingeben. `ID` durch die aktuelle 32-stellige RAM-ID aus `stand`
ersetzen. Kein Pfad und kein erneuter Empfang nötig.

| KOP · Kontaktplan | FUP · Funktionsplan | Maske | S6 Soll-QW |
| --- | --- | ---: | ---: |
| `kop-probe ID -` | `fup-probe ID -` | 0 | 0 |
| `kop-probe ID Start Freigabe` | `fup-probe ID Wahl Links` | 3 | 32768 |
| `kop-probe ID -` | `fup-probe ID -` | 0 | 0 |

In der mittleren Zeile bedeuten die Eingänge in beiden Beispielen
S5:`0100`, S6:`0000`, S7:`00000080`. Die Konsole zeigt
`Lampe · S5.Q0 → S6.Q15 = 1`. Das ist ein **Rechenwert vor STOP**,
kein Schaltbefehl und keine physische Rückmeldung. In KOP zum Vergleich
`kop-probe ID Start Freigabe Sperre` eingeben: Maske 11, Lampe aus.
Die Sperre setzt S6.I15. Deshalb stehen bei S6 die Eingangsbytes
`0080`, während das berechnete Ausgangswort 0 ist.
In FUP genügt auch `fup-probe ID Rechts`: Maske 4, Lampe ein.

- Die Maskenbits stehen in der Reihenfolge **Maskenbits ab Bit 0**
  aus der Paketprüfung. Für die Beispiele ist `@S5.I0 @S5.I1` die
  Kurzform der mittleren Zeile. Nur zugeordnete Quelleingänge, jeden
  genau einmal und mit einem Leerzeichen getrennt angeben. Nicht genannte
  Eingänge sind 0. Für alle 0 ausdrücklich `-` angeben. Bei negierten
  Signalen können trotzdem Sollausgänge EIN sein.
- Ein offenes Angebot wird verworfen und die Probe abgelehnt. Nach
  einem Paketwechsel die ID erneut abgleichen. Nur den vollständigen
  Bericht mit bestätigter Wahrheitstabelle, STOP beider Prüfkerne und
  letzter Zeile `Signalprobe SHA-256` verwenden. Die Prüfsumme bindet
  Exportprüfung, aufgelöste Namen in Eingabereihenfolge und Stationswerte,
  nicht die RAM-ID, den Revisionsumschlag oder die Herkunft.
- Eine Einzelprobe prüft **nur diese Maske** gegen die Wahrheitstabelle.
  Sie ersetzt keine Vollprüfung, übernimmt kein Paket und gibt keinen
  Start frei. Die Rohbyte-Probe `probe ID S…:HEX …` bleibt ein eigener
  Zieltest. Der HTTP-Signalvergleich bleibt auf V2 beschränkt.

Offline prüfen: `python3 -B -m unittest tests.projects.test_graph_probe tests.projects.test_graph_transfer tests.projects.test_profile_transfer`.
Siehe [Kernwahl und Messung](RUST.md#grafische-signalprobe-aus-dem-ram).

### Scanprüfung vor der RAM-Übernahme

Bei V2, KOP und FUP gilt dieselbe Regel für Paketordner und
Einzelrevisionen, auch nach Empfang über den lokalen Projektkanal.
Die Konsole prüft das Paket vor dem Angebot, vor dem Austausch im RAM
und bei der erneuten Auswahl für einen Startdialog. Die symbolische
Grafikprobe oben ist keine solche Auswahl.

- Für KOP und FUP müssen Quelle und übersetztes ST pro Eingangsmaske
  **je einen** Scan übernehmen. Die Kontrolle läuft nach jeder Maske,
  nicht erst am Ende. Auch ohne benutzte Eingänge gibt es eine Maske.
- Bei allen drei Paketarten rechnet ein separater Prüfkern **einmal**
  mit Nulleingängen. Das ist bei V2 kein Vergleich aller Eingangsbilder.
  Auch die manuelle Zielprobe mit `probe ID …` verlangt genau eine
  Übernahme des angegebenen Bildes im dafür angelegten Kern.
- Beim abschließenden STOP bleiben die letzten Eingangswörter erhalten
  und alle Ausgangswörter werden null. Ein zusätzlicher Scan im STOP
  ist bei diesen privaten Kernen ein Fehler, auch bei identischen Werten.

Bei „Prozessabbild der Beispielrunde nicht bestätigt“, einer abgelehnten
Maske oder einem nicht bestätigten STOP die Prüfung verwerfen. Ein
fehlgeschlagener Übernahmeversuch verbraucht den Code, der bisherige
RAM-Stand bleibt erhalten. Ursache klären und das Paket erneut prüfen.
Es gibt keinen automatischen Ersatzscan. Diese Prüfung bestätigt weder
physische Ausgänge noch einen laufenden Busbetrieb.

Offline-Nachweis nach lokalem [Rust-Bau](RUST.md):
`python3 -B -m unittest tests.projects.test_graph_package tests.projects.test_profile_package tests.core.test_scan_core tests.profibus.test_dp_profile tests.services.test_runner_preview_service`.

### Grafikrevision aus Projekt und Kanaldatei erzeugen

Mit `--paket-export` erhältst du **eine** Datei für die STOP-Konsole.
Anders als `--export` enthält sie auch das vollständige Grafikprojekt und
die Kanaldatei. Du musst die drei Dateien nicht mehr zusammenkopieren.
Es gibt keinen Upload und keine automatische Übernahme.

1. Zunächst den [Kontaktplan](#kontaktplan-als-mischprofil-prüfen) oder
   [Funktionsplan](#funktionsplan-als-mischprofil-prüfen) vorprüfen.
   Für die unveränderten Beispiele **einen** der beiden Befehle wählen:

   ```sh
   python3 -B profile_map.py --kop examples/kontaktplan.json examples/kontaktplan.kanaele.json
   python3 -B profile_map.py --fup examples/funktionsplan.json examples/funktionsplan.kanaele.json
   ```

2. Quellprojekt, Master, Stationen, Kanalbelegung, erzeugtes ST, Nullbild
   und alle Vergleichsergebnisse prüfen. Erst dann im **passenden** Befehl
   unten `PRÜFSUMME` durch die vollständige **Prüfsumme für Export** ersetzen.
   Für eigene Dateien in beiden Schritten dieselben Pfade verwenden.

   **KOP V3** (Beispiel: 16 von 16 Eingangsbildern gleich):

   ```sh
   ziel=$(mktemp -d) &&
   python3 -B profile_map.py --kop examples/kontaktplan.json examples/kontaktplan.kanaele.json \
       --paket-export "$ziel" PRÜFSUMME &&
   python3 -B project_versions.py --kop-paket check "$ziel" 1 &&
   printf '%s\n' "$ziel/0001.sentinel-rev"
   ```

   **FUP V4** (Beispiel: 8 von 8 Eingangsbildern gleich):

   ```sh
   ziel=$(mktemp -d) &&
   python3 -B profile_map.py --fup examples/funktionsplan.json examples/funktionsplan.kanaele.json \
       --paket-export "$ziel" PRÜFSUMME &&
   python3 -B project_versions.py --fup-paket check "$ziel" 1 &&
   printf '%s\n' "$ziel/0001.sentinel-rev"
   ```

3. Der Export vergleicht **alle** Eingangsbilder erneut (bis 12 Eingänge,
   4.096 Bilder), prüft STOP beider Prüfkerne und liest das neue Paket mit
   dem Revisionsleser der Konsole zurück. Optional `--rust-scan` bei
   `profile_map.py` nach [lokalem Bau](RUST.md#bauen-und-prüfen).
   Vor der Veröffentlichung prüft er die beiden Quelldateien nochmals
   bytegenau. Es gibt keine zusätzliche lose ST-Datei.
4. Nur nach erfolgreichem Abschluss (Exitcode 0) mit dem ausgegebenen
   Pfad [in STOP weiterprüfen](#eine-grafikrevision-direkt-in-stop-übernehmen).
   **Mischpaket SHA-256** bindet die drei Dateien, **Revisionsdatei SHA-256**
   auch die Metadaten wie die Erstellungszeit. Beide mit der Konsolenvorschau
   vergleichen. Weder diese Werte noch die Exportprüfsumme ersetzen
   `uebernehmen CODE` oder erlauben einen Start.

Nur Linux, eigener leerer Zielordner (0700), kurze druckbare Pfade,
vertrauenswürdiges procfs und Dateisystem mit `O_TMPFILE`, Hardlinks und
[`flock` auf Verzeichnissen](RUST.md#einzelrevision-aus-dem-empfang-sichern).
Auch versteckte Einträge verhindern den Paketexport. Die neue Datei (0600)
enthält die Originaltexte einschließlich Symbolen und Kommentaren.
Keine parallelen Änderungen: Die letzten Prüfungen und das Anlegen des
Namens sind nicht atomar. Bei Abbruch oder Ausgabefehler zuerst den Ordner
prüfen. Die Datei kann schon vorhanden sein. Nicht blind wiederholen.
Zum Weiterschreiben eines Archivs dient weiterhin
[`project_versions.py`](PROJEKTVERSIONEN.md#kop--und-fup-pakete-gemeinsam-sichern).

Offline prüfen: `python3 -B -m unittest tests.projects.test_graph_export tests.projects.test_graph_revision tests.projects.test_graph_versions`.

### Eine Grafikrevision über den Projektkanal empfangen

Für KOP V3 und FUP V4 gibt es in `profile_transfer.py` je einen eigenen
Empfangsbefehl. Beide nutzen den [lokalen Rust-Sender](RUST.md#lokaler-v2-projektkanal)
wie V2. Der Name `sentinel-v2-send` bleibt erhalten. Der Sender kopiert
nur die Datei. Die Konsole entscheidet anhand des **Befehls**, welche
Sprache sie akzeptiert. Kein Erkennen anhand des Inhalts, kein SFC-Import.

1. Den Sender bauen und eine [Grafikrevision erzeugen](#grafikrevision-aus-projekt-und-kanaldatei-erzeugen).
   Am Ursprung die SHA-256 der **ganzen Datei** ermitteln, z. B.
   `sha256sum "$ziel/0001.sentinel-rev"`. Nicht die Paket-SHA-256 oder
   die Prüfsumme für den Export verwenden.
2. `python3 -B profile_transfer.py` starten. Bei zusätzlich gebauter
   Scanbibliothek erlaubt `--rust-scan` die automatische Kernwahl für
   Grafik- und Zielprüfung. Diese Option ist unabhängig vom Sender.
3. Für das Beispiel **FUP** folgende Befehle einzeln verwenden.
   `SHA256` durch die 64 Hexzeichen ersetzen, `PFAD` durch den lokalen
   Dateipfad (auch bei Leerzeichen ohne Anführungszeichen). Für **KOP**
   stattdessen `kop-empfangen SHA256 PFAD` und
   `kop-revision-vergleichen ID PFAD` mit der KOP-Datei verwenden.

   ```text
   fup-empfangen SHA256 PFAD
   uebernehmen CODE
   stand
   fup-revision-vergleichen ID PFAD
   probe ID S5:0100 S6:0000 S7:00000000
   probe ID S5:0100 S6:0000 S7:00000080
   probe ID S5:0100 S6:0000 S7:00000000
   ende
   ```

4. **Vor** `uebernehmen`: Auf „FUP-Empfang mit Soll-SHA-256 geprüft“
   bzw. „KOP-Empfang …“ achten. Wie bei der [direkten Übernahme](#eine-grafikrevision-direkt-in-stop-übernehmen)
   Nummer, Prüfsummen, Belegung, übersetztes ST und Nullbild abgleichen.
   Die Beispiele müssen **8 von 8** (FUP) bzw. **16 von 16** (KOP)
   zeigen. Nur dann den Einmalcode als nächsten Befehl einsetzen.
   `stop` verwirft das Angebot. Bei Bestätigung prüft die Konsole die
   lokale Originaldatei erneut, einschließlich **aller** Eingangsbilder
   und des abschließenden STOP. Kein weiteres Senden erforderlich.
5. Mit der neuen RAM-ID aus `stand` muss der Vergleich fünfmal „gleich“
   ergeben. Die drei Proben zeigen S6 **0 → 32768 → 0**. Die Vorschau
   in `stand` enthält zusätzlich ihr eigenes Nullbild. Die Proben führen
   den übersetzten ST-Zieltext aus, keine Grafik am Bus.

Es gelten dieselben [Voraussetzungen und Grenzen wie beim V2-Empfang](#eine-v2-revision-über-einen-eigenen-projektkanal-empfangen).
Der Projektkanal ist nur in der separaten STOP-Konsole verfügbar. Kein
Fernzugriff, kein Busstart. Die lokale Originaldatei muss bis zur
Bestätigung unverändert verfügbar bleiben. Bei fehlgeschlagener Ausgabe
der Übernahmebestätigung nimmt die Konsole den RAM-Wechsel zurück und
beendet die Sitzung. Auch ein bereits sichtbarer Teil der Antwort ist
dann zu verwerfen. Ein Sitzungsende verwirft den gesamten flüchtigen Stand.
Für einen späteren Prozess lässt sich die [empfangene Einzelrevision
vorher sichern](#empfangene-einzelrevision-aus-dem-ram-sichern).

Offline-Prüfung: `python3 -B -m unittest tests.projects.test_graph_transfer tests.projects.test_profile_transfer`
nach dem Senderbau, für alle nativen Fälle zusätzlich die Scanbibliothek bauen.

### Eine Grafikrevision direkt in STOP übernehmen

Für den [direkten Paketexport](#grafikrevision-aus-projekt-und-kanaldatei-erzeugen)
oder ein [archiviertes KOP- oder FUP-Paket](PROJEKTVERSIONEN.md#kop--und-fup-pakete-gemeinsam-sichern)
genügt die einzelne lokale Datei, etwa `0001.sentinel-rev`.
Kein Entpacken, kein `restore`, keine automatische
Sprachwahl. Die Konsole prüft nur diese Revision, nicht das übrige Archiv.

`python3 -B dp_shadow.py --console` **ohne Port** starten. Beispiel für FUP:
Die Befehle einzeln eingeben. `PFAD` durch den vollständigen Dateipfad
ersetzen, auch bei Leerzeichen ohne Anführungszeichen. Für KOP in beiden
Befehlen `fup-` durch `kop-` ersetzen und die KOP-Revision wählen.

```text
fup-revision-pruefen PFAD
uebernehmen CODE
stand
fup-revision-vergleichen ID PFAD
probe ID S5:0100 S6:0000 S7:00000000
probe ID S5:0100 S6:0000 S7:00000080
probe ID S5:0100 S6:0000 S7:00000000
ende
```

1. **Vor der Übernahme** Nummer und Paket-SHA-256 mit der Ausgabe von
   `project_versions.py --fup-paket check ARCHIV 1` bzw. `--kop-paket`
   am Ursprung vergleichen. „Revisionsdatei SHA-256“ gilt für die gesamte
   Datei einschließlich Metadaten. Belegung, ST und Exportprüfsumme prüfen.
   Anders als das Archiv führt die Konsole die Grafik und das übersetzte
   ST für alle Eingangsbilder auf privaten Prüfkernen aus und vergleicht
   beide mit der unabhängigen Solltabelle. Erwartet: FUP **8 von 8**,
   KOP **16 von 16**, beide Prüfkerne in STOP.
2. **Nur bei Übereinstimmung** den angezeigten Einmalcode als nächsten
   Befehl verwenden. Die Konsole wiederholt Archiv- und Signalbildprüfung
   und liest anschließend die Datei nochmals bytegenau zurück. Bei
   erkannten Änderungen, falscher Sprache, Rechenfehler oder Abbruch
   bleibt der alte RAM-Stand erhalten. `stop` verwirft ein Angebot.
3. **Nach der Übernahme** die vollständige RAM-ID aus `stand` einsetzen.
   Bei unveränderter Datei stimmen Projekt, Kanaldatei, Profil, Plan und
   ST sowie Revisionsbytes überein. Nach einer Ordnerübernahme sind nur
   die Revisionsbytes nicht vergleichbar. Die [Grafikpaketzeile](#grafikpaket-im-engineering-vergleichen)
   bindet weiterhin die drei Inhalte, nicht die Archivmetadaten.
   Die drei Proben ergeben bei beiden Beispielen S6 **0 → 32768 → 0**.
   `stand`, Proben und die Auswahl für einen getrennten Startdialog
   prüfen die RAM-Kopie, auch wenn die Revisionsdatei nicht mehr vorliegt.

Es gelten dieselben [Dateigrenzen und Voraussetzungen wie bei V2](#eine-v2-paketrevision-direkt-in-stop-übernehmen):
ursprünglicher Name `0001.sentinel-rev` bis `0256.sentinel-rev`, höchstens
512 KiB, je Inhalt 64 KiB, stabile lokale Dateien. Letzte Lesung und
RAM-Wechsel sind nicht atomar. Prüfsummen bestätigen keine Herkunft.
Keine automatische Übertragung, kein Start, keine Gerätefreigabe.

Offline-Prüfung: `python3 -B -m unittest tests.projects.test_graph_revision tests.projects.test_graph_package tests.projects.test_graph_versions tests.projects.test_profile_revision`.
Für die optionalen nativen Fälle vorher die [Bibliothek bauen](RUST.md).

### Grafikpaket im Engineering vergleichen

**Welcher Vergleich passt?** `SENTINEL-GRAFIKZIEL` vergleicht eine neue
Übersetzung mit einem RAM-Ziel. Es kann dabei auch ein Einzelprofil
vorliegen. Für die Frage, ob **alle drei Dateien** eines übernommenen
KOP- oder FUP-Pakets übereinstimmen, die eigene Paketzeile verwenden:

1. Nach der [Paketübernahme in STOP](#grafikpaket-in-der-stop-konsole)
   `stand` eingeben. Bericht und RAM-ID prüfen. Nur die vollständige
   Zeile **`SENTINEL-GRAFIKPAKET 1 …`** kopieren, nicht die darunter
   stehende Zielzeile. Bei Ausgabefehlern keine Kopie verwenden.
2. Im Engineering unter **ET 200L · Mischprofil** Master und Stationen
   in der Reihenfolge des Kanalplans einstellen. Im Bereich **ST-, KOP-, FUP-
   und SFC-Symbole auf Mischprofilkanäle legen** das lokale Projekt mit
   **KOP V3 öffnen** oder **FUP V4 öffnen** wählen, danach **Kanaldatei
   öffnen**. Für ein wiederhergestelltes [Archivpaket](PROJEKTVERSIONEN.md#kop--und-fup-pakete-gemeinsam-sichern)
   die drei Dateien aus demselben neuen Ordner verwenden.
3. Bei vollständiger Zuordnung mit höchstens zwölf verwendeten Eingängen
   erscheint unter dem Zielvergleich **Grafikpaket mit RAM-Kopie vergleichen**.
   Mit **ST-Export wählen** die zu prüfende `mischprofil.shadow.json`
   auswählen, die Zeile einfügen und **Alle drei Dateien vergleichen**.
   Das direkte ST im Mischprofil-Editor wird weder verwendet noch ersetzt.
4. Die angezeigte **RAM-ID der Kopie** mit dem Bericht abgleichen.
   Beim unveränderten Beispiel sind Projekt, Kanaldatei und Zielprofil
   jeweils **gleich**. Ein zusätzlicher Zeilenumbruch nur im ST-Export
   ergibt **Zielprofil: abweichend**. Auch eine anders formatierte
   Kanaldatei kann trotz gleichem Zielprofil abweichen. Nach Bearbeitung
   der Zuordnung zählen die neuen Downloadbytes, sonst die eingelesenen
   Originalbytes. Nach externen Dateiänderungen die Dateien neu auswählen.

Format: `SENTINEL-GRAFIKPAKET 1 KOP|FUP ID PROJEKT KANAL ZIEL SUMME`.
Die Konsole prüft das installierte Paket aus seinen RAM-Bytes erneut,
einschließlich der Signalbilder. Die ID hat 32 kleine Hexzeichen. Es
folgen drei SHA-256 der Originalbytes und der SHA-256 des vorangehenden
ASCII-Texts ohne abschließendes Leerzeichen, jeweils 64 kleine Hexzeichen.
Keine V2-Paketzeile, keine Export- oder Archivprüfsumme.

Der Browser vergleicht lokal über WebCrypto. Er prüft die Zeile, die
Sprache und die Dateihashes, nicht die Ausführbarkeit der gewählten
Zieldatei. Unvollständige Zeilen, ungültige Prüfsummen oder dieselben
Kanalbytes bei abweichendem Projekthash liefern kein Teilergebnis.
Keine Serveranfrage für diesen Vergleich, keine Übernahme oder
Startfreigabe. Die Kopie kann veraltet sein oder von Dritten erstellt
werden. Sie belegt weder Herkunft noch aktuellen RAM- oder Anlagenzustand.

Offline-Prüfung: `python3 -B -m unittest tests.projects.test_graph_package` und
`node --test --test-name-pattern=Grafikpaket tests/web/engineering-ui.test.cjs`.

### V2-Paket in der STOP-Konsole

Damit die Konsole neben dem übersetzten Ziel auch den **Ursprung** kennt,
alle drei zusammengehörigen Dateien ausdrücklich in demselben lokalen
Ordner bereitstellen. Beispiel: Nach Schritt 2 des
[Exports](#symbolisches-st-als-mischprofil-exportieren) im selben Terminal
mit dem soeben neu angelegten Ordner `$ziel` weiterarbeiten, **anstelle**
des Einzeldateiwegs in Schritt 3:

```sh
test -n "$ziel" && test -f "$ziel/mischprofil.shadow.json" &&
test ! -e "$ziel/projekt.json" && test ! -e "$ziel/mischprofil.kanaele.json" &&
cp -n examples/symbolik.json "$ziel/projekt.json" &&
cp -n examples/mischprofil.kanaele.json "$ziel/mischprofil.kanaele.json" &&
printf 'Paketordner: %s\n' "$ziel" &&
python3 -B dp_shadow.py --console
```

Der Export heißt bereits `mischprofil.shadow.json`. Die gleichnamige Datei
in `examples/` ist **ein anderes Programm**. Keine automatische Suche,
kein Schreiben und keine Umrechnung von Kanalnummern durch die Konsole.
Bei eigenen Projekten die exakten Ausgangsdateien unter denselben drei
Namen verwenden. Linux, stabile lokale Pfade und vertrauenswürdiges procfs
sind erforderlich. Ordner und die drei regulären Endpunkte nicht als
symbolische Links anlegen. Maximal 64 KiB je Datei. Die Dateien werden
nacheinander über denselben geöffneten Ordner gelesen, nicht als atomare
Momentaufnahme des Dateisystems. Während der Prüfung nicht bearbeiten.
Mit `project_versions.py --mischpaket` lassen sich [alle drei Dateien
gemeinsam versionieren](PROJEKTVERSIONEN.md#v2-mischpaket-gemeinsam-sichern)
und ohne RAM-Übernahme in einen neuen Ordner zurückholen.

1. `paket-pruefen ORDNER` eingeben. Für `ORDNER` den ausgegebenen Pfad
   einsetzen, auch bei Leerzeichen **ohne** Anführungszeichen. Die Konsole
   expandiert keine Shell-Variablen. Sie prüft die Projektbindung der
   Kanaldatei, übersetzt neu und verlangt den bytegleichen Export, nicht
   nur einen passenden Dateinamen oder ein übereinstimmendes Nullbild.
   V2-Quelltext (als JSON), Kanäle, Ziel-ST, Stationsfolge, Nullbild und
   vollständige **Prüfsumme für Export** mit der eigenen Vorschau abgleichen.
2. Nur wenn alles stimmt, als nächsten Befehl `uebernehmen CODE` mit dem
   angezeigten Einmalcode eingeben. Der Code ist **nicht** die Prüfsumme.
   Die Konsole liest alle drei Dateien erneut, übersetzt nochmals und
   vergleicht sämtliche Bytes und Prüfergebnisse. Bei Abweichung, Lesefehler
   oder falschem Code bleibt der bisherige Stand bestehen. `stop` verwirft
   ein Angebot, ebenso jeder andere Zwischenbefehl. Einzeldatei und Paket
   teilen sich genau einen Angebotsplatz und einen RAM-Stand.
3. `stand` zeigt die neue RAM-ID und die übernommene Vorschau.
   `paket-vergleichen ORDNER` prüft die Dateien erneut gegen den RAM-Stand.
   Erwartet: **gleich** bei V2-Projektbytes, Kanaldateibytes, Profilbytes
   sowie Plan und ST. Eine anders eingerückte Kanaldatei kann trotz identischer
   Zielbytes abweichen. Ein zusätzlicher Zeilenumbruch im Ziel macht das
   Paket unzulässig, auch wenn Plan und ST gleich sind. Der Vergleich ersetzt
   nichts und gibt kein Angebot aus.
4. Mit der ID aus `stand`:
   `probe ID S5:0000 S6:0000 S7:00000000`, dann
   `probe ID S5:0000 S6:0000 S7:00000080`, dann nochmals die erste Probe.
   Erwartet an S6: **0 → 32768 → 0**. Die Auswahl für eine Probe oder
   einen gesonderten Startdialog prüft die Übersetzung aus den übernommenen
   RAM-Bytes, nicht aus später geänderten Dateien. Ohne Port gibt es keinen
   Buszugriff. `ende` beendet die Sitzung und verwirft das Paket.

`pruefen PFAD` bleibt ein eigener Weg: Die bestätigte Übernahme einer
Einzeldatei ersetzt auch ein vollständiges Paket und entfernt dessen
Quellenbindung. `vergleichen PFAD` und die Kopierzeile
`SENTINEL-MISCHSTAND 1` prüfen **nur das Zielprofil**. Für ein Einzelprofil
ist kein Paketvergleich möglich. Weder Prüfsumme noch RAM-ID authentifizieren
einen Bediener oder erteilen eine Freigabe. Die Grenzen des getrennten
Nullversuchs bleiben unverändert.

Offline-Nachweis: `python3 -B -m unittest tests.projects.test_profile_package tests.profibus.test_shadow_service`
mit Testordnern und künstlichem Transport. Der native Vergleich der
32 Symbolpaare benötigt die [lokal gebaute Bibliothek](RUST.md); kleine
Programme können trotz `--rust-scan` den Python-Kern verwenden. Übersetzung,
Dateiprüfung und Übernahme teilen sich bewusst den bestehenden Python-Prüfweg
außerhalb des Zyklus. Es gibt keinen zweiten, abweichenden Paketparser.

### Symbolische Signalprobe im RAM

Mit `v2-probe` lässt sich ein einzelnes künstliches Eingangsbild an der
V2-Quelle und am **tatsächlich übernommenen** ST-Ziel vergleichen. Das
funktioniert in der STOP-Konsole nach der Übernahme aus dem Paketordner,
aus einer V2-Revision oder über den lokalen Projektkanal. Die vorherige
Übernahme muss vollständig bestätigt sein. Kein Dateipfad, kein Busstart,
kein Schreiben von Ausgängen. Ein Einzelprofil, KOP oder FUP genügt nicht.

Beispiel mit dem [Paket aus dem vorherigen Abschnitt](#v2-paket-in-der-stop-konsole):
vor `ende` die folgenden Befehle einzeln eingeben. `ID` jeweils durch die
32-stellige RAM-ID aus `stand` ersetzen, nicht durch den Übernahmecode.

```text
stand
v2-probe ID -
v2-probe ID Start
v2-probe ID -
```

| Aktive Quelle | S7 Eingangsbytes | Lampe (S5.Q0 → S6.Q15) | S6 Soll-QW |
| --- | --- | ---: | ---: |
| keine | 00000000 | 0 | 0 |
| Start (S5.I0 → S7.I31) | 00000080 | 1 | 32768 |
| keine | 00000000 | 0 | 0 |

S7 hat **keinen Ausgang**. Die Eingangsbytes stehen in Übertragungsreihenfolge
(niederwertiges Byte zuerst). `-` setzt nur alle künstlichen Eingänge auf 0.
Eine Negation kann dann trotzdem ein Sollbit setzen; die Konsole warnt.
Die Werte im Bericht sind aus dem Rechenschritt vor STOP, keine tatsächlichen
Ausgänge oder physischen Rückmeldungen. Kein Pegel bleibt für die nächste Probe gesetzt.

- Namen wie in der Zuordnung schreiben, einzeln durch genau ein Leerzeichen
  trennen. Nur ausdrücklich zugeordnete Eingänge, jeweils einmal. Alle
  nicht genannten Eingänge sind 0. Ohne Liste keine Probe.
- Bei langen Namen darf in der Konsole statt des Namens `@<Quellkanal>`
  stehen: `v2-probe ID @S5.I0` entspricht hier `v2-probe ID Start`.
  Nur die exakte Schreibweise der **Quelle** aus der Zuordnung ist zulässig,
  nicht etwa der Zielkanal `@S7.I31`. Name und Kurzform desselben Signals
  zählen als Duplikat. Die Grenze von 4096 Zeichen einschließlich Zeilenende
  bleibt bestehen; überlange oder unvollständige Zeilen beenden die Sitzung.
- Ein offenes Angebot wird verworfen und die Probe abgelehnt. Nach einem
  RAM-Wechsel mit `stand` neu abgleichen. Eine abgelehnte Probe installiert
  nichts. Zum Prüfen kompletter Zielbytes bleibt `probe ID S…:HEX …` getrennt.
- Die Auswahl prüft Paket und Nullbild erneut aus RAM. Erst nach Abgleich
  der Zielbytes, Exportprüfsumme, Stationsfolge und Anweisungen folgen der
  Quell- und Zielscan. Bestätigt werden die übernommenen Wörter, genau ein
  RUN-Scan je Prüfkern und abschließend STOP mit letztem Eingang und Q=0.
  Bei Abweichung gibt es kein bestätigtes Ergebnis. Nur einen vollständig
  ausgegebenen Bericht einschließlich letzter Prüfzeile verwenden.
- `Signalprobe SHA-256` entspricht `sample_sha256` aus
  `/api/profile-map-probe` für dieselbe Übersetzung und dieselben aktiven
  **Symbolnamen in derselben Reihenfolge**. Kurzformen werden vorher aufgelöst.
  Die Prüfsumme bindet das Rechenbild, nicht RAM-ID, Herkunft oder Hardware.
  Auch ein Treffer für ein Bild beweist keine Gleichheit für alle Bilder.

Offline prüfen: `python3 -B -m unittest tests.projects.test_profile_probe tests.projects.test_profile_transfer`.
Für die nativen Fälle siehe [Kernwahl und Messung](RUST.md#v2-signalprobe-aus-dem-ram).

### Eine V2-Revision über einen eigenen Projektkanal empfangen

Für die **lokale Übergabe zwischen zwei Prozessen** gibt es eine eigene
STOP-Konsole. Sie startet auf Befehl einen kurzlebigen Rust-Sender. Sie
verwendet weder die Standpipe noch die Bedieneingabe für Projektdaten.
Beide Prozesse laufen auf demselben Linux-Rechner. Die Quellrevision
muss der Konsole auch bei Bestätigung noch lokal vorliegen. Das ist
keine Übertragung auf einen anderen Rechner und kein laufender DP-Dienst.

1. Den [Sender lokal bauen](RUST.md#lokaler-v2-projektkanal). Eine
   vollständige `0001.sentinel-rev` aus dem
   [Engineering](#v2-paket-im-engineering-herunterladen) oder dem
   [V2-Archiv](PROJEKTVERSIONEN.md#v2-mischpaket-gemeinsam-sichern)
   wählen. Auch 0002 bis 0256 sind mit passender interner Nummer möglich.
   Als Sollwert die **SHA-256 der gesamten Revisionsdatei** am Ursprung
   notieren, nicht die Mischpaket- oder Exportprüfsumme. Beim lokalen
   Archiv z. B. `sha256sum archiv/0001.sentinel-rev`.
2. Im Projektverzeichnis `python3 -B profile_transfer.py` starten. Die
   Konsole bleibt in STOP. Einzeln eingeben, Platzhalter ersetzen:

   ```text
   v2-empfangen SHA256 PFAD
   uebernehmen CODE
   stand
   v2-revision-vergleichen ID PFAD
   probe ID S5:0000 S6:0000 S7:00000000
   probe ID S5:0000 S6:0000 S7:00000080
   probe ID S5:0000 S6:0000 S7:00000000
   ende
   ```

3. Nach `v2-empfangen` (64 Hexzeichen, danach Dateipfad auch mit
   Leerzeichen, ohne Anführungszeichen) auf **V2-Empfang mit Soll-SHA-256
   geprüft · noch nicht übernommen** achten. Der Empfänger verlangt die
   exakte Dateilänge, das Ende der Pipe, erfolgreichen Senderexit,
   den Sollhash und die vollständige V2-Paketprüfung mit Neuübersetzung.
   Die bisherigen Dateibefehle bleiben erreichbar, benutzen aber **keinen**
   Projektkanal. Es gibt keinen automatischen Ersatzweg.
4. Vor `uebernehmen` Revision, Projekt, Kanäle, Ziel-ST, Nullbild und
   einen eventuell zu ersetzenden RAM-Stand wie bei der
   [direkten Übernahme](#eine-v2-paketrevision-direkt-in-stop-übernehmen)
   abgleichen. Nur dann den Einmalcode als nächsten Befehl verwenden.
   `stop` verwirft das Angebot. Bei Bestätigung liest die Konsole die
   Originaldatei direkt neu, prüft das vollständige Paket erneut und
   vergleicht nach der Übersetzung nochmals die Originalbytes mit der
   übertragenen Revision. Eine erkannte Änderung, ein fehlgeschlagener
   Empfang oder ein falscher Code ersetzen den alten Stand nicht.
5. Die **neue** ID aus `stand` verwenden. Der Vergleich mit derselben
   Datei zeigt fünfmal **gleich**. Die drei getrennten Proben mit dem
   Beispiel Symbolik ergeben S6 **0 → 32768 → 0** (nur berechnet).
   Die Vorschau in `stand` enthält bereits ein eigenes Nullbild.
   `ende` verwirft den RAM-Inhalt. Ein erfolgreicher Konsolenexit
   bestätigt keine Übernahme; auf die Antworten der einzelnen Befehle achten.

Voraussetzungen: vertrauenswürdige lokale Programme und Bedienung,
privater stabiler Quellpfad und procfs wie bei der direkten Übernahme.
Die Konsole ist kein Rollen- oder Herkunftsnachweis. Nicht aus einer
Projektdatei bedienen. Das einzige Lesegerät für Befehle ist die Konsole;
sie bearbeitet während des einmaligen Empfangs keine weiteren Befehle.
Kein RUN, kein `nulllauf`, kein Anschluss an eine aktive Sitzung.

Offline-Prüfung nach dem Senderbau:
`python3 -B -m unittest tests.projects.test_profile_transfer`.

### Empfangene Einzelrevision aus dem RAM sichern

`empfang-sichern` schreibt **nur auf ausdrücklichen Befehl** die
übernommene Revisionsdatei in einen eigenen, leeren Ordner. Der Befehl
funktioniert ausschließlich in `profile_transfer.py` nach
[`v2-empfangen`](#eine-v2-revision-über-einen-eigenen-projektkanal-empfangen),
[`kop-empfangen` oder `fup-empfangen`](#eine-grafikrevision-über-den-projektkanal-empfangen)
und erfolgreichem `uebernehmen`. Eine direkte Dateiübernahme zählt
selbst bei gleichen Bytes nicht als Empfang.

1. Vor dem Empfang einen **neuen privaten Ordner** außerhalb des
   Projektbaums und des Quellarchivs anlegen, zum Beispiel
   `mkdir -m 700 -- "$HOME/sentinel-empfang-01"`. Nur bei Erfolg
   fortfahren. In der Konsole den tatsächlichen Pfad verwenden, keine
   Shellvariablen oder Anführungszeichen. Innere Leerzeichen sind erlaubt.
2. Unter `python3 -B profile_transfer.py` einzeln eingeben. Beispiel V2,
   Revision 0001. `SHA256` beide Male durch denselben am Ursprung
   festgehaltenen SHA-256 der **ganzen Datei** ersetzen (64 Hexzeichen).

   ```text
   v2-empfangen SHA256 QUELLPFAD
   uebernehmen CODE
   stand
   empfang-sichern ID SHA256 ZIELORDNER
   v2-revision-vergleichen ID ZIELORDNER/0001.sentinel-rev
   ende
   ```

3. Vor der Übernahme wie oben Vorschau und Original abgleichen. Nur den
   gerade ausgegebenen Einmalcode und danach die RAM-ID aus `stand`
   verwenden. Ein noch offenes Angebot wird beim Sicherungsversuch
   verworfen, ohne Datei anzulegen. Auch eine alte ID, ein abweichender
   Hash oder ein nicht leerer Ordner werden abgelehnt.
4. Nach bestätigter Übernahme ist die Quelle für die Sicherung nicht mehr
   nötig. Die Konsole prüft das RAM-Paket neu und erhält **alle Bytes**
   samt Revisionsnummer (0001 bis 0256), Metadaten und Zeilenenden.
   Für KOP bzw. FUP Befehlspräfix und Dateinummer anpassen. Die
   Einzeldatei ist keine vollständige Archivreihe.
5. Nur nach **Empfang gesichert**, passender RAM-ID, Paketart, Nummer,
   Prüfsumme, fünfmal **gleich** beim Vergleich und ordentlichem
   Prozessende (Exit 0) weiterverwenden. Exit 0 allein ist keine
   Bestätigung einzelner Befehle. Bei Abbruch, unklarer Ausgabe oder
   spätem Fehler kann die Datei bereits vorliegen. Ziel vor Ort prüfen,
   nicht automatisch löschen oder wiederholen.
6. Ein neuer Prozess startet ohne installierten Stand. Dort die
   [Einzelrevision mit dem ursprünglichen Sollwert prüfen](#einzelrevision-vor-der-übernahme-mit-dem-sollwert-prüfen).
   Keine automatische Übernahme, kein RUN, keine Übertragung auf den Pi.

Die Datei enthält auch Quelltexte und Kommentare. Privat halten, nicht
hochladen. Nur auf einem vertrauenswürdigen lokalen Linux-Dateisystem
mit procfs, `O_TMPFILE`, Hardlinks und `flock` auf Verzeichnissen arbeiten.
Die Konsole prüft den eigenen Ordner (0700), veröffentlicht die Datei
(0600) ohne Ersetzen und liest sie nach Datei- und Ordner-`fsync` zurück.
Die [Ordnersperre](RUST.md#einzelrevision-aus-dem-empfang-sichern) gilt
nur für mitwirkende Schreiber. Pfade stabil halten, keine parallelen
Änderungen. Prüfung und Erfolgsausgabe sind nicht atomar. Kein Nachweis
für Stromausfallsicherheit.

Offline-Prüfung nach dem Senderbau:
`python3 -B -m unittest tests.projects.test_received_revision tests.projects.test_profile_transfer tests.projects.test_graph_transfer tests.projects.test_graph_export`.

### Einzelrevision vor der Übernahme mit dem Sollwert prüfen

Mit `revision-pruefen SPRACHE SHA256 PFAD` lässt sich etwa eine
[gesicherte Empfangsdatei](#empfangene-einzelrevision-aus-dem-ram-sichern)
in einem neuen Prozess prüfen. Dafür braucht die Konsole weder den
Rust-Sender noch die ursprüngliche Projektdatei außerhalb des Pakets.

**Vorbereiten:** Die Paketart und den SHA-256 der **gesamten ursprünglichen
Revisionsdatei** unabhängig am Ursprung festhalten. Nicht den Zielhash,
die interne Paketprüfsumme oder einen erst aus der vorgelegten Kopie
ermittelten Wert einsetzen. Der Sollwert besteht aus 64 kleinen
Hexzeichen (0–9, a–f). Die Datei muss ihren Namen behalten:
`0001.sentinel-rev` bis `0256.sentinel-rev`, höchstens 512 KiB.

**Ohne Port** mit `python3 -B dp_shadow.py --console` starten. Beispiel
für V2, Zeilen einzeln eingeben. `SHA256` und `PFAD` ersetzen; bei
Leerzeichen im Pfad keine Anführungszeichen. Für KOP oder FUP statt
`V2` die Paketart `KOP` oder `FUP` und beim letzten Vergleich
`kop-revision-vergleichen` bzw. `fup-revision-vergleichen` verwenden.

```text
stand
revision-pruefen V2 SHA256 PFAD
uebernehmen CODE
stand
v2-revision-vergleichen ID PFAD
ende
```

1. Der erste Stand muss **STOP · Kein Mischprofil im RAM** zeigen.
   Bereits ein zusätzliches Leerzeichen im Archiv ändert den Hash.
   Bei abweichendem Sollwert gibt es keinen Übernahmecode, auch wenn
   Projekt, Kanäle und Ziel-ST gleich geblieben sind. Kein automatischer
   Wechsel zum Dateibefehl ohne Sollwert.
2. Auf **V2-Revisionsdatei mit Soll-SHA-256 geprüft · noch nicht
   übernommen** achten. Nummer, Hash, Quellprojekt, Zuordnung, Ziel-ST
   und Nullbild prüfen, bei Grafik auch alle Eingangsbilder. Erst dann
   als nächsten Befehl den angezeigten Einmalcode bestätigen. Für eine
   reine Prüfung stattdessen `stop` und `ende` verwenden.
3. Bei Bestätigung liest die Konsole die Datei erneut, prüft die exakten
   Bytes und den Sollwert vor der Neuübersetzung und liest die Datei
   danach nochmals zurück. Ein erkannter Wechsel verwirft den Code und
   lässt den bisherigen RAM-Stand bestehen. Nur mit stabilen lokalen
   Pfaden arbeiten: Rücklesen und RAM-Wechsel sind nicht atomar.
4. Mit der neuen RAM-ID aus `stand` vergleichen. Erwartet: fünfmal
   **gleich**. Der Code ist auch bei Erfolg verbraucht. Auf vollständige
   Antworten achten, nicht nur auf den Exitcode der Konsole. Beim
   Beenden geht der RAM-Stand verloren.
5. Fehlerprobe: Eine Hexziffer **im eingegebenen Sollwert** ändern.
   Erwartet: `Abgelehnt: Revisionsdatei SHA-256 weicht vom Sollwert ab.`
   Keine Übernahme. Keine Originaldateien verändern.

Der Befehl überprüft die Übereinstimmung mit dem angegebenen Wert, nicht
die Herkunft oder Berechtigung. Er löst keinen Buslauf aus, ersetzt keine
Dienstfreigabe und verleiht auch in der Empfangskonsole **kein** Recht auf
`empfang-sichern`. Die älteren sprachgebundenen Prüfbefehle bleiben
verfügbar; sie zeigen den Hash nur an, ohne einen Sollwert zu verlangen.

[Messung und Rust-Kernwahl](RUST.md#direkter-sollvergleich-von-einzelrevisionen).
Offline prüfen: `python3 -B -m unittest tests.projects.test_expected_revision tests.projects.test_profile_transfer`
(nach lokalem Bau von Sender und Scanbibliothek für alle Fälle).

### Eine V2-Paketrevision direkt in STOP übernehmen

Aus dem [Engineering](#v2-paket-im-engineering-herunterladen) oder dem
[V2-Archiv](PROJEKTVERSIONEN.md#v2-mischpaket-gemeinsam-sichern)
genügt **eine lokale Datei**. Kein Entpacken, kein `restore`, kein
Server. Beispiel: Aus dem dort angezeigten Arbeitsordner die Datei
`archiv/0001.sentinel-rev` verwenden. Den ursprünglichen Dateinamen
beibehalten. Die Konsole sucht weder Nachbarrevisionen noch die neueste
Version und prüft nicht das übrige Archiv.

`python3 -B dp_shadow.py --console` ohne Port starten. Die folgenden
Zeilen **einzeln** eingeben. `PFAD` durch den vollständigen Dateipfad
ersetzen (auch bei Leerzeichen ohne Anführungszeichen), `CODE` und `ID`
erst nach dem jeweiligen Abgleich übernehmen:

```text
v2-revision-pruefen PFAD
uebernehmen CODE
stand
v2-revision-vergleichen ID PFAD
probe ID S5:0000 S6:0000 S7:00000000
probe ID S5:0000 S6:0000 S7:00000080
probe ID S5:0000 S6:0000 S7:00000000
ende
```

- **Vor der Bestätigung:** Bei einer Browserdatei Nummer und beide
  SHA-256-Werte mit der vorbereiteten Revision vergleichen. Bei einem
  Archiv Nummer und „Mischpaket SHA-256“ gegen
  `project_versions.py --mischpaket check ARCHIV 1` am Ursprung prüfen.
  „Revisionsdatei SHA-256“ gilt dagegen für die komplette Datei einschließlich
  Metadaten und Leerzeichen. Quelltext, Kanäle, übersetztes ST, Nullbild
  und Exportprüfsumme wie beim [Ordner](#v2-paket-in-der-stop-konsole)
  abgleichen. Nur dann den Einmalcode als nächsten Befehl verwenden.
  `stop` verwirft das Angebot. Der Code ist keine Startfreigabe.
- **Bei der Übernahme:** Die Konsole liest den Container erneut, prüft
  beide Prüfsummen und die drei eingebetteten Dateien, übersetzt neu,
  verlangt den bytegleichen Export und prüft das Nullbild. Sie vergleicht
  das Ergebnis mit dem Angebot und liest nach der Übersetzung nochmals
  die Revisionsbytes. Bei Lesefehler, erkannter Änderung oder falschem Code
  bleibt der alte RAM-Stand erhalten. Die Konsole schreibt keine Dateien.
- **Nach der Übernahme:** `stand` liefert die neue RAM-ID. Beim Vergleich
  mit derselben Datei müssen Projekt, Kanaldatei, Profil, Plan und ST
  sowie Revisionsbytes jeweils **gleich** sein. Eine anders formatierte
  Revisionsdatei kann trotz identischer Inhalte abweichen. Nach einer
  Ordnerübernahme sind die Revisionsbytes nicht vergleichbar. Die
  [V2-Paketzeile](#v2-paket-im-browser-vergleichen) vergleicht weiterhin
  nur die drei Inhalte. Die Proben ergeben im Beispiel S6 **0 → 32768 → 0**.
  Sie benötigen die Datei nicht mehr. `ende` verwirft den RAM-Stand.

Nur `0001.sentinel-rev` bis `0256.sentinel-rev`, passend zur internen
Nummer, Format `sentinel-dp-package-revision` V1 bis 512 KiB, je Inhalt
bis 64 KiB. Keine Einzelprofile, Grafik- oder Bedienrevisionen. Linux
mit vertrauenswürdigem procfs, stabiler privater Pfad, keine symbolischen
Links für Datei oder direkten Elternordner. Während der Prüfung nicht
bearbeiten: Letzte Lesung und RAM-Wechsel sind nicht atomar. Prüfsummen
belegen weder Herkunft noch Aktualität. Keine Netzwerkübertragung, kein
automatischer Start, kein Gerätezugriff.

Offline-Prüfung: `python3 -B -m unittest tests.projects.test_profile_revision tests.projects.test_package_versions tests.projects.test_profile_package tests.profibus.test_shadow_service`
(nativer Speicherbusfall mit [lokalem Rust-Bau](RUST.md)).

### V2-Paket im Browser vergleichen

Ein identisches Zielprogramm reicht nicht als Beleg für identische Quellen.
Zum Beispiel ändert ein zusätzliches Leerzeichen am Dateiende der
Kanaldatei deren Hash, aber nicht die Zuordnung oder das erzeugte ST.

1. In der [STOP-Konsole](#v2-paket-in-der-stop-konsole) nach gemeinsamer
   Paketübernahme `stand` eingeben. Die vollständige Zeile **SENTINEL-MISCHPAKET**
   kopieren, nicht die letzte Zeile **SENTINEL-MISCHSTAND**. Bei einer
   Übernahme eines einzelnen Zielprofils ohne Quellen gibt es keine Paketzeile.
2. Im Simulator unter **ET 200L · Mischprofil → ST-, KOP-, FUP- und SFC-Symbole auf
   Mischprofilkanäle legen** den [passenden Plan, das V2-Projekt und die
   Kanaldatei](#v2-symbole-im-mischprofil-zuordnen) wählen. **Übersetzung
   vorprüfen** sendet nach Bestätigung die beiden Dateitexte an den
   Simulatorserver. Während des Einlesens einer neuen Datei sind Download
   und Vorprüfung der alten Zuordnung gesperrt.
3. Unter der Signalprobe in **V2-Paket mit RAM-Kopie vergleichen** die
   Paketzeile einfügen und **Paket lokal vergleichen** wählen. Dieser
   Vergleich benötigt keinen weiteren Serveraufruf. Die Kopierzeile wird
   nicht gesendet. Angezeigt werden die RAM-ID der Kopie und je ein
   Hashvergleich für V2-Projekt, Kanaldatei und das bei der Vorprüfung
   erzeugte Zielprofil. Es zählen die exakten UTF-8-Bytes, nicht das direkte
   ST des Mischprofil-Editors und nicht eine andere Datei auf der Festplatte.
4. Bei unveränderten Dateien müssen alle drei Zeilen **gleich** melden.
   Für die Gegenprobe eine **Kopie** der Kanaldatei mit einem zusätzlichen
   Leerzeichen nach der letzten Klammer öffnen und erneut vorprüfen. Dieselbe
   Paketzeile vergleichen: Projekt und Ziel bleiben gleich, die Kanaldatei
   erscheint als **abweichend**. Ein Zeichen der Prüfsumme ändern: Statt
   eines Vergleichs muss eine Fehlermeldung erscheinen.

Änderungen an der Zeile verwerfen das Ergebnis. Planwechsel, neue Dateiwahl,
geänderte Zuordnungen oder eine neue Vorprüfung verwerfen auch die Zeile.
Die unabhängigen manuellen Prüfbytes und das direkte ST sind kein Teil des
V2-Pakets. Der Vergleich ändert weder Plan noch Signalbild, RAM oder Betrieb.

```text
SENTINEL-MISCHPAKET 1 STAND PROJEKTHASH KANALHASH ZIELHASH ZEILENHASH
```

STAND sind 32 kleine Hexzeichen, jeder Hash 64. Der letzte SHA-256 gilt
für die ASCII-Zeichen vom Zeilenbeginn bis einschließlich ZIELHASH mit
einfachen Leerzeichen, ohne Zeilenende. Er erkennt Kopierfehler, ist **keine
Authentifizierung** und nicht die Exportprüfsumme. Ein einzelnes abschließendes
LF oder CRLF ist zulässig. Die Kopie kann veraltet sein. Vor einer Entscheidung
die RAM-ID erneut mit der Konsole abgleichen. Keine Startfreigabe und kein
Nachweis für Buszustand oder Verdrahtung.

Offline-Tests: `python3 -B -m unittest tests.projects.test_profile_package` und
`node --test --test-name-pattern=V2-Paket tests/web/dp-profile.test.cjs`.

### Entwurf vor dem Start mit dem RAM-Stand vergleichen

Nach der bestätigten Übernahme in der STOP-Konsole `stand` eingeben.
Nur bei vorhandenem RAM-Stand erscheint am Ende der Vorschau:

```text
SENTINEL-MISCHSTAND 1 STAND DATEIHASH PLANHASH
```

Diese **eine** Zeile im Mischprofil-Editor unter **Entwurf mit Typabgleich,
RAM-Stand oder Prüflauf vergleichen** einfügen und **Entwurf lokal
vergleichen** wählen. Wie beim [Laufvergleich](#entwurf-mit-abgeschlossenem-lauf-vergleichen)
werden die beiden Hashes im Browser berechnet, ohne die Kopie oder den
Entwurf zu senden. Erforderlich ist ein sicherer Browserkontext mit WebCrypto.
Auch bei einem V2-Paket stehen in dieser Zeile nur die Hashes des Zielprofils.
Für Projekt und Kanaldatei in der Konsole `paket-vergleichen ORDNER` nutzen
oder die eigene [Paketzeile im Browser vergleichen](#v2-paket-im-browser-vergleichen).

Mit der Beispieldatei aus Schritt 1 und **Beispiel laden** im Editor
stimmen Plan und ST überein. Der kompakte Download unterscheidet sich
aber in den Dateibytes von der eingerückten Beispieldatei. Nach einer
ST-Änderung erneut vergleichen: Nun weicht auch der Plan mit ST ab.
Ein STOP-Stand kann bis zu 32 Stationen enthalten; die Grenze für den
aktiven Versuch bleibt bei drei.

Die Kopie belegt weder einen Lauf noch den aktuellen Betriebszustand.
Sie ist nicht authentifiziert. Die angezeigte Stand-ID mit der Konsole
abgleichen: Auch eine bytegleiche Neuübernahme ersetzt sie. Keine
Startfreigabe, keine Änderung des Projekts. Für das Zeitdiagramm und
die Nachrechnung ist weiterhin ein abgeschlossener Lauf erforderlich.

## 32 Eingänge offline nachrechnen

Mit einer [neu gebauten Rust-Bibliothek](RUST.md#bauen-und-prüfen)
und **ohne Port oder Rundenangabe**:

```sh
python3 -B dp_shadow.py --rust-scan examples/mischprofil.bits.shadow.json
python3 -B dp_shadow.py --console --rust-scan
```

Der erste Befehl zeigt `Scankern: Rust` und `Eingangsdekodierung: Rust`.
In der zweiten Sitzung `pruefen examples/mischprofil.bits.shadow.json`
eingeben, den Plan und alle 32 Zuweisungen prüfen und nur für diesen
Test mit `uebernehmen CODE` ausdrücklich in den RAM übernehmen.
`CODE` und danach `ID` durch die jeweils angezeigten Werte ersetzen.

| Eingabe in der STOP-Konsole | S5 berechnet | S6 berechnet |
|---|---:|---:|
| `probe ID S5:0000 S6:0000 S7:00000000` | 0 | 0 |
| `probe ID S5:0000 S6:0000 S7:01000080` | 1 | 32768 |
| `probe ID S5:0000 S6:0000 S7:3412cdab` | 4660 | 43981 |
| `probe ID S5:0000 S6:0000 S7:00000000` | 0 | 0 |

Mit `stop` und `ende` schließen. S7 hat keine Ausgänge. Die ersten
zwei Bytes von S7 werden als Little-Endian-Wort nach S5 gerechnet,
die letzten zwei nach S6. Die Stationen sind synthetisch; diese Probe
sendet **nichts**. Ohne `--rust-scan` muss Python dieselbe Folge liefern.
Bei einer älteren Bibliothek kann der Scankern Rust verwenden und die
Eingangsdekodierung in Python bleiben. Siehe [Messvergleich und Grenzen](RUST.md#dp-eingangsabbild-und-bool-in-einem-aufruf).

## Begrenzter Mischprofil-Prüflauf

**Offline starten** – ohne Port und ohne Rundenangabe wird kein Adapter geöffnet:

```sh
python3 -B dp_shadow.py examples/mischprofil.shadow.json
```

Diese Anzeige prüft die Datei und berechnet das Nullbild in Python.
Der angezeigte Scankern bezieht sich auf die späteren Rechenrunden.
Optional lädt `--rust-scan` die [lokal gebaute Bibliothek](RUST.md);
das kleine Beispiel bleibt unter der Rust-Schwelle. Keine Übernahme aus
dem Webeditor, der Festplan-Konsole oder dem Live-Dienst. Die gelesenen Bytes
bleiben für den ganzen Aufruf gleich, auch wenn sich die Datei danach ändert.

**Getrennter aktiver Versuch, nur nach eigener Freigabe.** Beide Optionen
`--port` (ein absoluter, vor Ort geprüfter Adapterpfad) und `--rounds`
(1 bis 256 Rechenrunden) aktivieren den Bestätigungsdialog.
Anders als `dp_identify.py` parametriert dieser Pfad Stationen und sendet
Prozessdaten. **Die Nullanforderung kann eine Maschine beeinflussen.**
Nicht am laufenden Prozess verwenden. Nur für einen isolierten Prüfstand
mit getrennten Lasten, bestätigter Verdrahtung, unabhängiger Abschaltung,
einem einzigen Master und ausdrücklich freigegebenen Stationen.
Kein zweiter Dienst am Adapter. Voraussetzungen wie oben für pySerial und
pyprofibus, zusätzlich Linux mit procfs und
[lokaler Wiederanlaufsperre](#wiederanlaufsperre-für-mischprofile).
Der Pfad muss durchgängig stabil
und vertrauenswürdig sein. Der Beispielplan ist kein realer Gerätebefund.

1. Eigenes Profil mit höchstens drei Stationen und freier Masteradresse
   kontrollieren. Dateihash, Typen, Port, Runden und Startwarnung abgleichen.
   Im interaktiven Terminal die vollständige einmalige Bestätigungszeile
   eingeben. Ein TTY beweist weder Identität noch örtliche Anwesenheit.
   Erst danach löst der Prozess den Pfad auf und öffnet das geprüfte
   Zeichengerät über einen gehaltenen Dateideskriptor. Das verifiziert
   **nicht** das physische Gerät.
2. Der eigenständige Prozess prüft Busruhe und zweimal je Planadresse
   die reine Sechs-Byte-Diagnose. Nur passende, ungebundene Geräte
   (Master FF, Status 1 gleich 00/02, Status 2 gleich 04/05, Status 3 gleich 00)
   werden akzeptiert. Danach je Station [geprüftes Set_Prm und Chk_Cfg](#parametrierung-und-konfiguration-vor-dem-schreiben-prüfen)
   (Watchdog 100 × 10 ms,
   minTSDR 30, fünf Nullbytes, Konfiguration laut Profil) und erneute Diagnose.
   Erforderlich: eigene Masteradresse, Soll-Ident und Status 00 0C 00.
   Erst nach der Auswertung und einer erneuten STOP- und Fristprüfung
   wird die Bereitschaft für den Lauf protokolliert. Trifft STOP während
   der Auswertung ein oder läuft die Zeit ab, kann das Antwortmuster
   trotzdem eindeutig passen. Dann gilt **„Keine Lauffreigabe“**: nur
   für den Abschluss die Station berücksichtigen, nicht mehr für den
   Prüflauf. Ohne passendes Antwortmuster bleibt die Station ungeklärt
   und erhält auch keine Abschlussanforderung.
3. Zwei vollständige Nullrunden in STOP, danach je Runde einmal alle
   Stationen in Planreihenfolge und genau ein Scan über die neuen Antworten.
   Für 0x0017 immer zwei Nullbytes, für 0x0015 leere Ausgangsdaten.
   Auch ein berechnetes EIN wird **nie** als Sollwert übertragen.
   Softwaregrenzen: 4 s Einrichtung, zusätzlich ab der ersten
   Bereitschaftsanforderung weniger als 300 ms für den Rest der
   Einrichtung. Empfang, Decoder, optionale Rust-Gegenprüfung und
   Protokollierung zählen mit. Es gilt die frühere Grenze, auch für
   nachfolgende Stationen. Für Vor- und Rechenrunden zusammen gelten 10 s.
   Eine Runde samt Berechnung und der Abstand seit dem letzten Scanbeginn
   müssen jeweils unter 300 ms bleiben. Eine hohe Rundenzahl kann also
   zu einem Abbruch führen. Es wird kein fester Takt zugesichert.
4. Ende, Ctrl+C, SIGTERM oder Fehler: Kern in STOP, zwei Abschlussrunden
   mit Nullanforderungen innerhalb eines eigenen 600-ms-Budgets versuchen.
   Das Budget läuft ab Eintritt in die Abschlussphase, einschließlich
   STOP, Statusmeldung und ggf. Prüfung der Busruhe nach einem Abbruch.
   Fremdverkehr sperrt weitere Übertragungen, auch die Abschlussrunden.
   Das gilt ebenfalls, wenn sich der Empfangspuffer nicht eindeutig
   in einen gültigen FDL-Rahmen auflösen lässt: Hinter einem defekten
   Anfang kann ein fremdes Telegramm stehen. Bei fehlender oder
   uneindeutiger Abschlussantwort den Abschluss abbrechen, nicht blind
   erneut senden. Auch die übrigen Stationen sind dann **nicht** durch
   zwei vollständige Runden bestätigt. Fristen verhindern keinen
   bereits begonnenen Systemaufruf: ein Austausch kann noch laufen
   (40 ms Schreibtimeout, 55 ms Antwortfenster, bei begonnener langer
   Diagnose bis 205 ms, zuzüglich Lese- und Betriebssystemverzögerungen).
   Kein garantierter STOP-Zeitpunkt, keine Bestätigung der elektrischen
   Abschaltung. Bei Unklarheit unabhängig abschalten und vor Ort prüfen.
5. Nur nach vollständigem Buslauf und geschlossenem Adapter erscheinen
   die Eingangs- und Rechenwerte samt Min/Mittel/Max der Scan-Startabstände.
   Keine automatische Wiederholung. Kurzquittungen tragen keine Adresse,
   DX-Antworten keine Transaktions-ID. Verzögerte Duplikate, reale Watchdog-
   Wirkung, Leitungszeiten und tatsächliche Gerätekompatibilität sind nicht
   belegt. `tests/profibus/test_dp_shadow.py` nutzt ausschließlich künstliche Frames und
   Speichertransport, keinen realen Codec oder Bus.

### Startzustand des Mischprofilkerns

Vor der einmaligen Bestätigung prüft `dp_shadow.py` den **für den Versuch
vorgesehenen Kern**, nicht nur die getrennte Vorschau. Er muss im STOP
sein, ohne Scanfehler, frühere RUN- oder STOP-Scans, STOP-Wechsel, alte
Scanzeit oder Beobachtung. Alle Eingangs- und Sollwörter müssen vollständig
und null sein, auch das interne Ausgangswort einer reinen Eingangsstation.
Ein Programm, das bei Nulleingängen EIN berechnen würde, ist davon zu
unterscheiden: Vor dem ersten Scan ist noch kein Ergebnis übernommen.

Im Dienst wird der Kern vor der Arbeiterfreigabe und im Arbeiter nach
der letzten Terminalprüfung erneut geprüft. Auch nach der Vorbereitung
einer Nebenrechnung, vor und nach dem Anlegen der Sperre, nach der
Pfadauflösung und unmittelbar vor dem seriellen Öffnungsaufruf muss der
Startzustand stimmen. Nach dem Öffnen folgen Kontrollen vor und nach
der Busruhe, noch vor der ersten Diagnose. Keine zusätzliche Busanfrage.

Bei `Kein frischer Prüflauf` den Versuch verwerfen, keinen Beleg erwarten
und die Ursache vor Ort prüfen. Vor Anlegen der Sperre entsteht kein
Eintrag; ein bereits angelegter bleibt bei Abbruch bestehen. Eine
unterbrochene Vorbereitung gibt keinen neuen Start frei. Die Prüfungen
sind nicht atomar mit dem Öffnen oder Lesen. Bereits begonnene
Treiberaufrufe lassen sich damit nicht zurücknehmen. Das Nullabbild ist
weder eine Messung der Eingänge noch eine physische AUS-Bestätigung.

Offline prüfen: `python3 -B -m unittest tests.profibus.test_shadow_start`
mit Speicherbus, temporären Sperrordnern und synthetischem Treiber.
Für den nativen Fall zuvor die [Scanbibliothek](RUST.md) lokal bauen.

### Wie eine Rechenrunde bestätigt wird

Die Prüfung läuft automatisch im begrenzten Nullversuch, auch im
Vordergrunddienst. Keine neue Startoption. Die zwei Vorrunden und die
Abschlussrunden sind **keine** Rechenrunden.

1. Für ein verwendbares DX-Eingangsbild muss der Decoder zu den empfangenen
   SD2-Bytes passen: Länge, Adressen ohne SAPs, FC 08, zwei oder vier
   Nutzbytes, Prüfsumme und Endzeichen. Der Leser übernimmt die bestätigten
   Bytes unveränderlich. Ein Widerspruch zwischen Empfangsrahmen und
   Decoder sperrt weitere Telegramme **einschließlich der Abschlussnullen**.
   Stimmt der Rahmen dagegen mit dem Decoder überein, aber die Datenbreite
   nicht mit dem Stationsplan, entfällt der Scan. Die Abschlussversuche
   bleiben bei eindeutiger Buslage und ausreichender Zeit zulässig. Die optionale
   [Rust-Gegenprüfung](#fdl-antworten-im-mischprofil-gegenprüfen) umfasst
   zusätzlich andere Rahmentypen und Teilantworten.
2. Vor dem Aufzeichnen vergleicht der Dienst die unabhängig aus den
   Antwortbytes gebildeten Eingangswörter mit dem übernommenen Scan.
   RUN, Startzeit, Rundennummer und alle gehaltenen E/A-Wörter müssen
   passen. Eine reine Eingangsstation hat intern QW 0, im Bericht steht
   weiterhin „keine Ausgänge“. Ein zweiter identischer Scan zählt nicht
   als derselbe Scan.
3. Vor dem Zwischenstand prüft der Dienst die gespeicherte Probe, die
   Startabstände und das gehaltene Abbild erneut. Die Prüfungen zählen
   zur laufenden Frist. Der Standkanal erhält keine Prozesswerte.
   Ein schon übergebener Zwischenstand bestätigt weder den weiteren
   Verlauf noch den Abschluss.
4. Zum erfolgreichen [Kern-STOP](#kern-stop-vor-bericht-und-entsperrung)
   müssen die bestätigten Proben erhalten bleiben, das letzte IW jeder
   Station und die Anzahl der RUN-Scans stimmen. Auch ein zusätzlicher
   Scan im STOP macht den Nachweis ungültig.

Bei „Prozessabbild“, „Aufzeichnung“ oder „Startabstände … nicht bestätigt“
keinen erfolgreichen Verlauf annehmen. Bei eindeutiger Buslage bleiben
die vorgesehenen Abschlussversuche zulässig. Keine Wiederholung des
Scans, keine Vergleichszeile, die Wiederanlaufsperre bleibt bestehen.
Die Prüfung erkennt widersprüchliche Daten, nicht jeden logisch falschen
Rechenwert, eine vertauschte Verdrahtung oder eine verspätete Doppelantwort.

Offline im Projektordner:
`python3 -B -m unittest tests.profibus.test_dp_shadow tests.profibus.test_shadow_stop`.
Die Tests nutzen einen Speicherbus. Bei zwei erfolgreichen Rechenrunden
mit drei Stationen sind es 18 Nullanforderungen; bei einem unbestätigten
ersten Scan mit eindeutiger Buslage 15 und kein Laufbeleg. Optionale
Rust-Fälle erfordern die lokal gebaute Bibliothek.

### Kern-STOP vor Bericht und Entsperrung

Der begrenzte Nullversuch prüft zwei verschiedene Ergebnisse:
die Antworten auf die Abschlussanforderungen und den **STOP des privaten
Rechenkerns**. Weder das eine noch das andere bestätigt die elektrische
Abschaltung. Das gilt bei direktem Dateiaufruf, in der RAM-Konsole und
im Vordergrunddienst, auch mit `--rust-scan`.

Für einen erfolgreichen Versuch muss der frische Kern vom STOP-Zähler
0 genau auf 1 wechseln, in STOP stehen und für weitere Scans gesperrt
sein. Alle geplanten Stationen müssen in der richtigen Reihenfolge
vorliegen. Jedes gehaltene Soll-QW muss exakt 0 sein, auch das interne
Wort einer reinen Eingangsstation. Der STOP löscht **nicht** das letzte
Eingangsbild oder den privaten Verlauf. Ein im Bericht berechnetes
EIN ist also mit einem korrekt zurückgesetzten Kern vereinbar.

Die Prüfung erfolgt vor und nach den Abschlussrunden im gleichen
600-ms-Fenster, nach dem Schließen des Adapters, unmittelbar vor der
Berichtsausgabe und vor Freigabe der Wiederanlaufsperre. Bei
`Kern-STOP und Nullabbild nicht bestätigt.` wird nur das Rücksetzen
noch einmal versucht. Kein neuer Scan und keine zweite Portöffnung.
Die bisherigen Abschlussnullen bleiben bei eindeutiger Buslage und
ausreichender Restzeit zulässig. Auch ein nachgeholter STOP macht den
Versuch nicht erfolgreich: keine Vergleichszeile, Startsperre bleibt
bestehen. Das Fehlerprotokoll in Reihenfolge lesen, etwa erst den
Ausfall einer Station und danach den Fehler im Abschluss.

Wenn der Fehler erst beim oder nach dem Schreiben auffällt, kann der
Bericht schon sichtbar sein. **Bericht verwerfen und vor Ort prüfen.**
Prüfung, Ausgabe und Entfernen der Sperre sind keine atomare Operation.

Offline prüfen: `python3 -B -m unittest tests.profibus.test_shadow_stop`. Im Beispiel
mit einer Rechenrunde hält der Kern vor STOP die Sollwerte 32768 und 1.
Bei allen sechs anschließenden Stationsanfragen stehen die Sollwörter
auf 0. Die Anfragen enthalten wie vorher nur Nullausgänge. Ein absichtlich
verbliebenes Sollbit, eine zusätzliche STOP-Generation oder ein fehlender
STOP verhindern den Erfolg trotz beantworteter Abschlussrunden. Nur
Speichertransport; für den nativen Paketfall zuvor die
[Scanbibliothek](RUST.md) lokal bauen.

### Wiederanlaufsperre für Mischprofile

**Neue Voraussetzung nur für aktive Aufrufe von `dp_shadow.py`:** ein
vorab eingerichteter, dauerhafter lokaler Ordner `/var/lib/sentinel-mischlauf`
(Modus 0700, Eigentümer ist das ausführende Betriebskonto, kein Symlink).
Der Dienst legt diesen Ordner nicht an. Nicht als root starten, um
fehlende Zugriffsrechte zu übergehen. Die Offline-Prüfung benötigt den
Ordner nicht. Profil, Port und Arbeitsverzeichnis wählen keinen Sperrpfad.

Dateiaufruf, RAM-Konsole und Vordergrunddienst teilen dieselbe Sperre:

- Ein vorhandener Eintrag `.sentinel-mischlauf.lockout` verhindert schon
  den Startdialog. Erst bei bestätigtem Start erzeugt der Prozess die
  leere Datei exklusiv und synchronisiert sie und den Ordner, bevor er
  den Adapterpfad auflöst. Scheitert das, wird kein Adapter geöffnet.
- Der Prozess hält den Eintrag bis nach **Abschlussbericht und letzter
  Abbruchprüfung**. Erst nach vollständiger Rundenzahl, bestätigtem
  Abschluss und Adapterschluss schreibt er Protokoll, STOP-Hinweis und
  Messreihe. Er prüft die Schreibmenge und leert den Ausgabepuffer.
  Im Vordergrunddienst prüft er unmittelbar vor und nach der Ausgabe
  nochmals auf Terminaleingaben.
  Bei kurzer oder fehlgeschlagener Berichtsausgabe bleibt der Eintrag
  bestehen. Ein blockierter Bericht kann das Programmende verzögern;
  der Adapter ist dann bereits geschlossen.
- Danach entfernt der Prozess seinen eigenen Eintrag. Erst wenn auch
  Synchronisation und Schließen des Ordners gelungen sind, schreibt er
  die Vergleichszeile `SENTINEL-MISCHLAUF`. Bei einem Fehler nach dem
  Löschen kann der Eintrag also schon fehlen, obwohl kein Beleg erscheint.
  Scheitert erst die Ausgabe der Vergleichszeile, meldet der Aufruf einen
  Fehler und setzt die Sperre **nicht** erneut: Inzwischen könnte ein
  anderer Versuch den Ordner benutzen. **Nur den vollständigen Bericht
  mit letzter Zeile und erfolgreichem Prozessende verwenden.** Auch eine
  sichtbare Zeile allein ist kein Erfolgsnachweis.
- Bei Fehler, STOP oder Prozessverlust vor dem Entfernen bleibt ein
  bereits gesetzter Eintrag bestehen. Das gilt auch bei beantworteten
  Abschlussrunden nach STOP und bei Fehlern vor dem ersten Telegramm.
  **Nicht einfach erneut starten.** Unabhängig abschalten, laufende Versuche ausschließen,
  Anlage und Ursache vor Ort prüfen. Es gibt keinen automatischen Reset.
  Eine Aufhebung durch die zuständige Administration setzt eine gesonderte
  Freigabe und festgestellte sichere Bedingungen voraus. Sie ist selbst
  keine Startfreigabe.

Die Sperre gilt nur für diese Aufrufe mit demselben, unveränderten
Sperrordner. Sie schützt nicht vor anderen Programmen, Rechnern,
getrennten Dateisystemen oder manuellen Änderungen. Kein Ersatz für
Masterexklusivität, Gerätewatchdog oder unabhängige Abschaltung.
Für die Ausgabe ein beschreibbares, blockierendes Terminal benutzen.
`sentinel/services/console_output.py` prüft bei ungepuffertem Python (`-u`) die Anzahl
geschriebener Bytes, sonst die Zeichenanzahl und jeweils `flush()`.
Das bestätigt weder die Anzeige noch das Lesen durch einen Menschen.
Bei einem Ausgabefehler liefert `main()` normalerweise 1. Entscheidend
ist **kein Erfolg**: Bei defekter Pipe kann CPython beim Beenden erneut
zu schreiben versuchen und stattdessen z. B. Exitcode 120 liefern.
Während der Berichtsausgabe gelten wieder die vor dem Versuch gesetzten
Signalhandler. Prozessabbruch kann jede weitere Ausgabe verhindern.

Offline prüfen: `python3 -B -m unittest tests.profibus.test_shadow_lock tests.profibus.test_shadow_service`.
Die Tests verwenden temporäre Ordner, Kindprozessabbruch, Terminaldoppel
und Speicherbus. Kein Nachweis für Stromausfall oder das Dateisystem des Pi.

### Begrenzter Vordergrunddienst für Mischprofile

**Aktiver Busbetrieb, keine Freigabe durch diese Anleitung.** Nur unter
allen Bedingungen des [Prüflaufs](#begrenzter-mischprofil-prüflauf).
Die zusätzliche Option `--service` erfordert `--console`, einen expliziten
Port und die Rundenanzahl. Kein Start über eine Profildatei als Argument.
Ein eigenes interaktives Linux-Terminal im Zeilenmodus verwenden, keine
Umleitung, keinen zweiten Leser, keine gemeinsam genutzte Sitzung.

Die Konsole, die einmalige Startbestätigung und die Bedienung verwenden
im Dienst **denselben Eingabedeskriptor ohne Textpuffer**. So bleibt
eine weitere lesbare Zeile für die Prüfung vor dem Start sichtbar.
Voraussetzung ist der normale Linux-Zeilenmodus (`ICANON` an, `EXTPROC`
aus) von Anfang an. Keine anderen Leser, keine Umstellung während der
Sitzung. Im Profildialog gilt die Eingabekodierung des Terminals,
für die Bestätigung die exakte ASCII-Zeile mit Enter. Dialogzeilen
ab 4096 Byte einschließlich Zeilenende, ein fehlendes Zeilenende oder
mehrere Zeilen in einem Lesezugriff führen zum Abbruch. Befehle einzeln
nach Aufforderung eingeben, nicht als Befehlsblock einfügen.

1. Wie [oben](#mischprofil-in-den-ram-übernehmen) das Profil prüfen,
   ausdrücklich übernehmen und die Stand-ID kontrollieren. Weder der
   Prozessstart noch die Übernahme öffnet den Adapter.
2. Erst nach `nulllauf ID` und dem separaten Bestätigungsdialog mit dem
   Zusatz `DIENST` darf genau ein Busarbeiter starten. Vor dem Startdialog
   rekonstruiert der Dienst aus dem vorbereiteten Scan den Master, die
   geordneten Stationsadressen mit Identnummern und den ST-Quelltext.
   Weicht das Ergebnis vom übernommenen RAM-Ziel ab, gibt es keinen
   Startdialog und keine Adapteröffnung. Vor und unmittelbar nach dem
   Start des Busarbeiters prüft die Bedienung das Terminal. Erst nach
   der zweiten Prüfung darf der Arbeiter den Adapterpfad auflösen.
   Bereits lesbare Eingabe, EOF oder ein Lesefehler verhindern die
   Freigabe. Die letzte Abfrage und die Freigabe sind nicht atomar.
   Befehle, die erst nach dieser Abfrage eintreffen, können sich mit dem
   Öffnen überschneiden, auch wenn sie noch vor der Freigabe eintreffen.
   Der Arbeiter führt Prüfung, Nullrunden, Berechnung und Abschluss unabhängig
   von Browser und weiteren Befehlen aus. Die Grenzen **1–256 Runden,
   höchstens drei Stationen und 10 s für Vor- und Rechenrunden** bleiben.
3. Währenddessen `stand` und Enter: Momentaufnahme mit Lauf-ID,
   RAM-Stand, Phase, Zahl vollständig berechneter Scans und beiden
   SHA-256-Werten. **Datei** sowie **Plan und ST** mit dem zuvor
   übernommenen Stand abgleichen. Auch wenn die Quelldatei inzwischen
   geändert oder gelöscht wurde, beziehen sich die Angaben auf die
   ausgewählten RAM-Daten. Die Abfrage liest weder Datei noch Bus neu.
   Ab zwei vollständigen Scans erscheinen bei frischem Stand zusätzlich
   Minimum, Mittel und Maximum der bisherigen Scan-Startabstände in ms.
   Es sind Zwischenwerte, keine Aussage über Rechendauer oder den Erfolg
   des Versuchs. Keine Prozesswerte in der Momentaufnahme.
   Ab 300 ms seit dem letzten Scanstart, bei rückläufiger Prüfuhr oder
   in der Abschlussphase werden keine aktuellen Abstände angezeigt.
   Nach dem Formatieren prüft der Dienst den Stand erneut. Ist der
   Scan inzwischen zu alt, die Uhr zurückgesprungen oder der Stand
   ersetzt worden, erscheint statt der Zwischenwerte „Momentaufnahme
   überholt“. Bei Bedarf erneut `stand` eingeben. Bei einem erkannten
   Fristfehler des Versuchs hat die Abbruchwarnung Vorrang.
   Die Zeile altert nach der Ausgabe; sie ist weder eine laufende Anzeige
   noch eine elektrische Rückmeldung oder die abschließende Vergleichszeile.
4. `stop` und Enter, `ende`, Ctrl+C, SIGTERM oder SIGHUP fordern den
   Abbruch an. Jede andere oder unvollständig gelesene Eingabe, EOF oder ein
   Ausgabefehler beim Status bricht ebenfalls ab. Kein Nachladen, kein
   zweiter Start. Bei Abbruch keine Vergleichszeile, einen bereits
   begonnenen Bericht verwerfen. Das Ende der Abschlussversuche und das
   Schließen des Adapters abwarten. Bei Unklarheit unabhängig abschalten.

Der Zeilenmodus liefert getippte Zeichen normalerweise **erst mit Enter**.
Nach Ende des Arbeiters prüft die Bedienung das Terminal, dann nochmals
vor und nach dem Schreiben des Berichts. Noch lesbare Eingabe (auch ein
unbearbeitetes `stand` oder ein `stop` hinter der letzten Statusabfrage)
verhindert bei diesen Prüfungen die Sperraufhebung und den Erfolgsbeleg.
Die Messreihe kann bereits sichtbar sein. Die letzte Abfrage vor der
Freigabe und das Entfernen der Sperre sind nicht atomar. Deshalb prüft
der Dienst nach der Freigabe vor der Vergleichszeile erneut das Terminal
und den STOP. Jetzt noch erkannte Eingaben verhindern den Beleg, aber
**die Sperre ist bereits aufgehoben**. Nicht automatisch neu starten.
Die letzte Prüfung und die Ausgabe sind ebenfalls nicht atomar; eine
bereits begonnene Ausgabe kann nicht zurückgeholt werden.
Ein vorzeitiger Python-Ausstieg (`SystemExit`, auch mit Code 0) in der
Bedienung oder im Busarbeiter während des bestätigten Versuchs zählt
als Fehler. Das gilt auch beim Schließen des Adapters. Ein hängender
Treiberaufruf kann weiterhin den Abschluss und die Ausgabe verhindern.

Die Bedienung prüft die Eingabe mit maximal 50 ms Wartezeit je
`poll`-Aufruf. Für die kurzen Bedienzugriffe wird der jeweilige
Dateideskriptor vorübergehend auf nicht blockierende E/A gestellt.
Keine garantierte Reaktionszeit: Betriebssystem, Treiber und bereits
begonnene Systemaufrufe können verzögern. STOP unterbindet keine
Abschluss-Nullrunden. Weder Prozessverlust noch ein unbedienbares Terminal
ersetzen eine unabhängige Abschaltung. Kein Hintergrundbetrieb, kein
automatischer Wiederanlauf und keine neue Fernsteuerung oder Rollenprüfung.
`tests/profibus/test_shadow_service.py` verwendet Testterminals, eine lokale anonyme Pipe
und Speichertransport – kein reales Terminal, Gerät oder PROFIBUS-Netz.

Offline-Nachweis: `python3 -B -m unittest tests.profibus.test_shadow_service.ServiceInput`.
Bei einer anonymen Pipe mit nachgebildeten Terminalmerkmalen konnte der
frühere Textleser ein direkt nach der Bestätigung folgendes `stop`
vorab lesen. Der Dienst sah es nicht und meldete nach 18 Nulltransfers
am Speicherbus Erfolg. Jetzt verhindert sowohl ein gemeinsamer Lesezugriff
auf beide Zeilen als auch ein beim Start noch lesbares `stop` die
Adapteröffnung. Kein Beleg, dass der frühere Fehler an einem echten
Terminal auftrat.

#### SFC-Nebenrechnung im Nullversuch

**Nur die Dateien prüfen, ohne Buszugriff:** Im Projektverzeichnis ausführen:

```sh
python3 -B dp_shadow.py examples/mischprofil.shadow.json \
  --sfc-probe examples/schrittkette.json examples/schrittkette.kanaele.json
```

Erwartet: die Plananzeige, `SFC V5 · getrennte Nebenrechnung (Python)`,
die SHA-256-Werte beider Dateien und `Nur Plananzeige. Kein Adapter geöffnet.`
Die [Kanaldatei](SFC.md#kanaldatei-im-browser-erstellen) muss an die exakten
Projektbytes gebunden sein. Master, Stationen, Reihenfolge und Typen müssen
zum ST-Profil passen. Eine andere Reihenfolge ist auch dann ein Fehler,
wenn alle Adressen stimmen. Jede der beiden Dateien darf höchstens 64 KiB
groß sein. Die Beispieladressen sind synthetisch, kein Anlagenplan.

**Im Dienst** ist derselbe Zusatz nur einmal, zusammen mit
`--console --service` und `--runden-pruefsumme` zulässig. Die übrigen
Startbedingungen, insbesondere die **gesonderte Freigabe für aktiven
Buszugriff**, gelten unverändert. Auch Nullanforderungen können abschalten.
Es gibt keinen eigenen SFC-Start, keine Übernahme als Steuerprogramm und
keinen zusätzlichen Buszugriff. Ohne den Zusatz bleibt der Dienst beim
bisherigen ST-Versuch.

1. Vor dem Bestätigen beide vollständigen SHA-256-Werte mit den zuvor
   festgehaltenen Sollwerten vergleichen. Der Dienst verwendet die gelesenen
   Dateien im Speicher, nicht spätere Änderungen an den Pfaden. Die Eingabe
   enthält vor dem Zufallswert zusätzlich `SFC-P-PROJEKT-KANÄLE`: P für
   Python, R für die mit `--rust-scan` erforderliche Rust-Schritttabelle,
   dann jeweils die ersten zwölf Hexzeichen der beiden SHA-256-Werte.
   Die Kürzel ersetzen weder den vollständigen Abgleich noch eine
   Herkunftsprüfung. Die ST-Kernwahl wird getrennt angezeigt.
2. Erst nach bestätigtem ST-Abbild und Aufzeichnung erhält die Schrittkette
   eine Kopie derselben Eingangsbytes, Rundennummer und Startzeit. Der
   Dienst prüft die Schrittfolge und die Zuordnung aller Stationswörter vor
   der Fortschrittsmeldung. Keine SFC-Auswertung in Anlauf- oder
   Abschlussrunden. Die Rechenzeit zählt gegen die bestehenden Fristen;
   es gibt keinen zweiten Takt. `stand` und Standpipe liefern weder
   Schritte noch Prozesswerte.
3. Erst nach bestätigtem STOP beider Kerne und geschlossenem Adapter stehen
   **vor** den ST-Zeilen die vorläufigen `SFC #`-Zeilen. Der linke Schritt
   bestimmt die berechneten Ausgänge, der rechte den nächsten Scan.
   **Nur bei abschließender Vergleichszeile und Prozessende mit Exit 0
   verwenden.** Bei spätem STOP, Schreib- oder Entsperrfehler können schon
   sichtbare Werte ungültig sein. Die Ausgabe und die letzten Prüfungen
   sind nicht atomar.
4. Zum Nachrechnen des ST-Verlaufs weiter erst ab `#1 +` kopieren. Die
   V2-Rundenprüfsumme und ein etwaiger Revisionsbeleg binden **keine**
   SFC-Dateien oder SFC-Zeilen. Bei einem normalen V2-Verlauf ohne
   Revisionszeile lässt sich die [historische SFC-Probe](SFC.md#historische-eingänge-mit-einer-schrittkette-erproben)
   mit demselben Paar wiederholen. Bei einem revisionsgebundenen Verlauf
   beide Belegzeilen unverändert für [`sfc_profile.py --revision`](SFC.md#sfc-mit-einem-revisionsgebundenen-verlauf-prüfen)
   verwenden. Für die reine ST-Nachrechnung genügt `profile_replay.py --revision`.

Offline-Prüfung: `python3 -B -m unittest tests.profibus.test_shadow_sfc`
(inklusive Rust-Fällen nach lokalem Bau). Der Speicherbus liefert bei zwei
Runden mit und ohne Zusatz dieselben 18 Nullanforderungen. STOP nach der
ersten Rechenrunde: 15, Antwortverlust im Testfall: 11. Keine Bestätigung
des tatsächlichen Busverhaltens, der Verdrahtung oder einer Abschaltung.

#### Timer-Nebenrechnung im Nullversuch

**Nur Dateien prüfen, ohne Buszugriff:** Im Projektordner ausführen:

```sh
python3 -B dp_shadow.py examples/mischprofil.shadow.json \
  --timer-probe TP examples/impulszeit.json examples/impulszeit.kanaele.json
```

Erwartet: `TP · getrennte Nebenrechnung (Python)`,
`S7.I31 → TP (PT=60 ms) → S6.Q15`, beide SHA-256-Werte und
`Nur Plananzeige. Kein Adapter geöffnet.` Die Anzeige führt keine
Timerfolge aus. Fehlerprobe: nur `TP` durch `TOF` ersetzen. Die
Deklaration passt nicht mehr, Exit 1 ohne Adapteröffnung.

Alternativ die [Einschaltzeit](../examples/einschaltzeit.json) mit
[`TON`-Kanaldatei](../examples/einschaltzeit.kanaele.json) oder die
[Ausschaltzeit](../examples/ausschaltzeit.json) mit
[`TOF`-Kanaldatei](../examples/ausschaltzeit.kanaele.json) wählen.
Genau ein direkter Timer, nur die beiden explizit zugeordneten Kanäle,
je Datei höchstens 64 KiB. Der Master und die geordnete Stationsliste
einschließlich der Typen müssen dem gewählten ST-Profil entsprechen.
Die Beispielpläne sind synthetisch und keine Vorlagen für eine reale Anlage.

**Im Dienst:** Nur nach gesonderter Freigabe für den konkreten aktiven
Nullversuch gelten zusätzlich zu den bisherigen Schutzbedingungen:

1. `--timer-probe TYP PROJEKT KANALDATEI` einmal mit `--console --service`
   und `--runden-pruefsumme` angeben. Nicht mit `--sfc-probe` oder `--ea-probe` kombinieren.
   Der Timer ersetzt weder das installierte ST-Programm noch dessen
   Prüfung. Auch reine Nulltelegramme können reale Ausgänge abschalten.
2. Typ, Eingangs- und Zielbit, PT und die vollständigen SHA-256-Werte
   gegen die vorgesehenen Dateien prüfen. Verwendet werden die bereits
   geladenen Bytes. Die Bestätigung enthält vor dem Zufallswert zusätzlich
   `TIMER-TYP-P-PROJEKT-KANÄLE`: z. B. `TIMER-TP-P-` gefolgt von den
   ersten zwölf Hexzeichen je SHA-256, getrennt durch einen Bindestrich.
   P steht für Python, R für [`--rust-timer`](RUST.md#timer-im-mischprofil-nullversuch).
   Der Schalter betrifft nur die Nebenrechnung; `--rust-scan` allein
   wählt für den Timer kein Rust. Die Kürzel sind kein Herkunftsnachweis.
3. Der [Timeradapter](#timer-mit-einzelnen-eingangsbildern-prüfen) erhält
   eine Kopie der vollständigen ST-Eingangsantworten mit derselben
   Rundennummer und Startzeit. Alle Stationswörter werden verglichen.
   In das logische Timerprojekt gelangt nur das zugeordnete Eingangsbit;
   andere logische Eingänge bleiben null. Keine Rechnung in den Vor- oder
   Abschlussrunden, kein zweiter Takt. Der Zeitbedarf zählt gegen dieselben
   Fristen. Die Prüfung erfolgt vor der Fortschrittsmeldung. Weder
   `stand` noch die Standpipe liefern Timerwerte. Das Sollwort gelangt
   nicht an den Treiber. Es gibt keine zusätzlichen Anfragen.
4. Erst nach STOP beider Kerne und Adapterschluss stehen die
   **vorläufigen** Timerzeilen vor dem ST-Verlauf. Beispiel:
   `TP #2 +45.000000 ms · IN=0 · ET=45 ms · Q=1 · S2 Soll-QW=32768`.
   Das ist eine Rechnung, keine Rückmeldung. Nur bei abschließender
   Vergleichszeile und **Prozessende mit Exit 0** verwenden. Bei spätem
   Abbruch oder Ausgabefehler können bereits sichtbare Zeilen ungültig sein.
5. Die ST-Rundenprüfsumme und ein Revisionsbeleg binden **keine**
   Timerdateien oder Timerwerte. Den ST-Verlauf erst ab `#1 +` kopieren.
   Bei einem gewöhnlichen V2-Verlauf lassen sich dieselben Eingänge
   mit dem Timerpaar [nachrechnen](#ausschaltverzögerung-und-impuls-mit-historischen-eingängen-prüfen).
   Bei Revisionsbindung beide Belegzeilen erhalten und
   [`--revision` mit der Timerprobe kombinieren](#timer-mit-einer-paketrevision-nachrechnen).

Offline-Test: `python3 -B -m unittest tests.profibus.test_shadow_timer`.
Das Testdouble nutzt eigene Kanaldateien für S1 bis S3, nicht den obigen
Beispielplan. Bei vier Rechenrunden im Abstand von 45 ms und PT = 60 ms
ergibt sich für TON an einem durchgehend hohen Eingang Q = `0011`.
Bei IN = `1000` ergeben sich für TOF `1110` und für TP `1100`.
Mit und ohne Timer bleiben alle 24 Nullanforderungen gleich.
Das prüft weder die Verdrahtung noch eine reale Abschaltung.

#### V2-Originalpaar im Nullversuch

**Nur Dateien prüfen, ohne Buszugriff:** Im Projektordner ausführen:

```sh
python3 -B dp_shadow.py examples/mischprofil.shadow.json \
  --ea-probe examples/zeitzaehler.json examples/zeitzaehler.kanaele.json
```

Erwartet: `V2-ST-Original · getrennte Nebenrechnung (Kern Python, E/A Python)`,
die SHA-256-Werte beider Dateien, der geordnete Plan und alle Zuordnungen,
darunter `S7.I31 → Start (S5.I0)` und `ZeitFertig (S5.Q0) → S6.Q15`.
Abschluss: `Nur Plananzeige. Kein Adapter geöffnet.` Die Anzeige führt
keine Folge am Original aus. Fehlerprobe: nur die Kanaldatei durch
`examples/impulszeit.kanaele.json` ersetzen. Die Projektbindung stimmt
nicht mehr, Exit 1. Die Beispiele sind synthetisch, kein Anlagenplan.

Im Unterschied zur [Timerprobe](#timer-nebenrechnung-im-nullversuch)
läuft hier das [symbolische Originalprogramm](../README.md#v2-st-direkt-am-gemischten-ea-abbild-prüfen)
mit seinen Merkern und Bausteinen. Keine Übersetzung, kein RETAIN.
Beide Dateien dürfen jeweils höchstens 64 KiB groß sein. Master,
Stationsreihenfolge und Typen müssen exakt zum installierten Mischprofil
passen. Die Zuordnung ersetzt weder dessen ST noch dessen Freigabe.

**Im Dienst** nur nach gesonderter Freigabe für den konkreten aktiven
Nullversuch. Auch Nullanforderungen können reale Ausgänge abschalten.

1. `--ea-probe PROJEKT KANALDATEI` einmal mit `--console --service` und
   `--runden-pruefsumme` verwenden. Höchstens eine Nebenrechnung:
   nicht mit `--timer-probe` oder `--sfc-probe` kombinieren.
2. Geordnete Stationen, alle Signalwege, Kernwahl und beide vollständigen
   SHA-256-Werte mit den vorgesehenen Originalen vergleichen. Vor dem
   Zufallswert steht zusätzlich `EA-PP-PROJEKT-KANÄLE`: zuerst die
   tatsächliche Kernwahl des Originals, dann die Bitzuordnung (jeweils
   P für Python oder R für Rust), dann die ersten zwölf Hexzeichen der
   beiden SHA-256-Werte. Die Kürzel sind kein Herkunftsnachweis.
   [Rust-Auswahl und Messung](RUST.md#v2-originalpaar-im-nullversuch).
3. Nach der Terminalbestätigung werden beide Dateien vor dem Versuch
   erneut bytegenau verglichen. Änderung oder Lesefehler: kein Start.
   Die Prüfung ist keine atomare Momentaufnahme; danach zählen nur die
   geladenen Bytes. Keine Nachladung während der Runden.
4. Der [Adapter](../sentinel/profibus/shadow_mapped.py) erhält nur Kopien
   vollständig bestätigter Rechenrunden mit identischer Nummer und Startzeit.
   Kein zweiter Takt, keine Rechnung in Vor- oder Abschlussrunden.
   Die zusätzliche Laufzeit zählt gegen die bestehenden Fristen. Die
   Sollwörter gehen weder an den Treiber noch an `stand` oder die Standpipe.
5. Erst nach Kern-STOP und Adapterschluss erscheinen **vorläufige**
   E/A-Zeilen vor dem ST-Verlauf. Nur nach abschließender Vergleichszeile
   **und Prozessende mit Exit 0** verwenden. Bei einem späten Fehler
   können die Zeilen bereits sichtbar oder die Sperre bereits entfernt sein.
   Ab `#1 +` den ST-Verlauf einschließlich aller Belegzeilen kopieren.
   Weder ST-Rundenprüfsumme noch Revisionsbeleg binden das Zusatzpaar,
   seine Ausführung oder die E/A-Rechenwerte.
   Dieselben Eingänge lassen sich mit einem [separaten Originalpaar nachrechnen](#v2-originalpaar-an-historischen-eingängen-prüfen).

Offline-Test: `python3 -B -m unittest tests.profibus.test_shadow_mapped`.
Separates Speicherdoppel mit S1–S3, TON 60 ms und Zählschwelle 1:
Bei 0/45/90/135 ms ergibt sich für S1 das Sollwort 8, für S2
0/0/32768/32768 und für S3 kein Ausgang. Mit und ohne Nebenrechnung
dieselben 24 Nullanforderungen. Kein Nachweis einer physischen Rückmeldung
oder einer sicheren Abschaltung.

#### Wenn der Busarbeiter nicht zurückkehrt

Im Dienst prüft die Terminalbedienung auch ohne `stand` die jeweils
früheste vom Busarbeiter gesetzte Grenze. Sie verwendet dieselbe monotone
Zeitbasis: 4 s Einrichtung, ab der ersten Bereitschaftsanforderung
zusätzlich 300 ms, bei Vor- und Rechenrunden 300 ms je Runde bzw. seit
dem letzten Scanstart und insgesamt 10 s. Die zulässigen Abschlussversuche
haben ein eigenes Fenster von 600 ms. **Das Erreichen der Grenze zählt
bereits als Fehler.** Die Bedienung fordert höchstens 50 ms Wartezeit an,
bei bekanntem kürzerem Rest auf volle Millisekunden aufgerundet. Ein
neues Fenster kann in einer schon laufenden Wartezeit beginnen.

Bei erkannter Überschreitung fordert die Aufsicht STOP an, schließt den
optionalen Standkanal und versucht einmal, am Terminal zu warnen, etwa:

> Dienstaufsicht: Zeitgrenze des Prüflaufs erreicht. STOP angefordert. Abschluss ausstehend · keine AUS-Bestätigung.

Auch bei einem Fehler der Prüfuhr oder einer misslungenen Warnung bleibt
der Versuch abgebrochen. Die Aufsicht wartet auf denselben Busarbeiter.
Sie öffnet keinen weiteren Port und schließt dem Arbeiter den Adapter
nicht unter der Hand. Nach STOP nimmt sie keine weiteren Befehle an,
beobachtet aber das Abschlussfenster weiter. Ein vom Arbeiter gemeldeter
Zeitfehler bleibt auch beim Wechsel in den Abschluss oder bei einem
hängenden Schließen erkennbar. Kein Erfolgsbericht, keine Vergleichszeile,
keine automatische Aufhebung der Startsperre.

Vor einer weiteren regulären Schreibübergabe prüft der Arbeiter die
Dienstflags auch nach der letzten Zeitabfrage. Ein abgelaufenes
Abschlussfenster erlaubt keine weiteren Nullanforderungen. Ein früherer
STOP verhindert dagegen nicht die getrennt zulässigen Abschlussversuche
bei eindeutiger Buslage. **Eine Abbruchanforderung unterbricht keinen
laufenden Treiberaufruf.** Die letzte Prüfung und der Schreibaufruf sind
nicht atomar. Für Pfadauflösung, Adapteröffnung und Schließen kommt keine
neue Frist hinzu. Hängen der Prozess, die Bedienung oder die Ausgabe,
können Erkennung, Warnung oder Abschluss ausbleiben. Bei Unklarheit
unabhängig abschalten und vor Ort prüfen.

Offline-Nachweis: `python3 -B -m unittest tests.profibus.test_shadow_watch tests.profibus.test_shadow_service`.
Bei einem Halt vor dem zehnten Datenaustausch fordert der Dienst schon
vor der Rückkehr des Arbeiters STOP an. Nach der Rückkehr folgen im
eindeutigen Dreistationen-Test nur noch die sechs Abschlussanforderungen
mit Nullausgängen. Der Versuch scheitert trotz beantworteter
Abschlussrunden. Kontrollierte Uhr und Speicherbus, keine gemessene
Reaktionszeit auf dem Pi. Der Rust-Paketfall benötigt die lokal gebaute
[Scanbibliothek](RUST.md).

### Lokaler Standkanal ohne Prozesswerte

Statt einzelne `stand`-Zeilen zu kopieren, kann ein **separater lokaler
Leser** Zwischenstände automatisch mit einer Offline-Datei vergleichen.
Nur für den begrenzten Vordergrunddienst, standardmäßig aus. Kein
Netzwerkdienst, kein Browserzugang und kein zusätzlicher Befehlseingang.
Der Leser kann weder ein Projekt übernehmen noch starten, quittieren
oder stoppen. Das Terminal bleibt für die Bedienung erforderlich.

**Ohne Bus ausprobieren** (Linux, Projektverzeichnis). Dieses Beispiel
erzeugt drei **künstliche** Zwischenstände zum Beispielprofil und startet
nur den Leser. Die IDs sind Platzhalter. Weder Dienst noch Adapter werden
gestartet:

```sh
python3 -B - <<'PY'
from hashlib import sha256
import os, select, subprocess, sys
from pathlib import Path
from time import monotonic_ns
from dp_profile import ProfileScan
from sentinel.projects.project_store import canonical_json
from sentinel.profibus.shadow_service import Progress
from shadow_status import Publisher

path = Path("examples/mischprofil.shadow.json")
raw = path.read_bytes()
plan = canonical_json(ProfileScan(raw).document())
identity = ("0"*16, "1"*32, sha256(raw).hexdigest(), sha256(plan).hexdigest())
r, w = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
publisher = Publisher(w, identity, 4)
with subprocess.Popen([sys.executable, "-B", "shadow_status.py", str(path)],
                      stdin=r, stdout=subprocess.PIPE, text=True) as reader:
    os.close(r)
    try:
        progress = Progress()
        for n in (1, 2, 3):
            progress.scan(n, monotonic_ns())
            publisher.publish(progress, lambda: True)
            assert select.select([reader.stdout], [], [], 2)[0]
            line = reader.stdout.readline().strip()
            assert f"{n}/4 Scans · Datei gleich · Plan und ST gleich" in line, line
            print(line)
    finally:
        publisher.close()
    end, _ = reader.communicate(timeout=2)
    assert reader.returncode == 0 and "kein aktueller Stand" in end
    print(end.strip())
PY
```

Erwartet: `1/4`, `2/4` und `3/4 Scans · Datei gleich · Plan und ST gleich`,
zuletzt `Standkanal beendet · kein aktueller Stand bestätigt.` Der
Leser muss rechtzeitig laufen: verpasst er das 300-ms-Fenster, ist eine
fehlende Ausgabe richtig. Weitere Offline-Prüfungen:
`python3 -B -m unittest -v tests.monitoring.test_shadow_status tests.profibus.test_shadow_service`.
Der optionale native Paketfall benötigt die [lokale Bibliothek](RUST.md#bauen-und-prüfen).

**Anschluss für eine separat freigegebene Versuchsumgebung:**

1. Vertrauenswürdige lokale Prozessverwaltung, echtes procfs, dieselbe
   monotone Uhr, stabiler Deskriptorbestand. Mit
   `os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)` eine neue anonyme Pipe anlegen.
   Genau ein Leser und ein Schreiber. Keine weiteren Kopien offen halten,
   keine Änderungen an den Flags, kein Austausch oder Wiederverwenden der
   Deskriptoren. Ein offenes zweites Schreibende würde die Endeerkennung
   verhindern. Keine Dateien, benannten FIFOs, Paket-Pipes oder Umleitungen
   der Dienst-Standardein- und -ausgabe verwenden.
2. Leseseite wie im Beispiel als stdin an
   `python3 -B shadow_status.py PROFIL` geben. Eigenes Ausgabefenster,
   keine Vermischung mit dem Bedienterminal. Der Leser prüft **einmal**
   beim Start eine reguläre Mischprofildatei bis 64 KiB und übersetzt
   das ST in STOP. Nur dieses Abbild gilt als Offline-Referenz. Keine
   automatische Nachladung. Datei = SHA-256 der exakten Bytes, Plan und
   ST = SHA-256 des kanonischen Scan-Dokuments mit Master, geordneter
   Stationsliste und unverändertem ST. Andere JSON-Formatierung kann
   deshalb nur den ersten Vergleich ändern.
3. Nur dem separat bestätigten Dienst das Schreibende mit der Nummer
   N ≥ 3 vererben (bei Python `pass_fds=(w,)`). Die Zusatzoption
   `--stand-fd N` genau einmal verwenden. Nicht benötigte Pipe-Enden
   beim Weiterreichen sofort schließen. Die Dienstbestätigung enthält
   jetzt zusätzlich `STAND-FD-N` hinter `DIENST`. Eine Bestätigung ohne
   diesen Zusatz passt nicht. Ein falsch eingerichteter Kanal wird vor
   der Arbeiterfreigabe abgewiesen. Alle bisherigen Voraussetzungen,
   Freigaben, Grenzen und die unabhängige Abschaltung bleiben Pflicht.

**Was der Stand zeigt.** Die Bedienung sendet nur in einer Abfrage ohne
Terminalbefehl und nur zwischen zwei Rechenrunden. Sie meldet höchstens
einmal pro beobachtetem Zählerstand: Lauf-ID, RAM-Stand, beide Prüfsummen,
Phase `NULL` (Nullprüfbetrieb), erledigte/geplante Scans, monotone
Startzeit des letzten fertigen Scans und Zeitpunkt der Momentaufnahme
in ns. Interne Kennung `SENTINEL-MISCHBLICK 1`. Keine E/A-Wörter, kein
Quelltext, keine Dialogcodes. Prüfsummen und IDs nur lokal und geschützt
verwenden. Der Leser erkennt keine absichtliche Fälschung.

- **Keine Vollständigkeitsgarantie:** Eine oder eine sehr kurze Folge
  von Runden kann ohne Zwischenstand enden. Nie ein Stand für die letzte
  Runde. Die Bedienung verwendet höchstens einen nichtblockierenden
  Schreibaufruf pro Meldung, kleiner als `PIPE_BUF`. Der Busarbeiter
  greift nicht auf die Pipe zu. Bei Rückstau, Kurzschreiben oder Verlust
  des Lesers endet nur dieser Kanal, kein Wiederöffnen. Das unterscheidet
  ihn vom obligatorischen Bedienterminal und Abschlussbericht.
- Der Leser verwirft bei geschlossenem Schreibende auch noch gepufferte
  Daten. Nur die jüngste vollständige Meldung ist verwendbar, **weniger
  als 300 ms seit Scanstart**, nicht seit Empfang. Rückläufige Zeit,
  unplausible Folgen oder geänderte Identität beenden die Auswertung.
  Bei einer Anzeigepause kann ein bereits ausgegebener Text stehen bleiben.
  Die CLI protokolliert Momentaufnahmen, **keinen aktuellen Betriebsmodus**.
  Beim Einbetten `Observer.current()` vor jeder Anzeige erneut abfragen;
  bei `None`, Fehler oder Fristablauf die Anzeige verwerfen.
- STOP und Fehler ziehen die Meldung zurück, sobald sie in der Bedienung
  erkannt werden. Die Bedienung kann noch in der Terminalabfrage sein
  (50 ms angefordert). Abfrage, letzte Zeit-/Zustandsprüfung, Übergabe
  und Anzeige sind nicht atomar. Eine bereits begonnene Ausgabe ist nicht
  widerrufbar. Ein passender Zwischenstand beweist weder laufenden Betrieb
  noch erfolgreichen Abschluss, physische Rückmeldung oder AUS.
- Exitcode **des Lesers**: 0 = mindestens eine passende Momentaufnahme,
  3 = Datei oder Plan/ST abweichend, 1 = keine bestätigte Ausgabe oder
  Fehler, 2 = Aufrufsyntax. **Unabhängig** davon immer den Dienst selbst,
  seine Sperre, den Abschlussbericht und seinen Exitcode prüfen. Auch ein
  abgebrochener Versuch kann zuvor einen passenden Stand geliefert haben.

### Zwischenstand mit der Originalrevision vergleichen

Zwei Kanaldateien können denselben ST-Export ergeben. Für die Frage
„Ist genau das vorgesehene Paket im RAM gemeldet?“ reicht der Vergleich
von Plan und ST dann nicht aus. Der lokale CLI-Leser kann stattdessen
die **gesamte Revisionsdatei** vergleichen. Beide Seiten müssen diese
Variante ausdrücklich wählen:

1. Die Leseseite der [anonymen Standpipe](#lokaler-standkanal-ohne-prozesswerte)
   als stdin an `python3 -B shadow_status.py --revision V2 SHA256 0001.sentinel-rev`
   geben. Sprache `V2`, `KOP` oder `FUP` und Originaldatei 0001 bis 0256
   passend wählen. `SHA256` durch den **vorher unabhängig festgehaltenen**
   Hash der Originaldatei ersetzen (64 kleine Hexzeichen). Nicht den Wert
   aus der Meldung oder der gerade zu prüfenden Datei übernehmen.
   Der Leser prüft einmalig die Datei bis 512 KiB, Paketart, Nummer,
   Projekt, Kanalzuordnung und bytegleichen kanonischen ST-Export. Keine
   Nachladung, Übernahme oder Ausführung des Programms.
2. Nur beim bereits separat freigegebenen
   [Dienst mit Revisionsbeleg](#dienstlauf-an-eine-paketrevision-binden)
   zusätzlich zu `--stand-fd N`, `--runden-pruefsumme` und
   `--revisionsbeleg SHA256` einmal `--stand-revision` wählen. Die
   Bestätigung enthält nach `STAND-FD-N` zusätzlich `STAND-REV`.
   Ohne diese Wahl bleibt die Pipe auch mit Revisionsbeleg auf Version 1.
   Die Engineering-API und `--local-engineering` bleiben beim Profilvergleich.

Die Meldung lautet in einer ASCII-Zeile mit abschließendem LF:

```text
SENTINEL-MISCHBLICK 2 REV LAUF RAM ARCHIVHASH ZIELHASH NULL SCANS RUNDEN START_NS SEND_NS
```

Der Archivhash ersetzt den bei diesen Paketen identischen zweiten
Zielwert: Profilbytes und kanonisches Scan-Dokument müssen für den Sender
denselben SHA-256 ergeben. Keine zusätzlichen E/A, Quelltexte oder
Befehle. Eine fremde oder wechselnde Meldungsversion beendet die Prüfung.
Es gelten dieselben Grenzen wie bei Version 1, insbesondere **unter 300 ms
seit Scanstart**, nie die letzte Runde und keine Anzeige nach erkanntem
Kanalende. Eine schnelle Folge kann ganz ohne sichtbare Meldung bleiben.

`Sollrevision V2 0001 abweichend · Plan und ST gleich` bedeutet:
Ziel gleich, Archiv verschieden. Die Nummer bezeichnet das **lokale Soll**.
Auch geänderte Leerzeichen zählen. Leser-Exit 3 bei Abweichung, 0 bei
Übereinstimmung, 1 bei Fehler oder ohne bestätigte Anzeige, 2 bei
Aufruffehler. Das ist kein Herkunfts-, Betriebs- oder AUS-Nachweis.
Den Abschlussbericht, beide Belegzeilen, die aufgehobene Sperre und
**Exit 0 des Dienstes** getrennt prüfen.

Offline-Nachweis mit Speicherbus und anonymen Pipes:
`python3 -B -m unittest -v tests.monitoring.test_revision_status`.

### Lokale Standansicht direkt mit dem Dienst koppeln

**Standardmäßig aus.** Nur für ein separat freigegebenes lokales
HTTP- und Bus-Setup mit eigenem Bedienterminal. Kein Aufruf zum
Ausprobieren am Gerät. Es gelten alle Voraussetzungen des
[begrenzten Vordergrunddienstes](#begrenzter-vordergrunddienst-für-mischprofile)
einschließlich unabhängiger Abschaltung. Auch Nullanforderungen sind
aktiver Busverkehr und können Ausgänge abschalten.

1. Zum freigegebenen Dienstaufruf von `dp_shadow.py` mit `--console`,
   `--service`, `--port` und `--rounds` **einmal** die Option
   `--local-engineering PROFIL` ergänzen. PROFIL ist der Pfad zur
   vertrauenswürdigen Mischprofil-Referenz (reguläre Datei, höchstens
   64 KiB). Nicht mit `--stand-fd` kombinieren. Kein weiterer Leser,
   kein separat zu startender Simulator und kein zweiter Master.
2. RAM-Stand wie bisher prüfen und übernehmen. Erst die Auswahl
   `nulllauf ID` startet die Leseansicht, **vor** der abschließenden
   Busbestätigung. Sie verwendet einen freien lokalen TCP-Port und
   liest die Referenz **einmal**. Der Dienst zeigt die Adresse
   `http://127.0.0.1:PORT/#dp-profile` sowie beide Referenzprüfsummen.
   Originaldatei und Plan/ST mit den beabsichtigten Ständen abgleichen.
   Eine Abweichung der Referenz verhindert den Versuch nicht automatisch:
   Der Dienst verwendet ausschließlich den ausgewählten RAM-Stand.
   Bei Unklarheit **nicht bestätigen**.
3. Die angezeigte Adresse im Browser **auf demselben Rechner** öffnen.
   In **Standvergleich → Profil öffnen** eine lokale Mischprofil-JSON
   (bis 64 KiB) wählen. Unter **ST-Text und Prüfsummen** stehen die
   beiden SHA-256-Werte der gewählten Kopie zum Vergleich mit dem
   Terminal. Die Dateiprüfsumme zählt alle Bytes. Für Plan und ST
   zählen Master, geordnete Stationen mit Typ und Originaltext inklusive
   Zeilenenden. Anders als beim Bearbeiten im normalen Editor wird CRLF
   hier nicht nach LF umgewandelt. Keine Ausführung oder ST-Prüfung.
   Änderungen der Datei auf dem Datenträger erfordern erneutes Öffnen.

   **Stand abfragen** sendet nur die Plan/ST-Prüfsumme. Passt sie zur
   Serverreferenz, kann die Anzeige auf einen Zwischenstand warten.
   Bei einer Abweichung gibt es keine Aussage über den Dienst.
   **Plan und ST** vergleicht den Dienst mit dem gewählten Profil,
   **Dateibytes** den Dienst mit der beim Start geladenen Serverreferenz,
   **nicht** mit der Browserdatei. Wie im
   [normalen Editor](#dienststand-im-mischprofil-editor-abfragen) gilt
   die Grenze von unter 300 ms einschließlich Anfrage. **Auswahl löschen**
   oder eine neue Dateiwahl entfernt die Kopie und beendet die Abfrage,
   auch bei Abbruch des Dateidialogs.
4. Nur nach eigener Startfreigabe den vollständigen Terminaldialog
   bestätigen. Hinter `DIENST` steht zusätzlich
   `ENGINEERING-PORT-DATEIKÜRZEL` mit der Portnummer und den ersten
   zwölf Hexzeichen der Referenz-Prüfsumme. Die alte Bestätigung reicht
   nicht. Das Zeitfenster der Browserabfrage beträgt 15 Sekunden; bei
   Bedarf ausdrücklich neu abfragen. **Abfrage beenden** und Schließen
   des Tabs stoppen den Versuch nicht. Während des Versuchs bleibt
   `stop` mit Enter am ursprünglichen Terminal maßgeblich.
5. Die Leseansicht endet mit dem Schreibende der Pipe, auch ohne Browser.
   Bei Abbruch oder Verbindungsverlust keine alte Anzeige verwerten.
   Abschlussbericht, Sperrzustand und Exit 0 des Dienstes separat prüfen.
   Keine automatischen Wiederholungen und keine automatische Entsperrung.

Die Leseansicht enthält **keinen Simulator**. Der lokale HTTP-Prozess
liefert nur die Standseite mit ihrem Stylesheet und zwei Skripten aus.
Als einzige API ist `POST /api/shadow-status` verfügbar. Keine
Betriebsbefehle, keine E/A-Daten und kein Upload der Profildatei.
Kein Fernzugriff, kein Proxy, keine Weiterleitung. Lokale Anwendungen
sind nicht authentifiziert.

**Prozessgrenzen:** Vertrauenswürdige Linux-Installation mit echtem
procfs, stabilen Deskriptoren und normaler Kindprozessverwaltung
(`SIGCHLD` auf Standard, kein anderer Aufsammler). Die Leseansicht
läuft in einer eigenen Sitzung ohne Bedienterminal. Sie bekommt nur das
Leseende der Standpipe; eine getrennte Leitung meldet einmalig Port und
Prüfsummen zurück. Der Dienst verlangt die Bereitschaft vor Ablauf
von fünf Sekunden. Eine fehlende Meldung, ein erkannter Leserausfall
vor Freigabe oder eine falsche Bestätigung verhindern das Öffnen
des Adapters. Prozessstart und Systemaufrufe selbst
haben keine harte Laufzeitgarantie. Letzte Kontrolle und Freigabe sind
nicht atomar. Nach der Freigabe wartet der Busarbeiter nie auf HTTP
oder Kindprozess. Bei voller Pipe kann die Anzeige vorzeitig enden.

Erst nach Adapterschluss wartet der Dienst vor dem Erfolgsbericht bis
zu zwei Sekunden auf das Ende der Ansicht. Bei Zeitüberschreitung wird
nur das eigene Anzeigekind beendet und sein Ende erneut geprüft. Ein
Fehler dabei, ein von null abweichender Exit oder eine notwendige
Zwangsbeendigung verhindert den Erfolgsbeleg; eine gesetzte Sperre
bleibt bestehen. Bei ungeklärtem Prozessende vor Ort prüfen.

**Ohne Netzwerk und Bus prüfen:**

```sh
python3 -B -m unittest -v tests.services.test_shadow_engineering tests.monitoring.test_shadow_status_api tests.monitoring.test_shadow_status tests.profibus.test_shadow_service
node --test --test-name-pattern='Standansicht:' tests/web/dp-profile.test.cjs
```

Die Tests verwenden Prozessdoppel, einen isolierten Kindprozess mit
HTTP-Doppel, anonyme Pipes, HTTP im Speicher und einen Speicherbus.
Kein echter Listener und kein Beleg für Gerätebetrieb oder Erreichbarkeit.
Native Testfälle benötigen die [lokale Bibliothek](RUST.md#bauen-und-prüfen).

### Passiver Standvergleich in der Engineering-API

Der Engineering-Simulator kann **anstelle** von `shadow_status.py` der
einzige Leser des [Standkanals](#lokaler-standkanal-ohne-prozesswerte)
sein. Standardmäßig gibt es keinen Zugriff. Keine Weiterleitung an
Live- oder HMI-Dienst. Die API vergleicht nur, sie überträgt kein
Projekt und kann den Nullversuch weder starten noch stoppen.

**Voraussetzungen für einen gesondert freigegebenen lokalen Aufbau:**

1. Vor dem Start eine feste, vertrauenswürdige Mischprofildatei als
   Offline-Referenz wählen. Das ist **nicht** das Simulatorprojekt
   `--project` und nicht die V1-Statusdatei `--hardware-status`.
2. Dem Engineering-Prozess das eigene, nichtblockierende Leseende der
   anonymen Linux-Pipe mit Nummer R ≥ 3 vererben (`pass_fds=(r,)`),
   **nicht** als stdin. Nur dort zusätzlich die Optionen
   `--bind 127.0.0.1 --local-shadow-status R PROFIL` jeweils einmal
   angeben. Das Schreibende gehört nur dem separat bestätigten Dienst.
   Keine parallele Auswertung durch den CLI-Leser. Die API öffnet
   keinen zusätzlichen Port und richtet keinen Schreiber ein.
3. Der Server prüft Pipe und Referenz vor dem HTTP-Start. Er lädt die
   Datei nur einmal und behält ihre Prüfsummen. Eine spätere Änderung
   am Dateipfad hat keine Wirkung. Bei Kanalende gibt es keine
   automatische Neubindung. Für einen neuen Versuch neue Pipe und
   neue, ausdrücklich gewählte Referenz verwenden.

**Anfrage:** `POST /api/shadow-status` ohne Parameter. Der Planhash
steht im JSON-Body, nicht in der URL. Nur lokale Gegenstelle und Bindung
`127.0.0.1`, genau ein lokaler Host mit Port und passender HTTP-Origin,
UTF-8 `application/json` mit eindeutiger Länge bis 128 Bytes. Der einzige
Schlüssel `plan_sha256` bindet die Abfrage an den kanonischen Plan samt
ST der **Offline-Referenz**, nicht an den unbekannten Stand im Dienst.
Beispiel für `examples/mischprofil.shadow.json`:

```json
{"plan_sha256":"e2e9c6338f4690b3e4f608103e91a7ea300dffb071bfcc9290e5f1dcd598706f"}
```

**Antwort 200**, beispielsweise mit künstlicher Lauf-ID:

```json
{"run":"0000000000000000","phase":"NULL","scans":2,"rounds":4,"age_ns":12000000,"same_file":false,"same_plan":true}
```

- `same_file` vergleicht die **ursprünglichen Dateibytes im Dienst**
  mit der beim Serverstart gelesenen Datei, **nicht** mit einer neuen
  Browser-Serialisierung. `same_plan` vergleicht Master, geordnete
  Stationen und unveränderten ST-Text. Im Beispiel ist die Darstellung
  verschieden, der Inhalt dieses Plans gleich.
- `run` kennzeichnet nur den Versuch. Kein RAM-Auswahlcode, keine
  Hashes, Pfade, E/A-Wörter, ST-Texte oder Startberechtigungen in der
  Antwort. `NULL` ist die Phase des Zwischenstands, kein RUN- oder
  AUS-Nachweis. `scans` ist immer kleiner als `rounds`.
- `age_ns` ist das Alter seit Scanstart bei der ersten Serverprüfung.
  Vor der ersten HTTP-Ausgabe prüft der Server **dieselbe** Meldung
  erneut, auch nach dem Headeraufbau. Kein Leser-Lock während der
  HTTP-Ausgabe. Für eine Anzeige mindestens die gesamte Anfragedauer
  und die seither vergangene Zeit dazurechnen; ab 300 ms, bei falscher
  Zuordnung, ungültiger Uhr oder ausgebliebener Antwort verwerfen.
- 400: ungültige Anfrage. 403: lokaler Zugriff nicht bestätigt.
  404: nicht eingeschaltet oder falscher Pfad. 409: der angefragte
  Entwurf passt nicht zur **Offline-Referenz**; keine Auskunft über
  den Dienst. 503: kein bestätigter Zwischenstand, etwa bei belegtem
  Leser, Datenwechsel während der Antwort, Zeitablauf oder Pipe-Ende.
  Bei Fehlern keine frühere Übereinstimmung weiter anzeigen.

**Grenzen:** Nur auf einem vertrauenswürdigen lokalen System verwenden.
Host, Origin und bekannter Planhash sind keine Benutzeranmeldung.
Lokale Programme können Anfragen nachbilden und Planvermutungen prüfen.
Keine Portweiterleitung oder Freigabe über einen Proxy. Zwischen dem
Lesen von `stop` im Dienst und dem Schließen des Schreibendes kann noch
eine Momentaufnahme eintreffen. Auch die letzte Prüfung und der Beginn
der HTTP-Ausgabe sind nicht atomar. Ein Simulator-STOP ist kein STOP
des getrennten Dienstes. Dessen Abschluss und Sperre separat prüfen.

**Offline prüfen** ohne Listener oder Geräte:

```sh
python3 -B -m unittest -v tests.monitoring.test_shadow_status_api tests.monitoring.test_shadow_status tests.profibus.test_shadow_service
```

`tests/monitoring/test_shadow_status_api.py` verwendet anonyme Pipes, Speicherbus und
HTTP-Handler mit Bytepuffern. Der optionale native Paketfall benötigt
die lokal gebaute Bibliothek. Kein Nachweis einer realen HTTP-Verbindung.

### Revisionsstand in der Engineering-API

Soll eine andere Kanaldatei trotz identischem ST-Ziel auffallen, kann
der Engineering-Simulator **statt des Profilvergleichs** die
[Standpipe V2](#zwischenstand-mit-der-originalrevision-vergleichen)
lesen. Die API vergleicht nur. Die Abfrage im
[Paketvergleich](#revisionsstand-im-paketvergleich-abfragen) verwendet
diesen Modus, die über `--local-engineering` gekoppelte Ansicht nicht.

1. Nur für einen gesondert freigegebenen lokalen Aufbau: dieselbe
   [Prozess- und Pipe-Trennung](#passiver-standvergleich-in-der-engineering-api)
   wie beim Profilvergleich einhalten. Dienst separat mit
   `--stand-revision` und allen dafür nötigen Bestätigungen. Als
   einzigen Leser `server.py` mit den Zusatzoptionen
   `--bind 127.0.0.1 --local-shadow-revision R SPRACHE SHA256 ORIGINAL`
   wählen. Nicht mit `--local-shadow-status` kombinieren.
2. R ist das eigene nichtblockierende Leseende ab 3. Sprache ausdrücklich
   `V2`, `KOP` oder `FUP`. Als SHA256 den **vorher unabhängig notierten**
   Archivhash und als ORIGINAL die zugehörige Datei
   `0001.sentinel-rev` bis `0256.sentinel-rev` angeben. Der Leser prüft
   Archiv und kanonischen Export einmal vor dem Serverstart. Er lädt
   keine spätere Änderung nach. Hashes und Pfade lokal schützen, auch
   in Startargumenten und Protokollen.
3. Nur `POST /api/shadow-revision` ohne URL-Parameter mit den gleichen
   lokalen Host-, Origin- und JSON-Regeln wie beim Profilvergleich,
   hier höchstens **224 Bytes**. Genau zwei SHA-256-Werte mit je 64
   kleinen Hexzeichen im UTF-8-JSON senden: `revision_sha256` für das
   erwartete Originalarchiv und `plan_sha256` für dessen kanonischen
   ST-Export mit geordnetem Busplan. Keine Dateien oder Pfade senden.
   Weicht ein Wert von der **lokalen Referenz** ab, folgt 409 ohne
   Auslesen der Pipe. Der jeweils andere API-Pfad liefert 404.

**Antwort 200**, Beispiel für einen abweichenden Dienststand:

```json
{"run":"0000000000000000","phase":"NULL","scans":1,"rounds":2,"age_ns":12000000,"same_revision":false,"same_plan":true}
```

Der Dienst meldet dasselbe Ziel, aber **nicht dieselbe Revision**.
`same_revision` ersetzt `same_file`. Die Antwort enthält weder Hashes
noch Prozesswerte, Quelltext oder RAM-Auswahlcode. Kein automatischer
Wechsel zum Profilvergleich: Falsche Pipe-Version oder widersprüchliche
Folge beendet die Auswertung; 503 statt eines alten Vergleichs.

Bei beiden Varianten bereitet der Server die kleine Erfolgsantwort samt
Headern und Schreibfunktion vor. Erst danach prüft er dieselbe frische
Meldung erneut und übergibt die Antwort in einem Schreibaufruf. Auch
so bleiben Prüfung und Ausgabe **nicht atomar**. Vor dem Schließen des
Schreibendes kann trotz STOP im Dienst noch ein passender Stand sichtbar
sein. Nach erkanntem Pipe-Ende gibt es keinen neuen positiven Vergleich.
Ab 300 ms seit Scanstart verwerfen, einschließlich Abruf- und Anzeigezeit.
Kein Herkunfts- oder Betriebsnachweis. Abschluss, Sperre und Dienstexit 0
getrennt prüfen.

Offline-Nachweis: `python3 -B -m unittest -v tests.monitoring.test_shadow_status_api`
prüft beide Varianten mit anonymen Pipes, kontrollierter Uhr, Speicherbus
und HTTP im Speicher, **ohne Listener**.

### Revisionsstand im Paketvergleich abfragen

Ein Zwischenstand ist kein abgeschlossener Lauf. Für die Abfrage wird
**kein** kopierter Verlauf benötigt. Voraussetzung ist die ausdrücklich
freigegebene lokale [Revisions-API](#revisionsstand-in-der-engineering-api),
nicht die Profil-API und nicht die gekoppelte Leseansicht.

1. Im lokalen Engineering unter **ET 200L · Mischprofil** den Busplan
   einstellen. In der Kanalzuordnung das Originalprojekt (V2, KOP V3
   oder FUP V4) und seine Kanaldatei öffnen. Bei V2 **Übersetzung
   vorprüfen**: Dieser gesonderte Schritt sendet beide Texte an den
   Simulatorserver. Bei KOP/FUP stattdessen **ST-Export wählen** und
   die zugehörige `mischprofil.shadow.json` öffnen. Das direkte ST im
   Mischprofil-Editor ist nicht das Vergleichsziel.
2. Unter **Paketvergleich · Originalrevision** die unveränderte
   `NNNN.sentinel-rev` (0001–0256, höchstens 512 KiB) wählen und den
   **zuvor getrennt notierten** SHA-256-Sollwert des Archivs einfügen
   (64 kleine Hexziffern). Die Datei und der Sollwert werden auch für
   den [historischen Vergleich](#revisionslauf-im-engineering-anzeigen)
   verwendet. Eine Änderung verwirft angezeigte Ergebnisse.
3. **Revisionsstand abfragen** anklicken. Der Browser prüft mit WebCrypto
   Sollwert, Paketart, Nummer, interne Prüfsummen, Projekt und Kanaldatei
   sowie den bytegleichen kanonischen ST-Export mit dem geordneten
   Stationsplan (höchstens drei Stationen). Erst dann gehen **nur**
   Archiv- und Zielhash an `/api/shadow-revision`. Es gibt keinen
   Ausweichversuch über `/api/shadow-status`. Ist die lokale Serverreferenz
   eine andere, gibt es keine Auskunft über den Dienst.
4. **Revision abweichend** bei **Plan und ST: gleich** heißt: Trotz
   gleichem Ziel meldet der Dienst nicht exakt das erwartete Archiv.
   Die Nummer in der Anzeige bezeichnet die **Sollrevision**. Lauf-ID
   und Scanzähler gehören nur zu diesem Zwischenstand. Weder ein
   Vergleich noch seine Beendigung wirkt auf den Dienst.
5. **Abfrage beenden** entfernt den Stand, nicht die historischen
   Spuren. **Revisionsfelder leeren** und **Verlauf leeren** entfernen
   auch die gemeinsame Revisionsauswahl. Keine automatische Übernahme.

Die Abfrage dauert höchstens 15 Sekunden Browserzeit. Frühestens 100 ms
nach einer Antwort folgt die nächste Anfrage. Ab 300 ms seit Scanstart
einschließlich der gesamten Abrufzeit gilt eine Meldung nicht mehr. Die
Revisionsanzeige rundet die Restzeit auf ganze Millisekunden ab; unter
1 ms verwirft sie das Ergebnis. Dieselbe Runde verlängert die Frist nicht.
Zusätzlich zum Timer prüft der Browser vor dem nächsten Bild erneut.
Blockierte Tabs, Dialoge und verzögerte Bildschirmaktualisierungen können
alte Bildpunkte länger sichtbar lassen. Bei 503 wird nur **vor** der
ersten Meldung gewartet, danach die Anzeige zurückgezogen. STOP im Dienst
ist vor Schließen der Pipe nicht sicher erkennbar. Kein Betriebs- oder
AUS-Nachweis. Abschluss, Sperre und Dienstexit 0 separat prüfen.

Offline prüfen: `node --test --test-name-pattern=Revisionsstand tests/web/engineering-ui.test.cjs`.

### Dienststand im Mischprofil-Editor abfragen

1. Im **lokalen** Engineering unter `http://127.0.0.1:PORT` oder
   `http://localhost:PORT` **ET 200L · Mischprofil** öffnen. Dafür
   muss die [Engineering-API](#passiver-standvergleich-in-der-engineering-api)
   mit eigener Referenzdatei und Pipe ausdrücklich eingerichtet sein.
   Ohne diese Option bleibt die Abfrage ohne Ergebnis.
2. **Profil öffnen** oder den direkten Mischprofil-Entwurf bearbeiten.
   Master, **Reihenfolge** der Stationen, Typen und ST-Text prüfen.
   Auch Kommentare und Zeilenenden zählen. Der Editor wandelt CRLF
   beim Öffnen in LF um. Die manuell eingegebenen Prüfbytes, die
   Symbolzuordnung und das Simulatorprogramm gehören nicht zum Vergleich.
3. Unter **Dienststand · Nur lesen** auf **Stand abfragen** klicken.
   Nur der SHA-256-Wert des kanonischen Plans einschließlich ST geht
   an den Engineering-Server. Passt er nicht zur Serverreferenz (409),
   ist **keine** Aussage zum Dienst möglich. Vor der ersten Meldung
   wartet die Anzeige bei 503 auf einen frischen Zwischenstand.
4. **Lauf** und Scan-Zähler kennzeichnen eine einzelne Momentaufnahme
   des Nullprüfbetriebs. **Plan und ST** vergleicht den Dienst mit dem
   bestätigten Entwurf. **Dateibytes** vergleicht die im Dienst geladene
   Originaldatei mit der **beim Serverstart gelesenen Referenz**, nicht
   mit dem Download aus dem Browser. Anders eingerücktes JSON kann also
   bei gleichem Plan und ST abweichende Dateibytes ergeben.
5. Mit **Abfrage beenden** nur den Vergleich schließen. Er endet
   spätestens nach 15 Sekunden Browserzeit. Kein automatischer Neustart,
   kein Projekttransfer, keine E/A-Werte und kein Befehl an den Dienst.
   Kurze Versuche können ganz ohne sichtbare Meldung bleiben.

Der Browser fragt frühestens 100 ms nach der letzten Antwort erneut an.
Er addiert zum gemeldeten Alter die gesamte Zeit seit Anfragebeginn
(einschließlich JSON-Prüfung und Darstellung), gemessen mit monotoner
Uhr und Wanduhr. Ab 300 ms gilt der Stand nicht mehr. Dieselbe Runde
verlängert die Frist nicht. Bei ungültiger Antwort, Zeitfehler, neuem
Lauf, Entwurfsänderung, verborgenem Tab oder Fehler nach der ersten
Meldung wird das Ergebnis verworfen. Auch die Bestätigungsdialoge des
Mischprofil-Entwurfs beenden die Abfrage.

**Kein Betriebsnachweis:** Das Schließen der Pipe kann erst bei der
nächsten Serverprüfung auffallen. Bereits übergebene Antworten lassen
sich nicht zurückrufen. Bei blockiertem Browser können Timer und
Neuzeichnen verspätet sein. Die Anzeige beweist weder einen aktuellen
Betriebszustand noch einen erfolgreichen Abschluss oder sicheres AUS.
Für den Abschluss Bericht, Sperrzustand und Prozessende separat prüfen.

Offline-Tests der Oberfläche mit Node 22 ohne Listener:
`node --test --test-name-pattern='Dienstabfrage:' tests/web/dp-profile.test.cjs`.

### Kopierten Dienststand lokal vergleichen

Ohne Bus und ohne Dienst ausprobieren:

1. Im Simulator unter **ET 200L · Mischprofil** den
   [Beispielplan](../examples/mischprofil.shadow.json) öffnen.
2. Die vollständige Zeile der [synthetischen Dienstkopie](../examples/mischprofil.dienststand.txt)
   in **Vergleichszeile aus dem Terminal** einfügen und **Entwurf lokal
   vergleichen** wählen. Erwartet: „damals 3/5 Scans“, Plan und ST gleich,
   Download abweichend (anderes JSON-Layout).
3. Master von 0 auf 9 ändern. Das Ergebnis verschwindet. Erneut vergleichen:
   Plan und ST jetzt abweichend. Der Vergleich nutzt nur lokales WebCrypto.

Für eine vorhandene `stand`-Kopie die ganze Zeile von „Momentaufnahme“
bis „keine AUS-Bestätigung“ verwenden. Nur die Phase „Nullprüfbetrieb“
mit damals frischem Scanstart zählt. Keine Vor- oder Abschlussrunde,
keine überholte Meldung. Die Kopie ist **kein Online-Status und kein
Abschlussnachweis**, auch nicht bei gleicher Scan- und Rundenzahl.
Die Hashes betreffen nur Datei und Plan mit ST, nicht die Herkunft,
Zeitangaben oder Laufkennung. Ein Abbruch nach der Kopie ist möglich.
Die abschließende Vergleichszeile und der Signalverlauf bleiben getrennt.

### Ereignisse des bestätigten Versuchs

Nach Verlassen des Buskontexts erscheint ein **Prüfprotokoll**:
nach erfolgreichem Buslauf auf der Standardausgabe, bei Fehlern auf
der Fehlerausgabe. Bei einem späten Fehler kann dasselbe Protokoll dort
um den Fehler ergänzt erneut erscheinen. Es enthält eine neue Lauf-ID, den vollständigen Dateihash
und bei der Konsole auch die RAM-Stand-ID. Plananzeige und abgelehnte
Bestätigungen erzeugen kein Laufprotokoll.

Die Folge der Einträge zählt, nicht die Wanduhr. Die UTC-Zeiten in
Millisekunden sind lokale Beobachtungszeiten, keine Zeitstempel der
Stationen. Bei Uhrausfall erscheint „UTC unbekannt“. Zeitgrenzen und
Scanabstände verwenden weiterhin ausschließlich die monotone Uhr.

Beispiel: „Rechenrunde 1 · S2: Data_Exchange fehlt …“ und danach
„Abschlussfehler · … S1: Data_Exchange fehlt …“ bedeuten **zwei**
Störungen. Die Abschlussmeldung ersetzt nicht die erste Ursache.
Beantwortete Abschlussrunden beziehen sich ausschließlich auf Stationen
mit passender Bereitschaftsdiagnose, nicht auf den gesamten Entwurf.
„Einschließlich Station ohne Lauffreigabe“ benennt die Station, deren
Diagnose nur noch für den Abschluss zählte. Die Meldung ist weder
eine nachträgliche Lauffreigabe noch ein Nachweis sicherer Ausgänge.
Bei Fehlern bis einschließlich Adapterschluss erscheint keine Messreihe;
die zuvor gezeigte Offline-Rechnung ist keine Busmessung. Bei Fehlern
während oder nach der Berichtsausgabe auch eine bereits sichtbare
Messreihe verwerfen. Vor Ort unabhängig abschalten und prüfen.

Das Protokoll liegt nur für diesen Aufruf im RAM (maximal 16 Einträge,
Überlauf wird angezeigt). Keine Hintergrunddatei, kein Online-Status,
keine Garantie einer Ausgabe bei Prozessabbruch oder Terminalverlust.
`tests/profibus/test_dp_shadow.py` und `tests/projects/test_profile_console.py` prüfen unter anderem
Doppelfehler, Teilbereitschaft und eine rückwärts springende Wanduhr.

### Entwurf mit abgeschlossenem Lauf vergleichen

Nur nach erfolgreichem Abschluss und vollständiger Rundenzahl gibt
`dp_shadow.py` standardmäßig als letzte Zeile aus:

```text
SENTINEL-MISCHLAUF 1 LAUF STAND RUNDEN DATEIHASH PLANHASH
```

1. Im Simulator unter **ET 200L · Mischprofil** den gewünschten Entwurf
   laden oder bearbeiten. Die gesamte Zeile aus dem Terminal unter
   **Entwurf mit Typabgleich, RAM-Stand oder Prüflauf vergleichen** einfügen. Nicht die
   Bestätigungszeile für den Start verwenden.
2. **Entwurf lokal vergleichen** wählen. Der Browser verwendet WebCrypto
   (sicherer Browserkontext erforderlich). Weder die Zeile noch der
   Entwurf werden dafür versendet. Kein Ersatz durch einen Serveraufruf.
3. **Plan und ST** vergleicht den strukturierten Inhalt einschließlich
   Stationsreihenfolge und vollständigem Programm. **Aktueller Download**
   vergleicht die Bytes, die der Editor jetzt exportieren würde, nicht die
   ursprünglich importierte Datei. Eine eingerückte JSON-Datei kann also
   beim Plan gleich und beim Download abweichend sein. Der Editor wandelt
   CRLF im ST in LF um; dieser Unterschied zählt auch beim Plan.
   Änderungen entfernen das Ergebnis, ein neuer Vergleich ist nötig.

Lauf-ID (16 Hexziffern), RAM-Stand (32 Hexziffern, bei Dateiaufruf
`-`) und Rechenrunden (1–256) stammen aus der eingegebenen Zeile.
Die beiden SHA-256-Werte beziehen sich auf die Datei und auf kompaktes
UTF-8-JSON mit sortierten Objektschlüsseln wie in der RAM-Konsole.
Prüfbytes und Messwerte sind nicht enthalten. Die Zeile ist **nicht
authentifiziert**. Ein Gleichstand besagt nichts über den heutigen
Dienststand, die Anlage, die Aktualität des Laufs oder eine Freigabe.
Der Vergleich ersetzt weder die ST-Prüfung noch den Startdialog.

### Rundenprüfsumme für vollständige Kopien

Bei V1 kann eine passende Laufzeile unter falschen Runden stehen. Auch
eine erfolgreiche ST-Nachrechnung erkennt das nicht zuverlässig: Die
fremden Eingänge und Rechenwerte können zusammenpassen. Für eine
zusätzliche Kopierprüfung unterstützt `dp_shadow.py` die Option
`--runden-pruefsumme`. Sie ändert bei einem **separat freigegebenen**
Prüflauf nur das Belegformat. Ohne Port erfolgt weiterhin kein Buszugriff.
V1 bleibt für bestehende Werkzeuge die Voreinstellung.

```text
SENTINEL-MISCHLAUF 2 LAUF STAND RUNDEN DATEIHASH PLANHASH RUNDENHASH
```

**Offline ausprobieren:** Im Mischprofil-Editor **Beispiel laden** und
[die vollständige V2-Kopie](../examples/mischprofil.verlauf-v2.txt)
unter **Signalverlauf eines abgeschlossenen Prüflaufs** einfügen.
**Verlauf lokal auswerten** zeigt „Rundenprüfsumme V2 stimmt“. In der
Kopie `+90.000000` durch `+91.000000` ersetzen und nochmals auswerten.
Erwartet: „Rundenprüfsumme stimmt nicht“, keine Kurve. Die Laufzeile
allein genügt nur zum Vergleich von Datei und Plan, nicht der Runden.

```sh
python3 -B profile_replay.py --runden-pruefsumme examples/mischprofil.shadow.json examples/mischprofil.verlauf-v2.txt
```

Erwartet: fünf Runden, zehn Wörter, null Abweichungen. Bei der
**Nachrechnung** verlangt die Option V2 und lehnt V1 ab. Ohne Option
bleibt V1 lesbar. V2 wird **immer** geprüft, auch bei KOP und FUP.
Bei fehlender oder falscher V2-Summe: Exit 1 ohne Teilvergleich.
Die grafische Paketzeile wird wie bisher getrennt geprüft.

**Format:** SHA-256 als 64 kleine Hexziffern über UTF-8 der V2-Laufzeile
bis einschließlich PLANHASH, dann LF und alle Originalzeilen ab `#1` in
Reihenfolge, jeweils getrennt durch ein LF, kein abschließendes LF.
Die Kopie selbst darf LF oder CRLF und einen letzten Zeilenumbruch haben.
Die Ausgabe verwendet den einmal formatierten Bericht nach Adapterschluss.
Erst nach bestätigter Sperrfreigabe wird die Laufzeile geschrieben.

**Keine Echtheits- oder Abschlussbestätigung.** Wer Daten ändert, kann die
Summe neu bilden. Nur Kopien von Versuchen mit bestätigtem Prozessende
und Exit 0 verwenden. Selbst wenn nur der letzte Zeilenumbruch oder der
Flush fehlschlägt, kann eine rechnerisch passende Zeile sichtbar sein.
Bei Fehler nach Entfernen des Sperreintrags kann die Sperre bereits
fehlen. Vor Ort prüfen, nicht automatisch erneut starten.

Tests ohne Bus: `python3 -B -m unittest tests.monitoring.test_round_checksum tests.projects.test_profile_replay tests.projects.test_graph_replay`.

### Dienstlauf an eine Paketrevision binden

Zwei verschiedene Kanaldateien können denselben ST-Export ergeben. Die
normale Laufzeile unterscheidet diese Pakete nicht. Mit dem optionalen
**Revisionsbeleg** prüft der Dienst deshalb zusätzlich, welche konkrete
Archivdatei im RAM übernommen wurde. Das ist kein neuer Startweg.

**Vorbereitung ohne Bus:** Die Originaldatei `0001.sentinel-rev` bis
`0256.sentinel-rev` und ihren vorab geprüften SHA-256-Sollwert getrennt
aufbewahren. Gemeint sind alle Dateibytes einschließlich Verpackung und
Zeilenenden, nicht die Paket-, Export-, ST- oder Rundenprüfsumme. Ein
lokaler Abgleich ist z. B. mit `sha256sum 0001.sentinel-rev` möglich.
Den Sollwert bei der Auswertung nicht aus einer möglicherweise vertauschten
Kopie oder aus deren Beleg übernehmen.

**Nur bei separat freigegebenem aktivem Versuch:** Am
[begrenzten Vordergrunddienst](#begrenzter-vordergrunddienst-für-mischprofile)
zusätzlich `--runden-pruefsumme --revisionsbeleg SHA256` angeben.
`SHA256` steht für genau 64 kleine Hexziffern.

1. Je nach Sprache `v2-revision-pruefen PFAD`, `kop-revision-pruefen PFAD`
   oder `fup-revision-pruefen PFAD` verwenden. Nach vollständigem Abgleich
   einzeln übernehmen und mit `stand` prüfen. Paketordner und Einzelprofile
   genügen hier nicht.
2. Bei der Auswahl für den Nullversuch prüft der Dienst die Revisionsbytes
   im RAM gegen den Sollwert und zeigt Sprache, Nummer, Datei-, Projekt-
   und Kanalhash. Ein falscher Sollwert verhindert bereits den Startdialog.
   Der separate Bestätigungstext enthält zusätzlich
   `REV-NNNN-HASHANFANG` (erste zwölf Zeichen). Die Prüfung selbst
   verwendet alle 64 Zeichen. Kein automatischer Start oder Wiederanlauf.
3. Der Dienst prüft nach Bestätigung und beim Abschluss erneut die
   RAM-Bindung einschließlich Ziel und Scanplan. Er öffnet die Datei
   dafür nicht noch einmal. Es gibt keine zusätzlichen Telegramme.
   Zwischenstände und der passive Lesekanal bleiben unverändert.
4. **Nur bei bestätigtem Dienstende mit Exit 0** die vollständigen Zeilen
   ab `#1` bis einschließlich der letzten Laufzeile privat als UTF-8
   aufbewahren. Die vorletzte Zeile ist neu. Nicht die frühere Paketzeile
   aus `stand` einsetzen. Beide Belegzeilen werden zusammen erst nach
   bestätigter Sperrfreigabe ausgegeben. Ein später STOP während des
   Berichts kann bereits sichtbare Runden nicht zurücknehmen, verhindert
   aber die Belege. Ein Ausgabefehler danach kann trotz fehlender Sperre
   eine lesbare Teilkopie hinterlassen. Vor Ort prüfen, nicht wiederholen.

**Offline nachrechnen**, hier für V2, mit demselben vorher festgehaltenen
Sollwert und der ursprünglichen Revisionsdatei:

```sh
python3 -B profile_replay.py --revision V2 SHA256 0001.sentinel-rev verlauf.txt
```

Statt `V2` sind `KOP` oder `FUP` möglich. Der Leser prüft Archivformat,
Quelldateien, Zuordnung, exakten Export und beide Belegzeilen. Er rechnet
**das Ziel-ST** aus dem Paket für alle kopierten Runden nach, nicht erneut
den grafischen Stromfluss. Er bestätigt das übernommene Abbild pro Scan
und abschließend STOP mit letztem Eingang und Nullausgängen. Kein Restore,
kein Dienst, kein Gerätezugriff. Exit 0: Rechenwerte stimmen. Exit 1:
Prüfung fehlgeschlagen. Exit 2: Aufruf prüfen. Exit 3: ST-Abweichung.
Mit [zusätzlichem Rückmeldevergleich](#rückmeldeeingang-mit-der-nullvorgabe-vergleichen)
bleibt Exit 4 für einen aktiven Rückmeldeeingang möglich. Exit 3 geht vor.

```text
#1 ...
...
SENTINEL-REVISIONSLAUF 1 SPRACHE NNNN REVISIONHASH PROJEKTHASH KANALHASH BINDUNG
SENTINEL-MISCHLAUF 2 LAUF RAM RUNDEN DATEIHASH PLANHASH RUNDENHASH
```

`BINDUNG` ist SHA-256 über die erste Belegzeile bis einschließlich
`KANALHASH`, genau ein LF und die vollständige zweite Belegzeile ohne
abschließendes LF (ASCII). Diese enthält RAM-ID, Lauf-ID und
[Rundenprüfsumme](#rundenprüfsumme-für-vollständige-kopien). Beide
Zielhashes müssen zum exakten Paketexport passen. Die vollständige Kopie
ist auf 64 KiB begrenzt. Dieselbe Kopie lässt sich auch
[im Engineering anzeigen](#revisionslauf-im-engineering-anzeigen).

Ein Treffer zeigt Konsistenz mit dem vorgegebenen Sollwert, nicht Herkunft,
Authentizität, tatsächlich gesendete Telegramme oder physische Wirkung.
Die Prüfsummen sind nicht signiert. Änderungen mit neu berechneten Summen
sind möglich. Ohne die Option gilt das bisherige Ausgabeformat.

Offline-Test mit synthetischen Stationen und temporären Archiven:
`python3 -B -m unittest tests.projects.test_revision_run`.

### Signalfolgen direkt aus der Originalrevision nachrechnen

Für einen [revisionsgebundenen Dienstlauf](#dienstlauf-an-eine-paketrevision-binden)
mit KOP oder FUP kann die Nachrechnung **zusätzlich zum Ziel-ST die
Originalgrafik** ausführen. Dafür ist kein entpackter Paketordner nötig.
Die Konsole liest die Revision einmal, stellt keine Dateien wieder her
und startet keinen Dienst. Kein Buszugriff und keine Freigabe.

1. Nur die vollständige, privat gespeicherte Kopie von `#1` bis zur
   letzten Laufzeile eines bestätigten Dienstendes mit Exit 0 verwenden.
   Am Ende müssen direkt hintereinander `SENTINEL-REVISIONSLAUF 1` und
   `SENTINEL-MISCHLAUF 2` stehen. Keine zusätzliche Paketzeile aus
   `stand` einfügen. Die [Ordnerbeispiele](#signalfolgen-eines-grafikpakets-nachrechnen)
   haben andere Belege und sind **kein Ersatz**.
2. Die unveränderte Originaldatei unter ihrem richtigen Namen
   (`0001.sentinel-rev` bis `0256.sentinel-rev`) bereithalten. Für
   `SOLLSHA` den **vorher getrennt festgehaltenen** SHA-256 der gesamten
   Revisionsdatei einsetzen, 64 kleine Hexziffern. Nicht aus dem Verlauf
   oder aus der jetzt vorliegenden Datei übernehmen.
3. Je nach Originalsprache **einen** der folgenden Aufrufe wählen,
   Nummer und Pfade anpassen:

```sh
python3 -B profile_replay.py --grafik-revision KOP "$SOLLSHA" 0001.sentinel-rev verlauf.txt
python3 -B profile_replay.py --grafik-revision FUP "$SOLLSHA" 0001.sentinel-rev verlauf.txt
```

Der Bericht nennt Revision, Projekt- und Kanalhash, RAM-ID der Kopie,
tatsächlich verwendete Kerne, relative Startzeiten und je Signal eine
Ziffer pro Runde. Für Ausgänge steht **Grafik/ST** für die neu berechnete
Folge und **Bericht** für die kopierte. Auch nicht belegte Ausgangsbits
gehen in den Wortvergleich ein. Die Zeile **STOP bestätigt** bezieht
sich auf die beiden privaten Rechenkerne, nicht auf den damaligen
Dienst oder die physische Anlage.

- Exit 0: alle Rechenwörter gleich. Exit 3: mindestens ein abweichendes
  Berichtswort, erste Abweichung mit Runde und Bitpositionen prüfen.
- Optional `--rueckmeldung S6.Q15 S7.I31` mit den **tatsächlich passenden**
  Zielkanälen verwenden. Exit 4 bei aktivem Eingang gegenüber der
  [Nullvorgabe](#rückmeldeeingang-mit-der-nullvorgabe-vergleichen).
  Exit 3 hat Vorrang. Keine Aussage über die reale Verdrahtung.
- Exit 1: Prüfung oder Ausgabe fehlgeschlagen, Bericht verwerfen.
  Exit 2: Aufruf prüfen. Kein Ausweichen auf eine andere Sprache,
  ST allein oder eine ungebundene Kopie.
- `--rust-scan` erlaubt die [automatische Kernwahl](RUST.md#historische-grafikpakete-nachrechnen).
  Kleine Pläne können in Python bleiben. Kein erneuter Versuch bei
  nativem Fehler. `--revision` bleibt der eigene Modus nur für das
  Paket-Ziel-ST, auch bei separater Timerprobe.

Die Prüfsummen belegen Zusammengehörigkeit, weder Echtheit noch den
damaligen Prozessabschluss. Offline-Beispiele mit synthetischen
Belegpaaren, darunter KOP `010100` und FUP `011010` für Lampe:
`python3 -B -m unittest tests.projects.test_graph_revision_replay`.

### Revisionslauf im Engineering anzeigen

**Nur nach gesondert bestätigtem Dienstende mit Exit 0.** Den Verlauf
vollständig lassen. Die einfache ST-Nachschau ist kein Revisionsvergleich.

1. Im Mischprofil den passenden Stationsplan einstellen. Unter der
   Kanalzuordnung **V2-Projekt öffnen**, **KOP V3 öffnen** oder
   **FUP V4 öffnen**, danach **Kanaldatei öffnen**. Die beiden
   Originaldateien verwenden: Schon geänderte Leerzeichen zählen.
2. Bei V2 **Übersetzung vorprüfen**. Diese Vorschau sendet Projekt und
   Kanaldatei an den Simulator. Bei KOP/FUP stattdessen **ST-Export wählen**
   und die zugehörige `mischprofil.shadow.json` auswählen. Der Vergleich
   verwendet dieses Ziel, nicht das direkte ST aus dem Mischprofil-Editor.
3. Unter **Paketvergleich · Originalrevision** mit
   **Originalrevision wählen** die unveränderte `NNNN.sentinel-rev`
   (0001–0256, höchstens 512 KiB) öffnen. Als Sollwert die **vor dem
   Versuch getrennt notierten** 64 kleinen Hexziffern einfügen. Nicht aus
   der vorliegenden Kopie ablesen oder aus der vorgelegten Datei ableiten.
4. Unter **Historische Signalspuren · Paketvergleich** ab `#1` alle
   Runden, direkt danach `SENTINEL-REVISIONSLAUF 1` und
   `SENTINEL-MISCHLAUF 2` einfügen. **Signalspuren lokal anzeigen** prüft
   mit WebCrypto die Originalrevision, ihre internen Prüfsummen, Sprache,
   Nummer, Projekt, Kanäle, ST-Ziel und die beiden zusammengehörigen Belege
   einschließlich Rundenprüfsumme. Für den eingefügten Text gelten 64 KiB
   UTF-8 **nach** Umbruchnormalisierung im Textfeld. Auch einzelne CR können
   dort zu LF werden. Für die Dateiprüfung mit der CLI nur LF oder CRLF verwenden.
5. Bei Übereinstimmung Eingang, Ausgang und Runde wählen. Bei Programmen
   ohne Eingangssymbol sind die Stationseingänge direkt wählbar.
   Eine optionale [Rückmeldung](#rückmeldeeingang-mit-der-nullvorgabe-vergleichen)
   vergleicht den gewählten Eingang mit der Nullvorgabe, nicht mit dem
   berechneten Ausgang. **Verlauf leeren** entfernt auch die Revisionsauswahl
   und den Sollwert. Bei externen Dateiänderungen erneut auswählen.

Die Prüfung der Kopie bleibt im Browser. Sie übernimmt nichts und zeigt
nur Berichtswerte. Sie übersetzt keine Grafik und rechnet keine Runden
nach. Dafür die [CLI mit Originalrevision](#dienstlauf-an-eine-paketrevision-binden)
verwenden. Bei Fehlern gibt es keinen automatischen Wechsel auf die
[ältere Grafikansicht](#historische-signalspuren-mit-quellsymbolen).

## Signalverlauf im Mischprofil

1. Im Mischprofil-Editor **Beispiel laden**. Den vollständigen Text aus
   [mischprofil.verlauf.txt](../examples/mischprofil.verlauf.txt) unter
   **Signalverlauf eines abgeschlossenen Prüflaufs** einfügen. Diese
   fünf Runden stammen aus einer künstlichen Eingangsfolge ohne Bus.
   Für einen eigenen Bericht genau die Zeilen von `#1` bis einschließlich
   `SENTINEL-MISCHLAUF` aus demselben abgeschlossenen Mischprofil-Prüflauf
   kopieren, ohne Zwischenüberschriften oder umgebende Terminalausgabe.
2. **Verlauf lokal auswerten** prüft mit WebCrypto die Vergleichszeile
   gegen Plan und ST des aktuellen Entwurfs. Wie beim Einzelvergleich
   ist ein sicherer Browserkontext nötig. Die Runden werden nicht an den
   Server gesendet. **Verlauf leeren** entfernt Eingabe und Anzeige,
   nicht die Zwischenablage oder die ursprüngliche Ausgabe.
3. Eingang **S7.I31**, berechneten Ausgang **S5.Q15** und jeweils die
   Rechenrunde auswählen. Im Beispiel ist die Eingangsfolge 0, 0, 1, 1, 0;
   die berechnete Folge ist 0, 0, 1, 0, 0. Bei +90 ms sind beide 1.
   Bei +150 ms bleibt der Eingang 1, aber S6.I0 ist inzwischen 0 und die
   UND-Verknüpfung ergibt 0. Startabstände Min/Mittel/Max: 40/50/60 ms.

Obere Spur: Eingang. Untere Spur: berechnetes Bit, **kein** gesendeter
Ausgang und keine Rückmeldung. Die Punkte liegen auf der relativen
Scan-Startzeit ab Runde 1. Stufen zwischen den Punkten dienen der
Darstellung, nicht als Messung der tatsächlichen Schaltzeit. Dicht
benachbarte oder gleichzeitige Punkte können sich überdecken. In diesem
Fall per Rundenauswahl die einzelnen Werte ablesen. Ein einzelner Scan
liefert keinen Abstand. Die Statistik misst weder Rechendauer noch Jitter
eines Echtzeitsystems.

Die Nachschau akzeptiert bis 64 KiB, 1 bis 256 lückenlos nummerierte
Runden in Planreihenfolge und die passenden Wortbreiten. Relative Zeiten
müssen bei 0 starten, monoton sein, unter 10 s bleiben und benachbarte
Starts weniger als 300 ms auseinanderliegen. Fehler ergeben keine
Teilkurve. Änderungen am Entwurf oder Text verwerfen die Anzeige.
Die V1-Vergleichszeile bindet **nicht die Messwerte**: Auch bei passendem
Plan können die Zeilen verändert oder aus einem anderen Lauf kopiert
worden sein. Der Browser führt den ST-Text nicht nochmals aus.

### Rückmeldung im Zeitdiagramm

Ist ein Rückmeldeeingang aktiv, obwohl der Prüfbetrieb nur Null vorgibt?
Dafür gibt es in **Verläufen mit geprüfter Rundenprüfsumme V2** eine
zusätzliche Auswahl. Die Zuordnung gilt nur für die aktuelle Anzeige.

1. Im Mischprofil-Editor **Beispiel laden**. Unter **Signalverlauf eines
   abgeschlossenen Prüflaufs** den vollständigen Inhalt von
   [mischprofil.rueckmeldung.txt](../examples/mischprofil.rueckmeldung.txt)
   einfügen und **Verlauf lokal auswerten** wählen.
2. **Berechneter Ausgang** auf **S5.Q15** stellen. Bei **Rückmeldeeingang
   für S5.Q15 (1 = aktiv)** ausdrücklich **S7.I30** auswählen. Das Beispiel
   ist synthetisch, die Zuordnung keine Empfehlung für reale Anlagen.
3. Die obere Spur zeigt jetzt den gewählten Rückmeldeeingang **01010**
   statt des bisherigen Eingangs. In der Mitte steht das Rechenbit aus
   dem Bericht **00100**, unten die feste Nullvorgabe **00000**.
   **Nächste Abweichung** springt von Runde 1 zu Runde 2 (+40 ms),
   dann zu Runde 4 (+150 ms) und wieder zu Runde 2. Maßgeblich ist
   der Eingangspegel **1**, nicht das Rechenbit. Runde 3 zählt deshalb
   trotz berechnetem EIN nicht als Abweichung.
4. **Kein Vergleich** stellt die beiden ursprünglichen Spuren wieder her.
   Ein Ausgangswechsel löscht die Paarung. Bei einem neuen Verlauf
   erneut auswählen. Gegenprobe mit
   [mischprofil.verlauf-v2.txt](../examples/mischprofil.verlauf-v2.txt)
   und denselben Kanälen: 0 von 5 Runden, kein Sprungknopf.

Auch im [Zeitdiagramm eines Grafikpakets](#historische-signalspuren-mit-quellsymbolen)
mit V2-Laufzeile möglich. Dort zuerst das **Ausgangssymbol** wählen.
Der Vergleich gilt für dessen Zieladresse. Zur Wahl stehen alle Eingänge
des Zielplans, auch ohne Quellsymbol. Bei V1 bleibt die bisherige
Zweispuransicht ohne Rückmeldevergleich.

Der Browser sendet dafür keine Daten und rechnet ST **nicht** nach.
Er prüft die Kanalbreite, nicht den Schreiber im ST oder die physische
Zuordnung. Für die Prüfung mit dem übersetzten Programm die
[lokale Nachrechnung](#rückmeldeeingang-mit-der-nullvorgabe-vergleichen)
nutzen. Die Nullvorgabe ist kein protokolliertes Sendetelegramm. Kein
Nachweis von Schaltzeiten, Verdrahtung, erfolgreichem Abschluss oder AUS.

### Historische Rechenwerte lokal nachrechnen

Mit dem separaten Python-Werkzeug lassen sich alle im Verlauf genannten
Ausgangswörter aus den protokollierten Eingängen neu berechnen. Es benötigt
keinen Webserver, Adapter oder installierten RAM-Stand. Beispiel ohne Bus:

```sh
python3 -B profile_replay.py examples/mischprofil.shadow.json examples/mischprofil.verlauf.txt
```

Erwartet: **5 Rechenrunden · 10 Ausgangswörter · 0 abweichend**. Für eigene
Prüfungen die Profildatei und den Textausschnitt wie oben als zwei lokale
UTF-8-Dateien (je höchstens 64 KiB) verwenden. Nur reguläre Dateien ohne
Symlink als Endpunkt auf einem vertrauenswürdigen Linux-Dateisystem mit
procfs. Betriebsdaten nicht ins Repository übernehmen.

Vor der ersten Nachrechnung prüft das Werkzeug alle Zeilen sowie den
Plan-Hash einschließlich ST. Eine anders formatierte JSON-Datei mit
gleichem Inhalt ist zulässig; der Datei-Hash wird getrennt verglichen.
Ein eigener Python-Profilkern verarbeitet dann jede Eingangsfolge in
Rundenreihenfolge und endet in STOP. Nur die Eingänge gehen in die
Rechnung ein. Der Vergleich zählt abweichende Wörter, nicht einzelne Bits.

Der Prüfkern muss unbenutzt im STOP beginnen: Eingang und Ausgang
überall 0, kein früherer Scan. Die Stationsfolge und der ST-Text des
Kerns müssen zum geprüften Profil passen. Für jede Zeile bestätigt das
Werkzeug **genau eine** Übernahme mit dem angegebenen relativen
Startzeitpunkt und allen Eingangs- und Ausgangswörtern. Zwei identische
Zeilen mit derselben Zeit, aber aufeinanderfolgenden Rundennummern,
verlangen zwei Scans. Bei reinen Eingangsstationen muss das intern
gehaltene Ausgangswort 0 bleiben.

Erst nach STOP wird der Vergleich ausgegeben. Der letzte Eingang muss
erhalten sein, alle Ausgänge müssen 0 sein, der Zähler muss stimmen und
die Scanzeit muss gelöscht sein. Das gilt auch für die
[V2-Rundenprüfsumme](#rundenprüfsumme-für-vollständige-kopien) und den
[Rückmeldevergleich](#rückmeldeeingang-mit-der-nullvorgabe-vergleichen).
STOP bezeichnet hier den privaten Rechenkern, nicht den Zustand der
Anlage. Die Prüfung ändert weder den historischen Bericht noch das
Profil. [Messwerte und Prüfbefehl](RUST.md#st-verläufe-ohne-revisionsbindung).

* Exit 0: Alle Wörter stimmen rechnerisch überein.
* Exit 1: Datei, Profil, Vergleichszeile, Verlauf oder Scan fehlerhaft;
  kein Teilbericht. Exit 2: falscher Aufruf.
* Exit 3: Abweichung. Für eine Gegenprobe in einer **Kopie** des Beispiels
  in Runde 3 bei S5 `berechnet=32768` durch `berechnet=1` ersetzen.
  Erwartet: ein abweichendes Wort, erste Abweichung S5, Q0 und Q15.
* Beim zusätzlichen Rückmeldevergleich bedeutet Exit 4 einen aktiven
  Eingang gegenüber der Nullvorgabe. Exit 3 hat Vorrang. Ein unbestätigter
  Scan oder STOP führt dagegen zu Exit 1 ohne Vergleichsbericht.

Offline: `python3 -B -m unittest tests.projects.test_profile_replay tests.monitoring.test_replay_feedback tests.monitoring.test_round_checksum`.

Eine passend geänderte Kombination aus Eingang und Ergebnis kann die
Nachrechnung bestehen. Geprüft wird die Konsistenz mit der heutigen
Python-Auswertung, nicht die Herkunft der Daten, ein tatsächlicher
Busbefehl oder die Stellung eines Kontakts.

### V2-Originalpaar an historischen Eingängen prüfen

Mit `--ea-probe` rechnest du ein eigenes [symbolisches ST-Programm](../README.md#v2-st-direkt-am-gemischten-ea-abbild-prüfen)
auf den Eingängen eines abgeschlossenen Nullversuchs nach. Das geht auch,
wenn damals **keine** [E/A-Probe im Dienst](#v2-originalpaar-im-nullversuch)
lief. Kein Buszugriff, keine Installation, keine Ausgangsfreigabe.

**Synthetisches Beispiel** im Projektordner:

```sh
python3 -B profile_replay.py \
  --ea-probe examples/zeitzaehler.json examples/zeitzaehler.kanaele.json \
  examples/mischprofil.shadow.json examples/zeitzaehler.verlauf-v2.txt
```

Der [Beispielverlauf](../examples/zeitzaehler.verlauf-v2.txt) enthält nur
die sieben Eingangsabbilder und Rechenwerte des [Ziel-ST](../examples/mischprofil.shadow.json)
samt Laufzeile. Alle 14 Zielwörter sind 0. Erst nach deren Bestätigung
und `ST-STOP bestätigt.` lädt der Leser das [V2-Original](../examples/zeitzaehler.json)
und dessen [Kanaldatei](../examples/zeitzaehler.kanaele.json). S7.I31
bleibt hoch, S5.I0 liefert die Zählimpulse, S6.I15 setzt den Zähler zurück.

| Start in ms | 0 | 250 | 500 | 750 | 1000 | 1250 | 1500 |
|---|---:|---:|---:|---:|---:|---:|---:|
| Zählimpuls | 1 | 0 | 1 | 0 | 1 | 0 | 1 |
| Reset | 0 | 0 | 0 | 0 | 0 | 0 | 1 |
| Neues Sollwort S5 (CTU, Q3) | 0 | 0 | 0 | 0 | 8 | 8 | 0 |
| Neues Sollwort S6 (TON, Q15) | 0 | 0 | 0 | 0 | 32768 | 32768 | 32768 |

Bei 1000 ms trifft die dritte steigende Flanke mit dem Ablauf des TON
zusammen. Bei 1500 ms hat Reset Vorrang vor der vierten Flanke. S7 hat
keine Ausgänge. Die neuen Sollwörter sind **keine** Abweichungen des
Ziel-ST, keine Busbefehle und keine Rückmeldungen. Beim abschließenden
`E/A-STOP` sind alle berechneten Ausgänge wieder null.

**Eigene Kopie prüfen:**

1. Erfolgreichen damaligen Abschluss einschließlich Adapterschluss,
   Sperrfreigabe und Exit 0 separat prüfen. Ab `#1 +` bis einschließlich
   `SENTINEL-MISCHLAUF 2` kopieren. Keine vorläufigen E/A-Zeilen einfügen.
   Für gewöhnliche Verläufe die bytegleiche ursprüngliche ST-Profildatei
   verwenden. Alle vier Dateien jeweils höchstens 64 KiB.
2. **Bei Revisionsbindung** beide Belegzeilen in Originalreihenfolge
   erhalten und statt der Profildatei das unveränderte Archiv verwenden.
   Ein entfernter Revisionsbeleg ist an der V2-Laufzeile allein nicht
   erkennbar. Sprache des Pakets (`V2`, `KOP` oder `FUP`), Archivname
   und vorab unabhängig festgehaltenen SHA-256 wie bei der
   [Timerprobe](#timer-mit-einer-paketrevision-nachrechnen) einsetzen.
   Beispiel mit privaten Pfaden:

   ```sh
   python3 -B profile_replay.py --revision KOP "$SOLLSHA" \
     --ea-probe original.json kanaele.json 0001.sentinel-rev verlauf.txt
   ```

   Vom Paket wird nur das Ziel-ST nachgerechnet, nicht die Grafik.
   Die Planreihenfolge, Typen und der Master des separaten Paars müssen
   passen. Die Rundenprüfsumme und ein Revisionsbeleg belegen weder
   eine frühere Verwendung dieses Paars noch die neuen Ergebnisse.
3. Beide angezeigten SHA-256-Werte des Paars und alle Signalwege mit den
   vorgesehenen Dateien vergleichen. Die Probe startet ohne RETAIN und
   übernimmt nur vollständige Eingänge und Startzeiten. Zwischenwerte
   sind unbekannt. Optional [`--rust-vergleich`](RUST.md#historische-ea-probe)
   ergänzen, nicht `--rust-scan`, `--rust-ea`, Timer-, Grafik- oder
   Rückmeldeoptionen.
4. Nur die vollständige Ausgabe mit E/A-STOP und Exit 0 verwenden.
   Bei ungültiger Kombination (Exit 2) oder Prüf- bzw. Ausgabefehler
   (Exit 1) den Bericht verwerfen. Fehlerprobe: im Beispiel nur die
   Kanaldatei gegen `examples/impulszeit.kanaele.json` tauschen.
   Der Projekt-Hash passt nicht, es gibt keinen Ergebnisbericht.

Offline-Test: `python3 -B -m unittest tests.monitoring.test_mapped_replay`.

### Einschaltverzögerung mit historischen Eingängen prüfen

**Wäre der Eingang lange genug eingeschaltet gewesen?** Die Offline-Probe
rechnet erst das ursprüngliche ST-Programm nach. Danach wertet sie mit
denselben Eingangsabtastungen und Startzeiten eine **andere**, ausdrücklich
zugeordnete TON-Schaltung aus. Sie benötigt weder einen Dienst noch einen
Adapter und sendet nichts.

Aus dem Projektverzeichnis:

```sh
python3 -B profile_replay.py \
  --ton examples/einschaltzeit.json examples/einschaltzeit.kanaele.json \
  examples/mischprofil.shadow.json examples/mischprofil.verlauf-v2.txt
```

[Projekt](../examples/einschaltzeit.json) und [Kanaldatei](../examples/einschaltzeit.kanaele.json)
ordnen dem logischen Eingang Start (S5.I0) das Bit S7.I31 zu. Lampe (S5.Q0)
liegt für die Rechnung auf S6.Q15. **Die historische Zuordnung des ST-Profils
ist eine andere.** Erst nach fünf geprüften Runden, zehn übereinstimmenden
ST-Wörtern und bestätigtem ST-STOP beginnt die neue Rechnung.

| Rundenstart | S7.I31 | T1.ET | T1.Q | Neues S6 Soll-QW |
| ---: | ---: | ---: | ---: | ---: |
| 0 ms | 0 | 0 ms | 0 | 0 |
| 40 ms | 0 | 0 ms | 0 | 0 |
| 90 ms | 1 | 0 ms | 0 | 0 |
| 150 ms | 1 | 60 ms | 1 | 32768 |
| 200 ms | 0 | 0 ms | 0 | 0 |

Der erste hohe Abtastwert bei +90 ms startet T1. Beim Scan bei +150 ms
sind genau 60 ms abgelaufen. Ein niedriger Pegel setzt den Timer zurück.
Zwischen zwei Scans ist der tatsächliche Verlauf unbekannt. Das Sollwort
ist weder ein Busbefehl noch ein Nachweis einer damaligen Timer-Ausführung.

**Eigene Probe:**

1. Ein symbolisches V2-Projekt mit genau einer TON-Instanz anlegen.
   Beispiel: `VAR T1 : TON; END_VAR T1(IN := Start, PT := T#60ms); Lampe := T1.Q;`
   Nur ein direkter Eingang und die anschließende direkte Zuweisung von
   `.Q` sind zulässig. Keine weiteren Deklarationen, Ausdrücke oder RETAIN.
   PT: 0 bis 86 400 000 ms, als ganzzahliges Zeitliteral in ms oder s.
2. In einer Kopie der Kanaldatei den SHA-256 der exakten Projektdatei
   eintragen (`sha256sum`), den geordneten Plan des ursprünglichen Versuchs
   und genau die beiden verwendeten Kanäle angeben. Richtung und Bitbreite
   beachten. S7 hat im Beispiel keine Ausgänge. Die Zuordnung gilt nur für
   diese Probe. Der zustandslose Mischprofil-Export akzeptiert keine Timer.
3. Nur eine vollständige [V2-Kopie mit Rundenprüfsumme](#historische-rechenwerte-lokal-nachrechnen)
   und die bytegleiche ursprüngliche ST-Profildatei verwenden. Voraussetzung:
   separat bestätigter Abschluss des damaligen Versuchs einschließlich
   Adapterschluss, Sperrfreigabe und Exit 0. Je Datei höchstens 64 KiB.
   Keine Revisions- oder Grafikpaketbelege entfernen. Bei Revisionsbindung
   stattdessen [`--revision` mit Originalarchiv](#timer-mit-einer-paketrevision-nachrechnen)
   verwenden. Kein Rückmeldevergleich oder Grafikordner mit Timerprobe.
4. Optional `--rust-vergleich` ergänzen. Das verlangt nach dem Python-Lauf
   einen [zweiten privaten Lauf mit Rust](RUST.md#ton-auf-historischen-eingängen).
   Kein Ersatzlauf bei fehlender Bibliothek oder Fehler. `--rust-scan`
   bleibt eine Option für Grafikpakete.
5. Nur die vollständige Ausgabe mit abschließendem TON-STOP und Exit 0
   verwenden. Alle Prüf- und Vergleichsfehler einschließlich einer
   ST-Abweichung führen hier zu Exit 1, Aufruffehler zu Exit 2.
   Fehlerprobe: statt der V2-Kopie `examples/mischprofil.verlauf.txt`
   angeben. Erwartet: Exit 1, keine TON-Zeilen. Betriebsdaten privat halten.

Offline-Test: `python3 -B -m unittest tests.monitoring.test_ton_replay`.

### Ausschaltverzögerung und Impuls mit historischen Eingängen prüfen

Mit `--tof` und `--tp` lässt sich dieselbe Eingangsfolge für zwei
unterschiedliche Zeitglieder auswerten. Es gelten die [Bedingungen der
TON-Probe](#einschaltverzögerung-mit-historischen-eingängen-prüfen):
eigene symbolische V2-Datei, genau ein direkt beschalteter Timer,
zugehörige Kanaldatei, vollständiger geprüfter V2-Verlauf und identischer
Stationsplan. **Genau einen Modus auswählen.** Der gewählte Typ muss
zur Deklaration im Programm passen. Das Werkzeug wandelt keine Timer um.

Beide Beispiele verwenden denselben synthetischen Verlauf mit sieben
Abtastungen. Aus dem Projektordner ohne Dienst oder Gerät ausführen:

```sh
python3 -B profile_replay.py \
  --tof examples/ausschaltzeit.json examples/ausschaltzeit.kanaele.json \
  examples/mischprofil.shadow.json examples/schrittkette.verlauf-v2.txt

python3 -B profile_replay.py \
  --tp examples/impulszeit.json examples/impulszeit.kanaele.json \
  examples/mischprofil.shadow.json examples/schrittkette.verlauf-v2.txt
```

Der Name der Verlaufsdatei bezeichnet nur das frühere Beispiel. Es wird
keine Schrittkette geladen. Zuerst müssen die 14 Ausgangswörter des
ursprünglichen ST-Profils übereinstimmen. Danach rechnet die gewählte
Probe mit S7.I31 als IN, PT = 60 ms und S6.Q15 als berechnetem Ausgang.
Bei Q = 1 steht deshalb im Bericht `S6 Soll-QW=32768`.

| Start in ms | IN | TOF: ET in ms | TOF: Q | TP: ET in ms | TP: Q |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 0 | 1 | 0 | 1 | 0 | 1 |
| 40,000001 | 0 | 0 | 1 | 40 | 1 |
| 90 | 0 | 49 | 1 | 0 | 0 |
| 150 | 0 | 60 | 0 | 0 | 0 |
| 200 | 0 | 60 | 0 | 0 | 0 |
| 250 | 1 | 0 | 1 | 0 | 1 |
| 300 | 0 | 0 | 1 | 50 | 1 |

- **TOF:** Die fallende Flanke startet den Nachlauf. Bei +90 ms sind
  seitdem 49,999999 ms vergangen, also erst 49 volle Millisekunden. Ein
  erneuter hoher Pegel beendet den Nachlauf. Bei PT = 0 folgt Q dem Eingang.
- **TP:** Die erste steigende Flanke startet den Impuls. Ein kurzer
  Eingangsimpuls genügt; weitere Flanken verlängern die Zeit nicht.
  Auch im ersten Scan, der den Ablauf feststellt, startet keine neue
  Flanke den Timer. Bei hohem Eingang bleibt ET dann auf PT, bis ein
  niedriger Pegel erfasst wird. Bei PT = 0 gibt es keinen Impuls.

Beide Rechnungen enden hier mit einem hohen letzten Rechenwert. Erst
der nachfolgende bestätigte STOP setzt jeweils ET und Q auf null.
Die Ausgabe ist **kein physischer Rückmeldenachweis**. Nur den vollständigen
Bericht mit Exit 0 verwenden. Optional je Aufruf `--rust-vergleich`
ergänzen; die separate [Rust-Gegenprobe](RUST.md#tof-und-tp-auf-historischen-eingängen)
muss dann ebenfalls gelingen. Fehlerprobe: im zweiten Aufruf nur `--tp`
durch `--tof` ersetzen. Erwartet: Exit 1 ohne Ergebniszeilen.

### Timer mit einer Paketrevision nachrechnen

Für einen [revisionsgebundenen Dienstlauf](#dienstlauf-an-eine-paketrevision-binden)
braucht die Timerprobe das **Originalarchiv** statt einer losen ST-Datei.
Die Rechnung ist auch möglich, wenn der damalige Dienst gar keinen Timer
mitgeführt hat.

Beispiel für KOP-Revision 0001 und eine separate TP-Schaltung mit 60 ms:
Im Projektordner `SOLLSHA` auf die **vor dem Versuch unabhängig festgehaltene**
SHA-256 der Revisionsdatei setzen (64 kleine Hexzeichen). Die vier Pfade
durch die privaten Dateien ersetzen. `timer.json` und `timer.kanäle.json`
sind das [Timerpaar](#ausschaltverzögerung-und-impuls-mit-historischen-eingängen-prüfen),
nicht Projekt und Kanaldatei des KOP-Pakets.

```sh
python3 -B profile_replay.py --revision KOP "$SOLLSHA" \
  --tp timer.json timer.kanäle.json 0001.sentinel-rev verlauf.txt
```

1. Paketart explizit wählen: `V2`, `KOP` oder `FUP`. Originalname
   `0001.sentinel-rev` bis `0256.sentinel-rev`, höchstens 512 KiB.
   Nicht den Hash aus der Belegzeile übernehmen oder aus dem vorgelegten
   Archiv neu gewinnen. Den erfolgreichen damaligen Abschluss einschließlich
   Adapterschluss, Sperrfreigabe und Exit 0 separat prüfen.
2. Verlauf ab `#1 +` einschließlich **beider** Schlusszeilen verwenden:
   zuerst `SENTINEL-REVISIONSLAUF 1`, dann `SENTINEL-MISCHLAUF 2`.
   Keine vorläufigen Timerzeilen mitkopieren. Verlauf und beide Timerdateien
   jeweils höchstens 64 KiB. Keine Belegzeile entfernen: An der letzten
   Zeile allein erkennt der gewöhnliche V2-Leser eine Entfernung nicht.
3. Der Leser prüft Archiv, Zuordnung, Export, Belegpaar und Rundenprüfsumme.
   Er rechnet nur das **Ziel-ST** des Pakets nach, nicht den Grafikplan.
   Erst nach Übereinstimmung aller Ausgangswörter und bestätigtem ST-STOP
   lädt er das Timerpaar. Master, Stationen, Typen und Reihenfolge müssen
   übereinstimmen. Genau eine Option `--ton`, `--tof` oder `--tp` wählen.
   Optional [`--rust-vergleich`](RUST.md#timer-mit-paketrevision-nachrechnen)
   ergänzen, nicht `--rust-scan`, Grafikordner oder `--rueckmeldung`.
4. Der Bericht trennt die Hashes von Archiv, Paketquellen, Ziel-ST und
   Verlauf von denen des neuen Timerpaars. Beispiel am Speicherbus:
   S3.I31 bei +0/+45 ms zuerst 1, dann 0. Der TP hält S2.Q15 in beiden
   Scans auf 1 (ET 0/45 ms, Sollwort 32768), danach STOP mit ET und Q null.
   Das ist **keine** Bestätigung des damaligen Timers oder eines Busbefehls.
   Der Revisionsbeleg bindet weder Timerdateien noch Timerwerte.
5. Nur den vollständigen Bericht mit Timer-STOP und Exit 0 verwenden.
   Eine geänderte Hexziffer im Sollwert, ein fehlender Beleg oder bereits
   eine ST-Abweichung führen zu Exit 1 ohne Timerbericht. Kein Rückfall
   auf einen ungebundenen Verlauf. Aufruffehler: Exit 2.

Offline-Test: `python3 -B -m unittest tests.monitoring.test_timer_revision`.

### Timer mit einzelnen Eingangsbildern prüfen

Wenn die nächsten Eingänge noch nicht vorliegen, nimmt
[`TimerCycle`](../sentinel/monitoring/timer_cycle.py) je Aufruf ein Bild
entgegen. Der private Kern behält seinen Timerzustand zwischen den Bildern.
Ein neues Projekt pro Aufruf würde die Zeit immer wieder bei null starten.
Der Speicheradapter hat **keinen Buszugang** und ist kein Dienst. Für eine
bestehende Aufzeichnung stattdessen [die Verlaufsprüfung](#einschaltverzögerung-mit-historischen-eingängen-prüfen)
verwenden: Nur diese prüft die ursprüngliche ST-Rechnung und den Laufbeleg.

Beispiel im Projektordner: S7.I31 wird dreimal hoch abgetastet. Der dritte
Scan liegt genau auf der Einschaltschwelle von 60 ms.

```sh
python3 -B - <<'PY'
from pathlib import Path
from sentinel.monitoring.timer_cycle import TimerCycle

projekt = Path("examples/einschaltzeit.json").read_bytes()
kanaele = Path("examples/einschaltzeit.kanaele.json").read_bytes()
stationen = [{"address": 5, "ident": 23}, {"address": 6, "ident": 23},
             {"address": 7, "ident": 21}]
with TimerCycle(projekt, kanaele, kind="TON", master=0, stations=stationen, rounds=3) as probe:
    for nr, zeit in enumerate((0, 59_999_999, 60_000_000), 1):
        bild = {5: bytes(2), 6: bytes(2), 7: bytes.fromhex("00000080")}
        probe.feed(bild, number=nr, now_ns=zeit)

for start, eingang, et, q, sollwort in probe.result():
    print(start, eingang, et, q, sollwort)
PY
```

Erwartet: Start in ns, IN, ET in ms, Q und berechnetes Sollwort für S6.
Die Zeilen zeigen die abgeschlossenen Rechenrunden **vor** dem STOP.

```text
0 1 0 0 0
59999999 1 59 0 0
60000000 1 60 1 32768
```

- Genau eine [direkt zugeordnete Strecke](#ausschaltverzögerung-und-impuls-mit-historischen-eingängen-prüfen)
  auswählen: `kind="TON"`, `"TOF"` oder `"TP"`. Master, Stationen,
  Reihenfolge und Typen müssen dem separat angegebenen Plan entsprechen.
  Jede Station benötigt die vollständige Eingangsantwort als `bytes` in
  Little-Endian-Reihenfolge, auch wenn der Timer ihr Signal nicht nutzt.
- Ein synchroner Aufrufer, 1 bis 256 Bilder, lückenlos ab Nummer 1.
  Startzeiten als ganze Nanosekunden von 0 bis 2⁶⁴−1, nicht rückläufig;
  gleiche Zeiten sind erlaubt. Abstand jeweils unter 300 ms, vom ersten
  bis zum letzten Start unter 10 s. Das sind Prüfungen der **gelieferten**
  Zeiten, kein eigener Takt oder Watchdog für ausbleibende Bilder.
- `feed` liefert keine Prozesswerte. Nach dem letzten Bild sofort STOP:
  letztes logisches Eingangsbild erhalten, Ausgänge null, Timer und
  Scanzeit zurückgesetzt. Erst nach regulärem Kontextende ist `result()`
  lesbar. Den Erfolg des Bildlieferanten noch **im** Kontext prüfen,
  Fehler nicht verschlucken. Bei Abbruch `probe.stop()` aufrufen.
  Für einen neuen Versuch eine neue Instanz erstellen.
- Fehlerprobe: den letzten Start auf `359_999_999` setzen. Der Abstand
  beträgt genau 300 ms. Erwartet: `Timer-Startabstand oder Gesamtdauer unzulässig.`,
  keine Ergebniszeilen. Auch ein erst nachgeholter STOP verwirft die Folge.
  Bei dauerhaftem Resetfehler ist selbst der private STOP nicht bestätigt.
- [Rust-Variante und Messung](RUST.md#zyklische-timer-einzelbilder).
  Offline-Tests: `python3 -B -m unittest tests.monitoring.test_timer_cycle`.

### Eingänge für eine getrennte SFC-Probe verwenden

Mit [`sfc_profile.py --verlauf ST-PROFIL VERLAUF`](SFC.md#historische-eingänge-mit-einer-schrittkette-erproben)
lassen sich dieselben Eingangsbytes und Rundenstarts für ein separat
zugeordnetes V5-Projekt verwenden. Hier sind V2-Rundenprüfsumme, exakte
ST-Profildatei, vollständige Übereinstimmung der nachgerechneten Wörter
und identischer geordneter Stationsplan Pflicht. Nur die neuen SFC-Werte
tragen das Präfix `SFC #`. Keine Übernahme und kein Beleg dafür, dass die
Kette auf der Anlage ausgeführt wurde.

Für einen [revisionsgebundenen Verlauf](#dienstlauf-an-eine-paketrevision-binden)
stattdessen [`--revision SPRACHE SHA256 ORIGINAL VERLAUF`](SFC.md#sfc-mit-einem-revisionsgebundenen-verlauf-prüfen)
verwenden. Der Leser prüft die genaue Paketrevision und entnimmt ihr das
Ziel-ST. Den zusätzlichen Beleg nicht entfernen.

Nur bei `--verlauf` optional mit `--diagramm ORDNER` eine [lokale Diagrammdatei](SFC.md#zeitdiagramm-der-sfc-probe)
anlegen. Sie enthält ST-Original und Prozessdaten. Die Speicherbestätigung
mit Datei-SHA-256 und Exit 0 der Probe sind zusätzlich zum erfolgreichen
Abschluss des ursprünglichen Mischprofilversuchs erforderlich. Der Browser
vergleicht die beiden Rechnungen, nicht den Ausgang mit einer Rückmeldung.

### Rückmeldeeingang mit der Nullvorgabe vergleichen

Im Mischprofil-Prüfbetrieb ist die Vorgabe für alle Ausgänge **Null**.
Das Programm kann trotzdem EIN berechnen. Für die historische Prüfung
genau einen beschriebenen Zielausgang und einen Eingang ausdrücklich
angeben. Der Eingang gilt bei **1 als aktiv**. Keine automatische
Zuordnung, keine Invertierung. Nur für diese Signalbedeutung verwenden.

Beispiel mit [synthetischer Rückmeldung](../examples/mischprofil.rueckmeldung.txt):
S5.Q15 ist der gewählte Ausgang, S7.I30 spielt den Kontakt. Das ST liest
dieses Eingangsbit nicht. Das Beispiel enthält absichtlich eine Abweichung:

```sh
python3 -B profile_replay.py --rueckmeldung S5.Q15 S7.I30 examples/mischprofil.shadow.json examples/mischprofil.rueckmeldung.txt
```

| Runde | 1 | 2 | 3 | 4 | 5 |
|---|---:|---:|---:|---:|---:|
| Rundenstart in ms | 0 | 40 | 90 | 150 | 200 |
| S5.Q15 Nullvorgabe | 0 | 0 | 0 | 0 | 0 |
| S5.Q15 nachgerechnet und protokolliert | 0 | 0 | 1 | 0 | 0 |
| S7.I30 Eingang laut Kopie | 0 | 1 | 0 | 1 | 0 |

Alle zehn Rechenwörter stimmen, aber der Eingang ist in **2 von 5**
Runden aktiv. Erste Abweichung: Runde 2, Rundenstart +40.000000 ms.
Erwarteter Exitcode **4**. Das berechnete EIN in Runde 3 zählt **nicht**
als Schaltbefehl. Gegenprobe: gleiches Programm, dasselbe berechnete EIN,
aber der ausgewählte Eingang bleibt immer 0 (Exitcode **0**):

```sh
python3 -B profile_replay.py --rueckmeldung S5.Q15 S7.I30 examples/mischprofil.shadow.json examples/mischprofil.verlauf-v2.txt
```

* Die Option verlangt einen [Verlauf mit Rundenprüfsumme V2](#rundenprüfsumme-für-vollständige-kopien).
  Die bisherigen Aufrufe ohne Rückmeldevergleich akzeptieren weiterhin V1.
  Bei einer eigenen Aufzeichnung nur den vollständigen Bericht eines
  bestätigten Prüflaufs verwenden. Dessen Abschluss und Exitcode 0 sind
  **getrennt** vom Ergebnis der Nachrechnung zu prüfen.
* Auch mit `--kop-paket` oder `--fup-paket` möglich: die
  [Paketzeile vor Runde 1](#signalfolgen-eines-grafikpakets-nachrechnen)
  mitkopieren und die Kanäle im **Zielprofil** angeben, nicht die
  Simulatoradressen. Der Eingang kann auch außerhalb der Grafik liegen.
  Liest das Zielprogramm das gewählte I-Bit, weist die Ausgabe darauf hin.
  Das ist kein Beleg für einen unabhängigen Kontakt.
* Exitcode **3** hat Vorrang vor 4: Mindestens ein protokolliertes
  Ausgangswort weicht von der Nachrechnung ab. Den Eingangsvergleich
  getrennt lesen. Bei 1 oder 2 keinen Bericht verwenden. Ein Ausgabefehler
  kann bereits sichtbaren Text hinterlassen. Fehlende Runden oder
  unzulässige Zeitabstände werden abgelehnt, nicht als 0 ergänzt.

Die Nullvorgabe folgt aus der Betriebsart, nicht aus einer Messung am Bus.
Verglichen werden einzelne Stichproben ohne Nachlaufzeit. Der Rundenstart
ist weder der Zeitpunkt des Kontaktwechsels noch eine gemeinsame Abtastzeit
aller Stationen. Eine 1 ist ein Prüfhinweis, keine Fehlerursache. Durchgehend
0 beweist weder korrekte Verdrahtung noch sicheres Abschalten. Keine
Live-Überwachung, keine Schaltfreigabe und kein Ersatz für die
Rückmeldeüberwachung des Prüfstands.

Offline-Tests: `python3 -B -m unittest tests.monitoring.test_replay_feedback tests.projects.test_profile_replay tests.projects.test_graph_replay tests.monitoring.test_round_checksum`.

### Signalfolgen eines Grafikpakets nachrechnen

Welche Eingänge des Kontakt- oder Funktionsplans waren in jeder Runde
gesetzt? Passt der protokollierte Rechenwert zur Spule oder zum OUT?
Die Grafik-Nachrechnung verwendet dafür das **vollständige Paket** und
eine zusätzliche Zeile aus der STOP-Konsole. Sie braucht weder einen
laufenden Dienst noch einen Adapter.

**Zwei künstliche Beispiele ohne Bus.** Erst die [KOP-Vorschau](#kontaktplan-als-mischprofil-prüfen)
bzw. [FUP-Vorschau](#funktionsplan-als-mischprofil-prüfen) prüfen und wie
dort beschrieben mit der angezeigten Prüfsumme in einen eigenen neuen
Ordner exportieren. Im jeweiligen Terminal ist `$ziel` der Ordner mit
dem gerade erzeugten `mischprofil.shadow.json`. Die gleichnamige Datei
aus `examples/` gehört **nicht** zu diesen Paketen. Falls die beiden
Quelldateien schon im Ordner liegen, deren Inhalt prüfen statt sie
zu überschreiben.

KOP mit [kontaktplan.verlauf.txt](../examples/kontaktplan.verlauf.txt):

```sh
test -n "$ziel" && test -f "$ziel/mischprofil.shadow.json" &&
cp -n examples/kontaktplan.json examples/kontaktplan.kanaele.json "$ziel/" &&
python3 -B profile_replay.py --kop-paket "$ziel" examples/kontaktplan.verlauf.txt
```

FUP in einem **separaten** Ordner mit [funktionsplan.verlauf.txt](../examples/funktionsplan.verlauf.txt):

```sh
test -n "$ziel" && test -f "$ziel/mischprofil.shadow.json" &&
cp -n examples/funktionsplan.json examples/funktionsplan.kanaele.json "$ziel/" &&
python3 -B profile_replay.py --fup-paket "$ziel" examples/funktionsplan.verlauf.txt
```

Beide Beispiele verwenden dieselben Eingänge bei 0, 40, 90, 150, 200
und 250 ms. Die IDs sind künstlich. Erwartet: je **6 Rechenrunden,
12 Ausgangswörter, 0 abweichend**. Jede Ziffer bezeichnet eine Runde,
von links nach rechts. Die Pfeile zeigen die Richtung der Zuordnung:

| Signal | KOP | FUP |
|---|---|---|
| S5.I0 ← S7.I31 | Start `011100` | Wahl `011100` |
| S5.I1 ← S5.I0 | Freigabe `011000` | Links `011000` |
| S5.I2 ← S7.I16 | Hand `000110` | Rechts `000110` |
| S5.I3 ← S6.I15 | Sperre `001000` | nicht belegt |
| Lampe S5.Q0 → S6.Q15 | `010100` | `011010` |

In Runde 3 unterbricht der Öffner **Sperre** den KOP-Pfad. FUP verwendet
dieses Bit nicht und wählt **Links**. In Runde 4 ist **Hand** aktiv,
während FUP weiterhin das jetzt ausgeschaltete **Links** auswählt.
In einer **Kopie** des KOP-Beispiels bei `#2` den Wert `berechnet=32768`
durch `berechnet=1` ersetzen. Ergebnis: Exit 3, ein abweichendes Wort
(S6, Q0 und Q15), Lampe `Grafik/ST 010100 · Bericht 000100`. Auch ein
falsches Bit ohne Quellsymbol zählt im Wortvergleich.

**Eigene Kopie:** Nur bei vollständig erfolgreichem Abschluss verwenden.
Die Datei für diesen CLI-Modus besteht aus:

1. Genau der `SENTINEL-GRAFIKPAKET`-Zeile aus [`stand`](#grafikpaket-in-der-stop-konsole)
   nach der Übernahme, vor dem Versuch. Kein Zielvergleich und kein V2-Beleg.
2. Direkt darunter den Zeilen `#1` bis zur letzten Rechenrunde und der
   abschließenden Zeile `SENTINEL-MISCHLAUF`. Keine Überschriften,
   Leerzeilen oder weiteren Meldungen. Die Grafikansicht im Browser
   verwendet dieselbe Kopie, die einfache ST-Nachschau nur den Teil ab `#1`.

Je Datei höchstens 64 KiB, UTF-8, Verlauf mit LF oder CRLF. Nur reguläre
Dateien in einem vertrauenswürdigen, unveränderten Ordner verwenden;
die Lesevorgänge sind kein atomarer Schnappschuss. Betriebsdaten nicht
ins Repository übernehmen. Paketzeile, Sprache, RAM-ID und alle drei
Dateien müssen zueinander passen. Beide Zielhashes des Laufbelegs müssen
zum bytegleichen, neu übersetzten ST-Export gehören. Bei Abweichung
oder ungültiger Runde: Exit 1 ohne Teilvergleich. Ein Dateiaufruf mit
`-` statt RAM-ID genügt nicht.

Zwei private Kerne rechnen die protokollierten Runden, nicht hypothetische
Zwischenwerte. Das Grafikprogramm erhält nur zugeordnete Eingänge,
der ST-Kern die vollständigen Stationswörter. Beide Ergebnisse müssen
auch mit den unabhängigen Solltabellen für diese Belegungen übereinstimmen.
Erst danach werden die berichteten Rechenwörter verglichen. Beide Kerne
enden in STOP. Die Nachrechnung ersetzt nicht die Prüfung aller Masken
vor Übernahme. Optional nach [lokalem Rust-Bau](RUST.md#bauen-und-prüfen)
`--rust-scan` ergänzen. Die Ausgabe nennt für Grafik und Ziel getrennt
den tatsächlich gewählten Kern.

**Grenze:** Die Grafikpaketzeile und die V1-Laufzeile binden keine
Messwerte. V2 ergänzt eine [Kopierprüfung](#rundenprüfsumme-für-vollständige-kopien).
Gleiche Dateihashes und RAM-IDs bestätigen weder die Herkunft der Kopie noch
einen aktuellen RAM-Stand. Eine Folge von Rechenwerten ist weder ein
gesendetes Ausgangsbild noch eine physische Rückmeldung.

### Historische Signalspuren mit Quellsymbolen

Die Grafikansicht zeigt die **kopierten** Eingänge und berechneten
Ausgangsbits. Sie verwendet kein direktes ST aus dem Editor. Zum
Nachrechnen stattdessen [die CLI](#signalfolgen-eines-grafikpakets-nachrechnen)
verwenden.

1. Für ein Beispiel ohne Bus zunächst das KOP- oder FUP-Paket wie
   [oben beschrieben](#signalfolgen-eines-grafikpakets-nachrechnen)
   lokal erzeugen. Unter **ET 200L · Mischprofil** mit **Beispiel laden**
   den passenden Stationsplan wählen (Master 0, S5/S6 je 16 DI/DO,
   S7 mit 32 DI). Das Beispiel ersetzt den Mischprofilentwurf.
2. Unter **ST-, KOP-, FUP- und SFC-Symbole auf Mischprofilkanäle legen** mit
   **KOP V3 öffnen** bzw. **FUP V4 öffnen** das Projekt und danach mit
   **Kanaldatei öffnen** die zugehörige Zuordnung laden. Bei vollständiger
   Belegung unter **Grafikpaket mit RAM-Kopie vergleichen** den
   **ST-Export wählen**: `mischprofil.shadow.json` aus demselben Paket.
3. Unter **Paketvergleich · Originalrevision** beide Revisionsfelder
   leer lassen (**Revisionsfelder leeren**). Unter **Historische Signalspuren ·
   Paketvergleich** den ganzen Text aus
   [kontaktplan.verlauf.txt](../examples/kontaktplan.verlauf.txt) oder
   [funktionsplan.verlauf.txt](../examples/funktionsplan.verlauf.txt)
   einfügen. Anders als bei der einfachen ST-Nachschau gehört die
   Paketzeile **vor** #1 dazu. Das separate Feld für den
   [Dateivergleich](#grafikpaket-im-engineering-vergleichen) ist dafür
   nicht nötig. **Signalspuren lokal anzeigen** wählen.
4. Eingangssymbol, Ausgangssymbol und Rechenrunde einstellen. Oben ist
   der Eingang, unten der Rechenwert. Bei #3 (+90 ms) zeigt KOP
   **Sperre · S5.I3 ← S6.I15** = 1 und **Lampe · S5.Q0 → S6.Q15** = 0.
   FUP zeigt **Wahl** = 1 und **Lampe** = 1. Unter dem Diagramm steht
   für jede Spur eine Ziffer je Runde. Die drei Startabstände
   Min/Mittel/Max sind in beiden Beispielen 40/50/60 ms.
5. **Verlauf leeren** löscht die Eingabe und die Darstellung dieses
   Verlaufs. Nach einem Dateiwechsel erneut prüfen. Bei externen
   Änderungen die Dateien neu auswählen.

Nur mit WebCrypto im sicheren Browserkontext. Die Prüfung umfasst die
Paketzeile, die drei Dateihashes, dieselbe RAM-ID, beide Zielhashes der
Laufzeile, das kanonische Exportformat, den Stationsplan und die
[Verlaufsgrenzen](#signalverlauf-im-mischprofil). Maßgeblich sind die
eingefügten UTF-8-Daten (höchstens 64 KiB nach Zeilenumbruch-Normalisierung
im Textfeld). Es gibt keinen Upload und keine Übernahme. Die Anzeige
enthält nur zugeordnete Signale. Beispiel: Nach der Änderung von 32768
auf 1 in KOP-Runde 2 zeigt sie für Lampe **000100**. Nur die CLI prüft
die Übersetzung und meldet auch das falsche, unbelegte Q0.

Die Lauf-ID steht in der kopierten Schlusszeile. **Bei V1 können selbst
ausgetauschte Runden formal passen.** Bei V2 wird die Rundenprüfsumme
auch hier vor der Anzeige geprüft. Sie authentifiziert die Werte nicht.
Die Stufen verbinden Stichproben, Zwischenwerte sind unbekannt.
Kein Beleg für Echtbetrieb, gesendete Ausgänge oder physische Rückmeldung.

## Ablauf

### Wiederanlaufsperre des festen Runners

**Betriebsvoraussetzung:** Für `dp_runner.py` muss die zuständige
Administration vor dem ersten Buslauf einen dauerhaften lokalen Ordner
`/var/lib/sentinel-dp-runner` bereitstellen. Modus 0700, Eigentümer ist
das ausführende Betriebskonto, kein Symlink. Ein fehlender oder
unzulässiger Ordner verhindert die Busöffnung. Der Runner legt ihn nicht
selbst an. Nicht als root starten, um fehlende Rechte zu umgehen.

1. Nullbetrieb, `--shadow` (auch mit `--rust-scan`) und `--enable-outputs`
   teilen sich die Datei `.sentinel-dp-runner.lockout`. Weder Projekt,
   Stationsliste noch Adapterpfad wählen eine andere Sperre. Nach Prüfung
   von Projekt, Optionen und gegebenenfalls Scankern legt die CLI die
   Datei exklusiv an und synchronisiert Datei und Ordner **vor Öffnen des
   Adapters**. Ein vorhandener Eintrag blockiert jeden weiteren Versuch.
2. Die Sperre bleibt während des gesamten Laufs, der Nullphase, des
   Schließens des Adapters, der optionalen Statusausgabe und der
   Terminalausgabe bestehen. Für die Standardausgabe einen beschreibbaren,
   blockierenden Kanal verwenden. Fehlt er schon beim Aufruf, startet
   der Runner keinen Buslauf. Die CLI prüft bei der Abschlussmeldung,
   der optionalen Kernwahl und der Messreihe jeweils die Schreibmenge und
   leert den Puffer. Ein kurzer Schreibvorgang oder Fehler beim Leeren
   lässt die Sperre bestehen. Erst nach fehlerfreiem Ablauf entfernt die
   CLI ihren Eintrag. Es gibt keinen automatischen Folgestart.
3. **Bei Abbruch oder Fehler unabhängig abschalten und vor Ort prüfen.**
   Auch ein Öffnungsfehler nach Setzen der Sperre, ein STOP mit beantworteter
   Nullphase oder ein Prozessverlust vor dem Entfernen lässt den Eintrag
   bestehen. Ein blockierter Versuch überschreibt keine Statusdatei.
   Kein automatischer Reset: Vor einer gesondert freizugebenden Aufhebung
   durch die Administration laufende Versuche ausschließen, Ursache klären
   und sicheren Zustand feststellen. Die Aufhebung ist keine Startfreigabe.
4. Eine Meldung wie „Laufzeit beendet.“ beschreibt den Buslauf, nicht die
   Aufhebung der Sperre. Das gilt auch für eine bereits geschriebene
   inaktive Statusdatei. Bei einem späteren Ausgabefehler kann sie weiter
   „Laufzeit beendet.“ anzeigen. Die **abschließende** Fehlermeldung
   und den Exitcode prüfen. Auch ein Ausgabefehler bei `--check-target`
   verhindert eine erfolgreiche Offline-Bestätigung, legt aber keine
   Sperre an. Bei einem Fehler beim Synchronisieren oder Schließen des
   Ordners nach dem Entfernen kann der Eintrag bereits fehlen. Dann nicht
   einfach erneut starten. Die CLI kann in diesem Fall keine fortbestehende
   Sperre garantieren.

Das gilt nur für die feste CLI auf demselben unveränderten, geschützten
Dateisystem. Die Prüfung der Dateizugehörigkeit und das Entfernen sind
nicht atomar. Andere Programme, ältere Versionen, andere Rechner und
direkte Treiberaufrufe werden nicht gesperrt. Live- und Mischprofil haben
eigene Schutzpfade. Die Sperre ersetzt weder Masterexklusivität noch
Gerätewatchdog oder unabhängige Abschaltung.

Offline: `python3 -B -m unittest -v tests.profibus.test_runner_restart tests.profibus.test_runner_shutdown tests.profibus.test_shadow_lock`.
Temporäre Ordner, Kindprozesse, kontrollierte Zeit und Speicherbus;
kein Nachweis für Stromausfall, die Pi-Installation oder elektrische Wirkung.

### V1-Ziel vor dem Start prüfen

Die [reine Offline-Prüfung](KANALZUORDNUNG.md#exportiertes-ziel-offline-prüfen)
verwendet `--check-target --expected-target-sha256 HASH` **statt** `--port`.
Sie lädt und prüft das Projekt in STOP und beendet sich. Keine Laufzeit-,
Status- oder Betriebsoptionen, kein Treiber und keine Startsperre.

Für einen **gesondert freigegebenen Buslauf** kann zur bisherigen
`--port`-Angabe zusätzlich `--expected-target-sha256 HASH` angegeben werden.
Das ist kein Offline-Aufruf. Den Sollwert aus dem unabhängig geprüften
Stand übernehmen: **Runner-Ziel SHA-256**, nicht Zuordnungsdatei, RAM-ID
oder Übernahmecode. Der Wert bestätigt weder die Herkunft noch den
richtigen Adapter, die Verdrahtung oder die Erlaubnis zum Schalten.

- Genau ein Sollwert, 64 Zeichen aus `0–9` und `a–f`. Mit Sollwert
  muss das Projekt eine reguläre Datei ohne abschließenden Symlink sein
  (höchstens 64 KiB). Die CLI prüft das [geladene V1-Ziel](#geladenes-v1-ziel),
  auch ohne Statusdatei. Bei ungültigem Projekt, ungültigem Sollwert
  oder Abweichung: Exitcode 2, keine Portauflösung, keine neue Sperre
  oder Statusmeldung. Eine alte Meldung kann noch sichtbar sein.
- Bei Übereinstimmung bleibt der gewählte Modus unverändert. Ohne
  weitere Option bleibt es beim Nullbetrieb. Alle bisherigen Sperren
  gelten. Der Runner verwendet das einmal geladene Programm, nicht eine
  später ausgetauschte Datei. Eine Änderung des gebundenen RAM-Ziels
  oder ein STOP während der Vorbereitung verhindert den regulären Start.
  Nach Erwerb der Sperre führt ein Fehler zum gesperrten Abschluss.
- Für alle Busaufrufe den absoluten Portpfad genau einmal angeben.
  Unter Linux wird der Endpunkt mit `O_PATH` festgehalten und als
  Zeichengerät geprüft. Erst unter der Wiederanlaufsperre erhält der
  Treiber den Pfad über `/proc/self/fd`, auch beim erneuten Öffnen zur
  Konfiguration. Der Statusordner wird ebenfalls über einen offenen
  Ordnerdeskriptor festgehalten. Ein erkannter Ordnerwechsel ist ein
  Fehler. Vertrauenswürdiges procfs und stabile, geschützte Verzeichnisse
  vorausgesetzt. Keine Absicherung gegen Änderungen vor der Auflösung
  oder Garantie für die physische Geräteidentität.

Offline-Nachweis: `python3 -B -m unittest tests.profibus.test_runner_target` mit
temporären Dateien, kontrollierter Uhr und Speicherbus. Für den
optionalen Rust-Test den [Scankern](RUST.md) vorher lokal bauen.

### Startbild des festen Runners

Auch **ohne** `--expected-target-sha256` bindet die CLI das einmal geladene
V1-Programm samt Stationsfolge an den Lauf. Nur ein **separat vorgegebener**
Sollwert prüft zusätzlich, ob es das beabsichtigte Ziel ist.

1. Vor dem Öffnen verlangt die CLI einen unbenutzten Kern in STOP:
   kein früherer STOP-Wechsel, kein RUN- oder STOP-Scan, keine Scanstörung,
   keine alte Zeit oder Beobachtung. Alle Ein- und Ausgangswörter im
   Kern müssen vollständig und null sein. Das gilt auch beim erneuten
   Öffnen zur Konfiguration. Die Prüfung startet selbst keinen Scan.
2. Nach dem Öffnen bleiben die Antworten bis zur vollständigen ersten
   Runde im Puffer des Adapters. Vor und nach jedem regulären Poll dieser
   Startphase muss das Nullabbild noch stimmen. Im Prüfbetrieb und bei
   freigegebener Auswertung folgen Kontrollen vor und nach dem RUN-Wechsel
   sowie nach der Zeit- und Abbruchabfrage vor dem ersten Scan.
   Nichtnull-Eingänge **vom Bus** sind zulässig. Das Startbild sagt nichts
   über den elektrischen Zustand oder das erste berechnete Sollwort aus.
3. Bei „Nullabbild vor Laufbeginn nicht bestätigt“ den Versuch verwerfen.
   Vor Busöffnung wird der Treiber nicht gestartet. Bei einem Fehler
   während der Öffnung wird ein bereits erzeugter Adapter geschlossen.
   Ist der Bus an den Runner übergeben, folgen STOP, Verwerfen der
   Warteschlange und die bisherige Nullphase. Eine bereits angelegte
   Sperre bleibt bestehen. Kein automatischer Neustart.

Im reinen Nullbetrieb wertet der Runner das Programm nicht aus. Nur
die direkte Python-Funktion ohne Zielbindung, Prüfbetrieb oder
Ausgangsfreigabe darf einen laufenden Kern zum Anhalten übernehmen.
Auch sie verlangt vor jedem Scan STOP. Die Kontrollen sind nicht atomar
mit einem Treiberaufruf. Weder Dateivergleich noch Kernzustand erteilen
eine Geräte- oder Schaltfreigabe.

Offline mit synthetischem Treiber und Speicherbus prüfen:
`python3 -B -m unittest tests.profibus.test_runner_target tests.native.test_rust_runner tests.profibus.test_runner_shadow`.
Für die optionalen nativen Fälle die [Bibliothek](RUST.md) lokal bauen.

### Geprüfte Kopie am freigegebenen Prüfstand starten

1. Stationsliste und Programm zunächst in der Web-IDE simulieren. STOP, speichern,
   als JSON exportieren. Eine **lokale, geprüfte Kopie** außerhalb des vom
   Webserver beschriebenen Projektpfads verwenden. Vor hardwarewirksamen
   Läufen Adressen, Programm und Verbraucher am Prüfstand erneut abgleichen.
2. Der erste Buslauf sendet **nur Nullwerte**. Das ist kein passiver Mitschnitt:
   Stationen werden parametriert, gegebenenfalls zuvor aktive Ausgänge abgeschaltet.
   Beispiel im Projektverzeichnis, mit explizitem Projekt und Gerätepfad:

       mkdir -p data
       /home/a/ET200L-PROFIBUS/.venv/bin/python dp_runner.py /pfad/zur/geprueften-kopie.json \
         --port /dev/serial/by-id/DEIN_ADAPTER --duration 5 --status-file data/hardware.json

3. Die [Hardwarediagnose im Browser](#lokale-runner-meldung-lesen) zeigt nur
   zeitnahe Statusmeldungen dieses Prozesses: letzte einzelne Eingangsantworten
   und **Sollwerte**, nicht elektrisch gemessene Ausgänge.
   Ein fehlender oder veralteter Status ist kein Nachweis stromloser Klemmen.
4. Nur für eine einzelne Station am freigegebenen, überwachten Prüfstand: Der lokale CLI-Schalter
   `--enable-outputs` erlaubt dem geprüften Programm, reale Ausgänge zu setzen.
   Im realen Mehrstationenbetrieb ist aktuell **nur der Nullbetrieb freigegeben**.
   Grund: Die unadressierten PROFIBUS-Kurzquittungen im Anlauf und die
   Fehlerabschaltung sind mit mehreren virtuellen Teilnehmern, aber noch
   nicht mit zwei physischen Geräten am gleichen Bus verifiziert.
   Keine automatische Freigabe, kein Hardware-Autostart. Läufe sind auf
   1–60 Sekunden begrenzt. Ctrl+C fordert die Nullphase an. Bei Leitungsbruch
   kann der Pi keinen Nulltransfer garantieren; der Gerätewatchdog ersetzt
   keine unabhängige Sicherheitsabschaltung.

## Prüfbetrieb mit Nullausgängen

**Aktiver Master, kein passiver Mitschnitt.** Nur nach gesonderter Freigabe
am isolierten Prüfstand unter den oben genannten Voraussetzungen. Auch
Nullwörter können eine laufende Anlage beeinflussen.

Für den Prüfbetrieb beim lokalen CLI-Aufruf aus Schritt 2 zusätzlich
`--shadow` wählen. Nicht mit `--enable-outputs` kombinierbar. Der Runner
wertet das V1-Programm in RUN aus, sobald von jeder Station ein frisches
Eingangswort vorliegt. Das Rechenergebnis landet ausschließlich im
Prüfpuffer. **Das an den Bus übergebene Sollwort ist für jede Station 0.**
Ein ausstehender Schreibversuch mit Nichtnull-Daten wird auch an der
Schreibgrenze abgewiesen. Die Statusdatei meldet keine Freigabe und
zeigt bei Soll-QW weiterhin 0, nicht den berechneten Wert.

Nur mit `--shadow` ist zusätzlich `--rust-scan` zulässig. Der
[lokal gebaute Kern](RUST.md#fester-dp-runner-mit-nullausgängen) muss dann
auch bei kleinen Programmen verfügbar sein. Die Auswahl und Gegenprüfung
erfolgen in STOP vor der Busöffnung. Nach Verlassen des Buskontexts nennt
die Konsole die Auswahl **Rust** oder **Python (unterhalb der Rust-Schwelle)**.
Eine Auswahlmeldung allein belegt keinen erfolgreichen Scan. Ohne Option
bleibt die Auswertung in Python. Ein Abbruchsignal wird nach dem Treiberimport
vor dem Konstruktor und erneut vor der Konfiguration geprüft; ein bereits
begonnener Treiberaufruf lässt sich dadurch nicht sicher verhindern oder
abbrechen. Master 2, Ident 0x0017 und die Grenzen der Ausgangsfreigabe
ändern sich nicht. Für ein gemischtes Netz mit Station 2 ungeeignet.

Erst nach Verlassen des Buskontexts zeigt die Konsole die letzten 256
vollständig ausgewerteten, fristgerecht geprüften Runden in Planreihenfolge.
Beispiel: `S5 IW=1 berechnet=32768` bedeutet, dass die Logik Q15 setzen
würde, nicht dass Q15 eingeschaltet wurde. Die Zeit bezieht sich auf den
ersten aufgezeichneten Scan. Min/Mittel/Max berücksichtigen alle Abstände
zwischen aufeinanderfolgenden Scan-Startzeitstempeln des Laufs, auch bei
verdrängten Zeilen. Keine Messung der Programmausführungszeit. Bei nur
einer Runde fehlt ein Abstand; ohne gültige Runde gibt es keinen Bericht.
Auch nach einem Abbruch können ältere Runden erscheinen. Für den Lauf
zählen Abschlussmeldung und Exitcode, nicht das Vorliegen eines Berichts.

## Lokale Runner-Meldung lesen

Im Simulator **Hardwarediagnose · Nur Anzeige** öffnen. Nicht mit dem
separaten HTTPS-Prüfstand verwechseln. Die Option `--hardware-status` des
Simulators muss auf dieselbe lokale Datei zeigen wie `--status-file` des
Runners. Nur ein vertrauenswürdiger Schreiber und ein geschützter Ordner:
Die Datei ist **nicht authentifiziert**. Keine automatische Zuordnung zum
geöffneten ST-Entwurf. Aus der Diagnose kann weder ein Start noch ein STOP
ausgelöst werden. Ein [separater Zielvergleich](KANALZUORDNUNG.md#v1-ziel-mit-der-dp-meldung-vergleichen)
ist erst nach Prüfung der Kanalzuordnung möglich.

- **DP-Status nicht bestätigt**: keine verwertbare Meldung. Keine Aussage über
  Betrieb, Stillstand, Nulltransfer oder Spannung. Stationswerte und
  Scanstatistik werden entfernt.
- Bei gültiger Meldung: UTC-Zeit und Meldungstext lesen, **Diagnosedaten**
  aufklappen. „Sollausgänge freigegeben“ gibt nur das Freigabefeld des Runners
  zum Meldezeitpunkt wieder. Es sagt nicht, dass ein bestimmtes Bit gesetzt,
  übertragen oder physisch wirksam war. Umgekehrt bedeutet „keine Sollausgänge
  freigegeben“ nicht, dass die Ausgänge sicher AUS sind.
- **IW** ist das letzte gemeldete Eingangswort (vor der ersten Antwort 0),
  **Soll-QW** das vom Runner vorgesehene Ausgangswort. Beispiel:
  `S5 · Antwort gemeldet · IW 32768 · Soll-QW 32` entspricht I15 und Q5.
  Kein gemeinsamer Scan. „Nicht online gemeldet“ kann auch bei einem alten
  IW ungleich null auftreten. Beim Abbruch etwa kann Soll-QW schon 0 sein,
  obwohl **Nulltransfer nicht bestätigt** gemeldet wird.

Der Simulator liest für `GET /api/hardware` eine reguläre UTF-8-JSON-Datei
bis 65 536 Byte (Linux mit vertrauenswürdigem procfs, kein symbolischer Link
am Endpunkt). Er prüft Zeitstempel, Freigabe, Meldung und jede Station:
eindeutige Adresse 0–125 außer Master 2, zwei U16-Wörter und boolesches
Online-Feld. Alte Meldungen ohne `scan_timing` und `target_sha256` bleiben auch mit leerer
Stationsliste lesbar, dann ohne Statistik. Unbekannte Hauptfelder werden
nicht durchgereicht. Doppelte JSON-Schlüssel, ungültige Zeilen, Lesefehler,
zukünftige oder zu alte Zeitstempel ergeben keine Teilanzeige. Bei fehlender
Bestätigung liefert die API `timestamp: null`, `age_ms: null`, leere
Stationen und als Platzhalter `active: false`.

Bei sichtbarer Seite fragt der Browser etwa jede Sekunde nach. Das Alter
der **Meldung** wird serverseitig auf ganze Millisekunden aufgerundet.
Ab 3000 ms einschließlich der Zeit seit Beginn des GET wird die Anzeige
verworfen. Wiederholungen desselben Zeitstempels verlängern die Frist nicht;
bei Widerspruch, Leselücke oder Rücksprung ist ein neuerer Zeitstempel erforderlich.
Seitenwechsel oder ein Offline-Ereignis entwerten ausstehende Antworten.
Wird JavaScript angehalten, kann die Anzeige erst bei erneuter Ausführung
reagieren. Die Anzeige ersetzt weder die 300-ms-Eingangsüberwachung des
Runners noch den Watchdog oder eine unabhängige Abschaltung.

### Geladenes V1-Ziel

Bei konfigurierter Statusdatei ersetzt der feste Runner die alte Meldung
nach Erwerb der Wiederanlaufsperre und vor der Busöffnung durch **Neuer
Startversuch · Buslauf nicht bestätigt**, noch ohne Ziel und Stationsdaten.
Scheitert dieses Schreiben, öffnet er den Adapter nicht. Ein bereits an der
Sperre abgewiesener Start verändert die Datei nicht. Bis zum nächsten GET
kann im Browser noch der vorige Stand stehen.

Die Laufmeldungen und der Abschluss enthalten `target_sha256` für das
beim Start geladene Ziel. Die CLI berechnet den Wert einmal aus dem
geprüften Programm im Speicher, nicht durch erneutes Lesen der Datei.
SHA-256 über kompaktes UTF-8-JSON, keine zusätzliche Schlusszeile,
Feldfolge `addresses`, `program`, `version` (1). Die Stationsreihenfolge
zählt. Bei der Übernahme werden CRLF und CR im ST zu LF, sonst bleibt
der Text einschließlich Leerraum und Kommentaren erhalten. Isolierte
Unicode-Surrogate sind auch ohne Statusdatei kein gültiger Zieltext.
Der Status enthält nicht den Programmtext. Kurze bekannte Programme
lassen sich am Hash wiedererkennen. Statuszugriff entsprechend schützen.

Ist das optionale Feld vorhanden, sind genau 64 kleine Hexadezimalzeichen
und mindestens eine Station erforderlich. Fehler verwerfen die Meldung
insgesamt. Passt das geladene Ziel nicht mehr zum Abschluss, wird dieser
ohne Zielkennung als Fehler gemeldet. Bei Schreibfehlern kann eine alte
Datei verbleiben. Der Hash sagt nichts über die Betriebsart: Auch im
Nullbetrieb ohne ST-Ausführung kann er mit der Vorschau übereinstimmen.

### Scan-Startabstände im bisherigen Lauf

Unter dem UTC-Zeitstempel zeigt die Hardwarediagnose die Zahl der Scans
und ab der zweiten vollständigen Runde Minimum, Mittelwert und Maximum.
Beispiel: Starts bei 0, 40, 90 und 150 ms ergeben **4 Scans · 3 Abstände**
und **40 / 50 / 60 ms**. Der Mittelwert ist die Zeit vom ersten bis zum
letzten Start geteilt durch die Anzahl der Abstände. Bei 0 oder 1 Scan
steht dort „Noch kein Startabstand.“ statt eines erfundenen Nullwerts.

- Gezählt werden alle vollständigen Runden dieses Runner-Aufrufs, auch
  vor dem ältesten Eintrag des 256er-Prüfpuffers. Der Runner liest die
  monotone Uhr nach der Eingangsübernahme und einem etwaigen RUN-Wechsel
  vor dem Scan. Erst nach erfolgreichem Scan und erneuter Prüfung der
  Fristen und Freigaben zählt der Start. Einzelantworten, abgebrochene
  Scans und die Abschluss-Nullphase zählen nicht. Im einfachen Nullbetrieb
  zählt die Eingangsübernahme mit dem Kern in STOP, keine Programmausführung.
- Ab 300 ms Maximum erscheint ein Hinweis auf einen langen Abstand.
  Das ist **kein** Nachweis für eine Fristverletzung: Beispielsweise können
  299 ms bis zur nächsten Antwort und 100 ms bis zum Scan zusammen 399 ms
  ergeben. Die Frische wird für jedes Eingangswort gesondert geprüft.
  Bei einem Abbruch steht die Ursache über den Werten der bis dahin
  bestätigten Runden. Keine Messung der Rechenzeit oder des aktuellen
  Buszustands; auch eine frische Meldung kann ältere Runden zusammenfassen.
- Die bestehende Statusdatei und derselbe GET enthalten optional
  `scan_timing` mit genau `scans`, `min_ns`, `max_ns` und `span_ns`.
  Ohne Abstand sind die Extremwerte `null` und die Spanne ist 0.
  Der Browser rundet den Mittelwert auf Nanosekunden und zeigt ms.
  Server und Browser prüfen die ganzzahligen Werte zusammen: mindestens
  eine Station, bei Freigabe mindestens ein Scan, höchstens 60 000 Scans
  und 60 s Spanne. Grenzen pro Abstand: 1 ms Pollpause (1 ns
  Rundungstoleranz) bis 600 ms (je 300 ms vor und nach der letzten
  neuen Antwort). Beide Extremwerte müssen zur Spanne und zur Anzahl
  passen. Widersprüche verwerfen die Meldung, nicht nur den Mittelwert.

Offline nachprüfen: `python3 -B -m unittest tests.profibus.test_hardware_report tests.profibus.test_runner_shadow`
und `node --test --test-name-pattern=DP-Meldung tests/web/engineering-ui.test.cjs`.
Die Tests brauchen weder einen Adapter noch einen laufenden Server.

## Scan, Fristen und Fehler in der DP-CLI

Eine passende V1-Datei kann die [separate STOP-Konsole exportieren](KANALZUORDNUNG.md#v1-datei-aus-dem-ram-exportieren).
Die DP-CLI liest bei explizitem Aufruf die dann vorliegende Datei, nicht
den Konsolen-RAM. Ohne [ausdrückliche Vorgabe](#v1-ziel-vor-dem-start-prüfen)
kennt sie die dort angezeigte Prüfsumme nicht. Ein gültiges Format allein
belegt nicht, dass die Datei unverändert ist.

- Die CLI lädt ausschließlich Projekt-JSON **Version 1** (`version`,
  `addresses`, `program`), keine V2-Symbolprojekte und keine Dateien des
  [Offline-Busentwurfs](BUSPLAN.md). Sie beginnt mit
  Nullausgängen. Der erste `Runtime.scan()` erfordert ein frisches
  Eingangswort (2 Bytes, Little Endian) von jeder konfigurierten Station.
  Jede weitere Runde sammelt erneut ein Wort je Station; Mehrfachantworten
  derselben Station ersetzen deren Wort innerhalb der Runde. Die Worte
  stammen aus nacheinander empfangenen Antworten, nicht aus einer
  gleichzeitigen Abtastung. Bis zur nächsten vollständigen, gültigen Runde
  bleibt das letzte freigegebene Ausgangsabbild maßgeblich.
- Im Standard-Nullbetrieb erfasst der Kern Eingänge in STOP, ohne ST auszuführen.
  Bei `--shadow` oder erlaubter Ausgangsfreigabe wertet er in RUN das vollständige Abbild
  aus. `now_ns` stammt aus der monotonen Runner-Uhr vor dem Scan, nach
  Übernahme der letzten Antwort und ggf. RUN-Wechsel. Der Scan prüft damit die
  Zeitreihenfolge in RUN, nicht die Busfristen.
- Der feste Runner prüft jede RUN-Runde gegen den Kern: genau eine neue
  Übernahme seit der vorherigen Runde, derselbe Startzeitstempel, alle
  empfangenen Eingänge und alle zurückgegebenen U16-Sollwörter. So kann
  auch bei zwei identischen Bildern und gleicher Uhrzeit ein ausgelassener
  Scan nicht als neuer Scan zählen. Vor der Übernahme in die Prüfspur und
  vor einem Nichtnull-Schreibversuch müssen die gehaltenen Wörter noch
  stimmen. Der Adapter arbeitet mit einer vom Rückgabeobjekt getrennten,
  schreibgeschützten Sollwertkopie.
- Bei **RUN-Scan, E/A-Abbild oder Übernahmezeit nicht bestätigt** wird
  keine neue Runde freigegeben. Der Runner geht in den
  [STOP- und Nullabschluss](#abschluss-des-festen-runners). Frühere
  bestätigte Prüfrunden können im Bericht stehen. Die Prüfung ersetzt
  weder eine unabhängige Berechnung der ST-Logik noch die Rückmeldung
  vom Aktor. Sie kann eine bereits begonnene Übertragung nicht zurückholen.
- Die Schreibprüfung berücksichtigt auch die Zeit für die Bildprüfung
  und die letzte Abbruchabfrage. Das Abbruchsignal der CLI bleibt bis
  zur letzten Prüfung gespeichert. Diese Prüfung und der tatsächliche
  Schreibbeginn sind **nicht atomar**. Für direkte Python-Aufrufer gilt:
  privater Kern, nur ein Treiber, unveränderte Zeitbasis und kurze,
  nebenwirkungsfreie Uhr- und Abbruchabfragen. Ein externer Abbruch
  zwischen zwei Abfragen ist nicht unmittelbar sichtbar.
- Vor dem regulären STOP wird die letzte RUN-Runde nochmals geprüft,
  nach STOP auch die unveränderte Anzahl der RUN-Übernahmen. Die
  absichtlichen STOP-Takte im reinen Nullbetrieb sind keine RUN-Runden.
- `--duration` (Standard 5 s, zulässig 1–60 s) umfasst die Synchronisation,
  nicht die anschließende Nullphase. Die Synchronisation endet spätestens
  nach 4 s oder am früheren Laufzeitende. Ein Eingangswort gilt ab 300 ms
  seit der letzten gültigen Antwort als nicht mehr frisch. Der Runner prüft
  die Fristen und die Abbruchanforderung auch nach dem Scan, bevor er ein
  Ergebnis als Sollausgänge übernimmt. Ein zwischenzeitlich abgelaufenes
  Ergebnis wird nicht freigegeben. Das sind Softwarefristen, keine
  Echtzeitgarantie für Buszugriffe oder die Gesamtdauer des Prozesses.
- Bei Scanfehler, fehlender Synchronisation, zu alten Eingangsdaten nach
  der Synchronisation oder Busfehler bricht der Runner ohne Wiederfreigabe
  ab. Auch bei regulärem Laufzeitende oder Abbruchsignal gilt der folgende
  Abschluss. Es gibt keinen erneuten Start nach einer frischen Antwort.

### Abschluss des festen Runners

1. **Neuer Kern-STOP und alle Sollwörter null.** Auch wenn der Kern im
   Nullbetrieb bereits in STOP taktet, muss der STOP beim Abschluss die
   Generation genau einmal erhöhen. Der Runner prüft die Stationsfolge,
   die gehaltenen Wörter, die zurückgesetzte Scanzeit und die gelöschte
   Beobachtung. Die Eingänge der letzten vollständig übernommenen Runde
   bleiben erhalten und dürfen ungleich null sein. Sie sind nicht zwingend
   mit den jüngsten Einzelantworten in der Statusdatei identisch.
   Danach ausstehende Sendungen aus der PHY-Warteschlange verwerfen.
   Ein Abbruchsignal während der Uhrabfrage
   an der Schreibgrenze sperrt ebenfalls den Nichtnull-Schreibversuch.
   Brauchen STOP und Queue zusammen 600 ms oder länger, ist der Lauf
   fehlgeschlagen. Die Vorbereitung verkürzt aber nicht den Nullversuch.
   Scheitert das Verwerfen, gibt es keinen Poll mit ungeklärter Warteschlange.
2. **Nulltransfers für ca. 600 ms** ab erfolgreicher Bereinigung, keine
   weiteren Scans oder Dateizugriffe. Der feste Runner prüft die monotone
   Uhr vor jedem Poll, unmittelbar vor dem seriellen Schreiben und nach
   dem Poll einschließlich Antwortprüfung. Nur eine Antwort **vor** der
   Grenze zählt. Ein zu später Schreibversuch oder ein über die Frist
   laufender Poll ist ein Fehler, auch nach einer früheren Bestätigung.
   Bereits begonnene Aufrufe lassen sich damit nicht abbrechen. Die Frist
   ist keine Obergrenze für die gesamte Abschaltung.
3. **Fehler auswerten.** Ein Abbruchsignal verhindert die Nullversuche
   nicht. Bei fehlendem Kernnachweis versucht der Runner genau einmal,
   den Kern nochmals auf STOP zu setzen. Das startet keinen Scan, erneuert
   keine Zeitgrenze und macht den Lauf auch bei erfolgreichem Rücksetzen
   nicht gültig. Die Nullanforderungen bleiben vom gehaltenen Sollbild
   getrennt. Umgekehrt beweisen erfolgreiche Nulltransfers keinen Kern-STOP.
   Kann die Uhr während der Nulltransfers nicht mehr gelesen werden,
   ist sie ungültig oder rückläufig, werden keine weiteren Versuche begonnen.
   Bei ausbleibendem Fortschritt begrenzen zusätzlich 601 Polls mit je
   1 ms angeforderter Pause die Schleife. Eine später uneindeutige Zuordnung
   entwertet die Bestätigung der betroffenen Station. Ein früherer Fehler
   bleibt neben Folgefehlern sichtbar. Auch bei bestätigtem Nulltransfer
   gilt: **kein Nachweis für elektrische Abschaltung**.
4. **Exitcode und Status prüfen.** Ein Fehler oder eine fehlende
   Nullbestätigung führt zu Exitcode 1. Die optionale Abschlussmeldung
   enthält `active: false`, bei bestätigtem Kernabschluss Sollwerte null
   und keine online gemeldete Station. Bei **Kern-STOP und Nullabbild
   nicht bestätigt** fehlen Stationswerte, Zielprüfsumme und Scanstatistik.
   Die CLI schreibt die Meldung erst nach Verlassen des Buskontexts, damit
   sie auch einen Schließfehler meldet. Der Zeitstempel bleibt der der
   Aufnahme **vor** dem Schließen. Bei blockiertem Treiber oder Dateifehler
   kann die letzte Meldung fehlen oder noch der vorherige Stand sichtbar
   sein. Bei unklarem Ausgang unabhängig abschalten und vor Ort prüfen.

Die Prüfung läuft über die Nullphase, das Schließen des Adapters und
die Abschlussausgabe bis unmittelbar vor dem Entfernen der
[Wiederanlaufsperre](#wiederanlaufsperre-des-festen-runners). Wird ein
ungültiges Bild erst nach der Statusausgabe erkannt, versucht die CLI
unter bestehender Sperre, ihre unveränderte Meldung ohne Stationswerte
zu ersetzen. Der Zeitstempel wird nicht aufgefrischt. Wer beide Fassungen
im Browser liest, kann deshalb „Ältere oder widersprüchliche Busmeldung.“
sehen. Bereits ausgegebenen Text kann die CLI nicht zurückholen.
Prüfung und Entfernen der Sperre sind nicht atomar. Eine erst **nach**
dem Entfernen erkannte Änderung führt ebenfalls zu Exit 1, aber nicht
zu einer automatischen Wiederherstellung der Sperre oder Statuskorrektur.
**Keinesfalls allein aufgrund einer Datei, einer Nullantwort oder einer
fehlenden Sperre erneut starten.**

Offline-Nachweis:

```sh
python3 -B -m unittest -v tests.core.test_scan_core tests.profibus.test_runner_shutdown \
  tests.profibus.test_runner_target tests.profibus.test_runner_restart tests.profibus.test_shadow_lock
```

Die Tests verwenden eine kontrollierte Uhr, Speichertransport und temporäre
Statusdateien. Der Vergleich mit dem nativen Prüfbetrieb benötigt die
[lokal gebaute Bibliothek](RUST.md#bauen-und-prüfen).

## Offline prüfen

Das [Runtime-Beispiel im README](../README.md#scan-kern-offline-ausprobieren)
ist ohne Bus reproduzierbar. Im Projektverzeichnis zeigen diese DP-Tests
mit Fake-Bus und Testuhr eine vollständige neue Runde, eine während des
Scans abgelaufene Laufzeit und den direkten Übergang zur Nullphase nach
Scanfehler. Sie starten nicht die CLI und brauchen keine Zusatzpakete:

```sh
python3 -B -m unittest -v \
  tests.profibus.test_dp_runner.RunnerTest.test_scan_waits_for_a_complete_new_round_and_uses_latest_repeats \
  tests.profibus.test_dp_runner.RunnerTest.test_scan_finishing_at_or_after_run_deadline_sends_no_more_live_frames \
  tests.profibus.test_dp_runner.RunnerTest.test_scan_exception_after_active_output_goes_straight_to_null
```

Mit bereits installiertem pyprofibus 1.13 und pySerial prüft
`python3 -B -m unittest -v tests.profibus.test_dp_integration` zusätzlich DPM1 mit zwei
virtuellen ET 200L auf einer emulierten seriellen Leitung. Ohne die
Bibliotheken wird dieser Test übersprungen; er belegt keinen physischen Bus.

## Was ist geprüft?

Der Mehrstationsablauf ist ein Software-Prüfstand, keine abgenommene
Maschinensteuerung. Reale Erprobung im Vorgängerprojekt: eine Station mit
Adresse 5 und betätigtem Ausgang 1. Gleichzeitiger Betrieb mit mehreren
**physischen** ET 200L ist noch am isolierten Aufbau zu bestätigen.
