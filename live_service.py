"""HTTPS-only control panel for the commissioned bench; isolated from simulator code."""
import argparse
import hashlib
import hmac
import json
import os
import re
import secrets
import signal
import ssl
import threading
import time
from collections import deque
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import IPv4Address
from math import ulp
from pathlib import Path
from typing import NamedTuple, Optional

from sentinel.services.live_access import Principal, configure_access
from server import LAN_NETWORKS, ROOT
from runtime import _BenchProgram, _BenchScan, compile_bench_program

_PROGRAM_FRESH = .350  # Sekunden seit der letzten Busquittung
_RECORD_RETRY_S = .001  # reale Sekunden, unabhängig von der Diagnoseuhr
_RECORD_RETRIES = 5
_WAIT_SLICE_MS = 100
_WAIT_SLICES = 8
_WAIT_MAX_MS = _WAIT_SLICE_MS * _WAIT_SLICES
_MAX_SAFE_INTEGER = (1 << 53) - 1
_RUN_ID = re.compile(r"[0-9a-f]{32}")
_HTTP_TICKET_KEY = secrets.token_bytes(32)
_POST_FIELDS = {
    "stop": set(),
    "reset": {"ticket", "confirmed"},
    "program": {"installed_id", "source", "ticket", "confirmed"},
    "install-preview": {"project"},
    "install": {"project", "expected_id", "ticket", "confirmed"},
}


class _AccessDenied(PermissionError):
    pass


def _role_allows(principal: Principal, action: str) -> bool:
    if action in ("install", "install-preview"):
        return principal.role == "Leitung"
    if action == "program":
        return principal.can_program
    return action == "reset" and principal.can_reset


def _check_job_principal(action: str, principal: Optional[Principal]):
    # None ist ausschließlich für interne Bench-Aufrufe ohne HTTP zulässig.
    if principal is not None and (not _role_allows(principal, action) or not principal.valid_at(time.time())):
        raise _AccessDenied("Zugriff nicht erlaubt.")


def _canonical_source(source):
    return source.replace("\r\n", "\n").replace("\r", "\n")


def _checked_source(source):
    if type(source) is not str or len(source) > 4096:
        raise ValueError("Hardwareprogramm: höchstens 4096 Zeichen.")
    try:
        source.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("Hardwareprogramm ist kein gültiger UTF-8-Text.") from None
    return _canonical_source(source)


def _program_identity(source):
    payload = ("sentinel-bench-st-v1\n" + _canonical_source(source)).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _new_id(excluding):
    while (value := secrets.token_hex(16)) == excluding:
        pass
    return value


def _valid_id(value):
    return type(value) is str and _RUN_ID.fullmatch(value) is not None


def _http_ticket(raw: str, principal: Principal) -> str:
    fields = ("sentinel-http-ticket-v1", principal.name, principal.role, raw)
    encoded = (field.encode("utf-8", "surrogatepass") for field in fields)
    payload = b"".join(len(field).to_bytes(4, "big") + field for field in encoded)
    return hmac.new(_HTTP_TICKET_KEY, payload, hashlib.sha256).hexdigest()[:32]


def _compile_install(project):
    if (type(project) is not dict or set(project) != {"version", "addresses", "program"}
            or type(project["version"]) is not int or project["version"] != 1):
        raise ValueError("Genau ein V1-Prüfstandsprojekt erforderlich.")
    addresses = project["addresses"]
    if (type(addresses) is not list or len(addresses) != 2
            or any(type(a) is not int for a in addresses) or addresses != [2, 3]):
        raise ValueError("Prüfstandsprofil verlangt die Adressen [2, 3].")
    program = compile_bench_program(_checked_source(project["program"]))
    return program, _program_identity(program.source)


def preview_install(project):
    program, sha256 = _compile_install(project)
    return {"sha256": sha256, "outputs": [program(sample) for sample in range(4)]}


def _unique_json_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("Doppelter JSON-Schlüssel.")
        obj[key] = value
    return obj


def _reject_json_constant(_):
    raise ValueError("Ungültiger JSON-Wert.")


class _ResetJob(NamedTuple):
    principal: Optional[Principal]


class _Installed(NamedTuple):
    id: str
    sha256: str
    program: _BenchProgram

    def identity(self):
        return {"id": self.id, "sha256": self.sha256}


class _FeedbackSample(NamedTuple):
    run_id: str
    cycle: int
    acknowledged_at: float
    sample_to_ack_ms: float
    expected: Optional[bool]
    actual: bool
    command: bool
    waiting: bool


class _ProgramRun:
    def __init__(self, program, identity):
        self.identity = identity
        self.ended = False
        self.stop_requested = False
        self.stop_at = None
        self.acknowledged_at = None
        self.cycles = self.intervals = 0
        self.min_ms = self.max_ms = None
        self.total_ms = 0.0
        self.feedback = None
        self._feedback_first_record = True
        self._feedback_origin = None
        self._feedback_time_floor = None
        self.final_note = None
        self._scan = _BenchScan(program)

    def evaluate(self, sample):
        if self.ended:
            raise RuntimeError("Prüfstandslauf ist beendet.")
        return self._scan(sample)

    def finish(self):
        # Vor Wire._off: Endsignal und Runtime-STOP, ohne Bench-Sperre oder I/O.
        self.ended = True
        self._scan.finish()

    def record(self, acknowledged_at, cycle_ms):
        self.acknowledged_at = acknowledged_at
        self.cycles += 1
        if cycle_ms is not None:
            self.intervals += 1
            self.total_ms += cycle_ms
            self.min_ms = cycle_ms if self.min_ms is None else min(self.min_ms, cycle_ms)
            self.max_ms = cycle_ms if self.max_ms is None else max(self.max_ms, cycle_ms)

    def record_feedback(self, elapsed, bits, submitted, acknowledged, acknowledged_at):
        previous, first = self.feedback, self._feedback_first_record
        self.feedback, self._feedback_first_record = None, False
        run_id = self.identity.get("id") if type(self.identity) is dict else None
        if (type(run_id) is not str or _RUN_ID.fullmatch(run_id) is None
                or type(self.cycles) is not int or not 1 <= self.cycles <= _MAX_SAFE_INTEGER
                or type(bits) is not tuple or len(bits) != 4
                or any(type(bit) is not bool for bit in bits)):
            return
        _, command, actual, waiting = bits
        if (any(type(t) not in (int, float) for t in (elapsed, submitted, acknowledged, acknowledged_at))
                or not 0 <= elapsed <= submitted <= acknowledged <= acknowledged_at <= _MAX_SAFE_INTEGER):
            return
        sample_to_ack = acknowledged - elapsed
        start = acknowledged_at - acknowledged
        # Wire leitet beide Zeiten aus derselben Quittung ab. Nur Rundungsreste
        # in der Auflösung der absoluten Uhr zulassen, auch über Probenlücken.
        resolution = ulp(acknowledged_at)
        origin = self._feedback_origin
        if origin is not None and abs(start - origin[0]) > max(resolution, origin[1]):
            return
        # Eine Lücke verwirft den Sollvorgänger, nicht die letzte valide Quittungszeit.
        if self._feedback_time_floor is not None:
            floor_elapsed, floor_at = self._feedback_time_floor
            tolerance = max(resolution, ulp(floor_at))
            ack_gap = acknowledged_at - floor_at
            if (elapsed < floor_elapsed or ack_gap < 0 or sample_to_ack - ack_gap > tolerance
                    or (previous is not None and abs(start - (floor_at - floor_elapsed)) > tolerance)):
                return
        expected = False if first and self.cycles == 1 else None  # bestätigte Nullphase
        if previous is not None:
            if previous.run_id != run_id or previous.cycle + 1 != self.cycles:
                return
            expected = previous.command
        if ((self.cycles == 1 and (actual or waiting))
                or (waiting and (command or expected is True))):
            return
        if origin is None:
            self._feedback_origin = start, resolution
        self._feedback_time_floor = acknowledged, acknowledged_at
        # Nach einer Lücke bestätigt dieser Record erst den Befehl für die
        # nächste Abtastung; er selbst hat noch keinen belegten Sollwert.
        self.feedback = _FeedbackSample(run_id, self.cycles, acknowledged_at, sample_to_ack * 1000,
                                        expected, actual, command, waiting)


class Bench:
    def __init__(self, factory, interval=30, lockfile=None):
        self.factory = factory
        self.interval = interval
        self.lock = threading.Condition()
        # Nur für Auftragsübergänge und Abbruchsignal. Darunter nie auf
        # Bench.lock warten oder I/O ausführen.
        self._control = threading.Lock()
        self._stops_in_flight = 0
        self._reset_decided = False
        self.cancel = threading.Event()
        self.closed = False
        self.busy = "idle"
        self.stations = {}
        self.scanned_at = None
        self.expires = 0
        self.scan_error = None
        self.lockfile = lockfile
        self._reset_pending = (lockfile.with_name(f".{lockfile.name}.reset-pending")
                               if lockfile is not None else None)
        if self._reset_pending is not None and self._reset_pending.exists():
            self.lockout = True
            self.message = "Schalten gesperrt: Vorheriger Reset nicht abgeschlossen. Prüfstand kontrollieren."
        elif lockfile is not None and lockfile.exists():
            self.lockout = True
            self.message = "Schalten gesperrt: " + (lockfile.read_text()[:300] or "Prüfstand kontrollieren.")
        else:
            self.lockout = False
            self.message = "Warte auf Diagnose."
        self.next_scan = 0
        self.pending = None
        self.edges = deque(maxlen=32)
        self.edge_revision = 0
        self.waiters = threading.BoundedSemaphore(4)
        self.last_bits = None
        self.cycle_ms = None
        self.peak_ms = None
        self.program_run = self.last_program = None
        self._installed = None
        self.ticket = secrets.token_hex(16)
        self.thread = threading.Thread(target=self.worker)
        self.thread.start()

    def ready(self):
        return (not self.closed and not self._stops_in_flight and self.busy == "idle"
                and self.scan_error is None and time.monotonic() < self.expires and self.stations.get(2) == 0x17
                and self.stations.get(3) == 0x15
                and self.stations in ({2: 23, 3: 21}, {1: 23, 2: 23, 3: 21}))

    def enabled(self):
        return not self.lockout and self.ready()

    def state(self):
        with self.lock:
            message = ("Reset bereits entschieden; Bereinigung noch nicht abgeschlossen. "
                       "Sperre bleibt bis dahin aktiv." if self._reset_decided else self.message)
            state = {"enabled": self.enabled(), "busy": self.busy, "message": message,
                     "edges": list(self.edges), "cycle_ms": self.cycle_ms, "peak_ms": self.peak_ms,
                     "edge_revision": self.edge_revision, "wait_ms": 0,
                     "locked": self.lockout, "can_reset": self.lockout and self.ready(),
                     "scanned_at": self.scanned_at, "scan_error": self.scan_error, "ticket": self.ticket,
                     "stations": [{"address": a, "ident": i} for a, i in sorted(self.stations.items())],
                     "installed": None if self._installed is None else self._installed.identity(),
                     "program_status": self._program_status()}
            state["feedback_status"] = self._feedback_status(state["program_status"])
            return state

    def _program_status(self):
        active, history = self.program_run, self.last_program
        run = active or history
        acknowledged_at = run.acknowledged_at if run is not None else None
        now = time.monotonic()
        age_ms = (now - acknowledged_at) * 1000 if acknowledged_at is not None else None
        identity = dict(active.identity) if active is not None and active.identity is not None else None
        if active is None:
            phase = "idle"
        elif active.ended or self._abort_requested(active):
            phase = "stopping"
        elif acknowledged_at is None:
            phase = "checking"
        elif identity is not None and acknowledged_at <= now < acknowledged_at + _PROGRAM_FRESH:
            phase = "running"
        else:
            phase = "stale"
        return {"phase": phase, "candidate": identity if phase == "checking" else None,
                "current": identity if phase == "running" else None,
                "last": dict(history.identity) if history is not None else None, "age_ms": age_ms,
                "cycles": run.cycles if run is not None else 0,
                "min_ms": run.min_ms if run is not None else None,
                "mean_ms": run.total_ms / run.intervals if run is not None and run.intervals else None,
                "max_ms": run.max_ms if run is not None else None}

    def _feedback_status(self, program_status):
        run = self.program_run
        if (program_status["phase"] != "running" or run is None or self.busy != "program"
                or self.lockout or self.scan_error is not None):
            return None
        sample = run.feedback
        if (sample is None or sample.expected is None or sample.run_id != program_status["current"].get("id")
                or sample.cycle != program_status["cycles"] or sample.acknowledged_at != run.acknowledged_at):
            return None
        # Dieselbe Momentaufnahme wie beim Quittungsalter; kein weiterer Uhrzugriff.
        status = {"run_id": sample.run_id, "cycle": sample.cycle,
                  "age_ms": program_status["age_ms"] + sample.sample_to_ack_ms,
                  "expected": sample.expected, "actual": sample.actual,
                  "command": sample.command, "waiting": sample.waiting}
        # Wire-Ende und STOP können auch bei gehaltener Bench-Sperre eintreten.
        return None if run.ended or self._stops_in_flight or self._abort_requested(run) else status

    def install(self, project, expected_id, ticket, confirmed, *, principal: Optional[Principal] = None,
                http_ticket=False):
        if confirmed is not True:
            raise ValueError("Übernahme ausdrücklich bestätigen.")
        if (expected_id is not None and not _valid_id(expected_id)) or type(ticket) is not str:
            raise ValueError("Ungültige Installations-ID oder Ticket.")
        program, sha256 = _compile_install(project)
        if http_ticket:
            with self.lock:
                ticket = self._check_http_ticket(ticket, principal)
        installed = _Installed(_new_id(expected_id), sha256, program)
        next_ticket = _new_id(ticket)
        with self.lock, self._control:
            current_id = None if self._installed is None else self._installed.id
            if expected_id != current_id:
                raise RuntimeError("Installierter Stand hat sich geändert.")
            self._check_program_gate(ticket)
            _check_job_principal("install", principal)
            # Nur der RAM-Stand und das Ticket ändern sich; kein Auftragsübergang.
            self._installed, self.ticket = installed, next_ticket
        return installed.identity()

    def program(self, source, ticket, confirmed):
        # App-interner Pfad; LiveHandler nimmt ausschließlich start_installed an.
        if confirmed is not True:
            raise ValueError("Isolierten Prüfstand ausdrücklich bestätigen.")
        program = compile_bench_program(source)
        try:
            sha256 = _program_identity(source)
        except UnicodeEncodeError:
            # Bestehende interne Annahme ohne öffentlich belegbare Identität.
            identity = None
        else:
            identity = {"id": secrets.token_hex(16), "sha256": sha256}
        next_ticket = secrets.token_hex(16)
        with self.lock:
            self._start_program(program, identity, ticket, next_ticket)

    def start_installed(self, installed_id, source, ticket, confirmed, *, principal: Optional[Principal] = None,
                        http_ticket=False):
        if confirmed is not True:
            raise ValueError("Isolierten Prüfstand ausdrücklich bestätigen.")
        if not _valid_id(installed_id) or type(ticket) is not str:
            raise ValueError("Ungültige Installations-ID oder Ticket.")
        expected_source = _checked_source(source)
        if http_ticket:
            with self.lock:
                ticket = self._check_http_ticket(ticket, principal)
        run_id, next_ticket = _new_id(installed_id), _new_id(ticket)
        with self.lock:
            installed = self._installed
            if installed is None or installed.id != installed_id:
                raise RuntimeError("Erwarteter Stand ist nicht installiert.")
            if expected_source != installed.program.source:
                raise RuntimeError("Entwurf stimmt nicht mit dem installierten Stand überein.")
            identity = {"id": run_id, "sha256": installed.sha256}
            self._start_program(installed.program, identity, ticket, next_ticket, principal=principal)

    def _start_program(self, program, identity, ticket, next_ticket, *, principal: Optional[Principal] = None):
        # Bench.lock bleibt von allen Vorbedingungen bis zur Auftragsanmeldung belegt.
        self._check_program_gate(ticket)
        run = _ProgramRun(program, identity)
        self._accept_job("program", run.evaluate, run, ticket=ticket, principal=principal)
        self.edges.clear()
        self.last_bits = self.cycle_ms = None
        self.peak_ms = None
        self.edge_revision += 1
        self.expires = 0
        self.ticket = next_ticket
        self.message = "Prüfe Identität und Ausgangszustand."
        self.lock.notify_all()

    def reset(self, ticket, confirmed, *, principal: Optional[Principal] = None, http_ticket=False):
        if confirmed is not True:
            raise ValueError("Prüfung vor Ort bestätigen.")
        with self.lock:
            if http_ticket:
                ticket = self._check_http_ticket(ticket, principal)
            if not self.lockout or not self.ready() or ticket != self.ticket:
                raise RuntimeError("Kein Reset möglich; neuen Status abwarten.")
            next_ticket = secrets.token_hex(16)
            self._accept_job("reset", principal=principal)
            self.ticket = next_ticket
            self.expires = 0
            self.message = "Reset prüft die Ruhelage an S3."
            self.lock.notify_all()

    def _check_http_ticket(self, ticket, principal: Optional[Principal]):
        # Bench.lock hält die Basis stabil. Die bestehenden Gates vergleichen
        # sie bei der Annahme erneut, auch nach zwischenzeitlicher ID-Erzeugung.
        raw = self.ticket
        if (principal is None or not _valid_id(ticket)
                or not hmac.compare_digest(ticket, _http_ticket(raw, principal))):
            raise RuntimeError("Kein passendes Ticket; neuen Status abwarten.")
        return raw

    def _check_program_gate(self, ticket):
        if not self.enabled() or ticket != self.ticket:
            raise RuntimeError("Kein frischer passender Scan oder Bus belegt.")

    def _accept_job(self, busy, pending=None, run=None, *, ticket=None, principal: Optional[Principal] = None):
        if busy == "reset":
            pending = _ResetJob(principal)
        # Bench.lock ist bereits belegt. Entweder sieht STOP den neuen Auftrag,
        # oder seine noch ausstehende Ticket-Entwertung verhindert die Annahme.
        with self._control:
            if self.closed or self._stops_in_flight:
                raise RuntimeError("Abbruch läuft; neuen Status abwarten.")
            if run is not None:
                self._check_program_gate(ticket)
            _check_job_principal(busy, principal)
            self.cancel.clear()
            self.busy, self.pending, self.program_run = busy, pending, run

    def _abort_requested(self, run=None):
        # Das Signal gilt schon ohne Zeitstempel; kein Lock im Wire-Rückruf.
        return (run is not None and run.stop_requested) or self.closed or self.cancel.is_set()

    def _cancel_job(self):
        # Unter _control entscheidet nur der erste Abbruch über den Run-Zeitstempel.
        if self._reset_decided:
            return
        run = self.program_run
        if run is not None and not run.stop_requested:
            run.stop_requested = True
            run.stop_at = time.monotonic()
        self.cancel.set()

    def stop(self):
        with self._control:
            self._stops_in_flight += 1
            reset_already_decided = self._reset_decided
            if self.busy in ("program", "reset"):
                self._cancel_job()
        with self.lock:
            try:
                if (self.busy in ("program", "reset") and not self._reset_decided and self.cancel.is_set()
                        and (self.program_run is None or not self.program_run.ended)):
                    self.message = "Abbruch angefordert."
                self.ticket = secrets.token_hex(16)
            finally:
                with self._control:
                    self._stops_in_flight -= 1
                self.lock.notify_all()
        return reset_already_decided

    def note(self, message, *, run=None):
        if run is not None and run.ended:
            # Endmeldung erst bei der Auftragsübergabe veröffentlichen, wenn Wire
            # bereits sicher zurückgekehrt ist. Kein Warten in einem Wire-Rückruf.
            run.final_note = str(message)[:400]
        elif self.lock.acquire(blocking=False):
            try:
                if not self._abort_requested(run):
                    self.message = str(message)[:400]
            finally:
                self.lock.release()

    def wait_state(self, revision):
        # Nur die Wartephase abziehen lassen, nicht Sperrenerwerb, Snapshot oder I/O.
        def changed():
            run = self.program_run
            return (self.edge_revision != revision or self.busy != "program"
                    or self._abort_requested(run) or (run is not None and run.ended))

        wait_ms = 0
        if self.waiters.acquire(blocking=False):
            try:
                with self.lock:
                    if not changed():
                        started = time.monotonic()
                        deadline = started + _WAIT_MAX_MS / 1000
                        for _ in range(_WAIT_SLICES):
                            remaining = deadline - time.monotonic()
                            if remaining <= 0 or self.lock.wait_for(
                                    changed, timeout=min(remaining, _WAIT_SLICE_MS / 1000)):
                                break
                        wait_ms = max(0, min(_WAIT_MAX_MS, int((time.monotonic() - started) * 1000)))
            finally:
                self.waiters.release()
        state = self.state()
        state["wait_ms"] = wait_ms
        return state

    def _finish_program(self, run):
        # Wire muss ohne Warten auf die Bench-Sperre zur abschließenden Nullphase.
        # Ist sie belegt, erkennt der Longpoll das Endsignal auch ohne notify.
        run.finish()
        if self.lock.acquire(blocking=False):
            try:
                if run is self.program_run:
                    self.lock.notify_all()
            finally:
                self.lock.release()

    def record(self, elapsed, cycle_ms, bits, submitted, acknowledged, *, run=None, acknowledged_at=None):
        immediate = self.lock.acquire(blocking=False)
        if not immediate:
            if run is None or run is not self.program_run or run.ended:
                return
            # Nicht auf Bench.lock schlafen: STOP beendet diese kurze Wartephase.
            for _ in range(_RECORD_RETRIES):
                if self._abort_requested(run) or self.cancel.wait(_RECORD_RETRY_S):
                    return
                if self.lock.acquire(blocking=False):
                    break
            else:
                if run.ended or self._abort_requested(run):
                    return
                # Ohne STOP darf kein quittierter Zyklus lautlos verloren gehen.
                raise RuntimeError("Diagnosesperre belegt; Programmzyklus abgebrochen.")
        try:
            if run is not None:
                if run is not self.program_run or run.ended:
                    return
                if self._abort_requested(run):
                    # Bei Konflikt hat die Nullphase Vorrang. Ohne Sperrwartezeit
                    # zählt eine nachweislich vor STOP eingegangene Busquittung.
                    stop_at = run.stop_at
                    if not (immediate and acknowledged_at is not None and stop_at is not None
                            and acknowledged_at < stop_at):
                        return
                if acknowledged_at is not None:
                    run.record(acknowledged_at, cycle_ms)
                    if run.identity is not None:
                        self.last_program = run
                run.record_feedback(elapsed, bits, submitted, acknowledged, acknowledged_at)
            self.cycle_ms = None if cycle_ms is None else round(cycle_ms, 1)
            if self.cycle_ms is not None:
                self.peak_ms = max(self.peak_ms or 0, self.cycle_ms)
            if bits != self.last_bits:
                self.edges.append((round(elapsed * 1000), *map(int, bits),
                                   round(submitted * 1000), round(acknowledged * 1000)))
                self.last_bits = bits
                if not self._abort_requested(run):
                    i, q, fb, waiting = bits
                    self.message = (f"Programm-RUN · S3.I0={int(i)} · S2.Q0 Soll={int(q)} · "
                                    f"S3.I1 Rückmeldung={int(fb)}" + (" · Warte auf stabil offenen S3.I1" if waiting else ""))
                self.edge_revision += 1
                self.lock.notify_all()
        finally:
            self.lock.release()

    def _stage_reset_marker(self, marker, pending):
        try:
            # Gleicher Inhalt für einen atomaren Rückweg ohne Überschreiben.
            os.link(marker, pending)
        except FileExistsError:
            if marker.exists() and not pending.samefile(marker):
                raise RuntimeError("Sperrdatei und Reset-Schutzmarker unterscheiden sich; manuell prüfen.")
        except FileNotFoundError:
            # Nur der Schutzmarker blieb übrig oder die Sperre bestand nur im Speicher.
            try:
                pending.touch(mode=0o600, exist_ok=False)
            except FileExistsError:
                pass

    def _commit_reset(self, *, principal: Optional[Principal] = None):
        if self._abort_requested():
            raise RuntimeError("Reset abgebrochen.")
        marker, pending = self.lockfile, self._reset_pending
        if pending is not None:
            self._stage_reset_marker(marker, pending)
        try:
            if marker is not None:
                marker.unlink(missing_ok=True)
            with self._control:
                # Entscheidungspunkt gegenüber STOP/close; erst nach Entfernen
                # des Rückwegmarkers wird die Freigabe bei Übergabe sichtbar.
                if self._abort_requested():
                    raise RuntimeError("Reset abgebrochen.")
                _check_job_principal("reset", principal)
                self._reset_decided = True
        except Exception as exc:
            if pending is not None:
                try:
                    try:
                        os.link(pending, marker)
                    except FileExistsError:
                        if not marker.samefile(pending):
                            raise
                    pending.unlink(missing_ok=True)
                except OSError as rollback:
                    raise RuntimeError(f"{exc} Rückweg für die Sperrdatei fehlgeschlagen; "
                                       f"Reset-Schutzmarker bleibt aktiv: {rollback.strerror or rollback}") from rollback
            raise
        if pending is not None:
            try:
                pending.unlink(missing_ok=True)
            except OSError as exc:
                raise RuntimeError(f"Reset-Schutzmarker blieb aktiv: {exc.strerror or exc}") from exc
        return True

    def worker(self):
        while True:
            with self.lock:
                while not self.closed and self.pending is None and time.monotonic() < self.next_scan:
                    self.lock.wait(max(0, self.next_scan - time.monotonic()))
                with self._control:
                    closed, run = self.closed, self.program_run
                    job, self.pending = self.pending, None
                    if closed:
                        self.program_run = None
                    elif job is None:
                        self.busy = "scan"
                        self.cancel.clear()
                if not closed and job is None:
                    self.ticket = secrets.token_hex(16)
            if closed:
                if run is not None:
                    run.finish()
                return
            is_reset = isinstance(job, _ResetJob)
            final_note = None
            reset_committed = False
            try:
                if self._abort_requested(run):
                    if is_reset:
                        raise RuntimeError("Reset abgebrochen.")
                    if run is not None:
                        final_note = "STOP vor Parametrierung, kein EIN gesendet."
                    continue
                run_marker = self.lockfile if run is not None else None
                if run_marker is not None:
                    # Bereits ein Fehler beim Öffnen muss die Sperre erhalten,
                    # auch wenn danach keine Fehlernotiz mehr geschrieben wird.
                    with run_marker.open("x") as marker:
                        marker.write("Vorheriger Programmlauf nicht sauber beendet. Prüfstand kontrollieren.")
                    if self._abort_requested(run):
                        run_marker.unlink()
                        final_note = "STOP vor Parametrierung, kein EIN gesendet."
                        continue
                with self.factory() as wire:
                    if job is None:
                        found = wire.discover(self.cancel.is_set)
                        with self.lock:
                            self.stations = dict(found)
                            if self.message == "Warte auf Diagnose.":
                                self.message = "Diagnosescan abgeschlossen. Kein Schaltauftrag."
                            self.scanned_at = time.time()
                            self.expires = time.monotonic() + self.interval + 5
                            self.scan_error = None
                    elif is_reset:
                        if self._abort_requested():
                            raise RuntimeError("Reset abgebrochen.")
                        wire.confirm_isolated_bench()
                        wire.verify_reset(self._abort_requested)
                    elif self._abort_requested(run):
                        run.final_note = "STOP vor Parametrierung, kein EIN gesendet."
                    else:
                        # Only reached for an explicitly confirmed request with a fresh ticket.
                        wire.confirm_isolated_bench()
                        try:
                            wire.run_program(job, partial(self._abort_requested, run), partial(self.note, run=run),
                                             partial(self.record, run=run), record_ack_time=True,
                                             ended=partial(self._finish_program, run))
                        finally:
                            if not run.ended:
                                self._finish_program(run)
                # Erst nach erfolgreichem Schließen des Adapters entfernen.
                if run_marker is not None:
                    run_marker.unlink()
                if is_reset:
                    reset_committed = self._commit_reset(principal=job.principal)
                    final_note = "Ruhelage bestätigt. Sperre zurückgesetzt; Programm bleibt gestoppt."
                elif run is not None:
                    final_note = run.final_note
            except Exception as exc:
                with self.lock:
                    if job is None:
                        self.scan_error = str(exc)[:400]
                        self.stations = {}
                    elif is_reset:
                        final_note = "Sperre bleibt bestehen: " + (str(exc) or "Reset abgebrochen.")[:300]
                    else:
                        self.lockout = True
                        self.message = f"Schalten gesperrt: {exc} Prüfstand vor Freigabe kontrollieren."[:400]
                        if self.lockfile is not None:
                            try:
                                self.lockfile.write_text(str(exc)[:300])
                            except OSError:
                                pass  # aktuelle Instanz bleibt gesperrt
                    self.expires = 0
            finally:
                # Auch ein Abbruch vor run_program oder ein Fehler beim Öffnen beendet den Auftrag.
                if run is not None and not run.ended:
                    self._finish_program(run)
                with self.lock:
                    if final_note is not None:
                        self.message = final_note
                    with self._control:
                        if reset_committed:
                            self.lockout = False
                        self._reset_decided = False
                        self.program_run = None
                        self.busy = "idle"
                    self.lock.notify_all()
                    self.next_scan = time.monotonic() + (self.interval if job is None else 0)

    def close(self):
        with self._control:
            self.closed = True
            self._cancel_job()
        with self.lock:
            self.lock.notify_all()
        self.thread.join()


class LiveHandler(BaseHTTPRequestHandler):
    timeout = 5

    def reply(self, status, value, mime="application/json"):
        body = json.dumps(value).encode() if mime == "application/json" else value
        self.send_response(status)
        for k, v in (("Content-Type", mime+"; charset=utf-8"), ("Content-Length", str(len(body))),
                     ("Cache-Control", "no-store"), ("X-Frame-Options", "DENY"),
                     ("X-Content-Type-Options", "nosniff"), ("Referrer-Policy", "same-origin"),
                     ("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; form-action 'none'")):
            self.send_header(k,v)
        self.end_headers()
        self.wfile.write(body)

    def local(self):
        host = "%s:%s" % self.server.server_address
        if self.headers.get("Host") != host or self.headers.get("Origin", "https://"+host) != "https://"+host:
            self.reply(403, {"error":"Host oder Origin nicht erlaubt."})
            return False
        return True

    def _principal(self):
        try:
            policy = self.server.access_policy
            return None if policy is None else policy.identify(self.connection)
        except Exception:
            return None

    def _forbidden(self):
        return self.reply(403, {"error": "Zugriff nicht erlaubt."})

    def do_GET(self):
        if not self.local():
            return
        prefix = "/api/live/wait?after="
        if self.path == "/api/live" or self.path.startswith(prefix):
            principal = self._principal()
            if principal is None:
                return self._forbidden()
            if self.path == "/api/live":
                state = self.server.bench.state()
            else:
                value = self.path[len(prefix):]
                if not (1 <= len(value) <= 16 and value.isascii() and value.isdigit()):
                    return self.reply(400, {"error":"Ungültige E/A-Version."})
                state = self.server.bench.wait_state(int(value))
                if self._principal() != principal:
                    return self._forbidden()
            state = dict(state, access={"name": principal.name, "role": principal.role,
                                        "can_program": principal.can_program, "can_reset": principal.can_reset})
            state["ticket"] = (_http_ticket(state["ticket"], principal)
                               if principal.can_program or principal.can_reset else "")
            return self.reply(200, state)
        assets = {"/": ("live.html", "text/html"), "/live.js": ("live.js", "text/javascript"),
                  "/style.css": ("style.css", "text/css")}
        if self.path not in assets:
            return self.reply(404, {"error":"Unbekannter Pfad."})
        name, mime = assets[self.path]
        self.reply(200, (ROOT/name).read_bytes(), mime)

    def do_POST(self):
        if not self.local():
            return
        prefix = "/api/live/"
        action = self.path[len(prefix):] if self.path.startswith(prefix) else None
        if action not in _POST_FIELDS:
            return self.reply(404, {"error":"Unbekannter Pfad."})
        is_install = action in ("install-preview", "install")
        # STOP darf weder die Policy noch den Status abfragen.
        if action != "stop":
            if self.headers.get("Origin") != "https://" + self.headers["Host"]:
                return self.reply(403, {"error":"Nur von der HTTPS-Bedienseite erlaubt."})
            principal = self._principal()
            if principal is None or not _role_allows(principal, action):
                return self._forbidden()
        if self.headers.get_content_type() != "application/json":
            return self.reply(415, {"error":"JSON erforderlich."})
        try:
            size = int(self.headers.get("Content-Length", 0))
            if not 0 < size <= (32768 if is_install or action == "program" else 128):
                raise ValueError("Unzulässige Größe.")
            self.connection.settimeout(2)
            raw = self.rfile.read(size)
            if len(raw) != size:
                raise ValueError("Unvollständiger JSON-Body.")
            data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_json_object,
                              parse_constant=_reject_json_constant)
            if type(data) is not dict or set(data) != _POST_FIELDS[action]:
                raise ValueError("Ungültige Parameter.")
            if action != "stop":
                confirmed_principal = self._principal()
                if confirmed_principal is None or confirmed_principal != principal:
                    return self._forbidden()
            if action == "install-preview":
                result = preview_install(data["project"])
            elif action == "install":
                result = self.server.bench.install(project=data["project"], expected_id=data["expected_id"],
                                                   ticket=data["ticket"], confirmed=data["confirmed"],
                                                   principal=confirmed_principal, http_ticket=True)
            elif action == "stop":
                result = {"reset_already_decided": self.server.bench.stop()}
            else:
                if action == "program":
                    self.server.bench.start_installed(installed_id=data["installed_id"], source=data["source"],
                                                      ticket=data["ticket"], confirmed=data["confirmed"],
                                                      principal=confirmed_principal, http_ticket=True)
                else:
                    self.server.bench.reset(ticket=data["ticket"], confirmed=data["confirmed"],
                                            principal=confirmed_principal, http_ticket=True)
                result = {"accepted": True}
        except _AccessDenied:
            return self._forbidden()
        except RecursionError:
            return self.reply(400, {"error":"JSON zu tief verschachtelt."})
        except (ValueError, TimeoutError) as exc:
            return self.reply(400, {"error":str(exc)})
        except RuntimeError as exc:
            return self.reply(409, {"error":str(exc)})
        self.reply(200 if is_install else 202, result)

    def log_request(self, code="-", size="-"):
        if self.command != "GET" or code != 200:
            super().log_request(code, size)


def main():
    from sentinel.profibus.live_wire import Wire
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--bind", required=True, type=IPv4Address)
    p.add_argument("--adapter", required=True)
    p.add_argument("--config-dir", type=Path, default=Path.home()/".config/sentinel")
    p.add_argument("--client-ca", type=Path, metavar="DATEI")
    p.add_argument("--users", type=Path, metavar="DATEI")
    args = p.parse_args()
    if not any(args.bind in n for n in LAN_NETWORKS) and not args.bind.is_loopback:
        p.error("Konkrete Heimnetzadresse erforderlich")
    if (args.client_ca is None) != (args.users is None):
        p.error("--client-ca und --users nur gemeinsam angeben.")
    cfg = args.config_dir
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    try:
        access_policy = configure_access(ctx, ca_path=args.client_ca, users_path=args.users)
    except Exception:
        p.error("Client-CA oder Benutzerzuordnung ungültig.")
    ctx.load_cert_chain(cfg/"live.crt", cfg/"live.key")
    with ThreadingHTTPServer((str(args.bind), 8443), LiveHandler) as server:
        server.socket = ctx.wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
        server.access_policy = access_policy
        server.bench = Bench(lambda: Wire(args.adapter), lockfile=cfg/"live.lockout")
        server.timeout = .25
        stop = threading.Event()
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: stop.set())
        try:
            while not stop.is_set():
                server.handle_request()
        finally:
            server.bench.close()


if __name__ == "__main__":
    main()
