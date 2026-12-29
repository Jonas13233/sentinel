"""Vollständige Typfenster als lokale SENTINEL-Aufzeichnung, kein eigener Buszugriff."""

import ctypes
import os
import stat
from time import monotonic_ns

from sentinel.profibus.dp_diagnosis import standard
from project_versions import _directory, _export_new
from sentinel.native.rust_fdl import RustFDL
from sentinel.native.rust_scan import LIBRARY


class RustBlocks:
    """Nur Blockgrenzen und Anzahl der Einzelmeldungen für den Offline-Betrachter."""

    def __init__(self):
        try:
            self._lib = ctypes.CDLL(str(LIBRARY))
            self._count = self._lib.sentinel_dp_fault_count_v1
            self._count.argtypes = [ctypes.c_char_p, ctypes.c_size_t]
            self._count.restype = ctypes.c_int32
        except (OSError, AttributeError) as exc:
            raise ValueError("Rust-Diagnoseblöcke nicht verfügbar. libsentinel_scan.so neu bauen.") from exc

    def __call__(self, du):
        if type(du) is not bytes or not 6 <= len(du) <= 244:
            raise ValueError("Aufzeichnung erfordert 6 bis 244 Diagnosebytes.")
        try:
            count = self._count(du, len(du))
        except Exception as exc:
            raise ValueError("Rust-Prüfung der Diagnoseblöcke fehlgeschlagen.") from exc
        if type(count) is not int or not 0 <= count <= 8 * (len(du) - 6):
            raise ValueError("Diagnoseblock außerhalb des Aufzeichnungsprofils.")
        return count


class Recording:
    """Zwei Runden im RAM. Keine Dateizugriffe während der Buskommunikation."""

    name = "typabgleich.dpdiag"

    def __init__(self, directory):
        self.directory = directory
        self.path = directory / self.name
        self._identity = self._destination()
        self.fdl = RustFDL()
        self._blocks = RustBlocks()
        self._rounds = []

    def _destination(self):
        if not self.directory.is_absolute() or not str(self.path).isprintable():
            raise ValueError("Absoluten, druckbaren Zielordner für --dpdiag angeben.")
        info = self.directory.lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o700):
            raise ValueError("Eigener privater Zielordner mit Modus 0700 erforderlich.")
        if os.path.lexists(self.path):
            raise ValueError(f"{self.name} existiert bereits; nichts wurde ersetzt.")
        return info

    def check(self):
        if not os.path.samestat(self._identity, self._destination()):
            raise ValueError("Zielordner der Diagnoseaufzeichnung ausgetauscht.")

    def prepare(self):
        """Dateisystem erst nach Bestätigung, aber vor dem ersten Buszugriff prüfen."""
        self.check()
        if not hasattr(os, "O_TMPFILE") or os.link not in os.supports_follow_symlinks:
            raise ValueError("Export erfordert O_TMPFILE und Hardlinks über procfs.")
        with _directory(self.directory) as dest:
            if not os.path.samestat(self._identity, os.fstat(dest)):
                raise ValueError("Zielordner der Diagnoseaufzeichnung ausgetauscht.")
            try:
                fd = os.open(".", os.O_TMPFILE | os.O_RDWR, 0o600, dir_fd=dest)
            except OSError as exc:
                raise ValueError("Unbenannte Datei im Zielordner nicht möglich (O_TMPFILE).") from exc
            os.close(fd)

    def begin(self):
        start = monotonic_ns()
        if type(start) is not int or start < 0:
            raise ValueError("Ungültige Diagnosezeit.")
        elapsed = (start - self._rounds[0][0]) // 1_000_000 if self._rounds else 0
        if self._rounds and not 1 <= elapsed <= 86_400_000:
            raise ValueError("Abstand der Diagnoserunden nicht in Millisekunden darstellbar.")
        self._rounds.append((start, elapsed, []))

    def observe(self, address, du):
        self._rounds[-1][2].append((address, du))

    def encode(self, plan, rows):
        invalid = "Aufzeichnung und vollständiger Typabgleich stimmen nicht überein."
        if len(self._rounds) != 2 or len(rows) != len(plan.stations):
            raise ValueError(invalid)
        lines = ["SENTINEL-DP-DIAG 1", "; AT = Rundenstart in ms seit Beginn der ersten Diagnoserunde"]
        remaining = 16384
        for index, (_, ms, samples) in enumerate(self._rounds):
            if len(samples) != len(rows):
                raise ValueError(invalid)
            lines.append(f"AT {ms}")
            for (address, du), row, (target, layout) in zip(samples, rows, plan.stations):
                if (address != target or row.address != target or row.expected != layout.ident
                        or len(row.seen) != 2):
                    raise ValueError(invalid)
                value = row.seen[index]
                if du is None and value is None:
                    lines.append(f"{address} TIMEOUT")
                    continue
                if du is None or value is None or standard(du[:6], plan.master) != value:
                    raise ValueError(invalid)
                remaining -= self._blocks(du)
                if remaining < 0:
                    raise ValueError("Mehr als 16384 Einzelmeldungen. Kein Diagnoseexport.")
                lines.append(f"{address} RX {du.hex(' ').upper()}")
        # Höchstens 64 Antworten mit je 244 Nutzbytes, deutlich unter 256 KiB.
        return ("\n".join(lines) + "\n").encode("ascii")

    def publish(self, data):
        self.check()
        _export_new(self.directory, self.name, data, before_link=self.check)
