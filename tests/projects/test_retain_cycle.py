"""RETAIN-Kalt-/Warmstart: nur in privaten Kopien, mit Uhrdoppel und echten Pipes."""

from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from runtime import Runtime, ScanError
from sentinel.native.rust_scan import LIBRARY, RustScan
from sentinel.projects import profile_memory as memory, retain_store as store
import server
import st_cycle as st
from tests.projects import test_profile_transfer as pipes
from tests.projects.test_retain_store import SAVED, SOURCE, SYMBOL
from tests.projects.test_st_cycle import END, EXAMPLES, Feed, OFF, ON, RESET, V1, start


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def command(path, mode):
    hashes = digest(path)
    if mode == "warm":
        hashes += " " + digest(store.checkpoint_path(path))
    return f"retain-start {mode} {hashes} 100 4\n"


class RetainCycle(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "a.json"
        self.path.write_bytes((EXAMPLES / "remanenz.json").read_bytes())
        self.cp = store.checkpoint_path(self.path)

    def seed(self):
        core = st.decode_project(self.path.read_bytes())
        core.restore_retained({"MERKZUSTAND": True})
        store.save_checkpoint(self.path, core)
        return self.cp.read_bytes()

    def drive(self, mode, first=OFF, *, backend=None, changes=(), before=None, approval=None):
        self.core = st.decode_project(self.path.read_bytes())
        self.out = StringIO()
        feed = Feed(self.path, changes, period=100)
        feed.lines = iter([approval or command(self.path, mode), first])
        read = feed.readline

        def receive(*args, **kwargs):
            result = read(*args, **kwargs)
            if result == first and before:
                before()
            return result

        feed.readline = receive
        with (patch.object(memory, "monotonic_ns", lambda: feed.now),
              patch.object(st, "decode_project", return_value=self.core)):
            st.session(self.path, feed, self.out, backend, retain=mode)
        return self.out.getvalue()

    def verify(self, report, words):
        self.assertTrue(report.endswith(END))
        self.assertEqual(list(map(int, re.findall(r"berechnet=(\d+)", report))), words)
        self.assertIn("RETAIN gespeichert · SHA-256 " + digest(self.cp), report)
        self.assertEqual(self.cp.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.core.retained_values(), json.loads(self.cp.read_bytes())["values"])
        self.assertTrue(self.core.confirms_stop((5,), 0, scans=len(words)))

    def test_set_hold_reset_and_orderly_early_stop(self):
        self.verify(self.drive("kalt", ON), [1] * 4)
        self.verify(self.drive("warm"), [1] * 4)
        self.verify(self.drive("warm", RESET, changes=[(1, "stop\n")]), [0])
        self.assertIn("Bediener-STOP", self.out.getvalue())
        self.verify(self.drive("warm"), [0] * 4)
        fresh = st.decode_project(self.path.read_bytes())
        store.restore_checkpoint(self.path, fresh)
        self.assertEqual(fresh.retained_values(), {"MERKZUSTAND": False})
        self.assertFalse(self.cp.exists())

    def test_explicit_choice_no_implicit_creation_or_consumption(self):
        with self.assertRaises(ValueError):
            st.session(V1, StringIO(), StringIO(), retain="kalt")
        with self.assertRaises(ValueError):
            st.session(self.path, StringIO(), StringIO(), retain="kalt", graph="SFC")
        with self.assertRaises(FileNotFoundError):
            st.session(self.path, StringIO(), StringIO(), retain="warm")
        self.assertNotIn("gespeichert", self.drive("kalt", "stop\n"))
        self.assertFalse(self.cp.exists())
        raw = self.seed()
        with self.assertRaisesRegex(ValueError, "Kaltstart"):
            self.drive("kalt")
        with self.assertRaises(ValueError):
            st.session(self.path, StringIO(), StringIO())
        for wrong in (start(self.path), command(self.path, "kalt"),
                      command(self.path, "warm").replace(digest(self.cp), "a" * 64)):
            with self.assertRaises(ValueError):
                self.drive("warm", approval=wrong)
        for bad in ("", "bild S5:00\n", "bild S7:0000\n"):
            with self.assertRaises(ValueError):
                self.drive("warm", bad)
        for report in (self.drive("warm", "stop\n"), self.drive("warm", approval="stop\n")):
            self.assertNotIn("gespeichert", report)
        self.assertEqual(self.cp.read_bytes(), raw)

    def test_v2_struct_with_nonretained_timer_and_work_bit(self):
        self.path.write_text(json.dumps(dict(version=2, program=SOURCE, symbols=[SYMBOL], addresses=[5])))
        self.verify(self.drive("kalt", ON), [1] * 4)
        self.assertEqual(self.core.retained_values(), SAVED)
        self.assertIs(self.core._locals["WORK"], False)
        self.assertIs(self.core._locals["DELAY"], self.core._local_initial["DELAY"])
        self.verify(self.drive("warm"), [1] * 4)
        self.assertIs(self.core.retained_values()["DATA.READY"], False)

    def test_changed_project_or_checkpoint_never_consumed(self):
        raw = self.seed()
        original = self.path.read_bytes()
        self.path.write_bytes(original.replace(b"S5.Q0", b"S5.Q1"))
        with self.assertRaisesRegex(ValueError, "Projektstand"):
            self.drive("warm")
        self.path.write_bytes(original)
        with self.assertRaisesRegex(ValueError, "Datei geändert"):
            self.drive("warm", before=lambda: self.path.write_bytes(original + b" "))
        self.assertEqual(self.cp.read_bytes(), raw)
        with self.assertRaisesRegex(ValueError, "Checkpoint seit"):
            self.drive("warm", before=lambda: self.cp.write_bytes(raw + b" "))
        self.assertEqual(self.cp.read_bytes(), raw + b" ")
        with self.assertRaisesRegex(ValueError, "Warmstart fehlt"):
            self.drive("warm", before=self.cp.unlink)
        with self.assertRaisesRegex(ValueError, "Kaltstart"):
            self.drive("kalt", before=lambda: self.cp.write_bytes(raw))
        self.assertEqual(self.cp.read_bytes(), raw)
        self.cp.write_bytes(raw.replace(b"true", b"false"))
        with self.assertRaisesRegex(ValueError, "Prüfsumme"):
            self.drive("warm")
        self.cp.unlink()
        self.cp.symlink_to(self.path)
        with self.assertRaises(ValueError):
            self.drive("warm")
        self.assertTrue(self.cp.is_symlink())

    def test_broken_restore_preserves_unconsumed_file(self):
        raw = self.seed()
        with patch.object(Runtime, "restore_retained"), self.assertRaisesRegex(ValueError, "Übernahme"):
            self.drive("warm")
        self.assertEqual(self.cp.read_bytes(), raw)

    def test_no_republication_after_consumption_on_eof_timeout_or_interrupt(self):
        for change, error in (((1, ""), ValueError), ((200_000_000, None), ScanError),
                              ((2, KeyboardInterrupt()), KeyboardInterrupt)):
            self.seed()
            with self.assertRaises(error):
                self.drive("warm", changes=[change])
            self.assertFalse(self.cp.exists())
            self.assertTrue(self.core.confirms_stop((5,), 0, scans=1))
            self.assertNotIn("berechnet=", self.out.getvalue())

    def test_reset_damage_or_project_replacement_prohibits_save(self):
        stop = st._ProjectScan.stop
        original = self.path.read_bytes()
        for fault in ("wrong", "integer", "project"):
            def change(scan):
                stop(scan)
                if fault == "project":
                    self.path.write_bytes(original + b" ")
                else:
                    scan.core._locals["MERKZUSTAND"] = False if fault == "wrong" else 1

            with patch.object(st._ProjectScan, "stop", change), self.assertRaises((ScanError, ValueError)):
                self.drive("kalt", ON)
            self.assertFalse(self.cp.exists())
            self.assertNotIn(END, self.out.getvalue())

    def test_no_success_on_collision_write_failure_or_failed_readback(self):
        def collision(*args):
            self.cp.write_bytes(b"fremd")
            publish(*args)

        publish = store._publish
        for fail in (OSError("Platz"), collision, lambda *args: None):
            with patch.object(store, "_publish", side_effect=fail), self.assertRaises((ValueError, OSError)):
                self.drive("kalt", ON)
            self.assertTrue(self.core.confirms_stop((5,), 0, scans=4))
            self.assertNotIn("berechnet=", self.out.getvalue())
            if fail is collision:
                self.assertEqual(self.cp.read_bytes(), b"fremd")
                self.cp.unlink()

    def test_late_failure_may_leave_file_but_never_success(self):
        save = store.save_checkpoint
        for fault in ("sync", "changed", "stop", "late"):
            expired = False

            def finish(path, core):
                nonlocal expired
                save(path, core)
                if fault == "sync":
                    raise OSError("Fehler nach Veröffentlichung")
                if fault == "changed":
                    self.cp.write_bytes(b"fremd")
                if fault == "stop":
                    core.set_mode("STOP")
                expired = True

            clock = memory._Deadline.now

            def slow(timer):
                if expired and fault == "late":
                    raise ScanError("Zeitgrenze des Speicherlaufs erreicht.")
                return clock(timer)

            with (patch.object(store, "save_checkpoint", finish), patch.object(memory._Deadline, "now", slow),
                  self.assertRaises((ScanError, ValueError, OSError))):
                self.drive("kalt", ON)
            self.assertNotIn("RETAIN gespeichert", self.out.getvalue())
            self.assertNotIn(END, self.out.getvalue())
            self.assertTrue(self.cp.exists())
            self.cp.unlink()

    def test_common_lease_and_changed_lock(self):
        fd = server._lease_project(self.path)
        try:
            with self.assertRaisesRegex(ValueError, "bereits"):
                self.drive("kalt")
        finally:
            os.close(fd)

        lock = self.path.with_name("a.json.retain.lock")

        def move():
            lock.rename(lock.with_name("alt"))
            lock.mkdir()

        with self.assertRaisesRegex(ValueError, "Sperre|sperre"):
            self.drive("kalt", before=move)
        self.assertFalse(self.cp.exists())

    @unittest.skipUnless(LIBRARY.is_file(), "Optionalen Rust-Kern zuerst bauen.")
    def test_native_cold_warm_and_rollback(self):
        backend = RustScan(force=True)
        self.verify(self.drive("kalt", ON, backend=backend), [1] * 4)
        self.assertIn("Kern Rust", self.out.getvalue())
        self.verify(self.drive("warm", backend=backend), [1] * 4)
        with patch.object(backend, "_execute_memory", return_value=2) as run, self.assertRaises(ScanError):
            self.drive("warm", RESET, backend=backend)
        self.assertEqual(run.call_count, 1)
        self.assertFalse(self.cp.exists())
        self.assertTrue(self.core.confirms_stop((5,), 0, scans=0))
        self.assertEqual(self.core.retained_values(), {"MERKZUSTAND": True})

    def test_new_process_per_start_and_parallel_lock(self):
        args = [sys.executable, "-B", "st_cycle.py", str(self.path), "--retain"]
        for mode, word, expected in (("kalt", ON, 1), ("warm", OFF, 1), ("warm", RESET, 0), ("warm", OFF, 0)):
            with subprocess.Popen([*args, mode], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE) as proc:
                try:
                    self.assertEqual(pipes.Native().read_until(proc, rb"(?s)SHA-256 ([0-9a-f]{64}).*oder stop\n"),
                                     digest(self.path))
                    other = subprocess.run([*args, mode], input=b"stop\n", capture_output=True, timeout=5)
                    self.assertEqual(other.returncode, 1)
                    self.assertIn(b"bereits", other.stderr)
                    proc.stdin.write((command(self.path, mode) + word + "stop\n").encode())
                    proc.stdin.flush()
                    self.assertEqual(proc.wait(timeout=5), 0, proc.stderr.read())
                    report = proc.stdout.read().decode()
                    self.assertTrue(report.endswith(END))
                    self.assertIn("berechnet=" + str(expected), report)
                    self.assertIn("RETAIN gespeichert · SHA-256 " + digest(self.cp), report)
                finally:
                    if proc.poll() is None:
                        proc.kill()
