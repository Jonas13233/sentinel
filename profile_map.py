"""Symbolisches V2-ST oder explizit KOP V3 als Mischprofil prüfen und separat exportieren. Kein Buszugriff."""

import argparse
from hashlib import sha256
from pathlib import Path
import sys
from typing import NamedTuple

import dp_profile as profile
from project_store import MAX_FILE_BYTES, decode_project, parse_project_json, project_of
from project_versions import _export_new, read_regular_file
from runner_preview import _bindings, _check_types, _fields, _list, _name, _translate
from runner_service import canonical_json
from runtime import Runtime, ScanError


_FILENAME = "mischprofil.shadow.json"


def _digest(raw):
    return sha256(raw).hexdigest()


def _mapping(raw):
    if type(raw) is not bytes or not 1 <= len(raw) <= profile.MAX_BYTES:
        raise ValueError("Kanaldatei benötigt 1 Byte bis 64 KiB.")
    try:
        doc = parse_project_json(raw.decode("utf-8"))
    except (UnicodeError, RecursionError) as exc:
        raise ValueError("Ungültige UTF-8-Kanaldatei.") from exc
    _check_types(doc)
    _fields(doc, "format version project_sha256 master stations links", "Mischprofil-Zuordnung")
    if doc["format"] != "sentinel-profile-map" or doc["version"] != 1:
        raise ValueError("Zuordnung sentinel-profile-map Version 1 erforderlich.")
    return doc


def _resolve(plan):
    layouts = dict(plan.stations)

    def channel(entry):
        _fields(entry, "address port bit symbol", "Kanal")
        address, port, bit = entry["address"], entry["port"], entry["bit"]
        if type(address) is not int or address not in layouts or port not in ("I", "Q"):
            raise ValueError("Kanal benötigt eine geplante Stationsadresse und Richtung I oder Q.")
        layout = layouts[address]
        width = 8 * (layout.input_bytes if port == "I" else layout.output_bytes)
        if not width:
            raise ValueError(f"S{address} hat keine Ausgänge.")
        if type(bit) is not int or not 0 <= bit < width:
            raise ValueError(f"S{address}.{port}: Bit 0 bis {width - 1} erforderlich.")
        return address, port, bit, entry["symbol"]

    return channel


class _Translation(NamedTuple):
    raw: bytes
    scan: profile.ProfileScan
    review: str
    runtime: Runtime
    mapped: dict
    names: dict


def _kop_assignments(rungs):
    """Geprüfte KOP-Reihenfolge als Postfix: Zweig UND, Abschnitt ODER, Netzwerk UND."""
    assignments = []
    for address, mask, sections in rungs:
        steps = []
        for section_index, branches in enumerate(sections):
            for branch_index, contacts in enumerate(branches):
                for index, (station, bit, negated) in enumerate(contacts):
                    steps.append((station, bit))
                    if negated:
                        steps.append("NOT")
                    if index:
                        steps.append("AND")
                if branch_index:
                    steps.append("OR")
            if section_index:
                steps.append("AND")
        assignments.append((address, mask, tuple(steps)))
    return tuple(assignments)


def _verified(source, mapping, *, kop=False, rust_backend=None):
    """Gemeinsame Bytebindung, Übersetzung und Gegenprüfung für CLI und Simulator."""
    if type(source) is not bytes or not 1 <= len(source) <= MAX_FILE_BYTES:
        kind = "KOP" if kop else "ST"
        raise ValueError(f"{kind}-Projekt benötigt 1 Byte bis 64 KiB.")
    doc = _mapping(mapping)
    if doc["project_sha256"] != _digest(source):
        raise ValueError("Kanaldatei gehört nicht zur vorliegenden Projektdatei. Zuordnung erneut prüfen.")
    plan = profile._plan(doc["master"], doc["stations"])
    try:
        runtime = decode_project(source)
        project = project_of(runtime)
        if kop:
            instructions = _kop_assignments(runtime.kop_plan())
        else:
            if set(project) != {"addresses", "program", "symbols"}:
                raise ValueError("Symbolisches ST-Projekt Version 2 erforderlich.")
            project["program"].encode("utf-8")
            instructions = runtime.stateless_assignments()
    except (UnicodeError, RecursionError) as exc:
        kind = "KOP" if kop else "ST"
        raise ValueError(f"Ungültiges UTF-8-{kind}-Projekt.") from exc
    # KOP darf weitere, nicht benutzte Aliase in der Projektdatei enthalten.
    symbols = project["symbols"] if kop else _list(project["symbols"], 1, 256, "ST-Symbole")
    mapped, names = _bindings(doc["links"], symbols, _resolve(plan))
    program, expected = _translate(instructions, mapped, names)
    raw = canonical_json(dict(format="sentinel-dp-shadow", version=1, master=plan.master,
                              stations=doc["stations"], program=program))
    scan = profile.ProfileScan(raw, rust_backend=rust_backend)
    if rust_backend is not None:
        runtime.enable_rust_scan(rust_backend)
    if scan.plan != plan or scan.assignments() != expected:
        raise ValueError("Kompilierter Zielplan oder Zieltext weicht von der Zuordnung ab.")

    # Bindet auch reine Layoutänderungen an eine neue Sichtprüfung.
    hashes = [_digest(blob) for blob in (source, mapping, raw)]
    review = _digest(("sentinel-profile-export-v1\n" + "\n".join(hashes)).encode("ascii"))
    return _Translation(raw, scan, review, runtime, mapped, names)


def export_bytes(source, mapping):
    """Referenz für den Archivvergleich im STOP, ohne Scan oder Dateizugriff."""
    return _verified(source, mapping).raw


def _same_words(actual, expected):
    return (type(actual) is dict and actual == expected
            and all(type(a) is int and type(word) is int for a, word in actual.items()))


def _coil_tables(rungs, inputs):
    """Bit i jeder Spaltentabelle ist der Sollwert bei Eingangsmaske i."""
    count = 1 << len(inputs)  # Auf höchstens 4096 Bilder begrenzt.
    all_on = (1 << count) - 1
    columns = {}
    for i, (station, _, bit) in enumerate(inputs):
        # Ab Bit 0 wechseln gleich lange Blöcke von Nullen und Einsen.
        width = 1 << i
        columns[station, bit] = int(("1" * width + "0" * width) * (count // (2 * width)), 2)

    # KOP- und Zielkern können denselben Rust-Auswerter verwenden.
    # Deshalb unabhängig von Postfix, ST und Scan-ABI alle Zeilen parallel prüfen.
    tables = []
    for _, _, sections in rungs:
        supply = all_on
        for branches in sections:
            paths = 0
            for contacts in branches:
                conducting = all_on
                for station, bit, negated in contacts:
                    signal = columns[station, bit]
                    conducting &= (all_on ^ signal) if negated else signal
                paths |= conducting
            supply &= paths
        tables.append(supply)
    return tables


def _compare_kop(job):
    """Alle belegten Eingänge variieren, keine Masken aus dem Zieltext ableiten."""
    source, target = job.runtime, job.scan
    rungs = source.kop_plan()
    inputs = sorted({(station, "I", bit) for _, _, sections in rungs for branches in sections
                     for contacts in branches for station, bit, _ in contacts})
    coils = [(station, "Q", bit) for station, bit, _ in rungs]
    if set(inputs + coils) != job.mapped.keys():
        raise ValueError("Kanalbelegung weicht vom KOP-Scanplan ab.")
    if len(inputs) > 12:
        raise ValueError("KOP-Vergleich: höchstens 12 verschiedene benutzte Eingänge.")
    count = 1 << len(inputs)
    tables = _coil_tables(rungs, inputs)
    on = [0] * len(coils)
    examples = []
    try:
        generation = source.stop_generation
        source.set_mode("RUN", expected_stop_generation=generation)
        for index in range(count):
            image = dict.fromkeys(source.addresses, 0)
            words = dict.fromkeys(target.plan.addresses, 0)
            for bit, key in enumerate(inputs):
                if index & (1 << bit):
                    image[key[0]] |= key[2]
                    address, _, mask = job.mapped[key]
                    words[address] |= mask
            replies = {a: words[a].to_bytes(layout.input_bytes, "little")
                       for a, layout in target.plan.stations}
            reference = source.scan(image, now_ns=index)
            # Nur die Spulen dürfen Bits setzen, auch im Quellabbild.
            allowed = dict.fromkeys(source.addresses, 0)
            expected = {a: 0 for a, layout in target.plan.stations if layout.output_bytes}
            error = f"KOP-Vergleich bei Maske {index} nicht bestätigt. Kein Export."
            row = 1 << index
            for i, key in enumerate(coils):
                if tables[i] & row:
                    allowed[key[0]] |= key[2]
                    address, _, mask = job.mapped[key]
                    expected[address] |= mask
                    on[i] += 1
            actual, result = target.evaluate(replies, now_ns=index, with_inputs=True)
            if (source.stop_generation != generation or source.mode != "RUN" or target.mode != "RUN"
                    or not _same_words(reference, allowed)
                    or source.station_words() != tuple((a, image[a], allowed[a]) for a in source.addresses)
                    or not _same_words(actual, words) or not _same_words(result, expected)):
                raise ValueError(error)
            if count <= 16:
                active = [job.names[k] for k in coils if reference[k[0]] & k[2]]
                examples.append(f"Maske {index} · EIN: " + (", ".join(active) or "–"))
    finally:
        try:
            source.set_mode("STOP")
        finally:
            target.stop()
    if source.mode != "STOP" or target.mode != "STOP" or any(q for _, _, q in source.station_words()):
        raise ValueError("STOP nach KOP-Vergleich nicht bestätigt. Kein Export.")
    lines = [f"KOP V3 · {count} von {count} Eingangsbildern gleich · beide Prüfkerne in STOP",
             "Maskenbits ab Bit 0: " + ", ".join(job.names[key] for key in inputs)]
    lines.extend(f"{job.names[key]}: EIN in {n} von {count} Bildern" for key, n in zip(coils, on))
    return lines + examples


def preview_kop(source, mapping, *, rust_backend=None):
    """Nur ausdrücklich gewählter Offline-Weg; keine V3-Annahme im V2-Paket."""
    job = _verified(source, mapping, kop=True, rust_backend=rust_backend)
    comparison = _compare_kop(job)
    if rust_backend is not None:
        source_kernel = "Rust" if job.runtime.native_scan_bound else "Python"
        target_kernel = "Rust" if job.scan.native else "Python"
        comparison.append(f"Kernwahl im Vergleich: KOP {source_kernel} · Mischprofil {target_kernel}")
    return _report(source, mapping, job, comparison)


def preview(source, mapping):
    return _report(source, mapping, _verified(source, mapping), ())


def _report(source, mapping, job, comparison):
    raw, scan, review, _, mapped, names = job
    lines = ["Offline-Vorschau · keine Übernahme, kein Start, keine Gerätefreigabe",
             f"Projekt SHA-256: {_digest(source)}", f"Kanaldatei SHA-256: {_digest(mapping)}"]
    lines.extend(f"{names[key]}: {_name(key)} → {_name(mapped[key])}" for key in sorted(mapped))
    lines.extend(comparison)
    lines.extend(["Geprüfter Zieltext:", scan.document()["program"].rstrip(), profile.check(raw, [])])
    if len(scan.plan.stations) > 3:
        lines.append("Mehr als drei Stationen: nur Offline-Prüfung, kein aktiver Nullversuch.")
    lines.append(f"Zieldatei SHA-256: {_digest(raw)}")
    return raw, "\n".join(lines), review


def _request(body, fields):
    data = parse_project_json(body.decode("utf-8"))
    _fields(data, fields, "Mischprofil-Vorschau")
    if type(data["source"]) is not str or type(data["mapping"]) is not str:
        raise ValueError("Projekt und Kanaldatei als UTF-8-Text erforderlich.")
    return data, _verified(data["source"].encode("utf-8"), data["mapping"].encode("utf-8"))


def preview_request(body):
    """Zwei unveränderte UTF-8-Dateitexte, keine Pfade, keine Dateizugriffe."""
    _, job = _request(body, "source mapping")
    scan, review = job.scan, job.review
    try:
        zeros = {a: bytes(layout.input_bytes) for a, layout in scan.plan.stations}
        result = scan.evaluate(zeros, now_ns=0)
        words = [result.get(a) for a in scan.plan.addresses]
        # Separater Abgleich, damit die bestehende CLI-Prüfsumme unverändert bleibt.
        binding = b"sentinel-profile-zero-v1\n" + review.encode("ascii") + b"\n" + canonical_json(words)
        return {"target": job.raw.decode("utf-8"), "review": review,
                "at_zero": words, "zero_sha256": _digest(binding)}
    except ScanError as exc:
        raise ValueError("Nullbild des Mischprofils konnte nicht berechnet werden.") from exc
    finally:
        scan.stop()


def probe_request(body):
    """Genau ein künstliches Signalbild auf zwei privaten, zustandslosen Kernen."""
    data, job = _request(body, "source mapping review active")
    # Vergleich mit CLI- oder Webvorschau, kein Ticket und keine Rechtevergabe.
    if data["review"] != job.review:
        raise ValueError("Übersetzung geändert. Erneut vorprüfen.")
    active = _list(data["active"], 0, 256, "Eingeschaltete Symbole")
    allowed = {job.names[key] for key in job.mapped if key[1] == "I"}
    if any(type(name) is not str or name not in allowed for name in active) or len(set(active)) != len(active):
        raise ValueError("Nur zugeordnete Eingangssymbole, jedes höchstens einmal.")

    source, target = job.runtime, job.scan
    inputs = dict.fromkeys(source.addresses, 0)
    words = dict.fromkeys(target.plan.addresses, 0)
    for key, (address, port, mask) in job.mapped.items():
        if port == "I" and job.names[key] in active:
            inputs[key[0]] |= key[2]
            words[address] |= mask
    replies = {a: words[a].to_bytes(layout.input_bytes, "little") for a, layout in target.plan.stations}
    try:
        source.set_mode("RUN")
        reference = source.scan(inputs, now_ns=0)
        expected = {a: 0 for a, layout in target.plan.stations if layout.output_bytes}
        for (station, port, source_mask), (address, _, mask) in job.mapped.items():
            if port == "Q" and reference[station] & source_mask:
                expected[address] |= mask
        actual, result = target.evaluate(replies, now_ns=0, with_inputs=True)
        if source.mode != "RUN" or target.mode != "RUN" or actual != words or result != expected:
            raise ValueError("Signalprobe nicht bestätigt: Quell- und Zielabbild prüfen.")
        rows = [[a, replies[a].hex(), result.get(a)] for a in target.plan.addresses]
        binding = b"sentinel-profile-probe-v1\n" + canonical_json([job.review, active, rows])
        return {"stations": rows, "sample_sha256": _digest(binding)}
    except ScanError as exc:
        raise ValueError("Signalprobe fehlgeschlagen. Kein Ergebnis.") from exc
    finally:
        source.set_mode("STOP")
        target.stop()


def _export(directory, raw):
    _export_new(directory, _FILENAME, raw)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("projekt", type=Path)
    parser.add_argument("kanaele", type=Path)
    parser.add_argument("--kop", action="store_true",
                        help="KOP V3 statt V2-ST; bis 12 benutzte Eingänge vollständig vergleichen")
    parser.add_argument("--rust-scan", action="store_true",
                        help="Nur mit --kop: Rust laden, Kern je nach Plangröße auswählen")
    parser.add_argument("--export", nargs=2, action="append", metavar=("ORDNER", "PRÜFSUMME"))
    args = parser.parse_args(argv)
    if args.export and len(args.export) != 1:
        parser.error("Genau ein Exportziel zulässig.")
    if args.rust_scan and not args.kop:
        parser.error("--rust-scan erfordert --kop.")
    try:
        backend = None
        if args.rust_scan:
            from rust_scan import RustScan
            backend = RustScan()
        source = read_regular_file(args.projekt, MAX_FILE_BYTES)
        mapping = read_regular_file(args.kanaele, profile.MAX_BYTES)
        if args.kop:
            raw, report, review = preview_kop(source, mapping, rust_backend=backend)
        else:
            raw, report, review = preview(source, mapping)
        if not args.export:
            print(f"{report}\nPrüfsumme für Export: {review}", flush=True)
            return 0
        directory, confirmation = args.export[0]
        if not directory.strip():
            raise ValueError("Export erfordert einen ausdrücklich angegebenen Zielordner.")
        if confirmation != review:
            raise ValueError("Prüfsumme passt nicht. Projekt, Kanaldatei und Ziel erneut prüfen.")
        print(report, flush=True)
        _export(Path(directory), raw)
        try:
            print(f"{_FILENAME} neu angelegt. Keine Übernahme in die Konsole.", flush=True)
        except (OSError, ValueError, KeyboardInterrupt) as exc:
            raise ValueError("Datei angelegt, Erfolgsausgabe fehlgeschlagen. Ziel prüfen.") from exc
        return 0
    except (ValueError, ScanError, OSError, KeyboardInterrupt) as exc:
        detail = ("Lokaler Datei- oder Ausgabefehler." if isinstance(exc, OSError)
                  else "Abbruch." if isinstance(exc, KeyboardInterrupt) else str(exc))
        message = "".join(c if c.isprintable() else "?" for c in detail[:400])
        print("Mischprofil-Export nicht bestätigt: " + message, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
