"""V1-Ziel aus der lokalen STOP-Konsole. Nur temporäre Dateien und Speicher-E/A."""

from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
import stat
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import dp_runner as dp
from sentinel.profibus.hardware_report import read_hardware_report
import project_versions as files
import runner_service as console
from sentinel.native import rust_scan
from tests.profibus.test_dp_runner import FakeBus
from tests.projects.test_runner_preview import encoded, example, link, station, symbol


CODE = "1" * 16
STAND = "a" * 32
NAME = "runner-v1.json"
SUCCESS = f"{NAME} neu angelegt."


class ExportTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.folder = self.root / "V1 mit Leerzeichen"
        self.folder.mkdir(mode=0o700)
        self.target = self.folder / NAME
        self.source = self.root / "Zuordnung.json"
        self.source.write_bytes(encoded(example()))
        self.console = console.Station()
        for name in ("dp_runner.open_bus", "dp_runner.run", "runtime.Runtime.set_mode", "runtime.Runtime.scan"):
            guard = patch(name, side_effect=AssertionError(name))
            mock = guard.start()
            self.addCleanup(guard.stop)
            self.addCleanup(mock.assert_not_called)

    def install(self):
        offer = self.console.prepare(self.source)
        return self.console.install(offer["confirmation"])

    def export(self, job):
        return console._command(self.console, f"exportieren {job.installation} {self.folder}")

    def session(self, *, writer=None, command=None, tail="stand\nende\n"):
        if command is None:
            command = f"exportieren {STAND} {self.folder}\n"
        reader = StringIO(f"pruefen {self.source}\nuebernehmen {CODE}\n" + command + tail)
        writer = writer or StringIO()
        with (patch.object(sys, "argv", ["runner_service.py"]), patch.object(sys, "stdin", reader),
              patch.object(console.secrets, "token_hex", side_effect=[CODE, STAND]),
              redirect_stdout(writer), redirect_stderr(StringIO()) as errors):
            rc = console.main()
        return rc, writer.getvalue(), errors.getvalue(), reader.read()

    def test_selected_ram_only_exact_bytes_and_v1_decoder(self):
        job = self.install()
        self.source.unlink()
        with patch.object(console, "preview", wraps=console.preview) as compiler:
            result = self.export(job)
        compiler.assert_called_once_with(job.source)
        self.assertIn(sha256(job.target).hexdigest(), result)
        self.assertIn("Mehrstationsplan", result)
        self.assertEqual(self.target.read_bytes(), job.target)
        self.assertEqual(stat.S_IMODE(self.target.stat().st_mode), 0o600)
        self.assertEqual(list(self.folder.iterdir()), [self.target])
        addresses, core = dp.load_project(self.target)
        self.assertEqual((addresses, core.mode, core.program_text), ((5, 9), "STOP", "S9.Q5 := S9.I3;\n"))
        self.assertIs(self.console.installed, job)
        with self.assertRaisesRegex(ValueError, "existiert bereits"):
            self.export(job)

    def test_full_source_limit_order_and_warning_survive_session_end(self):
        doc = example()
        doc["plan"]["stations"].reverse()
        doc["plan"]["stations"].extend(station(n, n) for n in range(10, 40))
        doc["project"]["program"] = "(* Quelle bleibt im RAM *) Lampe := NOT Start;"
        self.source.write_bytes(encoded(doc).ljust(console.MAX_MAP_BYTES, b" "))
        rc, output, error, rest = self.session(tail="")
        self.assertEqual((rc, error, rest), (0, "", ""))
        self.assertEqual(output.count("bereits EIN: S9.Q5"), 2)
        self.assertTrue(output.endswith(SUCCESS + " Kein Start, keine Gerätefreigabe.\n"))
        raw = self.target.read_bytes()
        self.assertEqual(output.count(sha256(raw).hexdigest()), 2)
        self.assertEqual(json.loads(raw), dict(version=1, addresses=[9, 5, *range(10, 40)],
                                               program="S9.Q5 := NOT S9.I3;\n"))
        self.assertIsNone(console.Station().installed)

    def test_missing_stale_or_pending_never_uses_unconfirmed_source(self):
        def run(line):
            return console._command(self.console, line)

        with self.assertRaisesRegex(ValueError, "RAM-Stand fehlt"):
            run(f"exportieren {STAND} {self.folder}")
        previous = self.install()
        job = self.install()
        self.assertEqual(previous.target, job.target)
        with self.assertRaisesRegex(ValueError, "ersetzt"):
            self.export(previous)
        key = self.console.prepare(self.source)["confirmation"]
        with self.assertRaisesRegex(ValueError, "Offene Übernahme"):
            self.export(job)
        with self.assertRaisesRegex(ValueError, "Keine passende"):
            self.console.install(key)
        for arg in (key, job.installation[:16], "", job.installation + "0"):
            with self.assertRaises(ValueError):
                run(f"exportieren {arg} {self.folder}")
        self.assertIs(self.console.installed, job)
        self.assertFalse(self.target.exists())

    def test_bad_directory_and_incomplete_commands(self):
        job = self.install()
        alias = self.root / "Verweis"
        alias.symlink_to(self.folder)
        for name in ("", " ", " " + str(self.folder), str(self.folder) + " ", str(alias),
                     str(self.source), str(self.root / "fehlt"), "a\0b"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                console._command(self.console, f"exportieren {job.installation} {name}")
        self.folder.chmod(0o750)
        with self.assertRaisesRegex(ValueError, "0700"):
            self.export(job)
        self.folder.chmod(0o700)
        for line in (f"exportieren {STAND} {self.folder}", "x" * 4097 + f"exportieren {STAND} {self.folder}\n"):
            rc, output, _, _ = self.session(command=line, tail="")
            self.assertEqual(rc, 1)
            self.assertNotIn(SUCCESS, output)
        self.assertFalse(self.target.exists())

    def test_retranslation_must_agree_before_writing(self):
        job = self.install()
        report = console.preview(job.source)
        report["target"]["program"] = "S9.Q5 := TRUE;\n"
        with patch.object(console, "preview", return_value=report):
            with self.assertRaisesRegex(ValueError, "V1-Ziel passt nicht"):
                self.export(job)
        self.assertFalse(self.target.exists())
        self.assertIs(self.console.installed, job)

    def test_existing_link_fifo_and_race_do_not_replace(self):
        job = self.install()
        original = self.source.read_bytes()
        self.target.symlink_to(self.source)
        with self.assertRaisesRegex(ValueError, "existiert bereits"):
            self.export(job)
        self.assertEqual(self.source.read_bytes(), original)
        self.assertTrue(self.target.is_symlink())
        self.target.unlink()
        os.mkfifo(self.target)
        with self.assertRaisesRegex(ValueError, "existiert bereits"):
            self.export(job)
        self.assertTrue(self.target.is_fifo())
        self.target.unlink()
        sync = os.fsync

        def compete(fd):
            sync(fd)
            self.target.write_bytes(b"fremd")

        with patch.object(os, "fsync", compete):
            rc, out, _, rest = self.session()
        self.assertEqual((rc, rest, self.target.read_bytes()), (1, "", b"fremd"))
        self.assertIn("nichts wurde ersetzt", out)
        self.assertNotIn(SUCCESS, out)

    def test_invalid_before_link_leaves_no_name(self):
        job = self.install()
        for stage in ("bytes", "mode", "directory", "sync"):
            def disturb(fd):
                self.assertEqual(os.fstat(fd).st_nlink, 0)
                if stage == "bytes":
                    os.pwrite(fd, b"?", 0)
                elif stage == "mode":
                    os.fchmod(fd, 0o644)
                elif stage == "directory":
                    self.folder.chmod(0o755)
                else:
                    raise OSError("intern")

            self.folder.chmod(0o700)
            with self.subTest(stage=stage), patch.object(os, "fsync", disturb):
                with self.assertRaises(ValueError):
                    self.export(job)
                self.assertEqual(list(self.folder.iterdir()), [])

    def test_uncertain_publication_ends_session_no_cleanup_or_retry(self):
        sync = os.fsync
        for stage in ("interrupt", "sync", "swap", "mode", "bytes"):
            def disturb(fd):
                sync(fd)
                if stat.S_ISDIR(os.fstat(fd).st_mode):
                    if stage == "interrupt":
                        raise KeyboardInterrupt
                    if stage == "sync":
                        raise OSError("intern")
                    if stage == "swap":
                        self.target.unlink()
                        self.target.write_bytes(b"fremd")
                    if stage == "mode":
                        self.target.chmod(0o644)
                    if stage == "bytes":
                        self.target.write_bytes(b"falsch")

            with self.subTest(stage=stage), patch.object(os, "fsync", disturb):
                rc, out, _, rest = self.session()
                self.assertEqual((rc, rest), (130 if stage == "interrupt" else 1, "stand\nende\n"))
                self.assertIn("Zieldatei kann bereits vorliegen", out)
                self.assertNotIn(SUCCESS, out)
                self.assertNotIn("intern", out)
                if stage in ("swap", "bytes"):
                    self.assertEqual(self.target.read_bytes(), b"fremd" if stage == "swap" else b"falsch")
                else:
                    self.assertEqual(dp.load_project(self.target)[1].mode, "STOP")
                self.target.unlink()

    def test_same_inode_changed_after_readback(self):
        job = self.install()
        read = files.read_regular_file

        def change(*args, **kwargs):
            raw = read(*args, **kwargs)
            self.target.write_bytes(b"?" * len(raw))
            os.utime(self.target, ns=(1, 1))
            return raw

        with patch.object(files, "read_regular_file", change), self.assertRaises(files.ExportUnconfirmed):
            self.export(job)
        self.assertEqual(self.target.read_bytes(), b"?" * len(job.target))

    def test_failed_output_stops_before_confirmation_or_next_command(self):
        for fault in ("short", "flush", "broken"):
            class Output(StringIO):
                def write(stream, text):
                    if self.target.exists():
                        if fault == "short":
                            return super().write(text[:8])
                        if fault == "broken":
                            raise BrokenPipeError()
                    return super().write(text)

                def flush(stream):
                    if self.target.exists() and fault == "flush":
                        raise OSError("intern")
                    return super().flush()

            with self.subTest(fault=fault):
                rc, out, error, rest = self.session(writer=Output())
                self.assertEqual((rc, rest), (1, "stand\nende\n"))
                self.assertNotIn(SUCCESS, out)
                self.assertIn("Ziel prüfen", error)
                self.assertEqual(dp.load_project(self.target)[1].mode, "STOP")
                self.target.unlink()


class ExportRoundTrip(unittest.TestCase):
    def drive(self, folder, *, native):
        addresses, core = dp.load_project(folder / NAME)
        self.assertEqual((core.mode, addresses), ("STOP", (5, 9)))
        if native:
            self.assertTrue(core.enable_rust_scan(rust_scan.RustScan(), verify_dp_words=True))
        bus, trace = FakeBus(addresses), dp.ShadowTrace()
        bus.reply_at(*[(i * 0.04 + offset, address, word)
                       for i, mask in enumerate((0, 0xffff, 0x8001, 0))
                       for offset, address, word in ((0, 5, mask), (0.01, 9, 0))])
        path = folder / "status.json"
        with patch.object(dp, "time", return_value=1024), patch("sentinel.profibus.hardware_report.time.time", return_value=1024):
            code, message = dp.run(bus, core, addresses, 0.14, shadow=trace,
                                   clock=bus.clock, pause=bus.pause,
                                   publish=dp._status_writer(lambda row: dp.atomic_status(path, row), core))
            status = read_hardware_report(path)
        self.assertEqual((code, core.mode), (0, "STOP"), message)
        self.assertEqual([rows[1][2] for _, rows in trace.samples], [0, 65535, 32769, 0])
        self.assertTrue(all(not any(q.values()) for _, q in bus.calls))
        self.assertFalse(status["active"])
        self.assertEqual(status["scan_timing"]["scans"], 4)
        self.assertEqual(status["target_sha256"], sha256((folder / NAME).read_bytes()).hexdigest())
        return status

    def test_exported_plan_in_python_shadow(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            self.export_words(folder)
            self.drive(folder, native=False)

    @unittest.skipUnless(rust_scan.LIBRARY.is_file(), "Optionaler Rust-Kern fehlt")
    def test_same_file_native_and_reference_shadow(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            self.export_words(folder)
            self.assertEqual(self.drive(folder, native=False), self.drive(folder, native=True))

    def export_words(self, folder):
        doc = example()
        doc["project"]["program"] = "".join(f"Aus{i} := Ein{i} AND Ein{i};\n" for i in range(16))
        doc["project"]["symbols"] = []
        doc["links"] = []
        for i in range(16):
            for prefix, port, sid in (("Ein", "I", 1), ("Aus", "Q", 2)):
                name = f"{prefix}{i}"
                doc["project"]["symbols"].append(symbol(name, 5, port, i))
                doc["links"].append(link(sid, port, i, name))
        path = folder / "Belegung.json"
        path.write_bytes(encoded(doc))
        service = console.Station()
        job = service.install(service.prepare(path)["confirmation"])
        path.write_bytes(encoded(example()))
        console._command(service, f"exportieren {job.installation} {folder}")
        self.assertEqual((folder / NAME).read_bytes(), job.target)
        self.assertEqual(service.compare(path), (False, False))


if __name__ == "__main__":
    unittest.main()
