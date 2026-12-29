"""Vordergrunddienst: nur lokale Speicherterminals, künstlicher Codec und Bus."""

from contextlib import nullcontext, redirect_stderr, redirect_stdout
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
import select
import signal
from tempfile import TemporaryDirectory
import termios
import threading
import unittest
from unittest.mock import Mock, patch

import dp_shadow as cli
from sentinel.profibus import live_wire
from sentinel.profibus import shadow_service as service
from tests.profibus.test_dp_profile import encode
from tests.profibus.test_dp_shadow import Bus
from tests.projects.test_profile_package import export_words


CODE, STAND, NONCE = "11"*8, "22"*16, "33"*8
ARGS = ["--service", "--console", "--port", "/synthetic", "--rounds", "2"]


class ServiceInput(unittest.TestCase):
    """Echte Pipe und poll; nur die Terminaleigenschaften und der Bus sind nachgebildet."""

    def dialog(self, *, trailing=b"", split=False, burst=False, fault=None, encoding="utf-8"):
        bus = Bus()
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        path = root / "Prüfung mit Leerzeichen.json"
        path.write_bytes(encode())
        key = f"NULLRUN M0 S1 S2 S3 2 {sha256(encode()).hexdigest()[:12]} {STAND} DIENST {NONCE}"
        commands = [f"pruefen {path}", f"uebernehmen {CODE}", f"nulllauf {STAND}", key]
        lines = [(command + "\n").encode(encoding) for command in commands]
        lines[-1] += trailing
        raw_read = os.read
        r, w = os.pipe2(os.O_NONBLOCK)
        self.addCleanup(os.close, w)
        reader = os.fdopen(r, "r", encoding=encoding)
        self.addCleanup(reader.close)
        reader.isatty = lambda: True
        attrs = [0, 0, 0, termios.ICANON]
        if burst:
            os.write(w, b"".join(lines))
        prompts = []

        class Output(StringIO):
            def fileno(self):
                return w

            def isatty(self):
                return True

            def write(self, text):
                if not burst:
                    for index, marker in enumerate(("nulllauf ID →", "Nach Abgleich:", "STOP · RAM-Stand",
                                                    "Zum einmaligen Start exakt eingeben:")):
                        if marker in text:
                            prompts.append(index)
                            if index == 3:
                                if fault == "short":
                                    return len(text) - 1
                                if fault == "mode":
                                    attrs[3] |= service._EXTPROC
                                if fault == "wrong":
                                    os.write(w, b"nein\n")
                                    break
                            os.write(w, lines[index])
                            break
                return super().write(text)

            def flush(self):
                if fault == "flush" and 3 in prompts:
                    raise OSError
                super().flush()

        def read(fd, count):
            # ICANON liefert bei der Bestätigung nur die erste Zeile.
            # Bei der normalen Pipe kämen beide mit demselben read zurück.
            if fd == r and split and count == 256:
                count = len(key) + 1
            return raw_read(fd, count)

        output, error = Output(), StringIO()
        with (redirect_stdout(output), redirect_stderr(error),
              patch.object(cli.shadow_lock, "_ROOT", root),
              patch.object(service.sys, "stdin", reader),
              patch.object(service.termios, "tcgetattr", return_value=attrs),
              patch.object(service.os, "read", read),
              patch("builtins.input", side_effect=AssertionError),
              patch.object(reader, "readline", side_effect=AssertionError),
              patch.object(cli.secrets, "token_hex", side_effect=[CODE, STAND, NONCE]),
              patch.object(cli, "_pinned_port", return_value=nullcontext("synthetic")) as opened,
              patch.object(cli._ShadowLink, "__enter__", lambda link: bus.bind(link)),
              patch.object(live_wire, "monotonic", lambda: bus.now),
              patch.object(cli, "monotonic_ns", lambda: round(bus.now * 1e9)),
              patch.object(service, "monotonic_ns", lambda: round(bus.now * 1e9))):
            code = cli.main(ARGS)
        self.assertEqual(prompts, [] if burst else [0, 1, 2, 3])
        self.assertFalse((root / cli.shadow_lock._NAME).exists())
        self.assertNotIn(key, error.getvalue())
        if fault or trailing or burst:
            self.assertEqual((code, opened.call_count, bus.dx), (1, 0, 0), error.getvalue())
            self.assertNotIn("SENTINEL-MISCHLAUF", output.getvalue())
            self.assertNotIn(" IW=", output.getvalue())
        else:
            self.assertEqual((code, opened.call_count, bus.dx, bus.closed), (0, 1, 18, True), error.getvalue())
            self.assertIn("SENTINEL-MISCHLAUF", output.getvalue())
            self.assertTrue(all(not any(req.du) for req in bus.requests if req.kind == "dx"))
        return error.getvalue()

    def test_pipe_read_ahead_and_pending_command_never_open(self):
        self.assertIn("mehrdeutig", self.dialog(burst=True, trailing=b"stop\n"))
        for data in (b"stop\n", b"stand\n", b"ende\n", b"stop", b"\n"):
            with self.subTest(data=data):
                self.assertIn("mehrdeutig", self.dialog(trailing=data))
                self.assertIn("ausstehende Terminaleingabe", self.dialog(trailing=data, split=True))

    def test_single_lines_with_configured_path_encoding_and_memory_bus(self):
        for encoding in ("utf-8", "latin-1"):
            with self.subTest(encoding=encoding):
                self.assertEqual(self.dialog(encoding=encoding), "")

    def test_invalid_confirmation_mode_and_prompt_failure(self):
        for fault in ("wrong", "mode", "short", "flush"):
            with self.subTest(fault=fault):
                self.assertTrue(self.dialog(fault=fault))

    def test_command_limits_and_invalid_terminal_during_poll(self):
        with (patch.object(service.sys, "stdin") as reader, patch.object(service.sys, "stdout"),
              patch.object(service.termios, "tcgetattr") as modes,
              patch.object(service.select, "poll") as poll, patch.object(service.os, "read") as read):
            reader.fileno.return_value = 22
            reader.encoding = "utf-8"
            canonical = [0, 0, 0, termios.ICANON]
            external = [0, 0, 0, termios.ICANON | service._EXTPROC]
            modes.return_value = external
            with self.assertRaises(live_wire.WireError):
                service.Terminal()
            modes.return_value = canonical
            terminal = service.Terminal()
            for data in (b"x" * 4095 + b"\n", b"\xff\n", b"stand", b"stand\nstop\n"):
                read.return_value = data
                with self.assertRaises(live_wire.WireError):
                    terminal.readline(4097)
            read.return_value = b"x" * 4094 + b"\n"
            self.assertEqual(len(terminal.readline(4097)), 4095)
            read.return_value = b""
            self.assertEqual(terminal.readline(4097), "")
            poll.return_value.poll.return_value = []
            modes.side_effect = [canonical, external, termios.error("intern")]
            for _ in range(2):
                with self.assertRaises(live_wire.WireError) as fault:
                    terminal.read(0)
                self.assertNotIn("intern", str(fault.exception))

    def test_no_service_fallback_without_the_dialog_terminal(self):
        with patch.object(cli.shadow_lock, "restart_lock", side_effect=AssertionError):
            for flag, terminal in ((True, None), (False, Mock())):
                with self.assertRaisesRegex(live_wire.WireError, "Dienstmodus"):
                    cli._run("/synthetic", cli.ProfileScan(encode()), 1, service=flag, terminal=terminal)


class ServiceTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "profil.json"
        root = patch.object(cli.shadow_lock, "_ROOT", self.path.parent)
        root.start()
        self.addCleanup(root.stop)
        self.path.write_bytes(encode())
        self.bus = Bus()
        self.arrived = threading.Event()
        self.release = threading.Event()
        self.handlers = {}
        self.terminal = Mock()
        self.terminal.read.return_value = None
        self.terminal.show.side_effect = lambda text: self.release.set()
        self.marker = 9
        self.owner = set()
        self.bus.before_write = self.before_write
        self.bus.before_reply = lambda req: self.owner.add(threading.current_thread())

    def before_write(self, req):
        if req.kind == "dx" and self.bus.dx == self.marker and not self.arrived.is_set():
            self.arrived.set()
            if not self.release.wait(3):
                raise AssertionError("Kein Bedienbefehl am Testhaltepunkt.")

    def invoke(self, *, args=ARGS, answer=None, command=b"stand\n", package=False,
               package_command=None, late_report=False, copy_stand=False, revision=None, engineering=None,
               after_confirm=None, companion_key=None):
        output, error = StringIO(), StringIO()
        if revision is not None:
            prepare = f"{package_command or 'v2-revision-pruefen'} {revision}"
        elif package:
            prepare = f"{package_command or 'paket-pruefen'} {self.path.parent}"
        else:
            prepare = f"pruefen {self.path}"
        check = "stand\n" if copy_stand else ""
        script = StringIO(f"{prepare}\nuebernehmen {CODE}\n{check}nulllauf {STAND}\n")
        script.isatty = output.isatty = lambda: True
        rounds = args[-1]
        digest = sha256(self.path.read_bytes() if package else encode()).hexdigest()
        channel = f" STAND-FD-{args[args.index('--stand-fd') + 1]}" if "--stand-fd" in args else ""
        if engineering is not None:
            port, reference = engineering
            channel = f" ENGINEERING-{port}-{reference[:12]}"
        if "--stand-revision" in args:
            channel += " STAND-REV"
        if "--rust-diag-plan" in args:
            channel += " RUST-DIAG"
        if "--rust-setup-plan" in args:
            channel += " RUST-SETUP"
        if "--rust-dx-plan" in args:
            channel += " RUST-DX"
        if "--rust-dx-input" in args:
            channel += " RUST-DX-IN"
        if "--revisionsbeleg" in args and revision is not None:
            channel += f" REV-{revision.stem}-{sha256(revision.read_bytes()).hexdigest()[:12]}"
        if companion_key is not None:
            channel += f" {companion_key}"
        key = f"NULLRUN M0 S1 S2 S3 {rounds} {digest[:12]} {STAND} DIENST{channel} {NONCE}"
        release = self.release

        class Worker(threading.Thread):
            def join(self, *args, **kwargs):
                # Die Steuerinstanz hat den Abbruch schon entschieden. Erst
                # jetzt darf der Arbeiter an der Schreibgrenze fortfahren.
                release.set()
                super().join(*args, **kwargs)

        def read(timeout):
            if timeout == 0:
                return None
            if release.is_set():
                return None
            if not self.arrived.wait(3):
                raise AssertionError("Busarbeiter erreicht Haltepunkt nicht.")
            return command() if callable(command) else command

        if self.terminal.read.side_effect is None:
            self.terminal.read.side_effect = read

        def handler(sig, fn):
            old = self.handlers.get(sig)
            self.handlers[sig] = fn
            return old

        def confirm(request):
            self.assertEqual(request, key)
            if revision is not None:
                revision.unlink()
            self.path.write_bytes(encode(master=9))
            if after_confirm is not None:
                after_confirm()
            return answer is None or answer == key

        self.terminal.readline.side_effect = script.readline

        with (redirect_stdout(output), redirect_stderr(error), patch.object(cli.sys, "stdin", script),
              patch("builtins.input", side_effect=AssertionError),
              patch.object(self.terminal, "confirm", side_effect=confirm) as ask,
              patch.object(service, "Terminal", return_value=self.terminal),
              patch.object(service, "Thread", Worker),
              patch.object(cli, "_pinned_port", return_value=nullcontext("synthetic")) as opened,
              patch.object(cli._ShadowLink, "__enter__", lambda link: self.bus.bind(link)),
              patch.object(live_wire, "monotonic", lambda: self.bus.now),
              patch.object(cli, "monotonic_ns", lambda: round(self.bus.now * 1e9)),
              patch.object(service, "monotonic_ns", lambda: round(self.bus.now * 1e9)),
              patch.object(cli.signal, "signal", side_effect=handler),
              patch.object(cli.secrets, "token_hex", side_effect=[CODE, STAND, NONCE])):
            try:
                code = cli.main(args)
            except SystemExit as exc:
                code = exc.code
        self.assertNotIn(key, output.getvalue() + error.getvalue())
        self.assertTrue(all(old is None for old in self.handlers.values()))
        if opened.called:
            self.assertEqual(opened.call_count, 1)
            self.assertTrue(self.bus.closed)
            self.assertEqual(len(self.owner), 1)
            worker, = self.owner
            self.assertIsNot(worker, threading.current_thread())
            self.assertFalse(worker.is_alive())
            for req in self.bus.requests:
                self.assertEqual(req.master, 0)
                if req.kind == "dx":
                    self.assertEqual(req.du, b"" if req.da == 3 else bytes(2))
        if code:
            self.assertNotIn("SENTINEL-MISCHLAUF", output.getvalue())
            if not late_report:
                self.assertNotIn(" IW=", output.getvalue())
        return code, output.getvalue(), error.getvalue(), ask.call_count, opened.call_count

    def test_stop_during_report_keeps_lock_after_bus_closed(self):
        original = cli.write_line
        pending = []
        marker = self.path.parent / cli.shadow_lock._NAME

        def late(stream, text):
            original(stream, text)
            if " IW=" in text:
                self.assertTrue(self.bus.closed)
                self.assertTrue(marker.exists())
                pending.append(b"stop\n")
                self.terminal.read.side_effect = lambda timeout: pending.pop()

        with patch.object(cli, "write_line", late):
            code, out, err, asks, opens = self.invoke(late_report=True)
        self.assertEqual((code, asks, opens, self.bus.dx, pending), (1, 1, 1, 18, []))
        self.assertIn(" IW=", out)
        self.assertIn("Ausstehende Terminaleingabe", err)
        self.assertTrue(marker.is_file())

    def test_package_needs_separate_confirmation_and_uses_only_bound_profile(self):
        self.path = export_words(self.path.parent)
        digest = sha256(self.path.read_bytes()).hexdigest()
        code, result, err, asks, opens = self.invoke(package=True)
        self.assertEqual((code, asks, opens, self.bus.dx), (0, 1, 1, 18), err)
        self.assertNotEqual(sha256(self.path.read_bytes()).hexdigest(), digest)
        self.assertIn("V2-Paket", result)
        self.assertIn("berechnet=32768", result)
        self.assertIn(f"RAM-Stand {STAND}", self.terminal.show.call_args.args[0])
        self.assertEqual(result.splitlines()[-1].split()[3:], [STAND, "2", digest, digest])

    def test_package_installation_code_does_not_authorize_start(self):
        self.path = export_words(self.path.parent)
        code, _, err, asks, opens = self.invoke(package=True, answer=CODE)
        self.assertEqual((code, asks, opens, self.bus.dx), (1, 1, 0, 0), err)
        self.assertFalse(self.bus.requests)
        self.assertIn("Keine Bestätigung", err)

    def test_package_stop_retains_lock_and_withholds_result(self):
        self.path = export_words(self.path.parent)
        code, _, err, asks, opens = self.invoke(package=True, command=b"stop\n")
        self.assertEqual((code, asks, opens, self.bus.dx), (1, 1, 1, 15), err)
        self.assertTrue((self.path.parent / cli.shadow_lock._NAME).is_file())
        self.assertIn("Beide Abschlussrunden beantwortet", err)

    def test_running_status_binds_actual_job_and_is_not_a_bus_read(self):
        code, result, err, asks, opens = self.invoke()
        self.assertEqual((code, asks, opens), (0, 1, 1), err)
        self.assertEqual(self.bus.dx, 18)
        self.terminal.show.assert_called_once()
        text = self.terminal.show.call_args.args[0]
        run = result.split("Prüfprotokoll · Lauf ")[1].split()[0]
        self.assertIn(f"Lauf {run} · RAM-Stand {STAND}", text)
        self.assertIn("Nullprüfbetrieb · 1/2 Scans", text)
        self.assertIn("noch kein Startabstand", text)
        digest = sha256(encode()).hexdigest()
        target = json.dumps(json.loads(encode()), sort_keys=True, separators=(",", ":")).encode()
        plan = sha256(target).hexdigest()
        self.assertIn(f"Datei SHA-256: {digest}", text)
        self.assertIn(f"Plan und ST SHA-256: {plan}", text)
        self.assertNotIn(sha256(self.path.read_bytes()).hexdigest(), text)
        self.assertNotIn("berechnet=", text)
        self.assertNotIn(" IW=", text)
        self.assertIn("keine AUS-Bestätigung", text)
        self.assertEqual(result.splitlines()[-1], f"SENTINEL-MISCHLAUF 1 {run} {STAND} 2 {digest} {plan}")

    def test_example_moment_matches_the_selected_scans_plan_and_actual_status_format(self):
        from runner_service import canonical_json
        examples = (Path(__file__).resolve().parents[2] / "examples")
        raw = (examples / "mischprofil.shadow.json").read_bytes()
        scan = cli.ProfileScan(raw)
        document = scan.document()
        self.assertEqual(document, json.loads(raw))
        document["stations"].clear()
        target = canonical_json(scan.document())
        self.assertEqual(target, canonical_json(json.loads(raw)))
        with patch("sentinel.profibus.shadow_events.urandom", return_value=(2).to_bytes(8, "big")):
            events = cli.ShadowEvents(sha256(raw).hexdigest(), "a"*32, target_digest=sha256(target).hexdigest())
        progress = service.Progress()
        progress.scan(3, 90_000_000, (40_000_000, 45_000_000, 50_000_000))
        line = progress.describe(events.service_identity, 5, now=102_000_000)
        self.assertEqual(line + "\n", (examples / "mischprofil.dienststand.txt").read_text(encoding="utf-8"))

    def test_running_intervals_up_to_last_completed_scan_and_no_extra_frames(self):
        self.marker = 12
        code, result, err, _, _ = self.invoke(args=[*ARGS[:-1], "3"])
        self.assertEqual((code, self.bus.dx), (0, 21), err)
        text = self.terminal.show.call_args.args[0]
        self.assertIn("2/3 Scans", text)
        self.assertIn("Startabstände bisher Min/Mittel/Max [ms]: 45.000000 / 45.000000 / 45.000000", text)
        self.assertIn("3 vollständige Scans", result)
        self.assertNotIn("SENTINEL-MISCHLAUF", text)
        self.assertLess(len(text.encode("utf-8")), 512)

    def test_expired_scan_and_shutdown_never_show_active_timing(self):
        progress = service.Progress()
        progress.scan(4, 100, (40_000_000, 50_000_000, 60_000_000))
        with patch.object(service, "monotonic_ns", return_value=300_000_099):
            text = progress.describe("Test", 10)
            self.assertIn("299.999999 ms", text)
            self.assertIn("40.000000 / 50.000000 / 60.000000", text)
        for now in (99, 300_000_100):
            with patch.object(service, "monotonic_ns", return_value=now):
                text = progress.describe("Test", 10)
                self.assertIn("kein frischer Scan", text)
                self.assertNotIn("Min/Mittel", text)
        progress.phase("Abschluss")
        self.assertNotIn("Min/Mittel", progress.describe("Test", 10))

    def test_scan_expires_during_formatting_while_worker_waits_at_write_boundary(self):
        self.marker = 12
        describe = service.Progress.describe

        def delayed(progress, *args):
            message = describe(progress, *args)
            self.bus.now += .301
            return message

        with patch.object(service.Progress, "describe", delayed):
            code, _, err, _, _ = self.invoke(args=[*ARGS[:-1], "3"])
        self.assertEqual((code, self.bus.dx), (1, 18))
        self.assertIn("Zeitgrenze", err)
        self.terminal.show.assert_called_once()
        warning = self.terminal.show.call_args.args[0]
        self.assertIn("Dienstaufsicht: Zeitgrenze", warning)
        self.assertNotIn("Min/Mittel/Max", warning)

    def test_status_age_boundary_and_clock_reversal_before_publication(self):
        for last, valid in ((300_000_099, True), (300_000_100, False), (199, False)):
            with self.subTest(last=last):
                ready, release = threading.Event(), threading.Event()
                terminal = Mock()

                def exchange(cancel, progress):
                    progress.scan(2, 100, (1, 1, 1))
                    ready.set()
                    self.assertTrue(release.wait(2))
                    return "complete"

                def read(timeout):
                    if timeout and not release.is_set():
                        self.assertTrue(ready.wait(2))
                        return b"stand\n"
                    return None

                terminal.read.side_effect = read
                terminal.show.side_effect = lambda text: release.set()
                with patch.object(service, "monotonic_ns", side_effect=[200, last]):
                    self.assertEqual(service.supervise(exchange, lambda: False, terminal, "Test", 3), "complete")
                terminal.show.assert_called_once()
                text = terminal.show.call_args.args[0]
                self.assertEqual("Min/Mittel/Max" in text, valid)
                self.assertEqual("Momentaufnahme überholt" in text, not valid)

    def test_sigterm_while_formatting_discards_status_but_completes_shutdown(self):
        describe = service.Progress.describe

        def terminate(progress, *args):
            message = describe(progress, *args)
            self.handlers[signal.SIGTERM](signal.SIGTERM, None)
            return message

        with patch.object(service.Progress, "describe", terminate):
            code, _, err, _, _ = self.invoke()
        self.assertEqual((code, self.bus.dx), (1, 15))
        self.terminal.show.assert_not_called()
        self.assertIn("Beide Abschlussrunden beantwortet", err)

    def test_phase_change_during_status_hides_old_snapshot(self):
        describe = service.Progress.describe

        def supersede(progress, *args):
            message = describe(progress, *args)
            progress.phase("Abschluss")
            return message

        with patch.object(service.Progress, "describe", supersede):
            code, _, err, _, _ = self.invoke()
        self.assertEqual(code, 0, err)
        self.terminal.show.assert_called_once_with("Momentaufnahme überholt · stand erneut anfordern.")

    def test_unbound_service_status_and_inconsistent_receipt_rejected(self):
        events = cli.ShadowEvents("a"*64, STAND)
        with self.assertRaises(ValueError):
            _ = events.service_identity
        with self.assertRaises(ValueError):
            events.comparison_line(1)
        events = cli.ShadowEvents("a"*64, STAND, target_digest="b"*64)
        with self.assertRaises(ValueError):
            events.comparison_line(1, "c"*64)

    def test_idle_console_is_not_needed_for_cycles_or_close(self):
        closed = threading.Event()
        original = self.bus.close

        def finish():
            original()
            closed.set()

        def idle(timeout):
            if timeout:
                self.release.set()
                self.assertTrue(closed.wait(3))
            return None

        self.marker = 0
        self.bus.close = finish
        self.terminal.read.side_effect = idle
        code, result, err, _, _ = self.invoke()
        self.assertEqual((code, self.bus.dx), (0, 18), err)
        self.assertIn("2 vollständige Scans", result)
        self.terminal.show.assert_not_called()

    def test_exceeded_budget_in_worker_prevents_second_scan_and_receipt(self):
        def late():
            self.bus.now += .301
            return b"stand\n"

        code, _, err, _, _ = self.invoke(command=late)
        self.assertEqual((code, self.bus.dx), (1, 15))
        self.assertIn("Zeitgrenze", err)
        warning = self.terminal.show.call_args.args[0]
        self.assertIn("Dienstaufsicht: Zeitgrenze", warning)
        self.assertIn("STOP angefordert", warning)
        self.assertNotIn("letzter Scanstart", warning)

    def test_stop_after_serialization_no_second_scan_and_shutdown_only(self):
        code, _, err, _, opens = self.invoke(command=b"stop\n")
        self.assertEqual((code, opens, self.bus.dx), (1, 1, 15), err)
        self.assertTrue((self.path.parent / cli.shadow_lock._NAME).is_file())
        self.assertIn("Rechenrunde 2 · Abbruch angefordert", err)
        self.assertIn("Beide Abschlussrunden beantwortet", err)
        self.terminal.show.assert_not_called()

    def test_terminal_loss_unknown_command_and_eof_abort(self):
        for command in (b"", b"nulllauf " + STAND.encode() + b"\n", b"stand", b"ende\n", b"X"*32):
            with self.subTest(command=command):
                terminal = Mock()
                arrived, release = threading.Event(), threading.Event()

                def exchange(cancel, progress):
                    arrived.set()
                    self.assertTrue(release.wait(3))
                    self.assertTrue(cancel())
                    raise live_wire._Stop()

                class Worker(threading.Thread):
                    def join(self, *args, **kwargs):
                        release.set()
                        super().join(*args, **kwargs)

                def read(timeout):
                    if not timeout:
                        return None
                    self.assertTrue(arrived.wait(3))
                    return command

                terminal.read.side_effect = read
                with (patch.object(service, "Thread", Worker),
                      self.assertRaises((live_wire._Stop, live_wire.WireError))):
                    service.supervise(exchange, lambda: False, terminal, "test", 2)
                terminal.show.assert_not_called()

    def test_terminal_output_failure_still_stops_and_closes(self):
        self.terminal.show.side_effect = BrokenPipeError()
        code, _, err, _, _ = self.invoke()
        self.assertEqual((code, self.bus.dx), (1, 15))
        self.assertIn("Lokaler E/A-Fehler", err)
        self.assertIn("Beide Abschlussrunden beantwortet", err)

    def test_lost_input_and_failed_shutdown_do_not_look_successful(self):
        self.bus.before_reply = lambda req: (self.owner.add(threading.current_thread()),
                                             setattr(self.bus, "lost", self.bus.dx >= 9))
        code, _, err, _, _ = self.invoke()
        self.assertEqual(code, 1)
        self.assertIn("Rechenrunde 2", err)
        self.assertIn("Abschlussfehler", err)

    def test_stop_during_end_does_not_cancel_zero_rounds_or_print_receipt(self):
        self.marker = 12
        code, _, err, _, _ = self.invoke(command=b"stop\n")
        self.assertEqual((code, self.bus.dx), (1, 18))
        self.assertIn("Beide Abschlussrunden beantwortet", err)

    def test_hangup_signal_preempts_write(self):
        def hangup():
            self.handlers[signal.SIGHUP](signal.SIGHUP, None)
            return None

        code, _, err, _, _ = self.invoke(command=hangup)
        self.assertEqual((code, self.bus.dx), (1, 15))
        self.assertIn("Abbruch angefordert", err)

    def test_no_port_for_prequeued_input(self):
        self.terminal.read.side_effect = [b"stand\n"]
        code, _, err, asks, opens = self.invoke()
        self.assertEqual((code, asks, opens), (1, 1, 0))
        self.assertIn("ausstehende Terminaleingabe", err)

    def test_terminal_failure_or_input_during_thread_start_prevents_open(self):
        for pending in (b"stop\n", b"stand\n", b"", BrokenPipeError(), SystemExit(0)):
            with self.subTest(pending=pending):
                self.path.write_bytes(encode())
                self.terminal.read.side_effect = [None, pending]
                code, _, err, asks, opens = self.invoke()
                self.assertEqual((code, asks, opens, self.bus.dx), (1, 1, 0, 0), err)
                self.assertFalse((self.path.parent / cli.shadow_lock._NAME).exists())
                self.assertIn("Versuch fehlgeschlagen", err)
                self.terminal.show.assert_not_called()

    def test_failed_thread_start_does_not_release_adapter_or_leave_worker(self):
        for started in (False, True):
            with self.subTest(started=started):
                workers = []

                class Worker(threading.Thread):
                    def start(self):
                        workers.append(self)
                        if started:
                            super().start()
                        raise RuntimeError("Startfehler")

                exchange, terminal = Mock(), Mock()
                terminal.read.return_value = None
                with (patch.object(service, "Thread", Worker), self.assertRaisesRegex(RuntimeError, "Startfehler")):
                    service.supervise(exchange, lambda: False, terminal, "Test", 2)
                exchange.assert_not_called()
                self.assertFalse(workers[0].is_alive())

    def test_stop_behind_stand_at_close_suppresses_success(self):
        closed = threading.Event()

        def finish():
            self.bus.closed = True
            closed.set()

        def read(timeout):
            if not timeout:
                return b"stop\n" if closed.is_set() else None
            self.release.set()
            self.assertTrue(closed.wait(3))
            worker, = self.owner
            worker.join(3)
            self.assertFalse(worker.is_alive())
            return b"stand\n"

        self.bus.close = finish
        self.terminal.read.side_effect = read
        code, _, err, _, opens = self.invoke()
        self.assertEqual((code, opens, self.bus.dx), (1, 1, 18), err)
        self.assertIn("Terminaleingabe beim Abschluss", err)
        self.assertIn("Beide Abschlussrunden beantwortet", err)
        self.terminal.show.assert_not_called()

    def test_terminal_exit_zero_still_stops_and_reports_failure(self):
        self.terminal.show.side_effect = SystemExit(0)
        code, _, err, _, _ = self.invoke()
        self.assertEqual((code, self.bus.dx), (1, 15), err)
        self.assertIn("Bedienung vorzeitig beendet", err)
        self.assertIn("Rechenrunde 2 · Abbruch angefordert", err)
        self.assertIn("Beide Abschlussrunden beantwortet", err)

    def test_worker_exit_zero_on_close_never_returns_success(self):
        def fail():
            self.bus.closed = True
            raise SystemExit(0)

        self.bus.close = fail
        code, _, err, _, _ = self.invoke()
        self.assertEqual((code, self.bus.dx), (1, 18), err)
        self.assertIn("Schließen des Adapters fehlgeschlagen · Vorzeitiges Programmende", err)
        self.assertIn("Busarbeiter vorzeitig beendet", err)
        self.path.write_bytes(encode())
        code, _, err, asks, opens = self.invoke()
        self.assertEqual((code, asks, opens), (1, 0, 0), err)
        self.assertIn("Mischprofil gesperrt", err)

    def test_worker_exit_and_shutdown_failure_are_reported_separately(self):
        def fail(progress, *args):
            self.bus.lost = True
            raise SystemExit("intern")

        self.marker = 6
        with patch.object(service.Progress, "scan", fail):
            code, _, err, _, _ = self.invoke()
        self.assertEqual((code, self.bus.dx), (1, 10), err)
        self.assertIn("Rechenrunde 1 · Vorzeitiges Programmende", err)
        self.assertIn("Abschlussfehler · Abschluss-Nulltransfer nicht bestätigt", err)
        self.assertNotIn("intern", err)

    def test_plain_cli_confirmation_does_not_authorize_service(self):
        old = f"NULLRUN M0 S1 S2 S3 2 {sha256(encode()).hexdigest()[:12]} {STAND} {NONCE}"
        code, _, err, asks, opens = self.invoke(answer=old)
        self.assertEqual((code, asks, opens), (1, 1, 0))
        self.assertIn("Keine Bestätigung", err)

    def test_no_service_without_ram_and_explicit_active_options(self):
        for args in (["--service", "--console"], ["--service", str(self.path), *ARGS[2:]],
                     ["--service", "--console", "--port", "/synthetic"]):
            code, _, _, asks, opens = self.invoke(args=args)
            self.assertEqual((code, asks, opens), (2, 0, 0))

    def test_last_status_publication_does_not_bypass_round_deadline(self):
        scan = service.Progress.scan

        def late(progress, number, stamp, intervals):
            scan(progress, number, stamp, intervals)
            if number == 2:
                self.bus.now += .301

        with patch.object(service.Progress, "scan", late):
            code, _, err, _, _ = self.invoke()
        self.assertEqual((code, self.bus.dx), (1, 18))
        self.assertIn("Zeitgrenze", err)

    def test_shutdown_status_cannot_renew_budget_or_release_lock(self):
        phase = service.Progress.phase

        def delayed(progress, name):
            phase(progress, name)
            if name.startswith("Abschluss"):
                self.bus.now += .600

        with patch.object(service.Progress, "phase", delayed):
            code, _, err, _, _ = self.invoke()
        self.assertEqual((code, self.bus.dx), (1, 12), err)
        self.assertIn("Abschlussfehler · Abschluss-Nulltransfer nicht bestätigt: Zeitgrenze", err)
        self.assertNotIn("Beide Abschlussrunden beantwortet", err)
        self.path.write_bytes(encode())
        code, _, err, asks, opens = self.invoke()
        self.assertEqual((code, asks, opens), (1, 0, 0), err)
        self.assertIn("Mischprofil gesperrt", err)

    def test_progress_error_cannot_skip_shutdown(self):
        phase = service.Progress.phase

        def faulty(progress, name):
            if name.startswith("Abschluss"):
                raise ValueError("Anzeige")
            phase(progress, name)

        with patch.object(service.Progress, "phase", faulty):
            code, _, _, _, _ = self.invoke()
        self.assertEqual((code, self.bus.dx), (1, 18))

    def test_time_or_mode_change_cannot_claim_fresh_scan(self):
        progress = service.Progress()
        progress.scan(1, 10)
        for now in (9, 300_000_010):
            with patch.object(service, "monotonic_ns", return_value=now):
                self.assertIn("kein frischer Scan bestätigt", progress.describe("Test", 2))
        progress.phase("Abschluss")
        self.assertNotIn("Scanstart", progress.describe("Test", 2))

    def test_terminal_requires_canonical_mode_handles_disconnect_and_limits_reads(self):
        with (patch.object(service.sys, "stdin") as reader, patch.object(service.sys, "stdout"),
              patch.object(service.termios, "tcgetattr") as modes,
              patch.object(service.os, "get_blocking", return_value=False),
              patch.object(service.os, "set_blocking", side_effect=AssertionError),
              patch.object(service.select, "poll") as poll, patch.object(service.os, "read") as read):
            reader.fileno.return_value = 22
            modes.return_value = [0]*4
            with self.assertRaises(live_wire.WireError):
                service.Terminal()
            modes.return_value = [0, 0, 0, termios.ICANON]
            terminal = service.Terminal()
            poll.return_value.poll.side_effect = [[], [(22, select.POLLIN | select.POLLHUP)], [(22, select.POLLIN)]]
            self.assertIsNone(terminal.read(0))
            with self.assertRaises(live_wire.WireError):
                terminal.read(50)
            read.assert_not_called()
            read.return_value = b"stop\n"
            self.assertEqual(terminal.read(50), b"stop\n")
            read.assert_called_once_with(22, 32)

    def test_terminal_backpressure_and_partial_output_abort_without_changing_fd_mode(self):
        # Eigene anonyme Pipe, weder TTY noch Socket. Ein blockierendes
        # write wird im Testdoppel abgefangen, bevor es hängen könnte.
        r, w = os.pipe()
        self.addCleanup(os.close, r)
        self.addCleanup(os.close, w)
        terminal = object.__new__(service.Terminal)
        terminal.output = w
        os.set_blocking(w, False)
        with self.assertRaises(BlockingIOError):
            while True:
                os.write(w, bytes(4096))
        write = os.write

        def guarded(fd, data):
            self.assertFalse(os.get_blocking(fd))
            return write(fd, data)

        for blocking in (True, False):
            os.set_blocking(w, blocking)
            with patch.object(service.os, "write", guarded), self.assertRaises(BlockingIOError):
                terminal.show("Test")
            self.assertEqual(os.get_blocking(w), blocking)
            with patch.object(service.os, "write", return_value=1), self.assertRaises(live_wire.WireError):
                terminal.show("Test")
            self.assertEqual(os.get_blocking(w), blocking)

    def test_reporting_failure_and_late_bus_close_error_survive_together(self):
        def failed_close():
            self.bus.closed = True
            raise OSError("intern")

        self.bus.close = failed_close
        self.terminal.show.side_effect = BlockingIOError()
        code, _, err, _, _ = self.invoke()
        self.assertEqual((code, self.bus.dx), (1, 15))
        self.assertIn("Schließen des Adapters fehlgeschlagen", err)
        self.assertIn("Bedienung: Lokaler E/A-Fehler · Busarbeiter: Lokaler E/A-Fehler", err)
        self.assertNotIn("intern", err)

    def test_signal_while_restoring_handlers_invalidates_success(self):
        handlers = {}

        def replace(sig, fn):
            if fn is None and sig == signal.SIGTERM:
                handlers[sig](sig, None)
            handlers[sig] = fn

        with (patch.object(cli.signal, "signal", side_effect=replace),
              patch.object(service, "supervise", return_value="Erfolg"),
              self.assertRaises(live_wire._Stop)):
            cli._run("synthetic", cli.ProfileScan(encode()), 2,
                     events=cli.ShadowEvents("a"*64, STAND, target_digest="b"*64), service=True, terminal=Mock())
        self.assertTrue(all(h is None for h in handlers.values()))
