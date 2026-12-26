"""Reiner SPS-Simulator; der Aufrufer synchronisiert Zugriffe extern."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from time import monotonic_ns, perf_counter

from st_blocks import PINS, BlockState, advance


_ADDRESSES = (5, 6)
_BITS = 16
_MAX_PROGRAM_LENGTH = 65536
_MAX_EXPRESSION_STEPS = 256
_MAX_PROGRAM_STEPS = 65536
_MAX_NESTING = 32
_MAX_BOOL_SLOTS = 256
_MAX_BLOCKS = 64
_MAX_LOCAL_NAME_LENGTH = 64
_BLOCK_CALL_STEPS = 8
_MAX_TIME_MS = 86_400_000
_TOKEN = re.compile(r"\(\*|:=|[A-Za-z0-9_]+|\S")
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_STATION_NAME = re.compile(r"S[0-9]+")
_PRECEDENCE = {"OR": 1, "XOR": 2, "AND": 3}
_ST_KEYWORDS = frozenset("""
    ABSTRACT ACTION AND ANY ANY_BIT ANY_DATE ANY_DERIVED ANY_ELEMENTARY ANY_INT
    ANY_MAGNITUDE ANY_NUM ANY_REAL ANY_STRING ARRAY AS AT BOOL BYTE BY CASE CHAR
    CLASS CONFIGURATION CONSTANT CONTINUE DATE DATE_AND_TIME DINT DO DT DWORD ELSE
    ELSIF END_ACTION END_CASE END_CLASS END_CONFIGURATION END_FOR END_FUNCTION
    END_FUNCTION_BLOCK END_IF END_INTERFACE END_METHOD END_NAMESPACE END_PROGRAM
    END_REPEAT END_RESOURCE END_STEP END_STRUCT END_TRANSITION END_TYPE END_VAR
    END_WHILE EN ENO EXIT EXTENDS F_EDGE FALSE FINAL FOR FROM FUNCTION FUNCTION_BLOCK
    IF IMPLEMENTS INITIAL_STEP INT INTERFACE INTERNAL LDATE LDATE_AND_TIME LDT LINT
    LREAL LTIME LTIME_OF_DAY LTOD LWORD METHOD MOD NAMESPACE NON_RETAIN NOT NULL OF
    ON OR OVERRIDE POINTER PRIVATE PROGRAM PROTECTED PUBLIC R_EDGE READ_ONLY
    READ_WRITE REAL REF REF_TO REPEAT RESOURCE RETAIN RETURN SINT STEP STRING STRUCT
    SUPER TASK THEN THIS TIME TIME_OF_DAY TO TOD TRANSITION TRUE TYPE UDINT UINT
    ULINT UNTIL USINT USING VAR VAR_ACCESS VAR_CONFIG VAR_EXTERNAL VAR_GLOBAL
    VAR_IN_OUT VAR_INPUT VAR_INST VAR_OUTPUT VAR_TEMP VOID WCHAR WHILE WITH WORD
    WSTRING XOR
""".split())


class ValidationError(ValueError):
    def __init__(self, message, field, *, line=None, column=None):
        self.diagnostic = {"message": message, "field": field}
        if line is not None:
            self.diagnostic.update(line=line, column=column)
            message = f"Zeile {line}, Spalte {column}: {message}"
        super().__init__(message)


class ScanError(RuntimeError):
    """Fehlgeschlagener SPS-Zyklus; die Laufzeit wurde angehalten."""


def _validate_addresses(addresses):
    try:
        iterator = iter(addresses)
    except TypeError as exc:
        raise ValidationError("Stationsadressen müssen iterierbar sein", "addresses") from exc
    seen = {}
    for address in iterator:
        if type(address) is not int or not 0 <= address <= 125 or address == 2:
            raise ValidationError("Stationsadresse muss int von 0 bis 125 sein (außer Master 2)", "addresses")
        if address in seen:
            raise ValidationError(f"Stationsadresse {address} ist doppelt", "addresses")
        seen[address] = None
    if not seen:
        raise ValidationError("Mindestens eine Stationsadresse ist erforderlich", "addresses")
    return tuple(seen)


def _validate_symbols(symbols, addresses):
    if not isinstance(symbols, list):
        raise ValidationError("Symbole müssen als Liste angegeben werden.", "symbols")
    entries, names, signals = [], set(), set()
    for index, symbol in enumerate(symbols, 1):
        def invalid(message):
            return ValidationError(f"Symbol {index}: {message}", "symbols")

        if not isinstance(symbol, dict) or set(symbol) != {"name", "address", "port", "bit"}:
            raise invalid("name, address, port und bit erforderlich.")
        name, address, port, bit = (symbol[k] for k in ("name", "address", "port", "bit"))
        if not isinstance(name, str) or not _IDENTIFIER.fullmatch(name):
            raise invalid("Name muss dem Muster [A-Za-z_][A-Za-z0-9_]* entsprechen.")
        key = name.upper()
        if key in _ST_KEYWORDS or _STATION_NAME.fullmatch(key):
            raise invalid("Name ist reserviert.")
        if key in names:
            raise invalid("Name ist doppelt (Groß-/Kleinschreibung wird ignoriert).")
        if type(address) is not int or address not in addresses:
            raise invalid("Stationsadresse muss eine konfigurierte Adresse sein (int).")
        if port not in ("I", "Q"):
            raise invalid("Port muss I oder Q sein.")
        if type(bit) is not int or not 0 <= bit < _BITS:
            raise invalid("Bit muss zwischen 0 und 15 liegen (int).")
        signal = (address, port, bit)
        if signal in signals:
            raise invalid("Signaladresse ist doppelt.")
        entries.append((name, address, port, bit))
        names.add(key)
        signals.add(signal)
    return tuple(entries)


_KEEP_SYMBOLS = object()


def _normalize_program_line_endings(text):
    return text.replace("\r\n", "\n").replace("\r", "\n")


class _Parser:
    """Übersetzt boolesche Ausdrücke in Postfix-Schritte für die SPS-Zyklen."""

    def __init__(self, source, addresses, symbols=()):
        self.source = source
        self.addresses = frozenset(addresses)
        self.symbols = {name.upper(): (port, address, 1 << bit)
                        for name, address, port, bit in symbols}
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

    def error(self, expected, *, at=None):
        offset, token = (self.offset, self.token) if at is None else at
        line = self.source.count("\n", 0, offset) + 1
        column = offset - self.source.rfind("\n", 0, offset)
        found = "Programmende" if token is None else repr(token[:40])
        raise ValidationError(f"{expected}; gefunden: {found}", "program", line=line, column=column)

    def accept(self, token):
        if self.token != token:
            return False
        self.advance()
        return True

    def expect(self, token):
        if not self.accept(token):
            self.error(f"{token!r} erwartet")

    def identifier_token(self):
        return _IDENTIFIER.fullmatch(self.source, self.offset, self.end)

    def symbol_token(self):
        return self.symbols and self.identifier_token()

    def reference(self, port):
        if self.symbol_token() and self.token in self.symbols:
            actual_port, address, mask = self.symbols[self.token]
            if actual_port != port:
                self.error("Eingangssymbol kann nur gelesen werden" if port == "Q"
                           else "Ausgangssymbol kann nur geschrieben werden")
            self.advance()
            return address, mask

        station = re.fullmatch(r"S([0-9]{1,3})", self.token or "")
        if station is None:
            if self.symbol_token() and self.token not in _ST_KEYWORDS and not _STATION_NAME.fullmatch(self.token):
                self.error("Unbekanntes Symbol")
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
        else:
            self.emit(steps, self.input_reference())

    def input_reference(self):
        if (self.token or "").startswith("S") or self.symbol_token():
            return self.reference("I")
        self.error("Boolescher Ausdruck erwartet (TRUE, FALSE, Stationseingang, NOT oder '(')")

    def expression(self, steps, depth=0, minimum=1):
        self.unary(steps, depth)
        while (precedence := _PRECEDENCE.get(self.token, 0)) >= minimum:
            operator = self.token
            self.advance()
            self.expression(steps, depth, precedence + 1)
            self.emit(steps, operator)

    def charge(self, total, cost):
        total += cost
        if total > _MAX_PROGRAM_STEPS:
            self.error(f"Programm zu komplex (höchstens {_MAX_PROGRAM_STEPS} Schritte)")
        return total

    def assignment(self, target, mask):
        self.expect(":=")
        steps = []
        self.expression(steps)
        return target, mask, tuple(steps)

    def compile(self):
        if self.token == "VAR":
            self.error("VAR ist nur im Simulatorprofil erlaubt")
        instructions = []
        total_steps = 0
        while self.token is not None:
            instruction = self.assignment(*self.reference("Q"))
            # Jeder Schritt belegt ein eigenes Quelltoken (Zuweisung: ':=').
            # Damit schränkt das Gesamtbudget gültige V1/V2-Texte nicht weiter ein.
            total_steps = self.charge(total_steps, 1 + len(instruction[2]))
            self.expect(";")
            instructions.append(instruction)
        return tuple(instructions)


@dataclass(frozen=True)
class _LocalRef:
    name: str
    block_q: bool = False


@dataclass(frozen=True)
class _BlockCall:
    name: str
    kind: str
    pins: tuple[tuple[str, tuple | int], ...]


class _LocalParser(_Parser):
    """Separates Simulatorprofil, ausschließlich nach einem führenden VAR."""

    def __init__(self, source, addresses, symbols):
        super().__init__(source, addresses, symbols)
        self.names = {}
        self.initial = {}
        self.retained_names = []
        self.block_declarations = {}
        self.bool_slots = 0

    def declaration_name(self, scope):
        name = self.token
        if not self.identifier_token():
            self.error("ASCII-Bezeichner erwartet")
        if len(name) > _MAX_LOCAL_NAME_LENGTH:
            self.error(f"Lokaler Bezeichner darf höchstens {_MAX_LOCAL_NAME_LENGTH} ASCII-Zeichen haben")
        if name in _ST_KEYWORDS or name in PINS or _STATION_NAME.fullmatch(name):
            self.error("Bezeichner ist reserviert")
        if name in self.symbols:
            self.error("Bezeichner kollidiert mit einem E/A-Symbol")
        if name in scope:
            self.error("Bezeichner ist bereits deklariert")
        self.advance()
        return name

    def bool_declaration(self, name, at, retained):
        if self.bool_slots >= _MAX_BOOL_SLOTS:
            self.error(f"Höchstens {_MAX_BOOL_SLOTS} BOOL-Speicherplätze erlaubt", at=at)
        self.bool_slots += 1
        value = False
        if self.accept(":="):
            if self.token not in ("TRUE", "FALSE"):
                self.error("BOOL-Initialwert TRUE oder FALSE erwartet")
            value = self.token == "TRUE"
            self.advance()
        self.initial[name] = value
        if retained:
            self.retained_names.append(name)

    def declarations(self, retained):
        if self.token == "END_VAR":
            self.error("VAR benötigt mindestens eine Deklaration")
        while not self.accept("END_VAR"):
            if self.token is None:
                self.error("'END_VAR' erwartet")
            at = self.offset, self.token
            name = self.declaration_name(self.names)
            self.expect(":")
            kind = self.token
            if self.accept("BOOL"):
                self.bool_declaration(name, at, retained)
            elif self.accept("STRUCT"):
                fields = set()
                if self.token == "END_STRUCT":
                    self.error("STRUCT benötigt mindestens ein BOOL-Feld")
                while not self.accept("END_STRUCT"):
                    if self.token in (None, "END_VAR"):
                        self.error("'END_STRUCT' erwartet")
                    field_at = self.offset, self.token
                    field = self.declaration_name(fields)
                    self.expect(":")
                    self.expect("BOOL")
                    self.bool_declaration(f"{name}.{field}", field_at, retained)
                    self.expect(";")
                    fields.add(field)
            elif retained:
                self.error("Nur BOOL und flache BOOL-STRUCTs sind in VAR RETAIN erlaubt")
            elif kind in PINS:
                if len(self.block_declarations) >= _MAX_BLOCKS:
                    self.error(f"Höchstens {_MAX_BLOCKS} FB-Instanzen erlaubt", at=at)
                self.block_declarations[name] = at
                # CTD ist bei initialem CV=0 bereits am unteren Grenzwert.
                self.initial[name] = BlockState(q=True) if kind == "CTD" else BlockState()
                self.advance()
            else:
                self.error("BOOL, STRUCT oder Standard-FB-Typ erwartet")
            self.expect(";")
            self.names[name] = kind

    def local_reference(self):
        name = self.token
        kind = self.names[name]
        self.advance()
        if kind == "BOOL":
            return _LocalRef(name)
        self.expect(".")
        if kind == "STRUCT":
            field = f"{name}.{self.token}"
            if not self.identifier_token() or field not in self.initial:
                self.error(f"Unbekanntes BOOL-Feld in {name}")
            ref = _LocalRef(field)
        else:
            if self.token != "Q" or not self.identifier_token():
                self.error("Nur Q ist als BOOL-FB-Ausgang lesbar")
            ref = _LocalRef(name, block_q=True)
        self.advance()
        return ref

    def input_reference(self):
        if self.token in self.names and self.identifier_token():
            return self.local_reference()
        return super().input_reference()

    def literal(self, pin_type):
        if pin_type == "TIME":
            msg = "Zeitliteral T#<Ganzzahl>ms oder T#<Ganzzahl>s erwartet"
            if self.token != "T":
                self.error(msg)
            end = self.end
            self.advance()
            if self.offset != end or self.token != "#":
                self.error(msg)
            end = self.end
            self.advance()
            match = re.fullmatch(r"([0-9]+)(MS|S)", self.token or "")
            if self.offset != end or match is None:
                self.error(msg)
            digits, unit = match.groups()
            scale, limit = (1000 if unit == "S" else 1), _MAX_TIME_MS
            range_message = f"PT muss zwischen 0 und {limit} ms liegen"
        else:
            digits = self.token or ""
            if not re.fullmatch(r"[0-9]+", digits):
                self.error("Ganzzahliges PV-Literal erwartet")
            scale, limit = 1, 65535
            range_message = f"PV muss zwischen 0 und {limit} liegen"
        # Auch sehr lange Literale bleiben reguläre Validierungsfehler.
        digits = digits.lstrip("0") or "0"
        if len(digits) > len(str(limit)) or (value := int(digits) * scale) > limit:
            self.error(range_message)
        self.advance()
        return value

    def block_pins(self, kind):
        types = PINS[kind]
        pins = {}
        cost = _BLOCK_CALL_STEPS
        self.expect("(")
        if self.token != ")":
            while True:
                pin = self.token
                if pin not in types or not self.identifier_token():
                    self.error(f"Unbekannter Pin für {kind}")
                if pin in pins:
                    self.error(f"Pin {pin} ist doppelt angegeben")
                self.advance()
                self.expect(":=")
                if types[pin] == "BOOL":
                    steps = []
                    self.expression(steps)
                    pins[pin] = tuple(steps)
                    cost += len(steps)
                else:
                    pins[pin] = self.literal(types[pin])
                    cost += 1
                if not self.accept(","):
                    break
        if self.token == ")" and (missing := [pin for pin in types if pin not in pins]):
            self.error(f"Pflichtpins fehlen: {', '.join(missing)}")
        self.expect(")")
        return tuple(pins.items()), cost

    def compile_with_locals(self):
        seen = set()
        while self.token == "VAR":
            at = self.offset, self.token
            self.advance()
            retained = self.accept("RETAIN")
            if retained in seen:
                section = "VAR RETAIN" if retained else "VAR"
                self.error(f"Abschnitt {section} ist bereits deklariert", at=at)
            seen.add(retained)
            self.declarations(retained)
        instructions = []
        called = set()
        total = 0
        while self.token is not None:
            name = self.token if self.identifier_token() else None
            if name in self.block_declarations:
                at = self.offset, name
                self.advance()
                if self.accept("."):
                    self.error("FB-Ausgänge können nicht geschrieben werden")
                if name in called:
                    self.error(f"FB-Instanz {name} wird mehrfach aufgerufen", at=at)
                kind = self.names[name]
                pins, cost = self.block_pins(kind)
                instruction = _BlockCall(name, kind, pins)
                called.add(name)
            else:
                if name in self.names:
                    instruction = self.assignment(self.local_reference().name, None)
                else:
                    instruction = self.assignment(*self.reference("Q"))
                cost = 1 + len(instruction[2])
            total = self.charge(total, cost)
            self.expect(";")
            instructions.append(instruction)
        for name, at in self.block_declarations.items():
            if name not in called:
                self.error(f"FB-Instanz {name} benötigt genau einen Aufruf", at=at)
        block_types = {name: self.names[name] for name in self.block_declarations}
        return tuple(instructions), self.initial, block_types, tuple(self.retained_names)


def _evaluate(steps, inputs, locals_=None):
    stack = []
    for step in steps:
        if isinstance(step, tuple):
            address, mask = step
            stack.append(bool(inputs[address] & mask))
        elif isinstance(step, bool):
            stack.append(step)
        elif locals_ is not None and isinstance(step, _LocalRef):
            value = locals_[step.name]
            stack.append(value.q if step.block_q else value)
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


def _scan_locals(instructions, inputs, outputs, locals_, now_ns):
    # BlockState ist unveränderlich; eine flache Arbeitskopie genügt.
    pending = locals_.copy()
    for instruction in instructions:
        if isinstance(instruction, _BlockCall):
            name = instruction.name
            pins = {pin: _evaluate(value, inputs, pending) if isinstance(value, tuple) else value
                    for pin, value in instruction.pins}
            pending[name] = advance(instruction.kind, pending[name], pins, now_ns)
        else:
            target, mask, steps = instruction
            value = _evaluate(steps, inputs, pending)
            if mask is None:
                pending[target] = value
            elif value:
                outputs[target] |= mask
            else:
                outputs[target] &= ~mask
    return pending


def parse_stateless_assignment(source, addresses, symbols):
    """Liefert Ziel (Station, Maske), Postfix und die reine Auswertung dazu."""
    if not isinstance(source, str) or len(source) > _MAX_PROGRAM_LENGTH:
        raise ValidationError(f"Programmtext mit höchstens {_MAX_PROGRAM_LENGTH} Zeichen erforderlich.", "program")
    addresses = _validate_addresses(addresses)
    symbols = _validate_symbols(symbols, addresses)
    parser = _Parser(source, addresses, symbols)
    if parser.token == "VAR":
        parser.error("VAR und Funktionsbausteine sind bei der Übertragung nicht erlaubt")
    instructions = parser.compile()
    if len(instructions) != 1:
        raise ValidationError("Genau eine zustandslose Ausgangszuweisung erforderlich.", "program")
    target, mask, steps = instructions[0]
    return (target, mask), steps, lambda inputs: _evaluate(steps, inputs)


def compile_bench_program(source):
    """Gleiche ST-Auswertung; Prüfstandsausgang und -eingänge getrennt prüfen."""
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

    def __init__(self, addresses=_ADDRESSES, *, clock_ns=monotonic_ns):
        self._addresses = _validate_addresses(addresses)
        self._mode = "STOP"
        self._stop_generation = 0
        self._clock_ns = clock_ns
        self._last_scan_ns = None
        self._scan_error = None
        self._cycle_ms = 0.0
        self._inputs = dict.fromkeys(self._addresses, 0)
        self._outputs = dict.fromkeys(self._addresses, 0)
        self._symbols = ()
        self._program = None
        first = self._addresses[0]
        self.set_program(f"S{first}.Q0 := S{first}.I0;")

    def _copy_inputs(self, input_words):
        addresses_error = "Eingangsabbild muss genau die konfigurierten Stationsadressen enthalten."
        if not isinstance(input_words, Mapping) or len(input_words) != len(self._addresses):
            raise ValueError(addresses_error)
        inputs = {}
        for address in input_words:
            # Auch bei inkonsistenten Mapping-Implementierungen bleibt die Kopie begrenzt.
            if type(address) is not int or address not in self._inputs or address in inputs:
                raise ValueError(addresses_error)
            word = input_words[address]
            if type(word) is not int or not 0 <= word <= 0xFFFF:
                raise ValueError("Eingangswort muss int von 0 bis 65535 sein.")
            inputs[address] = word
        if len(inputs) != len(self._addresses):
            raise ValueError(addresses_error)
        return inputs

    def scan(self, input_words: Mapping[int, int], *, now_ns: int | None = None) -> dict[int, int]:
        """Übernimmt ein vollständiges E/A-Abbild oder stoppt mit ScanError."""
        mode, stop_generation = self._mode, self._stop_generation
        running = mode == "RUN"
        try:
            start = perf_counter()
            now = self._clock_ns() if now_ns is None else now_ns
            if type(now) is not int or now < 0:
                raise ValueError("Scanzeit muss eine nichtnegative ganze Zahl sein (int).")
            if running and self._last_scan_ns is not None and now < self._last_scan_ns:
                raise ValueError("Scanzeit ist in RUN rückläufig.")
            inputs = self._copy_inputs(input_words)
            outputs = dict.fromkeys(self._addresses, 0)
            pending = self._locals
            if running:
                if pending is None:
                    for target, mask, steps in self._instructions:
                        if _evaluate(steps, inputs):
                            outputs[target] |= mask
                        else:
                            outputs[target] &= ~mask
                else:
                    pending = _scan_locals(self._instructions, inputs, outputs, pending, now)
            result = outputs.copy()
            cycle_ms = (perf_counter() - start) * 1000
            # Auch STOP mit anschließendem RUN verwirft den begonnenen Zyklus.
            if self._mode != mode or self._stop_generation != stop_generation:
                raise ValueError("Modus oder STOP-Generation hat sich während des Scans geändert.")
        except Exception as exc:
            self.set_mode("STOP")
            try:
                detail = str(exc)[:400]
            except Exception:
                detail = ""
            self._scan_error = f"Scan fehlgeschlagen: {detail or type(exc).__name__}"
            raise ScanError(self._scan_error) from exc
        self._cycle_ms = cycle_ms
        self._inputs, self._outputs = inputs, outputs
        if running:
            self._locals = pending
        self._last_scan_ns = now if running else None
        return result

    def tick(self):
        """Simulatorzyklus mit den über set_input gesetzten Eingängen (Fehler im state)."""
        try:
            self.scan(self._inputs)
        except ScanError:
            # Der Simulatortakt bleibt aktiv; nur ein ausdrückliches RUN startet neu.
            pass

    def state(self):
        """Liefert eine vom Simulator unabhängige Momentaufnahme."""
        state = {
            "mode": self._mode,
            "cycle_ms": self._cycle_ms,
            "program": self._program,
            "stations": [
                {"address": address, "inputs": self._inputs[address],
                 "outputs": self._outputs[address]}
                for address in self._addresses
            ],
        }
        if self._symbols:
            state["symbols"] = [dict(name=name, address=address, port=port, bit=bit)
                                for name, address, port, bit in self._symbols]
        if self._locals is not None:
            visible = {}
            for name, value in self._locals.items():
                kind = self._block_types.get(name)
                if kind is None:
                    visible[name] = value
                else:
                    visible[f"{name}.Q"] = value.q
                    if kind in ("TON", "TOF", "TP"):
                        visible[f"{name}.ET"] = value.et
                    elif kind in ("CTU", "CTD"):
                        visible[f"{name}.CV"] = value.cv
            state["locals"] = visible
        if self._scan_error is not None:
            state["scan_error"] = self._scan_error
        return state

    def retained_values(self) -> dict[str, bool]:
        """Liefert eine unabhängige Momentaufnahme der übernommenen RETAIN-Werte."""
        return {name: self._locals[name] for name in self._retained_names}

    def restore_retained(self, values: Mapping[str, bool]) -> None:
        """Übernimmt genau das vollständige RETAIN-Abbild; nur in STOP."""
        if self._mode != "STOP":
            raise ValueError("RETAIN-Werte können nur in STOP übernommen werden.")
        previous, names, stop_generation = self._locals, self._retained_names, self._stop_generation
        invalid = "RETAIN-Abbild muss genau die deklarierten Namen mit bool-Werten enthalten."
        if not isinstance(values, Mapping) or len(values) != len(names):
            raise ValueError(invalid)
        expected = set(names)
        pending = {}
        for name in values:
            if type(name) is not str or name not in expected or name in pending:
                raise ValueError(invalid)
            value = values[name]
            if type(value) is not bool:
                raise ValueError(invalid)
            pending[name] = value
        if len(pending) != len(names):
            raise ValueError(invalid)
        # Eine fremde Mapping-Implementierung kann während des Lesens reentrant sein.
        if (self._mode != "STOP" or self._stop_generation != stop_generation
                or self._locals is not previous):
            raise ValueError("Laufzeitzustand hat sich während der RETAIN-Übernahme geändert.")
        if pending:
            self._locals = previous | pending

    @property
    def uses_locals(self) -> bool:
        """Kennzeichnet das erweiterte Simulatorprofil mit Deklarationen."""
        return self._local_initial is not None

    @property
    def mode(self) -> str:
        return self._mode

    @property
    def stop_generation(self) -> int:
        """Zählt STOP-Aufrufe auch ohne Moduswechsel."""
        return self._stop_generation

    def set_mode(self, mode):
        if not isinstance(mode, str) or mode not in ("RUN", "STOP"):
            raise ValueError("Modus muss RUN oder STOP sein")
        self._mode = mode
        if mode == "STOP":
            self._stop_generation += 1
            self._outputs = dict.fromkeys(self._addresses, 0)
            # _locals enthält nur übernommene Werte, nie die Arbeitskopie eines Scans.
            self._locals = (self._local_initial | self.retained_values()
                            if self._retained_names else self._local_initial)
            self._last_scan_ns = None
        else:
            self._scan_error = None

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

    def set_program(self, text, *, symbols=_KEEP_SYMBOLS):
        if self._mode != "STOP":
            raise ValueError("Programmänderungen sind nur in STOP erlaubt")
        if not isinstance(text, str):
            raise ValidationError("Programm muss Text sein (str)", "program")
        if len(text) > _MAX_PROGRAM_LENGTH:
            raise ValidationError(f"Programm zu lang (höchstens {_MAX_PROGRAM_LENGTH} Zeichen)", "program")
        mapping = self._symbols if symbols is _KEEP_SYMBOLS else _validate_symbols(symbols, self._addresses)
        previous = self._program
        # Nur die Projektidentität normalisieren; Parser und state() behalten den Rohtext.
        if (previous is not None and mapping == self._symbols
                and (text == previous
                     or _normalize_program_line_endings(text) == _normalize_program_line_endings(previous))):
            self._program = text
            self._scan_error = None
            return
        parser = _Parser(text, self._addresses, mapping)
        local_initial, block_types, retained_names = None, {}, ()
        if parser.token == "VAR":
            local_parser = _LocalParser(text, self._addresses, mapping)
            instructions, local_initial, block_types, retained_names = local_parser.compile_with_locals()
        else:
            instructions = parser.compile()
        self._program = text
        self._symbols = mapping
        self._instructions = instructions
        self._local_initial = self._locals = local_initial
        self._block_types = block_types
        self._retained_names = retained_names
        self._scan_error = None
