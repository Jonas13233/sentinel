"""U16-Vollscanvergleich ohne Dienst oder Gerät."""

from pathlib import Path
import random
import unittest
from unittest.mock import patch

from bench_rust_scan import analog_program
from project_store import decode_project
from runtime import Runtime, ScanError
from rust_analog import AnalogImage
from rust_scan import LIBRARY, RustScan
from test_pid import ADDRESSES, DECL, FLAGS, MS, SCALE, SOURCE, WORD, call, inputs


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

    def test_exact_example_reference_boundaries_and_reset(self):
        example = Path(__file__).with_name("examples") / "regler.json"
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

    def test_mixed_standard_timer_and_analog_falls_back_as_a_whole(self):
        core = Runtime(ADDRESSES)
        core.set_program(SOURCE.replace("VAR\n", "VAR\nT : TON;\n", 1) + "T(IN := Regler.VALID, PT := T#1ms);")
        self.assertFalse(core.enable_rust_scan(RustScan(force=True)))
        core.set_mode("RUN")
        core.scan(inputs(1000, 0), now_ns=0)
        self.assertEqual(core.scan(inputs(1000, 1), now_ns=1)[6], 4000)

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
