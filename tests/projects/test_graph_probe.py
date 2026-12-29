"""Symbolische Einzelbilder der tatsächlich installierten KOP-/FUP-Pakete."""

from contextlib import ExitStack
from dataclasses import replace
from hashlib import sha256
from io import StringIO
import json
import unittest
from unittest.mock import patch

import dp_profile
import profile_map
from sentinel.native.rust_scan import LIBRARY, RustScan
from sentinel.projects import profile_console as cli
from tests.projects import test_graph_package as graphs, test_graph_revision as revisions


NAMES = {"kop": ["Start", "Freigabe", "Hand", "Sperre"], "fup": ["Wahl", "Links", "Rechts"]}


class GraphProbe(unittest.TestCase):
    def setUp(self):
        self.case = graphs.GraphPackages()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.station = self.case.station

    def install(self, case, *, backend=None, pair=None):
        language, graph, preview, _ = case
        paths = graphs.write(self.case.folder, graph, preview, pair)
        job = self.case.install(language, backend)
        for path in paths:
            path.unlink()
        return job

    def probe(self, job, signals):
        return cli._command(self.station, f"{job.package.language.lower()}-probe {job.installation} {signals}")

    def check_examples(self, backend=None):
        for case in graphs.CASES:
            lang, _, _, count = case
            job = self.install(case, backend=backend)
            for mask in range(count):
                with self.subTest(lang=lang, mask=mask), ExitStack() as stack:
                    for name in ("builtins.open", "io.open", "os.open", "os.stat", "socket.socket",
                                 "subprocess.Popen", "profile_transfer._send", "project_versions._restore"):
                        stack.enter_context(patch(name, side_effect=AssertionError(name)))
                    active = [name for i, name in enumerate(NAMES[lang]) if mask & (1 << i)]
                    report = self.probe(job, " ".join(active) or "-")
                    shorthand = " ".join(f"@S5.I{i}" for i in range(len(NAMES[lang])) if mask & (1 << i))
                    self.assertEqual(self.probe(job, shorthand or "-"), report)
                    self.assertIn(f"Maske {mask} · Wahrheitstabelle der Originalgrafik bestätigt", report)
                    self.assertIn("beide Prüfkerne in STOP", report)
                    self.assertIn(f"STOP · RAM-Stand {job.installation}", report)
                    self.assertNotIn("SENTINEL-", report)
                    lamp = int(mask in ((3, 5, 7) if lang == "kop" else (3, 4, 6, 7)))
                    self.assertIn(f"Lampe · S5.Q0 → S6.Q15 = {lamp}", report)
                    rows = [[5, "0100" if mask & 2 else "0000", 0],
                            [6, "0080" if mask & 8 else "0000", lamp << 15],
                            [7, "0000" + ("01" if mask & 4 else "00") + ("80" if mask & 1 else "00"), None]]
                    for a, iw, qw in rows:
                        value = "ohne Q" if qw is None else f"Soll-QW={qw}"
                        self.assertIn(f"S{a} · Eingangsbytes={iw} · {value}\n", report)
                    body = json.dumps([job.package.review, active, rows], separators=(",", ":")).encode()
                    digest = sha256(b"sentinel-profile-probe-v1\n" + body).hexdigest()
                    self.assertTrue(report.endswith("Signalprobe SHA-256: " + digest))
                    self.assertIs(self.station.installed, job)

    def test_examples_all_masks_and_no_io(self):
        self.check_examples()

    def test_revision_without_original_or_folder(self):
        t = revisions.GraphRevisions()
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.station = t.station
        for lang, graph, preview, _ in graphs.CASES:
            path = t.save(lang, graph, preview)
            job = t.install()
            path.unlink()
            for item in t.folder.iterdir():
                item.unlink()
            report = self.probe(job, "@S5.I0 @S5.I1")
            self.assertIn(f"{lang.upper()}-RAM-Paket · Revision 0001", report)
            self.assertIn("Soll-QW=32768", report)
            self.assertNotIn("SENTINEL-REVISIONSLAUF", report)

    def test_selection_before_execution_and_offer_consumption(self):
        job = self.install(graphs.CASES[0])
        with patch.object(cli._PackageJob, "verify", side_effect=AssertionError):
            for line in (f"kop-probe {'x'*32} -", f"fup-probe {job.installation} -",
                         f"v2-probe {job.installation} -", "kop-probe"):
                with self.assertRaises(ValueError):
                    cli._command(self.station, line)
        _, g, preview, _ = graphs.CASES[1]
        paths = graphs.write(self.case.folder, g, preview)
        offer = self.station.prepare_package(self.case.folder, "FUP")
        with self.assertRaisesRegex(ValueError, "Offene Übernahme"):
            self.probe(job, "-")
        with self.assertRaisesRegex(ValueError, "Keine passende"):
            self.station.install(offer.confirmation)
        self.assertIs(self.station.installed, job)
        single = self.station.install(self.station.prepare(paths[2])["confirmation"])
        with self.assertRaisesRegex(ValueError, "vollständiges FUP-Paket"):
            cli._command(self.station, f"fup-probe {single.installation} -")

    def test_explicit_mapped_symbols_and_no_empty_list(self):
        for case in graphs.CASES:
            job = self.install(case)
            name = NAMES[case[0]][0]
            for bad in ("", " ", name + " ", name.lower(), "Lampe", "@S5.Q0", "@S7.I31", "S7.I31",
                        "- " + name, name+" "+name, name+" @S5.I0", name+"  @S5.I1", "@S05.I1"):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    self.probe(job, bad)
            self.assertIs(self.station.installed, job)

    def test_operand_limit_and_equivalent_shorthand(self):
        for case in graphs.CASES:
            lang, graph = case[:2]
            old = NAMES[lang][0].encode()
            for length in (64, 65):
                name = "X" * length
                source = graph.PROJECT.read_bytes().replace(old, name.encode())
                doc = json.loads(graph.CHANNELS.read_bytes().replace(old, name.encode()))
                doc["project_sha256"] = sha256(source).hexdigest()
                pair = source, json.dumps(doc).encode()
                if length == 65:
                    with self.assertRaisesRegex(ValueError, "64 ASCII"):
                        self.install(case, pair=pair)
                else:
                    job = self.install(case, pair=pair)
                    self.assertEqual(self.probe(job, "@S5.I0"), self.probe(job, name))

    def test_multi_output_high_at_zero_and_input_limit(self):
        job = self.install(graphs.CASES[1], pair=graphs.fup.network(2, invert=1, outputs=3))
        text = self.probe(job, "-")
        self.assertIn("WARNUNG: Bei Eingängen 0", text)
        self.assertIn("Soll-QW=57344", text)
        self.assertIn("Soll-QW=0", self.probe(job, "SignalI1"))
        for case, pair in zip(graphs.CASES, (graphs.kop.boundary(12), graphs.fup.network(12))):
            job = self.install(case, pair=pair)
            text = self.probe(job, " ".join(f"SignalI{i}" for i in range(12)))
            self.assertIn("Maske 4095 ·", text)
            self.assertIn("S7 · Eingangsbytes=0000f0ff · ohne Q", text)
            self.assertIn("Soll-QW=32768" if case[0] == "fup" else "S6 · Eingangsbytes=0000 · Soll-QW=0", text)

    def test_exact_scan_counts_even_at_twelve_inputs(self):
        scan = profile_map.Runtime.scan
        for case, pair in zip(graphs.CASES, (graphs.kop.boundary(12), graphs.fup.network(12))):
            job = self.install(case, pair=pair)
            calls = [0, 0]

            def record(core, *args, **kw):
                calls[int(core.addresses != (5,))] += 1
                return scan(core, *args, **kw)

            with patch.object(profile_map.Runtime, "scan", record):
                with self.assertRaises(ValueError):
                    self.probe(job, "Fremd")
                self.assertEqual(calls, [0, 0])
                self.probe(job, "-")
                self.assertEqual(calls, [1, 1])
                calls[:] = [0, 0]
                self.assertIs(self.station.select(job.installation), job)
                self.assertEqual(calls, [4096, 4097])

    def test_not_a_start_and_short_output_aborts_before_selection(self):
        class Short(StringIO):
            def write(self, text):
                return super().write(text[:text.index("Signalprobe SHA-256:")] if "Signalprobe SHA-256:" in text else text)

        for case in graphs.CASES:
            job = self.install(case)
            line = f"{case[0]}-probe {job.installation} -\n"
            start = f"nulllauf {job.installation}\n"
            scan = profile_map.Runtime.scan
            calls = []

            def count(core, *args, **kw):
                calls.append(core.mode)
                return scan(core, *args, **kw)

            with (patch.object(cli, "ProfileStation", return_value=self.station),
                  patch.object(profile_map.Runtime, "scan", count)):
                output = StringIO()
                self.assertIsNone(cli.select_profile(StringIO(line+"ende\n"), output, allow_shadow=True))
                self.assertIn("Signalprobe SHA-256:", output.getvalue())
                self.assertEqual(calls, ["RUN", "RUN"])
                calls.clear()
                with self.assertRaisesRegex(OSError, "Unvollständige Konsolenausgabe"):
                    cli.select_profile(StringIO(line+start), Short(), allow_shadow=True)
                self.assertEqual(calls, ["RUN", "RUN"])
                calls.clear()
                self.assertIs(cli.select_profile(StringIO(line+start), StringIO(), allow_shadow=True), job)
                self.assertEqual(calls, ["RUN"] * (2 + 2 * case[3] + 1))

    @unittest.skipUnless(LIBRARY.is_file(), "Rust-Bibliothek lokal bauen")
    def test_native_binding_separate_from_committed_scans(self):
        backend = RustScan(force=True)
        for case in graphs.CASES:
            job = self.install(case, backend=backend)
            original = profile_map.Runtime.scan
            events = []

            def scan(core, *args, **kw):
                events.append(core.mode)
                return original(core, *args, **kw)

            def observe(call, label):
                def execute(*args):
                    events.append(label)
                    return call(*args)
                return execute

            with (patch.object(profile_map.Runtime, "scan", scan),
                  patch.object(backend, "_execute_flow", observe(backend._execute_flow, "Grafik")),
                  patch.object(backend, "_execute_dp", observe(backend._execute_dp, "Ziel"))):
                self.probe(job, "@S5.I0")
            self.assertEqual(events, ["Ziel", "Ziel", "RUN", "Grafik", "RUN", "Ziel"])

    def test_graph_binding_cannot_be_substituted(self):
        job = self.install(graphs.CASES[0])
        for damaged in (replace(job, _graph_binding=None), replace(job, installation="a"*32),
                        replace(job, rust_backend=object()), replace(job, received_sha256="b"*64),
                        replace(job, package=replace(job.package))):
            self.station._installed = damaged
            with self.assertRaisesRegex(ValueError, "RAM-Paket"):
                self.probe(damaged, "-")
        self.station._installed = job
        status = cli._status

        def mutate(installed):
            text = status(installed)
            object.__setattr__(installed.package, "profile", installed.target + b" ")
            return text

        with patch.object(cli, "_status", mutate), self.assertRaisesRegex(ValueError, "RAM-Paket"):
            self.probe(job, "-")

    def test_only_installed_target_and_exactly_one_scan(self):
        original = dp_profile.ProfileScan.__init__
        for case in graphs.CASES:
            job = self.install(case)
            seen = []

            def observe(scan, raw, **kw):
                if raw is job.target:
                    seen.append(scan)
                original(scan, raw, **kw)

            with patch.object(dp_profile.ProfileScan, "__init__", observe):
                self.probe(job, "@S5.I0 @S5.I1")
            self.assertEqual(len(seen), 1)
            self.assertTrue(seen[0].stopped_at_zero(0, inputs={5: 1, 6: 0, 7: 1 << 31}, scans=1))
            p = job.package
            for raw, review in ((job.target+b" ", p.review), (job.target, "0"*64)):
                with self.assertRaisesRegex(ValueError, "RAM-Ziel"):
                    profile_map.probe_package(p.project, p.channels, raw, review, [], language=p.language)

    def test_package_damage_or_late_replacement(self):
        job = self.install(graphs.CASES[0])
        p = job.package
        for field in ("project", "channels", "profile", "report", "review"):
            old = getattr(p, field)
            value = old + (b" " if isinstance(old, bytes) else " ")
            self.station._installed = replace(job, package=replace(p, **{field: value}))
            with self.assertRaises(ValueError):
                self.probe(job, "-")
        self.station._installed = job
        status = cli._status

        def swap(installed):
            self.station._installed = replace(installed)
            return status(installed)

        with patch.object(cli, "_status", swap), self.assertRaisesRegex(ValueError, "ersetzt"):
            self.probe(job, "-")

    def test_independent_table_blocks_matching_wrong_results(self):
        original = profile_map._probe
        for case in graphs.CASES:
            job = self.install(case)
            cores = []

            def wrong(pair, active, **kw):
                cores.extend((pair.runtime, pair.scan._core))
                # Beide echten RUNs, dann beide gehaltenen und gelieferten Q fälschlich null.
                with ExitStack() as stack:
                    for core in cores:
                        def run(*args, scan=core.scan, current=core, **params):
                            result = scan(*args, **params)
                            for a in result:
                                result[a] = current._outputs[a] = 0
                            return result

                        stack.enter_context(patch.object(core, "scan", run))
                    return original(pair, active, **kw)

            script = StringIO(f"{case[0]}-probe {job.installation} @S5.I0 @S5.I1\nende\n")
            out = StringIO()
            with (patch.object(cli, "ProfileStation", return_value=self.station),
                  patch.object(profile_map, "_probe", wrong)):
                cli.select_profile(script, out)
            self.assertEqual(len(cores), 2)
            self.assertTrue(all(core.mode == "STOP" for core in cores))
            self.assertIn("Kein Ergebnis", out.getvalue())
            for marker in ("Signalprobe SHA-256:", "Eingangsbytes=", "STOP · RAM-Stand"):
                self.assertNotIn(marker, out.getvalue())

    def test_private_scan_timing_and_both_stops(self):
        original = profile_map._probe
        for case in graphs.CASES:
            job = self.install(case)
            for side in (0, 1):
                for fault in ("time", "missing", "double", "stop-tick", "iw", "interrupt"):
                    cores = []

                    def inject(pair, active, **params):
                        cores.extend((pair.runtime, pair.scan._core))
                        core = cores[side]
                        scan, mode = core.scan, core.set_mode
                        stops = []

                        def run(*args, **kw):
                            if fault == "time":
                                kw["now_ns"] = 1
                            if fault == "missing":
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
                            mode(state)
                            if fault == "stop-tick":
                                scan(dict.fromkeys(core.addresses, 0), now_ns=1)
                            if fault == "iw":
                                core._inputs[5] ^= 1

                        with patch.object(core, "scan", run), patch.object(core, "set_mode", switch):
                            return original(pair, active, **params)

                    error = KeyboardInterrupt if fault == "interrupt" else ValueError
                    with (self.subTest(lang=case[0], side=side, fault=fault),
                          patch.object(profile_map, "_probe", inject), self.assertRaises(error)):
                        self.probe(job, "@S5.I0")
                    self.assertEqual([core.mode for core in cores], ["STOP", "STOP"])
                    self.assertIs(self.station.installed, job)

    @unittest.skipUnless(LIBRARY.is_file(), "Rust-Bibliothek lokal bauen")
    def test_native_examples_and_no_retry_on_each_core(self):
        backend = RustScan(force=True)
        self.check_examples(backend)
        original = profile_map._probe
        for case in graphs.CASES:
            job = self.install(case, backend=backend)
            self.assertIn("Quelle Rust · RAM-Ziel Rust", self.probe(job, "-"))
            for method in ("_execute_flow", "_execute_dp"):
                calls = []

                execute = getattr(backend, method)
                probing = False

                def fail(*args):
                    if probing:
                        calls.append(method)
                        return 1
                    return execute(*args)

                def start(pair, active, **kw):
                    nonlocal probing
                    probing = True
                    return original(pair, active, **kw)

                # Der Eintrittspunkt wird schon beim Binden gespeichert.
                with (patch.object(backend, method, fail), patch.object(profile_map, "_probe", start),
                      self.assertRaisesRegex(ValueError, "Kein Ergebnis")):
                    self.probe(job, "-")
                self.assertEqual(calls, [method])
