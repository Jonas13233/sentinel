"""Fester Runner: Startsperre im temporären Verzeichnis, nur Speicherbus."""

from contextlib import contextmanager, nullcontext, redirect_stderr, redirect_stdout
import io
from io import StringIO
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import dp_runner as dp
from sentinel.native.rust_scan import LIBRARY
from tests.profibus.test_dp_runner import FakeBus


LIVE = ("--enable-outputs",)
SHADOW = ("--shadow",)
NATIVE = (*SHADOW, "--rust-scan")
_DEFAULT = object()


class FixedRestart(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.project = self.base / "V1.json"
        self.project.write_text(json.dumps(dict(version=1, addresses=[5],
                                                program="S5.Q0 := S5.I0;\n" * 18)))
        self.new_root("state")
        self.openings = 0
        self.handlers = {}

    def new_root(self, name):
        self.root = self.base / name
        self.root.mkdir(mode=0o700)
        self.marker = self.root / dp._LOCK_NAME

    def invoke(self, flags=LIVE, *, fault="", output=_DEFAULT, port="/synthetisch", during=None):
        bus = self.bus = FakeBus((5,))
        if fault == "missing":
            bus.missing = lambda _: bus.null_start is not None
        run = dp.run

        def install(sig, handler):
            old = self.handlers.get(sig)
            self.handlers[sig] = handler
            return old

        @contextmanager
        def opening(*args, **kwargs):
            self.openings += 1
            if fault == "open":
                raise OSError("Öffnungsfehler")
            if during:
                during()
            yield bus
            if fault == "close":
                raise OSError("Schließfehler")

        def drive(*args, **kwargs):
            if fault == "stop":
                self.handlers[signal.SIGINT](signal.SIGINT, None)
            return run(*args, clock=bus.clock, pause=bus.pause, **kwargs)

        with (patch.object(dp, "_LOCK_ROOT", self.root),
              patch.object(dp, "_pinned_port", nullcontext),
              patch.object(dp, "open_bus", opening), patch.object(dp, "run", drive),
              patch.object(signal, "signal", install), redirect_stderr(StringIO()) as err,
              redirect_stdout(StringIO() if output is _DEFAULT else output) as out):
            rc = dp.main([str(self.project), "--port", port, "--duration", "1", *flags])
        self.assertFalse(any(self.handlers.values()))
        text = out.getvalue() if isinstance(out, StringIO) and not out.closed else ""
        return rc, text, err.getvalue()

    def blocked(self, flags=LIVE):
        before = self.openings
        original = self.marker.lstat()
        code, out, err = self.invoke(flags, port="/anderer-pfad")
        self.assertEqual((code, self.openings, self.bus.calls), (1, before, []), err)
        self.assertIn("DP-Runner gesperrt", err)
        self.assertNotIn("berechnet", out)
        self.assertTrue(os.path.samestat(original, self.marker.lstat()))

    def test_missing_null_confirmation_blocks_other_modes_project_and_port(self):
        rc, _, err = self.invoke(fault="missing")
        self.assertEqual((rc, self.openings), (1, 1))
        self.assertIn("Nulltransfer nicht bestätigt", err)
        self.assertTrue(any(q[5] for _, q in self.bus.calls))
        self.assertTrue(all(not q[5] for _, q in self.bus.calls[self.bus.null_start:]))
        self.project = self.base / "anderes.json"
        self.project.write_text(json.dumps(dict(version=1, addresses=[6], program="S6.Q15 := TRUE;")))
        for flags in ((), SHADOW, LIVE):
            self.blocked(flags)

    def test_exclusive_before_open_and_new_explicit_start_after_success(self):
        seen = []

        def concurrent():
            seen.append((self.marker.read_bytes(), stat.S_IMODE(self.marker.stat().st_mode)))
            # Eigene CLI-Instanz; keine gemeinsamen Signale oder Buszugriffe.
            child = self.child("blocked")
            seen.append((child.returncode, "DP-Runner gesperrt" in child.stderr))

        code, _, err = self.invoke(during=concurrent)
        self.assertEqual((code, self.openings), (0, 1), err)
        self.assertEqual(seen, [(b"", 0o600), (1, True)])
        self.assertFalse(self.marker.exists())
        for flags in ((), SHADOW, LIVE):
            code, _, err = self.invoke(flags)
            self.assertEqual(code, 0, err)
            self.assertFalse(self.marker.exists())
            self.assertEqual(any(q[5] for _, q in self.bus.calls), flags == LIVE)
        self.assertEqual(self.openings, 4)

    def child(self, stage):
        source = """
from pathlib import Path
import contextlib, os, sys
import dp_runner as dp
from tests.profibus.test_dp_runner import FakeBus
dp._LOCK_ROOT = Path(sys.argv[1])
dp._pinned_port = contextlib.nullcontext
bus = FakeBus((5,))
old = dp.run
stage = sys.argv[3]
@contextlib.contextmanager
def opening(*args, **kw):
    if stage != "lost":
        os._exit(78)
    yield bus
    os._exit(79)
dp.open_bus = opening
dp.run = lambda *a, **k: old(*a, clock=bus.clock, pause=bus.pause, **k)
sys.exit(dp.main([sys.argv[2], "--port", "/synthetisch", "--duration", "1"]))
"""
        return subprocess.run([sys.executable, "-B", "-c", source, str(self.root), str(self.project), stage],
                              cwd=Path(__file__).resolve().parents[2], timeout=5,
                              capture_output=True, text=True)

    def test_process_loss_after_null_phase_before_close_blocks_fresh_process(self):
        self.assertEqual(self.child("lost").returncode, 79)
        result = self.child("blocked")
        self.assertEqual(result.returncode, 1)
        self.assertIn("DP-Runner gesperrt", result.stderr)
        self.blocked()

    def test_stop_opening_and_closing_errors_keep_marker(self):
        for fault, detail in (("stop", "Abbruchsignal"), ("open", "Öffnungsfehler"), ("close", "Schließfehler")):
            with self.subTest(fault=fault):
                self.new_root(fault)
                code, _, err = self.invoke((), fault=fault)
                self.assertEqual(code, 1)
                self.assertIn(detail, err)
                self.assertIn("bleibt gesperrt", err)
                self.blocked()

    def test_missing_shared_and_redirected_state_directory(self):
        private = self.root
        shared = self.base / "public"
        shared.mkdir()
        shared.chmod(0o755)
        link = self.base / "link"
        link.symlink_to(private)
        for self.root in (self.base / "missing", shared, link):
            with self.subTest(root=self.root):
                code, _, err = self.invoke()
                self.assertEqual((code, self.openings), (1, 0))
                self.assertIn("Sperrordner", err)
        self.assertEqual(list(private.iterdir()), [])
        self.assertEqual(list(shared.iterdir()), [])

    def test_foreign_entry_never_replaced_or_followed(self):
        for name in ("file", "link", "fifo"):
            with self.subTest(name=name):
                self.new_root(name)
                if name == "link":
                    self.marker.symlink_to("missing")
                elif name == "fifo":
                    os.mkfifo(self.marker)
                else:
                    self.marker.write_text("fremd")
                self.blocked()
                if name == "file":
                    self.assertEqual(self.marker.read_text(), "fremd")

    def test_sync_failure_and_signal_during_acquisition_no_open(self):
        for stage in ("file", "folder", "signal"):
            with self.subTest(stage=stage):
                self.new_root(stage)
                calls = []

                def sync(fd):
                    calls.append(fd)
                    if stage == "signal":
                        self.handlers[signal.SIGTERM](signal.SIGTERM, None)
                    elif len(calls) == (1 if stage == "file" else 2):
                        raise OSError("Speicherfehler")

                with patch.object(os, "fsync", sync):
                    code, _, err = self.invoke()
                self.assertEqual((code, self.openings), (1, 0))
                self.assertIn("Abbruchsignal" if stage == "signal" else "nicht bestätigt", err)
                self.blocked()

    def test_stdout_write_and_flush_failures_before_release(self):
        class Broken(StringIO):
            def write(stream, text):
                if stage == "write":
                    raise BrokenPipeError("Ausgabe abgebrochen")
                return super().write(text)

            def flush(stream):
                if stage == "flush":
                    raise OSError("Ausgabe abgebrochen")

        for stage in ("write", "flush"):
            with self.subTest(stage=stage):
                self.new_root(stage)
                code, _, err = self.invoke(SHADOW, output=Broken())
                self.assertEqual(code, 1)
                self.assertIn("Ausgabe abgebrochen", err)
                self.blocked()

    def test_short_final_line_after_null_phase_keeps_lock_in_every_mode(self):
        for index, (flags, stage) in enumerate((((), "Laufzeit"), (LIVE, "Laufzeit"), (SHADOW, "Prüfbetrieb"))):
            with self.subTest(flags=flags):
                self.new_root(f"kurz-{index}")
                status = self.base / f"Status-{index}.json"
                observed = []

                class Short(StringIO):
                    def write(s, data):
                        if data.startswith(stage):
                            observed.append((self.marker.exists(), self.bus.null_start, len(self.bus.calls)))
                            return super().write(data[:2])
                        return super().write(data)

                code, out, err = self.invoke((*flags, "--status-file", str(status)), output=Short())
                self.assertEqual(code, 1)
                self.assertIn("Unvollständige Konsolenausgabe", err)
                self.assertTrue(out.endswith(stage[:2]))
                self.assertEqual(observed, [(True, self.bus.null_start, len(self.bus.calls))])
                self.assertTrue(self.bus.calls[self.bus.null_start:])
                self.assertTrue(all(not q[5] for _, q in self.bus.calls[self.bus.null_start:]))
                self.assertEqual(any(q[5] for _, q in self.bus.calls), flags == LIVE)
                # Schon vor dem Ausgabefehler abgeschlossen: keine nachträgliche
                # Garantie der Sperrfreigabe durch den Status.
                report = json.loads(status.read_bytes())
                self.assertFalse(report["active"])
                self.assertEqual(report["message"], "Laufzeit beendet.")
                self.blocked()

    @unittest.skipUnless(LIBRARY.is_file(), "Optionalen Rust-Kern zuerst lokal bauen.")
    def test_short_native_selection_withholds_trace_and_keeps_lock(self):
        class Short(StringIO):
            def write(self, text):
                if text.startswith("Scankern für den Prüfbetrieb: Rust"):
                    return super().write(text[:2])
                return super().write(text)

        code, out, err = self.invoke(NATIVE, output=Short())
        self.assertEqual((code, out), (1, "Laufzeit beendet.\nSc"))
        self.assertIn("Unvollständige Konsolenausgabe", err)
        self.assertTrue(all(not q[5] for _, q in self.bus.calls))
        self.blocked(LIVE)

    def test_bad_output_before_open_and_unbuffered_short_write_after_close(self):
        class Short(io.FileIO):
            def write(self, data):
                return super().write(data[:2])

        log = self.base / "ausgabe"
        closed = StringIO()
        closed.close()
        r, w = os.pipe2(os.O_NONBLOCK)
        self.addCleanup(os.close, r)
        with io.TextIOWrapper(io.FileIO(w, "w"), write_through=True) as nonblocking:
            for stream in (None, closed, nonblocking):
                code, _, err = self.invoke(LIVE, output=stream)
                self.assertEqual((code, self.openings, self.bus.calls), (1, 0, []))
                self.assertIn("Standardausgabe", err)
                self.assertFalse(self.marker.exists())
        with io.TextIOWrapper(Short(log, "w"), write_through=True, encoding="utf-8") as raw:
            code, _, err = self.invoke(SHADOW, output=raw)
        self.assertEqual((code, self.openings, log.read_bytes()), (1, 1, b"La"))
        self.assertIn("Unvollständige Konsolenausgabe", err)
        self.blocked(LIVE)

    def test_switched_stdout_and_broken_error_channel_never_release(self):
        def replace():
            sys.stdout = StringIO()

        code, out, err = self.invoke(SHADOW, during=replace)
        self.assertEqual((code, out), (1, ""))
        self.assertIn("Standardausgabe gewechselt", err)
        self.assertTrue(all(not q[5] for _, q in self.bus.calls))
        self.blocked()
        self.new_root("fehlerkanal")
        with (redirect_stdout(None), redirect_stderr(None), patch.object(dp, "_LOCK_ROOT", self.root),
              patch.object(dp, "_pinned_port", side_effect=AssertionError), patch.object(dp, "open_bus") as opening):
            code = dp.main([str(self.project), "--port", "/synthetisch", "--duration", "1"])
        self.assertEqual(code, 1)
        opening.assert_not_called()
        self.assertFalse(self.marker.exists())

    def test_offline_target_output_short_without_device_or_lock(self):
        class Short(StringIO):
            def write(self, text):
                return super().write(text[:2])

        digest = dp._Target.capture(dp.load_project(self.project)[1]).digest
        with (redirect_stdout(Short()) as log, redirect_stderr(StringIO()) as err,
              patch.object(dp, "_pinned_port", side_effect=AssertionError),
              patch.object(dp, "restart_lock", side_effect=AssertionError),
              patch.object(dp, "open_bus", side_effect=AssertionError), self.assertRaises(SystemExit) as stopped):
            dp.main([str(self.project), "--check-target", "--expected-target-sha256", digest])
        self.assertEqual((stopped.exception.code, log.getvalue()), (2, "V1"))
        self.assertIn("Unvollständige Konsolenausgabe", err.getvalue())
        self.assertFalse(self.marker.exists())

    def test_marker_replaced_while_closing_is_not_removed(self):
        close = os.close

        def finish(fd):
            marker = stat.S_ISREG(os.fstat(fd).st_mode)
            close(fd)
            if marker:
                self.marker.rename(self.root / "original")
                self.marker.write_bytes(b"fremd")

        with patch.object(os, "close", finish):
            code, _, err = self.invoke()
        self.assertEqual(code, 1)
        self.assertIn("ausgetauscht", err)
        self.assertEqual(self.marker.read_bytes(), b"fremd")
        self.blocked()

    def test_close_boundaries_and_last_directory_sync(self):
        close = os.close
        for stage in ("marker", "folder", "last_sync"):
            with self.subTest(stage=stage):
                self.new_root(stage)

                def finish(fd):
                    folder = stat.S_ISDIR(os.fstat(fd).st_mode)
                    close(fd)
                    if stage == ("folder" if folder else "marker"):
                        raise OSError("Schließen fehlgeschlagen")

                syncs = [None, None, OSError("Nachlauf") if stage == "last_sync" else None]
                with patch.object(os, "close", finish), patch.object(os, "fsync", side_effect=syncs):
                    code, _, err = self.invoke()
                self.assertEqual(code, 1)
                self.assertIn("Abschlussfehler", err)
                # Ordner-Sync und -Close nach unlink: kein Rückrollen.
                self.assertEqual(self.marker.exists(), stage == "marker")
                if stage == "marker":
                    self.blocked()

    @unittest.skipUnless(LIBRARY.is_file(), "Optionalen Rust-Kern zuerst lokal bauen.")
    def test_native_shadow_and_output_mode_share_one_lock(self):
        code, out, err = self.invoke(NATIVE)
        self.assertEqual(code, 0, err)
        self.assertIn("Scankern für den Prüfbetrieb: Rust", out)
        self.assertTrue(all(not q[5] for _, q in self.bus.calls))
        code, _, err = self.invoke(NATIVE, fault="missing")
        self.assertEqual(code, 1)
        self.assertIn("Nulltransfer nicht bestätigt", err)
        self.blocked()
        self.blocked(NATIVE)
