# OPC UA: Simulator-Stationswörter lokal lesen

Der optionale OPC-UA-Server ist ein **anonymes, unverschlüsseltes Leselabor auf IPv4-Loopback**. Er liest ausschließlich Eingangs- und Sollausgangswörter ausdrücklich freigegebener Simulatorstationen. Er steuert nichts und greift weder auf Hardware noch auf Live-Betrieb, PROFIBUS-DP oder Geräteschnittstellen zu. Ein Sollausgangswort ist keine physische Rückmeldung.

## Voraussetzungen und Startoptionen

- **Grundbetrieb:** Python ab 3.9, nur Standardbibliothek. Ohne OPC-UA-Optionen gibt es keinen zusätzlichen Worker, keinen zusätzlichen Socket und keinen `asyncua`-Import.
- **Für OPC UA:** Python ab 3.11 und exakt `asyncua==3.0.1`, separat in der verwendeten Python-Umgebung bereitzustellen. Der Simulator installiert nichts. Erst der ausdrücklich aktivierte, getrennte Worker prüft die Distributionsversion mit `importlib.metadata.version("asyncua")` und lädt bei passender Version das SDK. Fehlt es oder passt seine Version nicht, bleibt der Adapter aus; der Simulator läuft mit Fehlerhinweis weiter. Kein automatischer Neuversuch.
- `--local-opcua-port PORT` (1024–65535) ist nur zusammen mit mindestens einem `--opcua-station ADRESSE` gültig. Die Option für weitere Stationen wiederholen. Erlaubt sind eindeutige ganzzahlige Adressen von 0 bis 125 außer 2. Die Freigaben gelten statisch für diesen Start, unabhängig von Modbus und MQTT.
- Der Simulator muss exakt an `127.0.0.1` gebunden sein. Ungültige Kombinationen, andere Bindadressen und Portkollisionen mit Web, Modbus oder MQTT werden vor dem Binden abgelehnt.
- Der Adapter startet erst nach Simulatorbereitschaft. Sein Endpunkt ist `opc.tcp://127.0.0.1:<port>/sentinel/`; es gibt keine Discovery-Registrierung. SDK- oder Schreibfehler beenden den Adapter ohne Neustart und lösen einen Aufräumversuch aus, auch nach Teilstart. Der Worker ist ein Daemon; beim Schließen wartet der Simulator vor dem Schließen des Webservers höchstens 0,5 s per Join. Das begrenzt das Warten des Simulators, garantiert aber nicht, dass ein blockierter SDK-Aufruf oder dessen Aufräumen in dieser Zeit endet.

## Knoten und Datenqualität

Die Variablen liegen direkt unter `Objects`. Der Namespace-URI lautet `urn:sentinel:simulator:words`; den Index aus der Namespace-Tabelle des laufenden Servers ermitteln, nicht fest eintragen. Im Beispiel ist `S5.IW` sowohl der String-Teil der NodeId (`ns=<index>;s=S5.IW`) als auch der Name des QualifiedName im selben Namespace; entsprechend für `S5.QW`.

| Knoten für Station 5 | Datentyp | Bedeutung |
| --- | --- | --- |
| `S5.IW` | `UInt16` | Aktuell gehaltenes simuliertes Eingangsabbild |
| `S5.QW` | `UInt16` | Simuliertes Sollausgangsabbild; in STOP `0`, sofern der Status `Good` ist |

Pro Freigabe gibt es genau diese beiden Stationsvariablen mit der jeweiligen Adressnummer. `AccessLevel` und `UserAccessLevel` sind lesend; es gibt keine SENTINEL-Schreib-, Auftrags- oder Methodenknoten für Clients und keine Admin-Rolle für Clients.

Vor dem Serverstart werden die Knoten mit `BadWaitingForInitialData` ohne gültigen Wert initialisiert. Der Worker aktualisiert sie ungefähr alle 250 ms, unabhängig vom Simulator-Scan-Takt. Jede Runde verwendet eine einzige konsistente Kopie aus der aktuellen Runtime, beschränkt auf die statisch freigegebenen und im aktuellen Projekt vorhandenen Stationen. Eine Zugehörigkeitsprüfung kurz vor der Veröffentlichung verwirft eine inzwischen überholte Kopie. Separate externe Lesezugriffe sind **nicht atomar** und können unterschiedliche Runden sehen.

- Fehlt eine freigegebene Station im Projekt, zeigen ihre beiden Knoten `BadNoCommunication` ohne gültigen Wert. Die Knoten bleiben bestehen.
- Ist der Runtime-Lock belegt oder wechseln zwischen Kopie und Zugehörigkeitsprüfung das Projekt, die Betriebsart oder der STOP-Zähler, ist für die Runde keine gültige Probe verfügbar: alle freigegebenen Knoten zeigen `BadNoCommunication`. Auch ein STOP mit sofortigem RUN verwirft die alte Probe. Ein Wechsel nach dieser letzten Prüfung kann eine bereits begonnene Veröffentlichung nicht zurücknehmen.
- Ungültige oder inkonsistente Proben machen ebenfalls alle Knoten der Runde ungültig. Eine gültige Probe enthält vollständige Tupel `(Adresse, Eingänge, Ausgänge)` für die enthaltenen Stationen: nur `int` (keine `bool` oder `float`), keine doppelten oder fremden Adressen und beide Wörter zwischen 0 und 65535.
- Ein schlechter Status enthält keinen Altwert und keine erfundene Null. Den Status auswerten, nicht einen vom Client eventuell angezeigten Ersatzwert. Bei wieder gültiger Quelle geht der Status auf `Good` zurück.

## Manuelle Bedienfolge (nicht erprobt)

Nur für eine separat freigegebene lokale Laborprobe, mit bereits passender Python-/SDK-Umgebung und einem lokalen OPC-UA-Client. Das Beispiel nimmt an, dass Port 4840 frei ist und Station 5 im gespeicherten Simulatorprojekt vorhanden ist.

1. Im Projektverzeichnis starten: `python3 server.py --bind 127.0.0.1 --local-opcua-port 4840 --opcua-station 5`. Bei einer Adapterfehlermeldung nicht von einem verfügbaren Endpunkt ausgehen.
2. Im Client auf demselben Rechner `opc.tcp://127.0.0.1:4840/sentinel/` direkt öffnen, mit `NoSecurity` und anonymer Identität. Unter `Objects` `S5.IW` und `S5.QW` wählen; den Namespace-URI und beim Lesen den Status prüfen. Andere Stationswörter sind nicht freigegeben.
3. Im lokalen Simulator-Webinterface in **STOP** das ST-Programm `S5.Q0 := S5.I0;` speichern, falls es nicht bereits gespeichert ist. Im **E/A-Monitor** an Station 5 nur `S5.I0` einschalten; alle übrigen Eingangsbits der Station auf `0` lassen. Nach der nächsten Worker-Aktualisierung sind `S5.IW = 1` und `S5.QW = 0` zu erwarten, beide mit Status `Good`. **RUN (Start)** wählen und nach einem Simulatorzyklus und der anschließenden Worker-Aktualisierung `S5.IW = 1` und `S5.QW = 1` erwarten, beide mit Status `Good`. Dann **STOP** wählen, ohne `S5.I0` auszuschalten: Nach der nächsten Worker-Aktualisierung sollte `S5.QW` wieder `0` anzeigen, während `S5.IW` auf `1` bleibt, beide mit Status `Good`. Der OPC-UA-Client liest dabei nur; die Änderungen erfolgen im Simulator-Webinterface.
4. Client trennen und den Simulator regulär beenden, z. B. mit `Ctrl+C`. Für den nächsten Start ohne OPC UA beide OPC-UA-Optionen weglassen.

Loopback ist keine Benutzeranmeldung oder Rollenprüfung: Andere lokale Prozesse können die freigegebenen Wörter lesen. Keine Verschlüsselung, keinen Benutzer- oder zertifikatsgestützten Identitätsschutz und keine Rollenabnahme annehmen. Den Endpunkt nicht weiterleiten oder ins Netz freigeben. Eine Verbindung mit echtem Client, echte SDK-Ausführung, Interoperabilität und Zertifizierung sind nicht nachgewiesen.

## Offline-Prüfung und SDK-Quellen

Gezielt ausführen: `python3 -B -m unittest test_opcua_read test_opcua_service`. Die Tests prüfen Knoten, Status-/Snapshot-Verhalten und Simulator-Einbindung mit In-Memory-Doubles, ohne echtes SDK, Sockets, Listener oder Eventloop. Die SDK-Doubles prüfen nur die Aufrufregeln des Adapters. Sie weisen weder eine tatsächliche Verweigerung von Client-Schreibzugriffen noch die Normalisierung auf eine OPC-UA-`Null`-Variante bei schlechtem Status durch das echte SDK noch den Betrieb oder das Herunterfahren eines echten Listeners nach. Das ersetzt keine Interoperabilitätsprüfung. Der vollständige Projekt-Testlauf ist dafür kein Ersatz als Offline-Prüfung: Er kann echte lokale Listener starten.

Referenzen zur festgelegten SDK-Version (Quellbelege, kein Ausführungsnachweis):

- Python-Anforderung `>=3.11`: [PyPI-Metadaten 3.0.1](https://pypi.org/pypi/asyncua/3.0.1/json), [`pyproject.toml`, Zeilen 1–6](https://github.com/FreeOpcUa/opcua-asyncio/blob/v3.0.1/pyproject.toml#L1-L6).
- [`asyncua/server/server.py`](https://github.com/FreeOpcUa/opcua-asyncio/blob/v3.0.1/asyncua/server/server.py): [Application-URI (283–313)](https://github.com/FreeOpcUa/opcua-asyncio/blob/v3.0.1/asyncua/server/server.py#L283-L313), [Admin/Security (378–447)](https://github.com/FreeOpcUa/opcua-asyncio/blob/v3.0.1/asyncua/server/server.py#L378-L447), [Identitätstoken (473–485)](https://github.com/FreeOpcUa/opcua-asyncio/blob/v3.0.1/asyncua/server/server.py#L473-L485), [Start, Socket-Bind und Stop (555–612)](https://github.com/FreeOpcUa/opcua-asyncio/blob/v3.0.1/asyncua/server/server.py#L555-L612), [Namespace-Registrierung (700–716)](https://github.com/FreeOpcUa/opcua-asyncio/blob/v3.0.1/asyncua/server/server.py#L700-L716).
- `Node`: [Wert schreiben und Zugriffsattribute (273–321)](https://github.com/FreeOpcUa/opcua-asyncio/blob/v3.0.1/asyncua/common/node.py#L273-L321), [Variablen mit expliziter NodeId (825–838)](https://github.com/FreeOpcUa/opcua-asyncio/blob/v3.0.1/asyncua/common/node.py#L825-L838).
- [`DataValue` (1370–1421)](https://github.com/FreeOpcUa/opcua-asyncio/blob/v3.0.1/asyncua/ua/uatypes.py#L1370-L1421), [Statuscodes (69–73)](https://github.com/FreeOpcUa/opcua-asyncio/blob/v3.0.1/asyncua/ua/status_codes.py#L69-L73) und [Null-Variant bei schlechtem Status (1120–1140)](https://github.com/FreeOpcUa/opcua-asyncio/blob/v3.0.1/asyncua/server/address_space.py#L1120-L1140).
