# Modbus TCP: Simulator lokal auslesen

Der Modbus-TCP-Adapter ist standardmäßig vollständig aus: Ohne die beiden
Optionen unten startet weder ein Adapter-Worker noch ein Modbus-Listener.
Es gibt keinen impliziten Modbus-Port. Der Adapter unterstützt ausschließlich
**FC04 (Read Input Registers)**. Er verändert keine Eingänge, schaltet keine
Ausgänge, startet keinen Zyklus und greift nicht auf Live, PROFIBUS-DP, Bus
oder Hardware zu. Die Web-API bleibt davon getrennt.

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
- `modbus_codec.rs` prüft das vollständige Telegramm. Nur eine zulässige
  FC04-Anfrage fordert ein Abbild an. Erst dann ruft `rust_modbus.py`
  die Abbildfunktion einmal auf. Für die zweite Auswertung erhält Rust
  dieselbe Anfrage und maximal 125 Zeilen (Adresse, IW, QW als lokale
  16-Bit-Werte). Das gesamte Abbild muss gültig sein. Die Antwort entsteht
  in einem eigenen Puffer in Netzwerk-Bytefolge. Kein Wiederholen bei Fehler.
- Eine leere Freigabeschnittmenge ergibt `02`, ein nicht verfügbares Abbild
  `04`. STOP der Runtime lässt IW lesbar und setzt Soll-QW auf null.
  Beenden des Adapters ist davon getrennt. Wie beim Python-Codec kann sich
  der Zustand seit der Momentaufnahme geändert haben.

### Offline-Vergleich

Im vertrauenswürdigen, separaten Arbeitsverzeichnis ohne laufenden Dienst:

```sh
rustc -C codegen-units=1 --edition=2021 -D warnings -O --crate-type cdylib scan_kernel.rs -o libsentinel_scan.so
python3 -B -m unittest test_modbus_read test_modbus_service test_rust_modbus
MALLOC_ARENA_MAX=1 taskset -c 3 python3 -B bench_rust_modbus.py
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
python3 -B -m unittest test_modbus_read test_modbus_service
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
