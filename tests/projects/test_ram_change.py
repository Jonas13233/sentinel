"""Projektwechsel im ersten STOP-Dialog, ohne Senderprozess oder Geräte."""

from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import cycle_transfer as ct
import profile_transfer
from runtime import Runtime
from sentinel.projects import profile_memory as memory
from tests.projects.test_cycle_transfer import ACCEPT, START
from tests.projects.test_graph_cycle import PROJECTS, line
from tests.projects.test_mapped_transfer import digest, local
from tests.projects.test_st_cycle import END, Feed, V1


class RamChange(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.kop = Path(tmp.name) / "neuer Kontakt plan.json"
        self.kop.write_bytes(PROJECTS["KOP"].read_bytes())
        self.compare = f"vergleichen B {V1}\n"

    def offer(self, identity="B", language="KOP", path=None, expected=None):
        path = self.kop if path is None else path
        return f"wechseln {identity} {language} {expected or digest(path)} {path}\n"

    def drive(self, commands, tokens, *, hook=None, sender=local, second=False, fd=None):
        sentinel = "nicht mehr lesen\n"
        feed = Feed(V1)
        feed.lines = iter([ACCEPT, *commands, sentinel])
        read = feed.readline

        def receive(*args, **kwargs):
            command = read(*args, **kwargs)
            self.last_command = command
            if hook is not None:
                hook(command)
            return command

        feed.readline = receive
        self.out = StringIO()
        with (patch.object(ct, "token_hex", side_effect=list(tokens)),
              patch.object(profile_transfer, "_send", side_effect=sender) as send,
              patch.object(memory, "monotonic_ns", lambda: feed.now)):
            self.send = send
            ct.session(V1, "ST", digest(V1), feed, self.out, change=True, second=second, project_fd=fd)
        self.assertEqual(next(feed.lines), sentinel)
        return self.out.getvalue()

    def assert_run(self, report, words):
        self.assertEqual(list(map(int, re.findall(r"berechnet=(\d+)", report))), words)
        self.assertTrue(report.endswith(END))

    def test_language_change_and_repeated_change_after_initial_fd_receive(self):
        kop = [self.compare, self.offer(), "ersetzen B D\n", f"vergleichen E {self.kop}\n"]
        report = self.drive([*kop, "ram-start E F 20 4\n", line(3)], "ABCDEF")
        self.assertIn("STOP · RAM-Stand E", report)
        self.assertIn("ram-start E F", report)
        self.assert_run(report, [1, 1, 1, 1])
        self.assertEqual(self.send.call_count, 2)

        sfc = PROJECTS["SFC"]
        with patch.object(ct.project_pipe, "receive", return_value=V1.read_bytes()) as initial:
            report = self.drive([*kop, self.offer("E", "SFC", sfc), "ersetzen E G\n",
                                 f"vergleichen H {sfc}\n", "ram-start H I 20 4\n", line(3)],
                                "ABCDEFGHI", fd=7)
        initial.assert_called_once_with(7, V1.stat().st_size)
        self.assertEqual(self.send.call_count, 2)
        self.assertIn("STOP · RAM-Stand H", report)
        self.assertIn("ram-start H I", report)
        self.assert_run(report, [0, 1, 4, 4])

    def test_rejected_attempt_keeps_old_bytes_but_revokes_start(self):
        original = self.kop.read_bytes()
        cases = {"verwerfen": "verwerfen\n", "Dateiwechsel": "ersetzen B D\n",
                 "Bestätigung": "ersetzen B falsch\n", "SHA": None, "Sender": None}
        for defect, confirmation in cases.items():
            for retry in (False, True):
                with self.subTest(defect=defect, neuer_vergleich=retry):
                    self.kop.write_bytes(original)
                    commands = [self.compare, self.offer(expected="0" * 64 if defect == "SHA" else None)]
                    if confirmation is not None:
                        commands.append(confirmation)
                    tokens = "ABCD" if confirmation is not None else "ABC"

                    def modify(command):
                        if defect == "Dateiwechsel" and command == "ersetzen B D\n":
                            self.kop.write_bytes(original + b" ")

                    def sender(fd, size):
                        raw = local(fd, size)
                        if defect == "Sender" and raw == original:
                            raise ValueError("V2-Sender nicht erfolgreich beendet.")
                        return raw

                    if retry:
                        code = "E" if confirmation is not None else "D"
                        report = self.drive([*commands, "stand\n", self.compare,
                                             f"ram-start B {code} 20 4\n", line(1)], tokens + code,
                                            hook=modify, sender=sender)
                        self.assertEqual(set(re.findall(r"STOP · RAM-Stand (\w+)", report)), {"B"})
                        self.assert_run(report, [1, 7, 3, 3])
                    else:
                        with (patch.object(Runtime, "scan", side_effect=AssertionError("unerlaubter Scan")),
                              self.assertRaises(ValueError)):
                            self.drive([*commands, START], tokens, hook=modify, sender=sender)
                        self.assertEqual(self.last_command, START)
                        self.assertNotIn("berechnet=", self.out.getvalue())

    def test_replacement_does_not_inherit_the_start_approval(self):
        for start in (START, "ram-start E C 20 4\n", "ram-start E F 20 4\n"):
            with (self.subTest(start=start), patch.object(Runtime, "scan", side_effect=AssertionError),
                  self.assertRaises(ValueError)):
                self.drive([self.compare, self.offer(), "ersetzen B D\n", start], "ABCDE")
            self.assertEqual(self.last_command, start)
            self.assertIn("STOP · RAM-Stand E", self.out.getvalue())
            self.assertNotIn("berechnet=", self.out.getvalue())

    def test_stale_id_and_incomplete_request_revoke_without_sending(self):
        for request in (self.offer("A"), "wechseln B ST\n", "wechseln\n"):
            with self.subTest(request=request), self.assertRaises(ValueError):
                self.drive([self.compare, request, START], "ABC")
            self.assertEqual(self.send.call_count, 1)
            self.assertEqual(self.last_command, START)
            self.assertIn("RAM unverändert · Start gesperrt", self.out.getvalue())

    def test_current_core_must_still_be_fresh_on_replacement(self):
        cores = []
        decode = ct.decode_project

        def track(raw):
            cores.append(decode(raw))
            return cores[-1]

        def changed(command):
            if command == "ersetzen B C\n":
                cores[1].scan({5: 1}, now_ns=0)

        with patch.object(ct, "decode_project", track), self.assertRaisesRegex(ValueError, "RAM-Stand in STOP"):
            self.drive([self.offer(), "ersetzen B C\n"], "ABCD", hook=changed)
        self.assertNotIn("RAM-Stand D", self.out.getvalue())
        self.assertNotIn("RAM unverändert", self.out.getvalue())

    def test_uncertain_sender_exit_ends_session(self):
        def uncertain(fd, size):
            data = local(fd, size)
            if data == self.kop.read_bytes():
                raise RuntimeError("Ende des V2-Senders unklar.")
            return data

        with self.assertRaisesRegex(RuntimeError, "unklar"):
            self.drive([self.compare, self.offer(), START], "ABC", sender=uncertain)
        self.assertEqual(self.last_command, self.offer())
        self.assertNotIn("Wechselangebot", self.out.getvalue())

    def test_change_needs_explicit_single_project_mode(self):
        args = ["ST", digest(V1), str(V1), "--projektwechsel"]
        for flags in (["--senden"], ["--projektwechsel"], ["--kanaele", digest(V1), str(V1)]):
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit) as caught:
                ct.main(args + flags)
            self.assertEqual(caught.exception.code, 2)
        with patch.object(ct, "send_file", side_effect=AssertionError), self.assertRaises(ValueError):
            ct.session(V1, "ST", digest(V1), None, None, change=1)
        with (patch.object(profile_transfer, "_send", side_effect=local) as send,
              patch.object(ct, "token_hex", side_effect=list("AB")), self.assertRaises(ValueError)):
            ct.session(V1, "ST", digest(V1), StringIO(ACCEPT + self.offer()), StringIO())
        self.assertEqual(send.call_count, 1)

    def test_stop_at_candidate_offer_ends_session(self):
        report = self.drive([self.offer(), "stop\n"], "ABC")
        self.assertEqual(self.send.call_count, 2)
        self.assertNotIn("berechnet=", report)

    def test_change_is_not_available_in_cold_dialog(self):
        offer = self.offer()
        with self.assertRaises(ValueError):
            self.drive([self.compare, START, line(1), offer, "ersetzen B D\n"], "ABC", second=True)
        self.assertEqual(self.last_command, offer)
        report = self.out.getvalue()
        self.assertEqual(self.send.call_count, 1)
        first, cold = report.split(END)
        self.assert_run(first + END, [1, 7, 3, 3])
        self.assertIn("kalt-vergleichen B", cold)
