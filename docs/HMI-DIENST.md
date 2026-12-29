# HMI-Bedienschnittstelle · nur Simulator

`hmi_service.py` führt eine **eigene** Kopie eines symbolischen V2-ST-Projekts
auf dem gemeinsamen Simulatorkern aus. Ein Schließen des Clients beendet
den Zyklus nicht. Dies ist weder Fernbedienung des Engineering-Servers
noch Zugriff auf ein laufendes Gerät. Der Dienst liest die Projektdatei
einmal, speichert keine Änderungen und startet immer in STOP mit genullten
E/A. Grafik, RETAIN, automatische Demo-Projekte und ein leerer oder
unbekannter Freigabesatz werden abgewiesen.

## Voraussetzungen und gesonderter Start

Nur für eine gesondert eingerichtete lokale Umgebung. Der Dienst ist
standardmäßig aus. Er benötigt Linux mit procfs, einen regulären Projektpfad
ohne Symlink-Endpunkt und getrennte, vertrauenswürdig verwaltete TLS-Dateien
außerhalb des Projekts. Das Serverzertifikat muss zur lokalen Adresse passen.
Einen für den Prozess lesbaren privaten Schlüssel ohne interaktive Abfrage
verwenden. Schlüssel, Zertifikate und Benutzerzuordnungen nicht veröffentlichen.
Keine Zugangsdaten in HMI- oder Projektdateien.

Die Zuordnung verwendet das Format von [sentinel/services/live_access.py](../sentinel/services/live_access.py):
UTF-8-JSON mit `version: 1` und `users` (1–64 Einträge mit `name`, `role`
und `sha256` des DER-Clientzertifikats, 64 kleine Hexzeichen). Nur eine
reguläre, nicht gruppen- oder allgemein beschreibbare Datei bis 64 KiB.
Für die Simulation eine **eigene** Zuordnung und Vertrauenskette verwenden.
Änderungen werden erst bei einem Neustart geladen.

Beispiel mit Platzhaltern für eine bereits eingerichtete Umgebung:

```sh
python3 -B hmi_service.py --project examples/symbolik.json --allow-input Start \
  --cert /PFAD/server.crt --key /PFAD/server.key \
  --client-ca /PFAD/clients.crt --users /PFAD/hmi.users.json
```

`--allow-input` ist wiederholbar; nur exakt geschriebene I-Symbole dieses
Projekts sind zulässig. Optional nutzt `--rust-scan` den lokal gebauten
[Scankern](RUST.md). Die Freigabe gilt für den **simulierten** Eingang,
auch in RUN. Sie steuert keinen Ausgang direkt. Änderungen auf der Platte
werden nicht automatisch übernommen. Bei SIGINT oder SIGTERM beendet der
Dienst die Schleife, sperrt weitere Bedienvorgänge und setzt die flüchtige
Runtime beim Schließen in STOP.

Für einen früheren Stand lassen sich [Projekt, Bild und Rezeptdatei zusammen
wiederherstellen](PROJEKTVERSIONEN.md#bedienprojekt-mit-hmi-bild-und-rezepten).
Der Dienst lädt nichts automatisch nach. Berechtigungen und Freigaben
gehören nicht zum gesicherten Bedienprojekt.

## Bedienseite im Browser

Nach dem gesonderten Start die Startseite unter `https://127.0.0.1:8444/`
aufrufen. Eine gültige lokale HTTPS-Verbindung und für die Anzeige ein
zugeordnetes Clientzertifikat sind erforderlich. Einen aktuellen Browser
mit JavaScript und `AbortSignal.timeout` verwenden. Die Seite selbst und
ihre festen Styles und Skripte enthalten keine Projekt- oder Rollenwerte.
Die Kopfleiste zeigt die letzte bestätigte Betriebsart oder **Unbekannt**.

1. Name, Rolle und Freigaben prüfen. Zum obigen Beispiel
   [symbolik.bedienung.hmi.json](../examples/symbolik.bedienung.hmi.json)
   auswählen, die Vorschau prüfen und **Bild übernehmen**. Die Datei
   bleibt lokal; ihre Übernahme lädt kein Programm in den Dienst.
2. Mit **Bedienung** oder **Leitung** bei **Startsignal** auf **EIN**
   drücken. Einen neuen Zustand abwarten: `Start` ist TRUE, **Betrieb**
   bleibt in STOP AUS. **EIN** und **AUS** setzen bleibende Vorgaben,
   keine Impulse. Zurücksetzen erfordert einen eigenen Klick auf **AUS**.
3. Als **Leitung** unter **Geladenes ST-Programm und Eingangsvorgaben**
   das Programm und alle Eingangswörter prüfen. Nur wenn beides stimmt,
   Häkchen setzen und separat **RUN starten**. Das Häkchen allein sendet
   nichts; Abwählen verwirft die Prüfung lokal. Die Prüfung bleibt über
   frische Abrufe desselben Stands erhalten, nicht bei Wechsel von
   Benutzer, Projekt, Laufkennung, Eingängen, Startrecht oder Fehlerstatus.
   Nach dem Scan und einem neuen GET zeigt **Betrieb** EIN.
4. **STOP** oben setzt das Soll-QW auf null, auch wenn noch eine andere
   Antwort aussteht. Ein bereits ausgelöster Auftrag kann vorher wirken.
   Im Beispiel bleiben `Start` TRUE und IW 1. Bei Bedarf **AUS** drücken.
   Die Auftragsmeldung ist kein Zustandsnachweis. Ein anderer berechtigter
   Client kann anschließend einen neuen Auftrag auslösen.

RUN bezieht sich immer auf das angezeigte Dienstprogramm, nicht auf die
Bilddatei. RUN und STOP sind unabhängig vom Bild verfügbar. Eingangstaster
dagegen benötigen die **Bedienansicht**, eine exakte Projektbindung und
eine Freigabe für genau dieses I-Symbol. Sie sind während einer offenen
Importvorschau gesperrt. Es gibt keinen Rückgriff auf Engineering-Routen.
Auf schmalen Bildschirmen zeigt die Bedienseite die Kacheln untereinander;
die Rasterpositionen der Datei bleiben erhalten.

Die Seite fragt im sichtbaren Tab alle 750 ms ab, höchstens eine laufende
Abfrage im normalen Betrieb. Während eines Folgeabrufs sind Eingangstaster
und RUN gesperrt, weil der GET das alte Angebot ersetzt. Das Alter des
Simulatortakts beim GET plus die Zeit seit Abrufbeginn muss unter
1.500 ms bleiben. Bei Fehler, Offline-Meldung oder Ausblenden
verfallen Anzeige und Freigabe. Der Browser kann Timer verzögern. Nach
einem POST zeigt erst der nächste gültige GET die Werte. Keine automatische
Wiederholung von Bedienaufträgen, auch nicht nach dem 3-s-Abruflimit.

## Zyklusüberwachung und Wiederanlauf

Der eigene HMI-Simulator wartet zwischen den Ticks jeweils 50 ms. Er
überwacht die Zeit seit Ende des letzten erfolgreichen Ticks (beim Start seit der
Initialisierung der Überwachung). Ein Zustandsabruf verlängert diese
Frist nicht. Geprüft wird vor und nach dem Tick, in der Annahmeschleife
auch ohne Browser und beim Lesen und Bedienen. Ab 1.500 ms oder bei
unbrauchbarer Überwachungsuhr gilt:

1. Bei Erkennung wechselt die Runtime auf STOP, nullt die simulierten
   Sollausgänge und verwirft alle Angebote. **Eingänge bleiben gesetzt.**
   Bei aktivierten Alarmen zählt der Ausfall als Scanfehler.
2. Bis zu einem erfolgreichen, rechtzeitigen STOP-Tick gibt es keine
   aktuellen Werte oder neuen Angebote (HTTP 503, `code: "CYCLE_TIMEOUT"`).
   STOP ist weiterhin ohne Rolle und Ticket anforderbar. Zeigt die Seite
   **Unbekannt**, ist das keine STOP-Bestätigung.
3. Bei Rückkehr zeigt die Seite **STOP nach Taktausfall**. Das Feld
   `watchdog: true` ergänzt `scan_error: true` bis zum neuen RUN.
   Quittieren startet nichts. Ursache und Eingangswörter prüfen, bei
   Bedarf einzelne Eingänge ausschalten. Rezepte bleiben im Fehlerzustand
   gesperrt. Nur **Leitung** kann nach erneuter Prüfung RUN starten.
   Erst ein erfolgreicher RUN-Tick beendet den aktiven Scanfehler im Alarmring.

Die Überwachung ist **prozessintern**, kein unabhängiger Hardware-Watchdog.
Sie kann weder einen hängenden Prozess noch einen Tick innerhalb der
Simulatorsperre unterbrechen. Auch STOP wartet auf diese Sperre. Ein
verspäteter Tick wird bei Rückkehr vor Freigabe des Abbilds geprüft.
Bei dauerhaftem Stillstand gibt es keine garantierte Abschaltung oder
Antwortzeit. Die Frist ist eine Prüfgrenze, keine Echtzeitgarantie.

## Rechte und API

Nur `https://127.0.0.1:8444` bzw. `https://localhost:8444` über IPv4.
TLS ab 1.2. Schreibanfragen benötigen den zum Host passenden HTTPS-Origin,
eindeutige Längenangabe und UTF-8-JSON bis 512 Bytes (nur bei der optionalen
Rezeptübernahme bis 1 MiB). Kein Weiterreichen an die allgemeine
Simulator-API, keine Projektübernahme oder Hardware-API. Weder Benutzername
noch Rolle kommen aus dem Request-JSON.

| Serverseitige Zuordnung | Zustand mit ST-Projekt lesen | Freigegebene Eingänge setzen | RUN | STOP |
|---|---|---|---|---|
| Beobachtung, Instandhaltung | ja | nein | nein | ja |
| Bedienung | ja | ja | nein | ja |
| Leitung | ja | ja | ja, aus STOP | ja |
| Keine Zuordnung bei bestehender HTTPS-Verbindung | nein | nein | nein | ja |

1. `GET /api/hmi/state` liefert `project`, `stations`, `mode`, `run_epoch`,
   `scan_error` (Boolean), `access` mit Name, Rolle, `can_run` und
   freigegebenen `inputs` sowie `ticket` (bei Leserechten allein: null).
   `cycle_age_ns` ist das Alter des Simulatortakts in Nanosekunden beim
   Erstellen der Antwort, nicht die Ausführungszeit des ST-Programms.
   Vor Versand werden Frist, Identität, Laufkennung, Modus und IW nochmals
   geprüft. Nach dieser Prüfung können weitere Änderungen eintreten.
2. Für das Beispiel mit Bedienrecht `POST /api/hmi/input` mit
   `{"ticket":"<aus dem GET>","symbol":"Start","value":true}`.
   Das IW ist jetzt 1, QW in STOP weiter 0. Der Wert bleibt bis zur
   Änderung oder zum Dienstende gesetzt, auch über STOP hinweg.
3. Als Leitung nach einem neuen GET bewusst `POST /api/hmi/run` mit
   `{"ticket":"<aus dem GET>","confirmed":true}` senden. Mit
   `confirmed:false` wird nur dieses Angebot verworfen. Nach dem nächsten
   erfolgreichen Scan ist im Beispiel auch QW 1. Bei `scan_error:true`
   erst die Ursache prüfen; nur ein ausdrückliches RUN startet neu.
4. Zum Ausschalten des simulierten Eingangs mit frischem Angebot
   `value:false` setzen. Das Soll-QW folgt erst im nächsten Scan.
   `POST /api/hmi/stop` mit `{}` setzt sofort unter der Simulatorsperre
   STOP und QW 0. Der Aufruf benötigt kein Ticket und keine Rollenprüfung.
   Ohne zustande gekommene HTTPS-Verbindung ist auch dieser Weg nicht
   verfügbar. Er ist kein Not-Halt.

Jeder GET ersetzt das vorherige Angebot derselben Identität, auch in
anderen Tabs. Ein Angebot ist einmal verwendbar und muss bei der
serverseitigen Prüfung jünger als 1.500 ms sein. Identität, Gültigkeit,
Laufkennung, Modus und alle Eingangswörter werden geprüft. Jede angenommene
Eingabe, Rezeptübernahme, Quittierung, RUN und STOP verwerfen alle offenen Angebote. Ein Scanfehler
wechselt die STOP-Generation. Bei Ablehnung (400 ungültige Daten,
403 fehlendes Recht, 409 überholter Stand), bei 503 (Dienstende,
Störung oder unbestätigter Auftrag) oder bei unklarer Antwort erneut
lesen und prüfen, nicht automatisch wiederholen.
Eingangsvorgabe und Sollausgang sind kein gemeinsamer Scanbeleg.

### Veraltete Antworten und unbestätigte Aufträge

Der Dienst prüft nach JSON-Kodierung **und Aufbau der HTTP-Header**,
bevor er die gepufferte Antwort zum Schreiben freigibt. Bei einem GET
verwirft er den gesamten alten Stand, einschließlich aller Tickets, wenn
der Bezug zum Takt, zur Identität oder zum Angebot nicht mehr gilt.
Beispiel: Bei S5.IW/QW 1/1 läuft die Taktfrist während der Vorbereitung
ab. Statt 200 mit RUN kommt 503 mit `CYCLE_TIMEOUT`; intern gilt STOP 1/0.

Ein zweiter Abruf derselben Person, ein verbrauchtes Angebot oder ein
geänderter Alarmring, Eintragssatz oder Revisionsstand kann den ersten GET
mit 409 beenden. Das gilt auch bei Quittierung durch andere Benutzer
während eines reinen Beobachterabrufs. Die Seite verwirft die Anzeige
bis zum nächsten gültigen Abruf. Ein neueres Angebot bleibt erhalten.

**Nach RUN, STOP oder Rezeptübernahme:** Eine erfolgreiche Antwort
bestätigt den Auftrag, nicht den fortdauernden Betrieb. Hat z. B. eine
andere Person nach STOP schon wieder RUN gestartet, wird die überholte
STOP-Antwort durch **503** ersetzt: „Aktion eventuell ausgeführt.
Simulatorzustand neu abrufen.“ Auch STOP → RUN → STOP entwertet die erste
Bestätigung. Der STOP-Befehl selbst bleibt unabhängig von Takt und Rolle.
Bei RUN und Rezepten zählen zusätzlich die Taktfrist und die zeitliche
Gültigkeit der Identität, bei Rezepten auch die neue Laufkennung.

Bei **nicht bestätigt** den neu abgerufenen Zustand prüfen. Den Auftrag
nicht automatisch wiederholen oder als abgelehnt verbuchen. Eingabe- und
Quittierantworten melden nur die jeweilige Änderung, keinen Betriebsmodus.
Prüfung und Übertragung sind nicht atomar. Ein bereits begonnenes Schreiben
kann noch den vorherigen Stand übermitteln. Jeder POST wird separat geprüft.

Speichertest: `python3 -B -m unittest tests.monitoring.test_ring_poll tests.services.test_hmi_service`.

## Optionale BOOL-Rezepte über die HMI-API

`--local-recipes` beim Start von **hmi_service.py** erlaubt **Bedienung**
und **Leitung** die gemeinsame Übernahme aller benannten simulierten
Eingänge. Jedes I-Symbol muss ausdrücklich per `--allow-input` freigegeben
sein, sonst scheitert der Start vor dem Öffnen des Dienstes. Ohne Option
fehlen die Rezeptfelder und `/api/hmi/recipe` ist nicht verfügbar (404).
Diese Option ist unabhängig vom [Engineering-Simulator](REZEPTE.md).

### Rezepte auf der Bedienseite

1. Beim Beispielstart mit `examples/symbolik.json` zusätzlich
   `--local-recipes` angeben. Unter **Rezepte** die Datei
   [symbolik.recipes.json](../examples/symbolik.recipes.json) auswählen,
   prüfen und **Datei lokal übernehmen**. Dafür ist kein HMI-Bild nötig.
   Import, Bearbeitung und Download bleiben lokal, auch ohne Freischaltung.
   „ST-Entwurf“ meint hier das vom Dienst geladene Projekt.
2. In STOP **Startsignal** wählen und **Übernahme vorprüfen**.
   Für das unveränderte Startbild muss bei Start (S5.I0) **FALSE → TRUE**
   stehen. Alle Zeilen prüfen. Erst **Im Simulator übernehmen** sendet
   die Werte. Die Bestätigung ist kein aktueller Messwert: nach dem
   nächsten Abruf unter **Geladenes ST-Programm und Eingangsvorgaben**
   das IW kontrollieren. RUN erfordert eine neue, getrennte Prüfung.
3. Die Vorschau bleibt über aufeinanderfolgende frische Abrufe erhalten,
   solange Person, Rolle, Freigabe, Projekt, STOP-Epoche und Eingangsbild
   gleich bleiben. Beim Abruf ist die Übernahme kurz gesperrt. Ab 1.500 ms
   ohne frischen Stand verfällt die Vorschau. Die Seite verwirft Abrufe
   aus den letzten 32 hier durch Rezeptbestätigungen abgelösten Epochen.
4. Pro Benutzer nur einen Tab verwenden: Ein weiterer Abruf ersetzt das
   Angebot auch bei gleichem IW. Bei Konflikt (409) andere Tabs schließen,
   neu lesen und erneut vorprüfen. Bei unklarer Antwort oder gleichzeitigem
   STOP kann die Übernahme schon erfolgt sein. STOP bleibt bedienbar,
   macht aber **keine Eingangsänderung rückgängig**.

### Ablauf der Rezeptanfrage

1. `GET /api/hmi/state` liefert zusätzlich `access.can_recipe` und
   `recipe_token`. Nur bei passender Rolle in STOP ohne Scanfehler ist das
   Recht aktiv und das Angebot nicht null. Das normale Eingabeticket und
   das Quittierangebot sind hierfür nicht gültig.
2. Projekt und alle Werte vorab prüfen. Der HMI-Dienst empfängt keine
   Rezeptdatei und vergibt keine Rechte anhand eines Rezeptnamens. Für
   **Startsignal** aus [symbolik.recipes.json](../examples/symbolik.recipes.json)
   entspricht der Wertesatz `[{"name":"Start","value":true}]`.
3. Nur nach bewusster Bestätigung `POST /api/hmi/recipe` mit exakt sechs
   Feldern senden: `confirmed: true`, `expected` (vollständiges `project`
   aus dem GET), `run_epoch`, `recipe_token`, `inputs` (alle
   `{"address":5,"inputs":0}`-Zeilen des GET ohne Ausgänge in Stationsreihenfolge)
   und `values` (alle I-Symbole mit BOOL-Werten in Projektreihenfolge).
   Die übrigen Daten müssen zu demselben frischen GET gehören. Kein
   automatisches Wiederholen, auch nicht bei verweigerter oder unklarer Antwort.
4. Die Bestätigung gilt unter 1.500 ms. Der Server prüft Identität,
   Frist und Dienstende nochmals unmittelbar vor dem Austausch des
   Eingangsabbilds. Er übernimmt alle Werte zusammen oder keinen. Nicht
   benannte Bits, Sollausgänge und Alarmbearbeitung bleiben unverändert.
   Erfolg (200) meldet `accepted: true`, `mode: "STOP"` und eine neue
   `run_epoch`, auch bei unveränderten Werten. Danach neu lesen: im
   Beispiel IW 1, QW 0. Erst ein separat bestätigter RUN mit erfolgreichem
   Scan ergibt QW 1. In STOP setzt **Ruhe** das IW wieder auf 0.

## Optionale Scanalarme über die HMI-API

`--local-alarms` beim Start von **hmi_service.py** aktiviert einen eigenen,
flüchtigen [Alarmring](ALARME.md) für genau diese Simulatorinstanz. Er ist
vom Engineering-Dienst unabhängig. Ohne Option fehlen die folgenden
Zusatzfelder und `/api/hmi/ack` ist nicht verfügbar (404).

Alle vier zugeordneten Rollen dürfen die Alarme sehen. Nur **Instandhaltung**
und **Leitung** dürfen quittieren. Instandhaltung erhält dadurch weder ein
Eingabe- noch ein RUN-Recht; Bedienung darf zwar Eingänge setzen, aber
nicht quittieren. Diese Trennung prüft der Server für jede Anfrage.

### Auf der Bedienseite

Unter **Scanalarme** steht der Zustand des Dienstes, unabhängig vom
geladenen HMI-Bild. Die Liste zeigt bis zu 32 Vorkommnisse mit Nummer und
UTC-Zeiten, neueste zuerst. **Aktiv/behoben** bezeichnet die Störung,
**offen/quittiert** die Bearbeitung. Eine fehlende Freischaltung, eine
gestörte Anzeige und eine bestätigte leere Liste sind verschiedene Zustände.

Bei einer offenen Zeile **Quittieren** wählen. Während eines Folgeabrufs,
bei abgelaufenem Stand oder fehlendem Recht ist die Aktion gesperrt. Die
Anzeige verwendet den normalen HMI-Abruf, keinen zweiten Poll. Die
Quittierantwort bestätigt nur den Auftrag; erst ein dazu passender neuer
Abruf zeigt die Liste wieder. Nach einem Dienstneustart kann dieselbe
Nummer ein anderes Vorkommnis bezeichnen. Die Bestätigung der alten
Instanz gilt dann nicht mehr.

**STOP** bleibt auch bei laufender Quittierung erreichbar. Ein bereits
verarbeiteter Auftrag kann gewirkt haben. Den neuen Stand prüfen, nicht
blind erneut quittieren. Eine aktive, quittierte Störung kann weiter
bestehen. Die Ursache vor einem gesonderten RUN prüfen.

### Ablauf für API-Clients

1. `GET /api/hmi/state` liefert zusätzlich `alarm_status` (Format wie im
   [Alarmring](ALARME.md#schnittstelle-und-grenzen)), `access.can_ack` und
   `ack_ticket`. Bei gestörtem Alarmgeber ist `alarm_status: null`, nicht
   „kein Alarm“. Nur bei Quittierrecht und mindestens einem offenen
   Vorkommnis ist `ack_ticket` ein eigenes, vom Bedienticket getrenntes
   Angebot. Es gilt für genau diese Alarminstanz und Revision.
2. Eine noch offene Zeile wählen. Für die erste Störung in Revision 1:
   `POST /api/hmi/ack` mit
   `{"ticket":"<ack_ticket>","project_id":"<alarm_status.project_id>","revision":1,"seq":1}`.
   Alle vier Felder aus demselben GET verwenden. Kein Aufruf von
   `/api/alarms/ack`: Diese Engineering-Route gibt es hier nicht.
3. Erfolg (200) bestätigt `project_id`, `seq`, `acknowledged: true` und
   die um eins erhöhte `revision`. Danach neu lesen. Ein neuer GET
   derselben Person ersetzt ihre Angebote, die Nutzung eines passenden
   Tickets verbraucht sie zusammen. Die Frist von unter 1.500 ms gilt auch hier.
   Eine andere Revision, bereits quittierte oder verdrängte Nummer oder
   ein überholter Stand ergeben 409, fehlendes Recht 403, ein gestörter
   Alarmgeber beim Quittieren 503. Keine automatische Wiederholung.

Quittieren markiert nur die Bearbeitung, auch bei noch aktiver Störung.
Es behebt keinen Scanfehler und bewirkt keinen Neustart. Erst ein
erfolgreicher RUN-Tick beendet die Störung. Auch behobene, noch offene
Vorkommnisse lassen sich einzeln quittieren. Der Ring ist kein dauerhaftes
Protokoll darüber, welche Person quittiert hat.

## Offline prüfen

```sh
python3 -B -m unittest tests.services.test_hmi_service tests.services.test_live_access tests.services.test_engineering tests.projects.test_retain_service tests.monitoring.test_alarm_store tests.monitoring.test_alarms tests.services.test_recipes
node --test --test-concurrency=1 tests/web/hmi-model.test.cjs tests/web/hmi-panel.test.cjs tests/web/hmi-operator.test.cjs tests/web/alarms.test.cjs tests/web/recipe*.test.cjs
```

Die Tests verwenden Speicheranfragen, künstliche TLS-Identitäten und
einen ersetzten Listener. Sie prüfen keine Zertifikatsinstallation,
Browser-Zertifikatsauswahl, echte HTTPS-Erreichbarkeit, Echtzeit oder
physische Funktionen.
