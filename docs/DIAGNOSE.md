# PROFIBUS-DP: Diagnoseaufzeichnung offline auswerten

Der Simulator wertet vorbereitete lokale `.dpdiag`-Dateien mit `Slave_Diag`-Nutzbytes aus und vergleicht sie wahlweise mit dem Busentwurf oder dem ET-200L-Mischprofil. Die Ergebnisse gelten nur für die jeweiligen Aufnahmezeitpunkte. Eine Antwort ist keine physische Identitäts- oder Anwesenheitsbestätigung, ein Timeout kein Nachweis physischer Abwesenheit. Das Panel hat keinen FDL- oder Buszugriff, scannt nicht, öffnet keine Ports und spricht keine Hardwaredienste an. Es sendet keine Requests, speichert keine Aufzeichnungen dauerhaft und übernimmt weder Adressen noch Module oder Verdrahtungen in Busentwurf, Katalog, ST oder Live-Konfiguration.

## Bedienung im Simulator

1. Für den Sollvergleich den gewünschten Busentwurf übernehmen, z. B. [`examples/lernstation.bus.json`](../examples/lernstation.bus.json) über **Busentwurf laden (.json)**. Ein gültiger leerer Entwurf ist ebenfalls zulässig: Antworten erscheinen dann an ungeplanten Adressen. Offene Eingaben, Stationsauswahlen oder Planimporte zuerst übernehmen oder verwerfen.
2. Im Panel **Diagnoseaufzeichnung** auf **Aufzeichnung wählen (.dpdiag)** klicken und eine lokale Datei wählen. Erst **Mit Busentwurf auswerten** liest die Datei und vergleicht sie mit einer geprüften Kopie des aktuellen Busentwurfs, nicht mit dem GSD-Katalog.
3. Mit **Zurück**, **Vor** oder **Messzeitpunkt seit Beginn** eine Runde wählen. Die Stationsliste zeigt Adresse, Beobachtungsart, Ist- und Soll-Typ-ID und bei Antworten Master und drei Statusrohbytes. Für Hinweise und erweiterte Diagnosen die betreffende Adresse öffnen. Details nennen, soweit ableitbar, Steckplatz, Modul, Kanal, Richtung und rohe Diagnosecodes. **Verlauf anzeigen** öffnet die zeitgestempelte Ereignisliste ausdrücklich; Stationsliste, Details und Verlauf sind seitenweise begrenzt.
4. **Auswahl verwerfen** löscht die noch nicht gelesene Auswahl; Mit **Auswertung abbrechen** können Nutzer die laufende Auswertung auch nach dem Dateilesen zwischen den begrenzten Verarbeitungspaketen abbrechen, solange das Ergebnis noch nicht angezeigt wird. Die synchrone Prüfung der begrenzten Plan-Kopie und die Verarbeitung eines einzelnen Pakets lassen sich nicht mittendrin unterbrechen. Bei Abbruch wird kein Teilergebnis angezeigt. **Auswertung verwerfen** entfernt ein bereits angezeigtes Ergebnis. Eine andere Dateiauswahl, eine Planänderung oder neu offene Planeingaben machen die bisherige Auswahl und Auswertung ungültig. Danach die Datei erneut wählen und den Vergleich neu starten.

### Dateiprüfsumme vergleichen

1. Nach der Dateiauswahl steht der Fokus auf **SHA-256 aus der
   Speicherbestätigung (optional)**. Für eine Aufnahme aus `dp_identify`
   zuerst [Speicherbestätigung und Exitcode kontrollieren](PROFIBUS.md#beide-diagnoserunden-aufzeichnen).
   Nur die 64 Hexzeichen nach **SHA-256** einfügen, ohne Leerzeichen,
   Zeilenumbruch oder Beschriftung. Groß- und Kleinbuchstaben sind zulässig.
   Nicht den Datei- oder Planhash aus `SENTINEL-MISCHDIAG` verwenden:
   Diese Werte beschreiben das Profil, nicht die Aufzeichnung.
2. **Mit Mischprofil auswerten** oder **Mit Busentwurf auswerten** wählen.
   Erst jetzt wird die Datei einmal gelesen. Der Browser vergleicht vor
   der Auswertung die SHA-256 aller Originalbytes, auch BOM, Zeilenenden
   und Kommentare. Die Auswertung verwendet dieselbe Kopie.
3. Über der Zeitnavigation steht **SHA-256 stimmt mit der Eingabe überein**
   oder bei leerem Feld **Dateiprüfsumme nicht geprüft**. Für ältere Dateien
   ist das leere Feld weiterhin zulässig. Eine falsche Eingabelänge oder
   ungültige Zeichen lassen sich vor dem Lesen korrigieren. Bei abweichender
   Prüfsumme oder fehlendem WebCrypto (z. B. in einem unsicheren Browserkontext)
   erscheint kein Befund. Es gibt keinen automatischen Wechsel zur ungeprüften
   Auswertung.
4. Zum Ändern der Eingabe die Auswahl verwerfen und die Datei erneut wählen.
   Schon das Öffnen des Dateidialogs entfernt den bisherigen Befund und die
   Prüfsumme, auch wenn der Dialog abgebrochen wird. Ein bereits gestarteter
   WebCrypto-Aufruf kann noch enden; nach Abbruch wird sein Ergebnis verworfen.
   Spätere Änderungen der Datei auf dem Datenträger erfordern erneutes Einlesen.

Die Prüfung erkennt Abweichungen von einem **separat** übernommenen Wert.
Sie belegt weder die Herkunft der Datei noch das passende Sollprofil,
den Erfolg eines Busversuchs oder die Aktualität der Daten.

### Alternative: Mischprofil als Soll

1. **ET 200L · Mischprofil → Beispiel laden** wählen. Dann unter
   **Diagnoseaufzeichnung** die synthetische Datei
   [mischprofil.dpdiag](../examples/mischprofil.dpdiag) auswählen.
2. **Mit Mischprofil auswerten** wählen. Die Datei enthält keine
   Projektkennung. Sie bestimmen ausdrücklich, welchen Entwurf die
   Auswertung als Soll verwendet. Der Vergleich prüft die Profilstruktur
   und berücksichtigt Master, Stationsadressen und Typen, nicht die
   ST-Semantik oder die Prüfbytes. Er führt kein Programm aus. Ein leeres
   oder ungültiges Mischprofil führt nicht zum Ausweichen auf den Busentwurf.
3. Bei **0 ms** die Antwort von Adresse 7 öffnen. Soll und Ist sind
   `0x0015`, Master 0. Die Bitmap meldet Referenz 1. Der zweite Eintrag
   zeigt Referenz 1, Eingangskanal 31, Auflösungscode 1 und Fehlercode 1.
   Die syntaktisch gültige `MAP` wird **nicht angewendet**: Mischprofile
   definieren keine Steckplätze. Auch Kanal 31 ist nur ein Rohwert, keine
   Zuordnung zu `S7.I31`, Modul oder Klemme.
4. Bei **100 ms** fehlt für S5 die Beobachtung. S6 meldet Typ `0x0015`
   statt `0x0017` und Master 2 statt 0. S7 hat einen expliziten Timeout.
   Bei **200 ms** ist S5 als ungültige Antwort vermerkt. **Verlauf anzeigen**
   zeigt die Rückkehr einer auswertbaren Antwort für S7.

Änderungen am gewählten Mischprofil verwerfen die laufende oder fertige
Auswertung, auch bei einer ST-Änderung. Das Ergebnis gilt nicht für den
Busentwurf und umgekehrt. Anders als bei der
[Typabgleichszeile](PROFIBUS.md#stationsbefund-vor-der-übernahme-im-editor-prüfen)
können Aufzeichnungen erweiterte Blöcke enthalten. Die Dateiformate lassen
sich nicht gegenseitig ersetzen.

### Aufzeichnung aus dem Typabgleich

Zum Ausprobieren ohne Bus **ET 200L · Mischprofil → Beispiel laden**,
dann unter **Diagnoseaufzeichnung** die Datei
[`examples/typabgleich.dpdiag`](../examples/typabgleich.dpdiag) wählen und
**Mit Mischprofil auswerten**. Das ist der unveränderte Export eines
synthetischen Speicherbusses, kein Gerätebefund. Für den
[Prüfsummenvergleich](#dateiprüfsumme-vergleichen) vor dem Auswerten
diesen Wert der unveränderten Beispieldatei einfügen:

```text
55a015282c64a5036ace6a091babfff3b6253c951527bc9485ba699e5e676b84
```

Zum Gegenversuch die letzte Ziffer durch `5` ersetzen. Die Datei bleibt
unverändert, das Panel meldet die Abweichung und zeigt keine Stationen.

- **0 ms**: S5 Timeout. S7 enthält zwei Meldungen zur Rohreferenz 1,
  darunter Kanal 31 (roh), Richtung Eingang, Fehlercode 1.
- **Vor → 85 ms**: S5 antwortet erstmals, S6 meldet `0x0015` statt
  `0x0017`. **Verlauf anzeigen** zeigt außerdem die geänderten
  Diagnosedaten von S7. Die 85 ms sind ein Wert der Testuhr, keine Vorgabe.

Der [optionale Export](PROFIBUS.md#beide-diagnoserunden-aufzeichnen) erfasst
genau zwei Runden in Planreihenfolge. `AT 0` ist der Beginn der ersten Runde
nach der Ruheprüfung. Der zweite Wert ist der Abstand der **Rundenstarts**
auf der monotonen Uhr, in ganzen Millisekunden abgerundet. Er muss zwischen
1 und 86 400 000 liegen. Kein künstlicher Mindestabstand. Die einzelnen
Adressen werden nacheinander abgefragt: kein simultanes Stationsbild,
keine Zeitstempel einzelner Bytes oder Antworten, keine Uhrzeit.

`RX` enthält die vollständigen, gegen den Empfang geprüften Nutzbytes
vor der DP-Decodierung, einschließlich etwaiger Erweiterungen. `TIMEOUT`
steht nur für ein leeres Antwortfenster. Es gibt keine `MAP`, keine
Steckplatzableitung und keine Rekonstruktion aus der Typabgleichszeile.
Das Format enthält keine Profilbindung, Echtheits- oder Vollständigkeitsprüfung.
Die Dateiprüfsumme mit der Terminalausgabe vergleichen und das richtige
Sollprofil selbst auswählen.

## Dateiformat `.dpdiag`, Version 1

- Höchstens **262 144 Bytes** UTF-8 einschließlich eines optionalen führenden BOM. Zeilenenden: LF, CRLF oder CR. Leerzeilen und ganze Kommentarzeilen mit `;` am Anfang (ggf. nach Leerzeichen oder Tabs) werden ignoriert. Keine Zeilenendkommentare. Leerzeichen und Tabs am Zeilenrand werden ignoriert und trennen Felder; die Kopfzeile selbst muss exakt `SENTINEL-DP-DIAG 1` lauten und die erste Inhaltszeile sein. Schlüsselwörter sind großgeschrieben.
- Nach dem Kopf optional `MAP`-Zeilen, danach mindestens eine und höchstens **256** Runden. Jede beginnt mit `AT <ms>`: Millisekunden seit Aufzeichnungsbeginn, dezimal `0..86400000`, streng aufsteigend. Pro Runde **1..126** Beobachtungen, je Adresse `0..125` höchstens eine. Eine Runde enthält nur explizit aufgezeichnete Beobachtungen; es gibt keine Pflichtzeile für jede geplante Adresse.
- `<adresse> RX <byte> …`: genau **6..244** Nutzbytefelder mit je zwei Hexziffern (Groß-/Kleinschreibung erlaubt, kein `0x`-Präfix), z. B. `5 RX 00 0C 00 02 5A 31`. Nur Nutzbytes, kein FDL-Rahmen oder Rohmitschnittformat.
- `<adresse> TIMEOUT`, z. B. `9 TIMEOUT`: In der Runde wurde ausdrücklich ein Antwortausfall aufgezeichnet. Fehlt die Zeile, war eine geplante Adresse in dieser Runde **nicht geprüft**, nicht im Timeout.
- `<adresse> INVALID`, z. B. `7 INVALID`: ausdrücklich aufgezeichnete ungültige oder mehrdeutige Antwort, ohne Typ-ID, Master oder andere Identitätsaussage. Das ist ein gültiger Dateieintrag und etwas anderes als eine fehlerhaft geschriebene `RX`-Zeile.

### Expliziter Bezug zwischen Diagnosereferenz und Plan

`MAP <adresse> <ident4hex> <referenz> <steckplatz> <modulindex>` ist nur vor dem ersten `AT` erlaubt. Adresse `0..125`, Identnummer `0001..FFFE` (genau vier Hexziffern), Referenz `0..63` (nullbasiert), Steckplatz `1..64` (einsbasiert), Modulindex `0..255` (nullbasiert im Modulfeld des geplanten Typs). Außer der Identnummer sind alle Felder dezimal. Je Adresse ist nur eine Identnummer zulässig, und weder Referenz noch Steckplatz dürfen doppelt vorkommen.

Im **SENTINEL-Aufzeichnungsprofil** ist die Referenz der nullbasierte Bitmapindex oder der untere 6-Bit-Wert der Kanaldiagnose. Bei einem GSD-Plan (V1) benennt das Modell Steckplatz und Modul nur, wenn die Adresse geplant ist, Ist-, Soll- und `MAP`-Identnummer übereinstimmen und der genannte Steckplatz im geprüften Plan mit genau dem passenden Modulindex belegt ist. Sonst bleibt die Rohreferenz sichtbar. Die Tabelle ändert den Plan nicht und ist kein Herstellerbeleg dafür, was eine Referenz an einem realen Gerät bedeutet.

Bei einem Runner-Plan (V2) wird `MAP` weiterhin auf gültige Dateisyntax geprüft, an Feststationen aber nicht angewendet. Auch eine passende `MAP`-Identnummer ergibt keinen Steckplatz und kein Modul. Diagnose- und Kanalreferenzen bleiben roh; eine Kanalnummer aus der Aufzeichnung wird weder einem Prozessdatenbit (`I`/`Q`) noch einer Klemme zugeordnet.

## Auslegung

### Adresse, Typ und Master

Je Runde sind die Zeilen nach Adresse sortiert und enthalten die geplanten sowie in dieser Runde aufgezeichneten Adressen. Das Modell vergleicht zuerst die Adresse und separat die Typ-ID. „Unbekannter Gerätetyp“ bedeutet: Die gelesene Typ-ID fehlt in der Typenliste des geprüften Busentwurfs. Eine Typ-ID kann auch bekannt, aber an dieser Adresse ungeplant oder gegenüber dem Solltyp abweichend sein. Die Hinweise können sich überlagern. Master `FF` bedeutet „nicht zugeordnet“; `00..7D` sind Adressen `0..125`. Weicht eine gelesene Masteradresse vom Offline-Soll ab, meldet das Modell „Fremdmaster“, nicht etwa eine aktuell bestehende Verbindung. Die Identnummer muss `0001..FFFE` sein.

Als Soll lässt sich auch [`examples/et200l-runner.bus.json`](../examples/et200l-runner.bus.json) übernehmen. Dort sind `5` und `9` mit Typ-ID `0x0017` geplant, Offline-Master ist `2`. Eine Antwort mit Master `0` ergibt deshalb einen Fremdmaster-Hinweis in der Aufzeichnung, keine Zuordnung zum Live-Prüfstand. Die Diagnose prüft weder die übrigen festen Runner-Werte noch einen realen Aufbau.

### Standardbytes

Die ersten sechs Bytes sind `[Stationsstatus 1, Stationsstatus 2, Stationsstatus 3, Masteradresse, Ident High, Ident Low]`. Die drei Statusbytes bleiben roh sichtbar. Bits werden ab `0` (LSB) gezählt.

| Statusbyte | Ausgewertete Bits |
| --- | --- |
| 1 | Bit 1: nicht bereit; 2: Konfigurationsfehler; 3: erweiterte Diagnose (`ExtDiag`); 4: Funktion nicht unterstützt; 6: Parametrierfehler; 7: Master-Sperre. |
| 2 | Bit 0: Parametrierung angefordert; 1: statische Diagnose; 2: erwartetes gesetztes Bit, fehlendes Bit wird gemeldet; 3: Watchdog-Bit, wenn gesetzt. |
| 3 | Bit 7: Diagnoseüberlauf; weitere Diagnosen können fehlen. |

Gesetzte, hier nicht ausgewertete Bits bleiben roh sichtbar und erhalten einen Hinweis. Ein gesetztes `ExtDiag` ohne zusätzliche Daten oder zusätzliche Daten ohne `ExtDiag` werden als Widerspruch gemeldet. Die Aussage „kein Störhinweis in den ausgewerteten Statusbytes“ ist auf passende Ist-/Soll-Typ-ID und Masteradresse sowie eine Sechs-Byte-Antwort mit Status `00 04 00` oder `00 0C 00` beschränkt. Sie ist keine Funktionsprüfung.

### Erweiterte Blöcke nach den sechs Standardbytes

Die oberen zwei Bits des jeweiligen Blockheaders bestimmen die Auslegung in diesem Profil:

| Kennung | Auslegung |
| --- | --- |
| `00xxxxxx` | Gerätebezogener Block. Die unteren sechs Bits geben die Länge einschließlich Header an (mindestens 1). Der Inhalt wird übersprungen; sichtbar bleibt ein nicht aufgelöster Stationshinweis, keine Modul- oder Kanalzuordnung. |
| `01xxxxxx` | Kennungsbezogene Diagnose. Die unteren sechs Bits geben die Länge einschließlich Header an (mindestens 2). Im ersten Bitmapbyte meint Bit 0 die Referenz 0, Bit 1 die Referenz 1 usw.; das nächste Byte beginnt bei Referenz 8. Nur gesetzte Bits ergeben Einträge; eine leere Bitmap bleibt als Hinweis sichtbar. Referenzen außerhalb des `MAP`-Bereichs bleiben roh. |
| `10xxxxxx` | Kanaldiagnose, genau drei Bytes. Byte 1: untere sechs Bits = Referenz. Byte 2: obere zwei Bits = Richtung (`01` Eingang, `10` Ausgang, `11` kombiniert, `00` herstellerspezifisch), untere sechs Bits = Kanalfeld. Byte 3: obere drei Bits = Auflösungscode, untere fünf Bits = Fehlercode. Bei Auflösungscode `000` bleibt das Kanalfeld als Rohwert sichtbar; es bezeichnet hier weder einen Einzelkanal noch eine Klemme. Die `MAP`-Regeln bleiben unverändert. |
| `11xxxxxx` | In diesem Profil nicht unterstützt; die Datei wird zurückgewiesen. |

Über alle Runden zusammen sind höchstens **16 384 Einzelmeldungen** zulässig. Jedes gesetzte Bitmap-Bit und jede Kanaldiagnose zählen als je eine Einzelmeldung; Hinweise (`notes`) zählen nicht. Beim Überschreiten wird die gesamte Datei ohne Teilergebnis abgelehnt. Der Fehler nennt die physische Zeile der Antwort, in der die Grenze überschritten wird.

Auch Diagnosecodes und eine explizite `MAP` ersetzen weder Herstellerdokumentation noch eine Prüfung am Gerät. Es gibt keine Zusicherung für ET 200L oder für vollständige Normkonformität.

### Zeitverlauf

Der Verlauf zeigt je Adresse die erste auswertbare Antwort, die Übergänge zu `TIMEOUT` und `INVALID`, die nächste auswertbare Antwort nach aufgezeichnetem Timeout oder ungültiger Antwort sowie erkannte Änderungen gegenüber der letzten auswertbaren Antwort (Typ-ID, Master, Statusrohbytes, erweiterte Daten). Fehlende Beobachtungen lösen keinen Ausfall aus und beenden keinen aufgezeichneten Ausfall. Zeitangaben markieren Datensätze, keine lückenlose Messung zwischen den Runden.

## Synthetisches Beispiel und Fehlerpfade

[`examples/lernstation.dpdiag`](../examples/lernstation.dpdiag) und der passende [`examples/lernstation.bus.json`](../examples/lernstation.bus.json) sind Lernmaterial, kein echter Mitschnitt. Der Entwurf plant Adresse 5 und 9 mit Typ-ID `5A31` und Master-Soll `2`. Die Aufzeichnung enthält `MAP 5 5A31 0 1 0` und `MAP 5 5A31 1 2 1`.

| Zeit | Erwartetes Ergebnis |
| --- | --- |
| `0 ms` | Adresse 5: passende Antwort, kein Störhinweis in den ausgewerteten Statusbytes; Adresse 9: nicht geprüft. |
| `100 ms` | Adresse 5: `42 02` meldet Bitmap-Referenz 1. `81 83 21` meldet dieselbe Referenz für Ausgangskanal 3, Auflösungscode 1, Fehlercode 1. Beide Einträge beziehen sich über `MAP` auf Steckplatz 2 (`8 DO`). Adresse 9 antwortet passend; Adresse 12 antwortet ungeplant mit unbekannter Typ-ID `2468`. |
| `200 ms` | Adresse 5: Timeout. Adresse 9: auswertbare Antwort mit abweichender und unbekannter Typ-ID `5A32`. |
| `300 ms` | Adresse 5: auswertbare Antwort nach Timeout. Adresse 9: `INVALID`, ohne Identitätsaussage. |
| `400 ms` | Adresse 5: passende Antwort. Adresse 9: passende Typ-ID, aber Master `3` statt `2`. |

Für einen Fehlerfall auf einer **Kopie** bei `100 ms` das letzte Byte `21` aus der Antwortzeile von Adresse 5 entfernen. Der abgeschnittene Kanalblock verwirft die **gesamte Datei**, mit der physischen Zeilennummer der Antwort. Doppelte Beobachtungsadressen, rückläufige Zeiten, unzulässige `MAP`-Dopplungen, falsche Hexfelder oder Blockkennung `11` führen ebenfalls zum Abbruch. Falsche Endung, Übergröße, nicht lesbare Datei oder kein gültiger Plan verhindern den Vergleich; dabei gibt es nicht immer eine Zeilennummer. Offene Planeingaben zuerst abschließen und die Aufzeichnung neu wählen. Ein formal gültiges, aber nicht mit dem Plan übereinstimmendes `MAP` ist dagegen kein Dateifehler: Die Ausgabe behält die Rohreferenz.

### Synthetische Bedienprobe für das Runner-Profil

Den [Runner-Beispielplan](../examples/et200l-runner.bus.json) übernehmen und den folgenden Text als lokale `.dpdiag`-Datei auswerten. Die Werte sind Testdaten, kein ET-200L-Mitschnitt.

```text
SENTINEL-DP-DIAG 1
MAP 5 0017 1 2 1
AT 0
5 RX 08 0C 00 02 00 17 42 02 81 83 21
12 RX 00 0C 00 02 00 17
AT 10
5 TIMEOUT
9 RX 00 0C 00 00 00 18
```

Bei `0 ms` passen an `5` Typ und Master; beide Einträge tragen Rohreferenz `1`, die Kanaldiagnose zeigt Kanal `3` roh. Trotz `MAP` gibt es keine Auflösung zu Steckplatz `2` oder einem Modul. Adresse `9` ist nicht geprüft; `12` hat einen bekannten Typ, ist aber ungeplant. Bei `10 ms` hat `5` einen aufgezeichneten Timeout; bei `9` weichen Typ (`0x0018`) und Master (`0`) vom Plan ab. Wird im Test `MAP`-Steckplatz `2` durch `0` ersetzt, ist die Datei trotz nicht angewendeter Zuordnung syntaktisch ungültig und wird abgewiesen.

Eine zweite Bedienprobe für Auflösungscode `0`:

```text
SENTINEL-DP-DIAG 1
AT 0
5 RX 08 04 00 02 00 17 81 43 01
```

Für Adresse `5` zeigt das Panel Rohreferenz `1`, „Kanal-Rohfeld: 3 (kein Einzelkanal)“, Richtung Eingang, Auflösungscode `0` und Fehlercode `1`. `80 37 01` statt `81 43 01` ergibt Rohreferenz `0` und Kanal-Rohfeld `55`, ebenfalls ohne Einzelkanal. Mit `81 43 21` ist der Auflösungscode `1`; das Panel zeigt stattdessen „Kanal 3 (roh)“. Keine dieser Anzeigen ordnet ein Prozessdatenbit oder eine Klemme zu.

## Lokales Modell und Prüfungen

[`web/dp-diagnosis.js`](../web/dp-diagnosis.js) exportiert `MAX_BYTES` und `analyze(bytes, plan)` über CommonJS bzw. `window.SentinelDPDiagnosis`. Die öffentliche Modellfunktion `analyze` bleibt synchron; die paketweise Verarbeitung im Panel ändert ihre Schnittstelle nicht. Die Funktion erwartet ein `Uint8Array` und einen gültigen `SentinelBusPlan`, auch `SentinelBusPlan.empty()`. Sie ändert weder Bytes noch Plan und liefert `{ frames, events }`:

- `frames`: `{ ms, rows }`. Jede Zeile enthält `address`, `kind` (`rx`, `timeout`, `invalid`, `unseen`), `expected`, `ident`, `master`, `status`, `notes` und `faults`. Fehlende Typ- oder Masterwerte sind `null`; Master `FF` bleibt `255`. `status` enthält bei `rx` drei Rohbytes, sonst keine. `notes` enthält deutsche Hinweise.
- `faults`: `{ ref, slot, moduleName, channel, rawChannel, direction, resolution, error }`. Nicht ableitbare Angaben sind `null`. Bei Kanaldiagnose mit Auflösungscode `0` enthält `rawChannel` die unteren sechs Bits des zweiten Blockbytes; `channel` ist `null`. Bei anderen Auflösungscodes steht der Wert wie bisher in `channel`, und `rawChannel` ist `null`. Bei Bitmap-Einträgen sind beide Felder `null`.
- `events`: `{ ms, address, text }` in zeitlicher Folge; `text` ist deutsch. Das Panel zeigt Hinweise und Ereignisse als Text an.
- Fehler werden als `Error` mit deutscher `message` und `.line` gemeldet (`1`-basierte physische Zeile oder `null`).

Offline-Tests im Projektverzeichnis: `node --test tests/web/dp-diagnosis.test.cjs tests/web/dp-diagnosis-panel.test.cjs` (kein Server, Netzwerk oder Gerät nötig). Der Modelltest prüft u. a. Lernbeispiel, Statusbits, Diagnoseblöcke, Zeitfolge, Dateigrenzen und Ablehnung beschädigter Datensätze. `tests/web/dp-diagnosis-panel.test.cjs` prüft das Verhalten des Panels, einschließlich des Abbruchs nach dem Dateilesen und vor der Ergebnisanzeige.

## Öffentliche Fundstellen und Geltungsgrenzen

- **Standardbytes und Status:** Siemens TIA Portal V20, [DPNRM_DG – Read diagnostics data from a DP slave](https://docs.tia.siemens.cloud/r/en-us/v20/extended-instructions-s7-300-s7-400/distributed-i/o-s7-300-s7-400/additional-instructions-s7-300-s7-400/profibus-s7-300-s7-400/dpnrm_dg-read-diagnostics-data-from-a-dp-slave-s7-300-s7-400), Tabelle „Byte / Meaning“. Ergänzender Implementierungsbezug: pyprofibus `dp.py`, festgeschriebener Commit [`7b6fa3c`, Zeilen 272–294](https://github.com/mbuesch/pyprofibus/blob/7b6fa3cea6edb162f5cc56c8afe6eae6e0ccda32/pyprofibus/dp.py#L272-L294) und [Zeilen 330–353](https://github.com/mbuesch/pyprofibus/blob/7b6fa3cea6edb162f5cc56c8afe6eae6e0ccda32/pyprofibus/dp.py#L330-L353).
- **Blocklayout als Gerätebeispiel:** Siemens ET 200SP IM 155-6 DP HF, jeweils Abb. 1 in [Identifier-related diagnostics](https://docs.tia.siemens.cloud/r/simatic_et_200sp_manual_collection_enus_21/device-specific-information/interface-modules/interface-module-im-155-6-dp-hf-6es7155-6ba01-0cn0/interrupts-error-messages-diagnostics-and-system-alarms/alarms/identifier-related-diagnostics) und [Channel diagnostics](https://docs.tia.siemens.cloud/r/simatic_et_200sp_manual_collection_enus_21/device-specific-information/interface-modules/interface-module-im-155-6-dp-hf-6es7155-6ba01-0cn0/interrupts-error-messages-diagnostics-and-system-alarms/alarms/channel-diagnostics).
- **Gegenbeispiel zur universellen Platzzuordnung:** Siemens ET 200MP IM 155-5 DP ST, Abb. 1 in [Channel-specific diagnostics](https://docs.tia.siemens.cloud/r/simatic_s7_1500_et_200mp_manual_collection_enus_20/device-specific-information/interface-modules/im-155-5-dp-st-interface-module-6es7155-5ba00-0ab0/interrupts-diagnostics-error-and-system-messages/alarms/channel-specific-diagnostics). Die gerätespezifische Auslegung darf nicht als allgemeine Steckplatzregel übernommen werden. `.dpdiag` und `MAP` sind SENTINEL-Konventionen, kein Herstellerformat.
