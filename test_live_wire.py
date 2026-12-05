"""Use real frame codecs but never a serial port."""
import unittest
from unittest.mock import patch
from live_wire import Wire, WireError


class BenchMedium:
    def __init__(self):
        self.rx = bytearray()
        self.out = 0
        self.history = []
        self.configured = set()
        self.relay_works = True
        self.open = True

    def read(self, n):
        from time import sleep
        if not self.rx:
            sleep(.001)
        result = self.rx[:n]
        del self.rx[:n]
        return bytes(result)

    @property
    def in_waiting(self):
        return len(self.rx)

    def close(self):
        self.open = False

    def write(self, raw):
        from pyprofibus import dp, fdl
        f = fdl.FdlTelegram.fromRawData(raw)
        q = dp.DpTelegram.fromFdlTelegram(f, thisIsMaster=False)
        a = q.da
        assert q.sa == 0 and a in (2,3)
        if isinstance(q, dp.DpTelegram_SlaveDiag_Req):
            d = dp.DpTelegram_SlaveDiag_Con(0, a)
            d.identNumber = {2:23,3:21}[a]
            d.masterAddr = 0 if a in self.configured else 255
            d.b1 = 12 if a in self.configured else 5
            response = d.toFdlTelegram().getRawData()
        elif isinstance(q, dp.DpTelegram_SetPrm_Req):
            assert q.identNumber == {2:23,3:21}[a] and q.userPrmData == bytes(5)
            assert q.stationStatus & q.STA_WD and q.wdFact1*q.wdFact2 == 100
            response = b"\xe5"
        elif isinstance(q, dp.DpTelegram_ChkCfg_Req):
            assert q.getDU() == {2:b"\x21\x11",3:b"\x00\x13"}[a]
            self.configured.add(a)
            response = b"\xe5"
        else:
            assert isinstance(q, dp.DpTelegram_DataExchange_Req) and a in self.configured
            if a == 2:
                self.out = int.from_bytes(q.du, "little")
                self.history.append(self.out)
            data = bytes(2) if a == 2 else bytes([2 if self.out and self.relay_works else 0,0,0,0])
            response = dp.DpTelegram_DataExchange_Con(0,a,du=data).toFdlTelegram().getRawData()
        self.rx.extend(response)
        return len(raw)


class WireTests(unittest.TestCase):
    def setUp(self):
        try:
            import pyprofibus, serial
        except ImportError:
            self.skipTest("Test benötigt pyprofibus und pyserial")
        self.medium = BenchMedium()
        p = patch.object(serial, "Serial", return_value=self.medium)
        p.start()
        self.addCleanup(p.stop)

    def exercise(self, cancel):
        log = []
        with Wire("virtual") as w:
            w.confirm_isolated_bench()
            w.pulse(1, cancel, log.append)
        return log

    def test_authenticated_workflow_on_fake_wire(self):
        log = self.exercise(lambda:False)
        self.assertIn(1, self.medium.history)
        self.assertEqual(self.medium.history[-2:], [0,0])
        self.assertIn("AUS", log[-1])

    def test_cancel_after_first_on(self):
        log = self.exercise(lambda:bool(self.medium.out))
        self.assertIn("STOP", log[-1])
        self.assertEqual(self.medium.history[-2:], [0,0])

    def test_no_feedback_aborts_and_clears(self):
        self.medium.relay_works = False
        with self.assertRaises(WireError):
            self.exercise(lambda:False)
        self.assertEqual(self.medium.history[-2:], [0,0])
