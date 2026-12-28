"""Begrenzte Mischprofil-Prüfung. Ohne Port nur offline, keine Sollausgänge ungleich null."""

import argparse
from hashlib import sha256
from pathlib import Path
import secrets
import signal
import sys
from time import monotonic_ns

from dp_diagnosis import MixedDiagnosticLink, RustDiagnosis, UNBOUND, WATCHDOG
from dp_profile import MAX_BYTES, ProfileScan, check
from live_wire import _pinned_port, _REPLY, _Stop, WireError
from project_versions import read_regular_file
from runner_shadow import ShadowTrace
from runtime import ScanError
from shadow_events import ShadowEvents, reason
import shadow_lock


_SYNC_NS = 4_000_000_000
_FRESH_NS = 300_000_000
_RUN_NS = 10_000_000_000
_END_NS = 600_000_000


class _ShadowLink(MixedDiagnosticLink):
    """Eigener, einmaliger Buskontext. Die E/A-Methode nimmt keinen Sollwert an."""

    _standard_only = True

    def __init__(self, port, scan, events=None, progress=None):
        super().__init__(port)
        self._events = events
        self._progress = progress
        self._scan = scan
        self._master = scan.plan.master
        self._stations = scan.plan.stations
        self._used = False

    def _mark(self, phase, **details):
        if self._events is not None:
            self._events.mark(phase, **details)

    def __exit__(self, *args):
        try:
            return super().__exit__(*args)
        except (Exception, KeyboardInterrupt, SystemExit) as exc:
            self._mark("Schließen des Adapters fehlgeschlagen", error=exc)
            raise

    def _receive(self, address, diagnostic, data):
        try:
            return super()._receive(address, diagnostic, data)
        except (Exception, KeyboardInterrupt, SystemExit):
            # Ein unlesbarer Anfang kann Fremdverkehr im bereits gelesenen
            # Rest verdecken. Eine spätere Busruhe klärt den Puffer nicht.
            if data:
                self._contended = True
            raise

    def _verify(self, a, layout, *, ready):
        self._guard()
        if ready and not self._verified:
            # Schon die erste Bereitschaftsantwort kann im Decoder warten.
            # Das 300-ms-Fenster beginnt daher vor ihrer Anforderung.
            self._deadline = min(self._deadline, self._last + _FRESH_NS)
        d = self._diag(a)
        if d is None or d.ident != layout.ident:
            raise WireError(f"S{a}: Identnummer fehlt oder weicht ab.")
        if ready:
            if d.master != self._master or d.phase() != WATCHDOG:
                raise WireError(f"S{a}: Betriebsbereitschaft/Watchdog nicht bestätigt.")
        elif d.phase() != UNBOUND:
            raise WireError(f"S{a}: bereits gebunden oder unklarer Ausgangszustand.")

    def _ack(self, request):
        frame = self._exchange(request)
        if frame is None or frame.sd != self._fdl.FdlTelegram.SC:
            raise WireError(f"S{request.da}: Kurzquittung fehlt.")
        self._accepted(request)

    def _configure(self, address, layout):
        dp = self._dp
        prm = dp.DpTelegram_SetPrm_Req(address, self._master)
        prm.identNumber = layout.ident
        prm.stationStatus |= prm.STA_WD
        prm.wdFact1, prm.wdFact2, prm.minTSDR = 100, 1, 30
        prm.addUserPrmData(bytes(5))
        self._ack(prm)
        self._guard()
        cfg = dp.DpTelegram_ChkCfg_Req(address, self._master)
        for value in layout.config:
            cfg.addCfgDataElement(dp.DpCfgDataElement(value))
        self._ack(cfg)

    def _round(self):
        replies = {}
        for address, layout in self._verified:
            self._guard()
            request = self._dp.DpTelegram_DataExchange_Req(
                address, self._master, du=bytes(layout.output_bytes))
            frame = self._exchange(request)
            self._guard()
            if (frame is None or frame.fc != 8 or frame.dae or frame.sae
                    or len(frame.du or b"") != layout.input_bytes):
                raise WireError(f"S{address}: Data_Exchange fehlt oder ist nicht eindeutig.")
            self._accepted(request)
            replies[address] = bytes(frame.du)
        return replies

    def _now(self):
        now = monotonic_ns()
        if type(now) is not int or now < 0:
            raise WireError("Ungültige Prüfuhr.")
        if now < self._last:
            raise WireError("Rückläufige Prüfuhr.")
        self._last = now
        return now

    def _write_guard(self):
        # Nach der Serialisierung auch den Empfang erneut prüfen, dann STOP und Zeit.
        self._check_receive()
        return self._guard()

    def _check_stop(self):
        if not self._ending:
            self._stop(self._cancel)
            if self._scan.stop_generation != self._generation:
                raise WireError("STOP-Generation geändert.")

    def _guard(self):
        # Der Abbruch-Callback liest nur Flags. Seine Laufzeit mitzählen
        # und auch einen STOP während der Zeitabfrage noch erkennen.
        self._check_stop()
        if self._now() >= self._deadline:
            raise WireError("Zeitgrenze des Prüflaufs erreicht.")
        self._check_stop()
        return False

    def _finish(self, uncertain):
        if self._contended:
            raise WireError("Bus nicht exklusiv. Keine weiteren Telegramme.")
        self._guard()
        if uncertain:
            self._quiet(_REPLY, self._guard)
        self._fc.clear()
        for _ in range(2):
            self._round()
        self._guard()

    def _shutdown(self, uncertain):
        try:
            try:
                # Kein neues Budget nach STOP, Phasenmeldung oder Busruhe.
                if self._verified:
                    self._deadline = self._now() + _END_NS
                    self._ending = True
            finally:
                self._scan.stop()
        finally:
            try:
                if self._progress is not None:
                    self._progress.phase("Abschluss · Nulltransfer noch nicht bestätigt")
            finally:
                if self._ending:
                    try:
                        self._finish(uncertain)
                    except (Exception, KeyboardInterrupt, SystemExit) as exc:
                        raise WireError(f"Abschluss-Nulltransfer nicht bestätigt: {reason(exc)}") from exc

    def run(self, rounds, cancel):
        with self._exclusive():
            self._open()
            if self._used or self._scan.mode != "STOP" or self._scan.stop_generation:
                raise WireError("Kein frischer Prüflauf.")
            if type(rounds) is not int or not 1 <= rounds <= 256 or len(self._stations) > 3:
                raise WireError("Nur 1–256 Runden und höchstens drei Stationen.")
            self._used = True
            self._last = 0
            self._generation = self._scan.stop_generation
            self._cancel = cancel
            self._ending = False
            self._deadline = self._now() + _SYNC_NS
            trace = ShadowTrace()
            trace.claim()
            configuring = None
            closing_only = None
            complete = False
            self._verified = []
            self._cycle_write_cancel = self._write_guard
            phase, number = "Busruhe und Typabgleich", None
            try:
                if self._progress is not None:
                    self._progress.phase(phase)
                self._guard()
                self._start(self._guard)
                for _ in range(2):
                    for address, layout in self._stations:
                        self._verify(address, layout, ready=False)
                for address, layout in self._stations:
                    self._guard()
                    phase = "Parametrierung und Bereitschaft"
                    if self._progress is not None:
                        self._progress.phase(f"{phase} · S{address}")
                    configuring = address
                    self._configure(address, layout)
                    self._verify(address, layout, ready=True)
                    # Ident, Bindung und Watchdog stimmen. Auch bei STOP im
                    # Empfang die bisherigen Abschluss-Nullversuche erhalten,
                    # aber die Station nicht als bereit für den Lauf melden.
                    self._verified.append((address, layout))
                    configuring = None
                    closing_only = address
                    self._guard()
                    self._mark("Bereitschaft bestätigt", address=address, before_record=self._guard)
                    closing_only = None
                self._guard()
                if self._progress is not None:
                    self._progress.phase("Vorrunden · nur Nullanforderungen")
                end = self._last + _RUN_NS
                previous = None
                for index in range(rounds + 2):
                    phase, number = ("Vorrunde", index + 1) if index < 2 else ("Rechenrunde", index - 1)
                    self._guard()
                    self._deadline = min(end, self._last + _FRESH_NS)
                    if previous is not None:
                        self._deadline = min(self._deadline, previous + _FRESH_NS)
                    replies = self._round()
                    if index < 2:
                        if index == 1:
                            self._mark("Beide Vorrunden beantwortet")
                        continue  # zwei vollständige Nullrunden vor RUN, keine Altwerte übernehmen
                    self._guard()
                    stamp = self._last
                    inputs, calculated = self._scan.evaluate(replies, now_ns=stamp, with_inputs=True)
                    self._guard()
                    if self._scan.mode != "RUN":
                        raise WireError("Kein bestätigter RUN-Scan.")
                    trace.record(stamp, inputs, {a: calculated[a] if layout.output_bytes else None
                                                for a, layout in self._stations})
                    self._guard()
                    previous = stamp
                    if self._progress is not None:
                        self._progress.scan(trace.count, stamp, trace.intervals())
                        self._guard()
                complete = True
            except (Exception, KeyboardInterrupt, SystemExit) as exc:
                if closing_only is not None:
                    self._mark("Keine Lauffreigabe · Diagnose nur für Abschluss-Nulltransfer",
                               address=closing_only, error=exc)
                    raise
                if configuring is not None:
                    failure = WireError("Parametrierung begonnen, Bereitschaft und Nulltransfer nicht bestätigt: "
                                        f"{reason(exc)}")
                    self._mark("Parametrierung", address=configuring, error=failure)
                    raise failure from exc
                self._mark(phase, number=number, error=exc)
                raise
            finally:
                try:
                    self._shutdown(not complete)
                except (Exception, KeyboardInterrupt, SystemExit) as exc:
                    self._mark("Abschlussfehler", error=exc)
                    raise
                else:
                    if closing_only is not None:
                        self._mark("Beide Abschlussrunden beantwortet · einschließlich Station ohne Lauffreigabe",
                                   address=closing_only)
                    elif self._verified:
                        self._mark("Beide Abschlussrunden beantwortet · nur Stationen mit bestätigter Bereitschaft")
                    else:
                        self._mark("Keine bestätigte Station für Abschlussrunden")
                finally:
                    self._cycle_write_cancel = None
            self._stop(cancel)
            return trace


def _run(port, scan, rounds, *, events=None, service=False, diagnosis=None):
    stopped = False

    def stop(signum, frame):
        nonlocal stopped
        stopped = True

    def exchange(cancel, progress=None):
        if cancel():
            raise _Stop()
        arm()
        if cancel():
            raise _Stop()
        with _pinned_port(port) as pinned:
            if cancel():
                raise _Stop()
            link = _ShadowLink(pinned, scan, events, progress)
            link.diagnosis_check = diagnosis
            link._open_cancel = cancel
            with link:
                return link.run(rounds, cancel)

    with shadow_lock.restart_lock() as arm:
        previous = {}
        try:
            signals = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP) if service else (signal.SIGINT, signal.SIGTERM)
            for sig in signals:
                previous[sig] = signal.signal(sig, stop)
            if service:
                from shadow_service import Terminal, supervise
                trace = supervise(exchange, lambda: stopped, Terminal(), events.service_identity, rounds)
            else:
                trace = exchange(lambda: stopped)
        finally:
            for sig, old in previous.items():
                signal.signal(sig, old)
        if stopped:
            raise _Stop()
        if trace.count != rounds:
            raise WireError("Anzahl der bestätigten Rechenrunden stimmt nicht.")
    return trace


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("profile", type=Path, nargs="?")
    source.add_argument("--console", action="store_true", help="Mischprofil explizit in den RAM übernehmen")
    parser.add_argument("--service", action="store_true",
                        help="Begrenzter Vordergrunddienst mit stand/stop während des bestätigten Nullversuchs")
    parser.add_argument("--port", type=Path, action="append")
    parser.add_argument("--rounds", type=int, action="append")
    parser.add_argument("--rust-scan", action="store_true")
    parser.add_argument("--rust-diagnosis", action="store_true", help="Standarddiagnose zusätzlich mit Rust prüfen")
    args = parser.parse_args(argv)
    active = args.port is not None or args.rounds is not None
    if args.service and not (args.console and active):
        parser.error("--service erfordert --console, --port und --rounds.")
    if active:
        if (not args.port or len(args.port) != 1 or not args.port[0].is_absolute()
                or not args.rounds or len(args.rounds) != 1 or not 1 <= args.rounds[0] <= 256):
            parser.error("Genau ein absoluter Port und 1–256 Runden erforderlich.")
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            parser.error("Interaktive Terminalbestätigung erforderlich.")
        port, rounds = args.port[0], args.rounds[0]
    job = None
    try:
        diagnosis = RustDiagnosis() if args.rust_diagnosis else None
        if diagnosis is not None:
            print("Rust-Gegenprüfung der Standarddiagnose gewählt.")
        backend = None
        if args.rust_scan:
            from rust_scan import RustScan
            backend = RustScan()
        if args.console:
            from profile_console import select_profile
            job = select_profile(sys.stdin, sys.stdout, allow_shadow=active, rust_backend=backend)
            if job is None:
                return 0
            raw = job.source
            print(f"Gewählter RAM-Stand: {job.installation}")
        else:
            raw = read_regular_file(args.profile, MAX_BYTES)
        scan = ProfileScan(raw, rust_backend=backend)
        digest = sha256(raw).hexdigest()
        print(check(raw, []))
        print(f"Profil SHA-256: {digest} · Scankern: {'Rust' if scan.native else 'Python'}")
        if backend is not None:
            print("Eingangsdekodierung: " + ("Rust" if scan.native_inputs else "Python"))
        if not active:
            print("Nur Plananzeige. Kein Adapter geöffnet.")
            return 0
        if len(scan.plan.stations) > 3:
            parser.error("Maximal drei Stationen im aktiven Prüflauf.")
        from runner_service import canonical_json
        target = canonical_json(scan.document())
        if job is not None and job.target != target:
            raise ValueError("RAM-Ziel passt nicht zum Prüfprofil des Scans. Kein Adapter geöffnet.")
        target_digest = sha256(target).hexdigest()
        shadow_lock.check_available()
        print(f"AKTIVER BUSZUGRIFF · {str(port)!r} · {rounds} Rechenrunden · 19200 Baud 8E1")
        print("Parametriert Stationen mit Watchdog und sendet Nullanforderungen. Ausgänge können abschalten!")
        print("Nur mit gesonderter Freigabe, bestätigter Verdrahtung, isoliertem Bus, freiem Master,")
        print("getrennten Lasten und unabhängiger Abschaltung. Kein weiterer Master oder Live-Dienst.")
        key = f"NULLRUN M{scan.plan.master} " + " ".join(f"S{a}" for a in scan.plan.addresses)
        key += f" {rounds} {digest[:12]}"
        if job is not None:
            key += f" {job.installation}"
        if args.service:
            print("Vordergrunddienst · während des Versuchs: stand oder stop mit Enter. "
                  "Jede andere Eingabe bricht ab. Kein automatischer Wiederanlauf.")
            key += " DIENST"
        key += " " + secrets.token_hex(8)
        if input(f"Zum einmaligen Start exakt eingeben: {key}\n") != key:
            raise ValueError("Keine Bestätigung. Kein Adapter geöffnet.")
        events = ShadowEvents(digest, job.installation if job else None, target_digest=target_digest)
        try:
            trace = _run(port, scan, rounds, events=events, service=args.service, diagnosis=diagnosis)
        except (Exception, KeyboardInterrupt, SystemExit) as exc:
            events.failed(exc)
            print(events.report(), file=sys.stderr)
            print("Vor Ort prüfen. Eine angelegte Mischprofil-Sperre kann bestehen bleiben.", file=sys.stderr)
            return 1
        events.mark("Versuch beendet · Rechenrunden:", number=trace.count)
        print(events.report())
    except (KeyboardInterrupt, EOFError, _Stop):
        print("Abbruch · kein vollständiger Lauf. Zustand vor Ort prüfen.", file=sys.stderr)
        return 1
    except (ImportError, OSError, ValueError, WireError, ScanError) as exc:
        print(f"Prüflauf fehlgeschlagen: {exc}", file=sys.stderr)
        return 1
    print("STOP · zwei Abschlussrunden mit Nullanforderungen beantwortet. Keine physische AUS-Bestätigung.")
    if job is not None:
        print(f"Geprüfter RAM-Stand: {job.installation} · Datei SHA-256: {digest}")
    print(trace.report())
    print(events.comparison_line(rounds))
    return 0


if __name__ == "__main__":
    sys.exit(main())
