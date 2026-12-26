# PROFIBUS-Busentwurf im Simulator

Der **PROFIBUS-Busentwurf** ist ein grafischer, lokaler Entwurf in der Engineering-Oberfläche. Am aufklappbaren **PROFIBUS-DP-Strang · Offlineprofil** stehen die Karte für den neutralen Offline-Master und die aufklappbaren Karten der geplanten Teilnehmer. Die angezeigte Masteradresse (anfangs `2`) ist nur eine Reservierung im Entwurf, kein reales Master- oder Hardwareprofil.

## Lernstation nachbauen und erneut öffnen

1. Mit leerem Entwurf beginnen. Im Projektbaum **GSD-Gerätekatalog → GSD-Datei auswählen** öffnen und [`examples/lernstation.gsd`](examples/lernstation.gsd) prüfen. Nach **Teilumfang geprüft** auf **In Sitzungskatalog übernehmen** klicken. Damit gibt es einen Katalogeintrag, aber noch keinen Teilnehmer. Das Beispiel ist synthetisch und nicht für den Bus bestimmt. Details zum Import stehen in [GSD.md](GSD.md).
2. Beim Eintrag `0x5A31 · Lernstation` auf **Station planen** klicken. Im Busentwurf `5` als Teilnehmeradresse eingeben und **Station übernehmen** wählen. Am Strang bleibt die Masteradresse `2`. Für einen anderen Entwurf lässt sie sich dort separat eingeben und mit **Masteradresse übernehmen** ändern. Master- und Teilnehmeradressen sind dezimale Ganzzahlen von `0` bis `125` und müssen innerhalb des Plans eindeutig sein.
3. Die neue Stationskarte ist zunächst **Unvollständig (unbestückt)**. In der Karte **Platz 1** öffnen, `1 · 8 DI` wählen und mit **Steckplatz 1 übernehmen** bestätigen. Für **Platz 2** entsprechend `2 · 8 DO` wählen und übernehmen. Plätze 3 und 4 bleiben leer. Die übernommenen Parameterbytes bleiben `0x00 0x02 0x10`.
4. Beim selben Katalogeintrag erneut **Station planen** wählen und die Station an Adresse `9` übernehmen. Auf ihrer Karte nur **Platz 2** mit `3 · 16 DI / 16 DO` bestücken. Im Feld **Parameterbytes** `0x00 0x03 0x10` eingeben und **Parameterbytes übernehmen** wählen. Dezimal (`0, 3, 16`) geht ebenfalls. Adresse, Steckplatz und Parameterbytes werden jeweils separat übernommen. Die erste Station behält ihre eigene Belegung und ihre unveränderten Bytes; auch die GSD-Vorgabe im Katalog bleibt unverändert.
5. Mit **Busentwurf als JSON herunterladen** den Plan als `sentinel-dp-plan.json` herunterladen und prüfen, ob der Browser die Datei tatsächlich gespeichert hat. Offene Eingaben zuerst übernehmen oder mit **Eingabe zurücksetzen** verwerfen; eine offene Stationsauswahl lässt sich mit **Stationsauswahl verwerfen** schließen. Einen bereits belegten Platz räumt die Auswahl **Leer · Modul entfernen** mit anschließender Übernahme. **Teilnehmeradresse übernehmen** ändert nur die Adresse der gewählten Station, nicht deren ID, Belegung oder Bytes.
6. Die Seite neu laden: Sitzungskatalog und nicht als Datei gesicherter Entwurf werden nicht wiederhergestellt. **Busentwurf laden (.json)** wählen und den Download oder direkt [`examples/lernstation.bus.json`](examples/lernstation.bus.json) öffnen. Nach **Struktur geprüft** auf **Datei übernehmen und Busentwurf ersetzen** klicken. Erst dieser Klick ersetzt den aktuellen Entwurf einschließlich offener Eingaben. Erwartet: Master `2`, Station `5` mit zwei Modulen und `00 02 10` (hex), Station `9` mit einer Belegung nur in Platz 2 und `00 03 10` (hex). Der leere Katalog bleibt leer. Die geladenen Stationskarten lassen sich auch ohne Katalog bearbeiten und erneut herunterladen. Neue Stationen werden dagegen weiterhin ausdrücklich aus einem geprüften Sitzungskatalog geplant, nicht aus der geladenen Datei.

## Fehlerfälle ausprobieren

Getrennte Kopien der Beispieldatei verwenden und den gültigen Plan vorher per Download sichern.

| Versuch | Erwartung |
| --- | --- |
| Für Station `9` die Adresse `2`, `5` oder `126` eingeben und übernehmen; alternativ den Master auf `5` setzen. | Deutschsprachige Meldung über die reservierte, belegte oder ungültige Adresse. Die bereits übernommenen Adressen bleiben erhalten. |
| Bei der Station mit drei Parameterbytes `0, 3` oder `0, 256, 16` eingeben und übernehmen. | Länge bzw. Bytewert wird abgewiesen. Die alten Parameter bleiben im Plan; **Eingabe zurücksetzen** verwirft den Feldentwurf. |
| In einer JSON-Kopie `version` auf `2` setzen, ein zusätzliches Feld eintragen oder `module` des ersten Steckplatzes auf `3` setzen. | Je Kopie eine deutschsprachige Dateidiagnose; keine Schaltfläche zur Übernahme. Der aktuelle Plan bleibt unverändert. |
| In einer JSON-Kopie die `ident` des ersten Steckplatzes auf `23090` setzen. | Fremdmodul-Referenz wird abgewiesen; keine Teilübernahme. |
| Gültige Datei auswählen, aber statt der Übernahme **Dateiauswahl verwerfen** klicken; alternativ nach dem Öffnen einer Stationskarte den Dialog zu **Station entfernen** abbrechen. | Keine Änderung am übernommenen Plan. Verspätete Lesergebnisse zu einer verworfenen oder durch eine neuere Auswahl ersetzten Datei werden ignoriert. |

## Format, Prüfumfang und Grenzen

- Eigenes `.json`-Format als UTF-8, maximal 1 MiB (1.048.576 Bytes). Die Pflichtfelder sind `format: "sentinel-dp-plan"`, `version: 1`, `master`, `types` und `stations`. Das Format ist kein ST-Projekt V1/V2 und kein Geräte- oder Transferformat. Öffnen und Download prüfen das Modell vollständig. Unter anderem werden zusätzliche oder fehlende Felder, doppelte JSON-Schlüssel, falsche Typen und Werte, nicht unterstützte Versionen und fehlerhafte Referenzen abgewiesen.
- Maximal 32 Stationen und 32 tatsächlich verwendete Typen, nur modulare GSD-Modelle mit 1–64 Plätzen (`Max_Module`). `types` speichert vollständige Kopien des Parser-Modells aus [`web/gsd.js`](web/gsd.js), einschließlich `maxUserPrmDataLen`. Dateiname, Kommentare und Original-GSD werden nicht gespeichert. Pro Identnummer gibt es genau einen Typstand; beim Hinzufügen einer Station wird ein anderer Typstand unter derselben Identnummer abgewiesen. Das Entfernen der letzten Station eines Typs entfernt auch dessen Kopie aus dem Plan, nicht den Katalogeintrag. Umgekehrt ändert das Entfernen eines Katalogeintrags bereits geplante Stationen nicht.
- Jede Station hat eine stabile `id` (`1` bis `2147483647`), getrennt von `address`, dazu `ident`, `slots` und `parameters`. Nur belegte Plätze stehen in `slots`. Ihre `position` beginnt bei `1`, ist eindeutig, aufsteigend sortiert und höchstens `Max_Module`. Der Slot trägt dieselbe `ident` wie die Station; `module` ist der **nullbasierte** Index in der Modulliste ihres Typstands (die UI zählt die Auswahl ab `1`). Die Stationsparameter starten als unabhängige Kopie der globalen `userPrmData`, behalten exakt deren Länge und erlauben nur Bytes `0` bis `255`.
- Lücken und unbestückte Stationen sind im speicherbaren Entwurf zulässig. Geprüft werden nur Struktur, Referenzen und Werte. Aus Konfigurationsbytes werden weder Datenlängen noch Regeln für wiederholte Module oder für zulässige Positionen abgeleitet. Auch ein vollständig bestückter Entwurf ist keine geprüfte Geräteauslegung, kein Nachweis der Hardwarekompatibilität und keine Freigabe zur Inbetriebnahme.
- Die Busplanung selbst läuft im Arbeitsspeicher der Seite und nutzt neben lokaler Dateiauswahl und Download weder dauerhaften Browserspeicher noch eine API oder das Netzwerk. Sie greift nicht auf Bus, Geräte oder Livesystem zu, ändert weder Simulatorzustand noch ST-Entwurf oder Projekt (V1/V2) und überträgt nichts.

## Offline-Tests und Bedienproben

Im Repository-Stamm beide Node-Tests starten:

```sh
node --test bus-panel.test.cjs bus-plan.test.cjs
```

Die Tests prüfen Bedienlogik und Modell ohne Server oder Geräte, unter anderem den Roundtrip der Beispieldatei, Struktur- und Referenzfehler sowie getrennte Stationsparameter. Sie ersetzen keine Browser- oder Hardwareprüfung.

| Bedienprobe im Browser | Erwartete Diagnose und Korrektur |
| --- | --- |
| Lernstation an Adresse `5` anlegen. Erneut **Station planen** wählen, `6` eingeben, aber noch nicht übernehmen. Den Katalogeintrag entfernen und eine Kopie der GSD mit geändertem Modellnamen, aber gleicher Identnummer `0x5A31` importieren. **Station übernehmen** versuchen. | Die Meldung **Die Stationsauswahl ist veraltet** verweist auf den entfernten ursprünglichen Eintrag; der Fokus springt auf **Stationsauswahl verwerfen**. Weder der alte noch der neue Typ wird hinzugefügt; Station `5` bleibt unverändert. Auswahl verwerfen und den Typ ausdrücklich neu wählen. Beim Übernahmeversuch mit dem geänderten Typ meldet der Entwurf, dass er bereits einen anderen Typstand verwendet. Für eine weitere Lernstation den ursprünglichen Typ erneut importieren und wählen. |
| Mit der ursprünglichen GSD einen getrennten Entwurf mit Station `5` beginnen. Auf **Platz 3** ein Modul wählen, aber nicht übernehmen. Über **Station planen** eine Station an Adresse `6` hinzufügen; dadurch ist die erste Karte geschlossen. **Busentwurf als JSON herunterladen** wählen. | Kein Download. Die Meldung nennt **Station an Adresse 5: Steckplatz 3**. Die betroffene Stationskarte und der Platz öffnen sich, und der Fokus landet auf der Modulauswahl mit der offenen Eingabe. Eingabe übernehmen oder zurücksetzen und den Download erneut starten. |
