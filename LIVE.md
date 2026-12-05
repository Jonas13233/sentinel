# Hardware-Bedienseite (Prüfstand)

Der HTTP-Simulator auf Port 8080 und die TLS-Bedienseite auf 8443 sind getrennte Dienste. Nur der Live-Dienst greift auf den konfigurierten seriellen Adapter zu. Bei eingerichtetem Dienst starten periodisch ausschließlich **Diagnoseanfragen**, nicht die Parametrierung, Ausgänge oder Programme. Nach dem Scan folgt eine Pause von 30 Sekunden. Angezeigt werden die zuletzt bestätigten PROFIBUS-Adressen und Typkennungen, keine elektrische Rückmeldung für alle Kanäle. Keine Adressvergabe und keine Erkennung von doppelt belegten Adressen garantiert. Masteradresse 0 muss frei sein.

## Bedienung

1. Über den Link im Simulator oder direkt per HTTPS zur IP des Pi auf Port 8443 wechseln. Beim selbstsignierten Zertifikat den SHA-256-Fingerabdruck **am Pi** vergleichen: `openssl x509 -in ~/.config/sentinel/live.crt -noout -fingerprint -sha256`. Keine Router-Portfreigabe einrichten.
2. Der aktuelle Prüfpfad ist fest: S2 (Kennung 0x0017) erster Ausgang Q0 → Schütz → S3 (Kennung 0x0015) zweiter Eingang I1. S1 mit Kennung 0x0017 ist zusätzlich zulässig. Keine frei wählbaren Hardware-Adressen oder Bitmasken. Beim Parametrieren und Schalten wird **das gesamte Ausgangsabbild von S2** geschrieben; alle anderen Bits bleiben null. S3.I0 muss aus sein.
3. Einziger Master, Schütz-Lastkreise getrennt, keine anderen angeschlossenen Verbraucher an S2, unabhängige physische Abschaltung in Reichweite. Lokal `cat ~/.config/sentinel/live.token` ausführen und das Token **nur auf der verifizierten HTTPS-Seite** eingeben, nicht in den Chat. Impulsdauer wählen und vor Ort bestätigen.
4. Bei regulärem Ablauf verifiziert der Pi das Öffnen des Hilfskontakts nach AUS. Auf STOP wird die Nullphase angefordert. Der Gerätewatchdog ist auf eine Sekunde parametriert. Busfehler, Betriebssystempausen und klebende Kontakte können eine bestätigte Abschaltung verhindern; ein Softwarestopp ersetzt keinen Not-Halt. Bei unklarem AUS physisch abschalten. Nach einem Testfehler bleibt die Bedienfreigabe bis zur Kontrolle und zum Neustart des Live-Dienstes gesperrt.

## Dienstbetrieb

Auf diesem Pi läuft `deploy/sentinel-live.service` als Benutzerdienst mit der bestehenden pyprofibus-Umgebung. Konfiguration in `~/.config/sentinel` außerhalb des Git-Verzeichnisses: Bind-IP in web.env, exakter by-id-Adapterpfad als SENTINEL_ADAPTER in live.env, live.crt und live.key sowie zufälliges live.token (Dateien mit privaten Daten nur für den Besitzer lesbar). Niemals einen anderen Busmaster oder manuellen Runner parallel betreiben. Vor Umverdrahtung Ausgänge und Lasten vor Ort sichern.

    systemctl --user status sentinel-live
    systemctl --user stop sentinel-live
    systemctl --user start sentinel-live

Ohne Adapter wird ein Scanfehler angezeigt. Ein unbeantworteter Teilnehmer wird nicht als erkannt ausgewiesen. Tokens werden nicht in Query-Strings oder im Browser-Storage gespeichert. Eine Person mit Token im Heimnetz ist als Bediener autorisiert; Token privat halten. Zertifikat vor Ablauf erneuern.
