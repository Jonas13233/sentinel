"""Einrichtungsplan gegen den Speicher-Codec, ohne reale Schnittstelle."""

from types import SimpleNamespace
import unittest
from unittest.mock import patch

import dp_shadow as cli
from dp_profile import _COMBINED, _INPUTS
from sentinel.native.rust_fdl import RustSetup, RustSetupPlan
from sentinel.native.rust_scan import LIBRARY
from tests.profibus import test_dp_shadow as shadow, test_shadow_service as service
from tests.profibus.test_dp_diagnosis import invoke
from tests.profibus.test_dp_profile import encode
from tests.profibus.test_fdl_plan import ARGS, PREFIX, ByteBus


OPTION = "--rust-setup-plan"
ANSWER = PREFIX + "RUST-SETUP " + "ab"*8


class SetupBus(ByteBus):
    """Beide Wege am Schreibaufruf auswerten, nicht anhand des Codec-Objekts."""

    def write(self, data):
        if len(data) in (23, 13):
            self.pending = SimpleNamespace(da=data[4] & 127, master=data[5] & 127, fc=data[6],
                                           kind={61: "prm", 62: "cfg"}[data[7]], du=None)
        return super().write(data)


class OnlyPlan(SetupBus):
    def request(self, kind, *args):
        if kind in ("prm", "cfg"):
            raise AssertionError("Kein Rückfall auf den bisherigen Einrichtungs-Codec.")
        return super().request(kind, *args)


def reference(bus, master, station, ident):
    prm = bus.request("prm", station, master)
    prm.fc, prm.stationStatus, prm.identNumber = 125, 136, ident
    prm.wdFact1, prm.wdFact2, prm.minTSDR = 100, 1, 30
    prm.addUserPrmData(bytes(5))
    cfg = bus.request("cfg", station, master)
    cfg.fc = 93
    for value in ((33, 17) if ident == 23 else (0, 19)):
        cfg.addCfgDataElement(value)
    return bytes(prm.toFdlTelegram().getRawData() + cfg.toFdlTelegram().getRawData())


class Options(unittest.TestCase):
    def test_explicit_option_missing_symbol_and_duplicate(self):
        with patch("sentinel.native.rust_fdl.ctypes.CDLL", return_value=object()) as load:
            self.assertEqual(invoke(cli)[0], 0)
            self.assertEqual(invoke(cli, OPTION, OPTION)[0], 2)
            load.assert_not_called()
            code, out, err = invoke(cli, OPTION)
            self.assertEqual(code, 1)
            self.assertIn("Rust-Einrichtungsplan nicht verfügbar", err)
            self.assertNotIn("vorbereitet und geprüft", out)
            load.assert_called_once_with(str(LIBRARY))

    def test_broken_last_pair_before_confirmation(self):
        t = shadow.ShadowTests()
        t.setUp()
        self.addCleanup(t.doCleanups)
        good = reference(t.bus, 0, 3, 21)
        for value in (None, 36, good[:-1], good + b"0", bytearray(good), OSError("intern"),
                      good[:-1] + b"0", reference(t.bus, 0, 2, 21), reference(t.bus, 0, 3, 23)):
            def bad(m, a, ident):
                if a != 3:
                    return reference(t.bus, m, a, ident)
                if isinstance(value, Exception):
                    raise value
                return value

            with (self.subTest(value=value), patch("sentinel.native.rust_fdl.RustSetupPlan", return_value=bad),
                  patch.object(cli.shadow_lock, "check_available", side_effect=AssertionError)):
                code, out, err, pins = t.invoke([OPTION, *ARGS], tty=True, answer=ANSWER)
                self.assertEqual((code, pins), (1, 0), err)
                self.assertIn("Rust-Einrichtungsplan", err)
                self.assertNotIn("intern", err)
                self.assertNotIn("SENTINEL-MISCHLAUF", out)
                self.assertFalse(list(t.root.iterdir()))


@unittest.skipUnless(LIBRARY.is_file(), "Rust-Bibliothek lokal bauen")
class Native(unittest.TestCase):
    def setUp(self):
        self.encoder = RustSetupPlan()
        self.check = RustSetup()

    def test_all_addresses_against_codec_and_both_verifiers(self):
        bus = shadow.Bus()
        count = 0
        for m in range(126):
            for a in range(126):
                if m == a:
                    with self.assertRaises(ValueError):
                        self.encoder(m, a, 21)
                    continue
                for layout in (_COMBINED, _INPUTS):
                    raw = self.encoder(m, a, layout.ident)
                    self.assertIs(type(raw), bytes)
                    self.assertEqual(raw, reference(bus, m, a, layout.ident))
                    for dsap, fc, frame in ((61, 125, raw[:23]), (62, 93, raw[23:])):
                        request = cli._SetupRequest(a, m, fc, dsap, layout, self.check)
                        self.assertIs(request.accepts(frame), True)
                        count += 1
        self.assertEqual(count, 63000)

    def test_no_truncation_or_unconfirmed_length(self):
        with patch.object(self.encoder, "_execute") as execute:
            for bad in (False, 1.0, -1, 126, 256, 1 << 32):
                for args in ((bad, 1, 21), (1, bad, 23), (0, 1, bad)):
                    with self.assertRaises(ValueError):
                        self.encoder(*args)
            for ident in (22, 23.0, (1 << 32) + 21):
                with self.assertRaises(ValueError):
                    self.encoder(0, 1, ident)
            execute.assert_not_called()
            for execute.return_value in (None, True, 36.0, 0, 35, 37):
                with self.assertRaises(ValueError):
                    self.encoder(0, 1, 23)

    def test_immutable_complete_plan(self):
        code, out, err = invoke(cli, OPTION, "--rust-setup")
        self.assertEqual(code, 0, err)
        self.assertIn("6 Aufträge vorbereitet und geprüft", out)
        self.assertIn("Kein Adapter geöffnet", out)
        for count in range(1, 33):
            stations = [{"address": a, "ident": 23 if a % 2 else 21} for a in range(count, 0, -1)]
            plan = cli.ProfileScan(encode(stations=stations, program="S1.Q0 := S1.I0;")).plan
            frames = cli._prepare_setup(plan, self.encoder, self.check)
            self.assertEqual(list(frames), [(a, d, f) for a in plan.addresses for d, f in ((61, 125), (62, 93))])
            with self.assertRaises(TypeError):
                frames[1, 61, 125] = b""

    def test_each_payload_byte_including_repaired_checksums(self):
        plan = cli.ProfileScan(encode()).plan
        for index in range(36):
            def corrupt(m, a, ident):
                block = bytearray(self.encoder(m, a, ident))
                block[index] ^= 1
                for start, end in ((4, 21), (27, 34)):
                    if start <= index < end:
                        block[end] = sum(block[start:end]) % 256
                return bytes(block)

            with self.subTest(index=index), self.assertRaises(cli.WireError):
                cli._prepare_setup(plan, corrupt)

    def test_only_new_confirmation_and_identical_requests(self):
        t = shadow.ShadowTests()
        t.setUp()
        self.addCleanup(t.doCleanups)
        code, _, err, pins = t.invoke([OPTION, *ARGS], tty=True, answer=PREFIX + "ab"*8)
        self.assertEqual((code, pins, t.bus.requests, list(t.root.iterdir())), (1, 0, [], []), err)
        results = []
        for bus, args, key in ((SetupBus(), ARGS, PREFIX + "ab"*8), (OnlyPlan(), [OPTION, *ARGS], ANSWER)):
            t.bus = bus
            code, out, err, pins = t.invoke(args, tty=True, answer=key)
            self.assertEqual((code, pins, bus.closed, bus.dx), (0, 1, True, 18), err)
            self.assertIn("SENTINEL-MISCHLAUF", out)
            results.append(([(r.kind, r.da, r.fc) for r in bus.requests],
                            bus.diag_frames, bus.setup_frames, bus.dx_frames))
        self.assertEqual(results[0], results[1])
        self.assertEqual([x.hex() for x in bus.setup_frames], [
            "6811116881807d3d3e8864011e00170000000000001b16", "6807076881805d3e3e21110c16",
            "6811116882807d3d3e8864011e00170000000000001c16", "6807076882805d3e3e21110d16",
            "6811116883807d3d3e8864011e00150000000000001b16", "6807076883805d3e3e0013ef16"])
        for station in (1, 2, 3):
            self.assertEqual([r.fc for r in bus.requests if r.da == station],
                             [109, 93, 125, 93, 125, 93, 125, 93, 125, 109, 93])

    def test_missing_or_ambiguous_sc(self):
        for kind in ("prm", "cfg"):
            for extra in (False, True):
                with self.subTest(kind=kind, extra=extra):
                    self.failed_ack(kind, extra)

    def failed_ack(self, kind, extra):
        t = shadow.ShadowTests()
        t.setUp()
        try:
            bus = t.bus = OnlyPlan()
            bus.before_reply = lambda req: setattr(bus, "fail_ack", not extra and req.da == 2 and req.kind == kind)

            def alter():
                if extra and bus.pending.da == 2 and bus.pending.kind == kind:
                    bus.rx += b"\xe5"

            bus.alter = alter
            before_shutdown = []
            shutdown = cli._ShadowLink._shutdown

            def observe(link, uncertain, trace):
                # Die Abschlussversuche beginnen absichtlich mit einem leeren FC-Speicher.
                before_shutdown.append(link._fc.copy())
                return shutdown(link, uncertain, trace)

            with patch.object(cli._ShadowLink, "_shutdown", observe):
                code, out, err, pins = t.invoke([OPTION, *ARGS], tty=True, answer=ANSWER)
            self.assertEqual((code, pins, bus.closed), (1, 1, True), err)
            self.assertEqual(bus.link._contended, extra)
            self.assertEqual(before_shutdown[0][2], 125 if kind == "prm" else 93)
            self.assertEqual(len(bus.setup_frames), 3 if kind == "prm" else 4)
            self.assertEqual([r.da for r in bus.requests if r.kind == "dx"], [] if extra else [1, 1])
            self.assertNotIn("SENTINEL-MISCHLAUF", out)
            self.assertTrue((t.root / cli.shadow_lock._NAME).is_file())
        finally:
            t.doCleanups()

    def test_prepared_frames_still_guarded_at_handoff(self):
        for dsap in (61, 62):
            for issue in ("stop", "late", "swap", "fc", "verify"):
                with self.subTest(dsap=dsap, issue=issue):
                    self.failed_handoff(dsap, issue)

    def failed_handoff(self, dsap, issue):
        t = shadow.ShadowTests()
        t.setUp()
        try:
            bus = t.bus = OnlyPlan()
            original = cli._PlannedService.getRawData
            check = RustSetup.__call__
            calls = []

            def select(request):
                if request._dsap != dsap:
                    return original(request)
                if issue == "fc":
                    request.fc = 109
                if issue == "swap":
                    pair = self.encoder(0, 2, 23)
                    return pair[:23] if dsap == 61 else pair[23:]
                return original(request)

            def verify(instance, raw, *args):
                calls.append(raw)
                if len(calls) == 7 + (dsap == 62):
                    if issue == "late":
                        bus.now += 4
                    if issue == "stop":
                        bus.link._cancel = lambda: True
                    if issue == "verify":
                        return False
                return check(instance, raw, *args)

            with patch.object(cli._PlannedService, "getRawData", select), patch.object(RustSetup, "__call__", verify):
                code, out, err, pins = t.invoke([OPTION, "--rust-setup", *ARGS], tty=True, answer=ANSWER)
            before = 6 + (dsap == 62)
            self.assertEqual((code, pins, bus.closed, len(bus.requests)), (1, 1, True, before), err)
            self.assertEqual([r.kind for r in bus.requests[6:]], ["prm"] if dsap == 62 else [])
            self.assertEqual(len(calls), before + (issue not in ("fc", "swap")))
            self.assertNotIn("SENTINEL-MISCHLAUF", out)
            self.assertTrue((t.root / cli.shadow_lock._NAME).is_file())
        finally:
            t.doCleanups()

    def test_service_both_plans_and_all_verifiers(self):
        for stop in (False, True):
            t = service.ServiceTests()
            t.setUp()
            try:
                t.path = service.export_words(t.path.parent)
                owner = t.bus.before_reply
                t.bus = OnlyPlan()
                t.bus.before_reply = owner
                original = cli._PlannedDX.getRawData
                checks = []
                verify = RustSetup.__call__

                def ready(request):
                    t.before_write(SimpleNamespace(kind="dx"))
                    return original(request)

                def checked(instance, raw, *args):
                    checks.append(raw)
                    return verify(instance, raw, *args)

                args = [OPTION, "--rust-dx-plan", "--rust-zero-dx", "--rust-setup", "--rust-fdl",
                        "--rust-diag-request", "--rust-diagnosis", "--rust-scan",
                        "--runden-pruefsumme", *service.ARGS]
                with (patch.object(cli._PlannedDX, "getRawData", ready), patch.object(RustSetup, "__call__", checked)):
                    result = t.invoke(args=args, package=True, command=b"stop\n" if stop else b"stand\n")
                code, out, err, asks, pins = result
                self.assertEqual((code, asks, pins, t.bus.dx), (int(stop), 1, 1, 15 if stop else 18), err)
                self.assertEqual(checks, t.bus.setup_frames * 2)
                self.assertTrue(t.bus.link._scan.native_inputs)
                self.assertEqual("SENTINEL-MISCHLAUF 2" in out, not stop)
                self.assertEqual((t.path.parent / cli.shadow_lock._NAME).exists(), stop)
            finally:
                t.doCleanups()
