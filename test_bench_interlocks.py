"""Deterministische Interlock-Regressionen mit Bench-Worker und Speicherbus."""

from concurrent.futures import Future
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread, current_thread
from types import SimpleNamespace
import os
import unittest
from unittest.mock import Mock, patch

from live_service import Bench
from test_bench_scan import Bus
from test_program_status import LEAD_ACCESS, MemoryHandler


TIMEOUT = 3  # Synchronisation und Joins; die Buszeit ist virtuell.
PROGRAM = "S2.Q0 := S3.I0;"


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
    def bench(self, bus, marker=None):
        # Bus.connect benutzt TransportWire mit begrenzten, rein synthetischen Telegrammen.
        with (patch("live_service.time", SimpleNamespace(monotonic=bus.clock.monotonic, time=lambda: 1)),
              patch.multiple("live_wire", monotonic=bus.clock.monotonic, sleep=bus.clock.advance)):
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

    def test_stop_during_final_reset_marker_unlink_reports_decision(self):
        for cleanup_fails in (False, True):
            with self.subTest(cleanup_fails=cleanup_fails), TemporaryDirectory() as tmp:
                marker = Path(tmp) / "live.lockout"
                pending = marker.with_name(f".{marker.name}.reset-pending")
                marker.write_text("Vorherige Sperre", encoding="utf-8")
                cleaning, finish_cleanup = Event(), Event()
                unlink = Path.unlink
                bus = Bus()

                with self.bench(bus, marker) as bench:
                    def pause_cleanup(path, *args, **kwargs):
                        if path == pending and current_thread() is bench.thread:
                            cleaning.set()
                            self.gate(finish_cleanup, "Test hat die Bereinigung nicht freigegeben")
                            if cleanup_fails:
                                raise PermissionError("Simulierter Bereinigungsfehler")
                        return unlink(path, *args, **kwargs)

                    with patch.object(Path, "unlink", pause_cleanup):
                        try:
                            bench.reset(self.snapshot(bench)["ticket"], True)
                            self.assertTrue(cleaning.wait(TIMEOUT), bus.trace)
                            self.assertFalse(marker.exists())
                            self.assertTrue(pending.is_file())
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
        status = {"busy": "idle", "locked": False, "ticket": "test"}
        bench.state.return_value = status
        response = MemoryHandler(bench, "/api/live")
        self.assertEqual(response.status, 200)
        self.assertEqual(response.body, {**status, "access": LEAD_ACCESS})
        self.assertNotIn("access", status)
        bench.state.assert_called_once_with()

        for path, body in (
            ("/api/live/reset", {"ticket": "test", "confirmed": True}),
            ("/api/live/program", {"source": PROGRAM, "ticket": "test", "confirmed": True}),
        ):
            with self.subTest(path=path):
                response = MemoryHandler(bench, path, body)
                self.assertEqual(response.status, 202)
                self.assertEqual(response.body, {"accepted": True})
        bench.reset.assert_called_once_with("test", True)
        bench.program.assert_called_once_with(PROGRAM, "test", True)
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
