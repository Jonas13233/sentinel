"""Rust-Zuordnung am Originalkern mit kontrollierten Speicherbildern."""

from io import StringIO
import subprocess
import sys
import unittest
from unittest.mock import patch

import dp_profile
import mapped_cycle as ea
from runtime import ScanError
from sentinel.native import rust_mapped as native
from sentinel.native.rust_scan import LIBRARY, RustScan
from sentinel.projects import profile_memory as memory
from tests.projects.test_mapped_cycle import command, frame, pair
from tests.projects.test_st_cycle import END, Feed


class Binding(unittest.TestCase):
    def drive(self, *, files=None, first=None, changes=(), engine=None, enabled=True):
        files = files or pair("einschaltzeit")
        self.feed = Feed(files[0], changes)
        self.feed.lines = iter((command(files, 20, 4), frame() if first is None else first))
        self.out = StringIO()
        self.core = ea.decode_project(files[0].read_bytes())
        with (patch.object(memory, "monotonic_ns", lambda: self.feed.now),
              patch.object(ea, "decode_project", return_value=self.core)):
            ea.session(*files, self.feed, self.out, engine, rust_io=enabled)
        return self.out.getvalue()

    def failed(self, scans):
        self.assertNotIn("berechnet=", self.out.getvalue())
        self.assertNotIn(END, self.out.getvalue())
        self.assertEqual(self.core.mode, "STOP")
        self.assertIs(self.core._locals, self.core._local_initial)
        self.assertTrue(self.core.confirms_words(scans=scans))

    def test_old_library_or_incomplete_binding_never_falls_back(self):
        for fault in (OSError(), object()):
            with patch.object(native.ctypes, "CDLL", side_effect=[fault]) as load:
                with self.assertRaisesRegex(ValueError, "nicht verfügbar"):
                    self.drive()
                load.assert_called_once_with(str(LIBRARY))
            self.failed(0)
        for missing in (None, (), (callable, None)):
            with patch.object(native, "bind_routes", return_value=missing):
                with self.assertRaisesRegex(ScanError, "Kein Ersatzlauf"):
                    self.drive()
            self.failed(0)

    def test_legacy_and_invalid_file_do_not_load(self):
        with patch.object(native, "_load", side_effect=AssertionError):
            self.assertNotIn("Zuordnung Rust", self.drive(enabled=False))
            with self.assertRaises(ValueError):
                self.drive(files=(pair()[0], pair("einschaltzeit")[1]))

    def test_invalid_length_status_or_missing_zero_write(self):
        for result in (0, 2, True, 1, OSError()):
            with patch.object(native, "_load", return_value=lambda *a: result):
                with self.assertRaises(ScanError):
                    self.drive(first=frame(high=0))
            self.failed(0)

    def test_legacy_projection_cannot_start_late(self):
        project = ea._Route.project

        def delayed(route, words):
            self.feed.now += 20_000_000
            return project(route, words)

        with patch.object(ea._Route, "project", delayed), self.assertRaisesRegex(ScanError, "überschritten"):
            self.drive(enabled=False)
        self.failed(0)


@unittest.skipUnless(LIBRARY.is_file(), "Optionalen Rust-Kern zuerst bauen.")
class Projection(unittest.TestCase):
    drive = Binding.drive
    failed = Binding.failed

    def test_independent_selection_and_timer_edges(self):
        for name in ("zeitzaehler", "einschaltzeit", "impulszeit", "ausschaltzeit"):
            for engine in (None, RustScan(force=True)):
                kwargs = dict(files=pair(name), engine=engine, changes=[(1, frame(high=0))])
                reference = self.drive(enabled=False, **kwargs)
                with patch.object(ea._Route, "project", side_effect=AssertionError):
                    report = self.drive(**kwargs)
                self.assertIn(" · Zuordnung Rust", report)
                self.assertEqual(report.replace(" · Zuordnung Rust", ""), reference)
                self.assertTrue(self.core.confirms_stop((5,), 0, inputs={5: 0}, scans=4))

    def test_one_station_and_no_used_input(self):
        plan = dp_profile._plan(0, [dict(address=9, ident=23)])
        read, write = native.bind_routes(plan, ea._Route((), (5,)), ea._Route(((5, 1, 9, 32768),), (9,)))
        self.assertEqual(read({9: b"\xff\xff"}), {5: 0})
        self.assertEqual(write({5: 1}), {9: 32768})

    def test_maximum_sizes_sparse_addresses_and_zero_fill(self):
        addresses = tuple(a for a in range(125, -1, -1) if a != 2)
        plan = dp_profile._plan(0, [dict(address=i, ident=21 if i % 2 else 23) for i in range(32, 0, -1)])
        inputs = ea._Route(tuple((2*i+1, 1 << (j+16), addresses[124-i], 1 << (15-j))
                                 for i in range(8) for j in range(16)), addresses)
        outputs = ea._Route(tuple((addresses[124-i], 1 << j, 2*i+2, 1 << (15-j))
                                  for i in range(8) for j in range(16)), tuple(range(32, 0, -2)))
        read, write = native.bind_routes(plan, inputs, outputs)
        for bit in range(128):
            i, j = divmod(bit, 16)
            image = {a: bytes(layout.input_bytes) for a, layout in plan.stations}
            image[2*i+1] = (1 << (j+16)).to_bytes(4, "little")
            actual = read(image)
            self.assertEqual(tuple(actual), addresses)
            self.assertEqual(actual, inputs.project(plan.words(image)))
            projected = write(actual)
            self.assertEqual(tuple(projected), outputs.addresses)
            self.assertEqual(projected, outputs.project(actual))
            self.assertEqual(projected[2*i+2], 1 << j)
        actual[125] = 1
        with self.assertRaises(ScanError):
            write(actual)

    def test_each_direction_failures_and_late_stop(self):
        project = native._load()
        for phase in (0, 1, 2, 3):
            for fault in ("wrong", "raise", "stop", "timeout", "interrupt"):
                calls = []

                def inject(*args):
                    calls.append(args[0][0])
                    written = project(*args)
                    if len(calls) == phase + 1:
                        if fault == "wrong":
                            args[4][0] ^= 1
                        elif fault == "raise":
                            raise OSError()
                        elif fault == "interrupt":
                            raise KeyboardInterrupt
                        elif fault == "stop":
                            self.core.set_mode("STOP")
                        else:
                            self.feed.now += 20_000_000
                    return written

                with (self.subTest(phase=phase, fault=fault),
                      patch.object(native, "_load", return_value=inject),
                      patch.object(ea._Route, "project", side_effect=AssertionError),
                      self.assertRaises(KeyboardInterrupt if fault == "interrupt" else ScanError)):
                    self.drive(engine=RustScan(force=True))
                expected = phase + 1
                self.assertEqual(calls, [0, 1, 0, 1][:expected])
                self.failed(expected // 2)

    def test_held_word_changed_during_second_input(self):
        project = native._load()
        calls = []

        def inject(*args):
            calls.append(args[0][0])
            if len(calls) == 3:
                self.core._outputs[5] = 77
            return project(*args)

        with patch.object(native, "_load", return_value=inject), self.assertRaisesRegex(ScanError, "Speicherrunde"):
            self.drive()
        self.failed(1)
        self.assertEqual(calls, [0, 1, 0])

    def test_previous_logical_and_mixed_words_stay_bound(self):
        prepare, read = ea._MappedScan.prepare, Feed.readline

        def capture(adapter):
            self.adapter = adapter
            return prepare(adapter)

        def change(reader, *args, **kwargs):
            line = read(reader, *args, **kwargs)
            if line is None:
                # Auch ein gleichzeitiger Eingriff in Kern- und Adapterkopie
                # darf die bereits bestätigte Zuordnung nicht umdeuten.
                if image == "source_i":
                    self.adapter.source_i[5] = self.core._inputs[5] = 0
                elif image == "source_q":
                    self.adapter.source_q[5] = self.core._outputs[5] = 1
                elif image == "inputs":
                    self.adapter.inputs[7] = 0
                else:
                    self.adapter.outputs[6] = 32768
            return line

        for enabled in (False, True):
            for image in ("source_i", "source_q", "inputs", "outputs"):
                with (self.subTest(enabled=enabled, image=image),
                      patch.object(Feed, "readline", change), patch.object(ea._MappedScan, "prepare", capture),
                      self.assertRaisesRegex(ScanError, "Speicherrunde")):
                    self.drive(enabled=enabled)
                self.failed(1)

    def test_no_projection_for_early_stop_or_bad_width(self):
        with patch.object(native, "_load", return_value=lambda *a: self.fail("unerwartete Projektion")):
            self.assertTrue(self.drive(first="stop\n").endswith(END))
            with self.assertRaises(ValueError):
                self.drive(first="bild S5:0000 S6:0000 S7:0000\n")
            self.failed(0)

    def test_both_cli_flags_and_stop_after_one_scan(self):
        files = pair("impulszeit")
        for options in (["--rust-ea"], ["--rust-scan", "--rust-ea"]):
            result = subprocess.run([sys.executable, "-B", "mapped_cycle.py", *map(str, files), *options],
                                    input=(command(files, 100, 4) + frame() + "stop\n").encode(),
                                    capture_output=True, timeout=5)
            self.assertEqual(result.returncode, 0, result.stderr)
            report = result.stdout.decode()
            self.assertIn("Zuordnung Rust", report)
            self.assertIn("S6 IW=0 berechnet=32768", report)
            self.assertIn("Bediener-STOP", report)
            self.assertTrue(report.endswith(END))
