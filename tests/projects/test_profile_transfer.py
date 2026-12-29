"""V2-Übergabe: getrennte lokale Prozesse, nur temporäre Dateien und anonyme Pipes."""

from contextlib import contextmanager
import io
import json
import os
import re
import select
import signal
import subprocess
import sys
from time import monotonic
import unittest
from unittest.mock import Mock, patch

from sentinel.projects import profile_console as console
import profile_map
import profile_transfer as transfer
from tests.projects import test_profile_revision as revision
from tests.projects.test_package_versions import MAP, ST, TARGET, encode, seal, sha


@contextmanager
def process(data, code=0, *, close=True):
    reader, writer = os.pipe()
    try:
        if data:
            assert len(data) <= select.PIPE_BUF and os.write(writer, data) == len(data)
        if close:
            os.close(writer)
            writer = None
        with os.fdopen(reader, "rb") as stream:
            child = Mock(stdout=stream, returncode=None)

            def wait(timeout):
                child.returncode = code
                return code
            child.wait.side_effect = wait
            with patch.object(subprocess, "Popen", return_value=child):
                yield child
    finally:
        if writer is not None:
            os.close(writer)


class Protocol(unittest.TestCase):
    def test_exact_eof_required_and_no_second_message(self):
        for raw, code, error in ((b"x", 0, "unvollständig"), (b"", 0, "unvollständig"),
                                 (b"abc", 0, "Zusatzdaten"), (b"abab", 0, "Zusatzdaten"),
                                 (b"ab", 1, "nicht erfolgreich"), (b"ab", -9, "nicht erfolgreich")):
            with self.subTest(raw=raw, code=code), process(raw, code) as child:
                with self.assertRaisesRegex(ValueError, error):
                    transfer._send(9, 2)
                self.assertTrue(child.stdout.closed)
                self.assertIsNotNone(child.returncode)
        with process(b"ab") as child:
            self.assertEqual(transfer._send(9, 2), b"ab")
            child.kill.assert_not_called()

    def test_clock_and_open_writer(self):
        end = transfer._LIMIT_NS + 1
        for now in (True, 0, 1.0, end, end+1):
            with process(b"ab") as child, patch.object(transfer, "monotonic_ns", side_effect=[1, now]):
                with self.assertRaisesRegex(ValueError, "Zeitgrenze"):
                    transfer._send(9, 2)
                child.kill.assert_called_once()
        with process(b"ab", close=False) as child, \
                patch.object(transfer, "monotonic_ns", side_effect=[1, 1, 1, end]):
            with self.assertRaisesRegex(ValueError, "Zeitgrenze"):
                transfer._send(9, 2)
            child.kill.assert_called_once()
        for late in (False, True):
            with process(b"ab"), patch.object(transfer, "monotonic_ns",
                                              side_effect=[1]*6 + [end if late else end-1]):
                if late:
                    with self.assertRaisesRegex(ValueError, "Zeitgrenze"):
                        transfer._send(9, 2)
                else:
                    self.assertEqual(transfer._send(9, 2), b"ab")

    def test_wait_failure_or_interrupt_does_not_confirm(self):
        for error in (subprocess.TimeoutExpired("synthetic", 5), KeyboardInterrupt()):
            with process(b"ab") as child:
                child.wait.side_effect = [error, -9]
                with self.assertRaises(KeyboardInterrupt if isinstance(error, KeyboardInterrupt) else ValueError):
                    transfer._send(9, 2)
                child.kill.assert_called_once()
                self.assertTrue(child.stdout.closed)
        with process(b"") as child:
            child.wait.side_effect = subprocess.TimeoutExpired("synthetic", 2)
            with self.assertRaisesRegex(RuntimeError, "Ende des V2-Senders unklar"):
                transfer._send(9, 2)

    def test_no_service_and_no_sigchld_auto_reap(self):
        with self.assertRaisesRegex(ValueError, "STOP-Konsole"):
            console.select_profile(io.StringIO(), io.StringIO(), allow_shadow=True, receive=transfer.receive)
        with patch.object(signal, "getsignal", return_value=signal.SIG_IGN), \
                patch.object(subprocess, "Popen", side_effect=AssertionError):
            with self.assertRaisesRegex(ValueError, "SIGCHLD"):
                transfer._send(9, 2)


class Fixture(unittest.TestCase):
    def setUp(self):
        fixture = self.t = revision.RevisionTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.path, self.raw, self.station = fixture.path, fixture.raw, fixture.station
        self.line = f"v2-empfangen {sha(self.raw)} {self.path}"

    def command(self, line):
        return console._command(self.station, line, receive=transfer.receive)


class Reception(Fixture):
    def test_no_fallback_to_local_read_on_unavailable_sender(self):
        old = self.t.install()
        key = self.station.prepare_revision(self.path).confirmation
        with patch.object(transfer, "_SENDER", self.path.parent / "fehlt"), \
                patch.object(transfer.PackageRevision, "read", side_effect=AssertionError):
            with self.assertRaisesRegex(ValueError, "Rust-Bau"):
                self.command(self.line)
            with self.assertRaisesRegex(ValueError, "offene Prüfung"):
                self.station.install(key)
        self.assertIs(self.station.installed, old)
        with self.assertRaisesRegex(ValueError, "Unbekannter Befehl"):
            self.t.command(self.line)

    def test_before_launch_names_lengths_aliases_and_links(self):
        with patch.object(subprocess, "Popen", side_effect=AssertionError):
            for digest in ("", "a"*63, "G"*64, "b"*65):
                with self.assertRaises(ValueError):
                    self.command(f"v2-empfangen {digest} {self.path}")
            for name in ("0000", "0257", "1", "00001"):
                with self.assertRaises(ValueError):
                    transfer.receive(self.path.with_name(name+".sentinel-rev"), sha(self.raw))
            for data in (b"", b"x"*(512*1024+1)):
                self.path.write_bytes(data)
                with self.assertRaises(ValueError):
                    self.command(self.line)
            with patch.object(os.path, "samestat", return_value=True):
                self.path.write_bytes(self.raw)
                with self.assertRaisesRegex(ValueError, "Separate"):
                    self.command(self.line)
            self.path.unlink()
            self.path.symlink_to(self.t.src / TARGET)
            with self.assertRaises(ValueError):
                self.command(self.line)
            self.path.unlink()
            os.mkfifo(self.path)
            with self.assertRaises(ValueError):
                self.command(self.line)

    def test_sender_success_alone_does_not_validate_bytes_or_content(self):
        old = self.t.install()
        for data in (self.raw[:-1], self.raw+b" ", self.raw.replace(b'"', b"!", 1)):
            with process(data), patch.object(profile_map, "preview", side_effect=AssertionError):
                with self.assertRaises(ValueError):
                    self.command(self.line)
            self.assertIs(self.station.installed, old)
        for data in (b"{", b"stop\nuebernehmen A\n", self.raw[:-1],
                     encode(seal(dict(self.t.record, number=2))),
                     encode(seal(dict(self.t.record, format="sentinel-dp-kop-package-revision"))),
                     self.t.revision(**{TARGET: self.t.files[TARGET].decode()+" "})):
            self.path.write_bytes(data)
            with process(data), self.assertRaises(ValueError):
                self.command(f"v2-empfangen {sha(data)} {self.path}")
            self.assertIs(self.station.installed, old)


@unittest.skipUnless(transfer._SENDER.is_file(), "Rust-V2-Sender lokal bauen")
class Native(Fixture):
    def test_exact_container_and_original_versus_direct_offer(self):
        project = self.t.files[ST].ljust(65536)
        mapping = encode(dict(json.loads(self.t.files[MAP]), project_sha256=sha(project))).ljust(65536)
        large = self.t.revision(**{ST: project.decode(), MAP: mapping.decode()}).ljust(512*1024)
        for data in (self.raw, self.raw+b"\r\n", large):
            self.path.write_bytes(data)
            reference = self.station.prepare_revision(self.path)
            line = f"v2-empfangen {sha(data).upper()} {self.path}"
            with patch.object(transfer.PackageRevision, "read", side_effect=AssertionError):
                report = self.command(line)
            self.assertIn("noch nicht übernommen", report)
            self.assertIn(reference.package.report, report)
            job = self.station.installed
            with self.assertRaisesRegex(ValueError, "offene Prüfung"):
                self.station.install(reference.confirmation)
            self.assertIs(self.station.installed, job)
            proposal = self.command(line)
            self.command(proposal.split("Nach Abgleich: ")[1])
            self.assertEqual(self.station.installed.package, reference.package)
            self.assertEqual(self.station.installed.package.revision.raw, data)

    def test_previous_stand_on_wrong_hash_stop_or_changed_original(self):
        old = self.t.install()
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            self.command(f"v2-empfangen {'0'*64} {self.path}")
        for event in ("stop", "stand", "falsch", "geändert", "gelöscht", "spät"):
            self.path.write_bytes(self.raw)
            approval = self.command(self.line).split("Nach Abgleich: ")[1]
            if event in ("stand", "stop"):
                self.assertIn(old.installation, self.command(event))
            elif event == "falsch":
                with self.assertRaises(ValueError):
                    self.command("uebernehmen falsch")
            elif event == "geändert":
                self.path.write_bytes(self.raw+b"\n")
            elif event == "gelöscht":
                self.path.unlink()
            preview = profile_map.preview

            def change(*args):
                result = preview(*args)
                if event == "spät":
                    self.path.write_bytes(self.raw + b"\n")
                return result

            with patch.object(profile_map, "preview", side_effect=change):
                with self.assertRaises((ValueError, OSError)):
                    self.command(approval)
            with self.assertRaisesRegex(ValueError, "offene Prüfung"):
                self.command(approval)
            self.assertIs(self.station.installed, old)

    def test_pinned_input_and_changed_name_at_process_start(self):
        old = self.t.install()
        launch = subprocess.Popen
        replacement = self.path.with_name("neu")
        replacement.write_bytes(self.raw+b" ")

        def exchange(argv, **kwargs):
            self.assertEqual(argv, [str(transfer._SENDER)])
            self.assertEqual(kwargs["stdout"], subprocess.PIPE)
            self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
            self.assertTrue(kwargs["close_fds"] and kwargs["start_new_session"])
            self.assertTrue(os.path.samestat(os.fstat(kwargs["stdin"]), self.path.stat()))
            replacement.replace(self.path)
            return launch(argv, **kwargs)

        with patch.object(subprocess, "Popen", side_effect=exchange):
            proposal = self.command(self.line)
        self.assertIn("Revisionsdatei SHA-256: "+sha(self.raw), proposal)
        with self.assertRaisesRegex(ValueError, "geändert"):
            self.command(proposal.split("Nach Abgleich: ")[1])
        self.assertIs(self.station.installed, old)

    def test_short_offer_write_never_consumes_approval(self):
        class Output(io.StringIO):
            def write(self, text):
                if "Nach Abgleich:" in text:
                    return super().write(text[:-1])
                return super().write(text)

        reader = io.StringIO(self.line+"\nuebernehmen 0\n")
        with patch.object(console.ProfileStation, "install", side_effect=AssertionError):
            with self.assertRaisesRegex(OSError, "Unvollständige Konsolenausgabe"):
                console.select_profile(reader, Output(), receive=transfer.receive)
        self.assertEqual(reader.read(), "uebernehmen 0\n")

    def test_wrong_endpoints_and_command_data(self):
        with self.path.open("rb") as source, (self.path.parent / "out").open("wb") as target:
            result = subprocess.run([transfer._SENDER], stdin=source, stdout=target, timeout=5)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(target.tell(), 0)
        result = subprocess.run([transfer._SENDER], input=self.raw, capture_output=True, timeout=5)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, b"")
        raw = b"stop\nende\nuebernehmen 0\n"
        self.path.write_bytes(raw)
        out = io.StringIO()
        command = f"v2-empfangen {sha(raw)} {self.path}\nstand\nende\n"
        console.select_profile(io.StringIO(command), out, receive=transfer.receive)
        self.assertIn("Abgelehnt:", out.getvalue())
        self.assertNotIn("Nach Abgleich:", out.getvalue())
        self.assertTrue(out.getvalue().endswith("STOP · Kein Mischprofil im RAM.\n"))

    def test_cli_separate_command_pipe_and_single_use_confirmation(self):
        self.dialog(self.line, self.path, self.raw)

    def test_graph_cli_comparison_probes_and_no_start(self):
        from sentinel.native.rust_scan import LIBRARY
        from tests.projects.test_graph_revision import CASES, GraphRevisions

        graphs = GraphRevisions()
        self.addCleanup(graphs.doCleanups)
        graphs.setUp()
        for case in CASES:
            lang, graph, preview, _ = case
            for native in ((False, True) if LIBRARY.exists() else (False,)):
                path = graphs.save(lang, graph, preview)
                raw = path.read_bytes()
                line = f"{lang}-empfangen {sha(raw)} {path}"
                with self.subTest(lang=lang, native=native):
                    self.dialog(line, path, raw, lang=lang, native=native)

    def read_until(self, proc, pattern):
        output = bytearray()
        end = monotonic() + 5
        while len(output) < 65536 and monotonic() < end:
            if not select.select([proc.stdout], [], [], max(0, end-monotonic()))[0]:
                break
            block = os.read(proc.stdout.fileno(), 8192)
            if not block:
                break
            output.extend(block)
            match = re.search(pattern, output)
            if match:
                return match[1].decode()
        self.fail("Kein vollständiger Dialogschritt.")

    def reopen(self, saved, raw, lang):
        # Der Sollwert stammt aus dem Original, nicht aus der neuen Kopie.
        check = f"revision-pruefen {lang.upper()} {sha(raw)} {saved}"
        with subprocess.Popen([sys.executable, "-B", "dp_shadow.py", "--console"],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
            try:
                proc.stdin.write(f"stand\n{check}\n".encode())
                proc.stdin.flush()
                start = ("STOP · Kein Mischprofil im RAM.\n"
                         f"{lang.upper()}-Revisionsdatei mit Soll-SHA-256 geprüft").encode()
                code = self.read_until(proc, rb"(?s)"+re.escape(start)+rb".*Nach Abgleich: uebernehmen ([a-f0-9]{16})\n")
                proc.stdin.write(f"uebernehmen {code}\n".encode())
                proc.stdin.flush()
                identity = self.read_until(proc, rb"RAM-Stand ([a-f0-9]{32})\n")
                saved.unlink()
                out, err = proc.communicate(f"uebernehmen {code}\nstand\nende\n".encode(), timeout=6)
                self.assertEqual((proc.returncode, err), (0, b""))
                text = out.decode()
                self.assertIn("Keine passende offene Prüfung", text)
                self.assertIn("STOP · RAM-Stand "+identity, text)
                self.assertIn("Revisionsdatei SHA-256: "+sha(raw), text)
            finally:
                if proc.poll() is None:
                    proc.kill()

    def dialog(self, line, path, raw, *, lang="v2", native=False):
        args = [sys.executable, "-B", "profile_transfer.py"]
        if native:
            args.append("--rust-scan")
        with subprocess.Popen(args, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
            try:
                proc.stdin.write((line+"\n").encode())
                proc.stdin.flush()
                key = self.read_until(proc, rb"Nach Abgleich: uebernehmen ([a-f0-9]{16})\n")
                proc.stdin.write(f"uebernehmen {key}\n".encode())
                proc.stdin.flush()
                identity = self.read_until(proc, rb"RAM-Stand ([a-f0-9]{32})\n")
                path.unlink()
                folder = path.parent / "Privates Ziel"
                folder.mkdir(mode=0o700)
                saved = folder / path.name
                commands = ["stand", f"empfang-sichern {identity} {sha(raw)} {folder}",
                            f"uebernehmen {key}", "nulllauf "+identity]
                if lang == "v2":
                    commands.extend(f"v2-probe {identity} {name}" for name in ("-", "Start", "-"))
                else:
                    commands.insert(2, f"{lang}-revision-vergleichen {identity} {saved}")
                    high = "Start Freigabe" if lang == "kop" else "Wahl Links"
                    commands.extend(f"{lang}-probe {identity} {signals}" for signals in ("-", high, "-"))
                iw = "0000" if lang == "v2" else "0100"
                commands.extend(f"probe {identity} S5:{iw} S6:0000 S7:000000{byte}" for byte in ("00", "80", "00"))
                frames = [f"S5:{iw} S6:0000 S7:000000{byte}" for byte in ("00", "80", "00")]
                commands.append(f"simuliere {identity} 40 " + " | ".join(frames))
                out, err = proc.communicate(("\n".join(commands)+"\nende\n").encode(), timeout=6)
                self.assertEqual((proc.returncode, err), (0, b""))
                report = out.decode()
                self.assertIn("Empfang gesichert · keine automatische Übernahme.", report)
                self.assertEqual(saved.read_bytes(), raw)
                # Auch nach Ende des Empfängers separat lesbar; kein RAM-Autostart.
                other = subprocess.run([sys.executable, "-B", "profile_transfer.py"],
                                       input=f"stand\n{lang}-revision-pruefen {saved}\nstop\nende\n",
                                       text=True, capture_output=True, timeout=6)
                self.assertEqual((other.returncode, other.stderr), (0, ""))
                self.assertIn("Revisionsdatei SHA-256: "+sha(raw), other.stdout)
                self.assertEqual(other.stdout.count("STOP · Kein Mischprofil im RAM."), 2)
                self.assertNotIn("STOP · RAM-Stand ", other.stdout)
                self.reopen(saved, raw, lang)
                prefix = "SENTINEL-MISCHPAKET 1 " if lang == "v2" else f"SENTINEL-GRAFIKPAKET 1 {lang.upper()} "
                self.assertIn(prefix+identity, report)
                if lang != "v2":
                    self.assertEqual(report.count(": gleich"), 5)
                    self.assertEqual("Kernwahl im Vergleich:" in report, native)
                self.assertIn("Revisionsdatei SHA-256: "+sha(raw), report)
                self.assertIn("Keine passende offene Prüfung", report)
                self.assertIn("Unbekannter Befehl", report)
                stand, probes = report.split("Unbekannter Befehl")
                probes, simulation = probes.split("RAM-Simulation · Ziel-ST · 3 Runden · kein Buszugriff")
                self.assertEqual(re.findall(r"^Runde (\d+) · \+(\d+) ms$", simulation, re.M),
                                 [("1", "0"), ("2", "40"), ("3", "80")])
                self.assertEqual(re.findall(r"^S6 IW=0 berechnet=(\d+)$", simulation, re.M),
                                 ["0", "32768", "0"])
                self.assertTrue(simulation.endswith("Simulation beendet · Kern-STOP · alle Sollwörter 0\n"))
                self.assertNotIn("SENTINEL-", simulation)
                self.assertEqual(re.findall(r"^S6 · Eingangsbytes=0000 · Soll-QW=(\d+)$", probes, re.M),
                                 ["0", "32768", "0"])
                self.assertEqual(probes.count("Signalprobe SHA-256: "), 3)
                if lang != "v2":
                    self.assertEqual(re.findall(r"^Maske (\d+) · Wahrheitstabelle", probes, re.M),
                                     ["0", "3", "0"])
                self.assertEqual(re.findall(r"^S6 .*berechnet=(\d+)", stand, re.M), ["0"])
                self.assertEqual(re.findall(r"^S6 .*berechnet=(\d+)", probes, re.M), ["0", "32768", "0"])
            finally:
                if proc.poll() is None:
                    proc.kill()

    def test_closed_stderr_does_not_disable_transfer(self):
        result = subprocess.run(["/bin/bash", "-c", 'exec "$@" 2>&-', "bash", sys.executable,
                                 "-B", "profile_transfer.py"], capture_output=True, timeout=8, text=True,
                                input=self.line+"\nstop\nende\n")
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout.count("Nach Abgleich: "), 1)
        self.assertTrue(result.stdout.endswith("STOP · Kein Mischprofil im RAM.\n"))
