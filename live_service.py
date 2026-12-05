"""HTTPS-only control panel for the commissioned bench; isolated from simulator code."""
import argparse
import json
import secrets
import signal
import ssl
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import IPv4Address
from pathlib import Path

from server import LAN_NETWORKS, ROOT
from runtime import compile_bench_program


class Bench:
    def __init__(self, factory, interval=30):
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
        self.lockout = False
        self.message = "Warte auf Diagnose."
        self.next_scan = 0
        self.pending = None
        self.ticket = secrets.token_hex(16)
        self.thread = threading.Thread(target=self.worker)
        self.thread.start()

    def enabled(self):
        return (not self.closed and not self.lockout and self.busy == "idle" and self.scan_error is None
                and time.monotonic() < self.expires and self.stations.get(2) == 0x17
                and self.stations.get(3) == 0x15
                and self.stations in ({2: 23, 3: 21}, {1: 23, 2: 23, 3: 21}))

    def state(self):
        with self.lock:
            return {"enabled": self.enabled(), "busy": self.busy, "message": self.message,
                    "scanned_at": self.scanned_at, "scan_error": self.scan_error, "ticket": self.ticket,
                    "stations": [{"address": a, "ident": i} for a, i in sorted(self.stations.items())]}

    def pulse(self, seconds, ticket, confirmed):
        if type(seconds) is not int or not 1 <= seconds <= 5:
            raise ValueError("Nur 1 bis 5 ganze Sekunden.")
        self._queue("pulse", seconds, ticket, confirmed)

    def program(self, source, ticket, confirmed):
        self._queue("program", compile_bench_program(source), ticket, confirmed)

    def _queue(self, kind, payload, ticket, confirmed):
        if confirmed is not True:
            raise ValueError("Isolierten Prüfstand ausdrücklich bestätigen.")
        with self.lock:
            if not self.enabled() or ticket != self.ticket:
                raise RuntimeError("Kein frischer passender Scan oder Bus belegt.")
            self.pending = (kind, payload)
            self.expires = 0
            self.ticket = secrets.token_hex(16)
            self.busy = kind
            self.message = "Prüfe Identität und Ausgangszustand."
            self.cancel.clear()
            self.lock.notify_all()

    def stop(self):
        with self.lock:
            self.ticket = secrets.token_hex(16)
            if self.busy in ("pulse", "program"):
                self.cancel.set()
                self.message = "Abbruch angefordert."

    def note(self, message):
        with self.lock:
            self.message = str(message)[:400]

    def worker(self):
        while True:
            with self.lock:
                while not self.closed and self.pending is None and time.monotonic() < self.next_scan:
                    self.lock.wait(max(0, self.next_scan - time.monotonic()))
                if self.closed:
                    return
                job, self.pending = self.pending, None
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
                    elif not self.cancel.is_set():
                        # Only reached for an explicitly confirmed request with a fresh ticket.
                        wire.confirm_isolated_bench()
                        kind, payload = job
                        run = wire.pulse if kind == "pulse" else wire.run_program
                        run(payload, self.cancel.is_set, self.note)
            except Exception as exc:
                with self.lock:
                    if job is None:
                        self.scan_error = str(exc)[:400]
                        self.stations = {}
                    else:
                        self.lockout = True
                        self.message = f"Schalten gesperrt: {exc}. Prüfstand kontrollieren, dann Dienst neu starten."[:400]
                    self.expires = 0
            finally:
                with self.lock:
                    self.busy = "idle"
                    self.next_scan = time.monotonic() + (self.interval if job is None else 0)

    def close(self):
        with self.lock:
            self.closed = True
            self.cancel.set()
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
        assets = {"/": ("live.html", "text/html"), "/live.js": ("live.js", "text/javascript"),
                  "/style.css": ("style.css", "text/css")}
        if self.path not in assets:
            return self.reply(404, {"error":"Unbekannter Pfad."})
        name, mime = assets[self.path]
        self.reply(200, (ROOT/name).read_bytes(), mime)

    def do_POST(self):
        if not self.local():
            return
        if self.path not in ("/api/live/stop", "/api/live/pulse", "/api/live/program"):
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
            elif self.path.endswith("/pulse") and isinstance(data, dict) and set(data) == {"seconds","ticket","confirmed"}:
                self.server.bench.pulse(data["seconds"], data["ticket"], data["confirmed"])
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
        server.bench = Bench(lambda: Wire(args.adapter))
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
