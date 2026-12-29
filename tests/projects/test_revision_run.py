"""Revisionsbeleg: lokales Archiv, kontrollierter Dienst, ausschließlich Speicherbus."""

from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from io import StringIO
import json
import unittest
from unittest.mock import patch

import dp_shadow
import profile_replay
from dp_profile import ProfileScan
from project_versions import PackageRevision
from sentinel.native.rust_scan import LIBRARY
from sentinel.profibus.shadow_events import ShadowEvents
from tests.monitoring.test_round_checksum import copied
from tests.profibus import test_shadow_service as service
from tests.projects import test_graph_versions as graphics
from tests.projects import test_package_versions as archive
from tests.projects.test_graph_package import CASES, write
from tests.projects.test_package_versions import encode, MAP
from tests.projects.test_project_versions import sha, seal


OPTION = "--revisionsbeleg"
LINE = "SENTINEL-REVISIONSLAUF 1 "


def bind(rows, revision_prefix, run_prefix):
    """Unabhängig vom Erzeuger: erst Runden, dann Revision mit der Laufzeile verbinden."""
    run = run_prefix + " " + sha("\n".join([run_prefix, *rows]).encode())
    revision = revision_prefix + " " + sha((revision_prefix + "\n" + run).encode())
    return ("\n".join([*rows, revision, run]) + "\n").encode()


class RevisionRun(unittest.TestCase):
    def fixture(self, cls):
        case = cls()
        self.addCleanup(case.doCleanups)
        case.setUp()
        return case

    def prepare(self, language="V2", *, space=b"", number=1):
        self.language = language
        if language == "V2":
            t = self.fixture(archive.PackageVersions)
            service.export_words(t.src)
            mapping = t.src / MAP
            mapping.write_bytes(mapping.read_bytes() + space)
            t.save()
            path = t.first
        else:
            t = self.fixture(graphics.GraphVersions)
            lang, graph, preview, _ = next(c for c in CASES if c[0] == language.lower())
            doc = json.loads(graph.CHANNELS.read_bytes())
            for row in doc["stations"] + doc["links"]:
                row["address"] -= 4
            write(t.folder, graph, preview, (graph.PROJECT.read_bytes(), encode(doc)))
            t.save(lang)
            path = t.root / lang / "0001.sentinel-rev"
        if number != 1:
            raw = encode(seal(dict(json.loads(path.read_bytes()), number=number)))
            path = path.with_name(f"{number:04d}.sentinel-rev")
            path.write_bytes(raw)
        self.path, self.raw = path, path.read_bytes()
        self.files = PackageRevision.read(path).unpack(language)[1]
        self.s = self.fixture(service.ServiceTests)
        self.s.path.write_bytes(self.files[2])
        self.marker = self.s.path.parent / dp_shadow.shadow_lock._NAME

    def invoke(self, *, expected=None, native=False, **kwargs):
        options = [OPTION, expected or sha(self.raw), "--runden-pruefsumme"]
        if native:
            options.append("--rust-scan")
        return self.s.invoke(package=True, revision=self.path, args=options + service.ARGS,
                             package_command=self.language.lower() + "-revision-pruefen", **kwargs)

    def complete(self, native=False):
        code, result, err, asks, opens = self.invoke(native=native)
        self.assertEqual((code, asks, opens, self.s.bus.dx), (0, 1, 1, 18), err)
        self.assertFalse(self.marker.exists())
        self.assertFalse(self.path.exists())  # Testterminal entfernt Original bei Bestätigung.
        self.assertEqual(result.count(LINE), 1)
        if native:
            self.assertIn("Scankern: Rust", result)
        history = copied(result)
        first, second, revision, run = history.decode().splitlines()
        prefix = LINE + f"{self.language} {self.path.stem} {sha(self.raw)} {sha(self.files[0])} {sha(self.files[1])}"
        target = sha(self.files[2])
        self.assertEqual(run.split()[3:-1], [service.STAND, "2", target, target])
        self.assertEqual(history, bind([first, second], prefix, run.rsplit(" ", 1)[0]))
        self.path.write_bytes(self.raw)
        return history

    def replay(self, history, status=0, *, language=None, options=(), expected=None):
        copy = self.s.path.parent / "Verlauf.txt"
        copy.write_bytes(history)
        out, err = StringIO(), StringIO()
        with (redirect_stdout(out), redirect_stderr(err), patch("dp_shadow._run", side_effect=AssertionError),
              patch("dp_runner.open_bus", side_effect=AssertionError),
              patch("project_versions._restore", side_effect=AssertionError)):
            code = profile_replay.main(["--revision", language or self.language, expected or sha(self.raw),
                                        *options, str(self.path), str(copy)])
        self.assertEqual(code, status, err.getvalue())
        if status == 1:
            self.assertFalse(out.getvalue())
            return err.getvalue()
        self.assertFalse(err.getvalue())
        self.assertIn("Revisionsbeleg stimmt · nur Ziel-ST nachgerechnet.", out.getvalue())
        return out.getvalue()

    def test_exact_revision_and_optional_feedback_after_close(self):
        for language in ("V2", "KOP", "FUP"):
            with self.subTest(language=language):
                self.prepare(language, number=256)
                data = self.complete()
                for copy in (data, data.rstrip(b"\n"), data.replace(b"\n", b"\r\n")):
                    result = self.replay(copy)
                    self.assertIn("Revision 0256", result)
                    self.assertIn("4 Ausgangswörter · 0 abweichend", result)
                self.replay(data, 1, language="KOP" if language == "V2" else "V2")
                if language == "V2":
                    result = self.replay(data, 4, options=("--rueckmeldung", "S1.Q0", "S3.I0"))
                    self.assertIn("Abweichung von Null:", result)

    @unittest.skipUnless(LIBRARY.is_file(), "Rust-Bibliothek fehlt")
    def test_rust_selection_and_independent_st_reference(self):
        self.prepare()
        result = self.replay(self.complete(native=True))
        self.assertIn("0 abweichend", result)

    def test_identical_target_different_mapping_or_wrapper(self):
        with patch("sentinel.profibus.shadow_events.urandom", return_value=b"X" * 8):
            self.prepare()
            first = self.complete()
            previous = self.raw
            self.prepare(space=b" ")
            second = self.complete()
        self.assertEqual(first.splitlines()[-1], second.splitlines()[-1])
        self.assertNotEqual(first.splitlines()[-2], second.splitlines()[-2])
        self.assertIn("passen nicht", self.replay(first, 1))
        self.assertIn("Sollwert", self.replay(second, 1, expected=sha(previous)))
        self.path.write_bytes(previous)
        self.replay(first, expected=sha(previous))
        self.path.write_bytes(previous + b" ")
        self.assertIn("Sollwert", self.replay(first, 1, expected=sha(previous)))
        self.assertIn("passen nicht", self.replay(first, 1, expected=sha(previous + b" ")))

    def test_mismatch_and_cancel_before_open(self):
        for fault in ("hash", "answer", "folder", "single"):
            self.prepare()
            if fault in ("folder", "single"):
                if fault == "folder":
                    for name, raw in zip((archive.ST, MAP, archive.TARGET), self.files):
                        (self.s.path.parent / name).write_bytes(raw)
                args = [OPTION, sha(self.raw), "--runden-pruefsumme", *service.ARGS]
                code, result, err, asks, opens = self.s.invoke(args=args, package=fault == "folder")
            elif fault == "hash":
                code, result, err, asks, opens = self.invoke(expected=sha(self.files[2]))
            else:
                code, result, err, asks, opens = self.invoke(answer="nein")
            self.assertEqual((code, asks, opens, self.s.bus.dx), (1, int(fault == "answer"), 0, 0), err)
            self.assertNotIn(LINE, result)
            self.assertFalse(self.marker.exists())

    def test_options_require_explicit_service_checksum_and_one_digest(self):
        self.prepare()
        good = sha(self.raw)
        base = ["--runden-pruefsumme", *service.ARGS]
        for args in ([OPTION, good, *service.ARGS], [OPTION, good, "--runden-pruefsumme", "--console"],
                     [OPTION, good, OPTION, good, *base], [OPTION, good.upper(), *base],
                     [OPTION, "f" * 63, *base], [OPTION, "g" * 64, *base]):
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit) as exc:
                dp_shadow.main(args)
            self.assertEqual(exc.exception.code, 2)

    def test_stop_or_incomplete_receipt_stays_locked_without_process_values(self):
        for fault in ("stop", "receipt", "binding"):
            self.prepare()
            original = ShadowEvents.comparison_line

            def damaged(*args, **kwargs):
                text = original(*args, **kwargs)
                return text[:-1] if fault == "receipt" else text.replace(service.STAND, "d"*32)

            with patch.object(ShadowEvents, "comparison_line", damaged):
                code, out, err, asks, opens = self.invoke(command=b"stop\n" if fault == "stop" else b"stand\n")
            self.assertEqual((code, asks, opens, self.s.bus.dx), (1, 1, 1, 15 if fault == "stop" else 18), err)
            self.assertTrue(self.marker.exists())
            self.assertNotIn(LINE, out)
            self.assertNotIn(" IW=", out)

    def test_ram_damage_after_confirmation_and_during_completion(self):
        from sentinel.projects import profile_console

        original = profile_console.select_profile
        complete = ShadowEvents.completion_report
        for moment in ("confirmation", "report"):
            for field in ("project", "channels", "profile", "revision"):
                self.prepare()
                selected = []

                def damage():
                    job, = selected
                    p = job.package
                    old = getattr(p, field)
                    changed = replace(old, raw=old.raw + b" ") if field == "revision" else old + b" "
                    # Ausschließlich am lokalen Testdoppel einen RAM-Defekt einspeisen.
                    object.__setattr__(job, "package", replace(p, **{field: changed}))

                def select(*args, **kw):
                    job = original(*args, **kw)
                    selected.append(job)
                    return job

                def report(*args):
                    result = complete(*args)
                    damage()
                    return result

                with self.subTest(moment=moment, field=field), patch.object(profile_console, "select_profile", select):
                    if moment == "confirmation":
                        code, out, err, asks, opens = self.invoke(after_confirm=damage)
                    else:
                        with patch.object(ShadowEvents, "completion_report", report):
                            code, out, err, asks, opens = self.invoke()
                    ran = moment == "report"
                    self.assertEqual((code, asks, opens, self.s.bus.dx), (1, 1, int(ran), 18 if ran else 0), err)
                    self.assertEqual(self.marker.exists(), ran)
                    self.assertNotIn(LINE, out)
                    self.assertNotIn(" IW=", out)

    def test_late_stop_does_not_issue_receipts_after_output(self):
        self.prepare()
        original = dp_shadow.write_line

        def late(stream, text):
            original(stream, text)
            if " IW=" in text:
                self.assertTrue(self.s.bus.closed)
                self.assertTrue(self.marker.exists())
                self.s.terminal.read.side_effect = lambda _: b"stop\n"

        with patch.object(dp_shadow, "write_line", late):
            code, out, err, asks, opens = self.invoke(late_report=True)
        self.assertEqual((code, asks, opens, self.s.bus.dx), (1, 1, 1, 18))
        self.assertTrue(self.marker.exists())
        self.assertIn(" IW=", out)
        self.assertIn("Ausstehende Terminaleingabe", err)
        self.assertNotIn(LINE, out)

    def test_no_receipts_until_marker_removed_and_adapter_closed(self):
        self.prepare()
        write_line = dp_shadow.write_line
        steps = []

        def observe(stream, text):
            if LINE in text or " IW=" in text:
                steps.append((LINE in text, self.s.bus.closed, self.marker.exists()))
            write_line(stream, text)

        with patch.object(dp_shadow, "write_line", observe):
            self.complete()
        self.assertEqual(steps, [(False, True, True), (True, True, False)])

    def test_swapped_or_changed_rows_and_hashes_never_scan(self):
        self.prepare()
        data = self.complete()
        first, second, revision, run = data.decode().splitlines()
        with patch.object(ProfileScan, "evaluate", side_effect=AssertionError):
            for altered in ([first, second, run], [first, second, run, revision],
                            [first, second, revision, revision, run], [second, first, revision, run],
                            [first, second, revision[:-1], run], [first, second, revision, run[:-1]],
                            [first, second, revision, run.replace("MISCHLAUF 2", "MISCHLAUF 1")]):
                self.replay("\n".join(altered).encode(), 1)
            for index in (2, 3):
                for pos in range(2, len(data.splitlines()[index].split())):
                    lines = data.splitlines()
                    fields = lines[index].split()
                    fields[pos] = b"x" * len(fields[pos])
                    lines[index] = b" ".join(fields)
                    self.replay(b"\n".join(lines), 1)
            # Gültig neu berechnete Summen ohne RAM-Bezug oder mit fremdem Ziel.
            for pos in (3, 5, 6):
                fields = run.split()[:-1]
                fields[pos] = "-" if pos == 3 else "0" * 64
                self.replay(bind([first, second], revision.rsplit(" ", 1)[0], " ".join(fields)), 1)

    def test_round_boundaries_and_transplant_between_runs(self):
        self.prepare()
        first, _, revision, run = self.complete().decode().splitlines()
        prefix = revision.rsplit(" ", 1)[0]
        copies = []
        for n in (1, 256):
            rows = [first.replace("#1 +0.", f"#{i+1} +{i}.") for i in range(n)]
            fields = run.split()[:-1]
            fields[4] = str(n)
            history = bind(rows, prefix, " ".join(fields))
            self.assertIn(f"{n} Rechenrunden · {2*n} Ausgangswörter · 0 abweichend", self.replay(history))
            copies.append(history.splitlines())
        copies[1][-2] = copies[0][-2]
        self.assertIn("passen nicht", self.replay(b"\n".join(copies[1]), 1))

    def test_invalid_offline_mode_rejected_before_file_access(self):
        expected = "a" * 64
        valid = ["--revision", "V2", expected]
        for flags in (["--revision", "ST", expected], ["--revision", "V2", expected.upper()],
                      [*valid, *valid], [*valid, "--rust-scan"], [*valid, "--kop-paket"]):
            with (redirect_stderr(StringIO()), patch.object(profile_replay, "read_regular_file",
                                                           side_effect=AssertionError), self.assertRaises(SystemExit) as exc):
                profile_replay.main([*flags, "nicht-öffnen", "kein-Verlauf"])
            self.assertEqual(exc.exception.code, 2)

    def test_recomputed_checksums_do_not_hide_wrong_st_word(self):
        self.prepare()
        first, second, revision, run = self.complete().decode().splitlines()
        changed = first.replace("berechnet=1 ·", "berechnet=0 ·", 1)
        self.assertNotEqual(first, changed)
        edited = bind([changed, second], revision.rsplit(" ", 1)[0], run.rsplit(" ", 1)[0])
        self.assertIn("1 abweichend", self.replay(edited, 3))

    def test_wrong_commit_time_prevents_revision_replay(self):
        self.prepare()
        data = self.complete()
        calculate = ProfileScan.evaluate

        def delayed(scan, replies, *, now_ns, **kwargs):
            return calculate(scan, replies, now_ns=now_ns + 1, **kwargs)

        with patch.object(ProfileScan, "evaluate", delayed):
            self.assertIn("Revisionslauf: Prozessabbild nicht bestätigt.", self.replay(data, 1))

    def test_stop_or_last_input_damage_in_replay(self):
        self.prepare()
        data = self.complete()
        stop = ProfileScan.stop
        for fault in ("skip", "iw", "extra"):
            def damage(scan):
                if fault != "skip":
                    stop(scan)
                    if fault == "iw":
                        scan._core._inputs[1] ^= 1
                    else:
                        scan._core.scan(scan._core._inputs.copy(), now_ns=999999999)

            with patch.object(ProfileScan, "stop", damage):
                self.assertIn("STOP", self.replay(data, 1))
