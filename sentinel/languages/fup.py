"""Validiert FUP-Simulatorprogramme und übersetzt sie in einen linearen Scanplan."""

from sentinel.languages.kop import GraphError, resolve_operand


_MAX_NODES = 64
_MAX_WIRES = 128
_MAX_ID = 65535
_GRID_MAX = 15
_NODE_FIELDS = {"id", "type", "x", "y"}
_INPUT_PINS = {"IN": 0, "OUT": 1, "NOT": 1, "AND": 2, "OR": 2}
_OPERAND_PORT = {"IN": "I", "OUT": "Q"}


def _require_fields(value, fields, location, message):
    if (type(value) is not dict or len(value) != len(fields)
            or any(type(key) is not str for key in value) or value.keys() != fields):
        raise GraphError(f"{location}: {message}")


def _read_int(value, name, minimum, maximum, location):
    if type(value) is not int or not minimum <= value <= maximum:
        raise GraphError(f"{location}: {name} muss eine Ganzzahl von {minimum} bis {maximum} sein.")
    return value


def _topological_order(drivers):
    # Die DFS-Tiefe ist durch die höchstens 64 Blöcke begrenzt; ein Ausgangs-
    # signal wird auch bei mehreren Abnehmern nur einmal im Plan abgelegt.
    active, done, order = set(), set(), []

    def visit(block):
        active.add(block)
        for pin, driver in enumerate(drivers[block]):
            if driver is None:
                continue
            source, wire = driver
            if source in active:
                raise GraphError(f"Leitung {wire}, Block {block}, Pin {pin}: Zyklus im FUP-Graphen.")
            if source not in done:
                visit(source)
        active.remove(block)
        done.add(block)
        order.append(block)

    for block in drivers:
        if block not in done:
            visit(block)
    return order


def compile_graph(graph, addresses, symbols):
    """Liefert eine unveränderliche Graphkopie und genau einen Schritt pro Block."""
    _require_fields(graph, {"language", "nodes", "wires"}, "FUP-Graph",
                    "Genau language, nodes und wires erforderlich.")
    if type(graph["language"]) is not str or graph["language"] != "FUP":
        raise GraphError("FUP-Graph: language muss FUP sein.")
    raw_nodes, raw_wires = graph["nodes"], graph["wires"]
    if type(raw_nodes) is not list or not 1 <= len(raw_nodes) <= _MAX_NODES:
        raise GraphError(f"FUP-Graph: 1 bis {_MAX_NODES} Blöcke als Liste erforderlich.")
    if type(raw_wires) is not list or len(raw_wires) > _MAX_WIRES:
        raise GraphError(f"FUP-Graph: 0 bis {_MAX_WIRES} Leitungen als Liste erforderlich.")

    nodes, cells, drivers = {}, {}, {}
    for number, node in enumerate(raw_nodes, 1):
        location = f"Blockposition {number}"
        if type(node) is not dict or any(type(key) is not str for key in node):
            raise GraphError(f"{location}: Blockobjekt mit benannten Feldern erforderlich.")
        block = _read_int(node.get("id"), "id", 1, _MAX_ID, location)
        location = f"Block {block}"
        if block in nodes:
            raise GraphError(f"{location}: Doppelte Block-ID an Position {number}.")
        kind = node.get("type")
        if type(kind) is not str or kind not in _INPUT_PINS:
            raise GraphError(f"{location}: type muss IN, OUT, NOT, AND oder OR sein.")
        if kind in _OPERAND_PORT:
            _require_fields(node, _NODE_FIELDS | {"operand"}, location,
                            "Genau id, type, x, y und operand erforderlich.")
        else:
            _require_fields(node, _NODE_FIELDS, location, "Genau id, type, x und y erforderlich.")
        x = _read_int(node["x"], "x", 0, _GRID_MAX, location)
        y = _read_int(node["y"], "y", 0, _GRID_MAX, location)
        if (x, y) in cells:
            raise GraphError(f"{location}: Rasterzelle ({x}, {y}) ist schon durch Block {cells[x, y]} belegt.")
        cells[x, y] = block
        nodes[block] = (kind, x, y, node.get("operand"))
        drivers[block] = [None] * _INPUT_PINS[kind]

    wires = []
    for number, wire in enumerate(raw_wires, 1):
        location = f"Leitung {number}"
        _require_fields(wire, {"from", "to", "pin"}, location, "Genau from, to und pin erforderlich.")
        source = _read_int(wire["from"], "from", 1, _MAX_ID, location)
        target = _read_int(wire["to"], "to", 1, _MAX_ID, location)
        pin = _read_int(wire["pin"], "pin", 0, 1, f"{location}, Block {target}")
        location = f"{location}, Block {target}, Pin {pin}"
        if source not in nodes:
            raise GraphError(f"{location}: Quellblock {source} ist unbekannt.")
        if target not in nodes:
            raise GraphError(f"{location}: Zielblock ist unbekannt.")
        if source == target:
            raise GraphError(f"{location}: Selbstverbindung ist nicht erlaubt.")
        if nodes[source][0] == "OUT":
            raise GraphError(f"{location}: OUT-Block {source} hat keinen Ausgangspin.")
        if pin >= len(drivers[target]):
            raise GraphError(f"{location}: Der Zielblock hat diesen Eingangspin nicht.")
        if (first := drivers[target][pin]) is not None:
            raise GraphError(f"{location}: Eingangspin ist bereits durch Leitung {first[1]} belegt.")
        drivers[target][pin] = (source, number)
        wires.append((source, target, pin))

    order = _topological_order(drivers)
    used = {block for block, (kind, _, _, _) in nodes.items() if kind == "OUT"}
    if not used:
        raise GraphError("FUP-Graph: Mindestens ein OUT-Block ist erforderlich.")
    for block, pins in drivers.items():
        for pin, driver in enumerate(pins):
            if driver is None:
                raise GraphError(f"Block {block}, Pin {pin}: Eingangspin ist nicht angeschlossen.")
    for block in reversed(order):
        if block in used:
            used.update(source for source, _ in drivers[block])
    addresses = frozenset(addresses)
    aliases = {name.upper(): (address, port, bit) for name, address, port, bit in symbols}
    resolved, coils = {}, {}
    for block, (kind, _, _, operand) in nodes.items():
        if block not in used:
            raise GraphError(f"Block {block}: Trägt zu keinem OUT-Block bei.")
        if kind in _OPERAND_PORT:
            signal = resolve_operand(operand, _OPERAND_PORT[kind], addresses, aliases, f"Block {block}")
            if kind == "OUT":
                if signal in coils:
                    raise GraphError(f"Block {block}: Ausgang ist bereits durch Block {coils[signal]} belegt.")
                coils[signal] = block
            resolved[block] = signal

    # In topologischer Reihenfolge auswerten, Werte aber in Graphreihenfolge ablegen.
    slots = {block: index for index, block in enumerate(nodes)}
    plan = tuple((slots[block], nodes[block][0], resolved.get(block, ()) +
                  tuple(slots[source] for source, _ in drivers[block])) for block in order)
    snapshot = (tuple((block, *node) for block, node in nodes.items()), tuple(wires))
    return snapshot, plan


def graph_state(snapshot):
    """Erzeugt eine unabhängige Kopie in ursprünglicher Block- und Leitungsreihenfolge."""
    raw_nodes, raw_wires = snapshot
    nodes = []
    for block, kind, x, y, operand in raw_nodes:
        node = {"id": block, "type": kind, "x": x, "y": y}
        if operand is not None:
            node["operand"] = operand
        nodes.append(node)
    return {"language": "FUP", "nodes": nodes, "wires": [
        {"from": source, "to": target, "pin": pin} for source, target, pin in raw_wires
    ]}


def scan_plan(plan, inputs, outputs):
    """Erzeugt das lokale Ausgangsabbild und liefert die Blockwerte desselben Scans."""
    slots = [False] * len(plan)
    for slot, kind, args in plan:
        if kind == "IN":
            address, mask = args
            slots[slot] = bool(inputs[address] & mask)
        elif kind == "OUT":
            address, mask, source = args
            slots[slot] = slots[source]
            # Alle Ziele sind eindeutig und das Abbild ist zu Scanbeginn null.
            if slots[slot]:
                outputs[address] |= mask
        elif kind == "NOT":
            slots[slot] = not slots[args[0]]
        elif kind == "AND":
            slots[slot] = slots[args[0]] and slots[args[1]]
        else:  # OR
            slots[slot] = slots[args[0]] or slots[args[1]]
    return tuple(slots)


def observation_state(snapshot, slots):
    """Kopiert die Scanprobe in ursprünglicher Blockreihenfolge (auch OUT)."""
    return [{"id": node[0], "value": value} for node, value in zip(snapshot[0], slots)]
