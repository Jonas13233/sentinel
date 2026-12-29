# Analogwerte im ST-Simulator

`STD.SCALE_U16` skaliert ein gehaltenes, vorzeichenloses 16-Bit-Eingangswort
(`0…65535`) linear und rein ganzzahlig. Im Beispiel stehen `0…10000` für
`0…100,00 %` in Hundertsteln. Das ist weder ein `REAL`-Wert noch eine
Spannungsmessung. `S5.IW` liest dasselbe vollständige Eingangsabbild wie
`S5.I0` bis `S5.I15` (Bit 0 ist `I0`). Auch der Startwert `0` ist ein
Rohwert; weder das Eingangswort noch `VALID` belegen physische Aktualität.

## Beispiel und Simulationsprobe

[`examples/analogwert.json`](../examples/analogwert.json) ist ein V1-ST-Projekt
mit den Stationen 5, 6 und 9. Sein ST-Quelltext lautet:

```st
VAR
    Messung : STD.SCALE_U16;
END_VAR
Messung(IN := S5.IW, RAW_MIN := 1000, RAW_MAX := 5000, OUT_MIN := 0, OUT_MAX := 10000);
S6.QW := Messung.VALUE;
S9.Q0 := Messung.VALID;
```

1. Nur im Simulator: **STOP** wählen, die Datei über **JSON als Entwurf
   importieren** öffnen, **ST prüfen** und **Projekt speichern** wählen.
2. Im **E/A-Monitor** an Station 5 alle Eingangsbits ausschalten und **RUN**
   wählen. Für jede Tabellenzeile nur die angegebenen Bits einschalten,
   alle übrigen ausschalten und auf den nächsten bestätigten Scan warten.
3. Das Eingangswort an Station 5, das Sollausgangswort an Station 6 und das
   Gültigkeitsbit `Q0` an Station 9 mit den Sollwerten unten vergleichen.
   Unter **Beobachtung · Lokale Werte** stehen `MESSUNG.RAW`,
   `MESSUNG.VALUE` und `MESSUNG.VALID` für Simulator-Rohwert, ganzzahligen
   Skalenwert und Bereichsgültigkeit des bestätigten Scans. `S5.IW` zeigt
   dagegen das gehaltene Eingangsabbild: Nach dem Umschalten eines Bits kann
   es sich bereits geändert haben, während `RAW`, `VALUE`, `VALID` und `QW`
   noch vom vorherigen bestätigten Scan stammen. Beim Umschalten mehrerer
   Bits können Zwischenwerte sichtbar sein.
4. **STOP** wählen. Die Sollausgänge werden null und `RAW`, `VALUE` und
   `VALID` gehen auf `0`, `0` und `FALSE` zurück. `S5.IW` bleibt gehalten.

| Eingeschaltete Bits an Station 5 | `S5.IW` / `MESSUNG.RAW` | `S6.QW` / `MESSUNG.VALUE` | `S9.Q0` / `MESSUNG.VALID` |
| --- | ---: | ---: | --- |
| keine | 0 | 0 | 0 / `FALSE` |
| `I10` | 1024 | 60 | 1 / `TRUE` |
| `I10`, `I11` | 3072 | 5180 | 1 / `TRUE` |
| nur `I13` | 8192 | 0 | 0 / `FALSE` |

Die simulierte Stationsansicht zeigt die Bits weiterhin und die Ein- und
Sollausgangswörter zusätzlich als ganze Zahlen von `0…65535`. Beim
Rezeptmonitor ohne bestätigtes Abbild sind keine Wortwerte abzulesen.
Das Ausgangswort ist ein simuliertes Soll, keine physische Rückmeldung.

## Syntax und Scanverhalten

- Nur das erweiterte ST-Simulatorprofil (V1/V2) kennt den qualifizierten Typ
  `STD.SCALE_U16`, ohne Beachtung der Groß-/Kleinschreibung. Die Instanz
  steht im nicht remanenten `VAR` des Hauptprogramms. Eigene POU-Definitionen
  dürfen davor stehen; innerhalb ihrer Definitionen ist der Baustein nicht
  verfügbar, auch nicht als Bibliothek. `STD`, `SCALE_U16`, `VALUE` und
  `VALID` werden nicht als Einzelbezeichner reserviert; ein eigener
  `FUNCTION_BLOCK SCALE_U16` bleibt vom qualifizierten Typ getrennt.
- Die Instanz belegt einen der insgesamt 64 FB-Plätze und muss genau einmal
  aufgerufen werden. Alle fünf benannten Pins müssen genau einmal vorkommen,
  in beliebiger Reihenfolge. `IN` akzeptiert ausschließlich ein direktes
  `S<adr>.IW` einer konfigurierten Station. Die vier Grenzen sind dezimale
  Ganzzahlliterale von 0 bis 65535 wie bei `PV`. `RAW_MIN` muss kleiner als
  `RAW_MAX` sein; andernfalls gibt es einen Compilefehler mit Zeile und
  Spalte. Die Ausgangsgrenzen dürfen gleich sein, steigen oder fallen.
- Im inklusiven Rohbereich ist `VALID = TRUE`. Mit `d = RAW_MAX - RAW_MIN`
  und `n = (RAW_MAX - RAW) * OUT_MIN + (RAW - RAW_MIN) * OUT_MAX` ergibt
  sich `VALUE = (2*n + d) // (2*d)` (Ganzzahldivision). Gerundet wird zum
  nächsten ganzen Zielwert, bei exakt `.5` zum höheren Zahlenwert, auch
  bei fallender Kennlinie. Unter- oder Überschreitung des **konfigurierten**
  Bereichs liefert `VALID = FALSE` und `VALUE = 0`, keinen Scanfehler. Ein
  ungültiges Gesamt-Abbild, etwa mit einem Wort außerhalb `0…65535`, bleibt
  dagegen ein Scanfehler.
- Erst nach dem Aufruf in Quellreihenfolge ist `Messung.VALID` in normalen
  BOOL-Ausdrücken lesbar. `Messung.VALUE` darf erst nach dem Aufruf entweder
  direkt einem vollständigen Ausgangswort zugewiesen werden
  (`S6.QW := Messung.VALUE;`) oder den `PV`-Pin eines
  [`STD.PID_U16`](PID.md) speisen. Der Regler prüft dann implizit die
  Gültigkeit genau derselben Skaliererauswertung. `.RAW` dient nur zur Beobachtung.
  Es gibt keine weiteren Wortoperatoren, Aliase, Ziele oder impliziten
  Typwandlungen für Wörter. Ein `QW`-Schreiber darf an derselben Station
  weder mit einem zweiten `QW`-Schreiber noch mit einem `Q`-Bitschreiber
  (direkt oder symbolisch) zusammentreffen, unabhängig von der Reihenfolge.
- `QW` schreibt ins temporäre Sollausgangsabbild; nur ein erfolgreicher Scan
  übernimmt es zusammen mit den lokalen Werten. Ein zwischenzeitliches STOP
  verwirft den laufenden Scan auch bei erneutem RUN; bei Scanfehlern greift
  der übliche STOP- und Nullausgangspfad. `Runtime.state()["locals"]` zeigt
  die Werte als `int` für `MESSUNG.RAW`/`MESSUNG.VALUE` und `bool` für
  `MESSUNG.VALID`, ohne zusätzliche Rundung oder boolesche Umdeutung der
  Zahlen. STOP und Scanfehler setzen sie auf `0`, `0`, `False` zurück.

## Offline-Referenzprobe mit `Runtime.scan`

Im Projektverzeichnis, ohne Server oder Geräte, mit einem vollständigen
Eingangsabbild einschließlich der in ST nicht gelesenen Stationen:

```sh
python3 -B - <<'PY'
import json
from pathlib import Path
from runtime import Runtime

project = json.loads(Path("examples/analogwert.json").read_text(encoding="utf-8"))
rt = Runtime(tuple(project["addresses"]))
rt.set_program(project["program"])
rt.set_mode("RUN")
for tick, (raw, value, valid) in enumerate([
    (0, 0, False), (1000, 0, True), (1024, 60, True),
    (3072, 5180, True), (5000, 10000, True), (8192, 0, False),
]):
    assert rt.scan({5: raw, 6: 0, 9: 0}, now_ns=tick) == {5: 0, 6: value, 9: int(valid)}
    local = rt.state()["locals"]
    assert type(local["MESSUNG.RAW"]) is int and local["MESSUNG.RAW"] == raw
    assert type(local["MESSUNG.VALUE"]) is int and local["MESSUNG.VALUE"] == value
    assert local["MESSUNG.VALID"] is valid
rt.set_mode("STOP")
local = rt.state()["locals"]
assert local["MESSUNG.RAW"] == local["MESSUNG.VALUE"] == 0
assert local["MESSUNG.VALID"] is False
PY
```

## Freigabegrenze

Keine neue HTTP-Schreib-API oder Hardwarezuordnung: Vorhandene Bit-Schalter
und offline `Runtime.scan` liefern das Eingangsabbild. [Simulator-Rezepte](REZEPTE.md)
können in einem passenden symbolischen V2-ST-Projekt nur die benannten
BOOL-Eingangsbits ändern, und zwar nur mit expliziter lokaler Freischaltung
(`--local-recipes`) und in bestätigtem **STOP** ohne Scanfehler. Das
V1-Beispiel ist selbst kein Rezeptprojekt. Keine Freigabe für
PROFIBUS-DP/DP-CLI, Live-Betrieb, Prüfstand oder Transfervorschau. Die
Wortwerte sind ausschließlich Simulationsdaten.
