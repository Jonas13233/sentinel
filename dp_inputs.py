"""Begrenzte Eingangsprüfung: M0, Diagnose S1–3, nur S3 einrichten und lesen."""

import argparse
from pathlib import Path
import secrets
import signal
import sys
from time import monotonic_ns

from dp_profile import _plan
from dp_shadow import _FRESH_NS, _RUN_NS, _SYNC_NS, _SetupLink, _ZeroDX
from sentinel.monitoring.input_report import report
from sentinel.native.rust_fdl import RustDiagRequest, RustDXInput, RustFDL, RustSetup, RustZeroDX
from sentinel.profibus.dp_diagnosis import RustDiagnosis, UNBOUND, WATCHDOG, _Reply
from sentinel.profibus.live_wire import _pinned_port, _Stop, WireError
from sentinel.services.restart_lock import restart_lock


_PLAN = _plan(0, [{"address": a, "ident": 21 if a == 3 else 23} for a in (1, 2, 3)])
_ROOT = Path(__file__).resolve().parent / ".sentinel-eingang"
_MARKER = "eingang.lockout"


class _InputLink(_SetupLink):
    """Kein RUN, keine Sollwerte. Bei Abbruch keine weiteren Aufträge."""

    _standard_only = True

    def __init__(self, port, cancel):
        super().__init__(port, _PLAN)
        self._open_cancel = cancel
        self._used = False
        self._last = 0
        self.fdl_check = RustFDL()
        self.diagnosis_check = RustDiagnosis()
        self.diag_request_check = RustDiagRequest()
        self.setup_check = RustSetup()
        self._zero = RustZeroDX()
        self._dx_input = self._start_dx_input = RustDXInput()

    def _now(self):
        stamp = monotonic_ns()
        if type(stamp) is not int or stamp < self._last:
            raise WireError("Ungültige oder rückläufige Prüfuhr.")
        self._last = stamp
        return stamp

    def _guard(self):
        self._stop(self._open_cancel)
        if self._now() >= self._deadline:
            raise WireError("Zeitgrenze des Eingangsversuchs erreicht.")
        self._stop(self._open_cancel)
        return False

    def _write_guard(self, latest):
        super()._write_guard(latest)
        if self._contended or self._serial.in_waiting:
            self._activity("Fremdverkehr vor dem Schreiben.")
        self._guard()

    def _identify(self, stations):
        for index in range(7):
            for address, layout in stations:
                self._guard()
                diag = self._diag(address)
                self._guard()
                if diag is None and index < 5:
                    continue
                if diag is None or diag.ident != layout.ident or diag.phase() != UNBOUND:
                    raise WireError(f"S{address}: Typ und ungebundener Zustand nicht bestätigt "
                                    f"(Diagnose {index + 1}/7).")

    def _sample(self):
        expected = _ZeroDX(3, 0, self._fc[3], 0, self._zero)
        request = self._dp.DpTelegram_DataExchange_Req(3, 0, du=b"")
        frame = self._exchange(request, expected=expected)
        if (type(frame) is not _Reply or frame.fc != 8 or frame.dae or frame.sae
                or type(frame.du) is not bytes or len(frame.du) != 4):
            raise WireError("S3: Keine eindeutige 32-Bit-Eingangsantwort.")
        self._accepted(expected)
        return int.from_bytes(frame.du, "little")

    def _capture(self):
        self._deadline = self._now() + _SYNC_NS
        self._start(self._guard)
        self._identify(_PLAN.stations)
        self._guard()
        self._configure(3, _PLAN.stations[-1][1], None)
        self._guard()
        self._deadline = min(self._deadline, self._last + _FRESH_NS)
        diag = self._diag(3)
        self._guard()
        if diag is None or diag.ident != 21 or diag.master != 0 or diag.phase() != WATCHDOG:
            raise WireError("S3: Bereitschaft und Watchdog nicht bestätigt.")

        # Zwei Vorrunden verwerfen. Ein Zeitstempel jeweils nach geprüfter Antwort.
        start = self._last
        samples = []
        for index in range(258):
            self._deadline = min(start + _RUN_NS, self._last + _FRESH_NS)
            self._guard()
            value = self._sample()
            self._guard()
            if index >= 2:
                samples.append((self._last, value))

        # Kein weiterer DX und keine automatische Reparametrierung. Nach mehr
        # als einer Watchdogperiode muss S3 wieder ungebunden antworten.
        self._deadline = self._last + _SYNC_NS
        self._quiet(1.25, self._guard)
        self._guard()
        if self._last - samples[-1][0] < 1_250_000_000:
            raise WireError("Wartezeit nach dem letzten Eingangsbild nicht bestätigt.")
        self._fc.clear()
        self._identify(_PLAN.stations[-1:])
        return tuple(samples)

    def capture(self):
        with self._exclusive():
            if self._used:
                raise WireError("Eingangsversuch bereits verbraucht.")
            self._used = True
            self._cycle_write_cancel = self._guard
            try:
                return self._capture()
            finally:
                self._cycle_write_cancel = None


def _run(port):
    stopped = False

    def stop(signum, frame):
        nonlocal stopped
        stopped = True

    def cancelled():
        return stopped

    previous = {}
    try:
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            previous[sig] = signal.signal(sig, stop)
        with restart_lock(_ROOT, _MARKER, "Eingangsversuch", WireError,
                          release_if=lambda: not stopped) as arm:
            arm()
            if stopped:
                raise _Stop()
            with _pinned_port(port) as pinned:
                with _InputLink(pinned, cancelled) as link:
                    samples = link.capture()
            lines = report(samples)
            if stopped:
                raise _Stop()
    finally:
        for sig, old in previous.items():
            signal.signal(sig, old)
    if stopped:
        raise _Stop()
    return lines


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--port", type=Path, action="append", help="Aktiv nur nach Terminalbestätigung")
    args = parser.parse_args(argv)
    print("M0 · 19200 Baud 8E1 · Diagnose S1/S2 0x0017 und S3 0x0015 · je 5+2")
    print("Nur S3: Set_Prm (Watchdog 1 s), Chk_Cfg 00 13, Bereitschaftsdiagnose,")
    print("2+256 Eingangsabfragen ohne Ausgangsbytes, 1,25 s Pause, 5+2 Diagnosen.")
    if not args.port:
        print("Nur Plananzeige. Kein Adapter geöffnet.")
        return 0
    if len(args.port) != 1 or not args.port[0].is_absolute():
        parser.error("Genau ein absoluter Adapterpfad erforderlich.")
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        parser.error("Lokale Terminalbestätigung erforderlich.")
    port = args.port[0]
    try:
        print(f"AKTIVER BUSZUGRIFF: {str(port)!r} · kein Ausgangsauftrag · kein Wiederanlauf")
        print("Nur isoliert, Adressen und Typen geprüft, Lasten getrennt, M0 frei,")
        print("kein anderer Master oder Dienst, unabhängige Abschaltung in Reichweite.")
        print("Abbruch mit Ctrl+C. Nach Fehler Sperre und Prüfstand vor Ort prüfen.")
        code = "EINGANG M0 DIAG123 PRM3 CFG3 I32 WD " + secrets.token_hex(4)
        if input(f"Zum Bestätigen exakt eingeben: {code}\n") != code:
            print("Abgebrochen. Kein Adapter geöffnet.", file=sys.stderr)
            return 1
        lines = _run(port)
        print("S1/S2/S3 Typabgleich bestätigt. S3 Watchdog gemeldet, nach Pause ungebunden.")
        print(*lines, sep="\n")
        return 0
    except (_Stop, KeyboardInterrupt, EOFError):
        print("Abgebrochen. Kein bestätigter Abschluss.", file=sys.stderr)
    except (OSError, ImportError, ValueError, WireError) as exc:
        print(f"Eingangsversuch nicht bestätigt: {exc}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
