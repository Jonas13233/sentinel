"""Vollständige BOOL-Wortbilder an der FFI-Grenze; kein Zugriff auf Geräte."""

from struct import pack
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import dp_runner
from dp_profile import ProfileScan
from runtime import Runtime, ScanError, _WordScan
from sentinel.native.rust_scan import LIBRARY, RustScan
from tests.profibus.test_dp_profile import encode
from tests.profibus.test_dp_runner import FakeBus


STATIONS = (125, 0, 1, 9, 8, 7, 6, 5)
PROGRAM = "\n".join(f"S{a}.Q{bit} := S{STATIONS[i-1]}.I{bit};"
                    for i, a in enumerate(STATIONS) for bit in range(16))
WORDS = {a: (1 << i) | 32768 for i, a in enumerate(STATIONS)}
ZERO = bytes(4 * len(STATIONS))


def backend(read):
    return SimpleNamespace(compile=lambda ir, addresses: _WordScan(ir, addresses, read))


class WordBoundary(unittest.TestCase):
    def test_strict_bytes_length_high_bits_and_no_retry(self):
        class Blob(bytes):
            pass

        good = pack("=8I", *([65535] * 8))
        for bad in (None, {}, (0,) * 8, bytearray(ZERO), Blob(ZERO), memoryview(ZERO),
                    ZERO[:-1], ZERO + b"\0", ZERO[4:], ZERO + bytes(4),
                    pack("=8I", 65536, *([0] * 7)), ZERO[:-4] + pack("=I", 0xffffffff)):
            with self.subTest(bad=bad):
                core = Runtime(STATIONS)
                read = Mock(side_effect=[ZERO, good, bad])
                self.assertTrue(core.enable_rust_scan(backend(read)))
                self.assertIs(type(core._native_scan), _WordScan)
                core.set_mode("RUN")
                self.assertEqual(core.scan(WORDS, now_ns=5), dict.fromkeys(STATIONS, 65535))
                cycle = core.state()["cycle_ms"]
                with self.assertRaisesRegex(ScanError, "Rust-Ausgangsabbild"):
                    core.scan(dict.fromkeys(STATIONS, 0), now_ns=6)
                self.assertEqual(read.call_count, 3)
                self.assertEqual((core.mode, core._scan_seq, core.state()["cycle_ms"]), ("STOP", 1, cycle))
                self.assertEqual(core.station_words(), tuple((a, WORDS[a], 0) for a in STATIONS))

    def test_null_and_last_probe_fail_before_binding_or_run(self):
        for fault in ("zero", "last", "stop"):
            core = Runtime(STATIONS)
            core.set_program("")
            calls = []

            def read(image):
                calls.append(image)
                if fault == "zero":
                    return ZERO + bytes(4)
                if len(calls) == 6:
                    if fault == "last":
                        return ZERO[:-4] + pack("=I", 65536)
                    core.set_mode("STOP")
                return ZERO

            msg = {"zero": "Nullbild: Unvollständiges", "last": "DP-Prüfmuster: Rust-Ausgangsabbild",
                   "stop": "Kernwahl"}[fault]
            with self.assertRaisesRegex(ValueError, msg):
                core.enable_rust_scan(backend(read), verify_dp_words=True)
            self.assertEqual(len(calls), 1 if fault == "zero" else 6)
            self.assertEqual((core.native_scan_bound, core.mode, core._scan_seq), (False, "STOP", 0))

    def test_foreign_plan_and_equal_but_foreign_address_tuple_rejected(self):
        for fault in ("plan", "copy", "reversed", "alias"):
            core = Runtime(STATIONS)
            core.set_program(PROGRAM)

            def bind(ir, addresses):
                if fault == "plan":
                    ir = tuple(list(ir))
                if fault == "copy":
                    addresses = tuple(list(addresses))
                if fault == "reversed":
                    addresses = addresses[::-1]
                if fault == "alias":
                    addresses = tuple(True if a == 1 else a for a in addresses)
                return _WordScan(ir, addresses, Mock(side_effect=AssertionError))

            with self.assertRaisesRegex(ValueError, "Wortplan"):
                core.enable_rust_scan(SimpleNamespace(compile=bind))
            self.assertFalse(core.native_scan_bound)

    def test_result_and_adapter_cannot_modify_committed_images(self):
        core = Runtime(STATIONS)
        probes = []

        def read(inputs):
            probes.append(inputs)
            return pack("=8I", *(inputs[a] for a in STATIONS))

        core.enable_rust_scan(backend(read))
        core.set_mode("RUN")
        result = core.scan(dict(reversed(WORDS.items())), now_ns=0)
        self.assertEqual(tuple(result.items()), tuple(WORDS.items()))
        result.clear()
        probes[-1].clear()
        self.assertEqual(core.station_words(), tuple((a, WORDS[a], WORDS[a]) for a in STATIONS))

    def test_stale_plan_cannot_be_used_after_program_change(self):
        core = Runtime(STATIONS)
        core.set_program(PROGRAM)
        read = Mock(return_value=ZERO)
        self.assertTrue(core.enable_rust_scan(backend(read)))
        original = core._native_scan
        core.set_program(PROGRAM + " S5.Q0 := FALSE;")
        self.assertFalse(core.native_scan_bound)
        core._native_scan = original  # Fehlbindung künstlich einbringen.
        core.set_mode("RUN")
        with self.assertRaisesRegex(ScanError, "Scankern passt nicht"):
            core.scan(WORDS)
        self.assertEqual((core.mode, core._scan_seq, read.call_count), ("STOP", 0, 1))

    def test_deferred_binding_and_failure_leave_previous_plan_in_place(self):
        core = Runtime(STATIONS)
        core.set_program(PROGRAM)
        calls = []

        def read(image):
            calls.append(1)
            return pack("=8I", *(image[a] for a in STATIONS[-1:] + STATIONS[:-1]))

        core.enable_rust_scan(backend(read))
        original = core._native_scan
        with self.assertRaisesRegex(ValueError, "Nullbild"):
            core.enable_rust_scan(backend(lambda _: bytes(4)))
        self.assertIs(core._native_scan, original)
        core.set_mode("RUN")
        for now in (0, (1 << 64) - 1, 1 << 64):
            self.assertEqual(core.scan(WORDS, now_ns=now)[125], WORDS[5])
        self.assertEqual(len(calls), 3)  # Nullbild und zwei Zeiten im u64-Bereich.
        core.set_mode("STOP")
        self.assertEqual(core.scan(WORDS, now_ns=0), dict.fromkeys(STATIONS, 0))
        self.assertEqual(len(calls), 3)

    def test_short_adapter_still_uses_general_validation(self):
        core = Runtime((3,))
        with patch.object(core, "_native_outputs", wraps=core._native_outputs) as check:
            core.enable_rust_scan(backend(lambda _: bytes(4)))
            core.set_mode("RUN")
            self.assertEqual(core.scan({3: 0}), {3: 0})
            self.assertEqual(check.call_count, 2)


@unittest.skipUnless(LIBRARY.is_file(), "Optionalen Rust-Kern zuerst lokal bauen.")
class NativeWords(unittest.TestCase):
    def test_automatic_selection_reverse_order_and_dense_plan(self):
        backend = RustScan()
        for count in (1, 7, 8, 9, 32, 125):
            addresses = tuple(a for a in reversed(range(126)) if a != 2)[:count]
            program = "\n".join(f"S{a}.Q{i} := S{addresses[j-1]}.I{i};"
                                for j, a in enumerate(addresses) for i in range(16))
            if count == 1:
                program += " S125.Q0 := S125.I0; S125.Q1 := S125.I1;"
            core = Runtime(addresses)
            core.set_program(program)
            self.assertTrue(core.enable_rust_scan(backend, verify_dp_words=True))
            self.assertEqual(type(core._native_scan) is _WordScan, count >= 8)
            core.set_mode("RUN")
            for n in (0, 1, 32768, 65535):
                image = {a: n ^ a for a in reversed(addresses)}
                result = core.scan(image)
                self.assertEqual(list(result.items()), [(a, image[addresses[j-1]]) for j, a in enumerate(addresses)])
        self.assertIsNot(type(RustScan(force=True).compile((), tuple(range(126)))), _WordScan)

    def test_every_buffer_slot_after_successful_ffi_and_stop_restart(self):
        for fault in (*range(8), "stop", "restart", "error"):
            core = Runtime(STATIONS)
            core.set_program(PROGRAM)
            backend = RustScan()
            execute = backend._execute
            calls = []

            def ffi(*args):
                code = execute(*args)
                self.assertEqual(code, 0)
                if core.mode == "RUN":
                    calls.append(args[3])
                    if len(calls) == 2:
                        if fault == "error":
                            return 2
                        if fault in ("stop", "restart"):
                            core.set_mode("STOP")
                            if fault == "restart":
                                core.set_mode("RUN")
                        else:
                            args[3][fault] = 65536
                return code

            backend._execute = ffi
            core.enable_rust_scan(backend)
            core.set_mode("RUN")
            result = core.scan(WORDS, now_ns=0)
            calls[0][0] = 0
            self.assertEqual(result[125], WORDS[5])
            self.assertEqual(core.station_words()[0], (125, WORDS[125], WORDS[5]))
            with self.assertRaises(ScanError):
                core.scan(dict.fromkeys(STATIONS, 0), now_ns=1)
            self.assertEqual((core.mode, core._scan_seq, len(calls)), ("STOP", 1, 2))
            self.assertEqual(core.station_words(), tuple((a, WORDS[a], 0) for a in STATIONS))

    def test_fallback_without_profile_compiler_keeps_input_only_gate(self):
        raw = encode(stations=[dict(address=a, ident=21 if a == 10 else 23) for a in range(3, 11)],
                     program="S3.Q0 := S3.I0;")
        backend = RustScan(force=True)
        execute = backend._execute
        corrupt = False

        def ffi(*args):
            code = execute(*args)
            if corrupt:
                args[3][7] = 1
            return code

        backend._execute = ffi
        for adapter in (SimpleNamespace(compile=backend.compile), backend):
            backend._execute_dp = None
            corrupt = False
            scan = ProfileScan(raw, rust_backend=adapter)
            self.assertTrue(scan.native and not scan.native_inputs)
            self.assertIsNot(type(scan._core._native_scan), _WordScan)
            replies = {a: (1).to_bytes(4 if a == 10 else 2, "little") for a in range(3, 11)}
            self.assertEqual(scan.evaluate(replies, now_ns=1)[3], 1)
            corrupt = True
            with self.assertRaisesRegex(ScanError, "Rust-Ausgangsabbild"):
                scan.evaluate(replies, now_ns=2)
            self.assertEqual(scan.mode, "STOP")

    def test_shadow_runner_never_sends_word_and_drops_bad_last_station(self):
        core = Runtime(STATIONS)
        core.set_program(PROGRAM)
        backend = RustScan()
        execute = backend._execute
        calls = []

        def ffi(*args):
            code = execute(*args)
            if core.mode == "RUN":
                calls.append(1)
                args[3][-1] = 65536
            return code

        backend._execute = ffi
        core.enable_rust_scan(backend, verify_dp_words=True)
        bus, trace = FakeBus(STATIONS), dp_runner.ShadowTrace()
        code, message = dp_runner.run(bus, core, STATIONS, 1, shadow=trace, clock=bus.clock, pause=bus.pause)
        self.assertEqual((code, core.mode, len(calls), trace.count), (1, "STOP", 1, 0), message)
        self.assertIn("Rust-Ausgangsabbild", core.scan_error)
        self.assertTrue(bus.calls and all(not any(words.values()) for _, words in bus.calls))
