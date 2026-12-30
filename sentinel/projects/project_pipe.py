"""Einmaliger, begrenzter Projekttransport über eine anonyme Linux-Pipe."""

from contextlib import contextmanager
import errno
import fcntl
import os
import select
import stat
from time import monotonic_ns

from .project_store import MAX_FILE_BYTES


_END = b"\0OK\n"
_TIMEOUT_NS = 5_000_000_000


@contextmanager
def _private_pipe(source, mode):
    pinned = fcntl.fcntl(source, fcntl.F_DUPFD_CLOEXEC, 3)
    try:
        info = os.fstat(pinned)
        path = f"/proc/self/fd/{pinned}"
        flags = fcntl.fcntl(pinned, fcntl.F_GETFL)
        if (not stat.S_ISFIFO(info.st_mode)
                or flags & (os.O_ACCMODE | os.O_PATH | os.O_DIRECT) != mode
                or os.readlink(path) != f"pipe:[{info.st_ino}]"):
            raise ValueError("Anonyme Linux-Pipe in der geforderten Zugriffsrichtung nötig.")
        for standard in (0, 1, 2):
            if standard == source:
                continue
            try:
                other = os.fstat(standard)
            except OSError as exc:
                if exc.errno != errno.EBADF:
                    raise
                continue
            if os.path.samestat(info, other):
                raise ValueError("Projektpipe darf keinen weiteren Standardkanal belegen.")
        # dup fixiert den Endpunkt; erst das erneute Öffnen trennt die Statusflags.
        fd = os.open(path, mode | os.O_NONBLOCK | os.O_CLOEXEC)
        try:
            if not os.path.samestat(info, os.fstat(fd)) or os.get_blocking(fd):
                raise OSError("Unabhängige Projektpipe nicht bestätigt.")
            yield fd
        finally:
            os.close(fd)
    finally:
        os.close(pinned)


def _deadline():
    last = monotonic_ns()
    if type(last) is not int or last < 0:
        raise ValueError("Ungültige Startzeit der Projektpipe.")
    end = last + _TIMEOUT_NS

    def remaining_ms():
        nonlocal last
        now = monotonic_ns()
        if type(now) is not int or now < last:
            raise ValueError("Ungültige oder rückläufige Uhr der Projektpipe.")
        last = now
        remaining = end - now
        if remaining <= 0:
            raise TimeoutError(errno.ETIMEDOUT, "Zeitlimit der Projektpipe überschritten.")
        return (remaining + 999_999) // 1_000_000

    return remaining_ms


def send(data):
    """Schreibe Projektbytes und Abschlussmarkierung an fd 1, ohne fd 1 zu schließen."""
    if type(data) is not bytes or not 1 <= len(data) <= MAX_FILE_BYTES:
        raise ValueError("Ungültige Projektdaten oder Projektgröße.")
    remaining_ms = _deadline()
    with _private_pipe(1, os.O_WRONLY) as fd:
        poll = select.poll()
        poll.register(fd, select.POLLOUT)
        # Erst nach der letzten Nutzdatenoperation die Frist erneut prüfen
        # und den Abschluss separat freigeben.
        for part in (data, _END):
            pending = memoryview(part)
            while pending:
                remaining_ms()
                try:
                    written = os.write(fd, pending)
                except BlockingIOError:
                    poll.poll(remaining_ms())
                    continue
                if not written:
                    raise OSError("Kein Schreibfortschritt auf der Projektpipe.")
                pending = pending[written:]
        remaining_ms()


def receive(fd, size) -> bytes:
    """Lies genau size Projektbytes, Abschlussmarkierung und EOF von fd."""
    if type(fd) is not int or not 3 <= fd <= 0x7fff_ffff:
        raise ValueError("Ungültiger Empfangsdeskriptor.")
    if type(size) is not int or not 1 <= size <= MAX_FILE_BYTES:
        raise ValueError("Ungültige Projektgröße.")
    remaining_ms = _deadline()
    expected = size + len(_END)
    frame = bytearray()
    with _private_pipe(fd, os.O_RDONLY) as private:
        poll = select.poll()
        poll.register(private, select.POLLIN)
        while True:
            remaining_ms()
            try:
                chunk = os.read(private, expected + 1 - len(frame))
            except BlockingIOError:
                poll.poll(remaining_ms())
                continue
            if not chunk:
                remaining_ms()
                if len(frame) != expected or frame[size:] != _END:
                    raise ValueError("Projektframe unvollständig oder ohne gültigen Abschluss.")
                return bytes(frame[:size])
            frame.extend(chunk)
            if len(frame) > expected:
                raise ValueError("Projektpipe enthält überzählige Bytes.")
