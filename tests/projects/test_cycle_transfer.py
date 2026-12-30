"""Lokale Originalübernahme mit getrennter Bedien- und Projektpipe."""

from contextlib import redirect_stderr
from hashlib import sha256
from io import StringIO
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import cycle_transfer as ct
import profile_transfer as channel
from runtime import Runtime
from sentinel.native.rust_scan import LIBRARY, RustScan
from sentinel.projects import profile_memory as memory
from tests.projects import test_profile_transfer as pipes
from tests.projects.test_graph_cycle import PROJECTS, line
from tests.projects.test_st_cycle import END, EXAMPLES, Feed, V1, V2


CASES = (("ST", V1, 1, [1, 7, 3, 3]), ("ST", V2, 1, [0, 0, 0, 1]),
         ("KOP", PROJECTS["KOP"], 3, [1] * 4), ("FUP", PROJECTS["FUP"], 4, [1] * 4),
         ("SFC", PROJECTS["SFC"], 3, [0, 1, 4, 4]))
ACCEPT = "uebernehmen A\n"
START = "ram-start B C 20 4\n"


class CycleTransfer(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "mein Projekt.json"
        self.path.write_bytes(V1.read_bytes())
        self.compare = f"vergleichen B {self.path}\n"
        for name in ("dp_runner.open_bus", "dp_shadow._run", "sentinel.profibus.live_wire.Wire.__enter__",
                     "sentinel.projects.retain_store.lease_project", "sentinel.projects.retain_store.save_checkpoint"):
            guard = patch(name, side_effect=AssertionError(name))
            mock = guard.start()
            self.addCleanup(guard.stop)
            self.addCleanup(mock.assert_not_called)

    def drive(self, commands, language="ST", *, backend=None, writer=None, hook=None, changes=(), project_fd=None):
        feed = Feed(self.path, changes)
        feed.lines = iter(commands)
        self.out = writer if writer is not None else StringIO()
        read = feed.readline

        def receive(*args, **kwargs):
            result = read(*args, **kwargs)
            if hook:
                hook(result)
            return result

        feed.readline = receive
        cores = []
        decode = ct.decode_project

        def track(raw):
            self.core = decode(raw)
            cores.append(self.core)
            return self.core

        with (patch.object(ct, "token_hex", side_effect=list("ABCDE")),
              patch.object(ct, "decode_project", track),
              patch.object(memory, "monotonic_ns", lambda: feed.now)):
            ct.session(self.path, language, sha256(self.path.read_bytes()).hexdigest(), feed, self.out, backend,
                       project_fd=project_fd)
        self.assertEqual(len(cores), 2)
        self.assertIsNot(cores[0], cores[1])
        self.assertTrue(cores[0].confirms_start((5,)))
        return self.out.getvalue()

    def test_validate_before_launch_and_reject_wrong_authority(self):
        for language, name in (("ST", "remanenz"), ("ST", "kontaktplan"), ("KOP", "funktionsplan"),
                               ("SFC", "symbolik"), ("FUP", "schrittkette"), ("ST", "mischprofil.shadow")):
            self.path.write_bytes((EXAMPLES / (name + ".json")).read_bytes())
            with patch.object(channel, "_send", side_effect=AssertionError), self.assertRaises(ValueError):
                self.drive([], language)
        with patch.object(channel, "_send", side_effect=AssertionError):
            for bad in (b"", b"stop\n", b" " * 65537, b'{"version":1,"version":2}'):
                self.path.write_bytes(bad)
                with self.assertRaises(ValueError):
                    self.drive([])
            for digest in ("abcd", "0" * 64, "z" * 64):
                with self.assertRaises(ValueError):
                    ct.session(V1, "ST", digest, StringIO(), StringIO())
        for option in ("--service", "--retain", "--port", "--console"):
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit) as caught:
                ct.main(["ST", "a" * 64, str(self.path), option])
            self.assertEqual(caught.exception.code, 2)

    def test_channel_faults_before_offer(self):
        raw = self.path.read_bytes()
        for data, code in ((raw, 1), (raw[:-1], 0), (raw + b"x", 0), (b"x" + raw[1:], 0)):
            with pipes.process(data, code), self.assertRaises(ValueError):
                self.drive([])
            self.assertEqual(self.out.getvalue(), "")
        with patch.object(channel, "_SENDER", self.path.parent / "fehlt"), self.assertRaisesRegex(ValueError, "Rust"):
            self.drive([])

    def test_receiver_keeps_source_and_start_checks_without_local_sender(self):
        raw = self.path.read_bytes()
        with (patch.object(ct, "send_file", side_effect=AssertionError),
              patch.object(ct.project_pipe, "receive", return_value=raw) as receive):
            report = self.drive([ACCEPT, self.compare, START, line(1)], project_fd=7)
            receive.assert_called_once_with(7, len(raw))
            self.assertTrue(report.endswith(END))
            with self.assertRaisesRegex(ValueError, "RAM-Vergleich"):
                self.drive([ACCEPT, START], project_fd=7)
            with self.assertRaisesRegex(ValueError, "Quelle vor Übernahme"):
                self.drive([ACCEPT], hook=lambda _: self.path.write_bytes(raw + b" "), project_fd=7)
            self.assertNotIn("RAM-Stand", self.out.getvalue())
            with self.assertRaisesRegex(ValueError, "Referenz"):
                self.drive([], project_fd=7)
            self.assertEqual(self.out.getvalue(), "")
            receive.reset_mock()
            with self.assertRaises(ValueError):
                self.drive([], "KOP", project_fd=7)
            receive.assert_not_called()

    def test_sender_never_forwards_unconfirmed_data_or_reads_commands(self):
        args = ["ST", sha256(self.path.read_bytes()).hexdigest(), str(self.path), "--senden"]
        raw = self.path.read_bytes()
        with (patch.object(ct, "MemoryInput", side_effect=AssertionError),
              patch.object(ct.project_pipe, "send") as forward, redirect_stderr(StringIO())):
            for data, code in ((raw, 1), (raw[:-1], 0), (b"x" + raw[1:], 0)):
                with pipes.process(data, code):
                    self.assertEqual(ct.main(args), 1)
            forward.assert_not_called()
            with pipes.process(raw):
                self.assertEqual(ct.main(args), 0)
            forward.assert_called_once_with(raw)

    def test_separate_channel_cli_exclusions(self):
        args = ["ST", "a" * 64, str(self.path)]
        for options in ("--senden --senden", "--senden --projekt-fd 3", "--senden --rust-scan",
                        "--senden --taktbild S5", "--senden --zweiter-kaltlauf", "--projekt-fd 2",
                        "--projekt-fd 3 --projekt-fd 4", "--projekt-fd 3 --kanaele a b"):
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit) as caught:
                ct.main(args + options.split())
            self.assertEqual(caught.exception.code, 2)

    def test_path_or_core_changed_before_adoption(self):
        initial = self.path.read_bytes()
        for defect in ("file", "scan"):
            def change(_):
                if defect == "file":
                    self.path.write_bytes(initial + b" ")
                else:
                    self.core.scan({5: 1}, now_ns=0)

            self.path.write_bytes(initial)
            with pipes.process(initial), self.assertRaises(ValueError):
                self.drive([ACCEPT], hook=change)
            self.assertNotIn("RAM-Stand B", self.out.getvalue())

    def test_no_start_before_receipt_and_fresh_match(self):
        other = self.path.parent / "andere.json"
        other.write_bytes(self.path.read_bytes() + b"\n")
        mismatch = f"vergleichen B {other}\n"
        for commands in ([""], ["uebernehmen B\n"], [ACCEPT, START], [ACCEPT, "vergleichen A x\n"],
                         [ACCEPT, mismatch, START], [ACCEPT, self.compare, mismatch, START],
                         [ACCEPT, self.compare, self.compare, START],
                         [ACCEPT, self.compare, "ram-start B A 20 4\n"],
                         [ACCEPT, self.compare, "ram-start A C 20 4\n"],
                         [ACCEPT, self.compare, "ram-start B C 1000 61\n"]):
            with (pipes.process(self.path.read_bytes()), patch.object(Runtime, "scan", side_effect=AssertionError),
                  patch.object(Runtime, "enable_rust_scan", side_effect=AssertionError), self.assertRaises(ValueError)):
                self.drive(commands, backend=object())
            self.assertNotIn("Speicher bereit", self.out.getvalue())
        with pipes.process(self.path.read_bytes()):
            report = self.drive([ACCEPT, mismatch, "stand\n", self.compare, START, line(1)])
        self.assertIn("Start gesperrt", report)
        self.assertEqual(report.count("STOP · RAM-Stand B"), 2)
        self.assertIn("Anzahl erreicht", report)

    def test_stop_before_and_after_adoption(self):
        for prefix in ([], [ACCEPT], [ACCEPT, self.compare], [ACCEPT, self.compare, START]):
            with pipes.process(self.path.read_bytes()), patch.object(Runtime, "scan", side_effect=AssertionError):
                report = self.drive(prefix + ["stop\n"])
            self.assertNotIn("berechnet=", report)
            self.assertEqual(self.core.mode, "STOP")
            self.assertEqual(self.core.stop_generation, int(START in prefix))

    def test_short_installation_output_consumes_no_start(self):
        class Short(StringIO):
            def write(self, text):
                return 1 if "RAM-Stand B" in text else super().write(text)

        with pipes.process(self.path.read_bytes()), self.assertRaises(OSError):
            self.drive([ACCEPT], writer=Short())
        self.assertTrue(self.core.confirms_start((5,)))

    def test_abort_during_run_no_report(self):
        for error, next_line in ((ValueError, ""), (KeyboardInterrupt, KeyboardInterrupt())):
            with pipes.process(self.path.read_bytes()), self.assertRaises(error):
                self.drive([ACCEPT, self.compare, START, line(1)], changes=[(1, next_line)])
            self.assertTrue(self.core.confirms_stop((5,), 0, inputs={5: 1}, scans=1))
            self.assertNotIn(END, self.out.getvalue())

    @unittest.skipUnless(channel._SENDER.is_file() and LIBRARY.is_file(), "Rust-Bau erforderlich")
    def test_originals_without_source_after_installation(self):
        other = self.path.parent / "vergleich.json"
        for language, source, value, expected in CASES:
            for backend in (None, RustScan(force=True)):
                raw = source.read_bytes()
                self.path.write_bytes(raw)
                other.write_bytes(raw)
                compare = f"vergleichen B {other}\n"

                def remove(cmd):
                    if cmd == compare:
                        self.path.unlink()
                    if cmd == START:
                        other.unlink()

                report = self.drive([ACCEPT, compare, START, line(value)], language, backend=backend, hook=remove)
                self.assertEqual(list(map(int, re.findall(r"berechnet=(\d+)", report))), expected)
                self.assertTrue(report.endswith(END))
                self.assertTrue(self.core.confirms_stop((5,), 0, inputs={5: value}, scans=4))
                if language == "SFC":
                    self.assertEqual(report.count("ausgeführt"), 4)
                    self.assertEqual(self.core.sfc_position(), (1, None))
                if backend:
                    self.assertIn("Rust-SFC-Tabelle" if language == "SFC" else "Kern Rust", report)

    @unittest.skipUnless(channel._SENDER.is_file(), "Rust-Sender erforderlich")
    def test_maximum_file_real_sender_and_wrong_endpoint(self):
        raw = self.path.read_bytes().ljust(65536)
        self.path.write_bytes(raw)
        self.assertIn("Anzahl erreicht", self.drive([ACCEPT, self.compare, START, line(1)]))
        self.path.unlink()
        self.path.symlink_to(V1)
        with self.assertRaises(ValueError):
            self.drive([])
        self.path.unlink()
        os.mkfifo(self.path)
        with self.assertRaises(ValueError):
            ct.session(self.path, "ST", sha256(raw).hexdigest(), StringIO(), StringIO())

    def _run_until_stop(self, proc, value, expected):
        read = pipes.Native().read_until
        offer = read(proc, rb"uebernehmen ([a-f0-9]{16}) oder stop\n")
        proc.stdin.write(f"uebernehmen {offer}\n".encode())
        proc.stdin.flush()
        identity = read(proc, rb"(?s)RAM-Stand ([a-f0-9]{16}).*PFAD .*stop\n")
        proc.stdin.write(f"vergleichen {identity} {self.path}\n".encode())
        proc.stdin.flush()
        code = read(proc, rb"ram-start \S+ ([a-f0-9]{16}) TAKT_MS ANZAHL oder stop\n")
        self.path.unlink()
        data = f"ram-start {identity} {code} 100 4\n" + line(value) + "stop\n"
        proc.stdin.write(data.encode())
        proc.stdin.flush()
        self.assertEqual(proc.wait(timeout=5), 0, proc.stderr.read())
        report = proc.stdout.read().decode()
        self.assertEqual(re.findall(r"berechnet=(\d+)", report), [str(expected[0])])
        self.assertIn("Bediener-STOP", report)
        self.assertTrue(report.endswith(END))

    @unittest.skipUnless(channel._SENDER.is_file(), "Rust-Sender erforderlich")
    def test_independent_receiver_and_sender_at_limit(self):
        raw = V1.read_bytes().ljust(65536)
        self.path.write_bytes(raw)
        source = self.path.parent / "quelle.json"
        source.write_bytes(raw)
        args = [sys.executable, "-B", "cycle_transfer.py", "ST", sha256(raw).hexdigest()]
        reader, writer = os.pipe()
        with os.fdopen(reader, "rb") as project, os.fdopen(writer, "wb") as target, subprocess.Popen(
                args + [str(self.path), "--projekt-fd", str(reader)], pass_fds=(reader,),
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
            try:
                project.close()
                sent = subprocess.run(args + [str(source), "--senden"], stdin=subprocess.DEVNULL,
                                      stdout=target, stderr=subprocess.PIPE, timeout=8)
                target.close()
                self.assertEqual(sent.returncode, 0, sent.stderr)
                source.unlink()
                self._run_until_stop(proc, 1, [1])
            finally:
                if proc.poll() is None:
                    proc.kill()

    @unittest.skipUnless(channel._SENDER.is_file(), "Rust-Sender erforderlich")
    def test_separate_cli_process_and_command_pipe(self):
        for language, source, value, expected in CASES:
            self.path.write_bytes(source.read_bytes())
            digest = sha256(self.path.read_bytes()).hexdigest()
            args = [sys.executable, "-B", "cycle_transfer.py", language, digest, str(self.path)]
            with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE) as proc:
                try:
                    self._run_until_stop(proc, value, expected)
                finally:
                    if proc.poll() is None:
                        proc.kill()
