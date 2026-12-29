"""V2-Originalpaar neben dem ST-Nullversuch. Nur Speicherbus und Terminaldoppel."""

from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

import dp_shadow as cli
from mapped_cycle import _MappedScan
import shadow_status
from runtime import ScanError
from sentinel.native import rust_mapped
from sentinel.native.rust_scan import LIBRARY, RustScan
from sentinel.profibus import shadow_events
from sentinel.profibus.shadow_mapped import ShadowMapped
from sentinel.profibus.shadow_service import Progress
from tests.monitoring.test_mapped_series import bus_pair
from tests.monitoring.test_round_checksum import copied
from tests.profibus.test_dp_profile import encode
from tests.profibus.test_shadow_service import ARGS, NONCE, STAND
from tests.profibus.test_shadow_stop import attempt
from tests.projects import test_revision_run as revisions


def options(folder, *, rounds=2, native=False, rust_io=False):
    paths = folder / "original.json", folder / "kanäle.json"
    files = bus_pair()
    for path, data in zip(paths, files):
        path.write_bytes(data)
    args = ["--ea-probe", *map(str, paths)]
    if native:
        args.append("--rust-scan")
    if rust_io:
        args.append("--rust-ea")
    args.extend(["--runden-pruefsumme", *ARGS[:-1], str(rounds)])
    engines = ("R" if native else "P") + ("R" if rust_io else "P")
    key = f"EA-{engines}-" + "-".join(sha256(data).hexdigest()[:12] for data in files)
    return dict(args=args, companion_key=key)


class OriginalService(unittest.TestCase):
    def rejected(self, case, result, dx, *, visible=False, released=False):
        code, out, err, asks, opens = result
        self.assertEqual((code, asks, opens, case.bus.dx, case.bus.closed), (1, 1, 1, dx, True), err)
        self.assertEqual(case.lock.is_file(), not released)
        self.assertEqual(case.scan.mode, "STOP")
        self.assertNotIn("SENTINEL-MISCHLAUF", out + err)
        self.assertNotIn("Privatwert", out + err)
        self.assertEqual("E/A #1" in out, visible)
        self.assertNotIn("Soll-QW", err)

    def test_preview_and_exclusive_options(self):
        with (attempt() as case, patch.object(ShadowMapped, "feed", side_effect=AssertionError),
              patch.object(cli.shadow_lock, "check_available", side_effect=AssertionError)):
            flag = options(case.root)["args"][:3]
            code, out, err, opens = case.invoke(flag)
            self.assertEqual((code, err, opens), (0, "", 0))
            self.assertIn("Nur Plananzeige. Kein Adapter geöffnet.", out)
            self.assertIn("S3.I31 → Zaehlimpuls (S5.I1)", out)
            self.assertIn("ZeitFertig (S5.Q0) → S2.Q15", out)
            for raw in bus_pair():
                self.assertIn(sha256(raw).hexdigest(), out)
            for args in (flag*2, ["--rust-ea"], [*flag, "--rust-ea", "--rust-ea"],
                         [*flag, "--sfc-probe", "x", "y"], [*flag, "--timer-probe", "TP", "x", "y"],
                         [*flag, "--rust-timer"], [*flag, "--port", "/synthetic", "--rounds", "2"]):
                code, _, _, opens = case.invoke(args, tty=True)
                self.assertEqual((code, opens), (2, 0))

    def test_reject_before_arming(self):
        for fault in ("master", "width", "order", "hash", "missing", "checksum", "rust", "approval",
                      "source", "mapping", "stale"):
            with self.subTest(fault=fault), attempt(terminal=True) as case:
                config = options(case.path.parent, rust_io=fault == "rust")
                args = config["args"]
                path = Path(args[2])
                doc = json.loads(path.read_bytes())
                if fault == "master":
                    doc["master"] = 4
                elif fault == "order":
                    doc["stations"].reverse()
                elif fault == "width":
                    doc["stations"][2]["ident"] = 23
                elif fault == "hash":
                    doc["project_sha256"] = "0"*64
                elif fault == "missing":
                    doc["links"].pop()
                elif fault == "checksum":
                    args.remove("--runden-pruefsumme")
                elif fault == "approval":
                    config["answer"] = f"NULLRUN M0 S1 S2 S3 2 {sha256(encode()).hexdigest()[:12]} {STAND} DIENST {NONCE}"
                elif fault in ("source", "mapping"):
                    changed = Path(args[1 if fault == "source" else 2])
                    config["after_confirm"] = lambda: changed.write_bytes(changed.read_bytes() + b" ")
                path.write_bytes(json.dumps(doc).encode())
                check = ShadowMapped.check_files

                def recheck(job):
                    check(job)
                    if fault == "stale":
                        job._project.core.set_mode("STOP")
                        case.arrived.set()

                with (patch.object(ShadowMapped, "check_files", recheck),
                      patch.object(rust_mapped, "_load", side_effect=ScanError("nicht verfügbar"))):
                    code, out, err, asks, opens = case.invoke(**config)
                confirmed = fault in ("source", "mapping", "approval", "stale")
                self.assertEqual((code, asks, opens), (2 if fault == "checksum" else 1, int(confirmed), 0), err)
                self.assertFalse(case.lock.exists())
                self.assertNotIn("E/A #", out)

    def compare(self, native=False, rust_io=False):
        with attempt(terminal=True) as case, patch.object(shadow_events, "urandom", return_value=bytes(8)):
            code, out, err, _, _ = case.invoke(args=["--runden-pruefsumme", *ARGS[:-1], "4"])
            self.assertEqual(code, 0, err)
            frames, history = case.bus.dx_frames, copied(out)
        with attempt(terminal=True) as case, patch.object(shadow_events, "urandom", return_value=bytes(8)):
            config = options(case.path.parent, rounds=4, native=native, rust_io=rust_io)
            feed, result = ShadowMapped.feed, ShadowMapped.result
            calls = []

            def observe(job, image, *, number, now_ns):
                self.assertFalse(case.bus.closed)
                self.assertTrue(case.lock.is_file())
                self.assertEqual((case.core._scan_seq, case.core._last_scan_ns), (number, now_ns))
                self.assertIs(job._project.core.native_scan_bound, native)
                self.assertIsNone(feed(job, image, number=number, now_ns=now_ns))
                calls.append((number, case.bus.dx, job._project.core.mode))

            def read(job):
                self.assertTrue(case.bus.closed)
                self.assertEqual((job._project.core.mode, case.scan.mode), ("STOP", "STOP"))
                return result(job)

            with patch.object(ShadowMapped, "feed", observe), patch.object(ShadowMapped, "result", read):
                code, out, err, asks, opens = case.invoke(**config)
            self.assertEqual((code, asks, opens), (0, 1, 1), err)
            self.assertEqual(calls, [(1, 9, "RUN"), (2, 12, "RUN"), (3, 15, "RUN"), (4, 18, "STOP")])
            self.assertEqual((len(frames), case.bus.dx_frames, copied(out)), (24, frames, history))
            self.assertIn("Vorläufige E/A-Rechenwerte", out)
            self.assertIn("E/A-STOP · alle berechneten Ausgänge 0.", out)
            rows = [s for s in out.splitlines() if s.startswith("E/A #")]
            self.assertEqual(rows, [f"E/A #{i+1} +{45*i}.000000 ms · S1 Soll-QW=8 · "
                                    f"S2 Soll-QW={q} · S3 ohne Q" for i, q in enumerate((0, 0, 32768, 32768))])
            for call in case.terminal.show.call_args_list:
                self.assertNotIn("Soll-QW", call.args[0])

    def test_identical_st_history_and_commands(self):
        self.compare()

    @unittest.skipUnless(LIBRARY.is_file(), "Rust-Bibliothek lokal bauen")
    def test_independent_native_choices(self):
        for native, rust_io in ((False, True), (True, False), (True, True)):
            with (self.subTest(native=native, rust_io=rust_io),
                  patch("sentinel.native.rust_scan.RustScan", return_value=RustScan(force=True))):
                self.compare(native, rust_io)

    def test_missing_native_binding_no_offer(self):
        with attempt(terminal=True) as case, patch.object(_MappedScan, "prepare_native", _MappedScan.prepare):
            code, out, err, asks, opens = case.invoke(**options(case.path.parent, rust_io=True))
            self.assertEqual((code, asks, opens), (1, 0, 0), err)
            self.assertIn("Kein Ersatzlauf", err)
            self.assertNotIn("E/A #", out)

    def test_lost_native_routes_before_worker_never_fall_back(self):
        with attempt(terminal=True) as case:
            check = ShadowMapped.check_files

            def drop(job):
                check(job)
                job._calculate.keywords.clear()
                case.arrived.set()

            with (patch.object(ShadowMapped, "check_files", drop),
                  patch.object(rust_mapped, "_load", return_value=lambda *a: 0)):
                code, out, err, asks, opens = case.invoke(**options(case.path.parent, rust_io=True))
            self.assertEqual((code, asks, opens, case.bus.dx), (1, 1, 0, 0), err)
            self.assertFalse(case.lock.exists())
            self.assertNotIn("E/A #", out)

    def test_round_limits(self):
        for n in (1, 256):
            with attempt(terminal=True) as case:
                case.marker = 6

                def read(size):
                    case.bus.now += .001
                    part, case.bus.rx = case.bus.rx[:size], case.bus.rx[size:]
                    return part

                case.bus.read = read
                code, out, err, _, _ = case.invoke(**options(case.path.parent, rounds=n))
                self.assertEqual((code, case.bus.dx, out.count("\nE/A #")), (0, (n+4)*3, n), err)

    def test_fault_before_progress(self):
        for fault in ("drop", "unused", "stamp", "word", "bool", "held", "timeout", "stop", "error", "interrupt"):
            with self.subTest(fault=fault), attempt(terminal=True) as case:
                case.marker = 6
                feed = ShadowMapped.feed
                jobs = []

                def change(job, image, *, number, now_ns):
                    jobs.append(job)
                    if fault == "drop":
                        return
                    if fault == "unused":
                        image[1] = b"\x01\x80"
                    feed(job, image, number=number, now_ns=now_ns + int(fault == "stamp"))
                    if fault in ("word", "bool"):
                        row = job._samples[-1]
                        stations = list(row.stations)
                        stations[1] = (2, 32768, False if fault == "bool" else 1)
                        job._samples[-1] = row._replace(stations=tuple(stations))
                    if fault == "held":
                        job._project.core._inputs[5] ^= 1
                    if fault == "timeout":
                        case.bus.now += .300
                    if fault == "stop":
                        case.handlers[cli.signal.SIGTERM](None, None)
                    if fault == "error":
                        raise ScanError("Privatwert")
                    if fault == "interrupt":
                        raise KeyboardInterrupt

                with patch.object(ShadowMapped, "feed", change), patch.object(Progress, "scan") as progress:
                    self.rejected(case, case.invoke(**options(case.path.parent)), 15)
                progress.assert_not_called()
                self.assertEqual(jobs[0]._project.core.mode, "STOP")
                with self.assertRaises(ValueError):
                    jobs[0].result()

    @unittest.skipUnless(LIBRARY.is_file(), "Rust-Bibliothek lokal bauen")
    def test_no_retry_after_native_error(self):
        for direction in (0, 1):
            with attempt(terminal=True) as case:
                case.marker = 6
                project = rust_mapped._load()
                calls = []

                def fail(plan, *args):
                    calls.append(plan[0])
                    return 0 if plan[0] == direction else project(plan, *args)

                with patch.object(rust_mapped, "_load", return_value=fail), patch.object(Progress, "scan") as progress:
                    self.rejected(case, case.invoke(**options(case.path.parent, rust_io=True)), 15)
                self.assertEqual(calls, list(range(direction + 1)))
                progress.assert_not_called()

    def test_stop_or_loss_resets_before_closing_rounds(self):
        for lost in (False, True):
            with attempt(terminal=True) as case:
                finish = cli._ShadowLink._finish
                closed = []

                def check(link, uncertain):
                    closed.append((link.companion._project.core.mode, case.scan.mode))
                    return finish(link, uncertain)

                def command():
                    case.bus.lost = lost
                    return b"stand\n" if lost else b"stop\n"

                with patch.object(cli._ShadowLink, "_finish", check):
                    result = case.invoke(**options(case.path.parent), command=command)
                self.rejected(case, result, 11 if lost else 15)
                self.assertEqual(closed, [("STOP", "STOP")])

    def test_damage_at_close_report_and_release(self):
        for fault in ("iw", "row", "close", "output", "late", "release", "late row"):
            with self.subTest(fault=fault), attempt(terminal=True) as case:
                feed, close, write = ShadowMapped.feed, case.bus.close, cli.write_line
                lock = cli.shadow_lock.restart_lock
                jobs = []

                def capture(job, *args, **kwargs):
                    jobs.append(job)
                    feed(job, *args, **kwargs)

                def damage():
                    close()
                    if fault == "iw":
                        jobs[-1]._project.core._inputs[5] ^= 1
                    if fault == "row":
                        jobs[-1]._samples[0] = jobs[-1]._samples[1]
                    if fault == "close":
                        raise OSError("Privatwert")

                def output(stream, text):
                    if "E/A #1" in text:
                        self.assertTrue(case.bus.closed and case.lock.is_file())
                        if fault == "output":
                            raise OSError("Privatwert")
                        if fault == "late":
                            jobs[-1]._project.core._outputs[5] = 1
                    write(stream, text)

                @contextmanager
                def release():
                    with lock() as arm:
                        yield arm
                    if fault == "release":
                        jobs[-1]._project.core.set_mode("RUN")
                    if fault == "late row":
                        jobs[-1]._samples.reverse()

                released = fault in ("release", "late row")
                visible = released or fault == "late"
                with (patch.object(ShadowMapped, "feed", capture), patch.object(case.bus, "close", damage),
                      patch.object(cli, "write_line", output), patch.object(cli.shadow_lock, "restart_lock", release)):
                    result = case.invoke(**options(case.path.parent), late_report=visible)
                self.rejected(case, result, 18, visible=visible, released=released)
                self.assertEqual(jobs[-1]._project.core.mode, "STOP")
                self.assertTrue(jobs[-1]._project.core.confirms_words())
                with self.assertRaises(ValueError):
                    jobs[-1].result()

    def test_pipe_and_revision_only_bind_primary(self):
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
        self.assertNotIn(b"Soll-QW", record)
        self.assertIn("E/A #2", out)
        self.assertNotIn(b"E/A #", copied(out))
        case.path.write_bytes(case.raw)
        self.assertIn("nur Ziel-ST nachgerechnet", case.replay(copied(out)))
