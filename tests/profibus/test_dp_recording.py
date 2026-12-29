"""Aufzeichnung ausschließlich mit synthetischen SD2-Antworten und temporären Zielen."""

from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import dp_identify as cli
from sentinel.profibus.dp_recording import Recording, RustBlocks
from sentinel.native.rust_scan import LIBRARY
from tests.profibus import test_dp_identify as fixture
from tests.profibus.test_dp_profile import encode
from tests.native.test_rust_fdl import FrameBus, packet


PORT = ["--port", "/synthetic"]
YES = "DIAGNOSE M0 S1 S2 S3 DPDIAG 11223344"
STANDARD = bytes.fromhex("00 04 00 FF 00 17")
EXTENDED = bytes.fromhex("08 04 00 00 00 15 42 02 81 5F 21")


class Diagnostics(FrameBus):
    def __init__(self, replies=None):
        super().__init__()
        self.replies = replies or {}
        self.starts = []

    def alter(self):
        req = self.pending
        i = len(self.requests)
        if i in self.replies:
            du = self.replies[i]
            if du is None:
                self.rx = b""
            else:
                self.rx, self.frame = packet(du, master=req.master, station=req.da, dae=b">", sae=b"<")

    def clock(self):
        self.starts.append((len(self.requests), round(self.now * 1e9)))
        return self.starts[-1][1]

    def diag(self, frame):
        result = super().diag(frame)
        result.identNumber = int.from_bytes(frame.du[4:6], "big")
        return result


@unittest.skipUnless(LIBRARY.is_file(), "Rust-Bibliothek für Aufzeichnung erforderlich")
class Capture(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dest = Path(folder.name)
        self.path = self.dest / "typabgleich.dpdiag"
        self.case = fixture.IdentifyTests()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)

    def invoke(self, bus, args=(), *, answer=YES, raw=None, clock=None, save=True):
        self.case.medium = bus
        options = [*PORT, *args, *(["--dpdiag", str(self.dest)] if save else [])]
        with patch("sentinel.profibus.dp_recording.monotonic_ns", side_effect=clock or bus.clock):
            return self.case.invoke(options, tty=True, answer=answer, raw=raw)

    def test_exact_bytes_two_real_starts_and_no_additional_requests(self):
        for flags in ([], ["--rust-fdl", "--rust-diag-request", "--rust-diagnosis"]):
            control = Diagnostics()
            result = self.invoke(control, flags, answer=YES.replace(" DPDIAG", ""), save=False)
            self.assertEqual((result[0], control.starts), (0, []))
            self.assertFalse(self.path.exists())
            bus = Diagnostics({3: EXTENDED})
            code, out, err, pins, _ = self.invoke(bus, flags)
            self.assertEqual((code, pins), (0, 1), err)
            self.assertEqual(bus.diag_frames, control.diag_frames)
            self.assertEqual([(req.kind, req.da) for req in bus.requests],
                             [("diag", a) for a in (1, 2, 3)] * 2)
            self.assertTrue(bus.closed)
            self.assertEqual([n for n, _ in bus.starts], [0, 3])
            ms = (bus.starts[1][1] - bus.starts[0][1]) // 1_000_000
            data = self.path.read_bytes()
            self.assertEqual(data.decode().splitlines()[2:], [
                "AT 0", "1 RX 00 04 00 FF 00 17", "2 RX 00 04 00 FF 00 17",
                "3 RX 08 04 00 00 00 15 42 02 81 5F 21", f"AT {ms}",
                "1 RX 00 04 00 FF 00 17", "2 RX 00 04 00 FF 00 17", "3 RX 00 04 00 FF 00 15"])
            self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
            self.assertIn(sha256(data).hexdigest(), out)
            self.assertIn("S3=080400000015/000400FF0015", out)
            self.path.unlink()

    def test_explicit_option_terminal_and_separate_confirmation_required(self):
        for args in (["--dpdiag", str(self.dest)], ["--replay", "copy", "--dpdiag", str(self.dest)],
                     [*PORT, "--dpdiag", str(self.dest)] * 2, [*PORT, "--dpdiag", "relative"]):
            result = self.case.invoke(args, tty=True, answer=YES)
            self.assertNotEqual(result[0], 0)
            self.assertEqual(result[3:], (0, 0))
        for tty, answer in ((False, YES), (True, YES.replace(" DPDIAG", ""))):
            result = self.case.invoke([*PORT, "--dpdiag", str(self.dest)], tty=tty, answer=answer)
            self.assertNotEqual(result[0], 0)
            self.assertEqual(result[3:], (0, 0))
        self.assertFalse(self.path.exists())

    def test_completed_negative_result_timeout_return_and_change(self):
        bus = Diagnostics({1: None, 2: EXTENDED, 3: None, 6: None})
        code, out, err, _, _ = self.invoke(bus)
        self.assertEqual((code, err), (3, ""))
        self.assertIn("Nur eine passende Beobachtung", out)
        self.assertIn("Wechselnde Identnummer", out)
        self.assertIn("Keine Antwort", out)
        self.assertIn("S1=-/000400FF0017 S2=080400000015/000400FF0017 S3=-/-", out)
        lines = self.path.read_text().splitlines()
        self.assertEqual(lines[3:6], ["1 TIMEOUT", "2 RX 08 04 00 00 00 15 42 02 81 5F 21", "3 TIMEOUT"])
        self.assertEqual(lines[-3:], ["1 RX 00 04 00 FF 00 17", "2 RX 00 04 00 FF 00 17", "3 TIMEOUT"])
        self.assertNotIn("MAP", self.path.read_text())

    def test_millisecond_boundaries_no_synthetic_increment(self):
        for delta, expected in ((-1, None), (0, None), (999999, None), (1999999, 1),
                                (86400000999999, 86400000), (86400001000000, None)):
            bus = Diagnostics()
            start = (1 << 60) + 999999
            result = self.invoke(bus, clock=[start, start + delta])
            if expected is None:
                self.assertEqual((result[0], len(bus.requests), self.path.exists()), (1, 3, False))
            else:
                self.assertEqual(result[0], 0, result[2])
                self.assertEqual(self.path.read_text().splitlines()[6], f"AT {expected}")
                self.path.unlink()
        for bad in (-1, True, 0.0, None):
            bus = Diagnostics()
            self.assertEqual(self.invoke(bus, clock=[bad])[0], 1)
            self.assertEqual(len(bus.requests), 0)

    def test_no_partial_data_on_last_foreign_ambiguous_or_decoder_error(self):
        for fault in ("owner", "locked", "fcs", "double", "du", "dp", "stop", "close"):
            class Fault(Diagnostics):
                def alter(self):
                    super().alter()
                    if len(self.requests) == 6:
                        if fault == "fcs":
                            self.rx = self.rx[:-2] + bytes((self.rx[-2] ^ 1, 22))
                        if fault == "du":
                            self.frame.du[-1] ^= 1
                        if fault == "double":
                            self.rx *= 2
                        if fault == "locked":
                            self.locked = True

                def diag(self, frame):
                    result = super().diag(frame)
                    if len(self.requests) == 6:
                        if fault == "stop":
                            raise cli._Stop()
                        if fault == "dp":
                            result.identNumber += 1
                    return result

                def close(self):
                    super().close()
                    if fault == "close":
                        raise OSError("close")

            bus = Fault({6: bytes.fromhex("00 04 00 05 00 15") if fault == "owner" else EXTENDED})
            code, out, err, _, _ = self.invoke(bus)
            self.assertEqual((code, len(bus.requests), bus.closed), (1, 6, True), (fault, err))
            self.assertNotIn("SENTINEL-MISCHDIAG", out)
            self.assertFalse(self.path.exists())

    def test_stop_during_start_timestamp_or_after_closing(self):
        for phase in ("begin", "close", "restore"):
            handlers = {}

            def stop():
                handlers[cli.signal.SIGTERM](cli.signal.SIGTERM, None)

            def handler(sig, new):
                if phase == "restore" and new is None and sig == cli.signal.SIGTERM:
                    stop()
                handlers[sig] = new

            class Cancel(Diagnostics):
                def clock(self):
                    if phase == "begin" and self.starts:
                        stop()
                    return super().clock()

                def close(self):
                    super().close()
                    if phase == "close":
                        stop()

            bus = Cancel()
            # invoke() ersetzt signal.signal durch ein Mock. Die Handler direkt
            # beim Start von _probe abfangen, nicht erst beim Öffnen.
            probe = cli._probe

            def intercept(*args, **kwargs):
                cli.signal.signal.side_effect = handler
                return probe(*args, **kwargs)

            with patch.object(cli, "_probe", intercept):
                code, out, _, _, _ = self.invoke(bus)
            self.assertEqual((code, len(bus.requests), bus.closed), (1, 3 if phase == "begin" else 6, True))
            self.assertNotIn("SENTINEL-MISCHDIAG", out)
            self.assertFalse(self.path.exists())

    def test_invalid_extension_keeps_type_report_without_fallback_or_file(self):
        for extra in (b"\0", b"\x41", b"\x80\xff", b"\xc0", b"\x42\x01\x02"):
            bus = Diagnostics({6: STANDARD + extra})
            code, out, err, _, _ = self.invoke(bus)
            self.assertEqual((code, len(bus.requests)), (1, 6))
            self.assertIn("SENTINEL-MISCHDIAG", out)
            self.assertIn("Wechselnde Identnummer", out)
            self.assertIn("Diagnoseblock außerhalb", err)
            self.assertFalse(self.path.exists())
            self.assertEqual(self.invoke(Diagnostics({6: STANDARD + extra}), save=False,
                                         answer=YES.replace(" DPDIAG", ""))[0], 1)

    def test_maximum_payload_and_exact_aggregate_budget(self):
        # 32 Adressen × zwei Runden × 256 Bitmapmeldungen = 16384.
        addresses = list(range(32, 0, -1))
        raw = encode(program="S1.Q0 := S2.I0;", stations=[dict(address=a, ident=23) for a in addresses])
        full = STANDARD + b"\x61" + b"\xff" * 32 + b"\x01" * 205
        for overflow in (False, True):
            replies = dict.fromkeys(range(1, 65), full)
            if overflow:
                replies[64] = full[:-2] + b"\x42\x01"
            bus = Diagnostics(replies)
            bus.ident = dict.fromkeys(addresses, 23)
            code, _, err, _, _ = self.invoke(bus, raw=raw, answer="DIAGNOSE M0 " +
                " ".join(f"S{a}" for a in addresses) + " DPDIAG 11223344")
            self.assertEqual(len(bus.requests), 64, err)
            if overflow:
                self.assertEqual(code, 1)
                self.assertIn("16384", err)
                self.assertFalse(self.path.exists())
            else:
                self.assertEqual(code, 0, err)
                data = self.path.read_text()
                self.assertEqual(data.count(full.hex(" ").upper()), 64)
                self.assertEqual([int(line.split()[0]) for line in data.splitlines() if " RX " in line],
                                 addresses * 2)
                self.path.unlink()

    def test_native_missing_bad_count_and_exception_never_retry(self):
        for name in ("RustFDL", "RustBlocks"):
            with patch("sentinel.profibus.dp_recording." + name, side_effect=ValueError("Bibliothek fehlt")):
                self.assertEqual(self.invoke(Diagnostics())[3:], (0, 0))
        for bad in (False, None, -1, 1, 5000, OSError("FFI")):
            blocks = RustBlocks()
            with (patch.object(blocks, "_count", side_effect=[bad]) as count,
                  patch("sentinel.profibus.dp_recording.RustBlocks", return_value=blocks)):
                bus = Diagnostics()
                self.assertEqual(self.invoke(bus)[0], 1)
                self.assertEqual((count.call_count, len(bus.requests), bus.closed), (1, 6, True))
                self.assertFalse(self.path.exists())
        for du in (bytearray(STANDARD), bytes(5), bytes(245)):
            with self.assertRaises(ValueError):
                RustBlocks()(du)

    def test_missing_extra_or_inconsistent_sample_rejected(self):
        original = Recording.observe
        for mode in ("missing", "extra", "wrong", "timeout"):
            def observe(rec, address, data):
                if address == 2:
                    if mode == "missing":
                        return
                    if mode == "extra":
                        original(rec, address, data)
                    data = None if mode == "timeout" else EXTENDED
                original(rec, address, data)
            with patch.object(Recording, "observe", observe):
                result = self.invoke(Diagnostics())
            self.assertEqual(result[0], 1)
            self.assertIn("stimmen nicht überein", result[2])
            self.assertFalse(self.path.exists())

    def test_destination_checks_before_adapter_and_before_publication(self):
        import os

        self.dest.chmod(0o750)
        self.assertEqual(self.invoke(Diagnostics())[3:], (0, 0))
        self.dest.chmod(0o700)
        self.path.write_bytes(b"old")
        self.assertEqual(self.invoke(Diagnostics())[3:], (0, 0))
        self.assertEqual(self.path.read_bytes(), b"old")
        self.path.unlink()
        self.path.symlink_to("missing")
        self.assertEqual(self.invoke(Diagnostics())[3:], (0, 0))
        self.path.unlink()
        opening = os.open

        def unsupported(path, flags, *args, **kwargs):
            if flags & os.O_TMPFILE == os.O_TMPFILE:
                raise OSError("O_TMPFILE")
            return opening(path, flags, *args, **kwargs)

        with patch("os.open", unsupported):
            self.assertEqual(self.invoke(Diagnostics())[3:], (0, 0))
        bus = Diagnostics()
        bus.before_reply = lambda req: self.path.write_bytes(b"late")
        self.assertEqual(self.invoke(bus)[0], 1)
        self.assertEqual(self.path.read_bytes(), b"late")

    def test_displaced_directory_and_late_sync_failure(self):
        import os
        import stat

        sync = os.fsync
        for phase in ("swap", "interrupt"):
            bus = Diagnostics()

            def fail(fd):
                self.assertTrue(bus.closed)
                if phase == "swap":
                    self.dest.rename(self.dest.parent / name)
                    self.dest.mkdir(mode=0o700)
                elif stat.S_ISDIR(os.fstat(fd).st_mode):
                    raise KeyboardInterrupt
                sync(fd)

            name = self.dest.name + "-moved"
            with patch("os.fsync", fail):
                code, out, err, _, _ = self.invoke(bus)
            self.assertEqual(code, 1)
            self.assertNotIn("Aufzeichnung gespeichert", out)
            self.assertIn("nicht bestätigt", err)
            self.assertEqual(self.path.exists(), phase == "interrupt")
            if phase == "swap":
                (self.dest.parent / name).rmdir()
            else:
                self.assertIn("Dauerhaftigkeit", err)

    def test_checked_output_before_confirmation_after_closing_and_after_link(self):
        write = cli.write_line
        for line, requests, exists in (("Zum Bestätigen", 0, False), ("SENTINEL-MISCHDIAG", 6, False),
                                       ("Aufzeichnung gespeichert", 6, True)):
            bus = Diagnostics()

            def broken(stream, text):
                if text.startswith(line):
                    self.assertEqual(bus.closed, requests > 0)
                    with patch.object(stream, "write", return_value=len(text)):
                        return write(stream, text)
                return write(stream, text)

            with patch.object(cli, "write_line", broken):
                result = self.invoke(bus)
            self.assertEqual((result[0], len(bus.requests), self.path.exists()), (1, requests, exists))
            self.assertIn("Unvollständige Konsolenausgabe", result[2])

    def test_synthetic_browser_example_is_exact_export(self):
        examples = (Path(__file__).resolve().parents[2] / "examples")
        bus = Diagnostics({1: None, 3: EXTENDED, 5: bytes.fromhex("00 04 00 FF 00 15")})
        bus.ident = {5: 23, 6: 23, 7: 21}
        result = self.invoke(bus, raw=(examples / "mischprofil.shadow.json").read_bytes(),
                             answer="DIAGNOSE M0 S5 S6 S7 DPDIAG 11223344")
        self.assertEqual((result[0], result[2]), (3, ""))
        self.assertEqual(self.path.read_bytes(), (examples / "typabgleich.dpdiag").read_bytes())

    def test_all_two_byte_extensions_against_reference(self):
        from benchmarks.bench_dp_recording import reference

        blocks = RustBlocks()
        for suffix in range(65536):
            du = STANDARD + suffix.to_bytes(2, "big")
            try:
                want = reference(du)
            except ValueError:
                with self.assertRaises(ValueError):
                    blocks(du)
            else:
                self.assertEqual(blocks(du), want)
