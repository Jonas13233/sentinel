"""V2-ST am bestätigten Mischbild. Keine Transportfunktion oder Ausgabe an den Treiber."""

from dp_profile import MAX_BYTES
from project_versions import read_regular_file
from runtime import ScanError
from sentinel.monitoring.mapped_probe import MappedProbe, report_lines
from sentinel.profibus.live_wire import WireError


class ShadowMapped(MappedProbe):
    """Privater Originalkern und eigene Bitzuordnung für genau einen Nullversuch."""

    _error = WireError

    def __init__(self, paths, scan, rounds, backend, *, rust_io):
        self._paths = tuple(paths)
        self._files = self._read()
        try:
            super().__init__(*self._files, scan.plan, rounds, backend, rust_io=rust_io)
        except (ValueError, ScanError, RecursionError, OverflowError):
            raise WireError("V2-ST, Kanaldatei, Stationsplan oder Kernwahl nicht bestätigt.") from None
        self.ready(scan, rounds)

    def _read(self):
        return tuple(read_regular_file(path, MAX_BYTES) for path in self._paths)

    def check_files(self):
        if self._read() != self._files:
            raise WireError("V2-ST oder Kanaldatei seit der Anzeige geändert. Kein Adapter geöffnet.")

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

    def discard_finished(self):
        """Auch nach Adapterschluss bleibt das Ergebnis bis zum Beleg vorläufig."""
        self._records.clear()
        if self._state == "finished":
            self._discard()

    def confirm(self, trace):
        try:
            rows = self.confirmed_rows()
            if len(trace.samples) != self._rounds:
                raise ValueError
            for row, (stamp, stations) in zip(rows, trace.samples):
                if (row.start_ns != stamp
                        or tuple(item[:2] for item in row.stations) != tuple(item[:2] for item in stations)):
                    raise ValueError
            self.confirm_stop()
        except Exception:
            raise WireError("E/A-Folge oder abschließender STOP nicht bestätigt.") from None

    def report(self, trace):
        self.confirm(trace)
        lines = [self.describe(), "Vorläufige E/A-Rechenwerte · keine Busbefehle · nicht Teil der ST-Rundenprüfsumme",
                 "Nur nach abschließender Vergleichszeile und Exit 0 verwenden."]
        lines.extend(report_lines(self._records))
        return "\n".join(lines)
