# Schrittkette (SFC) · Simulation und Signalproben

Projektversion 5 (V5) führt eine Schrittkette mit genau einem aktiven Schritt in RUN aus. Der Graph ist die einzige Programmquelle; `program` bleibt leer. Eine Aktion setzt genau einen simulierten Sollausgang. Eine Transition prüft den Pegel eines einzelnen Eingangs, direkt oder negiert; sie wartet nicht auf eine Flanke. Das ist ein begrenztes Simulatorprofil, kein vollständiges IEC‑61131‑3-SFC.

## Beispiel laden und starten

1. Im Simulator **STOP** wählen und [`examples/schrittkette.json`](../examples/schrittkette.json) über **JSON als Entwurf importieren** öffnen. Einen gegebenenfalls nötigen Ersatz des bisherigen Entwurfs bewusst bestätigen. Unter **Projekteditor** erscheint **Schrittkette (SFC) · Nur Simulator**. Der Import ersetzt weder das gespeicherte Projekt noch startet er es.
2. **SFC prüfen** prüft ohne Speichern oder Moduswechsel, auch in RUN. In STOP über **Projekt speichern** den Entwurf übernehmen. Speichern prüft nochmals; die separate Schaltfläche **SFC prüfen** ist keine Freigabe und keine Voraussetzung zum Speichern.
3. Die Eingänge im **E/A-Monitor** an **Station 5** vorwählen und **RUN (Start)** wählen. Die Signalfolge unten erprobt beide Zweige. RUN startet den gespeicherten Stand, nicht den Entwurf. Bei abweichendem oder unfertigem Entwurf, Projektkonflikt oder fehlender RUN-Epoche bietet der Browser keinen RUN-Start an.

## Beispiel grafisch nachbauen

1. In **STOP** unter **Simulierte Stationsadressen** nur `5` einstellen. In der **Symboltabelle** über **Symbol hinzufügen** diese Zuordnungen anlegen oder vorhandene Zeilen anpassen: `Wahl` → `S5.I0`, `Weiter` → `S5.I1`, `Reset` → `S5.I2`, `Links` → `S5.Q0`, `Rechts` → `S5.Q1`, `Fertig` → `S5.Q2`. Andere Symbolzeilen für den exakten Nachbau entfernen.
2. **Neue Schrittkette** wählen und bei Bedarf den Ersatz der bisherigen Entwurfslogik bestätigen. Ist bereits SFC geöffnet, den bisherigen Entwurf bei Bedarf exportieren und zunächst **Zu ST wechseln** wählen; den leeren Zwischenentwurf nicht speichern. Die neue Kette enthält bereits `#1 Start` und `#2 Aktiv` sowie die Transition `#1 → #2` mit `S5.I0`.
3. `#2 Aktiv` anklicken. Unter **Schrittdetails** den Namen, die **Ausgangsaktion (leer: keine)** sowie **Spalte** und **Zeile** nach Tabelle ändern und **Schritt übernehmen** wählen. `#1 Start` bleibt unverändert. **Gesamtes Raster zeigen** wählen, falls eine Zielzelle nicht sichtbar ist. Die Schritte `#3` und `#4` in dieser Reihenfolge aus **Palette: Schritt einsetzen** auf freie Zellen ziehen. Ohne Ziehen: Palette anklicken, freie **+**-Zelle wählen oder Koordinaten einstellen und **Schritt hier einsetzen** wählen. Neue Schritte bekommen die kleinste freie ID. Namen und Aktionen anschließend in den Schrittdetails übernehmen. Vorhandene Schritte lassen sich durch Ziehen oder über **Spalte** und **Zeile** verschieben.

   | ID | Schrittname | Spalte | Zeile | Initialschritt | Ausgangsaktion |
   | ---: | --- | ---: | ---: | --- | --- |
   | 1 | Start | 1 | 0 | ja | – |
   | 2 | Linksweg | 0 | 1 | nein | Links |
   | 3 | Rechtsweg | 2 | 1 | nein | Rechts |
   | 4 | Ende | 1 | 2 | nein | Fertig |

4. Die vorhandene Bedingung `S5.I0` im Raster anklicken, unter **Transitionsdetails** die **Eingangsbedingung** auf `Wahl` ändern und **Transition übernehmen** wählen. Die übrigen Transitionen in Tabellenreihenfolge vom **↗** am Quellschritt auf den Zielschritt ziehen. Ohne Ziehen: **↗** oder in den Schrittdetails **Transition hinzufügen** anklicken, unter **Ziel von …** den Zielschritt wählen und **Transition verbinden** wählen. Dann die jeweilige **Eingangsbedingung** und **Eingang negieren (NICHT)** nach Tabelle setzen und Änderungen mit **Transition übernehmen** bestätigen. Die zweite ausgehende Transition übernimmt zunächst den Operanden der ersten mit umgekehrter Negation; die Einstellungen trotzdem kontrollieren.

   | Von | Nach | Eingangsbedingung | Negiert |
   | ---: | ---: | --- | --- |
   | 1 | 2 | Wahl | nein |
   | 1 | 3 | Wahl | ja |
   | 2 | 4 | Weiter | nein |
   | 3 | 4 | Weiter | nein |
   | 4 | 1 | Reset | nein |

5. Ein doppelter Rand kennzeichnet den Initialschritt, `¬` eine negierte Bedingung. Die Pfeile zeigen zum Ziel; gekreuzte Linien mit Lücke sind nicht verbunden. Über **Schritt oder Transition wählen → Im Raster zeigen** lässt sich ein Element auch ohne Anklicken seiner Karte oder Bedingung finden. Offene Eingaben mit **Schritt übernehmen**, **Transition übernehmen** oder **Eingabe verwerfen** abschließen; bis dahin sind Prüfen, Speichern, Export und RUN-Start gesperrt. STOP bleibt möglich. **SFC prüfen**, dann in STOP **Projekt speichern**.

## Signalfolge: beide Zweige, Warten, Reset und STOP

Nach jeder Einstellung auf das stabile Bild warten. Beobachtet werden die **Sollausgänge** von Station 5, keine physischen Rückmeldungen. Alle drei Eingänge lassen sich auch in STOP vorwählen.

| Bedienung | Wahl (`I0`) | Weiter (`I1`) | Reset (`I2`) | Stabiles Bild bei RUN beziehungsweise nach STOP |
| --- | ---: | ---: | ---: | --- |
| In STOP vorwählen, dann RUN | 1 | 0 | 0 | `Linksweg` wartet; nur `Q0` ist an. |
| Wahl aus, Weiter bleibt aus | 0 | 0 | 0 | `Linksweg` wartet weiter; Wahl schaltet einen laufenden Zweig nicht um. |
| Weiter ein | 0 | 1 | 0 | `Ende` wartet; nur `Q2` ist an. |
| Erst Weiter aus, dann Reset ein | 0 | 0 | 1 | Über `Start` in den `Rechtsweg`; nur `Q1` ist an. |
| Reset aus, Wahl ein, Weiter bleibt aus | 1 | 0 | 0 | `Rechtsweg` wartet weiter; nur `Q1` ist an. |
| Weiter ein | 1 | 1 | 0 | Wieder `Ende`; nur `Q2` ist an. |
| STOP bei unveränderten Eingängen | 1 | 1 | 0 | Alle Sollausgänge sofort 0; `Start` ist bereit, keine Schrittaktion aktiv. |

`Reset` ist ausschließlich die Transition von `Ende` zurück zu `Start`, kein globaler Reset. Im Übergangsscan selbst wirkt noch die Aktion von `Ende`. `Start` wertet im nächsten Scan `Wahl` erneut aus; ein stabiler Aufenthalt in `Start` ist in diesem Beispiel nicht zu erwarten. **STOP** setzt dagegen die gesamte Kette aus jedem Schritt zurück. Für eine getrennte Startprobe des rechten Pfads: in STOP `Wahl = Weiter = Reset = 0` einstellen und RUN wählen. Bei STOP bleiben die simulierten Eingänge gesetzt. Es gibt keinen automatischen Wiederanlauf; ein expliziter RUN beginnt am Initialschritt. Ein erneuter RUN-Befehl bei bereits laufender Runtime setzt die Kette nicht zurück.

**Scan-genau bei bereits gesetztem Weiter:** In STOP `Weiter = 1`, `Reset = 0` und eine Wahl vorgeben. Für beide Varianten ist dies die erwartete Folge ab RUN; die Browserabfrage kann die einzelnen Übergangsscans überspringen.

| Scan | `executed` | `active` bei Wahl 1 / Wahl 0 | Gesetzter Ausgang bei Wahl 1 / Wahl 0 |
| ---: | --- | --- | --- |
| 1 | `1 Start` | `2 Linksweg` / `3 Rechtsweg` | keiner / keiner |
| 2 | `2 Linksweg` / `3 Rechtsweg` | `4 Ende` / `4 Ende` | `Q0` / `Q1` |
| 3 | `4 Ende` | `4 Ende` / `4 Ende` | `Q2` / `Q2` |

**Wiederanlauf mit derselben Runtime prüfen:** Im Projektordner
`python3 -B -m unittest -v tests.projects.test_graph_restart` ausführen.
Der [Offline-Test](../tests/projects/test_graph_restart.py) vergleicht die
Originalbeispiele für KOP, FUP und SFC mit jeweils eigenem ST und einer
festen Solltabelle. Nach dem [Rust-Bau](RUST.md#bauen-und-prüfen) läuft
auch die zweite Variante mit bestätigter nativer Bindung.
Bei SFC ergibt dreimal IW 3 die Sollwörter 0, 1, 4. Erneutes RUN und ein
Scan mit IW 3 halten 4. STOP löscht QW sofort. Ein STOP-Scan mit IW 6
ändert nur das Eingangsbild. Nach RUN folgt für IW 6, 6, 6, 5, 4 die
Ausgabe 0, 2, 4, 0, 1. Keine erneute Projektübernahme, keine Busausgabe.

## Kanaldatei im Browser erstellen

1. **ET 200L · Mischprofil → Beispiel laden** wählen und den Ersatz des
   Mischprofilentwurfs bestätigen. Prüfen: Master 0, S5 und S6 mit je
   16 DI/16 DO, S7 mit 32 DI. Das direkte ST und die Prüfbytes dort sind
   **nicht** das Programm oder die Eingänge der Schrittkette.
2. **ST-, KOP-, FUP- und SFC-Symbole auf Mischprofilkanäle legen → SFC V5
   öffnen** wählen. [schrittkette.json](../examples/schrittkette.json) laden,
   Plan und Projektprüfsumme prüfen, dann bestätigen. Der bestätigte Wechsel
   leert die bisherige Zuordnung. Der Projekteditor und eine laufende
   Simulation bleiben unverändert.
3. Pro Zeile erst das Symbol wählen, dann die Zielstation und das freie Bit
   anklicken. Beispiel: **Wahl · S5.I0 → S7 → I31**. Der Hinweis nennt beide
   möglichen Übergänge mit Pegel. Auch bei mehreren Verwendungen genügt
   **eine** Zuordnung pro Symbol.

   | Symbol | Simulator | Ziel | Verwendung |
   | --- | --- | --- | --- |
   | Wahl | S5.I0 | S7.I31 | 1 → 2 bei 1, 1 → 3 bei 0 |
   | Weiter | S5.I1 | S5.I0 | 2 → 4 und 3 → 4 bei 1 |
   | Reset | S5.I2 | S7.I16 | 4 → 1 bei 1 |
   | Links | S5.Q0 | S6.Q15 | Aktion in Schritt 2 |
   | Rechts | S5.Q1 | S6.Q0 | Aktion in Schritt 3 |
   | Fertig | S5.Q2 | S5.Q3 | Aktion in Schritt 4 |

4. Belegte Bits sind gesperrt. Zum Ändern **Lösen** wählen. Offene Signale
   bleiben sichtbar; **Kanalentwurf herunterladen** sichert auch eine
   Teilbelegung. Erst bei vollständiger Zuordnung **Kanaldatei herunterladen**
   wählen und die gespeicherte Datei prüfen. Alternativ über **Kanaldatei
   öffnen** die [Beispieldatei](../examples/schrittkette.kanaele.json) übernehmen.
   Zum Wiederöffnen dieselben Projektbytes und denselben geordneten Plan
   verwenden. Gegenprobe: S5 und S6 in der Kanaldatei vertauschen. Die Datei
   muss abgewiesen werden, ohne die bisherige Belegung zu ersetzen.
5. Die angezeigte Befehlsvorlage verwendet zwei vollständige Nullbilder.
   Beide Dateipfade anpassen. Im Beispiel folgt auf 1 → 3 der Schritt
   3 → 3 mit S6 Soll-QW 1, **obwohl alle Eingänge 0 sind**. Für beide Zweige
   die [sieben Bilder](#sfc-mit-mischprofilkanälen-erproben) mit dem Pfad zur
   eigenen Kanaldatei verwenden. Das ist keine Prüfung aller möglichen Folgen.

Nur vollständige V5-Ketten mit gültigen Übergängen sind hier zulässig.
Auch direkt adressierte Signale benötigen einen Alias im Projekt. Die
12-Eingangsgrenze des KOP/FUP-Maskenvergleichs gilt nicht. SFC bietet weder
eine V2-Servervorschau noch ST-Ziel, Grafikpaket oder Übertragung an.
Bei abgelehnter Grafikauswahl bleiben abgeschlossene Vergleiche des
unveränderten Projekts erhalten; laufende Prüfungen werden verworfen.

Offline-UI-Test: `node --test --test-name-pattern='SFC-Kanaldatei:' tests/web/engineering-ui.test.cjs`.

## SFC mit Mischprofilkanälen erproben

Die Offline-Probe liest das **unveränderte V5-Projekt** und eine separate
[Kanaldatei](../examples/schrittkette.kanaele.json). Sie startet für die ganze Folge
einen eigenen Simulatorkern. Weder der offene Editor noch ein laufender
Simulator werden benutzt. Keine Übertragung, keine ST-Ableitung, kein Buszugriff.

**Gemeinsame Revision:** Mit [`project_versions.py --sfc-paar`](PROJEKTVERSIONEN.md#sfc-und-kanaldatei-gemeinsam-sichern)
beide Originaldateien zusammen sichern und in einen neuen Ordner
zurückholen. Für die Probe anschließend beide Pfade aus demselben
wiederhergestellten Ordner verwenden. Ein Schrittstand oder eine frühere
Signalfolge wird nicht wieder aufgenommen.

Im Projektverzeichnis ausführen:

```sh
python3 -B sfc_profile.py examples/schrittkette.json examples/schrittkette.kanaele.json \
  --bild S5:0000 S6:0000 S7:00000080 \
  --bild S5:0000 S6:0000 S7:00000000 \
  --bild S5:0100 S6:0000 S7:00000000 \
  --bild S5:0000 S6:0000 S7:00000100 \
  --bild S5:0000 S6:0000 S7:00000000 \
  --bild S5:0100 S6:0000 S7:00000000 \
  --bild S5:0000 S6:0000 S7:00000000
```

Jedes `--bild` ist **genau ein Scan**. Empfangsreihenfolge, niedrigstes Byte
zuerst: `00000080` setzt S7.I31 (`Wahl`), `0100` setzt S5.I0 (`Weiter`),
`00000100` setzt S7.I16 (`Reset`). Auch S6 braucht beide Eingangsbytes.
Die Aktion gehört zum ausgeführten Schritt links vom Pfeil. Die rechte Seite
nennt den Schritt für das **nächste** Bild.

| Bild | Schritt → Folge | S5 Soll-QW | S6 Soll-QW | Bedeutung |
| ---: | :--- | ---: | ---: | --- |
| 1 | 1 → 2 | 0 | 0 | Links wählen, noch keine Aktion |
| 2 | 2 → 2 | 0 | 32768 | Links halten (S6.Q15) |
| 3 | 2 → 4 | 0 | 32768 | Weiter, noch Links |
| 4 | 4 → 1 | 8 | 0 | Fertig (S5.Q3), Reset wirkt ab Bild 5 |
| 5 | 1 → 3 | 0 | 0 | Rechts wählen |
| 6 | 3 → 4 | 0 | 1 | Rechts (S6.Q0), Weiter |
| 7 | 4 → 4 | 8 | 0 | Fertig halten |

S7 hat **keine Ausgänge**, also auch kein Soll-QW 0. Die Schlusszeile meldet
STOP mit Schritt 1 und zurückgesetzten Rechenwerten. Ein neuer Aufruf startet
wieder im Initialschritt. Keine vorangestellte Nullrunde, kein Weiterschalten
mehrerer Schritte im selben Bild, keine Zeitmessung: Die Bildnummer gibt nur
die Reihenfolge vor. Der Bericht bestätigt weder Verdrahtung noch eine reale
Ausgangsstellung.

**Warum auch ein unveränderter Schritt einen Scan braucht:** Drei Bilder
mit `S5:0000 S6:0000 S7:00000080` ergeben `1 → 2`, `2 → 2`, `2 → 2`.
Die letzten beiden Ergebnisse sind gleich. Deshalb prüft die Probe bei
jedem Bild auch die Zahl der übernommenen RUN-Scans, den übergebenen
Zeitwert (manuell: Index ab 0) und das gehaltene E/A-Abbild. Beim STOP
müssen die Anzahl und das letzte **logische** Eingangswort je Station
erhalten bleiben, hier S5.IW = 1. Ein zusätzlicher STOP-Takt ist in der
privaten Probe unzulässig; im normalen Simulator bleibt er erlaubt.

Für eigene Proben die Kanaldatei separat anlegen: `sentinel-profile-map` V1
mit SHA-256 der **genauen Projektbytes**, Master, geordneter Stationsliste und
`links` wie im Beispiel. Je Datei höchstens 64 KiB. Jedes verwendete Signal
braucht ein Symbol und eine eindeutige Bindung, auch direkt adressierte
Operanden. Symbolschreibweise in der Kanaldatei exakt übernehmen. Andere
Symbole dürfen im Projekt stehen, nicht als unbenutzte Bindungen. Die
Kanaldatei enthält den Zielplan; beide Dateiprüfsummen und die Zuordnungen
mit dem beabsichtigten Stand vergleichen. Kein Herkunftsnachweis.

1 bis 256 vollständige Bilder; pro Bild jede der 1 bis 32 Stationen genau
einmal. Ident 23: zwei Eingangsbytes und 16 berechenbare Q-Bits. Ident 21:
vier Eingangsbytes, keine Q-Bits. Nicht zugeordnete Eingänge bleiben im
angezeigten IW erhalten, erreichen aber nicht die Kette. Unbelegte Q-Bits
bleiben null. Fehlerprobe: Im letzten Bild `S7:0000` statt `S7:00000000`
angeben. Die gesamte Folge wird vor RUN abgewiesen. Bei Scanfehler oder
Abbruch wird STOP angefordert; es gibt keinen automatischen Wiederanlauf.
Nur den vollständigen Bericht **mit Exit 0** verwenden. Bei Fehler (1),
falschem Aufruf (2) oder unterbrochener Ausgabe alle Teilzeilen verwerfen.

Optional `--rust-scan` mit [lokal gebauter Rust-Bibliothek](RUST.md#sfc-kanalprobe)
ergänzen. Es wird eine geprüfte Schritttabelle verlangt, kein Ersatzlauf.
Prüfungen: `python3 -B -m unittest tests.projects.test_sfc_profile` (native Fälle benötigen
die Bibliothek). Die Probe prüft nur die eingegebene Folge, nicht alle
möglichen Zustandsfolgen. Sie erstellt kein installierbares Mischprofil.

## Einzelbilder am Speicheradapter

`sfc_profile.SfcCycle` ist für eine **schrittweise gelieferte** Eingangsfolge
gedacht. Der Aufrufer kennt die geplante Bildzahl, aber noch nicht die
nächsten Eingangswerte. Ein einzelner privater V5-Kern behält seinen Schritt
zwischen den Aufrufen. Zwei getrennte Aufrufe von `probe(..., [bild])`
würden dagegen beide im Initialschritt beginnen.

Beispiel mit künstlichen Bytes, im Projektverzeichnis ohne laufenden
Simulator, Adapter oder Netzwerk:

```sh
python3 -B - <<'PY'
from pathlib import Path
from sfc_profile import SfcCycle

cycle = SfcCycle(
    Path("examples/schrittkette.json").read_bytes(),
    Path("examples/schrittkette.kanaele.json").read_bytes(),
    master=0, stations=[{"address": 5, "ident": 23}, {"address": 6, "ident": 23},
                        {"address": 7, "ident": 21}], rounds=2)

with cycle:
    cycle.feed({5: bytes(2), 6: bytes(2), 7: bytes.fromhex("00000080")},
               number=1, now_ns=0)
    cycle.feed({5: bytes(2), 6: bytes(2), 7: bytes(4)},
               number=2, now_ns=40_000_000)

for row in cycle.result():
    print(row.executed, row.following, row.stations[1][2])
PY
```

Erwartet: `1 2 0`, dann `2 2 32768` (ausgeführter Schritt, Folgeschritt,
berechnetes S6.QW). Das erste Bild wählt den Linksweg, das zweite hält
ihn, obwohl S7.I31 schon wieder 0 ist. Der Wert 32768 ist **kein
Ausgangsbefehl**. Der Adapter öffnet keinen Anschluss, sendet auch keine
Nulltelegramme und benötigt selbst keinen Dienst.

- Den Eingangsplan ausdrücklich mitgeben. Master, Stationsadressen, Reihenfolge
  und Identnummern müssen genau zur Kanaldatei passen. Die Bildschlüssel
  dürfen in beliebiger Reihenfolge stehen. Pro Station unveränderliche
  Eingangsbytes in Empfangsreihenfolge, keine fehlenden oder zusätzlichen Stationen.
- Nur einen synchronen Aufrufer verwenden. Die Rundennummern beginnen bei 1
  und gehen lückenlos bis `rounds` (1–256). `now_ns` ist die Startzeit
  des Bildes in ns als ganze Zahl von 0 bis 2⁶⁴−1. Gleiche Zeiten sind
  möglich, Rücksprünge nicht. Startabstand unter 300 ms, vom ersten bis zum
  letzten Start unter 10 s. Diese Grenzen betreffen nur die **mitgegebenen**
  Zeiten. Es gibt keine eigene Uhr und keine Überwachung eines blockierten
  Aufrufers. Bei ausbleibenden Daten muss der Lieferant selbst abbrechen.
- Das erste gültige Bild startet die private Berechnung. `feed` führt genau
  einen Scan aus und gibt nur `None` zurück. Das letzte Bild löst sofort STOP
  aus. Erst nach regulärem Verlassen des `with`-Blocks gibt `result()` die
  unveränderliche Folge zurück. Den erfolgreichen Abschluss des Bildlieferanten
  daher noch **im** Block prüfen und Fehler nicht verschlucken.
- Bei unvollständiger Folge, ungültigem Bild, Scanfehler oder einer Ausnahme
  im Block gibt es kein Teilergebnis. `cycle.stop()` verwirft die Folge
  ausdrücklich, auch zwischen Bildern. Kein erneutes Starten derselben Instanz.
  Fehlerprobe: die zweite Nummer von 2 auf 3 ändern. Erwartet: `ValueError`
  statt Ausgabe. Auch eine nachträgliche Korrektur startet den Adapter nicht neu.
- Optional beim Aufbau `rust_backend=RustScan()` aus
  `sentinel.native.rust_scan` mit [lokal gebauter Bibliothek](RUST.md#zyklische-sfc-einzelbilder)
  übergeben. Dann ist eine gebundene Rust-Schritttabelle Pflicht.

`python3 -B -m unittest tests.projects.test_sfc_cycle` prüft auch einen
synthetischen Mischprofil-Speicherbus. Im [begrenzten Nullversuch](PROFIBUS.md#sfc-nebenrechnung-im-nullversuch)
kann `dp_shadow.py --sfc-probe PROJEKT KANALDATEI` den Adapter ausdrücklich
mit bestätigten Eingangsbytes versorgen. In zwei synthetischen Rechenrunden
wählt die Kette den Linksweg und hält ihn: `1 → 2`, `2 → 2`. Das in der
zweiten Runde berechnete Wort 32768 erreicht den Treiber nicht. Der Dienst
sendet in diesem Beispiel mit und ohne Zusatz dieselben 18 Nulltelegramme.
Die Abschaltung und die Scanzeiten einer realen Anlage sind nicht geprüft.

## Historische Eingänge mit einer Schrittkette erproben

**Wie hätte die Kette auf dieselbe Eingangsfolge reagiert?** Dafür eine
Kopie der Rechenrunden eines **abgeschlossenen** Mischprofilversuchs mit
V2-Rundenprüfsumme verwenden. Die Kette startet neu im Initialschritt. Sie
ersetzt weder das damalige ST-Programm noch dessen Nachrechnung.

Synthetisches Beispiel ohne Buszugriff:

```sh
python3 -B sfc_profile.py examples/schrittkette.json examples/schrittkette.kanaele.json \
  --verlauf examples/mischprofil.shadow.json examples/schrittkette.verlauf-v2.txt
```

1. **Historischer ST-Verlauf:** Prüfsumme, exakte Originaldatei, Plan mit ST,
   alle Runden und alle Rechenwörter prüfen. Erwartet: Lauf
   `0000000000000004`, **7 Rechenrunden · 14 Ausgangswörter · 0 abweichend**,
   anschließend STOP. Schon anders formatierte Profilbytes verhindern die
   Übergabe, auch wenn sie in der [einfachen ST-Nachrechnung](PROFIBUS.md#signalverlauf-im-mischprofil)
   noch vergleichbar sind.
2. **Getrennte SFC-Probe:** Master, Stationstypen, Adressen und Reihenfolge
   der Kanaldatei müssen zum historischen Plan passen. Pro Zeile genau ein
   Scan mit den vollständigen Eingängen zum angegebenen relativen Start.
   Die Zeiten werden an den Kern übergeben, nicht in Echtzeit abgewartet.
   Keine zusätzliche Nullrunde, kein Auffüllen oder Interpolieren.
3. **Ergebnisse lesen:** `SFC #` zeigt den ausgeführten und den folgenden
   Schritt sowie neue Rechenwerte. Die sieben Schritte entsprechen der
   [manuellen Probe](#sfc-mit-mischprofilkanälen-erproben). In Runde 1
   berechnete das ST-Beispiel S5.QW **32768** und S6.QW **1**. Die Kette
   dagegen wählt bei S7.I31 den Linksweg, berechnet aber noch **0 und 0**.
   Erst in Runde 2 bei +40,000001 ms wird S6.QW **32768**. Der Reset in
   Runde 4 gilt ab Runde 5. In Runde 6 liegen Wahl, Weiter und Reset
   zugleich an; nur der Übergang 3 → 4 wird ausgeführt. Abschließend muss
   die Kette in STOP mit Schritt 1 und Nullausgängen stehen.

Beide Phasen prüfen die Übernahme für jede Runde einzeln, auch bei
gleichen Startzeiten und unveränderten Werten. Beim ST-Kern zählt das
vollständige Stationsbild, bei SFC das über die Kanaldatei zugeordnete
logische Bild. Jeder Kern muss beim STOP das letzte Eingangsbild halten
und alle Ausgangswörter zurücksetzen. Ein fehlender oder zusätzlicher
Scan, eine falsche Übernahmezeit oder ein nicht bestätigter STOP bricht
die Probe mit Exit 1 vor der Berichtsausgabe und dem Diagrammexport ab.

Für eigene Daten nur die exakten Profilbytes und die Zeilen von `#1` bis
einschließlich `SENTINEL-MISCHLAUF 2 …` verwenden. **Vorher** erfolgreichen
Abschlussbericht, Adapterschluss, Sperrfreigabe und Exit 0 des ursprünglichen
Versuchs separat prüfen. Die Kopie allein beweist weder Abschluss noch Herkunft.
Sie bestätigt keine damalige SFC-Ausführung, tatsächlichen Busbefehle oder
physischen Rückmeldungen. Betriebsdaten außerhalb des Repositorys halten.

Je Datei höchstens 64 KiB, reguläre lokale Dateien ohne Symlink am Ende,
1–3 Stationen, 1–256 Runden. Genau einmal `--verlauf`, nicht zusammen mit
`--bild`. Optional `--rust-scan` nur für die SFC-Tabelle. Fehlerprobe:
`examples/mischprofil.verlauf.txt` statt der V2-Datei wählen. Erwartet:
Exit 1, keine SFC-Probe. Auch eine ST-Abweichung blockiert hier die gesamte
Probe mit Exit 1. Für die isolierte Abweichungssuche `profile_replay.py`
verwenden. Bei Syntaxfehler Exit 2. Nur vollständige Ausgabe mit Exit 0
verwenden, Teilberichte verwerfen.

Offline-Tests: `python3 -B -m unittest tests.projects.test_sfc_replay tests.projects.test_sfc_profile tests.projects.test_profile_replay tests.monitoring.test_round_checksum`.

## SFC mit einem revisionsgebundenen Verlauf prüfen

Enthält die Kopie vor der letzten Laufzeile eine Zeile
`SENTINEL-REVISIONSLAUF 1 …`, den **vollständigen** Verlauf mit
`--revision` prüfen. Dieser Modus verbindet zwei getrennte Projekte:

- **Paket des damaligen Versuchs:** die unveränderte Originalrevision
  `0001.sentinel-rev` bis `0256.sentinel-rev` (höchstens 512 KiB) und ihr
  **vorher unabhängig festgehaltener** SHA-256-Sollwert. `V2`, `KOP` oder
  `FUP` bezeichnet die Sprache dieses Pakets, nicht die SFC und nicht die
  Version der Laufzeile. Der Sollwert gilt für alle Bytes der Archivdatei.
  Keinen Wert aus dem zu prüfenden Bericht oder einer nachträglich
  vorgelegten Kopie übernehmen.
- **Neu auszuwertende Schrittkette:** ein V5-Projekt und seine eigene
  Kanaldatei mit genau demselben Master und denselben Stationen, Typen und
  Reihenfolge wie im Paket. Es ist keine ST-Übersetzung der Schrittkette nötig.

Nur nach [bestätigtem Abschluss des Versuchs](PROFIBUS.md#dienstlauf-an-eine-paketrevision-binden)
einschließlich Sperrfreigabe und Exit 0 die Zeilen ab `#1 +` bis einschließlich
`SENTINEL-MISCHLAUF 2 …` privat sichern. Keine vorläufigen `SFC #`-Zeilen
mitkopieren. Die Verlaufsdatei darf höchstens 64 KiB groß sein. UTF-8,
LF oder CRLF, letzter Zeilenumbruch optional.

Aufruf aus dem Projektordner, hier für eine KOP-Revision. Die Dateipfade
anpassen und `SHA256` durch die 64 kleinen Hexzeichen des Sollwerts ersetzen:

```sh
python3 -B sfc_profile.py schrittkette.json schrittkette.kanaele.json \
  --revision KOP SHA256 0001.sentinel-rev verlauf.txt
```

1. **Historischer ST-Verlauf:** Die Prüfung vergleicht Archiv, Quellprojekt,
   Kanaldatei, Ziel-ST und beide Belegzeilen. Sie rechnet alle Ausgangswörter
   des Ziel-ST nach, nicht den KOP- oder FUP-Stromfluss. Bei einer Abweichung
   oder fehlendem ST-STOP startet keine SFC-Probe.
2. **Getrennte SFC-Probe:** Erst jetzt erhält die Schrittkette die bestätigten
   Eingangsbytes und relativen Startzeiten. Nur bei bestätigtem SFC-STOP
   erscheinen beide Ergebnisse. Die SHA-256-Werte im ersten Teil gehören zum
   Paket und Verlauf, die im zweiten Teil zum neuen SFC-Paar.
   Optional verlangt `--rust-scan` die Rust-Tabelle für diese zweite Phase.
3. **Ergebnis:** Vollständiger Bericht und Exit 0 erforderlich. Fehlerprobe:
   eine Hexziffer im Sollwert ändern. Erwartet: Exit 1, keine Ergebnisausgabe.
   Weder der Beleg noch die Nachrechnung bestätigen eine damalige
   SFC-Ausführung, die Herkunft der Daten oder physische Ausgänge.

`--revision` ist nicht mit `--bild`, `--verlauf` oder `--diagramm` kombinierbar
(Exit 2). Das bisherige Diagrammformat enthält keine Revisionsbindung.
**Keine Belegzeile entfernen und nicht auf den alten Aufruf ausweichen.**
Der gewöhnlichen Rundenprüfsumme ist nicht anzusehen, ob ursprünglich
zusätzlich ein Revisionsbeleg vorhanden war.

Reproduzierbare Probe nur am Speicherbus:
`python3 -B -m unittest tests.projects.test_sfc_revision`. Die Tests erzeugen
das jeweilige Paket und eine passende Schrittkette im temporären Ordner.
Bei zwei Runden: vier ST-Ausgangswörter ohne Abweichung, Schritt 1 → 2
bei +0 ms, 2 → 2 bei +45 ms, S2 Soll-QW 0 → 32768, danach STOP auf Schritt 1.
Die Nachrechnung fordert keine weiteren Telegramme an.

## Zeitdiagramm der SFC-Probe

Die Frage „Was hätte die Kette mit denselben Eingängen berechnet?“ lässt
sich rundenweise untersuchen. Die **ST-Berichtswerte** bleiben dabei von
den **neuen SFC-Sollwerten** getrennt. Es handelt sich nicht um zwei
Messungen an der Anlage.

### Datei erzeugen

Es gelten alle Voraussetzungen der [historischen Probe](#historische-eingänge-mit-einer-schrittkette-erproben),
insbesondere der separat bestätigte Abschluss des ursprünglichen Versuchs.
Das folgende Beispiel nutzt ausschließlich synthetische Daten. In einem
lokalen Linux-Dateisystem mit `O_TMPFILE`, Hardlinks und procfs ausführen:

```sh
ziel=$(mktemp -d) &&
python3 -B sfc_profile.py examples/schrittkette.json examples/schrittkette.kanaele.json \
  --verlauf examples/mischprofil.shadow.json examples/schrittkette.verlauf-v2.txt \
  --diagramm "$ziel" &&
printf 'Datei: %s/schrittkette.sfcprobe\n' "$ziel"
```

`--diagramm ORDNER` ist freiwillig, nur einmal und nur mit `--verlauf`.
Die Datei enthält **den vollständigen ST-Originaltext und Prozessdaten**.
Einen eigenen privaten Ordner (0700) außerhalb des Repositorys verwenden.
Die Datei (0600) wird erst nach beiden STOP-Prüfungen und vollständiger
Berichtsausgabe neu angelegt, nie ersetzt. Bei einem Exportfehler kann
der Bericht also bereits sichtbar sein, bei später Störung auch die Datei.
Nur nach Exit 0 und mit der letzten Bestätigung
**Diagramm gespeichert** verwenden. Bei Fehler das Ziel prüfen, nicht
automatisch wiederholen. Optionales `--rust-scan` ändert das Format nicht.

### Im Engineering anzeigen

1. **ET 200L · Mischprofil → Beispiel laden**. In der Kanalzuordnung
   **SFC V5 öffnen** → `examples/schrittkette.json`, dann **Kanaldatei
   öffnen** → `examples/schrittkette.kanaele.json`. Genau dieselben
   Dateibytes wie am Terminal verwenden, einschließlich Leerzeichen.
2. Unter **Zeitdiagramm · SFC-Probe mit historischen Eingängen** die
   `schrittkette.sfcprobe` öffnen. Die **64 Hexzeichen aus der letzten
   Speicherbestätigung** eingeben, nicht die Projekt-, Kanal- oder
   Verlaufsprüfsumme. **Prüfen und lokal anzeigen** wählen. Das benötigt
   WebCrypto. Die Dateien werden nicht hochgeladen.
3. **Wahl · S7.I31**, **Links · S6.Q15**, Schrittspur **#2 Linksweg** und
   Runde **#2** wählen. Bei **+40,000001 ms** steht der Eingang auf 0.
   Schritt 2 wird ausgeführt und bleibt aktiv. Für denselben Zielkanal
   zeigt der ST-Bericht **0**, die SFC-Probe **1**. Die Schrittspur zeigt
   jeweils die Ausführung des gewählten Schritts, nicht den Folgeschritt.
4. **Zum nächsten Schrittwechsel** springt zur nächsten Runde mit Übergang,
   am Ende zurück zur ersten solchen Runde. Nach #3 folgt #4 mit Reset
   **Ende → Start**. Unter **ST-Original und Schrittfolge** stehen der
   damals geprüfte ST-Text und jede Zeile der neuen Schrittfolge.
   Auch bei gleichen Startzeiten bleiben die Runden einzeln auswählbar.
5. Fehlerprobe: Eine Hexziffer ändern. Die alte Ansicht verschwindet;
   erneutes Prüfen scheitert. **Diagramm leeren** verwirft nur die
   Browserauswahl. Der Editorstand und die Dateien bleiben unverändert.

Der Browser prüft die Dateisumme, Projekt- und Kanalbindung, Stationsplan,
eingebettetes ST-Original, V2-Laufzeile samt Rundenprüfsumme und die
Konsistenz der gelieferten Schritt-, Übergangs- und Aktionsdaten. Weder
ST noch Kette laufen im Browser erneut. Die ungeschützten Prüfsummen
belegen keine Herkunft oder Ausführung. Zwischen den Stichproben sind
keine Pegel bekannt. Keine Aussage über gesendete oder physische Werte.

Dateiformat: UTF-8-JSON `sentinel-sfc-probe` V1 bis 512 KiB. `profile`
und `history` enthalten die exakten UTF-8-Texte, `project_sha256` und
`mapping_sha256` binden die beiden externen Dateien. `rows` enthält pro
Runde `[ausgeführte ID, folgende ID, [neue Q-Wörter in Planreihenfolge]]`,
`null` für Stationen ohne Q. Zeit und IW kommen nur aus dem eingebetteten
Verlauf. Das ist kein installierbares Projekt oder ST-Ziel.

Offline-Tests: `python3 -B -m unittest tests.projects.test_sfc_replay.Diagram tests.services.test_engineering`
und `node --test --test-name-pattern='SFC-Diagramm:' tests/web/engineering-ui.test.cjs`.

## Scan, Laufzustand und Fristen

- Ein RUN-Scan nimmt ein vollständiges Eingangsabbild. Er beginnt mit einem genullten Ausgangsabbild, wertet die Aktion des Schritts zu Scanbeginn aus und schaltet danach höchstens eine Transition. Erst beim erfolgreichen Commit nach Zeit- und STOP-Generationsprüfung werden E/A und Folgeschritt gemeinsam übernommen. Ein Schritt ohne Nachfolger bleibt aktiv. Bei einem Scanfehler wird das neue Abbild verworfen, die bisherigen Eingänge bleiben erhalten, alle Sollausgänge gehen sofort auf 0 und die Kette geht in STOP zum Initialschritt zurück. Die Meldung `scan_error` bleibt bis zu explizitem RUN oder erfolgreichem Projektersatz erhalten.
- `active` ist die ID für den **Folgezyklus**, `executed` die ID des Schritts, dessen Aktion im letzten erfolgreichen RUN-Scan ausgewertet wurde (auch bei `action: null`). Direkt nach einer Transition können die IDs verschieden sein. In STOP und vor dem ersten RUN-Scan gilt `active = Initial-ID`, `executed = null`. Bei bestätigtem fehlerfreiem STOP zeigt der Editor **Bereit**, nicht **Ausgewertet**.
- Die SFC-Markierungen stammen nur aus einem erfolgreichen `GET /api/state` für den unveränderten, passenden Entwurf und gespeicherten Stand. Der SFC-Status muss sowohl strukturell als auch mit dem simulierten Sollausgangsabbild konsistent sein. In STOP, bei `executed: null` oder bei `action: null` am ausgewerteten Schritt müssen alle Ausgangswörter 0 sein. Andernfalls darf über alle Stationswörter hinweg genau das eine zur Aktion von `executed` passende Bit gesetzt sein: Die direkte Q-Adresse bzw. der zu einer Q-Adresse aufgelöste Alias bestimmt Station und Bit. Eingangspegel sind kein Kriterium; sie können sich seit dem Scan geändert haben. Hat `executed` zwei komplementäre ausgehende Transitionen, muss eine davon genommen worden sein: `active === executed` ist dann ungültig und wird nicht markiert.
- **RUN · Scan #…** benennt den übernommenen Scan, nicht die Schritt-ID. Bei gehaltenem `Wahl` und `Weiter` zeigt der zweite Scan des Beispiels **Linksweg** als ausgewertet und **Ende** für den Folgezyklus. Der Browser fragt etwa alle 750 ms ab und kann dabei ganze Schritte überspringen. Nur bei direkt aufeinanderfolgenden Scannummern muss der zuletzt angezeigte Folgeschritt im nächsten Scan ausgewertet worden sein. Das ist keine lückenlose Ablaufaufzeichnung.
- Die Anzeigefrist beträgt 1.500 ms **abzüglich Scan-Alter und gesamter GET-Dauer**. Beispiel: Ein Scan mit 1.400 ms Alter ist nach 99 ms Abfragezeit noch höchstens 1 ms gültig. Ein erneuter Abruf derselben Nummer verlängert die Frist nicht. Eine ältere Nummer oder widersprüchliche Schritte derselben Nummer ergeben keine Markierung. Bei STOP und vor dem ersten RUN-Scan zählt nur die Zeit seit Abfragestart. Vor dem ersten Scan steht dort **noch kein Schritt**, ohne Scannummer. Die Frist wird per Timer und beim Neuzeichnen geprüft. Browser können Timer verzögern.
- Bei versteckter Seite, Entwurfsänderung, offenen Eingaben, Import, Schreibvorgang, Verbindungsverlust oder Scanfehler entfallen die Schrittmarkierungen. Das `offline`-Ereignis von `window` entwertet die Anzeige und noch laufende GET-Bestätigungen sofort; deren verspätete Antworten dürfen sie nicht wiederherstellen. Der Editor meldet **Kein bestätigter aktueller SFC-Laufzustand.** Erst ein neuer, erfolgreicher und passender Simulator-GET kann wieder markieren. Der lokale Simulator braucht dafür kein Internet; es gibt keine externe Netzprüfung und keinen automatischen Moduswechsel.
- Die 5 s Browser-Timeout für Simulatoranfragen sind von der Anzeigefrist unabhängig. Ein Timeout bestätigt weder RUN noch STOP; STOP bleibt separat anforderbar. Wird STOP während einer ausstehenden Änderung gewählt, merkt der Browser ihn vor und sendet ihn nach Abschluss oder Timeout der vorherigen Anfrage. Kein automatischer RUN-Versuch.
- Der Simulator wartet etwa 50 ms zwischen den Hintergrunddurchläufen, ohne garantierten Takt. `cycle_ms` misst Rechenzeit, nicht Zyklusabstand. Die monotone Scanzeit darf in RUN nicht rückwärts laufen; sie ist keine Ausführungsfrist. Die Anzeigefrist begrenzt nur die Gültigkeit einer Browseranzeige, nicht den laufenden Scan.

## Entwürfe, Diagnose und Profilwechsel

**Entwurf als JSON exportieren** lädt `sentinel-projekt.json` mit der Entwurfsquelle, ohne Laufzustand, E/A-Abbilder oder Modus. Ein strukturell gültiger, semantisch unfertiger Graph bleibt als JSON importier- und exportierbar: etwa ohne Initialschritt, mit nicht erreichbaren Schritten, mit noch nicht aufgelösten Operanden-Aliasen oder mit zwei nicht komplementären Alternativzweigen. Einen unbekannten Alias kann man durch einen passenden Eintrag in der Symboltabelle oder durch Ändern des Operanden korrigieren. **Unfertiger Entwurf** listet die lokalen Hinweise; zuordenbare Hinweise springen zum betroffenen Element. **SFC prüfen** meldet solche Fehler lokal; vollständige Entwürfe werden serverseitig geprüft. Unfertige Entwürfe sind serverseitig weder speicher- noch ausführbar.

Davon zu unterscheiden sind strukturelle Fehler: Verweist `from` oder `to` auf eine nicht vorhandene Schritt-ID, wird der JSON-Import abgewiesen. Das gilt auch bei doppelten Schritt-IDs oder falschen Feldtypen. Solche Fehler werden nicht als unfertiger Entwurf übernommen.

**Fehlerprobe:** Am Zweig `Start → Rechtsweg` die Negation ausschalten und **Transition übernehmen** wählen. **SFC prüfen** meldet am Schritt `Start`, dass die zwei Bedingungen auf demselben aufgelösten Eingang einmal direkt und einmal negiert sein müssen. Der Zwischenstand lässt sich als Entwurf exportieren. Negation wieder aktivieren, übernehmen und erneut prüfen. Ein einzelner ausgehender Übergang ist zulässig und wartet, wenn seine Bedingung nicht erfüllt ist; es gibt keine implizite Zweigpriorität.

Entfernte Stationen können wie bei V4 ansonsten gültige Symbolzeilen im lokalen JSON verwaisen lassen. Die alte Zuordnung bleibt beim Export und Reimport erhalten; sie wird nicht automatisch umgebogen. Solange eine Symbolzeile auf eine fehlende Station verweist, ist das Projekt auch ohne Verwendung dieses Symbols nicht speicherbar. Station wieder hinzufügen oder Zuordnung und gegebenenfalls Operanden korrigieren. Bei einem Konflikt den eigenen Entwurf bei Bedarf exportieren und **Serverstand laden** wählen.

V1/V2 bleiben ST, V3 [KOP](KOP.md), V4 [FUP](FUP.md), V5 SFC. **Neue Schrittkette**, **Neuer Kontaktplan**, **Neuer Funktionsplan**, **Zu ST wechseln** oder ein Import ersetzen nur den Entwurf. Verlust von Entwurfslogik oder offenen Eingaben wird ausdrücklich bestätigt. **Zu ST wechseln** öffnet einen leeren ST-Entwurf; es gibt keine automatische Übersetzung. Erst **Projekt speichern** in STOP wechselt den Serverstand mitsamt Adressen, Symbolen und Logik. Grafikprojekte werden nur in STOP bearbeitet, importiert oder ersetzt; in RUN sind sie nur lesbar.

## Dateiformat und Grenzen

Die V5-Datei ist UTF-8-JSON ohne BOM, höchstens 64 KiB (65.536 Bytes) einschließlich Hülle und Symbolen; auch der Graph ist auf höchstens 64 KiB begrenzt. Export und Speicherung schreiben kompaktes JSON ohne Schluss-LF. Eingerücktes JSON ist zulässig und zählt vollständig zum Limit. Doppelte Schlüssel, auch nach Auflösen von Escapes, und zusätzliche Felder sind auf keiner Ebene zulässig. Ganzzahlen ohne Nachkomma oder Exponent schreiben (`1`, nicht `1.0` oder `1e0`).

**Importierbares Minimalbeispiel für Station 5:** Den folgenden JSON-Block unverändert als UTF-8-JSON speichern und in STOP über **JSON als Entwurf importieren** laden. Die Datei enthält beide Schritte und die Stationsadresse; zusätzliche Symbole oder Dateien sind nicht nötig. Nach Prüfen, Speichern und RUN wartet `Start` auf `S5.I0`; ab dem nächsten Scan nach der Transition setzt `Aktiv` nur `S5.Q0` und bleibt ohne Nachfolger aktiv.

```json
{"version":5,"addresses":[5],"program":"","symbols":[],"graph":{"language":"SFC","steps":[{"id":1,"name":"Start","x":1,"y":0,"initial":true,"action":null},{"id":2,"name":"Aktiv","x":1,"y":1,"initial":false,"action":"S5.Q0"}],"transitions":[{"from":1,"to":2,"operand":"S5.I0","negated":false}]}}
```

| Ebene | Exakte Felder und Grenzen |
| --- | --- |
| Projekt | `version` (Ganzzahl 5), `addresses` (konfigurierte Stationsadressen), `program` (leerer String), `symbols` (Liste, auch leer), `graph`. Symbolzeilen enthalten genau `name`, `address`, `port`, `bit`. |
| `graph` | `language` (`"SFC"`), `steps` (1–32 Schritte), `transitions` (0–64 Transitionen). |
| Schritt | `id` (eindeutige Ganzzahl 1–65.535), `name` (ASCII `[A-Za-z_][A-Za-z0-9_]{0,31}`, ohne Beachtung der Groß-/Kleinschreibung eindeutig), `x` (Spalte) und `y` (Zeile) als Ganzzahlen 0–15, pro Zelle höchstens ein Schritt; `initial` als Boolean, `action` als `null` oder einzelner Ausgang. |
| Transition | `from` und `to` (Ganzzahlen 1–65.535), `operand` (einzelner Eingang) und `negated` (Boolean, `true` invertiert). Quelle und Ziel müssen vorhandene, unterschiedliche Schritte sein. |

`initial` und `negated` akzeptieren nur `true` oder `false`, weder Zahlen noch Zeichenketten. Ein ausführbarer Graph hat genau einen Initialschritt und von dort sind alle Schritte über Kanten erreichbar. Kein doppeltes Kantenpaar, höchstens zwei ausgehende Transitionen je Schritt. Bei zwei Zweigen müssen beide denselben **aufgelösten** Eingang prüfen, einmal direkt und einmal negiert; Alias und Direktadresse dürfen gemischt werden. Konvergenzen und Schleifen über andere Schritte sind erlaubt, Selbstübergänge nicht. Rasterpositionen und Listenreihenfolge bestimmen keine Ausführungspriorität.

Operanden verwenden die KOP-Kanalsyntax: 1–64 ASCII-Zeichen, direkter Kanal wie `S5.I0` oder Alias aus der Symboltabelle, ohne Beachtung der Groß-/Kleinschreibung. Stationsnummern 0–125 (2 reserviert), Bitnummern 0–15, keine führenden Nullen. Die Station muss konfiguriert sein. Transitionen lesen nur `I`, Aktionen schreiben nur `Q`. Verschiedene Schritte dürfen denselben physischen Ausgang verwenden; außerhalb eines hierfür ausgewerteten Schritts ist der Ausgang aus. Keine Ausdrücke, parallelen Schritte, RETAIN-Werte, Timer oder anderen ST-Bausteine. Kein Live-, PROFIBUS-, DP-CLI-, Prüfstands- oder Transfervorschaupfad. ST-Bibliothek, grafischer ST-Logik-Assistent und virtuelle E/A-Zuordnung für ST sind nicht Teil dieses Profils.

## Simulator-API und STOP-Epoche

V5 verwendet dieselbe Grafikhülle und denselben Ablauf für `expected`, Prüfen, Speichern und Start wie V4; es kommen keine HTTP-API-Routen hinzu. Das API-Projekt enthält genau `addresses`, `program` (leer), `symbols` (auch `[]`) und `graph`, **ohne** `version`. `Runtime.state()` und erfolgreiche HTTP-Zustandsantworten enthalten für SFC zusätzlich `graph`, `symbols` und auf oberster Ebene `sfc: {active: ID, executed: ID | null}`; Adressen stehen in `stations`. Das Zustandsobjekt ist kein API-Projekt. `sfc` gehört weder in die Projektdatei noch in `graph`, das API-Projekt oder `expected`. V1–V4 haben kein `sfc`-Zustandsfeld.

Nur `GET /api/state` liefert nach einem erfolgreichen SFC-Scan in RUN zusätzlich z. B. `"sfc_scan":{"scan_seq":2,"age_ms":13}`. Die Sequenz zählt erfolgreiche RUN-Scans der Runtime über STOP hinweg. Das Alter seit Scanbeginn ist auf ganze Millisekunden aufgerundet. Bei fehlerhafter oder rückläufiger Beobachtungsuhr fehlt der Beleg. Ohne ihn oder ohne gültiges `run_epoch` markiert der Editor keinen ausgeführten Schritt. Auch bei einem Scanfehler bleibt die Kette unmarkiert: Die Modusanzeige meldet STOP und den Fehler statt einer Bereitschaft. Weder der Beleg noch die Schrittposition werden gespeichert.

- `POST /api/validate` prüft schreibgeschützt in STOP und RUN. Graphfehler stehen in `diagnostics` mit `field: "graph"` und deutscher `message`, möglichst mit Schritt-ID oder 1-basierter Position in `steps` bzw. `transitions`. Die Prüfung kann beim ersten Fehler enden. Adress-, Symbol- oder Größenfehler können andere Felder betreffen. Doppelte Schlüssel sind auch in API-Anfragen unzulässig.
- `POST /api/project` nimmt zum vollständigen neuen Projekt `expected` mit dem vollständigen bisherigen Serverstand entgegen. Speichern nur in STOP und ohne Teilübernahme. Für SFC → ST verlangt das neue Projekt eine explizite Symbolliste (ggf. leer), aber keinen `graph`. `/api/program` ist für ein gespeichertes SFC-Projekt gesperrt.
- `POST /api/mode` mit `mode: "RUN"` braucht den vollständigen gespeicherten Projektstand als `expected` sowie die aktuelle `run_epoch` daneben. JSON-Werttypen und Listenreihenfolge müssen bei `expected` passen, die Reihenfolge der Objektschlüssel nicht. Fehlende oder abweichende Angaben führen zu HTTP 409, ohne den Modus zu ändern. STOP benötigt keines dieser Felder und wird durch eine alte Epoche nicht blockiert.
- `run_epoch` steht auf oberster Ebene erfolgreicher HTTP-Zustandsantworten, nicht in `Runtime.state()`, Projektdatei, `graph` oder `expected`. Unter `server.lock` ist sie an die Identität der aktuellen Runtime und deren STOP-Generation gebunden. Bei einem Wechsel erzeugt der Server vor der nächsten Zustandsantwort bzw. vor einem Epochenvergleich eine neue UUID. Damit entwerten ein Scanfehler, jedes erneute STOP und auch ein inhaltlich identischer erfolgreicher Projektersatz ältere Starts, selbst ohne dazwischenliegenden GET. Das ist keine Authentifizierung und macht kein RUN ungeschehen, das der Server bereits vor STOP ausgeführt hat. Alte ST-Clients ohne Epochenfeld bleiben nach den bisherigen Regeln ausgenommen.
- Der Browser bindet RUN an die vor dem Klick sichtbare Epoche; ein späterer GET ersetzt sie für diesen Klick nicht. Ohne Epoche (etwa in einer Alt- oder Mock-Antwort) bietet er für SFC kein RUN an. Bei einer geänderten Startfreigabe nach Sichtung des Zustands bewusst neu starten, nicht automatisch wiederholen.

Mit dem [optionalen Rust-Kern](RUST.md#sfc-schritttabelle) wird in STOP
für jeden Schritt die Aktion mit beiden möglichen Eingangspegeln geprüft.
Die Runtime prüft dabei auch alle Stationswörter und beide Folgeschritte
und bindet die [geprüften Schrittbilder](RUST.md#geprüfte-schrittbilder-wiederverwenden)
an genau diesen Plan. RUN übernimmt eine Kopie des Bilds für den gerade
ausgeführten Schritt. Bei einem Projektwechsel erlischt die Bindung.
Zum Vergleich nach dem lokalen Bau ohne Dienst oder Gerät ausführen:
`python3 -B -m unittest -v tests.native.test_rust_sfc`. Ohne Bibliothek werden diese
Tests übersprungen. Das Beispiel `examples/schrittkette.json` und die
Bedienung bleiben gleich. Die beiden ersten Scans mit S5.IW = 3, 2
ergeben S5.QW = 0, 1 (Linksweg); nach STOP und RUN mit 2, 2 ergeben
sie 0, 2 (Rechtsweg). In beiden Fällen ist Ende danach der Folgeschritt.

Offline-Prüfroutine im Projektverzeichnis: `python3 -B -m unittest -v tests.languages.test_sfc` (Signalfolge, Formatgrenzen, Profilwechsel und Epochenkonflikte mit HTTP-Handlern ohne Listener oder Geräte). `node --test tests/web/engineering-ui.test.cjs tests/web/sfc.test.cjs` prüft zusätzlich die Anzeige mit vorgegebenen Zustandsantworten und kontrollierten Fristen. Die manuelle Simulatorprobe steht unter [Signalfolge](#signalfolge-beide-zweige-warten-reset-und-stop).
