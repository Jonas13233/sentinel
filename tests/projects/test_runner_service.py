"""Lokale Runner-Konsole: synthetische Projekte, keine Listener oder Geräte."""

import io
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from threading import Timer
import unittest
from unittest.mock import patch

from runner_preview import MAX_MAP_BYTES, preview
from runner_service import Station, main, serve
from tests.projects.test_runner_preview import encoded, example


class StationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "mit Leerzeichen.map.json"
        self.path.write_bytes(encoded(example()))
        self.station = Station()
        for name in ("dp_runner.open_bus", "dp_runner.run", "runtime.Runtime.set_mode", "runtime.Runtime.scan"):
            guard = patch(name, side_effect=AssertionError(name))
            mock = guard.start()
            self.addCleanup(guard.stop)
            self.addCleanup(mock.assert_not_called)

    def install(self):
        offer = self.station.prepare(self.path)
        return self.station.install(offer["confirmation"])

    def test_selected_file_does_not_change_installed_project(self):
        self.assertIsNone(self.station.installed)
        with self.assertRaises(ValueError):
            self.station.compare(self.path)
        pending = self.station.prepare(self.path)
        self.assertIsNone(self.station.installed)
        self.assertEqual(pending["report"]["target"]["program"], "S9.Q5 := S9.I3;\n")
        pending["report"]["target"]["program"] = "S9.Q5 := TRUE;"
        job = self.station.install(pending["confirmation"])
        self.assertEqual(job.source, encoded(example()))
        self.assertEqual(json.loads(job.target), dict(version=1, addresses=[5, 9], program="S9.Q5 := S9.I3;\n"))
        self.assertEqual(self.station.compare(self.path), (True, True))
        with self.assertRaises(AttributeError):
            job.source = b""
        self.path.unlink()
        self.assertIs(self.station.installed, job)
        self.station.stop()
        self.assertIs(self.station.installed, job)
        self.assertIsNone(Station().installed)

    def test_distinguishes_source_binding_target_and_station_order(self):
        job = self.install()
        for change in ("space", "station-id", "order", "channel", "logic"):
            with self.subTest(change=change):
                doc = example()
                if change == "station-id":
                    doc["plan"]["stations"][1]["id"] = 42
                    for link in doc["links"]:
                        link["stationId"] = 42
                elif change == "order":
                    doc["plan"]["stations"].reverse()
                elif change == "channel":
                    doc["links"][1]["bit"] = 4
                elif change == "logic":
                    doc["project"]["program"] = "Lampe := NOT Start;"
                self.path.write_bytes(encoded(doc) + b" ")
                self.assertEqual(self.station.compare(self.path), (False, change in ("space", "station-id")))
                self.assertIs(self.station.installed, job)

    def test_recheck_before_replacement_and_no_replay_after_failure(self):
        original = self.install()
        raw = self.path.read_bytes()
        for change in (None, b"{", raw + b" ", raw.replace(b"Start;", b"NOT Start;")):
            key = self.station.prepare(self.path)["confirmation"]
            if change is None:
                self.path.unlink()
            else:
                self.path.write_bytes(change)
            with self.assertRaises((ValueError, OSError)):
                self.station.install(key)
            self.path.write_bytes(raw)
            with self.assertRaises(ValueError):
                self.station.install(key)
            self.assertIs(self.station.installed, original)
        replaced = self.install()
        self.assertNotEqual(original.installation, replaced.installation)
        self.assertEqual(original.source, replaced.source)

    def test_stop_wrong_confirmation_new_preview_and_invalid_file_consume_old_offer(self):
        original = self.install()
        for action in ("stop", "wrong", "new", "broken", "compare"):
            key = self.station.prepare(self.path)["confirmation"]
            if action == "stop":
                self.station.stop()
            elif action == "wrong":
                with self.assertRaises(ValueError):
                    self.station.install("kein zulässiger Bestätigungscode")
            elif action == "new":
                self.assertNotEqual(key, self.station.prepare(self.path)["confirmation"])
            elif action == "compare":
                self.station.compare(self.path)
            else:
                with self.assertRaises((ValueError, OSError)):
                    self.station.prepare(self.path.with_name("fehlt"))
            with self.assertRaises(ValueError):
                self.station.install(key)
            self.assertIs(self.station.installed, original)

    def test_install_recompiles_and_compares_target_before_commit(self):
        original = self.install()
        for field in ("target", "starts_on", "multi_station", "channels"):
            with self.subTest(field=field):
                key = self.station.prepare(self.path)["confirmation"]
                altered = preview(self.path.read_bytes())
                if field == "target":
                    altered["target"]["program"] = "S9.Q5 := TRUE;\n"
                elif field == "starts_on":
                    altered[field] = ["S9.Q5"]
                elif field == "multi_station":
                    altered[field] = False
                else:
                    altered[field][0]["source"] = "S5.I1"
                with patch("runner_service.preview", return_value=altered) as compiler:
                    with self.assertRaises(ValueError):
                        self.station.install(key)
                compiler.assert_called_once_with(self.path.read_bytes())
                self.assertIs(self.station.installed, original)

    def test_failed_confirmation_output_ends_session_no_further_commands(self):
        class Output(io.StringIO):
            def write(self, text):
                if "Übernommen" in text:
                    raise BrokenPipeError()
                return super().write(text)

        script = io.StringIO(f"pruefen {self.path}\nuebernehmen 0123456789abcdef\nstand\n")
        out = Output()
        with patch.object(sys, "argv", ["runner_service.py"]), patch.object(sys, "stdin", script), \
                patch.object(sys, "stdout", out), patch("runner_service.secrets.token_hex",
                                                       return_value="0123456789abcdef"):
            self.assertEqual(main(), 1)
        self.assertEqual(script.read(), "stand\n")
        self.assertNotIn("Übernommen", out.getvalue())
        self.assertEqual(self.path.read_bytes(), encoded(example()))
        after = io.StringIO()
        self.assertEqual(serve(io.StringIO("stand\n"), after), 0)
        self.assertIn("Kein Projekt im RAM", after.getvalue())

    def test_generated_target_passes_real_decoder_without_run(self):
        from dp_runner import decode_project
        job = self.install()
        addresses, runtime = decode_project(job.target)
        self.assertEqual(addresses, (5, 9))
        self.assertEqual(runtime.mode, "STOP")
        self.assertEqual(runtime.stateless_assignments(), ((9, 32, ((9, 8),)),))

    def test_console_explicit_only_and_no_run_command(self):
        raw = encoded(example()).replace(b"Start;", b"NOT Start;")
        self.path.write_bytes(raw)
        output = io.StringIO()
        instructions = (f"pruefen {self.path}\nuebernehmen 0123456789abcdef\nstand\n"
                        f"vergleichen {self.path}\nrun\nstop\nende\n")
        with patch("runner_service.secrets.token_hex", return_value="0123456789abcdef"):
            serve(io.StringIO(instructions), output)
        text = output.getvalue()
        self.assertIn("bereits EIN: S9.Q5", text)
        self.assertIn("Mehrstationsplan", text)
        self.assertIn("uebernehmen 0123456789abcdef", text)
        self.assertIn("Übernommen", text)
        self.assertIn("Zuordnungsdatei: gleich", text)
        self.assertIn("Runner-Ziel: gleich", text)
        self.assertIn("Unbekannter Befehl", text)
        self.assertIn("STOP", text)

    def test_preview_identifies_replacement_and_stand_reads_ram_not_file(self):
        raw = self.path.read_bytes()
        second = self.path.with_name("zweite.map.json")
        second.write_bytes(raw.replace(b"Start;", b"NOT Start;"))
        output = io.StringIO()
        script = (f"pruefen {self.path}\nuebernehmen 0123456789abcdef\n"
                  f"pruefen {second}\nstand\nuebernehmen 123456789abcdef0\n")
        with patch("runner_service.secrets.token_hex",
                   side_effect=["0123456789abcdef", "a" * 32, "123456789abcdef0"]):
            self.assertEqual(serve(io.StringIO(script), output), 0)
        text = output.getvalue()
        self.assertIn("Ersetzt RAM-Stand " + "a" * 32, text)
        self.assertIn("Runner-Ziel: abweichend", text)
        self.assertEqual(text.count("Übernommen"), 1)
        self.assertIn("DP-Stationen: 5, 9\nS9.Q5 := S9.I3;", text)
        self.assertIn("Keine passende offene Prüfung", text)

    def test_boundaries_and_regular_files_only(self):
        self.path.write_bytes(self.path.read_bytes().ljust(MAX_MAP_BYTES, b" "))
        good = self.install()
        alias = self.path.with_name("link")
        alias.symlink_to(self.path)
        for bad in (alias, self.path.parent):
            with self.assertRaises(ValueError):
                self.station.prepare(bad)
        self.path.write_bytes(good.source + b" ")
        with self.assertRaises(ValueError):
            self.station.prepare(self.path)
        self.assertIs(self.station.installed, good)

    def test_unterminated_or_oversized_commands_cannot_complete_install(self):
        for tail in ("uebernehmen 0123456789abcdef", " " * 4096 + "uebernehmen 0123456789abcdef\n"):
            output = io.StringIO()
            with patch("runner_service.secrets.token_hex", return_value="0123456789abcdef"):
                result = serve(io.StringIO(f"pruefen {self.path}\n" + tail), output)
            self.assertEqual(result, 1)
            self.assertNotIn("Übernommen", output.getvalue())

    def test_process_round_trip_then_eof_and_new_process(self):
        # Reale lokale Prozesse mit anonymen Pipes. Keine Shell und kein Server.
        cli = [sys.executable, "-B", str((Path(__file__).resolve().parents[2] / "runner_service.py").absolute())]
        with subprocess.Popen(cli, cwd=self.path.parent, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, encoding="utf-8") as child:
            deadline = Timer(10, child.kill)
            deadline.start()
            try:
                child.stdin.write(f"pruefen {self.path.name}\n")
                child.stdin.flush()
                for _ in range(16):
                    line = child.stdout.readline()
                    if not line:
                        self.fail("Prozess vor der Vorschau beendet")
                    match = re.search(r"uebernehmen ([0-9a-f]{16})\n$", line)
                    if match:
                        break
                self.assertIsNotNone(match)
                out, err = child.communicate(f"uebernehmen {match[1]}\nstand\n", timeout=5)
                self.assertEqual((child.returncode, err), (0, ""))
                self.assertIn("Übernommen", out)
                self.assertIn("S9.Q5 := S9.I3;", out)
            finally:
                deadline.cancel()
                deadline.join()
                if child.poll() is None:
                    child.kill()
        second = subprocess.run(cli, cwd=self.path.parent, input="stand\nende\n",
                                capture_output=True, encoding="utf-8", timeout=5, check=True)
        self.assertIn("Kein Projekt im RAM", second.stdout)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
