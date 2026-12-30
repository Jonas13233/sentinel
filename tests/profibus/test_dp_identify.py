"""Nur Speichertransport, künstliche Codec-API und temporäre Pläne."""

from contextlib import contextmanager, nullcontext, redirect_stdout, redirect_stderr
from hashlib import sha256
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import dp_identify as cli
from sentinel.profibus import live_wire as wire
from dp_profile import ProfileScan
from tests.profibus.test_dp_profile import encode


class Medium:
    def __init__(self):
        self.now = 0.
        self.rx = b""
        self.sent = []
        self.diag_frames = []
        self.cancel = False
        self.stop_after_serialization = False
        self.dest = None
        self.ident = {1: 23, 2: 23, 3: 21}
        self.bound = 255
        self.locked = False
        self.duplicate = False

    @staticmethod
    def diag_bytes(address, master, fc):
        body = bytes((128 | address, 128 | master, fc, 60, 62))
        return bytearray([104, 5, 5, 104]) + body + bytes((sum(body) % 256, 22))

    def capture_diag(self, raw):
        self.diag_frames.append(raw)
        if (type(raw) is not bytes or len(raw) != 11 or raw[:4] != b"\x68\x05\x05\x68"
                or raw[4] < 128 or raw[5] < 128 or raw[7:9] != b"\x3c\x3e"
                or raw[-2:] != bytes((sum(raw[4:9]) % 256, 22))):
            raise AssertionError("Ungültige Diagnosebytes am Speichertreiber.")
        return raw[4] - 128, raw[5] - 128

    def request(self, address, master):
        request = SimpleNamespace(da=address)

        def raw():
            if self.stop_after_serialization:
                self.cancel = True
            return bytes(self.diag_bytes(address, master, request.fc))

        request.toFdlTelegram = lambda: SimpleNamespace(getRawData=raw)
        return request

    def write(self, raw):
        a, master = self.capture_diag(raw)
        self.sent.append((a, master))
        number = self.ident[a]
        if isinstance(number, list):
            number = number.pop(0)
        if number is not None:
            dest = master if self.dest is None else self.dest
            self.rx = bytes([dest, a, 0, 4, 0, self.bound, number >> 8, number & 255])
            if self.duplicate:
                self.rx *= 2
        return len(raw)

    @property
    def in_waiting(self):
        return len(self.rx)

    def read(self, n):
        self.now += .005
        assert self.now < 5
        result, self.rx = self.rx[:n], self.rx[n:]
        return result

    def close(self):
        pass

    @staticmethod
    def frame(raw):
        return SimpleNamespace(sd=1, fc=8, da=raw[0], sa=raw[1], dae=[62], sae=[60], du=raw[2:])

    def diag(self, frame):
        du = frame.du
        return SimpleNamespace(identNumber=int.from_bytes(du[4:], "big"), masterAddr=du[3],
                               masterLock=lambda: self.locked, b0=du[0], b1=du[1], b2=du[2])

    def bind(self, link):
        link._serial = self
        link._fdl = SimpleNamespace(FdlTelegram=SimpleNamespace(
            getSizeFromRaw=lambda data: 8, fromRawData=self.frame, SD4=220, SD2=104,
            FC_REQ=64, FC_STYPE_MASK=48))
        # Das Double bietet weder Set_Prm noch Chk_Cfg oder Data_Exchange an.
        link._dp = SimpleNamespace(DpTelegram_SlaveDiag_Req=self.request,
                                   DpTelegram_SlaveDiag_Con=SimpleNamespace(B1_ONE=4, fromFdlTelegram=self.diag))
        return link


class IdentifyTests(unittest.TestCase):
    def setUp(self):
        self.medium = Medium()
        clock = patch.object(wire, "monotonic", lambda: self.medium.now)
        clock.start()
        self.addCleanup(clock.stop)
        self.plan = ProfileScan(encode()).plan

    def probe(self, plan=None):
        link = self.medium.bind(cli._ProfileLink("fake", plan or self.plan))
        with link._exclusive():
            with self.assertRaises(wire.WireError):
                link.identify(lambda: False)
        result = link.identify(lambda: self.medium.cancel)
        with self.assertRaises(wire.WireError):
            link.identify(lambda: False)
        self.assertIsNone(link._cycle_write_cancel)
        return result

    def test_only_selected_addresses_two_passes_no_live_capabilities(self):
        self.assertFalse(hasattr(cli._ProfileLink, "run_program"))
        self.assertFalse(hasattr(cli._ProfileLink, "_configure"))
        self.assertFalse(hasattr(cli._ProfileLink, "_io"))
        self.assertTrue(all(row.matches() for row in self.probe()))
        self.assertEqual(self.medium.sent, [(1, 0), (2, 0), (3, 0)] * 2)

    def test_independent_master_does_not_change_live_wire(self):
        self.medium.bound = 9
        self.assertTrue(all(row.matches() for row in self.probe(ProfileScan(encode(master=9)).plan)))
        self.assertEqual(self.medium.sent, [(1, 9), (2, 9), (3, 9)] * 2)
        self.medium.bound = 0
        live = self.medium.bind(wire.Wire("fake"))
        self.assertEqual(live._diag(2).identNumber, 23)
        self.assertEqual(self.medium.sent[-1], (2, 0))

    def test_unstable_missing_and_wrong_identity(self):
        self.medium.ident = {1: [23, None], 2: [23, 21], 3: 23}
        rows = self.probe()
        self.assertFalse(any(row.matches() for row in rows))
        self.assertEqual([row.result() for row in rows],
                         ["Nur eine passende Beobachtung", "Wechselnde Identnummer", "Abweichende Identnummer"])
        self.medium.ident = {1: None, 2: 23, 3: 21}
        self.assertEqual(self.probe()[0].result(), "Keine Antwort")

    def test_foreign_master_ambiguity_and_bad_id_abort_immediately(self):
        for field, value in (("bound", 5), ("locked", True), ("dest", 4), ("duplicate", True),
                             ("ident", {1: 65535}), ("ident", {1: 0})):
            with self.subTest(field=field):
                self.medium = Medium()
                setattr(self.medium, field, value)
                with self.assertRaises(wire.WireError):
                    self.probe()
                self.assertEqual(self.medium.sent, [(1, 0)])

    def test_foreign_data_and_stop_before_first_write(self):
        self.medium.rx = b"x"
        with self.assertRaises(wire.WireError):
            self.probe()
        self.assertEqual(self.medium.sent, [])
        self.medium = Medium()
        self.medium.stop_after_serialization = True
        with self.assertRaises(wire._Stop):
            self.probe()
        self.assertEqual(self.medium.sent, [])

    def test_fragmented_reply_including_master_zero_and_first_byte_sd2(self):
        # Künstlicher 8-Byte-Testframe mit SD2-Marker; kein echter FDL-Codec.
        original_read = self.medium.read

        def fragment(size):
            return original_read(min(size, 1))

        self.medium.read = fragment
        original_write = self.medium.write

        def with_header(raw):
            written = original_write(raw)
            self.medium.rx = b"\x68" + self.medium.rx
            return written

        self.medium.write = with_header
        link = self.medium.bind(cli._ProfileLink("fake", self.plan))
        link._fdl.FdlTelegram.SD2 = 0x68
        link._fdl.FdlTelegram.getSizeFromRaw = lambda raw: 9
        link._fdl.FdlTelegram.fromRawData = lambda raw: self.medium.frame(raw[1:])
        rows = link.identify(lambda: False)
        self.assertTrue(all(row.matches() for row in rows))

    def test_expired_before_first_read_is_not_a_quiet_or_missing_reply(self):
        for quiet in (True, False):
            m = Medium()
            link = m.bind(cli._ProfileLink("fake", self.plan))
            with patch.object(wire, "monotonic", side_effect=[1., 1.4]), \
                    patch.object(m, "read") as read, self.assertRaisesRegex(wire.WireError, "ersten Lesen"):
                if quiet:
                    link._quiet(.300)
                else:
                    link._receive(1, True, bytearray())
            read.assert_not_called()
            self.assertTrue(link._contended)

    def test_fragment_does_not_restore_empty_read_budget(self):
        m = self.medium
        link = m.bind(cli._ProfileLink("fake", self.plan))
        calls = 0

        def read(n):
            nonlocal calls
            calls += 1
            if calls > 641:
                raise AssertionError("Testgrenze")
            m.now += 1e-8
            return b"\x68" if calls == 640 else b""

        m.read = read
        with self.assertRaisesRegex(wire.WireError, "leere FDL"):
            link._diag(1)
        self.assertEqual((calls, link._contended, link._fc), (641, True, {}))

    def test_non_bytes_or_excess_are_not_silence(self):
        for invalid in (None, False, "", b"xx"):
            link = self.medium.bind(cli._ProfileLink("fake", self.plan))
            with patch.object(self.medium, "read", return_value=invalid), \
                    self.assertRaisesRegex(wire.WireError, "Ungültige Rückgabe"):
                link._quiet(.300)
            self.assertTrue(link._contended)

    def test_receive_clock_faults_never_prove_quiet_timeout_or_reply(self):
        for phase in ("quiet", "silent", "partial", "guard"):
            for fault, limit in (("freeze", 4), ("crawl", 640), ("back", 1), ("invalid", 1)):
                with self.subTest(phase=phase, fault=fault):
                    m = self.medium = Medium()
                    m.now = 1.
                    link = m.bind(cli._ProfileLink("fake", self.plan))
                    link._confirmed = True
                    if phase == "silent":
                        m.ident[1] = None
                    original = m.read
                    empty = 0

                    def read(n):
                        nonlocal empty
                        if m.rx and phase == "guard":
                            return original(n)
                        if m.rx and phase == "partial" and len(m.rx) == 8:
                            return original(1)
                        empty += 1
                        if empty > limit:
                            raise AssertionError("Testgrenze für Leerlesen")
                        m.now += {"freeze": 0, "back": -.001, "invalid": float("nan"),
                                  "crawl": 1e-8}[fault]
                        return b""

                    m.read = read
                    with self.assertRaisesRegex(wire.WireError, "Empfangsuhr|leere FDL"):
                        if phase == "quiet":
                            link._start(lambda: False)
                        else:
                            link._diag(1)
                    self.assertEqual(empty, limit)
                    self.assertTrue(link._contended)
                    self.assertFalse(link._confirmed)
                    self.assertNotIn(1, link._fc)
                    with self.assertRaises(wire.WireError):
                        link._diag(1)
                    self.assertEqual(m.sent, [] if phase == "quiet" else [(1, 0)])

    def test_unusable_clock_before_send_blocks_the_link(self):
        for invalid in (False, None, -1, float("nan"), float("inf"), 1e100, 10**400, OSError()):
            m = Medium()
            link = m.bind(cli._ProfileLink("fake", self.plan))
            with patch.object(wire, "monotonic", side_effect=[invalid]), \
                    self.assertRaisesRegex(wire.WireError, "Empfangsuhr"):
                link._diag(1)
            self.assertTrue(link._contended)
            self.assertFalse(m.sent)

    def test_stop_during_empty_read_respects_pending_transaction(self):
        for phase in ("quiet", "silent", "delayed"):
            m = self.medium = Medium()
            link = m.bind(cli._ProfileLink("fake", self.plan))
            if phase == "silent":
                m.ident[1] = None
            original = m.read
            started = []

            def read(n):
                if not started and bool(m.sent) == (phase != "quiet"):
                    started.append(m.now)
                    m.cancel = True
                    m.now += .005
                    return b""
                return original(n)

            m.read = read
            with self.assertRaises(wire._Stop):
                link.identify(lambda: m.cancel)
            self.assertEqual(m.sent, [] if phase == "quiet" else [(1, 0)])
            self.assertAlmostEqual(m.now - started[0], {"quiet": .005, "silent": .055, "delayed": .020}[phase])
            self.assertFalse(m.rx or link._contended)
            self.assertEqual(link._fc, {1: 0x5D} if phase == "delayed" else {})

    def test_final_clock_does_not_hide_new_bus_activity(self):
        m = self.medium
        link = m.bind(cli._ProfileLink("fake", self.plan))
        frames = link._frames
        decoded = False

        def decode(*args):
            nonlocal decoded
            frame = frames(*args)
            decoded = True
            return frame

        def clock():
            if decoded:
                m.rx = b"T"
            return m.now

        link._frames = decode
        with patch.object(wire, "monotonic", clock), self.assertRaisesRegex(wire.WireError, "Antwortfenster"):
            link._diag(1)
        self.assertEqual((m.rx, link._contended, link._fc), (b"T", True, {}))

    def test_short_reads_and_briefly_equal_timestamps_are_permitted(self):
        m = self.medium
        original = m.read
        count = 0

        def early(n):
            nonlocal count
            count += 1
            if count > 2000:
                raise AssertionError("Testgrenze")
            return original(1) if count % 4 == 0 else b""

        m.read = early
        self.assertTrue(all(row.matches() for row in self.probe()))
        self.assertEqual(m.sent, [(1, 0), (2, 0), (3, 0)] * 2)

    def test_stop_after_first_send_discards_partial_observation_and_no_retry(self):
        link = self.medium.bind(cli._ProfileLink("fake", self.plan))
        with self.assertRaises(wire._Stop):
            link.identify(lambda: bool(self.medium.sent))
        self.assertEqual(self.medium.sent, [(1, 0)])
        self.assertIsNone(link._cycle_write_cancel)
        with self.assertRaises(wire.WireError):
            link.identify(lambda: False)

    def test_pinned_descriptor_outlives_serial_and_close_even_on_error(self):
        for failure in ("", "open", "identify", "close"):
            events = []

            @contextmanager
            def pinned(path):
                self.assertEqual(path, "/synthetic")
                events.append("pin")
                try:
                    yield "/proc/self/fd/33"
                finally:
                    events.append("release")

            def action(phase):
                events.append(phase)
                if phase == failure:
                    raise OSError("test")

            def opening(path, **options):
                self.assertEqual(path, "/proc/self/fd/33")
                self.assertTrue(options["exclusive"])
                action("open")
                return SimpleNamespace(close=lambda: action("close"))

            modules = {"serial": SimpleNamespace(Serial=opening),
                       "pyprofibus": SimpleNamespace(dp=None, fdl=None)}
            with (self.subTest(failure=failure), patch.dict(cli.sys.modules, modules),
                  patch.object(cli, "_pinned_port", pinned), patch.object(cli.signal, "signal"),
                  patch.object(cli._ProfileLink, "identify", lambda link, cancel: action("identify"))):
                if failure:
                    with self.assertRaises(OSError):
                        cli._probe("/synthetic", self.plan)
                else:
                    cli._probe("/synthetic", self.plan)
                expected = ["pin", "open"] + ([] if failure == "open" else ["identify", "close"])
                self.assertEqual(events, expected + ["release"])

    def test_stop_during_pinning_serial_lookup_or_signal_restoration(self):
        for moment in ("pin", "lookup", "restore"):
            handlers = {}
            events = []

            def cancel(phase):
                if phase == moment:
                    handlers[cli.signal.SIGTERM](cli.signal.SIGTERM, None)

            def signal_handler(sig, callback):
                if sig == cli.signal.SIGTERM and callback is None:
                    cancel("restore")
                handlers[sig] = callback

            @contextmanager
            def pinned(path):
                cancel("pin")
                try:
                    yield "synthetic"
                finally:
                    events.append("release")

            class SerialModule:
                @property
                def Serial(self):
                    events.append("lookup")
                    cancel("lookup")
                    return self.open

                def open(self, *args, **kwargs):
                    events.append("open")
                    return SimpleNamespace(close=lambda: events.append("close"))

            modules = {"serial": SerialModule(), "pyprofibus": SimpleNamespace(dp=None, fdl=None)}
            with (self.subTest(moment=moment), patch.dict(cli.sys.modules, modules),
                  patch.object(cli, "_pinned_port", pinned),
                  patch.object(cli.signal, "signal", side_effect=signal_handler),
                  patch.object(cli._ProfileLink, "identify", return_value=(object(),)) as identify):
                with self.assertRaises(wire._Stop):
                    cli._probe("/synthetic", self.plan)
                expected = {"pin": [], "lookup": ["lookup"], "restore": ["lookup", "open", "close"]}
                self.assertEqual(events, expected[moment] + ["release"])
                self.assertEqual(identify.call_count, int(moment == "restore"))
                self.assertEqual(handlers, {cli.signal.SIGINT: None, cli.signal.SIGTERM: None})

    def invoke(self, args, *, tty=False, answer="", raw=None, profile=True):
        stdout, stderr = io.StringIO(), io.StringIO()
        stdout.isatty = lambda: tty
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        plan = Path(temp.name) / "probe.json"
        plan.write_bytes(raw if raw is not None else encode())
        with (redirect_stdout(stdout), redirect_stderr(stderr),
              patch.object(cli.sys, "stdin", SimpleNamespace(isatty=lambda: tty)),
              patch("builtins.input", return_value=answer),
              patch.object(cli.secrets, "token_hex", return_value="11223344"),
              patch.object(cli, "_pinned_port", return_value=nullcontext("synthetic")) as device,
              patch.object(cli._ProfileLink, "__enter__", lambda link: self.medium.bind(link)),
              patch.object(cli.signal, "signal") as signal):
            try:
                status = cli.main([str(plan), *args] if profile else args)
            except SystemExit as exc:
                status = exc.code
        return status, stdout.getvalue(), stderr.getvalue(), device.call_count, signal.call_count

    def test_no_serial_access_on_default_invalid_plan_missing_or_stale_confirmation(self):
        for args, options in (([], {}), (["--port", "/fake"], {}),
                              (["--port", "/fake"], dict(tty=True, answer="DIAGNOSE M9 S1 S2 S3")),
                              (["--port", "/fake"], dict(tty=True, answer="DIAGNOSE M0 S1 S2 S3",
                                                        raw=encode(master=2))),
                              (["--port", "fake"], dict(tty=True)),
                              (["--port", "/fake", "--port", "/second"], dict(tty=True))):
            status, text, _, checks, handlers = self.invoke(args, **options)
            self.assertEqual(status == 0, not args)
            self.assertNotIn("beiden Antwortfenstern", text)
            self.assertNotIn("SENTINEL-MISCHDIAG", text)
            self.assertEqual((checks, handlers), (0, 0))
            self.assertEqual(self.medium.sent, [])

    def test_input_only_station_no_program_and_exactly_two_diagnoses(self):
        args = ["--einzelstation", "0", "3", "21"]
        with patch.object(cli, "ProfileScan", side_effect=AssertionError):
            code, out, _, checks, handlers = self.invoke(args, profile=False)
            self.assertEqual((code, checks, handlers), (0, 0, 0))
            self.assertIn("S3 erwartet 0x0015", out)
            self.assertIn("Kein Adapter geöffnet", out)
            for ident in (21, 23, None):
                self.medium = Medium()
                self.medium.ident[3] = ident
                code, out, err, checks, handlers = self.invoke(
                    [*args, "--port", "/fake"], profile=False, tty=True, answer="DIAGNOSE M0 S3 EINZEL 11223344")
                self.assertEqual((code, checks, handlers), (0 if ident == 21 else 1, 1, 4), err)
                self.assertEqual(self.medium.sent, [(3, 0), (3, 0)])
                self.assertNotIn("SENTINEL-MISCHDIAG", out)

    def test_single_diagnosis_real_codec_with_memory_transport(self):
        try:
            from pyprofibus import dp, fdl
        except ImportError:
            self.skipTest("Optionaler pyprofibus-Codec fehlt")

        class CodecMedium(Medium):
            def bind(self, link):
                link._serial, link._dp, link._fdl = self, dp, fdl
                return link

            def write(self, raw):
                self.sent.append(self.capture_diag(raw))
                # SD2 mit sechs Standardbytes einer ungebundenen Eingangsstation.
                body = bytes.fromhex("80 83 08 3E 3C 00 04 00 FF 00 15")
                self.rx = bytes.fromhex("68 0B 0B 68") + body + bytes((sum(body) % 256, 22))
                return len(raw)

        self.medium = CodecMedium()
        code, out, err, checks, _ = self.invoke(
            ["--einzelstation", "0", "3", "21", "--port", "/fake"],
            profile=False, tty=True, answer="DIAGNOSE M0 S3 EINZEL 11223344")
        self.assertEqual((code, checks), (0, 1), err)
        self.assertEqual(self.medium.sent, [(3, 0), (3, 0)])
        self.assertEqual(self.medium.diag_frames, [Medium.diag_bytes(3, 0, fc) for fc in (0x6D, 0x5D)])
        self.assertEqual(out.count("0x0015 Master=FF Status=00 04 00"), 2)

    def test_single_diagnosis_rejects_mixed_authority_and_wrong_confirmation(self):
        one = ["--einzelstation", "0", "3", "21"]
        port = ["--port", "/fake"]
        yes = "DIAGNOSE M0 S3 EINZEL 11223344"
        for args, profile, answer in (
                (one + port, True, yes), (one + one + port, False, yes),
                (one + ["--replay", "alt"], False, yes), (one + port + ["--dpdiag", "ziel"], False, yes),
                (one + port, False, "DIAGNOSE M0 S3 11223344"),
                (one + port, False, "DIAGNOSE M0 S3 EINZEL 11223345"),
                (["--einzelstation", "3", "3", "21"] + port, False, yes),
                (["--einzelstation", "0", "126", "21"] + port, False, yes),
                (["--einzelstation", "0", "03", "21"] + port, False, yes),
                (["--einzelstation", "0", "3", "22"] + port, False, yes)):
            with self.subTest(args=args, answer=answer):
                code, _, _, checks, handlers = self.invoke(args, profile=profile, tty=True, answer=answer)
                self.assertNotEqual(code, 0)
                self.assertEqual((checks, handlers), (0, 0))
                self.assertEqual(self.medium.sent, [])

    def test_five_preliminary_requests_never_count_as_checks(self):
        args = ["--einzelstation", "0", "3", "21", "--autobaud-vorlauf", "--port", "/fake"]
        for last in ([21, 21], [None, 21], [21, None], [None, None]):
            self.medium = Medium()
            self.medium.ident[3] = [None, 21, 21, 21, 21, *last]
            code, out, err, checks, _ = self.invoke(args, profile=False, tty=True,
                                                   answer="DIAGNOSE M0 S3 EINZEL VORLAUF5 11223344")
            self.assertEqual((checks, code), (1, int(None in last)), err)
            self.assertEqual(self.medium.sent, [(3, 0)] * 7)
            self.assertIn("Vorlauf 1/5 · Timeout", out)
            self.assertIn("Vorlauf 5/5 · 0x0015", out)
            self.assertEqual(out.split("Kontrollabfragen:")[-1].count("Timeout"), last.count(None))
            self.assertNotIn("SENTINEL-MISCHDIAG", out)

    def test_warmup_requires_own_confirmation_and_single_station(self):
        args = ["--einzelstation", "0", "3", "21", "--port", "/fake"]
        flag = "--autobaud-vorlauf"
        yes = "DIAGNOSE M0 S3 EINZEL VORLAUF5 11223344"
        for flags, profile, answer in (([flag], True, yes), (args, False, yes),
                                       (args + [flag, flag], False, yes),
                                       (args + [flag], False, yes.replace(" VORLAUF5", ""))):
            code, _, _, checks, _ = self.invoke(flags, profile=profile, tty=True, answer=answer)
            self.assertNotEqual(code, 0)
            self.assertEqual((checks, self.medium.sent), (0, []))
        with self.assertRaises(wire.WireError):
            self.medium.bind(cli._ProfileLink("fake", self.plan)).identify(lambda: False, warmup=[])
        self.assertEqual(self.medium.sent, [])

    def test_warmup_aborts_on_wrong_identity_or_stop_in_every_window(self):
        plan = cli._plan(0, [{"address": 3, "ident": 21}])
        for n in range(1, 8):
            for stop in (False, True):
                self.medium = Medium()
                self.medium.ident[3] = [21] * (n - 1) + [21 if stop else 23]
                link = self.medium.bind(cli._ProfileLink("fake", plan))
                lead = []
                with self.assertRaises(wire._Stop if stop else wire.WireError):
                    link.identify(lambda: stop and len(self.medium.sent) == n, warmup=lead)
                self.assertEqual(self.medium.sent, [(3, 0)] * n)
                self.assertEqual(lead, [])
                self.assertIsNone(link._cycle_write_cancel)

    def test_explicit_mock_cli_complete_and_timeout(self):
        for ok in (True, False):
            self.medium = Medium()
            if not ok:
                self.medium.ident[3] = None
            code, out, err, checks, handlers = self.invoke(["--port", "/fake"], tty=True,
                                                          answer="DIAGNOSE M0 S1 S2 S3 11223344")
            self.assertEqual(code, 0 if ok else 1, err)
            self.assertEqual((checks, handlers), (1, 4))
            self.assertIn("beiden Antwortfenstern passend" if ok else "Keine Antwort", out)
            self.assertIn("Status=00 04 00", out)
            self.assertIn("Kein Nachweis", out)
            self.assertEqual(len(self.medium.sent), 6)
            seen = "000400FF0015/000400FF0015" if ok else "-/-"
            self.assertTrue(out.endswith(f" S3={seen}\n"))
            self.assertEqual(out.count("SENTINEL-MISCHDIAG"), 1)

    def test_example_line_from_complete_two_window_transport_with_mismatches(self):
        examples = (Path(__file__).resolve().parents[2] / "examples")
        raw = (examples / "mischprofil.shadow.json").read_bytes()
        self.medium.ident = {5: 23, 6: 21, 7: [None, 21]}
        write = self.medium.write

        def first_config_fault(data):
            size = write(data)
            if len(self.medium.sent) == 1:
                self.medium.rx = self.medium.rx[:2] + b"\x04" + self.medium.rx[3:]
            return size

        self.medium.write = first_config_fault
        code, out, err, _, _ = self.invoke(["--port", "/fake"], tty=True, raw=raw,
                                           answer="DIAGNOSE M0 S5 S6 S7 11223344")
        self.assertEqual((code, err), (1, ""))
        self.assertEqual(self.medium.sent, [(5, 0), (6, 0), (7, 0)] * 2)
        self.assertIn("Abweichende Identnummer", out)
        self.assertIn("Nur eine passende Beobachtung", out)
        self.assertEqual(out.splitlines()[-1] + "\n",
                         (examples / "mischprofil.typabgleich.txt").read_text(encoding="utf-8"))

    def test_comparison_uses_original_profile_after_path_changes(self):
        raw = encode(program="S1.Q0 := S3.I31; (* Größe *)")
        canonical = json.dumps(json.loads(raw), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        with patch.object(cli, "read_regular_file", side_effect=[raw, encode()]) as read:
            code, out, err, _, _ = self.invoke(["--port", "/fake"], tty=True,
                                               answer="DIAGNOSE M0 S1 S2 S3 11223344")
        self.assertEqual(code, 0, err)
        read.assert_called_once()
        self.assertEqual(out.splitlines()[-1].split()[:4],
                         ["SENTINEL-MISCHDIAG", "1", sha256(raw).hexdigest(),
                          sha256(canonical.encode()).hexdigest()])

    def test_receive_during_request_serialization_suppresses_write(self):
        make = self.medium.request

        def inject(address, master):
            request = make(address, master)
            serialize = request.toFdlTelegram

            def raced():
                self.medium.rx = b"x"
                return serialize()

            request.toFdlTelegram = raced
            return request

        self.medium.request = inject
        with self.assertRaisesRegex(wire.WireError, "Sendevorbereitung"):
            self.probe()
        self.assertEqual(self.medium.sent, [])

    def test_codec_cannot_replace_ident_or_status_in_either_window(self):
        for field, value in (("identNumber", 23), ("masterAddr", 0), ("b0", 2),
                             ("b1", 12), ("b2", 128), ("b2", False)):
            self.medium = Medium()
            self.medium.ident[3] = 21
            decode = self.medium.diag

            def inconsistent(frame):
                result = decode(frame)
                if len(self.medium.sent) == 6:
                    setattr(result, field, value)
                return result

            self.medium.diag = inconsistent
            code, out, err, _, _ = self.invoke(["--port", "/fake"], tty=True,
                                               answer="DIAGNOSE M0 S1 S2 S3 11223344")
            self.assertEqual(code, 1)
            self.assertIn("DP-Decoder", err)
            self.assertNotIn("Status=", out)
            self.assertNotIn("SENTINEL-MISCHDIAG", out)
            self.assertEqual(len(self.medium.sent), 6)

    def test_capture_before_decode_and_extensions_only_in_type_comparison(self):
        link = self.medium.bind(cli._ProfileLink("fake", self.plan))
        frame = self.medium.frame(b"\x00\x01\x08\x04\x00\xff\x00\x17\x02\x00")
        decode = self.medium.diag

        def extended(f):
            f.du = f.du[:6]
            return decode(f)

        link._dp.DpTelegram_SlaveDiag_Con.fromFdlTelegram = extended
        self.assertEqual(link._decode_diag(1, frame), (23, 255, 8, 4, 0))

        def change(f):
            f.du[-1] = 21
            return decode(f)

        link._dp.DpTelegram_SlaveDiag_Con.fromFdlTelegram = change
        frame.du = bytearray(frame.du)
        with self.assertRaisesRegex(wire.WireError, "DP-Decoder"):
            link._decode_diag(1, frame)
        for du in (None, b"", [0, 4, 0, 255, 0], [0, 4, 0, 255, 0, 256],
                   [0, 4, 0, 255, False, 21], bytes(257)):
            frame.du = du
            with self.assertRaises(wire.WireError):
                link._decode_diag(1, frame)

    def test_optional_check_abort_before_another_write_or_report(self):
        for failure in ("stop", "reject"):
            self.medium = Medium()
            link = self.medium.bind(cli._ProfileLink("fake", self.plan))

            def check(data, master):
                if failure == "stop":
                    self.medium.cancel = True
                    return 23, 2
                return 23, 3

            link.diagnosis_check = check
            with self.assertRaises(wire._Stop if failure == "stop" else wire.WireError):
                link.identify(lambda: self.medium.cancel)
            self.assertEqual(self.medium.sent, [(1, 0)])
            self.assertIsNone(link._cycle_write_cancel)

    def test_old_confirmation_line_cannot_authorize_another_probe(self):
        for answer in ("DIAGNOSE M0 S1 S2 S3", "DIAGNOSE M0 S1 S2 S3 55667788"):
            status, _, _, checks, handlers = self.invoke(["--port", "/another"], tty=True, answer=answer)
            self.assertEqual((status, checks, handlers), (1, 0, 0))
            self.assertEqual(self.medium.sent, [])

    def test_ambiguous_second_round_produces_no_partial_result(self):
        self.medium.ident[3] = [21, 65535]
        status, out, err, checks, handlers = self.invoke(["--port", "/fake"], tty=True,
                                                        answer="DIAGNOSE M0 S1 S2 S3 11223344")
        self.assertEqual((status, checks, handlers), (1, 1, 4))
        self.assertEqual(len(self.medium.sent), 6)
        self.assertNotIn("Status=", out)
        self.assertNotIn("SENTINEL-MISCHDIAG", out)
        self.assertIn("ungültige Identnummer", err)
