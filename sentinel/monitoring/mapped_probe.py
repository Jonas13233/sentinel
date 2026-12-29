"""Gemeinsame V2-Nebenrechnung für bestätigte Mischbilder, ohne Transport oder Dateizugriff."""

from functools import partial
from hashlib import sha256

from runtime import ScanError
from sentinel.monitoring.mapped_series import MappedCycle, MappedSample


class MappedProbe(MappedCycle):
    """Prüft die Übernahme gegen die unabhängig vorgegebenen ST-Wörter und Startzeiten."""

    _error = ScanError

    def __init__(self, source, mapping, plan, rounds, backend, *, rust_io):
        stations = [{"address": a, "ident": layout.ident} for a, layout in plan.stations]
        super().__init__(source, mapping, master=plan.master, stations=stations, rounds=rounds,
                         rust_backend=backend, rust_io=rust_io)
        self._native = self._project.core.native_scan_bound
        self._rust_io = rust_io
        # partial.keywords ist veränderlich. Nicht nur das Aufrufobjekt,
        # sondern auch beide tatsächlich gewählten Projektionen festhalten.
        routes = self._calculate.keywords.get("native") if type(self._calculate) is partial else None
        if rust_io and (type(routes) is not tuple or len(routes) != 2 or not all(map(callable, routes))):
            raise self._error("Rust-E/A-Bindung nicht bestätigt. Kein Ersatzlauf.")
        self._binding = self._project, self._scan, self._calculate, routes
        self._records = []
        if tuple(sha256(data).hexdigest() for data in (source, mapping)) != (
                self._project.digest, self._project.channel_hash):
            raise self._error("E/A-Dateibindung nicht bestätigt.")

    def _bound(self):
        project, adapter, calculate, routes = self._binding
        if (self._project is not project or self._scan is not adapter or self._calculate is not calculate
                or self._rust_io is not (routes is not None)
                or (routes is not None and calculate.keywords.get("native") is not routes)
                or project.core.native_scan_bound is not self._native):
            raise self._error("Bindung der E/A-Probe geändert.")
        adapter.current()

    def _confirm(self):
        self._bound()
        super()._confirm()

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
            raise self._error(f"E/A-Runde {number} nicht bestätigt.") from None

    def confirm_stop(self):
        try:
            self._bound()
            if self._state != "finished":
                raise ValueError
            self._confirm_stop()
        except Exception:
            raise self._error("E/A-STOP nicht bestätigt.") from None

    def confirmed_rows(self):
        rows = self.result()
        if (type(rows) is not tuple or len(rows) != self._rounds or len(self._records) != self._rounds
                or any(row is not saved for row, saved in zip(rows, self._records))):
            raise self._error("E/A-Aufzeichnung nicht bestätigt.")
        self.confirm_stop()
        return rows


def report_lines(rows):
    """Nur für bestätigte Folgen. Herkunft und Beleggrenzen schreibt der jeweilige Aufrufer."""
    lines = []
    first = rows[0].start_ns
    for number, row in enumerate(rows, 1):
        ms, fraction = divmod(row.start_ns - first, 1_000_000)
        words = " · ".join(f"S{a} Soll-QW={q}" if q is not None else f"S{a} ohne Q"
                           for a, _, q in row.stations)
        lines.append(f"E/A #{number} +{ms}.{fraction:06d} ms · {words}")
    lines.append("E/A-STOP · alle berechneten Ausgänge 0.")
    return lines


def _replay(source, mapping, checked, backend):
    count = checked.summary.rounds
    if len(checked.starts) != count or len(checked.images) != count:
        raise ValueError("Unvollständige E/A-Eingangsfolge.")
    native = backend is not None
    with MappedProbe(source, mapping, checked.plan, count, backend, rust_io=native) as probe:
        if probe._native is not native:
            raise ScanError("Gewählter E/A-Scankern nicht gebunden. Kein Ersatzlauf.")
        for number, (stamp, image) in enumerate(zip(checked.starts, checked.images), 1):
            replies = dict(image)
            inputs = {a: int.from_bytes(data, "little") for a, data in image}
            if (tuple(replies.items()) != image or tuple(inputs) != checked.plan.addresses
                    or probe.observe(replies, number, stamp, inputs) is not True):
                raise ScanError(f"E/A-Bild {number} nicht bestätigt.")
    try:
        rows = probe.confirmed_rows()
        for row, stamp, image in zip(rows, checked.starts, checked.images):
            expected = tuple((a, int.from_bytes(data, "little")) for a, data in image)
            if row.start_ns != stamp or tuple(item[:2] for item in row.stations) != expected:
                raise ScanError("E/A-Folge weicht von den geprüften ST-Eingängen ab.")
        probe.confirm_stop()
        return probe._project.description, rows
    except BaseException:
        probe._discard()
        raise


def compare(source, mapping, checked, *, rust=False):
    """Erst nach Prüfung des Ziel-ST und seines STOP. Kein Beleg einer früheren Nebenrechnung."""
    description, rows = _replay(source, mapping, checked, None)
    if rust:
        from sentinel.native.rust_scan import RustScan

        backend = RustScan(force=True)
        if backend is None:
            raise ScanError("Rust-Scankern nicht verfügbar. Kein Ersatzlauf.")
        if _replay(source, mapping, checked, backend) != (description, rows):
            raise ScanError("Python und Rust liefern unterschiedliche E/A-Folgen.")
    engine = "Python und Rust gleich (Scankern und E/A)" if rust else "Python"
    lines = [f"Getrennte V2-ST-Originalprobe · {engine} · keine Ausgabe an den Bus", description,
             "Nur abgetastete Eingänge und Startzeiten · kein Nachweis einer damaligen E/A-Probe.",
             "Die ST-Rundenprüfsumme bindet weder das Originalpaar noch dessen Ergebnisse."]
    lines.extend(report_lines(rows))
    return "\n".join(lines)
