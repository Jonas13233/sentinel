"""Gemischte eigene und Standard-FBs mit einer kontrollierten Scanzeit."""

from pathlib import Path
import unittest
from unittest.mock import patch

from benchmarks.bench_rust_scan import pou_block_program
from sentinel.projects.project_store import decode_project
from runtime import Runtime, ScanError
from sentinel.native.rust_scan import LIBRARY, RustScan
from tests.native.test_rust_blocks import MS, SOURCE, U64
from tests.languages.test_st_pou import DEFINITIONS, FREIGABE, passthrough


EXAMPLE = (Path(__file__).resolve().parents[2] / "examples") / "zeitfreigabe.json"
EDGE = (FREIGABE + "VAR Edge : R_TRIG; END_VAR\n"
        "Edge(CLK := Freigabe(Start := TRUE, Sperre := FALSE)); S5.Q0 := Edge.Q;")
SAVED = DEFINITIONS + """
VAR RETAIN Saved : BOOL; END_VAR
VAR A : MerkerFB; T1 : TON; END_VAR
A(Setzen := S5.I0, Loeschen := S5.I1);
T1(IN := A.Aktiv, PT := T#1ms);
Saved := (Saved OR A.Aktiv) AND NOT S5.I1;
S5.Q0 := Saved; S5.Q1 := T1.Q;
"""


@unittest.skipUnless(LIBRARY.is_file(), "Optionalen Rust-Kern zuerst lokal bauen.")
class TimedPouTests(unittest.TestCase):
    def pair(self, source, *, force=False):
        a, b = Runtime([5]), Runtime([5])
        for core in (a, b):
            core.set_program(source)
            self.assertTrue(core.uses_locals)
            with self.assertRaises(ValueError):
                core.stateless_assignments()
        self.assertTrue(b.enable_rust_scan(RustScan(force=force)))
        for core in (a, b):
            core.set_mode("RUN")
        return a, b

    def compare(self, a, b, now, word):
        expected = a.scan({5: word}, now_ns=now)
        if now <= U64:
            with patch("runtime._scan_locals", side_effect=AssertionError("unerwarteter Rückfall")):
                actual = b.scan({5: word}, now_ns=now)
        else:
            actual = b.scan({5: word}, now_ns=now)
        self.assertEqual(expected, actual)
        self.assertEqual(a.station_words(), b.station_words())
        self.assertEqual(list(a._locals), list(b._locals))
        self.assertEqual(a._locals, b._locals)
        self.assertEqual(a.state()["locals"], b.state()["locals"])
        self.assertEqual(a.retained_values(), b.retained_values())
        return actual[5]

    def test_example_with_exact_timer_boundary_and_stop(self):
        raw = EXAMPLE.read_bytes()
        a, b = decode_project(raw), decode_project(raw)
        self.assertTrue(b.enable_rust_scan(RustScan()))
        for core in (a, b):
            core.set_mode("RUN")
        for now, word, output in [(0, 0, 0), (10*MS, 1, 1), (20*MS, 0, 1), (30*MS-1, 0, 1),
                                  (30*MS, 0, 7), (40*MS, 0, 3), (50*MS, 2, 0)]:
            self.assertEqual(self.compare(a, b, now, word), output)
        for core in (a, b):
            core.set_mode("STOP")
            self.assertEqual(core.station_words(), ((5, 2, 0),))
            self.assertEqual(core.state()["locals"]["ZEIT.ET"], 0)

    def test_empty_instances_before_and_after_timer(self):
        a, b = self.pair("FUNCTION_BLOCK Leer END_FUNCTION_BLOCK "
                         "VAR Vor : Leer; T1 : TON; E : Leer; END_VAR "
                         "T1(IN := TRUE, PT := T#1ms); E(); Vor(); S5.Q0 := T1.Q;", force=True)
        for now in (0, MS):
            self.assertEqual(self.compare(a, b, now, 0), int(now == MS))
            self.assertEqual(b._locals["E"], ())

    def test_function_results_in_both_pins_live_until_call(self):
        source = DEFINITIONS + passthrough("Weiter") + """
VAR Count : CTU; A : MerkerFB; END_VAR
S5.Q1 := Count.Q;
Count(R := Weiter(Flag := S5.I1), PV := 1,
      CU := Freigabe(Start := Weiter(Flag := S5.I0), Sperre := S5.I2));
A(Setzen := Count.Q, Loeschen := NOT Count.Q);
S5.Q0 := A.Aktiv;
"""
        a, b = self.pair(source)
        for i, (word, q) in enumerate([(1, 1), (0, 3), (3, 2), (0, 0), (5, 0), (0, 0), (1, 1)]):
            self.assertEqual(self.compare(a, b, i, word), q)
            self.assertEqual(b.state()["locals"]["COUNT.CV"], q & 1)

    def test_all_standard_types_private_state_and_previous_q(self):
        source = DEFINITIONS + SOURCE.replace("Fall :", "A : MerkerFB; Fall :").replace(
            "Data.Old := CountDown.Q;", "A(Setzen := CountDown.Q, Loeschen := S5.I3); Data.Old := A.Aktiv;")
        a, b = self.pair(source)
        for i in range(512):
            if i == 256:
                for core in (a, b):
                    core.set_mode("STOP")
                    core.set_mode("RUN")
            self.compare(a, b, i * 999999, (i * 331) & 65535)
            if not i:
                self.assertTrue(b.state()["locals"]["A.AKTIV"])

    def test_restart_retain_and_switch_after_last_u64(self):
        a, b = self.pair(SAVED)
        self.assertEqual(self.compare(a, b, 0, 1), 1)
        for core in (a, b):
            core.set_mode("STOP")
            self.assertEqual(core.retained_values(), {"SAVED": True})
            self.assertFalse(core.state()["locals"]["A.AKTIV"])
            core.set_mode("RUN")
        self.assertEqual(self.compare(a, b, U64-MS-1, 0), 1)
        self.assertEqual(self.compare(a, b, U64-MS, 1), 1)
        self.assertEqual(self.compare(a, b, U64, 0), 3)
        self.assertEqual(self.compare(a, b, U64+1, 0), 3)
        self.assertEqual(self.compare(a, b, U64+2, 2), 0)
        for core in (a, b):
            with self.assertRaises(ScanError):
                core.scan({5: 1}, now_ns=U64)
            self.assertEqual(core.mode, "STOP")

    def test_error_or_stop_during_ffi_discards_both_images_and_never_replays(self):
        for fault in ("return", "stop", "restart"):
            core = Runtime([5])
            core.set_program(SAVED)
            backend = RustScan(force=True)
            execute = backend._execute_pou_blocks
            calls = []

            def intercept(*args):
                rc = execute(*args)
                calls.append((rc, args[3][0]))
                if len(calls) == 2:
                    if fault == "return":
                        return 2
                    core.set_mode("STOP")
                    if fault == "restart":
                        core.set_mode("RUN")
                return rc

            backend._execute_pou_blocks = intercept
            self.assertTrue(core.enable_rust_scan(backend))
            core.set_mode("RUN")
            self.assertEqual(core.scan({5: 1}, now_ns=0), {5: 1})
            with self.assertRaises(ScanError):
                core.scan({5: 2}, now_ns=MS)
            self.assertEqual(calls, [(0, 1), (0, 0)])
            self.assertEqual(core.mode, "STOP")
            self.assertEqual(core.station_words(), ((5, 1, 0),))
            self.assertEqual(core.retained_values(), {"SAVED": True})
            self.assertFalse(core.state()["locals"]["A.AKTIV"])

    def test_workspace_limit_and_previous_library(self):
        wide = DEFINITIONS.replace("VAR Gemerkt", "VAR " + " ".join(f"M{i}: BOOL;" for i in range(12))
                                   + " Gemerkt")
        for count, native in ((12, True), (13, False)):
            # 63 private Frames à 16, eine Q-Zelle, drei Funktionszellen.
            source = (wide + "VAR Edge:R_TRIG;\n" + "".join(f"A{i}:MerkerFB;\n" for i in range(63))
                      + "".join(f"L{i}: BOOL;\n" for i in range(count))
                      + "END_VAR\n" + "".join(f"A{i}(Setzen := S5.I0, Loeschen := FALSE);\n" for i in range(63))
                      + "Edge(CLK := A62.Aktiv); S5.Q0 := Edge.Q;")
            core = Runtime([5])
            core.set_program(source)
            self.assertEqual(core.enable_rust_scan(RustScan(force=True)), native)
            core.set_mode("RUN")
            self.assertEqual(core.scan({5: 1}, now_ns=0), {5: 1})
            self.assertEqual(core.scan({5: 1}, now_ns=1), {5: 0})
        old = RustScan(force=True)
        old._execute_pou_blocks = None
        core = Runtime([5])
        core.set_program(EDGE)
        self.assertFalse(core.enable_rust_scan(old))
        self.assertFalse(core.enable_rust_scan(object()))
        self.assertFalse(core.enable_rust_scan(RustScan()))
        self.assertTrue(core.enable_rust_scan(RustScan(force=True)))
        self.assertFalse(core.enable_rust_scan(object()))
        self.assertIsNone(core._native_scan)
        self.assertTrue(core.enable_rust_scan(RustScan(force=True)))
        self.assertFalse(core.enable_rust_scan(old))
        self.assertIsNone(core._native_scan)
        core.set_mode("RUN")
        self.assertEqual(core.scan({5: 0}, now_ns=0), {5: 1})

    def test_rebind_interrupted_and_project_replacement(self):
        core = Runtime([5])
        core.set_program(SAVED)
        backend = RustScan()
        bind = backend.compile_pou_blocks

        def interrupted(*args):
            result = bind(*args)
            core.set_mode("STOP")
            return result

        with patch.object(backend, "compile_pou_blocks", interrupted), self.assertRaises(ValueError):
            core.enable_rust_scan(backend)
        self.assertIsNone(core._native_scan)
        self.assertTrue(core.enable_rust_scan(backend))
        core.restore_retained({"SAVED": True})
        core.set_mode("RUN")
        self.assertEqual(core.scan({5: 0}, now_ns=0), {5: 1})
        core.set_mode("STOP")
        core.set_program("S5.Q15 := S5.I0;")
        self.assertIsNone(core._native_scan)
        core.set_mode("RUN")
        self.assertEqual(core.scan({5: 1}, now_ns=0), {5: 32768})

    def test_benchmark_selection_and_full_instance_range(self):
        for edge in (False, True):
            for count in (1, 2, 64 if edge else 21):
                addresses, source = pou_block_program(count, edge=edge)
                a, b = Runtime(addresses), Runtime(addresses)
                for core in (a, b):
                    core.set_program(source)
                self.assertEqual(b.enable_rust_scan(RustScan()), not (edge and count == 1))
                self.assertTrue(b.enable_rust_scan(RustScan(force=True)))
                for core in (a, b):
                    core.set_mode("RUN")
                for i in range(32):
                    values = {s: 331 * i + s for s in addresses}
                    self.assertEqual(a.scan(values, now_ns=i*MS), b.scan(values, now_ns=i*MS))
                    self.assertEqual(a._locals, b._locals)
