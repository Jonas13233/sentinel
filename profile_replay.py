"""Historische Mischprofil-Rechenrunden lokal mit ST oder vollständigem Grafikpaket nachrechnen."""

import argparse
from hashlib import sha256
import re
import sys
from typing import NamedTuple

from console_output import write_line
from dp_profile import MAX_BYTES, ProfileScan
from project_store import parse_project_json
from project_versions import read_regular_file
from runner_service import canonical_json
from runtime import ScanError


_RECEIPT = re.compile(r"SENTINEL-MISCHLAUF (?P<version>[12]) (?P<run>[0-9a-f]{16}) (?P<stand>-|[0-9a-f]{32}) "
                      r"(?P<rounds>[1-9][0-9]{0,2}) (?P<file>[0-9a-f]{64}) (?P<target>[0-9a-f]{64})"
                      r"(?: (?P<checksum>[0-9a-f]{64}))?")
_HEAD = re.compile(r"#([1-9][0-9]{0,2}) \+(0|[1-9][0-9]{0,3})\.([0-9]{6}) ms")
_ROW = re.compile(r"S(0|[1-9][0-9]{0,2}) IW=(0|[1-9][0-9]{0,9}) "
                  r"(?:berechnet=(0|[1-9][0-9]{0,4})|keine Ausgänge)")


class Result(NamedTuple):
    run: str
    same_bytes: bool
    rounds: int
    words: int
    differences: int
    first: str

    def report(self):
        source = "gleich" if self.same_bytes else "abweichend"
        lines = [
            f"Offline-Nachrechnung · Lauf {self.run} · Plan und ST gleich · Datei-Hash {source}",
            f"{self.rounds} Rechenrunden · {self.words} Ausgangswörter · {self.differences} abweichend",
        ]
        if self.first:
            lines.append("Erste Abweichung: " + self.first)
        lines.append("Nur Rechenwerte · keine Echtheitsprüfung, keine physische Rückmeldung.")
        return "\n".join(lines)


class _CheckedResult(Result):
    __slots__ = ()

    def report(self):
        return "Rundenprüfsumme V2 stimmt · kein Abschlussnachweis, keine Herkunftsbestätigung.\n" + super().report()


def _sample(line, stations, number, previous):
    head, *rows = line.split(" · ")
    stamp = _HEAD.fullmatch(head)
    if not stamp or int(stamp[1]) != number or len(rows) != len(stations):
        raise ValueError(f"Runde {number}: Nummer, Zeitformat oder Stationszahl falsch.")
    ns = int(stamp[2]) * 1_000_000 + int(stamp[3])
    if (number == 1 and ns != 0) or not 0 <= ns - previous < 300_000_000:
        raise ValueError(f"Runde {number}: unzulässige Startzeit oder Abstand.")
    replies, recorded = {}, {}
    for (address, layout), row in zip(stations, rows):
        fields = _ROW.fullmatch(row)
        if not fields or int(fields[1]) != address:
            raise ValueError(f"Runde {number}: S{address} mit vollständigen Wörtern erwartet.")
        value = int(fields[2])
        if value >= 1 << (8 * layout.input_bytes):
            raise ValueError(f"Runde {number}: Eingangswort S{address} zu breit.")
        replies[address] = value.to_bytes(layout.input_bytes, "little")
        if layout.output_bytes:
            if fields[3] is None or int(fields[3]) > 65535:
                raise ValueError(f"Runde {number}: 16-Bit-Rechenwert für S{address} erforderlich.")
            recorded[address] = int(fields[3])
        elif fields[3] is not None:
            raise ValueError(f"Runde {number}: S{address} hat keine Ausgänge.")
    return ns, replies, recorded


def _history(history, *, package=False, require_checksum=False):
    if type(history) is not bytes or not 0 < len(history) <= MAX_BYTES:
        raise ValueError("Verlauf mit 1 Byte bis 64 KiB erforderlich.")
    lines = history.decode("utf-8").replace("\r\n", "\n").removesuffix("\n").split("\n")
    last = lines.pop()
    receipt = _RECEIPT.fullmatch(last)
    binding = lines.pop(0) if package and lines else None
    if not receipt or not 1 <= len(lines) <= 256 or len(lines) != int(receipt["rounds"]):
        raise ValueError("1 bis 256 Runden und passende Vergleichszeile erforderlich.")
    if receipt["version"] == "2":
        prefix = last.rpartition(" ")[0]
        digest = sha256("\n".join([prefix, *lines]).encode("utf-8")).hexdigest()
        if digest != receipt["checksum"]:
            raise ValueError("Rundenprüfsumme fehlt oder stimmt nicht. Gesamten Verlauf erneut kopieren.")
    elif receipt["checksum"] or require_checksum:
        raise ValueError("Laufzeile V2 mit Rundenprüfsumme erforderlich.")
    return lines, receipt, binding


def _samples(lines, plan):
    if len(plan.stations) > 3:
        raise ValueError("Prüfläufe sind auf drei Stationen begrenzt.")
    samples = []
    ns = 0
    for number, line in enumerate(lines, 1):
        ns, replies, recorded = _sample(line, plan.stations, number, ns)
        samples.append((ns, replies, recorded))
    return samples


def _compare(raw, receipt, samples, calculate):
    words = differences = 0
    first = ""
    for number, (ns, replies, recorded) in enumerate(samples, 1):
        computed = calculate(replies, now_ns=ns)
        if computed.keys() != recorded.keys():
            raise ScanError("Ausgangsbild passt nicht zum Plan.")
        for address, value in recorded.items():
            words += 1
            expected = computed[address]
            if value != expected:
                differences += 1
                if not first:
                    bits = ", ".join(f"Q{i}" for i in range(16) if (value ^ expected) & (1 << i))
                    first = (f"Runde {number} · S{address} · Bericht {value} · "
                             f"nachgerechnet {expected} · {bits}")
    same = sha256(raw).hexdigest() == receipt["file"]
    result = _CheckedResult if receipt["checksum"] else Result
    return result(receipt["run"], same, len(samples), words, differences, first)


def replay(raw, history, *, require_checksum=False):
    """Erst vollständig prüfen, danach immer alle Rechenwörter vergleichen."""
    lines, receipt, _ = _history(history, require_checksum=require_checksum)
    scan = ProfileScan(raw)
    try:
        target = canonical_json(parse_project_json(raw.decode("utf-8")))
        if sha256(target).hexdigest() != receipt["target"]:
            raise ValueError("Plan oder ST passen nicht zur Vergleichszeile.")
        return _compare(raw, receipt, _samples(lines, scan.plan), scan.evaluate)
    finally:
        scan.stop()


def _bit(words, key):
    address, _, mask = key
    return bool(words[address] & mask)


def _graph_scans(job, language, receipt, samples):
    from profile_map import _fup_tables, _kop_tables, _same_words
    from runner_preview import _name

    source, target = job.runtime, job.scan
    inputs, coils, tables = (_kop_tables if language == "KOP" else _fup_tables)(job)
    if set(inputs + coils) != job.mapped.keys():
        raise ValueError("Kanalbelegung weicht vom Grafikplan ab.")
    generation = source.stop_generation
    scans = []

    def calculate(replies, *, now_ns):
        # Auch unbelegte Eingangsbits bleiben im vollständigen Zielbild.
        words = {a: int.from_bytes(data, "little") for a, data in replies.items()}
        image = dict.fromkeys(source.addresses, 0)
        index = 0
        for bit, key in enumerate(inputs):
            if _bit(words, job.mapped[key]):
                image[key[0]] |= key[2]
                index |= 1 << bit

        # Die unabhängigen Spalten schützen auch vor gemeinsamen Fehlern
        # beider Kerne. Kein einziges protokolliertes Q geht in die Rechnung ein.
        allowed = dict.fromkeys(source.addresses, 0)
        expected = {a: 0 for a, layout in target.plan.stations if layout.output_bytes}
        for key, column in zip(coils, tables):
            if column & (1 << index):
                allowed[key[0]] |= key[2]
                address, _, mask = job.mapped[key]
                expected[address] |= mask

        reference = source.scan(image, now_ns=now_ns)
        actual, result = target.evaluate(replies, now_ns=now_ns, with_inputs=True)
        if (source.stop_generation != generation or source.mode != "RUN" or target.mode != "RUN"
                or not _same_words(reference, allowed)
                or source.station_words() != tuple((a, image[a], allowed[a]) for a in source.addresses)
                or not _same_words(actual, words) or not _same_words(result, expected)):
            raise ScanError(f"Runde {len(scans) + 1}: Grafik, ST oder Eingangsübernahme nicht bestätigt.")
        scans.append((image, allowed))
        return result

    source.set_mode("RUN", expected_stop_generation=generation)
    summary = _compare(job.raw, receipt, samples, calculate)
    lines = [
        f"{language}-Paket · RAM-ID der Kopie: {receipt['stand']}",
        f"Nachrechnung: {language} {'Rust' if source.native_scan_bound else 'Python'} · "
        f"ST {'Rust' if target.native else 'Python'}",
        "Je eine Ziffer pro Runde ab #1 · 0 = AUS, 1 = EIN",
        "Start [ms]: " + " · ".join(f"{ns // 1000000}.{ns % 1000000:06}" for ns, _, _ in samples),
    ]
    for key in inputs + coils:
        mapped = job.mapped[key]
        output = key[1] == "Q"
        values = "".join("1" if _bit(scan[output], key) else "0" for scan in scans)
        line = f"{job.names[key]} · {_name(key)} {'→' if output else '←'} {_name(mapped)}"
        if output:
            logged = "".join("1" if _bit(recorded, mapped) else "0" for _, _, recorded in samples)
            line += f" · Grafik/ST {values} · Bericht {logged}"
        else:
            line += f" · Eingang {values}"
        lines.append(line)
    note = " Prüfsumme ist kein Echtheitsbeleg." if receipt["checksum"] else " Die Zeilen binden keine Messwerte."
    lines.append("Kopierte Daten · kein Live-Stand, keine Freigabe." + note)
    return summary, "\n".join(lines)


def replay_graph(language, files, history, *, rust_backend=None, require_checksum=False):
    """Nur konsistente Paket- und Laufkopien zulassen; keine Herkunftsaussage."""
    from profile_map import _verified

    if language not in ("KOP", "FUP"):
        raise ValueError("KOP oder FUP für das Grafikpaket erforderlich.")
    project, channels, raw = files
    lines, receipt, binding = _history(history, package=True, require_checksum=require_checksum)
    hashes = [sha256(data).hexdigest() for data in files]
    prefix = f"SENTINEL-GRAFIKPAKET 1 {language} {receipt['stand']} " + " ".join(hashes)
    if (receipt["stand"] == "-" or binding != prefix + " " + sha256(prefix.encode("ascii")).hexdigest()
            or receipt["file"] != hashes[2] or receipt["target"] != hashes[2]):
        raise ValueError("Grafikpaket, RAM-ID oder Zielhashes passen nicht zu den Kopien.")
    job = _verified(project, channels, kop=language == "KOP", fup=language == "FUP", rust_backend=rust_backend)
    try:
        if job.raw != raw:
            raise ValueError("Zielprofil ist kein bytegleicher Export des Grafikpakets.")
        result = _graph_scans(job, language, receipt, _samples(lines, job.scan.plan))
    finally:
        try:
            job.runtime.set_mode("STOP")
        finally:
            job.scan.stop()
    if (job.runtime.mode != "STOP" or job.scan.mode != "STOP"
            or any(q for _, _, q in job.runtime.station_words())):
        raise ScanError("STOP nach Grafik-Nachrechnung nicht bestätigt.")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    for language in ("KOP", "FUP"):
        mode.add_argument(f"--{language.lower()}-paket", dest="language", action="store_const", const=language,
                          help=f"{language}-Ordner mit Projekt, Kanaldatei und exportiertem Mischprofil")
    parser.add_argument("--rust-scan", action="store_true", help="Kernwahl für Grafikpaket zusätzlich mit Rust")
    parser.add_argument("--runden-pruefsumme", action="store_true",
                        help="Nur Laufzeilen V2 mit passender Rundenprüfsumme akzeptieren")
    parser.add_argument("profil", help="Mischprofil als JSON oder gewählter Paketordner")
    parser.add_argument("verlauf", help="#1 bis SENTINEL-MISCHLAUF; bei Grafikpaketen davor SENTINEL-GRAFIKPAKET")
    args = parser.parse_args(argv)
    if args.rust_scan and not args.language:
        parser.error("--rust-scan erfordert --kop-paket oder --fup-paket.")
    try:
        history = read_regular_file(args.verlauf, MAX_BYTES)
        if args.language:
            from profile_console import _graph_directory, _read_package
            files = _read_package(_graph_directory(args.profil), args.language)
            backend = None
            if args.rust_scan:
                from rust_scan import RustScan
                backend = RustScan()
            result, signals = replay_graph(args.language, files, history, rust_backend=backend,
                                           require_checksum=args.runden_pruefsumme)
            report = result.report() + "\n" + signals
        else:
            result = replay(read_regular_file(args.profil, MAX_BYTES), history,
                            require_checksum=args.runden_pruefsumme)
            report = result.report()
    except OSError:
        print("Nachrechnung abgelehnt: Datei nicht lesbar.", file=sys.stderr)
        return 1
    except (ValueError, ScanError) as exc:
        print(f"Nachrechnung abgelehnt: {exc}", file=sys.stderr)
        return 1
    try:
        write_line(sys.stdout, report)
    except (OSError, ValueError):
        print("Nachrechnung nicht vollständig ausgegeben. Bericht verwerfen.", file=sys.stderr)
        return 1
    return 3 if result.differences else 0


if __name__ == "__main__":
    sys.exit(main())
