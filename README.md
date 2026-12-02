# SENTINEL

SENTINEL soll einen Raspberry Pi 4 zur programmierbaren Steuerung für dezentrale Siemens-ET-200L-Stationen machen. Der Pi führt die Steuerlogik aus; die Stationen liefern digitale Eingänge und schalten Ausgänge über PROFIBUS-DP. Eine separate Siemens-CPU ist dafür nicht vorgesehen.

## Geplanter Aufbau

- **Browser:** Projektbaum, ST-Texteditor und Stationsstatus. Weitere Editoren und symbolische Variablen sind Ausbaustufen.
- **Laufzeit auf dem Pi:** Eingänge einlesen, Steuerprogramm ausführen, Ausgänge übertragen. Der Zyklus soll unabhängig vom Browser laufen.
- **Mehrere Stationen:** Jede Station erhält eine eindeutige Busadresse. Symbolische Variablen werden einer Station, einem Byte und einem Bit zugeordnet.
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
Sollausgänge auf null. Die Anzeige in ms misst die Rechenzeit eines Durchlaufs;
die Laufzeit taktet ungefähr alle 50 ms, unabhängig von geöffneten Browsern.

Der Editor unterstützt boolesche Zuweisungen mit Semikolon, Eingänge I0–I15,
Ausgänge Q0–Q15, TRUE, FALSE und NOT. Das ist **kein vollständiges IEC‑61131‑3‑ST**.
Speichern übernimmt das Programm in den Arbeitsspeicher; ein Serverneustart
verwirft Programm und Zustand. Ein Browser-Reload stoppt den Server nicht.

**Keine Hardwareanbindung:** S5 und S6 sind virtuelle Stationen. Diese Anwendung
öffnet weder serielle Schnittstellen noch PROFIBUS-Geräte. Kommunikation mit
einer realen ET 200L wurde separat am Prüfstand erprobt; das ist kein Nachweis
für die Steuerung mehrerer realer Stationen durch diese Website.
