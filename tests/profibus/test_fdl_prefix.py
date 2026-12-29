"""FDL-Fragmente und Antwortfenster am Speicherbus, kein Treiber und keine Geräte."""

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
from tests.profibus.test_dp_profile import encode
from tests.profibus import test_dp_shadow as shadow
from tests.native.test_rust_fdl import DIAG, FrameBus, OPTION, packet


def diagnostic(check):
    bus = FrameBus()
    link = bus.bind(dp_identify._ProfileLink("offline", ProfileScan(encode()).plan))
    link.fdl_check = check
    return bus, link


class Reference(unittest.TestCase):
    def test_old_library_only_rejected_when_requested(self):
        old = SimpleNamespace(sentinel_fdl_reply_v1=SimpleNamespace())
        for entry in (dp_identify, dp_shadow):
            with patch("sentinel.native.rust_fdl.ctypes.CDLL", return_value=old) as load:
                self.assertEqual(replay.invoke(entry)[0], 0)
                load.assert_not_called()
                code, _, err = replay.invoke(entry, OPTION)
                self.assertEqual(code, 1)
                self.assertIn("Rust-FDL-Prüfung nicht verfügbar", err)
                load.assert_called_once()

    def test_short_ack_requires_integer_at_both_size_reads(self):
        t = shadow.ShadowTests()
        t.setUp()
        self.addCleanup(t.doCleanups)
        for at in (1, 2):
            bus = t.bus = FrameBus()
            sizes = iter((1, True) if at == 2 else (True, 1))

            def hook(scan):
                t.link._fdl.FdlTelegram.getSizeFromRaw = lambda data: (
                    next(sizes, 1) if data == b"\xe5" else bus.size(data))

            with self.assertRaises(live_wire.WireError):
                t.drive(hook=hook)
            self.assertEqual((len(bus.requests), bus.dx, t.link._contended), (7, 0, True))


@unittest.skipUnless(LIBRARY.is_file(), "Optionalen Rust-Kern zuerst lokal bauen.")
class Prefix(unittest.TestCase):
    def setUp(self):
        self.check = RustFDL()

    def test_every_length_pair_including_matching_invalid_lengths(self):
        for le in range(256):
            data = bytes((0x68, le))
            self.assertEqual(self.check.prefix(data, -1), 3 <= le <= 249)
            for repeated in range(256):
                raw = data + bytes((repeated,))
                valid = 3 <= le <= 249 and repeated == le
                self.assertEqual(self.check.prefix(raw, FrameBus.size(raw)), valid)
                self.assertFalse(self.check.prefix(raw, 0))
        for sd in range(256):
            raw = bytes((sd,))
            self.assertEqual(self.check.prefix(raw, FrameBus.size(raw)), sd in (16, 104, 162, 229))
            self.assertEqual(self.check.prefix(DIAG[:3] + raw, 17), sd == 104)

    def test_all_cuts_and_one_byte_too_many(self):
        for n in range(247):
            raw, frame = packet(bytes(n))
            for length in range(1, len(raw) + 1):
                prefix = raw[:length]
                self.assertTrue(self.check.prefix(prefix, FrameBus.size(prefix)))
                self.assertFalse(self.check.prefix(prefix, len(raw) + 1))
            self.assertFalse(self.check.prefix(raw + b"\xe5", len(raw)))
            self.assertTrue(self.check(raw, 0, 1, frame))
        # Die Längenprüfung ersetzt nicht die Endprüfung.
        changed = DIAG[:-1] + b"?"
        self.assertTrue(self.check.prefix(changed, 17))
        self.assertFalse(self.check(changed, 0, 1, packet()[1]))

    def test_bad_arguments_and_native_results(self):
        with patch.object(self.check, "_prefix") as call:
            for raw, length in ((None, 1), (b"", 1), (bytes(256), 1), (bytearray(DIAG), 17),
                                (DIAG, 17.0), (b"\xe5", True)):
                self.assertFalse(self.check.prefix(raw, length))
            call.assert_not_called()
            for n in (-2, -1, 0, True, 17.0, 16, 256, None):
                call.return_value = n
                self.assertFalse(self.check.prefix(DIAG, 17))
                if type(n) is int:
                    self.assertFalse(self.check.prefix(DIAG, n))

    def test_every_split_and_single_bytes_with_and_without_rust(self):
        for check in (None, self.check):
            for cut in range(1, len(DIAG) + 1):
                bus, link = diagnostic(check)
                read = bus.read
                bus.read = lambda n: read(min(cut, n))
                with patch.object(live_wire, "monotonic", lambda: bus.now):
                    self.assertEqual(link._diag(1).ident, 23)
                self.assertFalse(link._contended)
                self.assertEqual(len(bus.requests), 1)

    def test_transient_wrong_decoder_length_cannot_extend_or_shorten_window(self):
        for cut in (1, 2, 3, 4, 16, 17):
            for wrong in (0, 1, 255, 17.0, True, None):
                bus, link = diagnostic(self.check)
                read = bus.read
                bus.read = lambda n: read(min(n, cut))
                sizes = []

                def first(raw):
                    self.assertIs(type(raw), bytes)
                    sizes.append(len(raw))
                    return wrong if len(sizes) == 1 else bus.size(raw)

                link._fdl.FdlTelegram.getSizeFromRaw = first
                with patch.object(live_wire, "monotonic", lambda: bus.now):
                    with self.assertRaisesRegex(live_wire.WireError, "FDL-Länge"):
                        link._diag(1)
                    self.assertEqual((sizes, bus.now, link._contended), ([cut], .005, True))
                    with self.assertRaises(live_wire.WireError):
                        link._diag(1)
                self.assertEqual(len(bus.requests), 1)
                self.assertNotIn(1, link._fc)

    def test_prefix_does_not_restart_the_reply_or_guard_clock(self):
        for cut in (1, 2, 3, 16):
            for delta in (-1e-9, 0, 1e-9):
                bus, link = diagnostic(self.check)
                end = live_wire._REPLY + .150

                def read(n):
                    if len(bus.rx) == len(DIAG):
                        bus.now = live_wire._REPLY - 1e-9
                        part, bus.rx = bus.rx[:cut], bus.rx[cut:]
                        return part
                    if not bus.rx:
                        bus.now += .005
                        return b""
                    bus.now = end + delta
                    part, bus.rx = bus.rx, b""
                    return part

                with patch.object(live_wire, "monotonic", lambda: bus.now):
                    bus.read = read
                    if delta < 0:
                        self.assertEqual(link._diag(1).ident, 23)
                    else:
                        with self.assertRaisesRegex(live_wire.WireError, "Antwortfenster"):
                            link._diag(1)
                        self.assertTrue(link._contended)
        bus, link = diagnostic(self.check)
        prefix = self.check.prefix

        def delayed(*args):
            bus.now += .012
            return prefix(*args)

        with patch.object(live_wire, "monotonic", lambda: bus.now), patch.object(self.check, "prefix", delayed):
            self.assertEqual(link._diag(1).ident, 23)
            self.assertAlmostEqual(bus.now, .017)  # Kein neues 10-ms-Fenster nach der Prüfung.

    def test_fragmented_bad_header_stops_at_first_contradiction(self):
        for bad in (b"\x68\x02", b"\x68\xfa", b"\x68\x0b\x0c", b"\x68\x0b\x0b\x10"):
            bus, link = diagnostic(self.check)
            read = bus.read
            bus.read = lambda n: read(1)
            bus.alter = lambda: setattr(bus, "rx", bad + DIAG)
            with patch.object(live_wire, "monotonic", lambda: bus.now):
                with self.assertRaisesRegex(live_wire.WireError, "FDL-Länge nicht durch Rust"):
                    link._diag(1)
                self.assertEqual((bus.rx, bus.now), (DIAG, .005 * len(bad)))
                self.assertTrue(link._contended)
                with self.assertRaises(live_wire.WireError):
                    link._diag(1)
                self.assertEqual(len(bus.requests), 1)

    def test_guard_does_not_wait_for_pending_dx_bytes_after_slow_prefix(self):
        t = shadow.ShadowTests()
        t.setUp()
        self.addCleanup(t.doCleanups)
        bus = t.bus = FrameBus()
        read = bus.read
        bus.read = lambda n: read(1 if bus.dx == 7 else n)
        prefix = self.check.prefix

        def delayed(raw, size):
            if bus.dx == 7:
                bus.now += .012
            return prefix(raw, size)

        with patch.object(self.check, "prefix", delayed), self.assertRaises(live_wire.WireError):
            t.drive(hook=lambda scan: setattr(t.link, "fdl_check", self.check))
        self.assertEqual((bus.dx, len(bus.rx), t.link._contended, bus.closed), (7, 10, True, True))

    def test_stop_during_paused_prefix_prevents_next_identification(self):
        from threading import Event, Thread

        bus, link = diagnostic(self.check)
        arrived, release, stop = Event(), Event(), Event()
        prefix, read = self.check.prefix, bus.read
        bus.read = lambda n: read(1)
        outcome = []

        def paused(raw, size):
            if len(raw) == 1:
                arrived.set()
                if not release.wait(3):
                    raise AssertionError("Freigabe der Testpause fehlt.")
            return prefix(raw, size)

        def run():
            try:
                link.identify(stop.is_set)
            except live_wire._Stop:
                outcome.append("STOP")
            except Exception as exc:
                outcome.append(str(exc))
            finally:
                link.__exit__(None, None, None)

        with patch.object(live_wire, "monotonic", lambda: bus.now), patch.object(self.check, "prefix", paused):
            worker = Thread(target=run)
            worker.start()
            try:
                self.assertTrue(arrived.wait(2))
                stop.set()
                self.assertTrue(worker.is_alive())
                self.assertFalse(bus.closed)
            finally:
                release.set()
                worker.join(3)
            self.assertFalse(worker.is_alive())
            self.assertEqual((outcome, len(bus.requests), bus.closed), (["STOP"], 1, True))

    def test_wrong_or_failed_check_and_stop_during_operation_and_closing(self):
        t = shadow.ShadowTests()
        t.setUp()
        self.addCleanup(t.doCleanups)
        answer = f"NULLRUN M0 S1 S2 S3 2 {sha256(encode()).hexdigest()[:12]} " + "ab"*8
        real = RustFDL.prefix
        for case, at, dx in (("normal", 0, 18), ("failure", 7, 7), ("bad", 13, 13), ("wrong", 18, 18),
                             ("stop", 7, 13), ("late", 7, 13)):
            bus = t.bus = FrameBus()
            calls = []

            def prefix(check, raw, size):
                calls.append((raw, size))
                result = real(check, raw, size)
                if at and at == bus.dx:
                    if case == "failure":
                        raise RuntimeError("interner Fehler")
                    if case == "bad":
                        return 1
                    if case == "wrong":
                        return False
                    if case == "stop":
                        bus.link._scan.stop()
                    if case == "late":
                        bus.now += .301
                return result

            with (self.subTest(case=case), TemporaryDirectory() as root,
                  patch.object(dp_shadow.shadow_lock, "_ROOT", Path(root)), patch.object(RustFDL, "prefix", prefix)):
                code, out, err, pins = t.invoke([OPTION, "--port", "/synthetic", "--rounds", "2"],
                                                tty=True, answer=answer)
                ok = case == "normal"
                self.assertEqual((code, pins, bus.closed, bus.dx), (int(not ok), 1, True, dx), err)
                self.assertEqual(bus.link._scan.mode, "STOP")
                self.assertEqual(bool(list(Path(root).iterdir())), not ok)
                self.assertEqual("SENTINEL-MISCHLAUF" in out, ok)
                self.assertEqual(" IW=" in out, ok)
                self.assertEqual(bus.link._contended, case not in ("normal", "stop", "late"))
                self.assertTrue(all(not any(r.du) for r in bus.requests if r.kind == "dx"))
                self.assertEqual(len(calls), 15 + dx)
                if case in ("stop", "late"):
                    self.assertIn("Beide Abschlussrunden beantwortet", err)
                self.assertNotIn("interner Fehler", err)
