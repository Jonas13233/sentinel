"""Begrenzter lokaler PROFIBUS-DP-Prüfstand für ET 200L (0x0017).

DX-Antworten haben keine Transaktions-ID, Kurz-ACKs nicht einmal eine Adresse.
Die Zuordnung setzt einen exklusiv betriebenen, protokolltreuen Bus voraus;
beliebig verspätete Duplikate sind nicht beweisbar auszuschließen. Ohne
Busvalidierung bleiben reale Mehrstationen-Sollausgänge gesperrt.
"""

import argparse
from contextlib import contextmanager
import json
import math
import os
from pathlib import Path
import signal
import sys
from tempfile import NamedTemporaryFile
from time import monotonic, sleep, time

from project_store import build_runtime


MASTER = 2
IDENT = 0x0017
ZERO = bytes(2)
WATCHDOG_MS = 1000
SYNC_SECONDS = 4.0
INPUT_TIMEOUT = 0.30
ZERO_SECONDS = 0.60
MAX_PROJECT_BYTES = 65536


class RunnerError(Exception):
    pass


def _unique_keys(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"Doppeltes JSON-Feld: {key!r}")
        obj[key] = value
    return obj


def load_project(path):
    if not path.is_file():
        raise ValueError("Projekt muss eine reguläre Datei sein.")
    with path.open("rb") as file:
        raw = file.read(MAX_PROJECT_BYTES + 1)
    if len(raw) > MAX_PROJECT_BYTES:
        raise ValueError("Projekt ist größer als 64 KiB.")
    obj = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_keys)
    if not isinstance(obj, dict) or set(obj) != {"version", "addresses", "program"}:
        raise ValueError("Projektfelder müssen version, addresses und program sein.")
    if type(obj["version"]) is not int or obj["version"] != 1:
        raise ValueError("Projektversion muss die Ganzzahl 1 sein.")
    del obj["version"]
    runtime = build_runtime(obj)
    return tuple(obj["addresses"]), runtime


class DPBus:
    def __init__(self, phy, master, slaves):
        self.phy, self.master, self.slaves = phy, master, slaves
        self.registered = []
        self.exchanged = set()
        self.closing = False
        self.pending_dx = {}
        self.ambiguous_dx = set()
        self.pending_ack = None
        self.zero_sample = None

    @property
    def starting(self):
        return (self.registered[-1] if self.registered and
                self.registered[-1] not in self.exchanged else None)

    def register_next(self):
        address = tuple(self.slaves)[len(self.registered)]
        self.master.addSlave(self.slaves[address])
        self.registered.append(address)

    def slave_state(self, address):
        return self.master._DpMaster__slaveStates[address]

    def poll(self, outputs):
        self.zero_sample = None
        for address in self.registered:
            # Während Set_Prm/Chk_Cfg darf kein anderer Slave antworten.
            data = (None if not self.closing and self.starting not in (None, address)
                    else outputs[address].to_bytes(2, "little"))
            self.slaves[address].setMasterOutData(data)
        before = {a: self.slave_state(a).getState() for a in self.registered}
        slave = self.master.run()
        if self.closing:
            # Nur der RX-Pfad kennt die Phase des wirklich gesendeten Requests.
            return self.zero_sample
        # isConnected() bleibt in 1.13 auch beim Wechsel DX -> WDXRDY wahr.
        for address, previous in before.items():
            state = self.slave_state(address)
            current = state.getState()
            if ((previous == state.STATE_DX and current != state.STATE_DX) or
                    (previous != state.STATE_INIT and current == state.STATE_INIT)):
                raise RunnerError(f"Station {address}: Data_Exchange verlassen oder Reinitialisierung.")
        if slave is None:
            return None
        data = slave.getMasterInData()
        if data is None:
            return None
        address = slave.slaveAddr
        if address == self.starting:
            self.exchanged.add(address)
            if len(self.registered) < len(self.slaves):
                self.register_next()
        return address, data

    def discard_pending(self):
        self.closing = True
        # DPM1 kann bereits gebaute Data_Exchange-Telegramme im PHY halten.
        # setMasterOutData(00 00) allein ersetzt diese NICHT.
        for address in self.slaves:
            self.phy.clearTxQueueAddr(address)


@contextmanager
def open_bus(port, addresses):
    # Kein pyprofibus-Import beim Projektimport oder in den Simulator-Tests.
    from pyprofibus.dp import (DpCfgDataElement, DpTelegram, DpTelegram_ChkCfg_Req,
                               DpTelegram_DataExchange_Con, DpTelegram_DataExchange_Req,
                               DpTelegram_SetPrm_Req, DpTelegram_SlaveDiag_Con, DpTransceiver)
    from pyprofibus.dp_master import DPM1, DpSlaveDesc
    from pyprofibus.fdl import FdlTelegram, FdlTelegram_ack
    from pyprofibus.phy import PhyError
    from pyprofibus.phy_serial import CpPhySerial
    from pyprofibus.version import VERSION_STRING
    from serial.serialutil import SerialBase

    if VERSION_STRING != "1.13":
        raise RunnerError("Dieser Runner benötigt pyprofibus 1.13.")

    class CheckedTransceiver(DpTransceiver):
        def poll(self, timeout=0.0):
            ok, telegram = super().poll(timeout)
            if not ok or telegram is None:
                return ok, telegram
            if isinstance(telegram, FdlTelegram_ack):
                if bus.closing or bus.pending_ack is None or bus.pending_ack != bus.starting:
                    return False, None
                state = bus.slave_state(bus.pending_ack)
                if state.getState() not in (state.STATE_WPRM, state.STATE_WCFG):
                    raise RunnerError(f"Station {bus.pending_ack}: Kurz-ACK außerhalb von Set_Prm/Chk_Cfg.")
                bus.pending_ack = None
                # 1.13 würde das nackte ACK sonst an alle Slaves verteilen.
                state.shortAckReceived = True
                return False, None
            if telegram.da != MASTER or telegram.sa not in bus.registered:
                return ok, telegram
            if isinstance(telegram, DpTelegram_SlaveDiag_Con):
                if telegram.identNumber != IDENT:
                    raise RunnerError(f"Station {telegram.sa}: unerwartete Identnummer "
                                      f"0x{telegram.identNumber:04X}.")
                if telegram.masterLock() or telegram.hasExtDiag():
                    raise RunnerError(f"Station {telegram.sa}: Slave-Diagnose meldet einen Fehler.")
            if isinstance(telegram, DpTelegram_DataExchange_Con):
                address = telegram.sa
                func = telegram.fc & FdlTelegram.FC_RESFUNC_MASK
                # Die DP-Konvertierung erkennt auch FDL_Status als DX-Typ.
                if func == FdlTelegram.FC_OK and not telegram.du:
                    state = bus.slave_state(address)
                    return (ok, telegram) if state.getState() == state.STATE_INIT else (False, None)
                phase = bus.pending_dx.pop(address, None)
                if func in (FdlTelegram.FC_DH, FdlTelegram.FC_RDH):
                    raise RunnerError(f"Station {address}: Data_Exchange fordert Diagnose (DH/RDH).")
                if phase is None or address in bus.ambiguous_dx:
                    return False, None
                if func != FdlTelegram.FC_DL or len(telegram.du) != len(ZERO):
                    bus.ambiguous_dx.add(address)
                    raise RunnerError(f"Station {address}: ungültige Data_Exchange-Antwort.")
                if phase:
                    bus.zero_sample = address, bytes(telegram.du)
            return ok, telegram

    class CheckedSerial(CpPhySerial):
        def sendData(self, telegramData, srd):
            # Hier (nicht bei DPM.pendingReq) verlässt das Telegramm die PHY-Queue.
            frame = FdlTelegram.fromRawData(bytearray(telegramData))
            packet = DpTelegram.fromFdlTelegram(frame, thisIsMaster=False)
            address = packet.da
            dx = srd and isinstance(packet, DpTelegram_DataExchange_Req) and len(packet.du) == len(ZERO)
            ack = isinstance(packet, (DpTelegram_SetPrm_Req, DpTelegram_ChkCfg_Req))
            if bus.closing and not dx:
                return  # Keine Wiederinitialisierung im Nullbetrieb.
            if ack and (address != bus.starting or bus.pending_ack is not None):
                raise RunnerError(f"Station {address}: Kurz-ACK nicht eindeutig zuordenbar.")
            if (ack or (dx and bus.closing)) and (
                    getattr(serial_port, "in_waiting", 0) or
                    getattr(self, "_CpPhySerial__rxBuf", b"")):
                # Bereits sichtbare RX-Daten können nicht zu diesem Request gehören.
                if ack:
                    raise RunnerError(f"Station {address}: RX-Daten vor Kurz-ACK-Anforderung.")
                bus.ambiguous_dx.add(address)
            if dx:
                if (bus.closing or (hardware and len(addresses) > 1)) and packet.du != ZERO:
                    raise RunnerError(f"Station {address}: Live-Telegramm gesperrt.")
                if address in bus.pending_dx:
                    if not bus.closing:
                        raise RunnerError(f"Station {address}: voriger Data_Exchange unbeantwortet.")
                    # Nulltransfer versuchen, aber die nächste Antwort kann noch
                    # vom alten Request stammen; dieser Lauf ist nicht beweisbar.
                    bus.ambiguous_dx.add(address)
            try:
                if hasattr(serial_port, "write"):
                    # CpPhySerial 1.13 verschweigt unter Umständen einen
                    # verworfenen oder nur teilweise geschriebenen Frame.
                    if (getattr(self, "_CpPhySerial__discardTimeout", None) is not None or
                            serial_port.write(telegramData) != len(telegramData)):
                        raise OSError("Serielles Telegramm nicht vollständig geschrieben.")
                else:
                    super().sendData(telegramData, srd)
            except BaseException as exc:
                if dx:
                    bus.ambiguous_dx.add(address)
                if isinstance(exc, PhyError):
                    # DPM1 würde PhyError intern abfangen und erneut senden.
                    raise OSError(str(exc)) from exc
                raise
            if dx:
                bus.pending_dx[address] = bus.closing
            if ack:
                bus.pending_ack = address

    phy = CheckedSerial(port)
    try:
        # CpPhySerial 1.13 öffnet bereits im Konstruktor. pySerial hält die
        # kooperative Sperre auch beim erneuten Öffnen durch setConfig().
        serial_port = phy._CpPhySerial__serial
        hardware = isinstance(serial_port, SerialBase)
        if hasattr(serial_port, "write"):
            serial_port.exclusive = True
        serial_port.write_timeout = 0.05
        phy.setConfig(baudrate=19200)
        master = DPM1(phy, MASTER)
        master.dpTrans = CheckedTransceiver(master.fdlTrans, thisIsMaster=True)
        slaves = {}
        for address in addresses:
            slave = DpSlaveDesc()
            slave.slaveAddr = slave.setPrmTelegram.da = slave.chkCfgTelegram.da = address
            slave.identNumber = slave.setPrmTelegram.identNumber = IDENT
            slave.inputSize = slave.outputSize = len(ZERO)
            slave.setCfgDataElements([DpCfgDataElement(x) for x in (0x21, 0x11)])
            slave.setUserPrmData(bytes(5))
            slave.setWatchdog(WATCHDOG_MS)
            slave.setPrmTelegram.minTSDR = 30
            slaves[address] = slave
        bus = DPBus(phy, master, slaves)
        bus.register_next()
        master.initialize()
        yield bus
    finally:
        phy.close()


def atomic_status(path, status):
    tmp = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                prefix=".dp-status-", delete=False) as file:
            tmp = Path(file.name)
            json.dump(status, file, ensure_ascii=False, allow_nan=False)
            file.write("\n")
        os.replace(tmp, path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def run(bus, runtime, addresses, duration, *, enable_outputs=False, publish=None,
        stop_requested=lambda: False, clock=monotonic, pause=sleep):
    """Ein Lauf ohne Wiederfreigabe. Nach discard_pending liefert poll nur bestätigte Nulltransfers."""
    stations = {a: dict(address=a, inputs=0, outputs=0, online=False) for a in addresses}
    zeros = dict.fromkeys(addresses, 0)
    outputs = zeros
    last_seen = {}
    new_inputs = set()
    ready = False
    started = next_status = clock()
    deadline = started + duration
    sync_deadline = min(deadline, started + SYNC_SECONDS)

    def report(active, message, now, closed=False):
        if publish is not None:
            for a, station in stations.items():
                station["online"] = (not closed and a in last_seen and
                                     now - last_seen[a] < INPUT_TIMEOUT)
                station["outputs"] = outputs[a]
            publish({"timestamp": time(), "active": active, "message": message,
                     "stations": [s.copy() for s in stations.values()]})

    def check(now):
        if ready:
            for a in addresses:
                if now - last_seen[a] >= INPUT_TIMEOUT:
                    raise RunnerError(f"Station {a}: keine frischen Eingangsdaten.")
        elif now >= sync_deadline:
            raise RunnerError("Synchronisations-Timeout: nicht alle Stationen antworten frisch.")

    code = 0
    message = "Laufzeit beendet."
    try:
        while not stop_requested():
            now = clock()
            check(now)
            if now >= deadline:
                break
            if now >= next_status:
                report(ready and enable_outputs,
                       ("Ausgänge freigegeben." if enable_outputs else "Nullbetrieb.")
                       if ready else "Synchronisiere mit Nullausgängen.", now)
                next_status = now + 0.1
                # Eine Statusdatei darf keine verspätete Freigabe verursachen.
                if stop_requested() or clock() >= deadline:
                    continue
                check(clock())
            sample = bus.poll(outputs)
            now = clock()
            check(now)
            if sample is not None:
                a, data = sample
                if not isinstance(data, (bytes, bytearray)) or len(data) != len(ZERO):
                    raise RunnerError(f"Station {a}: ungültige Eingangsdaten.")
                word = int.from_bytes(data, "little")
                stations[a]["inputs"] = word
                last_seen[a] = now
                new_inputs.add(a)
                for bit in range(16):
                    runtime.set_input(a, bit, bool(word & (1 << bit)))
            if not ready and all(a in last_seen and now - last_seen[a] < INPUT_TIMEOUT
                                 for a in addresses):
                ready = True
                runtime.set_mode("RUN" if enable_outputs else "STOP")
            if ready and len(new_inputs) == len(addresses):
                runtime.tick()
                if enable_outputs:
                    outputs = {s["address"]: s["outputs"] for s in runtime.state()["stations"]}
                new_inputs.clear()
            pause(0.001)
        if stop_requested():
            code, message = 1, "Abbruchsignal erhalten."
    except (Exception, KeyboardInterrupt) as exc:
        code, message = 1, f"Abbruch: {exc or type(exc).__name__}"
    finally:
        # Kein Tick und kein Dateizugriff vor bzw. während der Nullphase.
        outputs = zeros
        zero_error = None
        confirmed = set()
        try:
            bus.discard_pending()
            end = clock() + ZERO_SECONDS
            while clock() < end:
                try:
                    sample = bus.poll(zeros)
                    if sample is not None:
                        a, data = sample
                        if (a not in zeros or not isinstance(data, (bytes, bytearray)) or
                                len(data) != len(ZERO)):
                            raise RunnerError(f"Station {a}: ungültige Antwort in der Nullphase.")
                        if clock() < end:
                            confirmed.add(a)
                except Exception as exc:
                    zero_error = exc
                pause(0.001)
        except (Exception, KeyboardInterrupt) as exc:
            zero_error = exc
        if zero_error is not None:
            code, message = 1, f"{message} Fehler in der Nullphase: {zero_error}"
        if missing := zeros.keys() - confirmed:
            code = 1
            message += f" Nulltransfer nicht bestätigt: Station(en) {', '.join(map(str, sorted(missing)))}."
        try:
            runtime.set_mode("STOP")
            report(False, message, clock(), closed=True)
        except Exception as exc:
            code, message = 1, f"{message} Abschlussfehler: {exc}"
    return code, message


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("project", type=Path, help="Lokales Projekt-JSON (Version 1)")
    parser.add_argument("--port", required=True, help="Expliziter absoluter serieller Gerätepfad")
    parser.add_argument("--duration", type=float, default=5.0, metavar="SEKUNDEN",
                        help="Laufzeit inkl. Synchronisation: 1–60 s (Standard 5 s)")
    parser.add_argument("--enable-outputs", action="store_true", help="Echte Sollausgänge freigeben")
    parser.add_argument("--status-file", type=Path, help="Optionale lokale JSON-Statusdatei")
    args = parser.parse_args(argv)
    try:
        if not math.isfinite(args.duration) or not 1 <= args.duration <= 60:
            raise ValueError("--duration muss zwischen 1 und 60 Sekunden liegen.")
        port = Path(args.port)
        if not port.is_absolute() or not port.is_char_device():
            raise ValueError("--port muss ein absoluter Pfad zu einem Zeichengerät sein.")
        addresses, runtime = load_project(args.project)
        if args.enable_outputs and len(addresses) > 1:
            raise ValueError("Reale Mehrstationen-Ausgänge bleiben ohne Busvalidierung gesperrt.")
        status_path = args.status_file
        publish = None
        if status_path is not None:
            if (status_path.suffix != ".json" or not status_path.parent.is_dir() or
                    status_path.is_symlink() or status_path.resolve() == args.project.resolve() or
                    (status_path.exists() and
                     (not status_path.is_file() or status_path.samefile(args.project)))):
                raise ValueError("--status-file muss eine separate lokale .json-Datei sein.")

            def publish(status):
                atomic_status(status_path, status)
    except (OSError, ValueError, RecursionError) as exc:
        parser.error(str(exc))

    stopped = False

    def request_stop(signum, frame):
        nonlocal stopped
        stopped = True

    handlers = {sig: signal.signal(sig, request_stop) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        with open_bus(str(port), addresses) as bus:
            code, message = run(bus, runtime, addresses, args.duration,
                                enable_outputs=args.enable_outputs, publish=publish,
                                stop_requested=lambda: stopped)
    except Exception as exc:
        code, message = 1, f"PROFIBUS-Fehler: {exc}"
    finally:
        for sig, old_handler in handlers.items():
            signal.signal(sig, old_handler)
    print(message, file=sys.stderr if code else sys.stdout)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
