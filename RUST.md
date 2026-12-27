# Rust-Scankern für den Simulator

Der Simulator kann größere BOOL-Programme in Rust auswerten, auch mit
Merkern, flachen STRUCTs und VAR RETAIN.
Der Parser bleibt derselbe: Er übersetzt das Programm beim Laden in begrenzte
BOOL-Anweisungen. Der Simulator wählt im STOP für jedes neue Projekt genau
eine Auswertung. Pro RUN-Scan gibt es höchstens einen Aufruf der Bibliothek,
nicht einen pro Kontakt oder Zuweisung. Der Browser, der Live-Prüfstand und
der PROFIBUS-Runner laden sie nicht.

## Bauen und prüfen

Nur im vertrauenswürdigen, vor fremden Schreibzugriffen geschützten
Quellverzeichnis bauen. Die Bibliothek führt nativen Code im Simulatorprozess
aus. Weder aus Projektdateien übernehmen noch eine fremde Binärdatei einsetzen.
Für das Zielsystem selbst bauen; die x86-64-Bibliothek läuft nicht auf ARM.
Bei geändertem Quellstand neu bauen, **nicht im laufenden Betrieb ersetzen**.
Die Bibliothek muss jetzt beide Einstiegspunkte (ABI v1 und v2) enthalten.
Linux, Rust mit Edition 2021 und ein lokaler Linker genügen; kein Cargo-Download.

    rustc --edition=2021 -D warnings -O --crate-type cdylib scan_kernel.rs -o libsentinel_scan.so
    python3 -B -m unittest -v test_rust_scan
    python3 -B bench_rust_scan.py

Die Tests verwenden simulierte HTTP-Handler ohne Listener. Ohne Bibliothek
überspringen sie die nativen Fälle. Die Rust-Grenztests separat starten:

    (d=$(mktemp -d) || exit 1; trap 'rm -rf -- "$d"' EXIT
     rustc --edition=2021 -D warnings --test scan_kernel.rs -o "$d/test" && "$d/test")

Der **Simulatorstart** (anders als die Tests mit HTTP-Listener):

    python3 server.py --rust-scan

Ohne Option bleibt Python aktiv. Bei fehlender Bibliothek oder fehlendem
Einstiegspunkt bricht der angeforderte Start vor dem Listener ab.
Die Startmeldung bestätigt nur das Laden. Mit der Option verlangt jeder RUN
den passenden Projektstand und die aktuelle RUN-Epoche. STOP bleibt unabhängig.

## Was pro Scan passiert

- Direkte und symbolische Eingänge, Konstanten, NOT, AND, XOR, OR und
  Bitzuweisungen nutzen ab `32 + 3 × Stationszahl` Schritten Rust. Jede
  Zuweisung zählt zusätzlich zu den Operanden und Operatoren einen Schritt.
  Die Schwelle ist eine Heuristik für Kopier- und Aufrufkosten.
- Reine BOOL-Merker einschließlich STRUCT-Feldern und RETAIN erhöhen die
  Schwelle um `16 + Anzahl der Merker`. Rust arbeitet pro Scan auf einer Kopie
  mit bis zu 256 BOOL-Werten. Ein Lesezugriff sieht frühere Zuweisungen
  desselben Scans. Erst nach der abschließenden Modusprüfung übernimmt die
  Runtime Merker und Ausgangsbild zusammen. STOP setzt flüchtige Werte auf
  den Initialwert und erhält nur die bereits übernommenen RETAIN-Werte.
  Checkpoint und Wiederherstellung bleiben in Python, unverändertes Dateiformat.
- Kleinere Programme, Bausteine und grafische Programme laufen in Python.
  Ein Projektwechsel verwirft den bisherigen Code. Direkte Runtime-Nutzer
  müssen Änderungen und Scans wie bisher extern synchronisieren.
- Python prüft Eingänge und Zeit. Rust rechnet mit separaten Puffern, höchstens
  125 Stationen, 65.536 Schritten und 256 Schritten pro Ausdruck. Der letzte
  Schreibzugriff pro Bit gewinnt. Nur vollständige Ergebnisse werden kopiert.
  Der Simulator prüft Modus und STOP-Generation vor der Übernahme.
  Ein Fehlercode der Bibliothek führt zu Scanfehler und STOP, nicht zur
  erneuten Ausführung in Python. Ein Prozessabsturz wird dadurch nicht abgefangen.

## Vergleich auf dem Entwicklungsrechner

`bench_rust_scan.py` vergleicht vor der Messung 256 Eingangsabbilder je Fall.
Es misst den vollständigen Aufruf von `Runtime.scan` inklusive Abbildkopien
und Sprachwechsel, ohne Übersetzung, Bus, HTTP oder Wartezeit des Simulators.
Median aus sechs Messblöcken mit wechselnder Reihenfolge, mindestens 512
Scans pro Block. Beispiel: Linux x86-64, Python 3.14.10, rustc 1.100.1, -O.
Jede Zeile verwendet unterschiedliche Zielbits für die gemischten Ausdrücke.

| Stationen | Zuweisungen | Python µs/Scan | Rust erzwungen µs/Scan |
|---:|---:|---:|---:|
| 2 | 1 | 2,27 | 2,65 |
| 2 | 16 | 16,52 | 2,86 |
| 4 | 64 | 63,69 | 4,20 |
| 16 | 256 | 248,03 | 9,93 |
| 64 | 1024 | 986,59 | 32,65 |

Der zweite Teil prüft die tatsächliche automatische Auswahl mit direkten
Bitkopien bei 1, 2, 8, 32 und 125 Stationen knapp unter und an der Schwelle.
Mit zwei Stationen blieben 18 Bitkopien bei Python, 19 liefen in Rust
(4,71 gegenüber 2,72 µs).

Im dritten Teil berechnet eine Station eine Merkerkette mit Rückführung,
VAR RETAIN und einer zusätzlichen Bit-Ausgabe. Vor der Zeitmessung vergleicht
das Skript auch alle RETAIN-Werte. Bei einem und acht Merkern blieb Python
aktiv. 16 Merker benötigten 13,58 µs in Python und 3,77 µs in Rust, 256 Merker
192,42 bzw. 13,84 µs. Die Messung enthält keine Checkpoint-Dateizugriffe.

Das ist keine garantierte Beschleunigung, keine Messung auf dem Pi und kein
Nachweis einer kürzeren PROFIBUS-Zykluszeit.
