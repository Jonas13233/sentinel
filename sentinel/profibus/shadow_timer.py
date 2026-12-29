"""Eine optionale Timer-Nebenrechnung. Keine Transportfunktion oder Steuerbefehle."""

from hashlib import sha256

from dp_profile import MAX_BYTES
from project_versions import read_regular_file
from runner_preview import _name
from runtime import ScanError
from sentinel.monitoring.timer_cycle import TimerCycle
from sentinel.monitoring.ton_replay import _reference
from sentinel.profibus.live_wire import WireError


class ShadowTimer(TimerCycle):
    """Genau eine direkte Zeitstrecke neben dem unveränderten ST-Scan."""

    def __init__(self, kind, paths, scan, rounds, backend):
        source, mapping = (read_regular_file(path, MAX_BYTES) for path in paths)
        stations = [{"address": a, "ident": layout.ident} for a, layout in scan.plan.stations]
        try:
            super().__init__(source, mapping, kind=kind, master=scan.plan.master, stations=stations,
                             rounds=rounds, rust_backend=backend)
        except (ValueError, ScanError, RecursionError, OverflowError):
            raise WireError("Timerprojekt, Typ, Kanaldatei, Stationsplan oder Kernwahl nicht bestätigt.") from None
        self._source = sha256(source).hexdigest()
        self._mapping = sha256(mapping).hexdigest()
        self._native = backend is not None
        self._circuit = self._run.circuit
        self._records = []
        self._start = None
        self.ready(scan, rounds)

    def ready(self, scan, rounds):
        try:
            if (self._state != "ready" or self._samples or self._records or self._run.stop_attempts
                    or self._rounds != rounds or self._plan != scan.plan
                    or self._run.circuit is not self._circuit or self._run.native is not self._native
                    or self._run.core.timer_plan(self._circuit.kind) != self._circuit[:4]):
                raise ValueError
            self._run.check_ready()
        except Exception:
            raise WireError("Timerprobe nicht bereit.") from None

    @property
    def key(self):
        engine = "R" if self._native else "P"
        return f"TIMER-{self._circuit.kind}-{engine}-{self._source[:12]}-{self._mapping[:12]}"

    def describe(self):
        c = self._circuit
        engine = "Rust" if self._native else "Python"
        return (f"{c.kind} · getrennte Nebenrechnung ({engine}) · keine Ausgabe an den Bus\n"
                f"{_name(c.contact)} → {c.kind} (PT={c.pt} ms) → {_name(c.lamp)}\n"
                f"Timerprojekt SHA-256: {self._source}\nTimer-Kanaldatei SHA-256: {self._mapping}")

    def observe(self, replies, number, stamp, inputs):
        """Nur die bestätigte ST-Runde übernehmen. Keine Prozesswerte zurückgeben."""
        try:
            image = replies.copy()
            self.feed(image, number=number, now_ns=stamp)
            if (len(self._records) != number - 1 or len(self._samples) != number
                    or self._plan.words(image) != inputs or self._run.circuit is not self._circuit
                    or self._run.native is not self._native):
                raise ValueError

            # Aus den ST-Wörtern statt aus dem Kontakt des Timeradapters
            # ableiten. Auch den letzten Wert nach dem direkten STOP prüfen.
            c = self._circuit
            high = bool(inputs[c.contact[0]] & c.contact[2])
            previous = bool(self._records[-1][1][1]) if self._records else False
            start, et, q = _reference(c.kind, c.pt, stamp, high, previous, self._start)
            expected = (stamp, int(high), et, int(q), c.lamp[2] if q else 0)
            row = self._samples[-1]
            if (type(row) is not tuple or row != expected or any(type(v) is not int for v in row)
                    or self._run.stamp != stamp or self._run.high is not high or self._run.start != start):
                raise ValueError
            if number == self._rounds:
                if self._state != "complete":
                    raise ValueError
                self._run.confirm_stop(number)
            elif self._state != "open" or not self._run.confirmed(number):
                raise ValueError
            self._records.append((tuple(inputs.items()), row))
            self._start = start
            return True
        except Exception:
            raise WireError(f"Timerrunde {number} nicht bestätigt.") from None

    def discard_finished(self):
        """Auch nach Adapterschluss bleibt der Beleg bis zur Ausgabe vorläufig."""
        if self._state == "finished":
            self._records.clear()
            self._discard()

    def confirm_stop(self):
        try:
            if (self._state != "finished" or self._run.circuit is not self._circuit
                    or self._run.native is not self._native):
                raise ValueError
            self._run.confirm_stop(self._rounds)
        except Exception:
            raise WireError("Timer-STOP nicht bestätigt.") from None

    def confirm(self, trace):
        """Die freigegebene Folge an alle aufgezeichneten ST-Bilder binden."""
        try:
            rows = self.result()
            if (type(rows) is not tuple or len(rows) != self._rounds
                    or len(self._records) != self._rounds or len(trace.samples) != self._rounds):
                raise ValueError
            for row, (words, original), (stamp, stations) in zip(rows, self._records, trace.samples):
                if row is not original or row[0] != stamp or words != tuple(item[:2] for item in stations):
                    raise ValueError
            self.confirm_stop()
        except Exception:
            raise WireError("Timerfolge oder abschließender STOP nicht bestätigt.") from None

    def report(self, trace):
        self.confirm(trace)
        lines = [self.describe(), "Vorläufige Timerwerte · keine Busbefehle · nicht Teil der ST-Rundenprüfsumme",
                 "Nur nach abschließender Vergleichszeile und Exit 0 verwenden."]
        first = self._records[0][1][0]
        c = self._circuit
        for number, (_, (stamp, high, et, q, word)) in enumerate(self._records, 1):
            ms, fraction = divmod(stamp - first, 1_000_000)
            lines.append(f"{c.kind} #{number} +{ms}.{fraction:06d} ms · IN={high} · ET={et} ms · Q={q} · "
                         f"S{c.lamp[0]} Soll-QW={word}")
        lines.append(f"{c.kind}-STOP · zurückgesetzt · ET=0 ms · Q=0 · alle berechneten Ausgänge 0.")
        return "\n".join(lines)
