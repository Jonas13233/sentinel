# Rust-Scankern für Simulator und Prüfbetrieb

Der Simulator kann größere BOOL-Programme in Rust auswerten, auch mit
Merkern, flachen STRUCTs, VAR RETAIN, Zeit- und Zählfunktionen, Flankenerkennung
oder eigenen BOOL-Bausteinen. Auch Ganzzahl-Skalierer und PID-Regler
können den optionalen Kern verwenden. Für größere Kontakt- und
Funktionspläne berechnet derselbe Kern die Ausgänge und den Stromfluss.
Für SFC berechnet er in STOP eine [Schritttabelle](#sfc-schritttabelle).
Der Parser bleibt derselbe: Er übersetzt das Programm beim Laden in begrenzte
Anweisungen. Der Simulator wählt im STOP für jedes neue Projekt genau
eine Auswertung. Pro RUN-Scan gibt es höchstens einen Aufruf der Bibliothek,
nicht einen pro Kontakt oder Zuweisung. Browser und Live-Prüfstand laden
sie nicht. Der [feste DP-Runner](#fester-dp-runner-mit-nullausgängen)
kann sie ausschließlich im Prüfbetrieb auswählen. Der getrennte
[Mischprofil-Prüflauf](PROFIBUS.md#begrenzter-mischprofil-prüflauf) kann mit
`--rust-scan` den zustandslosen BOOL-Kern einschließlich 32-Bit-Eingängen
auswählen. Die Transportlogik erhält keine berechneten Sollwerte.

Für zustandslose BOOL-Programme vergleicht die Runtime bei der Auswahl
des nativen Kerns in STOP dessen vollständiges Ergebnis für Eingänge null
mit Python. Eine Abweichung verhindert die Übernahme dieses Kerns;
beim Mischprofil erfolgt die Prüfung vor dem Startdialog und Portzugriff.
Bei nativer DP-Dekodierung prüft der Kern außerdem ein stationsabhängiges
Muster mit gesetztem höchstem Eingangsbit gegen Python. Die Vorprüfung
belegt keine allgemeine Gleichheit. Die [Ausgangsprüfung](#ausgangsabbild-vor-der-übernahme-prüfen)
erfasst auch die endgültige Worttabelle nach der Übergabe. Bei SFC
erfolgt sie für [feste Schrittbilder in STOP](#geprüfte-schrittbilder-wiederverwenden),
für dynamische Ergebnisse in jedem Scan. Ältere Messreihen enthalten
diese zusätzliche Kontrolle noch nicht.

Beim [begrenzten Vordergrunddienst](PROFIBUS.md#begrenzter-vordergrunddienst-für-mischprofile)
liest derselbe Python-Terminaladapter vom ersten Konsolenbefehl bis
zur letzten STOP-Abfrage direkt vom Eingabedeskriptor. Der Wechsel zu
einem zweiten gepufferten Leser könnte ausstehende Befehle verdecken.
Die Prüfung des Terminalmodus und die Abfragen vor der Arbeiterfreigabe
sind unabhängig von der Wahl des Scankerns und nicht Teil von
`Runtime.scan()`. Keine weitere Eingabequelle in der Rust-Bibliothek.

Die [Abschlussprüfung des Mischlaufs](PROFIBUS.md#kern-stop-vor-bericht-und-entsperrung)
gehört zum Python-Code, der die gehaltenen Wörter, die STOP-Generation,
die Berichtsausgabe und die Wiederanlaufsperre verwaltet. Eine Prüfung
der temporären Rust-Ausgabewörter im letzten Scan könnte weder den
späteren STOP noch eine Änderung beim Adapterschluss erkennen.
`ProfileScan.stopped_at_zero()` prüft den Abschluss für beide Scanwege,
`Runtime.confirms_words()` im Nullfall auch das vollständige gehaltene
Ausgangsbild neben der geordneten Kopie. Kein neuer FFI-Aufruf, keine
Änderung an `Runtime.scan()`. Die bisherigen Messwerte sind keine
Laufzeitmessung dieses erweiterten Abschlusses.

Die [Fristaufsicht](PROFIBUS.md#wenn-der-busarbeiter-nicht-zurückkehrt)
bleibt beim Python-Terminaladapter. Sie muss auch dann prüfen, wenn der
Busarbeiter in einem Treiber oder einem nativen Prüfaufruf wartet und
gar kein neuer Scan beginnt. Der Arbeiter veröffentlicht sein aktuelles
Zeitfenster als unveränderliches Tupel. Die Aufsicht setzt Abbruchflags,
ohne den Adapter oder den Scankern aufzurufen. Eine weitere Prüfung nur
im Rust-Scan würde diesen Stillstand nicht erkennen. Kein zweiter
Portbesitzer, keine neue ABI, kein unabhängiger Hardware-Watchdog und
keine Aussage über die Scangeschwindigkeit.

Der optionale [Standkanal](PROFIBUS.md#lokaler-standkanal-ohne-prozesswerte)
bleibt beim selben Python-Bedienablauf: Er prüft die Identität des
veröffentlichten Fortschrittstupels nach der Terminalabfrage und schreibt
höchstens eine kurze Meldung ohne E/A nichtblockierend in eine anonyme
Pipe. Die separate Leseseite verwendet denselben Profilprüfer und dieselbe
Kanonisierung wie die STOP-Konsole. Eine zweite Rust-Auswertung des
Profils oder ein eigener Hintergrundschreiber würde weder die Bindung an
das aktuelle Tupel noch die Prozessgrenze atomar machen. Kein zusätzlicher
Adapterzugriff, keine Änderung an Scan oder ABI und kein Geschwindigkeitsanspruch.
`tests/monitoring/test_shadow_status.py` prüft auch den Fall eines nativ ausgeführten
Mischpakets bei lokal gebautem Kern.

Der [Revisionsstand](PROFIBUS.md#zwischenstand-mit-der-originalrevision-vergleichen)
nutzt denselben Kanal. Statt zweimal den Zielhash zu senden, setzt Python
vor der Arbeiterfreigabe den bereits geprüften Archivhash in die feste
Kennung ein. Der CLI-Leser verwendet einmalig denselben Revisionsprüfer
wie die Nachrechnung. Kein erneutes Hashen von Projektdateien im Zyklus,
keine zweite Schemaimplementierung in Rust. Der optionale native Scan
bleibt unabhängig davon (`tests/monitoring/test_revision_status.py`).

Beim [Engineering-Vergleich](PROFIBUS.md#passiver-standvergleich-in-der-engineering-api)
teilt sich der HTTP-Dienst genau einen Python-Leser. Die Kanalsperre
schützt den nichtblockierenden Pipe-Abruf und das gemerkte Ergebnis,
nicht die Ausgabe an den Browser. Die erneute Prüfung im Python-Handler
nach der Headerbildung muss dieselbe Meldung erkennen und das Kanalende
berücksichtigen. Ein zweiter Leser in Rust könnte Meldungen verbrauchen,
ohne den letzten HTTP-Übergabepunkt kontrollieren zu können. Keine
Änderung am Scanpfad oder an der Rust-ABI.

Der optionale [Revisionsvergleich der API](PROFIBUS.md#revisionsstand-in-der-engineering-api)
nutzt denselben Leser und die statische Archivprüfung der CLI. Für
beide Standformate liegen HTTP-Bytes und Schreibfunktion vor der
Schlussprüfung bereit. Dieser Übergabepunkt gehört zum Python-HTTP-Server,
nicht in die zyklische Berechnung. Keine zusätzliche FFI-Schnittstelle
oder Aussage zur Übertragungsgeschwindigkeit.

Für den [Revisionsstand des Pakets](PROFIBUS.md#revisionsstand-im-paketvergleich-abfragen)
verwendet `web/profile-map.js` dieselbe Archivprüfung mit WebCrypto wie
für historische Spuren und dieselbe Abfrage in `web/dp-profile.js` wie
der Profilvergleich. Dateiauswahl, Abbruch, Tabwechsel und Prüfung vor
dem nächsten Bild hängen am Browser. Eine zweite Rust- oder WASM-Prüfung
würde diese Ereignisse nicht kontrollieren. Kein zusätzlicher Scan.

Die [direkte Kopplung](PROFIBUS.md#lokale-standansicht-direkt-mit-dem-dienst-koppeln)
in `sentinel/profibus/shadow_engineering.py` startet den vorhandenen Python-HTTP-Handler in
einem getrennten Prozess. Deskriptorübergabe, Bestätigung und Aufräumen
gehören zur Lebensdauer des Python-Vordergrunddienstes. Kein zweiter
Terminal- oder Pipe-Leser und kein Kindprozessaufruf im Scan. Ein neuer
Rust-Prozessmanager würde eine zusätzliche Übergabe von Deskriptoren
und Startfreigaben benötigen, ohne eine atomare Freigabe zu schaffen.
`tests/services/test_shadow_engineering.py` prüft die Kopplung auch mit nativem
Mischprofil-Scan. Keine Leistungsaussage oder neue ABI.

Die Leseansicht nutzt nur die HTTP-Basis und den bestehenden
Standvergleich, keinen Simulator und keinen Zyklusthread.
`web/shadow-view.html` verwendet dieselbe Prüfung in `web/dp-profile.js`
wie der Editor. Die lokale Dateiwahl prüft die Originalbytes mit
WebCrypto und behält die ST-Zeilenenden bei. Diese Browserarbeit
benötigt weder einen Rust-Scan noch eine zusätzliche ABI.

Die [Standabfrage im Editor](PROFIBUS.md#dienststand-im-mischprofil-editor-abfragen)
nutzt die vorhandene WebCrypto-Kanonisierung, den strikten JSON-Leser
und die Browser-Ereignisse für Entwurfswechsel, Zeitprüfung und Abbruch.
Ein zusätzlicher Rust-/Wasm-Kern könnte weder die sichtbare Fassung des
DOM noch die Ausführung der Browser-Timer sicherstellen. Kein zweiter
Profilcompiler, keine Prozesswerte oder Scanarbeit im Browser.
`tests/web/dp-profile.test.cjs` prüft auch überholte Antworten und die Altersgrenze.

Die [Sperre des Mischprofillaufs](PROFIBUS.md#wiederanlaufsperre-für-mischprofile)
bleibt auch während der Abschlussausgabe gesetzt. Erst nach Adapterschluss
prüft `sentinel/services/console_output.py` Schreibmenge und Pufferleerung der lokalen
Python-Ausgabe. Dieselbe Prüfung nutzen Projektkonsole und Versionierung.
Eine zweite Ausgabeschicht in Rust könnte den Zustand dieser Textpuffer
nicht selbst bestätigen. Kein zusätzlicher Aufruf im Zyklus.

## Speicherbus für Mischprofile

Beim getrennten [Offline-Ablauf](PROFIBUS.md#vollständige-nullfolge-am-speicherbus)
sind die vorhandenen Rust-Pläne und Gegenprüfungen für Diagnose,
Einrichtung und Null-DX, FDL-Länge und -Antwort, Standarddiagnose,
DX-Eingänge sowie der native Mischprofilscan ausdrücklich erforderlich.
Keine Ausweichwahl bei fehlender Bibliothek. Der Python-Adapter hält die
begrenzte Dateifolge und die virtuelle Uhr. Sein schmaler E5-/SD2-Leser
liefert die unabhängige Referenz für den Rust-Abgleich statt eines
Gerätetreibers. Die Phasen, Fristen, STOP-Generation und der Bericht
verwenden den bestehenden Python-Prüflauf, damit für das Modell keine
zweite Freigabelogik entsteht. Keine Änderung der Hardwarepfade oder des
Scankerns; die virtuellen Abstände sind **kein** Leistungsvergleich.

Bei [`--ea-probe` am Speicherbus](PROFIBUS.md#v2-st-original-am-speicherbus)
sind auch der Rust-Scan des V2-Originals und beide nativen Bitprojektionen
Pflicht. Eine fehlende Bindung führt nicht zum Python-Ersatzlauf.
Der Python-Adapter verwendet wie der Nullversuch `ShadowMapped`: Er übergibt
nur bestätigte Rechenrunden und prüft nach Erstellung des Berichts nochmals
die Eingänge, Startzeiten und beide STOP-Zustände. Keine zweite Implementierung
der Phasenfolge und keine Ausgabe der Rechenergebnisse an den Transport.

Die [SFC-Alternative](PROFIBUS.md#sfc-schrittkette-am-speicherbus) verlangt
die Rust-Schritttabelle. Rust berechnet in STOP für jeden Schritt beide
Pegel, Python prüft sie vor der Bindung gegen den Graphen. Der gemeinsame
Kern nutzt danach die Tabelle, **kein Rust-Aufruf je Schritt**. Der
Speicherbus übernimmt aus `ShadowSfc` die Prüfung von Schrittfolge,
Eingängen und Sollwerten. Nur der Offline-Aufrufer prüft vor der ersten
Anfrage zusätzlich die Dateihashes und verwirft bei spätem Fehler auch
das abgeschlossene Ergebnis. Der Dienst behält seinen bisherigen Ablauf.

## Bauen und prüfen

Nur im vertrauenswürdigen, vor fremden Schreibzugriffen geschützten
Quellverzeichnis bauen. Die Bibliothek führt nativen Code im jeweiligen Prozess
aus. Weder aus Projektdateien übernehmen noch eine fremde Binärdatei einsetzen.
Für das Zielsystem selbst bauen; die x86-64-Bibliothek läuft nicht auf ARM.
Bei geändertem Quellstand neu bauen, **nicht im laufenden Betrieb ersetzen**.
Benötigt werden `sentinel_bool_scan_v1`, `sentinel_bool_scan_v2`,
`sentinel_pou_scan_v1`, `sentinel_flow_scan_v1`, `sentinel_blocks_scan_v1`
und `sentinel_analog_scan_v1`. Auch für reine BOOL-Projekte muss die
Bibliothek alle sechs Symbole enthalten. Für gemeinsame Programme aus
Standard- und Analogbausteinen kommt `sentinel_mixed_scan_v1` hinzu.
Fehlt nur dieser siebte Einstiegspunkt, meldet Python beim Laden eine
Warnung. Die bisherigen sechs Pfade bleiben nutzbar; solche Mischprogramme
laufen dann wie zuvor vollständig in Python. Für die neuen Tests neu bauen.
Für Programme aus eigenen Definitionen und Standard-FBs ist zusätzlich
`sentinel_pou_blocks_scan_v1` nötig. Fehlt dieser Einstiegspunkt, bleibt
dieses Programm vollständig in Python; reine Standard- und reine eigene
BOOL-Bausteine verwenden weiterhin die bisherigen Schnittstellen.
Für eigene Definitionen mit Skalierer oder PID, auch zusammen mit
Standard-FBs, gilt dasselbe für `sentinel_pou_analog_scan_v1`.
`rust/scan_kernel.rs` bindet unter anderem `rust/scan_clock.rs` für die
[Taktprüfung](#absolute-taktprüfung-im-speicherlauf), `rust/scan_blocks.rs`,
`rust/scan_analog.rs`, `rust/scan_dp.rs`, `rust/scan_sfc.rs`, `rust/modbus_codec.rs`,
`rust/mqtt_codec.rs`, `rust/dp_diagnosis.rs`, `rust/station_image.rs`, `rust/kop_codec.rs` und
`rust/trace_codec.rs` aus demselben Verzeichnis ein.
Nur der [Modbus-Codec](MODBUS.md#optionaler-rust-codec) benötigt zusätzlich
`sentinel_modbus_reply_v1`, nur der [MQTT-Encoder](MQTT.md#optionaler-rust-encoder)
`sentinel_mqtt_publish_v1`. Sie teilen sich das Format für die Übergabe der
Stationswörter, **nicht** die Freigabe oder das Abbild. Das Laden des Scankerns
aktiviert keinen Kommunikationsadapter. Umgekehrt stellen `--rust-modbus` und
`--rust-mqtt` keine Scans auf Rust um.
Beim [Modbus-Speichertransport](MODBUS.md#kosten-der-letzten-prüfung-im-speichertransport)
bleibt die letzte Freigabe für beide Codecs beim Python-Worker. Nur dort
liegen die aktuelle Runtime-Identität, die Simulatorsperre, der STOP-Zähler
und das verbleibende Zeitbudget unmittelbar vor der Übergabe vor. Diese
Prüfung gehört nicht zur nativen Telegrammbildung oder zum SPS-Scan.

Die [OPC-UA-Einzelprüfungen](OPCUA.md#aufwand-der-einzelprüfungen)
bleiben ebenfalls in Python: Vor jedem asynchronen SDK-Schreibaufruf
muss der Worker die aktuelle Simulatorbindung unter der Python-Sperre
abgleichen. Eine einmalige native Prüfung der Zahlenwerte würde STOP
zwischen zwei SDK-Aufrufen nicht erkennen. Ein Rust-Transport oder
Interoperabilität mit dem echten SDK ist damit nicht nachgewiesen.

Getestet unter Linux mit rustc 1.100.1 (Edition 2021) und lokalem Linker, ohne Cargo-Download.

    rustc --edition=2021 -D warnings -O --crate-type cdylib rust/scan_kernel.rs -o libsentinel_scan.so
    python3 -B -m unittest -v tests.native.test_rust_scan tests.native.test_rust_flow tests.native.test_rust_sfc tests.native.test_rust_pou tests.native.test_rust_blocks tests.native.test_rust_pou_blocks tests.native.test_rust_analog
    python3 -B -m benchmarks.bench_rust_scan

Die Tests verwenden simulierte HTTP-Handler ohne Listener. Ohne Bibliothek
überspringen sie die nativen Fälle. Die Rust-Grenztests separat starten:

    (d=$(mktemp -d) || exit 1; trap 'rm -rf -- "$d"' EXIT
     rustc --edition=2021 -D warnings --test rust/scan_kernel.rs -o "$d/test" && "$d/test")

Der **Simulatorstart** öffnet im Gegensatz zu den Tests einen HTTP-Listener:

    python3 server.py --rust-scan

Ohne Option bleibt Python aktiv. Bei fehlender Bibliothek oder fehlendem
Pflicht-Einstiegspunkt bricht der angeforderte Start vor dem Listener ab.
Die Startmeldung bestätigt nur das Laden. Mit der Option verlangt jeder RUN
den passenden Projektstand und die aktuelle RUN-Epoche. STOP bleibt unabhängig.

## Taktüberwachung der Simulatoren

Die [Taktüberwachung](../README.md#taktüberwachung-und-wiederanlauf)
in `server.py` gilt unabhängig von der Kernwahl. Der Engineering- und der
separate HMI-Simulator verwenden je eine eigene `_CycleWatch`. Beide
prüfen auch die Lücke **zwischen** Scans und die Rückkehr aus dem Tick
einschließlich Recorder. Das bleibt beim Python-Takttreiber: Ein Rust-Kern
wird beim Ausbleiben des Aufrufs gerade nicht ausgeführt. Er kennt weder
die STOP-Generation der aktuellen Runtime noch ausstehende Bestätigungen
oder bereits vorbereitete HTTP- und Protokollantworten. Keine neue FFI,
keine Änderung an `Runtime.scan()`, keine Beschleunigung beansprucht.

`tests/services/test_simulator_watch.py` verzögert unter anderem die Rückkehr aus dem
echten nativen BOOL-Kern. Der HTTP-Abruf bleibt nach dem überlangen
Tick gesperrt, das Sollwort ist null und der Ring enthält eine Lücke.
Ein blockierender nativer Aufruf lässt sich so nicht abbrechen.

## Statusabfrage und STOP

Der Engineering-GET [`/api/state`](STROMFLUSS.md#statusaufnahme-und-stop)
verwendet für Python- und Rust-Scans dieselbe Aufnahme. Rust liefert je
nach Programm unter anderem flache Stromflusswerte oder ein unveränderliches
Bausteinabbild. `Runtime.capture_state()` hält genau diese übernommenen
Werte fest. Die Eingänge werden kopiert, weil `set_input` sie auch zwischen
Scans ändern kann. Ausgabeabbild, lokale Zustände, Graph, Plan und
Beobachtung werden intern nur ersetzt, nicht weiterbearbeitet. Das ist
Voraussetzung für die Aufbereitung ohne Sperre.

Die HTTP-Prüfungen und die gemeinsame Hülle bleiben hier in Python:
Sie benötigen die Identität der laufenden Runtime, den vorhandenen Projekt-
und Symbolplan sowie die lokalen Berechtigungen. Die komplette Antwort an
einen zweiten Encoder zu übergeben würde die variablen ST-, Grafik- und
Optionsstrukturen nochmals in ein ABI übersetzen. Anders als bei der
[Zeitreihe](#signalaufzeichnung-als-json) gibt es dafür kein einzelnes
festes Zeilenformat. Für die begrenzte Stromflussliste großer KOP-Proben
gibt es inzwischen einen [separaten Encoder](#kop-stromfluss-als-json).
Die folgende Messung zur Sperre verwendet ihn nicht.

Nach dem lokalen Bau wie oben, auf einem verfügbaren Kern (hier CPU 3):

    python3 -B -m unittest -v tests.monitoring.test_state_poll
    taskset -c 3 python3 -B -m benchmarks.bench_state_poll

Lokales x86-64-Beispiel, µs pro Abfrage. Die Quelle bezeichnet den **zuvor**
ausgeführten Scan (Rust zum Vergleich erzwungen), nicht den Encoder. Je
Zeile derselbe Stand und bytegleiche Antworten, alte Sperrgrenzen nach
`916b24c` gegen aktuelle Implementierung. Eine Station im ersten Fall, sonst
125. Je acht Blöcke in wechselnder Reihenfolge, Median der Blockmittel aus
2048 kleinen bzw. 128 größeren Abfragen. Gemessen ab Statuszweig einschließlich
Epochenermittlung, Ereigniskennung, JSON-Bytes und neuer Schlussprüfung,
ohne Alarm-/Rezeptoption, HTTP-Transport, Browser oder Scanzeit. Sperrdauer
separat erfasst, neu **Summe** der beiden Abschnitte ohne Eintrittswartezeit.

| Programm | Scanquelle | Sperre alt → neu | Gesamt alt → neu |
|---|---|---:|---:|
| ST, 1 Bit | Python | 1,77 → 3,08 | 5,64 → 7,69 |
| ST, 1 Bit | Rust | 1,84 → 3,19 | 5,61 → 7,72 |
| 256 BOOL | Python | 26,78 → 4,65 | 80,54 → 84,50 |
| 256 BOOL | Rust | 26,70 → 4,64 | 79,84 → 84,20 |
| 16 Gruppen FB/TON/SCALE/PID | Python | 37,61 → 5,37 | 98,29 → 103,75 |
| 16 Gruppen FB/TON/SCALE/PID | Rust | 79,57 → 6,42 | 142,42 → 151,22 |
| SFC, 32 Schritte | Python | 22,22 → 4,50 | 100,84 → 104,75 |
| SFC, 32 Schritte | Rust | 22,97 → 4,66 | 101,73 → 104,89 |
| FUP, 64 Blöcke | Python | 27,33 → 4,93 | 119,02 → 123,68 |
| FUP, 64 Blöcke | Rust | 27,21 → 5,02 | 119,41 → 123,09 |
| KOP, 1024 Kontakte | Python | 250,24 → 7,94 | 864,66 → 876,98 |
| KOP, 1024 Kontakte | Rust | 274,48 → 7,94 | 883,71 → 893,43 |

Die **Gesamtzeit stieg** in allen Fällen, beim kleinen ST auch die Sperrdauer.
Der Gewinn bei großen Projekten liegt in der kürzeren Belegung der
Simulatorsperre. Bei einer künstlichen Pause von 20 ms im KOP-Stromfluss
dauerte die Sperrenübernahme einschließlich `set_mode("STOP")` im Median
von neun Versuchen 21.082,24 → 5,08 µs. Alle Sollausgänge danach null;
der unterbrochene GET lieferte früher 200, jetzt 409. Dies misst nicht
die Dauer eines STOP-POSTs. Keine Messung am Pi oder Bus, keine Zeitgarantie.

## Ereignis- und Alarmringe

Die Sperrzeit beim Abruf und die gesamte Antwortzeit sind unterschiedliche
Messgrößen. Für die manuell angeforderte [Fehlerhistorie](FEHLERHISTORIE.md)
genügt es, einen Kopf und bis zu 128 unveränderliche Zeilen festzuhalten.
Im Engineering-Status reichen bis zu 32 kopierte [Alarmzeilen](ALARME.md).
Beide Prüfungen laufen danach außerhalb der Simulatorsperre. Die separate
[Bedien-HMI](HMI-DIENST.md) prüft dagegen die Alarme **vor** der Vergabe
eines Angebots unter dieser Sperre. Nach JSON-Kodierung und Headeraufbau
prüft sie das Angebot und auch bei Beobachtern die kopierte Alarmrevision.
Diese [Schlussprüfung](HMI-DIENST.md#veraltete-antworten-und-unbestätigte-aufträge)
gehört zum Python-HTTP-Handler: Er verwaltet die gepufferten Header und
kann sie vor dem ersten Schreiben zusammen mit der Antwort ersetzen.
Das ändert weder den Scan noch seine Rust-Schnittstelle.
Ein unveränderliches Tupel dient hier als
Identitätsmerkmal. Öffnen, Quittieren und Beheben ersetzen das Tupel;
normale Ticks ohne Alarmänderung nicht.

Diese beiden Ringe bleiben in Python. Ein zweiter Zustand in Rust müsste
mit Projektwechsel, STOP, Quittierung und der serverseitigen Rechtevergabe
synchron gehalten werden. Ein reiner JSON-Encoder würde keine dieser Aufgaben
übernehmen: Die Ereignistexte kommen nur auf Knopfdruck, der Alarmteil ist
klein und Teil unterschiedlicher Statusantworten. Keine neue ABI, kein
gemessener Rust-Vergleich und keine Behauptung, Python sei schneller.

### Messung mit Speicherantworten

`taskset -c 3 python3 -B -m benchmarks.bench_ring_poll` auf x86-64, Python 3.14.
Zum Vergleich dieselbe Datei auch in einer separaten Kopie von `1c27fc3`
ausführen. Reihenfolge alt/neu/neu/alt; je Lauf Median aus sechs Blöcken zu
512 Abrufen, Tabelle: Mittel der zwei Mediane je Stand, µs. Gleiche
synthetische Uhrzeiten, eine Station, je Vorkommnis vier Ereignisse und
ein behobener, nicht quittierter Alarm. Die zwölf SHA-256-Werte der
Antwortkörper bei festen Testkennungen stimmten überein. Zeitmessung mit
normaler Angebotserzeugung, Sperrsumme ohne Wartezeit, Gesamtzeit inklusive
Sperren, Prüfung und JSON. Keine TLS-, Socket-, Browser- oder Scanzeit.

| Vorkommnisse | Abruf | Sperrsumme alt → neu | Gesamt alt → neu |
| ---: | --- | ---: | ---: |
| 0 | Ereignisse | 1,25 → 1,35 | 3,65 → 3,98 |
| 0 | Engineering-Status | 4,54 → 3,09 | 9,14 → 8,91 |
| 0 | HMI | 9,20 → 9,75 | 16,51 → 16,98 |
| 1 | Ereignisse | 2,71 → 1,65 | 7,20 → 8,68 |
| 1 | Engineering-Status | 6,22 → 3,67 | 12,09 → 12,15 |
| 1 | HMI | 12,01 → 13,82 | 20,50 → 22,55 |
| 32 | Ereignisse | 38,11 → 2,17 | 94,25 → 96,31 |
| 32 | Engineering-Status | 33,63 → 5,56 | 53,95 → 54,98 |
| 32 | HMI | 39,95 → 42,22 | 62,78 → 64,74 |
| 70 | Ereignisse | 38,34 → 2,21 | 94,50 → 96,42 |
| 70 | Engineering-Status | 33,89 → 5,54 | 55,17 → 54,61 |
| 70 | HMI | 39,63 → 42,55 | 62,38 → 65,88 |

Der Gewinn betrifft die Sperrzeit im Engineering, nicht generell die
Antwortzeit. Die zusätzliche HMI-Prüfung kostet Zeit. Auch ein vollständiger
Alarmwechsel (Öffnen, Quittieren des neuesten Eintrags und Beheben bei
vollem Ring; sechs Blöcke zu 4.096 Folgen) wurde durch den unveränderlichen
Stand teurer: rund 1,7 → 3,2 µs. Kein Nachweis einer STOP-Frist, eines
Pi-Zyklustakts oder von Echtzeitverhalten.

## KOP und Mischprofil vergleichen

Die grafische Zuordnung verwendet den vorhandenen Projektleser im Browser.
Dateiauswahl, Kanalknöpfe und WebCrypto bleiben in JavaScript. Der Browser
führt für die Zuordnung keine Scans aus. Eine zweite Übersetzung oder ein
zusätzlicher Rust-Kern im Browser ist dafür nicht nötig.

Bei der [expliziten V3-Übersetzung](PROFIBUS.md#kontaktplan-als-mischprofil-prüfen)
bleiben Prüfung der Dateien, Kanalauflösung und Erzeugung des Zieltexts
in Python. Sie verwenden den bestehenden KOP-Compiler und ST-Parser im
STOP. Die Übersetzung setzt Kontakte in Reihe mit UND, parallele Zweige
mit ODER und aufeinanderfolgende Abschnitte mit UND zusammen. Die
Quellprüfung führt weiterhin den ursprünglichen Graphen aus, nicht die
umgeformte Logik. Der Zielkern dekodiert die zugeordneten Stationsbytes.
Für die bis zu 4096 Scanpaare stehen die vorhandenen Rust-Kerne für
Stromfluss und Mischprofil zur Verfügung. Keine neue ABI, kein Treiber.

Beide Rust-Pfade nutzen denselben BOOL-Auswerter. Ihre Übereinstimmung
allein reicht deshalb nicht. Vor den Scans berechnet `_coil_tables` in
Python direkt aus den aufgelösten KOP-Netzwerken eine Wahrheitstabelle
pro Spule: ein Bit je Eingangsmaske, unabhängig von Postfix, Zielparser
und nativem Auswerter. Der Vergleich prüft beide Sollabbilder gegen
diese Tabellen. Im Fehlertest mit absichtlich auf XOR geänderter
ODER-Codierung in beiden Rust-Pfaden scheitert der Export bei Maske 3.
Zusätzlich vergleicht `_check_kop_plan` jede Spule, die Abschnitts- und
Zweigstruktur, Kontakte, Aliasauflösung und Negation mit der V3-Datei.
Ein künstlich invertierter Öffner im gemeinsamen Scanplan konnte vorher
16 von 16 Bildern bestätigen und dabei fälschlich Maske 11 statt 3
einschalten. Jetzt scheitert bereits die Übersetzung. Die physische
Richtigkeit der vom Nutzer gewählten Kanalzuordnung bleibt ungeprüft.

Nach lokalem Bau:

```sh
python3 -B profile_map.py --kop --rust-scan examples/kontaktplan.json examples/kontaktplan.kanaele.json
python3 -B -m unittest tests.projects.test_kop_profile
taskset -c 3 python3 -B -m benchmarks.bench_kop_profile
```

Ohne `--rust-scan` lädt der Vergleich keine Bibliothek. Mit der Option
muss sie vorhanden sein; die automatische Auswahl gilt für beide Kerne
getrennt. Bei einem Ausführungsfehler keine Wiederholung in Python.
Die zusätzliche Nullbildanzeige der Vorschau läuft wie bei V2 in Python.

Linux x86-64, Python 3.14.10, rustc 1.100.1, `-O -C codegen-units=1`.
Median aus sechs Blöcken mit wechselnder Reihenfolge. Je Feld
**Python / automatische Auswahl / Rust erzwungen**. Jeweils dieselben
Eingänge und Zeitpunkte, vorab alle Masken und E/A-Ergebnisse verglichen.
Mindestens 512 ganze Aufrufe je Block für `Runtime.scan()` (KOP) und
`ProfileScan.evaluate()` (Ziel, einschließlich Byteübergabe, Scan und
Eingangskopie). Die Vorschau misst separat `preview_kop()` ab den
Dateibytes einschließlich Übersetzung, Bindung, Vergleich und Bericht,
ohne Bibliotheksladen, Dateizugriff oder Terminalausgabe.

| Plan | Masken | KOP µs | Ziel µs | Vorschau ms |
|---|---:|---:|---:|---:|
| Beispiel | 16 | 2,265 / 2,243 / 3,052 | 3,949 / 3,929 / 4,586 | 0,507 / 0,513 / 0,606 |
| 12 Eingänge | 4096 | 2,702 / 2,724 / 3,273 | 6,175 / 6,153 / 4,707 | 75,349 / 72,313 / 73,211 |
| 64 Kontakte | 256 | 6,109 / 4,354 / 4,140 | 16,888 / 5,257 / 4,972 | 8,782 / 5,494 / 5,576 |
| 1024 Kontakte | 256 | 67,457 / 19,774 / 19,176 | 220,623 / 10,434 / 10,190 | 84,619 / 19,650 / 19,278 |

Die Automatik verwendet für die ersten zwei Zeilen Python, danach
Rust auf beiden Seiten. Beim Beispiel war erzwungenes Rust in allen
drei Messungen langsamer. Bei zwölf Eingängen wurde der Zielscan damit
schneller, der KOP-Scan langsamer. Der kleine Unterschied der gesamten
Vorschau liegt hier innerhalb der Streuung der beiden Python-Varianten.
Keine Messung am Pi, am Bus oder unter Echtzeitbedingungen.

## Historische Grafikpakete nachrechnen

[`profile_replay.py`](PROFIBUS.md#signalfolgen-eines-grafikpakets-nachrechnen)
verwendet mit `--rust-scan` dieselben optionalen Rust-Kerne für Grafik
und übersetztes ST wie die Vorschau. Die Python-Seite prüft die beiden
kopierten Zeilen, die drei Dateien und die vollständige Zeitfolge.
Sie ordnet die Eingangsbits zurück, vergleicht beide Ausführungen mit den
unabhängigen Spaltentabellen und verwirft den Bericht bei einem internen
Widerspruch. Das bleibt außerhalb der gemeinsam genutzten Rust-Logik,
damit ein identischer falscher Opcode in beiden Kernen erkennbar ist.
Keine weitere ABI, keine native Gerätefreigabe.

Das [Zeitdiagramm für Grafikpakete](PROFIBUS.md#historische-signalspuren-mit-quellsymbolen)
führt keinen Scan aus. `web/profile-map.js`, `web/dp-profile.js` und
`web/profile-history.js` nutzen die bestehenden Dateileser, WebCrypto,
DOM und SVG für höchstens 256 Runden. Das bleibt in JavaScript: Es
wird nur je ein Bit aus den kopierten Wörtern ausgewählt, nicht ein
zweiter Compiler oder ein weiterer Laufzeitkern im Browser betrieben.
Auch der [Rückmeldevergleich im Diagramm](PROFIBUS.md#rückmeldung-im-zeitdiagramm)
bleibt in dieser Ansicht: JavaScript wählt ein Eingangsbit und ein Rechenbit
je Runde aus und zeichnet die Nullvorgabe als eigene Spur. Kein Browser-Scan,
kein zusätzlicher Serveraufruf und keine Änderung der Rust-Kerne. Die
Python-Nachrechnung bleibt ein unabhängiger Vergleich für die Anzeige.

Die [Rundenprüfsumme V2](PROFIBUS.md#rundenprüfsumme-für-vollständige-kopien)
entsteht erst nach Adapterschluss über den formatierten Bericht, nie im
Scan oder an der Schreibgrenze. Python nutzt `hashlib.sha256`, der Browser
WebCrypto. Eine eigene Rust-Implementierung oder neue FFI würde diese
Standardfunktionen duplizieren. Die Eingangsdekodierung und die Auswahl
der optionalen Rust-Kerne für die Nachrechnung bleiben unverändert.

Der [historische Rückmeldevergleich](PROFIBUS.md#rückmeldeeingang-mit-der-nullvorgabe-vergleichen)
in `profile_replay.py` liest pro Runde ein Bit aus den kopierten
Eingangsbytes sowie je ein Bit aus Bericht und Nachrechnung. Die
Nullvorgabe bleibt von allen drei Werten unabhängig. Diese Auswahl
und Berichtsbildung über höchstens 256 Runden bleiben in Python,
außerhalb von `Runtime.scan()`. Eine zusätzliche ABI würde bereits
vorliegende Wörter erneut übertragen. `tests.monitoring.test_replay_feedback` vergleicht
für große KOP-/FUP-Pakete je 256 Runden mit Python- und Rust-Kernen
und prüft den Abbruch ohne Wiederholung. Keine Änderung der Scanzeit
behauptet.

Nach dem lokalen Bau:

```sh
python3 -B -m unittest tests.projects.test_graph_replay tests.projects.test_profile_replay tests.projects.test_graph_package
taskset -c 3 python3 -B -m benchmarks.bench_graph_replay
taskset -c 3 python3 -B -m benchmarks.bench_kop_profile
taskset -c 3 python3 -B -m benchmarks.bench_kop_profile --fup
```

Lokale x86-64-Mediane, Python 3.14.10, Rust 1.100.1, optimierter
Bibliotheksbau mit einer Codegen-Einheit. Sechs rotierende und umgekehrte
Blöcke, gleiche Eingaben für **Python / Automatik / Rust erzwungen**.
Die letzte Spalte misst vollständige `replay_graph()`-Aufrufe einschließlich
Paketprüfung, Übersetzung, Tabellen, beider Scanpfade, Vergleich, Aufbereitung
der Symbolfolgen und STOP. 85 Aufrufe je Block bei sechs Runden, zwei bei
256 Runden. Keine Datei- oder Terminalausgabe und kein Bibliotheksladen.
Die mittleren Spalten sind separate Messungen aus `benchmarks/bench_kop_profile.py`
über sämtliche Eingangsmasken derselben Projekte. Vollständige
`Runtime.scan()` bzw. `ProfileScan.evaluate(..., with_inputs=True)` mit
Datenübergabe, **nicht** nur der native Funktionsaufruf.

| Projekt / Verlaufsrunden | Grafik µs | ST-Ziel µs | Nachrechnung ms |
|---|---|---|---|
| KOP-Beispiel / 6 | 2,247 / 2,268 / 3,087 | 4,446 / 4,400 / 4,926 | 0,372 / 0,404 / 0,500 |
| KOP 1024 Kontakte / 256 | 66,261 / 19,757 / 19,351 | 221,495 / 10,863 / 10,813 | 96,369 / 19,807 / 19,365 |
| FUP-Beispiel / 6 | 2,155 / 1,870 / 3,247 | 5,089 / 4,571 / 5,621 | 0,408 / 0,418 / 0,487 |
| FUP 64 Blöcke, 15 OUT / 256 | 5,532 / 3,617 / 3,724 | 123,715 / 8,064 / 8,265 | 40,338 / 10,834 / 11,111 |

Bei den kleinen Beispielen bleibt die Automatik beidseitig bei Python.
Schon die Auswahl kostet hier Zeit, erzwungenes Rust ist nochmals langsamer.
Bei den großen Plänen wählt sie auf beiden Seiten Rust. Die 256 Runden
decken alle Belegungen der acht Eingänge ab. Kein Raspberry-Pi-, Bus- oder Echtzeitnachweis.

Die zusätzliche Kontrolle der KOP-Struktur kostet Zeit: Auf derselben
CPU mit der Datei `profile_map.py` aus `4bbf834` und der neuen Fassung,
sonst identische Python-Module und Eingabebytes, acht Blöcke mit
wechselnder Reihenfolge zu je 32 Aufrufen von
`graph_export_bytes(source, channels, "KOP")`. Median alt → neu beim
Beispiel 0,141 → 0,164 ms, bei `wide(16)` 5,736 → 6,329 ms.
Das sind statische Übersetzungen in STOP, keine Zykluszeiten.

### Eingangsfolgen am installierten RAM-Ziel

Der [Befehl simuliere](PROFIBUS.md#eingangsfolge-am-installierten-ziel-simulieren)
verwendet denselben privaten `ProfileScan` wie die Mischprofilprüfung.
Ohne `--rust-scan` bleibt die Berechnung in Python. Mit der Option prüft
der Host das Ziel zuerst ohne native Auswertung, vergleicht Plan und
Anweisungen vor der Bindung und nennt den gewählten Kern und die
Eingangsdekodierung. Bei nativer DP-Bindung verarbeitet
`sentinel_dp_scan_v1` die Bytes aller Stationen und berechnet die
BOOL-Ausgänge gemeinsam. Kein Ersatzlauf nach einem Ausführungsfehler.

Die Auswahl des RAM-Stands und die Prüfung des Konsolenbefehls bleiben
beim Python-Befehlsleser. `dp_profile.checked_rounds()` gleicht wie
beim historischen ST-Verlauf jede Übernahme mit den unabhängig
dekodierten Eingangswörtern, den Sollwerten, Rundennummer und Startzeit
ab. `private_preview()` verlangt vor Ausgabe auch den Kern-STOP mit
unveränderten letzten Eingängen und Nullausgängen. Ein nativer
Berechnungskern allein kann die Übernahme im Host nicht bestätigen.

Lokaler Vergleich mit separat gebauter Bibliothek:

```sh
MALLOC_ARENA_MAX=1 taskset -c 3 python3 -B -m benchmarks.bench_profile_simulation
```

Drei Stationen, eine oder 32 Bitzuweisungen, 40 ms simulierte
Schrittweite. Identische Eingaben am selben installierten Einzelprofil.
Gemessen wird der ganze Befehl ab der fertigen Eingabezeile,
einschließlich neuer Übersetzung, eventueller nativer Bindung, aller
`Runtime.scan()`-Aufrufe samt Datenübergabe, Prüfungen, STOP und
Berichtserstellung. Ohne Bibliotheksladen, Installation und Terminal-I/O.
Median aus sechs Blöcken in wechselnder Reihenfolge zu je 32 Befehlen
(drei Runden) bzw. acht Befehlen (128 Runden). Die erzwungene Rust-Wahl
dient nur dem Vergleich. Keine Aussage über Pi, Bus oder Echtzeit.

Linux x86-64, Python 3.14.10, rustc 1.100.1 (`-O -C codegen-units=1`).
Zeiten in µs für **die gesamte Folge**, nicht je Scan. Bei der Variante
„verriegelt“ gilt für alle 32 Bits zusätzlich `AND S1.I0 AND NOT S2.I0`.
Vor der Messung prüft das Skript die Ausgänge gegen separat berechnete
Wortmasken und vergleicht alle drei Berichte ohne die Kernbezeichnungen.

| Zuweisungen | Runden | Python | Automatik | Rust erzwungen |
|---|---:|---:|---:|---:|
| 1 direkt | 3 | 145,61 | 168,25 (Python) | 226,66 |
| 1 direkt | 128 | 2366,62 | 2244,53 (Python) | 2971,48 |
| 32 direkt | 3 | 377,22 | 661,92 (Rust) | 640,29 |
| 32 direkt | 128 | 3599,39 | 3626,41 (Rust) | 3718,72 |
| 32 verriegelt | 3 | 655,03 | 1120,36 (Rust) | 1140,03 |
| 32 verriegelt | 128 | 7527,49 | 4166,06 (Rust) | 4406,63 |

Nur bei der langen Folge mit Verriegelung war Rust hier schneller.
Bei drei Runden überwog der Aufwand für die zusätzliche Übersetzung
und Bindung. Die Automatik entscheidet nach dem Programm, nicht nach
der Rundenzahl. Die Abweichung zwischen zwei Python-Läufen bei einer
direkten Zuweisung ist kein Beleg für eine Beschleunigung durch Rust.

### Einzelbilder im Speicherlauf

Der [einzeln getaktete Speicherlauf](PROFIBUS.md#speicherlauf-mit-einzelnen-eingaben-und-stop)
verwendet denselben optionalen Rust-DP-Kern wie die Bildfolge oben.
`sentinel/projects/profile_memory.py` hält Befehlsleser, Gesamtuhr und
RAM-Stand beim Python-Prozess, der allein über RUN und STOP entscheidet.
`checked_rounds()` kontrolliert die Übernahme einschließlich Scanzähler
und Startzeit. Der Adapter prüft das letzte gehaltene Bild auch nach
dem Warten und vor STOP. Die abschließende Kontrolle umfasst die
letzten Eingänge, Nullausgänge, Anzahl der Übernahmen und STOP-Generation.
Ein interner Scanfehler kann bereits eigene Rücksetzungen auslösen;
diese sind kein regulärer Abschluss. Keine neue ABI.

```sh
MALLOC_ARENA_MAX=1 taskset -c 3 python3 -B -m benchmarks.bench_profile_simulation --speicher
```

Wie [oben](#eingangsfolgen-am-installierten-ram-ziel), aber vom Aufruf
von `profile_memory.run()` mit bereits übernommener ID bis zum vollständigen
Bericht in `StringIO`. Kontrollierte Eingabe alle 40 ms, getrennte
`bild`-Zeilen und `stop`, ohne tatsächliches Warten, Terminal oder
Pipe. Separat verstrichene Zeit in µs je ganzem Lauf einschließlich aller
`Runtime.scan()`-Aufrufe und Datenübergaben. Gleiche Wortmaskenprüfung,
sechs Blöcke und gleiche Blockgrößen wie oben.

| Zuweisungen | Bilder | Python | Automatik | Rust erzwungen |
|---|---:|---:|---:|---:|
| 1 direkt | 3 | 167,07 | 194,29 (Python) | 239,36 |
| 1 direkt | 128 | 3642,44 | 3685,96 (Python) | 4456,85 |
| 32 direkt | 3 | 330,23 | 554,61 (Rust) | 549,97 |
| 32 direkt | 128 | 4794,46 | 4902,75 (Rust) | 4897,34 |
| 32 verriegelt | 3 | 551,77 | 940,20 (Rust) | 933,94 |
| 32 verriegelt | 128 | 7446,98 | 5396,80 (Rust) | 5396,84 |

Nur beim langen Lauf mit 32 verriegelten Ausgängen war Rust hier schneller.
Die zusätzliche Bindung lohnt nicht bei jeder Befehlsfolge. Keine Zeitangaben
für Raspberry Pi oder reale Stationen.

### Zyklischer Speicherlauf

Für [takt-start](PROFIBUS.md#zyklischer-speicherlauf-ohne-browser)
nutzt `sentinel/projects/profile_memory.py` den vorhandenen optionalen
Rust-Kern für Eingangsdekodierung und BOOL-Auswertung. Der Python-Prozess
besitzt den einzigen Eingabedeskriptor und das installierte Projekt. Er
verwaltet auch die absoluten Termine, die Wartezeit bis zur nächsten
Eingabe oder zum nächsten Termin und die STOP-Prüfung. Kein zweiter
Leser oder nativer Hintergrundtakt. Die folgende Messreihe enthält
noch keine [zusätzliche Rust-Taktprüfung](#absolute-taktprüfung-im-speicherlauf).

```sh
MALLOC_ARENA_MAX=1 taskset -c 3 python3 -B -m benchmarks.bench_profile_simulation --takt
```

Wie [bei den Einzelbildern](#einzelbilder-im-speicherlauf): sechs
abwechselnde Blöcke, drei Stationen, identische Eingaben und Sollwortprüfung,
vollständige Läufe in µs einschließlich aller `Runtime.scan()`-Aufrufe,
Datenübergaben, STOP und Textbericht. Kontrolliertes 40-ms-Raster, jeweils
ein Update nach 20 ms, ohne wirkliche Wartezeit oder Betriebssystem-Poll.
Linux x86-64, Python 3.14.10, rustc 1.100.1, CPU 3.

| Zuweisungen | Scans | Python | Automatik | Rust erzwungen |
|---|---:|---:|---:|---:|
| 1 direkt | 3 | 169,01 | 202,87 (Python) | 245,06 |
| 1 direkt | 128 | 3940,29 | 3887,55 (Python) | 4674,84 |
| 32 direkt | 3 | 336,40 | 554,83 (Rust) | 545,10 |
| 32 direkt | 128 | 5005,19 | 5076,11 (Rust) | 5056,32 |
| 32 verriegelt | 3 | 556,62 | 934,74 (Rust) | 928,95 |
| 32 verriegelt | 128 | 7663,18 | 5537,75 (Rust) | 5583,67 |

Nur bei 128 Scans mit 32 verriegelten Ausgängen war das native Rechnen
hier insgesamt schneller (Automatik rund 28 % kürzer als Python).
Die Automatik bei einer Zuweisung verwendet Python. Die Messung belegt
weder Weckgenauigkeit noch Pi-, Bus- oder Echtzeitleistung.

### Absolute Taktprüfung im Speicherlauf

`dp_shadow.py --speicher --rust-takt` verlangt zusätzlich zur bisherigen
Python-Prüfung eine zweite Rechnung nach jedem bestätigten Scan.
[Bedienweg und Fehlerprobe](PROFIBUS.md#zyklischer-speicherlauf-ohne-browser).
Die Option ist unabhängig von der automatischen Kernwahl `--rust-scan`.
Ohne `--rust-takt` bleibt die bisherige Bibliothek verwendbar.

- [Python](../sentinel/projects/profile_memory.py) setzt die Gesamtfrist
  vor Ausgabe der Bereitschaft, addiert ab dem ersten Start je eine Periode
  zum nächsten Solltermin und prüft das Zeitfenster schon **vor** dem Scan.
- [Rust](../rust/scan_clock.rs) erhält über [die Bindung](../sentinel/native/rust_clock.py)
  sieben vor der Übergabe auf `u64` geprüfte Ganzzahlen: Beginn der
  Bereitschaft, erster Start, Periode, geplante Anzahl, Rundennummer ab 1,
  aktueller Start und Zeitpunkt nach Bildbestätigung. Zeiten in ns.
  `sentinel_scan_window_v1` prüft die Grenzen des Plans und der 60 s,
  die Zeitreihenfolge und ermittelt durch Ganzzahldivision, in welchem
  Intervall Start und Bestätigung liegen. Beide müssen zur angeforderten
  Runde gehören. Rückgabe: exklusives Intervallende **relativ zum ersten
  Start** oder 0 bei Fehler. Geordnete Differenzen statt Addition zum
  absoluten Zeitstempel vermeiden einen Umbruch nahe `u64::MAX`.
- Python vergleicht den rekonstruierten Endtermin mit seinem eigenen.
  Nach dem Aufruf müssen RAM-Bindung, RUN, gehaltenes Bild und Frist
  weiterhin stimmen. Der Aufruf selbst zählt zum Takt. Ein bereits
  gelesenes `stop` löst keine weitere Prüfung in Rust aus. Beide
  Prüfungen verwenden dieselben Zeitstempel; keine unabhängige Uhr,
  keine Unterbrechung eines blockierten Aufrufs, keine Busfunktion.

Nach dem [lokalen Bau](#bauen-und-prüfen):

```sh
python3 -B -m unittest tests.native.test_rust_clock tests.projects.test_profile_memory
MALLOC_ARENA_MAX=1 taskset -c 3 python3 -B -m benchmarks.bench_profile_simulation --taktvergleich
```

Wie [im zyklischen Speicherlauf](#zyklischer-speicherlauf): drei Stationen,
40-ms-Raster, kontrollierte Uhr ohne Warten. Hier **Python / erzwungener
Rust-Kern**, µs, CPU 3, Linux x86-64, Python 3.14.10, rustc 1.100.1.
Median von vier Blockmitteln (sechs Varianten vorwärts und rückwärts,
zweimal; je 32 kurze oder 8 lange Läufe). Pro Scan: vollständiges
`Runtime.scan()` einschließlich Aufbau und Übergabe des Eingangsabbilds.
Pro Lauf: vom RAM-Abruf über Kernwahl, Eingabe, Scans und Prüfungen bis
STOP und Textbericht im Speicher. Die letzte Spalte enthält zusätzlich
die Bindung und die Zeitprüfung mit Rust. Gleiches Programm, gleiche
Eingänge und Startzeiten, vollständige Sollwort- und Berichtskontrolle.

| Zuweisungen | Scans | Je Scan | Lauf ohne Zusatzprüfung | Lauf mit Zusatzprüfung |
|---|---:|---:|---:|---:|
| 1 direkt | 3 | 5,04 / 8,28 | 207,35 / 298,81 | 290,94 / 368,68 |
| 1 direkt | 128 | 3,15 / 5,55 | 4753,18 / 5745,33 | 6062,40 / 6927,89 |
| 32 direkt | 3 | 12,19 / 9,15 | 408,20 / 681,20 | 485,28 / 753,67 |
| 32 direkt | 128 | 10,11 / 6,05 | 6115,65 / 6176,77 | 7387,47 / 7483,97 |
| 32 verriegelt | 3 | 33,15 / 9,69 | 665,43 / 1120,85 | 738,28 / 1182,48 |
| 32 verriegelt | 128 | 30,99 / 6,33 | 9097,78 / 6627,09 | 10479,12 / 7849,67 |

Die Zusatzprüfung kostete in dieser Reihe bei beiden Kernen Zeit.
Bei 32 verriegelten Zuweisungen und 128 Scans verkürzte der Rust-**Scankern**
den Lauf mit Zusatzprüfung um rund 25 % gegenüber dem Python-Kern.
Bei allen anderen vollständigen Läufen war Python schneller. Keine
Aussage über reale Weckzeiten, Raspberry Pi, Bus oder Echtzeit.

### Taktprüfung bei Originalprojekten

[`--rust-takt`](../README.md#scanfenster-von-originalprojekten) nutzt
dieselbe [Fensterprüfung](#absolute-taktprüfung-im-speicherlauf) in
`st_cycle.py`, `mapped_cycle.py` und `cycle_transfer.py`. Keine zusätzliche
ABI. Erst nach Startbestätigung bindet `run_scans` die Prüfung in STOP.
Der Speicherlauf verwaltet weiterhin Eingaben, tatsächliche Uhr und
Kern-STOP. Die Zeit für einen externen Projektvergleich gehört nicht
zum Takt. Bei der Kanalzuordnung zählt dagegen auch die Projektion zum
Intervall. Ein Abbruch davor oder währenddessen darf keine erfolgreiche
Runde ergeben. Ein später Ausgabe- oder Speicherfehler kann eine schon
angelegte RETAIN-Datei zurücklassen.

Nach Bau der Bibliothek und des [Senders](#lokaler-v2-projektkanal):

```sh
python3 -B -m unittest tests.projects.test_project_clock tests.native.test_rust_clock
export MALLOC_ARENA_MAX=1
taskset -c 3 python3 -B -m benchmarks.bench_st_cycle --taktvergleich
taskset -c 3 python3 -B -m benchmarks.bench_st_cycle --taktvergleich --retain
taskset -c 3 python3 -B -m benchmarks.bench_st_cycle --taktvergleich --grafik
taskset -c 3 python3 -B -m benchmarks.bench_st_cycle --taktvergleich --kanal
taskset -c 3 python3 -B -m benchmarks.bench_st_cycle --taktvergleich --kanal --grafik
```

Linux x86-64, Python 3.14.10, rustc 1.100.1, kontrollierte 20-ms-Uhr,
gleiche Daten und Prüfkriterien wie beim [direkten ST-Lauf](#direkter-st-speicherlauf).
Je sechs Blöcke mit wechselnder Kernreihenfolge und abwechselnder
Reihenfolge der beiden Läufe; je acht Wiederholungen für vier Scans,
drei für 128. Median der Blockmittel, µs, Auswahl **Python / Automatik**.
Scan: je vollständigem `Runtime.scan()` mit Datenübergabe. Lauf:
gesamte Sitzung einschließlich Kernwahl, STOP und Textbericht, beim
Warmstart mit Checkpoint, beim Projektkanal mit echtem lokalem Sender.
Kein Warten auf Bediener. Das Messprogramm prüft zusätzlich erzwungenes
Rust, die Sollwörter und die Berichte mit und ohne Prüfhinweis.

| Projekt | Scans | Scan | Lauf ohne Zusatzprüfung | Lauf mit Zusatzprüfung |
|---|---:|---:|---:|---:|
| 21 ST-Gruppen | 4 | 140,32 / 16,39 | 2593,28 / 2973,16 | 2652,17 / 3025,94 |
| 21 ST-Gruppen | 128 | 130,79 / 7,60 | 24401,55 / 8294,14 | 26203,41 / 9646,66 |
| 64 RETAIN, warm | 128 | 67,21 / 8,39 | 18113,73 / 10860,87 | 20205,99 / 13035,45 |
| KOP | 128 | 24,97 / 9,30 | 7577,98 / 5850,42 | 8917,90 / 7101,91 |
| FUP | 128 | 5,69 / 5,14 | 4731,37 / 5053,17 | 6009,94 / 6375,96 |
| SFC | 128 | 1,77 / 1,50 | 4144,77 / 4144,11 | 5534,20 / 5507,46 |
| 21 ST-Gruppen, Kanal | 128 | 129,53 / 7,60 | 30088,06 / 12371,61 | 33058,38 / 13836,48 |
| KOP, Kanal | 128 | 24,57 / 9,39 | 10886,00 / 9106,46 | 12562,95 / 10424,54 |
| FUP, Kanal | 128 | 6,48 / 5,20 | 8040,58 / 7798,22 | 10268,49 / 9231,94 |
| SFC, Kanal | 128 | 2,11 / 1,64 | 7173,69 / 6844,75 | 8704,95 / 8144,85 |

Die Zusatzprüfung kostete bei allen gezeigten Läufen Zeit. Mit Prüfung
war die automatische Kernwahl bei 21 Gruppen und 128 Scans deutlich
schneller als Python, bei vier Scans dagegen langsamer. Auch der direkte
FUP-Lauf war mit Automatik langsamer. Bei SFC erzeugt Rust nur die Tabelle
im STOP. Kleine Unterschiede, insbesondere mit Prozessstart, sind kein
belastbarer Geschwindigkeitsvorteil. Keine Pi-, Bus- oder Echtzeitmessung.

### Direkter ST-Speicherlauf

[st_cycle.py](../st_cycle.py) lädt das Originalprojekt über
`project_store.decode_project()`. Die native Auswahl im STOP und alle
ST-Auswerter bleiben dieselben wie im Simulator. Die Dateien, Eingabeprüfung
und absoluten Termine liegen bei dem Python-Prozess, der den einzigen
Leser und die RUN/STOP-Entscheidung besitzt. `Runtime.project_guard()`
bindet das geladene Programm, die gewählte Auswertung und die Startwerte
an die gewählte Speicherart. Kein neuer nativer ABI-Einstieg.
[Bedienung](../README.md#st-projekt-zyklisch-ohne-browser-ausführen).

Beim [Stationsbild auf Anfrage](../README.md#stationsbild-während-des-speicherlaufs-abfragen)
prüft der Python-Sitzungsprozess das letzte bestätigte Kernbild und
die laufende Frist vor und nach der Ausgabe. [cycle_snapshot.py](../sentinel/monitoring/cycle_snapshot.py)
öffnet das gebundene Ausgabeziel in STOP mit eigenem `O_NONBLOCK`.
Ein zusätzlicher nativer Codec für eine einzelne Zeile würde weder die
Abfrage im selben Befehlsleser noch die Prüfung des aktuellen Kernzustands
ersetzen. Kein weiterer Scan, kein zweiter Takt. Der Aufwand der Abfrage
zählt zum Zeitfenster; die Messungen unten sind ohne Zwischenabfragen.

Die optionale [Taktspur](../README.md#taktspur-nach-stop-speichern) nutzt
dieselben bestätigten Wörter und Zeitstempel wie der Bericht. Sie ändert
weder `Runtime.scan()` noch die native Kernwahl oder Fensterprüfung.
Die JSON-Ausgabe liegt in [cycle_trace.py](../sentinel/monitoring/cycle_trace.py):
Erst nach STOP übergibt der Python-Sitzungsprozess die bereits vorhandenen
Bilder an den privaten Dateiexport. So bleiben Projektprüfung, Zeitgrenze
und die Veröffentlichung ohne Ersetzen bei einem Verantwortlichen. Keine
zweite Zeitbasis und keine zusätzliche FFI pro Scan. Speicherung und
Rücklesen kosten Zeit und sind in den folgenden Messwerten nicht enthalten.

Die [lokale Diagrammansicht](../README.md#taktspur-als-zeitdiagramm-ansehen)
bleibt als reiner Dateileser im Browser. [taktspur.js](../web/taktspur.js)
verwendet WebCrypto für den Quittungsvergleich und die bestehende
SVG-Darstellung aus [profile-history.js](../web/profile-history.js).
Kein zweiter SPS-Kern, kein lokaler Dienst und keine native Bibliothek
für die Anzeige. Eine zusätzliche Rust/Wasm-Schicht würde die Dateiauswahl
und den DOM-Zugriff hier nicht ersetzen.

```sh
MALLOC_ARENA_MAX=1 taskset -c 3 python3 -B -m benchmarks.bench_st_cycle
```

Linux x86-64, Python 3.14.10, rustc 1.100.1, CPU 3. Eine oder 21 Gruppen
aus eigenem Speicher-FB, Funktion, TON und R_TRIG. Pro Station wiederholt
IW 1, 0, 0, 65535 bei 20 ms Sollabstand. Erwartete QW 0, 1, 0, 0.
Sechs Blöcke mit wechselnder Reihenfolge, je acht Wiederholungen für vier
Scans und drei für 128 Scans. Median der Blockmittel in µs. Die Spalte
**Scan** misst vollständige `Runtime.scan()`-Aufrufe einschließlich
Datenübergabe und Sammlung der Ergebnisse, ohne Kompilierung und STOP.
**Lauf** misst separat die ganze Sitzung einschließlich Dateilesen,
Prüfung, Bindung, Scans, STOP und Textausgabe in `StringIO`. Kontrollierte
Uhr und Leser, keine Wartezeiten oder Terminalausgabe im Messwert.

| Gruppen | Scans | Scan Python / Auto / Rust | Lauf Python / Auto / Rust |
|---|---:|---:|---:|
| 1 | 4 | 11,09 / 7,58 / 7,66 | 446,47 / 487,70 / 499,13 |
| 1 | 128 | 7,06 / 4,22 / 4,14 | 4649,93 / 3924,12 / 3945,13 |
| 21 | 4 | 115,45 / 13,32 / 13,63 | 2083,97 / 2413,53 / 2419,60 |
| 21 | 128 | 109,12 / 6,63 / 6,71 | 20187,42 / 6708,59 / 6731,34 |

Auto wählte hier immer Rust. Die einzelnen Scans waren schneller,
aber bei nur vier Scans dauerte die komplette Sitzung mit Rust länger.
Die Zahlen beschreiben lokale Rechenzeiten, keine Pi- oder Echtzeitleistung.

### ST-Warmstart mit RETAIN

[Bedienung und Grenzen](../README.md#st-mit-retain-kalt-oder-warm-starten).
Die ST-Auswertung nutzt dieselben optionalen Rust-Kerne wie der Simulator.
Der Aufrufer prüft vor dem ersten RUN das freigegebene Abbild, zwischen
Übernahmen die gehaltenen BOOL-Werte und nach STOP den Erhalt ausschließlich
der markierten Felder. Python bleibt Eigentümer von Zeitfenster, Projektsperre
und Dateizugriff. So gibt es nur einen Checkpoint- und Recoverypfad in
`sentinel/projects/retain_store.py`; keine Dateioperation im nativen Scan.

```sh
MALLOC_ARENA_MAX=1 taskset -c 3 python3 -B -m benchmarks.bench_st_cycle --retain
```

[Gleiche Messmethode](#direkter-st-speicherlauf) mit einem oder 64
remanenten Setz-/Rücksetzmerkern, S5.I0 setzt und S5.I1 löscht. Alle
starten und enden gesetzt. IW 0, 2, 0, 1 wiederholt ergibt QW 1, 0, 0, 1.
Je Lauf derselbe gespeicherte Startinhalt. Einzelmessung: vollständiger
`Runtime.scan()` mit Datenübergabe ab entsprechendem Anfangszustand.
Ganze Sitzung: Warmstart samt Dateiprüfung, Sperre, Verbrauch, Scans,
STOP, Speicherung mit Synchronisation, Rücklesen und Textbericht.
Temporäres lokales Verzeichnis, keine reale Taktwartezeit, µs auf x86-64.

| Merker | Scans | Scan Python / Auto / Rust | Lauf Python / Auto / Rust |
|---|---:|---:|---:|
| 1 | 4 | 4,79 / 4,82 / 6,88 | 599,34 / 599,84 / 639,98 |
| 1 | 128 | 2,66 / 2,66 / 3,74 | 4136,47 / 4143,44 / 4521,47 |
| 64 | 4 | 62,31 / 11,62 / 11,37 | 2097,91 / 1825,74 / 1801,74 |
| 64 | 128 | 54,93 / 7,11 / 7,10 | 15219,93 / 8999,81 / 8972,02 |

Bei einem Merker blieb Auto bei Python, erzwungenes Rust war langsamer.
Bei 64 Merkern wählte Auto Rust; mit 128 Scans war die ganze Sitzung
rund 41 % kürzer. Keine Aussage über Pi, SD-Karten, Bus oder Echtzeit.

### Gemischtes EA-Abbild am ST-Original

[Bedienweg](../README.md#v2-st-direkt-am-gemischten-ea-abbild-prüfen).
`mapped_cycle.py` bindet das Original mit `st_cycle.bind_scan()`.
Die normale native ST-Auswahl bleibt bestehen. Python prüft die
kompilierten E/A-Zugriffe in STOP (`Runtime.st_bool_channels()`).
Der Adapter ordnet getrennt davon die Stationsbits zu und prüft
Projektion, Übernahme und Nullbild. Die erste Messreihe (Stand `5fa091d`)
verwendet Python für die Zuordnung. Der Vergleich mit `--rust-ea`
folgt [im nächsten Abschnitt](#native-bitzuordnung-im-speichertakt).

```sh
MALLOC_ARENA_MAX=1 taskset -c 3 python3 -B -m benchmarks.bench_mapped_cycle
```

Ein oder 16 TON mit PT 40 ms, 20-ms-Raster. Abwechselnd 0x5555 und
0xAAAA auf die benutzten Bits begrenzt, jeweils drei Scans gehalten,
dann ein Nullbild. Gemischt: S7.I16 bis I31 auf die ST-Bits ab S5.I0,
Ausgänge ab S5.Q0 in umgekehrter Bitfolge ab S6.Q15. Direkter und
gemischter Lauf erhalten dieselben wirksamen Eingänge und Startzeiten.
Die Sollwörter werden unabhängig geprüft. Wie beim [ST-Speicherlauf](#direkter-st-speicherlauf)
Einzelaufruf von `Runtime.scan()` mit Datenübergabe und separat gesamte
Sitzung ab Dateiladen einschließlich Prüfung, E/A-Übergabe, Ausführung,
STOP und Textbericht, ohne echte Wartezeit. Sechs wechselnde Blöcke,
acht Wiederholungen bei vier Scans und drei bei 128. Median der
Blockmittel in µs (x86-64), jeweils **Python / Auto / erzwungenes Rust**.

| TON | Scans | Scan | Direkte Sitzung | Gemischte Sitzung |
|---:|---:|---:|---:|---:|
| 1 | 4 | 5,35 / 5,41 / 7,21 | 304,50 / 329,76 / 341,52 | 454,15 / 481,82 / 494,99 |
| 1 | 128 | 2,86 / 2,94 / 4,05 | 3474,78 / 3486,52 / 3802,68 | 5975,63 / 5996,58 / 6303,40 |
| 16 | 4 | 24,57 / 8,26 / 8,47 | 673,51 / 682,46 / 686,71 | 1000,93 / 1003,05 / 1007,06 |
| 16 | 128 | 22,29 / 4,39 / 4,32 | 7228,70 / 4394,48 / 4303,70 | 11587,72 / 8799,46 / 8760,80 |

Jede gemischte Sitzung dauerte länger als ihr direkter Vergleich.
Auto blieb bei einem TON in Python, erzwungenes Rust war langsamer.
Bei 16 TON nutzte Auto Rust. Der kurze Gesamtlauf war etwas langsamer,
bei 128 Scans verkürzte sich die gemischte Sitzung gegenüber Python um
rund 24 %. Keine Messung am Pi, am Bus oder unter Echtzeitbedingungen.

### Native Bitzuordnung im Speichertakt

[Bedienweg](../README.md#rust-für-die-zuordnung-wählen).
`--rust-ea` fordert beide Richtungen von `sentinel_mapped_io_v1` an,
unabhängig von `--rust-scan`. Die [Python-Anbindung](../sentinel/native/rust_mapped.py)
bindet beim Vorbereiten des Laufs in STOP nur den lokalen Bibliothekspfad.
Eine fehlende Funktion verhindert die Bereitschaft. Keine Auswahl aus
Projektdaten und kein zweiter Versuch über Python.

[Der Rust-Code](../rust/mapped_io.rs) verarbeitet pro Aufruf eine Richtung:
0 für die vollständigen gemischten Eingangsbytes, 1 für die logischen
Sollwörter, jeweils Little Endian. Der Plan enthält Richtung, logische
und gemischte Stationszahl, die Eingangsbreiten der Mischstationen und
je Verbindung vier Bytes (Quellindex, -bit, Zielindex, -bit). Auch
Ausgangsindizes beziehen sich auf die **volle** Stationsliste. Nur bei
der Rückgabe entfallen reine Eingangsstationen. Rust prüft Breiten,
Richtung, Indizes, Doppelbelegung und unzugeordnete aktive ST-Ausgänge.
Erst danach schreibt es alle Zielwörter in einen frischen Puffer. Null
als Rückgabelänge bedeutet Fehler, nicht ein gültiges Nullbild. Die
oberen 16 Bits jedes 32-Bit-Felds müssen nach dem Aufruf null sein.
Die Vorbelegung mit Einsen macht auch ausgelassene Nullwörter sichtbar.

Python kontrolliert weiterhin jedes abgebildete Bit und die freien
Zielbits. Für **beide** Wege wird nach der Eingangsprojektion erneut
die Frist und das letzte bestätigte Kernbild geprüft. Der Zeitstempel
bleibt der Start der Runde. Die folgenden Kontrollen derselben Runde
vergleichen alle vier Bilder mit separaten Kopien, statt dieselben
Bitverbindungen erneut abzulaufen. Bei einem Fehler endet die Sitzung
ohne Ergebnisbericht. Ein bereits laufender nativer Aufruf lässt sich
damit nicht unterbrechen. Es gibt keinen Buszugriff.

```sh
python3 -B -m unittest tests.native.test_rust_mapped tests.projects.test_mapped_cycle
MALLOC_ARENA_MAX=1 taskset -c 3 python3 -B -m benchmarks.bench_mapped_cycle
```

Wie [oben](#gemischtes-ea-abbild-am-st-original), nun zusätzlich
128 BOOL-Kopien mit 256 Verbindungen: acht logische Stationen S3–S10,
je 16 Bits aus dem oberen Eingangswort von S13–S20 und bitgespiegelt
auf S23–S30. Die drei Sitzungsarten wechseln in sechs Reihenfolgen.
Alle Kernaufrufe einschließlich Datenübergabe und separat vollständige
gemischte Sitzungen, Median der Blockmittel in µs (lokal Linux x86-64,
Python 3.14.10, rustc 1.100.1, optimiert). Jede Dreiergruppe bezeichnet
den **ST-Kern Python / Auto / erzwungenes Rust**, nicht die Zuordnung.

| Programm | Scans | Runtime.scan | Sitzung mit Python-E/A | Sitzung mit Rust-E/A |
|---|---:|---:|---:|---:|
| 1 TON | 4 | 5,59 / 5,42 / 7,16 | 486,87 / 502,84 / 524,39 | 570,80 / 585,17 / 592,92 |
| 1 TON | 128 | 2,93 / 2,97 / 4,02 | 6738,09 / 6802,75 / 7064,02 | 7719,54 / 7741,21 / 7887,48 |
| 16 TON | 4 | 25,09 / 8,66 / 8,78 | 1009,73 / 1012,88 / 1011,59 | 1108,29 / 1099,29 / 1094,41 |
| 16 TON | 128 | 26,12 / 5,27 / 5,24 | 13506,18 / 10411,67 / 10139,01 | 14526,77 / 11164,30 / 11039,47 |
| 128 BOOL | 4 | 31,45 / 9,57 / 9,54 | 2871,15 / 2923,23 / 2948,68 | 2992,05 / 3031,72 / 3037,68 |
| 128 BOOL | 128 | 28,93 / 6,86 / 6,81 | 27188,53 / 25082,15 / 24886,23 | 26741,93 / 24231,79 / 24302,67 |

Nur die lange Folge mit 256 Verbindungen war mit Rust-E/A kürzer
(Auto: rund 3,4 %). Die zwei zusätzlichen Bibliotheksaufrufe pro
Runde lohnten sich in den übrigen Fällen nicht. Deshalb bleibt die
Option explizit. Beim Vergleich mit dem separat gebauten Vorgänger
`5fa091d` ändern sich auch die gemeinsamen Prüfungen: dessen Sitzungen
mit Auto und Python-E/A lagen bei 128 Scans für 1 TON, 16 TON und
128 BOOL bei 6178,01 / 8834,74 / 27636,45 µs. Dieser Vergleich ist
kein isolierter Rust-Effekt und keine Vorhersage für Pi oder Bus.

### Gemischte Einzelbilder mit Zeitstempel

[MappedCycle](../sentinel/monitoring/mapped_series.py) nutzt denselben
privaten ST-Scanadapter wie der [Dateilauf](../README.md#v2-st-direkt-am-gemischten-ea-abbild-prüfen).
Das [Beispiel mit Einzelbildern](../README.md#gemischte-einzelbilder-mit-zeitstempel-prüfen)
benötigt keine native Bibliothek.
Mit `rust_backend=RustScan()` aus `sentinel.native.rust_scan` entscheidet
die automatische Kernwahl, mit `rust_io=True` sind beide nativen
Bitprojektionen zwingend. Ohne diese Optionen rechnet Python. Keine
neue ABI. Die Prüfung des Plans, der vorigen Übernahme, der Zeitstempel,
des Kern-STOP und der Ergebnisfreigabe bleibt beim Python-Aufrufer.
Ein Fehler löst keine Wiederholung des Scans aus.

```sh
python3 -B -m unittest tests.monitoring.test_mapped_series
MALLOC_ARENA_MAX=1 taskset -c 3 python3 -B -m benchmarks.bench_mapped_cycle --einzelbilder
```

Nach dem [lokalen Bau](#bauen-und-prüfen), gleiche Programme, Eingänge
und Zeitpunkte wie beim [Vergleich der Bitzuordnung](#native-bitzuordnung-im-speichertakt).
Linux x86-64, Python 3.14.10, rustc 1.100.1, sechs rotierende Blöcke.
Median der Blockmittel in µs, jeweils ST-Kern **Python / Auto / erzwungenes Rust**.
Scan: je vollständigem `Runtime.scan()` einschließlich Datenübergabe.
Alle anderen Spalten: gesamte Folge. Dateipaar mit Python-E/A, Dateizugriff,
simuliertem Dialog und Bericht. Einzelbilder ab vorliegenden Projekt- und
Kanalbytes, Plan und Eingangsbytes, inklusive Kompilierung, Bindung,
Übergaben, STOP und Ergebnisabruf. Kein Dialog, Dateilesen oder Textbericht.
Die Unterschiede zum Dateipaar sind deshalb kein isolierter Rust-Effekt.

| Programm | Scans | Scan | Dateipaar | Einzelbilder Python-E/A | Einzelbilder Rust-E/A |
|---|---:|---:|---:|---:|---:|
| 1 TON | 4 | 5,53 / 5,49 / 7,10 | 493,96 / 507,28 / 533,12 | 349,46 / 363,39 / 387,50 | 420,96 / 438,92 / 453,36 |
| 1 TON | 128 | 2,95 / 2,94 / 4,05 | 6764,65 / 6785,94 / 7079,73 | 5535,27 / 5546,68 / 5870,05 | 6533,19 / 6552,61 / 6680,65 |
| 16 TON | 4 | 25,35 / 8,42 / 8,51 | 1029,09 / 1037,95 / 1026,40 | 855,04 / 854,54 / 849,07 | 941,56 / 923,09 / 920,88 |
| 16 TON | 128 | 22,24 / 4,54 / 4,44 | 11231,63 / 8659,57 / 8572,94 | 10083,80 / 7586,14 / 7434,88 | 10911,07 / 8084,24 / 8022,39 |
| 128 BOOL | 4 | 25,98 / 8,45 / 8,12 | 2455,25 / 2455,50 / 2454,92 | 2202,84 / 2217,64 / 2205,33 | 2273,82 / 2293,72 / 2273,78 |
| 128 BOOL | 128 | 23,93 / 5,89 / 5,86 | 22893,52 / 20934,72 / 20821,38 | 20360,65 / 18485,37 / 18476,16 | 19908,27 / 17713,49 / 17727,25 |

Mit 16 TON und 128 Bildern dauerte die Einzelbildfolge mit Auto und
Python-E/A rund 25 % weniger lang als mit Python-Kern. Bei einem TON
bleibt Auto in Python, erzwungenes Rust war langsamer. Die zusätzliche
Rust-E/A lohnte sich hier nur bei 128 BOOL und 128 Bildern. Keine
Aussage über Raspberry Pi, PROFIBUS oder Echtzeit.

### Direkter Grafikspeicherlauf

Für [KOP, FUP und SFC](../README.md#kop-fup-und-sfc-ohne-browser-ausführen)
gilt die gleiche Aufgabenteilung wie beim direkten ST-Lauf.
`Runtime.project_guard()` bindet die gewählte Sprache, den
Originalgraphen und den kompilierten Plan. KOP und FUP nutzen den
bestehenden nativen Stromflusskern oberhalb der jeweiligen Schwelle.
Mit `--rust-scan` erzeugt Rust für SFC **im STOP** die Schritttabelle.
Python prüft und kopiert die Tabelle; im RUN liest Python die passende
Zeile. Ohne bestätigte Tabelle kein Ersatzlauf im so gewählten SFC-Modus.
Der Projektadapter prüft Aktion und Schrittwechsel pro Bild gegen den
gebundenen Schrittplan und beim STOP die Rückkehr zum Initialschritt.
Es wird kein zweites ST-Programm erzeugt.

```sh
MALLOC_ARENA_MAX=1 taskset -c 3 python3 -B -m benchmarks.bench_st_cycle --grafik
```

Gleicher [Messweg](#direkter-st-speicherlauf) wie bei ST, mit einer
Station S5, 256 KOP-Kontakten (vier Spulen), 64 FUP-Blöcken (62 NOT)
oder der vierstufigen Beispielkette. KOP/FUP wiederholt IW 0, 1, 255,
65534; SFC 1, 2, 4, 0, 2, 4 für beide Zweige mit Rückkehr zum Start.
Vollständiger Einzelaufruf von `Runtime.scan()` einschließlich Übergabe
bzw. gesamte Sitzung einschließlich Bindung, Scans, STOP und Textbericht.
Median der Blockmittel in µs. Bei SFC bedeutet Rust hier immer
**Tabellenvorbereitung**, kein nativer Aufruf pro Scan.

| Sprache | Scans | Scan Python / Auto / Rust | Lauf Python / Auto / Rust |
|---|---:|---:|---:|
| KOP | 4 | 22,35 / 11,13 / 11,38 | 678,89 / 809,68 / 815,84 |
| KOP | 128 | 22,72 / 9,37 / 10,49 | 6677,48 / 5218,49 / 5823,92 |
| FUP | 4 | 6,25 / 7,26 / 7,33 | 519,18 / 562,34 / 600,30 |
| FUP | 128 | 4,69 / 4,64 / 4,29 | 3764,80 / 4371,23 / 4099,06 |
| SFC | 4 | 2,69 / 2,29 / 2,32 | 269,52 / 304,95 / 306,97 |
| SFC | 128 | 1,41 / 1,22 / 1,22 | 3297,84 / 3287,26 / 3295,09 |

Die Automatik wählte hier jeweils den Rust-Pfad. Alle drei kurzen
Gesamtläufe und beide FUP-Gesamtläufe waren damit langsamer. Beim langen
KOP-Lauf war die gesamte Sitzung kürzer, bei SFC nahezu gleich lang.
Keine Pi-, Bus- oder Echtzeitmessung.

### ST-Verläufe ohne Revisionsbindung

`profile_replay.replay()` prüft auch ohne Revisionsbeleg jede übernommene
Runde mit `dp_profile.checked_rounds()`. `ProfileScan.ready_at_zero()` und
`stopped_at_zero()` prüfen den Anfangs- und Endzustand. Die Prüfung der
vom Python-Host gehaltenen Wörter, Startzeiten und Zähler bleibt bei
diesem Host. Die normale ST-Nachrechnung bleibt die Python-Referenz und
lädt keine native Bibliothek. Kein zweiter Interpreter oder neue ABI
für die historische Auswertung. Der laufende Scanpfad wurde nicht geändert.

Offline-Gegenprobe gegen `597107e`: 3.072 Berichte, 394.752 Runden je
Stand, 1.848.344 Berichtsbytes identisch. 1 bis 256 Runden, gleiche und
abweichende Sollwerte, LF/CRLF, identische und umformatierte Profilbytes.
Lokale Zeiten **vorher → jetzt in µs** je vollständigem `replay()` ab
vorliegenden Bytes, einschließlich Profilprüfung, Datenübergabe, aller
`Runtime.scan()`-Aufrufe und STOP, ohne Datei- oder Terminalausgabe.
Median von sieben Blockmitteln auf CPU 3, Linux x86-64, Python 3.14.10.

| Runden | V1 | V2 | V2 mit Rückmeldevergleich |
| ---: | ---: | ---: | ---: |
| 5 | 139,53 → 232,63 | 143,83 → 234,43 | 156,01 → 244,95 |
| 256 | 2277,65 → 4572,67 | 2294,29 → 4664,94 | 2400,45 → 4907,01 |

Alle Varianten wurden langsamer. Die 256 identischen Bilder mit
Startzeit 0 prüfen insbesondere den Zähler. Das sind weder Zykluszeiten
noch Messungen auf dem Pi oder am Bus. In getrennten Kopien beider
Stände jeweils vom Projektverzeichnis aus ausführen:

```sh
MALLOC_ARENA_MAX=1 taskset -c 3 python3 -B - <<'PY'
from statistics import median
from timeit import repeat
from tests.projects.test_profile_replay import RAW, HISTORY, series
from tests.monitoring.test_round_checksum import seal
from profile_replay import replay
for rows, count in ((HISTORY.read_bytes(), 128), (series(["0.000000"] * 256), 8)):
    for label, h, pair in (("V1", rows, None), ("V2", seal(rows), None),
                           ("V2+I", seal(rows), ("S5.Q15", "S7.I30"))):
        def run():
            result = replay(RAW, h, feedback=pair)
            assert (result.summary if pair else result).differences == 0
        run()
        print(count, label, round(median(repeat(run, number=count, repeat=7))*1e6/count, 2))
PY
```

### Revisionsnachrechnung und bestätigte Runden

Bei [--grafik-revision](PROFIBUS.md#signalfolgen-direkt-aus-der-originalrevision-nachrechnen)
liefert `RevisionBinding.read_files()` nach dem Sollvergleich die drei
Originale aus derselben Kopie. Die Archivprüfung, Belegprüfung mit
`hashlib` und Bitspalten der Grafik bleiben in Python. Sie sind unabhängig
vom gemeinsamen nativen BOOL-Auswerter. Ordner und Revision nutzen
`profile_replay._graph_files()`: dieselben privaten Kerne, dieselbe
Rückzuordnung, vollständige Wörter, relative Zeit und exakter Zähler je
Runde. Nach STOP muss das letzte Eingangsbild erhalten und Q null sein.
`Runtime.confirms_words(scans=…)` verlangt im STOP auch gelöschte Scanzeit
und Beobachtung. Die normale Simulatorabfrage ohne Zählervorgabe bleibt
unverändert. Kein neuer nativer Einstiegspunkt.

Lokaler Vergleich mit `078202b`: CPU 3, Linux x86-64, Python 3.14.10,
Rust 1.100.1, `-O -C codegen-units=1`. Median der sechs Blockmittel,
85 Wiederholungen für sechs Runden, zwei für 256. Dieselben Runden,
gleiche optimierte Bibliothek, vollständige Aufrufe einschließlich
Übersetzung, Wahrheitstabelle, E/A-Übergabe, beider `Runtime.scan()`,
Symbolfolgen und STOP. Revision zusätzlich ab den gesamten Archivbytes
mit Sollhash und beiden Belegen. Ohne Dateizugriff, Bibliotheksladen
oder Terminalausgabe. Keine Messung am Pi oder Bus.

| Projekt / Runden | Ordner vorher ms | Ordner jetzt ms | Originalrevision ms |
| --- | ---: | ---: | ---: |
| KOP / 6 | 0,503 / 0,524 / 0,631 | 0,574 / 0,602 / 0,704 | 0,934 / 0,954 / 1,076 |
| KOP / 256 | 113,010 / 28,123 / 28,318 | 112,982 / 31,105 / 31,323 | 123,741 / 39,704 / 39,719 |
| FUP / 6 | 0,539 / 0,566 / 0,670 | 0,645 / 0,669 / 0,782 | 1,074 / 1,095 / 1,220 |
| FUP / 256 | 53,855 / 15,242 / 15,339 | 56,638 / 19,045 / 18,951 | 62,276 / 23,486 / 24,001 |

Jeweils **Python / Automatik / Rust erzwungen**. Die zusätzlichen
Bestätigungen kosteten gegenüber dem alten Ordnerweg meist Zeit.
Bei sechs Runden war Python am schnellsten, bei den großen Plänen
(KOP 16 × 64 Kontakte, FUP 64 Blöcke) waren beide Rust-Varianten schneller
als Python. Die Automatik wählte dort beide Rust-Kerne. Das ist keine
Beschleunigung durch die Revisionsprüfung.

```sh
taskset -c 3 python3 -B -m benchmarks.bench_graph_replay
taskset -c 3 python3 -B -m benchmarks.bench_graph_replay --revision
```

Für den exakten Versionsvergleich in beiden Wegwerfkopien die zufällige
Lauf-ID der großen synthetischen Beispiele vor dem Erstellen der Belege
fixieren. Das folgende Beispiel ersetzt nur im Messprozess die ID-Quelle.
Für den Ordnerweg das letzte Argument weglassen:

```sh
MALLOC_ARENA_MAX=1 taskset -c 3 python3 -B -c 'import runpy;from unittest.mock import patch
with patch("sentinel.profibus.shadow_events.urandom",return_value=bytes.fromhex("0000000000000005")):
 runpy.run_module("benchmarks.bench_graph_replay",run_name="__main__")' --revision
```

## Projektkanal für Originalprojekte

[Bedienung](../README.md#originalprojekt-lokal-übertragen-und-im-ram-starten).
`cycle_transfer.py` verwendet denselben [lokalen Rust-Sender](#lokaler-v2-projektkanal)
wie die Revisionskonsole, aber eine eigene Sitzung und höchstens 64 KiB
je Datei. Hier der Einzelprojektweg; für zwei Dateien siehe
[E/A-Paar](#projektkanal-für-ein-ea-paar).
`profile_transfer.send_file()` prüft die reguläre Datei; vor Prozessstart
liest der Python-Adapter über `pread` vom selben Deskriptor ohne Versatz
für den Sender. Er vergleicht den erwarteten SHA-256, kompiliert und prüft
Sprache und Speicherart. Keine Übertragung bei abgelehntem Vorabtest.
Der Empfänger wiederholt diese Prüfungen auf den tatsächlichen Pipe-Bytes.
Kein Ersatzlesen bei Senderfehler. Für die Übernahme vergleicht er nochmals
die Originalbytes. Geschützte lokale Verzeichnisse und unveränderte
Standarddeskriptoren vorausgesetzt; keine atomare Dateisperre oder
Authentizitätsgarantie.

Der Rust-Prozess transportiert ausschließlich Bytes, unabhängig vom optionalen
Rust-Scankern. Der Python-Empfänger hält den geprüften Kern in STOP und
verantwortet die Freigaben, wie beim Dateilauf auch den Zeitplan und die
Bestätigung über `st_cycle.run_bound()`. Der Vergleich bindet den letzten
geprüften Dateistand, nicht dessen künftige Änderungen. Keine Datei- oder
Senderoperation pro Scan. Keine Erweiterung des STOP-only-Revisionsdialogs.

Für [getrennte Prozesse](../README.md#projekt-und-bedienung-über-getrennte-kanäle)
prüft `--senden` zuerst die Quelle und wartet wie oben auf alle Bytes, EOF
und den erfolgreichen Exit des Rust-Senders. Erst nach erneuter Projektprüfung
sendet der Python-Adapter [project_pipe.py](../sentinel/projects/project_pipe.py)
die Originalbytes über eine zweite, anonyme Pipe. Es folgen separat die
vier Abschlussbytes `00 4f 4b 0a` und das Kanalende. Keine Pfade oder Befehle.
Der Empfänger `--projekt-fd FD` erwartet die Länge seiner vorgeprüften
Referenz (1–65.536 Byte), den Abschluss und EOF. Er prüft Bytegleichheit
und baut den Kern aus den **empfangenen** Bytes auf. Vor der Übernahme
liest er die Referenz erneut. Kein Rückgriff auf die Datei bei Kanalfehler.

Die zweite Pipe nutzt je Richtung eine eigene nichtblockierende Öffnung
über Linux-procfs und eine monotone Frist von unter fünf Sekunden, nicht
eine gemeinsame Uhr für beide Prozesse. Die Frist gilt nicht für die
lokale Dateiprüfung oder den STOP-Dialog. Python verwaltet die Deskriptoren
der beiden CLIs und die Freigabe nach dem Rust-Prozessende; kein neuer
Scan- oder Hardwarepfad. Die Markierung bestätigt weder die Identität
noch den Exit des äußeren Senders. Ein Fehler nach ihrer Ausgabe kann
die Übertragung nicht zurückrufen. Die Messungen unten enthalten diese
zweite Pipe nicht.

Beim [Projektwechsel](../README.md#projekt-vor-dem-ersten-start-wechseln)
prüft der Python-Dialog den bisherigen STOP und verwirft den Startcode
vor jedem neuen Angebot. Der vorhandene Rust-Sender überträgt das neue
Original über eine eigene lokale Pipe. Nur der bestätigte Ersatz verlässt
den bisherigen Dialog mit einem neuen Kern. Die Stationsausgabe wird dann
neu gebunden. Kein Transport während eines Scans, keine Änderung der ABI.
Die Sitzungsmessungen unten enthalten keine Wechsel.

Beim [Taktbild nach der Übernahme](../README.md#taktbild-nach-der-übernahme)
bindet der Empfänger die lokale Stationsausgabe für jeden Startdialog neu.
Er verwendet denselben nicht blockierenden Schreibversuch und dieselben
Frist- und STOP-Prüfungen wie der Dateilauf. Die Abfrage liest das
bestätigte Bild, ohne einen weiteren Scan oder Aufruf des Rust-Senders.
Der Sender kennt weder Stationsauswahl noch Prozesswerte.

Beim optionalen [zweiten Kaltlauf](../README.md#zweiter-kaltlauf-desselben-ram-projekts)
ist für das zuletzt bestätigte Projekt kein erneuter Versand erforderlich.
Der Python-Prozess besitzt die unveränderlichen Bytes, den Befehlsleser
und den ersten STOP-Nachweis. Erst nach Erreichen der geplanten Anzahl,
vollständiger Berichtsausgabe und erneuter STOP- und Fristprüfung baut
er einen neuen Kern aus diesen Bytes auf. Beim E/A-Paar vergleicht er
auch den Plan und beide Zuordnungen. Er prüft den ersten STOP nochmals
vor dem ersten Bild des zweiten Laufs. Native Scans, Zeitprüfung und
E/A-Projektion werden nach dem eigenen Startbefehl neu gebunden.
Kein zusätzlicher ABI-Einstieg. Die folgenden Sitzungsmessungen gelten
für Einzelläufe, nicht für den zweiten Kaltlauf.

```sh
python3 -B -m unittest tests.projects.test_cycle_transfer tests.projects.test_profile_transfer tests.projects.test_project_pipe
python3 -B -m unittest tests.projects.test_ram_change tests.projects.test_ram_cold
MALLOC_ARENA_MAX=1 taskset -c 3 python3 -B -m benchmarks.bench_st_cycle --kanal
MALLOC_ARENA_MAX=1 taskset -c 3 python3 -B -m benchmarks.bench_st_cycle --kanal --grafik
```

Mit lokal gebauter Scanbibliothek und Sender. Für den direkten Vergleich
`--kanal` weglassen. Gleiche Programme, Bilder, simulierte Taktzeit und
Blockmittel wie bei [ST](#direkter-st-speicherlauf) und
[Grafik](#direkter-grafikspeicherlauf). Median in µs auf x86-64.
Einzelscan: gesamter `Runtime.scan()` mit Datenübergabe. Sitzung: ab
Empfangsaufruf inklusive Vorabprüfung, echtem Senderprozess, Übernahmedialog
mit simulierten Konsolenbefehlen, Vergleich, Bindung, Scans, STOP und
Speicherbericht. Ohne Bedienwartezeit und ohne Start des Python-Interpreters.
Die drei Werte je Spalte stehen für **Python / Auto / erzwungene Rust-Wahl**
beim Scan (SFC: im STOP vorbereitete Tabelle).

| Beispiel | Scans | Scan | Sitzung mit Kanal | Direkt, Auto |
|---|---:|---:|---:|---:|
| ST, 1 Gruppe | 4 | 12,65 / 8,72 / 8,61 | 2733,64 / 2861,18 / 2774,88 | 524,53 |
| ST, 1 Gruppe | 128 | 7,28 / 4,34 / 4,82 | 8450,84 / 6231,13 / 7174,84 | 4062,05 |
| ST, 21 Gruppen | 4 | 153,99 / 17,21 / 18,01 | 6523,65 / 6636,26 / 6854,83 | 2606,00 |
| ST, 21 Gruppen | 128 | 117,88 / 8,12 / 7,44 | 26770,42 / 11788,07 / 12300,44 | 6898,33 |
| KOP | 4 | 24,84 / 14,03 / 15,15 | 3584,28 / 3337,92 / 3757,34 | 830,53 |
| KOP | 128 | 20,57 / 9,17 / 8,86 | 8882,37 / 7689,21 / 8212,64 | 4983,35 |
| FUP | 4 | 8,62 / 8,69 / 9,36 | 3029,30 / 3288,64 / 3059,76 | 583,58 |
| FUP | 128 | 4,93 / 4,16 / 4,11 | 7198,03 / 6881,23 / 6500,17 | 4102,16 |
| SFC | 4 | 3,17 / 2,69 / 2,90 | 2639,85 / 2403,78 / 2588,81 | 316,79 |
| SFC | 128 | 1,53 / 1,48 / 1,46 | 5949,45 / 6644,62 / 5903,26 | 3290,08 |

In dieser Reihe war die automatische Wahl jeweils nativ bzw. mit
Rust-Tabelle. Die zusätzliche Übertragung und Prüfung verlängerte alle
Auto-Sitzungen gegenüber direktem Öffnen. Innerhalb des Kanalbetriebs
waren die kurzen ST- und FUP-Läufe sowie der lange SFC-Lauf mit Auto
langsamer als mit Python. Die lange ST-Sitzung mit 21 Gruppen war mit Auto
rund 56 % kürzer. Keine Pi-, Netz-, Bus- oder Echtzeitmessung.

## Projektkanal für ein EA-Paar

[Bedienweg](../README.md#st-projekt-und-kanaldatei-gemeinsam-in-den-ram-übertragen).
`cycle_transfer.py ST … --kanaele …` prüft das Paar vor der ersten
Sendung. Die beiden regulären Dateien (je maximal 64 KiB) gehen
nacheinander durch denselben [Rust-Sender](#lokaler-v2-projektkanal),
jeweils als eigener Prozess mit eigener Pipe und eigener Zeitgrenze.
Die über `pread` geprüften Bytes und die empfangenen Bytes müssen jeweils
exakt zum vorgeprüften Stand passen. Wenn die zweite Sendung scheitert,
kann die erste bereits abgeschlossen sein. **Es gibt keine Teilübernahme.**

Der Empfänger erzeugt mit `mapped_cycle.prepare_project()` aus den
empfangenen Daten einen eigenen STOP-Kern. Er gleicht auch die logischen
Stationen, das Programm, den Plan und beide Bitzuordnungen mit der
Vorprüfung ab. Erst dann darf die Konsole die Übernahme anbieten. Sie
vergleicht die Quelldateien beim Bestätigen nochmals mit dem Empfang.
Nach der gemeinsamen Übernahme folgt der separate Offline-Vergleich.
Die Bedienkennungen sind keine Authentifizierung.

Rust übernimmt den Transport; Python bleibt für Paarprüfung und
Bedienentscheidungen zuständig, weil der bestehende Projektleser,
der ST-Compiler und die STOP-Prüfung dort liegen. Keine neue ABI.
`MappedProject.run()` verwendet denselben Takt, dieselbe Übergabeprüfung
und dieselbe optionale [Rust-Zuordnung](#native-bitzuordnung-im-speichertakt)
wie der direkte Dateilauf. Ein Fehler startet weder einen zweiten
Übertragungsversuch noch einen Ersatzlauf.

```sh
python3 -B -m unittest tests.projects.test_mapped_transfer tests.projects.test_cycle_transfer
MALLOC_ARENA_MAX=1 taskset -c 3 python3 -B -m benchmarks.bench_mapped_cycle --kanal
```

Eingänge, Zeitraster und sechs wechselnde Messblöcke wie bei der
[Bitzuordnung](#native-bitzuordnung-im-speichertakt). Die Messung
umfasst bei beiden Kanalvarianten auch beide echten Senderprozesse,
Übernahme, erneutes Lesen, Vergleich, STOP und Textbericht.
Bedienbefehle und Taktzeit sind simuliert. Ab **Speicher bereit**
müssen die Berichte bis auf die Kennzeichnung der Rust-Zuordnung
übereinstimmen. Getrennt davon vollständige `Runtime.scan()`-Aufrufe
mit Datenübergabe. Median der Blockmittel in µs, CPU 3, Linux x86-64,
Python 3.14.10, rustc 1.100.1, optimiert. Je Spalte **ST-Kern Python /
Auto / Rust erzwungen**. Die Dateipaarspalte verwendet Python-E/A.

| Programm | Scans | Runtime.scan | Dateipaar | Kanal Python-E/A | Kanal Rust-E/A |
|---|---:|---:|---:|---:|---:|
| 1 TON | 4 | 6,84 / 6,60 / 8,35 | 574,52 / 628,99 / 635,59 | 4419,54 / 4354,85 / 4602,12 | 4641,00 / 4750,43 / 4903,20 |
| 1 TON | 128 | 3,38 / 3,33 / 4,24 | 6688,12 / 6699,89 / 7633,71 | 11586,23 / 12446,05 / 13663,07 | 12683,29 / 13257,32 / 12584,77 |
| 16 TON | 4 | 28,32 / 10,01 / 10,13 | 1166,95 / 1294,26 / 1220,03 | 5337,60 / 5483,62 / 5520,26 | 5482,99 / 5935,26 / 5485,54 |
| 16 TON | 128 | 25,15 / 4,93 / 4,81 | 12975,03 / 10221,30 / 9403,92 | 18409,94 / 14267,49 / 13813,70 | 17497,44 / 14894,40 / 14488,53 |
| 128 BOOL | 4 | 32,28 / 9,03 / 9,37 | 2979,92 / 2863,71 / 2999,41 | 9421,29 / 8758,51 / 8954,63 | 9366,63 / 8875,00 / 8721,23 |
| 128 BOOL | 128 | 26,41 / 6,18 / 6,16 | 24096,94 / 23526,21 / 23181,43 | 33024,66 / 30442,22 / 27747,19 | 32483,95 / 27183,59 / 27581,24 |

Der Kanal war stets langsamer als das direkte Öffnen des Paars.
Bei 16 TON und 128 Scans verkürzte die automatische Kernwahl mit
Python-E/A die Kanalsitzung gegenüber dem Python-Kern um rund 23 %.
Bei vier Scans dauerte sie etwas länger. Bei einem TON blieb Auto
in Python. Prozessstart und Systemlast beeinflussen die Messung;
keine Aussage über Pi, Bus oder Echtzeit.

## Lokaler V2-Projektkanal

Der [V2-Empfang in STOP](PROFIBUS.md#eine-v2-revision-über-einen-eigenen-projektkanal-empfangen)
nutzt einen separaten Rust-Prozess, keine Erweiterung der Scanbibliothek.
Unter Linux mit dem lokalen Rust-Werkzeugsatz aus dem Projektverzeichnis
bauen, nur im vertrauenswürdigen Programmverzeichnis, nicht im laufenden
Betrieb ersetzen:

```sh
rustc -C codegen-units=1 --edition=2021 -D warnings -O rust/revision_send.rs -o sentinel-v2-send
python3 -B -m unittest tests.projects.test_profile_transfer
taskset -c 3 python3 -B -m benchmarks.bench_profile_transfer
```

- `project_versions.open_regular_file` hält die geprüfte reguläre Datei
  über denselben Deskriptor wie für den bisherigen Leser. Die Konsole
  übergibt dem Sender diesen Lesezugriff als eigene Standardeingabe,
  nicht das Bedienterminal. `rust/revision_send.rs` verlangt eine reguläre
  Datei mit 1 bis 524 288 Bytes und eine anonyme Pipe als Ausgabe.
  Er liest bis zur erwarteten Länge plus höchstens einem Prüfbyte,
  prüft die Länge und schreibt erst dann die Originalbytes vollständig.
  Keine Projektauslegung im Sender. Keine Dateinamen oder Inhalte als
  Prozessargumente. Der Sender ist kein eigenständiger Bedienbefehl.
- `profile_transfer.py` erstellt die Pipe je Empfang neu, liest
  nichtblockierend mit eigener Längengrenze bis EOF und verlangt
  Exit 0. Die Frist von fünf Sekunden ab vor dem Prozessstart gilt
  bis zur Bestätigung des Senderendes, nicht für das Öffnen der
  Quelldatei oder die anschließende Übersetzung. Bei Fehler wird ein
  noch nicht beendeter eigener Sender beendet und bis zu zwei Sekunden
  auf sein Ende gewartet. Unklares Ende bricht die Sitzung ab.
  Standardverhalten von SIGCHLD und kein fremder Prozessabräumer
  erforderlich. Keine harte Obergrenze für blockierende Systemaufrufe.
- SHA-256 über **alle** empfangenen Bytes vor dem Entpacken. Python
  besitzt bereits den V2-Parser, den lokalen Einmalcode und den einzigen
  RAM-Stand. `profile_console.ProfileStation` verwendet dieselbe
  Neuübersetzung und Abschlussprüfung wie bei der direkten Revision.
  Kein zweiter Parser, keine neue ABI, kein Einfluss auf `Runtime.scan()`.

### Einzelrevision aus dem Empfang sichern

[`empfang-sichern`](PROFIBUS.md#empfangene-einzelrevision-aus-dem-ram-sichern)
benötigt keinen zweiten Transfer. Der Rust-Sender hat die unveränderten
Bytes bereits geliefert und ist beendet. `_PackageOffer.expected_sha256`
enthält den Sollwert, `via_channel` unterscheidet den Empfang vom direkten
Dateiabgleich. Nur nach bestätigtem Empfang erhält `_PackageJob` den
`received_sha256`. Dieser Wert gehört zum Übernahmevorgang, nicht zum
Paketformat. `ProfileStation.select` bestätigt ID und Paket einschließlich
der Signalprobe erneut. Die gewählte Kernbindung bleibt erhalten.

Die Python-Konsole besitzt den RAM-Stand und verwendet die bestehende
Dateiveröffentlichung `project_versions._export_new` samt Rückleseprüfung.
Eine zusätzliche ABI würde diese einmalige Übergabe außerhalb des
Scanpfads duplizieren. Für Einzelrevisionen mit `require_empty=True`
sperrt der Helfer den geöffneten Zielordner per nichtblockierendem
`flock` vor der Leerprüfung bis einschließlich Rücklesen und erneuter
Inhaltskontrolle. Das gilt auch beim KOP-/FUP-Paketexport. Ein anderer
solcher Export scheitert während der Sperre oder trifft auf einen
belegten Ordner. Nicht kooperierende Schreiber bleiben möglich.
Ein später Fehler bricht die Bestätigung ab; nichts wird zurückgelöscht.
Keine Änderung an `Runtime.scan()`, am Sender oder am Bus.

### Direkter Sollvergleich von Einzelrevisionen

[`revision-pruefen`](PROFIBUS.md#einzelrevision-vor-der-übernahme-mit-dem-sollwert-prüfen)
liest ohne Sender. Konsole und historische Nachrechnung verwenden
`sentinel.projects.revision_run.valid_revision` und `check_revision_hash`.
Der Abgleich erfolgt vor dem Entpacken. Er bleibt zusammen mit
Revisionsleser, Angebotsverwaltung und RAM-Wechsel in Python. Ein zweiter
Parser oder eine weitere Transfer-ABI ist nicht nötig. KOP/FUP nutzen
weiter die optionale native Kernwahl, die Prüfung des V2-Nullbilds
bleibt in Python. Ein Fehler im gewählten Kern erlaubt keinen Ersatzlauf.

Lokal auf x86-64, CPU 3, nach [dem Bau](#bauen-und-prüfen):

```sh
MALLOC_ARENA_MAX=1 taskset -c 3 python3 -B -m benchmarks.bench_profile_transfer --sollwert
MALLOC_ARENA_MAX=1 taskset -c 3 python3 -B -m benchmarks.bench_profile_transfer --grafik --sollwert
```

Median von sechs Blockmitteln je Variante, Reihenfolge ABBA dreimal,
16 Übernahmen je Block für V2, acht für die Grafikbeispiele und eine
für große Grafiken. A = bisheriger Dateibefehl, B = Datei mit Sollwert.
Identische Revisionsbytes und Paketvergleich je Übernahme. Gemessen
werden Angebot und Bestätigung in STOP einschließlich Lesen, Übersetzung,
vollständigen `Runtime.scan()`-Aufrufen mit Datenübergabe und Prüfung,
Rücklesen, Berichtsbildung und RAM-Wechsel. Ohne Erzeugen des Archivs,
Beschaffen des Sollwerts, Terminalausgabe oder Bedienzeit.

| Paket | Python A → B (ms) | automatische Kernwahl A → B (ms) |
| --- | ---: | ---: |
| V2, 1.306 Bytes | 1,125 → 1,164 | – |
| V2, 512 KiB | 3,014 → 3,734 | – |
| KOP, Beispiel | 3,094 → 3,222 | 3,119 → 3,210 |
| KOP, groß | 267,800 → 265,092 | 82,309 → 83,055 |
| FUP, Beispiel | 2,626 → 2,707 | 2,618 → 2,686 |
| FUP, groß | 120,793 → 121,793 | 53,350 → 55,250 |

Der Sollvergleich war bis auf einen Messfall langsamer. Bei den großen
Grafiken war die automatische Kernwahl deutlich schneller als Python,
nicht generell bei den kleinen Beispielen. Zusätzlich derselbe V2-Aufruf
ohne Optionen gegen `6b815ed`: Datei / Rust-Kanal bei 1.306 Bytes
1,393 / 3,315 → 1,111 / 3,323 ms, bei 512 KiB 3,307 / 6,651 →
2,963 / 7,078 ms. Keine Beschleunigung des Dateilesers aus den
Schwankungen ableiten. Keine Pi-, Bus- oder Echtzeitmessung.

### Kosten der lokalen Übernahme

`benchmarks/bench_profile_transfer.py` misst je eine vollständige Prüfung und
Bestätigung in STOP mit identischen Revisionsbytes, inklusive Senderstart,
Übertragung und Sollhash beim Kanal, in beiden Fällen einschließlich
Berichtsbildung im Speicher, erneuter Datei- und Signalprüfung und
RAM-Übernahme. Ohne Erzeugung der Beispieldatei, Bedienzeit oder
Terminalausgabe. Das geprüfte Paket einschließlich Revision muss gleich
sein. Beispiel `symbolik.json` mit `mischprofil.kanaele.json`, zweiter
Fall mit Leerzeichen bis zur Containergrenze aufgefüllt.

Linux x86-64, CPU 3, Python 3.14.10, rustc 1.100.1, Median aus sechs
Blöcken je 16 Übernahmen pro Weg, Reihenfolge ABBA dreimal:

| Revisionsbytes | direkt ms | Rust-Kanal ms |
|---:|---:|---:|
| 1 306 | 1,044 | 3,045 |
| 524 288 | 2,637 | 5,766 |

Zusätzlich die Dateien `project_versions.py` und `profile_console.py`
aus `aac786d` als direkte Referenz in einer Kopie von `33d0221` verwenden.
Für diese historischen Vergleiche lagen Python-Module und Messprogramme
noch im Hauptverzeichnis: dort z. B. `python3 -B bench_profile_transfer.py`
statt `python3 -B -m benchmarks.bench_profile_transfer` verwenden. Alte
Dateien nicht mit den heutigen Paketimporten mischen.
Sonst dieselben Eingaben und Bedingungen,
sechs Reihenfolgen der drei Varianten mit je 16 Übernahmen. Median
Vorgänger direkt / aktuell direkt / aktuell Rust-Kanal in ms:
1,221 / 1,097 / 3,247 und 2,987 / 2,885 / 6,670.
**Der zusätzliche Prozess mit eigener Übergabe ist langsamer.** Die
Messung erfasst unterschiedliche Übertragungswege, keinen isolierten
Sprachvergleich. Keine Aussage zu Pi, Netzwerk, PROFIBUS oder Echtzeit.

### KOP und FUP über denselben Sender

[Bedienweg und Proben](PROFIBUS.md#eine-grafikrevision-über-den-projektkanal-empfangen).
Der vorhandene Rust-Sender ist formatneutral. Keine weitere Transfer-ABI
und kein zweiter Kommunikationsweg. Python bindet den gewählten Befehl
an die jeweilige Paketart und vergleicht die vollständigen Originalbytes
vor dem RAM-Wechsel. Mit `profile_transfer.py --rust-scan` müssen die
lokale Scanbibliothek und ihre benötigten Symbole verfügbar sein.
Die automatische Auswahl erfolgt für Grafik und übersetztes ST getrennt.
Ein Fehler der gewählten nativen Ausführung bricht die Prüfung ab.
Der zusätzliche Nullbildbericht bleibt wie bei der Dateiübernahme in Python.

`profile_map._compare_images` prüft bei jeder Maske zusätzlich die
gehaltenen E/A-Wörter beider Kerne einschließlich reiner Eingangsstationen.
`Runtime.confirms_words` prüft auch die vollständigen Wörterbücher hinter
der geordneten Kopie. Weder ein zusätzlicher Schlüssel noch ein als
Wort ausgegebener Wahrheitswert ist zulässig. Die STOP-Zähler dürfen
sich während des Vergleichs nicht ändern. Vor dem Bericht ist pro
Prüfkern genau ein STOP mit vollständigem Soll-Nullbild erforderlich.
Auch die getrennte Beispielrunde in `dp_profile.check` muss ihren STOP
bestätigen. Bei einer Unterbrechung im STOP selbst wird nur das
Rücksetzen einmal nachgeholt, der Abbruch bleibt bestehen. Das sind
Prüfungen im privaten Prozess, keine elektrische Rückmeldung.

Nach dem Bau von Sender und Scanbibliothek:

```sh
python3 -B -m unittest tests.projects.test_graph_transfer tests.projects.test_profile_transfer
taskset -c 3 python3 -B -m benchmarks.bench_profile_transfer --grafik
```

Wie beim V2-Vergleich: vollständige Übernahme in STOP über Datei bzw.
Rust-Kanal einschließlich aller Grafik- und ST-Scans mit Datenübergabe
bei Angebot und Bestätigung. CPU 3, Linux x86-64, Python 3.14.10,
rustc 1.100.1, Median aus sechs Blöcken je Weg (ABBA dreimal).
Je Block acht Übernahmen für die Beispiele bzw. eine für die großen
Fälle. KOP groß: 1 024 Kontakte, FUP groß: 64 Blöcke mit 15 Ausgängen,
je 256 Eingangsbilder pro Prüfung. „Auto“ wählte bei den Beispielen
zweimal Python, bei den großen Fällen zweimal Rust.

| Revision | Datei Python ms | Kanal Python ms | Datei Auto ms | Kanal Auto ms |
|---|---:|---:|---:|---:|
| KOP Beispiel | 2,578 | 4,841 | 3,113 | 5,045 |
| KOP groß | 244,386 | 245,719 | 76,085 | 79,953 |
| FUP Beispiel | 2,694 | 4,770 | 2,847 | 4,960 |
| FUP groß | 130,676 | 128,664 | 45,168 | 49,028 |

Der Kanal war bis auf einen Messfall langsamer als die direkte Datei.
Der Unterschied bei den großen Plänen zwischen Python und Auto kommt
von den Prüfkernen, nicht vom Sender. Bei den kleinen Beispielen war
die zusätzliche Kernwahl langsamer.

Separater Vergleich der **direkten Dateiübernahme** vor und nach den
zusätzlichen Abbild- und STOP-Prüfungen. Gleiche Quelldaten, CPU, Blockgrößen
und Messgrenzen. Vorgänger mit `runtime.py`, `dp_profile.py`,
`profile_console.py` und `profile_map.py` aus `33d0221` in einer Kopie
von `f56090c` (damals alle im Hauptverzeichnis). Revisionsbytes,
Berichte und Exportprüfsummen waren identisch.

| Revision | Python vorher → jetzt ms | Auto vorher → jetzt ms |
|---|---:|---:|
| KOP Beispiel | 2,316 → 2,797 | 2,424 → 2,798 |
| KOP groß | 248,683 → 256,969 | 73,484 → 79,628 |
| FUP Beispiel | 2,336 → 2,564 | 2,343 → 2,609 |
| FUP groß | 135,550 → 124,458 | 39,375 → 45,714 |

Die stärkere Prüfung kostete in den meisten Fällen Zeit. Aus einzelnen
Abweichungen folgt keine garantierte Beschleunigung. Kein Pi-, Bus-
oder Echtzeitnachweis.

## Scanfolge der privaten Paketprüfung

Die [STOP-Konsole](PROFIBUS.md#scanprüfung-vor-der-ram-übernahme) prüft
die Übernahme im gemeinsamen Host, nicht die Zahl der Aufrufe einer
Rust-Funktion. Ein Ergebnis der FFI ist noch keine Übernahme. Auch die
Prüfmuster bei der Kernwahl in STOP sind keine Scans. Der vorhandene
RUN-Zähler und ein internes Merkmal für mindestens einen tatsächlich
übernommenen STOP-Scan unterscheiden diese Fälle. Das Merkmal bleibt
während der Lebensdauer des Kerns gesetzt. Nur die explizite Prüfung
mit `confirms_words(scans=…)` verlangt einen Kern ohne STOP-Scan.
Der reguläre Simulator darf weiter in STOP takten und bewusst neu
gestartet werden. Keine neue ABI, kein zusätzliches Feld im API-Status.

Der KOP-/FUP-Vergleich kann beide Rust-Kerne nutzen. Das separate
Nullbild für V2, KOP und FUP bleibt eine Python-Referenz. Für manuelle
Zielproben gilt weiter die optionale Rust-Kernwahl. Vergleich gegen
`6b1fa90`: 30 Übernahmen mit anschließender RAM-Auswahl, direkte Ordner
und Einzelrevisionen, V2 und je zwei KOP-/FUP-Größen, Python, automatische
und erzwungene Kernwahl. Dateien, Berichte und Prüfwerte stimmten jeweils
mit dem Vorgänger überein.

Zusätzlich vollständige `Runtime.scan()`-Aufrufe samt Datenübergabe,
lokal x86-64, CPU 3, Python 3.14.10, rustc 1.100.1, dieselbe Bibliothek.
`Runtime((5, 6))` mit `S5.Q15 := S6.I15; S6.Q0 := S5.I0;`, zunächst STOP,
dann RUN. Eingaben `{5: i, 6: 65535-i}` für `i` von 0 bis 65535 in
257er-Schritten, fortlaufende künstliche Nanosekunden je Modus. Nach
256 Kontrollbildern Median aus sieben Blöcken zu 32 × 256 Aufrufen.
Vorgänger zuerst, dann neue Fassung.

| Modus | Python vorher → jetzt µs | Rust erzwungen vorher → jetzt µs |
|---|---:|---:|
| STOP | 1,708 → 1,739 | 1,677 → 1,755 |
| RUN | 2,554 → 2,579 | 4,511 → 4,710 |

Alle vier Messwerte lagen höher; kleine Unterschiede können Messstreuung
sein. Im STOP läuft auch bei gebundenem Rust-Kern keine ST-Berechnung.
Für dieses kleine Programm ist erzwungenes Rust in RUN langsamer.
Keine Aussage über Pi, PROFIBUS oder Echtzeit.

## Revisionsbeleg des Mischprofildienstes

Der [Revisionsbeleg](PROFIBUS.md#dienstlauf-an-eine-paketrevision-binden)
ändert die Scan- und Transportpfade nicht. `sentinel/projects/revision_run.py`
verwendet außerhalb des Zyklus den vorhandenen Python-Revisionsleser und
`hashlib`. Damit gelten dieselben Dateigrenzen, Sprachen und Exportprüfungen
wie bei der RAM-Übernahme. Eine zusätzliche Rust-ABI nur für das Verknüpfen
zweier Textzeilen würde die Prüfregeln aufteilen. `--rust-scan` im Dienst
bleibt unabhängig davon wählbar. Die Offline-Prüfung mit
`profile_replay.py --revision` rechnet das Ziel mit dem Python-Referenzkern
nach, auch nach einem nativ ausgeführten Prüflauf. Kein neuer Rust-Kern
und keine Aussage über eine Beschleunigung.

Der [lokale Vergleich im Engineering](PROFIBUS.md#revisionslauf-im-engineering-anzeigen)
nutzt JavaScript für Dateiauswahl, Textfeld und Diagramm sowie WebCrypto
für SHA-256. Revision und Verlauf bleiben im Browser. Kein weiterer
Interpreter oder Rust/Wasm-Kern: Die Anzeige prüft die Zusammengehörigkeit
der Daten und führt keinen SPS-Zyklus aus.

Bei zwei Runden mit drei synthetischen Stationen blieben es 18
Data-Exchange-Nullanforderungen, beim kontrollierten STOP im Test 15
ohne Abschlussbeleg. Keine Messung am Pi oder am realen Bus.

## Grafische Signalprobe aus dem RAM

Bei [kop-probe und fup-probe](PROFIBUS.md#kop-und-fup-symbolisch-im-ram-prüfen)
prüft die STOP-Konsole vor und nach der Rechnung die Referenzen auf die
bei Übernahme bestätigten unveränderlichen Paketbestandteile, einschließlich
Revision, Bericht und Kernwahl. Der Befehlsleser arbeitet seriell. Das ist
keine Absicherung gegen fremden Code im selben Prozess. Der Befehl liefert
nur Text. Der getrennte Aufruf von `select()` vor dem Startdialog bleibt
bei der vollständigen Maskenprüfung.

`profile_map.probe_package` übersetzt die RAM-Quellen neu und vergleicht
Exportprüfung, Zielbytes und kompilierten Plan mit dem tatsächlichen
RAM-Ziel. Die Python-Bittabellen aus dem geprüften Kontakt- bzw. Blockplan
bleiben unabhängig von ST und den beiden Scankernen. So können zwei
übereinstimmende, aber falsche Ergebnisse nicht allein den Vergleich
bestehen. Kein zweiter Parser und keine neue ABI. Bei nativer Wahl laufen
Grafik und ST-Ziel über `sentinel_flow_scan_v1` und `sentinel_dp_scan_v1`.
Bei einem Ausführungsfehler keine Wiederholung mit Python.

Die Einzelprobe verwendet je Kern **einen** vollständigen `Runtime.scan()`,
prüft übernommene E/A, Zähler und künstlichen Zeitpunkt 0, anschließend
STOP mit unverändertem Eingang und Q=0. Auch bei zwölf Eingängen kein
erneuter Lauf über 4096 Bilder. In den nativ erzwungenen Beispielen wurden
vor dem ersten RUN zusätzlich zwei zustandslose Zielaufrufe beim Binden
gezählt (Nullbild und DP-Prüfmuster), keine weiteren RUN-Scans.

```sh
taskset -c 3 python3 -B -m benchmarks.bench_profile_transfer --signalprobe
```

Linux x86-64, Python 3.14.10, Rust 1.100.1, optimierte lokale Bibliothek
(`-O -C codegen-units=1`). Dieselbe Revision je Zeile, aktive Quelleingänge
`@S5.I0 @S5.I1`. Median der Blockmittel aus allen sechs Reihenfolgen,
32 Befehle pro Beispielblock bzw. vier pro großem Block. Zeit für
`_command()` in µs einschließlich RAM-Abgleich, Übersetzung, Tabellen,
Kernbindung, Datenübergabe, beider Scans, STOP und Berichtserzeugung.
Ohne vorangehende Übernahme, Bibliotheksladen oder Terminalausgabe.
Die Signalprüfsummen mussten zwischen allen Varianten übereinstimmen.

| Paket | Python | Automatik | Rust erzwungen |
| --- | ---: | ---: | ---: |
| KOP Beispiel | 440,95 | 468,61 | 540,07 |
| KOP 16 Netzwerke mit je 64 Kontakten | 11954,80 | 13716,43 | 13346,35 |
| FUP Beispiel | 542,99 | 562,71 | 635,60 |
| FUP 64 Blöcke, 15 Ausgänge | 6256,22 | 6798,33 | 6767,97 |

Die Automatik wählte für die Beispiele zweimal Python, für die großen
Pakete zweimal Rust. Beide Varianten mit Rust-Backend waren hier langsamer
als reines Python. Die Bindung fällt für jedes Einzelbild neu an. Keine
Aussage zur zyklischen Ausführung, zum Pi, zum Bus oder zur Echtzeit.

## V2-Signalprobe aus dem RAM

Für [v2-probe](PROFIBUS.md#symbolische-signalprobe-im-ram) prüft
`sentinel/projects/profile_console.py` den installierten Stand einschließlich
seiner ursprünglichen Paketbytes. `profile_map.probe_package` übersetzt die
Quelle unabhängig neu und kompiliert das tatsächliche Ziel aus den
übernommenen Profilbytes. `dp_profile.ProfileScan` vergleicht Plan und
Anweisungen bereits vor der optionalen nativen Bindung. Die HTTP-Probe
und die Konsole verwenden dieselbe Bildprüfung und STOP-Freigabe.

Die V2-Quelle bleibt eine unabhängige Python-Referenz. Nur für das RAM-Ziel
gilt die mit dem Paket übernommene Kernwahl (`--rust-scan`). Bei hinreichend
großen Plänen verarbeitet die aktuelle Bibliothek die Eingangsbytes und
BOOL-Anweisungen mit `sentinel_dp_scan_v1`. Nullbild und DP-Prüfmuster bei
der Bindung sind keine übernommenen RUN-Scans. Ein nativer Ausführungsfehler
führt nicht zu einer Wiederholung in Python. Dialog, Validierung und
Prüfsumme bleiben beim vorhandenen Python-Paketprüfer: keine zweite
Implementierung der Projektregeln und keine neue ABI.

**Kosten eines vollständigen Befehls**, nicht eines laufenden SPS-Zyklus.
Linux x86-64, CPU 3, Python 3.14.10, rustc 1.100.1, `-O -C codegen-units=1`.
Median in µs inklusive RAM-Abgleich, Neuübersetzung, Bindung, Scans mit
Datenübergabe, STOP, Prüfsumme und Textaufbereitung, ohne Terminal-I/O:

| V2-Paket | Python | Automatik | Rust erzwungen (nur Test) |
| --- | ---: | ---: | ---: |
| Start → Lampe | 374,68 | 382,33 (Python) | 421,29 |
| 32 Signalpaare | 1828,53 | 1885,15 (Rust) | 1891,37 |

Reproduktion: `tests.projects.test_profile_package.PackageTests.setUp()`
für den Beispielordner, danach für den zweiten Fall `export_words(folder)`
aus demselben Modul. Je Variante vorab in eine eigene `ProfileStation`
übernehmen, mit `rust_backend=None`, `RustScan()` bzw. `RustScan(force=True)`.
Je Block 32 vorbereitete Zeilen an `_command(station, zeile, backend)`:
für i=0…31 abwechselnd `-` und `Start`, im zweiten Fall die gesetzten Bits
von `(i * 0x9e3779b9) & 0xffffffff` aufsteigend als `SignalI0` bis
`SignalI31` oder `-`. Ein Aufwärmblock je Variante, dann alle sechs
Reihenfolgen mit einem Block je Variante. Blockzeit per `perf_counter_ns`
durch 32 teilen, Berichte außerhalb der Messung bei gleicher Test-ID bis
auf die Kernbezeichnung vergleichen. Die native Einzelprobe war hier
langsamer. Kein Vergleich mit einer früheren Implementierung dieses neuen
Befehls, kein Nachweis für Pi, PROFIBUS oder Echtzeit.

## Private Prüfkerne der Engineering-API

Die [drei Mischprofilprüfungen](PROFIBUS.md#wann-ist-eine-vorschau-bestätigt)
verwenden weiterhin die Python-Referenz, unabhängig von der Kernwahl des
laufenden Simulators. Die HTTP-Anfrage kann keine Bibliothek auswählen.
`Runtime.confirms_words` prüft auf Wunsch auch die Anzahl übernommener
RUN-Scans. Diese Zahl bleibt beim STOP erhalten. `dp_profile.private_preview`
prüft den Abschluss anhand der tatsächlich in Python gehaltenen Wörter
und der STOP-Generation. Eine zusätzliche Rust-Funktion könnte weder diese
Python-Objekte noch den späteren Moduswechsel im Host bestätigen.
Die HTTP-Prüfung benötigt keine eigene native Schnittstelle.

Aufwand der zusätzlichen Prüfung, lokal Linux x86-64, CPU 3, Python 3.14.10.
Verglichen wurden die unveränderten Module aus `f56090c` und die neue
Fassung mit denselben vorbereiteten HTTP-Anfragen. Pro Messung:
`tests.services.test_engineering.MemoryHandler` mit frischem `GuardedServer` aus
`tests.services.test_runner_preview_service`, einschließlich JSON, Kompilierung, aller
Scans mit Datenübergabe, STOP, Auslesen und Vergleich des Antwortkörpers.
16 Aufwärmanfragen vor je 128 gemessenen Anfragen pro Route, ABBA dreimal,
Median von sechs Blockmitteln je Fassung. Beispielprofil
`mischprofil.shadow.json` mit `S5:0000 S6:0100 S7:01000080`; Vorschau
und Probe mit `symbolik.json` und `mischprofil.kanaele.json`, bei der Probe
`Start` aktiv. Alle Dateien aus `examples/`.

| Speicher-HTTP | vorher → jetzt µs je Anfrage |
|---|---:|
| Profilprüfung | 158,77 → 198,00 |
| V2-Vorschau | 259,90 → 284,18 |
| Signalprobe | 278,92 → 326,09 |

Alle drei Prüfungen waren langsamer. Das ist keine Messung der Zykluszeit
oder des Netzwerks und kein Pi-, Bus- oder Echtzeitnachweis.

## Grafische Quellen mit dem RAM-Ziel vergleichen

Bei [`kop-vergleichen` und `fup-vergleichen`](PROFIBUS.md#kop-und-fup-mit-dem-ram-ziel-vergleichen)
nutzt die STOP-Konsole dieselben Prüfkerne und bei `--rust-scan` dieselben
Auswahlschwellen wie `profile_map.py`. Ein nativer Fehler bricht den
Vergleich ohne Python-Wiederholung ab. Die Prüfung der ID, das Lesen
der beiden Dateien und der Vergleich mit dem aus den übernommenen Bytes
rekonstruierten Ziel bleiben bei der Python-Konsole. Sie arbeiten einmal
je Befehl, nicht im Scanpfad. Eine weitere ABI mit eigener RAM-Kopie
würde einen zweiten abzugleichenden Stand einführen. Die folgenden
Scanmessungen enthalten weder Ordnerzugriffe noch Terminalausgabe.

Die [Kopierzeile für das Engineering](PROFIBUS.md#grafikziel-im-engineering-vergleichen)
entsteht mit den vorhandenen SHA-256-Funktionen der Konsole. Im Browser
vergleicht JavaScript die Zeile lokal über WebCrypto und verwirft veraltete
Antworten bei Datei-, Plan- oder Eingabewechsel. Keine zyklische Aufgabe,
kein zweiter Übersetzer oder weiterer Rust-Aufruf.

Die [Grafikpakete](PROFIBUS.md#grafikpaket-in-der-stop-konsole)
verwenden bei Vorschlag, Übernahme und RAM-Nachprüfung dieselbe Wahl
der Prüfkerne. `sentinel/projects/profile_console.py` hält die drei unveränderlichen
Dateiinhalte zusammen mit Sprache, Bericht und Exportprüfsumme.
Die Kernwahl kommt aus dem Konsolenprozess, nie aus dem Paket. Die
Prüfung vor einer Probe oder der Auswahl für einen getrennten Startdialog
läuft vollständig vor dem Busbetrieb. Ordnerzugriff, Einmalcode und
Austausch des einzigen RAM-Standes bleiben bei der Python-Konsole;
sie sind keine zyklischen Aufgaben. Kein zusätzliches natives Dateiformat
und keine Änderung von `Runtime.scan()`.

Für den [Grafikpaketvergleich](PROFIBUS.md#grafikpaket-im-engineering-vergleichen)
bildet die STOP-Konsole nach derselben RAM-Prüfung die Prüfsummen der
drei Dateien. JavaScript vergleicht sie im Browser per WebCrypto, beim
gewählten ST-Export direkt über die Dateibytes. Die Dateiauswahl und
der einmalige Vergleich nutzen die Browser-APIs außerhalb des Scanpfads.
Dafür ist keine weitere Rust-Schnittstelle nötig. Der Browser übersetzt
das Projekt nicht.

Die [Archivprüfung](PROJEKTVERSIONEN.md#kop--und-fup-pakete-gemeinsam-sichern)
verwendet `profile_map.graph_export_bytes` und den gemeinsamen statischen
Übersetzer für KOP und FUP in STOP. Sie prüft Projektbindung, Kanalplan
und kompiliertes ST-Ziel, führt aber keinen Scan aus. Der vorhandene
Python-Dateipfad prüft und veröffentlicht die drei Dateien wie beim
V2-Paket. Eine zusätzliche Rust-ABI würde Parser und Dateiregeln
duplizieren, ohne zyklische Arbeit zu verlagern. Die optionale native
Signalbildprüfung gibt es bei der Konsolenübernahme und beim
[direkten Grafikpaketexport](PROFIBUS.md#grafikrevision-aus-projekt-und-kanaldatei-erzeugen).
`profile_map.py --paket-export` nutzt mit `--rust-scan` dieselben
KOP-/FUP- und ST-Kerne wie die Vorschau. Die unabhängigen Solltabellen,
das Verpacken der Originaltexte und der letzte Dateiabgleich bleiben in
Python. `project_versions.py` verwendet denselben Container-Schreiber
für Archiv und Einzelrevision. Der Archivbefehl selbst führt keine Scans
aus. Keine Veränderung an `Runtime.scan()` oder neue Geschwindigkeitsaussage.

Der [Paketdownload im Engineering](PROFIBUS.md#v2-paket-im-engineering-herunterladen)
verpackt drei bereits vorgeprüfte UTF-8-Texte mit festen Dateinamen.
Dafür nutzt `web/profile-map.js` die vorhandenen Browser-APIs für
JSON, WebCrypto und Datei-Download. Kein zweiter ST-Übersetzer im
Browser, keine neue native Schnittstelle und kein Aufwand im Scan.
Die STOP-Konsole vertraut dem Download nicht als Prüfnachweis.

Die [einzelne V2-Revision](PROFIBUS.md#eine-v2-paketrevision-direkt-in-stop-übernehmen)
nutzt denselben Python-Containerprüfer `project_versions._decode_revision`
wie das Archiv und dieselbe V2-Vorschau wie die Ordnerübernahme.
Dateilesung, SHA-256, Neuübersetzung, Nullbild und Einmalcode gehören zur
STOP-Konsole, nicht in den zyklischen Pfad. Eine zweite Rust-ABI würde
die Containerprüfung duplizieren. Für die spätere Probe und den separat
bestätigten Nullversuch bleibt `--rust-scan` unabhängig davon verfügbar.
`tests.projects.test_profile_revision.RevisionService` prüft auch den nativen Kern und
die native Eingangsdekodierung am Speicherbus. Keine Änderung der Scanzeit
behauptet.

Auch bei einer [einzelnen Grafikrevision](PROFIBUS.md#eine-grafikrevision-direkt-in-stop-übernehmen)
prüft Python den Container mit dem ausdrücklich gewählten Archivschema.
Die Konsole nutzt danach denselben vollständigen Signalbildvergleich wie
beim Paketordner. Die Wahl von `--rust-scan` bleibt beim Angebot, bei der
Bestätigung und für die Prüfung der RAM-Kopie erhalten. Die bestehenden
Rust-Kerne übernehmen bei geeigneter Größe Grafik und ST, die unabhängige
Solltabelle bleibt in Python. Kein neues Dateiformat und keine weitere ABI.
`tests.projects.test_graph_revision` prüft unter anderem den letzten Maskenvergleich und
einen nativen Fehler ohne Wiederholung mit Python.

## FUP und Mischprofil vergleichen

Die grafische Zuordnung nutzt in JavaScript den V4-Leser und die Pinprüfung
des Editors, DOM, Datei-API und WebCrypto. Die Anzeige verfolgt Leitungen
mit einer Besuchsmenge je IN-Block, ohne Verzweigungen in Ausdrücke zu
kopieren. Sie führt keine Scans aus. Ein zusätzlicher Browserkern in Rust
würde die Dateiprüfung duplizieren und den Scanpfad nicht verkürzen.

Bei der [V4-Prüfung](PROFIBUS.md#funktionsplan-als-mischprofil-prüfen)
bleiben Parser, Bytebindung und begrenzte Übersetzung in Python. Vor der
Übersetzung prüft `_check_fup_plan` Blöcke, Pinverbindungen, Reihenfolge
der Abhängigkeiten und aufgelöste Operanden gegen das Originalprojekt.
Die unabhängige Python-Referenz in `_compare_fup` berechnet die erwarteten
OUT-Werte spaltenweise direkt über diesen Blockplan, nicht über die
vervielfachten ST-Ausdrücke oder den gemeinsamen Rust-BOOL-Auswerter.
Eine absichtlich in beiden nativen Pfaden von OR zu XOR geänderte
Codierung fällt damit auf. Dateiinterpretation und Kanalwahl sind keine
unabhängige Prüfung der Verdrahtung.

Für die Scans dienen die vorhandenen Rust-Kerne für FUP-Stromfluss und
DP-Eingangsbytes. Keine neue ABI, keine Änderung der Schwellen. Nach
[dem Bau](#bauen-und-prüfen) in einer separaten Arbeitskopie:

```sh
python3 -B profile_map.py --fup --rust-scan examples/funktionsplan.json examples/funktionsplan.kanaele.json
python3 -B -m unittest tests.projects.test_fup_profile tests.profibus.test_dp_profile tests.projects.test_kop_profile
taskset -c 3 python3 -B -m benchmarks.bench_kop_profile --fup
```

Lokaler Median auf x86-64, Python 3.14.10, rustc 1.100.1, optimiert mit
`-C codegen-units=1`, ein Speicherbereich für malloc (`MALLOC_ARENA_MAX=1`).
Sechs rotierende, auch umgekehrte Blöcke. Identische Eingänge und Zeitwerte,
alle Ergebnisse vorab verglichen. Mindestens 512 ganze Aufrufe je Scanblock.
Quelle: `Runtime.scan()` mit Eingangsübergabe und Ausgaberückgabe. Ziel:
`ProfileScan.evaluate()` einschließlich Bytes, Scan und Wortabbildern.
Vorschau: vollständiger Aufruf von `preview_fup` ab Originalbytes mit
Übersetzung, Bindung, allen Masken, STOP und Bericht, ohne Dateizugriff,
Laden der Bibliothek oder Terminalausgabe. Pro Block mindestens eine
Vorschau und insgesamt mindestens 512 Masken je Variante.

Je Zelle **Python / Automatik / Rust erzwungen**. Die Automatik verwendet
in den ersten beiden Fällen Python, bei 256 Schritten nur im Ziel Rust
und bei 64 Blöcken auf beiden Seiten Rust.

| FUP / Bilder | Quelle µs | Ziel µs | Vorschau ms |
|---|---|---|---|
| Beispiel / 8 | 2,582 / 2,526 / 3,937 | 5,900 / 5,987 / 6,678 | 0,637 / 0,674 / 0,706 |
| 12 Eingänge / 4096 | 3,812 / 3,813 / 4,247 | 7,995 / 8,065 / 6,753 | 94,020 / 94,380 / 100,507 |
| 256 ST-Schritte / 2 | 2,845 / 2,836 / 4,054 | 37,355 / 7,500 / 7,352 | 1,541 / 1,654 / 1,667 |
| 64 Blöcke, 15 OUT / 256 | 7,386 / 4,779 / 4,716 | 160,152 / 10,491 / 10,444 | 52,878 / 14,439 / 14,379 |

Beim kleinen Beispiel kostet die native Übergabe mehr als die Rechnung
spart. Auch ein schnellerer Zielscan verkürzt bei nur zwei Masken die
gesamte Vorschau nicht. Nur der letzte Fall zeigt hier einen deutlichen
Vorteil für die vollständige Vorschau.

### Kosten der zusätzlichen Sollwortprüfung

`ProfileScan.evaluate()` prüft jetzt **vor** dem Ausblenden reiner
Eingangsstationen das gesamte Ergebnis, auch bei Python-Auswertung.
Jede geplante Station benötigt genau ein ganzzahliges Sollwort, bei
reinen Eingängen zwingend null. Ungültige Ergebnisse beenden den Lauf
mit STOP. Diese Prüfung an der gemeinsamen Rückgabegrenze bleibt in
Python, damit sie auch ohne native Bibliothek und nach der Rückgabe
aus Rust greift. Die folgenden Werte ergänzen frühere Messungen.

Vergleich mit `dp_profile.py` aus `2c71e57`, sonst derselbe Stand und
dieselbe Bibliothek. Für die vier Fälle von `benchmarks.bench_rust_dp.scenario`
je 256 Bilder vorab abgeglichen. Reihenfolge Python alt/neu, erzwungenes
Rust alt/neu, pro Block um eine Position rotieren, ab Block fünf umkehren.
Acht Blöcke à 2048 vollständige `evaluate(..., with_inputs=True)` je
Variante auf CPU 3, Bild `i % 256`, Zeit `now_ns=i`, beginnend bei 256.
Median in µs. Die zusätzliche Prüfung kostet in allen vier Fällen Zeit.

| Stationen / Zuweisungen | Python alt → neu | Rust mit DP-Dekodierung alt → neu |
|---|---|---|
| 3 / 1 | 4,467 → 5,209 | 6,756 → 7,338 |
| 3 / 32 | 12,193 → 13,239 | 6,963 → 7,692 |
| 16 / 128 | 40,079 → 41,819 | 13,862 → 15,779 |
| 32 / 256 | 74,253 → 77,838 | 21,233 → 25,073 |

Kein Busverkehr, keine Messung auf dem Pi und kein Echtzeitnachweis.

## KOP-Stromfluss als JSON

Nach dem lokalen Bau ist `python3 server.py --rust-kop-flow` die optionale
Startform für den Simulator **mit HTTP-Listener**. Wie bisher einen eigenen
Simulator ohne Anschluss an Geräte verwenden. Im Engineering einen
Kontaktplan mit mindestens 128 Kontakten übernehmen, RUN starten und
[den Stromfluss beobachten](STROMFLUSS.md). Kein weiterer Schalter im
Browser. Für einen nativen Scan zusätzlich `--rust-scan` wählen. Der Encoder
ist standardmäßig aus und benötigt kein natives Scanprogramm. Er gilt nur
für eine gültige KOP-Probe im Engineering-GET, nicht für POST, STOP, ST,
FUP, SFC, den getrennten HMI-Dienst oder den Prüfstand. Das kleine
`examples/kontaktplan.json` bleibt beim Python-Encoder.

Der neue Einstiegspunkt `sentinel_kop_json_v1` ist **nur bei ausdrücklicher
Auswahl** Pflicht. Fehlt er, bricht der Simulator vor dem Listenerstart ab.
Auch hier gilt: Nur selbst gebaute, vertrauenswürdige Bibliothek am festen
Pfad `libsentinel_scan.so` im Hauptverzeichnis verwenden. Der Lader in
`sentinel/native/rust_scan.py` prüft weder Herkunft noch
Dateibesitzer oder Symlinkziele. Bibliothek und Verzeichnis vor fremden
Schreibzugriffen schützen. Die Antwortprüfung ersetzt dieses Vertrauen nicht.

- `runtime.py` liefert aus der bereits aufgenommenen Probe den zugehörigen
  Plan und die unveränderten Kontaktwerte. `sentinel/native/rust_kop_flow.py` übergibt zwei
  private Bytefolgen: die Anzahlen der Netzwerke, Abschnitte, Zweige und
  Kontakte in Planreihenfolge (maximal 1297 Bytes) sowie pro Kontakt Rohwert
  und Durchgang, pro Abschnitt den Sammelpunkt (maximal 2304 Bytes, 0/1).
  Die verschachtelte Python-Probe wird dafür abgeflacht. Die flache
  Rust-Probe hat schon die richtige Reihenfolge.
- `rust/kop_codec.rs` prüft die Grenzen (16 Netzwerke, je 16 Abschnitte,
  acht Zweige, acht Kontakte je Zweig und höchstens 64 pro Netzwerk)
  sowie beide Längen und die BOOL-Kodierung. Keine Adressen, Operanden,
  neuen Eingangswerte oder E/A-Zugriffe. Der letzte Sammelpunkt ist die
  Spule. Nur die Liste `observation.rungs` entsteht in Rust, in einem
  getrennten 64-KiB-Puffer. Rückgabe: positive Bytezahl, −1 bei
  Pufferfehler, −2 bei ungültigem Bild. Keine Teilausgabe bei Fehlern.
- Bei neuer Struktur vergleicht der Adapter die Liste einmal bytegenau
  mit der Python-Referenz. Er behält genau eine Struktur mit auf
  `false` vereinheitlichten BOOL-Werten, keine Messwerte. Für Folgeproben
  prüft er damit das komplette JSON-Gerüst einschließlich der BOOL-Syntax,
  nicht jeden Wert ein zweites Mal. Der Browser prüft die Durchgänge und
  Sollausgänge weiterhin selbst. Kein stiller zweiter Versuch bei Fehlern:
  HTTP 503 ohne Prozesswerte. Nach der gesamten Aufbereitung gilt dieselbe
  [Schlussprüfung vor dem Versand](STROMFLUSS.md#statusaufnahme-und-stop).
  Sie kann einen bereits gestarteten Versand nicht zurücknehmen.

### Kosten der KOP-Ausgabe

Offline nach dem Bau, ohne Listener:

    python3 -B -m unittest -v tests.native.test_rust_kop_flow tests.monitoring.test_state_poll tests.native.test_rust_flow
    taskset -c 3 python3 -B -m benchmarks.bench_rust_kop_flow

Lokales Beispiel x86-64, µs pro **vollständigem Statuszweig** inklusive
Aufnahme, Graph, Übergabe, JSON und Schlussprüfung, ohne HTTP-Transport,
Alarm-/Rezeptoption, Browser oder Scanzeit. Der Scan ist jeweils schon
übernommen. Innerhalb einer Zeile dasselbe eingefrorene Abbild und
bytegleiche Antworten. Median aus sechs wechselnden Blockreihenfolgen,
je 1024 Aufrufe bei 1/8 Kontakten, sonst 128. Für „neue Form“ wird
vor jeder Abfrage das Vergleichsmuster verworfen. Unter 128 Kontakten
ist die Rust-Ausgabe nur für die Messung erzwungen. Die Scanquelle Rust
ist ebenfalls für den Vergleich erzwungen.

| Kontakte / Stationen | Scanquelle | Python | Rust neue Form | Rust gleiche Form |
|---|---|---:|---:|---:|
| 1 / 1 | Python | 10,02 | 22,60 | 19,73 |
| 1 / 1 | Rust | 10,12 | 22,42 | 18,38 |
| 8 / 1 | Python | 13,26 | 28,84 | 23,06 |
| 8 / 1 | Rust | 13,59 | 27,53 | 21,25 |
| 64 / 1 | Python | 44,31 | 69,33 | 47,93 |
| 64 / 1 | Rust | 45,94 | 65,33 | 43,61 |
| 128 / 1 | Python | 78,67 | 115,71 | 76,61 |
| 128 / 1 | Rust | 81,70 | 108,24 | 69,79 |
| 256 / 1 | Python | 146,60 | 199,68 | 128,65 |
| 256 / 1 | Rust | 152,93 | 187,78 | 112,02 |
| 1024 / 1 | Python | 633,21 | 786,80 | 446,47 |
| 1024 / 1 | Rust | 676,62 | 775,22 | 392,44 |
| 1024 / 125 | Python | 686,55 | 862,61 | 493,75 |
| 1024 / 125 | Rust | 712,22 | 808,27 | 435,21 |
| 1024 / 125, parallel | Python | 1060,13 | 1285,21 | 815,02 |
| 1024 / 125, parallel | Rust | 1105,21 | 1243,00 | 712,85 |

Die Erstprüfung war in allen Fällen langsamer. Die Schwelle zielt auf
wiederholte Abfragen desselben Plans: Bei 64 Kontakten war nur die flache
Probe knapp im Vorteil, bei 128 beide Formen. „Parallel“ bedeutet hier
vier parallele Einzelkontakte in jedem der 256 Abschnitte, keine parallelen
Threads. Keine Aussage zu Pi, Bus, Reaktionszeit oder Echtzeit.

## Signalaufzeichnung als JSON

`--rust-trace` wählt nur den Encoder für die [V1-Zeitreihe](AUFZEICHNUNG.md#lese-api)
des Simulators. Die Option erfordert `sentinel_trace_json_v1` vor dem
Listenerstart. Ohne sie wird dieses Symbol nicht benötigt. Der Ring
und seine Buchungsprüfung bleiben bei der Runtime in Python: Es gibt
weder einen zweiten Recorder noch einen nativen Schreibvorgang pro Tick.

`sentinel/monitoring/trace_store.py` hält unter dem Simulator-Lock die unveränderlichen
Einträge fest. Erst danach packt `sentinel/native/rust_trace.py` genau eine Station:
32 ASCII-Bytes Projekt-ID, Adresse und Warnflag (je 1 Byte), Zahl der
verworfenen Ticks (u64), danach bis zu 512 Zeilen zu 29 Bytes. Zahlen
im Little-Endian-Format: Sequenz, µs und STOP-Generation (je u64),
IW und QW (je u16), dann Modus (0 Lücke, 1 RUN, 2 STOP). In Lücken
sind Zeit und Wörter intern nullgesetzt, im JSON stehen drei `null`.
`rust/trace_codec.rs` prüft u. a. Grenzen, Reihenfolge, Zeitbezug und
Generationswechsel und schreibt direkt in einen privaten 96-KiB-Puffer.
Python prüft Rückgabelänge, Hülle und Objektzahl, nicht erneut jede Zahl.
Das ist keine Absicherung gegen eine manipulierte Bibliothek.

### Lokaler Vergleich der Aufbereitung

Nach dem oben beschriebenen Neubau mit `-O -C codegen-units=1`:

    python3 -B -m unittest tests.monitoring.test_trace tests.native.test_rust_trace
    taskset -c 3 python3 -B -m benchmarks.bench_rust_trace

Lokale µs, Linux x86-64, Python 3.14.10 und rustc 1.100.1. Die Referenz
verwendet den Snapshot aus `9e1f504` mit den damaligen Dictionaries.
Identische Zeitreihe, Station 125 und Projekt-ID, vorab bytegleich geprüft.
Median der Mittelwerte aus zehn rotierenden, danach umgekehrten Blöcken.
Lock-Pfad: 2048 Aufrufe je Block vom Sperren bis zur Rückkehr mit der
Momentaufnahme, ohne deren Freigabe. Gesamt: einschließlich Lock-Pfad,
Stationsauswahl, JSON-Bytes und ggf. FFI-Übergabe, 2048 Aufrufe bis
16 Ticks, sonst 256. Bei 520 Ticks bleiben 512 Zeilen (52 067 Bytes).

| Stationen | Ticks | Lock alt | Lock neu | Gesamt alt | Python neu | Rust neu |
|---:|---:|---:|---:|---:|---:|---:|
| 1 | 0 | 0,33 | 0,59 | 2,46 | 3,05 | 4,24 |
| 1 | 1 | 0,50 | 0,70 | 3,31 | 4,04 | 4,73 |
| 1 | 16 | 2,95 | 0,80 | 13,99 | 15,03 | 9,12 |
| 1 | 520 | 86,34 | 2,68 | 324,83 | 328,30 | 129,59 |
| 16 | 520 | 86,07 | 2,67 | 321,34 | 324,51 | 129,50 |
| 125 | 520 | 88,94 | 3,03 | 323,22 | 327,03 | 137,57 |

Die kürzere Sperre bei vollem Ring entsteht durch die Trennung von
Momentaufnahme und Aufbereitung, **nicht** durch Rust. Python allein
ist insgesamt etwas langsamer als vorher. Rust spart bei langen Reihen
Zeit, kostet aber bei leerem Ring und einem Eintrag mehr.

Separater Belastungsfall mit 125 Stationen: Die erste Stationsauswahl
wird absichtlich 20 ms angehalten. Ein zweiter Thread fordert dann STOP
an. Vom Sperrversuch bis zur Rückkehr aus `Runtime.set_mode("STOP")`
(Median aus neun Versuchen, anschließend alle QW null geprüft):
vorher 20 964,89 µs, neuer Python-Pfad 4,12 µs, mit Rust 6,66 µs.
Das ist ein künstlicher Blockierfall, **keine normale STOP-Latenz**.
Keine Messung von HTTP, Scans, Pi oder Bus; andere Lock-Nutzer, GIL und
Betriebssystem können STOP weiterhin verzögern.

## Startprüfung im Mischprofil

Die [Startprüfung](PROFIBUS.md#startzustand-des-mischprofilkerns) gilt
auch für native Scans. Der Python-Adapter kontrolliert den gehaltenen
Kernzustand, die Zuordnung zum Link und den Abbruch vor dem Öffnen.
Eine zweite Rust-Implementierung könnte diese Python-Objekte, die
Wiederanlaufsperre und den Terminalzustand nicht selbst bestätigen.
Keine neue ABI, keine Änderung an der zyklischen Berechnung.

Lokale Messung gegen `255ce1e` in µs pro `_ShadowLink.run()`, ohne
Rust-FDL. Alle vier Fälle waren langsamer. Die Startprüfungen laufen
nicht pro Scan. Die Differenzen enthalten auch Messstreuung.

| Rechenrunden | Python vorher → jetzt | Rust erzwungen vorher → jetzt |
|---:|---:|---:|
| 2 | 1219,65 → 1300,64 | 1221,95 → 1323,19 |
| 64 | 9589,63 → 10082,13 | 10194,17 → 10305,44 |

Je Stand in einer eigenen Kopie mit lokal optimierter Bibliothek
(`rustc` 1.100.1, `-O -C codegen-units=1`), Linux x86-64, Python 3.14.10.
Median von sieben Blockmitteln. Drei synthetische Stationen, ab dem
bereits gebundenen Speicheradapter: Startprüfung im Link, Einrichtung,
zwei Vorrunden, alle `Runtime.scan()` einschließlich Datenübergabe und
Aufzeichnung, STOP und zwei Abschlussrunden. Ohne Dialog, Sperrdatei,
Portöffnung und deren Vorprüfungen, Schließen und Bericht. Keine
Aussage zur realen Startzeit, zum Pi, Bus oder zu Echtzeit.

```sh
MALLOC_ARENA_MAX=1 taskset -c 3 python3 -B - <<'PY'
from statistics import median
from benchmarks.bench_rust_fdl import RustScan, sample
back = RustScan(force=True)
for n, repeats in ((2, 32), (64, 8)):
    for core in (None, back):
        expected = sample(None, None, rounds=n)[1]
        blocks = []
        for _ in range(7):
            total = 0
            for _ in range(repeats):
                elapsed, result = sample(None, core, rounds=n)
                assert result == expected
                total += elapsed
            blocks.append(total/repeats/1000)
        print(n, "Rust" if core else "Python", round(median(blocks), 2), "us")
PY
```

## Bestätigte Rechenrunden im Mischprofil

Die [Rundenprüfung](PROFIBUS.md#wie-eine-rechenrunde-bestätigt-wird)
ist bei Python- und Rust-Scan gleich. Die Prüfung der zwei zulässigen
DX-Nutzdatenbreiten gegen die empfangenen Bytes gilt auch ohne optionale
Bibliothek. Die zusätzliche native Rahmenprüfung bleibt separat wählbar.
Der Python-Adapter hält die Antwortbytes, kontrolliert STOP und Fristen
und prüft nach Rückkehr aus dem Scan den tatsächlich übernommenen Zustand.
Nur er kann auch die spätere Aufzeichnung und den Abschluss vergleichen.
Keine weitere FFI-Schnittstelle. Der Rust-Kern bleibt für die native
Eingangsdekodierung und ST-Berechnung zuständig.

Lokaler Vergleich gegen `c32799a`, Median in µs **pro ganzem Speicherlauf**.
Eingeschlossen sind Einrichtung, zwei Vorrunden, alle `Runtime.scan()`-Aufrufe
mit Datenübergabe und Aufzeichnung sowie STOP und zwei Abschlussrunden.
Ohne Profilaufbau, Konsolenausgabe und Schließen. Alle gemessenen Varianten
sind durch die zusätzlichen Prüfungen langsamer geworden.

| Rechenrunden | Scan | ohne Rust-FDL vorher → jetzt | mit Rust-FDL vorher → jetzt |
|---:|---|---:|---:|
| 2 | Python | 770,25 → 882,77 | 971,57 → 1068,22 |
| 2 | Rust erzwungen | 784,96 → 892,90 | 963,93 → 1090,89 |
| 64 | Python | 5500,98 → 7294,71 | 6326,57 → 8186,14 |
| 64 | Rust erzwungen | 5351,37 → 7108,07 | 6523,15 → 8346,43 |

Nachstellen mit zwei getrennten Kopien: in beiden die Testdoppel unter
`tests/` aus `c32799a` und dieselbe lokal gebaute Bibliothek verwenden,
damit auch die Kosten der synthetischen Telegrammerzeugung gleich sind.
Jeweils vom Projektstamm, Python 3.14.10, Linux x86-64, CPU 3:

```sh
taskset -c 3 python3 -B - <<'PY'
from statistics import median
from benchmarks.bench_rust_fdl import RustFDL, RustScan, sample
fdl, core = RustFDL(), RustScan(force=True)
cases = [(None, None), (None, core), (fdl, None), (fdl, core)]
for n, repeat in ((2, 32), (64, 8)):
    ref = sample(None, None, rounds=n)[1]
    times = [[] for _ in cases]
    for block in range(8):
        order = [(block + i) % 4 for i in range(4)]
        for i in (order if block < 4 else reversed(order)):
            total = 0
            for _ in range(repeat):
                ns, result = sample(*cases[i], rounds=n)
                assert result == ref
                total += ns
            times[i].append(total / repeat / 1000)
    print(n, [round(median(t), 2) for t in times])
PY
```

Zusätzlich 60 Vergleiche der Proben, Abstände und Aufträge mit dem
Vorgänger, darunter byteweise Antworten und mit schneller künstlicher
Uhr bis zu 256 Runden. Keine Messung am Pi, am echten Bus oder unter
Echtzeitbedingungen.

## FDL-Antworten

`--rust-fdl` ist standardmäßig aus. Nur [Mischprofil und Typabgleich](PROFIBUS.md#fdl-antworten-im-mischprofil-gegenprüfen)
können die Gegenprüfung wählen, nicht der Live-Schützprüfstand oder der
feste DPM1-Runner. Ohne das neue Symbol bleibt der bisherige Betrieb
möglich; bei ausdrücklicher Auswahl scheitert das Laden vor dem Start.

Die [Zeitprüfung des Empfangs](PROFIBUS.md#busruhe-und-fdl-empfangsfenster)
bleibt beim Python-Transport. Nur dieser verwaltet den seriellen Leser,
den noch offenen Auftrag, STOP und die Sperre für weitere Telegramme.
Bei leeren Lesevorgängen liegt kein Präfix für Rust vor. Die Uhr und
das Leerleselimit werden daher nicht pro Rust-Aufruf neu gestartet.
Keine Änderung an der nativen Schnittstelle oder am Scankern.

- `rust/fdl_reply.rs`: `sentinel_fdl_reply_v1` erhält den Zeiger auf genau
  einen Empfangspuffer, dessen explizite Länge (1–255 Bytes), Master-
  und Stationsadresse. Kein Speicher bleibt gebunden. Rückgabe 0 bei
  Ablehnung, sonst ein `u32` mit SD, FC und beiden Erweiterungslängen
  (DAE, SAE) vom höchstwertigen zum niedrigstwertigen Byte.
- Nur einzelne Kurzquittung SC oder SD1/SD2/SD3; keine Token, zusätzlichen
  Rahmen oder abgeschnittenen Daten. Für adressierte Antworten prüft
  Rust unabhängig Länge, Begrenzungszeichen, FCS (Bytesumme modulo 256),
  Adressen, Slave-Antwort und Ende jeder Adresserweiterung. Der
  Prüfpfad fordert das obere FC-Halbbyte null und verwirft bei SD1
  Erweiterungsbits ohne Erweiterungsdaten. Ob der Antworttyp und die
  Nutzdaten zum angeforderten DP-Dienst passen, wird weiterhin separat
  geprüft.
- `dp_diagnosis.MixedDiagnosticLink` gibt dem bestehenden Decoder eine
  Arbeitskopie. `sentinel/native/rust_fdl.py` vergleicht die nach Rust-Feldgrenzen
  aufgeteilten Empfangsbytes und die Steuerfelder mit der unveränderlichen
  Decoderkopie. Nur diese geprüfte Kopie geht weiter. Der Python-Transport
  prüft danach ausstehenden Empfang, STOP und Fristen am jeweiligen
  Zugriffspunkt. Die FDL-Prüfung läuft nicht in `Runtime.scan()`.

Formatreferenz: pyprofibus 1.13, [Rahmenkennungen und Adressen](https://github.com/mbuesch/pyprofibus/blob/pyprofibus-1.13/pyprofibus/fdl.py#L145-L167),
[Längen](https://github.com/mbuesch/pyprofibus/blob/pyprofibus-1.13/pyprofibus/fdl.py#L230-L246),
[FCS und Rahmenfelder](https://github.com/mbuesch/pyprofibus/blob/pyprofibus-1.13/pyprofibus/fdl.py#L293-L414),
[Slave-Diagnose](https://github.com/mbuesch/pyprofibus/blob/pyprofibus-1.13/pyprofibus/dp.py#L330-L345).
Quelltextvergleich, kein Test mit installiertem Treiber.

Nach dem Bau ohne Netz oder Geräte:

```sh
python3 -B -m unittest -v tests.native.test_rust_fdl tests.profibus.test_dp_identify tests.profibus.test_dp_shadow tests.services.test_wire_stop
taskset -c 3 python3 -B -m benchmarks.bench_rust_fdl
```

Lokaler Vergleich (Linux x86-64, Python 3.14.10, rustc 1.100.1,
`-O -C codegen-units=1`): drei synthetische Stationen, zwei Rechenrunden.
Jeweils vollständiger Aufruf von `_ShadowLink.run` mit kontrollierter
Buszeit, 33 Antworten inklusive sechs Kurzquittungen und 18 DX, Scan,
Aufzeichnung und STOP. Gleiche Anfragen, Zeitabstände und Rechenwerte
geprüft. Median aus acht rotierenden Blöcken zu je 128 Läufen,
zweite Hälfte in umgekehrter Reihenfolge. µs pro Lauf **ohne → mit**
FDL-Gegenprüfung vor Einführung der DX-Prüfung (Stand `4d65500`):
Python-Scan **433,86 → 554,18**, erzwungener Rust-Scan
**426,17 → 571,15**. Die Zusatzprüfung kostet in beiden Fällen Zeit.
Speicherdoppel mit synthetischen Rohbytes und vorgegebenen Decoderfeldern;
keine Messung von pyprofibus, serieller Übertragung, Pi oder Echtzeit.

### Längenprüfung während des Empfangs

Mit `--rust-fdl` braucht `RustFDL` **beide** Symbole: Vor der Endprüfung
prüft `sentinel_fdl_prefix_v1` nach jedem nichtleeren Lesen den bisher
empfangenen Anfang. Derselbe unveränderliche Puffer geht an den
Größenleser und an Rust (Zeiger, explizite Länge 1–255, keine Aufbewahrung).
Die Rückgabe `i32` ist die erwartete Gesamtlänge, **0** bedeutet Ablehnung,
**−1** ist nur bei SD2 mit noch nicht vollständig vorliegendem Längenpaar
zulässig. Bei SC, SD1, SD3 sind es 1, 6, 14 Bytes. Bei SD2 müssen LE und
Wiederholung gleich und in 3–249 sein, das vierte Byte wieder `68`, sobald
vorhanden. Gesamtlänge LE + 6. Token und Überlänge sind nie zulässig.
Siehe pyprofibus 1.13 [feste Größen](https://github.com/mbuesch/pyprofibus/blob/pyprofibus-1.13/pyprofibus/fdl.py#L209-L214)
und [Größenleser](https://github.com/mbuesch/pyprofibus/blob/pyprofibus-1.13/pyprofibus/fdl.py#L229-L246).
Die Gegenprüfung unterscheidet damit einen unvollständigen Anfang von
einem ungültigen, auch wenn der Größenleser für beide −1 meldet.

Beispiel mit künstlichem Decoderfehler: Eine 17-Byte-Diagnose wurde zunächst
als 255 Bytes angekündigt, beim Auspacken korrekt als 17. Früher wartete
der Speichertransport bis 205 ms und akzeptierte sie. Jetzt sperrt er nach
der ersten Rückgabe bei 5 ms. Kein nachgewiesener Treiberfehler.
Auch ohne Rust dürfen die Größenangaben im gemeinsamen Python-Transport
keine Wahrheitswerte sein: `True` ist keine Länge für eine Kurzquittung.
Die Frist bleibt in Python an den Zeitpunkt der Datenrückgabe gebunden,
nicht an die Rückkehr aus Rust. Das ist keine Unterbrechungsgarantie:
Ein angehaltener Prüfer kann STOP und das Schließen verzögern.

Nach dem Bau, rein lokal:

```sh
python3 -B -m unittest -v tests.profibus.test_fdl_prefix tests.native.test_rust_fdl tests.profibus.test_dp_identify tests.profibus.test_dp_shadow tests.services.test_wire_stop
taskset -c 3 python3 -B -m benchmarks.bench_rust_fdl
taskset -c 3 python3 -B -m benchmarks.bench_rust_fdl --fragments
```

Wie oben, Median aus acht Blöcken zu 128 vollständigen Speicherläufen
je Variante. Jeweils dieselben Antworten, Aufträge, Scanwerte, Zeitabstände
und STOP innerhalb eines Empfangsmodells. Einmal komplette Antworten
(5 ms je Lesen), einmal pro Datenbyte ein Leseaufruf (1 ms, Leerlesung
5 ms). Die simulierten Scanabstände von 45 bzw. 65 ms sind vorgegeben,
keine gemessenen Buszeiten. Gemessen wurden **µs Rechenzeit pro Lauf**
einschließlich aller Übergaben, nicht die reine Scanzeit:

| Empfang | Scan | ohne FDL-Zusatzprüfung | nur Rust-Empfang | alle vier FDL-Prüfungen |
|---|---|---:|---:|---:|
| komplett | Python | 682,25 | 872,89 | 943,79 |
| komplett | Rust erzwungen | 687,60 | 868,06 | 952,12 |
| byteweise | Python | 908,50 | 1285,46 | 1366,98 |
| byteweise | Rust erzwungen | 919,17 | 1292,42 | 1378,11 |

Ein separater Wechselvergleich mit `19cd5e3` (gleicher neuer
Speicherbus, jeweils eigene Bibliothek, acht Blöcke in wechselnder
Reihenfolge) isoliert den Versionswechsel bei aktivem `--rust-fdl`:
komplett Python **824,55 → 858,07**, Rust **864,19 → 893,77** µs;
byteweise Python **1014,39 → 1266,76**, Rust **1024,31 → 1268,76** µs.
Ohne Option komplett **688,77 → 684,97** bzw. **682,97 → 689,90**,
byteweise **848,08 → 889,38** bzw. **873,87 → 923,71** µs. Die
zusätzliche Prüfung kostet Zeit, besonders bei vielen kleinen Fragmenten.
Keine Beschleunigung oder Aussage zu Raspberry Pi und realer Leitung.

## DX-Eingangsdaten

Für die getrennte [32-Bit-Eingangsprüfung](PROFIBUS.md#32-eingänge-einer-reinen-eingangsstation-prüfen)
sind `RustDiagRequest`, `RustDiagnosis`, `RustSetup`, `RustZeroDX` (Breite 0),
`RustFDL` und `RustDXInput` gemeinsam Pflicht. Keine Ersatzfreigabe
bei fehlender Bibliothek. Der Python-Transport behält den unabhängigen
pyprofibus-Vergleich, Gerätesperre, Signale und Fristen. Die Auswertung
von höchstens 256 Bildern liegt außerhalb des Buslaufs; sie erzeugt nur
Text und hat keinen Rückkanal. Kein neuer Scanpfad oder Geschwindigkeitsgewinn
behauptet.

Bei [dieser Empfangsoption](PROFIBUS.md#eingangsdaten-der-dx-antwort)
dekodiert `rust/fdl_reply.rs:sentinel_fdl_dx_input_v1` genau einen
11 oder 13 Byte langen Rahmen aus dem unveränderten Empfang. Die
FDL-Prüfung oben muss SD2, FC 8, beide Adressen und keine Erweiterungen
ergeben. Das Ergebnis ist ein `u64`: Bytezahl in Bits 32–39, Eingangswert
aus Little-Endian-Bytes in Bits 0–31. Rückgabe 0 bedeutet Fehler, nicht
Eingangswert 0. Kein gespeicherter Zeiger, kein Treiberaufruf in Rust.

`sentinel/native/rust_fdl.py:RustDXInput` prüft Typ, Breite und Wertebereich.
`dp_shadow._ShadowLink._frames` vergleicht die zurückgewonnenen Bytes mit
dem unabhängig am Rohrahmen geprüften Decoderergebnis. Erst danach
prüft `_round` Zeit, STOP und Planbreite. Busbesitz, Fristen, STOP und
Abschluss bleiben beim Python-Transport. Die Rust-Funktion arbeitet auf
höchstens 13 Bytes ohne Warten. Wie bei anderen synchronen Aufrufen kann
die Aufsicht eine blockierte Fremdfunktion nicht unterbrechen.

Offline nach dem Neubau, ohne Geräte:

```sh
rustc -C codegen-units=1 --edition=2021 -D warnings -O --crate-type cdylib rust/scan_kernel.rs -o libsentinel_scan.so
python3 -B -m unittest tests.native.test_rust_dx_input tests.native.test_rust_fdl
taskset -c 3 python3 -B -m benchmarks.bench_rust_fdl --dx-input
```

Der Vergleich misst `link.run` am Speicherbus mit drei Stationen,
Einrichtung, Vor-, Rechen- und Abschlussrunden samt STOP. Ganze Antworten
ohne allgemeine Rust-FDL-Prüfung bzw. byteweise mit dieser Prüfung.
Je Variante identische Eingaben, kontrollierte Buszeit und Vergleich
von Scanbildern, Abständen und Anfragen. Median der Blockmittel in µs
pro Lauf, Linux x86-64, Python 3.14.10, rustc 1.100.1, CPU 3.

| Runden | Empfang | Scankern | ohne Zusatz | mit Zusatz |
|---:|---|---|---:|---:|
| 2 | ganz | Python | 1229,39 | 1303,76 |
| 2 | ganz | Rust erzwungen | 1218,19 | 1297,35 |
| 2 | byteweise | Python | 2146,48 | 2215,52 |
| 2 | byteweise | Rust erzwungen | 2199,62 | 2270,11 |
| 64 | ganz | Python | 9343,68 | 10158,37 |
| 64 | ganz | Rust erzwungen | 9398,70 | 10227,60 |
| 64 | byteweise | Python | 15709,67 | 16546,88 |
| 64 | byteweise | Rust erzwungen | 16045,66 | 16631,02 |

Die Tabelle isoliert die Zusatzprüfung im selben Stand (acht Blöcke
je Variante, 32 bzw. sechs Läufe, Reihenfolge ABBA). Separater
Versionsvergleich mit `cda054e`, jeweils eigene Bibliothek und
`sample()` mit denselben Parametern, sechs Blöcke je Stand in wechselnder
Reihenfolge: 64 Runden, ganze Antworten, Python-Kern **9108,44 → 9001,89**
ohne Zusatz bzw. **9966,61** mit Zusatz. Bei zwei Runden mit erzwungenem
Rust-Kern **1222,46 → 1241,96** bzw. **1311,65**. Die zusätzliche
Dekodierung kostet Zeit. Kein Beschleunigungs-, Pi- oder Echtzeitnachweis.

## Einrichtung im Mischprofil

`dp_shadow._SetupRequest` bindet vor der Telegrammerzeugung den
[Einrichtungsauftrag](PROFIBUS.md#parametrierung-und-konfiguration-vor-dem-schreiben-prüfen)
an die Planstation, das erwartete Steuerfeld und den Dienst.
`dp_diagnosis.matches_sd2` prüft die Hülle einschließlich Adressbits,
Längen, FCS und Ende auch für Diagnoseanfragen. `Set_Prm` hat 23 Bytes
(LE 17, DSAP 61), `Chk_Cfg` 13 Bytes (LE 7, DSAP 62); SSAP jeweils 62.
Die Python-Prüfung vergleicht Parameter bzw. Konfigurationsbytes mit
den Vorgaben des Plans. Der Status `0x88` folgt aus dem bereits von
pyprofibus gesetzten `STA_LOCK` und dem von SENTINEL ergänzten `STA_WD`.
Das frühere Speicherdoppel startete abweichend mit 0 statt `0x80`;
der Geräteauftrag wurde nicht geändert.

Mit `--rust-setup` prüft `rust/fdl_setup.rs` den unveränderlichen Puffer
zusätzlich per Slice-Muster. `sentinel_fdl_setup_v1` erhält Zeiger, Länge,
Master, Station, FC, DSAP und Identnummer. Rust ordnet die beiden
Konfigurationen selbst der Identnummer zu. Nur 1 bedeutet Übereinstimmung.
Kein gespeicherter Zeiger, keine Ersatzbytes und keine E/A in Rust.
Bisherige Optionen funktionieren mit der Vorgängerbibliothek weiter.

Erst nach der Rohprüfung der Kurzquittung wird das Steuerfeld anhand des
gespeicherten Auftrags fortgeschaltet. Der Mischlauf prüft Empfang,
Abbruch und Zeit vor der Schreibübergabe erneut. Das verkleinert die
Zeitfenster, macht die Prüfungen und den Schreibaufruf aber nicht atomar.
Ein bereits begonnener Systemaufruf ist nicht rückrufbar.

Quelltextreferenz pyprofibus 1.13: [Status und Vorgaben](https://github.com/mbuesch/pyprofibus/blob/pyprofibus-1.13/pyprofibus/dp.py#L394-L461),
[Parameterbytes](https://github.com/mbuesch/pyprofibus/blob/pyprofibus-1.13/pyprofibus/dp.py#L505-L518),
[Konfigurationsbytes](https://github.com/mbuesch/pyprofibus/blob/pyprofibus-1.13/pyprofibus/dp.py#L558-L625),
[Kurzquittung](https://github.com/mbuesch/pyprofibus/blob/pyprofibus-1.13/pyprofibus/fdl.py#L404-L408)
und [ACK-Objekt](https://github.com/mbuesch/pyprofibus/blob/pyprofibus-1.13/pyprofibus/fdl.py#L461-L466).
Kein Test mit installiertem Treiber.

Nach lokalem Bau: `python3 -B -m unittest tests.profibus.test_fdl_setup tests.profibus.test_fdl_zero tests.profibus.test_fdl_diag_request`
und `taskset -c 3 python3 -B -m benchmarks.bench_rust_fdl`. Linux x86-64, Python
3.14.10, rustc 1.100.1, `-O -C codegen-units=1`. Median aus acht
rotierenden Blöcken à 128 Läufen, zweite Hälfte umgekehrt. Vollständiger
Speicherlauf mit drei synthetischen Stationen, zwei Rechenrunden und
STOP. Abstände, Werte und alle 33 übergebenen Puffer (neun Diagnosen,
sechs Einrichtungsaufträge und 18 Null-DX) verglichen. µs je Lauf nach
Wahl der optionalen Rust-Rahmenprüfungen:

| Scan | keine | nur Einrichtung | Empfang + Diagnoseanfrage + Null-DX | alle vier |
|---|---:|---:|---:|---:|
| Python | 660,68 | 660,61 | 849,88 | 861,87 |
| Rust erzwungen | 664,76 | 669,00 | 857,30 | 865,97 |

Separater Vergleich gegen `65a3051` mit identischem Speicherbus und
ohne optionale Rahmenprüfungen, acht Blöcke à 128 mit wechselnder
Reihenfolge: Python **629,87 → 654,90** µs, Rust erzwungen
**643,22 → 661,76** µs. Die Pflichtprüfungen kosten Zeit. Die einzelne
Rust-Gegenprüfung lag beim Python-Scan nahezu gleichauf, beim Rust-Scan
war sie langsamer. Kein Beschleunigungsnachweis. Die Änderungen liegen
außerhalb von `Runtime.scan()`. Keine Pi-, Bus- oder Echtzeitmessung.

## Vorbereitete Einrichtungsaufträge

[`--rust-setup-plan`](PROFIBUS.md#einrichtungsaufträge-in-stop-vorbereiten)
nutzt `rust/fdl_setup.rs:sentinel_fdl_setup_plan_v1`. Pro Station ein
Aufruf mit Master, Adresse, Identnummer (je `u32`), Zielzeiger und
Länge (`usize`). Nur 36 beschreibbare Bytes, verschiedene Adressen
0–125 und die beiden bekannten Typen sind zulässig. Ergebnis: 36 für
das vollständige Paar (23 + 13 Bytes), sonst 0 ohne Teilausgabe.
Keine freie Nutzlast und keine E/A in Rust.

`RustSetupPlan` kopiert das Ergebnis in unveränderliche Bytes.
`dp_shadow._prepare_setup` prüft beide Teile mit `_SetupRequest` und
bindet sie an Station, Dienst und FC. Die zwei Diagnosen je Station
verwenden `6D` und `5D`, die Einrichtung `7D` und `5D`, die
Bereitschaftsdiagnose `7D`. Die erste Nullrunde beginnt bei `5D`,
die Abschlussrunden nach dem FC-Reset bei `6D`. Die Auswahl erfolgt
erst durch das aktuelle Steuerfeld in `_exchange`. Python behält den
Quittungszustand, die erneute Byteprüfung, Fristen, STOP und die
einzige Schreibstelle. Nur dieser Pfad kennt den aktuellen Buszustand.
Der optionale Rust-Prüfer bleibt unabhängig vom Erzeuger wählbar.

```sh
python3 -B -m unittest tests.profibus.test_setup_plan tests.profibus.test_fdl_setup
MALLOC_ARENA_MAX=1 taskset -c 3 python3 -B -m benchmarks.bench_rust_fdl --setup-plan
```

Nach dem lokalen Bau: 126 × 125 Adresspaare × zwei Typen × zwei
Dienste = **63.000 Rahmen** bytegleich zum Speicher-Codec und von
beiden Prüfern bestätigt. Geprüft wurden auch manipulierte Bytes mit
angepasster FCS, fehlende oder doppelte Kurzquittung, falsche FC-Auswahl,
STOP und Fristüberschreitung vor jedem der beiden Aufträge.
Zwei Rechenrunden am Speicherbus: weiterhin neun Diagnosen, sechs
Einrichtungsaufträge, 18 Null-DX. Bei Dienst-STOP nach der ersten
Rechenrunde 15 Null-DX, kein Beleg, Startsperre bleibt bestehen.
Die Bibliothek aus `37d9e2a` erlaubte weiter `--rust-setup --rust-dx-plan`,
aber nicht die neue Option. Kein Test mit installiertem pyprofibus.

Linux x86-64, Python 3.14.10, rustc 1.100.1, `-O -C codegen-units=1`.
Nur Vorbereitung für drei Stationen inklusive Prüfung und Planvergleich
(Speicher-Codec → Rust, Median der sechs Blockmittel je 256 Pläne,
Reihenfolge ABBA dreimal): **31,95 → 14,20 µs** mit Python-Prüfung,
**46,20 → 27,44 µs** mit zusätzlicher Rust-Prüfung.

Gesamter Speicherlauf in µs: identischer Speicherbus und kontrollierte
Zeit, alle sechs Reihenfolgen, Median der Blockmittel aus je 32 Läufen
bei zwei bzw. acht Läufen bei 64 Runden. Einschließlich etwaiger
Vorbereitung, Einrichtung, Datenübergabe, vollständiger `Runtime.scan()`-
Aufrufe, Aufzeichnung, STOP und Abschlussrunden. Ohne Projektaufbau,
Bibliotheksladen, Bedienung, Schließen und Bericht. Jeder Lauf muss
dieselben Anfragen, Zeitabstände und Rechenergebnisse liefern.

| Runden | Scan | Einrichtungsprüfung | je Anfrage | Speicher-Codec in STOP | Rust in STOP |
|---:|---|---|---:|---:|---:|
| 2 | Python | Python | 1258,44 | 1250,66 | 1256,55 |
| 2 | Python | Python + Rust | 1416,01 | 1298,97 | 1421,12 |
| 2 | Rust erzwungen | Python | 1539,21 | 1496,92 | 1619,31 |
| 2 | Rust erzwungen | Python + Rust | 1259,76 | 1384,80 | 1295,54 |
| 64 | Python | Python | 9652,16 | 9740,02 | 9676,63 |
| 64 | Python | Python + Rust | 9667,57 | 9643,78 | 9716,73 |
| 64 | Rust erzwungen | Python | 9932,10 | 10029,47 | 9938,84 |
| 64 | Rust erzwungen | Python + Rust | 9972,59 | 9997,01 | 10116,32 |

Die Rust-Vorbereitung allein war schneller als das Vorbereiten mit dem
Speicher-Codec. Jeder Auftrag wird aber nur einmal gebraucht und bei
Vorbereitung zweimal geprüft. Gegenüber der Erzeugung je Anfrage waren
sieben der acht Gesamtwerte höher; auch die Richtung kleiner Unterschiede
schwankte zwischen Läufen. Kein belastbarer Geschwindigkeitsgewinn für
den Gesamtlauf und keine Pi-, Bus- oder Echtzeitaussage.

## Diagnoseanforderungen

`dp_diagnosis.MixedDiagnosticLink` bindet die Anforderung vor dem Aufruf
des Codecs an die aktuelle Planadresse, Masteradresse und FC-Folge. Nur
eine beantwortete und erfolgreich ausgewertete Diagnose schaltet das
Steuerfeld für die Station weiter. `live_wire._exchange` übergibt den
tatsächlich geprüften, unveränderlichen Puffer an das vorhandene `write`.
Der feste Live-Prüfstand nutzt diese Mischprofilprüfung nicht.

- Python verlangt genau elf Bytes: SD2, zweimal Länge 5, zweites SD2,
  Ziel und Quelle mit Erweiterungsbit (verschieden, je 0–125), das
  erwartete FC aus `6D/5D/7D`, DSAP `3C`, SSAP `3E`, FCS und Ende
  `16` (hex). Keine DU, keine angehängten Rahmen. Beide Erweiterungsbits
  zusammen ändern die Bytesumme modulo 256 nicht; sie werden eigens geprüft.
- Optional prüft `rust/fdl_diag_request.rs` dieselben Bytes unabhängig per
  Slice-Muster und berechnet die Prüfsumme aus der Erwartung.
  `sentinel_fdl_diag_request_v1` erhält Zeiger, Länge, Master, Station
  und FC. Nur Rückgabe 1 bestätigt die Prüfung. Kein gespeicherter
  Zeiger, keine Rückgabe von Ersatzbytes. Ohne das neue Symbol bleiben
  die bisherigen Optionen verfügbar; die [explizite Wahl](PROFIBUS.md#diagnoseanforderungen-vor-dem-schreiben-prüfen)
  scheitert dann vor dem Öffnen.
- Der Python-Transport prüft bei Typabgleich und Mischprofil nach der
  ersten STOP-Abfrage nochmals auf ausstehende Bytes und danach wieder
  den Abbruch. Der Mischlauf zählt die Abfragezeit zur Frist und prüft
  die STOP-Generation nach der letzten Uhrablesung. Kein atomarer
  Übergang: Änderungen nach der jeweiligen letzten Prüfung sind weiterhin
  möglich. Ein begonnener Systemaufruf lässt sich nicht zurücknehmen.

Quelltextreferenz pyprofibus 1.13: [Dienstnummern](https://github.com/mbuesch/pyprofibus/blob/pyprofibus-1.13/pyprofibus/dp.py#L72-L86),
[Slave_Diag](https://github.com/mbuesch/pyprofibus/blob/pyprofibus-1.13/pyprofibus/dp.py#L251-L261),
[Rahmenauswahl](https://github.com/mbuesch/pyprofibus/blob/pyprofibus-1.13/pyprofibus/dp.py#L113-L134),
[Serialisierung](https://github.com/mbuesch/pyprofibus/blob/pyprofibus-1.13/pyprofibus/fdl.py#L293-L328).

Messstand `65a3051` vor der Einrichtungsprüfung. Nach lokalem Bau:
`python3 -B -m unittest tests.profibus.test_fdl_diag_request tests.profibus.test_fdl_zero`
und `taskset -c 3 python3 -B -m benchmarks.bench_rust_fdl`. Linux x86-64, Python
3.14.10, rustc 1.100.1, `-O -C codegen-units=1`. Median aus acht
rotierenden Blöcken zu je 128 vollständigen Speicherläufen, zweite Hälfte
umgekehrt. Je drei synthetische Stationen, zwei Rechenrunden, STOP;
Zeitabstände, Ergebnisse und Anforderungen einschließlich neun
Diagnosepuffern und 18 Null-DX verglichen. µs je Lauf nach Auswahl der
Rust-Rahmenprüfungen (Python-Pflichtprüfungen immer aktiv):

| Scan | keine | nur Diagnoseanfrage | Empfang + Null-DX | alle drei |
|---|---:|---:|---:|---:|
| Python | 783,66 | 798,19 | 1048,92 | 1041,05 |
| Rust erzwungen | 781,07 | 831,10 | 1024,13 | 1072,27 |

Separater Vergleich gegen `bc26468`, beide mit demselben Speicherbus
und ohne optionale Rahmenprüfungen, acht Blöcke à 128, abwechselnde
Reihenfolge: Python-Scan **691,47 → 792,89** µs, erzwungener Rust-Scan
**721,87 → 774,79** µs. Die Pflichtprüfung und zusätzlichen Kontrollen
kosten Zeit. Auch die einzelne Rust-Gegenprüfung war langsamer. Der
kleine gegenläufige Unterschied bei der Kombination mit Python-Scan
belegt keine Beschleunigung. Die Änderungen liegen außerhalb von
`Runtime.scan()`. Keine Treiber-, Pi-, PROFIBUS- oder Echtzeitmessung.

## Vorbereitete Diagnoseanfragen

[`--rust-diag-plan`](PROFIBUS.md#diagnoseanfragen-in-stop-vorbereiten)
nutzt `rust/fdl_diag_request.rs:sentinel_fdl_diag_plan_v1`.
Ein Aufruf je Station: Master und Teilnehmer (je `u32`), Zielzeiger und
Länge (`usize`). Nur verschiedene Adressen 0–125 und exakt 33
beschreibbare Bytes sind zulässig. Ergebnis: 33 für drei SD2-Rahmen
mit FC `6D/5D/7D`, DSAP 60 und SSAP 62 (dezimal), sonst 0 ohne
Teilausgabe. Keine freie Nutzlast und keine E/A in Rust.

`RustDiagPlan` kopiert die Bytes. `dp_shadow._prepare_diag` prüft alle
drei Anfragen und legt sie unveränderlich nach Station, Dienst und FC ab.
`_PlannedService` dient auch der Einrichtung. `_planned_diag` gleicht das
Steuerfeld mit der Phase ab, verwendet dieselbe Übergabeprüfung und
denselben Antwortdecoder wie die bisherige Diagnose. Erst nach
erfolgreicher Dekodierung wird das FC fortgeschaltet. Der Python-Arbeiter
behält diesen Zustand zusammen mit Fristen, STOP und Schreibübergabe.
`--rust-diag-request` prüft zusätzlich bei Vorbereitung und Übergabe.

```sh
python3 -B -m unittest tests.profibus.test_diag_plan tests.profibus.test_fdl_diag_request
MALLOC_ARENA_MAX=1 taskset -c 3 python3 -B -m benchmarks.bench_rust_fdl --diag-plan
```

**47.250 Rahmen** (126 × 125 Adresspaare × drei FC) stimmten mit dem
Speicher-Codec und beiden Prüfern überein. Tests: alle 33 Bytepositionen
auch mit korrigierter FCS, fehlende Vorlage, falsches Phasen-FC, STOP,
Zeitablauf und Fremdverkehr vor Übergabe, Ausfall jeder der neun
Antworten. Bei STOP oder Fristablauf während der Bereitschaftsantwort
von S2: kein Rechenscan, nur Abschlussnullen für S1/S2, Sperre bleibt.
Mit allen drei Plänen: neun Diagnoseanfragen, sechs Einrichtungsaufträge
und bei zwei Rechenrunden 18 Null-DX, bei Dienst-STOP nach der ersten
Runde 15 Null-DX. Mit der Bibliothek aus `8d095a3` blieben die bisherigen
Optionen nutzbar; der neue Plan wurde vor dem Öffnen abgelehnt.

Messung auf Linux x86-64, Python 3.14.10, rustc 1.100.1, `-O -C codegen-units=1`.
Nur Vorbereitung der neun Anfragen inklusive Prüfung und Planvergleich,
Median der sechs Blockmittel aus je 256 Plänen, ABBA dreimal:
Speicher-Codec → Rust **41,06 → 14,81 µs**, mit zusätzlicher
Rust-Gegenprüfung **53,55 → 27,42 µs**. Zweite Messreihe unter denselben
Vorgaben: **38,35 → 14,61 µs** bzw. **51,80 → 26,53 µs**.

Vollständiger Speicherlauf in µs, Median aus acht rotierenden Blöcken
je Variante, zweite Hälfte umgekehrt. Je Block 32 kurze bzw. acht lange
Läufe mit drei Stationen und kontrollierter Uhr. Enthalten: Vorbereitung,
Einrichtung, Datenübergabe, alle `Runtime.scan()`-Aufrufe, Aufzeichnung,
STOP und Abschlussrunden. Ohne Projektaufbau, Laden der Bibliothek,
Bedienung, Schließen und Bericht. Jeder Lauf muss dieselben Anfragen,
Zeitabstände und Rechenergebnisse liefern. Die ersten drei Messspalten
variieren nur die Erzeugung von `Slave_Diag`. Die letzte bereitet auch
Einrichtung und Null-DX mit Rust vor. Die Spalte Prüfung bezieht sich
nur auf die Diagnoseanfragen. Werte: erste / zweite Messreihe.

| Runden | Scan | Prüfung | je Anfrage | Speicher-Codec in STOP | Rust in STOP | alle drei Rust-Pläne |
|---:|---|---|---:|---:|---:|---:|
| 2 | Python | Python | 1244,56 / 1245,92 | 1270,47 / 1267,53 | 1243,64 / 1247,03 | 1235,25 / 1205,09 |
| 2 | Python | Python + Rust | 1391,06 / 1311,74 | 1437,80 / 1339,81 | 1437,26 / 1310,31 | 1378,00 / 1254,76 |
| 2 | Rust erzwungen | Python | 1298,74 / 1314,07 | 1318,16 / 1317,31 | 1279,61 / 1297,87 | 1245,84 / 1259,62 |
| 2 | Rust erzwungen | Python + Rust | 1247,73 / 1310,80 | 1293,80 / 1300,29 | 1283,01 / 1268,17 | 1216,70 / 1262,14 |
| 64 | Python | Python | 11300,89 / 10978,37 | 10241,77 / 11954,91 | 9972,13 / 10556,61 | 9379,28 / 10260,72 |
| 64 | Python | Python + Rust | 10093,78 / 9358,63 | 10139,54 / 9453,31 | 10249,15 / 9453,24 | 8995,45 / 8708,26 |
| 64 | Rust erzwungen | Python | 15694,85 / 9784,93 | 15866,58 / 9781,93 | 15638,05 / 9804,64 | 14441,04 / 9109,87 |
| 64 | Rust erzwungen | Python + Rust | 12270,74 / 9950,28 | 11707,56 / 9902,40 | 11507,57 / 10021,92 | 10538,33 / 9189,31 |

Die isolierte Vorbereitung war mit Rust schneller. Im Gesamtlauf war
der Diagnoseplan allein in drei bzw. vier von acht Fällen langsamer als
die Erzeugung je Anfrage. Alle drei Rust-Pläne zusammen lagen in beiden
Messreihen jeweils darunter. Das ist kein isolierter Vorteil der
Diagnoseerzeugung: Auch die häufig wiederholten Null-DX werden dann
vorbereitet. Die absoluten Zeiten schwankten teils stark, besonders bei
64 Runden. Kein Test mit installiertem pyprofibus und kein
Pi-, Bus- oder Echtzeitnachweis.

## Nullanforderungen im Mischprofil

`dp_shadow._ZeroDX` hält vor der Telegrammerzeugung Master, Station,
erwartetes FC und Ausgangsbreite fest. `live_wire._exchange` akzeptiert
dafür nur `bytes` oder `bytearray` der passenden Rahmengröße. Die Prüfung
und das bestehende `write` verwenden dasselbe unveränderliche Bytes-Objekt.
Widersprüchliche Ziel- oder FC-Angaben des Telegrammobjekts führen auch
bei korrekten Rohbytes zum Abbruch. Für die nächste FC-Fortschaltung gilt
die gespeicherte Anforderung, nicht das veränderliche Objekt.

- Python prüft immer genau einen Rahmen ohne Adresserweiterungen: SD1
  (6 Bytes, keine DU) oder SD2 (11 Bytes, zweimal Länge 5, zweites SD,
  DU genau `00 00`). Verschiedene Adressen 0–125, erwartetes FC aus
  `6D/5D/7D` (hex), FCS modulo 256 und Ende `16` (hex) sind Pflicht.
- Optional prüft `rust/fdl_zero.rs` den Puffer unabhängig per Slice-Muster.
  `sentinel_fdl_zero_dx_v1` erhält Zeiger, explizite Länge, Master,
  Station, FC und Ausgangsbreite. Nur Rückgabe 1 bestätigt die Prüfung.
  Kein Ersatztelegramm, kein gespeicherter Zeiger. Ohne die neue
  [Option](PROFIBUS.md#nullanforderungen-im-mischprofil-prüfen) bleibt
  die bisherige Bibliothek verwendbar.
- Die Prüfung liegt außerhalb von `Runtime.scan()`. Abbruch, ausstehender
  Empfang und Zeitgrenze werden am Python-Treiber nach dem Laden der
  Schreibmethode geprüft. Die letzte Prüfung und der Betriebssystemaufruf
  sind nicht atomar. Ein bereits begonnener Schreibvorgang ist nicht
  rückrufbar.

Formatreferenz pyprofibus 1.13: [Auswahl des Rahmens](https://github.com/mbuesch/pyprofibus/blob/pyprofibus-1.13/pyprofibus/dp.py#L113-L134),
[Data_Exchange](https://github.com/mbuesch/pyprofibus/blob/pyprofibus-1.13/pyprofibus/dp.py#L204-L239),
[Serialisierung](https://github.com/mbuesch/pyprofibus/blob/pyprofibus-1.13/pyprofibus/fdl.py#L293-L328).
Quelltextvergleich, keine Treiber- oder Geräteabnahme.

Nach lokalem Bau: `python3 -B -m unittest tests.profibus.test_fdl_zero tests.native.test_rust_fdl`
und `taskset -c 3 python3 -B -m benchmarks.bench_rust_fdl`. Messstand `bc26468` vor
der Prüfung der Diagnoseanforderungen. Wie bei den FDL-Antworten
je acht Blöcke à 128 vollständige Speicherläufe, jetzt mit SD1/SD2 für
die 18 DX-Anfragen. Neben den Rechenergebnissen und Intervallen werden
auch alle übergebenen DX-Bytes verglichen. Median in µs je Lauf auf
Linux x86-64, Python 3.14.10, rustc 1.100.1, gleicher optimierter Bau:

| Scan | nur Pflichtprüfung | + Rust Null-DX | + Rust Empfang | + beide |
|---|---:|---:|---:|---:|
| Python | 481,11 | 560,93 | 626,28 | 673,12 |
| Rust erzwungen | 498,21 | 560,85 | 631,90 | 680,98 |

Auch die Pflichtprüfung kostet Zeit: In einem separaten Vergleich mit
dem vorherigen Stand `4d65500` (gleicher synthetischer Bus, wechselnde
Reihenfolge, acht Blöcke à 128, keine optionale Rahmenprüfung) stieg der
Median beim Python-Scan von 456,51 auf 504,62 µs, beim erzwungenen
Rust-Scan von 453,64 auf 514,11 µs. Die Zusatzprüfungen dienen der
Fehlererkennung, nicht der Beschleunigung. Kein Pi- oder Echtzeitnachweis.

## Vorbereitete Nulltelegramme

[Bedienweg ohne Port](PROFIBUS.md#nulltelegramme-vor-dem-start-vorbereiten).
`rust/fdl_zero.rs:sentinel_fdl_zero_plan_v1` erhält Master, Station,
Ausgangsbreite, Zielzeiger und exakte Länge. Pro Station entstehen für
FC `6D/5D/7D` drei SD1-Rahmen ohne Ausgangsdaten (18 Bytes) oder drei
SD2-Rahmen mit je zwei Nullbytes (33 Bytes). Rückgabe: geschriebene
Gesamtlänge, bei Ablehnung 0 ohne Änderung. Kein Argument für
Prozesswerte, keine gespeicherten Zeiger und kein Treiberzugriff.

`rust_fdl.RustDXPlan` begrenzt die Argumente vor der FFI-Konvertierung.
`dp_shadow._prepare_dx` trennt und prüft alle Varianten, bevor die
unveränderlichen Bytes in eine schreibgeschützte Tabelle gelangen.
`_PlannedDX` bietet dieselbe schmale Aufrufschnittstelle wie das
Anforderungsobjekt des Codecs. Erst in `live_wire._exchange` wird das
aktuelle FC gesetzt. Die [bestehende Prüfung](#nullanforderungen-im-mischprofil)
bleibt vom Encoder getrennt. Nur `--rust-zero-dx` wählt zusätzlich den
Rust-Prüfer. Python besitzt weiterhin den FC-Zustand, die Zuordnung zur
bestätigten Station, Abbruch, Fristen und die einzige Schreibübergabe.
Keine Änderung an `Runtime.scan()`. Eine Bibliothek aus `ba32193`
funktionierte mit den bisherigen Optionen; `--rust-dx-plan` wurde damit
vor dem Start abgelehnt.

Nach dem lokalen Bau:

```sh
python3 -B -m unittest tests.profibus.test_fdl_plan tests.profibus.test_fdl_zero
taskset -c 3 python3 -B -m benchmarks.bench_rust_fdl --dx-plan
```

`tests/profibus/test_fdl_plan.py` vergleicht 126 × 125 verschiedene Master-/Stationspaare,
zwei Breiten und drei FC, also **94 500 Rahmen**, mit dem bisherigen
Speicher-Codec und beiden Prüfern. Dazu kommen unter anderem eine trotz
korrekter FCS gesetzte Ausgangsanforderung, vertauschte Varianten an
allen 18 Übergaben des Zweirundenbeispiels, nur teilweise bestätigte
Stationen, STOP, Empfang während der Vorbereitung, Zeitüberschreitung
und der Abschluss nach FC-Rücksetzung.

### Laufzeit am Speicherbus

Linux x86-64, CPU 3, Python 3.14.10, rustc 1.100.1, optimierte Bibliothek.
Median von sechs Blöcken mit allen Reihenfolgen der drei Varianten.
Je Block 64 Läufe mit zwei oder 16 Läufe mit 64 Rechenrunden. Identisches
Dreistationenprofil, kontrollierte Buszeit und gleiches Speicherdoppel.
Gemessen wird die **Gesamtdauer je Lauf** einschließlich etwaiger
Vorbereitung, Einrichtungsdialog am Speicherbus, zwei Vorrunden, aller
vollständigen `Runtime.scan()`-Aufrufe samt Übergabe, Rücksetzung und
zweier Abschlussrunden. Ohne Bibliotheksladen, Profilkompilierung,
Adapteröffnung/-schluss oder Terminalbericht. Im Vergleich müssen
Anfragebytes, Zeitfolge, Eingänge und Berechnungen übereinstimmen.
Die mittlere Spalte mit vorbereiteten Speicher-Codec-Bytes ist eine
Messkontrolle, keine weitere Betriebsart.

| Rechenrunden | Scan | DX-Prüfung | je Anfrage µs | vorbereitet Speicher-Codec µs | vorbereitet Rust µs |
|---:|---|---|---:|---:|---:|
| 2 | Python | Python | 749,57 | 653,55 | 664,62 |
| 2 | Python | Python + Rust | 750,87 | 726,72 | 727,13 |
| 2 | Rust erzwungen | Python | 710,78 | 671,77 | 662,26 |
| 2 | Rust erzwungen | Python + Rust | 763,08 | 747,31 | 721,52 |
| 64 | Python | Python | 4 685,21 | 3 937,68 | 3 979,96 |
| 64 | Python | Python + Rust | 5 236,04 | 4 555,11 | 4 523,14 |
| 64 | Rust erzwungen | Python | 4 879,67 | 4 251,53 | 4 208,51 |
| 64 | Rust erzwungen | Python + Rust | 5 453,95 | 4 769,18 | 4 719,42 |

Separater Vorher/Nachher-Vergleich mit dem originalen `dp_shadow.py`
aus `ba32193`, sonst demselben Messaufbau, nur Pflichtprüfung.
Reihenfolge der Werte: Vorgänger / heutiger Standard / heutiger Rust-Plan,
µs je Lauf.

| Rechenrunden | Python-Scan | Rust-Scan erzwungen |
|---:|---:|---:|
| 2 | 701,88 / 694,43 / 656,38 | 715,67 / 704,88 / 671,43 |
| 64 | 4 775,98 / 4 935,79 / 3 954,32 | 5 168,53 / 5 092,26 / 4 228,53 |

Mit 64 Runden war der Rust-Plan gegenüber dem Vorgänger rund 17 bzw.
18 % schneller. Der Standard mit Python-Scan war in diesem Vergleich
langsamer. **Vorberechnung ist der wesentliche Unterschied:** Auch der
vorbereitete Speicher-Codec spart Zeit und war in einigen Fällen sogar
schneller als die Rust-Variante. Der erzwungene Rust-Scan ist für dieses
kleine Programm kein allgemeiner Vorteil. Kein Vergleich mit realem
pyprofibus, keine Aussage über Raspberry Pi, Leitungszeiten oder Echtzeit.

## Diagnoseblöcke der Aufzeichnung

Der [optionale Export](PROFIBUS.md#beide-diagnoserunden-aufzeichnen)
verwendet `RustFDL` für die Übereinstimmung der vollständigen DU mit
dem unveränderten Empfang. `dp_recording.RustBlocks` benötigt zusätzlich
`sentinel_dp_fault_count_v1` aus `rust/dp_diagnosis.rs`. Fehlt eine dieser
Funktionen, startet der Aufzeichnungsversuch nicht. Der bisherige
Typabgleich ohne Export erfordert das neue Symbol nicht.

Nach Schließen des Adapters prüft Rust die Blockgrenzen im
[Dateiprofil](DIAGNOSE.md#erweiterte-blöcke-nach-den-sechs-standardbytes)
und zählt gesetzte Bitmap-Bits und Kanalblöcke. Eingabe: unveränderliche
6–244 Bytes mit expliziter Länge, kein gespeicherter Zeiger. Rückgabe
`-1` bei Ablehnung; sonst Anzahl der Einzelmeldungen. Keine Interpretation
von Modulen, Verdrahtung oder Herstellerdaten. Python begrenzt die Anzahl
auf 16 384 Meldungen über beide Runden, prüft die sechs Standardbytes
gegen den Typbericht und schreibt die Datei. Abbruchsignale, Rundenstart
und Dateiveröffentlichung bleiben bei der bestehenden Python-Verbindungs-
und Dateiverwaltung. Ein zweiter Besitzer dieser Ressourcen würde weder
STOP noch Veröffentlichung atomar machen. Der Browserparser bleibt unabhängig.
Für den optionalen [Dateivergleich](DIAGNOSE.md#dateiprüfsumme-vergleichen)
nutzt `web/dp-diagnosis-panel.js` WebCrypto für die einmal gelesenen lokalen
Dateibytes. Ein Rust-Dienst würde die lokale Auswertung ohne Upload aufheben;
ein zusätzlicher WASM-Hash hätte keine eigene Datenquelle. Die Auswahl,
Abbruchbehandlung und Anzeige gehören zur Browseroberfläche. Keine Änderung
an Scan oder Buskommunikation.

Offline nach dem Bau:

```sh
python3 -B -m unittest -v tests.profibus.test_dp_recording tests.profibus.test_dp_identify tests.profibus.test_dp_diagnosis tests.native.test_rust_fdl
node --test tests/web/dp-diagnosis.test.cjs
node --test --test-name-pattern='SHA-256:' tests/web/dp-diagnosis-panel.test.cjs
MALLOC_ARENA_MAX=1 taskset -c 3 python3 -B -m benchmarks.bench_dp_recording
```

Messung Linux x86-64, Python 3.14.10, rustc 1.100.1, `-O -C codegen-units=1`.
Median aus vier Blöcken je Variante zu 2 000 vollständigen `Recording.encode`-
Aufrufen, Reihenfolge Python/Rust/Rust/Python zweimal. Gleiche synthetische
Doppelrunde mit drei Stationen, Vergleich der Zähler und Ausgabebytes vor
der Messung. Nur der Blockprüfer wechselt zwischen Python-Testreferenz
und Rust einschließlich FFI. Keine frühere Exportfunktion zum Vergleich.

| DU je Antwort | Python µs | Rust µs |
| --- | ---: | ---: |
| 6 Bytes, nur Standard | 7,54 | 10,65 |
| 11 Bytes, Bitmap und Kanal | 11,44 | 10,87 |
| 244 Bytes, 238 kurze Geräteblöcke | 244,64 | 17,54 |
| 244 Bytes, vier volle Bitmaps mit 234 Datenbytes | 123,30 | 15,67 |

Bei reiner Standarddiagnose ist die Übergabe langsamer. Gemessen ist die
Dateiaufbereitung im Speicher, nicht der Buszugriff, die Veröffentlichung,
ein SPS-Zyklus oder die Leistung auf dem Raspberry Pi.

## DP-Standarddiagnose

`dp_identify.py` und `dp_shadow.py` können unabhängig von `--rust-scan`
die Option `--rust-diagnosis` verwenden. Standardmäßig aus. Sie verlangt
`sentinel_dp_diagnosis_v1` aus der lokal gebauten Bibliothek. Fehlt das
Symbol, scheitert die explizite Auswahl vor der Adapteröffnung, auch
bei einer reinen Plananzeige. Diese prüft nur die Verfügbarkeit, keine
Geräte. Ohne diese Option bleibt die bisherige Bibliothek nutzbar.

Nach dem Bau ohne Netzwerk oder Geräte prüfen:

```sh
python3 -B -m unittest -v tests.profibus.test_dp_diagnosis tests.profibus.test_dp_identify tests.profibus.test_dp_shadow
python3 -B dp_identify.py examples/mischprofil.shadow.json \
  --replay examples/mischprofil.typabgleich.txt --rust-diagnosis
```

Der [historische Vergleich](PROFIBUS.md#gespeicherten-typabgleich-am-terminal-prüfen)
endet beim mitgelieferten Fehlerszenario absichtlich mit Code 1.
Die Python-Prüfung bleibt immer aktiv. Rust erhält die sechs Standardbytes
in den unteren 48 Bit eines Ganzzahlwerts und die geplante Masteradresse.
Es verwirft ungültige Identnummern, fehlendes Pflichtbit, Master-Sperre
und Fremdbindung. Identnummer und Zustandsklasse (anderes Muster,
ungebundenes Ausgangsmuster, eigenes Watchdog-Muster) müssen mit der
Python-Auswertung übereinstimmen. Eine Abweichung bricht den Versuch ab.
Keine alternative Freigabe: Weder Solltyp noch Phase, Hardwarezustand
oder Alter folgen allein aus der Klasse. Transport, FDL-Decoder,
STOP und Zeitgrenzen bleiben außerhalb des Rust-Aufrufs. Die
Python-Seite besitzt Abbruchsignal, STOP-Generation, monotone Prüfuhr
und den Zugriff auf den Adapter. Sie prüft die Freigabe nach der
Diagnoseauswertung und unmittelbar vor dem Protokolleintrag erneut.
Eine an Rust übergebene Momentaufnahme könnte Abbrüche während
dieser Schritte nicht erkennen. Auch eine passende Rust-Antwort
verlängert die Einrichtungsfrist nicht.

Lokale Kosten: `taskset -c 3 python3 -B -m benchmarks.bench_dp_diagnosis` nach
Build mit `-O -C codegen-units=1`, Linux x86-64, Python 3.14.10,
rustc 1.100.1. Jeweils zwei vollständige Typfenster aus denselben
synthetischen FDL-Objekten mit DP-API-Double, inklusive Anforderung
im Speicher (ohne Serialisierung oder Treiber), Decoder, Felderübergabe und Vergleich der Ergebnisse vor
der Messung. Median von sechs rotierenden Messblöcken, zweite Hälfte
umgekehrt, je Block abgerundet 4096 / Stationszahl Durchläufe pro Variante.

| Stationen | Bisheriger Decoder (µs) | Mit Rohabgleich (µs) | Rohabgleich + Rust (µs) |
|---:|---:|---:|---:|
| 1 | 3,45 | 7,45 | 9,41 |
| 3 | 9,94 | 21,89 | 28,35 |
| 32 | 99,85 | 228,91 | 294,08 |

Beide Zusatzprüfungen kosten Zeit. Die Rust-Variante dient als zweite
Auswertung, **nicht** als Beschleunigung. Die Diagnose liegt außerhalb
des zyklischen Scans. Keine pyprofibus-, UART-, Bus-, Pi- oder
Echtzeitmessung. 32 Stationen gelten nur für den Typabgleich, nicht
für den aktiven Nullversuch.

## Fester DP-Runner mit Nullausgängen

Nur im [Prüfbetrieb des V1-Runners](PROFIBUS.md#prüfbetrieb-mit-nullausgängen)
ist die Kombination `--shadow --rust-scan` vorgesehen. **Kein Offline-Aufruf:**
Auch Nullausgänge erfordern vorher eine gesonderte Freigabe am isolierten
Prüfstand. Die folgenden Tests und Messungen verwenden dagegen kein Gerät:

```sh
python3 -B -m unittest tests.native.test_rust_runner tests.profibus.test_runner_shadow tests.native.test_rust_scan
taskset -c 3 python3 -B -m benchmarks.bench_rust_runner
```

Die lokale Bibliothek wie [oben](#bauen-und-prüfen) bauen. Der feste
Runner lädt sie vor der Busöffnung. Er nutzt den vorhandenen ABI-Einstieg
`sentinel_bool_scan_v1` für zustandslose Anweisungen. Eine Station antwortet
pro Poll. Der Python-Adapter ordnet daher weiterhin sofort die einzelnen
Zwei-Byte-Antworten zu, liest das Wort Little Endian und prüft die Frische.
Im Unterschied zum Mischprofil liegt beim Scan schon ein Wörterbuch vor.
Es für einen zweiten Decoder wieder in Bytes zu packen ist nicht erforderlich.

Auch bei nativer Berechnung prüft die Python-CLI nach Adapterschluss
über `sentinel/services/console_output.py` die vollständige Ausgabe von Abschlussmeldung,
Kernwahl und Messreihe. Die [Wiederanlaufsperre](PROFIBUS.md#wiederanlaufsperre-des-festen-runners)
umfasst diesen Schritt. Die Prüfung betrifft die lokalen Python-Ausgabepuffer,
nicht den Scan oder die Datenübergabe an Rust.

Die Auswahlgrenze beträgt wie im Simulator 32 + 3 × Stationszahl
Anweisungswörter. Bei ausgewähltem Rust prüft die Runtime in STOP das
Nullbild, Stationsadresse + 1 mit gesetztem Bit 15 und bis zu sieben weitere
Bilder. Die Binärstellen der fortlaufenden Stationsnummer im Plan (ab 1)
bestimmen in jedem dieser Bilder, welche Stationen 65535 statt 0 erhalten.
So unterscheiden sich je zwei Stationen mindestens einmal an jedem Bit,
auch wenn beide beim ersten Muster I15 gesetzt hatten. Das ist eine
Stichprobe, kein Beweis für alle Kombinationen.

Ein Fehler beim Binden führt nicht zur Busöffnung. Während des Laufs gibt
es bei Fehlern keinen zweiten Scan mit Python. Eingänge, freigegebene
Buswörter (hier immer null), Zeitprüfung, STOP und Nullphase bleiben beim
gemeinsamen Runner. Auch die direkte Python-Schnittstelle `dp_runner.run`
lehnt einen vorgebundenen nativen Kern außerhalb des Prüfbetriebs ab.
Das ist keine Absicherung gegen fremden Code im selben Prozess.

### Lokale Messung des festen Runners

Linux x86-64, Python 3.14.10, rustc 1.100.1, optimierte lokale Bibliothek,
CPU 3. Median aus acht Blöcken mit wechselnder Reihenfolge, µs pro Runde.
Eine Zuweisung verknüpft zwei Eingänge mit AND und NOT. Die Messung
erzwingt Rust auch unter der automatischen Schwelle.

| Stationen / Zuweisungen | Automatik | Scan Python | Scan Rust | Speicherlauf Python | Speicherlauf Rust |
|---|---|---:|---:|---:|---:|
| 1 / 1 | Python | 1,82 | 2,64 | 5,18 | 5,96 |
| 1 / 6 | Python | 4,44 | 2,68 | 7,52 | 5,94 |
| 1 / 7 | Rust | 4,78 | 2,63 | 8,07 | 5,92 |
| 2 / 16 | Rust | 9,55 | 3,01 | 14,66 | 7,90 |
| 2 / 32 | Rust | 17,62 | 3,17 | 22,81 | 8,07 |
| 16 / 256 | Rust | 130,63 | 8,06 | 173,09 | 50,08 |

**Scan:** Nach dem Vergleich von 256 identischen Eingangsbildern je
Block 2.048 vollständige `Runtime.scan()`-Aufrufe inklusive Übergabe der
Wörter und Ergebnisrückgabe. **Speicherlauf:** Getrennte Messung von
`dp_runner.run` mit künstlicher Uhr, umgekehrter Antwortreihenfolge,
Eingangsdekodierung, Prüfungen, Aufzeichnung, Nullphase und STOP, geteilt
durch 256 Scans. Beide Spuren müssen übereinstimmen. Ohne Programm- und
Kernladung, Statusdatei, Berichtsausgabe, echte Wartezeit oder Transport.

Bei nur einer Zuweisung kostet Rust mehr Zeit. Bei sechs ist es hier bereits
schneller, obwohl die konservative Auswahl noch Python nutzt. Keine Aussage
über Pi, PROFIBUS-Durchsatz, mögliche Stationszahlen am Bus oder Echtzeit.

Die Tabelle beschreibt den Stand `f572b2e`. Die später ergänzten
[Abschluss- und Uhrprüfungen](PROFIBUS.md#abschluss-des-festen-runners)
bleiben in Python direkt an der Treibergrenze. Ein zusätzlicher
Rust-Aufruf würde dieselben Abfragen vor dem Schreiben nicht ersetzen.
Der Scan selbst ist unverändert. Die Prüfungen kosten Zeit: im separaten
A/B-Vergleich des Speicherlaufs mit `dp_runner.py` aus `f572b2e` gegenüber
der neuen Fassung stiegen die Medianwerte (µs/Runde) bei 2 Stationen und
32 Zuweisungen mit Python von 22,60 auf 24,10 und mit Rust von 8,06 auf
9,44. Bei 16/256 waren es 198,03 → 204,19 und 49,54 → 55,84. Dafür
wurden auf derselben CPU mit den Szenarien und dem Speicherbus aus
`benchmarks/bench_rust_runner.py` zehn Blöcke mit je 256 Scans in wechselnder
Reihenfolge verglichen, einschließlich Nullphase, ohne Statusdatei.

Die [Wiederanlaufsperre](PROFIBUS.md#wiederanlaufsperre-des-festen-runners)
liegt außerhalb des gemessenen Laufs. `sentinel/services/restart_lock.py` nutzt für beide
DP-CLIs dieselben lokalen Dateisystemoperationen mit getrennten Pfaden.
Die Entscheidung zum Aufheben gehört zum Python-Prozess, der Adapter,
Fehlerstatus und Abschlussausgabe verwaltet. Eine zweite Zustandsführung
im optionalen Scankern würde den Python-Betrieb nicht abdecken.

Die [Scan-Startabstände](PROFIBUS.md#scan-startabstände-im-bisherigen-lauf)
stammen für beide Kerne aus `runner_shadow.ScanTiming`. Die Zeit wird an
der Übergabe zum Scan erfasst, die Runde erst nach der Freigabeprüfung
gewertet. Der optionale Rust-Kern kennt weder die Wartezeit auf die
Eingänge noch die spätere Freigabe. Die wenigen Zähler bleiben deshalb im
aufrufenden Python-Adapter. Es gibt keine zweite Messung im Kern.

Zusatzkosten gegenüber `a09fd28` am gleichen lokalen Speicherbus wie oben:
zehn wechselnde Blöcke mit je 256 Scans, hier mit `publish=meldungen.append`
statt Dateizugriff. Median in µs pro Runde, vorher → nachher: bei 1/1
Python 5,80 → 6,37; bei 2/32 Python 24,53 → 24,88 und Rust 9,75 → 10,28;
bei 16/256 Python 184,27 → 185,03 und Rust 60,83 → 62,17. Die zusätzliche
Prüfung vor dem Scan und die erweiterte Meldung machen die hier gemessenen
Läufe etwas langsamer. Kein Vergleich von Pi- oder Buszeiten.

Der [V1-Zielvergleich](PROFIBUS.md#geladenes-v1-ziel) verwendet vor der
Busöffnung einmal `project_store.canonical_json` und `hashlib.sha256`, im
Browser einmal WebCrypto je gewählter Vorschau. Die CLI prüft bei der
Meldung weiterhin die Bindung an geladenen Text, Befehlsplan und Stationen.
Eine zweite Serialisierung im Rust-Kern würde weder den Python-Betrieb
abdecken noch Arbeit aus `Runtime.scan()` entfernen. Keine Änderung des
Scankerns, keine Beschleunigung behauptet.

Lokaler Vergleich mit `c0fbf24` am selben Speicherbus: je zehn wechselnde
Blöcke à 256 Scans, Median in µs pro Runde. Alt: Status direkt in eine
Liste. Neu: einmalige Bildung der Zielkennung pro Lauf und Prüfung bei
jeder Meldung, statt `atomic_status` Übergabe an dieselbe Art Liste.
Ohne Dateisystem und ohne Startmeldung vor Busöffnung: 1/1 Python
8,49 → 8,69; 2/32 Python 32,47 → 32,69 und Rust 13,43 → 13,96;
16/256 Python 270,25 → 269,98 und Rust 83,98 → 87,28. Überwiegend
Mehrkosten; die kleine Gegenbewegung bei Python ist kein belastbarer
Geschwindigkeitsgewinn.

Der [V1-Export](KANALZUORDNUNG.md#v1-datei-aus-dem-ram-exportieren) in
`runner_service.py` verwendet außerhalb des Scanpfads den vorhandenen
Übersetzer und Decoder. V1 und Mischprofil teilen die Linux-Dateiprüfung
in `project_versions._export_new`. Eine zweite Parser- oder Dateischnittstelle
im Rust-Kern ist dafür nicht nötig. Beide Scanpfade lesen dasselbe V1-Ziel.

Der [Vergleich mit der DP-Meldung](KANALZUORDNUNG.md#ram-ziel-mit-einer-lokalen-dp-meldung-vergleichen)
prüft die RAM-Bytes wie der V1-Export. Für die einmalige Datei- und
Altersprüfung nutzt die Konsole denselben Python-Leser wie der Simulator.
So gelten dieselben Grenzen auch für fehlerhafte Stationsdaten und Zeitangaben,
ohne einen zweiten Statusparser oder eine zusätzliche ABI im Scankern.

Dieselbe Bindung prüft auch den [optionalen Sollwert](PROFIBUS.md#v1-ziel-vor-dem-start-prüfen).
Laden, Port- und Statuspfad, Abbruchprüfung und der an die STOP-Generation
gebundene RUN-Wechsel bleiben im Python-Aufrufer: Sie müssen schon vor
dem ersten Scan und auch im Nullbetrieb ohne ST greifen. Die Sperre in
`Runtime.set_mode()` schützt nur Moduswechsel gegeneinander. Sie ersetzt
nicht die externe Synchronisation von Programm und Prozessabbild.

Vergleich mit `185b550`, lokal x86-64, CPU 3, zehn Blöcke in wechselnder
Reihenfolge. Median in µs pro Runde. Eingaben aus `benchmarks.bench_rust_runner.scenario`;
je Block 2048 vollständige `Runtime.scan()` mit Wortübergabe und separat
256 Runden `dp_runner.run()` mit `_MemoryBus`, Aufzeichnung, Status in
einer Liste und STOP. Beide Läufe bilden einmal den Zielhash, nur neu
mit Sollwertvergleich und gebundenem Ziel. Ohne Datei- oder Portzugriff.

| Stationen / Zuweisungen | Kern | Scan alt → neu | Speicherlauf alt → neu |
| --- | --- | ---: | ---: |
| 1 / 1 | Python | 2,71 → 2,69 | 9,80 → 10,16 |
| 2 / 32 | Python | 25,52 → 25,69 | 36,80 → 37,67 |
| 2 / 32 | Rust | 4,51 → 4,51 | 15,37 → 15,84 |
| 16 / 256 | Python | 184,85 → 185,71 | 268,22 → 272,33 |
| 16 / 256 | Rust | 11,20 → 11,14 | 92,60 → 96,11 |

Der Scan selbst ist unverändert. Der gebundene Speicherlauf war hier
durchweg langsamer. Keine Aussage zu Pi, Buslaufzeit oder Echtzeit.

### Startbildprüfung im festen Runner

Die [Startbildprüfung](PROFIBUS.md#startbild-des-festen-runners)
verwendet `Runtime.confirms_start()` auch beim Mischprofil. Die gehaltenen
Wörter, die STOP-Generation, der Scanzähler und die Beobachtung gehören
dem Python-Kern. Der Python-Adapter kennt zusätzlich den Öffnungszeitpunkt,
die Zielbindung und den Stand der ersten Antwortrunde. Die Prüfung liest
diese Zustände ohne zweiten Scan und ohne neue FFI-Schnittstelle.
`Runtime.scan()` und die Rust-Auswertung selbst sind unverändert.

Vergleich mit `11c6a2c`, je Feld **vorher → jetzt**, µs pro Runde.
Der Speicherlauf enthält die zusätzliche Prüfung während der Synchronisation,
aber weder die CLI noch das Öffnen des Adapters. Der getrennte Scanwert
zeigt auch die Streuung bei unverändertem Berechnungspfad.

| Stationen / Zuweisungen | Scan Python | Scan Rust | Speicherlauf Python | Speicherlauf Rust |
|---|---:|---:|---:|---:|
| 1 / 1 | 2,34 → 2,44 | 3,71 → 3,84 | 8,78 → 9,19 | 10,43 → 10,90 |
| 1 / 6 | 5,73 → 5,81 | 3,81 → 3,91 | 12,16 → 12,91 | 10,47 → 10,93 |
| 1 / 7 | 6,41 → 6,58 | 3,88 → 4,00 | 12,79 → 13,58 | 10,41 → 11,05 |
| 2 / 16 | 14,62 → 13,01 | 4,45 → 4,58 | 23,09 → 23,53 | 14,84 → 14,81 |
| 2 / 32 | 22,84 → 23,34 | 4,70 → 4,79 | 32,37 → 33,56 | 14,18 → 14,95 |
| 16 / 256 | 185,68 → 179,16 | 12,29 → 12,71 | 266,73 → 260,36 | 82,95 → 87,69 |

Zwei getrennte Kopien mit jeweils lokal gebauter Bibliothek
(`-O -C codegen-units=1`), Linux x86-64, Python 3.14.10, rustc 1.100.1.
In der Reihenfolge alt, neu, neu, alt jeweils
`MALLOC_ARENA_MAX=1 taskset -c 3 python3 -B -m benchmarks.bench_rust_runner`.
Pro Stand Mittel der beiden ausgegebenen Mediane; Blockgrößen, komplette
Scans mit Datenübergabe und 256-Runden-Läufe wie oben. Rust jeweils
erzwungen. Zehn der zwölf Speicherlaufwerte stiegen. Im ersten einfachen
Vorher-/Nachher-Durchgang stiegen alle zwölf. Kein Beleg für eine
Beschleunigung durch die Startprüfung oder für reale Buszeiten.

### STOP-Nachweis im festen Runner

Der [Abschluss des festen Runners](PROFIBUS.md#abschluss-des-festen-runners)
prüft den **gehaltenen** Zustand, nicht die letzte Rückgabe aus der
Rust-Bibliothek. `Runtime.confirms_stop()` vergleicht den neuen STOP,
das vollständige Null-Sollabbild und nach einem Scan auch die zuletzt
übernommenen Eingänge. Das gilt ebenfalls im reinen Nullbetrieb mit
STOP-Takten. Eine zuvor berechnete Eins im Prüfprotokoll ist kein Fehler:
Die stationären Sollwörter im Kern müssen erst nach STOP sämtlich null sein.

Die Referenz auf das letzte vollständige Eingangsbild, der Adapter,
die Zeitgrenzen und die Sperre gehören in diesem Pfad Python. Eine
zweite Kopie in Rust könnte den Zustand dieser Objekte nicht bestätigen.
Deshalb keine neue ABI und kein weiterer Aufruf von `Runtime.scan()`.
Das gilt auch für den expliziten Prüfbetrieb mit nativem Kern.

Der Speicherlauf in `benchmarks/bench_rust_runner.py` enthält die
Abschlussprüfung einschließlich der Nullpolls mit synthetischer Uhr.
Der separat gemessene komplette Scan mit Datenübergabe enthält diese
Prüfung nicht. Beide Messungen schließen das Öffnen des Adapters,
Statusdatei, Terminalausgabe und Sperrdatei aus.

Vergleich mit `5c0a20a` in zwei isolierten Kopien, je Feld **vorher → jetzt**
in µs pro Runde. Linux x86-64, Python 3.14.10, rustc 1.100.1, jeweils
lokal gebaut mit `-O -C codegen-units=1`. In der Reihenfolge alt, neu,
neu, alt jeweils
`MALLOC_ARENA_MAX=1 taskset -c 3 python3 -B -m benchmarks.bench_rust_runner`.
Pro Stand Mittel der beiden ausgegebenen Mediane aus jeweils acht Blöcken
mit 2 048 Einzel-Scans bzw. 256 Runden im Speicherlauf. Rust erzwungen.

| Stationen / Zuweisungen | Scan Python | Scan Rust | Speicherlauf Python | Speicherlauf Rust |
|---|---:|---:|---:|---:|
| 1 / 1 | 2,45 → 2,57 | 3,83 → 3,96 | 9,20 → 11,36 | 10,93 → 13,41 |
| 1 / 6 | 6,03 → 6,17 | 4,00 → 4,09 | 13,05 → 15,22 | 11,17 → 13,49 |
| 1 / 7 | 6,62 → 6,82 | 4,15 → 4,12 | 13,75 → 16,27 | 11,19 → 13,51 |
| 2 / 16 | 12,97 → 13,41 | 4,58 → 4,75 | 22,99 → 26,24 | 14,72 → 17,70 |
| 2 / 32 | 23,99 → 24,48 | 4,87 → 5,02 | 34,23 → 37,80 | 15,25 → 18,01 |
| 16 / 256 | 176,78 → 180,20 | 12,38 → 12,23 | 251,63 → 261,68 | 87,53 → 95,67 |

Alle zwölf Speicherlaufwerte stiegen. Die Kosten der Nullphase sind hier
auf 256 Runden verteilt, nicht Teil jedes RUN-Scans. Die Schwankungen
beim unveränderten Einzel-Scan sind kein Nachweis einer Beschleunigung.
Keine Messung am Pi, am realen Bus oder unter Echtzeitbedingungen.

### RUN-Übernahme im festen Runner

Die [Prüfung der RUN-Runden](PROFIBUS.md#scan-fristen-und-fehler-in-der-dp-cli)
verwendet `Runtime.confirms_words()` und `Runtime.confirms_run_at()`.
Der Rust-Kern kann die Berechnung im Prüfbetrieb übernehmen, nicht aber
bestätigen, ob Python nach der Rückgabe das richtige Prozessabbild
gespeichert hat. Der Adapter hält deshalb unabhängig vom Kern die
vollständigen Eingangswörter **der letzten Runde**, eine Sollwertkopie,
die Rundennummer und den Zeitstempel. `Runtime.holds_run_image()` vergleicht
diese Referenz nach den Uhr- und Abbruchabfragen direkt mit dem gehaltenen
Zustand. Kein weiterer Scan und keine neue FFI. Die Freigabe realer
Ausgänge mit nativem Kern bleibt gesperrt.

Offline mit lokal gebauter Bibliothek und Speicherbus:

```sh
python3 -B -m unittest -v tests.profibus.test_dp_runner tests.profibus.test_runner_shutdown \
  tests.profibus.test_runner_target tests.profibus.test_runner_shadow \
  tests.native.test_rust_runner tests.profibus.test_hardware_report
```

Vergleich mit `b689e2c`, je Feld **vorher → jetzt**, µs pro Runde.
Linux x86-64, Python 3.14.10 und rustc 1.100.1, zwei getrennte Kopien mit
jeweils lokal gebauter Bibliothek (`-O -C codegen-units=1`). Wie beim
[STOP-Nachweis](#stop-nachweis-im-festen-runner) je Stand Mittel der beiden
ausgegebenen Mediane in der Reihenfolge alt, neu, neu, alt:
`MALLOC_ARENA_MAX=1 taskset -c 3 python3 -B -m benchmarks.bench_rust_runner`.
Der Einzel-Scan enthält die Datenübergabe. Der Speicherlauf enthält zusätzlich
die Rundennachweise, die Prüfspur und den Nullabschluss, aber **keinen**
Nichtnull-Schreibversuch und keine CLI. Rust jeweils erzwungen.

| Stationen / Zuweisungen | Scan Python | Scan Rust | Speicherlauf Python | Speicherlauf Rust |
|---|---:|---:|---:|---:|
| 1 / 1 | 1,81 → 1,82 | 2,84 → 2,88 | 8,19 → 15,86 | 9,49 → 18,41 |
| 1 / 6 | 4,40 → 4,42 | 2,94 → 2,96 | 10,91 → 19,41 | 9,68 → 18,30 |
| 1 / 7 | 4,88 → 4,96 | 2,95 → 2,96 | 11,53 → 19,58 | 9,66 → 18,34 |
| 2 / 16 | 9,66 → 9,80 | 3,43 → 3,46 | 18,84 → 29,97 | 12,57 → 23,94 |
| 2 / 32 | 17,69 → 17,74 | 3,65 → 3,68 | 27,18 → 38,55 | 13,12 → 23,95 |
| 16 / 256 | 130,76 → 134,29 | 8,95 → 8,93 | 189,95 → 217,23 | 68,09 → 90,66 |

Die zusätzliche Kontrolle verteuerte alle zwölf Speicherläufe. Bei nur
einer Zuweisung war Python auch mit der Prüfung schneller als Rust.
Bei 16 Stationen und 256 Zuweisungen blieb der Speicherlauf mit Rust
schneller als der mit Python. Keine Änderung der Berechnung in
`Runtime.scan()`, kein Nachweis für Pi, reale Buszeiten oder Echtzeit.

## DP-Eingangsabbild und BOOL in einem Aufruf

Im [Mischprofil](PROFIBUS.md#32-eingänge-offline-nachrechnen) prüft
`Plan` zuerst, dass es zu jeder geplanten Adresse genau eine Antwort
mit der richtigen Bytezahl gibt. Nur die Nutzdaten gelangen in
Stationsreihenfolge zum Kern. Typ 23 hat zwei Eingangsbytes und ein
16-Bit-Sollwort, Typ 21 vier Eingangsbytes und **keine Ausgänge**.
`rust/scan_dp.rs` liest Little Endian, prüft die Operandenbreiten und
Schreiber und wertet die Anweisungen mit demselben BOOL-Kern aus.
Erst bei Erfolg übergibt Rust die beiden Wortabbilder zusammen.
Die Python-Brücke verwirft Sollwerte außerhalb der zulässigen Breite;
`Runtime.scan()` prüft die Eingänge und vor der Übernahme die
STOP-Generation. Der Verlauf erhält eine Kopie der übernommenen
Eingänge statt einer zweiten Dekodierung. Kein Zugriff auf den Adapter.

Die automatische Schwelle bleibt `32 + 3 × Stationszahl` Schritte.
Fehlt bei einer sonst kompatiblen Bibliothek `sentinel_dp_scan_v1`,
bildet Python wie zuvor die Eingangswörter und Rust kann den
BOOL-Teil übernehmen. Bei einer fehlerhaften Auswertung erfolgt **kein**
zweiter Versuch. Auch nach STOP während der Eingangsübernahme ist für
einen neuen Lauf eine neue Profilprüfung nötig.

### Lokaler Vergleich mit demselben Prozessabbild

Nach dem Bauen in einer separaten Arbeitskopie ohne laufende Dienste:

```sh
python3 -B -m unittest tests.native.test_rust_dp tests.profibus.test_dp_profile tests.profibus.test_dp_shadow tests.projects.test_profile_console
MALLOC_ARENA_MAX=1 taskset -c 3 python3 -B -m benchmarks.bench_rust_dp
```

Der zweite Befehl setzt einen verfügbaren logischen CPU-Kern 3 voraus.
Messung auf x86-64, Python 3.14.10 und rustc 1.100.1, optimierter Build mit
`-C codegen-units=1`. Median in µs pro `ProfileScan.evaluate()` einschließlich
vollständigem `Runtime.scan()`, Übergabe und Eingangs-/Sollwörtern für den
Verlauf. Vorher 256 Eingangsbilder abgeglichen, dann acht Blöcke zu je
2.048 Aufrufen je Variante in wechselnder Reihenfolge. Die zweite Spalte
mit Rust-Kern und doppelter Dekodierung stellt den früheren Ablauf mit
dem heutigen Code nach, nicht die Laufzeit eines alten Binärstands.

| Stationen / Zuweisungen | Python | Rust, Python dekodiert zweimal | Rust, Python dekodiert einmal | Rust, gemeinsame Dekodierung und Rechnung |
|---|---:|---:|---:|---:|
| 3 / 1 | 4,06 | 7,01 | 5,86 | 6,13 |
| 3 / 32 | 11,65 | 7,58 | 6,24 | 6,49 |
| 16 / 128 | 39,79 | 16,98 | 13,69 | 13,77 |
| 32 / 256 | 74,65 | 27,92 | 21,26 | 21,35 |

Der Gewinn gegenüber dem früheren Rust-Ablauf liegt hier im Wegfall
der zweiten Dekodierung. Gegenüber **einmaliger** Python-Dekodierung
war der kombinierte Rust-Pfad mit seinen zusätzlichen Prüfungen in
diesem Lauf leicht langsamer. Für eine Zuweisung ist Python schneller;
nur der Vergleich erzwingt dafür Rust. Mehr als drei Stationen sind
ausschließlich Offline-Fälle. Ohne Wartezeiten, Bus, Aufzeichnungsspeicher
oder Bedienoberfläche; kein Beleg für Pi-, Bus- oder Echtzeitleistung.

## Was pro Scan passiert

- Direkte und symbolische Eingänge, Konstanten, NOT, AND, XOR, OR und
  Bitzuweisungen nutzen ab `32 + 3 × Stationszahl` Schritten Rust. Jede
  Zuweisung zählt zusätzlich zu den Operanden und Operatoren einen Schritt.
  Die Schwelle ist eine Heuristik für Kopier- und Aufrufkosten.
- Reine BOOL-Merker einschließlich STRUCT-Feldern und RETAIN erhöhen die
  Schwelle um `16 + Anzahl der Merker`. Rust arbeitet pro Scan auf einer Kopie
  mit bis zu 256 BOOL-Werten. Ein Lesezugriff sieht frühere Zuweisungen
  desselben Scans. Erst nach der abschließenden Modusprüfung übernimmt die
  Runtime Merker und Ausgangsbild zusammen. STOP setzt flüchtige Werte auf
  den Initialwert und erhält nur die bereits übernommenen RETAIN-Werte.
  Checkpoint und Wiederherstellung bleiben in Python, unverändertes Dateiformat.
- KOP erfasst pro Kontakt den Eingang und den Stromfluss, auch nach einer
  Unterbrechung, sowie pro Abschnitt die Verknüpfung aller Zweigenden.
  Ab `112 + 2 × Stationszahl` solchen Werten (maximal 2304) läuft der Plan
  in Rust. FUP nutzt Rust ab `52 + 2 × Stationszahl` Blöcken (maximal 64).
  Die Berechnung folgt den Leitungen, die Anzeige der gespeicherten
  Blockreihenfolge. Die Anzeige liest keine neuen Eingänge.
- Eigene BOOL-Funktionen und Funktionsbausteine (auch eingebettete Bibliotheken)
  übersetzt `sentinel/native/rust_pou.py` aus den bereits geprüften Anweisungen. Jede Funktion
  beginnt mit ihren Initialwerten. Jede FB-Instanz hat eigenen Speicher.
  Für Hauptmerker, Instanzen und temporäre Funktionsaufrufe zusammen gibt
  es maximal 1024 BOOL-Zellen im nativen Aufrufplan. Ab
  `48 + 3 × Stationszahl + Zellenzahl` übersetzten Schritten wird Rust
  verwendet. Passt der Plan nicht in den Speicher oder das Schrittbudget,
  bleibt das gesamte gültige Programm in Python. Die ST-Grenzen ändern sich nicht.
- TON, TOF, TP, CTU, CTD, R_TRIG und F_TRIG können in einem Scan mit
  BOOL-Zuweisungen, Merkern, STRUCT und RETAIN zusammenarbeiten. Der Plan
  braucht mindestens `56 + 2 × Stationszahl` Wörter einschließlich Aufrufdaten
  und höchstens 65.536 Wörter. Vor einem Aufruf liest das Programm noch den
  bisherigen Q-Wert, danach den neu berechneten. Alle bis zu 64 Instanzen
  verwenden denselben Zeitstempel in ns. ET zählt volle Millisekunden ab dem
  Startzeitpunkt. Für künstliche Zeiten jenseits von 2⁶⁴−1 ns wählt die
  Runtime vor der Auswertung Python, statt den Zeitstempel abzuschneiden.
  STOP setzt Startzeiten, Flankenspeicher und Zähler zurück, nicht RETAIN.
- [STD.SCALE_U16](ANALOGWERTE.md) und [STD.PID_U16](PID.md) nutzen einen
  gemeinsamen Plan mit BOOL-Ausdrücken, Merkern, STRUCT und RETAIN ab
  `64 + 2 × Stationszahl` Planwörtern (maximal 65.536). Bis zu 64 Aufrufe,
  je drei BOOL-Statusplätze und 25 Zustandsbytes. Die Skalierung rundet
  Halbschritte auch bei fallenden Kennlinien aufwärts. Die PID-Rechnung
  verwendet vorzeichenbehaftete 64-Bit-Ganzzahlen. Wie in Python muss
  EN nach STOP oder Fehler zuerst FALSE sein; bei ungültiger Messung
  oder mehr als drei Abtastperioden seit der letzten Berechnung bleibt
  der aktive Regler bis zum Rücksetzen gesperrt. Kein Nachholen von Schritten.
  Reglerzustände sind nicht remanent. Zeiten jenseits von 2⁶⁴−1 ns
  wechseln vor der Auswertung mit dem letzten Zustand zu Python.
- Ein ST-Programm darf Skalierer und PID auch mit den sieben Standard-FBs
  kombinieren. Die Auswahlgrenze bleibt bei `64 + 2 × Stationszahl`
  Planwörtern. Maximal 64 Bausteine **zusammen**, ein Zeitstempel und nur
  eine Übergabe an Rust pro Scan. Zwei zusätzliche Maskenwörter markieren
  Standard-FBs in Aufrufreihenfolge. So kann z. B. PID.EN den bisherigen
  Wert von CTD.Q vor dem Zähleraufruf lesen. Ein Analogwert darf dagegen
  erst nach seinem Bausteinaufruf verwendet werden. Die zweite Hilfszelle
  enthält R bzw. LD. Die Ausgabe eines ganzen Wortes bleibt Skalierer und
  Regler vorbehalten. Der Prüfstand unterstützt diese Programme nicht.
- Eigene BOOL-Funktionen und FBs können gemeinsam mit den sieben Standard-FBs
  in einem Rust-Aufruf laufen. Beispiel: [Zeitfreigabe](../examples/zeitfreigabe.json).
  Ab `38 + 2 × Stationszahl` Planwörtern, maximal 65.536, mit insgesamt
  höchstens 1024 BOOL-Zellen für Hauptprogramm, private Instanzen,
  Standard-Q und temporäre Funktionswerte. Hinzu kommen zwei Hilfszellen
  und je Standard-FB 13 Zustandsbytes. Die Standard-FBs behalten ihre
  Position in der Ausführungsfolge. Funktionswerte verschiedener Pins
  bleiben bis zum gemeinsamen Aufruf getrennt. Temporäre Zellen werden
  nicht in den nächsten Scan übernommen. Ein Fehler oder STOP verwirft
  das gesamte begonnene Abbild, nicht nur den letzten Baustein.
- Eigene BOOL-Funktionen und FBs mit Analogbausteinen und optionalen
  Standard-FBs: [Reglermeldung](../examples/reglermeldung.json). Die ersten
  1024 BOOL-Zellen stehen maximal für Merker, private Instanzen und
  temporäre Funktionswerte zur Verfügung. Das erste Planwort gibt die
  Anzahl dauerhafter Zellen an. Danach folgt der gemischte Analogplan
  mit beiden Maskenwörtern (auch ohne Standard-FBs). Zusätzlich zwei
  Hilfszellen sowie je Standard- oder Analogaufruf drei BOOL-Zellen
  und ein 25-Byte-Datensatz. Automatische Auswahl ab
  `42 + 2 × Stationszahl` Planwörtern, maximal 65.536. Aufrufreihenfolge,
  Reglerfreigabe und STOP-Verhalten bleiben gleich.
- Unterhalb der jeweiligen Auswahlgrenze oder bei zu großen nativen
  Plänen läuft das Programm vollständig in Python. Für SFC gibt es keine
  Mindestgröße.
  Ein Projektwechsel verwirft den bisherigen Code. Direkte Runtime-Nutzer
  müssen Änderungen und Scans wie bisher extern synchronisieren.
- Python prüft Eingänge und Zeit. Rust rechnet mit separaten Puffern, höchstens
  125 Stationen, 65.536 Schritten und 256 Schritten pro Ausdruck. Der letzte
  Schreibzugriff pro Bit gewinnt. Nur vollständige Ergebnisse werden kopiert.
  Der Simulator prüft Modus und STOP-Generation vor der Übernahme.
  Ein Fehlercode der Bibliothek führt zu Scanfehler und STOP, nicht zur
  erneuten Ausführung in Python. Ein Prozessabsturz wird dadurch nicht abgefangen.

## Ausgangsabbild vor der Übernahme prüfen

Für Dictionary-Ergebnisse prüft `Runtime._native_outputs()` die endgültige
Worttabelle nach dem Rückweg aus dem nativen Adapter. Bei
[geordneten BOOL-Ausgangswörtern](#geordnete-bool-ausgangswörter)
prüft die Runtime die Wörter direkt vor dem Aufbau der Tabelle.
Ein erfolgreicher Bibliotheksaufruf
allein reicht nicht: Ein 32-Bit-Puffer kann z. B. auch 65536 enthalten.
Die Prüfung bleibt an dieser Stelle in Python, weil erst dort die
Zuordnung zu Stationsadressen, die Python-Typen und das vollständige
Ergebnis einschließlich der SFC-Tabellenauswahl vorliegen. Eine Prüfung
ausschließlich vor der Rückgabe aus Rust würde diesen Schritt auslassen.

- Genau ein Eintrag pro konfigurierter Station, auch für unbenutzte
  Stationen. Schlüssel und Werte müssen echte `int` sein, kein `bool`
  oder `float`. Die Runtime prüft eine eigene Kopie. Weder der Adapter
  noch der Aufrufer erhält das übernommene Ausgangs-Dictionary.
- Sollwörter liegen zwischen 0 und 65535. Eine reine Eingangsstation im
  Mischprofil muss im internen Abbild den Wert 0 liefern. Die bisherige
  separate Kontrolle im DP-Adapter vor der Projektion bleibt bestehen.
- Bei ungültigem Bild im Scan: `ScanError`, STOP, alle Sollausgänge null,
  kein zweiter Versuch in Python. Die bisherigen Eingänge und übernommenen
  RETAIN-Werte bleiben erhalten. Flüchtige Zustände werden wie bei STOP
  zurückgesetzt. Weder neue Schrittfolge noch Stromfluss oder Scanzähler
  werden übernommen. Die Modus- und STOP-Prüfung bleibt vor der Übernahme.
- Auch das Nullbild und die DP-Prüfmuster bei der Kernwahl in STOP
  durchlaufen die Typ- und Bereichsprüfung vor dem Vergleich mit Python.
  Beispielsweise wäre `{True: 0} == {1: 0}` sonst wahr.

Die reine Typ- und Bereichsprüfung erkennt **keine logisch falschen,
formal gültigen Wörter**. SFC vergleicht deshalb zusätzlich Aktion
und Folgeschritt mit dem Plan.
Sie ersetzt weder den Referenzvergleich noch einen Rückmeldekontakt.
Die lokale Bibliothek bleibt vertrauenswürdig vorausgesetzt; gegen
Speicherfehler oder einen nativen Prozessabsturz schützt die Prüfung nicht.

Nach dem [lokalen Bau](#bauen-und-prüfen) ohne Server oder Geräte prüfen:

```sh
python3 -B -m unittest -v tests.native.test_rust_scan tests.native.test_rust_dp tests.native.test_rust_runner
```

`test_overflow_after_successful_ffi_discards_even_retain` setzt im
Test nach der erfolgreichen nativen Berechnung den Wert 65536 ein.
Beim ersten Scan (`S5.I0 = 1`) wird `M = TRUE` übernommen. Beim zweiten
(`S5.I0 = 0`) bleibt nach dem Fehler `M = TRUE`, das letzte Eingangswort
ist 1, QW ist 0 und der Scanzähler bleibt bei 1. Erst ein ausdrückliches
RUN lässt den nächsten gültigen Scan `M = FALSE` übernehmen. Der Fehler
ist künstlich eingefügt, kein Nachweis eines Rust-Rechenfehlers.

### Aufwand der Ausgangsprüfung

Die SFC-Zahlen in dieser Reihe betreffen den Zwischenstand `a1f7051`
mit vollständigem Wortdurchlauf in RUN. Die aktuellen Werte stehen
unter [Laufzeiten mit geprüften Schrittbildern](#laufzeiten-mit-geprüften-schrittbildern).

Lokaler Vergleich vor und nach der Änderung, vollständige
`Runtime.scan()`-Aufrufe einschließlich Datenübergabe, ohne `state()`
im Messfenster. Zwei getrennte Arbeitskopien mit identischen Dateien,
nur `runtime.py` zuerst aus `dfe1d25`, dann mit der Prüfung. Gleiche
optimierte Bibliothek (`-O -C codegen-units=1`), Linux x86-64, Python
3.14.10, rustc 1.100.1, CPU 3. Je Variante 256 Kontrollbilder vor
der Messung. Median in µs pro Scan aus sechs abwechselnden Blöcken
(ST/KOP/FUP, je mindestens 512 Scans) bzw. acht rotierenden Blöcken
(SFC, je 4096 Scans). Die native Wahl ist hier auch für kleine Fälle
erzwungen; SFC verwendet die in STOP mit Rust erstellte Tabelle.

| Programm | Stationen | Python alt → neu | Nativ gebunden alt → neu |
|---|---:|---:|---:|
| 1 BOOL-Ausdruck | 2 | 2,32 → 2,24 | 2,72 → 3,01 |
| 16 BOOL-Ausdrücke | 2 | 15,95 → 16,08 | 2,95 → 3,29 |
| 256 BOOL-Ausdrücke | 16 | 239,00 → 240,08 | 9,65 → 10,91 |
| 204 direkte Bitkopien | 125 | 49,26 → 49,25 | 22,07 → 29,14 |
| 16 RETAIN-Merker und eine Ausgabe | 1 | 13,45 → 13,51 | 3,79 → 4,24 |
| KOP, 1024 Kontakte | 1 | 73,33 → 75,30 | 17,68 → 18,11 |
| FUP, 64 Blöcke | 1 | 4,54 → 4,20 | 3,42 → 3,75 |
| SFC, 32 Schritte | 1 | 1,27 → 1,29 | 1,11 → 1,38 |
| SFC, 32 Schritte | 125 | 16,18 → 16,24 | 14,73 → 22,35 |

Die Zusatzprüfung macht alle gemessenen nativen Fälle langsamer als
zuvor. Größere BOOL- und KOP-Programme bleiben deutlich schneller als
Python. Bei SFC übersteigt der neue Aufwand in beiden Fällen den zuvor
gemessenen Tabellenvorteil. Unterschiede im unveränderten Python-Pfad
zeigen die Messstreuung. Keine Pi-, Bus- oder Echtzeitaussage.

Zum Nachmessen in jeder Kopie aus dem Projektverzeichnis:

```sh
MALLOC_ARENA_MAX=1 taskset -c 3 python3 -B - <<'PY'
import benchmarks.bench_rust_scan as b
from benchmarks.bench_rust_sfc import compare
from sentinel.native.rust_scan import RustScan
rust = RustScan(force=True)
for n in (1, 16, 256):
    b.scenario(n, rust)
b.scenario(204, rust, stations=125)
b.memory_scenario(16, rust)
b.flow_scenario("KOP", 1024, rust, display=False)
b.flow_scenario("FUP", 64, rust, display=False)
for stations in (1, 125):
    compare(32, stations, rust)
PY
```

Bei SFC zeigt die erste der vier Zeitspalten die Python-Referenz,
die letzte die mit Rust vorbereitete Tabelle.

### Geordnete BOOL-Ausgangswörter

Bei **8 bis 125 Stationen** mit je 16 Ausgangsbits kann die Runtime
das Ausgangs-Dictionary eines zustandslosen BOOL-Programms direkt aus
dem Rust-Puffer aufbauen. Voraussetzung ist, dass die bestehende
Kernwahl überhaupt Rust auswählt. Der Aufruf und die ABI von
`sentinel_bool_scan_v1` bleiben gleich.

1. Beim Binden in STOP müssen Programm und Adressfolge von
   `runtime._WordScan` **dieselben Tupel** sein wie in der Runtime.
   Es gilt die konfigurierte Reihenfolge, nicht die numerische Sortierung
   der Adressen oder die Reihenfolge der Eingangsdaten. Nullbild und
   gegebenenfalls DP-Prüfmuster werden weiterhin mit Python verglichen.
2. In RUN erhält der Auswerter eine private Eingangskopie.
   `sentinel/native/rust_scan.py` kopiert nach erfolgreichem Rust-Aufruf den typisierten
   Ausgangspuffer als unveränderliche Bytes. Die Runtime akzeptiert
   genau vier Bytes je Station. `struct.unpack` mit `=…I` liest **alle**
   Wörter als vorzeichenlose 32-Bit-Zahlen in nativer Bytefolge.
   Schon ein Wert über 65535 verwirft den gesamten Scan. Kein Abschneiden
   auf 16 Bit. Die Schlüssel stammen nur aus dem geprüften Adresstupel.
3. Damit entfällt die bisherige zweite Prüfung aller Schlüssel und Werte
   eines vom Adapter gelieferten Dictionarys. Das neu erstellte Abbild
   bleibt privat. Der Aufrufer erhält wie bisher eine eigene Kopie.
   Die Schlussprüfung auf Modus und STOP-Generation bleibt vor der Übernahme.
   Bei Fehler STOP und Q = 0, kein erneuter Scan in Python.

Die Auswertung selbst bleibt in Rust. Die Prüfung nach dem Sprachwechsel
gehört zur Übernahme in Python; sie muss auch einen nach dem nativen Aufruf
beschädigten Puffer erkennen. Keine weitere native Funktion dafür.
Für kleinere Programme mit weniger Stationen, Merker, Bausteine, Grafik
und fremde Dictionary-Adapter gilt diese Abkürzung nicht. Auch beim
Mischprofil bleibt die stationsspezifische Prüfung erhalten, selbst
wenn ein älterer Adapter ohne `compile_profile` einen Wortplan liefert.

**Offline prüfen** nach dem [lokalen Bau](#bauen-und-prüfen):

```sh
python3 -B -m unittest tests.native.test_word_scan tests.native.test_rust_scan tests.core.test_scan_core tests.native.test_rust_runner tests.native.test_rust_dp
MALLOC_ARENA_MAX=1 taskset -c 3 python3 -B -m benchmarks.bench_word_scan
```

`tests/native/test_word_scan.py` prüft unter anderem die Grenze 7/8, alle 125 Stationen
in umgekehrter Adressreihenfolge, fehlerhafte Länge und Typen, 65536
an jeder von acht Positionen, Fehler nach erfolgreichem Bibliotheksaufruf,
STOP mit sofortigem RUN und den festen Null-Runner am Speicherbus.
Zusätzlich im Vergleich zum alten Stand: alle 65.536 Eingangswörter je
Station bei acht Stationen sowie zweimal 1.024 Bilder mit 125 Stationen.
Alle 256 Runden STOP und wieder RUN. Rückgabewörter und Stationsbilder
einschließlich STOP waren bytegleich.

**Lokale Kosten.** A = `18fe213`, B = mit geordneter Übergabe.
Zwei isolierte Kopien von `6464ca9` mit demselben `bench_word_scan.py`
und derselben lokal gebauten Bibliothek (`-O -C codegen-units=1`); nur
`runtime.py` und `rust_scan.py` in A durch den Stand aus `18fe213` ersetzen.
Damals lagen die Module im Hauptverzeichnis. Beim Messbefehl oben deshalb
`bench_word_scan.py` statt `-m benchmarks.bench_word_scan` verwenden.
Linux x86-64, Python 3.14.10, rustc 1.100.1, CPU 3. Reihenfolge A, B, B, A,
jeweils in getrennten Prozessen.

Je Fall 256 Kontrollbilder, danach zehn Blöcke mit abwechselnder
Reihenfolge Python/Rust und jeweils `max(512, 65536 // Zuweisungen)`
Scans pro Kern. Gemessen wird der vollständige Aufruf `Runtime.scan()`
mit identischen Eingangsbildern, vorgegebenem `now_ns`, allen Übergaben
und der Rückgabekopie. Kein `state()`, keine Bindung im Messfenster.
Direkte Bitkopien von der jeweils vorherigen Station, bis zur letzten
Zeile jeweils an der automatischen Rust-Auswahlschwelle. Bei einer
Station werden zwei Bits erneut zugewiesen. Mittel der beiden
Blockmediane in µs pro Scan, relative Änderung aus den auf 0,001 µs
aufgelösten Einzelergebnissen (negativ = kürzer):

| Stationen | Zuweisungen | Python A → B | Rust A → B | Änderung Rust |
|---:|---:|---:|---:|---:|
| 1 | 18 | 4,34 → 4,32 | 2,85 → 2,88 | 1,03 % |
| 2 | 19 | 4,55 → 4,55 | 3,28 → 3,24 | -0,98 % |
| 4 | 22 | 5,14 → 5,17 | 3,67 → 3,68 | 0,27 % |
| 8 | 28 | 6,60 → 6,70 | 4,69 → 4,35 | -7,15 % |
| 12 | 34 | 8,11 → 8,08 | 5,63 → 5,11 | -9,23 % |
| 16 | 40 | 9,52 → 9,47 | 6,41 → 5,76 | -10,12 % |
| 32 | 64 | 15,11 → 14,90 | 9,98 → 8,37 | -16,15 % |
| 64 | 112 | 27,18 → 25,75 | 16,94 → 13,19 | -22,13 % |
| 125 | 204 | 46,11 → 46,29 | 28,37 → 22,25 | -21,57 % |
| 125 | 2000 | 333,84 → 326,80 | 36,75 → 29,82 | -18,86 % |

Bei 125 Stationen und 204 Zuweisungen lagen die beiden Rust-Mediane
bei 28,360 und 28,377 µs vor der Änderung, danach bei 22,265 und
22,234 µs. Mit 2.000 Zuweisungen: 36,436 und 37,060 µs gegenüber
29,700 und 29,938 µs. Das sind keine garantierten Maximalzeiten.

Zum Vergleich auch die verknüpften BOOL-Ausdrücke aus
`benchmarks/bench_rust_scan.py` (`scenario(n, RustScan(force=True))` für
n = 1, 16, 256, gleiche Prozessfolge). Spannweite der zwei Mediane
in µs pro Scan:

| Ausdrücke | Stationen | Python A → B | Rust erzwungen A → B |
|---:|---:|---:|---:|
| 1 | 2 | 2,33–2,38 → 2,35–2,38 | 3,04–3,06 → 3,09–3,18 |
| 16 | 2 | 16,40–16,43 → 16,28–16,34 | 3,35–3,37 → 3,39–3,47 |
| 256 | 16 | 244,65–248,57 → 239,86–241,41 | 11,28–11,44 → 10,57–10,58 |

Beim einzelnen Ausdruck ist Python klar schneller; die automatische
Auswahl bleibt hier bei Python.

Der Gewinn bei großen Bildern stammt aus der Übergabe, nicht aus
einem schnelleren Rust-Interpreter. Bei einer und vier Stationen war
B etwas langsamer, bei zwei etwas schneller. Diese drei Fälle behalten
die bisherige Dictionary-Übergabe. Auch die Python-Zeiten schwanken.
Ein Vorversuch mit Byteübergabe schon bei einer und zwei Stationen war
langsamer (2,98 → 3,02 bzw. 3,24 → 3,40 µs). Daher die konservative
Schwelle von acht Stationen. Kein Nachweis für ARM, Raspberry Pi,
PROFIBUS-Zykluszeiten oder Echtzeit.

## SFC-Kanalprobe

Das [SFC-Paararchiv](PROJEKTVERSIONEN.md#sfc-und-kanaldatei-gemeinsam-sichern)
verwendet den statischen Teil derselben Kanalprüfung, ohne Scan oder
native Tabellenbindung. V3–V5 werden über `Runtime.from_graph` direkt im
STOP aufgebaut, ohne ein temporäres ST-Programm zu kompilieren. Der
Versionscontainer, die Bytebindung über `hashlib` und die gemeinsame
Veröffentlichung der Dateien bleiben beim Python-Archivcode. Eine
zweite Implementierung in Rust müsste den Projekt- und Graphprüfer
duplizieren und könnte nicht die tatsächliche Python-Übernahme prüfen.
Keine Änderung an `Runtime.scan()` oder der Rust-Schnittstelle.

Die [grafische Kanalwahl](SFC.md#kanaldatei-im-browser-erstellen) nutzt den
bestehenden SFC-Projektleser und dessen aufgelöste Referenzen. JavaScript
übernimmt Dateiauswahl, DOM, WebCrypto und Download. Der Browser ordnet
Kanäle zu, führt aber keinen Scan der gewählten Datei aus. Ein zusätzlicher
Rust- oder WASM-Laufzeitkern würde die Ausführung und Prüfung im Terminal
nicht ersetzen.

`sfc_profile.py --rust-scan` verwendet dieselbe
[SFC-Schritttabelle](#sfc-schritttabelle) wie der Simulator.
`sentinel_sfc_step_v1` berechnet in STOP für jeden Schritt beide
Pegelvarianten. Nur die geprüfte, unveränderliche Tabelle wird gebunden.
Kein FFI-Aufruf pro Bild. S7.I31 ist ein **Zielkanal**, kein 32. Bit des
logischen 16-Bit-SFC-Worts. Die Kanaldatei legt im Beispiel fest, dass
dieser Pegel auf S5.I0 erscheint.

Python hält die geprüfte Projekt- und Kanalbindung, dekodiert die höchstens
32 Stationsabbilder über `Plan.words` und vergleicht den Scan mit Aktionen und
Kanten aus der V5-Datei direkt auf den Mischprofilworten. Die Gegenprüfung
umfasst auch die vollständigen übernommenen Quellwörter vor der Projektion.
Kein zweiter nativer Zustandsautomat, kein zusätzlicher ABI- oder Treiberpfad.
Die bisherigen ST-Mischprofilscans können eine Schrittkette nicht ersetzen.

Nach dem normalen lokalen Bibliotheksbau im Projektverzeichnis:
`MALLOC_ARENA_MAX=1 taskset -c 3 python3 -B -m benchmarks.bench_sfc_profile` (CPU anpassen).
Linux x86-64, Python 3.14.10, rustc 1.100.1, optimierte Bibliothek.
Median von vier Blöcken je Variante, Reihenfolge Python/Rust/Rust/Python
zweimal. Pro Block 100, 20 bzw. 10 Folgen mit identischen Eingangsbytes.

| Folge | Gesamt µs Python / Rust | Je Bild µs Python / Rust |
| --- | ---: | ---: |
| Beispiel, 7 Bilder | 262,06 / 301,71 | 10,86 / 10,28 |
| Beispiel, 256 Bilder | 1 971,28 / 1 973,31 | 6,93 / 6,74 |
| 32 Schritte, 125 virtuelle und 32 Zielstationen, 256 Bilder | 19 609,69 / 20 940,58 | 71,76 / 73,32 |

Gesamt ab Projekt- und Kanalbytes im RAM, inklusive Laden des Projekts,
Tabellenbindung und vollständiger Folge bis STOP, ohne Bibliotheksladen,
Dateizugriff und Textausgabe. Je Bild: Folge ohne Projektaufbau und Bindung
geteilt durch Bildzahl, inklusive Dekodierung, RUN/STOP, aller vollständigen
`Runtime.scan()`-Aufrufe, Gegenprüfung und Rückzuordnung. Die Tabelle spart
hier bei kleinen Abbildungen etwas Zeit je Bild, im großen Fall nicht.
**Gesamt war Rust in allen drei Fällen langsamer.** Keine Aussage zu
Raspberry Pi, Feldbus oder Echtzeit.

### Verlaufsprobe und vollständige STOP-Abbilder

Bei [`sfc_profile.py --verlauf`](SFC.md#historische-eingänge-mit-einer-schrittkette-erproben)
bleibt die ST-Nachrechnung die unabhängige Python-Referenz. Erst nach
Prüfung der Eingangsübernahme, aller historischen ST-Wörter und des
abschließenden STOP werden unveränderliche Eingangsbytes und relative
Startzeiten weitergegeben. Der V5-Kern kann wieder die Rust-Tabelle nutzen.
Datei-, Vergleichs- und STOP-Prüfungen bleiben beim Python-Eigentümer
der beiden Kerne. Dafür gibt es keinen zusätzlichen FFI-Aufruf.

Messung wie oben mit `benchmarks/bench_sfc_profile.py --verlauf`, einschließlich
beider vollständiger Scanfolgen, Prüfung und Berichtstext im RAM. Je vier
Blöcke, Python/Rust/Rust/Python zweimal. Sieben Beispielbilder (100 Folgen
pro Block): Python **594,18 µs**, Rust-Tabelle **645,36 µs**. 256 Nullbilder
mit 39 ms Startabstand (20 Folgen): **5 721,81 / 5 737,04 µs**. Die Tabelle
war insgesamt nicht schneller. Für diesen kombinierten Pfad gab es keinen
Vorgänger.

Die manuelle Probe prüft nun auch Reihenfolge, Typen und Vollständigkeit
der gehaltenen Stationszeilen und das Nullabbild in STOP. Vergleich mit
`4817111` auf derselben CPU mit identischer Bibliothek und demselben
Benchmark, je ein Prozess vorher und nachher. Gesamtzeit je Folge in µs:

| Manuelle Folge | Python vorher → nachher | Rust-Tabelle vorher → nachher |
| --- | ---: | ---: |
| 7 Bilder | 197,14 → 277,96 | 232,53 → 323,08 |
| 256 Bilder | 1 724,21 → 2 138,22 | 1 677,51 → 2 135,74 |
| 32 Schritte, 125 virtuelle Stationen, 256 Bilder | 21 178,91 → 23 698,32 | 20 574,54 → 23 756,17 |

Die neue Kontrolle kostet Zeit. Das sind lokale Vergleichsläufe, keine
isolierte Messung einzelner Prüfungen und kein Pi- oder Feldbusnachweis.

Das optionale [Zeitdiagramm](SFC.md#zeitdiagramm-der-sfc-probe) übernimmt
nur die bereits geprüften Schritte und Zielwörter. Python verpackt sie nach
beiden STOPs mit den originalen ST- und Verlaufstexten und verwendet dieselbe
private Dateiveröffentlichung wie die anderen Exporte. Das ist kein weiterer
Scanpfad. JavaScript prüft die lokale Kopie mit WebCrypto und den bestehenden
Profil- und Verlaufslesern, vergleicht gelieferte Zeilen mit den zugeordneten
Aktionen und Übergängen und zeichnet die Stichproben als SVG. Keine zweite
Zustandsmaschine, kein weiterer Rust-ABI-Aufruf, kein Server-Upload.
Die obigen Messungen enthalten weder Diagrammdatei noch Browserdarstellung.

### Ein Scan je Bild bei der SFC-Probe

Ein unveränderter Schritt ist kein Beleg für einen weiteren Scan.
`Runtime.confirms_words(scans=…)` vergleicht den Übernahmezähler und die
gehaltenen E/A-Wörter, `Runtime.confirms_run_at()` die Zeit und den
ununterbrochenen ersten RUN. Bei der [SFC-Probe](SFC.md#sfc-mit-mischprofilkanälen-erproben)
prüft Python außerdem die ursprünglichen Bytes samt Stationsbreiten
gegen die Dekodierung. Die [ST-Vorphase](SFC.md#historische-eingänge-mit-einer-schrittkette-erproben)
und die ST-Nachrechnung einer Paketrevision nutzen dafür
`ProfileScan.confirms_round()`. Die Kontrolle nach STOP umfasst zuletzt
übernommene Eingänge, Nullausgänge und Scananzahl. Diese Zustände gehören
dem Python-Kern, nicht der beim Laden erzeugten Rust-Schritttabelle.
Kein zusätzlicher FFI-Aufruf, keine Änderung der Schrittauswertung.

Vergleich mit `3a8647a` in zwei getrennten Kopien mit derselben optimierten
Bibliothek und unverändertem Benchmark. Jeweils im Projektverzeichnis:
`MALLOC_ARENA_MAX=1 taskset -c 3 python3 -B -m benchmarks.bench_sfc_profile --verlauf`.
Plattform, Reihenfolge und Blockgrößen wie oben. Gesamtzeit pro Folge in
µs, einschließlich Datenübergabe, vollständiger `Runtime.scan()`-Aufrufe,
Prüfung und STOP, beim Verlauf auch ST-Nachrechnung und Bericht im RAM.

| Folge | Python vorher → nachher | Rust-Tabelle vorher → nachher |
| --- | ---: | ---: |
| Manuell, 7 Bilder | 252,97 → 262,51 | 296,58 → 301,17 |
| Manuell, 256 Bilder | 2 382,72 → 2 608,50 | 2 349,05 → 2 583,97 |
| Manuell, 32 Schritte, 256 Bilder | 28 493,23 → 27 395,80 | 28 676,92 → 27 311,80 |
| Verlauf, 7 Bilder | 555,82 → 556,90 | 613,16 → 598,71 |
| Verlauf, 256 Bilder | 5 463,02 → 7 036,49 | 5 512,10 → 7 016,23 |

Die längere Verlaufsprobe benötigte rund 1,5 ms mehr pro **Folge**.
Beim großen manuellen Fall waren beide Messwerte niedriger. Einzelne
Differenzen belegen keine Beschleunigung durch die Prüfungen. Die
Rust-Tabelle war bei sieben Bildern insgesamt langsamer als Python.
Keine Aussage zu Pi, Bus oder Echtzeit.

### SFC mit Paketrevision nachrechnen

Bei [`sfc_profile.py --revision`](SFC.md#sfc-mit-einem-revisionsgebundenen-verlauf-prüfen)
verwendet `--rust-scan` die geprüfte SFC-Schritttabelle, nicht einen neuen
ST-Kern. Die erste Phase bleibt die Python-Referenz des vorhandenen
Revisionslesers. `profile_replay.checked_revision_inputs` prüft die
Originalrevision, beide Belegzeilen und die vollständige Ziel-ST-Folge bis
STOP. Die V5-Prüfung übernimmt nur Eingänge und Startzeiten und vergleicht
den geordneten Plan vor der Tabellenbindung. Ein zweiter Archivparser oder
eine separate native Kopie der Beleg- und STOP-Prüfungen ist dafür nicht
erforderlich. Die Rust-ABI bleibt unverändert.

`python3 -B -m unittest tests.projects.test_sfc_revision` nach lokalem
Bibliotheksbau prüft unter anderem die Reihenfolge der beiden Kerne,
identische Zeitwerte, übereinstimmende Berichte bis auf die Kernangabe und
Abbruch bei fehlender Tabelle. Im erweiterten Offline-Vergleich stimmten
für V2, KOP und FUP je 1–256 synthetische Runden mit Python und Rust überein.
Das ist ein Funktionsvergleich, keine Beschleunigungs- oder Echtzeitzusage.

### Zyklische SFC-Einzelbilder

Der [Speicheradapter](SFC.md#einzelbilder-am-speicheradapter) nutzt
dieselbe in STOP aufgebaute Rust-Tabelle wie die vollständige Probe.
Python prüft vor dem nächsten Bild den gehaltenen Schritt, die E/A-Wörter,
Zähler und Übernahmezeit erneut. Diese Daten liegen im gemeinsamen
`Runtime`-Objekt. Eine zweite native Kopie würde nicht dessen tatsächlichen
Zustand prüfen. Der Adapter verwaltet die Folge und hält die Ergebnisse bis
zum bestätigten STOP und Abschluss zurück. Keine neue FFI oder Treiberlogik.

Nach lokalem Bibliotheksbau:
`MALLOC_ARENA_MAX=1 taskset -c 3 python3 -B -m benchmarks.bench_sfc_profile --zyklisch`.
Der letzte Tabellenblock vergleicht die bisherige Gesamtprobe und den
neuen Adapter mit denselben Bytes und 39 ms **vorgegebenem** Startabstand.
Gesamtzeit in µs ab Projekt- und Kanalbytes im RAM, mit Bindung,
Eingangsübernahme, vollständigen `Runtime.scan()`-Aufrufen, Gegenprüfung,
STOP und Ergebnisübergabe. Ohne Warten, Treiber und Berichtstext.
Gleiche Plattform wie oben, Median aus vier Blöcken je Variante;
Spaltenreihenfolge vorwärts und rückwärts, zweimal, 100/20/10 Folgen pro Block.

| Folge | Gesamtprobe Python | Gesamtprobe Rust | Einzelbilder Python | Einzelbilder Rust |
| --- | ---: | ---: | ---: | ---: |
| Beispiel, 7 Bilder | 212,54 | 244,69 | 260,16 | 291,88 |
| Beispiel, 256 Bilder | 2 172,73 | 2 180,41 | 3 813,01 | 3 738,52 |
| 32 Schritte, 125 virtuelle Stationen, 256 Bilder | 28 074,29 | 28 921,04 | 45 399,24 | 41 368,21 |

Die Einzelübergabe mit erneuter Zustandsprüfung war in allen Fällen
langsamer als die Gesamtprobe. Im neuen Adapter lag die Rust-Variante
bei sieben Bildern über, bei beiden langen Folgen unter der Python-Zeit.
Keine Messung am Pi oder Bus und kein Nachweis einer Zyklusfrist.

### SFC im Mischprofil-Nullversuch

Bei der [optionalen Nebenrechnung](PROFIBUS.md#sfc-nebenrechnung-im-nullversuch)
nutzt `--rust-scan` dieselbe geprüfte Schritttabelle. Fehlt sie, gibt
es keinen Ersatzlauf. Die Zuordnung zum bestätigten ST-Abbild, die
Fristen des Busarbeiters, Abbruch, STOP und die Ausgabe nach Adapterschluss
bleiben bei den vorhandenen Python-Objekten. Es gibt keinen zweiten
Transport, keinen neuen nativen Zustand und keine neue ABI.

Nach lokalem Bibliotheksbau:
`MALLOC_ARENA_MAX=1 taskset -c 3 python3 -B -m benchmarks.bench_rust_fdl --sfc`.
Gemessen wird der komplette Aufruf von `link.run()` am Speicherbus:
Einrichtung, zwei Anlaufrunden, alle `Runtime.scan()`-Aufrufe samt
Datenübergabe und Abgleich, STOP und zwei Abschlussrunden. Gleiche
synthetische Eingänge und Startzeiten, identische ST-Aufzeichnung und
Anfragen. Ohne Dateilesen, Kernaufbau, Tabellenbindung, Adapterschluss,
Terminal oder Bericht. Python-FDL in beiden Fällen. Je vier Blöcke pro
Variante in wechselnder Reihenfolge mit 32 bzw. acht Läufen je Block.

| Runden | Scankern | Nur ST, µs (Median) | ST und SFC, µs (Median) |
| ---: | --- | ---: | ---: |
| 2 | Python | 891,40 | 958,80 |
| 2 | Rust erzwungen | 883,02 | 1 022,97 |
| 64 | Python | 7 142,99 | 8 987,94 |
| 64 | Rust erzwungen | 7 553,85 | 9 194,38 |

Die Nebenrechnung kostet in allen vier Fällen zusätzliche Zeit. Für diese
kleine Schrittkette war auch der kombinierte Rust-Weg langsamer als der
kombinierte Python-Weg. Das Erzwingen des nativen ST-Kerns gilt nur im
Vergleich. Keine Pi-, Bus- oder Echtzeitmessung.

## Historische E/A-Probe

[`profile_replay.py --ea-probe`](PROFIBUS.md#v2-originalpaar-an-historischen-eingängen-prüfen)
prüft zuerst das Ziel-ST in Python. Danach rechnet ein separater Kern
das Originalprogramm in Python. `--rust-vergleich` verlangt zusätzlich
einen frischen Rust-Scankern und beide nativen Bitprojektionen, auch für
kleine Programme. Verglichen werden die Zuordnung und alle Startzeiten,
Eingänge und berechneten Stationswörter. Beide Kerne müssen ihren STOP
bestätigen. Der Vergleich prüft keine nicht ausgegebenen Zwischenzustände.
Keine Ersatzrechnung bei fehlender Bindung oder Fehler.

[MappedProbe](../sentinel/monitoring/mapped_probe.py) benutzt dieselbe
Bildprüfung wie der Nullversuch, ohne Terminal, Treiber oder Bus.
Python prüft Dateiformate und Belege, verwaltet die unabhängigen
Laufzeitobjekte und vergleicht die bestätigten Ergebnisse. Der ST-Kern
und `sentinel_mapped_io_v1` bleiben unverändert. Keine zusätzliche ABI.

Nach dem [lokalen Bau](#bauen-und-prüfen):

```sh
MALLOC_ARENA_MAX=1 taskset -c 3 python3 -B -m benchmarks.bench_mapped_replay
```

Linux x86-64, Python 3.14.10, rustc 1.100.1, µs, Median von vier
Blockmitteln mit je 32 bzw. 8 Folgen, Reihenfolge ABCD DCBA zweimal.
Gleiche 20-ms-Startzeiten, Eingangsmuster und 40-ms-Timer wie bei den
[Einzelbildern](#gemischte-einzelbilder-mit-zeitstempel). A/B: je
vollständigem `Runtime.scan()` einschließlich Datenübergabe. C/D: je
gesamter Nebenrechnung ab geprüften Eingängen und vorliegenden
Originalbytes, einschließlich Aufbau, Bindung, E/A, aller Scans,
Ergebnisprüfung und STOP. `RustScan` ist vorab angelegt, der Zugriff auf
die native E/A-Funktion pro Folge ist enthalten. Ohne Ziel-ST,
Dateilesen und Textausgabe.

| TON | Bilder | A: Scan Python | B: Scan Rust | C: Folge Python | D: Folge Rust einschließlich E/A |
|---:|---:|---:|---:|---:|---:|
| 1 | 4 | 5,70 | 7,28 | 501,18 | 631,43 |
| 1 | 128 | 3,54 | 4,61 | 9629,94 | 11105,09 |
| 16 | 4 | 28,92 | 9,39 | 1142,54 | 1275,42 |
| 16 | 128 | 26,39 | 5,35 | 14754,58 | 12538,45 |

Nur bei 16 TON und 128 Bildern war die gesamte Rust-Folge kürzer
(rund 15 %). Die Option führt **beide** Folgen aus, beschleunigt also
nicht die CLI. Keine Pi-, Bus- oder Echtzeitmessung.

## V2-Originalpaar im Nullversuch

[Die E/A-Probe](PROFIBUS.md#v2-originalpaar-im-nullversuch) verwendet
[MappedCycle](../sentinel/monitoring/mapped_series.py). Mit `--rust-scan`
entscheidet die automatische Kernwahl für das installierte ST und das
Original jeweils separat. Kleine Programme können in Python bleiben.
`--rust-ea` verlangt unabhängig davon die native Bitzuordnung für beide
Richtungen über `sentinel_mapped_io_v1`. Keine Wiederholung in Python
bei Ausfall. Ohne diese Optionen rechnet Python. Keine neue ABI:
Dateiabgleich, Bestätigung, Vergleich mit der ST-Aufzeichnung, Zeitgrenzen
und Freigabe des Berichts gehören zum bestehenden Python-Dienst.

Nach dem [lokalen Bau](#bauen-und-prüfen):

```sh
MALLOC_ARENA_MAX=1 taskset -c 3 python3 -B -m benchmarks.bench_rust_fdl --ea
```

Linux x86-64, Python 3.14.10, rustc 1.100.1. Median von vier Blockmitteln
in µs je `link.run()`, Reihenfolge ABC CBA zweimal, je 32 bzw. 8 Läufe
pro Block. Beide ST-Kerne im Vergleich jeweils Python oder erzwungenes
Rust. Identische Eingänge und simulierte Buszeiten. Enthalten sind alle
Speichertelegramme, vollständige `Runtime.scan()`-Aufrufe samt Übergaben,
Prüfungen im Rundenablauf und STOP. Nicht enthalten: Dateilesen, Bindung,
Terminal, Adapterschluss und Bericht. Geprüft werden auch die tatsächlichen
Anfragen, der ST-Verlauf und die Sollwörter der Zeit- und Zählfolge.

| Runden | Scankerne | A: nur Haupt-ST | B: zusätzlich Original, Python-E/A | C: zusätzlich Original, Rust-E/A |
|---:|---|---:|---:|---:|
| 2 | Python | 1198,69 | 1522,23 | 1536,11 |
| 2 | Rust | 1225,38 | 1515,64 | 1592,62 |
| 64 | Python | 10442,66 | 17059,76 | 18662,07 |
| 64 | Rust | 10751,28 | 17816,30 | 18670,44 |

Die Nebenrechnung kostet in allen Fällen zusätzliche Zeit. Bei diesen
fünf Verbindungen war die Rust-Zuordnung immer langsamer. Bei 64 Runden
half auch das Erzwingen beider Rust-Scankerne nicht. Die [Einzelbildmessung](#gemischte-einzelbilder-mit-zeitstempel)
enthält weitere Programmgrößen und separate vollständige Scanzeiten.
Keine Aussage über Raspberry Pi, Buslatenzen oder Echtzeit.

## Timer im Mischprofil-Nullversuch

[Die optionale Timerprobe](PROFIBUS.md#timer-nebenrechnung-im-nullversuch)
verwendet `TimerCycle` und einen eigenen privaten Kern. Nur
`--timer-probe TYP PROJEKT KANALDATEI` zusammen mit `--rust-timer`
verlangt für diese Nebenrechnung den vorhandenen Rust-Standardbaustein
über `sentinel_blocks_scan_v1`, auch unterhalb der normalen Größenschwelle.
Kein Ersatzlauf, wenn die Bibliothek oder Bindung fehlt. Ohne
`--rust-timer` bleibt dieser Timer in Python, auch bei `--rust-scan`.
Die bisherige automatische Kernwahl für das ST-Profil ändert sich nicht.
Die SFC-Probe ist eine Alternative, kein dritter Kern.

[`ShadowTimer`](../sentinel/profibus/shadow_timer.py) vergleicht Eingangsbytes,
ST-Wörter und Timerverlauf. Der Host prüft den Kontakt zusätzlich anhand
des ST-Stationsworts und den Zeitverlauf anhand der übernommenen
Rundenstarts. Die Python-Referenz verwendet dieselbe kompilierte PT wie
der Timer. Bindung, Fristen, STOP und Beleg bleiben im Python-Dienst:
Sie hängen von den vorhandenen Laufzeitobjekten, der Terminalbedienung
und der Sperre ab. Keine zusätzliche ABI und kein Ausgangspfad.

Nach lokalem Bibliotheksbau im Projektverzeichnis:

```sh
for typ in TON TOF TP; do
  MALLOC_ARENA_MAX=1 taskset -c 3 python3 -B -m benchmarks.bench_rust_fdl --timer "$typ"
done
```

Der Vergleich misst wie bei der [SFC-Nebenrechnung](#sfc-im-mischprofil-nullversuch)
den vollständigen Speicherlauf `link.run()` einschließlich aller
`Runtime.scan()`-Aufrufe und Datenübergaben, ohne Projektaufbau, Bindung,
Adapterschluss oder Bericht. Pro Messpaar gleicher ST-Kern, gleiche
Eingänge und Startzeiten, identische ST-Spur und Anfragen. Bei Rust
werden im Benchmark **beide** Kerne erzwungen. Python-FDL, je vier
Messblöcke pro Variante, 32 Läufe bei zwei Runden und acht bei 64 Runden.
Lokaler x86-64-Vergleich, kein Pi-, Bus- oder Echtzeitnachweis.

| Timer | Runden | Python: ST → ST + Timer, µs | Rust erzwungen: ST → ST + Timer, µs |
| --- | ---: | ---: | ---: |
| TON | 2 | 1 375,35 → 1 597,62 | 1 358,56 → 1 541,85 |
| TON | 64 | 9 913,08 → 12 736,15 | 9 663,17 → 13 257,86 |
| TOF | 2 | 1 151,55 → 1 308,42 | 1 182,45 → 1 419,39 |
| TOF | 64 | 9 649,89 → 12 563,78 | 9 574,65 → 13 134,61 |
| TP | 2 | 1 258,58 → 1 412,03 | 1 218,66 → 1 432,58 |
| TP | 64 | 9 736,70 → 12 029,23 | 9 956,87 → 13 480,47 |

Mediane je **vollständigem Lauf**, nicht je Runde. Die drei Vergleiche
haben jeweils ihre eigene ST-Messung. Die Nebenrechnung war in allen
Fällen langsamer als ST allein. Nur beim kurzen TON-Lauf war die
Kombination mit Rust etwas schneller als die mit Python. Die Laufzeiten
umfassen auch die Prüfungen im Host; sie isolieren nicht den Timerkern.

## TON auf historischen Eingängen

Die [getrennte Einschaltprobe](PROFIBUS.md#einschaltverzögerung-mit-historischen-eingängen-prüfen)
nutzt den gemeinsamen `Runtime.scan()`. Bei `--rust-vergleich` durchläuft
die Folge nach dem Python-Kern einen frischen Kern mit dem vorhandenen
`sentinel_blocks_scan_v1` aus [scan_blocks.rs](../rust/scan_blocks.rs).
Beim historischen Aufruf erzwingt nur dieser Offline-Vergleich die Auswahl
unterhalb der normalen Größenschwelle. Die ursprüngliche ST-Nachrechnung
bleibt Python. Keine Änderung an ABI, Einsatzschwellen oder Buspfaden.

[ton_replay.py](../sentinel/monitoring/ton_replay.py) prüft in Python
den kompilierten Einzeltimer, die expliziten Kanäle und den tatsächlichen
Zustand beider Laufzeitobjekte. Die Referenz verwendet den ersten hohen
Abtastzeitpunkt, vergleicht Nanosekunden mit PT und begrenzt ET auf volle
Millisekunden bis PT. Sie verwendet weder den Python-FB noch den
Rust-Timer zur Sollberechnung, aber denselben kompilierten PT-Wert.
Deshalb prüfen Tests auch feste Erwartungswerte für 0 ms, 60 ms,
1 s und 86 400 s. Zusätzlich pro Bild: Startzeit, Scananzahl,
Timerzustand und gehaltene E/A. Abschließend: STOP, letzter Eingang,
Nullausgänge und zurückgesetzter Timer. Ein nachgeholter STOP macht
einen abgebrochenen Lauf nicht gültig.

Nach lokalem Bibliotheksbau:
`MALLOC_ARENA_MAX=1 taskset -c 3 python3 -B -m benchmarks.bench_ton_replay`.
Identische, bereits geprüfte Eingänge und Startzeiten. Je ein kompletter
Timerlauf einschließlich optionaler Bindung, Eingangsübernahme, aller
Scans, Gegenprüfung, Ausgabewörter und STOP. Ohne Dateilesen, ST-Vorphase,
Projektaufbau, Bibliotheksladen und Berichtstext. Median aus vier Blöcken
je Variante, Reihenfolge Python/Rust/Rust/Python zweimal. Je Block 200
Beispiel- oder 20 lange Folgen (39 ms vorgegebener Abstand, IN 0/1/1/1).

| Bilder | Python, µs je Folge | Rust erzwungen, µs je Folge |
| ---: | ---: | ---: |
| 5 | 65,04 | 99,15 |
| 256 | 1 855,18 | 2 728,52 |

Für einen einzelnen Timer war Rust hier in beiden Fällen langsamer.
Der CLI-Vergleich führt beide Läufe aus, er ist keine Beschleunigung.
Lokaler x86-64-Vergleich, kein Nachweis für Pi, Bus oder Echtzeit.

## TOF und TP auf historischen Eingängen

Die [TOF- und TP-Probe](PROFIBUS.md#ausschaltverzögerung-und-impuls-mit-historischen-eingängen-prüfen)
nutzt denselben Standard-FB-Kern wie TON. Der Referenzvergleich prüft
den abgetasteten Eingang getrennt vom Startzeitpunkt: Auch bei IN = 0
kann ein Nachlauf oder Impuls aktiv sein. Die Referenz bestimmt die
absolute Frist aus dem Rundenstart und PT. Gerade im Ablaufscan entscheidet
der Zustand **vor** diesem Scan, ob eine TP-Flanke zulässig ist.

Bei allen drei Einzelproben prüft `BlockImage.confirms_timer` zusätzlich
das vollständige native 16-Byte-Abbild: Q, IN, ungenutzter Reset und
13 Bytes Timerdaten. Sonst könnten z. B. ungültige Flagbits im letzten
Scan unbemerkt bleiben, weil der nächste native Aufruf entfällt und
die normale Anzeige nur die genutzten Bits liest. Bei STOP muss auch
der letzte Scanzeitstempel gelöscht sein. Die Zusatzprüfungen betreffen
die Einzelprobe, nicht alle nativen Programme. Die gemeinsame ABI und
die automatische Kernwahl bleiben unverändert.

Der [Messbefehl für TON](#ton-auf-historischen-eingängen) führt jetzt alle
drei Varianten aus. Je Timer wurden dieselben fünf Bilder aus
`mischprofil.verlauf-v2.txt` und dieselbe 256er-Folge verwendet, nicht die
sieben Bilder aus dem Bedienbeispiel. Vergleich gegen `66f9aa2` mit
derselben optimierten Bibliothek und CPU 3, vollständige Timerläufe wie
oben, Median in µs je Folge:

| Typ | Bilder | Python vorher | Python jetzt | Rust vorher | Rust jetzt |
| --- | ---: | ---: | ---: | ---: | ---: |
| TON | 5 | 64,99 | 65,68 | 99,20 | 107,57 |
| TON | 256 | 1 840,22 | 1 950,35 | 2 731,71 | 3 319,25 |
| TOF | 5 | – | 66,08 | – | 107,07 |
| TOF | 256 | – | 1 868,47 | – | 3 238,31 |
| TP | 5 | – | 66,85 | – | 107,61 |
| TP | 256 | – | 2 028,03 | – | 3 315,08 |

Die bisherigen TON-Läufe sind mit den zusätzlichen Prüfungen langsamer.
Für TOF und TP gab es zuvor keine solche Verlaufsprobe. Bei allen drei
Einzelstrecken dauerte der erzwungene Rust-Lauf länger als der Python-Lauf.
Kein Pi-, Bus- oder Echtzeitnachweis.

## Timer mit Paketrevision nachrechnen

Bei [`--revision` mit `--ton`, `--tof` oder `--tp`](PROFIBUS.md#timer-mit-einer-paketrevision-nachrechnen)
prüft `profile_replay.checked_revision_inputs` wie bei SFC Archiv, Sollhash,
Belegpaar, Ziel-ST und STOP. Diese einmalige Dateiprüfung bleibt beim
Python-Revisionsleser. Ein zweiter Parser in Rust müsste dasselbe
Archivformat und dieselben Zuordnungsregeln pflegen. Die zyklische
Timerrechnung läuft unverändert: Python als Referenz, mit
`--rust-vergleich` danach ein eigener, zwingend nativ gebundener Kern
mit denselben Eingangsbildern und Zeitstempeln. Beide müssen einschließlich
Timerzustand und STOP bestehen. Keine neue ABI, kein Ersatzlauf.

`tests.monitoring.test_timer_revision` vergleicht alle neun Kombinationen
am Speicherbus. In einer zusätzlichen synthetischen Reihe mit Revisionen
0001–0256 und jeweils 1–256 Runden stimmten 296.064 Ergebniszeilen mit
den erwarteten IN-, ET-, Q- und Sollwortfolgen überein (592.128 Timerscans
in Python und Rust zusammen). Das ist ein Funktionsvergleich. Die obigen
Messungen der Timerkerne enthalten keine Archivprüfung und belegen keine
Beschleunigung für den Revisionsaufruf.

## Zyklische Timer-Einzelbilder

[TimerCycle](PROFIBUS.md#timer-mit-einzelnen-eingangsbildern-prüfen)
und die vollständige Verlaufsprobe verwenden dieselbe Einzelrunde in
[`_TimerRun`](../sentinel/monitoring/ton_replay.py). Nach dem lokalen
Bibliotheksbau im Beispiel zusätzlich
`from sentinel.native.rust_scan import RustScan` importieren und dem
Konstruktor `rust_backend=RustScan(force=True)` übergeben. Dann muss
die native Bindung gelingen. Es gibt keinen Ersatzlauf. Für einen
Vergleich beide Varianten mit je einem neuen Adapter ausführen.

Der Rust-Kern führt die Timerlogik und BOOL-Zuweisung aus. Python
prüft die Kanaldatei, die vollständigen Bilder und die Reihenfolge der
Aufrufe. Vor jedem Folgebild prüft der Adapter den vorherigen Scan mit
Zeit, E/A, Zähler und Timer einschließlich der nativen Rohbytes erneut.
Diese Prüfungen benötigen den gehaltenen Zustand der gemeinsamen Runtime.
STOP muss das anfängliche Timerabbild wieder einsetzen. Eine bloß gleich
aussehende Projektion eines verbliebenen Rust-Puffers genügt nicht.
Keine neue ABI und keine Änderung am Busdienst.

```sh
MALLOC_ARENA_MAX=1 taskset -c 3 python3 -B -m benchmarks.bench_ton_replay --zyklisch
```

Median in µs pro Folge auf x86-64. Wie beim [bisherigen Vergleich](#ton-auf-historischen-eingängen)
identische Eingänge und Startzeiten, aber **mit** Prüfung der Kanaldatei,
Projektaufbau und Planvergleich. Enthalten sind Bindung, Übergabe der
Bilddaten, alle `Runtime.scan()`-Aufrufe, Prüfungen, STOP und Ergebnis.
Ohne Dateilesen, ST-Vorphase, Laden der Bibliothek, Wartezeiten oder
Textausgabe. Vier Blöcke je Spalte, je zweimal vorwärts und rückwärts
in Tabellenreihenfolge, je Block 200 kurze oder 20 lange Folgen.

| Typ | Bilder | Gesamt Python | Gesamt Rust | Einzeln Python | Einzeln Rust |
| --- | ---: | ---: | ---: | ---: | ---: |
| TON | 5 | 185,44 | 263,17 | 215,86 | 312,41 |
| TON | 256 | 2 549,29 | 4 176,94 | 4 079,77 | 6 571,84 |
| TOF | 5 | 184,32 | 251,40 | 205,25 | 266,76 |
| TOF | 256 | 2 237,87 | 3 404,93 | 3 514,13 | 5 741,44 |
| TP | 5 | 159,11 | 207,67 | 189,99 | 250,64 |
| TP | 256 | 2 284,48 | 3 563,92 | 3 759,07 | 5 814,98 |

Zur Kontrolle der bisherigen Gesamtfolge derselbe Befehl **ohne**
`--zyklisch` auf `cc45f41` und dem neuen Stand mit identischer optimierter
Bibliothek. Hier wie bisher **ohne** Projektaufbau, µs je Folge:

| Typ | Bilder | Python vorher → jetzt | Rust vorher → jetzt |
| --- | ---: | ---: | ---: |
| TON | 5 | 66,80 → 73,64 | 112,17 → 132,51 |
| TON | 256 | 2 061,43 → 2 097,58 | 3 411,22 → 3 424,98 |
| TOF | 5 | 66,02 → 71,88 | 106,94 → 112,48 |
| TOF | 256 | 1 868,28 → 2 033,40 | 3 199,11 → 3 390,56 |
| TP | 5 | 67,31 → 73,44 | 106,67 → 117,35 |
| TP | 256 | 2 224,59 → 2 375,27 | 3 571,20 → 4 123,10 |

Die bisherigen Gesamtläufe waren hier nach dem Umbau langsamer.
Die Einzelbildübergabe mit erneuter Zustandsprüfung kostete zusätzlich
Zeit. Rust war für eine einzelne Timerstrecke in allen Messfällen
langsamer. Kein Nachweis für Pi, Bus oder Echtzeit.

## SFC-Schritttabelle

Im [SFC-Simulatorprofil V5](SFC.md) hat ein Schritt höchstens eine Aktion
und höchstens zwei Übergänge auf **demselben** Eingang. Zwei Pegel genügen
also für alle Fälle, auch wenn die Kette 32 Schritte und 64 Übergänge hat.
Der geprüfte Plan enthält bereits die aufgelösten Kanaladressen.

Mit `--rust-scan` ruft `sentinel/native/rust_sfc.py` in STOP für jeden Schritt
`sentinel_sfc_step_v1` einmal mit niedrigem und einmal mit hohem Pegel
auf (ohne Übergang zweimal mit 0). Rust prüft die Operanden, wertet die
Aktion und die Übergänge aus und liefert Q-Adresse, Q-Maske und Folge-ID.
Vor der Bindung müssen **beide** Folge-IDs und die vollständigen
Ausgangsabbilder mit `sfc.scan_plan` übereinstimmen. Eine Abweichung
verhindert die Übernahme. Fehlt das Symbol in einer alten Bibliothek,
bleibt das Programm auf dem bisherigen Python-Pfad.

In RUN prüft Python das vollständige Eingangsabbild und wählt per
Eingangsbit die vorberechnete Folge-ID. Der aktuelle Schritt liefert
eine frische Kopie seines Q-Abbilds. Erst der nächste Scan führt die
Aktion des Folgeschritts aus. STOP und Scanfehler löschen die Ausgänge
und setzen die Kette auf den Initialschritt zurück. Weder die Tabelle
noch der Schrittstand werden als Projekt gespeichert.

### Geprüfte Schrittbilder wiederverwenden

Ein Schritt schaltet entweder kein Ausgangsbit oder genau das in seiner
Aktion angegebene Bit. Der Eingangspegel entscheidet nur über den
**nächsten** Schritt. Daher kann die Runtime für alle zulässigen
V5-Pläne bereits in STOP sämtliche möglichen Ausgangsbilder prüfen.

1. `rust_sfc.compile_sfc()` liefert nach der Rust-Rechnung und dem
   Referenzvergleich eine `sfc.StepTable` als Kandidaten. Das Ergebnis
   jedes Rust-Aufrufs muss eine positive ganze Zahl im 48-Bit-Format
   sein. Auch beim aktionslosen Schritt 1 gilt `True` nicht als ID 1.
2. `Runtime._bind_steps()` prüft die exakte Menge der Schritt-IDs,
   die Eingangsadresse und Bitmaske und mit `_native_outputs()` eine
   eigene Kopie **jedes vollständigen Stationsbilds**. Für beide Pegel
   müssen Folge-ID und Sollwörter mit dem installierten Plan übereinstimmen.
   Die Runtime hält nur private, schreibgeschützte Zeilen. Der Aufrufer
   kann seine Tabelle nach der Bindung ändern, ohne dass sich die
   gebundene Tabelle ändert. Eine unterbrochene Kernwahl installiert
   keine Teiltabelle.
3. In RUN prüft `Runtime.scan()` die Identität des Plans, wählt eine
   Zeile und kopiert die geprüften Wörter. Kein fremder Auswerter
   liefert hier ein neues Ausgangsbild. Bei 32 Schritten und 125 Stationen
   prüft die Runtime so einmal 4000 Wörter beim Binden statt z. B.
   32 000 Wörter in 256 Scans. Die vollständige Eingangsprüfung, separate
   Rückgabekopie und letzte Modus- und STOP-Prüfung bleiben pro Scan.
4. Bei einem **dynamischen** SFC-Auswerter, z. B. der Messvariante mit
   direktem Rust-Aufruf je Scan, gilt das nicht. Er erhält eine Kopie
   der Eingänge. Jedes Ergebnis wird vor der Übernahme auf Typen,
   Vollständigkeit, Aktion und richtigen Folgeschritt geprüft. Im
   Testdoppel wurden zuvor bei `Wahl = 1` auch 3, 4711 und `2.0`
   als Folgeschritt statt der ganzzahligen ID 2 übernommen. Jetzt endet
   der Scan in diesen Fällen mit `ScanError` und STOP. Die Prüfung
   ersetzt das Ergebnis nicht durch eine Python-Ausgabe.

Zur Kontrolle nach dem lokalen Bau:
`python3 -B -m unittest -v tests.native.test_rust_sfc tests.native.test_rust_scan tests.languages.test_sfc`.
Insbesondere prüft `tests/native/test_rust_sfc.py` Veränderungen am Kandidaten nach
dem Binden, STOP beim Kopieren der letzten Zeile, falsche Ziele, Planwechsel,
STOP/RUN vor der Übernahme sowie alle 65 536 Eingangswörter und alle
64 Zweige eines 32-Schritt-Rings.

### Laufzeiten mit geprüften Schrittbildern

`MALLOC_ARENA_MAX=1 taskset -c 3 python3 -B -m benchmarks.bench_rust_sfc` jeweils
in einer separaten Kopie der Version `a1f7051` und dieser Fassung.
Die folgende Auswahl nutzt `binding(32, n, rust)` und
`compare(schritte, n, rust, display=…)` mit `rust = RustScan(force=True)`.
Gleiche optimierte Bibliothek, gleiche Eingangsfolgen, x86-64, CPU 3,
Python 3.14.10, Rust 1.100.1, `-O -C codegen-units=1`. Median in µs,
je 256 Vergleichsbilder, dann acht rotierende Blöcke à 4096 vollständige
Scans einschließlich E/A-Übergabe. Die letzten zwei Zeilen enthalten
zusätzlich jeweils einen `state()`-Abruf.

| Schritte / Stationen | Messung | Python direkt neu | Rust-Tabelle alt → neu | Python-Tabelle neu | Rust je Scan alt → neu |
|---|---|---:|---:|---:|---:|
| 1 / 1 | Scan | 1,32 | 1,34 → 1,18 | 1,19 | 2,15 → 2,94 |
| 4 / 1 | Scan | 1,43 | 1,35 → 1,20 | 1,20 | 2,21 → 3,04 |
| 32 / 1 | Scan | 1,49 | 1,35 → 1,20 | 1,21 | 2,26 → 3,17 |
| 32 / 16 | Scan | 3,81 | 4,37 → 3,24 | 3,25 | 5,21 → 6,99 |
| 32 / 125 | Scan | 18,02 | 25,15 → 16,43 | 16,30 | 26,05 → 29,05 |
| 32 / 1 | Scan + Anzeige | 12,18 | 11,97 → 11,89 | 11,85 | 12,89 → 13,92 |
| 32 / 125 | Scan + Anzeige | 39,96 | 47,12 → 38,35 | 38,24 | 48,42 → 50,84 |

Der **einmalige Aufbau in STOP** ist langsamer. Median aus 101 Bindungen
bei 32 Schritten: 84,77 → 152,40 µs für eine Station, 101,71 → 231,20 µs
für 16 und 159,69 → 650,61 µs für 125 Stationen. Auch die dynamische
Vergleichsvariante kostet mit der zusätzlichen Prüfung mehr Zeit.
Der Vorteil im RUN kommt vom Wiederverwenden der geprüften Bilder,
nicht von einem schnelleren Sprachwechsel. Die Python-Kontrolltabelle
nutzt dafür denselben Bindungs- und Scanpfad. Kleine Differenzen sind
kein belastbarer Geschwindigkeitsvorteil. Kein Pi-, Bus- oder
Echtzeitnachweis.

### Vergleich der Ausführungswege

Die folgende historische Messreihe stammt aus der Zeit vor der
[zusätzlichen Ausgangsprüfung](#aufwand-der-ausgangsprüfung)
und der Wiederverwendung geprüfter Schrittbilder.

Nach dem lokalen Bau mit `-O -C codegen-units=1`:
`taskset -c 3 python3 -B -m benchmarks.bench_rust_sfc` (hier Linux x86-64, Python
3.14.10, rustc 1.100.1). Eine Aktion je Schritt, bei 1 Schritt keine Kante,
bei 2 je eine, sonst ein Ring mit komplementären Vor- und Rückwegen.
Pro Variante dieselben 256 Bilder mit vollständigem Vergleich von
Ausgängen und Schrittstand, anschließend acht rotierende Messblöcke
à 4096 Scans mit Endstandvergleich; in der zweiten Hälfte umgekehrte
Reihenfolge. Alle Zahlen in µs, Median, einschließlich E/A-Übergabe.
Die Spalte **Aufbau** misst separat 101 Bindungen der Rust-Tabelle in
STOP einschließlich Referenzabgleich, ohne Dateiladen oder Parser.

| Schritte / Stationen | Aufbau | Scan bisher | Rust je Scan | Python-Tabelle | Rust-Tabelle |
|---|---:|---:|---:|---:|---:|
| 1 / 1 | 4,08 | 1,20 | 1,94 | 1,12 | 1,12 |
| 2 / 1 | 6,88 | 1,28 | 1,92 | 1,12 | 1,11 |
| 4 / 1 | 12,32 | 1,25 | 1,93 | 1,10 | 1,12 |
| 32 / 1 | 96,97 | 1,31 | 1,99 | 1,13 | 1,11 |
| 32 / 16 | 98,12 | 3,43 | 3,92 | 3,00 | 3,01 |
| 32 / 125 | 212,47 | 21,93 | 21,88 | 19,69 | 19,84 |

| Schritte / Stationen | Scan + state() bisher | Rust je Scan | Python-Tabelle | Rust-Tabelle |
|---|---:|---:|---:|---:|
| 1 / 1 | 2,99 | 4,10 | 2,82 | 2,79 |
| 2 / 1 | 3,43 | 4,50 | 3,21 | 3,24 |
| 4 / 1 | 4,33 | 5,18 | 3,93 | 4,01 |
| 32 / 1 | 13,51 | 14,42 | 13,14 | 13,22 |
| 32 / 16 | 17,90 | 18,59 | 17,46 | 17,48 |
| 32 / 125 | 46,37 | 46,35 | 44,13 | 43,95 |

**Der Vorteil entsteht durch die Tabelle**, nicht durch einen schnelleren
Sprachwechsel. Die rein in Python erzeugte Kontrolltabelle war ähnlich
schnell, teils etwas schneller. Der direkte Rust-Aufruf je Scan war
meist langsamer als die Referenz. Deshalb nutzt der Simulator Rust nur
zur Vorberechnung mit Gegenprüfung. Direkter Aufruf und Python-Tabelle
sind Vergleichsvarianten im Messwerkzeug, keine zusätzlichen Betriebsarten.
Kein Nachweis für Raspberry Pi, PROFIBUS oder Echtzeit.

## Vergleich auf dem Entwicklungsrechner

`benchmarks/bench_rust_scan.py` vergleicht vor der Messung 256 Eingangsabbilder je Fall.
Es misst den vollständigen Aufruf von `Runtime.scan` inklusive Abbildkopien
und Sprachwechsel, ohne Übersetzung, Bus, HTTP oder Wartezeit des Simulators.
Median aus sechs Messblöcken mit wechselnder Reihenfolge, mindestens 512
Scans pro Block. Beispiel: Linux x86-64, Python 3.14.10, rustc 1.100.1, -O.
Jede Zeile verwendet unterschiedliche Zielbits für die gemischten Ausdrücke.

| Stationen | Zuweisungen | Python µs/Scan | Rust erzwungen µs/Scan |
|---:|---:|---:|---:|
| 2 | 1 | 2,27 | 2,65 |
| 2 | 16 | 16,52 | 2,86 |
| 4 | 64 | 63,69 | 4,20 |
| 16 | 256 | 248,03 | 9,93 |
| 64 | 1024 | 986,59 | 32,65 |

Der zweite Teil prüft die tatsächliche automatische Auswahl mit direkten
Bitkopien bei 1, 2, 8, 32 und 125 Stationen knapp unter und an der Schwelle.
Mit zwei Stationen blieben 18 Bitkopien bei Python, 19 liefen in Rust
(4,71 gegenüber 2,72 µs).

Im dritten Teil berechnet eine Station eine Merkerkette mit Rückführung,
VAR RETAIN und einer zusätzlichen Bit-Ausgabe. Vor der Zeitmessung vergleicht
das Skript auch alle RETAIN-Werte. Bei einem und acht Merkern blieb Python
aktiv. 16 Merker benötigten 13,58 µs in Python und 3,77 µs in Rust, 256 Merker
192,42 bzw. 13,84 µs. Die Messung enthält keine Checkpoint-Dateizugriffe.

Für die Grafik vergleicht das Skript zusätzlich alle Stromflusswerte und
misst getrennt den Scan allein und den Scan mit sofortigem Abruf des gesamten
Zustands über `state()` (ohne JSON-Kodierung, keine Browserzeit). Eine Station,
feste Beobachtungsuhr, acht Kontakte pro KOP-Zweig bzw. FUP als NOT-Kette:

| Plan | Scan Python → Rust (µs) | Scan + state() Python → Rust (µs) |
|---|---:|---:|
| 64 KOP-Kontakte | 6,31 → 3,97 | 15,98 → 14,90 |
| 256 KOP-Kontakte | 19,99 → 6,79 | 57,31 → 48,68 |
| 1024 KOP-Kontakte | 74,75 → 18,14 | 298,84 → 253,78 |
| 64 FUP-Blöcke | 4,17 → 3,35 | 18,97 → 17,95 |

Ein weiterer Vergleich verwendet eigene Speicher-FBs. Jeder ruft eine
BOOL-Funktion auf, behält seinen privaten Zustand und steuert ein eigenes
Ausgangsbit. Der Vergleich erfasst vor der Zeitmessung auch die privaten
Speicherzellen. Eine Instanz blieb in Python, 16 Instanzen benötigten im
Scan 37,67 → 6,38 µs und 64 Instanzen an vier Stationen 142,82 → 15,02 µs.

Der Vergleich `pou_block_scenario` kombiniert eine Funktion mit R_TRIG
oder einen eigenen Speicher-FB mit Funktion, TON und R_TRIG. Prüfuhr
1 ms, gleiche Eingänge und Scanzeitpunkte, inklusive privater Zustände.
Für diese Messung mit `-O -C codegen-units=1` bauen, auf demselben
CPU-Kern ausführen (hier Linux x86-64, CPU 3). Nur diesen Teil reproduzieren:

```sh
taskset -c 3 python3 -B - <<'PY'
from benchmarks.bench_rust_scan import RustScan, pou_block_scenario
for display in (False, True):
    print("Scan + state()" if display else "Scan")
    for edge in (True, False):
        for count in (1, 2, 4, 8, 64 if edge else 21):
            pou_block_scenario(count, RustScan(force=True), edge=edge, display=display)
PY
```

| Gruppen | Scan Python → Rust (µs) | Scan + state() Python → Rust (µs) |
|---|---:|---:|
| 1 Funktion + Flanke | 4,58 → 4,39 | 5,31 → 6,40 |
| 2 Funktion + Flanke | 7,23 → 4,43 | 8,01 → 7,09 |
| 4 Funktion + Flanke | 12,71 → 4,57 | 13,46 → 8,84 |
| 8 Funktion + Flanke | 23,25 → 4,70 | 24,66 → 12,45 |
| 64 Funktion + Flanke | 178,70 → 8,31 | 204,95 → 74,52 |
| 1 FB + TON + Flanke | 8,77 → 4,48 | 10,39 → 8,14 |
| 2 FB + TON + Flanke | 15,08 → 4,57 | 17,20 → 10,16 |
| 4 FB + TON + Flanke | 27,74 → 4,81 | 31,68 → 14,63 |
| 8 FB + TON + Flanke | 53,33 → 5,10 | 61,98 → 23,70 |
| 21 FB + TON + Flanke | 138,37 → 6,80 | 156,46 → 52,36 |

Eine einzelne Funktion mit Flanke war einschließlich Zustandsabfrage
**langsamer**. Der Test erzwingt deshalb auch Fälle unter der Auswahlgrenze;
dieses kleine Programm bleibt automatisch in Python. Keine Aussage über
Pi-, Bus- oder Echtzeitverhalten.

Für eigene Definitionen zusammen mit Analogbausteinen verwendet
`pou_analog_scenario` eine 10-ms-Prüfuhr und eine gemeinsame Rohwertfolge.
Pro Gruppe entweder eine Funktion und einen Skalierer oder einen eigenen
Speicher-FB, TON, Funktion, Skalierer und PID. Das separate Beispiel
„Reglermeldung“ nutzt die unveränderten Testwörter aller drei Stationen
mit 1-ms-Prüfuhr, nicht die 100-ms-Bedienfolge. Jeweils vollständige
`Runtime.scan()`-Aufrufe samt Übergabe, optional mit anschließender
Zustandsabfrage, sechs wechselnde Messblöcke nach 256 Vergleichsscans.
Lokale x86-64-Messung mit `-O -C codegen-units=1`:

```sh
taskset -c 3 python3 -B - <<'PY'
import json
from pathlib import Path
from benchmarks.bench_rust_scan import RustScan, compare, pou_analog_scenario
source = json.loads(Path("examples/reglermeldung.json").read_bytes())["program"]
for display in (False, True):
    print("Scan + state()" if display else "Scan")
    for pid in (False, True):
        for count in (1, 2, 4, 8, 16 if pid else 32):
            pou_analog_scenario(count, RustScan(force=True), pid=pid, display=display)
    compare([5,6,9], source, 1, RustScan(force=True), display=display, label="Reglermeldung", timed=True)
PY
```

| Gruppen | Scan Python → Rust (µs) | Scan + state() Python → Rust (µs) |
|---|---:|---:|
| 1 Funktion + SCALE | 5,10 → 4,94 | 6,22 → 7,57 |
| 2 Funktion + SCALE | 7,75 → 5,38 | 9,62 → 8,73 |
| 4 Funktion + SCALE | 13,47 → 6,07 | 16,97 → 12,22 |
| 8 Funktion + SCALE | 23,92 → 6,95 | 29,93 → 17,58 |
| 32 Funktion + SCALE | 89,64 → 13,22 | 108,83 → 44,78 |
| 1 Gruppe mit PID | 12,74 → 5,47 | 18,21 → 12,41 |
| 2 Gruppen mit PID | 22,99 → 5,68 | 32,74 → 17,03 |
| 4 Gruppen mit PID | 44,50 → 6,76 | 60,74 → 29,54 |
| 8 Gruppen mit PID | 86,95 → 8,62 | 113,67 → 51,06 |
| 16 Gruppen mit PID | 168,90 → 11,87 | 203,19 → 85,52 |
| Beispiel Reglermeldung | 10,60 → 5,20 | 13,29 → 11,04 |

Bei einer Funktion mit Skalierer war Rust mit Zustandsabfrage **langsamer**.
Dieser Plan bleibt mit 28 Wörtern unter der automatischen Grenze von 48.
Zwei Gruppen erreichen bei vier Stationen die Grenze von 50. Keine
Vorhersage für andere Programme, Raspberry Pi, PROFIBUS oder Echtzeit.

Der Standard-FB-Vergleich wechselt zwischen TON, TOF, TP, CTU, CTD, R_TRIG
und F_TRIG. Jeder FB steuert ein eigenes Ausgangsbit. Beide Varianten erhalten
dieselben Eingänge und 1 ms Zeitfortschritt je Scan. Das ist eine Prüfuhr,
kein erreichter Echtzeittakt. Die ersten 256 Scans und die Endstände der
Messblöcke werden einschließlich der privaten FB-Zustände verglichen.

| Instanzen | Scan Python → Rust (µs) | Scan + state() Python → Rust (µs) |
|---|---:|---:|
| 7 | 11,28 → 3,54 | 12,49 → 9,12 |
| 16 | 23,84 → 3,74 | 27,09 → 15,51 |
| 32 | 47,79 → 4,41 | 52,46 → 27,10 |
| 64 | 94,70 → 5,44 | 104,13 → 50,04 |

Der Analogvergleich verwendet pro Kanal ein eigenes Ausgangswort.
Bei den Reglern folgt auf einen Scan mit EN = FALSE eine Folge von
63 aktiven Schritten mit TS und Zeitfortschritt von je 10 ms. Der
Vergleich erzwingt Rust auch unterhalb der Einsatzschwelle. Die
automatische Auswahl greift in **diesem Aufbau** ab zehn Skalierern
oder vier Paaren aus Skalierer und PID. Andere Programme können die
Schwelle bei einer anderen Anzahl erreichen.

| Konfiguration | Scan Python → Rust (µs) | Scan + state() Python → Rust (µs) |
|---|---:|---:|
| 1 Skalierer | 2,36 → 3,81 | 3,41 → 5,88 |
| 9 Skalierer | 9,42 → 5,39 | 12,92 → 12,78 |
| 10 Skalierer | 10,12 → 5,56 | 14,12 → 13,56 |
| 64 Skalierer | 53,89 → 14,27 | 73,29 → 58,16 |
| 1 Paar | 4,59 → 3,88 | 6,47 → 7,40 |
| 3 Paare | 10,50 → 4,51 | 15,98 → 13,47 |
| 4 Paare | 14,00 → 4,65 | 19,77 → 15,48 |
| 32 Paare | 98,61 → 10,17 | 135,30 → 85,63 |

Der letzte Teil von `benchmarks/bench_rust_scan.py` misst gemischte Programme
(`mixed_scenario`, 10-ms-Prüfuhr). Pro Gruppe: S5.IW skalieren, VALID
und S6.I0 über TON mit 20 ms verzögern. Ohne PID auf je ein Ausgangswort
und ein Bit schreiben, mit PID den Regler über TON.Q freigeben und sein
Ausgangswort schreiben. Hier mit `-O -C codegen-units=1`, Rust auch
unterhalb der Auswahlgrenze erzwungen. Vollständige Scans einschließlich
Eingangsprüfung, Datenübergabe und Zustandsübernahme:

| Gruppen | Scan Python → Rust (µs) | Scan + state() Python → Rust (µs) |
|---|---:|---:|
| 1 SCALE + TON | 4,20 → 3,78 | 5,41 → 6,60 |
| 3 SCALE + TON | 9,58 → 4,28 | 12,06 → 10,05 |
| 4 SCALE + TON | 12,50 → 4,59 | 15,32 → 11,80 |
| 32 SCALE + TON | 87,65 → 10,44 | 106,48 → 60,32 |
| 1 SCALE + TON + PID | 6,21 → 3,84 | 8,62 → 8,55 |
| 2 SCALE + TON + PID | 10,84 → 4,05 | 14,81 → 11,95 |
| 3 SCALE + TON + PID | 15,04 → 4,39 | 21,60 → 15,29 |
| 21 SCALE + TON + PID | 98,42 → 8,88 | 131,68 → 78,49 |

Bei sofortiger Zustandsabfrage war eine einzelne Gruppe ohne PID in Rust
langsamer. Bei automatischer Auswahl werden diese konkreten Programme
ab vier Gruppen ohne PID bzw. drei mit PID nativ ausgeführt. Die Auswahl
richtet sich nach dem Plan, nicht nach der Anzahl der Gruppen.

Die Zustandsabfrage baut nach wie vor das vollständige Projekt und die
Anzeigeobjekte in Python auf. Ihr Aufwand begrenzt den Gesamtgewinn.
Das ist keine garantierte Beschleunigung, keine Messung auf dem Pi und kein
Nachweis einer kürzeren PROFIBUS-Zykluszeit.
