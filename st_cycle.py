"""V1/V2-ST einmal zyklisch im Speicher ausführen. Kein Server, Bus oder RETAIN."""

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
            raise ValueError("Je ST-Station genau zwei Eingangsbytes erforderlich.")
        return {a: int.from_bytes(replies[a], "little") for a in self.addresses}


class _STScan:
    """Einzelbesitzer eines kalten Simulatorkerns, ohne DP-Plan oder Busadressen."""

    def __init__(self, core, digest):
        self.core = core
        self.digest = digest
        self.plan = _Words(core.addresses)
        self._matches = core.volatile_st_guard()
        self._count = 0

    @property
    def stop_generation(self):
        return self.core.stop_generation

    def current(self):
        if not self._matches(self.core) or self.core.addresses != self.plan.addresses:
            raise ScanError("ST-Programm oder Kernwahl während des Laufs geändert.")

    def ready_at_zero(self):
        return (self._matches(self.core, reset=True)
                and self.core.confirms_start(self.plan.addresses) is True)

    def prepare(self):
        engine = "Rust" if self.core.native_scan_bound else "Python"
        return f"Speicher bereit · ST-Projekt {self.digest} · Kern {engine}", self.calculate

    def calculate(self, replies, *, now_ns):
        inputs = self.plan.words(replies)
        if not self._count:
            self.core.set_mode("RUN", expected_stop_generation=0)
            if (self.core.confirms_start(self.plan.addresses, running=True) is not True
                    or not self._matches(self.core, reset=True)):
                raise ScanError("ST-Startbild nicht bestätigt.")
        outputs = self.core.scan(inputs.copy(), now_ns=now_ns)
        self._count += 1
        if (type(outputs) is not dict or any(type(a) is not int or type(q) is not int or not 0 <= q <= 65535
                                            for a, q in outputs.items())
                or self.confirms_round(inputs, outputs, scans=self._count, now_ns=now_ns) is not True):
            raise ScanError("ST-Übernahme nicht bestätigt.")
        return outputs

    def confirms_round(self, inputs, outputs, *, scans, now_ns):
        return (scans == self._count and self._matches(self.core)
                and self.core.holds_run_image(self.plan.addresses, inputs, outputs, scans, now_ns) is True
                and self.core.confirms_words(inputs=inputs, outputs=outputs, scans=scans) is True)

    def stop(self):
        self.core.set_mode("STOP")

    def stopped_at_zero(self, generation, *, inputs=None, scans=None):
        return (self.core.confirms_stop(self.plan.addresses, generation, inputs=inputs, scans=scans) is True
                and self._matches(self.core, reset=True))


def session(path, reader, writer, backend=None):
    raw = read_regular_file(path, MAX_FILE_BYTES)
    core = decode_project(raw)
    # Nicht erst nach einer nativen Bindungsprobe über Projektart und RETAIN entscheiden.
    bound = core.volatile_st_guard(include_engine=False)
    digest = sha256(raw).hexdigest()
    stations = " ".join(f"S{a}" for a in core.addresses)
    write_line(writer, f"STOP · ST-Projekt SHA-256 {digest}\nStationen: {stations} · je zwei Eingangsbytes"
               "\nNur Speicher · kein Bus · kein RETAIN"
               "\nNach Abgleich: takt-start SHA256 TAKT_MS ANZAHL oder stop")
    line = reader.readline(4096)
    if line == "stop\n":
        write_line(writer, "STOP · kein ST-Lauf gestartet.")
        return
    prefix = f"takt-start {digest} "
    if not line.startswith(prefix) or not line.endswith("\n"):
        raise ValueError("ST-Start mit passender Datei-SHA-256 erforderlich.")
    period, count = schedule(line[len(prefix):-1])

    def check_file():
        if read_regular_file(path, MAX_FILE_BYTES) != raw:
            raise ValueError("ST-Datei geändert. Projekt erneut prüfen.")

    check_file()
    if not bound(core, reset=True) or core.native_scan_bound or core.confirms_start(core.addresses) is not True:
        raise ValueError("ST-Projekt vor Kernwahl geändert.")
    if backend is not None:
        core.enable_rust_scan(backend)
    if not bound(core, reset=True):
        raise ValueError("ST-Projekt während der Kernwahl geändert.")
    scan = _STScan(core, digest)
    channels = tuple((a, True) for a in scan.plan.addresses)
    run_scans(scan, reader, writer, period=period, count=count, current=scan.current,
              prepare=scan.prepare, channels=channels, before_first=check_file)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("project", type=Path, metavar="PROJEKT")
    parser.add_argument("--rust-scan", action="store_true", help="Optionale automatische Rust-Kernwahl")
    args = parser.parse_args(argv)
    try:
        reader = MemoryInput(sys.stdin)
        backend = None
        if args.rust_scan:
            from sentinel.native.rust_scan import RustScan
            backend = RustScan()
        session(args.project, reader, sys.stdout, backend)
        return 0
    except (OSError, ValueError, RuntimeError, RecursionError, KeyboardInterrupt) as exc:
        detail = "Abbruch" if isinstance(exc, KeyboardInterrupt) else str(exc)
        try:
            safe = "".join(c if c.isprintable() else "?" for c in detail[:400])
            write_line(sys.stderr, "ST-Lauf fehlgeschlagen: " + safe)
        except (OSError, ValueError):
            pass
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
