"""Nur Speichertransporte und temporäre Pläne. Kein serieller Anschluss."""

from hashlib import sha256
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from sentinel.profibus.dp_diagnosis import _DiagRequest
import dp_identify
import dp_shadow
from sentinel.profibus.live_wire import WireError
from sentinel.native.rust_fdl import RustDiagRequest
from sentinel.native.rust_scan import LIBRARY
from tests.profibus import test_dp_diagnosis as replay
from tests.profibus import test_dp_identify as identify
from tests.profibus import test_dp_shadow as shadow
from tests.profibus.test_dp_profile import encode
from tests.native.test_rust_fdl import FrameBus


OPTION = "--rust-diag-request"
FIRST = bytes.fromhex("68 05 05 68 81 80 6d 3c 3e e8 16")
ANSWER = "DIAGNOSE M0 S1 S2 S3 11223344"


class Requests(unittest.TestCase):
    def setUp(self):
        self.t = identify.IdentifyTests()
        self.t.setUp()
        self.addCleanup(self.t.doCleanups)

    def test_explicit_option_needs_symbol_and_is_not_replay(self):
        for entry in (dp_identify, dp_shadow):
            with patch("sentinel.native.rust_fdl.ctypes.CDLL", return_value=object()) as load:
                self.assertEqual(replay.invoke(entry)[0], 0)
                load.assert_not_called()
                code, _, err = replay.invoke(entry, OPTION)
                self.assertEqual(code, 1)
                self.assertIn("Rust-Diagnoseanfrageprüfung nicht verfügbar", err)
                load.assert_called_once_with(str(LIBRARY))
        self.assertEqual(replay.invoke(dp_identify, "--replay", replay.RECORD, OPTION)[0], 2)

    def test_plan_and_fc_only_advance_after_reply(self):
        bus = self.t.medium
        bus.ident[2] = [None, 23]
        self.t.probe()
        self.assertEqual(bus.diag_frames[0], FIRST)
        self.assertEqual([frame[6] for frame in bus.diag_frames], [109, 109, 109, 93, 109, 93])
        link = bus.bind(dp_identify._ProfileLink("fake", self.t.plan))
        with patch.object(link._dp, "DpTelegram_SlaveDiag_Req", side_effect=AssertionError):
            for target in (4, True, 1.0, -1):
                with self.assertRaisesRegex(WireError, "Prüfplan"):
                    link._diag(target)

    def test_correct_fcs_but_wrong_station_master_service_fc_or_payload(self):
        for bad in ("68 05 05 68 82 80 6d 3c 3e e9 16", "68 05 05 68 81 89 6d 3c 3e f1 16",
                    "68 05 05 68 81 80 6d 3d 3e e9 16", "68 05 05 68 81 80 6d 3e 3c e8 16",
                    "68 05 05 68 81 80 5d 3c 3e d8 16", "68 06 06 68 81 80 6d 3c 3e 00 e8 16",
                    "68 05 05 68 01 00 6d 3c 3e e8 16", "68 05 05 68 01 00 6d 00 00 6e 16"):
            raw = bytes.fromhex(bad)
            self.assertEqual(sum(raw[4:-2]) % 256, raw[-2])
            with self.subTest(bad=bad):
                self.reject(raw)

    def reject(self, raw):
        bus = self.t.medium = FrameBus()
        bus.diag_bytes = lambda *_: raw
        code, out, err, pins, _ = self.t.invoke(["--port", "/synthetic"], tty=True, answer=ANSWER)
        self.assertEqual((code, pins, bus.requests, bus.diag_frames), (1, 1, [], []), err)
        self.assertIn("Diagnoseanforderung", err)
        self.assertNotIn("SENTINEL-MISCHDIAG", out)
        self.assertFalse(bus.link._contended)

    def test_malformed_or_ambiguous_frames_never_reach_write(self):
        for raw in (None, 11, list(FIRST), memoryview(FIRST), b"", FIRST[:-1], FIRST * 2,
                    bytes(256), FIRST[:-2] + b"\x00\x16", FIRST[:-1] + b"\x17"):
            with self.subTest(raw=raw):
                self.reject(raw)

    def test_metadata_failure_and_serializer_error_do_not_escape_cli(self):
        for fault in ("create", "raise", "type", "target", "serialize"):
            class Codec:
                da = 1

                def __init__(self):
                    if fault == "create":
                        raise RuntimeError("interner Fehler")

                @property
                def fc(self):
                    if fault == "raise":
                        raise RuntimeError("interner Fehler")
                    return 109.0 if fault == "type" else self.control

                @fc.setter
                def fc(self, value):
                    self.control = value

                def toFdlTelegram(self):
                    if fault == "serialize":
                        raise ValueError("interner Fehler")
                    if fault == "target":
                        self.da = 2
                    return SimpleNamespace(getRawData=lambda: FIRST)

            self.t.medium.request = lambda a, m: Codec()
            code, out, err, _, _ = self.t.invoke(["--port", "/synthetic"], tty=True, answer=ANSWER)
            self.assertEqual((code, self.t.medium.sent), (1, []))
            self.assertIn("Slave_Diag", err)
            self.assertNotIn("interner Fehler", err)
            self.assertNotIn("SENTINEL-MISCHDIAG", out)

    def test_rx_during_stop_callback_blocks_write(self):
        bus = self.t.medium
        link = bus.bind(dp_identify._ProfileLink("fake", self.t.plan))

        def cancel():
            bus.rx = b"x"
            return False

        link._cycle_write_cancel = cancel
        with self.assertRaisesRegex(WireError, "Sendevorbereitung"):
            link._diag(1)
        self.assertTrue(link._contended)
        self.assertFalse(bus.diag_frames)


class Mixed(unittest.TestCase):
    def setUp(self):
        self.t = shadow.ShadowTests()
        self.t.setUp()
        self.addCleanup(self.t.doCleanups)

    def test_each_of_nine_diagnoses_including_partial_readiness(self):
        for index in range(9):
            bus = self.t.bus = FrameBus()
            serialize = bus.diag_bytes

            def changed(*args):
                raw = serialize(*args)
                if len(bus.diag_frames) == index:
                    raw[7:9] = b"\x3e\x3c"  # Gültige FCS, aber kein Slave_Diag.
                return raw

            bus.diag_bytes = changed
            with self.subTest(index=index), self.assertRaisesRegex(WireError, "Diagnoseanforderung"):
                self.t.drive()
            self.assertEqual(len(bus.diag_frames), index)
            verified = list(range(1, max(0, index - 6) + 1))
            self.assertEqual([r.da for r in bus.requests if r.kind == "dx"], verified * 2)
            self.assertEqual(len(bus.dx_frames), len(verified) * 2)
            self.assertFalse(bus.link._contended)

    def test_stop_callback_cost_and_rx_after_first_clock_check(self):
        for fault in ("rx", "time"):
            bus = self.t.bus = FrameBus()
            checks = []

            def cancel():
                checks.append(True)
                if len(checks) == 2:
                    if fault == "rx":
                        bus.rx = b"x"
                    else:
                        bus.now = bus.link._deadline / 1e9
                return False

            bus.before_write = lambda req: setattr(bus.link, "_cancel", cancel)
            with self.assertRaisesRegex(WireError, "Sendevorbereitung" if fault == "rx" else "Zeitgrenze"):
                self.t.drive()
            self.assertEqual(bus.requests, [])
            self.assertEqual(bus.link._contended, fault == "rx")


@unittest.skipUnless(LIBRARY.is_file(), "Optionalen Rust-Kern zuerst lokal bauen.")
class Native(unittest.TestCase):
    def test_all_sap_pairs_with_correct_checksum_and_all_addresses(self):
        native = RustDiagRequest()
        request = _DiagRequest(1, 0, 109, None)
        for pair in range(65536):
            sap = pair.to_bytes(2, "big")
            raw = FIRST[:7] + sap + bytes([(110 + sum(sap)) % 256, 22])
            self.assertIs(request.accepts(raw), pair == 0x3c3e)
            self.assertIs(native(raw, 0, 1, 109), pair == 0x3c3e)
        for m in range(126):
            for s in range(126):
                raw = bytes(identify.Medium.diag_bytes(s, m, 125))
                self.assertIs(_DiagRequest(s, m, 125, None).accepts(raw), s != m)
                self.assertIs(native(raw, m, s, 125), s != m)

    def test_control_bits_and_ffi_contract(self):
        native = RustDiagRequest()

        def compare(raw, expected=False, m=0, s=1, fc=109):
            self.assertIs(_DiagRequest(s, m, fc, None).accepts(raw), expected)
            self.assertIs(native(raw, m, s, fc), expected)

        for fc in range(256):
            compare(bytes(identify.Medium.diag_bytes(1, 0, fc)), fc in (93, 109, 125), fc=fc)
        for i in range(len(FIRST)):
            compare(FIRST[:i])
            for bit in range(8):
                bad = bytearray(FIRST)
                bad[i] ^= 1 << bit
                compare(bytes(bad))
        for value in (False, 0., -1, 126, 255, 1 << 32):
            compare(FIRST, m=value)
        for m, s in ((0, 126), (127, 0), (1, 1)):
            compare(bytes(identify.Medium.diag_bytes(s, m, 109)), m=m, s=s)
        compare(FIRST, s=1 + (1 << 32))
        compare(FIRST, fc=109.0)
        for raw in (FIRST * 2, None, memoryview(FIRST), bytearray(FIRST)):
            compare(raw)
        for wrong in (True, 1.0, 0, 2, None, -1):
            with patch.object(native, "_execute", return_value=wrong):
                self.assertFalse(native(FIRST, 0, 1, 109))

    def test_identification_immutable_handoff_or_no_partial_report(self):
        t = identify.IdentifyTests()
        t.setUp()
        self.addCleanup(t.doCleanups)
        execute = RustDiagRequest.__call__
        for issue in ("ok", "rx", "stop", "refuse", "error"):
            bus = t.medium = FrameBus()
            seen, buffers = [], []

            def capture(*args):
                buffers.append(identify.Medium.diag_bytes(*args))
                return buffers[-1]

            def check(instance, raw, *args):
                seen.append(raw)
                result = execute(instance, raw, *args)
                buffers[-1][:] = bytes(12)
                if len(seen) == 6:
                    if issue == "rx":
                        bus.rx = b"x"
                    if issue == "stop":
                        dp_identify.signal.signal.call_args_list[0].args[1](dp_identify.signal.SIGTERM, None)
                    if issue == "refuse":
                        return 1
                    if issue == "error":
                        raise RuntimeError("interner Fehler")
                return result

            bus.diag_bytes = capture
            args = [OPTION, "--rust-fdl", "--rust-diagnosis", "--port", "/synthetic"]
            with self.subTest(issue=issue), patch.object(RustDiagRequest, "__call__", check):
                code, out, err, pins, _ = t.invoke(args, tty=True, answer=ANSWER)
                ok = issue == "ok"
                self.assertEqual((code, pins, len(bus.requests)), (int(not ok), 1, 6 if ok else 5), err)
                self.assertEqual(len(seen), 6)
                self.assertTrue(all(a is b for a, b in zip(seen, bus.diag_frames)))
                self.assertEqual(bus.link._contended, issue == "rx")
                self.assertEqual("SENTINEL-MISCHDIAG" in out, ok)
                self.assertNotIn("interner Fehler", err)

    def test_shadow_deadline_retains_lock_and_only_closes_verified_station(self):
        t = shadow.ShadowTests()
        t.setUp()
        self.addCleanup(t.doCleanups)
        bus = t.bus = FrameBus()
        execute = RustDiagRequest.__call__

        def delayed(instance, raw, *args):
            result = execute(instance, raw, *args)
            if len(bus.diag_frames) == 7:
                bus.now += .301
            return result

        with patch.object(RustDiagRequest, "__call__", delayed):
            code, out, err, _ = t.invoke(
                [OPTION, "--port", "/synthetic", "--rounds", "2"], tty=True,
                answer="NULLRUN M0 S1 S2 S3 2 " + sha256(encode()).hexdigest()[:12] + " " + "ab"*8)
        self.assertEqual((code, len(bus.diag_frames), bus.dx), (1, 7, 2), err)
        self.assertEqual([r.da for r in bus.requests if r.kind == "dx"], [1, 1])
        self.assertIn("Zeitgrenze", err)
        self.assertTrue((t.root / dp_shadow.shadow_lock._NAME).is_file())
        self.assertNotIn("SENTINEL-MISCHLAUF", out)
        self.assertNotIn(" IW=", out)
