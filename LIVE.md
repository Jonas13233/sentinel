# Hardware-Bedienseite (Prüfstand)

Der HTTP-Simulator auf Port 8080 und die TLS-Bedienseite auf 8443 sind getrennte Dienste. Nur der Live-Dienst greift auf den konfigurierten seriellen Adapter zu. Bei eingerichtetem Dienst starten periodisch ausschließlich **Diagnoseanfragen**, nicht die Parametrierung, Ausgänge oder Programme. Nach dem Scan folgt eine Pause von 30 Sekunden. Angezeigt werden die zuletzt bestätigten PROFIBUS-Adressen und Typkennungen, keine elektrische Rückmeldung für alle Kanäle. Keine Adressvergabe und keine Erkennung von doppelt belegten Adressen garantiert. Masteradresse 0 muss frei sein.

## Bedienung

1. Über den Link im Simulator oder direkt per HTTPS zur IP des Pi auf Port 8443 wechseln. Beim selbstsignierten Zertifikat den SHA-256-Fingerabdruck **am Pi** vergleichen: `openssl x509 -in ~/.config/sentinel/live.crt -noout -fingerprint -sha256`. Keine Router-Portfreigabe einrichten.
2. Der aktuelle Prüfpfad ist fest: S2 (Kennung 0x0017) erster Ausgang Q0 → Schütz → S3 (Kennung 0x0015) zweiter Eingang I1. S1 mit Kennung 0x0017 ist zusätzlich zulässig. Keine frei wählbaren Hardware-Adressen oder Bitmasken. Beim Parametrieren und Schalten wird **das gesamte Ausgangsabbild von S2** geschrieben; alle anderen Bits bleiben null. S3.I0 muss beim Start aus sein.
3. Einziger Master, Schütz-Lastkreise getrennt, keine anderen angeschlossenen Verbraucher an S2, unabhängige physische Abschaltung in Reichweite. Es gibt keine Anmeldung: Jeder mit Netzwerkzugriff kann das Hardwareprogramm starten und stoppen. Nur im vertrauenswürdigen Heimnetz betreiben, ohne Portweiterleitung. Programm prüfen und Start vor Ort bestätigen.
4. Bei regulärem Ablauf verifiziert der Pi das Öffnen des Hilfskontakts nach AUS. Auf STOP wird die Nullphase angefordert. Der Gerätewatchdog ist auf eine Sekunde parametriert. Busfehler, Betriebssystempausen und klebende Kontakte können eine bestätigte Abschaltung verhindern; ein Softwarestopp ersetzt keinen Not-Halt. Bei unklarem AUS physisch abschalten. Nach einem Fehler oder unsauberen Abbruch bleibt die Freigabe über Neustarts hinweg gesperrt. Kein automatischer Wiederanlauf. Nach Behebung der Ursache am Prüfstand „Sperre zurücksetzen“ bestätigen. Der Pi prüft die Stationsidentitäten und liest S3.I0 und S3.I1 mehrfach; beide müssen stabil AUS sein. Der Reset schreibt keine Ausgänge und startet kein Programm. Danach den nächsten Diagnosescan abwarten.

## Hardware im Browser programmieren

Auf Port 8443 im Feld **ST-Programm für die reale Hardware** schreiben, z. B.
`S2.Q0 := S3.I0;`. **Programm auf Hardware starten** überträgt nach Bestätigung
genau diesen Stand. Der Pi kompiliert vor dem Buszugriff; falsche Adressen oder Syntax
werden abgelehnt. Kein Python, kein Shellcode: eine boolesche ST-Zuweisung an S2.Q0,
mit S3.I0, S3.I1, TRUE/FALSE, NOT, AND, XOR, OR und Klammern.
Ein Editorentwurf wird nach Möglichkeit nur im selben Browser wiederhergestellt.
**Offline-Prüfstandsentwurf:** Im Simulator ordnet man die verwendeten Kanäle
von Hand zu. Beispielsweise wird aus `Start` (`S5.I0`) → `S3.I0` und
`Lampe` (`S5.Q0`) → `S2.Q0` in [`examples/symbolik.json`](examples/symbolik.json)
die Ziellogik `S2.Q0 := S3.I0;`. Die Simulator-API `POST /api/bench-preview`
prüft die Ziellogik und liefert die Wahrheitstabelle für Schalter und
Hilfskontakt. Die Simulator-UI warnt, wenn das Schütz-Soll bereits bei Schalter
AUS und offenem Hilfskontakt EIN ist. Die Bestätigung von Zuordnung, Ziel-ST
und Tabelle schaltet nur den Download von `sentinel-pruefstand-entwurf.json` frei.
[Simulator-Ablauf und Prüfbefehle](README.md#offline-prüfstandsentwurf-ausprobieren).

**Simulator-Export als ST-Entwurf laden (JSON)** übernimmt nur den ST-Text
in den separaten Live-Editor. Ein gewöhnlicher Simulator-Export wird dabei
nicht umadressiert. Vorschau, Bestätigung, Download und Import sind keine
Freigabe oder Inbetriebnahme. Sie schalten nichts, übertragen kein Programm
an die Steuerung und vergleichen nichts mit einem laufenden Programm.

Ruhelage vor RUN: Schalter AUS, Hilfskontakt offen. Danach liest der Pi S3,
wertet den Ausdruck aus und schreibt das Ausgangsabbild von S2 zyklisch.
Auch konstantes TRUE kann sofort anziehen. Die Anzeige trennt Sollwert und
Hilfskontakt. Der Pi führt das Programm ohne Browser bis STOP oder Fehler weiter.
Bei STOP fordert er AUS an und prüft den Kontakt. Ein dauerhafter EIN-Befehl
hat im Web-Programmbetrieb kein Zeitlimit. Rückmeldeprüfung, Zyklusüberwachung
und Gerätewatchdog bleiben aktiv.
**Schließen des Tabs ist kein STOP.** AUS wird ohne absichtliche Verzögerung angefordert.
Es gibt keine feste Wiedereinschaltzeit. Nach AUS muss S3.I1 in zwei aufeinanderfolgenden
Abtastungen offen sein. Dann zählt der aktuelle Programmwert; kurze EIN-Wünsche werden
nicht zum späteren Schalten gespeichert. Schnelle Schalterwechsel
sperren das Programm nicht; Rückmeldefehler und verspätete Zyklen weiterhin schon.

Im RUN wartet eine HTTP-Anfrage auf den nächsten erfassten Zustandswechsel
(max. 800 ms bei Stillstand; höchstens vier wartende Clients). Ohne diese Funktion
im Dienst fragt die Seite im RUN alle 200 ms ab. Keine Anfragen im Hintergrundtab
nach Abschluss der laufenden Anfrage; die Steuerung läuft unabhängig davon weiter.
Angezeigt werden der letzte Eingangszyklus und dessen Maximum seit RUN.
Die letzten 32 erfassten Wechsel zeigen relativ zum Programmzyklusbeginn die
Abtastzeit von S3 (Schalter und tatsächliche Rückmeldung), den Beginn des S2-Auftrags
und den Empfang der geprüften Busantwort. Das sind Beobachtungszeitpunkte am Pi,
keine exakten mechanischen Schaltzeitpunkte. Busquittung ist keine Rückmeldung.
Impulse vollständig zwischen zwei PROFIBUS-Abtastungen werden nicht erfasst.

## Dienstbetrieb

Auf diesem Pi läuft `deploy/sentinel-live.service` als Benutzerdienst mit der bestehenden pyprofibus-Umgebung. Konfiguration in `~/.config/sentinel` außerhalb des Git-Verzeichnisses: Bind-IP in web.env, exakter by-id-Adapterpfad als SENTINEL_ADAPTER in live.env, live.crt und live.key (Dateien mit privaten Daten nur für den Besitzer lesbar). Niemals einen anderen Busmaster oder manuellen Runner parallel betreiben. Vor Umverdrahtung Ausgänge und Lasten vor Ort sichern.

    systemctl --user status sentinel-live
    systemctl --user stop sentinel-live
    systemctl --user start sentinel-live

Ohne Adapter wird ein Scanfehler angezeigt. Ein unbeantworteter Teilnehmer wird nicht als erkannt ausgewiesen. Der Browser verwaltet die kurzlebige Statusfreigabe automatisch; sie ist kein Passwort. Zertifikat vor Ablauf erneuern.
