"""Einzelbildprüfung ohne Bus, Uhr oder Dateiübertragung."""

from dataclasses import replace
import json
import unittest
from unittest.mock import patch

import profile_replay as replay
from runtime import Runtime, ScanError
from sentinel.languages.st_blocks import BlockState
from sentinel.monitoring import ton_replay
from sentinel.monitoring.timer_cycle import TimerCycle
from sentinel.native.rust_scan import LIBRARY, RustScan
from tests.monitoring.test_ton_replay import (
    EXAMPLES, RAW, TIMER_FILES, SOURCE, history, pair,
)


STATIONS = [{"address": 5, "ident": 23}, {"address": 6, "ident": 23}, {"address": 7, "ident": 21}]


def files(kind):
    name = TIMER_FILES[kind]
    return (EXAMPLES / f"{name}.json").read_bytes(), (EXAMPLES / f"{name}.kanaele.json").read_bytes()


def adapter(kind="TP", rounds=2, backend=None, **options):
    plan = dict(master=0, stations=STATIONS)
    plan.update(options)
    return TimerCycle(*files(kind), kind=kind, rounds=rounds, rust_backend=backend, **plan)


def image(high=True):
    return {5: bytes(2), 6: bytes(2), 7: (int(high) << 31).to_bytes(4, "little")}


class Timers(unittest.TestCase):
    def rejected(self, job):
        core = job._run.core
        self.assertEqual(core.mode, "STOP")
        self.assertTrue(core.confirms_words())
        self.assertIsNone(core._last_scan_ns)
        self.assertEqual(core._locals, {"T1": BlockState()})
        with self.assertRaises(ValueError):
            job.result()
        with self.assertRaises(ValueError):
            with job:
                self.fail("Wiederanlauf")

    def sequence(self, kind, data, backend):
        source, mapping = files(kind)
        doc, plan = ton_replay._bound_mapping(source, mapping, kind)
        checked = replay.checked_inputs(RAW, data)
        self.assertEqual(checked.plan, plan)
        core = ton_replay._load(source, kind)
        circuit = ton_replay._circuit(core, doc, plan, kind)
        expected = ton_replay._run(core, circuit, checked, None)
        job = adapter(kind, len(expected), backend)
        core = job._run.core
        self.assertEqual(core.mode, "STOP")
        self.assertIs(core.native_scan_bound, backend is not None)
        buffer = {}
        with job:
            for n, (stamp, inputs) in enumerate(zip(checked.starts, checked.images), 1):
                buffer.update(inputs)
                self.assertIsNone(job.feed(buffer, number=n, now_ns=stamp))
                buffer.clear()
                self.assertEqual(core._scan_seq, n)
                if n < len(expected):
                    self.assertTrue(core.confirms_run_at(stamp))
                else:
                    self.assertEqual(core.mode, "STOP")
                    self.assertTrue(core.confirms_words(inputs={5: expected[-1][1]}, scans=n))
                with self.assertRaises(ValueError):
                    job.result()
        self.assertEqual(job.result(), expected)
        self.assertEqual(core.stop_generation, 1)
        with self.assertRaises(ValueError):
            with job:
                self.fail("Zweiter Start")
        return job.result()

    def cases(self, backend):
        data = (EXAMPLES / "schrittkette.verlauf-v2.txt").read_bytes()
        for kind, q, et in (("TON", "0000000", [0]*7), ("TOF", "1110011", [0, 0, 49, 60, 60, 0, 0]),
                            ("TP", "1100011", [0, 40, 0, 0, 0, 0, 50])):
            result = self.sequence(kind, data, backend)
            self.assertEqual([x[2] for x in result], et)
            self.assertEqual([x[3] for x in result], list(map(int, q)))
            self.assertEqual([x[4] for x in result], [int(bit) << 15 for bit in q])
            self.sequence(kind, history([i * 39_000_000 for i in range(256)], [1, 0, 1, 1]*64), backend)

    def test_examples_and_long_sequence(self):
        self.cases(None)

    def test_input_and_target_are_not_fixed_to_examples(self):
        source, mapping = pair(SOURCE)
        links = json.loads(mapping)["links"]
        links[0].update(address=6, bit=9)
        links[1].update(address=5, bit=2)
        source, mapping = pair(source, links=links)
        with TimerCycle(source, mapping, master=0, stations=STATIONS, kind="TON", rounds=3) as job:
            for n, t in enumerate((0, 59_999_999, 60_000_000), 1):
                job.feed({**image(False), 6: b"\0\2"}, number=n, now_ns=t)
        self.assertEqual(job.result(), ((0, 1, 0, 0, 0), (59_999_999, 1, 59, 0, 0),
                                        (60_000_000, 1, 60, 1, 4)))

    def test_plan_project_type_and_count_before_binding(self):
        with patch.object(Runtime, "enable_rust_scan", side_effect=AssertionError):
            for options in (dict(master=True), dict(master=1), dict(stations=STATIONS[::-1]),
                            dict(stations=STATIONS[:-1]), dict(stations=STATIONS + [STATIONS[0]]),
                            dict(stations=STATIONS[:2] + [dict(address=7, ident=23)])):
                with self.assertRaises(ValueError):
                    adapter(backend=object(), **options)
            for n in (False, 1.0, 0, 257):
                with self.assertRaises(ValueError):
                    adapter(rounds=n, backend=object())
            source, mapping = files("TOF")
            for kind, raw in (("TOF", source+b" "), ("TP", source), ("CTU", source), ("tof", source)):
                with self.assertRaises(ValueError):
                    TimerCycle(raw, mapping, master=0, stations=STATIONS, kind=kind, rounds=1, rust_backend=object())
        with patch.object(Runtime, "enable_rust_scan", return_value=False), self.assertRaises(ScanError):
            adapter(backend=object())

    def test_duration_interval_u64_and_equal_times(self):
        for stamps in ((0,), (2**64 - 1,)*2, (0, 299_999_999),
                       (*range(0, 10_000_000_000, 250_000_000), 9_999_999_999)):
            with adapter(rounds=len(stamps)) as job:
                for n, stamp in enumerate(stamps, 1):
                    job.feed(image(), number=n, now_ns=stamp)
            self.assertEqual([row[0] for row in job.result()], list(stamps))
        for stamps in ((-1,), (2**64,), (False,), (0.0,), (1, 0), (0, 300_000_000),
                       range(0, 10_000_000_001, 250_000_000)):
            with self.assertRaises(ValueError), adapter(rounds=len(stamps)) as job:
                for n, stamp in enumerate(stamps, 1):
                    job.feed(image(), number=n, now_ns=stamp)
            self.assertEqual(job._run.core._scan_seq, len(stamps)-1)
            self.rejected(job)

    def test_exact_preset_at_u64_limit_and_zero_duration(self):
        for backend in (None, RustScan(force=True)) if LIBRARY.is_file() else (None,):
            for kind, q in (("TON", "001"), ("TOF", "111"), ("TP", "110")):
                with adapter(kind, 3, backend) as job:
                    for n, delta in enumerate((60_000_000, 1, 0), 1):
                        job.feed(image(), number=n, now_ns=2**64 - 1 - delta)
                self.assertEqual([row[3] for row in job.result()], list(map(int, q)))
                source, mapping = pair(files(kind)[0].replace(b"60ms", b"0ms"))
                with TimerCycle(source, mapping, kind=kind, master=0, stations=STATIONS,
                                rounds=3, rust_backend=backend) as job:
                    for n, level in enumerate((1, 0, 1), 1):
                        job.feed(image(level), number=n, now_ns=0)
                self.assertEqual([row[2] for row in job.result()], [0, 0, 0])
                self.assertEqual([row[3] for row in job.result()], [0, 0, 0] if kind == "TP" else [1, 0, 1])

    def test_stop_or_interrupt_during_scan_handoff(self):
        for fault in ("stop", "interrupt"):
            error = ScanError if fault == "stop" else KeyboardInterrupt
            with self.assertRaises(error), adapter() as job:
                core = job._run.core
                scan = core.scan
                job.feed(image(), number=1, now_ns=0)

                def cancel(inputs, *, now_ns):
                    output = scan(inputs, now_ns=now_ns)
                    self.assertEqual(output, {5: 1})
                    if fault == "interrupt":
                        raise KeyboardInterrupt
                    job.stop()
                    return output

                core.scan = cancel
                job.feed(image(False), number=2, now_ns=1)
            self.rejected(job)

    def test_bad_image_or_number_discards_even_when_caught(self):
        for number, data in ((1, image()), (3, image()), (2.0, image()), (2, {}),
                             (2, {**image(), 7: bytes(2)}), (2, {**image(), 6: bytearray(2)}),
                             (2, {5.0: bytes(2), 6: bytes(2), 7: bytes(4)}), (2, {**image(), 1: bytes(2)})):
            with adapter() as job:
                job.feed(image(), number=1, now_ns=1)
                with self.assertRaises(ValueError):
                    job.feed(data, number=number, now_ns=2)
                self.assertEqual(job._run.core._scan_seq, 1)
            self.rejected(job)

    def test_producer_error_extra_missing_or_explicit_stop(self):
        for fault in ("early", "last", "missing", "extra", "interrupt", "producer"):
            with self.subTest(fault=fault):
                job = adapter()
                def produce():
                    with job:
                        job.feed(image(), number=1, now_ns=0)
                        if fault == "early":
                            return job.stop()
                        if fault == "missing":
                            return
                        job.feed(image(), number=2, now_ns=5)
                        if fault == "last":
                            job.stop()
                        if fault == "extra":
                            job.feed(image(), number=3, now_ns=6)
                        if fault == "interrupt":
                            raise KeyboardInterrupt
                        if fault == "producer":
                            raise OSError("Abbruch")
                if fault in ("early", "last"):
                    produce()
                else:
                    error = {"interrupt": KeyboardInterrupt, "producer": OSError}.get(fault, ScanError)
                    self.assertRaises(error, produce)
                self.rejected(job)

    def test_previous_frame_checked_before_next_scan(self):
        for fault in ("edge", "start", "time", "et", "q", "iw", "qw", "count", "stop"):
            with self.subTest(fault=fault), self.assertRaises(ScanError), adapter() as job:
                job.feed(image(), number=1, now_ns=1)
                core = job._run.core
                if fault in ("edge", "start", "et", "q"):
                    changes = dict(edge=dict(_input_high=False), start=dict(_start_ns=0),
                                   et=dict(et=1), q=dict(q=False))
                    core._locals["T1"] = replace(core._locals["T1"], **changes[fault])
                elif fault == "time":
                    core._last_scan_ns = 0
                elif fault == "iw":
                    core._inputs[5] = 0
                elif fault == "qw":
                    core._outputs[5] = 0
                elif fault == "stop":
                    core.set_mode("STOP")
                    core.set_mode("RUN")
                elif fault == "count":
                    core.scan({5: 1}, now_ns=1)
                job.feed(image(False), number=2, now_ns=100_000_000)
            self.assertEqual(core._scan_seq, 2 if fault == "count" else 1)
            self.rejected(job)

    def test_interrupt_reset_cancel_before_run_and_late_stop(self):
        for fault in ("abort", "last", "before", "late"):
            error = {"before": ValueError, "late": ScanError}.get(fault, KeyboardInterrupt)
            with self.subTest(fault=fault), self.assertRaises(error), adapter() as job:
                run = job._run
                if fault == "before":
                    mode = run.core.set_mode

                    def cancel(command, **kwargs):
                        if command == "RUN":
                            job.stop()
                        mode(command, **kwargs)

                    run.core.set_mode = cancel
                job.feed(image(), number=1, now_ns=0)
                if fault == "late":
                    job.feed(image(), number=2, now_ns=1)
                    confirm = run.confirm_stop

                    def interrupt(count):
                        confirm(count)
                        job.stop()

                    run.confirm_stop = interrupt
                else:
                    with patch.object(run, "stop", side_effect=KeyboardInterrupt):
                        if fault == "abort":
                            job.stop()
                        else:
                            job.feed(image(), number=2, now_ns=1)
            self.rejected(job)

    def test_discard_on_missed_or_corrupt_stop(self):
        for fault in ("once", "always", "iw", "qw", "tick", "clock", "timer"):
            with self.subTest(fault=fault), self.assertRaises(ScanError), adapter() as job:
                job.feed(image(), number=1, now_ns=0)
                core = job._run.core
                mode = core.set_mode
                if fault in ("once", "always"):
                    def lost(command):
                        if fault == "once":
                            core.set_mode = mode
                    core.set_mode = lost
                job.feed(image(), number=2, now_ns=1)
                if fault == "iw":
                    core._inputs[5] = 0
                elif fault == "qw":
                    core._outputs[5] = 1
                elif fault == "tick":
                    core.scan({5: 1}, now_ns=2)
                elif fault == "clock":
                    core._last_scan_ns = 1
                elif fault == "timer":
                    core._locals = {"T1": BlockState(et=1)}
            if fault in ("once", "always"):
                self.assertEqual(job._run.stop_attempts, 2)
            if fault == "always":
                self.assertEqual(core.mode, "RUN")
                mode("STOP")  # Nur Testaufräumung, dauerhaft unterdrückter Reset.
            self.rejected(job)

    @unittest.skipUnless(LIBRARY.is_file(), "Rust-Bibliothek lokal bauen")
    def test_native_examples_binding_and_last_state(self):
        backend = RustScan(force=True)
        self.cases(backend)
        for fault in ("lost", "raw", "stale"):
            with self.subTest(fault=fault), self.assertRaises(ScanError), adapter("TON", 2, backend) as job:
                core = job._run.core
                job.feed(image(False), number=1, now_ns=0)
                if fault == "lost":
                    core._native_scan = None
                if fault == "raw":
                    state = core._locals
                    state.data = state.data[:8] + b"\1" + state.data[9:]
                if fault == "stale":
                    mode = core.set_mode

                    def leave_native(command):
                        state = core._locals
                        mode(command)
                        if core.stop_generation == 1:
                            state.data = state.data[:8] + b"\1" + state.data[9:]
                            core._locals = state

                    core.set_mode = leave_native
                job.feed(image(False), number=2, now_ns=1)
            self.assertEqual(core._scan_seq, 2 if fault == "stale" else 1)
            self.rejected(job)

    @unittest.skipUnless(LIBRARY.is_file(), "Rust-Bibliothek lokal bauen")
    def test_native_failure_no_retry(self):
        backend = RustScan(force=True)
        execute = backend._execute_blocks

        def reject(*args):
            return 1 if args[-1] == 1 else execute(*args)

        with patch.object(backend, "_execute_blocks", side_effect=reject) as calls:
            with self.assertRaises(ScanError), adapter(backend=backend) as job:
                job.feed(image(), number=1, now_ns=0)
                job.feed(image(), number=2, now_ns=1)
        self.assertEqual(calls.call_count, 2)
        self.rejected(job)


class MemoryBus(unittest.TestCase):
    def drive(self, kind=None, backend=None, fault=None):
        # Ausschließlich im Test die bestätigten Antworten weiterreichen.
        from tests.profibus.test_dp_shadow import ShadowTests, cli
        case = ShadowTests()
        case.setUp()
        try:
            if kind is None:
                case.drive(4)
                return case.bus.dx_frames
            source, mapping = files(kind)
            doc = json.loads(mapping)
            for entry in doc["stations"] + doc["links"]:
                entry["address"] -= 4
            if kind == "TON":
                doc["links"][0].update(address=1, bit=15)  # vier hohe Werte
            _, mapped = pair(source, stations=doc["stations"], links=doc["links"])
            job = TimerCycle(source, mapped, master=0, stations=doc["stations"],
                             kind=kind, rounds=4, rust_backend=backend)

            def hook(scan):
                record = case.link._record_scan

                def forward(trace, number, stamp, replies):
                    record(trace, number, stamp, replies)
                    self.assertFalse(case.bus.closed)
                    self.assertIsNone(job.feed(replies.copy(), number=number, now_ns=stamp))
                    with self.assertRaises(ValueError):
                        job.result()
                    if fault == "loss":
                        case.bus.lost = True
                    elif fault == "stop":
                        case.bus.cancel = True
                    elif fault == "timeout":
                        case.bus.now += .300

                case.link._record_scan = forward

            if fault:
                with self.assertRaises(cli._Stop if fault == "stop" else cli.WireError), job:
                    case.drive(4, hook=hook)
                with self.assertRaises(ValueError):
                    job.result()
            else:
                with job:
                    case.drive(4, hook=hook)
                    self.assertTrue(case.bus.closed)
                    with self.assertRaises(ValueError):
                        job.result()
                rows = job.result()
                self.assertEqual([row[0]-rows[0][0] for row in rows], [0, 45_000_000, 90_000_000, 135_000_000])
                bits = {"TON": "0011", "TOF": "1110", "TP": "1100"}[kind]
                self.assertEqual([row[4] for row in rows], [int(bit) << 15 for bit in bits])
            self.assertTrue(case.bus.closed)
            self.assertEqual(job._run.core.mode, "STOP")
            self.assertTrue(job._run.core.confirms_words(scans=1 if fault else 4))
            return case.bus.dx_frames
        finally:
            case.doCleanups()

    def test_only_original_zero_requests(self):
        frames = self.drive()
        self.assertEqual(len(frames), 24)
        for backend in (None, RustScan(force=True)) if LIBRARY.is_file() else (None,):
            for kind in TIMER_FILES:
                self.assertEqual(self.drive(kind, backend), frames)
            for fault, count in (("loss", 11), ("stop", 15), ("timeout", 15)):
                self.assertEqual(len(self.drive("TP", backend, fault)), count)
