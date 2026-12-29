"""Historische Mischprofil-Rechenrunden lokal mit ST oder vollständigem Grafikpaket nachrechnen."""

import argparse
from hashlib import sha256
from pathlib import Path
import re
import sys
from typing import NamedTuple, Optional

from sentinel.services.console_output import check_output, write_line
from dp_profile import MAX_BYTES, Plan, ProfileScan, stop_private
from sentinel.projects.project_store import parse_project_json
from sentinel.projects.revision_run import valid_revision
from project_versions import PackageRevision, read_regular_file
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


class _Channels(NamedTuple):
    output: str
    contact: str
    q: tuple
    i: tuple
    used: bool


def _channels(scan, pair):
    if pair is None:
        return None
    if type(pair) is not tuple or len(pair) != 2:
        raise ValueError("Genau einen Ausgang und einen Rückmeldeeingang angeben.")
    stations = dict(scan.plan.stations)

    def channel(name, port):
        pattern = r"S(0|[1-9][0-9]{0,2})\.([IQ])(0|[1-9][0-9]?)"
        match = re.fullmatch(pattern, name) if type(name) is str else None
        if not match or match[2] != port:
            raise ValueError("Zielkanäle in der Reihenfolge S5.Q15 S7.I31 angeben.")
        address, bit = int(match[1]), int(match[3])
        layout = stations.get(address)
        if not layout or bit >= 8 * (layout.input_bytes if port == "I" else layout.output_bytes):
            raise ValueError(f"{name} nicht im Stationsprofil vorhanden.")
        return address, 1 << bit

    q = channel(pair[0], "Q")
    i = channel(pair[1], "I")
    assignments = scan.assignments()
    if not any((address, mask) == q for address, mask, _ in assignments):
        raise ValueError(f"{pair[0]} wird vom Zielprogramm nicht beschrieben.")
    used = any(i in steps for _, _, steps in assignments)
    return _Channels(*pair, q, i, used)


class FeedbackResult(NamedTuple):
    summary: Result
    channels: _Channels
    calculated: str
    logged: str
    inputs: str
    first_ns: Optional[int]

    def report(self):
        channel = self.channels
        high = self.inputs.count("1")
        lines = [
            self.summary.report(),
            "Historischer Rückmeldevergleich · Zielkanäle · je eine Ziffer ab Runde 1",
            f"{channel.output} Nullvorgabe im Prüfbetrieb: " + "0" * len(self.inputs),
            f"{channel.output} ST nachgerechnet: {self.calculated} · Bericht: {self.logged}",
            f"{channel.contact} Eingang laut Kopie (1 = aktiv): {self.inputs}",
            f"Abweichung von Null: {high} von {len(self.inputs)} Runden",
        ]
        if high:
            ns = self.first_ns
            lines.append(f"Erster aktiver Eingang: Runde {self.inputs.index('1') + 1} · "
                         f"Rundenstart +{ns // 1000000}.{ns % 1000000:06} ms")
        if channel.used:
            lines.append(f"Hinweis: Das Zielprogramm liest auch {channel.contact}.")
        lines.append("Kein Live-Wert, kein Sende-, Verdrahtungs- oder AUS-Nachweis.")
        return "\n".join(lines)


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


def _history(history, *, package=False, require_checksum=False, revision=None):
    if type(history) is not bytes or not 0 < len(history) <= MAX_BYTES:
        raise ValueError("Verlauf mit 1 Byte bis 64 KiB erforderlich.")
    lines = history.decode("utf-8").replace("\r\n", "\n").removesuffix("\n").split("\n")
    last = lines.pop()
    receipt = _RECEIPT.fullmatch(last)
    binding = lines.pop(0) if package and lines else None
    if revision is not None:
        if (not receipt or receipt["version"] != "2" or receipt["stand"] == "-"
                or receipt["file"] != revision.target or receipt["target"] != revision.target
                or not lines or lines.pop() != revision.line(last)):
            raise ValueError("Revision, Projekt, Kanaldatei oder Laufzeile passen nicht zusammen.")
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


def revision_receipts(binding, report, receipt, plan, run, installation, rounds):
    """Erst nach Adapterschluss: die zu veröffentlichende Kopie auch als Leser prüfen."""
    _, separator, rows = report.partition("\n#")
    if not separator:
        raise ValueError("Keine abgeschlossenen Rechenrunden.")
    pair = binding.line(receipt) + "\n" + receipt
    history = ("#" + rows + "\n" + pair + "\n").encode("utf-8")
    lines, parsed, _ = _history(history, require_checksum=True, revision=binding)
    if parsed["run"] != run or parsed["stand"] != installation or len(lines) != rounds:
        raise ValueError("Laufzeile passt nicht zur Revision.")
    _samples(lines, plan)
    return pair


def _compare(raw, receipt, samples, calculate, channels):
    if channels:
        output, q_mask = channels.q
        contact, i_mask = channels.i
        calculated, logged, inputs = [], [], []
        first_ns = None
    words = differences = 0
    first = ""
    for number, (ns, replies, recorded) in enumerate(samples, 1):
        if channels:
            # Nur die kopierten Eingangsbytes, niemals die Rechenwerte als Rückmeldung.
            active = bool(int.from_bytes(replies[contact], "little") & i_mask)
            inputs.append("1" if active else "0")
            if active and first_ns is None:
                first_ns = ns
        computed = calculate(replies, now_ns=ns)
        if computed.keys() != recorded.keys():
            raise ScanError("Ausgangsbild passt nicht zum Plan.")
        if channels:
            calculated.append("1" if computed[output] & q_mask else "0")
            logged.append("1" if recorded[output] & q_mask else "0")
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
    summary = result(receipt["run"], same, len(samples), words, differences, first)
    if channels:
        return FeedbackResult(summary, channels, "".join(calculated), "".join(logged), "".join(inputs), first_ns)
    return summary


class CheckedInputs(NamedTuple):
    """Erst nach ST-Vergleich und STOP verfügbar. Keine historischen Q-Wörter."""

    summary: Result
    plan: Plan
    starts: tuple
    images: tuple  # je Runde geordnete (Adresse, unveränderliche Bytes)-Paare


def checked_inputs(raw, history):
    """Nur die bytegleiche ST-Datei und einen vollständigen, widerspruchsfreien V2-Verlauf zulassen."""
    return _replay(raw, history, require_checksum=True, feedback=None, capture=True)


def _read_revision(path, language, expected):
    from sentinel.projects.revision_run import RevisionBinding

    return RevisionBinding.read(PackageRevision.read(path), language, expected)


def checked_revision_inputs(path, language, expected, history):
    """Eingänge erst nach Prüfung beider Belege, aller Ziel-ST-Wörter und STOP."""
    binding, raw = _read_revision(path, language, expected)
    checked = _replay(raw, history, require_checksum=True, feedback=None, capture=True, revision=binding)
    return binding, checked


def _checked_scan(scan, context):
    from profile_map import _same_words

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
                or not _same_words(actual, expected)):
            raise ScanError("Eingangsübernahme bei der ST-Nachrechnung nicht bestätigt.")
        if type(result) is not dict or any(type(a) is not int or type(q) is not int for a, q in result.items()):
            raise ScanError("Ungültige Ausgangswörter bei der ST-Nachrechnung.")
        number += 1
        if scan.confirms_round(expected, result, scans=number, now_ns=now_ns) is not True:
            raise ScanError(f"{context}: Prozessabbild nicht bestätigt.")
        return result

    return calculate


def replay(raw, history, *, require_checksum=False, feedback=None):
    """Alle Rechenwörter vergleichen; optional FeedbackResult für ein (Q, I)-Paar."""
    return _replay(raw, history, require_checksum=require_checksum, feedback=feedback, capture=False)


def _replay(raw, history, *, require_checksum, feedback, capture, revision=None):
    lines, receipt, _ = _history(history, require_checksum=require_checksum or feedback is not None,
                                 revision=revision)
    scan = ProfileScan(raw)
    try:
        if scan.ready_at_zero() is not True:
            raise ScanError("Kein frischer Prüfkern für die ST-Nachrechnung.")
        target = canonical_json(parse_project_json(raw.decode("utf-8")))
        if sha256(target).hexdigest() != receipt["target"] or canonical_json(scan.document()) != target:
            raise ValueError("Plan oder ST passen nicht zur Vergleichszeile.")
        # Nur die lose ST-Nachrechnung darf eine anders formatierte Kopie verwenden.
        if (capture or revision) and sha256(raw).hexdigest() != receipt["file"]:
            raise ValueError("Für die Bildfolge ist die Originaldatei des ST-Mischprofils erforderlich.")
        samples = _samples(lines, scan.plan)
        context = "Revisionslauf" if revision else "ST-Nachrechnung"
        result = _compare(raw, receipt, samples, _checked_scan(scan, context), _channels(scan, feedback))
    finally:
        stop_private(scan.stop)
    if scan.mode != "STOP":
        raise ScanError("STOP nach ST-Nachrechnung nicht bestätigt.")
    inputs = {a: int.from_bytes(data, "little") for a, data in samples[-1][1].items()}
    if scan.stopped_at_zero(0, inputs=inputs, scans=len(samples)) is not True:
        raise ScanError(f"{context}: STOP nicht bestätigt.")
    if not capture:
        return result
    if result.differences:
        raise ValueError("ST-Nachrechnung abweichend: " + result.first)
    return CheckedInputs(result, scan.plan, tuple(ns for ns, _, _ in samples),
                         tuple(tuple(replies.items()) for _, replies, _ in samples))


def _bit(words, key):
    address, _, mask = key
    return bool(words[address] & mask)


def _graph_scans(job, language, receipt, samples, channels):
    from profile_map import _fup_tables, _kop_tables, _same_words
    from runner_preview import _name

    source, target = job.runtime, job.scan
    inputs, coils, tables = (_kop_tables if language == "KOP" else _fup_tables)(job)
    if set(inputs + coils) != job.mapped.keys() or len(coils) != len(tables):
        raise ValueError("Kanalbelegung weicht vom Grafikplan ab.")
    if any(core.mode != "STOP" or type(core.stop_generation) is not int or core.stop_generation != 0
           for core in (source, target)):
        raise ScanError("Keine frischen Prüfkerne für die Grafik-Nachrechnung.")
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

        number = len(scans) + 1
        reference = source.scan(image.copy(), now_ns=now_ns)
        sample = target.evaluate(replies.copy(), now_ns=now_ns, with_inputs=True)
        if (type(sample) is not tuple or len(sample) != 2 or not _same_words(reference, allowed)
                or not _same_words(sample[0], words) or not _same_words(sample[1], expected)
                or source.confirms_words(inputs=image, outputs=allowed, scans=number) is not True
                or source.confirms_run_at(now_ns) is not True
                or target.confirms_round(words, expected, scans=number, now_ns=now_ns) is not True):
            raise ScanError(f"Runde {number}: Grafik, ST oder Eingangsübernahme nicht bestätigt.")
        scans.append((image, allowed))
        return expected

    source.set_mode("RUN", expected_stop_generation=0)
    summary = _compare(job.raw, receipt, samples, calculate, channels)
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
    return summary, "\n".join(lines), scans[-1][0]


def replay_graph(language, files, history, *, rust_backend=None, require_checksum=False, feedback=None):
    """Nur konsistente Paket- und Laufkopien zulassen; keine Herkunftsaussage."""
    if language not in ("KOP", "FUP"):
        raise ValueError("KOP oder FUP für das Grafikpaket erforderlich.")
    lines, receipt, binding = _history(history, package=True, require_checksum=require_checksum or feedback is not None)
    hashes = [sha256(data).hexdigest() for data in files]
    prefix = f"SENTINEL-GRAFIKPAKET 1 {language} {receipt['stand']} " + " ".join(hashes)
    if (receipt["stand"] == "-" or binding != prefix + " " + sha256(prefix.encode("ascii")).hexdigest()
            or receipt["file"] != hashes[2] or receipt["target"] != hashes[2]):
        raise ValueError("Grafikpaket, RAM-ID oder Zielhashes passen nicht zu den Kopien.")
    return _graph_files(language, files, lines, receipt, rust_backend, feedback)


def replay_graph_revision(revision, language, expected, history, *, rust_backend=None, feedback=None):
    """Grafik und ST aus einer einzigen Originalrevision, niemals aus einem Paketordner."""
    from sentinel.projects.revision_run import RevisionBinding

    if language not in ("KOP", "FUP") or not valid_revision(language, expected):
        raise ValueError("KOP oder FUP und Soll-SHA-256 der Originalrevision erforderlich.")
    binding, files = RevisionBinding.read_files(revision, language, expected)
    lines, receipt, _ = _history(history, require_checksum=True, revision=binding)
    result, signals = _graph_files(language, files, lines, receipt, rust_backend, feedback)
    return binding, result, signals


def _graph_files(language, files, lines, receipt, rust_backend, feedback):
    from profile_map import _verified

    project, channels, raw = files
    job = _verified(project, channels, kop=language == "KOP", fup=language == "FUP", rust_backend=rust_backend)
    source, target = job.runtime, job.scan
    try:
        if job.raw != raw or canonical_json(target.document()) != raw:
            raise ValueError("Zielprofil ist kein bytegleicher Export des Grafikpakets.")
        samples = _samples(lines, target.plan)
        result, signals, inputs = _graph_scans(job, language, receipt, samples, _channels(target, feedback))
    finally:
        try:
            stop_private(source.set_mode, "STOP")
        finally:
            stop_private(target.stop)
    words = {a: int.from_bytes(data, "little") for a, data in samples[-1][1].items()}
    if (source.mode != "STOP" or type(source.stop_generation) is not int or source.stop_generation != 1
            or source.confirms_words(inputs=inputs, scans=len(samples)) is not True
            or target.stopped_at_zero(0, inputs=words, scans=len(samples)) is not True):
        raise ScanError("STOP nach Grafik-Nachrechnung nicht bestätigt.")
    return result, signals


def _failure(message):
    try:
        if sys.stderr is not None:
            print(message, file=sys.stderr, flush=True)
    except (OSError, ValueError):
        pass
    return 1


def main(argv=None):
    output = sys.stdout
    try:
        check_output(output)
    except OSError:
        return _failure("Nachrechnung abgelehnt: Standardausgabe nicht verfügbar.")
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    for language in ("KOP", "FUP"):
        mode.add_argument(f"--{language.lower()}-paket", dest="language", action="store_const", const=language,
                          help=f"{language}-Ordner mit Projekt, Kanaldatei und exportiertem Mischprofil")
    mode.add_argument("--revision", nargs=2, metavar=("SPRACHE", "SHA256"), action="append",
                      help="V2, KOP oder FUP und Sollhash der Originalrevision; nur Ziel-ST nachrechnen")
    mode.add_argument("--grafik-revision", nargs=2, metavar=("SPRACHE", "SHA256"), action="append",
                      help="KOP oder FUP und Sollhash der Originalrevision; Grafik und Ziel-ST nachrechnen")
    timers = ("ton", "tof", "tp")
    probe = parser.add_mutually_exclusive_group()
    for timer in timers:
        probe.add_argument(f"--{timer}", nargs=2, metavar=("PROJEKT", "KANALDATEI"), action="append",
                           help=f"Direkten {timer.upper()} mit bestätigter V2-Kopie prüfen, auch mit --revision")
    parser.add_argument("--rust-vergleich", action="store_true",
                        help="Nur mit --ton, --tof oder --tp: dieselbe Probe zusätzlich mit Rust ausführen")
    parser.add_argument("--rust-scan", action="store_true",
                        help="Automatische Kernwahl für Grafik und ST; kleine Pläne bleiben in Python")
    parser.add_argument("--runden-pruefsumme", action="store_true",
                        help="Nur Laufzeilen V2 mit passender Rundenprüfsumme akzeptieren")
    parser.add_argument("--rueckmeldung", nargs=2, action="append", metavar=("AUSGANG", "EINGANG"),
                        help="V2-Verlauf: Eingang (1 = aktiv) mit Nullvorgabe vergleichen, z. B. S5.Q15 S7.I30")
    parser.add_argument("profil", help="Mischprofil als JSON, gewählter Paketordner oder Einzelrevision")
    parser.add_argument("verlauf", help="#1 bis SENTINEL-MISCHLAUF; bei Grafikpaketen davor SENTINEL-GRAFIKPAKET")
    args = parser.parse_args(argv)
    if args.revision and (len(args.revision) != 1 or not valid_revision(*args.revision[0])):
        parser.error("--revision einmal mit V2, KOP oder FUP und 64 kleinen Hexzeichen angeben.")
    if args.grafik_revision and (len(args.grafik_revision) != 1 or args.grafik_revision[0][0] not in ("KOP", "FUP")
                                 or not valid_revision(*args.grafik_revision[0])):
        parser.error("--grafik-revision einmal mit KOP oder FUP und 64 kleinen Hexzeichen angeben.")
    if args.rueckmeldung and len(args.rueckmeldung) != 1:
        parser.error("--rueckmeldung nur einmal angeben.")
    timer = next((key for key in timers if getattr(args, key)), None)
    if timer and (len(getattr(args, timer)) != 1 or args.rueckmeldung):
        parser.error(f"--{timer} einmal mit Projekt und Kanaldatei, ohne --rueckmeldung verwenden.")
    if timer and args.grafik_revision:
        parser.error("Timerprobe nicht mit --grafik-revision kombinieren.")
    if timer and args.language:
        parser.error("Timerprobe nur mit ST-Profil oder --revision, nicht mit Grafikordner.")
    if timer and args.revision:
        # Kein bisheriger Aufruf mit loser Profildatei wird zum Revisionsmodus.
        try:
            PackageRevision.file_number(Path(args.profil))
        except ValueError as exc:
            parser.error(str(exc))
    if args.rust_vergleich and not timer:
        parser.error("--rust-vergleich erfordert --ton, --tof oder --tp.")
    feedback = tuple(args.rueckmeldung[0]) if args.rueckmeldung else None
    if args.rust_scan and not (args.language or args.grafik_revision):
        parser.error("--rust-scan erfordert --kop-paket, --fup-paket oder --grafik-revision.")
    try:
        history = read_regular_file(args.verlauf, MAX_BYTES)
        if timer:
            from sentinel.monitoring.ton_replay import compare

            if args.revision:
                language, expected = args.revision[0]
                binding, checked = checked_revision_inputs(args.profil, language, expected, history)
                prefix = (binding.describe() + "\nRevisionsbeleg stimmt · nur Ziel-ST nachgerechnet.\n"
                          "Die Revision bindet weder Timerprojekt noch Timerergebnis.\n")
                target = binding.target
            else:
                raw = read_regular_file(args.profil, MAX_BYTES)
                checked = checked_inputs(raw, history)
                prefix, target = "", sha256(raw).hexdigest()
            # Erst nach vollständig bestätigter Zielrechnung und STOP das unabhängige Paar laden.
            source, mapping = (read_regular_file(path, MAX_BYTES) for path in getattr(args, timer)[0])
            values = compare(source, mapping, checked, kind=timer.upper(), rust=args.rust_vergleich)
            result = checked.summary
            report = (prefix + result.report() + f"\nST-Mischprofil SHA-256: {target}"
                      f"\nVerlaufsdatei SHA-256: {sha256(history).hexdigest()}\nST-STOP bestätigt.\n\n" + values)
        elif args.revision:
            binding, raw = _read_revision(args.profil, *args.revision[0])
            result = _replay(raw, history, require_checksum=True, feedback=feedback, capture=False, revision=binding)
            report = (binding.describe() + "\nRevisionsbeleg stimmt · nur Ziel-ST nachgerechnet.\n"
                      + result.report())
        elif args.language or args.grafik_revision:
            backend = None
            if args.rust_scan:
                from sentinel.native.rust_scan import RustScan
                backend = RustScan()
            if args.grafik_revision:
                revision = PackageRevision.read(args.profil)
                binding, result, signals = replay_graph_revision(revision, *args.grafik_revision[0], history,
                                                                rust_backend=backend, feedback=feedback)
                prefix = binding.describe() + "\nRevisionsbeleg stimmt · Grafik und Ziel-ST nachgerechnet · STOP bestätigt.\n"
            else:
                from sentinel.projects.profile_console import _graph_directory, _read_package
                files = _read_package(_graph_directory(args.profil), args.language)
                result, signals = replay_graph(args.language, files, history, rust_backend=backend,
                                               require_checksum=args.runden_pruefsumme, feedback=feedback)
                prefix = ""
            report = prefix + result.report() + "\n" + signals
        else:
            result = replay(read_regular_file(args.profil, MAX_BYTES), history,
                            require_checksum=args.runden_pruefsumme, feedback=feedback)
            report = result.report()
    except OSError:
        return _failure("Nachrechnung abgelehnt: Datei nicht lesbar.")
    except (ValueError, ScanError) as exc:
        return _failure(f"Nachrechnung abgelehnt: {exc}")
    try:
        if sys.stdout is not output:
            raise OSError("Standardausgabe gewechselt.")
        write_line(output, report)
    except (OSError, ValueError):
        return _failure("Nachrechnung nicht vollständig ausgegeben. Bericht verwerfen.")
    if isinstance(result, FeedbackResult):
        if result.summary.differences:
            return 3
        return 4 if "1" in result.inputs else 0
    return 3 if result.differences else 0


if __name__ == "__main__":
    sys.exit(main())
