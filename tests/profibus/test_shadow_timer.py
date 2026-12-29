"""Getrennte Timerprobe im Dienst. Nur Speicherbus und kontrollierte Terminaleingaben."""

from contextlib import contextmanager
from hashlib import sha256
import json
import os
import unittest
from unittest.mock import patch

import dp_shadow as cli
import profile_replay
import shadow_status
from sentinel.monitoring import ton_replay
from runtime import ScanError
from sentinel.native.rust_scan import LIBRARY, RustScan
from sentinel.profibus import shadow_events
from sentinel.profibus.shadow_service import Progress
from sentinel.profibus.shadow_timer import ShadowTimer
from sentinel.projects.project_store import canonical_json
from tests.monitoring.test_round_checksum import copied
from tests.monitoring.test_timer_cycle import files
from tests.profibus.test_dp_profile import encode
from tests.profibus.test_shadow_service import ARGS, NONCE, STAND
from tests.profibus.test_shadow_stop import attempt
from tests.projects import test_revision_run as revisions


def pair(kind):
    source, raw = files(kind)
    doc = json.loads(raw)
    for entry in doc["stations"] + doc["links"]:
        entry["address"] -= 4
    if kind == "TON":
        doc["links"][0].update(address=1, bit=15)
    return source, canonical_json(doc)


def options(folder, kind="TP", *, native=False, rounds=2):
    source, mapping = pair(kind)
    project, plan = folder / "timer.json", folder / "timer.kanäle.json"
    project.write_bytes(source)
    plan.write_bytes(mapping)
    args = ["--timer-probe", kind, str(project), str(plan)]
    if native:
        args.append("--rust-timer")
    args.extend(["--runden-pruefsumme", *ARGS[:-1], str(rounds)])
    engine = "R" if native else "P"
    key = f"TIMER-{kind}-{engine}-{sha256(source).hexdigest()[:12]}-{sha256(mapping).hexdigest()[:12]}"
    return dict(args=args, companion_key=key)


class TimerService(unittest.TestCase):
    def rejected(self, case, result, dx, *, visible=False, released=False):
        code, out, err, asks, opens = result
        self.assertEqual((code, asks, opens), (1, 1, 1), err)
        self.assertTrue(case.bus.closed)
        self.assertEqual(case.lock.is_file(), not released)
        self.assertEqual(case.bus.dx, dx)
        self.assertEqual(case.scan.mode, "STOP")
        self.assertNotIn("SENTINEL-MISCHLAUF", out + err)
        self.assertNotIn("Privatwert", out + err)
        self.assertEqual("TP #1" in out, visible)
        self.assertNotIn("TP #", err)

    def test_preview_static_and_modes_exclusive(self):
        with (attempt() as case, patch.object(ShadowTimer, "feed", side_effect=AssertionError),
              patch.object(cli.shadow_lock, "check_available", side_effect=AssertionError)):
            flag = options(case.root)["args"][:4]
            code, out, err, opens = case.invoke(flag)
            self.assertEqual((code, err, opens), (0, "", 0))
            self.assertIn("Nur Plananzeige. Kein Adapter geöffnet.", out)
            self.assertIn("S3.I31 → TP (PT=60 ms) → S2.Q15", out)
            for raw in pair("TP"):
                self.assertIn(sha256(raw).hexdigest(), out)
            for args in (flag*2, ["--rust-timer"], [*flag, "--rust-timer", "--rust-timer"],
                         [*flag, "--sfc-probe", "x", "y"], [flag[0], "CTU", *flag[2:]],
                         [*flag, "--port", "/synthetic", "--rounds", "2", "--runden-pruefsumme"]):
                code, _, _, opens = case.invoke(args, tty=True)
                self.assertEqual((code, opens), (2, 0))

    def test_reject_before_arming(self):
        for fault in ("master", "width", "order", "hash", "kind", "checksum", "rust", "approval"):
            with self.subTest(fault=fault), attempt(terminal=True) as case:
                config = options(case.path.parent, native=fault == "rust")
                args = config["args"]
                path = case.path.parent / "timer.kanäle.json"
                doc = json.loads(path.read_bytes())
                if fault == "master":
                    doc["master"] = 4
                elif fault == "order":
                    doc["stations"].reverse()
                elif fault == "width":
                    doc["stations"][2]["ident"] = 23
                elif fault == "hash":
                    doc["project_sha256"] = "0"*64
                elif fault == "kind":
                    args[1] = "TON"
                elif fault == "checksum":
                    args.remove("--runden-pruefsumme")
                elif fault == "approval":
                    config["answer"] = f"NULLRUN M0 S1 S2 S3 2 {sha256(encode()).hexdigest()[:12]} {STAND} DIENST {NONCE}"
                path.write_bytes(canonical_json(doc))
                with patch("sentinel.native.rust_scan.ctypes.CDLL", side_effect=OSError):
                    code, out, err, asks, opens = case.invoke(**config)
                self.assertEqual((code, asks, opens), (2 if fault == "checksum" else 1, int(fault == "approval"), 0), err)
                self.assertFalse(case.lock.exists())
                self.assertNotIn("TP #", out)

    def test_worker_readiness_before_marker(self):
        for fault in ("signal", "stop"):
            with attempt(terminal=True) as case:
                ready = ShadowTimer.ready

                def interrupt(job, scan, rounds):
                    if case.handlers:
                        case.arrived.set()
                        if fault == "stop":
                            job._run.core.set_mode("STOP")
                        else:
                            case.handlers[cli.signal.SIGTERM](None, None)
                    ready(job, scan, rounds)

                with patch.object(ShadowTimer, "ready", interrupt):
                    code, _, _, asks, opens = case.invoke(**options(case.path.parent))
                self.assertEqual((code, asks, opens), (1, 1, 0))
                self.assertFalse(case.lock.exists())

    def check_all(self, native):
        with attempt(terminal=True) as case, patch.object(shadow_events, "urandom", return_value=bytes(8)):
            code, out, err, _, _ = case.invoke(args=["--runden-pruefsumme", *ARGS[:-1], "4"])
            self.assertEqual(code, 0, err)
            frames, history = case.bus.dx_frames, copied(out)
        checked = profile_replay.checked_inputs(encode(), history)
        for kind, bits in (("TON", "0011"), ("TOF", "1110"), ("TP", "1100")):
            with (self.subTest(kind=kind), attempt(terminal=True) as case,
                  patch.object(shadow_events, "urandom", return_value=bytes(8))):
                config = options(case.path.parent, kind, native=native, rounds=4)
                feed, result, write = ShadowTimer.feed, ShadowTimer.result, cli.write_line
                calls = []

                def remove():
                    for name in ("timer.json", "timer.kanäle.json"):
                        (case.path.parent / name).unlink()

                def observe(job, image, *, number, now_ns):
                    self.assertFalse(case.bus.closed)
                    self.assertTrue(case.lock.is_file())
                    self.assertEqual((case.core._scan_seq, case.core._last_scan_ns), (number, now_ns))
                    self.assertEqual(dict(checked.images[number-1]), image)
                    self.assertIs(job._run.core.native_scan_bound, native)
                    feed(job, image, number=number, now_ns=now_ns)
                    calls.append((number, case.bus.dx, job._run.core.mode))

                def read(job):
                    self.assertTrue(case.bus.closed and case.lock.is_file())
                    self.assertEqual((job._run.core.mode, case.scan.mode), ("STOP", "STOP"))
                    return result(job)

                def output(stream, text):
                    if "Soll-QW" in text:
                        self.assertTrue(case.bus.closed and case.lock.is_file())
                    if "SENTINEL-MISCHLAUF" in text:
                        self.assertFalse(case.lock.exists())
                    write(stream, text)

                with (patch.object(ShadowTimer, "feed", observe), patch.object(ShadowTimer, "result", read),
                      patch.object(cli, "write_line", output)):
                    code, out, err, asks, opens = case.invoke(**config, after_confirm=remove)
                self.assertEqual((code, asks, opens), (0, 1, 1), err)
                self.assertEqual(calls, [(1, 9, "RUN"), (2, 12, "RUN"), (3, 15, "RUN"), (4, 18, "STOP")])
                self.assertEqual((len(frames), case.bus.dx_frames, copied(out)), (24, frames, history))
                self.assertIn("Vorläufige Timerwerte", out)
                self.assertIn(f"{kind}-STOP · zurückgesetzt", out)
                rows = [s for s in out.splitlines() if s.startswith(kind+" #")]
                self.assertEqual("".join(s.split(" · Q=")[1][0] for s in rows), bits)
                reference = ton_replay.compare(*pair(kind), checked, kind=kind)
                self.assertEqual(rows, [s for s in reference.splitlines() if s.startswith(kind+" #")])
                for call in case.terminal.show.call_args_list:
                    self.assertNotIn("Soll-QW", call.args[0])
                    self.assertNotIn("ET=", call.args[0])

    def test_identical_st_history_and_commands(self):
        self.check_all(False)

    @unittest.skipUnless(LIBRARY.is_file(), "Rust-Bibliothek lokal bauen")
    def test_native_results_and_lost_binding(self):
        self.check_all(True)
        with attempt(terminal=True) as case:
            feed = ShadowTimer.feed

            def drop(job, image, **kwargs):
                if kwargs["number"] == 2:
                    job._run.core._native_scan = None
                feed(job, image, **kwargs)

            with patch.object(ShadowTimer, "feed", drop):
                self.rejected(case, case.invoke(**options(case.path.parent, native=True)), 18)

    @unittest.skipUnless(LIBRARY.is_file(), "Rust-Bibliothek lokal bauen")
    def test_rust_error_no_fallback_or_progress(self):
        backend = RustScan(force=True)
        with (attempt(terminal=True) as case, patch("sentinel.native.rust_scan.RustScan", return_value=backend),
              patch.object(backend, "_execute_blocks", return_value=1) as execute, patch.object(Progress, "scan") as progress):
            case.marker = 6
            self.rejected(case, case.invoke(**options(case.path.parent, native=True)), 15)
            progress.assert_not_called()
            self.assertEqual(execute.call_count, 1)

    def test_limits(self):
        for n in (1, 256):
            with attempt(terminal=True) as case:
                case.marker = 6

                def read(size):
                    case.bus.now += .001
                    part, case.bus.rx = case.bus.rx[:size], case.bus.rx[size:]
                    return part

                case.bus.read = read
                code, out, err, _, _ = case.invoke(**options(case.path.parent, rounds=n))
                self.assertEqual((code, case.bus.dx, out.count("\nTP #")), (0, (n+4)*3, n), err)

    def test_fault_before_progress(self):
        for fault in ("drop", "unused", "contact", "stamp", "row", "bool", "error", "timeout", "signal", "interrupt"):
            with self.subTest(fault=fault), attempt(terminal=True) as case:
                case.marker = 6
                original = ShadowTimer.feed
                jobs = []

                def change(job, image, *, number, now_ns):
                    jobs.append(job)
                    if fault == "drop":
                        return
                    if fault == "unused":
                        image[1] = bytes(2)
                    if fault == "contact":
                        image[3] = bytes(4)
                    original(job, image, number=number, now_ns=now_ns + int(fault == "stamp"))
                    if fault in ("row", "bool"):
                        job._samples[-1] = (*job._samples[-1][:3], True if fault == "bool" else 0, 32768)
                    if fault == "error":
                        raise ScanError("Privatwert")
                    if fault == "timeout":
                        case.bus.now += .300
                    if fault == "signal":
                        case.handlers[cli.signal.SIGTERM](None, None)
                    if fault == "interrupt":
                        raise KeyboardInterrupt

                with patch.object(ShadowTimer, "feed", change), patch.object(Progress, "scan") as progress:
                    self.rejected(case, case.invoke(**options(case.path.parent)), 15)
                progress.assert_not_called()
                self.assertEqual(jobs[0]._run.core.mode, "STOP")
                with self.assertRaises(ValueError):
                    jobs[0].result()

    def test_stop_or_loss_resets_before_closing_rounds(self):
        for fault in ("stop", "loss"):
            with attempt(terminal=True) as case:
                finish = cli._ShadowLink._finish
                closed = []

                def check(link, uncertain):
                    closed.append((link.companion._run.core.mode, case.scan.mode))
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

    def test_late_damage_and_output_failures(self):
        for fault in ("iw", "row", "time", "close", "write", "during", "late"):
            with self.subTest(fault=fault), attempt(terminal=True) as case:
                feed, close, write = ShadowTimer.feed, case.bus.close, cli.write_line
                jobs = []

                def remember(job, *args, **kwargs):
                    feed(job, *args, **kwargs)
                    jobs.append(job)

                def damage():
                    close()
                    job = jobs[-1]
                    if fault == "iw":
                        job._run.core._inputs[5] ^= 1
                    if fault == "row":
                        job._samples[0] = job._samples[1]
                    if fault == "time":
                        job._run.core._last_scan_ns = 0
                    if fault == "close":
                        raise OSError("Privatwert")

                def output(stream, text):
                    if "TP #1" in text and fault == "write":
                        raise OSError("Privatwert")
                    write(stream, text)
                    if "TP #1" in text and fault == "during":
                        case.terminal.read.side_effect = lambda timeout: b"stop\n"
                    if "TP #1" in text and fault == "late":
                        jobs[-1]._run.core._outputs[5] = 1

                visible = fault in ("during", "late")
                with (patch.object(ShadowTimer, "feed", remember), patch.object(case.bus, "close", damage),
                      patch.object(cli, "write_line", output)):
                    result = case.invoke(**options(case.path.parent), late_report=visible)
                self.rejected(case, result, 18, visible=visible)
                self.assertEqual(jobs[-1]._run.core.mode, "STOP")
                self.assertTrue(jobs[-1]._run.core.confirms_words())
                with self.assertRaises(ValueError):
                    jobs[-1].result()

    def test_timer_restart_during_unlock_revokes_result_and_resets_core(self):
        with attempt(terminal=True) as case:
            lock = cli.shadow_lock.restart_lock
            feed = ShadowTimer.feed
            jobs = []

            def remember(job, *args, **kwargs):
                jobs.append(job)
                feed(job, *args, **kwargs)

            @contextmanager
            def late():
                with lock() as arm:
                    yield arm
                jobs[-1]._run.core.set_mode("RUN")

            with patch.object(cli.shadow_lock, "restart_lock", late), patch.object(ShadowTimer, "feed", remember):
                result = case.invoke(**options(case.path.parent), late_report=True)
            self.rejected(case, result, 18, visible=True, released=True)
            self.assertEqual(jobs[-1]._run.core.mode, "STOP")
            self.assertEqual(jobs[-1]._run.stop_attempts, 2)
            with self.assertRaises(ValueError):
                jobs[-1].result()

    @unittest.skipUnless(LIBRARY.is_file(), "Rust-Bibliothek lokal bauen")
    def test_st_auto_does_not_select_native_timer(self):
        with attempt(terminal=True) as case:
            config = options(case.path.parent)
            config["args"].insert(0, "--rust-scan")
            code, out, err, _, _ = case.invoke(**config)
            self.assertEqual(code, 0, err)
            self.assertIn("TP · getrennte Nebenrechnung (Python)", out)

    def test_stop_arriving_during_unlock_suppresses_receipt(self):
        for timer in (False, True):
            with attempt(terminal=True) as case:
                lock = cli.shadow_lock.restart_lock

                @contextmanager
                def late():
                    with lock() as arm:
                        yield arm
                    case.terminal.read.side_effect = lambda timeout: b"stop\n"

                config = options(case.path.parent) if timer else {}
                with patch.object(cli.shadow_lock, "restart_lock", late):
                    result = case.invoke(**config, late_report=True)
                self.rejected(case, result, 18, visible=timer, released=True)
                self.assertIn("Sperre bereits aufgehoben", result[2])

    def test_revision_and_pipe_only_describe_st(self):
        case = revisions.RevisionRun()
        self.addCleanup(case.doCleanups)
        case.prepare()
        config = options(case.s.path.parent)
        r, w = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
        self.addCleanup(os.close, r)
        config["args"] = ["--stand-fd", str(w), "--stand-revision", "--revisionsbeleg",
                          sha256(case.raw).hexdigest(), *config["args"]]
        commands = iter((None, b"stand\n"))
        with patch.object(shadow_status, "monotonic_ns", lambda: round(case.s.bus.now * 1e9)):
            code, out, err, _, _ = case.s.invoke(package=True, revision=case.path, command=lambda: next(commands), **config)
        self.assertEqual(code, 0, err)
        record = os.read(r, 1024)
        self.assertTrue(record.endswith(b"\n"))
        item = shadow_status.Observation.parse(record[:-1], revision=True)
        self.assertEqual((item.scans, item.rounds, item.source), (1, 2, sha256(case.raw).hexdigest()))
        self.assertNotIn(b"TP", record)
        self.assertIn("TP #2", out)
        self.assertNotIn(b"TP #", copied(out))
        case.path.write_bytes(case.raw)
        self.assertIn("nur Ziel-ST nachgerechnet", case.replay(copied(out)))
