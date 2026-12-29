# Alarme im lokalen Simulator

**Alarme** zeigt zunächst nur den Systemalarm **Scanfehler** bei fehlgeschlagenen Simulator-Ticks oder einem [Ausfall des Simulatortakts](../README.md#taktüberwachung-und-wiederanlauf). Die Anzeige gilt für den **installierten Simulatorstand** in ST, KOP, FUP und SFC, auch in STOP – nicht für den lokalen Entwurf. Sie ist unabhängig von [HMI-Bild](HMI.md), [Fehlerhistorie](FEHLERHISTORIE.md) und [Signalaufzeichnung](AUFZEICHNUNG.md). Kein LAN-, Live- oder Hardwarebetrieb, keine Anmeldung, Rollenprüfung oder Sicherheitsfunktion. Nicht über Tunnel, Proxy oder Portweiterleitung bereitstellen.

Für den **getrennten** HMI-Simulator gibt es eine eigene
[Alarm-API mit Rollenprüfung](HMI-DIENST.md#optionale-scanalarme-über-die-hmi-api).
Die hier beschriebene Engineering-API erhält dadurch keinen Zugriffsschutz.

## Einschalten und bedienen

Die Option ist standardmäßig aus. Für eine separate manuelle Bedienprobe auf demselben Rechner eine Arbeitskopie verwenden; ist Port 8080 belegt, nicht parallel starten. Im Projektverzeichnis:

```sh
probe_dir=$(mktemp -d ./alarm-demo.XXXXXX) &&
  cp examples/symbolik.json "$probe_dir/project.json" &&
  python3 -B server.py --bind 127.0.0.1 --local-alarms \
    --project "$probe_dir/project.json" --hardware-status "$probe_dir/hardware.json"
```

Im lokalen Browser `http://127.0.0.1:8080` öffnen und im Projektbaum **Alarme** wählen (vor **Fehlerhistorie**). Ein bestätigter leerer Stand meldet, dass keine Scanfehler erfasst sind. Ohne `--local-alarms` erklärt die Anzeige, dass die Option nicht angeboten wird; das ist weder eine Störung der Alarmanzeige noch ein bestätigter leerer Stand. Den Probesimulator danach mit `Ctrl+C` beenden; anschließend kann das gesamte Probeverzeichnis entfernt werden. Die Bedienprobe erzeugt absichtlich keinen Scanfehler. Für reproduzierbare Fehler und Quittierungen die isolierten Tests unten verwenden, nicht am laufenden Projekt manipulieren.

- **Aktiv/behoben** beschreibt die Störung, **offen/quittiert** die Bearbeitung. Ein fehlgeschlagener Tick (auch STOP → STOP) eröffnet ein Vorkommnis; weitere Fehler während derselben Störung erzeugen keine Duplikate. Normaler STOP, ein RUN-Befehl allein, GETs und Schreibzugriffe beheben das Vorkommnis nicht. Erst ein erfolgreicher RUN-Tick setzt es auf **behoben**. Der nächste Fehler erhält eine neue Nummer.
- Bei bestätigtem Stand **Quittieren** an genau einer offenen Zeile wählen (auch per Tab und Eingabe oder Leertaste). Die Störung darf dabei aktiv oder bereits behoben sein. Quittieren vermerkt nur die Bearbeitung: kein Einfluss auf RUN/STOP, simulierte Ein- und Ausgänge, Projekt, Sperren, Fehlermeldung, Trace oder Historie. Kein Autoquittieren, kein Wiederanlauf. Nach dem Klick ist die Quittierung gesperrt, bis ein neuer bestätigter GET vorliegt; die Liste übernimmt den quittierten Zustand nicht aus der POST-Antwort.
- Ein Vorkommnis ist durch installierte Instanz-ID und Nummer `seq` eindeutig. Die Liste zeigt die neuesten Nummern zuerst. Die bis zu drei Zeitangaben sind absolute UTC-Zeiten (Millisekunden); bei fehlender oder ungültiger Zeit steht **Datum und Uhrzeit unbekannt**. Zeiten bestimmen nicht die Reihenfolge. Der flüchtige Ring hält höchstens 32 Vorkommnisse, auch behobene oder quittierte; die Zahl verdrängter Einträge steht an der Liste. Nach Neustart oder erfolgreicher Neuinstallation eines Projekts (auch mit identischem Inhalt) beginnt ein neuer Ring mit neuer Instanz-ID. Ein fehlgeschlagener Projektwechsel lässt den alten Ring bestehen.
- Offline, bei ausgeblendeter oder verlassener Seite, abweichendem Programm, Konflikt, laufendem Schreiben, vor Steuerungs-POSTs oder bei Statusfehlern verfällt die Bestätigung. Höchstalter: 1.500 ms **ab Start des GET**; beim Klick wird die Frische auch bei verspätetem Timer erneut geprüft. Soweit noch eine Liste sichtbar ist, ist sie als zuletzt bestätigter Stand gekennzeichnet; ohne Bestätigung ist Quittieren gesperrt. Es gibt keinen zweiten Statuspoll.
- Die Fristen sind unabhängig: Die 1.500 ms begrenzen, wie alt der bestätigte Stand beim Klick sein darf. Läuft allein dieses GET-Alter danach ab, bricht das einen gültig begonnenen Quittier-POST nicht vor seiner eigenen Frist ab. Der POST hat ab seinem Start 3 s Zeit, einschließlich JSON-Auswertung.
- Läuft der Ring während der Quittierung über, kann die Zeile später fehlen, auch wenn sie vorher erfolgreich quittiert wurde. Ist die Nummer schon bei der Verarbeitung der Quittierung verdrängt, kann sie nicht mehr quittiert werden. Die POST-Antwort muss zur Zeile, Instanz und beobachteten Revision passen. Ist die Antwort unplausibel und die Zeile inzwischen verdrängt, lässt sich allein aus der Antwort nicht ableiten, ob quittiert wurde.
- Nach Abschluss, Fehler, Abbruch oder Zeitlimit kann nur ein **danach gestarteter** bestätigter GET erneut freigeben. Ein zuvor gestarteter GET zählt auch dann nicht, wenn er später eintrifft oder eine andere Instanz meldet; maßgeblich sind GET-Startnummern, nicht Zeitstempel. **Nicht bestätigt** heißt nicht zwingend **nicht ausgeführt**. Es gibt keinen automatischen Wiederholungsversuch. Zeigt der neue bestätigte Stand dieselbe Zeile noch als offen, kann sie erneut von Hand quittiert werden.

## Schnittstelle und Grenzen

Nur mit gesetzter Option und wenn gebundene Server-IP und Client-IP jeweils exakt `127.0.0.1` sind, liefert `GET /api/state` unter den bestehenden Host-/Origin-Regeln das zusätzliche oberste Feld `alarm_status`. Fehlt das Feld, steht die Option für diesen Abruf nicht zur Verfügung (auch bei älteren Servern); `null` bedeutet gestörter Alarmgeber. Sonstige Zustandsantworten bleiben unverändert. Es gibt keinen separaten Lese-Endpunkt. Ein defekter Alarmgeber wird für diese Instanz abgetrennt, nicht automatisch neu initialisiert; Fehler der Historie oder Signalaufzeichnung sind keine Scanalarme.

Der Snapshot enthält genau `version` (`1`), `project_id` (32 kleine Hexzeichen), `capacity` (`32`), `discarded`, `revision` und `alarms`. `alarms` enthält die Einträge in aufsteigender `seq`-Reihenfolge: `seq`, `kind` (`SCAN_ERROR`), `active`, `acknowledged`, `raised_ms`, `cleared_ms`, `ack_ms`. `seq` beginnt bei 1, `revision` bei 0 und steigt pro Zustandsänderung genau einmal. Zeitfelder enthalten UTC-Millisekunden oder `null`; es gibt keine Rohdiagnose im Alarmstatus.

`POST /api/alarms/ack` hat keine Query und verlangt zusätzlich einen zum Host passenden `Origin`. Der Body besteht aus höchstens 256 Bytes UTF-8-JSON (`application/json`, optional `charset=utf-8`) mit passender `Content-Length` und genau `project_id` und `seq` ohne doppelte Schlüssel; `seq` ist eine sichere positive Ganzzahl, kein Boolean. `200` bestätigt exakt `{project_id, seq, acknowledged: true, revision}` für dieses Vorkommnis. Wiederholtes Quittieren eines noch vorhandenen Eintrags ändert weder Zeit noch Revision. `400` bedeutet ungültige Anfrage, `403` nicht zugelassen, `409` falsche Instanz oder unbekannte bzw. verdrängte Nummer und `503` nicht verfügbar.

## Gleichzeitiger Abruf und Quittierung

Der Engineering-GET kopiert die Alarmzeilen zusammen mit dem Simulatorstand.
Er prüft die Kopie danach ohne Simulatorsperre. Eine zwischenzeitliche
Quittierung, Behebung oder Verdrängung erscheint erst im nächsten Abruf:
Die angezeigte Revision gehört immer zu den kopierten Zeilen. STOP,
Projektwechsel und Entzug der Freigabe können den laufenden Statusabruf
verwerfen (409). Ein Defekt der alten Kopie deaktiviert keinen neuen Ring.
Die Quittierung selbst prüft weiterhin unter der Sperre den aktuellen Stand.
Für die [separate Bedien-HMI](HMI-DIENST.md) gelten strengere Regeln,
weil ihr Abruf ein einmaliges Quittierangebot enthalten kann.

## Kontrollierter Nachweis ohne Listener oder Geräte

Im Projektverzeichnis ausführen:

```sh
python3 -B -m unittest tests.monitoring.test_alarm_store tests.monitoring.test_alarms
node --test tests/web/alarms.test.cjs
```

1. **Tick → Alarm → Quittierung → Wiederkehr:** `test_real_stop_and_run_faults_ack_before_and_after_recovery` verwendet echte Runtime-Ticks im Speicher mit kontrollierter fehlerhafter Uhr in STOP und injiziertem Auswertungsfehler in RUN. Erwartet: Revision 0 nach normalem STOP-Tick; erster Fehler `#1` aktiv/offen (Revision 1); Wiederholungsfehler, STOP und Eingabe lassen den Alarm unverändert. Erstes bzw. wiederholtes Ack: jeweils Revision 2, aktiv/quittiert, sonst gleicher Simulatorzustand einschließlich Fehlermeldung, Projekt, Trace und Historie. RUN-Befehl allein ändert den Alarm nicht; erst ein erfolgreicher RUN-Tick ergibt behoben/quittiert (Revision 3). Nächster Fehler: `#2`, aktiv/offen (Revision 4); erfolgreicher RUN-Tick und anschließendes Ack: behoben/offen (Revision 5), danach behoben/quittiert (Revision 6).
2. **Speicher und Zugang:** Die Python-Tests prüfen Ringgrenze, verdrängte Nummern, ungültige Zeiten, unabhängige Snapshots, lokale Freigabe und ungültige Bodies, gescheiterte und erfolgreiche Projektwechsel sowie getrennte Störungen von Alarmgeber, Trace und Historie. HTTP-Handler und Bind-Prüfungen laufen im Speicher, ohne Socket oder Hintergrundthread.
3. **Bedienung und Rennen:** Die Node-Tests verwenden kontrollierte Browser-APIs und u. a. die tatsächliche `web/app.js`. Einen GET starten und seine JSON-Antwort bis nach dem Ack zurückhalten: Er darf selbst mit neuer Instanz-ID nicht freigeben. Erst ein danach gestarteter GET darf das, auch bei gleicher simulierter Uhrzeit. Separat während des POST **behoben/offen, Revision 2** beobachten: Eine Antwort **quittiert, Revision 2** darf nicht als Erfolg gelten. Die Tests prüfen außerdem Ablauf vor Klick, Doppelklick, Timeout während JSON, Offline/Instanzwechsel, Fokus und den weiterlaufenden Statuspoll bei optionalem Modulfehler.

Diese Befehle belegen bei Erfolg die kontrollierten Abläufe, keinen laufenden Server-, echten Browser- oder Gerätetest. Für eine separate Sichtprobe das Panel bei 390, 820 und 1.366 px sowie per Tastatur prüfen: Text, Status und Zeilenaktion müssen lesbar bleiben; ein normaler Poll soll nicht den Fokus versetzen.
