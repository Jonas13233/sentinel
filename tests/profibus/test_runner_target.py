"""V1-Sollstand der festen CLI: lokale Dateien, kontrollierte Uhr, nur Speicherbus."""

from contextlib import contextmanager, nullcontext, redirect_stderr, redirect_stdout
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
import signal
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import dp_runner as dp
import project_versions
import runner_service
from sentinel.native import rust_scan
from runtime import Runtime
from tests.profibus.test_dp_runner import FakeBus, VAR_PROGRAM
from tests.native.test_rust_runner import LARGE


EXPECT = "--expected-target-sha256"
CHECK = "--check-target"
PORT = ("--port", "/synthetisch", "--duration", "1")
EXAMPLE = "9a9288d6dd0c5066263d31e063b1c6f1d7b687e9b0a66da09f278c4c1d7ea29c"
SINGLE = dict(version=1, addresses=[5], program="S5.Q0 := S5.I0;\n")


class Target(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.root = self.folder / "sperre"
        self.root.mkdir(mode=0o700)
        self.marker = self.root / dp._LOCK_NAME
        self.path = self.folder / "runner-v1.json"
        self.status = self.folder / "status.json"
        self.pin = nullcontext
        self.before_open = self.after_open = self.after_close = None
        self.openings = []
        self.handlers = {}

    def write(self, doc):
        raw = dp.canonical_json(doc)
        self.path.write_bytes(raw)
        return sha256(raw).hexdigest()

    def cli(self, *args):
        self.bus = None
        self.core = None
        run, decode = dp.run, dp.decode_project

        def install(sig, handler):
            old = self.handlers.get(sig)
            self.handlers[sig] = handler
            return old

        def load(raw):
            addresses, self.core = decode(raw)
            return addresses, self.core

        @contextmanager
        def opening(port, addresses, *, stop_requested):
            if self.before_open:
                self.before_open()
            if stop_requested():
                raise dp.RunnerError("Abbruchsignal")
            self.openings.append(Path(port).resolve())
            self.bus = FakeBus(addresses)
            if self.after_open:
                self.after_open()
            yield self.bus
            if self.after_close:
                self.after_close()

        def drive(*a, **kw):
            return run(*a, **kw, clock=self.bus.clock, pause=self.bus.pause)

        with (patch.object(dp, "_LOCK_ROOT", self.root), patch.object(dp, "_pinned_port", self.pin),
              patch.object(dp, "decode_project", load), patch.object(dp, "open_bus", opening),
              patch.object(dp, "run", drive), patch.object(signal, "signal", install),
              redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()) as err):
            try:
                code = dp.main([str(self.path), *args])
            except SystemExit as exc:
                code = exc.code
        self.assertFalse(any(self.handlers.values()))
        return code, out.getvalue(), err.getvalue()

    def reject(self, *args):
        before = self.openings.copy()
        code, out, err = self.cli(*args)
        self.assertEqual((code, out, self.openings), (2, "", before), err)
        return err

    def test_export_offline_no_lock_port_scan_or_report(self):
        station = runner_service.Station()
        mapping = (Path(__file__).resolve().parents[2] / "examples") / "et200l-runner.map.json"
        job = station.install(station.prepare(mapping)["confirmation"])
        runner_service._command(station, f"exportieren {job.installation} {self.folder}")
        self.assertEqual(sha256(self.path.read_bytes()).hexdigest(), EXAMPLE)
        self.assertEqual(job.target, self.path.read_bytes())
        self.root.rmdir()
        self.pin = self.fail
        with (patch.object(dp, "restart_lock") as lock, patch.object(dp, "atomic_status") as save,
              patch.object(Runtime, "set_mode") as mode, patch.object(Runtime, "scan") as scan):
            code, out, err = self.cli(CHECK, EXPECT, EXAMPLE)
            self.assertEqual((code, err, self.core.mode, self.openings), (0, "", "STOP", []))
            self.assertIn("DP-Stationen: 5, 9", out)
            self.assertIn(EXAMPLE, out)
            self.assertNotIn("S9.Q5", out)
            self.assertIn("weicht", self.reject(CHECK, EXPECT, sha256(job.source).hexdigest()))
            for guard in (lock, save, mode, scan):
                guard.assert_not_called()
        self.assertEqual(list(self.folder.iterdir()), [self.path])

    def test_json_layout_and_line_endings_not_raw_bytes(self):
        doc = dict(SINGLE, program="(* Prüfung µ *)\nS5.Q0 := S5.I0;\n")
        digest = self.write(doc)
        for end in ("\r\n", "\r", "\n"):
            changed = dict(doc, program=doc["program"].replace("\n", end))
            raw = json.dumps(changed, indent=2).encode().ljust(65536)
            self.path.write_bytes(raw)
            self.assertNotEqual(sha256(raw).hexdigest(), digest)
            self.assertEqual(self.cli(CHECK, EXPECT + "=" + digest)[0], 0)
            self.assertEqual(self.core.program_text, doc["program"])
        self.path.write_bytes(raw + b" ")
        self.assertIn("64 KiB", self.reject(CHECK, EXPECT, digest))

    def test_strict_options_and_no_implicit_action(self):
        digest = self.write(SINGLE)
        self.pin = self.fail
        for bad in ("", "a" * 63, "a" * 65, "g" * 64, digest.upper(), " " + digest, digest + "\n", "１" * 64):
            self.reject(*PORT, EXPECT, bad)
        for flags in ((CHECK,), (CHECK, EXPECT), (EXPECT, digest), (*PORT, EXPECT, digest, EXPECT, digest),
                      (*PORT, "--port", "/anderer"), (*PORT, "--expected-target", digest),
                      (*PORT, EXPECT, digest, "--rust-scan"), (*PORT, "--enable-outputs", "--shadow")):
            self.reject(*flags)
        for extra in (("--port", "/synthetisch"), ("--duration", "5"), ("--status-file", str(self.status)),
                      ("--shadow",), ("--enable-outputs",), ("--rust-scan",)):
            self.reject(CHECK, EXPECT, digest, *extra)
        self.assertFalse(self.marker.exists() or self.status.exists())

    def test_invalid_project_even_with_matching_file_hash(self):
        for doc in (dict(SINGLE, version=2), dict(SINGLE, program=VAR_PROGRAM), dict(SINGLE, addresses=[2]),
                    dict(SINGLE, program="S5.Q16 := TRUE;")):
            self.reject(*PORT, EXPECT, self.write(doc))
        other = self.folder / "datei"
        self.path.rename(other)
        self.path.symlink_to(other)
        self.reject(CHECK, EXPECT, EXAMPLE)
        self.path.unlink()
        os.mkfifo(self.path)
        self.reject(*PORT, EXPECT, EXAMPLE)
        self.assertFalse(self.marker.exists())

    def test_changed_logic_comment_order_unused_station_and_foreign_files(self):
        self.status.write_bytes(b"voriger Stand")
        self.marker.write_bytes(b"fremd")
        self.pin = self.fail
        original = dict(version=1, addresses=[5, 9], program="S9.Q5 := S9.I3;\n")
        digest = self.write(original)
        self.assertEqual(digest, EXAMPLE)
        for change in (dict(program="S9.Q5 := NOT S9.I3;\n"), dict(program=original["program"].strip()),
                       dict(program=original["program"] + "(* neu *)"), dict(addresses=[9, 5]),
                       dict(addresses=[9]), dict(addresses=[5, 9, 10])):
            self.write(dict(original, **change))
            for flags in ((), ("--shadow", "--rust-scan"), ("--enable-outputs",)):
                err = self.reject(*PORT, EXPECT, digest, "--status-file", str(self.status), *flags)
                self.assertIn("weicht", err)
            self.assertIn("weicht", self.reject(*PORT, EXPECT, digest))
        self.write(original)
        self.assertIn("Mehrstationen", self.reject(*PORT, EXPECT, digest, "--enable-outputs"))
        self.pin = nullcontext
        code, _, err = self.cli(*PORT, EXPECT, digest, "--status-file", str(self.status))
        self.assertEqual(code, 1)
        self.assertIn("gesperrt", err)
        self.assertEqual(self.openings, [])
        self.assertEqual(self.status.read_bytes(), b"voriger Stand")
        self.assertEqual(self.marker.read_bytes(), b"fremd")

    def test_match_does_not_change_operation_or_authorize_outputs(self):
        digest = self.write(SINGLE)
        for flags in ((), ("--shadow",), ("--enable-outputs",)):
            legacy = self.cli(*PORT, *flags)
            calls = self.bus.calls
            bound = self.cli(*PORT, EXPECT, digest, *flags)
            self.assertEqual(legacy, bound)
            self.assertEqual((bound[0], self.core.mode), (0, "STOP"))
            self.assertEqual(self.bus.calls, calls)
            self.assertEqual(any(q[5] for _, q in calls), flags == ("--enable-outputs",))
            self.assertFalse(self.marker.exists())

    def test_replace_file_after_read_never_reloads_or_relabels(self):
        digest = self.write(SINGLE)
        self.before_open = lambda: self.write(dict(SINGLE, program="S5.Q0 := FALSE;"))
        with patch.object(project_versions, "read_regular_file", wraps=project_versions.read_regular_file) as read:
            code, _, err = self.cli(*PORT, EXPECT, digest, "--status-file", str(self.status), "--enable-outputs")
            read.assert_called_once_with(self.path, 65536)
        self.assertEqual((code, self.core.mode), (0, "STOP"), err)
        self.assertTrue(any(q[5] for _, q in self.bus.calls))
        status = json.loads(self.status.read_bytes())
        self.assertEqual(status["target_sha256"], digest)
        self.assertFalse(status["active"])
        self.assertIn("weicht", self.reject(*PORT, EXPECT, digest))

    def test_start_image_before_and_after_open_with_or_without_expected_hash(self):
        digest = self.write(SINGLE)
        for expected in ((), (EXPECT, digest)):
            for mode in ((), ("--shadow",), ("--enable-outputs",)):
                for stage in ("before_open", "after_open"):
                    for fault in ("iw", "qw", "tick", "run", "restart", "time", "truthy", "exception"):
                        with self.subTest(expected=bool(expected), mode=mode, stage=stage, fault=fault):
                            self.before_open = self.after_open = None
                            self.openings.clear()

                            def damage():
                                if fault == "iw":
                                    self.core._inputs[5] = 1
                                elif fault == "qw":
                                    self.core._outputs[5] = 1
                                elif fault == "tick":
                                    self.core.scan({5: 0}, now_ns=0)
                                elif fault in ("run", "restart"):
                                    if fault == "restart":
                                        self.core.set_mode("STOP")
                                    self.core.set_mode("RUN")
                                elif fault == "time":
                                    self.core._last_scan_ns = 0
                                elif fault == "truthy":
                                    self.core.confirms_start = lambda *a, **k: 1
                                else:
                                    self.core.confirms_start = self.fail

                            setattr(self, stage, damage)
                            code, out, err = self.cli(*PORT, *expected, *mode)
                            self.assertEqual((code, out), (1, ""), err)
                            self.assertIn("Nullabbild vor Laufbeginn", err)
                            self.assertTrue(self.marker.is_file())
                            if stage == "before_open":
                                self.assertFalse(self.openings)
                            else:
                                self.assertEqual((len(self.openings), self.bus.null_start, self.core.mode),
                                                 (1, 0, "STOP"))
                                self.assertTrue(self.bus.calls)
                                self.assertTrue(all(q == {5: 0} for _, q in self.bus.calls))
                            self.marker.unlink()  # Nur die eigene temporäre Testsperre.

    def assert_rejected_stop(self, flags, digest):
        code, out, err = self.cli(*PORT, *flags, EXPECT, digest, "--status-file", str(self.status))
        self.assertEqual(code, 1, err)
        self.assertIn("Kern-STOP und Nullabbild nicht bestätigt", err)
        self.assertNotIn("Nulltransfer nicht bestätigt", err)
        self.assertTrue(self.marker.is_file())
        closing = self.bus.calls[self.bus.null_start:]
        self.assertEqual(len(closing), 60)
        self.assertTrue(all(q == dict.fromkeys(self.bus.addresses, 0) for _, q in closing))
        report = json.loads(self.status.read_bytes())
        self.assertFalse(report["active"])
        self.assertIn("Kern-STOP", report["message"])
        self.assertEqual(report["stations"], [])
        self.assertNotIn("target_sha256", report)
        return out

    def test_uncommitted_return_never_reaches_status_trace_or_restart(self):
        digest = self.write(SINGLE)
        for flags in (("--enable-outputs",), ("--shadow",)):
            with self.subTest(flags=flags):
                def setup():
                    self.core.scan = lambda *a, **kw: {5: 7}

                self.after_open = setup
                code, out, err = self.cli(*PORT, *flags, EXPECT, digest, "--status-file", str(self.status))
                self.assertEqual((code, self.core.mode, self.bus.null_start), (1, "STOP", 1), err)
                self.assertIn("RUN-Scan", err)
                self.assertNotIn("berechnet=", out)
                self.assertTrue(self.marker.is_file())
                self.assertEqual(len(self.bus.calls), 61)
                self.assertTrue(all(q == {5: 0} for _, q in self.bus.calls))
                final = json.loads(self.status.read_bytes())
                self.assertFalse(final["active"])
                self.assertIn("RUN-Scan", final["message"])
                self.assertTrue(all(not row["outputs"] for row in final["stations"]))
                self.assertNotIn("scan_timing", final)  # Kein bestätigtes IW nach dem übersprungenen Scan.
                self.marker.unlink()  # Nur Testfixture.

    def test_noop_stop_blocks_restart_even_when_already_in_stop(self):
        digest = self.write(SINGLE)

        def setup():
            change = self.core.set_mode

            def ignore(mode, **kw):
                if mode != "STOP":
                    change(mode, **kw)

            self.core.set_mode = ignore

        self.after_open = setup
        for flags in ((), ("--shadow",), ("--enable-outputs",)):
            with self.subTest(flags=flags):
                self.assertEqual(self.assert_rejected_stop(flags, digest), "")
                self.assertEqual(self.core.stop_generation, 0)
                before = self.openings.copy()
                code, _, err = self.cli(*PORT)
                self.assertEqual((code, self.openings), (1, before))
                self.assertIn("gesperrt", err)
                self.marker.unlink()  # Nur Testfixture.

    @unittest.skipUnless(rust_scan.LIBRARY.is_file(), "Optionalen Rust-Kern zuerst lokal bauen.")
    def test_last_station_mutation_at_close_with_native_shadow(self):
        digest = self.write(LARGE)
        self.after_close = lambda: self.core._outputs.update({6: 7})
        self.assertEqual(self.assert_rejected_stop(("--shadow", "--rust-scan"), digest), "")
        self.assertTrue(self.core.native_scan_bound)
        self.assertEqual(self.core.station_words(), ((5, 0, 0), (6, 0, 0)))

    def test_invalidated_during_status_output_path_or_final_marker_check(self):
        digest = self.write(SINGLE)
        save, write, stat = dp.atomic_status, dp.write_line, os.stat
        for stage in ("close", "status", "message", "trace", "path", "marker"):
            with self.subTest(stage=stage):
                hits = []

                def damage(point):
                    if point == stage and not hits:
                        hits.append(point)
                        self.core._outputs[5] = 7

                def store(path, data):
                    save(path, data)
                    if data["message"] == "Laufzeit beendet.":
                        damage("status")

                def output(stream, line):
                    write(stream, line)
                    if line == "Laufzeit beendet.":
                        damage("message")
                    if "berechnet=" in line:
                        damage("trace")

                @contextmanager
                def pin(path):
                    yield path
                    damage("path")

                def inspect(path, *args, **kw):
                    info = stat(path, *args, **kw)
                    if path == dp._LOCK_NAME:
                        damage("marker")
                    return info

                self.pin = pin
                self.after_close = lambda: damage("close")
                with (patch.object(dp, "atomic_status", store), patch.object(dp, "write_line", output),
                      patch.object(os, "stat", inspect)):
                    out = self.assert_rejected_stop(("--shadow",), digest)
                self.assertEqual(hits, [stage])
                if stage in ("close", "status", "message"):
                    self.assertNotIn("berechnet=", out)
                self.marker.unlink()  # Nur Testfixture.

    def test_late_marker_check_does_not_replace_foreign_status(self):
        self.write(SINGLE)

        @contextmanager
        def pin(path):
            yield path
            self.status.unlink()
            self.status.write_bytes(b"fremd")
            self.core._outputs[5] = 7

        self.pin = pin
        code, _, err = self.cli(*PORT, "--status-file", str(self.status))
        self.assertEqual(code, 1, err)
        self.assertIn("Kern-STOP", err)
        self.assertTrue(self.marker.exists())
        self.assertEqual(self.status.read_bytes(), b"fremd")

    def test_lost_proof_on_output_without_file_and_with_write_failure(self):
        self.write(SINGLE)
        write = dp.write_line
        for with_status in (False, True):
            with self.subTest(with_status=with_status):
                def emit(stream, line):
                    if stream is dp.sys.stdout:
                        self.core._outputs[5] = 7
                        if with_status:
                            raise OSError("Schreibabbruch")
                    write(stream, line)

                flags = ("--status-file", str(self.status)) if with_status else ()
                with patch.object(dp, "write_line", emit):
                    code, _, err = self.cli(*PORT, *flags)
                self.assertEqual((code, self.core.station_words()), (1, ((5, 0, 0),)))
                self.assertTrue(self.marker.is_file())
                self.assertIn("Kern-STOP", err)
                self.assertNotIn("free variable", err)
                if with_status:
                    self.assertIn("Schreibabbruch", err)
                    self.assertEqual(json.loads(self.status.read_bytes())["stations"], [])
                self.marker.unlink()  # Nur Testfixture.

    def test_change_during_unlink_is_an_error_but_cannot_restore_lock(self):
        self.write(SINGLE)
        remove = os.unlink

        def unlink(name, **kw):
            remove(name, **kw)
            if name == dp._LOCK_NAME:
                self.core.set_mode("RUN")

        with patch.object(os, "unlink", unlink):
            code, _, err = self.cli(*PORT)
        self.assertEqual((code, self.core.mode, self.marker.exists()), (1, "STOP", False))
        self.assertIn("Sperre möglicherweise bereits entfernt", err)

    def test_target_check_and_legacy_loader_reject_before_pin_and_marker(self):
        digest = self.write(SINGLE)
        self.pin = self.fail
        for args in ((CHECK, EXPECT, digest), (*PORT, EXPECT, digest), PORT):
            with self.subTest(args=args), patch.object(Runtime, "confirms_words", return_value=1):
                self.assertIn("Nullabbild", self.reject(*args))
                self.assertFalse(self.marker.exists())

    def test_legacy_loader_binds_program_and_stop_before_marker(self):
        self.write(SINGLE)

        def pin(port):
            self.core.set_program("")
            return nullcontext(port)

        self.pin = pin
        code, _, err = self.cli(*PORT, "--enable-outputs")
        self.assertEqual((code, self.openings), (1, []), err)
        self.assertIn("Runner-Ziel", err)
        self.assertFalse(self.marker.exists())

    def test_plain_api_first_poll_and_first_scan_boundaries(self):
        for fault in ("restart", "status", "reply", "switch", "clock", "extra", "signal"):
            with self.subTest(fault=fault):
                core = Runtime((5,))
                bus = FakeBus((5,))
                switch, poll, check = core.set_mode, bus.poll, core.confirms_start
                injected = []

                def change():
                    if not injected:
                        injected.append(True)
                        core._inputs[5] = 1

                def publish(status):
                    if fault == "status" and not bus.calls:
                        change()

                def receive(*args, **kwargs):
                    if fault == "reply" and not bus.calls:
                        change()
                    return poll(*args, **kwargs)

                def mode(name, **kwargs):
                    switch(name, **kwargs)
                    if fault == "switch" and name == "RUN":
                        change()

                def clock():
                    if core.mode == "RUN" and not injected:
                        if fault == "clock":
                            change()
                        elif fault == "extra":
                            injected.append(True)
                            core.scan({5: 0}, now_ns=0)
                    return bus.clock()

                def confirm(*args, **kwargs):
                    ready = check(*args, **kwargs)
                    if fault == "signal" and core.mode == "RUN":
                        injected.append(True)
                    return ready

                if fault == "restart":
                    switch("STOP")
                    switch("RUN")
                    injected.append(True)
                core.set_mode, core.confirms_start, bus.poll = mode, confirm, receive
                code, msg = dp.run(bus, core, (5,), 1, enable_outputs=True, publish=publish,
                                   stop_requested=lambda: fault == "signal" and bool(injected),
                                   clock=clock, pause=bus.pause)
                self.assertEqual(injected, [True])
                self.assertEqual((code, core.mode, core._scan_seq), (1, "STOP", int(fault == "extra")), msg)
                self.assertEqual(bus.null_start, int(fault not in ("restart", "status")))
                self.assertTrue(bus.calls and all(q == {5: 0} for _, q in bus.calls))

    @unittest.skipUnless(rust_scan.LIBRARY.is_file(), "Optionalen Rust-Kern zuerst lokal bauen.")
    def test_native_bound_before_open_and_after_driver(self):
        digest = self.write(LARGE)
        for expected in ((), (EXPECT, digest)):
            for stage in ("before_open", "after_open"):
                with self.subTest(expected=bool(expected), stage=stage):
                    self.before_open = self.after_open = None
                    self.openings.clear()

                    def damage():
                        self.assertTrue(self.core.native_scan_bound)
                        self.core._outputs[6] = 1

                    setattr(self, stage, damage)
                    code, out, err = self.cli(*PORT, *expected, "--shadow", "--rust-scan")
                    self.assertEqual((code, self.core._scan_seq), (1, 0), err)
                    self.assertIn("Nullabbild", err)
                    self.assertNotIn("berechnet=", out)
                    self.assertEqual(len(self.openings), int(stage == "after_open"))
                    if self.bus is not None:
                        self.assertEqual(self.bus.null_start, 0)
                        self.assertTrue(all(not any(q.values()) for _, q in self.bus.calls))
                    self.assertTrue(self.marker.is_file())
                    self.marker.unlink()  # Nur die eigene temporäre Testsperre.

    def test_abort_callback_cannot_change_start_image_or_expire_first_round(self):
        for fault in ("iw", "time"):
            with self.subTest(fault=fault):
                core, bus = Runtime((5,)), FakeBus((5,))
                check = core.confirms_start
                checked, injected = [], []

                def proof(*args, **kwargs):
                    result = check(*args, **kwargs)
                    if core.mode == "RUN":
                        checked.append(True)
                    return result

                def cancel():
                    if checked and not injected:
                        injected.append(True)
                        if fault == "iw":
                            core.set_input(5, 0, True)
                        else:
                            bus.now += dp.INPUT_TIMEOUT
                    return False

                core.confirms_start = proof
                code, msg = dp.run(bus, core, (5,), 1, enable_outputs=True, stop_requested=cancel,
                                   clock=bus.clock, pause=bus.pause)
                self.assertEqual(injected, [True])
                self.assertEqual((code, core._scan_seq, bus.null_start, core.mode), (1, 0, 1, "STOP"), msg)
                self.assertTrue(all(q == {5: 0} for _, q in bus.calls))

    def test_null_mode_never_evaluates_after_late_run(self):
        for previous_run in (False, True):
            with self.subTest(previous_run=previous_run):
                core, bus = Runtime((5,)), FakeBus((5,))
                target = None
                if previous_run:
                    core.set_mode("RUN")  # Direkter Aufruf ohne Auswertung.
                else:
                    target = dp._Target.capture(core)
                injected = []
                reads = []

                def clock():
                    if len(bus.calls) == 2:
                        reads.append(core.mode)
                    # Zweite Abfrage nach der Antwort: direkt vor dem Scan.
                    if (not injected and bus.null_start is None
                            and (core.stop_generation if previous_run else len(reads) == 2)):
                        core.set_mode("RUN")
                        injected.append(True)
                    return bus.clock()

                code, msg = dp.run(bus, core, (5,), 1, clock=clock, pause=bus.pause, expected_target=target)
                self.assertEqual(injected, [True])
                self.assertEqual((code, core._scan_seq, core.mode), (1, 0, "STOP"), msg)
                self.assertEqual(bus.null_start, 1 if previous_run else 2)
                self.assertTrue(all(q == {5: 0} for _, q in bus.calls))

    def test_partial_round_cannot_hide_a_changed_start_image(self):
        for shadow in (None, dp.ShadowTrace()):
            core, bus = Runtime((5, 6)), FakeBus()
            poll = bus.poll

            def receive(*args, **kwargs):
                if bus.null_start is None:
                    core.set_input(5, 0, not bus.calls)
                return poll(*args, **kwargs)

            bus.poll = receive
            code, msg = dp.run(bus, core, (5, 6), 1, enable_outputs=shadow is None, shadow=shadow,
                               clock=bus.clock, pause=bus.pause)
            self.assertEqual((code, core._scan_seq, bus.null_start, core.mode), (1, 0, 1, "STOP"), msg)
            self.assertTrue(all(q == {5: 0, 6: 0} for _, q in bus.calls))
            if shadow is not None:
                self.assertEqual(shadow.count, 0)

    def test_replaced_ram_or_signal_at_opening_boundary(self):
        digest = self.write(SINGLE)
        for stage in ("signal", "stop", "text"):
            def change():
                if stage == "signal":
                    self.handlers[signal.SIGTERM](signal.SIGTERM, None)
                elif stage == "stop":
                    self.core.set_mode("STOP")
                else:
                    self.core.set_program("")
            self.before_open = change
            code, _, err = self.cli(*PORT, EXPECT, digest)
            self.assertEqual((code, self.openings), (1, []), err)
            self.assertIn("Abbruchsignal" if stage == "signal" else "vor Laufbeginn", err)
            self.assertTrue(self.marker.exists())
            self.marker.unlink()  # Nur Testfixture.

    def test_changed_after_open_still_stops_and_attempts_zero(self):
        digest = self.write(SINGLE)
        self.after_open = lambda: self.core.set_program("")
        code, _, err = self.cli(*PORT, EXPECT, digest, "--enable-outputs", "--status-file", str(self.status))
        self.assertEqual((code, self.bus.null_start, self.core.mode), (1, 0, "STOP"), err)
        self.assertIn("vor Laufbeginn", err)
        self.assertTrue(self.bus.calls and self.marker.exists())
        self.assertFalse(any(q[5] for _, q in self.bus.calls))
        self.assertNotIn("target_sha256", json.loads(self.status.read_bytes()))

    def test_empty_plan_with_different_text_and_stop_at_mode_change(self):
        for stage in ("empty", "stop"):
            addresses, core = dp.decode_project(dp.canonical_json(dict(SINGLE, program="")))
            target = dp._Target.capture(core)
            bus = FakeBus(addresses)
            modes = []
            switch = core.set_mode

            def mode(name, **kwargs):
                if name == "RUN":
                    switch("STOP")
                switch(name, **kwargs)
                modes.append(core.mode)

            def clock():
                if stage == "empty" and not core.program_text:
                    core.set_program("(* neu *)")
                return bus.clock()

            core.set_mode = mode
            code, msg = dp.run(bus, core, addresses, 1, enable_outputs=True, expected_target=target,
                               clock=clock, pause=bus.pause)
            self.assertEqual((code, modes), (1, ["STOP"]), msg)
            self.assertIn("Zieltext" if stage == "empty" else "STOP vor dem RUN", msg)
            self.assertFalse(any(q[5] for _, q in bus.calls))

    def test_port_link_change_after_pinning_and_regular_file_rejected(self):
        digest = self.write(SINGLE)
        a, b, link = (self.folder / n for n in ("A", "B", "port"))
        a.touch()
        b.touch()
        link.symlink_to(a)
        self.pin = dp._pinned_port
        args = ("--port", str(link), EXPECT, digest)
        self.assertEqual(self.cli(*args)[0], 1)
        self.assertFalse(self.marker.exists() or self.openings)
        sync = os.fsync

        def change(fd):
            sync(fd)
            link.unlink()
            link.symlink_to(b)

        # Kein Gerät: nur die Typprüfung der leeren Testdatei ersetzen.
        with patch("sentinel.profibus.live_wire.stat.S_ISCHR", return_value=True), patch.object(os, "fsync", change):
            code, _, err = self.cli(*args)
        self.assertEqual((code, self.openings, link.resolve()), (0, [a], b), err)

    def test_status_parent_switch_before_and_during_replace(self):
        digest = self.write(SINGLE)
        original = self.path.read_bytes()
        parent = self.folder / "status"
        for stage in ("sync", "replace"):
            parent.mkdir()
            old = self.folder / stage
            hook = getattr(os, "fsync" if stage == "sync" else "replace")

            def switch(*a):
                if not parent.is_symlink():
                    parent.rename(old)
                    parent.symlink_to(self.folder)
                return hook(*a)

            with patch.object(os, hook.__name__, switch):
                code, _, err = self.cli(*PORT, EXPECT, digest, "--status-file", str(parent / self.path.name))
            self.assertEqual((code, self.openings), (1, []), err)
            self.assertIn("Ordner der Statusdatei geändert", err)
            self.assertIn("DP-Runner bleibt gesperrt", err)
            self.assertEqual(self.path.read_bytes(), original)
            self.assertTrue(self.marker.exists())
            self.assertEqual((old / self.path.name).exists(), stage == "replace")
            self.marker.unlink()
            parent.unlink()

    @unittest.skipUnless(rust_scan.LIBRARY.is_file(), "Optionalen Rust-Kern zuerst lokal bauen.")
    def test_native_and_python_same_target_after_binding(self):
        digest = self.write(LARGE)
        for flags in ((), ("--rust-scan",)):
            code, out, err = self.cli(*PORT, EXPECT, digest, "--shadow", "--status-file", str(self.status), *flags)
            self.assertEqual((code, self.core.mode), (0, "STOP"), err)
            self.assertEqual("Scankern für den Prüfbetrieb: Rust" in out, bool(flags))
            self.assertEqual(json.loads(self.status.read_bytes())["target_sha256"], digest)
            self.assertFalse(any(any(q.values()) for _, q in self.bus.calls))
        with patch.object(Runtime, "enable_rust_scan", side_effect=lambda *a, **kw: self.core.set_program("")):
            code, _, err = self.cli(*PORT, EXPECT, digest, "--shadow", "--rust-scan")
        self.assertEqual((code, len(self.openings)), (1, 2))
        self.assertIn("vor Laufbeginn", err)
        self.assertFalse(self.marker.exists())
