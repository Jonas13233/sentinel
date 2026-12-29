"""Original-V2 am Mischabbild, einzeln gelieferte Bilder ohne Uhr oder Geräte."""

from hashlib import sha256
import json
import unittest
from unittest.mock import patch

from runtime import Runtime, ScanError
from sentinel.monitoring.mapped_series import MappedCycle
from sentinel.native import rust_mapped
from sentinel.native.rust_scan import LIBRARY, RustScan
from tests.monitoring.test_timer_cycle import STATIONS, image
from tests.projects.test_mapped_cycle import pair


def cycle(n=2, name="zeitzaehler", **options):
    plan = dict(master=0, stations=STATIONS)
    plan.update(options)
    return MappedCycle(*(p.read_bytes() for p in pair(name)), rounds=n, **plan)


class Series(unittest.TestCase):
    def setUp(self):
        for name in ("dp_runner.open_bus", "dp_shadow._run", "profile_map._translate",
                     "dp_profile.ProfileScan.__init__", "sentinel.profibus.live_wire.Wire.__enter__"):
            guard = patch(name, side_effect=AssertionError(name))
            mock = guard.start()
            self.addCleanup(guard.stop)
            self.addCleanup(mock.assert_not_called)

    def rejected(self, c):
        with self.assertRaises(ValueError):
            c.result()
        self.assertFalse(c._samples)
        core = c._project.core
        self.assertTrue(core.confirms_stop((5,), core.stop_generation - 1))
        self.assertIs(core._locals, core._local_initial)
        with self.assertRaises(ValueError):
            with c:
                self.fail("Wiederanlauf")

    def sequence(self, **options):
        c = cycle(7, **options)
        core = c._project.core
        self.assertIs(core.native_scan_bound, options.get("rust_backend") is not None)
        with c:
            for i in range(7):
                data = image()
                data[5] = (1 - i % 2).to_bytes(2, "little")
                data[6] = (32768 if i == 6 else 0).to_bytes(2, "little")
                stamp = (1 << 64) - 1 - (6 - i) * 250_000_000
                self.assertIsNone(c.feed(data, number=i+1, now_ns=stamp))
                data.clear()
                self.assertEqual(core._scan_seq, i+1)
                if i < 6:
                    self.assertTrue(core.confirms_run_at(stamp))
                else:
                    self.assertTrue(core.confirms_stop((5,), 0, inputs={5: 7}, scans=7))
                with self.assertRaises(ValueError):
                    c.result()
        samples = c.result()
        self.assertIsInstance(samples, tuple)
        self.assertEqual([x.start_ns for x in samples], [stamp - i * 250_000_000 for i in range(6, -1, -1)])
        for i, sample in enumerate(samples):
            self.assertEqual(sample.stations, (
                (5, 1 - i % 2, 8 if 4 <= i < 6 else 0),
                (6, 32768 if i == 6 else 0, 32768 if i >= 4 else 0),
                (7, 1 << 31, None)))
        with self.assertRaises(TypeError):
            samples[-1].stations[0][1] = 2
        with self.assertRaises(ValueError):
            with c:
                self.fail("Zweiter Start")

    def test_ton_and_ctu_then_reset(self):
        self.sequence()

    def test_timestamp_and_count_boundaries(self):
        for starts in ([0], [1, 1, 300_000_000], [39_000_000*i for i in range(256)],
                       [i*250_000_000 for i in range(40)] + [9_999_999_999]):
            with cycle(len(starts)) as c:
                for i, stamp in enumerate(starts, 1):
                    c.feed(image(), number=i, now_ns=stamp)
            self.assertEqual([s.start_ns for s in c.result()], starts)
        with cycle(4, "einschaltzeit") as c:
            for i, stamp in enumerate((0, 59_999_999, 60_000_000, 60_000_000), 1):
                c.feed(image(), number=i, now_ns=stamp)
        self.assertEqual([s.stations[1][2] for s in c.result()], [0, 0, 32768, 32768])

    def test_invalid_plan_and_source_before_native_selection(self):
        with (patch.object(Runtime, "enable_rust_scan", side_effect=AssertionError),
              patch.object(rust_mapped, "bind_routes", side_effect=AssertionError)):
            for change in (dict(master=True), dict(master=1), dict(stations=STATIONS[::-1]),
                           dict(stations=STATIONS[:2]), dict(stations=STATIONS + STATIONS),
                           dict(stations=STATIONS[:2] + [dict(address=7, ident=23)])):
                with self.assertRaises(ValueError):
                    cycle(**change, rust_backend=object(), rust_io=True)
            for n in (False, 1.0, 0, 257):
                with self.assertRaises(ValueError):
                    cycle(n, rust_backend=object(), rust_io=True)
            source, mapping = (p.read_bytes() for p in pair())
            changed = json.loads(source)
            changed["program"] = "VAR RETAIN M : BOOL; END_VAR " + changed["program"]
            raw = json.dumps(changed).encode()
            bound = json.dumps(dict(json.loads(mapping), project_sha256=sha256(raw).hexdigest())).encode()
            for data, links in ((raw, bound), (source + b" ", mapping), (source, bound)):
                with self.assertRaises(ValueError):
                    MappedCycle(data, links, master=0, stations=STATIONS, rounds=1,
                                rust_backend=object(), rust_io=True)
        with self.assertRaises(ValueError):
            cycle(rust_io=1)

    def test_incomplete_or_wrong_images_never_scan(self):
        for data in (None, {}, {**image(), 7: bytes(2)}, {**image(), 5: bytearray(2)},
                     {**image(), 6: bytes(3)}, {**image(), 8: b""}, {5.0: bytes(2), 6: bytes(2), 7: bytes(4)}):
            with self.assertRaises(ValueError), cycle() as c:
                c.feed(data, number=1, now_ns=0)
            self.assertEqual(c._project.core._scan_seq, 0)
            self.rejected(c)

    def test_out_of_sequence_and_late_starts(self):
        for number, stamp in ((1, 100), (3, 100), (2.0, 100), (2, True), (2, -1), (2, 99),
                              (2, 300_000_100), (2, 1 << 64)):
            with self.assertRaises(ValueError), cycle() as c:
                c.feed(image(), number=1, now_ns=100)
                c.feed(image(), number=number, now_ns=stamp)
            self.assertEqual(c._project.core._scan_seq, 1)
            self.rejected(c)
        with self.assertRaises(ValueError), cycle(41) as c:
            for i in range(41):
                c.feed(image(), number=i+1, now_ns=i*250_000_000)
        self.assertEqual(c._project.core._scan_seq, 40)
        self.rejected(c)

    def test_abort_discards_even_last_picture(self):
        for n in (0, 1, 2):
            for interrupted in (True, False):
                c = cycle()
                try:
                    with c:
                        for i in range(n):
                            c.feed(image(), number=i+1, now_ns=i)
                        if interrupted:
                            raise KeyboardInterrupt
                        c.stop()
                except KeyboardInterrupt:
                    self.assertTrue(interrupted)
                self.rejected(c)
        with self.assertRaises(ScanError), cycle() as c:
            c.feed(image(), number=1, now_ns=1)
        self.rejected(c)
        with self.assertRaises(ScanError), cycle(1) as c:
            c.feed(image(), number=1, now_ns=1)
            c.feed(image(), number=2, now_ns=2)
        self.rejected(c)

    def test_scan_count_time_and_held_image(self):
        for fault in ("twice", "time", "copy", "input", "stop"):
            c = cycle()
            core = c._project.core
            original = core.scan

            def scan(words, *, now_ns):
                if fault == "twice":
                    original(words, now_ns=now_ns)
                result = original(words, now_ns=now_ns + int(fault == "time"))
                if fault == "copy":
                    result[5] ^= 1
                elif fault == "input":
                    core._inputs[5] = 0
                elif fault == "stop":
                    c.stop()
                return result

            with self.assertRaises(ScanError), patch.object(core, "scan", scan), c:
                c.feed(image(), number=1, now_ns=0)
            self.rejected(c)

    def test_abort_on_changed_previous_image_or_mapping(self):
        for fault in ("held", "adapter", "plan"):
            with self.assertRaises(ScanError), cycle() as c:
                c.feed(image(), number=1, now_ns=0)
                if fault == "held":
                    c._project.core._outputs[5] = 1
                elif fault == "adapter":
                    c._scan.inputs[7] = 0
                else:
                    c._scan.plan = c._scan.plan._replace(master=1)
                c.feed(image(), number=2, now_ns=1)
            self.assertEqual(c._project.core._scan_seq, 1)
            self.rejected(c)

    def test_stop_confirmation_until_exit(self):
        for fault in ("missing", "double", "input", "after"):
            c = cycle(1)
            core = c._project.core
            stop = c._scan.stop

            def broken():
                if fault == "missing":
                    return
                stop()
                if fault == "double":
                    stop()
                elif fault == "input":
                    core._inputs[5] = c._scan.source_i[5] = 0

            with self.assertRaises(ScanError), patch.object(c._scan, "stop", broken), c:
                c.feed(image(), number=1, now_ns=0)
                core._outputs[5] = 1
            self.rejected(c)

    def test_persistent_stop_failure_is_not_retried_forever(self):
        c = cycle(1)
        core = c._project.core
        real = core.set_mode
        calls = []

        def refused(mode, **options):
            calls.append(mode)
            if mode != "STOP":
                real(mode, **options)

        with self.assertRaisesRegex(ScanError, "STOP"), patch.object(core, "set_mode", refused), c:
            c.feed(image(), number=1, now_ns=0)
        self.assertEqual(calls, ["RUN", "STOP", "STOP"])
        self.assertEqual(core.mode, "RUN")
        core.set_mode("STOP")
        self.rejected(c)

    def test_rust_io_failure_does_not_fall_back(self):
        with patch.object(rust_mapped, "bind_routes", return_value=None), self.assertRaises(ScanError):
            cycle(rust_io=True)

    @unittest.skipUnless(LIBRARY.is_file(), "Optionalen Rust-Kern zuerst bauen.")
    def test_native_projections_and_kernel(self):
        for backend in (None, RustScan(force=True)):
            self.sequence(rust_backend=backend, rust_io=True)
        self.sequence(rust_backend=RustScan(force=True), rust_io=False)

    @unittest.skipUnless(LIBRARY.is_file(), "Optionalen Rust-Kern zuerst bauen.")
    def test_native_error_and_stop_in_each_direction(self):
        native = rust_mapped._load()
        for n in range(4):
            for action in ("stop", "error", "stale"):
                calls = []

                def inject(*args):
                    calls.append(args[0][0])
                    result = native(*args)
                    if len(calls) == n + 1:
                        if action == "stop":
                            c.stop()
                        elif action == "error":
                            args[4][0] ^= 1
                        else:
                            c._project.core._outputs[5] = 77
                    return result

                with (patch.object(rust_mapped, "_load", return_value=inject), self.assertRaises(ScanError),
                      cycle(rust_io=True, rust_backend=RustScan(force=True)) as c):
                    c.feed(image(), number=1, now_ns=0)
                    c.feed(image(), number=2, now_ns=1)
                self.assertEqual(calls, [0, 1, 0, 1][:n+1])
                self.assertEqual(c._project.core._scan_seq, (n+1)//2)
                self.rejected(c)


def bus_pair():
    source, mapping = (p.read_bytes() for p in pair())
    source = source.replace(b"T#1s", b"T#60ms").replace(b"PV := 3", b"PV := 1")
    doc = json.loads(mapping)
    for row in doc["stations"] + doc["links"]:
        row["address"] -= 4
    doc["links"][0].update(address=1, bit=15)
    doc["links"][1].update(address=3, bit=31)
    doc["links"][2].update(address=2, bit=0)
    doc["project_sha256"] = sha256(source).hexdigest()
    return source, json.dumps(doc).encode()


class MemoryImages(unittest.TestCase):
    def drive(self, *, enabled=True, backend=None, fault=None):
        # Nur im Test: Eingänge nach bestätigter Hauptrechnung weiterreichen.
        from tests.profibus.test_dp_shadow import ShadowTests, cli

        case = ShadowTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        if not enabled:
            case.drive(4)
            return case.bus.dx_frames
        source, mapping = bus_pair()
        c = MappedCycle(source, mapping, master=0, stations=json.loads(mapping)["stations"],
                        rounds=4, rust_backend=backend, rust_io=backend is not None)

        def hook(scan):
            record = case.link._record_scan

            def forward(trace, number, stamp, replies):
                record(trace, number, stamp, replies)
                self.assertIsNone(c.feed(replies.copy(), number=number, now_ns=stamp))
                with self.assertRaises(ValueError):
                    c.result()
                if fault == "stop":
                    case.bus.cancel = True
                elif fault == "timeout":
                    case.bus.now += .300
                elif fault == "loss":
                    case.bus.lost = True

            case.link._record_scan = forward

        if fault:
            with self.assertRaises(cli._Stop if fault == "stop" else cli.WireError), c:
                case.drive(4, hook=hook)
            with self.assertRaises(ValueError):
                c.result()
        else:
            with c:
                case.drive(4, hook=hook)
                self.assertTrue(case.bus.closed)
                with self.assertRaises(ValueError):
                    c.result()
            samples = c.result()
            self.assertEqual([x.start_ns - samples[0].start_ns for x in samples],
                             [0, 45_000_000, 90_000_000, 135_000_000])
            for i, sample in enumerate(samples):
                self.assertEqual(sample.stations, (
                    (1, 32768, 8), (2, 32768, 32768 if i >= 2 else 0), (3, 2147483649 if not i else 0, None)))
        self.assertTrue(case.bus.closed)
        self.assertTrue(c._project.core.confirms_stop((5,), 0, scans=1 if fault else 4))
        return case.bus.dx_frames

    def test_confirmed_images_do_not_change_zero_commands(self):
        original = self.drive(enabled=False)
        self.assertEqual(len(original), 24)
        for backend in (None, RustScan(force=True)) if LIBRARY.is_file() else (None,):
            self.assertEqual(self.drive(backend=backend), original)
            for fault, count in (("loss", 11), ("timeout", 15), ("stop", 15)):
                self.assertEqual(len(self.drive(backend=backend, fault=fault)), count)
