import contextlib
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import dp_runner as dp


ADDRESSES = (5, 6)
PROJECT = {"version": 1, "addresses": list(ADDRESSES),
           "program": "S5.Q15 := S6.I15; S6.Q0 := S5.I0;"}


class FakeBus:
    """Ein Data_Exchange je Poll; 10 ms vergehen auf der Testuhr."""

    def __init__(self):
        self.now = 0.0
        self.calls = []
        self.null_start = None
        self.missing = lambda address: False
        self.error = None

    def clock(self):
        return self.now

    def pause(self, _):
        self.now += 0.01

    def poll(self, outputs):
        address = ADDRESSES[len(self.calls) % len(ADDRESSES)]
        self.calls.append((self.now, outputs.copy()))
        if self.error is not None and self.null_start is None:
            return self.error()
        if not self.missing(address):
            word = (1 if address == 5 else 0x8000) if self.now < 0.2 else 0
            return address, word.to_bytes(2, "little")
        return None

    def discard_pending(self):
        self.null_start = len(self.calls)


class RunnerTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "project.json"
        self.path.write_text(json.dumps(PROJECT), encoding="utf-8")
        self.bus = FakeBus()
        self.status = []

    def drive(self, enable=False, **kwargs):
        addresses, self.runtime = dp.load_project(self.path)
        return dp.run(self.bus, self.runtime, addresses, 1, enable_outputs=enable,
                      clock=self.bus.clock, pause=self.bus.pause,
                      publish=kwargs.pop("publish", self.status.append), **kwargs)

    def assert_null_phase(self):
        calls = self.bus.calls[self.bus.null_start:]
        self.assertGreaterEqual(calls[-1][0] - calls[0][0], 0.58)
        self.assertTrue(all(out == {5: 0, 6: 0} for _, out in calls))
        self.assertEqual(self.runtime.state()["mode"], "STOP")

    def test_default_only_zeros_but_reads_real_samples(self):
        self.assertEqual(self.drive()[0], 0)
        self.assertTrue(all(not any(out.values()) for _, out in self.bus.calls))
        self.assertTrue(any(s["stations"][1]["inputs"] == 0x8000 and
                            s["stations"][1]["online"] for s in self.status))
        self.assertFalse(any(s["active"] for s in self.status))
        self.assert_null_phase()

    def test_waits_for_both_then_updates_little_endian_inputs(self):
        self.bus.missing = lambda address: address == 6 and self.bus.now < 0.10
        self.assertEqual(self.drive(True)[0], 0)
        before_stop = self.bus.calls[:self.bus.null_start]
        self.assertTrue(all(not any(out.values()) for t, out in before_stop if t <= 0.10))
        self.assertIn({5: 0x8000, 6: 1}, [out for _, out in before_stop])
        self.assertTrue(all(not any(out.values()) for t, out in before_stop if t > 0.25))
        self.assertTrue(any(s["active"] for s in self.status))
        self.assertFalse(self.status[-1]["active"])
        self.assertTrue(all(not s["online"] for s in self.status[-1]["stations"]))
        self.assert_null_phase()

    def test_startup_timeout_never_arms(self):
        self.bus.missing = lambda address: address == 6
        code, message = self.drive(True)
        self.assertEqual(code, 1)
        self.assertIn("Synchronisations-Timeout", message)
        self.assertFalse(any(any(o.values()) for _, o in self.bus.calls))
        self.assert_null_phase()

    def test_missing_null_confirmation_is_a_failure(self):
        self.bus.missing = lambda address: address == 6 and self.bus.null_start is not None
        code, message = self.drive(True)
        self.assertEqual(code, 1)
        self.assertIn("Nulltransfer nicht bestätigt: Station(en) 6", message)
        self.assert_null_phase()

    def test_lost_slave_aborts_even_if_it_returns_during_null_phase(self):
        self.bus.missing = lambda address: address == 6 and 0.15 <= self.bus.now < 0.55
        code, message = self.drive(True)
        self.assertEqual(code, 1)
        self.assertIn("Station 6", message)
        self.assertTrue(any(all(o.values()) for _, o in self.bus.calls))
        self.assertLess(self.bus.calls[self.bus.null_start][0], 0.46)
        self.assert_null_phase()

    def test_bad_reply_and_transport_error_go_to_null_phase(self):
        def disconnected():
            raise OSError("USB getrennt")

        for error, expected in ((lambda: (5, b"\x00"), "ungültige Eingangsdaten"),
                                (disconnected, "USB getrennt")):
            with self.subTest(expected=expected):
                self.bus = FakeBus()
                self.bus.error = error
                code, message = self.drive(True)
                self.assertEqual(code, 1)
                self.assertIn(expected, message)
                self.assert_null_phase()

    def test_interrupt_and_status_failure_go_to_null_phase(self):
        code, message = self.drive(True, stop_requested=lambda: self.bus.now >= 0.12)
        self.assertEqual(code, 1)
        self.assertIn("Abbruchsignal", message)
        self.assert_null_phase()

        self.bus = FakeBus()

        def broken_publish(status):
            if status["active"]:
                raise OSError("Datei nicht beschreibbar")

        code, message = self.drive(True, publish=broken_publish)
        self.assertEqual(code, 1)
        self.assertIn("Datei nicht beschreibbar", message)
        self.assert_null_phase()

    def test_project_validation(self):
        for change in ({"version": True}, {"version": 1.0}, {"version": 2},
                       {"addresses": []}, {"addresses": [5, 5]},
                       {"addresses": [5, True]}, {"addresses": [5, 2]},
                       {"addresses": [5, 126]}, {"addresses": [5, -1]},
                       {"addresses": [5, [6]]}, {"addresses": ["5", 6]},
                       {"program": None}, {"program": "S5.Q16 := TRUE;"},
                       {"program": "S5.Q0 := S7.I0;"}, {"unexpected": 0}):
            with self.subTest(change=change):
                self.path.write_text(json.dumps({**PROJECT, **change}), encoding="utf-8")
                with self.assertRaises(ValueError):
                    dp.load_project(self.path)
        for raw in (b'{"version":1,"version":1}', b"not-json", b"\xff", b" " * 65537):
            self.path.write_bytes(raw)
            with self.assertRaises(ValueError):
                dp.load_project(self.path)

    def test_runtime_with_address_parameter_gets_explicit_tuple(self):
        project = {**PROJECT, "addresses": [9, 8], "program": "S9.Q0 := S8.I0;"}
        self.path.write_text(json.dumps(project), encoding="utf-8")
        addresses, runtime = dp.load_project(self.path)
        self.assertEqual(addresses, (9, 8))
        self.assertEqual([s["address"] for s in runtime.state()["stations"]], [9, 8])
        self.assertEqual(runtime.state()["program"], project["program"])

    def test_cli_validation_does_not_open_port(self):
        # /dev/null wird nur per stat validiert; open_bus ist immer gemockt.
        with patch.object(dp, "open_bus") as open_bus, contextlib.redirect_stderr(io.StringIO()):
            for args in (["--duration", "nan"], ["--duration", "inf"], ["--duration", "0"],
                         ["--duration", "61"], ["--enable-out"],
                         ["--status-file", str(self.path)]):
                with self.subTest(args=args), self.assertRaises(SystemExit) as exc:
                    dp.main([str(self.path), "--port", "/dev/null", *args])
                self.assertEqual(exc.exception.code, 2)
            open_bus.assert_not_called()

    def test_atomic_status_replaces_snapshot_and_cleans_failed_temp_file(self):
        path = self.path.with_name("status.json")
        dp.atomic_status(path, {"active": False})
        dp.atomic_status(path, {"active": True})
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"active": True})
        with patch.object(dp.os, "replace", side_effect=OSError("nicht möglich")):
            with self.assertRaises(OSError):
                dp.atomic_status(path, {"active": False})
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"active": True})
        self.assertEqual(set(path.parent.iterdir()), {path, self.path})

    def test_pyprofibus_master_with_in_memory_phy(self):
        try:
            from pyprofibus import phy_serial
            from pyprofibus.dp import (DpTelegram, DpTelegram_DataExchange_Req,
                                      DpTelegram_SlaveDiag_Con)
            from pyprofibus.fdl import FdlTelegram
            from pyprofibus.phy_dummy import CpPhyDummySlave
        except ImportError:
            self.skipTest("pyprofibus/pySerial für den optionalen DPM1-Test nicht installiert")

        class InMemorySerial(CpPhyDummySlave):
            def __init__(self, _port):
                super().__init__()
                self._CpPhySerial__serial = SimpleNamespace(write_timeout=None)
                self.sent = []
                self.closed = False

            def sendData(self, telegramData, srd):
                frame = FdlTelegram.fromRawData(bytearray(telegramData))
                packet = DpTelegram.fromFdlTelegram(frame, thisIsMaster=False)
                # FDL status has no SAPs either, but is not a DP output frame.
                if (frame.fc & FdlTelegram.FC_REQFUNC_MASK) in (
                        FdlTelegram.FC_SRD_LO, FdlTelegram.FC_SRD_HI) and isinstance(packet, DpTelegram_DataExchange_Req):
                    self.sent.append((packet.da, bytes(packet.du)))
                super().sendData(telegramData, srd)

            def pollData(self, timeout=0.0):
                raw = super().pollData(timeout)
                if raw and raw[0] in (FdlTelegram.SD2, FdlTelegram.SD3):
                    frame = FdlTelegram.fromRawData(raw)
                    packet = DpTelegram.fromFdlTelegram(frame, thisIsMaster=True)
                    if isinstance(packet, DpTelegram_SlaveDiag_Con):
                        packet.identNumber = dp.IDENT
                        return packet.toFdlTelegram().getRawData()
                return raw

            def close(self):
                self.closed = True
                super().close()

        addresses, runtime = dp.load_project(self.path)
        with patch.object(phy_serial, "CpPhySerial", InMemorySerial):
            with dp.open_bus("in-memory", addresses) as bus:
                for slave in bus.slaves.values():
                    prm = slave.setPrmTelegram
                    self.assertEqual(prm.identNumber, 0x0017)
                    self.assertEqual(prm.wdFact1 * prm.wdFact2 * 10, 1000)
                    self.assertTrue(prm.stationStatus & prm.STA_WD)
                    self.assertEqual(prm.minTSDR, 30)
                code, message = dp.run(bus, runtime, addresses, 1, enable_outputs=True)
            self.assertTrue(bus.phy.closed)

        self.assertEqual(code, 0, message)
        sent = bus.phy.sent
        first_live = next(i for i, (_, data) in enumerate(sent) if data != dp.ZERO)
        self.assertEqual({a for a, _ in sent[:first_live]}, set(addresses))
        self.assertEqual(set(sent[-2:]), {(5, dp.ZERO), (6, dp.ZERO)})


if __name__ == "__main__":
    unittest.main()
