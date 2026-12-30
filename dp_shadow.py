"""Begrenzte Mischprofil-Prüfung. Ohne Port nur offline, keine Sollausgänge ungleich null."""

import argparse
from contextlib import nullcontext
from hashlib import sha256
from pathlib import Path
import secrets
import signal
import sys
from time import monotonic_ns
from types import MappingProxyType
from typing import NamedTuple

from sentinel.profibus.dp_diagnosis import (MixedDiagnosticLink, RustDiagnosis, UNBOUND, WATCHDOG,
                                             _DiagRequest, _Reply, matches_sd2)
from sentinel.services.console_output import write_line
from dp_profile import Layout, MAX_BYTES, ProfileScan, check, stop_private
from sentinel.profibus.live_wire import _pinned_port, _REPLY, _Stop, WireError
from project_versions import read_regular_file
from sentinel.profibus.runner_shadow import ShadowTrace
from runtime import ScanError
from sentinel.profibus.shadow_events import ShadowEvents, reason
from sentinel.profibus import shadow_lock


_SYNC_NS = 4_000_000_000
_FRESH_NS = 300_000_000
_RUN_NS = 10_000_000_000
_END_NS = 600_000_000


class _SetupRequest(NamedTuple):
    """Gebundener Dienst und Stationsplan vor dem Aufruf des Codecs."""

    da: int
    master: int
    fc: int
    dsap: int
    layout: Layout
    native: object

    purpose = "Einrichtungsanforderung"

    @property
    def service(self):
        return "Set_Prm" if self.dsap == 61 else "Chk_Cfg"

    @property
    def sizes(self):
        return (23,) if self.dsap == 61 else (13,)

    def accepts(self, raw):
        if (type(self.dsap) is not int or self.dsap not in (61, 62)
                or not matches_sd2(raw, self.master, self.da, self.fc, self.dsap, self.sizes[0])):
            return False
        ident = self.layout.ident
        if type(ident) is not int or ident not in (0x0017, 0x0015):
            return False
        if self.dsap == 61:
            # LOCK wie in pyprofibus 1.13, nur WD zusätzlich. Keine Gruppe,
            # fünf Nullparameter, insbesondere keine andere Watchdog-Basis.
            if (raw[9:13] != b"\x88\x64\x01\x1e" or int.from_bytes(raw[13:15], "big") != ident
                    or raw[15:21] != bytes(6)):
                return False
        elif tuple(raw[9:11]) != self.layout.config:
            return False
        if self.native is not None:
            try:
                valid = self.native(raw, self.master, self.da, self.fc, self.dsap, ident)
            except Exception as exc:
                raise WireError(f"S{self.da}: Rust-Prüfung für {self.service} fehlgeschlagen.") from exc
            if valid is not True:
                raise WireError(f"S{self.da}: {self.service} nicht durch Rust bestätigt.")
        return True


def _prepare_diag(plan, encode, check=None):
    """Erstdiagnose, Wiederholung und Bereitschaft vor der Bestätigung prüfen."""
    frames = {}
    for address in plan.addresses:
        try:
            block = encode(plan.master, address)
        except Exception as exc:
            raise WireError(f"S{address}: Rust-Diagnoseplan konnte nicht erstellt werden.") from exc
        if type(block) is not bytes or len(block) != 33:
            raise WireError(f"S{address}: Rust-Diagnoseplan unvollständig.")
        for i, fc in enumerate((0x6D, 0x5D, 0x7D)):
            raw = block[11*i:11*(i+1)]
            if _DiagRequest(address, plan.master, fc, check).accepts(raw) is not True:
                raise WireError(f"S{address}: Rust-Diagnoseplan widerspricht Slave_Diag.")
            frames[address, 60, fc] = raw
    return MappingProxyType(frames)


def _prepare_setup(plan, encode, check=None):
    """Je Station ein festes Paar nach zwei erfolgreichen Diagnoserunden."""
    frames = {}
    for address, layout in plan.stations:
        try:
            block = encode(plan.master, address, layout.ident)
        except Exception as exc:
            raise WireError(f"S{address}: Rust-Einrichtungsplan konnte nicht erstellt werden.") from exc
        if type(block) is not bytes or len(block) != 36:
            raise WireError(f"S{address}: Rust-Einrichtungsplan unvollständig.")
        for dsap, fc, raw in ((61, 0x7D, block[:23]), (62, 0x5D, block[23:])):
            expected = _SetupRequest(address, plan.master, fc, dsap, layout, check)
            if expected.accepts(raw) is not True:
                raise WireError(f"S{address}: Rust-Einrichtungsplan widerspricht {expected.service}.")
            frames[address, dsap, fc] = raw
    return MappingProxyType(frames)


class _PlannedService:
    """Nur der aktuelle FC aus _exchange kann den vorbereiteten Auftrag auswählen."""

    __slots__ = ("da", "fc", "_dsap", "_frames")

    def __init__(self, address, dsap, frames):
        self.da = address
        self._dsap = dsap
        self._frames = frames

    def toFdlTelegram(self):
        return self

    def getRawData(self):
        return self._frames[self.da, self._dsap, self.fc]


class _ZeroDX(NamedTuple):
    """Erwartung aus dem bestätigten Plan, nicht aus dem Bibliotheksobjekt."""

    da: int
    master: int
    fc: int
    width: int
    native: object

    service = "Data_Exchange"
    purpose = "Nullanforderung"
    sizes = (6, 11)

    def accepts(self, raw):
        if (type(raw) is not bytes or type(self.da) is not int or type(self.master) is not int
                or not 0 <= self.da <= 125 or not 0 <= self.master <= 125 or self.da == self.master
                or type(self.fc) is not int or self.fc not in (0x6D, 0x5D, 0x7D)
                or type(self.width) is not int or self.width not in (0, 2)):
            return False
        # Nur SD1 ohne DU bzw. SD2 mit genau zwei Nullbytes, keine SAPs.
        if self.width == 0:
            if len(raw) != 6 or raw[0] != 0x10:
                return False
            start = 1
        else:
            if len(raw) != 11 or raw[:4] != b"\x68\x05\x05\x68" or raw[7:9] != b"\0\0":
                return False
            start = 4
        if (raw[-1] != 0x16 or raw[start] != self.da or raw[start + 1] != self.master
                or raw[start + 2] != self.fc or sum(raw[start:-2]) % 256 != raw[-2]):
            return False
        if self.native is not None:
            try:
                valid = self.native(raw, self.master, self.da, self.fc, self.width)
            except Exception as exc:
                raise WireError(f"S{self.da}: Rust-Prüfung der Nullanforderung fehlgeschlagen.") from exc
            if valid is not True:
                raise WireError(f"S{self.da}: Nullanforderung nicht durch Rust bestätigt.")
        return True


def _prepare_dx(plan, encode, check=None):
    """Alle FC-Varianten vor dem Start prüfen; der Treiber prüft die Auswahl erneut."""
    frames = {}
    for address, layout in plan.stations:
        width = layout.output_bytes
        size = 6 if width == 0 else 11
        try:
            block = encode(plan.master, address, width)
        except Exception as exc:
            raise WireError(f"S{address}: Rust-DX-Plan konnte nicht erstellt werden.") from exc
        if type(block) is not bytes or len(block) != 3 * size:
            raise WireError(f"S{address}: Rust-DX-Plan unvollständig.")
        for i, fc in enumerate((0x6D, 0x5D, 0x7D)):
            raw = block[i * size:(i + 1) * size]
            if _ZeroDX(address, plan.master, fc, width, check).accepts(raw) is not True:
                raise WireError(f"S{address}: Rust-DX-Plan widerspricht der Nullanforderung.")
            frames[address, fc] = raw
    return MappingProxyType(frames)


class _PlannedDX:
    """Wie beim DP-Codec setzt nur _exchange das aktuelle Steuerfeld."""

    __slots__ = ("da", "fc", "_frames")

    def __init__(self, address, frames):
        self.da = address
        self._frames = frames

    def toFdlTelegram(self):
        return self

    def getRawData(self):
        return self._frames[self.da, self.fc]


class _RunTrace(ShadowTrace):
    """Höchstens 256 Runden. Nur Verweise auf geprüfte, unveränderliche Proben."""

    def __init__(self):
        super().__init__()
        self._confirmed = []

    def confirm_record(self, number, stamp, inputs, calculated):
        sample = self.samples[-1] if self.samples else None
        if (type(self.count) is not int or self.count != number or len(self.samples) != number
                or type(sample) is not tuple or len(sample) != 2 or type(sample[0]) is not int
                or sample[0] != stamp or type(sample[1]) is not tuple or len(sample[1]) != len(inputs)):
            raise WireError("Aufzeichnung der Rechenrunde nicht bestätigt.")
        for row, (address, iw) in zip(sample[1], inputs.items()):
            qw = calculated.get(address)
            if (type(row) is not tuple or len(row) != 3 or type(row[0]) is not int
                    or type(row[1]) is not int or type(row[2]) is not type(qw)
                    or row != (address, iw, qw)):
                raise WireError("Aufzeichnung der Rechenrunde nicht bestätigt.")
        if self._confirmed:
            delta = stamp - self._confirmed[-1][0]
            if len(self._confirmed) == 1:
                self._minimum = self._maximum = delta
            else:
                self._minimum = min(self._minimum, delta)
                self._maximum = max(self._maximum, delta)
        self._confirmed.append(sample)

    def intervals(self):
        # Aus bestätigten Startzeiten gegenprüfen, ohne pro Scan den
        # gesamten Verlauf zu durchlaufen. Auch der Bericht benutzt first.
        count = len(self._confirmed)
        first = self._confirmed[0][0]
        last = self._confirmed[-1][0]
        expected = None if count == 1 else (self._minimum, (last - first) / (count - 1), self._maximum)
        if (type(self.timing.first) is not int or self.timing.first != first
                or super().intervals() != expected):
            raise WireError("Startabstände der Rechenrunden nicht bestätigt.")
        return expected

    def stopped(self, scan, generation):
        count = len(self._confirmed)
        if (not count or type(self.count) is not int or self.count != count or len(self.samples) != count
                or any(old is not current for old, current in zip(self._confirmed, self.samples))):
            return False
        self.intervals()
        inputs = {a: iw for a, iw, _ in self._confirmed[-1][1]}
        return scan.stopped_at_zero(generation, inputs=inputs, scans=count)


def _confirm_stop(scan, generation=0, *, stop=False, trace=None):
    """Nur die private Berechnung prüfen. Ein Fehlschlag bleibt endgültig."""
    try:
        if stop:
            scan.stop()
        confirmed = scan.stopped_at_zero(generation) if trace is None else trace.stopped(scan, generation)
        if confirmed is True:
            return
    except (Exception, KeyboardInterrupt, SystemExit):
        pass
    # Auch ein unterbrochener STOP kann den Kern noch in RUN hinterlassen.
    # Nur das Rücksetzen nachholen, niemals Scan, Transfer oder Freigabe.
    try:
        scan.stop()
    except (Exception, KeyboardInterrupt, SystemExit):
        raise WireError("Kern-STOP und Nullabbild nicht bestätigt. Erneuter STOP fehlgeschlagen.") from None
    raise WireError("Kern-STOP und Nullabbild nicht bestätigt.")


def _require_ready(scan, cancel=None, *, shutdown_pending=False):
    if cancel is not None and cancel():
        raise _Stop()
    try:
        ready = scan.ready_at_zero()
    except Exception:
        ready = False
    if ready is True:
        if cancel is not None and cancel():
            raise _Stop()
        return
    # Den privaten Kern verwerfen, auch wenn der Reset noch gelingt.
    message = "Kein frischer Prüflauf. Kern-STOP und Start-Nullabbild nicht bestätigt."
    if not shutdown_pending:
        try:
            stop_private(scan.stop)
        except Exception:
            raise WireError(message + " Rücksetzen fehlgeschlagen.") from None
    raise WireError(message)


class _SetupLink(MixedDiagnosticLink):
    """Gemeinsame Stationskonfiguration und Prüfung der DX-Antwortbytes."""

    def _ack(self, request, expected):
        frame = self._exchange(request, expected=expected, short_ack=True)
        if frame is None:
            raise WireError(f"S{expected.da}: Kurzquittung fehlt.")
        self._accepted(expected)

    def _configure(self, address, layout, setup_plan):
        if type(address) is not int or (address, layout) not in self._plan.stations:
            raise WireError("Einrichtungsziel nicht im Prüfplan.")
        dp = self._dp
        expected = _SetupRequest(address, self._plan.master, self._fc.get(address, 0x6D),
                                 61, layout, self.setup_check)
        if setup_plan is None:
            prm = dp.DpTelegram_SetPrm_Req(address, self._master)
            prm.identNumber = layout.ident
            prm.stationStatus |= prm.STA_WD
            prm.wdFact1, prm.wdFact2, prm.minTSDR = 100, 1, 30
            prm.addUserPrmData(bytes(5))
        else:
            prm = _PlannedService(address, expected.dsap, setup_plan)
        self._ack(prm, expected)
        self._guard()
        expected = _SetupRequest(address, self._plan.master, self._fc.get(address, 0x6D),
                                 62, layout, self.setup_check)
        if setup_plan is None:
            cfg = dp.DpTelegram_ChkCfg_Req(address, self._master)
            for value in layout.config:
                cfg.addCfgDataElement(dp.DpCfgDataElement(value))
        else:
            cfg = _PlannedService(address, expected.dsap, setup_plan)
        self._ack(cfg, expected)

    def _frames(self, raw, address):
        decode = self._dx_input
        if decode is not self._start_dx_input:
            self._activity("Rust-DX-Empfang während des Prüflaufs geändert.")
        frame = super()._frames(raw, address)
        # Nur die beiden als Eingangsdaten nutzbaren DX-Formate. Fehlende
        # oder zu kurze Antworten behandelt weiterhin _round als DP-Fehler.
        raw_dx = (len(raw) in (11, 13) and raw[0] == 0x68
                  and raw[4:7] == bytes((self._master, address, 8)))
        if frame.fc != 8 or frame.dae or frame.sae or len(frame.du or b"") not in (2, 4):
            if raw_dx:
                self._activity(f"S{address}: DX-Antwort vom Decoder nicht bestätigt.")
            return frame
        # SD2 ohne SAPs, Gegenrichtung zur Nullanforderung. Nicht allein
        # auf die veränderliche DU des Decoders oder optionale FFI vertrauen.
        du = frame.du
        if type(du) not in (bytes, bytearray) or len(du) not in (2, 4):
            self._activity("Ungültiges DX-Datenfeld.")
        payload = bytes(du)
        size = len(payload) + 3
        if (type(frame.sd) is not int or frame.sd != 0x68
                or len(raw) != size + 6 or raw[:4] != bytes((0x68, size, size, 0x68))
                or raw[4:7] != bytes((self._master, address, 8)) or raw[7:-2] != payload
                or raw[-2] != sum(raw[4:-2]) % 256 or raw[-1] != 0x16):
            self._activity(f"S{address}: DX-Eingangsdaten widersprechen dem Empfangsrahmen.")
        if decode is not None:
            try:
                native = decode(bytes(raw), self._master, address)
            except Exception as exc:
                raise WireError(f"S{address}: Rust-DX-Empfang fehlgeschlagen.") from exc
            if self._dx_input is not decode or type(native) is not bytes or native != payload:
                self._activity(f"S{address}: DX-Eingangsdaten nicht durch Rust bestätigt.")
            payload = native
        return _Reply(0x68, self._master, address, 8, b"", b"", payload)


class _ShadowLink(_SetupLink):
    """Eigener, einmaliger Buskontext. Die E/A-Methode nimmt keinen Sollwert an."""

    _standard_only = True
    zero_check = None
    dx_plan = None
    companion = None
    setup_check = None

    def __init__(self, port, scan, events=None, progress=None, *, dx_input=None):
        super().__init__(port, scan.plan)
        if dx_input is not None and not callable(dx_input):
            raise WireError("Rust-DX-Empfang nicht gebunden.")
        self._dx_input = self._start_dx_input = dx_input
        self._events = events
        self._progress = progress
        self._scan = scan
        self._start_scan = scan
        self._stations = self._plan.stations
        self._used = False
        self._cancel = None

    def _check_start(self, *, shutdown_pending=False):
        if self._dx_input is not self._start_dx_input:
            raise WireError("Rust-DX-Empfang vor Start geändert.")
        if self._scan is not self._start_scan or self._scan.plan is not self._plan:
            raise WireError("Prüfkern oder Stationsplan bei der Startprüfung ersetzt.")
        _require_ready(self._scan, self._cancel, shutdown_pending=shutdown_pending)

    def _open_cancel(self):
        # Aufruf durch den Transport direkt nach dem Auflösen von Serial.
        self._check_start()
        return False

    def _mark(self, phase, **details):
        if self._events is not None:
            self._events.mark(phase, **details)

    def __exit__(self, *args):
        try:
            return super().__exit__(*args)
        except (Exception, KeyboardInterrupt, SystemExit) as exc:
            self._mark("Schließen des Adapters fehlgeschlagen", error=exc)
            raise

    def _planned_diag(self, address, frames, phase_fc):
        expected = self._diag_expectation(address)
        if expected.fc != phase_fc:
            raise WireError(f"S{address}: Steuerfeld passt nicht zur Diagnosephase.")
        request = _PlannedService(address, 60, frames)
        frame = self._exchange(request, diagnostic=True, expected=expected)
        if frame is None:
            return None
        diagnosis = self._decode_diag(address, frame)
        self._accepted(expected)
        return diagnosis

    def _verify(self, a, layout, *, ready, diag_plan, phase_fc):
        self._guard()
        if ready and not self._verified:
            # Schon die erste Bereitschaftsantwort kann im Decoder warten.
            # Das 300-ms-Fenster beginnt daher vor ihrer Anforderung.
            self._budget(min(self._deadline, self._last + _FRESH_NS))
        d = self._diag(a) if diag_plan is None else self._planned_diag(a, diag_plan, phase_fc)
        if d is None or d.ident != layout.ident:
            raise WireError(f"S{a}: Identnummer fehlt oder weicht ab.")
        if ready:
            if d.master != self._master or d.phase() != WATCHDOG:
                raise WireError(f"S{a}: Betriebsbereitschaft/Watchdog nicht bestätigt.")
        elif d.phase() != UNBOUND:
            raise WireError(f"S{a}: bereits gebunden oder unklarer Ausgangszustand.")

    def _round(self):
        replies = {}
        for address, layout in self._verified:
            self._guard()
            zero = _ZeroDX(address, self._scan.plan.master, self._fc.get(address, 0x6D),
                           layout.output_bytes, self.zero_check)
            if self.dx_plan is None:
                request = self._dp.DpTelegram_DataExchange_Req(
                    address, self._master, du=bytes(layout.output_bytes))
            else:
                request = _PlannedDX(address, self.dx_plan)
            frame = self._exchange(request, expected=zero)
            self._guard()
            if (frame is None or frame.fc != 8 or frame.dae or frame.sae
                    or len(frame.du or b"") != layout.input_bytes):
                raise WireError(f"S{address}: Data_Exchange fehlt oder ist nicht eindeutig.")
            if type(frame) is not _Reply:
                self._activity(f"S{address}: DX-Antwort nach der Prüfung geändert.")
            self._accepted(zero)
            replies[address] = frame.du
        return replies

    def _record_scan(self, trace, number, stamp, replies):
        # Unabhängig vom ausgewählten Decoder aus den Antwortbytes bilden.
        # Der Scan erhält eine eigene Zuordnung; die Bytes selbst sind unveränderlich.
        inputs = {a: int.from_bytes(replies[a], "little") for a, _ in self._stations}
        sample = self._scan.evaluate(replies.copy(), now_ns=stamp, with_inputs=True)
        self._guard()
        if (type(sample) is not tuple or len(sample) != 2 or type(sample[0]) is not dict
                or sample[0] != inputs or type(sample[1]) is not dict):
            raise WireError("Prozessabbild der Rechenrunde nicht bestätigt.")
        actual, calculated = sample
        calculated = calculated.copy()
        if self._scan.confirms_round(actual, calculated, scans=number, now_ns=stamp) is not True:
            raise WireError("Prozessabbild der Rechenrunde nicht bestätigt.")
        self._guard()
        trace.record(stamp, inputs.copy(), {a: calculated.get(a) for a in inputs})
        trace.confirm_record(number, stamp, inputs, calculated)
        intervals = trace.intervals()
        self._guard()
        if self.companion is not None:
            if self.companion.observe(replies, number, stamp, inputs) is not True:
                raise WireError("Nebenrechnung nicht bestätigt.")
            self._guard()
        # Auch eine Änderung beim Aufzeichnen darf nicht im Dienststand landen.
        if self._scan.confirms_round(inputs, calculated, scans=number, now_ns=stamp) is not True:
            raise WireError("Prozessabbild nach Aufzeichnung nicht bestätigt.")
        self._guard()
        if self._progress is not None:
            self._progress.scan(number, stamp, intervals)
            self._guard()

    def _budget(self, deadline):
        self._deadline = deadline
        if self._progress is not None:
            # Eine neue, unteilbar lesbare Referenz auch bei gleichem Endzeitpunkt.
            self._progress.window = (self._last, deadline)

    def _time_error(self, message):
        if self._progress is not None:
            # Auch beim Wechsel in den Abschluss und beim Schließen sichtbar lassen.
            self._progress.time_error = message
        return WireError(message)

    def _now(self):
        try:
            now = monotonic_ns()
        except Exception as exc:
            raise self._time_error("Prüfuhr nicht lesbar.") from exc
        if type(now) is not int or now < 0:
            raise self._time_error("Ungültige Prüfuhr.")
        if now < self._last:
            raise self._time_error("Rückläufige Prüfuhr.")
        self._last = now
        return now

    def _check_stop(self):
        if not self._ending:
            self._stop(self._cancel)
            if self._scan.stop_generation != self._generation:
                raise WireError("STOP-Generation geändert.")

    def _guard(self):
        # Der Abbruch-Callback liest nur Flags. Seine Laufzeit mitzählen
        # und auch einen STOP während der Zeitabfrage noch erkennen.
        self._check_stop()
        if self._now() >= self._deadline:
            raise self._time_error("Zeitgrenze des Prüflaufs erreicht.")
        self._check_stop()
        return False

    def _write_guard(self, latest):
        super()._write_guard(latest)
        if self._dx_input is not self._start_dx_input:
            self._activity("Rust-DX-Empfang vor dem Schreiben geändert.")
        # Empfang während der Zeit-/Abbruchprüfung und die Dauer der
        # RX-Abfrage mitprüfen. Kein atomarer Übergang zum Schreibaufruf.
        self._guard()
        if self._contended or self._serial.in_waiting:
            self._activity("Unerwarteter Empfang während der Sendevorbereitung.")
        self._check_stop()
        # Auch eine verzögerte letzte Abbruchabfrage darf die Frist
        # nicht verlängern. Danach nur noch Generation und Dienstflags lesen.
        if self._now() >= self._deadline:
            raise self._time_error("Zeitgrenze des Prüflaufs erreicht.")
        if not self._ending and self._scan.stop_generation != self._generation:
            raise WireError("STOP-Generation geändert.")
        progress = self._progress
        if progress is not None:
            if progress.expired is not None and progress.expired is progress.window:
                raise WireError("Zeitfenster durch Dienstaufsicht gesperrt.")
            if not self._ending and progress.stopping:
                raise _Stop()

    def _finish(self, uncertain):
        if self._contended:
            raise WireError("Bus nicht exklusiv. Keine weiteren Telegramme.")
        self._guard()
        if uncertain:
            self._quiet(_REPLY, self._guard)
        self._fc.clear()
        for _ in range(2):
            self._round()
        self._guard()

    def _shutdown(self, uncertain, trace):
        preparation_error = None
        generation = self._generation
        try:
            try:
                # Kein neues Budget nach STOP, Phasenmeldung oder Busruhe.
                if self._verified:
                    self._budget(self._now() + _END_NS)
                    self._ending = True
                if uncertain:
                    # Ein Scanfehler kann den Kern bereits angehalten haben.
                    # Nur beim Abbruch relativ zum jetzigen Stand prüfen.
                    generation = self._scan.stop_generation
            finally:
                try:
                    _confirm_stop(self._scan, generation, stop=True, trace=trace)
                finally:
                    if uncertain and self.companion is not None:
                        self.companion.stop()
        except (Exception, KeyboardInterrupt, SystemExit) as exc:
            preparation_error = exc
            raise
        finally:
            try:
                if self._progress is not None:
                    self._progress.phase("Abschluss · Nulltransfer noch nicht bestätigt")
            finally:
                if self._ending:
                    try:
                        self._finish(uncertain)
                    except (Exception, KeyboardInterrupt, SystemExit) as exc:
                        if preparation_error is not None:
                            self._mark("Fehler vor den Abschlussrunden", error=preparation_error)
                        raise WireError(f"Abschluss-Nulltransfer nicht bestätigt: {reason(exc)}") from exc
        _confirm_stop(self._scan, generation, trace=trace)
        if self._ending:
            self._guard()

    def run(self, rounds, cancel, *, setup_plan=None, diag_plan=None):
        with self._exclusive():
            self._open()
            if self._used:
                raise WireError("Kein frischer Prüflauf.")
            self._check_start()
            if type(rounds) is not int or not 1 <= rounds <= 256 or len(self._stations) > 3:
                raise WireError("Nur 1–256 Runden und höchstens drei Stationen.")
            self._used = True
            self._last = 0
            self._generation = 0
            self._cancel = cancel
            self._ending = False
            self._budget(self._now() + _SYNC_NS)
            trace = _RunTrace()
            trace.claim()
            configuring = None
            closing_only = None
            complete = False
            self._verified = []
            self._cycle_write_cancel = self._guard
            phase, number = "Busruhe und Typabgleich", None
            try:
                if self._progress is not None:
                    self._progress.phase(phase)
                self._guard()
                # Das finally übernimmt hier bereits den STOP bei Abbruch.
                self._check_start(shutdown_pending=True)
                self._start(self._guard)
                self._check_start(shutdown_pending=True)
                for phase_fc in (0x6D, 0x5D):
                    for address, layout in self._stations:
                        self._verify(address, layout, ready=False, diag_plan=diag_plan, phase_fc=phase_fc)
                for address, layout in self._stations:
                    self._guard()
                    phase = "Parametrierung und Bereitschaft"
                    if self._progress is not None:
                        self._progress.phase(f"{phase} · S{address}")
                    configuring = address
                    self._configure(address, layout, setup_plan)
                    self._verify(address, layout, ready=True, diag_plan=diag_plan, phase_fc=0x7D)
                    # Ident, Bindung und Watchdog stimmen. Auch bei STOP im
                    # Empfang die bisherigen Abschluss-Nullversuche erhalten,
                    # aber die Station nicht als bereit für den Lauf melden.
                    self._verified.append((address, layout))
                    configuring = None
                    closing_only = address
                    self._guard()
                    self._mark("Bereitschaft bestätigt", address=address, before_record=self._guard)
                    closing_only = None
                self._guard()
                if self._progress is not None:
                    self._progress.phase("Vorrunden · nur Nullanforderungen")
                end = self._last + _RUN_NS
                previous = None
                for index in range(rounds + 2):
                    phase, number = ("Vorrunde", index + 1) if index < 2 else ("Rechenrunde", index - 1)
                    self._guard()
                    deadline = min(end, self._last + _FRESH_NS)
                    if previous is not None:
                        deadline = min(deadline, previous + _FRESH_NS)
                    self._budget(deadline)
                    replies = self._round()
                    if index < 2:
                        if index == 1:
                            self._mark("Beide Vorrunden beantwortet")
                        continue  # zwei vollständige Nullrunden vor RUN, keine Altwerte übernehmen
                    self._guard()
                    stamp = self._last
                    self._record_scan(trace, number, stamp, replies)
                    previous = stamp
                complete = True
            except (Exception, KeyboardInterrupt, SystemExit) as exc:
                if self._progress is not None:
                    # Vor der Fehleraufbereitung den letzten Scan zurückziehen.
                    self._progress.phase("Abbruch · Abschluss ausstehend")
                if closing_only is not None:
                    self._mark("Keine Lauffreigabe · Diagnose nur für Abschluss-Nulltransfer",
                               address=closing_only, error=exc)
                    raise
                if configuring is not None:
                    failure = WireError("Einrichtung fehlgeschlagen, Bereitschaft und Nulltransfer nicht bestätigt: "
                                        f"{reason(exc)}")
                    self._mark("Parametrierung", address=configuring, error=failure)
                    raise failure from exc
                self._mark(phase, number=number, error=exc)
                raise
            finally:
                try:
                    try:
                        self._shutdown(not complete, trace if complete else None)
                    finally:
                        if self._progress is not None:
                            self._progress.window = None
                except (Exception, KeyboardInterrupt, SystemExit) as exc:
                    self._mark("Abschlussfehler", error=exc)
                    raise
                else:
                    if closing_only is not None:
                        self._mark("Beide Abschlussrunden beantwortet · einschließlich Station ohne Lauffreigabe",
                                   address=closing_only)
                    elif self._verified:
                        self._mark("Beide Abschlussrunden beantwortet · nur Stationen mit bestätigter Bereitschaft")
                    else:
                        self._mark("Keine bestätigte Station für Abschlussrunden")
                finally:
                    self._cycle_write_cancel = None
            self._stop(cancel)
            return trace


def _run(port, scan, rounds, *, events=None, service=False, diagnosis=None, fdl=None,
         zero=None, diag_request=None, setup=None, terminal=None, finish=None, status_fd=None,
         engineering=None, dx_plan=None, status_revision=None, companion=None, setup_plan=None, diag_plan=None,
         dx_input=None):
    if (service != (terminal is not None) or (status_fd is not None and not service)
            or (companion is not None and not service)
            or (status_revision is not None and status_fd is None)
            or (engineering is not None and (not service or status_fd is not None))):
        raise WireError("Bedienterminal passt nicht zum Dienstmodus.")
    stopped = False
    active = None

    def stop(signum, frame):
        nonlocal stopped
        stopped = True
        if active is not None:
            active.stopping = True

    def exchange(cancel, progress=None):
        nonlocal active
        active = progress
        _require_ready(scan, cancel)
        if companion is not None:
            companion.ready(scan, rounds)
            _require_ready(scan, cancel)
        arm()
        _require_ready(scan, cancel)
        # Die Nebenrechnung erst nach Schließen von Link und Port abschließen.
        with (companion if companion is not None else nullcontext()), _pinned_port(port) as pinned:
            _require_ready(scan, cancel)
            link = _ShadowLink(pinned, scan, events, progress, dx_input=dx_input)
            link.diagnosis_check = diagnosis
            link.fdl_check = fdl
            link.diag_request_check = diag_request
            link.zero_check = zero
            link.dx_plan = dx_plan
            link.companion = companion
            link.setup_check = setup
            link._cancel = cancel
            with link:
                return link.run(rounds, cancel, setup_plan=setup_plan, diag_plan=diag_plan)

    with shadow_lock.restart_lock() as arm:
        previous = {}
        try:
            signals = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP) if service else (signal.SIGINT, signal.SIGTERM)
            for sig in signals:
                previous[sig] = signal.signal(sig, stop)
            if service:
                from sentinel.profibus.shadow_service import supervise
                publisher = None
                if engineering is not None:
                    publisher = engineering.publisher(events.service_binding, rounds)
                elif status_fd is not None:
                    from shadow_status import Publisher
                    publisher = Publisher(status_fd, events.service_binding, rounds, revision=status_revision)
                try:
                    def before_release():
                        if engineering is not None:
                            engineering.check_reader(publisher.fd)
                        _require_ready(scan)

                    trace = supervise(exchange, lambda: stopped, terminal, events.service_identity, rounds,
                                      publisher=publisher, before_release=before_release)
                finally:
                    if publisher is not None:
                        publisher.close()
            else:
                trace = exchange(lambda: stopped)
        finally:
            for sig, old in previous.items():
                signal.signal(sig, old)
        if stopped:
            raise _Stop()
        if trace.count != rounds:
            raise WireError("Anzahl der bestätigten Rechenrunden stimmt nicht.")
        _confirm_stop(scan, trace=trace)
        result = finish(trace) if finish is not None else trace
        if companion is not None:
            companion.confirm(trace)
        if service and terminal.read(0) is not None:
            raise WireError("Ausstehende Terminaleingabe nach dem Abschlussbericht.")
        if companion is not None:
            companion.confirm_stop()
        _confirm_stop(scan, trace=trace)
        return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("profile", type=Path, nargs="?")
    source.add_argument("--console", action="store_true", help="Mischprofil explizit in den RAM übernehmen")
    source.add_argument("--speicher", action="store_true",
                        help="Eigene Offline-Konsole für manuellen oder zyklischen Speicherlauf")
    parser.add_argument("--rust-takt", action="count", default=0,
                        help="Nur --speicher mit takt-start: zusätzlich jedes Scanfenster mit Rust prüfen")
    parser.add_argument("--service", action="store_true",
                        help="Begrenzter Vordergrunddienst mit stand/stop während des bestätigten Nullversuchs")
    status = parser.add_mutually_exclusive_group()
    status.add_argument("--stand-fd", type=int, action="append",
                        help="Nur im Dienst: Zwischenstände ohne E/A an eine eigene nichtblockierende Pipe")
    status.add_argument("--local-engineering", type=Path, action="append", metavar="PROFIL",
                        help="Nur im Dienst: lokalen HTTP-Lesezugang mit fester Vergleichsdatei öffnen")
    parser.add_argument("--stand-revision", action="count", default=0,
                        help="Standpipe mit Revisionshash statt Profilhash; nur mit --revisionsbeleg")
    parser.add_argument("--port", type=Path, action="append")
    parser.add_argument("--rounds", type=int, action="append")
    parser.add_argument("--runden-pruefsumme", action="store_true",
                        help="Laufzeile V2 mit Prüfsumme über alle ausgegebenen Rechenrunden")
    parser.add_argument("--revisionsbeleg", action="append", metavar="SHA256",
                        help="Dienst mit Rundenprüfsumme an die exakte Paketrevision binden")
    probe = parser.add_mutually_exclusive_group()
    probe.add_argument("--sfc-probe", type=Path, nargs=2, action="append", metavar=("PROJEKT", "KANALDATEI"),
                       help="SFC V5 zusätzlich prüfen; aktiv nur im Dienst mit Rundenprüfsumme")
    probe.add_argument("--timer-probe", nargs=3, action="append", metavar=("TYP", "PROJEKT", "KANALDATEI"),
                       help="TON, TOF oder TP zusätzlich prüfen; aktiv nur im Dienst mit Rundenprüfsumme")
    probe.add_argument("--ea-probe", type=Path, nargs=2, action="append", metavar=("PROJEKT", "KANALDATEI"),
                       help="V2-ST-Original zusätzlich prüfen; aktiv nur im Dienst mit Rundenprüfsumme")
    parser.add_argument("--rust-ea", action="count", default=0,
                        help="Nur für --ea-probe: Rust-Bitzuordnung verlangen, unabhängig vom Scankern")
    parser.add_argument("--rust-timer", action="count", default=0,
                        help="Nur für --timer-probe: Rust-Timer verlangen, unabhängig vom ST-Kern")
    parser.add_argument("--rust-scan", action="store_true")
    parser.add_argument("--rust-diagnosis", action="store_true", help="Standarddiagnose zusätzlich mit Rust prüfen")
    parser.add_argument("--rust-fdl", action="store_true", help="FDL-Antworten zusätzlich mit Rust prüfen")
    parser.add_argument("--rust-diag-request", action="store_true",
                        help="Serialisierte Slave_Diag-Anfragen zusätzlich mit Rust prüfen")
    parser.add_argument("--rust-diag-plan", action="count", default=0,
                        help="Slave_Diag für den Mischprofilversuch in STOP mit Rust vorbereiten")
    parser.add_argument("--rust-setup", action="store_true",
                        help="Set_Prm und Chk_Cfg vor der Übergabe zusätzlich mit Rust prüfen")
    parser.add_argument("--rust-setup-plan", action="count", default=0,
                        help="Set_Prm und Chk_Cfg vor dem Start in STOP mit Rust vorbereiten")
    parser.add_argument("--rust-zero-dx", action="store_true",
                        help="Serialisierte Data_Exchange-Nullanforderungen zusätzlich mit Rust prüfen")
    parser.add_argument("--rust-dx-plan", action="count", default=0,
                        help="Nullanforderungen im STOP mit Rust vorbereiten, keine Sollwerte übertragen")
    parser.add_argument("--rust-dx-input", action="count", default=0,
                        help="DX-Antworten mit 2 oder 4 Eingangsbytes zusätzlich in Rust dekodieren")
    args = parser.parse_args(argv)
    if args.rust_dx_input > 1:
        parser.error("--rust-dx-input nur einmal angeben.")
    if args.rust_takt and (not args.speicher or args.rust_takt != 1):
        parser.error("--rust-takt nur einmal mit --speicher verwenden.")
    if args.speicher and any(value is not None and value is not False and value != 0
                             for name, value in vars(args).items()
                             if name not in ("speicher", "rust_scan", "rust_takt")):
        parser.error("--speicher nur mit den Zusatzoptionen --rust-scan und --rust-takt kombinierbar.")
    if args.revisionsbeleg is not None:
        if (not args.service or not args.runden_pruefsumme or len(args.revisionsbeleg) != 1
                or len(args.revisionsbeleg[0]) != 64
                or any(c not in "0123456789abcdef" for c in args.revisionsbeleg[0])):
            parser.error("--revisionsbeleg einmal mit 64 kleinen Hexzeichen, --service und --runden-pruefsumme.")
    if args.rust_diag_plan > 1:
        parser.error("--rust-diag-plan nur einmal angeben.")
    if args.rust_setup_plan > 1:
        parser.error("--rust-setup-plan nur einmal angeben.")
    if args.rust_dx_plan > 1:
        parser.error("--rust-dx-plan nur einmal angeben.")
    active = args.port is not None or args.rounds is not None
    if args.rust_ea and (args.rust_ea != 1 or not args.ea_probe):
        parser.error("--rust-ea nur einmal zusammen mit --ea-probe angeben.")
    if args.ea_probe and (len(args.ea_probe) != 1 or (not active and args.console)
                          or (active and not (args.service and args.runden_pruefsumme))):
        parser.error("--ea-probe einmal zur Plananzeige oder mit --service und --runden-pruefsumme angeben.")
    if args.rust_timer and (args.rust_timer != 1 or not args.timer_probe):
        parser.error("--rust-timer nur einmal zusammen mit --timer-probe angeben.")
    if args.timer_probe and (len(args.timer_probe) != 1 or args.timer_probe[0][0] not in ("TON", "TOF", "TP")
                             or (not active and args.console)
                             or (active and not (args.service and args.runden_pruefsumme))):
        parser.error("--timer-probe einmal mit TON, TOF oder TP zur Plananzeige "
                     "oder mit --service und --runden-pruefsumme angeben.")
    if args.sfc_probe and (len(args.sfc_probe) != 1 or (not active and args.console)
                           or (active and not (args.service and args.runden_pruefsumme))):
        parser.error("--sfc-probe einmal zur Plananzeige oder mit --service und --runden-pruefsumme angeben.")
    if args.stand_fd is not None and (not args.service or len(args.stand_fd) != 1
                                     or not 3 <= args.stand_fd[0] <= 0x7fffffff):
        parser.error("--stand-fd nur einmal im Dienst, mit eigenem Schreibende ab 3.")
    status_fd = args.stand_fd[0] if args.stand_fd else None
    if args.stand_revision and (args.stand_revision != 1 or status_fd is None or not args.revisionsbeleg):
        parser.error("--stand-revision einmal mit --stand-fd und --revisionsbeleg angeben.")
    if args.local_engineering and (not args.service or len(args.local_engineering) != 1):
        parser.error("--local-engineering nur einmal im Dienst mit einer Referenzdatei.")
    if args.service and not (args.console and active):
        parser.error("--service erfordert --console, --port und --rounds.")
    if active:
        if (not args.port or len(args.port) != 1 or not args.port[0].is_absolute()
                or not args.rounds or len(args.rounds) != 1 or not 1 <= args.rounds[0] <= 256):
            parser.error("Genau ein absoluter Port und 1–256 Runden erforderlich.")
        if sys.stdin is None or sys.stdout is None or not sys.stdin.isatty() or not sys.stdout.isatty():
            parser.error("Interaktive Terminalbestätigung erforderlich.")
        port, rounds = args.port[0], args.rounds[0]
    job = engineering = pending_probe = None
    writer = sys.stdout

    def output(text):
        if sys.stdout is not writer:
            raise OSError("Standardausgabe gewechselt.")
        write_line(writer, text)

    try:
        fdl = None
        if args.rust_fdl:
            from sentinel.native.rust_fdl import RustFDL
            fdl = RustFDL()
            output("Rust-FDL-Prüfung geladen.")
        dx_input = None
        if args.rust_dx_input:
            from sentinel.native.rust_fdl import RustDXInput
            dx_input = RustDXInput()
            if not callable(dx_input):
                raise ValueError("Rust-DX-Empfang nicht gebunden.")
            output("Rust-DX-Empfang geladen.")
        diag_request = None
        if args.rust_diag_request:
            from sentinel.native.rust_fdl import RustDiagRequest
            diag_request = RustDiagRequest()
            output("Rust-Prüfung der Diagnoseanforderungen geladen.")
        setup = None
        if args.rust_setup:
            from sentinel.native.rust_fdl import RustSetup
            setup = RustSetup()
            output("Rust-Prüfung für Set_Prm und Chk_Cfg geladen.")
        zero = None
        if args.rust_zero_dx:
            from sentinel.native.rust_fdl import RustZeroDX
            zero = RustZeroDX()
            output("Rust-Prüfung der Nullanforderungen geladen.")
        diagnosis = RustDiagnosis() if args.rust_diagnosis else None
        if diagnosis is not None:
            output("Rust-Gegenprüfung der Standarddiagnose gewählt.")
        backend = None
        if args.rust_scan:
            from sentinel.native.rust_scan import RustScan
            backend = RustScan()
        if args.speicher:
            from sentinel.projects.profile_console import select_profile
            from sentinel.projects.profile_memory import MemoryInput
            select_profile(MemoryInput(sys.stdin), writer, memory=True, rust_backend=backend,
                           rust_clock=bool(args.rust_takt))
            return 0
        terminal = None
        if args.service:
            from sentinel.profibus.shadow_service import Terminal
            terminal = Terminal()
        if args.console:
            from sentinel.projects.profile_console import select_profile
            reader = terminal if args.service else sys.stdin
            job = select_profile(reader, sys.stdout, allow_shadow=active, rust_backend=backend)
            if job is None:
                return 0
            raw = job.source
            output(f"Gewählter RAM-Stand: {job.installation}")
        else:
            raw = read_regular_file(args.profile, MAX_BYTES)
        scan = ProfileScan(raw, rust_backend=backend)
        digest = sha256(raw).hexdigest()
        output(check(raw, []))
        output(f"Profil SHA-256: {digest} · Scankern: {'Rust' if scan.native else 'Python'}")
        if backend is not None:
            output("Eingangsdekodierung: " + ("Rust" if scan.native_inputs else "Python"))
        diag_plan = None
        if args.rust_diag_plan:
            from sentinel.native.rust_fdl import RustDiagPlan
            diag_plan = _prepare_diag(scan.plan, RustDiagPlan(), diag_request)
            output(f"Rust-Diagnoseplan · {len(diag_plan)} Anfragen vorbereitet und geprüft.")
        setup_plan = None
        if args.rust_setup_plan:
            from sentinel.native.rust_fdl import RustSetupPlan
            setup_plan = _prepare_setup(scan.plan, RustSetupPlan(), setup)
            output(f"Rust-Einrichtungsplan · {len(setup_plan)} Aufträge vorbereitet und geprüft.")
        dx_plan = None
        if args.rust_dx_plan:
            from sentinel.native.rust_fdl import RustDXPlan
            dx_plan = _prepare_dx(scan.plan, RustDXPlan(), zero)
            output(f"Rust-DX-Plan · {len(dx_plan)} Nullanforderungen vorbereitet und geprüft.")
        companion = None
        if args.sfc_probe:
            from sentinel.profibus.shadow_sfc import ShadowSfc
            companion = ShadowSfc(args.sfc_probe[0], scan, rounds if active else 1, backend)
        elif args.timer_probe:
            from sentinel.profibus.shadow_timer import ShadowTimer
            timer_backend = None
            if args.rust_timer:
                from sentinel.native.rust_scan import RustScan
                timer_backend = RustScan(force=True)
            kind, project, channels = args.timer_probe[0]
            companion = ShadowTimer(kind, (Path(project), Path(channels)), scan, rounds if active else 1, timer_backend)
            pending_probe = companion
        elif args.ea_probe:
            from sentinel.profibus.shadow_mapped import ShadowMapped
            companion = ShadowMapped(args.ea_probe[0], scan, rounds if active else 1, backend,
                                     rust_io=bool(args.rust_ea))
            pending_probe = companion
        if companion is not None:
            output(companion.describe())
        if not active:
            output("Nur Plananzeige. Kein Adapter geöffnet.")
            return 0
        if len(scan.plan.stations) > 3:
            parser.error("Maximal drei Stationen im aktiven Prüflauf.")
        from runner_service import canonical_json
        target = canonical_json(scan.document())
        if job is not None and job.target != target:
            raise ValueError("RAM-Ziel passt nicht zum Prüfprofil des Scans. Kein Adapter geöffnet.")
        target_digest = sha256(target).hexdigest()
        binding = None
        if args.revisionsbeleg:
            from profile_replay import revision_receipts
            from sentinel.projects.revision_run import RevisionBinding
            installation = job.installation
            binding = RevisionBinding.select(job, args.revisionsbeleg[0], scan)
            output(binding.describe())
        shadow_lock.check_available()
        output(f"AKTIVER BUSZUGRIFF · {str(port)!r} · {rounds} Rechenrunden · 19200 Baud 8E1")
        output("Parametriert Stationen mit Watchdog und sendet Nullanforderungen. Ausgänge können abschalten!")
        output("Nur mit gesonderter Freigabe, bestätigter Verdrahtung, isoliertem Bus, freiem Master,")
        output("getrennten Lasten und unabhängiger Abschaltung. Kein weiterer Master oder Live-Dienst.")
        key = f"NULLRUN M{scan.plan.master} " + " ".join(f"S{a}" for a in scan.plan.addresses)
        key += f" {rounds} {digest[:12]}"
        if job is not None:
            key += f" {job.installation}"
        if args.service:
            output("Vordergrunddienst · während des Versuchs: stand oder stop mit Enter. "
                   "Jede andere Eingabe bricht ab. Kein automatischer Wiederanlauf.")
            key += " DIENST"
            if status_fd is not None:
                output(f"Standkanal FD {status_fd} · nur Zwischenstände und Prüfsummen, keine E/A.")
                key += f" STAND-FD-{status_fd}"
                if args.stand_revision:
                    output("Standpipe V2 · Revisionshash statt Profilhash, nur für den Revisionsleser.")
                    key += " STAND-REV"
            if args.local_engineering:
                from sentinel.profibus.shadow_engineering import LocalEngineering
                engineering = LocalEngineering()
                try:
                    web_port, source_hash, plan_hash = engineering.start(args.local_engineering[0])
                except (OSError, ValueError):
                    raise ValueError("Lokale Standansicht nicht bereit. Referenz und Start prüfen. "
                                     "Kein Adapter geöffnet.") from None
                output(f"Standansicht · nur lesen: http://127.0.0.1:{web_port}/#dp-profile")
                output(f"Serverreferenz Datei SHA-256: {source_hash} · Plan und ST SHA-256: {plan_hash}")
                output("Nur für diesen Versuch. Kein Bedienweg zum Dienst. Abfrage im Browser separat starten.")
                key += f" ENGINEERING-{web_port}-{source_hash[:12]}"
        if args.rust_diag_plan:
            key += " RUST-DIAG"
        if args.rust_setup_plan:
            key += " RUST-SETUP"
        if args.rust_dx_plan:
            key += " RUST-DX"
        if args.rust_dx_input:
            key += " RUST-DX-IN"
        if binding:
            key += f" REV-{binding.number:04d}-{binding.revision[:12]}"
        if companion is not None:
            key += " " + companion.key
        key += " " + secrets.token_hex(8)
        _require_ready(scan)
        confirmed = (terminal.confirm(key) if args.service
                     else input(f"Zum einmaligen Start exakt eingeben: {key}\n") == key)
        if confirmed is not True:
            raise ValueError("Keine Bestätigung. Kein Adapter geöffnet.")
        if args.ea_probe:
            companion.check_files()
        if binding:
            binding.confirm(job, installation, scan)
        events = ShadowEvents(digest, job.installation if job else None, target_digest=target_digest)
        if binding:
            run_id = events.service_binding[0]

        def finish(trace):
            # Erst nach Adapterschluss, noch unter der Wiederanlaufsperre.
            if engineering is not None:
                engineering.close()
            completed = events.completion_report(trace.count)
            report = trace.report()
            receipt = events.comparison_line(rounds, report=report if args.runden_pruefsumme else None)
            lines = [completed,
                     "STOP · zwei Abschlussrunden mit Nullanforderungen beantwortet. Keine physische AUS-Bestätigung."]
            if job is not None:
                lines.append(f"Geprüfter RAM-Stand: {job.installation} · Datei SHA-256: {digest}")
            if binding:
                binding.confirm(job, installation, scan)
                receipt = revision_receipts(binding, report, receipt, scan.plan, run_id, installation, rounds)
            if companion is not None:
                lines.append(companion.report(trace))
            lines.append(report)
            message = "\n".join(lines)
            if companion is not None:
                companion.confirm(trace)
            if args.service and terminal.read(0) is not None:
                raise WireError("Ausstehende Terminaleingabe vor dem Abschlussbericht.")
            if companion is not None:
                companion.confirm_stop()
            _confirm_stop(scan, trace=trace)
            try:
                output(message)
            except Exception:
                raise WireError("Abschlussbericht nicht vollständig bestätigt.") from None
            if binding:
                binding.confirm(job, installation, scan)
            return receipt, trace

        try:
            receipt, completed_trace = _run(
                port, scan, rounds, events=events, service=args.service, terminal=terminal,
                diagnosis=diagnosis, fdl=fdl, zero=zero, diag_request=diag_request, setup=setup,
                finish=finish, status_fd=status_fd, engineering=engineering, dx_plan=dx_plan,
                status_revision=binding if args.stand_revision else None, companion=companion,
                setup_plan=setup_plan, diag_plan=diag_plan, dx_input=dx_input)
        except (Exception, KeyboardInterrupt, SystemExit) as exc:
            events.failed(exc)
            print(events.report(), file=sys.stderr)
            print("Vor Ort prüfen. Eine angelegte Mischprofil-Sperre kann bestehen bleiben.", file=sys.stderr)
            return 1
        # Der Beleg darf auch bei Fehlern beim Entfernen oder Synchronisieren
        # der Sperre nicht erscheinen. Nach Freigabe nicht erneut anlegen.
        try:
            if args.service:
                # Während unlink/fsync kann noch eine Zeile eintreffen.
                # Die Sperre ist dann weg, der Beleg aber noch nicht ausgegeben.
                if terminal.read(0) is not None:
                    raise WireError("Ausstehende Terminaleingabe vor der Vergleichszeile.")
                if companion is not None:
                    if args.ea_probe:
                        companion.confirm(completed_trace)
                    companion.confirm_stop()
                _confirm_stop(scan, trace=completed_trace)
            output(receipt)
            pending_probe = None
        except (Exception, KeyboardInterrupt, SystemExit):
            print("Vergleichszeile nicht bestätigt. Sperre bereits aufgehoben. Vor Ort prüfen.", file=sys.stderr)
            return 1
        return 0
    except (KeyboardInterrupt, EOFError, _Stop):
        print("Abbruch · kein vollständiger Lauf. Zustand vor Ort prüfen.", file=sys.stderr)
        return 1
    except (ImportError, OSError, ValueError, WireError, ScanError) as exc:
        print(f"Prüflauf fehlgeschlagen: {exc}", file=sys.stderr)
        return 1
    finally:
        if pending_probe is not None:
            try:
                pending_probe.discard_finished()
            except (Exception, KeyboardInterrupt, SystemExit):
                kind = "E/A" if args.ea_probe else "Timer"
                print(f"{kind}-STOP nach Abbruch nicht bestätigt. Vor Ort prüfen.", file=sys.stderr)
        if engineering is not None:
            try:
                try:
                    engineering.close()
                except KeyboardInterrupt:
                    # Nur noch den eigenen Leser einsammeln, niemals den Versuch wiederholen.
                    engineering.close()
            except (OSError, ValueError, WireError, KeyboardInterrupt):
                print("Ende der lokalen Standansicht nicht bestätigt. Vor Ort prüfen.", file=sys.stderr)


if __name__ == "__main__":
    sys.exit(main())
