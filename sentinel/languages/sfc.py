"""Validiert eine Simulator-Schrittkette und kompiliert sie für den SPS-Scan."""

from __future__ import annotations

import re
from collections.abc import Mapping
from types import MappingProxyType
from typing import NamedTuple

from sentinel.languages.kop import GraphError, resolve_operand


_MAX_STEPS = 32
_MAX_TRANSITIONS = 64
_MAX_ID = 65535
_GRID_MAX = 15
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,31}")
_STEP_FIELDS = {"id", "name", "x", "y", "initial", "action"}
_TRANSITION_FIELDS = {"from", "to", "operand", "negated"}
_Signal = tuple[int, int]
_Transition = tuple[int, _Signal, bool]  # Ziel, aufgelöster Eingang, Negation


class StepTable(NamedTuple):
    """Statische SFC-Kandidaten; auch als gewöhnlicher Auswerter verwendbar."""

    rows: dict[int, tuple[int, int, int, int, dict[int, int]]]

    def __call__(self, active, inputs):
        address, bit, low, high, outputs = self.rows[active]
        return outputs.copy(), high if inputs[address] & bit else low


class _ScanPlan(NamedTuple):
    initial: int
    steps: Mapping[int, tuple[_Signal | None, tuple[_Transition, ...]]]


def _require_fields(value, fields, location, message):
    if (type(value) is not dict or len(value) != len(fields)
            or any(type(key) is not str for key in value) or value.keys() != fields):
        raise GraphError(f"{location}: {message}")


def _read_int(value, field, minimum, maximum, location):
    if type(value) is not int or not minimum <= value <= maximum:
        raise GraphError(f"{location}: {field} muss eine Ganzzahl von {minimum} bis {maximum} sein.")
    return value


def _read_bool(value, field, location):
    if type(value) is not bool:
        raise GraphError(f"{location}: {field} muss ein boolescher Wert sein (true oder false).")
    return value


def compile_graph(graph, addresses, symbols):
    """Liefert eine unveränderliche Graphkopie und den Plan für den Einzelschritt-Scan."""
    _require_fields(graph, {"language", "steps", "transitions"}, "SFC-Graph",
                    "Genau language, steps und transitions erforderlich.")
    if type(graph["language"]) is not str or graph["language"] != "SFC":
        raise GraphError("SFC-Graph: language muss SFC sein.")
    raw_steps, raw_transitions = graph["steps"], graph["transitions"]
    if type(raw_steps) is not list or not 1 <= len(raw_steps) <= _MAX_STEPS:
        raise GraphError(f"SFC-Graph: 1 bis {_MAX_STEPS} Schritte als Liste erforderlich.")
    if type(raw_transitions) is not list or len(raw_transitions) > _MAX_TRANSITIONS:
        raise GraphError(f"SFC-Graph: 0 bis {_MAX_TRANSITIONS} Transitionen als Liste erforderlich.")

    addresses = frozenset(addresses)
    aliases = {name.upper(): (address, port, bit) for name, address, port, bit in symbols}
    steps, actions, cells, names = [], {}, {}, {}
    initial = None
    for number, step in enumerate(raw_steps, 1):
        location = f"Schritt an Position {number}"
        _require_fields(step, _STEP_FIELDS, location, "Genau id, name, x, y, initial und action erforderlich.")
        step_id = _read_int(step["id"], "id", 1, _MAX_ID, location)
        location = f"Schritt {step_id}"
        if step_id in actions:
            raise GraphError(f"{location}: Doppelte Schritt-ID an Position {number}.")
        name = step["name"]
        if type(name) is not str or not _NAME.fullmatch(name):
            raise GraphError(f"{location}: name muss dem Muster [A-Za-z_][A-Za-z0-9_]{{0,31}} entsprechen.")
        key = name.upper()
        if key in names:
            raise GraphError(f"{location}: Name ist bereits durch Schritt {names[key]} belegt.")
        names[key] = step_id
        x = _read_int(step["x"], "x", 0, _GRID_MAX, location)
        y = _read_int(step["y"], "y", 0, _GRID_MAX, location)
        if (x, y) in cells:
            raise GraphError(f"{location}: Rasterzelle ({x}, {y}) ist schon durch Schritt {cells[x, y]} belegt.")
        cells[x, y] = step_id
        is_initial = _read_bool(step["initial"], "initial", location)
        if is_initial:
            if initial is not None:
                raise GraphError(f"{location}: Genau ein Initialschritt erforderlich; Schritt {initial} ist bereits initial.")
            initial = step_id
        action = step["action"]
        actions[step_id] = (None if action is None else
                            resolve_operand(action, "Q", addresses, aliases, f"{location}, Aktion"))
        steps.append((step_id, name, x, y, is_initial, action))
    if initial is None:
        raise GraphError("SFC-Graph: Genau ein Initialschritt erforderlich.")

    outgoing = {step_id: [] for step_id in actions}
    transitions, edges = [], set()
    for number, transition in enumerate(raw_transitions, 1):
        location = f"Transition {number}"
        _require_fields(transition, _TRANSITION_FIELDS, location, "Genau from, to, operand und negated erforderlich.")
        source = _read_int(transition["from"], "from", 1, _MAX_ID, location)
        target = _read_int(transition["to"], "to", 1, _MAX_ID, location)
        if source not in outgoing:
            raise GraphError(f"{location}: Quellschritt {source} ist unbekannt.")
        if target not in outgoing:
            raise GraphError(f"{location}: Zielschritt {target} ist unbekannt.")
        if source == target:
            raise GraphError(f"{location}: Selbstübergang für Schritt {source} ist nicht erlaubt.")
        if (source, target) in edges:
            raise GraphError(f"{location}: Doppeltes Kantenpaar ({source}, {target}).")
        branches = outgoing[source]
        if len(branches) == 2:
            raise GraphError(f"{location}: Schritt {source} darf höchstens zwei ausgehende Transitionen haben.")
        operand = transition["operand"]
        negated = _read_bool(transition["negated"], "negated", location)
        signal = resolve_operand(operand, "I", addresses, aliases, location)
        if branches:
            _, first_signal, first_negated = branches[0]
            if signal != first_signal or negated == first_negated:
                raise GraphError(f"{location}: Die Zweige von Schritt {source} müssen komplementäre "
                                 "Bedingungen auf demselben Eingang haben.")
        edges.add((source, target))
        branches.append((target, signal, negated))
        transitions.append((source, target, operand, negated))

    reached, pending = {initial}, [initial]
    while pending:
        for target, _, _ in outgoing[pending.pop()]:
            if target not in reached:
                reached.add(target)
                pending.append(target)
    for step_id in actions:
        if step_id not in reached:
            raise GraphError(f"Schritt {step_id}: Vom Initialschritt {initial} nicht erreichbar.")

    plan = _ScanPlan(initial, MappingProxyType({
        step_id: (action, tuple(outgoing[step_id])) for step_id, action in actions.items()
    }))
    return (tuple(steps), tuple(transitions)), plan


def graph_state(snapshot):
    """Erzeugt eine unabhängige JSON-Kopie in ursprünglicher Listenreihenfolge."""
    steps, transitions = snapshot
    return {"language": "SFC", "steps": [
        {"id": step_id, "name": name, "x": x, "y": y, "initial": initial, "action": action}
        for step_id, name, x, y, initial, action in steps
    ], "transitions": [
        {"from": source, "to": target, "operand": operand, "negated": negated}
        for source, target, operand, negated in transitions
    ]}


def scan_plan(plan, active, inputs, outputs):
    """Schreibt die Aktion ins frische lokale Abbild und liefert den nächsten Schritt."""
    action, transitions = plan.steps[active]
    if action is not None:
        address, mask = action
        outputs[address] |= mask
    # Maximal zwei Bedingungen, die bei zwei Kanten nie beide wahr sein können.
    for target, (address, mask), negated in transitions:
        if bool(inputs[address] & mask) != negated:
            return target
    return active
