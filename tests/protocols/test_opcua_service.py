"""Offline host integration for the simulator's opt-in OPC UA reader.

The CLI, Runtime and project replacement are real. No adapter worker, OPC UA
library, network, event loop, simulator cycle or project persistence runs.
"""

import asyncio
import builtins
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from http.server import ThreadingHTTPServer
import importlib
from io import StringIO
import signal
import socket
import threading
import unittest
from unittest.mock import patch


OPCUA_PORT = 14840
MQTT_PORT = 18830
MODBUS_PORT = 15020
BIND = ["--bind", "127.0.0.1"]
OPCUA = ["--local-opcua-port", str(OPCUA_PORT), "--opcua-station", "5"]
MQTT = ["--local-mqtt-port", str(MQTT_PORT), "--mqtt-station", "5"]
MODBUS = ["--local-modbus-port", str(MODBUS_PORT), "--modbus-station", "6"]
PROJECT = {"addresses": [4, 5, 6], "program": ""}


class NonblockingLock:
    def __init__(self, lock, forbid):
        self.lock = lock
        self.forbid = forbid
        self.attempts = 0

    def acquire(self, blocking=True):
        if blocking:
            self.forbid("blocking simulator lock acquisition")
        self.attempts += 1
        return self.lock.acquire(False)

    def release(self):
        self.lock.release()


class OpcUaServiceTest(unittest.TestCase):
    def setUp(self):
        mocks = ExitStack()
        self.addCleanup(mocks.close)

        def replace(obj, name, **kwargs):
            return mocks.enter_context(patch.object(obj, name, **kwargs))

        self.forbidden = []
        self.addCleanup(lambda: self.assertEqual(self.forbidden, []))

        def guard(obj, name):
            replace(obj, name, side_effect=lambda *a, **kw: self.forbid(name))

        for name in ("socket", "socketpair", "create_server", "create_connection", "getaddrinfo",
                     "getfqdn", "gethostbyname", "gethostbyname_ex", "gethostbyaddr", "getnameinfo"):
            guard(socket, name)
        guard(asyncio.BaseEventLoop, "__init__")

        def deny_asyncua(real_import):
            def checked(name, *args, **kwargs):
                if name.lstrip(".").split(".", 1)[0] == "asyncua":
                    self.forbid("asyncua import")
                return real_import(name, *args, **kwargs)
            return checked

        replace(builtins, "__import__", new=deny_asyncua(builtins.__import__))
        replace(importlib, "import_module", new=deny_asyncua(importlib.import_module))
        # Guard the real class without replacing it while dependencies import.
        guard(threading.Thread, "__init__")
        guard(threading.Thread, "start")

        from sentinel.protocols import opcua_read
        from sentinel.projects import project_store
        import server
        from runtime import Runtime

        self.assertIs(server.OpcUaReader, opcua_read.OpcUaReader)
        self.server = server
        self.project_store = project_store
        for name in ("new_event_loop", "set_event_loop", "get_event_loop", "run"):
            guard(asyncio, name)
        self.clock_cls = replace(threading, "Thread", side_effect=self.make_clock)
        self.clock = self.clock_cls.return_value
        self.clock.ident = None
        self.steps = []
        self.sim = None
        self.handlers = {}
        self.sig = signal.SIGTERM
        self.on_request = lambda sim: None
        for name in ("scan", "tick"):
            guard(Runtime, name)
        self.web_bind = replace(ThreadingHTTPServer, "__init__", autospec=True, side_effect=self.bind_web)
        self.web_request = replace(ThreadingHTTPServer, "handle_request", autospec=True,
                                   side_effect=self.handle_web)
        self.web_close = replace(ThreadingHTTPServer, "server_close", autospec=True,
                                 side_effect=lambda sim: self.steps.append("web.close"))
        guard(ThreadingHTTPServer, "shutdown")
        close_simulator = server.Simulator.server_close

        def close_sim(sim):
            self.steps.append("sim.close")
            return close_simulator(sim)

        self.sim_close = replace(server.Simulator, "server_close", autospec=True, side_effect=close_sim)
        self.opcua_cls = replace(server, "OpcUaReader", autospec=True, side_effect=self.make_opcua)
        self.mqtt_cls = replace(server, "MqttPublisher", autospec=True, side_effect=self.make_mqtt)
        self.modbus_cls = replace(server, "ModbusReader", autospec=True, side_effect=self.make_modbus)
        self.opcua = self.opcua_cls.return_value
        self.mqtt = self.mqtt_cls.return_value
        self.modbus = self.modbus_cls.return_value
        self.opcua.start.side_effect = self.start_opcua
        self.opcua.close.side_effect = self.close_opcua
        for name, adapter in (("mqtt", self.mqtt), ("modbus", self.modbus)):
            adapter.start.side_effect = lambda name=name: self.steps.append(name + ".start")
            adapter.close.side_effect = lambda name=name: self.steps.append(name + ".close")
        self.load = replace(server, "load_project", side_effect=lambda path: project_store.build_runtime(PROJECT))
        replace(server, "_lease_project", return_value=77)
        self.lease_close = replace(server, "os").close
        self.restore = replace(server, "restore_checkpoint")
        self.checkpoint = replace(server, "save_checkpoint", side_effect=self.save_checkpoint)
        self.save = replace(server, "save_project")
        self.report = replace(server, "report_to_stderr")
        self.signals = replace(signal, "signal", side_effect=self.install_signal)
        self.output, self.errors = StringIO(), StringIO()
        mocks.enter_context(redirect_stdout(self.output))
        mocks.enter_context(redirect_stderr(self.errors))

    def forbid(self, operation):
        self.forbidden.append(operation)
        raise AssertionError(f"Not permitted in this offline test: {operation}")

    def make_clock(self, *, target, daemon):
        if self.sim is None or target != self.sim.cycle or daemon is not True:
            self.forbid("another thread")
        return self.clock

    def bind_web(self, sim, address, handler):
        sim.server_address, sim.server_port = address, address[1]
        sim.RequestHandlerClass = handler
        self.sim = sim
        self.steps.append("web.bind")

    def handle_web(self, sim):
        self.web_request.assert_called_once_with(sim)
        self.steps.append("web.request")
        self.on_request(sim)
        self.deliver_signal()

    def install_signal(self, signum, handler):
        previous = self.handlers.get(signum, signal.SIG_DFL)
        self.handlers[signum] = handler
        return previous

    def deliver_signal(self):
        self.handlers[self.sig](self.sig, None)

    def make_opcua(self, port, stations, snapshot, *, current, stopping):
        self.steps.append("opcua.init")
        self.port, self.stations = port, stations
        self.snapshot, self.current, self.stopping = snapshot, current, stopping
        self.opcua_init_context = self.sim._ready.is_set(), self.sim.done.is_set(), stopping()
        return self.opcua

    def start_opcua(self):
        self.steps.append("opcua.start")
        self.opcua_start_context = self.sim._ready.is_set(), self.sim.done.is_set(), self.stopping()
        if self.sim.lock.locked():
            self.forbid("adapter start under simulator lock")

    def close_opcua(self):
        self.steps.append("opcua.close")
        self.opcua_close_stopping = self.stopping()
        if self.sim.lock.locked():
            self.forbid("adapter cleanup under simulator lock")

    def make_mqtt(self, port, stations, snapshot, *, current, stopping, **kwargs):
        self.mqtt_stations, self.mqtt_snapshot, self.mqtt_current = stations, snapshot, current
        return self.mqtt

    def make_modbus(self, port, snapshot, **kwargs):
        self.modbus_snapshot = snapshot
        return self.modbus

    def save_checkpoint(self, path, runtime):
        self.assertTrue(self.sim.done.is_set())
        self.steps.append("checkpoint")

    def replace_project(self, addresses):
        handler = self.server.Handler.__new__(self.server.Handler)
        handler.server = self.sim
        draft = {"addresses": addresses, "program": "",
                 "expected": self.project_store.project_of(self.sim.runtime)}
        status, state, _ = handler._replace_project("set_project", draft)
        self.assertEqual(status, 200, state)
        self.save.assert_called_with(self.sim.project, self.sim.runtime)

    def main(self, argv):
        # All CLI paths, even those expected to reject arguments before bind,
        # have the same guards and in-memory doubles in place.
        self.assertIs(self.server.OpcUaReader, self.opcua_cls)
        self.server.main(argv)

    def assert_closed(self, *, opcua=False, mqtt=False, modbus=False):
        self.sim_close.assert_called_once_with(self.sim)
        self.web_close.assert_called_once_with(self.sim)
        self.lease_close.assert_called_once_with(77)
        self.checkpoint.assert_called_once_with(self.sim.project, self.sim.runtime)
        self.assertLess(self.steps.index("checkpoint"), self.steps.index("web.close"))
        for name, adapter, active in (("opcua", self.opcua, opcua), ("mqtt", self.mqtt, mqtt),
                                      ("modbus", self.modbus, modbus)):
            if active:
                adapter.close.assert_called_once_with()
                self.assertLess(self.steps.index(name + ".close"), self.steps.index("sim.close"))
            else:
                adapter.close.assert_not_called()
        self.assertEqual(self.handlers, {signal.SIGTERM: signal.SIG_DFL, signal.SIGINT: signal.SIG_DFL})

    def assert_opcua_notice(self):
        notice = "\n".join(str(call.args[0]) for call in self.report.call_args_list)
        messages = notice + self.errors.getvalue()
        self.assertRegex(messages.lower(), r"opc[ -]?ua")
        self.assertNotIn("private-", messages + self.output.getvalue())

    def test_default_does_not_construct_opcua_or_add_a_thread(self):
        self.on_request = lambda sim: self.replace_project([5, 6])
        self.main([])
        self.opcua_cls.assert_not_called()
        self.mqtt_cls.assert_not_called()
        self.modbus_cls.assert_not_called()
        self.web_bind.assert_called_once_with(self.sim, ("127.0.0.1", 8080), self.server.Handler)
        self.clock_cls.assert_called_once_with(target=self.sim.cycle, daemon=True)
        self.clock.start.assert_called_once_with()
        self.assert_closed()

    def test_mqtt_and_modbus_opt_in_do_not_enable_opcua(self):
        self.main(BIND + MQTT + MODBUS)
        self.opcua_cls.assert_not_called()
        self.modbus.start.assert_called_once_with()
        self.mqtt.start.assert_called_once_with()
        self.assert_closed(mqtt=True, modbus=True)

    def test_invalid_cli_is_rejected_before_any_bind_or_worker(self):
        cases = {
            "port-only": BIND + OPCUA[:2],
            "station-only": BIND + OPCUA[2:],
            "duplicate-station": BIND + OPCUA + OPCUA[2:],
            "mqtt-port": BIND + ["--local-opcua-port", str(MQTT_PORT)] + OPCUA[2:] + MQTT,
            "modbus-port": BIND + ["--local-opcua-port", str(MODBUS_PORT)] + OPCUA[2:] + MODBUS,
        }
        for address in ("127.0.0.2", "localhost", "0.0.0.0", "192.168.10.1", "::1"):
            cases["bind:" + address] = ["--bind", address] + OPCUA
        for value in ("0", "1023", "65536", "8080", "x"):
            cases["port:" + value] = BIND + ["--local-opcua-port", value] + OPCUA[2:]
        for value in ("-1", "2", "126", "5.0", "5,6"):
            cases["station:" + value] = BIND + OPCUA[:2] + ["--opcua-station", value]
        for label, argv in cases.items():
            with self.subTest(case=label):
                with self.assertRaises(SystemExit) as exc:
                    self.main(argv)
                self.assertEqual(exc.exception.code, 2)
        for double in (self.signals, self.web_bind, self.load, self.clock_cls,
                       self.opcua_cls, self.mqtt_cls, self.modbus_cls):
            double.assert_not_called()

    def test_inclusive_port_and_station_boundaries_with_default_loopback(self):
        self.load.side_effect = lambda path: self.project_store.build_runtime(
            {"addresses": [0, 125], "program": ""})
        for port, station in ((1024, 0), (65535, 125)):
            with self.subTest(port=port, station=station):
                self.web_request.reset_mock()
                self.on_request = lambda sim: self.assertEqual(self.snapshot(), ((station, 0, 0),))
                self.main(["--local-opcua-port", str(port), "--opcua-station", str(station)])
                self.assertEqual(self.sim.server_address, ("127.0.0.1", 8080))
                self.assertEqual((self.port, self.stations), (port, frozenset({station})))
                self.assertIsInstance(self.stations, frozenset)
        self.assertEqual(self.opcua.start.call_count, 2)
        self.assertEqual(self.opcua.close.call_count, 2)
        self.mqtt_cls.assert_not_called()
        self.modbus_cls.assert_not_called()

    def test_static_separate_allowlists_bind_probes_to_the_current_project(self):
        def exercise(sim):
            old = sim.runtime
            old.set_input(4, 0, True)
            old.set_input(5, 2, True)
            old.set_input(5, 15, True)
            old.set_input(6, 7, True)
            old.set_mode("RUN")
            old._outputs[5] = 0x1234  # Seed a setpoint without a scan.
            self.assertFalse(self.current())
            rows = self.snapshot()
            self.assertIs(type(rows), tuple)
            self.assertTrue(all(type(row) is tuple and all(type(word) is int for word in row) for row in rows))
            self.assertCountEqual(rows, ((4, 1, 0), (5, 0x8004, 0x1234)))
            self.assertEqual(self.mqtt_snapshot(), ((5, 0x8004, 0x1234),))
            self.assertEqual(self.modbus_snapshot(), ((6, 0x80, 0),))
            self.assertTrue(self.current())
            self.assertTrue(self.mqtt_current())  # OPC UA did not consume the MQTT probe.
            self.assertFalse(self.current())

            old.set_mode("STOP")
            self.assertCountEqual(self.snapshot(), ((4, 1, 0), (5, 0x8004, 0)))
            self.replace_project([5, 6, 8, 9])
            self.assertIsNot(sim.runtime, old)
            self.assertFalse(self.current())  # Old Runtime is no longer publishable.
            old.set_input(5, 1, True)
            sim.runtime.set_input(5, 15, False)
            sim.runtime.set_input(8, 1, True)
            sim.runtime.set_input(9, 3, True)
            self.assertCountEqual(self.snapshot(), ((5, 4, 0), (9, 8, 0)))
            self.assertCountEqual(self.mqtt_snapshot(), ((5, 4, 0), (8, 2, 0)))
            self.assertEqual(self.modbus_snapshot(), ((6, 0x80, 0),))
            self.assertTrue(self.mqtt_current())
            self.assertTrue(self.current())  # Likewise, MQTT did not consume this one.
            self.assertCountEqual(rows, ((4, 1, 0), (5, 0x8004, 0x1234)))

            self.replace_project([6, 8])
            self.assertEqual(self.snapshot(), ())  # Empty current intersection, not a busy sample.
            self.assertTrue(self.current())
            self.assertFalse(self.current())
            self.assertEqual(self.mqtt_snapshot(), ((8, 2, 0),))
            self.assertEqual(self.modbus_snapshot(), ((6, 0x80, 0),))

        self.on_request = exercise
        self.main(BIND + OPCUA + ["--opcua-station", "4", "--opcua-station", "9"]
                  + MQTT + ["--mqtt-station", "8"] + MODBUS)
        self.opcua_cls.assert_called_once()
        self.assertEqual(self.port, OPCUA_PORT)
        self.assertIsInstance(self.stations, frozenset)
        self.assertEqual(self.stations, frozenset({4, 5, 9}))
        self.assertEqual(self.mqtt_stations, frozenset({5, 8}))
        self.assertEqual(self.opcua_init_context, (True, False, False))
        self.assertEqual(self.opcua_start_context, (True, False, False))
        self.opcua.start.assert_called_once_with()
        self.mqtt.start.assert_called_once_with()
        self.modbus.start.assert_called_once_with()
        self.assert_closed(opcua=True, mqtt=True, modbus=True)

    def test_stop_and_restart_retire_both_adapter_samples(self):
        def exercise(sim):
            core = sim.runtime
            for restart in (False, True):
                core.set_mode("RUN")
                core._outputs[5] = 1
                self.assertEqual(self.snapshot(), ((5, 0, 1),))
                self.assertEqual(self.mqtt_snapshot(), ((5, 0, 1),))
                core.set_mode("STOP")
                if restart:
                    core.set_mode("RUN")
                self.assertFalse(self.current())
                self.assertFalse(self.mqtt_current())
                self.assertEqual(self.snapshot(), ((5, 0, 0),))
                self.assertTrue(self.current())
                self.assertEqual(self.mqtt_snapshot(), ((5, 0, 0),))
                self.assertTrue(self.mqtt_current())

        self.on_request = exercise
        self.main(BIND + OPCUA + MQTT)
        self.assert_closed(opcua=True, mqtt=True)

    def test_suspended_node_retires_entire_round_and_fresh_copy_recovers(self):
        def exercise(sim):
            for change in ("stop", "restart", "replace", "fault", "stable", "close"):
                for position in range(1, 5):
                    with self.subTest(change=change, position=position):
                        self._suspend_update(sim, change, position)
            for position in range(1, 5):
                with self.subTest(deadline=position), patch.object(sim, "watch", type(sim.watch)()):
                    self._suspend_update(sim, "watchdog", position)
                    self.assertTrue(sim.watch.blocked)
                    self.assertEqual(sim.runtime.mode, "STOP")

        self.on_request = exercise
        self.main(OPCUA + ["--opcua-station", "6"])
        self.assert_closed(opcua=True)

    def _suspend_update(self, sim, change, position):
        from sentinel.protocols.opcua_read import OpcUaReader
        from tests.protocols.test_opcua_read import BAD, NodeDouble, Scenario, UA, good

        original = sim.runtime = self.project_store.build_runtime(PROJECT)
        original.set_input(5, 0, True)
        if change != "replace":
            original.set_mode("RUN")
            original._outputs[5] = 1
            original._outputs[6] = 65535
        # The real CLI supplied the callbacks. Advance the SDK coroutine
        # manually through a single suspension, without running an event loop.
        scenario = Scenario(self, [None, None], stations=self.stations)
        calls, errors = [], []

        def snapshot():
            scenario.next_round += 1
            self.assertLessEqual(scenario.next_round, 2)
            return self.snapshot()

        class Pause:
            def __await__(self):
                yield "in flight"

        store = NodeDouble.write_data_value

        async def write(node, value):
            self.assertFalse(sim.lock.locked())
            if node.server.started:
                calls.append((node.name, value))
                if len(calls) == position:
                    await Pause()
            await store(node, value)

        reader = OpcUaReader(self.port, self.stations, snapshot, current=self.current,
                             stopping=lambda: scenario.stopped or self.stopping(), report=errors.append)
        task = reader._serve(scenario.make_server, UA, scenario.sleep)
        try:
            with patch.object(NodeDouble, "write_data_value", write):
                self.assertEqual(task.send(None), "in flight")
                self.assertEqual(len(calls), position)
                self.assertTrue(all(value.Value is not None for _, value in calls))
                if change == "replace":
                    self.replace_project([5, 8])
                    self.assertIsNot(sim.runtime, original)
                    self.assertEqual(sim.runtime.stop_generation, original.stop_generation)
                elif change == "close":
                    reader.close()
                else:
                    with sim.lock:
                        if change == "watchdog":
                            sim.watch.clock = lambda: sim.watch.last + 1_500_000_000
                        elif change == "fault":
                            original.watchdog_stop()
                        elif change == "stable":
                            original.set_input(5, 0, False)
                        else:
                            original.set_mode("STOP")
                            if change == "restart":
                                original.set_mode("RUN")
                with self.assertRaises(StopIteration):
                    task.send(None)
        finally:
            task.close()
            reader.close()
        self.assertEqual(errors, [])
        self.assertEqual(scenario.server.resource_releases, 1)
        if change == "close":
            self.assertEqual((len(calls), scenario.next_round, scenario.frames), (position, 1, []))
            return
        first, second = scenario.frames
        if change == "stable":
            self.assertEqual(first, {"S5.IW": good(1), "S5.QW": good(1),
                                     "S6.IW": good(0), "S6.QW": good(65535)})
            self.assertEqual(second, {**first, "S5.IW": good(0)})
            self.assertEqual(len(calls), 8)
        else:
            self.assertEqual(first, dict.fromkeys(scenario.names, BAD))
            self.assertCountEqual(calls[position:-4], first.items())
            if change == "watchdog":
                self.assertEqual(second, dict.fromkeys(scenario.names, BAD))
                self.assertEqual(scenario.next_round, 2)
                return
            self.assertEqual(second, {"S5.IW": good(1), "S5.QW": good(0),
                                      "S6.IW": BAD if change == "replace" else good(0),
                                      "S6.QW": BAD if change == "replace" else good(0)})
        self.assertEqual(scenario.next_round, 2)

    def test_batch_guard_never_waits_or_rebinds_after_failed_check(self):
        def exercise(sim):
            lock = sim.lock
            with patch.object(sim, "lock", NonblockingLock(lock, self.forbid)):
                self.snapshot()
                recheck = self.current()
                self.assertTrue(recheck())
                self.assertFalse(self.current())
                with lock:
                    self.assertFalse(recheck())
                self.assertFalse(recheck())
                self.snapshot()
                before_stop = self.current()
                sim.runtime.set_mode("STOP")
                self.snapshot()
                fresh = self.current()
                self.assertFalse(before_stop())
                self.assertTrue(fresh())
                sim._ready.clear()
                self.assertFalse(fresh())
                sim._ready.set()
                self.assertFalse(fresh())

        self.on_request = exercise
        self.main(OPCUA)
        self.assert_closed(opcua=True)

    def test_busy_rejects_without_waiting_and_drops_the_pending_probe(self):
        def exercise(sim):
            lock = sim.lock
            guard = NonblockingLock(lock, self.forbid)
            with patch.object(sim, "lock", guard):
                self.assertEqual(self.snapshot(), ((5, 0, 0),))
                self.assertGreater(guard.attempts, 0)
                with lock:
                    self.assertFalse(self.current())
                self.assertFalse(self.current())  # Contention consumed the probe.
                self.assertEqual(self.snapshot(), ((5, 0, 0),))
                with lock:
                    self.assertIsNone(self.snapshot())
                self.assertFalse(self.current())  # A failed snapshot erased the earlier one.
                self.assertEqual(self.snapshot(), ((5, 0, 0),))
                attempts_before_current = guard.attempts
                self.assertTrue(self.current())
                self.assertGreater(guard.attempts, attempts_before_current)

        self.on_request = exercise
        self.main(OPCUA)
        self.assert_closed(opcua=True)

    def test_done_rejects_snapshot_and_pending_probe(self):
        def exercise(sim):
            self.assertEqual(self.snapshot(), ((5, 0, 0),))
            self.assertFalse(self.stopping())
            sim.done.set()
            self.assertTrue(self.stopping())
            self.assertFalse(self.current())
            self.assertIsNone(self.snapshot())

        self.on_request = exercise
        self.main(OPCUA)
        self.assert_closed(opcua=True)

    def test_failed_simulator_start_does_not_construct_opcua(self):
        self.restore.side_effect = RuntimeError("Simulatorstart fehlgeschlagen")
        with self.assertRaisesRegex(RuntimeError, "Simulatorstart fehlgeschlagen"):
            self.main(OPCUA)
        self.opcua_cls.assert_not_called()
        self.web_request.assert_not_called()
        self.checkpoint.assert_not_called()
        self.sim_close.assert_called_once_with(self.sim)
        self.web_close.assert_called_once_with(self.sim)

    def test_done_before_activation_does_not_construct_opcua(self):
        self.restore.side_effect = lambda *args: self.sim.done.set()
        self.main(OPCUA)
        self.opcua_cls.assert_not_called()
        self.web_request.assert_not_called()
        self.assert_closed()

    def test_signal_before_simulator_ready_does_not_construct_opcua(self):
        self.restore.side_effect = lambda *args: self.deliver_signal()
        self.main(OPCUA)
        self.opcua_cls.assert_not_called()
        self.web_request.assert_not_called()
        self.assert_closed()

    def test_signal_during_construction_skips_start_and_closes(self):
        def stop_during_construction(*args, **kwargs):
            reader = self.make_opcua(*args, **kwargs)
            self.assertEqual(self.snapshot(), ((5, 0, 0),))
            self.deliver_signal()
            self.after_signal = self.stopping(), self.current(), self.snapshot()
            return reader

        self.opcua_cls.side_effect = stop_during_construction
        self.main(OPCUA)
        self.assertEqual(self.after_signal, (True, False, None))
        self.opcua.start.assert_not_called()
        self.web_request.assert_not_called()
        self.assertTrue(self.opcua_close_stopping)
        self.assert_closed(opcua=True)

    def test_sigint_during_partial_start_closes_before_simulator(self):
        def stop_during_start():
            self.start_opcua()
            self.deliver_signal()

        self.sig = signal.SIGINT
        self.opcua.start.side_effect = stop_during_start
        self.main(OPCUA)
        self.opcua.start.assert_called_once_with()
        self.assertTrue(self.opcua_close_stopping)
        self.web_request.assert_not_called()
        self.assert_closed(opcua=True)

    def test_opcua_constructor_failure_does_not_retry_or_stop_other_services(self):
        self.opcua_cls.side_effect = OSError("private-construction-marker")
        self.main(OPCUA + MQTT + MODBUS)
        self.opcua_cls.assert_called_once()
        self.opcua.start.assert_not_called()
        self.mqtt.start.assert_called_once_with()
        self.modbus.start.assert_called_once_with()
        self.web_request.assert_called_once_with(self.sim)
        self.assert_opcua_notice()
        self.assert_closed(mqtt=True, modbus=True)

    def test_partial_start_and_close_failure_do_not_retry_or_stop_other_services(self):
        def broken_start():
            self.start_opcua()
            raise OSError("private-start-marker")

        def broken_close():
            self.close_opcua()
            raise OSError("private-close-marker")

        self.opcua.start.side_effect = broken_start
        self.opcua.close.side_effect = broken_close
        self.main(OPCUA + MQTT + MODBUS)
        self.opcua_cls.assert_called_once()
        self.opcua.start.assert_called_once_with()
        self.mqtt.start.assert_called_once_with()
        self.modbus.start.assert_called_once_with()
        self.web_request.assert_called_once_with(self.sim)
        self.assert_opcua_notice()
        self.assert_closed(opcua=True, mqtt=True, modbus=True)

    def test_mqtt_start_failure_does_not_disable_opcua(self):
        self.mqtt.start.side_effect = OSError("private-mqtt-marker")
        self.main(OPCUA + MQTT)
        self.opcua.start.assert_called_once_with()
        self.mqtt.start.assert_called_once_with()
        self.web_request.assert_called_once_with(self.sim)
        self.assert_closed(opcua=True, mqtt=True)

    def test_web_exception_still_closes_all_adapters_before_simulator(self):
        def web_fails(sim):
            raise RuntimeError("Webschleife fehlgeschlagen")

        self.on_request = web_fails
        with self.assertRaisesRegex(RuntimeError, "Webschleife fehlgeschlagen"):
            self.main(OPCUA + MQTT + MODBUS)
        self.assert_closed(opcua=True, mqtt=True, modbus=True)


if __name__ == "__main__":
    unittest.main()
