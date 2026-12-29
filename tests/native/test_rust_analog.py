"""U16-Vollscanvergleich ohne Dienst oder Gerät."""

from pathlib import Path
import random
import unittest
from unittest.mock import patch

from benchmarks.bench_rust_scan import analog_program, mixed_program, pou_analog_program
from sentinel.projects.project_store import decode_project
from runtime import Runtime, ScanError
from sentinel.native.rust_analog import AnalogImage
from sentinel.native.rust_scan import LIBRARY, RustScan
from tests.languages.test_pid import ADDRESSES, DECL, FLAGS, MS, SCALE, SOURCE, WORD, call, inputs
from tests.native.test_rust_blocks import SOURCE as STANDARD
from tests.languages.test_st_pou import DEFINITIONS, FREIGABE


U64 = (1 << 64) - 1
SAVED = "VAR RETAIN Saved : BOOL; END_VAR\n"


@unittest.skipUnless(LIBRARY.is_file(), "Optionalen Rust-Kern zuerst lokal bauen.")
class NativeAnalogTests(unittest.TestCase):
    def pair(self, source=SOURCE, addresses=ADDRESSES, *, auto=False):
        a, b = Runtime(addresses), Runtime(addresses)
        for core in (a, b):
            core.set_program(source)
        self.assertTrue(b.enable_rust_scan(RustScan(force=not auto)))
        self.assertTrue(b.uses_locals)
        with self.assertRaises(ValueError):
            b.stateless_assignments()
        for core in (a, b):
            core.set_mode("RUN")
        return a, b

    def compare(self, a, b, now, image):
        expected = a.scan(image, now_ns=now)
        actual = b.scan(image, now_ns=now)
        self.assertEqual(expected, actual)
        self.assertEqual(isinstance(b._locals, AnalogImage), now <= U64)
        self.assertEqual(a._locals, b._locals)
        self.assertEqual(a.retained_values(), b.retained_values())
        self.assertEqual(list(a.state()["locals"].items()), list(b.state()["locals"].items()))
        return actual

    def test_pou_example_alarm_acknowledgement_and_pid_restart(self):
        raw = (Path(__file__).resolve().parents[2] / "examples").joinpath("reglermeldung.json").read_bytes()
        a, b = decode_project(raw), decode_project(raw)
        self.assertTrue(b.enable_rust_scan(RustScan()))
        for core in (a, b):
            core.set_mode("RUN")
            with self.assertRaises(ValueError):
                core.stateless_assignments()
        steps = [(1000, 0, 0, 0), (1000, 1, 4000, 1), (2000, 1, 3050, 1),
                 (12000, 1, 0, 6), (1000, 3, 0, 2), (1000, 2, 0, 0), (1000, 1, 4000, 1)]
        for i, (value, command, out, flags) in enumerate(steps):
            result = self.compare(a, b, i*100*MS, inputs(value, command))
            self.assertEqual((result[6], result[9]), (out, flags))
        for core in (a, b):
            core.set_mode("STOP")
            self.assertFalse(any(core.state()["locals"].values()))
            core.set_mode("RUN")
        self.assertEqual(self.compare(a, b, 0, inputs(1000, 1))[6], 0)

    def test_pou_counter_before_and_after_functions_in_both_pins(self):
        source = (DEFINITIONS + SAVED + "VAR C : CTD; A : MerkerFB; Messung : STD.SCALE_U16; END_VAR\n"
                  + SCALE + """
S9.Q0 := C.Q;
C(LD := Freigabe(Start := C.Q, Sperre := S9.I1), PV := 2,
  CD := Freigabe(Start := Messung.VALID, Sperre := S9.I0));
A(Setzen := NOT C.Q, Loeschen := C.Q);
Saved := Saved OR A.Aktiv;
S9.Q1 := A.Aktiv;
S6.QW := Messung.VALUE;
""")
        a, b = self.pair(source, auto=True)
        for i, (word, expected, cv) in enumerate([(1, 3, 2), (0, 2, 1), (1, 2, 1), (0, 0, 0), (2, 1, 0)]):
            self.assertEqual(self.compare(a, b, i, inputs(123, word))[9], expected)
            self.assertEqual(b.state()["locals"]["C.CV"], cv)
        for core in (a, b):
            core.set_mode("STOP")
            self.assertTrue(core.retained_values()["SAVED"])
            self.assertTrue(core.state()["locals"]["C.Q"])
            self.assertFalse(core.state()["locals"]["A.AKTIV"])
            core.set_mode("RUN")
        self.assertEqual(self.compare(a, b, 0, inputs(10001, 0))[9], 3)

    def test_pou_pid_fault_limit_u64_and_declaration_order(self):
        source = (DEFINITIONS + SAVED + DECL.replace("Messung :", "A : MerkerFB; Messung :")
                  + SCALE + call().replace("EN := S9.I0", "EN := Freigabe(Start := S9.I0, Sperre := S9.I1)")
                  .replace("MAX := 10000", "MAX := 1000") + WORD + FLAGS + """
A(Setzen := Regler.LIMIT, Loeschen := Regler.FAULT);
Saved := Freigabe(Start := A.Aktiv, Sperre := NOT Regler.VALID);
""")
        a, b = self.pair(source, auto=True)
        for stamp, value, en in [(0, 1000, 0), (1, 1000, 1), (300*MS + 1, 1000, 1),
                                 (600*MS + 2, 1000, 1), (U64 - 2, 10, 0), (U64, 10, 1),
                                 (U64+1, 500, 1), (U64+2, 10001, 1)]:
            self.compare(a, b, stamp, inputs(value, en))
            self.assertEqual(b.retained_values()["SAVED"], stamp in (1, 300*MS + 1, U64, U64+1))
        self.assertTrue(b.state()["locals"]["REGLER.FAULT"])

    def test_pou_workspace_boundary_empty_instance_and_legacy_backend(self):
        fields = "".join(f"Z{i}:BOOL;" for i in range(255))
        prefix = ("FUNCTION_BLOCK Leer END_FUNCTION_BLOCK\nFUNCTION_BLOCK Breit "
                  "VAR_OUTPUT Aktiv:BOOL:=TRUE; END_VAR VAR " + fields +
                  " END_VAR Aktiv:=NOT Aktiv; END_FUNCTION_BLOCK\n")
        for extra in ("", "X:BOOL;"):
            source = (prefix + "VAR A:Breit; B:Breit; C:Breit; D:Breit; L:Leer; " + extra +
                      "Messung:STD.SCALE_U16; END_VAR\n" + SCALE +
                      "A(); B(); C(); D(); L(); S9.Q0:=D.Aktiv AND Messung.VALID;")
            core = Runtime(ADDRESSES)
            core.set_program(source)
            self.assertEqual(core.enable_rust_scan(RustScan(force=True)), not extra)
            core.set_mode("RUN")
            for i in range(2):
                self.assertEqual(core.scan(inputs(11, 0), now_ns=i)[9], i)
                self.assertEqual(core._locals["L"], ())
        core = Runtime(ADDRESSES)
        core.set_program(FREIGABE + SOURCE)
        old = RustScan(force=True)
        old._execute_pou_analog = None
        for backend in (object(), old):
            self.assertTrue(core.enable_rust_scan(RustScan(force=True)))
            self.assertFalse(core.enable_rust_scan(backend))
            self.assertIsNone(core._native_scan)
        a, b = self.pair("FUNCTION_BLOCK Leer END_FUNCTION_BLOCK\n" +
                         SOURCE.replace("Messung :", "L:Leer; Messung :") + "L();")
        self.compare(a, b, 0, inputs(0, 0))
        self.assertEqual(b._locals["L"], ())

    def test_pou_restored_bit_and_private_frame_have_separate_lifetimes(self):
        source = (DEFINITIONS + SAVED + "VAR A:MerkerFB; Messung:STD.SCALE_U16; END_VAR\n"
                  + SCALE + "A(Setzen := Saved AND Messung.VALID, Loeschen := FALSE); "
                  "Saved := FALSE; S9.Q0 := A.Aktiv;")
        a, b = self.pair(source)
        for core in (a, b):
            core.set_mode("STOP")
            core.restore_retained({"SAVED": True})
            core.set_mode("RUN")
        for i in range(2):
            self.assertEqual(self.compare(a, b, i, inputs(100, 0))[9], 1)
            self.assertFalse(b.retained_values()["SAVED"])
        for core in (a, b):
            core.set_mode("STOP")
            core.set_mode("RUN")
        self.assertEqual(self.compare(a, b, 0, inputs(100, 0))[9], 0)

    def test_pou_failed_publication_never_replays_or_keeps_partial_state(self):
        for fault in ("stop", "restart", "abi", "missing", "time"):
            source = (DEFINITIONS + SAVED + DECL.replace("Regler :", "A : MerkerFB; Regler :")
                      + SCALE + call() + WORD +
                      "A(Setzen := Regler.VALID, Loeschen := FALSE); Saved := NOT Saved;")
            core = Runtime(ADDRESSES)
            core.set_program(source)
            backend = RustScan(force=True)
            execute = backend._execute_pou_analog
            calls = []

            def intercept(*args):
                rc = execute(*args)
                calls.append((rc, args[3][1]))
                if len(calls) == 2:
                    if fault == "abi":
                        return 2
                    core.set_mode("STOP")
                    if fault == "restart":
                        core.set_mode("RUN")
                return rc

            backend._execute_pou_analog = intercept
            self.assertTrue(core.enable_rust_scan(backend))
            core.set_mode("RUN")
            with patch("runtime._scan_locals", side_effect=AssertionError):
                core.scan(inputs(0, 0), now_ns=1)
                with self.assertRaises(ScanError):
                    core.scan({} if fault == "missing" else inputs(1000, 1), now_ns=0 if fault == "time" else 2)
            self.assertEqual(calls, [(0, 0)] if fault in ("time", "missing") else [(0, 0), (0, 4000)])
            self.assertEqual(core.mode, "STOP")
            self.assertEqual(core._scan_seq, 1)
            self.assertTrue(core.retained_values()["SAVED"])
            self.assertFalse(core.state()["locals"]["A.AKTIV"])
            self.assertFalse(core.state()["locals"]["REGLER.ARMED"])
            self.assertFalse(any(row[2] for row in core.station_words()))

    def test_pou_selection_and_64_instances(self):
        for pid in (False, True):
            for count in (1, 2, 16 if pid else 32):
                addresses, source = pou_analog_program(count, pid=pid)
                a, b = self.pair(source, addresses)
                b.set_mode("STOP")
                self.assertEqual(b.enable_rust_scan(RustScan()), pid or count > 1)
                self.assertTrue(b.enable_rust_scan(RustScan(force=True)))
                b.set_mode("RUN")
                for i in range(20):
                    image = {address: (i * 331 + address) & 65535 for address in addresses}
                    self.compare(a, b, i*10*MS, image)

    def test_exact_example_reference_boundaries_and_reset(self):
        example = (Path(__file__).resolve().parents[2] / "examples") / "regler.json"
        a, b = self.pair(decode_project(example.read_bytes()).state()["program"])
        results = []
        for stamp, raw, en in ((0, 1000, 1), (10, 1000, 0), (20, 1000, 1), (119, 2000, 1),
                               (120, 2000, 1), (220, 6000, 1), (221, 12000, 1), (230, 4000, 1),
                               (240, 4000, 0), (250, 4000, 1), (550, 4000, 1), (850, 4000, 1)):
            now = stamp * MS + int(stamp == 850)
            results.append(self.compare(a, b, now, inputs(raw, en))[6])
        self.assertEqual(results, [0, 0, 4000, 4000, 3050, 0, 0, 0, 0, 1000, 1050, 0])
        self.assertTrue(b.state()["locals"]["REGLER.FAULT"])
        for core in (a, b):
            core.set_mode("STOP")
            self.assertFalse(any(core.state()["locals"].values()))
            core.set_mode("RUN")
        self.assertEqual(self.compare(a, b, 0, inputs(0, 1))[6], 0)

    def test_every_input_word_descending_half_steps_and_invalid(self):
        source = ("VAR M : STD.SCALE_U16; END_VAR "
                  "M(IN := S5.IW, RAW_MIN := 1, RAW_MAX := 65535, OUT_MIN := 65535, OUT_MAX := 32768); "
                  "S6.QW := M.VALUE; S9.Q0 := M.VALID;")
        a, b = self.pair(source)
        for raw in range(65536):
            image = inputs(raw, 0)
            result = b.scan(image, now_ns=raw)
            self.assertEqual(a.scan(image, now_ns=raw), result)
            self.assertEqual(result[6], 65535 - (raw - 1)//2 if raw else 0)
            self.assertEqual(result[9], int(raw > 0))

    def test_gain_extremes_negative_derivatives_irregular_times_and_multiple_instances(self):
        rng = random.Random(760)
        for ts in (10, 137, 60000):
            source = (DECL.replace("Regler :", "Other : STD.PID_U16; Regler :") +
                      SCALE.replace("10000", "65535") +
                      call(("PV := Messung.VALUE", "EN := S9.I0", "SP := 65535", "KD := 65535",
                            "KI := 65535", "KP := 65535", f"TS := T#{ts}ms", "MAX := 65535")) +
                      WORD + FLAGS +
                      call(("EN := Regler.VALID AND NOT S9.I1", "PV := Messung.VALUE", "SP := 0",
                            "KD := 65535", "KP := 1", "KI := 65535", f"TS := T#{ts}ms",
                            "MAX := 1"), "Other") + "S5.QW := Other.OUT;")
            a, b = self.pair(source)
            now = 0
            for i in range(512):
                raw = rng.choice((0, 65535, rng.randrange(65536)))
                now += rng.choice((0, ts*MS - 1, ts*MS, 3*ts*MS, 3*ts*MS + 1))
                self.compare(a, b, now, inputs(raw, rng.choice((0, 1, 1, 1, 3))))

    def test_source_order_struct_retain_and_u64_fallback(self):
        source = (SAVED + DECL.replace("VAR\n", "VAR\nData : STRUCT Go : BOOL; END_STRUCT;\n", 1) +
                  SCALE + "Data.Go := Saved OR Messung.VALID; Saved := NOT Saved; " +
                  call().replace("EN := S9.I0", "EN := Data.Go AND S9.I0") + WORD + FLAGS +
                  "S9.Q3 := Saved; S9.Q4 := Regler.FAULT XOR Data.Go;")
        a, b = self.pair(source)
        for i, now in enumerate((U64-200*MS, U64-100*MS, U64, U64+1, U64+100*MS)):
            self.compare(a, b, now, inputs(500+i, int(i != 0)))
        self.assertEqual(b.retained_values(), {"SAVED": True})
        for core in (a, b):
            with self.assertRaises(ScanError):
                core.scan(inputs(400, 1), now_ns=0)
            self.assertEqual(core.mode, "STOP")
            self.assertEqual(core.retained_values(), {"SAVED": True})
            core.set_mode("RUN")
        self.compare(a, b, 0, inputs(400, 1))

    def test_maximum_instances_and_dispatch_boundaries(self):
        for pid, first, limit in ((False, 10, 64), (True, 4, 32)):
            addresses, source = analog_program(first-1, pid=pid)
            small = Runtime(addresses)
            small.set_program(source)
            self.assertFalse(small.enable_rust_scan(RustScan()))
            for n in (first, limit):
                addresses, source = analog_program(n, pid=pid)
                if n == limit:
                    source = ("VAR RETAIN " + "".join(f"B{i}: BOOL;" for i in range(256))
                              + "END_VAR\n" + source + "\nB255 := NOT B255; S5.Q0 := B255;")
                a, b = self.pair(source, addresses, auto=True)
                for i in range(10):
                    image = dict.fromkeys(addresses, 0)
                    image.update({5: 4300*i, 6: int(i != 0)})
                    self.compare(a, b, i*10*MS, image)

    def test_restore_before_first_run_preserves_only_retained_bits(self):
        source = SAVED + SOURCE + "S9.Q3 := Saved; Saved := NOT Saved;"
        core = Runtime(ADDRESSES)
        core.set_program(source)
        self.assertTrue(core.enable_rust_scan(RustScan(force=True)))
        core.restore_retained({"SAVED": True})
        core.set_mode("RUN")
        self.assertEqual(core.scan(inputs(1000, 1), now_ns=0), {5: 0, 6: 0, 9: 8})
        self.assertFalse(core.state()["locals"]["REGLER.ARMED"])
        self.assertEqual(core.retained_values(), {"SAVED": False})

    def test_mixed_timer_after_pid_enable_and_deadline(self):
        source = SOURCE.replace("VAR\n", "VAR\nT : TON;\n", 1) + "T(IN := Regler.VALID, PT := T#1ms);"
        a, b = self.pair(source)
        for now, en, expected, q in ((0, 0, 0, False), (1, 1, 4000, False), (MS, 1, 4000, False),
                                     (MS+1, 1, 4000, True), (300*MS+2, 1, 0, False)):
            self.assertEqual(self.compare(a, b, now, inputs(1000, en))[6], expected)
            self.assertEqual(b.state()["locals"]["T.Q"], q)
        self.assertTrue(b.state()["locals"]["REGLER.FAULT"])

    def test_mixed_all_standard_blocks_old_q_retain_and_u64_fallback(self):
        declarations, body = STANDARD.split("Data.Old :=", 1)
        declarations = declarations.removesuffix("END_VAR\n") + DECL.removeprefix("VAR\n")
        source = (declarations + SCALE + "Data.Old :=" + body.replace("S5.I0", "Messung.VALID")
                  + call().replace("S9.I0", "Delay.Q AND S9.I0") + WORD + FLAGS)
        a, b = self.pair(source, auto=True)
        rng = random.Random(761)
        for repeat in range(2):
            self.assertTrue(self.compare(a, b, 0, inputs(2, 0))[5] & 128)  # CTD.Q vor LD
            self.assertFalse(self.compare(a, b, 1, inputs(0, 1))[5] & 128)
            for i in range(1, 513):
                self.compare(a, b, i*MS, inputs(rng.randrange(12000), i % 13 != 0))
            for now in (U64, U64+1, U64+MS):
                self.compare(a, b, now, inputs(2000, 1))
            for core in (a, b):
                core.set_mode("STOP")
                self.assertFalse(any(row[2] for row in core.station_words()))
                core.set_mode("RUN")

    def test_mixed_selection_and_full_image_bit_63(self):
        for pid, first, last in ((False, 4, 32), (True, 3, 21)):
            addresses, source = mixed_program(first-1, pid=pid)
            small = Runtime(addresses)
            small.set_program(source)
            self.assertFalse(small.enable_rust_scan(RustScan()))
            for count in (first, last):
                addresses, source = mixed_program(count, pid=pid)
                if count == last:
                    source = ("VAR RETAIN " + "".join(f"B{i}: BOOL;" for i in range(256))
                              + "END_VAR\n" + source + "\nB255 := NOT B255;")
                a, b = self.pair(source, addresses, auto=True)
                for i in range(8):
                    image = dict.fromkeys(addresses, 0)
                    image.update({5: 5000*i, 6: int(i != 0)})
                    self.compare(a, b, i*10*MS, image)

    def test_mixed_previous_q_as_pin_and_preset_extremes(self):
        for pv, pt in ((0, 0), (65535, 86400000)):
            source = (DECL.replace("VAR\n", "VAR\nD : CTD; T : TON;\n", 1) + SCALE
                      + call().replace("S9.I0", "NOT D.Q") + WORD
                      + f"T(IN := D.Q, PT := T#{pt}ms); "
                      + f"D(CD := S9.I0, LD := S9.I1, PV := {pv}); S9.Q0 := T.Q;")
            a, b = self.pair(source)
            self.compare(a, b, 0, inputs(1000, 2))
            self.assertTrue(b.state()["locals"]["REGLER.ARMED"])
            self.assertEqual(b.state()["locals"]["D.CV"], pv)
            result = self.compare(a, b, 1, inputs(1000, 1))
            self.assertEqual(result[6], 4000 if pv else 0)
            self.assertEqual(result[9], 0 if pt else 1)
            for now in (pt * MS + 2, U64):
                self.compare(a, b, now, inputs(65535, 0))

    def test_mixed_failed_commit_never_replays_or_keeps_partial_state(self):
        for failure in ("stop", "abi", "time", "missing"):
            core = Runtime(ADDRESSES)
            core.set_program(SAVED + SOURCE.replace("VAR\n", "VAR\nE : R_TRIG;\n", 1)
                             + "E(CLK := Regler.VALID); Saved := NOT Saved;")
            backend = RustScan(force=True)
            execute = backend._execute_mixed
            calls = []

            def intercept(*args):
                result = execute(*args)
                calls.append(result)
                if len(calls) == 2:
                    if failure == "abi":
                        return 2
                    core.set_mode("STOP")
                    core.set_mode("RUN")
                return result

            backend._execute_mixed = intercept
            self.assertTrue(core.enable_rust_scan(backend))
            core.set_mode("RUN")
            core.scan(inputs(1000, 0), now_ns=1)
            with (patch("runtime.advance", side_effect=AssertionError),
                  patch("runtime.advance_pid", side_effect=AssertionError), self.assertRaises(ScanError)):
                core.scan({} if failure == "missing" else inputs(2000, 1), now_ns=0 if failure == "time" else 2)
            self.assertEqual(calls, [0] if failure in ("time", "missing") else [0, 0])
            self.assertEqual(core.mode, "STOP")
            self.assertEqual(core._scan_seq, 1)
            self.assertEqual({a: word for a, word, _ in core.station_words()}, inputs(1000, 0))
            self.assertEqual(core.retained_values(), {"SAVED": True})
            self.assertFalse(core.state()["locals"]["E.Q"])
            self.assertFalse(any(row[2] for row in core.station_words()))

    def test_abi_error_stop_and_missing_input_discard_uncommitted_outputs_and_retain(self):
        for fault in ("abi", "stop", "missing"):
            core = Runtime(ADDRESSES)
            core.set_program(SAVED + SOURCE + "Saved := NOT Saved;")
            native = RustScan(force=True)
            execute = native._execute_analog
            armed = False

            def intercept(*args):
                status = execute(*args)
                if armed:
                    if fault == "abi":
                        return 2
                    if fault == "stop":
                        core.set_mode("STOP")
                        core.set_mode("RUN")
                return status

            native._execute_analog = intercept
            self.assertTrue(core.enable_rust_scan(native))
            core.set_mode("RUN")
            core.scan(inputs(1000, 0), now_ns=0)
            armed = True
            with (patch("runtime.advance_pid", side_effect=AssertionError),
                  patch("runtime.scale_u16", side_effect=AssertionError),
                  self.assertRaises(ScanError)):
                core.scan({} if fault == "missing" else inputs(3000, 1), now_ns=1)
            self.assertEqual(core.mode, "STOP")
            self.assertEqual({a: word for a, word, _ in core.station_words()}, inputs(1000, 0))
            self.assertEqual(core.retained_values(), {"SAVED": True})
            self.assertFalse(any(row[2] for row in core.station_words()))
            self.assertFalse(core.state()["locals"]["REGLER.ARMED"])
            core.set_program("S5.Q0 := TRUE;")
            self.assertIsNone(core._native_scan)
