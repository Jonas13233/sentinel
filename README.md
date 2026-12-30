# SENTINEL

SENTINEL soll einen Raspberry Pi 4 zur programmierbaren Steuerung für dezentrale Siemens-ET-200L-Stationen machen. Der Pi führt die Steuerlogik aus; die Stationen liefern digitale Eingänge und schalten Ausgänge über PROFIBUS-DP. Eine separate Siemens-CPU ist dafür nicht vorgesehen.

## Wegweiser durch das Repository

| Ordner | Inhalt |
| --- | --- |
| [docs/](docs/) | Handbücher zu Programmierung, Bedienung und PROFIBUS |
| [examples/](examples/) | Beispielprojekte, Buspläne, Kanaldateien und Aufzeichnungen |
| [libraries/](libraries/) | Wiederverwendbare ST-Bausteine |
| [sentinel/](sentinel/) | Python-Bausteine nach Fachgebiet, mit Übersicht der Startprogramme |
| [web/](web/) | Deutsche Engineering-Oberfläche und HMI |
| [rust/](rust/) | Nativer Scankern, Protokollcode und lokaler Projektsender |
| [tests/](tests/) · [tests/web/](tests/web/) | Python-Tests und Browsermodelle mit Node.js |
| [benchmarks/](benchmarks/) | Vergleichsmessungen für Laufzeit und Datenübertragung |
| [deploy/](deploy/) | Dienstvorlagen für den Raspberry Pi |

Im Hauptverzeichnis bleiben die direkt aufrufbaren Programme und der
gemeinsame Laufzeitkern. Die Programme benötigen den Ordner `sentinel/`.
Einstiegspunkte sind
[server.py](server.py) für den Simulator, [runtime.py](runtime.py) für
den gemeinsamen Kern und [dp_runner.py](dp_runner.py) für den getrennten
DP-Betrieb. Alle Befehle in den Handbüchern gelten ab dem Hauptverzeichnis.

## Geplanter Aufbau

- **Browser:** Projektbaum, ST-Arbeitsblatt, grafischer Kontaktplan, Funktionsplan oder Schrittkette, Symboltabelle, Entwurfsdiagnose und Stationsstatus für den Simulator.
- **Laufzeit auf dem Pi:** Eingänge einlesen, Steuerprogramm ausführen, Ausgänge übertragen. Der Zyklus soll unabhängig vom Browser laufen.
- **Mehrere Stationen:** Jede Station erhält eine eindeutige Busadresse. Im Simulator benennen BOOL-Symbole ein Ein- oder Ausgangsbit einer Station.
- **Diagnose:** RUN/STOP, Zykluszeit und Busstatus je Station anzeigen. Ein befohlener Ausgangswert ist keine physische Rückmeldung eines Aktors.
  Die [Hardwarediagnose](docs/PROFIBUS.md#lokale-runner-meldung-lesen) liest nur
  die letzte lokale DP-Runner-Meldung. Sie zeigt auch Minimum, Mittelwert und
  Maximum der Scan-Startabstände des bisherigen Laufs, sofern gemeldet.
  Nach der V1-Vorschau lässt sich das [gemeldete Runner-Ziel vergleichen](docs/KANALZUORDNUNG.md#v1-ziel-mit-der-dp-meldung-vergleichen).
  Das startet keinen Bus und bestätigt keine Programmausführung.
  Fehlende oder veraltete Daten bedeuten
  **nicht bestätigt**, nicht „Ausgänge AUS“.

## Simulator starten

Der Simulator benötigt Linux (z. B. Raspberry Pi OS), Python ab 3.9 und das
Standardbibliotheksmodul `fcntl`; zusätzliche Python-Pakete sind zum Starten
nicht nötig. Für die Tests kann Python ab 3.10 erforderlich sein.
Im Projektverzeichnis starten:

    python3 server.py

Für größere BOOL-, KOP-, FUP-, Analog- und PID-Programme gibt es einen [optionalen Rust-Scankern](docs/RUST.md).
Bei SFC berechnet er in STOP eine [geprüfte Schritttabelle](docs/RUST.md#sfc-schritttabelle).
Er wird lokal gebaut und nur mit `--rust-scan` geladen. Kleine Programme
bleiben bei Python. Die Auswahl ändert weder den Simulatortakt noch den Bus.
Bei zustandslosem BOOL-ST ab acht einheitlichen Stationen kann der gewählte
Rust-Kern [geordnete Ausgangswörter](docs/RUST.md#geordnete-bool-ausgangswörter)
übergeben. Die Runtime prüft jedes Wort vor der Übernahme.
Unabhängig davon kann `--rust-trace` den
[JSON-Abruf der Signalaufzeichnung](docs/AUFZEICHNUNG.md#aufbereitung-und-stop)
beschleunigen. Der Ring bleibt auch ohne diese Option aktiv.
Für wiederholte Statusabfragen großer Kontaktpläne gibt es außerdem
[`--rust-kop-flow`](docs/RUST.md#kop-stromfluss-als-json). Das betrifft nur
die Anzeige ab 128 Kontakten, nicht die Ausführung oder die Ausgänge.

Für eine getrennte, rollenbeschränkte Bedienung eines festen V2-Projekts
gibt es den [lokalen HMI-Simulator](docs/HMI-DIENST.md). Er hat eine eigene
HTTPS-Schnittstelle, startet nicht mit `server.py` und schaltet keine
Hardware. Die Rechte dieses Dienstes schützen nicht den normalen
Engineering-Server. Bei [unbestätigtem RUN oder STOP](docs/HMI-DIENST.md#veraltete-antworten-und-unbestätigte-aufträge)
den aktuellen Zustand erneut prüfen, nicht automatisch wiederholen.

Der vollständige Testlauf (`python3 -m unittest -v`) startet echte lokale
HTTP-Listener auf Loopback und ist keine reine Offline-Prüfung.

Im Pi-Browser http://127.0.0.1:8080 öffnen. Von einem anderen Rechner:
`ssh -N -L 8080:127.0.0.1:8080 BENUTZER@PI`, dann dieselbe lokale URL öffnen.
Standard ist Loopback. Für direkten Zugriff von Geräten im **vertrauenswürdigen Heimnetz**
stattdessen `python3 server.py --bind <IPv4-Adresse-des-Pi>` starten und
`http://<IPv4-Adresse-des-Pi>:8080` öffnen (kein Tunnel nötig). Der Simulator hat
keine Benutzeranmeldung: Erreichbare Clients können den Simulationszustand ändern.
Keine Portweiterleitung am Router einrichten.

## Taktüberwachung und Wiederanlauf

Der Engineering-Simulator überwacht seinen 50-ms-Hintergrundtakt selbst.
Ab **1.500 ms** seit dem letzten erfolgreichen Tick (anfangs seit der
Initialisierung der Überwachung) oder bei einer unbrauchbaren Überwachungsuhr
geht die Runtime bei Erkennung auf **STOP**. Ein Abruf oder ein
fehlgeschlagener Scan erneuert die Frist nicht. Die Annahmeschleife prüft
auch ohne Browser. Eine ungültige Startuhr bricht den Start ab, bevor ein
RETAIN-Checkpoint verbraucht wird.

1. Bei **Simulatortakt ausgefallen** nicht vom letzten angezeigten Ausgang
   ausgehen. Der Server setzt die simulierten Sollausgänge auf null;
   **die Eingänge bleiben gesetzt**. Während der Störung liefert
   `GET /api/state` HTTP 503 ohne E/A-Werte. Bei fehlender Verbindung
   zeigt der Browser Striche. STOP bleibt anforderbar. RUN, Eingabe-,
   Rezept- und Projektänderungen werden bei erkannter Taktsperre abgelehnt.
2. Nach einem rechtzeitigen, erfolgreichen STOP-Tick den Zustand erneut
   abrufen. Der Simulator bleibt in STOP. Fehlerhistorie, Programm und
   Eingangspegel prüfen, gegebenenfalls Eingänge ausschalten. Der erste
   verspätete Tick kann bereits dieser STOP-Tick sein. Bei dauerhaft
   ausbleibendem Takt muss der Dienst vor Ort geprüft werden.
3. Nur bewusst mit **RUN** starten. Der Browser verwendet die neue
   `run_epoch`. Nach einem Taktausfall ist sie bis zum Prozessende bei
   jedem RUN Pflicht, auch bei einfachem ST. Eine STOP-Antwort während der
   Sperre erteilt keine gültige Startbestätigung. Quittieren startet nichts.

Die letzte Prüfung vor der HTTP-Übergabe zählt die Aufbereitung mit.
Eine ältere Aufnahme ab 1.500 ms seit dem bei Aufnahme bestätigten Takt
wird auch bei inzwischen aktuellen Folgetakten verworfen (409).
Eine verspätete RUN-Antwort auf einen Schreibauftrag kann ebenfalls mit
409 enden: **Die Aktion kann bereits ausgeführt sein.** Neu lesen,
nicht automatisch wiederholen. Modbus, MQTT und OPC UA prüfen ihren
Taktbezug ebenfalls vor der Übergabe. Nach einem überlangen Tick erscheint
eine Fehlerlücke statt einer RUN-Probe in der Signalaufzeichnung.

**Grenze:** Kein unabhängiger Hardware-Watchdog. Der Prozess muss noch
laufen und die Simulatorsperre freigeben. Ein festhängender Tick kann
auch STOP blockieren. Eine Fristüberschreitung macht bereits übernommene
RETAIN-Werte nicht rückgängig. Prüfung und Übertragung sind nicht atomar;
bereits begonnene Schreibvorgänge können noch alte Daten liefern.
Keine Auswirkung auf Live oder PROFIBUS-DP.

Offline prüfen, ohne Listener oder Bus:

```sh
python3 -B -m unittest tests.services.test_simulator_watch tests.monitoring.test_trace tests.monitoring.test_events tests.services.test_hmi_service
```

Beispiel mit kontrollierter Uhr: S5.I0 → S5.Q0, vor dem Ausfall IW/QW
1/1, ab der Grenze keine aktuelle Freigabe, nach der Rückkehr STOP 1/0.
Erst ein neuer RUN-Auftrag und ein erfolgreicher Tick ergeben wieder 1/1.
Der native Test erfordert den [lokalen Rust-Bau](docs/RUST.md#bauen-und-prüfen).

## Simulator lokal über Modbus TCP auslesen

Der Modbus-TCP-Adapter ist standardmäßig vollständig aus. Er lässt sich nur
für den lokalen Simulator auf `127.0.0.1` mit einem ausdrücklich gewählten
Port und einzelnen Stationsfreigaben einschalten. **FC04** liest gehaltene
Eingangswörter (`IW`) und Sollausgangswörter (`QW`), keine physische Rückmeldung;
Schreibfunktionen, Live, PROFIBUS-DP und Hardware werden nicht unterstützt.
Siehe [Startoptionen, Registerbelegung, Klartextgrenzen und Offline-Testvektoren](docs/MODBUS.md).
Optional verarbeitet ein [lokal gebauter Rust-Codec](docs/MODBUS.md#optionaler-rust-codec)
die Telegramme. `--rust-modbus` ersetzt keine Port- oder Stationsfreigabe.
Erkennt der Adapter [vor der FC04-Datenantwort](docs/MODBUS.md#letzte-prüfung-vor-der-fc04-datenantwort)
einen STOP oder Projektwechsel seit dem Abbild, verwirft er die Antwort
und schließt die Verbindung. Das gilt auch bei einem Wechsel während
der letzten Zeitprüfung. Bereits begonnene Ausgaben sind nicht widerrufbar.
Für die Modbus-Offline-Prüfung gezielt
`python3 -B -m unittest tests.protocols.test_modbus_read tests.protocols.test_modbus_service tests.native.test_rust_modbus` ausführen.
Die manuelle Verbindung wurde nicht erprobt; echte TCP-Interoperabilität ist
nicht nachgewiesen.

## Simulator-Stationswörter lokal per MQTT veröffentlichen

Der MQTT-3.1.1-Client ist standardmäßig vollständig aus. Er veröffentlicht
nur beim exakten Simulator-Bind `127.0.0.1`, mit `--local-mqtt-port PORT`
und mindestens einer ausdrücklichen Freigabe `--mqtt-station ADRESSE`.
Er sendet nur simulierte Eingangs- und Sollausgangswörter an einen separat
vertrauenswürdig konfigurierten rein lokalen Testbroker ohne Bridges.
Klartext, keine Steuerung, keine Zustellgarantie und keine Live-, DP- oder
Hardwarefreigabe. Bei STOP oder Projektwechsel während der
[abschließenden Prüfung](docs/MQTT.md#welche-probe-darf-gesendet-werden)
verwirft der Simulator die alte Probe. Siehe
[Startoptionen, Datenformat und Protokollbelege](docs/MQTT.md).
Mit `--rust-mqtt` kann der freigegebene Adapter das
[PUBLISH-Paket in Rust bilden](docs/MQTT.md#optionaler-rust-encoder).
Offline-Prüfung ohne echte Sockets:
`python3 -B -m unittest tests.protocols.test_mqtt_publish tests.protocols.test_mqtt_service tests.native.test_rust_mqtt`.

## Simulator-Stationswörter lokal über OPC UA lesen

Der OPC-UA-Server ist standardmäßig vollständig aus. Er benötigt beim
Simulator-Bind `127.0.0.1` sowohl `--local-opcua-port PORT` als auch mindestens
ein `--opcua-station ADRESSE`. Nur dieser getrennte Worker benötigt Python ab
3.11 und separat bereitgestelltes `asyncua==3.0.1`; der Grundbetrieb bleibt
bei Python ab 3.9 und Standardbibliothek. Das anonyme, unverschlüsselte
Loopback-Leselabor bietet je freigegebener Station ein simuliertes
Eingangswort (`IW`) und Sollausgangswort (`QW`), keine physische Rückmeldung
und keinen Zugriff auf Live, PROFIBUS-DP oder Hardware.
Bei [STOP oder Projektwechsel während der Ausgabe](docs/OPCUA.md#stop-während-einer-aktualisierung)
verwirft der Adapter die überholte Runde. Bereits laufende SDK-Aufrufe
lassen sich nicht zurücknehmen. Siehe [Startoptionen, Knoten und Bedienfolge](docs/OPCUA.md).
Die gezielte Offline-Prüfung mit In-Memory-Doubles lautet
`python3 -B -m unittest tests.protocols.test_opcua_read tests.protocols.test_opcua_service`. Echte
SDK-Ausführung und Interoperabilität sind nicht nachgewiesen.

## Simulatorprojekte offline versionieren

Mit `project_versions.py` lokale Stände gültiger Simulatorprojekte (V1–V5)
speichern, auflisten, prüfen und eine ausdrücklich gewählte Revision bytegleich
in einen neuen Ordner wiederherstellen. Kein Server, kein RUN, kein Zugriff auf
Master 2 oder PROFIBUS-DP. Archive und wiederhergestellte Projektdateien sind
Klartext: nicht hochladen. Siehe [Befehle, Offline-Beispiel und Grenzen](docs/PROJEKTVERSIONEN.md).
ET-200L-Mischprofile lassen sich mit `--mischprofil` in einem
[eigenen Archiv](docs/PROJEKTVERSIONEN.md#eigenes-archiv-für-mischprofile)
versionieren und bytegleich zurückholen. Keine automatische Übernahme.
Für [V2-Projekt, Kanaldatei und übersetztes Mischprofil als Einheit](docs/PROJEKTVERSIONEN.md#v2-mischpaket-gemeinsam-sichern)
`--mischpaket` statt `--mischprofil` verwenden. Das Ziel muss der bytegleiche
Export sein. Die Wiederherstellung legt einen neuen Ordner an.
Für [KOP V3 und FUP V4 mit Kanaldatei und ST-Export](docs/PROJEKTVERSIONEN.md#kop--und-fup-pakete-gemeinsam-sichern)
gibt es getrennte Archive mit `--kop-paket` und `--fup-paket`. Die statische
Prüfung startet keinen Scan und ersetzt nicht den Signalbildvergleich.
Für [SFC V5 mit E/A-Zuordnung](docs/PROJEKTVERSIONEN.md#sfc-und-kanaldatei-gemeinsam-sichern)
sichert `--sfc-paar` die Schrittkette und die Kanaldatei gemeinsam.
Kein ST-Export, keine Übertragung, kein Wiederanlauf.
Mit `--bedienprojekt` lassen sich [ST-Projekt, HMI-Bild und Rezepte gemeinsam
sichern und wiederherstellen](docs/PROJEKTVERSIONEN.md#bedienprojekt-mit-hmi-bild-und-rezepten).
Diese Option prüft die Projektbindung mit den lokalen Browsermodellen
und benötigt zusätzlich Node.js ab 22.

## Ein ST-Programm ausprobieren

In STOP dieses Programm in das ST-Arbeitsblatt übernehmen und speichern. Ist ein
Grafikprojekt geöffnet, zuerst bewusst **Zu ST wechseln** wählen:

    S5.Q0 := S5.I0;
    S6.Q1 := NOT S5.I0;

RUN wählen und den simulierten Eingang S5.I0 umschalten. Im nächsten Zyklus
folgt S5.Q0 dem Eingang, S6.Q1 verhält sich umgekehrt. STOP setzt alle
Sollausgänge auf null. Der Simulator ruft `Runtime.tick()` auch in STOP auf:
Der Hintergrundthread wartet zwischen den Durchläufen etwa 50 ms, unabhängig
von geöffneten Browsern. Das ist kein garantierter 50-ms-Takt.

Der Editor unterstützt boolesche Zuweisungen mit Semikolon, Eingänge I0–I15,
Ausgänge Q0–Q15, TRUE, FALSE, NOT, AND, XOR, OR, Klammern und Kommentare
wie `(* Freigabe *)`. Beispiel: `S6.Q0 := S5.I0 AND NOT S6.I1;`.
Das ist **kein vollständiges IEC‑61131‑3‑ST**.
Der grafische Logik-Assistent verknüpft zwei Eingänge mit einem Gatter,
zeigt die Vorschau und fügt die daraus erzeugte Anweisung ausschließlich
dem Entwurf hinzu. Er startet keine Steuerung.

## Ganzzahlige Analogwerte im ST-Simulator ausprobieren

In **STOP** [`examples/analogwert.json`](examples/analogwert.json) als
JSON-Entwurf importieren, **ST prüfen**, **Projekt speichern** und **RUN**
wählen. Im E/A-Monitor an Station 5 nur `I10` einschalten: Das gehaltene
Eingangswort `1024` ergibt nach dem nächsten bestätigten Scan den Skalenwert
`60` als Sollausgangswort an Station 6 und setzt `Q0` an Station 9.
`STD.SCALE_U16` arbeitet ganzzahlig; hier bedeutet `60` beispielsweise
`0,60 %`. Nur für das erweiterte ST-Simulatorprofil, keine Messhardware,
physische Rückmeldung oder DP-/Live-/Prüfstandsfreigabe. Siehe
[Bitfolge, Syntaxgrenzen und Offline-Referenzprobe](docs/ANALOGWERTE.md).

## Ganzzahligen PID-Regler im ST-Simulator ausprobieren

In **STOP** [`examples/regler.json`](examples/regler.json) als JSON-Entwurf
importieren, **ST prüfen** und **Projekt speichern**. Im **E/A-Monitor** an
Station 5 nur `I12` einschalten (`S5.IW = 4096`). `S9.I0` auf 0 stellen,
**RUN** wählen und auf `REGLER.ARMED = TRUE` unter **Beobachtung · Lokale
Werte** warten. Erst dann `S9.I0` einschalten und halten: `S6.QW` zeigt das
simulierte Stellwort, `S9.Q0` bis `Q2` melden `VALID`, `LIMIT` und `FAULT`.
Nach STOP oder einer Reglerstörung genügt ein gehaltenes `EN = TRUE` nicht
für den Wiederanlauf. Siehe [Bedienprobe und zeitgenaue Offline-Referenzfolge](docs/PID.md).
Nur für das erweiterte ST-Simulatorprofil; keine Anlagenfreigabe und kein
Einsatz in DP, Live-Betrieb oder am Prüfstand.

## PID mit eigener Störmeldung ausprobieren

In **STOP** [reglermeldung.json](examples/reglermeldung.json) importieren,
**ST prüfen** und **Projekt speichern**. Diese Variante hat eine andere
Belegung von S9 als das vorige Beispiel. Sie läuft nur im Simulator.

1. Nur `S5.I12` setzen (4096), `S9.I0` und `S9.I1` aus. **RUN** wählen,
   auf `REGLER.ARMED` warten und dann mit `S9.I0` starten. `S9.Q0` meldet
   einen gültigen Reglerausgang. `S6.QW` enthält den Stellwert.
2. Zusätzlich `S5.I13` setzen (12288, außerhalb von 0 bis 10000).
   Das Stellwort fällt auf 0. Der eigene FB speichert die Störung in
   `MELDUNG.AKTIV` (`S9.Q1`). Er sperrt ab dem nächsten Scan die Freigabe.
   Dann erlischt `REGLER.FAULT`, die Meldung bleibt. Der Flankenimpuls
   `S9.Q2` dauert nur einen Scan und kann im Browser unsichtbar bleiben.
3. `S5.I13` ausschalten. Bei weiter gesetztem Start löscht `S9.I1` die
   Meldung nicht. Quittierung wieder aus, Start aus, danach `S9.I1`
   einschalten: Bei gültiger Messung erlischt die Meldung. Quittierung
   ausschalten, dann erneut starten. Die Quittierung ist pegelgesteuert.
   **STOP** löscht auch den Meldespeicher. Er ist weder remanent noch
   eine unabhängige Abschaltung.

Referenz mit genau 100 ms zwischen Scans (nicht durch Klicktempo erzeugen):

| Scan | S5.IW | S9.IW | S6.QW | S9.QW |
|---:|---:|---:|---:|---:|
| 1 | 1000 | 0 | 0 | 0 |
| 2 | 1000 | 1 | 4000 | 1 |
| 3 | 2000 | 1 | 3050 | 1 |
| 4 | 12000 | 1 | 0 | 6 |
| 5 | 1000 | 3 | 0 | 2 |
| 6 | 1000 | 2 | 0 | 0 |
| 7 | 1000 | 1 | 4000 | 1 |

Nach dem [lokalen Rust-Bau](docs/RUST.md) prüft
`python3 -B -m unittest -v -k test_pou_example tests.native.test_rust_analog`
diese Folge mit beiden Kernen. Ohne die Bibliothek wird der Test übersprungen.

## Simulator-Signalaufzeichnung ausprobieren

Im Simulator **Signalaufzeichnung** öffnen, eine bestätigte Station wählen
und **Aufzeichnung abrufen** klicken. Standardmäßig erscheinen `I0` und `Q0`;
über die **Tick**-Auswahl lässt sich jeder Wert genau ablesen. Der Abruf zeigt
nur eine historische Momentaufnahme: Der Simulator hält die letzten bis zu
512 Ticks (auch STOP und Fehlerlücken) im RAM fest, unabhängig vom Browser.
Ein Abruf startet keinen Tick. `Q` bezeichnet einen simulierten Sollausgang,
keine physische Rückmeldung. Die Zyklusstatistik vor dem Diagramm folgt dem
gewählten Zeitfenster und zeigt Minimum, Mittel und Maximum der gemessenen
RUN-Startabstände (Zeitstempel mit µs-Auflösung), getrennt von der Live-Statistik.
Die Zahl der Abstände über 100 ms ist rein informativ, kein Watchdog und keine
harte Frist. Siehe [Bedienung, API und reproduzierbare Referenzfolgen](docs/AUFZEICHNUNG.md).

## Simulator-Fehlerhistorie ansehen

Im Simulator **Fehlerhistorie → Historie abrufen** wählen. Die Anzeige ist
eine historische Momentaufnahme des geladenen Projekts, keine aktuelle
Diagnose. Der Server sammelt bis zu 128 Scanfehler, Moduswechsel und
Wiederkehrereignisse insgesamt im RAM, auch ohne geöffneten Browser. Die
Ereignisnummer bestimmt die Reihenfolge; in der Liste steht das neueste
Ereignis zuerst. Der Abruf schaltet nichts. Ein neuer RUN-Befehl ist noch
keine Wiederkehr: Erst ein erfolgreicher RUN-Zyklus nach einem Fehler zählt.
Siehe [Bedienung, API und Offline-Referenzfolge](docs/FEHLERHISTORIE.md).

## Lokale Simulator-Alarme anzeigen

Standardmäßig aus: Beim Start mit `--bind 127.0.0.1 --local-alarms` zeigt
**Alarme** Scanfehler des installierten Simulatorstands im bestehenden Statuspoll.
Quittieren markiert nur das gewählte Vorkommnis als bearbeitet; es behebt die
Störung nicht und startet nichts. Nicht für LAN, Live oder Hardware.
Siehe [Bedienung, Grenzen und Offline-Nachweis](docs/ALARME.md).

## Kontaktplan (KOP) ausprobieren

In **STOP** [`examples/kontaktplan.json`](examples/kontaktplan.json) über
**JSON als Entwurf importieren** öffnen. **KOP prüfen**, **Projekt speichern**
und **RUN (Start)** wählen. Im **E/A-Monitor** an **Station 5** schaltet `Start`
mit `Freigabe` oder `Hand` die `Lampe` ein, solange `Sperre` aus ist. **STOP**
setzt alle simulierten Sollausgänge auf 0.

V3 ist das erste ausführbare KOP-Profil: Kontakte und Endspulen werden direkt
aus dem strukturierten Graphen ausgewertet, ohne ST-Parallelquelle. Für den
Nachbau **Neuer Kontaktplan** wählen und Kontakte aus der **Kontaktpalette** auf
**+** ziehen oder Kontaktart und **+** nacheinander anklicken. V1 und V2 bleiben
ST-Projekte; KOP läuft nur im Simulator, nicht auf dem Prüfstand oder in der
DP-CLI. Siehe [KOP: Nachbau, Signalfolge, Austauschformat und Fehlergrenzen](docs/KOP.md).
Separat lässt sich ein [Kontaktplan als Mischprofil prüfen](docs/PROFIBUS.md#kontaktplan-als-mischprofil-prüfen):
Mit einer expliziten Kanaldatei vergleicht `profile_map.py --kop` alle
Eingangsbilder von bis zu zwölf Eingängen mit einem eigenen ST-Ziel.
Kein automatischer Export und keine Gerätefreigabe.

## Funktionsplan (FUP) ausprobieren

In **STOP** [`examples/funktionsplan.json`](examples/funktionsplan.json) über
**JSON als Entwurf importieren** öffnen, **FUP prüfen**, **Projekt speichern**
und **RUN (Start)** wählen. Im **E/A-Monitor** an **Station 5** folgt `Lampe`
(`Q0`) bei `Wahl = 1` dem Eingang `Links`, sonst dem Eingang `Rechts`.
**STOP** setzt alle simulierten Sollausgänge auf 0.

V4 führt ausschließlich den FUP-Graphen aus, ohne ST-Parallelquelle. Für den
Nachbau **Neuer Funktionsplan** wählen, Blöcke auf das Raster setzen und die
Ausgänge mit den Zielpins verbinden. Unfertige, strukturell gültige Pläne
können als Entwurf exportiert und erneut importiert, aber nicht gespeichert
oder ausgeführt werden. Auch ansonsten gültige Symbolzeilen mit Bezug auf
entfernte Stationen bleiben im lokalen V4-JSON-Entwurf unverändert erhalten.
Solche verwaisten Referenzen machen den Entwurf ungültig; er lässt sich
weder speichern noch in RUN ausführen. FUP läuft nur im Simulator. Siehe [FUP: grafischer Nachbau,
Wahrheitstabelle, Diagnose und API](docs/FUP.md).

Separat lässt sich ein [Funktionsplan als Mischprofil prüfen](docs/PROFIBUS.md#funktionsplan-als-mischprofil-prüfen):
`python3 -B profile_map.py --fup examples/funktionsplan.json examples/funktionsplan.kanaele.json`
vergleicht alle acht Bilder des Beispiels mit einem ausdrücklich zugeordneten
ST-Ziel. Kein Start, keine Übernahme und kein Buszugriff.

### Online-Stromfluss im Projekteditor

In **RUN** zeigen KOP und FUP den letzten bestätigten Simulator-Scan mit Scan-Nr.,
Legende und BOOL-Werten. Nach einem Klick im **E/A-Monitor** auf den nächsten
bestätigten Scan warten: Der Plan zeichnet nicht aus den aktuellen Eingängen
nach. **Kein aktueller Stromfluss** bedeutet, dass keine frische Probe vorliegt,
nicht dass alle Signale `FALSE` sind. Die Anzeige ist weder eine physische
Rückmeldung noch ein vollständiges Recording. Siehe [Bedienung, Referenzfolgen
und GET-Frist](docs/STROMFLUSS.md).

## Schrittkette (SFC) ausprobieren

In **STOP** [`examples/schrittkette.json`](examples/schrittkette.json) über
**JSON als Entwurf importieren** öffnen, **SFC prüfen** und **Projekt speichern**.
Im **E/A-Monitor** an **Station 5** vor **RUN (Start)** `Weiter` (`I1`) und
`Reset` (`I2`) ausschalten. Mit `Wahl` (`I0`) an startet die Kette über
`Linksweg` (`Q0`), mit `Wahl` aus über `Rechtsweg` (`Q1`). Erst bei `Weiter = 1`
folgt `Ende` (`Q2`). `Reset = 1` führt von dort zu `Start` zurück, der die
Wahl neu auswertet. **STOP** setzt alle Sollausgänge sofort auf 0 und die
Kette auf den Initialschritt zurück; kein automatischer Wiederanlauf.

V5 führt nur den Graphen aus, höchstens einen Übergang pro Scan. Der Editor
unterscheidet den für die Ausgänge **ausgewerteten** Schritt vom Schritt für
den **Folgezyklus**; die Browseranzeige kann Übergangsscans überspringen.
SFC steuert keine realen Ausgänge. Siehe [SFC: grafischer Nachbau, Signalfolge,
Diagnose und API](docs/SFC.md). Mit `sfc_profile.py` lässt sich dieselbe Kette
[offline mit Mischprofilkanälen erproben](docs/SFC.md#sfc-mit-mischprofilkanälen-erproben):
pro Eingangsbild ausgeführter Schritt, Folgeschritt und berechnete Zielwörter.
Auch bei unverändertem Schritt prüft die Probe genau eine Scanübernahme
je Bild und das letzte Eingangsabbild beim STOP. Für einzeln eintreffende
Bilder hält der [SFC-Speicheradapter](docs/SFC.md#einzelbilder-am-speicheradapter)
den Schritt bis zum nächsten Aufruf. Ergebnisse erst nach STOP und
vollständigem Abschluss. Der [Mischprofil-Nullversuch](docs/PROFIBUS.md#sfc-nebenrechnung-im-nullversuch)
kann mit `--sfc-probe` zusätzlich dieselben bestätigten Eingänge auswerten.
Alternativ prüft [`--timer-probe`](docs/PROFIBUS.md#timer-nebenrechnung-im-nullversuch)
eine direkte TON-, TOF- oder TP-Strecke. Für ein ganzes symbolisches
V2-ST-Original mit Kanaldatei gibt es [`--ea-probe`](docs/PROFIBUS.md#v2-originalpaar-im-nullversuch).
Nur eine Nebenrechnung wählen. Keine ST-Übersetzung, zusätzlichen
Telegramme oder Busfreigabe.

## Scan-Kern offline ausprobieren

`Runtime` synchronisiert Zugriffe nicht intern. Der Aufrufer muss
konkurrierende Zugriffe auf dieselbe Instanz extern synchronisieren,
einschließlich lesender Zugriffe wie `state()`.

`Runtime.scan(input_words, *, now_ns=None)` erwartet ein vollständiges
Eingangsabbild als Mapping von Stationsadresse zu 16-Bit-Wort, mit genau den
konfigurierten Adressen, auch unbenutzten. Adressen und Wörter müssen vom
Typ `int` sein, nicht `bool`; Wörter liegen zwischen 0 und 65535. Bit 0 ist
I0 bzw. Q0.
Der Scan kopiert das Eingangsabbild und berechnet in RUN die Sollausgänge
neu aus diesem Abbild; nicht zugewiesene Bits bleiben null. In STOP wird
keine Programmlogik (ST, KOP, FUP oder SFC) ausgeführt. Gültige Eingänge werden
trotzdem übernommen und alle Sollausgänge bleiben null. Erst bei Erfolg werden
die neuen Abbilder und die berechneten Zustände (etwa der SFC-Folgeschritt
oder der PID-Folgezustand) übernommen; der Rückgabewert ist eine separate
Kopie des Ausgangsabbilds. Beim optionalen Rust-Kern prüft die Runtime
[das vollständige Ausgangsabbild](docs/RUST.md#ausgangsabbild-vor-der-übernahme-prüfen)
nach der Auswertung und vor der Übernahme. Für die feste SFC-Tabelle
prüft sie jedes Schrittbild bereits in STOP und verwendet in RUN nur
Kopien der geprüften Bilder. Ein ungültiges dynamisches Ergebnis verwirft
den ganzen Scan, auch die noch nicht übernommenen RETAIN-Änderungen.

Ohne `now_ns` liest der Kern am Scanbeginn die monotone Uhr (`monotonic_ns`
standardmäßig). Explizite Zeiten sind nichtnegative `int`-Nanosekunden und
umgehen den Uhrabruf. In RUN darf die Zeit gleich bleiben, aber nicht
zurücklaufen; STOP setzt die RUN-Zeitbasis zurück. Der Zeitwert löst keinen
Takt aus und überwacht keine allgemeine Scanfrist. `STD.PID_U16` wertet den
Abstand zur letzten Rechnung erst im Scan aus. `cycle_ms` zeigt die per `perf_counter`
gemessene Dauer des letzten erfolgreichen Scans in Millisekunden, nicht den
Abstand zwischen Scans oder eine Buslaufzeit. Fehlgeschlagene Scans ändern
den Wert nicht; vor dem ersten erfolgreichen Scan ist er `0.0`.

Bei einem Abbild-, Uhr- oder Auswertungsfehler meldet `scan()` einen
`ScanError`, verwirft das neue Abbild, behält die bisherigen Eingänge und
setzt den Modus auf STOP und alle Sollausgänge auf null. Ein reentranter
`set_mode("STOP")`-Aufruf während der Auswertung verwirft den laufenden Scan
ebenfalls mit `ScanError`, auch wenn noch vor Scanende wieder RUN gesetzt
wurde. `tick()` nutzt
denselben Kern mit den simulierten Eingängen; ein Scanfehler beendet nicht
den Hintergrundtakt und löst keinen automatischen Wiederanlauf aus.

Im Projektverzeichnis, ohne Server, Netzwerk, Geräte oder Zusatzpakete:

```sh
python3 -B - <<'PY'
from runtime import Runtime, ScanError

rt = Runtime((5, 6))
rt.set_program("S5.Q0 := S6.I0;")
rt.set_mode("RUN")
assert rt.scan({5: 0, 6: 1}, now_ns=10) == {5: 1, 6: 0}
try:
    rt.scan({5: 1, 6: 0}, now_ns=9)  # rückläufig in RUN
except ScanError:
    state = rt.state()
    assert state["mode"] == "STOP" and state["scan_error"]
    assert [(s["inputs"], s["outputs"]) for s in state["stations"]] == [(0, 0), (1, 0)]
else:
    raise AssertionError("ScanError erwartet")
assert rt.scan({5: 1, 6: 1}, now_ns=0) == {5: 0, 6: 0}
assert "scan_error" in rt.state()  # gültiger STOP-Scan löscht die Meldung nicht
rt.set_mode("RUN")
assert "scan_error" not in rt.state()
assert rt.scan({5: 0, 6: 1}, now_ns=0) == {5: 1, 6: 0}
print("OK: RUN, Scanfehler, STOP und erneuter RUN")
PY
```

## ST-Projekt zyklisch ohne Browser ausführen

[st_cycle.py](st_cycle.py) führt **ein V1- oder V2-Projekt** direkt auf
dem gemeinsamen Kern aus, ohne Server oder PROFIBUS. Es gibt keine
Mischprofilübersetzung. Zwischen den Scans bleiben Merker, eigene FBs,
Flanken und Timer im Arbeitsspeicher erhalten. Jeder neue Aufruf beginnt
mit den deklarierten Startwerten. Ohne [ausdrückliche RETAIN-Wahl](#st-mit-retain-kalt-oder-warm-starten)
sind Projekte mit `VAR RETAIN` gesperrt; es wird kein Remanenzstand gelesen,
verworfen oder angelegt.

### Beispiel mit Speicher-FB, TON und positiver Flanke

1. Im Projektverzeichnis die gewünschte Datei prüfen, den Sollwert der
   **unveränderten Datei** festhalten und den Lauf in STOP öffnen:

   ```sh
   sha256sum examples/zeitfreigabe.json
   python3 -B st_cycle.py examples/zeitfreigabe.json
   ```

2. Stationsliste und angezeigte SHA-256 mit dem erwarteten Stand vergleichen.
   Für die mitgelieferte Version von [zeitfreigabe.json](examples/zeitfreigabe.json)
   lautet der Startbefehl:

   ```text
   takt-start 857939f2210edd94ef542c841c2e2ca7765c2c3a642aa74ab9ecbf76dcab1f36 100 4
   ```

3. **Speicher bereit** abwarten. `bild S5:0100` eingeben, mit Enter
   abschließen und keine weiteren Eingaben senden. Der erste Scan startet
   sofort, die übrigen drei im 100-ms-Raster. Das Bild bleibt gültig.
   Erwartete berechnete S5-Wörter: **1 → 7 → 3 → 3**. Q0 ist die
   gespeicherte Freigabe. Q1 wird nach Ablauf der 20 ms im zweiten Scan
   wahr, Q2 nur im Scan der positiven Flanke.
4. Nur die vollständige Ausgabe bis **Speicherlauf beendet · Kern-STOP ·
   alle Sollwörter 0** und Exit 0 zusammen bestätigen den Abschluss.
   Ein neuer Aufruf mit demselben Startbefehl und `bild S5:0000` ergibt
   **0 → 0 → 0 → 0**, keine gespeicherte Freigabe.

Für V2 dasselbe mit [einschaltzeit.json](examples/einschaltzeit.json),
der **zugehörigen** SHA-256, 100 ms und vier Scans ausprobieren.
`bild S5:0100` setzt den symbolischen Eingang Start. Der 60-ms-TON
liefert bei diesen Scanabständen **0 → 1 → 1 → 1**. Die Zeitbasis sind
die tatsächlichen monotonen Scanstarts, nicht die Nummer des Scans.

### Grenzen des ST-Speicherlaufs

- `takt-start SHA256 TAKT_MS ANZAHL`: 64 kleine Hexzeichen, 10–1000 ms,
  2–256 Scans, insgesamt unter 60 s ab Bereitschaft. Pro `bild` alle
  Stationen angeben, je zwei Hexbytes mit dem niederwertigen Byte zuerst
  (I0: `0100`, I15: `0080`). Keine 32-Bit-Busstationen.
- Mit `stop` vorzeitig beenden. Nach dem ersten Bild höchstens ein
  vollständiger Eingangstausch pro Intervall. Bei EOF, Fehler oder
  verpasstem Takt kein erfolgreicher Bericht und kein Nachholen. Es gelten
  die [Takt- und Eingaberegeln](docs/PROFIBUS.md#zyklischer-speicherlauf-ohne-browser)
  des Speicherbetriebs einschließlich der Grenzen von STOP bei blockierten
  Aufrufen. Linux-Terminal im Zeilenmodus oder eigene Pipe, kein zweiter Leser.
- Bis 64 KiB, reguläre Datei ohne symbolischen Link am Endpunkt.
  Die Originalbytes werden bei Bestätigung und vor dem ersten Scan erneut
  verglichen. Kein atomarer Dateischnappschuss und kein Herkunftsnachweis.
  Danach zählt nur das RAM-Projekt. Änderungen an der Datei werden im RUN
  nicht übernommen. Weder Datei noch Quellcode können Hardware freigeben.
- Optional `--rust-scan` mit [lokal gebauter Bibliothek](docs/RUST.md).
  Die Bereitschaftsmeldung nennt den gewählten Kern. [Vergleichsmessung](docs/RUST.md#direkter-st-speicherlauf).
  Offline-Prüfung: `python3 -B -m unittest tests.projects.test_st_cycle tests.projects.test_profile_memory`.

### Stationsbild während des Speicherlaufs abfragen

Mit `--taktbild S5` lässt sich zwischen zwei Scans das **zuletzt bestätigte
Bild** von S5 abfragen. Die Station muss im Originalprojekt enthalten sein.
Für ST, KOP, FUP oder SFC ohne RETAIN, direkt oder nach
[Übernahme in den RAM](#taktbild-nach-der-übernahme), nicht am Bus.
Ohne diese Option bleibt `stand` während des Takts ungültig.

```sh
sha256sum examples/zeitfreigabe.json
python3 -B st_cycle.py examples/zeitfreigabe.json --taktbild S5
```

1. Stationsliste und Projekt-SHA prüfen. Mit `takt-start SHA256 1000 20`
   bestätigen (SHA256 durch den geprüften Wert ersetzen).
2. **Speicher bereit** abwarten, dann `bild S5:0100` eingeben. Während der
   20 Scans einmal `stand` senden. Wenn das Bild gehalten wurde, zeigt
   die Meldung IW 1 und je nach Bildnummer Soll-QW 1, 7 oder ab Bild 3
   den Wert 3. Die Zeit in ns zählt ab dem ersten Scan. Bei SFC sind auch
   der ausgeführte und der folgende Schritt angegeben.
3. Mit `stop` beenden oder das reguläre Ende abwarten. Die Meldung ist
   **vorläufig**. Nur den vollständigen Abschlussbericht mit Kern-STOP
   und Exit 0 als Laufergebnis verwenden. Bei Fehlern alle Zwischenstände
   verwerfen. Optional zusätzlich die [Taktspur speichern](#taktspur-nach-stop-speichern).

Pro Intervall ist höchstens eine Abfrage neben einem neuen Eingangsbild
erlaubt. Ein vorgemerktes Bild erscheint erst nach seiner Übernahme.
Eine Anfrage vor dem ersten Bild, eine zweite im selben Intervall oder eine
zu späte Ausgabe bricht den Lauf ab. Die Abfrage verschiebt keine Termine.
Kein weiteres Bild nach dem letzten Scan abfragen.

Voraussetzung ist eine eigene blockierende UTF-8-Standardausgabe an einer
Linux-Pipe oder einem Pseudoterminal (`/dev/pts/…`) mit zugänglichem procfs.
Die Taktmeldung nutzt einen einzelnen nicht blockierenden Schreibversuch
bis 512 Byte. Die reguläre Ausgabe in STOP bleibt blockierend. Empfang und
Darstellung können verspätet sein; die Zeitangabe ist kein Nachweis der
Aktualität beim Lesen. Keine elektrische Rückmeldung. Prozessdaten privat halten.
Offline-Test: `python3 -B -m unittest tests.projects.test_cycle_snapshot`.

### Taktspur nach STOP speichern

Nur beim direkten Aufruf von `st_cycle.py` mit ST V1/V2 oder
[`--grafik` für KOP, FUP oder SFC](#kop-fup-und-sfc-ohne-browser-ausführen),
**ohne RETAIN**. Ohne `--taktspur` entsteht keine Spurdatei.

```sh
ordner=$(mktemp -d) || exit 1
sha256sum examples/zeitfreigabe.json
python3 -B st_cycle.py examples/zeitfreigabe.json --taktspur "$ordner"
```

1. Wie [oben](#beispiel-mit-speicher-fb-ton-und-positiver-flanke) SHA-256
   prüfen und mit `takt-start SHA256 100 4` bestätigen. Nach **Speicher bereit**
   einmal `bild S5:0100` eingeben. Erwartet: vier Bilder mit QW **1, 7, 3, 3**,
   danach getrennt STOP mit QW **0**. Bei Bediener-`stop` zählen nur die bis
   dahin abgeschlossenen Scans. Ohne ersten Scan keine Datei.
2. Nur bei Exit 0, vollständiger STOP-Meldung und **Taktspur gespeichert**
   die Spur verwenden. `sha256sum "$ordner/speicher.taktspur"` mit der
   gemeldeten **Spur**-SHA-256 vergleichen. Die Projekt-SHA-256 steht separat
   in der Datei. Beide Werte belegen weder Herkunft noch Hardwareaktivität.
3. Für einen weiteren Lauf einen neuen privaten Ordner verwenden. Bei
   erneutem Start im selben Ordner bleibt die vorhandene Spur unverändert.
   Bei einem späten Fehler, etwa beim Synchronisieren des Ordners oder
   Schreiben des Berichts, kann die Datei bereits vorliegen. Ziel prüfen;
   nicht als bestätigten Lauf werten.

Die Datei enthält **private Prozessdaten**. Nicht hochladen. Erforderlich:
eigener Ordner mit Modus 0700, kein symbolischer Link am Endpunkt, Linux
mit `O_TMPFILE`, procfs und Hardlinks. Erst nach Kern-STOP schreibt SENTINEL
die Datei (0600). Vor der Veröffentlichung prüft es Projektbytes, STOP-Bild
und Zeitgrenze erneut. Keine Dateiausgabe während RUN, kein automatischer
Neustart. Die 60-s-Grenze gilt auch beim Speichern.

**Datenformat** `sentinel-memory-trace` V1 (UTF-8-JSON, keine Projektdatei):
`language`, `project_sha256`, `addresses`, Sollabstand `period_ns` und geplante
Anzahl `planned`. In `samples` stehen die Wörter `iw` und `qw` in genau dieser
Stationsreihenfolge, bei SFC zusätzlich die Schritt-IDs `executed` und
`following`. `start_ns` ist der an `Runtime.scan()` übergebene monotone
Zeitstempel relativ zum ersten Bild, nicht die Sollzeit oder eine Messung
des Funktionsaufrufs. `stop_qw` enthält die bestätigten Nullwörter ohne
zusätzlichen Messpunkt. Die Sollwerte sind keine physischen Rückmeldungen.
Offline prüfen: `python3 -B -m unittest tests.projects.test_cycle_trace`.

### Taktspur als Zeitdiagramm ansehen

1. [Taktspur speichern](#taktspur-nach-stop-speichern) und die **Spur-SHA-256**
   aus der Zeile „Taktspur gespeichert“ aufbewahren. Nicht die Projekt-SHA
   oder die Prüfsumme einer erst später vorgefundenen Datei verwenden.
2. [web/taktspur.html](web/taktspur.html) im lokalen Projektordner **als
   Datei** öffnen (z. B. in Firefox mit Strg+O). Den Ordner `web/` zusammenlassen.
   Die Seite benötigt JavaScript und WebCrypto, keinen Server. Sie ist nicht
   Teil der Online-Bedienung. Keine privaten Spuren hochladen.
3. **Taktspur wählen** → `speicher.taktspur` bis 512 KiB → die 64 kleinen
   Hexzeichen der Quittung einfügen → **Spur prüfen**. Ein falscher Hash
   oder ein widersprüchliches Format lässt das Diagramm leer.
4. Station und je ein Bit aus IW und Soll-QW wählen. Beim Beispiel
   `zeitfreigabe.json` mit vier Bildern und 100 ms Solltakt zeigt **S5 · Q2**
   den Impuls **0 → 1 → 0 → 0**. Mit **−** und **+** oder dem Regler
   bildweise gehen. Bild 2 zeigt IW 1 und Soll-QW 7. Bei SFC steht zusätzlich
   der ausgeführte Schritt vor dem Pfeil und sein Folgeschritt dahinter.
5. **Auswahl löschen** entfernt die Daten aus der Ansicht, nicht die Datei.

Die horizontale Achse zeigt die gespeicherten Scanzeiten. Min, Mittel und
Max beziehen sich auf die tatsächlichen Startabstände, nicht auf die
Rechenzeit. Bei nur einem Bild gibt es keinen Abstand. Die Linien verbinden
Messpunkte, sie belegen keine Zwischenwerte. STOP steht separat und hat
keinen Zeitstempel. Bei dicht liegenden Punkten zählt die Einzelbildanzeige.

Die Ansicht prüft unter anderem die Taktfenster, die Wortbreiten, das
STOP-Nullbild und den Zusammenhang von SFC-Schritten. Ohne Originalprogramm
prüft sie weder die tatsächlichen Übergangsbedingungen noch die Berechnung
der Sollwerte. Kein Echtheits- oder Hardwarebeleg.
Offline-Test: `node --test tests/web/taktspur.test.cjs`.

### Scanfenster von Originalprojekten

Mit `--rust-takt` prüft Rust zusätzlich, ob Start und Bestätigung jedes
Scans im vorgesehenen Intervall lagen. Dafür die [Bibliothek lokal bauen](docs/RUST.md#bauen-und-prüfen).
Beim [Beispiel mit Speicher-FB](#beispiel-mit-speicher-fb-ton-und-positiver-flanke)
nur den Aufruf ändern:

```sh
python3 -B st_cycle.py examples/zeitfreigabe.json --rust-takt
```

Denselben Hash und Startbefehl verwenden. Bei **Speicher bereit** auf
**Taktprüfung Rust** achten. Mit `bild S5:0100` bleibt die erwartete Folge
bei 100 ms **1 → 7 → 3 → 3**. Fehlerprobe: Bei zweimaligem `--rust-takt`
endet der Aufruf bereits vor dem Dialog mit Exit 2.

Die Option funktioniert auch mit [RETAIN](#st-mit-retain-kalt-oder-warm-starten),
[`--grafik`](#kop-fup-und-sfc-ohne-browser-ausführen),
[`mapped_cycle.py`](#v2-st-direkt-am-gemischten-ea-abbild-prüfen) und
[`cycle_transfer.py`](#originalprojekt-lokal-übertragen-und-im-ram-starten)
einschließlich [V2-Kanalpaar](#st-projekt-und-kanaldatei-gemeinsam-in-den-ram-übertragen).
Sie setzt weder `--rust-scan` noch `--rust-ea` voraus und ändert
keine Übernahme-, Vergleichs- oder Startbefehle. RETAIN bleibt auf den
direkten Dateilauf beschränkt.

Fehlt die Funktion in der Bibliothek, scheitert der Start vor dem
ersten Bild. Ein vorhandener Warmstart-Checkpoint bleibt dann erhalten.
**Nach Verbrauch des Checkpoints** kann ein Taktfehler den Lauf ohne
neuen Checkpoint beenden. Keine Ersatzrechnung, kein Nachholen.
Die Prüfung braucht selbst Zeit und ist kein unabhängiger Watchdog.
[Messungen und Grenzen](docs/RUST.md#taktprüfung-bei-originalprojekten).

### ST mit RETAIN kalt oder warm starten

Für V1/V2 mit `VAR RETAIN` ist **je Aufruf** entweder `--retain kalt`
oder `--retain warm` erforderlich. Kein automatischer Wechsel zwischen
den beiden Betriebsarten. Nicht mit `--grafik` kombinierbar.
Dieser Speicherlauf hat keine Busverbindung. Ein gesetzter Merker kann
schon im **ersten** Scan bei IW=0 einen berechneten Ausgang setzen.

1. Im Projektverzeichnis eine frische, private Arbeitskopie anlegen und
   den SHA-256-Wert der Projektdatei unabhängig prüfen:

   ```sh
   ordner=$(mktemp -d) || exit 1
   cp examples/remanenz.json "$ordner/test.json"
   sha256sum "$ordner/test.json"
   python3 -B st_cycle.py --retain kalt "$ordner/test.json"
   ```

2. Für den Kaltstart darf **kein** `test.json.retain.json` vorhanden sein.
   Im STOP die Stationsliste und den Projektwert abgleichen. Platzhalter
   durch die jeweiligen 64 kleinen Hexzeichen ersetzen:

   ```text
   retain-start kalt PROJEKT_SHA256 100 4
   ```

   Auf **Speicher bereit** warten und `bild S5:0100` eingeben. Keine
   weiteren Eingaben senden. Erwartet: viermal `berechnet=1`.
   Die SHA-256 aus **RETAIN gespeichert** festhalten. Nur mit vollständiger
   STOP-Abschlusszeile und Exit 0 weiterarbeiten.

3. Im selben Verzeichnis und mit derselben Arbeitskopie den gespeicherten
   Wert und den Projektstand vergleichen, dann einen neuen Prozess starten:

   ```sh
   sha256sum "$ordner/test.json" "$ordner/test.json.retain.json"
   python3 -B st_cycle.py --retain warm "$ordner/test.json"
   ```

   ```text
   retain-start warm PROJEKT_SHA256 CHECKPOINT_SHA256 100 4
   ```

   Nach Bereitschaft `bild S5:0000`: viermal 1 ohne Setzeingang.
   In einem weiteren Warmstart mit `bild S5:0200` löschen: viermal 0.
   Danach mit der **neuen** Checkpoint-Prüfsumme und `bild S5:0000`
   erneut starten: viermal 0. Die Prüfsummen vergleichen Dateien, nicht
   deren Herkunft. Ein unveränderter Merkerstand kann denselben Hash ergeben.

**Wann wird gespeichert?** Die CLI nutzt dieselbe Projektsperre und dasselbe
Dateiformat wie der [Simulator](#beispiel-remanenz-mit-setzen-und-rücksetzen).
Nur in einem geschützten lokalen Linux-Verzeichnis arbeiten. Kein gleichzeitiger
Simulator, keine Änderungen an Projekt, Sperrverzeichnis oder Checkpoint.
Ein `stop` vor dem ersten Bild verbraucht und speichert nichts. Erst nach
Bestätigung und gültigem Erstbild wird vor RUN der Warmstand einmalig geladen
und verbraucht. Fehler danach, auch ein Abbruch vor dem ersten abgeschlossenen
Scan, können **ohne nutzbaren Checkpoint** enden.

Nach mindestens einem Scan und geordnetem STOP (Anzahl erreicht oder
`stop`) werden nur die deklarierten RETAIN-Werte gespeichert und
zurückgelesen. STOP setzt die übrigen Variablen auf Startwerte und Q auf 0.
Die Projektbytes müssen auch beim Speichern noch übereinstimmen. Bei
Zeitüberschreitung, spätem Schreib- oder Ausgabefehler kann bereits eine
Datei vorliegen. Nichts automatisch wiederholen, löschen oder überschreiben;
bei gestoppten Prozessen den Dateistand und ggf. die gemeldete Recoverydatei
prüfen. Keine Stromausfallgarantie. Die [Zeitgrenzen](#grenzen-des-st-speicherlaufs)
umfassen das Laden beim Erstbild und das Speichern, unterbrechen aber keine
blockierten Systemaufrufe.

Prüfung: `python3 -B -m unittest tests.projects.test_retain_cycle tests.projects.test_retain_store tests.projects.test_retain_service`.
[Messung mit und ohne nativen Kern](docs/RUST.md#st-warmstart-mit-retain).

## KOP, FUP und SFC ohne Browser ausführen

`st_cycle.py --grafik SPRACHE PROJEKT` lädt den **Originalgraphen** auf
dem gemeinsamen Simulatorkern. Keine ST-Übersetzung, keine Kanaldatei,
kein PROFIBUS. Der Schalter und der Startbefehl müssen zur gespeicherten
Sprache passen. Ohne `--grafik` bleibt der Aufruf ausschließlich für ST.

| Sprache | Datei | Erstes Bild | Vier berechnete S5-Wörter |
|---|---|---|---|
| KOP (V3) | [kontaktplan.json](examples/kontaktplan.json) | `bild S5:0300` | 1 → 1 → 1 → 1 |
| FUP (V4) | [funktionsplan.json](examples/funktionsplan.json) | `bild S5:0400` | 1 → 1 → 1 → 1 |
| SFC (V5) | [schrittkette.json](examples/schrittkette.json) | `bild S5:0300` | 0 → 1 → 4 → 4 |
| SFC (V5) | dieselbe Datei, neuer Aufruf | `bild S5:0200` | 0 → 2 → 4 → 4 |

1. Gewünschte Projektdatei und deren SHA-256 prüfen. Für die Schrittkette:

   ```sh
   sha256sum examples/schrittkette.json
   python3 -B st_cycle.py --grafik SFC examples/schrittkette.json
   ```

2. Sprache, Stationen und Dateiprüfsumme abgleichen. Dann
   `grafik-start SPRACHE SHA256 TAKT_MS ANZAHL` eingeben.
   Für die unveränderte Beispielkette:

   ```text
   grafik-start SFC f38e153fe9e3bb27b40ffa650dc8b72eaac4393d94648329ecfa5366b05e7c80 100 4
   ```

3. **Speicher bereit** abwarten, das erste Bild aus der Tabelle mit Enter
   senden und bis zum automatischen STOP keine weitere Eingabe machen.
   Bei KOP und FUP die jeweilige Sprache, Datei und SHA-256 einsetzen.
   KOP: `0500` wählt den parallelen Handzweig, `0f00` sperrt beide Zweige.
   FUP: `0300` wählt den aktiven linken Eingang, bei `0500` bleibt Q0 aus.
4. Bei SFC zeigt jede Zeile den **ausgeführten** und den **nächsten**
   Schritt. Im ersten Scan von `0300` sind Wahl und Weiter bereits wahr.
   Trotzdem wechselt die Kette nur von 1 nach 2. Die Aktion von Schritt 2
   erscheint erst im zweiten Scan, während dieser schon nach 4 verzweigt.
   Ein neuer Aufruf beginnt wieder mit Schritt 1.

Ein neues vollständiges `bild` wirkt frühestens im nächsten Scan.
`stop` beendet vorzeitig. Es gelten dieselben [Takt-, Datei- und
STOP-Grenzen](#grenzen-des-st-speicherlaufs) wie bei direktem ST.
Ergebnisse nur nach bestätigtem Kern-STOP, vollständiger Abschlusszeile
und Exit 0 verwenden. Optional `--rust-scan`: KOP/FUP wählen abhängig vom
Plan; SFC benötigt dann eine im STOP von Rust erzeugte und geprüfte
Schritttabelle. [`--rust-takt`](#scanfenster-von-originalprojekten) ist
unabhängig davon wählbar. Kein Aufruf eines Busadapters.

Prüfung: `python3 -B -m unittest tests.projects.test_graph_cycle tests.projects.test_st_cycle`
mit lokaler [Rust-Bibliothek](docs/RUST.md#direkter-grafikspeicherlauf).

## Originalprojekt lokal übertragen und im RAM starten

[cycle_transfer.py](cycle_transfer.py) nimmt genau **ein** Originalprojekt
in STOP an. Es gibt keine automatische Übernahme, keinen automatischen RUN
und keine Speicherung über das Prozessende hinaus. Der Sender läuft lokal
in einem eigenen Prozess. Kein Zugriff auf Raspberry Pi, Netzwerk oder Bus.
Für das direkte Öffnen einer Datei gibt es weiterhin
[st_cycle.py](#st-projekt-zyklisch-ohne-browser-ausführen).

1. Auf dem gleichen Linux-Rechner im vertrauenswürdigen Programmverzeichnis
   den [Rust-Sender bauen](docs/RUST.md#lokaler-v2-projektkanal). Die
   gewünschte Datei prüfen und **deren** SHA-256 unabhängig festhalten.
   Beispiel mit [Zeitfreigabe](examples/zeitfreigabe.json):

   ```sh
   sha256sum examples/zeitfreigabe.json
   python3 -B cycle_transfer.py ST PROJEKT_SHA256 examples/zeitfreigabe.json
   ```

   `PROJEKT_SHA256` durch 64 kleine Hexzeichen ersetzen. Für V1/V2
   `ST`, für [V3–V5](#kop-fup-und-sfc-ohne-browser-ausführen) entsprechend
   `KOP`, `FUP` oder `SFC` und die jeweilige Datei verwenden.
   `VAR RETAIN` nur im [dateigebundenen Betrieb](#st-mit-retain-kalt-oder-warm-starten),
   keine Checkpoints, Mischprofile oder Revisionsarchive über diesen Eingang.
2. Empfangsmeldung, Sprache, Stationen und Prüfsumme abgleichen.
   Erst dann `uebernehmen ANGEBOT` mit der angezeigten Kennung eingeben.
   Bis dahin muss die Originaldatei unverändert verfügbar bleiben.
   Die übernommene Kopie bekommt eine eigene RAM-ID und bleibt in STOP.
3. `stand` zeigt den RAM-Stand. Mit der RAM-ID und dem Pfad der gewünschten
   Offline-Datei vergleichen, z. B. `vergleichen ID examples/zeitfreigabe.json`.
   Auch abweichende Leerzeichen oder Zeilenenden sperren den Start. Ein neuer
   Vergleich ersetzt die vorherige Freigabe. Bei Abweichung die richtige
   Datei vergleichen oder mit `stop` beenden, um ein anderes Projekt zu laden.
4. Nur nach bytegleichem Vergleich erscheint ein Startcode. Die **aktuellen**
   Kennungen anstelle der Platzhalter einsetzen:

   ```text
   ram-start ID CODE 100 4
   ```

   **Speicher bereit** abwarten, dann `bild S5:0100` senden. Ohne weitere
   Eingabe ergibt die Zeitfreigabe **1 → 7 → 3 → 3**. Mit `stop` vorzeitig
   beenden. Nur die vollständige Abschlusszeile mit Kern-STOP und Exit 0
   bestätigen den Abschluss. Es gelten die [Takt- und Eingabegrenzen](#grenzen-des-st-speicherlaufs).

Der Vergleich ist eine Momentaufnahme. Nach der Übernahme wirkt keine
Dateiänderung auf das RAM-Programm. Nach einem erfolgreichen Vergleich
liest der Start die Datei **nicht** erneut; bei Zweifeln vor dem Start
erneut vergleichen. Die Kennungen trennen Bedienhandlungen und ersetzen
keine Anmeldung. Übertragungs-, Eingabe- und Ausgabefehler beenden die
Sitzung. Ein normales `stop` vor RUN ist kein Ausführungsnachweis.
Optional wählt `--rust-scan` den Auswertungskern wie im direkten Dateilauf;
der Sender selbst ist für diesen Aufruf erforderlich. Für die zusätzliche
[Taktprüfung](#scanfenster-von-originalprojekten) `--rust-takt` ergänzen.
[Prüfungen und Messungen](docs/RUST.md#projektkanal-für-originalprojekte).

### Projekt und Bedienung über getrennte Kanäle

Ein unabhängiger Empfänger kann in STOP auf **ein** Einzelprojekt warten.
Für den Erstempfang startet er keinen Sender. Er braucht eine geprüfte Referenzdatei
und deren unabhängig festgehaltene SHA-256. Der sendende Prozess braucht
den [Rust-Sender](docs/RUST.md#lokaler-v2-projektkanal), aber keine Bedienbefehle.
Beispiel für Bash auf demselben Linux-Rechner, hier mit derselben Beispieldatei
für beide Seiten. Auch getrennte, bytegleiche Kopien sind möglich:

```bash
soll=857939f2210edd94ef542c841c2e2ca7765c2c3a642aa74ab9ecbf76dcab1f36
quelle=examples/zeitfreigabe.json
referenz=examples/zeitfreigabe.json
(
  set -o pipefail
  python3 -B cycle_transfer.py ST "$soll" "$quelle" --senden 4<&- </dev/null |
    python3 -B cycle_transfer.py ST "$soll" "$referenz" --projekt-fd 3 --taktbild S5 3<&0 <&4 4<&-
) 4<&0
```

Bash sichert die Bedienung auf FD 4 und gibt sie nur dem Empfänger als
Standardeingabe zurück. FD 3 ist dort ausschließlich für Projektdaten.
Beide Prozesse zusammen starten: Der Empfang wartet höchstens fünf Sekunden
auf Daten und Kanalende. Keine benannten Pipes, Dateien oder Umleitung von
Fehlermeldungen in den Projektkanal verwenden.

Ab der STOP-Meldung wie oben: Angebot prüfen, `uebernehmen ANGEBOT`,
`stand`, `vergleichen ID examples/zeitfreigabe.json`, mit dem neuen Code
`ram-start ID CODE 100 4`. Erst nach **Speicher bereit** das Bild senden.
Für eine manuelle [Stationsabfrage](#taktbild-nach-der-übernahme) stattdessen
z. B. 1000 ms und 20 Bilder wählen. Bei Fehler einer Seite abbrechen,
nicht starten und neu übertragen. `pipefail` meldet einen Fehler auch
der Senderseite erst nach Ende der Pipeline.

Nur ST, KOP, FUP oder SFC ohne RETAIN und ohne `--kanaele`. Laufoptionen
wie `--zweiter-kaltlauf` nur rechts angeben. Kein Netzwerkdienst und kein
Herkunftsnachweis: Beide Prozesse, Dateien und Pipe-Enden müssen unter
eigener Kontrolle stehen. [Prüfgrenzen](docs/RUST.md#projektkanal-für-originalprojekte).

### Projekt vor dem ersten Start wechseln

Für lokale Einzelprojekte die Empfängerseite ausdrücklich mit
`--projektwechsel` starten. Ohne diese Option bleibt die Sitzung an ein
Original gebunden. Auch nach einem Erstempfang mit `--projekt-fd` verwendet
der Wechsel **einen neuen lokalen Rust-Sender auf dem Empfängerrechner**,
nicht die verbrauchte Pipe. Nur in einer vertrauenswürdigen Bedienkonsole
verwenden. Keine Kanalpaare, kein RETAIN und kein Zugriff auf den Bus.

1. Wie [oben](#originalprojekt-lokal-übertragen-und-im-ram-starten) übernehmen
   und in STOP die RAM-ID mit `stand` prüfen. Beispiel für ein neues Projekt:
   [Schrittkette](examples/schrittkette.json) prüfen und deren SHA-256
   unabhängig bestimmen. Die Platzhalter ersetzen, den Pfad auch bei
   Leerzeichen ohne zusätzliche Anführungszeichen eingeben:

   ```text
   wechseln ID SFC SHA256 examples/schrittkette.json
   ```

2. Sprache, Stationen und SHA-256 prüfen. Mit `ersetzen ID ANGEBOT` bestätigen,
   mit `verwerfen` beim bisherigen Projekt bleiben oder mit `stop` beenden.
   Erst nach Bestätigung und erneuter Dateiprüfung wechselt die RAM-ID.
3. **Jeder Wechselversuch löscht die Startfreigabe.** Nach einer Ablehnung
   mit der bisherigen ID neu vergleichen. Nach erfolgreichem Wechsel etwa
   `vergleichen NEUE_ID examples/schrittkette.json` und dann
   `ram-start NEUE_ID NEUER_CODE 100 4`. Nach **Speicher bereit** ergibt
   `bild S5:0300` die Sollwörter 0 → 1 → 4 → 4.

Ein falscher Dateistand oder ein verworfenes Angebot ersetzt den alten
Kern nicht. Ein nicht mehr bestätigter STOP, unklarer Senderabschluss oder
Bedienkanalfehler beendet dagegen die Sitzung. Eine für `--taktbild`
gewählte Station muss auch im neuen Projekt vorkommen. Weitere Wechsel
sind nur vor dem ersten Start möglich, nicht in RUN oder beim zweiten Kaltlauf.

### Taktbild nach der Übernahme

Für ein einzelnes Original, nicht mit `--kanaele`, den Übertragungsbefehl
um **eine** Projektstation ergänzen:

```sh
python3 -B cycle_transfer.py ST PROJEKT_SHA256 examples/zeitfreigabe.json --taktbild S5
```

Nach der Übernahme zeigt `stand` in STOP die RAM-ID, die Prüfsumme und
die gewählte Station. Wie oben vergleichen und mit `ram-start ID CODE 1000 20`
bestätigen. Nach **Speicher bereit** das Erstbild `bild S5:0100` eingeben.
Jetzt zeigt `stand` das [zuletzt bestätigte Stationsbild](#stationsbild-während-des-speicherlaufs-abfragen)
statt der Projektkennung. Dieselben Ausgabe- und Zeitgrenzen gelten:
höchstens eine Abfrage je Intervall, keine neue Abtastung. Bei Fehler
alle vorläufigen Bilder verwerfen.

`stop` beendet die Sitzung mit dem Nullabschluss, ohne weiteren Start.
Bei `--zweiter-kaltlauf` und vollständig erreichtem ersten Lauf gilt
`stand` zunächst wieder dem STOP-Stand. Erst nach neuem Vergleich,
Startcode und neuem Erstbild beginnt die Bildnummer wieder bei 1.
Kein Export, keine Fernbedienung und keine physische Rückmeldung.

## ST-Projekt und Kanaldatei gemeinsam in den RAM übertragen

Für ein symbolisches V2-ST-Programm ohne RETAIN lässt sich die
[E/A-Zuordnung](#v2-st-direkt-am-gemischten-ea-abbild-prüfen) zusammen
mit dem Original übernehmen. Der [lokale Rust-Sender](docs/RUST.md#lokaler-v2-projektkanal)
ist erforderlich. Beide Dateien bleiben getrennt, bilden aber **einen**
flüchtigen RAM-Stand. Kein ST-Export, keine Verbindung zu Pi oder Bus.

1. [Projekt](examples/einschaltzeit.json) und [Kanaldatei](examples/einschaltzeit.kanaele.json)
   prüfen. Beide SHA-256 unabhängig festhalten und die Platzhalter durch
   die jeweiligen 64 kleinen Hexzeichen ersetzen:

   ```sh
   sha256sum examples/einschaltzeit.json examples/einschaltzeit.kanaele.json
   python3 -B cycle_transfer.py ST PROJEKT_SHA256 examples/einschaltzeit.json \
     --kanaele KANAL_SHA256 examples/einschaltzeit.kanaele.json
   ```

2. In STOP beide Prüfsummen, Master, Stationsbreiten und Verbindungen
   prüfen. Hier muss **S7.I31** auf Start (S5.I0) und Lampe (S5.Q0)
   auf **S6.Q15** liegen. Erst dann `uebernehmen ANGEBOT` mit der
   angebotenen Kennung eingeben. Bis dahin beide Dateien unverändert
   lassen. `stand` zeigt die gemeinsame ID und beide Prüfsummen.
3. Das übernommene Paar mit zwei ausdrücklich gewählten Offline-Dateien
   vergleichen, Projekt zuerst. Bei Leerzeichen den jeweiligen Pfad in
   Anführungszeichen setzen. Die Konsole trennt die Pfade wie POSIX
   `shlex.split`, ohne Shell, Variablenersetzung oder Platzhaltersuche.

   ```text
   ea-vergleichen ID examples/einschaltzeit.json examples/einschaltzeit.kanaele.json
   ```

   Jeder Vergleich macht den alten Startcode ungültig. Auch eine einzelne
   abweichende Datei sperrt den Start. Das RAM-Paar bleibt unverändert.
   Nur bei zwei bytegleichen Dateien erhältst du einen neuen Code.
4. Mit der aktuellen ID und diesem Code separat starten:

   ```text
   ea-ram-start ID CODE 100 4
   ```

   Nach **Speicher bereit** einmal `bild S5:0000 S6:0000 S7:00000080`
   eingeben. Ohne weitere Eingaben ergibt der 60-ms-Timer bei rund 100 ms
   Startabstand für S6 **0 → 32768 → 32768 → 32768**. S5 bleibt null,
   S7 hat keine Ausgänge. `stop` beendet vorzeitig. Abschlusszeile
   **Speicherlauf beendet · Kern-STOP · alle Sollwörter 0** und Exit 0
   zusammen prüfen. Das ist keine physische AUS-Bestätigung.

Wie beim [Einzelprojekt](#originalprojekt-lokal-übertragen-und-im-ram-starten)
ist der Vergleich eine Momentaufnahme. Ab dem erfolgreichen Vergleich
benötigt der Lauf keine dieser Dateien mehr. Die beiden Lesevorgänge sind
kein atomarer Schnappschuss. Bei Änderungen erneut vergleichen, für einen
anderen RAM-Stand die Sitzung beenden und neu übertragen. Die Optionen
`--rust-scan` und [`--rust-ea`](#rust-für-die-zuordnung-wählen) bleiben
unabhängig. [Prüfungen und Messungen](docs/RUST.md#projektkanal-für-ein-ea-paar).

## Zweiter Kaltlauf desselben RAM-Projekts

Standardmäßig endet `cycle_transfer.py` nach einem Lauf. Mit
`--zweiter-kaltlauf` kannst du **denselben übernommenen Stand** noch
einmal mit den Anfangswerten prüfen. Kein neuer Versand, kein RETAIN,
kein Bus. Die Option startet selbst keinen Scan.

1. Wie beim [Originalprojekt](#originalprojekt-lokal-übertragen-und-im-ram-starten)
   den Rust-Sender bauen und die geprüfte Projekt-SHA einsetzen:

   ```sh
   python3 -B cycle_transfer.py ST PROJEKT_SHA256 examples/zeitfreigabe.json --zweiter-kaltlauf
   ```

2. Übernehmen, vergleichen und mit `ram-start ID CODE 100 4` starten.
   Nach **Speicher bereit** einmal `bild S5:0100` eingeben. Erwartet:
   **1 → 7 → 3 → 3**. Alle vier Scans und die Abschlussmeldung
   **Kern-STOP · alle Sollwörter 0** abwarten.
3. Erst bei **Zweiter Kaltlauf · frischer Kern** die unveränderte RAM-ID
   prüfen. Mit `stop` beenden oder erneut vergleichen:

   ```text
   kalt-vergleichen ID examples/zeitfreigabe.json
   ```

4. Nur bei Bytegleichheit erscheint ein neuer Code (32 statt 16 Hexzeichen).
   Mit `kalt-start ID NEUER_CODE 100 4` starten. Erst nach erneuter
   Bereitschaft `bild S5:0000` senden. Die Freigabe aus Lauf 1 ist gelöscht:
   **0 → 0 → 0 → 0**. Beide Abschlussmeldungen und Exit 0 prüfen.

Für das [E/A-Paar](#st-projekt-und-kanaldatei-gemeinsam-in-den-ram-übertragen)
dieselbe Option ergänzen. Nach dem vollständigen ersten Lauf
`ea-kalt-vergleichen ID PROJEKTPFAD KANALPFAD` und dann
`ea-kalt-start ID NEUER_CODE 100 4` verwenden. Beim Beispiel
`einschaltzeit.json` mit demselben ersten Bild in beiden Läufen
beginnt der TON jeweils neu: S6 **0 → 32768 → 32768 → 32768**.

Jeder Lauf hat seinen eigenen Takt, seine eigene 60-s-Grenze ab
Bereitschaft und benötigt ein neues vollständiges Eingangsbild. In STOP
wartet die Konsole auf Bedienung. Jeder neue Vergleich verwirft den
vorherigen Code. Eine Abweichung sperrt den Start, ohne den RAM-Stand
zu ändern. Bediener-`stop`, EOF, Fehler oder fehlender STOP-Nachweis
beenden die Sitzung ohne weiteren Lauf. Auch bei zwei vollständigen
Läufen gibt es keinen dritten Start.
Offline-Test: `python3 -B -m unittest tests.projects.test_ram_cold`.

## Mischprofil mit vollständiger Telegrammfolge offline prüfen

Der [Speicherbus](docs/PROFIBUS.md#vollständige-nullfolge-am-speicherbus)
prüft Diagnose, Einrichtung, Nullanforderungen, ST-Scans und Abschluss
an zwei lokalen Dateien. Nach dem dort beschriebenen Rust-Bau:

```sh
python3 -B -m sentinel.profibus.memory_bus examples/mischprofil.shadow.json examples/mischprofil.speicherbus.json
```

Das Beispiel ergibt drei Scans und endet nach zwei bestätigten
Abschlussrunden im Speicher. Kein Port, keine Busfreigabe. Die Zeitwerte
sind vorgegeben, die berechneten Ausgänge keine physische Rückmeldung.

Mit `--ea-probe examples/zeitzaehler.json examples/zeitzaehler.kanaele.json`
am Ende desselben Befehls läuft das [V2-ST-Original am Speicherbus](docs/PROFIBUS.md#v2-st-original-am-speicherbus)
auf denselben Eingangsbildern. Die zusätzlichen E/A-Zeilen zeigen die
getrennt berechneten Sollwerte, nicht den Inhalt der Nullanforderungen.

Alternativ zeigt `--sfc-probe examples/schrittkette.json examples/schrittkette.kanaele.json`
für jede Runde der [SFC-Schrittkette](docs/PROFIBUS.md#sfc-schrittkette-am-speicherbus)
den ausgeführten Schritt, den Folgeschritt und die berechneten Sollwörter.

## V2-ST direkt am gemischten E/A-Abbild prüfen

Vor dem ersten Lauf im Engineering unter **ET 200L · Mischprofil** die
[statische Paarprüfung](docs/PROFIBUS.md#v2-original-und-kanäle-ohne-übersetzung-prüfen)
mit **Original und Kanäle prüfen** wählen. Nach Bestätigung prüft der
Simulatorserver beide Dateitexte einschließlich der verwendeten Baustein-E/A.
Dabei wird kein Programm gestartet oder übernommen.

[mapped_cycle.py](mapped_cycle.py) führt das **unveränderte** V2-ST-Projekt
im Speicher aus. Die [Kanaldatei](examples/zeitzaehler.kanaele.json)
bestimmt ausdrücklich, wie die gemischten Stationsbilder an die
Programmbits angeschlossen werden. Keine Übersetzung nach Ziel-ST, keine
Übertragung, kein Buszugriff. Alle genannten Stationen sind hier simuliert.

### Beispiel mit TON und CTU

1. Beide Originaldateien vor dem Start prüfen:

   ```sh
   sha256sum examples/zeitzaehler.json examples/zeitzaehler.kanaele.json
   python3 -B mapped_cycle.py examples/zeitzaehler.json examples/zeitzaehler.kanaele.json
   ```

2. In STOP beide Prüfsummen, Master, Stationsreihenfolge, E/A-Breiten
   und alle Verbindungen vergleichen. In [zeitzaehler.json](examples/zeitzaehler.json)
   sind Start, Zählimpuls und Reset S5.I0 bis S5.I2. Im gemischten Bild
   liegen sie dagegen auf **S7.I31**, **S5.I0** und **S6.I15**.
   `ZeitFertig` geht auf S6.Q15, `ZaehlerFertig` auf S5.Q3.
   Die Platzhalter durch die zugehörigen SHA-256-Werte ersetzen:

   ```text
   ea-start PROJEKT_SHA256 KANAL_SHA256 400 4
   ```

3. Nach **Speicher bereit** die folgende Zeile senden und bis zum Ende
   keine weitere Eingabe machen:

   ```text
   bild S5:0000 S6:0000 S7:00000080
   ```

   Niederwertiges Byte zuerst: das letzte `80` setzt S7.I31.
   Der TON hat eine Sekunde Einschaltzeit. Bei Startabständen nahe
   400 ms ergeben sich für S6 die Sollwörter **0 → 0 → 0 → 32768**.
   S5 bleibt 0. S7 hat vier Eingangsbytes und keine Ausgänge.
   Maßgeblich sind die tatsächlichen Scanstarts, nicht die Bildnummer.

4. Zählerprobe mit kontrollierter Uhr:
   `python3 -B -m unittest tests.projects.test_mapped_cycle`.
   Bei 250 ms, Start=1 und der Impulsfolge 1, 0, 1, 0, 1, 0, 1
   wird erst beim fünften Bild S5.Q3 aktiv. Reset im siebten Bild
   löscht den Zähler trotz steigender Flanke. S5 ergibt 0, 0, 0, 0, 8, 8, 0;
   S6 ergibt 0, 0, 0, 0, 32768, 32768, 32768.

### Regeln für die direkte Zuordnung

- Je Datei maximal 64 KiB. `sentinel-profile-map` Version 1 bindet
  die Originalbytes über `project_sha256`. Auch nach einer reinen
  Formatänderung ist die Zuordnung erneut zu prüfen. Beide Dateien
  werden bei der Startbestätigung und vor dem ersten Scan nachgelesen.
  Danach zählt der geladene Stand. Keine atomare Dateisperre.
- Jedem verwendeten BOOL-Eingang und -Ausgang muss ein Symbol und genau
  eine passende Verbindung zugeordnet sein, auch bei direkter Bitadresse
  im ST-Text. Keine ungenutzten Verbindungen, doppelten Ziele oder mehrfach
  geschriebenen Ausgänge. Unbenutzte Symbole dürfen im Projekt bleiben.
  Die Prüfung erfasst auch Funktionsargumente und FB-Pins.
- 1 bis 32 Stationen: Ident 23 mit 2/2 oder Ident 21 mit 4/0 Bytes.
  Pro Bild alle Stationsbytes angeben. Unverbundene Eingangsbits erreichen
  das Programm nicht; unverbundene Sollbits bleiben 0. Nicht für RETAIN,
  Ganzwort-E/A, Analogbausteine, Grafikprojekte oder die Aktivierung von
  Ausgängen. Der Abschlussbericht zeigt die **gemischten** Wörter.
- `stop` beendet vorzeitig. Es gelten die [Takt- und STOP-Regeln](#grenzen-des-st-speicherlaufs)
  mit den hier genannten Stationsbreiten. Nur die vollständige Abschlusszeile
  und Exit 0 zusammen bestätigen den Kern-STOP. [Rust-Vergleich](docs/RUST.md#gemischtes-ea-abbild-am-st-original)
  mit optionalem `--rust-scan`.

### Rust für die Zuordnung wählen

Für eine zusätzliche [Prüfung der Scanfenster](#scanfenster-von-originalprojekten)
`--rust-takt` beim Dateilauf oder beim Paartransfer ergänzen.

Nach dem [lokalen Bau der Bibliothek](docs/RUST.md#bauen-und-prüfen):

```sh
python3 -B mapped_cycle.py --rust-ea examples/zeitzaehler.json examples/zeitzaehler.kanaele.json
```

Der Abgleich beider Dateien, `ea-start` und die Bilder bleiben gleich.
Nach der Bestätigung muss **Zuordnung Rust** in der Bereitschaftszeile
stehen. **Kern Python** ist dabei normal: `--rust-ea` wählt nur die
Übersetzung der Eingangsbytes in Programmbits und der berechneten
Ausgangsbits in Stationswörter. Mit zusätzlichem `--rust-scan` wählt
SENTINEL auch den ST-Kern automatisch. Ohne `--rust-ea` bleibt die
Zuordnung in Python.

Fehlt die passende Bibliothek oder stimmt ein Ergebnis nicht, gibt es
keinen Ersatzlauf. Nach einer Taktüberschreitung wird kein Bild nachgeholt.
Die [Messwerte](docs/RUST.md#native-bitzuordnung-im-speichertakt) zeigen,
warum Rust für kleine Kanalpläne nicht automatisch eingeschaltet wird.

### Gemischte Einzelbilder mit Zeitstempel prüfen

Für einen synchronen Erzeuger im selben Prozess gibt es
[MappedCycle](sentinel/monitoring/mapped_series.py). Anders als der
Dateilauf wartet der Adapter nicht auf Bedienbefehle und gibt keinen
Takt vor. Der Erzeuger liefert vollständige Bilder und Startzeiten.
Beispiel im Projektordner mit `python3 -B`:

```python
from pathlib import Path
from sentinel.monitoring.mapped_series import MappedCycle

source = Path("examples/zeitzaehler.json").read_bytes()
mapping = Path("examples/zeitzaehler.kanaele.json").read_bytes()
stations = [{"address": a, "ident": t} for a, t in [(5, 23), (6, 23), (7, 21)]]
with MappedCycle(source, mapping, master=0, stations=stations, rounds=7) as cycle:
    for i, pulse in enumerate([1, 0, 1, 0, 1, 0, 1]):
        reset = 128 if i == 6 else 0
        frame = {5: bytes([pulse, 0]), 6: bytes([0, reset]), 7: bytes([0, 0, 0, 128])}
        cycle.feed(frame, number=i + 1, now_ns=i * 250_000_000)

for row in cycle.result():
    print(row.start_ns // 1_000_000, [q for address, iw, q in row.stations])
```

Bis einschließlich 750 ms stehen beide Sollwörter auf 0. Bei 1000 und
1250 ms erscheinen `[8, 32768, None]`, bei 1500 ms `[0, 32768, None]`.
`None` bedeutet **kein Ausgang**. Die Werte sind Berechnungen vor STOP,
keine Befehle. Master, Stationen und Reihenfolge müssen mit dem separat
vorgegebenen Plan übereinstimmen. Die Regeln des V2-Originals gelten
weiter. [Optionale Rust-Auswahl und Messwerte](docs/RUST.md#gemischte-einzelbilder-mit-zeitstempel).

- Genau ein Aufrufer, 1–256 Bilder ab Nummer 1 ohne Lücken. Je Station
  zwei oder vier Eingangsbytes, niederwertiges Byte zuerst. Startzeiten
  in Nanosekunden (0 bis 2⁶⁴−1), nicht rückläufig. Abstand unter 300 ms,
  erster bis letzter Start unter 10 s. Kein Warten oder Nachholen.
- `feed` liefert keine Werte. Das letzte Bild löst direkt STOP aus.
  `result()` erst nach vollständiger Folge und regulärem Kontextende
  aufrufen. `cycle.stop()` im Kontext verwirft auch die letzte Runde.
  Fehler des Erzeugers nicht unterdrücken und seinen Abschluss noch im
  Kontext prüfen. Nach einem Fehler einen neuen Adapter verwenden.
- Kein Watchdog: Bleibt der Erzeuger stehen, läuft keine eigene Uhr,
  die den Kern anhalten könnte. Die Zeitstempel allein belegen weder
  Frische noch Herkunft der Bytes. Das Beispiel hat keine Verbindung zu
  Dienst, Gerät oder Bus. Ein fehlgeschlagener STOP kann den privaten Kern im
  RUN lassen; ein Ergebnis wird dann nicht freigegeben.

Offline prüfen: `python3 -B -m unittest tests.monitoring.test_mapped_series`.

## Eingänge im E/A-Monitor umschalten

Unter **E/A-Monitor → Stationsstatus** einen Eingang der simulierten
Station anklicken. Die **Eingänge** sind die aktuellen Vorgaben, die
**Sollausgänge** die zuletzt übernommenen Simulatorwerte. Nach dem Klick
kann das IW bereits geändert sein, während das QW noch zum vorigen Scan
gehört. Für zusammengehörige Scanwerte die
[Signalaufzeichnung](docs/AUFZEICHNUNG.md) verwenden. Der Monitor zeigt weder
einen garantierten Scanfortschritt noch eine physische Rückmeldung.

Stationsbits, Wörter und die Werte gespeicherter Zuordnungen in der
Symboltabelle gelten höchstens 1.500 ms ab Beginn der Zustandsabfrage
oder der bestätigten Änderung. Die Anzeige prüft die Frist per Timer
und bei Bedienung; der Browser kann Timer verzögern. Bei „—“, verdeckter
Seite oder Verbindungsverlust auf eine neue Antwort warten. Ohne
Laufkennung ist nur das Ablesen möglich. Nach einer Rezeptübernahme
bleibt weiterhin eine neue passende Zustandsabfrage erforderlich.

Wechselt während der Eingabe das Projekt, der Modus oder das Eingangswort
der Station, den Stand erneut prüfen und bei Bedarf neu klicken. Es gibt
keinen automatischen zweiten Schreibversuch. Der Browser schickt mit
`POST /api/input` neben `address`, `bit`, `value` die Bedingung
`if_current` mit `run_epoch`, `mode` und dem gesamten bisherigen IW
(`inputs`, 0–65535). Der Simulator vergleicht unter derselben Sperre,
unter der er das Bit setzt. Abweichung: HTTP 409 ohne Änderung; fehlerhafte
Bedingung: HTTP 400. Alte Clients ohne dieses Feld setzen weiterhin
unbedingt. Die Bedingung ist keine Benutzerfreigabe. Ein zwischenzeitlich
geändertes und wieder identisches IW ist nicht unterscheidbar. Die
Browserfrist ist keine serverseitige Zustellfrist. STOP hängt nicht
von der E/A-Anzeige ab.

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

## HMI-Bild im Simulator ausprobieren

In **STOP** [`examples/symbolik.json`](examples/symbolik.json) als ST-Entwurf
importieren und **Projekt speichern** wählen. Dann unter **HMI-Bild**
[`examples/symbolik.hmi.json`](examples/symbolik.hmi.json) auswählen, die Vorschau
prüfen und **Bild übernehmen** wählen. Nach **RUN (Start)** im **E/A-Monitor**
`S5.I0` umschalten: Startsignal und Betrieb folgen nach dem nächsten bestätigten
Abruf, der Lampenverlauf sammelt die letzten bis zu 64 GET-Beobachtungen.
**Verläufe leeren** leert nur den lokalen HMI-Verlauf, nicht die Signalaufzeichnung.

Im Engineering-Simulator bleiben **Eingangstaster** gesperrt. Für **EIN/AUS**
mit eigenen Rollen gibt es die [separate HMI-Bedienseite](docs/HMI-DIENST.md#bedienseite-im-browser)
und [ein zweites Beispielbild](examples/symbolik.bedienung.hmi.json).
Auch dort wird nur simuliert. Das Bild ist eine getrennte lokale Datei.
**Neues Bild** bindet ein leeres Raster an den aktuellen symbolischen ST-Entwurf;
bei abweichendem oder nicht bestätigtem Projekt gibt es keine Livewerte. Siehe
[HMI-Bild: Nachbau, Prüfschritte, Grenzen und Tests](docs/HMI.md).

## Simulator-Rezepte ausprobieren

**Rezepte** ist ein eigener lokaler Editor neben dem HMI-Bild. Für die optionale
Übernahme benannter BOOL-Eingänge eines passenden V2-ST-Projekts den Simulator
explizit mit `--bind 127.0.0.1 --local-recipes` starten. Im STOP ein Rezept
wählen, **Übernahme vorprüfen** und danach **Im Simulator übernehmen** anklicken. Das
ändert nur simulierte Eingangsbits; das Programm verarbeitet sie erst nach
separatem RUN. Standardmäßig bleibt es beim lokalen Bearbeiten, Importieren
und Exportieren. Die Option ist unabhängig von `--local-alarms` und gilt nicht
für LAN, Live oder Hardware. Siehe [Beispiel, Bedienung und API-Grenzen](docs/REZEPTE.md).
Auf der [getrennten HMI-Bedienseite](docs/HMI-DIENST.md#rezepte-auf-der-bedienseite)
erfordert die Übernahme eine eigene Freischaltung am HMI-Dienst und die
Rolle **Bedienung** oder **Leitung**.

## GSD-Gerätekatalog ausprobieren

Im Simulator im Projektbaum **GSD-Gerätekatalog → GSD-Datei auswählen**
öffnen und [`examples/lernstation.gsd`](examples/lernstation.gsd) wählen.
Die Datei ist ein synthetisches ASCII-Lernbeispiel, keine Herstellerdatei
und nicht zur Übertragung auf den Bus bestimmt. Nach **Teilumfang geprüft**
zeigt die Vorschau die Lernstation `0x5A31` mit drei Moduldefinitionen.
Mit **Typstand mit Busentwurf vergleichen** lassen sich die
[Typdaten des V1-Entwurfs prüfen](docs/GSD.md#typstand-mit-dem-busentwurf-vergleichen),
ohne Stationen hinzuzufügen.
Erst **In Sitzungskatalog übernehmen** legt den Eintrag an. Aufklappen zeigt
seine Details, **Entfernen** löscht ihn; beim Neuladen ist der Katalog leer.

Der Import liest die Datei nur lokal im Browser. Er ändert weder Projekt
noch Simulatormodus und weist keiner Station automatisch ein Gerät zu.
Erst **Station planen** an einem übernommenen Katalogeintrag startet die
bewusste Auswahl für den getrennten Offline-Busentwurf. Unterstützt wird
nur ein begrenzter Teil klassischer PROFIBUS-DP-Slave-GSD, kein GSDML.
Siehe [GSD: Bedienung, Parsergrenzen und Offline-Tests](docs/GSD.md).

## PROFIBUS-Busentwurf ausprobieren

Für einen GSD-Entwurf (Busplan V1) am übernommenen Katalogeintrag
**Station planen** wählen, die Teilnehmeradresse manuell eingeben und
**Station übernehmen** klicken. Die Karte erscheint am aufklappbaren
**PROFIBUS-DP-Strang · Offlineprofil**. Die Masterkarte reserviert zunächst
Adresse `2`, ohne einen echten Master zu konfigurieren. Teilnehmeradresse,
nummerierte Steckplätze und stationseigene Parameterbytes lassen sich auf
jeder GSD-Stationskarte unabhängig ändern.

Für einen getrennten Busplan V2 mit leerem Entwurf und Master `2` beginnen:
**ET 200L aus Runner-Profil hinzufügen** wählen, eine freie Teilnehmeradresse
eingeben und **Station übernehmen**. Die Karte **DP-Runner · ET 200L 0x0017**
zeigt die festen Werte aus `dp_runner.py`, keine Hersteller-GSD. Nur die
Teilnehmeradresse ist bearbeitbar; GSD- und Runner-Stationen sind nicht mischbar.
Auch [`examples/et200l-runner.bus.json`](examples/et200l-runner.bus.json) lässt
sich ohne Katalog laden und ausdrücklich übernehmen.

Mit **Busentwurf als JSON herunterladen** den Entwurf als separate lokale
Datei sichern. Über **Busentwurf laden (.json)** lässt sich beispielsweise
[`examples/lernstation.bus.json`](examples/lernstation.bus.json) auch mit
leerem Sitzungskatalog öffnen und nach der Prüfung ausdrücklich übernehmen.
Das Laden ändert den Katalog nicht. Die Busplanung nutzt keine API, keinen
Bus, keine Geräte und kein Livesystem, ändert kein ST- oder Simulatorprojekt
und führt keinen Transfer aus. Die Strukturprüfung ist keine Freigabe.
Der Offline-Busentwurf ist keine Eingabedatei für die [DP-CLI mit festem
ET-200L-Profil](docs/PROFIBUS.md#festes-profil-der-dp-cli) und konfiguriert den
[separaten Live-Prüfstand](docs/LIVE.md) nicht.
Siehe [Busentwurf: Lernstation, Runner-Profil, Fehlerfälle und JSON](docs/BUSPLAN.md).

## PROFIBUS-DP-Diagnoseaufzeichnung offline auswerten

Den synthetischen [`examples/lernstation.bus.json`](examples/lernstation.bus.json)
als Busentwurf laden und übernehmen. Im Simulator **Diagnoseaufzeichnung →
Aufzeichnung wählen (.dpdiag)** öffnen, [`examples/lernstation.dpdiag`](examples/lernstation.dpdiag)
wählen und **Mit Busentwurf auswerten** anklicken. Mit **Zurück**, **Vor** oder
über die Zeitauswahl durch die Diagnoserunden wechseln. Bei `100 ms` zeigen
die Details zu Adresse 5 eine Modul- und eine Kanaldiagnose; **Verlauf anzeigen**
zeigt unter anderem den aufgezeichneten Timeout bei `200 ms` und die nächste
auswertbare Antwort bei `300 ms`.

Alternativ **ET 200L · Mischprofil → Beispiel laden** und die Datei
[`examples/mischprofil.dpdiag`](examples/mischprofil.dpdiag) über
**Mit Mischprofil auswerten** öffnen. [Der Sollvergleich](docs/DIAGNOSE.md#alternative-mischprofil-als-soll)
zeigt u. a. für S7 eine rohe Kanaldiagnose, Timeout und Rückkehr. Keine
automatische Modul- oder E/A-Zuordnung.

Die Auswertung liest nur die lokale Datei und vergleicht sie im Browser mit
dem gewählten Soll (Busentwurf auch ohne geplante Teilnehmer). Mit dem
Runner-Plan V2 vergleicht sie Adresse, Solltyp `0x0017` und Master `2`; `MAP`
wird nicht angewendet, erweiterte Diagnose- und Kanalreferenzen bleiben roh. Sie
speichert oder sendet keine Daten und ändert weder Busentwurf, Katalog, ST
noch Live-Konfiguration. Kein Scan, kein FDL- oder Buszugriff; alle Aussagen
beziehen sich nur auf die Aufzeichnung, nicht auf den physischen Zustand.
Siehe [Diagnoseaufzeichnung: Bedienung, Dateiformat und Diagnoseauslegung](docs/DIAGNOSE.md).

## ET 200L · Kanalzuordnung

**Unterschiedliche Stationstypen?** Unter **ET 200L · Mischprofil** im
Projektbaum kann man Masteradresse, Stationen mit 16 DI/16 DO oder 32 DI,
direkten ST-Text und eine vollständige Eingangsfolge für einen Scan angeben.
Die [Kanalbelegung](docs/PROFIBUS.md#kanalbelegung-im-st-prüfen) zeigt pro Station,
welche Bits der ST-Entwurf liest, beschreibt oder ungenutzt lässt.
Über die [grafische Kanalwahl](docs/PROFIBUS.md#direkte-ea-verbindung-entwerfen)
kann man z. B. S7.I31 mit S6.Q15 verbinden, die vorgeschlagene ST-Zeile
am Simulatorserver prüfen und sie anschließend im Entwurf ergänzen.
[Beispiel im Browser](docs/PROFIBUS.md#mischprofil-im-browser) oder
[lokale Prüfung per CLI](docs/PROFIBUS.md#mischprofil-ohne-bus-prüfen).
Keine Busöffnung und keine Änderung am folgenden Festplan.

Unter **ST-, KOP-, FUP- und SFC-Symbole auf Mischprofilkanäle legen** mit
[**KOP V3 öffnen**](docs/PROFIBUS.md#kontaktplan-als-mischprofil-prüfen) oder
[**FUP V4 öffnen**](docs/PROFIBUS.md#funktionsplan-als-mischprofil-prüfen)
die verwendeten Ein- und Ausgänge einer Datei lokal zuordnen. Bei FUP
sind auch die angeschlossenen Pins und erreichbaren Ausgänge sichtbar.
Nach der Bitwahl die Kanaldatei herunterladen und mit dem Originalprojekt
über `profile_map.py --kop` bzw. `--fup` prüfen. Keine Übernahme oder Gerätefreigabe.

Mit [**SFC V5 öffnen**](docs/SFC.md#kanaldatei-im-browser-erstellen) zeigt die
Zuordnung die Schrittaktionen und Übergänge mit ihrem Eingangspegel.
Die Schrittkette bleibt ein V5-Projekt. Die Eingangsfolge lässt sich
mit `sfc_profile.py` offline prüfen, ohne ST-Export oder Transfer.
Auch die [historischen Eingänge einer V2-Verlaufskopie](docs/SFC.md#historische-eingänge-mit-einer-schrittkette-erproben)
sind nach erfolgreicher ST-Nachrechnung für eine separate SFC-Probe nutzbar.
Für [revisionsgebundene Verläufe](docs/SFC.md#sfc-mit-einem-revisionsgebundenen-verlauf-prüfen)
mit V2-, KOP- oder FUP-Paket prüft `sfc_profile.py --revision` zusätzlich
Originalrevision, Sollhash und Revisionsbeleg.
Das [lokale Zeitdiagramm](docs/SFC.md#zeitdiagramm-der-sfc-probe) zeigt Eingang,
ausgeführten Schritt, ST-Bericht und neue SFC-Rechnung für dieselbe Runde.

Für symbolisches ST im selben Bereich **V2-Projekt öffnen** wählen.
Die [Schrittfolge zum Beispiel](docs/PROFIBUS.md#v2-symbole-im-mischprofil-zuordnen)
zeigt die Bitwahl für Start und Lampe, das Speichern der Kanaldatei und
die separate Prüfung von Zieltext und Nullbild. Danach lässt sich per
[Signalprobe](docs/PROFIBUS.md#signalbild-von-quelle-und-ziel-vergleichen)
z. B. Start ein- und ausschalten und die Berechnung von Lampe in Quelle und
Ziel vergleichen. Das ist keine Bedienung der Stationen. Weder der laufende
Simulator noch das direkte ST im Mischprofil werden dadurch ersetzt.
Die [Prüfergebnisse](docs/PROFIBUS.md#wann-ist-eine-vorschau-bestätigt) erscheinen
erst nach bestätigter Scanübernahme und STOP der privaten Prüfkerne.
Nach der Vorprüfung kann der Browser [alle drei Dateien als V2-Paket
herunterladen](docs/PROFIBUS.md#v2-paket-im-engineering-herunterladen).
Die STOP-Konsole liest die einzelne Revision erst auf ausdrücklichen
Auftrag und prüft das Ziel vor der RAM-Übernahme erneut.

`python3 -B dp_identify.py examples/mischprofil.shadow.json` zeigt nur die
erwarteten Typen. Der getrennte [aktive Typabgleich](docs/PROFIBUS.md#stationstypen-mit-dem-mischprofil-vergleichen)
mit Portoption sendet Diagnoseanfragen und erfordert eine eigene Freigabe.
Im Editor lassen sich [kopierte Stationsbefunde](docs/PROFIBUS.md#stationsbefund-vor-der-übernahme-im-editor-prüfen)
lokal mit dem Entwurf vergleichen. Das synthetische Beispiel zeigt eine
falsche Bauart, einen Timeout und einen Statusfehler trotz passender Typnummer.
Ohne Browser lässt sich [dieselbe Zeile am Terminal prüfen](docs/PROFIBUS.md#gespeicherten-typabgleich-am-terminal-prüfen):
`python3 -B dp_identify.py examples/mischprofil.shadow.json --replay examples/mischprofil.typabgleich.txt`
(offline, erwarteter Exitcode 1). Die Standardbytes lassen sich mit
`--rust-diagnosis` gegenprüfen. Die separate [FDL-Gegenprüfung](docs/PROFIBUS.md#fdl-antworten-im-mischprofil-gegenprüfen)
mit `--rust-fdl` prüft bereits beim Empfang die Länge der Teilantworten
und anschließend den vollständigen Rahmen. Eine kopierte Ergebniszeile
reicht dafür nicht. Nach einem Update die Rust-Bibliothek neu bauen.
Typabgleich und Mischprofil prüfen [ausgehende Diagnoseanforderungen](docs/PROFIBUS.md#diagnoseanforderungen-vor-dem-schreiben-prüfen)
immer vor der Treiberübergabe, mit `--rust-diag-request` zusätzlich in Rust.

Bei einer Störung der [FDL-Empfangsuhr](docs/PROFIBUS.md#busruhe-und-fdl-empfangsfenster)
sperren Typabgleich, Mischprofil und Live-Prüfstand weitere Telegramme
auf dieser Verbindung. Das betrifft auch Abschaltnullen. **Ein vorheriges
EIN kann weiter wirken. Unabhängig physisch abschalten.**

Die beiden Diagnoserunden lassen sich [mit `--dpdiag ORDNER` aufzeichnen](docs/PROFIBUS.md#beide-diagnoserunden-aufzeichnen)
(Rust erforderlich). Zum [Ausprobieren ohne Bus](docs/DIAGNOSE.md#aufzeichnung-aus-dem-typabgleich)
das Mischprofil-Beispiel laden, `examples/typabgleich.dpdiag` wählen und
optional die [SHA-256 aus der Speicherbestätigung](docs/DIAGNOSE.md#dateiprüfsumme-vergleichen)
einfügen. Dann **Mit Mischprofil auswerten** wählen. Erweiterte
Diagnosen bleiben Rohreferenzen.

`python3 -B dp_shadow.py examples/mischprofil.shadow.json` zeigt offline
den Plan, den Datei-Hash und das Rechenergebnis für Eingänge null.
Mit [`--rust-diag-plan`](docs/PROFIBUS.md#diagnoseanfragen-in-stop-vorbereiten)
kann Rust die Diagnoseanfragen in STOP vorbereiten. Die zusätzliche
Prüfung der Anfragen mit `--rust-diag-request` bleibt separat wählbar.
Im Mischprofil werden die [serialisierten Nullanforderungen](docs/PROFIBUS.md#nullanforderungen-im-mischprofil-prüfen)
vor der Treiberübergabe immer geprüft. `--rust-zero-dx` ergänzt eine
unabhängige Prüfung derselben Bytes und erteilt keine Ausgangsfreigabe.
Mit [`--rust-dx-plan`](docs/PROFIBUS.md#nulltelegramme-vor-dem-start-vorbereiten)
kann Rust alle Nulltelegramme bereits im STOP vorbereiten. Ohne Port
lässt sich der Plan ohne Buszugriff prüfen.
Auch [Parametrierung und Konfiguration](docs/PROFIBUS.md#parametrierung-und-konfiguration-vor-dem-schreiben-prüfen)
werden vor der Übergabe geprüft, mit `--rust-setup` zusätzlich in Rust.
Mit [`--rust-setup-plan`](docs/PROFIBUS.md#einrichtungsaufträge-in-stop-vorbereiten)
kann Rust beide Aufträge in STOP vorbereiten. Die Prüfung vor dem
Schreiben bleibt Pflicht. Eine Kurzquittung muss als einzelnes Byte
`E5` empfangen worden sein.

In Gegenrichtung dekodiert `--rust-dx-input` die
[Eingangsdaten der DX-Antwort](docs/PROFIBUS.md#eingangsdaten-der-dx-antwort)
zusätzlich in Rust. Das ist keine neue Sendefunktion.

Mit [Symbolprojekt und Kanaldatei](docs/PROFIBUS.md#symbolisches-st-als-mischprofil-exportieren)
lässt sich ein neues Mischprofil offline erzeugen. Das Beispiel übersetzt
`Lampe := Start;` mit ausdrücklicher Zuordnung zu `S6.Q15 := S7.I31;`.
Mit `python3 -B dp_shadow.py --console` lässt sich ein
[Mischprofil im RAM](docs/PROFIBUS.md#mischprofil-in-den-ram-übernehmen)
prüfen, ausdrücklich übernehmen, vergleichen und mit manuellen Eingängen
testen. Der Stand gilt nur für die Sitzung und startet keinen Buszugriff.
Mit `kop-vergleichen ID examples` oder `fup-vergleichen ID examples`
[die Grafik neu übersetzen und mit dem RAM-Ziel vergleichen](docs/PROFIBUS.md#kop-und-fup-mit-dem-ram-ziel-vergleichen).
Die Signalbilder prüfen die neue Übersetzung. Ob das RAM-Ziel passt, steht
separat unter **Profilbytes** und **Plan und ST**. Mit der anschließenden
Zeile `SENTINEL-GRAFIKZIEL` lässt sich [die Kopie im Engineering den
geöffneten Dateien zuordnen](docs/PROFIBUS.md#grafikziel-im-engineering-vergleichen).
Keine Live-Abfrage.

Für die [gemeinsame RAM-Übernahme von Grafik, Kanaldatei und ST-Export](docs/PROFIBUS.md#grafikpaket-in-der-stop-konsole)
`kop-paket-pruefen ORDNER` oder `fup-paket-pruefen ORDNER` verwenden.
Erst nach Prüfung `uebernehmen CODE`, dann `stand` und
`kop-paket-vergleichen ORDNER` bzw. `fup-paket-vergleichen ORDNER`.
Für die Übergabe als **eine Datei** kann `profile_map.py` mit `--kop`
oder `--fup` und [`--paket-export ORDNER PRÜFSUMME`](docs/PROFIBUS.md#grafikrevision-aus-projekt-und-kanaldatei-erzeugen)
direkt nach dem vollständigen Signalbildvergleich eine `0001.sentinel-rev`
erzeugen. Diese oder eine [einzelne Grafikrevision aus dem Archiv](docs/PROFIBUS.md#eine-grafikrevision-direkt-in-stop-übernehmen)
mit `kop-revision-pruefen PFAD` bzw. `fup-revision-pruefen PFAD`
vollständig prüfen. Nach Bestätigung und `stand` folgt
`kop-revision-vergleichen ID PFAD` bzw. `fup-revision-vergleichen ID PFAD`.
Mit der Zeile `SENTINEL-GRAFIKPAKET` aus `stand` lassen sich
[alle drei Dateien im Engineering mit der RAM-Kopie vergleichen](docs/PROFIBUS.md#grafikpaket-im-engineering-vergleichen).
Die Kopie ist keine Live-Abfrage und bestätigt keine Herkunft.
Keine automatische Übertragung oder Aktivierung.

Für eine gemeinsame Übernahme von V2-Projekt, Kanaldatei und exportiertem
Zielprofil [ein Paket prüfen](docs/PROFIBUS.md#v2-paket-in-der-stop-konsole):
`paket-pruefen ORDNER`, nach Abgleich `uebernehmen CODE`, dann
`paket-vergleichen ORDNER`. Ein einzelnes Zielprofil enthält keine Quellen.
Für eine [vollständige V2-Revision](docs/PROFIBUS.md#eine-v2-paketrevision-direkt-in-stop-übernehmen)
genügt die lokale `NNNN.sentinel-rev`: `v2-revision-pruefen PFAD`,
nach Abgleich `uebernehmen CODE`, `stand`, dann
`v2-revision-vergleichen ID PFAD`. Kein Entpacken oder automatischer Start.
Für die [lokale Übergabe über einen separaten Rust-Sender](docs/PROFIBUS.md#eine-v2-revision-über-einen-eigenen-projektkanal-empfangen)
gibt es `python3 -B profile_transfer.py` mit `v2-empfangen SHA256 PFAD`.
Über denselben Sender lassen sich [KOP- und FUP-Revisionen](docs/PROFIBUS.md#eine-grafikrevision-über-den-projektkanal-empfangen)
mit `kop-empfangen SHA256 PFAD` bzw. `fup-empfangen SHA256 PFAD`
prüfen und nach Einzelbestätigung übernehmen.
Mit [`empfang-sichern ID SHA256 ORDNER`](docs/PROFIBUS.md#empfangene-einzelrevision-aus-dem-ram-sichern)
kannst du die übernommene Revision aus dem RAM bytegleich sichern.
Ein neuer Prozess startet weiterhin ohne Projekt. Mit
[`revision-pruefen SPRACHE SHA256 PFAD`](docs/PROFIBUS.md#einzelrevision-vor-der-übernahme-mit-dem-sollwert-prüfen)
prüfst du die Originaldatei gegen den zuvor notierten Sollwert, bevor
du sie mit einem Einmalcode in den RAM übernimmst.
Die [Scanprüfung vor der RAM-Übernahme](docs/PROFIBUS.md#scanprüfung-vor-der-ram-übernahme)
erkennt ausgelassene und zusätzliche Scans auch bei unveränderten Wörtern.
Diese STOP-Konsole kann keinen Buslauf starten.
Die [32-Bit-Probe](docs/PROFIBUS.md#32-eingänge-offline-nachrechnen) zeigt die
Bytefolge und die berechneten Wörter mit und ohne Rust-Dekodierung.
Mit der RAM-ID aus `stand` kannst du am [installierten V2-Paket](docs/PROFIBUS.md#symbolische-signalprobe-im-ram)
`v2-probe ID -`, `v2-probe ID Start`, `v2-probe ID -` eingeben. Im Beispiel
berechnen Quelle und Ziel für `Lampe` dieselbe Folge (S6 Soll-QW **0 → 32768 → 0**).
Das ist eine Rechenprobe ohne Buszugriff und keine Rückmeldung vom Schütz.
Für [installierte Grafikpakete](docs/PROFIBUS.md#kop-und-fup-symbolisch-im-ram-prüfen)
prüfen `kop-probe ID Start Freigabe` bzw. `fup-probe ID Wahl Links` die
Beispielgrafik und das RAM-Ziel zusätzlich gegen die Wahrheitstabelle.
Nur bei einem V2-Paket liefert `stand` die Zeile `SENTINEL-MISCHPAKET`.
Nach der Übersetzungsvorschau lassen sich damit [Projekt, Kanaldatei und
Ziel getrennt vergleichen](docs/PROFIBUS.md#v2-paket-im-browser-vergleichen).
Die letzte Zeile `SENTINEL-MISCHSTAND` ist weiterhin für den
[Vergleich des Zielprofils](docs/PROFIBUS.md#entwurf-vor-dem-start-mit-dem-ram-stand-vergleichen).
Beides sind lokale Vergleiche mit Kopien, keine Abfrage eines laufenden Geräts.
Der getrennte [Mischprofil-Prüflauf](docs/PROFIBUS.md#begrenzter-mischprofil-prüflauf)
ist mit Port- und Rundenoption **aktiver Busbetrieb**: Parametrierung,
Watchdog und Nullanforderungen, kein Schalten nach Rechenergebnis.
Aktive Aufrufe benötigen die gemeinsame
[Wiederanlaufsperre](docs/PROFIBUS.md#wiederanlaufsperre-für-mischprofile).
Vor dem Dienststand werden [Empfangsbytes, Scan und Aufzeichnung](docs/PROFIBUS.md#wie-eine-rechenrunde-bestätigt-wird)
miteinander verglichen. Auch beim Abschluss müssen das letzte Eingangsbild
und die Scananzahl stimmen.

Bei ungeklärtem Busabschluss, fehlender Bestätigung von
[Kern-STOP und Nullabbild](docs/PROFIBUS.md#kern-stop-vor-bericht-und-entsperrung)
oder unvollständiger Berichtsausgabe bleibt eine gesetzte Sperre
bestehen. Erst nach Aufheben der Sperre folgt die
Vergleichszeile. Fehlt sie oder endet der Prozess mit Fehler, den Bericht
nicht verwenden und vor Ort prüfen: Die Sperre kann bereits aufgehoben sein.
Optional bleibt die lokale Konsole als [begrenzter Vordergrunddienst](docs/PROFIBUS.md#begrenzter-vordergrunddienst-für-mischprofile)
während genau eines bestätigten Nullversuchs für `stand` und `stop` bedienbar.
Im Dienst ein eigenes Linux-Terminal im normalen Zeilenmodus verwenden.
Jeden Befehl einzeln mit Enter abschließen. Schon vor der Arbeiterfreigabe
prüft der Dienst auf ausstehende Eingaben.
`stand` zeigt die Hashes des übernommenen Profils und bei frischer
Momentaufnahme ab dem zweiten Scan die bisherigen Scan-Startabstände.
Die [Dienstaufsicht](docs/PROFIBUS.md#wenn-der-busarbeiter-nicht-zurückkehrt)
prüft laufende Zeitfenster auch ohne Bedienbefehl. Sie kann bei einer
Überschreitung STOP anfordern und warnen, aber keinen blockierten
Treiber unterbrechen. Die Startsperre bleibt bei einem Abbruch bestehen.
Nur mit Testdoubles geprüft, keine Inbetriebnahmefreigabe.
Optional vergleicht ein [lokaler Standkanal](docs/PROFIBUS.md#lokaler-standkanal-ohne-prozesswerte)
Zwischenstände ohne manuelles Kopieren mit einer Offline-Datei.
Keine Prozesswerte oder Befehle; das Beispiel läuft ohne Geräte.
Bei gleichem ST-Export kann der CLI-Leser mit
[`--revision`](docs/PROFIBUS.md#zwischenstand-mit-der-originalrevision-vergleichen)
auch unterschiedliche Paketrevisionen erkennen. Dazu muss der Dienst
ausdrücklich `--stand-revision` verwenden.
Alternativ kann die [lokale Engineering-API](docs/PROFIBUS.md#passiver-standvergleich-in-der-engineering-api)
als einziger Leser eine fest gewählte Datei mit dem Dienst vergleichen.
Für den [Revisionsstand in der API](docs/PROFIBUS.md#revisionsstand-in-der-engineering-api)
gibt es einen eigenen Modus: `--local-shadow-revision` vergleicht Archiv
und Zielplan getrennt. Im [Paketvergleich](docs/PROFIBUS.md#revisionsstand-im-paketvergleich-abfragen)
mit **Revisionsstand abfragen** für V2, KOP und FUP erreichbar. Die
Abfrage sendet nur die beiden Prüfsummen. Der bisherige Profilvergleich
bleibt getrennt.
Nur mit ausdrücklicher Freischaltung, kein automatischer Start.
Für einen separat freigegebenen Aufbau kann der Vordergrunddienst mit
[`--local-engineering PROFIL`](docs/PROFIBUS.md#lokale-standansicht-direkt-mit-dem-dienst-koppeln)
die Pipe und eine kurzlebige lokale HTTP-Leseansicht selbst einrichten.
Keine Dienstbefehle im Browser. Das Terminal behält die Startbestätigung
und den Abbruch; die normale Engineering-Instanz ist nicht beteiligt.
Die eigene Seite **Standvergleich** zeigt unter **Profil öffnen → ST-Text
und Prüfsummen** die gewählte Kopie ohne Simulator oder Betriebsanzeige.
**Stand abfragen** sendet nur die Prüfsumme von Plan und ST.

Im [Mischprofil-Editor](docs/PROFIBUS.md#dienststand-im-mischprofil-editor-abfragen)
unter **Dienststand · Nur lesen** mit **Stand abfragen** für bis zu
15 Sekunden vergleichen. **Abfrage beenden** schließt nur die Anzeige.
Plan und ST beziehen sich auf den Entwurf, die Dateibytes auf die beim
Serverstart geladene Referenz. Kein Nachweis für RUN, STOP oder AUS.
Eine [kopierte Momentaufnahme des Dienstes](docs/PROFIBUS.md#kopierten-dienststand-lokal-vergleichen)
lässt sich lokal mit dem Entwurf vergleichen, auch mit einem Beispiel ohne Bus.
Die letzte Zeile eines erfolgreichen Prüflaufs lässt sich im Mischprofil-Editor
[lokal mit dem Entwurf vergleichen](docs/PROFIBUS.md#entwurf-mit-abgeschlossenem-lauf-vergleichen).
Mit den zugehörigen Runden ab #1 zeigt die [lokale Nachschau](docs/PROFIBUS.md#signalverlauf-im-mischprofil)
zwei Signalspuren und die Startabstände. Zum Ausprobieren ohne Bus gibt
es einen [synthetischen Verlauf](examples/mischprofil.verlauf.txt).
Die optionale [Rundenprüfsumme V2](docs/PROFIBUS.md#rundenprüfsumme-für-vollständige-kopien)
erkennt versehentlich vermischte Kopien vor Anzeige und Nachrechnung.
[Beispiel mit Prüfsumme](examples/mischprofil.verlauf-v2.txt) · kein
Echtheits- oder Abschlussnachweis.
Der optionale [Revisionsbeleg](docs/PROFIBUS.md#dienstlauf-an-eine-paketrevision-binden)
unterscheidet auch Pakete mit identischem Ziel-ST. Für V2, KOP und FUP
lässt sich der [vollständige Verlauf im Engineering](docs/PROFIBUS.md#revisionslauf-im-engineering-anzeigen)
mit Originalrevision, getrennt notiertem Sollhash, Projekt, Kanaldatei
und Ziel vergleichen. Das Diagramm zeigt die Berichtswerte. Die Nachrechnung
`profile_replay.py --revision V2 SHA256 0001.sentinel-rev verlauf.txt`
prüft denselben vorher festgehaltenen Sollhash wie der Dienst.
Mit [`--grafik-revision KOP` oder `--grafik-revision FUP`](docs/PROFIBUS.md#signalfolgen-direkt-aus-der-originalrevision-nachrechnen)
kannst du die Originalgrafik und das Ziel-ST direkt aus der Revision
nachrechnen und die Symbolfolgen mit den Berichtswerten vergleichen.
Mit `profile_replay.py` lassen sich alle Ausgangswörter
[lokal nachrechnen](docs/PROFIBUS.md#historische-rechenwerte-lokal-nachrechnen).
[`--ea-probe`](docs/PROFIBUS.md#v2-originalpaar-an-historischen-eingängen-prüfen)
prüft danach ein separates V2-ST-Original an denselben Eingängen.
Das [Beispiel mit TON und CTU](examples/zeitzaehler.verlauf-v2.txt) zeigt
den gemeinsamen Schaltzeitpunkt und den Vorrang des Zähler-Resets.
Für einen V2-Verlauf vergleicht [`--rueckmeldung S5.Q15 S7.I30`](docs/PROFIBUS.md#rückmeldeeingang-mit-der-nullvorgabe-vergleichen)
den ausdrücklich gewählten Eingang mit der Nullvorgabe. Im
[Beispiel](examples/mischprofil.rueckmeldung.txt) stimmen alle Rechenwerte,
aber der Eingang ist zweimal aktiv. Das ist kein Nachweis eines Busbefehls.
Für vollständige KOP- und FUP-Pakete zeigt die
[Nachrechnung mit Quellsymbolen](docs/PROFIBUS.md#signalfolgen-eines-grafikpakets-nachrechnen)
die Eingangsfolge je Symbol und stellt Grafik, ST und Bericht gegenüber.
Im Engineering zeigt das [Zeitdiagramm mit Quellsymbolen](docs/PROFIBUS.md#historische-signalspuren-mit-quellsymbolen)
die eingefügten Werte zu den gewählten Kanälen, ohne sie nachzurechnen.
Im [V2-Zeitdiagramm](docs/PROFIBUS.md#rückmeldung-im-zeitdiagramm)
lassen sich Rückmeldeeingang, Rechenbit und Nullvorgabe getrennt anzeigen.
**Nächste Abweichung** springt zur nächsten Runde mit aktivem Eingang.
Das ist kein Online-Status oder Nachweis der physischen Ausgänge.

Für den **Runner-Festplan V2** gibt es eine eigene lokale Zuordnung.
Im Busentwurf [Stationen 5 und 9](examples/et200l-runner.bus.json) laden und
übernehmen, [ST mit Symbolen](examples/symbolik.json) als Entwurf importieren.
Unter **ET 200L · Kanalzuordnung → Neu verbinden** an Station **ID 2,
Busadresse 9** die Kacheln `S9.I3` und `S9.Q5` nacheinander auswählen und
`Start` bzw. `Lampe` ausdrücklich zuordnen. Alternativ die
[Zuordnungsdatei](examples/et200l-runner.map.json) auswählen, Vorschau prüfen
und übernehmen. Weder das laufende Programm noch die E/A ändern sich.
Die Datei enthält den Quelltext. [Bedienung, Dateiformat und Sperren](docs/KANALZUORDNUNG.md).

**Am Simulatorserver prüfen** sendet nach gesonderter Bestätigung den
gesamten Entwurf inkl. Quelltext zum Simulator dieser Seite. Nur mit einem
dafür freigegebenen Server verwenden. Die [Zielvorschau](docs/KANALZUORDNUNG.md#aktuellen-entwurf-am-simulatorserver-prüfen)
prüft auch die Sollausgänge bei Eingängen 0, installiert oder startet aber nichts.

**Zuordnung ohne Browser erstellen:** Mit [`runner_preview.py --aus-original`](docs/KANALZUORDNUNG.md#zuordnung-aus-dem-st-original-erstellen)
das V2-ST-Original gegen seinen Sollhash prüfen und zusammen mit Festplan
und expliziter Kanalliste als neue `runner.map.json` ablegen. Kein Buszugriff.

**Stand ohne erneuten Export prüfen:** [`--original-vergleichen`](docs/KANALZUORDNUNG.md#stand-mit-dem-st-original-vergleichen)
vergleicht eine gespeicherte Zuordnung mit ST-Original, Festplan und Bindungen.
In der STOP-Konsole prüft `original-vergleichen` stattdessen den übernommenen RAM-Stand.
Gleicher V1-Zieltext allein genügt nicht.

**Zieltext ohne Bus prüfen:** `python3 -B runner_preview.py < examples/et200l-runner.map.json`
zeigt für den eingebetteten Stand `S9.Q5 := S9.I3;` und die Mehrstationssperre.
Das ist ein [Prüfbericht](docs/KANALZUORDNUNG.md#zieltext-offline-prüfen), kein
installiertes Projekt und kein Startbefehl.

**Lokaler RAM-Stand:** `python3 -B runner_service.py` öffnet eine separate
[Projektkonsole in STOP](docs/KANALZUORDNUNG.md#lokalen-ram-stand-vergleichen).
Sie übernimmt die gespeicherte Zuordnung erst nach erneuter Prüfung und
Einmalbestätigung. Originaldatei und übersetztes Runner-Ziel lassen sich
getrennt vergleichen. [`dp-vergleichen PFAD`](docs/KANALZUORDNUNG.md#ram-ziel-mit-einer-lokalen-dp-meldung-vergleichen)
prüft Stationsfolge und V1-Zielprüfsumme gegen eine lokale Runner-Meldung.
Auch ein inaktiver Abschluss kann passen. Mit `exportieren STAND ORDNER` lässt sich das erneut
geprüfte [V1-Ziel als neue Datei ablegen](docs/KANALZUORDNUNG.md#v1-datei-aus-dem-ram-exportieren).
Den Export mit `dp_runner.py DATEI --check-target --expected-target-sha256 HASH`
[offline prüfen](docs/KANALZUORDNUNG.md#exportiertes-ziel-offline-prüfen).
Der Sollwert kommt aus der STOP-Konsole. Kein Bus, keine Gerätefreigabe.
Ein separat freigegebener Buslauf kann [denselben Sollwert vor dem Öffnen prüfen](docs/PROFIBUS.md#v1-ziel-vor-dem-start-prüfen).

## Virtuelle E/A-Zuordnung (Lernstation)

[`examples/lernstation.bus.json`](examples/lernstation.bus.json) im
**PROFIBUS-Busentwurf** laden und übernehmen; [`examples/symbolik.json`](examples/symbolik.json)
über **JSON als Entwurf importieren** öffnen. Dann im Projektbaum
**Virtuelle E/A-Zuordnung → Aktuellen Bus- und ST-Entwurf koppeln** wählen.
An **Station 2 · Busadresse 9**, **Steckplatz 2** lassen sich `DI3` mit
`Start` und `DO5` mit `Lampe` verbinden. Alternativ
[`examples/lernstation.io.json`](examples/lernstation.io.json) über
**Zuordnungsdatei wählen** prüfen lassen und ausdrücklich übernehmen.

Nur für das virtuelle Profil `lernstation-v1`: keine automatische Zuordnung,
keine Steuerungs- oder Buszugriffe und keine Änderung am Plan, ST oder Modus.
Busplan V2 (Runner) sperrt die Lernzuordnung einschließlich Import und Signalprobe.
Die Signalprobe zeigt nur Werte aus einem frischen, passenden Simulator-Abbild;
der Zuordnungseditor benötigt bei vorhandenen gültigen Entwürfen keine Signalwerte.
Der lokale Download enthält **den vollständigen Bus- und ST-Entwurf samt Quelltext
und Symbolen**, auch bei Teilständen. Eine Zuordnung ist keine Freigabe und
ersetzt weder **ST prüfen** noch die serverseitige Prüfung beim Speichern.
Siehe [E/A-Zuordnung: Bedienung, Profil, Dateiformat und Prüfungen](docs/EA-ZUORDNUNG.md).

## Offline-Prüfstandsentwurf ausprobieren

1. Im Simulator [`examples/symbolik.json`](examples/symbolik.json) über
   **JSON als Entwurf importieren** laden. Nicht speichern oder RUN wählen:
   **Prüfstandsentwurf → Verwendete Kanäle ermitteln** prüft den aktuellen
   Editorentwurf. Unterstützt wird genau eine zustandslose BOOL-Zuweisung
   mit höchstens zwei verwendeten Eingängen, ohne `VAR` oder Funktionsbausteine.
2. Jeden verwendeten Kanal ausdrücklich zuordnen: für dieses Beispiel
   `S5.I0` (`Start`) → `S3.I0` (Schalter) und `S5.Q0` (`Lampe`) → `S2.Q0`
   (Schütz). `S3.I1` (Hilfskontakt) ist das zweite mögliche Eingangsziel
   und bleibt hier unbelegt. Jedes Ziel darf nur einmal belegt sein.
3. **Vorschau prüfen** zeigt `S2.Q0 := S3.I0;` und alle vier Kombinationen
   aus Schalter und Hilfskontakt: Das Schütz-Soll folgt dem Schalter, unabhängig
   vom Kontakt. Die Tabelle zeigt berechnete Sollwerte, keine Messwerte.
   Für einen Warnungstest im Entwurf `Lampe := NOT Start;` einsetzen, die
   Kanäle neu ermitteln, gleich zuordnen und erneut prüfen: Bei Schalter AUS
   und offenem Hilfskontakt ist das Schütz-Soll bereits EIN; die UI warnt davor.
4. Zuordnung, Ziel-ST und Tabelle prüfen und das Kontrollkästchen bestätigen.
   Erst dann ist **Prüfstandsentwurf herunterladen** verfügbar. Änderungen am
   Entwurf oder Mapping machen die Vorschau und Bestätigung ungültig. Der
   Download `sentinel-pruefstand-entwurf.json` ist eine separate V1-Datei
   mit `addresses: [2, 3]` und dem Ziel-ST, nicht der Simulator-Projektexport.

Die Vorschau benötigt nur den Simulator, keinen Live-Dienst. Sie ändert
weder das gespeicherte Projekt noch den Simulatorzustand. Die Bestätigung
schaltet nur den Download frei: weder Freigabe noch Inbetriebnahme,
Online-Transfer oder Vergleich mit einem laufenden Programm. Das Laden des
Downloads in den Live-Editor würde nur den lokalen ST-Entwurf ändern. Die getrennte
[Übernahme in den Dienst-RAM](docs/LIVE.md#dienststand-im-ram) ist nicht Teil dieses
Offline-Ablaufs. Für diese Prüfung die Hardwareseite nicht öffnen.

## Lokale BOOL-Daten und Standard-Funktionsbausteine

Diese Erweiterung gibt es nur im Simulatorprofil (`Runtime` und Browser-Simulator),
nicht im Live-Prüfstand, in der DP-CLI oder in der Transfervorschau. Das erweiterte
Simulatorprofil wird aktiv, wenn das erste Token nach Leerraum und Kommentaren
`VAR`, `FUNCTION` oder `FUNCTION_BLOCK` ist. Vor allen Anweisungen des
Hauptprogramms darf je ein Abschnitt `VAR ... END_VAR` und
`VAR RETAIN ... END_VAR` stehen, einzeln oder in beliebiger Reihenfolge.
Doppelte oder leere Abschnitte (auch mit nur Leerraum oder Kommentaren) sind
ST-Fehler. `VAR RETAIN` erlaubt nur `BOOL` und flache BOOL-Strukturen, die
jeweils als Ganze markiert sind, keine Timer, Zähler oder anderen FBs.
Ohne `VAR` und ohne eigene Definitionen gilt die bisherige Sprache. Das
ST-Projektformat bleibt V1 ohne bzw. V2 mit E/A-Symbolen. V3 ist dem
[Kontaktplan](docs/KOP.md), V4 dem [Funktionsplan](docs/FUP.md) und V5 der
[Schrittkette](docs/SFC.md) vorbehalten.

```st
VAR
    M : BOOL := TRUE;
    DB1 : STRUCT
        Lampe : BOOL;
        Frei : BOOL := TRUE;
    END_STRUCT;
    T1 : TON;
END_VAR
T1(IN := S5.I0 AND DB1.Frei, PT := T#1s);
DB1.Lampe := M AND T1.Q;
S5.Q0 := DB1.Lampe;
```

- Je Deklaration genau ein Name. `BOOL` und BOOL-Felder starten ohne
  Initialwert mit `FALSE`; nach `:=` sind in Deklarationen nur `TRUE` oder
  `FALSE` erlaubt. Ein `STRUCT` enthält mindestens ein benanntes BOOL-Feld,
  keine verschachtelten Strukturen. `DB1.Frei` ist les- und schreibbar, `DB1`
  als Ganzes nicht.
- ASCII-Bezeichner nach `[A-Za-z_][A-Za-z0-9_]*`, ohne Unterscheidung der
  Groß-/Kleinschreibung. Lokale Bezeichner dürfen je Namensteil höchstens
  64 Zeichen lang sein: Bei `DB1.Frei` gilt die Grenze separat für `DB1`
  und `Frei`. Für V2-E/A-Aliase ändert sich die Namenslänge nicht.
  Lokale Namen sind über beide Deklarationsabschnitte hinweg eindeutig,
  Feldnamen innerhalb ihrer Struktur. Beide dürfen nicht mit E/A-Symbolen,
  ST-Schlüsselwörtern, FB-Typnamen oder `S` gefolgt von Ziffern kollidieren.
  Als V2-E/A-Symbole bleiben `TON`, `TOF`, `TP`, `CTU`, `CTD`, `R_TRIG` und
  `F_TRIG` weiterhin zulässig.
- Insgesamt höchstens 256 BOOL-Speicherplätze einschließlich Strukturfeldern
  und zusätzlich höchstens 64 FB-Instanzen. Die bisherigen ST-Grenzen gelten
  weiter (65 536 Zeichen, 65 536 Auswertungsschritte pro Programm, 256 pro
  Ausdruck, 32 Verschachtelungsebenen). Direkte E/A-Adressen und Symbole
  behalten ihre Regeln: Eingänge nur lesen, Ausgänge nur schreiben. Fehler
  im ST werden weiterhin mit 1-basierter Zeile und Spalte gemeldet.
- Jede deklarierte FB-Instanz muss genau einmal im Programm aufgerufen werden
  und läuft damit genau einmal pro RUN-Scan. Alle Pins sind Pflicht und werden
  mit `:=` benannt, in beliebiger Reihenfolge, ohne doppelte oder unbekannte
  Pins. Bei den Bausteinen in der folgenden Tabelle ist `.Q` als BOOL lesbar,
  aber nicht schreibbar. Anweisungen laufen in Quellreihenfolge: Vor einem
  Aufruf liest man an `.Q` den bisherigen Wert, danach den neu berechneten.
  Mehrfaches Lesen führt den FB nicht erneut aus. Auch lokale Zuweisungen
  wirken für alle folgenden Anweisungen sofort. Für die qualifizierten
  Bausteine gelten eigene Regeln: [`STD.SCALE_U16`](docs/ANALOGWERTE.md) und
  [`STD.PID_U16`](docs/PID.md). Ihre Ausgänge dürfen in ST erst nach dem Aufruf
  gelesen werden.

| Typ | Aufrufbeispiel (Instanz zuvor deklarieren) | Verhalten pro Scan |
| --- | --- | --- |
| `R_TRIG` | `F1(CLK := S5.I0);` | `.Q` ist einen Scan lang wahr, wenn `CLK` von `FALSE` auf `TRUE` wechselt. Das Flankengedächtnis startet bei `FALSE`; schon ein erstes `TRUE` zählt. |
| `F_TRIG` | `F1(CLK := S5.I0);` | `.Q` ist einen Scan lang wahr beim Wechsel von `TRUE` auf `FALSE`. Ein anfängliches `FALSE` ist keine Flanke. |
| `TON` | `T1(IN := S5.I0, PT := T#100ms);` | Beim ersten Scan mit `IN = TRUE` startet die Zeit. `.Q` wird ab `PT` wahr, bei `PT = 0` sofort. `IN = FALSE` setzt `.Q` und `.ET` zurück. |
| `TOF` | `T1(IN := S5.I0, PT := T#100ms);` | Bei hohem `IN` ist `.Q` sofort wahr und `.ET = 0`. Ab fallender Flanke bleibt `.Q` bis **vor** `PT` wahr, am Grenzwert wird es falsch. Bei `PT = 0` gibt es keine Nachlaufzeit. Bleibt `IN` niedrig, bleibt `.ET` nach Ablauf auf `PT`. |
| `TP` | `T1(IN := S5.I0, PT := T#100ms);` | Eine steigende Flanke startet einen Impuls bis **vor** `PT`, auch wenn `IN` zwischendurch fällt. Flanken während des Impulses und im Scan, der den Ablauf feststellt, starten ihn nicht neu. Bei `PT = 0` entsteht kein Impuls. Nach Ablauf bleibt `.ET` auf `PT`, solange `IN` hoch ist; bei niedrigem `IN` geht `.ET` auf 0 und die nächste steigende Flanke kann starten. |
| `CTU` | `C1(CU := S5.I1, R := S5.I2, PV := 3);` | Start bei `.CV = 0`, steigende `CU`-Flanken zählen bis `PV`. `R` hat Vorrang und setzt `.CV = 0`. Nach dem Aufruf ist `.Q` bei `.CV >= PV` wahr, bei `PV = 0` also auch beim Reset. |
| `CTD` | `C1(CD := S5.I1, LD := S5.I2, PV := 3);` | Start bei `.CV = 0` und `.Q = TRUE`. `LD` hat Vorrang und lädt `PV`; steigende `CD`-Flanken zählen abwärts bis 0. `.Q` ist bei `.CV = 0` wahr. |

Die BOOL-Pins akzeptieren boolesche Ausdrücke. `PT` verlangt ein Zeitliteral
`T#<Ganzzahl>ms` oder `T#<Ganzzahl>s` ohne Leerzeichen, Vorzeichen oder
Nachkommastellen; der Bereich ist 0 bis 86 400 000 ms einschließlich
(`T#86400s`). `PV` verlangt ein dezimales Ganzzahlliteral zwischen 0 und
65535, beide Grenzen eingeschlossen. Reset (`R`) und Laden (`LD`) übernehmen
den aktuellen Pegel des Zähleingangs ins Flankengedächtnis: Bleibt der
Eingang danach hoch, zählt das nicht als neue Flanke.

Für eine [TON-Probe mit historischen Mischprofil-Eingängen](docs/PROFIBUS.md#einschaltverzögerung-mit-historischen-eingängen-prüfen)
gibt es `profile_replay.py --ton`: Im Beispiel erreicht die Einschaltzeit
genau bei +150 ms den Sollwert von 60 ms. Mit [`--tof` und `--tp`](docs/PROFIBUS.md#ausschaltverzögerung-und-impuls-mit-historischen-eingängen-prüfen)
lassen sich Nachlauf und Impulsdauer bei derselben Eingangsfolge vergleichen.
Bei [Verläufen mit Paketrevision](docs/PROFIBUS.md#timer-mit-einer-paketrevision-nachrechnen)
prüft `--revision` zuerst Originalarchiv, Sollhash, beide Belegzeilen,
Ziel-ST und STOP. Der Timer wird separat neu berechnet.
Für [einzelne Eingangsbilder](docs/PROFIBUS.md#timer-mit-einzelnen-eingangsbildern-prüfen)
hält der Speicheradapter den Timerzustand bis zum letzten Scan.
Die Proben ändern weder den ST-Export noch den Busbetrieb.

Alle Bausteine eines Scans verwenden denselben `now_ns`-Zeitpunkt. Timer
werden nur im Scan ausgewertet; `.ET` zeigt ganze abgelaufene Millisekunden,
nach unten gerundet und auf `PT` begrenzt. BOOL-Werte und FB-Zustände bleiben
innerhalb eines RUN erhalten. STOP und Scanfehler setzen die Sollausgänge
auf null und die nicht markierten lokalen Werte und FBs auf ihre Initialwerte.
Markierte Werte bleiben auf dem zuletzt übernommenen Stand; Zuweisungen eines
fehlgeschlagenen Scans werden verworfen. Ein geänderter Projektstand setzt
auch markierte Werte auf ihre Initialwerte zurück. Erneutes Speichern desselben
Projektstands erhält die markierten Werte. Die Projektdatei und der Export
enthalten keine Laufwerte, nur das Programm mit seinen Deklarationen und
Initialwerten sowie Stationen und ggf. E/A-Symbole.

`Runtime.retained_values()` liefert eine neue, flache Kopie (`dict[str, bool]`)
nur der markierten Werte mit kanonischen Großbuchstabennamen, z. B.
`{"MERKZUSTAND": true, "DB.FREI": false}`. `Runtime.restore_retained(values)`
übernimmt nur in STOP und nur ein vollständiges Abbild mit exakt diesen Namen
und echten `bool`-Werten (keine `0`/`1`); ungültige Abbilder werden nicht
teilweise übernommen. Beide Methoden machen keine Datei-E/A.

Im erweiterten Simulatorprofil enthält `Runtime.state()` (auch über `/api/state`)
zusätzlich `locals`, eine flache Map mit Namen in Großbuchstaben, etwa
`{"M":true,"DB1.FREI":true,"T1.Q":false,"T1.ET":10,"C1.Q":false,"C1.CV":1}`.
Im bisherigen Profil ohne `VAR` und ohne eigene Definitionen fehlt die Map.
Die Zahlen `.ET` (Timer) und `.CV` (Zähler) dienen
nur der Anzeige im Zustand; sie sind keine ST-Ausdrücke und keine
Zuweisungsziele.

### Lokale ST-Werte einem Scan zuordnen

Im **Projekteditor → Beobachtung · Lokale Werte** zeigt **RUN · Scan #…**
die Werte eines vollständig übernommenen Simulatorzyklus. Die Anzeigetypen
unterscheiden BOOL, TIME (Millisekunden), UINT (Zählerstand oder Wort),
DINT (vorzeichenbehafteter Regelfehler) und den I-Anteil als Festkommazahl.
Das sind Anzeigeformate, keine zusätzlichen ST-Deklarationen. Ein BOOL-Feld
namens `DB1.VALUE` bleibt BOOL.

Mit [zeitzaehler.json](examples/zeitzaehler.json) wie unten beschrieben
starten. Bei gehaltenem `Start` ab einer Sekunde im selben Scan
`T1.ET = 1000 ms` und `DB1.LAMPE = TRUE` prüfen. Bei einer Änderung im
ST-Entwurf verschwinden die lokalen Werte. Nach Rückkehr zum gespeicherten
Stand auf eine neue Abfrage warten. In **STOP** zeigt die Tabelle den
abgefragten Simulatorzustand einschließlich erhaltener RETAIN-Werte, keine
aktive Auswertung. Das gilt auch bei STOP nach einem Scanfehler.

- Nur eine neue Antwort auf `GET /api/state` kann die Anzeige bestätigen,
  nicht die Antwort auf einen Schreibauftrag. Bei einem RUN mit lokalen
  Werten liefert der Simulator nach dem ersten erfolgreichen Scan zusätzlich
  z. B. `"local_scan":{"scan_seq":6,"age_ms":13}`. Die Sequenz zählt
  erfolgreiche RUN-Scans der Runtime. Das Alter seit Scanbeginn ist auf
  ganze Millisekunden aufgerundet. Ist die monotone Uhr fehlerhaft oder
  rückläufig, fehlt der Nachweis. Das Feld ist kein Projektbestandteil.
- Nach **1500 ms** abzüglich Scan-Alter und gesamter Abfragezeit werden
  die Werte ausgeblendet. In STOP zählt die Zeit seit Abfragestart. Ein
  erneut gelesener RUN-Scan verlängert die Frist nicht. Die Seite prüft
  die Frist per Timer und bei Aktualisierungen; Browser können Timer verzögern.
  Eingänge im E/A-Monitor können bereits neuer sein als der gezeigte Scan.
- Ohne Scanbeleg oder Laufkennung (`run_epoch`) erscheinen keine RUN-Werte.
  Widersprüchliche lokale Werte oder Sollausgänge derselben Sequenz sperren
  diese Probe. Bei einem abweichenden Entwurf, Projektkonflikt, verdeckten
  Tab oder Verbindungsverlust bleiben die Werte bis zum nächsten passenden
  Abruf leer. Der Browser fragt alle 750 ms ab; kurze Impulse und ganze
  Scans können fehlen. Kein Hardware- oder Rückmeldenachweis.

Lokale Prüfbefehle im Projektverzeichnis:

```sh
python3 -m unittest tests.languages.test_st_program
python3 -m unittest tests.languages.test_st_blocks
python3 -m unittest tests.languages.test_flow
node --test tests/web/engineering-ui.test.cjs
```

### Beispiel: Einschaltverzögerung und Aufwärtszähler

Nur im Simulator ausprobieren, nicht am Hardware-Prüfstand. Die Sollausgänge
stehen im E/A-Monitor; die internen Werte sind unter **Beobachtung · Lokale
Werte** im Projekteditor ablesbar.

1. **STOP** wählen, über **JSON als Entwurf importieren**
   [`examples/zeitzaehler.json`](examples/zeitzaehler.json) laden,
   **ST prüfen** und **Projekt speichern** wählen. Im E/A-Monitor `S5.I0`,
   `S5.I1` und `S5.I2` auf 0 stellen, dann **RUN** wählen. Beide Sollausgänge
   `S5.Q0` und `S5.Q1` bleiben 0.
2. `S5.I0` (`Start`) auf 1 stellen und halten. `S5.Q0` bleibt zunächst 0 und
   wird im ersten Scan ab einer Sekunde nach Erfassung des hohen Eingangs 1.
   `DB1.LAMPE` folgt `T1.Q`; `T1.ET` erreicht 1000. `S5.I0` wieder auf 0
   stellen: Im nächsten Scan sind `S5.Q0` und `T1.ET` wieder 0.
3. `S5.I1` (`Zaehlimpuls`) dreimal von 0 auf 1 schalten, dazwischen wieder auf
   0. Jeden Pegel bis zur Übernahme im E/A-Monitor stehen lassen. `C1.CV`
   steigt auf 1, 2 und 3; `S5.Q1` wird erst beim dritten Impuls 1. Ein
   gehaltenes `S5.I1` zählt nicht weiter.
4. `S5.I1` nach dem dritten Impuls auf 1 lassen und `S5.I2` (`Reset`) auf
   1 stellen: `C1.CV` und `S5.Q1` gehen auf 0. `S5.I2` wieder auf 0 stellen,
   nachdem der Reset im Scan übernommen wurde. Solange `S5.I1` auf 1 bleibt,
   zählt der Zähler nicht neu. `S5.I1` wieder auf 0 stellen und **STOP**
   wählen. Beide Sollausgänge sind 0; `DB1.FREIGABE` hat wieder den
   Initialwert `TRUE`.

### Beispiel: Remanenz mit Setzen und Rücksetzen

Nur im Simulator, mit einem frischen, separaten Projektpfad ausprobieren,
z. B. `python3 server.py --project data/remanenz-demo.json`. Nicht parallel
zu einem anderen Simulator auf demselben Port starten und nicht den
Hardware-Prüfstand öffnen.

1. Im Browser **STOP** wählen, [`examples/remanenz.json`](examples/remanenz.json)
   über **JSON als Entwurf importieren** laden, **ST prüfen** und
   **Projekt speichern** wählen. Im E/A-Monitor `S5.I0` und `S5.I1` auf 0
   stellen. **RUN** wählen: `S5.Q0` und `MERKZUSTAND` sind 0 bzw. `FALSE`.
2. `S5.I0` auf 1 stellen, bis `S5.Q0` auf 1 geht; danach `S5.I0` wieder auf 0
   stellen. `S5.Q0` bleibt 1 und unter **Beobachtung · Lokale Werte** bleibt
   `MERKZUSTAND` `TRUE`. `S5.I1` löscht den Wert und hat Vorrang, falls beide
   Eingänge 1 sind. Für den Wiederanlaufnachweis beide Eingänge auf 0 und
   `MERKZUSTAND` auf `TRUE` lassen.
3. **STOP** wählen: `S5.Q0` muss 0 sein, `MERKZUSTAND` bleibt `TRUE`. Den
   Simulator im Startterminal mit **Strg+C** beenden (alternativ geordnet mit
   `SIGTERM`). Auf das Prozessende warten: `data/remanenz-demo.json.retain.json`
   liegt jetzt separat neben der Projektdatei.
4. Den Simulator mit demselben Befehl neu starten und die Browserseite neu
   laden. Die Checkpoint-Datei ist jetzt verbraucht. Ohne einen Eingang zu
   betätigen, im E/A-Monitor prüfen: **STOP**, beide Eingänge und `S5.Q0` auf 0,
   aber `MERKZUSTAND` weiterhin `TRUE`. Erst **RUN** wählen: Schon der erste
   RUN-Scan kann den Sollausgang aus dem alten Merkzustand einschalten; in
   diesem Beispiel wird `S5.Q0` trotz beider Eingänge auf 0 wieder 1. Das
   unterscheidet den Wiederanlauf von einem Kaltstart mit Initialwert `FALSE`.
5. `S5.I1` auf 1 stellen, bis `S5.Q0` auf 0 geht und `MERKZUSTAND` `FALSE`
   anzeigt. `S5.I1` wieder auf 0 stellen: Beides bleibt zurückgesetzt. **STOP**
   wählen und den Simulator geordnet beenden.

## Eigene BOOL-Funktionen und Funktionsbausteine

Eine oder mehrere Definitionen stehen am Programmanfang, noch vor den
Deklarationen und Anweisungen des Hauptprogramms. Eine `FUNCTION Name : BOOL`
endet mit `END_FUNCTION` und muss dem eigenen Namen ausdrücklich das Ergebnis
zuweisen. Sie ist zustandslos: `VAR`-Werte werden bei jedem Aufruf frisch
initialisiert. Funktionen dürfen auch verschachtelt in BOOL-Ausdrücken und in
FB-Körpern aufgerufen werden. Ein Hauptprogramm, das nur eine Funktion aufruft,
braucht kein eigenes `VAR`.

Ein `FUNCTION_BLOCK Name` endet mit `END_FUNCTION_BLOCK`. Seine Instanzen werden
nur im normalen `VAR` des Hauptprogramms deklariert und müssen je einmal
aufgerufen werden. In RUN behalten `VAR` und `VAR_OUTPUT` ihren Stand je
Instanz über Scans hinweg. Aus dem Hauptprogramm sind nur die Ausgänge
lesbar, z. B. `A.Aktiv`. Vor dem Aufruf liest eine Anweisung den bisherigen
Ausgangswert, danach den neu berechneten: Maßgeblich ist die Quellreihenfolge.
Mehrfaches Lesen führt den FB nicht erneut aus. STOP und Scanfehler setzen
nicht remanente Werte einschließlich der FB-Instanzen zurück. In `state()["locals"]`
sind die Ausgänge als `A.AKTIV` usw. sichtbar, nicht die privaten Werte.

- Je Deklaration ein ASCII-Name und nur `BOOL`. `VAR_INPUT` ist schreibgeschützt;
  alle Eingangspins müssen einmal mit `:=` benannt werden, in beliebiger
  Reihenfolge und ohne unbekannte Pins. `VAR_OUTPUT` gibt es nur in FBs.
  `VAR` und `VAR_OUTPUT` starten ohne Initialwert mit `FALSE`; als Initialwert
  ist nur `TRUE` oder `FALSE` zulässig. Keine Schleifen oder Rekursion, kein
  `RETAIN` in Definitionen oder für FB-Instanzen.
- Definitionen können weder direkt noch über Aliase auf E/A zugreifen. Ein
  lokaler Pin darf wie ein E/A-Alias im Projekt heißen; er bezeichnet dann
  nur den Pin. Namen werden ohne Beachtung der Groß-/Kleinschreibung verglichen;
  lokale Namen in Definitionen dürfen keinen globalen Bausteinnamen verdecken.
- Höchstens 32 eigene Definitionen, 8 Funktionsebenen (auch in Argumenten),
  256 BOOL-Plätze pro Definition (einschließlich Pins und ggf. Ergebnis),
  256 BOOL-Plätze und insgesamt 64 eigene oder Standard-FB-Instanzen im
  Hauptprogramm. Die bisherigen Text- und Ausdrucksgrenzen gelten weiter.
  ST prüfen begrenzt die transitive Arbeit pro Scan auf 65 536 Schritte:
  Wiederholte Aufrufe, Argumente, Frame-Aufwand und aufgerufene Körper zählen
  mit. ST-Fehler wie fehlende Pins oder überschrittene Aufrufgrenzen erscheinen
  in **ST prüfen** mit 1-basierter Zeile und Spalte.

Eigene Definitionen aktivieren auch ohne `VAR` im Hauptprogramm das erweiterte
Simulatorprofil (`Runtime.uses_locals`). Die DP-CLI lehnt solche Programme ab,
bevor sie den Bus öffnet. Bei einem direkten Runner-Aufruf mit bereits geöffnetem
Bus startet kein aktiver Pollbetrieb; die Abschaltung führt weiterhin die
Nullphase mit Nullpolls aus. Live-Prüfstand und Transfervorschau akzeptieren
diese Programme ebenfalls nicht. Daraus entsteht keine Hardwarefreigabe.

### Beispiel: Zeitfreigabe mit eigenem FB und Standardbausteinen

Im Simulator in **STOP** [zeitfreigabe.json](examples/zeitfreigabe.json)
über **JSON als Entwurf importieren** laden, **ST prüfen** und **Projekt
speichern**. Mit den Eingängen auf 0 **RUN** wählen. S5.I0 kurz setzen
und nach der Übernahme zurücknehmen: Der eigene Merker hält S5.Q0.
Nach mindestens 20 ms ohne Sperre (S5.I2) setzt TON den Ausgang S5.Q1.
R_TRIG setzt S5.Q2 nur im ersten Scan mit aktiver Zeitfreigabe. Ein solcher
Impuls kann zwischen zwei Browserabfragen liegen. S5.I1 löscht den Merker.

Mit 10 ms **Prüfuhr** ergibt sich folgende Folge. Die Zeitwerte sind
vorgegeben, nicht am Raspberry Pi gemessen:

| Zeit (ms) | 0 | 10 | 20 | 30 | 40 | 50 |
|---|---:|---:|---:|---:|---:|---:|
| S5.IW | 0 | 1 | 0 | 0 | 0 | 2 |
| S5.QW | 0 | 1 | 1 | 7 | 3 | 0 |

Nach STOP sind Ausgänge, Merker und Timer zurückgesetzt. Den Ablauf mit
dem [lokal gebauten Rust-Kern](docs/RUST.md) und der Python-Referenz ohne
Listener nachprüfen: `python3 -B -m unittest -v tests.native.test_rust_pou_blocks.TimedPouTests.test_example_with_exact_timer_boundary_and_stop`.
Ohne Bibliothek wird der Test übersprungen.

### Beispiel: Zwei unabhängige Merker

Nur im Simulator: **STOP** wählen, [`examples/bausteine.json`](examples/bausteine.json)
über **JSON als Entwurf importieren** laden, **ST prüfen** und **Projekt speichern**.
Das V1-Projekt enthält nur Station 5. `Freigabe` berechnet `Start AND NOT Sperre`;
`MerkerFB` nutzt die Funktion, um sich ein Setzsignal bis zum Löschen zu merken.
`A` verwendet `S5.I0` zum Setzen und `S5.I1` zum Löschen, `B` entsprechend
`S5.I2` und `S5.I3`. Beide Ausgänge werden im Beispiel nach dem jeweiligen
Aufruf gelesen.

Alle vier Eingänge zunächst auf 0 stellen und **RUN** wählen. Dann die Tabelle
von oben nach unten abarbeiten; nur die genannten Bits sind jeweils auf 1.
Jeden Pegel bis zur nächsten Übernahme in der Anzeige stehen lassen. Die
Sollausgänge stehen im E/A-Monitor; `A.AKTIV` und `B.AKTIV` unter
**Beobachtung · Lokale Werte** müssen den beiden Ausgängen entsprechen.

| Eingänge auf 1 | `S5.Q0`, `S5.Q1` | Nachweis |
| --- | --- | --- |
| keine | 0, 0 | Startzustand |
| `S5.I0` | 1, 0 | A setzen |
| keine | 1, 0 | A hält |
| `S5.I2` | 1, 1 | B unabhängig setzen |
| `S5.I0`, `S5.I1` | 0, 1 | Löschen hat bei A Vorrang |
| keine | 0, 1 | B hält weiter, A bleibt gelöscht |

Für die Vorrangzeile zuerst `S5.I2` ausschalten und `S5.I0` einschalten, dann
`S5.I1` zuschalten. Beim Übergang zur letzten Zeile zuerst `S5.I0` ausschalten,
dann `S5.I1`, damit A nicht erneut gesetzt wird. In **STOP** sind beide
Sollausgänge 0 und beide beobachteten FB-Ausgänge `FALSE`; mit Eingängen auf 0
bleibt das auch nach erneutem **RUN** so. Als Diagnoseprobe im Entwurf
`Loeschen` nur im Aufruf `A(...)` in `Falsch` ändern: **ST prüfen** meldet
an diesem Pin einen Fehler; den Entwurf nicht speichern.

### Neue Kernabhängigkeit

`sentinel/languages/st_pou.py` ist eine neue Pflichtabhängigkeit des ST-Kerns, auch für Altprogramme
ohne eigene Funktionen oder Funktionsbausteine.

## Wiederverwendbare ST-Bibliothek (2g)

Eine Bibliothek ist eine lokale UTF-8-Textdatei mit der Endung `.st` und
höchstens 65 536 Bytes. Ihre erste Zeile muss exakt dem Muster
`(* SENTINEL LIBRARY Name 1.0.0 *)` entsprechen, ohne BOM, vorangestellte
Leerzeile oder zusätzliche Leerzeichen. `Name` entspricht
`[A-Za-z][A-Za-z0-9_]{0,15}`; die Version hat drei dezimale Komponenten von
je 0 bis 999 ohne führende Nullen. Danach folgt mindestens eine eigenständige
`FUNCTION`- oder `FUNCTION_BLOCK`-Definition, aber kein Hauptprogramm und
kein Haupt-`VAR`. Jeder exportierte ST-Name beginnt mit `Name_` und endet
mit dem Suffix zur Kopfversion (für `1.0.0`: `_V1_0_0`), mit mindestens
einem Zeichen zwischen Präfix und Suffix. Für ST-Namen spielt Groß- und
Kleinschreibung keine Rolle. Die isolierte ST-Prüfung lässt keine unaufgelösten
Referenzen auf Bausteine oder Daten des Zielprojekts zu.

Die Bibliotheksvorschau prüft anschließend auch den vollständigen Entwurf
mit eingebetteter Bibliothek, Stationen und ggf. Symbolen. Es gelten weiterhin
die ST- und Projektgrenzen, insbesondere höchstens 32 eigene Definitionen
im Gesamtprogramm und höchstens 64 KiB für die serialisierte Projektdatei
(einschließlich JSON und Symbolen). Beim Einfügen steht der gesamte
Bibliotheksquelltext samt Kopfkommentar vor dem bisherigen ST. In beiden
Textteilen werden Zeilenenden auf LF normalisiert; nichts wird abgeschnitten.
Endet die Bibliothek nicht mit LF, wird genau ein LF ergänzt.

Das ST-Projektformat bleibt unverändert: V1 ohne und V2 mit Symbolen speichern
den eigenständigen ST-Text in `program`. V3-Kontaktpläne und V4-Funktionspläne
nutzen keine ST-Bibliotheken. Der ST-Snapshot enthält keine
externe Referenz und lädt nichts nach. Die Bindung an eine Version erfolgt
über den ausdrücklich verwendeten ST-Namen, nicht über eine automatische
Versionsauflösung oder Herkunftsprüfung. Für ein Update zuerst den bisherigen
Bibliotheksblock im Entwurf bewusst entfernen, die neue `.st`-Datei prüfen
und einfügen und Typ- und Funktionsnamen in den Aufrufen anpassen. Falls der
alte Aufruf die Vorschau blockiert, den Aufruf vor der Prüfung anpassen oder
erst in einen leeren ST-Entwurf einfügen und anschließend den angepassten
Hauptteil ergänzen. Danach erneut **ST prüfen** und bewusst speichern.
Manuelle Quelländerungen sind möglich; Kopf und Namen garantieren weder
Herkunft noch unveränderten Inhalt. Nur für den Simulator, niemals für reale
Geräte oder einen Transfer zum Hardware-Prüfstand.

### Alte ST-Projekte nach einem Grafikprojekt prüfen

Für diesen Vergleich im **Simulator** eine eigene Testkopie verwenden.
Die beiden folgenden Projekte stammen aus dem Stand vor Einführung
des Kontaktplans (`a53a1ce`). Sie enthalten ihren Baustein bereits.

1. In STOP einen Kontaktplan, Funktionsplan oder eine Schrittkette
   speichern. Dann mit **JSON als Entwurf importieren** das alte
   [V1-Projekt](examples/bibliothek-direkt.json) oder
   [V2-Projekt](examples/bibliothek-symbolisch.json) öffnen. Den
   Sprachwechsel bestätigen, den ST-Entwurf prüfen und erst dann
   **Projekt speichern**. Es wird kein Diagramm in ST übersetzt.
2. Vor RUN alle Eingänge auf 0 stellen. Beim Speichern bleiben Eingänge
   gleicher Stationsadressen im Simulator erhalten. **RUN (Start)**
   wählen. Im E/A-Monitor Setzen und Löschen gemäß Tabelle betätigen.
   Beide aktiv bedeutet Löschen. Bei manueller Bedienung die Wörter
   als stabile Zustände lesen, nicht als zeitgenau gleichzeitige Klicks.

   | Projekt | Setzen / Löschen | Eingangswörter IW | Erwartete Ausgangswörter QW |
   |---|---|---|---|
   | V1, S5 | I0 / I1 | 0, 1, 0, 3, 0, 1, 0, 2, 0, 1 | 0, 1, 1, 0, 0, 1, 1, 0, 0, 1 |
   | V2, S9 | I2 / I3 | 0, 4, 0, 12, 0, 4, 0, 8, 0, 4 | 0, 2, 2, 0, 0, 2, 2, 0, 0, 2 |

3. **STOP** setzt das Ausgangswort auf 0. Vor einem neuen RUN den
   Setzeingang zurücknehmen. Nach dem erneuten Laden von der Platte
   startet das Projekt in STOP mit IW und QW null, ohne gesetzten
   Bausteinspeicher. Den Ablauf mit der anderen Projektversion wiederholen.

Automatisierter Vergleich ohne Listener oder Bus:
`python3 -B -m unittest -k pinned_st tests.languages.test_st_library`. Der zweite Test
verwendet den [lokal gebauten Rust-Kern](docs/RUST.md) und erzwingt ihn
für die kleinen ST-Beispiele nur zum Vergleich. Ohne Bibliothek
wird dieser Zusatztest übersprungen.

### Eine Bibliothek erstellen und in zwei Projekten verwenden

1. In einem Texteditor eine neue UTF-8-Datei `Grund_1_0_0.st` anlegen und
   folgenden Text speichern. Die gleiche Datei liegt unter
   [`libraries/Grund_1_0_0.st`](libraries/Grund_1_0_0.st).

   ```st
   (* SENTINEL LIBRARY Grund 1.0.0 *)
   FUNCTION Grund_Frei_V1_0_0 : BOOL
   VAR_INPUT Start : BOOL; Sperre : BOOL; END_VAR
   Grund_Frei_V1_0_0 := Start AND NOT Sperre;
   END_FUNCTION

   FUNCTION_BLOCK Grund_Merker_V1_0_0
   VAR_INPUT Setzen : BOOL; Loeschen : BOOL; END_VAR
   VAR_OUTPUT Aktiv : BOOL; END_VAR
   Aktiv := Grund_Frei_V1_0_0(Start := Aktiv OR Setzen, Sperre := Loeschen);
   END_FUNCTION_BLOCK
   ```

2. Einen lokalen Simulator mit einem **neuen, separaten Projektpfad** starten,
   z. B. `python3 -B server.py --project data/bibliothek-direkt-demo.json`.
   Nicht parallel zu einem Simulator auf demselben Port starten und nicht
   die Hardwareseite öffnen. Im Browser **STOP** wählen, im Projekteditor
   die Stationsadresse auf `5` setzen, keine Symbole anlegen und den Inhalt
   von **Strukturierter Text (ST)** vollständig leeren. Den leeren Entwurf
   nicht speichern.
3. Unter **ST-Bibliothek · Nur Simulator** auf **.st-Datei auswählen** klicken,
   `Grund_1_0_0.st` wählen und **Bibliothek in STOP prüfen**. Die schreibfreie
   Vorschau zeigt `Grund`, Version `1.0.0`, die beiden exportierten ST-Namen
   und den Quelltext. Nun **Einfügen in ST-Entwurf bestätigen** wählen. Nur
   der Editor ändert sich; das gespeicherte Projekt und der Betriebsmodus
   bleiben unverändert. Prüfung und Einfügen sind nur bei verbundenem
   Simulator in STOP und ohne Projektkonflikt möglich. Ändert sich nach der
   Prüfung der Entwurf, die Dateiauswahl oder der relevante Simulatorzustand,
   ist eine neue Prüfung nötig.
4. Hinter `END_FUNCTION_BLOCK` im ST-Editor den Hauptteil ergänzen. Der
   Aufruf `Speicher(...)` verwendet die Funktion indirekt über den Baustein.

   ```st
   VAR Speicher : Grund_Merker_V1_0_0; END_VAR
   Speicher(Setzen := S5.I0, Loeschen := S5.I1);
   S5.Q0 := Speicher.Aktiv;
   ```

5. **ST prüfen**, dann **Projekt speichern**. Beide simulierten Eingänge
   im E/A-Monitor auf 0 stellen und **RUN** wählen: `S5.Q0` ist zunächst 0.
   `S5.I0` einschalten, bis `S5.Q0` auf 1 geht; `S5.I0` wieder ausschalten:
   Der Ausgang bleibt 1. `S5.I1` einschalten: Der Ausgang wird 0, auch wenn
   Setzen gleichzeitig anliegt. Pegel bis zur Übernahme in der Anzeige
   stehen lassen. Zum Schluss beide Eingänge auf 0 stellen und **STOP**
   wählen: Sollausgang 0, `SPEICHER.AKTIV` unter **Beobachtung · Lokale Werte**
   wieder `FALSE`. Der fertige V1-Entwurf steht zum Vergleich in
   [`examples/bibliothek-direkt.json`](examples/bibliothek-direkt.json).
6. Den ersten Simulator geordnet beenden (z. B. **Strg+C**). Einen zweiten
   Testprojektpfad verwenden, z. B. `data/bibliothek-symbolisch-demo.json`.
   In **STOP** Station `9` setzen und den ST-Editor wieder leeren. In der
   **Symboltabelle** über **Symbol hinzufügen** `Taste` → `S9.I2`,
   `ResetTaste` → `S9.I3` und `Lampe` → `S9.Q1` anlegen. Dieselbe `.st`-Datei
   wie in Schritt 3 wählen, prüfen und einfügen. Dann diesen Hauptteil
   ergänzen, **ST prüfen**, **Projekt speichern** und die Signalfolge aus
   Schritt 5 mit `S9.I2`, `S9.I3` und `S9.Q1` wiederholen, einschließlich
   **STOP**. Der fertige V2-Entwurf steht zum Vergleich in
   [`examples/bibliothek-symbolisch.json`](examples/bibliothek-symbolisch.json).
   Beide JSON-Beispiele enthalten die Bibliothek bereits vollständig; beim
   JSON-Import dieser Beispiele nicht erneut dieselbe `.st` einfügen.

**Negativproben** (nur im Testentwurf; nichts speichern):

- In einer Kopie der `.st`-Datei den Kopf auf `Grund 01.0.0` ändern oder
  hinter den Definitionen `S5.Q0 := TRUE;` anhängen. Die Prüfung muss den
  **Bibliotheksquelltext** beanstanden; Einfügen bleibt gesperrt.
- Im ungespeicherten ST-Entwurf ohne Bibliotheksblock den Aufruf aus Schritt 4
  mit `Grund_Merker_V2_0_0` als Typ eintragen und die gültige `.st` prüfen.
  Die Diagnose betrifft den **Gesamtentwurf**, weil nur `V1_0_0` existiert.
  Den Typ korrigieren und erneut prüfen. Nach erfolgreicher Vorschau den
  Entwurf ändern: Erst eine neue Prüfung erlaubt das Einfügen. In **RUN**
  sind Bibliotheksprüfung und Einfügen gesperrt.
- Im bereits zusammengesetzten Entwurf `Loeschen` nur im Instanzaufruf durch
  `Falsch` ersetzen. **ST prüfen** meldet den fehlerhaften Pin; die gespeicherte
  Fassung bleibt unverändert. Mit **Serverstand laden** zum gespeicherten
  Projekt zurückkehren.

**Offline-Testroutine:** Im Projektverzeichnis
`python3 -B -m unittest -v tests.languages.test_st_library` (inklusive HTTP-Handler mit
Speicherstreams, ohne Listener) und `node --test tests/web/engineering-ui.test.cjs`
(mit simulierter Browser-API) ausführen. Für die manuelle Probe oben nur
Loopback und frische, separate Testprojektpfade verwenden; der Rückweg ist
STOP, Simulator beenden und die eigens angelegten Testdateien entfernen.
Keine echten Geräte und keine externen Dienste verwenden.

## Projektverwaltung und Neustart

Stationen haben eindeutige Adressen von 0 bis 125; die 2 ist für den Master
reserviert. Stationsadressen, Programmlogik (ST-Quelltext oder KOP-, FUP- bzw.
SFC-Graph) und Symbole werden gemeinsam in STOP gespeichert.
Eine erfolgreiche Speicherung ersetzt atomar `data/project.json` (alternativ:
`--project PFAD`). Export und Import verwenden dasselbe JSON-Format. Nach einem
Serverneustart bleibt das Projekt erhalten; der Simulator startet immer in STOP
mit leeren E/A-Abbildern. Ein Browser-Reload stoppt den Zyklus nicht.

ST-Projekte ohne Symbole bleiben unverändert in Version 1 (`version`,
`addresses`, `program`). ST-Projekte mit Symbolen verwenden `version: 2` und
zusätzlich `symbols`, z. B. `[{"name":"Start","address":5,"port":"I","bit":0}]`.
`port` ist `I` oder `Q`, `bit` liegt zwischen 0 und 15. [V3](docs/KOP.md) ist
nur KOP, [V4](docs/FUP.md) nur FUP und [V5](docs/SFC.md) nur SFC. Alle Grafikformate benötigen
`graph`, `symbols` (auch leer) und ein leeres `program`. Die Projektdateigrenze
bleibt 64 KiB. V3–V5 werden beim Speichern und Export kompakt ohne Schluss-LF
geschrieben; doppelte JSON-Schlüssel sind unzulässig. **Entwurf als JSON exportieren** exportiert den
Browserentwurf; **JSON als Entwurf importieren** ersetzt nur den Entwurf.
Ein Profilwechsel mit Verlust von Entwurfslogik erfordert eine Bestätigung.
Er ändert den Serverstand erst durch Speichern des vollständigen Projekts in
STOP. Zwischen ST, KOP, FUP und SFC gibt es keine automatische Übersetzung.

### Lokaler Retain-Checkpoint (Linux-Simulator)

- Das geordnete Prozessende (auch `SIGTERM` und Strg+C) speichert nur markierte
  BOOL-Werte in `<Projektdatei>.retain.json`, etwa `data/project.json.retain.json`.
  E/A-Abbilder, Timer-, Zähler- und andere FB-Zustände sowie RUN/STOP gehören
  nicht in den Checkpoint. `sentinel/projects/retain_store.py` stellt dafür
  `restore_checkpoint(project_path, runtime)` und `save_checkpoint(project_path, runtime)`
  bereit. Der Pfad ist ein `pathlib.Path` oder `None`. Ohne Pfad wird nichts
  geladen oder gespeichert, ohne markierte Werte wird keine Checkpoint-Datei
  geschrieben. Die Datei-E/A erfolgt beim Start und Ende, nie in `scan()` oder
  `tick()`.
- Nach erfolgreichem Bind, vor dem ersten Takt und der ersten Anfrage, prüft
  der Simulator Version, Projektidentität (SHA‑256 des normalisierten Projektstands
  einschließlich Symbolen und Stationsreihenfolge), exaktes Schema und Werte,
  Inhaltsprüfsumme, Größenlimit (64 KiB), doppelte JSON-Schlüssel und dass die
  Datei regulär und kein Symlink ist. Fehlt die Datei, startet er kalt mit
  Initialwerten. Sind `VAR RETAIN`-Werte deklariert, prüft er vorher im
  Projektverzeichnis mit temporären Dateien das exklusive Anlegen, Hardlinks
  sowie Datei- und Verzeichnis-`fsync`. Schlägt die Speicherprobe fehl,
  bricht der Start ab. Ein ungültiger Checkpoint bricht den Start mit einer Fehlermeldung
  ab und bleibt unangetastet. Für einen gewollten Kaltstart den Simulator beenden
  bzw. beendet lassen und die vorhandene `.retain.json` manuell umbenennen.
- Ein erfolgreich geladener Checkpoint wird beim Start einmalig verbraucht.
  Ein Projektwechsel A → B → A holt so keine alten Werte zurück; nach einem
  Absturz steht der bereits verbrauchte Checkpoint nicht erneut zur Verfügung.
  Beim geordneten Ende wird der neue Checkpoint im selben Verzeichnis temporär
  geschrieben, mit Datei-`fsync` gesichert und atomar per Hardlink veröffentlicht;
  danach wird das Verzeichnis synchronisiert. Vorhandene Dateien werden nicht
  überschrieben.
- Vor dem Entfernen eines geladenen Checkpoints sichert der Simulator dessen
  Inhalt in einer Recoverydatei. Schlägt das Verzeichnis-`fsync` nach dem
  Entfernen fehl und lässt sich die Wiederherstellung am ursprünglichen Pfad
  nicht bestätigen, bricht der Start ab. Die gesicherten Bytes bleiben in der
  gemeldeten Datei `.<Kennung>.retain.json.recovery`. Sie wird nicht automatisch
  geladen. Ist der ursprüngliche Checkpoint-Pfad frei, kann die gemeldete
  Recoverydatei bei beendetem Simulator dorthin verschoben werden. Nichts
  überschreiben. Ist das Entfernen des Checkpoints bereits per
  Verzeichnis-`fsync` bestätigt und scheitert nur das Löschen der Recoverydatei,
  startet der Simulator mit den übernommenen Werten und meldet eine Warnung.
- Kann das Sperrverzeichnis wegen fehlender Schreibrechte (`EACCES`) oder
  eines schreibgeschützten Dateisystems (`EROFS`) nicht angelegt werden, ist
  ein Nur-Lese-Start nur möglich, wenn eine gültige reguläre Projektdatei
  vorhanden ist, die sich beim Laden nicht ändert, keine `VAR RETAIN`-Werte
  deklariert und weder Checkpoint noch Sperrverzeichnis daneben liegen.
  Die Simulation bleibt nutzbar, aber Projektspeicherung und Retain-Datei-E/A
  sind deaktiviert. Eine belegte Sperre oder andere Sperrfehler erlauben
  keinen solchen Fallback.
- Für den schreibenden Betrieb ein lokales Linux-Dateisystem mit `flock`,
  Hardlinks und Verzeichnis-`fsync` verwenden und das Projektverzeichnis vor
  fremden Schreibzugriffen schützen. Pro Projektpfad nur einen Simulator
  betreiben und `<Projektdatei>.retain.lock` im Betrieb nicht entfernen.
  Die Sperren koordinieren kooperierende Prozesse. Nicht kooperierende Dritte
  mit Schreibzugriff können einen Verzeichniseintrag zwischen der letzten
  Prüfung und dem Entfernen austauschen. Checkpoints, temporäre Dateien,
  Recoverydateien und Sperrverzeichnisse gehören nicht in die Versionsverwaltung.
- Keine Garantie bei Stromausfall oder hartem Abbruch. Das ist eine Funktion
  des Simulators, kein Nachweis für industrielle Retain-Hardware, einen sicheren
  Wiederanlauf oder das Verhalten eines physischen Ausgangs.

### Simulator-API

Die folgenden ST-Projektformen gelten unverändert für V1/V2. V3 (KOP), V4
(FUP) und V5 (SFC) nutzen dieselben Simulatorrouten. Ihr API-Projekt enthält genau
`addresses`, `symbols`, `program` (leerer String) und `graph`, ohne `version`.
`POST /api/validate` prüft den Entwurf; `POST /api/project` speichert ihn in
STOP mit zusätzlichem `expected` für den bisherigen Serverstand. Beim Wechsel
von einem Grafikprojekt zurück zu ST muss der neue Stand vollständig sein
(`addresses`, `program`, `symbols`, ohne `graph`) und `expected` den
vollständigen bisherigen Graphprojektstand enthalten. Bei RUN für ein
Grafikprojekt muss `expected` dem vollständigen gespeicherten Projekt entsprechen.
Die Legacy-Route `/api/program` ist für Grafikprojekte gesperrt.

- `GET /api/state`, `Runtime.state()` und POST-Antworten, die den Zustand
  liefern, enthalten bei Grafikprojekten `program` als leeren String sowie
  `graph` und `symbols` (auch `[]`). Nur SFC enthält auf oberster Ebene zusätzlich
  `sfc: {active, executed}`: ID des Schritts für den Folgezyklus und ID des
  zuletzt für Ausgänge ausgewerteten Schritts (oder `null`). STOP setzt das Paar
  auf Initial-ID und `null`. `sfc` ist kein Feld im Projekt, Graphen oder in
  `expected`. Bei ST ist `symbols` wie bisher bei vorhandenen
  Symbolen enthalten, sonst darf das Feld leer sein oder fehlen.
  Nach einem fehlgeschlagenen Simulator-Scan enthält der Zustand zusätzlich
  `scan_error` (Text). Ein gültiger STOP-Scan löscht die Meldung nicht; ein
  explizites RUN oder erfolgreiches Speichern eines Projekts/Programms in
  STOP entfernt sie. Eine Entwurfsprüfung ändert sie nicht.
- KOP und FUP können auf oberster Ebene zusätzlich `observation` enthalten:
  `language`, `scan_seq`, `age_ms` und je nach Sprache `rungs` oder `nodes`.
  Die Probe gehört zum letzten erfolgreich übernommenen RUN-Scan. Sie ist
  weder Projektfeld noch Teil von `expected`. Nur ein frischer GET bestätigt
  die Browseranzeige; die Frist ist `GET-Start + 1500 ms − age_ms`.
  Siehe [Format und Zeitbasis](docs/STROMFLUSS.md#zustands-api-und-zeitbasis).
- `POST /api/project` speichert ST in STOP mit
  `{addresses, program, symbols, expected: {addresses, program, symbols}}`
  bei bisherigem ST-Stand. `expected` ist der erwartete bisherige Projektstand
  für die Konfliktprüfung. Fehlendes `symbols` in alten ST-Anfragen zählt
  wie bisher als leere Liste.
- Erfolgreiche Antworten von `GET /api/state` und erfolgreiche Zustandsantworten
  auf Projekt-, Eingabe-, Modus- und Rezeptänderungen enthalten auf oberster Ebene
  `run_epoch`: einen pro Simulator-Prozess mit `uuid4().hex` erzeugten Wert aus
  32 kleingeschriebenen Hexzeichen (`0–9`, `a–f`). Unter `server.lock` ist er an
  die Identität der aktuellen Runtime und ihre STOP-Generation gebunden. Bei
  jeder Änderung erhält er vor der nächsten Zustandsantwort oder Prüfung einen
  neuen Wert: nach jedem STOP (auch in STOP), nach einem Scanfehler, nach
  jedem erfolgreichen Projektersatz (auch bei identischem Projektinhalt) und
  nach jeder erfolgreichen Rezeptübernahme (auch bei identischen Eingangswerten).
  Das Feld gehört nicht zum Projektobjekt, zur Projektdatei, zu
  `Runtime.state()`, zu `expected` oder zur Persistenz. Es ist
  kein Geheimnis und dient nicht der Authentifizierung.
- `POST /api/mode` mit `mode: "RUN"` vergleicht vor dem Moduswechsel unter
  `server.lock` wie bisher `expected` mit dem gespeicherten Projektstand und
  zusätzlich ein mitgesendetes `run_epoch` mit dem aktuellen Wert. `run_epoch`
  steht neben `mode` und `expected`, nicht in `expected`. Ein veralteter Wert
  führt zu HTTP 409, ohne den Modus zu ändern. Grafikprojekte benötigen neben
  dem vollständigen `expected` zwingend `run_epoch`; fehlt es, folgt ebenfalls
  HTTP 409. Mit `--local-recipes` ist `run_epoch` für jeden RUN-Auftrag Pflicht;
  auch bei ST (V1/V2) führt ein fehlender Wert dann zu HTTP 409. Mit
  `--rust-scan` sind für jeden RUN-Auftrag `expected` und `run_epoch` Pflicht,
  auch wenn der Simulator das aktuelle Projekt in Python auswertet.
  Ohne beide Optionen bleiben ST-RUN-Anfragen ohne `run_epoch` nur bis
  zum ersten [Taktausfall](#taktüberwachung-und-wiederanlauf) zulässig;
  ohne `expected` weiterhin nur bei symbolfreien ST-Projekten ohne `--rust-scan`.
  STOP braucht weder `expected` noch `run_epoch` und wird durch eine veraltete
  Epoche nicht blockiert.
- Der Browser bindet RUN an den vor dem Klick sichtbaren `run_epoch`-Wert. Ein
  nachgeholtes GET ersetzt ihn für diesen Klick nicht. Nach STOP wiederholt der
  Browser kein RUN automatisch. Fehlt `run_epoch` in einer Alt- oder Mock-Antwort,
  bleibt das Browser-Verhalten für V1/V2 unverändert; für Grafikprojekte bietet
  der Browser dann kein RUN an. STOP bleibt auch bei blockiertem RUN und nach einem Timeout
  möglich. Die Regel verhindert, dass ein an die alte Epoche gebundenes RUN
  nach STOP, Scanfehler oder Projektersatz ausgeführt wird, auch ohne
  zwischenzeitlichen GET. Sie macht kein bereits vor STOP ausgeführtes RUN
  ungeschehen und schützt keine alten
  ST-Anfragen ohne Epoch.
- `POST /api/program` akzeptiert in `expected` den vollständigen bisherigen
  Projektstand `{addresses, program, symbols}`. Nur bei symbolfreien V1-Projekten
  ist wie bisher auch der bisherige ST-Text als `expected` zulässig. Bei Projekten
  mit Symbolen antwortet der Server auf eine reine ST-Erwartung mit HTTP 409.
- `POST /api/validate` prüft den vollständigen Entwurf schreibgeschützt in
  STOP und RUN. Das Prüfergebnis kommt als HTTP 200 mit `valid` (Boolean)
  und `diagnostics` (Liste). Jeder Eintrag enthält `message` (Text) und
  `field` (`program`, `symbols`, `addresses`, `project` oder `graph`).
  ST-Positionen stehen bei Verfügbarkeit in `line` und `column` (1-basiert,
  Unicode-Codepoints im LF-normalisierten Editortext). Graphfehler nennen in
  der deutschen Meldung bei KOP Netzwerk, Abschnitt, Zweig und Kontakt
  (1-basiert), bei FUP Block-ID und Pin (0 oder 1) oder die Leitungsposition
  (1-basiert), bei SFC Schritt-ID oder 1-basierte Schritt- bzw. Transitionsposition,
  soweit zuordenbar. Die Prüfung kann beim ersten Fehler enden; fehlerhaftes
  Speichern übernimmt nichts.
- `POST /api/library-preview` (`application/json`, UTF-8) erwartet genau
  `{source: string, project: {addresses, program, symbols?}}`, ohne `version`
  oder weitere Schlüssel. `st_library.preview_library(source, project)`
  prüft fachlich zuerst die Bibliothek (max. 65 536 UTF-8-Bytes, Kopf,
  Version, Exportnamen und ausschließlich eigenständige Definitionen),
  dann den kombinierten Entwurf einschließlich aller Projekt- und
  Speichergrenzen. Erfolg (HTTP 200):
  `{valid: true, name: "Grund", version: "1.0.0", exports: ["GRUND_FREI_V1_0_0", "GRUND_MERKER_V1_0_0"], program: "…vollständiger zusammengesetzter Text…"}`.
  Fachlicher Fehler (HTTP 200): `{valid: false, scope, diagnostics}` mit
  `scope: "library"` oder `"project"`; Einträge enthalten `field` (`program`,
  `symbols`, `addresses` oder `project`), `message` und ggf. `line` und
  `column` (1-basiert, im isolierten Bibliotheksquelltext bzw. kombinierten
  Entwurf). Strukturell fehlerhafte Hüllen liefern HTTP 400 mit `{error}`.
  Die API prüft nur Anfragedaten (auch in RUN; die Bedienoberfläche ist auf
  STOP beschränkt), greift auf keine Dateien zu und ändert weder Projekt
  noch Modus, startet nichts und überträgt nichts an Geräte.
- `POST /api/bench-preview` (`application/json`) arbeitet nur mit den
  Anfragedaten. `{project: {addresses, program, symbols}}` (ohne `version`,
  `symbols` optional) liefert HTTP 200 mit `channels` (`source`, `name`;
  `name` ist der Alias oder `null`). Mit zusätzlichem `mapping`, z. B.
  `{"S5.I0":"S3.I0","S5.Q0":"S2.Q0"}`, muss genau jeder verwendete
  physische Quellkanal ein zulässiges, eindeutiges Ziel haben. Die Antwort
  enthält `program` (Ziel-ST), `channels` mit `target`, `truth` (vier Zeilen
  mit den Booleans `switch`, `feedback`, `command`) und `starts_on` (Sollwert
  für Schalter AUS und offenen Hilfskontakt). Die Prüfung gleicht die
  Ziellogik für diese vier Fälle mit dem eingesandten Entwurf ab. Ungültige
  Anfragen liefern HTTP 400 mit `error`.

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

RUN im Projekteditor startet **nur die Simulation**. Entwurf, Vorschau,
Bestätigung des Offline-Downloads und Import in den separaten Live-Editor
schalten nichts. Es gibt keine automatische Zuordnung oder Umadressierung von
Projektkanälen für den Bus. Die Masteradresse S2 bleibt als Stationsadresse
im Simulator und in der festen DP-CLI gesperrt. Diese CLI und der Live-Prüfstand
führen keine V3-Kontaktpläne oder V4-Funktionspläne aus. Für das getrennte
Mischprofil lassen sich begrenzte [Kontaktpläne](docs/PROFIBUS.md#kontaktplan-als-mischprofil-prüfen)
und [Funktionspläne](docs/PROFIBUS.md#funktionsplan-als-mischprofil-prüfen)
nach manueller Kanalzuordnung in Ziel-ST übersetzen. Mit
[`simuliere`](docs/PROFIBUS.md#eingangsfolge-am-installierten-ziel-simulieren)
kannst du eine Folge künstlicher Eingangsbilder gegen das im RAM
übernommene Ziel-ST prüfen, ohne den Bus zu öffnen. Im separaten
[Speicherlauf](docs/PROFIBUS.md#speicherlauf-mit-einzelnen-eingaben-und-stop)
gibst du jedes Bild einzeln ein und beendest die Sitzung mit `stop`.
Mit [`takt-start`](docs/PROFIBUS.md#zyklischer-speicherlauf-ohne-browser)
berechnet der Kern das letzte Eingangsbild dagegen selbsttätig im gewählten
Takt, bis die vereinbarte Scananzahl erreicht ist oder du `stop` eingibst.
Mit [`--speicher --rust-takt`](docs/RUST.md#absolute-taktprüfung-im-speicherlauf)
prüft Rust zusätzlich, ob Start und Bestätigung jedes Scans im vorgesehenen
Zeitfenster lagen. Ein verpasster Takt führt zum Abbruch, nicht zum Nachholen.

Der getrennte HTTPS-Dienst auf Port 8443 verarbeitet nur das feste
V1-Prüfstandsprofil mit Master 0 und Stationen `[2, 3]`: eine boolesche
Zuweisung an `S2.Q0`, als Eingänge nur `S3.I0` und `S3.I1`, höchstens 4096
Zeichen, ohne `VAR`, Funktionen, Funktionsbausteine oder Aliase. Keine
V2–V5-Projekte und keine allgemeinen Buspläne oder Kanalzuordnungen.

Nur **Leitung** darf den lokalen Live-ST-Entwurf erst prüfen und dann nach
separater Bestätigung in den flüchtigen **Dienststand im RAM** übernehmen.
Die Vorschau berechnet vier Sollwerte, keine Messwerte. Weder Vorschau noch
Übernahme starten einen Lauf. Der nachträgliche Status-GET mit passender
Installations-ID und passendem Hash sowie einem neuen Ticket bestätigt nur den
RAM-Stand. Die 1500-ms-Frist gilt für die Anzeige des quittierten Laufs, nicht
für den RAM-Abgleich; 350 ms betreffen die einzelne Zyklusquittung bzw. den
Soll/Ist-Vergleich. Nach Dienstneustart ist eine neue Übernahme nötig.

Bei einem Benutzerwechsel, auch zur gleichen Rolle, verfallen die alte
Prüfstandsbestätigung und die Vorschau. Der Entwurf bleibt lokal. Den unter
der neuen Identität gelesenen RAM-Stand prüfen und den Prüfstand bewusst neu
bestätigen; zur Übernahme erneut Vorschau und Bestätigungsdialog nutzen.

Bei einem Timeout kann die Übernahme bereits erfolgt sein. Die Seite liest
nur den Status neu und wiederholt den POST nicht automatisch. Meldet der GET
dasselbe Ticket wie beim Übernahmeversuch, bleiben Vorschau, Übernahme und
Start gesperrt. Ein GET rotiert kein Ticket. Bei fortbestehender Sperre kann
**STOP** über erreichbares HTTPS das alte Ticket serverseitig entwerten. Danach
den RAM-Stand neu prüfen und eine spätere Aktion bewusst neu freigeben. STOP
löscht den RAM-Stand nicht und bestätigt kein physisches AUS.

Erst ein separater Start mit erneut bestätigtem Prüfstand, serverseitig
bestätigtem Startrecht, aktuellem Ticket, frischer passender Diagnose und
freiem, ungesperrtem Dienst darf exakt den installierten Stand nutzen. Alte
Bedienclients ohne `installed_id` können nicht mehr starten; der Request-Text
ist nur ein Vergleichswert, kein Ersatzprogramm. Siehe [Ablauf und API](docs/LIVE.md#dienststand-im-ram).
Der Dienststart aktiviert keinen Schaltauftrag,
ist aber nicht buszugriffsfrei: Der bisherige interne Diagnosescan
`Wire.discover()` läuft auch ohne `--client-ca` und `--users` an und wiederholt
sich periodisch. Die Live-Anleitung nicht ohne ausdrückliche Gerätefreigabe
ausführen, auch nicht zum bloßen Dienststart.
Jeder angenommene Auftrag beginnt mit einer neuen Laufzeit in STOP. Erst nach
von `Wire` bestätigter Ruhelage geht sie mit dem ersten gültigen zyklischen
Eingangsabbild in RUN und berechnet die Sollausgänge mit `Runtime.scan()`.
Ungültige Ein- oder Ausgangsabbilder ergeben keinen Programmbefehl, und
ungültige S3-Antworten bestätigen auch außerhalb des Zyklus keine Ruhelage.
STOP wird vor der Auswertung und bis unmittelbar vor dem seriellen Schreiben
geprüft, auch bei zyklischen Nullbefehlen. Der lesende
[Soll/Ist-Vergleich](docs/LIVE.md#sollist-vergleich-am-prüfstand) stellt den bei der
S3-Abtastung gültigen S2.Q0-Befehl dem gelesenen S3.I1-Hilfskontakt gegenüber.
Der erst danach busquittierte S2.Q0-Befehl und das Warten auf einen stabil offenen
Kontakt stehen separat. Die Anzeige gilt nur für einen frisch bestätigten
Zyklus (strikt unter 350 ms ab S3-Abtastung) und ändert weder Bedienung noch
Schutzlogik. Eine Busquittung, ein fehlender oder ein veralteter Vergleich sind
kein Nachweis einer physischen Abschaltung.

**Standardmäßig sind der API-Abruf von Live-Status und Diagnosedaten sowie
Übertragungsvorschau, RAM-Übernahme, Programmstart und Reset gesperrt.** Die Zugriffssperre betrifft bei der Diagnose
nur den API-Abruf, nicht den internen Busscan. Nur mit beiden Optionen
`--client-ca DATEI` und `--users DATEI` kann der Live-Dienst ein von der
lokalen Client-CA verifiziertes, gültiges TLS-Clientzertifikat einem
lokalen Benutzer zuordnen und dessen Rechte prüfen. Die Live-Seite zeigt die
bestätigte Rolle getrennt von der Prüfstandsbereitschaft. Für Simulator und
lokale DP-CLI ändert sich nichts; letztere unterliegt den lokalen
Betriebssystemberechtigungen. Siehe [Entscheidungsmatrix](docs/LIVE.md#zugriffsrechte-der-live-seite)
und [lokale Benutzerverwaltung](docs/LIVE.md#dienstbetrieb-und-lokale-benutzerverwaltung).

**STOP** bleibt auf einer erreichbaren HTTPS-Verbindung ohne Benutzerrecht,
Clientzertifikat, Status oder Ticket verfügbar; die bestehenden HTTP-Prüfungen
bleiben bestehen. Lehnt TLS ein präsentiertes ungültiges Zertifikat ab,
erreicht auch STOP den Dienst nicht. Ein Verbindungsabbruch ist kein STOP;
eine STOP-Antwort bestätigt kein physisches AUS. Ein Lauf geht ohne Browser
bis STOP oder Schutzabschaltung weiter, anders als in der zeitbegrenzten
lokalen DP-CLI (`dp_runner.py`, 1–60 s inklusive Synchronisation, danach
Nullphase). Beim Laufende geht die Laufzeit auf STOP; nach begonnener
Parametrierung folgt die separate Nullphase auch bei STOP oder abgelaufener
Zyklusfrist. Nach Fehlern gibt es keinen automatischen Wiederanlauf.
Kein Internet-Portforwarding und keine Eignung als sicherheitsgerichtete
Steuerung. Die Offline-Prüfungen belegen keine echte TLS-Erprobung oder
Inbetriebnahme. Für die Beispiele hier den Hardware-Prüfstand nicht öffnen.

## Abnahmetests

- `python3 -B -m unittest -v tests.services.test_install` und `node --test tests/web/test_live_panel.cjs`:
  Offline-Prüfungen für V1-Vorschau, flüchtige Übernahme, getrennten Start,
  Status- und Ticketwechsel. Nur In-Memory-Handler und simulierte Browser-API,
  kein echter Dienst, TLS-, Schlüssel-, Loopback- oder Gerätezugriff.
- `python3 -B -m unittest -v tests.services.test_bench_scan tests.services.test_wire_stop`: Offline-Prüfweg
  für Freigabe, echten Scan-Kern, STOP, Fehler und Nullphase mit kontrollierter
  Uhr und Transportdoubles. Prüft auch die Abbruch- und Fristgrenze vor dem
  simulierten seriellen Schreiben. Kein Browser, Netzwerk oder Gerätezugriff,
  keine Freigabe für echte Bedienung.
- `python3 -B -m unittest -v tests.services.test_live_access`: Live-Zugriffsregeln mit
  In-Memory-Handlern, ohne echten HTTPS-Listener, Netzwerk oder Geräte.
- `python3 -B -m unittest -v tests.core.test_scan_core.ScanTest tests.profibus.test_dp_runner`: prüft
  Scanabbilder, STOP und Zeitfehler sowie DP-Runden, Fristen und den Nullpfad
  mit Testbussen, ohne HTTP-Server, echte Geräte oder Netzwerk. Der optionale
  DPM1-Fall in `tests.profibus.test_dp_runner` wird ohne pyprofibus/pySerial übersprungen.
- `python3 -B -m unittest tests.profibus.test_runner_restart tests.profibus.test_shadow_lock`: prüft
  [Wiederanlaufsperre und Betriebsvoraussetzungen](docs/PROFIBUS.md#wiederanlaufsperre-des-festen-runners)
  mit temporären Verzeichnissen, Kindprozessen und Ausgabefehlern. Die feste
  DP-CLI benötigt eine beschreibbare, blockierende Standardausgabe und für
  jeden Buslauf den geschützten Ordner `/var/lib/sentinel-dp-runner`.
- `python3 -B -m unittest tests.profibus.test_runner_shutdown`: prüft den
  [Abschluss des festen Runners](docs/PROFIBUS.md#abschluss-des-festen-runners)
  mit STOP vor der Nullphase, verspäteten Schreibversuchen und Antworten,
  Uhr-, Transport- und Schließfehlern ohne Gerätezugriff.
- `python3 -B -m unittest tests.profibus.test_runner_shadow tests.native.test_rust_runner`: prüft am Bus-Doppel den
  [Prüfbetrieb mit Nullausgängen](docs/PROFIBUS.md#prüfbetrieb-mit-nullausgängen).
  Der [optionale Rust-Kern](docs/RUST.md#fester-dp-runner-mit-nullausgängen)
  ist beim festen DP-Runner nur zusammen mit `--shadow` zulässig.
  Der echte CLI-Schalter `--shadow` startet dagegen aktive Buskommunikation.
- `python3 -B -m unittest tests.profibus.test_dp_profile tests.native.test_rust_dp`: Offline-Mischprofil, Masterkonflikte,
  Signalfolge und alle 32 Eingangsbits ohne Bus oder Adapter.
- `python3 -B -m unittest tests.projects.test_profile_replay tests.projects.test_graph_replay`: lokale Nachrechnung,
  Grafikpaketbindung, Zeitgrenzen, Wortbreiten, Abweichungen und Abbruch ohne Bus.
- `python3 -B -m unittest tests.projects.test_graph_comparison tests.projects.test_profile_package tests.projects.test_profile_console tests.profibus.test_shadow_service`:
  Übernahme und Vergleich im RAM, erneute Übersetzung, alte Stände, getrennte
  Bestätigung und STOP mit Testdateien und Speichertransport.
- `node --test tests/web/dp-profile.test.cjs` und `python3 -B -m unittest tests.services.test_runner_preview_service`:
  Mischprofil-Editor, statische Kanalbelegung, grafische Kanalwahl, Einzelbitprobe, doppelte Schreiber,
  getrennte Beispielrunde und Nullbild, V2-Kanaldatei, Übersetzung und veraltete Antworten; DOM und Speicher-HTTP.
- `python3 -B -m unittest tests.profibus.test_dp_diagnosis tests.profibus.test_dp_identify tests.services.test_wire_stop`: Typabgleich,
  Ablehnungen und STOP an der Schreibgrenze mit Speichertransport.
- `python3 -m unittest -v`: vollständiger Testlauf mit echten lokalen
  HTTP-Listenern auf Loopback, keine reine Offline-Prüfung. Prüft Parser,
  E/A-Zyklen, STOP, Projektdateien, Konfliktbehandlung und Runner-Fehlerpfade.
  Mit pyprofibus 1.13 und pySerial im Interpreter zusätzlich DPM1 mit zwei
  virtuellen ET 200L auf einer rein emulierten seriellen Leitung (keine echten Geräte).
- `python3 -B -m unittest -v tests.monitoring.test_events`: Simulator-Fehlerhistorie mit
  kontrollierten Uhren und HTTP-Handler im Speicher, ohne Socket, Geräte oder
  Projektdatei. Referenzfolge und erwartete Ereignisse: [docs/FEHLERHISTORIE.md](docs/FEHLERHISTORIE.md#beispiel-wiederkehr-nach-einem-scanfehler).
- `python3 -B -m unittest tests.services.test_engineering`: Symbolik, Projektformate,
  Validierungs-API und HMI-Assetgrenzen (Simulator liefert die Assets aus,
  Live-/Hardware-Handler nicht; Handler-Aufrufe im Speicher ohne Listener).
- `python3 -B -m unittest -v tests.languages.test_kop`: V3-Auswertung, Projektdatei, Grenzen,
  Konfliktprüfung und Profilwechsel (temporäre Dateien und HTTP-Handler ohne
  Listener oder Geräte). Manuelle Bedienprobe: [KOP-Signalfolge](docs/KOP.md#referenzsignalfolge).
- `python3 -B -m unittest -v tests.languages.test_fup`: Offline-Prüfroutine für V4-Scan und
  STOP, Projektdatei und Grenzen, API und Profilwechsel (HTTP-Handler ohne
  Listener oder Geräte). Manuelle Bedienprobe: [FUP-Wahrheitstabelle](docs/FUP.md#wahrheitstabelle).
- `python3 -B -m unittest -v tests.languages.test_sfc`: V5-Scanfolge, STOP-Reset, Formatgrenzen,
  Profilwechsel und Epochenkonflikte (HTTP-Handler ohne Listener oder Geräte).
  Manuelle Bedienprobe: [SFC-Signalfolge](docs/SFC.md#signalfolge-beide-zweige-warten-reset-und-stop).
- `node --test tests/web/logic-builder.test.cjs`: grafischer Assistent.
- `node --test tests/web/kop.test.cjs tests/web/engineering-ui.test.cjs`: KOP-Editor, Projektverwaltung
  und Bedienabläufe mit simulierter Browser-API, ohne Server oder Geräte.
- `node --test tests/web/gsd.test.cjs tests/web/gsd-panel.test.cjs`: lokaler GSD-Parser und
  Sitzungskatalog (Node.js, ohne Server oder Geräte).
- `node --test tests/web/bus-plan.test.cjs`: Modell und Dateiformat des Offline-Busentwurfs
  (Node.js, ohne Server oder Geräte). Bedienfolge und Fehlerfälle: [docs/BUSPLAN.md](docs/BUSPLAN.md).
- `node --test tests/web/dp-diagnosis.test.cjs`: Offline-Dateiformat, Soll-Ist-Abgleich,
  Diagnoseblöcke und Verlauf mit synthetischen Daten, ohne Server oder Geräte.
- `node --test tests/web/runner-map.test.cjs tests/web/runner-map-panel.test.cjs`: ET-200L-Kanäle,
  explizite Verbindungen, Standvergleich, Import und Wiederherstellung.
- `python3 -B -m unittest tests.projects.test_runner_preview tests.services.test_runner_preview_service`:
  Offline-Übersetzung, Gegenprüfung im Runner-Decoder, Eingangsfolgen,
  CLI- und Fehlerfälle sowie Simulator-Prüfanfragen über Speicherstreams.
- `python3 -B -m unittest tests.projects.test_runner_service tests.projects.test_runner_export`: bestätigter
  RAM-Stand, Ablehnungen, Vergleich, Neustart, V1-Export und Speicherbus.
- `node --test tests/web/io-map.test.cjs`: Modell, Kanalprofil und Dateiformat der
  virtuellen E/A-Zuordnung, ohne Server oder Geräte. Bedien- und Fehlerprüfungen:
  [docs/EA-ZUORDNUNG.md](docs/EA-ZUORDNUNG.md).
- `node --test tests/web/hmi-model.test.cjs tests/web/hmi-panel.test.cjs tests/web/engineering-ui.test.cjs tests/web/io-map-panel.test.cjs`:
  HMI-Dateimodell, Beispielbindung, HMI-Oberfläche, ST-Snapshot und virtuelle
  E/A-Zuordnung ohne Server oder Geräte. Manuelle Bedienproben: [docs/HMI.md](docs/HMI.md).
- Prüfstandsentwurf: Browser-Ablauf oben im Simulator auf Loopback prüfen;
  für Regressionen `python3 -B -m unittest -v tests.services.test_engineering tests.languages.test_st_program`
  und `node --test tests/web/engineering-ui.test.cjs tests/web/test_live_panel.cjs`.
- Remanenz: `python3 -B -m unittest -v tests.languages.test_st_program tests.projects.test_retain_store tests.projects.test_retain_service`
  prüft unabhängig vom Browser den Scan- und STOP-Zustand, Checkpoint-Dateien
  und die Start-/Ende-Abfolge mit simuliertem Listener und Signalbehandlung
  ohne Netzwerk oder Geräte. Der Browser-Ablauf oben ist ein separater
  manueller Wiederanlaufnachweis am Simulator: alter Merkzustand trotz leerer
  Eingänge und null Sollausgängen in STOP, danach Ausgang 1 erst in RUN.
- Eigene BOOL-Bausteine: `python3 -B -m unittest -v tests.languages.test_st_pou` prüft
  Instanzzustand, STOP-Reset, Diagnosen, transitive Grenzen und die Sperren
  mit Offline-Tests ohne Geräte. Den Importentwurf und die Signalfolge im
  Simulator wie oben beschrieben prüfen.
- `node --test tests/web/st-editor.test.cjs`: ST-Editor.
- PID-Regler: `python3 -B -m unittest tests.languages.test_pid_math tests.languages.test_pid` sowie
  `node --test tests/web/st-editor.test.cjs tests/web/engineering-ui.test.cjs` für Editor und
  Beobachtung. Siehe [Offline-Referenzfolge mit kontrollierter Uhr](docs/PID.md#offline-referenzprobe-mit-kontrollierter-uhr).
- Optional `node tests/web/browser-smoke.cjs` mit installiertem jsdom 26 im Node-Modulpfad:
  headless DOM-Test gegen einen temporären Loopback-Server, ohne Schreibzugriff
  auf das laufende Webprojekt.
