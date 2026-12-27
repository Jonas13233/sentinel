# Rust-Scankern für den Simulator

Der Simulator kann größere zustandslose ST-Programme in Rust auswerten.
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
- Kleinere Programme, VAR, Bausteine und grafische Programme laufen in Python.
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
| 2 | 1 | 2,25 | 2,61 |
| 2 | 16 | 16,58 | 2,87 |
| 4 | 64 | 61,91 | 4,03 |
| 16 | 256 | 245,81 | 9,34 |
| 64 | 1024 | 984,62 | 28,95 |

Der zweite Teil prüft die tatsächliche automatische Auswahl mit direkten
Bitkopien bei 1, 2, 8, 32 und 125 Stationen knapp unter und an der Schwelle.
Mit zwei Stationen blieben 18 Bitkopien bei Python, 19 liefen in Rust
(4,64 gegenüber 2,70 µs). Das ist keine garantierte Beschleunigung, keine
Messung auf dem Pi und kein Nachweis einer kürzeren PROFIBUS-Zykluszeit.
