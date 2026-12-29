"""Use real frame codecs but never a serial port."""
import unittest
from unittest.mock import patch
from sentinel.profibus.live_wire import Wire, WireError, _Stop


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
    def test_bus_time_counts_towards_cycle_and_short_edges_are_reported(self):
        w = Wire("virtual")
        clock, output, records = [0.], [False], []
        def io(addr, value=0, **kwargs):
            clock[0] += .02
            if addr == 3:
                return int(len(records) == 1) | (int(output[0]) << 1)
            output[0] = bool(value)
        with patch("sentinel.profibus.live_wire.monotonic", lambda: clock[0]), patch.object(w,"_io",io), \
                patch("sentinel.profibus.live_wire.sleep", side_effect=AssertionError("unnötige Pause")):
            with self.assertRaises(_Stop):
                w._program_cycles(lambda s: bool(s&1), lambda: len(records)>=4, lambda _: None,
                                  lambda *r: records.append(r))
        self.assertAlmostEqual(records[1][1],40.)
        self.assertEqual([r[2][0] for r in records], [False,True,False,False])
        self.assertEqual([r[2][2] for r in records], [False,False,True,False])
        for sampled, _, _, submitted, acknowledged in records:
            self.assertLessEqual(sampled, submitted)
            self.assertAlmostEqual(acknowledged - submitted, .02)

    def test_fast_switches_delay_only_on_and_do_not_queue_a_pulse(self):
        # Erster kurzer EIN-Wunsch bei abfallendem Schütz wird nicht gespeichert.
        # Zweiter gehaltener Wunsch schaltet bei der zweiten offenen Rückmeldung.
        w = Wire("virtual")
        tick, out, changes = [0], [False], []
        def io(addr, value=0, **kwargs):
            n = tick[0]
            if addr == 3:
                switch = n in (1, 3) or 12 <= n < 16 or n >= 17
                feedback = out[0] or n in (3, 4, 17)
                return int(switch) | (int(feedback) << 1)
            if bool(value) != out[0]:
                changes.append((n, bool(value)))
                out[0] = bool(value)
        with patch("sentinel.profibus.live_wire.monotonic", lambda: tick[0]/100), patch.object(w,"_io",io), \
                patch("sentinel.profibus.live_wire.sleep", lambda _: tick.__setitem__(0, tick[0]+1)):
            with self.assertRaises(_Stop):
                w._program_cycles(lambda s: bool(s & 1), lambda: tick[0]>=250, lambda _: None)
        self.assertEqual(changes, [(1,True),(2,False),(12,True),(16,False),(19,True)])

    def test_switch_holds_output_for_120_seconds_then_releases(self):
        from runtime import compile_bench_program
        w = Wire("virtual")
        clock, output, writes = [0.], [0], []
        def io(addr, value=0, **kwargs):
            if addr == 2:
                self.assertGreater(kwargs["latest"], clock[0])
                output[0] = value
                writes.append((clock[0],value))
            return (int(1 <= clock[0] < 121) | output[0] << 1) if addr == 3 else 0
        def advance(delta):
            clock[0] += delta
        with patch("sentinel.profibus.live_wire.monotonic", lambda: clock[0]), patch("sentinel.profibus.live_wire.sleep", advance), patch.object(w,"_io",io):
            with self.assertRaises(_Stop):
                w._program_cycles(compile_bench_program("S2.Q0 := S3.I0;"), lambda: clock[0]>=125., lambda s: None)
        self.assertGreaterEqual(clock[0], 125.)
        self.assertLess(clock[0], 125.02)
        self.assertTrue(any(v for t,v in writes))
        self.assertTrue(all(v == int(1 <= t < 121) for t,v in writes))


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

    def test_reset_only_reads_input_and_rejects_closed_feedback(self):
        for feedback in (0, 1):
            self.medium.out = feedback
            with Wire("virtual") as w:
                w.confirm_isolated_bench()
                if feedback:
                    with self.assertRaisesRegex(WireError, "S3.I1"):
                        w.verify_reset(lambda: False)
                else:
                    w.verify_reset(lambda: False)
            self.assertEqual(self.medium.history, [])
            self.assertEqual(self.medium.configured, {3})
