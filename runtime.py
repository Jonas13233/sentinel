"""Reiner SPS-Simulator; der Aufrufer synchronisiert Zugriffe extern."""

import re
from time import perf_counter


_ADDRESSES = (5, 6)
_BITS = 16
_MAX_PROGRAM_LENGTH = 65536
_MAX_EXPRESSION_STEPS = 256
_MAX_NESTING = 32
_TOKEN = re.compile(r"\(\*|:=|[A-Za-z0-9_]+|\S")
_PRECEDENCE = {"OR": 1, "XOR": 2, "AND": 3}


def _validate_addresses(addresses):
    try:
        iterator = iter(addresses)
    except TypeError as exc:
        raise ValueError("Stationsadressen müssen iterierbar sein") from exc
    seen = {}
    for address in iterator:
        if type(address) is not int or not 0 <= address <= 125 or address == 2:
            raise ValueError("Stationsadresse muss int von 0 bis 125 sein (außer Master 2)")
        if address in seen:
            raise ValueError(f"Stationsadresse {address} ist doppelt")
        seen[address] = None
    if not seen:
        raise ValueError("Mindestens eine Stationsadresse ist erforderlich")
    return tuple(seen)


class _Parser:
    """Übersetzt boolesche Ausdrücke in Postfix-Schritte für die SPS-Zyklen."""

    def __init__(self, source, addresses):
        self.source = source
        self.addresses = frozenset(addresses)
        self.end = 0
        self.advance()

    def advance(self):
        while True:
            match = _TOKEN.search(self.source, self.end)
            self.token = match.group().upper() if match else None
            self.offset = match.start() if match else len(self.source)
            self.end = match.end() if match else len(self.source)
            if self.token != "(*":
                return
            close = self.source.find("*)", self.end)
            if close == -1:
                self.error("Kommentar nicht geschlossen (erwartet: '*)')")
            self.end = close + 2

    def error(self, expected):
        line = self.source.count("\n", 0, self.offset) + 1
        column = self.offset - self.source.rfind("\n", 0, self.offset)
        found = "Programmende" if self.token is None else repr(self.token[:40])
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
        station = re.fullmatch(r"S([0-9]{1,3})", self.token or "")
        if station is None:
            self.error("Station im Format S<Adresse> erwartet")
        address = int(station[1])
        if address not in self.addresses:
            self.error(f"Station S{address} ist nicht konfiguriert")
        self.advance()
        self.expect(".")
        match = re.fullmatch(rf"{port}([0-9]{{1,2}})", self.token or "")
        if match is None or int(match[1]) >= _BITS:
            self.error(f"{port}0 bis {port}15 erwartet")
        mask = 1 << int(match[1])
        self.advance()
        return address, mask

    def emit(self, steps, step):
        if len(steps) >= _MAX_EXPRESSION_STEPS:
            self.error(f"Ausdruck zu komplex (höchstens {_MAX_EXPRESSION_STEPS} Schritte)")
        steps.append(step)

    def unary(self, steps, depth):
        if depth > _MAX_NESTING:
            self.error(f"Ausdruck zu tief verschachtelt (höchstens {_MAX_NESTING} Ebenen)")
        if self.accept("NOT"):
            self.unary(steps, depth + 1)
            self.emit(steps, "NOT")
        elif self.accept("("):
            self.expression(steps, depth + 1)
            self.expect(")")
        elif self.token in ("TRUE", "FALSE"):
            self.emit(steps, self.token == "TRUE")
            self.advance()
        elif (self.token or "").startswith("S"):
            self.emit(steps, self.reference("I"))
        else:
            self.error("Boolescher Ausdruck erwartet (TRUE, FALSE, Stationseingang, NOT oder '(')")

    def expression(self, steps, depth=0, minimum=1):
        self.unary(steps, depth)
        while (precedence := _PRECEDENCE.get(self.token, 0)) >= minimum:
            operator = self.token
            self.advance()
            self.expression(steps, depth, precedence + 1)
            self.emit(steps, operator)

    def compile(self):
        instructions = []
        while self.token is not None:
            target, mask = self.reference("Q")
            self.expect(":=")
            steps = []
            self.expression(steps)
            self.expect(";")
            instructions.append((target, mask, steps))
        return instructions


def _evaluate(steps, inputs):
    stack = []
    for step in steps:
        if isinstance(step, tuple):
            address, mask = step
            stack.append(bool(inputs[address] & mask))
        elif isinstance(step, bool):
            stack.append(step)
        elif step == "NOT":
            stack[-1] = not stack[-1]
        else:
            right = stack.pop()
            if step == "AND":
                stack[-1] &= right
            elif step == "XOR":
                stack[-1] ^= right
            else:  # OR
                stack[-1] |= right
    return stack[0]


def compile_bench_program(source):
    """Gleiche ST-Grammatik, physische statt simulierter Stationsadressen."""
    if not isinstance(source, str) or len(source) > 4096:
        raise ValueError("Hardwareprogramm: höchstens 4096 Zeichen.")
    instructions = _Parser(source, (2, 3)).compile()
    if len(instructions) != 1 or instructions[0][:2] != (2, 1):
        raise ValueError("Genau eine Zuweisung an den verdrahteten Ausgang S2.Q0 erforderlich.")
    steps = instructions[0][2]
    if any(isinstance(s, tuple) and s not in ((3, 1), (3, 2)) for s in steps):
        raise ValueError("Nur die verdrahteten Eingänge S3.I0 und S3.I1 sind freigegeben.")
    return lambda sample: _evaluate(steps, {3: sample})


class Runtime:
    """Konfigurierbare Stationen mit je 16 Bits. Leere Programme schalten nichts.

    ST-Schlüsselwörter sind unabhängig von der Groß-/Kleinschreibung.
    Bindungsstärke: NOT vor AND vor XOR vor OR. Klammern gehen vor.
    Kommentare der Form (* ... *) sind nicht verschachtelt.
    Bei mehreren Zuweisungen an denselben Ausgang gewinnt die letzte.
    """

    def __init__(self, addresses=_ADDRESSES):
        self._addresses = _validate_addresses(addresses)
        self._mode = "STOP"
        self._cycle_ms = 0.0
        self._inputs = dict.fromkeys(self._addresses, 0)
        self._outputs = dict.fromkeys(self._addresses, 0)
        first = self._addresses[0]
        self.set_program(f"S{first}.Q0 := S{first}.I0;")

    def tick(self):
        """Führt einen Zyklus aus und misst seine Ausführungszeit in ms."""
        start = perf_counter()
        outputs = dict.fromkeys(self._addresses, 0)
        if self._mode == "RUN":
            for target, mask, steps in self._instructions:
                if _evaluate(steps, self._inputs):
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
                for address in self._addresses
            ],
        }

    def set_mode(self, mode):
        if not isinstance(mode, str) or mode not in ("RUN", "STOP"):
            raise ValueError("Modus muss RUN oder STOP sein")
        self._mode = mode
        if mode == "STOP":
            self._outputs = dict.fromkeys(self._addresses, 0)

    def set_input(self, address, bit, value):
        if type(address) is not int or address not in self._inputs:
            raise ValueError("Stationsadresse muss eine konfigurierte Adresse sein (int)")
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
        if len(text) > _MAX_PROGRAM_LENGTH:
            raise ValueError(f"Programm zu lang (höchstens {_MAX_PROGRAM_LENGTH} Zeichen)")
        instructions = _Parser(text, self._addresses).compile()
        self._program = text
        self._instructions = instructions
