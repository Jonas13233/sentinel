"""Lokaler Standvergleich mit realer anonymer Pipe und HTTP nur im Speicher."""

from contextlib import redirect_stderr, redirect_stdout
from http.server import ThreadingHTTPServer
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import signal
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import Mock, patch

import server
from project_versions import PackageRevision
from sentinel.profibus import shadow_service
import shadow_status
from tests.services import test_hmi_service
from tests.profibus import test_shadow_service
from tests.monitoring import test_revision_status
from tests.monitoring.test_revision_status import digest
from tests.monitoring.test_shadow_status import BINDING, RAW
from tests.monitoring import test_trace
from tests.monitoring.test_trace import MemoryHandler


PATH = "/api/shadow-status"
REVISION = "/api/shadow-revision"
LOCAL = "127.0.0.1"
HOST = LOCAL + ":8080"
ORIGIN = "http://" + HOST
REQUEST = json.dumps({"plan_sha256": BINDING[3]}).encode()
LIMIT = 300_000_000


class HTTP(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "profil.json"
        self.path.write_bytes(RAW)
        self.now = 10
        self.fixtures = test_revision_status.RevisionStatus()
        self.fixtures.now = self.now
        self.addCleanup(self.fixtures.doCleanups)
        self.stopping = False
        clock = patch.object(shadow_status, "monotonic_ns", lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        fixture = test_trace.SimulatorTraceTest()
        fixture.setUp()
        self.sim = fixture.server
        r, w = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
        self.writer = shadow_status.Publisher(w, BINDING, 4)
        self.addCleanup(self.writer.close)
        self.channel = self.sim.shadow_channel = shadow_status.EngineeringChannel(r, self.path, lambda: self.stopping)
        self.addCleanup(self.channel.close)
        self.progress = shadow_service.Progress()

    def publish(self, n=1):
        self.progress.scan(n, self.now)
        self.writer.publish(self.progress, lambda: True)

    def call(self, expected, *, path=PATH, data=REQUEST, method="POST", host=HOST, origin=ORIGIN,
             client=LOCAL, more=(), during=None, lookup=None, write=None):
        line = f"{method} {path} HTTP/1.1\r\n"
        fields = [("Host", host), ("Origin", origin), ("Content-Type", "application/json"),
                  ("Content-Length", len(data)), *more]
        request = (line + "".join(f"{k}: {v}\r\n" for k, v in fields if v is not None) + "\r\n").encode() + data

        class Output(BytesIO):
            looked_up = False

            @property
            def write(stream):
                if lookup and not stream.looked_up:
                    stream.looked_up = True
                    lookup()
                return stream.emit

            def emit(stream, value):
                if write:
                    write(value)
                return super().write(value)

        class Handler(MemoryHandler):
            def setup(handler):
                super().setup()
                handler.wfile = Output()

            def _response_headers(handler, code, *args):
                super()._response_headers(code, *args)
                if code == 200 and during:
                    self.assertEqual(handler.wfile.getvalue(), b"")
                    during(handler)

        handler = Handler(request, (client, 10000), self.sim)
        raw = handler.wfile.getvalue()
        head, body = raw.split(b"\r\n\r\n", 1)
        self.assertEqual(head.count(b"HTTP/1."), 1)
        self.assertEqual(head.count(b"Content-Length:"), 1)
        self.assertIn(f"Content-Length: {len(body)}".encode(), head.split(b"\r\n"))
        self.assertIn(b"Cache-Control: no-store", head)
        self.assertNotIn(b"X-Sentinel-Event-Project", head)
        self.assertEqual(int(head.split()[1]), expected, body)
        result = json.loads(body)
        for value in (*BINDING[1:], str(self.path), "IW=", "berechnet=", "S2.Q0", "ticket", "run_epoch"):
            self.assertNotIn(value.encode(), raw)
        if expected != 200:
            self.assertEqual(set(result), {"error"})
            self.assertNotIn(BINDING[0].encode(), raw)
        return result

    def test_revision_pipe_is_not_a_profile_comparison(self):
        run, ram, _, target = BINDING
        wire = f"SENTINEL-MISCHBLICK 2 REV {run} {ram} {'a' * 64} {target} NULL 1 4 10 10\n"
        os.write(self.writer.fd, wire.encode())
        self.call(503)
        self.publish(2)
        self.call(503)  # Kein Wechsel zurück zu V1 nach dem Versionsfehler.

    def test_expiry_during_last_pipe_check_retires_headers(self):
        self.publish()
        reader = self.channel._reader
        ready = reader._ready

        def late(wait):
            result = ready(wait)
            if counter.call_count == 2:
                self.now += LIMIT
            return result

        counter = Mock(side_effect=late)
        self.call(503, during=lambda handler: setattr(reader, "_ready", counter))
        self.assertGreaterEqual(counter.call_count, 2)

    def test_inactive_route_even_on_localhost_and_hmi_has_no_route(self):
        del self.sim.shadow_channel
        self.call(404)
        self.call(404, method="GET")
        operator = test_hmi_service.station()
        operator.shadow_channel = self.channel
        code, result = test_hmi_service.request(operator, PATH, raw=REQUEST, wire=True)
        self.assertEqual(code, 404, result)

    def test_only_exact_local_origin_and_pinned_plan_consume_the_pipe(self):
        self.publish()
        with patch.object(self.channel, "sample", side_effect=AssertionError):
            for args in (dict(origin=None), dict(origin="null"), dict(host=None),
                         dict(host="localhost:8080"), dict(client="127.0.0.2"),
                         dict(client="192.0.2.1"), dict(origin="https://" + HOST),
                         dict(more=[("Origin", ORIGIN)]), dict(more=[("Host", HOST)])):
                with self.subTest(args=args):
                    self.call(403, **args)
            self.sim.server_address = ("192.0.2.1", 8080)
            self.call(403, host="192.0.2.1:8080", origin="http://192.0.2.1:8080")
            self.sim.server_address = (LOCAL, 8080)
            self.call(404, method="GET")
            self.call(400, path=PATH + "?plan=1")
            self.call(400, path="/" + PATH)
            self.call(409, data=json.dumps({"plan_sha256": BINDING[2]}).encode())
        self.call(200, host="localhost:8080", origin="http://localhost:8080")

    def test_body_has_no_command_file_name_or_alternative_encoding(self):
        with patch.object(self.channel, "sample", side_effect=AssertionError):
            for data in (b"", b"{}", b"null", REQUEST + b" " * 129, b"\xff", b"[]", b'{"path":"file"}',
                         REQUEST.upper(), REQUEST[:-1] + b',"mode":"RUN"}', REQUEST[:-1] + b',"plan_sha256":"a"}',
                         b'{"plan_sha256":false}', b'{"plan_sha256":NaN}', b'{"plan_sha256":"abcd"}'):
                self.call(400, data=data)
            for name, value in (("Content-Length", str(len(REQUEST))), ("Content-Type", "application/json"),
                                ("Content-Encoding", "gzip"), ("Transfer-Encoding", "chunked")):
                self.call(400, more=[(name, value)])

    def test_exact_response_no_runtime_access_or_reread(self):
        self.call(503)
        self.publish()
        self.path.unlink()
        self.now += LIMIT - 1
        before = self.sim.runtime.station_words()
        with (self.sim.lock, patch.object(self.sim.runtime, "scan", side_effect=AssertionError),
              patch.object(self.sim.runtime, "set_mode", side_effect=AssertionError),
              patch.object(shadow_status, "read_regular_file", side_effect=AssertionError)):
            result = self.call(200)
        self.assertEqual(result, dict(run=BINDING[0], phase="NULL", scans=1, rounds=4,
                                      age_ns=LIMIT - 1, same_file=True, same_plan=True))
        self.assertEqual(self.sim.runtime.station_words(), before)
        self.now += 1
        self.call(503)

    def test_profile_bytes_and_plan_checked_independently(self):
        for same_plan in (True, False):
            with self.subTest(same_plan=same_plan):
                r, w = os.pipe2(os.O_NONBLOCK)
                channel = shadow_status.EngineeringChannel(r, self.path, lambda: False)
                self.addCleanup(channel.close)
                self.sim.shadow_channel = channel
                identity = (*BINDING[:2], "c"*64, BINDING[3] if same_plan else "d"*64)
                writer = shadow_status.Publisher(w, identity, 4)
                self.addCleanup(writer.close)
                self.progress.scan(1, self.now)
                writer.publish(self.progress, lambda: True)
                response = self.call(200)
                self.assertIs(response["same_file"], False)
                self.assertIs(response["same_plan"], same_plan)
                self.assertNotIn(identity[2], json.dumps(response))
                self.assertNotIn(identity[3], json.dumps(response))

    def test_header_delay_and_regression(self):
        self.publish()
        self.call(503, during=lambda _: setattr(self, "now", 10 + LIMIT))
        self.publish(2)
        self.call(503, during=lambda _: setattr(self, "now", self.now - 1))
        self.now += 2
        self.call(503)

    def test_newer_record_while_sending_requires_new_request(self):
        self.publish()
        self.call(503, during=lambda _: self.publish(2))
        self.assertEqual(self.call(200)["scans"], 2)

    def test_hangup_after_newer_record_and_malformed_record_fail_closed(self):
        self.publish()
        os.write(self.writer.fd, b"kaputt\n")
        self.call(503)
        self.publish(2)
        self.call(503)
        self.assertTrue(self.channel._reader.ended)

    def test_hangup_during_headers_discards_even_queued_record(self):
        self.publish()

        def hangup(handler):
            self.publish(2)
            self.writer.close()

        self.call(503, during=hangup)
        self.call(503)

    def test_shutdown_or_channel_replacement_prevents_handoff(self):
        self.publish()
        self.call(503, during=lambda _: delattr(self.sim, "shadow_channel"))
        self.sim.shadow_channel = self.channel
        self.call(503, during=lambda _: setattr(self, "stopping", True))
        self.stopping = False
        self.call(503, during=lambda _: self.sim.done.set())

    def test_serializer_failure_has_no_second_attempt_or_stale_response(self):
        self.publish()
        with patch.object(server.json, "dumps", side_effect=ValueError("intern")) as dump:
            self.call(503)
        self.assertEqual(dump.call_count, 1)
        self.call(200)

    def test_contention_and_early_disconnect_never_hold_lock_on_http_write(self):
        self.publish()
        with self.channel._lock:
            self.call(503)
        output = []

        def write(data):
            self.assertFalse(self.channel._lock.locked() or self.sim.lock.locked())
            output.append(data)
            if len(output) == 1:
                self.writer.close()

        self.call(200, write=write)
        self.assertEqual(len(output), 1)
        self.assertIn(b"\r\n\r\n", output[0])
        self.call(503)

    def test_profile_writer_lookup_is_before_last_check(self):
        self.publish()
        self.call(503, lookup=self.writer.close)

    def test_concurrent_reader_can_advance_during_header_build(self):
        self.publish()
        observed = []

        def second(handler):
            self.publish(2)
            thread = threading.Thread(target=lambda: observed.append(self.call(200)["scans"]))
            thread.start()
            thread.join(2)
            self.assertFalse(thread.is_alive())

        self.call(503, during=second)
        self.assertEqual(observed, [2])

    def test_selected_service_file_and_late_stop_at_pipe_boundary(self):
        # Auch eine beobachtete Übereinstimmung ist keine Abschlussbestätigung.
        case = test_shadow_service.ServiceTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        r, w = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
        channel = self.sim.shadow_channel = shadow_status.EngineeringChannel(r, case.path, lambda: False)
        self.addCleanup(channel.close)
        answers = []

        def command():
            if not answers:
                answers.append(None)  # Terminal leer: erste Zwischenmeldung.
                return None
            answers.append(self.call(200))
            return b"stop\n"

        closing = []
        close = shadow_status.Publisher.close

        def paused(writer):
            # Die Bedienung hat stop gelesen. Vor dem Schließen des
            # Schreibendes ist diese Änderung auf der Leseseite nicht sichtbar.
            if writer.fd == w:
                closing.append(self.call(200))
            close(writer)

        with (patch.object(shadow_status, "monotonic_ns", lambda: 10 + round(case.bus.now * 1e9)),
              patch.object(shadow_status.Publisher, "close", paused)):
            code, out, err, asks, opens = case.invoke(args=["--stand-fd", str(w), *test_shadow_service.ARGS],
                                                      command=command)
            self.call(503)
        self.assertEqual((code, asks, opens, case.bus.dx, case.bus.closed), (1, 1, 1, 15, True), err)
        self.assertNotIn("SENTINEL-MISCHLAUF", out)
        self.assertEqual(closing, [answers[1]])
        self.assertTrue(answers[1]["same_file"] and answers[1]["same_plan"])
        self.assertEqual((answers[1]["scans"], answers[1]["rounds"]), (1, 2))

    def revision(self, case):
        r, w = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
        channel = self.sim.shadow_channel = shadow_status.EngineeringChannel(
            r, case.path, lambda: self.stopping, revision=(case.language, digest(case.raw)))
        self.addCleanup(channel.close)
        self.expected = dict(plan_sha256=digest(case.files[2]), revision_sha256=digest(case.raw))
        self.query = json.dumps(self.expected).encode()
        return w

    def request_revision(self, code, **kwargs):
        return self.call(code, path=REVISION, data=self.query, **kwargs)

    def test_revision_and_plan_are_independent_without_reloading_or_scanning(self):
        for language in ("V2", "KOP", "FUP"):
            case = self.fixtures.archive(language, number=256)
            other = self.fixtures.archive(language)
            self.assertEqual(case.files, other.files)
            for report, revision, plan in ((case, True, True), (other, False, True),
                                           (self.fixtures.archive("KOP" if language == "FUP" else "FUP"),
                                            False, False)):
                with self.subTest(language=language, revision=revision, plan=plan):
                    self.now = self.fixtures.now
                    w = self.revision(case)
                    self.addCleanup(os.close, w)
                    self.request_revision(503)
                    os.write(w, self.fixtures.record(report))
                    case.path.unlink()
                    self.now += LIMIT - 1
                    with (self.sim.lock, patch.object(self.sim.runtime, "scan", side_effect=AssertionError),
                          patch.object(self.sim.runtime, "set_mode", side_effect=AssertionError),
                          patch.object(PackageRevision, "read", side_effect=AssertionError)):
                        self.assertEqual(self.request_revision(200), dict(
                            run="a"*16, phase="NULL", scans=1, rounds=256, age_ns=LIMIT-1,
                            same_revision=revision, same_plan=plan))
                    self.now += 1
                    self.request_revision(503)
                    case.path.write_bytes(case.raw)

    def test_revision_route_pin_and_origin_before_pipe_access(self):
        case = self.fixtures.archive()
        self.call(404, path=REVISION)
        w = self.revision(case)
        self.addCleanup(os.close, w)
        os.write(w, self.fixtures.record(case))
        with patch.object(self.sim.shadow_channel, "sample", side_effect=AssertionError):
            self.call(404)
            self.request_revision(404, method="GET")
            self.call(400, path=REVISION + "?x=1", data=self.query)
            self.call(400, path="/" + REVISION, data=self.query)
            for fields in ({"origin": None}, {"origin": "null"}, {"client": "127.0.0.2"},
                           {"more": [("Origin", ORIGIN)]}, {"more": [("Host", HOST)]}):
                self.request_revision(403, **fields)
            for name in self.expected:
                wrong = dict(self.expected, **{name: "0"*64})
                self.call(409, path=REVISION, data=json.dumps(wrong).encode())
                for value in (True, "b"*63, "A"*64, None):
                    self.call(400, path=REVISION, data=json.dumps(dict(wrong, **{name: value})).encode())
                del wrong[name]
                self.call(400, path=REVISION, data=json.dumps(wrong).encode())
            for data in (self.query.ljust(225), self.query[:-1]+b',"mode":"STOP"}',
                         self.query[:-1]+b',"revision_sha256":"a"}', REQUEST, b"null", b"\xff"):
                self.call(400, path=REVISION, data=data)
            self.request_revision(400, more=[("Content-Encoding", "gzip")])
        self.assertTrue(self.call(200, path=REVISION, data=self.query.ljust(224))["same_revision"])

    def test_revision_channel_refuses_legacy_messages_permanently(self):
        case = self.fixtures.archive()
        w = self.revision(case)
        self.addCleanup(os.close, w)
        target = digest(case.files[2])
        os.write(w, f"SENTINEL-MISCHBLICK 1 {'a'*16} {'b'*32} {target} {target} NULL 1 4 10 10\n".encode())
        self.request_revision(503)
        os.write(w, self.fixtures.record(case, 2))
        self.request_revision(503)

    def test_revision_handoff_requires_same_fresh_item_and_open_channel(self):
        self.interrupt_handoff(at_lookup=False)

    def test_revision_writer_lookup_is_before_last_check(self):
        self.interrupt_handoff(at_lookup=True)

    def interrupt_handoff(self, *, at_lookup):
        case = self.fixtures.archive()
        for why in ("age", "hup", "stopping", "replacement", "revision", "newer"):
            with self.subTest(why=why):
                self.now = self.fixtures.now
                self.stopping = False
                w = self.revision(case)
                channel = self.sim.shadow_channel
                if why != "hup":
                    self.addCleanup(os.close, w)
                os.write(w, self.fixtures.record(case))

                def interrupt(handler=None):
                    if why == "age":
                        self.now += LIMIT
                    elif why == "hup":
                        os.close(w)
                    elif why == "stopping":
                        self.stopping = True
                    elif why == "replacement":
                        self.sim.shadow_channel = self.channel
                    elif why == "revision":
                        channel._reader.source = "0"*64
                    else:
                        os.write(w, self.fixtures.record(case, 2))

                with channel._lock:
                    self.request_revision(503)
                if at_lookup:
                    self.request_revision(503, lookup=interrupt)
                else:
                    self.request_revision(503, during=interrupt)
                if why == "newer":
                    self.assertEqual(self.request_revision(200)["scans"], 2)

    def test_revision_service_pipe_to_http_including_stop_and_same_target(self):
        for language, changed in (("V2", False), ("V2", True), ("KOP", False), ("FUP", False)):
            with self.subTest(language=language, changed=changed):
                self.now = 10
                expected = self.fixtures.archive(language)
                case = self.fixtures.archive(space=b" ") if changed else expected
                self.assertEqual(expected.files[2], case.files[2])
                w = self.revision(expected)
                answers = []

                def command():
                    self.now = round(case.s.bus.now * 1e9)
                    if not answers:
                        answers.append(None)
                        return None
                    answers.append(self.request_revision(200))
                    return b"stop\n"

                closing = []
                close = shadow_status.Publisher.close

                def during_stop(writer):
                    # STOP im Dienst, aber das Schreibende ist noch offen:
                    # In einem anderen Prozess ist der STOP noch nicht erkennbar.
                    if writer.fd == w:
                        closing.append(self.request_revision(200))
                    close(writer)

                with patch.object(shadow_status.Publisher, "close", during_stop):
                    code, out, err, asks, opens = self.fixtures.run_service(case, w, command=command)
                self.assertEqual((code, asks, opens, case.s.bus.dx), (1, 1, 1, 15), err)
                self.assertNotIn("SENTINEL-MISCHLAUF", out)
                self.assertTrue(case.marker.exists())
                self.assertEqual(len(answers), 2)
                self.assertEqual(closing, [answers[1]])
                self.assertIs(answers[1]["same_revision"], not changed)
                self.assertTrue(answers[1]["same_plan"])
                self.assertEqual((answers[1]["scans"], answers[1]["rounds"]), (1, 2))
                self.request_revision(503)

    def test_revision_cli_bad_options_and_reference_fail_before_listener(self):
        case = self.fixtures.archive()
        option = ["--local-shadow-revision", "3", "V2", digest(case.raw), str(case.path)]
        local = ["--bind", LOCAL]
        with (patch.object(server, "Simulator", side_effect=AssertionError),
              patch.object(server, "restore_checkpoint", side_effect=AssertionError),
              redirect_stderr(StringIO()) as errors):
            with patch.object(shadow_status, "EngineeringChannel", side_effect=AssertionError):
                for args in (option, [*local, *option, *option], [*local, *local, *option],
                             [*local, *option, "--local-shadow-status", "4", str(self.path)],
                             ["--bind", "127.0.0.2", *option], ["--bi", LOCAL, *option],
                             [*local, "--local-shadow-rev", *option[1:]], [*local, option[0], "1", *option[2:]],
                             [*local, *option[:2], "ST", *option[3:]], [*local, *option[:3], "A"*64, option[4]]):
                    with self.assertRaises(SystemExit) as exc:
                        server.main(args)
                    self.assertEqual(exc.exception.code, 2)
            for language, expected in (("V2", "0"*64), ("KOP", digest(case.raw))):
                r, w = os.pipe2(os.O_NONBLOCK)
                self.addCleanup(os.close, w)
                with self.assertRaises(SystemExit) as exc:
                    server.main([*local, option[0], str(r), language, expected, str(case.path)])
                self.assertEqual(exc.exception.code, 1)
                with self.assertRaises(OSError):
                    os.fstat(r)
        self.assertNotIn(str(case.path), errors.getvalue())
        self.assertNotIn(digest(case.raw), errors.getvalue())

    def test_main_with_real_project_and_signal_before_first_write(self):
        self.start_reader()

    def test_revision_main_with_original_removed_and_signal_before_first_write(self):
        self.start_reader(self.fixtures.archive("KOP", number=256))

    def start_reader(self, case=None):
        project = self.path.with_name("projekt.json")
        project.write_text('{"version":1,"addresses":[5],"program":"S5.Q0 := S5.I0;"}')
        r, w = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
        if case is None:
            selection = ["--local-shadow-status", str(r), str(self.path)]
            writer = shadow_status.Publisher(w, BINDING, 4)
            compare = self.call
        else:
            binding = self.fixtures.binding(case)
            selection = ["--local-shadow-revision", str(r), case.language, binding.revision, str(case.path)]
            writer = shadow_status.Publisher(w, self.fixtures.identity(case), 4, revision=binding)
            self.query = json.dumps(dict(plan_sha256=binding.target, revision_sha256=binding.revision)).encode()
            compare = self.request_revision
        self.addCleanup(writer.close)
        self.progress.scan(1, self.now)
        writer.publish(self.progress, lambda: True)
        handlers = {}
        served = []

        def bind(sim, address, handler):
            self.assertIs(handler, server.Handler)
            sim.server_address, sim.server_port = address, address[1]

        def install(sig, fn):
            previous = handlers.get(sig)
            handlers[sig] = fn
            return previous

        def handle(sim):
            self.assertFalse(served, "Dienstende übergangen")
            self.sim = sim
            if case is None:
                self.path.unlink()
            else:
                case.path.unlink()
                self.call(404)
            result = compare(200)
            self.assertEqual(result["scans"], 1)
            self.assertTrue(result["same_file" if case is None else "same_revision"])
            compare(503, during=lambda handler: handlers[signal.SIGTERM](signal.SIGTERM, None))
            self.assertEqual(sim.runtime.mode, "STOP")
            served.append(sim)

        with (patch.object(ThreadingHTTPServer, "__init__", bind),
              patch.object(ThreadingHTTPServer, "server_close"),
              patch.object(server.Simulator, "handle_request", handle),
              patch("server.threading.Thread") as thread, patch("server.signal.signal", install),
              redirect_stdout(StringIO()) as output):
            thread.return_value.ident = None
            server.main(["--project", str(project), "--bind", LOCAL, *selection])
        self.assertEqual(len(served), 1)
        self.assertTrue(self.sim.done.is_set())
        self.assertTrue(all(v is None for v in handlers.values()))
        self.assertIn("Standvergleich lokal" if case is None else "Revisionsvergleich lokal", output.getvalue())
        if case is not None:
            self.assertNotIn(str(case.path), output.getvalue())
            self.assertNotIn(binding.revision, output.getvalue())
        with self.assertRaises(OSError):
            os.fstat(r)

    def test_ambiguous_cli_or_nonlocal_bind_never_reaches_listener(self):
        option = ["--local-shadow-status", "3", str(self.path)]
        local = ["--bind", LOCAL]
        with (patch.object(server, "Simulator", side_effect=AssertionError),
              patch.object(shadow_status, "EngineeringChannel", side_effect=AssertionError),
              redirect_stderr(StringIO())):
            for args in (option, [*local, *option, *option], ["--bind", "127.0.0.2", *option],
                         ["--bi", LOCAL, *option], [*local, "--local-shadow", *option[1:]],
                         ["--bind", "192.168.10.1", *local, *option],
                         [*local, "--local-shadow-status", "2", str(self.path)]):
                with self.subTest(args=args), self.assertRaises(SystemExit) as exc:
                    server.main(args)
                self.assertEqual(exc.exception.code, 2)

    def test_bad_pipe_or_profile_never_binds_or_consumes_checkpoint(self):
        self.path.write_bytes(b"{}")
        r, w = os.pipe2(os.O_NONBLOCK)
        self.addCleanup(os.close, w)
        with (patch.object(ThreadingHTTPServer, "__init__", side_effect=AssertionError),
              patch.object(server, "restore_checkpoint", side_effect=AssertionError),
              self.path.open("rb") as file, redirect_stderr(StringIO()) as errors):
            for bad in (w, file.fileno(), r):
                with self.assertRaises(SystemExit) as exc:
                    server.main(["--bind", LOCAL, "--local-shadow-status", str(bad), str(self.path)])
                self.assertEqual(exc.exception.code, 1)
            with self.assertRaises(OSError):
                os.fstat(r)
        self.assertNotIn(str(self.path), errors.getvalue())
        self.assertIn("Standpipe", errors.getvalue())

    def test_no_forced_reader_on_startup_and_failed_start_closes_owned_fd(self):
        r, w = os.pipe2(os.O_NONBLOCK)
        self.addCleanup(os.close, w)
        with patch.object(server, "Simulator", side_effect=RuntimeError), patch("server.signal.signal"):
            with patch.object(shadow_status, "EngineeringChannel", side_effect=AssertionError):
                with self.assertRaises(RuntimeError):
                    server.main([])
            with self.assertRaises(RuntimeError):
                server.main(["--bind=127.0.0.1", "--local-shadow-status", str(r), str(self.path)])
        with self.assertRaises(OSError):
            os.fstat(r)
