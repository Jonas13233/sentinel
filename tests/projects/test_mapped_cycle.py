"""Gemischte Stationsabbilder gegen das unveränderte V2-ST-Programm."""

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

from dp_profile import Plan
import mapped_cycle as ea
from runtime import Runtime, ScanError
from sentinel.native.rust_scan import LIBRARY, RustScan
from sentinel.projects import profile_memory as memory
from tests.projects.test_st_cycle import END, EXAMPLES, Feed


def pair(name="zeitzaehler"):
    return EXAMPLES / f"{name}.json", EXAMPLES / f"{name}.kanaele.json"


def frame(pulse=0, reset=0, high=1):
    return f"bild S5:0{pulse}00 S6:00{reset * 128:02x} S7:000000{high * 128:02x}\n"


def command(files, period, count):
    hashes = " ".join(sha256(path.read_bytes()).hexdigest() for path in files)
    return f"ea-start {hashes} {period} {count}\n"


def encode(doc):
    return json.dumps(doc, ensure_ascii=False).encode()


class MappedCycle(unittest.TestCase):
    def setUp(self):
        for name in ("dp_runner.open_bus", "dp_shadow._run", "sentinel.profibus.live_wire.Wire.__enter__",
                     "profile_map._translate", "runner_preview._translate", "dp_profile.ProfileScan.__init__"):
            guard = patch(name, side_effect=AssertionError(name))
            mock = guard.start()
            self.addCleanup(guard.stop)
            self.addCleanup(mock.assert_not_called)
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.files = Path(tmp.name) / "st.json", Path(tmp.name) / "map.json"

    def write(self, project, mapping):
        self.files[0].write_bytes(encode(project))
        mapping["project_sha256"] = sha256(self.files[0].read_bytes()).hexdigest()
        self.files[1].write_bytes(encode(mapping))
        return self.files

    def drive(self, files=None, *, first=None, period=250, count=6, changes=(), backend=None,
              approval=None, before=None):
        files = files or pair()
        feed = Feed(files[0], changes)
        feed.lines = iter([approval or command(files, period, count), frame() if first is None else first])
        read = feed.readline

        def receive(*args, **kwargs):
            result = read(*args, **kwargs)
            if before and result and result.startswith("bild "):
                before()
            return result

        feed.readline = receive
        self.out = StringIO()
        self.core = ea.decode_project(files[0].read_bytes())
        with (patch.object(memory, "monotonic_ns", lambda: feed.now),
              patch.object(ea, "decode_project", return_value=self.core)):
            ea.session(*files, feed, self.out, backend)
        report = self.out.getvalue()
        self.assertTrue(report.endswith(END))
        self.assertEqual(self.core.mode, "STOP")
        self.assertIs(self.core._locals, self.core._local_initial)
        self.assertEqual(self.core.stop_generation, 1)
        self.assertNotIn("observation", self.core.state())
        return list(map(int, re.findall(r"berechnet=(\d+)", report)))

    def test_ton_and_ctu_edges_and_reset(self):
        changes = []
        for i in range(1, 7):
            stamp = i * 250_000_000
            changes += [(stamp - 1, frame(int(i % 2 == 0), int(i == 6))), (stamp, None)]
        actual = self.drive(first=frame(1), count=7, changes=changes)
        self.assertEqual(actual, [0, 0] * 4 + [8, 32768] * 2 + [0, 32768])
        self.assertIn("S7.I31 → Start (S5.I0)", self.out.getvalue())
        self.assertEqual(self.out.getvalue().count("S7 IW=2147483648 keine Ausgänge"), 7)
        self.assertTrue(self.core.confirms_stop((5,), 0, inputs={5: 7}, scans=7))
        self.assertEqual(self.drive(first=frame(1)), [0, 0] * 4 + [0, 32768] * 2)

    def test_timer_boundary_and_stop_with_no_picture(self):
        files = pair("einschaltzeit")
        self.assertEqual(self.drive(files, period=19, count=4), [0] * 8)
        self.assertEqual(self.drive(files, period=20, count=4), [0] * 7 + [32768])
        self.assertEqual(self.drive(files, first="stop\n"), [])
        self.assertEqual(self.drive(files, changes=[(1, "stop\n")]), [0, 0])

    def test_pou_pin_local_function_and_cross_station(self):
        project, mapping = (json.loads(p.read_bytes()) for p in pair("einschaltzeit"))
        project["addresses"] = [5, 9]
        project["symbols"][1]["address"] = 9
        project["program"] = """FUNCTION Pruefen : BOOL
VAR_INPUT Aktiv : BOOL; END_VAR
Pruefen := Aktiv;
END_FUNCTION
FUNCTION_BLOCK Halten
VAR_INPUT Eingang : BOOL; END_VAR
VAR_OUTPUT Aktiv : BOOL; END_VAR
Aktiv := Eingang OR Aktiv;
END_FUNCTION_BLOCK
VAR Merker : Halten; END_VAR
Merker(Eingang := Pruefen(Aktiv := Start));
Lampe := Merker.Aktiv;
"""
        files = self.write(project, mapping)
        self.assertEqual(self.drive(files, changes=[(1, frame(high=0))]), [0, 32768] * 6)
        self.assertTrue(self.core.confirms_stop((5, 9), 0, inputs={5: 0, 9: 0}, scans=6))
        mapping["links"].pop(0)
        with self.assertRaisesRegex(ValueError, "Start"):
            self.drive(self.write(project, mapping))

    def test_invalid_assignments_before_binding(self):
        with patch.object(Runtime, "enable_rust_scan", side_effect=AssertionError):
            for change in (dict(bit=32), dict(bit=True), dict(address=6), dict(symbol="start"), dict(port="Q")):
                project, mapping = (json.loads(p.read_bytes()) for p in pair())
                mapping["links"][0].update(change)
                with self.subTest(change=change), self.assertRaises(ValueError):
                    self.drive(self.write(project, mapping), backend=object())
            for change in (dict(address=7), dict(bit=16), dict(port="I")):
                project, mapping = (json.loads(p.read_bytes()) for p in pair())
                mapping["links"][-1].update(change)
                with self.assertRaises(ValueError):
                    self.drive(self.write(project, mapping), backend=object())
            for issue in ("unused", "missing", "duplicate", "double", "word", "retain", "raw", "no-output"):
                project, mapping = (json.loads(p.read_bytes()) for p in pair())
                if issue == "missing":
                    mapping["links"].pop(1)
                elif issue == "duplicate":
                    mapping["links"][1].update(address=6, bit=15)
                elif issue == "word":
                    project["program"] = json.loads((EXAMPLES / "analogwert.json").read_bytes())["program"]
                    project["addresses"] = [5, 6, 9]
                elif issue == "retain":
                    project["program"] = "VAR RETAIN M : BOOL; END_VAR\n" + project["program"]
                elif issue == "raw":
                    project["program"] += "S5.Q5 := S5.I5;\n"
                elif issue == "double":
                    project["program"] += "S5.Q0 := Start;\n"
                elif issue == "no-output":
                    project["program"] = "VAR X : BOOL; END_VAR X := Start;"
                else:
                    project["program"] = "ZeitFertig := Start;"
                with self.subTest(issue=issue), self.assertRaises(ValueError):
                    self.drive(self.write(project, mapping), backend=object())

    def test_exact_hashes_and_reread(self):
        with self.assertRaises(ValueError):
            self.drive(approval=command(pair("einschaltzeit"), 20, 4))
        for index in (0, 1):
            for original, copy in zip(pair(), self.files):
                copy.write_bytes(original.read_bytes())
            file = self.files[index]
            with self.assertRaisesRegex(ValueError, "geändert"):
                self.drive(self.files, before=lambda: file.write_bytes(file.read_bytes() + b" "))
            self.assertTrue(self.core.confirms_stop((5,), 0, scans=0))
        with self.assertRaisesRegex(ValueError, "gehört nicht"):
            self.drive((pair("einschaltzeit")[0], pair()[1]))

    def test_bad_width_partial_duplicate_and_extra_station(self):
        for wrong in ("", "bild S5:0000 S6:0000 S7:0000\n", "bild S5:00000000 S6:0000 S7:00000000\n",
                      "bild S5:0000\n", frame().strip() + " S5:0100\n", frame().strip() + " S8:0000\n"):
            with self.assertRaises(ValueError):
                self.drive(first=wrong)
            self.assertTrue(self.core.confirms_stop((5,), 0, scans=0))
            self.assertNotIn("berechnet=", self.out.getvalue())

    def test_wrong_decoder_and_unmapped_committed_q(self):
        decode, scan = Plan.words, Runtime.scan

        def low(plan, replies):
            return {**decode(plan, replies), 7: 0}

        def extra(core, *args, **kwargs):
            result = scan(core, *args, **kwargs)
            result[5] = core._outputs[5] = result[5] | 8
            return result

        for cls, attr, change in ((Plan, "words", low), (Runtime, "scan", extra)):
            with patch.object(cls, attr, change), self.assertRaises(ScanError):
                self.drive()
            self.assertEqual(self.core.mode, "STOP")
            self.assertNotIn("berechnet=", self.out.getvalue())

    def test_adapter_swap_stops_original_not_replacement(self):
        prepare = ea._MappedScan.prepare
        read = Feed.readline
        fresh = ea.decode_project(pair()[0].read_bytes())
        replacement = ea.bind_scan(fresh, fresh.volatile_st_guard(include_engine=False), "ST", "new", None)

        def capture(adapter):
            self.adapter = adapter
            return prepare(adapter)

        def replace(reader, *args, **kwargs):
            result = read(reader, *args, **kwargs)
            if result is None:
                self.adapter.original = replacement
            return result

        with (patch.object(Feed, "readline", replace), patch.object(ea._MappedScan, "prepare", capture),
              self.assertRaisesRegex(ScanError, "ersetzt")):
            self.drive()
        self.assertTrue(self.core.confirms_stop((5,), 0, inputs={5: 1}, scans=1))
        self.assertTrue(fresh.confirms_start((5,)))
        self.assertNotIn(END, self.out.getvalue())

    def test_bad_projection_and_stale_stop(self):
        project, stop = ea._Route.project, ea._MappedScan.stop

        def change(route, words):
            result = project(route, words)
            if route.addresses == (5, 6):
                result[6] ^= 32768
            return result

        def broken(adapter):
            stop(adapter)
            adapter.outputs[6] = 8

        for cls, attr, fault in ((ea._Route, "project", change), (ea._MappedScan, "stop", broken)):
            with patch.object(cls, attr, fault), self.assertRaises(ScanError):
                self.drive()
            self.assertNotIn(END, self.out.getvalue())

    @unittest.skipUnless(LIBRARY.is_file(), "Optionalen Rust-Kern zuerst bauen.")
    def test_python_native_timers_and_no_retry(self):
        for name in ("zeitzaehler", "einschaltzeit", "impulszeit", "ausschaltzeit"):
            files = pair(name)
            expected = self.drive(files, period=20, changes=[(1, frame(high=0))])
            actual = self.drive(files, period=20, changes=[(1, frame(high=0))], backend=RustScan(force=True))
            self.assertEqual(actual, expected)
            self.assertIn("Kern Rust", self.out.getvalue())
        backend = RustScan(force=True)
        with patch.object(backend, "_execute_blocks", return_value=2) as run, self.assertRaises(ScanError):
            self.drive(backend=backend)
        self.assertEqual(run.call_count, 1)
        self.assertEqual(self.core.mode, "STOP")
        self.assertNotIn("berechnet=", self.out.getvalue())

    def test_cli_separate_process(self):
        files = pair("einschaltzeit")
        result = subprocess.run([sys.executable, "-B", "mapped_cycle.py", *map(str, files)],
                                input=(command(files, 100, 4) + frame() + "stop\n").encode(),
                                capture_output=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.decode().count("berechnet="), 2)
        self.assertTrue(result.stdout.decode().endswith(END))
