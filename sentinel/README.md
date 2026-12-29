# Python-Bausteine von SENTINEL

Die Programme im [Hauptverzeichnis](../) nutzen dieses Paket gemeinsam.
Beim Kopieren des Projekts gehört `sentinel/` deshalb immer dazu. Die
Python-Dateien hier sind Module, keine eigenständigen Startprogramme.

| Bereich | Was finde ich dort? |
| --- | --- |
| [languages/](languages/) | ST-Bausteine, Bibliotheken, Analogwerte, PID, KOP, FUP und SFC |
| [native/](native/) | Python-Anbindung an die [Rust-Quellen](../rust/), darunter [RustScan](native/rust_scan.py) |
| [profibus/](profibus/) | Buskommunikation, Diagnose, Prüfläufe, Startschutz und lokale Standansicht |
| [protocols/](protocols/) | Modbus TCP, MQTT und OPC UA |
| [projects/](projects/) | Projektdateien, RETAIN, Übersetzung für den Prüfstand und STOP-Konsole |
| [monitoring/](monitoring/) | Signalaufzeichnung, Ereignisse und Alarme |
| [services/](services/) | Zugriffsrechte, Wiederanlaufsperren und Konsolenausgabe |

## Einstiegspunkte im Hauptverzeichnis

- [Gemeinsamer Laufzeitkern](../runtime.py) und [Engineering-Simulator](../server.py)
- [Zyklischer Speicherlauf ohne Browser für ST, KOP, FUP und SFC](../st_cycle.py)
- [Lokaler Projektkanal mit STOP-Übernahme, Vergleich und RAM-Start](../cycle_transfer.py)
- [Symbolisches V2-ST mit gemischtem E/A-Abbild im Speicher](../mapped_cycle.py)
- [Einzelne Mischbilder mit Zeitstempeln am V2-ST-Original](monitoring/mapped_series.py)
- [HMI-Bedienung](../hmi_service.py) und [separater Live-Prüfstand](../live_service.py)
- [Projektversionen](../project_versions.py) und [lokaler Projektkanal](../profile_transfer.py)
- [Profilprüfung](../dp_profile.py), [Kanalübersetzung](../profile_map.py),
  [Verlaufsprüfung](../profile_replay.py) und [SFC-Probe](../sfc_profile.py)
- [Runner-Vorschau](../runner_preview.py), [Runner-Konsole](../runner_service.py)
  und [DP-Runner](../dp_runner.py)
- [Typabgleich](../dp_identify.py), [Mischprofil-Prüflauf](../dp_shadow.py)
  und [passiver Standvergleich](../shadow_status.py)

Für den Betrieb gelten die Freigabegrenzen der [Handbücher](../docs/).
Die Dienstvorlagen liegen unter [deploy/](../deploy/). Die optionale
`libsentinel_scan.so` und der lokale Sender `sentinel-v2-send` gehören
weiter ins Hauptverzeichnis, nicht in das Python-Paket.
