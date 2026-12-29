"""Live integration with the real worker, wire state machine and scan, offline."""

from collections import deque
from concurrent.futures import Future
from contextlib import ExitStack, contextmanager
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread, current_thread
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import runtime as core
from sentinel.profibus import live_wire
from live_service import Bench, _RECORD_RETRIES, _RECORD_RETRY_S
from sentinel.profibus.live_wire import Wire


TIMEOUT = 3  # wall-clock bound only for synchronization and failed-test cleanup
SOURCE = "S2.Q0 := S3.I0 AND NOT S3.I1;"
ON = "S2.Q0 := TRUE;"
STATIONS = {2: 23, 3: 21}


class Clock:
    def __init__(self):
        self.now = 64.0

    def monotonic(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class Bus:
    def __init__(self):
        self.clock = Clock()
        self.trace = []
        self.stations = dict(STATIONS)
        self.active_inputs = deque()
        self.rest_sample = 0
        self.output = 0
        self.drop = set()
        self.before_active_reply = None
        self.off_finished = Event()

    def connect(self):
        return TransportWire(self)

    def record(self, name, *args):
        self.trace.append((name, *args))

    def events(self, name):
        return [event[1:] for event in self.trace if event[0] == name]

    def writes(self, phase):
        return [word for stage, word in self.events("write") if stage == phase]


class TransportWire(Wire):
    """Keep the Wire control flow, replacing protocol codecs and physical transport.

    The synthetic response can carry an invalid S3 word deliberately. Test
    failures (including an exhausted script) are distinct from a missing ACK.
    """

    def __init__(self, bus):
        super().__init__("test-only")
        self.bus = bus
        self.phase = "prepare"
        self.remaining = 256
        self.configured = set()
        self._fdl = SimpleNamespace(FdlTelegram=SimpleNamespace(SC=0xE5))
        self._dp = SimpleNamespace(
            DpTelegram_SetPrm_Req=lambda a, _: SimpleNamespace(
                da=a, kind="prm", stationStatus=0, STA_WD=8,
                addUserPrmData=lambda _: None),
            DpTelegram_ChkCfg_Req=lambda a, _: SimpleNamespace(
                da=a, kind="cfg", addCfgDataElement=lambda _: None),
            DpCfgDataElement=lambda byte: byte,
            DpTelegram_DataExchange_Req=lambda a, _, du: SimpleNamespace(da=a, kind="dx", du=du),
        )

    def __enter__(self):
        self._serial = SimpleNamespace(read=self._quiet_read, close=lambda: None)
        return self

    def _quiet_read(self, _):
        self._step()
        return b""

    def _step(self):
        self.remaining -= 1
        if self.remaining < 0:
            raise AssertionError("Fake transport operation limit exceeded")
        self.bus.clock.advance(1 / 64)

    def discover(self, cancel):
        self.phase = "diagnose"
        self.bus.record("diagnose")
        return super().discover(cancel)

    def confirm_isolated_bench(self):
        super().confirm_isolated_bench()
        self.bus.record("confirmed")

    def _diag(self, address):
        self._step()
        ident = self.bus.stations.get(address)
        if ident is not None:
            configured = address in self.configured
            return SimpleNamespace(identNumber=ident, masterAddr=0 if configured else 255,
                                   b0=0, b2=0, b1=12 if configured else 5, B1_ONE=4, B1_WD=8)

    def _baseline(self, cancel):
        self.phase = "baseline"
        super()._baseline(cancel)
        self.bus.record("baseline_done")
        self.phase = "active"

    def _off(self, uncertain):
        self.phase = "off"
        try:
            super()._off(uncertain)
        finally:
            self.bus.off_finished.set()

    def _exchange(self, request, **_):
        # Serialisation, the last write guard and OS I/O are not modeled here.
        address = request.da
        self._step()
        request.fc = 0x6D  # consumed by the real Wire._accepted
        if request.kind in ("prm", "cfg"):
            self.bus.record(request.kind, address)
            if request.kind == "prm":
                assert request.stationStatus & request.STA_WD
                assert request.wdFact1 * request.wdFact2 == 100
                assert request.identNumber == STATIONS[address]
            else:
                self.configured.add(address)
            return SimpleNamespace(sd=0xE5)

        assert address in self.configured
        if self.phase == "active":
            self.bus.record("active_request", address)
        if address == 2:
            word = int.from_bytes(request.du, "little")
            self.bus.record("write", self.phase, word)
            self.bus.output = word
            if (self.phase, address) in self.bus.drop:
                return None  # station applies the write, but Wire cannot prove it received it
            data = bytes(2)
        else:
            assert address == 3 and not request.du
            if (self.phase, address) in self.bus.drop:
                self.bus.record("missing_input_ack", self.phase)
                return None
            if self.phase == "active":
                if not self.bus.active_inputs:
                    raise AssertionError("Unexpected extra active input request")
                sample = self.bus.active_inputs.popleft()
            elif self.phase == "off":
                sample = 2 if self.bus.output else 0
            else:
                sample = self.bus.rest_sample
            self.bus.record("input", self.phase, sample, self.bus.clock.now)
            data = (sample, 0, 0, 0)
            if type(sample) is int and 0 <= sample <= 255:
                data = bytes(data)
        if self.phase == "active":
            if self.bus.before_active_reply is not None:
                self.bus.before_active_reply(address)
            self.bus.record("active_reply", address)
        return SimpleNamespace(fc=0x08, dae=b"", sae=b"", du=data)


class LiveScanTest(unittest.TestCase):
    @contextmanager
    def bench(self, bus, marker=None, *, alter_scan=None, before_record=None, after_ack=None):
        scan, set_mode, record = core.Runtime.scan, core.Runtime.set_mode, Bench.record

        def observe_scan(unit, inputs, **kwargs):
            bus.record("scan", unit, unit.mode, dict(inputs), current_thread())
            result = scan(unit, inputs, **kwargs)
            return result if alter_scan is None else alter_scan(result)

        def observe_mode(unit, mode):
            bus.record("mode", unit, unit.mode, mode)
            return set_mode(unit, mode)

        def observe_record(bench, *args, **kwargs):
            if before_record is not None:
                before_record()
            record(bench, *args, **kwargs)
            bus.record("ack")
            if after_ack is not None:
                after_ack(bench)

        def forbidden_tick(*args, **kwargs):
            bus.record("simulator_tick")
            raise AssertionError("No fallback to simulator ticks")

        next_diagnosis = len(bus.events("diagnose")) + 1
        with (patch("live_service.time", SimpleNamespace(monotonic=bus.clock.monotonic, time=lambda: 1)),
              patch("sentinel.profibus.live_wire.monotonic", bus.clock.monotonic),
              patch("sentinel.profibus.live_wire.sleep", bus.clock.advance),
              patch("runtime.perf_counter", bus.clock.monotonic),
              patch("runtime.monotonic_ns", lambda: int(bus.clock.now * 1_000_000_000)),
              patch.object(core.Runtime, "scan", observe_scan),
              patch.object(core.Runtime, "set_mode", observe_mode),
              patch.object(core.Runtime, "tick", forbidden_tick),
              patch.object(Bench, "record", observe_record)):
            with patch("live_service.threading.Thread", partial(Thread, daemon=True)):
                bench = Bench(bus.connect, lockfile=marker)
            try:
                self.wait_for_diagnosis(bench, bus, next_diagnosis)
                yield bench
            finally:
                if bench.thread.is_alive():
                    self.request_close(bench).result(timeout=TIMEOUT)
                self.assertFalse(bench.thread.is_alive(), "Live worker did not exit")
                self.assertEqual(bus.events("simulator_tick"), [])

    @staticmethod
    def start_action(action):
        done = Future()

        def run():
            try:
                action()
            except BaseException as exc:
                done.set_exception(exc)
            else:
                done.set_result(None)

        thread = Thread(target=run, daemon=True)
        thread.start()
        return thread, done

    def request_close(self, bench):
        return self.start_action(bench.close)[1]

    def wait_for_diagnosis(self, bench, bus, count):
        with bench.lock:
            self.assertTrue(bench.lock.wait_for(
                lambda: len(bus.events("diagnose")) >= count and bench.scanned_at is not None
                and bench.busy == "idle", timeout=TIMEOUT), bus.trace)
        return bench.state()

    def submit(self, bench, source=SOURCE):
        state = bench.state()
        self.assertTrue(state["enabled"], state)
        bench.program(source, state["ticket"], True)
        return state["ticket"]

    def assert_idle_runtime(self, bus):
        scans = bus.events("scan")
        self.assertTrue(scans)
        units = {unit for unit, _, _, _ in scans}
        self.assertEqual(len(units), 1)
        unit, = units
        self.assertEqual(unit.mode, "STOP")
        self.assertTrue(all(entry["outputs"] == 0 for entry in unit.state()["stations"]))
        return unit

    def assert_off(self, bus):
        self.assertEqual(bus.writes("off"), [0, 0])
        opened = [time for phase, word, time in bus.events("input") if phase == "off" and word == 0]
        self.assertGreaterEqual(len(opened), 2)
        self.assertGreaterEqual(opened[-1] - opened[0], .020)
        self.assertEqual(bus.output, 0)

    def test_diagnosis_never_switches_and_requires_matching_stations_and_fresh_ticket(self):
        for stations in (STATIONS, {2: 21, 3: 23}, {2: 23}, {**STATIONS, 7: 23}):
            with self.subTest(stations=stations):
                bus = Bus()
                bus.stations = stations
                with self.bench(bus) as bench:
                    state = bench.state()
                    self.assertEqual(state["enabled"], stations == STATIONS)
                    with self.assertRaises(ValueError):
                        bench.program(ON, state["ticket"], 1)
                    with self.assertRaises(RuntimeError):
                        bench.program(ON, "unrelated ticket", True)
                    if stations != STATIONS:
                        with self.assertRaises(RuntimeError):
                            bench.program(ON, state["ticket"], True)
                    else:
                        # A valid simulator source is not implicitly transferred or remapped.
                        with self.assertRaises(ValueError):
                            bench.program("S5.Q0 := S6.I0;", state["ticket"], True)
                        with bench.lock:
                            bus.clock.now = bench.expires
                            with self.assertRaises(RuntimeError):
                                bench.program(ON, state["ticket"], True)
                for event in ("confirmed", "prm", "cfg", "input", "scan", "write"):
                    self.assertEqual(bus.events(event), [], event)

    def test_station_change_after_diagnosis_rejected_before_baseline_or_scan(self):
        bus = Bus()
        with self.bench(bus) as bench:
            self.assertTrue(bench.state()["enabled"])
            bus.stations = {**STATIONS, 3: 23}
            self.submit(bench, ON)
            state = self.wait_for_diagnosis(bench, bus, 2)
            self.assertTrue(state["locked"], state)
            self.assertIn("Identnummer", state["message"])
        self.assertEqual(bus.events("confirmed"), [()])
        for event in ("prm", "cfg", "scan", "write"):
            self.assertEqual(bus.events(event), [], event)

    def test_active_cycles_consume_each_new_image_after_stable_rest_without_client_reads(self):
        bus = Bus()
        samples = [0x80, 0x81, 0x83, 0x82]

        def stop_after_four(bench):
            if len(bus.events("ack")) == len(samples):
                bench.stop()

        with self.bench(bus, after_ack=stop_after_four) as bench:
            units = []
            for _ in range(2):
                bus.trace.clear()  # analyze only the new request and its subsequent diagnosis
                bus.active_inputs.extend(samples)
                ticket = self.submit(bench)
                worker = bench.thread
                # No status request/longpoll is used to drive a cycle; the
                # condition below only waits for the following diagnosis.
                state = self.wait_for_diagnosis(bench, bus, 1)
                self.assertFalse(state["locked"], state)
                self.assertIn("STOP: AUS", state["message"])
                self.assertEqual(state["program_status"]["cycles"], len(samples))
                with self.assertRaises(RuntimeError):
                    bench.program(SOURCE, ticket, True)
                self.assertEqual(bus.writes("active"), [0, 1, 0, 0])
                rest = [(word, time) for phase, word, time in bus.events("input") if phase == "baseline"]
                self.assertGreaterEqual(len(rest), 3)
                self.assertTrue(all(word == 0 for word, _ in rest))
                self.assertGreaterEqual(rest[-1][1] - rest[0][1], .300)
                self.assertEqual(bus.writes("baseline"), [0] * len(rest))
                unit = self.assert_idle_runtime(bus)
                self.assertEqual(bus.events("scan"), [(unit, "RUN", {2: 0, 3: s}, worker) for s in samples])
                self.assertEqual([entry[0] for entry in bus.trace
                                  if entry[0] == "scan" or entry[:2] in (("input", "active"), ("write", "active"))],
                                 ["input", "scan", "write"] * len(samples))
                first_read = next(i for i, e in enumerate(bus.trace) if e[:2] == ("input", "active"))
                first_run = bus.trace.index(("mode", unit, "STOP", "RUN"))
                first_scan = next(i for i, e in enumerate(bus.trace) if e[0] == "scan")
                self.assertLess(bus.trace.index(("baseline_done",)), first_read)
                self.assertLess(first_read, first_run)
                self.assertLess(first_run, first_scan)
                self.assertEqual(bus.events("confirmed"), [()])
                self.assert_off(bus)
                units.append(unit)
            self.assertIsNot(units[0], units[1])

    def test_nonzero_initial_switch_or_feedback_never_runs_even_constant_on(self):
        for sample in (1, 2):
            with self.subTest(sample=sample):
                bus = Bus()
                bus.rest_sample = sample
                with self.bench(bus) as bench:
                    self.submit(bench, ON)
                    state = self.wait_for_diagnosis(bench, bus, 2)
                    self.assertTrue(state["locked"], state)
                    self.assertIn("Ruhelage", state["message"])
                self.assertEqual(bus.events("baseline_done"), [])
                self.assertEqual(bus.events("scan"), [])
                self.assertNotIn("RUN", [mode for _, _, mode in bus.events("mode")])
                self.assertEqual(bus.writes("baseline"), [0])
                self.assertEqual(bus.writes("active"), [])
                self.assert_off(bus)

    def test_callable_accepts_unsigned_16_bit_int_but_not_bool_or_out_of_range(self):
        evaluate = core.compile_bench_program(ON)
        for sample in (0, 0xFFFF):
            self.assertIs(evaluate(sample), True)
        for sample in (False, True, -1, 0x10000):
            with self.subTest(sample=sample), self.assertRaises(ValueError):
                evaluate(sample)

    def test_bad_input_image_never_becomes_a_command_even_for_constant_on(self):
        class IntSubclass(int):
            pass

        for invalid in (False, True, -1, 65536, 1.0, None, IntSubclass(1)):
            with self.subTest(sample=repr(invalid), type=type(invalid)):
                bus = Bus()
                bus.active_inputs.append(invalid)
                with self.bench(bus) as bench:
                    self.submit(bench, ON)
                    state = self.wait_for_diagnosis(bench, bus, 2)
                    self.assertTrue(state["locked"], state)
                    self.assertNotIn("RUN", [mode for _, _, mode in bus.events("mode")])
                self.assertEqual(bus.events("scan"), [])
                self.assertEqual(bus.writes("active"), [])
                self.assert_off(bus)

    def test_wire_command_is_taken_from_scan_output_not_a_second_expression_evaluation(self):
        bus = Bus()
        bus.active_inputs.append(0)

        def suppress_on(image):
            self.assertEqual(image, {2: 1, 3: 0})  # real scan result for constant TRUE
            return {2: 0, 3: 0}

        with self.bench(bus, alter_scan=suppress_on, after_ack=Bench.stop) as bench:
            self.submit(bench, ON)
            state = self.wait_for_diagnosis(bench, bus, 2)
            self.assertFalse(state["locked"], state)
        self.assertEqual(len(bus.events("scan")), 1)
        self.assertEqual(bus.writes("active"), [0])
        self.assert_idle_runtime(bus)
        self.assert_off(bus)

    def test_bad_runtime_output_image_is_never_coerced_to_a_wire_command(self):
        for invalid in (None, {}, {2: 1}, {2: 1, 3: 0, 4: 0}, {2.0: 1, 3: 0},
                        {2: True, 3: 0}, {2: 1, 3: False}, {2: -1, 3: 0},
                        {2: 65536, 3: 0}, {2: 3, 3: 0}, {2: 1, 3: 1}):
            with self.subTest(image=invalid):
                bus = Bus()
                bus.active_inputs.append(0)
                with self.bench(bus, alter_scan=lambda _: invalid) as bench:
                    self.submit(bench, ON)
                    state = self.wait_for_diagnosis(bench, bus, 2)
                    self.assertTrue(state["locked"], state)
                    self.assertIn("Ausgangsabbild", state["message"])
                    self.assertEqual(state["program_status"]["cycles"], 0)
                self.assertEqual(len(bus.events("scan")), 1)
                self.assertEqual(bus.writes("active"), [])
                self.assert_idle_runtime(bus)
                self.assert_off(bus)

    def test_stop_during_first_active_s3_receive_never_enters_runtime_run_or_scan(self):
        bus, receiving, return_reply = Bus(), Event(), Event()
        bus.active_inputs.append(1)

        def hold_s3_reply(address):
            if address == 3:
                receiving.set()
                if not return_reply.wait(2 * TIMEOUT):
                    raise TimeoutError("Test did not release first active S3 receive")

        bus.before_active_reply = hold_s3_reply
        with self.bench(bus) as bench:
            self.submit(bench, ON)
            try:
                self.assertTrue(receiving.wait(TIMEOUT), bus.trace)
                self.assertEqual(bus.events("active_request"), [(3,)])
                self.assertEqual(bus.events("active_reply"), [])
                self.assertEqual(bus.events("scan"), [])
                bench.stop()
                self.assertTrue(bench.cancel.is_set(), bus.trace)
                bus.record("cancel_observed")
            finally:
                return_reply.set()
            self.assertTrue(bus.off_finished.wait(TIMEOUT), bus.trace)
            state = self.wait_for_diagnosis(bench, bus, 2)
            self.assertFalse(state["locked"], state)
            self.assertIn("STOP: AUS", state["message"])
            self.assertEqual(state["program_status"]["cycles"], 0)
        self.assertEqual(bus.events("active_request"), [(3,)])
        self.assertEqual(bus.events("active_reply"), [(3,)])
        self.assertLess(bus.trace.index(("cancel_observed",)), bus.trace.index(("active_reply", 3)))
        self.assertEqual(bus.events("scan"), [])
        self.assertNotIn("RUN", [mode for _, _, mode in bus.events("mode")])
        self.assertEqual(bus.writes("active"), [])
        self.assert_off(bus)

    def test_stop_and_close_reach_off_with_bench_lock_held_across_s2_ack(self):
        for action in ("stop", "close"):
            for after_record_entry in (False, True):
                with self.subTest(action=action, after_record_entry=after_record_entry):
                    self.check_contended_s2_ack(action, after_record_entry)

    @staticmethod
    def hold_first_s2_ack(bus):
        receiving, return_reply = Event(), Event()

        def hold_s2_reply(address):
            if address == 2:
                receiving.set()
                if not return_reply.wait(2 * TIMEOUT):
                    raise TimeoutError("Test did not release active S2 ACK")

        bus.before_active_reply = hold_s2_reply
        return receiving, return_reply

    def check_contended_s2_ack(self, action, after_record_entry):
        bus, record_boundary, cancel_traced = Bus(), Event(), Event()
        receiving, return_reply = self.hold_first_s2_ack(bus)
        bus.active_inputs.append(0)

        with (self.bench(bus, before_record=lambda: bus.record("record_entered")) as bench,
              ExitStack() as probes):
            if after_record_entry:
                wait = bench.cancel.wait

                def watch_retry(timeout=None):
                    if current_thread() is not bench.thread:
                        return wait(timeout)
                    bus.record("record_boundary", timeout)
                    record_boundary.set()
                    # Preserve the real Event wake-up, but let the controller
                    # schedule STOP without racing the production retry interval.
                    cancelled = wait(2 * TIMEOUT)
                    bus.record("record_wait_result", cancelled)
                    # Serialize the trace marker with OFF, not the Event wake-up.
                    if cancelled and not cancel_traced.wait(2 * TIMEOUT):
                        raise TimeoutError("Test did not trace cancellation before OFF")
                    return cancelled

                probes.enter_context(patch.object(bench.cancel, "wait", watch_retry))
            controller = None
            self.submit(bench, ON)
            try:
                self.assertTrue(receiving.wait(TIMEOUT), bus.trace)
                self.assertTrue(bench.lock.acquire(timeout=TIMEOUT), "Bench.lock held during active S2 receive")
                try:
                    self.assertFalse(bench.cancel.is_set(), bus.trace)
                    self.assertEqual(bus.events("active_request"), [(3,), (2,)])
                    self.assertEqual(bus.events("active_reply"), [(3,)])
                    self.assertEqual(bus.writes("active"), [1])  # the write has already begun
                    self.assertEqual(bus.output, 1)
                    if after_record_entry:
                        return_reply.set()
                        self.assertTrue(record_boundary.wait(TIMEOUT),
                                        "S2 ACK record did not reach its cancellation-aware retry wait")
                    self.assertFalse(bench.cancel.is_set(), bus.trace)
                    self.assertFalse(bus.off_finished.is_set(), bus.trace)
                    # The test owns Bench.lock, the worker handles the bus, and a
                    # third thread makes the real API call (not a reentrant STOP).
                    controller, done = self.start_action(getattr(bench, action))
                    self.assertTrue(bench.cancel.wait(TIMEOUT), f"{action} blocked cancellation on Bench.lock")
                    bus.record("cancel_observed")
                    cancel_traced.set()
                    return_reply.set()
                    self.assertTrue(bus.off_finished.wait(TIMEOUT), "OFF phase blocked by Bench.lock")
                    self.assert_off(bus)
                    self.assertEqual(bus.events("active_request"), [(3,), (2,)])
                    self.assertEqual(bus.writes("active"), [1])
                finally:
                    bench.lock.release()
            finally:
                cancel_traced.set()
                return_reply.set()
                if controller is not None:
                    try:
                        done.result(timeout=TIMEOUT)
                    finally:
                        controller.join(TIMEOUT)
                        self.assertFalse(controller.is_alive(), f"{action} thread did not exit")
            if action == "close":
                self.assertFalse(bench.thread.is_alive(), "close did not join the live worker")
                self.assertEqual(bus.events("diagnose"), [()])
            else:
                state = self.wait_for_diagnosis(bench, bus, 2)
                self.assertFalse(state["locked"], state)
                self.assertIn("STOP: AUS", state["message"])

        write = bus.trace.index(("write", "active", 1))
        ack = bus.trace.index(("active_reply", 2))
        cancel = bus.trace.index(("cancel_observed",))
        off = bus.trace.index(("write", "off", 0))
        self.assertLess(write, cancel)
        if after_record_entry:
            entered = bus.trace.index(("record_entered",))
            self.assertEqual(bus.events("record_boundary"), [(_RECORD_RETRY_S,)])
            self.assertEqual(bus.events("record_wait_result"), [(True,)])
            boundary = bus.trace.index(("record_boundary", _RECORD_RETRY_S))
            self.assertLess(ack, entered)
            self.assertLess(entered, boundary)
            self.assertLess(boundary, cancel)
        else:
            self.assertLess(cancel, ack)
        self.assertLess(max(ack, cancel), off)
        self.assertEqual(bus.events("active_request"), [(3,), (2,)])
        self.assertEqual(bus.writes("active"), [1])
        self.assertEqual(len(bus.events("scan")), 1)
        self.assert_idle_runtime(bus)
        self.assert_off(bus)

    def test_permanent_bench_lock_contention_without_stop_triggers_off_and_lockout(self):
        bus = Bus()
        receiving, return_reply = self.hold_first_s2_ack(bus)
        bus.active_inputs.append(0)

        with self.bench(bus) as bench:
            wait = bench.cancel.wait

            def observe_retry(timeout=None):
                cancelled = wait(timeout)
                if current_thread() is bench.thread:
                    bus.record("record_retry", timeout, cancelled)
                return cancelled

            with patch.object(bench.cancel, "wait", observe_retry):
                self.submit(bench, ON)
                try:
                    self.assertTrue(receiving.wait(TIMEOUT), bus.trace)
                    self.assertTrue(bench.lock.acquire(timeout=TIMEOUT), "Bench.lock held during active S2 receive")
                    try:
                        self.assertFalse(bench.cancel.is_set(), bus.trace)
                        self.assertEqual(bus.output, 1)
                        return_reply.set()
                        self.assertTrue(bus.off_finished.wait(TIMEOUT), "OFF phase blocked by Bench.lock")
                        # Keep the lock held through both verified zeros, without
                        # STOP or close ever waking the worker's retry wait.
                        self.assertFalse(bench.cancel.is_set(), bus.trace)
                        self.assert_off(bus)
                        self.assertEqual(bus.events("record_retry"), [(_RECORD_RETRY_S, False)] * _RECORD_RETRIES)
                    finally:
                        bench.lock.release()
                finally:
                    return_reply.set()

            state = self.wait_for_diagnosis(bench, bus, 2)
            self.assertTrue(state["locked"], state)
            self.assertFalse(state["enabled"], state)
            self.assertIn("Diagnosesperre belegt", state["message"])
            self.assertEqual(state["program_status"]["cycles"], 0)
            with self.assertRaises(RuntimeError):
                bench.program(ON, state["ticket"], True)

        self.assertEqual(bus.events("confirmed"), [()])
        self.assertEqual(bus.events("active_request"), [(3,), (2,)])
        self.assertEqual(bus.events("active_reply"), [(3,), (2,)])
        self.assertEqual(bus.writes("active"), [1])
        self.assertEqual(len(bus.events("scan")), 1)
        self.assert_idle_runtime(bus)
        self.assert_off(bus)

    def test_stop_or_scan_fault_reaches_off_without_waiting_for_bench_lock(self):
        for fault, second_sample in ((False, 3), (False, 2), (True, 3)):
            with self.subTest(fault=fault, second_sample=second_sample):
                bus, entered, release = Bus(), Event(), Event()
                bus.active_inputs.extend([1, second_sample])  # already energized at the second scan
                evaluate = core._evaluate

                def gate_second_scan(*args, **kwargs):
                    if current_thread() is bench.thread and len(bus.events("scan")) == 2:
                        entered.set()
                        if not release.wait(2 * TIMEOUT):
                            raise TimeoutError("Test did not release the second scan")
                        if fault:
                            raise RuntimeError("Injected scan fault")
                    return evaluate(*args, **kwargs)

                with self.bench(bus) as bench, patch("runtime._evaluate", side_effect=gate_second_scan):
                    self.submit(bench, "S2.Q0 := S3.I0;")
                    try:
                        self.assertTrue(entered.wait(TIMEOUT), bus.trace)
                        self.assertEqual(bus.output, 1)
                        self.assertTrue(bench.lock.acquire(timeout=TIMEOUT), "Bench.lock held during scan")
                        try:
                            with self.assertRaises(RuntimeError):
                                bench.program(ON, bench.ticket, True)
                            if not fault:
                                bench.stop()
                            release.set()
                            self.assertTrue(bus.off_finished.wait(TIMEOUT), "OFF phase blocked by Bench.lock")
                            self.assert_off(bus)
                        finally:
                            bench.lock.release()
                    finally:
                        release.set()
                    state = self.wait_for_diagnosis(bench, bus, 2)
                    self.assertEqual(state["locked"], fault, state)
                    self.assertEqual(state["program_status"]["cycles"], 1)
                    if fault:
                        self.assertIn("Injected scan fault", state["message"])
                    else:
                        self.assertIn("STOP: AUS", state["message"])
                self.assertEqual(bus.writes("active"), [1])
                self.assertEqual(len(bus.events("scan")), 2)
                self.assert_idle_runtime(bus)
                self.assert_off(bus)

    def test_close_aborts_active_job_and_leaves_confirmed_zero_trace(self):
        bus, acknowledged, release = Bus(), Event(), Event()
        bus.active_inputs.append(0)

        def after_ack(_):
            acknowledged.set()
            if not release.wait(2 * TIMEOUT):
                raise TimeoutError("Test did not release the record callback")

        with self.bench(bus, after_ack=after_ack) as bench:
            self.submit(bench, ON)
            try:
                self.assertTrue(acknowledged.wait(TIMEOUT), bus.trace)
                self.assertEqual(bus.output, 1)
                closing = self.request_close(bench)
                self.assertTrue(bench.cancel.wait(TIMEOUT))
            finally:
                release.set()
            closing.result(timeout=TIMEOUT)
            self.assertFalse(bench.thread.is_alive())
        self.assertEqual(bus.events("diagnose"), [()])
        self.assertEqual(bus.writes("active"), [1])
        self.assert_idle_runtime(bus)
        self.assert_off(bus)

    def test_stop_before_dispatch_invalidates_ticket_and_skips_marker_and_program_adapter(self):
        bus = Bus()
        with TemporaryDirectory() as tmp:
            marker = Path(tmp) / "live.lockout"
            with self.bench(bus, marker) as bench, patch.object(bench, "factory", wraps=bench.factory) as factory:
                # Der Worker kann den angenommenen Auftrag erst nach STOP abholen.
                with patch.object(Path, "open", side_effect=AssertionError("unexpected marker")) as opened:
                    with bench.lock:
                        ticket = bench.state()["ticket"]
                        bench.stop()
                        with self.assertRaises(RuntimeError):
                            bench.program(ON, ticket, True)
                        self.submit(bench, ON)
                        self.assertEqual(bench.state()["busy"], "program")
                        bench.stop()
                    state = self.wait_for_diagnosis(bench, bus, 2)
                    opened.assert_not_called()
                self.assertIn("STOP vor Parametrierung", state["message"])
                self.assertEqual(factory.call_count, 1)
                self.assertEqual(bus.events("confirmed"), [])
                self.assertEqual(bus.events("write"), [])
                self.assertFalse(marker.exists())

    def test_marker_precedes_open_and_survives_open_failure_without_error_note(self):
        bus = Bus()
        with TemporaryDirectory() as tmp:
            marker = Path(tmp) / "live.lockout"
            with self.bench(bus, marker) as bench:
                enter = TransportWire.__enter__
                at_open = []

                def opened(wire):
                    if not at_open:
                        at_open.append(marker.exists())
                        raise OSError("Öffnungsfehler")
                    return enter(wire)

                with patch.object(TransportWire, "__enter__", opened), \
                        patch.object(Path, "write_text", side_effect=OSError("kein Platz")):
                    self.submit(bench, ON)
                    state = self.wait_for_diagnosis(bench, bus, 2)
                self.assertIn("Öffnungsfehler", state["message"])
                self.assertTrue(state["locked"])
            self.assertEqual(at_open, [True])
            self.assertEqual(bus.events("write"), [])
            with self.bench(Bus(), marker) as restarted:
                self.assertTrue(restarted.state()["locked"])

    def test_stop_during_marker_creation_or_failed_create_never_opens_program_adapter(self):
        for fail in (True, False):
            with self.subTest(fail=fail), TemporaryDirectory() as tmp:
                bus = Bus()
                marker = Path(tmp) / "live.lockout"
                with self.bench(bus, marker) as bench:
                    original = Path.open

                    def opening(path, mode="r", *args, **kwargs):
                        if path == marker and mode == "x":
                            if fail:
                                raise OSError("Anlegen fehlgeschlagen")
                            bench.stop()
                        return original(path, mode, *args, **kwargs)

                    with patch.object(Path, "open", opening), patch.object(
                            bench, "factory", wraps=bench.factory) as factory:
                        self.submit(bench, ON)
                        state = self.wait_for_diagnosis(bench, bus, 2)
                        self.assertEqual(factory.call_count, 1)  # nur die nachfolgende Diagnose
                    self.assertEqual(state["locked"], fail)
                    self.assertIn("Anlegen fehlgeschlagen" if fail else "STOP vor Parametrierung", state["message"])
                    self.assertEqual(marker.exists(), fail)
                self.assertEqual(bus.events("confirmed"), [])
                self.assertEqual(bus.events("write"), [])

    def test_receive_fault_or_late_off_keeps_lock_through_diagnosis_and_restart(self):
        from tests.services.test_wire_stop import FakeCodecWire, FakeSerial

        for fault in ("before", "after", "late", None):
            with self.subTest(fault=fault), TemporaryDirectory() as tmp:
                bus = Bus()
                marker = Path(tmp) / "live.lockout"
                medium = FakeSerial(None)
                medium.advance = bus.clock.advance
                medium.close = lambda: bus.record("closed", marker.exists())
                write = medium._write

                def interrupt(stage):
                    if fault == "before" and stage == "write lookup":
                        medium.rx = b"T"

                def respond(raw):
                    count = write(raw)
                    if fault == "after" and medium.active_request:
                        medium.rx = b"BT"
                    return count

                class ProgramWire(FakeCodecWire):
                    def __enter__(self):
                        return self

                    def _frames(self, raw, address):
                        if raw == b"BT":
                            raise live_wire.WireError("Unlesbarer Puffer.")
                        return super()._frames(raw, address)

                    def _read_s3(self, cancel=None):
                        sample = super()._read_s3(cancel)
                        if cancel is None:
                            bus.record("off_sample", sample)
                            if fault == "late" and len(bus.events("off_sample")) == 2:
                                bus.clock.advance(.700)
                        return sample

                medium.interrupt = interrupt
                medium._write = respond
                # Die Schaltsperre ist kein Verbot der späteren Diagnosescans.
                links = iter((TransportWire(bus), ProgramWire(medium), TransportWire(bus)))
                bus.connect = lambda: next(links)
                with self.bench(bus, marker, after_ack=lambda b: b.stop()) as bench:
                    self.submit(bench, ON)
                    state = self.wait_for_diagnosis(bench, bus, 2)
                    self.assertIsNone(state["feedback_status"])
                    self.assertEqual(state["locked"], bool(fault), state)
                    self.assertEqual(state["enabled"], not fault, state)
                self.assert_idle_runtime(bus)
                self.assertEqual(bus.events("closed"), [(True,)])
                self.assertEqual(len(bus.events("ack")), int(fault not in ("before", "after")))
                self.assertEqual(medium.outputs.count(1), int(fault != "before"))
                if fault != "before":
                    self.assertEqual(medium.outputs[medium.outputs.index(1)+1:], [] if fault == "after" else [0, 0])
                self.assertEqual(marker.exists(), bool(fault))
                if fault:
                    with self.bench(Bus(), marker) as restarted:
                        self.assertTrue(restarted.state()["locked"])
                        for message in (state["message"], marker.read_text(), restarted.state()["message"]):
                            self.assertIn("AUS nicht eindeutig verifiziert! Unabhängig physisch abschalten", message)
                            self.assertNotIn("AUS über S3.I1 verifiziert", message)
                else:
                    self.assertIn("STOP: AUS über S3.I1 verifiziert", state["message"])

    def test_marker_survives_until_adapter_close_even_if_error_note_cannot_be_written(self):
        for fail_close in (True, False):
            with self.subTest(fail_close=fail_close), TemporaryDirectory() as tmp:
                marker = Path(tmp) / "live.lockout"
                bus = Bus()
                bus.active_inputs.append(0)
                at_close = []
                enter = TransportWire.__enter__

                def opened(wire):
                    enter(wire)

                    def close():
                        if wire.phase == "off":
                            at_close.append(marker.exists())
                            if fail_close:
                                raise OSError("Schließfehler")

                    wire._serial.close = close
                    return wire

                with patch.object(TransportWire, "__enter__", opened), \
                        patch.object(Path, "write_text", side_effect=OSError("kein Platz")) as write_note:
                    with self.bench(bus, marker, after_ack=lambda b: b.stop()) as bench:
                        self.submit(bench, ON)
                        state = self.wait_for_diagnosis(bench, bus, 2)
                        self.assertEqual(state["locked"], fail_close, state)
                        self.assertIn("Schließfehler" if fail_close else "STOP: AUS", state["message"])
                    self.assertEqual(write_note.call_count, int(fail_close))
                self.assertEqual(at_close, [True])
                self.assertEqual(bus.writes("active"), [1])
                self.assert_off(bus)
                self.assert_idle_runtime(bus)
                self.assertEqual(marker.exists(), fail_close)
                restarted = Bus()
                with self.bench(restarted, marker) as bench:
                    state = bench.state()
                    self.assertEqual(state["locked"], fail_close, state)
                    self.assertEqual(state["enabled"], not fail_close)
                    if fail_close:
                        with self.assertRaises(RuntimeError):
                            bench.program(ON, state["ticket"], True)
                self.assertEqual(restarted.events("write"), [])

    def test_unverified_off_warning_survives_simultaneous_close_error_and_restart(self):
        for contact_lost in (False, True):
            with self.subTest(contact_lost=contact_lost):
                self.check_failed_shutdown(contact_lost)

    def check_failed_shutdown(self, contact_lost):
        bus = Bus()
        bus.active_inputs.extend([1, 3, 1] if contact_lost else [0])
        bus.drop.add(("off", 2))
        enter = TransportWire.__enter__

        def opened(wire):
            enter(wire)

            def close():
                if wire.phase == "off":
                    raise OSError("Schließfehler")

            wire._serial.close = close
            return wire

        with TemporaryDirectory() as tmp:
            marker = Path(tmp) / "live.lockout"
            stop = None if contact_lost else lambda b: b.stop()
            with patch.object(TransportWire, "__enter__", opened), \
                    self.bench(bus, marker, after_ack=stop) as bench:
                self.submit(bench, ON)
                state = self.wait_for_diagnosis(bench, bus, 2)
                self.assertTrue(state["locked"])
            self.assertEqual(bus.writes("active"), [1, 1] if contact_lost else [1])
            self.assertEqual(bus.writes("off"), [0, 0])
            self.assert_idle_runtime(bus)
            with self.bench(Bus(), marker) as restarted:
                self.assertTrue(restarted.state()["locked"])
                for message in (state["message"], marker.read_text(), restarted.state()["message"]):
                    self.assertIn("AUS nicht eindeutig verifiziert! Unabhängig physisch abschalten", message)
                    self.assertIn("AUS: S2: Data_Exchange", message)
                    if contact_lost:
                        self.assertIn("Zuvor: S3.I1 folgt dem Programmausgang nicht.", message)
                    else:
                        self.assertNotIn("Zuvor:", message)
                    self.assertIn("Adapter nicht sauber geschlossen", message)

    def test_combined_diagnostic_is_bounded_and_only_rendered_after_zero_attempts(self):
        for driver_error in (False, True):
            with self.subTest(driver_error=driver_error), TemporaryDirectory() as tmp:
                marker = Path(tmp) / "live.lockout"
                bus = Bus()
                bus.active_inputs.append(1)
                bus.drop.add(("off", 2))
                formatted = []
                detail = live_wire._fault_detail

                def observe(error):
                    formatted.append(bus.writes("off"))
                    return detail(error)

                def fail(_):
                    if driver_error:
                        raise OSError("interner Treiberpfad")
                    raise live_wire.WireError("Fehler\n" + "x" * 1000)

                with patch.object(live_wire, "_fault_detail", observe), \
                        self.bench(bus, marker, after_ack=fail) as bench:
                    self.submit(bench, ON)
                    state = self.wait_for_diagnosis(bench, bus, 2)
                    self.assertTrue(state["locked"])
                self.assertEqual(formatted, [[0, 0], [0, 0]])
                message = marker.read_text()
                self.assertLessEqual(len(message), 240)
                self.assertNotIn("interner Treiberpfad", message)
                self.assertNotIn("\n", message)
                self.assertIn("Zuvor: Lokaler E/A-Fehler" if driver_error else "Zuvor: Fehler?", message)
                self.assertIn("AUS: S2: Data_Exchange", message)
                self.assert_idle_runtime(bus)

    def test_missing_watchdog_confirmation_prevents_scan_and_s3_reset(self):
        diag = TransportWire._diag
        for station in (2, 3):
            with self.subTest(station=station), TemporaryDirectory() as tmp:
                marker = Path(tmp) / "live.lockout"
                bus = Bus()

                def missing_watchdog(wire, address):
                    result = diag(wire, address)
                    if address == station and address in wire.configured:
                        result.b1 &= ~result.B1_WD
                    return result

                with patch.object(TransportWire, "_diag", missing_watchdog), self.bench(bus, marker) as bench:
                    self.submit(bench, ON)
                    state = self.wait_for_diagnosis(bench, bus, 2)
                    self.assertTrue(state["locked"] and marker.exists())
                    self.assertIn(f"S{station}: Betriebsbereitschaft/Watchdog", state["message"])
                    if station == 3:
                        bench.reset(state["ticket"], True)
                        state = self.wait_for_diagnosis(bench, bus, 3)
                        self.assertTrue(state["locked"] and marker.exists())
                        self.assertIn("S3 nicht betriebsbereit", state["message"])
                self.assertEqual(bus.events("scan"), [])
                self.assertEqual(bus.events("write"), [("off", 0), ("off", 0)])
                self.assert_off(bus)

    def test_installed_run_faults_require_new_installation_after_restart_and_stable_reset(self):
        source = "S2.Q0 := S3.I0;"
        project = {"version": 1, "addresses": [2, 3], "program": source}
        cases = (
            ("contact_lost", [1, 3, 1], 2, "S3.I1 folgt"),
            # 2 x 1/64 s pro Runde: nach 23 Intervallen erstmals >= 700 ms.
            ("contact_missing", [1] * 24, 23, "S3.I1 folgt"),
            ("late", [1, 3], 1, "Programmzyklus verspätet"),
        )
        for fault, samples, acknowledgements, reason in cases:
            with self.subTest(fault=fault), TemporaryDirectory() as tmp:
                marker = Path(tmp) / "live.lockout"
                bus = Bus()
                bus.active_inputs.extend(samples)

                def after_ack(_):
                    if fault == "late":
                        bus.clock.advance(.350)

                with self.bench(bus, marker, after_ack=after_ack) as bench:
                    old = bench.install(project, None, bench.state()["ticket"], True)
                    ticket = bench.state()["ticket"]
                    bench.start_installed(old["id"], source, ticket, True)
                    state = self.wait_for_diagnosis(bench, bus, 2)
                    self.assertTrue(state["locked"] and state["can_reset"], state)
                    self.assertIn(reason, state["message"])
                    self.assertEqual(state["program_status"]["cycles"], acknowledgements)
                    self.assertIsNone(state["feedback_status"])
                    with self.assertRaises(RuntimeError):
                        bench.start_installed(old["id"], source, state["ticket"], True)
                self.assertEqual(bus.writes("active"), [1] * acknowledgements)
                self.assertEqual(list(bus.active_inputs), [])
                self.assert_off(bus)
                self.assert_idle_runtime(bus)
                self.assertIn(reason, marker.read_text())

                fresh = Bus()
                with self.bench(fresh, marker, after_ack=lambda b: b.stop()) as bench:
                    state = bench.state()
                    self.assertTrue(state["locked"])
                    self.assertIsNone(state["installed"])
                    self.assertIn(reason, state["message"])
                    with self.assertRaises(RuntimeError):
                        bench.install(project, None, state["ticket"], True)
                    for n, (sample, message) in enumerate(((2, "Hilfskontakt"), (1, "Schalter")), 2):
                        fresh.rest_sample = sample
                        bench.reset(state["ticket"], True)
                        state = self.wait_for_diagnosis(bench, fresh, n)
                        self.assertTrue(state["locked"] and marker.exists())
                        self.assertIn(message, state["message"])
                    fresh.rest_sample = 0
                    bench.reset(state["ticket"], True)
                    ready = self.wait_for_diagnosis(bench, fresh, 4)
                    self.assertTrue(ready["enabled"], ready)
                    self.assertFalse(marker.exists())
                    self.assertEqual(fresh.events("prm"), [(3,)] * 3)
                    rest = [(word, stamp) for _, word, stamp in fresh.events("input")]
                    self.assertEqual([word for word, _ in rest[:2]], [2, 1])
                    self.assertGreaterEqual(len(rest[2:]), 3)
                    self.assertTrue(all(word == 0 for word, _ in rest[2:]))
                    self.assertGreaterEqual(rest[-1][1] - rest[2][1], .300)
                    with self.assertRaises(RuntimeError):
                        bench.start_installed(old["id"], source, ready["ticket"], True)
                    new = bench.install(project, None, ready["ticket"], True)
                    self.assertNotEqual(new["id"], old["id"])
                    with self.assertRaises(RuntimeError):
                        bench.start_installed(new["id"], source, ticket, True)
                    self.assertEqual(fresh.events("write"), [])
                    self.assertEqual(fresh.events("scan"), [])
                    fresh.active_inputs.append(0)
                    bench.start_installed(new["id"], source, bench.state()["ticket"], True)
                    stopped = self.wait_for_diagnosis(bench, fresh, 5)
                    self.assertFalse(stopped["locked"], stopped)
                    self.assertEqual(stopped["program_status"]["cycles"], 1)
                self.assertEqual(fresh.writes("active"), [0])
                self.assert_off(fresh)
                self.assert_idle_runtime(fresh)
                self.assertFalse(marker.exists())

    def test_bus_loss_or_missing_off_ack_latches_failure_across_diagnosis_and_restart(self):
        for missing_off in (False, True):
            with self.subTest(missing_off=missing_off), TemporaryDirectory() as tmp:
                marker = Path(tmp) / "live.lockout"
                bus = Bus()
                bus.active_inputs.append(0)

                def lose_ack(bench):
                    if missing_off:
                        bus.drop.add(("off", 2))
                        bench.stop()
                    else:
                        bus.drop.add(("active", 3))

                with self.bench(bus, marker, after_ack=lose_ack) as bench:
                    used = self.submit(bench, ON)
                    state = self.wait_for_diagnosis(bench, bus, 2)
                    self.assertTrue(state["locked"], state)
                    self.assertFalse(state["enabled"])
                    self.assertNotEqual(state["ticket"], used)
                    self.assertIn("AUS nicht eindeutig verifiziert" if missing_off else "S3: Data_Exchange",
                                  state["message"])
                    with self.assertRaises(RuntimeError):
                        bench.program(ON, state["ticket"], True)
                self.assertTrue(marker.exists())
                self.assertEqual(bus.events("confirmed"), [()])
                self.assertEqual(bus.events("missing_input_ack"), [] if missing_off else [("active",)])
                self.assertEqual(bus.writes("active"), [1])
                self.assertEqual(bus.writes("off"), [0, 0])
                self.assert_idle_runtime(bus)
                if missing_off:
                    self.assertEqual(bus.output, 0)  # applied is not the same as acknowledged
                    self.assertFalse(any(phase == "off" for phase, _, _ in bus.events("input")))
                else:
                    self.assert_off(bus)

                restarted = Bus()
                with self.bench(restarted, marker) as bench:
                    state = bench.state()
                    self.assertTrue(state["can_reset"], state)
                    self.assertEqual(state["program_status"]["cycles"], 0)
                    with self.assertRaises(RuntimeError):
                        bench.program(ON, state["ticket"], True)
                    self.assertEqual(restarted.events("confirmed"), [])
                    self.assertEqual(restarted.events("prm"), [])
                    bench.reset(state["ticket"], True)
                    reset = self.wait_for_diagnosis(bench, restarted, 2)
                    self.assertTrue(reset["enabled"], reset)
                    with self.assertRaises(RuntimeError):
                        bench.program(ON, state["ticket"], True)
                self.assertFalse(marker.exists())
                self.assertEqual(restarted.events("prm"), [(3,)])
                self.assertEqual(restarted.events("scan"), [])
                self.assertEqual(restarted.events("write"), [])


if __name__ == "__main__":
    unittest.main()
