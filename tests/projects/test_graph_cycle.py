"""KOP, FUP und SFC im Originalformat am gemeinsamen Speichertakt."""

from contextlib import redirect_stderr
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from benchmarks.bench_rust_scan import flow_graph
from runtime import Runtime, ScanError
from sentinel.native.rust_scan import LIBRARY, RustScan
from sentinel.projects import profile_memory as memory
import st_cycle as cli
from tests.projects.test_st_cycle import END, EXAMPLES, Feed, V1


PROJECTS = dict(KOP=EXAMPLES / "kontaktplan.json", FUP=EXAMPLES / "funktionsplan.json",
                SFC=EXAMPLES / "schrittkette.json")


def command(language, path, count):
    return f"grafik-start {language} {sha256(path.read_bytes()).hexdigest()} 20 {count}\n"


def line(value):
    return f"bild S5:{value.to_bytes(2, 'little').hex()}\n"


def sequence(language, path, words, *, count=None, end=None):
    changes = []
    for i, word in enumerate(words[1:], 1):
        changes.extend([(i * 20_000_000 - 1, line(word)), (i * 20_000_000, None)])
    if end is not None:
        changes.append(((len(words) - 1) * 20_000_000 + 1, end))
    feed = Feed(path, changes)
    feed.lines = iter([command(language, path, count or len(words)), line(words[0])])
    return feed


class GraphCycle(unittest.TestCase):
    def setUp(self):
        for name in ("dp_runner.open_bus", "dp_shadow._run", "dp_shadow.shadow_lock.check_available",
                     "runner_preview.preview", "profile_map.preview_kop", "profile_map.preview_fup",
                     "runtime._scan_stateless"):
            guard = patch(name, side_effect=AssertionError(name))
            mock = guard.start()
            self.addCleanup(guard.stop)
            self.addCleanup(mock.assert_not_called)

    def drive(self, language, words, backend=None, *, path=None, count=None, end=None):
        path = path or PROJECTS[language]
        feed = sequence(language, path, words, count=count, end=end)
        self.out = StringIO()
        self.core = cli.decode_project(path.read_bytes())
        with (patch.object(memory, "monotonic_ns", lambda: feed.now),
              patch.object(cli, "decode_project", return_value=self.core)):
            cli.session(path, feed, self.out, backend, graph=language)
        report = self.out.getvalue()
        self.assertIn(f"Speicher bereit · {language}-Projekt ", report)
        self.assertTrue(report.endswith(END))
        self.assertTrue(self.core.confirms_stop((5,), 0, inputs={5: words[-1]}, scans=len(words)))
        self.assertNotIn("observation", self.core.state())
        if language == "SFC":
            self.assertEqual(self.core.sfc_position(), (1, None))
        else:
            self.assertNotIn("ausgeführt", report)
        return list(map(int, re.findall(r"berechnet=(\d+)", report)))

    def test_all_branch_masks(self):
        for language, size, high in (("KOP", 16, (3, 5, 7)), ("FUP", 8, (3, 4, 6, 7))):
            self.assertEqual(self.drive(language, range(size)), [int(n in high) for n in range(size)])

    def test_both_steps_and_actions_and_single_transition_per_scan(self):
        self.assertEqual(self.drive("SFC", [3, 3, 4, 2, 2, 4, 1]), [0, 1, 4, 0, 2, 4, 0])
        steps = re.findall(r"ausgeführt (\d+) → nächster Schritt (\d+)", self.out.getvalue())
        self.assertEqual(steps, list(zip("1241341", "2413412")))
        self.assertEqual(self.drive("SFC", [0, 0], count=9, end="stop\n"), [0, 2])
        self.assertIn("Bediener-STOP", self.out.getvalue())
        self.assertEqual(self.drive("SFC", [1] * 256), [0] + [1] * 255)
        self.assertIn("Bild 256 · +5100.000000 ms", self.out.getvalue())

    def test_explicit_language_at_selection_and_confirmation(self):
        for language, path in PROJECTS.items():
            core = cli.decode_project(path.read_bytes())
            with self.assertRaises(ValueError):
                core.volatile_st_guard()
            for other in (None, "ST", "KOP", "FUP", "SFC"):
                if other == language:
                    continue
                with self.assertRaises(ValueError), patch.object(Runtime, "enable_rust_scan", side_effect=AssertionError):
                    cli.session(path, StringIO(), StringIO(), object(), graph=other)
            for wrong in (command("ST", path, 4), command(language, V1, 4),
                          command(language, path, 4).replace(f"grafik-start {language}", "takt-start")):
                with self.assertRaisesRegex(ValueError, "SHA-256"):
                    cli.session(path, StringIO(wrong), StringIO(), graph=language)
            with self.assertRaises(ValueError):
                cli.session(V1, StringIO(), StringIO(), graph=language)
        for option in (["--grafik", "KOP", "--grafik", "FUP"], ["--port", "/synthetic"], ["--service"]):
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit) as caught:
                cli.main([str(V1), *option])
            self.assertEqual(caught.exception.code, 2)

    def test_eof_during_wait_clears_steps_and_flow_without_report(self):
        for language in PROJECTS:
            with self.assertRaisesRegex(ValueError, "Eingabe"):
                self.drive(language, [3], count=3, end="")
            self.assertTrue(self.core.confirms_stop((5,), 0, inputs={5: 3}, scans=1))
            self.assertNotIn("berechnet=", self.out.getvalue())
            if language == "SFC":
                self.assertEqual(self.core.sfc_position(), (1, None))

    def test_wrong_sfc_position_or_action_in_held_and_returned_image(self):
        scan = Runtime.scan
        for issue in ("bool", "executed", "following", "action", "duplicate"):
            def change(core, inputs, **kwargs):
                out = scan(core, inputs, **kwargs)
                if issue == "action":
                    core._outputs[5] = out[5] = 1
                elif issue == "duplicate":
                    out = scan(core, inputs, **kwargs)
                else:
                    core._sfc_cursor = {"executed": (2, 2), "following": (3, 1), "bool": (2, True)}[issue]
                return out

            with self.subTest(issue=issue), patch.object(Runtime, "scan", change), self.assertRaises(ScanError):
                self.drive("SFC", [3, 3])
            self.assertNotIn("ausgeführt", self.out.getvalue())
            self.assertEqual(self.core.sfc_position(), (1, None))
            self.assertEqual(self.core.mode, "STOP")

    def test_step_loss_after_wait_and_reset_defects(self):
        read = Feed.readline
        reset = cli._ProjectScan.stop
        for fault in ("waiting", "bool", "wrong", "last"):
            def wait(reader, *args, **kwargs):
                result = read(reader, *args, **kwargs)
                if fault == "waiting" and result is None:
                    self.core._sfc_cursor = (3, 1)
                return result

            def stop(adapter):
                reset(adapter)
                if fault != "waiting":
                    self.core._sfc_cursor = {"bool": (True, None), "wrong": (2, None), "last": (1, 4)}[fault]

            with (patch.object(Feed, "readline", wait), patch.object(cli._ProjectScan, "stop", stop),
                  self.assertRaises(ScanError)):
                self.drive("SFC", [1, 0])
            self.assertNotIn("berechnet=", self.out.getvalue())
            self.assertEqual(self.core._scan_seq, 1 if fault == "waiting" else 2)

    @unittest.skipUnless(LIBRARY.is_file(), "Rust-Bibliothek fehlt")
    def test_native_flow_and_step_table(self):
        for language in PROJECTS:
            values = list(range(256))
            expected = self.drive(language, values)
            previous = self.out.getvalue().split("Zyklischer Speicherlauf", 1)[1]
            self.assertEqual(self.drive(language, values, RustScan(force=True)), expected)
            report = self.out.getvalue()
            self.assertEqual(report.split("Zyklischer Speicherlauf", 1)[1], previous)
            self.assertIn("Rust-SFC-Tabelle" if language == "SFC" else "Kern Rust", report)

    @unittest.skipUnless(LIBRARY.is_file(), "Rust-Bibliothek fehlt")
    def test_native_flow_failure_without_repetition_or_table_fallback(self):
        for language in ("KOP", "FUP"):
            backend = RustScan(force=True)
            execute = backend._execute_flow
            calls = []

            def fail(*args):
                calls.append(1)
                return execute(*args) if len(calls) == 1 else 1

            backend._execute_flow = fail
            with self.assertRaises(ScanError):
                self.drive(language, [3, 0, 1], backend)
            self.assertEqual(len(calls), 2)
            self.assertTrue(self.core.confirms_stop((5,), 0, inputs={5: 3}, scans=1))
            self.assertNotIn("berechnet=", self.out.getvalue())
        backend = RustScan()
        backend._execute_sfc = None
        with self.assertRaisesRegex(ValueError, "Kein Ersatzlauf"):
            self.drive("SFC", [0, 1], backend)
        self.assertNotIn("Speicher bereit", self.out.getvalue())

    def test_direct_kop_with_sixteen_inputs_and_no_mapping(self):
        graph = flow_graph("KOP", 64)
        for i, section in enumerate(graph["rungs"][0]["sections"]):
            for j, contact in enumerate(section["branches"][0]):
                contact["operand"] = f"S5.I{(i * 8 + j) % 16}"
        with TemporaryDirectory() as folder:
            p = Path(folder) / "direkt.json"
            p.write_text(json.dumps(dict(version=3, addresses=[5], symbols=[], program="", graph=graph)))
            self.assertEqual(self.drive("KOP", [0, 255, 65535, 32767], path=p), [0, 0, 1, 0])

    def test_separate_cli_process_and_no_restart(self):
        for language, path in PROJECTS.items():
            start = command(language, path, 4)
            args = [sys.executable, "-B", "st_cycle.py", str(path), "--grafik", language]
            data = (start + line(3) + "stop\n") * 2
            result = subprocess.run(args, input=data.encode(), capture_output=True, timeout=6)
            self.assertEqual(result.returncode, 0, result.stderr)
            report = result.stdout.decode()
            self.assertEqual(report.count("Speicher bereit"), 1)
            self.assertEqual(report.count("berechnet="), 1)
            self.assertTrue(report.endswith(END))
