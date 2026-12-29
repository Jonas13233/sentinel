"""Gemischtes ET-200L-Prüfprofil: vollständige Beispielrunde ohne Buszugriff prüfen."""

from contextlib import contextmanager
import re
import sys
from threading import RLock
from typing import NamedTuple

from sentinel.projects.project_store import canonical_json, parse_project_json
from runtime import ScanError, _profile_runtime


MAX_BYTES = 65536


class Layout(NamedTuple):
    ident: int
    config: tuple
    input_bytes: int
    output_bytes: int


# Bewusst nur die im Prüfpfad vorhandenen Formate. Kein Rückschluss aus Adresse oder GSD.
_COMBINED = Layout(0x0017, (0x21, 0x11), 2, 2)
_INPUTS = Layout(0x0015, (0x00, 0x13), 4, 0)
_LAYOUTS = {layout.ident: layout for layout in (_COMBINED, _INPUTS)}


def _address(value):
    if type(value) is not int or not 0 <= value <= 125:
        raise ValueError("Für Master und Stationen sind ganzzahlige Adressen 0 bis 125 erforderlich.")
    return value


class Plan(NamedTuple):
    master: int
    stations: tuple

    @property
    def addresses(self):
        return tuple(address for address, _ in self.stations)

    def zero_payloads(self):
        """Nutzdaten der Nullanforderung, kein Telegramm und keine Sendefunktion."""
        return {address: bytes(layout.output_bytes) for address, layout in self.stations}

    def words(self, replies):
        return self._image(replies, packed=False)

    def _image(self, replies, *, packed):
        if (type(replies) is not dict or len(replies) != len(self.stations)
                or any(type(a) is not int for a in replies)):
            raise ValueError("Eine eindeutige Eingangsantwort pro Station erforderlich.")
        image = [] if packed else {}
        for address, layout in self.stations:
            data = replies.get(address)
            if type(data) is not bytes or len(data) != layout.input_bytes:
                raise ValueError(f"S{address}: genau {layout.input_bytes} Eingangsbytes erwartet.")
            if packed:
                image.append(data)
            else:
                image[address] = int.from_bytes(data, "little")
        return b"".join(image) if packed else image


def _plan(master, stations):
    master = _address(master)
    if type(stations) is not list or not 1 <= len(stations) <= 32:
        raise ValueError("1 bis 32 Stationen erforderlich.")
    entries = {}
    for station in stations:
        if type(station) is not dict or set(station) != {"address", "ident"}:
            raise ValueError("Station benötigt genau address und ident.")
        address = _address(station["address"])
        if address == master:
            raise ValueError(f"S{address} kollidiert mit der Masteradresse.")
        if address in entries:
            raise ValueError(f"S{address} ist doppelt belegt.")
        ident = station["ident"]
        if type(ident) is not int or ident not in _LAYOUTS:
            raise ValueError(f"S{address}: nur Ident 23 (0x0017) oder 21 (0x0015) zulässig.")
        entries[address] = _LAYOUTS[ident]
    return Plan(master, tuple(entries.items()))


class ProfileScan:
    """Getrennte Auswertung: keine editierbare Simulator-Runtime, kein Ausgangstreiber."""

    def __init__(self, raw, *, rust_backend=None, expected_scan=None):
        if type(raw) is not bytes or not 0 < len(raw) <= MAX_BYTES:
            raise ValueError("Prüfprofil benötigt 1 Byte bis 64 KiB.")
        try:
            doc = parse_project_json(raw.decode("utf-8"))
        except (UnicodeError, RecursionError) as exc:
            raise ValueError("Kein gültiges UTF-8-JSON-Prüfprofil.") from exc
        if (type(doc) is not dict or set(doc) != {"format", "version", "master", "stations", "program"}
                or doc["format"] != "sentinel-dp-shadow" or type(doc["version"]) is not int
                or doc["version"] != 1):
            raise ValueError("Eigenes Prüfprofil sentinel-dp-shadow Version 1 erforderlich.")
        self._plan = _plan(doc["master"], doc["stations"])
        if type(doc["program"]) is not str:
            raise ValueError("ST-Programm als Text erforderlich.")
        doc["program"].encode("utf-8")  # Auch isolierte Surrogate aus JSON-Escapes abweisen.
        bits = {}
        for address, layout in self._plan.stations:
            bits[address, "I"] = layout.input_bytes * 8
            bits[address, "Q"] = layout.output_bytes * 8
        self._program = doc["program"]
        self._core = _profile_runtime(self._program, bits)
        # Die native Bindung selbst wertet bereits Prüfmuster aus.
        if expected_scan is not None and (self.plan != expected_scan.plan
                                          or self.assignments() != expected_scan.assignments()):
            raise ValueError("Scanplan des RAM-Ziels weicht von der Übersetzung ab.")
        self.native = rust_backend is not None and self._core.enable_rust_scan(rust_backend)
        self.native_inputs = self.native and hasattr(self._core._native_scan[2], "decode_scan")
        self._start_stop = RLock()
        self._ended = False

    @property
    def plan(self):
        return self._plan

    def document(self):
        """Geordneter Plan und unveränderter ST-Quelltext dieses Scans, ohne Prozesswerte."""
        return {"format": "sentinel-dp-shadow", "version": 1, "master": self.plan.master,
                "stations": [{"address": address, "ident": layout.ident}
                             for address, layout in self.plan.stations],
                "program": self._program}

    def assignments(self):
        """Unveränderliche Anweisungen für den Offline-Zielvergleich."""
        return self._core.stateless_assignments()

    @property
    def mode(self):
        return self._core.mode

    @property
    def stop_generation(self):
        return self._core.stop_generation

    def evaluate(self, replies, *, now_ns, with_inputs=False):
        """Nur die Eingänge des übernommenen Scans für den privaten Verlauf kopieren."""
        if self._ended:
            raise ValueError("Prüflauf beendet. Für einen neuen Lauf das Profil erneut prüfen.")
        generation = self.stop_generation
        try:
            if self.native_inputs and type(now_ns) is int and 0 <= now_ns < 1 << 64:
                words = self.plan._image(replies, packed=True)
            else:
                words = self.plan.words(replies)
            if self.mode == "STOP":
                # Nur den ersten Übergang mit stop() serialisieren. Der
                # Rechenkern selbst darf STOP nicht hinter dem FFI-Aufruf sperren.
                with self._start_stop:
                    if self._ended or self.stop_generation != generation:
                        raise ValueError("STOP während der Eingangsübernahme.")
                    self._core.set_mode("RUN")
            if self._ended or self.stop_generation != generation:
                raise ValueError("STOP während der Eingangsübernahme.")
            result = self._core.scan(words, now_ns=now_ns)
            # Vor der Projektion auch reine Eingangsstationen prüfen: dort
            # darf selbst ein später ausgeblendetes Sollbit nie gesetzt sein.
            if (type(result) is not dict or len(result) != len(self.plan.stations)
                    or any(type(a) is not int for a in result)):
                raise ScanError("Unvollständiges Sollabbild im Mischprofil.")
            calculated = {}
            for address, layout in self.plan.stations:
                word = result.get(address)
                if type(word) is not int or not 0 <= word <= (65535 if layout.output_bytes else 0):
                    raise ScanError(f"S{address}: Sollabbild passt nicht zum Stationsprofil.")
                if layout.output_bytes:
                    calculated[address] = word
            sample = (self._core._inputs.copy(), calculated) if with_inputs else calculated
            if self._ended or self.stop_generation != generation or self.mode != "RUN":
                raise ValueError("STOP während der Profilauswertung.")
            return sample
        except BaseException as primary:
            try:
                self.stop()
            except (Exception, KeyboardInterrupt, SystemExit) as failure:
                # Selbst bei unterbrochenem Rücksetzen nie wieder scannen.
                # Das Phasenprotokoll braucht weiterhin den ursprünglichen Fehler.
                self._ended = True
                raise primary from failure
            raise

    def preview_image(self, replies, *, index=0):
        """Ein Bild eines frischen, privaten Engineering-Prüflaufs übernehmen."""
        # Die Vergleichswerte aus den ursprünglichen Bytes bilden, nicht aus
        # dem Decoder-Ergebnis. Auch der erste Scan darf keine Daten verleihen.
        expected = {a: int.from_bytes(data, "little") for a, data in replies.items()}
        sample = self.evaluate(replies.copy(), now_ns=index, with_inputs=True)
        if type(sample) is not tuple or len(sample) != 2:
            raise ScanError("Unvollständige Beispielrunde.")
        actual, result = sample
        if (type(actual) is not dict or actual != expected
                or self.confirms_image(actual, result, scans=index + 1) is not True
                or self._ended is not False or self.mode != "RUN"
                or type(self.stop_generation) is not int or self.stop_generation != 0):
            raise ScanError("Prozessabbild der Beispielrunde nicht bestätigt.")
        return result.copy()

    def confirms_image(self, inputs, outputs, *, scans=None):
        """Beim Offline-Vergleich auch die gehaltenen Wörter reiner E-Stationen prüfen."""
        if (type(outputs) is not dict
                or any(type(a) is not int or type(q) is not int or not 0 <= q <= 65535
                       for a, q in outputs.items())):
            return False
        full = outputs.copy()
        for address, layout in self.plan.stations:
            if not layout.output_bytes:
                if address in full:
                    return False
                full[address] = 0
        return (self._core.confirms_words(inputs=inputs, outputs=full, scans=scans) is True
                and self._core.addresses == self.plan.addresses)

    def ready_at_zero(self):
        """Unbenutzter Prüfkern im STOP, weder ein RUN- noch ein STOP-Abbild übernommen."""
        return self._core.confirms_start(self.plan.addresses) is True and self._ended is False

    def confirms_round(self, inputs, outputs, *, scans, now_ns):
        """Gehaltenes Bild und Übernahmezeit des frischen Mischprofil-Laufs."""
        if self.confirms_image(inputs, outputs, scans=scans) is not True:
            return False
        return self._core.confirms_run_at(now_ns) is True and self._ended is False

    def stopped_at_zero(self, generation, *, inputs=None, scans=None):
        """Genau ein STOP seit der Bezugsmarke, kein physischer AUS-Nachweis."""
        if (type(generation) is not int or generation < 0
                or self._core.confirms_words(inputs=inputs, scans=scans) is not True):
            return False
        current = self.stop_generation
        return (type(current) is int and current == generation + 1 and self._ended is True
                and self.mode == "STOP" and self._core.addresses == self.plan.addresses)

    def stop(self):
        with self._start_stop:
            self._ended = True
            self._core.set_mode("STOP")


def channel_usage(raw):
    """Statische Bitmasken aus dem übersetzten Profil, ohne Scan oder E/A-Abbild."""
    scan = ProfileScan(raw)
    reads = dict.fromkeys(scan.plan.addresses, 0)
    writes = dict.fromkeys(scan.plan.addresses, 0)
    for target, mask, steps in scan.assignments():
        writes[target] |= mask
        for step in steps:
            if isinstance(step, tuple):
                source, bit = step
                reads[source] |= bit
    return {"master": scan.plan.master, "stations": [
        {"address": address, "ident": layout.ident, "read_mask": reads[address],
         "write_mask": writes[address] if layout.output_bytes else None}
        for address, layout in scan.plan.stations]}


def _inputs(args, plan):
    if not args:
        return {a: bytes(layout.input_bytes) for a, layout in plan.stations}
    replies = {}
    for arg in args:
        match = re.fullmatch(r"S([0-9]{1,3}):([0-9a-fA-F]{4}|[0-9a-fA-F]{8})", arg)
        if not match or int(match[1]) in replies:
            raise ValueError("Pro Station einmal S<Adresse>:<Hexbytes> in Empfangsreihenfolge angeben.")
        replies[int(match[1])] = bytes.fromhex(match[2])
    return replies


@contextmanager
def private_preview(scan, replies, *, scans=1, source=None, inputs=None):
    """Erst nach bestätigtem STOP aller verwendeten Prüfkerne ein Ergebnis freigeben."""
    addresses = source.addresses if source is not None else None
    plan = scan.plan
    # STOP löscht Q, nicht das letzte tatsächlich übernommene Eingangsbild.
    expected = {a: int.from_bytes(data, "little") for a, data in replies.items()}
    try:
        try:
            for core in (scan,) if source is None else (source, scan):
                if core.mode != "STOP" or type(core.stop_generation) is not int or core.stop_generation != 0:
                    raise ScanError("Kein frischer Prüfkern.")
            yield
        finally:
            # Ein Fehler des ersten STOP darf den zweiten niemals überspringen.
            try:
                if source is not None:
                    stop_private(source.set_mode, "STOP")
            finally:
                stop_private(scan.stop)
        if scan.stopped_at_zero(0, inputs=expected, scans=scans) is not True or scan.plan is not plan:
            raise ScanError("Ziel-STOP nicht bestätigt.")
        if source is not None and (source.confirms_words(inputs=inputs, scans=1) is not True
                                   or source.mode != "STOP" or source.addresses != addresses
                                   or type(source.stop_generation) is not int or source.stop_generation != 1):
            raise ScanError("Quell-STOP nicht bestätigt.")
    except (RuntimeError, ValueError, TypeError, LookupError, OSError, ArithmeticError, AttributeError) as exc:
        # Keine internen Ausnahmen, Eingaben oder Teilergebnisse im HTTP-Fehler.
        raise ValueError("Prüfabbild oder abschließender STOP nicht bestätigt. Kein Ergebnis.") from exc


def check_request(body):
    """Zwei rein rechnerische Abbildungen für den Profil-Editor; keine laufende SPS."""
    data = parse_project_json(body.decode("utf-8"))
    if (type(data) is not dict or set(data) != {"profile", "inputs"}
            or type(data["profile"]) is not str or type(data["inputs"]) is not list):
        raise ValueError("Profiltext und vollständige Eingangsfolge erforderlich.")
    scan = ProfileScan(data["profile"].encode("utf-8"))
    plan = scan.plan
    args = data["inputs"]
    if len(args) != len(plan.stations) or any(type(arg) is not str for arg in args):
        raise ValueError("Eine Eingangsangabe je Station erforderlich.")
    replies = _inputs(args, plan)
    plan.words(replies.copy())  # Vor dem ersten Scan auf Vollständigkeit und Länge prüfen.
    with private_preview(scan, replies, scans=2):
        zero = scan.preview_image(_inputs([], plan))
        result = scan.preview_image(replies, index=1)
        return {"master": plan.master, "stations": [
            {"address": a, "ident": layout.ident, "input": replies[a].hex(),
             "computed": result.get(a), "at_zero": zero.get(a)}
            for a, layout in plan.stations]}


def stop_private(reset, *args):
    """Einen unterbrochenen Prüf-STOP nachholen, niemals die Prüfung wiederholen."""
    try:
        reset(*args)
    except KeyboardInterrupt:
        reset(*args)
        raise


def checked_rounds(scan, context):
    """Eine Zählung pro privatem Lauf. Der Aufrufer prüft Start und STOP."""

    generation = scan.stop_generation
    number = 0

    def calculate(replies, *, now_ns):
        nonlocal number
        # Den Bericht nicht an einen veränderlichen Eingabepuffer binden.
        expected = {a: int.from_bytes(data, "little") for a, data in replies.items()}
        sample = scan.evaluate(replies.copy(), now_ns=now_ns, with_inputs=True)
        if type(sample) is not tuple or len(sample) != 2:
            raise ScanError(f"{context}: Unvollständige Rechenrunde.")
        actual, result = sample
        if (scan.mode != "RUN" or scan.stop_generation != generation
                or type(actual) is not dict or actual != expected
                or any(type(a) is not int or type(i) is not int for a, i in actual.items())):
            raise ScanError("Eingangsübernahme bei der ST-Nachrechnung nicht bestätigt.")
        if type(result) is not dict or any(type(a) is not int or type(q) is not int for a, q in result.items()):
            raise ScanError("Ungültige Ausgangswörter bei der ST-Nachrechnung.")
        number += 1
        if scan.confirms_round(expected, result, scans=number, now_ns=now_ns) is not True:
            raise ScanError(f"{context}: Prozessabbild nicht bestätigt.")
        return result

    return calculate


def simulate(raw, target, sequence, *, verify, rust_backend=None):
    """Manuelle Folge am installierten ST-Ziel. Keine Wartezeit, kein Bus."""
    period, _, body = sequence.partition(" ")
    frames = body.split("|")
    if (len(sequence) > 4096 or not re.fullmatch(r"[1-9][0-9]{0,2}", period)
            or not 1 <= int(period) < 300 or not 2 <= len(frames) <= 256
            or (len(frames) - 1) * int(period) >= 10000):
        raise ValueError("Takt 1–299 ms, 2–256 Bilder mit | trennen, letzte Runde vor 10000 ms.")
    step = int(period)
    reference = ProfileScan(raw)
    if canonical_json(reference.document()) != target:
        raise ValueError("Plan und ST passen nicht zum RAM-Ziel.")
    images = []
    for number, frame in enumerate(frames, 1):
        try:
            if not frame.strip():
                raise ValueError("Vollständiges Eingangsbild erforderlich.")
            replies = _inputs(frame.split(), reference.plan)
            reference.plan.words(replies)  # Alle Längen und Adressen vor der ersten Runde prüfen.
        except ValueError as exc:
            raise ValueError(f"Bild {number}: {exc}") from exc
        images.append(replies)

    # Die vollständige Paketprüfung kann selbst viele Prüfbilder auswerten.
    # Erst nach der letzten Eingabeprüfung, aber vor Bindung und Simulation.
    verify()
    scan = reference if rust_backend is None else ProfileScan(target, rust_backend=rust_backend,
                                                             expected_scan=reference)
    with private_preview(scan, images[-1], scans=len(images)):
        if scan.ready_at_zero() is not True or canonical_json(scan.document()) != target:
            raise ScanError("Kein frischer Prüfkern für das RAM-Ziel.")
        calculate = checked_rounds(scan, "RAM-Simulation")
        lines = [f"RAM-Simulation · Ziel-ST · {len(images)} Runden · kein Buszugriff",
                 f"Simulierter Takt {step} ms · Kern {'Rust' if scan.native else 'Python'}"
                 f" · Eingangsdekodierung {'Rust' if scan.native_inputs else 'Python'}"]
        for index, replies in enumerate(images):
            ms = index * step
            result = calculate(replies, now_ns=ms * 1_000_000)
            lines.append(f"Runde {index + 1} · +{ms} ms")
            for address, layout in reference.plan.stations:
                q = f"berechnet={result[address]}" if layout.output_bytes else "keine Ausgänge"
                iw = int.from_bytes(replies[address], "little")
                lines.append(f"S{address} IW={iw} {q}")
    lines.append("Simulation beendet · Kern-STOP · alle Sollwörter 0")
    return "\n".join(lines)


def check(raw, args, *, rust_backend=None):
    scan = ProfileScan(raw, rust_backend=rust_backend)
    generation = scan.stop_generation
    try:
        replies = _inputs(args, scan.plan)
        words = {a: int.from_bytes(data, "little") for a, data in replies.items()}
        result = scan.evaluate(replies.copy(), now_ns=0)
        if (scan.confirms_image(words, result, scans=1) is not True or scan.mode != "RUN"
                or scan.stop_generation != generation):
            raise ValueError("Prozessabbild der Beispielrunde nicht bestätigt.")
        lines = [f"Offline-Prüfung · Master {scan.plan.master} · kein Buszugriff",
                 "Manuelle Beispieldaten" if args else "Alle Eingänge 0"]
        if rust_backend is not None:
            lines.append("Scankern: " + ("Rust" if scan.native else "Python"))
            lines.append("Eingangsdekodierung: " + ("Rust" if scan.native_inputs else "Python"))
        for a, layout in scan.plan.stations:
            value = f"berechnet={result[a]}" if a in result else "keine Ausgänge"
            lines.append(f"S{a} · 0x{layout.ident:04X} · E/A {layout.input_bytes}/{layout.output_bytes} Byte"
                         f" · Eingang={replies[a].hex(' ')} · {value}")
        if not args and any(result.values()):
            lines.append("WARNUNG: Bei Eingängen 0 wären Ausgänge EIN.")
        report = "\n".join(lines)
    finally:
        stop_private(scan.stop)
    if scan.stopped_at_zero(generation, inputs=words, scans=1) is not True:
        raise ValueError("STOP nach Beispielrunde nicht bestätigt.")
    return report


def main():
    try:
        result = check(sys.stdin.buffer.read(MAX_BYTES + 1), sys.argv[1:])
    except (ValueError, OSError, ScanError) as exc:
        print(f"Prüfung abgelehnt: {exc}", file=sys.stderr)
        return 1
    print(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
