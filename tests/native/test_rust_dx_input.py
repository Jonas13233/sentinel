"""DX-Empfang am Speicherdoppel, ohne pyprofibus oder serielle Geräte."""

from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import dp_shadow
from sentinel.native.rust_fdl import RustDXInput
from sentinel.native.rust_scan import LIBRARY
from tests.native.test_rust_fdl import FrameBus, packet
from tests.profibus import test_dp_shadow as shadow
from tests.profibus import test_shadow_service as service
from tests.profibus.test_dp_diagnosis import invoke
from tests.profibus.test_dp_profile import encode


FLAG = "--rust-dx-input"


class Options(unittest.TestCase):
    def test_explicit_option_required_and_no_fallback(self):
        with patch("sentinel.native.rust_fdl.ctypes.CDLL", return_value=object()) as load:
            self.assertEqual(invoke(dp_shadow)[0], 0)
            self.assertEqual(invoke(dp_shadow, FLAG, FLAG)[0], 2)
            load.assert_not_called()
            code, _, error = invoke(dp_shadow, FLAG)
            self.assertEqual(code, 1)
            self.assertIn("Rust-DX-Empfang nicht verfügbar", error)
            load.assert_called_once_with(str(LIBRARY))
        with patch("sentinel.native.rust_fdl.RustDXInput", return_value=None):
            self.assertEqual(invoke(dp_shadow, FLAG)[0], 1)


@unittest.skipUnless(LIBRARY.is_file(), "Optionalen Rust-Kern zuerst lokal bauen.")
class Native(unittest.TestCase):
    def test_width_address_and_frame_boundaries(self):
        decode = RustDXInput()
        for master, station in ((0, 125), (125, 0), (3, 5)):
            for data in (bytes(2), b"\xff\xff", bytes(4), b"\xff"*4, b"\x01\x00\x02\x80"):
                raw, _ = packet(data, master=master, station=station)
                self.assertEqual(decode(raw, master, station), data)
                self.assertIsNone(decode(raw, station, master))
                self.assertIsNone(decode(raw + b"\xe5", master, station))
                for i in range(len(raw)):
                    self.assertIsNone(decode(raw[:i], master, station))
                    for bit in range(8):
                        damaged = bytearray(raw)
                        damaged[i] ^= 1 << bit
                        self.assertIsNone(decode(bytes(damaged), master, station))
        for fields in (dict(dae=b"\x3e"), dict(sae=b"\x3c"), dict(dae=b"\x3e", sae=b"\x3c"), dict(fc=9)):
            raw, _ = packet(bytes(4 - len(fields.get("dae", b"")) - len(fields.get("sae", b""))), **fields)
            self.assertEqual(len(raw), 13)
            self.assertEqual(decode._execute(raw, len(raw), 0, 1), 0)
            self.assertIsNone(decode(raw, 0, 1))
        self.assertIsNone(decode(packet(bytes(8), sd=0xa2)[0], 0, 1))
        raw, _ = packet(b"\x01\x80")
        for invalid in (-1, 126, 2**32, True, 0.0):
            self.assertIsNone(decode(raw, invalid, 1))
            self.assertIsNone(decode(raw, 0, invalid))
        self.assertIsNone(decode(raw, 0, 0))
        self.assertIsNone(decode(bytearray(raw), 0, 1))
        for result in (None, True, -1, 0, 1, 4 << 32, (2 << 32) + 65536, 1 << 64):
            with patch.object(decode, "_execute", return_value=result):
                self.assertIsNone(decode(raw, 0, 1))

    def test_only_confirmed_start_and_plan(self):
        t = shadow.ShadowTests()
        t.setUp()
        self.addCleanup(t.doCleanups)
        code, out, err, pins = t.invoke([FLAG])
        self.assertEqual((code, pins), (0, 0), err)
        self.assertIn("Rust-DX-Empfang geladen", out)
        old = f"NULLRUN M0 S1 S2 S3 2 {sha256(encode()).hexdigest()[:12]} " + "ab"*8
        self.assertEqual(t.invoke([FLAG, "--port", "/synthetic", "--rounds", "2"],
                                  tty=True, answer=old)[::3], (1, 0))

    def test_every_round_or_stop_without_unchecked_retry(self):
        t = shadow.ShadowTests()
        t.setUp()
        self.addCleanup(t.doCleanups)
        answer = f"NULLRUN M0 S1 S2 S3 2 {sha256(encode()).hexdigest()[:12]} RUST-DX-IN " + "ab"*8
        execute = RustDXInput.__call__
        for case, count in (("normal", 18), ("initial", 1), ("wrong", 7), ("mutable", 7), ("missing", 7),
                            ("lost", 7), ("error", 7), ("extra", 7), ("stop", 13), ("late", 13),
                            ("width", 13), ("short", 15), ("decoder", 7), ("fcs", 7), ("end", 18)):
            seen = []
            bus = t.bus = FrameBus()

            def alter():
                if case == "short" and bus.dx == 9:
                    bus.rx, bus.frame = packet(bytes(2), station=3)  # S3 hat vier Eingangsbytes
                if bus.dx == 7:
                    if case == "width":
                        bus.rx, bus.frame = packet(bytes(4))  # S1 hat zwei Eingangsbytes
                    if case == "fcs":
                        bus.rx = bus.rx[:-2] + bytes((bus.rx[-2] ^ 1, 22))
                    if case == "decoder":
                        bus.frame.du[0] ^= 1

            def check(instance, raw, master, station):
                data = execute(instance, raw, master, station)
                seen.append((station, data))
                if (case == "initial" and bus.dx == 1) or (case == "end" and bus.dx == 18):
                    return None
                if bus.dx == 7:
                    if case == "wrong":
                        return bytes((data[0] ^ 1, data[1]))
                    if case == "mutable":
                        return bytearray(data)
                    if case == "missing":
                        return None
                    if case == "lost":
                        bus.link._dx_input = None
                    if case == "error":
                        raise RuntimeError("interner Fehler")
                    if case == "extra":
                        bus.rx = b"\xdc"
                    if case == "stop":
                        dp_shadow.signal.signal.call_args_list[0].args[1](dp_shadow.signal.SIGTERM, None)
                    if case == "late":
                        bus.now += .301
                return data

            bus.alter = alter
            args = [FLAG, "--port", "/synthetic", "--rounds", "2"]
            with (self.subTest(case=case), TemporaryDirectory() as root,
                  patch.object(dp_shadow.shadow_lock, "_ROOT", Path(root)), patch.object(RustDXInput, "__call__", check)):
                code, out, err, pins = t.invoke(args, tty=True, answer=answer)
                ok = case == "normal"
                self.assertEqual((code, pins, bus.closed, bus.dx), (int(not ok), 1, True, count), err)
                self.assertTrue(bus.link._scan.stopped_at_zero(0))
                self.assertEqual(bool(list(Path(root).iterdir())), not ok)
                self.assertEqual("SENTINEL-MISCHLAUF" in out, ok)
                self.assertEqual(" IW=" in out, ok)
                self.assertNotIn("interner Fehler", err)
                self.assertTrue(all(not any(r.du) for r in bus.requests if r.kind == "dx"))
                self.assertEqual(bus.link._contended, case not in ("normal", "late", "stop", "width", "short"))
                self.assertEqual(len(seen), count - int(case in ("decoder", "fcs")))
                if ok:
                    self.assertEqual([(a, len(data)) for a, data in seen], [(1, 2), (2, 2), (3, 4)]*6)
                    self.assertIn("berechnet=32768", out)
                if case in ("stop", "late", "width", "short"):
                    self.assertIn("Beide Abschlussrunden beantwortet", err)

    def test_service_combined_and_stop(self):
        for stop in (False, True):
            t = service.ServiceTests()
            t.setUp()
            try:
                before, after = t.bus.before_write, t.bus.before_reply
                t.bus = FrameBus()
                t.bus.before_write, t.bus.before_reply = before, after
                args = [FLAG, "--rust-fdl", "--rust-zero-dx", "--rust-scan", *service.ARGS]
                code, out, err, asks, opens = t.invoke(args=args, command=b"stop\n" if stop else b"stand\n")
                self.assertEqual((code, asks, opens, t.bus.dx), (int(stop), 1, 1, 15 if stop else 18), err)
                self.assertIsInstance(t.bus.link._dx_input, RustDXInput)
                self.assertEqual("SENTINEL-MISCHLAUF" in out, not stop)
            finally:
                t.doCleanups()
