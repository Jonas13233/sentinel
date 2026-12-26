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
Freigabe oder Inbetriebnahme. Sie schalten nichts und übertragen kein Programm
an die Steuerung. Nach dem Import kann die Live-Seite den neuen Editorinhalt
mit dem zuletzt frisch quittierten Programmstand vergleichen (siehe unten).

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

Im RUN nutzt die Seite bei verfügbarer `edge_revision` den Longpoll. Bei bereits
geänderter Revision wartet er nicht; andernfalls endet das Warten bei einem
Zustandswechsel, bei Stopp oder Laufende oder nach insgesamt höchstens 800 ms
Wartebudget. Der Server wartet in höchstens acht Abschnitten von je maximal
100 ms Timeout und berücksichtigt das verbleibende Budget. Dadurch erkennt er
ein Laufende auch ohne Wecksignal. Der erneute Sperrenerwerb kann länger dauern;
die Nullphase wartet dafür nicht auf die Bench-Sperre.
Sind bereits vier Warteplätze belegt, folgt die Abfrage ohne Warten. Ohne Longpoll
fragt die Seite im RUN alle 200 ms ab. Im Hintergrundtab folgen nach Abschluss
der laufenden Anfrage keine weiteren Abfragen; die Steuerung läuft unabhängig weiter.
Angezeigt werden der letzte Eingangszyklus und dessen Maximum seit RUN.
Die Historie hält seit RUN bis zu 32 Einträge: die erste erfasste Kombination
und danach Änderungen von Schalter, Ausgangssoll, Hilfskontakt oder Wartestatus.
Einträge enthalten die S3-Abtastzeit, den Beginn des S2-Auftrags und den Empfang
der geprüften Busantwort, jeweils relativ zum Programmzyklusbeginn. Das sind
Beobachtungszeitpunkte am Pi, keine exakten mechanischen Schaltzeitpunkte.
Busquittung ist keine Rückmeldung. Impulse vollständig zwischen zwei
PROFIBUS-Abtastungen werden nicht erfasst.

### Programmstatus und ST-Textvergleich

Die Live-Seite zeigt den **Stand der letzten bestätigten Abfrage**. Nur bei einem
frisch quittierten Programmstand vergleicht sie den aktuellen Editorinhalt lokal
mit dessen Fingerabdruck: Der Text stimmt überein, weicht ab oder ist nicht
vergleichbar. Ist die Seite im Hintergrund, schlägt die Abfrage fehl, dauert sie
mindestens 1,5 s oder liegt der Empfang mindestens 1,5 s zurück, gilt die Anzeige
nicht mehr als bestätigt. Bei Start, STOP oder Reset verwirft die Seite den alten
Stand und fragt neu ab.

`GET /api/live` und `GET /api/live/wait?after=<edge_revision>` liefern `wait_ms`
auf oberster JSON-Ebene, nicht in `program_status`. Beim direkten GET ist der Wert
immer `0`. Beim Longpoll misst `Bench.wait_state` nur die tatsächlich im Wait
verbrachte Zeit vor dem `state()`-Snapshot mit einer monotonen Uhr, rundet auf ganze
Millisekunden ab und begrenzt den Wert auf 0 bis 800. Ohne Warten ist er `0`.
Er umfasst weder den anfänglichen Sperrenerwerb noch Snapshot-Erstellung oder HTTP-I/O.

Unter `program_status` liefern beide Endpunkte folgende `phase`:

| Phase | Bedeutung |
| --- | --- |
| `idle` | Kein aktiver Programmlauf; Scan oder Reset können trotzdem laufen. |
| `checking` | Start angenommen; der Prüfstand wird vorbereitet, noch kein Programmzyklus quittiert. |
| `running` | Lauf mit Vergleichsidentität und letzter Zyklusquittung vor weniger als 350 ms. |
| `stopping` | Stopp angefordert oder Zyklusbetrieb beendet; AUS ist damit nicht bestätigt. |
| `stale` | Ein Zyklus wurde quittiert, aber die Quittung ist nicht frisch oder die Vergleichsidentität fehlt. |

`candidate` bezeichnet den angenommenen Lauf in `checking`, `current` den
quittierten Lauf in `running`; außerhalb der jeweiligen Phase sind sie `null`.
`last` bezeichnet den letzten quittierten Lauf mit Vergleichsidentität (ggf.
denselben wie `current`), nur im Speicher des Dienstes. Ohne Identität ist das
jeweilige Feld `null`. Eine Identität enthält die zufällige Lauf-ID `id`
(32 Hexzeichen, bei jedem Start neu) und `sha256` (64 Hexzeichen). Für den
Textvergleich CRLF und einzelne CR durch LF ersetzen, `sentinel-bench-st-v1`
plus LF voranstellen, als UTF-8 kodieren und den SHA-256-Hash als Kleinschreibung
in Hex ausgeben. Leerzeichen und Kommentare zählen mit; gleiche Logik bedeutet
nicht unbedingt gleichen Hash.

`age_ms` ist das Alter der letzten S2-Busquittung **beim Erstellen des Snapshots**
(`null` ohne Quittung). Bei Eintreffen ist eine positive Vergleichsaussage nur
bei `running` mit gültiger Vergleichsidentität und dann nur unter dieser Grenze möglich:

`age_ms + max(0, gemessene Anfragedauer − gültige wait_ms) < 350 ms`

Die UI verwendet als Anfragedauer den größeren Messwert aus Wanduhr und monotoner
Uhr. Nur beim Longpoll zieht sie `wait_ms` als Alterspuffer-Korrektur ab: Der Wert
muss eine ganze Zahl zwischen 0 und 800 sein und darf die gemessene Anfragedauer
nicht überschreiten. Fehlende oder unplausible Werte zählen als `0`; beim direkten
GET rechnet die UI immer mit `0`. Die allgemeine Entwertung bei 1.500 ms bleibt
unverändert und verwendet die ungekürzte Anfragedauer bzw. die Zeit seit Empfang.

`cycles` zählt quittierte Programmzyklen, nicht die
Nullphase. `min_ms`, `mean_ms` und `max_ms` beschreiben die Abstände zwischen
aufeinanderfolgenden S3-Abtastungen in quittierten Programmzyklen. Der erste
Zyklus zählt mit, hat aber noch kein Intervall; bis zum zweiten Zyklus sind
alle drei Werte `null`. Die Live-Seite zeigt die Zykluszahl und ergänzt bei
vorliegenden Intervallen Minimum, Mittelwert und Maximum. Alter und Statistik
gehören zum aktiven Lauf, sonst zu `last` (ohne Lauf: `cycles` ist `0`).

**Grenzen:** Der Status ist eine Momentaufnahme, keine Garantie für den Zustand
jetzt. Weder Busquittung noch Textübereinstimmung belegen die Stellung des
Hilfskontakts. Lauf-ID und Hash sind keine Authentifizierung. Status und Vergleich
schalten nichts ab und ersetzen keine unabhängige physische Abschaltung.

### Socketfreie Statusprüfungen

- `python3 -m unittest test_program_status` prüft mit Fake-Uhr und In-Memory-Handler
  u. a. Abrundung und Begrenzung von `wait_ms`, seine Position im JSON, `0` beim
  direkten GET und bei ausbleibendem Warten, das Aufwecken bei Stopp und Laufende
  sowie die Entwertung nach einem Teilwarte-Timeout ohne Wecksignal.
- `node --test test_live_panel.cjs` prüft mit simulierten Antworten und Uhren
  u. a. die 350-ms-Grenze (knapp darunter und exakt darauf), den Umgang mit fehlenden
  und unplausiblen Werten sowie das Ignorieren von `wait_ms` beim direkten GET.

## Dienstbetrieb

Auf diesem Pi läuft `deploy/sentinel-live.service` als Benutzerdienst mit der bestehenden pyprofibus-Umgebung. Konfiguration in `~/.config/sentinel` außerhalb des Git-Verzeichnisses: Bind-IP in web.env, exakter by-id-Adapterpfad als SENTINEL_ADAPTER in live.env, live.crt und live.key (Dateien mit privaten Daten nur für den Besitzer lesbar). Niemals einen anderen Busmaster oder manuellen Runner parallel betreiben. Vor Umverdrahtung Ausgänge und Lasten vor Ort sichern.

    systemctl --user status sentinel-live
    systemctl --user stop sentinel-live
    systemctl --user start sentinel-live

Ohne Adapter wird ein Scanfehler angezeigt. Ein unbeantworteter Teilnehmer wird nicht als erkannt ausgewiesen. Der Browser verwaltet die kurzlebige Statusfreigabe automatisch; sie ist kein Passwort. Zertifikat vor Ablauf erneuern.
