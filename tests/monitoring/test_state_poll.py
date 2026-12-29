"""GET /api/state: Speicher-HTTP ohne Listener, echte Scans unter kontrollierter Uhr."""

import json
from threading import Event, Thread
from unittest import TestCase, skipUnless
from unittest.mock import patch

import runtime
from tests.languages import test_flow
from tests.services import test_recipes
from tests.languages import test_sfc
from tests.monitoring import test_trace
from sentinel.monitoring.alarm_store import AlarmStore
from benchmarks.bench_rust_scan import flow_graph, pou_analog_program
from sentinel.monitoring.event_store import EventStore
from sentinel.projects.project_store import MAX_FILE_BYTES, _encode_project, build_runtime, decode_project, project_of
from runtime import Runtime, ScanError
from sentinel.native.rust_scan import LIBRARY, RustScan


STATE = "/api/state"
HEADER = "X-Sentinel-Event-Project"


class StatePoll(TestCase):
    def setUp(self):
        self.http = test_trace.SimulatorTraceTest()
        self.http.setUp()
        self.server = self.http.server
        self.server.events = EventStore()

    def conflict(self, response):
        code, headers, body = response
        self.assertEqual(code, 409)
        self.assertNotIn(HEADER, headers)
        self.assertEqual(set(json.loads(body)), {"error"})
        self.assertEqual(int(headers["Content-Length"]), len(body))

    def during_encoding(self, operation):
        encode = json.dumps
        calls = []

        def intercept(value, **options):
            if isinstance(value, dict) and "run_epoch" in value and not calls:
                self.assertFalse(self.server.lock.locked())
                calls.append(value)
                operation()
            return encode(value, **options)

        with patch("server.json.dumps", intercept):
            response = self.http.request_bytes(STATE)
        self.assertEqual(len(calls), 1)
        return response

    def test_stop_during_kop_projection(self):
        core = self.server.runtime = Runtime([a for a in range(126) if a != 2], clock_ns=lambda: 0)
        core.set_graph(flow_graph("KOP", 1024), symbols=[])
        core.set_mode("RUN")
        self.assertEqual(core.scan(dict.fromkeys(core.addresses, 255))[5], 65535)
        entered, release = Event(), Event()
        original = runtime.kop_observation
        results = []

        def pause(*args):
            entered.set()
            if not release.wait(3):
                raise AssertionError("Aufbereitung wartete auf STOP.")
            return original(*args)

        with patch("runtime.kop_observation", pause):
            worker = Thread(target=lambda: results.append(self.http.request_bytes(STATE)), daemon=True)
            worker.start()
            try:
                self.assertTrue(entered.wait(3))
                self.assertFalse(self.server.lock.locked())
                stop = self.http.api("/api/mode", data={"mode": "STOP"})
                self.assertEqual(stop["mode"], "STOP")
                self.assertFalse(any(row["outputs"] for row in stop["stations"]))
            finally:
                release.set()
                worker.join(3)
                self.assertFalse(worker.is_alive())
        self.conflict(results[0])
        self.assertNotIn("observation", self.http.api(STATE))

    def test_encoding_cannot_confirm_old_mode_even_after_immediate_restart(self):
        core = self.server.runtime
        core.set_mode("RUN")
        core.scan({0: 0, 5: 32768, 125: 0}, now_ns=0)
        epoch = self.http.api(STATE)["run_epoch"]
        self.conflict(self.during_encoding(lambda: self.http.api("/api/mode", data={"mode": "STOP"})))
        self.assertEqual(core.station_words()[1], (5, 32768, 0))
        self.assertNotEqual(epoch, self.http.api(STATE)["run_epoch"])
        self.conflict(self.during_encoding(lambda: self.http.api("/api/mode", data={"mode": "RUN"})))

        def restart():
            # Kein zwischenzeitlicher GET/POST erneuert die serverseitige Epoche.
            with self.server.lock:
                core.set_mode("STOP")
                core.set_mode("RUN")

        self.conflict(self.during_encoding(restart))
        self.assertEqual(core.mode, "RUN")

        def fail_scan():
            with self.server.lock, self.assertRaises(ScanError):
                core.scan({}, now_ns=1)

        self.conflict(self.during_encoding(fail_scan))
        self.assertIn("scan_error", self.http.api(STATE))
        self.conflict(self.during_encoding(self.server.done.set))

    def test_identical_and_different_replacement_do_not_leak_event_header(self):
        for same in (True, False):
            with self.subTest(same=same), patch("server.save_project"):
                project = project_of(self.server.runtime)
                event_id = self.server.events.project_id
                new = project if same else test_recipes.V2
                self.conflict(self.during_encoding(lambda: self.http.api(
                    "/api/project", data={**new, "expected": project})))
                status, headers, _ = self.http.request_bytes(STATE)
                self.assertEqual(status, 200)
                self.assertNotEqual(headers[HEADER], event_id)
                self.assertEqual(headers[HEADER], self.server.events.project_id)

    def test_input_or_invalidated_offer_discarded_even_for_same_word(self):
        self.server.runtime = build_runtime(test_recipes.V2)
        click = {"address": 9, "bit": 3, "value": True}
        self.conflict(self.during_encoding(lambda: self.http.api("/api/input", data=click)))
        self.server.local_recipes = True
        token = self.http.api(STATE)["recipe_token"]
        self.conflict(self.during_encoding(lambda: self.http.api("/api/input", data=click)))
        self.assertIsNone(self.server._recipe_confirmation)
        self.assertNotEqual(self.http.api(STATE)["recipe_token"], token)

    def test_limit_project_and_withdrawn_local_options(self):
        project = dict(test_recipes.V2)
        project["program"] += "(* Größe *)"
        size = len(_encode_project(build_runtime(project)))
        project["program"] += " " * (MAX_FILE_BYTES - size)
        raw = _encode_project(build_runtime(project))
        self.assertEqual(len(raw), MAX_FILE_BYTES)
        self.server.runtime = decode_project(raw)
        self.server.local_recipes = self.server.local_alarms = True
        self.server.alarms = AlarmStore()
        status, headers, body = self.http.request_bytes(STATE)
        self.assertEqual(status, 200)
        self.assertEqual(headers[HEADER], self.server.events.project_id)
        self.assertEqual(int(headers["Content-Length"]), len(body))
        state = json.loads(body)
        self.assertEqual(state["program"], project["program"])
        self.assertIn("recipe_token", state)
        self.assertIn("alarm_status", state)
        for option in ("local_recipes", "local_alarms"):
            self.conflict(self.during_encoding(lambda: setattr(self.server, option, False)))
        state = self.http.api(STATE)
        self.assertNotIn("recipe_token", state)
        self.assertNotIn("alarm_status", state)

    def test_following_tick_keeps_stamp_locals_words_and_alarm_from_one_capture(self):
        core = self.server.runtime = Runtime([5], clock_ns=lambda: 10)
        core.set_program("VAR M : BOOL; END_VAR M := NOT M; S5.Q0 := M;")
        self.server.local_alarms = True

        class SnapshotOnly(AlarmStore):
            @property
            def revision(self):
                raise AssertionError("Keine zweite Lesung des Alarmrings.")

        self.server.alarms = SnapshotOnly()
        self.server.alarms.tick(failed=True, running=False)
        core.set_mode("RUN")
        core.scan({5: 0}, now_ns=9)
        expected = self.http.api(STATE)
        render = runtime._render_state

        def next_tick(source, sample):
            self.assertFalse(self.server.lock.locked())
            test_trace.drive_ticks(self.server, 1)
            return render(source, sample)

        with patch("runtime._render_state", next_tick):
            self.assertEqual(self.http.api(STATE), expected)
        current = self.http.api(STATE)
        for state, seq, age, bit in ((expected, 1, 1, True), (current, 2, 0, False)):
            self.assertEqual(state["local_scan"], {"scan_seq": seq, "age_ms": age})
            self.assertIs(state["locals"]["M"], bit)
            self.assertEqual(state["stations"][0]["outputs"], int(bit))
            self.assertEqual(state["alarm_status"]["revision"], seq)
            self.assertIs(state["alarm_status"]["alarms"][0]["active"], bit)

    def test_render_and_json_failure_isolated(self):
        core = self.server.runtime
        core.set_mode("RUN")
        core.scan({0: 0, 5: 32768, 125: 0}, now_ns=7)
        expected = self.http.api(STATE)
        for func in ("runtime._render_state", "server.json.dumps"):
            with self.subTest(func=func), patch(func, side_effect=ValueError("intern")):
                code, headers, raw = self.http.request_bytes(STATE)
                self.assertEqual(code, 503)
                self.assertNotIn(HEADER, headers)
                self.assertEqual(set(json.loads(raw)), {"error"})
                self.assertNotIn(b"intern", raw)
            self.assertEqual(self.http.api(STATE), expected)
        self.assertEqual(self.http.api("/api/mode", data={"mode": "STOP"})["mode"], "STOP")

    def check_detached(self, backend):
        addresses, program = pou_analog_program(16, pid=True)
        analog = Runtime(addresses, clock_ns=lambda: 0)
        analog.set_program(program)
        cores = [analog, *(test_flow.clocked(draft, lambda: 0)
                           for draft in (test_flow.kop(), test_flow.fup(), test_sfc.example()))]
        for core in cores:
            if backend:
                core.enable_rust_scan(backend)
                self.assertIsNotNone(core._native_scan)
            core.set_mode("RUN")
            core.scan(dict.fromkeys(core.addresses, 1), now_ns=0)
            self.server.runtime = core
            before = core.state()
            image = core.capture_state()
            response = self.http.api(STATE)
            response.pop("run_epoch")
            if "locals" in before or "sfc" in before:
                self.assertEqual(response.pop("local_scan" if "locals" in before else "sfc_scan"),
                                 {"scan_seq": 1, "age_ms": 0})
            self.assertEqual(response, before)
            core.set_input(5, 0, False)
            self.assertFalse(image.matches(core))
            core.scan(dict.fromkeys(core.addresses, 0), now_ns=1)
            core.set_mode("STOP")
            self.assertFalse(image.matches(core))
            copy = image.render()
            self.assertEqual(copy, before)
            for value in copy.values():
                if isinstance(value, (list, dict)):
                    value.clear()
            self.assertEqual(image.render(), before)

    def test_detached_python(self):
        self.check_detached(None)

    @skipUnless(LIBRARY.is_file(), "Optionalen Rust-Kern zuerst lokal bauen.")
    def test_detached_native(self):
        self.check_detached(RustScan(force=True))
