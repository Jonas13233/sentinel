# SENTINEL

SENTINEL soll einen Raspberry Pi 4 zur programmierbaren Steuerung für dezentrale Siemens-ET-200L-Stationen machen. Der Pi führt die Steuerlogik aus; die Stationen liefern digitale Eingänge und schalten Ausgänge über PROFIBUS-DP. Eine separate Siemens-CPU ist dafür nicht vorgesehen.

## Geplanter Aufbau

- **Browser:** Projektbaum für Geräte, E/A-Zuordnung, Variablen und Programmbausteine. Programme sollen sich im Browser bearbeiten und zunächst ohne Hardware testen lassen. Die erste Editorsprache ist noch offen.
- **Laufzeit auf dem Pi:** Eingänge einlesen, Steuerprogramm ausführen, Ausgänge übertragen. Der Zyklus soll unabhängig vom Browser laufen.
- **Mehrere Stationen:** Jede Station erhält eine eindeutige Busadresse. Symbolische Variablen werden einer Station, einem Byte und einem Bit zugeordnet.
- **Diagnose:** RUN/STOP, Zykluszeit und Busstatus je Station anzeigen. Ein befohlener Ausgangswert ist keine physische Rückmeldung eines Aktors.

## Stand

Dieses Repository enthält zunächst nur den Projektentwurf, keinen Webserver und keine SPS-Laufzeit. Am separaten Prüfstand wurde der Datenaustausch mit einer einzelnen ET 200L bereits erprobt. Der nächste Entwicklungsschritt ist ein simulierter E/A-Zyklus, damit Editor und Statusanzeige ohne angeschlossene Ausgänge getestet werden können.
