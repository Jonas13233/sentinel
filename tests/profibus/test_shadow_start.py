"""Startnachweise des Nullversuchs. Nur temporäre Sperren und Speichertransport."""

from contextlib import nullcontext
import os
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import dp_shadow as cli
from sentinel.native.rust_scan import LIBRARY, RustScan
from tests.profibus.test_dp_profile import encode
from tests.profibus.test_shadow_stop import attempt


class StartProof(unittest.TestCase):
    def test_bad_image_before_prompt(self):
        for fault in ("iw", "qw", "input-only", "missing", "extra", "type", "scan", "stop-tick",
                      "clock", "observation", "error", "ended", "run", "truthy", "exception"):
            with self.subTest(fault=fault), attempt(terminal=True) as case:
                scan = cli.ProfileScan(encode())
                core = scan._core
                if fault == "iw":
                    core._inputs[3] = 1 << 31
                elif fault == "qw":
                    core._outputs[1] = 1
                elif fault == "input-only":
                    core._outputs[3] = 1
                elif fault == "missing":
                    del core._inputs[2]
                elif fault == "extra":
                    core._outputs[4] = 0
                elif fault == "type":
                    core._inputs[2] = False
                elif fault == "scan":
                    core._scan_seq = 1
                elif fault == "stop-tick":
                    core.scan({1: 0, 2: 0, 3: 0}, now_ns=0)
                elif fault == "clock":
                    core._last_scan_ns = 0
                elif fault == "observation":
                    core._observation = ()
                elif fault == "error":
                    core._scan_error = "intern"
                elif fault == "ended":
                    scan._ended = True
                elif fault == "run":
                    core.set_mode("RUN")
                elif fault == "truthy":
                    scan.ready_at_zero = lambda: 1
                else:
                    scan.ready_at_zero = Mock(side_effect=RuntimeError("intern"))
                with patch.object(cli, "ProfileScan", return_value=scan), patch.object(cli, "_run") as worker:
                    code, out, err, asks, pins = case.invoke()
                worker.assert_not_called()
                self.assertEqual((code, asks, pins), (1, 0, 0), err)
                self.assertIn("Start-Nullabbild", err)
                self.assertNotIn("intern", out + err)
                self.assertFalse(case.lock.exists())
                self.assertEqual(core.mode, "STOP")
                self.assertFalse(case.bus.requests)

    def test_confirmation_does_not_authorize_later_stop_or_corrupt_image(self):
        for fault in ("stop", "iw", "qw", "tick"):
            with self.subTest(fault=fault), attempt(terminal=True) as case:
                scan = cli.ProfileScan(encode())

                def change():
                    if fault == "stop":
                        scan.stop()
                    elif fault == "iw":
                        scan._core._inputs[3] = 1
                    elif fault == "qw":
                        scan._core._outputs[3] = 1
                    else:
                        scan._core.scan({1: 0, 2: 0, 3: 0}, now_ns=0)

                with patch.object(cli, "ProfileScan", return_value=scan), patch.object(scan, "evaluate") as run:
                    code, out, err, asks, pins = case.invoke(after_confirm=change)
                self.assertEqual((code, asks, pins), (1, 1, 0), err)
                self.assertIn("Start-Nullabbild", err)
                self.assertNotIn("SENTINEL-MISCHLAUF", out + err)
                self.assertFalse(case.lock.exists())
                self.assertFalse(case.bus.requests)
                run.assert_not_called()

    def test_file_rejected_before_confirmation(self):
        from tests.profibus import test_shadow_lock

        case = test_shadow_lock.RestartTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        path = case.root / "plan.json"
        path.write_bytes(encode())
        scan = cli.ProfileScan(encode())
        scan._core._outputs[3] = 1
        with patch.object(cli, "ProfileScan", return_value=scan):
            code, out, err, asks, pins = case.invoke(path, [str(path)])
        self.assertEqual((code, asks, pins), (1, 0, 0), err)
        self.assertIn("Start-Nullabbild", err)
        self.assertNotIn("SENTINEL-MISCHLAUF", out)
        self.assertFalse(case.marker.exists())

    def test_worker_checks_again_after_last_terminal_poll(self):
        with attempt(terminal=True) as case:
            scan = cli.ProfileScan(encode())
            polls = []

            def read(timeout):
                if timeout == 0:
                    polls.append(timeout)
                    if len(polls) == 2:
                        scan._core._inputs[3] = 1
                return None

            case.terminal.read.side_effect = read
            with patch.object(cli, "ProfileScan", return_value=scan):
                code, _, err, asks, pins = case.invoke()
            self.assertGreaterEqual(len(polls), 2)
            self.assertEqual((code, asks, pins), (1, 1, 0), err)
            self.assertIn("Start-Nullabbild", err)
            self.assertFalse(case.lock.exists())

    def test_before_and_during_initial_silence(self):
        for fault in ("trace", "quiet"):
            with self.subTest(fault=fault), attempt() as case:
                claim = cli._RunTrace.claim
                read = case.bus.read

                def prepare(trace):
                    claim(trace)
                    if fault == "trace":
                        case.core._inputs[3] = 1

                def receive(size):
                    if fault == "quiet":
                        case.core._outputs[3] = 1
                    return read(size)

                with (patch.object(cli._RunTrace, "claim", prepare),
                      patch.object(case.bus, "read", side_effect=receive) as reads):
                    code, _, err = case.confirmed()
                self.assertEqual(code, 1, err)
                self.assertIn("Start-Nullabbild", err)
                self.assertEqual(reads.called, fault == "quiet")
                self.assertTrue(case.scan.stopped_at_zero(0, scans=0))
                self.assertFalse(case.bus.requests)
                self.assertTrue(case.bus.closed and case.lock.is_file())

    def test_changed_link_at_driver_lookup(self):
        with attempt(terminal=True) as case:
            scan = cli.ProfileScan(encode())
            link = cli._ShadowLink("synthetic", scan)
            opened = Mock(side_effect=AssertionError)

            class Driver:
                @property
                def Serial(self):
                    link._scan = cli.ProfileScan(encode())
                    return opened

            modules = {"serial": Driver(), "pyprofibus": SimpleNamespace(dp=None, fdl=None)}
            with (patch.dict(sys.modules, modules), patch.object(cli, "_ShadowLink", return_value=link),
                  patch.object(cli, "_pinned_port", return_value=nullcontext("synthetic")),
                  patch.object(cli.signal, "signal"), self.assertRaisesRegex(cli.WireError, "ersetzt")):
                cli._run("/synthetic", scan, 1)
            opened.assert_not_called()
            self.assertTrue(case.lock.is_file())

    def test_after_companion_before_arm(self):
        from sentinel.profibus.shadow_timer import ShadowTimer
        from tests.profibus.test_shadow_timer import options

        with attempt(terminal=True) as case:
            ready = ShadowTimer.ready

            def change(job, scan, rounds):
                ready(job, scan, rounds)
                if case.handlers:
                    case.arrived.set()
                    scan._core._inputs[2] = 1

            with patch.object(ShadowTimer, "ready", change):
                code, out, err, asks, pins = case.invoke(**options(case.path.parent))
            self.assertEqual((code, asks, pins), (1, 1, 0), err)
            self.assertIn("Start-Nullabbild", err)
            self.assertNotIn("TP #", out)
            self.assertFalse(case.lock.exists())

    def test_after_marker_before_path(self):
        with attempt() as case:
            scan = cli.ProfileScan(encode())
            sync = os.fsync

            def change(fd):
                sync(fd)
                scan._core._outputs[2] = 1

            with (patch.object(os, "fsync", change), patch.object(cli, "_pinned_port") as pin,
                  self.assertRaisesRegex(cli.WireError, "Start-Nullabbild")):
                cli._run("/synthetic", scan, 1)
            pin.assert_not_called()
            self.assertTrue(case.lock.is_file())
            self.assertFalse(case.bus.requests)

    def before_open(self, backend=None):
        for fault in ("path", "lookup", "stop-in-proof", "signal-in-proof", "tick"):
            with self.subTest(fault=fault), attempt(terminal=True) as case:
                scan = cli.ProfileScan(encode(), rust_backend=backend)
                self.assertIs(scan.native_inputs, backend is not None)
                opened = Mock(side_effect=AssertionError)
                handlers = {}
                reached = []

                def pin(port):
                    reached.append("path")
                    if fault == "path":
                        scan.stop()
                    return nullcontext("synthetic")

                class Driver:
                    @property
                    def Serial(self):
                        reached.append("lookup")
                        if fault == "lookup":
                            scan._core._inputs[3] = 1
                        elif fault == "tick":
                            scan._core.scan({1: 0, 2: 0, 3: 0}, now_ns=0)
                        else:
                            original = scan._core.confirms_words

                            def interrupt(**expected):
                                ok = original(**expected)
                                reached.append("proof")
                                if fault == "signal-in-proof":
                                    handlers[cli.signal.SIGTERM](15, None)
                                else:
                                    scan.stop()
                                return ok

                            scan._core.confirms_words = interrupt
                        return opened

                modules = {"serial": Driver(), "pyprofibus": SimpleNamespace(dp=None, fdl=None)}
                error = cli._Stop if fault == "signal-in-proof" else cli.WireError
                with (patch.dict(sys.modules, modules), patch.object(cli, "_pinned_port", pin),
                      patch.object(cli.signal, "signal", side_effect=lambda sig, fn: handlers.__setitem__(sig, fn)),
                      self.assertRaises(error)):
                    cli._run("/synthetic", scan, 1)
                expected = ["path"] if fault == "path" else ["path", "lookup"]
                if fault.endswith("-in-proof"):
                    expected.append("proof")
                self.assertEqual(reached, expected)
                opened.assert_not_called()
                self.assertTrue(case.lock.is_file())

    def test_real_open_boundary_with_synthetic_driver(self):
        self.before_open()

    @unittest.skipUnless(LIBRARY.is_file(), "Rust-Bibliothek lokal bauen")
    def test_native_open_boundary(self):
        self.before_open(RustScan(force=True))

    def test_bad_image_on_open_closes_without_request(self):
        for fault in ("iw", "qw", "replacement"):
            with self.subTest(fault=fault), attempt() as case:
                bind = case.bus.bind

                def change(link):
                    bind(link)
                    if fault == "replacement":
                        link._scan = cli.ProfileScan(encode())
                    elif fault == "iw":
                        case.core._inputs[1] = 1
                    else:
                        case.core._outputs[3] = 1
                    return link

                case.bus.bind = change
                code, out, err = case.confirmed()
                self.assertEqual((code, case.bus.dx), (1, 0), err)
                self.assertFalse(case.bus.requests)
                self.assertTrue(case.lock.is_file())
                self.assertNotIn("SENTINEL-MISCHLAUF", out)
