# PROFIBUS-Busentwurf im Simulator

Der **PROFIBUS-Busentwurf** ist ein grafischer, lokaler Entwurf in der Engineering-Oberfläche. Am aufklappbaren **PROFIBUS-DP-Strang · Offlineprofil** stehen die Offline-Masterkarte und die aufklappbaren Karten der geplanten Teilnehmer. Die Masteradresse des GSD-Entwurfs (anfangs `2`) reserviert diese Adresse nur im Plan. Sie konfiguriert weder die [DP-CLI](PROFIBUS.md#festes-profil-der-dp-cli) noch den [separaten Live-Prüfstand](LIVE.md).

## Lernstation nachbauen und erneut öffnen

1. Mit leerem Entwurf beginnen. Im Projektbaum **GSD-Gerätekatalog → GSD-Datei auswählen** öffnen und [`examples/lernstation.gsd`](../examples/lernstation.gsd) prüfen. Nach **Teilumfang geprüft** auf **In Sitzungskatalog übernehmen** klicken. Damit gibt es einen Katalogeintrag, aber noch keinen Teilnehmer. Das Beispiel ist synthetisch und nicht für den Bus bestimmt. Details zum Import stehen in [docs/GSD.md](GSD.md).
2. Beim Eintrag `0x5A31 · Lernstation` auf **Station planen** klicken. Im Busentwurf `5` als Teilnehmeradresse eingeben und **Station übernehmen** wählen. Am Strang bleibt die Masteradresse `2`. Für einen anderen Entwurf lässt sie sich dort separat eingeben und mit **Masteradresse übernehmen** ändern. Master- und Teilnehmeradressen sind dezimale Ganzzahlen von `0` bis `125` und müssen innerhalb des Plans eindeutig sein.
3. Die neue Stationskarte ist zunächst **Unvollständig (unbestückt)**. In der Karte **Platz 1** öffnen, `1 · 8 DI` wählen und mit **Steckplatz 1 übernehmen** bestätigen. Für **Platz 2** entsprechend `2 · 8 DO` wählen und übernehmen. Plätze 3 und 4 bleiben leer. Die übernommenen Parameterbytes bleiben `0x00 0x02 0x10`.
4. Beim selben Katalogeintrag erneut **Station planen** wählen und die Station an Adresse `9` übernehmen. Auf ihrer Karte nur **Platz 2** mit `3 · 16 DI / 16 DO` bestücken. Im Feld **Parameterbytes** `0x00 0x03 0x10` eingeben und **Parameterbytes übernehmen** wählen. Dezimal (`0, 3, 16`) geht ebenfalls. Adresse, Steckplatz und Parameterbytes werden jeweils separat übernommen. Die erste Station behält ihre eigene Belegung und ihre unveränderten Bytes; auch die GSD-Vorgabe im Katalog bleibt unverändert.
5. Mit **Busentwurf als JSON herunterladen** den Plan als `sentinel-dp-plan.json` herunterladen und prüfen, ob der Browser die Datei tatsächlich gespeichert hat. Offene Eingaben zuerst übernehmen oder mit **Eingabe zurücksetzen** verwerfen; eine offene Stationsauswahl lässt sich mit **Stationsauswahl verwerfen** schließen. Einen bereits belegten Platz räumt die Auswahl **Leer · Modul entfernen** mit anschließender Übernahme. **Teilnehmeradresse übernehmen** ändert nur die Adresse der gewählten Station, nicht deren ID, Belegung oder Bytes.
6. Die Seite neu laden: Sitzungskatalog und nicht als Datei gesicherter Entwurf werden nicht wiederhergestellt. **Busentwurf laden (.json)** wählen und den Download oder direkt [`examples/lernstation.bus.json`](../examples/lernstation.bus.json) öffnen. Nach **Struktur geprüft** auf **Datei übernehmen und Busentwurf ersetzen** klicken. Erst dieser Klick ersetzt den aktuellen Entwurf einschließlich offener Eingaben. Erwartet: Master `2`, Station `5` mit zwei Modulen und `00 02 10` (hex), Station `9` mit einer Belegung nur in Platz 2 und `00 03 10` (hex). Der leere Katalog bleibt leer. Die geladenen Stationskarten lassen sich auch ohne Katalog bearbeiten und erneut herunterladen. Neue Stationen werden dagegen weiterhin ausdrücklich aus einem geprüften Sitzungskatalog geplant, nicht aus der geladenen Datei.

## Festes Runner-Profil als eigenen Plan anlegen

1. Mit einem leeren Busentwurf und übernommener Masteradresse `2` beginnen. Einen bestehenden GSD-Entwurf zuerst bei Bedarf herunterladen und anschließend **Busentwurf verwerfen** bestätigen. Steht der leere Entwurf auf einer anderen Masteradresse, `2` ausdrücklich mit **Masteradresse übernehmen** einstellen; die Runner-Aktion ändert sie nicht automatisch.
2. Am **PROFIBUS-DP-Strang · Offlineprofil** auf **ET 200L aus Runner-Profil hinzufügen** klicken. Unter **Runner-Station planen** eine freie Adresse von `0` bis `125` außer `2` eingeben, z. B. `5`, und **Station übernehmen** wählen. Die Adresse wird nie aus dem Simulatorprojekt, einer Aufzeichnung oder dem Live-Prüfstand übernommen. **Stationsauswahl verwerfen** bricht ab, ohne eine Station anzulegen.
3. Die erste Übernahme wechselt zu Busentwurf V2. Die Karte **DP-Runner · ET 200L 0x0017** zeigt je Station: Master `2`, `19 200 Baud`, Konfiguration `21 11` und Parameter `00 00 00 00 00` (jeweils Hex), `2 Byte` Eingang (`I0`–`I15`), `2 Byte` Sollausgang (`Q0`–`Q15`), Little Endian, Gerätewatchdog `1000 ms`, `minTSDR` `30`. Die Werte stammen aus dem [festen Profil der DP-CLI](PROFIBUS.md#festes-profil-der-dp-cli). Die Karte warnt: **Keine Hersteller-GSD. Keine Geräteprüfung oder Freigabe.** Die Bitbereiche sind ein Prozessdatenabbild, keine Klemmenbezeichnungen; Sollausgänge sind keine Messwerte.
4. Weitere Runner-Stationen über dieselbe Aktion anlegen, z. B. an `9`. In der geöffneten Karte lässt sich die Adresse mit **Teilnehmeradresse übernehmen** ändern oder der Teilnehmer mit **Station entfernen** löschen. Es gibt keinen Modul- oder Parametereditor. Die Adresse kann vor der Übernahme mit **Eingabe zurücksetzen** verworfen werden. Beim Hinzufügen wandert der Fokus ins Adressfeld, nach der Übernahme auf die neue Karte. Die Masteradresse ist in V2 nicht editierbar. Wird die letzte Runner-Station nach Bestätigung entfernt, bleibt ein leerer V1-Entwurf mit Master `2`; der Fokus liegt wieder auf der Runner-Aktion.
5. Offene Eingaben übernehmen oder verwerfen und **Busentwurf als JSON herunterladen** wählen. Bei einer offenen Adresseingabe führt der blockierte Download zurück ins betreffende Feld. Browser-Speicherung prüfen. Zum erneuten Öffnen **Busentwurf laden (.json)** wählen und den Download oder [`examples/et200l-runner.bus.json`](../examples/et200l-runner.bus.json) öffnen. Erst **Datei übernehmen und Busentwurf ersetzen** ersetzt den übernommenen Plan samt offenen Eingaben. **Dateiauswahl verwerfen** lässt beides unverändert. Kein GSD-Katalogeintrag ist nötig; der Katalog wird nicht geändert.

Der Plan ist weder eine GSD noch eine Feststellung vorhandener Hardware. Der [separate Live-Prüfstand](LIVE.md) nutzt Master `0` und andere Stationen. Weder der Live-Dienst noch die DP-CLI laden diesen Entwurf. Die [Diagnoseaufzeichnung](DIAGNOSE.md#adresse-typ-und-master) kann ihn nur als Offline-Soll verwenden; die [virtuelle Lernzuordnung und ihre Signalprobe](EA-ZUORDNUNG.md#signalprobe-und-sperren) sind in V2 gesperrt. Für die manuelle Projektierung der 32 Prozessbits je Station gibt es die getrennte [ET-200L-Kanalzuordnung](KANALZUORDNUNG.md).

## Fehlerfälle ausprobieren

Getrennte Kopien der Beispieldatei verwenden und den gültigen Plan vorher per Download sichern.

| Versuch | Erwartung |
| --- | --- |
| Für Station `9` die Adresse `2`, `5` oder `126` eingeben und übernehmen; alternativ den Master auf `5` setzen. | Deutschsprachige Meldung über die reservierte, belegte oder ungültige Adresse. Die bereits übernommenen Adressen bleiben erhalten. |
| Bei der Station mit drei Parameterbytes `0, 3` oder `0, 256, 16` eingeben und übernehmen. | Länge bzw. Bytewert wird abgewiesen. Die alten Parameter bleiben im Plan; **Eingabe zurücksetzen** verwirft den Feldentwurf. |
| In einer Kopie von `lernstation.bus.json` `version` auf `2` setzen, ein zusätzliches Feld eintragen oder `module` des ersten Steckplatzes auf `3` setzen. | Je Kopie eine deutschsprachige Dateidiagnose; keine Schaltfläche zur Übernahme. Der aktuelle Plan bleibt unverändert. |
| In einer JSON-Kopie die `ident` des ersten Steckplatzes auf `23090` setzen. | Fremdmodul-Referenz wird abgewiesen; keine Teilübernahme. |
| Gültige Datei auswählen, aber statt der Übernahme **Dateiauswahl verwerfen** klicken; alternativ nach dem Öffnen einer Stationskarte den Dialog zu **Station entfernen** abbrechen. | Keine Änderung am übernommenen Plan. Verspätete Lesergebnisse zu einer verworfenen oder durch eine neuere Auswahl ersetzten Datei werden ignoriert. |
| Runner-Station im GSD-Entwurf hinzufügen oder bei aktivem Runner-Plan **Station planen** an einem GSD-Katalogeintrag wählen. | Beide Wege werden mit einem Hinweis auf getrennte Entwürfe abgewiesen, auch bei gleicher Identnummer. Der Plan bleibt unverändert. |
| Runner-Aktion bei leerem Entwurf mit Master `0` oder mit einer offenen Mastereingabe wählen. | Keine Station wird ausgewählt und die Adresse bleibt unverändert. Die Meldung verweist auf das Masterfeld. Master `2` ausdrücklich übernehmen bzw. die offene Eingabe zuerst übernehmen oder zurücksetzen. |
| In einer Kopie von `et200l-runner.bus.json` den Master auf `0` ändern; separat ein Konfigurationsbyte ändern, einen Steckplatz oder Stationsparameter eintragen oder alle Stationen entfernen. | Die Strukturprüfung lehnt jede Kopie ab. Es gibt keine Übernahme; der bestehende Plan und seine offenen Eingaben bleiben erhalten. |

## Format, Prüfumfang und Grenzen

- Eigenes `.json`-Format als UTF-8, maximal 1 MiB (1.048.576 Bytes). Die Pflichtfelder sind `format: "sentinel-dp-plan"`, `version`, `master`, `types` und `stations`. V1 ist der modulare GSD-Entwurf, V2 ausschließlich der getrennte Runner-Plan. Das Format ist kein ST-Projekt V1/V2 und kein Geräte- oder Transferformat. Öffnen und Download prüfen das Modell vollständig. Unter anderem werden zusätzliche oder fehlende Felder, doppelte JSON-Schlüssel, falsche Typen und Werte, nicht unterstützte Versionen und fehlerhafte Referenzen abgewiesen.
- V1: Maximal 32 Stationen und 32 tatsächlich verwendete Typen, nur modulare GSD-Modelle mit 1–64 Plätzen (`Max_Module`). `types` speichert vollständige Kopien des Parser-Modells aus [`web/gsd.js`](../web/gsd.js), einschließlich `maxUserPrmDataLen`. Dateiname, Kommentare und Original-GSD werden nicht gespeichert. Pro Identnummer gibt es genau einen Typstand; beim Hinzufügen einer Station wird ein anderer Typstand unter derselben Identnummer abgewiesen. Das Entfernen der letzten Station eines Typs entfernt auch dessen Kopie aus dem Plan, nicht den Katalogeintrag. Umgekehrt ändert das Entfernen eines Katalogeintrags bereits geplante Stationen nicht.
- Jede Station hat eine eindeutige, stabile `id` (`1` bis `2147483647`), getrennt von `address`, dazu `ident`, `slots` und `parameters`. In V1 stehen nur belegte Plätze in `slots`. Ihre `position` beginnt bei `1`, ist eindeutig, aufsteigend sortiert und höchstens `Max_Module`. Der Slot trägt dieselbe `ident` wie die Station; `module` ist der **nullbasierte** Index in der Modulliste ihres Typstands (die UI zählt die Auswahl ab `1`). Die Stationsparameter starten als unabhängige Kopie der globalen `userPrmData`, behalten exakt deren Länge und erlauben nur Bytes `0` bis `255`.
- In V1 sind Lücken und unbestückte Stationen im speicherbaren Entwurf zulässig. Geprüft werden nur Struktur, Referenzen und Werte. Aus GSD-Konfigurationsbytes werden weder Datenlängen noch Regeln für wiederholte Module oder für zulässige Positionen abgeleitet. Auch ein vollständig bestückter Entwurf ist keine geprüfte Geräteauslegung, kein Nachweis der Hardwarekompatibilität und keine Freigabe zur Inbetriebnahme.
- Die Busplanung selbst läuft im Arbeitsspeicher der Seite und nutzt neben lokaler Dateiauswahl und Download weder dauerhaften Browserspeicher noch eine API oder das Netzwerk. Sie greift nicht auf Bus, Geräte oder Livesystem zu, ändert weder Simulatorzustand noch ST-Entwurf oder Projekt (V1/V2) und überträgt nichts.

### JSON-Beispiel für Busentwurf V2

V2 verlangt Master `2`, genau den unten gezeigten Typ-Snapshot und 1–32 Stationen mit eindeutigen IDs und Adressen. `ident: 23` ist dezimal für `0x0017`; auch Konfigurations- und Parameterbytes stehen im JSON als Dezimalzahlen. `slots` und `parameters` sind an jeder Station leer und bedeuten hier nicht „unvollständig“: Die festen Bytes stehen im Typ, nicht an der Station. Eine GSD mit Identnummer `23` bleibt in V1 ein GSD-Typ. Nur `version` in einer V1-Datei zu ändern macht keinen Runner-Plan daraus.

```json
{
  "format": "sentinel-dp-plan",
  "version": 2,
  "master": 2,
  "types": [
    {
      "kind": "dp-runner-et200l-v1",
      "ident": 23,
      "baud": 19200,
      "config": [33, 17],
      "userPrmData": [0, 0, 0, 0, 0],
      "inputBytes": 2,
      "outputBytes": 2,
      "byteOrder": "little",
      "watchdogMs": 1000,
      "minTsdr": 30
    }
  ],
  "stations": [
    { "id": 1, "address": 5, "ident": 23, "slots": [], "parameters": [] },
    { "id": 2, "address": 9, "ident": 23, "slots": [], "parameters": [] }
  ]
}
```

## Offline-Tests und Bedienproben

Im Repository-Stamm beide Node-Tests starten:

```sh
node --test tests/web/bus-panel.test.cjs tests/web/bus-plan.test.cjs
```

Die Tests prüfen Bedienlogik und Modell ohne Server oder Geräte, unter anderem den Roundtrip der Beispieldateien, Struktur- und Referenzfehler, getrennte V1-Stationsparameter sowie den Wechsel zum Runner-Profil und zurück. Sie ersetzen keine Browser- oder Hardwareprüfung.

| Bedienprobe im Browser | Erwartete Diagnose und Korrektur |
| --- | --- |
| Lernstation an Adresse `5` anlegen. Erneut **Station planen** wählen, `6` eingeben, aber noch nicht übernehmen. Den Katalogeintrag entfernen und eine Kopie der GSD mit geändertem Modellnamen, aber gleicher Identnummer `0x5A31` importieren. **Station übernehmen** versuchen. | Die Meldung **Die Stationsauswahl ist veraltet** verweist auf den entfernten ursprünglichen Eintrag; der Fokus springt auf **Stationsauswahl verwerfen**. Weder der alte noch der neue Typ wird hinzugefügt; Station `5` bleibt unverändert. Auswahl verwerfen und den Typ ausdrücklich neu wählen. Beim Übernahmeversuch mit dem geänderten Typ meldet der Entwurf, dass er bereits einen anderen Typstand verwendet. Für eine weitere Lernstation den ursprünglichen Typ erneut importieren und wählen. |
| Mit der ursprünglichen GSD einen getrennten Entwurf mit Station `5` beginnen. Auf **Platz 3** ein Modul wählen, aber nicht übernehmen. Über **Station planen** eine Station an Adresse `6` hinzufügen; dadurch ist die erste Karte geschlossen. **Busentwurf als JSON herunterladen** wählen. | Kein Download. Die Meldung nennt **Station an Adresse 5: Steckplatz 3**. Die betroffene Stationskarte und der Platz öffnen sich, und der Fokus landet auf der Modulauswahl mit der offenen Eingabe. Eingabe übernehmen oder zurücksetzen und den Download erneut starten. |
| Im Offline-Browser mit simulierten Zustandsantworten und schmaler Ansicht den Runner-Beispielplan laden, eine Karte öffnen und eine neue Adresse eintippen. Während einer simulierten Zustandsaktualisierung im Adressfeld bleiben. | Profilwerte und Bedienelemente sollen ohne horizontales Scrollen lesbar bleiben. Die Zustandsaktualisierung soll weder den Fokus noch den offenen Adresseingabewert ändern. |
