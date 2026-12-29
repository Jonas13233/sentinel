"""Deterministische Tests des reinen PID-Rechenblocks ohne Runtime oder Uhr."""

import unittest

from sentinel.languages.st_pid import PIDState, advance


MS = 1_000_000
UNIT = 1_000_000  # Eine ganze Stellgrößeneinheit in interner Auflösung.


def scan(state, now_ns, *, en=True, pv=0, pv_valid=True, sp=0, kp=0, ki=0,
         kd=0, ts_ms=100, maximum=1000):
    return advance(state, en=en, pv=pv, pv_valid=pv_valid, sp=sp, kp=kp, ki=ki,
                   kd=kd, ts_ms=ts_ms, maximum=maximum, now_ns=now_ns)


class PIDMathTest(unittest.TestCase):
    def assert_state(self, state, *, out=0, error=0, valid=False, limit=False,
                     fault=False, armed=False, integral=0):
        for name, expected in dict(out=out, error=error, valid=valid, limit=limit,
                                   fault=fault, armed=armed, integral=integral).items():
            actual = getattr(state, name)
            self.assertIs(type(actual), type(expected), name)
            self.assertEqual(actual, expected, name)

    def assert_active(self, state, out, error, *, integral=0, limit=False):
        self.assert_state(state, out=out, error=error, valid=True, limit=limit,
                          armed=True, integral=integral)

    def test_cold_start_requires_low_scan_even_with_valid_measurement(self):
        cold = PIDState()
        self.assert_state(cold)
        state = scan(cold, 0, pv_valid=False, sp=100, kp=1000)
        self.assert_state(state)  # Keine Störung ohne vorherige Scharfschaltung.
        state = scan(state, 10**18, pv=90, sp=100, kp=1000)
        self.assert_state(state)
        state = scan(state, 10**18, en=False, pv_valid=False, sp=100, kp=1000)
        self.assert_state(state, armed=True)
        state = scan(state, 10**18 + 1, pv=90, sp=100, kp=1000)
        self.assert_active(state, 10, 10)
        self.assert_state(cold)

    def test_immutable_state_can_be_used_for_independent_transitions(self):
        params = dict(sp=100, kp=1000, ki=1000, kd=100)
        armed = scan(PIDState(), 0, en=False, **params)
        first = scan(armed, 1, pv=90, **params)
        with self.assertRaises(AttributeError):
            first.out = 123
        left = scan(first, 1 + 100 * MS, pv=88, **params)
        right = scan(first, 1 + 100 * MS, pv=95, **params)
        self.assert_active(left, 15, 12, integral=1_200_000)
        self.assert_active(right, 1, 5, integral=500_000)
        self.assert_active(first, 10, 10)
        self.assert_state(armed, armed=True)

    def test_first_step_only_p_rounding_and_exact_output_bounds(self):
        for error, kp, maximum, out, limit in (
            (1, 499, 10, 0, False),
            (1, 500, 10, 1, False),  # Exakt halbe Einheit, aufwärts.
            (1, 501, 10, 1, False),
            (7, 750, 10, 5, False),
            (-1, 1, 10, 0, True),  # Auch -0,001 ist eine Begrenzung.
            (0, 1000, 10, 0, False),
            (1, 999, 1, 1, False),  # Gerundet MAX, aber nicht begrenzt.
            (1, 1000, 1, 1, False),
            (1, 1001, 1, 1, True),
        ):
            with self.subTest(error=error, kp=kp, maximum=maximum):
                params = dict(sp=100 + error, kp=kp, ki=65535, kd=65535,
                              ts_ms=10, maximum=maximum)
                state = scan(PIDState(), 0, en=False, **params)
                state = scan(state, 0, pv=100, **params)
                self.assert_active(state, out, error, limit=limit)

    def test_i_only_accumulates_fractionally_and_clamps_at_zero(self):
        params = dict(sp=100, ki=500)
        state = scan(PIDState(), 0, en=False, **params)
        for step, (pv, out, error, integral) in enumerate((
            (95, 0, 5, 0),
            (95, 0, 5, 250_000),
            (95, 1, 5, 500_000),
            (100, 1, 0, 500_000),
            (103, 0, -3, 350_000),
            (65535, 0, -65435, 0),
        )):
            with self.subTest(step=step):
                state = scan(state, step * 100 * MS, pv=pv, **params)
                self.assert_active(state, out, error, integral=integral)

    def test_i_candidate_is_clamped_before_testing_for_windup(self):
        params = dict(sp=100, ki=10000, maximum=2)
        state = scan(PIDState(), 0, en=False, **params)
        state = scan(state, 0, pv=95, **params)
        self.assert_active(state, 0, 5)
        # 5 Einheiten Integralschritt werden auf MAX geklemmt; MAX selbst ist zulässig.
        state = scan(state, 100 * MS, pv=95, **params)
        self.assert_active(state, 2, 5, integral=2 * UNIT)
        state = scan(state, 200 * MS, pv=101, **params)
        self.assert_active(state, 1, -1, integral=UNIT)

    def test_d_only_uses_change_in_measurement_and_not_its_level(self):
        params = dict(sp=100, kd=50)
        state = scan(PIDState(), 0, en=False, **params)
        for step, (pv, out, error, limit) in enumerate((
            (100, 0, 0, False),
            (97, 2, 3, False),  # D = +1,5 Einheiten.
            (96, 1, 4, False),
            (98, 0, 2, True),
            (98, 0, 2, False),
        )):
            with self.subTest(step=step):
                state = scan(state, step * 100 * MS, pv=pv, **params)
                self.assert_active(state, out, error, limit=limit)

    def test_negative_d_truncates_towards_zero_before_final_rounding(self):
        params = dict(sp=100, kp=576, ki=71, kd=1, ts_ms=13)
        state = scan(PIDState(), 0, en=False, **params)
        state = scan(state, 0, pv=98, **params)
        self.assert_active(state, 1, 2)
        # P 576000 + I 923 + D (-76923) = 500000. Bodenrundung von D
        # ergäbe 499999 und damit fälschlich OUT=0.
        state = scan(state, 13 * MS, pv=99, **params)
        self.assert_active(state, 1, 1, integral=923)

    def test_anti_windup_at_upper_limit_and_recovery(self):
        params = dict(sp=100, kp=1000, ki=1000, maximum=20)
        state = scan(PIDState(), 0, en=False, **params)
        for at_ms, pv, out, error, integral, limit in (
            (0,   90, 10, 10, 0,         False),
            (100, 90, 11, 10, 1_000_000, False),
            (200, 82, 19, 18, 1_000_000, False),  # Kandidat 20,8 wird verworfen.
            (300, 80, 20, 20, 1_000_000, True),   # Verwendete Summe ist 21.
            (350, 98, 20, 20, 1_000_000, True),   # Vor Fälligkeit auch LIMIT halten.
            (400, 81, 20, 19, 1_000_000, False),  # Verwendete Summe ist exakt MAX.
            (500, 98,  3,  2, 1_200_000, False),
        ):
            with self.subTest(at_ms=at_ms):
                state = scan(state, at_ms * MS, pv=pv, **params)
                self.assert_active(state, out, error, integral=integral, limit=limit)

    def test_anti_windup_at_lower_limit_and_recovery(self):
        params = dict(sp=100, kp=1000, ki=1000, maximum=20)
        state = scan(PIDState(), 0, en=False, **params)
        for step, (pv, out, error, integral, limit) in enumerate((
            (89, 11, 11, 0,         False),
            (89, 12, 11, 1_100_000, False),
            (101, 0, -1, 1_000_000, False),  # Kandidat mit Summe 0 wird übernommen.
            (101, 0, -1, 1_000_000, False),  # Kandidat ergäbe -0,1; alte Summe 0.
            (102, 0, -2, 1_000_000, True),
            (99,  2,  1, 1_100_000, False),
        )):
            with self.subTest(step=step):
                state = scan(state, step * 100 * MS, pv=pv, **params)
                self.assert_active(state, out, error, integral=integral, limit=limit)

    def test_integral_updates_during_saturation_if_error_points_inward(self):
        params = dict(sp=100, ki=1000, kd=100, maximum=10)
        state = scan(PIDState(), 0, en=False, **params)
        for step, (pv, out, error, integral, limit) in enumerate((
            (90,   0,  10, 0,         False),
            (90,   1,  10, 1_000_000, False),
            (95,   0,   5, 1_500_000, True),   # D = -5, I steigt trotz Untergrenze.
            (130,  0, -30, 1_500_000, True),
            (105, 10,  -5, 1_000_000, True),   # D = +25, I sinkt trotz Obergrenze.
            (105,  1,  -5,   500_000, False),
        )):
            with self.subTest(step=step):
                state = scan(state, step * 100 * MS, pv=pv, **params)
                self.assert_active(state, out, error, integral=integral, limit=limit)

    def test_maximum_pin_values_and_long_step_saturate_and_recover(self):
        params = dict(sp=65535, kp=65535, ki=65535, kd=65535, ts_ms=60000,
                      maximum=65535)
        state = scan(PIDState(), 0, en=False, **params)
        state = scan(state, 0, **params)
        self.assert_active(state, 65535, 65535, limit=True)
        state = scan(state, 60000 * MS, **params)
        self.assert_active(state, 65535, 65535, limit=True)
        state = scan(state, 120000 * MS, pv=65535, **params)
        self.assert_active(state, 0, 0, limit=True)
        state = scan(state, 180000 * MS, pv=65535, **params)
        self.assert_active(state, 0, 0)

    def test_irregular_scans_hold_then_use_one_fixed_step_at_real_scan_time(self):
        params = dict(sp=100, kp=1000, ki=1000, kd=100)
        start = 10**18 + 123_457
        state = scan(PIDState(), 0, en=False, **params)
        state = scan(state, start, pv=90, **params)
        self.assert_active(state, 10, 10)  # Keine Frist vor der ersten Rechnung.
        state = scan(state, start + 100 * MS - 1, pv=96, **params)
        self.assert_active(state, 10, 10)
        state = scan(state, start + 100 * MS, pv=92, **params)
        self.assert_active(state, 7, 8, integral=800_000)  # D = -2, nicht +4.

        late = start + 337 * MS
        state = scan(state, late, pv=89, **params)
        self.assert_active(state, 16, 11, integral=1_900_000)  # Ein 100-ms-Schritt.
        state = scan(state, late + 100 * MS - 1, pv=1000, **params)
        self.assert_active(state, 16, 11, integral=1_900_000)  # Neue Frist ab late.

        last = late + 300 * MS
        state = scan(state, last, pv=90, **params)
        self.assert_active(state, 12, 10, integral=2_900_000)  # Genau 3*TS zulässig.
        state = scan(state, last + 300 * MS + 1, pv=90, **params)
        self.assert_state(state, fault=True)
        state = scan(state, last + 301 * MS, pv=90, **params)
        self.assert_state(state, fault=True)
        state = scan(state, last + 302 * MS, en=False, **params)
        self.assert_state(state, armed=True)
        state = scan(state, last + 303 * MS, pv=93, **params)
        self.assert_active(state, 7, 7)

    def test_invalid_sample_faults_even_before_first_step_or_before_due(self):
        params = dict(sp=100, kp=1000, ki=1000, kd=100)
        state = scan(PIDState(), 0, en=False, **params)
        state = scan(state, 1, pv=90, pv_valid=False, **params)
        self.assert_state(state, fault=True)
        state = scan(state, 2, pv=90, **params)
        self.assert_state(state, fault=True)
        state = scan(state, 3, en=False, pv_valid=False, **params)
        self.assert_state(state, armed=True)
        state = scan(state, 4, pv=90, **params)
        self.assert_active(state, 10, 10)
        due = 4 + 100 * MS
        state = scan(state, due, pv=90, **params)
        self.assert_active(state, 11, 10, integral=UNIT)
        state = scan(state, due + 1, pv=90, pv_valid=False, **params)
        self.assert_state(state, fault=True)
        state = scan(state, due + 2, pv=94, **params)
        self.assert_state(state, fault=True)
        state = scan(state, due + 3, en=False, pv_valid=False, **params)
        self.assert_state(state, armed=True)
        state = scan(state, due + 4, pv=94, **params)
        self.assert_active(state, 6, 6)  # Weder alter I-Anteil noch D beim Wiederanlauf.

    def test_disabled_scan_clears_an_active_controller_even_if_stale_and_invalid(self):
        params = dict(sp=100, kp=1000, ki=1000, kd=100)
        state = scan(PIDState(), 0, en=False, **params)
        state = scan(state, 0, pv=90, **params)
        state = scan(state, 100 * MS, pv=90, **params)
        self.assert_active(state, 11, 10, integral=UNIT)
        state = scan(state, 500 * MS, en=False, pv_valid=False, **params)
        self.assert_state(state, armed=True)
        state = scan(state, 500 * MS, pv=91, **params)
        self.assert_active(state, 9, 9)
        state = scan(state, 600 * MS, pv=92, **params)
        self.assert_active(state, 8, 8, integral=800_000)

    def test_closed_loop_with_synthetic_first_order_model(self):
        # Reines Zahlenmodell: Die nächste Probe ist floor((PV + OUT) / 2).
        params = dict(sp=12, kp=1000, ki=1000, kd=250, ts_ms=1000, maximum=20)
        state = scan(PIDState(), 0, en=False, **params)
        pv = 0
        for step, (expected_pv, out, error, i_units) in enumerate((
            (0,  12, 12,  0),
            (6,  11,  6,  6),
            (8,  14,  4, 10),
            (11, 11,  1, 11),
            (11, 13,  1, 12),
            (12, 12,  0, 12),
            (12, 12,  0, 12),
            (12, 12,  0, 12),
        )):
            with self.subTest(step=step):
                self.assertEqual(pv, expected_pv)
                state = scan(state, step * 1000 * MS, pv=pv, **params)
                self.assert_active(state, out, error, integral=i_units * UNIT)
                pv = (pv + state.out) // 2
        self.assertEqual(pv, 12)


if __name__ == "__main__":
    unittest.main()
