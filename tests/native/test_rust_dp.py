"""Offline: gemischte DP-Eingangsbytes durch den echten Runtime.scan."""

from pathlib import Path
import unittest
from unittest.mock import patch

from dp_profile import Plan, ProfileScan
from runtime import Runtime, ScanError
from sentinel.native.rust_scan import LIBRARY, RustScan
from tests.profibus.test_dp_profile import data, encode


PROGRAM = " ".join(f"S{1 + i // 16}.Q{i % 16} := S3.I{i};" for i in range(32))


class ProfileSampleTests(unittest.TestCase):
    def test_stop_during_input_copy_never_starts_or_resumes(self):
        for started in (False, True):
            scan = ProfileScan(encode())
            if started:
                scan.evaluate(data(128, 1), now_ns=0)
            original = Plan.words

            def cancel(plan, replies):
                words = original(plan, replies)
                scan.stop()
                return words

            with patch.object(Plan, "words", cancel), self.assertRaisesRegex(ValueError, "STOP"):
                scan.evaluate(data(128, 1), now_ns=1)
            self.assertEqual(scan.mode, "STOP")
            self.assertFalse(any(q for _, _, q in scan._core.station_words()))
            with self.assertRaises(ValueError):
                scan.evaluate(data(), now_ns=2)

    def test_trace_copy_is_detached_and_has_no_second_decode(self):
        scan = ProfileScan(encode())
        replies = data(128, 1)
        original = scan._core.scan

        def overwrite_after_commit(*args, **kwargs):
            result = original(*args, **kwargs)
            replies.update(data())
            return result

        with patch.object(scan._core, "scan", overwrite_after_commit):
            inputs, outputs = scan.evaluate(replies, now_ns=1, with_inputs=True)
        self.assertEqual(inputs, {1: 0, 2: 32768, 3: 2147483649})
        self.assertEqual(outputs, {1: 32768, 2: 1})
        inputs[3] = 0
        outputs[1] = 0
        self.assertEqual(scan._core.station_words(), ((1, 0, 32768), (2, 32768, 1), (3, 2147483649, 0)))


@unittest.skipUnless(LIBRARY.is_file(), "Optionalen Rust-Kern zuerst lokal bauen.")
class NativeProfileTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.backend = RustScan()
        cls.forced = RustScan(force=True)

    def test_adapter_word_on_input_only_station_never_commits(self):
        for packed in (False, True):
            with self.subTest(packed=packed):
                backend = RustScan(force=True)
                if not packed:
                    backend._execute_dp = None  # Ältere Bibliothek, ST ohne DP-Decoder.
                scan = ProfileScan(encode(), rust_backend=backend)
                self.assertTrue(scan.native)
                self.assertEqual(scan.native_inputs, packed)
                self.assertEqual(scan.evaluate(data(128, 1), now_ns=1), {1: 32768, 2: 1})
                core = scan._core
                inputs = tuple((a, iw, 0) for a, iw, _ in core.station_words())
                instructions, initial, evaluate = core._native_scan
                calls = []

                class Adapter:
                    def __call__(self, words):
                        result = evaluate(words)
                        calls.append(result[3])
                        result[3] = 1
                        return result

                    def decode_scan(self, raw):
                        decoded, result = evaluate.decode_scan(raw)
                        calls.append(result[3])
                        result[3] = 1
                        return decoded, result

                core._native_scan = instructions, initial, Adapter()
                with self.assertRaisesRegex(ScanError, "Rust-Ausgangsabbild"):
                    scan.evaluate(data(), now_ns=2)
                self.assertEqual(calls, [0])
                self.assertEqual((core.mode, core._scan_seq, core.station_words()), ("STOP", 1, inputs))
                with self.assertRaisesRegex(ValueError, "Prüflauf beendet"):
                    scan.evaluate(data(), now_ns=3)

    def test_all_word_pairs_including_bit31(self):
        raw = encode(program=PROGRAM)
        native = ProfileScan(raw, rust_backend=self.backend)
        python = ProfileScan(raw)
        self.assertTrue(native.native_inputs)
        for word in range(65536):
            upper = word ^ 65535
            replies = {3: (word | upper << 16).to_bytes(4, "little"),
                       2: word.to_bytes(2, "little"), 1: upper.to_bytes(2, "little")}
            result = native.evaluate(replies, now_ns=word, with_inputs=True)
            self.assertEqual(result, python.evaluate(replies, now_ns=word, with_inputs=True))
            self.assertEqual(result[1], {1: word, 2: upper})
        native.stop()
        self.assertEqual(native.mode, "STOP")
        with self.assertRaises(ValueError):
            native.evaluate(data(), now_ns=65536)

    def test_documented_console_example_and_zero_payloads(self):
        raw = (Path(__file__).resolve().parents[2] / "examples").joinpath("mischprofil.bits.shadow.json").read_bytes()
        scan = ProfileScan(raw, rust_backend=self.backend)
        self.assertTrue(scan.native_inputs)
        for i, (frame, lo, hi) in enumerate((("00000000", 0, 0), ("01000080", 1, 32768),
                                             ("3412cdab", 4660, 43981), ("00000000", 0, 0))):
            replies = {7: bytes.fromhex(frame), 6: bytes(2), 5: bytes(2)}
            self.assertEqual(scan.evaluate(replies, now_ns=i), {5: lo, 6: hi})
            self.assertEqual(scan.plan.zero_payloads(), {5: bytes(2), 6: bytes(2), 7: b""})
        scan.stop()

    def test_plan_order_and_limits(self):
        for count in (1, 2, 3, 32):
            addresses = [0, 125, *range(2, 32)][:count]
            rows = [dict(address=a, ident=23 if i % 2 == 0 else 21) for i, a in enumerate(addresses)]
            last = rows[-1]
            bit = 31 if last["ident"] == 21 else 15
            raw = encode(master=1, stations=rows, program=f"S0.Q15 := S{last['address']}.I{bit};")
            scan = ProfileScan(raw, rust_backend=self.forced)
            self.assertTrue(scan.native_inputs)
            replies = {a: bytes([a, 128]) if layout.input_bytes == 2 else bytes([a, 1, 2, 128])
                       for a, layout in reversed(scan.plan.stations)}
            inputs, outputs = scan.evaluate(replies, now_ns=0, with_inputs=True)
            self.assertEqual(list(inputs), addresses)
            self.assertEqual(inputs, scan.plan.words(replies))
            self.assertEqual(outputs[0], 32768)
            self.assertEqual(list(outputs), addresses[::2])

    def test_malformed_replies_no_native_call_or_restart(self):
        for bad in ({}, {True: bytes(2), 2: bytes(2), 3: bytes(4)}, {**data(), 4: b""},
                    {**data(), 1: bytes(4), 3: bytes(2)}, {**data(), 3: bytearray(4)},
                    {**data(), 3: bytes(3)}, {**data(), 3: bytes(5)}, {**data(), 3: None}):
            scan = ProfileScan(encode(), rust_backend=self.forced)
            scan.evaluate(data(128, 1), now_ns=1)
            program = scan._core._native_scan[2]
            with patch.object(program, "_execute", side_effect=AssertionError), self.assertRaises(ValueError):
                scan.evaluate(bad, now_ns=2)
            self.assertEqual(scan.mode, "STOP")
            with self.assertRaises(ValueError):
                scan.evaluate(data(), now_ns=3)

    def test_stop_during_first_run_transition_prevents_native_call(self):
        scan = ProfileScan(encode(), rust_backend=self.forced)
        original = scan._core.set_mode
        program = scan._core._native_scan[2]

        def cancel(mode):
            if mode == "RUN":
                scan.stop()
            return original(mode)

        with patch.object(scan._core, "set_mode", cancel), patch.object(program, "_execute") as execute:
            with self.assertRaisesRegex(ValueError, "STOP"):
                scan.evaluate(data(128, 1), now_ns=1)
            execute.assert_not_called()
        self.assertEqual(scan.mode, "STOP")
        self.assertEqual(scan._core._scan_seq, 0)

    def test_native_error_and_interrupted_scan_discard_pending_words(self):
        for fault in ("error", "stop", "wrong-width", "missing", "qw", "input-only"):
            scan = ProfileScan(encode(), rust_backend=self.forced)
            scan.evaluate(data(), now_ns=1)
            program = scan._core._native_scan[2]
            execute = program._execute

            def finish(*args):
                status = execute(*args)
                if fault == "stop":
                    scan.stop()
                elif fault == "wrong-width":
                    args[-2][0] = 65536
                elif fault == "qw":
                    args[-2][3] = 65536
                elif fault == "input-only":
                    args[-2][5] = 1
                elif fault == "error":
                    return 2
                return status

            with patch.object(program, "_execute", side_effect=finish) as calls:
                if fault == "missing":
                    with patch.object(program, "decode_scan", return_value=({}, {})), self.assertRaises(ScanError):
                        scan.evaluate(data(128, 1), now_ns=2)
                else:
                    with self.assertRaises(ScanError):
                        scan.evaluate(data(128, 1), now_ns=2)
                    calls.assert_called_once()
            self.assertEqual(scan.mode, "STOP")
            self.assertEqual(scan._core._scan_seq, 1)
            self.assertEqual(scan._core.station_words(), ((1, 0, 0), (2, 32768, 0), (3, 0, 0)))
            with self.assertRaises(ValueError):
                scan.evaluate(data(), now_ns=3)

    def test_profile_binding_checks_high_bit_before_run(self):
        execute = self.forced._execute_dp

        def corrupt(*args):
            status = execute(*args)
            if any(args[4]):
                args[-2][2] &= 65535
            return status

        with patch.object(self.forced, "_execute_dp", side_effect=corrupt) as calls:
            with self.assertRaisesRegex(ValueError, "DP-Eingangsbild"):
                ProfileScan(encode(), rust_backend=self.forced)
            self.assertEqual(calls.call_count, 2)

    def test_python_selection_old_kernel_and_clock_edges(self):
        self.assertFalse(ProfileScan(encode(), rust_backend=self.backend).native_inputs)
        with patch.object(self.backend, "_execute_dp", None):
            old = ProfileScan(encode(program=PROGRAM), rust_backend=self.backend)
        self.assertTrue(old.native)
        self.assertFalse(old.native_inputs)
        self.assertEqual(old.evaluate(data(128, 1), now_ns=0), {1: 1, 2: 32768})
        scan = ProfileScan(encode(), rust_backend=self.forced)
        program = scan._core._native_scan[2]
        with patch.object(program, "_execute", wraps=program._execute) as calls:
            for now in ((1 << 64) - 1, 1 << 64):
                self.assertEqual(scan.evaluate(data(128, 1), now_ns=now), {1: 32768, 2: 1})
            calls.assert_called_once()
            with self.assertRaises(ScanError):
                scan.evaluate(data(), now_ns=0)
        self.assertEqual(scan.mode, "STOP")

    def test_no_packed_input_in_simulator(self):
        core = Runtime((5,))
        self.assertTrue(core.enable_rust_scan(self.forced))
        core.set_mode("RUN")
        with self.assertRaises(ScanError):
            core.scan(bytes(2), now_ns=0)
        self.assertEqual(core.mode, "STOP")
