"""Begrenzter lokaler PROFIBUS-DP-Prüfstand für ET 200L (0x0017).

DX-Antworten haben keine Transaktions-ID, Kurz-ACKs nicht einmal eine Adresse.
Die Zuordnung setzt einen exklusiv betriebenen, protokolltreuen Bus voraus;
beliebig verspätete Duplikate sind nicht beweisbar auszuschließen. Ohne
Busvalidierung bleiben reale Mehrstationen-Sollausgänge gesperrt.
"""

import argparse
from contextlib import contextmanager, ExitStack
import hashlib
import json
import math
import os
from pathlib import Path
import re
import signal
import sys
from tempfile import NamedTemporaryFile
from time import monotonic, sleep, time
from types import MappingProxyType
from typing import NamedTuple

from runtime import Runtime
from sentinel.services.console_output import check_output, write_line
from sentinel.profibus.live_wire import _pinned_port
from sentinel.projects.project_store import build_runtime, canonical_json
from sentinel.services.restart_lock import restart_lock
from sentinel.profibus.runner_shadow import ScanTiming, ShadowTrace


MASTER = 2
IDENT = 0x0017
ZERO = bytes(2)
WATCHDOG_MS = 1000
BAUD = 19200
CONFIG_BYTES = (0x21, 0x11)
USER_PARAMS = bytes(5)
MIN_TSDR = 30
SYNC_SECONDS = 4.0
INPUT_TIMEOUT = 0.30
ZERO_SECONDS = 0.60
MAX_PROJECT_BYTES = 65536
_LOCK_ROOT = Path("/var/lib/sentinel-dp-runner")
_LOCK_NAME = ".sentinel-dp-runner.lockout"
_VAR_UNSUPPORTED = (
    "VAR-Deklarationen sowie eigene Definitionen mit FUNCTION oder FUNCTION_BLOCK "
    "sind im PROFIBUS-DP-Runner nicht erlaubt."
)


class RunnerError(Exception):
    pass


class _RunDeadline(Exception):
    """Reguläres Laufzeitende, auch wenn es erst beim Sendeversuch auffällt."""


class _RunSignal(Exception):
    """Das Abbruchsignal beendet auch einen bereits laufenden Poll."""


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
    return decode_project(raw)


def decode_project(raw: bytes):
    """Prüft dasselbe V1-Ziel wie die CLI, ohne Pfad oder Bus zu öffnen."""
    if len(raw) > MAX_PROJECT_BYTES:
        raise ValueError("Projekt ist größer als 64 KiB.")
    obj = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_keys)
    if isinstance(obj, dict) and ("graph" in obj or obj.get("version") in (3, 4, 5)):
        raise ValueError("Grafische Projekte (KOP/FUP/SFC) sind nur im Simulator erlaubt, nicht im PROFIBUS-DP-Runner.")
    if not isinstance(obj, dict) or set(obj) != {"version", "addresses", "program"}:
        raise ValueError("Projektfelder müssen version, addresses und program sein.")
    if type(obj["version"]) is not int or obj["version"] != 1:
        raise ValueError("Projektversion muss die Ganzzahl 1 sein.")
    del obj["version"]
    runtime = build_runtime(obj)
    if runtime.uses_locals:
        raise ValueError(_VAR_UNSUPPORTED)
    try:
        runtime.program_text.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError("V1-Zieltext enthält ungültige Unicode-Zeichen.") from exc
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
        self._before_live_send = None
        self._before_zero_send = None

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

    def _write_frame(self, write, frame, *, dx_address=None, dx_payload=None, check_length=True):
        # Ausführung erst an der Schreibgrenze, auch für im PHY gepufferte Frames.
        if dx_payload is not None and dx_payload != ZERO:
            guard = self._before_live_send
            if self.closing or guard is None:
                raise RunnerError(f"Station {dx_address}: Live-Telegramm gesperrt.")
            guard(dx_address, dx_payload)
        if self.closing and self._before_zero_send is not None:
            self._before_zero_send()
        try:
            written = write(frame)
            if check_length and written != len(frame):
                raise OSError("Serielles Telegramm nicht vollständig geschrieben.")
        except BaseException:
            # Eine Guard-Ablehnung (oben) kann dagegen keine Antwort erzeugen.
            if dx_address is not None:
                self.ambiguous_dx.add(dx_address)
            raise

    def poll(self, outputs, *, before_live_send=None):
        """Der Guard gilt nur in diesem Poll; er verweigert per Exception."""
        self.zero_sample = None
        staged_out = {}
        for address in self.registered:
            # Während Set_Prm/Chk_Cfg darf kein anderer Slave antworten.
            data = (None if not self.closing and self.starting not in (None, address)
                    else outputs[address].to_bytes(2, "little"))
            staged_out[address] = data
            self.slaves[address].setMasterOutData(data)
        before = {a: self.slave_state(a).getState() for a in self.registered}

        def check_live_send(address, payload):
            before_live_send()
            if payload != staged_out.get(address):
                raise RunnerError(f"Station {address}: Live-Telegramm weicht vom aktuellen Sollwort ab.")

        self._before_live_send = check_live_send if before_live_send is not None else None
        try:
            slave = self.master.run()
        finally:
            self._before_live_send = None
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
def open_bus(port, addresses, *, stop_requested=lambda: False):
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
            # Die DP-Konvertierung kann auch FDL_Status als DX-Typ erkennen.
            srd_func = (bool(frame.fc & FdlTelegram.FC_REQ) and
                        (frame.fc & FdlTelegram.FC_REQFUNC_MASK) in
                        (FdlTelegram.FC_SRD_LO, FdlTelegram.FC_SRD_HI))
            dx = isinstance(packet, DpTelegram_DataExchange_Req) and (srd_func or bool(packet.du))
            if dx and (not srd_func or not srd or len(packet.du) != len(ZERO)):
                raise RunnerError(f"Station {address}: ungültiger Data_Exchange-Request.")
            nonzero_dx = dx and packet.du != ZERO
            ack = isinstance(packet, (DpTelegram_SetPrm_Req, DpTelegram_ChkCfg_Req))
            if bus.closing and not dx:
                return  # Keine Wiederinitialisierung im Nullbetrieb.
            if nonzero_dx and (bus.closing or (hardware and len(addresses) > 1)):
                raise RunnerError(f"Station {address}: Live-Telegramm gesperrt.")
            if ack and (address != bus.starting or bus.pending_ack is not None):
                raise RunnerError(f"Station {address}: Kurz-ACK nicht eindeutig zuordenbar.")
            if (ack or (dx and bus.closing)) and (
                    getattr(serial_port, "in_waiting", 0) or
                    getattr(self, "_CpPhySerial__rxBuf", b"")):
                # Bereits sichtbare RX-Daten können nicht zu diesem Request gehören.
                if ack:
                    raise RunnerError(f"Station {address}: RX-Daten vor Kurz-ACK-Anforderung.")
                bus.ambiguous_dx.add(address)
            if dx and address in bus.pending_dx:
                if not bus.closing:
                    raise RunnerError(f"Station {address}: voriger Data_Exchange unbeantwortet.")
                # Nulltransfer versuchen, aber die nächste Antwort kann noch
                # vom alten Request stammen; dieser Lauf ist nicht beweisbar.
                bus.ambiguous_dx.add(address)
            try:
                write = getattr(serial_port, "write", None)
                check_length = write is not None
                if check_length:
                    # CpPhySerial 1.13 verschweigt unter Umständen einen
                    # verworfenen oder nur teilweise geschriebenen Frame.
                    if getattr(self, "_CpPhySerial__discardTimeout", None) is not None:
                        if dx:
                            bus.ambiguous_dx.add(address)
                        raise OSError("Serielles Telegramm nicht vollständig geschrieben.")
                else:
                    send = super().sendData  # In-Memory-PHY ohne serielles write().
                    write = lambda data: send(data, srd)
                bus._write_frame(write, telegramData, dx_address=address if dx else None,
                                 dx_payload=packet.du if dx else None, check_length=check_length)
            except PhyError as exc:
                # DPM1 würde PhyError intern abfangen und erneut senden.
                raise OSError(str(exc)) from exc
            if dx:
                bus.pending_dx[address] = bus.closing
            if ack:
                bus.pending_ack = address

    def check_open():
        if stop_requested():
            raise RunnerError("Abbruchsignal während der Busöffnung.")

    check_open()
    phy = CheckedSerial(port)
    try:
        # CpPhySerial 1.13 öffnet bereits im Konstruktor. pySerial hält die
        # kooperative Sperre auch beim erneuten Öffnen durch setConfig().
        check_open()
        serial_port = phy._CpPhySerial__serial
        hardware = isinstance(serial_port, SerialBase)
        if hasattr(serial_port, "write"):
            serial_port.exclusive = True
        serial_port.write_timeout = 0.05
        configure = phy.setConfig
        check_open()
        configure(baudrate=BAUD)
        check_open()
        master = DPM1(phy, MASTER)
        master.dpTrans = CheckedTransceiver(master.fdlTrans, thisIsMaster=True)
        slaves = {}
        for address in addresses:
            slave = DpSlaveDesc()
            slave.slaveAddr = slave.setPrmTelegram.da = slave.chkCfgTelegram.da = address
            slave.identNumber = slave.setPrmTelegram.identNumber = IDENT
            slave.inputSize = slave.outputSize = len(ZERO)
            slave.setCfgDataElements([DpCfgDataElement(x) for x in CONFIG_BYTES])
            slave.setUserPrmData(USER_PARAMS)
            slave.setWatchdog(WATCHDOG_MS)
            slave.setPrmTelegram.minTSDR = MIN_TSDR
            slaves[address] = slave
        bus = DPBus(phy, master, slaves)
        bus.register_next()
        check_open()
        master.initialize()
        yield bus
    finally:
        phy.close()


def _check_start_image(runtime, addresses, *, running=False):
    try:
        if runtime.confirms_start(addresses, running=running) is True:
            return
    except Exception:
        pass
    raise RunnerError("Unbenutzter Kern-STOP oder Nullabbild vor Laufbeginn nicht bestätigt.")


class _Target(NamedTuple):
    """Eine Bindung für Vorprüfung, Busöffnung und optionale Meldungen."""

    addresses: tuple
    program: str
    plan: tuple
    digest: str

    @classmethod
    def capture(cls, runtime):
        addresses = runtime.addresses
        program = runtime.program_text
        plan = runtime.stateless_assignments()
        raw = canonical_json(dict(version=1, addresses=addresses, program=program))
        return cls(addresses, program, plan, hashlib.sha256(raw).hexdigest())

    def matches(self, runtime):
        return (runtime.program_text is self.program and runtime.addresses == self.addresses
                and not runtime.uses_locals and runtime.stateless_assignments() is self.plan)

    def check_start(self, runtime, addresses):
        _check_start_image(runtime, addresses)
        if not self.matches(runtime) or addresses != self.addresses:
            raise RunnerError("Geprüftes Runner-Ziel oder STOP-Zustand vor Laufbeginn geändert.")


def _status_writer(save, runtime, target=None):
    """Nur für das geladene V1-CLI-Ziel, nicht für beliebige Simulatorprojekte."""
    if target is None:
        target = _Target.capture(runtime)

    def publish(status, *, final=False):
        if (not target.matches(runtime) or
                tuple(row["address"] for row in status["stations"]) != target.addresses):
            reason = "Geladenes Runner-Ziel passt nicht zur Statusmeldung."
            if final:
                # Die alte laufende Meldung durch den inaktiven Abschluss
                # ohne Zielbeleg ersetzen. Keine erneute Busfreigabe.
                save(dict(status, message=f"{status['message']} {reason}"))
            raise RunnerError(reason)
        save(dict(status, target_sha256=target.digest))

    return publish


def _check_status_path(path, project):
    if (path.suffix != ".json" or path.is_symlink() or path.resolve() == project.resolve()
            or (path.exists() and (not path.is_file() or path.samefile(project)))):
        raise ValueError("--status-file muss eine separate lokale .json-Datei sein.")


@contextmanager
def _status_destination(path, project, parent):
    """Alle temporären Dateien und Ersetzungen im selben geprüften Ordner."""
    fd = os.open(path.parent, os.O_DIRECTORY | os.O_PATH | os.O_CLOEXEC)
    try:
        anchored = Path(f"/proc/self/fd/{fd}") / path.name

        def check_parent():
            if not os.path.samestat(parent, path.parent.stat()):
                raise RunnerError("Ordner der Statusdatei geändert.")

        def save(data):
            check_parent()
            atomic_status(anchored, data)
            check_parent()

        if not os.path.samestat(parent, os.fstat(fd)):
            raise RunnerError("Ordner der Statusdatei geändert.")
        _check_status_path(anchored, project)
        yield save
    finally:
        os.close(fd)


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


_FAILURES = (Exception, KeyboardInterrupt, SystemExit)


class _TimeError(RunnerError):
    """Ohne gültige Uhr oder Restzeit darf kein weiterer Nullpoll beginnen."""


class _Clock:
    def __init__(self, read):
        self.read = read
        self.last = 0

    def __call__(self):
        try:
            now = self.read()
            valid = type(now) in (int, float) and math.isfinite(now) and now >= 0
        except _FAILURES as exc:
            raise _TimeError("Runner-Uhr nicht lesbar.") from exc
        if not valid:
            raise _TimeError("Ungültige Runner-Uhr.")
        if now < self.last:
            raise _TimeError("Rückläufige Runner-Uhr.")
        self.last = now
        return now


def _reason(exc):
    if isinstance(exc, SystemExit):
        return "SystemExit"
    try:
        return str(exc) or type(exc).__name__
    except _FAILURES:
        return type(exc).__name__


class _StopProof:
    """Ein Abschlussergebnis bis zum Entsperren, unabhängig von den Busantworten."""

    def __init__(self, runtime, addresses):
        self.runtime = runtime
        self.addresses = tuple(addresses)
        self.generation = None
        self.cancelled = False
        self.scans = None
        self.inputs = None
        self.error = None

    def check(self):
        if self.error is not None:
            return False
        try:
            if self.runtime.confirms_stop(self.addresses, self.generation,
                                          inputs=self.inputs, scans=self.scans) is True:
                return True
        except _FAILURES:
            pass
        self.error = "Kern-STOP und Nullabbild nicht bestätigt."
        # Ein Resetversuch, niemals den Erfolg nachholen oder den Bus neu starten.
        try:
            self.runtime.set_mode("STOP")
        except _FAILURES:
            self.error += " Erneuter STOP fehlgeschlagen."
        return False

    def result(self, code, message):
        if self.check():
            return code, message
        if self.error not in message:
            message += " " + self.error
        return 1, message


def _shutdown(bus, runtime, zeros, clock, pause, proof, expected_generation, before_stop):
    """STOP vor dem Verwerfen der Queue, danach das volle Fenster für Nulltransfers."""
    confirmed = set()
    errors = []
    end = None

    def check_time():
        if end is None or clock() >= end:
            raise _TimeError("Zeitgrenze der Nullphase erreicht.")

    try:
        started = clock()
    except _FAILURES as exc:
        errors.append(exc)
        started = None
    try:
        # Auch im Nullbetrieb muss genau dieser STOP die Generation erhöhen.
        proof.generation = runtime.stop_generation
        if expected_generation is not None and proof.generation != expected_generation:
            errors.append(RunnerError("Unerwarteter Runtime-STOP vor der Nullphase."))
    except _FAILURES as exc:
        errors.append(exc)
    if before_stop is not None:
        # Die erste Abschalt-Uhrabfrage darf keine zusätzliche Übernahme
        # verbergen. Auch bei Widerspruch STOP und Nullversuche fortsetzen.
        try:
            before_stop()
        except _FAILURES as exc:
            errors.append(exc)
    try:
        runtime.set_mode("STOP")
    except _FAILURES as exc:
        errors.append(exc)
    proof.check()
    if isinstance(bus, DPBus):
        bus._before_zero_send = check_time
    try:
        # Auch ohne Uhr die alte Sendewarteschlange sperren und verwerfen.
        bus.discard_pending()
        proof.check()
        ready = clock()
        if started is not None and ready >= started + ZERO_SECONDS:
            errors.append(_TimeError("Umstellung auf Nullbetrieb zu spät."))
        # Langsame Vorbereitung ist kein Grund, den bisherigen Nullversuch
        # zu verkürzen. Keine Erneuerung des Fensters nach dem ersten Poll.
        end = ready + ZERO_SECONDS
        check_time()
        first_error = None
        commands = MappingProxyType(zeros)
        # Auch eine stehengebliebene Uhr darf den Abschluss nicht endlos
        # verlängern. Jeder Poll fordert eine Pause von 1 ms an.
        for _ in range(1 + math.ceil(ZERO_SECONDS / 0.001)):
            if clock() >= end:
                break
            try:
                sample = bus.poll(commands)
                if sample is not None:
                    a, data = sample
                    if (type(a) is not int or a not in zeros or
                            not isinstance(data, (bytes, bytearray)) or len(data) != len(ZERO)):
                        raise RunnerError(f"Station {a}: ungültige Antwort in der Nullphase.")
            except _TimeError:
                raise
            except _FAILURES as exc:
                # Weiter null versuchen, aber den ersten Fehler nicht
                # durch eine spätere Antwort oder einen Folgefehler löschen.
                if first_error is None:
                    first_error = exc
                    errors.append(exc)
                sample = None
            proof.check()
            check_time()
            if sample is not None:
                confirmed.add(a)
            pause(0.001)
        else:
            if clock() < end:
                raise _TimeError("Kein ausreichender Fortschritt der Runner-Uhr.")
    except _FAILURES as exc:
        errors.append(exc)
    finally:
        end = None  # Keine weitere Schreibfreigabe nach Verlassen der Nullphase.
    if isinstance(bus, DPBus):
        # Auch nach einer zunächst eindeutigen Antwort kann ein späterer
        # ausstehender Request die weitere Zuordnung unklar machen.
        confirmed.difference_update(bus.ambiguous_dx)
    proof.check()
    return confirmed, errors


def run(bus, runtime, addresses, duration, *, enable_outputs=False, publish=None, publish_final=None, shadow=None,
        stop_requested=lambda: False, clock=monotonic, pause=sleep, expected_target=None, _proof=None):
    """Ein Lauf ohne Wiederfreigabe. Nach discard_pending liefert poll nur bestätigte Nulltransfers."""
    deadline_reached = _RunDeadline()
    zeros = dict.fromkeys(addresses, 0)
    latest_inputs = zeros.copy()
    outputs = MappingProxyType(zeros.copy())  # Unabhängig vom Nullabschluss.
    scans = 0
    calculated = stamp = None
    proof = _StopProof(runtime, addresses)
    evaluate = enable_outputs or shadow is not None
    # Die CLI bindet immer ein V1-Ziel. Nur ein direkter reiner Nullbetrieb
    # darf wie bisher einen laufenden Kern vor seinem ersten STOP-Tick anhalten.
    check_start = evaluate or expected_target is not None
    last_seen = {}
    round_inputs = {}
    ready = False
    clock = _Clock(clock)
    timing = ScanTiming() if publish is not None or publish_final is not None else None

    def confirm_run():
        if not scans:
            return
        if (runtime.confirms_words(inputs=proof.inputs.copy(), outputs=calculated.copy(), scans=scans) is not True
                or runtime.addresses != proof.addresses or runtime.confirms_run_at(stamp) is not True):
            raise RunnerError("RUN-Scan, E/A-Abbild oder Übernahmezeit nicht bestätigt. STOP erforderlich.")

    def check_held():
        if Runtime.holds_run_image(runtime, proof.addresses, proof.inputs, calculated, scans, stamp) is not True:
            raise RunnerError("RUN-Scan oder gehaltenes E/A-Abbild überholt. STOP erforderlich.")

    def report(active, message, now, closed=False):
        send = publish_final if closed and publish_final is not None else publish
        if send is not None:
            # Busstatus ist keine Scanrunde: Er zeigt die jüngsten Einzelantworten.
            status = dict(timestamp=time(), active=active, message=message, scan_timing=timing.snapshot(),
                          stations=[dict(address=a, inputs=latest_inputs[a], outputs=outputs[a],
                                         online=not closed and a in last_seen and
                                         now < last_seen[a] + INPUT_TIMEOUT) for a in addresses])
            if not closed and scans:
                active_time(require_round=True)
            elif closed and not proof.check():
                status = dict(timestamp=status["timestamp"], active=False, stations=[],
                              message=proof.result(1, message)[1])
            send(status)

    def active_time(*, require_round=False, writing=False):
        if stop_requested():
            raise _RunSignal
        now = clock()
        # Auch ein Signal während der Zeitabfrage sperrt diesen Schreibversuch.
        if stop_requested():
            raise _RunSignal
        if writing:
            # Auch die letzte Abbruchabfrage verbraucht Zeit. Das Signal
            # der CLI bleibt bis zur Übergabe separat ablesbar.
            now = clock()
        # Auch Aufrufer ohne CLI-Lader dürfen kein VAR-Programm betreiben.
        if runtime.uses_locals:
            raise RunnerError(_VAR_UNSUPPORTED)
        if native and shadow is None:
            raise RunnerError("Rust-Scankern nur im Prüfbetrieb mit Nullausgängen erlaubt.")
        # Auch zwei unterschiedliche Texte können denselben leeren Plan haben.
        if expected_target is not None and runtime.program_text is not expected_target.program:
            raise RunnerError("Geprüfter V1-Zieltext während des Laufs geändert.")
        if native != runtime.native_scan_bound or plan is not runtime.stateless_assignments():
            raise RunnerError("Programm oder Kernwahl während des Laufs geändert.")
        if evaluate and (startup_stop or
                         ((ready or require_round) and runtime.mode != "RUN") or
                         runtime.stop_generation != stop_generation):
            raise RunnerError("Runtime-STOP erkannt; keine Sollausgänge freigegeben.")
        if not evaluate and (check_start or ready or require_round) and runtime.mode != "STOP":
            raise RunnerError("Kein Runtime-STOP im Nullbetrieb.")
        if not ready and now >= sync_deadline:
            raise RunnerError("Synchronisations-Timeout: nicht alle Stationen antworten frisch.")
        if ready or require_round:
            for a in addresses:
                if now >= last_seen[a] + INPUT_TIMEOUT:
                    raise RunnerError(f"Station {a}: keine frischen Eingangsdaten.")
        if scans and (require_round or enable_outputs or now >= deadline):
            # Nach den fremden Rückrufen keine weitere Zustandsprobe oder
            # Uhrabfrage. Auch das Laufzeitende darf keinen Defekt verdecken.
            check_held()
        if proof.cancelled:
            raise _RunSignal
        if now >= deadline:
            raise deadline_reached
        return now

    def before_live_send():
        if shadow is not None or not enable_outputs or not ready:
            raise RunnerError("Keine Sollausgänge freigegeben.")
        confirm_run()
        active_time()
        confirm_run()
        # Die zweite Bestätigung selbst kann Zeit kosten oder STOP auslösen.
        active_time(writing=True)

    code = 0
    message = "Laufzeit beendet."
    failure = None
    interrupted = False
    try:
        if _proof is not None:
            if (type(_proof) is not _StopProof or _proof.runtime is not runtime
                    or _proof.addresses != proof.addresses or _proof.generation is not None
                    or _proof.error is not None):
                raise RunnerError("Falscher oder bereits benutzter Abschlussnachweis.")
            proof = _proof
        # Auch eine unterbrochene Kernabfrage nach Busöffnung erfordert den Nullabschluss.
        stop_generation = runtime.stop_generation
        startup_stop = stop_generation != 0 and runtime.mode == "STOP"
        native = runtime.native_scan_bound
        plan = None if runtime.uses_locals else runtime.stateless_assignments()
        # Bei einer Änderung während der Öffnung bleibt der reguläre
        # STOP-/Nullabschluss Pflicht. Danach schützt active_time den Plan.
        if expected_target is not None:
            expected_target.check_start(runtime, addresses)
        started = next_status = clock()
        deadline = started + duration
        sync_deadline = min(deadline, started + SYNC_SECONDS)
        if shadow is not None:
            if enable_outputs or not isinstance(shadow, ShadowTrace):
                raise RunnerError("Prüfbetrieb nur mit Aufzeichnung und ohne Ausgangsfreigabe.")
            shadow.claim()
            timing = shadow.timing
        running_message = ("Prüfbetrieb mit Nullausgängen." if shadow is not None else
                           "Ausgänge freigegeben." if enable_outputs else "Nullbetrieb.")
        while True:
            now = active_time()
            if publish is not None and now >= next_status:
                report(ready and enable_outputs,
                       running_message if ready else "Synchronisiere mit Nullausgängen.", now)
                next_status = now + 0.1
                # Eine Statusdatei darf keine verspätete Freigabe verursachen.
                active_time()
            if not ready and check_start:
                _check_start_image(runtime, addresses)
            sample = bus.poll(outputs, before_live_send=before_live_send)
            now = active_time()
            if not ready and check_start:
                _check_start_image(runtime, addresses)
            if sample is not None:
                a, data = sample
                if (type(a) is not int or a not in latest_inputs or
                        not isinstance(data, (bytes, bytearray)) or len(data) != len(ZERO)):
                    raise RunnerError(f"Station {a}: ungültige Eingangsdaten.")
                word = int.from_bytes(data, "little")
                latest_inputs[a] = word
                last_seen[a] = now
                round_inputs[a] = word
            if len(round_inputs) == len(addresses) and (
                    ready or all(now < last_seen[a] + INPUT_TIMEOUT for a in addresses)):
                if evaluate and not ready:
                    active_time()
                    _check_start_image(runtime, addresses)
                    runtime.set_mode("RUN", expected_stop_generation=0)
                    _check_start_image(runtime, addresses, running=True)
                elif not evaluate and runtime.mode != "STOP":
                    runtime.set_mode("STOP")
                # Pollzeit bleibt beim Eingang. Der Scan beginnt erst nach
                # Übernahme des vollständigen Bildes und ggf. RUN-Wechsel.
                now_ns = int(active_time(require_round=True) * 1_000_000_000)
                if not ready and check_start:
                    # Nach den fremden Uhr- und Abbruchcallbacks keine weitere
                    # Rückfrage zwischen Startbildprüfung und erstem Scan.
                    _check_start_image(runtime, addresses, running=evaluate)
                if native and now_ns >= 1 << 64:
                    raise RunnerError("Scanzeit außerhalb des Rust-Zeitbereichs.")
                # Der Kern bekommt nicht das Referenzbild der Busantworten.
                scanned = runtime.scan(round_inputs.copy(), now_ns=now_ns)
                proof.inputs = round_inputs  # Nächste Runde bekommt ein neues Wörterbuch.
                if evaluate:
                    if (type(scanned) is not dict or scanned.keys() != zeros.keys()
                            or any(type(a) is not int or type(q) is not int or not 0 <= q <= 65535
                                   for a, q in scanned.items())):
                        raise RunnerError("Ungültiges Sollabbild im RUN.")
                    scans += 1
                    stamp, calculated = now_ns, scanned.copy()
                    confirm_run()
                # Auch nach Uhr- und Abbruchabfrage noch dasselbe übernommene Bild verlangen.
                active_time(require_round=True)
                ready = True
                if shadow is not None:
                    # Nur der private Puffer erhält die Rechenergebnisse. Bus und Status bleiben null.
                    shadow.record(now_ns, {a: round_inputs[a] for a in addresses}, calculated.copy())
                else:
                    if timing is not None:
                        timing.add(now_ns)
                    if enable_outputs:
                        outputs = MappingProxyType(calculated)
                round_inputs = {}
            pause(0.001)
    except _RunDeadline as exc:
        if exc is not deadline_reached:
            code, failure = 1, exc
    except _RunSignal:
        interrupted = True
        code, message = 1, "Abbruchsignal erhalten."
    except _FAILURES as exc:
        code, failure = 1, exc
    finally:
        # Erst STOP und Nullanforderungen, dann Fehlertexte und Statusdatei.
        outputs = zeros
        # Fehlerpfade und die direkte Nullübernahme dürfen schon STOP ausgelöst haben.
        expected = stop_generation if check_start and not code else None
        if scans and not code:
            proof.scans = scans
        confirmed, errors = _shutdown(bus, runtime, zeros, clock, pause, proof, expected,
                                      check_held if proof.scans is not None else None)
    if failure is not None:
        message = f"Abbruch: {_reason(failure)}"
    if errors:
        code = 1
        message += " Fehler in der Nullphase: " + "; ".join(map(_reason, errors))
    if missing := zeros.keys() - confirmed:
        code = 1
        message += f" Nulltransfer nicht bestätigt: Station(en) {', '.join(map(str, sorted(missing)))}."
    try:
        if not interrupted and stop_requested():
            code, message = 1, f"{message} Abbruchsignal erhalten."
    except _FAILURES as exc:
        code, message = 1, f"{message} Abbruchprüfung fehlgeschlagen: {_reason(exc)}"
    code, message = proof.result(code, message)
    try:
        report(False, message, clock.last, closed=True)
    except _FAILURES as exc:
        code, message = 1, f"{message} Abschlussfehler: {_reason(exc)}"
    return proof.result(code, message)


def _load_expected(path, expected):
    from project_versions import read_regular_file

    if len(expected) != 1 or not re.fullmatch("[0-9a-f]{64}", expected[0]):
        raise ValueError("--expected-target-sha256 genau einmal mit 64 kleinen Hexadezimalzeichen angeben.")
    # Einmal von einem regulären, festgehaltenen Endpunkt laden. Kein
    # erneutes Öffnen des Projektnamens zwischen Vergleich und Ausführung.
    addresses, runtime = decode_project(read_regular_file(path, MAX_PROJECT_BYTES))
    target = _Target.capture(runtime)
    if target.digest != expected[0]:
        raise ValueError("V1-Ziel weicht von der erwarteten Prüfsumme ab. Kein Adapter geöffnet.")
    target.check_start(runtime, addresses)
    return addresses, runtime, target


def _failure(message):
    try:
        write_line(sys.stderr, message)
    except _FAILURES:
        pass  # Auch ohne funktionierende Fehlerausgabe kein Erfolg.
    return 1


def main(argv=None):
    output = sys.stdout
    try:
        # Bereits argparse kann isatty() an der Standardausgabe abfragen.
        check_output(output)
    except (OSError, ValueError) as exc:
        return _failure(f"PROFIBUS-Fehler: {exc}")
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("project", type=Path, help="Lokales Projekt-JSON (Version 1)")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--port", action="append", metavar="PFAD",
                        help="Expliziter absoluter serieller Gerätepfad (aktiver Bus)")
    action.add_argument("--check-target", action="store_true",
                        help="Nur V1-Ziel mit --expected-target-sha256 vergleichen, ohne Bus")
    parser.add_argument("--expected-target-sha256", action="append", metavar="HASH",
                        help="Erwartete Zielprüfsumme aus der STOP-Konsole oder der V1-Vorschau")
    parser.add_argument("--duration", type=float, metavar="SEKUNDEN",
                        help="Laufzeit inkl. Synchronisation: 1–60 s (Standard 5 s)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--enable-outputs", action="store_true", help="Echte Sollausgänge freigeben")
    mode.add_argument("--shadow", action="store_true",
                      help="Aktiver Bus mit Nullausgängen, Programm nur rechnerisch auswerten")
    parser.add_argument("--rust-scan", action="store_true",
                        help="Nur mit --shadow: lokalen Rust-Kern für größere V1-Programme verwenden")
    parser.add_argument("--status-file", type=Path, help="Optionale lokale JSON-Statusdatei")
    args = parser.parse_args(argv)
    if args.port and len(args.port) != 1:
        parser.error("--port darf nur einmal angegeben werden.")
    if args.check_target and (not args.expected_target_sha256 or args.status_file is not None
                              or args.duration is not None or args.enable_outputs or args.shadow or args.rust_scan):
        parser.error("--check-target erfordert --expected-target-sha256 und erlaubt keine Betriebsoptionen.")
    if args.rust_scan and not args.shadow:
        parser.error("--rust-scan ist nur mit --shadow und ohne Ausgangsfreigabe erlaubt.")
    try:
        if args.duration is None:
            args.duration = 5.0
        if not math.isfinite(args.duration) or not 1 <= args.duration <= 60:
            raise ValueError("--duration muss zwischen 1 und 60 Sekunden liegen.")
        expected = None
        if args.expected_target_sha256:
            addresses, runtime, expected = _load_expected(args.project, args.expected_target_sha256)
            if args.check_target:
                write_line(sys.stdout, "V1-Ziel stimmt überein. STOP · kein Adapter geöffnet, keine Gerätefreigabe.\n"
                           f"DP-Stationen: {', '.join(map(str, addresses))}\n"
                           f"Runner-Ziel SHA-256: {expected.digest}")
                return 0
        port = Path(args.port[0])
        if not port.is_absolute():
            raise ValueError("--port muss ein absoluter Pfad zu einem Zeichengerät sein.")
        if expected is None:
            addresses, runtime = load_project(args.project)
            # Auch ohne externen Sollhash dieses eine geladene Ziel festhalten.
            expected = _Target.capture(runtime)
            expected.check_start(runtime, addresses)
        if args.enable_outputs and len(addresses) > 1:
            raise ValueError("Reale Mehrstationen-Ausgänge bleiben ohne Busvalidierung gesperrt.")
        status_path = args.status_file
        if status_path is not None:
            status_parent = status_path.parent.stat()
            _check_status_path(status_path, args.project)
    except (OSError, ValueError, RecursionError, RunnerError) as exc:
        parser.error(str(exc))

    shadow = ShadowTrace() if args.shadow else None
    proof = _StopProof(runtime, addresses)

    def request_stop(signum, frame):
        proof.cancelled = True

    def stop_requested():
        return proof.cancelled

    def opening_stop():
        if not proof.cancelled:
            expected.check_start(runtime, addresses)
        return proof.cancelled

    message = None
    final_status = {}
    published = None
    code = 1

    def failed_status(save):
        # Kein bestätigtes Stationsabbild und kein Zielbeleg. Den alten
        # Aufnahmezeitpunkt auch bei nachträglicher Entwertung erhalten.
        if final_status:
            save(dict(timestamp=final_status["timestamp"], active=False, stations=[], message=message))

    def recheck():
        nonlocal code, message
        if proof.generation is None or proof.error is not None or proof.check():
            return
        if not code:
            message += " DP-Runner bleibt gesperrt. Vor Ort prüfen."
        code, message = proof.result(code, message)
        if published is not None:
            # Auch nach Schließen der Pfadkontexte, aber nur unter der Sperre:
            # eine fremde oder zwischenzeitlich geänderte Datei nicht ersetzen.
            from project_versions import read_regular_file

            with _status_destination(status_path, args.project, status_parent) as save:
                current = status_path.lstat()
                if os.path.samestat(published, current) and published.st_ctime_ns == current.st_ctime_ns:
                    original = dict(final_status, target_sha256=expected.digest)
                    raw = (json.dumps(original, ensure_ascii=False, allow_nan=False) + "\n").encode()
                    if read_regular_file(status_path, MAX_PROJECT_BYTES) == raw:
                        failed_status(save)

    def attempt(arm, paths):
        nonlocal code, message, published
        selection = None
        publish = None
        with ExitStack() as handlers:
            for sig in (signal.SIGINT, signal.SIGTERM):
                previous = signal.signal(sig, request_stop)
                handlers.callback(signal.signal, sig, previous)
            if status_path is not None:
                save = paths.enter_context(_status_destination(status_path, args.project, status_parent))
                publish = _status_writer(save, runtime, expected)
            if args.rust_scan:
                from sentinel.native.rust_scan import RustScan
                native = runtime.enable_rust_scan(RustScan(), verify_dp_words=True)
                selection = "Rust" if native else "Python (unterhalb der Rust-Schwelle)"
            if opening_stop():
                raise RunnerError("Abbruchsignal vor Busöffnung.")
            # Nur O_PATH, kein serielles Öffnen. Auch beim Konfigurieren
            # folgt der Treiber nicht erneut dem veränderlichen Portnamen.
            pinned = paths.enter_context(_pinned_port(str(port)))
            if opening_stop():
                raise RunnerError("Abbruchsignal vor Busöffnung.")
            arm()
            try:
                if status_path is not None:
                    # Erst nach exklusivem Erwerb: Ein abgewiesener Parallelstart
                    # darf die Meldung des laufenden Prozesses nicht überschreiben.
                    save(dict(timestamp=time(), active=False, stations=[],
                              message="Neuer Startversuch · Buslauf nicht bestätigt."))
                if opening_stop():
                    raise RunnerError("Abbruchsignal vor Busöffnung.")
                with open_bus(pinned, addresses, stop_requested=opening_stop) as bus:
                    code, message = run(bus, runtime, addresses, args.duration,
                                        enable_outputs=args.enable_outputs, publish=publish,
                                        publish_final=final_status.update if publish is not None else None,
                                        shadow=shadow, stop_requested=stop_requested, expected_target=expected,
                                        _proof=proof)
            except _FAILURES as exc:
                code = 1
                if message is None:
                    message = f"PROFIBUS-Fehler: {_reason(exc)}"
                else:
                    message += f" Fehler beim Schließen des Adapters: {_reason(exc)}"
        if proof.generation is not None or not code:
            code, message = proof.result(code, message)
        if proof.cancelled and code == 0:
            code, message = 1, f"{message} Abbruchsignal erhalten."
        if code:
            message += " DP-Runner bleibt gesperrt. Vor Ort prüfen."


        if final_status:
            final_status["message"] = message
            try:
                if proof.error is not None:
                    failed_status(save)
                else:
                    publish(final_status, final=True)
                    published = status_path.lstat()
                    recheck()
            except _FAILURES as exc:
                if not code:
                    message += " DP-Runner bleibt gesperrt. Vor Ort prüfen."
                code, message = 1, f"{message} Abschlussfehler: {_reason(exc)}"

        # Auch eine abgebrochene oder blockierte Ausgabe darf keinen
        # nachfolgenden Start freigeben. Erst nach dem Adapterabschluss.
        if sys.stdout is not output:
            raise RunnerError("Standardausgabe gewechselt.")

        def emit(line):
            recheck()
            if proof.error is None:
                try:
                    write_line(output, line)
                finally:
                    recheck()
            if proof.error is not None:
                raise RunnerError("Abschlussausgabe nicht bestätigt.")

        if code:
            write_line(sys.stderr, message)
        else:
            emit(message)
        if proof.error is None and selection is not None:
            emit(f"Scankern für den Prüfbetrieb: {selection}")
        if proof.error is None and shadow is not None and shadow.count:
            emit(shadow.report())

    def release():
        if code:
            return False
        recheck()
        if code:
            raise RunnerError("Keine Freigabe zum Wiederanlauf.")
        return True

    try:
        # run() meldet auch Fehler ohne Ausnahme. Nur Exitcode 0 nach dem
        # vollständigen Versuch darf den eigenen Eintrag wieder entfernen.
        with restart_lock(_LOCK_ROOT, _LOCK_NAME, "DP-Runner", RunnerError,
                          release_if=release) as arm, ExitStack() as paths:
            attempt(arm, paths)
        if not code and not proof.check():
            raise RunnerError(proof.error + " Sperre möglicherweise bereits entfernt.")
    except _FAILURES as exc:
        code = 1
        if message is None:
            message = f"PROFIBUS-Fehler: {_reason(exc)}"
        else:
            message += f" Abschlussfehler: {_reason(exc)} Sperrzustand vor Ort prüfen."
        return _failure(message)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
