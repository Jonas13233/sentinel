"""Lokale Übergabe von V2-, KOP- und FUP-Revisionen in STOP. Kein Hardware- oder Dienstmodus."""

import argparse
from contextlib import contextmanager
from hashlib import sha256
import os
from pathlib import Path
import re
import select
import signal
import subprocess
import sys
from time import monotonic_ns

from sentinel.services.console_output import check_output, write_line
from sentinel.projects.profile_console import select_profile
from project_versions import PackageRevision, _MAX_CONTAINER, _directory, open_regular_file


_SENDER = Path(__file__).resolve().with_name("sentinel-v2-send")
_LIMIT_NS = 5_000_000_000


def _collect(child, size, started):
    """Genau eine Nachricht: die erwartete Dateilänge, EOF und bestätigtes Prozessende."""
    last = started

    def remaining():
        nonlocal last
        now = monotonic_ns()
        if type(now) is not int or now < last or now - started >= _LIMIT_NS:
            raise ValueError("Zeitgrenze des Projektempfangs verletzt.")
        last = now
        return _LIMIT_NS - (now - started)

    fd = child.stdout.fileno()
    os.set_blocking(fd, False)
    poll = select.poll()
    poll.register(fd, select.POLLIN)
    data = bytearray()
    while True:
        events = poll.poll((remaining() + 999_999) // 1_000_000)
        remaining()
        if not events:
            continue
        if events[0][1] & ~(select.POLLIN | select.POLLHUP):
            raise ValueError("Projektkanal gestört.")
        block = os.read(fd, min(65536, size + 1 - len(data)))
        if not block:
            break
        data.extend(block)
        if len(data) > size:
            raise ValueError("Zusatzdaten im Projektkanal.")
    if len(data) != size:
        raise ValueError("Projektempfang unvollständig.")
    if child.wait(timeout=remaining() / 1e9) != 0:
        raise ValueError("V2-Sender nicht erfolgreich beendet.")
    remaining()
    return bytes(data)


def _send(fd, size):
    if type(size) is not int or not 1 <= size <= _MAX_CONTAINER:
        raise ValueError("Projektübertragung nur mit 1 Byte bis 512 KiB.")
    if signal.getsignal(signal.SIGCHLD) != signal.SIG_DFL:
        raise ValueError("SIGCHLD muss für den Projektkanal auf Standard stehen.")
    started = monotonic_ns()
    if type(started) is not int or started < 0:
        raise ValueError("Ungültige Übertragungszeit.")
    try:
        # Der Sender erhält weder das Bedienterminal noch den Namen der Quelle.
        child = subprocess.Popen([str(_SENDER)], stdin=fd, stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL, close_fds=True, start_new_session=True)
    except OSError:
        raise ValueError("Lokaler V2-Sender nicht gestartet. Rust-Bau prüfen.") from None
    try:
        with child.stdout:
            return _collect(child, size, started)
    except subprocess.TimeoutExpired:
        raise ValueError("V2-Sender nicht rechtzeitig beendet.") from None
    finally:
        if child.returncode is None:
            try:
                child.kill()
                child.wait(timeout=2)
            except (OSError, subprocess.TimeoutExpired):
                raise RuntimeError("Ende des V2-Senders unklar. Sitzung beendet.") from None


@contextmanager
def checked_source(path, limit, *, before_send=None):
    """Quelle gegen Standardkanäle abgrenzen und optional ohne Versatz vorprüfen."""
    standard = [os.fstat(0), os.fstat(1)]
    if sys.stderr is not None:
        standard.append(os.fstat(2))
    with _directory(path.parent) as directory:
        with open_regular_file(path.name, limit, directory=directory) as (fd, info):
            if not info.st_size or any(os.path.samestat(info, other) for other in standard):
                kind = "Revisionsdatei" if before_send is None else "Projektdatei"
                raise ValueError(f"Separate, nicht leere {kind} erforderlich.")
            data = None
            if before_send is not None:
                data = os.pread(fd, info.st_size + 1, 0)
                if len(data) != info.st_size:
                    raise ValueError("Quelldatei nicht vollständig gelesen.")
                before_send(data)
            yield fd, info.st_size, data


def send_file(path, limit, *, before_send=None):
    """Separater lokaler Dateikanal. Ein optionaler Vorabtest liest mit pread."""
    with checked_source(path, limit, before_send=before_send) as (fd, size, _):
        return _send(fd, size)


def receive(path, digest):
    if type(digest) is not str or not re.fullmatch(r"[a-fA-F0-9]{64}", digest):
        raise ValueError("SHA-256 der Revisionsdatei mit 64 Hexzeichen angeben.")
    number = PackageRevision.file_number(path)
    raw = send_file(path, _MAX_CONTAINER)
    if sha256(raw).hexdigest() != digest.lower():
        raise ValueError("Empfang weicht von der SHA-256 der Revisionsdatei ab.")
    return PackageRevision(number, raw)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--rust-scan", action="store_true",
                        help="Rust-Kernwahl für Grafikvergleiche und manuelle Profilproben")
    args = parser.parse_args(argv)
    try:
        check_output(sys.stdout)
        backend = None
        if args.rust_scan:
            from sentinel.native.rust_scan import RustScan
            try:
                backend = RustScan()
            except ValueError as exc:
                write_line(sys.stderr, str(exc))
                return 1
        select_profile(sys.stdin, sys.stdout, receive=receive, rust_backend=backend)
        return 0
    except (OSError, ValueError, RuntimeError, KeyboardInterrupt) as exc:
        try:
            reason = str(exc) if isinstance(exc, RuntimeError) else "Bedienung oder Ausgabe unterbrochen."
            write_line(sys.stderr, "STOP-Konsole abgebrochen. " + reason)
        except (OSError, ValueError):
            pass
        return 1


if __name__ == "__main__":
    sys.exit(main())
