"""ST oder gewählte Grafik zyklisch im Speicher ausführen. Kein Server oder Bus."""

import argparse
from contextlib import contextmanager, nullcontext
from hashlib import sha256
import os
from pathlib import Path
import sys
from typing import NamedTuple

from project_versions import read_regular_file
from runtime import ScanError
from sentinel.monitoring import cycle_snapshot, cycle_trace
from sentinel.projects.profile_memory import MemoryInput, run_scans, schedule
from sentinel.projects.project_store import MAX_FILE_BYTES, decode_project
from sentinel.projects import retain_store as store
from sentinel.services.console_output import write_line


class _Words(NamedTuple):
    addresses: tuple

    def words(self, replies):
        if (type(replies) is not dict or len(replies) != len(self.addresses)
                or any(type(a) is not int or type(data) is not bytes or len(data) != 2
                       for a, data in replies.items())
                or any(a not in replies for a in self.addresses)):
            raise ValueError("Je Station genau zwei Eingangsbytes erforderlich.")
        return {a: int.from_bytes(replies[a], "little") for a in self.addresses}


@contextmanager
def _checkpoint(path, core, mode):
    """Gleiche Sperre wie der Simulator, vom Abgleich bis über die Ausgabe."""
    fd = store.lease_project(path, parents=False)
    try:
        yield _Checkpoint(path, core, mode, fd)
    finally:
        os.close(fd)


class _Checkpoint:
    def __init__(self, path, core, mode, fd):
        self.path = path
        self.file = store.checkpoint_path(path)
        self.fd = fd
        self.mode = mode
        self.raw = None
        self.digest = None
        self.values = core.retained_values()
        if mode == "warm":
            self.raw = read_regular_file(self.file, store.MAX_FILE_BYTES)
            self.values = store.checkpoint_values(self.raw, core)
            self.digest = sha256(self.raw).hexdigest()
        elif os.path.lexists(self.file):
            raise store.RetainError("Kaltstart bei vorhandenem Checkpoint gesperrt.")

    def check_lease(self):
        lock = self.path.with_name(self.path.name + ".retain.lock")
        if not os.path.samestat(os.fstat(self.fd), lock.lstat()):
            raise store.RetainError("Projektsperre ausgetauscht.")

    def restore(self, core):
        self.check_lease()
        store.restore_checkpoint(self.path, core, expected=self.raw)
        self.check_lease()

    def save(self, core, preserved):
        self.check_lease()
        store.save_checkpoint(self.path, core)
        raw = read_regular_file(self.file, store.MAX_FILE_BYTES)
        if store.checkpoint_values(raw, core) != preserved:
            raise store.RetainError("Gespeicherte RETAIN-Werte nicht bestätigt.")
        self.check_lease()
        return "RETAIN gespeichert · SHA-256 " + sha256(raw).hexdigest()


class _ProjectScan:
    """Einzelbesitzer eines Simulatorkerns, ohne DP-Plan oder Busadressen."""

    def __init__(self, core, digest, language, *, retain=False):
        self.core = core
        self.digest = digest
        self.language = language
        self.plan = _Words(core.addresses)
        self._matches = core.project_guard(language, retain=retain)
        self.preserved = core.retained_values() if retain else None
        self._count = 0
        self._sfc = core.sfc_plan() if language == "SFC" else None
        self.steps = [] if self._sfc is not None else None

    @property
    def stop_generation(self):
        return self.core.stop_generation

    def current(self):
        if not self._matches(self.core) or self.core.addresses != self.plan.addresses:
            raise ScanError(f"{self.language}-Programm oder Kernwahl während des Laufs geändert.")
        if self.preserved is not None:
            actual = self.core.retained_values()
            if actual.keys() != self.preserved.keys() or any(actual[k] is not v for k, v in self.preserved.items()):
                raise ScanError("RETAIN-Abbild seit der Übernahme geändert.")

    def _reset(self):
        return self._matches(self.core, reset=True, preserved=self.preserved)

    def ready_at_zero(self):
        return (self._reset()
                and self.core.confirms_start(self.plan.addresses) is True)

    def prepare(self):
        engine = "Rust" if self.core.native_scan_bound else "Python"
        if self.core.sfc_table_bound:
            engine = "Python · Rust-SFC-Tabelle in STOP geprüft"
        return f"Speicher bereit · {self.language}-Projekt {self.digest} · Kern {engine}", self.calculate

    def _record_step(self, inputs, outputs):
        # Aus dem gebundenen Originalplan, nicht aus der nativen Tabelle:
        # Aktion des bisherigen Schritts und maximal ein Übergang pro Bild.
        active = self.steps[-1][1] if self.steps else self._sfc.initial
        action, edges = self._sfc.steps[active]
        expected = dict.fromkeys(self.plan.addresses, 0)
        if action is not None:
            expected[action[0]] = action[1]
        following = active
        for target, (address, mask), inverse in edges:
            if bool(inputs[address] & mask) != inverse:
                following = target
                break
        if outputs != expected:
            raise ScanError("SFC-Aktion nicht bestätigt.")
        self.steps.append((active, following))

    def _at_step(self, scans):
        if self.steps is None:
            return True
        if not self.steps or len(self.steps) != scans:
            return False
        executed, following = self.steps[-1]
        position = self.core.sfc_position()
        return (type(position) is tuple and position == (following, executed)
                and all(type(value) is int for value in position))

    def calculate(self, replies, *, now_ns):
        inputs = self.plan.words(replies)
        if not self._count:
            self.core.set_mode("RUN", expected_stop_generation=0)
            if (self.core.confirms_start(self.plan.addresses, running=True) is not True
                    or not self._reset()):
                raise ScanError(f"{self.language}-Startbild nicht bestätigt.")
        outputs = self.core.scan(inputs.copy(), now_ns=now_ns)
        self._count += 1
        if type(outputs) is not dict or any(type(a) is not int or type(q) is not int or not 0 <= q <= 65535
                                           for a, q in outputs.items()):
            raise ScanError(f"{self.language}-Übernahme nicht bestätigt.")
        if self.steps is not None:
            self._record_step(inputs, outputs)
        if self.confirms_round(inputs, outputs, scans=self._count, now_ns=now_ns) is not True:
            raise ScanError(f"{self.language}-Übernahme nicht bestätigt.")
        if self.preserved is not None:
            saved = self.core.retained_values()
            if saved.keys() != self.preserved.keys() or any(type(v) is not bool for v in saved.values()):
                raise ScanError("Ungültiges RETAIN-Abbild.")
            self.preserved = saved
        return outputs

    def confirms_round(self, inputs, outputs, *, scans, now_ns):
        return (scans == self._count and self._matches(self.core) and self._at_step(scans)
                and self.core.holds_run_image(self.plan.addresses, inputs, outputs, scans, now_ns) is True
                and self.core.confirms_words(inputs=inputs, outputs=outputs, scans=scans) is True)

    def stop(self):
        self.core.set_mode("STOP")

    def stopped_at_zero(self, generation, *, inputs=None, scans=None):
        return (self.core.confirms_stop(self.plan.addresses, generation, inputs=inputs, scans=scans) is True
                and self._reset())


def session(path, reader, writer, backend=None, *, graph=None, retain=None, rust_clock=False,
            trace=None, station=None):
    if station is not None and retain is not None:
        raise ValueError("Taktbild nur ohne RETAIN.")
    if trace is not None and retain is not None:
        raise ValueError("Taktspur nur ohne RETAIN.")
    if graph is not None and graph not in ("KOP", "FUP", "SFC"):
        raise ValueError("KOP, FUP oder SFC ausdrücklich auswählen.")
    if retain is not None and (graph is not None or retain not in ("kalt", "warm")):
        raise ValueError("RETAIN nur mit ST und ausdrücklicher Wahl kalt oder warm.")
    language = graph or "ST"
    path = Path(path).absolute()
    raw = read_regular_file(path, MAX_FILE_BYTES)
    core = decode_project(raw)
    # Nicht erst nach einer nativen Bindungsprobe über Projektart und RETAIN entscheiden.
    bound = core.project_guard(language, retain=bool(retain), include_engine=False)
    target = cycle_snapshot.bind(writer, station, core.addresses) if station is not None else nullcontext()
    with target as snapshot, (_checkpoint(path, core, retain) if retain else nullcontext()) as checkpoint:
        _run(path, raw, core, bound, language, reader, writer, backend, checkpoint, rust_clock, trace,
             station, snapshot)


def _run(path, raw, core, bound, language, reader, writer, backend, checkpoint, rust_clock, trace,
         station, snapshot):
    graph = language if language != "ST" else None
    command = f"grafik-start {language}" if graph else "takt-start"
    info = "kein RETAIN"
    if trace is not None:
        info += " · Taktspur nach STOP (Prozessdaten)"
    if station is not None:
        if not callable(snapshot):
            raise ValueError("Taktbild-Ausgabe fehlt.")
        info += f" · Taktbild {station} auf Anfrage (Prozessdaten)"
    hashes = "SHA256"
    if checkpoint:
        command = f"retain-start {checkpoint.mode}"
        info = f"RETAIN {checkpoint.mode} · nach Erstbild bei Fehler ggf. kein Checkpoint"
        if checkpoint.digest:
            info += f"\nCheckpoint SHA-256 {checkpoint.digest}"
            hashes += " CHECKPOINT_SHA256"
    digest = sha256(raw).hexdigest()
    stations = " ".join(f"S{a}" for a in core.addresses)
    write_line(writer, f"STOP · {language}-Projekt SHA-256 {digest}\nStationen: {stations} · je zwei Eingangsbytes"
               f"\nNur Speicher · kein Bus · {info}"
               f"\nNach Abgleich: {command} {hashes} TAKT_MS ANZAHL oder stop")
    line = reader.readline(4096)
    if line == "stop\n":
        write_line(writer, f"STOP · kein {language}-Lauf gestartet.")
        return
    prefix = f"{command} {digest} "
    if checkpoint and checkpoint.digest:
        prefix += checkpoint.digest + " "
    if not line.startswith(prefix) or not line.endswith("\n"):
        raise ValueError(f"{language}-Start mit passender Datei-SHA-256 erforderlich.")
    period, count = schedule(line[len(prefix):-1], command=command + " " + hashes)

    def check_file():
        if read_regular_file(path, MAX_FILE_BYTES) != raw:
            raise ValueError(f"{language}-Datei geändert. Projekt erneut prüfen.")

    with (cycle_trace.target(trace) if trace is not None else nullcontext()) as publish:
        _execute(core, bound, language, digest, reader, writer, backend, period, count,
                 check_source=check_file, checkpoint=checkpoint, rust_clock=rust_clock, publish=publish,
                 snapshot=snapshot)


def bind_scan(core, bound, language, digest, backend, *, retain=False):
    """Erst nach Prüfung und Bestätigung des Aufrufers den Scankern auswählen."""
    if not bound(core, reset=True) or core.native_scan_bound or core.confirms_start(core.addresses) is not True:
        raise ValueError(f"{language}-Projekt vor Kernwahl geändert.")
    if backend is not None:
        core.enable_rust_scan(backend)
        if language == "SFC" and not core.sfc_table_bound:
            raise ValueError("Rust-SFC-Tabelle nicht verfügbar. Kein Ersatzlauf.")
    if not bound(core, reset=True):
        raise ValueError(f"{language}-Projekt während der Kernwahl geändert.")
    return _ProjectScan(core, digest, language, retain=retain)


def run_bound(core, bound, language, digest, reader, writer, backend, period, count,
              *, check_source, checkpoint=None, rust_clock=False, capture_stop=False, snapshot=None):
    """Bestätigten Stand ohne Dateiexport der Prozessdaten ausführen."""
    if capture_stop and checkpoint is not None:
        raise ValueError("Zweiter Kaltlauf nur ohne RETAIN.")
    if snapshot is not None:
        if checkpoint is not None:
            raise ValueError("Taktbild nur ohne RETAIN.")
        if not callable(snapshot):
            raise ValueError("Taktbild-Ausgabe fehlt.")
    return _execute(core, bound, language, digest, reader, writer, backend, period, count,
                    check_source=check_source, checkpoint=checkpoint, rust_clock=rust_clock,
                    publish=None, capture_stop=capture_stop, snapshot=snapshot)


def _execute(core, bound, language, digest, reader, writer, backend, period, count,
             *, check_source, checkpoint, rust_clock, publish, capture_stop=False, snapshot=None):
    if publish is not None and checkpoint is not None:
        raise ValueError("Taktspur nur ohne RETAIN.")
    check_source()
    scan = bind_scan(core, bound, language, digest, backend, retain=bool(checkpoint))

    def first():
        check_source()
        if checkpoint:
            scan.current()
            if not scan.ready_at_zero():
                raise ScanError("Kein frischer RETAIN-Kern.")
            checkpoint.restore(core)
            scan.preserved = checkpoint.values
            check_source()

    def save(samples, confirm_stop):
        check_source()
        scan.current()
        if publish is None:
            receipt = checkpoint.save(core, scan.preserved)
        else:
            def before_link():
                check_source()
                confirm_stop()

            receipt = publish(cycle_trace.encode(scan, period, count, samples), before_link)
        check_source()
        return receipt

    channels = tuple((a, True) for a in scan.plan.addresses)
    return run_scans(scan, reader, writer, period=period, count=count, current=scan.current,
                     prepare=scan.prepare, channels=channels, before_first=first, steps=scan.steps,
                     after_stop=save if checkpoint or publish is not None else None, rust_clock=rust_clock,
                     capture_stop=capture_stop, snapshot=snapshot)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("project", type=Path, metavar="PROJEKT")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--grafik", choices=("KOP", "FUP", "SFC"), action="append",
                        help="Dieses Originalformat statt ST ausführen, ohne Übersetzung")
    mode.add_argument("--retain", choices=("kalt", "warm"), action="append",
                      help="Nur für ST mit VAR RETAIN: ohne oder mit vorhandenem Checkpoint")
    parser.add_argument("--rust-scan", action="store_true", help="Optionale automatische Rust-Kernwahl")
    parser.add_argument("--rust-takt", action="count", default=0,
                        help="Zusätzlich das Zeitfenster jedes Scans mit Rust prüfen")
    parser.add_argument("--taktspur", type=Path, action="append", metavar="ORDNER",
                        help="Ohne RETAIN: Prozessdaten nach STOP privat als speicher.taktspur sichern")
    parser.add_argument("--taktbild", action="append", metavar="STATION",
                        help="Ohne RETAIN: mit stand zwischen den Scans z. B. S5 beobachten")
    args = parser.parse_args(argv)
    if args.taktbild and (args.retain or len(args.taktbild) != 1):
        parser.error("--taktbild nur einmal und ohne --retain verwenden.")
    if args.taktspur and (args.retain or len(args.taktspur) != 1):
        parser.error("--taktspur nur einmal und ohne --retain verwenden.")
    if args.rust_takt > 1:
        parser.error("--rust-takt nur einmal angeben.")
    if args.grafik and len(args.grafik) != 1:
        parser.error("--grafik genau einmal angeben.")
    if args.retain and len(args.retain) != 1:
        parser.error("--retain genau einmal angeben.")
    graph = args.grafik[0] if args.grafik else None
    try:
        reader = MemoryInput(sys.stdin)
        backend = None
        if args.rust_scan:
            from sentinel.native.rust_scan import RustScan
            backend = RustScan()
        session(args.project, reader, sys.stdout, backend, graph=graph,
                retain=args.retain[0] if args.retain else None, rust_clock=bool(args.rust_takt),
                trace=args.taktspur[0] if args.taktspur else None,
                station=args.taktbild[0] if args.taktbild else None)
        return 0
    except (OSError, ValueError, RuntimeError, RecursionError, KeyboardInterrupt) as exc:
        detail = "Abbruch" if isinstance(exc, KeyboardInterrupt) else str(exc)
        try:
            safe = "".join(c if c.isprintable() else "?" for c in detail[:400])
            if args.retain:
                safe += " RETAIN-Dateistand vor erneutem Start prüfen."
            if args.taktspur:
                safe += " Taktspur nicht bestätigt. Ziel vor erneutem Versuch prüfen."
            if args.taktbild:
                safe += " Vorläufige Taktbilder verwerfen."
            write_line(sys.stderr, f"{graph or 'ST'}-Lauf fehlgeschlagen: " + safe)
        except (OSError, ValueError):
            pass
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
