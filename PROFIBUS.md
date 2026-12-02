# ET 200L am Prüfstand

Der Browser bearbeitet das **Simulationsprojekt**. Reale E/A haben einen
eigenen, lokal gestarteten Prozess. RUN/STOP im Browser startet oder stoppt
**keinen** Hardwarelauf. Es gibt keine Web-Route zum Schalten realer Ausgänge.

## Voraussetzungen

- Isolierter Prüfstand mit genau einem Master (Adresse 2), 19 200 Baud, 8E1.
- Unterstützt ist der ET‑200L‑Typ mit Identnummer 0x0017, Konfiguration
  21 11 und fünf User-Parameterbytes 00. Jede Station braucht eine **eigene**
  Adresse (Projektliste, Drehschalter und tatsächliche Verdrahtung abgleichen).
- PROFIBUS-Abschluss an den Segmentenden; separat versorgte Lastgruppen.
  Vor Tests Aktoren und Lastkreise trennen. Physische Abschaltung muss
  unabhängig von Pi, Browser und Bus möglich sein.
- Der Pi benötigt pyprofibus **1.13**, pySerial und Zugriff auf den
  bestätigten seriellen Adapter. Auf dem bisherigen Prüfstand ist die Umgebung
  unter `/home/a/ET200L-PROFIBUS/.venv` installiert. Keine zwei Masterprozesse
  gleichzeitig auf denselben Adapter starten.

## Ablauf

1. Stationsliste und Programm zunächst in der Web-IDE simulieren. STOP, speichern,
   als JSON exportieren. Eine **lokale, geprüfte Kopie** außerhalb des vom
   Webserver beschriebenen Projektpfads verwenden. Vor hardwarewirksamen
   Läufen Adressen, Programm und Verbraucher am Prüfstand erneut abgleichen.
2. Der erste Buslauf sendet **nur Nullwerte**. Das ist kein passiver Mitschnitt:
   Stationen werden parametriert, gegebenenfalls zuvor aktive Ausgänge abgeschaltet.
   Beispiel im Projektverzeichnis, mit explizitem Projekt und Gerätepfad:

       mkdir -p data
       /home/a/ET200L-PROFIBUS/.venv/bin/python dp_runner.py /pfad/zur/geprueften-kopie.json \
         --port /dev/serial/by-id/DEIN_ADAPTER --duration 5 --status-file data/hardware.json

3. Die Hardwarediagnose im Browser zeigt nur zeitnahe Statusmeldungen dieses
   Prozesses: Eingangsabbild und **befohlene**, nicht elektrisch gemessene Ausgänge.
   Ein fehlender oder veralteter Status ist kein Nachweis stromloser Klemmen.
4. Nur für eine einzelne Station am freigegebenen, überwachten Prüfstand: Der lokale CLI-Schalter
   `--enable-outputs` erlaubt dem geprüften Programm, reale Ausgänge zu setzen.
   Im realen Mehrstationenbetrieb ist aktuell **nur der Nullbetrieb freigegeben**.
   Grund: Die unadressierten PROFIBUS-Kurzquittungen im Anlauf und die
   Fehlerabschaltung sind mit mehreren virtuellen Teilnehmern, aber noch
   nicht mit zwei physischen Geräten am gleichen Bus verifiziert.
   Keine automatische Freigabe, kein Hardware-Autostart. Läufe sind auf
   1–60 Sekunden begrenzt. Ctrl+C fordert die Nullphase an. Bei Leitungsbruch
   kann der Pi keinen Nulltransfer garantieren; der Gerätewatchdog ersetzt
   keine unabhängige Sicherheitsabschaltung.

## Was ist geprüft?

Der Mehrstationsablauf ist ein Software-Prüfstand, keine abgenommene
Maschinensteuerung. Reale Erprobung im Vorgängerprojekt: eine Station mit
Adresse 5 und betätigtem Ausgang 1. Gleichzeitiger Betrieb mit mehreren
**physischen** ET 200L ist noch am isolierten Aufbau zu bestätigen.
