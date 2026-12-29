"""Offline integration of the simulator's opt-in MQTT publisher.

The real CLI, simulator and project replacement run with in-memory doubles
for the web server, adapters, signals, simulator cycle and persistence.
"""

from contextlib import ExitStack, redirect_stderr, redirect_stdout
from http.server import ThreadingHTTPServer
from io import StringIO
import signal
import socket
import threading
import unittest
from unittest.mock import patch


MQTT_PORT = 18830
MODBUS_PORT = 15020
BIND = ["--bind", "127.0.0.1"]
MQTT = ["--local-mqtt-port", str(MQTT_PORT), "--mqtt-station", "5"]
MODBUS = ["--local-modbus-port", str(MODBUS_PORT), "--modbus-station", "6"]
PROJECT = {"addresses": [4, 5, 6], "program": ""}


class NonblockingLock:
    def __init__(self, lock):
        self.lock = lock

    def acquire(self, blocking=True):
        if blocking:
            raise AssertionError("MQTT darf nicht auf den Simulatorlock warten")
        return self.lock.acquire(False)

    def release(self):
        self.lock.release()


class MqttServiceTest(unittest.TestCase):
    def setUp(self):
        mocks = ExitStack()
        self.addCleanup(mocks.close)

        def replace(obj, name, **kwargs):
            return mocks.enter_context(patch.object(obj, name, **kwargs))

        forbidden = []
        self.addCleanup(lambda: self.assertEqual(forbidden, []))

        def forbid(*args, **kwargs):
            forbidden.append("Socket, DNS, Thread beim Import oder Simulatorzyklus")
            raise AssertionError(forbidden[-1])

        for name in ("socket", "socketpair", "create_server", "create_connection", "getaddrinfo",
                     "getfqdn", "gethostbyname", "gethostbyname_ex", "gethostbyaddr", "getnameinfo"):
            replace(socket, name, side_effect=forbid)
        with patch.object(threading, "Thread", side_effect=forbid):
            from sentinel.protocols import mqtt_publish
            from sentinel.projects import project_store
            import server
            from runtime import Runtime

        self.server = server
        self.project_store = project_store
        self.payload = mqtt_publish.telemetry_payload
        for name in ("scan", "tick"):
            replace(Runtime, name, side_effect=forbid)
        self.steps = []
        self.handlers = {}
        self.after_request = lambda sim: None
        self.sig = signal.SIGTERM
        self.web_bind = replace(ThreadingHTTPServer, "__init__", autospec=True, side_effect=self.bind_web)
        self.web_request = replace(ThreadingHTTPServer, "handle_request", autospec=True,
                                   side_effect=self.handle_web)
        self.web_close = replace(ThreadingHTTPServer, "server_close", autospec=True,
                                 side_effect=lambda sim: self.steps.append("web.close"))
        replace(ThreadingHTTPServer, "shutdown", side_effect=forbid)
        self.clock = replace(threading, "Thread")
        self.clock.return_value.ident = None
        self.mqtt_cls = replace(server, "MqttPublisher", autospec=True, side_effect=self.make_publisher)
        self.modbus_cls = replace(server, "ModbusReader", autospec=True, side_effect=self.make_reader)
        self.publisher = self.mqtt_cls.return_value
        self.reader = self.modbus_cls.return_value
        for adapter, label in ((self.publisher, "mqtt"), (self.reader, "modbus")):
            adapter.start.side_effect = lambda name=label: self.steps.append(name + ".start")
            adapter.close.side_effect = lambda name=label: self.close_adapter(name)
        self.load = replace(server, "load_project", side_effect=lambda path: project_store.build_runtime(PROJECT))
        replace(server, "_lease_project", return_value=77)
        self.lease_close = replace(server, "os").close
        self.restore = replace(server, "restore_checkpoint")
        self.checkpoint = replace(server, "save_checkpoint", side_effect=self.save_checkpoint)
        self.save = replace(server, "save_project")
        self.report = replace(server, "report_to_stderr")
        replace(signal, "signal", side_effect=self.install_signal)
        self.output, self.errors = StringIO(), StringIO()
        mocks.enter_context(redirect_stdout(self.output))
        mocks.enter_context(redirect_stderr(self.errors))

    def bind_web(self, sim, address, handler):
        sim.server_address, sim.server_port = address, address[1]
        sim.RequestHandlerClass = handler
        self.sim = sim
        self.steps.append("web.bind")

    def handle_web(self, sim):
        self.web_request.assert_called_once_with(sim)
        self.steps.append("web.request")
        self.after_request(sim)
        self.deliver_signal()

    def install_signal(self, signum, handler):
        previous = self.handlers.get(signum, signal.SIG_DFL)
        self.handlers[signum] = handler
        return previous

    def deliver_signal(self):
        self.handlers[self.sig](self.sig, None)

    def make_publisher(self, port, stations, snapshot, *, stopping, current, **kwargs):
        self.port, self.stations = port, stations
        self.snapshot, self.stopping, self.current = snapshot, stopping, current
        self.publisher_context = self.sim._ready.is_set(), self.sim.done.is_set(), stopping()
        self.steps.append("mqtt.init")
        return self.publisher

    def make_reader(self, port, snapshot, **kwargs):
        self.modbus_snapshot = snapshot
        self.steps.append("modbus.init")
        return self.reader

    def close_adapter(self, label):
        self.steps.append(label + ".close")
        if label == "mqtt":
            self.publisher_close_context = self.stopping(), self.sim.done.is_set()

    def save_checkpoint(self, path, runtime):
        self.checkpoint_while_done = self.sim.done.is_set()
        self.steps.append("checkpoint")

    def assert_closed(self, *, mqtt=False, modbus=False):
        self.web_close.assert_called_once_with(self.sim)
        self.lease_close.assert_called_once_with(77)
        self.checkpoint.assert_called_once_with(self.sim.project, self.sim.runtime)
        self.assertTrue(self.checkpoint_while_done)
        self.assertLess(self.steps.index("checkpoint"), self.steps.index("web.close"))
        for adapter, label, active in ((self.publisher, "mqtt", mqtt), (self.reader, "modbus", modbus)):
            if active:
                adapter.close.assert_called_once_with()
                self.assertLess(self.steps.index(label + ".close"), self.steps.index("checkpoint"))
            else:
                adapter.close.assert_not_called()
        self.assertEqual(self.handlers, {signal.SIGTERM: signal.SIG_DFL, signal.SIGINT: signal.SIG_DFL})

    def test_default_never_constructs_or_starts_mqtt(self):
        self.server.main([])
        self.mqtt_cls.assert_not_called()
        self.publisher.start.assert_not_called()
        self.modbus_cls.assert_not_called()
        self.web_bind.assert_called_once_with(self.sim, ("127.0.0.1", 8080), self.server.Handler)
        self.clock.assert_called_once_with(target=self.sim.cycle, daemon=True)
        self.assert_closed()

    def test_modbus_opt_in_does_not_enable_mqtt(self):
        self.server.main(BIND + MODBUS)
        self.mqtt_cls.assert_not_called()
        self.reader.start.assert_called_once_with()
        self.assert_closed(modbus=True)

    def test_rejects_bad_options_before_bind_or_any_adapter(self):
        cases = [BIND + MQTT[:2], BIND + MQTT[2:], BIND + MQTT + MQTT[2:],
                 BIND + ["--local-mqtt-port", str(MODBUS_PORT)] + MQTT[2:] + MODBUS]
        cases += [["--bind", ip] + MQTT for ip in ("127.0.0.2", "localhost", "0.0.0.0", "192.168.10.1", "::1")]
        cases += [BIND + ["--local-mqtt-port", port] + MQTT[2:]
                  for port in ("1023", "65536", "8080", "x")]
        cases += [BIND + MQTT[:2] + ["--mqtt-station", address]
                  for address in ("-1", "2", "126", "5.0", "5,6")]
        for argv in cases:
            with self.subTest(argv=argv):
                with self.assertRaises(SystemExit) as exc:
                    self.server.main(argv)
                self.assertEqual(exc.exception.code, 2)
        for double in (self.web_bind, self.load, self.clock, self.mqtt_cls, self.modbus_cls):
            double.assert_not_called()

    def test_mqtt_only_accepts_range_edges(self):
        for port, address in ((1024, 0), (65535, 125)):
            with self.subTest(port=port, address=address):
                self.web_request.reset_mock()
                self.server.main(BIND + ["--local-mqtt-port", str(port), "--mqtt-station", str(address)])
                self.assertEqual(self.port, port)
                self.assertEqual(self.stations, frozenset({address}))
        self.assertEqual(self.publisher.start.call_count, 2)
        self.assertEqual(self.publisher.close.call_count, 2)
        self.modbus_cls.assert_not_called()

    def test_static_separate_allowlists_follow_only_the_current_project(self):
        def exercise(sim):
            old = sim.runtime
            old.set_input(4, 0, True)
            old.set_input(5, 10, True)
            old.set_input(5, 11, True)
            old.set_input(6, 15, True)
            old.set_mode("RUN")
            old._outputs[5] = 0x1234  # Seed a simulator setpoint without a scan.
            rows = self.snapshot()
            self.assertCountEqual(rows, ((4, 1, 0), (5, 3072, 0x1234)))
            self.assertEqual(self.payload(rows), b'{"version":1,"stations":['
                             b'{"address":4,"inputs":1,"outputs":0},'
                             b'{"address":5,"inputs":3072,"outputs":4660}]}')
            self.assertEqual(self.modbus_snapshot(), ((6, 0x8000, 0),))
            self.assertTrue(self.current())
            old.set_mode("STOP")
            lock = sim.lock
            with lock, patch.object(sim, "lock", NonblockingLock(lock)):
                self.assertFalse(self.current())
                self.assertIsNone(self.snapshot())
            self.assertIsNotNone(self.snapshot())
            self.assertTrue(self.current())

            handler = self.server.Handler.__new__(self.server.Handler)
            handler.server = sim

            def replace_project(addresses):
                draft = {"addresses": addresses, "program": "",
                         "expected": self.project_store.project_of(sim.runtime)}
                status, state, _ = handler._replace_project("set_project", draft)
                self.assertEqual(status, 200, state)
                self.save.assert_called_with(sim.project, sim.runtime)

            replace_project([5, 6, 8, 9])
            self.assertIsNot(sim.runtime, old)
            self.assertFalse(self.current())
            old.set_input(5, 0, True)
            sim.runtime.set_input(5, 10, False)
            sim.runtime.set_input(8, 1, True)
            sim.runtime.set_input(9, 2, True)
            self.assertCountEqual(self.snapshot(), ((5, 2048, 0), (9, 4, 0)))
            self.assertTrue(self.current())
            self.assertEqual(self.modbus_snapshot(), ((6, 0x8000, 0),))

            replace_project([6, 8])
            self.assertFalse(self.current())
            rows = self.snapshot()
            self.assertEqual(rows, ())
            self.assertTrue(self.current())
            self.assertEqual(self.payload(rows), b'{"version":1,"stations":[]}')
            self.assertEqual(self.modbus_snapshot(), ((6, 0x8000, 0),))

        self.after_request = exercise
        self.server.main(BIND + MQTT + ["--mqtt-station", "4", "--mqtt-station", "9"] + MODBUS)
        self.mqtt_cls.assert_called_once()
        self.assertEqual(self.port, MQTT_PORT)
        self.assertEqual(self.publisher_context, (True, False, False))
        self.assertIsInstance(self.stations, frozenset)
        self.assertEqual(self.stations, frozenset({4, 5, 9}))
        self.publisher.start.assert_called_once_with()
        self.reader.start.assert_called_once_with()
        self.assert_closed(mqtt=True, modbus=True)

    def test_no_publisher_before_successful_simulator_construction(self):
        self.restore.side_effect = RuntimeError("Simulatorstart fehlgeschlagen")
        with self.assertRaisesRegex(RuntimeError, "Simulatorstart fehlgeschlagen"):
            self.server.main(BIND + MQTT)
        self.mqtt_cls.assert_not_called()
        self.web_request.assert_not_called()
        self.checkpoint.assert_not_called()
        self.web_close.assert_called_once_with(self.sim)

    def test_done_before_activation_does_not_construct_publisher(self):
        self.restore.side_effect = lambda *args: self.sim.done.set()
        self.server.main(BIND + MQTT)
        self.mqtt_cls.assert_not_called()
        self.web_request.assert_not_called()
        self.assert_closed()

    def test_signal_during_construction_skips_start_and_closes(self):
        def construct_then_stop(*args, **kwargs):
            publisher = self.make_publisher(*args, **kwargs)
            self.assertEqual(self.snapshot(), ((5, 0, 0),))
            self.assertTrue(self.current())
            self.deliver_signal()
            self.stop_observed = self.stopping(), self.current(), self.snapshot()
            return publisher

        self.mqtt_cls.side_effect = construct_then_stop
        self.server.main(BIND + MQTT)
        self.assertEqual(self.stop_observed, (True, False, None))
        self.publisher.start.assert_not_called()
        self.web_request.assert_not_called()
        self.assert_closed(mqtt=True)

    def test_sigint_during_partial_start_closes_both_adapters(self):
        self.sig = signal.SIGINT
        self.publisher.start.side_effect = self.deliver_signal
        self.server.main(BIND + MQTT + MODBUS)
        self.publisher.start.assert_called_once_with()
        self.assertEqual(self.publisher_close_context, (True, False))
        self.web_request.assert_not_called()
        self.assert_closed(mqtt=True, modbus=True)

    def test_mqtt_constructor_failure_leaves_modbus_and_web_running(self):
        self.mqtt_cls.side_effect = OSError("private-start-marker")
        self.server.main(BIND + MQTT + MODBUS)
        self.mqtt_cls.assert_called_once()
        self.publisher.start.assert_not_called()
        self.reader.start.assert_called_once_with()
        self.web_request.assert_called_once_with(self.sim)
        self.assert_fault_report("mqtt")
        self.assert_closed(modbus=True)

    def test_mqtt_partial_start_and_close_failure_leave_modbus_and_web_running(self):
        def broken_close():
            self.close_adapter("mqtt")
            raise OSError("private-close-marker")

        self.publisher.start.side_effect = OSError("private-start-marker")
        self.publisher.close.side_effect = broken_close
        self.server.main(BIND + MQTT + MODBUS)
        self.publisher.start.assert_called_once_with()
        self.reader.start.assert_called_once_with()
        self.web_request.assert_called_once_with(self.sim)
        self.assert_fault_report("mqtt")
        self.assert_closed(mqtt=True, modbus=True)

    def test_modbus_failure_does_not_disable_mqtt(self):
        self.reader.start.side_effect = OSError("private-start-marker")
        self.server.main(BIND + MQTT + MODBUS)
        self.publisher.start.assert_called_once_with()
        self.web_request.assert_called_once_with(self.sim)
        self.assert_fault_report("modbus")
        self.assert_closed(mqtt=True, modbus=True)

    def test_web_exception_still_closes_adapters_before_checkpoint(self):
        def web_fails(sim):
            raise RuntimeError("Webschleife fehlgeschlagen")

        self.after_request = web_fails
        with self.assertRaisesRegex(RuntimeError, "Webschleife fehlgeschlagen"):
            self.server.main(BIND + MQTT + MODBUS)
        self.assert_closed(mqtt=True, modbus=True)

    def assert_fault_report(self, adapter):
        notices = "\n".join(str(call.args[0]) for call in self.report.call_args_list)
        self.assertIn(adapter, notices.lower())
        self.assertNotIn("private-", notices + self.output.getvalue() + self.errors.getvalue())


if __name__ == "__main__":
    unittest.main()
