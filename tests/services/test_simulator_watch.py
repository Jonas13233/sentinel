"""Taktüberwachung am Engineering-Simulator: echte API und Ticks, keine Listener."""

from http.server import ThreadingHTTPServer
import json
from pathlib import Path
from threading import Event, Thread
from unittest import TestCase, skipUnless
from unittest.mock import patch

from sentinel.projects.project_store import project_of
from runtime import Runtime
from sentinel.native.rust_scan import LIBRARY, RustScan
import server
from tests.protocols import test_modbus_service
from tests.services import test_recipes
from tests.monitoring import test_trace


LIMIT = 1_500_000_000
STATE = "/api/state"
MODE = "/api/mode"
RUN = {"mode": "RUN"}
STOP = {"mode": "STOP"}
HEADER = "X-Sentinel-Event-Project"


class SimulatorWatch(TestCase):
    def setUp(self):
        def memory(sim, address, handler):
            self.assertIs(handler, server.Handler)
            sim.server_address, sim.server_port = address, address[1]

        self.now = 0
        self.core = Runtime((5,), clock_ns=lambda: self.now)
        self.core.set_program("S5.Q0 := S5.I0;")
        self.core.set_input(5, 0, True)
        self.http = test_trace.SimulatorTraceTest()
        self.api = self.http.api
        close = patch.object(ThreadingHTTPServer, "server_close")
        close.start()
        self.addCleanup(close.stop)
        with (patch.object(ThreadingHTTPServer, "__init__", memory),
              patch("server.load_project", return_value=self.core),
              patch("server.threading.Thread") as thread,
              patch("server.time.monotonic_ns", lambda: self.now)):
            thread.return_value.ident = None
            self.sim = self.http.server = server.Simulator(bind="127.0.0.1", local_alarms=True)
        self.addCleanup(self.sim.server_close)

    def cycle(self):
        test_trace.drive_ticks(self.sim, 1)

    def start(self):
        epoch = self.api(STATE)["run_epoch"]
        self.api(MODE, data={**RUN, "run_epoch": epoch, "expected": project_of(self.core)})
        self.cycle()
        self.assertEqual(self.core.station_words(), ((5, 1, 1),))
        return epoch

    def stopped(self):
        self.assertEqual(self.core.mode, "STOP")
        self.assertEqual(self.core.station_words(), ((5, 1, 0),))
        self.assertEqual(self.core.scan_error_code, "TIME")

    def denied(self, path, status, data=None):
        code, headers, body = self.http.request_bytes(path, data=data)
        self.assertEqual(code, status, body)
        self.assertNotIn(HEADER, headers)
        self.assertEqual(int(headers["Content-Length"]), len(body))
        value = json.loads(body)
        self.assertEqual(set(value), {"error"})
        return value["error"]

    def test_idle_deadline_without_browser_and_deliberate_restart(self):
        epoch = self.start()
        self.now = LIMIT - 1
        self.sim.check_cycle()
        self.assertEqual(self.api(STATE)["mode"], "RUN")
        self.now += 1
        self.sim.check_cycle()
        self.stopped()
        gen = self.core.stop_generation
        self.assertIn("Simulatortakt", self.denied(STATE, 503))
        self.denied(MODE, 503, RUN)
        self.denied("/api/input", 503, {"address": 5, "bit": 0, "value": False})
        self.assertEqual(self.core.stop_generation, gen)
        self.stopped()
        history = self.api("/api/events")["events"]
        self.assertEqual([x["kind"] for x in history], ["RUN", "SCAN_ERROR", "STOP"])
        self.assertIn("Simulatortakt", history[1]["message"])
        emergency = self.api(MODE, data=STOP)
        self.assertEqual(emergency["mode"], "STOP")
        with patch.object(self.core, "_clock_ns", return_value=-1):
            self.cycle()
        self.denied(STATE, 503)
        self.cycle()
        self.stopped()
        state = self.api(STATE)
        self.assertTrue(state["alarm_status"]["alarms"][0]["active"])
        for stale in (epoch, emergency["run_epoch"]):
            self.denied(MODE, 409, {**RUN, "run_epoch": stale})
        self.denied(MODE, 409, RUN)
        self.start()
        self.assertFalse(self.api(STATE)["alarm_status"]["alarms"][0]["active"])
        self.assertEqual(self.api("/api/events")["events"][-1]["kind"], "RECOVERED")
        self.api(MODE, data=STOP)
        self.denied(MODE, 409, RUN)

    def test_tardy_first_tick_runs_only_stop_and_does_not_repeat_run(self):
        self.start()
        self.now = LIMIT
        modes = []
        scan = self.core.scan

        def observe(*args, **kwargs):
            modes.append(self.core.mode)
            return scan(*args, **kwargs)

        with patch.object(self.core, "scan", observe):
            self.cycle()
            self.cycle()
        self.assertEqual(modes, ["STOP", "STOP"])
        self.stopped()
        self.assertIn("Simulatortakt", self.api(STATE)["scan_error"])
        self.assertIn("Simulatortakt", self.api("/api/events")["events"][1]["message"])
        self.denied(MODE, 409, RUN)

    def test_invalid_scan_sequence_never_renews_successful_tick(self):
        self.start()
        with patch.object(self.core, "_clock_ns", return_value=-1):
            for i in range(1, 32):
                self.now = i * 50_000_000
                self.cycle()
        self.assertEqual(self.sim.watch.last, 0)
        self.denied(MODE, 503, RUN)
        self.cycle()
        self.denied(MODE, 409, RUN)
        self.start()

    def test_busy_lock_does_not_hold_admission_and_late_record_becomes_gap(self):
        self.start()
        entered, release = Event(), Event()
        record = self.sim.trace.record
        errors = []

        def hold(*args):
            record(*args)
            entered.set()
            if not release.wait(3):
                errors.append("Warten auf Taktprüfung")

        def tick():
            try:
                self.cycle()
            except BaseException as exc:
                errors.append(exc)

        with patch.object(self.sim.trace, "record", hold):
            worker = Thread(target=tick, daemon=True)
            worker.start()
            try:
                self.assertTrue(entered.wait(3))
                self.now = LIMIT
                self.sim.check_cycle()
                self.assertIsNone(self.sim.modbus_snapshot((5,)))
            finally:
                release.set()
                worker.join(3)
            self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        self.stopped()
        first, last = self.api("/api/trace?address=5")["samples"]
        self.assertEqual((first["mode"], first["outputs"]), ("RUN", 1))
        self.assertEqual(last, dict(seq=2, t_us=None, mode="ERROR", inputs=None, outputs=None,
                                    stop_generation=self.core.stop_generation))
        self.denied(STATE, 503)
        self.cycle()
        self.assertEqual(self.api("/api/trace?address=5")["samples"][-1]["mode"], "STOP")

    def test_expired_first_sample_does_not_set_time_origin(self):
        self.api(MODE, data=RUN)
        tick = self.core.tick

        def delayed(**opts):
            tick(**opts)
            self.now += LIMIT

        with patch.object(self.core, "tick", delayed):
            self.cycle()
            self.cycle()
        self.cycle()
        self.now += 50_000_000
        self.cycle()
        samples = self.api("/api/trace?address=5")["samples"]
        self.assertEqual([(s["mode"], s["t_us"]) for s in samples],
                         [("ERROR", None), ("ERROR", None), ("STOP", 0), ("STOP", 50000)])

    def test_deadline_before_first_header_byte_and_no_stale_run_body(self):
        self.start()
        for path, data, status in ((MODE, RUN, 409), (STATE, None, 503)):
            def delay(*args):
                self.now += LIMIT
                self.sim.check_cycle()

            with patch.object(test_trace.MemoryHandler, "log_request", side_effect=delay):
                self.denied(path, status, data)
            self.stopped()
            self.cycle()
            self.start()

    def test_late_post_already_executed_and_stop_before_header(self):
        self.start()
        header = server.Handler.send_header
        sent = []

        def interrupt(handler, name, value):
            header(handler, name, value)
            if name == HEADER and not sent:
                sent.append(name)
                self.api(MODE, data=STOP)

        with patch.object(test_trace.MemoryHandler, "send_header", interrupt):
            message = self.denied("/api/input", 409, {"address": 5, "bit": 0, "value": False})
        self.assertEqual(sent, [HEADER])
        self.assertIn("eventuell ausgeführt", message)
        self.assertEqual(self.core.station_words(), ((5, 0, 0),))
        self.assertEqual(self.core.mode, "STOP")

    def test_old_response_rejected_even_if_ticks_kept_running(self):
        self.start()
        encode = json.dumps

        def delayed(value, **options):
            if isinstance(value, dict) and "run_epoch" in value:
                for _ in range(3):
                    self.now += LIMIT // 3
                    self.cycle()
            return encode(value, **options)

        with patch("server.json.dumps", delayed):
            self.denied(STATE, 409)
        self.assertEqual(self.api(STATE)["mode"], "RUN")
        self.assertIsNone(self.core.scan_error)

    def test_deadline_while_comparing_project_blocks_start(self):
        expected = project_of(self.core)
        match = server._matches_project

        def expire(*args):
            self.now = LIMIT
            return match(*args)

        with patch("server._matches_project", expire):
            self.denied(MODE, 503, {**RUN, "expected": expected})
        self.stopped()

    def test_clock_failure_invalid_type_and_regression(self):
        for fault in (True, 1.0, -1, OSError("intern")):
            self.start()
            with patch.object(self.sim.watch, "clock", side_effect=[fault]):
                self.denied(STATE, 503)
            self.stopped()
            self.cycle()
            self.assertEqual(self.api(STATE)["mode"], "STOP")

    def test_adapter_deadline_at_capture_and_each_release(self):
        self.start()
        for first in ("Modbus", "MQTT", "OPC UA", "Lesen"):
            modbus, mqtt, opc = [factory(self.sim, (5,), self.sim.done.is_set) for factory in
                                 (server._word_callbacks, server._word_callbacks, server._opcua_callbacks)]
            for snapshot, _ in (modbus, mqtt, opc):
                self.assertEqual(snapshot(), ((5, 1, 1),))
            guard = opc[1]()
            self.assertTrue(guard())
            self.now += LIMIT
            check = {"Modbus": modbus[1], "MQTT": mqtt[1], "OPC UA": guard, "Lesen": modbus[0]}
            self.assertFalse(check[first]())
            self.stopped()
            self.assertIsNone(self.sim.modbus_snapshot((5,)))
            for snapshot, current in (modbus, mqtt, opc):
                self.assertFalse(current())
                self.assertIsNone(snapshot())
            self.cycle()
            self.start()
            self.assertFalse(guard())

    def test_old_adapter_image_dropped_despite_new_ticks(self):
        self.start()
        snapshot, current = server._word_callbacks(self.sim, (5,), self.sim.done.is_set)
        self.assertTrue(snapshot())
        for _ in range(2):
            self.now += LIMIT // 2
            self.cycle()
        self.assertFalse(current())
        self.assertEqual(snapshot(), ((5, 1, 1),))
        self.assertTrue(current())

    @skipUnless(LIBRARY.is_file(), "Optionalen Rust-Kern zuerst lokal bauen.")
    def test_native_scan_late_return_never_restores_outputs(self):
        native = self.sim.rust_backend = RustScan(force=True)
        execute = native._execute

        def delayed(*args):
            result = execute(*args)
            self.now += LIMIT
            return result

        with patch.object(native, "_execute", delayed):
            self.core.enable_rust_scan(native)
        self.assertTrue(self.core.native_scan_bound)
        self.now = 0
        self.api(MODE, data={**RUN, "expected": project_of(self.core),
                             "run_epoch": self.api(STATE)["run_epoch"]})
        self.cycle()
        self.stopped()
        self.denied(STATE, 503)
        self.assertEqual(self.sim.trace.snapshot(5)["samples"][0]["mode"], "ERROR")



class WatchLoop(TestCase):
    def test_bad_initial_clock_does_not_consume_checkpoint(self):
        for value in (True, -1, 0.0, OSError("intern")):
            with (self.subTest(value=value), patch.object(ThreadingHTTPServer, "__init__", return_value=None),
                  patch.object(ThreadingHTTPServer, "server_close"), patch("server.threading.Thread") as thread,
                  patch("server._lease_project", return_value=77), patch("server.os.close") as close,
                  patch("server.save_checkpoint") as save, patch("server.restore_checkpoint") as restore,
                  patch("server.load_project", return_value=Runtime((5,))),
                  patch("server.time.monotonic_ns", side_effect=[value])):
                thread.return_value.ident = None
                with self.assertRaisesRegex(ValueError, "Keine gültige Uhr"):
                    server.Simulator(project=Path("test.json"))
                thread.assert_not_called()
                restore.assert_not_called()
                save.assert_not_called()
                close.assert_called_once_with(77)

    def test_expired_recipe_and_project_replacement_do_not_mutate_stop(self):
        fixture = test_recipes.RecipeIntegrationTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        core = fixture.start(bind=test_recipes.LOCAL, local_recipes=True)
        sim = fixture.server
        now = sim.watch.last
        sim.watch.clock = lambda: now
        offer = fixture.request()
        before = core.station_words()
        now += LIMIT
        fixture.recipe(offer, status=503)
        self.assertIsNone(sim._recipe_confirmation)
        fixture.api("/api/project", data={**test_recipes.V2, "expected": test_recipes.V2}, status=503)
        fixture.save.assert_not_called()
        self.assertIs(sim.runtime, core)
        test_trace.drive_ticks(sim, 1)
        self.assertNotIn("recipe_token", fixture.api(STATE))
        fixture.recipe(offer, status=409)
        self.assertEqual(core.station_words(), before)
        self.assertEqual(core.mode, "STOP")

    def test_main_checks_watch_even_without_a_browser(self):
        fixture = test_modbus_service.ModbusServiceTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)

        def idle(sim):
            sim.runtime.set_mode("RUN")
            sim.watch.clock = lambda: sim.watch.last + LIMIT

        fixture.on_web_request = idle
        server.main([])
        self.assertEqual(fixture.sim.runtime.mode, "STOP")
        self.assertTrue(fixture.sim.watch.blocked)
        self.assertIn("Simulatortakt", fixture.sim.runtime.scan_error)
