import contextlib
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import dp_runner as dp
from runtime import Runtime, ScanError


ADDRESSES = (5, 6)
PROJECT = {"version": 1, "addresses": list(ADDRESSES),
           "program": "S5.Q15 := S6.I15; S6.Q0 := S5.I0;"}
VAR_PROGRAM = "VAR M : BOOL := TRUE; END_VAR S5.Q0 := M;"


class FakeBus:
    """Ein Data_Exchange je Poll; 10 ms vergehen auf der Testuhr."""

    def __init__(self, addresses=ADDRESSES):
        self.addresses = addresses
        self.now = 0.0
        self.calls = []
        self.null_start = None
        self.missing = lambda address: False
        self.error = None

    def clock(self):
        return self.now

    def pause(self, _):
        self.now += 0.01

    def reply_at(self, *replies):
        pending = iter(replies)

        def reply():
            item = next(pending, None)
            if item is None:
                self.error = None
                return None
            self.now, address, word = item
            return address, word.to_bytes(2, "little")

        self.error = reply

    def poll(self, outputs, *, before_live_send=None):
        address = self.addresses[len(self.calls) % len(self.addresses)]
        if outputs[address]:
            before_live_send()
        self.calls.append((self.now, outputs.copy()))
        if self.error is not None and self.null_start is None:
            return self.error()
        if not self.missing(address):
            word = (1 if address == 5 else 0x8000) if self.now < 0.2 else 0
            return address, word.to_bytes(2, "little")
        return None

    def discard_pending(self):
        self.null_start = len(self.calls)


class WriteBoundaryBus(dp.DPBus):
    """Echter DPBus.poll/Schreibpfad mit kleinem Master-Stub, ohne pyprofibus."""

    def __init__(self):
        self.sent = []
        self.staged = None
        self.queued = None
        self.before_write = lambda: None
        self.reply = b"\x01\x00"
        slave = SimpleNamespace(slaveAddr=5, setMasterOutData=self.stage,
                                getMasterInData=lambda: self.reply)
        state = SimpleNamespace(STATE_INIT=0, STATE_DX=1, getState=lambda: 1)
        super().__init__(SimpleNamespace(clearTxQueueAddr=lambda address: None),
                         SimpleNamespace(addSlave=lambda slave: None, run=self.exchange,
                                         _DpMaster__slaveStates={5: state}), {5: slave})
        self.register_next()

    def stage(self, data):
        self.staged = data

    def write(self, data):
        self.sent.append((self.closing, data))
        return len(data)

    def exchange(self):
        data = self.staged if self.queued is None else self.queued
        self.queued = None
        if data != dp.ZERO:
            self.before_write()
        self._write_frame(self.write, data, dx_address=5, dx_payload=data)
        if self.closing:
            self.zero_sample = (5, self.reply)
        return self.slaves[5]


class RunnerTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "project.json"
        self.path.write_text(json.dumps(PROJECT), encoding="utf-8")
        self.bus = FakeBus()
        self.status = []

    def drive(self, enable=False, *, duration=1, scan_hook=None, setup_runtime=None, **kwargs):
        addresses, self.runtime = dp.load_project(self.path)
        if setup_runtime is not None:
            setup_runtime(self.runtime)
        scope = contextlib.nullcontext()
        if scan_hook is not None:
            scan = self.runtime.scan
            scope = patch.object(self.runtime, "scan",
                                 lambda words, *, now_ns: scan_hook(scan, words, now_ns))
        with scope:
            return dp.run(self.bus, self.runtime, addresses, duration, enable_outputs=enable,
                          clock=self.bus.clock, pause=self.bus.pause,
                          publish=kwargs.pop("publish", self.status.append), **kwargs)

    def assert_null_phase(self, addresses=ADDRESSES):
        calls = self.bus.calls[self.bus.null_start:]
        self.assertGreaterEqual(calls[-1][0] - calls[0][0], 0.58)
        self.assertTrue(all(out == dict.fromkeys(addresses, 0) for _, out in calls))
        self.assertEqual(self.runtime.state()["mode"], "STOP")

    def test_default_only_zeros_but_reads_real_samples(self):
        self.assertEqual(self.drive()[0], 0)
        self.assertTrue(all(not any(out.values()) for _, out in self.bus.calls))
        self.assertTrue(any(s["stations"][1]["inputs"] == 0x8000 and
                            s["stations"][1]["online"] for s in self.status))
        self.assertFalse(any(s["active"] for s in self.status))
        self.assert_null_phase()

    def test_return_must_match_exactly_one_held_scan_in_both_run_modes(self):
        for shadow in (False, True):
            for fault in ("return", "skip", "double", "time", "source", "iw", "qw", "extra",
                          "missing", "bool", "negative", "overflow", "type", "words", "stamp"):
                with self.subTest(shadow=shadow, fault=fault):
                    bus = FakeBus((5,))
                    core = Runtime((5,))
                    trace = dp.ShadowTrace() if shadow else None
                    original = core.scan
                    status = []

                    def scan(words, *, now_ns):
                        if fault == "skip":
                            return {5: 1}
                        if fault == "double":
                            original(words, now_ns=now_ns)
                        if fault == "source":
                            words[5] = 0
                        result = original(words, now_ns=now_ns + int(fault == "time"))
                        if fault == "iw":
                            core._inputs[5] = 0
                        if fault == "qw":
                            core._outputs[5] = 7
                        if fault == "words":
                            core.confirms_words = lambda **kw: 1
                        if fault == "stamp":
                            core.confirms_run_at = lambda ns: 1
                        return {"return": {5: 7}, "extra": {5: 1, 6: 0}, "missing": {}, "bool": {5: True},
                                "negative": {5: -1}, "overflow": {5: 65536}, "type": [(5, 1)]}.get(fault, result)

                    core.scan = scan
                    code, msg = dp.run(bus, core, (5,), 1, enable_outputs=not shadow, shadow=trace,
                                       clock=bus.clock, pause=bus.pause, publish=status.append)
                    self.assertEqual((code, bus.null_start, core.mode), (1, 1, "STOP"), msg)
                    self.assertRegex(msg, "RUN-Scan|Sollabbild")
                    self.assertEqual(len(bus.calls[bus.null_start:]), 60)
                    self.assertTrue(all(q == {5: 0} for _, q in bus.calls))
                    self.assertFalse(any(row["active"] for row in status))
                    if trace:
                        self.assertEqual((trace.count, len(trace.samples)), (0, 0))

    def test_skipped_second_scan_with_identical_words_and_time(self):
        for shadow in (False, True):
            bus, core = FakeBus((5,)), Runtime((5,))
            trace = dp.ShadowTrace() if shadow else None
            original = core.scan
            first = []

            def scan(words, *, now_ns):
                if not first:
                    first.append(original(words, now_ns=now_ns))
                return first[0]

            def pause(step):
                if bus.null_start is not None or len(bus.calls) > 1:
                    bus.pause(step)

            core.scan = scan
            code, msg = dp.run(bus, core, (5,), 1, enable_outputs=not shadow, shadow=trace,
                               clock=bus.clock, pause=pause)
            self.assertEqual((code, core._scan_seq, bus.null_start), (1, 1, 2), msg)
            self.assertIn("RUN-Scan", msg)
            self.assertTrue(all(q == {5: 0} for _, q in bus.calls[2:]))
            if trace:
                self.assertEqual(trace.count, 1)

    def test_active_command_and_held_words_are_independent_of_scan_argument_and_result(self):
        handed = []

        def capture(scan, words, ns):
            result = scan(words, now_ns=ns)
            handed.append((words, result))
            return result

        def pause(step):
            if handed:
                words, result = handed[-1]
                words.clear()
                result[5] = 7
            advance(step)

        advance, self.bus.pause = self.bus.pause, pause
        code, msg = self.drive(True, scan_hook=capture)
        self.assertEqual(code, 0, msg)
        self.assertEqual(self.bus.calls[2][1], {5: 32768, 6: 1})
        self.assertTrue(all(q[5] != 7 for _, q in self.bus.calls))
        self.assert_null_phase()

    def test_changed_held_image_at_poll_and_immediately_before_write(self):
        for stage in ("pause", "write", "clock", "deadline"):
            with self.subTest(stage=stage):
                bus, core, timer = WriteBoundaryBus(), Runtime((5,)), FakeBus()
                attempts = []

                def intervene():
                    attempts.append(timer.now)
                    if stage == "write":
                        core._outputs[5] = 0

                def clock():
                    if stage == "clock" and attempts and not bus.closing:
                        core._outputs[5] = 0
                    return timer.clock()

                def pause(step):
                    timer.pause(step)
                    if stage in ("pause", "deadline") and not bus.closing:
                        core._outputs[5] = 0
                        if stage == "deadline":
                            timer.now = 0.1

                bus.before_write = intervene
                code, msg = dp.run(bus, core, (5,), 0.1, enable_outputs=True, clock=clock, pause=pause)
                self.assertEqual((code, core.mode), (1, "STOP"), msg)
                self.assertIn("RUN-Scan", msg)
                self.assertEqual(len(attempts), int(stage in ("write", "clock")))
                self.assertTrue(all(data == dp.ZERO for _, data in bus.sent))
                self.assertGreaterEqual(sum(closing for closing, _ in bus.sent), 59)

    def test_intervention_during_second_write_check_and_last_abort_query(self):
        for fault in ("duration", "freshness", "request", "stop", "iw", "qw", "extra", "type",
                      "abort-delay", "abort-expiry", "signal-in-clock"):
            with self.subTest(fault=fault):
                bus, core, timer = WriteBoundaryBus(), Runtime((5,)), FakeBus()
                proof = dp._StopProof(core, (5,))
                check = core.confirms_run_at
                writing, stamps, requests = [], [], []
                bus.before_write = lambda: writing.append(True)

                def verify(stamp):
                    result = check(stamp)
                    if writing and not bus.closing:
                        stamps.append(stamp)
                        if len(stamps) == 2:
                            if fault == "duration":
                                timer.now = 0.1
                            elif fault == "freshness":
                                timer.now = dp.INPUT_TIMEOUT
                            elif fault == "stop":
                                core.set_mode("STOP")
                            elif fault == "iw":
                                core._inputs[5] = 0
                            elif fault == "qw":
                                core._outputs[5] = 7
                            elif fault == "extra":
                                core.scan({5: 1}, now_ns=stamp)
                            elif fault == "type":
                                core._outputs[5] = True
                    return result

                def stopping():
                    if len(stamps) == 2 and not bus.closing:
                        requests.append(True)
                        if len(requests) == 2:
                            if fault == "abort-delay":
                                timer.now = 0.1
                            elif fault == "abort-expiry":
                                timer.now = dp.INPUT_TIMEOUT
                        return fault == "request"
                    return False

                def clock():
                    if len(requests) == 2 and not bus.closing and fault == "signal-in-clock":
                        proof.cancelled = True
                    return timer.clock()

                core.confirms_run_at = verify
                code, msg = dp.run(bus, core, (5,), 0.1, enable_outputs=True, stop_requested=stopping,
                                   clock=clock, pause=timer.pause, _proof=proof)
                self.assertEqual(stamps, [0, 0])
                self.assertEqual(code, int(fault not in ("duration", "abort-delay")), msg)
                self.assertEqual(core.mode, "STOP")
                self.assertTrue(all(data == dp.ZERO for _, data in bus.sent))
                self.assertGreaterEqual(sum(closing for closing, _ in bus.sent), 59)
                if fault == "signal-in-clock":
                    self.assertTrue(proof.cancelled)
                    self.assertIn("Abbruchsignal", msg)

    def test_last_shadow_round_still_bound_at_shutdown_and_after_stop(self):
        for fault in ("extra", "iw", "qw", "time", "purge"):
            with self.subTest(fault=fault):
                bus, core, trace = FakeBus((5,)), Runtime((5,)), dp.ShadowTrace()
                deadline = []
                purge = bus.discard_pending

                def clock():
                    if bus.now >= 0.1 and core.mode == "RUN":
                        deadline.append(True)
                        if len(deadline) == 2:
                            if fault == "extra":
                                core.scan({5: 1}, now_ns=200_000_000)
                            elif fault == "iw":
                                core._inputs[5] = 0
                            elif fault == "qw":
                                core._outputs[5] = 7
                            elif fault == "time":
                                core._last_scan_ns = 0
                    return bus.clock()

                def discard():
                    purge()
                    if fault == "purge":
                        core.scan({5: 1}, now_ns=200_000_000)

                bus.discard_pending = discard
                code, msg = dp.run(bus, core, (5,), 0.1, shadow=trace, clock=clock, pause=bus.pause)
                self.assertEqual((code, core.mode, len(deadline)), (1, "STOP", 2), msg)
                self.assertIn("Kern-STOP" if fault == "purge" else "RUN-Scan", msg)
                self.assertTrue(all(q == {5: 0} for _, q in bus.calls))
                self.assertGreaterEqual(len(bus.calls[bus.null_start:]), 59)
                self.assertEqual(core._scan_seq, trace.count + int(fault == "extra"))

    def test_waits_for_both_then_updates_little_endian_inputs(self):
        self.bus.missing = lambda address: address == 6 and self.bus.now < 0.10
        self.assertEqual(self.drive(True)[0], 0)
        before_stop = self.bus.calls[:self.bus.null_start]
        self.assertTrue(all(not any(out.values()) for t, out in before_stop if t <= 0.10))
        self.assertIn({5: 0x8000, 6: 1}, [out for _, out in before_stop])
        self.assertTrue(all(not any(out.values()) for t, out in before_stop if t > 0.25))
        self.assertTrue(any(s["active"] for s in self.status))
        self.assertFalse(self.status[-1]["active"])
        self.assertTrue(all(not s["online"] for s in self.status[-1]["stations"]))
        self.assert_null_phase()

    def test_scan_waits_for_a_complete_new_round_and_uses_latest_repeats(self):
        self.bus.reply_at((0.01, 5, 0), (0.03, 5, 1), (0.05, 6, 0x8000),
                          (0.07, 6, 0x8000), (0.09, 6, 0), (0.11, 5, 0))
        scans = []

        def record(scan, words, ns):
            scans.append((len(self.bus.calls), words.copy(), ns))
            return scan(words, now_ns=ns)

        code, message = self.drive(True, scan_hook=record)
        self.assertEqual(code, 0, message)
        self.assertEqual(scans[:2], [(3, {5: 1, 6: 0x8000}, 50_000_000),
                                     (6, {5: 0, 6: 0}, 110_000_000)])
        self.assertTrue(all(set(words) == set(ADDRESSES) for _, words, _ in scans))
        self.assertEqual([out for _, out in self.bus.calls[:7]],
                         [{5: 0, 6: 0}] * 3 + [{5: 0x8000, 6: 1}] * 3 + [{5: 0, 6: 0}])
        self.assert_null_phase()

    def test_zero_only_scans_each_new_round_in_stop_without_status_publisher(self):
        self.bus.reply_at((0.01, 5, 0), (0.03, 5, 1), (0.05, 6, 0x8000),
                          (0.07, 6, 0x8000), (0.09, 6, 0), (0.11, 5, 0))
        scans = []

        def record(scan, words, ns):
            scans.append((len(self.bus.calls), self.runtime.mode, words.copy(), ns))
            result = scan(words, now_ns=ns)
            self.assertEqual(result, dict.fromkeys(ADDRESSES, 0))
            return result

        code, message = self.drive(scan_hook=record, publish=None,
                                   setup_runtime=lambda runtime: runtime.set_mode("RUN"))
        self.assertEqual(code, 0, message)
        self.assertEqual(scans[:2], [(3, "STOP", {5: 1, 6: 0x8000}, 50_000_000),
                                     (6, "STOP", {5: 0, 6: 0}, 110_000_000)])
        self.assertGreater(len(scans), 2)
        self.assertTrue(all(mode == "STOP" and set(words) == set(ADDRESSES)
                            for _, mode, words, _ in scans))
        self.assertTrue(all(not any(out.values()) for _, out in self.bus.calls))
        self.assertEqual(self.status, [])
        self.assert_null_phase()

    def test_startup_does_not_use_a_sample_at_its_freshness_limit(self):
        first = 0.4
        limit = first + dp.INPUT_TIMEOUT
        self.bus.reply_at((first, 5, 1), (limit, 6, 0x8000), (limit + 0.01, 5, 0))
        scans = []

        def record(scan, words, ns):
            scans.append((len(self.bus.calls), words.copy()))
            return scan(words, now_ns=ns)

        code, message = self.drive(True, scan_hook=record)
        self.assertEqual(code, 0, message)
        self.assertEqual(scans[0], (3, {5: 0, 6: 0x8000}))
        self.assertTrue(all(not any(out.values()) for _, out in self.bus.calls[:3]))
        self.assert_null_phase()

    def test_reply_at_or_after_sync_deadline_is_not_scanned(self):
        for last in (0.5, 0.51):
            with self.subTest(last=last), patch.object(dp, "SYNC_SECONDS", 0.5):
                self.bus = FakeBus()
                self.bus.reply_at((0.4, 5, 1), (last, 6, 0x8000))

                def no_scan(*_):
                    self.fail("Scan trotz abgelaufener Synchronisation")

                code, message = self.drive(True, scan_hook=no_scan)
                self.assertEqual(code, 1)
                self.assertIn("Synchronisations-Timeout", message)
                self.assertEqual(self.bus.null_start, 2)
                self.assertTrue(all(not any(out.values()) for _, out in self.bus.calls))
                self.assert_null_phase()

    def test_unknown_and_non_int_station_addresses_abort(self):
        addresses = (1, 6)
        self.path.write_text(json.dumps({**PROJECT, "addresses": list(addresses), "program": ""}),
                             encoding="utf-8")
        for address in (99, True, 1.0, "1", []):
            with self.subTest(address=address):
                self.bus = FakeBus(addresses)
                self.bus.reply_at((0.01, address, 1), (0.02, 6, 0))
                code, message = self.drive(True)
                self.assertEqual(code, 1)
                self.assertIn("ungültige Eingangsdaten", message)
                self.assertEqual(self.bus.null_start, 1)
                self.assert_null_phase(addresses)

    def test_bool_is_not_a_valid_null_confirmation_for_station_one(self):
        addresses = (1, 6)
        self.path.write_text(json.dumps({**PROJECT, "addresses": list(addresses), "program": ""}),
                             encoding="utf-8")
        self.bus = FakeBus(addresses)
        poll = self.bus.poll

        def bool_reply(outputs, **kwargs):
            address, data = poll(outputs, **kwargs)
            if self.bus.null_start is not None and address == 1:
                return True, data
            return address, data

        with patch.object(self.bus, "poll", side_effect=bool_reply):
            code, message = self.drive()
        self.assertEqual(code, 1)
        self.assertIn("ungültige Antwort in der Nullphase", message)
        self.assertIn("Nulltransfer nicht bestätigt: Station(en) 1", message)
        self.assert_null_phase(addresses)

    def test_scan_finishing_at_or_after_run_deadline_sends_no_more_live_frames(self):
        for finish in (0.25, 0.26):
            with self.subTest(finish=finish):
                self.bus = FakeBus()
                scanned_at = []

                def late_scan(scan, words, ns):
                    scanned_at.append(len(self.bus.calls))
                    result = scan(words, now_ns=ns)
                    if len(scanned_at) == 2:
                        self.bus.now = finish
                    return result

                code, message = self.drive(True, duration=0.25, scan_hook=late_scan)
                self.assertEqual(code, 0, message)
                self.assertEqual(scanned_at, [2, 4])
                self.assertEqual(self.bus.null_start, 4)
                self.assertEqual(self.bus.calls[3][1], {5: 0x8000, 6: 1})
                self.assert_null_phase()

    def test_first_scan_that_outlives_input_freshness_never_arms(self):
        def late_scan(scan, words, ns):
            result = scan(words, now_ns=ns)
            self.bus.now = dp.INPUT_TIMEOUT
            return result

        code, message = self.drive(True, scan_hook=late_scan)
        self.assertEqual(code, 1)
        self.assertIn("Station 5: keine frischen Eingangsdaten", message)
        self.assertEqual(self.bus.null_start, 2)
        self.assertTrue(all(not any(out.values()) for _, out in self.bus.calls))
        self.assert_null_phase()

    def test_scan_exception_after_active_output_goes_straight_to_null(self):
        def fail_second(scan, words, ns):
            if len(self.bus.calls) >= 4:
                raise ScanError("Scanfehler im Test")
            return scan(words, now_ns=ns)

        code, message = self.drive(True, scan_hook=fail_second)
        self.assertEqual(code, 1)
        self.assertIn("Scanfehler im Test", message)
        self.assertEqual(self.bus.null_start, 4)
        self.assertEqual(self.bus.calls[3][1], {5: 0x8000, 6: 1})
        self.assertFalse(self.status[-1]["active"])
        self.assert_null_phase()

    def test_stop_after_scan_or_status_blocks_next_poll(self):
        for stop_in in ("scan", "status"):
            with self.subTest(stop_in=stop_in):
                self.bus = FakeBus()
                stopped_at = []

                def stop():
                    stopped_at.append(len(self.bus.calls))
                    self.runtime.set_mode("STOP")

                def scan_hook(scan, words, ns):
                    result = scan(words, now_ns=ns)
                    if stop_in == "scan" and len(self.bus.calls) == 4:
                        stop()
                    return result

                def publish(status):
                    if stop_in == "status" and status["active"]:
                        stop()

                code, message = self.drive(True, scan_hook=scan_hook, publish=publish)
                self.assertEqual(code, 1)
                self.assertIn("STOP", message)
                self.assertEqual(stopped_at, [self.bus.null_start])
                self.assertEqual(self.bus.calls[self.bus.null_start - 1][1], {5: 0x8000, 6: 1})
                self.assert_null_phase()

    def test_explicit_stop_before_first_complete_round_is_not_overridden(self):
        for when in ("before-run", "during-first-round", "stop-then-run"):
            with self.subTest(when=when):
                self.bus = FakeBus()
                scans = []
                mode_changes = []

                def setup(runtime):
                    set_mode = runtime.set_mode

                    def record_mode(mode, **kwargs):
                        mode_changes.append(mode)
                        set_mode(mode, **kwargs)

                    runtime.set_mode = record_mode
                    if when == "before-run":
                        runtime.set_mode("STOP")
                    else:
                        poll = self.bus.poll

                        def stop_on_second_poll(outputs, **kwargs):
                            if self.bus.null_start is None and len(self.bus.calls) == 1:
                                runtime.set_mode("STOP")
                                if when == "stop-then-run":
                                    runtime.set_mode("RUN")
                            return poll(outputs, **kwargs)

                        self.bus.poll = stop_on_second_poll

                code, message = self.drive(True, setup_runtime=setup,
                                           scan_hook=lambda *args: scans.append(args))
                self.assertEqual(code, 1, message)
                self.assertIn("STOP", message)
                self.assertEqual(scans, [])
                self.assertEqual(mode_changes, ["STOP", "RUN", "STOP"] if when == "stop-then-run"
                                 else ["STOP", "STOP"])
                self.assertEqual(self.bus.null_start, 0 if when == "before-run" else 2)
                self.assertTrue(all(not any(out.values()) for _, out in self.bus.calls))
                self.assert_null_phase()

    def test_direct_run_rejects_var_and_still_confirms_null_phase(self):
        for enable in (False, True):
            with self.subTest(enable=enable):
                self.bus = FakeBus()
                self.status.clear()
                self.runtime = Runtime(ADDRESSES)
                self.runtime.set_program(VAR_PROGRAM)
                self.runtime.set_mode("RUN")
                with patch.object(self.runtime, "scan") as scan:
                    code, message = dp.run(self.bus, self.runtime, ADDRESSES, 1,
                                           enable_outputs=enable, clock=self.bus.clock,
                                           pause=self.bus.pause, publish=self.status.append)
                self.assertEqual(code, 1)
                self.assertIn("VAR-Deklarationen", message)
                self.assertNotIn("Nulltransfer nicht bestätigt", message)
                scan.assert_not_called()
                self.assertEqual(self.bus.null_start, 0)
                self.assertEqual([status["active"] for status in self.status], [False])
                self.assert_null_phase()

    def test_write_boundary_requires_current_poll_authorization(self):
        bus = WriteBoundaryBus()
        with self.assertRaisesRegex(dp.RunnerError, "Live-Telegramm gesperrt"):
            bus.poll({5: 1})
        bus.poll({5: 1}, before_live_send=lambda: None)
        with self.assertRaisesRegex(dp.RunnerError, "Live-Telegramm gesperrt"):
            bus.poll({5: 1})
        bus.discard_pending()
        with self.assertRaisesRegex(dp.RunnerError, "Live-Telegramm gesperrt"):
            bus.poll({5: 1}, before_live_send=lambda: None)
        self.assertEqual(bus.poll({5: 0}), (5, bus.reply))
        self.assertEqual(bus.sent, [(False, b"\x01\x00"), (True, dp.ZERO)])
        self.assertEqual(bus.ambiguous_dx, set())

    def test_queued_nonzero_payload_must_match_current_station_word(self):
        for word, current in ((0, dp.ZERO), (0x0200, b"\x00\x02")):
            with self.subTest(word=word):
                bus = WriteBoundaryBus()
                guard = lambda: None
                old_payload = b"\x01\x80"
                bus.poll({5: 0x8001}, before_live_send=guard)
                bus.queued = old_payload
                with self.assertRaisesRegex(dp.RunnerError, "Station 5: .*aktuellen Sollwort"):
                    bus.poll({5: word}, before_live_send=guard)
                self.assertEqual(bus.sent, [(False, old_payload)])
                self.assertEqual(bus.ambiguous_dx, set())
                bus.poll({5: word}, before_live_send=guard)
                self.assertEqual(bus.sent, [(False, old_payload), (False, current)])

    def test_interlocks_at_write_boundary_inside_poll(self):
        for event, expected_code, expected_message in (
                ("stop", 1, "STOP"), ("signal", 1, "Abbruchsignal"),
                ("deadline", 0, "Laufzeit beendet"), ("stale", 1, "keine frischen Eingangsdaten")):
            with self.subTest(event=event):
                bus = WriteBoundaryBus()
                runtime = Runtime((5,))  # Das Standardprogramm spiegelt I0 nach Q0.
                timer = FakeBus()
                attempts = []
                signaled = False

                def intervene():
                    nonlocal signaled
                    attempts.append(timer.now)
                    if event == "stop":
                        runtime.set_mode("STOP")
                        runtime.set_mode("RUN")  # Auch ein übergangener STOP bleibt sichtbar.
                    elif event == "signal":
                        signaled = True
                    elif event == "deadline":
                        timer.now = 0.25
                    elif event == "stale":
                        timer.now = dp.INPUT_TIMEOUT  # Erste und letzte Antwort war bei t=0.

                bus.before_write = intervene
                with patch.object(runtime, "state", side_effect=AssertionError("Zustandskopie im Takt")):
                    code, message = dp.run(bus, runtime, (5,), 0.25 if event == "deadline" else 1,
                                           enable_outputs=True, clock=timer.clock, pause=timer.pause,
                                           stop_requested=lambda: signaled)
                self.assertEqual(code, expected_code, message)
                self.assertIn(expected_message, message)
                self.assertNotIn("Nulltransfer nicht bestätigt", message)
                self.assertEqual(attempts, [0.01])
                self.assertEqual([data for closing, data in bus.sent if not closing], [dp.ZERO])
                self.assertGreaterEqual(sum(closing for closing, _ in bus.sent), 59)
                self.assertTrue(all(data == dp.ZERO for _, data in bus.sent))
                self.assertEqual(bus.ambiguous_dx, set())
                self.assertEqual(runtime.mode, "STOP")

    def test_startup_timeout_never_arms(self):
        self.bus.missing = lambda address: address == 6
        code, message = self.drive(True)
        self.assertEqual(code, 1)
        self.assertIn("Synchronisations-Timeout", message)
        self.assertFalse(any(any(o.values()) for _, o in self.bus.calls))
        self.assert_null_phase()

    def test_missing_null_confirmation_is_a_failure(self):
        self.bus.missing = lambda address: address == 6 and self.bus.null_start is not None
        code, message = self.drive(True)
        self.assertEqual(code, 1)
        self.assertIn("Nulltransfer nicht bestätigt: Station(en) 6", message)
        self.assert_null_phase()

    def test_lost_slave_aborts_even_if_it_returns_during_null_phase(self):
        self.bus.missing = lambda address: address == 6 and 0.15 <= self.bus.now < 0.55
        code, message = self.drive(True)
        self.assertEqual(code, 1)
        self.assertIn("Station 6", message)
        self.assertTrue(any(all(o.values()) for _, o in self.bus.calls))
        self.assertLess(self.bus.calls[self.bus.null_start][0], 0.46)
        self.assert_null_phase()

    def test_bad_reply_and_transport_error_go_to_null_phase(self):
        def disconnected():
            raise OSError("USB getrennt")

        for error, expected in ((lambda: (5, b"\x00"), "ungültige Eingangsdaten"),
                                (disconnected, "USB getrennt")):
            with self.subTest(expected=expected):
                self.bus = FakeBus()
                self.bus.error = error
                code, message = self.drive(True)
                self.assertEqual(code, 1)
                self.assertIn(expected, message)
                self.assert_null_phase()

    def test_interrupt_and_status_failure_go_to_null_phase(self):
        code, message = self.drive(True, stop_requested=lambda: self.bus.now >= 0.12)
        self.assertEqual(code, 1)
        self.assertIn("Abbruchsignal", message)
        self.assert_null_phase()

        self.bus = FakeBus()

        def broken_publish(status):
            if status["active"]:
                raise OSError("Datei nicht beschreibbar")

        code, message = self.drive(True, publish=broken_publish)
        self.assertEqual(code, 1)
        self.assertIn("Datei nicht beschreibbar", message)
        self.assert_null_phase()

    def test_project_validation(self):
        for change in ({"version": True}, {"version": 1.0}, {"version": 2},
                       {"addresses": []}, {"addresses": [5, 5]},
                       {"addresses": [5, True]}, {"addresses": [5, 2]},
                       {"addresses": [5, 126]}, {"addresses": [5, -1]},
                       {"addresses": [5, [6]]}, {"addresses": ["5", 6]},
                       {"program": None}, {"program": "S5.Q16 := TRUE;"},
                       {"program": "S5.Q0 := S7.I0;"}, {"unexpected": 0}):
            with self.subTest(change=change):
                self.path.write_text(json.dumps({**PROJECT, **change}), encoding="utf-8")
                with self.assertRaises(ValueError):
                    dp.load_project(self.path)
        for raw in (b'{"version":1,"version":1}', b"not-json", b"\xff", b" " * 65537):
            self.path.write_bytes(raw)
            with self.assertRaises(ValueError):
                dp.load_project(self.path)

    def test_runtime_with_address_parameter_gets_explicit_tuple(self):
        project = {**PROJECT, "addresses": [9, 8], "program": "(* VAR *) S9.Q0 := S8.I0;"}
        self.path.write_text(json.dumps(project), encoding="utf-8")
        addresses, runtime = dp.load_project(self.path)
        self.assertEqual(addresses, (9, 8))
        self.assertEqual([s["address"] for s in runtime.state()["stations"]], [9, 8])
        self.assertEqual(runtime.state()["program"], project["program"])

    def test_cli_validation_does_not_open_port(self):
        port = self.path.with_name("fake-serial-port")
        with (patch.object(dp, "_pinned_port", side_effect=AssertionError("Portauflösung")),
              patch.object(dp, "open_bus") as open_bus,
              contextlib.redirect_stderr(io.StringIO())):
            for args in (["--duration", "nan"], ["--duration", "inf"], ["--duration", "0"],
                         ["--duration", "61"], ["--enable-out"], ["--enable-outputs"],
                         ["--status-file", str(self.path)]):
                with self.subTest(args=args), self.assertRaises(SystemExit) as exc:
                    dp.main([str(self.path), "--port", str(port), *args])
                self.assertEqual(exc.exception.code, 2)
            open_bus.assert_not_called()

    def test_cli_rejects_var_before_opening_port(self):
        project = {**PROJECT, "addresses": [5], "program": VAR_PROGRAM}
        self.path.write_text(json.dumps(project), encoding="utf-8")
        port = self.path.with_name("fake-serial-port")
        with (patch.object(dp, "_pinned_port", side_effect=AssertionError("Portauflösung")),
              patch.object(dp, "open_bus") as open_bus):
            for args in ([], ["--enable-outputs"]):
                with self.subTest(args=args), contextlib.redirect_stderr(io.StringIO()) as stderr:
                    with self.assertRaises(SystemExit) as exc:
                        dp.main([str(self.path), "--port", str(port), *args])
                    self.assertEqual(exc.exception.code, 2)
                    self.assertIn("VAR-Deklarationen", stderr.getvalue())
            open_bus.assert_not_called()

    def test_atomic_status_replaces_snapshot_and_cleans_failed_temp_file(self):
        path = self.path.with_name("status.json")
        dp.atomic_status(path, {"active": False})
        dp.atomic_status(path, {"active": True})
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"active": True})
        with patch.object(dp.os, "replace", side_effect=OSError("nicht möglich")):
            with self.assertRaises(OSError):
                dp.atomic_status(path, {"active": False})
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"active": True})
        self.assertEqual(set(path.parent.iterdir()), {path, self.path})

    def test_last_zero_poll_must_finish_strictly_before_deadline(self):
        for delta in (-0.000001, 0, 0.000001):
            with self.subTest(delta=delta):
                self.bus = FakeBus()
                poll = self.bus.poll

                def delayed(*args, **kwargs):
                    result = poll(*args, **kwargs)
                    start = self.bus.null_start
                    if start is not None and len(self.bus.calls) == start + 60:
                        self.bus.now = self.bus.calls[start][0] + dp.ZERO_SECONDS + delta
                    return result

                self.bus.poll = delayed
                code, message = self.drive(True)
                self.assertEqual(code, int(delta >= 0), message)
                self.assertEqual("Zeitgrenze der Nullphase erreicht" in message, delta >= 0)
                self.assert_null_phase()

    def test_pyprofibus_master_with_in_memory_phy(self):
        from time import monotonic, sleep

        try:
            from pyprofibus import phy_serial
            from pyprofibus.dp import (DpTelegram, DpTelegram_DataExchange_Req,
                                      DpTelegram_SlaveDiag_Con)
            from pyprofibus.fdl import FdlTelegram
            from pyprofibus.phy_dummy import CpPhyDummySlave
        except ImportError:
            self.skipTest("pyprofibus/pySerial für den optionalen DPM1-Test nicht installiert")

        class InMemorySerial(CpPhyDummySlave):
            def __init__(self, _port):
                super().__init__()
                self._CpPhySerial__serial = SimpleNamespace(write_timeout=None)
                self.sent = []
                self.closed = False

            def sendData(self, telegramData, srd):
                frame = FdlTelegram.fromRawData(bytearray(telegramData))
                packet = DpTelegram.fromFdlTelegram(frame, thisIsMaster=False)
                # FDL status has no SAPs either, but is not a DP output frame.
                if (frame.fc & FdlTelegram.FC_REQFUNC_MASK) in (
                        FdlTelegram.FC_SRD_LO, FdlTelegram.FC_SRD_HI) and isinstance(packet, DpTelegram_DataExchange_Req):
                    self.sent.append((packet.da, bytes(packet.du)))
                super().sendData(telegramData, srd)

            def pollData(self, timeout=0.0):
                raw = super().pollData(timeout)
                if raw and raw[0] in (FdlTelegram.SD2, FdlTelegram.SD3):
                    frame = FdlTelegram.fromRawData(raw)
                    packet = DpTelegram.fromFdlTelegram(frame, thisIsMaster=True)
                    if isinstance(packet, DpTelegram_SlaveDiag_Con):
                        packet.identNumber = dp.IDENT
                        return packet.toFdlTelegram().getRawData()
                return raw

            def close(self):
                self.closed = True
                super().close()

        addresses, runtime = dp.load_project(self.path)
        with patch.object(phy_serial, "CpPhySerial", InMemorySerial):
            with dp.open_bus("in-memory", addresses) as bus:
                for slave in bus.slaves.values():
                    prm = slave.setPrmTelegram
                    self.assertEqual(prm.identNumber, 0x0017)
                    self.assertEqual(prm.wdFact1 * prm.wdFact2 * 10, 1000)
                    self.assertTrue(prm.stationStatus & prm.STA_WD)
                    self.assertEqual(prm.minTSDR, 30)
                # Der DPM1 taktet weiter mit realer Zeit. Nur die Runner-Uhr
                # der Nullphase in ganzen Pausenschritten voranstellen, damit
                # der letzte Poll nicht zufällig über die Grenze läuft.
                zero_start = None
                steps = 0

                def clock():
                    nonlocal zero_start
                    if not bus.closing:
                        return monotonic()
                    if zero_start is None:
                        zero_start = monotonic()
                    return zero_start + steps / 1000

                def pause(delay):
                    nonlocal steps
                    sleep(delay)
                    if bus.closing:
                        self.assertEqual(delay, 0.001)
                        steps += 1

                code, message = dp.run(bus, runtime, addresses, 1, enable_outputs=True,
                                       clock=clock, pause=pause)
                self.assertEqual(steps, 600, message)
            self.assertTrue(bus.phy.closed)

        self.assertEqual(code, 0, message)
        sent = bus.phy.sent
        first_live = next(i for i, (_, data) in enumerate(sent) if data != dp.ZERO)
        self.assertEqual({a for a, _ in sent[:first_live]}, set(addresses))
        self.assertEqual(set(sent[-2:]), {(5, dp.ZERO), (6, dp.ZERO)})


if __name__ == "__main__":
    unittest.main()
