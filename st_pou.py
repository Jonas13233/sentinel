"""Unveränderliche IR und statische Kostenanalyse eigener BOOL-Bausteine."""

from __future__ import annotations

from dataclasses import dataclass


MAX_DEFINITIONS = 32
MAX_FUNCTION_DEPTH = 8
MAX_FRAME_SLOTS = 256


@dataclass(frozen=True)
class FrameRef:
    slot: int


@dataclass(frozen=True)
class FunctionCall:
    name: str
    # Die Argumentausdrücke stehen unmittelbar davor im Postfixprogramm, in Quellreihenfolge.
    argument_slots: tuple[int, ...]
    at: tuple[int, str]


@dataclass(frozen=True)
class Definition:
    block: bool
    initial: tuple[bool, ...]
    outputs: tuple[tuple[str, int], ...]
    body: tuple[tuple[int, tuple], ...]
    at: tuple[int, str]


class Budget:
    """Exakte strukturelle Kosten bis zur Sättigung, ohne Aufrufbäume zu expandieren.

    Jede Anweisung und jeder Postfixschritt zählt. Hinzu kommen bei Aufrufen
    Framekopien pro Zelle, Pinbindungen und bei Funktionen ein Ergebnisschritt.
    Bei FBs zählen Kopie und Rückgabe des Frames sowie der übliche FB-Grundaufwand.
    Nur vom Hauptprogramm aufgerufene Definitionen belasten den Scan; die
    Zyklen- und Tiefenprüfung umfasst auch unbenutzte Definitionen.
    """

    def __init__(self, definitions, limit, error):
        self._definitions = definitions
        self._saturation = limit + 1
        self._error = error
        self._summaries = {}
        self._visiting = set()
        for name, definition in definitions.items():
            self._body(name, definition.at)

    def _body(self, name, at):
        if name in self._summaries:
            return self._summaries[name]
        if name in self._visiting:
            self._error(f"Rekursive Funktion {name} ist nicht erlaubt", at=at)
        self._visiting.add(name)
        definition = self._definitions[name]
        cost = depth = 0
        for _, steps in definition.body:
            expr_cost, expr_depth = self._expression(steps)
            cost = min(self._saturation, cost + 1 + expr_cost)
            depth = max(depth, expr_depth)
        if not definition.block:
            self._check_depth(depth + 1, definition.at)
        self._visiting.remove(name)
        self._summaries[name] = cost, depth
        return cost, depth

    def _check_depth(self, depth, at):
        if depth > MAX_FUNCTION_DEPTH:
            self._error(f"Höchstens {MAX_FUNCTION_DEPTH} Funktionsebenen erlaubt", at=at)

    def _expression(self, steps):
        cost = len(steps)
        depths = []
        for step in steps:
            if isinstance(step, FunctionCall):
                argc = len(step.argument_slots)
                arg_depth = 0
                if argc:
                    arg_depth = max(depths[-argc:])
                    del depths[-argc:]
                body_cost, body_depth = self._body(step.name, step.at)
                frame_slots = len(self._definitions[step.name].initial)
                cost = min(self._saturation, cost + body_cost + frame_slots + argc + 1)
                # Als Verschachtelung zählen auch Funktionen in Argumenten eines Aufrufs.
                depth = 1 + max(body_depth, arg_depth)
                self._check_depth(depth, step.at)
                depths.append(depth)
            elif isinstance(step, str):
                if step != "NOT":
                    right = depths.pop()
                    depths[-1] = max(depths[-1], right)
            else:
                depths.append(0)
        return cost, depths[0]

    def expression_cost(self, steps):
        return self._expression(steps)[0]

    def block_cost(self, kind, pins, base):
        body_cost, _ = self._summaries[kind]
        frame_slots = len(self._definitions[kind].initial)
        return base + body_cost + 2 * frame_slots + len(pins) + sum(
            self.expression_cost(steps) for _, steps in pins
        )
