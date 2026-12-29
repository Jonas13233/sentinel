"""Quittierte Soll/Ist-Proben: echte Bench/Wire-Abläufe ohne Hardware."""

from collections import deque
from contextlib import contextmanager
from functools import partial
from threading import Thread
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from live_service import Bench
from runtime import Runtime
from tests.services.test_bench_scan import Bus, STATIONS, TIMEOUT, TransportWire


SOURCE = "S2.Q0 := S3.I0;"
ON = "S2.Q0 := TRUE;"


class FeedbackTransport(TransportWire):
    def _off(self, uncertain):
        # Das Endsignal muss die Probe schon vor der ersten Abschaltnull entwerten.
        self.bus.before_off.append(self.bus.bench.state())
        return super()._off(uncertain)

    def _exchange(self, request, **kwargs):
        if self.phase != "off" or request.da != 3 or request.kind != "dx":
            return super()._exchange(request, **kwargs)
        # Auch die AUS-Prüfung liest ein unabhängiges Skript, nicht bus.output.
        assert request.da in self.configured and not request.du
        self._step()
        request.fc = 0x6D
        sample = self.bus.off_inputs.popleft()
        self.bus.record("input", "off", sample, self.bus.clock.now)
        return SimpleNamespace(fc=0x08, dae=b"", sae=b"", du=bytes((sample, 0, 0, 0)))


class FeedbackBus(Bus):
    def __init__(self, active_inputs):
        super().__init__()
        self.active_inputs.extend(active_inputs)
        self.off_inputs = deque((2, 0, 0))
        self.before_off = []

    def connect(self):
        return FeedbackTransport(self)


class FeedbackAssertions:
    def assert_probe(self, state, cycle, age_ms, expected, actual, command, waiting):
        status = state["program_status"]
        self.assertEqual(status["phase"], "running", state)
        self.assertEqual(status["cycles"], cycle)
        run_id = status["current"]["id"]
        self.assertRegex(run_id, r"\A[0-9a-f]{32}\Z")
        probe = state["feedback_status"]
        self.assertIsInstance(probe, dict, state)
        self.assertEqual(set(probe), {"run_id", "cycle", "age_ms", "expected", "actual", "command", "waiting"})
        self.assertEqual(probe["run_id"], run_id)
        self.assertIs(type(probe["cycle"]), int)
        self.assertEqual(probe["cycle"], cycle)
        self.assertIn(type(probe["age_ms"]), (float, int))
        self.assertAlmostEqual(probe["age_ms"], age_ms, places=1)
        for field, value in (("expected", expected), ("actual", actual), ("command", command), ("waiting", waiting)):
            self.assertIs(probe[field], value, (field, state))
        return probe


class FeedbackWireTests(FeedbackAssertions, unittest.TestCase):
    @contextmanager
    def bench(self, bus, after_ack):
        clock, record, scan = bus.clock, Bench.record, Runtime.scan
        samples = []

        def observe_record(bench, *args, **kwargs):
            record(bench, *args, **kwargs)
            samples.append(bench.state())
            after_ack(bench, len(samples))

        def timed_scan(runtime, inputs, **kwargs):
            # S3-Abtastung und S2-Einreichung müssen zeitlich unterscheidbar sein.
            clock.advance(1 / 128)
            return scan(runtime, inputs, **kwargs)

        with (patch("live_service.time", SimpleNamespace(monotonic=clock.monotonic, time=lambda: 1)),
              patch("sentinel.profibus.live_wire.monotonic", clock.monotonic),
              patch("sentinel.profibus.live_wire.sleep", clock.advance),
              patch("runtime.perf_counter", clock.monotonic),
              patch("runtime.monotonic_ns", lambda: int(clock.now * 1_000_000_000)),
              patch.object(Runtime, "scan", timed_scan),
              patch.object(Bench, "record", observe_record)):
            with patch("live_service.threading.Thread", partial(Thread, daemon=True)):
                bus.bench = Bench(bus.connect)
            try:
                initial = self.wait_for_diagnosis(bus, 1)
                self.assertIsNone(initial["feedback_status"])
                self.assertTrue(initial["enabled"], initial)
                yield bus.bench, samples
            finally:
                closing = Thread(target=bus.bench.close, daemon=True)
                closing.start()
                closing.join(TIMEOUT)
                self.assertFalse(closing.is_alive(), "Bench.close did not return")
                self.assertFalse(bus.bench.thread.is_alive(), "Live worker did not exit")

    def wait_for_diagnosis(self, bus, count):
        bench = bus.bench
        with bench.lock:
            self.assertTrue(bench.lock.wait_for(
                lambda: len(bus.events("diagnose")) >= count and bench.scanned_at is not None
                and bench.busy == "idle", timeout=TIMEOUT), bus.trace)
        return bench.state()

    def assert_off(self, bus):
        self.assertEqual(bus.writes("off"), [0, 0])
        readings = [(value, at) for phase, value, at in bus.events("input") if phase == "off"]
        self.assertEqual([value for value, _ in readings], [2, 0, 0])
        self.assertGreaterEqual(readings[-1][1] - readings[-2][1], .020)
        self.assertEqual(bus.output, 0)
        before_off, = bus.before_off
        self.assertEqual(before_off["program_status"]["phase"], "stopping")
        self.assertIsNone(before_off["feedback_status"])

    def test_compare_previous_command_then_report_new_ack_and_waiting(self):
        inputs = [1, 1, 3, 3, 2, 3, 1, 1, 3]
        bus, before_first_ack, after_stop = FeedbackBus(inputs), [], []

        def after_ack(bench, count):
            if count == len(inputs):
                bench.stop()
                after_stop.append(bench.state())

        with self.bench(bus, after_ack) as (bench, samples):
            def before_reply(address):
                if address == 2 and not before_first_ack:
                    before_first_ack.append(bench.state())

            bus.before_active_reply = before_reply
            bench.program(SOURCE, bench.state()["ticket"], True)
            final = self.wait_for_diagnosis(bus, 2)

        before, = before_first_ack
        self.assertEqual(before["program_status"]["phase"], "checking")
        self.assertIsNone(before["feedback_status"])
        identity = before["program_status"]["candidate"]
        expected = [
            # Erwartet bei Abtastung, S3.I1, danach quittiert, wartet auf stabiles AUS
            (False, False, True, False),
            (True, False, True, False),
            (True, True, True, False),
            (True, True, True, False),
            (True, True, False, False),
            (False, True, False, True),
            (False, False, False, True),
            (False, False, True, False),
            (True, True, True, False),
        ]
        self.assertEqual(len(samples), len(expected))
        for cycle, (sample, bits) in enumerate(zip(samples, expected), 1):
            with self.subTest(cycle=cycle):
                self.assertEqual(sample["program_status"]["current"], identity)
                self.assertEqual(sample["program_status"]["age_ms"], 0)
                self.assert_probe(sample, cycle, 1000 * (1 / 128 + 1 / 64), *bits)
        for left, right in ((0, 1), (2, 3)):
            self.assertEqual(samples[left]["edges"], samples[right]["edges"])
            self.assertEqual(samples[left]["edge_revision"], samples[right]["edge_revision"])
        self.assertEqual([word for phase, word, _ in bus.events("input") if phase == "active"], inputs)
        self.assertEqual(bus.events("active_request"), [(3,), (2,)] * len(inputs))
        self.assertEqual(bus.writes("active"), [1, 1, 1, 1, 0, 0, 0, 1, 1])
        stopped, = after_stop
        self.assertEqual(stopped["program_status"]["phase"], "stopping")
        self.assertIsNone(stopped["feedback_status"])
        self.assertEqual(final["program_status"]["phase"], "idle")
        self.assertIsNone(final["feedback_status"])
        self.assertFalse(final["locked"], final)
        self.assertIn("STOP: AUS", final["message"])
        self.assert_off(bus)

    def test_missing_s3_after_on_keeps_original_shutdown_and_lockout(self):
        bus = FeedbackBus([0])

        def after_ack(_, count):
            if count == 1:
                bus.drop.add(("active", 3))

        with self.bench(bus, after_ack) as (bench, samples):
            bench.program(ON, bench.state()["ticket"], True)
            final = self.wait_for_diagnosis(bus, 2)
            self.assert_locked(bench, final, "S3: Data_Exchange fehlt oder ist nicht eindeutig.", 1)

        sample, = samples
        self.assert_probe(sample, 1, 1000 * (1 / 128 + 1 / 64), False, False, True, False)
        self.assertEqual(bus.events("missing_input_ack"), [("active",)])
        self.assertEqual(bus.events("active_request"), [(3,), (2,), (3,)])
        self.assertEqual(bus.writes("active"), [1])
        self.assert_off(bus)

    def test_persistent_mismatch_keeps_original_follow_deadline_and_lockout(self):
        bus = FeedbackBus([0] * 32)
        with self.bench(bus, lambda *_: None) as (bench, samples):
            bench.program(ON, bench.state()["ticket"], True)
            final = self.wait_for_diagnosis(bus, 2)
            self.assert_locked(bench, final, "S3.I1 folgt dem Programmausgang nicht.", len(samples))

        self.assertGreater(len(samples), 1)
        for cycle, sample in enumerate(samples, 1):
            self.assert_probe(sample, cycle, 1000 * (1 / 128 + 1 / 64), cycle > 1, False, True, False)
        readings = [at for phase, _, at in bus.events("input") if phase == "active"]
        self.assertEqual(len(readings), len(samples) + 1)
        self.assertLess(readings[-2] - readings[0], .700)
        self.assertGreaterEqual(readings[-1] - readings[0], .700)
        self.assertEqual(bus.writes("active"), [1] * len(samples))
        self.assertEqual(bus.events("active_request"), [(3,), (2,)] * len(samples) + [(3,)])
        self.assert_off(bus)

    def assert_locked(self, bench, final, message, cycles):
        self.assertTrue(final["locked"], final)
        self.assertFalse(final["enabled"], final)
        self.assertIn(message, final["message"])
        self.assertEqual(final["program_status"]["cycles"], cycles)
        self.assertIsNone(final["feedback_status"])
        with self.assertRaises(RuntimeError):
            bench.program(ON, final["ticket"], True)


class FeedbackRecordTests(FeedbackAssertions, unittest.TestCase):
    @contextmanager
    def bench(self, start=128.0):
        clock = Bus().clock
        clock.now = start
        with patch("live_service.time", SimpleNamespace(monotonic=clock.monotonic, time=lambda: 1)):
            # Isoliere Record-Fehlerinjektion von der realen Wire-Schleife.
            with patch("live_service.threading.Thread"):
                bench = Bench(None)
            bench.stations = dict(STATIONS)
            bench.expires = clock.now + 1
            bench.program(SOURCE, bench.state()["ticket"], True)
            yield bench, clock

    def record(self, bench, clock, bits, *, cycle_ms=None, run_start=128.0, **overrides):
        clock.advance(1 / 16)
        args = dict(elapsed=(clock.now - 1 / 32) - run_start, cycle_ms=cycle_ms, bits=bits,
                    submitted=(clock.now - 1 / 64) - run_start, acknowledged=clock.now - run_start,
                    acknowledged_at=clock.now, run=bench.program_run)
        args.update(overrides)
        with patch("live_service.time.monotonic", wraps=clock.monotonic) as now:
            bench.record(**args)
            now.assert_not_called()

    def test_read_uses_program_status_clock_and_stale_ack_has_no_probe(self):
        with self.bench() as (bench, clock):
            self.record(bench, clock, (True, True, False, False))
            ack = clock.now
            clock.advance(1 / 8)
            with patch("live_service.time.monotonic", wraps=clock.monotonic) as now:
                state = bench.state()
                now.assert_called_once_with()
            self.assertEqual(state["program_status"]["age_ms"], 125)
            self.assert_probe(state, 1, 156.25, False, False, True, False)
            clock.now = ack + .350
            stale = bench.state()
            self.assertEqual(stale["program_status"]["phase"], "stale")
            self.assertIsNone(stale["feedback_status"])

    def test_incomplete_or_implausible_record_never_reuses_previous_probe(self):
        for invalid in ({"elapsed": -1.0}, {"elapsed": float("nan")}, {"elapsed": False},
                        {"submitted": 0.0}, {"acknowledged": 0.0},
                        {"acknowledged_at": 150.0}, {"acknowledged_at": None},
                        {"acknowledged_at": 128.03125},
                        {"bits": (True, True, False, True)}):
            with self.subTest(invalid=invalid), self.bench() as (bench, clock):
                bits = (True, True, False, False)
                self.record(bench, clock, bits)
                self.assert_probe(bench.state(), 1, 31.25, False, False, True, False)
                params = {"bits": bits, "cycle_ms": 62.5, **invalid}
                self.record(bench, clock, **params)
                state = bench.state()
                self.assertIsNone(state["feedback_status"])
                self.assertFalse(state["locked"], state)
                self.assertFalse(bench.cancel.is_set())

    def test_contiguous_records_with_different_run_starts_have_no_probe(self):
        for drift in (-1 / 1024, 1 / 1024):
            with self.subTest(drift=drift), self.bench() as (bench, clock):
                self.record(bench, clock, (True, True, False, False))
                self.assert_probe(bench.state(), 1, 31.25, False, False, True, False)
                # Nur die relative Zeitbasis verschieben: beide Zeitreihen bleiben monoton,
                # und Abtastung, Einreichung und Quittung behalten ihre Abstände.
                self.record(bench, clock, (True, True, True, False), cycle_ms=62.5,
                            run_start=128.0 + drift)
                state = bench.state()
                self.assertEqual(state["program_status"]["phase"], "running")
                self.assertEqual(state["program_status"]["cycles"], 2)
                self.assertIsNone(state["feedback_status"])

    def test_run_start_allows_float_rounding_from_wire_subtractions(self):
        begin = .1
        with self.bench(start=begin) as (bench, clock):
            clock.advance(.25 - clock.now)
            self.record(bench, clock, (True, True, False, False), run_start=begin)
            self.assert_probe(bench.state(), 1, 31.25, False, False, True, False)
            first_origin = clock.now - (clock.now - begin)
            self.record(bench, clock, (True, True, True, False), cycle_ms=62.5, run_start=begin)
            second_origin = clock.now - (clock.now - begin)
            self.assertNotEqual(first_origin, second_origin)  # Testvektor hat echten Rundungsrest.
            self.assert_probe(bench.state(), 2, 31.25, True, True, True, False)

    def test_first_record_requires_clear_feedback_and_no_waiting(self):
        for bits in ((False, False, True, False), (True, False, False, True)):
            with self.subTest(bits=bits), self.bench() as (bench, clock):
                self.record(bench, clock, bits)
                state = bench.state()
                self.assertEqual(state["program_status"]["cycles"], 1)
                self.assertIsNone(state["feedback_status"])
        with self.bench() as (bench, clock):
            self.record(bench, clock, (False, False, False, False))
            self.assert_probe(bench.state(), 1, 31.25, False, False, False, False)

    def test_later_waiting_requires_both_expected_and_command_off(self):
        for expected, command in ((True, False), (False, True), (False, False)):
            with self.subTest(expected=expected, command=command), self.bench() as (bench, clock):
                self.record(bench, clock, (True, True, False, False))
                self.assert_probe(bench.state(), 1, 31.25, False, False, True, False)
                self.record(bench, clock, (expected, expected, True, False), cycle_ms=62.5)
                self.assert_probe(bench.state(), 2, 31.25, True, True, expected, False)
                # Nach dem AUS-Befehl ist Warten bei noch geschlossenem Kontakt plausibel.
                self.record(bench, clock, (True, command, True, True), cycle_ms=62.5)
                state = bench.state()
                if expected or command:
                    self.assertIsNone(state["feedback_status"])
                else:
                    self.assert_probe(state, 3, 31.25, False, True, False, True)

    def test_invalid_prior_command_is_not_reconstructed_but_contiguous_records_recover(self):
        with self.bench() as (bench, clock):
            self.record(bench, clock, (True, True, False, False))
            self.record(bench, clock, (False, 0, False, False), cycle_ms=62.5)
            self.assertIsNone(bench.state()["feedback_status"])
            self.record(bench, clock, (False, False, False, False), cycle_ms=62.5)
            self.assertIsNone(bench.state()["feedback_status"])
            self.record(bench, clock, (True, True, False, False), cycle_ms=62.5)
            self.assert_probe(bench.state(), 4, 31.25, False, False, True, False)

    def test_time_floor_survives_invalid_record_without_preserving_expected(self):
        for fault, ack_offset in (("rollback", 3 / 64), ("early_sample", 5 / 64)):
            with self.subTest(fault=fault), self.bench() as (bench, clock):
                run_start = clock.now
                self.record(bench, clock, (True, True, False, False))
                self.assert_probe(bench.state(), 1, 31.25, False, False, True, False)
                # Deliberate diagnostic gap without a new edge: recording an
                # edge in the existing history would call round(NaN).
                self.record(bench, clock, (True, True, False, False), cycle_ms=62.5,
                            elapsed=float("nan"))
                self.assertIsNone(bench.state()["feedback_status"])

                # The last valid ack was at 4/64. Keep the same run origin, but
                # move either the whole record or just its sample before that ack.
                self.record(bench, clock, (True, True, True, False), cycle_ms=62.5,
                            elapsed=ack_offset - 2 / 64, submitted=ack_offset - 1 / 64,
                            acknowledged=ack_offset, acknowledged_at=run_start + ack_offset)
                self.assertIsNone(bench.state()["feedback_status"])

                self.record(bench, clock, (False, False, True, False), cycle_ms=62.5)
                recovery = bench.state()
                self.assertEqual(recovery["program_status"]["phase"], "running")
                self.assertEqual(recovery["program_status"]["cycles"], 4)
                self.assertIsNone(recovery["feedback_status"])
                self.assertFalse(recovery["locked"], recovery)
                self.assertFalse(bench.cancel.is_set())
                self.record(bench, clock, (True, True, False, False), cycle_ms=62.5)
                self.assert_probe(bench.state(), 5, 31.25, False, False, True, False)

    def test_lockout_and_run_identity_mismatch_hide_even_a_fresh_probe(self):
        with self.bench() as (bench, clock):
            self.record(bench, clock, (True, True, False, False))
            probe = self.assert_probe(bench.state(), 1, 31.25, False, False, True, False)
            with patch.object(bench, "lockout", True):
                self.assertIsNone(bench.state()["feedback_status"])
            with patch.object(bench, "scan_error", "Testfehler"):
                self.assertIsNone(bench.state()["feedback_status"])
            foreign_id = "0" * 32 if probe["run_id"] != "0" * 32 else "1" * 32
            with patch.dict(bench.program_run.identity, id=foreign_id):
                self.assertIsNone(bench.state()["feedback_status"])

    def test_unmatched_and_unsafe_cycle_counts_do_not_publish_feedback(self):
        with self.bench() as (bench, clock):
            bits = (True, True, False, False)
            self.record(bench, clock, bits)
            self.assert_probe(bench.state(), 1, 31.25, False, False, True, False)
            run = bench.program_run
            run.cycles = 2
            self.assertIsNone(bench.state()["feedback_status"])
            run.cycles = 2**53 - 1
            self.record(bench, clock, bits, cycle_ms=62.5)
            state = bench.state()
            self.assertEqual(state["program_status"]["cycles"], 2**53)
            self.assertIsNone(state["feedback_status"])
            self.assertFalse(state["locked"], state)


if __name__ == "__main__":
    unittest.main()
