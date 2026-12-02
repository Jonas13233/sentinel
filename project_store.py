"""Versioned project files. Persist code and mapping, never live IO or RUN."""
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from runtime import Runtime

MAX_FILE_BYTES = 65536


def project_of(runtime):
    state = runtime.state()
    return {"program": state["program"], "addresses": [s["address"] for s in state["stations"]]}


def build_runtime(project):
    if not isinstance(project, dict) or set(project) != {"program", "addresses"}:
        raise ValueError("Projekt benötigt addresses und program.")
    if not isinstance(project["addresses"], list) or not isinstance(project["program"], str):
        raise ValueError("Ungültige Stationsliste oder Programm.")
    runtime = Runtime(addresses=tuple(project["addresses"]))
    runtime.set_program(project["program"].replace("\r\n", "\n").replace("\r", "\n"))
    return runtime


def load_project(path):
    if not path or not path.exists():
        return Runtime()
    if path.stat().st_size > MAX_FILE_BYTES:
        raise ValueError("Projektdatei zu groß.")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or type(data.get("version")) is not int or data.pop("version") != 1:
        raise ValueError("Unbekannte Projektversion.")
    return build_runtime(data)


def save_project(path, runtime):
    data = {"version": 1, **project_of(runtime)}
    encoded = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    if len(encoded) > MAX_FILE_BYTES:
        raise ValueError("Projektdatei überschreitet 64 KiB.")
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
