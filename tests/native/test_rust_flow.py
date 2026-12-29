"""Abgleich des nativen Stromflusses mit den Python-Scanplänen ohne Dienst."""

import json
from pathlib import Path
import unittest
from unittest.mock import patch

from runtime import ScanError
from sentinel.native.rust_scan import LIBRARY, RustScan
from tests.languages.test_flow import clocked, contact, fup, kop, node, project, rung, section, wire


@unittest.skipUnless(LIBRARY.is_file(), "Optionalen Rust-Kern zuerst lokal bauen.")
class NativeFlowTests(unittest.TestCase):
    def compare(self, draft, images, *, force=False):
        a = clocked(draft, lambda: 5)
        b = clocked(draft, lambda: 5)
        self.assertTrue(b.enable_rust_scan(RustScan(force=force)))
        a.set_mode("RUN")
        b.set_mode("RUN")
        for image in images:
            expected = a.scan(image)
            with patch("runtime.scan_kop", side_effect=AssertionError), patch("runtime.scan_fup", side_effect=AssertionError):
                self.assertEqual(b.scan(image), expected)
            left, right = a.state(), b.state()
            left.pop("cycle_ms")
            right.pop("cycle_ms")
            self.assertEqual(left, right)
            # Auch bool vs. Zahl und die Reihenfolge der Listen müssen exakt stimmen.
            self.assertEqual(json.dumps(left["observation"], sort_keys=True),
                             json.dumps(right["observation"], sort_keys=True))
        before = b.state()["observation"]
        b.set_input(5, 0, not bool(image[5] & 1))
        self.assertEqual(b.state()["observation"], before)
        b.set_mode("STOP")
        self.assertNotIn("observation", b.state())
        self.assertTrue(all(not q for _, _, q in b.station_words()))

    def test_interrupted_branch_negation_fanout_and_permuted_ids(self):
        for draft in (kop(), fup()):
            self.compare(draft, [{5: n | (high << 15)} for n in range(64) for high in (0, 1)], force=True)

    def test_symbolic_examples_stay_on_python_but_match_when_forced(self):
        for name in ("kontaktplan", "funktionsplan"):
            path = Path(__file__).resolve().parents[2] / "examples" / (name + ".json")
            draft = json.loads(path.read_bytes())
            self.assertFalse(clocked(draft, lambda: 5).enable_rust_scan(RustScan()))
            self.compare(draft, [{5: i} for i in range(16)], force=True)

    def test_maximum_kop_entire_flow_and_eight_branches(self):
        sections = [section([contact(i, True), contact(15-i)], [contact(3)], [contact(4, True)])
                    for i in range(16)]
        draft = project("KOP", rungs=[rung(bit, *sections) for bit in range(16)])
        self.compare(draft, [{5: i} for i in (0, 65535, 16, 8, 24, 0xA55A)])
        parallel = section(*[[contact(bit) for bit in range(8)] for _ in range(8)])
        self.compare(project("KOP", rungs=[rung(15, parallel)]), [{5: 255}, {5: 127}])

    def test_maximum_fup_reversed_node_order_and_two_stations(self):
        nodes = [node(1, "IN", 0, 0, "S9.I15")]
        nodes += [node(i + 1, "NOT", i % 16, i // 16) for i in range(1, 63)]
        nodes.append(node(64, "OUT", 15, 3, "S5.Q15"))
        draft = project("FUP", nodes=list(reversed(nodes)), wires=[wire(i, i + 1) for i in range(63, 0, -1)])
        draft["addresses"] = [9, 5]
        self.compare(draft, [{5: 0, 9: i} for i in (0, 32768, 0, 65535)])

    def test_station_count_changes_dispatch_at_exact_flow_limit(self):
        branches = section([contact(i) for i in range(8)])
        ladder = project("KOP", rungs=[rung(0, *([branches] * 8))])
        blocks = [node(1, "IN", 0, 0, "S5.I0")]
        blocks += [node(i + 1, "NOT", i % 16, i // 16) for i in range(1, 63)]
        blocks.append(node(64, "OUT", 15, 3, "S5.Q0"))
        diagram = project("FUP", nodes=blocks, wires=[wire(i, i + 1) for i in range(1, 64)])
        for draft, limit in ((ladder, 12), (diagram, 6)):
            for count in (limit, limit + 1):
                draft["addresses"] = list(range(5, 5 + count))
                core = clocked(draft, lambda: 5)
                self.assertEqual(core.enable_rust_scan(RustScan()), count == limit)
                core.set_mode("RUN")
                self.assertEqual(core.scan(dict.fromkeys(draft["addresses"], 65535))[5], 1)

    def test_failure_after_valid_scan_clears_observation_and_outputs(self):
        for draft in (kop(), fup()):
            for fault in ("stop", "abi"):
                core = clocked(draft, lambda: 5)
                backend = RustScan(force=True)
                execute = backend._execute_flow

                def interrupt(*args):
                    rc = execute(*args)
                    if armed:
                        if fault == "abi":
                            return 2
                        core.set_mode("STOP")
                        core.set_mode("RUN")
                    return rc

                backend._execute_flow = interrupt
                self.assertTrue(core.enable_rust_scan(backend))
                core.set_mode("RUN")
                armed = False
                core.scan({5: 0})
                self.assertIn("observation", core.state())
                armed = True
                with self.assertRaises(ScanError):
                    core.scan({5: 65535})
                self.assertEqual(core.mode, "STOP")
                self.assertNotIn("observation", core.state())
                self.assertEqual(core.station_words(), ((5, 0, 0),))
