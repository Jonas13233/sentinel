"""Versioned project files. Persist code and mapping, never live IO or RUN."""
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from runtime import Runtime, ValidationError

MAX_FILE_BYTES = 65536
_V1_FIELDS = {"program", "addresses"}
_V2_FIELDS = _V1_FIELDS | {"symbols"}
_V3_FIELDS = _V2_FIELDS | {"graph"}


class _DuplicateJSONKey(ValueError):
    pass


class _ObjectPairs(list):
    """Keep JSON objects distinct from arrays without collapsing duplicate keys."""


def _unique_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise _DuplicateJSONKey("Doppelter JSON-Schlüssel im Projekt oder in der Anfrage.")
        obj[key] = value
    return obj


def _reject_constant(_value):
    raise ValueError("NaN und Infinity sind in JSON nicht erlaubt.")


def _duplicate_keys(value, path=()):
    if isinstance(value, _ObjectPairs):
        seen = set()
        for key, child in value:
            if key in seen:
                yield path, key
            seen.add(key)
            yield from _duplicate_keys(child, (*path, key))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from _duplicate_keys(child, (*path, index))


def _graph_duplicate_error(path, key):
    rest = path[1:]
    location = []
    for group, label in (("rungs", "Netzwerk"), ("sections", "Abschnitt"),
                         ("branches", "Zweig"), (None, "Kontakt")):
        if group is not None:
            if rest[:1] != (group,):
                break
            rest = rest[1:]
        if not rest or type(rest[0]) is not int:
            break
        location.append(f"{label} {rest[0] + 1}")
        rest = rest[1:]
    where = ", ".join(location) or "KOP-Graph"
    field = f" ({key})" if key in {"language", "rungs", "coil", "sections", "branches", "operand", "negated"} else ""
    return ValidationError(f"{where}: Doppelter JSON-Schlüssel{field}.", "graph")


def parse_project_json(raw, *, graph_diagnostics=False):
    """Reject all duplicate fields; optionally diagnose duplicates of or within graph."""
    try:
        return json.loads(raw, object_pairs_hook=_unique_object, parse_constant=_reject_constant)
    except _DuplicateJSONKey as exc:
        if not graph_diagnostics:
            raise
        # A bottom-up object hook cannot see ancestors. Reparse only to locate
        # the duplicates, never to accept their values.
        pairs = json.loads(raw, object_pairs_hook=_ObjectPairs, parse_constant=_reject_constant)
        graph_duplicate = None
        for path, key in _duplicate_keys(pairs):
            if not path and key == "graph":
                path = (key,)
            if path[:1] != ("graph",):
                raise  # Duplicates outside the graph remain request errors.
            if graph_duplicate is None:
                graph_duplicate = path, key
        if graph_duplicate is not None:
            raise _graph_duplicate_error(*graph_duplicate) from exc
        raise


def project_of(runtime):
    state = runtime.state()
    project = {"program": state["program"], "addresses": [s["address"] for s in state["stations"]]}
    if "symbols" in state:
        project["symbols"] = state["symbols"]
    if "graph" in state:
        project["graph"] = state["graph"]
    return project


def build_runtime(project):
    kop = isinstance(project, dict) and "graph" in project
    if kop:
        if set(project) != _V3_FIELDS:
            raise ValidationError("KOP-Projekt benötigt genau addresses, symbols, program und graph.", "graph")
        if project["program"] != "":
            raise ValidationError("KOP-Projekt benötigt einen leeren program-Text, ohne ST-Quelltext.", "graph")
    elif not isinstance(project, dict) or set(project) not in (_V1_FIELDS, _V2_FIELDS):
        raise ValidationError("Projekt benötigt addresses und program.", "project")
    if not isinstance(project["addresses"], list):
        raise ValidationError("Ungültige Stationsliste oder Programm.", "addresses")
    if not isinstance(project["program"], str):
        raise ValidationError("Ungültige Stationsliste oder Programm.", "program")
    runtime = Runtime(addresses=tuple(project["addresses"]))
    if kop:
        runtime.set_graph(project["graph"], symbols=project["symbols"])
    else:
        text = project["program"].replace("\r\n", "\n").replace("\r", "\n")
        runtime.set_program(text, symbols=project.get("symbols", []))
    return runtime


def load_project(path):
    if not path or not path.exists():
        return Runtime()
    if path.stat().st_size > MAX_FILE_BYTES:
        raise ValueError("Projektdatei zu groß.")
    with path.open("rb") as file:
        raw = file.read(MAX_FILE_BYTES + 1)
    if len(raw) > MAX_FILE_BYTES:
        raise ValueError("Projektdatei zu groß.")
    data = parse_project_json(raw.decode("utf-8"))
    if not isinstance(data, dict) or type(data.get("version")) is not int or data["version"] not in (1, 2, 3):
        raise ValueError("Unbekannte Projektversion.")
    version = data.pop("version")
    if version == 1 and set(data) != _V1_FIELDS:
        raise ValueError("Projekt benötigt addresses und program.")
    if version == 2 and (set(data) != _V2_FIELDS or data["symbols"] == []):
        raise ValueError("Projektversion 2 benötigt addresses, program und nichtleere symbols.")
    if version == 3 and set(data) != _V3_FIELDS:
        raise ValidationError("Projektversion 3 benötigt genau addresses, symbols, program und graph.", "graph")
    return build_runtime(data)


def _encode_project(runtime):
    project = project_of(runtime)
    if "graph" in project:
        # Reserve the full byte limit for compact JSON, including at the boundary.
        version, layout, suffix = 3, {"separators": (",", ":")}, ""
    else:
        version, layout, suffix = (2 if "symbols" in project else 1), {"indent": 2}, "\n"
    try:
        encoded = (json.dumps({"version": version, **project}, ensure_ascii=False, **layout) + suffix).encode("utf-8")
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
