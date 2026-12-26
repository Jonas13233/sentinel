#!/usr/bin/env python3
"""Hardwarefreier DP-Integrationstest: Nur die serielle Leitung ist virtuell."""

import sys
import unittest
from time import monotonic, sleep
from unittest.mock import patch

import dp_runner as runner
from runtime import Runtime


PORT = "virtual-et200l"
INPUTS = {5: 0x0141, 6: 0x8204}
CROSS_OUTPUTS = {5: 0x8000, 6: 0x0001}
CHANGED_INPUTS = {**INPUTS, 6: 0x0204}
CHANGED_OUTPUTS = {**CROSS_OUTPUTS, 5: 0}
PROGRAM = "S5.Q15 := S6.I15; S6.Q0 := S5.I0;"


def station_state(snapshot):
    return {s["address"]: (s["inputs"], s["outputs"], s["online"])
            for s in snapshot["stations"]}


class VirtualET200L:
    """Einzelstation mit FDL-Status, DP-Anlauf und zyklischen E/A."""

    def __init__(self, address, inputs):
        self.address = address
        self.inputs = inputs.to_bytes(2, "little")
        self.parameterized = False
        self.configured = False
        self.outputs = []

    def reply(self, frame, dp, fdl):
        master = frame.sa
        if (frame.fc & fdl.FdlTelegram.FC_REQFUNC_MASK) == fdl.FdlTelegram.FC_FDL_STAT:
            return fdl.FdlTelegram_FdlStat_Con(da=master, sa=self.address).getRawData()

        request = dp.DpTelegram.fromFdlTelegram(frame, thisIsMaster=False)
        if isinstance(request, dp.DpTelegram_SlaveDiag_Req):
            diag = dp.DpTelegram_SlaveDiag_Con(da=master, sa=self.address)
            diag.identNumber = 0x0017
            diag.masterAddr = master if self.parameterized else 255
            diag.b0 = 0 if self.configured else diag.B0_STANORDY
            diag.b1 = diag.B1_ONE | (diag.B1_WD if self.parameterized else diag.B1_PRMREQ)
            return diag.toFdlTelegram().getRawData()
        if isinstance(request, dp.DpTelegram_SetPrm_Req):
            if (request.identNumber != 0x0017 or request.userPrmData != bytes(5)
                    or request.minTSDR != 30 or request.wdFact1 * request.wdFact2 != 100
                    or not request.stationStatus & request.STA_WD):
                raise AssertionError(f"Station {self.address}: ungültiges Set_Prm: {request!r}")
            self.parameterized, self.configured = True, False
        elif isinstance(request, dp.DpTelegram_ChkCfg_Req):
            if not self.parameterized or request.getDU() != b"\x21\x11":
                raise AssertionError(f"Station {self.address}: ungültiges Chk_Cfg: {request!r}")
            self.configured = True
        elif isinstance(request, dp.DpTelegram_DataExchange_Req):
            if not self.configured or len(request.du) != 2:
                raise AssertionError(f"Station {self.address}: ungültiger Data_Exchange: {request!r}")
            self.outputs.append((monotonic(), int.from_bytes(request.du, "little")))
            return dp.DpTelegram_DataExchange_Con(
                da=master, sa=self.address, du=self.inputs).toFdlTelegram().getRawData()
        else:
            raise AssertionError(f"Station {self.address}: unerwarteter Request: {request!r}")
        return fdl.FdlTelegram_ack().getRawData()


class VirtualSerial:
    def __init__(self, dp, fdl):
        self.dp, self.fdl = dp, fdl
        self.stations = {a: VirtualET200L(a, word) for a, word in INPUTS.items()}
        self.rx = bytearray()
        self.is_open = False

    def open(self):
        if self.port != PORT or self.is_open:
            raise AssertionError(f"Nur der virtuelle Port ist erlaubt: {self.port!r}")
        self.is_open = True

    def close(self):
        self.is_open = False
        self.rx.clear()

    def read(self, size):
        if not self.is_open:
            raise AssertionError("Lesen bei geschlossener virtueller Leitung")
        data = bytes(self.rx[:size])
        del self.rx[:size]
        return data

    def write(self, data):
        if not self.is_open or self.baudrate != 19200:
            raise AssertionError("Virtuelle Leitung muss mit 19200 Baud offen sein")
        frame = self.fdl.FdlTelegram.fromRawData(data)
        if frame.sa != 2 or not frame.fc & frame.FC_REQ or frame.da not in self.stations:
            raise AssertionError(f"Unerwartetes Mastertelegramm: {bytes(data).hex(' ')}")
        self.rx.extend(self.stations[frame.da].reply(frame, self.dp, self.fdl))
        return len(data)

    def flushInput(self):
        self.rx.clear()

    def flushOutput(self):
        pass


class DPIntegrationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from pyprofibus import dp, fdl, phy_serial, DPM1
        except ModuleNotFoundError as exc:
            if exc.name in ("pyprofibus", "serial"):
                raise unittest.SkipTest(f"Bibliothek fehlt: {exc.name}") from exc
            raise
        cls.dp, cls.fdl, cls.phy_serial, cls.DPM1 = dp, fdl, phy_serial, DPM1

    def exercise(self, enable):
        addresses = tuple(INPUTS)
        runtime = Runtime()
        runtime.set_program(PROGRAM)
        medium = VirtualSerial(self.dp, self.fdl)
        status = []
        duration = 1.2
        expected = CROSS_OUTPUTS if enable else dict.fromkeys(addresses, 0)
        steady = {a: (INPUTS[a], expected[a], True) for a in addresses}
        switched_at = None

        def publish(snapshot):
            nonlocal switched_at
            status.append(snapshot)
            if enable and switched_at is None and snapshot["active"] and station_state(snapshot) == steady:
                # Nur I15 an Station 6 abschalten; das muss nur Q15 an 5 ändern.
                switched_at = monotonic()
                medium.stations[6].inputs = CHANGED_INPUTS[6].to_bytes(2, "little")

        # Auch eine optionale PiLC-Umkonfiguration darf nie Hardware berühren.
        with patch.dict(sys.modules, {"libpilc.raspi_hat_conf": None}), \
                patch.object(self.phy_serial.serial, "Serial", return_value=medium), \
                patch.object(self.phy_serial.serial.rs485, "RS485",
                             side_effect=AssertionError("RS485-Hardware ist verboten")):
            with runner.open_bus(PORT, addresses) as bus:
                self.assertIs(type(bus.master), self.DPM1)
                self.assertTrue(medium.is_open)
                start = monotonic()
                code, message = runner.run(bus, runtime, addresses, duration,
                                           enable_outputs=enable, publish=publish)
        self.assertFalse(medium.is_open)
        self.assertEqual(code, 0, message)
        self.assertEqual(runtime.state()["mode"], "STOP")
        self.assertTrue(all(s["outputs"] == 0 for s in runtime.state()["stations"]))

        self.assertTrue(any(s["active"] == enable and station_state(s) == steady
                            for s in status[:-1]),
                        "Kein gültiger gemeinsamer E/A-Status beider Stationen")
        if enable:
            changed = {a: (CHANGED_INPUTS[a], CHANGED_OUTPUTS[a], True) for a in addresses}
            self.assertTrue(any(s["active"] and station_state(s) == changed for s in status[:-1]),
                            "Eingangswechsel an Station 6 nicht an Station 5 angekommen")
        else:
            self.assertFalse(any(snapshot["active"] for snapshot in status))
        self.assertFalse(status[-1]["active"])
        self.assertEqual(status[-1]["message"], message)
        final_inputs = CHANGED_INPUTS if enable else INPUTS
        self.assertEqual(station_state(status[-1]),
                         {a: (final_inputs[a], 0, False) for a in addresses})

        for address, station in medium.stations.items():
            with self.subTest(station=address):
                values = [word for _, word in station.outputs]
                self.assertTrue(values, "Kein Data_Exchange auf der virtuellen Leitung")
                self.assertEqual(values[0], 0, "Anlauf muss mit Null beginnen")
                self.assertEqual(set(values), {0, expected[address]})
                if enable:
                    self.assertTrue(any(t >= switched_at and t < start + duration
                                        and word == CHANGED_OUTPUTS[address]
                                        for t, word in station.outputs),
                                    "Geänderter Sollwert fehlt im zyklischen Busverkehr")
                # Toleranz am Übergang, nicht für die restliche Nullphase.
                tail = [(t, word) for t, word in station.outputs if t >= start + duration + 0.05]
                self.assertTrue(tail, "Kein Data_Exchange in der Nullphase")
                self.assertEqual({word for _, word in tail}, {0})
                self.assertGreaterEqual(tail[-1][0] - tail[0][0], 0.25,
                                        "Keine fortgesetzte Nullphase auf der Leitung")

    def test_station_crossing_and_shutdown(self):
        self.exercise(enable=True)

    def test_zero_only_and_shutdown(self):
        self.exercise(enable=False)

    def test_live_write_interlocks_inside_master_poll(self):
        from serial.serialutil import SerialBase

        addresses = tuple(INPUTS)
        for event, expected_code, expected_message in (
                ("stop", 1, "STOP"), ("deadline", 0, "Laufzeit beendet"),
                ("hardware", 1, "Live-Telegramm gesperrt")):
            with self.subTest(event=event):
                medium = VirtualSerial(self.dp, self.fdl)
                runtime = Runtime(addresses)
                runtime.set_program(PROGRAM)
                duration = 0.1
                now = 0.0
                active_pauses = 0
                before_stop = {}

                with patch.dict(sys.modules, {"libpilc.raspi_hat_conf": None}), \
                        patch.object(self.phy_serial.serial, "Serial", return_value=medium), \
                        patch("serial.serialutil.SerialBase", VirtualSerial if event == "hardware" else SerialBase):
                    with runner.open_bus(PORT, addresses) as bus:
                        send = bus.phy.sendData

                        def pause(delay):
                            nonlocal now, active_pauses
                            if bus.closing:
                                now += delay
                            else:
                                active_pauses += 1
                                if active_pauses >= 2000:
                                    self.fail("Kein Nichtnull-Sendeversuch im Poll")
                            sleep(delay)  # DPM1 und der PHY verwenden weiterhin Echtzeit.

                        def intervene(data, srd):
                            nonlocal now
                            frame = self.fdl.FdlTelegram.fromRawData(bytearray(data))
                            packet = self.dp.DpTelegram.fromFdlTelegram(frame, thisIsMaster=False)
                            if (not before_stop and srd and
                                    isinstance(packet, self.dp.DpTelegram_DataExchange_Req) and
                                    len(packet.du) == 2 and packet.du != runner.ZERO):
                                before_stop.update({a: len(station.outputs)
                                                    for a, station in medium.stations.items()})
                                if event == "stop":
                                    runtime.set_mode("STOP")
                                elif event == "deadline":
                                    now = duration  # Exakt an der Deadline; die Eingänge sind noch frisch.
                            return send(data, srd)

                        with patch.object(bus.phy, "sendData", side_effect=intervene):
                            code, message = runner.run(bus, runtime, addresses, duration, enable_outputs=True,
                                                       clock=lambda: now, pause=pause)
                self.assertEqual(code, expected_code, message)
                self.assertIn(expected_message, message)
                self.assertNotIn("Nulltransfer nicht bestätigt", message)
                self.assertEqual(set(before_stop), set(addresses), "Kein Nichtnull-Sendeversuch im Poll")
                self.assertEqual(runtime.mode, "STOP")
                for address, station in medium.stations.items():
                    self.assertGreater(before_stop[address], 0)
                    self.assertGreater(len(station.outputs), before_stop[address])
                    self.assertTrue(all(word == 0 for _, word in station.outputs))

    def test_priority_diagnosis_is_not_an_input_sample(self):
        addresses = (5, 6)
        medium = VirtualSerial(self.dp, self.fdl)
        original = medium.stations[5].reply
        def insist_diagnosis(frame, dp, fdl):
            raw = original(frame, dp, fdl)
            if medium.stations[5].outputs:
                return dp.DpTelegram_DataExchange_Con(da=2, sa=5,
                    fc=fdl.FdlTelegram.FC_DH, du=b"\xff\xff").toFdlTelegram().getRawData()
            return raw
        medium.stations[5].reply = insist_diagnosis
        runtime = Runtime(addresses)
        runtime.set_program("S5.Q0 := TRUE;")
        with patch.dict(sys.modules, {"libpilc.raspi_hat_conf": None}), \
                patch.object(self.phy_serial.serial, "Serial", return_value=medium):
            with runner.open_bus(PORT, addresses) as bus:
                code, message = runner.run(bus, runtime, addresses, 1, enable_outputs=True)
        self.assertNotEqual(code, 0)
        self.assertIn("Diagnose", message)
        self.assertTrue(all(word == 0 for s in medium.stations.values() for _, word in s.outputs))


if __name__ == "__main__":
    unittest.main(verbosity=2)
