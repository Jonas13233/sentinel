"""Einzelbilder am privaten SFC-Kern und am reinen Speichertransport."""

import json
import unittest
from unittest.mock import patch

from runtime import Runtime, ScanError
from sentinel.native.rust_scan import LIBRARY, RustScan
from sentinel.projects.project_store import canonical_json
from sfc_profile import SfcCycle, probe
from tests.projects.test_sfc_profile import CHANNELS, SEQUENCE, SOURCE, cycle, image, large


def adapter(rounds=2, backend=None, *, source=SOURCE, mapping=CHANNELS, **plan):
    doc = json.loads(mapping)
    plan.setdefault("master", doc["master"])
    plan.setdefault("stations", doc["stations"])
    return SfcCycle(source, mapping, **plan, rounds=rounds, rust_backend=backend)


class Cycles(unittest.TestCase):
    def setUp(self):
        for name in ("dp_profile.ProfileScan", "dp_runner.open_bus", "dp_shadow._run",
                     "sentinel.profibus.live_wire._DiagnosticLink.__enter__", "sfc_profile._export_new"):
            guard = patch(name, side_effect=AssertionError(name))
            guard.start()
            self.addCleanup(guard.stop)

    def rejected(self, job):
        self.assertEqual(job._job.core.mode, "STOP")
        self.assertTrue(job._job.core.confirms_words())
        with self.assertRaises(ValueError):
            job.result()
        with self.assertRaises(ScanError):
            job.feed(image(), number=1, now_ns=0)
        with self.assertRaises(ValueError):
            with job:
                self.fail("Wiederanlauf")

    def sequence(self, source, mapping, images, backend):
        expected = probe(source, mapping, images)
        job = adapter(len(images), backend, source=source, mapping=mapping)
        core = job._job.core
        self.assertEqual(core.sfc_table_bound, backend is not None)
        with self.assertRaises(ValueError):
            job.result()
        with job:
            self.assertEqual(core.mode, "STOP")
            buffer = {}
            for n, data in enumerate(images, 1):
                buffer.update(data)
                stamp = (n - 1) * 39_000_000
                self.assertIsNone(job.feed(buffer, number=n, now_ns=stamp))
                buffer.clear()
                self.assertEqual(core._scan_seq, n)
                if n < len(images):
                    self.assertTrue(core.confirms_run_at(stamp))
                    self.assertEqual(core.sfc_position(), (expected[n-1].following, expected[n-1].executed))
                else:
                    self.assertEqual(core.mode, "STOP")
                    self.assertTrue(core.confirms_words(scans=n))
                with self.assertRaises(ValueError):
                    job.result()
        self.assertEqual(job.result(), expected)
        self.assertEqual(core.stop_generation, 1)
        with self.assertRaises(ValueError):
            with job:
                self.fail("Zweiter Start")
        return job.result()

    def test_wait_both_branches_and_reset(self):
        rows = self.sequence(SOURCE, CHANNELS, SEQUENCE, None)
        self.assertEqual([(r.executed, r.following) for r in rows],
                         [(1, 2), (2, 2), (2, 4), (4, 1), (1, 3), (3, 4), (4, 4)])
        self.assertEqual([r.stations[1][2] for r in rows], [0, 32768, 32768, 0, 0, 1, 0])
        self.assertTrue(all(r.stations[2][2] is None for r in rows))
        self.sequence(*large(), [cycle(i % 2) for i in range(256)], None)

    @unittest.skipUnless(LIBRARY.is_file(), "Rust-Bibliothek lokal bauen")
    def test_native_table_is_required_throughout(self):
        backend = RustScan()
        self.sequence(SOURCE, CHANNELS, SEQUENCE, backend)
        self.sequence(*large(), [cycle(i % 2) for i in range(256)], backend)
        with self.assertRaisesRegex(ScanError, "Tabellenbindung"), adapter(2, backend) as job:
            job.feed(image(1), number=1, now_ns=0)
            job._job.core._native_scan = None
            job.feed(image(), number=2, now_ns=0)
        self.rejected(job)

    def test_plan_and_count_before_native_binding(self):
        stations = json.loads(CHANNELS)["stations"]
        with patch.object(Runtime, "enable_rust_scan", side_effect=AssertionError):
            for rounds in (0, 257, True, 2.0):
                with self.assertRaises(ValueError):
                    adapter(rounds, object())
            for config in (dict(master=True), dict(master=1), dict(stations=stations[::-1]),
                           dict(stations=stations[:-1]), dict(stations=[*stations[:2], dict(address=7, ident=23)]),
                           dict(source=SOURCE + b" ")):
                with self.assertRaises(ValueError):
                    adapter(backend=object(), **config)

    def test_limits_and_equal_starts(self):
        for stamps in ((0,), (2**64 - 1,) * 2, (0, 299_999_999),
                       (*range(0, 10_000_000_000, 250_000_000), 9_999_999_999)):
            with adapter(len(stamps)) as job:
                for n, stamp in enumerate(stamps, 1):
                    job.feed(image(), number=n, now_ns=stamp)
            self.assertEqual(len(job.result()), len(stamps))
        for stamps in ((-1,), (2**64,), (False,), (0.0,), (1, 0), (0, 300_000_000),
                       range(0, 10_000_000_001, 250_000_000)):
            with self.assertRaises(ValueError), adapter(len(stamps)) as job:
                for n, stamp in enumerate(stamps, 1):
                    job.feed(image(), number=n, now_ns=stamp)
            self.assertEqual(job._job.core._scan_seq, len(stamps) - 1)
            self.rejected(job)

    def test_bad_round_or_bytes_are_terminal_even_if_caught(self):
        for n, data in ((1, image()), (3, image()), (2.0, image()), (2, {}),
                        (2, {**image(), 7: bytes(2)}), (2, {**image(), 6: bytearray(2)})):
            with adapter() as job:
                job.feed(image(1), number=1, now_ns=0)
                with self.assertRaises(ValueError):
                    job.feed(data, number=n, now_ns=1)
                self.assertEqual(job._job.core._scan_seq, 1)
                self.assertEqual(job._job.core.mode, "STOP")
            self.rejected(job)

    def test_incomplete_overlong_or_interrupted(self):
        for count in (0, 1, 3):
            with self.assertRaises(ScanError), adapter() as job:
                for n in range(1, count + 1):
                    job.feed(image(), number=n, now_ns=n)
            self.rejected(job)
        for error in (OSError, KeyboardInterrupt, SystemExit):
            for count in (1, 2):
                with self.assertRaises(error), adapter() as job:
                    for n in range(1, count + 1):
                        job.feed(image(), number=n, now_ns=n)
                    raise error()
                self.rejected(job)

    def test_stop_before_during_and_after_scan(self):
        for count in (0, 1, 2):
            with adapter() as job:
                for n in range(1, count + 1):
                    job.feed(image(), number=n, now_ns=n)
                job.stop()
                job.stop()
            self.assertEqual(job._job.core._scan_seq, count)
            self.rejected(job)
        with self.assertRaises(ScanError), adapter() as job:
            core = job._job.core
            scan = core.scan

            def cancel(*args, **kwargs):
                out = scan(*args, **kwargs)
                job.stop()
                return out

            with patch.object(core, "scan", cancel):
                job.feed(image(1), number=1, now_ns=0)
        self.rejected(job)

    def test_between_rounds_and_after_last_stop(self):
        for fault in ("iw", "qw", "cursor", "time", "extra", "end"):
            with self.subTest(fault=fault), self.assertRaises(ScanError), adapter() as job:
                core = job._job.core
                job.feed(image(1), number=1, now_ns=0)
                if fault == "iw":
                    core._inputs[5] = 0
                elif fault == "qw":
                    core._outputs[5] = 16
                elif fault == "cursor":
                    core._sfc_cursor = 2, 2
                elif fault == "time":
                    core._last_scan_ns = 1
                elif fault == "extra":
                    core.scan({5: 1}, now_ns=0)
                job.feed(image(), number=2, now_ns=2)
                if fault == "end":
                    core._inputs[5] = 1
            self.assertEqual(core._scan_seq, 2 if fault in ("end", "extra") else 1)
            self.rejected(job)

    def test_interruption_before_reset_and_cancel_during_final_check(self):
        for fault in ("abort", "last", "exit"):
            error = ScanError if fault == "exit" else KeyboardInterrupt
            with self.subTest(fault=fault), self.assertRaises(error), adapter(3) as job:
                job.feed(image(1), number=1, now_ns=1)
                job.feed(image(1), number=2, now_ns=2)
                if fault == "exit":
                    job.feed(image(1), number=3, now_ns=3)
                    confirm = job._job._confirm_stop

                    def cancel(**kwargs):
                        confirm(**kwargs)
                        job.stop()

                    job._job._confirm_stop = cancel
                else:
                    with patch.object(job._job, "_stop", side_effect=KeyboardInterrupt):
                        if fault == "abort":
                            job.stop()
                        else:
                            job.feed(image(1), number=3, now_ns=3)
            self.rejected(job)

    def test_corrupt_output_after_last_reset_prevents_completion(self):
        with self.assertRaisesRegex(ScanError, "STOP"), adapter(1) as job:
            job.feed(image(), number=1, now_ns=0)
            job._job.core._outputs[5] = 1
        self.rejected(job)

    def test_missed_reset_is_retried_but_never_confirmed(self):
        with self.assertRaises(ScanError), adapter() as job:
            core = job._job.core
            job.feed(image(1), number=1, now_ns=0)
            mode = core.set_mode

            def ignore_once(command):
                core.set_mode = mode

            core.set_mode = ignore_once
            job.feed(image(), number=2, now_ns=1)
        self.assertEqual(core._scan_seq, 2)
        self.rejected(job)


class MemoryBus(unittest.TestCase):
    def drive(self, fault, backend):
        # Nur die Testkopie reicht bestätigte Bilder weiter. Keine neue
        # Schnittstelle am Buscode und keine Rückgabe an den Transport.
        from tests.profibus.test_dp_shadow import ShadowTests, cli
        case = ShadowTests()
        case.setUp()
        try:
            doc = json.loads(CHANNELS)
            for entry in doc["stations"] + doc["links"]:
                entry["address"] -= 4
            mapping = canonical_json(doc)
            job = adapter(backend=backend, mapping=mapping)
            images = []

            def hook(scan):
                record = case.link._record_scan

                def forward(trace, number, stamp, replies):
                    record(trace, number, stamp, replies)
                    self.assertFalse(case.bus.closed)
                    images.append(replies.copy())
                    self.assertIsNone(job.feed(replies.copy(), number=number, now_ns=stamp))
                    self.assertEqual(job._job.core._scan_seq, number)
                    with self.assertRaises(ValueError):
                        job.result()
                    if fault == "loss":
                        case.bus.lost = True
                    elif fault == "stop":
                        case.bus.cancel = True

                case.link._record_scan = forward

            if fault == "reference":
                case.drive()
            elif fault == "ok":
                with job:
                    case.drive(hook=hook)
                    self.assertTrue(case.bus.closed)
                    with self.assertRaises(ValueError):
                        job.result()
                self.assertEqual(job.result(), probe(SOURCE, mapping, images))
                self.assertEqual([r.stations[1][2] for r in job.result()], [0, 32768])
            else:
                with self.assertRaises(cli.WireError if fault == "loss" else cli._Stop), job:
                    case.drive(hook=hook)
                self.assertEqual(len(images), 1)
                with self.assertRaises(ValueError):
                    job.result()
            self.assertTrue(case.bus.closed)
            self.assertEqual(job._job.core.mode, "STOP")
            self.assertTrue(job._job.core.confirms_words(scans=len(images)))
            return case.bus.dx_frames
        finally:
            case.doCleanups()

    def test_only_original_zero_requests(self):
        frames = self.drive("reference", None)
        self.assertEqual(len(frames), 18)
        for backend in (None, RustScan()) if LIBRARY.is_file() else (None,):
            self.assertEqual(self.drive("ok", backend), frames)
            self.assertEqual(len(self.drive("stop", backend)), 15)
            self.assertEqual(len(self.drive("loss", backend)), 11)
