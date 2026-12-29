"""V2-ST, KOP V3 oder FUP V4 als Mischprofil prüfen und separat exportieren. Kein Buszugriff."""

import argparse
from hashlib import sha256
from pathlib import Path
import sys
from typing import NamedTuple

import dp_profile as profile
from sentinel.services.console_output import check_output, write_line
from sentinel.projects.project_store import MAX_FILE_BYTES, canonical_json, decode_project, parse_project_json, project_of
from project_versions import _export_new, graph_revision, read_regular_file
from runner_preview import _bindings, _check_types, _fields, _list, _name, _translate
from runtime import Runtime, ScanError, _MAX_EXPRESSION_STEPS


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


def _check_kop_plan(source, project, plan):
    """Kontakte und Verzweigungen direkt gegen die V3-Datei prüfen, nicht gegen erzeugtes ST."""
    def mismatch():
        raise ValueError("KOP-Scanplan weicht von der Projektdatei ab. Kein Export.")

    def paired(original, compiled):
        if len(original) != len(compiled):
            mismatch()
        return zip(original, compiled)

    def signal(operand, station, port, mask):
        name = operand.upper()
        if (type(station) is not int or type(mask) is not int or not 0 < mask <= 32768
                or mask & (mask - 1) or aliases.get(name, name) != _name((station, port, mask))):
            mismatch()

    if parse_project_json(source.decode("utf-8")) != {"version": 3, **project}:
        mismatch()
    aliases = {s["name"].upper(): f"S{s['address']}.{s['port']}{s['bit']}" for s in project["symbols"]}
    for rung, (station, mask, sections) in paired(project["graph"]["rungs"], plan):
        signal(rung["coil"], station, "Q", mask)
        for section, branches in paired(rung["sections"], sections):
            for branch, contacts in paired(section["branches"], branches):
                for contact, (address, bit, negated) in paired(branch, contacts):
                    if contact["negated"] is not negated:
                        mismatch()
                    signal(contact["operand"], address, "I", bit)


def _check_fup_plan(source, project, plan):
    """Plan auf die ursprünglichen Blöcke, Pinverbindungen und Operanden zurückführen."""
    def mismatch():
        raise ValueError("FUP-Scanplan weicht von der Projektdatei ab. Kein Export.")

    if parse_project_json(source.decode("utf-8")) != {"version": 4, **project}:
        mismatch()
    nodes = project["graph"]["nodes"]
    pins = {(w["to"], w["pin"]): w["from"] for w in project["graph"]["wires"]}
    aliases = {s["name"].upper(): f"S{s['address']}.{s['port']}{s['bit']}" for s in project["symbols"]}
    seen = set()
    for slot, kind, args in plan:
        if slot in seen or not 0 <= slot < len(nodes) or kind != nodes[slot]["type"]:
            mismatch()
        node = nodes[slot]
        if kind in ("IN", "OUT"):
            # Nicht erneut resolve_operand aufrufen: beide Scans und die
            # Solltabellen könnten sonst denselben vertauschten Alias benutzen.
            operand = node["operand"].upper()
            address, mask, *args = args
            port = "I" if kind == "IN" else "Q"
            if (not 0 < mask <= 32768 or mask & (mask - 1)
                    or aliases.get(operand, operand) != _name((address, port, mask))):
                mismatch()
        for pin, driver in enumerate(args):
            if driver not in seen or pins.pop((node["id"], pin), None) != nodes[driver]["id"]:
                mismatch()
        seen.add(slot)
    if pins or len(seen) != len(nodes):
        mismatch()


def _fup_assignments(plan):
    """Je Block einen begrenzten Postfix-Ausdruck aufbauen, nie Pfade rekursiv entfalten."""
    expressions, assignments = {}, []
    for slot, kind, args in plan:
        if kind == "IN":
            expressions[slot] = (args,)
        elif kind == "OUT":
            address, mask, driver = args
            assignments.append((address, mask, expressions[driver]))
        else:
            parts = [expressions[driver] for driver in args]
            # Aufeinanderfolgende Negationen paarweise aufheben. Selbst
            # lange NOT-Ketten brauchen so keine zusätzliche ST-Schachtelung.
            if kind == "NOT" and parts[0][-1] == "NOT":
                expressions[slot] = parts[0][:-1]
                continue
            # Ein Treiber darf beide Pins speisen. Schon vor der Verdopplung
            # begrenzen, selbst wenn erst viele Blöcke später ein OUT folgt.
            if 1 + sum(map(len, parts)) > _MAX_EXPRESSION_STEPS:
                raise ValueError(f"FUP-Verzweigung ergibt mehr als {_MAX_EXPRESSION_STEPS} "
                                 "ST-Schritte pro Ausgang. Kein Export.")
            expressions[slot] = tuple(step for part in parts for step in part) + (kind,)
    return tuple(assignments)


def _bound_mapping(source, mapping, kind):
    if type(source) is not bytes or not 1 <= len(source) <= MAX_FILE_BYTES:
        raise ValueError(f"{kind}-Projekt benötigt 1 Byte bis 64 KiB.")
    doc = _mapping(mapping)
    if doc["project_sha256"] != _digest(source):
        raise ValueError("Kanaldatei gehört nicht zur vorliegenden Projektdatei. Zuordnung erneut prüfen.")
    return doc, profile._plan(doc["master"], doc["stations"])


def _verified(source, mapping, *, kop=False, fup=False, rust_backend=None):
    """Gemeinsame Bytebindung, Übersetzung und Gegenprüfung für CLI und Simulator."""
    if kop and fup:
        raise ValueError("Nur eine Grafiksprache wählen.")
    kind = "KOP" if kop else "FUP" if fup else "ST"
    doc, plan = _bound_mapping(source, mapping, kind)
    try:
        runtime = decode_project(source)
        project = project_of(runtime)
        if kop:
            rungs = runtime.kop_plan()
            _check_kop_plan(source, project, rungs)
            instructions = _kop_assignments(rungs)
        elif fup:
            blocks = runtime.fup_plan()
            _check_fup_plan(source, project, blocks)
            instructions = _fup_assignments(blocks)
        else:
            if set(project) != {"addresses", "program", "symbols"}:
                raise ValueError("Symbolisches ST-Projekt Version 2 erforderlich.")
            project["program"].encode("utf-8")
            instructions = runtime.stateless_assignments()
    except (UnicodeError, RecursionError) as exc:
        raise ValueError(f"Ungültiges UTF-8-{kind}-Projekt.") from exc
    # Grafikprojekte dürfen weitere, nicht benutzte Aliase enthalten.
    symbols = project["symbols"] if kop or fup else _list(project["symbols"], 1, 256, "ST-Symbole")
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


def graph_export_bytes(source, mapping, language):
    """Statischer Archivvergleich; die Signalbilder prüft separat die STOP-Konsole."""
    if language not in ("KOP", "FUP"):
        raise ValueError("KOP oder FUP für das Grafikpaket erforderlich.")
    job = _verified(source, mapping, kop=language == "KOP", fup=language == "FUP")
    # _translate verlangt genau eine Bindung pro tatsächlich benutztem
    # Signal. Wiederholte Kontakte und Abzweige zählen deshalb nur einmal.
    _check_input_count(sum(port == "I" for _, port, _ in job.mapped), language)
    return job.raw


def _check_input_count(count, language):
    if count > 12:
        raise ValueError(f"{language}-Vergleich: höchstens 12 verschiedene benutzte Eingänge.")


def _same_words(actual, expected):
    return (type(actual) is dict and actual == expected
            and all(type(a) is int and type(word) is int for a, word in actual.items()))


def _input_tables(inputs, language):
    """Bit i jeder Spaltentabelle ist der Sollwert bei Eingangsmaske i."""
    _check_input_count(len(inputs), language)
    count = 1 << len(inputs)  # Auf höchstens 4096 Bilder begrenzt.
    all_on = (1 << count) - 1
    columns = {}
    for i, (station, _, bit) in enumerate(inputs):
        # Ab Bit 0 wechseln gleich lange Blöcke von Nullen und Einsen.
        width = 1 << i
        columns[station, bit] = int(("1" * width + "0" * width) * (count // (2 * width)), 2)

    return columns, all_on


def _coil_tables(rungs, inputs):
    columns, all_on = _input_tables(inputs, "KOP")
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


def _kop_tables(job):
    """Alle belegten Eingänge variieren, keine Masken aus dem Zieltext ableiten."""
    rungs = job.runtime.kop_plan()
    inputs = sorted({(station, "I", bit) for _, _, sections in rungs for branches in sections
                     for contacts in branches for station, bit, _ in contacts})
    coils = [(station, "Q", bit) for station, bit, _ in rungs]
    return inputs, coils, _coil_tables(rungs, inputs)


def _fup_tables(job):
    """Erwartete OUT-Spalten direkt im Blockplan, ohne ST-Entfaltung oder Scan-ABI."""
    plan = job.runtime.fup_plan()
    inputs = sorted({(args[0], "I", args[1]) for _, kind, args in plan if kind == "IN"})
    columns, all_on = _input_tables(inputs, "FUP")
    values, coils, tables = {}, [], []
    for slot, kind, args in plan:
        if kind == "IN":
            values[slot] = columns[args]
        elif kind == "NOT":
            values[slot] = all_on ^ values[args[0]]
        elif kind == "AND":
            values[slot] = values[args[0]] & values[args[1]]
        elif kind == "OR":
            values[slot] = values[args[0]] | values[args[1]]
        elif kind == "OUT":
            address, mask, driver = args
            coils.append((address, "Q", mask))
            tables.append(values[driver])
        else:
            raise ValueError("Unbekannter FUP-Block. Kein Export.")
    return inputs, coils, tables


def _compare_kop(job):
    return _compare_images(job, "KOP", 3, *_kop_tables(job))


def _compare_fup(job):
    return _compare_images(job, "FUP", 4, *_fup_tables(job))


def _compare_images(job, language, version, inputs, coils, tables):
    source, target = job.runtime, job.scan
    if set(inputs + coils) != job.mapped.keys():
        raise ValueError(f"Kanalbelegung weicht vom {language}-Scanplan ab.")
    count = 1 << len(inputs)
    on = [0] * len(coils)
    examples = []
    addresses = source.addresses
    generation = source.stop_generation
    target_generation = target.stop_generation
    try:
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
            reference = source.scan(image.copy(), now_ns=index)
            # Nur die belegten Ausgänge dürfen Bits setzen, auch im Quellabbild.
            allowed = dict.fromkeys(source.addresses, 0)
            expected = {a: 0 for a, layout in target.plan.stations if layout.output_bytes}
            error = f"{language}-Vergleich bei Maske {index} nicht bestätigt. Kein Export."
            row = 1 << index
            for i, key in enumerate(coils):
                if tables[i] & row:
                    allowed[key[0]] |= key[2]
                    address, _, mask = job.mapped[key]
                    expected[address] |= mask
                    on[i] += 1
            actual, result = target.evaluate(replies, now_ns=index, with_inputs=True)
            if (not _same_words(reference, allowed) or not _same_words(actual, words)
                    or not _same_words(result, expected)
                    or source.confirms_words(inputs=image, outputs=allowed, scans=index + 1) is not True
                    or target.confirms_image(words, expected, scans=index + 1) is not True
                    or source.addresses != addresses or source.mode != "RUN" or target.mode != "RUN"
                    or source.stop_generation != generation or target.stop_generation != target_generation):
                raise ValueError(error)
            if count <= 16:
                active = [job.names[k] for k in coils if reference[k[0]] & k[2]]
                examples.append(f"Maske {index} · EIN: " + (", ".join(active) or "–"))
    finally:
        try:
            profile.stop_private(source.set_mode, "STOP")
        finally:
            profile.stop_private(target.stop)
    # Auch ein Plan ohne Eingänge hat eine Maske. Beide Kerne müssen genau
    # das letzte Bild behalten haben, ohne zusätzlichen Scan beim Rücksetzen.
    if (source.confirms_words(inputs=image, scans=count) is not True
            or target.stopped_at_zero(target_generation, inputs=words, scans=count) is not True
            or source.mode != "STOP" or source.addresses != addresses
            or type(generation) is not int or generation < 0
            or type(source.stop_generation) is not int or source.stop_generation != generation + 1):
        raise ValueError(f"STOP nach {language}-Vergleich nicht bestätigt. Kein Export.")
    lines = [f"{language} V{version} · {count} von {count} Eingangsbildern gleich · beide Prüfkerne in STOP",
             "Maskenbits ab Bit 0: " + ", ".join(job.names[key] for key in inputs)]
    lines.extend(f"{job.names[key]}: EIN in {n} von {count} Bildern" for key, n in zip(coils, on))
    return lines + examples


def preview_kop(source, mapping, *, rust_backend=None):
    """Nur ausdrücklich gewählter Offline-Weg; keine V3-Annahme im V2-Paket."""
    job = _verified(source, mapping, kop=True, rust_backend=rust_backend)
    return _graph_report(source, mapping, job, "KOP", _compare_kop(job), rust_backend)


def preview_fup(source, mapping, *, rust_backend=None):
    """FUP V4 nur offline und mit vollständigem Signalbildvergleich."""
    job = _verified(source, mapping, fup=True, rust_backend=rust_backend)
    return _graph_report(source, mapping, job, "FUP", _compare_fup(job), rust_backend)


def _graph_report(source, mapping, job, language, comparison, rust_backend):
    if rust_backend is not None:
        source_kernel = "Rust" if job.runtime.native_scan_bound else "Python"
        target_kernel = "Rust" if job.scan.native else "Python"
        comparison.append(f"Kernwahl im Vergleich: {language} {source_kernel} · Mischprofil {target_kernel}")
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


def mapping_request(body, fields="source mapping"):
    """Originaltexte lesen, ohne Übersetzung oder Ausführung auszulösen."""
    data = parse_project_json(body.decode("utf-8"))
    _fields(data, fields, "Mischprofil-Vorschau")
    if type(data["source"]) is not str or type(data["mapping"]) is not str:
        raise ValueError("Projekt und Kanaldatei als UTF-8-Text erforderlich.")
    return data, data["source"].encode("utf-8"), data["mapping"].encode("utf-8")


def _request(body, fields):
    data, source, mapping = mapping_request(body, fields)
    return data, _verified(source, mapping)


def preview_request(body):
    """Zwei unveränderte UTF-8-Dateitexte, keine Pfade, keine Dateizugriffe."""
    _, job = _request(body, "source mapping")
    scan, review = job.scan, job.review
    zeros = {a: bytes(layout.input_bytes) for a, layout in scan.plan.stations}
    with profile.private_preview(scan, zeros):
        result = scan.preview_image(zeros)
        words = [result.get(a) for a in scan.plan.addresses]
        # Separater Abgleich, damit die bestehende CLI-Prüfsumme unverändert bleibt.
        binding = b"sentinel-profile-zero-v1\n" + review.encode("ascii") + b"\n" + canonical_json(words)
        return {"target": job.raw.decode("utf-8"), "review": review,
                "at_zero": words, "zero_sha256": _digest(binding)}


def _graph_image(job, language, active):
    """Sollbild aus den Grafikspalten, unabhängig von ST-Text und Scan-Kernen."""
    inputs, coils, tables = _kop_tables(job) if language == "KOP" else _fup_tables(job)
    if set(inputs + coils) != job.mapped.keys() or len(coils) != len(tables):
        raise ValueError(f"Kanalbelegung weicht vom {language}-Scanplan ab.")
    index = sum(1 << bit for bit, key in enumerate(inputs) if job.names[key] in active)
    expected = dict.fromkeys(job.runtime.addresses, 0)
    for (address, _, mask), table in zip(coils, tables):
        if table & (1 << index):
            expected[address] |= mask
    return index, expected


def probe_package(project, channels, installed, review, active, *, rust_backend=None, language="V2"):
    """Einzelbild gegen das tatsächliche RAM-Ziel und bei Grafik die Wahrheitstabelle prüfen."""
    if language not in ("V2", "KOP", "FUP"):
        raise ValueError("Signalprobe nur für V2, KOP oder FUP.")
    job = _verified(project, channels, kop=language == "KOP", fup=language == "FUP")
    if type(installed) is not bytes or installed != job.raw or review != job.review:
        raise ValueError(f"{language}-Paket und RAM-Ziel stimmen nicht überein.")
    active = _active_inputs(job, active, shorthand=True)
    # Das übernommene Ziel selbst ausführen, nicht die Neuübersetzung.
    target = profile.ProfileScan(installed, rust_backend=rust_backend, expected_scan=job.scan)
    job = job._replace(scan=target)
    lines = [f"{language}-Signalprobe · künstliche Eingänge · kein Buszugriff"]
    if language == "V2":
        answer = _probe(job, active)
    else:
        index, expected = _graph_image(job, language, active)
        if rust_backend is not None:
            job.runtime.enable_rust_scan(rust_backend)
        answer = _probe(job, active, graph_outputs=expected)
        lines.append(f"Maske {index} · Wahrheitstabelle der Originalgrafik bestätigt")
    source_kernel = "Rust" if job.runtime.native_scan_bound else "Python"
    kernel = "Rust" if target.native else "Python"
    lines.append(f"Quelle {source_kernel} · RAM-Ziel {kernel} · beide Prüfkerne in STOP")
    rows = answer["stations"]
    values = {a: (int.from_bytes(bytes.fromhex(iw), "little"), qw) for a, iw, qw in rows}
    for key in sorted(job.mapped):
        dest = job.mapped[key]
        a, port, mask = dest
        word = values[a][0 if port == "I" else 1]
        lines.append(f"{job.names[key]} · {_name(key)} → {_name(dest)} = {int(bool(word & mask))}")
    for a, iw, qw in rows:
        result = "ohne Q" if qw is None else f"Soll-QW={qw}"
        lines.append(f"S{a} · Eingangsbytes={iw} · {result}")
    if not active and any(qw for _, _, qw in rows):
        lines.append("WARNUNG: Bei Eingängen 0 wären Ausgänge EIN.")
    lines.append("Quelle und RAM-Ziel für dieses Bild gleich · keine physische Rückmeldung.")
    lines.append("Signalprobe SHA-256: " + answer["sample_sha256"])
    return "\n".join(lines)


def probe_request(body):
    """Genau ein künstliches Signalbild auf zwei privaten, zustandslosen Kernen."""
    data, job = _request(body, "source mapping review active")
    # Vergleich mit CLI- oder Webvorschau, kein Ticket und keine Rechtevergabe.
    if data["review"] != job.review:
        raise ValueError("Übersetzung geändert. Erneut vorprüfen.")
    return _probe(job, _active_inputs(job, data["active"]))


def _active_inputs(job, active, *, shorthand=False):
    active = _list(active, 0, 256, "Eingeschaltete Symbole")
    allowed = {job.names[key] for key in job.mapped if key[1] == "I"}
    if shorthand:
        # Für lange Namen nur explizit gebundene Quell-Eingänge abkürzen.
        aliases = {"@" + _name(key): job.names[key] for key in job.mapped if key[1] == "I"}
        active = [aliases.get(name, name) if type(name) is str else name for name in active]
    if any(type(name) is not str or name not in allowed for name in active) or len(set(active)) != len(active):
        raise ValueError("Nur zugeordnete Eingangssymbole, jedes höchstens einmal.")
    return active


def _probe(job, active, *, graph_outputs=None):
    """Gemeinsamer Bildvergleich mit STOP-Freigabe für HTTP und RAM-Konsole."""
    source, target = job.runtime, job.scan
    inputs = dict.fromkeys(source.addresses, 0)
    words = dict.fromkeys(target.plan.addresses, 0)
    for key, (address, port, mask) in job.mapped.items():
        if port == "I" and job.names[key] in active:
            inputs[key[0]] |= key[2]
            words[address] |= mask
    replies = {a: words[a].to_bytes(layout.input_bytes, "little") for a, layout in target.plan.stations}
    with profile.private_preview(target, replies, source=source, inputs=inputs):
        source.set_mode("RUN", expected_stop_generation=0)
        reference = source.scan(inputs.copy(), now_ns=0)
        if (type(reference) is not dict or source.mode != "RUN"
                or source.confirms_words(inputs=inputs, outputs=reference, scans=1) is not True
                or type(source.stop_generation) is not int or source.stop_generation != 0):
            raise ScanError("Quellabbild nicht bestätigt.")
        mapped = dict.fromkeys(source.addresses, 0)
        expected = {a: 0 for a, layout in target.plan.stations if layout.output_bytes}
        for (station, port, source_mask), (address, _, mask) in job.mapped.items():
            if port == "Q" and reference[station] & source_mask:
                mapped[station] |= source_mask
                expected[address] |= mask
        if not _same_words(reference, mapped):
            raise ScanError("Nicht zugeordnete Quellausgänge.")
        result = target.preview_image(replies)
        if (not _same_words(result, expected)
                or source.confirms_words(inputs=inputs, outputs=mapped, scans=1) is not True
                or source.mode != "RUN" or type(source.stop_generation) is not int or source.stop_generation != 0):
            raise ScanError("Signalprobe nicht bestätigt.")
        if graph_outputs is not None and (
                not _same_words(mapped, graph_outputs)
                or source.confirms_run_at(0) is not True
                or target.confirms_round(words, expected, scans=1, now_ns=0) is not True):
            raise ScanError("Grafik-Signalprobe nicht bestätigt.")
        rows = [[a, replies[a].hex(), result.get(a)] for a in target.plan.addresses]
        binding = b"sentinel-profile-probe-v1\n" + canonical_json([job.review, active, rows])
        return {"stations": rows, "sample_sha256": _digest(binding)}


def _export(directory, raw):
    _export_new(directory, _FILENAME, raw)


def _failure(detail):
    message = "".join(c if c.isprintable() else "?" for c in detail[:400])
    try:
        write_line(sys.stderr, "Mischprofil-Export nicht bestätigt: " + message)
    except (OSError, ValueError, KeyboardInterrupt):
        pass
    return 1


def main(argv=None):
    output = sys.stdout
    try:
        # argparse kann schon beim Aufbau isatty() am geschlossenen Stream aufrufen.
        check_output(output)
    except OSError:
        return _failure("Lokaler Datei- oder Ausgabefehler.")

    def _output(text):
        if sys.stdout is not output:
            raise OSError("Standardausgabe gewechselt.")
        write_line(output, text)

    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("projekt", type=Path)
    parser.add_argument("kanaele", type=Path)
    graph = parser.add_mutually_exclusive_group()
    graph.add_argument("--kop", action="store_true",
                       help="KOP V3 statt V2-ST; bis 12 benutzte Eingänge vollständig vergleichen")
    graph.add_argument("--fup", action="store_true",
                       help="FUP V4 statt V2-ST; bis 12 benutzte Eingänge vollständig vergleichen")
    parser.add_argument("--rust-scan", action="store_true",
                        help="Nur mit --kop oder --fup: Rust laden, Kern je nach Plangröße auswählen")
    export = parser.add_mutually_exclusive_group()
    export.add_argument("--export", nargs=2, action="append", metavar=("ORDNER", "PRÜFSUMME"),
                        help="Nur das übersetzte ST-Zielprofil anlegen")
    export.add_argument("--paket-export", nargs=2, action="append", metavar=("ORDNER", "PRÜFSUMME"),
                        help="KOP/FUP, Kanaldatei und Ziel als 0001.sentinel-rev in leeren privaten Ordner")
    args = parser.parse_args(argv)
    if args.paket_export and not (args.kop or args.fup):
        parser.error("--paket-export erfordert --kop oder --fup.")
    destination = args.export or args.paket_export
    if destination and len(destination) != 1:
        parser.error("Genau ein Exportziel zulässig.")
    if args.rust_scan and not (args.kop or args.fup):
        parser.error("--rust-scan erfordert --kop oder --fup.")
    try:
        backend = None
        if args.rust_scan:
            from sentinel.native.rust_scan import RustScan
            backend = RustScan()
        source = read_regular_file(args.projekt, MAX_FILE_BYTES)
        mapping = read_regular_file(args.kanaele, profile.MAX_BYTES)
        if args.kop:
            raw, report, review = preview_kop(source, mapping, rust_backend=backend)
        elif args.fup:
            raw, report, review = preview_fup(source, mapping, rust_backend=backend)
        else:
            raw, report, review = preview(source, mapping)
        if not destination:
            _output(f"{report}\nPrüfsumme für Export: {review}")
            return 0
        directory, confirmation = destination[0]
        if not directory.strip():
            raise ValueError("Export erfordert einen ausdrücklich angegebenen Zielordner.")
        if confirmation != review:
            raise ValueError("Prüfsumme passt nicht. Projekt, Kanaldatei und Ziel erneut prüfen.")
        if args.paket_export:
            language = "KOP" if args.kop else "FUP"
            name, data, digest = graph_revision(language, source, mapping, raw)
            path = (Path(directory) / name).absolute()
            # Auch der längere Vergleichsbefehl muss in eine Konsolenzeile passen.
            command = f"{language.lower()}-revision-vergleichen {'0' * 32} {path}\n"
            if (directory != directory.strip() or not str(path).isprintable()
                    or len(command.encode("utf-8")) > 4096):
                raise ValueError("Kurzen, druckbaren Zielpfad für die STOP-Konsole angeben.")
            _output(f"{report}\nPrüfsumme für Export: {review}\n"
                    f"{language}-Mischpaket SHA-256: {digest}\nRevisionsdatei SHA-256: {_digest(data)}")

            def recheck():
                if (read_regular_file(args.projekt, MAX_FILE_BYTES) != source
                        or read_regular_file(args.kanaele, profile.MAX_BYTES) != mapping):
                    raise ValueError("Projekt oder Kanaldatei während der Prüfung geändert. Erneut prüfen.")

            _export_new(Path(directory), name, data, require_empty=True, before_link=recheck)
        else:
            name = _FILENAME
            _output(report)
            _export(Path(directory), raw)
        try:
            _output(f"{name} neu angelegt. Keine Übernahme in die Konsole.")
        except (OSError, ValueError, KeyboardInterrupt) as exc:
            raise ValueError("Datei angelegt, Erfolgsausgabe fehlgeschlagen. Ziel prüfen.") from exc
        return 0
    except (ValueError, ScanError, OSError, KeyboardInterrupt) as exc:
        if isinstance(exc, KeyboardInterrupt):
            detail = "Abbruch."
            if destination:
                detail += " Zieldatei kann bereits vorliegen. Vor erneutem Versuch prüfen."
        elif isinstance(exc, OSError):
            detail = "Lokaler Datei- oder Ausgabefehler."
        else:
            detail = str(exc)
        return _failure(detail)


if __name__ == "__main__":
    sys.exit(main())
