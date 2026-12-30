"""Echter pyprofibus-Codec und Rust am Speichertreiber, kein serieller Anschluss."""

from contextlib import nullcontext, redirect_stdout, redirect_stderr
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import dp_inputs as cli
import dp_shadow
from sentinel.native.rust_scan import LIBRARY
from sentinel.profibus import live_wire


def sd2(body):
    return bytes((104, len(body), len(body), 104)) + body + bytes((sum(body) % 256, 22))


class InputBus:
    def __init__(self):
        self.now = 0
        self.rx = b""
        self.sent = []
        self.dx = 0
        self.closed = self.stop = self.ready = False
        self.last_dx = None
        self.modify = lambda packet: packet
        self.timeout = {1, 2, 3}
        self.fc = {1: 109, 2: 109, 3: 109}

    @property
    def in_waiting(self):
        return len(self.rx)

    def close(self):
        self.closed = True

    def read(self, size):
        self.now += 5_000_000
        result, self.rx = self.rx[:size], self.rx[size:]
        return result

    def write(self, raw):
        assert type(raw) is bytes and not self.closed and not self.rx
        assert not self.stop
        if self.last_dx is not None and self.now - self.last_dx >= 1_000_000_000 and self.ready:
            self.ready = False
            self.fc[3] = 109
        self.sent.append(raw)
        addr = raw[1] if raw[0] == 16 else raw[4] - 128
        fc = self.fc[addr]
        base = bytes((128 + addr, 128, fc))
        if raw == sd2(base + b"\x3c\x3e"):
            if len(self.sent) in self.timeout:
                return len(raw)
            status = (0, 12, 0, 0) if self.ready else (2, 5, 0, 255)
            reply = sd2(bytes((128, 128 + addr, 8, 62, 60, *status, 0, 21 if addr == 3 else 23)))
        else:
            assert addr == 3
            if raw == sd2(base + bytes.fromhex("3d 3e 88 64 01 1e 00 15") + bytes(6)):
                assert len(self.sent) == 22
                reply = b"\xe5"
            elif raw == sd2(base + bytes.fromhex("3e 3e 00 13")):
                assert len(self.sent) == 23
                self.ready = True
                reply = b"\xe5"
            else:
                assert raw == bytes((16, 3, 0, fc, 3 + fc, 22)) and self.ready
                self.dx += 1
                self.last_dx = self.now
                value = 0x80000001 if self.dx == 4 else 0
                reply = sd2(bytes((0, 3, 8)) + value.to_bytes(4, "little"))
        self.fc[addr] = 93 if fc in (109, 125) else 125
        self.rx = self.modify(reply)
        return len(raw)


class InputCLI(unittest.TestCase):
    def invoke(self, args, answer="", tty=True):
        output = StringIO()
        output.isatty = lambda: tty
        with redirect_stdout(output), redirect_stderr(output), patch.object(cli.sys, "stdin", output), \
                patch.object(cli.secrets, "token_hex", return_value="11223344"), \
                patch("builtins.input", return_value=answer), patch.object(cli, "_run") as run:
            try:
                code = cli.main(args)
            except SystemExit as exc:
                code = exc.code
            return code, output.getvalue(), run.call_count

    def test_explicit_gate(self):
        args = ["--port", "/virtual"]
        yes = "EINGANG M0 DIAG123 PRM3 CFG3 I32 WD 11223344"
        self.assertEqual(self.invoke([])[::2], (0, 0))
        self.assertEqual(self.invoke(args, yes)[::2], (0, 1))
        for options, answer, tty in ((args, "ja", True), (args, yes, False),
                                     (args * 2, yes, True), (["--port", "relative"], yes, True)):
            code, _, starts = self.invoke(options, answer, tty)
            self.assertNotEqual(code, 0)
            self.assertEqual(starts, 0)


@unittest.skipUnless(LIBRARY.is_file(), "Rust-Bibliothek für Eingangsprüfung erforderlich")
class InputTests(unittest.TestCase):
    def setUp(self):
        try:
            import serial
            from pyprofibus import dp, fdl
        except ModuleNotFoundError as exc:
            self.skipTest(str(exc))
        self.bus = InputBus()
        self.modules = dp, fdl
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for obj, attr, value in ((cli, "_ROOT", self.root),
                                 (cli, "_pinned_port", lambda port: nullcontext("virtual")),
                                 (serial, "Serial", lambda *a, **k: self.bus),
                                 (cli, "monotonic_ns", lambda: self.bus.now),
                                 (live_wire, "monotonic", lambda: self.bus.now / 1e9)):
            mock = patch.object(obj, attr, value)
            mock.start()
            self.addCleanup(mock.stop)

    def link(self):
        link = cli._InputLink("virtual", lambda: self.bus.stop)
        link._dp, link._fdl = self.modules
        link._serial = self.bus
        return link

    def test_full_codec_and_clean_restart(self):
        for timeout in ({1, 2, 3}, set()):
            self.bus = InputBus()
            self.bus.timeout = timeout
            lines = cli._run("/virtual")
            self.assertIn("Eingangsbilder: 256", lines[0])
            self.assertIn("S3.I31 0→1", lines[3])
            self.assertIn("S3.I0 1→0", lines[4])
            self.assertTrue(self.bus.closed)
            self.assertEqual((len(self.bus.sent), self.bus.dx), (289, 258))
            self.assertEqual([raw[4] - 128 for raw in self.bus.sent[:21]], [1, 2, 3] * 7)
            self.assertFalse((self.root / cli._MARKER).exists())

    def test_bad_reply_and_stop_no_followup(self):
        for n in (1, 16, 21, 22, 23, 24, 25, 26, 27, 282, 283, 289):
            for stop in (False, True):
                with self.subTest(n=n, stop=stop):
                    self.bus = InputBus()
                    self.bus.timeout.clear()

                    def corrupt(reply):
                        if len(self.bus.sent) == n:
                            if stop:
                                self.bus.stop = True
                            else:
                                return reply * 2
                        return reply

                    self.bus.modify = corrupt
                    link = self.link()
                    with self.assertRaises(cli._Stop if stop else cli.WireError):
                        link.capture()
                    with self.assertRaises(cli.WireError):
                        link.capture()
                    self.assertEqual(len(self.bus.sent), n)

    def test_control_timeouts_and_watchdog_required(self):
        for n in (16, 21, 24, 288, 289):
            self.bus = InputBus()
            self.bus.timeout.add(n)
            with self.assertRaises(cli.WireError):
                self.link().capture()
            self.assertEqual(len(self.bus.sent), n)
        for n, status in ((1, "02 05 00 FF 00 15"), (18, "02 05 00 04 00 15"),
                          (24, "00 04 00 00 00 15"), (283, "00 0C 00 00 00 15")):
            self.bus = InputBus()
            self.bus.timeout.clear()
            self.bus.modify = lambda r: sd2(r[4:9] + bytes.fromhex(status)) if len(self.bus.sent) == n else r
            with self.assertRaises(cli.WireError):
                self.link().capture()
            self.assertEqual(len(self.bus.sent), n)

    def test_deadline_and_stop_after_encoding(self):
        for wait in (299_999_999, 300_000_000):
            self.bus = InputBus()
            link = self.link()
            sample = link._sample

            def delay():
                before = self.bus.now
                word = sample()
                if len(self.bus.sent) == 27:
                    self.bus.now = before + wait
                return word

            link._sample = delay
            if wait < 300_000_000:
                self.assertEqual(len(link.capture()), 256)
            else:
                with self.assertRaisesRegex(cli.WireError, "Zeitgrenze"):
                    link.capture()
                self.assertEqual(len(self.bus.sent), 27)
        for checker, count in ((dp_shadow._SetupRequest, 21), (cli._ZeroDX, 24)):
            self.bus = InputBus()
            original = checker.accepts

            def interrupt(request, raw):
                accepted = original(request, raw)
                self.bus.stop = True
                return accepted

            with patch.object(checker, "accepts", interrupt), self.assertRaises(cli._Stop):
                self.link().capture()
            self.assertEqual(len(self.bus.sent), count)

    def test_missing_rust_or_incomplete_dx_never_falls_back(self):
        with patch.object(cli, "RustDXInput", side_effect=ValueError("Rust fehlt")), \
                self.assertRaisesRegex(ValueError, "Rust fehlt"):
            self.link()
        self.assertEqual(self.bus.sent, [])
        for raw in (b"", sd2(bytes((0, 3, 8, 1, 0))), sd2(bytes((0, 2, 8, 0, 0, 0, 0)))):
            self.bus = InputBus()
            self.bus.modify = lambda reply: raw if len(self.bus.sent) == 27 else reply
            with self.assertRaises(cli.WireError):
                self.link().capture()
            self.assertEqual(len(self.bus.sent), 27)

    def test_failure_leaves_restart_marker(self):
        self.bus.timeout.add(18)
        with self.assertRaises(cli.WireError):
            cli._run("/virtual")
        self.assertTrue(self.bus.closed)
        self.assertTrue((self.root / cli._MARKER).exists())
        with self.assertRaises(cli.WireError):
            cli._run("/virtual")
        self.assertEqual(len(self.bus.sent), 18)
