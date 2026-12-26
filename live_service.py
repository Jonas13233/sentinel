"""HTTPS-only control panel for the commissioned bench; isolated from simulator code."""
import argparse
import hashlib
import json
import secrets
import signal
import ssl
import threading
import time
from collections import deque
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import IPv4Address
from pathlib import Path

from server import LAN_NETWORKS, ROOT
from runtime import compile_bench_program

_RESET = object()
_PROGRAM_FRESH = .350  # Sekunden seit der letzten Busquittung
_WAIT_SLICE_MS = 100
_WAIT_SLICES = 8
_WAIT_MAX_MS = _WAIT_SLICE_MS * _WAIT_SLICES


class _ProgramRun:
    def __init__(self, source):
        canonical = source.replace("\r\n", "\n").replace("\r", "\n")
        try:
            payload = ("sentinel-bench-st-v1\n" + canonical).encode("utf-8")
        except UnicodeEncodeError:
            # Ein unpaariges JSON-Surrogat etwa im ST-Kommentar ist kein UTF-8.
            # Keine Identität vortäuschen und die bestehende Annahme nicht ändern.
            self.identity = None
        else:
            self.identity = {"id": secrets.token_hex(16), "sha256": hashlib.sha256(payload).hexdigest()}
        self.ended = False
        self.stop_at = None
        self.acknowledged_at = None
        self.cycles = self.intervals = 0
        self.min_ms = self.max_ms = None
        self.total_ms = 0.0

    def finish(self):
        # Vor Wire._off: nur ein einseitiges Signal, ohne Bench-Sperre oder I/O.
        self.ended = True

    def record(self, acknowledged_at, cycle_ms):
        self.acknowledged_at = acknowledged_at
        self.cycles += 1
        if cycle_ms is not None:
            self.intervals += 1
            self.total_ms += cycle_ms
            self.min_ms = cycle_ms if self.min_ms is None else min(self.min_ms, cycle_ms)
            self.max_ms = cycle_ms if self.max_ms is None else max(self.max_ms, cycle_ms)


class Bench:
    def __init__(self, factory, interval=30, lockfile=None):
        self.factory = factory
        self.interval = interval
        self.lock = threading.Condition()
        self.cancel = threading.Event()
        self.closed = False
        self.busy = "idle"
        self.stations = {}
        self.scanned_at = None
        self.expires = 0
        self.scan_error = None
        self.lockfile = lockfile
        self.lockout = lockfile is not None and lockfile.exists()
        self.message = ("Schalten gesperrt: " + lockfile.read_text()[:300]
                        if self.lockout else "Warte auf Diagnose.")
        self.next_scan = 0
        self.pending = None
        self.edges = deque(maxlen=32)
        self.edge_revision = 0
        self.waiters = threading.BoundedSemaphore(4)
        self.last_bits = None
        self.cycle_ms = None
        self.peak_ms = None
        self.program_run = self.last_program = None
        self.ticket = secrets.token_hex(16)
        self.thread = threading.Thread(target=self.worker)
        self.thread.start()

    def ready(self):
        return (not self.closed and self.busy == "idle" and self.scan_error is None
                and time.monotonic() < self.expires and self.stations.get(2) == 0x17
                and self.stations.get(3) == 0x15
                and self.stations in ({2: 23, 3: 21}, {1: 23, 2: 23, 3: 21}))

    def enabled(self):
        return not self.lockout and self.ready()

    def state(self):
        with self.lock:
            return {"enabled": self.enabled(), "busy": self.busy, "message": self.message,
                    "edges": list(self.edges), "cycle_ms": self.cycle_ms, "peak_ms": self.peak_ms,
                    "edge_revision": self.edge_revision, "wait_ms": 0,
                    "locked": self.lockout, "can_reset": self.lockout and self.ready(),
                    "scanned_at": self.scanned_at, "scan_error": self.scan_error, "ticket": self.ticket,
                    "stations": [{"address": a, "ident": i} for a, i in sorted(self.stations.items())],
                    "program_status": self._program_status()}

    def _program_status(self):
        active, history = self.program_run, self.last_program
        run = active or history
        acknowledged_at = run.acknowledged_at if run is not None else None
        now = time.monotonic()
        age_ms = (now - acknowledged_at) * 1000 if acknowledged_at is not None else None
        identity = dict(active.identity) if active is not None and active.identity is not None else None
        if active is None:
            phase = "idle"
        elif active.ended or self.closed or self.cancel.is_set():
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

    def program(self, source, ticket, confirmed):
        if confirmed is not True:
            raise ValueError("Isolierten Prüfstand ausdrücklich bestätigen.")
        evaluate = compile_bench_program(source)
        run = _ProgramRun(source)
        with self.lock:
            if not self.enabled() or ticket != self.ticket:
                raise RuntimeError("Kein frischer passender Scan oder Bus belegt.")
            self.program_run = run
            self.pending = evaluate
            self.edges.clear()
            self.last_bits = self.cycle_ms = None
            self.peak_ms = None
            self.edge_revision += 1
            self.expires = 0
            self.ticket = secrets.token_hex(16)
            self.busy = "program"
            self.message = "Prüfe Identität und Ausgangszustand."
            self.cancel.clear()
            self.lock.notify_all()

    def reset(self, ticket, confirmed):
        if confirmed is not True:
            raise ValueError("Prüfung vor Ort bestätigen.")
        with self.lock:
            if not self.lockout or not self.ready() or ticket != self.ticket:
                raise RuntimeError("Kein Reset möglich; neuen Status abwarten.")
            self.pending = _RESET
            self.busy = "reset"
            self.ticket = secrets.token_hex(16)
            self.expires = 0
            self.cancel.clear()
            self.message = "Reset prüft die Ruhelage an S3."
            self.lock.notify_all()

    def _cancel_job(self):
        # Unter der Bench-Sperre; ein wiederholtes STOP verschiebt die Grenze nicht.
        run = self.program_run
        if run is not None and run.stop_at is None:
            run.stop_at = time.monotonic()
        self.cancel.set()

    def stop(self):
        with self.lock:
            if self.busy in ("program", "reset"):
                self._cancel_job()
                self.message = "Abbruch angefordert."
            self.ticket = secrets.token_hex(16)
            self.lock.notify_all()

    def note(self, message):
        with self.lock:
            self.message = str(message)[:400]

    def wait_state(self, revision):
        # Nur die Wartephase abziehen lassen, nicht Sperrenerwerb, Snapshot oder I/O.
        def changed():
            return (self.edge_revision != revision or self.closed or self.busy != "program"
                    or self.cancel.is_set() or (self.program_run is not None and self.program_run.ended))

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
        with self.lock:
            if run is not None:
                if run is not self.program_run or run.ended:
                    return
                if self.closed or self.cancel.is_set():
                    # Die Busquittung zählt, nicht der Zeitpunkt nach Sperrenerwerb.
                    if not (acknowledged_at is not None and run.stop_at is not None
                            and acknowledged_at < run.stop_at):
                        return
                if acknowledged_at is not None:
                    run.record(acknowledged_at, cycle_ms)
                    if run.identity is not None:
                        self.last_program = run
            self.cycle_ms = None if cycle_ms is None else round(cycle_ms, 1)
            if self.cycle_ms is not None:
                self.peak_ms = max(self.peak_ms or 0, self.cycle_ms)
            if bits != self.last_bits:
                self.edges.append((round(elapsed * 1000), *map(int, bits),
                                   round(submitted * 1000), round(acknowledged * 1000)))
                self.last_bits = bits
                if not self.cancel.is_set():
                    i, q, fb, waiting = bits
                    self.message = (f"Programm-RUN · S3.I0={int(i)} · S2.Q0 Soll={int(q)} · "
                                    f"S3.I1 Rückmeldung={int(fb)}" + (" · Warte auf stabil offenen S3.I1" if waiting else ""))
                self.edge_revision += 1
                self.lock.notify_all()

    def worker(self):
        while True:
            with self.lock:
                while not self.closed and self.pending is None and time.monotonic() < self.next_scan:
                    self.lock.wait(max(0, self.next_scan - time.monotonic()))
                if self.closed:
                    self.program_run = None
                    return
                job, self.pending = self.pending, None
                run = self.program_run
                if job is None:
                    self.ticket = secrets.token_hex(16)
                    self.busy = "scan"
                    self.cancel.clear()
            try:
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
                    elif job is _RESET:
                        wire.confirm_isolated_bench()
                        wire.verify_reset(self.cancel.is_set)
                    elif not self.cancel.is_set():
                        # Only reached for an explicitly confirmed request with a fresh ticket.
                        wire.confirm_isolated_bench()
                        if self.lockfile is not None:
                            with self.lockfile.open("x") as marker:
                                marker.write("Vorheriger Programmlauf nicht sauber beendet. Prüfstand kontrollieren.")
                        try:
                            wire.run_program(job, self.cancel.is_set, self.note,
                                             partial(self.record, run=run), record_ack_time=True,
                                             ended=partial(self._finish_program, run))
                        finally:
                            if not run.ended:
                                self._finish_program(run)
                        if self.lockfile is not None:
                            self.lockfile.unlink()
                if job is _RESET:
                    with self.lock:
                        if self.closed or self.cancel.is_set():
                            raise RuntimeError("Reset abgebrochen.")
                        if self.lockfile is not None:
                            self.lockfile.unlink(missing_ok=True)
                        self.lockout = False
                        self.message = "Ruhelage bestätigt. Sperre zurückgesetzt; Programm bleibt gestoppt."
            except Exception as exc:
                with self.lock:
                    if job is None:
                        self.scan_error = str(exc)[:400]
                        self.stations = {}
                    elif job is _RESET:
                        self.message = "Sperre bleibt bestehen: " + (str(exc) or "Reset abgebrochen.")[:300]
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
                with self.lock:
                    self.program_run = None
                    self.busy = "idle"
                    self.lock.notify_all()
                    self.next_scan = time.monotonic() + (self.interval if job is None else 0)

    def close(self):
        with self.lock:
            self.closed = True
            self._cancel_job()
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

    def do_GET(self):
        if not self.local():
            return
        if self.path == "/api/live":
            return self.reply(200, self.server.bench.state())
        prefix = "/api/live/wait?after="
        if self.path.startswith(prefix):
            value = self.path[len(prefix):]
            if not (1 <= len(value) <= 16 and value.isascii() and value.isdigit()):
                return self.reply(400, {"error":"Ungültige E/A-Version."})
            return self.reply(200, self.server.bench.wait_state(int(value)))
        assets = {"/": ("live.html", "text/html"), "/live.js": ("live.js", "text/javascript"),
                  "/style.css": ("style.css", "text/css")}
        if self.path not in assets:
            return self.reply(404, {"error":"Unbekannter Pfad."})
        name, mime = assets[self.path]
        self.reply(200, (ROOT/name).read_bytes(), mime)

    def do_POST(self):
        if not self.local():
            return
        if self.path not in ("/api/live/stop", "/api/live/program", "/api/live/reset"):
            return self.reply(404, {"error":"Unbekannter Pfad."})
        if self.headers.get_content_type() != "application/json":
            return self.reply(415, {"error":"JSON erforderlich."})
        if not self.path.endswith("/stop") and self.headers.get("Origin") != "https://" + self.headers["Host"]:
            return self.reply(403, {"error":"Start nur von der HTTPS-Bedienseite."})
        try:
            size = int(self.headers.get("Content-Length", 0))
            if not 0 < size <= (32768 if self.path.endswith("/program") else 128):
                raise ValueError("Unzulässige Größe.")
            self.connection.settimeout(2)
            data = json.loads(self.rfile.read(size))
            if self.path.endswith("/stop") and data == {}:
                self.server.bench.stop()
            elif self.path.endswith("/reset") and isinstance(data, dict) and set(data) == {"ticket","confirmed"}:
                self.server.bench.reset(data["ticket"], data["confirmed"])
            elif self.path.endswith("/program") and isinstance(data, dict) and set(data) == {"source","ticket","confirmed"}:
                self.server.bench.program(data["source"], data["ticket"], data["confirmed"])
            else:
                raise ValueError("Ungültige Parameter.")
        except (ValueError, TimeoutError) as exc:
            return self.reply(400, {"error":str(exc)})
        except RuntimeError as exc:
            return self.reply(409, {"error":str(exc)})
        self.reply(202, self.server.bench.state())

    def log_request(self, code="-", size="-"):
        if self.command != "GET" or code != 200:
            super().log_request(code, size)


def main():
    from live_wire import Wire
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--bind", required=True, type=IPv4Address)
    p.add_argument("--adapter", required=True)
    p.add_argument("--config-dir", type=Path, default=Path.home()/".config/sentinel")
    args = p.parse_args()
    if not any(args.bind in n for n in LAN_NETWORKS) and not args.bind.is_loopback:
        p.error("Konkrete Heimnetzadresse erforderlich")
    cfg = args.config_dir
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(cfg/"live.crt", cfg/"live.key")
    with ThreadingHTTPServer((str(args.bind), 8443), LiveHandler) as server:
        server.socket = ctx.wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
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
