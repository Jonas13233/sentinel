# Lokaler GSD-Gerätekatalog im Simulator

Der Katalog liest einen begrenzten Teil klassischer PROFIBUS-DP-Slave-GSD.
**Teilumfang geprüft** bedeutet nur, dass die Datei die unten beschriebenen
SENTINEL-Regeln erfüllt. Das ist keine Normprüfung, kein Echtheitsnachweis
und keine Freigabe für ein Gerät oder den Bus. Die Kompatibilität mit echten
Siemens-GSD-Dateien, insbesondere für ET 200L, ist hier nicht nachgewiesen.

## Bedienung und Lernbeispiel

1. Im Projektbaum des Simulators **GSD-Gerätekatalog** öffnen. Über
   **GSD-Datei auswählen** die lokale Datei
   [`examples/lernstation.gsd`](../examples/lernstation.gsd) wählen.
   Das Beispiel ist vollständig synthetisch und in ASCII geschrieben. Weder
   die Namen noch `0x5A31` belegen einen Hersteller oder eine offizielle
   Zuteilung. Die Datei und ihre Bytes nicht an reale Geräte oder auf den Bus
   übertragen.
2. Die Vorschau zeigt **Lernstation**, Herstellerangabe **SENTINEL Beispiel**,
   Identnummer `0x5A31`, GSD-Revision `2` und Aufbau **Modular**. Die drei
   Moduldefinitionen sind `8 DI` (`0x10`), `8 DO` (`0x20`) und
   `16 DI / 16 DO` (`0x11 0x21`). Die statischen Geräteparameter bestehen
   aus drei tatsächlichen Bytes: `0x00 0x02 0x10`. Im Bereich **Angegebene
   Obergrenzen** steht unter **Modulplätze** 4 und unter **Parameterlänge**
   **Nicht angegeben**, weil `Max_User_Prm_Data_Len` in der Beispieldatei fehlt.
   Für Eingabe, Ausgabe und Gesamtdaten sind dort 8, 8 bzw. 16 Byte angegeben.
   Diese Obergrenzen stammen aus der Datei und sind keine aus den Bytes
   abgeleiteten oder gemessenen Werte.
3. Erst ein Klick auf **In Sitzungskatalog übernehmen** legt den Eintrag
   an. Den Eintrag für Details aufklappen oder mit **Entfernen** löschen.
   Der Katalog hält höchstens 32 Einträge im Speicher der Seite. Dieselbe
   Identnummer kann nicht zweimal aufgenommen werden, auch nicht unter
   anderem Namen. Bei doppelter Identnummer oder vollem Katalog bleibt die
   Vorschau sichtbar; die Übernahme wird erst nach dem nötigen Entfernen
   möglich. **Auswahl verwerfen** löscht die Vorschau, nicht die vorhandenen
   Einträge. Neuladen leert den Katalog.
4. **Negativbeispiel:** In einer separaten Kopie `User_Prm_Data_Len=3` durch
   `User_Prm_Data_Len=2` ersetzen und die Kopie als `.gsd` auswählen. Erwartet:
   **Ungültig** mit Dateiname und Zeile 18 (`User_Prm_Data` bei unveränderter
   Zeilenfolge); die drei Bytes passen nicht zur Länge 2. Für **Nicht
   unterstützt** in einer anderen Kopie `GSD_Revision=2` durch
   `GSD_Revision=6` ersetzen (Zeile 5). In beiden Fällen gibt es keine
   übernehmbare Vorschau und vorhandene Einträge bleiben unverändert.

Die Datei wird im Browser gelesen und nicht hochgeladen. Die Übernahme in
den Katalog ändert weder Projekt (auch nicht den Editorentwurf) noch
Simulatormodus, E/A-Zuordnung oder Stationskonfiguration. Sie vergibt keine
Adresse und legt keinen Teilnehmer an. Die Identnummer ist eine Typ-ID,
keine Busadresse. Der Katalog zeigt Parameter und Konfigurationsbytes an,
ohne sie zu bearbeiten oder in Kanäle zu übersetzen.

Erst **Station planen** an einem übernommenen Eintrag öffnet die Auswahl
im getrennten [PROFIBUS-Busentwurf](BUSPLAN.md). Dort sind nur modulare
Modelle mit 1–64 Steckplätzen planbar. Nach manueller Adressvergabe und
**Station übernehmen** können Steckplätze und eine stationseigene Kopie
der Parameterbytes bearbeitet werden; der Katalogeintrag bleibt unverändert.
Der Entwurf speichert verwendete Typstände in seiner eigenen JSON-Datei.
Er lässt sich daher auch ohne Katalog erneut öffnen; das Laden übernimmt
keine Typen in den Sitzungskatalog. Die Busplanung prüft Struktur, Referenzen
und Werte, keine Geräteauslegung. Sie nutzt keine API, sucht keine Geräte und
überträgt nichts an Bus oder Livesystem.

## Typstand mit dem Busentwurf vergleichen

1. Im **PROFIBUS-Busentwurf** über **Busentwurf laden (.json)** die
   [Lernstationen](../examples/lernstation.bus.json) öffnen und **Datei
   übernehmen und Busentwurf ersetzen** wählen. Eigene Entwürfe vorher sichern.
2. Im **GSD-Gerätekatalog** die [Lernstation](../examples/lernstation.gsd)
   auswählen. In der Vorschau **Typstand mit Busentwurf vergleichen**
   drücken. Erwartet: **0x5A31 · S5, S9: GSD-Typstand stimmt überein.**
   Der Vergleich legt keine Station an und ändert weder Plan noch Katalog.
   Er funktioniert auch bei vollem Plan oder bereits belegter Identnummer.
3. In einer Kopie der GSD `GSD_Revision=2` auf `3` und
   `Module="8 DO" 0x20` auf `Module="8 DO" 0x21` ändern. Neu auswählen
   und vergleichen. Erwartet: **GSD-Revision · Moduldefinitionen Nr. 2**.
   Die Nummer zählt ab 1 in der GSD, nicht nach bestücktem Steckplatz.
   Die Anzeige nennt bis zu acht abweichende Definitionen und die Zahl
   weiterer Unterschiede bei den Modulen.

Verglichen wird das vom Parser gelesene Modell mit der im übernommenen
V1-Entwurf gespeicherten Typkopie derselben Identnummer. Dazu gehören auch
die Reihenfolge der Module, deren Namen und Konfigurationsbytes, die
Parametervorgabe und alle erfassten Obergrenzen. Die abweichenden
Stationsparameter von S9 im Beispiel sind **kein Typunterschied**.
Nicht erfasste Dateiinhalte, die tatsächliche Bestückung und die E/A-Belegung
werden nicht verglichen. Eine nicht verwendete Identnummer wird gesondert
gemeldet. Offene Eingaben und eine ausstehende Stations- oder Dateiauswahl
im Busentwurf sperren den Vergleich. Nach Planänderungen erneut vergleichen.
Das feste Runner-Profil V2 hat keinen GSD-Typstand, auch bei gleicher Identnummer.

## Parserumfang

- **Datei:** Die Oberfläche akzeptiert `.gsd`, `.gsg` und `.gse` ohne
  Beachtung der Groß-/Kleinschreibung. Der Parser verarbeitet die Bytes als
  UTF-8 (mit oder ohne UTF-8-BOM); nur bei ungültigem UTF-8 **ohne BOM**
  versucht er Windows-1252. UTF-16, XML/GSDML, Steuer- und Binärzeichen
  werden abgewiesen. CRLF, LF und CR sind Zeilenenden, Leerzeichen und
  Tabulatoren dienen als Trennzeichen.
- **Syntax:** Die erste Inhaltszeile ist `#Profibus_DP`; davor dürfen
  Leerzeilen und `;`-Kommentare stehen. Ein `;` startet nur außerhalb
  doppelt zitierter Texte einen Kommentar. Marker, Feld- und Blocknamen
  sind unabhängig von der Groß-/Kleinschreibung. Texte müssen doppelt
  zitiert, nicht leer und nicht nur Leerraum sein; Tabulatoren und
  eingebettete doppelte Anführungszeichen sind in zitierten Texten nicht
  erlaubt. Zahlen sind vorzeichenlose Dezimalzahlen oder Hexzahlen mit
  `0x`-Präfix. Listen enthalten durch Komma getrennte Werte `0` bis `255`
  ohne leere Elemente oder Schlusskomma. Ein abschließender Backslash ist
  nur nach einem Komma einer bereits begonnenen Modul- oder Parameterbyteliste
  erlaubt und setzt die Liste auf der nächsten Inhaltszeile fort. Doppelte
  Kopffelder und Feldindizes sind nicht erlaubt.
- **Pflichtfelder:** `GSD_Revision` (`0`–`5`), `Vendor_Name`, `Model_Name`,
  `Ident_Number` (`1`–`65534`, hex `0x0001`–`0xFFFE`),
  `Protocol_Ident=0` (DP), `Station_Type=0` (Slave) und `Modular_Station`
  (`0` kompakt, `1` modular). Für beide Aufbauarten ist mindestens ein
  Modulblock Pflicht: `Module="Name" <Byteliste>` mit mindestens einem
  Byte, unmittelbar gefolgt von `EndModule` als nächster Anweisung.
  Modul-Unterfelder und verschachtelte Blöcke sind nicht erlaubt.
- **Deklarierte Grenzen:** `Max_Module`, `Max_Input_Len`, `Max_Output_Len`
  und `Max_Data_Len` nehmen jeweils `0`–`65535` an. Bei modularen Stationen
  ist `Max_Module` Pflicht und muss größer als 0 sein. Es zählt die
  verfügbaren Modulplätze, nicht die Zahl der Moduldefinitionen. E/A- und
  Gesamtdatenlängen werden angezeigt, aber weder aus den Konfigurationsbytes
  berechnet noch mit diesen abgeglichen.
- **Statische Geräteparameter:** `User_Prm_Data` ist eine optionale globale
  Byteliste. Wenn sie vorhanden ist, muss `User_Prm_Data_Len` (`0`–`244`)
  exakt zur Bytezahl passen; ohne Liste darf die Länge fehlen oder `0`
  sein. `Max_User_Prm_Data_Len` (`0`–`65535`) ist eine optionale zusätzliche
  Obergrenze für die tatsächliche Bytezahl und wird im Katalogmodell als
  `maxUserPrmDataLen` geführt. **Parameterlänge** im Bereich **Angegebene
  Obergrenzen** zeigt diesen optionalen Wert (oder **Nicht angegeben**),
  nicht die tatsächliche Bytezahl der statischen Geräteparameter.

Die folgenden Kopffelder werden typgeprüft, aber nicht als Katalogdaten
übernommen: `Revision`, `Hardware_Release`, `Software_Release` und
`Implementation_Type` (zitierte Texte); `Revision_Number` (`0`–`255`),
`Max_Diag_Data_Len` (`0`–`244`), `Min_Slave_Intervall` (`0`–`65535`) und
`FMS_supp` (nur `0`). Flags (`0` oder `1`) sind `Freeze_Mode_supp`,
`Sync_Mode_supp`, `Auto_Baud_supp`, `Set_Slave_Add_supp` und `<Rate>_supp`;
`MaxTsdr_<Rate>` erlaubt `0`–`65535`. Für beide Ratenfelder sind exakt
`9.6`, `19.2`, `45.45`, `93.75`, `187.5`, `500`, `1.5M`, `3M`, `6M` und
`12M` vorgesehen, unabhängig von der Groß-/Kleinschreibung.
`Revision="1.0"` im Beispiel ist also nicht die angezeigte GSD-Revision
(`GSD_Revision=2`).

**Nicht unterstützt:** Revisionen über 5, andere Protokolle oder
Stationstypen, FMS, erweiterte Parametrierdefinitionen und -referenzen
(z. B. `PrmText`, `Ext_User_Prm_Data`, `Ext_User_Prm_Data_Ref`),
numerische Modulreferenzen, Modul-Unterfelder (z. B. `Module_Reference`),
zusätzliche Diagnosefelder
(z. B. `Unit_Diag_Bit`) und alle sonstigen unbekannten Felder. Sie werden
nicht stillschweigend ignoriert. Fehler werden mit Dateiname und, wenn
verfügbar, physischer Zeilennummer ab 1 gemeldet; andernfalls auf Dateiebene
(z. B. bei fehlenden Pflichtfeldern). Eine fehlerhafte Datei wird nicht
teilweise übernommen.

| Importgrenze | Maximum |
| --- | ---: |
| Dateigröße | 262.144 Byte (256 KiB) |
| Physische Zeile, vor Entfernen von Kommentaren | 4.096 UTF-16-Codeeinheiten |
| Logische Zeile nach Zusammenfügen der Teile | 8.192 UTF-16-Codeeinheiten |
| Physische Inhaltsteile pro fortgesetzter Zeile | 256, einschließlich letztem Teil |
| Moduldefinitionen pro Datei (unabhängig von `Max_Module`) | 256 |
| Bytes pro Modulkonfigurations- oder Parameterliste | 244 |

## Offline-Tests

Im Projektverzeichnis mit Node.js ausführen (kein Server, kein Netzwerk,
keine Geräte, keine Zusatzpakete):

```sh
node --test tests/web/gsd.test.cjs tests/web/gsd-panel.test.cjs
```

[`tests/web/gsd.test.cjs`](../tests/web/gsd.test.cjs) prüft unter anderem das vollständige Modell
aus dem ASCII-Beispiel, unveränderte Bytes, Syntax, Codierungen,
Pflichtfelder und ausgewählte Grenz- und Fehlerfälle.
[`tests/web/gsd-panel.test.cjs`](../tests/web/gsd-panel.test.cjs) prüft mit einem Test-DOM Auswahl,
Textvorschau, Fehlerdiagnosen und Übernahme, auch bei doppelter Identnummer
oder vollem Katalog. Es prüft außerdem, dass das Panel im Test keine
Netzwerk- oder Speicher-APIs nutzt und den Editorentwurf unangetastet lässt.
Das sind keine Tests im echten Browser oder an PROFIBUS-Hardware.

## Quellen zur Einordnung

- PROFIBUS & PROFINET International, [Getting an Ident Number for
  PROFIBUS](https://www.profibus.com/products/ident-numbers#c32322):
  Identnummer als Typ-ID im Bereich `0x0001` bis `0xFFFE`.
- pyprofibus, `gsd/parser.py`: [Zeilen 148–205, Marker, Kommentare und
  Fortsetzungen](https://github.com/mbuesch/pyprofibus/blob/7b6fa3cea6edb162f5cc56c8afe6eae6e0ccda32/pyprofibus/gsd/parser.py#L148-L205),
  [Zeilen 240–270, Zahlen und Listen](https://github.com/mbuesch/pyprofibus/blob/7b6fa3cea6edb162f5cc56c8afe6eae6e0ccda32/pyprofibus/gsd/parser.py#L240-L270)
  und [Zeilen 457–492, Modulblöcke](https://github.com/mbuesch/pyprofibus/blob/7b6fa3cea6edb162f5cc56c8afe6eae6e0ccda32/pyprofibus/gsd/parser.py#L457-L492).
  Das [modulare Beispiel, Zeilen 72–88](https://github.com/mbuesch/pyprofibus/blob/7b6fa3cea6edb162f5cc56c8afe6eae6e0ccda32/misc/dummy_modular.gsd#L72-L88)
  veranschaulicht, dass `Max_Module` die Modulplätze angibt und nicht die
  Zahl der Definitionen.
- ProviewR, [`siemens_et200m_im153.gsd`, Zeilen 2703–2716](https://github.com/ProviewRDev/pwrdev/blob/78abd8b26edf1bce066820dc252725f366f9b0d9/profibus/exp/gsd/src/siemens_et200m_im153.gsd#L2703-L2716):
  Beispiel für `Max_*`- und `User_Prm_Data`-Felder bei **ET 200M**, nicht
  ET 200L. Die Fundstelle ist kein getesteter Import.

Die Fundstellen erläutern einzelne Konzepte; sie definieren weder den
SENTINEL-Parserumfang noch belegen sie Standardkonformität. Das Lernbeispiel
übernimmt keine fremde GSD-Datei.
