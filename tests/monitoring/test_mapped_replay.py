"""V2-Original an bestätigten historischen Eingängen, nur synthetische Dateien und Speicherbus."""

from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import profile_replay as replay
from runtime import Runtime, ScanError
from sentinel.monitoring import mapped_probe
from sentinel.native import rust_mapped
from sentinel.native.rust_scan import LIBRARY, RustScan
from tests.monitoring.test_round_checksum import CHECKED, copied, seal
from tests.monitoring.test_ton_replay import history
from tests.profibus.test_shadow_mapped import options
from tests.projects.test_mapped_cycle import pair
from tests.projects.test_profile_replay import PROFILE, HISTORY, RAW
from tests.projects import test_revision_run as revisions


FLAG = "--ea-probe"
RUST = "--rust-vergleich"


def rows(text):
    return [s for s in text.splitlines() if s.startswith("E/A #")]


class OriginalReplay(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.source, self.mapping = pair("einschaltzeit")
        self.target, self.data = PROFILE, CHECKED
        self.mode = []

    def prepare(self, language="V2", rounds=4):
        case = revisions.RevisionRun()
        self.addCleanup(case.doCleanups)
        case.prepare(language, number=256)
        digest = revisions.sha(case.raw)
        config = options(case.s.path.parent, rounds=rounds)
        self.source, self.mapping = map(Path, config["args"][1:3])
        self.mode = ["--revision", language, digest]
        config["args"] = ["--revisionsbeleg", digest, *config["args"]]
        code, result, err, asks, opens = case.s.invoke(
            package=True, package_command=language.lower()+"-revision-pruefen", revision=case.path, **config)
        self.assertEqual((code, asks, opens, case.s.bus.dx), (0, 1, 1, 3*(rounds+4)), err)
        self.assertTrue(case.s.bus.closed)
        self.assertFalse(case.marker.exists())
        self.target = case.path
        self.target.write_bytes(case.raw)
        self.data = self.folder / "verlauf.txt"
        self.data.write_bytes(copied(result))
        return rows(result)

    def cli(self, *extra, code=0, output=None):
        out = output if output is not None else StringIO()
        err = StringIO()
        args = [*self.mode, FLAG, str(self.source), str(self.mapping), *extra, str(self.target), str(self.data)]
        with (redirect_stdout(out), redirect_stderr(err), patch("dp_shadow._run", side_effect=AssertionError),
              patch("dp_runner.open_bus", side_effect=AssertionError),
              patch("project_versions._restore", side_effect=AssertionError),
              patch("profile_map._export_new", side_effect=AssertionError)):
            try:
                status = replay.main(args)
            except SystemExit as exc:
                status = exc.code
        self.assertEqual(status, code, err.getvalue())
        if code:
            if output is None:
                self.assertEqual(out.getvalue(), "")
            return err.getvalue()
        self.assertFalse(err.getvalue())
        return out.getvalue()

    def test_example_and_separate_pair(self):
        text = self.cli()
        self.assertLess(text.index("ST-STOP bestätigt."), text.index("Getrennte V2-ST-Originalprobe"))
        self.assertIn("kein Nachweis einer damaligen E/A-Probe", text)
        self.assertIn("10 Ausgangswörter · 0 abweichend", text)
        self.assertIn("Rundenprüfsumme bindet weder", text)
        for path in (self.source, self.mapping, self.target, self.data):
            self.assertIn(sha256(path.read_bytes()).hexdigest(), text)
        self.assertEqual(rows(text), [f"E/A #{i} +{t}.000000 ms · S5 Soll-QW=0 · S6 Soll-QW={q} · S7 ohne Q"
                                      for i, (t, q) in enumerate(zip((0, 40, 90, 150, 200), (0, 0, 0, 32768, 0)), 1)])
        self.source, self.mapping = pair()
        other = self.cli("--runden-pruefsumme")
        self.assertEqual(other.count("S6 Soll-QW=0"), 5)
        self.assertEqual(text.split("Getrennte")[0], other.split("Getrennte")[0])

    def test_ton_and_ctu_example_reset_priority(self):
        self.source, self.mapping = pair()
        self.data = CHECKED.with_name("zeitzaehler.verlauf-v2.txt")
        for flags in ([], [RUST]) if LIBRARY.is_file() else ([],):
            text = self.cli(*flags)
            self.assertIn("14 Ausgangswörter · 0 abweichend", text)
            expected = [(0, 0)] * 4 + [(8, 32768)] * 2 + [(0, 32768)]
            self.assertEqual(rows(text), [f"E/A #{i+1} +{250*i}.000000 ms · S5 Soll-QW={a} · "
                                          f"S6 Soll-QW={b} · S7 ohne Q" for i, (a, b) in enumerate(expected)])

    def test_each_revision_matches_service(self):
        for language in ("V2", "KOP", "FUP"):
            with self.subTest(language=language):
                expected = self.prepare(language)
                self.assertEqual(len(expected), 4)
                for data in (self.data.read_bytes().strip(), self.data.read_bytes().replace(b"\n", b"\r\n")):
                    self.data.write_bytes(data)
                    text = self.cli()
                    self.assertIn(f"{language} · Revision 0256", text)
                    self.assertIn("Die Revision bindet weder das separate Originalpaar", text)
                    self.assertIn("nur Ziel-ST nachgerechnet", text)
                    self.assertEqual(rows(text), expected)
                    self.assertEqual(text.count("S1 Soll-QW=8"), 4)
                    self.assertEqual(text.count("S2 Soll-QW=32768"), 2)
                    self.assertIn(sha256(data).hexdigest(), text)

    def test_mode_errors_before_io(self):
        with patch.object(replay, "read_regular_file", side_effect=AssertionError):
            for args in ([FLAG, "p", "m"], ["--ton", "p", "m"], ["--kop-paket"], ["--fup-paket"],
                         ["--grafik-revision", "FUP", "0"*64], ["--rueckmeldung", "S5.Q0", "S5.I0"],
                         ["--rust-scan"], ["--rust-ea"], ["--revision", "V2", "0"*64]):
                self.cli(*args, code=2)

    def test_reject_unconfirmed_history_before_pair_io(self):
        read = replay.read_regular_file

        def guarded(path, limit):
            self.assertNotIn(str(path), {str(self.source), str(self.mapping)})
            return read(path, limit)

        self.data = self.folder / "verlauf.txt"
        self.target = self.folder / "profil.json"
        self.target.write_bytes(RAW)
        with (patch.object(replay, "read_regular_file", guarded),
              patch.object(mapped_probe, "compare", side_effect=AssertionError)):
            for data in (HISTORY.read_bytes(), CHECKED.read_bytes().replace(b"IW=0", b"IW=1", 1),
                         seal(HISTORY.read_bytes().replace(b"berechnet=0", b"berechnet=1", 1))):
                self.data.write_bytes(data)
                self.cli(code=1)
            self.data.write_bytes(CHECKED.read_bytes())
            self.target.write_bytes(RAW + b" ")
            self.assertIn("Originaldatei", self.cli(code=1))
        self.prepare(rounds=2)
        original = self.data.read_bytes()
        a, b, rev, run = original.decode().splitlines()
        with patch.object(replay, "read_regular_file", guarded):
            for lines in ([a, b, run], [a, b, run, rev], [a, b, rev[:-1], run], [b, a, rev, run]):
                self.data.write_bytes("\n".join(lines).encode())
                self.cli(code=1)
            changed = a.replace("berechnet=1 ·", "berechnet=0 ·", 1)
            self.assertNotEqual(a, changed)
            self.data.write_bytes(revisions.bind([changed, b], rev.rsplit(" ", 1)[0], run.rsplit(" ", 1)[0]))
            self.assertIn("ST-Nachrechnung abweichend", self.cli(code=1))
            self.data.write_bytes(original)
            self.target.write_bytes(self.target.read_bytes()+b" ")
            self.assertIn("Sollwert", self.cli(code=1))

    def test_both_stops_and_load_order(self):
        self.prepare(rounds=2)
        change = Runtime.set_mode
        for address in (3, 5):
            for damage in ("iw", "time", "tick"):
                def stop(core, mode, **kwargs):
                    change(core, mode, **kwargs)
                    if mode == "STOP" and address in core.addresses:
                        if damage == "iw":
                            core._inputs[address] ^= 1
                        elif damage == "time":
                            core._last_scan_ns = 0
                        else:
                            core.scan(core._inputs.copy(), now_ns=45_000_000)

                with (self.subTest(address=address, damage=damage), patch.object(Runtime, "set_mode", stop),
                      patch.object(replay, "read_regular_file", wraps=replay.read_regular_file) as read):
                    self.cli(code=1)
                    paths = [self.data] if address == 3 else [self.data, self.source, self.mapping]
                    self.assertEqual([Path(c.args[0]) for c in read.call_args_list], paths)

    def test_plan_and_byte_binding_before_original_scan(self):
        doc = json.loads(self.mapping.read_bytes())
        self.mapping = self.folder / "mapping.json"
        with (patch.object(mapped_probe.MappedProbe, "feed", side_effect=AssertionError),
              patch("sentinel.native.rust_scan.RustScan", side_effect=AssertionError)):
            for change in (dict(master=9), dict(stations=doc["stations"][::-1]),
                           dict(project_sha256="0"*64), dict(links=doc["links"][:-1])):
                self.mapping.write_text(json.dumps({**doc, **change}))
                self.cli(RUST, code=1)

    def test_deep_original_rejected_even_with_recursive_decoder(self):
        doc = json.loads(self.mapping.read_bytes())
        self.source = self.folder / "projekt.json"
        self.source.write_bytes(b"["*2000 + b"]"*2000)
        doc["project_sha256"] = sha256(self.source.read_bytes()).hexdigest()
        self.mapping = self.folder / "kanal.json"
        self.mapping.write_text(json.dumps(doc))
        with patch.object(json.scanner, "make_scanner", json.scanner.py_make_scanner):
            self.cli(code=1)

    def test_missing_backend_cannot_count_as_rust_comparison(self):
        with patch("sentinel.native.rust_scan.RustScan", return_value=None):
            self.assertIn("Kein Ersatzlauf", self.cli(RUST, code=1))

    def test_count_and_timer_boundaries(self):
        self.data = self.folder / "verlauf.txt"
        for count in (1, 256):
            stamps = ([0, 0, 59_999_999, 60_000_000] + [60_000_000]*252)[:count]
            self.data.write_bytes(history(stamps, [1]*count))
            text = self.cli()
            self.assertEqual(len(rows(text)), count)
            self.assertEqual(text.count("S6 Soll-QW=32768"), max(0, count-3))
        self.data.write_bytes(history([0, 300_000_000], [1, 1]))
        self.cli(code=1)
        for end, code in ((9_999_999_999, 0), (10_000_000_000, 1)):
            self.data.write_bytes(history([250_000_000*i for i in range(40)]+[end], [1]*41))
            self.cli(code=code)

    def test_altered_result_or_stop_during_result(self):
        result = mapped_probe.MappedProbe.result
        for fault in ("reverse", "restart"):
            jobs = []

            def damage(probe):
                jobs.append(probe)
                data = result(probe)
                if fault == "restart":
                    probe._project.core.set_mode("RUN")
                    return data
                return data[::-1]

            with patch.object(mapped_probe.MappedProbe, "result", damage):
                self.cli(code=1)
            self.assertEqual(jobs[0]._project.core.mode, "STOP")
            with self.assertRaises(ValueError):
                jobs[0].result()

    def test_interruption_and_short_output(self):
        out = StringIO()
        with (patch.object(mapped_probe.MappedProbe, "feed", side_effect=KeyboardInterrupt) as feed,
              self.assertRaises(KeyboardInterrupt)):
            self.cli(output=out)
        self.assertEqual(feed.call_count, 1)
        self.assertFalse(out.getvalue())

        class Short(StringIO):
            def write(self, text):
                return super().write(text[:-1])

        self.assertIn("Bericht verwerfen", self.cli(code=1, output=Short()))

    @unittest.skipUnless(LIBRARY.is_file(), "Rust-Bibliothek lokal bauen")
    def test_separate_native_pass_with_two_projections(self):
        self.prepare("KOP", rounds=2)
        reference = self.cli()
        events, calls = [], []
        scan, project = Runtime.scan, rust_mapped._load()

        def observe(core, image, *, now_ns):
            if events and events[-1][0] is not core:
                self.assertTrue(events[-1][0].confirms_stop(events[-1][0].addresses, 0, scans=2))
            events.append((core, now_ns))
            return scan(core, image, now_ns=now_ns)

        def project_bits(plan, *args):
            calls.append(plan[0])
            return project(plan, *args)

        with patch.object(Runtime, "scan", observe), patch.object(rust_mapped, "_load", return_value=project_bits):
            text = self.cli(RUST)
        self.assertEqual([(core.addresses, core.native_scan_bound, t) for core, t in events],
                         [(a, native, t) for a, native in (((1, 2, 3), False), ((5,), False), ((5,), True))
                          for t in (0, 45_000_000)])
        self.assertEqual(calls, [0, 1, 0, 1])
        self.assertTrue(events[-1][0].confirms_stop((5,), 0, scans=2))
        self.assertEqual(text.replace("Python und Rust gleich (Scankern und E/A)", "Python"), reference)

    @unittest.skipUnless(LIBRARY.is_file(), "Rust-Bibliothek lokal bauen")
    def test_in_range_native_difference_never_published(self):
        backend = RustScan(force=True)
        execute = backend._execute_blocks

        def altered(*args):
            status = execute(*args)
            if args[-1] == 150_000_000:
                args[3][0] ^= 1
            return status

        with (patch("sentinel.native.rust_scan.RustScan", return_value=backend),
              patch.object(backend, "_execute_blocks", altered)):
            self.assertIn("unterschiedliche E/A-Folgen", self.cli(RUST, code=1))

    @unittest.skipUnless(LIBRARY.is_file(), "Rust-Bibliothek lokal bauen")
    def test_native_missing_or_failed_never_retries(self):
        with patch.object(Runtime, "enable_rust_scan", return_value=False):
            self.assertIn("Kein Ersatzlauf", self.cli(RUST, code=1))
        with patch.object(rust_mapped, "_load", side_effect=ScanError("Testfehler")):
            self.cli(RUST, code=1)
        backend = RustScan(force=True)
        with (patch("sentinel.native.rust_scan.RustScan", return_value=backend),
              patch.object(backend, "_execute_blocks", return_value=1) as execute):
            self.cli(RUST, code=1)
            self.assertEqual(execute.call_count, 1)
