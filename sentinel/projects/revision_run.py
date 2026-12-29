"""Einzelrevision mit einer vollständigen V2-Laufzeile verbinden, ohne Dateizugriff."""

from hashlib import sha256
import re
from typing import NamedTuple

from sentinel.projects.project_store import canonical_json


def _digest(data):
    return sha256(data).hexdigest()


def valid_revision(language, expected):
    return language in ("V2", "KOP", "FUP") and re.fullmatch("[0-9a-f]{64}", expected) is not None


def check_revision_hash(revision, expected):
    if _digest(revision.raw) != expected:
        raise ValueError("Revisionsdatei SHA-256 weicht vom Sollwert ab.")


class RevisionBinding(NamedTuple):
    language: str
    number: int
    revision: str
    project: str
    channels: str
    target: str

    @classmethod
    def read_files(cls, revision, language, expected):
        """Bindung und alle drei Originale aus derselben geprüften Revisionskopie."""
        check_revision_hash(revision, expected)
        _, files = revision.unpack(language)
        return cls(language, revision.number, expected, *map(_digest, files)), files

    @classmethod
    def read(cls, revision, language, expected):
        binding, files = cls.read_files(revision, language, expected)
        return binding, files[2]

    @classmethod
    def select(cls, job, expected, scan):
        from sentinel.projects.profile_console import _PackageJob

        if not isinstance(job, _PackageJob) or job.package.revision is None:
            raise ValueError("Revisionsbeleg erfordert eine einzeln übernommene Paketrevision.")
        binding, _ = cls.read(job.package.revision, job.package.language, expected)
        binding.confirm(job, job.installation, scan)
        return binding

    def confirm(self, job, installation, scan):
        # Auch beim Abschluss nur gegen die übernommenen Bytes prüfen. Keine
        # Pfadauflösung, Neuübersetzung oder weitere Rechenrunde am Bus.
        p = job.package
        if (job.installation != installation or p.language != self.language or p.revision is None
                or p.revision.number != self.number or _digest(p.revision.raw) != self.revision
                or _digest(p.project) != self.project or _digest(p.channels) != self.channels
                or _digest(p.profile) != self.target or canonical_json(scan.document()) != p.profile):
            raise ValueError("Revisionsbindung des RAM-Stands oder Scans nicht bestätigt.")

    def describe(self):
        return (f"{self.language} · Revision {self.number:04d} · Revisionsdatei SHA-256: {self.revision}\n"
                f"Projekt SHA-256: {self.project} · Kanaldatei SHA-256: {self.channels}")

    def line(self, receipt):
        # Die vollständige Laufzeile einschließlich der Rundenprüfsumme binden.
        prefix = (f"SENTINEL-REVISIONSLAUF 1 {self.language} {self.number:04d} "
                  f"{self.revision} {self.project} {self.channels}")
        return prefix + " " + _digest((prefix + "\n" + receipt).encode("ascii"))
