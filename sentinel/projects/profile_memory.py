"""Ein einziger, vom Bediener getakteter Speicherlauf. Keine Bus- oder Dateiausgabe."""

import os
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
        self.end = self.now() + _LIMIT_NS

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

    def readline(self, limit, *, deadline=None):
        # Auch eine nur teilweise geschriebene Pipe-Zeile darf die Grenze
        # nicht verlängern. Bei einem Terminal könnte ab 4096 Byte Text fehlen.
        size = min(limit, 4095)
        while b"\n" not in self.pending:
            if len(self.pending) >= size:
                raise ValueError("Speicherbefehl zu lang.")
            self._check_terminal()
            if deadline is not None:
                if not self.poll.poll(deadline.remaining_ms()):
                    raise ValueError("Zeitgrenze des Speicherlaufs erreicht.")
                deadline.now()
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


def _report(scan, samples, timing):
    lines = [f"Speicherlauf · {len(samples)} Bilder · kein Buszugriff"]
    intervals = timing.intervals()
    if intervals is not None:
        values = " / ".join(f"{n / 1e6:.6f}" for n in intervals)
        lines.append("Startabstände inkl. Bedienzeit · Min/Mittel/Max [ms]: " + values)
    for n, (stamp, inputs, outputs) in enumerate(samples, 1):
        lines.append(f"Bild {n} · +{(stamp - timing.first) / 1e6:.6f} ms")
        for a, layout in scan.plan.stations:
            q = f"berechnet={outputs[a]}" if layout.output_bytes else "keine Ausgänge"
            lines.append(f"S{a} IW={inputs[a]} {q}")
    lines.append("Speicherlauf beendet · Kern-STOP · alle Sollwörter 0")
    return "\n".join(lines)


def run(station, identity, reader, writer, backend):
    """Erst nach ID- und Paketprüfung einen eigenen Lauf zulassen. Kein Wiederanlauf."""
    job = station.select(identity)
    reference = ProfileScan(job.source)
    if canonical_json(reference.document()) != job.target:
        raise ValueError("Plan und ST passen nicht zum RAM-Ziel.")
    scan = reference if backend is None else ProfileScan(job.target, rust_backend=backend,
                                                         expected_scan=reference)
    plan = scan.plan
    timing = ScanTiming()
    samples = []
    last = dict.fromkeys(plan.addresses, 0)

    def current():
        if station.installed is not job or scan.plan is not plan:
            raise ScanError("RAM-Stand oder Plan während des Speicherlaufs ersetzt.")

    def confirm():
        current()
        if not samples:
            if scan.ready_at_zero() is not True:
                raise ScanError("Kein frischer Speicherlauf.")
        else:
            stamp, inputs, outputs = samples[-1]
            if scan.confirms_round(inputs, outputs, scans=len(samples), now_ns=stamp) is not True:
                raise ScanError("Letzte Speicherrunde nicht bestätigt.")

    complete = False
    try:
        confirm()
        if canonical_json(scan.document()) != job.target:
            raise ScanError("Prüfkern passt nicht zum RAM-Ziel.")
        calculate = checked_rounds(scan, "Speicherlauf")
        deadline = _Deadline()
        write_line(writer, f"Speicher bereit · RAM-Stand {identity} · Kern {'Rust' if scan.native else 'Python'}"
                   f" · Eingangsdekodierung {'Rust' if scan.native_inputs else 'Python'}"
                   "\nbild S…:HEX … (vollständig) oder stop · höchstens 256 Bilder in 60 s · kein Bus")
        while True:
            deadline.now()
            current()
            line = reader.readline(4096, deadline=deadline)
            deadline.now()
            if not line:
                raise ValueError("Eingabe vor stop beendet.")
            if line == "stop\n":
                confirm()
                break
            if len(samples) >= 256:
                raise ValueError("Nach 256 Bildern nur noch stop.")
            if (not line.startswith("bild ") or not line.isascii() or not line.endswith("\n")
                    or not line[5:-1].isprintable() or not line[5:-1].strip()):
                raise ValueError("Vollständiges bild oder stop erforderlich.")
            replies = _inputs(line[5:-1].split(), plan)
            inputs = plan.words(replies)
            confirm()
            stamp = deadline.now()
            current()
            outputs = calculate(replies, now_ns=stamp)
            last = inputs
            samples.append((stamp, inputs, outputs.copy()))
            timing.add(stamp)
            deadline.now()
            confirm()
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
    report = _report(scan, samples, timing)
    if scan.stopped_at_zero(0, inputs=last, scans=len(samples)) is not True:
        raise ScanError("Abschlussbild des Speicherlaufs nicht bestätigt.")
    deadline.now()
    current()
    write_line(writer, report)
