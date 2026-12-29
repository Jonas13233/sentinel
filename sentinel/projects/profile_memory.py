"""Ein manueller oder zyklischer Speicherlauf. Keine Bus- oder Dateiausgabe."""

import os
import re
import select
import stat
import termios
from time import monotonic_ns

from dp_profile import ProfileScan, _inputs, checked_rounds, stop_private
from runtime import ScanError
from sentinel.profibus.runner_shadow import ScanTiming
from sentinel.projects.project_store import canonical_json
from sentinel.services.console_output import write_line


_LIMIT_NS = 60_000_000_000
_EXTPROC = getattr(termios, "EXTPROC", 0x10000)


class _Deadline:
    def __init__(self):
        self.last = 0
        self.end = None
        self.ready = self.now()
        self.end = self.ready + _LIMIT_NS

    def now(self):
        stamp = monotonic_ns()
        if type(stamp) is not int or not self.last <= stamp < 1 << 64:
            raise ValueError("Ungültige oder rückläufige Speicheruhr.")
        self.last = stamp
        if self.end is not None and stamp >= self.end:
            raise ValueError("Zeitgrenze des Speicherlaufs erreicht.")
        return stamp

    def remaining_ms(self):
        return (self.end - self.now() + 999_999) // 1_000_000


class MemoryInput:
    """Ein Linux-Leser ab dem ersten Befehl, ohne zweiten Textpuffer vor poll."""

    def __init__(self, stream):
        if stream is None:
            raise OSError("Konsoleneingabe fehlt.")
        self.fd = stream.fileno()
        self.terminal = os.isatty(self.fd)
        if not self.terminal and not stat.S_ISFIFO(os.fstat(self.fd).st_mode):
            raise ValueError("Speicherbetrieb benötigt Terminal oder Pipe.")
        self._check_terminal()
        self.poll = select.poll()
        self.poll.register(self.fd, select.POLLIN)
        self.pending = b""

    def _check_terminal(self):
        if self.terminal:
            try:
                flags = termios.tcgetattr(self.fd)[3]
            except termios.error:
                raise ValueError("Terminalmodus nicht lesbar.") from None
            if not flags & termios.ICANON or flags & _EXTPROC:
                raise ValueError("Speicherbetrieb benötigt ein Terminal im Zeilenmodus.")

    def _wait(self, deadline, until_ns):
        if until_ns is None:
            if not self.poll.poll(deadline.remaining_ms()):
                raise ValueError("Zeitgrenze des Speicherlaufs erreicht.")
        else:
            remaining = min(until_ns, deadline.end) - deadline.now()
            timeout = max(0, (remaining + 999_999) // 1_000_000)
            if not self.poll.poll(timeout):
                if deadline.now() < until_ns:
                    raise ValueError("Speicheruhr vor dem Takt stehen geblieben.")
                # Auch am Termin noch lesbare Befehle vor dem Scan übernehmen.
                if not timeout or not self.poll.poll(0):
                    if self.pending:
                        raise ValueError("Unvollständiger Speicherbefehl am Takt.")
                    return False
        deadline.now()
        return True

    def readline(self, limit, *, deadline=None, until_ns=None):
        # Auch eine nur teilweise geschriebene Pipe-Zeile darf die Grenze
        # nicht verlängern. Bei einem Terminal könnte ab 4096 Byte Text fehlen.
        size = min(limit, 4095)
        while b"\n" not in self.pending:
            if len(self.pending) >= size:
                raise ValueError("Speicherbefehl zu lang.")
            self._check_terminal()
            if deadline is not None and not self._wait(deadline, until_ns):
                return None  # Termin ohne Eingabe, nicht EOF
            data = os.read(self.fd, size + 1 - len(self.pending))
            self._check_terminal()
            if not data:
                if self.pending:
                    raise ValueError("Unvollständiger Speicherbefehl.")
                return ""
            if self.terminal and not data.endswith(b"\n"):
                raise ValueError("Unvollständige Terminalzeile.")
            self.pending += data
        line, _, self.pending = self.pending.partition(b"\n")
        if len(line) >= size:
            raise ValueError("Speicherbefehl zu lang.")
        return line.decode("utf-8") + "\n"


def _report(channels, samples, timing, steps=None):
    lines = [f"Speicherlauf · {len(samples)} Bilder · kein Buszugriff"]
    intervals = timing.intervals()
    if intervals is not None:
        values = " / ".join(f"{n / 1e6:.6f}" for n in intervals)
        lines.append("Startabstände inkl. Bedienzeit · Min/Mittel/Max [ms]: " + values)
    for n, (stamp, inputs, outputs) in enumerate(samples, 1):
        lines.append(f"Bild {n} · +{(stamp - timing.first) / 1e6:.6f} ms")
        if steps is not None:
            executed, following = steps[n - 1]
            lines.append(f"SFC · ausgeführt {executed} → nächster Schritt {following}")
        for a, has_outputs in channels:
            q = f"berechnet={outputs[a]}" if has_outputs else "keine Ausgänge"
            lines.append(f"S{a} IW={inputs[a]} {q}")
    lines.append("Speicherlauf beendet · Kern-STOP · alle Sollwörter 0")
    return "\n".join(lines)


def schedule(cycle, *, command="takt-start ID"):
    if not re.fullmatch(r"[1-9][0-9]{1,3} [1-9][0-9]{0,2}", cycle):
        raise ValueError(f"{command} TAKT_MS ANZAHL erforderlich.")
    period, count = map(int, cycle.split())
    if not 10 <= period <= 1000 or not 2 <= count <= 256 or (count - 1) * period >= 60_000:
        raise ValueError("10–1000 ms, 2–256 Scans, letzter Start vor 60 s erforderlich.")
    return period * 1_000_000, count


def _frame(line, plan):
    if not line:
        raise ValueError("Eingabe vor stop beendet.")
    if line == "stop\n":
        return None
    if (not line.startswith("bild ") or not line.isascii() or not line.endswith("\n")
            or not line[5:-1].isprintable() or not line[5:-1].strip()):
        raise ValueError("Vollständiges bild oder stop erforderlich.")
    replies = _inputs(line[5:-1].split(), plan)
    return replies, plan.words(replies)


def _wait_frame(reader, deadline, plan, due, previous, observe=None):
    """Ein neuer Eingangssatz pro Intervall. STOP verwirft auch ein vorgemerktes Bild."""
    update = None
    observed = False
    while True:
        line = reader.readline(4096, deadline=deadline, until_ns=due)
        deadline.now()
        if line is None:
            return previous if update is None else update
        if line == "stand\n" and observe is not None:
            if observed:
                raise ValueError("Nur eine Taktbild-Abfrage je Intervall.")
            observe()
            observed = True
            continue
        frame = _frame(line, plan)
        if frame is None:
            return None
        if update is not None:
            raise ValueError("Mehr als ein neues Bild vor demselben Takt.")
        update = frame


def run(station, identity, reader, writer, backend, *, cycle=None, rust_clock=False):
    """Erst nach ID- und Paketprüfung einen eigenen Lauf zulassen. Kein Wiederanlauf."""
    period, count = (None, None) if cycle is None else schedule(cycle)
    if rust_clock and cycle is None:
        raise ValueError("Rust-Taktprüfung erfordert takt-start.")
    job = station.select(identity)
    reference = ProfileScan(job.source)
    if canonical_json(reference.document()) != job.target:
        raise ValueError("Plan und ST passen nicht zum RAM-Ziel.")
    scan = reference if backend is None else ProfileScan(job.target, rust_backend=backend,
                                                         expected_scan=reference)
    plan = scan.plan

    def current():
        if station.installed is not job or scan.plan is not plan:
            raise ScanError("RAM-Stand oder Plan während des Speicherlaufs ersetzt.")

    def prepare():
        if canonical_json(scan.document()) != job.target:
            raise ScanError("Prüfkern passt nicht zum RAM-Ziel.")
        header = (f"Speicher bereit · RAM-Stand {identity} · Kern {'Rust' if scan.native else 'Python'}"
                  f" · Eingangsdekodierung {'Rust' if scan.native_inputs else 'Python'}")
        return header, checked_rounds(scan, "Speicherlauf")

    channels = tuple((a, bool(layout.output_bytes)) for a, layout in plan.stations)
    run_scans(scan, reader, writer, period=period, count=count, current=current,
              prepare=prepare, channels=channels, rust_clock=rust_clock)


def run_scans(scan, reader, writer, *, period, count, current, prepare, channels,
              before_first=None, steps=None, after_stop=None, guard_projection=False, rust_clock=False,
              capture_stop=False, snapshot=None):
    """Ein privater Kern pro Lauf. Der Adapter prüft Ziel, Eingangsformat und Übernahmen."""
    plan = scan.plan
    timing = ScanTiming()
    samples = []
    last = dict.fromkeys(plan.addresses, 0)

    def confirm():
        current()
        if not samples:
            if scan.ready_at_zero() is not True:
                raise ScanError("Kein frischer Speicherlauf.")
        else:
            stamp, inputs, outputs = samples[-1]
            if scan.confirms_round(inputs, outputs, scans=len(samples), now_ns=stamp) is not True:
                raise ScanError("Letzte Speicherrunde nicht bestätigt.")

    def observe():
        def verify():
            confirm()
            if deadline.now() >= due:
                raise ScanError("Speichertakt bei Taktbild-Ausgabe überschritten. Kein Nachholen.")
            confirm()

        verify()
        stamp, inputs, outputs = samples[-1]
        step = None if steps is None else steps[-1]
        snapshot(len(samples), stamp - timing.first, inputs, outputs, step, verify)
        verify()

    def check_projection():
        # Nach einer eigenständigen Eingangsprojektion: kein Scan
        # mit überholtem Kernbild oder nach verpasstem Takt.
        now = deadline.now()
        if due is not None and now >= due:
            raise ScanError("Speichertakt bei der Eingangszuordnung überschritten.")
        confirm()

    complete = False
    try:
        confirm()
        header, calculate = prepare()
        if snapshot is not None and (not callable(snapshot) or period is None):
            raise ValueError("Taktbild erfordert einen zyklischen Speicherlauf mit gebundener Ausgabe.")
        if rust_clock:
            from sentinel.native.rust_clock import bind_window
            if period is None:
                raise ValueError("Rust-Taktprüfung erfordert takt-start.")
            window = bind_window(period, count)
            if not callable(window):
                raise ScanError("Rust-Taktprüfung nicht gebunden. Kein Ersatzlauf.")
            header += " · Taktprüfung Rust"
            confirm()
        deadline = _Deadline()
        hint = ("bild S…:HEX … (vollständig) oder stop · höchstens 256 Bilder in 60 s · kein Bus"
                if period is None else
                f"Takt ab erstem bild · {period // 1_000_000} ms · {count} Scans oder stop · 60 s · kein Bus")
        if snapshot is not None:
            hint += " · nach Erstbild einmal stand je Intervall"
        write_line(writer, header + "\n" + hint)
        frame = due = None
        while True:
            deadline.now()
            current()
            if due is None:
                line = reader.readline(4096, deadline=deadline)
                deadline.now()
                if len(samples) >= 256 and line and line != "stop\n":
                    raise ValueError("Nach 256 Bildern nur noch stop.")
                frame = _frame(line, plan)
            else:
                frame = _wait_frame(reader, deadline, plan, due, frame, observe if snapshot is not None else None)
            if frame is None:
                confirm()
                if due is not None and deadline.now() >= due + period:
                    raise ScanError("Speichertakt vor STOP verpasst. Kein Nachholen.")
                break
            replies, inputs = frame
            if not samples and before_first is not None:
                before_first()
            confirm()
            stamp = deadline.now()
            current()
            if period is not None:
                if due is None:
                    due = stamp
                if not due <= stamp < due + period:
                    raise ScanError("Speichertakt verpasst. Kein Nachholen.")
                due += period
            if guard_projection:
                outputs = calculate(replies, now_ns=stamp, check_projection=check_projection)
            else:
                outputs = calculate(replies, now_ns=stamp)
            last = inputs
            samples.append((stamp, inputs, outputs.copy()))
            timing.add(stamp)
            deadline.now()
            confirm()
            if period is not None:
                finish = deadline.now()
                if finish >= due:
                    raise ScanError("Speichertakt überschritten. Kein Nachholen.")
                if rust_clock:
                    # Kein zusätzlicher Rust-Aufruf zwischen Eingabe und
                    # Scanstart. Die Gegenprüfung selbst zählt zum Intervall.
                    end = window(deadline.ready, timing.first, len(samples), stamp, finish)
                    if type(end) is not int or end != due:
                        raise ScanError("Rust-Taktende weicht vom Speichertakt ab.")
                    confirm()
                    if deadline.now() >= due:
                        raise ScanError("Speichertakt bei Rust-Prüfung überschritten. Kein Nachholen.")
                if len(samples) == count:
                    break
        complete = True
    finally:
        # Im Fehlerfall können sowohl Runtime.scan als auch evaluate bereits
        # STOP angefordert haben. Nur zur Fehlerbereinigung den letzten prüfen;
        # ein regulärer Abschluss verlangt weiterhin genau 0 → 1.
        generation = 0 if complete else scan.stop_generation
        if not complete and generation > 0 and scan.stopped_at_zero(generation - 1) is True:
            generation -= 1
        else:
            stop_private(scan.stop)
        if scan.stopped_at_zero(generation) is not True:
            raise ScanError("Kern-STOP nach Speicherlauf nicht bestätigt.")
    deadline.now()
    if steps is not None and len(steps) != len(samples):
        raise ScanError("Schrittfolge unvollständig.")
    report = _report(channels, samples, timing, steps)
    if period is not None:
        reason = "Anzahl erreicht" if len(samples) == count else "Bediener-STOP"
        report = f"Zyklischer Speicherlauf · Solltakt {period // 1_000_000} ms · {reason}\n" + report

    def confirm_stop(message="Abschlussbild des Speicherlaufs nicht bestätigt."):
        if scan.stopped_at_zero(0, inputs=last, scans=len(samples)) is not True:
            raise ScanError(message)
        deadline.now()
        current()

    confirm_stop()
    if after_stop is not None and samples:
        receipt = after_stop(samples, confirm_stop)
        confirm_stop("Abschlussbild nach Speicherung nicht bestätigt.")
        report = receipt + "\n" + report
    write_line(writer, report)
    if capture_stop and period is not None and len(samples) == count:
        # Nur nach vollständiger Ausgabe, nie nach Bediener-STOP. Eine spätere
        # Standprüfung darf weder die Uhr neu starten noch den alten Kern starten.
        confirm_stop("Abschlussbild nach Bericht nicht bestätigt.")

        def verify_stop():
            if scan.stopped_at_zero(0, inputs=last, scans=count) is not True:
                raise ScanError("Erster Kern nicht mehr im bestätigten STOP.")
            current()

        return verify_stop
