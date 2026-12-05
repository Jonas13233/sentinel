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


class ProgramCycleTests(unittest.TestCase):
    def test_switch_and_time_limit(self):
        from runtime import compile_bench_program
        w = Wire("virtual")
        clock, output, writes = [0.], [0], []
        def io(addr, value=0, **kwargs):
            if addr == 2:
                output[0] = value
                writes.append((clock[0],value))
            return (int(1 <= clock[0] < 2) | output[0] << 1) if addr == 3 else 0
        def advance(delta):
            clock[0] += delta
        with patch("live_wire.monotonic", lambda: clock[0]), patch("live_wire.sleep", advance), patch.object(w,"_io",io):
            w._program_cycles(compile_bench_program("S2.Q0 := S3.I0;"), lambda: False, lambda s: None)
        self.assertGreaterEqual(clock[0], 60.)
        self.assertLess(clock[0], 60.02)
        self.assertTrue(any(v for t,v in writes))
        self.assertTrue(all(v == int(1 <= t < 2) for t,v in writes))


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

    def test_program_real_codec_stop_and_feedback_fault(self):
        from runtime import compile_bench_program
        for works in (True, False):
            self.medium.relay_works = works
            log = []
            with Wire("virtual") as w:
                w.confirm_isolated_bench()
                run = lambda: w.run_program(compile_bench_program("S2.Q0 := TRUE;"),
                                            lambda: works and bool(self.medium.out), log.append)
                if works:
                    run()
                    self.assertIn("STOP", log[-1])
                else:
                    with self.assertRaisesRegex(WireError, "folgt"):
                        run()
            self.assertEqual(self.medium.history[-2:], [0,0])
            self.assertIn(1, self.medium.history)
