# Simulatorprojekte, Bedienprojekte, Mischprofile und Mischpakete lokal versionieren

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

`list` zeigt hier `0001` (V1) und `0002` (V2), jeweils mit ISO-UTC-Zeit, Label und SHA-256, aber ohne Projektquelltext. `check` prüft Revision 1; `restore` stellt ausdrücklich diese ältere Revision wieder her. `cmp` bleibt bei bytegleichen Dateien still. Der Arbeitsordner bleibt zur Kontrolle erhalten. Weitere Simulatorbeispiele: [`kontaktplan.json` (V3)](../examples/kontaktplan.json), [`funktionsplan.json` (V4)](../examples/funktionsplan.json) und [`schrittkette.json` (V5)](../examples/schrittkette.json). `examples/schalter-schuetz.json` ist ein Hardwareprofil, keine gültige Simulatorquelle.

## Bedienprojekt mit HMI-Bild und Rezepten

Mit `--bedienprojekt` erhält **ein zusammengehöriger Stand** eine
Revisionsnummer in einem eigenen Archiv. Drei fertige Dateien unter
folgenden Namen in einen privaten Quellordner kopieren:

| Datei | Inhalt | Grenze |
|---|---|---|
| `projekt.json` | symbolisches V2-ST-Projekt mit Eingangssymbol, ohne RETAIN | 64 KiB |
| `bild.hmi.json` | [HMI-Bild](HMI.md) V1 oder V2 | 1 MiB |
| `werte.recipes.json` | [Rezeptdatei](REZEPTE.md) V1 | 1 MiB |

Der Ordner und die drei Dateien dürfen keine Symlink-Endpunkte sein.
Alle anderen Einträge bleiben unberührt. Während des Sicherns die Dateien
nicht ändern: Die CLI liest sie nacheinander, nicht als Dateisystem-Snapshot.
Zwei verschiedene Bilder oder Rezeptstände für dasselbe Programm lassen
sich nicht anhand der Projektbindung unterscheiden. Die Auswahl der
gewünschten Kombination liegt beim Bediener.

Nur diese Option benötigt zusätzlich **Node.js ab 22** aus einem
vertrauenswürdigen absoluten Verzeichnis im `PATH`. Der feste lokale
Prüfer [check_operator_bundle.cjs](../check_operator_bundle.cjs) verwendet
`web/hmi-model.js` und `web/recipe-model.js` wie die Bedienseite. Je
geprüfter Revision erhält er die Daten per Standardeingabe, keine
Dateipfade. Ohne erfolgreiche Prüfung gibt es keine Übernahme.
Beide eingebetteten Projekte müssen exakt zum geladenen ST-Projekt passen:
Programmtext, Stations- und Symbolreihenfolge, Namen und Adressierung.
Beim Restore muss das lokale Linux-System zusätzlich `ctypes` und
`renameat2(RENAME_NOREPLACE)` unterstützen.

```sh
(
    set -eu
    arbeit=$(mktemp -d /tmp/sentinel-bedienprojekt.XXXXXXXX)
    printf 'Arbeitsordner: %s\n' "$arbeit"
    mkdir -m 700 "$arbeit/quelle"
    cp examples/symbolik.json "$arbeit/quelle/projekt.json"
    cp examples/symbolik.bedienung.hmi.json "$arbeit/quelle/bild.hmi.json"
    cp examples/symbolik.recipes.json "$arbeit/quelle/werte.recipes.json"
    version() { python3 -B project_versions.py --bedienprojekt "$@"; }
    version save "$arbeit/archiv" "$arbeit/quelle" --label "Mit Eingangstaster"
    cp examples/symbolik.hmi.json "$arbeit/quelle/bild.hmi.json"
    version save "$arbeit/archiv" "$arbeit/quelle" --label "Nur Anzeige"
    version list "$arbeit/archiv"
    version check "$arbeit/archiv" 1
    version restore "$arbeit/archiv" 1 "$arbeit/alt"
    cmp examples/symbolik.json "$arbeit/alt/projekt.json"
    cmp examples/symbolik.bedienung.hmi.json "$arbeit/alt/bild.hmi.json"
    cmp examples/symbolik.recipes.json "$arbeit/alt/werte.recipes.json"
)
```

Die drei Vergleiche müssen still bleiben. Der neue Zielordner erscheint
erst nach Vorbereitung aller drei Dateien. Auch ein leerer vorhandener
Ordner wird nicht ersetzt. Nach einem Abbruch das Ziel und mögliche
private Zwischenordner `.sentinel-tmp-*` im Elternverzeichnis prüfen.
Kein Rückschreiben in den Quellordner. Der Container
`sentinel-operator-revision` (bis 5 MiB) enthält unter `source` die drei
Originaltexte mit den festen Dateinamen als Schlüsseln. Die angezeigte
SHA-256 gilt für dieses ganze Objekt als kompaktes UTF-8-JSON mit
sortierten Schlüsseln, nicht nur für die ST-Datei.

Für den [HMI-Simulator](HMI-DIENST.md) das wiederhergestellte Projekt
bei einem separaten, bewusst gewählten Start verwenden. In STOP
**HMI-Bilddatei auswählen → Bild übernehmen**, danach **Rezeptdatei
auswählen → Datei lokal übernehmen**. Im Beispiel muss jetzt wieder
der Eingangstaster **Startsignal** vorhanden sein. Das Zurückholen setzt
keine Eingänge, startet kein RUN und stellt weder Zertifikate, Konten,
Freigaben noch Betriebswerte wieder her.

Offline-Tests: `python3 -B -m unittest tests.projects.test_operator_versions`.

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

## V2-Mischpaket gemeinsam sichern

`--mischprofil` sichert nur das Ziel. Mit **`--mischpaket`** bleiben auch
das ST-Projekt und die Zuordnung erhalten. Zwei Kanaldateien können sich
in ihren Bytes unterscheiden, obwohl sie dasselbe Zielprogramm ergeben.
Für Pakete ein eigenes Archiv verwenden.

Quelle ist der fertige [Paketordner der STOP-Konsole](PROFIBUS.md#v2-paket-in-der-stop-konsole):
`projekt.json`, `mischprofil.kanaele.json` und `mischprofil.shadow.json`
(jeweils UTF-8, höchstens 64 KiB). Die Konsole muss nicht laufen und
eine Übernahme ist nicht nötig. **Nicht** die gleichnamige Profildatei aus
`examples/` statt des Exports verwenden. Keine symbolischen Links für den
Ordner oder die drei Dateien. Andere Einträge werden nicht mitgesichert.
Während des Sicherns nichts ändern: Die Dateien werden nacheinander aus
demselben geöffneten Verzeichnis gelesen, nicht als atomare Momentaufnahme.

Im selben Terminal mit dem vorbereiteten Ordner `$ziel` aus dem Beispiel:

```sh
(
    set -eu
    test -n "$ziel"
    arbeit=$(mktemp -d /tmp/sentinel-paket.XXXXXXXX)
    printf 'Archiv und Wiederherstellung unter: %s\n' "$arbeit"
    version() { python3 -B project_versions.py --mischpaket "$@"; }
    version save "$arbeit/archiv" "$ziel" --label "Start auf S7.I31"
    version list "$arbeit/archiv"
    version check "$arbeit/archiv" 1
    version restore "$arbeit/archiv" 1 "$arbeit/alt"
    for datei in projekt.json mischprofil.kanaele.json mischprofil.shadow.json; do
        cmp "$ziel/$datei" "$arbeit/alt/$datei"
    done
)
```

Erwartet: Revision 0001, drei stille Vergleiche. `check` nennt den
Paket-SHA-256 und die drei Datei-Hashes in derselben Reihenfolge wie die
[Paketzeile](PROFIBUS.md#v2-paket-im-browser-vergleichen). Der Paket-Hash gilt
für das Objekt `source` aus Dateinamen und Originaltexten als kompaktes UTF-8-JSON
mit sortierten Schlüsseln. Er ist weder die Export- noch die Zeilenprüfsumme.
Container: `sentinel-dp-package-revision`, Version 1, höchstens 512 KiB.

Das [Engineering](PROFIBUS.md#v2-paket-im-engineering-herunterladen)
kann nach der V2-Vorprüfung genau diese Einzelrevision erzeugen.
Nummer immer 0001, Label „Engineering V2“, UTC aus der Browseruhr.
Das ist kein Fortschreiben eines Archivs. Auch bei mehreren Downloads
niemals eine bestehende Revision überschreiben oder bloß umnummerieren.

Für die [direkte RAM-Übernahme in STOP](PROFIBUS.md#eine-v2-paketrevision-direkt-in-stop-übernehmen)
reicht eine einzelne solche Datei mit unverändertem Namen, etwa
`0001.sentinel-rev`. `v2-revision-pruefen PFAD` prüft die gewählte Datei
und zusätzlich die Konsolenvorschau mit Nullbild. Es ersetzt weder die
Prüfung des ganzen Archivs noch die ausdrückliche Bestätigung. Das
Versionswerkzeug selbst installiert und startet weiterhin nichts.

Bei jeder geprüften Revision übersetzt SENTINEL das symbolische V2-Projekt
mit der gebundenen Kanaldatei erneut und prüft das kompilierte Ergebnis.
Schon ein zusätzlicher Zeilenumbruch **im Ziel** verhindert die Übernahme
ins Archiv. Bei geänderter Kanaldatei und weiterhin gültiger Bindung kann
eine neue Revision mit identischem Ziel entstehen. `save` und `list` prüfen
das ganze Archiv, `check` und `restore` nur die gewählte Revision.

Wie beim Bedienprojekt liest die CLI vor der Veröffentlichung alle drei
Dateien im privaten Zwischenordner zurück und vergleicht sie bytegenau.
Erst dann erscheint der neue Zielordner per Linux-`renameat2(RENAME_NOREPLACE)`
(`ctypes` erforderlich). Kein Ersetzen, keine Wiederherstellung von
RAM-IDs, Freigaben oder Sperren, kein Scan, keine Installation und kein
Start. Zum Abgleich mit einem bereits übernommenen Paket in der STOP-Konsole
`paket-vergleichen ORDNER` mit dem vollständigen Pfad zum Ordner `alt` verwenden.

Offline-Tests: `python3 -B -m unittest tests.projects.test_package_versions`.

## KOP- und FUP-Pakete gemeinsam sichern

Für eine einzelne Übergabe gibt es den
[direkten Paketexport](PROFIBUS.md#grafikrevision-aus-projekt-und-kanaldatei-erzeugen)
mit `profile_map.py --kop` oder `--fup` und `--paket-export ORDNER PRÜFSUMME`.
Er erzeugt nach dem vollständigen Signalbildvergleich eine Revision 0001
mit Label „Engineering KOP“ bzw. „Engineering FUP“. Anders als `save`
benötigt er keinen vorbereiteten Ordner mit allen drei Quelldateien.
Er schreibt nicht in ein bestehendes Archiv. Für `check` und `restore`
den privaten Ausgabeordner als Archiv und die Nummer 1 verwenden.

Für jeden Pakettyp eine **eigene Versionsreihe** anlegen. Anders als beim
einzelnen Simulatorprojekt oder bei `--mischprofil` bleibt nachvollziehbar,
welcher Plan über welche Kanäle zum ST-Ziel gehört.

| Modus | Quellprojekt | Kanaldatei | Ziel |
| --- | --- | --- | --- |
| `--kop-paket` | `kontaktplan.json` (V3) | `kontaktplan.kanaele.json` | `mischprofil.shadow.json` |
| `--fup-paket` | `funktionsplan.json` (V4) | `funktionsplan.kanaele.json` | `mischprofil.shadow.json` |

Das Beispiel setzt den [vorbereiteten Paketordner](PROFIBUS.md#grafikpaket-in-der-stop-konsole)
`$ziel` mit dem **FUP**-Export voraus. Eine RAM-Übernahme ist nicht nötig.
Für **KOP** den passenden Paketordner wählen und die beiden Zuweisungen durch
`modus=--kop-paket` und `plan=kontaktplan` ersetzen.

```sh
(
    set -eu
    test -n "$ziel"
    modus=--fup-paket
    plan=funktionsplan
    arbeit=$(mktemp -d /tmp/sentinel-grafik.XXXXXXXX)
    printf 'Archiv und Wiederherstellung unter: %s\n' "$arbeit"
    version() { python3 -B project_versions.py "$modus" "$@"; }
    version save "$arbeit/archiv" "$ziel" --label "Erste Belegung"
    version list "$arbeit/archiv"
    version check "$arbeit/archiv" 1
    version restore "$arbeit/archiv" 1 "$arbeit/alt"
    for datei in "$plan.json" "$plan.kanaele.json" mischprofil.shadow.json; do
        cmp "$ziel/$datei" "$arbeit/alt/$datei"
    done
)
```

Erwartet: Revision 0001, Paket- und drei Datei-Hashes bei `check`, drei
stille Vergleiche. Der Paket-Hash gilt wie beim V2-Paket für das kanonische
Dateiobjekt, **nicht** als Exportprüfsumme. Die Container haben Version 1,
höchstens 512 KiB und das Format `sentinel-dp-kop-package-revision` bzw.
`sentinel-dp-fup-package-revision`. Es gibt keine automatische Spracherkennung.
Nur die drei genannten regulären UTF-8-Dateien (je höchstens 64 KiB)
werden aus dem geöffneten Quellordner gelesen. Nichts dabei ändern:
Die drei Lesezugriffe sind kein atomarer Schnappschuss.

`save` prüft die Quelle und alle bisherigen Revisionen, `list` alle Revisionen,
`check` und `restore` nur die gewählte. Jede Prüfung übersetzt den Graphen
mit der an seine Originalbytes gebundenen Kanaldatei in STOP neu. Sie lässt
höchstens zwölf verschiedene benutzte Eingänge zu, kompiliert das Ziel
und verlangt den **bytegleichen Export**. Ein zusätzlicher Zeilenumbruch
im Ziel genügt zur Ablehnung. Eine anders formatierte, weiterhin gültige
Kanaldatei kann dagegen bei gleichem Ziel eine eigene Revision bilden.

Wie beim V2-Paket erscheint der neue Ordner erst nach Rücklesen aller
Dateien per Linux-`renameat2(RENAME_NOREPLACE)`. Kein Scan, keine Übernahme
und kein Start. Das Archiv ersetzt **nicht** den vollständigen
Signalbildvergleich: Für eine spätere Prüfung in der STOP-Konsole
`fup-paket-pruefen ORDNER` bzw. `kop-paket-pruefen ORDNER` mit dem Pfad
zum wiederhergestellten Ordner verwenden. Alternativ die
[Archivdatei direkt prüfen](PROFIBUS.md#eine-grafikrevision-direkt-in-stop-übernehmen):
`fup-revision-pruefen PFAD` bzw. `kop-revision-pruefen PFAD`,
etwa mit dem vollständigen Pfad zu `archiv/0001.sentinel-rev`.
Beide Wege prüfen alle Eingangsbilder. Erst `uebernehmen CODE`
würde den RAM-Stand ersetzen.

Offline-Tests: `python3 -B -m unittest tests.projects.test_graph_versions`.

## SFC und Kanaldatei gemeinsam sichern

Mit `--sfc-paar` gehören **Schrittkette und E/A-Zuordnung** zu derselben
Revision. Die Option liest aus dem gewählten Quellordner nur
`schrittkette.json` (V5) und `schrittkette.kanaele.json`
(`sentinel-profile-map` V1), je höchstens 64 KiB UTF-8. Die Kanaldatei
enthält den Stationsplan und muss auf die exakten Projektbytes verweisen.
Die Originale während des Sicherns nicht verändern: Sie werden
nacheinander gelesen. Weitere Dateien wie ST-Exporte, Verläufe oder
`.sfcprobe` werden weder gelesen noch wiederhergestellt.

Für ein eigenes Paar zuerst die [Kanaldatei im Browser erstellen](SFC.md#kanaldatei-im-browser-erstellen).
Beide Dateien unter den genannten Namen ablegen, dabei nicht neu formatieren.
Für das mitgelieferte Beispiel im Projektverzeichnis ausführen:

```sh
(
    set -eu
    arbeit=$(mktemp -d /tmp/sentinel-sfc.XXXXXXXX)
    printf 'Arbeitsordner: %s\n' "$arbeit"
    archiv="$arbeit/revisionen"
    alt="$arbeit/stand-0001"
    python3 -B project_versions.py --sfc-paar save "$archiv" examples --label "Beide Zweige"
    python3 -B project_versions.py --sfc-paar list "$archiv"
    python3 -B project_versions.py --sfc-paar check "$archiv" 1
    python3 -B project_versions.py --sfc-paar restore "$archiv" 1 "$alt"
    cmp examples/schrittkette.json "$alt/schrittkette.json"
    cmp examples/schrittkette.kanaele.json "$alt/schrittkette.kanaele.json"
    python3 -B sfc_profile.py "$alt/schrittkette.json" "$alt/schrittkette.kanaele.json" \
      --bild S5:0000 S6:0000 S7:00000080 \
      --bild S5:0000 S6:0000 S7:00000000 \
      --bild S5:0100 S6:0000 S7:00000000 \
      --bild S5:0000 S6:0000 S7:00000100 \
      --bild S5:0000 S6:0000 S7:00000000 \
      --bild S5:0100 S6:0000 S7:00000000 \
      --bild S5:0000 S6:0000 S7:00000000
)
```

`check` zeigt den gemeinsamen SHA-256 und beide Datei-Prüfsummen.
Beim Beispiel beginnt der gemeinsame Wert mit `0c3e2030ffe7`. Beide
`cmp` bleiben bei Erfolg still. Erst der **separate letzte Befehl** führt
die [Signalfolge mit beiden Zweigen](SFC.md#sfc-mit-mischprofilkanälen-erproben)
auf einem privaten Kern aus. S6 Soll-QW: `0, 32768, 32768, 0, 0, 1, 0`.
Bild 7 hält Schritt 4; der anschließende STOP setzt auf Schritt 1 zurück.

Das eigene Archivformat `sentinel-sfc-pair-revision` V1 nutzt die
[gemeinsamen Grenzen](#befehle-und-grenzen). `save` prüft die Quelle und
die ganze bisherige Reihe, `list` die ganze Reihe. `check` und `restore`
prüfen ausschließlich die gewählte Revision: Ein anderer beschädigter
Eintrag verhindert die Rettung eines intakten Paares nicht. Bei einem
ungültigen Paar entsteht kein Restore-Ziel. Ein bestehender Zielordner
wird nie ersetzt.

Die statische Prüfung umfasst V5-Graph, Aktionen, Übergänge, Zuordnung
und den unbenutzten Anfangszustand in STOP. Sie führt keine Signalfolge
aus und bestätigt keine Verdrahtung. Das Paar hat **kein ST-Ziel** und
ist keine übernehmbare Revision für die Mischprofilkonsole. Es gibt
weder eine Installation noch einen Buszugriff. Für eine Schrittkette
ohne Kanaldatei weiter den Standardmodus für Einzelprojekte verwenden.

Offline-Tests: `python3 -B -m unittest tests.projects.test_sfc_versions`
(der native Vergleich benötigt die lokal gebaute Bibliothek).

## Befehle und Grenzen

Die folgenden Einzeldateigrenzen gelten für den Standardmodus und
`--mischprofil`. Bei `--bedienprojekt`, `--mischpaket`, `--kop-paket`,
`--fup-paket` und `--sfc-paar` gelten stattdessen der Quellordner, die
zwei bzw. drei Dateien und die Containergrenze des jeweiligen Modus.
Vor der Veröffentlichung eines solchen Restore-Ordners werden die
Dateien zurückgelesen, die Dateiliste und die Ordneridentität geprüft.
Bei unerwarteten Einträgen bricht die Veröffentlichung ab. Fremde
Einträge werden nicht aufgeräumt. Die Prüfung ersetzt keinen stabilen
Verzeichnisbaum; sie ist nicht atomar mit der Umbenennung.

- `save ARCHIV QUELLE --label "Anlauf"` liest eine vorhandene reguläre UTF-8-JSON-Datei (bis 64 KiB, ohne BOM), keinen symbolischen Link und keine Quelle im Archiv. Es gibt keinen Demo-Fallback. Labels werden getrimmt und müssen danach 1–80 Unicode-Zeichen lang sein; Steuerzeichen und Zeilenumbrüche sind nicht erlaubt. Fehlt das Archiv, wird nur dessen letzter Ordner privat angelegt, nicht der Elternpfad. Die Dateien heißen `0001.sentinel-rev` bis `0256.sentinel-rev`. Nur ein lückenloses, gültiges Archiv wird fortgeschrieben. Konkurrierende Schreibvorgänge können mit Konflikt abbrechen; vorhandene Revisionen werden nie ersetzt. Es gibt keinen Löschbefehl.
- `list ARCHIV` prüft das ganze dedizierte Archiv. `list` und `save` melden eine ungültige oder fehlende Revision mit Nummer und akzeptieren keine Fremdeinträge. Ein temporärer Eintrag kann auf einen laufenden oder unterbrochenen Schreibvorgang hinweisen. Die CLI liest keine Fremdeinträge und räumt sie nicht auf.
- `check ARCHIV NUMMER` prüft nur die gewählte Revision (1–256): JSON-Container, beide Prüfsummen und Ladefähigkeit mit dem gewählten Parser (Simulatorprojekt oder Mischprofil). Eine andere beschädigte Revision muss eine gezielte Prüfung oder Rettung nicht verhindern.
- `restore ARCHIV NUMMER NEUER_ORDNER` prüft die gewählte Revision ebenso und veröffentlicht bytegleich `NEUER_ORDNER/projekt.json` (mit `--mischprofil`: `NEUER_ORDNER/mischprofil.shadow.json`), einschließlich Whitespace, Schlüsselfolge und CRLF. Der Zielordner muss neu sein und außerhalb des Archivs liegen; sein Elternordner muss bereits existieren. Es wird nichts ausgecheckt oder ersetzt. RETAIN, Sperren, HMI-Dateien und Live- oder Laufzeitdaten werden weder übernommen noch angefasst.

**Rückgabe- und Exitcodes:** `main(argv=None)` verwendet bei `None` die Prozessargumente. Die Funktion gibt `0` bei Erfolg oder Hilfe, `1` bei Validierungs- oder Dateifehlern und `2` bei falscher Befehlsverwendung zurück. Sie fängt das von `argparse` bei Hilfe oder Aufruffehlern ausgelöste `SystemExit` ab und gibt dessen Code zurück. Die Standardmeldungen von `argparse` sind nicht zwingend deutsch; bei Validierungs- oder Dateifehlern gibt die CLI eine eigene deutsche Fehlermeldung auf der Standardfehlerausgabe aus. Bei normal funktionierenden Ausgabekanälen sind die Rückgabewerte zugleich die Prozess-Exitcodes. Bei einer kaputten Pipe ist der Prozess-Exitcode nicht garantiert, etwa wenn der Interpreter beim Beenden noch gepufferte Ausgabe zu schreiben versucht.

Jeder Revisionscontainer ist höchstens 512 KiB groß (Bedienprojekt: 5 MiB) und enthält den Originaltext oder das Dateiobjekt, dessen SHA-256 und eine zweite Prüfsumme über die übrigen Containerfelder als kanonisches UTF-8-JSON. Die Prüfsummen erkennen Beschädigungen, bestätigen aber weder Herkunft noch Authentizität und sind keine Signatur.

Für die vier Archivbefehle eine beschreibbare, blockierende Standardausgabe
verwenden. Fehlt sie oder ist der Ausgabedeskriptor nicht blockierend,
lehnt die CLI den Befehl vor der Veröffentlichung ab. Ein späterer
Schreib- oder Flush-Fehler kann dagegen **nach** dem Speichern oder
Wiederherstellen auftreten. Dann das Ziel prüfen, nicht blind wiederholen.
Auch erfolgreiche Ausgabe bestätigt nicht, dass sie gelesen wurde.

Neu angelegte Archiv- und Restore-Ordner sind privat (`0700`), neu veröffentlichte Revisionsdateien und wiederhergestellte Quelldateien ebenfalls (`0600`). Lassen sich diese Modi nicht herstellen, meldet der Befehl einen Fehler statt Erfolg, auch bei einer restriktiven `umask`. Bestehende Modi und die globale `umask` werden nicht geändert.

Vorausgesetzt wird ein vertrauenswürdiger, während des Befehls stabiler lokaler Linux-Verzeichnisbaum mit Hardlinks und Verzeichnis-`fsync`, ohne Bind-Mount-Umleitungen fremder Unterverzeichnisse. Aliasnamen desselben Archivverzeichnisses umgehen die Archivgrenze nicht. Ein `..` nach einem regulär vorhandenen Verzeichnis ist für sich genommen kein Ablehnungsgrund; symbolische Links in Zwischenpfaden behalten ihre Linux-Pfadsemantik. Symbolische Links an den Endpunkten und nicht reguläre Quelldateien sind unzulässig. Der sichere Lesezugriff setzt `O_PATH` und `/proc/self/fd` voraus.

Schreiben erfolgt über eine private temporäre Datei und atomare Veröffentlichung ohne Ersetzen. Ein Fehler oder eine Unterbrechung nach der Veröffentlichung bedeutet nicht, dass die Datei fehlt: **Vor einem erneuten Versuch das Ziel prüfen**, insbesondere wenn die Dauerhaftigkeit nicht bestätigt ist, die Bereinigung fehlschlug oder keine Meldung ankam. Es gibt keine Garantie für Ausgabe oder Bereinigung bei Signalen (einschließlich Kill), defekten Ausgabekanälen, Strom- oder Hardwareausfall oder böswilliger Manipulation.
