# Tests

Die Python-Tests sind nach Aufgaben geordnet. Befehle im
[Hauptverzeichnis](../) ausführen, nicht innerhalb von `tests/`.

| Bereich | Prüfumfang |
| --- | --- |
| [core/](core/) | Runtime, Scan, STOP und Wiederanlauf |
| [languages/](languages/) | ST, Funktionsbausteine, KOP, FUP und SFC |
| [projects/](projects/) | Übernahme, Projektdateien, Versionen und RETAIN |
| [profibus/](profibus/) | Diagnose, DP-Rahmen, feste und gemischte Stationsprofile |
| [protocols/](protocols/) | Modbus TCP, MQTT und OPC UA |
| [monitoring/](monitoring/) | Alarme, Signalaufzeichnung und Zustandsanzeige |
| [native/](native/) | Python- und Rust-Vergleichstests |
| [services/](services/) | Engineering, HMI, Rollen und Dienstverhalten |
| [web/](web/) | Node.js-Tests für die Bedienoberflächen |

## Gezielte Offline-Prüfung

```sh
python3 -B -m unittest tests.core.test_runtime tests.core.test_scan_core
python3 -B -m unittest tests.services.test_engineering tests.projects.test_project
node --test tests/web/engineering-ui.test.cjs
```

Der vollständige Testlauf kann echte lokale Listener starten. Er ist
keine reine Offline-Prüfung. Weitere [Prüfbefehle](../README.md#abnahmetests)
und die [Bauanleitung für Rust](../docs/RUST.md) nennen die jeweiligen
Voraussetzungen.
