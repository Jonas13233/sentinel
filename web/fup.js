"use strict";

// The graph is the only program. The host owns the draft, API and runtime.
(() => {
  const SIZE = 16, MAX_NODES = 64, MAX_WIRES = 128, MAX_ID = 65535;
  const W = 156, H = 112, TRACK_STEP = 6;
  const INPUT_X = 24, OUTPUT_X = 132, OUTPUT_Y = 64;
  const TRUNK_X = OUTPUT_X + 15, ENTRY_X = INPUT_X - 15, BUS_Y = 24;
  const types = {
    IN: { title: "Eingang", glyph: "I", pins: [], port: "I" },
    NOT: { title: "NICHT", glyph: "1", pins: [64] },
    AND: { title: "UND", glyph: "&", pins: [47, 81] },
    OR: { title: "ODER", glyph: "≥1", pins: [47, 81] },
    OUT: { title: "Ausgang", glyph: "=", pins: [64], port: "Q" },
  };
  const identifier = /^[A-Za-z_][A-Za-z0-9_]{0,63}(?![\s\S])/;
  const channel = /^[Ss]([0-9]|[1-9][0-9]|1[01][0-9]|12[0-5])\.([IiQq])([0-9]|1[0-5])(?![\s\S])/;
  // Match KOP and the shared symbol table, including reserved station names.
  const reserved = new Set(`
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
  `.trim().split(/\s+/));
  const signalName = (address, port, bit) => `S${address}.${port}${bit}`;
  const cellKey = (x, y) => y * SIZE + x;
  const pinKey = (id, pin) => `${id}:${pin}`;
  const blockName = (id) => `Block #${id}`;
  const wireName = ({ from, to, pin }) => `${blockName(from)} → ${blockName(to)}, Pin ${pin}`;
  const boolText = (bit) => bit ? "TRUE" : "FALSE";
  const integer = (value, min, max) => Number.isInteger(value) && value >= min && value <= max;

  function fail(where, message) {
    const error = new Error(`${where}: ${message}`);
    error.field = "graph";
    throw error;
  }

  function fields(value, names, where) {
    if (!value || Object.prototype.toString.call(value) !== "[object Object]"
        || Reflect.ownKeys(value).length !== names.length || !names.every((name) => Object.hasOwn(value, name))) {
      fail(where, `Genau diese Felder sind erforderlich: ${names.join(", ")}.`);
    }
  }

  function list(value, min, max, label) {
    if (!Array.isArray(value) || value.length < min || value.length > max
        || Reflect.ownKeys(value).length !== value.length + 1) {
      fail("Funktionsplan", `${label}: Eine vollständige Liste mit ${min} bis ${max} Einträgen ist erforderlich.`);
    }
    return Array.from({ length: value.length }, (_, i) => {
      if (!Object.hasOwn(value, i)) fail("Funktionsplan", `${label}: Eintrag ${i + 1} fehlt.`);
      return value[i];
    });
  }

  function operandProblem(value, port) {
    if (typeof value !== "string" || value.length > 64) return "Operand muss Text mit höchstens 64 Zeichen sein.";
    const direct = channel.exec(value);
    if (direct) {
      return direct[2].toUpperCase() === port ? null : port === "I" ? "Ein Eingang ist erforderlich." : "Ein Ausgang ist erforderlich.";
    }
    return identifier.test(value) ? null
      : `ASCII-Symbolname oder ${port === "I" ? "Eingangsadresse (z. B. S5.I0)" : "Ausgangsadresse (z. B. S5.Q0)"} ohne führende Nullen erforderlich.`;
  }

  function normalize(graph) {
    fields(graph, ["language", "nodes", "wires"], "Funktionsplan");
    if (graph.language !== "FUP") fail("Funktionsplan", 'Sprache muss "FUP" sein.');
    const byId = new Map(), cells = new Map(), outgoing = new Map(), driven = new Set();
    const nodes = list(graph.nodes, 1, MAX_NODES, "Blöcke").map((node, i) => {
      const at = integer(node?.id, 1, MAX_ID) ? blockName(node.id) : `Block an Position ${i + 1}`;
      if (typeof node?.type !== "string" || !Object.hasOwn(types, node.type)) fail(at, "Unbekannter Blocktyp.");
      const { id, type, x, y, operand } = node;
      const { port } = types[type];
      fields(node, port ? ["id", "type", "x", "y", "operand"] : ["id", "type", "x", "y"], at);
      if (!integer(id, 1, MAX_ID)) fail(at, `ID muss eine Ganzzahl von 1 bis ${MAX_ID} sein.`);
      if (byId.has(id)) fail(at, "Block-ID ist mehrfach vergeben.");
      if (!integer(x, 0, SIZE - 1) || !integer(y, 0, SIZE - 1)) fail(at, "Spalte und Zeile müssen Ganzzahlen von 0 bis 15 sein.");
      const cell = cellKey(x, y);
      if (cells.has(cell)) fail(at, `Rasterzelle (${x}, ${y}) ist schon durch ${blockName(cells.get(cell))} belegt.`);
      if (port) {
        const problem = operandProblem(operand, port);
        if (problem) fail(at, problem);
      }
      const copy = { id, type, x: x + 0, y: y + 0, ...(port ? { operand } : {}) };
      byId.set(id, copy);
      cells.set(cell, id);
      outgoing.set(id, []);
      return copy;
    });
    const wires = list(graph.wires, 0, MAX_WIRES, "Leitungen").map((wire, i) => {
      const pos = `Leitung ${i + 1}`;
      fields(wire, ["from", "to", "pin"], pos);
      const { from, to, pin } = wire;
      if (!integer(from, 1, MAX_ID) || !integer(to, 1, MAX_ID)) fail(pos, `Quell- und Ziel-ID müssen Ganzzahlen von 1 bis ${MAX_ID} sein.`);
      if (!byId.has(from)) fail(pos, `Quelle ${blockName(from)} existiert nicht.`);
      if (!byId.has(to)) fail(pos, `Ziel ${blockName(to)} existiert nicht.`);
      if (!integer(pin, 0, types[byId.get(to).type].pins.length - 1)) {
        const pins = types[byId.get(to).type].pins.length;
        fail(`${pos}, ${blockName(to)}`, pins ? `Ungültiger Eingangspin (zulässig: ${pins === 1 ? "0" : "0, 1"}).` : "Dieser Block hat keine Eingangspins.");
      }
      const copy = { from, to, pin: pin + 0 };
      const at = `${pos}, ${wireName(copy)}`;
      if (from === to) fail(at, "Selbstverbindungen sind nicht erlaubt.");
      if (byId.get(from).type === "OUT") fail(at, "OUT ist eine Senke und hat keinen Ausgangspin.");
      const key = pinKey(to, pin);
      if (driven.has(key)) fail(at, "Eingangspin hat bereits einen Treiber.");
      driven.add(key);
      outgoing.get(from).push({ wire: copy, at });
      return copy;
    });
    const active = new Set(), done = new Set();
    function visit(id) {
      if (done.has(id)) return;
      active.add(id);
      for (const { wire, at } of outgoing.get(id)) {
        if (active.has(wire.to)) fail(at, "Die Verbindung bildet einen Zyklus.");
        visit(wire.to);
      }
      active.delete(id);
      done.add(id);
    }
    nodes.forEach(({ id }) => visit(id));
    return { language: "FUP", nodes, wires };
  }

  function configured(addresses) {
    if (!Array.isArray(addresses) || addresses.length < 1 || addresses.length > 125) return [];
    const set = new Set();
    for (const address of addresses) {
      if (!integer(address, 0, 125) || address === 2 || set.has(address)) return [];
      set.add(address);
    }
    return [...set];
  }

  function create(addresses) {
    const [address] = configured(addresses);
    if (address === undefined) fail("Funktionsplan", "Eine gültige Stationsliste ist erforderlich.");
    return { language: "FUP", nodes: [
      { id: 1, type: "IN", x: 0, y: 0, operand: signalName(address, "I", 0) },
      { id: 2, type: "OUT", x: 1, y: 0, operand: signalName(address, "Q", 0) },
    ], wires: [{ from: 1, to: 2, pin: 0 }] };
  }

  function references(addresses, symbols) {
    const stations = new Set(addresses), names = new Map(), channels = new Map();
    for (const { name, address, port, bit } of symbols) {
      if (typeof name !== "string" || !identifier.test(name)) continue;
      const key = name.toUpperCase();
      const signal = integer(address, 0, 125) && (port === "I" || port === "Q") && integer(bit, 0, 15)
        ? signalName(address, port, bit) : null;
      names.set(key, names.has(key) ? null : { name, address, port, signal });
      if (signal) channels.set(signal, (channels.get(signal) ?? 0) + 1);
    }
    function resolve(text, port) {
      const name = text.toUpperCase(), direct = channel.exec(name);
      if (direct) {
        const address = Number(direct[1]);
        return stations.has(address) ? { signal: name, address } : { problem: `Station ${address} ist nicht konfiguriert.` };
      }
      if (reserved.has(name) || /^S[0-9]+$/.test(name)) return { problem: "Der Symbolname ist reserviert." };
      if (!names.has(name)) return { problem: "Symbol fehlt in der Symboltabelle." };
      const symbol = names.get(name);
      if (!symbol) return { problem: "Der Symbolname ist nicht eindeutig." };
      if (!symbol.signal) return { problem: "Dem Symbol fehlt eine gültige Kanaladresse." };
      if (!stations.has(symbol.address)) return { problem: `Station ${symbol.address} des Symbols ist nicht konfiguriert.` };
      if (symbol.port !== port) return { problem: port === "I" ? "Das Symbol bezeichnet keinen Eingang." : "Das Symbol bezeichnet keinen Ausgang." };
      if (channels.get(symbol.signal) > 1) return { problem: "Die Kanaladresse des Symbols ist mehrfach zugeordnet." };
      return symbol;
    }
    return { resolve, names: [...names.values()].filter(Boolean).map(({ name }) => name) };
  }

  function inspect(graph, refs) {
    const byId = new Map(graph.nodes.map((node) => [node.id, node]));
    const cells = new Map(graph.nodes.map((node) => [cellKey(node.x, node.y), node]));
    const incoming = new Map(graph.wires.map((wire) => [pinKey(wire.to, wire.pin), wire]));
    const outgoing = new Map(graph.nodes.map(({ id }) => [id, []]));
    graph.wires.forEach((wire) => outgoing.get(wire.from).push(wire));
    const problems = [], affected = new Set(), coils = new Map(), used = new Set();
    function issue(message, id, pin) {
      const at = id === undefined ? "" : `${blockName(id)}${pin === undefined ? "" : `, Pin ${pin}`}: `;
      problems.push({ id, pin, text: at + message });
      if (id !== undefined) affected.add(id);
    }
    function contribute(node) {
      if (used.has(node.id)) return;
      used.add(node.id);
      types[node.type].pins.forEach((_, pin) => {
        const wire = incoming.get(pinKey(node.id, pin));
        if (wire) contribute(byId.get(wire.from));
      });
    }
    const outputs = graph.nodes.filter(({ type }) => type === "OUT");
    if (!outputs.length) issue("Mindestens ein OUT-Block fehlt.");
    outputs.forEach(contribute);
    for (const { id, type, operand } of graph.nodes) {
      const { pins, port } = types[type];
      pins.forEach((_, pin) => {
        if (!incoming.has(pinKey(id, pin))) issue("Eingangspin ist nicht verbunden.", id, pin);
      });
      if (!used.has(id)) issue("Block trägt zu keinem OUT bei.", id);
      if (!port) continue;
      const { problem, signal } = refs.resolve(operand, port);
      if (problem) issue(problem, id);
      if (type !== "OUT" || !signal) continue;
      if (!coils.has(signal)) coils.set(signal, []);
      coils.get(signal).push(id);
    }
    for (const [signal, owners] of coils) {
      if (owners.length > 1) owners.forEach((id) => issue(`Ausgang ${signal} ist mehrfach belegt.`, id));
    }
    return { byId, cells, incoming, outgoing, problems, affected, coils };
  }

  // Reuse a lane only for disjoint closed intervals; even endpoints of
  // unrelated nets must not touch. Return the number of lanes actually needed.
  function lanes(entries) {
    const ends = [];
    entries.sort((a, b) => a.lo - b.lo || a.hi - b.hi);
    for (const entry of entries) {
      let lane = ends.findIndex((hi) => hi < entry.lo);
      if (lane < 0) lane = ends.length;
      ends[lane] = entry.hi;
      entry.lane = lane;
    }
    return ends.length;
  }

  function axis(base, before, after = []) {
    const edges = [0], origins = [];
    for (let i = 0; i < SIZE; i++) {
      origins.push(edges[i] + (before[i] ?? 0));
      edges.push(origins[i] + base + (after[i] ?? 0));
    }
    return { edges, origins };
  }

  const extraSpace = (count, capacity) => Math.max(0, count - capacity) * TRACK_STEP;

  function grouped(entries, key) {
    const groups = new Map();
    for (const entry of entries) {
      const k = key(entry);
      if (!groups.has(k)) groups.set(k, []);
      groups.get(k).push(entry);
    }
    return groups;
  }

  function compact(segments) {
    const runs = [];
    for (const [fixed, group] of grouped(segments, (s) => s.fixed)) {
      let run;
      for (const { lo, hi } of group.sort((a, b) => a.lo - b.lo || a.hi - b.hi)) {
        if (run && lo <= run.hi) run.hi = Math.max(run.hi, hi);
        else runs.push(run = { fixed, lo, hi });
      }
    }
    return runs;
  }

  // A net has one trunk right of its source and enters targets from the left.
  // For non-direct taps, one bus per target row runs above the block bodies.
  function layout({ byId, cells, outgoing }) {
    const trunks = [], entries = [], buses = [];
    for (const [id, wires] of outgoing) {
      if (!wires.length) continue;
      const source = byId.get(id), gap = source.x + 1;
      const trunk = { id, source, direct: [], buses: [] };
      const remote = [];
      for (const [to, taps] of grouped(wires, (wire) => wire.to)) {
        const node = byId.get(to);
        const ys = taps.map(({ pin }) => types[node.type].pins[pin]);
        const entry = { node, ys };
        // A direct tap at the shared pin height must not run over a
        // different source's horizontal stub in the preceding cell.
        const neighbor = cells.get(cellKey(source.x, node.y));
        const conflicts = neighbor?.id !== id && outgoing.get(neighbor?.id)?.length && ys.includes(OUTPUT_Y);
        if (node.x === gap && !conflicts) trunk.direct.push(entry);
        else remote.push(entry);
      }
      entries.push(...remote);
      for (const [row, targets] of grouped(remote, (entry) => entry.node.y)) {
        const gaps = [gap, ...targets.map(({ node }) => node.x)];
        const bus = { row, targets, lo: Math.min(...gaps), hi: Math.max(...gaps) };
        trunk.buses.push(bus);
        buses.push(bus);
      }
      trunks.push(trunk);
    }

    // Four bus lanes fit above a block. Reserve more room only in busy rows;
    // then use the real bus and pin heights to assign the vertical lanes.
    const above = [];
    for (const [row, group] of grouped(buses, (bus) => bus.row)) above[row] = extraSpace(lanes(group), 4);
    const rows = axis(H, above);
    for (const trunk of trunks) {
      const y = rows.origins[trunk.source.y] + OUTPUT_Y;
      trunk.y = trunk.lo = trunk.hi = y;
      for (const entry of trunk.direct) {
        entry.ys = entry.ys.map((py) => rows.origins[entry.node.y] + py);
        trunk.lo = Math.min(trunk.lo, ...entry.ys);
        trunk.hi = Math.max(trunk.hi, ...entry.ys);
      }
      for (const bus of trunk.buses) {
        bus.track = rows.origins[bus.row] + BUS_Y - bus.lane * TRACK_STEP;
        trunk.lo = Math.min(trunk.lo, bus.track);
        trunk.hi = Math.max(trunk.hi, bus.track);
        for (const entry of bus.targets) {
          entry.ys = entry.ys.map((py) => rows.origins[bus.row] + py);
          entry.lo = bus.track;
          entry.hi = Math.max(...entry.ys);
        }
      }
    }

    // Each side of a column boundary has room for two lanes at base width.
    // Expand the two sides independently. Tracks grow away from the pin faces
    // without reducing the clearance to the next column or clipping at edges.
    const left = [], right = [];
    for (const [col, group] of grouped(entries, ({ node }) => node.x)) left[col] = extraSpace(lanes(group), 2);
    for (const [col, group] of grouped(trunks, ({ source }) => source.x)) right[col] = extraSpace(lanes(group), 2);
    const columns = axis(W, left, right);
    for (const entry of entries) entry.track = columns.origins[entry.node.x] + ENTRY_X - entry.lane * TRACK_STEP;
    const nets = trunks.map(({ id, source, y, lo, hi, direct, buses, lane }) => {
      const track = columns.origins[source.x] + TRUNK_X + lane * TRACK_STEP;
      const h = [], v = [];
      function line(lines, fixed, a, b) {
        if (a !== b) lines.push({ fixed, lo: Math.min(a, b), hi: Math.max(a, b) });
      }
      line(h, y, columns.origins[source.x] + OUTPUT_X, track);
      for (const { node, ys } of direct) {
        ys.forEach((py) => line(h, py, track, columns.origins[node.x] + INPUT_X));
      }
      for (const { targets, track: py } of buses) {
        const xs = [track, ...targets.map((entry) => entry.track)];
        line(h, py, Math.min(...xs), Math.max(...xs));
        for (const entry of targets) {
          line(v, entry.track, py, entry.hi);
          entry.ys.forEach((pinY) => line(h, pinY, entry.track, columns.origins[entry.node.x] + INPUT_X));
        }
      }
      line(v, track, lo, hi);
      const horizontal = compact(h), vertical = compact(v), junctions = [];
      for (const a of horizontal) for (const b of vertical) {
        if (a.lo <= b.fixed && b.fixed <= a.hi && b.lo <= a.fixed && a.fixed <= b.hi) {
          const degree = Number(a.lo < b.fixed) + Number(a.hi > b.fixed) + Number(b.lo < a.fixed) + Number(b.hi > a.fixed);
          if (degree >= 3) junctions.push([b.fixed, a.fixed]);
        }
      }
      return { id, horizontal, vertical, junctions };
    });
    return { columns, rows, nets };
  }

  // Keep the scan slots separate from both the graph and the routed SVG. The
  // host has already checked scan freshness, identity and actual outputs.
  function copyObservation(sample, graph) {
    if (!graph || sample?.language !== "FUP" || !Number.isSafeInteger(sample.scan_seq) || sample.scan_seq < 1
        || !Number.isSafeInteger(sample.age_ms) || sample.age_ms < 0
        || !Array.isArray(sample.nodes) || sample.nodes.length !== graph.nodes.length) return null;
    const values = new Map();
    for (const [i, { id }] of graph.nodes.entries()) {
      const slot = sample.nodes[i];
      if (slot?.id !== id || typeof slot.value !== "boolean") return null;
      values.set(id, slot.value);
    }
    return { scan: sample.scan_seq, values };
  }

  let mounts = 0;
  function mount(root, onChange, onDraftChange = () => {}) {
    const doc = root.ownerDocument, prefix = `sentinel-fup-${++mounts}`;
    const el = (tag, cls, text) => {
      const elem = doc.createElement(tag);
      if (cls) elem.className = cls;
      if (text !== undefined) elem.textContent = text;
      return elem;
    };
    const svg = (tag, attrs) => {
      const elem = doc.createElementNS("http://www.w3.org/2000/svg", tag);
      for (const [key, value] of Object.entries(attrs)) elem.setAttribute(key, value);
      return elem;
    };
    const writable = () => view?.editable === true && !deferred;
    let view, selected, tool, full = false, focusNodes = new Map(), status, surface, preview, bounds;
    let operandDraft = null, reportedDirty = false, deferred = null, pending = null;
    let notice = "", noticeError = false, drag = null, dropMark = null, destinations = new Map();
    let rasterCursor, coordinateTarget, wireTarget, typeTarget;
    const flowStatus = el("p", "scan-flow-status");
    let mode = null, observation = null, flowTargets = [];

    function bindFlow(elem, source, { badge, labelled = false } = {}) {
      const label = labelled && elem.getAttribute("aria-label");
      const title = labelled && elem.title;
      flowTargets.push((values) => {
        const value = values?.get(source);
        const text = value === undefined ? "" : boolText(value);
        if (value === undefined) {
          if (elem.dataset.flow !== undefined) delete elem.dataset.flow;
        } else if (elem.dataset.flow !== String(value)) elem.dataset.flow = String(value);
        if (badge) {
          if (badge.textContent !== text) badge.textContent = text;
          if (badge.hidden !== !text) badge.hidden = !text;
        }
        if (labelled) {
          const suffix = text ? ` · Wert ${text}` : "";
          if (elem.getAttribute("aria-label") !== label + suffix) elem.setAttribute("aria-label", label + suffix);
          if (elem.title !== title + suffix) elem.title = title + suffix;
        }
      });
    }

    function valueBadge(extra) {
      const badge = el("span", `scan-flow-value ${extra}`);
      badge.hidden = true;
      return badge;
    }

    function paintObservation() {
      if (!view) return;
      // A local redraw can run after expiry but before the host's timer.
      if (observation?.fresh && !observation.fresh()) observation = null;
      const shown = !deferred && !operandDraft ? observation : null;
      const text = shown ? `Online-Stromfluss · Scan #${shown.scan} · TRUE: blau/durchgezogen · FALSE: grau/gestrichelt`
        : mode === "RUN" ? "Kein aktueller Stromfluss" : "";
      if (flowStatus.textContent !== text) flowStatus.textContent = text;
      flowStatus.hidden = !text;
      if (!view.graph) {
        if (text && !flowStatus.parentNode) root.append(flowStatus);
        else if (!text) flowStatus.remove();
      }
      for (const paint of flowTargets) paint(shown?.values);
    }

    function observe(sample, nextMode, fresh) {
      mode = nextMode;
      observation = null;
      if (mode === "RUN" && !deferred && !operandDraft) {
        try {
          observation = copyObservation(sample, view?.graph);
          if (observation) observation.fresh = fresh;
        } catch { /* A bad sample must not interfere with the editor. */ }
      }
      paintObservation();
    }

    function mark(elem, key) {
      elem.dataset.fupFocus = key;
      focusNodes.set(key, elem);
      return elem;
    }

    function button(text, key, handler, cls, disabled = false) {
      const elem = mark(el("button", cls, text), key);
      elem.type = "button";
      elem.disabled = disabled;
      elem.addEventListener("click", handler);
      return elem;
    }

    function label(text, elem, id) {
      const tag = el("label", null, text);
      elem.id = `${prefix}-${id}`;
      tag.htmlFor = elem.id;
      return tag;
    }

    function option(value, text) {
      const elem = el("option", null, text);
      elem.value = value;
      return elem;
    }

    function announce(text, error = false) {
      notice = text;
      noticeError = error;
      if (status) {
        if (status.textContent !== text) status.textContent = text;
        status.dataset.error = String(error);
      }
    }

    function draftMessage() {
      if (deferred) return "Der Funktionsplan hat sich geändert. Die Eingabe gehört zum bisherigen Plan. Mit „Eingabe verwerfen“ zum aktuellen Plan wechseln.";
      return writable() ? "Operand noch nicht übernommen. Bitte „Operand übernehmen“ oder „Eingabe verwerfen“ wählen."
        : "Der Plan ist schreibgeschützt. Die nicht übernommene Eingabe bleibt erhalten.";
    }

    function reportDraft() {
      const dirty = operandDraft !== null;
      if (dirty === reportedDirty) return;
      reportedDirty = dirty;
      onDraftChange(dirty);
    }

    function blockDraft() {
      if (!operandDraft) return false;
      announce(draftMessage(), true);
      return true;
    }

    function discardOperand() {
      if (!operandDraft) return;
      operandDraft = pending = null;
      announce("");
      if (deferred) updateView(deferred);
      else {
        render("operand");
        reportDraft();
      }
    }

    function select(id, focus) {
      if (id !== selected) {
        if (blockDraft()) return;
        selected = id;
        typeTarget = null;
        announce("");
        render(focus);
      } else if (focus) focusNodes.get(focus)?.focus();
    }

    function stage(next, focus, id = selected) {
      if (!writable() || blockDraft()) return;
      tool = next;
      selected = id;
      rasterCursor = coordinateTarget = wireTarget = typeTarget = null;
      announce("");
      render(focus);
    }

    function change(mutate, { id = selected, focus, applying = null } = {}) {
      if (!writable() || (!applying && blockDraft())) return;
      try {
        const candidate = normalize(view.graph);
        mutate(candidate);
        const proposal = normalize(candidate);
        const signature = JSON.stringify(proposal);
        if (signature === view.signature) return announce("Der Funktionsplan bleibt unverändert.");
        pending = { signature, id, focus, applying };
        onChange(proposal);
      } catch (error) {
        pending = null;
        announce(error.message, true);
      }
    }

    function seed(type, id) {
      const { port } = types[type];
      if (!port) return {};
      const station = view.stations[0];
      // Even if address editing is incomplete, a syntactically valid reference
      // can be an unresolved draft. Prefer a free, configured output when possible.
      if (port === "Q") for (const address of view.stations) for (let bit = 0; bit < 16; bit++) {
        const name = signalName(address, port, bit);
        if (!view.coils.get(name)?.some((other) => other !== id)) return { operand: name };
      }
      return { operand: signalName(station ?? 5, port, 0) };
    }

    function receive(source, dest) {
      if (!source || !writable() || blockDraft()) return;
      if (source.kind === "wire") {
        if (dest.kind !== "pin") return announce("Leitung an einem Eingangspin ablegen.", true);
        const { id: to, pin } = dest;
        return change((draft) => draft.wires.push({ from: source.id, to, pin }), { id: to, focus: `in-${to}-${pin}` });
      }
      if (dest.kind !== "cell") return announce("Block auf einer freien Rasterzelle ablegen.", true);
      const { x, y } = dest;
      if (!integer(x, 0, SIZE - 1) || !integer(y, 0, SIZE - 1)) return announce("Rasterkoordinaten müssen zwischen 0 und 15 liegen.", true);
      const occupied = view.cells.get(cellKey(x, y));
      if (occupied) return announce(`Rasterzelle (${x}, ${y}) ist schon durch ${blockName(occupied.id)} belegt.`, true);
      let id = source.id;
      if (source.kind === "new") {
        id = 1;
        while (view.byId.has(id)) id++;
      }
      change((draft) => {
        if (source.kind === "new") draft.nodes.push({ id, type: source.type, x, y, ...seed(source.type) });
        else Object.assign(draft.nodes.find((node) => node.id === id), { x, y });
      }, { id, focus: `node-${id}` });
    }

    function clearDrop() {
      dropMark?.removeAttribute("data-drop");
      dropMark = null;
      preview?.removeAttribute("d");
    }

    function draggable(elem, source) {
      elem.draggable = writable();
      elem.addEventListener("dragstart", (event) => {
        if (!writable() || blockDraft() || !event.dataTransfer) return event.preventDefault();
        drag = source;
        event.dataTransfer.effectAllowed = source.kind === "new" ? "copy" : source.kind === "move" ? "move" : "link";
        event.dataTransfer.setData("application/x-sentinel-fup", source.kind);
        if (surface) surface.dataset.drag = source.kind;
      });
    }

    function finishDrag() {
      drag = null;
      if (surface) delete surface.dataset.drag;
      clearDrop();
    }

    function destination(target, source) {
      if (source.kind === "wire") return target.closest?.(".fup-pin-in");
      return target.closest?.(".fup-cell");
    }

    root.addEventListener("dragover", (event) => {
      if (!drag || !writable() || operandDraft || !surface?.contains(event.target)) return;
      const target = destination(event.target, drag);
      const site = destinations.get(target);
      if (target !== dropMark) clearDrop();
      const allowed = site && (site.kind === "cell" ? !view.cells.has(cellKey(site.x, site.y))
        : site.id !== drag.id && !view.incoming.has(pinKey(site.id, site.pin)));
      if (site) {
        event.preventDefault();
        if (event.dataTransfer) event.dataTransfer.dropEffect = allowed
          ? (drag.kind === "new" ? "copy" : drag.kind === "move" ? "move" : "link") : "none";
        target.dataset.drop = allowed ? "ready" : "busy";
        dropMark = target;
      }
      if (drag.kind === "wire") {
        const { left, top } = surface.getBoundingClientRect();
        const { columns, rows } = view.layout;
        const source = view.byId.get(drag.id), target = site && view.byId.get(site.id);
        const x = columns.origins[source.x] - bounds.left + OUTPUT_X;
        const y = rows.origins[source.y] - bounds.top + OUTPUT_Y;
        const endX = target ? columns.origins[target.x] - bounds.left + INPUT_X : event.clientX - left;
        const endY = target ? rows.origins[target.y] - bounds.top + types[target.type].pins[site.pin] : event.clientY - top;
        preview.setAttribute("d", `M${x} ${y} C${x + 24} ${y},${endX - 24} ${endY},${endX} ${endY}`);
      }
    });
    root.addEventListener("dragleave", (event) => {
      if (event.relatedTarget?.nodeType && surface?.contains(event.relatedTarget)) return;
      clearDrop();
    });
    root.addEventListener("dragend", finishDrag);
    root.addEventListener("drop", (event) => {
      if (!drag || !writable() || !surface?.contains(event.target)) return;
      const source = drag, site = destinations.get(destination(event.target, source));
      event.preventDefault();
      finishDrag();
      if (!site) return;
      receive(source, site);
    });

    function visibleBounds() {
      if (full) return { x0: 0, x1: 15, y0: 0, y1: 15 };
      const xs = view.graph.nodes.map(({ x }) => x), ys = view.graph.nodes.map(({ y }) => y);
      const x0 = Math.min(...xs, 13), y0 = Math.min(...ys, 14);
      return { x0, x1: Math.max(x0 + 2, ...xs), y0, y1: Math.max(y0 + 1, ...ys) };
    }

    function drawing(width, height, { x0, y0, x1, y1 }) {
      const canvas = svg("svg", { class: "fup-wires", width, height, "aria-hidden": "true", focusable: "false" });
      const { left: offsetX, top: offsetY } = bounds;
      const { columns, rows, nets } = view.layout;
      const grid = columns.edges.slice(x0, x1 + 1).map((edge) => `M${edge - offsetX + .5} 0V${height}`)
        .concat(rows.edges.slice(y0, y1 + 1).map((edge) => `M0 ${edge - offsetY + .5}H${width}`));
      canvas.append(svg("path", { d: grid.join(" "), class: "fup-gridlines" }));
      const highlight = tool?.kind === "wire" ? tool.id : selected;
      function netMark(tag, id, attrs) {
        const elem = svg(tag, { ...attrs, "data-net-highlight": String(id === highlight) });
        flowTargets.push((values) => {
          const bit = values?.get(id);
          const value = bit === undefined ? null : String(bit);
          if (elem.getAttribute("data-flow") === value) return;
          if (value === null) elem.removeAttribute("data-flow");
          else elem.setAttribute("data-flow", value);
        });
        canvas.append(elem);
      }
      const horizontal = nets.flatMap(({ id, horizontal }) => horizontal.map((line) => ({ id, ...line })));
      // Cut the vertical only at crossings with another net; same-net elbows
      // must touch. Limit a gap near a same-net junction so it stays connected.
      for (const net of nets) {
        const runs = [];
        for (const { fixed: x, lo, hi } of net.vertical) {
          const cross = horizontal.filter((h) => h.lo <= x && x <= h.hi && lo <= h.fixed && h.fixed <= hi);
          const joints = [lo, hi, ...cross.filter(({ id }) => id === net.id).map(({ fixed }) => fixed)];
          const gaps = cross.filter(({ id }) => id !== net.id).map(({ fixed: y }) => {
            const half = Math.min(2.5, ...joints.map((joint) => Math.abs(joint - y) / 2));
            return [y - half, y + half];
          }).sort((a, b) => a[0] - b[0]);
          let start = lo;
          const draw = (end) => { if (start < end) runs.push(`M${x - offsetX} ${start - offsetY}V${end - offsetY}`); };
          for (const [before, after] of gaps) {
            draw(before);
            start = Math.max(start, after);
          }
          draw(hi);
        }
        if (runs.length) netMark("path", net.id, { d: runs.join(" "), class: "fup-wire fup-wire-vertical" });
      }
      for (const net of nets) {
        const d = net.horizontal.map(({ fixed, lo, hi }) => `M${lo - offsetX} ${fixed - offsetY}H${hi - offsetX}`).join(" ");
        if (d) netMark("path", net.id, { d, class: "fup-wire" });
      }
      for (const net of nets) for (const [x, y] of net.junctions) {
        netMark("circle", net.id, { cx: x - offsetX, cy: y - offsetY, r: 3, class: "fup-junction" });
      }
      preview = svg("path", { class: "fup-wire-preview" });
      canvas.append(preview);
      return canvas;
    }

    function block(node, cell) {
      const { id, type, operand } = node, { title, glyph, pins } = types[type];
      const name = `${blockName(id)} · ${title} (${type})${operand === undefined ? "" : ` · ${operand}`}`;
      const body = button(undefined, `node-${id}`, (event) => select(id,
        event.detail === 0 ? (operand === undefined ? "selection-info" : "operand") : undefined), "fup-block");
      body.title = `${name} · Spalte ${node.x}, Zeile ${node.y}`;
      body.setAttribute("aria-label", body.title);
      body.setAttribute("aria-pressed", String(selected === id));
      body.dataset.issue = String(view.affected.has(id));
      body.append(el("span", "fup-block-title", `#${id} ${type}${view.affected.has(id) ? " !" : ""}`),
        el("span", "fup-glyph", glyph));
      if (operand !== undefined) body.append(el("span", "fup-block-operand", operand));
      const badge = valueBadge("fup-flow-value");
      badge.setAttribute("aria-hidden", "true");
      body.append(badge);
      bindFlow(body, id, { badge, labelled: true });
      cell.append(body);
      draggable(body, { kind: "move", id });
      pins.forEach((pinY, pin) => {
        const connected = view.incoming.get(pinKey(id, pin));
        const elem = button(undefined, `in-${id}-${pin}`, () => {
          if (tool?.kind === "wire" && writable()) receive(tool, { kind: "pin", id, pin });
          else select(id, connected && writable() ? `unlink-${id}-${pin}` : "selection-info");
        }, "fup-pin fup-pin-in");
        elem.append(el("span", "fup-pin-face", String(pin)));
        elem.style.left = `${INPUT_X}px`;
        elem.style.top = `${pinY}px`;
        elem.title = `${name}, Eingangspin ${pin}${connected ? ` von ${blockName(connected.from)}` : " (offen)"}`;
        elem.setAttribute("aria-label", elem.title);
        elem.dataset.pinState = connected ? "linked" : "open";
        if (connected) bindFlow(elem, connected.from, { labelled: true });
        destinations.set(elem, { kind: "pin", id, pin });
        cell.append(elem);
      });
      if (type !== "OUT") {
        const output = button(undefined, `out-${id}`, () => {
          if (!writable()) return select(id, "selection-info");
          if (tool?.kind === "wire" && tool.id === id) return stage(null, `out-${id}`, id);
          stage({ kind: "wire", id }, `out-${id}`, id);
        }, "fup-pin fup-pin-out");
        output.append(el("span", "fup-pin-face", type === "NOT" ? "○" : "›"));
        output.style.left = `${OUTPUT_X}px`;
        output.style.top = `${OUTPUT_Y}px`;
        const count = view.outgoing.get(id).length;
        output.title = `${name}, Ausgangspin · ${count} ${count === 1 ? "Leitung" : "Leitungen"}`;
        output.setAttribute("aria-label", output.title);
        output.setAttribute("aria-pressed", String(tool?.kind === "wire" && tool.id === id));
        bindFlow(output, id, { labelled: true });
        draggable(output, { kind: "wire", id });
        cell.append(output);
      }
    }

    function schematic() {
      const extent = visibleBounds(), { x0, y0, x1, y1 } = extent;
      const { columns, rows } = view.layout;
      const left = columns.edges[x0], top = rows.edges[y0];
      bounds = { left, top };
      const width = columns.edges[x1 + 1] - left, height = rows.edges[y1 + 1] - top;
      const scroll = mark(el("div", "fup-scroll"), "schematic");
      scroll.tabIndex = 0;
      scroll.setAttribute("role", "region");
      scroll.setAttribute("aria-label", `Blockraster · Spalten ${x0} bis ${x1}, Zeilen ${y0} bis ${y1}`);
      surface = el("div", "fup-grid");
      surface.style.width = `${width}px`;
      surface.style.height = `${height}px`;
      surface.dataset.placing = String(tool?.kind === "new" || tool?.kind === "move");
      surface.append(drawing(width, height, extent));
      const empty = [];
      for (let y = y0; y <= y1; y++) for (let x = x0; x <= x1; x++) {
        const key = cellKey(x, y), node = view.cells.get(key);
        const cell = el("div", "fup-cell"), content = el("div", "fup-cell-content");
        const cellLeft = columns.edges[x], cellTop = rows.edges[y];
        cell.style.left = `${cellLeft - left}px`;
        cell.style.top = `${cellTop - top}px`;
        cell.style.width = `${columns.edges[x + 1] - cellLeft}px`;
        cell.style.height = `${rows.edges[y + 1] - cellTop}px`;
        content.style.left = `${columns.origins[x] - cellLeft}px`;
        content.style.top = `${rows.origins[y] - cellTop}px`;
        content.style.width = `${W}px`;
        content.style.height = `${H}px`;
        cell.append(content);
        destinations.set(cell, { kind: "cell", x, y });
        if (node) block(node, content);
        else {
          const add = button("+", `cell-${key}`, () => {
            if (tool?.kind === "new" || tool?.kind === "move") receive(tool, { kind: "cell", x, y });
            else announce("Zuerst einen Block aus der Palette oder „Block verschieben“ wählen.");
          }, "fup-empty", !writable());
          add.title = `Freie Rasterzelle · Spalte ${x}, Zeile ${y}`;
          add.setAttribute("aria-label", add.title);
          empty.push({ key, add });
          content.append(add);
        }
        surface.append(cell);
      }
      const placing = surface.dataset.placing === "true";
      if (!empty.some(({ key }) => key === rasterCursor)) rasterCursor = empty[0]?.key;
      for (const { key, add } of empty) {
        add.tabIndex = placing && key === rasterCursor ? 0 : -1;
        add.addEventListener("focus", () => {
          if (!placing) return;
          const old = focusNodes.get(`cell-${rasterCursor}`);
          if (old) old.tabIndex = -1;
          rasterCursor = key;
          add.tabIndex = 0;
        });
        add.addEventListener("keydown", (event) => {
          const steps = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] };
          if (!Object.hasOwn(steps, event.key)) return;
          event.preventDefault();
          const [dx, dy] = steps[event.key];
          let x = key % SIZE + dx, y = Math.floor(key / SIZE) + dy;
          while (x >= x0 && x <= x1 && y >= y0 && y <= y1) {
            const next = focusNodes.get(`cell-${cellKey(x, y)}`);
            if (next) { next.focus(); break; }
            x += dx;
            y += dy;
          }
        });
      }
      scroll.append(surface);
      return scroll;
    }

    function toolbar() {
      const bar = el("div", "actions fup-toolbar");
      bar.setAttribute("role", "group");
      bar.setAttribute("aria-label", "Funktionsplan-Werkzeuge");
      if (writable()) {
        bar.append(el("strong", null, "Blockpalette"));
        for (const [type, { title }] of Object.entries(types)) {
          const tile = button(`${type} · ${title}`, `palette-${type}`, () => stage({ kind: "new", type }, "position-submit"));
          tile.setAttribute("aria-pressed", String(tool?.kind === "new" && tool.type === type));
          draggable(tile, { kind: "new", type });
          bar.append(tile);
        }
        if (tool) bar.append(button("Werkzeug abbrechen", "cancel", () => stage(null, `node-${selected}`)));
      }
      const toggle = button(full ? "Auf belegten Ausschnitt begrenzen" : "Gesamtes Raster anzeigen", "extent", () => {
        full = !full;
        render("extent");
      });
      toggle.setAttribute("aria-pressed", String(full));
      bar.append(toggle);
      return bar;
    }

    function toolForm() {
      if (!writable() || !tool) return null;
      if (tool.kind === "wire") return connectionForm();
      const form = el("form", "fup-position");
      const free = Array.from({ length: SIZE * SIZE }, (_, key) => key).find((key) => !view.cells.has(key));
      const node = tool.kind === "move" ? view.byId.get(tool.id) : null;
      coordinateTarget ??= node ? [node.x, node.y] : [free % SIZE, Math.floor(free / SIZE)];
      const x = mark(el("select"), "column"), y = mark(el("select"), "row");
      const fields = [x, y];
      fields.forEach((field, i) => {
        for (let n = 0; n < SIZE; n++) field.append(option(n, String(n)));
        field.value = String(coordinateTarget[i]);
        field.addEventListener("change", () => { coordinateTarget[i] = Number(field.value); });
      });
      const apply = mark(el("button", null, node ? "Block hierher verschieben" : "Block hier einsetzen"), "position-submit");
      apply.type = "submit";
      form.addEventListener("submit", (event) => {
        event.preventDefault();
        receive(tool, { kind: "cell", x: Number(x.value), y: Number(y.value) });
      });
      const toRaster = button("Freie Rasterzelle fokussieren", "to-raster", () => focusNodes.get(`cell-${rasterCursor}`)?.focus(), null,
        rasterCursor === undefined);
      form.append(el("strong", null, node ? `${blockName(node.id)} verschieben` : `${tool.type} einsetzen`),
        label("Spalte", x, "column"), x, label("Zeile", y, "row"), y, apply, toRaster);
      return form;
    }

    function connectionForm() {
      const form = el("form", "fup-position");
      const select = mark(el("select"), "wire-target");
      const targets = new Map();
      select.append(option("", "Freien Eingangspin wählen"));
      for (const { id, type, operand } of view.graph.nodes) {
        if (id === tool.id) continue;
        types[type].pins.forEach((_, pin) => {
          const key = pinKey(id, pin);
          if (view.incoming.has(key)) return;
          targets.set(key, { kind: "pin", id, pin });
          select.append(option(key, `${blockName(id)} ${type}${operand ? ` · ${operand}` : ""}, Pin ${pin}`));
        });
      }
      select.disabled = targets.size === 0;
      select.value = targets.has(wireTarget) ? wireTarget : "";
      const apply = mark(el("button", null, "Leitung verbinden"), "connect");
      apply.type = "submit";
      apply.disabled = !select.value;
      select.addEventListener("change", () => {
        wireTarget = select.value;
        apply.disabled = !targets.has(wireTarget);
      });
      form.addEventListener("submit", (event) => {
        event.preventDefault();
        const dest = targets.get(select.value);
        if (tool?.kind === "wire" && dest) receive(tool, dest);
      });
      form.append(label(`Ziel für ${blockName(tool.id)}`, select, "wire-target"), select, apply);
      if (!targets.size) form.append(el("p", "hint", "Kein freier Eingangspin an einem anderen Block."));
      return form;
    }

    function operandEditor(node, summary) {
      const { id, type, operand } = node, { port } = types[type];
      const form = el("form", "fup-operand");
      const input = mark(el("input"), "operand");
      input.type = "text";
      input.value = operandDraft?.value ?? operand;
      input.autocomplete = "off";
      input.spellcheck = false;
      input.setAttribute("aria-describedby", `${summary.id} ${prefix}-status`);
      if (operandDraft?.invalid) input.setAttribute("aria-invalid", "true");
      form.append(label("Operand", input, "operand"), input);
      const revert = button("Eingabe verwerfen", "operand-revert", discardOperand, null, !operandDraft);
      if (!writable()) {
        input.readOnly = true;
        if (operandDraft) form.append(revert);
        return form;
      }
      const options = el("datalist");
      options.id = `${prefix}-suggestions`;
      input.setAttribute("list", options.id);
      const station = view.refs.resolve(operand, port).address ?? view.stations[0];
      if (station !== undefined) for (let bit = 0; bit < 16; bit++) options.append(option(signalName(station, port, bit), ""));
      for (const name of view.refs.names) {
        if (options.children.length >= 80) break;
        if (!view.refs.resolve(name, port).problem) options.append(option(name, ""));
      }
      const apply = mark(el("button", null, "Operand übernehmen"), "operand-apply");
      apply.type = "submit";
      apply.disabled = !operandDraft;
      const current = () => writable() && focusNodes.get("operand") === input;
      function track() {
        if (!current() || input.value === (operandDraft?.value ?? operand)) return;
        pending = null;
        operandDraft = input.value === operand ? null : { value: input.value };
        finishDrag();
        input.removeAttribute("aria-invalid");
        apply.disabled = revert.disabled = !operandDraft;
        announce(operandDraft ? draftMessage() : "");
        reportDraft();
      }
      input.addEventListener("input", track);
      form.addEventListener("submit", (event) => {
        event.preventDefault();
        track();
        if (!current() || !operandDraft) return;
        const applying = operandDraft;
        const problem = operandProblem(applying.value, port);
        if (problem) {
          applying.invalid = true;
          input.setAttribute("aria-invalid", "true");
          input.focus();
          return announce(`${blockName(id)}: ${problem}`, true);
        }
        change((graph) => { graph.nodes.find((item) => item.id === id).operand = applying.value; }, { focus: "operand", applying });
      });
      form.append(options, apply, revert);
      return form;
    }

    function wireList(node) {
      const { id, type } = node;
      const list = el("ul", "fup-connections");
      const edges = types[type].pins.map((_, pin) => ({ pin, wire: view.incoming.get(pinKey(id, pin)) }));
      const outgoing = view.outgoing.get(id);
      function unlink(wire, text, key) {
        const row = el("li");
        const badge = valueBadge("fup-flow-wire-value");
        row.append(el("span", null, text), badge);
        bindFlow(row, wire.from, { badge });
        if (writable()) {
          const cut = button("Trennen", key, () => change((draft) => {
            draft.wires = draft.wires.filter(({ to, pin }) => to !== wire.to || pin !== wire.pin);
          }, { focus: "selection-info" }));
          cut.setAttribute("aria-label", `Leitung ${wireName(wire)} trennen`);
          row.append(cut);
        }
        list.append(row);
      }
      for (const { pin, wire } of edges) {
        if (wire) unlink(wire, `Eingang ${pin}: von ${blockName(wire.from)}`, `unlink-${id}-${pin}`);
        else list.append(el("li", null, `Eingang ${pin}: offen`));
      }
      if (type !== "OUT" && !outgoing.length) list.append(el("li", null, "Ausgang: nicht verbunden"));
      for (const wire of outgoing) unlink(wire, `Ausgang: zu ${blockName(wire.to)}, Pin ${wire.pin}`, `outlink-${wire.to}-${wire.pin}`);
      return list;
    }

    function inspector() {
      const panel = el("section", "fup-inspector");
      const node = view.byId.get(selected), { id, type, operand, x, y } = node;
      const title = el("h4", null, "Blockdetails");
      title.id = `${prefix}-selection`;
      panel.setAttribute("aria-labelledby", title.id);
      const choose = mark(el("select"), "block-picker");
      view.graph.nodes.forEach(({ id, type, operand }) => choose.append(option(id, `#${id} ${type}${operand ? ` · ${operand}` : ""}`)));
      choose.value = String(id);
      choose.addEventListener("change", () => {
        if (!blockDraft()) select(Number(choose.value));
        else choose.value = String(id);
      });
      const picker = el("div", "fup-compact-fields");
      picker.append(label("Block wählen", choose, "block-picker"), choose,
        button("Im Raster zeigen", "show-block", () => focusNodes.get(`node-${id}`)?.focus()));
      const summary = mark(el("p", "hint fup-selection", `${blockName(id)} · ${types[type].title} · Spalte ${x}, Zeile ${y}${operand ? ` · ${operand}` : ""}`), "selection-info");
      summary.tabIndex = -1;
      summary.id = `${prefix}-selection-info`;
      if (operand !== undefined) {
        const ref = view.refs.resolve(operand, types[type].port);
        summary.append(ref.problem ? ` · ${ref.problem}` : ` → ${ref.signal}`);
      }
      panel.append(title, picker, summary);
      if (operand !== undefined) panel.append(operandEditor(node, summary));
      if (writable()) {
        const actions = el("div", "actions");
        const remove = button("Block samt Leitungen löschen", "delete", () => change((draft) => {
          draft.nodes = draft.nodes.filter((item) => item.id !== id);
          draft.wires = draft.wires.filter(({ from, to }) => from !== id && to !== id);
        }, { id: view.graph.nodes.find((item) => item.id !== id)?.id, focus: "block-picker" }), null, view.graph.nodes.length === 1);
        if (remove.disabled) remove.title = "Mindestens ein Block muss erhalten bleiben.";
        actions.append(button("Block verschieben", "move", () => stage({ kind: "move", id }, "position-submit")), remove);
        if (type !== "OUT") actions.append(button("Ausgang verbinden", "wire-start", () => stage({ kind: "wire", id }, "wire-target")));
        const kind = mark(el("select"), "block-type");
        for (const [value, { title }] of Object.entries(types)) kind.append(option(value, `${value} · ${title}`));
        kind.value = typeTarget ?? type;
        const apply = button("Typ übernehmen", "type-apply", () => change((draft) => {
          const target = draft.nodes.find((item) => item.id === id);
          target.type = kind.value;
          delete target.operand;
          Object.assign(target, seed(target.type, id));
        }, { focus: `node-${id}` }), null, kind.value === type);
        kind.addEventListener("change", () => {
          typeTarget = kind.value;
          apply.disabled = kind.value === type;
        });
        const row = el("div", "fup-compact-fields");
        row.append(label("Blocktyp", kind, "block-type"), kind, apply);
        panel.append(actions, row);
      }
      panel.append(wireList(node));
      return panel;
    }

    function diagnostics(open) {
      const { problems } = view;
      if (!problems.length) return el("p", "hint fup-diagnostics", "Keine offenen Anschlüsse oder Bezüge im Entwurf. Die Projektprüfung erfolgt über „FUP prüfen“.");
      const box = mark(el("details", "fup-diagnostics"), "diagnostics");
      box.open = open ?? true;
      box.append(el("summary", null, `Unfertiger Entwurf · ${problems.length} ${problems.length === 1 ? "Hinweis" : "Hinweise"}`));
      const list = el("ul");
      for (const { text, id, pin } of problems) {
        const entry = el("li");
        if (id === undefined) entry.textContent = text;
        else entry.append(button(text, `problem-${list.children.length}`, () => select(id, pin === undefined ? `node-${id}` : `in-${id}-${pin}`)));
        list.append(entry);
      }
      box.append(list);
      return box;
    }

    function render(focus) {
      const previous = focusNodes.get("schematic"), open = focusNodes.get("diagnostics")?.open;
      const active = doc.activeElement, key = root.contains(active) ? active.dataset.fupFocus : null;
      const caret = key === "operand" ? [active.selectionStart, active.selectionEnd] : null;
      const oldLeft = (previous?.scrollLeft ?? 0) + (bounds?.left ?? 0);
      const oldTop = (previous?.scrollTop ?? 0) + (bounds?.top ?? 0);
      finishDrag();
      focusNodes = new Map();
      destinations = new Map();
      surface = preview = status = null;
      flowTargets = [];
      if (!view.graph) {
        root.replaceChildren(...(view.error ? [el("p", "fup-status fup-schema-error", view.error)] : []));
        bounds = null;
        paintObservation();
        return;
      }
      const scroll = schematic();
      const help = !writable() ? "Nur Anzeige: Der Funktionsplan kann derzeit nicht bearbeitet werden."
        : tool?.kind === "wire" ? `Ausgang von ${blockName(tool.id)} gewählt. Freien Eingangspin im Raster oder in der Zielliste wählen.`
          : "Palette oder Block auf das Raster ziehen. Leitungen vom rechten Ausgang zum linken Eingang ziehen. Alternativ Werkzeug bzw. Ausgang auswählen und das Ziel per Tipp oder Tastatur wählen. Zum Bearbeiten den Block auswählen.";
      const legend = "Ein Punkt markiert einen Abzweig, eine Lücke eine Kreuzung ohne Verbindung.";
      status = el("p", "fup-status");
      status.id = `${prefix}-status`;
      status.setAttribute("role", "status");
      status.setAttribute("aria-atomic", "true");
      const fields = toolForm();
      root.replaceChildren(toolbar(), el("p", "hint", `${help} ${legend}`), ...(fields ? [fields] : []), status, flowStatus, scroll, diagnostics(open), inspector());
      paintObservation();
      if (previous) {
        scroll.scrollLeft = oldLeft - bounds.left;
        scroll.scrollTop = oldTop - bounds.top;
      }
      announce(notice, noticeError);
      const target = focusNodes.get(focus || key);
      if (target && !target.disabled) {
        target.focus({ preventScroll: true });
        if (caret && target === focusNodes.get("operand")) target.setSelectionRange(...caret);
        if (focus) target.scrollIntoView?.({ block: "nearest", inline: "nearest" });
      } else if (key) {
        focusNodes.get(`node-${selected}`)?.focus({ preventScroll: true });
      }
    }

    function sync({ graph, addresses, symbols, editable }) {
      let normalized = null, error = null;
      if (graph != null) {
        try { normalized = normalize(graph); }
        catch (failure) { error = failure.message; }
      }
      const signature = normalized ? JSON.stringify(normalized) : null;
      const stations = normalized ? configured(addresses) : [];
      const table = normalized && Array.isArray(symbols) ? symbols.map((entry) => ({
        name: typeof entry?.name === "string" ? entry.name : null,
        address: Number.isInteger(entry?.address) ? entry.address : null,
        port: typeof entry?.port === "string" ? entry.port : null,
        bit: Number.isInteger(entry?.bit) ? entry.bit : null,
      })).filter(Boolean) : [];
      updateView({ normalized, signature, stations, table, editable: editable === true, error });
    }

    function updateView(next) {
      const { normalized, signature, stations, table, editable, error } = next;
      const enabled = normalized !== null && editable;
      const context = JSON.stringify([stations, table, enabled, error]);
      const graphChanged = view?.signature !== signature;
      if (graphChanged) observation = null;
      const accepted = pending?.signature === signature ? pending : null;
      const applied = accepted?.applying && accepted.applying === operandDraft;
      if (operandDraft && graphChanged && !applied) {
        const refresh = deferred?.editable !== editable;
        deferred = next;
        pending = null;
        tool = null;
        if (refresh) {
          announce(draftMessage());
          render();
        } else paintObservation();
        return;
      }
      const wasDeferred = deferred !== null;
      deferred = null;
      if (!graphChanged && view.context === context && !wasDeferred) return;
      if (graphChanged || !pending?.applying) pending = null;
      const refs = references(stations, table);
      const details = normalized ? inspect(normalized, refs) : {};
      const geometry = !normalized ? null : graphChanged ? layout(details) : view.layout;
      view = { graph: normalized, signature, context, editable: enabled, error, stations, refs, layout: geometry, ...details };
      if (applied) operandDraft = null;
      if (graphChanged || !enabled) tool = rasterCursor = coordinateTarget = wireTarget = typeTarget = null;
      if (graphChanged || wasDeferred || !enabled || operandDraft) announce(operandDraft ? draftMessage() : "");
      if (!normalized) { selected = null; full = false; }
      else {
        if (accepted) selected = accepted.id;
        if (!view.byId.has(selected)) selected = normalized.nodes[0].id;
      }
      render(accepted?.focus);
      reportDraft();
    }

    return { sync, observe, discardOperand };
  }

  window.SentinelFUP = { create, normalize, mount };
})();
