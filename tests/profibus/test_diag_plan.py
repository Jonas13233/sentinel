"""Vorbereitete Slave_Diag im Mischprofil. Nur synthetische Rahmen und Speicherbus."""

from types import SimpleNamespace
import unittest
from unittest.mock import patch

import dp_identify
import dp_shadow as cli
from sentinel.native.rust_fdl import RustDiagPlan, RustDiagRequest
from sentinel.native.rust_scan import LIBRARY
from tests.profibus import test_dp_shadow as shadow, test_shadow_service as service
from tests.profibus.test_dp_diagnosis import invoke
from tests.profibus.test_dp_profile import encode
from tests.profibus.test_fdl_plan import ARGS, PREFIX
from tests.profibus.test_setup_plan import SetupBus


OPTION = "--rust-diag-plan"
ALL = [OPTION, "--rust-setup-plan", "--rust-dx-plan"]
CONTROLS = (109, 93, 125)


def reference(bus, master, station):
    block = bytearray()
    for control in CONTROLS:
        q = bus.request("diag", station, master)
        q.fc = control
        block.extend(q.toFdlTelegram().getRawData())
    return bytes(block)


class PlanBus(SetupBus):
    """Alle Aufträge aus der Schreibübergabe ablesen, ohne vorbereitenden Codec."""

    def write(self, data):
        if len(data) == 11 and data[4] >= 128:
            self.pending = SimpleNamespace(da=data[4] & 127, master=data[5] & 127,
                                           kind="diag", fc=data[6], du=None)
        return super().write(data)


class OnlyPlans(PlanBus):
    def request(self, kind, *args):
        raise AssertionError(f"Unerwarteter Codec-Aufruf für {kind}.")


class Admission(unittest.TestCase):
    def test_explicit_and_mixed_only(self):
        with patch("sentinel.native.rust_fdl.ctypes.CDLL", return_value=object()) as load:
            self.assertEqual(invoke(cli)[0], 0)
            self.assertEqual(invoke(cli, OPTION, OPTION)[0], 2)
            self.assertEqual(invoke(dp_identify, OPTION)[0], 2)
            load.assert_not_called()
            code, out, err = invoke(cli, OPTION)
            self.assertEqual(code, 1)
            self.assertIn("Rust-Diagnoseplan nicht verfügbar", err)
            self.assertNotIn("vorbereitet und geprüft", out)
            load.assert_called_once_with(str(LIBRARY))

    def test_broken_last_station_prevents_confirmation(self):
        t = service.ServiceTests()
        t.setUp()
        self.addCleanup(t.doCleanups)
        block = reference(t.bus, 0, 3)
        for bad in (None, 33, block[:-1], block + b"0", bytearray(block), OSError("intern"),
                    block[:-1] + b"0", reference(t.bus, 1, 3), reference(t.bus, 0, 2)):
            def broken(master, station):
                if station != 3:
                    return reference(t.bus, master, station)
                if isinstance(bad, Exception):
                    raise bad
                return bad

            with self.subTest(bad=bad), patch("sentinel.native.rust_fdl.RustDiagPlan", return_value=broken):
                code, out, err, asks, pins = t.invoke(args=[OPTION, *service.ARGS])
                self.assertEqual((code, asks, pins), (1, 0, 0), err)
                self.assertIn("Rust-Diagnoseplan", err)
                self.assertNotIn("intern", err)
                self.assertNotIn("vorbereitet und geprüft", out)
                self.assertFalse((t.path.parent / cli.shadow_lock._NAME).exists())


@unittest.skipUnless(LIBRARY.is_file(), "Rust-Bibliothek lokal bauen")
class Native(unittest.TestCase):
    def setUp(self):
        self.encoder = RustDiagPlan()
        self.check = RustDiagRequest()

    def test_every_master_station_and_control(self):
        bus = shadow.Bus()
        count = 0
        for m in range(126):
            for a in range(126):
                if m == a:
                    with self.assertRaises(ValueError):
                        self.encoder(m, a)
                    continue
                block = self.encoder(m, a)
                self.assertIs(type(block), bytes)
                self.assertEqual(block, reference(bus, m, a))
                for i, fc in enumerate(CONTROLS):
                    req = cli._DiagRequest(a, m, fc, self.check)
                    self.assertIs(req.accepts(block[11*i:11*(i+1)]), True)
                    count += 1
        self.assertEqual(count, 47250)

    def test_no_truncation_or_wrong_length(self):
        with patch.object(self.encoder, "_execute") as execute:
            for bad in (False, 1.0, -1, 126, 256, 1 << 32):
                for args in ((bad, 1), (1, bad)):
                    with self.assertRaises(ValueError):
                        self.encoder(*args)
            execute.assert_not_called()
            for execute.return_value in (None, True, 33.0, 0, 32, 34):
                with self.assertRaises(ValueError):
                    self.encoder(0, 1)

    def test_all_variants_bound_and_immutable(self):
        code, out, err = invoke(cli, *ALL, "--rust-diag-request")
        self.assertEqual(code, 0, err)
        self.assertIn("9 Anfragen vorbereitet und geprüft", out)
        self.assertIn("Kein Adapter geöffnet", out)
        for count in range(1, 33):
            stations = [{"address": a, "ident": 23 if a % 2 else 21} for a in range(count, 0, -1)]
            plan = cli.ProfileScan(encode(stations=stations, program="S1.Q0 := S1.I0;")).plan
            frames = cli._prepare_diag(plan, self.encoder, self.check)
            self.assertEqual(list(frames), [(a, 60, fc) for a in plan.addresses for fc in CONTROLS])
            with self.assertRaises(TypeError):
                frames[1, 60, 109] = b""

    def test_each_byte_including_repaired_checksums(self):
        plan = cli.ProfileScan(encode()).plan
        for index in range(33):
            def corrupt(m, a):
                block = bytearray(self.encoder(m, a))
                block[index] ^= 1
                start = index // 11 * 11
                if 4 <= index - start < 9:
                    block[start + 9] = sum(block[start + 4:start + 9]) % 256
                return bytes(block)

            with self.subTest(index=index), self.assertRaises(cli.WireError):
                cli._prepare_diag(plan, corrupt)

    def attempt(self, bus, args=ALL, *, ok=False):
        t = shadow.ShadowTests()
        t.setUp()
        try:
            t.bus = bus
            keys = {OPTION: "RUST-DIAG", "--rust-setup-plan": "RUST-SETUP", "--rust-dx-plan": "RUST-DX"}
            answer = PREFIX + "".join(v + " " for k, v in keys.items() if k in args) + "ab"*8
            before = []
            shutdown = cli._ShadowLink._shutdown

            def observe(link, uncertain, trace):
                before.append(link._fc.copy())
                return shutdown(link, uncertain, trace)

            with patch.object(cli._ShadowLink, "_shutdown", observe):
                code, out, err, pins = t.invoke([*args, *ARGS], tty=True, answer=answer)
            self.assertEqual((code, pins, bus.closed), (int(not ok), 1, True), err)
            self.assertEqual("SENTINEL-MISCHLAUF" in out, ok)
            self.assertEqual((t.root / cli.shadow_lock._NAME).exists(), not ok)
            return before[0], err
        finally:
            t.doCleanups()

    def test_same_writes_with_diagnosis_only_or_all_three_plans(self):
        baseline = PlanBus()
        self.attempt(baseline, [], ok=True)
        self.assertEqual([x.hex() for x in baseline.diag_frames], [
            "6805056881806d3c3ee816", "6805056882806d3c3ee916", "6805056883806d3c3eea16",
            "6805056881805d3c3ed816", "6805056882805d3c3ed916", "6805056883805d3c3eda16",
            "6805056881807d3c3ef816", "6805056882807d3c3ef916", "6805056883807d3c3efa16"])
        for bus, args in ((PlanBus(), [OPTION]), (OnlyPlans(), ALL)):
            self.attempt(bus, args, ok=True)
            self.assertEqual(bus.diag_frames, baseline.diag_frames)
            self.assertEqual(bus.setup_frames, baseline.setup_frames)
            self.assertEqual(bus.dx_frames, baseline.dx_frames)
            self.assertEqual([(r.kind, r.da, r.fc) for r in bus.requests],
                             [(r.kind, r.da, r.fc) for r in baseline.requests])
            self.assertEqual((len(bus.requests), bus.dx), (33, 18))

    def test_missing_reply_does_not_advance_fc_or_repeat(self):
        for drop in range(1, 10):
            def lost():
                if bus.pending.kind == "diag" and len(bus.diag_frames) == drop:
                    bus.rx = b""

            with self.subTest(drop=drop):
                for bus, args in ((PlanBus(), []), (OnlyPlans(), ALL)):
                    bus.alter = lost
                    fc, _ = self.attempt(bus, args)
                    self.assertEqual(len(bus.diag_frames), drop)
                    self.assertEqual(fc.get((drop-1) % 3 + 1), (None, 93, 125)[(drop-1)//3])
                    self.assertEqual(len(bus.setup_frames), 2 * max(drop-6, 0))
                    self.assertEqual(bus.dx, 2 * max(drop-7, 0))

    def test_wrong_phase_does_not_select_another_valid_variant(self):
        original = cli._ShadowLink._accepted

        def wrong(link, request):
            original(link, request)
            if request.da == 1 and request.fc == 109:
                link._fc[1] = 125

        bus = OnlyPlans()
        with patch.object(cli._ShadowLink, "_accepted", wrong):
            _, err = self.attempt(bus)
        self.assertIn("Steuerfeld passt nicht zur Diagnosephase", err)
        self.assertEqual(len(bus.requests), 3)

    def test_checks_before_all_three_handoffs(self):
        for number in (1, 4, 7):
            for issue in ("stop", "late", "swap", "verify", "rx"):
                with self.subTest(number=number, issue=issue):
                    self.handoff(number, issue)

    def handoff(self, number, issue):
        bus = OnlyPlans()
        original = cli._PlannedService.getRawData
        verify = RustDiagRequest.__call__
        calls = []

        def select(request):
            if issue == "swap" and request._dsap == 60 and len(bus.diag_frames) == number-1:
                return bytes(bus.diag_bytes(2, 0, request.fc))
            return original(request)

        def check(instance, raw, *args):
            calls.append(raw)
            if len(calls) == 9 + number:
                if issue == "late":
                    bus.now += 4 if number != 7 else .300
                if issue == "stop":
                    bus.link._cancel = lambda: True
                if issue == "verify":
                    return False
                if issue == "rx":
                    bus.rx = b"T"
            return verify(instance, raw, *args)

        with patch.object(cli._PlannedService, "getRawData", select), patch.object(RustDiagRequest, "__call__", check):
            self.attempt(bus, [*ALL, "--rust-diag-request"])
        self.assertEqual(len(calls), 9 + number - int(issue == "swap"))
        self.assertEqual((len(bus.diag_frames), bus.dx), (number-1, 0))
        self.assertEqual(bus.link._contended, issue == "rx")

    def test_missing_selected_frame_never_calls_codec(self):
        bus = OnlyPlans()
        prepare = cli._prepare_diag

        def missing(*args):
            frames = dict(prepare(*args))
            del frames[1, 60, 93]
            return cli.MappingProxyType(frames)

        with (patch.object(cli, "_prepare_diag", missing),
              patch.object(bus, "request", wraps=bus.request) as codec):
            _, err = self.attempt(bus)
        codec.assert_not_called()
        self.assertIn("Slave_Diag nicht serialisierbar", err)
        self.assertEqual([r.kind for r in bus.requests], ["diag"] * 3)

    def test_stop_or_exact_deadline_in_readiness_decoder(self):
        original = cli._ShadowLink._decode_diag
        for stop in (False, True):
            for bus, args in ((PlanBus(), []), (OnlyPlans(), ALL)):
                def decode(link, address, frame):
                    diagnostic = original(link, address, frame)
                    if len(bus.diag_frames) == 8:
                        if stop:
                            link._scan.stop()
                        else:
                            bus.now = link._deadline / 1e9
                    return diagnostic

                with (self.subTest(stop=stop, plans=bool(args)),
                      patch.object(cli._ShadowLink, "_decode_diag", decode)):
                    _, err = self.attempt(bus, args)
                    self.assertTrue(bus.link._scan.stopped_at_zero(int(stop), scans=0))
                    self.assertIn("Bereitschaft bestätigt · S1", err)
                    self.assertNotIn("Bereitschaft bestätigt · S2", err)
                    self.assertEqual(len(bus.diag_frames), 8)
                    self.assertEqual([r.da for r in bus.requests if r.kind == "dx"], [1, 2, 1, 2])

    def test_all_plans_and_verifiers_in_service(self):
        for command in (None, b"stand\n", b"stop\n"):
            t = service.ServiceTests()
            t.setUp()
            try:
                t.path = service.export_words(t.path.parent)
                owner = t.bus.before_reply
                t.bus = OnlyPlans()
                t.bus.before_reply = owner
                original = cli._PlannedDX.getRawData
                checks = []
                verify = RustDiagRequest.__call__

                def ready(request):
                    t.before_write(SimpleNamespace(kind="dx"))
                    return original(request)

                def checked(instance, raw, *args):
                    checks.append(raw)
                    return verify(instance, raw, *args)

                args = [*ALL, "--rust-zero-dx", "--rust-setup", "--rust-fdl", "--rust-diag-request",
                        "--rust-diagnosis", "--rust-scan", "--runden-pruefsumme", *service.ARGS]
                with (patch.object(cli._PlannedDX, "getRawData", ready),
                      patch.object(RustDiagRequest, "__call__", checked)):
                    result = t.invoke(args=args, package=True, command=command,
                                      answer="ohne RUST-DIAG" if command is None else None)
                code, out, err, asks, pins = result
                self.assertEqual(asks, 1)
                if command is None:
                    self.assertEqual((code, pins, t.bus.requests, len(checks)), (1, 0, [], 9), err)
                    continue
                stop = command == b"stop\n"
                self.assertEqual((code, pins, t.bus.dx), (int(stop), 1, 15 if stop else 18), err)
                self.assertEqual(sorted(checks[:9]), sorted(t.bus.diag_frames))
                self.assertEqual(checks[9:], t.bus.diag_frames)
                self.assertTrue(t.bus.link._scan.native_inputs)
                self.assertEqual("SENTINEL-MISCHLAUF 2" in out, not stop)
                self.assertEqual((t.path.parent / cli.shadow_lock._NAME).exists(), stop)
            finally:
                t.doCleanups()
