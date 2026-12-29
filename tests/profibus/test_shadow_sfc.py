"""SFC-Zusatz nur am Speicherbus und mit Terminaldouble. Kein Adapterzugriff."""

from hashlib import sha256
import json
from unittest.mock import patch
import unittest

import dp_shadow as cli
from runtime import ScanError
from sentinel.native.rust_scan import LIBRARY
from sentinel.profibus import shadow_events
from sentinel.profibus.shadow_service import Progress
from sentinel.profibus.shadow_sfc import ShadowSfc
from sentinel.projects.project_store import canonical_json
from tests.monitoring.test_round_checksum import copied
from tests.profibus.test_dp_profile import encode
from tests.profibus.test_shadow_service import ARGS, NONCE, STAND
from tests.profibus.test_shadow_stop import attempt
from tests.projects import test_revision_run as revisions
from tests.projects.test_sfc_profile import SOURCE, CHANNELS


def mapping():
    doc = json.loads(CHANNELS)
    for entry in doc["stations"] + doc["links"]:
        entry["address"] -= 4
    return canonical_json(doc)


def files(folder, channels):
    project, plan = folder / "kette.json", folder / "kanäle.json"
    project.write_bytes(SOURCE)
    plan.write_bytes(channels)
    return ["--sfc-probe", str(project), str(plan)]


def options(folder, *, native=False, channels=None):
    raw = mapping() if channels is None else channels
    args = (["--rust-scan"] if native else []) + files(folder, raw) + ["--runden-pruefsumme", *ARGS]
    engine = "R" if native else "P"
    key = f"SFC-{engine}-{sha256(SOURCE).hexdigest()[:12]}-{sha256(raw).hexdigest()[:12]}"
    return dict(args=args, companion_key=key)


class Companion(unittest.TestCase):
    def rejected(self, case, result, dx, *, visible=False):
        code, out, err, asks, opens = result
        self.assertEqual((code, asks, opens), (1, 1, 1), err)
        self.assertTrue(case.bus.closed and case.lock.is_file())
        self.assertEqual(case.bus.dx, dx)
        self.assertEqual(case.scan.mode, "STOP")
        self.assertNotIn("SENTINEL-MISCHLAUF", out + err)
        self.assertEqual("SFC #1" in out, visible)
        self.assertNotIn("SFC #", err)
        self.assertNotIn("Privatwert", out + err)

    def test_file_preview_is_static_and_cannot_activate(self):
        with attempt() as case, patch.object(cli.shadow_lock, "check_available", side_effect=AssertionError), \
                patch.object(ShadowSfc, "feed", side_effect=AssertionError):
            flag = files(case.root, mapping())
            code, out, err, opens = case.invoke(flag)
            self.assertEqual((code, opens, err), (0, 0, ""))
            self.assertIn("Nur Plananzeige", out)
            self.assertIn(sha256(SOURCE).hexdigest(), out)
            self.assertIn(sha256(mapping()).hexdigest(), out)
            self.assertNotIn("SFC #", out)
            for args in (flag * 2, flag + ["--port", "/synthetic", "--rounds", "2", "--runden-pruefsumme"]):
                code, _, _, opens = case.invoke(args, tty=True)
                self.assertEqual((code, opens), (2, 0))
            self.assertFalse(case.lock.exists())

    def test_bad_plan_pair_or_missing_checksum_never_asks(self):
        for fault in ("master", "order", "width", "sha", "option", "duplicate"):
            with self.subTest(fault=fault), attempt(terminal=True) as case:
                doc = json.loads(mapping())
                if fault == "master":
                    doc["master"] = 4
                elif fault == "order":
                    doc["stations"].reverse()
                elif fault == "width":
                    doc["stations"][2]["ident"] = 23
                elif fault == "sha":
                    doc["project_sha256"] = "0" * 64
                args = options(case.path.parent, channels=canonical_json(doc))
                if fault == "option":
                    args["args"].remove("--runden-pruefsumme")
                elif fault == "duplicate":
                    args["args"] = args["args"][:3] + args["args"]
                code, out, err, asks, opens = case.invoke(**args)
                self.assertEqual((code, asks, opens), (2 if fault in ("option", "duplicate") else 1, 0, 0), err)
                self.assertFalse(case.lock.exists())
                self.assertNotIn("SFC #", out)

    def test_old_approval_cannot_start(self):
        with attempt(terminal=True) as case:
            old = f"NULLRUN M0 S1 S2 S3 2 {sha256(encode()).hexdigest()[:12]} {STAND} DIENST {NONCE}"
            code, out, err, asks, opens = case.invoke(answer=old, **options(case.path.parent))
            self.assertEqual((code, asks, opens), (1, 1, 0))
            self.assertIn("Keine Bestätigung", err)
            self.assertNotIn("SFC #", out)
            self.assertFalse(case.lock.exists())

    def test_stop_during_worker_readiness_does_not_arm_or_open(self):
        with attempt(terminal=True) as case:
            ready = ShadowSfc.ready

            def interrupt(job, scan, rounds):
                ready(job, scan, rounds)
                if case.handlers:
                    case.handlers[cli.signal.SIGTERM](None, None)
                    case.arrived.set()

            with patch.object(ShadowSfc, "ready", interrupt):
                code, _, _, asks, opens = case.invoke(**options(case.path.parent))
            self.assertEqual((code, asks, opens), (1, 1, 0))
            self.assertFalse(case.lock.exists())

    def test_one_and_256_rounds(self):
        for rounds in (1, 256):
            with self.subTest(rounds=rounds), attempt(terminal=True) as case:
                case.marker = 6
                args = options(case.path.parent)
                args["args"][-1] = str(rounds)

                def read(size):
                    case.bus.now += .001
                    part, case.bus.rx = case.bus.rx[:size], case.bus.rx[size:]
                    return part

                case.bus.read = read
                code, out, err, asks, opens = case.invoke(**args)
                self.assertEqual((code, asks, opens), (0, 1, 1), err)
                self.assertEqual(out.count("\nSFC #"), rounds)
                self.assertEqual(case.bus.dx, 3 * (rounds + 4))
                self.assertFalse(case.lock.exists())

    def run_pair(self, native):
        with attempt(terminal=True) as baseline, patch.object(shadow_events, "urandom", return_value=bytes(8)):
            code, out, err, _, _ = baseline.invoke(args=["--runden-pruefsumme", *ARGS])
            self.assertEqual(code, 0, err)
            history, frames = copied(out), baseline.bus.dx_frames
        with attempt(terminal=True) as case, patch.object(shadow_events, "urandom", return_value=bytes(8)):
            args = options(case.path.parent, native=native)
            calls = []
            feed, result, write = ShadowSfc.feed, ShadowSfc.result, cli.write_line

            def remove():
                for path in ("kette.json", "kanäle.json"):
                    (case.path.parent / path).unlink()

            def observe(job, image, *, number, now_ns):
                self.assertFalse(case.bus.closed)
                self.assertTrue(case.lock.is_file())
                self.assertEqual(case.core._scan_seq, number)
                self.assertEqual(case.core._last_scan_ns, now_ns)
                self.assertIs(job._job.core.sfc_table_bound, native)
                feed(job, image, number=number, now_ns=now_ns)
                calls.append((number, case.bus.dx, job._job.core.mode))
                image.clear()

            def read(job):
                self.assertTrue(case.bus.closed and case.lock.is_file())
                self.assertEqual((job._job.core.mode, case.scan.mode), ("STOP", "STOP"))
                return result(job)

            def output(stream, text):
                if "SFC #" in text:
                    self.assertTrue(case.bus.closed and case.lock.is_file())
                if "SENTINEL-MISCHLAUF" in text:
                    self.assertFalse(case.lock.exists())
                write(stream, text)

            with (patch.object(ShadowSfc, "feed", observe), patch.object(ShadowSfc, "result", read),
                  patch.object(cli, "write_line", output)):
                code, out, err, asks, opens = case.invoke(**args, after_confirm=remove)
            self.assertEqual((code, asks, opens), (0, 1, 1), err)
            self.assertEqual(calls, [(1, 9, "RUN"), (2, 12, "STOP")])
            self.assertEqual(len(frames), 18)
            self.assertEqual(case.bus.dx_frames, frames)
            self.assertEqual(copied(out), history)
            self.assertIn("SFC #1 +0.000000 ms Schritt 1 → 2 · S1 Soll-QW=0 · S2 Soll-QW=0 · S3 ohne Q", out)
            self.assertIn("SFC #2 +45.000000 ms Schritt 2 → 2 · S1 Soll-QW=0 · S2 Soll-QW=32768 · S3 ohne Q", out)
            self.assertIn("SFC-STOP · Schritt 1", out)
            for call in case.terminal.show.call_args_list:
                self.assertNotIn("SFC #", call.args[0])
                self.assertNotIn("Soll-QW", call.args[0])

    def test_same_st_history_no_extra_dx(self):
        self.run_pair(False)

    @unittest.skipUnless(LIBRARY.is_file(), "Rust-Bibliothek lokal bauen")
    def test_required_rust_table(self):
        self.run_pair(True)

    @unittest.skipUnless(LIBRARY.is_file(), "Rust-Bibliothek lokal bauen")
    def test_lost_table_before_first_or_second_round_never_falls_back(self):
        for number in (1, 2):
            with self.subTest(number=number), attempt(terminal=True) as case:
                case.marker = 6
                original = ShadowSfc.feed

                def drop(job, image, **kwargs):
                    if kwargs["number"] == number:
                        job._job.core._native_scan = None
                    original(job, image, **kwargs)

                with patch.object(ShadowSfc, "feed", drop), patch.object(Progress, "scan") as progress:
                    result = case.invoke(**options(case.path.parent, native=True))
                self.rejected(case, result, 12 + number * 3)
                self.assertEqual(progress.call_count, number - 1)

    def test_no_progress_or_receipt_after_fault(self):
        for fault in ("shift", "drop", "wrong", "time", "abort", "fail", "timeout", "signal"):
            with self.subTest(fault=fault), attempt(terminal=True) as case:
                case.marker = 6
                original = ShadowSfc.feed
                jobs = []

                def inject(job, image, *, number, now_ns):
                    jobs.append(job)
                    if fault == "drop":
                        return
                    if fault == "shift":
                        image[1] = bytes(2)
                    original(job, image, number=number, now_ns=now_ns + int(fault == "time"))
                    if fault == "wrong":
                        job._samples[-1] = job._samples[-1]._replace(following=3)
                    if fault == "fail":
                        raise ScanError("Privatwert")
                    if fault == "abort":
                        raise KeyboardInterrupt
                    if fault == "timeout":
                        case.bus.now += .300
                    if fault == "signal":
                        case.handlers[cli.signal.SIGTERM](None, None)

                with patch.object(ShadowSfc, "feed", inject), patch.object(Progress, "scan") as progress:
                    result = case.invoke(**options(case.path.parent))
                self.rejected(case, result, 15)
                progress.assert_not_called()
                self.assertEqual(len(jobs), 1)
                self.assertEqual(jobs[0]._job.core.mode, "STOP")
                with self.assertRaises(ValueError):
                    jobs[0].result()

    def test_operator_stop_or_lost_reply_resets_both_before_closing_dx(self):
        for fault in ("stop", "loss"):
            with self.subTest(fault=fault), attempt(terminal=True) as case:
                finish = cli._ShadowLink._finish
                closed = []

                def check(link, uncertain):
                    closed.append((link.companion._job.core.mode, case.scan.mode))
                    return finish(link, uncertain)

                def command():
                    if fault == "loss":
                        case.bus.lost = True
                        return b"stand\n"
                    return b"stop\n"

                with patch.object(cli._ShadowLink, "_finish", check):
                    result = case.invoke(**options(case.path.parent), command=command)
                self.rejected(case, result, 15 if fault == "stop" else 11)
                self.assertEqual(closed, [("STOP", "STOP")])

    def test_bad_last_stop_or_adapter_close_hides_both_reports(self):
        for fault in ("iw", "step", "row", "close"):
            with self.subTest(fault=fault), attempt(terminal=True) as case:
                original = ShadowSfc.feed
                close = case.bus.close
                jobs = []

                def remember(job, *args, **kwargs):
                    original(job, *args, **kwargs)
                    jobs.append(job)

                def changed():
                    close()
                    job = jobs[-1]
                    if fault == "iw":
                        job._job.core._inputs[5] ^= 1
                    elif fault == "step":
                        job._job.core._sfc_cursor = 2, None
                    elif fault == "row":
                        job._samples[0] = job._samples[1]
                    else:
                        raise OSError("Privatwert")

                with patch.object(ShadowSfc, "feed", remember), patch.object(case.bus, "close", changed):
                    result = case.invoke(**options(case.path.parent))
                self.rejected(case, result, 18)
                self.assertEqual(len(jobs), 2)

    def test_terminal_and_stop_rechecked_around_output(self):
        for fault in ("before", "after", "during", "st", "sfc", "write"):
            with self.subTest(fault=fault), attempt(terminal=True) as case:
                checks = []
                confirm, write = ShadowSfc.confirm, cli.write_line

                def checked(job, trace):
                    confirm(job, trace)
                    checks.append(job)
                    self.assertTrue(case.bus.closed and case.lock.is_file())
                    if ((fault == "before" and len(checks) == 2)
                            or (fault == "after" and len(checks) == 3)):
                        case.terminal.read.side_effect = lambda timeout: b"stop\n"
                    if fault == "st" and len(checks) == 2:
                        case.core._inputs[3] ^= 1
                    if fault == "sfc" and len(checks) == 2:
                        case.terminal.read.side_effect = lambda timeout: job._job.core.set_mode("STOP")

                def output(stream, text):
                    if "SFC #1" in text and fault == "write":
                        raise OSError("Privatwert")
                    write(stream, text)
                    if "SFC #1" in text and fault == "during":
                        case.terminal.read.side_effect = lambda timeout: b"stop\n"

                visible = fault in ("during", "after")
                with patch.object(ShadowSfc, "confirm", checked), patch.object(cli, "write_line", output):
                    result = case.invoke(**options(case.path.parent), late_report=visible)
                self.rejected(case, result, 18, visible=visible)
                if visible:
                    self.assertIn("Vorläufige SFC-Rechenwerte", result[1])

    def test_sfc_is_separate_from_revision_binding_and_replay(self):
        case = revisions.RevisionRun()
        self.addCleanup(case.doCleanups)
        case.prepare()
        args = options(case.s.path.parent)
        args["args"] = ["--revisionsbeleg", sha256(case.raw).hexdigest(), *args["args"]]
        code, out, err, asks, opens = case.s.invoke(package=True, revision=case.path, **args)
        self.assertEqual((code, asks, opens, case.s.bus.dx), (0, 1, 1, 18), err)
        self.assertFalse(case.marker.exists())
        case.path.write_bytes(case.raw)
        self.assertIn("SFC #2", out)
        self.assertNotIn(b"SFC", copied(out))
        self.assertIn("nur Ziel-ST nachgerechnet", case.replay(copied(out)))
