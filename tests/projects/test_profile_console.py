"""Mischprofil-Konsole: nur Testdateien, Testterminals und künstlicher Bus."""

from contextlib import contextmanager, nullcontext, redirect_stdout, redirect_stderr
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import dp_shadow
from sentinel.profibus import live_wire
from sentinel.projects.profile_console import ProfileStation, _command, select_profile
from sentinel.native.rust_scan import LIBRARY, RustScan
from tests.profibus.test_dp_profile import encode
from tests.profibus.test_dp_shadow import Bus


CODE = "12"*8
JOB = "34"*16
NONCE = "56"*8


@contextmanager
def memory_bus(bus):
    with (patch.object(dp_shadow, "_pinned_port", return_value=nullcontext("synthetic")) as device,
          patch.object(dp_shadow._ShadowLink, "__enter__", lambda link: bus.bind(link)),
          patch.object(live_wire, "monotonic", lambda: bus.now),
          patch.object(dp_shadow, "monotonic_ns", lambda: round(bus.now * 1e9)),
          patch.object(dp_shadow.signal, "signal")):
        yield device


class ProfileConsoleTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "Plan mit Leerzeichen.json"
        root = patch.object(dp_shadow.shadow_lock, "_ROOT", self.path.parent)
        root.start()
        self.addCleanup(root.stop)
        self.raw = encode()
        self.path.write_bytes(self.raw)
        self.station = ProfileStation()

    def install(self):
        offer = self.station.prepare(self.path)
        return self.station.install(offer["confirmation"])

    def test_exact_bytes_distinct_from_plan_st_and_order(self):
        job = self.install()
        self.assertEqual(self.station.compare(self.path), (True, True))
        doc = json.loads(self.raw)
        self.path.write_text(json.dumps(doc, sort_keys=True, indent=2))
        self.assertEqual(self.station.compare(self.path), (False, True))
        for changed in (encode(master=9), encode(stations=list(reversed(doc["stations"]))),
                        encode(program=doc["program"] + " (* Entwurf *)")):
            self.path.write_bytes(changed)
            self.assertEqual(self.station.compare(self.path), (False, False))
        self.path.unlink()
        self.assertEqual(self.station.select(job.installation).source, self.raw)
        self.assertIsNone(ProfileStation().installed)

    def test_recheck_offer_consumption_and_reinstallation(self):
        old = self.install()
        for change in (b"{", self.raw+b" ", encode(master=7)):
            code = self.station.prepare(self.path)["confirmation"]
            self.path.write_bytes(change)
            with self.assertRaises(ValueError):
                self.station.install(code)
            self.path.write_bytes(self.raw)
            with self.assertRaises(ValueError):
                self.station.install(code)
            self.assertIs(self.station.installed, old)
        new = self.install()
        self.assertNotEqual(new.installation, old.installation)
        with self.assertRaises(ValueError):
            self.station.select(old.installation)
        self.assertIs(self.station.select(new.installation), new)

    def test_changed_preview_and_pending_replacement_cannot_start(self):
        old = self.install()
        code = self.station.prepare(self.path)["confirmation"]
        with patch("sentinel.projects.profile_console.check", return_value="andere Nullprobe"), self.assertRaises(ValueError):
            self.station.install(code)
        code = self.station.prepare(self.path)["confirmation"]
        with self.assertRaises(ValueError):
            self.station.select(old.installation)
        with self.assertRaises(ValueError):
            self.station.install(code)
        self.assertIs(self.station.installed, old)

    def test_fixed_map_and_symlink_are_not_profiles(self):
        path = Path(__file__).resolve().parents[2] / "examples/et200l-runner.map.json"
        link = self.path.with_name("link")
        link.symlink_to(self.path)
        for file in (path, link):
            with self.assertRaises((ValueError, OSError)):
                self.station.prepare(file)
        self.assertIsNone(self.station.installed)

    def offline(self, more, *, backend=None):
        output = StringIO()
        script = StringIO(f"pruefen {self.path}\nuebernehmen {CODE}\n" + more)
        with (patch("runner_service.secrets.token_hex", side_effect=[CODE, JOB]),
              patch.object(dp_shadow, "_pinned_port", side_effect=AssertionError),
              patch.object(dp_shadow, "_run", side_effect=AssertionError)):
            self.assertIsNone(select_profile(script, output, rust_backend=backend))
        return output.getvalue()

    def test_stop_copy_requires_installed_ram_and_explicit_stand(self):
        prefix = "SENTINEL-MISCHSTAND"
        self.assertNotIn(prefix, _command(self.station, "stand"))
        self.assertNotIn(prefix, self.offline("stop\nende\n"))
        old = self.install()
        source = sha256(self.raw).hexdigest()
        target = sha256(old.target).hexdigest()
        code = self.station.prepare(self.path)["confirmation"]
        self.path.write_bytes(encode(master=9))
        line = _command(self.station, "stand").splitlines()[-1]
        self.assertEqual(line, f"{prefix} 1 {old.installation} {source} {target}")
        with self.assertRaises(ValueError):
            self.station.install(code)
        self.path.write_bytes(self.raw)
        new = self.install()
        self.path.unlink()
        self.assertNotEqual(old.installation, new.installation)
        self.assertEqual(_command(self.station, "stand").splitlines()[-1],
                         f"{prefix} 1 {new.installation} {source} {target}")

    def test_offline_probe_status_no_start_and_control_characters(self):
        self.path.write_bytes(encode(program="S2.Q0 := NOT S3.I0; (* \x1b[2J \u202e *)"))
        result = self.offline(f"stand\nprobe {JOB} S1:0000 S2:0000 S3:01000000\nnulllauf {JOB}\nstop\nende\n")
        self.assertNotIn("\x1b", result)
        self.assertNotIn("\u202e", result)
        self.assertIn("WARNUNG", result)
        self.assertIn("Manuelle Beispieldaten", result)
        self.assertIn("Eingang=00 00 · berechnet=0", result)
        self.assertIn("Abgelehnt", result)
        self.assertIn("STOP · RAM-Stand " + JOB, result)

    @unittest.skipUnless(LIBRARY.is_file(), "Optionalen Rust-Kern zuerst lokal bauen.")
    def test_native_bound_probe_i31(self):
        program = " ".join(f"S{1 + i//16}.Q{i%16} := S3.I{i};" for i in range(32))
        self.path.write_bytes(encode(program=program))
        output = self.offline(f"probe {JOB} S1:0000 S2:0000 S3:01000080\n", backend=RustScan())
        self.assertIn("Scankern: Rust", output)
        self.assertIn("Eingangsdekodierung: Rust", output)
        self.assertIn("Eingang=00 00 · berechnet=32768", output)

    def test_bad_probe_cannot_use_implicit_zero_or_stale_id(self):
        result = self.offline(f"probe {JOB}\nprobe {JOB} S1:0000\nprobe alt S1:0000 S2:0000 S3:01000000\n")
        self.assertEqual(result.count("Abgelehnt:"), 3)
        self.assertNotIn("Manuelle Beispieldaten", result)

    def test_stops_on_long_or_incomplete_line_and_failed_ack_output(self):
        for line in ("x"*4096+"\n", "stand"):
            with self.assertRaises(ValueError):
                select_profile(StringIO(line), StringIO())

        class Broken(StringIO):
            def write(self, text):
                if "RAM-Stand " + JOB in text:
                    raise BrokenPipeError()
                return super().write(text)

        script = StringIO(f"pruefen {self.path}\nuebernehmen {CODE}\nnulllauf {JOB}\n")
        with patch("runner_service.secrets.token_hex", side_effect=[CODE, JOB]), self.assertRaises(BrokenPipeError):
            select_profile(script, Broken(), allow_shadow=True)
        self.assertEqual(script.read(), f"nulllauf {JOB}\n")

    def invoke(self, *, selection=JOB, confirmation=JOB, tty=True, active=True):
        bus = Bus()
        output, error = StringIO(), StringIO()
        script = StringIO(f"pruefen {self.path}\nuebernehmen {CODE}\nnulllauf {selection}\nende\n")
        script.isatty = output.isatty = lambda: tty
        digest = sha256(self.raw).hexdigest()

        def respond(prompt):
            self.assertIn(f"{digest[:12]} {JOB} {NONCE}", prompt)
            self.path.write_bytes(encode(master=9))  # nach der Übernahme: darf den Lauf nicht verändern
            return f"NULLRUN M0 S1 S2 S3 2 {digest[:12]} {confirmation} {NONCE}"

        with (redirect_stdout(output), redirect_stderr(error), patch.object(dp_shadow.sys, "stdin", script),
              patch("builtins.input", side_effect=respond) as ask,
              memory_bus(bus) as device,
              patch.object(dp_shadow.secrets, "token_hex", side_effect=[CODE, JOB, NONCE])):
            args = ["--console"] + (["--port", "/synthetic", "--rounds", "2"] if active else [])
            try:
                status = dp_shadow.main(args)
            except SystemExit as exc:
                status = exc.code
        return status, ask.call_count, device.call_count, bus, output.getvalue(), error.getvalue()

    def test_terminal_binding_and_original_ram_source_at_wire_boundary(self):
        status, prompts, opens, bus, result, error = self.invoke()
        self.assertEqual((status, prompts, opens), (0, 1, 1), error)
        self.assertTrue(bus.closed)
        self.assertEqual(bus.dx, 18)
        for req in bus.requests:
            self.assertEqual(req.master, 0)
            if req.kind == "dx":
                self.assertEqual(req.du, bytes(2) if req.da != 3 else b"")
        self.assertIn(f"Geprüfter RAM-Stand: {JOB} · Datei SHA-256: {sha256(self.raw).hexdigest()}", result)
        self.assertRegex(result, rf"Prüfprotokoll · Lauf [0-9a-f]{{16}} · RAM-Stand {JOB} · Datei SHA-256: "
                                 + sha256(self.raw).hexdigest())
        run = result.split("Prüfprotokoll · Lauf ")[1].split()[0]
        canonical = json.dumps(json.loads(self.raw), sort_keys=True, separators=(",", ":")).encode()
        self.assertEqual(result.splitlines()[-1], f"SENTINEL-MISCHLAUF 1 {run} {JOB} 2 "
                         f"{sha256(self.raw).hexdigest()} {sha256(canonical).hexdigest()}")
        self.assertIn("berechnet=32768", result)

    def test_mismatching_ram_target_rejected_before_start_dialog(self):
        select = ProfileStation.select
        for change in (dict(master=9), dict(program="S2.Q0 := FALSE;"),
                       dict(stations=list(reversed(json.loads(self.raw)["stations"])))):
            foreign = json.dumps(json.loads(encode(**change)), sort_keys=True, separators=(",", ":")).encode()

            def inconsistent(station, installation):
                return select(station, installation)._replace(target=foreign)

            with self.subTest(change=change), patch.object(ProfileStation, "select", inconsistent):
                self.path.write_bytes(self.raw)
                status, prompts, opens, bus, result, error = self.invoke()
                self.assertEqual((status, prompts, opens), (1, 0, 0))
                self.assertFalse(bus.requests)
                self.assertNotIn("SENTINEL-MISCHLAUF", result)
                self.assertIn("RAM-Ziel", error)

    def test_missing_opt_in_stale_id_or_wrong_dialog_never_opens_port(self):
        for kwargs, expected in ((dict(active=False), (0, 0, 0)), (dict(tty=False), (2, 0, 0)),
                                 (dict(selection="alt"), (0, 0, 0)), (dict(confirmation="alt"), (1, 1, 0))):
            status, prompts, opens, bus, result, _ = self.invoke(**kwargs)
            self.assertEqual((status, prompts, opens), expected)
            self.assertFalse(bus.requests)
            self.assertNotIn("Geprüfter RAM-Stand:", result)

    def test_signal_during_serial_import_does_not_open_port(self):
        handlers = {}
        opened = Mock()

        class FakeSerial:
            @property
            def Serial(self):
                handlers[dp_shadow.signal.SIGTERM](15, None)
                return opened

        modules = {"serial": FakeSerial(), "pyprofibus": SimpleNamespace(dp=None, fdl=None)}
        with (patch.dict(sys.modules, modules),
              patch.object(dp_shadow, "_pinned_port", return_value=nullcontext("synthetic")),
              patch.object(dp_shadow.signal, "signal", side_effect=lambda sig, fn: handlers.__setitem__(sig, fn)),
              self.assertRaises(dp_shadow._Stop)):
            dp_shadow._run(self.path, dp_shadow.ProfileScan(self.raw), 1)
        opened.assert_not_called()

    def test_mismatching_native_zero_image_rejected_before_start_prompt(self):
        class Wrong:
            def compile(self, instructions, addresses):
                return lambda words: dict.fromkeys(addresses, 65535)

        self._reject_before_start(Wrong(), "Nullbild")

    @unittest.skipUnless(LIBRARY.is_file(), "Optionalen Rust-Kern zuerst lokal bauen.")
    def test_native_high_bit_mismatch_rejected_before_start_prompt(self):
        backend = RustScan(force=True)
        execute = backend._execute_dp

        def corrupt(*args):
            status = execute(*args)
            if any(args[4]):
                args[-2][0] ^= 1
            return status

        with patch.object(backend, "_execute_dp", side_effect=corrupt) as calls:
            self._reject_before_start(backend, "DP-Eingangsbild")
            self.assertEqual(calls.call_count, 2)

    def _reject_before_start(self, backend, message):
        with (redirect_stderr(StringIO()) as errors, redirect_stdout(StringIO()) as output,
              patch.object(dp_shadow.sys, "stdin", SimpleNamespace(isatty=lambda: True)),
              patch("sentinel.native.rust_scan.RustScan", return_value=backend),
              patch("builtins.input", side_effect=AssertionError),
              patch.object(dp_shadow, "_pinned_port", side_effect=AssertionError)):
            output.isatty = lambda: True
            code = dp_shadow.main([str(self.path), "--rust-scan", "--port", "/synthetic", "--rounds", "1"])
        self.assertEqual(code, 1)
        self.assertIn(message, errors.getvalue())

    def test_real_input_reader_handoff_success_eof_and_interrupt_without_device(self):
        digest = sha256(self.raw).hexdigest()
        key = f"NULLRUN M0 S1 S2 S3 2 {digest[:12]} {JOB} {NONCE}"
        prefix = f"pruefen {self.path}\nuebernehmen {CODE}\nnulllauf {JOB}\n"
        for answer, expected in ((key + "\n", 0), ("", 1), ("\x03\n", 1)):
            class Reader(StringIO):
                def readline(self, *args):
                    line = super().readline(*args)
                    if line == "\x03\n":
                        raise KeyboardInterrupt
                    return line

            script, output = Reader(prefix + answer), StringIO()
            script.isatty = output.isatty = lambda: True
            bus = Bus()
            with (redirect_stdout(output), redirect_stderr(StringIO()),
                  patch.object(sys, "stdin", script),
                  patch.object(dp_shadow.secrets, "token_hex", side_effect=[CODE, JOB, NONCE]),
                  memory_bus(bus) as device):
                code = dp_shadow.main(["--console", "--port", "/synthetic", "--rounds", "2"])
            self.assertIn(key, output.getvalue())
            self.assertEqual(code, expected)
            self.assertEqual(device.call_count, int(expected == 0))
            self.assertEqual((bus.dx, bus.closed), (18, True) if expected == 0 else (0, False))
            self.assertEqual("SENTINEL-MISCHLAUF" in output.getvalue(), expected == 0)
