"""SFC-Mischprofil ausschließlich mit künstlichen Speicherbildern, kein Transport."""

from contextlib import redirect_stdout, redirect_stderr
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from benchmarks.bench_rust_sfc import ring

import profile_map
from sentinel.projects.project_store import canonical_json, decode_project
from runtime import Runtime, ScanError
from sentinel.native.rust_scan import LIBRARY, RustScan
from sentinel.languages import sfc
import sfc_profile as adapter


ROOT = (Path(__file__).resolve().parents[2] / "examples")
PROJECT = ROOT / "schrittkette.json"
MAP = ROOT / "schrittkette.kanaele.json"
SOURCE, CHANNELS = PROJECT.read_bytes(), MAP.read_bytes()


def tagged(source=SOURCE, **changes):
    return canonical_json({**json.loads(CHANNELS), "project_sha256": sha256(source).hexdigest(), **changes})


def image(wahl=0, weiter=0, reset=0):
    return {7: ((wahl << 31) | (reset << 16)).to_bytes(4, "little"),
            6: bytes(2), 5: weiter.to_bytes(2, "little")}


SEQUENCE = [image(1), image(), image(0, 1), image(0, 0, 1), image(), image(0, 1), image()]


def large():
    """32 Schritte, 64 Kanten, 125 virtuelle Stationen und 32 Zielstationen."""
    addresses, graph = ring(32, 125)
    symbols, links, stations = [], [], []
    for i in range(32):
        stations.append(dict(address=i, ident=23 if i < 16 else 21))
        for port in ("I", "Q"):
            name = f"Signal_{port}_{i}"
            symbols.append(dict(name=name, address=addresses[-1-i if port == "I" else i], port=port, bit=i % 16))
            links.append(dict(symbol=name, address=16 + i % 16 if port == "I" else i % 16,
                              port=port, bit=i if port == "I" else i // 16))
    source = canonical_json(dict(version=5, addresses=addresses, symbols=symbols, program="", graph=graph))
    return source, tagged(source, stations=stations[::-1], links=links[::-1], master=125)


def cycle(high):
    return {a: bytes(2) if a < 16 else (0xffffffff if high else 0).to_bytes(4, "little")
            for a in range(32)}


class Probe(unittest.TestCase):
    def setUp(self):
        for name in ("dp_profile.ProfileScan", "dp_runner.open_bus", "sentinel.profibus.live_wire._DiagnosticLink.__enter__",
                     "profile_map._export_new", "sentinel.projects.project_store.save_project"):
            guard = patch(name, side_effect=AssertionError(name))
            mock = guard.start()
            self.addCleanup(guard.stop)
            self.addCleanup(mock.assert_not_called)

    def test_both_branches_wait_reset_action_order_and_stop(self):
        job = adapter._Probe(SOURCE, CHANNELS, None)
        self.assertEqual(job.core.mode, "STOP")
        with patch.object(job.core, "scan", wraps=job.core.scan) as scan:
            results = job.run(SEQUENCE)
        self.assertEqual([call.args[0] for call in scan.call_args_list], [{5: v} for v in (1, 0, 2, 4, 0, 2, 0)])
        self.assertEqual([call.kwargs["now_ns"] for call in scan.call_args_list], list(range(7)))
        self.assertEqual([(r.executed, r.following) for r in results],
                         [(1, 2), (2, 2), (2, 4), (4, 1), (1, 3), (3, 4), (4, 4)])
        self.assertEqual([tuple(q for _, _, q in r.stations) for r in results],
                         [(0, q, None) for q in (0, 32768, 32768)] +
                         [(8, 0, None), (0, 0, None), (0, 1, None), (8, 0, None)])
        self.assertEqual(results[0].stations[-1], (7, 1 << 31, None))
        self.assertEqual(job.core.mode, "STOP")
        self.assertEqual(job.core.station_words(), ((5, 0, 0),))
        self.assertEqual(job.core.sfc_position(), (1, None))
        with self.assertRaisesRegex(ValueError, "STOP"):
            job.run(SEQUENCE)
        self.assertEqual(adapter.probe(SOURCE, CHANNELS, [image()])[0].following, 3)

    def test_one_hot_inputs_and_unrelated_bits(self):
        for station, bits in ((5, 16), (6, 16), (7, 32)):
            for bit in range(bits):
                one = image()
                one[station] = (1 << bit).to_bytes(bits // 8, "little")
                r = adapter.probe(SOURCE, CHANNELS, [one, one, image(0, 1), one])
                self.assertEqual(r[0].following, 2 if (station, bit) == (7, 31) else 3)
                self.assertEqual(r[1].following, 4 if (station, bit) == (5, 0) else r[0].following)
                self.assertEqual(r[3].executed, 4)
                self.assertEqual(r[3].following, 1 if (station, bit) == (7, 16) else 4)

    def test_no_implicit_translation_or_wrong_project_language(self):
        for name in ("symbolik", "kontaktplan", "funktionsplan"):
            source = (ROOT / f"{name}.json").read_bytes()
            with self.assertRaisesRegex(ValueError, "Version 5"):
                adapter.probe(source, tagged(source), SEQUENCE)
        for args in ({}, {"kop": True}, {"fup": True}):
            with self.assertRaises(ValueError):
                profile_map._verified(SOURCE, CHANNELS, **args)
        core = decode_project(SOURCE)
        with self.assertRaises(TypeError):
            core.sfc_plan().steps[1] = None
        core.set_mode("RUN")
        with self.assertRaises(ValueError):
            core.sfc_plan()
        core.set_mode("STOP")
        with self.assertRaises(ValueError):
            Runtime().sfc_position()

    def test_byte_binding_utf8_limits_and_strict_schema(self):
        source = SOURCE.ljust(65536)
        channels = tagged(source).ljust(65536)
        self.assertEqual(adapter.probe(source, channels, SEQUENCE), adapter.probe(SOURCE, CHANNELS, SEQUENCE))
        for s, m in ((SOURCE + b" ", CHANNELS), (source + b" ", channels), (source, channels + b" "),
                     (b"\xff", tagged(b"\xff")), (SOURCE, b"\xff"), (bytearray(SOURCE), CHANNELS),
                     (SOURCE, tagged(version=True)), (SOURCE, tagged(master=5)),
                     (SOURCE, tagged(master=126)), (SOURCE, tagged(extra=0)),
                     (SOURCE, tagged().replace(b'"master":0', b'"master":0,"master":0'))):
            with self.assertRaises(ValueError):
                adapter.probe(s, m, SEQUENCE)

    def test_channel_shape_and_complete_explicit_alias_binding(self):
        links = json.loads(CHANNELS)["links"]
        for index, changed in ((0, dict(bit=32)), (0, dict(address=8)), (0, dict(bit=False)),
                               (0, dict(symbol="wahl")), (0, dict(bit=16)), (1, dict(bit=16)),
                               (3, dict(address=7)), (3, dict(port="I")), (3, dict(bit=16)),
                               (3, dict(bit=0)), (3, dict(symbol="Wahl"))):
            other = links.copy()
            other[index] = {**links[index], **changed}
            with self.assertRaises(ValueError):
                adapter.probe(SOURCE, tagged(links=other), SEQUENCE)
        for incomplete in (links[1:], links[:-1], links + links[:1]):
            with self.assertRaises(ValueError):
                adapter.probe(SOURCE, tagged(links=incomplete), SEQUENCE)
        doc = json.loads(SOURCE)
        doc["graph"]["steps"][1]["action"] = "s5.q0"
        doc["graph"]["transitions"][0]["operand"] = "s5.i0"
        source = canonical_json(doc)
        self.assertEqual(adapter.probe(source, tagged(source), SEQUENCE),
                         adapter.probe(SOURCE, CHANNELS, SEQUENCE))
        doc["symbols"].pop(3)
        source = canonical_json(doc)
        with self.assertRaisesRegex(ValueError, "Symbol"):
            adapter.probe(source, tagged(source, links=links[:3]+links[4:]), SEQUENCE)
        doc = json.loads(SOURCE)
        doc["symbols"].append(dict(name="Extra", address=5, port="I", bit=15))
        source = canonical_json(doc)
        with self.assertRaisesRegex(ValueError, "nicht verwendet"):
            adapter.probe(source, tagged(source, links=links + [dict(symbol="Extra", address=6, port="I", bit=1)]),
                          SEQUENCE)

    def test_all_images_checked_before_run(self):
        for bad in ({}, {5: bytes(2), 6: bytes(2)}, {**image(), 8: bytes(2)},
                    {**image(), 7: bytes(2)}, {**image(), 5: bytearray(2)},
                    {5.0: bytes(2), 6: bytes(2), 7: bytes(4)}):
            with patch.object(Runtime, "scan", side_effect=AssertionError), self.assertRaises(ValueError):
                adapter.probe(SOURCE, CHANNELS, SEQUENCE + [bad])
        for bad in ([], [image()] * 257, iter(SEQUENCE)):
            with self.assertRaises(ValueError):
                adapter.probe(SOURCE, CHANNELS, bad)

    def test_32_steps_and_ordered_station_image(self):
        for high in (True, False):
            result = adapter.probe(*large(), [cycle(high)] * 256)
            for i, sample in enumerate(result):
                step = (i if high else -i) % 32
                self.assertEqual(sample.executed, step + 1)
                self.assertEqual([a for a, _, _ in sample.stations], list(range(31, -1, -1)))
                self.assertEqual([q for a, _, q in sample.stations if a >= 16], [None] * 16)
                self.assertEqual({a: q for a, _, q in sample.stations if q}, {step % 16: 1 << (step // 16)})

    def test_initial_action_without_transitions_and_last_id(self):
        doc = json.loads(SOURCE)
        doc["graph"]["steps"] = [dict(doc["graph"]["steps"][0], id=65535, action="lInKs")]
        doc["graph"]["transitions"] = []
        raw = canonical_json(doc)
        m = tagged(raw, links=[json.loads(CHANNELS)["links"][3]])
        for sample in adapter.probe(raw, m, SEQUENCE):
            self.assertEqual((sample.executed, sample.following, sample.stations[1]), (65535, 65535, (6, 0, 32768)))

    def test_independent_signal_and_target_checks(self):
        resolve = sfc.resolve_operand

        def swapped(name, port, *args):
            return (5, 2) if name == "Wahl" else resolve(name, port, *args)

        with patch.object(sfc, "resolve_operand", swapped), self.assertRaisesRegex(ValueError, "Scanplan"):
            adapter.probe(SOURCE, CHANNELS, SEQUENCE)
        channel = adapter._resolve

        def wrong(plan):
            def redirect(entry):
                a, port, bit, alias = channel(plan)(entry)
                return a, port, 14 if alias == "Links" else bit, alias
            return redirect

        with patch.object(adapter, "_resolve", wrong), self.assertRaisesRegex(ValueError, "Kanaldatei"):
            adapter.probe(SOURCE, CHANNELS, SEQUENCE)

    def test_manual_decoder_cannot_move_the_reference_before_run(self):
        from dp_profile import Plan
        original = Plan.words
        data = image(1)

        def changed(plan, raw):
            raw[7] = bytes(4)
            return original(plan, raw)

        with (patch.object(Plan, "words", changed), patch.object(Runtime, "set_mode", side_effect=AssertionError),
              self.assertRaisesRegex(ValueError, "Eingangsfolge")):
            adapter.probe(SOURCE, CHANNELS, [data])
        self.assertEqual(data, image(1))

    def test_padding_cannot_hide_missing_s7_bytes(self):
        from dp_profile import Plan
        original = Plan.words

        def pad(plan, raw):
            raw[7] = raw[7].ljust(4, b"\0")
            return original(plan, raw)

        row = ["--bild", "S5:0000", "S6:0000", "S7:00000000"]
        with patch.object(Plan, "words", pad):
            self.assertEqual(self.cli(*row)[0], 0)
            with patch.object(Runtime, "set_mode", side_effect=AssertionError):
                code, out, err = self.cli(*row, *row[:-1], "S7:0000")
            self.assertEqual((code, out), (1, ""))
            self.assertIn("S7: genau 4 Eingangsbytes", err)

    def _stationary_step(self, backend):
        # Gleicher Schritt, gleiche Wörter und sogar derselbe Zeitstempel.
        # Der dritte Scan ist nur am Übernahmezähler zu unterscheiden.
        for fault in ("ok", "skip", "double", "time", "bool_time", "late", "iw", "tick", "bool_step", "bool_stop"):
            job = adapter._Probe(SOURCE, CHANNELS, backend)
            core = job.core
            scan, mode = core.scan, core.set_mode
            calls = []

            def calculate(words, *, now_ns):
                calls.append(now_ns)
                if len(calls) == 3:
                    if fault == "skip":
                        return core._outputs.copy()
                    if fault == "double":
                        scan(words, now_ns=now_ns)
                    if fault == "time":
                        now_ns += 1
                result = scan(words, now_ns=now_ns)
                if len(calls) == 3 and fault == "bool_time":
                    core._last_scan_ns = False
                return result

            def switch(command, **kwargs):
                if command == "STOP" and fault == "late":
                    scan({5: 1}, now_ns=0)
                mode(command, **kwargs)
                if command == "STOP":
                    if fault == "iw":
                        core._inputs[5] = 0
                    if fault == "tick":
                        scan({5: 1}, now_ns=0)
                    if fault == "bool_step":
                        core._sfc_cursor = (True, None)
                    if fault == "bool_stop":
                        core._stop_generation = True

            with (self.subTest(fault=fault), patch.object(core, "scan", calculate),
                  patch.object(core, "set_mode", switch)):
                images = [image(1)] * 3
                if fault == "ok":
                    rows = job.run(images, starts=(0, 0, 0))
                    self.assertEqual(rows[1], rows[2])
                    self.assertEqual(calls, [0, 0, 0])
                    self.assertTrue(core.confirms_words(inputs={5: 1}, scans=3))
                else:
                    with self.assertRaises(ScanError):
                        job.run(images, starts=(0, 0, 0))
                self.assertEqual(core.mode, "STOP")
                self.assertEqual(core.station_words()[0][2], 0)

    def test_stationary_step_needs_exact_commit_and_stop(self):
        self._stationary_step(None)

    @unittest.skipUnless(LIBRARY.is_file(), "Rust-Bibliothek lokal bauen")
    def test_native_stationary_step_needs_exact_commit_and_stop(self):
        self._stationary_step(RustScan())

    def test_truthy_instead_of_true_cannot_confirm_scan_or_stop(self):
        row = ["--bild", "S5:0000", "S6:0000", "S7:00000080"]
        confirms = Runtime.confirms_words
        for mode in ("RUN", "STOP"):
            def wrong(core, **kwargs):
                return 1 if core.mode == mode else confirms(core, **kwargs)

            with patch.object(Runtime, "confirms_words", wrong):
                code, out, err = self.cli(*row)
            self.assertEqual((code, out), (1, ""))
            self.assertIn("nicht bestätigt", err)

    def test_invalid_last_scan_never_returns_partial_result(self):
        for fault in ("stop", "changed", "input", "extra", "wrong_action", "bool", "missing", "abort"):
            job = adapter._Probe(SOURCE, CHANNELS, None)
            scan = job.core.scan

            def broken(inputs, *, now_ns):
                output = scan(inputs, now_ns=now_ns)
                if now_ns == 6:
                    if fault == "stop":
                        job.core.set_mode("STOP")
                    elif fault == "changed":
                        job.core._sfc_cursor = (1, 4)
                    elif fault == "input":
                        job.core._inputs[5] |= 8
                    elif fault == "extra":
                        output[5] = job.core._outputs[5] = 12
                    elif fault == "wrong_action":
                        output[5] = job.core._outputs[5] = 1
                    elif fault == "bool":
                        output[5] = True
                    elif fault == "missing":
                        output.clear()
                    else:
                        raise KeyboardInterrupt
                return output

            error = KeyboardInterrupt if fault == "abort" else ScanError
            with self.subTest(fault=fault), patch.object(job.core, "scan", broken), self.assertRaises(error):
                job.run(SEQUENCE)
            self.assertEqual((job.core.mode, job.core.sfc_position()), ("STOP", (1, None)))
            self.assertEqual(job.core.station_words()[0][2], 0)

    def test_stop_before_start_during_handoff_and_at_final_stop(self):
        for phase in ("before", "after", "closing", "interrupt", "not_stopped"):
            job = adapter._Probe(SOURCE, CHANNELS, None)
            mode = job.core.set_mode
            calls = []

            def switch(requested, **kwargs):
                calls.append(requested)
                if phase == "before" and requested == "RUN":
                    mode("STOP")
                if phase == "closing" and requested == "STOP":
                    mode("STOP")
                if phase == "interrupt" and calls == ["RUN", "STOP"]:
                    raise KeyboardInterrupt
                if phase == "not_stopped" and requested == "STOP":
                    return
                mode(requested, **kwargs)
                if phase == "after" and requested == "RUN":
                    mode("STOP")

            error = {"before": ValueError, "interrupt": KeyboardInterrupt}.get(phase, ScanError)
            with (self.subTest(phase=phase), patch.object(job.core, "set_mode", switch),
                  patch.object(job.core, "scan", wraps=job.core.scan) as scan, self.assertRaises(error)):
                job.run(SEQUENCE)
            self.assertEqual(scan.call_count, 0 if phase in ("before", "after") else 7)
            if phase == "not_stopped":
                mode("STOP")  # Das Testdouble hat den vorigen STOP vollständig unterdrückt.
            self.assertEqual((job.core.mode, job.core.sfc_position()), ("STOP", (1, None)))
            self.assertEqual(job.core.station_words()[0][2], 0)

    def test_required_table_never_use_dynamic_backend_or_fallback(self):
        for compile_sfc in (None, lambda *_: None, lambda *_: lambda active, inputs: ({5: 0}, 3)):
            backend = SimpleNamespace(compile_sfc=compile_sfc)
            with patch.object(Runtime, "scan", side_effect=AssertionError), self.assertRaisesRegex(ValueError, "Tabelle"):
                adapter.probe(SOURCE, CHANNELS, [image()], rust_backend=backend)

    def cli(self, *args, output=None, error=None):
        out = StringIO() if output is None else output
        err = StringIO() if error is None else error
        with redirect_stdout(out), redirect_stderr(err):
            try:
                code = adapter.main([str(PROJECT), str(MAP), *args])
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue(), "" if err.closed else err.getvalue()

    def test_explicit_cli_and_no_export_or_device_option(self):
        row = ["--bild", "S5:0000", "S6:0000", "S7:00000080"]
        code, out, err = self.cli(*row, *row)
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Wahl · S5.I0 → S7.I31", out)
        self.assertIn("#2 Schritt 2 → 2", out)
        self.assertIn("S6 IW=0 Soll-QW=32768", out)
        self.assertIn("S7 IW=2147483648 ohne Q", out)
        self.assertIn("STOP · zurück auf Schritt 1", out)
        for args in ([], row[:-1], row + ["--bild", "S5:XX00", *row[2:]],
                     row * 257, row + ["--port", "/synthetic"], row + ["--export", "disabled"]):
            result = self.cli(*args)
            self.assertNotEqual(result[0], 0)
            self.assertEqual(result[1], "")

    def test_short_output_and_closed_error_channel(self):
        class Short(StringIO):
            def write(self, text):
                return super().write(text[:8])
        closed = StringIO()
        closed.close()
        args = ["--bild", "S5:0000", "S6:0000", "S7:00000080"]
        code, _, err = self.cli(*args, output=Short())
        self.assertEqual(code, 1)
        self.assertIn("Bericht verwerfen", err)
        self.assertEqual(self.cli(*args, output=Short(), error=closed)[0], 1)

    @unittest.skipUnless(LIBRARY.is_file(), "Rust-Bibliothek lokal bauen")
    def test_native_all_words_and_restarts(self):
        backend = RustScan()
        with patch.object(backend, "_execute_sfc", wraps=backend._execute_sfc) as execute:
            for start in range(0, 65536, 256):
                images = [{5: n.to_bytes(2, "little"), 6: bytes(2),
                           7: ((n * 40503 & 65535) << 16).to_bytes(4, "little")}
                          for n in range(start, start + 256)]
                self.assertEqual(adapter.probe(SOURCE, CHANNELS, images),
                                 adapter.probe(SOURCE, CHANNELS, images, rust_backend=backend))
            self.assertEqual(execute.call_count, 256 * 4 * 2)
        for high in (True, False):
            images = [cycle(high)] * 256
            self.assertEqual(adapter.probe(*large(), images), adapter.probe(*large(), images, rust_backend=backend))

    @unittest.skipUnless(LIBRARY.is_file(), "Rust-Bibliothek lokal bauen")
    def test_native_error_no_run_no_retry(self):
        backend = RustScan()
        with (patch.object(backend, "_execute_sfc", return_value=0) as execute,
              patch.object(Runtime, "scan", side_effect=AssertionError),
              self.assertRaisesRegex(ValueError, "SFC-Plan")):
            adapter.probe(SOURCE, CHANNELS, SEQUENCE, rust_backend=backend)
        self.assertEqual(execute.call_count, 1)
        with patch("sentinel.native.rust_scan.RustScan", side_effect=ValueError("Bibliothek fehlt")):
            code, out, err = self.cli("--rust-scan", "--bild", "S5:0000", "S6:0000", "S7:00000080")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("Bibliothek fehlt", err)

    def test_simultaneous_signals_only_one_transition_and_invalid_graph(self):
        both = [image(1, 1, 1)] * 4
        expected = [(1, 2, 0, 0), (2, 4, 0, 32768), (4, 1, 8, 0), (1, 2, 0, 0)]
        result = adapter.probe(SOURCE, CHANNELS, both)
        self.assertEqual([(r.executed, r.following, r.stations[0][2], r.stations[1][2]) for r in result], expected)
        doc = json.loads(SOURCE)
        doc["graph"]["transitions"].reverse()
        raw = canonical_json(doc)
        self.assertEqual(adapter.probe(raw, tagged(raw), both), result)
        doc["graph"]["transitions"][-1]["negated"] = True
        raw = canonical_json(doc)
        with patch.object(Runtime, "scan", side_effect=AssertionError), self.assertRaisesRegex(ValueError, "komplement"):
            adapter.probe(raw, tagged(raw), both)

    def test_no_operands_no_dummy_assignment(self):
        doc = json.loads(SOURCE)
        doc["symbols"] = []
        doc["graph"]["steps"] = doc["graph"]["steps"][:1]
        doc["graph"]["transitions"] = []
        raw = canonical_json(doc)
        mapping = tagged(raw, links=[], stations=[dict(address=7, ident=21)])
        self.assertEqual(adapter.probe(raw, mapping, [{7: b"\xff" * 4}]),
                         (adapter.Sample(1, 1, ((7, 4294967295, None),)),))


class MemoryImages(unittest.TestCase):
    def test_reuse_complete_detached_bytes_after_memory_bus_closed(self):
        # Bestehender ST-Speicherbustest unverändert. Keine SFC an den
        # Transport übergeben; hier erst nach dessen Ende die Bilder lesen.
        from tests.profibus.test_dp_shadow import ShadowTests
        case = ShadowTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        images = []

        def capture(scan):
            evaluate = scan.evaluate

            def copy(replies, **kwargs):
                images.append(replies.copy())
                return evaluate(replies, **kwargs)
            scan.evaluate = copy

        case.drive(rounds=2, hook=capture)
        self.assertTrue(case.bus.closed)
        self.assertEqual(len(case.bus.dx_frames), 18)
        self.assertEqual([row[3].hex() for row in images], ["01000080", "00000000"])
        doc = json.loads(CHANNELS)
        for entry in doc["stations"] + doc["links"]:
            entry["address"] -= 4
        mapping = canonical_json(doc)
        with patch.object(type(case.bus), "write", side_effect=AssertionError):
            for backend in (None, RustScan()) if LIBRARY.is_file() else (None,):
                result = adapter.probe(SOURCE, mapping, images, rust_backend=backend)
                self.assertEqual([(r.executed, r.following, r.stations[1][2]) for r in result],
                                 [(1, 2, 0), (2, 2, 32768)])
        self.assertEqual(len(case.bus.dx_frames), 18)
