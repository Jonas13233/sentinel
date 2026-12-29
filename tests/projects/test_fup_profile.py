"""FUP-Übersetzung und vollständige Signalbilder, nur Dateien und private Kerne."""

from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from sentinel.languages import fup
import profile_map as pm
from sentinel.projects.profile_console import ProfileStation, _command
from sentinel.projects.project_store import canonical_json, decode_project
import runtime
from sentinel.native.rust_scan import LIBRARY, RustScan
from tests.languages.test_fup import compact, fup as graph, node, symbol, wire


EXAMPLES = (Path(__file__).resolve().parents[2] / "examples")
PROJECT = EXAMPLES / "funktionsplan.json"
CHANNELS = EXAMPLES / "funktionsplan.kanaele.json"
REVIEW = "f94883c97ecec0f5371c7efcb337ff0e1c4ff84eee19d757846b9e1301c01ff9"
TARGET = "S6.Q15 := S7.I31 AND S5.I0 OR NOT S7.I31 AND S7.I16;\n"


def tagged(source, **changes):
    doc = json.loads(CHANNELS.read_bytes())
    return canonical_json({**doc, "project_sha256": sha256(source).hexdigest(), **changes})


def network(count, *, repeat=0, invert=0, extra=0, outputs=1):
    """ODER-Kette; derselbe Treiber kann weitere Blöcke und mehrere OUT speisen."""
    nodes, wires, symbols, links = [], [], [], []

    def add(kind, *drivers, operand=None):
        i = len(nodes)
        args = () if operand is None else (operand,)
        nodes.append(node(i + 1, kind, i % 16, i // 16, *args))
        wires.extend(wire(driver, i + 1, pin) for pin, driver in enumerate(drivers))
        return i + 1

    def channel(port, bit):
        name = f"Signal{port}{bit}"
        symbols.append(symbol(name, port, bit))
        links.append(dict(symbol=name, address=7 if port == "I" else 6,
                          port=port, bit=(31 if port == "I" else 15) - bit))
        return name

    inputs = [add("IN", operand=channel("I", bit)) for bit in range(count)]
    result = inputs[0]
    for driver in inputs[1:]:
        result = add("OR", result, driver)
    for _ in range(repeat):
        result = add("AND", result, result)
    for i in range(extra):
        result = add("OR", result, inputs[i % count])
    for _ in range(invert):
        result = add("NOT", result)
    for bit in range(outputs):
        add("OUT", result, operand=channel("Q", bit))
    source = compact(graph(nodes[::-1], wires[::-1], symbols=symbols))
    return source, tagged(source, links=links)


def full():
    return network(8, extra=34, outputs=15)  # 64 Blöcke, 15 identische Ausgangsfunktionen.


class FupMap(unittest.TestCase):
    def setUp(self):
        self.source, self.channels = PROJECT.read_bytes(), CHANNELS.read_bytes()
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.output = self.folder / "mischprofil.shadow.json"

    def invoke(self, *args, source=PROJECT, mapping=CHANNELS):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = pm.main(["--fup", str(source), str(mapping), *map(str, args)])
        return code, out.getvalue(), err.getvalue()

    def test_explicit_preview_export_and_separate_stop_console(self):
        with patch("sentinel.native.rust_scan.ctypes.CDLL", side_effect=AssertionError):
            code, out, err = self.invoke()
        self.assertEqual((code, err), (0, ""))
        self.assertIn("FUP V4 · 8 von 8 Eingangsbildern gleich · beide Prüfkerne in STOP", out)
        self.assertIn("Maskenbits ab Bit 0: Wahl, Links, Rechts", out)
        self.assertIn(TARGET, out)
        self.assertNotIn("WARNUNG", out)
        self.assertTrue(out.endswith("Prüfsumme für Export: " + REVIEW + "\n"))
        self.assertFalse(self.output.exists())
        station = ProfileStation()
        self.assertEqual(self.invoke("--export", self.folder, REVIEW)[0], 0)
        self.assertIsNone(station.installed)
        raw = self.output.read_bytes()
        self.assertEqual(json.loads(raw)["program"], TARGET)
        self.assertEqual(self.output.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.invoke("--export", self.folder, REVIEW)[0], 1)
        self.assertEqual(self.output.read_bytes(), raw)
        job = station.install(station.prepare(self.output)["confirmation"])
        for i in range(8):
            s5 = "0100" if i & 2 else "0000"
            s7 = ((i & 1) << 31 | (i & 4) << 14).to_bytes(4, "little").hex()
            result = _command(station, f"probe {job.installation} S5:{s5} S6:0000 S7:{s7}")
            on = i in (3, 4, 6, 7)
            self.assertIn(f"Maske {i} · EIN: " + ("Lampe" if on else "–") + "\n", out)
            self.assertIn("STOP · RAM-Stand", result)
            self.assertIn(f"S6 · 0x0017 · E/A 2/2 Byte · Eingang=00 00 · berechnet={32768 if on else 0}", result)

    def test_only_fup_and_only_in_stop(self):
        for check in pm.export_bytes, pm.preview, pm.preview_kop:
            with self.assertRaises(ValueError):
                check(self.source, self.channels)
        with self.assertRaisesRegex(ValueError, "Version 2"):
            pm.preview_request(canonical_json(dict(source=self.source.decode(), mapping=self.channels.decode())))
        for name in "symbolik", "kontaktplan", "schrittkette":
            source = (EXAMPLES / (name + ".json")).read_bytes()
            with self.assertRaisesRegex(ValueError, "FUP-Projekt Version 4"):
                pm.preview_fup(source, tagged(source))
        with self.assertRaises(SystemExit) as exc:
            self.invoke("--kop")
        self.assertEqual(exc.exception.code, 2)
        with self.assertRaises(ValueError):
            pm._verified(self.source, self.channels, kop=True, fup=True)
        core = decode_project(self.source)
        self.assertIsInstance(core.fup_plan(), tuple)
        core.set_mode("RUN")
        try:
            with self.assertRaisesRegex(ValueError, "STOP"):
                core.fup_plan()
        finally:
            core.set_mode("STOP")

    def test_file_bytes_order_and_limits(self):
        altered = self.source + b" "
        with self.assertRaisesRegex(ValueError, "Projektdatei"):
            pm.preview_fup(altered, self.channels)
        for source, mapping in ((altered, tagged(altered)), (self.source, self.channels + b" "),
                                (self.source, tagged(self.source, stations=json.loads(self.channels)["stations"][::-1]))):
            s, m = self.folder / "s", self.folder / "m"
            s.write_bytes(source)
            m.write_bytes(mapping)
            code, out, err = self.invoke("--export", self.folder, REVIEW, source=s, mapping=m)
            self.assertEqual((code, out, self.output.exists()), (1, "", False))
            self.assertIn("Prüfsumme passt nicht", err)
        large = self.source.ljust(65536)
        self.assertIn(TARGET, pm.preview_fup(large, tagged(large).ljust(65536))[1])
        for bad in large + b" ", self.source.replace(b'"version"', b'"version":4,"version"'), b"\xff":
            with self.assertRaises(ValueError):
                pm.preview_fup(bad, tagged(bad))
        with self.assertRaises(ValueError):
            pm.preview_fup(self.source, self.channels.ljust(65537))

    def test_dangling_wires_aliases_and_links(self):
        links = json.loads(self.channels)["links"]
        with patch.object(pm.profile, "ProfileScan", side_effect=AssertionError):
            for bad in (links[:-1], links + links[:1], links[:-1] + [dict(links[-1], address=7)],
                        [dict(links[0], bit=16)] + links[1:], [dict(links[0], symbol="wahl")] + links[1:],
                        [dict(links[0], port="Q", address=5, bit=1)] + links[1:]):
                with self.assertRaises(ValueError):
                    pm.preview_fup(self.source, tagged(self.source, links=bad))
            doc = json.loads(self.source)
            doc["symbols"].append(symbol("Reserve", "I", 4))
            raw = canonical_json(doc)
            with self.assertRaisesRegex(ValueError, "nicht verwendet"):
                pm.preview_fup(raw, tagged(raw, links=links + [dict(links[0], symbol="Reserve", bit=0)]))
            doc["graph"]["wires"].pop()
            raw = canonical_json(doc)
            with self.assertRaisesRegex(ValueError, "nicht angeschlossen"):
                pm.preview_fup(raw, tagged(raw))
            raw = compact(graph())
            with self.assertRaisesRegex(ValueError, "fehlen Symbol"):
                pm.preview_fup(raw, tagged(raw, links=[]))

    def test_multiple_stations_direct_operands_and_repeated_input(self):
        doc = json.loads(self.source)
        doc["addresses"] = [9, 5]
        doc["symbols"][0]["address"] = 9
        doc["graph"]["nodes"][0]["operand"] = "s9.i0"
        doc["graph"]["nodes"][-1]["operand"] = "s5.q0"
        doc["graph"]["nodes"].append(node(65535, "IN", 8, 8, "waHL"))
        doc["graph"]["wires"][0]["from"] = 65535
        raw = canonical_json(doc)
        result, report, _ = pm.preview_fup(raw, tagged(raw))
        self.assertEqual(json.loads(result)["program"], TARGET)
        self.assertIn("Maskenbits ab Bit 0: Links, Rechts, Wahl", report)
        self.assertIn("8 von 8", report)

    def test_input_boundary_and_full_node_count(self):
        _, report, _ = pm.preview_fup(*network(12))
        self.assertIn("SignalQ0: EIN in 4095 von 4096 Bildern", report)
        with patch.object(runtime.Runtime, "scan", side_effect=AssertionError), self.assertRaisesRegex(
                ValueError, "höchstens 12"):
            pm.preview_fup(*network(13))
        raw, report, _ = pm.preview_fup(*full())
        self.assertEqual(report.count("EIN in 255 von 256 Bildern"), 15)
        self.assertEqual(json.loads(raw)["program"].count(":="), 15)

    def test_bounded_fanout_and_not_chains(self):
        job = pm._verified(*network(1, repeat=7, invert=1), fup=True)
        self.assertEqual(len(job.scan.assignments()[0][2]), 256)
        self.assertIn("Maske 0 · EIN: SignalQ0", pm._compare_fup(job))
        for args in (dict(repeat=7, extra=1), dict(repeat=62)):
            with patch.object(pm, "_translate", side_effect=AssertionError), self.assertRaisesRegex(
                    ValueError, "mehr als 256"):
                pm.preview_fup(*network(1, **args))
        for n in (32, 33, 61, 62):
            raw, report, _ = pm.preview_fup(*network(1, invert=n))
            self.assertEqual("WARNUNG" in report, bool(n % 2))
            self.assertEqual(json.loads(raw)["program"], "S6.Q15 := " + ("NOT " if n % 2 else "") + "S7.I31;\n")

    def test_right_nested_st_limit_still_applies(self):
        for depth in (32, 33):
            source, mapping = network(1, extra=depth + 1)
            doc = json.loads(source)
            for w in doc["graph"]["wires"]:
                if w["to"] != depth + 3:
                    w["pin"] ^= 1
            source = canonical_json(doc)
            data = source, tagged(source, links=json.loads(mapping)["links"])
            if depth == 32:
                self.assertIn("2 von 2", pm.preview_fup(*data)[1])
            else:
                with self.assertRaisesRegex(ValueError, "zu tief verschachtelt"):
                    pm.preview_fup(*data)

    def test_source_compiler_resolution_and_wires_checked_against_file(self):
        resolve = fup.resolve_operand

        def swap(operand, *args):
            return resolve({"Wahl": "Links", "Links": "Wahl"}.get(operand, operand), *args)

        with patch("sentinel.languages.fup.resolve_operand", swap):
            code, out, err = self.invoke("--export", self.folder, REVIEW)
            self.assertIn("FUP-Scanplan weicht", err)
            self.assertEqual((code, out, self.output.exists()), (1, "", False))
        plan = decode_project(self.source).fup_plan()
        for bad in (plan[:-1], plan[::-1], tuple((s, k, a[::-1] if k == "AND" else a) for s, k, a in plan)):
            with patch.object(runtime.Runtime, "fup_plan", return_value=bad), self.assertRaisesRegex(
                    ValueError, "FUP-Scanplan weicht"):
                pm.preview_fup(self.source, self.channels)

    def test_injected_input_only_output_blocks_export(self):
        original = runtime._scan_stateless

        def extra(plan, inputs, outputs):
            original(plan, inputs, outputs)
            if inputs[7] == 1 << 31:
                outputs[7] = 1

        with patch.object(runtime, "_scan_stateless", extra):
            code, out, err = self.invoke("--export", self.folder, REVIEW)
            self.assertEqual((code, out, self.output.exists()), (1, "", False))
            self.assertIn("S7: Sollabbild", err)

    def test_changed_lowering_and_both_stop_on_last_image(self):
        lower = pm._fup_assignments

        def altered(plan):
            (a, mask, steps), = lower(plan)
            return ((a, mask, steps[:-1] + ("AND",)),)

        with patch.object(pm, "_fup_assignments", altered), self.assertRaisesRegex(ValueError, "Maske 3"):
            pm.preview_fup(self.source, self.channels)
        for fault in ("input", "source", "target", "restart", "extra"):
            job = pm._verified(self.source, self.channels, fup=True)
            evaluate = job.scan.evaluate

            def change(*args, **kwargs):
                words, result = evaluate(*args, **kwargs)
                if kwargs["now_ns"] == 7:
                    if fault == "input":
                        words[7] = 0
                    elif fault == "target":
                        job.scan.stop()
                    elif fault == "extra":
                        result[5] = 1
                    else:
                        job.runtime.set_mode("STOP")
                        if fault == "restart":
                            job.runtime.set_mode("RUN")
                return words, result

            with patch.object(job.scan, "evaluate", change), self.assertRaisesRegex(ValueError, "Maske 7"):
                pm._compare_fup(job)
            self.assertEqual((job.runtime.mode, job.scan.mode), ("STOP", "STOP"))
            self.assertFalse(any(q for c in (job.runtime, job.scan._core) for _, _, q in c.station_words()))

    def test_missing_short_or_unflushed_report_never_confirms_export(self):
        class Writer(StringIO):
            def __init__(self, fail_at, short):
                super().__init__()
                self.calls, self.fail_at, self.short = 0, fail_at, short

            def write(self, text):
                self.calls += 1
                return super().write(text[:-1] if self.short and self.calls == self.fail_at else text)

            def flush(self):
                if not self.short and self.calls == self.fail_at:
                    raise OSError("intern")

        args = ["--fup", str(PROJECT), str(CHANNELS)]
        export = ["--export", str(self.folder), REVIEW]
        for writer in None, Writer(1, True), Writer(1, False):
            for extra in [], export:
                if writer is not None:
                    writer.calls = 0
                err = StringIO()
                with redirect_stdout(writer), redirect_stderr(err):
                    self.assertEqual(pm.main(args + extra), 1)
                self.assertIn("Ausgabefehler", err.getvalue())
                self.assertFalse(self.output.exists())
        err = StringIO()
        with redirect_stdout(Writer(2, False)), redirect_stderr(err):
            self.assertEqual(pm.main(args + export), 1)
        self.assertIn("Datei angelegt, Erfolgsausgabe fehlgeschlagen", err.getvalue())
        self.assertEqual(json.loads(self.output.read_bytes())["program"], TARGET)

    def test_explicit_missing_library_prevents_export(self):
        with patch("sentinel.native.rust_scan.ctypes.CDLL", side_effect=OSError("intern")):
            code, out, err = self.invoke("--rust-scan", "--export", self.folder, REVIEW)
        self.assertEqual((code, out, self.output.exists()), (1, "", False))
        self.assertIn("Rust-Scankern nicht verfügbar", err)


@unittest.skipUnless(LIBRARY.is_file(), "Optionalen Rust-Kern zuerst lokal bauen.")
class Native(unittest.TestCase):
    def test_all_backend_combinations_and_thresholds(self):
        for data, choice in (((PROJECT.read_bytes(), CHANNELS.read_bytes()), (False, False)),
                             (network(1, repeat=7), (False, True)), (network(1, invert=62), (True, False)),
                             (full(), (True, True)), (network(12), (False, False))):
            auto = pm._verified(*data, fup=True, rust_backend=RustScan())
            self.assertEqual((auto.runtime.native_scan_bound, auto.scan.native_inputs), choice)
            raw, report, review = pm.preview_fup(*data)
            self.assertEqual(pm._compare_fup(auto), [s for s in report.splitlines() if s.startswith(
                ("FUP V4", "Maskenbits", "Maske ")) or ": EIN in " in s])
            native, checked, proof = pm.preview_fup(*data, rust_backend=RustScan(force=True))
            self.assertEqual((native, proof), (raw, review))
            self.assertIn("FUP Rust · Mischprofil Rust", checked)

    def test_shared_wrong_operator_caught_by_block_tables(self):
        # OR als XOR in beiden nativen Auswertern: Gleichheit allein reicht nicht.
        with patch.dict("sentinel.native.rust_scan._OPS", {"OR": 5}), self.assertRaisesRegex(ValueError, "Maske 3"):
            pm.preview_fup(*network(2), rust_backend=RustScan(force=True))

    def test_native_error_and_stop_no_retry(self):
        for issue in ("stop", "error", "output"):
            backend = RustScan()
            execute = backend._execute_flow
            calls = []

            def intercept(*args):
                status = execute(*args)
                calls.append(status)
                if len(calls) == 4:
                    if issue == "stop":
                        job.runtime.set_mode("STOP")
                    elif issue == "error":
                        return 1
                    else:
                        args[3][0] ^= 1
                return status

            backend._execute_flow = intercept
            job = pm._verified(*full(), fup=True, rust_backend=backend)
            with self.assertRaises(ValueError if issue == "output" else runtime.ScanError):
                pm._compare_fup(job)
            self.assertEqual(len(calls), 4)
            self.assertEqual((job.runtime.mode, job.scan.mode), ("STOP", "STOP"))
