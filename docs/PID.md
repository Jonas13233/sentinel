# Ganzzahliger PID-Regler im ST-Simulator

`STD.PID_U16` verarbeitet einen skalierten simulierten Messwert und schreibt
bei Bedarf ein simuliertes Sollausgangswort. Er läuft ausschließlich im
**erweiterten ST-Simulatorprofil (V1/V2)**. Das Beispiel enthält kein
Streckenmodell und keine Rückkopplung vom Sollausgang zum Eingang: Den
Messwert gibt die Bedienperson oder die Offline-Probe vor.

## Beispiel und Bedienprobe

[`examples/regler.json`](../examples/regler.json) ist ein V1-ST-Projekt mit den
Stationen 5, 6 und 9:

```st
VAR
    Messung : STD.SCALE_U16;
    Regler : STD.PID_U16;
END_VAR
Messung(IN := S5.IW, RAW_MIN := 0, RAW_MAX := 10000, OUT_MIN := 0, OUT_MAX := 10000);
Regler(EN := S9.I0, PV := Messung.VALUE, SP := 5000, KP := 1000, KI := 500, KD := 10, TS := T#100ms, MAX := 10000);
S6.QW := Regler.OUT;
S9.Q0 := Regler.VALID;
S9.Q1 := Regler.LIMIT;
S9.Q2 := Regler.FAULT;
```

Die Skala bildet `0…10000` hier eins zu eins ab; außerhalb dieses Bereichs
meldet sie eine ungültige Messung, auch wenn das 16-Bit-Eingangswort selbst
gültig ist. `5000` bedeutet beispielsweise synthetische `50,00 %`, nicht
50 V oder einen tatsächlichen Prozesswert. Das simulierte Stellwort `S6.QW`
liegt zwischen `0` und `10000`; auch das sind nur synthetische Einheiten.

1. Im Simulator **STOP** wählen, die Datei über **JSON als Entwurf
   importieren** öffnen, **ST prüfen** und **Projekt speichern** wählen.
   Im **E/A-Monitor** an Station 5 nur `I12` einschalten (`IW = 4096`); an
   Station 9 `I0` auf 0 stellen. **RUN** wählen und den Pegel halten, bis
   **Beobachtung · Lokale Werte** `REGLER.ARMED = TRUE` zeigt. Das Sollwort
   und die drei Statusbits bleiben zunächst 0. Ein niedriger Pegel nur in
   **STOP** schaltet den Regler nicht scharf.
2. `S9.I0` auf 1 stellen und halten. `S9.Q0` meldet die gültige Rechnung.
   Der erste Regelschritt liefert `S6.QW = 904`; danach kann der I-Anteil
   den Wert bereits erhöht haben, wenn der Browser ihn zum ersten Mal
   anzeigt. `S9.Q1` meldet eine rechnerische Begrenzung, nicht das bloße
   Erreichen eines Grenzwerts.
3. Bei gehaltenem `S9.I0 = 1` zusätzlich `S5.I13` einschalten (`IW = 12288`).
   Sobald ein Scan diesen Wert verarbeitet, gilt `S6.QW = 0`, `S9.Q0 = 0`,
   `S9.Q1 = 0` und `S9.Q2 = 1`. `S5.I13` wieder ausschalten: Allein die
   Rückkehr in den Messbereich hebt die Verriegelung nicht auf.
4. `S9.I0` auf 0 stellen und bis zum bestätigten Scan halten (`FAULT = FALSE`,
   `ARMED = TRUE`). Erst dann wieder einschalten: Der Regler beginnt neu
   mit dem P-Anteil. **STOP** setzt alle Sollausgänge und den PID-Zustand
   zurück; bei erneutem **RUN** mit gehaltenem `S9.I0 = 1` bleibt er aus,
   bis wieder ein niedriger Pegel in einem RUN-Scan verarbeitet wurde.

Bit-Schalter ändern das gehaltene Eingangsabbild; Regelung und Übernahme
passieren im nächsten Scan. Mehrere Klicks können Zwischenwörter erzeugen.
Der Browser kann einzelne Scans überspringen, und sein Abruf ist kein
Regeltakt. Die exakten Zeitgrenzen und die Zahlenfolge unten sind daher eine
Probe mit kontrollierter Scan-Uhr, keine Stoppuhr-Anleitung für die Oberfläche.

## ST-Syntax und Beobachtung

- Die Instanz steht ausschließlich im **nicht remanenten Haupt-`VAR`**.
  Eigene Funktionen und Funktionsbausteine dürfen im selben Programm davor
  definiert sein; der Regler ist dort weder als lokale Instanz noch als
  benutzerdefinierter Pin zulässig. Übliche ASCII-Bezeichner und Vergleich
  ohne Beachtung der Groß-/Kleinschreibung gelten weiter. Teile des
  qualifizierten Namens (`STD`, `PID_U16`) und Pin- oder Feldnamen wie `OUT`
  werden nicht global reserviert.
- Der Regler zählt zum gemeinsamen Budget von 64 FB-Instanzen. Jede
  Instanz muss genau einmal im Hauptprogramm aufgerufen werden. Alle acht
  Pins sind verpflichtend und stehen jeweils einmal in beliebiger Reihenfolge
  mit `:=` im Aufruf. `EN` ist ein BOOL-Ausdruck; `PV` muss unmittelbar
  `.VALUE` einer im selben Hauptprogramm **bereits in diesem Scan**
  aufgerufenen `STD.SCALE_U16`-Instanz sein. Der Regler verwendet dabei
  automatisch deren `.VALID` **derselben Auswertung**. Ein bloßer Wert `0`
  unterscheidet keine gültige Null von einer ungültigen Messung.
- `SP`, `KP`, `KI`, `KD` sind dezimale Ganzzahlliterale `0…65535`, `MAX`
  ein dezimales Ganzzahlliteral `1…65535` (jeweils einschließlich).
  `TS` ist ein vorhandenes Zeitliteral `T#<Ganzzahl>ms` oder
  `T#<Ganzzahl>s`; die umgerechnete Dauer muss `10…60000 ms`
  einschließlich betragen.
- Nach dem Aufruf dürfen `.VALID`, `.LIMIT` und `.FAULT` als BOOL gelesen
  werden. `.OUT` darf nur direkt einem vollständigen Stationswort zugewiesen
  werden, etwa `S6.QW := Regler.OUT;`. Kein PID-Feld ist davor lesbar. Ein
  Schreibzugriff auf `QW` darf sich an derselben Station weder mit einem
  zweiten `QW`-Schreiber (auch einem Skalierer) noch mit einem direkt oder
  per Alias adressierten `Q`-Bit überschneiden. Das gilt unabhängig von der
  Reihenfolge. Es gibt keine zusätzlichen Wortoperatoren oder -aliase.

`Runtime.state()["locals"]` liefert die übernommenen Werte mit kanonischen
Großbuchstabennamen; die Typen in der Tabelle beziehen sich auf diese
Schnittstelle. **Beobachtung · Lokale Werte** verwendet dieselben Namen:

| Feld der Beispielinstanz | Typ | Bedeutung |
| --- | --- | --- |
| `REGLER.OUT` | `int` | Simulierter Stellwert, ganzzahlig `0…MAX` |
| `REGLER.ERROR` | `int` | Signierter Regelfehler `SP - PV` der letzten Rechnung, ggf. negativ; nur Beobachtung |
| `REGLER.VALID` | `bool` | Eine gültige Rechnung liegt vor; der Wert darf zwischen Rechnungen gehalten sein |
| `REGLER.LIMIT` | `bool` | Vor der Begrenzung lag die verwendete Summe strikt außerhalb `0…MAX` |
| `REGLER.FAULT` | `bool` | Verriegelte Reglerstörung |
| `REGLER.ARMED` | `bool` | Scharf oder aktiv; bei Kaltstart, STOP, Scanfehler und Reglerstörung `FALSE`; nur Beobachtung |
| `REGLER.INTEGRAL` | `int` | I-Anteil in Millionsteln einer Stelleinheit (`0…65 535 000 000`); nur Beobachtung |

Der gesamte `INTEGRAL`-Wertebereich liegt im sicheren Ganzzahlbereich von
JavaScript. `Runtime.state()` liefert den Rohwert als Integer in
Millionsteln; die Browseranzeige formatiert ihn exakt in Stelleinheiten
mit sechs Nachkommastellen: `150000000` → `150,000000`.

## Zustände und Zeitgrenzen

- **`EN = FALSE` in einem RUN-Scan:** Historie und Störung löschen,
  `OUT = ERROR = 0`, `VALID = LIMIT = FAULT = FALSE`. Der Folgescan darf
  starten (`ARMED = TRUE`), unabhängig davon, ob die Messung im Rücksetzscan
  gültig war.
- **Nicht scharf nach Kaltstart, STOP oder Scanfehler:** Bei gehaltenem
  `EN = TRUE` bleiben Ausgang und Fehlerwert 0 und alle Flags `FALSE`;
  weder Start noch Störung allein durch Warten. Beim ersten gültigen
  `EN = TRUE` nach Scharfschaltung wird sofort gerechnet, nur mit P
  (`I = D = 0`).
- **Scharf und `EN = TRUE`:** Eine ungültige Messung setzt sofort `FAULT`,
  auch vor dem nächsten Rechentermin. Das gilt ebenso, wenn seit der letzten
  Rechnung **mehr als `3 × TS`** vergangen ist. In beiden Fällen sind
  `OUT = ERROR = 0`, `VALID = LIMIT = ARMED = FALSE` und die Historie ist
  leer. Der Regler bleibt bei `EN = TRUE` auch mit wieder gültiger Messung
  verriegelt. Erst ein `EN = FALSE`-Scan löscht die Störung und schaltet
  wieder scharf. Das ist eine Blockstörung im Simulator, kein Scanfehler.
- **Weiterrechnen:** Vor Ablauf von `TS` seit der letzten Rechnung werden
  die Ausgänge einschließlich `ERROR` gehalten, sofern keine Störung
  eintritt. Bei einem Rechenabstand von `TS` bis einschließlich `3 × TS`
  gibt es genau einen Rechenschritt. Bei einem verspäteten Scan wird nicht
  nachgeholt oder rückdatiert: Der nächste Abstand zählt ab dem tatsächlichen
  Zeitpunkt dieses Scans; für I und D bleibt `TS` die feste Schrittweite.
  Eine Überschreitung wird erst im nächsten Scan erkannt. Es gibt keine
  zusätzliche Uhr, keinen zusätzlichen Thread und keinen Echtzeitbetrieb.

`TS := T#10ms` ist syntaktisch zulässig, stellt aber den Simulator-Scan
nicht auf 10 ms um. Der Simulator-Thread wartet zwischen Scans ungefähr
50 ms. Damit liegt der nächste Scan nach der ersten Rechnung im regulären
Betrieb bereits mehr als `3 × 10 ms` (30 ms) zurück und löst `FAULT` aus,
wenn `EN` auf `TRUE` bleibt. Für die Bedienprobe verwendet das Beispiel
`TS := T#100ms`. Die exakte Grenze (`3 × TS` gegenüber `3 × TS + 1 ns`)
weist die Offline-Referenzprobe mit kontrollierter Scan-Uhr nach.

Die Zeitbasis ist das monotone `now_ns` des bestehenden Scans. Rückläufige
RUN-Gesamtzeit bleibt ein Runtime-Scanfehler. Der PID-Folgezustand ist
unveränderlich und wird erst zusammen mit dem Prozessabbild nach der
bestehenden STOP-Generationsprüfung übernommen. Ein STOP während der
Auswertung verhindert diese Übernahme auch bei erneutem RUN vor Scanende.
STOP und Scanfehler setzen alle PID-Felder auf `0` bzw. `FALSE`, einschließlich
`ARMED`, und die simulierten Sollausgänge auf null. Ein neuer RUN-Befehl
allein reicht nicht für den Wiederanlauf.

## Ganzzahlrechnung

`KP`, `KI` und `KD` sind in Tausendsteln angegeben (`KI` pro Sekunde, `KD`
in Sekunden). Die Beiträge sind ganzzahlige Millionstel einer Stelleinheit.
Mit `e = SP - PV` und `B = MAX × 1000000` gilt:

- `P = KP × e × 1000`.
- Ab dem zweiten Rechenschritt ist
  `D = trunc_toward_zero(-KD × (PV - prevPV) × 1000000 / TS_ms)`.
  Es wird zur Null hin abgeschnitten, nicht zur nächstkleineren ganzen Zahl.
  Der D-Anteil reagiert auf die Änderung des Messwerts zwischen Rechnungen,
  nicht auf die Änderung des Regelfehlers. Ein steigender Messwert ergibt
  bei positivem `KD` einen negativen Beitrag.
- Ab dem zweiten Rechenschritt ist
  `I_Kandidat = clamp(I_alt + KI × e × TS_ms, 0, B)`. Wenn die Summe
  `P + D + I_Kandidat > B` **und** `e > 0` oder die Summe `< 0` **und**
  `e < 0` ist, wird der I-Schritt verworfen und `I_alt` verwendet
  (Anti-Windup). Sonst wird `I_Kandidat` übernommen.
- Bei der ersten Rechnung nach Scharfschaltung gilt stattdessen `I = D = 0`;
  Anti-Windup wird erst in Folgeschritten angewandt. `LIMIT` folgt aus der
  **tatsächlich verwendeten** Rohsumme `P + D + I`: strikt `< 0` oder `> B`.
  Exakte Grenzen zählen nicht als `LIMIT`. Die Rohsumme wird auf `[0, B]`
  begrenzt und dann einmal auf ganze Stelleinheiten gerundet: exakt halbe
  Werte aufwärts, also `(begrenzt + 500000) // 1000000`. Nach der Rechnung
  gilt `VALID = TRUE`, `FAULT = FALSE` und `ERROR = e`.

## Offline-Referenzprobe mit kontrollierter Uhr

Für das Beispiel gilt die folgende Sollfolge. Die Spalte `Q0/Q1/Q2` bezieht
sich auf Station 9. `INTEGRAL` steht in Millionsteln; die erläuternden P-, I-
und D-Werte darunter stehen dagegen in ganzen Stelleinheiten.

| `now_ms` | `S5.IW` | `S9.I0` | `S6.QW` | `Q0/Q1/Q2` | `ERROR` | `ARMED` | `INTEGRAL` | Erwartung |
| ---: | ---: | ---: | ---: | :---: | ---: | :---: | ---: | --- |
| 0 | 1000 | 1 | 0 | 0/0/0 | 0 | nein | 0 | Nicht scharf |
| 10 | 1000 | 0 | 0 | 0/0/0 | 0 | ja | 0 | Scharf |
| 20 | 1000 | 1 | 4000 | 1/0/0 | 4000 | ja | 0 | Erste Rechnung, nur P |
| 119 | 2000 | 1 | 4000 | 1/0/0 | 4000 | ja | 0 | 99 ms, Werte gehalten |
| 120 | 2000 | 1 | 3050 | 1/0/0 | 3000 | ja | 150000000 | 100 ms, P + I + D |
| 220 | 6000 | 1 | 0 | 1/1/0 | −1000 | ja | 150000000 | Unten begrenzt, I-Schritt verworfen |
| 221 | 12000 | 1 | 0 | 0/0/1 | 0 | nein | 0 | Ungültiges PV vor Fälligkeit |
| 230 | 4000 | 1 | 0 | 0/0/1 | 0 | nein | 0 | Bei gültigem PV weiter verriegelt |
| 240 | 4000 | 0 | 0 | 0/0/0 | 0 | ja | 0 | Störung gelöscht, scharf |
| 250 | 4000 | 1 | 1000 | 1/0/0 | 1000 | ja | 0 | Wiederanlauf, nur P |
| 550 | 4000 | 1 | 1050 | 1/0/0 | 1000 | ja | 50000000 | Genau `3 × TS`, ein Schritt |
| 850 ms + 1 ns | 4000 | 1 | 0 | 0/0/1 | 0 | nein | 0 | `3 × TS` um 1 ns überschritten |
| STOP | – | – | 0 | 0/0/0 | 0 | nein | 0 | Reset ohne Scharfschaltung |

Bei 120 ms ergeben sich `P = 3000`, `I = 150` und `D = −100`. Bei 220 ms
sinkt der I-Kandidat auf `100`; mit `P = −1000` und `D = −400` läge die
Summe bei `−1300`. Da `e = −1000` die untere Sättigung verstärken würde,
bleibt `I = 150`. Die verwendete Rohsumme ist somit **`−1250`**. Bei 550 ms
wird trotz 300 ms Abstand genau ein I-Schritt von `50` addiert.

Die Probe liest nur die Beispieldatei, erzeugt eine eigene `Runtime` im
Speicher und übergibt vollständige Eingangsabbilder. Sie benötigt keinen
Server und keine Geräte. Im Projektverzeichnis ausführen:

```sh
python3 -B - <<'PY'
import json
from pathlib import Path
from runtime import Runtime

project = json.loads(Path("examples/regler.json").read_text(encoding="utf-8"))
rt = Runtime(tuple(project["addresses"]))
rt.set_program(project["program"])
rt.set_mode("RUN")
for ms, ns, raw, en, out, q, error, armed, integral in [
    (0,   0, 1000,  1,    0, 0,     0, False,           0),
    (10,  0, 1000,  0,    0, 0,     0, True,            0),
    (20,  0, 1000,  1, 4000, 1,  4000, True,            0),
    (119, 0, 2000,  1, 4000, 1,  4000, True,            0),
    (120, 0, 2000,  1, 3050, 1,  3000, True,  150_000_000),
    (220, 0, 6000,  1,    0, 3, -1000, True,  150_000_000),
    (221, 0, 12000, 1,    0, 4,     0, False,           0),
    (230, 0, 4000,  1,    0, 4,     0, False,           0),
    (240, 0, 4000,  0,    0, 0,     0, True,            0),
    (250, 0, 4000,  1, 1000, 1,  1000, True,            0),
    (550, 0, 4000,  1, 1050, 1,  1000, True,   50_000_000),
    (850, 1, 4000,  1,    0, 4,     0, False,           0),
]:
    assert rt.scan({5: raw, 6: 0, 9: en}, now_ns=ms * 1_000_000 + ns) == {
        5: 0, 6: out, 9: q,
    }
    local = rt.state()["locals"]
    for key, expected in {"OUT": out, "ERROR": error, "INTEGRAL": integral}.items():
        value = local[f"REGLER.{key}"]
        assert type(value) is int and value == expected, (ms, ns, key, value)
    for key, expected in {"VALID": bool(q & 1), "LIMIT": bool(q & 2),
                          "FAULT": bool(q & 4), "ARMED": armed}.items():
        assert local[f"REGLER.{key}"] is expected, (ms, ns, key)

rt.set_mode("STOP")
state = rt.state()
assert all(s["outputs"] == 0 for s in state["stations"])
for key in ("OUT", "ERROR", "INTEGRAL"):
    value = state["locals"][f"REGLER.{key}"]
    assert type(value) is int and value == 0, key
for key in ("VALID", "LIMIT", "FAULT", "ARMED"):
    assert state["locals"][f"REGLER.{key}"] is False, key
rt.set_mode("RUN")
assert rt.scan({5: 4000, 6: 0, 9: 1}, now_ns=0) == {5: 0, 6: 0, 9: 0}
assert rt.state()["locals"]["REGLER.ARMED"] is False
PY
```

Ergänzende Offline-Prüfbefehle im Projektverzeichnis:

```sh
python3 -B -m unittest tests.languages.test_pid_math tests.languages.test_pid
node --test tests/web/st-editor.test.cjs tests/web/engineering-ui.test.cjs
```

Python prüft Rechen- und Scanverhalten; die Node-Prüfungen betreffen
ST-Editor und Beobachtung mit simulierter Browser-API, nicht einen laufenden
Server oder ein Gerät.

## Freigabegrenze

Nur simulierte Prozessabbilder; kein `REAL`, keine Geräteparameter, keine
Reglerauslegung oder Freigabe für eine Anlage. Kein Einsatz in PROFIBUS-DP
oder DP-CLI, im Live-Betrieb, am Prüfstand oder in der Transfervorschau.
Kein Eingriff in Hardwareprofile, Watchdog oder Steuerpfade, keine neue
HTTP-Schreib-API. Ein Stellwort ist keine physische Rückmeldung. Die
bestehenden Standard-FBs und die ST- und Graphfunktionen behalten ihre
bisherigen Regeln.
