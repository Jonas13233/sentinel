"""Offline-Vertragstests für den AlarmStore mit virtueller UTC-Uhr."""

import json
import unittest
from itertools import count
from unittest.mock import Mock

from sentinel.monitoring.alarm_store import AlarmStore


START_UTC = 1798000000123
MAX_UTC_MS = 253402300799999
MAX_SAFE_INTEGER = (1 << 53) - 1


def alarm(seq, *, raised, cleared=None, ack=None, active=True, acknowledged=False):
    return {
        "seq": seq, "kind": "SCAN_ERROR", "active": active,
        "acknowledged": acknowledged, "raised_ms": raised,
        "cleared_ms": cleared, "ack_ms": ack,
    }


class AlarmStoreTest(unittest.TestCase):
    def setUp(self):
        self.clock = Mock(side_effect=count(START_UTC))
        self.store = AlarmStore(clock_ms=self.clock)

    def assert_snapshot(self, revision, alarms, *, discarded=0):
        snapshot = self.store.snapshot()
        self.assertIs(type(snapshot), dict)
        project_id = snapshot["project_id"]
        self.assertIs(type(project_id), str)
        self.assertRegex(project_id, r"\A[0-9a-f]{32}\Z")
        self.assertEqual(snapshot, {
            "version": 1, "project_id": project_id, "capacity": 32,
            "discarded": discarded, "revision": revision, "alarms": alarms,
        })
        for value in (snapshot["version"], snapshot["capacity"], snapshot["discarded"],
                      snapshot["revision"], self.store.revision):
            self.assertIs(type(value), int)
            self.assertGreaterEqual(value, 0)
            self.assertLessEqual(value, MAX_SAFE_INTEGER)
        self.assertEqual(self.store.revision, revision)
        self.assertIs(type(snapshot["alarms"]), list)
        for row in snapshot["alarms"]:
            self.assertIs(type(row), dict)
            self.assertIs(type(row["seq"]), int)
            self.assertGreaterEqual(row["seq"], 1)
            self.assertLessEqual(row["seq"], MAX_SAFE_INTEGER)
            self.assertIs(type(row["active"]), bool)
            self.assertIs(type(row["acknowledged"]), bool)
            for field in ("raised_ms", "cleared_ms", "ack_ms"):
                if row[field] is not None:
                    self.assertIs(type(row[field]), int, field)
        self.assertEqual(json.loads(json.dumps(snapshot, allow_nan=False)), snapshot)
        return snapshot

    def test_initial_state_and_reading_do_not_sample_clock(self):
        initial = self.assert_snapshot(0, [])
        other = AlarmStore(clock_ms=self.clock)
        other_id = other.snapshot()["project_id"]
        self.assertRegex(other_id, r"\A[0-9a-f]{32}\Z")
        self.assertNotEqual(other_id, initial["project_id"])
        self.assertEqual(self.store.snapshot(), initial)
        self.assertEqual(self.store.revision, 0)
        self.clock.assert_not_called()

    def test_stop_failure_persists_until_successful_run_and_recurs_with_new_id(self):
        original_id = self.assert_snapshot(0, [])["project_id"]
        self.store.tick(failed=False, running=False)
        self.store.tick(failed=False, running=True)
        self.assert_snapshot(0, [])
        self.clock.assert_not_called()

        self.store.tick(failed=True, running=False)  # STOP → STOP mit Scanfehler
        first = alarm(1, raised=START_UTC)
        self.assert_snapshot(1, [first])
        for failed, running in ((True, False), (False, False), (False, False), (True, False)):
            with self.subTest(failed=failed, running=running):
                self.store.tick(failed=failed, running=running)
                self.assert_snapshot(1, [first])
        self.assertEqual(self.clock.call_count, 1)

        self.store.tick(failed=False, running=True)
        first = alarm(1, raised=START_UTC, cleared=START_UTC + 1, active=False)
        self.assert_snapshot(2, [first])
        self.store.tick(failed=False, running=True)
        self.assert_snapshot(2, [first])

        self.store.tick(failed=True, running=False)
        snapshot = self.assert_snapshot(3, [first, alarm(2, raised=START_UTC + 2)])
        self.assertEqual(snapshot["project_id"], original_id)
        self.assertEqual(self.clock.call_count, 3)

    def test_ack_before_and_after_recovery_and_repeated_ack_are_independent(self):
        self.assertIs(self.store.acknowledge(1), False)
        self.clock.assert_not_called()
        self.store.tick(failed=True, running=False)
        self.assertIs(self.store.acknowledge(1), True)
        first = alarm(1, raised=START_UTC, ack=START_UTC + 1, acknowledged=True)
        self.assert_snapshot(2, [first])
        self.assertIs(self.store.acknowledge(1), True)
        self.assertIs(self.store.acknowledge(2), False)
        self.assert_snapshot(2, [first])
        self.assertEqual(self.clock.call_count, 2)

        self.store.tick(failed=True, running=False)
        self.assert_snapshot(2, [first])
        self.store.tick(failed=False, running=True)
        first = dict(first, active=False, cleared_ms=START_UTC + 2)
        self.assert_snapshot(3, [first])

        self.store.tick(failed=True, running=False)
        self.store.tick(failed=False, running=True)
        second = alarm(2, raised=START_UTC + 3, cleared=START_UTC + 4, active=False)
        self.assert_snapshot(5, [first, second])
        self.store.tick(failed=True, running=False)
        third = alarm(3, raised=START_UTC + 5)
        self.assert_snapshot(6, [first, second, third])
        self.assertIs(self.store.acknowledge(2), True)
        second = dict(second, acknowledged=True, ack_ms=START_UTC + 6)
        self.assert_snapshot(7, [first, second, third])
        self.assertIs(self.store.acknowledge(2), True)
        self.assertIs(self.store.acknowledge(1), True)
        self.assert_snapshot(7, [first, second, third])
        self.assertEqual(self.clock.call_count, 7)

    def test_capacity_32_discards_oldest_and_counts_each_eviction(self):
        self.clock.side_effect = None
        self.clock.return_value = START_UTC
        expected = []
        for seq in range(1, 33):
            self.store.tick(failed=True, running=False)
            if seq == 1:
                self.assertIs(self.store.acknowledge(seq), True)
            self.store.tick(failed=False, running=True)
            expected.append(alarm(seq, raised=START_UTC, cleared=START_UTC, active=False,
                                  ack=START_UTC if seq == 1 else None, acknowledged=seq == 1))
        self.assert_snapshot(65, expected)

        self.store.tick(failed=True, running=False)
        self.assert_snapshot(66, expected[1:] + [alarm(33, raised=START_UTC)], discarded=1)
        self.assertIs(self.store.acknowledge(1), False)
        self.assertEqual(self.clock.call_count, 66)
        self.store.tick(failed=False, running=True)
        self.store.tick(failed=True, running=False)
        self.assert_snapshot(68, expected[2:] + [
            alarm(33, raised=START_UTC, cleared=START_UTC, active=False),
            alarm(34, raised=START_UTC),
        ], discarded=2)
        self.assertEqual(self.clock.call_count, 68)

    def test_invalid_or_missing_utc_becomes_null_for_each_transition(self):
        for value in (None, OSError("virtuelle Uhr ausgefallen"), True, -1,
                      MAX_UTC_MS + 1, 1.5, "123", float("nan"), 0, MAX_UTC_MS):
            with self.subTest(value=value):
                self.clock = Mock(side_effect=[value] * 3)
                self.store = AlarmStore(clock_ms=self.clock)
                stamp = value if type(value) is int and 0 <= value <= MAX_UTC_MS else None
                self.store.tick(failed=True, running=False)
                self.assert_snapshot(1, [alarm(1, raised=stamp)])
                self.assertIs(self.store.acknowledge(1), True)
                self.assert_snapshot(2, [alarm(1, raised=stamp, ack=stamp, acknowledged=True)])
                self.store.tick(failed=False, running=True)
                self.assert_snapshot(3, [alarm(1, raised=stamp, ack=stamp, cleared=stamp,
                                               active=False, acknowledged=True)])
                self.assertIs(self.store.acknowledge(1), True)
                self.assert_snapshot(3, [alarm(1, raised=stamp, ack=stamp, cleared=stamp,
                                               active=False, acknowledged=True)])
                self.assertEqual(self.clock.call_count, 3)

    def test_decreasing_utc_does_not_change_alarm_order(self):
        self.clock.side_effect = [MAX_UTC_MS, 900, 0, 0]
        self.store.tick(failed=True, running=False)
        self.store.tick(failed=False, running=True)
        self.store.tick(failed=True, running=False)
        self.assertIs(self.store.acknowledge(2), True)
        self.assert_snapshot(4, [
            alarm(1, raised=MAX_UTC_MS, cleared=900, active=False),
            alarm(2, raised=0, ack=0, acknowledged=True),
        ])
        self.assertEqual(self.clock.call_count, 4)

    def test_snapshots_are_detached_in_both_directions_and_do_not_sample_clock(self):
        self.store.tick(failed=True, running=False)
        original_alarm = alarm(1, raised=START_UTC)
        before = self.assert_snapshot(1, [original_alarm])
        edited = self.store.snapshot()
        self.assertIsNot(edited, before)
        self.assertIsNot(edited["alarms"], before["alarms"])
        self.assertIsNot(edited["alarms"][0], before["alarms"][0])
        edited["alarms"][0].update(seq=99, active=False, kind="FOREIGN")
        edited["alarms"].clear()
        edited.update(project_id="foreign", revision=999, discarded=999)
        self.assertEqual(self.assert_snapshot(1, [original_alarm]), before)
        self.assertEqual(self.clock.call_count, 1)

        self.assertIs(self.store.acknowledge(1), True)
        self.store.tick(failed=False, running=True)
        self.assert_snapshot(3, [dict(original_alarm, active=False, acknowledged=True,
                                      ack_ms=START_UTC + 1, cleared_ms=START_UTC + 2)])
        self.assertEqual(before["revision"], 1)
        self.assertEqual(before["alarms"], [original_alarm])
        self.assertEqual(self.clock.call_count, 3)


if __name__ == "__main__":
    unittest.main()
