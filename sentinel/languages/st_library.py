"""Versionierte ST-Bibliotheken als eigenständige Simulator-Snapshots prüfen."""

import re

from sentinel.projects.project_store import validate_project
from runtime import ValidationError, _PouParser, _normalize_program_line_endings


_MAX_SOURCE_BYTES = 65536
_VERSION_PART = r"(?:0|[1-9][0-9]{0,2})"
_HEADER = re.compile(r"\(\* SENTINEL LIBRARY ([A-Za-z][A-Za-z0-9_]{0,15}) "
                     rf"({_VERSION_PART}\.{_VERSION_PART}\.{_VERSION_PART}) \*\)")


def _read_library(source):
    if not isinstance(source, str):
        raise ValidationError("Bibliotheksquelle muss Text sein.", "program")
    try:
        too_large = len(source) > _MAX_SOURCE_BYTES or len(source.encode("utf-8")) > _MAX_SOURCE_BYTES
    except UnicodeEncodeError as exc:
        raise ValidationError("Bibliotheksquelle muss gültiger UTF-8-Text sein.", "program") from exc
    if too_large:
        raise ValidationError(f"Bibliotheksquelle überschreitet {_MAX_SOURCE_BYTES} UTF-8-Bytes.", "program")
    text = _normalize_program_line_endings(source)
    header = _HEADER.fullmatch(text.partition("\n")[0])
    if header is None:
        raise ValidationError(
            "Bibliothekskopf im Format (* SENTINEL LIBRARY Name 1.0.0 *) erwartet. "
            "Der Name benötigt 1 bis 16 ASCII-Zeichen (Buchstabe zuerst, danach auch Ziffern oder _); "
            "jede Versionszahl liegt zwischen 0 und 999 ohne führende Nullen.",
            "program", line=1, column=1,
        )
    name, version = header.groups()
    suffix = "_V" + version.replace(".", "_")
    exports = _PouParser(text, (), ()).compile_library(name.upper() + "_", suffix)
    return text, name, version, exports


def _invalid(scope, error):
    return {"valid": False, "scope": scope, "diagnostics": [error.diagnostic]}


def preview_library(source, project):
    """Prüft Bibliothek und Gesamtentwurf, ohne Dateien oder das aktive Projekt anzufassen."""
    if isinstance(project, dict) and "graph" in project:
        return _invalid("project", ValidationError("ST-Bibliotheken unterstützen keine grafischen Projekte (KOP/FUP/SFC).", "graph"))
    try:
        text, name, version, exports = _read_library(source)
    except ValidationError as exc:
        return _invalid("library", exc)

    if isinstance(project, dict) and isinstance(program := project.get("program"), str):
        prefix = text if text.endswith("\n") else text + "\n"
        project = {**project, "program": prefix + _normalize_program_line_endings(program)}
    # Nicht den bisherigen ST isoliert prüfen: Er darf die neuen Exporte verwenden.
    try:
        validate_project(project)
    except ValidationError as exc:
        return _invalid("project", exc)
    return {"valid": True, "name": name, "version": version, "exports": list(exports),
            "program": project["program"]}
