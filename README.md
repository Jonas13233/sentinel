# SENTINEL

SENTINEL soll einen Raspberry Pi 4 zur programmierbaren Steuerung für dezentrale Siemens-ET-200L-Stationen machen. Der Pi führt die Steuerlogik aus; die Stationen liefern digitale Eingänge und schalten Ausgänge über PROFIBUS-DP. Eine separate Siemens-CPU ist dafür nicht vorgesehen.

## Geplanter Aufbau

- **Browser:** Projektbaum, ST-Arbeitsblatt, Symboltabelle, ST-Diagnose und Stationsstatus für den Simulator.
- **Laufzeit auf dem Pi:** Eingänge einlesen, Steuerprogramm ausführen, Ausgänge übertragen. Der Zyklus soll unabhängig vom Browser laufen.
- **Mehrere Stationen:** Jede Station erhält eine eindeutige Busadresse. Im Simulator benennen BOOL-Symbole ein Ein- oder Ausgangsbit einer Station.
- **Diagnose:** RUN/STOP, Zykluszeit und Busstatus je Station anzeigen. Ein befohlener Ausgangswert ist keine physische Rückmeldung eines Aktors.

## Simulator starten

Python 3, keine Zusatzpakete. Im Projektverzeichnis:

    python3 -m unittest -v
    python3 server.py

Im Pi-Browser http://127.0.0.1:8080 öffnen. Von einem anderen Rechner:
`ssh -N -L 8080:127.0.0.1:8080 BENUTZER@PI`, dann dieselbe lokale URL öffnen.
Standard ist Loopback. Für direkten Zugriff von Geräten im **vertrauenswürdigen Heimnetz**
stattdessen `python3 server.py --bind <IPv4-Adresse-des-Pi>` starten und
`http://<IPv4-Adresse-des-Pi>:8080` öffnen (kein Tunnel nötig). Der Simulator hat
keine Benutzeranmeldung: Erreichbare Clients können den Simulationszustand ändern.
Keine Portweiterleitung am Router einrichten.

## Ein Programm ausprobieren

In STOP dieses Programm in den Editor übernehmen und speichern:

    S5.Q0 := S5.I0;
    S6.Q1 := NOT S5.I0;

RUN wählen und den simulierten Eingang S5.I0 umschalten. Im nächsten Zyklus
folgt S5.Q0 dem Eingang, S6.Q1 verhält sich umgekehrt. STOP setzt alle
Sollausgänge auf null. Der Simulator ruft `Runtime.tick()` auch in STOP auf:
Der Hintergrundthread wartet zwischen den Durchläufen etwa 50 ms, unabhängig
von geöffneten Browsern. Das ist kein garantierter 50-ms-Takt.

Der Editor unterstützt boolesche Zuweisungen mit Semikolon, Eingänge I0–I15,
Ausgänge Q0–Q15, TRUE, FALSE, NOT, AND, XOR, OR, Klammern und Kommentare
wie `(* Freigabe *)`. Beispiel: `S6.Q0 := S5.I0 AND NOT S6.I1;`.
Das ist **kein vollständiges IEC‑61131‑3‑ST**.
Der grafische Logik-Assistent verknüpft zwei Eingänge mit einem Gatter,
zeigt die Vorschau und fügt die daraus erzeugte Anweisung ausschließlich
dem Entwurf hinzu. Er startet keine Steuerung.

## Scan-Kern offline ausprobieren

`Runtime` synchronisiert Zugriffe nicht intern. Der Aufrufer muss
konkurrierende Zugriffe auf dieselbe Instanz extern synchronisieren,
einschließlich lesender Zugriffe wie `state()`.

`Runtime.scan(input_words, *, now_ns=None)` erwartet ein vollständiges
Eingangsabbild als Mapping von Stationsadresse zu 16-Bit-Wort, mit genau den
konfigurierten Adressen, auch unbenutzten. Adressen und Wörter müssen vom
Typ `int` sein, nicht `bool`; Wörter liegen zwischen 0 und 65535. Bit 0 ist
I0 bzw. Q0.
Der Scan kopiert das Eingangsabbild und berechnet in RUN die Sollausgänge
neu aus diesem Abbild; nicht zugewiesene Bits bleiben null. In STOP wird
kein ST ausgeführt, gültige Eingänge werden trotzdem übernommen und alle
Sollausgänge bleiben null. Erst bei Erfolg werden die neuen Abbilder
übernommen; der Rückgabewert ist eine separate Kopie des Ausgangsabbilds.

Ohne `now_ns` liest der Kern am Scanbeginn die monotone Uhr (`monotonic_ns`
standardmäßig). Explizite Zeiten sind nichtnegative `int`-Nanosekunden und
umgehen den Uhrabruf. In RUN darf die Zeit gleich bleiben, aber nicht
zurücklaufen; STOP setzt die RUN-Zeitbasis zurück. Der Zeitwert löst keinen
Takt aus und prüft keine Frist. `cycle_ms` zeigt die per `perf_counter`
gemessene Dauer des letzten erfolgreichen Scans in Millisekunden, nicht den
Abstand zwischen Scans oder eine Buslaufzeit. Fehlgeschlagene Scans ändern
den Wert nicht; vor dem ersten erfolgreichen Scan ist er `0.0`.

Bei einem Abbild-, Uhr- oder Auswertungsfehler meldet `scan()` einen
`ScanError`, verwirft das neue Abbild, behält die bisherigen Eingänge und
setzt den Modus auf STOP und alle Sollausgänge auf null. Ein reentranter
`set_mode("STOP")`-Aufruf während der Auswertung verwirft den laufenden Scan
ebenfalls mit `ScanError`, auch wenn noch vor Scanende wieder RUN gesetzt
wurde. `tick()` nutzt
denselben Kern mit den simulierten Eingängen; ein Scanfehler beendet nicht
den Hintergrundtakt und löst keinen automatischen Wiederanlauf aus.

Im Projektverzeichnis, ohne Server, Netzwerk, Geräte oder Zusatzpakete:

```sh
python3 -B - <<'PY'
from runtime import Runtime, ScanError

rt = Runtime((5, 6))
rt.set_program("S5.Q0 := S6.I0;")
rt.set_mode("RUN")
assert rt.scan({5: 0, 6: 1}, now_ns=10) == {5: 1, 6: 0}
try:
    rt.scan({5: 1, 6: 0}, now_ns=9)  # rückläufig in RUN
except ScanError:
    state = rt.state()
    assert state["mode"] == "STOP" and state["scan_error"]
    assert [(s["inputs"], s["outputs"]) for s in state["stations"]] == [(0, 0), (1, 0)]
else:
    raise AssertionError("ScanError erwartet")
assert rt.scan({5: 1, 6: 1}, now_ns=0) == {5: 0, 6: 0}
assert "scan_error" in rt.state()  # gültiger STOP-Scan löscht die Meldung nicht
rt.set_mode("RUN")
assert "scan_error" not in rt.state()
assert rt.scan({5: 0, 6: 1}, now_ns=0) == {5: 1, 6: 0}
print("OK: RUN, Scanfehler, STOP und erneuter RUN")
PY
```

## Symbolik und ST-Diagnose ausprobieren

1. Im Simulator **STOP** wählen und über **JSON als Entwurf importieren**
   [`examples/symbolik.json`](examples/symbolik.json) öffnen. Der Import ersetzt
   den Entwurf, nicht das gespeicherte Projekt. In der Symboltabelle stehen
   `Start` für `S5.I0` und `Lampe` für `S5.Q0`.
2. **ST prüfen** wählen: Der Entwurf ist gültig. Im ST-Arbeitsblatt `Start`
   durch `Unbekannt` ersetzen und erneut prüfen: Die ST-Diagnose meldet einen
   Fehler in Zeile 1. `Start` wiederherstellen und **Projekt speichern** wählen.
3. **RUN** wählen und im E/A-Monitor `S5.I0` ein- und ausschalten. Der
   simulierte Sollausgang `S5.Q0` folgt dem Eingang, ebenso die BOOL-Werte der
   gespeicherten Zuordnungen in der Symboltabelle. **ST prüfen** funktioniert
   auch in RUN, ohne das Projekt zu speichern oder den Zyklus anzuhalten.
   Zum Schluss **STOP** wählen: Der Sollausgang geht auf 0.

Symbole und direkte Adressen können im selben ST-Programm stehen. Symbole
müssen dem ASCII-Muster `[A-Za-z_][A-Za-z0-9_]*` entsprechen und ohne Beachtung
von Groß-/Kleinschreibung eindeutig sein. ST-Schlüsselwörter und Namen wie `S5`
(`S` gefolgt von Ziffern) sind reserviert. Jede Signaladresse (Station, Port,
Bit) darf nur einmal in der Symboltabelle vorkommen. Wie bei direkten Adressen
sind `I`-Symbole nur lesbar und `Q`-Symbole nur als Zuweisungsziel erlaubt.

## Offline-Prüfstandsentwurf ausprobieren

1. Im Simulator [`examples/symbolik.json`](examples/symbolik.json) über
   **JSON als Entwurf importieren** laden. Nicht speichern oder RUN wählen:
   **Prüfstandsentwurf → Verwendete Kanäle ermitteln** prüft den aktuellen
   Editorentwurf. Unterstützt wird genau eine zustandslose BOOL-Zuweisung
   mit höchstens zwei verwendeten Eingängen, ohne `VAR` oder Funktionsbausteine.
2. Jeden verwendeten Kanal ausdrücklich zuordnen: für dieses Beispiel
   `S5.I0` (`Start`) → `S3.I0` (Schalter) und `S5.Q0` (`Lampe`) → `S2.Q0`
   (Schütz). `S3.I1` (Hilfskontakt) ist das zweite mögliche Eingangsziel
   und bleibt hier unbelegt. Jedes Ziel darf nur einmal belegt sein.
3. **Vorschau prüfen** zeigt `S2.Q0 := S3.I0;` und alle vier Kombinationen
   aus Schalter und Hilfskontakt: Das Schütz-Soll folgt dem Schalter, unabhängig
   vom Kontakt. Die Tabelle zeigt berechnete Sollwerte, keine Messwerte.
   Für einen Warnungstest im Entwurf `Lampe := NOT Start;` einsetzen, die
   Kanäle neu ermitteln, gleich zuordnen und erneut prüfen: Bei Schalter AUS
   und offenem Hilfskontakt ist das Schütz-Soll bereits EIN; die UI warnt davor.
4. Zuordnung, Ziel-ST und Tabelle prüfen und das Kontrollkästchen bestätigen.
   Erst dann ist **Prüfstandsentwurf herunterladen** verfügbar. Änderungen am
   Entwurf oder Mapping machen die Vorschau und Bestätigung ungültig. Der
   Download `sentinel-pruefstand-entwurf.json` ist eine separate V1-Datei
   mit `addresses: [2, 3]` und dem Ziel-ST, nicht der Simulator-Projektexport.

Die Vorschau benötigt nur den Simulator, keinen Live-Dienst. Sie ändert
weder das gespeicherte Projekt noch den Simulatorzustand. Die Bestätigung
schaltet nur den Download frei: weder Freigabe noch Inbetriebnahme,
Online-Transfer oder Vergleich mit einem laufenden Programm. Für diese
Prüfung die Hardwareseite nicht öffnen.

## Lokale BOOL-Daten und Standard-Funktionsbausteine

Diese Erweiterung gibt es nur im Simulatorprofil (`Runtime` und Browser-Simulator),
nicht im Live-Prüfstand oder in der DP-CLI. Sie ist nur aktiv, wenn das erste
Token nach Leerraum und Kommentaren `VAR` ist. Ein einzelner Block
`VAR ... END_VAR` steht vor allen Anweisungen und muss mindestens eine
Deklaration enthalten. Ein leerer Block (auch mit nur Leerraum oder Kommentaren)
ist ein ST-Fehler. Ohne `VAR` gilt die bisherige Sprache. Das JSON-Projektformat bleibt V1 ohne bzw. V2 mit E/A-Symbolen.

```st
VAR
    M : BOOL := TRUE;
    DB1 : STRUCT
        Lampe : BOOL;
        Frei : BOOL := TRUE;
    END_STRUCT;
    T1 : TON;
END_VAR
T1(IN := S5.I0 AND DB1.Frei, PT := T#1s);
DB1.Lampe := M AND T1.Q;
S5.Q0 := DB1.Lampe;
```

- Je Deklaration genau ein Name. `BOOL` und BOOL-Felder starten ohne
  Initialwert mit `FALSE`; nach `:=` sind in Deklarationen nur `TRUE` oder
  `FALSE` erlaubt. Ein `STRUCT` enthält mindestens ein benanntes BOOL-Feld,
  keine verschachtelten Strukturen. `DB1.Frei` ist les- und schreibbar, `DB1`
  als Ganzes nicht.
- ASCII-Bezeichner nach `[A-Za-z_][A-Za-z0-9_]*`, ohne Unterscheidung der
  Groß-/Kleinschreibung. Lokale Bezeichner dürfen je Namensteil höchstens
  64 Zeichen lang sein: Bei `DB1.Frei` gilt die Grenze separat für `DB1`
  und `Frei`. Für V2-E/A-Aliase ändert sich die Namenslänge nicht.
  Lokale Namen sind im Deklarationsblock eindeutig, Feldnamen innerhalb ihrer
  Struktur. Beide dürfen nicht mit E/A-Symbolen,
  ST-Schlüsselwörtern, FB-Typnamen oder `S` gefolgt von Ziffern kollidieren.
  Als V2-E/A-Symbole bleiben `TON`, `TOF`, `TP`, `CTU`, `CTD`, `R_TRIG` und
  `F_TRIG` weiterhin zulässig.
- Höchstens 256 BOOL-Speicherplätze einschließlich Strukturfeldern und
  zusätzlich höchstens 64 FB-Instanzen. Die bisherigen ST-Grenzen gelten
  weiter (65 536 Zeichen, 65 536 Auswertungsschritte pro Programm, 256 pro
  Ausdruck, 32 Verschachtelungsebenen). Direkte E/A-Adressen und Symbole
  behalten ihre Regeln: Eingänge nur lesen, Ausgänge nur schreiben. Fehler
  im ST werden weiterhin mit 1-basierter Zeile und Spalte gemeldet.
- Jede deklarierte FB-Instanz muss genau einmal im Programm aufgerufen werden
  und läuft damit genau einmal pro RUN-Scan. Alle Pins sind Pflicht und werden
  mit `:=` benannt, in beliebiger Reihenfolge, ohne doppelte oder unbekannte
  Pins. `.Q` ist als BOOL lesbar, aber nicht schreibbar. Anweisungen laufen in
  Quellreihenfolge: Vor einem FB-Aufruf liest man an `.Q` den bisherigen
  Wert, danach den neu berechneten. Mehrfaches Lesen führt den FB nicht erneut
  aus. Auch lokale Zuweisungen wirken für alle folgenden Anweisungen sofort.

| Typ | Aufrufbeispiel (Instanz zuvor deklarieren) | Verhalten pro Scan |
| --- | --- | --- |
| `R_TRIG` | `F1(CLK := S5.I0);` | `.Q` ist einen Scan lang wahr, wenn `CLK` von `FALSE` auf `TRUE` wechselt. Das Flankengedächtnis startet bei `FALSE`; schon ein erstes `TRUE` zählt. |
| `F_TRIG` | `F1(CLK := S5.I0);` | `.Q` ist einen Scan lang wahr beim Wechsel von `TRUE` auf `FALSE`. Ein anfängliches `FALSE` ist keine Flanke. |
| `TON` | `T1(IN := S5.I0, PT := T#100ms);` | Beim ersten Scan mit `IN = TRUE` startet die Zeit. `.Q` wird ab `PT` wahr, bei `PT = 0` sofort. `IN = FALSE` setzt `.Q` und `.ET` zurück. |
| `TOF` | `T1(IN := S5.I0, PT := T#100ms);` | Bei hohem `IN` ist `.Q` sofort wahr und `.ET = 0`. Ab fallender Flanke bleibt `.Q` bis **vor** `PT` wahr, am Grenzwert wird es falsch. Bei `PT = 0` gibt es keine Nachlaufzeit. Bleibt `IN` niedrig, bleibt `.ET` nach Ablauf auf `PT`. |
| `TP` | `T1(IN := S5.I0, PT := T#100ms);` | Eine steigende Flanke startet einen Impuls bis **vor** `PT`, auch wenn `IN` zwischendurch fällt. Flanken während des Impulses und im Scan, der den Ablauf feststellt, starten ihn nicht neu. Bei `PT = 0` entsteht kein Impuls. Nach Ablauf bleibt `.ET` auf `PT`, solange `IN` hoch ist; bei niedrigem `IN` geht `.ET` auf 0 und die nächste steigende Flanke kann starten. |
| `CTU` | `C1(CU := S5.I1, R := S5.I2, PV := 3);` | Start bei `.CV = 0`, steigende `CU`-Flanken zählen bis `PV`. `R` hat Vorrang und setzt `.CV = 0`. Nach dem Aufruf ist `.Q` bei `.CV >= PV` wahr, bei `PV = 0` also auch beim Reset. |
| `CTD` | `C1(CD := S5.I1, LD := S5.I2, PV := 3);` | Start bei `.CV = 0` und `.Q = TRUE`. `LD` hat Vorrang und lädt `PV`; steigende `CD`-Flanken zählen abwärts bis 0. `.Q` ist bei `.CV = 0` wahr. |

Die BOOL-Pins akzeptieren boolesche Ausdrücke. `PT` verlangt ein Zeitliteral
`T#<Ganzzahl>ms` oder `T#<Ganzzahl>s` ohne Leerzeichen, Vorzeichen oder
Nachkommastellen; der Bereich ist 0 bis 86 400 000 ms einschließlich
(`T#86400s`). `PV` verlangt ein dezimales Ganzzahlliteral zwischen 0 und
65535, beide Grenzen eingeschlossen. Reset (`R`) und Laden (`LD`) übernehmen
den aktuellen Pegel des Zähleingangs ins Flankengedächtnis: Bleibt der
Eingang danach hoch, zählt das nicht als neue Flanke.

Alle Bausteine eines Scans verwenden denselben `now_ns`-Zeitpunkt. Timer
werden nur im Scan ausgewertet; `.ET` zeigt ganze abgelaufene Millisekunden,
nach unten gerundet und auf `PT` begrenzt. BOOL-Werte und FB-Zustände bleiben
innerhalb eines RUN erhalten. STOP, ein Scanfehler oder eine erfolgreiche
Projekt-/Programmübernahme setzen sie auf die Initialwerte zurück. Es gibt
kein `RETAIN`; Laufzustand wird weder gespeichert noch exportiert.

Bei aktivem `VAR`-Profil enthält `Runtime.state()` (auch über `/api/state`)
zusätzlich `locals`, eine flache Map mit Namen in Großbuchstaben, etwa
`{"M":true,"DB1.FREI":true,"T1.Q":false,"T1.ET":10,"C1.Q":false,"C1.CV":1}`.
Ohne `VAR` fehlt die Map. Die Zahlen `.ET` (Timer) und `.CV` (Zähler) dienen
nur der Anzeige im Zustand; sie sind keine ST-Ausdrücke und keine
Zuweisungsziele.

Im Browser-Simulator zeigt der **Projekteditor** unter **Beobachtung · Lokale
Werte** die Laufwerte des gespeicherten Simulatorprogramms, nicht die des
ungespeicherten Entwurfs. Der Browser fragt den Zustand alle 750 ms ab;
kurze Impulse, etwa ein nur einen Scan lang gesetztes `.Q`, können zwischen
zwei Abfragen liegen und in der Anzeige fehlen.

Lokale Prüfbefehle im Projektverzeichnis:

```sh
python3 -m unittest test_st_program
python3 -m unittest test_st_blocks
```

### Beispiel: Einschaltverzögerung und Aufwärtszähler

Nur im Simulator ausprobieren, nicht am Hardware-Prüfstand. Die Sollausgänge
stehen im E/A-Monitor; die internen Werte sind unter **Beobachtung · Lokale
Werte** im Projekteditor ablesbar.

1. **STOP** wählen, über **JSON als Entwurf importieren**
   [`examples/zeitzaehler.json`](examples/zeitzaehler.json) laden,
   **ST prüfen** und **Projekt speichern** wählen. Im E/A-Monitor `S5.I0`,
   `S5.I1` und `S5.I2` auf 0 stellen, dann **RUN** wählen. Beide Sollausgänge
   `S5.Q0` und `S5.Q1` bleiben 0.
2. `S5.I0` (`Start`) auf 1 stellen und halten. `S5.Q0` bleibt zunächst 0 und
   wird im ersten Scan ab einer Sekunde nach Erfassung des hohen Eingangs 1.
   `DB1.LAMPE` folgt `T1.Q`; `T1.ET` erreicht 1000. `S5.I0` wieder auf 0
   stellen: Im nächsten Scan sind `S5.Q0` und `T1.ET` wieder 0.
3. `S5.I1` (`Zaehlimpuls`) dreimal von 0 auf 1 schalten, dazwischen wieder auf
   0. Jeden Pegel bis zur Übernahme im E/A-Monitor stehen lassen. `C1.CV`
   steigt auf 1, 2 und 3; `S5.Q1` wird erst beim dritten Impuls 1. Ein
   gehaltenes `S5.I1` zählt nicht weiter.
4. `S5.I1` nach dem dritten Impuls auf 1 lassen und `S5.I2` (`Reset`) auf
   1 stellen: `C1.CV` und `S5.Q1` gehen auf 0. `S5.I2` wieder auf 0 stellen,
   nachdem der Reset im Scan übernommen wurde. Solange `S5.I1` auf 1 bleibt,
   zählt der Zähler nicht neu. `S5.I1` wieder auf 0 stellen und **STOP**
   wählen. Beide Sollausgänge sind 0; `DB1.FREIGABE` hat wieder den
   Initialwert `TRUE`.

## Projektverwaltung und Neustart

Stationen haben eindeutige Adressen von 0 bis 125; die 2 ist für den Master
reserviert. Stationsadressen, Programm und Symbole werden gemeinsam in STOP gespeichert.
Eine erfolgreiche Speicherung ersetzt atomar `data/project.json` (alternativ:
`--project PFAD`). Export und Import verwenden dasselbe JSON-Format. Nach einem
Serverneustart bleibt das Projekt erhalten, der Simulator startet in STOP mit
leeren E/A-Abbildern. Ein Browser-Reload stoppt den Zyklus nicht.

JSON-Projekte ohne Symbole bleiben unverändert in Version 1 (`version`,
`addresses`, `program`). Projekte mit Symbolen verwenden `version: 2` und
zusätzlich `symbols`, z. B. `[{"name":"Start","address":5,"port":"I","bit":0}]`.
`port` ist `I` oder `Q`, `bit` liegt zwischen 0 und 15.

### Simulator-API

- `GET /api/state` und POST-Antworten, die den Zustand liefern, enthalten bei
  vorhandenen Symbolen `symbols`; sonst darf das Feld leer sein oder fehlen.
  Nach einem fehlgeschlagenen Simulator-Scan enthält der Zustand zusätzlich
  `scan_error` (Text). Ein gültiger STOP-Scan löscht die Meldung nicht; ein
  explizites RUN oder erfolgreiches Speichern eines Projekts/Programms in
  STOP entfernt sie. Eine Entwurfsprüfung ändert sie nicht.
- `POST /api/project` speichert in STOP mit
  `{addresses, program, symbols, expected: {addresses, program, symbols}}`.
  `expected` ist der erwartete bisherige Projektstand für die Konfliktprüfung.
  Fehlendes `symbols` in alten Anfragen zählt als leere Liste.
- `POST /api/mode` mit `{mode: "RUN", expected: {addresses, program, symbols}}`
  vergleicht den erwarteten mit dem gespeicherten Projektstand unter derselben
  Sperre (`lock`), die auch den Moduswechsel schützt. Bei Abweichung antwortet der Server mit HTTP 409,
  ohne den Modus zu ändern. Ältere RUN-Anfragen ohne `expected` funktionieren
  weiterhin nur bei Projekten ohne Symbole. `{mode: "STOP"}` bleibt jederzeit
  ohne `expected` möglich.
- `POST /api/program` akzeptiert in `expected` den vollständigen bisherigen
  Projektstand `{addresses, program, symbols}`. Nur bei symbolfreien V1-Projekten
  ist wie bisher auch der bisherige ST-Text als `expected` zulässig. Bei Projekten
  mit Symbolen antwortet der Server auf eine reine ST-Erwartung mit HTTP 409.
- `POST /api/validate` prüft `{addresses, program, symbols}` schreibgeschützt
  in STOP und RUN. Das Prüfergebnis kommt als HTTP 200 mit `valid` (Boolean)
  und `diagnostics` (Liste). Jeder Eintrag enthält `message` (Text) und
  `field` (`program`, `symbols`, `addresses` oder `project`), bei verfügbarer
  Position auch `line` und `column`. Positionen sind 1-basiert und zählen
  Unicode-Codepoints im LF-normalisierten Editortext. Die Prüfung kann beim
  ersten Fehler enden.
- `POST /api/bench-preview` (`application/json`) arbeitet nur mit den
  Anfragedaten. `{project: {addresses, program, symbols}}` (ohne `version`,
  `symbols` optional) liefert HTTP 200 mit `channels` (`source`, `name`;
  `name` ist der Alias oder `null`). Mit zusätzlichem `mapping`, z. B.
  `{"S5.I0":"S3.I0","S5.Q0":"S2.Q0"}`, muss genau jeder verwendete
  physische Quellkanal ein zulässiges, eindeutiges Ziel haben. Die Antwort
  enthält `program` (Ziel-ST), `channels` mit `target`, `truth` (vier Zeilen
  mit den Booleans `switch`, `feedback`, `command`) und `starts_on` (Sollwert
  für Schalter AUS und offenen Hilfskontakt). Die Prüfung gleicht die
  Ziellogik für diese vier Fälle mit dem eingesandten Entwurf ab. Ungültige
  Anfragen liefern HTTP 400 mit `error`.

## Heimnetz-Betrieb als Benutzerdienst

Für einen Checkout unter `~/SENTINEL`, ohne Root-Rechte:

    mkdir -p ~/.config/systemd/user ~/.config/sentinel
    cp deploy/sentinel-web.service ~/.config/systemd/user/
    echo SENTINEL_BIND=192.168.1.130 > ~/.config/sentinel/web.env
    systemctl --user daemon-reload
    systemctl --user enable --now sentinel-web.service

IP vorab an die eigene Netzwerkkarte anpassen. DHCP-Reservierung empfohlen.
Status und Protokoll: `systemctl --user status sentinel-web` und
`journalctl --user -u sentinel-web`. Ohne systemd-Linger startet der Dienst
mit der Benutzer-Sitzung, nicht zwingend schon beim Booten ohne Anmeldung.
Zum Abschalten: `systemctl --user disable --now sentinel-web`.

## Simulation und realer Bus

RUN im Projekteditor startet **nur die Simulation**. Über den Link
**Separaten Hardware-Prüfstand öffnen (HTTPS)** ist der separat laufende Dienst auf Port 8443
erreichbar. Er erkennt reale Stationen per PROFIBUS-Diagnose und führt nach
Bestätigung ein eigenes ST-Programm für den fest verdrahteten Schütz-Prüfpfad
bis STOP oder Schutzabschaltung aus, **ohne feste Gesamtlaufzeit**. Er teilt
ST-Auswertung, aber weder `Runtime.scan()` noch die Laufzeitgrenze der
lokalen DP-CLI (`dp_runner.py`, 1–60 s inklusive Synchronisation, danach
Nullphase). Editorprogramme werden nicht automatisch auf den Bus übertragen.
Symboltabelle, V2-Import und Entwurfsprüfung ändern weder reale Hardware
noch den separaten Bus-Runner. Für die Beispiele hier den Hardware-Prüfstand
nicht öffnen. Details zum Live-Dienst: [LIVE.md](LIVE.md).
Kein Internet-Portforwarding, kein Hardware-Autostart und keine Eignung als
sicherheitsgerichtete Steuerung. Vorgehen am Prüfstand: [PROFIBUS.md](PROFIBUS.md).

## Abnahmetests

- `python3 -B -m unittest -v test_scan_core.ScanTest test_dp_runner`: prüft
  Scanabbilder, STOP und Zeitfehler sowie DP-Runden, Fristen und den Nullpfad
  mit Testbussen, ohne HTTP-Server, echte Geräte oder Netzwerk. Der optionale
  DPM1-Fall in `test_dp_runner` wird ohne pyprofibus/pySerial übersprungen.
- `python3 -m unittest -v` (enthält lokale Loopback-HTTP-Tests): Parser,
  E/A-Zyklen, STOP, Projektdateien, Konfliktbehandlung und Runner-Fehlerpfade. Mit pyprofibus 1.13 und pySerial
  im Interpreter zusätzlich DPM1 mit zwei virtuellen ET 200L auf einer
  rein emulierten seriellen Leitung (keine echten Geräte).
- Gezielt `python3 -m unittest -v test_engineering`: Symbolik,
  Projektformate und Validierungs-API.
- `node --test logic-builder.test.cjs`: grafischer Assistent.
- `node --test engineering-ui.test.cjs`: Projektverwaltung und Bedienabläufe im Simulator.
- Prüfstandsentwurf: Browser-Ablauf oben im Simulator auf Loopback prüfen;
  für Regressionen `python3 -B -m unittest -v test_engineering test_st_program`
  und `node --test engineering-ui.test.cjs test_live_panel.cjs`.
- `node --test st-editor.test.cjs`: ST-Editor.
- Optional `node browser-smoke.cjs` mit installiertem jsdom 26 im Node-Modulpfad:
  headless DOM-Test gegen einen temporären Loopback-Server, ohne Schreibzugriff
  auf das laufende Webprojekt.
