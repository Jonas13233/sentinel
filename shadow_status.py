"""Freiwilliger Einwegkanal für Zwischenstände des begrenzten Nullversuchs (Linux)."""

import argparse
import fcntl
from hashlib import sha256
import os
from pathlib import Path
import re
import select
import stat
import sys
from threading import Lock
from time import monotonic_ns
from typing import NamedTuple

from sentinel.services.console_output import check_output, write_line
from dp_profile import MAX_BYTES, ProfileScan
from sentinel.projects.project_store import canonical_json
from project_versions import read_regular_file
from sentinel.profibus.shadow_service import _FRESH_NS


_ID = r"([0-9a-f]{16}) ([0-9a-f]{32}) ([0-9a-f]{64}) ([0-9a-f]{64})"
_NUMBER = r"(0|[1-9][0-9]{0,18})"
_PROFILE = "SENTINEL-MISCHBLICK 1 "
_REVISION = "SENTINEL-MISCHBLICK 2 REV "
_BODY = _ID + r" NULL" + (" " + _NUMBER) * 4
_RECORD = re.compile(_PROFILE + _BODY)
_REVISION_RECORD = re.compile(_REVISION + _BODY)
_PHASE = "Nullprüfbetrieb"
_LIMIT = 320  # Auch mit vier 19-stelligen Feldern kleiner als PIPE_BUF.


def _pipe(fd, direction):
    info = os.fstat(fd)
    flags = fcntl.fcntl(fd, fcntl.F_GETFL)
    if (not stat.S_ISFIFO(info.st_mode) or not re.fullmatch(r"pipe:\[[0-9]+\]", os.readlink(f"/proc/self/fd/{fd}"))
            or flags & os.O_ACCMODE != direction or not flags & os.O_NONBLOCK
            or flags & (os.O_PATH | os.O_DIRECT) or select.PIPE_BUF < _LIMIT):
        raise ValueError("Eigene anonyme, nichtblockierende Linux-Pipe erforderlich.")
    return info


def _time():
    now = monotonic_ns()
    if type(now) is not int or not 0 <= now < 10**19:
        raise ValueError("Ungültige Standzeit.")
    return now


class Publisher:
    """Nur die Bedienung schreibt. Der Kanal bekommt genau ein eigenes Schreibende."""

    def __init__(self, fd, identity, rounds, *, revision=None):
        if type(fd) is not int or not 3 <= fd <= 0x7fffffff:
            raise ValueError("Separater Stand-Deskriptor ab 3 erforderlich.")
        info = _pipe(fd, os.O_WRONLY)
        if any(os.path.samestat(info, os.fstat(other)) for other in (0, 1, 2)):
            raise ValueError("Standkanal darf keine Standardleitung mitbenutzen.")
        if (type(identity) is not tuple or len(identity) != 4 or not re.fullmatch(_ID, " ".join(identity))
                or type(rounds) is not int or not 1 <= rounds <= 256):
            raise ValueError("Ungültige Standbindung.")
        if revision is None:
            prefix = _PROFILE
        else:
            from sentinel.projects.revision_run import RevisionBinding

            # Nur der bytegleiche kanonische Export eines geprüften RAM-Pakets
            # darf den redundanten Dateihash durch den Archivhash ersetzen.
            if (type(revision) is not RevisionBinding or identity[2:] != (revision.target, revision.target)
                    or not re.fullmatch("[0-9a-f]{64}", revision.revision)):
                raise ValueError("Standkanal passt nicht zum Revisionsziel.")
            prefix = _REVISION
            identity = (*identity[:2], revision.revision, revision.target)
        self.prefix = prefix + " ".join(identity) + " NULL"
        self.rounds = rounds
        self.last = 0
        self.sent = self.stamp = 0
        self.fd = fd

    def close(self):
        fd, self.fd = self.fd, None
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass  # Kein Wiederholen mit eventuell schon neu belegter Nummer.

    def publish(self, progress, running):
        if self.fd is None:
            return
        try:
            snapshot = progress.current
            phase, count, stamp, _ = snapshot
            if phase != _PHASE:
                if self.last:
                    self.close()
                return
            now = _time()
            if (type(count) is not int or not 1 <= count < self.rounds or count < self.last
                    or type(stamp) is not int or not self.stamp <= stamp <= now < stamp + _FRESH_NS
                    or now < self.sent):
                self.close()
                return
            if count == self.last:
                return
            data = f"{self.prefix} {count} {self.rounds} {stamp} {now}\n".encode("ascii")
            if len(data) > _LIMIT or os.get_blocking(self.fd):
                self.close()
                return
            if not now <= _time() < stamp + _FRESH_NS or not running() or progress.current is not snapshot:
                self.close()
                return
            if os.write(self.fd, data) != len(data):
                self.close()
                return
            self.last, self.stamp, self.sent = count, stamp, now
        except (OSError, ValueError, OverflowError):
            # Keine Rückwirkung eines vollen oder abgehängten Lesekanals auf den Versuch.
            self.close()


class Observation(NamedTuple):
    run: str
    installation: str
    source: str
    target: str
    scans: int
    rounds: int
    start: int
    sent: int

    @classmethod
    def parse(cls, line, *, revision=False):
        # Nie aus der Meldung selbst auf einen schwächeren Prüfmodus wechseln.
        record = _REVISION_RECORD if revision else _RECORD
        match = record.fullmatch(line.decode("ascii"))
        if not match:
            raise ValueError("Ungültige Standmeldung.")
        fields = match.groups()
        item = cls(*fields[:4], *map(int, fields[4:]))
        if not (1 <= item.scans < item.rounds <= 256 and item.start <= item.sent < item.start + _FRESH_NS):
            raise ValueError("Ungültige Rundenzahl oder Standzeit.")
        return item


class Observer:
    """Ein Leseende pro Versuch. Kein Wiederverwenden nach EOF, Fehler oder Zeitrücksprung."""

    def __init__(self, fd, raw):
        _pipe(fd, os.O_RDONLY)
        self._revision = None
        self.source = sha256(raw).hexdigest()
        self.target = sha256(canonical_json(ProfileScan(raw).document())).hexdigest()
        self._fd = fd
        self._poll = select.poll()
        self._poll.register(fd, select.POLLIN)
        self._seen = _time()
        self._item = self._first = None
        self.ended = False

    @classmethod
    def from_revision(cls, fd, path, language, expected):
        from project_versions import PackageRevision
        from sentinel.projects.revision_run import RevisionBinding

        binding, raw = RevisionBinding.read(PackageRevision.read(path), language, expected)
        reader = cls(fd, raw)
        if reader.source != binding.target or reader.target != binding.target:
            raise ValueError("Kein kanonisches Revisionsziel.")
        reader.source = binding.revision
        reader._revision = f"Sollrevision {binding.language} {binding.number:04d}"
        return reader

    def _now(self):
        now = _time()
        if now < self._seen:
            raise ValueError("Standuhr rückläufig.")
        self._seen = now
        return now

    def _ready(self, wait_ms):
        ready = self._poll.poll(wait_ms)
        if ready and ready != [(self._fd, select.POLLIN)]:
            # Auch POLLIN | POLLHUP verwirft alle verbliebenen Bytes.
            self.ended = True
        return bool(ready)

    def _accept(self, item):
        if item.source == self.source and item.target != self.target:
            raise ValueError("Widersprüchliche Profilprüfsummen.")
        old = self._item
        if old is None:
            self._first = item.start
        if old is not None and (item[:4] != old[:4] or item.rounds != old.rounds
                                or item.start - self._first >= 10_000_000_000
                                or item.scans <= old.scans or item.start < old.start or item.sent < old.sent
                                or item.start - old.start >= (item.scans - old.scans) * _FRESH_NS):
            raise ValueError("Standfolge widersprüchlich.")
        self._item = item

    def current(self, wait_ms=0):
        """Nur frische Momentaufnahme oder None. Vor jeder Anzeige erneut prüfen."""
        if self.ended:
            return None
        try:
            if self._ready(wait_ms) and not self.ended:
                if os.get_blocking(self._fd):
                    raise ValueError("Blockierendes Leseende.")
                data = os.read(self._fd, 256 * _LIMIT)
                if not data.endswith(b"\n"):
                    raise ValueError("Unvollständige Standmeldung.")
                for line in data[:-1].split(b"\n"):
                    self._accept(Observation.parse(line, revision=self._revision is not None))
            if self.ended or self._item is None:
                return None
            item = self._item
            now = self._now()
            if now < item.sent:
                raise ValueError("Standmeldung aus der Zukunft.")
            if self._ready(0):
                return None
            # Auch während der letzten Pipe-Abfrage kann die Altersgrenze
            # verstreichen. Die Startzeit nie erneuern.
            return item if self._now() < item.start + _FRESH_NS else None
        except (ValueError, OSError):
            self.ended = True
            raise

    def describe(self, item):
        source = "gleich" if item.source == self.source else "abweichend"
        target = "gleich" if item.target == self.target else "abweichend"
        return (f"Momentaufnahme · Lauf {item.run} · RAM-Stand {item.installation} · {_PHASE} · "
                f"{item.scans}/{item.rounds} Scans · {self._revision or 'Datei'} {source} · Plan und ST {target}"
                " · kein Betriebs- oder AUS-Nachweis")


class EngineeringChannel:
    """Ein Pipe-Leser für alle lokalen Anfragen. Keine Sperre des Simulators."""

    def __init__(self, fd, path, stopping, *, revision=None):
        if type(fd) is not int or not 3 <= fd <= 0x7fffffff:
            raise ValueError("Separates Leseende ab 3 erforderlich.")
        info = _pipe(fd, os.O_RDONLY)
        if any(os.path.samestat(info, os.fstat(other)) for other in (0, 1, 2)):
            raise ValueError("Standkanal darf keine Standardleitung mitbenutzen.")
        self._lock = Lock()
        self._stopping = stopping
        self._fd = fd
        try:
            os.set_inheritable(fd, False)
            if revision is None:
                self._reader = Observer(fd, read_regular_file(path, MAX_BYTES))
            else:
                language, expected = revision
                self._reader = Observer.from_revision(fd, path, language, expected)
        except BaseException:
            self.close()
            raise

    def close(self):
        with self._lock:
            fd, self._fd = self._fd, None
            if fd is not None:
                os.close(fd)

    @property
    def reference(self):
        return self._reader.source, self._reader.target

    @property
    def revision_mode(self):
        return self._reader._revision is not None

    def matches(self, plan, revision=None):
        return (self._reader.target == plan
                and (self._reader.source if self.revision_mode else None) == revision)

    def sample(self):
        # Auch die Schlussprüfung darf nicht hinter einem zweiten Abruf warten.
        if not self._lock.acquire(blocking=False):
            return None
        try:
            if self._fd is None or self._stopping():
                return None
            reader = self._reader
            item = reader.current()
            if item is None:
                return None
            # Zeit derselben Prüfung, nach der abschließenden HUP-Abfrage.
            age = reader._seen - item.start
            if self._stopping():
                return None
            result = dict(run=item.run, phase="NULL", scans=item.scans, rounds=item.rounds, age_ns=age)
            result["same_revision" if self.revision_mode else "same_file"] = item.source == reader.source
            result["same_plan"] = item.target == reader.target
            return item, result
        except (ValueError, OSError):
            self._reader.ended = True
            return None
        finally:
            self._lock.release()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--revision", nargs=2, metavar=("SPRACHE", "SHA256"), action="append",
                        help="Nur Revisionsstand: V2, KOP oder FUP und vorab festgehaltener Sollhash")
    parser.add_argument("profile", type=Path, help="Lokales Profil oder Originalrevision; Standpipe auf stdin")
    args = parser.parse_args(argv)
    if args.revision and (len(args.revision) != 1 or args.revision[0][0] not in ("V2", "KOP", "FUP")
                          or not re.fullmatch("[0-9a-f]{64}", args.revision[0][1])):
        parser.error("--revision einmal mit V2, KOP oder FUP und 64 kleinen Hexzeichen angeben.")
    try:
        check_output(sys.stdout)
        if sys.stdin is None or sys.stdin.closed:
            raise OSError("Standpipe fehlt.")
        if args.revision:
            observer = Observer.from_revision(sys.stdin.fileno(), args.profile, *args.revision[0])
        else:
            observer = Observer(sys.stdin.fileno(), read_regular_file(args.profile, MAX_BYTES))
        last = None
        visible = False
        while not observer.ended:
            item = observer.current(50)
            if item is None:
                if visible and not observer.ended:
                    write_line(sys.stdout, "Kein frischer Zwischenstand bestätigt.")
                    visible = False
            elif item is not last:
                line = observer.describe(item)
                if observer.current() is item:
                    write_line(sys.stdout, line)
                    last = item
                    visible = True
        write_line(sys.stdout, "Standkanal beendet · kein aktueller Stand bestätigt.")
        if last is None:
            return 1
        return 0 if (last.source, last.target) == (observer.source, observer.target) else 3
    except (OSError, ValueError, KeyboardInterrupt):
        try:
            print("Standvergleich nicht bestätigt. Kein aktueller Stand.", file=sys.stderr, flush=True)
        except (OSError, ValueError):
            pass
        return 1


if __name__ == "__main__":
    sys.exit(main())
