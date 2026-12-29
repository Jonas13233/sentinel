"""Abgleich der vollständigen privaten BOOL-Frames mit der Python-Referenz."""

from pathlib import Path
import unittest
from unittest.mock import patch

from sentinel.projects.project_store import decode_project
from runtime import Runtime, ScanError
from sentinel.native.rust_scan import LIBRARY, RustScan
from tests.languages.test_st_pou import DEFINITIONS, FREIGABE, passthrough


@unittest.skipUnless(LIBRARY.is_file(), "Optionalen Rust-Kern zuerst lokal bauen.")
class NativePouTests(unittest.TestCase):
    def compare(self, program, *, force=False, count=128):
        reference, rust = Runtime([5]), Runtime([5])
        for core in (reference, rust):
            core.set_program(program)
        self.assertTrue(rust.enable_rust_scan(RustScan(force=force)))
        self.assertTrue(rust.uses_locals)
        with self.assertRaises(ValueError):
            rust.stateless_assignments()
        for core in (reference, rust):
            core.set_mode("RUN")
        for i in range(count):
            if i == count // 2:
                for core in (reference, rust):
                    core.set_mode("STOP")
                    core.set_mode("RUN")
            image = {5: (i * 331) & 65535}
            expected = reference.scan(image)
            with patch("runtime._scan_locals", side_effect=AssertionError):
                self.assertEqual(rust.scan(image), expected)
            self.assertEqual(reference._locals, rust._locals)
            self.assertEqual(list(reference._locals), list(rust._locals))
            self.assertEqual(reference.state()["locals"], rust.state()["locals"])
            self.assertEqual(reference.retained_values(), rust.retained_values())
        for core in (reference, rust):
            with self.assertRaises(ScanError):
                core.scan({5: -1})
            self.assertEqual(core.mode, "STOP")
        self.assertEqual(reference._locals, rust._locals)

    def test_function_siblings_arguments_fresh_initial_values_and_result(self):
        source = FREIGABE + """
FUNCTION Flip : BOOL
VAR_INPUT Flag : BOOL; END_VAR
VAR Scratch : BOOL := TRUE; END_VAR
Flip := Flip XOR Scratch;
Scratch := NOT Scratch;
Flip := Flip AND Flag;
END_FUNCTION
FUNCTION Branch : BOOL
VAR_INPUT Test : BOOL; END_VAR
Branch := Freigabe(Sperre := Flip(Flag := NOT Test), Start := Flip(Flag := Test));
END_FUNCTION
S5.Q0 := Branch(Test := S5.I0) XOR Branch(Test := S5.I1);
S5.Q1 := NOT Flip(Flag := Flip(Flag := S5.I0));
S5.Q15 := Freigabe(Sperre := S5.I2, Start := Branch(Test := S5.I1));
"""
        self.compare(source)

    def test_feedback_before_and_after_calls_private_frames_and_retain(self):
        source = DEFINITIONS + """
VAR A : MerkerFB; Temp : BOOL; B : MerkerFB; END_VAR
VAR RETAIN DB : STRUCT Letzter : BOOL; END_STRUCT; END_VAR
Temp := A.Aktiv;
S5.Q3 := B.Aktiv;
A(Setzen := S5.I0 OR B.Aktiv, Loeschen := A.Aktiv AND S5.I1);
B(Loeschen := S5.I3, Setzen := Freigabe(Start := A.Aktiv, Sperre := S5.I2));
S5.Q0 := A.Aktiv;
S5.Q1 := B.Aktiv;
S5.Q2 := DB.Letzter;
DB.Letzter := Temp XOR B.Aktiv;
"""
        self.compare(source)

    def test_library_and_project_examples(self):
        for name in ("bausteine", "bibliothek-direkt", "bibliothek-symbolisch"):
            raw = (Path(__file__).resolve().parents[2] / "examples" / (name + ".json")).read_bytes()
            a, b = decode_project(raw), decode_project(raw)
            self.assertTrue(b.enable_rust_scan(RustScan(force=True)))
            a.set_mode("RUN")
            b.set_mode("RUN")
            for word in range(32):
                inputs = dict.fromkeys(a.addresses, word)
                self.assertEqual(a.scan(inputs), b.scan(inputs))
                self.assertEqual(a._locals, b._locals)

    def test_depth_and_per_scan_cost_limits(self):
        source = passthrough("K0") + "".join(
            passthrough(f"K{i}", f"NOT K{i-1}(Flag := Flag)") for i in range(1, 8))
        self.compare(source + "S5.Q0 := K7(Flag := S5.I0);", force=True)
        body = ("FUNCTION FixedWork : BOOL\nVAR_INPUT Flag : BOOL; END_VAR\n"
                + "FixedWork := Flag;\n" * 59 + "FixedWork := NOT Flag;\nEND_FUNCTION\n")
        self.compare(body + "S5.Q0 := FixedWork(Flag := S5.I0);\n" * 512, count=4)

    def test_large_frame_chooses_reference(self):
        large = DEFINITIONS.replace("VAR Gemerkt", "VAR " + " ".join(f"M{i}: BOOL;" for i in range(13))
                                    + " Gemerkt")
        source = (large + "VAR\n" + "".join(f"A{i}: MerkerFB;\n" for i in range(64))
                  + "END_VAR\n" + "".join(f"A{i}(Setzen := TRUE, Loeschen := FALSE);\n" for i in range(64))
                  + "S5.Q0 := A63.Aktiv;")
        core = Runtime([5])
        core.set_program(source)
        self.assertFalse(core.enable_rust_scan(RustScan(force=True)))
        core.set_mode("RUN")
        self.assertEqual(core.scan({5: 0}), {5: 1})

    def test_mixed_analog_flag_and_function_as_edge_pin(self):
        source = (FREIGABE + "VAR Edge : R_TRIG; Sensor : STD.SCALE_U16; END_VAR\n"
                  "Sensor(IN := S5.IW, RAW_MIN := 0, RAW_MAX := 10, OUT_MIN := 0, OUT_MAX := 10);"
                  "Edge(CLK := Freigabe(Start := Sensor.VALID, Sperre := FALSE)); S5.Q0 := Edge.Q;")
        self.compare(source, force=True)

    def test_combined_workspace_at_limit_and_one_over(self):
        # 63 FBs mit je 16 Zellen, dazu Hauptmerker und drei temporäre Funktionszellen.
        wide = DEFINITIONS.replace("VAR Gemerkt", "VAR " + " ".join(f"M{i}: BOOL;" for i in range(12))
                                   + " Gemerkt")
        for count, native in ((13, True), (14, False)):
            source = (wide + "VAR\n" + "".join(f"A{i}: MerkerFB;\n" for i in range(63))
                      + "".join(f"L{i}: BOOL;\n" for i in range(count))
                      + "END_VAR\n" + "".join(f"A{i}(Setzen := S5.I0, Loeschen := FALSE);\n" for i in range(63))
                      + "S5.Q0 := A62.Aktiv;")
            core = Runtime([5])
            core.set_program(source)
            self.assertEqual(core.enable_rust_scan(RustScan(force=True)), native)
            core.set_mode("RUN")
            self.assertEqual(core.scan({5: 1}), {5: 1})
            self.assertEqual(core.scan({5: 0}), {5: 1})

    def test_ffi_failure_after_computing_instance_and_retain(self):
        core = Runtime([5])
        core.set_program(DEFINITIONS + """
VAR RETAIN Saved : BOOL; END_VAR
VAR A : MerkerFB; END_VAR
A(Setzen := S5.I0, Loeschen := S5.I1);
Saved := A.Aktiv;
S5.Q0 := Saved;
""")
        backend = RustScan(force=True)
        execute = backend._execute_pou
        results = []

        def late_failure(*args):
            rc = execute(*args)
            results.append((rc, args[3][0], args[5][0]))
            return 2 if len(results) == 2 else rc

        backend._execute_pou = late_failure
        self.assertTrue(core.enable_rust_scan(backend))
        core.set_mode("RUN")
        self.assertEqual(core.scan({5: 1}), {5: 1})
        with self.assertRaises(ScanError):
            core.scan({5: 2})
        self.assertEqual(results, [(0, 1, 1), (0, 0, 0)])
        self.assertEqual(core.mode, "STOP")
        self.assertEqual(core.retained_values(), {"SAVED": True})
        self.assertFalse(core.state()["locals"]["A.AKTIV"])
        self.assertEqual(core.station_words(), ((5, 1, 0),))
