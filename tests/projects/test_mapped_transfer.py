"""V2-ST und Kanaldatei gemeinsam in STOP übernehmen, getrennt starten."""

from contextlib import redirect_stderr
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import cycle_transfer as ct
import mapped_cycle as ea
import profile_transfer as channel
from runtime import Runtime, ScanError
from sentinel.native.rust_scan import LIBRARY, RustScan
from sentinel.projects import profile_memory as memory
from tests.projects.test_cycle_transfer import ACCEPT
from tests.projects.test_mapped_cycle import frame, pair
from tests.projects import test_profile_transfer as pipes
from tests.projects.test_st_cycle import END, EXAMPLES, Feed


START = "ea-ram-start B C 20 4\n"


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def compare(paths, identity="B"):
    return f"ea-vergleichen {identity} {shlex.join(list(map(str, paths)))}\n"


def local(fd, size):
    return os.pread(fd, size, 0)


class TransferPair(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.source = Path(tmp.name) / "ST Beispiel.json"
        self.links = Path(tmp.name) / "E A 'Zuordnung'.json"
        self.paths = self.source, self.links
        self.copy()
        for name in ("dp_runner.open_bus", "dp_shadow._run", "sentinel.profibus.live_wire.Wire.__enter__",
                     "sentinel.projects.retain_store.lease_project", "sentinel.projects.retain_store.save_checkpoint",
                     "profile_map._translate", "runner_preview._translate"):
            guard = patch(name, side_effect=AssertionError(name))
            mock = guard.start()
            self.addCleanup(guard.stop)
            self.addCleanup(mock.assert_not_called)

    def copy(self, name="einschaltzeit"):
        for path, example in zip(self.paths, pair(name)):
            path.write_bytes(example.read_bytes())

    def drive(self, commands, *, hashes=None, changes=(), hook=None, backend=None, rust_io=False, writer=None):
        expected, mapped = hashes or tuple(map(digest, self.paths))
        self.out = StringIO() if writer is None else writer
        self.cores = []
        decode = ea.decode_project

        def track(raw):
            core = decode(raw)
            self.cores.append(core)
            return core

        feed = Feed(self.source, changes)
        feed.lines = iter(commands)
        read = feed.readline

        def command(*args, **kwargs):
            line = read(*args, **kwargs)
            if hook:
                hook(line)
            return line

        feed.readline = command
        with (patch.object(ct, "token_hex", side_effect=list("ABCDE")),
              patch.object(ea, "decode_project", track), patch.object(memory, "monotonic_ns", lambda: feed.now)):
            ct.session(self.source, "ST", expected, feed, self.out, backend,
                       channels=(mapped, self.links), rust_io=rust_io)
        self.assertEqual(len(self.cores), 2)
        self.assertIsNot(self.cores[0], self.cores[1])
        self.assertTrue(self.cores[0].confirms_start((5,)))
        return self.out.getvalue()

    def test_both_hashes_pair_and_coverage_before_first_sender(self):
        with patch.object(channel, "_send", side_effect=AssertionError):
            for bad in ("A" * 64, "0" * 64, "a"):
                for hashes in ((bad, digest(self.links)), (digest(self.source), bad)):
                    with self.assertRaises(ValueError):
                        self.drive([], hashes=hashes)
            for name in ("zeitzaehler", "kontaktplan", "remanenz", "zeitfreigabe"):
                self.source.write_bytes((EXAMPLES / (name + ".json")).read_bytes())
                with self.assertRaises(ValueError):
                    self.drive([])
            self.copy()
            doc = json.loads(self.links.read_bytes())
            doc["links"].pop()
            self.links.write_text(json.dumps(doc))
            with self.assertRaises(ValueError):
                self.drive([])
            self.links.write_bytes(b" " * 65537)
            with self.assertRaises(ValueError):
                self.drive([])

    def test_no_graph_or_implicit_mode(self):
        args = ["ST", digest(self.source), str(self.source)]
        option = ["--kanaele", digest(self.links), str(self.links)]
        for argv in (args + option * 2, ["KOP", *args[1:], *option], args + ["--rust-ea"],
                     args + option + ["--service"]):
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit) as exc:
                ct.main(argv)
            self.assertEqual(exc.exception.code, 2)

    def test_partial_transfer_wrong_payload_or_second_source_changed(self):
        for number in (1, 2):
            for fault in ("truncated", "wrong", "error", "interrupted"):
                calls = []

                def send(fd, size):
                    data = local(fd, size)
                    calls.append(data)
                    if len(calls) != number:
                        return data
                    if fault == "interrupted":
                        raise KeyboardInterrupt
                    if fault == "error":
                        raise ValueError("Senderfehler")
                    return data[:-1] if fault == "truncated" else data[:-1] + b"!"

                with (patch.object(channel, "_send", send),
                      self.assertRaises(KeyboardInterrupt if fault == "interrupted" else ValueError)):
                    self.drive([])
                self.assertEqual(len(calls), number)
                self.assertEqual(self.out.getvalue(), "")
                self.assertEqual(len(self.cores), 1)

        def change(fd, size):
            self.links.write_bytes(self.links.read_bytes() + b" ")
            return local(fd, size)

        with patch.object(channel, "_send", side_effect=change) as send, self.assertRaisesRegex(ValueError, "Versand"):
            self.drive([])
        self.assertEqual(send.call_count, 1)

    def test_different_received_route_with_identical_hashes(self):
        build = ea.prepare_project

        def replace(*args):
            project = build(*args)
            if len(self.cores) == 2:
                return project._replace(outgoing=project.outgoing._replace(channels=((5, 1, 6, 1),)))
            return project

        with (patch.object(channel, "_send", local), patch.object(ea, "prepare_project", replace),
              self.assertRaisesRegex(ValueError, "E/A-Paar nicht bestätigt")):
            self.drive([])
        self.assertEqual(self.out.getvalue(), "")

    def test_changed_files_or_stop_tick_during_adoption(self):
        for path in (*self.paths, None):
            self.copy()

            def change(_):
                if path is None:
                    self.cores[-1].scan({5: 1}, now_ns=0)
                else:
                    path.write_bytes(path.read_bytes() + b" ")

            with patch.object(channel, "_send", local), self.assertRaises(ValueError):
                self.drive([ACCEPT], hook=change)
            self.assertNotIn("RAM-Stand B", self.out.getvalue())

    def test_both_files_required_wrong_id_stale_approval(self):
        valid = compare(self.paths)
        with (patch.object(channel, "_send", local), patch.object(Runtime, "scan", side_effect=AssertionError),
              patch.object(Runtime, "enable_rust_scan", side_effect=AssertionError)):
            for bad in (START, "ram-start B C 20 4\n", "vergleichen B x\n", "ea-vergleichen B x\n",
                        "ea-vergleichen B 'x\n", "ea-vergleichen B x y z\n", compare(self.paths, "A")):
                with self.assertRaises(ValueError):
                    self.drive([ACCEPT, bad], backend=object())
            for bad in (valid, compare(self.paths[::-1]), compare((self.source, self.source)),
                        compare((self.links, self.links))):
                with self.assertRaisesRegex(ValueError, "RAM-Vergleich"):
                    self.drive([ACCEPT, valid, bad, "stand\n", START])
                self.assertNotIn("Speicher bereit", self.out.getvalue())
                if bad != valid:
                    self.assertIn("Start gesperrt", self.out.getvalue())

    def test_stop_cancellation_and_short_output(self):
        valid = compare(self.paths)
        with patch.object(channel, "_send", local):
            for prefix in ([], [ACCEPT], [ACCEPT, valid], [ACCEPT, valid, START]):
                result = self.drive(prefix + ["stop\n"])
                self.assertNotIn("berechnet=", result)
                self.assertEqual(self.cores[-1].stop_generation, int(START in prefix))
            for error in ("", KeyboardInterrupt()):
                with self.assertRaises(KeyboardInterrupt if error else ValueError):
                    self.drive([ACCEPT, valid, START, frame()], changes=[(1, error)])
                self.assertTrue(self.cores[-1].confirms_stop((5,), 0, inputs={5: 1}, scans=1))
                self.assertNotIn(END, self.out.getvalue())

            class Short(StringIO):
                def write(self, text):
                    return 1 if "bytegleich" in text else super().write(text)

            with self.assertRaises(OSError):
                self.drive([ACCEPT, valid, START], writer=Short())
            self.assertTrue(self.cores[-1].confirms_start((5,)))

    @unittest.skipUnless(channel._SENDER.is_file(), "Rust-Sender erforderlich")
    def test_full_size_and_symlink(self):
        self.source.write_bytes(self.source.read_bytes().ljust(65536))
        doc = json.loads(self.links.read_bytes())
        doc["project_sha256"] = digest(self.source)
        self.links.write_bytes(json.dumps(doc).encode().ljust(65536))
        result = self.drive([ACCEPT, compare(self.paths), START, frame()])
        self.assertIn("Anzahl erreicht", result)
        self.links.unlink()
        self.links.symlink_to(pair("einschaltzeit")[1])
        with self.assertRaises(ValueError):
            self.drive([])

    @unittest.skipUnless(channel._SENDER.is_file() and LIBRARY.is_file(), "Rust-Bau erforderlich")
    def test_actual_senders_independent_files_and_engines(self):
        for backend in (None, RustScan(force=True)):
            for native in (False, True):
                self.copy()
                valid = compare(pair("einschaltzeit"))

                def remove(line):
                    if line == valid:
                        for path in self.paths:
                            path.unlink()

                result = self.drive([ACCEPT, "stand\n", valid, START, frame()], hook=remove,
                                    backend=backend, rust_io=native)
                self.assertEqual("Zuordnung Rust" in result, native)
                self.assertEqual("Kern Rust" in result, backend is not None)
                self.assertEqual(re.findall(r"S6 IW=0 berechnet=(\d+)", result), ["0", "0", "0", "32768"])
                self.assertTrue(self.cores[-1].confirms_stop((5,), 0, inputs={5: 1}, scans=4))
        self.copy()
        with patch("sentinel.native.rust_mapped._load", return_value=lambda *a: 0), self.assertRaises(ScanError):
            self.drive([ACCEPT, compare(self.paths), START, frame()], rust_io=True)
        self.assertNotIn("berechnet=", self.out.getvalue())

    @unittest.skipUnless(channel._SENDER.is_file(), "Rust-Sender erforderlich")
    def test_real_console_with_quoted_paths(self):
        args = [sys.executable, "-B", "cycle_transfer.py", "ST", digest(self.source), str(self.source),
                "--kanaele", digest(self.links), str(self.links)]
        with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE) as proc:
            try:
                read = pipes.Native().read_until
                offer = read(proc, rb"uebernehmen ([a-f0-9]{16}) oder stop\n")
                proc.stdin.write(f"uebernehmen {offer}\n".encode())
                proc.stdin.flush()
                identity = read(proc, rb"ea-vergleichen ([a-f0-9]{16}) PROJEKTPFAD KANALPFAD")
                proc.stdin.write(compare(self.paths, identity).encode())
                proc.stdin.flush()
                code = read(proc, rb"ea-ram-start \S+ ([a-f0-9]{16}) TAKT_MS ANZAHL oder stop\n")
                for path in self.paths:
                    path.unlink()
                proc.stdin.write(f"ea-ram-start {identity} {code} 100 4\n{frame()}stop\n".encode())
                proc.stdin.flush()
                self.assertEqual(proc.wait(timeout=5), 0, proc.stderr.read())
                report = proc.stdout.read().decode()
                self.assertEqual(report.count("berechnet="), 2)
                self.assertIn("Bediener-STOP", report)
                self.assertTrue(report.endswith(END))
            finally:
                if proc.poll() is None:
                    proc.kill()
