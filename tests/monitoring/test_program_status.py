"""Live-Diagnose und Wire-Rückrufe ohne Sockets, serielle Ports oder pyprofibus."""

import hashlib
import io
import json
import math
import queue
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from email.message import Message
from types import SimpleNamespace
from unittest.mock import Mock, patch

from sentinel.services.live_access import Principal
from live_service import Bench, LiveHandler
from sentinel.profibus.live_wire import Wire, WireError
from runtime import Runtime


SOURCE = "S2.Q0 := S3.I0;"
BITS = (False, False, False, False)
LEAD_ACCESS = {"name": "Test", "role": "Leitung", "can_program": True, "can_reset": True}
TIMEOUT = 5
EMPTY = {"phase": "idle", "candidate": None, "current": None, "last": None,
         "age_ms": None, "cycles": 0, "min_ms": None, "mean_ms": None, "max_ms": None}


class Clock:
    def __init__(self):
        self.now = 128.0

    def monotonic(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class FakeRun:
    def __init__(self, evaluate, record, ended):
        self.evaluate = evaluate
        self.record = record
        self.ended = ended
        self.on_release = lambda: None

    def ack(self, at, interval=None, bits=BITS):
        self.record(.02, interval, bits, .025, .04, acknowledged_at=at)


class FakeWire:
    def __init__(self):
        self.calls = []
        self.runs = queue.Queue()
        self.release = threading.Semaphore(0)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def discover(self, cancel):
        self.calls.append("discover")
        return {2: 23, 3: 21}

    def confirm_isolated_bench(self):
        self.calls.append("confirm")

    def run_program(self, evaluate, cancel, notify, record, *, record_ack_time, ended):
        if not record_ack_time:
            raise AssertionError("Bench muss absolute Quittungszeiten anfordern.")
        self.calls.append("program")
        notify("Hardwareprogramm läuft bis STOP oder Schutzabschaltung.")
        run = FakeRun(evaluate, record, ended)
        self.runs.put(run)
        if not self.release.acquire(timeout=TIMEOUT):
            raise TimeoutError("Test hat FakeWire nicht freigegeben.")
        run.on_release()


class MemoryHandler(LiveHandler):
    """Use the real route handlers, but capture replies instead of using a socket."""

    def __init__(self, bench, path, body=None):
        self.server = SimpleNamespace(bench=bench, server_address=("localhost", 8443))
        self.path = path
        self.headers = Message()
        self.headers["Host"] = "localhost:8443"
        self.headers["Origin"] = "https://localhost:8443"
        if body is None:
            self.do_GET()
        else:
            raw = json.dumps(body).encode("utf-8")
            self.headers["Content-Type"] = "application/json"
            self.headers["Content-Length"] = str(len(raw))
            self.rfile = io.BytesIO(raw)
            self.connection = SimpleNamespace(settimeout=lambda _: None)
            self.do_POST()

    def _principal(self):
        return Principal("Test", "Leitung")

    def reply(self, status, value, mime="application/json"):
        self.status, self.body = status, value


class ProgramStatusTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        patcher = patch("live_service.time", SimpleNamespace(
            monotonic=self.clock.monotonic, time=lambda: 1_700_000_000.0))
        patcher.start()
        self.addCleanup(patcher.stop)

    def new_bench(self):
        wire = FakeWire()
        bench = Bench(lambda: wire)
        self.addCleanup(bench.close)
        self.addCleanup(wire.release.release)
        self.wait_ready(bench)
        self.assertTrue(bench.thread.is_alive())
        return bench, wire

    def wait_ready(self, bench):
        with bench.lock:
            self.assertTrue(bench.lock.wait_for(bench.ready, timeout=TIMEOUT), bench.state())

    @staticmethod
    def install(bench, source):
        before = bench.state()
        expected_id = None if before["installed"] is None else before["installed"]["id"]
        return bench.install({"version": 1, "addresses": [2, 3], "program": source},
                             expected_id, before["ticket"], True)

    def accept(self, bench, wire, source=SOURCE, *, installed=None):
        if installed is None:
            installed = self.install(bench, source)
        raw_ticket = bench.state()["ticket"]
        state = MemoryHandler(bench, "/api/live")
        self.assertEqual(state.status, 200)
        ticket = state.body["ticket"]
        response = MemoryHandler(bench, "/api/live/program", {
            "installed_id": installed["id"], "source": source, "ticket": ticket, "confirmed": True,
        })
        self.assertEqual(response.status, 202)
        self.assertEqual(response.body, {"accepted": True})
        submitted, run = self.checking(bench, wire, ticket, installed)
        self.assertIsNotNone(submitted["candidate"])
        self.assertEqual(submitted["candidate"]["sha256"], installed["sha256"])
        run_id = submitted["candidate"]["id"]
        self.assertNotEqual(run_id, installed["id"])
        self.assertNotIn(run_id, (raw_ticket, bench.state()["ticket"]))
        return submitted, run

    def checking(self, bench, wire, ticket, installed=None):
        run = wire.runs.get(timeout=TIMEOUT)
        observed = MemoryHandler(bench, "/api/live")
        self.assertEqual(observed.status, 200)
        self.assertEqual(observed.body["installed"], installed)
        submitted = observed.body["program_status"]
        self.assertEqual(submitted["phase"], "checking")
        self.assertIsNone(submitted["current"])
        self.assertEqual(submitted["cycles"], 0)
        self.assertIsNone(submitted["age_ms"])
        if submitted["candidate"] is not None:
            identity = submitted["candidate"]
            self.assertEqual(set(identity), {"id", "sha256"})
            self.assertRegex(identity["id"], r"\A[0-9a-f]{32}\Z")
            self.assertRegex(identity["sha256"], r"\A[0-9a-f]{64}\Z")
            self.assertNotIn(identity["id"], (ticket, observed.body["ticket"]))
        return submitted, run

    @staticmethod
    def status(bench):
        return bench.state()["program_status"]

    def test_202_and_read_routes_wait_for_ack_without_touching_bus(self):
        bench, wire = self.new_bench()
        self.assertEqual(self.status(bench), EMPTY)
        accepted, run = self.accept(bench, wire)
        self.assertTrue(run.evaluate(1))  # Eine Auswertung allein ist keine Quittung.
        observed = MemoryHandler(bench, "/api/live")
        self.assertEqual(observed.status, 200)
        self.assertEqual(observed.body["program_status"], accepted)
        run.record(.02, None, BITS, .025, .04)  # Kein absoluter Quittungszeitpunkt.
        self.assertEqual(self.status(bench), accepted)

        run.ack(self.clock.now)
        before = bench.state()
        running = before["program_status"]
        self.assertIsNotNone(accepted["candidate"])
        self.assertEqual(running, {**EMPTY, "phase": "running", "current": accepted["candidate"],
                                   "last": accepted["candidate"], "age_ms": 0.0, "cycles": 1})
        bus_calls = list(wire.calls)
        direct = MemoryHandler(bench, "/api/live")
        self.assertEqual(direct.status, 200)
        ticket = direct.body["ticket"]
        self.assertRegex(ticket, r"\A[0-9a-f]{32}\Z")
        self.assertNotEqual(ticket, before["ticket"])
        expected = {**before, "ticket": ticket, "access": LEAD_ACCESS}
        self.assertEqual(direct.body, expected)
        self.assertEqual(wire.calls, bus_calls)
        # Bei gleicher Revision greift der reguläre Long-Poll-Timeout. Die
        # monotone Diagnosezeit bleibt dabei unabhängig von der Hostzeit stehen.
        waiting = MemoryHandler(bench, f"/api/live/wait?after={before['edge_revision']}")
        self.assertEqual(waiting.status, 200)
        self.assertEqual(waiting.body, expected)
        self.assertEqual(wire.calls, bus_calls)
        self.assertEqual(bench.state()["ticket"], before["ticket"])
        running["current"]["sha256"] = "mutated"
        running["last"]["id"] = "mutated"
        self.assertEqual(self.status(bench)["current"], accepted["candidate"])
        self.assertEqual(self.status(bench)["last"], accepted["candidate"])

    def test_wait_ms_measures_only_long_poll_before_snapshot(self):
        bench, wire = self.new_bench()
        _, run = self.accept(bench, wire)
        original_state = bench.state

        def snapshot():
            self.clock.advance(.03125)
            return original_state()

        cases = (
            ("Änderung", (.0625, .060546875), (.1, .1), 123),
            ("Budget überschritten", (.875,), (.1,), 800),
            ("Restbudget", (.125,) * 6 + (.0625,), (.1,) * 6 + (.05,), 800),
            ("Stehende Uhr", (0,) * 8, (.1,) * 8, 0),
        )
        for case, delays, timeouts, expected in cases:
            with self.subTest(case=case):
                run.ack(self.clock.now)
                revision = bench.state()["edge_revision"]
                steps = iter(enumerate(delays, 1))

                def wait_for(predicate, *, timeout):
                    self.assertFalse(predicate())
                    step, delay = next(steps)
                    self.assertAlmostEqual(timeout, timeouts[step - 1])
                    self.clock.advance(delay)
                    if case == "Änderung" and step == len(delays):
                        bench.edge_revision += 1
                    return predicate()

                with patch.object(bench.lock, "wait_for", side_effect=wait_for) as wait:
                    with patch.object(bench, "state", side_effect=snapshot):
                        response = MemoryHandler(bench, f"/api/live/wait?after={revision}")
                    self.assertEqual(wait.call_count, len(timeouts))
                self.assertEqual(response.status, 200)
                self.assertEqual(response.body["wait_ms"], expected)
                self.assertNotIn("wait_ms", response.body["program_status"])
                self.assertEqual(response.body["program_status"]["age_ms"], (sum(delays) + .03125) * 1000)
                direct = MemoryHandler(bench, "/api/live")
                self.assertEqual(direct.body, {**response.body, "wait_ms": 0})

        with patch.object(bench.lock, "wait_for") as wait:
            self.assertEqual(bench.wait_state(revision - 1)["wait_ms"], 0)
            with patch.object(bench.waiters, "acquire", return_value=False):
                self.assertEqual(bench.wait_state(revision)["wait_ms"], 0)
            wait.assert_not_called()

    def test_stop_and_end_notify_waiters_before_worker_returns(self):
        for by_stop in (True, False):
            with self.subTest(by_stop=by_stop):
                bench, wire = self.new_bench()
                _, run = self.accept(bench, wire)
                run.ack(self.clock.now)
                revision = bench.state()["edge_revision"]
                waiting = threading.Event()
                original_wait = bench.lock.wait
                wakes = []

                def observed_wait(timeout):
                    self.assertEqual(timeout, .1)
                    waiting.set()
                    # Hier nur notify testen, unabhängig vom Scheduling innerhalb eines Poll-Abschnitts.
                    result = original_wait(TIMEOUT)
                    wakes.append(result)
                    return result

                with patch.object(bench.lock, "wait", side_effect=observed_wait):
                    with ThreadPoolExecutor(max_workers=1) as pool:
                        pending = pool.submit(bench.wait_state, revision)
                        self.assertTrue(waiting.wait(TIMEOUT))
                        # Erst handeln, wenn Condition.wait die Sperre freigegeben hat.
                        with bench.lock:
                            self.clock.advance(.0625)
                            if by_stop:
                                bench.stop()
                        if not by_stop:
                            run.ended()
                        status = pending.result(timeout=TIMEOUT)
                self.assertEqual(wakes, [True])  # notify_all, nicht erst Abschnittstimeout
                self.assertEqual(status["busy"], "program")
                self.assertEqual(status["edge_revision"], revision)
                self.assertEqual(status["wait_ms"], 62)
                self.assertEqual(status["program_status"]["phase"], "stopping")
                self.assertIsNone(status["program_status"]["current"])

    def test_running_waiter_detects_end_without_notify_when_lock_is_held(self):
        bench, wire = self.new_bench()
        accepted, run = self.accept(bench, wire)
        run.ack(self.clock.now)
        before = bench.state()
        self.assertEqual(before["program_status"]["current"], accepted["candidate"])
        waiting = threading.Event()
        expire_slice = threading.Event()

        def timeout_wait(timeout):
            self.assertEqual(timeout, .1)
            self.assertFalse(waiting.is_set())
            # Simulierter Abschnittstimeout, aber dieselbe Sperrübergabe wie bei Condition.wait.
            bench.lock.release()
            try:
                waiting.set()
                self.assertTrue(expire_slice.wait(TIMEOUT))
            finally:
                bench.lock.acquire()
            return False

        with patch.object(bench.lock, "notify_all", wraps=bench.lock.notify_all) as notify:
            with patch.object(bench.lock, "wait", side_effect=timeout_wait) as wait:
                with ThreadPoolExecutor(max_workers=2) as pool:
                    pending = pool.submit(bench.wait_state, before["edge_revision"])
                    try:
                        self.assertTrue(waiting.wait(TIMEOUT))
                        with bench.lock:
                            # Der Endrückruf muss zurückkehren, während dieser Thread die Sperre hält.
                            pool.submit(run.ended).result(timeout=TIMEOUT)
                            self.clock.advance(.125)
                    finally:
                        expire_slice.set()
                    status = pending.result(timeout=TIMEOUT)
                wait.assert_called_once_with(.1)
            notify.assert_not_called()

        self.assertFalse(bench.cancel.is_set())
        self.assertEqual(status["busy"], "program")
        self.assertEqual(status["edge_revision"], before["edge_revision"])
        self.assertEqual(status["wait_ms"], 125)
        self.assertEqual(status["program_status"], {**EMPTY, "phase": "stopping", "last": accepted["candidate"],
                                                   "age_ms": 125.0, "cycles": 1})

    def test_statistics_and_exact_stale_boundary_without_bit_edges(self):
        bench, wire = self.new_bench()
        accepted, run = self.accept(bench, wire)
        run.ack(self.clock.now)
        first = self.status(bench)
        self.assertEqual(first["cycles"], 1)
        for key in ("min_ms", "mean_ms", "max_ms"):
            self.assertIsNone(first[key])
        revision = bench.state()["edge_revision"]
        for seconds in (.0625, .015625, .03125):
            self.clock.advance(seconds)
            self.assertEqual(self.status(bench)["age_ms"], seconds * 1000)
            run.ack(self.clock.now, seconds * 1000)
        after = self.status(bench)
        self.assertEqual(bench.state()["edge_revision"], revision)
        self.assertEqual(after["cycles"], 4)
        self.assertEqual(after["age_ms"], 0.0)
        self.assertEqual(after["min_ms"], 15.625)
        self.assertAlmostEqual(after["mean_ms"], (62.5 + 15.625 + 31.25) / 3)
        self.assertEqual(after["max_ms"], 62.5)

        boundary = self.clock.now + .350
        self.clock.now = math.nextafter(boundary, -math.inf)
        self.assertEqual(self.status(bench)["phase"], "running")
        self.assertEqual(self.status(bench)["current"], accepted["candidate"])
        self.clock.now = boundary
        stale = self.status(bench)
        self.assertAlmostEqual(stale["age_ms"], 350)
        self.assertEqual(stale["phase"], "stale")
        self.assertIsNone(stale["current"])
        self.assertIsNone(stale["candidate"])
        self.assertEqual(stale["last"], accepted["candidate"])
        self.assertEqual(stale["cycles"], 4)
        self.clock.advance(.010)
        self.assertIsNone(self.status(bench)["current"])

    def test_stop_rejects_late_ack_and_old_callback_cannot_taint_next_run(self):
        bench, wire = self.new_bench()
        accepted, old = self.accept(bench, wire)
        old.ack(self.clock.now)
        bench.stop()
        self.assertEqual(self.status(bench)["phase"], "stopping")
        self.clock.advance(.0625)
        old.ack(self.clock.now, 62.5, (True, False, False, False))
        stopped = {**EMPTY, "phase": "stopping", "last": accepted["candidate"],
                   "age_ms": 62.5, "cycles": 1}
        self.assertEqual(self.status(bench), stopped)
        old.ended()
        wire.release.release()
        self.wait_ready(bench)
        self.assertEqual(self.status(bench), {**stopped, "phase": "idle"})

        next_status, following = self.accept(bench, wire, "S2.Q0 := FALSE;")
        self.assertEqual(next_status, {**EMPTY, "phase": "checking",
                                       "candidate": next_status["candidate"], "last": accepted["candidate"]})
        before = bench.state()
        self.assertEqual(before["edges"], [])
        self.assertIsNone(before["peak_ms"])
        old.ack(self.clock.now, 500.0, (True, True, True, True))
        old.ended()
        self.assertEqual(bench.state(), before)
        bench.stop()
        following.ack(self.clock.now)
        self.assertEqual(self.status(bench), {**EMPTY, "phase": "stopping", "last": accepted["candidate"]})
        wire.release.release()
        self.wait_ready(bench)
        idle = self.status(bench)
        self.assertEqual(idle, {**stopped, "phase": "idle"})

    def test_stop_counts_only_pre_stop_acks_even_if_recorded_later(self):
        bench, wire = self.new_bench()
        accepted, run = self.accept(bench, wire)
        first = self.clock.now
        self.clock.advance(.03125)
        second = self.clock.now
        self.clock.advance(.015625)
        stop_at = self.clock.now
        bench.stop()
        self.assertEqual(self.status(bench), {**EMPTY, "phase": "stopping"})

        run.ack(first)
        run.ack(second, 31.25)
        stopped = {**EMPTY, "phase": "stopping", "last": accepted["candidate"],
                   "age_ms": 15.625, "cycles": 2, "min_ms": 31.25, "mean_ms": 31.25, "max_ms": 31.25}
        self.assertEqual(self.status(bench), stopped)
        run.ack(stop_at, 99.0)  # Gleichheit ist nicht vor STOP.
        self.clock.advance(.0625)
        bench.stop()  # Darf die erste STOP-Grenze nicht verschieben.
        run.ack(stop_at + .03125, 99.0)
        self.assertEqual(self.status(bench), {**stopped, "age_ms": 78.125})
        wire.release.release()
        self.wait_ready(bench)
        self.assertEqual(self.status(bench), {**stopped, "phase": "idle", "age_ms": 78.125})

    def test_end_signal_invalidates_before_worker_returns_even_without_stop(self):
        bench, wire = self.new_bench()
        accepted, run = self.accept(bench, wire)
        run.ack(self.clock.now)
        with ThreadPoolExecutor(max_workers=1) as pool:
            with bench.lock:
                # Das Zyklusende muss trotz belegter Sperre zur AUS-Phase zurückkehren.
                pool.submit(run.ended).result(timeout=TIMEOUT)
                self.assertEqual(self.status(bench)["phase"], "stopping")
        self.assertFalse(bench.cancel.is_set())
        before = bench.state()
        self.assertEqual(before["busy"], "program")
        self.assertEqual(before["program_status"], {**EMPTY, "phase": "stopping", "last": accepted["candidate"],
                                                    "age_ms": 0.0, "cycles": 1})
        run.ack(self.clock.now, 99.0, (True, True, True, True))
        self.assertEqual(bench.state(), before)
        wire.release.release()
        self.wait_ready(bench)
        self.assertEqual(self.status(bench)["phase"], "idle")

    def test_evaluator_fault_before_or_after_first_ack(self):
        for acknowledged in (False, True):
            with self.subTest(acknowledged=acknowledged):
                bench, wire = self.new_bench()
                error = RuntimeError("Scriptfehler im Test")
                scan = Runtime.scan
                inputs = []

                def fail_scan(runtime, image):
                    inputs.append(image)
                    if acknowledged and len(inputs) == 1:
                        return scan(runtime, image)
                    raise error

                with patch.object(Runtime, "scan", fail_scan):
                    accepted, run = self.accept(bench, wire)
                    expected = EMPTY
                    if acknowledged:
                        self.assertIs(run.evaluate(0), False)
                        run.ack(self.clock.now)
                        expected = {**EMPTY, "last": accepted["candidate"], "age_ms": 0.0, "cycles": 1}
                        self.assertEqual(self.status(bench)["current"], accepted["candidate"])
                    run.on_release = lambda: run.evaluate(0)
                    wire.release.release()
                    self.wait_ready(bench)
                self.assertEqual(inputs, [{2: 0, 3: 0}] * (2 if acknowledged else 1))
                actual = bench.state()
                self.assertTrue(actual["locked"])
                self.assertIn(str(error), actual["message"])
                self.assertEqual(actual["program_status"], expected)
                run.ack(self.clock.now)
                self.assertEqual(self.status(bench), expected)

    def test_digest_normalizes_only_line_endings_and_id_changes_per_run(self):
        bench, wire = self.new_bench()
        base = "(* café e\u0301 *)\nS2.Q0 := S3.I0;\n"
        mixed = base.replace("\n", "\r\n", 1).removesuffix("\n") + "\r"
        prior_ids = set()
        installed = self.install(bench, base)
        for source, canonical in ((base, base), (mixed, base), (base, base),
                                  (base.rstrip(), base.rstrip()), (base.lower(), base.lower()),
                                  (base.replace("e\u0301", "é"), base.replace("e\u0301", "é"))):
            with self.subTest(source=source):
                if canonical != base:
                    installed = self.install(bench, canonical)
                accepted, run = self.accept(bench, wire, source, installed=installed)
                identity = accepted["candidate"]
                self.assertEqual(identity["sha256"], hashlib.sha256(
                    b"sentinel-bench-st-v1\n" + canonical.encode("utf-8")).hexdigest())
                self.assertNotIn(identity["id"], prior_ids)
                prior_ids.add(identity["id"])
                run.ack(self.clock.now)
                self.assertEqual(self.status(bench)["current"], identity)
                wire.release.release()
                self.wait_ready(bench)
                self.assertEqual(self.status(bench)["last"], identity)

    def test_unknown_identity_is_never_current(self):
        bench, wire = self.new_bench()
        # Nicht als UTF-8 installierbar; die Altfall-Diagnose bleibt ein interner Bench-Test.
        ticket = bench.state()["ticket"]
        bench.program("(* \ud800 *)\n" + SOURCE, ticket, True)
        accepted, run = self.checking(bench, wire, ticket)
        self.assertIsNone(accepted["candidate"])
        run.ack(self.clock.now)
        unknown = self.status(bench)
        self.assertNotEqual(unknown["phase"], "running")
        self.assertIsNone(unknown["current"])
        self.assertIsNone(unknown["last"])

    def test_close_joins_active_worker_and_new_instance_starts_empty(self):
        bench, wire = self.new_bench()
        accepted, run = self.accept(bench, wire)
        run.ack(self.clock.now)
        self.assertEqual(self.status(bench)["last"], accepted["candidate"])
        with ThreadPoolExecutor(max_workers=1) as pool:
            closing = pool.submit(bench.close)
            try:
                self.assertTrue(bench.cancel.wait(TIMEOUT))
                self.assertEqual(self.status(bench)["phase"], "stopping")
                self.assertIsNone(self.status(bench)["current"])
            finally:
                wire.release.release()
            closing.result(timeout=TIMEOUT)
        self.assertFalse(bench.thread.is_alive())
        self.assertEqual(self.status(bench)["phase"], "idle")
        replacement, _ = self.new_bench()
        run.ack(self.clock.now, 90.0)
        self.assertEqual(self.status(replacement), EMPTY)


class StubTransportWire(Wire):
    """Keep the real program loop, callback dispatch and shutdown; stub bus I/O."""

    def __init__(self, clock, fail_output=False):
        super().__init__("unused")
        self.clock = clock
        self.fail_output = fail_output
        self.events = []

    def _open(self):
        pass

    def _start(self, cancel):
        pass

    def _identify(self, cancel):
        pass

    def _configure(self, address, cancel):
        pass

    def _diag(self, address):
        return SimpleNamespace(identNumber={2: 23, 3: 21}[address], masterAddr=0,
                               b0=0, b1=12, b2=0, B1_ONE=4, B1_WD=8)

    def _baseline(self, cancel):
        pass

    def _quiet(self, duration, cancel=None):
        self.clock.advance(duration)

    def _io(self, address, value=0, *, latest=None):
        if address == 3:
            self.clock.advance(1 / 64)
            return 0
        if latest is None:
            self.events.append(("off-write", value))
        else:
            self.events.append(("submit", self.clock.now))
            self.clock.advance(1 / 32)
            if self.fail_output:
                raise WireError("Stub: keine Ausgangsquittung")
            self.events.append(("ack", self.clock.now))
        return 0

    def _off(self, uncertain):
        self.events.append(("off", uncertain))
        super()._off(uncertain)


class WireProgramCallbackTests(unittest.TestCase):
    def test_record_after_output_ack_and_end_before_off(self):
        clock = Clock()
        wire = StubTransportWire(clock)
        wire.confirm_isolated_bench()
        begin = clock.now
        records = []
        messages = []

        def record(elapsed, cycle_ms, bits, submitted, acknowledged, *, acknowledged_at):
            self.assertEqual(wire.events[-1], ("ack", acknowledged_at))
            self.assertEqual(acknowledged_at, begin + acknowledged)
            self.assertEqual(wire.events[-2], ("submit", begin + submitted))
            self.assertLessEqual(elapsed, submitted)
            self.assertEqual(acknowledged - submitted, 1 / 32)
            records.append((cycle_ms, bits))

        def ended():
            wire.events.append(("ended", len(records)))

        with patch("sentinel.profibus.live_wire.monotonic", clock.monotonic), patch("sentinel.profibus.live_wire.sleep", clock.advance):
            wire.run_program(lambda _: False, lambda: len(records) == 2, messages.append, record,
                             record_ack_time=True, ended=ended)
        self.assertEqual(records, [(None, BITS), (46.875, BITS)])
        self.assertEqual(wire.events[-4:], [("ended", 2), ("off", False), ("off-write", 0), ("off-write", 0)])
        self.assertIn("STOP", messages[-1])

    def test_legacy_record_receives_exactly_five_positional_arguments(self):
        clock = Clock()
        wire = StubTransportWire(clock)
        wire.confirm_isolated_bench()
        records = []

        def record(elapsed, cycle_ms, bits, submitted, acknowledged, /):
            records.append((elapsed, cycle_ms, bits, submitted, acknowledged))

        with patch("sentinel.profibus.live_wire.monotonic", clock.monotonic), patch("sentinel.profibus.live_wire.sleep", clock.advance):
            wire.run_program(lambda _: False, lambda: bool(records), lambda _: None, record)
        self.assertEqual(records, [(1 / 64, None, BITS, 1 / 64, 3 / 64)])
        self.assertEqual([kind for kind, _ in wire.events], ["submit", "ack", "off", "off-write", "off-write"])

    def test_record_type_error_is_not_retried(self):
        clock = Clock()
        wire = StubTransportWire(clock)
        wire.confirm_isolated_bench()
        record = Mock(side_effect=TypeError("Fehler im Rückruf"))

        with patch("sentinel.profibus.live_wire.monotonic", clock.monotonic), patch("sentinel.profibus.live_wire.sleep", clock.advance):
            with self.assertRaisesRegex(TypeError, "Fehler im Rückruf"):
                wire.run_program(lambda _: False, lambda: False, lambda _: None, record, record_ack_time=True)
        record.assert_called_once()
        self.assertEqual(wire.events[-3:], [("off", True), ("off-write", 0), ("off-write", 0)])

    def test_raising_end_diagnostic_cannot_prevent_off_or_hide_original_fault(self):
        for fail_output in (False, True):
            with self.subTest(fail_output=fail_output):
                clock = Clock()
                wire = StubTransportWire(clock, fail_output=fail_output)
                wire.confirm_isolated_bench()
                record = Mock()
                messages = []

                def ended():
                    wire.events.append(("ended", record.call_count))
                    raise RuntimeError("Diagnoserückruf fehlgeschlagen")

                with patch("sentinel.profibus.live_wire.monotonic", clock.monotonic), patch("sentinel.profibus.live_wire.sleep", clock.advance):
                    args = (lambda _: False, lambda: record.call_count > 0, messages.append, record)
                    if fail_output:
                        with self.assertRaisesRegex(WireError, "keine Ausgangsquittung"):
                            wire.run_program(*args, ended=ended)
                        record.assert_not_called()
                    else:
                        wire.run_program(*args, ended=ended)
                        record.assert_called_once()
                self.assertEqual(wire.events[-4:], [("ended", int(not fail_output)), ("off", fail_output),
                                                    ("off-write", 0), ("off-write", 0)])
                self.assertIn("AUS über S3.I1 verifiziert", messages[-1])
