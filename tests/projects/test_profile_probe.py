"""V2-Signalprobe der STOP-Konsole: nur die installierten Bytes, keine Geräte."""

from contextlib import ExitStack
from dataclasses import replace
from hashlib import sha256
from io import StringIO
import json
import unittest
from unittest.mock import patch

import dp_profile
import dp_shadow
import profile_map
from sentinel.native.rust_scan import LIBRARY, RustScan
from sentinel.projects import profile_console as cli
from tests.projects import test_graph_package as graphs
from tests.projects import test_profile_package as packages
from tests.projects import test_profile_revision as revisions
from tests.services import test_runner_preview_service as http


class Probe(unittest.TestCase):
    def setUp(self):
        self.case = self.fixture(packages.PackageTests)
        self.station = self.case.station

    def fixture(self, cls):
        case = cls()
        self.addCleanup(case.doCleanups)
        case.setUp()
        return case

    def install(self, backend=None):
        offer = self.station.prepare_package(self.case.folder, rust_backend=backend)
        return self.station.install(offer.confirmation)

    def probe(self, job, signals):
        return cli._command(self.station, f"v2-probe {job.installation} {signals}")

    def check_sample(self, job, active, expected):
        p = job.package
        data = dict(source=p.project.decode(), mapping=p.channels.decode(), review=p.review, active=active)
        reply = http.RunnerPreviewServiceTest().request(path=http.PROBE, raw=http.encoded(data), status=200)
        self.assertEqual(reply["stations"], expected)
        body = json.dumps([p.review, active, expected], separators=(",", ":")).encode()
        digest = sha256(b"sentinel-profile-probe-v1\n" + body).hexdigest()
        self.assertEqual(reply["sample_sha256"], digest)
        with ExitStack() as stack:
            for name in ("builtins.open", "io.open", "os.open", "os.stat", "socket.socket",
                         "subprocess.Popen", "dp_runner.open_bus",
                         "sentinel.profibus.live_wire._pinned_port"):
                stack.enter_context(patch(name, side_effect=AssertionError(name)))
            stack.enter_context(patch.object(dp_shadow, "_run", side_effect=AssertionError))
            text = self.probe(job, " ".join(active) or "-")
        self.assertTrue(text.startswith("STOP · RAM-Stand " + job.installation + "\n"))
        self.assertIn("V2-Paket", text)
        self.assertIn(p.review, text)
        self.assertIn("beide Prüfkerne in STOP", text)
        self.assertTrue(text.endswith("Signalprobe SHA-256: " + digest))
        self.assertNotIn("SENTINEL-MISCH", text)
        for a, iw, qw in expected:
            last = "ohne Q" if qw is None else f"Soll-QW={qw}"
            self.assertIn(f"S{a} · Eingangsbytes={iw} · {last}\n", text)
        self.assertIs(self.station.installed, job)
        return text

    def test_folder_and_revision_without_files_match_http_and_hex(self):
        for fixture in (self.case, self.fixture(revisions.RevisionTests)):
            self.station = fixture.station
            job = fixture.install()
            if fixture is self.case:
                for path in self.case.folder.iterdir():
                    path.unlink()
            else:
                fixture.path.unlink()
            for bit in (0, 1, 0):
                iw = "00000080" if bit else "00000000"
                expected = [[5, "0000", 0], [6, "0000", bit << 15], [7, iw, None]]
                text = self.check_sample(job, ["Start"] if bit else [], expected)
                self.assertIn(f"Start · S5.I0 → S7.I31 = {bit}\n", text)
                self.assertIn(f"Lampe · S5.Q0 → S6.Q15 = {bit}\n", text)
                old = cli._command(self.station, f"probe {job.installation} S5:0000 S6:0000 S7:{iw}")
                self.assertIn(f"S6 · 0x0017 · E/A 2/2 Byte · Eingang=00 00 · berechnet={bit << 15}", old)

    def test_zero_is_an_input_not_a_forced_output(self):
        project = self.case.source.replace(b"Lampe := Start", b"Lampe := NOT Start")
        mapping = json.loads(self.case.mapping)
        mapping["project_sha256"] = sha256(project).hexdigest()
        channels = json.dumps(mapping).encode()
        self.case.write(project, channels, profile_map.export_bytes(project, channels))
        job = self.install()
        result = self.probe(job, "-")
        self.assertIn("S6 · Eingangsbytes=0000 · Soll-QW=32768", result)
        self.assertIn("WARNUNG: Bei Eingängen 0 wären Ausgänge EIN.", result)
        self.assertIn("S6 · Eingangsbytes=0000 · Soll-QW=0\n", self.probe(job, "Start"))

    def test_named_images_and_order(self):
        packages.export_words(self.case.folder)
        job = self.install()
        names = ["SignalI31", "SignalI1", "SignalI16", "SignalI0"]
        expected = [[1, "0000", 3], [2, "0000", 32769], [3, "03000180", None]]
        a, b = [self.check_sample(job, order, expected) for order in (names, names[::-1])]
        self.assertEqual(a.splitlines()[:-1], b.splitlines()[:-1])
        self.assertNotEqual(a.splitlines()[-1], b.splitlines()[-1])

    def test_full_source_and_map_with_256_symbols_and_32_stations(self):
        stations = [dict(address=i + 1, ident=23) for i in range(32)]
        symbols, links, lines, active = [], [], [], []
        for i in range(128):
            for port in ("I", "Q"):
                name = f"Signal{port}{i}"
                symbols.append(dict(name=name, address=100 + i // 16, port=port, bit=i % 16))
                links.append(dict(symbol=name, address=1 + i // 4, port=port, bit=i % 4))
            active.append(f"SignalI{i}")
            lines.append(f"SignalQ{i} := SignalI{i};")
        source = json.dumps(dict(version=2, addresses=list(range(100, 108)), program="\n".join(lines),
                                 symbols=symbols)).encode().ljust(65536)
        channels = json.dumps(dict(format="sentinel-profile-map", version=1, master=0, stations=stations,
                                   project_sha256=sha256(source).hexdigest(), links=links)).encode().ljust(65536)
        self.case.write(source, channels, profile_map.export_bytes(source, channels))
        expected = [[a, "0f00", 15] for a in range(1, 33)]
        for backend in ([None, RustScan()] if LIBRARY.is_file() else [None]):
            job = self.install(backend)
            message = self.check_sample(job, active, expected)
            self.assertEqual(message.count(" = 1\n"), 256)
            self.assertIn("RAM-Ziel " + ("Rust" if backend else "Python"), message)
            short = " ".join(f"@S{100 + i // 16}.I{i % 16}" for i in range(128))
            self.assertEqual(self.probe(job, short), message)

    def test_identity_pending_offer_and_wrong_languages(self):
        with self.assertRaisesRegex(ValueError, "RAM-Stand fehlt"):
            cli._command(self.station, "v2-probe")
        single = self.station.install(self.station.prepare(self.case.profile)["confirmation"])
        with self.assertRaisesRegex(ValueError, "V2-Paket"):
            self.probe(single, "-")
        job = self.install()
        with self.assertRaisesRegex(ValueError, "RAM-Stand fehlt"):
            self.probe(single, "Start")
        offer = self.station.prepare_package(self.case.folder)
        with self.assertRaisesRegex(ValueError, "Offene Übernahme"):
            self.probe(job, "-")
        with self.assertRaisesRegex(ValueError, "Keine passende"):
            self.station.install(offer.confirmation)
        for name, graph, preview, _ in graphs.CASES:
            graphs.write(self.case.folder, graph, preview)
            offer = self.station.prepare_package(self.case.folder, name.upper())
            other = self.station.install(offer.confirmation)
            with self.assertRaisesRegex(ValueError, "V2-Paket"):
                self.probe(other, "-")

    def test_long_symbol_short_form_preserves_hash_and_line_limit(self):
        name = "T" * 4100
        source = self.case.source.replace(b"Start", name.encode())
        mapping = json.loads(self.case.mapping)
        mapping["project_sha256"] = sha256(source).hexdigest()
        mapping["links"][0]["symbol"] = name
        channels = json.dumps(mapping).encode()
        self.case.write(source, channels, profile_map.export_bytes(source, channels))
        job = self.install()
        command = f"v2-probe {job.installation} "
        with self.assertRaisesRegex(ValueError, "zu lang"):
            cli.select_profile(StringIO(command + name + "\n"), StringIO())
        data = dict(source=source.decode(), mapping=channels.decode(), review=job.package.review, active=[name])
        reply = http.RunnerPreviewServiceTest().request(path=http.PROBE, raw=http.encoded(data), status=200)
        report = self.probe(job, "@S5.I0")
        self.assertIn("Soll-QW=32768", report)
        self.assertTrue(report.endswith(reply["sample_sha256"]))
        data["active"] = ["@S5.I0"]
        http.RunnerPreviewServiceTest().request(path=http.PROBE, raw=http.encoded(data), status=400)

    def test_reject_ambiguous_names_and_spacing(self):
        job = self.install()
        self.assertEqual(self.probe(job, "Start"), self.probe(job, "@S5.I0"))
        for arg in ("", "start", "Lampe", "S7.I31", "Start Start", " Start", "Start ", "- Start",
                    "@S5.I0 Start", "@S5.Q0", "@S7.I31", "@S5.I1", "@S05.I0", "@s5.i0",
                    "Start\t", "Start  Start", "Start -", "../Datei", " ".join(["Start"] * 257)):
            with self.subTest(arg=arg[:20]), self.assertRaises(ValueError):
                self.probe(job, arg)
            self.assertIs(self.station.installed, job)

    def test_package_bindings_and_substitution(self):
        job = self.install()
        p = job.package
        for field in ("project", "channels", "profile", "review", "report"):
            old = getattr(p, field)
            changed = old + (b" " if isinstance(old, bytes) else " ")
            self.station._installed = replace(job, package=replace(p, **{field: changed}))
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.probe(job, "-")
        for method in ("verify", "report"):
            self.station._installed = job
            owner, attr = (cli._PackageJob, "verify") if method == "verify" else (cli, "_status")
            original = getattr(owner, attr)

            def swap(*args):
                result = original(*args)
                self.station._installed = replace(job)
                return result

            with patch.object(owner, attr, swap), self.assertRaisesRegex(ValueError, "ersetzt"):
                self.probe(job, "Start")

    def test_installed_bytes_and_plan_checked_before_execution(self):
        job = self.install()
        p = job.package
        for raw, review in ((job.target + b" ", p.review), (job.target, "0" * 64)):
            with self.assertRaisesRegex(ValueError, "RAM-Ziel"):
                profile_map.probe_package(p.project, p.channels, raw, review, [])
        original = dp_profile.ProfileScan.__init__
        actual = []

        def observe(scan, raw, **kw):
            if raw is job.target:
                actual.append(scan)
            original(scan, raw, **kw)

        with patch.object(dp_profile.ProfileScan, "__init__", observe):
            self.probe(job, "Start")
            self.assertEqual(len(actual), 1)
            self.assertTrue(actual[0].stopped_at_zero(0, inputs={5: 0, 6: 0, 7: 1 << 31}, scans=1))
            get = dp_profile.ProfileScan.assignments
            with patch.object(dp_profile.ProfileScan, "assignments", lambda s: () if s in actual else get(s)), \
                    patch("runtime.Runtime.enable_rust_scan", side_effect=AssertionError), \
                    self.assertRaisesRegex(ValueError, "Scanplan"):
                profile_map.probe_package(p.project, p.channels, job.target, p.review, [], rust_backend=object())
            self.assertEqual(len(actual), 2)
            self.assertEqual(actual[-1].stop_generation, 0)

    def test_no_partial_console_result_on_failed_probe(self):
        job = self.install()
        out = StringIO()
        data = StringIO(f"v2-probe {job.installation} Start\nende\n")
        with patch.object(cli, "ProfileStation", return_value=self.station), \
                patch.object(dp_profile.ProfileScan, "preview_image", side_effect=ValueError("intern")):
            self.assertIsNone(cli.select_profile(data, out))
        self.assertIn("Abgelehnt:", out.getvalue())
        for marker in ("intern", "Signalprobe SHA-256", "Eingangsbytes=", "STOP · RAM-Stand"):
            self.assertNotIn(marker, out.getvalue())

    def test_bad_commit_or_stop_on_either_core_withholds_result(self):
        job = self.install()
        original = profile_map._probe
        for side in ("source", "target"):
            for fault in ("skip", "double", "stop-tick", "iw", "qw", "restart", "interrupt"):
                cores = []

                def inject(pair, active):
                    cores.extend((pair.runtime, pair.scan._core))
                    core = pair.runtime if side == "source" else pair.scan._core
                    scan, mode = core.scan, core.set_mode
                    stops = []

                    def run(*args, **kw):
                        if fault == "skip":
                            return dict.fromkeys(core.addresses, 0)
                        if fault == "double":
                            scan(*args, **kw)
                        return scan(*args, **kw)

                    def switch(state, **kw):
                        if state != "STOP":
                            return mode(state, **kw)
                        stops.append(state)
                        if fault == "interrupt" and len(stops) == 1:
                            raise KeyboardInterrupt
                        mode("STOP")
                        a = core.addresses[0]
                        if fault == "stop-tick":
                            scan(dict.fromkeys(core.addresses, 0), now_ns=1)
                        if fault == "iw":
                            core._inputs[a] ^= 1
                        if fault == "qw":
                            core._outputs[a] = 1
                        if fault == "restart":
                            mode("RUN")

                    with patch.object(core, "scan", run), patch.object(core, "set_mode", switch):
                        return original(pair, active)

                error = KeyboardInterrupt if fault == "interrupt" else ValueError
                with self.subTest(side=side, fault=fault), patch.object(profile_map, "_probe", inject):
                    with self.assertRaises(error):
                        self.probe(job, "-")
                    self.assertEqual(len(cores), 2)
                    self.assertTrue(all(c.stop_generation >= 1 for c in cores))
                    if fault != "restart":
                        self.assertEqual([c.mode for c in cores], ["STOP", "STOP"])
                    self.assertIs(self.station.installed, job)

    @unittest.skipUnless(LIBRARY.is_file(), "Rust-Bibliothek fehlt")
    def test_only_installed_target_uses_selected_backend_and_no_native_retry(self):
        for large, force in ((False, False), (False, True), (True, False)):
            if large:
                packages.export_words(self.case.folder)
            backend = RustScan(force=force)
            job = self.install(backend)
            active = "SignalI31" if large else "Start"
            expected = "Rust" if large or force else "Python"
            fn = backend._execute_dp
            with patch.object(backend, "_execute_dp", wraps=fn) as execute:
                self.assertIn(f"Quelle Python · RAM-Ziel {expected}", self.probe(job, active))
                # Nullbild und DP-Prüfmuster bei Bindung, erst dann der eine RUN-Scan.
                self.assertEqual(execute.call_count, 3 if expected == "Rust" else 0)
            if expected == "Rust":
                for status in (0, 1):
                    calls = []

                    def fail_scan(*args):
                        calls.append(args[4])
                        if len(calls) <= 2:
                            return fn(*args)
                        if status == 0:
                            # Dekodierte Eingänge intakt lassen, falsches Q im Wertebereich.
                            self.assertEqual(fn(*args), 0)
                            args[6][4] = 0
                        return status

                    with patch.object(backend, "_execute_dp", side_effect=fail_scan):
                        with self.assertRaisesRegex(ValueError, "Kein Ergebnis"):
                            self.probe(job, active)
                        self.assertEqual(len(calls), 3)
                        self.assertEqual(calls[-1], bytes(7) + b"\x80")
