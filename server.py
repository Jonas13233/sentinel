"""SENTINEL simulator. No serial device or subprocess access."""
import argparse
from ipaddress import IPv4Address, IPv4Network
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from bench_transfer import inspect_project, prepare_transfer
from project_store import build_runtime, load_project, project_of, save_project, validate_project
from runtime import ValidationError


ROOT = Path(__file__).parent / "web"
LAN_NETWORKS = tuple(map(IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))
ASSETS = {
    "/": ("index.html", "text/html"),
    "/index.html": ("index.html", "text/html"),
    "/app.js": ("app.js", "text/javascript"),
    "/st-editor.js": ("st-editor.js", "text/javascript"),
    "/logic-builder.js": ("logic-builder.js", "text/javascript"),
    "/style.css": ("style.css", "text/css"),
}


def _unique_json_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("Doppelter JSON-Schlüssel in der Transfervorschau.")
        obj[key] = value
    return obj


def _matches_project(expected, current):
    if not isinstance(expected, dict):
        return False
    # Omitted symbols mean an empty list. Compare JSON types strictly (True != 1).
    expected = {"symbols": [], **expected}
    current = {"symbols": [], **current}
    return json.dumps(expected, sort_keys=True) == json.dumps(current, sort_keys=True)


class Simulator(ThreadingHTTPServer):
    def __init__(self, port=8080, bind="127.0.0.1", project=None, hardware_status=None):
        address = IPv4Address(bind)
        if not (address.is_loopback or any(address in net for net in LAN_NETWORKS)):
            raise ValueError("Nur Loopback oder eine konkrete private IPv4-Adresse verwenden.")
        self.project = project
        self.hardware_status = hardware_status
        self.runtime = load_project(project)
        self.lock = threading.Lock()
        self.done = threading.Event()
        super().__init__((str(address), port), Handler)
        self.clock = threading.Thread(target=self.cycle, daemon=True)
        self.clock.start()

    def cycle(self):
        while not self.done.wait(0.05):
            with self.lock:
                self.runtime.tick()

    def server_close(self):
        self.done.set()
        if hasattr(self, "clock"):
            self.clock.join()
        super().server_close()


class Handler(BaseHTTPRequestHandler):
    def log_request(self, code="-", size="-"):
        # Frequent status reads from open tabs should not fill the Pi's journal.
        if code == 200 and self.command == "GET" and self.path in ("/api/state", "/api/hardware"):
            return
        super().log_request(code, size)

    def send(self, code, body, mime="application/json"):
        if mime == "application/json":
            body = json.dumps(body, allow_nan=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        try:
            self.end_headers()
            self.wfile.write(body)
        except OSError:
            # Headers or body may already be on the wire. Do not retry the response.
            self.close_connection = True

    def local(self):
        port = self.server.server_port
        address = self.server.server_address[0]
        hosts = {f"{address}:{port}"}
        if address == "127.0.0.1":
            hosts.add(f"localhost:{port}")
        host = self.headers.get("Host", "")
        origin = self.headers.get("Origin")
        if host not in hosts or (origin is not None and origin != "http://" + host):
            self.send(403, {"error": "Host oder Origin nicht erlaubt."})
            return False
        return True

    def do_GET(self):
        if not self.local():
            return
        if self.path == "/api/state":
            with self.server.lock:
                state = self.server.runtime.state()
            return self.send(200, state)
        if self.path == "/api/hardware":
            empty = {"active": False, "stations": [], "timestamp": None}
            try:
                path = self.server.hardware_status
                if path is None or not path.exists():
                    return self.send(200, {**empty, "message": "Kein lokaler PROFIBUS-Lauf gemeldet."})
                with path.open("rb") as f:
                    buf = f.read(65537)
                if len(buf) > 65536:
                    raise ValueError()
                hw = json.loads(buf)
                stamp = hw["timestamp"]
                if type(stamp) not in (int, float) or not 0 <= time.time() - stamp <= 3:
                    return self.send(200, {**empty, "message": "Keine aktuelle Busmeldung."})
                if not isinstance(hw["stations"], list) or type(hw["active"]) is not bool:
                    raise ValueError()
                return self.send(200, {k: hw[k] for k in ("active", "stations", "message", "timestamp")})
            except (OSError, ValueError, TypeError, KeyError):
                return self.send(200, {**empty, "message": "Busmeldung nicht lesbar."})
        if self.path in ASSETS:
            name, mime = ASSETS[self.path]
            return self.send(200, (ROOT / name).read_bytes(), mime)
        self.send(404, {"error": "Unbekannter Pfad."})

    def do_POST(self):
        if not self.local():
            return
        routes = {"/api/mode": ("set_mode", ("mode",)),
                  "/api/project": ("set_project", ("addresses", "program", "expected")),
                  "/api/program": ("set_program", ("program", "expected")),
                  "/api/input": ("set_input", ("address", "bit", "value"))}
        preview = self.path == "/api/bench-preview"
        if not preview and self.path != "/api/validate" and self.path not in routes:
            return self.send(404, {"error": "Unbekannter Pfad."})
        if self.headers.get_content_type() != "application/json":
            return self.send(400 if preview else 415, {"error": "JSON erforderlich."})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            # ASCII escapes can at most triple a 64 KiB saved project. Two projects
            # (expected + draft) and the compact JSON framing fit under 1 MiB.
            if not 0 < length <= 1024 * 1024:
                return self.send(400 if preview else 413, {"error": "Ungültige Anfragegröße."})
            try:
                self.connection.settimeout(3)
                body = self.rfile.read(length)
            except TimeoutError:
                self.close_connection = True
                return self.send(400, {"error": "Zeitüberschreitung beim Lesen der Anfrage."})
            if preview:
                if len(body) != length:
                    raise ValueError("Unvollständige JSON-Anfrage.")
                data = json.loads(body, object_pairs_hook=_unique_json_object)
                if not isinstance(data, dict) or set(data) not in ({"project"}, {"project", "mapping"}):
                    raise ValueError("Transfervorschau benötigt project und optional mapping.")
                if "mapping" in data:
                    return self.send(200, prepare_transfer(data["project"], data["mapping"]))
                return self.send(200, {"channels": inspect_project(data["project"])})
            data = json.loads(body)
            if self.path == "/api/validate":
                try:
                    validate_project(data)
                except ValidationError as exc:
                    return self.send(200, {"valid": False, "diagnostics": [exc.diagnostic]})
                return self.send(200, {"valid": True, "diagnostics": []})
            method, keys = routes[self.path]
            optional = {"set_project": {"symbols"}, "set_mode": {"expected"}}.get(method, set())
            if not isinstance(data, dict) or set(data) - optional != set(keys):
                raise ValueError("Unerwartete Felder.")
            status = 200
            with self.server.lock:
                runtime = self.server.runtime
                if method == "set_mode":
                    if data["mode"] == "RUN":
                        current = project_of(runtime)
                        matches = (_matches_project(data["expected"], current) if "expected" in data
                                   else "symbols" not in current)
                        if not matches:
                            return self.send(409, {"error": "Serverprojekt wurde inzwischen geändert."})
                    runtime.set_mode(data["mode"])
                elif method in ("set_program", "set_project"):
                    current = project_of(runtime)
                    if method == "set_project":
                        matches = _matches_project(data["expected"], current)
                        # Clearing a symbolic project requires an explicit empty list.
                        matches = matches and ("symbols" in data or "symbols" not in current)
                        symbols = data.get("symbols", [])
                    else:
                        symbols = current.get("symbols", [])
                        expected = data["expected"]
                        matches = (_matches_project(expected, current) if isinstance(expected, dict)
                                   else not symbols and expected == current["program"])
                    if not matches:
                        return self.send(409, {"error": "Serverprojekt wurde inzwischen geändert."})
                    if runtime.state()["mode"] != "STOP":
                        raise ValueError("Projektänderungen sind nur in STOP erlaubt.")
                    replacement = build_runtime({"addresses": data.get("addresses", current["addresses"]),
                                                 "program": data["program"], "symbols": symbols})
                    # Preserve simulated inputs for unchanged stations.
                    keep = set(project_of(replacement)["addresses"])
                    for station in runtime.state()["stations"]:
                        if station["address"] in keep:
                            for bit in range(16):
                                if station["inputs"] & (1 << bit):
                                    replacement.set_input(station["address"], bit, True)
                    try:
                        save_project(self.server.project, replacement)
                    except OSError:
                        status, state = 503, {"error": "Projekt konnte nicht gespeichert werden."}
                    else:
                        self.server.runtime = runtime = replacement
                else:
                    getattr(runtime, method)(*(data[k] for k in keys))
                if status == 200:
                    state = runtime.state()
        except (ValueError, TypeError, RecursionError) as exc:
            return self.send(400, {"error": str(exc)})
        self.send(status, state)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bind", default="127.0.0.1", help="Konkrete Heimnetz-IP oder Loopback")
    parser.add_argument("--project", type=Path, default=ROOT.parent / "data/project.json")
    parser.add_argument("--hardware-status", type=Path, default=ROOT.parent / "data/hardware.json")
    args = parser.parse_args()
    with Simulator(bind=args.bind, project=args.project, hardware_status=args.hardware_status) as server:
        print(f"SENTINEL Simulator: http://{server.server_address[0]}:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
