"""Nur Speichertransporte. Keine Adapteröffnung, auch nicht im CLI-Test."""

from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import dp_shadow as cli
from sentinel.native.rust_fdl import RustDiagRequest, RustSetup, RustZeroDX
from sentinel.native.rust_scan import LIBRARY
from tests.profibus.test_dp_diagnosis import invoke
from tests.profibus.test_dp_profile import encode
from tests.profibus import test_dp_shadow as shadow
from tests.native.test_rust_fdl import FrameBus
from tests.profibus import test_shadow_service as service


OPTION = "--rust-zero-dx"
FIRST = bytes.fromhex("68 05 05 68 01 00 5d 00 00 5e 16")
THIRD = bytes.fromhex("10 03 00 5d 60 16")


class SerialBus(FrameBus):
    """Verändere nur das tatsächliche Serialisierungsergebnis."""

    def __init__(self, change):
        super().__init__()
        self.change = change
        self.buffers = []

    def request(self, kind, a, master, du=None):
        request = super().request(kind, a, master, du)
        if kind == "dx":
            serialize = request.toFdlTelegram().getRawData

            def raw():
                buffer = serialize()
                self.buffers.append(buffer)
                return self.change(len(self.buffers), buffer, request)

            request.toFdlTelegram = lambda: SimpleNamespace(getRawData=raw)
        return request


class Serialized(unittest.TestCase):
    def setUp(self):
        self.t = shadow.ShadowTests()
        self.t.setUp()
        self.addCleanup(self.t.doCleanups)

    def test_missing_symbol_before_opening_no_implicit_load(self):
        with patch("sentinel.native.rust_fdl.ctypes.CDLL", return_value=object()) as load:
            self.assertEqual(invoke(cli)[0], 0)
            load.assert_not_called()
            args = [OPTION, "--port", "/synthetic", "--rounds", "2"]
            code, out, err, pins = self.t.invoke(args, tty=True, answer="")
            self.assertEqual((code, pins), (1, 0))
            self.assertIn("Rust-Nullprüfung nicht verfügbar", err)
            self.assertNotIn("SENTINEL-MISCHLAUF", out)
            load.assert_called_once_with(str(LIBRARY))

    def test_correct_checksum_still_wrong_word_station_master_fc_width_or_service(self):
        for bad in ("68 05 05 68 01 00 5d 01 00 5f 16", "68 05 05 68 01 00 5d 00 80 de 16",
                    "68 05 05 68 02 00 5d 00 00 5f 16", "68 05 05 68 01 09 5d 00 00 67 16",
                    "68 05 05 68 01 00 7d 00 00 7e 16", "10 01 00 5d 5e 16",
                    "68 05 05 68 81 80 5d 3e 3c d8 16"):
            raw = bytes.fromhex(bad)
            self.assertEqual(sum(raw[1 if len(raw) == 6 else 4:-2]) % 256, raw[-2])
            with self.subTest(bad=bad):
                self.reject(1, raw)

    def reject(self, at, replacement):
        bus = self.t.bus = SerialBus(lambda n, raw, req: replacement if n == at else raw)
        with self.assertRaisesRegex(cli.WireError, "Nullanforderung"):
            self.t.drive()
        self.assertEqual(len(bus.dx_frames), at - 1 + (6 if at <= 12 else 0))
        self.assertEqual(bus.dx, len(bus.dx_frames))
        self.assertFalse(bus.link._contended)
        if at <= 12:
            self.assertEqual(bus.dx_frames[-6], bytes.fromhex("68 05 05 68 01 00 6d 00 00 6e 16"))

    def test_each_of_18_transfers_and_malformed_serialization(self):
        for at in range(1, 19):
            with self.subTest(at=at):
                self.reject(at, THIRD if at % 3 else FIRST)
        for raw in (None, 11, list(FIRST), memoryview(FIRST), b"", FIRST[:-1], FIRST + THIRD,
                    bytes(256), FIRST[:-2] + b"\x00\x16", FIRST[:-1] + b"\x17"):
            with self.subTest(raw=raw):
                self.reject(7, raw)

    def test_bad_word_without_rust_keeps_lock_and_rejects_receipt(self):
        wrong = bytes.fromhex("68 05 05 68 01 00 5d 01 00 5f 16")
        bus = self.t.bus = SerialBus(lambda n, raw, req: wrong if n == 7 else raw)
        code, _, err = self.t.confirmed()
        self.assertEqual(code, 1)
        self.assertIn("Data_Exchange entspricht nicht der geplanten Nullanforderung", err)
        self.assertIn("Beide Abschlussrunden beantwortet", err)
        self.assertEqual(len(bus.dx_frames), 12)
        self.assertNotIn(wrong, bus.dx_frames)
        self.assertTrue((self.t.root / cli.shadow_lock._NAME).is_file())

    def test_codec_metadata_must_not_change_even_with_matching_raw_bytes(self):
        for field, value in (("fc", 0x7d), ("fc", 93.0), ("da", 2), ("da", True)):
            def conflict(n, raw, req):
                if n == 1:
                    setattr(req, field, value)
                return raw

            self.t.bus = SerialBus(conflict)
            with self.assertRaisesRegex(cli.WireError, "Widersprüchlicher"):
                self.t.drive()
            self.assertEqual(len(self.t.bus.dx_frames), 6)

    def test_mutable_serializer_storage_detached_before_write_lookup(self):
        class Mutating(SerialBus):
            @property
            def write(bus):
                if bus.pending.kind == "dx":
                    bus.buffers[-1][:] = bytes(12)
                return super().write

        bus = self.t.bus = Mutating(lambda n, raw, req: raw)
        self.assertEqual(self.t.drive().count, 2)
        self.assertEqual(bus.buffers, [bytes(12)] * 18)
        self.assertEqual((bus.dx_frames[0], bus.dx_frames[2]), (FIRST, THIRD))
        self.assertTrue(all(type(raw) is bytes for raw in bus.dx_frames))

    def test_serializer_exception_or_permanent_mismatch(self):
        for fault in (False, True):
            def broken(n, raw, req):
                if n >= 7:
                    if fault:
                        raise ValueError("synthetisch")
                    return bytes(len(raw))
                return raw

            self.t.bus = SerialBus(broken)
            with self.assertRaisesRegex(cli.WireError, "Abschluss-Nulltransfer nicht bestätigt"):
                self.t.drive()
            self.assertEqual((len(self.t.bus.buffers), len(self.t.bus.dx_frames)), (8, 6))


@unittest.skipUnless(LIBRARY.is_file(), "Optionalen Rust-Kern zuerst lokal bauen.")
class Native(unittest.TestCase):
    def test_both_verifiers_independent_and_exact(self):
        native = RustZeroDX()
        for station, frame, width in ((1, FIRST, 2), (3, THIRD, 0)):
            def compare(raw, expected, m=0, s=station, fc=93, w=width):
                self.assertIs(cli._ZeroDX(s, m, fc, w, None).accepts(raw), expected)
                self.assertIs(native(raw, m, s, fc, w), expected)

            compare(frame, True)
            for i in range(len(frame)):
                compare(frame[:i], False)
                for bit in range(8):
                    bad = bytearray(frame)
                    bad[i] ^= 1 << bit
                    compare(bytes(bad), False)
            for other in (frame + b"\0", bytearray(frame), memoryview(frame), None, 1):
                compare(other, False)
            for value in (False, 0.0, -1, 126, 255, 1 << 32):
                compare(frame, False, m=value)
            compare(frame, False, s=station + (1 << 32))
            compare(frame, False, fc=93.0)
            compare(frame, False, w=width + (1 << 32))
            for fc in range(256):
                body = bytes([station, 0, fc]) + bytes(width)
                prefix = frame[:4] if width else frame[:1]
                raw = prefix + body + bytes([sum(body) % 256, 22])
                compare(raw, fc in (93, 109, 125), fc=fc)
        for wrong in (True, 1.0, 0, 2, None, -1):
            with patch.object(native, "_execute", return_value=wrong):
                self.assertFalse(native(FIRST, 0, 1, 93, 2))

    def test_all_words_with_correct_checksum(self):
        native = RustZeroDX()
        plan = cli._ZeroDX(1, 0, 93, 2, None)
        for word in range(65536):
            payload = word.to_bytes(2, "little")
            raw = FIRST[:7] + payload + bytes([(94 + sum(payload)) % 256, 22])
            self.assertIs(plan.accepts(raw), word == 0)
            self.assertIs(native(raw, 0, 1, 93, 2), word == 0)

    def test_all_address_pairs_and_both_layouts(self):
        native = RustZeroDX()
        for master in range(126):
            for station in range(126):
                for width in (0, 2):
                    fields = bytes([station, master, 109])
                    raw = (FIRST[:4] if width else THIRD[:1]) + fields + bytes(width)
                    raw += bytes([sum(fields) % 256, 22])
                    self.assertIs(native(raw, master, station, 109, width), station != master)
                    expected = cli._ZeroDX(station, master, 109, width, None)
                    self.assertIs(expected.accepts(raw), station != master)

    def test_cli_no_driver_write_on_failure_and_stop_deadline_rx_after_check(self):
        t = shadow.ShadowTests()
        t.setUp()
        self.addCleanup(t.doCleanups)
        answer = f"NULLRUN M0 S1 S2 S3 2 {sha256(encode()).hexdigest()[:12]} " + "ab"*8
        execute = RustZeroDX.__call__
        for issue, dx in (("ok", 18), ("refuse", 12), ("error", 12), ("stop", 12),
                          ("late", 12), ("rx", 6), ("closing", 17), ("closing_late", 12)):
            bus = t.bus = FrameBus()
            seen = []

            def check(instance, raw, *args):
                seen.append(raw)
                result = execute(instance, raw, *args)
                if len(seen) == 7:
                    if issue == "refuse":
                        return 1
                    if issue == "error":
                        raise RuntimeError("interner Fehler")
                    if issue == "stop":
                        cli.signal.signal.call_args_list[0].args[1](cli.signal.SIGTERM, None)
                    if issue == "late":
                        bus.now += .301
                    if issue == "rx":
                        bus.rx = b"\xdc"
                if issue == "closing" and len(seen) == 18:
                    return False
                if issue == "closing_late" and len(seen) == 13:
                    bus.now += .601
                return result

            with (self.subTest(issue=issue), TemporaryDirectory() as root,
                  patch.object(cli.shadow_lock, "_ROOT", Path(root)), patch.object(RustZeroDX, "__call__", check)):
                args = [OPTION, "--port", "/synthetic", "--rounds", "2"]
                code, out, err, pins = t.invoke(args, tty=True, answer=answer)
                ok = issue == "ok"
                self.assertEqual((code, pins, bus.closed, len(bus.dx_frames)), (int(not ok), 1, True, dx), err)
                self.assertEqual(bus.link._contended, issue == "rx")
                self.assertEqual(bool(list(Path(root).iterdir())), not ok)
                self.assertEqual("SENTINEL-MISCHLAUF" in out, ok)
                self.assertEqual(" IW=" in out, ok)
                self.assertNotIn("interner Fehler", err)
                self.assertIsNone(bus.link.fdl_check)
                if ok:
                    self.assertEqual(len(seen), 18)
                    self.assertTrue(all(a is b for a, b in zip(seen, bus.dx_frames)))
                elif issue.startswith("closing"):
                    self.assertIn("Abschluss-Nulltransfer nicht bestätigt", err)
                elif issue != "rx":
                    self.assertIn("Beide Abschlussrunden beantwortet", err)
                    self.assertEqual(bus.dx_frames[6][6], 109)

    def test_service_with_all_options_and_cancellation(self):
        for stop in (False, True):
            t = service.ServiceTests()
            t.setUp()
            try:
                before, after = t.bus.before_write, t.bus.before_reply
                t.bus = FrameBus()
                t.bus.before_write, t.bus.before_reply = before, after
                args = [OPTION, "--rust-setup", "--rust-diag-request", "--rust-fdl", "--rust-diagnosis",
                        "--rust-scan", *service.ARGS]
                code, out, err, asks, opens = t.invoke(args=args, command=b"stop\n" if stop else b"stand\n")
                self.assertEqual((code, asks, opens, len(t.bus.dx_frames)), (int(stop), 1, 1, 15 if stop else 18), err)
                self.assertIsInstance(t.bus.link.zero_check, RustZeroDX)
                self.assertIsInstance(t.bus.link.diag_request_check, RustDiagRequest)
                self.assertIsInstance(t.bus.link.setup_check, RustSetup)
                self.assertEqual((len(t.bus.diag_frames), len(t.bus.setup_frames)), (9, 6))
                self.assertEqual("SENTINEL-MISCHLAUF" in out, not stop)
            finally:
                t.doCleanups()
