"""FDL-Empfang am Speicherdoppel. Weder pyprofibus noch Adapter oder echte Uhr."""

from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import dp_identify
import dp_shadow
from dp_profile import ProfileScan
from sentinel.profibus import live_wire
from sentinel.native.rust_fdl import RustFDL
from sentinel.native.rust_scan import LIBRARY
from tests.profibus import test_dp_diagnosis as replay
from tests.profibus import test_dp_identify as identify
from tests.profibus.test_dp_profile import encode
from tests.profibus import test_dp_shadow as shadow
from tests.profibus import test_shadow_service as service


OPTION = "--rust-fdl"
DIAG = bytes.fromhex("68 0b 0b 68 80 81 08 3e 3c 00 04 00 ff 00 17 9d 16")


def packet(du=b"", *, sd=0x68, master=0, station=1, dae=b"", sae=b"", fc=8):
    """Erzeugt Antworten aus unabhängigen Sollfeldern, kein Empfangsdecoder."""
    if sd == 0xe5:
        return b"\xe5", SimpleNamespace(sd=sd, da=None, sa=None, fc=None, dae=b"", sae=b"", du=None)
    body = bytes((master | (128 if dae else 0), station | (128 if sae else 0), fc)) + dae + sae + du
    prefix = bytes((sd, len(body), len(body), sd)) if sd == 0x68 else bytes((sd,))
    return (prefix + body + bytes((sum(body) % 256, 22)),
            SimpleNamespace(sd=sd, da=master, sa=station, fc=fc, dae=bytearray(dae), sae=bytearray(sae),
                            du=None if sd == 16 else bytearray(du)))


class FrameBus(shadow.Bus):
    """Rohantwort und Decoder-Double können unabhängig voneinander abweichen."""

    @staticmethod
    def size(raw):
        if raw[0] != 0x68:
            return {0xe5: 1, 0x10: 6, 0xa2: 14, 0xdc: 3}.get(raw[0], -1)
        if len(raw) < 3 or not 3 <= raw[1] <= 249 or raw[1] != raw[2]:
            return -1
        return raw[1] + 6

    def bind(self, link):
        super().bind(link)
        self.link = link
        link._fdl.FdlTelegram.getSizeFromRaw = self.size
        return link

    def write(self, data):
        n = super().write(data)
        if self.rx:
            f = self.frame
            self.rx, self.frame = packet(f.du, sd=229 if f.fc is None else 104,
                                         master=f.da, station=f.sa, fc=f.fc, dae=bytes(f.dae), sae=bytes(f.sae))
            self.alter()
        return n

    def alter(self):
        pass


class Options(unittest.TestCase):
    def test_before_adapter_no_fallback_and_no_fdl_in_historical_copy(self):
        for entry in (dp_identify, dp_shadow):
            with patch("sentinel.native.rust_fdl.ctypes.CDLL", return_value=object()) as load:
                self.assertEqual(replay.invoke(entry)[0], 0)
                load.assert_not_called()
                code, _, err = replay.invoke(entry, OPTION)
                self.assertEqual(code, 1)
                self.assertIn("Rust-FDL-Prüfung nicht verfügbar", err)
                load.assert_called_once_with(str(LIBRARY))
        self.assertEqual(replay.invoke(dp_identify, "--replay", replay.RECORD, OPTION)[0], 2)

    def test_deadline_includes_read_return_and_last_fragment(self):
        for split in (False, True):
            for delta in (-1e-9, 0, .003):
                with self.subTest(split=split, delta=delta):
                    bus = FrameBus()
                    link = bus.bind(dp_identify._ProfileLink("offline", ProfileScan(encode()).plan))
                    end = live_wire._REPLY + (.150 if split else 0)

                    def read(n):
                        if split and len(bus.rx) == len(DIAG):
                            bus.now = .004
                            first, bus.rx = bus.rx[:-1], bus.rx[-1:]
                            return first
                        if bus.now < end - .001:
                            bus.now = end - .001
                            return b""
                        if bus.rx:
                            bus.now = end + delta
                            last, bus.rx = bus.rx, b""
                            return last
                        bus.now += .005
                        return b""

                    bus.read = read
                    with patch.object(live_wire, "monotonic", lambda: bus.now):
                        if delta < 0:
                            self.assertEqual(link._diag(1).ident, 23)
                        else:
                            with self.assertRaisesRegex(live_wire.WireError, "Antwortfenster"):
                                link._diag(1)
                            self.assertTrue(link._contended)
                            with self.assertRaises(live_wire.WireError):
                                link._diag(1)
                        self.assertEqual(len(bus.requests), 1)


@unittest.skipUnless(LIBRARY.is_file(), "Optionalen Rust-Kern zuerst lokal bauen.")
class Native(unittest.TestCase):
    def setUp(self):
        self.check = RustFDL()

    def test_exact_vectors_boundaries_and_lengths(self):
        du = bytes.fromhex("00 04 00 ff 00 17")
        raw, frame = packet(du, dae=b"\x3e", sae=b"\x3c")
        self.assertEqual(raw, DIAG)
        self.assertTrue(self.check(raw, 0, 1, frame))
        for sd in (16, 104, 162, 229):
            raw, frame = packet(du if sd == 162 else b"", sd=sd, master=125, station=0,
                                dae=b"\x3e" if sd == 162 else b"", sae=b"\x3c" if sd == 162 else b"")
            self.assertTrue(self.check(raw, 125, 0, frame))
            for bad in (raw[:-1], raw + raw, raw + b"\xe5", b"\xdc\x00\x01", b"?" + raw, bytes(256)):
                self.assertFalse(self.check(bad, 125, 0, frame))
        for n in range(247):
            raw, frame = packet(bytes(range(n)))
            self.assertTrue(self.check(raw, 0, 1, frame))
            for size in (1, 2, 3, 4, len(raw)-1):
                self.assertFalse(self.check(raw[:size], 0, 1, frame))
        raw, frame = packet(bytes(247))
        self.assertFalse(self.check(raw, 0, 1, frame))
        for dae, sae in ((b"\x80", b""), (b"", b"\x80"), (b"\x80", b"\x01"), (b"\x01", b"\x80")):
            raw, frame = packet(dae=dae, sae=sae)
            self.assertFalse(self.check(raw, 0, 1, frame))

    def test_control_addresses_checksum_and_independent_fields(self):
        for fc in range(256):
            raw, frame = packet(b"\xff\x01", fc=fc)
            self.assertEqual(self.check(raw, 0, 1, frame), fc < 16)
        for master in range(126):
            for station in range(126):
                raw, frame = packet(b"\x00\x80", master=master, station=station)
                self.assertEqual(self.check(raw, master, station, frame), master != station)
                self.assertFalse(self.check(raw, station, master, frame))
        raw, frame = packet(b"\xff\x00", dae=b"\x80\x3e", sae=b"\x81\x82\x3c")
        self.assertTrue(self.check(raw, 0, 1, frame))
        for index in range(len(raw)):
            for bit in range(8):
                bad = bytearray(raw)
                bad[index] ^= 1 << bit
                self.assertFalse(self.check(bytes(bad), 0, 1, frame))
        for name, value in (("da", False), ("sa", True), ("sd", 162), ("fc", 8.0), ("du", b"\xff\x01"),
                            ("dae", b"\x80"), ("sae", b"\x3c"), ("du", None)):
            with patch.object(frame, name, value):
                self.assertFalse(self.check(raw, 0, 1, frame))
        for value in (True, -1, 126, 2**32, 1.0):
            self.assertFalse(self.check(raw, value, 1, frame))
            self.assertFalse(self.check(raw, 0, value, frame))
        self.assertFalse(self.check(bytearray(raw), 0, 1, frame))
        for result in (True, 0, 1 << 32, 0x68080000, 0x680801ff):
            with patch.object(self.check, "_execute", return_value=result):
                self.assertFalse(self.check(raw, 0, 1, frame))

    def test_diagnosis_cli_rejects_changed_decoder_before_second_request(self):
        t = identify.IdentifyTests()
        t.setUp()
        self.addCleanup(t.doCleanups)
        for case in ("match", "changed", "type", "bad_fcs", "snapshot"):
            bus = t.medium = FrameBus()

            def alter():
                if case == "changed":
                    bus.frame.du[-1] = 21
                elif case == "type":
                    bus.frame.fc = 8.0
                elif case == "bad_fcs":
                    bus.rx = bus.rx[:-2] + b"\0\x16"

            bus.alter = alter
            original = dp_identify._ProfileLink._frames

            def frames(link, *args):
                result = original(link, *args)
                if case == "snapshot":
                    bus.frame.du[-1] = 99
                return result

            with patch.object(dp_identify._ProfileLink, "_frames", frames):
                code, out, err, pins, _ = t.invoke([OPTION, "--rust-diagnosis", "--port", "/synthetic"],
                                                  tty=True, answer="DIAGNOSE M0 S1 S2 S3 11223344")
            ok = case in ("match", "snapshot")
            self.assertEqual((code, pins, len(bus.requests)), (0 if ok else 1, 1, 6 if ok else 1), err)
            self.assertEqual("SENTINEL-MISCHDIAG" in out, ok)
            self.assertEqual(bus.link._contended, not ok)
            if case == "type":
                self.assertIn("Ungültiges FDL-Steuerfeld", err)

    def test_valid_fdl_with_wrong_dx_width_still_attempts_shutdown(self):
        t = shadow.ShadowTests()
        t.setUp()
        self.addCleanup(t.doCleanups)
        bus = t.bus = FrameBus()

        def shorten():
            if bus.dx == 7:
                bus.rx, bus.frame = packet(b"\x00")

        bus.alter = shorten
        with self.assertRaisesRegex(live_wire.WireError, "Data_Exchange"):
            t.drive(hook=lambda scan: setattr(t.link, "fdl_check", self.check))
        self.assertEqual(bus.dx, 13)
        self.assertFalse(bus.link._contended)

    def test_cycles_and_shutdown_checked_no_retries_after_contradiction(self):
        t = shadow.ShadowTests()
        t.setUp()
        self.addCleanup(t.doCleanups)
        answer = f"NULLRUN M0 S1 S2 S3 2 {sha256(encode()).hexdigest()[:12]} " + "ab"*8
        execute = RustFDL.__call__
        for case, dx in (("match", 18), ("ack", 0), ("input", 7), ("error", 7), ("extra", 7),
                         ("late", 13), ("stop", 13), ("closing", 18)):
            bus = t.bus = FrameBus()
            seen = []

            def alter():
                if case == "ack" and bus.pending.kind == "prm":
                    bus.rx = b"\xe5\xe5"
                if case == "input" and bus.dx == 7:
                    bus.frame.du[:] = b"\xff\xff"
                if case == "closing" and bus.dx == 18:
                    bus.rx = bus.rx[:-1] + b"\xff"

            def check(instance, raw, *args):
                seen.append(raw)
                result = execute(instance, raw, *args)
                if bus.dx == 7:
                    if case == "error":
                        raise RuntimeError("interner Fehler")
                    if case == "extra":
                        bus.rx = b"\xdc"
                    if case == "late":
                        bus.now += .301
                    if case == "stop":
                        dp_shadow.signal.signal.call_args_list[0].args[1](dp_shadow.signal.SIGTERM, None)
                return result

            bus.alter = alter
            args = [OPTION, "--port", "/synthetic", "--rounds", "2"]
            with (self.subTest(case=case), TemporaryDirectory() as root,
                  patch.object(dp_shadow.shadow_lock, "_ROOT", Path(root)), patch.object(RustFDL, "__call__", check)):
                code, out, err, pins = t.invoke(args, tty=True, answer=answer)
                ok = case == "match"
                self.assertEqual((code, pins, bus.closed, bus.dx), (int(not ok), 1, True, dx), err)
                self.assertEqual(bool(list(Path(root).iterdir())), not ok)
                self.assertEqual("SENTINEL-MISCHLAUF" in out, ok)
                self.assertEqual(" IW=" in out, ok)
                self.assertEqual(bus.link._contended, case not in ("match", "stop", "late"))
                self.assertTrue(all(not any(r.du) for r in bus.requests if r.kind == "dx"))
                if ok:
                    self.assertEqual((len(seen), seen.count(b"\xe5")), (33, 6))
                    self.assertIn("berechnet=32768", out)
                if case in ("stop", "late"):
                    self.assertIn("Beide Abschlussrunden beantwortet", err)
                if case == "error":
                    self.assertIn("Rust-FDL-Prüfung fehlgeschlagen", err)
                    self.assertNotIn("interner Fehler", err)

    def test_service_combined_options_and_stop(self):
        for stop in (False, True):
            t = service.ServiceTests()
            t.setUp()
            try:
                before, after = t.bus.before_write, t.bus.before_reply
                t.bus = FrameBus()
                t.bus.before_write, t.bus.before_reply = before, after
                args = [OPTION, "--rust-diagnosis", "--rust-scan", *service.ARGS]
                code, out, err, asks, opens = t.invoke(args=args, command=b"stop\n" if stop else b"stand\n")
                self.assertEqual((code, asks, opens, t.bus.dx), (int(stop), 1, 1, 15 if stop else 18), err)
                self.assertIsInstance(t.bus.link.fdl_check, RustFDL)
                self.assertEqual("SENTINEL-MISCHLAUF" in out, not stop)
            finally:
                t.doCleanups()
