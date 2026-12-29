"""V2-ST am bestätigten Mischbild. Keine Transportfunktion oder Ausgabe an den Treiber."""

from functools import partial
from hashlib import sha256

from dp_profile import MAX_BYTES
from project_versions import read_regular_file
from runtime import ScanError
from sentinel.monitoring.mapped_series import MappedCycle, MappedSample
from sentinel.profibus.live_wire import WireError


class ShadowMapped(MappedCycle):
    """Privater Originalkern und eigene Bitzuordnung für genau einen Nullversuch."""

    def __init__(self, paths, scan, rounds, backend, *, rust_io):
        self._paths = tuple(paths)
        self._files = self._read()
        stations = [{"address": a, "ident": layout.ident} for a, layout in scan.plan.stations]
        try:
            super().__init__(*self._files, master=scan.plan.master, stations=stations, rounds=rounds,
                             rust_backend=backend, rust_io=rust_io)
        except (ValueError, ScanError, RecursionError, OverflowError):
            raise WireError("V2-ST, Kanaldatei, Stationsplan oder Kernwahl nicht bestätigt.") from None
        self._native = self._project.core.native_scan_bound
        self._rust_io = rust_io
        # partial.keywords ist veränderlich. Nicht nur das Aufrufobjekt,
        # sondern auch beide tatsächlich gewählten Projektionen festhalten.
        routes = self._calculate.keywords.get("native") if type(self._calculate) is partial else None
        if rust_io and (type(routes) is not tuple or len(routes) != 2 or not all(map(callable, routes))):
            raise WireError("Rust-E/A-Bindung nicht bestätigt. Kein Ersatzlauf.")
        self._binding = self._project, self._scan, self._calculate, routes
        self._records = []
        if tuple(sha256(data).hexdigest() for data in self._files) != (
                self._project.digest, self._project.channel_hash):
            raise WireError("E/A-Dateibindung nicht bestätigt.")
        self.ready(scan, rounds)

    def _read(self):
        return tuple(read_regular_file(path, MAX_BYTES) for path in self._paths)

    def check_files(self):
        if self._read() != self._files:
            raise WireError("V2-ST oder Kanaldatei seit der Anzeige geändert. Kein Adapter geöffnet.")

    def _bound(self):
        project, adapter, calculate, routes = self._binding
        if (self._project is not project or self._scan is not adapter or self._calculate is not calculate
                or self._rust_io is not (routes is not None)
                or (routes is not None and calculate.keywords.get("native") is not routes)
                or project.core.native_scan_bound is not self._native):
            raise WireError("Bindung der E/A-Probe geändert.")
        adapter.current()

    def _confirm(self):
        self._bound()
        super()._confirm()

    def ready(self, scan, rounds):
        self._bound()
        if (self._state != "ready" or self._samples or self._records or self._stop_attempted
                or self._rounds != rounds or self._project.plan != scan.plan
                or self._scan.ready_at_zero() is not True):
            raise WireError("E/A-Probe nicht bereit.")

    @property
    def key(self):
        engines = ("R" if self._native else "P") + ("R" if self._rust_io else "P")
        return f"EA-{engines}-{self._project.digest[:12]}-{self._project.channel_hash[:12]}"

    def describe(self):
        scan = "Rust" if self._native else "Python"
        io = "Rust" if self._rust_io else "Python"
        return (f"V2-ST-Original · getrennte Nebenrechnung (Kern {scan}, E/A {io}) · keine Ausgabe an den Bus\n"
                + self._project.description)

    def observe(self, replies, number, stamp, inputs):
        """Exakt das bestätigte ST-Bild übernehmen, auch unbenutzte Eingänge prüfen."""
        try:
            self._bound()
            self.feed(replies.copy(), number=number, now_ns=stamp)
            self._bound()
            if len(self._records) != number - 1 or len(self._samples) != number:
                raise ValueError
            row = self._samples[-1]
            # Das getrennt geprüfte Projektionsabbild bleibt auch beim sofortigen
            # STOP der letzten Runde erhalten. Die aktuellen Ausgänge sind dann 0.
            mixed, _, _, outputs = self._scan._checked
            expected = tuple((a, iw, outputs.get(a)) for a, iw in inputs.items())
            if (mixed != inputs or type(row) is not MappedSample or type(row.start_ns) is not int
                    or row.start_ns != stamp or type(row.stations) is not tuple or row.stations != expected
                    or any(type(entry) is not tuple or any(v is not None and type(v) is not int for v in entry)
                           for entry in row.stations)):
                raise ValueError
            if number == self._rounds:
                if self._state != "complete":
                    raise ValueError
                self._confirm_stop()
            elif (self._state != "open" or self._scan.confirms_round(
                    inputs, outputs, scans=number, now_ns=stamp) is not True):
                raise ValueError
            self._records.append(row)
            return True
        except Exception:
            raise WireError(f"E/A-Runde {number} nicht bestätigt.") from None

    def discard_finished(self):
        """Auch nach Adapterschluss bleibt das Ergebnis bis zum Beleg vorläufig."""
        self._records.clear()
        if self._state == "finished":
            self._discard()

    def confirm_stop(self):
        try:
            self._bound()
            if self._state != "finished":
                raise ValueError
            self._confirm_stop()
        except Exception:
            raise WireError("E/A-STOP nicht bestätigt.") from None

    def confirm(self, trace):
        try:
            rows = self.result()
            if (type(rows) is not tuple or len(rows) != self._rounds
                    or len(self._records) != self._rounds or len(trace.samples) != self._rounds):
                raise ValueError
            for row, original, (stamp, stations) in zip(rows, self._records, trace.samples):
                if (row is not original or row.start_ns != stamp
                        or tuple(item[:2] for item in row.stations) != tuple(item[:2] for item in stations)):
                    raise ValueError
            self.confirm_stop()
        except Exception:
            raise WireError("E/A-Folge oder abschließender STOP nicht bestätigt.") from None

    def report(self, trace):
        self.confirm(trace)
        lines = [self.describe(), "Vorläufige E/A-Rechenwerte · keine Busbefehle · nicht Teil der ST-Rundenprüfsumme",
                 "Nur nach abschließender Vergleichszeile und Exit 0 verwenden."]
        first = self._records[0].start_ns
        for number, row in enumerate(self._records, 1):
            ms, fraction = divmod(row.start_ns - first, 1_000_000)
            words = " · ".join(f"S{a} Soll-QW={q}" if q is not None else f"S{a} ohne Q"
                               for a, _, q in row.stations)
            lines.append(f"E/A #{number} +{ms}.{fraction:06d} ms · {words}")
        lines.append("E/A-STOP · alle berechneten Ausgänge 0.")
        return "\n".join(lines)
