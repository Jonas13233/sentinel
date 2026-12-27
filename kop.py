"""Validiert das Simulator-KOP-Profil und erstellt einen gegliederten Scanplan."""

import re


MAX_OPERAND_LENGTH = 64
_MAX_RUNGS = 16
_MAX_SECTIONS = 16
_MAX_BRANCHES = 8
_MAX_BRANCH_CONTACTS = 8
_MAX_RUNG_CONTACTS = 64
_ADDRESS = re.compile(r"S(0|[1-9][0-9]{0,2})\.([IQ])(0|[1-9][0-9]?)")
_ALIAS = re.compile(r"[A-Z_][A-Z0-9_]*")


class GraphError(ValueError):
    """Ungültiges Element mit seiner Position im Graphen."""


def _require_fields(value, fields, location, message):
    if (type(value) is not dict or len(value) != len(fields)
            or any(type(key) is not str for key in value) or value.keys() != fields):
        raise GraphError(f"{location}: {message}")


def _require_group(value, limit, location, members):
    if type(value) is not list or not 1 <= len(value) <= limit:
        raise GraphError(f"{location}: 1 bis {limit} {members} als Liste erforderlich.")


def resolve_operand(operand, port, addresses, aliases, location):
    """Löst einen KOP-/FUP-Operanden als Paar (Station, Bitmaske) auf."""
    if (type(operand) is not str or not 1 <= len(operand) <= MAX_OPERAND_LENGTH
            or not operand.isascii()):
        raise GraphError(f"{location}: Operand muss aus 1 bis {MAX_OPERAND_LENGTH} ASCII-Zeichen bestehen.")
    key = operand.upper()
    match = _ADDRESS.fullmatch(key)
    if match is not None:
        address, actual_port, bit = int(match[1]), match[2], int(match[3])
        if not 0 <= address <= 125 or not 0 <= bit <= 15:
            raise GraphError(f"{location}: Stationsadresse muss zwischen 0 und 125, Bit zwischen 0 und 15 liegen.")
    elif _ALIAS.fullmatch(key):
        if key not in aliases:
            raise GraphError(f"{location}: Unbekannter Alias in der Symboltabelle.")
        address, actual_port, bit = aliases[key]
    else:
        raise GraphError(f"{location}: Signaladresse ohne führende Nullen oder Alias erwartet.")
    if address not in addresses:
        raise GraphError(f"{location}: Station S{address} ist nicht konfiguriert.")
    if actual_port != port:
        signal = "einen Ausgang (Q)" if port == "Q" else "einen Eingang (I)"
        raise GraphError(f"{location}: Operand muss {signal} bezeichnen.")
    return address, 1 << bit


def compile_graph(graph, addresses, symbols):
    """Liefert eine unveränderliche Graphkopie und Scan-Anweisungen aus geprüften Operanden."""
    _require_fields(graph, {"language", "rungs"}, "KOP-Graph", "Genau language und rungs erforderlich.")
    language = graph["language"]
    if type(language) is not str or language != "KOP":
        raise GraphError("KOP-Graph: language muss KOP sein.")
    rungs = graph["rungs"]
    _require_group(rungs, _MAX_RUNGS, "KOP-Graph", "Netzwerke")
    addresses = frozenset(addresses)
    aliases = {name.upper(): (address, port, bit) for name, address, port, bit in symbols}
    snapshot, instructions, coils = [], [], {}
    for number, rung in enumerate(rungs, 1):
        location = f"Netzwerk {number}"
        _require_fields(rung, {"coil", "sections"}, location, "Genau coil und sections erforderlich.")
        coil = rung["coil"]
        target = resolve_operand(coil, "Q", addresses, aliases, f"{location}, Spule")
        if target in coils:
            raise GraphError(f"{location}, Spule: Ausgang ist bereits in Netzwerk {coils[target]} als Spule belegt.")
        coils[target] = number
        sections = rung["sections"]
        _require_group(sections, _MAX_SECTIONS, location, "Abschnitte")
        plan_sections, copied_sections, contacts = [], [], 0
        for section_index, section in enumerate(sections, 1):
            at_section = f"{location}, Abschnitt {section_index}"
            _require_fields(section, {"branches"}, at_section, "Genau branches erforderlich.")
            branches = section["branches"]
            _require_group(branches, _MAX_BRANCHES, at_section, "Zweige")
            plan_branches, copied_branches = [], []
            for branch_index, branch in enumerate(branches, 1):
                at_branch = f"{at_section}, Zweig {branch_index}"
                _require_group(branch, _MAX_BRANCH_CONTACTS, at_branch, "Kontakte")
                plan_contacts, copied_contacts = [], []
                for contact_index, contact in enumerate(branch, 1):
                    at_contact = f"{at_branch}, Kontakt {contact_index}"
                    contacts += 1
                    if contacts > _MAX_RUNG_CONTACTS:
                        raise GraphError(f"{at_contact}: Höchstens {_MAX_RUNG_CONTACTS} Kontakte je Netzwerk.")
                    _require_fields(contact, {"operand", "negated"}, at_contact, "Genau operand und negated erforderlich.")
                    operand, negated = contact["operand"], contact["negated"]
                    if type(negated) is not bool:
                        raise GraphError(f"{at_contact}: negated muss ein boolescher Wert sein (true oder false).")
                    signal = resolve_operand(operand, "I", addresses, aliases, at_contact)
                    plan_contacts.append((*signal, negated))
                    copied_contacts.append((operand, negated))
                plan_branches.append(tuple(plan_contacts))
                copied_branches.append(tuple(copied_contacts))
            plan_sections.append(tuple(plan_branches))
            copied_sections.append(tuple(copied_branches))
        instructions.append((*target, tuple(plan_sections)))
        snapshot.append((coil, tuple(copied_sections)))
    return tuple(snapshot), tuple(instructions)


def graph_state(snapshot):
    """Erzeugt aus dem geprüften Graphen eine unabhängige JSON-fähige Kopie."""
    return {"language": "KOP", "rungs": [
        {"coil": coil, "sections": [
            {"branches": [[{"operand": operand, "negated": negated}
                           for operand, negated in branch] for branch in branches]}
            for branches in sections]}
        for coil, sections in snapshot
    ]}


def scan_plan(plan, inputs, outputs):
    """Setzt die Spulen und erfasst dabei den Stromfluss in Graphreihenfolge."""
    rungs = []
    for target, mask, sections in plan:
        supply = True
        observed_sections = []
        for branches in sections:
            section_flow = False
            observed_branches = []
            for contacts in branches:
                flow = supply
                observed_contacts = []
                for address, input_mask, negated in contacts:
                    # Auch hinter einer Unterbrechung wird der echte Rohwert erfasst.
                    value = bool(inputs[address] & input_mask)
                    flow = flow and (value != negated)
                    observed_contacts.append((value, flow))
                observed_branches.append(tuple(observed_contacts))
                section_flow = section_flow or flow
            observed_sections.append((tuple(observed_branches), section_flow))
            supply = section_flow
        if supply:
            outputs[target] |= mask
        rungs.append((tuple(observed_sections), supply))
    return tuple(rungs)


def observation_state(rungs, plan=None):
    """Kopiert die unveränderliche Scanprobe in JSON-fähige Listen und Objekte."""
    if rungs and type(rungs[0]) is bool:
        # Flache Rust-Probe: nur die Form aus dem Plan ergänzen.
        # Keine Eingänge lesen und nichts ein zweites Mal auswerten.
        values = iter(rungs)
        result = []
        for _, _, sections in plan:
            rows = []
            for branches in sections:
                paths = [[{"value": next(values), "flow": next(values)} for _ in branch]
                         for branch in branches]
                rows.append({"flow": next(values), "branches": paths})
            result.append({"coil": rows[-1]["flow"], "sections": rows})
        return result
    return [
        {"coil": coil, "sections": [
            {"flow": section_flow, "branches": [
                [{"value": value, "flow": flow} for value, flow in branch]
                for branch in branches]}
            for branches, section_flow in sections]}
        for sections, coil in rungs
    ]
