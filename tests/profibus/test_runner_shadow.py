"""Prüflauf: echte Scanergebnisse betrachten, aber immer nur Nullwörter übergeben."""

from contextlib import nullcontext, redirect_stdout, redirect_stderr
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import dp_runner as dp
from tests.profibus.test_dp_runner import FakeBus, PROJECT, WriteBoundaryBus


class ShadowTests(unittest.TestCase):
    def setUp(self):
        self.addresses, self.runtime = dp.decode_project(json.dumps(PROJECT).encode())
        self.bus = FakeBus()
        self.trace = dp.ShadowTrace()
        self.status = []

    def drive(self, **kw):
        result = dp.run(self.bus, self.runtime, self.addresses, 1, shadow=self.trace,
                        clock=self.bus.clock, pause=self.bus.pause, publish=self.status.append, **kw)
        self.assertEqual(self.runtime.mode, "STOP")
        self.assertIsNotNone(self.bus.null_start)
        self.assertTrue(self.bus.calls[self.bus.null_start:])
        self.assertTrue(all(words == {5: 0, 6: 0} for _, words in self.bus.calls))
        self.assertTrue(self.status)
        for report in self.status:
            self.assertIs(report["active"], False)
            self.assertTrue(all(row["outputs"] == 0 for row in report["stations"]))
        self.assertTrue(all(row["outputs"] == 0 for row in self.runtime.state()["stations"]))
        return result

    def test_rounds_distinguish_calculation_and_command(self):
        # Nach dem Antwortskript keine Standardantworten bis zur Nullphase.
        self.bus.missing = lambda address: self.bus.null_start is None
        self.bus.reply_at((0, 5, 0), (0.01, 5, 1), (0.02, 6, 32768),
                          (0.03, 5, 0), (0.06, 6, 32768),
                          (0.08, 6, 0), (0.12, 5, 0), (0.13, 5, 1))
        code, message = self.drive()
        self.assertEqual(code, 1)
        self.assertIn("keine frischen Eingangsdaten", message)
        self.assertEqual(list(self.trace.samples), [
            (20_000_000, ((5, 1, 32768), (6, 32768, 1))),
            (60_000_000, ((5, 0, 32768), (6, 32768, 0))),
            (120_000_000, ((5, 0, 0), (6, 0, 0)))])
        self.assertEqual(self.trace.intervals(), (40_000_000, 50_000_000, 60_000_000))
        self.assertEqual(self.status[-1]["scan_timing"],
                         dict(scans=3, min_ns=40_000_000, max_ns=60_000_000, span_ns=100_000_000))
        self.assertIn("Prüfbetrieb", self.status[1]["message"])

    def test_success_and_zero_only_despite_calculated_true(self):
        code, message = self.drive()
        self.assertEqual(code, 0, message)
        self.assertGreater(self.trace.count, 10)
        self.assertEqual(self.trace.samples[0][1], ((5, 1, 32768), (6, 32768, 1)))
        self.assertEqual(self.trace.samples[-1][1], ((5, 0, 0), (6, 0, 0)))
        self.assertNotIn("freigegeben", " ".join(row["message"] for row in self.status))

    def test_clashing_mode_never_starts_even_through_python_api(self):
        with patch.object(self.runtime, "scan", wraps=self.runtime.scan) as scan:
            code, message = self.drive(enable_outputs=True)
        self.assertEqual(code, 1)
        self.assertIn("Prüfbetrieb", message)
        scan.assert_not_called()
        self.assertEqual(self.trace.count, 0)

    def test_interruption_after_scan_but_before_record(self):
        for action in ("stop", "signal", "age", "scan"):
            with self.subTest(action=action):
                self.setUp()
                signal = []
                scan = self.runtime.scan

                def interrupt(*args, **kwargs):
                    result = scan(*args, **kwargs)
                    if action == "stop":
                        self.runtime.set_mode("STOP")
                        self.runtime.set_mode("RUN")
                    elif action == "signal":
                        signal.append(True)
                    elif action == "age":
                        self.bus.now += dp.INPUT_TIMEOUT
                    else:
                        raise ValueError("Testabbruch")
                    return result

                with patch.object(self.runtime, "scan", interrupt):
                    code, _ = self.drive(stop_requested=lambda: bool(signal))
                self.assertEqual(code, 1)
                self.assertEqual(self.trace.count, 0)

    def test_failure_after_round_and_missing_zero_confirmation(self):
        self.bus.missing = lambda address: self.bus.null_start is not None
        code, message = self.drive(stop_requested=lambda: self.trace.count == 1)
        self.assertEqual(code, 1)
        self.assertIn("Nulltransfer nicht bestätigt", message)
        self.assertEqual(self.trace.count, 1)
        self.assertIsNone(self.trace.intervals())

    def test_queued_nonzero_write_is_refused_even_when_runtime_is_running(self):
        def pending(outputs, *, before_live_send=None):
            if self.trace.count and self.bus.null_start is None:
                self.assertEqual(self.runtime.mode, "RUN")
                before_live_send()
                self.fail("Schreibschutz fehlte")
            return original(outputs, before_live_send=before_live_send)

        original = self.bus.poll
        with patch.object(self.bus, "poll", pending):
            code, message = self.drive()
        self.assertEqual(code, 1)
        self.assertIn("Keine Sollausgänge freigegeben", message)

    def test_history_bounded_but_intervals_cover_complete_run(self):
        self.assertIsNone(self.trace.intervals())
        words = {5: 0}
        for n in range(300):
            words[5] = n
            self.trace.record(0 if n == 0 else n + 299, words, {5: 0})
        words[5] = 900
        self.assertEqual(len(self.trace.samples), 256)
        self.assertEqual(self.trace.count, 300)
        self.assertEqual(self.trace.samples[-1][1], ((5, 299, 0),))
        self.assertEqual(self.trace.intervals(), (1, 2, 300))
        self.assertIn("44 verworfen", self.trace.report())

    def test_write_boundary_blocks_old_nonzero_payload_during_shadow_run(self):
        project = dict(version=1, addresses=[5], program="S5.Q0 := S5.I0;")
        addresses, runtime = dp.decode_project(json.dumps(project).encode())
        bus = WriteBoundaryBus()
        original = bus.exchange

        def late_payload():
            if self.trace.count and not bus.closing:
                bus.queued = b"\x01\x00"
            else:
                bus.queued = None
            return original()

        bus.master.run = late_payload
        code, message = dp.run(bus, runtime, addresses, 1, shadow=self.trace,
                               clock=self.bus.clock, pause=self.bus.pause)
        self.assertEqual(code, 1)
        self.assertIn("Keine Sollausgänge freigegeben", message)
        self.assertEqual(self.trace.samples[0][1], ((5, 1, 1),))
        self.assertEqual(bus.sent[0], (False, dp.ZERO))
        self.assertTrue(bus.sent[1:])
        self.assertTrue(all(closing and data == dp.ZERO for closing, data in bus.sent[1:]))
        self.assertNotIn("Nulltransfer nicht bestätigt", message)

    def test_three_stations_in_plan_order_not_reply_order(self):
        project = dict(version=1, addresses=[9, 5, 6], program="S9.Q4 := S6.I15 AND S5.I0;")
        addresses, runtime = dp.decode_project(json.dumps(project).encode())
        bus = FakeBus((5, 6, 9))
        code, message = dp.run(bus, runtime, addresses, 1, shadow=self.trace,
                               clock=bus.clock, pause=bus.pause)
        self.assertEqual(code, 0, message)
        self.assertEqual(self.trace.samples[0][1], ((9, 32768, 16), (5, 1, 0), (6, 32768, 0)))
        self.assertTrue(all(words == {5: 0, 6: 0, 9: 0} for _, words in bus.calls))

    def test_trace_cannot_continue_between_sessions(self):
        self.assertEqual(self.drive()[0], 0)
        count = self.trace.count
        self.bus = FakeBus()
        self.addresses, self.runtime = dp.decode_project(json.dumps(PROJECT).encode())
        self.assertEqual(self.drive()[0], 1)
        self.assertEqual(self.trace.count, count)
        self.assertEqual(self.status[-1]["scan_timing"]["scans"], 0)
        self.assertEqual(self.bus.null_start, 0)

    def test_cli_conflict_before_open_and_explicit_shadow(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "project.json"
            path.write_text(json.dumps(PROJECT), encoding="utf-8")
            port = Path(tmp) / "fake"
            args = [str(path), "--port", str(port), "--shadow"]
            out = io.StringIO()
            calls = []
            real_run = dp.run

            def drive(*args, **kwargs):
                code = real_run(*args, clock=self.bus.clock, pause=self.bus.pause, **kwargs)
                calls.append(out.getvalue())
                return code

            def open_checked(port, addresses, *, stop_requested):
                self.assertFalse(stop_requested())
                return nullcontext(self.bus)

            with (patch.object(dp, "_pinned_port", nullcontext),
                  patch.object(dp, "_LOCK_ROOT", Path(tmp)),
                  patch.object(dp, "open_bus", side_effect=open_checked) as opening,
                  patch.object(dp, "run", drive), patch.object(dp.signal, "signal"),
                  redirect_stdout(out), redirect_stderr(io.StringIO())):
                with self.assertRaises(SystemExit):
                    dp.main([*args, "--enable-outputs"])
                opening.assert_not_called()
                self.assertEqual(dp.main(args), 0)
                opening.assert_called_once()
                self.assertEqual(opening.call_args.args, (str(port), (5, 6)))
                # Derselbe Öffnungswächter darf keinen zweiten Start erlauben.
                with self.assertRaisesRegex(dp.RunnerError, "vor Laufbeginn"):
                    opening.call_args.kwargs["stop_requested"]()
            self.assertTrue(all(not any(words.values()) for _, words in self.bus.calls))
            self.assertEqual(calls, [""])
            self.assertIn("S5 IW=1 berechnet=32768", out.getvalue())
            self.assertIn("Min/Mittel/Max", out.getvalue())
            self.assertIn("Bus-Sollwort immer 0", out.getvalue())
