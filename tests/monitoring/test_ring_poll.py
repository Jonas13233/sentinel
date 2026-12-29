"""Volle Simulatorringe, angehaltene Aufbereitung und HMI-Angebote – nur Speicher-HTTP."""

import json
from threading import Event, Thread
from unittest import TestCase
from unittest.mock import patch

import server
from tests.monitoring import test_trace
from sentinel.monitoring.alarm_store import AlarmStore
from sentinel.monitoring.event_store import EventStore, EventWindow
from sentinel.projects.project_store import project_of
from tests.services.test_hmi_service import ack, change, request, station


def fill(target):
    target.local_alarms = True
    target.events = EventStore(clock_ms=lambda: 0)
    target.alarms = AlarmStore(clock_ms=lambda: 0)
    for _ in range(70):
        target.events.mode_change("STOP", "RUN")
        target.events.tick("RUN", "STOP", True, "INPUT")
        target.alarms.tick(failed=False, running=True)
        target.alarms.tick(failed=True, running=False)


class Engineering(TestCase):
    def setUp(self):
        self.http = test_trace.SimulatorTraceTest()
        self.http.setUp()
        self.s = self.http.server
        fill(self.s)

    def paused(self, history, operation, *, damaged=False):
        owner, method = (EventWindow, "snapshot") if history else (server, "_validate_alarms")
        path = "/api/events" if history else "/api/state"
        original = getattr(owner, method)
        entered, release = Event(), Event()
        result = []

        def intercept(value):
            if not entered.is_set():
                entered.set()
                if not release.wait(3):
                    raise AssertionError("Aufbereitung blockiert")
                if damaged:
                    raise ValueError("Interner Defekt")
            return original(value)

        with patch.object(owner, method, intercept):
            reader = Thread(target=lambda: result.append(self.http.request_bytes(path)), daemon=True)
            reader.start()
            try:
                self.assertTrue(entered.wait(3))
                self.assertFalse(self.s.lock.locked())
                operation()
            finally:
                release.set()
                reader.join(3)
                self.assertFalse(reader.is_alive())
        (status, headers, body), = result
        self.assertEqual(int(headers["Content-Length"]), len(body))
        return status, headers, json.loads(body)

    def replace(self):
        old = project_of(self.s.runtime)
        with patch("server.save_project"):
            self.http.api("/api/project", data={**old, "expected": old})

    def test_full_history_survives_stop_eviction_and_identical_project_replacement(self):
        core = self.s.runtime
        core.set_mode("RUN")
        core.scan({0: 0, 5: 32768, 125: 0}, now_ns=0)
        self.s.events.mode_change("STOP", "RUN")
        before = self.s.events.snapshot()
        self.assertEqual((len(before["events"]), before["discarded"]), (128, 83))

        def stop():
            self.assertEqual(core.station_words()[1][2], 32768)
            stopped = self.http.api("/api/mode", data={"mode": "STOP"})
            self.assertEqual(stopped["stations"][1]["outputs"], 0)
            self.assertEqual(self.s.events.snapshot()["discarded"], 84)
            self.replace()

        code, headers, history = self.paused(True, stop)
        self.assertEqual((code, history), (200, before))
        self.assertNotIn("X-Sentinel-Event-Project", headers)
        current = self.http.api("/api/events")
        self.assertEqual(current["events"], [])
        self.assertNotEqual(current["project_id"], history["project_id"])

    def test_alarm_projection_does_not_block_stop_and_restart(self):
        core = self.s.runtime
        core.set_mode("RUN")
        core.scan({0: 0, 5: 32768, 125: 0}, now_ns=0)

        def restart():
            stopped = self.http.api("/api/mode", data={"mode": "STOP"})
            self.assertEqual(stopped["stations"][1]["outputs"], 0)
            self.http.api("/api/mode", data={"mode": "RUN"})

        code, headers, body = self.paused(False, restart)
        self.assertEqual(code, 409)
        self.assertEqual(set(body), {"error"})
        self.assertNotIn("X-Sentinel-Event-Project", headers)

    def test_engineering_snapshot_not_mixed_with_ack_or_eviction(self):
        before = self.s.alarms.snapshot()

        def advance():
            self.http.api("/api/alarms/ack", data={"project_id": before["project_id"], "seq": 39},
                          headers={"Origin": "http://127.0.0.1:8080"})
            with self.s.lock:
                self.s.alarms.tick(failed=False, running=True)
                self.s.alarms.tick(failed=True, running=False)

        code, headers, body = self.paused(False, advance)
        self.assertEqual((code, body["alarm_status"]), (200, before))
        self.assertEqual(headers["X-Sentinel-Event-Project"], self.s.events.project_id)
        now = self.http.api("/api/state")["alarm_status"]
        self.assertEqual((now["revision"], now["discarded"]), (142, 39))

    def test_late_fault_does_not_disable_either_new_ring(self):
        for history in (True, False):
            fill(self.s)
            code, _, body = self.paused(history, self.replace, damaged=True)
            self.assertEqual(code, 503 if history else 409)
            self.assertEqual(set(body), {"error"})
            self.assertNotIn("Interner Defekt", body["error"])
            self.assertEqual(self.http.api("/api/events")["events"], [])
            self.assertEqual(self.http.api("/api/state")["alarm_status"]["alarms"], [])

    def test_invalid_duplicate_transition_and_unreadable_store(self):
        events = self.s.events = EventStore()
        events.mode_change("STOP", "RUN")
        events.mode_change("RUN", "STOP")
        ring = events._events
        ring[1] = (*ring[1][:2], *ring[0][2:])
        self.http.api("/api/events", status=503)
        self.assertTrue(events._broken)
        self.s.events = object()
        self.http.api("/api/events", status=503)
        self.assertEqual(self.http.api("/api/mode", data={"mode": "STOP"})["mode"], "STOP")

    def test_encoding_error_does_not_break_history(self):
        before = self.s.events.snapshot()
        with patch("server.json.dumps", side_effect=ValueError) as encode:
            self.http.api("/api/events", status=503)
        encode.assert_called_once()
        self.assertEqual(self.http.api("/api/events"), before)


class Operator(TestCase):
    def setUp(self):
        self.s = station()
        self.s.watch.clock = lambda: self.s.watch.last
        fill(self.s)

    def test_alarm_binding_is_immutable_across_ack_clear_and_overflow(self):
        store = self.s.alarms
        rows = store.binding()
        snapshot = store.snapshot()
        args = (rows, snapshot["project_id"], snapshot["revision"])
        self.assertTrue(store.matches(*args))
        with self.assertRaises(TypeError):
            rows[0]["acknowledged"] = True
        store.tick(failed=True, running=False)
        self.assertTrue(store.matches(*args))
        self.assertTrue(store.acknowledge(39))
        self.assertFalse(store.matches(*args))
        store.tick(failed=False, running=True)
        store.tick(failed=True, running=False)
        self.assertEqual(list(rows), snapshot["alarms"])
        self.assertEqual(store.binding()[0]["seq"], 40)

    def during_send(self, operation, who="Anna"):
        dumps = json.dumps
        seen = []

        def encode(body, **options):
            data = dumps(body, **options)
            if "access" in body and not seen:
                self.assertFalse(self.s.lock.locked())
                seen.append(body)
                operation()
            return data

        with patch("server.json.dumps", encode):
            status, body = request(self.s, who=who, wire=True)
        self.assertEqual(len(seen), 1)
        self.assertEqual(status, 409)
        self.assertEqual(set(body), {"error"})
        return seen[0]

    def test_ack_by_other_user_revokes_pending_response(self):
        def confirm():
            code, other = request(self.s, who="Carl", wire=True)
            self.assertEqual(code, 200)
            result, data = request(self.s, "ack", ack(other, 70), who="Carl", wire=True)
            self.assertEqual((result, data["revision"]), (200, 140))

        old = self.during_send(confirm)
        self.assertEqual(old["alarm_status"]["revision"], 139)
        self.assertFalse(self.s.offers)
        self.assertEqual(request(self.s, "ack", ack(old, 70))[0], 409)

    def test_newer_offer_remains_usable_even_without_alarms(self):
        self.s.local_alarms = False
        fresh = []
        old = self.during_send(lambda: fresh.append(request(self.s, wire=True)[1]))
        self.assertEqual(request(self.s, "input", change(old))[0], 409)
        self.assertEqual(request(self.s, "input", change(fresh[0]))[0], 200)

    def test_recovery_eviction_replacement_and_damage(self):
        def recover():
            self.s.alarms.tick(failed=False, running=True)

        def evict():
            recover()
            self.s.alarms.tick(failed=True, running=False)

        def malformed():
            rows = self.s.alarms.binding()
            self.s.alarms._alarms = rows[:-1] + (dict(rows[-1], active=1),)

        for action in (recover, evict, lambda: fill(self.s), lambda: setattr(self.s.alarms, "_alarms", ()),
                       malformed,
                       lambda: setattr(self.s, "local_alarms", False)):
            fill(self.s)
            with self.subTest(action=action):
                self.during_send(action, "Carl")
                self.assertFalse(self.s.offers)
        self.assertEqual(request(self.s, "stop", {}, who="Unbekannt", wire=True), (200, {"mode": "STOP"}))

    def test_recipe_withdrawal_and_exact_offer_lifetime(self):
        self.s.local_recipes = True
        self.during_send(lambda: setattr(self.s, "local_recipes", False))
        for age, expected in ((1499999999, 200), (1500000000, 409), (-1, 409)):
            with patch("hmi_service.time.monotonic_ns", side_effect=[100, 100 + age]):
                self.assertEqual(request(self.s, wire=True)[0], expected)
        self.assertFalse(self.s.offers)

    def test_alarm_check_failure_and_json_error_withdraw_only_own_offer(self):
        self.assertEqual(request(self.s, who="Ben", wire=True)[0], 200)
        with patch.object(self.s.alarms, "matches", side_effect=ValueError):
            self.during_send(lambda: None)
        self.assertIsNone(self.s.alarms)
        with patch("server.json.dumps", side_effect=ValueError) as encode:
            status, body = request(self.s, wire=True)
        self.assertEqual((status, set(body)), (503, {"error"}))
        encode.assert_called_once()
        self.assertEqual(list(self.s.offers), ["Ben"])
