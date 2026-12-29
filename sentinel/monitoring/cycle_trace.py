"""Private Taktspur eines direkten Originalprojekts, keine Geräte- oder RUN-Zugriffe."""

from contextlib import contextmanager
from hashlib import sha256
import os
from pathlib import Path
import stat

from project_versions import _directory, _export_new
from sentinel.projects.project_store import canonical_json


NAME = "speicher.taktspur"


@contextmanager
def target(directory):
    """Ziel vor dem ersten Bild prüfen und den Ordner bis zur Veröffentlichung halten."""
    path = Path(directory).absolute()
    with _directory(path) as fd:
        info = os.fstat(fd)
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise ValueError("Eigener privater Zielordner mit Modus 0700 erforderlich.")
        try:
            os.stat(NAME, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise ValueError(f"{NAME} existiert bereits; nichts wurde ersetzt.")

        def publish(data, check):
            _export_new(path, NAME, data, expected_dir=fd, before_link=check)
            return f"Taktspur gespeichert: {NAME} · SHA-256 {sha256(data).hexdigest()}"

        yield publish


def encode(scan, period, count, samples):
    """Nur bestätigte RUN-Bilder. STOP ist kein zusätzlicher Scan mit erfundener Zeit."""
    addresses = scan.plan.addresses
    first = samples[0][0]
    rows = [dict(start_ns=stamp - first, iw=[inputs[a] for a in addresses],
                 qw=[outputs[a] for a in addresses]) for stamp, inputs, outputs in samples]
    if scan.steps is not None:
        for row, (active, following) in zip(rows, scan.steps):
            row.update(executed=active, following=following)
    return canonical_json(dict(format="sentinel-memory-trace", version=1, language=scan.language,
                               project_sha256=scan.digest, addresses=addresses, period_ns=period,
                               planned=count, samples=rows, stop_qw=[0] * len(addresses)))
