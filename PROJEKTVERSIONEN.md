# Simulatorprojekte und Mischprofile lokal versionieren

`project_versions.py` archiviert eine **manuell gewählte Versionsreihe** von gültigen SENTINEL-Simulatorprojekten (V1–V5). Es ordnet kein Archiv automatisch einem Projektpfad zu. Die CLI braucht weder Installation noch laufenden Server und verwendet kein Netzwerk, keine Steuerungsgeräte und kein RUN. Sie importiert nichts auf Master 2 und gehört nicht zur DP-CLI.

**Archiv und Restore enthalten das Projekt im Klartext.** Labels erscheinen auch in der Liste. Keine vertraulichen Angaben in Labels verwenden. Archive und Wiederherstellungen außerhalb des Repos (oder unter dem bereits angelegten, ignorierten `data/`) halten und nicht hochladen. Git-Ignorierregeln sind kein Schutz vor versehentlich mitgesendeten Kopien, wiederhergestellten JSON-Dateien oder erzwungenem Hinzufügen.

## Offline-Beispiel mit frischem Arbeitsordner

Aus dem Repo-Verzeichnis ausführen. `mktemp` erzeugt einen leeren privaten Ordner außerhalb des Repos. `archiv` und `stand-0001` sind neue, geschwisterliche Pfade darin. Das Beispiel ändert weder aktive Projektdateien noch die mitgelieferte V2-Datei.

```sh
(
    set -eu
    arbeit=$(mktemp -d /tmp/sentinel-versionen.XXXXXXXX)
    printf 'Arbeitsordner: %s\n' "$arbeit"
    printf '%s\r\n' '{"version":1,"addresses":[5],"program":"S5.Q0 := S5.I0;"}' \
        > "$arbeit/anlauf.json"

    python3 -B project_versions.py save "$arbeit/archiv" "$arbeit/anlauf.json" --label "Anlauf"
    python3 -B project_versions.py save "$arbeit/archiv" examples/symbolik.json --label "Mit Symbolik"
    python3 -B project_versions.py list "$arbeit/archiv"
    python3 -B project_versions.py check "$arbeit/archiv" 1
    python3 -B project_versions.py restore "$arbeit/archiv" 1 "$arbeit/stand-0001"
    cmp "$arbeit/anlauf.json" "$arbeit/stand-0001/projekt.json"
)
```

`list` zeigt hier `0001` (V1) und `0002` (V2), jeweils mit ISO-UTC-Zeit, Label und SHA-256, aber ohne Projektquelltext. `check` prüft Revision 1; `restore` stellt ausdrücklich diese ältere Revision wieder her. `cmp` bleibt bei bytegleichen Dateien still. Der Arbeitsordner bleibt zur Kontrolle erhalten. Weitere Simulatorbeispiele: [`kontaktplan.json` (V3)](examples/kontaktplan.json), [`funktionsplan.json` (V4)](examples/funktionsplan.json) und [`schrittkette.json` (V5)](examples/schrittkette.json). `examples/schalter-schuetz.json` ist ein Hardwareprofil, keine gültige Simulatorquelle.

## Eigenes Archiv für Mischprofile

Für den [ET-200L-Mischprofil-Editor](PROFIBUS.md#mischprofil-im-browser)
eine **separate** Versionsreihe verwenden. Die Option `--mischprofil`
steht vor dem Befehl und ist für jede Aktion nötig. Ohne Option gelten
weiterhin ausschließlich die Simulatorformate. Keine automatische Erkennung.

```sh
(
    set -eu
    arbeit=$(mktemp -d /tmp/sentinel-mischprofil.XXXXXXXX)
    printf 'Arbeitsordner: %s\n' "$arbeit"
    python3 -B project_versions.py --mischprofil save "$arbeit/archiv" examples/mischprofil.shadow.json --label "Original"
    python3 -B project_versions.py --mischprofil list "$arbeit/archiv"
    python3 -B project_versions.py --mischprofil check "$arbeit/archiv" 1
    python3 -B project_versions.py --mischprofil restore "$arbeit/archiv" 1 "$arbeit/alt"
    cmp examples/mischprofil.shadow.json "$arbeit/alt/mischprofil.shadow.json"
)
```

Der eigene Container `sentinel-dp-shadow-revision` enthält genau die
ursprüngliche Profildatei als Quelle. Die Prüfung umfasst das Format
`sentinel-dp-shadow` V1, Master, geordnete Stationen und ST mit den
zulässigen E/A-Breiten, **keinen Scan**. Auch gültige Offline-Pläne mit
mehr als drei Stationen sind archivierbar; das erweitert keine Laufgrenze.
`check` nennt den Datei-SHA-256 zum Abgleich mit der Konsole.

Das Ergebnis ist ausschließlich eine neue Datei `mischprofil.shadow.json`
im neuen Zielordner, nicht `projekt.json`. Keine Prüfbytes, Lauf-ID,
Bestätigungen, Messdaten oder Freigaben werden ergänzt. Ein vorhandener
RAM-Stand bleibt unverändert. Die wiederhergestellte Datei im Editor
öffnen oder in der [STOP-Konsole](PROFIBUS.md#mischprofil-in-den-ram-übernehmen)
mit `vergleichen PFAD` prüfen. Eine Übernahme bleibt ein eigener Vorgang.
Die folgenden Datei-, Platz- und Prüfgrenzen gelten für beide Varianten.

## Befehle und Grenzen

- `save ARCHIV QUELLE --label "Anlauf"` liest eine vorhandene reguläre UTF-8-JSON-Datei (bis 64 KiB, ohne BOM), keinen symbolischen Link und keine Quelle im Archiv. Es gibt keinen Demo-Fallback. Labels werden getrimmt und müssen danach 1–80 Unicode-Zeichen lang sein; Steuerzeichen und Zeilenumbrüche sind nicht erlaubt. Fehlt das Archiv, wird nur dessen letzter Ordner privat angelegt, nicht der Elternpfad. Die Dateien heißen `0001.sentinel-rev` bis `0256.sentinel-rev`. Nur ein lückenloses, gültiges Archiv wird fortgeschrieben. Konkurrierende Schreibvorgänge können mit Konflikt abbrechen; vorhandene Revisionen werden nie ersetzt. Es gibt keinen Löschbefehl.
- `list ARCHIV` prüft das ganze dedizierte Archiv. `list` und `save` melden eine ungültige oder fehlende Revision mit Nummer und akzeptieren keine Fremdeinträge. Ein temporärer Eintrag kann auf einen laufenden oder unterbrochenen Schreibvorgang hinweisen. Die CLI liest keine Fremdeinträge und räumt sie nicht auf.
- `check ARCHIV NUMMER` prüft nur die gewählte Revision (1–256): JSON-Container, beide Prüfsummen und Ladefähigkeit mit dem gewählten Parser (Simulatorprojekt oder Mischprofil). Eine andere beschädigte Revision muss eine gezielte Prüfung oder Rettung nicht verhindern.
- `restore ARCHIV NUMMER NEUER_ORDNER` prüft die gewählte Revision ebenso und veröffentlicht bytegleich `NEUER_ORDNER/projekt.json` (mit `--mischprofil`: `NEUER_ORDNER/mischprofil.shadow.json`), einschließlich Whitespace, Schlüsselfolge und CRLF. Der Zielordner muss neu sein und außerhalb des Archivs liegen; sein Elternordner muss bereits existieren. Es wird nichts ausgecheckt oder ersetzt. RETAIN, Sperren, HMI-Dateien und Live- oder Laufzeitdaten werden weder übernommen noch angefasst.

**Rückgabe- und Exitcodes:** `main(argv=None)` verwendet bei `None` die Prozessargumente. Die Funktion gibt `0` bei Erfolg oder Hilfe, `1` bei Validierungs- oder Dateifehlern und `2` bei falscher Befehlsverwendung zurück. Sie fängt das von `argparse` bei Hilfe oder Aufruffehlern ausgelöste `SystemExit` ab und gibt dessen Code zurück. Die Standardmeldungen von `argparse` sind nicht zwingend deutsch; bei Validierungs- oder Dateifehlern gibt die CLI eine eigene deutsche Fehlermeldung auf der Standardfehlerausgabe aus. Bei normal funktionierenden Ausgabekanälen sind die Rückgabewerte zugleich die Prozess-Exitcodes. Bei einer kaputten Pipe ist der Prozess-Exitcode nicht garantiert, etwa wenn der Interpreter beim Beenden noch gepufferte Ausgabe zu schreiben versucht.

Jeder Revisionscontainer ist höchstens 512 KiB groß und enthält den Originaltext, seinen SHA-256 und eine zweite Prüfsumme über die übrigen Containerfelder als kanonisches UTF-8-JSON. Die Prüfsummen erkennen Beschädigungen, bestätigen aber weder Herkunft noch Authentizität und sind keine Signatur.

Neu angelegte Archiv- und Restore-Ordner sind privat (`0700`), neu veröffentlichte Revisionsdateien und wiederhergestellte Quelldateien ebenfalls (`0600`). Lassen sich diese Modi nicht herstellen, meldet der Befehl einen Fehler statt Erfolg, auch bei einer restriktiven `umask`. Bestehende Modi und die globale `umask` werden nicht geändert.

Vorausgesetzt wird ein vertrauenswürdiger, während des Befehls stabiler lokaler Linux-Verzeichnisbaum mit Hardlinks und Verzeichnis-`fsync`, ohne Bind-Mount-Umleitungen fremder Unterverzeichnisse. Aliasnamen desselben Archivverzeichnisses umgehen die Archivgrenze nicht. Ein `..` nach einem regulär vorhandenen Verzeichnis ist für sich genommen kein Ablehnungsgrund; symbolische Links in Zwischenpfaden behalten ihre Linux-Pfadsemantik. Symbolische Links an den Endpunkten und nicht reguläre Quelldateien sind unzulässig. Der sichere Lesezugriff setzt `O_PATH` und `/proc/self/fd` voraus.

Schreiben erfolgt über eine private temporäre Datei und atomare Veröffentlichung ohne Ersetzen. Ein Fehler oder eine Unterbrechung nach der Veröffentlichung bedeutet nicht, dass die Datei fehlt: **Vor einem erneuten Versuch das Ziel prüfen**, insbesondere wenn die Dauerhaftigkeit nicht bestätigt ist, die Bereinigung fehlschlug oder keine Meldung ankam. Es gibt keine Garantie für Ausgabe oder Bereinigung bei Signalen (einschließlich Kill), defekten Ausgabekanälen, Strom- oder Hardwareausfall oder böswilliger Manipulation.
