"""Optionale SFC-Nebenrechnung. Keine Transportfunktion, keine Rückgabe an den Treiber."""

from hashlib import sha256

from dp_profile import MAX_BYTES
from project_versions import read_regular_file
from sentinel.profibus.live_wire import WireError
from sfc_profile import Sample, SfcCycle


class ShadowSfc(SfcCycle):
    """Ein zusätzlicher privater Kern für genau einen vorab bestätigten Nullversuch."""

    def __init__(self, paths, scan, rounds, backend):
        source, mapping = (read_regular_file(path, MAX_BYTES) for path in paths)
        stations = [{"address": a, "ident": layout.ident} for a, layout in scan.plan.stations]
        try:
            super().__init__(source, mapping, master=scan.plan.master, stations=stations,
                             rounds=rounds, rust_backend=backend)
        except (ValueError, RecursionError, OverflowError):
            raise ValueError("SFC-Projekt, Kanaldatei, Stationsplan oder Schritttabelle nicht bestätigt.") from None
        self._source = sha256(source).hexdigest()
        self._mapping = sha256(mapping).hexdigest()
        self._records = []
        self.ready(scan, rounds)

    def ready(self, scan, rounds):
        if (self._state != "ready" or self._rounds != rounds or self._job.plan != scan.plan
                or self._samples or self._records):
            raise WireError("SFC-Probe nicht bereit.")
        self._previous_step(0)

    @property
    def key(self):
        engine = "R" if self._native else "P"
        return f"SFC-{engine}-{self._source[:12]}-{self._mapping[:12]}"

    def describe(self):
        engine = "Rust-Tabelle" if self._native else "Python"
        return (f"SFC V5 · getrennte Nebenrechnung ({engine}) · keine Ausgabe an den Bus\n"
                f"SFC-Projekt SHA-256: {self._source}\nSFC-Kanaldatei SHA-256: {self._mapping}")

    def observe(self, replies, number, stamp, inputs):
        """Erst nach ST-Übernahme. Auch Zeit und nicht verwendete Eingänge abgleichen."""
        try:
            self.feed(replies.copy(), number=number, now_ns=stamp)
            if (len(self._records) != number - 1 or len(self._samples) != number
                    or type(self._last) is not int or self._last != stamp):
                raise ValueError
            row = self._samples[-1]
            active = self._records[-1][1].following if self._records else self._job.initial
            following, outputs = self._job._expected(inputs, active)
            expected = tuple((a, iw, outputs.get(a)) for a, iw in inputs.items())
            if (type(row) is not Sample or type(row.executed) is not int or type(row.following) is not int
                    or row != (active, following, expected) or type(row.stations) is not tuple
                    or any(type(entry) is not tuple or any(v is not None and type(v) is not int for v in entry)
                           for entry in row.stations)):
                raise ValueError
            if number == self._rounds:
                if self._state != "complete":
                    raise ValueError
                self._job._confirm_stop(inputs=self._inputs, scans=number)
            elif self._state != "open" or self._previous_step(number) != following:
                raise ValueError
            self._records.append((stamp, row))
            return True
        except Exception:
            # Keine Diagnosetexte des privaten Kerns oder Prozesswerte im Fehlerprotokoll.
            raise WireError(f"SFC-Runde {number} nicht bestätigt.") from None

    def confirm_stop(self):
        if self._state != "finished":
            raise WireError("SFC-Abschluss nicht bestätigt.")
        self._job._confirm_stop(inputs=self._inputs, scans=self._rounds)

    def confirm(self, trace):
        """Nach Adapterschluss: nur unveränderte Proben beider Kerne zulassen."""
        try:
            rows = self.result()
            if (type(rows) is not tuple or len(rows) != self._rounds
                    or len(self._records) != self._rounds or len(trace.samples) != self._rounds):
                raise ValueError
            for row, (stamp, original), (start, stations) in zip(rows, self._records, trace.samples):
                if (row is not original or stamp != start
                        or tuple(item[:2] for item in row.stations) != tuple(item[:2] for item in stations)):
                    raise ValueError
            self.confirm_stop()
        except Exception:
            raise WireError("SFC-Folge oder abschließender STOP nicht bestätigt.") from None

    def report(self, trace):
        self.confirm(trace)
        lines = [self.describe(), "Vorläufige SFC-Rechenwerte · keine Busbefehle · nicht Teil der ST-Rundenprüfsumme",
                 "Nur nach abschließender Vergleichszeile und Exit 0 verwenden."]
        lines.extend(self._report_lines())
        return "\n".join(lines)

    def _report_lines(self):
        """Nur nach confirm(trace); die Beleggrenzen hängen vom Aufrufer ab."""
        lines = []
        first = self._records[0][0]
        for number, (stamp, sample) in enumerate(self._records, 1):
            ms, fraction = divmod(stamp - first, 1_000_000)
            words = " · ".join(f"S{a} Soll-QW={q}" if q is not None else f"S{a} ohne Q"
                               for a, _, q in sample.stations)
            lines.append(f"SFC #{number} +{ms}.{fraction:06d} ms Schritt "
                         f"{sample.executed} → {sample.following} · {words}")
        lines.append(f"SFC-STOP · Schritt {self._job.initial} · alle berechneten Ausgänge 0.")
        return lines
