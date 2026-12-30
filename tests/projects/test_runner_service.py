"""Lokale Runner-Konsole: synthetische Projekte, keine Listener oder Geräte."""

from hashlib import sha256
import io
import json
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
from threading import Timer
import unittest
from unittest.mock import patch

from runner_preview import MAX_MAP_BYTES, preview
from runner_service import Station, _command, main, serve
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

    def original_files(self):
        examples = Path(__file__).resolve().parents[2] / "examples"
        paths = []
        for name in ("symbolik.json", "et200l-runner.bus.json", "et200l-runner.links.json"):
            path = self.path.with_name(f"Original mit Leerzeichen {name}")
            path.write_bytes((examples / name).read_bytes())
            paths.append(path)
        return paths

    def original_args(self, project, plan, links):
        return ["original-vergleichen", str(project), sha256(project.read_bytes()).hexdigest(),
                str(plan), str(links)]

    def assert_original_comparison(self, job, args, differing=()):
        lines = _command(self.station, shlex.join(args)).splitlines()
        self.assertIn(f"STOP · RAM-Stand {job.installation}", lines)
        for label in ("ST-Entwurf", "Festplan", "Bindungen", "Runner-Ziel", "Gesamtstand"):
            status = "abweichend" if label in differing else "gleich"
            self.assertEqual([line for line in lines if line.startswith(f"{label}:")],
                             [f"{label}: {status}"])
        self.assertIs(self.station.installed, job)

    def test_original_compare_matches_ram_after_map_change_or_removal(self):
        paths = self.original_files()
        args = self.original_args(*paths)
        job = self.install()
        key = self.station.prepare(self.path)["confirmation"]
        self.path.write_bytes(job.source.replace(b"Start;", b"NOT Start;"))
        self.assert_original_comparison(job, args)
        # Die frühere Angebotsdatei wieder gültig machen, damit nicht erst deren
        # erneute Prüfung den alten Code ablehnt.
        self.path.write_bytes(job.source)
        with self.assertRaises(ValueError):
            self.station.install(key)
        self.path.unlink()
        self.assert_original_comparison(job, args)
        self.assertCountEqual(self.path.parent.iterdir(), paths)

    def test_original_compare_distinguishes_components_even_with_equal_runner_target(self):
        paths = self.original_files()
        originals = [path.read_bytes() for path in paths]
        job = self.install()
        self.path.unlink()
        for case, differing in (
            ("station-id", ("Festplan", "Bindungen")),
            ("plan-order", ("Festplan", "Runner-Ziel")),
            ("binding-bit", ("Bindungen", "Runner-Ziel")),
            ("logic", ("ST-Entwurf", "Runner-Ziel")),
        ):
            with self.subTest(case=case):
                project, plan, links = map(json.loads, originals)
                if case == "station-id":
                    plan["stations"][1]["id"] = 42
                    for link in links:
                        link["stationId"] = 42
                elif case == "plan-order":
                    plan["stations"].reverse()
                elif case == "binding-bit":
                    links[0]["bit"] = 4
                else:
                    project["program"] = "Lampe := NOT Start;\n"
                for path, doc in zip(paths, (project, plan, links)):
                    path.write_bytes(encoded(doc))
                self.assert_original_comparison(job, self.original_args(*paths),
                                                (*differing, "Gesamtstand"))

    def test_original_compare_rejections_discard_confirmation_without_replacing_ram(self):
        project, plan, links = self.original_files()
        args = self.original_args(project, plan, links)
        key = self.station.prepare(self.path)["confirmation"]
        with self.assertRaises(ValueError):
            _command(self.station, shlex.join(args))
        with self.assertRaises(ValueError):
            self.station.install(key)
        self.assertIsNone(self.station.installed)

        job = self.install()
        broken_project = project.with_name("Ungültiges Projekt.json")
        broken_project.write_bytes(encoded(dict(version=1)))
        broken_plan = plan.with_name("Ungültiger Festplan.json")
        broken_plan.write_bytes(encoded({}))
        broken_links = links.with_name("Ungültige Bindungen.json")
        broken_links.write_bytes(encoded([]))
        for line, error in (
            (shlex.join(args[:-1]), ValueError),
            (shlex.join(args + ["zu viel"]), ValueError),
            (shlex.join(args) + " '", ValueError),
            (shlex.join([*args[:2], "0" * 64, *args[3:]]), ValueError),
            (shlex.join(self.original_args(broken_project, plan, links)), ValueError),
            (shlex.join(self.original_args(project, broken_plan, links)), ValueError),
            (shlex.join(self.original_args(project, plan, broken_links)), ValueError),
            (shlex.join([*args[:-1], str(links.with_name("Datei fehlt.json"))]), OSError),
        ):
            with self.subTest(line=line):
                key = self.station.prepare(self.path)["confirmation"]
                with self.assertRaises(error):
                    _command(self.station, line)
                with self.assertRaises(ValueError):
                    self.station.install(key)
                self.assertIs(self.station.installed, job)

    def dp_report(self, job, addresses=(5, 9), **changes):
        rows = [dict(address=a, inputs=32768, outputs=0, online=True) for a in addresses]
        return dict(dict(timestamp=1000, stations=rows, active=False, message="INTERN\nV1-Ziel: gleich",
                         target_sha256=sha256(job.target).hexdigest()), **changes)

    def test_dp_comparison_uses_order_even_for_matching_hash_and_ignores_free_text(self):
        job = self.install()
        path = self.path.with_name("DP Meldung.json")
        for addresses, active in (((5, 9), False), ((9, 5), False), ((5,), True)):
            with self.subTest(addresses=addresses), patch("sentinel.profibus.hardware_report.time.time",
                                                         return_value=1000):
                raw = encoded(self.dp_report(job, addresses, active=active))
                path.write_bytes(raw)
                key = self.station.prepare(self.path)["confirmation"]
                result = _command(self.station, f"dp-vergleichen {path}")
                expected = "gleich" if addresses == (5, 9) else "abweichend"
                self.assertIn(f"Stationsfolge: {expected}", result)
                self.assertIn("Zielprüfsumme: gleich", result)
                self.assertIn(f"V1-Ziel: {expected}", result)
                self.assertIn("laut Meldung freigegeben: " + ("ja" if active else "nein"), result)
                self.assertIn("keine Gerätefreigabe", result)
                self.assertNotIn("INTERN", result)
                self.assertNotIn("32768", result.split("DP-Meldung (UTC):")[1])
                with self.assertRaisesRegex(ValueError, "Keine passende"):
                    self.station.install(key)
                self.assertIs(self.station.installed, job)
                self.assertEqual(path.read_bytes(), raw)

    def test_dp_comparison_never_reuses_previous_result_or_confirms_invalid_data(self):
        job = self.install()
        path = self.path.with_name("Status.json")
        command = f"dp-vergleichen {path}"
        report = self.dp_report(job)
        raw = encoded(report)
        path.write_bytes(raw.ljust(65536))
        with patch("sentinel.profibus.hardware_report.time.time", return_value=1002.9985):
            self.assertIn("2999 ms", _command(self.station, command))
        for now in (1002.9995, 1003, 999.999):
            with self.subTest(now=now), patch("sentinel.profibus.hardware_report.time.time", return_value=now):
                with self.assertRaisesRegex(ValueError, "Vergleich nicht bestätigt"):
                    _command(self.station, command)
        legacy = report.copy()
        del legacy["target_sha256"]
        with patch("sentinel.profibus.hardware_report.time.time", return_value=1000):
            for bad in (raw.ljust(65537), encoded(legacy), encoded(dict(report, target_sha256="A" * 64)),
                        encoded(dict(report, scan_timing={})), encoded(self.dp_report(job, (5, 5))),
                        b'{"active":true,' + raw[1:]):
                path.write_bytes(bad)
                key = self.station.prepare(self.path)["confirmation"]
                with self.assertRaisesRegex(ValueError, "Vergleich nicht bestätigt"):
                    _command(self.station, command)
                with self.assertRaisesRegex(ValueError, "Keine passende"):
                    self.station.install(key)
            path.unlink()
            for linked in (False, True):
                if linked:
                    copy = path.with_name("Kopie.json")
                    copy.write_bytes(raw)
                    path.symlink_to(copy)
                with self.assertRaisesRegex(ValueError, "Vergleich nicht bestätigt"):
                    _command(self.station, command)
        self.assertIs(self.station.installed, job)

    def test_dp_comparison_rechecks_ram_before_reading_any_status(self):
        with patch("runner_service.read_hardware_report") as read:
            with self.assertRaisesRegex(ValueError, "kein Projekt"):
                _command(self.station, "dp-vergleichen Status.json")
            job = self.install()
            for path in ("", " Status.json", "Status.json ", "x\0y"):
                with self.assertRaises(ValueError):
                    _command(self.station, f"dp-vergleichen {path}")
            self.station._installed = job._replace(target=b"{}")
            with self.assertRaisesRegex(ValueError, "V1-Ziel passt nicht"):
                _command(self.station, "dp-vergleichen Status.json")
            read.assert_not_called()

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
