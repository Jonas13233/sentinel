"""SFC V5 mit manuellen oder historischen Eingangsfolgen prüfen. Kein Bus oder Projekttransfer."""

import argparse
from pathlib import Path
import sys
from typing import NamedTuple

from sentinel.services.console_output import check_output, write_line
from dp_profile import MAX_BYTES, _inputs, _plan, stop_private
from profile_map import _bound_mapping, _digest, _resolve, _same_words
from sentinel.projects.project_store import MAX_FILE_BYTES, decode_project, parse_project_json, project_of
from project_versions import _export_new, read_regular_file
from runner_preview import _bindings, _name
from runtime import ScanError


class Sample(NamedTuple):
    executed: int
    following: int
    stations: tuple  # (Adresse, IW, berechnetes QW oder None bei reiner Eingangsstation)


def _reference(graph, compiled, names, mapped):
    """Aktionen und Kanten aus der Datei gegen den Scanplan und die Kanäle prüfen."""
    symbols = {alias.upper(): key for key, alias in names.items()}
    symbols.update({_name(key): key for key in names})
    used = set()

    def mismatch():
        raise ValueError("SFC-Scanplan weicht von der Projektdatei ab.")

    def signal(operand, port, resolved):
        key = symbols.get(operand.upper())
        if key is None:
            raise ValueError(f"Für {operand} fehlen Symbol und explizite Zuordnung.")
        if (key[1] != port or resolved != (key[0], key[2])
                or any(type(v) is not int for v in resolved)):
            mismatch()
        if key not in mapped:
            raise ValueError(f"Zuordnung für {names[key]} ({_name(key)}) fehlt.")
        used.add(key)
        return mapped[key]

    steps = graph["steps"]
    if (type(compiled.initial) is not int or len(steps) != len(compiled.steps)
            or any(type(k) is not int for k in compiled.steps)):
        mismatch()
    edges = {step["id"]: [] for step in steps}
    for transition in graph["transitions"]:
        edges[transition["from"]].append(transition)
    reference = {}
    for step in steps:
        key = step["id"]
        if key not in compiled.steps or step["initial"] != (key == compiled.initial):
            mismatch()
        action, outgoing = compiled.steps[key]
        if (step["action"] is None) != (action is None) or len(edges[key]) != len(outgoing):
            mismatch()
        output = None if action is None else signal(step["action"], "Q", action)
        branches = []
        for edge, (target, operand, inverse) in zip(edges[key], outgoing):
            if type(target) is not int or edge["to"] != target or edge["negated"] is not inverse:
                mismatch()
            address, _, mask = signal(edge["operand"], "I", operand)
            branches.append((address, mask, inverse, target))
        reference[key] = output, tuple(branches)
    unused = mapped.keys() - used
    if unused:
        raise ValueError(f"Bindung für {names[min(unused)]} wird in der Schrittkette nicht verwendet.")
    return reference


class _Probe:
    """Ein privater V5-Kern pro Folge. Keine Installation oder Anbindung an einen Treiber."""

    def __init__(self, source, mapping, rust_backend, *, expected_plan=None):
        doc, self.plan = _bound_mapping(source, mapping, "SFC")
        if expected_plan is not None and self.plan != expected_plan:
            raise ValueError("Plan stimmt nicht: Master, Stationen, Reihenfolge oder Typen weichen vom Eingangsplan ab.")
        try:
            original = parse_project_json(source.decode("utf-8"), graph_diagnostics=True)
            if type(original) is not dict or original.get("version") != 5:
                raise ValueError("SFC-Projekt Version 5 erforderlich.")
            self.core = decode_project(source)
            self.generation = self.core.stop_generation
            compiled = self.core.sfc_plan()
            project = project_of(self.core)
            if original != {"version": 5, **project}:
                raise ValueError("SFC-Projekt weicht nach dem Laden ab.")
        except (UnicodeError, RecursionError) as exc:
            raise ValueError("Ungültiges UTF-8-SFC-Projekt.") from exc
        mapped, names = _bindings(doc["links"], project["symbols"], _resolve(self.plan))
        # Der Referenzpfad darf einen vertauschten Zielkanal des Resolvers
        # nicht als Sollwert übernehmen. Direkt mit der Kanaldatei vergleichen.
        by_name = {s["name"]: (s["address"], s["port"], 1 << s["bit"]) for s in project["symbols"]}
        for link in doc["links"]:
            source_key = by_name.get(link["symbol"])
            if (source_key is None or names.get(source_key) != link["symbol"]
                    or mapped.get(source_key) != (link["address"], link["port"], 1 << link["bit"])):
                raise ValueError("SFC-Zuordnung weicht von der Kanaldatei ab.")
        self.steps = _reference(project["graph"], compiled, names, mapped)
        self.initial = compiled.initial
        self.inputs = []
        self.outputs = []
        self.links = []
        for key, target in mapped.items():
            src, port, mask = key
            address, _, bit = target
            self.links.append(f"{names[key]} · {_name(key)} → {_name(target)}")
            if port == "I":
                self.inputs.append((address, bit, src, mask))
            else:
                self.outputs.append((src, mask, address, bit))
        self.zeros = {a: 0 for a, layout in self.plan.stations if layout.output_bytes}
        if rust_backend is not None and not (self.core.enable_rust_scan(rust_backend)
                                             and self.core.sfc_table_bound):
            raise ValueError("Rust-SFC-Tabelle nicht verfügbar. Kein Ersatzlauf.")

    def _at(self, following, executed):
        position = self.core.sfc_position()
        return (type(position) is tuple and position == (following, executed)
                and type(position[0]) is int and (executed is None or type(position[1]) is int))

    def _at_initial(self):
        return self._at(self.initial, None)

    def _running(self):
        generation = self.core.stop_generation
        if self.core.mode != "RUN" or type(generation) is not int or generation != self.generation:
            raise ScanError("STOP während der SFC-Probe.")

    def _expected(self, words, active):
        # Referenz auf den Mischprofilworten, nicht auf den umgesetzten
        # Simulator-IW. Die Aktion gehört noch zum bisherigen Schritt.
        action, transitions = self.steps[active]
        following = active
        for address, bit, inverse, target in transitions:
            if bool(words[address] & bit) != inverse:
                following = target
                break
        expected = self.zeros.copy()
        if action is not None:
            expected[action[0]] = action[2]
        return following, expected

    def _scan(self, words, active, index, now_ns):
        self._running()
        inputs = dict.fromkeys(self.core.addresses, 0)
        for address, bit, src, mask in self.inputs:
            if words[address] & bit:
                inputs[src] |= mask
        following, expected = self._expected(words, active)

        outputs = self.core.scan(inputs.copy(), now_ns=now_ns)
        self._running()
        if (outputs is None or self.core.confirms_words(
                inputs=inputs, outputs=outputs, scans=index + 1) is not True
                or self.core.confirms_run_at(now_ns) is not True):
            raise ScanError(f"Bild {index + 1}: SFC-Prozessabbild nicht bestätigt.")
        if not self._at(following, active):
            raise ScanError(f"Bild {index + 1}: SFC-Schrittfolge nicht bestätigt.")
        # Vor dem Weglassen unbenutzter Bits auch das gesamte Quell-Q prüfen.
        calculated = self.zeros.copy()
        remaining = outputs.copy()
        for src, mask, address, bit in self.outputs:
            if remaining[src] & mask:
                calculated[address] |= bit
                remaining[src] ^= mask
        if any(remaining.values()) or calculated != expected:
            raise ScanError(f"Bild {index + 1}: SFC-Ausgangsaktion nicht bestätigt.")
        stations = tuple((a, words[a], calculated.get(a)) for a in self.plan.addresses)
        return Sample(active, following, stations), inputs, outputs

    def _snapshot(self, image):
        # Auch eine mit Nullbytes aufgefüllte Antwort kann denselben Zahlenwert
        # haben. Adresse und Breite vor dem Vergleich am Original prüfen.
        if (type(image) is not dict or len(image) != len(self.plan.stations)
                or any(type(a) is not int for a in image)):
            raise ValueError("Eine eindeutige Eingangsantwort pro Station erforderlich.")
        words = {}
        for address, layout in self.plan.stations:
            data = image.get(address)
            if type(data) is not bytes or len(data) != layout.input_bytes:
                raise ValueError(f"S{address}: genau {layout.input_bytes} Eingangsbytes erwartet.")
            words[address] = int.from_bytes(data, "little")
        if not _same_words(self.plan.words(image.copy()), words):
            raise ValueError("Eingangsfolge nicht vollständig übernommen.")
        return words

    def _confirm_stop(self, *, inputs=None, scans=None):
        if (self.core.confirms_words(inputs=inputs, scans=scans) is not True
                or self.core.mode != "STOP" or not self._at_initial()):
            raise ScanError("STOP nach SFC-Probe nicht bestätigt.")
        generation = self.core.stop_generation
        if scans is not None and (type(generation) is not int or generation != self.generation + 1):
            raise ScanError("Zusätzlicher STOP während der SFC-Probe.")

    def _stop(self, **expected):
        stop_private(self.core.set_mode, "STOP")
        self._confirm_stop(**expected)

    def run(self, images, *, starts=None):
        if type(images) not in (tuple, list) or not 1 <= len(images) <= 256:
            raise ValueError("1 bis 256 vollständige Eingangsbilder erforderlich.")
        snapshots = [self._snapshot(image) for image in images]
        if starts is None:
            starts = range(len(images))
        elif len(starts) != len(images):
            raise ValueError("Historische Eingangsfolge nicht vollständig übernommen.")
        active = self.initial
        samples = []
        # Erst nach der ganzen Folge auch Zähler und letztes IW beim STOP
        # verlangen. Bei Abbruch soll der ursprüngliche Fehler sichtbar bleiben.
        expected = {}
        try:
            self.core.set_mode("RUN", expected_stop_generation=self.generation)
            for index, words in enumerate(snapshots):
                sample, inputs, _ = self._scan(words, active, index, starts[index])
                samples.append(sample)
                active = sample.following
            self._running()
            expected = dict(inputs=inputs, scans=len(snapshots))
        finally:
            self._stop(**expected)
        return tuple(samples)


class SfcCycle:
    """Einmaliger, synchroner Speicheradapter. Ein Aufrufer, keine Bus- oder Zeitquelle.

    feed übernimmt je ein vollständiges Eingangsbild, gibt aber keine
    Prozesswerte frei. result ist erst nach erfolgreichem Kontextende lesbar.
    """

    def __init__(self, source, mapping, *, master, stations, rounds, rust_backend=None):
        if type(rounds) is not int or not 1 <= rounds <= 256:
            raise ValueError("1 bis 256 SFC-Runden erforderlich.")
        self._job = _Probe(source, mapping, rust_backend, expected_plan=_plan(master, stations))
        self._rounds = rounds
        self._state = "ready"
        self._samples = []
        self._first = self._last = None
        self._inputs = self._outputs = None
        self._native = rust_backend is not None

    def __enter__(self):
        if self._state != "ready":
            self.stop()
            raise ValueError("SFC-Zyklusadapter nur einmal verwenden.")
        self._state = "open"
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is not None or self._state == "discarded":
            self.stop()
            return
        try:
            if self._state != "complete" or len(self._samples) != self._rounds:
                raise ScanError("SFC-Folge nicht vollständig.")
            self._job._confirm_stop(inputs=self._inputs, scans=self._rounds)
            if self._state != "complete":
                raise ScanError("SFC-Abschluss abgebrochen.")
            self._state = "finished"
        except BaseException:
            self.stop()
            raise

    def stop(self):
        """Abbrechen, auch zwischen Bildern. Kein automatischer Wiederanlauf."""
        previous = self._state
        if previous in ("discarded", "finished"):
            return
        try:
            self._state = "discarded"
            self._samples.clear()
            if previous in ("open", "feeding"):
                self._job._stop()
            elif previous in ("closing", "complete"):
                # Unterbrechung vor dem Rücksetzen oder Verlust des STOP
                # zwischen letztem Bild und Verlassen des Kontexts.
                if (self._job.core.mode != "STOP" or self._job.core.confirms_words() is not True
                        or not self._job._at_initial()):
                    self._job._stop()
        except (Exception, KeyboardInterrupt, SystemExit):
            # Auch zwischen Abbruchmarke und Aufruf von _stop möglich.
            # Nur das Rücksetzen nachholen, die Folge bleibt verworfen.
            self._state = "discarded"
            if self._job.core.mode != "STOP" or self._job.core.confirms_words() is not True:
                self._job.core.set_mode("STOP")
            raise

    def _previous_step(self, index):
        # Zwischen zwei Aufrufen besitzt der Adapter weiterhin genau diesen
        # Kern. Ein Austausch oder STOP darf nicht durch das neue Bild verschwinden.
        job = self._job
        core = job.core
        if core.sfc_table_bound is not self._native:
            raise ScanError("SFC-Tabellenbindung geändert.")
        if not index:
            if (core.mode != "STOP" or core.stop_generation != 0 or not job._at_initial()
                    or core.confirms_words(scans=0) is not True):
                raise ScanError("SFC-Anfangszustand nicht bestätigt.")
            return job.initial
        previous = self._samples[-1]
        if (core.confirms_words(inputs=self._inputs, outputs=self._outputs, scans=index) is not True
                or core.confirms_run_at(self._last) is not True
                or not job._at(previous.following, previous.executed)):
            raise ScanError("Vorherige SFC-Runde nicht mehr bestätigt.")
        return previous.following

    def feed(self, image, *, number, now_ns):
        """Genau eine nummerierte Runde mit vom Aufrufer gelieferter Startzeit."""
        if self._state != "open":
            self.stop()
            raise ScanError("Keine offene SFC-Runde.")
        self._state = "feeding"
        try:
            index = len(self._samples)
            if type(number) is not int or number != index + 1 or number > self._rounds:
                raise ValueError(f"SFC-Runde {index + 1} erwartet.")
            if type(now_ns) is not int or not 0 <= now_ns < 1 << 64:
                raise ValueError("Ungültige SFC-Startzeit.")
            if index and (not 0 <= now_ns - self._last < 300_000_000
                          or now_ns - self._first >= 10_000_000_000):
                raise ValueError("SFC-Startabstand oder Gesamtdauer unzulässig.")
            job = self._job
            words = job._snapshot(image)
            active = self._previous_step(index)
            if not index:
                self._first = now_ns
                job.core.set_mode("RUN", expected_stop_generation=job.generation)
            sample, inputs, outputs = job._scan(words, active, index, now_ns)
            if self._state != "feeding" or job.core.sfc_table_bound is not self._native:
                raise ScanError("STOP während der SFC-Runde.")
            self._last = now_ns
            self._inputs, self._outputs = inputs, outputs.copy()
            self._samples.append(sample)
            if number == self._rounds:
                # Bereits beim letzten Bild zurücksetzen. Auch ein späterer
                # Fehler des Bildlieferanten muss die ganze Folge verwerfen.
                self._state = "closing"
                job._stop(inputs=inputs, scans=number)
                if self._state != "closing":
                    raise ScanError("SFC-Abschluss abgebrochen.")
                self._state = "complete"
            else:
                self._state = "open"
        except BaseException:
            self.stop()
            raise

    def result(self):
        """Nur die abgeschlossene Folge, keine laufenden Werte oder Ausgangsbefehle."""
        if self._state != "finished":
            raise ValueError("Keine abgeschlossene SFC-Folge.")
        return tuple(self._samples)


def validate_pair(source, mapping):
    """Statische Archivprüfung mit derselben Kanal- und Graphprüfung wie die Probe."""
    job = _Probe(source, mapping, None)
    if (job.core.mode != "STOP" or job.core.stop_generation != 0
            or not job._at_initial()
            or job.core.confirms_words(scans=0) is not True):
        raise ValueError("SFC-Anfangszustand im STOP nicht bestätigt.")


def probe(source, mapping, images, *, rust_backend=None):
    """Folge vollständiger {Adresse: Eingangsbytes}-Abbilder, Rückgabe erst nach STOP."""
    return _Probe(source, mapping, rust_backend).run(images)


def _report(job, samples, source, mapping, *, starts=None):
    lines = [f"SFC V5 · Offline-Probe · Master {job.plan.master} · kein Buszugriff",
             "Schrittauswertung: " + ("in STOP geprüfte Rust-Tabelle" if job.core.native_scan_bound else "Python"),
             f"Projekt SHA-256: {_digest(source)}", f"Kanaldatei SHA-256: {_digest(mapping)}",
             *job.links, "Nur Rechenwerte · keine Übertragung oder Ausgangsfreigabe."]
    for number, sample in enumerate(samples, 1):
        words = [f"S{a} IW={iw} " + ("ohne Q" if qw is None else f"Soll-QW={qw}")
                 for a, iw, qw in sample.stations]
        label = f"#{number}"
        if starts is not None:
            ms, fraction = divmod(starts[number - 1], 1_000_000)
            label = f"SFC #{number} +{ms}.{fraction:06d} ms"
        lines.append(f"{label} Schritt {sample.executed} → {sample.following} · " + " · ".join(words))
    lines.append(f"STOP · zurück auf Schritt {job.initial} · alle berechneten Ausgänge 0.")
    return "\n".join(lines)


def _replay(source, mapping, raw, history, backend):
    from profile_replay import checked_inputs

    checked = checked_inputs(raw, history)
    return _from_checked(source, mapping, _digest(raw), history, backend, checked)


def _from_checked(source, mapping, profile_hash, history, backend, checked, *, revision=None):
    job = _Probe(source, mapping, backend, expected_plan=checked.plan)
    samples = job.run([dict(image) for image in checked.images], starts=checked.starts)
    report = "\n".join([
        "Historischer ST-Verlauf · Prüfung der Kopie",
        *([revision.describe(), "Revisionsbeleg stimmt · nur Ziel-ST des Pakets nachgerechnet."]
          if revision is not None else []),
        checked.summary.report(),
        f"ST-Mischprofil SHA-256: {profile_hash}",
        f"Verlaufsdatei SHA-256: {_digest(history)}",
        "ST-Nachrechnung in STOP beendet.",
        "",
        "Getrennte SFC-Probe · Nur die Eingänge und Startzeiten stammen aus dem Bericht.",
        "Kein Nachweis einer damaligen SFC-Ausführung. Soll-QW sind neue Rechenwerte.",
        _report(job, samples, source, mapping, starts=checked.starts),
    ])
    return report, samples


def _historical(source, mapping, raw, history, backend):
    return _replay(source, mapping, raw, history, backend)[0]


def _diagram(source, mapping, raw, history, samples):
    from sentinel.projects.project_store import canonical_json

    # Zeit und IW nur einmal, im unveränderten ST-Bericht. Neue Q-Wörter
    # stehen in dessen Stationsreihenfolge (null = ohne Ausgang).
    rows = [[s.executed, s.following, [q for _, _, q in s.stations]] for s in samples]
    return canonical_json(dict(format="sentinel-sfc-probe", version=1,
                               project_sha256=_digest(source), mapping_sha256=_digest(mapping),
                               profile=raw.decode("utf-8"), history=history.decode("utf-8"), rows=rows))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("project", type=Path, help="SFC-Projekt V5")
    parser.add_argument("channels", type=Path, help="Zugehörige Kanaldatei sentinel-profile-map V1")
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--bild", action="append", nargs="+", metavar="S5:HEX",
                        help="Einmal je Scan: vollständige Eingangsbytes in Empfangsreihenfolge")
    inputs.add_argument("--verlauf", action="append", nargs=2, type=Path, metavar=("ST-PROFIL", "VERLAUF"),
                        help="Eingänge und Zeiten einer geprüften V2-Kopie statt manueller Bilder")
    inputs.add_argument("--revision", action="append", nargs=4,
                        metavar=("SPRACHE", "SHA256", "ORIGINAL", "VERLAUF"),
                        help="Eingänge aus einem revisionsgebundenen Verlauf (V2, KOP oder FUP)")
    parser.add_argument("--rust-scan", action="store_true", help="Rust-SFC-Schritttabelle verlangen")
    parser.add_argument("--diagramm", action="append", type=Path, metavar="ORDNER",
                        help="Nur mit --verlauf: ST-Original, Prozessdaten und neue SFC-Werte privat speichern")
    args = parser.parse_args(argv)
    if args.diagramm and (not args.verlauf or len(args.diagramm) != 1):
        parser.error("--diagramm genau einmal und nur mit --verlauf verwenden.")
    if args.verlauf and len(args.verlauf) != 1:
        parser.error("--verlauf nur einmal angeben.")
    if args.revision:
        from profile_replay import checked_revision_inputs, valid_revision

        language, expected, path, log = args.revision[0]
        if len(args.revision) != 1 or not valid_revision(language, expected):
            parser.error("--revision einmal mit V2, KOP oder FUP, 64 kleinen Hexzeichen, Original und Verlauf.")
    output = sys.stdout
    try:
        check_output(output)
        source = read_regular_file(args.project, MAX_FILE_BYTES)
        mapping = read_regular_file(args.channels, MAX_BYTES)
        backend = None
        if args.rust_scan:
            from sentinel.native.rust_scan import RustScan
            backend = RustScan()
        if args.revision:
            history = read_regular_file(Path(log), MAX_BYTES)
            binding, checked = checked_revision_inputs(path, language, expected, history)
            report, _ = _from_checked(source, mapping, binding.target, history, backend, checked, revision=binding)
        elif args.verlauf:
            raw, history = (read_regular_file(path, MAX_BYTES) for path in args.verlauf[0])
            report, samples = _replay(source, mapping, raw, history, backend)
        else:
            job = _Probe(source, mapping, backend)
            if len(args.bild) > 256 or any(len(row) != len(job.plan.stations) for row in args.bild):
                raise ValueError("1 bis 256 Bilder mit genau einer Angabe je Station erforderlich.")
            images = [_inputs(row, job.plan) for row in args.bild]
            report = _report(job, job.run(images), source, mapping)
        if output is not sys.stdout:
            raise OSError("Standardausgabe gewechselt.")
        write_line(output, report)
        if args.diagramm:
            data = _diagram(source, mapping, raw, history, samples)
            name = "schrittkette.sfcprobe"
            _export_new(args.diagramm[0], name, data)
            write_line(output, f"Diagramm gespeichert: {name} · SHA-256 {_digest(data)}")
    except (OSError, ValueError, ScanError, KeyboardInterrupt) as exc:
        try:
            if sys.stderr is not None:
                hint = " Diagramm nicht bestätigt. Ziel vor erneutem Versuch prüfen." if args.diagramm else ""
                print(f"SFC-Probe nicht bestätigt. Bericht verwerfen.{hint} {exc}", file=sys.stderr, flush=True)
        except (OSError, ValueError):
            pass
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
