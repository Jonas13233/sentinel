import unittest

from sentinel.monitoring.input_report import report


class InputReportTests(unittest.TestCase):
    def test_hex_timing_and_both_directions_including_bit_31(self):
        start = 10**30  # Nur Zeitdifferenzen dürfen in Gleitkommazahlen umgewandelt werden.
        self.assertEqual(
            report((
                (start, 0x80000000),
                (start + 10_000_000, 1),
                (start + 25_000_000, 1),
                (start + 60_000_000, 0x80000000),
            )),
            (
                "Eingangsbilder: 4; erstes: 0x80000000; letztes: 0x80000000",
                "Bildabstände (Min/Mittel/Max): 10,000000 / 20,000000 / 35,000000 ms",
                "Beobachtete Bitwechsel: 4",
                "+10,000000 ms: S3.I0 0→1, S3.I31 1→0",
                "+60,000000 ms: S3.I0 1→0, S3.I31 0→1",
                "Geänderte Bits sind nur Kandidaten; keine physische Zuordnung "
                "und kein Nachweis einer Schalterbetätigung.",
            ),
        )

    def test_unchanged_maximum_word_and_minimum_interval(self):
        lines = report(((0, 0xFFFFFFFF), (1, 0xFFFFFFFF)))
        self.assertEqual(lines[:3], (
            "Eingangsbilder: 2; erstes: 0xFFFFFFFF; letztes: 0xFFFFFFFF",
            "Bildabstände (Min/Mittel/Max): 0,000001 / 0,000001 / 0,000001 ms",
            "Beobachtete Bitwechsel: 0",
        ))
        self.assertEqual(len(lines), 4)

    def test_single_change_is_only_a_candidate_at_largest_allowed_gap(self):
        lines = report(((0, 0), (299_999_999, 512)))
        self.assertEqual(lines[2:4], (
            "Beobachtete Bitwechsel: 1",
            "+299,999999 ms: S3.I9 0→1",
        ))
        self.assertIn("nur Kandidaten", lines[-1])
        self.assertIn("kein Nachweis einer Schalterbetätigung", lines[-1])

    def test_sample_count_bounds(self):
        samples = tuple((index, 0) for index in range(257))
        self.assertTrue(report(samples[:256])[0].startswith("Eingangsbilder: 256;"))
        for invalid in ((), samples[:1], samples):
            with self.subTest(count=len(invalid)), self.assertRaises(ValueError):
                report(invalid)

    def test_exclusive_duration_limit_even_with_valid_gaps(self):
        prefix = tuple((index * 250_000_000, 0) for index in range(40))
        report(prefix + ((9_999_999_999, 0),))
        for time_ns in (10_000_000_000, 10_000_000_001):
            with self.subTest(time_ns=time_ns), self.assertRaises(ValueError):
                report(prefix + ((time_ns, 0),))

    def test_invalid_times_and_words(self):
        for sample in (
            (-1, 0), (False, 0), (0.0, 0), (0, False), (0, 0.0),
            (0, -1), (0, 0x100000000),
        ):
            with self.subTest(sample=sample), self.assertRaises(ValueError):
                report((sample, (2, 0)))

        for time_ns in (1, 0, 300_000_001, 300_000_002):
            with self.subTest(time_ns=time_ns), self.assertRaises(ValueError):
                report(((1, 0), (time_ns, 0)))

    def test_exact_tuple_and_int_types(self):
        class TupleSubclass(tuple):
            pass

        class IntSubclass(int):
            pass

        valid = ((0, 0), (1, 0))
        for invalid in (
            None, list(valid), iter(valid), TupleSubclass(valid),
            (valid[0], [1, 0]), (valid[0], TupleSubclass(valid[1])),
            (valid[0], (1,)), (valid[0], (1, 0, 0)),
            (valid[0], (IntSubclass(1), 0)), (valid[0], (1, IntSubclass(0))),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                report(invalid)
