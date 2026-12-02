"""Reiner SPS-Simulator; der Aufrufer synchronisiert Zugriffe extern."""

import re
from time import perf_counter


_ADDRESSES = (5, 6)
_BITS = 16
_START_PROGRAM = "S5.Q0 := S5.I0;"
_TOKEN = re.compile(r":=|[A-Za-z0-9_]+|\S")


class _Parser:
    """Programm := { Q-Referenz ':=' ['NOT'] (I-Referenz | BOOL) ';' }."""

    def __init__(self, source):
        self.source = source
        self.tokens = iter(_TOKEN.finditer(source))
        self.advance()

    def advance(self):
        match = next(self.tokens, None)
        self.token = match.group().upper() if match else None
        self.offset = match.start() if match else len(self.source)

    def error(self, expected):
        line = self.source.count("\n", 0, self.offset) + 1
        column = self.offset - self.source.rfind("\n", 0, self.offset)
        found = "Programmende" if self.token is None else repr(self.token)
        raise ValueError(f"Zeile {line}, Spalte {column}: {expected}; gefunden: {found}")

    def accept(self, token):
        if self.token != token:
            return False
        self.advance()
        return True

    def expect(self, token):
        if not self.accept(token):
            self.error(f"{token!r} erwartet")

    def reference(self, port):
        if self.token not in ("S5", "S6"):
            self.error("Station S5 oder S6 erwartet")
        address = int(self.token[1:])
        self.advance()
        self.expect(".")
        match = re.fullmatch(rf"{port}([0-9]{{1,2}})", self.token or "")
        if match is None or int(match[1]) >= _BITS:
            self.error(f"{port}0 bis {port}15 erwartet")
        mask = 1 << int(match[1])
        self.advance()
        return address, mask

    def compile(self):
        instructions = []
        while self.token is not None:
            target, mask = self.reference("Q")
            self.expect(":=")
            negated = self.accept("NOT")
            if self.token in ("TRUE", "FALSE"):
                operand = self.token == "TRUE"
                self.advance()
            else:
                operand = self.reference("I")
            self.expect(";")
            instructions.append((target, mask, negated, operand))
        return instructions


class Runtime:
    """Zwei Stationen mit je 16 Bits. Leere Programme schalten nichts.

    ST-Schlüsselwörter sind unabhängig von der Groß-/Kleinschreibung.
    Bei mehreren Zuweisungen an denselben Ausgang gewinnt die letzte.
    """

    def __init__(self):
        self._mode = "STOP"
        self._cycle_ms = 0.0
        self._inputs = dict.fromkeys(_ADDRESSES, 0)
        self._outputs = dict.fromkeys(_ADDRESSES, 0)
        self.set_program(_START_PROGRAM)

    def tick(self):
        """Führt einen Zyklus aus und misst seine Ausführungszeit in ms."""
        start = perf_counter()
        outputs = dict.fromkeys(_ADDRESSES, 0)
        if self._mode == "RUN":
            for target, mask, negated, operand in self._instructions:
                if isinstance(operand, tuple):
                    address, input_mask = operand
                    value = bool(self._inputs[address] & input_mask)
                else:
                    value = operand
                if value != negated:
                    outputs[target] |= mask
                else:
                    outputs[target] &= ~mask
        self._outputs = outputs
        self._cycle_ms = (perf_counter() - start) * 1000

    def state(self):
        """Liefert eine vom Simulator unabhängige Momentaufnahme."""
        return {
            "mode": self._mode,
            "cycle_ms": self._cycle_ms,
            "program": self._program,
            "stations": [
                {"address": address, "inputs": self._inputs[address],
                 "outputs": self._outputs[address]}
                for address in _ADDRESSES
            ],
        }

    def set_mode(self, mode):
        if not isinstance(mode, str) or mode not in ("RUN", "STOP"):
            raise ValueError("Modus muss RUN oder STOP sein")
        self._mode = mode
        if mode == "STOP":
            self._outputs = dict.fromkeys(_ADDRESSES, 0)

    def set_input(self, address, bit, value):
        if type(address) is not int or address not in _ADDRESSES:
            raise ValueError("Stationsadresse muss 5 oder 6 sein (int)")
        if type(bit) is not int or not 0 <= bit < _BITS:
            raise ValueError("Eingangsbit muss zwischen 0 und 15 liegen (int)")
        if type(value) is not bool:
            raise ValueError("Eingangswert muss bool sein")
        mask = 1 << bit
        if value:
            self._inputs[address] |= mask
        else:
            self._inputs[address] &= ~mask

    def set_program(self, text):
        if self._mode != "STOP":
            raise ValueError("Programmänderungen sind nur in STOP erlaubt")
        if not isinstance(text, str):
            raise ValueError("Programm muss Text sein (str)")
        instructions = _Parser(text).compile()
        self._program = text
        self._instructions = instructions
