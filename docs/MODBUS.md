# Modbus TCP: Simulator lokal auslesen

Der Modbus-TCP-Adapter ist standardmäßig vollständig aus: Ohne die beiden
Optionen unten startet weder ein Adapter-Worker noch ein Modbus-Listener.
Es gibt keinen impliziten Modbus-Port. Der Adapter unterstützt ausschließlich
**FC04 (Read Input Registers)**. Er verändert keine Eingänge, schaltet keine
Ausgänge, startet keinen Zyklus und greift nicht auf Live, PROFIBUS-DP, Bus
oder Hardware zu. Die Web-API bleibt davon getrennt.

## Gemeinsame Offline-Referenz für drei Protokolle

Im Projektordner `python3 -B -m unittest -v tests.protocols.test_shared_words`
ausführen. Der [Vergleich](../tests/protocols/test_shared_words.py) übergibt
dieselben zwei gespeicherten Zustände an FC04, [MQTT](MQTT.md) und
[OPC UA](OPCUA.md). Nach einem Scan von S125 stehen im Register 250
das IW 65535 und im Register 251 das Soll-QW 32769 (hex `80 01`).
STOP hält das IW und setzt das Soll-QW ohne weiteren Scan auf 0.
Geprüft werden beide vollständigen FC04-Antworten, die MQTT-PUBLISH-Pakete
und die UInt16-Werte mit Status Good im OPC-UA-Testdoppel. Kein Netzwerk,
keine echte SDK-Verbindung oder physische Rückmeldung. Im Betrieb lesen die
Adapter unabhängig voneinander, nicht zwangsläufig im gleichen Zyklus.

Mit der [lokal gebauten Rust-Bibliothek](RUST.md#bauen-und-prüfen) führt
derselbe Testbefehl zusätzlich zwei Prüfungen aus. Ohne Bibliothek sind
sie als übersprungen markiert:

- Der Test erzwingt den nativen BOOL-Scan für das kurze Programm und prüft
  die tatsächlichen Aufrufe der Rust-Codecs für FC04 und MQTT. Beide
  erhalten dieselben Worttripel aus Adresse, IW und Soll-QW. Es gelten
  dieselben festen Antwortbytes und OPC-UA-Sollwerte wie für Python.
- Nach der Aufnahme des RUN-Bilds simuliert der Test eine Ablehnung des
  nächsten Scans an der Rust-Schnittstelle. Das neue IW 0 wird nicht
  übernommen. Der Kern geht in STOP und löscht das Soll-QW. Auch nach
  einem **expliziten** Wechsel zurück in RUN ohne weiteren Scan bleibt
  das vorherige RUN-Bild gesperrt: keine alte FC04-Datenantwort, kein
  altes PUBLISH, keine weitere Freigabe der alten OPC-UA-Wertgruppe.
  Neue Abfragen liefern IW 65535 und Soll-QW 0. Geprüft wird die Freigabe
  vor der Übergabe, nicht der Rückruf bereits gesendeter Daten.

## Bedienung (manuell; hier nicht ausgeführt)

Den Simulator im Projektverzeichnis zum Beispiel so starten:

```sh
python3 server.py --bind 127.0.0.1 --local-modbus-port 1502 --modbus-station 5 --modbus-station 6
```

`--local-modbus-port` und mindestens ein `--modbus-station` müssen gemeinsam
angegeben werden. Zulässig sind Ports von 1024 bis 65535; der Modbus-Port
muss sich vom Web-Port unterscheiden (im Beispiel bleibt der Web-Port 8080).
Für den Adapter muss der Simulator exakt an `127.0.0.1` gebunden sein.
Jedes `--modbus-station` nimmt genau eine eindeutige Adresse von 0 bis 125
an; Adresse 2 ist ausgeschlossen. Ungültige Kombinationen werden vor dem
Binden abgewiesen. Eine Startmeldung wird erst nach erfolgreichem Bind/Listen
versucht. Diagnosemeldungen auf der Standardfehlerausgabe können fehlen;
ihr Ausbleiben ist kein verlässliches Statussignal. Ein Adapterfehler beendet
den Websimulator nicht. Es gibt keinen automatischen Wiederanlauf.

Für einen ausdrücklich freigegebenen manuellen Verbindungstest wäre am
selben Rechner im Client **Modbus TCP**, Ziel `127.0.0.1:1502`, Unit-ID
`255` (`0xFF`) und **FC04** zu wählen. Mit Startadresse `10` und Anzahl `4`
lassen sich die vier Register der Stationen 5 und 6 in einer Anfrage lesen,
wenn beide im aktiven Simulatorprojekt konfiguriert sind. Startadressen
auf dem Draht sind nullbasiert; die Anzeige des Clients kann davon abweichen.
Die Unit-ID wird unverändert zurückgegeben und wählt keine Station aus.
Zum Abschalten den Simulator beenden und ohne beide Optionen neu starten.
Diese Anleitung wurde nicht ausgeführt; echte TCP-Interoperabilität mit
einem Client ist nicht geprüft und der Verbindungstest bleibt gesperrt.

## Optionaler Rust-Codec

Ohne Zusatzoption beantwortet Python die Anfragen. Wer den lokalen Adapter
ausdrücklich betreiben darf, kann dem Startbefehl oben `--rust-modbus`
hinzufügen. Dazu die Bibliothek zuvor [lokal bauen](RUST.md#bauen-und-prüfen).
Fehlt `sentinel_modbus_reply_v1`, bricht dieser Start **vor dem Öffnen
der Listener** ab. Eine ältere Bibliothek kann für `--rust-scan` weiter
verwendet werden. Beide Optionen sind unabhängig. Für kleine Abbilder
kann der Python-Codec schneller sein.

- Der Python-Worker begrenzt das Einlesen über den MBAP-Header. Er behält
  Stationsfreigabe, nicht blockierende Kopie, Zeitbudget und Stoppprüfung
  vor dem Senden. Der Rust-Code hat weder Socket noch Zugriff auf die Runtime.
- `rust/modbus_codec.rs` prüft das vollständige Telegramm. Nur eine zulässige
  FC04-Anfrage fordert ein Abbild an. Erst dann ruft `sentinel/native/rust_modbus.py`
  die Abbildfunktion einmal auf. Für die zweite Auswertung erhält Rust
  dieselbe Anfrage und maximal 125 Zeilen (Adresse, IW, QW als lokale
  16-Bit-Werte). Das gesamte Abbild muss gültig sein. Die Antwort entsteht
  in einem eigenen Puffer in Netzwerk-Bytefolge. Kein Wiederholen bei Fehler.
- Eine leere Freigabeschnittmenge ergibt `02`, ein nicht verfügbares Abbild
  `04`. STOP der Runtime lässt IW lesbar und setzt Soll-QW auf null.
  Beenden des Adapters ist davon getrennt. Für beide Codecs gilt die
  [letzte Prüfung vor der Datenantwort](#letzte-prüfung-vor-der-fc04-datenantwort).

### Offline-Vergleich

Im vertrauenswürdigen, separaten Arbeitsverzeichnis ohne laufenden Dienst:

```sh
rustc -C codegen-units=1 --edition=2021 -D warnings -O --crate-type cdylib rust/scan_kernel.rs -o libsentinel_scan.so
python3 -B -m unittest tests.protocols.test_modbus_read tests.protocols.test_modbus_service tests.native.test_rust_modbus
MALLOC_ARENA_MAX=1 taskset -c 3 python3 -B -m benchmarks.bench_rust_modbus
```

Der letzte Befehl setzt einen verfügbaren logischen CPU-Kern 3 voraus.
Die Tests prüfen unter anderem alle 65.536 Startadressen für zwei Register,
alle Funktionsbytes, Lücken, das Maximum von 125 Registern, ungültige
Abbilder, Projektwechsel, Zeitüberschreitung und Stopp während der
Abbildabfrage. Ohne Bibliothek werden native Tests übersprungen.

Lokale Messung auf x86-64, Python 3.14.10 und rustc 1.100.1, **µs pro
vollständigem Antwortaufruf**. Pro Zeile zuerst 256 Telegramme mit
wechselnden Transaktions- und Unit-IDs byteweise verglichen, dann Median
aus sechs Blöcken zu je 2.048 Anfragen mit wechselnder Reihenfolge.
Bei FC04 einschließlich `Simulator.modbus_snapshot`, freier Sperre,
Stationsfilter, Datenübergabe und Antwortbytes. Alle angegebenen Stationen
waren freigegeben. FC06 wird ohne Abbild abgewiesen.

| Anfrage | Stationen | Register | Python | Rust inkl. Übergabe |
|---|---:|---:|---:|---:|
| FC04 | 1 | 2 | 3,07 | 3,97 |
| FC04 | 16 | 2 | 9,30 | 7,81 |
| FC04 | 16 | 32 | 10,41 | 8,10 |
| FC04 | 63 | 125 | 30,24 | 17,78 |
| FC04 | 125 | 2 | 47,97 | 33,54 |
| FC04 | 125 | 125 | 53,34 | 33,40 |
| FC06 abgewiesen | 1 | 1 | 0,80 | 1,13 |

Die Messung betrifft nur die Antwortbildung bei konstantem Prozessabbild,
nicht den SPS-Zyklus, den Stream-Empfang oder die Übertragung. Kein
Nachweis für Raspberry Pi, TCP-Interoperabilität oder Echtzeit.

### Kosten der letzten Prüfung im Speichertransport

Nach demselben lokalen Bau: `MALLOC_ARENA_MAX=1 taskset -c 3 python3 -B -m benchmarks.bench_rust_modbus --stream`.
Diese zweite Messung umfasst auch `serve_client`: zwei Speicherströme
mit je 128 Anfragen, Header und Rumpf getrennt, kontrollierte konstante
Uhr, Stoppsignal inaktiv, Aufbereitung, Timeout-Einstellung im Doppel
und Übergabe der Bytes. Die vollständigen Antworten jedes Blocks werden
mit den vorher ermittelten Referenzbytes verglichen. Kein Socket, Listener
oder laufender SPS-Zyklus. Wie oben sechs Blöcke mit je 2.048 Anfragen
und wechselnder Reihenfolge der Codecs.

Historischer Vergleich mit `0973421` auf derselben lokalen x86-64-CPU 3, Python
3.14.10 und derselben Rust-Bibliothek. Für den historischen Vergleich zwei
Kopien von `c4ad29e` verwenden. Damals lagen alle Module im Hauptverzeichnis:
`bench_rust_modbus.py --stream` statt `-m benchmarks.bench_rust_modbus --stream`.
Für die alte Variante `modbus_read.py` und `server.py` aus `0973421` einsetzen,
in `_exchange` den Import von `_word_callbacks` entfernen,
`snapshot = lambda: Simulator.modbus_snapshot(sim, allowed)` statt des
Callback-Paars einsetzen und `current=current` beim Aufruf weglassen.
Alle anderen Bedingungen und Eingaben gleich. Median in µs je Anfrage:

| Funktion | Stationen | Register | Python alt → neu | Rust alt → neu |
|---|---:|---:|---:|---:|
| FC04 | 1 | 2 | 5,04 → 5,69 | 6,00 → 6,68 |
| FC04 | 16 | 2 | 10,05 → 10,67 | 9,04 → 9,76 |
| FC04 | 16 | 32 | 11,05 → 11,71 | 8,98 → 9,84 |
| FC04 | 63 | 125 | 27,99 → 28,30 | 17,54 → 18,28 |
| FC04 | 125 | 2 | 42,68 → 42,44 | 28,59 → 29,11 |
| FC04 | 125 | 125 | 46,98 → 46,48 | 28,83 → 29,42 |
| FC06 abgewiesen | 1 | 1 | 2,99 → 3,08 | 3,54 → 3,74 |

Die letzte Prüfung kostet meist zusätzliche Zeit. Die kleinen Unterschiede
bei 125 Stationen mit Python belegen keine Beschleunigung durch die Prüfung.
Bei einem einzelnen Teilnehmer ist der Rust-Codec langsamer als Python, bei
den größeren FC04-Fällen hier schneller. Keine Aussage über echte TCP-Latenz,
Raspberry Pi oder Echtzeit.

### Zeitabgleich bei der Übergabe

Der heutige `--stream`-Vergleich verwendet zusätzlich eine feste Watchdog-Uhr
und prüft jede vorbereitete Datenantwort nach der letzten Zeitabfrage.
Für den direkten Vergleich in einer separaten Kopie von `859cbcd` denselben
heutigen `benchmarks/bench_rust_modbus.py` verwenden. Nur in der alten
Kopie `, handoff=True` beim Aufruf von `_word_callbacks` weglassen.
Beide Läufe verwenden dieselbe lokale Rust-Bibliothek, CPU 3 und die
[oben beschriebenen Eingaben und Messblöcke](#kosten-der-letzten-prüfung-im-speichertransport).
Die frühere Messreihe zu `0973421` ist **kein** Ausgangswert für diesen Vergleich.

Median in µs je Anfrage auf x86-64, Python 3.14.10 und rustc 1.100.1:

| Funktion | Stationen | Register | Python bisher → jetzt | Rust bisher → jetzt |
|---|---:|---:|---:|---:|
| FC04 | 1 | 2 | 6,86 → 9,65 | 7,67 → 10,62 |
| FC04 | 16 | 2 | 11,70 → 14,25 | 10,76 → 13,70 |
| FC04 | 16 | 32 | 12,53 → 15,51 | 10,63 → 13,81 |
| FC04 | 63 | 125 | 29,43 → 32,49 | 19,66 → 22,36 |
| FC04 | 125 | 2 | 43,37 → 46,40 | 31,00 → 33,49 |
| FC04 | 125 | 125 | 47,52 → 57,27 | 31,04 → 41,72 |
| FC06 abgewiesen | 1 | 1 | 3,12 → 4,86 | 3,57 → 5,64 |

Die zusätzlichen Prüfungen waren in allen gemessenen Fällen langsamer.
Der Rust-Codec war bei einer Station langsamer als Python, bei 16 bis
125 Stationen schneller. Gemessen wurde der Speichertransport, kein
SPS-Scan, keine TCP-Verbindung und kein Raspberry Pi.

Separater Bytevergleich gegen `859cbcd`: die sieben Fälle der Tabelle
sowie FC04 mit Anzahl 0 und mit drei angefragten Registern bei nur einer
Station. Pro Fall und Codec 256 Transaktions- und Unit-IDs. Alle 4.608
Antworten (336.384 Byte) stimmten überein. In jedem Teststrom blieben
nach 128 Anfragen die Bytes der zusätzlich angehängten Anfrage ungelesen.

## Register und E/A-Bindungen

| Nullbasierte Adresse | Bindung | Inhalt |
| --- | --- | --- |
| `2 × Stationsadresse` | `S<Adresse>.IW` | Gehaltenes Eingangsabbild, Bit 0 ist `I0`, Bit 15 ist `I15` |
| `2 × Stationsadresse + 1` | `S<Adresse>.QW` | Sollausgangsabbild, Bit 0 ist `Q0`, Bit 15 ist `Q15` |
| `10` / `11` | `S5.IW` / `S5.QW` | Eingangs- / Sollausgangswort der Station 5 |
| `12` / `13` | `S6.IW` / `S6.QW` | Eingangs- / Sollausgangswort der Station 6 |
| `18` / `19` | `S9.IW` / `S9.QW` | Eingangs- / Sollausgangswort der Station 9, nur bei eigener Freigabe und Konfiguration |

Jedes Wort belegt ein Register (U16, High-Byte zuerst). `IW` ist das
gehaltene Eingangsabbild, nicht die zuletzt gerechnete Probe. `QW` ist keine
physische Rückmeldung; in STOP ist `QW` null. Beispielsweise bedeutet
`S5.IW = 0x0401`, dass `S5.I10` und `S5.I0` gesetzt sind. `S6.QW = 0x0002`
steht für den Sollausgang `S6.Q1`.

Die Startoptionen erlauben **ganze Stationswörter**, keine einzelnen Symbole
oder Bits. Freigegeben wird nur die Schnittmenge der beim Start angegebenen
und im **aktuellen** Simulatorprojekt konfigurierten Adressen. Das gilt auch
nach erfolgreichem Projektersatz: Eine fehlende Station hinterlässt eine
Lücke; eine neue Station an einer nicht freigegebenen Adresse bleibt
unsichtbar. Ist eine freigegebene Adresse im neuen Projekt wieder belegt,
liest der Adapter die Wörter dieses neuen Projekts. Die Freigabe ist an die
Adresse gebunden, nicht an einen Stationsnamen oder ein bestimmtes Projekt.

Eine FC04-Anfrage liest 1 bis 125 zusammenhängende Register aus höchstens
einer Momentaufnahme. Eine Lücke im Bereich oder ein Ende oberhalb von
`0xFFFF` ergibt Exception `02`, ohne Teilantwort oder Ersatznullen. Ein
nicht verfügbarer Stand (etwa bei belegtem Simulatorlock) oder eine
fehlerhafte bzw. inkonsistente Momentaufnahme ergibt `04`. Der Adapter
wartet nicht auf den Lock und löst keine Aktualisierung aus.

### Letzte Prüfung vor der FC04-Datenantwort

Der Simulator merkt sich beim Kopieren die Runtime, den Modus und den
STOP-Zähler. Nach dem Aufbereiten und dem Einstellen des Sendetimeouts
prüft der Worker diese Bindung. Erst nach der anschließenden Budgetprüfung
gibt der Simulator **dieselbe Kopie einmalig** frei. Dafür liest er unter
der Simulatorsperre die Zeitreserve zwischen zwei Watchdog-Prüfungen und
vergleicht danach Runtime, Betriebsart und STOP-Zähler. Er wartet nicht
auf die Sperre und hält sie nicht beim Senden. Die Freigabe gilt nur für
diese Anfrage. Auch bei identischen Projektdateien macht ein Austausch
der Runtime die Kopie ungültig. MQTT verwendet einen getrennten Stand.

- **STOP, STOP und erneutes RUN, Projektwechsel oder belegte Sperre
  bei der letzten Prüfung:** keine Datenantwort, Verbindung endet.
  Die vorbereiteten Wörter werden weder durch Nullen ersetzt noch aus
  einem anderen Scan nachgeladen. Nach einer unterbrochenen Verbindung
  muss der Client erneut verbinden und den aktuellen Stand neu lesen.
- **Neue Abfrage in STOP:** Die gehaltenen Eingänge bleiben lesbar,
  Sollausgänge sind null. Eine schon bei der ersten Abfrage nicht
  erhältliche Momentaufnahme liefert unverändert Exception `04`.
  Exception-Antworten enthalten keine Stationswörter und benötigen daher
  keine letzte Abbildfreigabe.
- **Weitere Scans im selben RUN:** Der Client erhält eine Momentaufnahme,
  nicht zwingend das neueste Wort. Die [Taktüberwachung](../README.md#taktüberwachung-und-wiederanlauf)
  prüft beim Kopieren und bei der Freigabe. Bei Taktausfall gibt es
  keine neue Datenprobe. Ist die Kopie bei der Übergabe bereits 1.500 ms
  seit dem zugehörigen erfolgreichen Takt alt, entfällt die Datenantwort.
- **Zeitbudget:** Die externe Stoppabfrage zählt zum Zeitbudget, auch
  beim Empfang und bei Ausnahmeantworten. Für Datenantworten muss nach
  Abzug des gesetzten Timeouts noch das gesamte Intervall zwischen den
  beiden Watchdog-Lesungen ins Restbudget passen. Sonst endet die
  Verbindung ohne Antwort und ohne Lesen der nächsten Anfrage. Kein
  zweiter Freigabeversuch und keine Verlängerung des Timeouts.

Beispiel aus dem Speicherdoppel: Bei IW = 1 und QW = 1 erfolgte STOP
während der Zeitabfrage nach dem ersten Abgleich. Früher ging trotzdem
QW = 1 an `sendall`, jetzt wird die Antwort verworfen. Die neue Anfrage
in STOP liefert IW = 1 und QW = 0. **Letzte Prüfung und Übergabe sind
nicht atomar.** Nach der jeweiligen letzten Zustandsprüfung bleibt ein
Zeitfenster. Wenn STOP erst innerhalb von `sendall` eintrifft, kann die alte
Antwort den Client noch erreichen. Das wurde mit einer angehaltenen
Speicherausgabe für beide Codecs geprüft. Keine Garantie einer TCP-Zustellung,
keine physische Abschaltbestätigung.

## Zugriffs- und Protokollgrenzen

Nur IPv4-Loopback: Der Listener bindet an `127.0.0.1` und akzeptiert nur
Clients von `127.0.0.1`. Modbus TCP ist hier **Klartext ohne Anmeldung,
Verschlüsselung oder Rechte pro Client**. Lokale Prozesse mit Zugriff auf
Loopback können die freigegebenen Wörter auslesen. Nicht über Tunnel,
Proxys oder Portweiterleitungen zugänglich machen. Nur Adressen freigeben,
deren vollständige E/A-Wörter lokal offengelegt werden dürfen.

Der Adapter bedient einen Client zugleich, mit kleiner begrenzter
Warteschlange und höchstens 128 ADUs je Verbindung. Pro ADU gilt ein gemeinsames
Softwarebudget von zwei Sekunden, gemessen mit einer monotonen Uhr. Empfang,
Verarbeitung und Senden teilen sich dieses Budget; blockierende Socket-Aufrufe
werden mit der jeweils verbleibenden Zeit begrenzt. Das Betriebssystem
garantiert keine Rückkehr innerhalb dieser Frist; bereits gesendete Bytes
werden nicht zurückgenommen. Unvollständige Frames, Zeitüberschreitungen,
Protokoll- oder I/O-Fehler beenden die Verbindung.

Beim Beenden des Simulators signalisiert der Adapter dem Worker den Stopp
und wartet nur begrenzt auf dessen Ende (`join`). Ein bereits laufender
blockierender Aufruf, etwa ein Empfang, kann danach noch laufen und wird
nicht widerrufen. Sobald der Worker den Stopp erkennt, beginnt er keine
weitere Antwort und räumt seine Sockets auf. Eine sofortige Freigabe des
Listeners oder der Clientverbindung ist nicht garantiert.

Jedes ADU hat einen MBAP-Header: Transaktions-ID (2 Byte), Protocol-ID
(`0`, 2 Byte), Länge (2 Byte, zählt Unit-ID und PDU) und Unit-ID (1 Byte),
danach die PDU. Mehrbytefelder sind Big Endian. Die Länge ist 2 bis 254,
die Gesamtgröße `6 + Länge` und höchstens 260 Byte; keine CRC. Die Antwort
übernimmt Transaktions- und Unit-ID und berechnet die Länge neu. Bei gültigem
MBAP ergibt eine ungültige FC04-Struktur oder Registeranzahl `03` und ein
nicht unterstützter normaler Funktionscode (1 bis 127, darunter alle
Schreibfunktionen) `01` ohne Snapshot. Exception-PDUs bestehen aus
`Funktionscode | 0x80` und Exception-Code. Fehlerhafte MBAP-Daten, fehlender
Funktionscode oder Codes `0` bzw. `128` bis `255` führen zum Abbruch ohne
Modbus-Antwort.

## Offline-Referenzvektoren

Alle Werte unten sind Hexbytes, keine Netzwerkanfragen. Für den ersten
Vektor enthält das Test-Doppel Station 4 mit `IW = 0x000A` und `QW = 0xBEEF`;
die Anfrage liest nur `IW`. Der Vektor übernimmt das FC04-PDU-Beispiel der
Anwendungsspezifikation §6.4: Register Nr. 9 entspricht der Drahtadresse
`0x0008` und liefert `0x000A`. Im separaten STOP-Beispiel werden beide
Wörter angefordert; dort ist `QW = 0x0000`. Der MBAP-Header (`12 34 … FF`)
ist eine eigene Ergänzung. Weitere Vektoren verwenden denselben Header;
auch ihre Rahmen sind eigene Beispiele.

| Fall | Anfrage | Erwartete Antwort |
| --- | --- | --- |
| FC04-Referenz | `12 34 00 00 00 06 FF 04 00 08 00 01` | `12 34 00 00 00 05 FF 04 02 00 0A` |
| Zwei Wörter einer Station, z. B. in STOP | `12 34 00 00 00 06 FF 04 00 08 00 02` | `12 34 00 00 00 07 FF 04 04 00 0A 00 00` |
| Bereich enthält Lücke, wenn nur Station 4 enthalten ist | `12 34 00 00 00 06 FF 04 00 09 00 02` | `12 34 00 00 00 03 FF 84 02` |
| Ende oberhalb von `0xFFFF` | `12 34 00 00 00 06 FF 04 FF FF 00 02` | `12 34 00 00 00 03 FF 84 02` |
| Ungültige Menge: 0 Register | `12 34 00 00 00 06 FF 04 00 08 00 00` | `12 34 00 00 00 03 FF 84 03` |
| FC06 (Schreiben) wird abgewiesen | `12 34 00 00 00 06 FF 06 00 08 00 01` | `12 34 00 00 00 03 FF 86 01` |
| Momentaufnahme nicht verfügbar | `12 34 00 00 00 06 FF 04 00 08 00 01` | `12 34 00 00 00 03 FF 84 04` |
| Protocol-ID ungleich 0 | `12 34 00 01 00 06 FF 04 00 08 00 01` | Keine Antwort, Verbindung abbrechen |

Gezielte Modbus-Offline-Tests im Projektverzeichnis:

```sh
python3 -B -m unittest tests.protocols.test_modbus_read tests.protocols.test_modbus_service
```

Die Nachweise sind auf Speicherbytes und In-Memory-Doubles beschränkt.
Sie verwenden keine echten Sockets, Listener oder Loopback-Verbindungen,
kein Netzwerk und keine Geräte; sie starten keinen Simulatorzyklus. Die
Tabelle beschreibt erwartete Ergebnisse und ist kein Testprotokoll.

## Öffentliche Referenzen

- [MODBUS Application Protocol Specification V1.1b3](https://www.modbus.org/file/secure/modbusprotocolspecification.pdf),
  26.04.2012: §4.1–4.2, S. 5 (PDU-Größen und Big Endian); §4.3, S. 6
  (Datenmodell); §6.4, S. 16–17 (FC04, Referenzbeispiel und Ablaufdiagramm);
  §7, S. 47–48 (Exception-Antworten und Codes).
- [MODBUS Messaging on TCP/IP Implementation Guide V1.0b](https://www.modbus.org/file/secure/messagingimplementationguide.pdf),
  24.10.2006: §3.1.2–3.1.3, S. 4–6 (TCP-ADU und MBAP); §4.4.1.2,
  S. 22–23 (Transaktions- und Unit-ID); §4.4.2, S. 29 (Protocol-ID);
  §4.4.2.5, S. 31–32 (Antwortaufbau).
