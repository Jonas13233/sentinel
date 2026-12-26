"""Reiner SPS-Simulator; der Aufrufer synchronisiert Zugriffe extern."""

from __future__ import annotations

import re
from collections.abc import Mapping
from time import monotonic_ns, perf_counter


_ADDRESSES = (5, 6)
_BITS = 16
_MAX_PROGRAM_LENGTH = 65536
_MAX_EXPRESSION_STEPS = 256
_MAX_PROGRAM_STEPS = 65536
_MAX_NESTING = 32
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

    def error(self, expected):
        line = self.source.count("\n", 0, self.offset) + 1
        column = self.offset - self.source.rfind("\n", 0, self.offset)
        found = "Programmende" if self.token is None else repr(self.token[:40])
        raise ValidationError(f"{expected}; gefunden: {found}", "program", line=line, column=column)

    def accept(self, token):
        if self.token != token:
            return False
        self.advance()
        return True

    def expect(self, token):
        if not self.accept(token):
            self.error(f"{token!r} erwartet")

    def symbol_token(self):
        return self.symbols and _IDENTIFIER.fullmatch(self.source, self.offset, self.end)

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
        elif (self.token or "").startswith("S") or self.symbol_token():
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
        total_steps = 0
        while self.token is not None:
            target, mask = self.reference("Q")
            self.expect(":=")
            steps = []
            self.expression(steps)
            # Jeder Schritt belegt ein eigenes Quelltoken (Zuweisung: ':=').
            # Damit schränkt das Gesamtbudget gültige V1/V2-Texte nicht weiter ein.
            total_steps += 1 + len(steps)
            if total_steps > _MAX_PROGRAM_STEPS:
                self.error(f"Programm zu komplex (höchstens {_MAX_PROGRAM_STEPS} Schritte)")
            self.expect(";")
            instructions.append((target, mask, tuple(steps)))
        return tuple(instructions)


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
            if running:
                for target, mask, steps in self._instructions:
                    if _evaluate(steps, inputs):
                        outputs[target] |= mask
                    else:
                        outputs[target] &= ~mask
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
        if self._scan_error is not None:
            state["scan_error"] = self._scan_error
        return state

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
        instructions = _Parser(text, self._addresses, mapping).compile()
        self._program = text
        self._symbols = mapping
        self._instructions = instructions
        self._scan_error = None
