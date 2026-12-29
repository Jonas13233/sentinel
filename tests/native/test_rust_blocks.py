"""Standard-FBs: vollständiger Scanvergleich mit kontrollierter Uhr, kein Dienst."""

from pathlib import Path
import random
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from sentinel.projects.project_store import decode_project, save_project
from sentinel.projects.retain_store import restore_checkpoint, save_checkpoint
from runtime import Runtime, ScanError
from sentinel.native.rust_scan import LIBRARY, RustScan


MS = 1_000_000
U64 = (1 << 64) - 1
SOURCE = """VAR RETAIN
    Saved : BOOL;
END_VAR
VAR
    Data : STRUCT Old : BOOL; Armed : BOOL := TRUE; END_STRUCT;
    Fall : F_TRIG; Rise : R_TRIG;
    CountUp : CTU; CountDown : CTD;
    Delay : TON; OffDelay : TOF; Pulse : TP;
END_VAR
Data.Old := CountDown.Q;
S5.Q8 := Pulse.Q;
Rise(CLK := S5.I0 AND Data.Armed);
Fall(CLK := S5.I0);
CountDown(PV := 3, LD := S5.I1, CD := S5.I0);
CountUp(R := S5.I1, PV := 3, CU := Rise.Q OR S5.I2);
Delay(PT := T#3ms, IN := S5.I0);
Pulse(IN := S5.I0, PT := T#3ms);
OffDelay(PT := T#3ms, IN := S5.I0);
Saved := Saved XOR Rise.Q;
S5.Q0 := Rise.Q; S5.Q1 := Fall.Q;
S5.Q2 := CountDown.Q; S5.Q3 := CountUp.Q;
S5.Q4 := Delay.Q; S5.Q5 := OffDelay.Q; S5.Q6 := Pulse.Q;
S5.Q7 := Data.Old; S5.Q9 := Saved;
"""


@unittest.skipUnless(LIBRARY.is_file(), "Optionalen Rust-Kern zuerst lokal bauen.")
class NativeBlockTests(unittest.TestCase):
    def pair(self, source=SOURCE, *, force=False):
        a, b = Runtime([5]), Runtime([5])
        for core in (a, b):
            core.set_program(source)
        self.assertTrue(b.enable_rust_scan(RustScan(force=force)))
        self.assertTrue(b.uses_locals)
        with self.assertRaises(ValueError):
            b.stateless_assignments()
        for core in (a, b):
            core.set_mode("RUN")
        return a, b

    def compare(self, a, b, now, word):
        expected = a.scan({5: word}, now_ns=now)
        with patch("runtime.advance", side_effect=AssertionError("unerwarteter Python-FB")):
            actual = b.scan({5: word}, now_ns=now)
        self.assertEqual(expected, actual)
        self.assertEqual(a._locals, b._locals)
        self.assertEqual(list(a._locals), list(b._locals))
        self.assertEqual(a.state()["locals"], b.state()["locals"])
        self.assertEqual(a.retained_values(), b.retained_values())
        return actual[5]

    def test_timer_boundaries_and_same_scan_dependencies(self):
        a, b = self.pair()
        for now, word in ((0, 0), (0, 3), (0, 1), (MS, 0), (3*MS-1, 0), (3*MS, 1),
                          (6*MS-1, 1), (6*MS, 1), (6*MS, 0), (9*MS-1, 0), (9*MS, 0)):
            q = self.compare(a, b, now, word)
            if now == 3*MS:
                self.assertEqual(q & 0x141, 0x101)  # Alt-TP sichtbar, kein Neustart am Ablauf.
            if now == 9*MS:
                self.assertEqual(q & 0x20, 0)

    def test_zero_and_maximum_presets_irregular_clock_and_restart(self):
        for pt, pv in ((0, 0), (1, 1), (86_400_000, 65535)):
            source = SOURCE.replace("T#3ms", f"T#{pt}ms").replace("PV := 3", f"PV := {pv}")
            a, b = self.pair(source)
            rng = random.Random(2101)
            now = 0
            for i in range(256):
                if i == 127:
                    for core in (a, b):
                        core.set_mode("STOP")
                        self.assertEqual(core.scan({5: 1}, now_ns=0), {5: 0})
                        core.set_mode("RUN")
                    self.assertEqual(a._locals, b._locals)
                    now = 0
                now += rng.choice((0, 1, MS-1, MS, MS+1, 86_400_000*MS))
                self.compare(a, b, now, rng.randrange(8))

    def test_legacy_symbolic_example(self):
        raw = (Path(__file__).resolve().parents[2] / "examples/zeitzaehler.json").read_bytes()
        a, b = decode_project(raw), decode_project(raw)
        self.assertFalse(b.enable_rust_scan(RustScan()))
        self.assertTrue(b.enable_rust_scan(RustScan(force=True)))
        for core in (a, b):
            core.set_mode("RUN")
        words = [0, 3, 1, 3, 1, 3, 0, 4]
        self.assertEqual([self.compare(a, b, i*250*MS, word) for i, word in enumerate(words)],
                         [0, 0, 0, 0, 0, 3, 2, 0])

    def test_python_clock_outside_native_range_is_not_truncated(self):
        a, b = self.pair()
        self.compare(a, b, U64 - MS, 1)
        self.compare(a, b, U64, 1)
        for t in (U64 + 1, U64 + 2*MS, 10**40):
            self.assertEqual(a.scan({5: 1}, now_ns=t), b.scan({5: 1}, now_ns=t))
            self.assertEqual(a._locals, b._locals)
        for core in (a, b):
            with self.assertRaises(ScanError):
                core.scan({5: 1}, now_ns=42)
            self.assertEqual(core.scan_error_code, "TIME")
            self.assertEqual(core.mode, "STOP")
            core.set_mode("RUN")
        self.compare(a, b, 0, 1)

    def test_largest_image_and_last_block_visible(self):
        source = ("VAR\n" + "".join(f"M{i}: BOOL;\n" for i in range(256))
                  + "".join(f"B{i}: CTU;\n" for i in range(64)) + "END_VAR\n"
                  + "".join(f"B{i}(CU := S5.I{i%16}, R := FALSE, PV := 1);\n" for i in range(64))
                  + "M255 := B63.Q; S5.Q15 := M255;")
        a, b = self.pair(source)
        self.assertEqual(self.compare(a, b, 0, 32768), 32768)
        self.assertEqual(self.compare(a, b, 1, 0), 32768)

    def test_ctu_reaches_65535_holds_and_resets_on_rising_edge(self):
        source = ("VAR C : CTU; END_VAR C(CU := S5.I0, R := S5.I1, PV := 65535); "
                  "S5.Q0 := C.Q;")
        a, b = self.pair(source, force=True)
        for core in (a, b):
            for i in range(65534):
                core.scan({5: 1}, now_ns=i)
                core.scan({5: 0}, now_ns=i)
            self.assertEqual(core.state()["locals"], {"C.CV": 65534, "C.Q": False})
        for word, q, cv in ((1, 1, 65535), (0, 1, 65535), (1, 1, 65535),
                            (0, 1, 65535), (3, 0, 0), (1, 0, 0)):
            self.assertEqual(self.compare(a, b, 65535, word), q)
            self.assertEqual(b.state()["locals"]["C.CV"], cv)

    def test_late_stop_error_and_input_loss_do_not_commit_pending(self):
        for fault in ("stop", "abi", "missing", "clock"):
            core = Runtime([5])
            core.set_program(SOURCE)
            backend = RustScan()
            execute = backend._execute_blocks
            calls = []

            def interrupt(*args):
                rc = execute(*args)
                calls.append((rc, args[3][0]))
                if len(calls) == 3:
                    if fault == "abi":
                        return 2
                    core.set_mode("STOP")
                    core.set_mode("RUN")
                return rc

            backend._execute_blocks = interrupt
            self.assertTrue(core.enable_rust_scan(backend))
            core.set_mode("RUN")
            core.scan({5: 1}, now_ns=0)
            core.scan({5: 0}, now_ns=10)
            snapshot = core._locals
            with self.assertRaises(ScanError):
                core.scan({} if fault == "missing" else {5: 1}, now_ns=9 if fault == "clock" else 10)
            self.assertEqual(len(calls), 2 if fault in ("missing", "clock") else 3)
            if len(calls) == 3:
                self.assertEqual(calls[-1][1] & 512, 0)
            self.assertTrue(snapshot["SAVED"])
            self.assertEqual(core.mode, "STOP")
            self.assertEqual(core.retained_values(), {"SAVED": True})
            self.assertEqual(core.station_words(), ((5, 0, 0),))
            self.assertEqual(core.state()["locals"]["COUNTUP.CV"], 0)

    def test_checkpoint_roundtrip_and_program_change(self):
        _, old = self.pair()
        old.scan({5: 1}, now_ns=0)
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "p.json"
            save_project(path, old)
            save_checkpoint(path, old)
            warm = decode_project(path.read_bytes())
            self.assertTrue(warm.enable_rust_scan(RustScan()))
            restore_checkpoint(path, warm)
            self.assertEqual(warm.retained_values(), {"SAVED": True})
            self.assertEqual(warm.state()["locals"]["COUNTUP.CV"], 0)
            self.assertEqual(warm.mode, "STOP")
            warm.set_mode("RUN")
            self.assertEqual(warm.scan({5: 0})[5] & 512, 512)
            warm.set_mode("STOP")
            warm.set_program("S5.Q0 := FALSE;")
            self.assertIsNone(warm._native_scan)
            warm.set_mode("RUN")
            self.assertEqual(warm.scan({5: 1}), {5: 0})
