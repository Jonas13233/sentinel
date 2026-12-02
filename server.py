"""Local-only SENTINEL simulator. No serial device or subprocess access."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from runtime import Runtime


ROOT = Path(__file__).parent / "web"
ASSETS = {
    "/": ("index.html", "text/html"),
    "/index.html": ("index.html", "text/html"),
    "/app.js": ("app.js", "text/javascript"),
    "/style.css": ("style.css", "text/css"),
}


class Simulator(ThreadingHTTPServer):
    def __init__(self, port=8080):
        self.runtime = Runtime()
        self.lock = threading.Lock()
        self.done = threading.Event()
        super().__init__(("127.0.0.1", port), Handler)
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
    def send(self, code, body, mime="application/json"):
        if mime == "application/json":
            body = json.dumps(body, allow_nan=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(body)

    def local(self):
        port = self.server.server_port
        hosts = {f"localhost:{port}", f"127.0.0.1:{port}"}
        host = self.headers.get("Host", "")
        origin = self.headers.get("Origin")
        if host not in hosts or (origin is not None and origin != "http://" + host):
            self.send(403, {"error": "Nur lokale Anfragen sind erlaubt."})
            return False
        return True

    def do_GET(self):
        if not self.local():
            return
        if self.path == "/api/state":
            with self.server.lock:
                state = self.server.runtime.state()
            return self.send(200, state)
        if self.path in ASSETS:
            name, mime = ASSETS[self.path]
            return self.send(200, (ROOT / name).read_bytes(), mime)
        self.send(404, {"error": "Unbekannter Pfad."})

    def do_POST(self):
        if not self.local():
            return
        routes = {"/api/mode": ("set_mode", ("mode",)),
                  "/api/program": ("set_program", ("program", "expected")),
                  "/api/input": ("set_input", ("address", "bit", "value"))}
        if self.path not in routes:
            return self.send(404, {"error": "Unbekannter Pfad."})
        if self.headers.get_content_type() != "application/json":
            return self.send(415, {"error": "JSON erforderlich."})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 16384:
                return self.send(413, {"error": "Ungültige Anfragegröße."})
            self.connection.settimeout(3)
            data = json.loads(self.rfile.read(length))
            method, keys = routes[self.path]
            if not isinstance(data, dict) or set(data) != set(keys):
                raise ValueError("Unerwartete Felder.")
            with self.server.lock:
                runtime = self.server.runtime
                if method == "set_program":
                    if data["expected"] != runtime.state()["program"]:
                        return self.send(409, {"error": "Serverprogramm wurde inzwischen geändert."})
                    if not isinstance(data["program"], str):
                        raise ValueError("Programm muss Text sein.")
                    runtime.set_program(data["program"].replace("\r\n", "\n").replace("\r", "\n"))
                else:
                    getattr(runtime, method)(*(data[k] for k in keys))
                state = runtime.state()
        except (ValueError, TypeError, RecursionError, TimeoutError) as exc:
            return self.send(400, {"error": str(exc)})
        self.send(200, state)


if __name__ == "__main__":
    with Simulator() as server:
        print("SENTINEL Simulator: http://127.0.0.1:8080", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
