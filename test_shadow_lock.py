"""Wiederanlaufsperre an echten temporären Dateien, keine Geräte- oder Netzwerkzugriffe."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import os
from pathlib import Path
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import dp_shadow as cli
import shadow_lock as lock
from test_dp_profile import encode
from test_dp_shadow import Bus


class RestartTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.marker = self.root / lock._NAME
        state = patch.object(lock, "_ROOT", self.root)
        state.start()
        self.addCleanup(state.stop)

    def test_abort_before_arm_and_duplicate_acquisition(self):
        with self.assertRaises(cli._Stop), lock.restart_lock():
            raise cli._Stop()
        self.assertFalse(self.marker.exists())
        with lock.restart_lock() as arm:
            arm()
            self.assertEqual(self.marker.read_bytes(), b"")
            self.assertEqual(stat.S_IMODE(self.marker.stat().st_mode), 0o600)
            with self.assertRaisesRegex(cli.WireError, "gesperrt"):
                lock.check_available()
            with self.assertRaisesRegex(cli.WireError, "gesperrt"), lock.restart_lock() as concurrent:
                concurrent()
            self.assertTrue(self.marker.is_file())
        self.assertFalse(self.marker.exists())

    def test_no_port_on_missing_insecure_or_redirected_directory(self):
        insecure = self.root / "shared"
        insecure.mkdir()
        insecure.chmod(0o755)
        link = self.root / "link"
        link.symlink_to(self.root)
        for directory in (self.root / "missing", insecure, link):
            with self.subTest(directory=directory), patch.object(lock, "_ROOT", directory):
                with self.assertRaises(cli.WireError):
                    lock.check_available()
                with patch.object(cli, "_pinned_port") as opened, self.assertRaises(cli.WireError):
                    cli._run("/synthetic", cli.ProfileScan(encode()), 1)
                opened.assert_not_called()
        self.assertFalse(self.marker.exists())

    def test_offline_file_and_console_need_no_state_directory(self):
        path = self.root / "plan.json"
        path.write_bytes(encode())
        missing = self.root / "missing"
        script = StringIO(f"pruefen {path}\nende\n")
        with (patch.object(lock, "_ROOT", missing), patch.object(cli.sys, "stdin", script),
              patch.object(lock, "_directory", side_effect=AssertionError),
              patch.object(cli, "_pinned_port", side_effect=AssertionError),
              redirect_stdout(StringIO()) as out):
            self.assertEqual(cli.main([str(path)]), 0)
            self.assertEqual(cli.main(["--console"]), 0)
        self.assertIn("Nur Plananzeige", out.getvalue())
        self.assertFalse(missing.exists())

    def test_pin_and_close_covered_success_allows_new_confirmed_attempt(self):
        path = self.root / "plan.json"
        path.write_bytes(encode())
        for mode in ([str(path)], ["--console"]):
            bus = Bus()

            def close():
                self.assertTrue(self.marker.is_file())
                bus.closed = True

            bus.close = close
            with (patch.object(cli._ShadowLink, "__enter__", lambda link: bus.bind(link)),
                  patch("live_wire.monotonic", lambda: bus.now),
                  patch.object(cli, "monotonic_ns", lambda: round(bus.now * 1e9))):
                code, out, err, asks, opens = self.invoke(path, mode)
            self.assertEqual((code, asks, opens, bus.dx, bus.closed), (0, 1, 1, 15, True), err)
            self.assertIn("SENTINEL-MISCHLAUF", out)
            self.assertFalse(self.marker.exists())

    def test_foreign_entries_including_dangling_symlink_block_without_read(self):
        for make in (lambda: self.marker.symlink_to("missing"), lambda: os.mkfifo(self.marker),
                     lambda: self.marker.write_text("fremd")):
            make()
            original = self.marker.lstat()
            with self.assertRaisesRegex(cli.WireError, "gesperrt"):
                lock.check_available()
            with self.assertRaisesRegex(cli.WireError, "gesperrt"), lock.restart_lock() as arm:
                arm()
            self.assertTrue(os.path.samestat(original, self.marker.lstat()))
            self.marker.unlink()

    def test_sync_failure_before_port_leaves_marker(self):
        for index in (0, 1):
            directory = self.root / str(index)
            directory.mkdir(mode=0o700)
            with (patch.object(lock, "_ROOT", directory),
                  patch.object(os, "fsync", side_effect=[None]*index + [OSError("intern")]),
                  patch.object(cli, "_pinned_port") as opened,
                  self.assertRaisesRegex(cli.WireError, "Kein Adapter geöffnet")):
                cli._run("/synthetic", cli.ProfileScan(encode()), 1)
            opened.assert_not_called()
            self.assertTrue((directory / lock._NAME).is_file())

    def test_marker_replaced_at_close_is_not_removed(self):
        with self.assertRaisesRegex(cli.WireError, "ausgetauscht"), lock.restart_lock() as arm:
            arm()
            self.marker.rename(self.root / "original")
            self.marker.write_text("fremd")
        self.assertEqual(self.marker.read_text(), "fremd")

    def test_unlink_and_final_sync_failures_never_return_success(self):
        with patch.object(os, "unlink", side_effect=OSError("intern")):
            with self.assertRaisesRegex(cli.WireError, "nicht bestätigt"), lock.restart_lock() as arm:
                arm()
        self.assertTrue(self.marker.is_file())
        self.marker.unlink()
        with patch.object(os, "fsync", side_effect=[None, None, OSError("intern")]):
            with self.assertRaisesRegex(cli.WireError, "nicht bestätigt"), lock.restart_lock() as arm:
                arm()
        self.assertFalse(self.marker.exists())

    def test_process_loss_before_pin_blocks_all_active_entry_points_but_not_offline(self):
        # Kein Aufräumen im Kind: Prozess endet anstelle der Pfadauflösung.
        child = """
import os, sys
from pathlib import Path
import dp_shadow as cli
from test_dp_profile import encode
cli.shadow_lock._ROOT = Path(sys.argv[1])
cli._pinned_port = lambda port: os._exit(79)
cli._run("/synthetic", cli.ProfileScan(encode()), 1)
"""
        result = subprocess.run([sys.executable, "-B", "-c", child, str(self.root)],
                                cwd=Path(__file__).resolve().parent, timeout=5)
        self.assertEqual(result.returncode, 79)
        original = self.marker.stat()
        path = self.root / "other.json"
        path.write_bytes(encode(master=9))
        for mode in ([str(path)], ["--console"], ["--console", "--service"]):
            code, out, err, asks, opens = self.invoke(path, mode)
            self.assertEqual((code, asks, opens), (1, 0, 0), err)
            self.assertIn("Mischprofil gesperrt", err)
            self.assertNotIn("SENTINEL-MISCHLAUF", out)
        with redirect_stdout(StringIO()):
            self.assertEqual(cli.main([str(path)]), 0)
        self.assertTrue(os.path.samestat(original, self.marker.stat()))

    def invoke(self, path, mode):
        script = StringIO(f"pruefen {path}\nuebernehmen {'aa'*8}\nnulllauf {'bb'*16}\n")
        out, err = StringIO(), StringIO()
        out.isatty = script.isatty = lambda: True
        with (redirect_stdout(out), redirect_stderr(err), patch.object(cli.sys, "stdin", script),
              patch.object(cli.secrets, "token_hex", side_effect=["aa"*8, "bb"*16, "cc"*8]),
              patch("builtins.input", side_effect=lambda text: text.split(": ", 1)[1].strip()) as ask,
              patch("shadow_service.Terminal") as terminal,
              patch.object(cli, "_pinned_port") as opened):
            terminal.return_value.readline.side_effect = script.readline
            code = cli.main([*mode, "--port", "/synthetic", "--rounds", "1"])
            terminal.return_value.confirm.assert_not_called()
        return code, out.getvalue(), err.getvalue(), ask.call_count, opened.call_count

    def test_missing_shutdown_reply_blocks_reconfirmed_run(self):
        path = self.root / "plan.json"
        path.write_bytes(encode())
        bus = Bus()
        bus.before_reply = lambda req: setattr(bus, "lost", bus.dx >= 9)
        with (patch.object(cli._ShadowLink, "__enter__", lambda link: bus.bind(link)),
              patch("live_wire.monotonic", lambda: bus.now),
              patch.object(cli, "monotonic_ns", lambda: round(bus.now * 1e9))):
            code, out, err, asks, opens = self.invoke(path, [str(path)])
            self.assertEqual((code, asks, opens, bus.dx, bus.closed), (1, 1, 1, 10, True), err)
            self.assertIn("Abschlussfehler", err)
            self.assertNotIn("SENTINEL-MISCHLAUF", out)
        code, _, err, asks, opens = self.invoke(path, ["--console"])
        self.assertEqual((code, asks, opens), (1, 0, 0), err)
        self.assertIn("Mischprofil gesperrt", err)
