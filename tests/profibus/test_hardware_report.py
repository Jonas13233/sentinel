"""GET /api/hardware: Wegwerfdateien, HTTP im Speicher und kontrollierte Uhr."""

from contextlib import nullcontext, redirect_stderr, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import dp_runner
from runner_preview import preview
from runner_service import Station, _command
from sentinel.native import rust_scan
import server
from runtime import Runtime
from tests.profibus.test_dp_runner import FakeBus


NOW = 1024.0
MAX_REPORT_BYTES = 65536  # bestehendes Limit des GET-Handlers
PRIVATE_MARKER = "INTERNER_TESTMARKER"


def station(address=5, inputs=0, outputs=65535, online=True):
    return dict(address=address, inputs=inputs, outputs=outputs, online=online)


def report(**changes):
    return {"timestamp": NOW, "active": True, "message": "Lokale Busmeldung",
            "stations": [station()], **changes}


def encode(document):
    return json.dumps(document, separators=(",", ":")).encode("utf-8")


class MemoryHandler(server.Handler):
    """Führt do_GET und send aus, ohne den HTTP-Server zu instanziieren."""

    def __init__(self, state):
        self.server = state
        self.command = "GET"
        self.path = "/api/hardware"
        self.requestline = f"{self.command} {self.path} HTTP/1.1"
        self.request_version = "HTTP/1.1"
        self.wfile = io.BytesIO()

    def local(self):
        return True  # Host-/Origin-Prüfung ist nicht Gegenstand dieser Tests.

    def response(self):
        self.do_GET()
        headers, body = self.wfile.getvalue().split(b"\r\n\r\n", 1)
        status = int(headers.split(b"\r\n", 1)[0].split()[1])
        return status, json.loads(body)


class HardwareReportTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "report.json"

    def raw(self, data):
        self.path.write_bytes(data)
        return self.get_path(self.path)

    def get_path(self, path, *, now=NOW):
        runtime = {"ticks": 17, "outputs": {5: 23}}
        trace = [{"tick": 17}]
        state = SimpleNamespace(hardware_status=path, runtime=runtime, trace=trace)
        with patch.object(server.time, "time", return_value=now):
            status, body = MemoryHandler(state).response()
        self.assertEqual(status, 200)
        self.assertEqual(set(vars(state)), {"hardware_status", "runtime", "trace"})
        self.assertIs(state.hardware_status, path)
        self.assertIs(state.runtime, runtime)
        self.assertIs(state.trace, trace)
        self.assertEqual(runtime, {"ticks": 17, "outputs": {5: 23}})
        self.assertEqual(trace, [{"tick": 17}])
        return body

    def get_report(self, document):
        return self.raw(encode(document))

    def assert_unconfirmed(self, body):
        self.assertEqual(set(body), {"active", "timestamp", "age_ms", "message", "stations"})
        self.assertIsNone(body["age_ms"])
        self.assertIs(body["active"], False)
        self.assertIsNone(body["timestamp"])
        self.assertEqual(body["stations"], [])
        self.assertIsInstance(body["message"], str)
        self.assertRegex(body["message"].lower(),
                         r"kein|nicht|fehlt|fehlend|keine|ohne|veraltet|ungültig|unlesbar|abgelaufen|fehler")
        self.assertNotIn(PRIVATE_MARKER, body["message"])

    def assert_confirmed(self, body, document, age_ms):
        # Python vergleicht bool und int sonst als gleich (True == 1).
        self.assertIs(type(body["age_ms"]), int)
        self.assertIs(body["active"], document["active"])
        for row in body["stations"]:
            for field in ("address", "inputs", "outputs"):
                self.assertIs(type(row[field]), int)
            self.assertIs(type(row["online"]), bool)
        self.assertEqual(body, {**document, "age_ms": age_ms})

    def test_strict_target_hash_only_with_stations(self):
        digest = "f1" * 32
        row = report(target_sha256=digest)
        self.assert_confirmed(self.get_report(row), row, 0)
        for value in (None, True, 0, [digest], digest.upper(), digest[:-1], digest + "\n", "z" * 64):
            self.assert_unconfirmed(self.get_report(report(target_sha256=value)))
        self.assert_unconfirmed(self.get_report(dict(row, stations=[])))
        self.assert_unconfirmed(self.get_report(dict(row, timestamp=NOW - 3)))
        self.assertNotIn("target_sha256", self.get_report(report()))

    def drive_target(self, target, *, flags=("--shadow",), fault=None):
        directory = self.path.parent
        source = directory / "V1.json"
        source.write_text(json.dumps(target, indent=2), encoding="utf-8")
        bus = FakeBus(tuple(target["addresses"]))
        run, write = dp_runner.run, dp_runner.atomic_status
        rows = []

        def drive(*args, **kwargs):
            result = run(*args, clock=bus.clock, pause=bus.pause, **kwargs)
            if fault == "change":
                args[1].set_program("S9.Q5 := NOT S9.I3;")
            return result

        def publish(path, data):
            if fault == "initial":
                raise OSError("Startmeldung fehlgeschlagen")
            write(path, data)
            self.assertNotIn(PRIVATE_MARKER, path.read_text())
            rows.append(self.get_path(path))
            self.assert_confirmed(rows[-1], data, 0)

        def opening(*args, **kwargs):
            if fault == "open":
                raise OSError("Öffnungsfehler")
            return nullcontext(bus)

        with (patch.object(dp_runner, "_pinned_port", nullcontext),
              patch.object(dp_runner, "_LOCK_ROOT", directory),
              patch.object(dp_runner, "open_bus", side_effect=opening) as opened,
              patch.object(dp_runner, "run", drive), patch.object(dp_runner, "atomic_status", publish),
              patch.object(dp_runner, "time", return_value=NOW), patch.object(dp_runner.signal, "signal"),
              redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err):
            rc = dp_runner.main([str(source), "--port", "/synthetisch", "--duration", "1",
                                 "--status-file", str(self.path), *flags])
        self.assertEqual(rc, int(bool(fault)), err.getvalue())
        self.assertEqual(opened.call_count, int(fault not in ("locked", "initial")))
        if fault in ("locked", "initial"):
            self.assertEqual(rows, [])
            if fault == "initial":
                self.assertIn("Startmeldung fehlgeschlagen", err.getvalue())
            return
        self.assertEqual(rows[0]["stations"], [])
        self.assertNotIn("target_sha256", rows[0])
        if fault == "open":
            self.assertEqual(len(rows), 1)
            return
        self.assertGreater(len(rows), 2)
        self.assertFalse(any(s["online"] for s in rows[-1]["stations"]))
        self.assertFalse(rows[-1]["active"])
        self.assertGreater(rows[-1]["scan_timing"]["scans"], 0)
        if "--enable-outputs" not in flags:
            self.assertTrue(all(not any(q.values()) for _, q in bus.calls))
        else:
            self.assertTrue(any(any(q.values()) for _, q in bus.calls))
            self.assertTrue(all(not any(q.values()) for _, q in bus.calls[bus.null_start:]))
        return rows[1:], out.getvalue()

    def test_loaded_target_matches_console_and_preview_not_source_bytes(self):
        mapping = (Path(__file__).resolve().parents[2] / "examples") / "et200l-runner.map.json"
        console = Station()
        job = console.install(console.prepare(mapping)["confirmation"])
        target = preview(mapping.read_bytes())["target"]
        self.assertEqual(json.loads(job.target), target)
        digest = hashlib.sha256(job.target).hexdigest()
        self.assertEqual(digest, "9a9288d6dd0c5066263d31e063b1c6f1d7b687e9b0a66da09f278c4c1d7ea29c")
        for ending in ("\n", "\r", "\r\n"):
            doc = dict(program=target["program"].replace("\n", ending), version=1, addresses=[5, 9])
            rows, _ = self.drive_target(doc)
            self.assertTrue(all(r["target_sha256"] == digest for r in rows))
            self.assertNotIn("S9.Q5", json.dumps(rows))
        hashes = {digest}
        for change in (dict(addresses=[9, 5]), dict(program=target["program"].rstrip()),
                       dict(program=target["program"] + "(* Ä " + PRIVATE_MARKER + " *)"),
                       dict(program="S9.Q5 := NOT S9.I3;\n")):
            rows, _ = self.drive_target(dict(target, **change))
            hashes.add(rows[-1]["target_sha256"])
        self.assertEqual(len(hashes), 5)
        with self.assertRaisesRegex(ValueError, "Unicode"):
            dp_runner.decode_project(encode(dict(target, program="(*\ud800*)S5.Q0 := TRUE;")))

    def test_stop_console_compares_actual_final_reports_not_the_map_file(self):
        source = self.path.with_name("Entwurf.json")
        source.write_bytes((Path(__file__).resolve().parents[2] / "examples/et200l-runner.map.json").read_bytes())
        console = Station()
        job = console.install(console.prepare(source)["confirmation"])
        target = json.loads(job.target)
        source.unlink()
        for change, order, digest in (
            ({}, "gleich", "gleich"),
            (dict(program="S9.Q5 := NOT S9.I3;\n"), "gleich", "abweichend"),
            (dict(addresses=[9, 5]), "abweichend", "abweichend"),
        ):
            with self.subTest(change=change):
                self.drive_target(dict(target, **change))
                before = self.path.read_bytes()
                with patch("sentinel.profibus.hardware_report.time.time", return_value=NOW + 0.125):
                    lines = _command(console, f"dp-vergleichen {self.path}").splitlines()
                self.assertIn(f"STOP · RAM-Stand {job.installation}", lines)
                self.assertIn("DP-Meldung (UTC): 1970-01-01T00:17:04.000Z · Alter beim Lesen: 125 ms", lines)
                self.assertIn("Sollausgänge laut Meldung freigegeben: nein", lines)
                self.assertIn(f"Stationsfolge: {order}", lines)
                self.assertIn(f"Zielprüfsumme: {digest}", lines)
                self.assertIn("V1-Ziel: " + ("abweichend" if change else "gleich"), lines)
                self.assertEqual(self.path.read_bytes(), before)
                self.assertIs(console.installed, job)

    def test_new_attempt_replaces_old_target_but_not_while_locked(self):
        target = dict(version=1, addresses=[5], program="S5.Q0 := S5.I0;")
        rows, _ = self.drive_target(target, flags=())
        live, _ = self.drive_target(target, flags=("--enable-outputs",))
        self.assertTrue(any(r["active"] for r in live))
        self.assertEqual(rows[-1]["target_sha256"], live[-1]["target_sha256"])
        marker = self.path.parent / dp_runner._LOCK_NAME
        marker.touch()
        self.drive_target(target, fault="locked")
        self.assertEqual(self.get_path(self.path), live[-1])
        marker.unlink()
        self.drive_target(target, fault="open")
        self.assertNotIn("target_sha256", self.get_path(self.path))
        self.assertTrue(marker.exists())

    def test_initial_status_failure_before_adapter_open_keeps_lock(self):
        target = dict(version=1, addresses=[5], program="S5.Q0 := S5.I0;")
        self.drive_target(target, flags=("--enable-outputs",), fault="initial")
        self.assertTrue((self.path.parent / dp_runner._LOCK_NAME).exists())
        self.assertFalse(self.path.exists())
        self.drive_target(target, fault="locked")

    def test_changed_program_keeps_inactive_final_without_target(self):
        rows, _ = self.drive_target(dict(version=1, addresses=[5, 9], program="S9.Q5 := S9.I3;"),
                                    fault="change")
        self.assertNotIn("target_sha256", rows[-1])
        self.assertIn("Ziel passt nicht", rows[-1]["message"])
        self.assertTrue((self.path.parent / dp_runner._LOCK_NAME).exists())

    @unittest.skipUnless(rust_scan.LIBRARY.is_file(), "Optionaler Rust-Kern fehlt")
    def test_same_target_for_native_and_reference_shadow(self):
        target = dict(version=1, addresses=[5, 9],
                      program="".join(f"S9.Q{i} := S5.I{i} AND NOT S9.I{i};\n" for i in range(16)))
        reference, _ = self.drive_target(target)
        native, output = self.drive_target(target, flags=("--shadow", "--rust-scan"))
        self.assertIn("Prüfbetrieb: Rust", output)
        self.assertEqual(native, reference)


    def test_runner_reports_through_atomic_file_on_input_loss_and_shutdown(self):
        bus = FakeBus((5,))
        bus.reply_at((0, 5, 32768))  # Danach keine weiteren Nutzdaten.
        bus.missing = lambda address: True  # Auch Nulltransfer bleibt unbestätigt.
        runtime = Runtime([5])
        runtime.set_program("S5.Q5 := S5.I15;")
        observed = []

        def publish(data):
            dp_runner.atomic_status(self.path, data)
            observed.append(self.get_path(self.path, now=data["timestamp"]))

        with patch.object(dp_runner, "time", side_effect=lambda: NOW + bus.clock()):
            code, message = dp_runner.run(bus, runtime, (5,), 1, enable_outputs=True,
                                          publish=publish, clock=bus.clock, pause=bus.pause)
        self.assertEqual(code, 1)
        self.assertIn("keine frischen Eingangsdaten", message)
        self.assertIn("Nulltransfer nicht bestätigt", message)
        self.assertEqual(runtime.mode, "STOP")
        self.assertFalse(observed[0]["active"])
        self.assertEqual(observed[0]["stations"], [station(5, 0, 0, False)])
        self.assertTrue(any(row["active"] and row["stations"] == [station(5, 32768, 32)]
                            for row in observed))
        end = observed[-1]
        self.assertFalse(end["active"])
        self.assertEqual(end["stations"], [station(5, 32768, 0, False)])
        self.assertEqual(end["message"], message)
        self.assert_unconfirmed(self.get_path(self.path, now=end["timestamp"] + 3))

    def test_exact_scan_span_and_both_extrema_required(self):
        timing = dict(scans=4, min_ns=40_000_000, max_ns=60_000_000, span_ns=150_000_000)
        for row in (timing, dict(timing, span_ns=140_000_000), dict(timing, span_ns=160_000_000),
                    dict(scans=1, min_ns=None, max_ns=None, span_ns=0),
                    dict(scans=2, min_ns=999_999, max_ns=999_999, span_ns=999_999),
                    dict(scans=101, min_ns=600_000_000, max_ns=600_000_000, span_ns=60_000_000_000),
                    dict(scans=60_000, min_ns=1_000_000, max_ns=1_000_000, span_ns=59_999_000_000)):
            document = report(scan_timing=row)
            self.assert_confirmed(self.get_report(document), document, 0)
        empty = dict(scans=0, min_ns=None, max_ns=None, span_ns=0)
        doc = report(active=False, scan_timing=empty)
        self.assert_confirmed(self.get_report(doc), doc, 0)
        self.assert_unconfirmed(self.get_report(report(scan_timing=empty)))
        self.assert_unconfirmed(self.get_report(report(scan_timing=timing, stations=[])))
        for bad in (None, [], {}, True, dict(timing, private=PRIVATE_MARKER),
                    dict(timing, scans=2, span_ns=50_000_000), dict(timing, scans=1),
                    dict(timing, span_ns=139_999_999), dict(timing, span_ns=160_000_001),
                    dict(timing, min_ns=61_000_000), dict(timing, scans=-1),
                    dict(empty, scans=1, span_ns=1), dict(empty, scans=1, min_ns=0),
                    dict(scans=2, min_ns=0, max_ns=0, span_ns=0),
                    dict(scans=2, min_ns=600_000_001, max_ns=600_000_001, span_ns=600_000_001),
                    dict(scans=60_001, min_ns=1_000_000, max_ns=1_000_000, span_ns=60_000_000_000),
                    dict(scans=1000, min_ns=1_000_000, max_ns=300_000_000, span_ns=60_000_000_001)):
            with self.subTest(bad=bad):
                self.assert_unconfirmed(self.get_report(report(scan_timing=bad)))
        for key in timing:
            omitted = timing.copy()
            del omitted[key]
            self.assert_unconfirmed(self.get_report(report(scan_timing=omitted)))
            for value in (True, False, float(timing[key]), str(timing[key]), None):
                self.assert_unconfirmed(self.get_report(report(scan_timing={**timing, key: value})))

    def test_runner_full_round_timing_includes_only_accepted_starts(self):
        for mode in ("zero", "live", "shadow"):
            with self.subTest(mode=mode):
                bus = FakeBus((5,))
                bus.reply_at((0, 5, 1), (0.04, 5, 0), (0.09, 5, 1), (0.15, 5, 0))
                bus.missing = lambda _: bus.null_start is None
                runtime = Runtime([5])
                runtime.set_program("S5.Q5 := S5.I0;")
                trace = dp_runner.ShadowTrace() if mode == "shadow" else None
                observed = []

                def publish(data):
                    dp_runner.atomic_status(self.path, data)
                    observed.append(self.get_path(self.path, now=data["timestamp"]))

                with patch.object(dp_runner, "time", side_effect=lambda: NOW + bus.clock()):
                    code, message = dp_runner.run(bus, runtime, (5,), 1, enable_outputs=mode == "live",
                                                  shadow=trace, publish=publish, clock=bus.clock, pause=bus.pause)
                self.assertEqual((code, runtime.mode), (1, "STOP"))
                self.assertIn("keine frischen Eingangsdaten", message)
                self.assertEqual(observed[0]["scan_timing"], dict(scans=0, min_ns=None, max_ns=None, span_ns=0))
                expected = dict(scans=4, min_ns=40_000_000, max_ns=60_000_000, span_ns=150_000_000)
                self.assertGreater(len(observed), 2)
                for row in observed[1:]:
                    self.assertEqual(row["scan_timing"], expected)
                self.assertEqual(observed[-1]["message"], message)
                self.assertFalse(observed[-1]["active"])
                self.assertEqual(observed[1]["active"], mode == "live")
                self.assertEqual(any(q[5] for _, q in bus.calls), mode == "live")
                if trace is not None:
                    self.assertEqual(trace.intervals(), (40_000_000, 50_000_000, 60_000_000))
                self.assert_unconfirmed(self.get_path(self.path, now=observed[-1]["timestamp"] + 3))

    def test_timing_starts_after_run_switch_and_covers_evicted_scans(self):
        bus, runtime, trace = FakeBus((5,)), Runtime([5]), dp_runner.ShadowTrace()
        switch = runtime.set_mode
        stamps, status = [], []

        def delayed_run(mode, **kwargs):
            if mode == "RUN":
                bus.now += 0.02
            switch(mode, **kwargs)

        def pause(_):
            bus.now += 0.06 if len(bus.calls) == 1 else 0.01

        def publish(data):
            status.append(data)
            stamps.append(trace.count)

        with patch.object(runtime, "set_mode", delayed_run), patch.object(dp_runner, "time", return_value=NOW):
            code, msg = dp_runner.run(bus, runtime, (5,), 3.1, shadow=trace, clock=bus.clock,
                                      pause=pause, publish=publish)
        self.assertEqual((code, runtime.mode), (0, "STOP"), msg)
        self.assertGreater(trace.count, 256)
        self.assertEqual(len(trace.samples), 256)
        self.assertEqual([row["scan_timing"]["scans"] for row in status], stamps)
        dp_runner.atomic_status(self.path, status[-1])
        timing = self.get_path(self.path)["scan_timing"]
        self.assertEqual(timing["max_ns"], 60_000_000)
        self.assertEqual(timing["span_ns"], trace.samples[-1][0] - 20_000_000)
        self.assertEqual(timing["span_ns"] / (trace.count - 1), trace.intervals()[1])

    def test_long_interval_is_not_a_station_timeout(self):
        bus, trace, status = FakeBus((5,)), dp_runner.ShadowTrace(), []

        class SlowBytes(bytes):
            def __len__(self):
                bus.now += 0.1
                return super().__len__()

        def reply():
            if len(bus.calls) == 1:
                return 5, bytes(2)
            if len(bus.calls) == 2:
                bus.now = 0.299
                return 5, SlowBytes(2)
            return None

        bus.error = reply
        with patch.object(dp_runner, "time", return_value=NOW):
            code, msg = dp_runner.run(bus, Runtime([5]), (5,), 0.41, shadow=trace, clock=bus.clock,
                                      pause=bus.pause, publish=status.append)
        self.assertEqual(code, 0, msg)
        self.assertEqual(trace.intervals(), (399_000_000,) * 3)
        self.assertEqual(self.get_report(status[-1])["scan_timing"]["span_ns"], 399_000_000)

    def test_final_only_and_interrupted_scan_never_counted(self):
        for event in ("stop", "expiry", "error"):
            bus, runtime, status = FakeBus((5,)), Runtime([5]), []
            scan = runtime.scan
            starts = []

            def interrupted(words, *, now_ns):
                starts.append(now_ns)
                result = scan(words, now_ns=now_ns)
                if len(starts) == 2:
                    if event == "stop":
                        runtime.set_mode("STOP")
                    elif event == "expiry":
                        bus.now += dp_runner.INPUT_TIMEOUT
                    else:
                        raise ValueError("Defekter Scan")
                return result

            with self.subTest(event=event), patch.object(runtime, "scan", interrupted):
                code, msg = dp_runner.run(bus, runtime, (5,), 1, enable_outputs=True,
                                          publish_final=status.append, clock=bus.clock, pause=bus.pause)
                self.assertEqual((code, runtime.mode, len(status), len(starts)), (1, "STOP", 1, 2), msg)
                self.assertEqual(status[0]["scan_timing"], dict(scans=1, min_ns=None, max_ns=None, span_ns=0))
                self.assertFalse(status[0]["active"])

    def test_age_uses_report_timestamp_and_rounds_up(self):
        for delta, age_ms in ((0, 0), (0.00025, 1), (0.125, 125), (2.9985, 2999)):
            with self.subTest(delta=delta):
                document = report(timestamp=NOW - delta)
                self.assert_confirmed(self.get_report(document), document, age_ms)

    def test_age_at_cutoff_future_or_rounded_to_cutoff_is_unconfirmed(self):
        for delta in (-0.00025, 2.9995, 3.0, 3.0005):
            with self.subTest(delta=delta):
                self.assert_unconfirmed(self.get_report(report(timestamp=NOW - delta)))

    def test_missing_empty_or_unreadable_report_is_unconfirmed(self):
        self.assert_unconfirmed(self.get_path(None))
        self.assert_unconfirmed(self.get_path(self.path))
        for data in (b"", b" \r\n"):
            self.assert_unconfirmed(self.raw(data))
        with patch("sentinel.profibus.hardware_report.read_regular_file", side_effect=PermissionError(PRIVATE_MARKER)):
            self.assert_unconfirmed(self.get_path(self.path))

    def test_only_regular_file_without_link_or_fifo(self):
        self.assert_unconfirmed(self.get_path(self.path.parent))
        self.assert_confirmed(self.get_report(report()), report(), 0)
        alias = self.path.with_name("alias")
        alias.symlink_to(self.path)
        self.assert_unconfirmed(self.get_path(alias))
        fifo = self.path.with_name("pipe")
        os.mkfifo(fifo)
        # Bei einer Regression nicht auf einen FIFO-Schreiber warten.
        original_open = os.open

        def guarded_open(path, flags, *args, **kwargs):
            if path == fifo:
                self.assertTrue(flags & os.O_PATH)
            return original_open(path, flags, *args, **kwargs)

        with patch("os.open", guarded_open):
            self.assert_unconfirmed(self.get_path(fifo))

    def test_fresh_active_report_with_empty_station_list_is_supported(self):
        for message in ("Test", ""):
            with self.subTest(message=message):
                document = report(stations=[], message=message)
                self.assert_confirmed(self.get_report(document), document, 0)

    def test_valid_station_range_and_max_count_in_fresh_inactive_report(self):
        rows = [station(address, inputs=65535 if address % 2 else 0,
                        outputs=0 if address % 2 else 65535, online=bool(address % 2))
                for address in range(126) if address != 2]
        self.assertEqual(len(rows), 125)
        document = report(timestamp=int(NOW), active=False, stations=rows)
        self.assert_confirmed(self.get_report(document), document, 0)
        self.assert_unconfirmed(self.get_report(report(stations=rows + [station(0)])))

    def test_extra_fields_are_not_forwarded_or_used_as_age(self):
        document = report(stations=[station(0, 123, 456, False), station(125)],
                          timestamp=NOW - 0.125)
        extended = {**document, "age_ms": 1, "private": PRIVATE_MARKER,
                    "stations": [{**row, "extra": {"detail": PRIVATE_MARKER}}
                                 for row in document["stations"]]}
        self.assert_confirmed(self.get_report(extended), document, 125)

    def test_report_requires_an_object_with_all_correctly_typed_fields(self):
        for root in (None, [], [report()], False, "Meldung", 1):
            with self.subTest(root=root):
                self.assert_unconfirmed(self.get_report(root))
        invalid = {
            "timestamp": (True, None, str(NOW), [], {}, float("nan"), float("inf"),
                          -float("inf"), 10**400),
            "active": (1, 0, "true", None, [], {}),
            "message": (1, False, None, [], {"text": "verschachtelt"}),
            "stations": (None, {}, "[]", 1, False),
        }
        for field, values in invalid.items():
            with self.subTest(missing=field):
                incomplete = report()
                del incomplete[field]
                self.assert_unconfirmed(self.get_report(incomplete))
            for value in values:
                with self.subTest(field=field, value=value):
                    self.assert_unconfirmed(self.get_report(report(**{field: value})))

    def test_a_single_invalid_station_invalidates_the_whole_report(self):
        for row in (None, [], [station()], 5, "Station", False):
            with self.subTest(row=row):
                self.assert_unconfirmed(self.get_report(report(stations=[station(0), row])))
        invalid = {
            "address": (-1, 2, 126, True, 5.0, "5", None, [5]),
            "inputs": (-1, 65536, False, 0.0, "0", None, {"word": 0}),
            "outputs": (-1, 65536, True, 1.0, "1", None, [1]),
            "online": (0, 1, "true", None, [], {}),
        }
        for field, values in invalid.items():
            with self.subTest(missing=field):
                incomplete = station()
                del incomplete[field]
                self.assert_unconfirmed(self.get_report(report(stations=[station(0), incomplete])))
            for value in values:
                with self.subTest(field=field, value=value):
                    row = {**station(), field: value}
                    self.assert_unconfirmed(self.get_report(report(stations=[station(0), row])))
        with self.subTest(label="doppelte Adresse mit anderen Werten"):
            rows = [station(5), station(5, inputs=1, online=False)]
            self.assert_unconfirmed(self.get_report(report(stations=rows)))

    def test_truncated_damaged_or_deeply_nested_file_is_unconfirmed(self):
        raw = encode(report())
        nested = b"[" * 2048 + b"0" + b"]" * 2048
        cases = {
            "abgeschnittenes Objekt": raw[:-5],
            "doppeltes Feld": raw.replace(b'"active":true', b'"active":false,"active":true'),
            "isoliertes Surrogat": raw.replace(b"Lokale", b"\\ud800"),
            "ungültiges UTF-8": raw.replace(b"Lokale", b"\xffLokale"),
            "Daten nach der Meldung": raw + b' {"extra":true}',
            "tief verschachteltes Feld": raw.replace(b'"Lokale Busmeldung"', nested),
        }
        for label, data in cases.items():
            with self.subTest(label=label):
                self.assert_unconfirmed(self.raw(data))

    def test_size_cap_rejects_even_valid_json_one_byte_over_limit(self):
        document = report()
        raw = encode(document).ljust(MAX_REPORT_BYTES, b" ")
        self.assert_confirmed(self.raw(raw), document, 0)
        self.assert_unconfirmed(self.raw(raw + b" "))


if __name__ == "__main__":
    unittest.main()
