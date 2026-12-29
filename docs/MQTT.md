# MQTT 3.1.1: lokale Simulator-Stationswörter

Der Simulator kann ausgewählte Stationswörter unidirektional veröffentlichen. Ohne ausdrückliche Startoption bleibt der MQTT-Adapter vollständig aus: Weder beim Import noch im Standardbetrieb startet er einen Worker oder öffnet einen Socket. Der Client benötigt nur die Python-3.9-Standardbibliothek und startet selbst keinen Broker. Es gibt keine MQTT-Funktion in der Weboberfläche.

## Aktivieren und ausschalten

Voraussetzung ist ein separat vertrauenswürdig konfigurierter, rein lokaler Testbroker ohne Bridges. Der Broker muss auf der IPv4-Loopback-Adresse `127.0.0.1` am gewählten Port erreichbar sein. Beispiel für einen Simulatorstart, **keine Offline-Prüfung**:

```sh
python3 server.py --bind 127.0.0.1 --local-mqtt-port 1883 --mqtt-station 5 --mqtt-station 9
```

- Port und mindestens eine Stationsfreigabe sind gemeinsam anzugeben oder gemeinsam wegzulassen. Der Port muss zwischen `1024` und `65535` liegen und darf weder der HTTP-Port noch ein konfigurierter Modbus-Port sein. Freigaben werden mit `--mqtt-station ADRESSE` wiederholt, müssen eindeutig sein und liegen zwischen `0` und `125`, außer `2`.
- Ungültige Kombinationen werden vor dem HTTP-Bind abgelehnt. MQTT ist nur beim exakten Simulator-Bind `127.0.0.1` möglich. Das Brokerziel ist fest `127.0.0.1` (IPv4, keine DNS-Auflösung); nur der Port ist wählbar. MQTT- und Modbus-Stationsfreigaben sind unabhängig.
- Die MQTT-Freigabe gilt unverändert über einen Projektersatz hinweg. Die Momentaufnahme enthält nur die Schnittmenge der beim Start freigegebenen Adressen mit den konfigurierten Adressen der zum Abtastzeitpunkt aktiven Runtime. Zum Ausschalten den Simulator beenden und ohne beide MQTT-Optionen starten.

## Optionaler Rust-Encoder

Standard bleibt Python. Bei einem ausdrücklich freigegebenen Adapterstart
kann dem obigen Befehl `--rust-mqtt` hinzugefügt werden. Die Option ersetzt
weder Port noch Stationsfreigabe. Fehlt in der [lokal gebauten Bibliothek](RUST.md#bauen-und-prüfen)
`sentinel_mqtt_publish_v1`, endet dieser Start vor dem HTTP-Bind.
`--rust-scan` und `--rust-modbus` sind davon unabhängig.

`sentinel/native/rust_mqtt.py` prüft die Stationsfreigabe und übergibt höchstens 125
Tripel aus Adresse, IW und Soll-QW. `rust/station_image.rs` prüft das gesamte
Abbild einschließlich ungültiger und doppelter Adressen. `rust/mqtt_codec.rs`
erzeugt das vollständige PUBLISH-Paket einschließlich sortiertem JSON,
festem Topic und Längenfeld. Der größte gültige Fall mit allen 125
Stationen und allen Wörtern auf 65535 benötigt 5.825 Byte. Vor der
Rückgabe prüft Python Pakettyp, Flags, Länge und Topic. Bei einem
Encoderfehler gibt es keinen erneuten Versuch mit dem anderen Encoder.
Die Verbindungssteuerung einschließlich CONNECT, CONNACK, DISCONNECT,
Fristen und letzter Zustandsprüfung bleibt beim Python-Worker.

### Lokaler Vergleich ohne Broker

In einer separaten vertrauenswürdigen Arbeitskopie ohne laufende Dienste:

```sh
rustc -C codegen-units=1 --edition=2021 -D warnings -O --crate-type cdylib rust/scan_kernel.rs -o libsentinel_scan.so
python3 -B -m unittest tests.protocols.test_mqtt_publish tests.protocols.test_mqtt_service tests.native.test_rust_mqtt
MALLOC_ARENA_MAX=1 taskset -c 3 python3 -B -m benchmarks.bench_rust_mqtt
```

Der letzte Befehl setzt einen verfügbaren logischen CPU-Kern 3 voraus.
Die Tests vergleichen alle 65.536 Wortwerte und alle Abbildgrößen von
0 bis 125 Stationen mit Python. Sie prüfen außerdem ungültige Zeilen,
fremde Adressen, unterbrochene Übertragungen, STOP, sofortigen Wiederanlauf
und Projektwechsel mit kontrollierter Uhr. Ohne Bibliothek werden native
Prüfungen übersprungen; das genügt nicht zum Nachweis des Rust-Pfads.

Lokale Messung auf x86-64, Python 3.14.10 und rustc 1.100.1, **µs je
Paket**. Pro Größe zuerst 256 wechselnde Abbilder byteweise verglichen,
dann bei festem letztem Bild den Median von sechs Blöcken zu je 2.048
Aufrufen ermittelt, mit wechselnder Reihenfolge. Gemessen wurden die
Stationskopie samt Freigabefilter, Datenübergabe, vollständige Paketbildung
und Zustandsprüfung bei freier Sperre. Null Treffer bedeuten eine
konfigurierte, aber nicht freigegebene Station und eine leere Liste.

| Stationen | Paketbytes | Python bisher → jetzt | Rust inkl. Übergabe bisher → jetzt |
|---:|---:|---:|---:|
| 0 | 58 | 12,31 → 11,57 | 8,21 → 6,76 |
| 1 | 100 | 11,21 → 12,28 | 5,83 → 7,20 |
| 2 | 144 | 12,27 → 13,59 | 6,16 → 7,56 |
| 16 | 746 | 25,51 → 25,67 | 11,81 → 12,81 |
| 63 | 2.730 | 61,75 → 63,25 | 27,82 → 29,87 |
| 125 | 5.325 | 109,53 → 109,45 | 48,28 → 49,63 |

Für **bisher** in einer getrennten Kopie von `b4a4088` denselben heutigen
`benchmarks/bench_rust_mqtt.py` verwenden. Nur `, handoff=True` beim
Callback-Aufbau weglassen und die Freigabe mit `if not guard:` prüfen:
Das frühere `current()` lieferte direkt einen Wahrheitswert. Beide Messungen
verwenden dieselben Eingangswörter und eine feste Watchdog-Uhr. Der neue
Pfad prüft zusätzlich die einmalige Übergabe mit 1 ms simulierter Reserve.
Die zusätzliche Prüfung war in den meisten Fällen langsamer. Einzelne
kleinere Werte belegen keine allgemeine Beschleunigung.

Separat blieben in 3.072 vollständigen Speicherdialogen gegenüber
`b4a4088` alle 4.765.692 ausgehenden Bytes gleich: dieselben sechs Größen,
je 256 Bilder und beide Encoder, feste Test-Client-ID, CONNACK byteweise,
CONNECT, PUBLISH und DISCONNECT. Die Dialoge sind nicht Teil der Zeitmessung.

Die Zeiten betreffen weder TCP noch einen SPS-Scan. Sie ändern das
Sendeintervall nicht und belegen keine Broker-, Pi- oder Echtzeitleistung.

## Datenformat und Sendeverhalten

Einziges Topic: `sentinel/simulator/v1/words`. Der Payload ist kompaktes UTF-8-JSON, beispielsweise:

```json
{"version":1,"stations":[{"address":5,"inputs":3072,"outputs":0}]}
```

Stationen sind nach Adresse aufsteigend sortiert. `inputs` ist das gehaltene simulierte Eingangswort (`IW`), `outputs` das simulierte Sollausgangswort (`QW`); beide sind Ganzzahlen von `0` bis `65535`. Sollausgänge sind keine physische Rückmeldung. Es werden keine Namen oder sonstigen Projektdaten veröffentlicht. Gibt es in einer verfügbaren Momentaufnahme keine freigegebene Station, lautet der Payload `{"version":1,"stations":[]}`. Ist die Momentaufnahme wegen eines belegten Simulator-Locks oder Abschaltens nicht verfügbar, wird dagegen keine Telemetrie gesendet. Ein Callback-Ergebnis mit einer nicht freigegebenen Station wird nicht gesendet.

Der begrenzte Daemon-Worker öffnet pro Durchlauf höchstens eine Verbindung. Frühestens eine Sekunde nach dem Ende des letzten Durchlaufs beginnt der nächste reguläre Durchlauf. CONNECT verwendet MQTT 3.1.1 (Level 4), Clean Session, Keep Alive `0` und eine zufällige portable Client-ID pro Adapter ohne Gerätebezug. Erst nach exakt `20 02 00 00` (erfolgreiches CONNACK ohne vorhandene Sitzung) wird einmal abgetastet: Der Simulator kopiert die Werte unter seinem Lock und merkt sich für die Nachprüfung Runtime-Identität, Betriebsart und STOP-Zähler. Die Werte werden beim Senden nicht erneut abgetastet.

### Welche Probe darf gesendet werden?

Nach der Paketbildung und dem Setzen des Socket-Timeouts prüft der
Simulator die gespeicherte Identität. Der Worker prüft sein Restbudget.
Erst danach gibt der Simulator dieselbe Probe **einmalig** frei. Dabei
liest er die Zeitreserve zwischen zwei Watchdog-Prüfungen und vergleicht
anschließend Runtime, Betriebsart und STOP-Zähler. Auch ein inhaltsgleicher
Projektersatz oder STOP mit sofortigem RUN verwirft die alte Probe.

Der bereits gesetzte Timeout muss ins Restbudget passen. Vorsichtshalber
muss die darüber hinaus verbleibende Zeit das **gesamte** Intervall zwischen
den beiden Watchdog-Lesungen abdecken. Bei belegter Sperre, zu wenig Zeit
oder gescheiterter Prüfung entfällt die Veröffentlichung. Beispiel: Wird
während des Zeitabgleichs aus RUN mit Soll-QW 1 ein STOP, wird die 1
verworfen. Eine spätere Verbindung kann eine neue Probe mit Soll-QW 0
liefern. Die alte Probe wird weder ersetzt noch erneut versucht.

Der Simulator wartet bei der Prüfung nicht auf die Sperre und hält sie
bei keinem Socket-Aufruf. Auch bei einer Ausnahme in der Webschleife
endet die Freigabe vor dem Schließen des ersten Adapters. Bei regulärem
Verbindungsende wird nach Möglichkeit DISCONNECT gesendet; der Socket
wird beim Verlassen des Durchlaufs geschlossen. Ein Verbindungs- oder
Protokollfehler beendet den Worker ohne automatischen Neustart.

Die [Taktüberwachung](../README.md#taktüberwachung-und-wiederanlauf) prüft
auch beim Kopieren und vor der PUBLISH-Übergabe. Bei Taktausfall oder
ab 1.500 ms seit dem zur Kopie gehörenden erfolgreichen Takt wird die
Probe nicht veröffentlicht.

Pro Verbindung gibt es höchstens ein PUBLISH (QoS 0, DUP und RETAIN aus, ohne Packet Identifier und ohne PUBACK). Eine neue Probe in STOP enthält das gehaltene IW und Soll-QW null. Weder diese Probe noch ihr Ausbleiben bestätigt einen physischen Ausgangszustand.

Das Software-Zeitbudget pro Durchlauf beträgt zwei Sekunden, einschließlich Verbindungsaufbau, Senden und gegebenenfalls fragmentiertem CONNACK. Stop und Fristüberschreitungen werden nach Best Effort berücksichtigt; der Join wartet höchstens 0,5 Sekunden. Nach der jeweils letzten Prüfung und vor dem Eintritt in `connect` oder `sendall` bleibt ein Scheduling-Fenster. In diesem Fenster kann ein Stop noch von einem Socket-Aufruf gefolgt werden; bei PUBLISH können nach einem Projektersatz oder SPS-STOP noch Werte des alten Stands gesendet werden. Projektwechsel und Stop sind nicht atomar mit dem Socket-Aufruf. Ein bereits laufender Aufruf lässt sich dadurch nicht widerrufen. Zeitbudget und Join begrenzen die Software-Wartezeiten, garantieren aber keine exakte OS-Laufzeit oder rechtzeitige Schließung bei einem noch laufenden Aufruf.

## Grenzen

Klartext ohne Authentifizierung oder Credentials. Der Simulator kennt keine Benutzerrollen und kontrolliert weder den Zugriff auf den Broker noch dessen Weiterleitung. Loopback ersetzt keinen vertrauenswürdig konfigurierten Testbroker ohne Bridges. Keine fremden Broker, kein Subscribe, keine Steuerung, keine Remote-Konfiguration und keine Freigabe für Live, PROFIBUS-DP oder Hardware. QoS 0 und ein erfolgreicher lokaler Sendeaufruf belegen keine Zustellung.

## Protokollbelege und Offline-Prüfung

Quelle: [OASIS Standard, MQTT Version 3.1.1, 29. Oktober 2014](https://docs.oasis-open.org/mqtt/mqtt/v3.1.1/os/mqtt-v3.1.1-os.html). Die folgenden Angaben unterscheiden Normbeispiele und daraus bzw. aus den Paketregeln abgeleitete Testvektoren:

| Herkunft | Fundstelle | Prüfdaten (Bytes in Hex) |
| --- | --- | --- |
| Normbeispiel | §§ 1.5.3, 1.5.3.1, Abb. 1.2: UTF-8 mit Zwei-Byte-Längenpräfix | `A` + U+2A6D4 → `00 05 41 F0 AA 9B 94` |
| Normbeispiele | § 2.2.3, Tabelle 2.4: Remaining Length | 64 → `40`; 128 → `80 01`; 321 → `C1 02` |
| Abgeleiteter Testvektor | § 3.1: CONNECT mit Client-ID `abc` | `10 0F 00 04 4D 51 54 54 04 02 00 00 00 03 61 62 63` |
| Abgeleiteter Testvektor | § 3.2: erfolgreiches CONNACK ohne vorhandene Sitzung | `20 02 00 00` |
| Abgeleiteter Testvektor | §§ 3.3, 4.3.1, 4.7.3: PUBLISH mit QoS 0, Topic `t/ä`, Payload `b"1"` | `30 07 00 04 74 2F C3 A4 31` |
| Normabbildung | § 3.14, Abb. 3.35: DISCONNECT | `E0 00` |

`t/ä` ist nur ein Codec-Testvektor; der Adapter veröffentlicht ausschließlich auf dem festen oben genannten Topic. Die abgeleiteten Bytes stammen nicht aus einer fremden Referenzimplementierung oder aus einem Netzwerk-Mitschnitt.

Gezielte Offline-Prüfung im Projektverzeichnis, mit Testdoubles statt echten Sockets, ohne Broker, Listener oder Geräte:

```sh
python3 -B -m unittest tests.protocols.test_mqtt_publish tests.protocols.test_mqtt_service
```

Diese Prüfung belegt keine TCP- oder Broker-Interoperabilität und keine Hardwarefunktion.
