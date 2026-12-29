"""Deterministische Interlock-Regressionen mit Bench-Worker und Speicherbus."""

from concurrent.futures import Future
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread, current_thread
from types import SimpleNamespace
import os
import ssl
import unittest
from unittest.mock import Mock, call, patch

from sentinel.services.live_access import AccessPolicy, Principal
from live_service import Bench, _http_ticket
from tests.services.test_bench_scan import Bus
from tests.services.test_live_access import CERT_TIMES, LEAF, document, memory_request, tls_double, user
from tests.monitoring.test_program_status import LEAD_ACCESS, MemoryHandler


TIMEOUT = 3  # Synchronisation und Joins; die Buszeit ist virtuell.
PROGRAM = "S2.Q0 := S3.I0;"
PROJECT = {"version": 1, "addresses": [2, 3], "program": PROGRAM}
CERT_END = ssl.cert_time_to_seconds(CERT_TIMES["notAfter"])


class BenchInterlockTests(unittest.TestCase):
    @staticmethod
    def gate(event, reason):
        if not event.wait(2 * TIMEOUT):
            raise TimeoutError(reason)

    @contextmanager
    def action(self, target, *, timeout=TIMEOUT):
        result = Future()

        def invoke():
            try:
                result.set_result(target())
            except BaseException as exc:
                result.set_exception(exc)

        thread = Thread(target=invoke, daemon=True)
        thread.start()
        try:
            yield result
        finally:
            thread.join(timeout)
            self.assertFalse(thread.is_alive(), f"{target.__name__} kehrte nicht zurück")
            result.result(timeout=0)

    @contextmanager
    def bench(self, bus, marker=None, *, wall_time=lambda: 1):
        # Bus.connect benutzt TransportWire mit begrenzten, rein synthetischen Telegrammen.
        with (patch("live_service.time", SimpleNamespace(monotonic=bus.clock.monotonic, time=wall_time)),
              patch("sentinel.services.live_access.time", SimpleNamespace(time=wall_time)),
              patch.multiple("sentinel.profibus.live_wire", monotonic=bus.clock.monotonic, sleep=bus.clock.advance)):
            with patch("live_service.threading.Thread", partial(Thread, daemon=True)):
                bench = Bench(bus.connect, lockfile=marker)
            try:
                self.wait_ready(bench)
                yield bench
            finally:
                if bench.thread.is_alive():
                    with self.action(bench.close):
                        pass
                self.assertFalse(bench.thread.is_alive(), "Bench-Worker nicht beendet")

    @contextmanager
    def bench_lock(self, bench):
        self.assertTrue(bench.lock.acquire(timeout=TIMEOUT), "Bench.lock blieb belegt")
        try:
            yield
        finally:
            bench.lock.release()

    def wait_ready(self, bench):
        def wait_for_diagnosis():
            with self.bench_lock(bench):
                self.assertTrue(bench.lock.wait_for(bench.ready, timeout=TIMEOUT),
                                "Keine frische abgeschlossene Diagnose")
                return bench.state()

        # Auch eine hängende Wiedererlangung von Bench.lock nach wait_for
        # darf den Testprozess nicht festhalten.
        with self.action(wait_for_diagnosis, timeout=2 * TIMEOUT) as result:
            pass
        return result.result(timeout=0)

    def snapshot(self, bench):
        with self.bench_lock(bench):
            return bench.state()

    def assert_locked(self, bench):
        state = self.snapshot(bench)
        self.assertTrue(state["locked"], state)
        self.assertFalse(state["enabled"], state)
        with self.assertRaises(RuntimeError):
            bench.program(PROGRAM, state["ticket"], True)
        return state

    def assert_input_only_reset(self, bus):
        self.assertEqual(bus.events("confirmed"), [()])
        self.assertEqual(bus.events("prm"), [(3,)])
        self.assertEqual(bus.events("cfg"), [(3,)])
        self.assertEqual(bus.events("write"), [])

    @staticmethod
    def tls_request(bench, action=None, body=None, *, policy=None, der=LEAF):
        if policy is None:
            policy = AccessPolicy.from_bytes(document([user(role="Leitung")]))
        method, path = ("GET", "/api/live") if action is None else ("POST", f"/api/live/{action}")
        handler = memory_request(method, path, bench=bench, policy=policy, data=body)
        handler.connection = tls_double(der=der, metadata=CERT_TIMES)
        return handler

    def get_tls_ticket(self, bench, **identity):
        handler = self.tls_request(bench, **identity)
        handler.do_GET()
        handler.reply.assert_called_once()
        status, body = handler.reply.call_args.args[:2]
        self.assertEqual(status, 200)
        return body["ticket"]

    def assert_tls_checked_twice(self, handler):
        self.assertEqual(handler.connection.getpeercert.call_args_list, [call(binary_form=True), call()] * 2)

    def test_other_authorized_tls_identity_and_raw_ticket_are_rejected_without_mutation(self):
        other_leaf = LEAF + b" other"
        for action, role in (("install", "Leitung"), ("program", "Bedienung"), ("reset", "Instandhaltung")):
            with self.subTest(action=action), TemporaryDirectory() as tmp:
                marker = Path(tmp) / "live.lockout" if action == "reset" else None
                if marker is not None:
                    marker.write_text("Vorherige Sperre", encoding="utf-8")
                bus = Bus()
                policy = AccessPolicy.from_bytes(document([user(role=role), user("Other", role, other_leaf)]))
                with self.bench(bus, marker, wall_time=lambda: CERT_END - 1) as bench:
                    if action == "program":
                        installed = bench.install(PROJECT, None, self.snapshot(bench)["ticket"], True,
                                                  principal=Principal("LocalTest", "Leitung"))
                    before = self.snapshot(bench)
                    raw = before["ticket"]
                    ticket = self.get_tls_ticket(bench, policy=policy)
                    other_ticket = self.get_tls_ticket(bench, policy=policy, der=other_leaf)
                    for value in (ticket, other_ticket):
                        self.assertRegex(value, r"\A[0-9a-f]{32}\Z")
                        self.assertNotEqual(value, raw)
                    self.assertNotEqual(ticket, other_ticket)
                    self.assertEqual(self.get_tls_ticket(bench, policy=policy), ticket)
                    self.assertEqual(self.snapshot(bench), before)

                    payload = {"confirmed": True}
                    if action == "install":
                        payload.update(project=PROJECT, expected_id=None)
                    elif action == "program":
                        payload.update(installed_id=installed["id"], source=PROGRAM)
                    cancelled = bench.cancel.is_set()
                    for reason, der, submitted in (("other_identity", other_leaf, ticket), ("raw", LEAF, raw)):
                        with self.subTest(reason=reason):
                            handler = self.tls_request(bench, action, {**payload, "ticket": submitted},
                                                       policy=policy, der=der)
                            handler.do_POST()
                            self.assert_tls_checked_twice(handler)
                            handler.reply.assert_called_once()
                            status, body = handler.reply.call_args.args[:2]
                            self.assertEqual(status, 409)
                            self.assertEqual(set(body), {"error"})
                            self.assertEqual(self.snapshot(bench), before)
                            self.assertEqual(bench.cancel.is_set(), cancelled)
                            self.assertIsNone(bench.pending)
                            self.assertIsNone(bench.program_run)
                    if marker is not None:
                        self.assertEqual(marker.read_text(encoding="utf-8"), "Vorherige Sperre")
                    self.assertEqual(bus.events("confirmed"), [])
                    self.assertEqual(bus.events("write"), [])

                    # Kontrollfall: Gleiche Identität und Nutzdaten, aber das eigene HTTP-Ticket.
                    accepted = self.tls_request(bench, action, {**payload, "ticket": other_ticket},
                                                policy=policy, der=other_leaf)
                    accepted.do_POST()
                    self.assert_tls_checked_twice(accepted)
                    if action == "install":
                        accepted.reply.assert_called_once()
                        status, installed = accepted.reply.call_args.args[:2]
                        self.assertEqual(status, 200)
                        self.assertEqual(installed["id"], self.snapshot(bench)["installed"]["id"])
                    else:
                        accepted.reply.assert_called_once_with(202, {"accepted": True})

    def test_expiration_at_atomic_admission_returns_403_without_mutation(self):
        for action in ("install", "program", "reset"):
            with self.subTest(action=action), TemporaryDirectory() as tmp:
                clock = SimpleNamespace(now=CERT_END - 1)
                marker = Path(tmp) / "live.lockout" if action == "reset" else None
                if marker is not None:
                    marker.write_text("Vorherige Sperre", encoding="utf-8")
                bus = Bus()

                with self.bench(bus, marker, wall_time=lambda: clock.now) as bench:
                    if action != "reset":
                        bench.install(PROJECT, None, self.snapshot(bench)["ticket"], True)
                    before = self.snapshot(bench)
                    payload = {"ticket": self.get_tls_ticket(bench), "confirmed": True}
                    if action == "install":
                        payload.update(project={**PROJECT, "program": "S2.Q0 := FALSE;"},
                                       expected_id=before["installed"]["id"])
                    elif action == "program":
                        payload.update(installed_id=before["installed"]["id"], source=PROGRAM)
                    handler = self.tls_request(bench, action, payload)
                    owner, control = current_thread(), bench._control

                    def enter_control():
                        if current_thread() is owner:
                            clock.now = CERT_END + 1
                        return control.__enter__()

                    # Die zweite TLS-Prüfung ist noch gültig; erst die Sperrgrenze
                    # überschreitet das Zeitfenster, ohne die Buszeit zu ändern.
                    bench.cancel.set()
                    with patch.object(bench, "_control") as wrapped:
                        wrapped.__enter__.side_effect = enter_control
                        wrapped.__exit__.side_effect = control.__exit__
                        handler.do_POST()
                    self.assert_tls_checked_twice(handler)
                    self.assertEqual(clock.now, CERT_END + 1)
                    handler.reply.assert_called_once()
                    self.assertEqual(handler.reply.call_args.args[0], 403)
                    self.assertEqual(set(handler.reply.call_args.args[1]), {"error"})
                    self.assertEqual(self.snapshot(bench), before)
                    self.assertTrue(bench.cancel.is_set(), "Abgelehnter Auftrag löschte Abbruchsignal")
                    self.assertIsNone(bench.pending)
                    self.assertIsNone(bench.program_run)
                    if marker is not None:
                        self.assertEqual(marker.read_text(encoding="utf-8"), "Vorherige Sperre")
                self.assertEqual(bus.events("confirmed"), [])
                self.assertEqual(bus.events("write"), [])

    def test_bench_rejects_mismatched_roles_before_mutation(self):
        with TemporaryDirectory() as tmp:
            marker = Path(tmp) / "live.lockout"
            marker.write_text("Vorherige Sperre", encoding="utf-8")
            for action, role in (("install", "Bedienung"), ("program", "Instandhaltung"), ("reset", "Bedienung")):
                with self.subTest(action=action, role=role):
                    bus = Bus()
                    with self.bench(bus, marker if action == "reset" else None) as bench:
                        if action == "program":
                            installed = bench.install(PROJECT, None, self.snapshot(bench)["ticket"], True)
                        before = self.snapshot(bench)
                        kwargs = {"ticket": before["ticket"], "confirmed": True, "principal": Principal("Tester", role)}
                        bench.cancel.set()
                        with self.assertRaises(PermissionError):
                            if action == "install":
                                bench.install(project=PROJECT, expected_id=None, **kwargs)
                            elif action == "program":
                                bench.start_installed(installed_id=installed["id"], source=PROGRAM, **kwargs)
                            else:
                                bench.reset(**kwargs)
                        self.assertEqual(self.snapshot(bench), before)
                        self.assertTrue(bench.cancel.is_set())
                    self.assertEqual(bus.events("confirmed"), [])

    def test_reset_expiration_before_decision_keeps_lockout(self):
        with TemporaryDirectory() as tmp:
            marker = Path(tmp) / "live.lockout"
            pending = marker.with_name(f".{marker.name}.reset-pending")
            marker.write_text("Vorherige Sperre", encoding="utf-8")
            removed, vote = Event(), Event()
            unlink = Path.unlink
            clock = SimpleNamespace(now=CERT_END - 1)
            bus = Bus()

            with self.bench(bus, marker, wall_time=lambda: clock.now) as bench:
                def pause_before_vote(path, *args, **kwargs):
                    unlink(path, *args, **kwargs)
                    if path == marker and current_thread() is bench.thread:
                        removed.set()
                        self.gate(vote, "Test hat das Reset-Votum nicht freigegeben")

                with patch.object(Path, "unlink", pause_before_vote):
                    try:
                        handler = self.tls_request(bench, "reset", {"ticket": self.get_tls_ticket(bench),
                                                                    "confirmed": True})
                        handler.do_POST()
                        handler.reply.assert_called_once_with(202, {"accepted": True})
                        self.assertTrue(removed.wait(TIMEOUT), bus.trace)
                        self.assertFalse(marker.exists())
                        self.assertTrue(pending.is_file())
                        clock.now = CERT_END + 1
                    finally:
                        vote.set()
                    state = self.wait_ready(bench)
                self.assert_tls_checked_twice(handler)
                self.assertTrue(state["locked"], state)
                self.assertTrue(state["can_reset"], state)
                self.assertFalse(state["enabled"], state)
                self.assertEqual(marker.read_text(encoding="utf-8"), "Vorherige Sperre")
                self.assertFalse(pending.exists())
            self.assert_input_only_reset(bus)

    def test_accepted_program_can_start_after_principal_expires(self):
        clock = SimpleNamespace(now=CERT_END - 1)
        bus = Bus()
        bus.active_inputs.append(1)
        receiving, return_ack = Event(), Event()

        def hold_s2_reply(address):
            if address == 2:
                receiving.set()
                self.gate(return_ack, "Test hat die S2-Quittung nicht freigegeben")

        bus.before_active_reply = hold_s2_reply
        with self.bench(bus, wall_time=lambda: clock.now) as bench:
            installed = bench.install(PROJECT, None, self.snapshot(bench)["ticket"], True)
            handler = self.tls_request(bench, "program", {"installed_id": installed["id"], "source": PROGRAM,
                                                         "ticket": self.get_tls_ticket(bench), "confirmed": True})
            try:
                # Der Worker kann den angenommenen Auftrag erst nach Ablauf abholen.
                with self.bench_lock(bench):
                    handler.do_POST()
                    handler.reply.assert_called_once_with(202, {"accepted": True})
                    clock.now = CERT_END + 1
                self.assertTrue(receiving.wait(TIMEOUT), bus.trace)
                self.assertEqual(bus.writes("active"), [1])
                with self.action(bench.stop):
                    pass
            finally:
                return_ack.set()
            self.wait_ready(bench)
            self.assert_tls_checked_twice(handler)
            self.assertEqual(bus.writes("off"), [0, 0])

    def test_interrupted_unlink_keeps_reset_locked_on_stop_and_close(self):
        for action in ("stop", "close"):
            with self.subTest(action=action), TemporaryDirectory() as tmp:
                marker = Path(tmp) / "live.lockout"
                marker.write_text("Vorherige Sperre", encoding="utf-8")
                entered_unlink, return_unlink, unlinked = Event(), Event(), Event()
                unlink = Path.unlink
                bus = Bus()

                with self.bench(bus, marker) as bench:
                    def pause_unlink(path, *args, **kwargs):
                        if path != marker or current_thread() is not bench.thread:
                            return unlink(path, *args, **kwargs)
                        entered_unlink.set()
                        self.gate(return_unlink, "Test hat unlink nicht freigegeben")
                        unlink(path, *args, **kwargs)
                        unlinked.set()

                    initial = self.snapshot(bench)
                    self.assertTrue(initial["can_reset"], initial)
                    with patch.object(Path, "unlink", pause_unlink):
                        try:
                            bench.reset(initial["ticket"], True)
                            self.assertTrue(entered_unlink.wait(TIMEOUT), bus.trace)
                            with self.action(getattr(bench, action)):
                                try:
                                    # Noch im unlink: Der dritte Thread muss den
                                    # Abbruch signalisieren, nicht erst auf I/O warten.
                                    self.assertTrue(bench.cancel.wait(TIMEOUT), action)
                                finally:
                                    return_unlink.set()
                        finally:
                            return_unlink.set()

                    if action == "stop":
                        self.assertTrue(self.wait_ready(bench)["can_reset"])
                    else:
                        self.assertFalse(bench.thread.is_alive())
                    self.assertTrue(unlinked.is_set(), "unlink wurde nicht ausgeführt")
                    self.assert_locked(bench)
                    self.assertTrue(marker.is_file(), "Resetmarker ging beim Abbruch verloren")
                self.assert_input_only_reset(bus)

                # Erst nach dem Neustart und erneuter bewusster Bestätigung entsperren.
                restarted = Bus()
                with self.bench(restarted, marker) as bench:
                    state = self.assert_locked(bench)
                    self.assertTrue(state["can_reset"], state)
                    self.assertEqual(restarted.events("confirmed"), [])
                    with self.assertRaises(ValueError):
                        bench.reset(state["ticket"], False)
                    with self.assertRaises(RuntimeError):
                        bench.reset(initial["ticket"], True)
                    self.assertTrue(marker.is_file())
                    bench.reset(state["ticket"], True)
                    state = self.wait_ready(bench)
                    self.assertTrue(state["enabled"], state)
                    self.assertFalse(state["locked"], state)
                    self.assertEqual(state["program_status"]["phase"], "idle")
                    self.assertFalse(marker.exists())
                self.assert_input_only_reset(restarted)

    def test_stop_and_expiration_during_final_reset_marker_unlink_preserve_decision(self):
        for cleanup_fails in (False, True):
            with self.subTest(cleanup_fails=cleanup_fails), TemporaryDirectory() as tmp:
                marker = Path(tmp) / "live.lockout"
                pending = marker.with_name(f".{marker.name}.reset-pending")
                marker.write_text("Vorherige Sperre", encoding="utf-8")
                cleaning, finish_cleanup = Event(), Event()
                unlink = Path.unlink
                clock = SimpleNamespace(now=CERT_END - 1)
                bus = Bus()

                with self.bench(bus, marker, wall_time=lambda: clock.now) as bench:
                    def pause_cleanup(path, *args, **kwargs):
                        if path == pending and current_thread() is bench.thread:
                            cleaning.set()
                            self.gate(finish_cleanup, "Test hat die Bereinigung nicht freigegeben")
                            if cleanup_fails:
                                raise PermissionError("Simulierter Bereinigungsfehler")
                        return unlink(path, *args, **kwargs)

                    with patch.object(Path, "unlink", pause_cleanup):
                        try:
                            handler = self.tls_request(bench, "reset", {"ticket": self.get_tls_ticket(bench),
                                                                        "confirmed": True})
                            handler.do_POST()
                            handler.reply.assert_called_once_with(202, {"accepted": True})
                            self.assertTrue(cleaning.wait(TIMEOUT), bus.trace)
                            self.assertFalse(marker.exists())
                            self.assertTrue(pending.is_file())
                            clock.now = CERT_END + 1
                            # STOP muss während der blockierten, endgültigen Bereinigung antworten.
                            with self.action(bench.stop) as stop_result:
                                pass
                            self.assertIs(stop_result.result(timeout=0), True)
                            state = self.assert_locked(bench)
                            self.assertEqual(state["busy"], "reset")
                            self.assertFalse(state["can_reset"], state)
                            self.assertNotIn("Abbruch angefordert", state["message"])
                            self.assertIn("Reset bereits entschieden", state["message"])
                        finally:
                            finish_cleanup.set()
                        state = self.wait_ready(bench)
                    self.assert_tls_checked_twice(handler)
                    self.assert_input_only_reset(bus)

                    if cleanup_fails:
                        state = self.assert_locked(bench)
                        self.assertTrue(state["can_reset"], state)
                        self.assertFalse(marker.exists())
                        self.assertTrue(pending.is_file())
                        bench.reset(state["ticket"], True)
                        state = self.wait_ready(bench)

                    self.assertFalse(state["locked"], state)
                    self.assertTrue(state["enabled"], state)
                    self.assertFalse(marker.exists())
                    self.assertFalse(pending.exists())
                    self.assertEqual(bus.events("write"), [])

    def test_stop_response_preserves_decision_without_identity_or_status(self):
        for already_decided in (True, False):
            with self.subTest(already_decided=already_decided):
                bench = Mock(spec=Bench)
                bench.stop.return_value = already_decided
                bench.state.side_effect = AssertionError("STOP darf keinen Status abrufen.")
                with patch.object(MemoryHandler, "_principal", side_effect=RuntimeError) as identify:
                    response = MemoryHandler(bench, "/api/live/stop", {})
                identify.assert_not_called()
                self.assertEqual(response.status, 202)
                self.assertEqual(response.body, {"reset_already_decided": already_decided})
                self.assertIs(response.body["reset_already_decided"], already_decided)
                bench.stop.assert_called_once_with()
                bench.state.assert_not_called()

    def test_status_and_accepted_order_responses_are_separate(self):
        bench = Mock(spec=Bench)
        installed = {"id": "a" * 32, "sha256": "0" * 64}
        raw = "b" * 32
        status = {"busy": "idle", "locked": False, "ticket": raw, "installed": installed}
        bench.state.return_value = status
        principal = Principal("Test", "Leitung")
        response = MemoryHandler(bench, "/api/live")
        self.assertEqual(response.status, 200)
        ticket = response.body["ticket"]
        self.assertEqual(response.body, {**status, "ticket": _http_ticket(raw, principal), "access": LEAD_ACCESS})
        self.assertNotIn("access", status)
        self.assertEqual(status["ticket"], raw)
        bench.state.assert_called_once_with()

        for path, body in (
            ("/api/live/reset", {"ticket": ticket, "confirmed": True}),
            ("/api/live/program", {"installed_id": installed["id"], "source": PROGRAM,
                                   "ticket": ticket, "confirmed": True}),
        ):
            with self.subTest(path=path):
                response = MemoryHandler(bench, path, body)
                self.assertEqual(response.status, 202)
                self.assertEqual(response.body, {"accepted": True})
        bench.reset.assert_called_once_with(ticket=ticket, confirmed=True, principal=principal, http_ticket=True)
        bench.start_installed.assert_called_once_with(installed_id=installed["id"], source=PROGRAM,
                                                     ticket=ticket, confirmed=True, principal=principal,
                                                     http_ticket=True)
        bench.program.assert_not_called()
        bench.state.assert_called_once_with()

    def test_stop_during_old_marker_unlink_keeps_pending_if_rollback_link_fails(self):
        with TemporaryDirectory() as tmp:
            marker = Path(tmp) / "live.lockout"
            pending = marker.with_name(f".{marker.name}.reset-pending")
            marker.write_text("Vorherige Sperre", encoding="utf-8")
            deleting, finish_delete, rollback_attempted = Event(), Event(), Event()
            unlink, link = Path.unlink, os.link
            bus = Bus()

            with self.bench(bus, marker) as bench:
                def pause_delete(path, *args, **kwargs):
                    if path == marker and current_thread() is bench.thread:
                        deleting.set()
                        self.gate(finish_delete, "Test hat das Löschen der alten Sperre nicht freigegeben")
                    return unlink(path, *args, **kwargs)

                def fail_rollback(src, dst, *args, **kwargs):
                    if current_thread() is bench.thread and Path(src) == pending and Path(dst) == marker:
                        rollback_attempted.set()
                        raise PermissionError("Simulierter Rückwegfehler")
                    return link(src, dst, *args, **kwargs)

                with (patch.object(Path, "unlink", pause_delete),
                      patch.object(os, "link", fail_rollback)):
                    try:
                        bench.reset(self.snapshot(bench)["ticket"], True)
                        self.assertTrue(deleting.wait(TIMEOUT), bus.trace)
                        self.assertTrue(pending.is_file())
                        with self.action(bench.stop) as stop_result:
                            try:
                                self.assertTrue(bench.cancel.wait(TIMEOUT), "STOP signalisierte keinen Abbruch")
                            finally:
                                finish_delete.set()
                        self.assertIs(stop_result.result(timeout=0), False)
                    finally:
                        finish_delete.set()
                    self.wait_ready(bench)

                self.assertTrue(rollback_attempted.is_set(), "Rückweg per os.link wurde nicht versucht")
                self.assert_locked(bench)
                self.assertFalse(marker.exists())
                self.assertTrue(pending.is_file())
            self.assert_input_only_reset(bus)

            # Nur der Schutzmarker ist vorhanden; er allein muss den Neustart sperren.
            restarted = Bus()
            with self.bench(restarted, marker) as bench:
                state = self.assert_locked(bench)
                self.assertTrue(state["can_reset"], state)
                self.assertFalse(marker.exists())
                self.assertTrue(pending.is_file())
                self.assertEqual(restarted.events("confirmed"), [])
                self.assertEqual(restarted.events("write"), [])

    def test_ack_after_stop_at_cannot_publish_while_cancel_set_is_paused(self):
        bus = Bus()
        bus.active_inputs.append(1)
        receiving, return_ack = Event(), Event()
        setting_cancel, finish_set = Event(), Event()
        record_returned, resume_wire = Event(), Event()
        ack_times = []

        def hold_s2_reply(address):
            if address == 2:
                receiving.set()
                self.gate(return_ack, "Test hat die S2-Quittung nicht freigegeben")

        bus.before_active_reply = hold_s2_reply
        record = Bench.record
        with self.bench(bus) as bench:
            original_set = bench.cancel.set

            def pause_set():
                setting_cancel.set()
                self.gate(finish_set, "Test hat cancel.set nicht freigegeben")
                original_set()

            def observe_record(owner, *args, **kwargs):
                record(owner, *args, **kwargs)
                if owner is bench and current_thread() is bench.thread:
                    ack_times.append(kwargs["acknowledged_at"])
                    record_returned.set()
                    self.gate(resume_wire, "Test hat Wire nach der Quittung nicht freigegeben")

            with (patch.object(bench.cancel, "set", pause_set),
                  patch.object(Bench, "record", observe_record)):
                try:
                    bench.program(PROGRAM, self.snapshot(bench)["ticket"], True)
                    self.assertTrue(receiving.wait(TIMEOUT), bus.trace)
                    self.assertEqual(bus.writes("active"), [1])
                    with self.action(bench.stop):
                        try:
                            self.assertTrue(setting_cancel.wait(TIMEOUT), "STOP erreichte cancel.set nicht")
                            stop_at = bench.program_run.stop_at
                            self.assertIsNotNone(stop_at)
                            self.assertFalse(bench.cancel.is_set())
                            bus.clock.advance(1 / 64)
                            before = self.snapshot(bench)
                            self.assertEqual(before["program_status"]["cycles"], 0)
                            self.assertIsNone(before["program_status"]["last"])
                            return_ack.set()
                            self.assertTrue(record_returned.wait(TIMEOUT), bus.trace)
                            self.assertEqual(len(ack_times), 1)
                            self.assertGreater(ack_times[0], stop_at)
                            self.assertFalse(bench.cancel.is_set())
                            self.assertEqual(self.snapshot(bench), before)
                        finally:
                            finish_set.set()
                finally:
                    finish_set.set()
                    return_ack.set()
                    resume_wire.set()

                status = self.wait_ready(bench)["program_status"]
                self.assertEqual(status["phase"], "idle")
                self.assertEqual(status["cycles"], 0)
                self.assertIsNone(status["last"])
                self.assertEqual(bus.writes("active"), [1])
                self.assertEqual(bus.writes("off"), [0, 0])

    def test_ack_cannot_publish_or_start_next_cycle_while_stop_clock_is_paused(self):
        bus = Bus()
        bus.active_inputs.extend([1, 3])  # Auch für einen unerlaubten Folgezyklus läge ein gültiger Wert vor.
        receiving, return_ack = Event(), Event()
        reading_stop_at, return_stop_at = Event(), Event()
        record_returned, resume_wire = Event(), Event()
        stop_thread = None
        stop_times, ack_times = [], []

        def hold_s2_reply(address):
            if address == 2:
                receiving.set()
                self.gate(return_ack, "Test hat die S2-Quittung nicht freigegeben")

        bus.before_active_reply = hold_s2_reply
        record = Bench.record
        with self.bench(bus) as bench:
            def stop():
                nonlocal stop_thread
                stop_thread = current_thread()
                bench.stop()

            def pause_stop_clock():
                now = bus.clock.monotonic()
                # Der erste Uhrabruf im STOP-Thread liefert run.stop_at.
                if current_thread() is stop_thread and not reading_stop_at.is_set():
                    stop_times.append(now)
                    reading_stop_at.set()
                    self.gate(return_stop_at, "Test hat die STOP-Uhr nicht freigegeben")
                return now

            def observe_record(owner, *args, **kwargs):
                record(owner, *args, **kwargs)
                if owner is bench and current_thread() is bench.thread:
                    ack_times.append(kwargs["acknowledged_at"])
                    record_returned.set()
                    self.gate(resume_wire, "Test hat Wire nach der Quittung nicht freigegeben")

            with (patch("live_service.time.monotonic", pause_stop_clock),
                  patch.object(Bench, "record", observe_record)):
                try:
                    bench.program(PROGRAM, self.snapshot(bench)["ticket"], True)
                    self.assertTrue(receiving.wait(TIMEOUT), bus.trace)
                    self.assertEqual(bus.writes("active"), [1])
                    run = bench.program_run
                    with self.action(stop):
                        try:
                            self.assertTrue(reading_stop_at.wait(TIMEOUT), "STOP erreichte den Uhrabruf nicht")
                            self.assertIsNone(run.stop_at)
                            bus.clock.advance(1 / 64)
                            return_ack.set()
                            self.assertTrue(record_returned.wait(TIMEOUT), bus.trace)
                            self.assertEqual(len(ack_times), 1)
                            self.assertGreater(ack_times[0], stop_times[0])
                            self.assertIsNone(run.stop_at)
                            state = self.snapshot(bench)
                            status = state["program_status"]
                            self.assertIsNone(status["current"], state)
                            self.assertEqual(status["cycles"], 0, state)
                            self.assertIsNone(status["last"], state)
                            self.assertEqual(state["edges"], [])
                            # Den nächsten Wire-Schritt noch ohne STOP-Zeitstempel zulassen.
                            resume_wire.set()
                            self.assertTrue(bus.off_finished.wait(TIMEOUT), bus.trace)
                            self.assertEqual(bus.events("active_request"), [(3,), (2,)])
                        finally:
                            return_stop_at.set()
                finally:
                    return_stop_at.set()
                    return_ack.set()
                    resume_wire.set()

                self.assertEqual(run.stop_at, stop_times[0])
                status = self.wait_ready(bench)["program_status"]
                self.assertEqual(status["phase"], "idle")
                self.assertIsNone(status["current"])
                self.assertEqual(status["cycles"], 0)
                self.assertIsNone(status["last"])
                self.assertEqual(bus.writes("active"), [1])
                self.assertEqual(bus.writes("off"), [0, 0])


if __name__ == "__main__":
    unittest.main()
