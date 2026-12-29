"""Deterministische Offline-Zeitspuren der Standard-FBs, ohne echte Uhr."""

import unittest
from dataclasses import FrozenInstanceError

from sentinel.languages.st_blocks import PINS, BlockState, advance


MS = 1_000_000


class StandardBlockTest(unittest.TestCase):
    def assert_trace(self, kind, scans):
        previous = BlockState()
        for now_ns, pins, expected in scans:
            with self.subTest(kind=kind, now_ns=now_ns, pins=pins):
                state = advance(kind, previous, pins, now_ns)
                self.assertIsNot(state, previous)
                self.assertIs(state.q, expected[0])
                self.assertIs(type(state.et), int)
                self.assertIs(type(state.cv), int)
                self.assertEqual((state.et, state.cv), expected[1:])
            previous = state

    def assert_timer_trace(self, kind, pt, scans):
        self.assert_trace(kind, (
            (now, {"PT": pt, "IN": high}, (q, et, 0))
            for now, high, q, et in scans
        ))

    def assert_counter_trace(self, kind, pv, scans):
        edge, control = ("CU", "R") if kind == "CTU" else ("CD", "LD")
        self.assert_trace(kind, (
            (now, {control: active, "PV": pv, edge: high}, (q, 0, cv))
            for now, (high, active, q, cv) in enumerate(scans)
        ))

    def test_pin_contract_and_immutable_independent_state(self):
        self.assertEqual(PINS, {
            "R_TRIG": {"CLK": "BOOL"},
            "F_TRIG": {"CLK": "BOOL"},
            "TON": {"IN": "BOOL", "PT": "TIME"},
            "TOF": {"IN": "BOOL", "PT": "TIME"},
            "TP": {"IN": "BOOL", "PT": "TIME"},
            "CTU": {"CU": "BOOL", "R": "BOOL", "PV": "INT"},
            "CTD": {"CD": "BOOL", "LD": "BOOL", "PV": "INT"},
        })
        initial = BlockState()
        self.assertEqual((initial.q, initial.et, initial.cv), (False, 0, 0))
        with self.assertRaises(FrozenInstanceError):
            initial.q = True
        pins = {"IN": True, "PT": 10}
        started = advance("TON", initial, pins, 0)
        self.assertTrue(advance("TON", started, pins, 10 * MS).q)
        self.assertFalse(advance("TON", started, pins, 9 * MS).q)
        self.assertFalse(advance("TON", initial, pins, 10 * MS).q)
        self.assertEqual(initial, BlockState())
        self.assertEqual(pins, {"IN": True, "PT": 10})

    def test_rising_and_falling_edges_are_single_scan(self):
        for kind, samples in (
            ("R_TRIG", ((True, True), (True, False), (False, False), (False, False),
                        (True, True), (False, False), (True, True), (True, False))),
            ("F_TRIG", ((False, False), (False, False), (True, False), (True, False),
                        (False, True), (False, False), (True, False), (False, True))),
        ):
            self.assert_trace(kind, (
                (now, {"CLK": high}, (q, 0, 0))
                for now, (high, q) in zip((0, 0, 1, 2, 500, 500, 10**15, 10**15), samples)
            ))

    def test_ton_irregular_scan_boundary_saturation_and_restart(self):
        start = 25 * MS + 800_000
        self.assert_timer_trace("TON", 10, (
            (0, False, False, 0),
            (0, True, False, 0),
            (7 * MS, True, False, 7),
            (8 * MS, False, False, 0),
            (start, True, False, 0),
            (start, True, False, 0),
            (start + 200_000, True, False, 0),  # Über der absoluten ms-Grenze.
            (start + 9 * MS + 999_999, True, False, 9),
            (start + 10 * MS, True, True, 10),
            (10**18, True, True, 10),
            (10**18, False, False, 0),
            (10**18, True, False, 0),
            (10**18 + 25 * MS, True, True, 10),
        ))

    def test_tof_reassertion_cancels_delay_and_fall_restarts_it(self):
        fall = 40 * MS + 500_000
        self.assert_timer_trace("TOF", 10, (
            (0, False, False, 0),
            (5 * MS, False, False, 0),
            (9 * MS, True, True, 0),
            (17 * MS, True, True, 0),
            (20 * MS, False, True, 0),
            (20 * MS, False, True, 0),
            (24 * MS, False, True, 4),
            (30 * MS - 1, True, True, 0),
            (fall, False, True, 0),
            (fall + 10 * MS - 1, False, True, 9),
            (fall + 10 * MS, False, False, 10),
            (10**18, False, False, 10),
            (10**18, True, True, 0),
            (10**18, False, True, 0),
            (10**18 + 500 * MS, False, False, 10),
        ))

    def test_tp_ignores_rising_edges_during_pulse_and_does_not_repeat_high(self):
        start = 2 * MS + 250_000
        self.assert_timer_trace("TP", 10, (
            (0, False, False, 0),
            (start, True, True, 0),
            (start + MS - 1, False, True, 0),
            (start + 3 * MS, False, True, 3),
            (start + 6 * MS, True, True, 6),
            (start + 10 * MS - 1, True, True, 9),
            (start + 10 * MS, True, False, 10),
            (10**18, True, False, 10),
            (10**18, False, False, 0),
            (10**18, True, True, 0),
            (10**18 + 3 * MS, False, True, 3),
            (10**18 + 10 * MS, False, False, 0),
            (10**18 + 10 * MS, True, True, 0),
        ))

    def test_tp_held_high_and_first_scan_after_deadline(self):
        self.assert_timer_trace("TP", 3, (
            (0, True, True, 0),
            (2 * MS, True, True, 2),
            (1000 * MS, True, False, 3),
            (1500 * MS, True, False, 3),
            (1500 * MS, False, False, 0),
            (1500 * MS, True, True, 0),
            (3000 * MS, False, False, 0),
            (3000 * MS, True, True, 0),
            (3001 * MS, False, True, 1),
            (3003 * MS, True, False, 3),  # Anstieg im Ablaufscan wird ignoriert.
            (3004 * MS, False, False, 0),
            (3004 * MS, True, True, 0),
        ))

    def test_timer_zero_preset(self):
        for kind, high_q in (("TON", True), ("TOF", True), ("TP", False)):
            self.assert_timer_trace(kind, 0, (
                (0, False, False, 0),
                (0, True, high_q, 0),
                (5 * MS, True, high_q, 0),
                (5 * MS, False, False, 0),
                (10**18, True, high_q, 0),
                (10**18, False, False, 0),
            ))

    def test_timer_max_preset_and_large_nanosecond_timestamp(self):
        start = 10**18 + 999_999
        pt = 86_400_000
        for kind, seed, high, before_q, at_q in (
            ("TON", False, True, False, True),
            ("TOF", True, False, True, False),
            ("TP", False, True, True, False),
        ):
            self.assert_timer_trace(kind, pt, (
                (start - 1, seed, seed, 0),
                (start, high, before_q, 0),
                (start + pt * MS - 1, high, before_q, pt - 1),
                (start + pt * MS, high, at_q, pt),
                (start + 100 * pt * MS, high, at_q, pt),
            ))

    def test_ctu_caps_at_pv_and_reset_consumes_edge(self):
        self.assert_counter_trace("CTU", 3, (
            (True, False, False, 1),  # Erster HIGH-Scan zählt.
            (True, False, False, 1),
            (False, False, False, 1),
            (True, True, False, 0),   # Reset hat Vorrang trotz steigender Flanke.
            (True, False, False, 0),  # Loslassen von R erzeugt keine Flanke.
            (False, True, False, 0),
            (True, False, False, 1),
            (False, False, False, 1),
            (True, False, False, 2),
            (False, False, False, 2),
            (True, False, True, 3),
            (False, False, True, 3),
            (True, False, True, 3),
            (True, True, False, 0),
        ))

    def test_ctd_caps_at_zero_and_load_consumes_edge(self):
        self.assert_counter_trace("CTD", 3, (
            (False, False, True, 0),
            (True, False, True, 0),
            (False, True, False, 3),
            (True, True, False, 3),
            (False, True, False, 3),
            (True, False, False, 2),
            (True, False, False, 2),
            (False, False, False, 2),
            (True, True, False, 3),   # LD hat Vorrang trotz steigender Flanke.
            (True, False, False, 3),  # Loslassen von LD zählt nicht.
            (False, False, False, 3),
            (True, False, False, 2),
            (False, False, False, 2),
            (True, False, False, 1),
            (False, False, False, 1),
            (True, False, True, 0),
            (False, False, True, 0),
            (True, False, True, 0),
            (True, True, False, 3),
        ))

    def test_counter_preset_limits(self):
        for kind in ("CTU", "CTD"):
            self.assert_counter_trace(kind, 0, (
                (True, False, True, 0),
                (False, False, True, 0),
                (True, True, True, 0),
                (True, False, True, 0),
            ))
        self.assert_counter_trace("CTD", 65_535, (
            (False, True, False, 65_535),
            (True, False, False, 65_534),
        ))
        self.assert_counter_trace("CTU", 65_535, (
            (True, False, False, 1),
            (False, False, False, 1),
            (True, False, False, 2),
        ))


if __name__ == "__main__":
    unittest.main()
