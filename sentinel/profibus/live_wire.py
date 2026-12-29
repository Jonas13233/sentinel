"""Lokaler ET-200L-Prüfstand, kein Mehrmasterbetrieb und keine Sicherheitssteuerung.

Stiller Empfang beweist keine Busisolation. Kurzquittungen sind unadressiert,
DX-Antworten haben keine Transaktions-ID. Der Bediener muss Isolation und
unabhängige Abschaltung vor Ort sicherstellen.
"""

from contextlib import contextmanager
import math
import os
import stat
from threading import Lock
from time import monotonic, sleep


_MASTER = 0
_IDS = {2: 0x0017, 3: 0x0015}
_CFG = {2: (0x21, 0x11), 3: (0x00, 0x13)}
_READ = .005
# 300 ms Busruhe sind das längste Fenster. Reserve auch für den
# 1-ms-Speicheradapter; keine Endlosschleife bei schleichender Uhr.
_MAX_EMPTY_READS = 640
_MAX_STALLED_READS = 4
_WRITE = .040
_REPLY = .055
_GUARD = .010
_WATCH = .300
_SETTLE = .300
_FOLLOW = .700
_CYCLE = .010
_MAX_CYCLE_GAP = .350  # keine neue Freigabe mit einem alten Prozessabbild
_FEEDBACK = 0x02
_SWITCH = 0x01


class WireError(RuntimeError):
    """Busfehler oder keine eindeutige Bestätigung."""


class _Stop(Exception):
    pass


class _Deadline(Exception):
    pass


def _fault_detail(error):
    """Kurze Meldung für die Sperrdatei; keine ungeprüften Treibertexte."""
    if type(error) is WireError and len(error.args) == 1 and type(error.args[0]) is str:
        detail = error.args[0]
        if detail:
            short = detail if len(detail) <= 68 else detail[:67] + "…"
            return "".join(c if c.isprintable() else "?" for c in short)
    if isinstance(error, OSError):
        return "Lokaler E/A-Fehler"
    return "Ablauf abgebrochen"


@contextmanager
def _pinned_port(port):
    """Erst nach Bestätigung auflösen. Beim Öffnen nicht nochmals dem Pfad folgen."""
    fd = os.open(port, os.O_PATH | os.O_CLOEXEC)
    try:
        if not stat.S_ISCHR(os.fstat(fd).st_mode):
            raise ValueError("Kein Zeichengerät.")
        yield f"/proc/self/fd/{fd}"
    finally:
        os.close(fd)


class _DiagnosticLink:
    """Gemeinsamer serieller Transport für Diagnose, ohne Parametrierung oder E/A."""

    _master = _MASTER
    _open_cancel = None

    def __init__(self, port):
        self.port = port
        self._serial = None
        self._lock = Lock()
        self._confirmed = False
        self._contended = False
        self._faulted = False
        self._fc = {}
        self._rx_last = 0
        self._cycle_write_cancel = None

    @contextmanager
    def _exclusive(self):
        if not self._lock.acquire(blocking=False):
            raise WireError("Wire ist bereits in Benutzung.")
        try:
            yield
        finally:
            self._lock.release()

    def __enter__(self):
        with self._exclusive():
            if self._serial is not None:
                raise WireError("Port ist bereits offen.")
            import serial
            from pyprofibus import dp, fdl

            self._dp, self._fdl = dp, fdl
            open_serial = serial.Serial
            if self._open_cancel is not None:
                self._stop(self._open_cancel)
            self._serial = open_serial(
                self.port, baudrate=19200, bytesize=8, parity="E", stopbits=1,
                timeout=_READ, write_timeout=_WRITE, exclusive=True,
                xonxoff=False, rtscts=False, dsrdtr=False,
            )
            self._contended = False
            return self

    def __exit__(self, exc_type, exc_value, traceback):
        with self._exclusive():
            self._confirmed = False
            port, self._serial = self._serial, None
            if port is not None:
                port.close()

    def _open(self):
        if self._serial is None:
            raise WireError("Wire muss im with-Block geöffnet sein.")

    def _activity(self, detail):
        self._contended = True
        self._confirmed = False
        raise WireError(f"{detail} Bus nicht eindeutig exklusiv; keine weiteren Telegramme.")

    @staticmethod
    def _stop(cancel):
        if cancel():
            raise _Stop()

    def _rx_now(self):
        # Dieselbe Zeitbasis für Busruhe, Antwort und Nachlauf. Auch ohne
        # empfangene Bytes ist ein ungeprüftes Fenster keine bestätigte Ruhe.
        try:
            now = monotonic()
            valid = type(now) in (float, int) and math.isfinite(now) and 0 <= now < now + _READ
        except Exception:
            self._activity("FDL-Empfangsuhr nicht lesbar.")
        if not valid:
            self._activity("Ungültige FDL-Empfangsuhr.")
        if now < self._rx_last:
            self._activity("Rückläufige FDL-Empfangsuhr.")
        self._rx_last = now
        return now

    def _read_window(self, duration, *, cancel=None, data=None, address=None, diagnostic=False):
        """Ohne Auftrag Busruhe prüfen, sonst genau ein Antwortfenster lesen."""
        end = self._rx_now() + duration
        # Nur Diagnose kann bis zu 255 Bytes übertragen (~146 ms bei 8E1).
        hard_end = end + (.150 if diagnostic else 0)
        empty = stalled = 0
        while True:
            before = self._rx_now()
            if before >= end:
                if not empty and not data:
                    self._activity("FDL-Empfangsfenster vor dem ersten Lesen abgelaufen.")
                return
            if cancel is not None:
                self._stop(cancel)
            size = 1 if data is None else min(256, max(1, self._serial.in_waiting))
            chunk = self._serial.read(size)
            received = self._rx_now()
            if type(chunk) not in (bytes, bytearray) or len(chunk) > size:
                self._activity("Ungültige Rückgabe beim FDL-Empfang.")
            if not chunk:
                if received >= end:
                    return
                stalled = stalled + 1 if received == before else 0
                if stalled >= _MAX_STALLED_READS:
                    self._activity("FDL-Empfangsuhr steht.")
                empty += 1
                if empty >= _MAX_EMPTY_READS:
                    self._activity("Zu viele leere FDL-Lesevorgänge.")
                continue
            if data is None:
                self._activity("Empfang ohne offenen Request (möglicher Fremdmaster).")
            stalled = 0
            data.extend(chunk)
            if received >= end:
                self._activity("Empfang nach Ablauf des Antwortfensters.")
            if len(data) > 256:
                self._activity("Zu viel Empfang für eine einzelne Antwort.")
            # Der Größenleser darf den Empfang vor einer unabhängigen
            # Rohprüfung weder ändern noch die Fehlerspur leeren.
            size = self._reply_size(bytes(data), address)
            if diagnostic and data[0] == 0x68 and (len(data) < 3 or size > len(data)):
                end = hard_end
            else:
                end = min(hard_end, received + _GUARD)

    def _quiet(self, duration, cancel=None):
        self._read_window(duration, cancel=cancel)

    def _start(self, cancel):
        self._open()
        if self._contended:
            raise WireError("Bus nach Fremdaktivität gesperrt.")
        self._fc.clear()
        self._quiet(_WATCH, cancel)

    def _frames(self, raw, address):
        """Prüft auch nachgestellte Frames; genau eine Antwort ist zulässig."""
        fdl = self._fdl.FdlTelegram
        frames = []
        while raw:
            size = fdl.getSizeFromRaw(bytes(raw))
            if type(size) is not int or not 0 < size <= len(raw):
                raise WireError(f"S{address}: Antwort verstümmelt oder mehrdeutig.")
            part, raw = raw[:size], raw[size:]
            try:
                frame = fdl.fromRawData(part)
            except self._fdl.FdlError as exc:
                raise WireError(f"S{address}: Ungültiger FDL-Rahmen.") from exc
            if frame.sd != fdl.SD4 and frame.fc is not None and type(frame.fc) is not int:
                raise WireError(f"S{address}: Ungültiges FDL-Steuerfeld.")
            if frame.sd == fdl.SD4 or (frame.fc is not None and
                    (frame.fc & (fdl.FC_REQ | fdl.FC_STYPE_MASK)
                     or (frame.da, frame.sa) != (self._master, address))):
                self._activity(f"S{address}: Token, Master-Frame oder fremde Adressen.")
            frames.append(frame)
        if len(frames) != 1:
            raise WireError(f"S{address}: Mehrere Antworten; Zuordnung mehrdeutig.")
        return frames[0]

    def _write_guard(self, latest):
        self._rx_now()
        cancel = self._cycle_write_cancel
        if self._contended or self._serial.in_waiting:
            self._activity("Unerwarteter Empfang während der Sendevorbereitung.")
        # STOP auch nach der Zeitabfrage beachten; eine Verzögerung im
        # Flag-Abruf darf die zyklische S2-Frist nicht verlängern.
        if latest is not None and self._rx_now() >= latest:
            raise _Deadline()
        if cancel is not None:
            self._stop(cancel)
            if latest is not None and self._rx_now() >= latest:
                raise _Deadline()

    def _exchange(self, request, *, diagnostic=False, latest=None, expected=None, short_ack=False):
        if self._contended or self._serial.in_waiting:
            self._activity("Unerwarteter Empfang vor dem Senden.")
        try:
            address = request.da
            request.fc = self._fc.get(address, 0x6D)
            raw = request.toFdlTelegram().getRawData()
            if expected is not None:
                # Auch ein fehlerhafter Zugriff auf die Metadaten bleibt
                # ein Vorbereitungsfehler, nicht etwa ein Empfangsfehler.
                target, control = request.da, request.fc
        except (_Stop, _Deadline):
            raise
        except Exception as exc:
            if expected is None:
                raise
            raise WireError(f"S{expected.da}: {expected.service} nicht serialisierbar.") from exc
        if expected is not None:
            # Nur die unveränderliche, tatsächlich geprüfte Kopie schreiben.
            # Die Prüfung liefert weder Ersatzbytes noch eine Sendefreigabe.
            if type(raw) not in (bytes, bytearray) or len(raw) not in expected.sizes:
                raise WireError(f"S{expected.da}: Ungültiges Format der {expected.purpose}.")
            raw = bytes(raw)
            # Widersprüchliche Metadaten des Codecs ebenfalls nicht übernehmen.
            if (type(address) is not int or address != expected.da or self._master != expected.master
                    or type(target) is not int or target != address
                    or type(control) is not int or control != expected.fc):
                raise WireError(f"S{expected.da}: Widersprüchlicher {expected.service}-Auftrag.")
            if expected.accepts(raw) is not True:
                raise WireError(f"S{expected.da}: {expected.service} entspricht nicht der geplanten "
                                f"{expected.purpose}.")
        write = self._serial.write
        # Letzte Softwareprüfung: Ein bereits begonnener write ist nicht rückrufbar.
        self._write_guard(latest)
        if write(raw) != len(raw):
            raise WireError(f"S{address}: Unvollständiger Schreibvorgang.")
        data = bytearray()
        try:
            frame = self._receive(address, diagnostic, data)
            self._rx_now()
            # Auch hinter der letzten S3-Antwort kann während der
            # FDL-Auswertung weiterer Verkehr eingetroffen sein.
            if self._serial.in_waiting:
                self._activity("Unerwarteter Empfang nach dem Antwortfenster.")
            if short_ack:
                if not data:
                    return None
                # Eine als SC ausgegebene Antwort muss tatsächlich genau
                # ein E5 sein. Ein Widerspruch sperrt weitere Telegramme.
                sd = frame.sd
                if data != b"\xe5" and sd != 0xE5:
                    return None  # Zugeordnete Antwort, aber keine Kurzquittung.
                if (data != b"\xe5" or type(sd) is not int or sd != 0xE5
                        or frame.fc is not None or frame.da is not None or frame.sa is not None
                        or frame.du is not None or frame.dae != b"" or frame.sae != b""):
                    self._activity(f"S{address}: Widersprüchliche Kurzquittung.")
            return frame
        except (Exception, KeyboardInterrupt, SystemExit):
            # Hinter einem unlesbaren Anfang kann ein Masterrahmen stehen.
            # Busruhe klärt diesen Puffer nicht. Eine ganz ausgebliebene
            # Antwort allein sperrt dagegen nicht die Abschaltversuche.
            if data:
                self._contended = True
                self._confirmed = False
            raise

    def _reply_size(self, raw, address):
        size = self._fdl.FdlTelegram.getSizeFromRaw(raw)
        if type(size) is not int:
            raise WireError(f"S{address}: Ungültige FDL-Längenangabe.")
        return size

    def _receive(self, address, diagnostic, data):
        # Kein potentiell unbeschränktes tcdrain()/flush(). Empfang und
        # Wartefrist schließen die Übertragung auf der Leitung mit ein.
        # Ein bereits gesendeter Auftrag bleibt auch bei STOP offen. Nicht
        # vorzeitig abbrechen und seine Antwort einer Abschaltnull zuordnen.
        self._read_window(_REPLY, data=data, address=address, diagnostic=diagnostic)
        return self._frames(data, address) if data else None

    def _accepted(self, request):
        self._fc[request.da] = 0x5D if request.fc in (0x6D, 0x7D) else 0x7D

    def _diag_expectation(self, address):
        return None  # Der feste Live-Prüfstand bleibt getrennt.

    def _diag(self, address):
        expected = self._diag_expectation(address)
        try:
            q = self._dp.DpTelegram_SlaveDiag_Req(address, self._master)
        except (_Stop, _Deadline):
            raise
        except Exception as exc:
            if expected is None:
                raise
            raise WireError(f"S{address}: Slave_Diag nicht erstellbar.") from exc
        f = self._exchange(q, diagnostic=True, expected=expected)
        if f is None:
            return None
        d = self._decode_diag(address, f)
        self._accepted(q if expected is None else expected)
        return d

    def _decode_diag(self, address, f):
        dp = self._dp
        if (f.fc != 0x08 or bytes(f.dae) != b"\x3e"
                or bytes(f.sae) != b"\x3c" or len(f.du) < 6
                or not f.du[1] & dp.DpTelegram_SlaveDiag_Con.B1_ONE):
            raise WireError(f"S{address}: keine eindeutige Diagnoseantwort.")
        d = dp.DpTelegram_SlaveDiag_Con.fromFdlTelegram(f)
        if d.masterAddr not in (self._master, 255) or d.masterLock():
            self._activity(f"S{address}: Fremde Masterbindung (Master {d.masterAddr}).")
        return d


class Wire(_DiagnosticLink):
    """Exklusiver serieller Zugang. cancel() meldet STOP per True.

    cancel muss schnell und nicht blockierend sein. notify erhält Statusmeldungen
    außerhalb der EIN-Phase. Alle Zeiten sind Softwarefristen, keine Echtzeitgarantie.
    """

    def __exit__(self, exc_type, exc_value, traceback):
        try:
            super().__exit__(exc_type, exc_value, traceback)
        except Exception as closing:
            if not isinstance(exc_value, WireError):
                raise
            # Der erste Fehler kann die Aufforderung zur physischen Abschaltung
            # enthalten. Beide Hinweise müssen in die 300 Zeichen der Sperrdatei passen.
            raise WireError(f"{str(exc_value)[:240]} Zusätzlich: Adapter nicht sauber geschlossen.") from closing

    def confirm_isolated_bench(self):
        """Einmalfreigabe durch den Bediener im offenen Kontext.

        Bestätigt vor Ort: physisch isolierter Bus ohne weitere Master,
        S2.Q0 über den Prüfling auf S3.I1 (offen bei AUS), keine anderen
        Lasten/Aktoren, unabhängige physische Abschaltung griffbereit.
        Nicht automatisch aus einem Scan ableiten.
        """
        with self._exclusive():
            self._open()
            if self._faulted or self._contended:
                raise WireError("Nach Bus-/Testfehler gesperrt; Prüfstand vor Ort prüfen.")
            self._confirmed = True

    def discover(self, cancel:callable) -> dict[int, int]:
        """Nur Slave_Diag. Bei STOP bereits bestätigte IDs zurückgeben."""
        with self._exclusive():
            found = {}
            try:
                self._start(cancel)
                # AutoBaud: bekannte Adressen zuerst mehrfach ansprechen,
                # danach den vollständigen Adressbereich abfragen.
                for a in (1, 2, 3) * 5 + tuple(range(1, 126)):
                    self._stop(cancel)
                    d = self._diag(a)
                    if d is not None:
                        if found.setdefault(a, d.identNumber) != d.identNumber:
                            raise WireError(f"S{a}: Wechselnde Identnummer, Adresse mehrdeutig.")
            except _Stop:
                pass
            return found

    def _identify(self, cancel):
        pending = set(_IDS)
        for _ in range(10):
            for a in _IDS:
                self._stop(cancel)
                d = self._diag(a)
                if d is not None:
                    if d.identNumber != _IDS[a]:
                        raise WireError(f"S{a}: Unerwartete Identnummer 0x{d.identNumber:04X}.")
                    pending.discard(a)
            if not pending:
                return
        raise WireError(f"Prüfstand nicht re-identifiziert, fehlende Diagnose: {sorted(pending)}.")

    def _ack(self, q):
        f = self._exchange(q)
        if f is None or f.sd != self._fdl.FdlTelegram.SC:
            raise WireError(f"S{q.da}: Kurzquittung fehlt oder ist nicht eindeutig.")
        self._accepted(q)

    def _configure(self, a, cancel):
        dp = self._dp
        p = dp.DpTelegram_SetPrm_Req(a, _MASTER)
        p.identNumber = _IDS[a]
        p.stationStatus |= p.STA_WD
        p.wdFact1, p.wdFact2, p.minTSDR = 100, 1, 30  # 100 × 10 ms
        p.addUserPrmData(bytes(5))
        self._stop(cancel)
        self._ack(p)
        self._stop(cancel)
        c = dp.DpTelegram_ChkCfg_Req(a, _MASTER)
        for value in _CFG[a]:
            c.addCfgDataElement(dp.DpCfgDataElement(value))
        self._ack(c)

    def _io(self, a, value=0, *, latest=None):
        q = self._dp.DpTelegram_DataExchange_Req(
            a, _MASTER, du=bytes((value, 0)) if a == 2 else b"")
        f = self._exchange(q, latest=latest)
        if (f is None or f.fc != 0x08 or f.dae or f.sae
                or len(f.du or b"") != (2 if a == 2 else 4)):
            raise WireError(f"S{a}: Data_Exchange fehlt oder ist nicht eindeutig.")
        self._accepted(q)
        return f.du[0]

    def _read_s3(self, cancel=None):
        sample = self._io(3)
        if cancel is not None:
            self._stop(cancel)
        if type(sample) is not int or not 0 <= sample <= 65535:
            raise WireError("S3: Eingangswort muss int von 0 bis 65535 sein.")
        return sample

    def verify_reset(self, cancel):
        """Nur die Eingangsstation parametrieren/lesen; kein Ausgangsabbild senden."""
        with self._exclusive():
            self._open()
            if not self._confirmed or self._contended or self._faulted:
                raise WireError("Keine Freigabe zur Prüfung.")
            self._confirmed = False
            self._start(cancel)
            self._identify(cancel)
            self._configure(3, cancel)
            d = self._diag(3)
            if (not d or d.identNumber != _IDS[3] or d.masterAddr != _MASTER
                    or d.b0 or d.b2 or d.b1 != (d.B1_ONE | d.B1_WD)):
                raise WireError("Eingangsstation S3 nicht betriebsbereit.")
            start = None
            samples = 0
            while True:
                self._stop(cancel)
                sample = self._read_s3(cancel)
                if sample & _SWITCH:
                    raise WireError("Schalter S3.I0 ist EIN.")
                if sample & _FEEDBACK:
                    raise WireError("Hilfskontakt S3.I1 ist nicht offen.")
                now = self._rx_now()
                start = now if start is None else start
                samples += 1
                if samples >= 3 and now - start >= _SETTLE:
                    return
                sleep(_CYCLE)

    def _baseline(self, cancel):
        start = None
        samples = 0
        while True:
            self._stop(cancel)
            self._io(2, 0)
            self._stop(cancel)
            if self._read_s3(cancel) & (_FEEDBACK | _SWITCH):
                raise WireError("Ruhelage fehlt: S3.I0 nicht Null oder Kontakt S3.I1 nicht offen.")
            now = self._rx_now()
            start = now if start is None else start
            samples += 1
            if samples >= 3 and now - start >= _SETTLE:
                return
            sleep(_CYCLE)

    def _off(self, uncertain):
        # Bei einer unbeantworteten Anforderung kann eine späte Antwort
        # eintreffen. Nicht wegwerfen und anschließend fälschlich bestätigen.
        if uncertain and not self._contended:
            self._quiet(_REPLY)
        self._fc.pop(2, None)
        errors = []
        for _ in range(2):
            try:
                self._io(2, 0)
            except Exception as exc:
                errors.append(exc)
                if self._contended:
                    raise
                self._quiet(_REPLY)
        if errors:
            raise errors[0]
        end = self._rx_now() + _FOLLOW
        opened = None
        while self._rx_now() < end:
            sample = self._read_s3()
            now = self._rx_now()
            if now >= end:
                break
            if sample & _FEEDBACK:
                opened = None
            elif opened is None:
                opened = now
            elif now - opened >= .020:
                return
            sleep(_CYCLE)
        raise WireError("Kontakt S3.I1 hat AUS nicht stabil bestätigt.")

    def _program_cycles(self, evaluate, cancel, notify, record=None, *, record_ack_time=False):
        begin = self._rx_now()
        last, changed = begin, begin
        command, followed = False, True  # Nullphase ist bereits bestätigt
        open_samples = 2  # _baseline hat die Ruhelage bereits stabil bestätigt
        previous = None
        while True:
            self._stop(cancel)
            cycle_start = self._rx_now()
            sample = self._read_s3(cancel)
            now = self._rx_now()
            if now - last >= _MAX_CYCLE_GAP:
                raise WireError("Programmzyklus verspätet.")
            actual = bool(sample & _FEEDBACK)
            target = evaluate(sample)
            if type(target) is not bool:
                raise WireError("Ungültiges Ausgangsabbild.")
            open_samples = min(2, open_samples + 1) if not command and not actual else 0
            waiting = target and not command and open_samples < 2
            if waiting:
                target = False  # kein gespeicherter Impuls: im nächsten Zyklus neu auswerten
            if actual == command:
                followed = True
            elif followed or now - changed >= _FOLLOW:
                raise WireError("S3.I1 folgt dem Programmausgang nicht.")
            if target != command:
                command, changed, followed = target, now, False
            self._stop(cancel)
            try:
                latest = last + _MAX_CYCLE_GAP
                submitted = self._rx_now()
                # Zyklische Ausgaben (auch Null) übernehmen STOP bis zum write.
                # Baseline und Abschaltnullen bleiben davon unabhängig.
                self._cycle_write_cancel = cancel
                try:
                    self._io(2, int(command), latest=latest)
                finally:
                    self._cycle_write_cancel = None
                acknowledged = self._rx_now()
            except _Deadline:
                raise WireError("Programmzyklus verspätet.")
            bits = (bool(sample & _SWITCH), command, actual, bool(waiting))
            if record is not None:
                cycle_ms = (now - last) * 1000 if previous is not None else None
                if record_ack_time:
                    record(now - begin, cycle_ms, bits, submitted - begin, acknowledged - begin,
                           acknowledged_at=acknowledged)
                else:
                    record(now - begin, cycle_ms, bits, submitted - begin, acknowledged - begin)
            elif bits != previous:
                notify(f"Programm-RUN · S3.I0={int(bool(sample & _SWITCH))} · "
                       f"S2.Q0 Soll={int(command)} · S3.I1 Rückmeldung={int(actual)}"
                       + (" · Warte auf stabil offenen S3.I1" if waiting else ""))
            previous, last = bits, now
            # Busantworten und deren Schutzfristen zählen zur Zykluszeit.
            remaining = _CYCLE - (self._rx_now() - cycle_start)
            if remaining > 0:
                sleep(remaining)

    def run_program(self, evaluate, cancel, notify, record=None, *, record_ack_time=False, ended=None):
        """record erhält fünf Positionsargumente; nur mit record_ack_time=True
        zusätzlich acknowledged_at (absolute monotonic-Sekunden).

        ended() ist eine nicht blockierende Diagnose, vor der abschließenden Nullphase.
        """
        def cycles():
            notify("Hardwareprogramm läuft bis STOP oder Schutzabschaltung.")
            self._program_cycles(evaluate, cancel, notify, record, record_ack_time=record_ack_time)
        self._operate(cycles, cancel, notify, ended=ended)

    def _operate(self, cycles, cancel, notify, *, ended=None):
        with self._exclusive():
            self._open()
            if not self._confirmed or self._faulted or self._contended:
                raise WireError("Keine Einmalfreigabe für den isolierten Prüfstand.")
            self._confirmed = False
            touched = stopped = off_verified = False
            previous = None
            try:
                try:
                    notify("Prüfe Busruhe und Identnummern von S2/S3.")
                    self._start(cancel)
                    self._identify(cancel)
                    self._stop(cancel)
                    notify("Parametriere S3 und S2 mit Watchdog; prüfe Nullphase.")
                    self._stop(cancel)
                    touched = True
                    for a in (3, 2):
                        self._configure(a, cancel)
                    for a, ident in _IDS.items():
                        self._stop(cancel)
                        d = self._diag(a)
                        if (d is None or d.identNumber != ident or d.masterAddr != _MASTER
                                or d.b0 != 0 or d.b2 != 0 or d.b1 != (d.B1_ONE | d.B1_WD)):
                            raise WireError(f"S{a}: Betriebsbereitschaft/Watchdog nicht bestätigt.")
                    # Nach notify erneut Null und offenen Kontakt prüfen.
                    notify("Prüfe stabile Nullwerte und offenen Kontakt vor EIN.")
                    self._baseline(cancel)
                    cycles()
                except _Stop:
                    stopped = True
                except BaseException as exc:
                    previous = exc
                    raise
                finally:
                    if ended is not None:
                        try:
                            ended()
                        except BaseException:
                            pass  # Beobachtung darf AUS und Originalfehler nicht beeinflussen.
                    if touched:
                        try:
                            self._off(previous is not None)
                            off_verified = True
                        except BaseException as exc:
                            # Diagnose erst nach dem Abschaltversuch formatieren.
                            # Platz für einen zusätzlichen Schließfehler lassen.
                            prior = f"Zuvor: {_fault_detail(previous)} " if previous is not None else ""
                            raise WireError(
                                "AUS nicht eindeutig verifiziert! Unabhängig physisch abschalten; "
                                f"keine weitere Freigabe. {prior}AUS: {_fault_detail(exc)}"
                            ) from exc
            except BaseException as exc:
                self._faulted = True
                status = " AUS über S3.I1 verifiziert." if off_verified else ""
                try:
                    notify(f"Testfehler: {exc}{status}")
                except Exception:
                    pass  # Fehler im Meldekanal darf die Ursache nicht verdecken.
                raise
            if touched:
                notify("STOP: AUS über S3.I1 verifiziert." if stopped
                       else "Test beendet: AUS über S3.I1 verifiziert.")
            elif stopped:
                notify("STOP vor Parametrierung, kein EIN gesendet.")
