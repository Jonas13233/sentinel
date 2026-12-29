"""Offline simulator integration: mock listener, in-memory HTTP, temporary files."""
from email.message import Message
from errno import EACCES, ENOSPC, EROFS
from http.server import ThreadingHTTPServer
from io import BytesIO
import json
import os
from pathlib import Path
import signal
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from sentinel.projects.project_store import build_runtime, project_of, save_project
from sentinel.projects.retain_store import RetainError, restore_checkpoint, save_checkpoint
from server import Handler, Simulator, main


PROGRAM = """VAR RETAIN
    held : BOOL;
END_VAR
VAR
    volatile : BOOL;
END_VAR
held := held OR S5.I0;
volatile := S5.I0;
S5.Q0 := held;
"""
PLAIN_PROJECT = {"addresses": [5, 6], "program": "S5.Q0 := S5.I0;"}


class MemoryHandler(Handler):
    def __init__(self, server, path, data):
        self.server = server
        self.path = path
        self.connection = Mock()
        self.headers = Message()
        self.headers["Host"] = f"127.0.0.1:{server.server_port}"
        if data is not None:
            body = json.dumps(data).encode()
            self.headers["Content-Type"] = "application/json"
            self.headers["Content-Length"] = str(len(body))
            self.rfile = BytesIO(body)
            self.do_POST()
        else:
            self.do_GET()

    def send(self, code, body, mime="application/json", *, event_project=None):
        self.response = code, body
        self.event_project = event_project


class RetainServiceTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "project.json"
        self.sidecar = self.path.with_name(self.path.name + ".retain.json")
        self.lockdir = self.path.with_name(self.path.name + ".retain.lock")
        self.project = {"addresses": [5, 6], "program": PROGRAM}
        save_project(self.path, build_runtime(self.project))
        bind = patch.object(ThreadingHTTPServer, "__init__", autospec=True, side_effect=self.mock_bind)
        close = patch.object(ThreadingHTTPServer, "server_close", autospec=True)
        self.bind = bind.start()
        self.addCleanup(bind.stop)
        self.listener_close = close.start()
        self.addCleanup(close.stop)

    @staticmethod
    def mock_bind(server, address, handler):
        server.server_address = address
        server.server_port = address[1]
        server.RequestHandlerClass = handler

    def start(self, path, *, port=8080):
        server = Simulator(project=path, port=port)
        self.addCleanup(server.server_close)
        return server

    def deny_lock_creation(self, error=EROFS):
        mkdir = Path.mkdir

        def denied(path, *args, **kwargs):
            if path == self.lockdir:
                raise OSError(error, "Sperrverzeichnis nicht anlegbar")
            return mkdir(path, *args, **kwargs)

        return patch.object(Path, "mkdir", autospec=True, side_effect=denied)

    def seed(self):
        runtime = build_runtime(self.project)
        runtime.set_mode("RUN")
        runtime.scan({5: 1, 6: 0})
        self.assertEqual(runtime.state()["locals"], {"HELD": True, "VOLATILE": True})
        save_checkpoint(self.path, runtime)

    def request(self, server, path, data=None, code=200):
        actual, body = MemoryHandler(server, path, data).response
        self.assertEqual(actual, code, body)
        return body

    def test_consumed_at_start_and_saved_once_after_clock_stops(self):
        self.seed()

        def restore_after_bind(path, runtime):
            self.bind.assert_called_once()
            bound_server = self.bind.call_args.args[0]
            self.assertFalse(bound_server._ready.is_set())
            self.assertEqual(runtime.mode, "STOP")
            restore_checkpoint(path, runtime)

        with patch("server.restore_checkpoint", side_effect=restore_after_bind) as restore:
            server = self.start(self.path)
            restore.assert_called_once_with(self.path, server.runtime)
        self.assertFalse(self.sidecar.exists())
        state = self.request(server, "/api/state")
        self.assertEqual(state["locals"], {"HELD": True, "VOLATILE": False})
        self.assertEqual(state["mode"], "STOP")
        self.assertTrue(all(not s["inputs"] and not s["outputs"] for s in state["stations"]))
        self.assertFalse(self.sidecar.exists())  # GET does not consume or publish a checkpoint.

        self.request(server, "/api/mode", {"mode": "RUN"})

        def snapshot(path, runtime):
            self.assertTrue(server.done.is_set())
            self.assertFalse(server.clock.is_alive())
            self.assertEqual(runtime.mode, "RUN")
            save_checkpoint(path, runtime)

        with patch("server.save_checkpoint", side_effect=snapshot) as save:
            server.server_close()
            server.server_close()
            save.assert_called_once_with(self.path, server.runtime)
        self.listener_close.assert_called_once_with(server)
        self.request(server, "/api/input", {"address": 5, "bit": 0, "value": True}, code=503)
        self.assertEqual(server.runtime.state()["stations"][0]["inputs"], 0)
        fresh = self.start(self.path)
        self.assertFalse(self.sidecar.exists())
        self.assertEqual(fresh.runtime.mode, "STOP")
        self.assertEqual(fresh.runtime.retained_values(), {"HELD": True})

    def test_failed_bind_or_clock_start_does_not_touch_checkpoint(self):
        self.seed()
        original = self.sidecar.read_bytes()
        with (patch("server.restore_checkpoint", wraps=restore_checkpoint) as restore,
              patch("server.save_checkpoint", wraps=save_checkpoint) as save):
            self.bind.side_effect = OSError("Bind fehlgeschlagen")
            with self.assertRaisesRegex(OSError, "Bind fehlgeschlagen"):
                self.start(self.path)
            self.bind.side_effect = self.mock_bind
            with patch("server.threading.Thread.start", side_effect=RuntimeError("Kein Taktstart")):
                with self.assertRaisesRegex(RuntimeError, "Kein Taktstart"):
                    self.start(self.path)
            restore.assert_not_called()
            save.assert_not_called()
        self.assertEqual(self.sidecar.read_bytes(), original)
        self.assertEqual(self.start(self.path).runtime.retained_values(), {"HELD": True})

    def test_invalid_checkpoint_aborts_without_saving_and_can_be_renamed(self):
        self.sidecar.write_bytes(b"not a checkpoint")
        with patch("server.save_checkpoint", wraps=save_checkpoint) as save:
            with self.assertRaisesRegex(RetainError, "manuell umbenennen"):
                self.start(self.path)
            save.assert_not_called()
        self.listener_close.assert_called_once()
        self.assertEqual(self.sidecar.read_bytes(), b"not a checkpoint")
        self.sidecar.rename(self.sidecar.with_suffix(".rejected"))
        self.assertEqual(self.start(self.path).runtime.retained_values(), {"HELD": False})

    def test_project_lease_blocks_second_start_and_foreign_file_stays_untouched(self):
        self.seed()
        first = self.start(self.path)
        self.assertFalse(self.sidecar.exists())
        with self.assertRaisesRegex(RetainError, "bereits ein Simulator"):
            self.start(self.path, port=8081)
        self.assertFalse(self.sidecar.exists())
        self.sidecar.write_bytes(b"unexpected file")
        with self.assertRaises(RetainError):
            first.server_close()
        first.server_close()  # No retry of a failed snapshot.
        self.assertEqual(self.sidecar.read_bytes(), b"unexpected file")
        self.sidecar.unlink()
        self.assertEqual(self.start(self.path).runtime.retained_values(), {"HELD": False})

    def test_denied_lock_creation_keeps_v1_and_v2_read_only(self):
        symbolic = {**PLAIN_PROJECT, "program": "S5.Q0 := Start;", "symbols": [
            {"name": "Start", "address": 5, "port": "I", "bit": 0},
        ]}
        for version, project in ((1, PLAIN_PROJECT), (2, symbolic)):
            for error in (EROFS, EACCES):
                with self.subTest(version=version, error=error):
                    save_project(self.path, build_runtime(project))
                    original = self.path.read_bytes()
                    with (self.deny_lock_creation(error) as mkdir,
                          patch("server.restore_checkpoint") as restore,
                          patch("server.save_checkpoint") as checkpoint,
                          patch("server.save_project") as save):
                        server = self.start(self.path)
                        mkdir.assert_called_once_with(self.lockdir, mode=0o700, parents=True)
                        self.assertTrue(server.project_read_only)
                        self.assertEqual(self.request(server, "/api/state")["mode"], "STOP")
                        state = self.request(server, "/api/input", {"address": 5, "bit": 0, "value": True})
                        self.assertEqual(state["stations"][0]["inputs"], 1)
                        self.assertEqual(state["stations"][0]["outputs"], 0)
                        self.request(server, "/api/program", {"program": "", "expected": project}, code=503)
                        self.request(server, "/api/project", {**self.project, "expected": project}, code=503)
                        self.assertEqual(project_of(server.runtime), project)
                        server.server_close()
                        restore.assert_not_called()
                        checkpoint.assert_not_called()
                        save.assert_not_called()
                    self.assertEqual(self.path.read_bytes(), original)
                    self.assertFalse(self.lockdir.exists())
                    self.assertFalse(self.sidecar.exists())

    def test_denied_lock_creation_rejects_retain_or_any_checkpoint_entry(self):
        with self.deny_lock_creation():
            with self.assertRaisesRegex(RetainError, "Projektsperre konnte nicht angelegt"):
                self.start(self.path)  # RETAIN declarations, no checkpoint.
        save_project(self.path, build_runtime(PLAIN_PROJECT))
        self.sidecar.write_bytes(b"not a checkpoint")
        with self.deny_lock_creation():
            with self.assertRaisesRegex(RetainError, "Projektsperre konnte nicht angelegt"):
                self.start(self.path)
        self.assertEqual(self.sidecar.read_bytes(), b"not a checkpoint")
        self.sidecar.unlink()
        self.sidecar.symlink_to(self.path.with_name("missing.json"))
        with self.deny_lock_creation():
            with self.assertRaisesRegex(RetainError, "Projektsperre konnte nicht angelegt"):
                self.start(self.path)
        self.assertTrue(self.sidecar.is_symlink())

    def test_retain_without_checkpoint_aborts_if_existing_lock_masks_read_only_directory(self):
        self.lockdir.mkdir()
        original = self.path.read_bytes()
        self.assertFalse(self.sidecar.exists())
        open_file = os.open
        denied = []

        def deny_create(path, flags, *args, **kwargs):
            if flags & os.O_CREAT:
                denied.append(path)
                raise OSError(EROFS, "Schreibprobe auf schreibgeschütztem Dateisystem")
            return open_file(path, flags, *args, **kwargs)

        with (patch("sentinel.projects.retain_store.os.open", side_effect=deny_create),
              patch("server.save_checkpoint") as save):
            with self.assertRaises(RetainError):
                self.start(self.path)
            save.assert_not_called()
        self.assertTrue(denied, "Start muss die Schreibfähigkeit tatsächlich prüfen")
        self.bind.assert_called_once()
        server = self.bind.call_args.args[0]
        self.listener_close.assert_called_once_with(server)
        self.assertFalse(server._started)
        self.assertFalse(server.clock.is_alive())
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(set(self.path.parent.iterdir()), {self.path, self.lockdir})

    def test_existing_or_malformed_lock_is_not_bypassed(self):
        save_project(self.path, build_runtime(PLAIN_PROJECT))
        first = self.start(self.path)
        with self.deny_lock_creation() as mkdir:
            with self.assertRaisesRegex(RetainError, "bereits ein Simulator"):
                self.start(self.path)
            mkdir.assert_not_called()
        first.server_close()
        self.lockdir.rmdir()
        self.lockdir.write_bytes(b"not a lock directory")
        with self.deny_lock_creation() as mkdir:
            with self.assertRaisesRegex(RetainError, "Projektsperre konnte nicht geöffnet"):
                self.start(self.path)
            mkdir.assert_not_called()
        self.assertEqual(self.lockdir.read_bytes(), b"not a lock directory")

    def test_lock_appearing_during_denied_creation_is_not_bypassed(self):
        save_project(self.path, build_runtime(PLAIN_PROJECT))
        mkdir = Path.mkdir

        def concurrent_creation(path, *args, **kwargs):
            mkdir(path, *args, **kwargs)
            raise OSError(EROFS, "Sperrverzeichnis nicht anlegbar")

        with patch.object(Path, "mkdir", autospec=True, side_effect=concurrent_creation):
            with self.assertRaisesRegex(RetainError, "Projektsperre konnte nicht angelegt"):
                self.start(self.path)
        self.assertTrue(self.lockdir.is_dir())

    def test_fallback_requires_a_readable_project_and_the_expected_errno(self):
        save_project(self.path, build_runtime(PLAIN_PROJECT))
        with self.deny_lock_creation(ENOSPC):
            with self.assertRaisesRegex(RetainError, "Projektsperre konnte nicht geöffnet"):
                self.start(self.path)
        project_path = self.path.absolute()
        open_path = Path.open

        def deny_project_read(path, mode="r", *args, **kwargs):
            if path == project_path and mode == "rb":
                raise PermissionError(EACCES, "Lesen")
            return open_path(path, mode, *args, **kwargs)

        with (self.deny_lock_creation(),
              patch.object(Path, "open", autospec=True, side_effect=deny_project_read) as open_mock):
            with self.assertRaisesRegex(RetainError, "Projektprüfung fehlgeschlagen"):
                self.start(self.path)
            open_mock.assert_called_once_with(project_path, "rb")
        self.path.unlink()
        with self.deny_lock_creation():
            with self.assertRaisesRegex(RetainError, "Projektprüfung fehlgeschlagen"):
                self.start(self.path)

    def test_expected_program_ignores_only_line_endings(self):
        server = self.start(self.path)
        routes = (
            ("/api/project", self.project, False),
            ("/api/mode", {"mode": "RUN"}, False),
            ("/api/program", {"program": PROGRAM}, False),
            ("/api/program", {"program": PROGRAM}, True),
        )
        for path, data, legacy in routes:
            for ending in ("\r\n", "\r"):
                with self.subTest(path=path, legacy=legacy, ending=ending):
                    program = PROGRAM.replace("\n", ending)
                    stale = program.replace("    held", "  held", 1)
                    expected = stale if legacy else {**self.project, "program": stale}
                    self.request(server, path, {**data, "expected": expected}, code=409)
                    expected = program if legacy else {**self.project, "program": program}
                    state = self.request(server, path, {**data, "expected": expected})
                    if path == "/api/mode":
                        self.assertEqual(state["mode"], "RUN")
                        self.request(server, path, {"mode": "STOP"})
                    self.assertEqual(project_of(server.runtime), self.project)

    def test_identical_project_keeps_values_but_a_b_a_does_not_restore_them(self):
        self.seed()
        server = self.start(self.path)
        normalized = PROGRAM.replace("\n", "\r\n")
        self.request(server, "/api/program", {"program": normalized, "expected": PROGRAM})
        self.assertEqual(server.runtime.retained_values(), {"HELD": True})
        self.assertEqual(project_of(server.runtime), self.project)
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), {"version": 1, **self.project})

        changed = {**self.project, "addresses": [6, 5]}
        self.request(server, "/api/project", {**changed, "expected": self.project})
        self.assertEqual(server.runtime.retained_values(), {"HELD": False})
        self.request(server, "/api/project", {**self.project, "expected": changed})
        self.assertEqual(server.runtime.retained_values(), {"HELD": False})
        self.assertFalse(self.sidecar.exists())
        server.server_close()
        self.assertEqual(self.start(self.path).runtime.retained_values(), {"HELD": False})

    def test_no_project_path_no_checkpoint(self):
        with (patch("server.restore_checkpoint") as restore, patch("server.save_checkpoint") as save):
            self.start(None).server_close()
            restore.assert_not_called()
            save.assert_not_called()

    def test_cli_signals_exit_via_checkpoint_without_calling_shutdown(self):
        for sig in (signal.SIGTERM, signal.SIGINT):
            with self.subTest(sig=sig):
                self.seed()
                handlers = {}

                def install(signum, handler):
                    previous = handlers.get(signum, signal.SIG_DFL)
                    handlers[signum] = handler
                    return previous

                def handle_request(server):
                    self.assertFalse(self.sidecar.exists())
                    self.assertEqual(server.runtime.retained_values(), {"HELD": True})
                    handlers[sig](sig, None)

                with (patch("server.signal.signal", side_effect=install),
                      patch.object(ThreadingHTTPServer, "handle_request", autospec=True,
                                   side_effect=handle_request) as handle,
                      patch.object(Simulator, "shutdown", side_effect=AssertionError("shutdown in main")),
                      patch("builtins.print")):
                    main(["--project", str(self.path)])
                    handle.assert_called_once()
                self.assertEqual(handlers, {signal.SIGTERM: signal.SIG_DFL,
                                            signal.SIGINT: signal.SIG_DFL})
                restored = build_runtime(self.project)
                restore_checkpoint(self.path, restored)
                self.assertEqual(restored.retained_values(), {"HELD": True})


if __name__ == "__main__":
    unittest.main()
