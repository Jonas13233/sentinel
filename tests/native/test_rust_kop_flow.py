"""KOP-JSON in Rust: nur Speicher-HTTP und eingefrorene Simulatorproben."""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
from threading import Event, Thread
from unittest import TestCase, skipUnless
from unittest.mock import patch

from sentinel.monitoring.alarm_store import AlarmStore
from benchmarks.bench_rust_kop_flow import parallel
from benchmarks.bench_rust_scan import flow_graph
from benchmarks.bench_state_poll import prepare
from sentinel.projects.project_store import project_of
from sentinel.native.rust_kop_flow import RustKopFlow
from sentinel.native.rust_scan import LIBRARY, RustScan
import server
from tests.languages import test_flow
from tests.languages import test_sfc
from tests.monitoring import test_state_poll as poll


class Option(TestCase):
    def test_explicit_and_unavailable_before_simulator(self):
        for failure in (OSError("intern"), None):
            with (patch("sentinel.native.rust_kop_flow.ctypes.CDLL", side_effect=failure, return_value=object()) as load,
                  patch("server.Simulator") as simulator, redirect_stdout(io.StringIO()),
                  redirect_stderr(io.StringIO()) as errors, patch("server.signal.signal")):
                server.main([])
                load.assert_not_called()
                self.assertIsNone(simulator.call_args.kwargs["kop_encoder"])
                simulator.reset_mock()
                with self.assertRaises(SystemExit) as failed:
                    server.main(["--rust-kop-flow"])
                self.assertEqual(failed.exception.code, 1)
                self.assertIn("Rust-KOP-Encoder nicht verfügbar", errors.getvalue())
                self.assertNotIn("intern", errors.getvalue())
                simulator.assert_not_called()


@skipUnless(LIBRARY.is_file(), "Optionalen Rust-Kern zuerst lokal bauen.")
class KopFlow(TestCase):
    def setUp(self):
        self.case = poll.StatePoll()
        self.case.setUp()
        self.http = self.case.http
        self.sim = self.case.server
        self.encoder = self.sim.kop_encoder = RustKopFlow()
        self.native = RustScan(force=True)

    def test_independent_option(self):
        with patch("server.Simulator") as sim, patch("server.signal.signal"), redirect_stdout(io.StringIO()):
            server.main(["--rust-kop-flow"])
        options = sim.call_args.kwargs
        self.assertIsInstance(options["kop_encoder"], RustKopFlow)
        self.assertIsNone(options["rust_backend"])
        self.assertIsNone(options["trace_encoder"])

    def compare(self, *, native=True):
        with patch.object(self.sim, "kop_encoder", None):
            status, headers, body = self.http.request_bytes(poll.STATE)
        self.assertEqual(status, 200)
        with patch.object(self.encoder, "_encode", wraps=self.encoder._encode) as encode:
            actual, result, raw = self.http.request_bytes(poll.STATE)
        self.assertEqual(encode.call_count, int(native))
        self.assertEqual(actual, status)
        self.assertEqual(result[poll.HEADER], headers[poll.HEADER])
        self.assertEqual(int(result["Content-Length"]), len(body))
        self.assertEqual(raw, body)
        return json.loads(body)

    def test_threshold_aliases_and_independent_scan_sources(self):
        for backend in (None, self.native):
            for count in (127, 128):
                graph = flow_graph("KOP", 128)
                sections = graph["rungs"][0]["sections"]
                contacts = sections[0]["branches"][0][:count - 120]
                graph["rungs"][0]["sections"] = [{"branches": [contacts]}, *sections[1:]]
                core = self.sim.runtime = prepare([5], graph, backend)
                with self.subTest(native=bool(backend), count=count):
                    self.compare(native=count == 128)
                    core.set_input(5, 0, False)
                    state = self.compare(native=count == 128)
                    self.assertEqual(state["stations"][0]["inputs"], 254)
                    self.assertTrue(state["observation"]["rungs"][0]["coil"])
                    core.set_mode("STOP")
                    self.assertNotIn("observation", self.compare(native=False))

        self.encoder = self.sim.kop_encoder = RustKopFlow(force=True)
        example = json.loads((Path(__file__).resolve().parents[2] / "examples/kontaktplan.json").read_bytes())
        for draft in (test_flow.kop(), example):
            for backend in (None, self.native):
                core = self.sim.runtime = test_flow.clocked(draft, lambda: 5)
                if backend:
                    core.enable_rust_scan(backend)
                core.set_mode("RUN")
                for word in range(64):
                    core.scan({5: word})
                    self.compare()

    def test_full_parallel_and_series_with_alarm_and_event_header(self):
        self.sim.local_alarms = True
        self.sim.alarms = AlarmStore(clock_ms=lambda: 0)
        self.sim.alarms.tick(failed=True, running=False)
        addresses = [a for a in range(125, -1, -1) if a != 2]
        eight = [test_flow.contact(i, bool(i % 2)) for i in range(8)]
        branches = test_flow.section(*([eight] * 8))
        maximal = test_flow.project("KOP", rungs=[test_flow.rung(i, branches) for i in range(16)])
        for backend in (None, self.native):
            for graph in (parallel(), maximal["graph"], flow_graph("KOP", 1024)):
                core = self.sim.runtime = prepare(addresses, graph, backend)
                for word in (0, 65535, 85, 0xA55A):
                    core.scan(dict.fromkeys(addresses, word), now_ns=10)
                    state = self.compare()
                    self.assertEqual(state["alarm_status"]["revision"], 1)
                    self.assertEqual(len(state["observation"]["rungs"]), 16)

    def test_no_codec_without_valid_kop_sample_or_for_writes(self):
        core = self.sim.runtime = prepare([5], flow_graph("KOP", 128), self.native)
        with patch.object(self.encoder, "_encode", side_effect=AssertionError) as encode:
            self.http.api(poll.STATE, headers={"Host": "foreign.invalid"}, status=403)
            self.http.api("/api/input", data={"address": 5, "bit": 0, "value": False})
            with patch.object(core, "_clock_ns", return_value=-1):
                self.assertNotIn("observation", self.http.api(poll.STATE))
            self.http.api("/api/mode", data={"mode": "STOP"})
            core.set_mode("RUN")
            self.assertNotIn("observation", self.http.api(poll.STATE))
            for draft in (test_flow.fup(), test_sfc.example()):
                core = self.sim.runtime = test_flow.clocked(draft, lambda: 0)
                core.set_mode("RUN")
                core.scan({5: 1})
                self.http.api(poll.STATE)
            self.sim.runtime = prepare([5], "S5.Q0 := S5.I0;", None)
            self.http.api(poll.STATE)
            encode.assert_not_called()

    def test_stop_at_native_boundary_rejects_pending_get(self):
        core = self.sim.runtime = prepare([5], flow_graph("KOP", 1024), self.native)
        entered, release = Event(), Event()
        original = self.encoder._encode
        responses = []

        def paused(*args):
            entered.set()
            if not release.wait(3):
                raise AssertionError("Encoder wartete auf STOP.")
            return original(*args)

        with patch.object(self.encoder, "_encode", paused):
            reader = Thread(target=lambda: responses.append(self.http.request_bytes(poll.STATE)), daemon=True)
            reader.start()
            try:
                self.assertTrue(entered.wait(3))
                self.assertFalse(self.sim.lock.locked())
                self.assertEqual(core.station_words(), ((5, 255, 65535),))
                self.http.api("/api/mode", data={"mode": "STOP"})
                self.assertEqual(core.station_words(), ((5, 255, 0),))
                with patch("server.save_project"):
                    project = project_of(core)
                    self.http.api("/api/project", data={**project, "expected": project})
            finally:
                release.set()
                reader.join(3)
                self.assertFalse(reader.is_alive())
        self.case.conflict(responses[0])
        self.compare(native=False)

    def test_restart_and_rights_rechecked_after_native_encoding(self):
        core = self.sim.runtime = prepare([5], parallel(), None)
        self.sim.local_alarms = True
        self.sim.alarms = AlarmStore()
        self.compare()
        self.case.conflict(self.case.during_encoding(lambda: setattr(self.sim, "local_alarms", False)))

        def restart():
            with self.sim.lock:
                core.set_mode("STOP")
                core.set_mode("RUN")
                core.scan({5: 255}, now_ns=9)

        self.case.conflict(self.case.during_encoding(restart))
        self.compare()

    def test_malformed_image_and_bad_returns_fail_without_replay(self):
        core = self.sim.runtime = prepare([5], flow_graph("KOP", 128), self.native)
        plan = core._instructions
        data = core._observation[-1]
        for sample in ((), data[:-1], data + (True,), data[:-1] + (2,)):
            with self.assertRaises(ValueError):
                self.encoder(sample, plan)
        nested = prepare([5], flow_graph("KOP", 128), None)._observation[-1]
        for sample in (nested[:-1], ((nested[0][0], not nested[0][1]), nested[1])):
            with self.assertRaises(ValueError):
                self.encoder(sample, plan)
        before = core.state()
        for result in (-1, -2, 0, 1, 65537):
            with patch.object(self.encoder, "_encode", return_value=result) as encode:
                self.assertEqual(set(self.http.api(poll.STATE, status=503)), {"error"})
                encode.assert_called_once()
            self.assertEqual(core.state(), before)
        self.compare()

    def test_invalid_json_with_correct_envelope_and_counts_rejected(self):
        core = self.sim.runtime = prepare([5], flow_graph("KOP", 128), self.native)
        native = self.encoder._encode

        def corrupt(*args):
            n = native(*args)
            out = args[-2]
            out[:n] = out[:n].replace(b"true", b"trux", 1)
            return n

        for warm in (False, True):
            with self.subTest(warm=warm), patch.object(self.encoder, "_encode", corrupt):
                code, headers, body = self.http.request_bytes(poll.STATE)
                self.assertEqual(code, 503)
                self.assertNotIn(poll.HEADER, headers)
                self.assertEqual(set(json.loads(body)), {"error"})
            self.assertEqual(core.mode, "RUN")
            self.compare()

    def test_json_error_does_not_retry_the_failing_serializer(self):
        self.sim.runtime = prepare([5], parallel(), None)
        for warm in (False, True):
            with self.subTest(warm=warm), patch("server.json.dumps", side_effect=ValueError("intern")) as dump:
                status, headers, raw = self.http.request_bytes(poll.STATE)
                self.assertEqual(status, 503)
                self.assertEqual(set(json.loads(raw)), {"error"})
                self.assertNotIn(poll.HEADER, headers)
                dump.assert_called_once()
            self.compare()
