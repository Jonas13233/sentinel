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
Ausgänge Q0–Q15, TRUE, FALSE, NOT, AND, XOR, OR, Klammern und Kommentare
wie `(* Freigabe *)`. Beispiel: `S6.Q0 := S5.I0 AND NOT S6.I1;`.
Das ist **kein vollständiges IEC‑61131‑3‑ST**.
Der grafische Logik-Assistent verknüpft zwei Eingänge mit einem Gatter,
zeigt die Vorschau und fügt die daraus erzeugte Anweisung ausschließlich
dem Entwurf hinzu. Er startet keine Steuerung.

## Projektverwaltung und Neustart

Stationen haben eindeutige Adressen von 0 bis 125; die 2 ist für den Master
reserviert. Geräte und Programm werden gemeinsam in STOP gespeichert.
Eine erfolgreiche Speicherung ersetzt atomar `data/project.json` (alternativ:
`--project PFAD`). Export und Import verwenden dasselbe JSON-Format. Nach einem
Serverneustart bleibt das Projekt erhalten, der Simulator startet in STOP mit
leeren E/A-Abbildern. Ein Browser-Reload stoppt den Zyklus nicht.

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
**Hardware-Bedienseite** ist der separat laufende HTTPS-Dienst auf Port 8443
erreichbar. Er erkennt reale Stationen per PROFIBUS-Diagnose und kann am
bestätigten Prüfstand genau einen Schütztest ausführen. Editorprogramme werden
nicht automatisch auf den Bus übertragen. Details: [LIVE.md](LIVE.md).
Kein Internet-Portforwarding, kein Hardware-Autostart und keine Eignung als
sicherheitsgerichtete Steuerung. Vorgehen am Prüfstand: [PROFIBUS.md](PROFIBUS.md).

## Abnahmetests

- `python3 -m unittest -v`: Parser, E/A-Zyklen, STOP, Projektdateien,
  Konfliktbehandlung und Runner-Fehlerpfade. Mit pyprofibus 1.13 und pySerial
  im Interpreter zusätzlich DPM1 mit zwei virtuellen ET 200L auf einer
  rein emulierten seriellen Leitung (keine echten Geräte).
- `node --test logic-builder.test.cjs`: grafischer Assistent.
- Optional `node browser-smoke.cjs` mit installiertem jsdom 26 im Node-Modulpfad:
  headless DOM-Test gegen einen temporären Loopback-Server, ohne Schreibzugriff
  auf das laufende Webprojekt.
