# Hardware-Bedienseite (Prüfstand)

Der HTTP-Simulator auf Port 8080 und die TLS-Bedienseite auf 8443 sind getrennte Dienste. Nur der Live-Dienst greift auf den konfigurierten seriellen Adapter zu. Der Dienststart aktiviert keinen Schaltauftrag, ist aber nicht buszugriffsfrei: Auch ohne `--client-ca` und `--users` führt der laufende Dienst wie bisher periodisch den internen PROFIBUS-Diagnosescan `Wire.discover()` aus. Dabei parametriert er keine Stationen, schreibt keine Ausgänge und startet kein Programm. Nach dem Scan folgt eine Pause von 30 Sekunden. Die Status-API gibt die zuletzt bestätigten PROFIBUS-Adressen und Typkennungen nur berechtigten Benutzern aus; sie liefert keine elektrische Rückmeldung für alle Kanäle. Keine Adressvergabe und keine Erkennung von doppelt belegten Adressen garantiert. Masteradresse 0 muss frei sein.

## Bedienung

**Diese Anleitung zum Live-Betrieb nicht ohne ausdrückliche Gerätefreigabe ausführen. Das gilt auch für den bloßen Dienststart.**

1. Für den administrierten Betrieb muss der Browser dem vorgesehenen HTTPS-Serverzertifikat vertrauen; Zertifikatswarnungen nicht übergehen. Die Bedienseite auf Port 8443 ist vom Simulator aus verlinkt. Für den Abruf von Status und Diagnosedaten sowie für Programmstart und Reset ist ein lokal zugeordnetes Clientzertifikat mit passenden Rechten erforderlich. Keine Router-Portfreigabe einrichten.
2. Der aktuelle Prüfpfad ist fest: S2 (Kennung 0x0017) erster Ausgang Q0 → Schütz → S3 (Kennung 0x0015) zweiter Eingang I1. S1 mit Kennung 0x0017 ist zusätzlich zulässig. Keine frei wählbaren Hardware-Adressen oder Bitmasken. Beim Parametrieren und Schalten wird **das gesamte Ausgangsabbild von S2** geschrieben; alle anderen Bits bleiben null. S3.I0 muss beim Start aus sein.
3. Einziger Master, Schütz-Lastkreise getrennt, keine anderen angeschlossenen Verbraucher an S2, unabhängige physische Abschaltung in Reichweite. Nur im vertrauenswürdigen Heimnetz betreiben. Ein passendes Benutzerrecht ersetzt weder die Prüfstandskontrolle vor Ort noch Bestätigung, Ticket oder technische Freigabe.
4. Bei regulärem Ablauf verifiziert der Pi das Öffnen des Hilfskontakts nach AUS. Auf STOP wird die Nullphase angefordert. Der Gerätewatchdog ist auf eine Sekunde parametriert. Busfehler, Betriebssystempausen und klebende Kontakte können eine bestätigte Abschaltung verhindern; ein Softwarestopp ersetzt keinen Not-Halt. Bei unklarem AUS physisch abschalten. Nach einem Fehler oder unsauberen Abbruch bleibt die Freigabe über Neustarts hinweg gesperrt. Kein automatischer Wiederanlauf. Nach Behebung der Ursache am Prüfstand „Sperre zurücksetzen“ bestätigen. Der Pi prüft die Stationsidentitäten und liest S3.I0 und S3.I1 mehrfach; beide müssen stabil AUS sein. Der Reset schreibt keine Ausgänge und startet kein Programm. Danach den nächsten Diagnosescan abwarten.

### Zugriffsrechte der Live-Seite

Ohne `--client-ca` und `--users` bleiben der API-Abruf von Status und
Diagnosedaten sowie Programmstart und Reset gesperrt. Die Seite und ihre Assets
sind wie bisher ohne Benutzerprüfung verfügbar, aber die geschützten API-Aufrufe
antworten mit `403` ohne Status, Ticket oder Auftragswirkung. Bei fehlendem
Diagnoserecht ist nur der API-Abruf gesperrt; der interne Diagnosescan läuft
unabhängig davon weiter. Beide Optionen müssen gemeinsam
angegeben werden; eine unvollständige oder ungültige Konfiguration verhindert
den Dienststart vor Bindung und Prüfstandszugriff.

| Benutzerrecht / Verbindung | Status und Diagnose (API-Abruf) | Programmstart | Reset | STOP¹ |
| --- | --- | --- | --- | --- |
| Beobachtung | Ja | Nein | Nein | Ja |
| Bedienung | Ja | Ja | Nein | Ja |
| Instandhaltung | Ja | Nein | Ja | Ja |
| Leitung | Ja | Ja | Ja | Ja |
| Keine Zuordnung, kein gültiges Benutzerrecht oder kein Clientzertifikat bei bestehendem HTTPS | Nein | Nein | Nein | Ja |
| Kein erreichbares HTTPS (auch bei Ablehnung im TLS-Handshake) | Nein | Nein | Nein | Nein |

¹ **STOP** braucht auf einer erreichbaren HTTPS-Verbindung weder Konto noch
Clientzertifikat, Status, Ticket oder Bestätigung. Die bestehenden Host-,
Origin- und JSON-Prüfungen gelten weiterhin. Präsentiert der Client ein
ungültiges Zertifikat und lehnt TLS es ab, erreicht auch STOP den HTTP-Dienst
nicht. Eine unterbrochene Verbindung ist keine STOP-Strecke. Selbst eine
beantwortete Stoppanforderung bestätigt kein physisches AUS und ersetzt keinen
Not-Halt. „Ja“ bei Programmstart oder Reset bezeichnet nur das Benutzerrecht;
Bestätigung, Ticket und Prüfstandsschutz bleiben zusätzliche Bedingungen.

TLS fordert bei eingerichteter Client-CA ein Clientzertifikat an, verlangt es
aber nicht. Der Server bestimmt Benutzer und Rechte aus dem von seiner
TLS-Verbindung verifizierten, aktuell gültigen Clientzertifikat, nicht aus
Zertifikatsnamen (CN), Proxy-Headern oder Angaben im Request. Beide
Status-GETs liefern zusätzlich `access` mit genau `name`, `role`, `can_program`
und `can_reset`. Die booleschen Auftragsrechte unter `access` sind von `enabled`
und `can_reset` auf Statusebene getrennt: Letztere beschreiben ausschließlich
den Prüfstand. Für reine
Beobachtung ist `ticket` eine leere Zeichenkette. Der Server muss denselben
Benutzer mit denselben Rechten nach dem Longpoll vor der Antwort und bei
Programmstart und Reset nach dem Einlesen des Request-Bodys unmittelbar vor
der Auftragsübergabe erneut bestätigen.
Erfolgreiche Auftrags-POSTs für Programmstart und Reset liefern nur `202` mit
`{"accepted":true}`, keinen Status und kein neues Ticket.

Die Bedienseite zeigt bestätigten Namen, Rolle und Rechte getrennt von der
Prüfstandsbereitschaft. Ohne gültiges `access` bleiben Start und Reset auch
bei fachlich bereitem Prüfstand gesperrt. Vor Start oder Reset prüft die Seite
Benutzer und Rechte bei einer frischen Statusabfrage erneut. Bei einem `403`
auf eine Statusabfrage oder einem unbrauchbaren `access` verwirft sie alte
Live-Daten und das Ticket; der lokale ST-Entwurf bleibt erhalten. Gesperrter Zugriff ist kein
Transportfehler. Die Seite legt keine Benutzeridentität im Browserspeicher ab
und wiederholt Auftrags-POSTs nicht automatisch.

### Schaltsperre zurücksetzen

Neben `live.lockout` legt der Dienst im selben Verzeichnis den Schutzmarker
`.live.lockout.reset-pending` an. Das Dateisystem muss Hardlinks über `os.link`
unterstützen. Schon der Schutzmarker allein hält die Schaltsperre beim nächsten
Dienststart aufrecht. Keine der beiden Dateien von Hand löschen, um die
Schaltsperre aufzuheben. Die Freigabe erfolgt nur über den bestätigten Reset
mit Reset-Recht und aktuellem Ticket nach Kontrolle des Prüfstands.

Nach bestandener Ruhelageprüfung entfernt der Dienst zuerst `live.lockout`.
Erst danach fällt unter `_control` die Entscheidung gegenüber STOP und dem Ende
des Dienstes. Bei einem Abbruch vor dieser Entscheidung bleibt die alte Sperre
bestehen: Wurde `live.lockout` schon entfernt, stellt der Dienst sie aus dem
Schutzmarker wieder her. Schlägt die Wiederherstellung fehl, bleibt der
Schutzmarker aktiv. Trifft STOP erst nach der Entscheidung während der
Bereinigung ein, meldet der Dienst „Reset bereits entschieden“; STOP macht
diese Entscheidung nicht rückgängig. Erst wenn auch der Schutzmarker entfernt
ist, kann der Dienst die alte Sperre aufheben. Schlägt die Bereinigung fehl,
bleibt der Prüfstand gesperrt.

Der Reset startet kein Programm, auch nicht nach einem Dienstneustart. Die
Markerverwaltung garantiert keine Dateidauerhaftigkeit bei Stromausfall.

## Hardware im Browser programmieren

Der separate Live-Editor **ST-Programm für die reale Hardware** hält zunächst nur
Text, z. B. `S2.Q0 := S3.I0;`. Ein Editorentwurf wird nach Möglichkeit nur im
selben Browser wiederhergestellt. `compile_bench_program` prüft den Text vor
jedem programmbedingten Buszugriff: höchstens 4096 Zeichen, genau eine boolesche
ST-Zuweisung an `S2.Q0`, als Eingänge nur `S3.I0` und `S3.I1`. Zulässig sind
`TRUE`/`FALSE`, `NOT`, `AND`, `XOR`, `OR` und Klammern; keine `VAR`-Deklarationen,
Funktionen, Funktionsbausteine oder Aliase. Die zustandslose Schnittstelle
`callable(sample) -> bool` bleibt bestehen: Das Eingabewort muss ein `int` von
0 bis 65535 sein (`bool` ist nicht zulässig). Ein Aufruf dieser Schnittstelle
allein scannt oder schaltet nichts.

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

### Freigabe, Scan und Ausgabe

**Programm auf Hardware starten** sendet nach ausdrücklicher Bestätigung den
für diesen Start gewählten Editorstand, Ticket und Bestätigung. Der Dienst nimmt den Auftrag
nur bei bestätigtem Startrecht, gültigem Programm, aktuellem Ticket, frischer
passender Diagnose, freiem Busauftrag und ohne Schaltsperre an. Das Ticket
wird bei Annahme ersetzt; es ist keine Benutzerauthentifizierung. Die Antwort
bestätigt nur die Annahme, nicht RUN oder eine physische Ausgabe. Ist die
Antwort unklar, kann der Auftrag bereits angenommen worden sein. Der Browser
erteilt Aufträge und zeigt den zuletzt abgefragten Status; die Entscheidung
über Freigabe und Ausgabe liegt beim Dienst.

Für jeden angenommenen Auftrag entsteht eine eigene Laufzeit in STOP. `Wire`
verbraucht die Einmalfreigabe im exklusiven Prüfstandslauf, prüft Busruhe und
Stationsidentitäten erneut und parametriert S3/S2 mit Watchdog. In `Wire._baseline`
schreibt der Dienst S2 null und prüft über mehrere Abtastungen die stabile
Ruhelage: S3.I0 AUS und S3.I1 offen. Erst das erste gültige zyklische Sample
**nach** dieser Prüfung setzt die Laufzeit auf RUN. Je verarbeitetem Sample ruft
der Live-Worker tatsächlich `Runtime.scan()` mit dem vollständigen Abbild
`{2: 0, 3: sample}` auf. S2-Eingänge werden nicht gelesen und sind im Abbild
null; `Wire` liefert aus der geprüften S3-Antwort das erste Datenbyte. Zugelassen
ist ausschließlich das feste Prüfstandsprofil: keine textuelle Umadressierung,
keine automatische Projektkanalzuordnung und kein allgemeines Hardwareprofil.
Die Master-Adresssperre für S2 im Simulator und in der DP-CLI bleibt bestehen.

Nur ein gültiges Scan-Ergebnis `{2: 0 oder 1, 3: 0}` mit exakten `int`-Schlüsseln
und -Werten kann einen Programmsollwert liefern. Ungültige zyklische Eingaben oder
Ausgangsabbilder brechen den Lauf ab; aus ihnen wird kein zyklischer Schaltbefehl
gebildet. Auch Ruhelageprüfung (`_baseline`), Reset und Abschaltprüfung (`_off`)
weisen ungültige S3-Antworten ab: Sie zählen nicht als AUS-Abtastung und können
keine stabile Ruhelage bestätigen. Der Sollwert ist noch keine Ausgabe: `Wire`
prüft Zeit und Rückmeldung und hält bei Bedarf den Ausgang auf null (Anzeige
**Warte auf stabil offenen S3.I1**). Nach AUS muss S3.I1 in zwei aufeinanderfolgenden Abtastungen offen sein.
Dann zählt der aktuelle Sollwert; kurze EIN-Wünsche werden nicht gespeichert.
Auch konstantes `TRUE` kann nach bestandener Ruhelage im ersten Zyklus anziehen.
Die [Soll/Ist-Anzeige](#sollist-vergleich-am-prüfstand) trennt den bei der
Abtastung gültigen Befehl, die Rückmeldung des Hilfskontakts und den danach
quittierten Befehl. Eine Busquittung ist keine Kontaktbestätigung.

Der Pi führt den Lauf ohne Browser bis STOP oder Schutzabschaltung weiter; ein
dauerhaftes EIN hat im Web-Programmbetrieb kein Zeitlimit. Rückmeldeprüfung,
Zyklusüberwachung und der Gerätewatchdog bleiben aktiv. **Schließen des Tabs ist
kein STOP.** `Wire` prüft STOP nach dem zyklischen S3-Lesen vor der
Programmauswertung und erneut nach der Berechnung vor dem S2-Auftrag. Nach der
Serialisierung prüft `Wire` STOP und Frist nochmals unmittelbar vor dem seriellen
`.write()` – auch bei einem zyklischen Nullbefehl. Ein bereits begonnener
Schreibaufruf lässt sich dadurch nicht zurückrufen.

Bei Laufende, STOP oder Fehler geht die auftragsgebundene Laufzeit zurück nach STOP
und wird nicht wiederverwendet. `Bench` koordiniert die Steuerung über `_control`;
STOP und `close()` signalisieren den Abbruch unabhängig von `Bench.lock`. Der
Diagnoseweg ist beschränkt: Er erfasst Stationen, parametriert aber nicht und
schreibt keine Ausgänge. Nach begonnener Parametrierung folgt die separate
Nullphase: Weder STOP noch eine abgelaufene Zyklusfrist unterdrücken sie, und der
Übergang zu `_off()` wartet nicht auf `Bench.lock`. Das ist keine Garantie für
eine maximale Abschaltzeit: Der Worker kann zuvor noch in einem Busaufruf oder
einem Status-Callback sein. Die Nullphase
fordert S2 zweimal mit null an und prüft, ob der Hilfskontakt stabil offen ist;
Bus- oder Rückmeldefehler können die Bestätigung verhindern. Nach einem Fehler gibt es keinen
automatischen Wiederanlauf; ein Reset prüft die Ruhelage und startet keinen
Lauf. Ist die Diagnosesperre bei der Zykluserfassung belegt, wartet `record()`
nur in einer begrenzten Zahl kurzer, durch STOP abbrechbarer Versuche
(`_RECORD_RETRIES`). Bleibt die Sperre ohne STOP belegt, bricht der Lauf ab und
geht in die Nullphase; das ist keine garantierte Abschaltfrist.

Die `202`-JSON-Antwort auf `POST /api/live/stop` enthält ausschließlich das
boolesche Feld `reset_already_decided`, keine Statusdaten und kein Ticket.
Dieses Feld gehört nur zur STOP-POST-Antwort, nicht zu den GET-Statusantworten.
`true` bedeutet, dass die Reset-Entscheidung bereits
gefallen ist und STOP sie nicht rückgängig macht. `false` meldet keine solche
bereits getroffene Entscheidung. Keiner der beiden Werte bestätigt AUS.
Die UI meldet „Stoppanforderung beantwortet“ und ergänzt „Reset bereits
entschieden“ nur beim booleschen Wert `true`. Den weiteren Zustand übernimmt sie aus
der nächsten Statusabfrage, nicht aus der STOP-Antwort; auch `stopping` ist
kein AUS-Beleg.

Im RUN nutzt die Seite bei verfügbarer `edge_revision` den Longpoll. Bei bereits
geänderter Revision wartet er nicht; andernfalls endet das Warten bei einem
Zustandswechsel, bei Stopp oder Laufende oder nach insgesamt höchstens 800 ms
Wartebudget. Der Server wartet in höchstens acht Abschnitten von je maximal
100 ms Timeout und berücksichtigt das verbleibende Budget. Dadurch erkennt er
ein Laufende auch ohne Wecksignal. Der erneute Sperrenerwerb kann länger dauern.
Sind bereits vier Warteplätze belegt, folgt die Abfrage ohne Warten. Ohne Longpoll
fragt die Seite im RUN alle 200 ms ab. Im Hintergrundtab folgen nach Abschluss
der laufenden Anfrage keine weiteren Abfragen; die Steuerung läuft unabhängig weiter.
Angezeigt werden der letzte Eingangszyklus und dessen Maximum seit RUN.
Die Historie hält seit RUN bis zu 32 Einträge: die erste erfasste Kombination
und danach Änderungen von Schalter, Ausgangssoll, Hilfskontakt oder Wartestatus.
Einträge enthalten die S3-Abtastzeit, den Beginn des S2-Auftrags und den Empfang
der geprüften Busantwort, jeweils relativ zum Programmzyklusbeginn. Das sind
Beobachtungszeitpunkte am Pi, keine exakten mechanischen Schaltzeitpunkte.
Die Zeilen und die Statusmeldung (`message`) stehen getrennt vom aktuellen
Soll/Ist-Vergleich. Sie zeigen bisherige Ereignisse bzw. Meldungen, keine
frische Probe; auch die bisherigen Fehlermeldungen bei Schutzabschaltung oder
fehlender S3-Antwort bleiben sichtbar. Impulse vollständig zwischen zwei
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

`stop_at` ist die interne monotone Grenzzeit für die Zykluserfassung. Bei
laufendem Programm setzt der Dienst zuerst `stop_requested`, das bereits vor
dem Abruf der Grenzzeit als Abbruchsignal wirkt. Erst nach dem Erfassen von
`stop_at` setzt er das Abbruch-Event mit `cancel.set()`, ohne auf `Bench.lock`
zu warten. `age_ms` wird weiterhin
bis zum jeweiligen Snapshot berechnet und friert an `stop_at` nicht ein.
Die Grenzzeit bezeichnet weder das Ende eines laufenden Schreibaufrufs noch
den Zeitpunkt, zu dem der Ausgang oder der Hilfskontakt physisch abschaltet.

`cycles` zählt die im Status erfassten quittierten Programmzyklen, nicht die
Nullphase. Fällt STOP in eine Sperrwartezeit der Statuserfassung, kann der Zähler
hinter der Zahl der Transportquittungen zurückbleiben. `min_ms`, `mean_ms` und
`max_ms` beschreiben die Abstände zwischen aufeinanderfolgenden S3-Abtastungen
in den erfassten Programmzyklen, keine physisch gemessenen Schaltzeiten. Der erste
Zyklus zählt mit, hat aber noch kein Intervall; bis zum zweiten Zyklus sind
alle drei Werte `null`. Die Live-Seite zeigt die Zykluszahl und ergänzt bei
vorliegenden Intervallen Minimum, Mittelwert und Maximum. Alter und Statistik
gehören zum aktiven Lauf, sonst zu `last` (ohne Lauf: `cycles` ist `0`).

**Grenzen:** Der Status ist eine Momentaufnahme, keine Garantie für den Zustand
jetzt. Weder Busquittung noch Textübereinstimmung belegen die Stellung des
Hilfskontakts. Lauf-ID und Hash sind keine Authentifizierung. Status und Vergleich
schalten nichts ab und ersetzen keine unabhängige physische Abschaltung.

### Soll/Ist-Vergleich am Prüfstand

Die Live-Seite vergleicht **S2.Q0 Soll bei Abtastung** mit **S3.I1 Hilfskontakt
(Ist)**. Das Soll ist der Befehl, der beim S3-Lesen bereits galt: im ersten
quittierten Zyklus nach stabil bestätigter Nullphase AUS, danach der zuletzt
quittierte S2-Befehl. Der Istwert ist das Bit I1 aus der geprüften S3-Antwort
für diese Abtastung. Der **neue S2.Q0-Befehl** steht separat: Er wurde erst
nach diesem Lesen an S2 gesendet und vom Bus quittiert. Er kann vom rohen
ST-Soll abweichen; beim Warten auf stabil offenen S3.I1 bleibt er AUS.

Bei übereinstimmenden Soll- und Istbits zeigt der Vergleich „Stimmt überein“,
bei unterschiedlichen „Abweichung – Nachführung ausstehend“. Das Warten vor Wiedereinschalten
ist eine eigene Angabe, keine Bewertung der Abweichung. Eine Busquittung
bestätigt nicht die Stellung des Kontakts; die Diagnose ist weder eine
physische Verifikation noch ein Nachweis sicherer Abschaltung.

Beide Status-GETs liefern zusätzlich `feedback_status` auf oberster JSON-Ebene.
Das Feld ist `null`, wenn keine gültige Probe vorliegt. Ein Beispiel für einen
vollständig quittierten Zyklus:

```json
{"run_id":"0123456789abcdef0123456789abcdef","cycle":1,"age_ms":12.3,"expected":false,"actual":false,"command":true,"waiting":false}
```

`run_id` besteht aus 32 kleingeschriebenen Hexzeichen und muss mit
`program_status.current.id` übereinstimmen. `cycle` ist eine positive, in
JavaScript sicher darstellbare Ganzzahl und entspricht `program_status.cycles`
desselben Laufs. `expected`, `actual`, `command` und `waiting` sind boolesch
und bezeichnen in dieser Reihenfolge Abtast-Soll, Istwert, neuen quittierten
Befehl und die bestehende Wartebedingung. Nur der aktive bestätigte Lauf in
`program_status.phase == "running"` kann eine Probe liefern. Nur vollständige,
akzeptierte Wire-Records mit plausiblen Zeit-, BOOL- und Laufdaten zählen;
auch bei unveränderten Bits zählt ein neuer gültiger Record. Die Diagnose
leitet keine Rückmeldung aus der Flankenhistorie oder dem ST-Soll ab und
rekonstruiert nach einem ungültigen Record keine unbekannten Vorgängerbefehle.
Bei fehlenden oder widersprüchlichen Daten liefert die neue Diagnose `null`,
ohne selbst eine Schutzreaktion auszulösen. Das ist keine Zusage für die
Verarbeitung beliebiger ungültiger interner Records: Beispielsweise kann ein
Record mit `NaN` und einer Flanke bereits in der bestehenden Flankenhistorie
scheitern; er ist keine reguläre Probe.
Beim ersten quittierten Zyklus müssen Abtast-Soll, Istwert und Warteanzeige AUS
sein. Eine Warteanzeige ist weder bei Abtast-Soll EIN noch bei quittiertem Befehl
EIN plausibel. Die relativen und absoluten Zeiten aufeinanderfolgender
Quittungen müssen bis auf Rundungsreste zum selben Laufbeginn passen.

Das endliche, nichtnegative `feedback_status.age_ms` läuft ab der
**softwareseitigen S3-Abtastung**, nicht erst ab der S2-Quittung wie
`program_status.age_ms`. Zur bis zum Snapshot gemessenen Zeit seit dem
monotonen S2-Quittungszeitpunkt (`acknowledged_at`) kommt der Abstand zwischen
S3-Abtastung (`elapsed`) und S2-Quittung (`acknowledged`) aus demselben Record
hinzu. `submitted` liegt dazwischen und dient der Plausibilitätsprüfung.
Für beide Altersangaben gilt dieselbe Snapshot-Uhr; es gibt dafür keinen
zusätzlichen Uhrabruf im Zyklus. Das sind Softwarezeitpunkte, keine mechanischen
Schaltzeiten.

Der Browser übernimmt nur aktuelle, plausible GET-Daten bei sichtbarer Seite,
intakter Verbindung und laufender passender Programmidentität und Zykluszahl.
Bei laufendem Vergleich müssen Probenalter beim Snapshot, korrigierte
Anfragedauer und verstrichene Browserzeit seit Empfang zusammen strikt unter
350 ms liegen. Für die Anfragedauer gilt dieselbe `wait_ms`-Korrektur wie beim
Programmstatus. Der Browser verwirft auch unplausible Signalangaben. Ein weiterer
GET desselben Zyklus verlängert die Gültigkeit nicht. Ändert sich dabei der
Abstand zwischen Proben- und Quittungsalter über reine Rundungsreste hinaus,
ist die Antwort widersprüchlich. Widersprüche und Rückschritte gelten nicht als
neue Bestätigung. Beim Rendern und beim Ablauf-Callback gilt: Ab 350 ms bleibt
nur die neutrale Anzeige. Der Timer stößt diese Prüfung auch ohne Folgeantwort
an, etwa während eines längeren Longpolls. Ohne gültige Probe zeigt die Seite
„Rückmeldung fehlt“ oder, bei abgelaufener Probe, „Rückmeldung veraltet“.
Statusantworten mit gültigem `access`, aber ohne `feedback_status`, bleiben
nutzbar und liefern keinen Soll/Ist-Vergleich.

START, STOP oder Reset in Bearbeitung, Laufwechsel, bestätigte Abschaltung,
Sperre, Scan- oder Verbindungsfehler und ein Hintergrundtab entwerten die Anzeige;
ohne bestätigten laufenden Zustand bleibt sie neutral. Erst ein konsistent
bestätigter neuer Lauf löst den bisherigen ab. Eine widersprüchliche fremde
Laufkennung macht die aktuelle Antwort unbrauchbar, sperrt aber nicht spätere
gültige Proben des bisherigen Laufs. Der Vergleich ändert weder Bedienfreigabe
noch STOP, Ticket, Locks oder Nullphase. Signalabfolge, Solltakte für Bus,
Proben, Polling und Ausgabe sowie die bestehenden 350-/700-ms-Sollgrenzen
bleiben unverändert, ebenso Rückmeldeprüfung, Zyklusüberwachung und
Gerätewatchdog. Der zusätzliche synchrone Diagnoseaufwand wurde nicht real
vermessen; daraus folgt keine Aussage über identische tatsächliche Takte.

### Offline-Prüfweg mit Testdoubles

Im Projektverzeichnis, ohne Browser, Listener, Netzwerk oder Geräte:

```sh
python3 -B -m unittest -v test_bench_scan test_wire_stop test_bench_interlocks test_live_access
```

`test_bench_scan` führt Diagnose, Start mit Ticket und Bestätigung, Ruhelage,
zyklische `Runtime.scan()`-Aufrufe und STOP bzw. Fehler bis zur Nullphase mit
kontrollierter Uhr und Transportdouble aus. `test_wire_stop` prüft separat die
Grenze am simulierten Schreibaufruf: STOP in der Berechnung oder Serialisierung,
Fristablauf vor dem Senden und STOP in einem bereits begonnenen Schreibaufruf.
`test_bench_interlocks.py` prüft mit Testdoubles unter anderem STOP und das
Schließen des Dienstes während des Resets sowie die Schaltsperre beim Neustart.
`test_live_access.py` prüft die Live-Zugriffsregeln mit In-Memory-Handlern,
ohne echten HTTPS-Listener oder TLS-Verbindung.
Die Prüfungen liefern weder Messwerte vom Bus noch eine Freigabe für echte Bedienung.

### Socketfreie Statusprüfungen

- `python3 -B -m unittest test_program_status` prüft mit Fake-Uhr und In-Memory-Handler
  u. a. Abrundung und Begrenzung von `wait_ms`, seine Position im JSON, `0` beim
  direkten GET und bei ausbleibendem Warten, das Aufwecken bei Stopp und Laufende
  sowie die Entwertung nach einem Teilwarte-Timeout ohne Wecksignal.
- `node --test test_live_panel.cjs` prüft mit simulierten Antworten und Uhren
  u. a. die 350-ms-Grenze (knapp darunter und exakt darauf), den Umgang mit fehlenden
  und unplausiblen Werten sowie das Ignorieren von `wait_ms` beim direkten GET.

## Dienstbetrieb und lokale Benutzerverwaltung

`deploy/sentinel-live.service` ist die Vorlage für den Benutzerdienst mit
pyprofibus. Bind-Adresse, Adapterpfad und Server-TLS-Material bleiben in der
lokalen Dienstkonfiguration außerhalb des Git-Verzeichnisses. Niemals einen
anderen Busmaster oder manuellen Runner parallel betreiben. Vor Umverdrahtung
Ausgänge und Lasten vor Ort sichern. Ohne Adapter meldet die geschützte
Diagnose einen Scanfehler; unbeantwortete Teilnehmer werden nicht als erkannt
angezeigt.

Für die manuelle Einrichtung benötigt der Dienst zusätzlich zwei explizite
lokale Pfade: `--client-ca DATEI` verweist auf das öffentliche CA-Material
für die Clientprüfung aus einer außerhalb von SENTINEL verwalteten Client-CA;
`--users DATEI` verweist auf die lokale Zuordnung, etwa in einer Datei namens
`live.users.json`. Die Administration stellt dem jeweiligen Client sein
Zertifikat mit passendem privatem Schlüssel getrennt bereit und hält die
Zuordnung bei Zertifikatswechsel, Rechteänderung oder Entzug aktuell. Pro
Benutzer nur die benötigten Rechte vergeben. Der Dienst lädt die Zuordnung
beim Start; Änderungen an der Datei sind keine sofortige Sperre im laufenden
Dienst. Der private CA-Schlüssel gehört weder auf den Prüfstand noch ins
Repository.

Die Benutzerdatei ist eine reguläre Datei, am angegebenen Pfad kein Symlink
und nicht gruppen- oder fremdschreibbar. Sie und das Server-Schlüsselmaterial
in einem geschützten Verzeichnis außerhalb von Git ablegen, private Dateien
nur für den Besitzer lesbar machen. Das Format ist UTF-8 ohne BOM (maximal
64 KiB), mit genau `version` (Ganzzahl `1`) und `users` (Liste mit 1 bis 64
Einträgen). Jeder Eintrag enthält genau:

- `name`: 1 bis 48 ASCII-Zeichen, beginnt mit einem Buchstaben und enthält
  danach nur Buchstaben, Ziffern, `_`, `.` oder `-`; Namen sind ohne Beachtung
  der Groß-/Kleinschreibung eindeutig.
- `role`: eine der vier Rollen aus der Entscheidungsmatrix.
- `sha256`: eindeutiger SHA-256-Fingerabdruck des DER-kodierten
  Blattzertifikats, genau 64 kleingeschriebene Hexzeichen.

Doppelte JSON-Schlüssel sind auch bei Unicode-Escapes unzulässig. Der Dienst
speichert oder protokolliert das Blattzertifikat nicht für die Zuordnung. In
die Statusantwort gehen nur lokaler Name, Rolle und Rechte ein, kein
Zertifikatsmaterial und kein Zertifikatsfingerabdruck. Es gibt dafür keine
Passwörter, Anmeldesitzungen, Cookies oder Proxy-Identität. Keinerlei private
Schlüssel, Zertifikate, Benutzerdateien oder Belegdaten versionieren.

Diese Rechte gelten nur für die Live-HTTPS-API. Der Simulator hat weiterhin
keine Benutzeranmeldung. Die Rechte der lokalen DP-CLI und der lokale Zugriff
auf den Adapter richten sich nach den Betriebssystemberechtigungen, nicht
nach der Live-Benutzerdatei. Die beschriebenen Prüfungen sind Offline-Regressionen
mit Testdoubles; echte TLS-Verbindungen, Hardwarebetrieb und Inbetriebnahme
sind damit nicht erprobt oder freigegeben.
