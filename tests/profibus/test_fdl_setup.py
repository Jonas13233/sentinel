"""Set_Prm und Chk_Cfg am Speichertransport, ohne Port oder echten Treiber."""

from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import dp_shadow as cli
from dp_profile import ProfileScan
from sentinel.native.rust_fdl import RustSetup
from sentinel.native.rust_scan import LIBRARY
from tests.profibus.test_dp_diagnosis import invoke
from tests.profibus.test_dp_profile import encode
from tests.profibus import test_dp_shadow as shadow
from tests.native.test_rust_fdl import FrameBus


OPTION = "--rust-setup"
# Kontrollvektoren der sechs Übergaben in Planreihenfolge, Master 0.
FRAMES = tuple(bytes.fromhex(row) for row in (
    "68 11 11 68 81 80 7d 3d 3e 88 64 01 1e 00 17 00 00 00 00 00 00 1b 16",
    "68 07 07 68 81 80 5d 3e 3e 21 11 0c 16",
    "68 11 11 68 82 80 7d 3d 3e 88 64 01 1e 00 17 00 00 00 00 00 00 1c 16",
    "68 07 07 68 82 80 5d 3e 3e 21 11 0d 16",
    "68 11 11 68 83 80 7d 3d 3e 88 64 01 1e 00 15 00 00 00 00 00 00 1b 16",
    "68 07 07 68 83 80 5d 3e 3e 00 13 ef 16",
))


def changed(frame, offset, data):
    raw = bytearray(frame)
    raw[offset:offset + len(data)] = data
    raw[-2] = sum(raw[4:-2]) % 256
    return bytes(raw)


class Setup(unittest.TestCase):
    def setUp(self):
        self.t = shadow.ShadowTests()
        self.t.setUp()
        self.addCleanup(self.t.doCleanups)

    def test_exact_vectors_and_no_implicit_load(self):
        with patch("sentinel.native.rust_fdl.ctypes.CDLL", return_value=object()) as load:
            self.assertEqual(invoke(cli)[0], 0)
            self.assertEqual(self.t.drive().count, 2)
            load.assert_not_called()
            code, out, err, pins = self.t.invoke([OPTION, "--port", "/synthetic", "--rounds", "2"], tty=True)
            self.assertEqual((code, pins), (1, 0))
            self.assertIn("Rust-Einrichtungsprüfung nicht verfügbar", err)
            self.assertNotIn("SENTINEL-MISCHLAUF", out)
            load.assert_called_once_with(str(LIBRARY))
        self.assertEqual(tuple(self.t.bus.setup_frames), FRAMES)

    def reject(self, index, bad):
        bus = self.t.bus = shadow.Bus()
        serialize = bus.setup_bytes
        bus.setup_bytes = lambda req: bad if len(bus.setup_frames) == index else serialize(req)
        with self.assertRaisesRegex(cli.WireError, "Einrichtungsanforderung"):
            self.t.drive()
        self.assertEqual(tuple(bus.setup_frames), FRAMES[:index])
        self.assertFalse(self.t.link._contended)
        verified = list(range(1, 1 + index // 2))
        self.assertEqual([r.da for r in bus.requests if r.kind == "dx"], verified * 2)
        self.assertEqual(len(bus.dx_frames), 2 * len(verified))

    def test_all_six_positions_and_every_data_byte_with_matching_fcs(self):
        for index, frame in enumerate(FRAMES):
            for i in range(4, len(frame) - 2):
                with self.subTest(index=index, byte=i):
                    self.reject(index, changed(frame, i, bytes([frame[i] ^ 1])))
            self.reject(index, FRAMES[index ^ 1])

    def test_other_valid_fields_are_not_the_plan(self):
        for start, replacement in ((4, b"\x82"), (5, b"\x89"), (6, b"\x5d"),
                                   (9, b"\x80"), (9, b"\x08"), (9, b"\xc8"),
                                   (10, b"\x01\x64"), (13, b"\x00\x15"), (16, b"\x04")):
            self.reject(0, changed(FRAMES[0], start, replacement))
        self.reject(1, changed(FRAMES[1], 9, b"\x00\x13"))
        self.reject(1, changed(FRAMES[1], 9, b"\x11\x21"))
        self.reject(5, changed(FRAMES[5], 9, b"\x21\x11"))
        self.reject(4, changed(FRAMES[4], 13, b"\x00\x17"))

    def test_malformed_and_oversize(self):
        for index in (0, 1):
            frame = FRAMES[index]
            for bad in (None, 23, list(frame), memoryview(frame), frame[:-1], frame * 2, bytes(256),
                        frame[:-2] + b"\0\x16", frame[:-1] + b"\x17"):
                self.reject(index, bad)

    def test_setup_factory_errors_and_metadata_changes_never_reach_write(self):
        for kind in ("prm", "cfg"):
            for issue in ("constructor", "station", "fc"):
                bus = self.t.bus = shadow.Bus()
                request = bus.request

                def make(service, *args, **kwargs):
                    if service == kind and issue == "constructor":
                        raise RuntimeError("interner Fehler")
                    return request(service, *args, **kwargs)

                def serialize(req):
                    raw = shadow.Bus.setup_bytes(req)
                    if req.kind == kind:
                        if issue == "station":
                            req.da = True
                        else:
                            req.fc = float(req.fc)
                    return raw

                bus.request, bus.setup_bytes = make, serialize
                with self.subTest(kind=kind, issue=issue), self.assertRaises(cli.WireError) as error:
                    self.t.drive()
                self.assertIn("Einrichtung fehlgeschlagen", str(error.exception))
                self.assertNotIn("interner Fehler", str(error.exception))
                if issue != "constructor":
                    self.assertIn("Widersprüchlicher", str(error.exception))
                self.assertEqual(tuple(bus.setup_frames), FRAMES[:int(kind == "cfg")])
                self.assertEqual(bus.dx, 0)
                self.assertFalse(self.t.link._contended)

    def test_missing_ack_does_not_advance_fc_or_suppress_permitted_shutdown(self):
        for kind in ("prm", "cfg"):
            bus = self.t.bus = shadow.Bus()
            at_timeout = []

            def drop(req):
                if req.da == 2 and req.kind == kind:
                    bus.fail_ack = True

            def observe(scan):
                finish = self.t.link._finish

                def closing(uncertain):
                    at_timeout.append(self.t.link._fc.get(2))
                    return finish(uncertain)

                self.t.link._finish = closing

            bus.before_reply = drop
            with self.assertRaisesRegex(cli.WireError, "S2: Kurzquittung fehlt"):
                self.t.drive(hook=observe)
            self.assertEqual(at_timeout, [125 if kind == "prm" else 93])
            self.assertEqual(tuple(bus.setup_frames), FRAMES[:3 if kind == "prm" else 4])
            self.assertEqual([r.da for r in bus.requests if r.kind == "dx"], [1, 1])
            self.assertFalse(self.t.link._contended)

    def test_serializer_fault_keeps_lock_and_reports_no_completed_setup(self):
        bus = self.t.bus

        def broken(req):
            raise RuntimeError("interner Fehler")

        bus.setup_bytes = broken
        code, _, err = self.t.confirmed()
        self.assertEqual((code, bus.setup_frames, bus.dx), (1, [], 0))
        self.assertIn("Set_Prm nicht serialisierbar", err)
        self.assertNotIn("Parametrierung begonnen", err)
        self.assertNotIn("interner Fehler", err)
        self.assertTrue((self.t.root / cli.shadow_lock._NAME).is_file())

    def test_short_ack_requires_one_real_e5_and_consistent_fields(self):
        for issue in ("zeros", "extra", "type", "address", "control", "data", "other"):
            bus = self.t.bus = shadow.Bus()
            write = bus.write

            def alter(raw):
                n = write(raw)
                if bus.pending.kind == "cfg" and bus.pending.da == 2:
                    if issue == "zeros":
                        bus.rx = bytes(8)
                    if issue == "extra":
                        bus.rx += b"\xe5"
                    if issue == "type":
                        bus.frame.sd = 229.0
                    if issue == "address":
                        bus.frame.da = 0
                    if issue == "control":
                        bus.frame.da, bus.frame.sa, bus.frame.fc = 0, 2, 8
                    if issue == "data":
                        bus.frame.du = b"\0"
                    if issue == "other":
                        bus.frame.sd = 104
                return n

            bus.write = alter
            with self.subTest(issue=issue), self.assertRaisesRegex(cli.WireError, "nicht exklusiv"):
                self.t.drive()
            self.assertTrue(self.t.link._contended)
            self.assertEqual((len(bus.setup_frames), bus.dx, len(bus.diag_frames)), (4, 0, 7))

    def test_deadline_includes_each_stop_query_before_handoff(self):
        def attempt(delay_at):
            bus = self.t.bus = shadow.Bus()
            checks = []

            def cancel():
                checks.append(True)
                if len(checks) == delay_at:
                    bus.now = self.t.link._deadline / 1e9
                return False

            def intercept(req):
                if req.kind == "prm" and req.da == 1:
                    self.t.link._cancel = cancel

            bus.before_write = intercept
            # Zähle nur bis zur ersten Übergabe von Set_Prm.
            bus.before_reply = lambda req: setattr(self.t.link, "_cancel", lambda: False)
            if delay_at is None:
                self.t.drive()
                return len(checks)
            with self.assertRaisesRegex(cli.WireError, "Zeitgrenze"):
                self.t.drive()
            self.assertEqual(bus.setup_frames, [])

        count = attempt(None)
        self.assertGreater(count, 0)
        for i in range(1, count + 1):
            attempt(i)

    def test_stop_and_rx_during_time_check_before_write(self):
        for fault in ("stop", "rx"):
            bus = self.t.bus = shadow.Bus()
            checks = []

            def clock():
                if len(bus.requests) == 6 and bus.pending.kind == "prm":
                    checks.append(True)
                    if len(checks) == 3:
                        if fault == "stop":
                            bus.cancel = True
                        else:
                            bus.rx = b"x"
                return round(bus.now * 1e9)

            with patch.object(cli, "monotonic_ns", clock), self.assertRaises(cli.WireError):
                self.t.drive()
            self.assertGreaterEqual(len(checks), 3)
            self.assertEqual(self.t.link._contended, fault == "rx")
            self.assertEqual((bus.setup_frames, bus.dx), ([], 0))


@unittest.skipUnless(LIBRARY.is_file(), "Optionalen Rust-Kern zuerst lokal bauen.")
class Native(unittest.TestCase):
    def setUp(self):
        self.native = RustSetup()
        self.layout = dict(ProfileScan(encode()).plan.stations)

    def compare(self, raw, expected, s=1, m=0, fc=125, sap=61, layout=None):
        layout = self.layout[1] if layout is None else layout
        self.assertIs(cli._SetupRequest(s, m, fc, sap, layout, None).accepts(raw), expected)
        self.assertIs(self.native(raw, m, s, fc, sap, layout.ident), expected)

    def test_both_verifiers_match_fixed_vectors_and_reject_all_single_bit_errors(self):
        for i, frame in enumerate(FRAMES):
            s = 1 + i // 2
            fields = dict(s=s, fc=93 if i % 2 else 125, sap=61 + i % 2, layout=self.layout[s])
            self.compare(frame, True, **fields)
            for k in range(len(frame)):
                self.compare(frame[:k], False, **fields)
                for bit in range(8):
                    raw = bytearray(frame)
                    raw[k] ^= 1 << bit
                    self.compare(bytes(raw), False, **fields)

    def test_exhaustive_watchdog_ident_and_config(self):
        for word in range(65536):
            data = word.to_bytes(2, "big")
            self.compare(changed(FRAMES[0], 10, data), word == 0x6401)
            self.compare(changed(FRAMES[0], 13, data), word == 23)
            self.compare(changed(FRAMES[1], 9, data), word == 0x2111, fc=93, sap=62)
            self.compare(changed(FRAMES[5], 9, data), word == 0x0013, s=3, fc=93, sap=62, layout=self.layout[3])

    def test_addresses_service_control_and_native_types(self):
        for master in range(126):
            for station in range(126):
                raw = changed(FRAMES[0], 4, bytes([128 | station, 128 | master]))
                self.compare(raw, station != master, s=station, m=master)
        for v in range(256):
            data = bytes([v])
            self.compare(changed(FRAMES[0], 6, data), v in (93, 109, 125), fc=v)
            self.compare(changed(FRAMES[0], 7, data), v == 61, sap=v)
            self.compare(changed(FRAMES[0], 9, data), v == 136)
        for field in ("m", "s", "fc", "sap"):
            for bad in (True, 1.0, -1, 1 << 32):
                self.compare(FRAMES[0], False, **{field: bad})
        for bad in (23.0, 65559, 0, True):
            self.compare(FRAMES[0], False, layout=self.layout[1]._replace(ident=bad))
        for raw in (None, bytearray(FRAMES[0]), memoryview(FRAMES[0]), bytes(256)):
            self.compare(raw, False)
        for ret in (0, -1, None, 2, True, 1.0):
            with patch.object(self.native, "_execute", return_value=ret):
                self.assertFalse(self.native(FRAMES[0], 0, 1, 125, 61, 23))

    def test_cli_immutable_buffers_or_failure_at_second_station(self):
        t = shadow.ShadowTests()
        t.setUp()
        self.addCleanup(t.doCleanups)
        execute = RustSetup.__call__
        answer = "NULLRUN M0 S1 S2 S3 2 " + sha256(encode()).hexdigest()[:12] + " " + "ab"*8
        for issue in ("ok", "reject", "error", "rx", "late", "stop"):
            bus = t.bus = FrameBus()
            buffers, seen = [], []

            def capture(req):
                buffers.append(shadow.Bus.setup_bytes(req))
                return buffers[-1]

            def check(instance, raw, *args):
                seen.append(raw)
                result = execute(instance, raw, *args)
                buffers[-1][:] = bytes(25)
                if len(seen) == 4:
                    if issue == "reject":
                        return 1
                    if issue == "error":
                        raise RuntimeError("interner Fehler")
                    if issue == "rx":
                        bus.rx = b"x"
                    if issue == "late":
                        bus.now += .301
                    if issue == "stop":
                        cli.signal.signal.call_args_list[0].args[1](cli.signal.SIGTERM, None)
                return result

            bus.setup_bytes = capture
            with (self.subTest(issue=issue), TemporaryDirectory() as root,
                  patch.object(cli.shadow_lock, "_ROOT", Path(root)), patch.object(RustSetup, "__call__", check)):
                args = [OPTION, "--port", "/synthetic", "--rounds", "2"]
                code, out, err, pins = t.invoke(args, tty=True, answer=answer)
                ok = issue == "ok"
                self.assertEqual((code, pins, bus.closed), (int(not ok), 1, True), err)
                self.assertEqual(tuple(bus.setup_frames), FRAMES if ok else FRAMES[:3])
                self.assertTrue(all(a is b for a, b in zip(seen, bus.setup_frames)))
                self.assertEqual(len(seen), 6 if ok else 4)
                self.assertEqual(bus.link._contended, issue == "rx")
                self.assertEqual(bus.dx, 18 if ok else 0 if issue == "rx" else 2)
                if not ok and issue != "rx":
                    self.assertEqual([r.da for r in bus.requests if r.kind == "dx"], [1, 1])
                self.assertEqual(bool(list(Path(root).iterdir())), not ok)
                self.assertEqual("SENTINEL-MISCHLAUF" in out, ok)
                self.assertEqual(" IW=" in out, ok)
                self.assertNotIn("interner Fehler", err)
                self.assertIsNone(bus.link.fdl_check)
