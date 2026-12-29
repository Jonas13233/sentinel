"""Versioned project files. Persist code and mapping, never live IO or RUN."""
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from runtime import Runtime, ValidationError

MAX_FILE_BYTES = 65536
_V1_FIELDS = {"program", "addresses"}
_V2_FIELDS = _V1_FIELDS | {"symbols"}
_GRAPH_FIELDS = _V2_FIELDS | {"graph"}
_GRAPH_LANGUAGES = {3: "KOP", 4: "FUP", 5: "SFC"}
_GRAPH_VERSIONS = {language: version for version, language in _GRAPH_LANGUAGES.items()}


def canonical_json(data):
    """Einheitliche UTF-8-Darstellung für Zielvergleich und STOP-Konsole."""
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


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


def _pair_values(obj, key):
    if isinstance(obj, _ObjectPairs):
        return [value for field, value in obj if field == key]
    return []


def _graph_entry_id(graphs, group, index):
    entries = _pair_values(graphs[0], group) if len(graphs) == 1 else []
    if len(entries) == 1 and type(entries[0]) is list and index < len(entries[0]):
        ids = _pair_values(entries[0][index], "id")
        if ids and all(type(value) is int and 1 <= value <= 65535 and value == ids[0] for value in ids):
            return ids[0]
    return None


def _fup_duplicate_error(graphs, rest, key):
    where = "FUP-Graph"
    if len(rest) >= 2 and type(rest[1]) is int:
        group, index = rest[:2]
        if group == "nodes":
            node_id = _graph_entry_id(graphs, group, index)
            where = f"Block {node_id}" if node_id is not None else f"Block an Position {index + 1}"
        elif group == "wires":
            where = f"Leitung {index + 1}"
    field = f" ({key})" if key in {"language", "nodes", "wires", "id", "type", "x", "y", "operand", "from", "to", "pin"} else ""
    return ValidationError(f"{where}: Doppelter JSON-Schlüssel{field}.", "graph")


def _sfc_duplicate_error(graphs, rest, key):
    where = "SFC-Graph"
    if len(rest) >= 2 and type(rest[1]) is int:
        group, index = rest[:2]
        if group == "steps":
            step_id = _graph_entry_id(graphs, group, index)
            where = f"Schritt {step_id}" if step_id is not None else f"Schritt an Position {index + 1}"
        elif group == "transitions":
            where = f"Transition {index + 1}"
    fields = {"language", "steps", "transitions", "id", "name", "x", "y", "initial",
              "action", "from", "to", "operand", "negated"}
    field = f" ({key})" if key in fields else ""
    return ValidationError(f"{where}: Doppelter JSON-Schlüssel{field}.", "graph")


def _graph_duplicate_error(pairs, path, key):
    rest = path[1:]
    graphs = _pair_values(pairs, "graph")
    if (rest[:1] in (("steps",), ("transitions",))
            or any("SFC" in _pair_values(graph, "language") for graph in graphs)
            or any(type(version) is int and version == 5 for version in _pair_values(pairs, "version"))):
        return _sfc_duplicate_error(graphs, rest, key)
    if rest[:1] in (("nodes",), ("wires",)) or any("FUP" in _pair_values(graph, "language") for graph in graphs):
        return _fup_duplicate_error(graphs, rest, key)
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
            raise _graph_duplicate_error(pairs, *graph_duplicate) from exc
        raise


def project_of(runtime):
    state = runtime.state()
    project = {"program": state["program"], "addresses": [s["address"] for s in state["stations"]]}
    if "symbols" in state:
        project["symbols"] = state["symbols"]
    if "graph" in state:
        project["graph"] = state["graph"]
    return project


def _graph_language(project):
    graph = project.get("graph")
    return graph.get("language") if isinstance(graph, dict) else None


def build_runtime(project):
    has_graph = isinstance(project, dict) and "graph" in project
    if has_graph:
        language = _graph_language(project)
        if language not in _GRAPH_LANGUAGES.values():
            language = "KOP"
        if set(project) != _GRAPH_FIELDS:
            raise ValidationError(f"{language}-Projekt benötigt genau addresses, symbols, program und graph.", "graph")
        if project["program"] != "":
            raise ValidationError(f"{language}-Projekt benötigt einen leeren program-Text, ohne ST-Quelltext.", "graph")
    elif not isinstance(project, dict) or set(project) not in (_V1_FIELDS, _V2_FIELDS):
        raise ValidationError("Projekt benötigt addresses und program.", "project")
    if not isinstance(project["addresses"], list):
        raise ValidationError("Ungültige Stationsliste oder Programm.", "addresses")
    if not isinstance(project["program"], str):
        raise ValidationError("Ungültige Stationsliste oder Programm.", "program")
    addresses = tuple(project["addresses"])
    if has_graph:
        return Runtime.from_graph(addresses=addresses, graph=project["graph"], symbols=project["symbols"])
    runtime = Runtime(addresses=addresses)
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
    return decode_project(raw)


def decode_project(raw: bytes) -> Runtime:
    """Validate complete project bytes and build a runtime without file access."""
    if len(raw) > MAX_FILE_BYTES:
        raise ValueError("Projektdatei zu groß.")
    data = parse_project_json(raw.decode("utf-8"), graph_diagnostics=True)
    if not isinstance(data, dict) or type(data.get("version")) is not int or data["version"] not in (1, 2, *_GRAPH_LANGUAGES):
        raise ValueError("Unbekannte Projektversion.")
    version = data.pop("version")
    if version == 1 and set(data) != _V1_FIELDS:
        raise ValueError("Projekt benötigt addresses und program.")
    if version == 2 and (set(data) != _V2_FIELDS or data["symbols"] == []):
        raise ValueError("Projektversion 2 benötigt addresses, program und nichtleere symbols.")
    if version in _GRAPH_LANGUAGES:
        if set(data) != _GRAPH_FIELDS:
            raise ValidationError(f"Projektversion {version} benötigt genau addresses, symbols, program und graph.", "graph")
        language = _GRAPH_LANGUAGES[version]
        if _graph_language(data) != language:
            raise ValidationError(f"Projektversion {version} benötigt graph.language {language}.", "graph")
    return build_runtime(data)


def _encode_project(runtime):
    project = project_of(runtime)
    if "graph" in project:
        # Reserve the full byte limit for compact JSON, including at the boundary.
        version, layout, suffix = _GRAPH_VERSIONS[project["graph"]["language"]], {"separators": (",", ":")}, ""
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
