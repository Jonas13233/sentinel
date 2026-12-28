"""Symbolisches V2-ST als Mischprofil vorprüfen und separat exportieren. Kein Buszugriff."""

import argparse
from hashlib import sha256
import os
from pathlib import Path
import stat
import sys
from typing import NamedTuple

import dp_profile as profile
from project_store import MAX_FILE_BYTES, decode_project, parse_project_json, project_of
from project_versions import _directory, read_regular_file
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


def _verified(source, mapping):
    """Gemeinsame Bytebindung, Übersetzung und Gegenprüfung für CLI und Simulator."""
    if type(source) is not bytes or not 1 <= len(source) <= MAX_FILE_BYTES:
        raise ValueError("ST-Projekt benötigt 1 Byte bis 64 KiB.")
    doc = _mapping(mapping)
    if doc["project_sha256"] != _digest(source):
        raise ValueError("Kanaldatei gehört nicht zur vorliegenden Projektdatei. Zuordnung erneut prüfen.")
    plan = profile._plan(doc["master"], doc["stations"])
    try:
        runtime = decode_project(source)
        project = project_of(runtime)
        if set(project) != {"addresses", "program", "symbols"}:
            raise ValueError("Symbolisches ST-Projekt Version 2 erforderlich.")
        project["program"].encode("utf-8")
    except (UnicodeError, RecursionError) as exc:
        raise ValueError("Ungültiges UTF-8-ST-Projekt.") from exc
    instructions = runtime.stateless_assignments()
    symbols = _list(project["symbols"], 1, 256, "ST-Symbole")
    mapped, names = _bindings(doc["links"], symbols, _resolve(plan))
    program, expected = _translate(instructions, mapped, names)
    raw = canonical_json(dict(format="sentinel-dp-shadow", version=1, master=plan.master,
                              stations=doc["stations"], program=program))
    scan = profile.ProfileScan(raw)
    if scan.plan != plan or scan.assignments() != expected:
        raise ValueError("Kompilierter Zielplan oder Zieltext weicht von der Zuordnung ab.")

    # Bindet auch reine Layoutänderungen an eine neue Sichtprüfung.
    hashes = [_digest(blob) for blob in (source, mapping, raw)]
    review = _digest(("sentinel-profile-export-v1\n" + "\n".join(hashes)).encode("ascii"))
    return _Translation(raw, scan, review, runtime, mapped, names)


def export_bytes(source, mapping):
    """Referenz für den Archivvergleich im STOP, ohne Scan oder Dateizugriff."""
    return _verified(source, mapping).raw


def preview(source, mapping):
    raw, scan, review, _, mapped, names = _verified(source, mapping)
    lines = ["Offline-Vorschau · keine Übernahme, kein Start, keine Gerätefreigabe",
             f"Projekt SHA-256: {_digest(source)}", f"Kanaldatei SHA-256: {_digest(mapping)}"]
    lines.extend(f"{names[key]}: {_name(key)} → {_name(mapped[key])}" for key in sorted(mapped))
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
    """Unbenannte Datei erst nach der Prüfung und ohne Ersetzen sichtbar machen."""
    if not hasattr(os, "O_TMPFILE") or os.link not in os.supports_follow_symlinks:
        raise ValueError("Export erfordert Linux mit O_TMPFILE und Hardlinks über procfs.")
    uncertain = False
    try:
        with _directory(directory) as dest:
            owner = os.fstat(dest)
            if owner.st_uid != os.geteuid() or stat.S_IMODE(owner.st_mode) != 0o700:
                raise ValueError("Eigener privater Zielordner mit Modus 0700 erforderlich.")
            try:
                fd = os.open(".", os.O_TMPFILE | os.O_RDWR, 0o600, dir_fd=dest)
            except OSError as exc:
                raise ValueError("Unbenannte Datei im Zielordner nicht möglich (O_TMPFILE).") from exc
            with os.fdopen(fd, "w+b") as output:
                os.fchmod(fd, 0o600)
                output.write(raw)
                output.flush()
                os.fsync(fd)
                output.seek(0)
                info = os.fstat(fd)
                if stat.S_IMODE(info.st_mode) != 0o600 or output.read(len(raw) + 1) != raw:
                    raise ValueError("Dateiinhalt oder Zugriffsrechte nicht bestätigt.")
                uncertain = True
                try:
                    os.link(f"/proc/self/fd/{fd}", _FILENAME, dst_dir_fd=dest, follow_symlinks=True)
                except FileExistsError:
                    uncertain = False
                    raise ValueError(f"{_FILENAME} existiert bereits; nichts wurde ersetzt.") from None
                os.fsync(dest)
                if (not os.path.samestat(info, os.stat(_FILENAME, dir_fd=dest, follow_symlinks=False))
                        or not os.path.samestat(owner, os.stat(directory, follow_symlinks=False))):
                    raise ValueError("Exportziel geändert.")
    except (OSError, ValueError, KeyboardInterrupt) as exc:
        if uncertain:
            raise ValueError("Zieldatei kann bereits vorliegen. Dauerhaftigkeit nicht bestätigt. "
                             "Vor erneutem Versuch prüfen.") from exc
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("projekt", type=Path)
    parser.add_argument("kanaele", type=Path)
    parser.add_argument("--export", nargs=2, action="append", metavar=("ORDNER", "PRÜFSUMME"))
    args = parser.parse_args(argv)
    if args.export and len(args.export) != 1:
        parser.error("Genau ein Exportziel zulässig.")
    try:
        raw, report, review = preview(read_regular_file(args.projekt, MAX_FILE_BYTES),
                                      read_regular_file(args.kanaele, profile.MAX_BYTES))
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
