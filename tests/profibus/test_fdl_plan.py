"""Null-DX aus Rust und bisheriger Codec am selben Speichertransport. Keine Geräte."""

from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import dp_shadow as cli
from sentinel.native.rust_fdl import RustDXPlan, RustZeroDX
from sentinel.native.rust_scan import LIBRARY
from tests.profibus.test_dp_diagnosis import invoke
from tests.profibus.test_dp_profile import encode
from tests.profibus import test_dp_shadow as shadow
from tests.native.test_rust_fdl import FrameBus
from tests.profibus import test_shadow_service as service


OPTION = "--rust-dx-plan"
ARGS = ["--port", "/synthetic", "--rounds", "2"]
PREFIX = f"NULLRUN M0 S1 S2 S3 2 {sha256(encode()).hexdigest()[:12]} "
ANSWER = PREFIX + "RUST-DX " + "ab"*8
CONTROLS = (109, 93, 125)


class ByteBus(FrameBus):
    """DX am Schreibaufruf aus Bytes erfassen, unabhängig vom Encoder."""

    def write(self, data):
        if data[0] == 16 or (len(data) == 11 and data[4] < 128):
            start = 1 if data[0] == 16 else 4
            da, master, fc = data[start:start+3]
            self.pending = SimpleNamespace(da=da, master=master, kind="dx", fc=fc, du=data[start+3:-2])
        return super().write(data)


class OnlyPlan(ByteBus):
    def request(self, kind, *args):
        if kind == "dx":
            raise AssertionError("Kein Rückfall auf den bisherigen DX-Encoder.")
        return super().request(kind, *args)


class Options(unittest.TestCase):
    def test_explicit_option_missing_symbol_and_duplicate(self):
        with patch("sentinel.native.rust_fdl.ctypes.CDLL", return_value=object()) as load:
            self.assertEqual(invoke(cli)[0], 0)
            self.assertEqual(invoke(cli, OPTION, OPTION)[0], 2)
            load.assert_not_called()
            code, out, err = invoke(cli, OPTION)
            self.assertEqual(code, 1)
            self.assertIn("Rust-DX-Plan nicht verfügbar", err)
            self.assertNotIn("vorbereitet und geprüft", out)
            load.assert_called_once_with(str(LIBRARY))

    def test_invalid_or_partial_plan_never_reaches_confirmation(self):
        t = shadow.ShadowTests()
        t.setUp()
        self.addCleanup(t.doCleanups)
        for value in (None, 33, b"", bytes(18), bytes(33), bytearray(33), bytes(34), OSError("intern")):
            def bad(*args):
                if isinstance(value, Exception):
                    raise value
                return value

            with (self.subTest(value=value), patch("sentinel.native.rust_fdl.RustDXPlan", return_value=bad),
                  patch.object(cli.shadow_lock, "check_available", side_effect=AssertionError)):
                code, out, err, pins = t.invoke([OPTION, *ARGS], tty=True, answer=ANSWER)
                self.assertEqual((code, pins), (1, 0), err)
                self.assertIn("Rust-DX-Plan", err)
                self.assertNotIn("intern", err)
                self.assertNotIn("SENTINEL-MISCHLAUF", out)
                self.assertFalse(list(t.root.iterdir()))


@unittest.skipUnless(LIBRARY.is_file(), "Rust-Bibliothek lokal bauen")
class Native(unittest.TestCase):
    def setUp(self):
        self.encoder = RustDXPlan()
        self.verifier = RustZeroDX()

    def test_every_master_station_width_and_control_against_both_checks_and_codec(self):
        bus = shadow.Bus()
        count = 0
        for master in range(126):
            for station in range(126):
                if station == master:
                    with self.assertRaises(ValueError):
                        self.encoder(master, station, 2)
                    continue
                for width in (0, 2):
                    block = self.encoder(master, station, width)
                    size = 6 if not width else 11
                    self.assertIs(type(block), bytes)
                    self.assertEqual(len(block), 3 * size)
                    request = bus.request("dx", station, master, bytes(width))
                    for index, fc in enumerate(CONTROLS):
                        request.fc = fc
                        raw = block[index*size:(index+1)*size]
                        self.assertEqual(raw, request.toFdlTelegram().getRawData())
                        self.assertTrue(cli._ZeroDX(station, master, fc, width, None).accepts(raw))
                        self.assertTrue(self.verifier(raw, master, station, fc, width))
                        count += 1
        self.assertEqual(count, 94500)

    def test_no_truncation_or_interpreting_unconfirmed_ffi_lengths(self):
        with patch.object(self.encoder, "_execute") as execute:
            for bad in (False, 0.0, -1, 126, 256, 1 << 32):
                for args in ((bad, 1, 2), (1, bad, 0), (0, 1, bad)):
                    with self.subTest(args=args), self.assertRaises(ValueError):
                        self.encoder(*args)
            execute.assert_not_called()
            for bad in (True, 33.0, -1, 0, 18, 32, 34, 33 + (1 << 32)):
                execute.return_value = bad
                with self.assertRaisesRegex(ValueError, "unvollständig"):
                    self.encoder(0, 1, 2)

    def test_offline_plan_and_immutable_order_for_one_to_32_stations(self):
        code, out, err = invoke(cli, OPTION, "--rust-zero-dx")
        self.assertEqual(code, 0, err)
        self.assertIn("9 Nullanforderungen vorbereitet und geprüft", out)
        self.assertIn("Kein Adapter geöffnet", out)
        for count in range(1, 33):
            stations = [{"address": a, "ident": 23 if a % 2 else 21} for a in range(count, 0, -1)]
            plan = cli.ProfileScan(encode(stations=stations, program="S1.Q0 := S1.I0;")).plan
            frames = cli._prepare_dx(plan, self.encoder, self.verifier)
            self.assertEqual(list(frames), [(a, fc) for a in plan.addresses for fc in CONTROLS])
            self.assertTrue(all(type(v) is bytes for v in frames.values()))
            with self.assertRaises(TypeError):
                frames[1, 109] = b""

    def test_valid_fcs_but_nonzero_word_bad_fc_or_swapped_station_in_last_variant(self):
        plan = cli.ProfileScan(encode()).plan
        for fault in ("word", "fc", "station", "width", "last"):
            def corrupt(m, s, w):
                raw = self.encoder(m, s, w)
                if fault == "last" and s == 3:
                    return raw[:-1] + b"\x17"
                if s != 2:
                    return raw
                if fault == "fc":
                    return raw[:-11] + raw[:11]
                if fault == "station":
                    return self.encoder(m, 1, w)
                if fault == "width":
                    return self.encoder(m, s, 0)
                if fault == "word":
                    return raw[:-4] + bytes((1, 0, raw[-2] + 1, 22))
                return raw

            with self.subTest(fault=fault), self.assertRaisesRegex(cli.WireError, "Rust-DX-Plan"):
                cli._prepare_dx(plan, corrupt)
        with self.assertRaisesRegex(cli.WireError, "nicht durch Rust bestätigt"):
            cli._prepare_dx(plan, self.encoder, lambda *args: 1)


@unittest.skipUnless(LIBRARY.is_file(), "Rust-Bibliothek lokal bauen")
class Transfers(unittest.TestCase):
    def setUp(self):
        self.t = shadow.ShadowTests()
        self.t.setUp()
        self.addCleanup(self.t.doCleanups)

    def test_old_confirmation_not_valid_for_prepared_frames(self):
        code, _, err, pins = self.t.invoke([OPTION, *ARGS], tty=True, answer=PREFIX + "ab"*8)
        self.assertEqual((code, pins), (1, 0))
        self.assertIn("Keine Bestätigung", err)
        self.assertFalse(list(self.t.root.iterdir()))

    def test_exact_same_frames_for_every_round_including_control_reset(self):
        traces = []
        for native in (False, True):
            bus = self.t.bus = OnlyPlan() if native else ByteBus()
            args = [OPTION, *ARGS] if native else ARGS
            code, out, err, pins = self.t.invoke(args, tty=True, answer=ANSWER if native else PREFIX + "ab"*8)
            self.assertEqual((code, pins, bus.closed, bus.dx), (0, 1, True, 18), err)
            self.assertIn("SENTINEL-MISCHLAUF 1", out)
            self.assertFalse(list(self.t.root.iterdir()))
            traces.append((bus.dx_frames, bus.diag_frames, bus.setup_frames, [s for s in out.splitlines()
                                                                            if s.startswith("#")]))
            requests = [r for r in bus.requests if r.kind == "dx"]
            self.assertEqual([(r.da, r.fc) for r in requests],
                             [(a, fc) for fc in (93, 125, 93, 125, 109, 93) for a in (1, 2, 3)])
            if native:
                for req, raw in zip(requests, bus.dx_frames):
                    self.assertIs(raw, bus.link.dx_plan[req.da, req.fc])
        self.assertEqual(traces[0], traces[1])

    def test_actual_selected_bytes_checked_again_without_optional_verifier(self):
        original = cli._PlannedDX.getRawData
        for at in range(1, 19):
            bus = self.t.bus = OnlyPlan()
            selections = []

            def wrong(request):
                raw = original(request)
                selections.append(raw)
                if len(selections) == at:
                    # Andere gültige Variante desselben Teilnehmers.
                    return request._frames[request.da, 125 if request.fc != 125 else 93]
                return raw

            with (self.subTest(at=at), TemporaryDirectory() as root,
                  patch.object(cli.shadow_lock, "_ROOT", Path(root)), patch.object(cli._PlannedDX, "getRawData", wrong)):
                code, out, err, pins = self.t.invoke([OPTION, *ARGS], tty=True, answer=ANSWER)
                self.assertEqual((code, pins, bus.closed), (1, 1, True), err)
                self.assertIn("geplanten Nullanforderung", err)
                self.assertEqual(bus.dx, at - 1 + (6 if at <= 12 else 0))
                self.assertTrue((Path(root) / cli.shadow_lock._NAME).is_file())
                self.assertNotIn("SENTINEL-MISCHLAUF", out)
                self.assertNotIn(" IW=", out)

    def test_late_check_failure_missing_entry_deadline_stop_and_contention(self):
        original = cli._PlannedDX.getRawData
        for issue, dx in (("missing", 12), ("late", 12), ("stop", 12), ("rx", 6), ("closing", 12)):
            bus = self.t.bus = OnlyPlan()
            selections = []

            def pause(request):
                selections.append(request.fc)
                if len(selections) == (13 if issue == "closing" else 7):
                    if issue == "missing":
                        raise KeyError("intern")
                    if issue == "stop":
                        cli.signal.signal.call_args_list[0].args[1](cli.signal.SIGTERM, None)
                    if issue == "rx":
                        bus.rx = b"\xdc"
                    if issue in ("late", "closing"):
                        bus.now += .601
                return original(request)

            with (self.subTest(issue=issue), TemporaryDirectory() as root,
                  patch.object(cli.shadow_lock, "_ROOT", Path(root)), patch.object(cli._PlannedDX, "getRawData", pause)):
                code, out, err, pins = self.t.invoke([OPTION, "--rust-zero-dx", *ARGS], tty=True, answer=ANSWER)
                self.assertEqual((code, pins, bus.closed, bus.dx), (1, 1, True, dx), err)
                self.assertEqual(bus.link._contended, issue == "rx")
                self.assertTrue((Path(root) / cli.shadow_lock._NAME).is_file())
                self.assertNotIn("intern", err)
                self.assertNotIn("SENTINEL-MISCHLAUF", out)

    def test_partial_readiness_never_releases_other_prepared_stations(self):
        bus = self.t.bus = OnlyPlan()
        bus.before_reply = lambda req: setattr(bus, "fail_ack", req.kind == "cfg" and req.da == 2)
        code, out, err, pins = self.t.invoke([OPTION, *ARGS], tty=True, answer=ANSWER)
        self.assertEqual((code, pins, bus.closed), (1, 1, True), err)
        self.assertIn("Parametrierung · S2", err)
        self.assertEqual(len(bus.link.dx_plan), 9)
        self.assertEqual([(r.da, r.fc) for r in bus.requests if r.kind == "dx"], [(1, 109), (1, 93)])
        self.assertTrue((self.t.root / cli.shadow_lock._NAME).is_file())
        self.assertNotIn("SENTINEL-MISCHLAUF", out)

    def test_checked_plan_cannot_bypass_late_word_or_native_rejection(self):
        original = cli._PlannedDX.getRawData
        for issue in ("word", "verifier"):
            bus = self.t.bus = OnlyPlan()
            selected = []
            checks = []
            verify = RustZeroDX.__call__

            def change(request):
                raw = original(request)
                selected.append(raw)
                if len(selected) == 7 and issue == "word":
                    return raw[:-4] + bytes((1, 0, raw[-2] + 1, 22))
                return raw

            def check(instance, raw, *args):
                checks.append(raw)
                if len(checks) == 9 + 7 and issue == "verifier":
                    return False
                return verify(instance, raw, *args)

            with (self.subTest(issue=issue), TemporaryDirectory() as root,
                  patch.object(cli.shadow_lock, "_ROOT", Path(root)), patch.object(RustZeroDX, "__call__", check),
                  patch.object(cli._PlannedDX, "getRawData", change)):
                code, out, err, pins = self.t.invoke([OPTION, "--rust-zero-dx", *ARGS], tty=True, answer=ANSWER)
                self.assertEqual((code, pins, bus.closed, bus.dx), (1, 1, True, 12), err)
                self.assertIn("nicht durch Rust" if issue == "verifier" else "geplanten Nullanforderung", err)
                self.assertIn("Beide Abschlussrunden beantwortet", err)
                self.assertEqual(len(checks), 9 + 12 + int(issue == "verifier"))
                self.assertTrue((Path(root) / cli.shadow_lock._NAME).is_file())
                self.assertNotIn("SENTINEL-MISCHLAUF", out)

    def test_service_with_all_verifiers_and_native_package(self):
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
                verify = RustZeroDX.__call__

                def ready(request):
                    t.before_write(SimpleNamespace(kind="dx"))
                    return original(request)

                def checked(instance, raw, *args):
                    checks.append(raw)
                    return verify(instance, raw, *args)

                args = [OPTION, "--rust-zero-dx", "--rust-setup", "--rust-fdl", "--rust-diag-request",
                        "--rust-diagnosis", "--rust-scan", "--runden-pruefsumme", *service.ARGS]
                with (patch.object(cli._PlannedDX, "getRawData", ready), patch.object(RustZeroDX, "__call__", checked)):
                    result = t.invoke(args=args, package=True, command=b"stop\n" if stop else b"stand\n")
                code, out, err, asks, pins = result
                self.assertEqual((code, asks, pins, t.bus.dx), (int(stop), 1, 1, 15 if stop else 18), err)
                self.assertTrue(t.bus.link._scan.native_inputs)
                self.assertEqual(len(checks), 9 + (16 if stop else 18))
                self.assertEqual("SENTINEL-MISCHLAUF 2" in out, not stop)
                self.assertEqual((t.path.parent / cli.shadow_lock._NAME).exists(), stop)
            finally:
                t.doCleanups()
