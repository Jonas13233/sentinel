"""Reiner SPS-Simulator; der Aufrufer synchronisiert Zugriffe extern."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from struct import unpack
from threading import RLock
from time import monotonic_ns, perf_counter
from types import MappingProxyType
from typing import NamedTuple

from sentinel.languages.fup import (compile_graph as compile_fup, graph_state as fup_state,
                                    observation_state as fup_observation, scan_plan as scan_fup)
from sentinel.languages.kop import (GraphError, compile_graph as compile_kop, graph_state as kop_state,
                                    observation_state as kop_observation, scan_plan as scan_kop)
from sentinel.languages.sfc import StepTable, compile_graph as compile_sfc, graph_state as sfc_state, scan_plan as scan_sfc
from sentinel.languages.st_analog import SCALE_PINS, SCALE_U16, ScaleState, scale_u16
from sentinel.languages.st_blocks import PINS, BlockState, advance
from sentinel.languages.st_pid import PIDState, advance as advance_pid
from sentinel.languages.st_pou import (MAX_DEFINITIONS, MAX_FRAME_SLOTS, Budget, Definition, FrameRef,
                                       FunctionCall)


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
_PID_U16 = "STD.PID_U16"
_QUALIFIED_PINS = {
    SCALE_U16: SCALE_PINS,
    _PID_U16: {"EN": "BOOL", "PV": "SCALE_VALUE", "SP": "INT", "KP": "INT",
               "KI": "INT", "KD": "INT", "TS": "TIME", "MAX": "INT"},
}
_WORD_PINS = {SCALE_U16: "VALUE", _PID_U16: "OUT"}
_PID_BOOL_OUTPUTS = ("VALID", "LIMIT", "FAULT")
_TOKEN = re.compile(r"\(\*|:=|[A-Za-z0-9_]+|\S")
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_STATION_NAME = re.compile(r"S[0-9]+")
_PRECEDENCE = {"OR": 1, "XOR": 2, "AND": 3}
_POU_END = {"FUNCTION": "END_FUNCTION", "FUNCTION_BLOCK": "END_FUNCTION_BLOCK"}
_POU_BOUNDARY = frozenset(_POU_END) | frozenset(_POU_END.values())
_NO_POUS = MappingProxyType({})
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


def _validate_symbols(symbols, addresses, *, strict=False):
    if not isinstance(symbols, list) or (strict and type(symbols) is not list):
        raise ValidationError("Symbole müssen als Liste angegeben werden.", "symbols")
    entries, names, signals = [], set(), set()
    fields = {"name", "address", "port", "bit"}
    for index, symbol in enumerate(symbols, 1):
        def invalid(message):
            return ValidationError(f"Symbol {index}: {message}", "symbols")

        if strict:
            valid_fields = (type(symbol) is dict and len(symbol) == len(fields)
                            and all(type(key) is str for key in symbol) and symbol.keys() == fields)
        else:
            valid_fields = isinstance(symbol, dict) and set(symbol) == fields
        if not valid_fields:
            raise invalid("name, address, port und bit erforderlich.")
        name, address, port, bit = (symbol[k] for k in ("name", "address", "port", "bit"))
        if (not isinstance(name, str) or (strict and type(name) is not str)
                or not _IDENTIFIER.fullmatch(name)):
            raise invalid("Name muss dem Muster [A-Za-z_][A-Za-z0-9_]* entsprechen.")
        key = name.upper()
        if key in _ST_KEYWORDS or _STATION_NAME.fullmatch(key):
            raise invalid("Name ist reserviert.")
        if key in names:
            raise invalid("Name ist doppelt (Groß-/Kleinschreibung wird ignoriert).")
        if type(address) is not int or address not in addresses:
            raise invalid("Stationsadresse muss eine konfigurierte Adresse sein (int).")
        if (strict and type(port) is not str) or port not in ("I", "Q"):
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

    def __init__(self, source, addresses, symbols=(), *, port_bits=None):
        self.source = source
        self.addresses = frozenset(addresses)
        self.port_bits = port_bits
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
        prefix = _normalize_program_line_endings(self.source[:offset])
        line = prefix.count("\n") + 1
        column = len(prefix) - prefix.rfind("\n")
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

    def station_reference(self):
        station = re.fullmatch(r"S([0-9]{1,3})", self.token or "")
        if station is None:
            self.error("Station im Format S<Adresse> erwartet")
        address = int(station[1])
        if address not in self.addresses:
            self.error(f"Station S{address} ist nicht konfiguriert")
        self.advance()
        self.expect(".")
        return address

    def reference(self, port, *, allow_qw=False):
        if self.symbol_token():
            if self.token in self.symbols:
                actual_port, address, mask = self.symbols[self.token]
                if actual_port != port:
                    self.error("Eingangssymbol kann nur gelesen werden" if port == "Q"
                               else "Ausgangssymbol kann nur geschrieben werden")
                self.advance()
                return address, mask
            if self.token not in _ST_KEYWORDS and not _STATION_NAME.fullmatch(self.token):
                self.error("Unbekanntes Symbol")

        address = self.station_reference()
        width = _BITS if self.port_bits is None else self.port_bits[address, port]
        if not width:
            self.error(f"S{address} hat keine {'Ausgänge' if port == 'Q' else 'Eingänge'}")
        if allow_qw and self.token == "QW" and self.identifier_token():
            self.advance()
            return address, None
        match = re.fullmatch(rf"{port}([0-9]{{1,2}})", self.token or "")
        if match is None or int(match[1]) >= width:
            self.error(f"{port}0 bis {port}{width - 1} erwartet")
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
            self.operand(steps, depth)

    def operand(self, steps, depth):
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
        if self.token in _POU_END:
            self.error("Eigene Definitionen sind nur im Simulatorprofil erlaubt")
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
    block_attr: str | None = None
    block_slot: int | None = None


@dataclass(frozen=True)
class _BlockCall:
    name: str
    kind: str
    pins: tuple[tuple[str | int, tuple | int | str], ...]


@dataclass(frozen=True)
class _WordAssignment:
    address: int
    instance: str
    block_attr: str


class _LocalParser(_Parser):
    """Hauptprogramm des erweiterten Simulatorprofils."""

    def __init__(self, source, addresses, symbols):
        super().__init__(source, addresses, symbols)
        self.names = {}
        self.initial = {}
        self.retained_names = []
        self.block_declarations = {}
        self.called_blocks = set()
        self.pou_headers = {}
        self.bool_slots = 0

    def declaration_name(self, scope, *, in_definition=False):
        name = self.token
        if not self.identifier_token():
            self.error("ASCII-Bezeichner erwartet")
        if len(name) > _MAX_LOCAL_NAME_LENGTH:
            self.error(f"Lokaler Bezeichner darf höchstens {_MAX_LOCAL_NAME_LENGTH} ASCII-Zeichen haben")
        if name in _ST_KEYWORDS or name in PINS or _STATION_NAME.fullmatch(name):
            self.error("Bezeichner ist reserviert")
        if not in_definition and name in self.symbols:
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

    def block_type(self):
        kind = self.token
        at = self.offset, kind
        ascii_name = self.identifier_token()
        std_prefix = kind == "STD" and ascii_name
        if std_prefix:
            # Ohne Punkt kann STD weiterhin ein eigener FB-Typ sein.
            self.advance()
            if self.accept("."):
                qualified = f"STD.{self.token}"
                if qualified not in _QUALIFIED_PINS or not self.identifier_token():
                    self.error("'SCALE_U16' oder 'PID_U16' als Standard-FB-Typ erwartet")
                self.advance()
                return qualified
        pou = self.pou_headers.get(kind)
        if kind in PINS or (pou is not None and pou.block and ascii_name):
            if not std_prefix:
                self.advance()
            return kind
        if self.pou_headers and ascii_name and kind not in _ST_KEYWORDS:
            self.error("Unbekannter FB-Typ" if pou is None else "Funktion ist kein FB-Typ", at=at)
        self.error("BOOL, STRUCT oder FB-Typ erwartet" if self.pou_headers
                   else "BOOL, STRUCT oder Standard-FB-Typ erwartet", at=at)

    def declarations(self, retained):
        if self.token == "END_VAR":
            self.error("VAR benötigt mindestens eine Deklaration")
        while not self.accept("END_VAR"):
            if self.token is None:
                self.error("'END_VAR' erwartet")
            at = self.offset, self.token
            name = self.declaration_name(self.names)
            if name in self.pou_headers:
                self.error("Bezeichner verdeckt einen globalen Bausteinnamen", at=at)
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
            else:
                kind = self.block_type()
                if len(self.block_declarations) >= _MAX_BLOCKS:
                    self.error(f"Höchstens {_MAX_BLOCKS} FB-Instanzen erlaubt", at=at)
                self.block_declarations[name] = at
                if kind == SCALE_U16:
                    self.initial[name] = ScaleState()
                elif kind == _PID_U16:
                    self.initial[name] = PIDState()
                elif kind in self.pou_headers:
                    self.initial[name] = self.pou_headers[kind].initial
                else:
                    # CTD ist bei initialem CV=0 bereits am unteren Grenzwert.
                    self.initial[name] = BlockState(q=kind == "CTD")
            self.expect(";")
            self.names[name] = kind

    def block_output(self, name, *pins):
        pin = self.token
        if pin not in pins or not self.identifier_token():
            self.error(f"Nur {' / '.join(pins)} ist hier als Ausgang von {self.names[name]} lesbar")
        if name not in self.called_blocks:
            self.error(f"{name}.{pin} ist erst nach dem Aufruf von {name} lesbar")
        self.advance()
        return pin

    def word_assignment(self, address):
        self.expect(":=")
        name = self.token
        pin = _WORD_PINS.get(self.names.get(name))
        if pin is None or not self.identifier_token():
            self.error(f"QW benötigt direkt <Instanz>.VALUE eines {SCALE_U16} "
                       f"oder <Instanz>.OUT eines {_PID_U16}")
        self.advance()
        self.expect(".")
        self.block_output(name, pin)
        return _WordAssignment(address, name, pin.lower())

    def local_reference(self):
        name = self.token
        kind = self.names[name]
        self.advance()
        if kind == "BOOL":
            return _LocalRef(name)
        self.expect(".")
        if kind == SCALE_U16:
            self.block_output(name, "VALID")
            return _LocalRef(name, block_attr="valid")
        if kind == _PID_U16:
            pin = self.block_output(name, *_PID_BOOL_OUTPUTS)
            return _LocalRef(name, block_attr=pin.lower())
        if kind == "STRUCT":
            field = f"{name}.{self.token}"
            if not self.identifier_token() or field not in self.initial:
                self.error(f"Unbekanntes BOOL-Feld in {name}")
            ref = _LocalRef(field)
        elif kind in self.pou_headers:
            outputs = self.pou_headers[kind].outputs
            if self.token not in outputs or not self.identifier_token():
                self.error(f"Unbekannter BOOL-Ausgang von {name}")
            ref = _LocalRef(name, block_slot=outputs[self.token])
        else:
            if self.token != "Q" or not self.identifier_token():
                self.error("Nur Q ist als BOOL-FB-Ausgang lesbar")
            ref = _LocalRef(name, block_attr="q")
        self.advance()
        return ref

    def input_reference(self):
        if self.token in self.names and self.identifier_token():
            return self.local_reference()
        return super().input_reference()

    def literal(self, pin_type, pin):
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
            scale = 1000 if unit == "S" else 1
            minimum, limit = (10, 60_000) if pin == "TS" else (0, _MAX_TIME_MS)
            range_message = f"{pin} muss zwischen {minimum} und {limit} ms liegen"
        else:
            digits = self.token or ""
            if not re.fullmatch(r"[0-9]+", digits):
                self.error(f"Ganzzahliges {pin}-Literal erwartet")
            scale, minimum, limit = 1, (1 if pin == "MAX" else 0), 65535
            range_message = f"{pin} muss zwischen {minimum} und {limit} liegen"
        # Auch sehr lange Literale bleiben reguläre Validierungsfehler.
        digits = digits.lstrip("0") or "0"
        if len(digits) > len(str(limit)) or not minimum <= (value := int(digits) * scale) <= limit:
            self.error(range_message)
        self.advance()
        return value

    def block_pins(self, kind):
        types = _QUALIFIED_PINS[kind] if kind in _QUALIFIED_PINS else PINS[kind]
        pins = {}
        raw_max_at = None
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
                pin_type = types[pin]
                if pin_type == "BOOL":
                    steps = []
                    self.expression(steps)
                    pins[pin] = tuple(steps)
                    cost += self.expression_cost(steps)
                elif pin_type == "IW":
                    pins[pin] = self.station_reference()
                    if self.token != "IW" or not self.identifier_token():
                        self.error("Direkter Eingang S<Adresse>.IW erwartet")
                    self.advance()
                    cost += 1
                elif pin_type == "SCALE_VALUE":
                    name = self.token
                    if self.names.get(name) != SCALE_U16 or not self.identifier_token():
                        self.error(f"PV benötigt direkt <Instanz>.VALUE eines {SCALE_U16}")
                    self.advance()
                    self.expect(".")
                    self.block_output(name, "VALUE")
                    pins[pin] = name  # VALUE und VALID stammen zur Laufzeit aus derselben Probe.
                    cost += 1
                else:
                    if pin == "RAW_MAX":
                        raw_max_at = self.offset, self.token
                    pins[pin] = self.literal(pin_type, pin)
                    cost += 1
                if not self.accept(","):
                    break
        if self.token == ")" and (missing := [pin for pin in types if pin not in pins]):
            self.error(f"Pflichtpins fehlen: {', '.join(missing)}")
        self.expect(")")
        if kind == SCALE_U16 and pins["RAW_MIN"] >= pins["RAW_MAX"]:
            self.error("RAW_MAX muss größer als RAW_MIN sein", at=raw_max_at)
        return tuple(pins.items()), cost

    def expression_cost(self, steps):
        return len(steps)

    def initial_scan_cost(self):
        return 0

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
        output_writers = {}  # Stationsadresse → enthält eine Ganzwortzuweisung
        total = self.initial_scan_cost()
        while self.token is not None:
            at = self.offset, self.token
            name = self.token if self.identifier_token() else None
            if name in self.block_declarations:
                self.advance()
                if self.accept("."):
                    self.error("FB-Ausgänge können nicht geschrieben werden")
                if name in self.called_blocks:
                    self.error(f"FB-Instanz {name} wird mehrfach aufgerufen", at=at)
                kind = self.names[name]
                pins, cost = self.block_pins(kind)
                instruction = _BlockCall(name, kind, pins)
                self.called_blocks.add(name)
            elif name in self.names:
                instruction = self.assignment(self.local_reference().name, None)
                cost = 1 + self.expression_cost(instruction[2])
            else:
                address, mask = self.reference("Q", allow_qw=True)
                word = mask is None
                if address in output_writers and (word or output_writers[address]):
                    self.error(f"QW und ein weiterer Ausgangsschreiber für S{address} sind unzulässig", at=at)
                output_writers[address] = word
                if word:
                    instruction = self.word_assignment(address)
                    cost = 2  # Ganzwortzuweisung und Lesen eines FB-Ausgangs
                else:
                    instruction = self.assignment(address, mask)
                    cost = 1 + self.expression_cost(instruction[2])
            total = self.charge(total, cost)
            self.expect(";")
            instructions.append(instruction)
        for name, at in self.block_declarations.items():
            if name not in self.called_blocks:
                self.error(f"FB-Instanz {name} benötigt genau einen Aufruf", at=at)
        block_types = {name: self.names[name] for name in self.block_declarations}
        return tuple(instructions), self.initial, block_types, tuple(self.retained_names)


@dataclass(frozen=True)
class _PouHeader:
    # Nur für die Übersetzung; die Laufzeit behält ausschließlich Definition-IR.
    block: bool
    at: tuple[int, str]
    body_start: int
    end_token: str
    cells: dict[str, tuple[int, tuple[int, str]]]
    inputs: dict[str, int]
    outputs: dict[str, int]
    initial: tuple[bool, ...]


class _PouParser(_LocalParser):
    """Eigene flache BOOL-Definitionen vor dem Hauptprogramm.

    VAR_INPUT ist schreibgeschützt; alle Eingänge sind Pflichtpins. VAR und
    VAR_OUTPUT beginnen mit FALSE oder einem BOOL-Literal. Der implizite
    Funktionswert (Slot 0) muss im geradlinigen Körper zugewiesen werden.
    FB-Körper und Funktionen sehen keine Namen aus dem Hauptprogramm.
    """

    def _seek(self, offset):
        self.end = offset
        self.advance()

    def _read_header(self):
        if len(self.pou_headers) == MAX_DEFINITIONS:
            self.error(f"Höchstens {MAX_DEFINITIONS} eigene Definitionen erlaubt")
        start_token = self.token
        self.advance()
        at = self.offset, self.token
        name = self.declaration_name(self.pou_headers)
        block = start_token == "FUNCTION_BLOCK"
        if not block:
            self.expect(":")
            self.expect("BOOL")
        cells = {} if block else {name: (0, at)}
        initial = [] if block else [False]
        inputs, outputs = {}, {}
        sections = set()
        while self.token in ("VAR_INPUT", "VAR_OUTPUT", "VAR"):
            section = self.token
            if section in sections:
                self.error(f"Abschnitt {section} ist bereits deklariert")
            if section == "VAR_OUTPUT" and not block:
                self.error("VAR_OUTPUT ist nur in FUNCTION_BLOCK erlaubt")
            sections.add(section)
            self.advance()
            if self.token == "RETAIN":
                self.error("RETAIN ist in eigenen Definitionen nicht erlaubt")
            if self.token == "END_VAR":
                self.error(f"{section} benötigt mindestens eine Deklaration")
            while not self.accept("END_VAR"):
                if self.token is None:
                    self.error("'END_VAR' erwartet")
                cell_at = self.offset, self.token
                cell = self.declaration_name(cells, in_definition=True)
                self.expect(":")
                self.expect("BOOL")
                if len(initial) == MAX_FRAME_SLOTS:
                    self.error(f"Höchstens {MAX_FRAME_SLOTS} BOOL-Speicherplätze pro Definition erlaubt",
                               at=cell_at)
                slot = len(initial)
                value = False
                if section == "VAR_INPUT":
                    inputs[cell] = slot
                else:
                    if section == "VAR_OUTPUT":
                        outputs[cell] = slot
                    if self.accept(":="):
                        if self.token not in ("TRUE", "FALSE"):
                            self.error("BOOL-Initialwert TRUE oder FALSE erwartet")
                        value = self.token == "TRUE"
                        self.advance()
                self.expect(";")
                cells[cell] = slot, cell_at
                initial.append(value)
        body_start = self.offset
        end_token = _POU_END[start_token]
        # Erster Durchgang: nur Deklarationen und Körperpositionen erfassen,
        # damit alle Signaturen einschließlich Vorwärtsreferenzen bekannt sind.
        while self.token is not None and self.token not in _POU_BOUNDARY:
            self.advance()
        self.expect(end_token)
        self.accept(";")
        self.pou_headers[name] = _PouHeader(block, at, body_start, end_token, cells, inputs,
                                            outputs, tuple(initial))

    def _frame_name(self):
        if self.identifier_token() and self.token in self.header.cells:
            return self.token
        if self.token in self.symbols or _STATION_NAME.fullmatch(self.token or ""):
            self.error("E/A und E/A-Symbole sind in Definitionen nicht erlaubt")
        self.error("Lokale BOOL-Variable in Definition erwartet")

    def input_reference(self):
        if self.header is not None:
            name = self._frame_name()
            self.advance()
            return FrameRef(self.header.cells[name][0])
        return super().input_reference()

    def _named_arguments(self, kind, read_value):
        inputs = self.pou_headers[kind].inputs
        pins = {}
        self.expect("(")
        if self.token != ")":
            while True:
                pin = self.token
                if not self.identifier_token() or pin not in inputs:
                    self.error(f"Unbekannter Pin für {kind}")
                if pin in pins:
                    self.error(f"Pin {pin} ist doppelt angegeben")
                self.advance()
                self.expect(":=")
                pins[pin] = read_value()
                if not self.accept(","):
                    break
        if self.token == ")" and (missing := [pin for pin in inputs if pin not in pins]):
            self.error(f"Pflichtpins fehlen: {', '.join(missing)}")
        self.expect(")")
        return tuple((inputs[pin], value) for pin, value in pins.items())

    def operand(self, steps, depth):
        name = self.token
        pou = self.pou_headers.get(name)
        at = self.offset, name
        if not self.identifier_token():
            return super().operand(steps, depth)
        if pou is None or pou.block:
            # Ein unaufgelöster Aufruf ist kein unbekannter Variablen- oder E/A-Zugriff.
            end = self.end
            self.advance()
            if self.token == "(":
                self.error("Unbekannte Funktion" if pou is None else "FB-Typ ist keine Funktion", at=at)
            self.offset, self.token = at
            self.end = end
            return super().operand(steps, depth)
        self.advance()
        # Im eigenen Körper ist der Funktionsname ohne '(' der Ergebnis-Slot.
        if self.token != "(" and self.header is pou:
            self.emit(steps, FrameRef(0))
            return
        args = self._named_arguments(name, lambda: self.expression(steps, depth + 1))
        self.emit(steps, FunctionCall(name, tuple(slot for slot, _ in args), at))

    def block_pins(self, kind):
        if kind in PINS or kind in _QUALIFIED_PINS:
            return super().block_pins(kind)

        def read_value():
            steps = []
            self.expression(steps)
            return tuple(steps)

        pins = self._named_arguments(kind, read_value)
        return pins, self.budget.block_cost(kind, pins, _BLOCK_CALL_STEPS)

    def expression_cost(self, steps):
        return self.budget.expression_cost(steps)

    def initial_scan_cost(self):
        return len(self.initial)  # Arbeitskopie des Hauptprogramms

    def _compile_body(self, name, header):
        self.header = header
        self._seek(header.body_start)
        body = []
        assigned_result = header.block
        while self.token != header.end_token:
            cell = self._frame_name()
            if cell in header.inputs:
                self.error("VAR_INPUT kann nicht geschrieben werden")
            slot = header.cells[cell][0]
            self.advance()
            _, _, steps = self.assignment(slot, None)
            self.expect(";")
            body.append((slot, steps))
            assigned_result = assigned_result or slot == 0
        if not assigned_result:
            self.error(f"Funktion {name} muss ihr BOOL-Ergebnis explizit zuweisen")
        return Definition(header.block, header.initial, tuple(header.outputs.items()),
                          tuple(body), header.at)

    def _read_pou_headers(self):
        while self.token in _POU_END:
            self._read_header()

    def _compile_definitions(self):
        for name, header in self.pou_headers.items():
            for cell, (_, at) in header.cells.items():
                if cell in self.pou_headers and (header.block or cell != name):
                    self.error("Bezeichner verdeckt einen globalen Bausteinnamen", at=at)
        definitions = MappingProxyType({name: self._compile_body(name, header)
                                        for name, header in self.pou_headers.items()})
        self.header = None
        self.budget = Budget(definitions, _MAX_PROGRAM_STEPS, self.error)
        return definitions

    def compile_library(self, prefix, suffix):
        """Prüft nur eigenständige Definitionen; liefert die Exporte in Quellreihenfolge."""
        self._read_pou_headers()
        if not self.pou_headers:
            self.error("Bibliothek benötigt mindestens eine FUNCTION- oder FUNCTION_BLOCK-Definition")
        if self.token is not None:
            self.error("Haupt-VAR und Hauptanweisungen sind in Bibliotheken nicht erlaubt")
        for name, header in self.pou_headers.items():
            if not (name.startswith(prefix) and name.endswith(suffix)
                    and len(name) > len(prefix) + len(suffix)):
                self.error(f"Bibliotheksexport muss mit {prefix} beginnen, auf {suffix} enden "
                           "und dazwischen einen Namen enthalten", at=header.at)
        return tuple(self._compile_definitions())

    def compile_with_pous(self):
        self._read_pou_headers()
        main_start = self.offset
        definitions = self._compile_definitions()
        self._seek(main_start)
        return (*self.compile_with_locals(), definitions)


def _evaluate(steps, inputs, locals_=None, *, definitions=_NO_POUS, frame=None):
    stack = []
    for step in steps:
        if isinstance(step, tuple):
            address, mask = step
            stack.append(bool(inputs[address] & mask))
        elif isinstance(step, bool):
            stack.append(step)
        elif locals_ is not None and isinstance(step, _LocalRef):
            value = locals_[step.name]
            stack.append(value[step.block_slot] if step.block_slot is not None
                         else getattr(value, step.block_attr) if step.block_attr else value)
        elif isinstance(step, FrameRef):
            stack.append(frame[step.slot])
        elif isinstance(step, FunctionCall):
            definition = definitions[step.name]
            call_frame = list(definition.initial)
            for slot in reversed(step.argument_slots):
                call_frame[slot] = stack.pop()
            _execute_pou_body(definition, call_frame, definitions)
            stack.append(call_frame[0])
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


def _scan_stateless(instructions, inputs, outputs):
    for target, mask, steps in instructions:
        if _evaluate(steps, inputs):
            outputs[target] |= mask
        else:
            outputs[target] &= ~mask


def _dp_probes(addresses, widths, verify_words):
    """Unterschiedliche Adresswörter und für den festen Runner getrennte Bitmuster."""
    yield {a: (1 << (size * 8 - 1)) | (a + 1) for a, size in zip(addresses, widths)}
    if verify_words:
        # Jedes Stationspaar hat bei mindestens einem Durchgang auch an
        # Bit 15 verschiedene Pegel. Höchstens sieben zusätzliche Bilder.
        for bit in range(len(addresses).bit_length()):
            yield {a: (1 << (size * 8)) - 1 if i & (1 << bit) else 0
                   for i, (a, size) in enumerate(zip(addresses, widths), 1)}


def _execute_pou_body(definition, frame, definitions):
    for slot, steps in definition.body:
        frame[slot] = _evaluate(steps, None, definitions=definitions, frame=frame)


def _scan_locals(instructions, inputs, outputs, locals_, now_ns, definitions=_NO_POUS):
    # FB-Zustände sind unveränderlich. Jede Anweisung sieht frühere Aktualisierungen
    # dieses Scans; nur die übrigen FBs erlauben das Lesen vor dem Aufruf.
    pending = locals_.copy()
    for instruction in instructions:
        if isinstance(instruction, _BlockCall):
            name, kind = instruction.name, instruction.kind
            if kind in definitions:
                frame = list(pending[name])
                for slot, steps in instruction.pins:
                    frame[slot] = _evaluate(steps, inputs, pending, definitions=definitions)
                _execute_pou_body(definitions[kind], frame, definitions)
                pending[name] = tuple(frame)
            elif kind == SCALE_U16:
                pins = dict(instruction.pins)
                pending[name] = scale_u16(inputs[pins["IN"]], pins["RAW_MIN"], pins["RAW_MAX"],
                                          pins["OUT_MIN"], pins["OUT_MAX"])
            elif kind == _PID_U16:
                pins = dict(instruction.pins)
                measurement = pending[pins["PV"]]
                en = _evaluate(pins["EN"], inputs, pending, definitions=definitions)
                # Auch ein verspäteter Scan rechnet höchstens einen festen TS-Schritt.
                pending[name] = advance_pid(
                    pending[name], en=en, pv=measurement.value, pv_valid=measurement.valid,
                    sp=pins["SP"], kp=pins["KP"], ki=pins["KI"], kd=pins["KD"],
                    ts_ms=pins["TS"], maximum=pins["MAX"], now_ns=now_ns,
                )
            else:
                pins = {pin: _evaluate(value, inputs, pending, definitions=definitions)
                        if isinstance(value, tuple) else value for pin, value in instruction.pins}
                pending[name] = advance(kind, pending[name], pins, now_ns)
        elif isinstance(instruction, _WordAssignment):
            outputs[instruction.address] = getattr(pending[instruction.instance], instruction.block_attr)
        else:
            target, mask, steps = instruction
            value = _evaluate(steps, inputs, pending, definitions=definitions)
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
    if parser.token == "VAR" or parser.token in _POU_END:
        parser.error("VAR und Funktionsbausteine sind bei der Übertragung nicht erlaubt"
                     if parser.token == "VAR" else "Eigene Definitionen sind bei der Übertragung nicht erlaubt")
    instructions = parser.compile()
    if len(instructions) != 1:
        raise ValidationError("Genau eine zustandslose Ausgangszuweisung erforderlich.", "program")
    target, mask, steps = instructions[0]
    return (target, mask), steps, lambda inputs: _evaluate(steps, inputs)


_BENCH_ADDRESSES = (2, 3)


def _check_bench_sample(sample):
    if type(sample) is not int or not 0 <= sample <= 0xFFFF:
        raise ValueError("S3-Eingangswort muss int von 0 bis 65535 sein.")


@dataclass(frozen=True)
class _BenchProgram:
    source: str
    instructions: tuple

    def __call__(self, sample):
        # Die bisherige zustandslose Schnittstelle bleibt unabhängig vom Live-Lauf.
        _check_bench_sample(sample)
        return _evaluate(self.instructions[0][2], {3: sample})


def compile_bench_program(source) -> _BenchProgram:
    """Prüft das feste Prüfstandsprofil und liefert das kompilierte Programm."""
    if not isinstance(source, str) or len(source) > 4096:
        raise ValueError("Hardwareprogramm: höchstens 4096 Zeichen.")
    instructions = _Parser(source, _BENCH_ADDRESSES).compile()
    if len(instructions) != 1 or instructions[0][:2] != (2, 1):
        raise ValueError("Genau eine Zuweisung an den verdrahteten Ausgang S2.Q0 erforderlich.")
    steps = instructions[0][2]
    if any(isinstance(s, tuple) and s not in ((3, 1), (3, 2)) for s in steps):
        raise ValueError("Nur die verdrahteten Eingänge S3.I0 und S3.I1 sind freigegeben.")
    return _BenchProgram(source, instructions)


def _observation_header(scan_seq, age, language):
    return {"language": language, "scan_seq": scan_seq, "age_ms": age}


def _render_state(source, sample):
    """Gemeinsame Ausgabe für den direkten Zugriff und die abgelöste GET-Probe."""
    state = {
        "mode": source._mode,
        "cycle_ms": source._cycle_ms,
        "program": source._program,
        "stations": [
            {"address": address, "inputs": source._inputs[address],
             "outputs": source._outputs[address]}
            for address in source._addresses
        ],
    }
    if source._symbols or source._graph is not None:
        state["symbols"] = [dict(name=name, address=address, port=port, bit=bit)
                            for name, address, port, bit in source._symbols]
    if source._graph is not None:
        language, snapshot = source._graph
        if language == "SFC":
            active, executed = source._sfc_cursor
            state["graph"] = sfc_state(snapshot)
            state["sfc"] = {"active": active, "executed": executed}
        else:
            state["graph"] = fup_state(snapshot) if language == "FUP" else kop_state(snapshot)
    if source._locals is not None:
        visible = {}
        for name, value in source._locals.items():
            kind = source._block_types.get(name)
            if kind is None:
                visible[name] = value
            elif kind in source._definitions:
                for pin, slot in source._definitions[kind].outputs:
                    visible[f"{name}.{pin}"] = value[slot]
            elif kind == SCALE_U16:
                visible[f"{name}.RAW"] = value.raw
                visible[f"{name}.VALUE"] = value.value
                visible[f"{name}.VALID"] = value.valid
            elif kind == _PID_U16:
                for attr in ("out", "error", "valid", "limit", "fault", "armed", "integral"):
                    visible[f"{name}.{attr.upper()}"] = getattr(value, attr)
            else:
                visible[f"{name}.Q"] = value.q
                if kind in ("TON", "TOF", "TP"):
                    visible[f"{name}.ET"] = value.et
                elif kind in ("CTU", "CTD"):
                    visible[f"{name}.CV"] = value.cv
        state["locals"] = visible
    if source._scan_error is not None:
        state["scan_error"] = source._scan_error
    if sample is not None:
        scan_seq, age, language, data = sample
        observation = _observation_header(scan_seq, age, language)
        if language == "FUP":
            observation["nodes"] = fup_observation(source._graph[1], data)
        else:
            observation["rungs"] = kop_observation(data, source._instructions)
        state["observation"] = observation
    return state


@dataclass(frozen=True)
class _StateImage:
    # Die Runtime ersetzt die übernommenen Abbildungen bei jedem Scan/STOP.
    # Nur die Eingänge werden auch direkt editiert; diese deshalb kopieren.
    _mode: str
    _cycle_ms: float
    _program: str
    _addresses: tuple
    _inputs: Mapping
    _outputs: Mapping
    _symbols: tuple
    _graph: tuple | None
    _sfc_cursor: tuple | None
    _locals: Mapping | None
    _block_types: Mapping
    _definitions: Mapping
    _instructions: object
    _scan_error: str | None
    _sample: tuple | None
    _generation: int

    def render(self):
        return _render_state(self, self._sample)

    def kop_parts(self, accepts):
        """Nur beim KOP-GET mit Probe: Hülle und zugehörige Rohprobe getrennt."""
        if (self._sample is None or self._sample[2] != "KOP"
                or not accepts(self._instructions)):
            return None
        seq, age, language, data = self._sample
        return (_render_state(self, None), _observation_header(seq, age, language),
                data, self._instructions)

    def matches(self, runtime):
        """Unter derselben Sperre prüfen. Ein weiterer regulärer Takt ist zulässig."""
        return (runtime.stop_generation == self._generation and runtime.mode == self._mode
                and runtime._instructions is self._instructions and runtime._graph is self._graph
                and runtime._program is self._program and runtime._symbols is self._symbols
                and runtime._inputs == self._inputs and runtime.scan_error == self._scan_error)


class _WordScan(NamedTuple):
    """Fester BOOL-Plan. Der Auswerter liefert nur die Bytes, nie Schlüssel oder Python-Werte."""

    instructions: tuple
    addresses: tuple
    read: Callable

    @staticmethod
    def supports(count):
        return 8 <= count <= 125

    def __call__(self, inputs):
        raw = self.read(inputs)
        count = len(self.addresses)
        if type(raw) is not bytes or len(raw) != count * 4:
            raise ValueError("Unvollständiges Rust-Ausgangsabbild.")
        # Alle nativen u32 ohne Abschneiden prüfen. Diese Variante
        # gilt nur für Pläne mit 16 Ausgangsbits an jeder Station.
        words = unpack(f"={count}I", raw)
        if max(words) > 65535:
            raise ValueError("Rust-Ausgangsabbild passt nicht zum Stationsprofil.")
        return dict(zip(self.addresses, words))


@dataclass(frozen=True)
class _BoundSteps:
    """Nur intern aus vollständig geprüften, abgetrennten Tabellenzeilen."""

    plan: object
    rows: Mapping


class Runtime:
    """Konfigurierbare Stationen mit je 16 Bits. Leere Programme schalten nichts.

    ST-Schlüsselwörter sind unabhängig von der Groß-/Kleinschreibung.
    Bindungsstärke: NOT vor AND vor XOR vor OR. Klammern gehen vor.
    Kommentare der Form (* ... *) sind nicht verschachtelt.
    Bei mehreren Bitzuweisungen an denselben Ausgang gewinnt die letzte.
    Eine Ganzwortzuweisung schließt weitere Schreiber derselben Station aus.
    """

    def __init__(self, addresses=_ADDRESSES, *, clock_ns=monotonic_ns):
        self._addresses = _validate_addresses(addresses)
        self._init_state(clock_ns)
        first = self._addresses[0]
        self.set_program(f"S{first}.Q0 := S{first}.I0;")

    @classmethod
    def from_graph(cls, *, addresses, graph, symbols, clock_ns=monotonic_ns):
        """Grafik direkt im STOP laden, ohne vorher ein ST-Demoprogramm zu erzeugen."""
        core = cls.__new__(cls)
        core._addresses = _validate_addresses(addresses)
        core._init_state(clock_ns)
        core.set_graph(graph, symbols=symbols)
        return core

    def _init_state(self, clock_ns):
        self._mode_change = RLock()
        self._mode = "STOP"
        self._stop_generation = 0
        self._clock_ns = clock_ns
        self._last_scan_ns = None
        self._scan_seq = 0
        self._has_stop_scan = False
        self._observation = None
        self._observation_clock_ns = None  # Letzte gültige Altersmessung im selben RUN.
        self._tick_capture = None
        self._trace_error = None
        self._scan_error = self._scan_error_code = None
        self._cycle_ms = 0.0
        self._inputs = dict.fromkeys(self._addresses, 0)
        self._input_limits = dict.fromkeys(self._addresses, 0xFFFF)
        self._output_limits = dict.fromkeys(self._addresses, 0xFFFF)
        self._outputs = dict.fromkeys(self._addresses, 0)
        self._symbols = ()
        self._program = None
        self._graph = None
        self._instructions = ()
        self._native_scan = None
        self._profile_widths = None  # Nur der interne Mischprofil-Kern erhält Empfangsbytes.
        self._sfc_cursor = None  # (Schritt für nächsten Scan, zuletzt ausgeführter Schritt)
        self._local_initial = self._locals = None
        self._definitions = _NO_POUS
        self._block_types = {}
        self._retained_names = ()

    def _copy_inputs(self, input_words, invalid):
        addresses_error = "Eingangsabbild muss genau die konfigurierten Stationsadressen enthalten."
        if not isinstance(input_words, Mapping) or len(input_words) != len(self._addresses):
            raise invalid("INPUT", addresses_error)
        inputs = {}
        for address in input_words:
            # Auch bei inkonsistenten Mapping-Implementierungen bleibt die Kopie begrenzt.
            if type(address) is not int or address not in self._inputs or address in inputs:
                raise invalid("INPUT", addresses_error)
            word = input_words[address]
            limit = self._input_limits[address]
            if type(word) is not int or not 0 <= word <= limit:
                raise invalid("INPUT", f"Eingangswort muss int von 0 bis {limit} sein.")
            inputs[address] = word
        if len(inputs) != len(self._addresses):
            raise invalid("INPUT", addresses_error)
        return inputs

    def _native_outputs(self, image):
        # Auch die FFI-Adapter mit 32-Bit-Puffern müssen ein vollständiges
        # Stationsbild liefern. Erst die abgetrennte Kopie prüfen und übernehmen.
        limits = self._output_limits
        if type(image) is not dict or len(image) != len(limits):
            raise ValueError("Unvollständiges Rust-Ausgangsabbild.")
        outputs = image.copy()
        for address, word in outputs.items():
            if (type(address) is not int or type(word) is not int
                    or not 0 <= word <= limits.get(address, -1)):
                raise ValueError("Rust-Ausgangsabbild passt nicht zum Stationsprofil.")
        return outputs

    def scan(self, input_words: Mapping[int, int] | bytes, *, now_ns: int | None = None) -> dict[int, int]:
        """Übernimmt ein vollständiges E/A-Abbild oder stoppt mit ScanError.

        Nur der interne Mischprofil-Kern mit gebundenem DP-Decoder erhält
        bereits nach Station und Länge geprüfte Bytes statt einer Worttabelle.
        Explizites now_ns muss für das Probenalter dieselbe Zeitbasis wie clock_ns nutzen.
        """
        # Ein beobachteter Tick gibt den Slot nur an genau diesen Scan weiter.
        capture = self._tick_capture
        if capture is not None:
            self._tick_capture = None
        mode, stop_generation = self._mode, self._stop_generation
        running = mode == "RUN"
        sfc_cursor = self._sfc_cursor
        sfc_plan = self._instructions if sfc_cursor is not None else None
        error_code = None

        def invalid(code, message):
            # Nur die eigenen Prüfstellen setzen den Code dieses Scans.
            nonlocal error_code
            error_code = code
            return ValueError(message)

        try:
            start = perf_counter()
            now = self._clock_ns() if now_ns is None else now_ns
            if type(now) is not int or now < 0:
                raise invalid("TIME", "Scanzeit muss eine nichtnegative ganze Zahl sein (int).")
            if running and self._last_scan_ns is not None and now < self._last_scan_ns:
                raise invalid("TIME", "Scanzeit ist in RUN rückläufig.")
            # Synthetische Python-Uhren dürfen auch größer als u64 sein.
            # Vor der Übergabe entscheiden, niemals einen fehlgeschlagenen Scan wiederholen.
            native = self._native_scan if running and now < 1 << 64 else None
            packed = native is not None and self._profile_widths is not None and type(input_words) is bytes
            inputs = None if packed else self._copy_inputs(input_words, invalid)
            outputs = None if native is not None else dict.fromkeys(self._addresses, 0)
            pending = self._locals
            observation = None
            if running:
                if sfc_plan is not None and type(native) is _BoundSteps:
                    # In RUN kein Adapterergebnis: nur eine geprüfte Zeile
                    # dieses Plans auswählen. Die Vorlage nie herausgeben.
                    if native.plan is not sfc_plan:
                        raise invalid("MODE", "SFC-Tabelle passt nicht zum Programm.")
                    active, _ = sfc_cursor
                    address, bit, low, high, template = native.rows[active]
                    outputs = template.copy()
                    sfc_cursor = (high if inputs[address] & bit else low), active
                elif native is not None and type(native) is _WordScan:
                    if (native.instructions is not self._instructions or native.addresses is not self._addresses
                            or self._local_initial is not None or self._profile_widths is not None):
                        raise invalid("MODE", "Scankern passt nicht zum Programm.")
                    outputs = native(inputs.copy())
                elif native is not None:
                    instructions, initial, evaluate = native
                    if instructions is not self._instructions or initial is not self._local_initial:
                        raise invalid("MODE", "Scankern passt nicht zum Programm.")
                    if packed:
                        decoded, outputs = evaluate.decode_scan(input_words)
                        inputs = self._copy_inputs(decoded, invalid)
                    elif sfc_plan is not None:
                        active, _ = sfc_cursor
                        outputs, following = evaluate(active, inputs.copy())
                        sfc_cursor = following, active
                    elif self._graph is not None:
                        outputs, sample = evaluate(inputs)
                        observation = self._graph[0], sample
                    elif initial is None:
                        outputs = evaluate(inputs)
                    else:
                        outputs, pending = evaluate(inputs, pending, now)
                    outputs = self._native_outputs(outputs)
                    if sfc_plan is not None:
                        # Dynamische Auswerter liefern keine feste Tabelle.
                        if self._mode != mode or self._stop_generation != stop_generation:
                            raise invalid("MODE", "Modus oder STOP-Generation hat sich während des Scans geändert.")
                        self._verify_step(sfc_plan, active, inputs, outputs, following)
                elif sfc_plan is not None:
                    active, _ = sfc_cursor
                    sfc_cursor = scan_sfc(sfc_plan, active, inputs, outputs), active
                elif self._graph is not None:
                    language = self._graph[0]
                    scan_graph = scan_fup if language == "FUP" else scan_kop
                    observation = language, scan_graph(self._instructions, inputs, outputs)
                elif pending is None:
                    _scan_stateless(self._instructions, inputs, outputs)
                else:
                    pending = _scan_locals(self._instructions, inputs, outputs, pending, now, self._definitions)
            result = outputs.copy()
            cycle_ms = (perf_counter() - start) * 1000
            # Auch STOP mit anschließendem RUN verwirft den begonnenen Zyklus.
            if self._mode != mode or self._stop_generation != stop_generation:
                raise invalid("MODE", "Modus oder STOP-Generation hat sich während des Scans geändert.")
        except Exception as exc:
            self.set_mode("STOP")
            try:
                detail = str(exc)[:400]
            except Exception:
                detail = ""
            self._scan_error = f"Scan fehlgeschlagen: {detail or type(exc).__name__}"
            self._scan_error_code = error_code
            raise ScanError(self._scan_error) from exc
        # Erst hier gehören Probe und E/A-Abbild zum übernommenen Scan.
        self._cycle_ms = cycle_ms
        self._inputs, self._outputs = inputs, outputs
        if running:
            self._locals = pending
            self._sfc_cursor = sfc_cursor
            self._scan_seq += 1
        else:
            # STOP-Takte sind im Simulator normal, bei einem privaten
            # Prüfablauf dagegen eine zusätzliche Übernahme. Kein RUN-Zähler.
            self._has_stop_scan = True
        self._observation = (self._scan_seq, now, *observation) if observation is not None else None
        self._last_scan_ns = now if running else None
        if capture is not None:
            try:
                capture[0] = now, tuple((address, inputs[address], outputs[address])
                                        for address in self._addresses)
            except Exception:
                # Der Scan ist bereits übernommen. Ein Aufzeichnungsfehler
                # macht nur die Probe unbrauchbar, nicht das E/A-Abbild.
                pass
        return result

    def tick(self, *, record=None) -> None:
        """Simulatorzyklus mit optionaler Aufzeichnung des übernommenen Scans."""
        capture = [None] if record is not None else None
        previous_capture = self._tick_capture
        if capture is not None:
            self._tick_capture = capture
        try:
            self.scan(self._inputs)
        except ScanError:
            # Der Simulatortakt bleibt aktiv; nur ein ausdrückliches RUN startet neu.
            mode = "ERROR"
        else:
            mode = self._mode
        finally:
            if capture is not None:
                self._tick_capture = previous_capture
        if capture is not None:
            sample = capture[0] if mode != "ERROR" else None
            if mode != "ERROR" and sample is None:
                self._trace_error = "Signalaufzeichnung: Übernommener Scan konnte nicht erfasst werden."
                mode = "ERROR"
            try:
                record(mode, self._stop_generation, sample)
            except Exception:
                # Keine Wiederholung: Der Recorder könnte bereits gebucht haben.
                # Nur eine Diagnose im RAM; der Aufrufer kann sie außerhalb seines Locks melden.
                self._trace_error = "Signalaufzeichnung: Interner Fehler im Recorder."

    def _scan_age_ms(self, scan_seq, stamp):
        try:
            now = self._clock_ns()
        except Exception:
            # Ein Fehler der Anzeigeuhr darf den RUN-Zustand nicht verändern.
            return None
        # Auch eine injizierte Uhr darf keine inzwischen verworfene Probe ausgeben.
        if (scan_seq != self._scan_seq or stamp != self._last_scan_ns
                or type(now) is not int or now < stamp):
            return None
        if self._observation_clock_ns is not None and now < self._observation_clock_ns:
            return None
        self._observation_clock_ns = now
        return (now - stamp + 999_999) // 1_000_000

    def local_scan(self):
        """Bisheriger ST-Zugriff unter der Simulatorsperre, ohne grafische Projekte."""
        return None if self._locals is None else self.scan_stamp()

    def scan_stamp(self):
        """Nur zusammen mit state() unter derselben Simulatorsperre verwenden."""
        if (self._mode != "RUN" or (self._locals is None and self._sfc_cursor is None)
                or self._last_scan_ns is None
                or self._scan_error is not None):
            return None
        seq = self._scan_seq
        age = self._scan_age_ms(seq, self._last_scan_ns)
        return None if age is None else {"scan_seq": seq, "age_ms": age}

    def _observation_sample(self):
        sample = self._observation
        if sample is None or self._mode != "RUN" or self._scan_error is not None:
            return None
        scan_seq, stamp, language, data = sample
        age = self._scan_age_ms(scan_seq, stamp)
        if age is None or self._observation is not sample:
            return None
        return scan_seq, age, language, data

    def state(self):
        """Liefert eine vom Simulator unabhängige Momentaufnahme."""
        return _render_state(self, self._observation_sample())

    def capture_state(self):
        """Unter externer Sperre festhalten, danach ohne Runtime-Zugriff rendern."""
        sample = self._observation_sample()
        return _StateImage(
            self._mode, self._cycle_ms, self._program, self._addresses,
            MappingProxyType(self._inputs.copy()), self._outputs, self._symbols, self._graph,
            self._sfc_cursor, self._locals, self._block_types, self._definitions,
            self._instructions, self._scan_error, sample, self._stop_generation,
        )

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
        """Kennzeichnet Simulatorlogik, die nicht im DP-Profil ausgeführt werden darf."""
        return self._local_initial is not None or self._graph is not None

    @property
    def native_scan_bound(self) -> bool:
        """Kernwahl im STOP, kein Nachweis für einen ausgeführten Scan."""
        return self._native_scan is not None

    def _verify_step(self, plan, active, inputs, outputs, following):
        expected = dict.fromkeys(self._addresses, 0)
        if (type(following) is not int or scan_sfc(plan, active, inputs, expected) != following
                or outputs != expected):
            raise ValueError("SFC-Ergebnis weicht vom Schrittplan ab.")

    def _bind_steps(self, plan, candidate):
        # Nur die vom eigenen Plan vorgegebenen Zeilen und Eingangspegel
        # prüfen. Vom Anbieter bleiben keine veränderlichen Referenzen.
        source = candidate.rows
        if (type(source) is not dict or len(source) != len(plan.steps)
                or any(type(key) is not int or key not in plan.steps for key in source)):
            raise ValueError("SFC-Schritttabelle passt nicht zum Plan.")
        rows = {}
        for active, (_, transitions) in plan.steps.items():
            row = source[active]
            if type(row) is not tuple or len(row) != 5 or any(type(n) is not int for n in row[:4]):
                raise ValueError("Ungültige SFC-Tabellenzeile.")
            address, bit, low, high, image = row
            signal = transitions[0][1] if transitions else (self._addresses[0], 0)
            if (address, bit) != signal:
                raise ValueError("SFC-Eingang weicht vom Schrittplan ab.")
            outputs = self._native_outputs(image)
            self._verify_step(plan, active, {address: 0}, outputs, low)
            self._verify_step(plan, active, {address: bit}, outputs, high)
            rows[active] = address, bit, low, high, MappingProxyType(outputs)
        return _BoundSteps(plan, MappingProxyType(rows))

    def enable_rust_scan(self, backend, *, verify_dp_words=False):
        """Geprüfte ST- oder Grafikpläne in STOP an den optionalen Kern binden."""
        if self._mode != "STOP":
            raise ValueError("Scankern nur in STOP auswählen.")
        standard = any(kind in PINS for kind in self._block_types.values())
        analog = any(kind in _QUALIFIED_PINS for kind in self._block_types.values())
        allowed = PINS.keys() | _QUALIFIED_PINS.keys() | self._definitions.keys()
        if any(kind not in allowed for kind in self._block_types.values()):
            return False
        generation = self._stop_generation
        instructions, initial = self._instructions, self._local_initial

        def check_binding():
            if (self._mode != "STOP" or self._stop_generation != generation
                    or self._instructions is not instructions or self._local_initial is not initial):
                raise ValueError("Programm oder STOP-Zustand während der Kernwahl geändert.")

        if self._sfc_cursor is not None:
            bind = getattr(backend, "compile_sfc", None)
            evaluate = None if bind is None else bind(instructions, self.addresses)
            if type(evaluate) is StepTable:
                table = self._bind_steps(instructions, evaluate)
                check_binding()
                self._native_scan = table
                return True
        elif self._graph is not None:
            evaluate = backend.compile_graph(self._graph[0], instructions, self.addresses)
        elif (analog or standard) and self._definitions:
            bind = getattr(backend, "compile_pou_analog" if analog else "compile_pou_blocks", None)
            evaluate = None if bind is None else bind(instructions, self.addresses, initial, self._definitions)
        elif analog:
            evaluate = backend.compile_analog(instructions, self.addresses, initial)
        elif standard:
            evaluate = backend.compile_blocks(instructions, self.addresses, initial)
        elif self._definitions:
            evaluate = backend.compile_pous(instructions, self.addresses, initial, self._definitions)
        elif initial is None:
            bind = getattr(backend, "compile_profile", None) if self._profile_widths is not None else None
            if bind is not None:
                evaluate = bind(instructions, self.addresses, self._profile_widths)
            else:
                evaluate = backend.compile(instructions, self.addresses)
            if evaluate is not None:
                if type(evaluate) is _WordScan and (
                        evaluate.instructions is not instructions or evaluate.addresses is not self._addresses):
                    raise ValueError("Rust-Wortplan passt nicht zum Programm oder Stationsprofil.")
                # Genau den später verwendeten zustandslosen Kern prüfen, ohne
                # RUN, Zeitstempel, E/A-Übernahme oder zweiten Übersetzungslauf.
                def check_probe(probe, label):
                    expected = dict.fromkeys(self._addresses, 0)
                    _scan_stateless(instructions, probe, expected)
                    try:
                        actual = self._native_outputs(evaluate(probe))
                    except ValueError as exc:
                        raise ValueError(f"{label}: {exc}") from exc
                    if actual != expected:
                        raise ValueError(f"{label} von Rust und Python weicht ab.")

                check_probe(dict.fromkeys(self._addresses, 0), "Nullbild")
                widths = self._profile_widths
                if verify_dp_words and widths is None:
                    widths = (2,) * len(self._addresses)
                if widths is not None and (verify_dp_words or hasattr(evaluate, "decode_scan")):
                    for probe in _dp_probes(self._addresses, widths, verify_dp_words):
                        check_binding()
                        check_probe(probe, "DP-Prüfmuster")
                # Ein Adapter ohne compile_profile kann auch hier einen
                # Wortplan liefern. Im Mischprofil muss dessen Dictionary
                # weiterhin durch die stationsspezifische Ausgangsprüfung.
                if (type(evaluate) is _WordScan and evaluate.supports(len(self._addresses))
                        and self._profile_widths is None and all(n == 65535 for n in self._output_limits.values())):
                    check_binding()
                    self._native_scan = evaluate
                    return True
        elif initial and all(type(value) is bool for value in initial.values()):
            evaluate = backend.compile(instructions, self.addresses, tuple(initial))
        else:
            return False
        check_binding()
        self._native_scan = None if evaluate is None else (instructions, initial, evaluate)
        return evaluate is not None

    def kop_plan(self):
        """Unveränderliche Netzwerke für den Offline-Vergleich, keine Prozesswerte."""
        if self._mode != "STOP" or self._graph is None or self._graph[0] != "KOP":
            raise ValidationError("KOP-Projekt Version 3 in STOP erforderlich.", "graph")
        return self._instructions

    def fup_plan(self):
        """Unveränderliche FUP-Blöcke in Auswertungsreihenfolge, keine Prozesswerte."""
        if self._mode != "STOP" or self._graph is None or self._graph[0] != "FUP":
            raise ValidationError("FUP-Projekt Version 4 in STOP erforderlich.", "graph")
        return self._instructions

    def sfc_plan(self):
        """Unveränderlicher V5-Schrittplan für den Kanalvergleich im STOP."""
        if self._mode != "STOP" or self._sfc_cursor is None:
            raise ValidationError("SFC-Projekt Version 5 in STOP erforderlich.", "graph")
        return self._instructions

    @property
    def sfc_table_bound(self) -> bool:
        """Statische, in STOP geprüfte Schritttabelle statt dynamischem Adapter."""
        return type(self._native_scan) is _BoundSteps

    def sfc_position(self):
        """(Nächster, zuletzt ausgeführter Schritt) wie im Zustandsbild, extern synchronisieren."""
        if self._sfc_cursor is None:
            raise ValidationError("Kein SFC-Projekt geladen.", "graph")
        return self._sfc_cursor

    def ton_plan(self):
        """Genau ein direkter TON-Aufruf mit einer Q-Zuweisung, kein allgemeiner ST-Export."""
        return self.timer_plan("TON")

    def timer_plan(self, kind):
        """Nur die ausdrücklich gewählte direkte Zeitstrecke zulassen."""
        if kind not in ("TON", "TOF", "TP"):
            raise ValueError("TON, TOF oder TP erforderlich.")
        error = f"Ein {kind} mit direktem Eingang und genau einer Zuweisung von Instanz.Q erforderlich."
        if (self._graph is not None or self._definitions or self._retained_names
                or len(self._instructions) != 2 or type(self._instructions[0]) is not _BlockCall):
            raise ValueError(error)
        call, assignment = self._instructions
        if (call.kind != kind or set(self._local_initial) != {call.name}
                or type(assignment) is not tuple or assignment[2] != (_LocalRef(call.name, "q"),)
                or type(assignment[0]) is not int or type(assignment[1]) is not int):
            raise ValueError(error)
        pins = dict(call.pins)
        signal = pins["IN"]
        if len(signal) != 1 or type(signal[0]) is not tuple:
            raise ValueError(error)
        return call.name, signal[0], assignment[:2], pins["PT"]

    def confirms_ton(self, name, *, start_ns, et, q):
        return self.confirms_timer(name, high=start_ns is not None, start_ns=start_ns, et=et, q=q)

    def confirms_timer(self, name, *, high, start_ns, et, q):
        """Pegel und Zeitursprung getrennt prüfen: Nachlauf und Impuls auch bei IN=0."""
        # Die direkte Timerstrecke enthält kein RETAIN. STOP muss das
        # ursprüngliche Abbild einsetzen, nicht nur dessen sichtbare Werte.
        if self.mode == "STOP" and (self._last_scan_ns is not None or self._locals is not self._local_initial):
            return False
        if self.mode == "RUN" and self.native_scan_bound:
            from sentinel.native.rust_blocks import BlockImage

            # Die normale Projektion nach bool würde z.B. Q=5 und Q=1
            # gleichsetzen. Im letzten Scan folgt keine native Eingangsprüfung.
            if (type(self._locals) is not BlockImage
                    or not self._locals.confirms_timer(name, high=high, start_ns=start_ns, et=et, q=q)):
                return False
        if self._locals is None or len(self._locals) != 1 or name not in self._locals:
            return False
        state = self._locals[name]
        return (type(state) is BlockState and state.q is q and state._input_high is high
                and type(state.et) is int and state.et == et and type(state.cv) is int and state.cv == 0
                and type(state._start_ns) is type(start_ns) and state._start_ns == start_ns)

    def st_bool_channels(self):
        """Tatsächliche BOOL-Kanäle des kompilierten ST-Hauptprogramms in STOP."""
        if self.mode != "STOP" or self._graph is not None or self._profile_widths is not None:
            raise ValueError("ST-Projekt in STOP erforderlich.")
        used = set()

        def reads(steps):
            # Funktionsargumente stehen vor dem Aufruf im Postfixprogramm.
            # In den Definitionen selbst ist direkter E/A-Zugriff verboten.
            used.update((s[0], "I", s[1]) for s in steps if type(s) is tuple)

        for instruction in self._instructions:
            if isinstance(instruction, _BlockCall):
                if instruction.kind in _QUALIFIED_PINS:
                    raise ValueError("Analog- und Wortbausteine benötigen eine eigene Zuordnung.")
                for _, value in instruction.pins:
                    if type(value) is tuple:
                        reads(value)
            elif isinstance(instruction, _WordAssignment):
                raise ValueError("Keine Ganzwortzuweisung in der BOOL-Zuordnung.")
            else:
                address, mask, steps = instruction
                reads(steps)
                if mask is not None:
                    key = address, "Q", mask
                    if key in used:
                        raise ValueError(f"S{address}.Q{mask.bit_length() - 1} wird mehrfach beschrieben.")
                    used.add(key)
        if not any(port == "Q" for _, port, _ in used):
            raise ValueError("Mindestens eine Ausgangszuweisung ist erforderlich.")
        return frozenset(used)

    def stateless_assignments(self):
        """Unveränderliche BOOL-Zuweisungen für den Offline-Übersetzungsvergleich."""
        if self.uses_locals:
            raise ValidationError("Nur zustandslose BOOL-Zuweisungen ohne VAR, Bausteine oder Grafik.", "program")
        return self._instructions

    @property
    def addresses(self) -> tuple[int, ...]:
        return self._addresses

    @property
    def program_text(self) -> str:
        """Geladener ST-Text ohne Prozessabbild; bei Grafik leer."""
        return self._program

    def station_words(self) -> tuple[tuple[int, int, int], ...]:
        """Kopiert gehaltenes IW und Soll-QW aller Stationen unter externer Sperre."""
        return tuple((address, self._inputs[address], self._outputs[address])
                     for address in self._addresses)

    def volatile_st_guard(self, *, include_engine=True):
        """Nur V1/V2, ohne implizite Zulassung grafischer Projekte."""
        return self.volatile_project_guard("ST", include_engine=include_engine)

    def volatile_project_guard(self, language, *, include_engine=True):
        return self.project_guard(language, include_engine=include_engine, retain=False)

    def project_guard(self, language, *, retain, include_engine=True):
        """Bindet einen privaten Lauf an Programm, Speicherart und Startwerte.

        Der Besitzer prüft RUN/STOP, Prozessabbild und Zähler getrennt.
        Die Anfangswerte sind BOOL oder unveränderliche Bausteinzustände.
        """
        graph = self._graph
        if self._profile_widths is not None or language != ("ST" if graph is None else graph[0]):
            raise ValueError("Projekt passt nicht zur gewählten Sprache.")
        names = self._retained_names
        if names and not retain:
            raise ValueError("RETAIN im flüchtigen ST-Lauf nicht zulässig.")
        if retain and (language != "ST" or not names):
            raise ValueError("RETAIN-Lauf benötigt ein ST-Projekt mit VAR RETAIN.")
        if self.confirms_start(self._addresses) is not True or self._locals is not self._local_initial:
            raise ValueError("Kein frischer Projektkern in STOP.")
        program, instructions, symbols = self._program, self._instructions, self._symbols
        definitions, native, addresses = self._definitions, self._native_scan, self._addresses
        initial = self._local_initial
        values = None if initial is None else initial.copy()
        cursor = (instructions.initial, None) if language == "SFC" else None

        def matches(core, *, reset=False, preserved=None):
            if reset:
                if self._sfc_cursor != cursor:
                    return False
                if preserved is None:
                    if self._locals is not initial:
                        return False
                elif (not names or type(preserved) is not dict or preserved.keys() != set(names)
                      or any(type(v) is not bool for v in preserved.values())
                      or type(self._locals) is not dict or self._locals.keys() != values.keys()
                      or any(self._locals[k] is not preserved.get(k, v) for k, v in values.items())):
                    return False
                if cursor is not None and (type(self._sfc_cursor) is not tuple or type(self._sfc_cursor[0]) is not int):
                    return False
                if values is not None and (initial.keys() != values.keys()
                                           or any(initial[k] is not v for k, v in values.items())):
                    return False
            return (core is self and self._addresses is addresses
                    and self._program is program and self._instructions is instructions
                    and self._symbols is symbols and self._definitions is definitions
                    and (not include_engine or self._native_scan is native) and self._local_initial is initial
                    and self._retained_names is names and self._graph is graph and self._profile_widths is None)

        return matches

    def confirms_start(self, addresses, *, running=False):
        """Unbenutzter Prüfkern vor dem ersten Scan, optional direkt nach STOP → RUN."""
        addresses = tuple(addresses)
        if (type(running) is not bool or addresses != self._addresses
                or any(type(a) is not int for a in addresses)
                or self.confirms_words(inputs=dict.fromkeys(self._addresses, 0), scans=0) is not True):
            return False
        # Auch im ersten RUN gibt es noch keine Übernahme oder Beobachtung.
        generation = self.stop_generation
        return (type(generation) is int and generation == 0
                and self.mode == ("RUN" if running else "STOP")
                and self.scan_error is None and self.scan_error_code is None
                and self._last_scan_ns is None and self._observation is None
                and self._observation_clock_ns is None)

    def confirms_stop(self, addresses, generation, *, inputs=None, scans=None):
        """Genau ein neuer STOP mit vollständigem Null-Sollbild; keine Busbestätigung."""
        addresses = tuple(addresses)
        if (type(generation) is not int or generation < 0 or addresses != self._addresses
                or any(type(a) is not int for a in addresses)
                or self.confirms_words(inputs=inputs, scans=scans) is not True):
            return False
        current = self.stop_generation
        return (type(current) is int and current == generation + 1 and self.mode == "STOP"
                and self._last_scan_ns is None and self._observation is None
                and self._observation_clock_ns is None)

    def confirms_run_at(self, now_ns):
        """Übernahmezeit im ersten RUN eines privaten Prüfkerns, keine Altersmessung."""
        stamp = self._last_scan_ns
        generation = self.stop_generation
        return (type(stamp) is int and type(now_ns) is int and stamp == now_ns
                and self.mode == "RUN" and type(generation) is int and generation == 0)

    def holds_run_image(self, addresses, inputs, outputs, scans, stamp):
        """Schlussvergleich eines bereits geprüften RUN-Bilds ohne Uhr oder Stationskopie.

        Der Adapter besitzt die abgetrennten, typgeprüften Referenzwörter.
        Auch hier keine gleichzeitige Bearbeitung des privaten Kerns zulässig.
        """
        if (self._mode != "RUN" or type(self._stop_generation) is not int or self._stop_generation != 0
                or self._has_stop_scan is not False or self._scan_error is not None
                or type(self._scan_seq) is not int or self._scan_seq != scans
                or type(self._last_scan_ns) is not int or self._last_scan_ns != stamp
                or self._addresses != addresses or any(type(a) is not int for a in self._addresses)):
            return False
        for held, reference in ((self._inputs, inputs), (self._outputs, outputs)):
            if (type(held) is not dict or len(held) != len(addresses)
                    or any(type(a) is not int or type(v) is not int for a, v in held.items())
                    or held != reference):
                return False
        return True

    def confirms_words(self, *, inputs=None, outputs=None, scans=None):
        """Ohne IW-Vorgabe nur Form, ohne Q-Vorgabe überall 0.

        scans verlangt einen privaten Prüfkern mit exakt so vielen
        RUN-Übernahmen seit Erzeugung und keiner Übernahme im STOP.
        Im STOP müssen auch Scanzeit und Beobachtung zurückgesetzt sein.
        """
        for image in (inputs, outputs):
            if image is not None and (type(image) is not dict or len(image) != len(self._addresses)
                                      or any(type(a) is not int or type(v) is not int for a, v in image.items())):
                return False
        try:
            rows = self.station_words()
        except (KeyError, TypeError):
            return False
        # Nach dem Kopieren auch die gehaltenen Abbildungen prüfen. Zusätzliche
        # oder als bool gespeicherte Schlüssel fehlen in der Stationsauswahl.
        for held, expected in ((self._inputs, inputs), (self._outputs, outputs)):
            if (type(held) is not dict or len(held) != len(self._addresses)
                    or any(type(a) is not int or type(v) is not int for a, v in held.items())
                    or (expected is not None and held != expected)):
                return False
        if type(rows) is not tuple or len(rows) != len(self._addresses):
            return False
        for address, row in zip(self._addresses, rows):
            if type(row) is not tuple or len(row) != 3:
                return False
            a, iw, qw = row
            if (type(a) is not int or a != address or type(iw) is not int or type(qw) is not int
                    or iw != self._inputs.get(address) or qw != self._outputs.get(address)
                    or (inputs is not None and iw != inputs.get(address))
                    or qw != (0 if outputs is None else outputs.get(address))):
                return False
        # Identische Werte allein belegen keinen neuen RUN-Scan. Der Zähler
        # steigt erst bei der Übernahme und bleibt auch nach STOP erhalten.
        if scans is None:
            return True
        if self._mode == "STOP" and (self._last_scan_ns is not None or self._observation is not None
                                    or self._observation_clock_ns is not None):
            return False
        return (self._has_stop_scan is False and type(scans) is int
                and type(self._scan_seq) is int and self._scan_seq == scans)

    @property
    def scan_error(self) -> str | None:
        """Letzte Scandiagnose, ohne eine Zustandsprobe oder Uhrabfrage auszulösen."""
        return self._scan_error

    @property
    def scan_error_code(self) -> str | None:
        """Klassifiziert nur eigene Scanvalidierungen, ohne die Rohdiagnose offenzulegen."""
        return self._scan_error_code

    @property
    def trace_error(self) -> str | None:
        """Letzte interne Aufzeichnungsdiagnose, unabhängig von SPS-Modus und state()."""
        return self._trace_error

    @property
    def mode(self) -> str:
        return self._mode

    @property
    def stop_generation(self) -> int:
        """Zählt STOP-Aufrufe auch ohne Moduswechsel."""
        return self._stop_generation

    def watchdog_stop(self):
        """Zeitfehler des Zyklustreibers unter dessen Sperre wie einen Scanfehler halten."""
        self.set_mode("STOP")
        self._scan_error = "Zyklusüberwachung: Simulatortakt ausgefallen."
        self._scan_error_code = "TIME"

    def set_mode(self, mode, *, expected_stop_generation=None):
        if not isinstance(mode, str) or mode not in ("RUN", "STOP"):
            raise ValueError("Modus muss RUN oder STOP sein")
        # Nur die Moduswechsel gegeneinander schützen. Scans, Projekt und
        # Prozessabbild bleiben unter der externen Synchronisation des Aufrufers.
        with self._mode_change:
            if (mode == "RUN" and expected_stop_generation is not None
                    and expected_stop_generation != self._stop_generation):
                raise ValueError("Runtime-STOP vor dem RUN-Wechsel erkannt.")
            self._change_mode(mode)

    def _change_mode(self, mode):
        self._mode = mode
        if mode == "STOP":
            self._stop_generation += 1
            self._outputs = dict.fromkeys(self._addresses, 0)
            if self._sfc_cursor is not None:
                self._sfc_cursor = self._instructions.initial, None
            # _locals enthält nur übernommene Werte, nie die Arbeitskopie eines Scans.
            self._locals = (self._local_initial | self.retained_values()
                            if self._retained_names else self._local_initial)
            self._last_scan_ns = None
            self._observation = None
            self._observation_clock_ns = None
        else:
            self._scan_error = self._scan_error_code = None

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

    @property
    def input_recipe_available(self) -> bool:
        return (self._mode == "STOP" and self._scan_error is None and self._graph is None
                and any(port == "I" for _, _, port, _ in self._symbols))

    def apply_input_recipe(self, expected: dict[int, int], values: dict[str, bool], *, allow_commit=None) -> bool:
        """Übernimmt unter der Sperre des Aufrufers nur die benannten Simulator-Eingänge."""
        if not self.input_recipe_available:
            return False
        if (type(expected) is not dict or len(expected) != len(self._addresses)
                or any(type(address) is not int or type(word) is not int or not 0 <= word <= 0xFFFF
                       for address, word in expected.items()) or tuple(expected) != self._addresses):
            raise ValueError("Rezept benötigt das vollständige Eingangsabbild in Stationsreihenfolge.")
        symbols = tuple((name, address, bit) for name, address, port, bit in self._symbols if port == "I")
        if (type(values) is not dict or len(values) != len(symbols)
                or any(type(name) is not str or type(value) is not bool for name, value in values.items())
                or tuple(values) != tuple(name for name, _, _ in symbols)):
            raise ValueError("Rezept benötigt genau alle Eingangssymbole in Projektreihenfolge mit BOOL-Werten.")
        if expected != self._inputs:
            return False
        pending = self._inputs.copy()
        for name, address, bit in symbols:
            mask = 1 << bit
            if values[name]:
                pending[address] |= mask
            else:
                pending[address] &= ~mask
        # Optionaler Dienstvorbehalt nach dem Aufbau der privaten Kopie.
        if allow_commit is not None and allow_commit() is not True:
            return False
        self._inputs = pending
        return True

    def set_program(self, text, *, symbols=_KEEP_SYMBOLS):
        if self._mode != "STOP":
            raise ValueError("Programmänderungen sind nur in STOP erlaubt")
        if self._graph is not None:
            language, _ = self._graph
            raise ValidationError(f"{language} kann nur durch ein vollständiges ST-Projekt ersetzt werden.", "program")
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
            self._scan_error = self._scan_error_code = None
            return
        parser = _Parser(text, self._addresses, mapping)
        local_initial, block_types, retained_names, definitions = None, {}, (), _NO_POUS
        if parser.token in _POU_END:
            pou_parser = _PouParser(text, self._addresses, mapping)
            instructions, local_initial, block_types, retained_names, definitions = pou_parser.compile_with_pous()
        elif parser.token == "VAR":
            local_parser = _LocalParser(text, self._addresses, mapping)
            instructions, local_initial, block_types, retained_names = local_parser.compile_with_locals()
        else:
            instructions = parser.compile()
        self._program = text
        self._symbols = mapping
        self._instructions = instructions
        self._native_scan = None
        self._local_initial = self._locals = local_initial
        self._definitions = definitions
        self._block_types = block_types
        self._retained_names = retained_names
        self._scan_error = self._scan_error_code = None

    def set_graph(self, graph, *, symbols):
        """Übernimmt ein vollständig geprüftes KOP-, FUP- oder SFC-Programm; nur in STOP."""
        if self._mode != "STOP":
            raise ValidationError("Programmänderungen sind nur in STOP erlaubt.", "graph")
        mapping = _validate_symbols(symbols, self._addresses, strict=True)
        language = graph.get("language") if type(graph) is dict else None
        compilers = {"KOP": compile_kop, "FUP": compile_fup, "SFC": compile_sfc}
        if type(language) is not str or language not in compilers:
            raise ValidationError("Graph: language muss KOP, FUP oder SFC sein.", "graph")
        try:
            snapshot, instructions = compilers[language](graph, self._addresses, mapping)
        except GraphError as exc:
            raise ValidationError(str(exc), "graph") from exc
        self._program = ""
        self._graph = language, snapshot
        self._symbols = mapping
        self._instructions = instructions
        self._native_scan = None
        self._sfc_cursor = (instructions.initial, None) if language == "SFC" else None
        self._local_initial = self._locals = None
        self._definitions = _NO_POUS
        self._block_types = {}
        self._retained_names = ()
        self._scan_error = self._scan_error_code = None


def _profile_runtime(source, port_bits):
    """Interner Kern für ein bereits geprüftes DP-Prüfprofil, nie für Simulatorprojekte."""
    if type(source) is not str or len(source) > _MAX_PROGRAM_LENGTH:
        raise ValidationError("Ungültiger oder zu langer ST-Text.", "program")
    addresses = tuple(a for a, port in port_bits if port == "I")
    instructions = _Parser(source, addresses, port_bits=port_bits).compile()
    targets = {(address, mask) for address, mask, _ in instructions}
    if not instructions or len(targets) != len(instructions):
        raise ValidationError("Mindestens eine Zuweisung und nur ein Schreiber je Ausgang.", "program")
    core = Runtime.__new__(Runtime)
    core._addresses = addresses
    core._init_state(monotonic_ns)
    core._input_limits = {a: (1 << port_bits[a, "I"]) - 1 for a in addresses}
    core._output_limits = {a: (1 << port_bits[a, "Q"]) - 1 for a in addresses}
    core._profile_widths = tuple(port_bits[a, "I"] // 8 for a in addresses)
    core._program = source
    core._instructions = instructions
    return core


class _BenchScan:
    """Auftragsgebundene Auswertung; nur Wire entscheidet über Freigabe und Senden."""

    def __init__(self, program):
        if type(program) is not _BenchProgram:
            raise TypeError("Kompiliertes Prüfstandsprogramm erforderlich.")
        # Separater, fester Aufbau aus geprüftem IR. Der öffentliche Simulator-
        # Konstruktor sperrt Master S2 weiterhin; kein neues Laden oder Remapping.
        runtime = Runtime.__new__(Runtime)
        runtime._addresses = _BENCH_ADDRESSES
        runtime._init_state(monotonic_ns)
        runtime._program = program.source
        runtime._instructions = program.instructions
        self._runtime = runtime
        self._started = self._ended = False

    def __call__(self, sample):
        if self._ended:
            raise RuntimeError("Prüfstandslauf ist beendet.")
        runtime = self._runtime
        try:
            _check_bench_sample(sample)
            if not self._started:
                # Wire ruft erst nach bestätigter Ruhelage mit einem zyklischen Sample auf.
                self._started = True
                runtime.set_mode("RUN")
            if runtime.mode != "RUN":
                raise RuntimeError("Prüfstandslauf ist gestoppt.")
            # S2-Eingänge werden nicht gelesen; das vollständige Abbild setzt sie auf null.
            outputs = runtime.scan({2: 0, 3: sample})
            if (type(outputs) is not dict or len(outputs) != 2
                    or any(type(address) is not int for address in outputs)
                    or type(command := outputs.get(2)) is not int or command not in (0, 1)
                    or type(unused := outputs.get(3)) is not int or unused != 0):
                raise ValueError("Ungültiges Ausgangsabbild.")
            if self._ended or runtime.mode != "RUN":
                raise RuntimeError("Prüfstandslauf ist gestoppt.")
            return bool(command)
        except BaseException:
            self.finish()
            raise

    def finish(self):
        self._ended = True
        if self._runtime.mode != "STOP":
            self._runtime.set_mode("STOP")
