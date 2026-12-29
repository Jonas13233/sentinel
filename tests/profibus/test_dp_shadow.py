"""Mischprofil am Speichertransport mit künstlichen Codec-Objekten. Kein echter Bus."""

from contextlib import nullcontext, redirect_stdout, redirect_stderr
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import dp_shadow as cli
from dp_profile import ProfileScan
from runner_service import canonical_json
from runtime import ScanError
from sentinel.profibus import live_wire
from sentinel.profibus import shadow_events
from sentinel.native.rust_scan import LIBRARY, RustScan
from tests.profibus.test_dp_identify import Medium
from tests.profibus.test_dp_profile import encode


class Bus(Medium):
    """SD1/SD2-Anfragen am Speicherbus, künstliche Antworten und Codec-API."""

    def __init__(self):
        super().__init__()
        self.configured = set()
        self.requests = []
        self.dx_frames = []
        self.setup_frames = []
        self.before_write = self.before_reply = lambda request: None
        self.dx = 0
        self.watchdog = True
        self.closed = False
        self.fail_ack = self.short = self.foreign = self.lost = False

    @staticmethod
    def setup_bytes(req):
        if req.kind == "prm":
            body = bytes((61, 62, req.stationStatus, req.wdFact1, req.wdFact2, req.minTSDR))
            body += req.identNumber.to_bytes(2, "big") + bytes((req.groupIdent,)) + req.params
        else:
            body = bytes((62, 62, *req.cfg))
        body = bytes((128 | req.da, 128 | req.master, req.fc)) + body
        return bytearray([104, len(body), len(body), 104]) + body + bytes((sum(body) % 256, 22))

    def capture_setup(self, raw, req):
        self.setup_frames.append(raw)
        fields = bytes((128 + req.da, 128 + req.master, req.fc))
        ident = self.ident[req.da]
        if req.kind == "prm":
            data = b"\x3d\x3e\x88\x64\x01\x1e" + ident.to_bytes(2, "big") + bytes(6)
            header = b"\x68\x11\x11\x68"
        else:
            data = b"\x3e\x3e" + (b"\x21\x11" if ident == 23 else b"\x00\x13")
            header = b"\x68\x07\x07\x68"
        expected = header + fields + data + bytes((sum(fields + data) % 256, 22))
        if type(raw) is not bytes or raw != expected:
            raise AssertionError("Ungültige Einrichtungsbytes am Speichertreiber.")

    def request(self, kind, a, master, du=None):
        # pyprofibus 1.13 setzt STA_LOCK bereits im Set_Prm-Konstruktor.
        data = SimpleNamespace(da=a, master=master, kind=kind, du=du, stationStatus=128,
                               STA_WD=8, groupIdent=0, cfg=[])
        data.addCfgDataElement = data.cfg.append
        data.addUserPrmData = lambda raw: setattr(data, "params", raw)

        def raw():
            self.before_write(data)
            self.pending = data
            if kind == "diag":
                return self.diag_bytes(a, master, data.fc)
            if kind == "dx":
                body = bytes((a, master, data.fc)) + du
                size = len(body)
                header = bytes((104, size, size, 104)) if du else bytes((16,))
                return bytearray(header + body + bytes((sum(body) % 256, 22)))
            return self.setup_bytes(data)

        data.toFdlTelegram = lambda: SimpleNamespace(getRawData=raw)
        return data

    def write(self, raw):
        req = self.pending
        if req.kind in ("prm", "cfg"):
            self.capture_setup(raw, req)
        if req.kind == "diag" and self.capture_diag(raw) != (req.da, req.master):
            raise AssertionError("Falsches Diagnoseziel am Speichertreiber.")
        if req.kind == "dx":
            # Unabhängig vom DU des Anforderungsobjekts die tatsächliche
            # Treiberübergabe festhalten und nur Null-DX quittieren.
            self.dx_frames.append(raw)
            fields = bytes((req.da, req.master, req.fc))
            expected = (b"\x10" + fields if req.da == 3 else b"\x68\x05\x05\x68" + fields + b"\0\0")
            if type(raw) is not bytes or raw != expected + bytes((sum(fields) % 256, 22)):
                raise AssertionError("Ungültige DX-Bytes am Speichertreiber.")
        self.requests.append(req)
        a = req.da
        self.before_reply(req)
        frame = SimpleNamespace(da=req.master, sa=a, fc=8, sd=1, dae=[], sae=[], du=b"")
        if req.kind == "diag":
            ready = a in self.configured
            bound = req.master if ready else self.bound
            wd = 8 if ready and self.watchdog else 0
            frame.dae, frame.sae = [62], [60]
            frame.du = bytes([0, 4 | wd, 0, bound, 0, self.ident[a]])
        elif req.kind == "dx":
            self.dx += 1
            if self.lost:
                return len(raw)
            if self.foreign:
                frame.sa = 110
            if a == 3:
                frame.du = bytes([1, 0, 0, 128]) if self.dx == 9 else bytes(4)
            else:
                frame.du = bytes([0, 128])
            if self.short:
                frame.du = frame.du[:-1]
        else:
            if self.fail_ack:
                return len(raw)
            frame = SimpleNamespace(da=None, sa=None, fc=None, sd=229, dae=b"", sae=b"", du=None)
            if req.kind == "cfg":
                self.configured.add(a)
        self.frame = frame
        if req.kind == "dx":
            frame.sd = 0x68
            body = bytes((frame.da, frame.sa, frame.fc)) + frame.du
            self.rx = bytes((104, len(body), len(body), 104)) + body + bytes((sum(body) % 256, 22))
        else:
            self.rx = b"\xe5" if frame.sd == 229 else bytes(8)
        return len(raw)

    def read(self, n):
        self.now += .005
        assert self.now < 30
        result, self.rx = self.rx[:n], self.rx[n:]
        return result

    def close(self):
        self.closed = True

    def bind(self, link):
        super().bind(link)
        link._fdl.FdlTelegram.SC = 229

        def size(raw):
            if raw[0] == 104:
                return raw[1] + 6 if len(raw) >= 3 else -1
            return 1 if raw[0] == 229 else 8

        link._fdl.FdlTelegram.getSizeFromRaw = size
        link._fdl.FdlTelegram.fromRawData = lambda raw: self.frame
        link._dp.DpTelegram_SlaveDiag_Req = lambda a, m: self.request("diag", a, m)

        def diagnostic(frame):
            diag = self.diag(frame)
            diag.B1_ONE, diag.B1_WD = 4, 8
            return diag

        link._dp.DpTelegram_SlaveDiag_Con.fromFdlTelegram = diagnostic
        link._dp.DpTelegram_SetPrm_Req = lambda a, m: self.request("prm", a, m)
        link._dp.DpTelegram_ChkCfg_Req = lambda a, m: self.request("cfg", a, m)
        link._dp.DpCfgDataElement = lambda value: value
        link._dp.DpTelegram_DataExchange_Req = lambda a, m, du: self.request("dx", a, m, du)
        return link


class ShadowTests(unittest.TestCase):
    def setUp(self):
        state = TemporaryDirectory()
        self.addCleanup(state.cleanup)
        self.root = Path(state.name)
        guard = patch.object(cli.shadow_lock, "_ROOT", self.root)
        guard.start()
        self.addCleanup(guard.stop)
        self.bus = Bus()
        for guard in (patch.object(live_wire, "monotonic", lambda: self.bus.now),
                      patch.object(cli, "monotonic_ns", lambda: round(self.bus.now * 1e9)),
                      patch.object(cli._ShadowLink, "__enter__", lambda link: self.bus.bind(link))):
            guard.start()
            self.addCleanup(guard.stop)

    def drive(self, rounds=2, *, raw=None, backend=None, hook=None):
        self.scan = ProfileScan(raw or encode(), rust_backend=backend)
        with cli._ShadowLink("synthetic", self.scan) as link:
            self.link = link
            if hook:
                hook(self.scan)
            try:
                return link.run(rounds, lambda: self.bus.cancel)
            finally:
                self.assertEqual(self.scan.mode, "STOP")
                self.assertIsNone(link._cycle_write_cancel)
                for req in self.bus.requests:
                    if req.kind == "dx":
                        self.assertEqual(req.du, b"" if req.da == 3 else bytes(2))

    def test_history_example_matches_python_scan_report_and_comparison_line(self):
        examples = (Path(__file__).resolve().parents[2] / "examples")
        raw = (examples / "mischprofil.shadow.json").read_bytes()
        scan = ProfileScan(raw)
        trace = cli.ShadowTrace()
        trace.claim()
        for ms, gate, word in [(0, 0, 0), (40, 1, 1), (90, 1, 0x80000001),
                               (150, 0, 0x80000000), (200, 0, 0)]:
            data = {5: bytes(2), 6: gate.to_bytes(2, "little"), 7: word.to_bytes(4, "little")}
            result = scan.evaluate(data, now_ns=ms * 1000000)
            trace.record(ms * 1000000, scan.plan.words(data), {**result, 7: None})
        scan.stop()
        with patch.object(shadow_events, "urandom", return_value=(1).to_bytes(8, "big")):
            events = shadow_events.ShadowEvents(sha256(raw).hexdigest(), None)
        receipt = events.comparison_line(trace.count, sha256(canonical_json(json.loads(raw))).hexdigest())
        expected = trace.report().splitlines()[3:] + [receipt]
        self.assertEqual((examples / "mischprofil.verlauf.txt").read_text(encoding="utf-8").splitlines(), expected)

    def test_confirmed_256_rounds_keep_first_and_last_images(self):
        def read(n):
            self.bus.now += .001
            part, self.bus.rx = self.bus.rx[:n], self.bus.rx[n:]
            return part

        self.bus.read = read
        trace = self.drive(rounds=256)
        self.assertEqual((self.bus.dx, trace.count, len(trace.samples)), (780, 256, 256))
        self.assertEqual(trace.samples[0][1][-1], (3, 2147483649, None))
        self.assertEqual(trace.samples[-1][1][-1], (3, 0, None))
        stamps = [stamp for stamp, _ in trace.samples]
        gaps = [b - a for a, b in zip(stamps, stamps[1:])]
        self.assertEqual(trace.intervals(), (min(gaps), sum(gaps) / 255, max(gaps)))
        self.assertTrue(trace.stopped(self.scan, 0))
        trace.samples[0] = trace.samples[1]
        self.assertFalse(trace.stopped(self.scan, 0))

    def test_complete_plan_order_configuration_and_zero_payloads(self):
        trace = self.drive(raw=encode(master=9))
        self.assertTrue(self.bus.closed)
        self.assertEqual([r.kind for r in self.bus.requests],
                         ["diag"]*6 + ["prm", "cfg", "diag"]*3 + ["dx"]*18)
        self.assertTrue(all(r.master == 9 for r in self.bus.requests))
        for req in self.bus.requests:
            if req.kind == "prm":
                self.assertEqual((req.identNumber, req.stationStatus, req.wdFact1, req.wdFact2,
                                  req.minTSDR, req.params), (self.bus.ident[req.da], 0x88, 100, 1, 30, bytes(5)))
            if req.kind == "cfg":
                self.assertEqual(req.cfg, [0, 19] if req.da == 3 else [33, 17])
        self.assertEqual([r.da for r in self.bus.requests if r.kind == "dx"], [1, 2, 3]*6)
        self.assertEqual(trace.count, 2)
        self.assertEqual(trace.samples[0][1], ((1, 32768, 32768), (2, 32768, 1), (3, 2147483649, None)))
        self.assertEqual(trace.samples[1][1], ((1, 32768, 0), (2, 32768, 0), (3, 0, None)))
        self.assertIn("keine Ausgänge", trace.report())
        self.assertGreater(trace.intervals()[0], 0)

    @unittest.skipUnless(LIBRARY.is_file(), "Optionalen Rust-Kern zuerst lokal bauen.")
    def test_native_scan_all_32_bits_are_not_truncated(self):
        source = " ".join(f"S{1 + i//16}.Q{i%16} := S3.I{i};" for i in range(32))
        trace = self.drive(raw=encode(program=source), backend=RustScan())
        self.assertTrue(self.scan.native)
        self.assertTrue(self.scan.native_inputs)
        self.assertEqual([row[2] for row in trace.samples[0][1]], [1, 32768, None])

    @unittest.skipUnless(LIBRARY.is_file(), "Optionalen Rust-Kern zuerst lokal bauen.")
    def test_native_stop_or_error_discards_trace_and_finishes_only_with_zeros(self):
        for issue in ("stop", "error", "timeout"):
            self.bus = Bus()

            def hook(scan):
                program = scan._core._native_scan[2]
                execute = program._execute

                def interrupted(*args):
                    code = execute(*args)
                    if issue == "stop":
                        scan.stop()
                    elif issue == "timeout":
                        self.bus.now += .301
                    else:
                        return 2
                    return code

                program._execute = interrupted

            error = cli.WireError if issue == "timeout" else ScanError
            with self.subTest(issue=issue), patch.object(cli.ShadowTrace, "record") as record:
                with self.assertRaises(error):
                    self.drive(backend=RustScan(force=True), hook=hook)
                record.assert_not_called()
                self.assertEqual(self.bus.dx, 9 + 6)
                self.assertEqual([req.da for req in self.bus.requests[-6:]], [1, 2, 3] * 2)
                self.assertTrue(self.bus.closed)

    def test_unstable_identity_binding_or_foreign_data_prevents_configuration(self):
        for fault in ("identity", "binding", "activity", "lock"):
            self.bus = Bus()
            if fault == "identity":
                def change(req):
                    if len(self.bus.requests) == 5:
                        self.bus.ident[2] = 21
                self.bus.before_reply = change
            elif fault == "binding":
                self.bus.bound = 0
            elif fault == "activity":
                self.bus.rx = b"x"
            else:
                self.bus.locked = True
            with self.assertRaises(cli.WireError):
                self.drive()
            self.assertTrue(all(r.kind == "diag" for r in self.bus.requests))

    def test_codec_cannot_hide_missing_watchdog_or_raw_foreign_master(self):
        for error in ("watchdog", "master", "lock", "extension", "extended_lock"):
            self.bus = Bus()
            original = self.bus.write
            decode = self.bus.diag

            def write(data):
                count = original(data)
                if self.bus.pending.kind == "diag" and self.bus.configured == {1, 2}:
                    du = bytearray(self.bus.frame.du)
                    if error == "master":
                        du[3] = 9
                    if error == "lock":
                        du[0] = 128
                    if error == "watchdog":
                        du[1] = 4
                    if error in ("extension", "extended_lock"):
                        du.append(170)
                        self.bus.locked = error == "extended_lock"
                    self.bus.frame.du = du
                return count

            def misleading(frame):
                value = decode(frame)
                if self.bus.configured == {1, 2}:
                    value.masterAddr, value.b0, value.b1 = 0, 0, 12
                return value

            self.bus.write = write
            self.bus.diag = misleading
            conflict = error in ("lock", "master", "extended_lock")
            with self.assertRaisesRegex(cli.WireError, "nicht exklusiv" if conflict else "nicht bestätigt"):
                self.drive()
            self.assertEqual(self.link._contended, conflict)
            self.assertEqual([r.da for r in self.bus.requests if r.kind == "dx"], [] if conflict else [1, 1])
            self.assertEqual(self.bus.configured, {1, 2})
            self.assertTrue(self.bus.closed)

    def test_first_station_decoder_watchdog_mismatch_blocks_data_exchange(self):
        self.bus.watchdog = False
        decode = self.bus.diag

        def false_watchdog(frame):
            value = decode(frame)
            if value.masterAddr == 0:
                value.b1 |= 8
            return value

        self.bus.diag = false_watchdog
        with self.assertRaisesRegex(cli.WireError, "DP-Decoder"):
            self.drive()
        self.assertEqual(self.bus.dx, 0)
        self.assertEqual(self.bus.configured, {1})

    @unittest.skipUnless(LIBRARY.is_file(), "Optionalen Rust-Kern zuerst lokal bauen.")
    def test_cli_rust_diagnosis_separate_from_scan_stop_deadline_lockout(self):
        execute = cli.RustDiagnosis.__call__
        for failure in ("", "reject", "stop", "deadline"):
            self.bus = Bus()
            root = TemporaryDirectory()
            self.addCleanup(root.cleanup)
            calls = []

            def probe(check, raw, master):
                result = execute(check, raw, master)
                calls.append(result)
                if len(calls) == 8:
                    if failure == "reject":
                        return 23, 2
                    if failure == "stop":
                        cli.signal.signal.call_args_list[0].args[1](cli.signal.SIGINT, None)
                    if failure == "deadline":
                        self.bus.now += .301
                return result

            key = f"NULLRUN M0 S1 S2 S3 2 {sha256(encode()).hexdigest()[:12]} " + "ab"*8
            args = ["--rust-diagnosis", "--port", "/synthetic", "--rounds", "2"]
            with (patch.object(cli.shadow_lock, "_ROOT", Path(root.name)),
                  patch.object(cli.RustDiagnosis, "__call__", probe)):
                code, out, err, opened = self.invoke(args, tty=True, answer=key)
            self.assertEqual((opened, self.bus.closed), (1, True))
            self.assertEqual(calls[:6], [(23, 2), (23, 2), (21, 2)] * 2)
            self.assertEqual(calls[6:], [(23, 3), (23, 3)] + ([] if failure else [(21, 3)]))
            self.assertEqual(code, int(bool(failure)), err)
            self.assertEqual(bool(list(Path(root.name).iterdir())), bool(failure))
            self.assertIn("Scankern: Python", out)
            self.assertEqual("SENTINEL-MISCHLAUF" in out, not failure)
            if failure:
                self.assertNotIn(" IW=", out + err)
                self.assertNotIn(3, self.bus.configured)
                self.assertNotIn("Bereitschaft bestätigt · S2", err)
                self.assertEqual("Keine Lauffreigabe" in err, failure != "reject")
            self.assertEqual(self.bus.dx, 18 if not failure else 2 if failure == "reject" else 4)
            self.assertTrue(all(not any(r.du) for r in self.bus.requests if r.kind == "dx"))

    def test_missing_ack_or_watchdog_means_no_process_data(self):
        for field in ("fail_ack", "watchdog"):
            self.bus = Bus()
            setattr(self.bus, field, field == "fail_ack")
            with self.assertRaisesRegex(cli.WireError, "nicht bestätigt"):
                self.drive()
            self.assertEqual(self.bus.dx, 0)

    def test_lost_or_short_input_ends_without_scan_and_tries_shutdown(self):
        for field in ("lost", "short"):
            self.bus = Bus()

            def fail(req):
                setattr(self.bus, field, self.bus.dx == 7)
            self.bus.before_reply = fail
            with patch.object(ProfileScan, "evaluate") as scan, self.assertRaisesRegex(cli.WireError, "Data_Exchange"):
                self.drive()
            scan.assert_not_called()
            self.assertEqual(self.bus.dx, 8 + 6)

    def test_foreign_master_stops_even_shutdown_traffic(self):
        self.bus.foreign = True
        with self.assertRaisesRegex(cli.WireError, "nicht exklusiv"):
            self.drive()
        self.assertEqual(self.bus.dx, 1)

    def test_arrival_after_serialization_prevents_configuration_or_shutdown_write(self):
        for stage in ("prm", "dx"):
            self.bus = Bus()

            def receive(req):
                if req.kind == stage and (stage == "prm" or self.bus.dx == 12):
                    self.bus.rx = b"x"

            self.bus.before_write = receive
            with self.assertRaisesRegex(cli.WireError, "Sendevorbereitung"):
                self.drive()
            self.assertEqual(len(self.bus.requests), 6 if stage == "prm" else 27)

    def test_partial_configuration_only_finishes_verified_stations(self):
        def stop(req):
            if req.kind == "prm" and req.da == 2:
                self.bus.cancel = True

        self.bus.before_write = stop
        with self.assertRaisesRegex(cli.WireError, "nicht bestätigt"):
            self.drive()
        self.assertEqual([r.da for r in self.bus.requests if r.kind == "dx"], [1, 1])
        self.assertEqual(self.bus.configured, {1})

    def test_stop_after_serialization_prevents_normal_write(self):
        for stage in ("diag", "cfg", "dx"):
            self.bus = Bus()

            def stop(req):
                if req.kind == stage and (stage != "dx" or self.bus.dx == 7):
                    self.bus.cancel = True
            self.bus.before_write = stop
            with self.assertRaises((cli._Stop, cli.WireError)):
                self.drive()
            if stage == "dx":
                self.assertEqual(self.bus.dx, 7 + 6)
                self.assertEqual(self.bus.requests[-6].da, 1)
            else:
                self.assertFalse(any(r.kind == stage for r in self.bus.requests))

    def test_generation_clock_and_delay_after_scan_drop_result(self):
        for reason in ("clock", "timeout", "generation"):
            self.bus = Bus()

            def hook(scan):
                original = scan.evaluate

                def after(*args, **kwargs):
                    result = original(*args, **kwargs)
                    if reason == "generation":
                        scan._core.set_mode("STOP")
                        scan._core.set_mode("RUN")
                    else:
                        self.bus.now += .300 if reason == "timeout" else -.001
                    return result

                scan.evaluate = after

            with patch.object(cli.ShadowTrace, "record") as record, self.assertRaises(cli.WireError):
                self.drive(hook=hook)
            record.assert_not_called()
            self.assertEqual(self.bus.dx, 9 + (0 if reason == "clock" else 6))

    def test_deadline_after_serialization_and_stop_during_reply(self):
        for stage in ("write", "receive"):
            self.bus = Bus()

            def trip(req):
                if req.kind == "dx" and self.bus.dx == 7:
                    if stage == "write":
                        self.bus.now += .300
                    else:
                        self.bus.cancel = True
            if stage == "write":
                self.bus.before_write = trip
            else:
                self.bus.before_reply = trip
            with patch.object(ProfileScan, "evaluate") as scan, self.assertRaises((cli.WireError, cli._Stop)):
                self.drive()
            scan.assert_not_called()
            self.assertEqual(self.bus.dx, 13 if stage == "write" else 14)

    def test_receive_stall_blocks_further_dx_even_during_shutdown(self):
        for at in (8, 13):
            self.bus = Bus()
            original = self.bus.read
            empty = 0

            def read(n):
                nonlocal empty
                if self.bus.dx == at:
                    empty += 1
                    if empty > 4:
                        raise AssertionError("Testgrenze")
                    return b""
                return original(n)

            self.bus.read = read
            with TemporaryDirectory() as root, patch.object(cli.shadow_lock, "_ROOT", Path(root)):
                code, _, err = self.confirmed()
                self.assertTrue(list(Path(root).iterdir()))
            self.assertEqual((code, empty, self.bus.dx), (1, 4, at), err)
            self.assertIn("FDL-Empfangsuhr steht", err)

    def test_stop_on_empty_dx_read_still_checks_late_response(self):
        for extra in (False, True):
            self.bus = Bus()
            original = self.bus.read
            delayed = False

            def read(n):
                nonlocal delayed
                if self.bus.dx == 8 and not delayed:
                    delayed = self.bus.cancel = True
                    self.bus.now += .005
                    if extra:
                        self.bus.rx += b"T"
                    return b""
                return original(n)

            self.bus.read = read
            with patch.object(ProfileScan, "evaluate") as scan, self.assertRaises((cli.WireError, cli._Stop)):
                self.drive()
            scan.assert_not_called()
            self.assertEqual((self.link._contended, self.bus.dx), (extra, 8 if extra else 14))

    def test_scan_to_scan_budget_includes_previous_computation(self):
        # 45 ms E/A + 200 ms Rechnen sind noch zulässig. Die nächste Runde
        # dauert für sich <300 ms, überschreitet aber die vorherige Scanfrist.
        def delayed(req):
            if req.kind == "dx" and self.bus.dx == 9:
                self.bus.now += .100

        self.bus.before_reply = delayed

        def hook(scan):
            original = scan.evaluate

            def slow(*args, **kwargs):
                result = original(*args, **kwargs)
                self.bus.now += .200
                return result
            scan.evaluate = slow

        with patch.object(cli.ShadowTrace, "record", autospec=True, side_effect=cli.ShadowTrace.record) as record, \
                self.assertRaisesRegex(cli.WireError, "Zeitgrenze"):
            self.drive(hook=hook)
        self.assertEqual(record.call_count, 1)
        self.assertEqual(self.bus.dx, 10 + 6)

    def test_shutdown_deadline_includes_stop_and_last_response(self):
        for stage, delta in (("stop", 0), ("reply", -1), ("reply", 0)):
            self.bus = Bus()
            now = 0

            def hook(scan):
                stop = scan.stop

                def delayed():
                    nonlocal now
                    stop()
                    if stage == "stop":
                        now += 600_000_000

                scan.stop = delayed

            def delay_reply(req):
                nonlocal now
                if self.bus.dx == 17:
                    now += 600_000_000 + delta

            self.bus.before_reply = delay_reply
            with patch.object(cli, "monotonic_ns", lambda: now):
                if delta < 0:
                    self.assertEqual(self.drive(hook=hook).count, 2)
                else:
                    with self.assertRaisesRegex(cli.WireError, "Abschluss-Nulltransfer.*Zeitgrenze"):
                        self.drive(hook=hook)
            self.assertEqual(self.bus.dx, 12 if stage == "stop" else 18)

    def test_shutdown_missing_response_and_time_budget_are_not_success(self):
        def lose(req):
            self.bus.lost = self.bus.dx >= 12
        self.bus.before_reply = lose
        with self.assertRaisesRegex(cli.WireError, "Abschluss-Nulltransfer"):
            self.drive()
        self.assertEqual(self.bus.dx, 13)  # Kein weiterer Request nach ungeklärter Abschlussantwort.
        self.bus = Bus()
        with self.assertRaisesRegex(cli.WireError, "Zeitgrenze"):
            self.drive(rounds=256)
        self.assertLess(self.bus.now, 12)

    def test_reuse_and_out_of_bounds_rejected_without_new_traffic(self):
        scan = ProfileScan(encode())
        with cli._ShadowLink("synthetic", scan) as link:
            for n in (False, 0, 257):
                with self.assertRaises(cli.WireError):
                    link.run(n, lambda: False)
            self.assertEqual(self.bus.requests, [])
            link.run(1, lambda: False)
            previous = len(self.bus.requests)
            with self.assertRaises(cli.WireError):
                link.run(1, lambda: False)
            self.assertEqual(len(self.bus.requests), previous)

    def test_pinned_port_requires_character_device_and_closes_on_failure(self):
        for mode, valid in ((live_wire.stat.S_IFREG, False), (live_wire.stat.S_IFCHR, True)):
            with (patch.object(live_wire.os, "open", return_value=33) as opened,
                  patch.object(live_wire.os, "fstat", return_value=SimpleNamespace(st_mode=mode)),
                  patch.object(live_wire.os, "close") as closed):
                with self.assertRaises(OSError if valid else ValueError):
                    with cli._pinned_port("/synthetic") as path:
                        self.assertTrue(valid)
                        self.assertEqual(path, "/proc/self/fd/33")
                        raise OSError("fake")
                opened.assert_called_once_with("/synthetic", live_wire.os.O_PATH | live_wire.os.O_CLOEXEC)
                closed.assert_called_once_with(33)

    def invoke(self, args, *, tty=False, answer=""):
        raw = encode()
        out, err = StringIO(), StringIO()
        out.isatty = lambda: tty
        with TemporaryDirectory() as tmp:
            profile = Path(tmp) / "p.json"
            profile.write_bytes(raw)
            with (redirect_stdout(out), redirect_stderr(err),
                  patch.object(cli.sys, "stdin", SimpleNamespace(isatty=lambda: tty)),
                  patch("builtins.input", return_value=answer),
                  patch.object(cli, "_pinned_port", return_value=nullcontext("synthetic")) as device,
                  patch.object(cli.secrets, "token_hex", return_value="ab"*8),
                  patch.object(cli.signal, "signal")):
                try:
                    code = cli.main([str(profile), *args])
                except SystemExit as exc:
                    code = exc.code
        return code, out.getvalue(), err.getvalue(), device.call_count

    def confirmed(self):
        key = f"NULLRUN M0 S1 S2 S3 2 {sha256(encode()).hexdigest()[:12]} " + "ab"*8
        code, result, err, calls = self.invoke(["--port", "/synthetic", "--rounds", "2"],
                                               tty=True, answer=key)
        self.assertEqual(calls, 1)
        self.assertTrue(self.bus.closed)
        self.assertNotIn(key, result + err)
        if code:
            self.assertNotIn("vollständige Scans", result)
            self.assertNotIn("SENTINEL-MISCHLAUF", result + err)
            self.assertNotIn(" IW=", result + err)
            self.assertNotIn("Versuch beendet", result + err)
        return code, result, err

    def test_unexpected_output_on_input_only_station_keeps_lock_and_discards_report(self):
        import runtime
        original = runtime._scan_stateless

        def inject(plan, inputs, outputs):
            original(plan, inputs, outputs)
            if inputs[3] & (1 << 31):
                outputs[3] = 1

        with patch.object(runtime, "_scan_stateless", inject):
            code, _, err = self.confirmed()
        self.assertEqual(code, 1)
        self.assertIn("S3: Sollabbild passt nicht zum Stationsprofil.", err)
        self.assertIn("Beide Abschlussrunden beantwortet", err)
        self.assertTrue((self.root / cli.shadow_lock._NAME).is_file())
        self.assertEqual(len(self.bus.dx_frames), 15)
        self.assertEqual([r.du for r in self.bus.requests if r.kind == "dx"], [bytes(2), bytes(2), b""] * 5)

    def test_first_fault_and_shutdown_failure_are_separate_and_ordered(self):
        self.bus.before_reply = lambda req: setattr(self.bus, "lost", self.bus.dx >= 7)
        stamps = [2_999_999_999, 1_000_000_000] + [0]*6
        with patch.object(shadow_events, "time_ns", side_effect=stamps):
            code, out, err = self.confirmed()
        self.assertEqual(code, 1)
        self.assertNotIn("Prüfprotokoll", out)
        self.assertIn("01 · 1970-01-01T00:00:02.999Z · Start bestätigt", err)
        self.assertIn("02 · 1970-01-01T00:00:01.000Z · Bereitschaft bestätigt · S1", err)
        self.assertLess(err.index("Rechenrunde 1 · S2: Data_Exchange"), err.index("Abschlussfehler"))
        self.assertIn("nicht bestätigt: S1: Data_Exchange", err)
        self.assertEqual(err.count("Data_Exchange"), 2)
        self.assertIn("Versuch fehlgeschlagen", err)
        self.assertNotIn("Beide Abschlussrunden beantwortet", err)

    def test_setup_deadlines_include_decoder_without_renewal(self):
        # Kontrollierte Prüfuhr unabhängig von den Antwortfenstern der Leitung.
        for start, limit in ((0, 300_000_000), (3_900_000_000, 4_000_000_000)):
            for station in (1, 2, 3):
                for delta in (-1, 0):
                    with self.subTest(start=start, station=station, delta=delta):
                        self.bus = Bus()
                        now = 0
                        decode = self.bus.diag

                        def clock_step(frame):
                            nonlocal now
                            reply = decode(frame)
                            if reply.masterAddr == 255:
                                now = start
                            elif frame.sa == station:
                                now = limit + delta
                            return reply

                        self.bus.diag = clock_step
                        with TemporaryDirectory() as root, patch.object(cli.shadow_lock, "_ROOT", Path(root)), \
                                patch.object(cli, "monotonic_ns", lambda: now):
                            code, out, err = self.confirmed()
                            self.assertEqual(bool(list(Path(root).iterdir())), delta == 0)
                        if delta < 0:
                            self.assertEqual((code, self.bus.dx), (0, 18), err)
                            self.assertEqual(out.count("Bereitschaft bestätigt · S"), 3)
                        else:
                            self.assertEqual(code, 1)
                            self.assertIn(f"Abschluss-Nulltransfer · S{station} · Zeitgrenze", err)
                            self.assertEqual(err.count("Bereitschaft bestätigt · S"), station - 1)
                            self.assertIn("einschließlich Station ohne Lauffreigabe", err)
                            addresses = list(range(1, station + 1))
                            self.assertEqual(self.bus.configured, set(addresses))
                            self.assertEqual([r.da for r in self.bus.requests if r.kind == "dx"], addresses * 2)

    def test_stop_generation_during_initial_or_ready_diagnosis(self):
        for ready in (False, True):
            self.bus = Bus()
            decode = self.bus.diag

            def stop(frame):
                reply = decode(frame)
                if frame.sa == 2 and (reply.masterAddr == 0) == ready:
                    self.scan.stop()
                return reply

            self.bus.diag = stop
            with patch.object(ProfileScan, "evaluate") as scan, self.assertRaisesRegex(cli.WireError, "STOP-Generation"):
                self.drive()
            scan.assert_not_called()
            self.assertEqual(self.bus.configured, {1, 2} if ready else set())
            self.assertEqual([r.da for r in self.bus.requests if r.kind == "dx"], [1, 2] * 2 if ready else [])
            if not ready:
                self.assertEqual(len(self.bus.requests), 2)

    def test_readiness_event_rechecks_after_wall_clock(self):
        for failure in ("stop", "delay"):
            self.bus = Bus()

            def stamp():
                if self.bus.configured == {1}:
                    if failure == "stop":
                        cli.signal.signal.call_args_list[0].args[1](cli.signal.SIGINT, None)
                    else:
                        self.bus.now += .301
                return 0

            with TemporaryDirectory() as root, patch.object(cli.shadow_lock, "_ROOT", Path(root)), \
                    patch.object(shadow_events, "time_ns", stamp):
                code, _, err = self.confirmed()
                self.assertTrue(list(Path(root).iterdir()))
            self.assertEqual((code, self.bus.dx), (1, 2), err)
            self.assertIn("Abbruch angefordert" if failure == "stop" else "Zeitgrenze", err)
            self.assertIn("Keine Lauffreigabe", err)
            self.assertNotIn("Bereitschaft bestätigt", err)

    def test_invalid_clock_never_starts_or_confirms_shutdown(self):
        for invalid in (False, -1, float("nan"), None):
            self.bus = Bus()
            with patch.object(cli, "monotonic_ns", return_value=invalid), \
                    self.assertRaisesRegex(cli.WireError, "Ungültige Prüfuhr"):
                self.drive()
            self.assertFalse(self.bus.requests)
        for invalid in (float("nan"), 0):
            self.bus = Bus()

            def clock():
                if self.bus.configured == {1} and self.bus.pending.kind == "diag":
                    return invalid
                return round(self.bus.now * 1e9)

            with patch.object(cli, "monotonic_ns", clock), self.assertRaisesRegex(cli.WireError, "Prüfuhr"):
                self.drive()
            self.assertEqual(self.bus.dx, 0)

    def test_write_guard_counts_stop_query_and_checks_generation_after_clock(self):
        original = cli._ShadowLink._write_guard
        for failure in ("time", "stop"):
            self.bus = Bus()

            def intercept(link, latest):
                def cancel():
                    if failure == "time":
                        self.bus.now = 4
                    return False

                def clock():
                    if failure == "stop":
                        self.scan.stop()
                    return round(self.bus.now * 1e9)

                with patch.object(link, "_cancel", cancel), patch.object(cli, "monotonic_ns", clock):
                    return original(link, latest)

            with patch.object(cli._ShadowLink, "_write_guard", intercept), \
                    self.assertRaisesRegex(cli.WireError, "Zeitgrenze" if failure == "time" else "STOP-Generation"):
                self.drive()
            self.assertFalse(self.bus.requests)

    def test_dx_requires_same_payload_as_received_even_without_native_check(self):
        for at in (1, 7, 9, 13):
            for fault in ("decoded", "width", "address", "fc", "checksum", "end"):
                with self.subTest(at=at, fault=fault):
                    self.bus = Bus()
                    write = self.bus.write

                    def change(raw):
                        length = write(raw)
                        if self.bus.dx == at:
                            if fault == "width":
                                self.bus.frame.du = b"\x01"
                            elif fault == "decoded":
                                data = bytearray(self.bus.frame.du)
                                data[0] ^= 1
                                self.bus.frame.du = data
                            else:
                                i = {"address": 5, "fc": 6, "checksum": -2, "end": -1}[fault]
                                data = bytearray(self.bus.rx)
                                data[i] ^= 1
                                if i > 0:
                                    data[-2] = sum(data[4:-2]) % 256
                                self.bus.rx = bytes(data)
                        return length

                    self.bus.write = change
                    with self.assertRaises(cli.WireError):
                        self.drive()
                    self.assertTrue(self.link._contended)
                    self.assertEqual(self.bus.dx, at)

    def test_valid_dx_with_wrong_plan_width_still_attempts_final_zeros(self):
        for at, size in ((1, 4), (3, 2)):
            with self.subTest(station=at):
                self.bus = Bus()
                write = self.bus.write

                def change(raw):
                    length = write(raw)
                    if self.bus.dx == at:
                        self.bus.frame.du = bytes(size)
                        body = bytes((0, at, 8)) + self.bus.frame.du
                        self.bus.rx = bytes((104, len(body), len(body), 104)) + body + bytes((sum(body), 22))
                    return length

                self.bus.write = change
                with self.assertRaisesRegex(cli.WireError, "Data_Exchange"):
                    self.drive()
                self.assertFalse(self.link._contended)
                self.assertEqual(self.bus.dx, at + 6)
                self.assertEqual([r.da for r in self.bus.requests[-6:]], [1, 2, 3] * 2)

    def test_unreadable_prefix_cannot_hide_foreign_frame_before_shutdown(self):
        for fault in ("size", "decode"):
            self.bus = Bus()
            write = self.bus.write

            def inject(raw):
                result = write(raw)
                if self.bus.dx == 1:
                    self.bus.rx = b"b"*8 + b"m"*8
                return result

            def size(raw):
                if fault == "size" and raw.startswith(b"b"):
                    raise ValueError("Format")
                return 1 if raw == b"\xe5" else 8

            def decode(raw):
                if raw == b"b"*8:
                    raise ValueError("Prüfsumme")
                if raw == b"m"*8:
                    return SimpleNamespace(sd=220)
                return self.bus.frame

            def install(scan):
                self.link._fdl.FdlError = ValueError
                self.link._fdl.FdlTelegram.getSizeFromRaw = size
                self.link._fdl.FdlTelegram.fromRawData = decode

            self.bus.write = inject
            with self.assertRaisesRegex(cli.WireError, "nicht exklusiv"):
                self.drive(hook=install)
            self.assertTrue(self.link._contended)
            self.assertEqual(self.bus.dx, 1)

    def test_partial_readiness_never_claims_full_shutdown(self):
        self.bus.before_reply = lambda req: setattr(self.bus, "fail_ack", req.kind == "cfg" and req.da == 2)
        code, _, err = self.confirmed()
        self.assertEqual(code, 1)
        self.assertIn("Parametrierung · S2", err)
        self.assertIn("Nulltransfer nicht bestätigt", err)
        self.assertIn("Beide Abschlussrunden beantwortet · nur Stationen mit bestätigter Bereitschaft", err)
        self.assertEqual(err.count("Bereitschaft bestätigt · S"), 1)
        self.assertEqual([r.da for r in self.bus.requests if r.kind == "dx"], [1, 1])

    def test_no_os_details_in_wrapped_configuration_and_shutdown_errors(self):
        for stage in ("cfg", "dx"):
            self.bus = Bus()

            def fail(req):
                if req.kind == stage and (stage == "cfg" or self.bus.dx == 12):
                    raise OSError("interner Pfad")

            self.bus.before_reply = fail
            # Zwei unabhängige Fehlerfälle, jeweils in einer eigenen Installation.
            (self.root / stage).mkdir(mode=0o700)
            with patch.object(cli.shadow_lock, "_ROOT", self.root / stage):
                code, _, err = self.confirmed()
            self.assertEqual(code, 1)
            self.assertNotIn("interner Pfad", err)
            self.assertIn("Lokaler E/A-Fehler", err)
            self.assertIn("Parametrierung" if stage == "cfg" else "Abschlussfehler", err)

    def test_wall_clock_failure_neither_stops_scan_nor_prevents_shutdown(self):
        with patch.object(shadow_events, "time_ns", side_effect=OSError):
            code, out, err = self.confirmed()
        self.assertEqual((code, err, self.bus.dx), (0, "", 18))
        self.assertIn("UTC unbekannt", out)
        self.assertIn("Versuch beendet · Rechenrunden: 2", out)
        self.assertIn("Dateiaufruf · Datei SHA-256: " + sha256(encode()).hexdigest(), out)

    def test_report_rendered_only_after_close_and_distinct_per_attempt(self):
        render = shadow_events.ShadowEvents.report
        states = []

        def closed(log):
            states.append(self.bus.closed)
            return render(log)

        with patch.object(shadow_events.ShadowEvents, "report", closed):
            first = self.confirmed()[1]
            self.bus = Bus()
            self.bus.foreign = True
            second = self.confirmed()[2]
        self.assertEqual(states, [True, True])
        self.assertNotEqual(first.partition("Lauf ")[2][:16], second.partition("Lauf ")[2][:16])
        self.assertIn("Vorrunde 1", second)
        self.assertIn("nicht exklusiv", second)
        self.assertEqual(self.bus.dx, 1)

    def test_bounded_events_control_characters_and_no_os_error_details(self):
        events = shadow_events.ShadowEvents("a"*64, None)
        events.mark("Fehler", error=cli.WireError("\x1b[2J\n" + "x"*500))
        events.mark("E/A", error=OSError("interner Pfad"))
        for i in range(20):
            events.mark("Phase", number=i)
        report = events.report()
        self.assertNotIn("\x1b", report)
        self.assertNotIn("x"*321, report)
        self.assertNotIn("interner Pfad", report)
        self.assertEqual(len(report.splitlines()), 18)
        self.assertTrue(report.endswith("Protokoll unvollständig."))

    def test_cli_plan_only_and_confirmation_binds_project_and_rounds(self):
        code, result, _, calls = self.invoke([])
        self.assertEqual((code, calls), (0, 0))
        self.assertIn("Nur Plananzeige", result)
        self.assertNotIn("SENTINEL-MISCHLAUF", result)
        self.assertNotIn("Prüfprotokoll", result)
        args = ["--port", "/synthetic", "--rounds", "2"]
        key = f"NULLRUN M0 S1 S2 S3 2 {sha256(encode()).hexdigest()[:12]} " + "ab"*8
        self.assertEqual(self.invoke(args, answer=key)[0], 2)
        self.assertEqual(self.invoke(args + ["--rounds", "1"], tty=True)[0], 2)
        self.assertEqual(self.invoke(args + ["--enable-outputs"], tty=True)[0], 2)
        for old in (key[:-1], key.replace("S3 2", "S3 1"), key.replace("ab"*8, "cd"*8)):
            code, _, _, calls = self.invoke(args, tty=True, answer=old)
            self.assertEqual((code, calls), (1, 0))
        self.assertFalse(self.bus.requests)
        code, result, err, calls = self.invoke(args, tty=True, answer=key)
        self.assertEqual((code, calls), (0, 1), err)
        self.assertIn("STOP", result)
        self.assertIn("berechnet=32768", result)
        run = result.split("Prüfprotokoll · Lauf ")[1].split()[0]
        canonical = json.dumps(json.loads(encode()), sort_keys=True, separators=(",", ":")).encode()
        self.assertEqual(result.splitlines()[-1], f"SENTINEL-MISCHLAUF 1 {run} - 2 "
                         f"{sha256(encode()).hexdigest()} {sha256(canonical).hexdigest()}")
        self.assertTrue(self.bus.closed)

    def test_incomplete_trace_never_yields_receipt(self):
        with patch.object(cli._ShadowLink, "run", return_value=SimpleNamespace(count=1)):
            key = f"NULLRUN M0 S1 S2 S3 2 {sha256(encode()).hexdigest()[:12]} " + "ab"*8
            code, out, err, calls = self.invoke(["--port", "/synthetic", "--rounds", "2"], tty=True, answer=key)
        self.assertEqual((code, calls), (1, 1))
        self.assertTrue((self.root / cli.shadow_lock._NAME).is_file())
        self.assertIn("Anzahl der bestätigten Rechenrunden", err)
        self.assertNotIn("SENTINEL-MISCHLAUF", out + err)
