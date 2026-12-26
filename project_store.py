"""Versioned project files. Persist code and mapping, never live IO or RUN."""
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from runtime import Runtime, ValidationError

MAX_FILE_BYTES = 65536
_V1_FIELDS = {"program", "addresses"}
_V2_FIELDS = _V1_FIELDS | {"symbols"}


def project_of(runtime):
    state = runtime.state()
    project = {"program": state["program"], "addresses": [s["address"] for s in state["stations"]]}
    if "symbols" in state:
        project["symbols"] = state["symbols"]
    return project


def build_runtime(project):
    if not isinstance(project, dict) or set(project) not in (_V1_FIELDS, _V2_FIELDS):
        raise ValidationError("Projekt benötigt addresses und program.", "project")
    if not isinstance(project["addresses"], list):
        raise ValidationError("Ungültige Stationsliste oder Programm.", "addresses")
    if not isinstance(project["program"], str):
        raise ValidationError("Ungültige Stationsliste oder Programm.", "program")
    runtime = Runtime(addresses=tuple(project["addresses"]))
    text = project["program"].replace("\r\n", "\n").replace("\r", "\n")
    runtime.set_program(text, symbols=project.get("symbols", []))
    return runtime


def load_project(path):
    if not path or not path.exists():
        return Runtime()
    if path.stat().st_size > MAX_FILE_BYTES:
        raise ValueError("Projektdatei zu groß.")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or type(data.get("version")) is not int or data["version"] not in (1, 2):
        raise ValueError("Unbekannte Projektversion.")
    version = data.pop("version")
    if version == 1 and set(data) != _V1_FIELDS:
        raise ValueError("Projekt benötigt addresses und program.")
    if version == 2 and (set(data) != _V2_FIELDS or data["symbols"] == []):
        raise ValueError("Projektversion 2 benötigt addresses, program und nichtleere symbols.")
    return build_runtime(data)


def _encode_project(runtime):
    project = project_of(runtime)
    data = {"version": 2 if "symbols" in project else 1, **project}
    try:
        encoded = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValidationError("Programm muss gültiger Unicode-Text sein.", "program") from exc
    if len(encoded) > MAX_FILE_BYTES:
        raise ValidationError("Projektdatei überschreitet 64 KiB.", "project")
    return encoded


def validate_project(project):
    """Prüft ohne Dateizugriff auch die Größe des speicherbaren Projekts."""
    _encode_project(build_runtime(project))


def save_project(path, runtime):
    encoded = _encode_project(runtime)
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = None
    try:
        with NamedTemporaryFile("wb", dir=path.parent, delete=False) as f:
            tmp = Path(f.name)
            f.write(encoded)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
