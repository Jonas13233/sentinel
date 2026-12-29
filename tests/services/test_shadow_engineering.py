"""Lokale Kopplung: echte anonyme Pipes, Prozess-, Terminal-, HTTP- und Busdoppel."""

from contextlib import redirect_stderr
from hashlib import sha256
from http.server import ThreadingHTTPServer
from io import StringIO
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

import dp_shadow as cli
import server
from sentinel.profibus import shadow_engineering as local
import shadow_status
from tests.profibus import test_shadow_service as tests
from tests.monitoring.test_shadow_status import BINDING, RAW
from tests.monitoring.test_shadow_status_api import REQUEST
from tests.monitoring.test_trace import MemoryHandler


PORT = 32871
READY = f"STAND 1 {PORT} {BINDING[2]} {BINDING[3]}\n".encode()
LOCAL = "--local-engineering"


class Pair(unittest.TestCase):
    def setUp(self):
        self.case = tests.ServiceTests()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.args = [LOCAL, str(self.case.path), *tests.ARGS]
        self.pair = local.LocalEngineering()
        self.child = Mock()
        self.child.poll.return_value = None
        self.child.wait.return_value = 0
        self.ready = READY
        self.reader = None
        self.addCleanup(self.disconnect)
        self.addCleanup(self.pair.close)
        self.spawn = patch.object(local.subprocess, "Popen", side_effect=self.launch)
        self.open = self.spawn.start()
        self.addCleanup(self.spawn.stop)

    def launch(self, argv, *, pass_fds, start_new_session, stdin, stdout, stderr):
        fd, = pass_fds
        self.assertEqual(argv[:4], [sys.executable, "-I", "-B", "-c"])
        self.assertEqual(argv[5:], [str(Path(__file__).resolve().parents[2]), str(fd), str(self.case.path)])
        self.assertIs(start_new_session, True)
        self.assertEqual((stdin, stdout, stderr), (subprocess.DEVNULL, subprocess.PIPE, subprocess.DEVNULL))
        self.assertFalse(os.get_inheritable(fd) or os.get_blocking(fd))
        self.reader = os.dup(fd)
        r, w = os.pipe()
        self.child.stdout = os.fdopen(r, "rb")
        self.addCleanup(self.child.stdout.close)
        self.addCleanup(os.close, w)
        os.write(w, self.ready)
        return self.child

    def disconnect(self):
        if self.reader is not None:
            os.close(self.reader)
            self.reader = None

    def invoke(self, **kwargs):
        return self.case.invoke(args=self.args, engineering=(PORT, BINDING[2]), **kwargs)

    def test_disconnect_before_worker_release(self):
        original = tests.service.supervise

        def disconnect(*args, **kwargs):
            self.disconnect()
            self.child.poll.return_value = 1
            self.child.wait.return_value = 1
            return original(*args, **kwargs)

        with patch.object(tests.service, "supervise", disconnect):
            code, out, err, asks, opens = self.invoke()
        self.assertEqual((code, asks, opens, self.case.bus.dx), (1, 1, 0, 0), err)

    def test_interrupted_wait_can_still_reap(self):
        self.pair.start(self.case.path)
        self.child.wait.side_effect = [KeyboardInterrupt, 0]
        with self.assertRaises(KeyboardInterrupt):
            self.pair.close()
        self.pair.close()
        self.assertEqual(self.child.wait.call_count, 2)

    def test_explicit_option_and_exclusive_writer(self):
        for args in ([LOCAL, str(self.case.path), "--console"],
                     [*self.args, LOCAL, str(self.case.path)],
                     [*self.args, "--stand-fd", "9"],
                     ["--local-eng", *self.args[1:]], [LOCAL, str(self.case.path), "--service", "--console"]):
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit) as failure:
                cli.main(args)
            self.assertEqual(failure.exception.code, 2)
        self.open.assert_not_called()

    def test_wrong_confirmation_does_not_arm(self):
        old = f"NULLRUN M0 S1 S2 S3 2 {BINDING[2][:12]} {tests.STAND} DIENST {tests.NONCE}"
        code, out, err, asks, opens = self.invoke(answer=old)
        self.assertEqual((code, asks, opens), (1, 1, 0), err)
        self.assertIn(f"http://127.0.0.1:{PORT}/#dp-profile", out)
        self.assertIn(f"Serverreferenz Datei SHA-256: {BINDING[2]} · Plan und ST SHA-256: {BINDING[3]}", out)
        self.assertFalse((self.case.path.parent / cli.shadow_lock._NAME).exists())
        self.assertEqual(os.read(self.reader, 1), b"")
        self.child.wait.assert_called_once_with(timeout=2)

    def test_no_readiness_no_confirmation_or_port(self):
        self.ready = b"STAND 1 8000\n"
        code, out, err, asks, opens = self.invoke()
        self.assertEqual((code, asks, opens), (1, 0, 0))
        self.assertIn("Standansicht nicht bereit", err)
        self.assertNotIn("http:", out)
        self.assertEqual(os.read(self.reader, 1), b"")

    def test_failed_spawn_releases_both_ends(self):
        before = set(os.listdir("/proc/self/fd"))
        self.open.side_effect = OSError("intern")
        code, out, err, asks, opens = self.invoke()
        self.assertEqual((code, asks, opens), (1, 0, 0))
        self.assertNotIn("intern", out + err)
        self.assertEqual(set(os.listdir("/proc/self/fd")), before)

    def test_strict_readiness_and_elapsed_time(self):
        for record in (b"\n", READY[:-1], READY + b"\n", READY.replace(b"32871", b"65536"),
                       READY.replace(b"32871", b"1023"), READY.upper(), READY + READY):
            self.ready = record
            with self.subTest(record=record), self.assertRaises(ValueError):
                self.pair.start(self.case.path)
            self.pair.close()
            self.disconnect()
        self.ready = READY
        for now in ((1, 0), (0, 2, 1), (0, 1, local._START_NS), (0, local._START_NS)):
            with patch.object(local, "monotonic_ns", side_effect=now), self.assertRaises(ValueError):
                self.pair.start(self.case.path)
            self.pair.close()
            self.disconnect()
        with patch.object(local, "monotonic_ns", side_effect=(0, 1, local._START_NS - 1)):
            self.assertEqual(self.pair.start(self.case.path), (PORT, *BINDING[2:]))

    def test_ignored_child_status_prevents_start(self):
        with patch.object(local.signal, "getsignal", return_value=local.signal.SIG_IGN):
            code, out, err, asks, opens = self.invoke()
        self.assertEqual((code, asks, opens), (1, 0, 0))
        self.open.assert_not_called()
        self.assertIn("SIGCHLD", err)
        self.assertNotIn("Standansicht ·", out)

    def test_interrupt_in_failed_start_cleanup_still_reaps_child(self):
        self.child.wait.side_effect = [KeyboardInterrupt, 0]
        code, _, err, asks, opens = self.invoke(answer="nein")
        self.assertEqual((code, asks, opens), (1, 1, 0), err)
        self.assertEqual(self.child.wait.call_count, 2)

    def test_interrupt_during_view_shutdown_blocks_receipt(self):
        self.child.wait.side_effect = [KeyboardInterrupt, 0]
        code, _, err, asks, opens = self.invoke()
        self.assertEqual((code, asks, opens, self.case.bus.dx), (1, 1, 1, 18), err)
        self.assertIn("Abbruch angefordert", err)
        self.assertTrue((self.case.path.parent / cli.shadow_lock._NAME).is_file())
        self.assertEqual(self.child.wait.call_count, 2)

    def test_pending_stop_before_worker_does_not_open(self):
        self.case.terminal.read.side_effect = lambda _: b"stop\n"
        code, _, err, asks, opens = self.invoke()
        self.assertEqual((code, asks, opens), (1, 1, 0), err)
        self.assertEqual(os.read(self.reader, 1), b"")
        self.child.wait.assert_called_once_with(timeout=2)

    def test_unresponsive_reader_after_worker_release_does_not_take_terminal(self):
        def command():
            self.disconnect()
            self.child.wait.return_value = -9
            return b"stop\n"

        code, _, err, asks, opens = self.invoke(command=command)
        self.assertEqual((code, asks, opens, self.case.bus.dx), (1, 1, 1, 15))
        self.assertIn("Abbruch angefordert", err)
        self.assertIn("Ende der lokalen Standansicht nicht bestätigt", err)
        self.assertTrue((self.case.path.parent / cli.shadow_lock._NAME).is_file())

    def test_writer_handoff_and_reused_number(self):
        self.pair.start(self.case.path)
        writer = self.pair.publisher(BINDING, 2)
        fd = writer.fd
        self.assertFalse(os.get_inheritable(fd) or os.get_blocking(fd))
        writer.close()
        self.assertEqual(os.read(self.reader, 1), b"")
        r, w = os.pipe()
        try:
            self.assertIn(fd, (r, w))
            self.pair.close()
            self.pair.close()
            self.assertEqual(os.write(w, b"A"), 1)
            self.assertEqual(os.read(r, 1), b"A")
        finally:
            os.close(r)
            os.close(w)

    def test_failure_after_closing_adapter_blocks_receipt_and_restart(self):
        def wait(timeout):
            self.assertTrue(self.case.bus.closed)
            self.assertTrue((self.case.path.parent / cli.shadow_lock._NAME).is_file())
            self.assertEqual(os.read(self.reader, 1), b"")
            return 7

        self.child.wait.side_effect = wait
        code, out, err, asks, opens = self.invoke()
        self.assertEqual((code, asks, opens, self.case.bus.dx), (1, 1, 1, 18))
        self.assertIn("Ende der lokalen Standansicht nicht bestätigt", err)
        self.assertTrue((self.case.path.parent / cli.shadow_lock._NAME).is_file())
        self.assertNotIn("SENTINEL-MISCHLAUF", out)

    def test_timeout_after_adapter_close_terminates_only_view(self):
        self.child.wait.side_effect = [subprocess.TimeoutExpired("view", 2), -9]
        self.child.kill.side_effect = lambda: self.assertTrue(self.case.bus.closed)
        code, _, err, _, _ = self.invoke()
        self.assertEqual(code, 1)
        self.assertIn("Standansicht nicht regulär beendet", err)
        self.child.kill.assert_called_once_with()
        self.assertTrue((self.case.path.parent / cli.shadow_lock._NAME).exists())

    def trial(self, stop=False, native=False):
        seen = []

        def command():
            if not seen:
                seen.append(None)
                return None
            raw = os.read(self.reader, 512)
            self.assertTrue(raw.endswith(b"\n"))
            row = shadow_status.Observation.parse(raw[:-1])
            seen.append(row)
            self.assertEqual((row.scans, row.rounds, row.installation), (1, 2, tests.STAND))
            return b"stop\n" if stop else b"stand\n"

        if native:
            self.args.insert(0, "--rust-scan")
            self.case.path = tests.export_words(self.case.path.parent)
            self.args[2] = str(self.case.path)
        digest = sha256(self.case.path.read_bytes()).hexdigest()
        with patch.object(shadow_status, "monotonic_ns", lambda: round(self.case.bus.now * 1e9)):
            code, out, err, asks, opens = self.invoke(command=command, package=native)
        self.assertEqual((asks, opens, len(seen)), (1, 1, 2), err)
        self.assertEqual(seen[1].source, digest)
        self.assertEqual(os.read(self.reader, 1), b"")
        self.assertEqual((code, self.case.bus.dx), (1, 15) if stop else (0, 18), err)
        self.assertEqual((self.case.path.parent / cli.shadow_lock._NAME).is_file(), stop)
        if not stop:
            self.assertIn(f"SENTINEL-MISCHLAUF 1 {seen[1].run}", out)
        if native:
            self.assertIn("Eingangsdekodierung: Rust", out)
        self.child.wait.assert_called_once_with(timeout=2)

    def test_bounded_trial(self):
        self.trial()

    def test_bounded_trial_stop(self):
        self.trial(stop=True)

    @unittest.skipUnless(Path(cli.__file__).with_name("libsentinel_scan.so").is_file(), "Rust-Bibliothek fehlt")
    def test_native_bounded_trial(self):
        self.trial(native=True)


class View(unittest.TestCase):
    def setUp(self):
        self.case = tests.ServiceTests()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.r, w = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
        self.writer = shadow_status.Publisher(w, BINDING, 4)
        self.addCleanup(self.writer.close)
        self.ready = []
        self.visits = []
        self.clock = 10

    def request(self, method, path, status, data=b"", *, origin=None):
        host = f"127.0.0.1:{PORT}"
        if origin is None:
            origin = "http://" + host
        raw = (f"{method} {path} HTTP/1.1\r\nHost: {host}\r\nOrigin: {origin}\r\n"
               f"Content-Type: application/json\r\nContent-Length: {len(data)}\r\n\r\n").encode() + data

        class Request(self.handler, MemoryHandler):
            # Keine Simulator-Sperre im reinen HTTP-Leser.
            _send_bytes = server.Handler._send_bytes

        handler = Request(raw, ("127.0.0.1", 10000), self.sim)
        header, body = handler.wfile.getvalue().split(b"\r\n\r\n", 1)
        self.assertIn(f" {status} ".encode(), header.splitlines()[0], body[:128])
        self.assertIn(b"Cache-Control: no-store", header)
        return body

    def run_view(self, visit):
        def bind(sim, address, handler):
            self.assertEqual(address, ("127.0.0.1", 0))
            self.handler = handler
            sim.server_address = ("127.0.0.1", PORT)
            sim.server_port = PORT
            self.sim = sim

        def handle(sim):
            self.assertIs(sim, self.sim)
            self.assertLess(len(self.visits), 2)
            self.visits.append(1)
            visit()

        write = os.write

        def emit(fd, data):
            if fd != 1:
                return write(fd, data)
            self.ready.append(data)
            return len(data)

        with (patch.object(ThreadingHTTPServer, "__init__", bind),
              patch.object(ThreadingHTTPServer, "server_close"),
              patch.object(ThreadingHTTPServer, "handle_request", handle),
              patch.object(server.Simulator, "__init__", side_effect=AssertionError),
              patch.object(server, "restore_checkpoint", side_effect=AssertionError),
              patch.object(server, "save_checkpoint", side_effect=AssertionError),
              patch.object(server, "_lease_project", side_effect=AssertionError),
              patch.object(shadow_status, "monotonic_ns", lambda: self.clock),
              patch("server.threading.Thread", side_effect=AssertionError), patch.object(os, "write", emit)):
            try:
                local.serve(self.r, self.case.path)
            finally:
                with self.assertRaises(OSError):
                    os.fstat(self.r)

    def test_handler_serves_only_comparison_without_simulator(self):
        def visit():
            self.assertEqual(self.ready, [READY])
            self.assertEqual(self.sim.timeout, 0.1)
            self.assertFalse(hasattr(self.sim, "runtime"))
            page = self.request("GET", "/", 200)
            self.assertEqual(page, (server.ROOT / "shadow-view.html").read_bytes())
            self.assertIn(b'mp-watch-toggle', page)
            self.assertNotIn(b'app.js', page)
            self.assertEqual(page, self.request("GET", "/index.html", 200))
            for name in ("dp-profile.js", "bus-plan.js", "shadow-view.css"):
                self.assertEqual(self.request("GET", "/" + name, 200), (server.ROOT / name).read_bytes())
            for path in ("/api/state", "/api/hardware", "/app.js", "/live.html", "/style.css",
                         "/index.html?x", "//dp-profile.js", "/hmi-operator.html"):
                self.request("GET", path, 404)
            for path in ("mode", "input", "project", "program", "recipes", "alarms/ack",
                         "profile-check", "profile-map-preview", "live/program", "shadow-status?x"):
                self.request("POST", "/api/" + path, 404, b'{"mode":"RUN"}')
            for path in ("events", "trace?address=5", "shadow-status"):
                self.request("GET", "/api/" + path, 404)
            self.assertFalse(hasattr(self.sim, "runtime"))
            self.request("POST", "/api/shadow-status", 503, REQUEST)
            progress = tests.service.Progress()
            progress.scan(1, self.clock)
            self.writer.publish(progress, lambda: True)
            self.case.path.unlink()
            result = json.loads(self.request("POST", "/api/shadow-status", 200, REQUEST))
            self.assertEqual(result, dict(run=BINDING[0], phase="NULL", scans=1, rounds=4,
                                          age_ns=0, same_file=True, same_plan=True))
            self.writer.close()
            self.request("POST", "/api/shadow-status", 503, REQUEST)

        self.run_view(visit)
        self.assertEqual(self.visits, [1])
        self.assertTrue(self.sim.done.is_set())

    def test_missing_or_empty_asset_prevents_readiness(self):
        for name in ("shadow-view.html", "shadow-view.css", "bus-plan.js", "dp-profile.js"):
            original = Path.read_bytes

            def read(path):
                return b"" if path.name == name else original(path)

            with (self.subTest(name=name), patch.object(Path, "read_bytes", read),
                  patch.object(ThreadingHTTPServer, "__init__", side_effect=AssertionError),
                  self.assertRaisesRegex(ValueError, "unvollständig")):
                local._view()
        with (patch.object(server, "ROOT", self.case.path.parent),
              patch.object(ThreadingHTTPServer, "__init__", side_effect=AssertionError),
              self.assertRaises(FileNotFoundError)):
            local._view()

    def test_no_draft_upload_and_no_cross_origin_status(self):
        def visit():
            self.request("GET", "/", 403, origin="http://localhost:9000")
            for origin in ("http://localhost:9000", "null", ""):
                self.request("POST", "/api/shadow-status", 403, REQUEST, origin=origin)
            for data in (RAW, b"{}", REQUEST.replace(b"}", b', "start": true}')):
                self.request("POST", "/api/shadow-status", 400, data)
            self.request("POST", "/api/shadow-status", 409,
                         json.dumps({"plan_sha256": "0"*64}).encode())
            self.writer.close()

        self.run_view(visit)

    def test_no_browser_needed_for_hup(self):
        self.run_view(self.writer.close)
        self.assertEqual(self.visits, [1])
        self.assertTrue(self.sim.done.is_set())

    def test_hup_during_setup(self):
        self.writer.close()
        self.run_view(None)
        self.assertEqual((self.ready, self.visits), ([], []))
        self.assertFalse(hasattr(self, "sim"))

    def test_invalid_reference_never_binds(self):
        self.case.path.write_bytes(b"{}")
        with self.assertRaises(ValueError):
            self.run_view(None)
        self.assertFalse(hasattr(self, "sim"))
        self.assertEqual(self.ready, [])

    def test_view_and_http_do_not_enter_the_same_poll(self):
        poll = select.poll

        class Guarded:
            def __init__(inner):
                inner.raw = poll()
                inner.owner = None

            def register(inner, fd, events):
                inner.owner = "view" if not events else "observer"
                inner.raw.register(fd, events)

            def poll(inner, timeout):
                if self.visits:
                    self.assertNotEqual(inner.owner, "view", "HTTP-Thread im poll der Hauptschleife")
                return inner.raw.poll(timeout)

        def visit():
            self.request("POST", "/api/shadow-status", 503, REQUEST)
            self.writer.close()
            self.visits.clear()

        with patch.object(select, "poll", Guarded):
            self.run_view(visit)


class Process(unittest.TestCase):
    """Echter Kindprozess mit HTTP-Doppel, ohne Listener oder Geräte."""

    def test_isolated_child_reads_only_the_stand_pipe(self):
        # Den HTTP-Server vor dem normalen Einstieg vollständig ersetzen.
        # Das Kind erbt neben 0-2 nur die Leseseite, nicht einmal die
        # zusätzlich als vererbbar markierte fremde Testpipe.
        bootstrap = """
import http.server, os, select, sys
assert os.getsid(0) == os.getpid()
assert not os.read(0, 1)
fd = int(sys.argv[2])
assert sys.flags.isolated and sys.flags.dont_write_bytecode
assert not os.get_blocking(fd)
assert not any(int(n) > 2 and int(n) != fd and os.path.exists('/proc/self/fd/'+n)
               for n in os.listdir('/proc/self/fd'))
class Server:
    server_port = 32871
    def __init__(self, address, handler):
        assert address == ('127.0.0.1', 0)
    def __enter__(self):
        return self
    def __exit__(self, *exc):
        pass
    def handle_request(self):
        p = select.poll()
        p.register(fd, select.POLLIN)
        assert p.poll(2000) == [(fd, select.POLLIN)]
        row, report = self.shadow_channel.sample()
        assert report['scans'] == 1 and report['same_plan'] and report['same_file']
        assert not os.get_inheritable(fd)
        # Erst nach dem Lesen beenden wir im Doppel die Ansicht.
        self.shadow_channel.close()
http.server.ThreadingHTTPServer = Server
"""
        from tempfile import TemporaryDirectory
        from time import monotonic_ns

        with TemporaryDirectory() as tmp, patch.object(local, "_CHILD", bootstrap + local._CHILD):
            reference = Path(tmp) / "Referenz mit Leerzeichen.json"
            reference.write_bytes(RAW)
            pair = local.LocalEngineering()
            r, w = os.pipe()
            try:
                os.set_inheritable(w, True)
                self.assertEqual(pair.start(reference), (PORT, *BINDING[2:]))
                publisher = pair.publisher(BINDING, 4)
                try:
                    progress = tests.service.Progress()
                    progress.scan(1, monotonic_ns())
                    publisher.publish(progress, lambda: True)
                    end = select.poll()
                    end.register(publisher.fd, 0)
                    self.assertEqual(end.poll(2000), [(publisher.fd, select.POLLERR)])
                finally:
                    publisher.close()
            finally:
                os.close(r)
                os.close(w)
                pair.close()
            self.assertIsNone(pair._child)
