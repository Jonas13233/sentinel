"""ST oder explizit gewählte Grafik zyklisch im Speicher ausführen. Kein Server, Bus oder RETAIN."""

import argparse
from hashlib import sha256
from pathlib import Path
import sys
from typing import NamedTuple

from project_versions import read_regular_file
from runtime import ScanError
from sentinel.projects.profile_memory import MemoryInput, run_scans, schedule
from sentinel.projects.project_store import MAX_FILE_BYTES, decode_project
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


class _ProjectScan:
    """Einzelbesitzer eines kalten Simulatorkerns, ohne DP-Plan oder Busadressen."""

    def __init__(self, core, digest, language):
        self.core = core
        self.digest = digest
        self.language = language
        self.plan = _Words(core.addresses)
        self._matches = core.volatile_project_guard(language)
        self._count = 0
        self._sfc = core.sfc_plan() if language == "SFC" else None
        self.steps = [] if self._sfc is not None else None

    @property
    def stop_generation(self):
        return self.core.stop_generation

    def current(self):
        if not self._matches(self.core) or self.core.addresses != self.plan.addresses:
            raise ScanError(f"{self.language}-Programm oder Kernwahl während des Laufs geändert.")

    def ready_at_zero(self):
        return (self._matches(self.core, reset=True)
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
                    or not self._matches(self.core, reset=True)):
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
        return outputs

    def confirms_round(self, inputs, outputs, *, scans, now_ns):
        return (scans == self._count and self._matches(self.core) and self._at_step(scans)
                and self.core.holds_run_image(self.plan.addresses, inputs, outputs, scans, now_ns) is True
                and self.core.confirms_words(inputs=inputs, outputs=outputs, scans=scans) is True)

    def stop(self):
        self.core.set_mode("STOP")

    def stopped_at_zero(self, generation, *, inputs=None, scans=None):
        return (self.core.confirms_stop(self.plan.addresses, generation, inputs=inputs, scans=scans) is True
                and self._matches(self.core, reset=True))


def session(path, reader, writer, backend=None, *, graph=None):
    if graph is not None and graph not in ("KOP", "FUP", "SFC"):
        raise ValueError("KOP, FUP oder SFC ausdrücklich auswählen.")
    language = graph or "ST"
    command = f"grafik-start {language}" if graph else "takt-start"
    raw = read_regular_file(path, MAX_FILE_BYTES)
    core = decode_project(raw)
    # Nicht erst nach einer nativen Bindungsprobe über Projektart und RETAIN entscheiden.
    bound = core.volatile_project_guard(language, include_engine=False)
    digest = sha256(raw).hexdigest()
    stations = " ".join(f"S{a}" for a in core.addresses)
    write_line(writer, f"STOP · {language}-Projekt SHA-256 {digest}\nStationen: {stations} · je zwei Eingangsbytes"
               "\nNur Speicher · kein Bus · kein RETAIN"
               f"\nNach Abgleich: {command} SHA256 TAKT_MS ANZAHL oder stop")
    line = reader.readline(4096)
    if line == "stop\n":
        write_line(writer, f"STOP · kein {language}-Lauf gestartet.")
        return
    prefix = f"{command} {digest} "
    if not line.startswith(prefix) or not line.endswith("\n"):
        raise ValueError(f"{language}-Start mit passender Datei-SHA-256 erforderlich.")
    period, count = schedule(line[len(prefix):-1], command=command + " SHA256")

    def check_file():
        if read_regular_file(path, MAX_FILE_BYTES) != raw:
            raise ValueError(f"{language}-Datei geändert. Projekt erneut prüfen.")

    check_file()
    if not bound(core, reset=True) or core.native_scan_bound or core.confirms_start(core.addresses) is not True:
        raise ValueError(f"{language}-Projekt vor Kernwahl geändert.")
    if backend is not None:
        core.enable_rust_scan(backend)
        if graph == "SFC" and not core.sfc_table_bound:
            raise ValueError("Rust-SFC-Tabelle nicht verfügbar. Kein Ersatzlauf.")
    if not bound(core, reset=True):
        raise ValueError(f"{language}-Projekt während der Kernwahl geändert.")
    scan = _ProjectScan(core, digest, language)
    channels = tuple((a, True) for a in scan.plan.addresses)
    run_scans(scan, reader, writer, period=period, count=count, current=scan.current,
              prepare=scan.prepare, channels=channels, before_first=check_file, steps=scan.steps)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("project", type=Path, metavar="PROJEKT")
    parser.add_argument("--grafik", choices=("KOP", "FUP", "SFC"), action="append",
                        help="Dieses Originalformat statt ST ausführen, ohne Übersetzung")
    parser.add_argument("--rust-scan", action="store_true", help="Optionale automatische Rust-Kernwahl")
    args = parser.parse_args(argv)
    if args.grafik and len(args.grafik) != 1:
        parser.error("--grafik genau einmal angeben.")
    graph = args.grafik[0] if args.grafik else None
    try:
        reader = MemoryInput(sys.stdin)
        backend = None
        if args.rust_scan:
            from sentinel.native.rust_scan import RustScan
            backend = RustScan()
        session(args.project, reader, sys.stdout, backend, graph=graph)
        return 0
    except (OSError, ValueError, RuntimeError, RecursionError, KeyboardInterrupt) as exc:
        detail = "Abbruch" if isinstance(exc, KeyboardInterrupt) else str(exc)
        try:
            safe = "".join(c if c.isprintable() else "?" for c in detail[:400])
            write_line(sys.stderr, f"{graph or 'ST'}-Lauf fehlgeschlagen: " + safe)
        except (OSError, ValueError):
            pass
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
