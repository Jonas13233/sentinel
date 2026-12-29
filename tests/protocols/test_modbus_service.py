"""Offline integration of the simulator's opt-in Modbus adapter.

Listeners, signal delivery, the simulator cycle and persistence are doubles.
FC04 uses bounded in-memory bytes; diagnostics can reach a gated in-memory sink.
"""
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from http.server import ThreadingHTTPServer
from io import StringIO
from itertools import count
import signal
import struct
import threading
import unittest
from unittest.mock import Mock, patch

from sentinel.protocols.modbus_read import reply, serve_client
from sentinel.projects.project_store import build_runtime, project_of
from runtime import Runtime
from sentinel.native.rust_modbus import LIBRARY, RustModbus
from server import Handler, Simulator, main


PORT = 15020
PROJECT = {"addresses": [4, 5, 6], "program": ""}
OPT_IN = ["--bind", "127.0.0.1", "--local-modbus-port", str(PORT),
          "--modbus-station", "5"]


def fc04(address, count=2):
    return struct.pack(">HHHBBHH", 0x1234, 0, 6, 0xFF, 4, address, count)


class MemoryStream:
    def __init__(self, data):
        self.data = data
        self.reads = 0
        self.sent = []

    def settimeout(self, seconds):
        if not 0 < seconds <= 2:
            raise AssertionError("Modbus-I/O muss ein begrenztes Timeout haben")

    def recv(self, size):
        self.reads += 1
        if self.reads > 96 or not 1 <= size <= 260:
            raise AssertionError("Unbegrenzter Leseversuch")
        size = min(size, 3)  # Deliberately fragment both headers and PDUs.
        chunk, self.data = self.data[:size], self.data[size:]
        return chunk

    def sendall(self, data):
        if len(self.sent) >= 8 or not 1 <= len(data) <= 260:
            raise AssertionError("Unbegrenzter Sendeversuch")
        self.sent.append(bytes(data))


class NonblockingLock:
    """Use the real simulator lock, but fail fast on a potentially blocking read."""
    def __init__(self, lock):
        self.lock = lock

    def acquire(self, blocking=True):
        if blocking:
            raise AssertionError("Modbus darf nicht auf den Simulatorlock warten")
        return self.lock.acquire(False)

    def release(self):
        self.lock.release()


class ModbusServiceTest(unittest.TestCase):
    codec = staticmethod(reply)

    def setUp(self):
        mocks = ExitStack()
        self.addCleanup(mocks.close)

        def replace(*args, **kwargs):
            return mocks.enter_context(patch(*args, **kwargs))

        def replace_attr(*args, **kwargs):
            return mocks.enter_context(patch.object(*args, **kwargs))

        self.forbidden = []

        def forbid(*args, **kwargs):
            self.forbidden.append("verbotene Operation")
            raise AssertionError("Keine Sockets, DNS, Simulatorzyklen oder Scans im Test")

        for name in ("socket", "create_server", "create_connection", "getaddrinfo", "getfqdn",
                     "gethostbyname", "gethostbyname_ex", "gethostbyaddr", "getnameinfo"):
            replace("socket." + name, side_effect=forbid)
        for name in ("scan", "tick"):
            replace_attr(Runtime, name, side_effect=forbid)
        self.addCleanup(lambda: self.assertEqual(self.forbidden, []))

        self.web_bind = replace_attr(ThreadingHTTPServer, "__init__", autospec=True,
                                     side_effect=self.bind_web)
        self.web_close = replace_attr(ThreadingHTTPServer, "server_close", autospec=True,
                                      side_effect=self.close_web)
        self.web_handle = replace_attr(ThreadingHTTPServer, "handle_request", autospec=True,
                                       side_effect=self.handle_web)
        replace_attr(ThreadingHTTPServer, "shutdown", side_effect=forbid)
        self.real_thread = threading.Thread
        self.report_threads = []
        self.thread = replace("server.threading.Thread", side_effect=self.make_thread)
        self.thread.return_value.ident = None
        self.reader_cls = replace("server.ModbusReader", autospec=True,
                                  side_effect=self.make_reader)
        self.reader = self.reader_cls.return_value
        self.reader.start.side_effect = lambda: self.steps.append("reader.start")
        self.reader.close.side_effect = self.close_reader
        self.load = replace("server.load_project", side_effect=lambda path: build_runtime(PROJECT))
        replace("server._lease_project", return_value=77)
        self.restore = replace("server.restore_checkpoint")
        self.checkpoint = replace("server.save_checkpoint", side_effect=self.save_checkpoint)
        self.save_project = replace("server.save_project")
        fake_os = replace("server.os", new=Mock())
        self.lease_close = fake_os.close
        fake_os.write = replace("os.write", side_effect=self.write_raw_stderr)
        fake_os.set_blocking = replace("os.set_blocking", side_effect=forbid)
        replace("server.uuid4", return_value=Mock(hex="1" * 32))
        self.handlers = {}
        replace("server.signal.signal", side_effect=self.install_signal)
        self.stdout, self.stderr = StringIO(), StringIO()
        self.stderr_write = self.stderr.write
        self.main_thread = threading.current_thread()
        self.block_stderr = False
        self.stderr_entered = threading.Event()
        self.stderr_release = threading.Event()
        self.stderr_overdue = threading.Event()
        self.synchronous_stderr = []
        replace_attr(self.stderr, "write", side_effect=self.write_stderr)
        replace_attr(self.stderr, "flush", side_effect=lambda: self.write_stderr(""))
        replace_attr(self.stderr, "fileno", return_value=2)
        mocks.enter_context(redirect_stdout(self.stdout))
        mocks.enter_context(redirect_stderr(self.stderr))
        self.addCleanup(self.finish_report_threads)
        self.steps = []
        self.sig = signal.SIGTERM
        self.on_web_request = lambda sim: None

    def bind_web(self, sim, address, handler):
        sim.server_address, sim.server_port = address, address[1]
        sim.RequestHandlerClass = handler
        self.sim = sim
        self.steps.append("web.bind")

    def close_web(self, sim):
        self.steps.append("web.close")

    def handle_web(self, sim):
        self.assertEqual(self.web_handle.call_count, 1, "Simulator ignoriert Stoppsignal")
        self.steps.append("web.handle")
        self.on_web_request(sim)
        self.deliver_signal()

    def install_signal(self, signum, handler):
        previous = self.handlers.get(signum, signal.SIG_DFL)
        self.handlers[signum] = handler
        return previous

    def deliver_signal(self):
        self.handlers[self.sig](self.sig, None)

    def make_thread(self, *args, **kwargs):
        sim = getattr(self, "sim", None)
        if sim is not None and kwargs.get("target") == sim.cycle:
            return self.thread.return_value
        thread = self.real_thread(*args, **kwargs)
        self.assertTrue(thread.daemon, "Diagnose darf den Prozess nicht festhalten")
        self.report_threads.append(thread)
        return thread

    def write_stderr(self, message):
        if self.block_stderr:
            if threading.current_thread() is self.main_thread:
                # Fehler erfassen, ohne den aufrufenden Testthread zu blockieren.
                self.synchronous_stderr.append(message)
            else:
                self.stderr_entered.set()
                if not self.stderr_release.wait(3):
                    self.stderr_overdue.set()
        return self.stderr_write(message)

    def write_raw_stderr(self, fd, data):
        self.write_stderr(data.decode("utf-8", errors="replace"))
        return len(data)

    def finish_report_threads(self):
        self.stderr_release.set()
        for thread in self.report_threads:
            if thread.ident is not None:
                thread.join(1)
                self.assertFalse(thread.is_alive(), "Diagnosethread beendet sich nicht")

    def assert_checkpoint_and_web_not_blocked_by_stderr(self):
        self.assertEqual(self.synchronous_stderr, [], "Synchroner stderr-Zugriff aus main")
        self.assertTrue(self.stderr_entered.wait(1), "Keine Diagnose am simulierten stderr")
        self.assertFalse(self.stderr_overdue.is_set(), "main wartet auf volles stderr")
        self.assert_closed()
        self.finish_report_threads()

    def make_reader(self, port, snapshot, *, stopping=None, **kwargs):
        self.steps.append("reader.init")
        self.reader_context = self.sim._ready.is_set(), self.sim.done.is_set()
        self.snapshot = snapshot
        self.codec = kwargs["codec"]
        self.current = kwargs["current"]
        self.assertTrue(callable(self.current))
        self.assertTrue(callable(stopping), "CLI muss den aktuellen Stopzustand bereitstellen")
        self.stopping = stopping
        return self.reader

    def close_reader(self):
        self.steps.append("reader.close")
        self.reader_closed_under_lock = self.sim.lock.locked()

    def save_checkpoint(self, path, runtime):
        self.steps.append("checkpoint")
        self.checkpoint_when_done = self.sim.done.is_set()

    def assert_closed(self, *, reader=True):
        self.web_close.assert_called_once_with(self.sim)
        self.checkpoint.assert_called_once_with(self.sim.project, self.sim.runtime)
        self.lease_close.assert_called_once_with(77)
        self.assertTrue(self.checkpoint_when_done)
        if reader:
            self.reader.close.assert_called_once_with()
            self.assertFalse(self.reader_closed_under_lock)
            self.assertLess(self.steps.index("reader.close"), self.steps.index("checkpoint"))
        self.assertLess(self.steps.index("checkpoint"), self.steps.index("web.close"))
        self.assertEqual(self.handlers, {signal.SIGTERM: signal.SIG_DFL,
                                         signal.SIGINT: signal.SIG_DFL})

    def exchange(self, snapshot, *requests):
        stream = MemoryStream(b"".join(requests))
        ticks = count()
        serve_client(stream, snapshot, threading.Event(), clock=lambda: next(ticks) / 10000,
                     codec=self.codec, current=getattr(self, "current", None))
        self.assertLessEqual(stream.reads, 96)
        self.assertEqual(stream.data, b"")
        self.assertEqual(len(stream.sent), len(requests))
        return stream.sent

    def test_default_does_not_construct_reader_or_start_adapter_thread(self):
        main([])
        self.reader_cls.assert_not_called()
        self.reader.start.assert_not_called()
        self.reader.close.assert_not_called()
        self.web_bind.assert_called_once_with(self.sim, ("127.0.0.1", 8080), Handler)
        self.thread.assert_called_once()
        self.assertEqual(self.thread.call_args.kwargs["target"], self.sim.cycle)
        self.assert_closed(reader=False)

    def test_bad_opt_in_is_rejected_before_either_listener(self):
        bind, port, station = OPT_IN[:2], OPT_IN[2:4], OPT_IN[4:]
        cases = [bind + port, bind + station, OPT_IN + station, ["--rust-modbus"],
                 bind + port + ["--rust-modbus"], bind + station + ["--rust-modbus"],
                 ["--bind", "127.0.0.2"] + port + station,
                 ["--bind", "192.168.10.1"] + port + station,
                 ["--bind", "localhost"] + port + station]
        cases += [bind + ["--local-modbus-port", value] + station
                  for value in ("8080", "1023", "65536", "x")]
        cases += [bind + port + ["--modbus-station", value]
                  for value in ("-1", "2", "126", "5.0", "5,6")]
        for argv in cases:
            with self.subTest(argv=argv):
                with self.assertRaises(SystemExit) as exc:
                    main(argv)
                self.assertEqual(exc.exception.code, 2)
        self.web_bind.assert_not_called()
        self.load.assert_not_called()
        self.reader_cls.assert_not_called()
        self.thread.assert_not_called()

    def test_valid_port_and_station_boundaries(self):
        self.load.side_effect = lambda path: Runtime((0, 125))
        self.on_web_request = lambda sim: self.assertCountEqual(self.snapshot(),
                                                               ((0, 0, 0), (125, 0, 0)))
        for port in (1024, 65535):
            with self.subTest(port=port):
                self.web_handle.reset_mock()
                self.reader_cls.reset_mock()
                main(["--bind", "127.0.0.1", "--local-modbus-port", str(port),
                      "--modbus-station", "0", "--modbus-station", "125"])
                self.reader_cls.assert_called_once()
                self.assertEqual(self.reader_cls.call_args.args[0], port)

    def test_runtime_station_words_is_detached_without_state_or_clock(self):
        runtime = Runtime((4, 5))
        runtime.set_input(4, 15, True)
        runtime.set_input(5, 1, True)
        runtime.set_mode("RUN")
        runtime._outputs[5] = 0x1234  # Seed a setpoint without executing a scan.
        with patch.object(runtime, "state") as state, patch.object(runtime, "_clock_ns") as clock:
            old = runtime.station_words()
            self.assertIs(type(old), tuple)
            self.assertTrue(all(type(row) is tuple for row in old))
            self.assertCountEqual(old, ((4, 0x8000, 0), (5, 2, 0x1234)))
            runtime.set_input(4, 0, True)
            runtime.set_mode("STOP")
            self.assertCountEqual(runtime.station_words(), ((4, 0x8001, 0), (5, 2, 0)))
            self.assertCountEqual(old, ((4, 0x8000, 0), (5, 2, 0x1234)))
            state.assert_not_called()
            clock.assert_not_called()

    def test_missing_rust_codec_fails_before_listeners(self):
        for error in (OSError, AttributeError):
            with patch("sentinel.native.rust_modbus.ctypes.CDLL", side_effect=error), self.assertRaises(SystemExit) as exc:
                main(OPT_IN + ["--rust-modbus"])
            self.assertEqual(exc.exception.code, 1)
        self.web_bind.assert_not_called()
        self.reader_cls.assert_not_called()
        self.thread.assert_not_called()

    def test_fc04_stream_reads_current_simulator_words_without_mutation(self):
        self._check_stream(OPT_IN)
        self.assertIs(self.reader_cls.call_args.kwargs["codec"], reply)

    @unittest.skipUnless(LIBRARY.is_file(), "Optionalen Rust-Codec zuerst lokal bauen.")
    def test_native_fc04_held_words_and_stop(self):
        self._check_stream(OPT_IN + ["--rust-modbus"])
        self.assertIsInstance(self.reader_cls.call_args.kwargs["codec"], RustModbus)
        self.assertIsNone(self.sim.rust_backend)

    def _check_stream(self, argv):
        def read_current(sim):
            runtime = sim.runtime
            runtime.set_mode("RUN")
            runtime._outputs[5] = 0x1234  # A held setpoint; never a hardware feedback value.
            runtime.set_input(5, 15, True)
            runtime.set_input(5, 2, True)
            runtime.set_input(6, 0, True)  # Configured, but not released.
            before = runtime.state(), runtime.stop_generation, sim.trace.sequence, sim.events.snapshot()
            station_words = runtime.station_words

            def locked_copy():
                self.assertTrue(sim.lock.locked())
                return station_words()

            with ExitStack() as checks:
                guards = [checks.enter_context(patch.object(runtime, attr)) for attr in
                          ("state", "capture_state", "_clock_ns", "_observation_sample",
                           "scan_stamp", "set_input", "set_mode")]
                words = checks.enter_context(patch.object(runtime, "station_words", side_effect=locked_copy))
                result = self.exchange(self.snapshot, fc04(10), fc04(12))
                self.assertEqual(result, [bytes.fromhex("1234 0000 0007 ff 04 04 8004 1234"),
                                          bytes.fromhex("1234 0000 0003 ff 84 02")])
                self.assertEqual(words.call_count, 2)
                for guard in guards:
                    guard.assert_not_called()
            self.assertEqual((runtime.state(), runtime.stop_generation, sim.trace.sequence,
                              sim.events.snapshot()), before)
            runtime.set_mode("STOP")
            self.assertEqual(self.exchange(self.snapshot, fc04(10)),
                             [bytes.fromhex("1234 0000 0007 ff 04 04 8004 0000")])

        self.on_web_request = read_current
        main(argv)
        self.assertEqual(self.reader_context, (True, False))
        self.assertEqual(self.reader_cls.call_args.args[0], PORT)
        self.reader.start.assert_called_once_with()
        self.assert_closed()

    def test_fc04_drops_superseded_data_before_handoff(self):
        self._check_handoff(OPT_IN)

    @unittest.skipUnless(LIBRARY.is_file(), "Optionalen Rust-Codec zuerst lokal bauen.")
    def test_native_fc04_drops_superseded_data_before_handoff(self):
        self._check_handoff(OPT_IN + ["--rust-modbus"])

    def _check_handoff(self, argv):
        def exercise(sim):
            for point in ("codec", "lookup", "timeout", "budget"):
                for change in ("stable", "STOP", "restart", "replace", "busy", "unready", "input",
                               "fault", "STOP again", "start"):
                    with self.subTest(point=point, change=change):
                        self._interleave(sim, point, change)
                with self.subTest(point=point, change="watchdog"), patch.object(sim, "watch", type(sim.watch)()):
                    self._interleave(sim, point, "watchdog")
                    self.assertTrue(sim.watch.blocked)
                    self.assertEqual(sim.runtime.mode, "STOP")
        self.on_web_request = exercise
        main(argv)
        self.assert_closed()

    def _interleave(self, sim, point, change):
        original = sim.runtime = build_runtime(PROJECT)
        original.set_input(5, 0, True)
        running = change not in ("STOP again", "start")
        if running:
            original.set_mode("RUN")
            original._outputs[5] = 1  # Held value, no scan or hardware access.
        lock = sim.lock
        calls = []

        def interrupt(stage):
            if stage != point:
                return
            calls.append(stage)
            if change == "busy":
                self.assertTrue(lock.acquire(False))
                return
            with lock:
                if change in ("STOP", "restart", "STOP again"):
                    original.set_mode("STOP")
                if change in ("restart", "start"):
                    original.set_mode("RUN")
                elif change == "replace":
                    sim.runtime = build_runtime(PROJECT)
                    sim.runtime.set_mode("RUN")  # Same mode and STOP counter.
                elif change == "unready":
                    sim._ready.clear()
                elif change == "input":
                    original.set_input(5, 0, False)
                elif change == "fault":
                    original.watchdog_stop()
                elif change == "watchdog":
                    sim.watch.clock = lambda: sim.watch.last + 1_500_000_000

        class Client(MemoryStream):
            @property
            def sendall(stream):
                interrupt("lookup")
                return super().sendall

            def settimeout(stream, seconds):
                super().settimeout(seconds)
                if stream.reads == 4 and not stream.sent:
                    interrupt("timeout")

        def codec(frame, snapshot):
            data = self.codec(frame, snapshot)
            self.assertEqual(data[-4:], bytes.fromhex("0001 0001" if running else "0001 0000"))
            interrupt("codec")
            return data

        checked = False

        def current():
            nonlocal checked
            guard = self.current()
            checked = True
            return guard

        def clock():
            if checked and not calls:
                self.assertFalse(lock.locked())
                interrupt("budget")
            return 0.0

        stream = Client(fc04(10) * 2)
        # A normal input change can overtake a snapshot in the same RUN.
        permitted = change in ("stable", "input")
        if permitted:
            stream.data = fc04(10)
        try:
            with patch.object(sim, "lock", NonblockingLock(lock)), patch.object(
                    original, "station_words", wraps=original.station_words) as read:
                serve_client(stream, self.snapshot, threading.Event(), clock=clock,
                             codec=codec, current=current, stopping=self.stopping)
                read.assert_called_once_with()
        finally:
            if change == "busy" and lock.locked():
                lock.release()
            sim._ready.set()
        self.assertEqual(calls, [point])
        self.assertEqual(stream.sent, [bytes.fromhex("1234 0000 0007 ff 04 04 0001 0001")] if permitted else [])
        self.assertEqual(stream.data, b"" if permitted else fc04(10))
        self.assertFalse(self.current(), "No second release after success or rejection")
        if change == "STOP":
            self.assertEqual(self.exchange(self.snapshot, fc04(10)),
                             [bytes.fromhex("1234 0000 0007 ff 04 04 0001 0000")])

    def test_fc04_final_clock_is_inside_single_use_guard(self):
        self._check_final_clock(OPT_IN)

    @unittest.skipUnless(LIBRARY.is_file(), "Optionalen Rust-Codec zuerst lokal bauen.")
    def test_native_fc04_final_clock_is_inside_single_use_guard(self):
        self._check_final_clock(OPT_IN + ["--rust-modbus"])

    def _check_final_clock(self, argv):
        def exercise(sim):
            for change in ("stable", "STOP", "restart", "replace", "unready", "close", "watchdog",
                           "stale", "slack", "slow", "deadline", "clock error", "signal"):
                with self.subTest(change=change), patch.object(sim, "watch", type(sim.watch)()):
                    self._locked_read(sim, change)

        self.on_web_request = exercise
        main(argv)
        self.assert_closed()

    def _locked_read(self, sim, change):
        core = sim.runtime = build_runtime(PROJECT)
        core.set_mode("RUN")
        core._outputs[5] = 1
        watch = sim.watch
        now = watch.last
        watch.clock = lambda: now
        stop = threading.Event()
        guards = []
        locked_reads = []
        io_locked = []
        stream = MemoryStream(fc04(10) + fc04(12))
        send = stream.sendall

        def sendall(data):
            io_locked.append(sim.lock.locked())
            send(data)
            stop.set()  # Even on success, exercise just one transaction.

        def current():
            guard = self.current()
            guards.append(guard)
            return guard

        def clock():
            nonlocal now
            if sim.lock.locked():
                locked_reads.append(change)
                if change in ("STOP", "restart"):
                    core.set_mode("STOP")
                    if change == "restart":
                        core.set_mode("RUN")
                elif change == "replace":
                    sim.runtime = build_runtime(PROJECT)
                    sim.runtime.set_mode("RUN")
                elif change == "unready":
                    sim._ready.clear()
                elif change == "close":
                    stop.set()
                elif change == "watchdog":
                    now += 1_500_000_000
                elif change == "stale":
                    # The latest tick is fresh; the copied sample is not.
                    watch.last = now = now + 1_500_000_000
                elif change == "slack":
                    now += 999_999
                elif change == "slow":
                    now += 1_000_001
                elif change == "deadline":
                    return 2.0
                elif change == "clock error":
                    raise OSError("Uhr nicht verfügbar")
                elif change == "signal":
                    self.deliver_signal()
            return 0.0

        stream.sendall = sendall
        try:
            serve_client(stream, self.snapshot, stop, clock=clock, codec=self.codec,
                         current=current, stopping=self.stopping)
        finally:
            sim._ready.set()
        self.assertEqual(locked_reads, [change])
        self.assertFalse(sim.lock.locked())
        guard, = guards
        self.assertFalse(guard(slack_seconds=lambda: self.fail("Freigabe erneut benutzt")))
        self.assertFalse(self.current())
        self.assertEqual(stream.data, fc04(12))
        allowed = change in ("stable", "slack")
        self.assertEqual(io_locked, [False] if allowed else [])
        self.assertEqual(stream.sent, [bytes.fromhex("1234 0000 0007 ff 04 04 0000 0001")] if allowed else [])
        self.assertEqual(watch.blocked, change == "watchdog")
        if change == "watchdog":
            self.assertEqual(core.mode, "STOP")

    def test_project_replacement_uses_same_static_allowlist_on_new_runtime(self):
        self._check_replacement(OPT_IN)

    @unittest.skipUnless(LIBRARY.is_file(), "Optionalen Rust-Codec zuerst lokal bauen.")
    def test_native_allowlist_on_new_runtime(self):
        self._check_replacement(OPT_IN + ["--rust-modbus", "--rust-scan"])
        self.assertIsInstance(self.reader_cls.call_args.kwargs["codec"], RustModbus)
        self.assertIsNotNone(self.sim.rust_backend)

    def _check_replacement(self, argv):
        def replace_project(sim):
            original = sim.runtime
            original.set_input(4, 1, True)
            original.set_input(4, 3, True)
            original.set_input(5, 15, True)
            self.assertEqual(self.exchange(self.snapshot, fc04(8, 1)),
                             [bytes.fromhex("1234 0000 0005 ff 04 02 000a")])
            self.assertCountEqual(self.snapshot(), ((4, 10, 0), (5, 0x8000, 0)))
            handler = Handler.__new__(Handler)
            handler.server = sim
            draft = {"addresses": [5, 6, 8, 9], "program": "", "expected": project_of(original)}
            status, state, _ = handler._replace_project("set_project", draft)
            self.assertEqual(status, 200, state)
            self.assertIsNot(sim.runtime, original)
            self.save_project.assert_called_once_with(sim.project, sim.runtime)
            original.set_input(5, 0, True)  # Stale runtime must no longer contribute.
            for address in (6, 8, 9):
                sim.runtime.set_input(address, 0, True)
            self.assertCountEqual(self.snapshot(), ((5, 0x8000, 0), (9, 1, 0)))
            self.assertEqual(self.exchange(self.snapshot, fc04(8, 3), fc04(10, 1), fc04(18, 1)),
                             [bytes.fromhex("1234 0000 0003 ff 84 02"),
                              bytes.fromhex("1234 0000 0005 ff 04 02 8000"),
                              bytes.fromhex("1234 0000 0005 ff 04 02 0001")])

        self.on_web_request = replace_project
        main(argv + ["--modbus-station", "4", "--modbus-station", "9"])
        self.reader_cls.assert_called_once()

    def test_busy_or_inactive_simulator_does_not_supply_a_snapshot(self):
        sim = Simulator()
        self.addCleanup(sim.server_close)
        released = frozenset({5})

        def snapshot():
            return sim.modbus_snapshot(released)

        lock = sim.lock
        with lock, patch.object(sim, "lock", NonblockingLock(lock)):
            with patch.object(sim.runtime, "station_words") as words:
                self.assertIsNone(snapshot())
                self.assertEqual(self.exchange(snapshot, fc04(10)),
                                 [bytes.fromhex("1234 0000 0003 ff 84 04")])
                words.assert_not_called()
        self.assertEqual(snapshot(), ((5, 0, 0),))
        with patch.object(sim, "runtime", None):
            self.assertIsNone(snapshot())
        sim._ready.clear()
        self.assertIsNone(snapshot())
        sim._ready.set()
        sim.done.set()
        self.assertIsNone(snapshot())

    def test_signal_during_reader_constructor_prevents_start_and_closes_reader(self):
        def construct_then_stop(*args, **kwargs):
            reader = self.make_reader(*args, **kwargs)
            self.assertFalse(self.stopping())
            self.deliver_signal()
            self.assertTrue(self.stopping())
            return reader

        self.reader_cls.side_effect = construct_then_stop
        main(OPT_IN)
        self.reader.start.assert_not_called()
        self.web_handle.assert_not_called()
        self.assert_closed()

    def test_done_during_reader_constructor_prevents_start_and_closes_reader(self):
        def construct_then_stop(*args, **kwargs):
            reader = self.make_reader(*args, **kwargs)
            self.assertFalse(self.stopping())
            self.sim.done.set()
            self.assertTrue(self.stopping())
            return reader

        self.reader_cls.side_effect = construct_then_stop
        main(OPT_IN)
        self.reader.start.assert_not_called()
        self.web_handle.assert_not_called()
        self.assert_closed()

    def test_sigterm_during_reader_start_closes_partial_start_before_web(self):
        self.reader.start.side_effect = self.deliver_signal
        main(OPT_IN)
        self.reader.start.assert_called_once_with()
        self.web_handle.assert_not_called()
        self.assert_closed()

    def test_sigint_and_reader_close_failure_do_not_prevent_checkpoint(self):
        self.sig = signal.SIGINT
        self.block_stderr = True

        def close_fails():
            self.close_reader()
            raise OSError("TEST-INTERN-CLOSE")

        self.reader.close.side_effect = close_fails
        main(OPT_IN)
        self.web_handle.assert_called_once_with(self.sim)
        self.assert_checkpoint_and_web_not_blocked_by_stderr()
        self.assertNotIn("TEST-INTERN-CLOSE", self.stderr.getvalue())

    def test_exception_in_web_loop_still_closes_reader_and_checkpoints(self):
        def web_fails(sim):
            raise RuntimeError("Webschleife fehlgeschlagen")

        self.on_web_request = web_fails
        with self.assertRaisesRegex(RuntimeError, "Webschleife fehlgeschlagen"):
            main(OPT_IN)
        self.reader.start.assert_called_once_with()
        self.assert_closed()

    def test_signal_before_simulator_ready_never_constructs_reader(self):
        self.restore.side_effect = lambda path, runtime: self.deliver_signal()
        main(OPT_IN)
        self.reader_cls.assert_not_called()
        self.web_handle.assert_not_called()
        self.assert_closed(reader=False)

    def test_done_simulator_never_constructs_reader(self):
        init = Simulator.__init__

        def done_before_start(sim, *args, **kwargs):
            init(sim, *args, **kwargs)
            sim.done.set()

        with patch.object(Simulator, "__init__", autospec=True, side_effect=done_before_start):
            main(OPT_IN)
        self.reader_cls.assert_not_called()
        self.assert_closed(reader=False)

    def test_failed_simulator_start_never_constructs_reader(self):
        self.restore.side_effect = RuntimeError("Simulatorstart fehlgeschlagen")
        with self.assertRaisesRegex(RuntimeError, "Simulatorstart fehlgeschlagen"):
            main(OPT_IN)
        self.reader_cls.assert_not_called()
        self.web_handle.assert_not_called()
        self.checkpoint.assert_not_called()
        self.web_close.assert_called_once_with(self.sim)

    def assert_reader_start_failure_reported(self):
        self.web_handle.assert_called_once_with(self.sim)
        self.finish_report_threads()
        report = (self.stdout.getvalue() + self.stderr.getvalue()).lower()
        modbus_lines = "\n".join(line for line in report.splitlines() if "modbus" in line)
        self.assertRegex(modbus_lines, r"fehl|nicht|konnte|ausfall")
        self.assertNotIn("test-intern-start", report)

    def test_reader_constructor_failure_does_not_abort_simulator(self):
        self.reader_cls.side_effect = OSError("TEST-INTERN-START")
        main(OPT_IN)
        self.assert_reader_start_failure_reported()
        self.reader.start.assert_not_called()
        self.assert_closed(reader=False)

    def test_reader_start_failure_keeps_web_running_and_closes_partial_start(self):
        self.block_stderr = True
        self.reader.start.side_effect = OSError("TEST-INTERN-START")
        main(OPT_IN)
        self.assert_checkpoint_and_web_not_blocked_by_stderr()
        self.assert_reader_start_failure_reported()
        self.reader.start.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
