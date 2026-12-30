"""Runner-Vorschau und CLI auf Speicherstreams, ohne Geräte oder Bus."""

from hashlib import sha256
import io
from itertools import product
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import dp_runner
from sentinel.projects import project_store
from runner_preview import main, preview


MAX_MAP_BYTES = 2 * 1024 * 1024
MAX_PROJECT_BYTES = 64 * 1024


def encoded(value):
    return json.dumps(value, ensure_ascii=False).encode("utf-8")


def station(station_id, address):
    return dict(id=station_id, address=address, ident=23, slots=[], parameters=[])


def symbol(name, address, port, bit):
    return dict(name=name, address=address, port=port, bit=bit)


def link(station_id, port, bit, name):
    return dict(stationId=station_id, port=port, bit=bit, symbol=name)


def channel(name, source, target):
    return dict(symbol=name, source=source, target=target)


def example():
    return {
        "format": "sentinel-runner-map", "version": 1,
        "plan": {
            "format": "sentinel-dp-plan", "version": 2, "master": 2,
            "types": [dict(kind="dp-runner-et200l-v1", ident=23, baud=19200,
                           config=[33, 17], userPrmData=[0] * 5, inputBytes=2,
                           outputBytes=2, byteOrder="little", watchdogMs=1000, minTsdr=30)],
            "stations": [station(1, 5), station(2, 9)],
        },
        "project": {
            "addresses": [5], "program": "Lampe := Start;\n",
            "symbols": [symbol("Start", 5, "I", 0), symbol("Lampe", 5, "Q", 0)],
        },
        "links": [link(2, "I", 3, "Start"), link(2, "Q", 5, "Lampe")],
    }


class MemoryPath:
    def __init__(self, raw):
        self.raw = raw

    def is_file(self):
        return True

    def open(self, mode):
        if mode != "rb":
            raise AssertionError(f"Unerwarteter Dateimodus: {mode}")
        return io.BytesIO(self.raw)


class RunnerPreviewTest(unittest.TestCase):
    def assert_rejected_changes(self, cases):
        for path, replacement in cases:
            with self.subTest(path=path, replacement=replacement):
                doc = example()
                parent = doc
                for key in path[:-1]:
                    parent = parent[key]
                parent[path[-1]] = replacement
                with self.assertRaises(ValueError):
                    preview(encoded(doc))

    def test_reference_report_includes_unused_station(self):
        doc = example()
        expected = {
            "target": {"version": 1, "addresses": [5, 9], "program": "S9.Q5 := S9.I3;\n"},
            "channels": [channel("Start", "S5.I0", "S9.I3"), channel("Lampe", "S5.Q0", "S9.Q5")],
            "starts_on": [], "multi_station": True,
        }
        report = preview(encoded(doc))
        self.assertEqual(report, expected)
        self.assertIs(type(report["target"]["version"]), int)
        self.assertIs(report["multi_station"], True)
        doc["plan"]["stations"].pop(0)
        expected["target"]["addresses"] = [9]
        expected["multi_station"] = False
        self.assertEqual(preview(encoded(doc)), expected)

    def test_constant_assignment_needs_only_output_link(self):
        doc = example()
        doc["links"].pop(0)
        doc["project"]["program"] = "(* Start ist hier kein Operand *)\nLampe := true;"
        self.assertEqual(preview(encoded(doc)), {
            "target": {"version": 1, "addresses": [5, 9], "program": "S9.Q5 := TRUE;\n"},
            "channels": [channel("Lampe", "S5.Q0", "S9.Q5")],
            "starts_on": ["S9.Q5"], "multi_station": True,
        })

    def test_reordered_plan_aliases_parentheses_and_offline_scans(self):
        doc = example()
        doc["plan"]["stations"] = [station(42, 9), station(1, 20), station(7, 5)]
        doc["project"] = {
            "addresses": [10, 5],
            "program": "zWeItE := NOT (start OR S10.I2) AND (TRUE XOR Stop);\r\n"
                       "S5.Q0 := TRUE;\n"
                       "Erste := S5.I10 XOR S10.I2 AND Stop;",
            "symbols": [symbol("Zweite", 10, "Q", 3), symbol("Start", 5, "I", 10),
                        symbol("Remote", 10, "I", 2), symbol("Stop", 5, "I", 2),
                        symbol("Lampe", 5, "Q", 0), symbol("Erste", 5, "Q", 1)],
        }
        doc["links"] = [link(42, "Q", 1, "Erste"), link(7, "Q", 2, "Lampe"),
                        link(42, "I", 3, "Start"), link(42, "Q", 12, "Zweite"),
                        link(7, "I", 15, "Stop"), link(7, "I", 10, "Remote")]
        report = preview(encoded(doc))
        self.assertEqual(report["channels"], [
            channel("Stop", "S5.I2", "S5.I15"), channel("Start", "S5.I10", "S9.I3"),
            channel("Lampe", "S5.Q0", "S5.Q2"), channel("Erste", "S5.Q1", "S9.Q1"),
            channel("Remote", "S10.I2", "S5.I10"), channel("Zweite", "S10.Q3", "S9.Q12"),
        ])
        self.assertEqual(report["starts_on"], ["S9.Q12", "S5.Q2"])
        self.assertIs(report["multi_station"], True)
        target = report["target"]
        self.assertEqual(target["addresses"], [9, 20, 5])
        program = target["program"]
        self.assertEqual(preview(encoded({**doc, "links": doc["links"][::-1]})), report)
        self.assertNotIn("\r", program)
        lines = program.split("\n")
        self.assertEqual(lines[-1], "")
        self.assertTrue(all(line.endswith(";") for line in lines[:-1]))
        self.assertEqual([line.split(":=", 1)[0].strip() for line in lines[:-1]],
                         ["S9.Q12", "S5.Q2", "S9.Q1"])

        addresses, translated = dp_runner.load_project(MemoryPath(encoded(target)))
        self.assertEqual(addresses, (9, 20, 5))
        source = project_store.build_runtime(doc["project"])
        try:
            for runtime in (source, translated):
                self.assertEqual(runtime.state()["mode"], "STOP")
                runtime.set_mode("RUN")
            for scan, (start, remote, stop) in enumerate(product((0, 1), repeat=3)):
                with self.subTest(start=start, remote=remote, stop=stop):
                    # Die freien Bits (einschließlich der unbenutzten Station) sind kein Ersatz für Links.
                    extra = 0 if scan == 0 else 0xFFFF
                    original = source.scan({5: (start << 10) | (stop << 2) | (extra & 1),
                                            10: remote << 2}, now_ns=scan)
                    result = translated.scan({9: start << 3, 20: extra,
                                              5: (remote << 10) | (stop << 15) | (extra & 1)}, now_ns=scan)
                    high = int(not (start or remote) and not stop)
                    low = start ^ (remote & stop)
                    self.assertEqual(original, {10: high << 3, 5: 1 | (low << 1)})
                    self.assertEqual(result, {9: (high << 12) | (low << 1), 20: 0, 5: 1 << 2})
        finally:
            for runtime in (source, translated):
                runtime.set_mode("STOP")
        for runtime in (source, translated):
            state = runtime.state()
            self.assertEqual(state["mode"], "STOP")
            self.assertTrue(all(s["outputs"] == 0 for s in state["stations"]))

    def test_plan_conflicts(self):
        self.assert_rejected_changes([
            (("plan", "format"), "anderer-plan"), (("plan", "version"), 1),
            (("plan", "master"), 0), (("plan", "stations"), []),
            (("plan", "types"), []), (("plan", "types", 0, "baud"), 9600),
            (("plan", "types", 0, "config", 1), 16),
            (("plan", "types", 0, "byteOrder"), "big"),
            (("plan", "stations", 1, "id"), 1), (("plan", "stations", 1, "id"), 0),
            (("plan", "stations", 1, "address"), 5), (("plan", "stations", 1, "address"), 2),
            (("plan", "stations", 1, "address"), 126), (("plan", "stations", 1, "ident"), 24),
            (("plan", "stations", 1, "slots"), [1]), (("plan", "stations", 1, "parameters"), [0]),
        ])

    def test_link_conflicts(self):
        self.assert_rejected_changes([
            (("links", 0, "stationId"), 9), (("links", 0, "port"), "Q"),
            (("links", 0, "bit"), 16), (("links", 0, "symbol"), "start"),
            (("links", 0, "symbol"), "NichtVorhanden"), (("links",), []),
            (("links",), example()["links"][1:]),  # Eingang ohne Link
            (("links",), example()["links"][:1]),  # Ausgang ohne Link
            (("links",), example()["links"] + [link(1, "I", 3, "Start")]),
        ])
        for program in ("Lampe := TRUE;", "Lampe := Start OR Spare;"):
            doc = example()
            doc["project"]["program"] = program
            doc["project"]["symbols"].append(symbol("Spare", 5, "I", 1))
            if "Spare" in program:
                doc["links"].append(link(2, "I", 3, "Spare"))  # Zwei Symbole, ein Zielkanal.
            with self.subTest(program=program), self.assertRaises(ValueError):
                preview(encoded(doc))

    def test_operands_require_exact_symbol_and_link(self):
        self.assert_rejected_changes([
            (("project", "program"), text) for text in (
                "Lampe := StartExtra;", "Lampe := S5.I1;", "S5.Q1 := Start;",
                "Lampe := S9.I3;", "Lampe := Lampe;", "Start := TRUE;",
                "Lampe := Start; S5.Q0 := NOT Start;",  # gleicher physischer Schreiber
                "(* keine Zuweisung *)", "Lampe := ;", "Lampe := S5.IW;",
                "S5.QW := S5.IW;", "VAR M : BOOL; END_VAR M := Start; Lampe := M;",
            )
        ])
        doc = example()
        doc["project"]["program"] = "S5.Q0 := S5.I0;"
        self.assertEqual(preview(encoded(doc))["target"]["program"], "S9.Q5 := S9.I3;\n")
        for missing in (0, 1):
            with self.subTest(missing=missing):
                broken = {**doc, "links": [doc["links"][1 - missing]]}
                with self.assertRaises(ValueError):
                    preview(encoded(broken))

    def test_strict_schema_and_symbol_table(self):
        doc = example()
        for invalid in ({**doc, "extra": None}, {**doc, "format": "sentinel-dp-plan"},
                        {**doc, "project": {**doc["project"], "version": 2}}):
            with self.assertRaises(ValueError):
                preview(encoded(invalid))
        self.assert_rejected_changes([
            (("version",), 2), (("project", "addresses"), [5, 5]),
            (("project", "symbols"), []),
            (("project", "symbols"), doc["project"]["symbols"] + [symbol("sTART", 5, "I", 1)]),
            (("project", "symbols"), doc["project"]["symbols"] + [symbol("Spare", 5, "I", 0)]),
            (("project", "symbols", 0, "address"), 9), (("project", "symbols", 0, "bit"), 16),
        ])

    def test_no_integer_coercion(self):
        self.assert_rejected_changes([
            (path, value) for path, values in (
                (("version",), (True, 1.0, "1")), (("plan", "version"), (2.0,)),
                (("plan", "master"), (2.0,)), (("plan", "types", 0, "config", 0), (33.0,)),
                (("plan", "types", 0, "userPrmData", 0), (False, 0.0)),
                (("plan", "stations", 0, "id"), (True, 1.0)),
                (("plan", "stations", 0, "address"), (5.0,)),
                (("project", "addresses", 0), (5.0,)), (("project", "symbols", 0, "bit"), (False, 0.0)),
                (("links", 0, "stationId"), (2.0, "2")), (("links", 0, "bit"), (3.0, "3")),
            ) for value in values
        ])

    def test_invalid_raw_json(self):
        raw = encoded(example())
        for invalid in (b"", b"{", b"[]", b"null", b"\xef\xbb\xbf" + raw, raw + b"{}",
                        raw.decode("utf-8").encode("utf-16"),
                        raw.replace(b"Lampe := Start;", b"Lampe := Start; (* \xff *)"),
                        raw.replace(b"Lampe := Start;", b"Lampe := Start; (* \\ud800 *)"),
                        raw.replace(b'"version": 1', b'"version": 1, "version": 1'),
                        raw.replace(b'"bit": 3', b'"bit": 3, "b\\u0069t": 3'),
                        raw.replace(b'"bit": 3', b'"bit": NaN')):
            with self.subTest(raw=invalid[:100]), self.assertRaises(ValueError):
                preview(invalid)

    def test_outer_file_and_embedded_project_byte_limits(self):
        doc = example()
        doc["project"]["program"] = "(* ä *)\nLampe := Start;\n"
        raw = encoded(doc)
        padded = raw.ljust(MAX_MAP_BYTES, b" ")
        self.assertEqual(preview(padded), preview(raw))
        with self.assertRaises(ValueError):
            preview(padded + b" ")

        def stored_size():
            stored = json.dumps({"version": 2, **doc["project"]}, ensure_ascii=False, indent=2)
            return len((stored + "\n").encode("utf-8"))

        project = doc["project"]
        spare = MAX_PROJECT_BYTES - stored_size() - len(b"(*  *)")
        project["program"] += "(* " + "ä" * (spare // 2) + " " * (spare % 2) + " *)"
        self.assertEqual(stored_size(), MAX_PROJECT_BYTES)
        self.assertEqual(preview(encoded(doc)), preview(raw))
        project["program"] += " "
        with self.assertRaises(ValueError):
            preview(encoded(doc))

    def test_expanded_target_must_fit_real_v1_decoder(self):
        doc = example()
        addresses = list(range(100, 107))
        doc["plan"]["stations"] = [station(a + 1, a) for a in addresses]
        symbols = [symbol("X", 100, "I", 15)]
        links = [link(101, "I", 15, "X")]
        for address, bit in product(addresses, range(16)):
            name = f"Out{address}_{bit}"
            symbols.append(symbol(name, address, "Q", bit))
            links.append(link(address + 1, "Q", bit, name))
        doc["links"] = links
        doc["project"] = project = dict(addresses=addresses, symbols=symbols, program="")
        for terms in (2, 64):
            project["program"] = "\n".join(
                f"{item['name']} := " + " XOR ".join(["X"] * terms) + ";" for item in symbols[1:]
            )
            stored = json.dumps({"version": 2, **project}, indent=2) + "\n"
            self.assertLessEqual(len(stored.encode("utf-8")), MAX_PROJECT_BYTES)
            if terms == 2:
                self.assertEqual(len(preview(encoded(doc))["channels"]), 113)
            else:
                # Schon Operanden und XOR-Token allein überschreiten die V1-Grenze.
                self.assertGreater(112 * (terms * len("S100.I15") + (terms - 1) * len("XOR")),
                                   MAX_PROJECT_BYTES)
                with self.assertRaises(ValueError):
                    preview(encoded(doc))


class PreviewCommandTest(unittest.TestCase):
    def invoke(self, raw, *args):
        source = io.TextIOWrapper(io.BytesIO(raw), encoding="ascii")
        out = io.TextIOWrapper(io.BytesIO(), encoding="ascii")
        err = io.TextIOWrapper(io.BytesIO(), encoding="ascii")
        with source, out, err, patch.multiple(sys, stdin=source, stdout=out, stderr=err,
                                             argv=["runner_preview.py", *args]), \
                patch.object(dp_runner, "open_bus", side_effect=AssertionError("Kein DP-Zugriff")), \
                patch.object(dp_runner, "run", side_effect=AssertionError("Kein Start")):
            code = main()
            return code, out.buffer.getvalue().decode("utf-8"), err.buffer.getvalue().decode("utf-8")

    def test_real_example_and_warning_with_ascii_host(self):
        raw = (Path(__file__).resolve().parents[2] / "examples").joinpath("et200l-runner.map.json").read_bytes()
        self.assertEqual(json.loads(raw), example())
        code, out, err = self.invoke(raw)
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Mehrstationsplan", out)
        self.assertIn("Start: S5.I0 → S9.I3", out)
        self.assertIn("alle Sollausgänge AUS", out)
        self.assertTrue(out.endswith("S9.Q5 := S9.I3;\n"))
        doc = example()
        doc["project"]["program"] = "Lampe := NOT Start;"
        code, out, err = self.invoke(encoded(doc))
        self.assertEqual((code, err), (0, ""))
        self.assertIn("WARNUNG", out)
        self.assertIn("bereits EIN: S9.Q5", out)

    def test_from_original_uses_files_not_standard_input_and_reports_map_digest(self):
        examples = Path(__file__).resolve().parents[2] / "examples"
        project = examples / "symbolik.json"
        with TemporaryDirectory() as folder:
            args = ["--aus-original", str(project), sha256(project.read_bytes()).hexdigest(),
                    str(examples / "et200l-runner.bus.json"), str(examples / "et200l-runner.links.json"), folder]
            code, out, err = self.invoke(b"kein Entwurf", *args)
            self.assertEqual((code, err), (0, ""))
            raw = (Path(folder) / "runner.map.json").read_bytes()
            receipt, report = out.split("\n", 1)
            self.assertIn(sha256(raw).hexdigest(), receipt)
            self.assertEqual(self.invoke(raw), (0, report, ""))
            code, out, err = self.invoke(raw, *args)
            self.assertEqual((code, out), (1, ""))
            self.assertIn("existiert bereits", err)

    def test_original_comparison_distinguishes_difference_from_rejection(self):
        examples = Path(__file__).resolve().parents[2] / "examples"
        project = examples / "symbolik.json"
        args = ["--original-vergleichen", str(project), sha256(project.read_bytes()).hexdigest(),
                str(examples / "et200l-runner.bus.json"), str(examples / "et200l-runner.links.json")]
        with TemporaryDirectory() as folder:
            path = Path(folder) / "Browser Export.json"
            doc = example()
            path.write_bytes(encoded(doc))
            code, out, err = self.invoke(b"", *args, str(path))
            self.assertEqual((code, err), (0, ""))
            self.assertIn(sha256(path.read_bytes()).hexdigest(), out)
            self.assertIn("Gesamtstand: gleich", out)
            doc["links"].reverse()
            path.write_bytes(encoded(doc))
            code, out, err = self.invoke(b"", *args, str(path))
            self.assertEqual((code, err), (2, ""))
            self.assertIn("Bindungen: abweichend\nRunner-Ziel: gleich\nGesamtstand: abweichend", out)
            for invalid in (args, [*args, str(project)], [*args[:2], "0" * 64, *args[3:], str(path)]):
                code, out, err = self.invoke(encoded(example()), *invalid)
                self.assertEqual((code, out), (1, ""))
                self.assertIn("Vergleich nicht bestätigt", err)
            self.assertEqual(list(Path(folder).iterdir()), [path])
            self.assertEqual(path.read_bytes(), encoded(doc))

    def test_short_comparison_output_never_confirms_match(self):
        examples = Path(__file__).resolve().parents[2] / "examples"
        project = examples / "symbolik.json"
        argv = ["runner_preview.py", "--original-vergleichen", str(project), sha256(project.read_bytes()).hexdigest(),
                str(examples / "et200l-runner.bus.json"), str(examples / "et200l-runner.links.json"),
                str(examples / "et200l-runner.map.json")]
        with patch.object(sys, "argv", argv), patch.object(sys, "stdout") as out, patch.object(sys, "stderr") as err:
            out.buffer.write.return_value = 1
            self.assertEqual(main(), 1)
            self.assertIn(b"Unvollst", err.buffer.write.call_args.args[0])

    def test_invalid_cli_emits_no_partial_target(self):
        for raw, args in [(b"", ()), (b"[" * 1500, ()), (bytes(MAX_MAP_BYTES + 1), ()),
                          (encoded(example()), ("--run",)), (encoded({**example(), "links": []}), ())]:
            with self.subTest(length=len(raw), args=args):
                code, out, err = self.invoke(raw, *args)
                self.assertEqual((code, out), (1, ""))
                self.assertIn("Vorschau abgelehnt", err)
                self.assertNotIn("Traceback", err)

    def test_recompiled_operator_destination_or_station_order_mismatch_is_fatal(self):
        raw = encoded(example())
        for change in ({"program": "S9.Q5 := NOT S9.I3;"}, {"program": "S9.Q4 := S9.I3;"},
                       {"addresses": [9, 5]}):
            target = {**preview(raw)["target"], **change}
            actual = dp_runner.decode_project(encoded(target))
            with self.subTest(change=change), patch.object(dp_runner, "decode_project", return_value=actual):
                code, out, err = self.invoke(raw)
                self.assertEqual((code, out), (1, ""))
                self.assertIn("weicht von der zugeordneten Quelllogik ab", err)

    def test_limit_of_32_stations_and_extreme_id(self):
        doc = example()
        stations = doc["plan"]["stations"]
        stations[1]["id"] = 2147483647
        for entry in doc["links"]:
            entry["stationId"] = stations[1]["id"]
        stations.extend(station(n, n) for n in range(10, 40))
        self.assertEqual(len(preview(encoded(doc))["target"]["addresses"]), 32)
        stations.append(station(40, 40))
        with self.assertRaisesRegex(ValueError, "32"):
            preview(encoded(doc))
