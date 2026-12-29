"""Symbolisches V2-ST direkt am gemischten E/A-Abbild im Speicher. Kein Buszugriff."""

import argparse
from functools import partial
from pathlib import Path
import sys
from typing import Callable, NamedTuple

from dp_profile import Plan
from profile_map import _bound_mapping, _digest, _resolve, _same_words, mapping_request
from project_versions import read_regular_file
from runner_preview import _bindings, _check_usage, _list, _name
from runtime import Runtime, ScanError
from sentinel.projects.profile_memory import MemoryInput, run_scans, schedule
from sentinel.projects.project_store import MAX_FILE_BYTES, decode_project, project_of
from sentinel.services.console_output import write_line
from st_cycle import bind_scan


class _Route(NamedTuple):
    channels: tuple
    addresses: tuple

    def project(self, words):
        result = dict.fromkeys(self.addresses, 0)
        for a, mask, target, bit in self.channels:
            if words[a] & mask:
                result[target] |= bit
        return result

    def confirms(self, words, result, *, all_sources=False):
        # Auch im Ziel alle nicht zugeordneten Bits prüfen, nicht nur den Pegel
        # der verwendeten Kanäle. Der Zuordnungsplan enthält keine Doppelziele.
        if (type(result) is not dict or tuple(result) != self.addresses
                or any(type(a) is not int or type(v) is not int or not 0 <= v <= 65535
                       for a, v in result.items())):
            return False
        rest = result.copy()
        unused = words.copy() if all_sources else None
        for a, mask, target, bit in self.channels:
            if bool(words[a] & mask) != bool(rest[target] & bit):
                return False
            rest[target] &= ~bit
            if unused is not None:
                unused[a] &= ~mask
        return not any(rest.values()) and (unused is None or not any(unused.values()))


def _routes(core, doc, plan):
    project = project_of(core)
    if set(project) != {"addresses", "program", "symbols"}:
        raise ValueError("Symbolisches V2-ST-Projekt erforderlich.")
    project["program"].encode("utf-8")
    symbols = _list(project["symbols"], 1, 256, "ST-Symbole")
    mapped, names = _bindings(doc["links"], symbols, _resolve(plan))
    _check_usage(core.st_bool_channels(), mapped, names)
    inputs, outputs, lines = [], [], []
    # Die Zuordnung nochmals direkt aus den Quelldaten prüfen. Ein direkter
    # ST-Operand braucht genauso einen Alias und eine explizite Verbindung.
    aliases = {s["name"]: (s["address"], s["port"], 1 << s["bit"]) for s in symbols}
    for entry in doc["links"]:
        name = entry["symbol"]
        key = aliases[name]
        link = entry["address"], entry["port"], 1 << entry["bit"]
        if mapped.get(key) != link or key[1] != link[1]:
            raise ValueError("Kanalbindung weicht von der Zuordnung ab.")
        if key[1] == "I":
            inputs.append((link[0], link[2], key[0], key[2]))
            lines.append(f"{_name(link)} → {name} ({_name(key)})")
        else:
            outputs.append((key[0], key[2], link[0], link[2]))
            lines.append(f"{name} ({_name(key)}) → {_name(link)}")
    writable = tuple(a for a, layout in plan.stations if layout.output_bytes)
    return _Route(tuple(inputs), core.addresses), _Route(tuple(outputs), writable), lines


class _MappedScan:
    """Ein V2-Kern; gemischte Stationswörter und Programmwörter bleiben getrennt."""

    def __init__(self, original, plan, incoming, outgoing):
        self.original = original
        self.plan = plan
        self.incoming = incoming
        self.outgoing = outgoing
        self._binding = original, plan, incoming, outgoing
        self._core = original.core
        self._checked = None
        self.inputs = dict.fromkeys(plan.addresses, 0)
        self.outputs = dict.fromkeys(outgoing.addresses, 0)
        self.source_i = dict.fromkeys(incoming.addresses, 0)
        self.source_q = dict.fromkeys(incoming.addresses, 0)
        self._ended = False

    @property
    def stop_generation(self):
        return self._core.stop_generation

    def current(self):
        original, plan, incoming, outgoing = self._binding
        if (self.original is not original or original.core is not self._core or self.plan is not plan
                or self.incoming is not incoming or self.outgoing is not outgoing):
            raise ScanError("E/A-Zuordnung während des Laufs ersetzt.")
        original.current()

    def ready_at_zero(self):
        return (not self._ended and self.original.ready_at_zero()
                and _same_words(self.inputs, dict.fromkeys(self.plan.addresses, 0))
                and _same_words(self.outputs, dict.fromkeys(self.outgoing.addresses, 0)))

    def prepare(self):
        header, _ = self.original.prepare()
        return header + " · gemischtes E/A-Abbild", self.calculate

    def prepare_native(self):
        from sentinel.native.rust_mapped import bind_routes

        header, calculate = self.prepare()
        native = bind_routes(self.plan, self.incoming, self.outgoing)
        if type(native) is not tuple or len(native) != 2 or not all(map(callable, native)):
            raise ScanError("Rust-E/A-Bindung unvollständig. Kein Ersatzlauf.")
        return header + " · Zuordnung Rust", partial(calculate, native=native)

    def calculate(self, replies, *, now_ns, check_projection, native=None):
        self.current()
        if self._ended:
            raise ScanError("E/A-Lauf bereits beendet.")
        # Unabhängig von der ersten Dekodierung im gemeinsamen Takt prüfen.
        mixed = {a: int.from_bytes(replies[a], "little") for a in self.plan.addresses}
        if not _same_words(self.plan.words(replies.copy()), mixed):
            raise ScanError("Gemischtes Eingangsbild nicht bestätigt.")
        source_i = self.incoming.project(mixed) if native is None else native[0](replies)
        if not self.incoming.confirms(mixed, source_i):
            raise ScanError("Eingangszuordnung nicht bestätigt.")
        image = {a: value.to_bytes(2, "little") for a, value in source_i.items()}
        check_projection()
        source_q = self.original.calculate(image, now_ns=now_ns)
        outputs = self.outgoing.project(source_q) if native is None else native[1](source_q)
        if not self.outgoing.confirms(source_q, outputs, all_sources=True):
            raise ScanError("Ausgangszuordnung nicht bestätigt.")
        self.inputs, self.outputs = mixed, outputs
        self.source_i, self.source_q = source_i, source_q
        # Beide Bitprüfungen sind abgeschlossen. Für spätere Bestätigungen
        # die vier vollständigen Bilder getrennt vom Adapterzustand halten.
        self._checked = (mixed.copy(), source_i.copy(), source_q.copy(), outputs.copy())
        return outputs.copy()

    def _confirmed_mapping(self, inputs, outputs):
        if self._checked is None:
            return False
        iw, source_i, source_q, qw = self._checked
        return (inputs == iw and outputs == qw and tuple(self.source_i) == self.incoming.addresses
                and _same_words(self.source_i, source_i)
                and _same_words(self.source_q, source_q))

    def confirms_round(self, inputs, outputs, *, scans, now_ns):
        return (not self._ended and _same_words(inputs, self.inputs)
                and _same_words(outputs, self.outputs) and tuple(outputs) == self.outgoing.addresses
                and self._confirmed_mapping(inputs, outputs)
                and self.original.confirms_round(self.source_i, self.source_q, scans=scans, now_ns=now_ns))

    def stop(self):
        # Auch bei erkannter Adapterverwechslung immer den anfangs gebundenen
        # Kern stoppen, nie einen nachträglich eingesetzten Ersatz.
        _, _, incoming, outgoing = self._binding
        self._ended = True
        self.outputs = dict.fromkeys(outgoing.addresses, 0)
        self.source_q = dict.fromkeys(incoming.addresses, 0)
        self._core.set_mode("STOP")

    def stopped_at_zero(self, generation, *, inputs=None, scans=None):
        original, _, incoming, outgoing = self._binding
        return (self._ended and (inputs is None or _same_words(self.inputs, inputs))
                and _same_words(self.outputs, dict.fromkeys(outgoing.addresses, 0))
                and _same_words(self.source_q, dict.fromkeys(incoming.addresses, 0))
                and original.core is self._core
                and original.stopped_at_zero(generation, inputs=None if inputs is None else self.source_i,
                                             scans=scans))


class MappedProject(NamedTuple):
    """Ein Originalkern mit festem Plan und den beiden geprüften Zuordnungen."""

    core: Runtime
    guard: Callable
    plan: Plan
    incoming: _Route
    outgoing: _Route
    digest: str
    channel_hash: str
    description: str

    def bind(self, backend):
        """Privater Scanadapter für Speichertakt oder einzelne Zeitstempel."""
        original = bind_scan(self.core, self.guard, "ST", self.digest, backend)
        return _MappedScan(original, self.plan, self.incoming, self.outgoing)

    def run(self, reader, writer, backend, period, count, *, rust_io, check_source, rust_clock=False,
            capture_stop=False):
        check_source()
        scan = self.bind(backend)
        display = tuple((a, bool(layout.output_bytes)) for a, layout in self.plan.stations)
        return run_scans(scan, reader, writer, period=period, count=count, current=scan.current,
                         prepare=scan.prepare_native if rust_io else scan.prepare, channels=display,
                         before_first=check_source, guard_projection=True, rust_clock=rust_clock,
                         capture_stop=capture_stop)


def prepare_project(source, mapping):
    doc, plan = _bound_mapping(source, mapping, "ST")
    core = decode_project(source)
    guard = core.volatile_st_guard(include_engine=False)
    incoming, outgoing, lines = _routes(core, doc, plan)
    digest, channel_hash = _digest(source), _digest(mapping)
    stations = " ".join(f"S{a}:{layout.input_bytes}/{layout.output_bytes}" for a, layout in plan.stations)
    description = "\n".join([
        f"Projekt SHA-256 {digest}", f"Kanaldatei SHA-256 {channel_hash}",
        f"Master {plan.master} · Bytes E/A: {stations}", *lines])
    return MappedProject(core, guard, plan, incoming, outgoing, digest, channel_hash, description)


def check_request(body):
    """Statischer Abgleich am ST-Original. Nur die beiden Texte aus der Anfrage."""
    _, source, mapping = mapping_request(body)
    project = prepare_project(source, mapping)
    core, plan = project.core, project.plan

    def connections(route, port):
        return [[_name((a, port, mask)), _name((b, port, bit))]
                for a, mask, b, bit in route.channels]

    result = {
        "project_sha256": project.digest, "mapping_sha256": project.channel_hash,
        "master": plan.master,
        "stations": [[a, layout.input_bytes, layout.output_bytes] for a, layout in plan.stations],
        "inputs": connections(project.incoming, "I"),
        "outputs": connections(project.outgoing, "Q"),
    }
    if (core.native_scan_bound or project.guard(core, reset=True) is not True
            or core.confirms_start(core.addresses) is not True):
        raise ValueError("Unbenutzter ST-Kern in STOP nicht bestätigt.")
    return result


def session(path, channels, reader, writer, backend=None, *, rust_io=False, rust_clock=False):
    def files():
        return read_regular_file(path, MAX_FILE_BYTES), read_regular_file(channels, MAX_FILE_BYTES)

    source, mapping = files()
    project = prepare_project(source, mapping)
    write_line(writer, "\n".join([
        "STOP · V2-ST mit E/A-Zuordnung · nur Speicher · kein Bus", project.description,
        "Nach Abgleich: ea-start PROJEKT_SHA256 KANAL_SHA256 TAKT_MS ANZAHL oder stop"]))
    line = reader.readline(4096)
    if line == "stop\n":
        write_line(writer, "STOP · kein E/A-Lauf gestartet.")
        return
    prefix = f"ea-start {project.digest} {project.channel_hash} "
    if not line.startswith(prefix) or not line.endswith("\n"):
        raise ValueError("Beide SHA-256 für den E/A-Start bestätigen.")
    period, count = schedule(line[len(prefix):-1], command="ea-start PROJEKT_SHA256 KANAL_SHA256")

    def check_files():
        if files() != (source, mapping):
            raise ValueError("Projekt oder Kanaldatei geändert. Erneut prüfen.")

    project.run(reader, writer, backend, period, count, rust_io=rust_io, check_source=check_files,
                rust_clock=rust_clock)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("project", type=Path, metavar="PROJEKT")
    parser.add_argument("channels", type=Path, metavar="KANALDATEI")
    parser.add_argument("--rust-scan", action="store_true", help="Automatische Rust-Kernwahl für das ST-Original")
    parser.add_argument("--rust-ea", action="store_true", help="Beide E/A-Zuordnungen zwingend in Rust")
    parser.add_argument("--rust-takt", action="count", default=0,
                        help="Zusätzlich das Zeitfenster jedes Scans mit Rust prüfen")
    args = parser.parse_args(argv)
    if args.rust_takt > 1:
        parser.error("--rust-takt nur einmal angeben.")
    try:
        reader = MemoryInput(sys.stdin)
        backend = None
        if args.rust_scan:
            from sentinel.native.rust_scan import RustScan
            backend = RustScan()
        session(args.project, args.channels, reader, sys.stdout, backend, rust_io=args.rust_ea,
                rust_clock=bool(args.rust_takt))
        return 0
    except (OSError, ValueError, RuntimeError, RecursionError, KeyboardInterrupt) as exc:
        reason = "Abbruch" if isinstance(exc, KeyboardInterrupt) else str(exc)
        try:
            write_line(sys.stderr, "E/A-Speicherlauf fehlgeschlagen: "
                       + "".join(c if c.isprintable() else "?" for c in reason[:400]))
        except (OSError, ValueError):
            pass
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
