"use strict";

// The graph is the only program. The host owns the project, API and runtime.
(() => {
  const SIZE = 16, MAX_STEPS = 32, MAX_TRANSITIONS = 64, MAX_ID = 65535;
  const stepName = /^[A-Za-z_][A-Za-z0-9_]{0,31}(?![\s\S])/;
  const alias = /^[A-Za-z_][A-Za-z0-9_]{0,63}(?![\s\S])/;
  const channel = /^[Ss]([0-9]|[1-9][0-9]|1[01][0-9]|12[0-5])\.([IiQq])([0-9]|1[0-5])(?![\s\S])/;
  // Match the KOP operands and shared symbol table, not a separate namespace.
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
  const signalName = (address, port, bit = 0) => `S${address}.${port}${bit}`;
  const integer = (value, min, max) => Number.isInteger(value) && value >= min && value <= max;
  const cellKey = (x, y) => y * SIZE + x;
  const condition = ({ operand, negated }) => `${negated ? "NICHT " : ""}${operand}`;
  const summarize = ({ id, name }) => `${name} (#${id})`;

  function fail(where, message) {
    throw Object.assign(new Error(`${where}: ${message}`), { field: "graph" });
  }

  function fields(value, names, where) {
    if (!value || Object.prototype.toString.call(value) !== "[object Object]"
        || Reflect.ownKeys(value).length !== names.length || !names.every((name) => Object.hasOwn(value, name))) {
      fail(where, `Genau diese Felder sind erforderlich: ${names.join(", ")}.`);
    }
  }

  function items(value, min, max, label) {
    if (!Array.isArray(value) || value.length < min || value.length > max
        || Reflect.ownKeys(value).length !== value.length + 1) {
      fail("Schrittkette", `${label}: Eine vollständige Liste mit ${min} bis ${max} Einträgen ist erforderlich.`);
    }
    return Array.from({ length: value.length }, (_, i) => {
      if (!Object.hasOwn(value, i)) fail("Schrittkette", `${label}: Eintrag ${i + 1} fehlt.`);
      return value[i];
    });
  }

  function operandProblem(value, port) {
    if (typeof value !== "string" || value.length > 64) return "Operand muss Text mit höchstens 64 Zeichen sein.";
    const direct = channel.exec(value);
    if (direct) {
      return direct[2].toUpperCase() === port ? null : port === "I" ? "Ein Eingang ist erforderlich." : "Ein Ausgang ist erforderlich.";
    }
    return alias.test(value) ? null
      : `ASCII-Symbolname oder ${port === "I" ? "Eingangsadresse (z. B. S5.I0)" : "Ausgangsadresse (z. B. S5.Q0)"} ohne führende Nullen erforderlich.`;
  }

  function normalize(graph) {
    fields(graph, ["language", "steps", "transitions"], "Schrittkette");
    if (graph.language !== "SFC") fail("Schrittkette", 'Sprache muss "SFC" sein.');
    const ids = new Set(), cells = new Set(), names = new Set();
    let hasInitial = false;
    const steps = items(graph.steps, 1, MAX_STEPS, "Schritte").map((step, i) => {
      const at = `Schritt ${i + 1}`;
      fields(step, ["id", "name", "x", "y", "initial", "action"], at);
      const { id, name, x, y, initial, action } = step;
      if (!integer(id, 1, MAX_ID) || ids.has(id)) fail(at, "Eine eindeutige ganzzahlige ID von 1 bis 65535 ist erforderlich.");
      if (typeof name !== "string" || !stepName.test(name)) fail(at, "ASCII-Schrittname mit 1–32 Zeichen erforderlich (erlaubt: Buchstaben, Ziffern und _; keine Ziffer am Anfang).");
      const key = name.toUpperCase();
      if (names.has(key)) fail(at, `Schrittname ${name} ist mehrfach vergeben.`);
      if (!integer(x, 0, SIZE - 1) || !integer(y, 0, SIZE - 1)) fail(at, "Spalte und Zeile müssen Ganzzahlen von 0 bis 15 sein.");
      if (cells.has(cellKey(x, y))) fail(at, `Rasterzelle (${x}, ${y}) ist schon belegt.`);
      if (typeof initial !== "boolean") fail(at, "Initialmarkierung (initial) muss true oder false sein.");
      if (initial && hasInitial) fail(at, "Nur ein Schritt darf als Initialschritt markiert sein.");
      hasInitial ||= initial;
      const issue = action === null ? null : operandProblem(action, "Q");
      if (issue) fail(`${at}, Aktion`, issue);
      ids.add(id);
      names.add(key);
      cells.add(cellKey(x, y));
      return { id, name, x: x + 0, y: y + 0, initial, action };
    });
    const outgoing = new Map();
    const transitions = items(graph.transitions, 0, MAX_TRANSITIONS, "Transitionen").map((transition, i) => {
      const at = `Transition ${i + 1}`;
      fields(transition, ["from", "to", "operand", "negated"], at);
      const { from, to, operand, negated } = transition;
      if (!integer(from, 1, MAX_ID) || !integer(to, 1, MAX_ID)) fail(at, "Quell- und Ziel-ID müssen Ganzzahlen von 1 bis 65535 sein.");
      if (!ids.has(from) || !ids.has(to)) fail(at, "Quelle und Ziel müssen vorhandene Schritte sein.");
      if (from === to) fail(at, "Ein Selbstübergang ist nicht erlaubt.");
      if (!outgoing.has(from)) outgoing.set(from, new Set());
      const targets = outgoing.get(from);
      if (targets.has(to)) fail(at, "Dieses Kantenpaar ist schon vorhanden.");
      if (targets.size >= 2) fail(at, "Ein Schritt darf höchstens zwei ausgehende Transitionen haben.");
      const issue = operandProblem(operand, "I");
      if (issue) fail(at, issue);
      if (typeof negated !== "boolean") fail(at, "Negation (negated) muss true oder false sein.");
      targets.add(to);
      return { from, to, operand, negated };
    });
    const copy = { language: "SFC", steps, transitions };
    // These fields can only contain ASCII, so compact JSON length is its UTF-8 byte count.
    if (JSON.stringify(copy).length > 65536) fail("Schrittkette", "Der Graph darf höchstens 64 KiB groß sein.");
    return copy;
  }

  function configured(addresses) {
    if (!Array.isArray(addresses) || addresses.length < 1 || addresses.length > 125) return [];
    const stations = new Set();
    for (const address of addresses) {
      if (!integer(address, 0, 125) || address === 2 || stations.has(address)) return [];
      stations.add(address);
    }
    return [...stations];
  }

  function create(addresses) {
    const [address] = configured(addresses);
    if (address === undefined) fail("Schrittkette", "Eine gültige Stationsliste ist erforderlich.");
    return { language: "SFC", steps: [
      { id: 1, name: "Start", x: 1, y: 0, initial: true, action: null },
      { id: 2, name: "Aktiv", x: 1, y: 1, initial: false, action: signalName(address, "Q") },
    ], transitions: [{ from: 1, to: 2, operand: signalName(address, "I"), negated: false }] };
  }

  function symbolTable(symbols) {
    if (!Array.isArray(symbols)) return [];
    return symbols.filter((entry) => typeof entry?.name === "string" && alias.test(entry.name))
      .map(({ name, address, port, bit }) => ({ name, address: Number.isInteger(address) ? address : null,
        port: port === "I" || port === "Q" ? port : null, bit: Number.isInteger(bit) ? bit : null }));
  }

  function references(stations, table) {
    const names = new Map(), channels = new Map();
    for (const { name, address, port, bit } of table) {
      const key = name.toUpperCase();
      const signal = integer(address, 0, 125) && port && integer(bit, 0, 15) ? signalName(address, port, bit) : null;
      names.set(key, names.has(key) ? null : { name, address, port, signal });
      if (signal) channels.set(signal, (channels.get(signal) ?? 0) + 1);
    }
    function resolve(text, port) {
      const key = text.toUpperCase(), direct = channel.exec(key);
      if (direct) {
        const address = Number(direct[1]);
        return stations.includes(address) ? { signal: key } : { issue: `Station ${address} ist nicht konfiguriert.` };
      }
      if (reserved.has(key) || /^S[0-9]+$/.test(key)) return { issue: "Der Symbolname ist reserviert." };
      if (!names.has(key)) return { issue: "Symbol fehlt in der Symboltabelle." };
      const ref = names.get(key);
      if (!ref) return { issue: "Der Symbolname ist nicht eindeutig." };
      if (!ref.signal) return { issue: "Dem Symbol fehlt eine gültige Kanaladresse." };
      if (!stations.includes(ref.address)) return { issue: `Station ${ref.address} des Symbols ist nicht konfiguriert.` };
      if (ref.port !== port) return { issue: port === "I" ? "Das Symbol bezeichnet keinen Eingang." : "Das Symbol bezeichnet keinen Ausgang." };
      if (channels.get(ref.signal) > 1) return { issue: "Die Kanaladresse des Symbols ist mehrfach zugeordnet." };
      return ref;
    }
    return { resolve, names: [...names.values()].filter(Boolean).map(({ name }) => name) };
  }

  function inspect(graph, refs, onSignal) {
    const byId = new Map(graph.steps.map((step) => [step.id, step]));
    const cells = new Map(graph.steps.map((step) => [cellKey(step.x, step.y), step]));
    const outgoing = new Map(graph.steps.map(({ id }) => [id, []]));
    const incoming = new Map(graph.steps.map(({ id }) => [id, []]));
    const initial = graph.steps.find((step) => step.initial)?.id;
    const issues = [];
    const stepIssue = (id, message) => issues.push({ kind: "step", id, message: `${summarize(byId.get(id))}: ${message}` });
    const edgeIssue = (id, message) => issues.push({ kind: "edge", id, message: `Transition ${id + 1}: ${message}` });
    if (initial === undefined) issues.push({ message: "Ein Initialschritt fehlt." });
    for (const { id, action } of graph.steps) {
      if (action !== null) {
        const { signal, issue } = refs.resolve(action, "Q");
        if (issue) stepIssue(id, `Aktion ${action}: ${issue}`);
        else onSignal?.(signal, byId.get(id));
      }
    }
    const inputs = graph.transitions.map(({ from, to, operand }, i) => {
      outgoing.get(from).push(i);
      incoming.get(to).push(i);
      const { signal, issue } = refs.resolve(operand, "I");
      if (issue) edgeIssue(i, `Bedingung ${operand}: ${issue}`);
      else onSignal?.(signal, graph.transitions[i]);
      return signal;
    });
    for (const [id, edges] of outgoing) {
      if (edges.length !== 2) continue;
      const [a, b] = edges;
      if (!inputs[a] || inputs[a] !== inputs[b] || graph.transitions[a].negated === graph.transitions[b].negated) {
        stepIssue(id, "Die Alternativzweige müssen denselben aufgelösten Eingang prüfen, einmal direkt und einmal negiert.");
      }
    }
    if (initial !== undefined) {
      const reached = new Set([initial]), work = [initial];
      for (const from of work) for (const index of outgoing.get(from)) {
        const { to } = graph.transitions[index];
        if (!reached.has(to)) { reached.add(to); work.push(to); }
      }
      for (const { id } of graph.steps) if (!reached.has(id)) stepIssue(id, "Vom Initialschritt nicht erreichbar.");
    }
    return { byId, cells, incoming, outgoing, initial, issues };
  }

  function problem(graph, addresses, symbols, onSignal) {
    let message;
    try {
      message = inspect(normalize(graph), references(configured(addresses), symbolTable(symbols)), onSignal).issues[0]?.message;
    } catch (error) {
      message = error.message;
    }
    return message ? { field: "graph", message } : null;
  }

  // Geometry uses obstacle-free row buses and column corridors. A track can
  // only be reused for disjoint intervals; back edges run outside the steps.
  const COLUMN = 220, CARD_W = 160, CARD_H = 86, TRACK = 10;
  // 12px keeps 8px arrowheads apart and offsets entrances from the exits at 0 and ±54px.
  const ENTRY_PITCH = 12, ENTRY_MARGIN = 8, FORK_OFFSET = 54;
  function lanes(entries) {
    const ends = [];
    for (const entry of entries.slice().sort((a, b) => a.lo - b.lo || a.hi - b.hi)) {
      let lane = ends.findIndex((end) => end < entry.lo);
      if (lane < 0) lane = ends.length;
      ends[lane] = entry.hi;
      entry.lane = lane;
    }
    return ends.length;
  }

  function layout(view, full) {
    const { graph, byId, outgoing, incoming } = view;
    const xs = graph.steps.map(({ x }) => x), ys = graph.steps.map(({ y }) => y);
    const x0 = full ? 0 : Math.min(...xs, SIZE - 2), y0 = full ? 0 : Math.min(...ys, SIZE - 2);
    const x1 = full ? SIZE - 1 : Math.max(x0 + 1, ...xs), y1 = full ? SIZE - 1 : Math.max(y0 + 1, ...ys);
    const corridors = Array.from({ length: SIZE + 1 }, () => []);
    const buses = Array.from({ length: SIZE + 1 }, () => []);
    const routes = graph.transitions.map(({ from, to }, index) => {
      const source = byId.get(from), target = byId.get(to), fromGap = source.y + 1, toGap = target.y;
      const route = { index, source, target, fromGap, toGap, lo: Math.min(fromGap, toGap), hi: Math.max(fromGap, toGap) };
      if (fromGap !== toGap) {
        route.gap = target.y <= source.y ? (target.x < source.x ? x0 : x1 + 1) : target.x < source.x ? source.x : source.x + 1;
        corridors[route.gap].push(route);
      }
      return route;
    });
    const columns = [], columnWalls = [], columnWidths = Array(SIZE).fill(COLUMN);
    const cardWidths = new Map();
    for (const { id, x } of graph.steps) {
      const half = Math.ceil(incoming.get(id).length / 2) * ENTRY_PITCH + ENTRY_MARGIN;
      const cardWidth = Math.max(CARD_W, 2 * half);
      cardWidths.set(id, cardWidth);
      columnWidths[x] = Math.max(columnWidths[x], cardWidth + COLUMN - CARD_W);
    }
    let width = 0;
    for (let x = x0; x <= x1 + 1; x++) {
      const tracks = lanes(corridors[x]);
      const gutter = 16 + tracks * TRACK;
      for (const route of corridors[x]) route.track = width + 10 + route.lane * TRACK;
      columnWalls[x] = x === x0 ? 0 : x === x1 + 1 ? width + gutter : width + gutter / 2;
      width += gutter;
      if (x <= x1) { columns[x] = width + columnWidths[x] / 2; width += columnWidths[x]; }
    }
    const exitX = (col, count, i) => columns[col] + (count === 2 ? (i === 0 ? -FORK_OFFSET : FORK_OFFSET) : 0);
    function entryX(target, count, i) {
      const half = Math.floor((cardWidths.get(target.id) / 2 - ENTRY_MARGIN) / ENTRY_PITCH);
      const slot = Math.floor((i + 0.5) * 2 * half / count);
      // Skip the center, used by a single outgoing transition in this column.
      return columns[target.x] + (slot - half + (slot >= half ? 1 : 0)) * ENTRY_PITCH;
    }
    function bus(gap, start, end) {
      const track = { lo: Math.min(start, end) - 4, hi: Math.max(start, end) + 4 };
      buses[gap].push(track);
      return track;
    }
    for (const route of routes) {
      const { index, source, target, fromGap, toGap, track } = route;
      const exits = outgoing.get(source.id), entries = incoming.get(target.id);
      route.start = exitX(source.x, exits.length, exits.indexOf(index));
      route.end = entryX(target, entries.length, entries.indexOf(index));
      route.exit = bus(fromGap, route.start, track ?? route.end);
      if (track !== undefined) route.entry = bus(toGap, track, route.end);
    }
    const rows = [], rowWalls = [], busStart = [];
    const labelsInGap = new Set(routes.map(({ fromGap }) => fromGap));
    let height = 0;
    for (let y = y0; y <= y1 + 1; y++) {
      const tracks = lanes(buses[y]);
      const above = labelsInGap.has(y) ? 61 : 10;
      const below = 14 + Math.max(0, tracks - 1) * TRACK;
      rowWalls[y] = y === y0 ? 0 : y === y1 + 1 ? height + above + below : height + above + below / 2;
      busStart[y] = height + above;
      height += above + below;
      if (y <= y1) { rows[y] = height; height += CARD_H; }
    }
    const branches = [], segments = { h: [], v: [] };
    for (const { id, x, y } of graph.steps) if (outgoing.get(id).length === 2) {
      const cy = rows[y] + CARD_H, cx = columns[x];
      branches.push(`M${cx} ${cy}v9 M${cx - FORK_OFFSET} ${cy + 9}h${2 * FORK_OFFSET}`);
    }
    for (const route of routes) {
      const { index, source, target, start, end, fromGap, toGap, track, exit, entry } = route;
      const fork = outgoing.get(source.id).length === 2;
      const y = rows[source.y] + CARD_H, exitY = busStart[fromGap] + exit.lane * TRACK;
      const arriveY = rows[target.y];
      const points = [[start, y + (fork ? 9 : 0)], [start, exitY]];
      if (entry) points.push([track, exitY], [track, busStart[toGap] + entry.lane * TRACK]);
      points.push([end, points[points.length - 1][1]], [end, arriveY]);
      for (let i = 1; i < points.length; i++) {
        const [ax, ay] = points[i - 1], [bx, by] = points[i];
        if (ax !== bx) segments.h.push({ index, fixed: ay, lo: Math.min(ax, bx), hi: Math.max(ax, bx) });
        if (ay !== by) segments.v.push({ index, fixed: ax, lo: Math.min(ay, by), hi: Math.max(ay, by) });
      }
      Object.assign(route, { labelY: y + 33, fork, arriveY });
    }
    return { width, height, x0, x1, y0, y1, columns, rows, columnWalls, rowWalls, cardWidths, routes, branches, segments };
  }

  let mounts = 0;
  function mount(root, onChange, onDraftChange = () => {}) {
    const doc = root.ownerDocument, prefix = `sentinel-sfc-${++mounts}`;
    const el = (tag, cls, text) => {
      const node = doc.createElement(tag);
      if (cls) node.className = cls;
      if (text !== undefined) node.textContent = text;
      return node;
    };
    const svg = (tag, attrs) => {
      const node = doc.createElementNS("http://www.w3.org/2000/svg", tag);
      for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
      return node;
    };
    let view, selected, tool, full = false, geometry, runtime = null;
    let raw = null, pending = null, deferred = null, reportedDirty = false;
    let notice = "", noticeError = false, noticeNode, runtimeNode, scroll, surface, preview, drag, dropMark;
    let focusNodes = new Map(), stepNodes = new Map(), cellNodes = new Map();
    const writable = () => !!view?.graph && view.editable && !deferred;
    const selectedKey = () => selected && `${selected.kind}-${selected.id}`;
    const mark = (node, key) => {
      node.dataset.sfcFocus = key;
      focusNodes.set(key, node);
      return node;
    };
    function button(text, key, handler, cls, disabled = false) {
      const node = mark(el("button", cls, text), key);
      node.type = "button";
      node.disabled = disabled;
      node.addEventListener("click", handler);
      return node;
    }
    function option(value, text) {
      const node = el("option", null, text);
      node.value = String(value);
      return node;
    }
    function field(key, label, node) {
      mark(node, key);
      node.id = `${prefix}-${key}`;
      const row = el("div", "sfc-field"), caption = el("label", null, label);
      caption.htmlFor = node.id;
      row.append(caption, node);
      return row;
    }
    function setText(node, text) {
      if (node.textContent !== text) node.textContent = text;
    }
    function announce(text, error = false) {
      notice = text;
      noticeError = error;
      if (noticeNode) {
        setText(noticeNode, text);
        noticeNode.dataset.error = String(error);
      }
    }
    function draftMessage() {
      if (deferred) return "Die Schrittkette hat sich geändert. Die Eingabe gehört zum bisherigen Entwurf. Mit „Eingabe verwerfen“ zur aktuellen Schrittkette wechseln.";
      return writable() ? "Eingabe noch offen. Bitte übernehmen oder verwerfen."
        : "Die Schrittkette ist schreibgeschützt. Die offene Eingabe bleibt erhalten.";
    }
    function reportDraft() {
      const dirty = raw !== null;
      if (dirty !== reportedDirty) { reportedDirty = dirty; onDraftChange(dirty); }
    }
    function guardDraft() {
      if (!raw) return false;
      announce(draftMessage(), true);
      return true;
    }
    function discardOperand() {
      if (!raw) return;
      raw = pending = null;
      announce("");
      if (deferred) updateView(deferred);
      else { render(focusNodes.has("name") ? "name" : "operand"); reportDraft(); }
    }
    function select(kind, id, focus) {
      if (selected?.kind !== kind || selected.id !== id || tool) {
        if (guardDraft()) return;
        selected = { kind, id };
        tool = null;
        announce("");
        render(focus);
      } else if (focus) focusNodes.get(focus)?.focus();
    }
    function stage(next, focus) {
      if (!writable() || guardDraft()) return;
      tool = next;
      if (next?.kind === "wire") selected = { kind: "step", id: next.id };
      announce("");
      render(focus);
    }
    function commit(mutate, { selection = selected, focus, applying = null } = {}) {
      if (!writable() || (!applying && guardDraft())) return;
      try {
        const copy = normalize(view.graph);
        mutate(copy);
        const graph = normalize(copy), signature = JSON.stringify(graph);
        if (signature === view.signature) {
          if (applying) discardOperand();
          return;
        }
        pending = { signature, selection, focus, applying };
        onChange(graph);
      } catch (error) {
        pending = null;
        announce(error.message, true);
      }
    }
    function place(source, x, y) {
      if (!writable() || guardDraft()) return;
      const occupied = view.cells.get(cellKey(x, y));
      if (occupied) {
        if (occupied.id === source.id) return;
        return announce(`Rasterzelle (${x}, ${y}) ist schon durch ${summarize(occupied)} belegt.`, true);
      }
      let id = source.id;
      if (source.kind === "new") {
        id = 1;
        while (view.byId.has(id)) id++;
      }
      commit((graph) => {
        if (source.kind === "move") Object.assign(graph.steps.find((step) => step.id === id), { x, y });
        else {
          let n = id;
          const names = new Set(graph.steps.map((step) => step.name.toUpperCase()));
          while (names.has(`SCHRITT${n}`)) n++;
          graph.steps.push({ id, name: `Schritt${n}`, x, y, initial: false, action: null });
        }
      }, { selection: { kind: "step", id }, focus: `step-${id}` });
    }
    function connect(from, to) {
      if (!writable() || guardDraft()) return;
      const index = view.graph.transitions.length;
      commit((graph) => {
        const other = graph.transitions.find((edge) => edge.from === from);
        graph.transitions.push({ from, to, operand: other?.operand ?? signalName(view.stations[0] ?? 5, "I"), negated: other ? !other.negated : false });
      }, { selection: { kind: "edge", id: index }, focus: "operand" });
    }
    function canConnect(from, to) {
      return from !== to && view.outgoing.get(from).length < 2
        && !view.outgoing.get(from).some((i) => view.graph.transitions[i].to === to);
    }

    function clearDrop() {
      dropMark?.removeAttribute("data-drop");
      dropMark = null;
      preview?.removeAttribute("d");
    }
    function finishDrag() {
      drag = null;
      if (surface) delete surface.dataset.drag;
      clearDrop();
    }
    const effect = (kind) => kind === "new" ? "copy" : kind === "move" ? "move" : "link";
    function draggable(node, source) {
      node.draggable = writable() && !node.disabled;
      node.addEventListener("dragstart", (event) => {
        if (!writable() || guardDraft() || !event.dataTransfer) return event.preventDefault();
        drag = source;
        event.dataTransfer.effectAllowed = effect(source.kind);
        event.dataTransfer.setData("application/x-sentinel-sfc", source.kind);
        surface.dataset.drag = source.kind;
      });
    }
    function dropSite(event) {
      const { left, top } = surface.getBoundingClientRect();
      const localX = event.clientX - left, localY = event.clientY - top;
      const { columnWalls, rowWalls } = geometry;
      const cell = event.target.closest?.(".sfc-cell");
      const x = cell ? Number(cell.dataset.x) : columnWalls.findIndex((value, i) => localX >= value && localX < columnWalls[i + 1]);
      const y = cell ? Number(cell.dataset.y) : rowWalls.findIndex((value, i) => localY >= value && localY < rowWalls[i + 1]);
      const key = integer(x, 0, SIZE - 1) && integer(y, 0, SIZE - 1) ? cellKey(x, y) : -1;
      const card = event.target.closest?.(".sfc-step");
      return { localX, localY, x, y, step: view.cells.get(key), card, cell: cellNodes.get(key) };
    }
    root.addEventListener("dragover", (event) => {
      if (!drag || !writable() || raw || !surface?.contains(event.target)) return;
      const { localX, localY, step, card, cell } = dropSite(event);
      const wire = drag.kind === "wire", mark = wire ? card : cell;
      if (dropMark !== mark) clearDrop();
      if (mark) {
        event.preventDefault();
        const allowed = wire ? !!step && canConnect(drag.id, step.id) : !step;
        if (event.dataTransfer) event.dataTransfer.dropEffect = allowed ? effect(drag.kind) : "none";
        mark.dataset.drop = allowed ? "ready" : "busy";
        dropMark = mark;
      }
      if (wire) {
        const source = view.byId.get(drag.id), x = geometry.columns[source.x], y = geometry.rows[source.y] + CARD_H;
        preview.setAttribute("d", `M${x} ${y} C${x} ${y + 28},${localX} ${localY - 28},${localX} ${localY}`);
      }
    });
    root.addEventListener("dragleave", (event) => {
      if (!event.relatedTarget?.nodeType || !surface?.contains(event.relatedTarget)) clearDrop();
    });
    root.addEventListener("dragend", finishDrag);
    root.addEventListener("drop", (event) => {
      if (!drag || !writable() || !surface?.contains(event.target)) return;
      const source = drag, { x, y, step, card, cell } = dropSite(event);
      event.preventDefault();
      finishDrag();
      if (source.kind === "wire") {
        if (card && step && canConnect(source.id, step.id)) connect(source.id, step.id);
        else announce("Verbindung an einem anderen zulässigen Zielschritt ablegen.", true);
      } else if (cell) place(source, x, y);
    });

    function diagram() {
      const { width, height, columnWalls, rowWalls, branches, routes, segments } = geometry;
      const canvas = svg("svg", { class: "sfc-drawing", width, height, "aria-hidden": "true", focusable: "false" });
      const grid = columnWalls.flatMap((x) => x > 0 && x < width ? [`M${x} 0V${height}`] : [])
        .concat(rowWalls.flatMap((y) => y > 0 && y < height ? [`M0 ${y}H${width}`] : []));
      canvas.append(svg("path", { d: grid.join(" "), class: "sfc-gridlines" }));
      canvas.append(svg("path", { d: branches.join(" "), class: "sfc-branch-line" }));
      const paths = routes.map(() => []);
      for (const { index, fixed, lo, hi } of segments.h) paths[index].push(`M${lo} ${fixed}H${hi}`);
      for (const { index, fixed: x, lo, hi } of segments.v) {
        // At crossings the vertical has a gap: there is no connection.
        const crossings = [...new Set(segments.h.filter((h) => h.index !== index && h.lo < x && x < h.hi
          && lo + 4 < h.fixed && h.fixed < hi - 4).map((h) => h.fixed))].sort((a, b) => a - b);
        let start = lo;
        for (const y of crossings) {
          if (start < y - 3) paths[index].push(`M${x} ${start}V${y - 3}`);
          start = y + 3;
        }
        paths[index].push(`M${x} ${start}V${hi}`);
      }
      for (const { index, source, target, end, arriveY } of routes) {
        const active = selected.kind === "edge" ? selected.id === index : selected.id === source.id || selected.id === target.id;
        canvas.append(svg("path", { d: paths[index].join(" "), class: "sfc-wire", "data-highlight": active }));
        canvas.append(svg("path", { d: `M${end} ${arriveY}l-4 -8h8Z`, class: "sfc-arrow", "data-highlight": active }));
      }
      preview = svg("path", { class: "sfc-preview" });
      canvas.append(preview);
      return canvas;
    }

    function card(step, cell) {
      const { id, name, action, initial, x, y } = step;
      const body = button(undefined, `step-${id}`, (event) => {
        if (tool?.kind === "wire" && writable()) {
          if (canConnect(tool.id, id)) connect(tool.id, id);
          else announce("Dieser Schritt ist kein freies Ziel. Wählen Sie einen anderen Schritt oder brechen Sie das Werkzeug ab.", true);
        } else select("step", id, event.detail === 0 ? "name" : undefined);
      }, "sfc-step");
      const base = `${summarize(step)}${initial ? ", Initialschritt" : ""}, Aktion: ${action ?? "keine"}, Spalte ${x}, Zeile ${y}`;
      body.title = base;
      body.setAttribute("aria-pressed", String(selected.kind === "step" && selected.id === id));
      body.dataset.initial = String(initial);
      const meta = el("span", "sfc-step-meta", `#${id}${initial ? " · Initial" : ""}`);
      const badge = el("span", "sfc-step-state");
      badge.setAttribute("aria-hidden", "true");
      body.append(meta, el("span", "sfc-step-name", name), el("span", "sfc-step-action", `Aktion: ${action ?? "—"}`), badge);
      cell.append(body);
      stepNodes.set(id, { body, badge, base });
      draggable(body, { kind: "move", id });
      if (writable() && view.outgoing.get(id).length < 2) {
        const port = button("↗", `port-${id}`, () => tool?.kind === "wire" && tool.id === id
          ? stage(null, `port-${id}`) : stage({ kind: "wire", id }, "wire-target"), "sfc-port");
        port.setAttribute("aria-label", `Transition von ${summarize(step)} verbinden`);
        port.setAttribute("aria-pressed", String(tool?.kind === "wire" && tool.id === id));
        port.title = "Transition zum Zielschritt ziehen oder per Klick verbinden";
        draggable(port, { kind: "wire", id });
        cell.append(port);
      }
    }

    function schematic() {
      const { width, height, x0, x1, y0, y1, rows, columns, rowWalls, columnWalls, cardWidths, routes } = geometry;
      const region = mark(el("div", "sfc-scroll"), "raster");
      region.tabIndex = 0;
      region.setAttribute("role", "region");
      region.setAttribute("aria-label", `Schrittraster · Spalten ${x0} bis ${x1}, Zeilen ${y0} bis ${y1}`);
      surface = el("div", "sfc-grid");
      surface.style.width = `${width}px`;
      surface.style.height = `${height}px`;
      surface.dataset.placing = String(tool?.kind === "new");
      surface.append(diagram());
      for (let y = y0; y <= y1; y++) for (let x = x0; x <= x1; x++) {
        const key = cellKey(x, y), step = view.cells.get(key), cell = el("div", "sfc-cell");
        cell.dataset.x = x;
        cell.dataset.y = y;
        cell.style.left = `${columnWalls[x]}px`;
        cell.style.top = `${rowWalls[y]}px`;
        cell.style.width = `${columnWalls[x + 1] - columnWalls[x]}px`;
        cell.style.height = `${rowWalls[y + 1] - rowWalls[y]}px`;
        cell.style.setProperty("--body-x", `${columns[x] - columnWalls[x]}px`);
        cell.style.setProperty("--body-y", `${rows[y] - rowWalls[y]}px`);
        cell.style.setProperty("--card-w", `${step ? cardWidths.get(step.id) : CARD_W}px`);
        cell.style.setProperty("--card-h", `${CARD_H}px`);
        cellNodes.set(key, cell);
        if (step) card(step, cell);
        else if (tool?.kind === "new" && writable()) {
          const add = button("+", `cell-${key}`, () => place(tool, x, y), "sfc-empty");
          add.tabIndex = -1; // The position form offers all 256 cells by keyboard.
          add.setAttribute("aria-label", `Schritt in Spalte ${x}, Zeile ${y} einsetzen`);
          cell.append(add);
        }
        surface.append(cell);
      }
      for (const { index, start, labelY, fork, source, target } of routes) {
        const transition = view.graph.transitions[index];
        const edge = button(undefined, `edge-${index}`, (event) => select("edge", index, event.detail === 0 ? "operand" : undefined), "sfc-transition");
        edge.title = `Transition ${index + 1}: ${source.name} → ${target.name} · ${condition(transition)}`;
        edge.setAttribute("aria-label", edge.title);
        edge.setAttribute("aria-pressed", String(selected.kind === "edge" && selected.id === index));
        edge.append(el("span", null, `${transition.negated ? "¬ " : ""}${transition.operand}`));
        edge.style.left = `${start}px`;
        edge.style.top = `${labelY}px`;
        edge.dataset.fork = String(fork);
        surface.append(edge);
      }
      region.append(surface);
      return region;
    }

    function coordinates(x, y) {
      const column = el("select"), row = el("select");
      for (let i = 0; i < SIZE; i++) { column.append(option(i, i)); row.append(option(i, i)); }
      column.value = String(x);
      row.value = String(y);
      return { column, row };
    }
    function submit(text, key) {
      const node = mark(el("button", null, text), key);
      node.type = "submit";
      return node;
    }
    function tools() {
      const fragment = doc.createDocumentFragment(), bar = el("div", "actions sfc-tools");
      bar.setAttribute("role", "group");
      bar.setAttribute("aria-label", "Schrittketten-Werkzeuge");
      if (writable()) {
        const palette = button("Palette: Schritt einsetzen", "palette", () => stage({ kind: "new" }, "place-x"), null,
          view.graph.steps.length >= MAX_STEPS);
        palette.setAttribute("aria-pressed", String(tool?.kind === "new"));
        draggable(palette, { kind: "new" });
        bar.append(palette);
        if (tool) bar.append(button("Werkzeug abbrechen", "cancel", () => stage(null, tool.kind === "new" ? "palette" : `port-${tool.id}`)));
      }
      bar.append(button(full ? "Belegten Ausschnitt zeigen" : "Gesamtes Raster zeigen", "extent", () => {
        if (guardDraft()) return;
        if (tool?.kind === "new") {
          tool.x = Number(focusNodes.get("place-x").value);
          tool.y = Number(focusNodes.get("place-y").value);
        } else if (tool?.kind === "wire") tool.to = focusNodes.get("wire-target").value;
        full = !full;
        geometry = layout(view, full);
        render("extent");
      }));
      fragment.append(bar);
      const help = !writable() ? "Nur Anzeige: Die Schrittkette ist derzeit nicht bearbeitbar."
        : "Schritte aus der Palette einsetzen oder im Raster verschieben. Am ↗ eines Schritts eine Transition zum Ziel ziehen. Alternativ Ziel oder Koordinaten per Tipp oder Tastatur wählen. Schritt oder Bedingung für die Details auswählen.";
      fragment.append(el("p", "hint", `${help} Doppelter Rand: Initialschritt. ¬ bedeutet NICHT. Pfeile zeigen das Ziel; Lücken an Kreuzungen sind keine Verbindungen. Bei Bedarf das Raster seitlich scrollen.`));
      if (!tool || !writable()) return fragment;
      const form = el("form", "sfc-form sfc-tool-form");
      if (tool.kind === "new") {
        const free = Array.from({ length: SIZE * SIZE }, (_, key) => key).find((key) => !view.cells.has(key));
        const { column, row } = coordinates(tool.x ?? free % SIZE, tool.y ?? Math.floor(free / SIZE));
        form.append(field("place-x", "Spalte", column), field("place-y", "Zeile", row), submit("Schritt hier einsetzen", "place"));
        form.addEventListener("submit", (event) => { event.preventDefault(); place({ kind: "new" }, Number(column.value), Number(row.value)); });
      } else {
        const select = el("select");
        select.append(option("", "Zielschritt wählen"));
        for (const step of view.graph.steps) if (canConnect(tool.id, step.id)) select.append(option(step.id, summarize(step)));
        const apply = submit("Transition verbinden", "connect");
        select.value = tool.to ?? "";
        apply.disabled = !select.value;
        select.disabled = select.options.length === 1;
        select.addEventListener("change", () => { apply.disabled = !select.value; });
        const from = tool.id;
        form.append(field("wire-target", `Ziel von ${summarize(view.byId.get(from))}`, select), apply);
        if (select.disabled) form.append(el("p", "hint", "Kein weiterer Zielschritt vorhanden."));
        form.addEventListener("submit", (event) => { event.preventDefault(); if (select.value) connect(from, Number(select.value)); });
      }
      fragment.append(form);
      return fragment;
    }

    function input(value) {
      const node = el("input");
      node.type = "text";
      node.value = value;
      node.autocomplete = "off";
      node.spellcheck = false;
      node.setAttribute("autocapitalize", "off");
      node.setAttribute("aria-describedby", `${prefix}-notice`);
      return node;
    }
    function suggestions(form, node, port) {
      if (!writable()) return;
      const list = el("datalist");
      list.id = `${prefix}-suggestions`;
      if (view.stations.length) for (let bit = 0; bit < 16; bit++) list.append(option(signalName(view.stations[0], port, bit), ""));
      for (const name of view.refs.names) {
        if (list.children.length >= 80) break;
        if (!view.refs.resolve(name, port).issue) list.append(option(name, ""));
      }
      node.setAttribute("list", list.id);
      form.append(list);
    }
    function editForm(form, inputs, initial, applyText, applyDraft) {
      const open = raw?.values ?? initial;
      for (const [key, node] of Object.entries(inputs)) {
        if (node.type === "checkbox") node.checked = open[key];
        else node.value = String(open[key]);
        if (node.type === "text") node.readOnly = !writable();
        else node.disabled = !writable();
      }
      const apply = submit(applyText, "apply"), discard = button("Eingabe verwerfen", "discard", discardOperand);
      apply.disabled = !raw || !writable();
      discard.disabled = !raw;
      const actions = el("div", "actions sfc-edit-actions");
      if (writable()) actions.append(apply, discard);
      else if (raw) actions.append(discard);
      if (actions.children.length) form.append(actions);
      function track() {
        if (!writable() || !root.contains(form)) return;
        const values = {};
        for (const [key, node] of Object.entries(inputs)) {
          values[key] = node.type === "checkbox" ? node.checked : typeof initial[key] === "number" ? Number(node.value) : node.value;
        }
        const dirty = Object.keys(values).some((key) => values[key] !== initial[key]);
        if ((!dirty && !raw) || (dirty && raw && Object.keys(values).every((key) => values[key] === raw.values[key]))) return;
        raw = dirty ? { values } : null;
        pending = null;
        finishDrag();
        apply.disabled = discard.disabled = !raw;
        announce(raw ? draftMessage() : "");
        reportDraft();
      }
      form.addEventListener("input", track);
      form.addEventListener("change", track);
      form.addEventListener("submit", (event) => {
        event.preventDefault();
        track();
        if (writable() && raw) applyDraft(raw);
      });
    }
    function checkbox() {
      const node = el("input");
      node.type = "checkbox";
      return node;
    }
    function referenceHint(operand, port) {
      if (!operand) return "";
      const { issue, signal } = view.refs.resolve(operand, port);
      return issue ? ` · ${issue}` : signal === operand.toUpperCase() ? "" : ` → ${signal}`;
    }
    function stepDetails(panel, step) {
      const { id, name, initial, x, y, action } = step;
      const form = el("form", "sfc-form"), nameInput = input(name), actionInput = input(action ?? ""), start = checkbox();
      const { column, row } = coordinates(x, y);
      form.append(field("name", "Schrittname", nameInput), field("action", "Ausgangsaktion (leer: keine)", actionInput),
        field("column", "Spalte", column), field("row", "Zeile", row), field("initial", "Initialschritt", start));
      suggestions(form, actionInput, "Q");
      editForm(form, { name: nameInput, action: actionInput, x: column, y: row, initial: start },
        { name, action: action ?? "", x, y, initial }, "Schritt übernehmen", (applying) => commit((graph) => {
          const values = applying.values;
          if (values.initial) for (const other of graph.steps) other.initial = false;
          Object.assign(graph.steps.find((item) => item.id === id), { ...values, action: values.action === "" ? null : values.action });
        }, { applying, focus: doc.activeElement?.dataset.sfcFocus }));
      panel.append(el("p", "hint", `${summarize(step)} · Spalte ${x}, Zeile ${y} · ${action === null ? "Keine Aktion" : `Aktion: ${action}${referenceHint(action, "Q")}`}`), form);
      const exits = view.outgoing.get(id), entries = view.incoming.get(id);
      if (writable()) {
        const actions = el("div", "actions");
        if (exits.length < 2) actions.append(button("Transition hinzufügen", "add-edge", () => stage({ kind: "wire", id }, "wire-target")));
        actions.append(button("Schritt samt Transitionen löschen", "delete", () => commit((graph) => {
          graph.steps = graph.steps.filter((item) => item.id !== id);
          graph.transitions = graph.transitions.filter(({ from, to }) => from !== id && to !== id);
        }, { selection: { kind: "step", id: view.graph.steps.find((item) => item.id !== id)?.id }, focus: "picker" }), null,
        view.graph.steps.length === 1));
        panel.append(actions);
      }
      if (entries.length || exits.length) {
        const neighbors = el("div", "actions");
        for (const index of [...exits, ...entries]) {
          const edge = view.graph.transitions[index];
          const other = view.byId.get(edge.from === id ? edge.to : edge.from);
          neighbors.append(button(`${edge.from === id ? "→" : "←"} ${other.name}: ${condition(edge)}`, `neighbor-${index}`,
            () => select("edge", index, "operand"), "sfc-neighbor"));
        }
        panel.append(neighbors);
      }
    }
    function transitionDetails(panel, id) {
      const edge = view.graph.transitions[id], { from, to, operand, negated } = edge;
      const form = el("form", "sfc-form"), target = el("select"), operandInput = input(operand), invert = checkbox();
      for (const step of view.graph.steps) {
        const unavailable = step.id === from || view.outgoing.get(from).some((i) => i !== id && view.graph.transitions[i].to === step.id);
        if (!unavailable) target.append(option(step.id, summarize(step)));
      }
      form.append(field("target", "Zielschritt", target), field("operand", "Eingangsbedingung", operandInput), field("negated", "Eingang negieren (NICHT)", invert));
      suggestions(form, operandInput, "I");
      editForm(form, { to: target, operand: operandInput, negated: invert }, { to, operand, negated }, "Transition übernehmen",
        (applying) => commit((graph) => Object.assign(graph.transitions[id], applying.values), { applying, focus: doc.activeElement?.dataset.sfcFocus }));
      panel.append(el("p", "hint", `Transition ${id + 1}: ${summarize(view.byId.get(from))} → ${summarize(view.byId.get(to))} · ${condition(edge)}${referenceHint(operand, "I")}`), form);
      if (writable()) panel.append(button("Transition löschen", "delete", () => commit((graph) => graph.transitions.splice(id, 1), {
        selection: { kind: "step", id: from }, focus: "picker",
      })));
    }
    function inspector() {
      const panel = el("section", "sfc-inspector"), title = el("h4", null, selected.kind === "step" ? "Schrittdetails" : "Transitionsdetails");
      title.id = `${prefix}-details`;
      panel.setAttribute("aria-labelledby", title.id);
      const chooser = el("div", "sfc-form"), picker = el("select"), steps = el("optgroup"), edges = el("optgroup");
      steps.label = "Schritte";
      edges.label = "Transitionen";
      for (const step of view.graph.steps) steps.append(option(`step-${step.id}`, summarize(step)));
      view.graph.transitions.forEach((edge, i) => edges.append(option(`edge-${i}`, `${view.byId.get(edge.from).name} → ${view.byId.get(edge.to).name}: ${condition(edge)}`)));
      picker.append(steps);
      if (edges.children.length) picker.append(edges);
      picker.value = selectedKey();
      picker.addEventListener("change", () => {
        const [kind, id] = picker.value.split("-");
        if (guardDraft()) picker.value = selectedKey();
        else select(kind, Number(id));
      });
      chooser.append(field("picker", "Schritt oder Transition wählen", picker),
        button("Im Raster zeigen", "show", () => focusNodes.get(selectedKey())?.focus()));
      panel.append(title, chooser);
      if (selected.kind === "step") stepDetails(panel, view.byId.get(selected.id));
      else transitionDetails(panel, selected.id);
      return panel;
    }

    function diagnostics(open) {
      if (!view.issues.length) return el("p", "hint", "Keine offenen Schritte, Zweigpaare oder Bezüge im Entwurf. Die Projektprüfung erfolgt über „SFC prüfen“.");
      const box = mark(el("details", "sfc-diagnostics"), "diagnostics"), list = el("ul");
      box.open = open ?? true;
      box.append(el("summary", null, `Unfertiger Entwurf · ${view.issues.length} ${view.issues.length === 1 ? "Hinweis" : "Hinweise"}`));
      for (const { kind, id, message } of view.issues) {
        const row = el("li");
        if (!kind) row.textContent = message;
        else row.append(button(message, `issue-${list.children.length}`, () => select(kind, id, `${kind}-${id}`)));
        list.append(row);
      }
      box.append(list);
      return box;
    }

    function displayStatus(next, force = false) {
      if (next?.fresh && !next.fresh()) next = null;
      let status = null;
      if (!deferred && next?.mode === "RUN" && view?.byId?.has(next.active)
          && (next.executed === null || view.byId.has(next.executed))) status = next;
      else if (!deferred && next?.mode === "STOP" && view?.byId?.has(next.active)
          && view.initial === next.active && next.executed === null) status = next;
      const unchanged = runtime?.mode === status?.mode && runtime?.active === status?.active
        && runtime?.executed === status?.executed && runtime?.seq === status?.seq;
      runtime = status ? { ...status } : null;
      if (!force && unchanged) return;
      if (!runtimeNode) return;
      const run = status?.mode === "RUN", ready = status?.mode === "STOP";
      for (const [id, { body, badge, base }] of stepNodes) {
        const nextStep = run && status.active === id, executed = run && status.executed === id, standby = ready && status.active === id;
        const tags = [nextStep && "Folgezyklus", executed && "Ausgewertet", standby && "Bereit"].filter(Boolean).join(" · ");
        body.dataset.next = String(nextStep);
        body.dataset.executed = String(executed);
        body.dataset.ready = String(standby);
        setText(badge, tags);
        const label = tags ? `${base} · ${tags}` : base;
        if (body.getAttribute("aria-label") !== label) body.setAttribute("aria-label", label);
      }
      const name = (id) => summarize(view.byId.get(id));
      const scan = status?.seq ? `Scan #${status.seq} · ` : "";
      setText(runtimeNode, ready ? `STOP · ${name(status.active)} bereit. Keine Schrittaktion aktiv.`
        : run ? `RUN · ${scan}Schritt für den Folgezyklus: ${name(status.active)}. Zuletzt für Ausgänge ausgewertet: ${status.executed === null ? "noch kein Schritt" : name(status.executed)}.`
          : "Kein bestätigter aktueller SFC-Laufzustand.");
      // Local selection can rebuild all cards while the expiry timer is delayed.
      if (status?.fresh && !status.fresh()) displayStatus(null);
    }

    function render(focus, remapFocus) {
      const active = doc.activeElement, key = root.contains(active) ? active.dataset.sfcFocus : null;
      const caret = key && active.type === "text" ? [active.selectionStart, active.selectionEnd, active.selectionDirection] : null;
      const oldLeft = scroll?.scrollLeft ?? 0, oldTop = scroll?.scrollTop ?? 0, open = focusNodes.get("diagnostics")?.open;
      finishDrag();
      focusNodes = new Map();
      stepNodes = new Map();
      cellNodes = new Map();
      scroll = surface = preview = noticeNode = runtimeNode = null;
      if (!view.graph) {
        root.replaceChildren(...(view.error ? [el("p", "sfc-schema-error", view.error)] : []));
        return;
      }
      noticeNode = el("p", "sfc-notice");
      noticeNode.id = `${prefix}-notice`;
      noticeNode.setAttribute("role", "status");
      runtimeNode = el("p", "sfc-runtime");
      scroll = schematic();
      // Live status can wrap without moving the raster under a drag pointer.
      root.replaceChildren(tools(), noticeNode, scroll, runtimeNode, inspector(), diagnostics(open));
      scroll.scrollLeft = oldLeft;
      scroll.scrollTop = oldTop;
      announce(notice, noticeError);
      displayStatus(runtime, true);
      const targetKey = focus || (key && remapFocus ? remapFocus(key) : key);
      const target = focusNodes.get(targetKey);
      if (target && !target.disabled) {
        target.focus({ preventScroll: true });
        if (caret && target.type === "text" && targetKey === key) target.setSelectionRange(...caret);
        if (focus) target.scrollIntoView?.({ block: "nearest", inline: "nearest" });
      } else if (key) focusNodes.get(selectedKey())?.focus({ preventScroll: true });
    }

    function updateView(next) {
      const graphChanged = view?.signature !== next.signature;
      const accepted = pending?.signature === next.signature ? pending : null;
      const applied = accepted?.applying && accepted.applying === raw;
      if (raw && graphChanged && !applied) {
        const first = !deferred;
        deferred = next;
        pending = null;
        tool = null;
        if (first) { announce(draftMessage(), true); render(); }
        return;
      }
      const wasDeferred = !!deferred;
      deferred = null;
      if (!graphChanged && view.context === next.context && !wasDeferred) {
        displayStatus(next.status);
        return;
      }
      if (graphChanged || !pending?.applying) pending = null;
      const oldEdges = graphChanged && !accepted && next.graph ? view?.graph?.transitions : null;
      const remapEdge = (id) => {
        const edge = oldEdges[id];
        return edge ? next.graph.transitions.findIndex(({ from, to }) => from === edge.from && to === edge.to) : -1;
      };
      let lostEdge = false;
      const refs = references(next.stations, next.table);
      view = { ...next, refs, ...(next.graph ? inspect(next.graph, refs) : {}) };
      if (applied) raw = null;
      if (graphChanged || !next.editable) tool = null;
      if (!next.graph) { selected = null; full = false; }
      else {
        if (accepted) selected = accepted.selection;
        else if (oldEdges && selected?.kind === "edge") {
          const id = remapEdge(selected.id);
          lostEdge = id < 0;
          selected = lostEdge ? null : { kind: "edge", id };
        }
        if (!selected || (selected.kind === "step" ? !view.byId.has(selected.id) : !next.graph.transitions[selected.id])) {
          selected = { kind: "step", id: view.initial ?? next.graph.steps[0].id };
        }
      }
      if (graphChanged) geometry = next.graph ? layout(view, full) : null;
      runtime = next.status;
      if (graphChanged || wasDeferred || !next.editable || raw) announce(raw ? draftMessage() : "");
      render(accepted?.focus, oldEdges ? (key) => {
        const indexed = /^(edge|neighbor)-(\d+)$/.exec(key);
        if (indexed) {
          const id = remapEdge(Number(indexed[2]));
          return id < 0 ? selectedKey() : `${indexed[1]}-${id}`;
        }
        if (lostEdge && ["target", "operand", "negated", "apply", "discard", "delete"].includes(key)) return selectedKey();
        return key;
      } : undefined);
      reportDraft();
    }

    function sync({ graph, addresses, symbols, editable, status }) {
      let normalized = null, error = null;
      if (graph != null) {
        try { normalized = normalize(graph); }
        catch (failure) { error = failure.message; }
      }
      const stations = normalized ? configured(addresses) : [], table = normalized ? symbolTable(symbols) : [];
      const enabled = normalized !== null && editable === true;
      const context = JSON.stringify([stations, table, enabled, error]);
      updateView({ graph: normalized, signature: normalized ? JSON.stringify(normalized) : null,
        stations, table, editable: enabled, error, context, status: status ?? null });
    }

    return { sync, discardOperand };
  }

  window.SentinelSFC = { create, normalize, problem, mount };
})();
