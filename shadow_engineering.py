"""Flüchtige lokale Leseansicht eines einzigen Mischprofil-Dienstes (Linux)."""

import os
from pathlib import Path
import re
import select
import signal
import subprocess
import sys
from time import monotonic_ns

from live_wire import WireError
from shadow_status import EngineeringChannel, Publisher


_READY = re.compile(rb"STAND 1 ([1-9][0-9]{3,4}) ([0-9a-f]{64}) ([0-9a-f]{64})\n")
_START_NS = 5_000_000_000
# Kein Terminal, keine Projektdatei und kein übernommener Modulpfad.
_CHILD = ("import sys; sys.path.insert(0,sys.argv[1]); "
          "from shadow_engineering import serve; serve(int(sys.argv[2]),sys.argv[3])")


def _view():
    from server import ASSETS, Handler, Simulator, _SHADOW_PATH

    class ReadOnly(Handler):
        def do_GET(self):
            # Die gemeinsame Oberfläche erwartet ihren separaten STOP-Simulator.
            if self.path not in ASSETS and self.path not in ("/api/state", "/api/hardware"):
                return self.send(404, {"error": "Nur Standvergleich verfügbar."})
            return super().do_GET()

        def do_POST(self):
            if self.path != _SHADOW_PATH:
                self.close_connection = True
                return self.send(404, {"error": "Nur Standvergleich verfügbar."})
            return super().do_POST()

    class View(Simulator):
        handler_type = ReadOnly

    return View(bind="127.0.0.1", port=0, project=None, hardware_status=None)


def serve(fd, reference):
    """Kindprozess. poll ohne POLLIN bemerkt HUP, verbraucht aber keine Meldungen."""
    end = select.poll()
    end.register(fd, 0)
    # Observer prüft HUP selbst unter der Lesesperre. Das poll-Objekt
    # dieser Hauptschleife darf nicht zugleich ein HTTP-Thread verwenden.
    channel = EngineeringChannel(fd, Path(reference), lambda: False)
    try:
        if end.poll(0):
            return
        with _view() as server:
            server.shadow_channel = channel
            server.timeout = 0.1
            if end.poll(0) or server.done.is_set():
                return
            source, plan = channel.reference
            record = f"STAND 1 {server.server_port} {source} {plan}\n".encode("ascii")
            if os.write(1, record) != len(record):
                raise OSError("Bereitschaft nicht gemeldet.")
            while not end.poll(0):
                if server.done.is_set():
                    raise OSError("Standansicht vorzeitig beendet.")
                server.handle_request()
                server.check_cycle()
    finally:
        channel.close()


class LocalEngineering:
    """Nur der Vordergrunddienst besitzt das Schreibende, bis zum Übergang an Publisher."""

    def __init__(self):
        self._writer = self._child = None

    def start(self, reference):
        # Bei ignoriertem SIGCHLD kann Popen.wait() nach ECHILD selbst
        # einen fehlgeschlagenen Prozess als Exit 0 melden.
        if signal.getsignal(signal.SIGCHLD) != signal.SIG_DFL:
            raise WireError("SIGCHLD muss unverändert auf Standard stehen. Kein Adapter geöffnet.")
        start = monotonic_ns()
        reader, self._writer = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
        try:
            if min(reader, self._writer) < 3:
                raise ValueError("Standardleitungen fehlen.")
            self._child = subprocess.Popen(
                [sys.executable, "-I", "-B", "-c", _CHILD, str(Path(__file__).resolve().parent),
                 str(reader), str(reference.absolute())],
                pass_fds=(reader,), start_new_session=True, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        finally:
            os.close(reader)
        with self._child.stdout as ready:
            fd = ready.fileno()
            os.set_blocking(fd, False)
            events = select.poll()
            events.register(fd, select.POLLIN)
            elapsed = monotonic_ns() - start
            if not 0 <= elapsed < _START_NS or events.poll((_START_NS - elapsed) // 1_000_000) != [(fd, select.POLLIN)]:
                raise ValueError("Keine Bereitschaft.")
            result = _READY.fullmatch(os.read(fd, 256))
        if not result or not 1024 <= int(result[1]) <= 65535:
            raise ValueError("Ungültige Bereitschaft.")
        self.check_reader(self._writer)
        if not elapsed <= monotonic_ns() - start < _START_NS:
            raise ValueError("Verspätete Bereitschaft.")
        return int(result[1]), result[2].decode("ascii"), result[3].decode("ascii")

    def check_reader(self, fd):
        events = select.poll()
        events.register(fd, 0)
        if self._child.poll() is not None or events.poll(0):
            raise WireError("Lokale Standansicht vor dem Start beendet. Kein Adapter geöffnet.")

    def publisher(self, binding, rounds):
        self.check_reader(self._writer)
        writer = Publisher(self._writer, binding, rounds)
        self._writer = None
        return writer

    def close(self):
        fd, self._writer = self._writer, None
        child = self._child
        try:
            if fd is not None:
                os.close(fd)
        finally:
            if child is not None:
                try:
                    code = child.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    child.kill()
                    try:
                        child.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        raise WireError("Lokale Standansicht läuft möglicherweise weiter.") from None
                    self._child = None
                    raise WireError("Lokale Standansicht nicht regulär beendet.") from None
                # Bei Unterbrechung kann der äußere finally-Block noch aufräumen.
                self._child = None
                if code != 0 or signal.getsignal(signal.SIGCHLD) != signal.SIG_DFL:
                    raise WireError("Ende der lokalen Standansicht nicht bestätigt.")
