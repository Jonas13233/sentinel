"use strict";

const assert = require("node:assert/strict");
const { Blob } = require("node:buffer");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { test } = require("node:test");
const { TextDecoder } = require("node:util");
const { runInNewContext } = require("node:vm");
const { htmlDocument } = require("./support/offline-dom.cjs");

const read = (file) => readFileSync(join(__dirname, "../..", file), "utf8");
const clone = (value) => JSON.parse(JSON.stringify(value));
const block = (id, type, x, y, operand) => ({ id, type, x, y, ...(operand === undefined ? {} : { operand }) });
const wire = (from, to, pin = 0) => ({ from, to, pin });
const graph = (nodes, wires = []) => ({ language: "FUP", nodes, wires });
const minimal = graph([block(1, "IN", 0, 0, "S5.I0"), block(2, "OUT", 1, 0, "S5.Q0")], [wire(1, 2)]);
const exampleProject = {
  addresses: [5], program: "",
  symbols: [["Wahl", "I", 0], ["Links", "I", 1], ["Rechts", "I", 2], ["Lampe", "Q", 0]]
    .map(([name, port, bit]) => ({ name, address: 5, port, bit })),
  graph: graph([
    block(1, "IN", 0, 1, "Wahl"), block(2, "IN", 0, 0, "Links"), block(3, "IN", 0, 3, "Rechts"),
    block(4, "NOT", 1, 2), block(5, "AND", 2, 0), block(6, "AND", 2, 3), block(7, "OR", 3, 1), block(8, "OUT", 4, 1, "Lampe"),
  ], [wire(1, 4), wire(1, 5), wire(2, 5, 1), wire(4, 6), wire(3, 6, 1), wire(5, 7), wire(6, 7, 1), wire(7, 8)]),
};
const example = exampleProject.graph;
const exampleFile = read("examples/funktionsplan.json");
const forbidden = (what) => () => assert.fail(`Nicht offline isoliert: ${what}`);
const source = read("web/fup.js");

function load(context = { window: {}, fetch: forbidden("fetch") }) {
  runInNewContext(source, context, { filename: "web/fup.js" });
  return context.window.SentinelFUP;
}

// Nur Plattformlücken ergänzen; sämtliche Editor-Listener kommen aus web/fup.js.
function offline(markup, follow = forbidden("Navigation")) {
  const { root, document } = htmlDocument(markup, forbidden, follow);
  function augment(node) {
    node.style = {};
    node.nodeType = 1;
    node.removeAttribute = (name) => {
      node.attributes.delete(name);
      if (name === "data-drop") delete node.dataset.drop;
    };
    node.contains = (target) => {
      for (let at = target; at; at = at.parentNode) if (at === node) return true;
      return false;
    };
    node.closest = (selector) => {
      assert.match(selector, /^\.[\w-]+$/);
      for (let at = node; at; at = at.parentNode) {
        if (at.className?.split(/\s+/).includes(selector.slice(1))) return at;
      }
      return null;
    };
    node.getBoundingClientRect = () => ({ left: 19, top: 31 });
    node.setSelectionRange = (selectionStart, selectionEnd, selectionDirection) => {
      Object.assign(node, { selectionStart, selectionEnd, selectionDirection });
    };
    const focus = node.focus.bind(node);
    node.focus = () => {
      const previous = document.activeElement;
      focus();
      if (previous !== node && document.activeElement === node) node.dispatchEvent(new Event("focus"));
    };
    node.children.forEach(augment);
    return node;
  }
  augment(root);
  const create = document.createElement;
  document.createElement = (tag) => augment(create(tag));
  document.createElementNS = (ns, tag) => {
    assert.equal(ns, "http://www.w3.org/2000/svg");
    return document.createElement(tag);
  };
  document.querySelectorAll = root.querySelectorAll.bind(root);
  document.addEventListener = root.addEventListener.bind(root);
  return { document, root };
}

function dispatch(node, type, fields = {}) {
  assert.ok(node, `DOM-Ziel für ${type}`);
  const event = new Event(type, { bubbles: true, cancelable: true });
  Object.defineProperties(event, Object.fromEntries(Object.entries({ target: node, ...fields })
    .map(([key, value]) => [key, { value }])));
  const path = [];
  for (let at = node; at; at = at.parentNode) path.push(at);
  for (const at of path) {
    at.dispatchEvent(event);
    if (event.cancelBubble) break;
  }
  return event;
}

class Transfer {
  #items = new Map();
  effectAllowed = "uninitialized";
  dropEffect = "none";
  get types() { return [...this.#items.keys()]; }
  setData(type, value) { this.#items.set(type.toLowerCase(), String(value)); }
  getData(type) { return this.#items.get(type.toLowerCase()) ?? ""; }
}

const mime = "application/x-sentinel-fup";
function beginDrag(target, kind, effect) {
  assert.equal(target?.draggable, true, `Draggable: ${kind}`);
  const dataTransfer = new Transfer();
  assert.equal(dispatch(target, "dragstart", { dataTransfer }).defaultPrevented, false);
  assert.deepEqual(dataTransfer.types, [mime]);
  assert.equal(dataTransfer.getData(mime), kind);
  assert.equal(dataTransfer.effectAllowed, effect);
  return dataTransfer;
}

function dragOver(target, dataTransfer, effect) {
  assert.equal(dispatch(target, "dragover", { dataTransfer, clientX: 121, clientY: 188 }).defaultPrevented, true);
  assert.equal(dataTransfer.dropEffect, effect);
  const site = target.closest(".fup-pin-in") ?? target.closest(".fup-cell");
  assert.equal(site.dataset.drop, effect === "none" ? "busy" : "ready");
  return site;
}

function drop(target, dataTransfer, effect) {
  const site = dragOver(target, dataTransfer, effect);
  assert.equal(dispatch(target, "drop", { dataTransfer }).defaultPrevented, true);
  assert.equal(site.dataset.drop, undefined, "Drop-Markierung wurde entfernt");
}

function controls(root) {
  const get = (key, tag = "button") => root.querySelectorAll(tag).find((node) => node.dataset.fupFocus === key);
  function click(key, detail = 1) {
    const node = get(key);
    assert.ok(node && !node.disabled, `Aktives Bedienelement: ${key}`);
    dispatch(node, "click", { detail });
  }
  function choose(key, value) {
    const select = get(key, "select");
    assert.ok(select && !select.disabled, `Aktive Auswahl: ${key}`);
    select.value = String(value);
    assert.equal(select.value, String(value));
    dispatch(select, "change");
  }
  function type(value) {
    const input = get("operand", "input");
    assert.ok(input && !input.readOnly);
    input.value = value;
    dispatch(input, "input");
    return input;
  }
  function submit(selector) {
    assert.equal(dispatch(root.querySelector(selector), "submit").defaultPrevented, true);
  }
  return { get, click, choose, type, submit, status: () => root.querySelector(".fup-status").textContent };
}

function mount(initial = minimal, options = {}) {
  const { document } = offline('<div id="fup-editor"></div>');
  const root = document.getElementById("fup-editor");
  const proposals = [], changes = [];
  let view = { graph: initial, addresses: [5], symbols: [], editable: true, ...options };
  const editor = load({ document, window: {}, fetch: forbidden("fetch") }).mount(root, (candidate) => {
    proposals.push(candidate);
    // Realer Host-Vertrag: angenommene Grafik synchron, aber als eigene Kopie zurückgeben.
    assert.ok(proposals.length < 20, "sync darf onChange nicht rekursiv auslösen");
    sync({ graph: clone(candidate) });
  }, (dirty) => { changes.push(dirty); });
  function sync(update) {
    view = { ...view, ...update };
    editor.sync(view);
  }
  sync({});
  return { document, root, proposals, changes, sync, plan: () => clone(view.graph),
    observe: (sample, mode) => editor.observe(sample, mode), discardOperand: editor.discardOperand, ...controls(root) };
}

const px = (value) => {
  assert.match(value, /^-?(?:\d*\.)?\d+px$/);
  return parseFloat(value);
};
const svgClass = (node, name) => node.getAttribute("class")?.split(/\s+/).includes(name);

function wirePaths(svg) {
  return svg.querySelectorAll("path").filter((path) => svgClass(path, "fup-wire"));
}

function wireRuns(path) {
  const number = "(-?(?:\\d*\\.)?\\d+)";
  const segment = new RegExp(`^M${number} ${number}([HV])${number}$`);
  return path.getAttribute("d").split(/\s+(?=M)/).map((part) => {
    const match = segment.exec(part);
    assert.ok(match, `Orthogonales SVG-Teilstück: ${part}`);
    const [, x, y, axis, end] = match;
    const [start, fixed] = axis === "H" ? [+x, +y] : [+y, +x];
    assert.notEqual(start, +end, `Teilstück ohne Länge: ${part}`);
    return { axis, fixed, lo: Math.min(start, +end), hi: Math.max(start, +end) };
  });
}

function pinPoint(button) {
  assert.ok(button.querySelector(".fup-pin-face"));
  const boxes = [button, button.parentNode, button.closest(".fup-cell")];
  return ["left", "top"].map((side) => boxes.reduce((sum, node) => sum + px(node.style[side]), 0));
}

function routing(f, edges) {
  // Das Offline-DOM berechnet kein CSS. Sichtbare Pinfläche (border-box),
  // nicht die größere transparente Klickfläche, und den dicksten Strich messen.
  const css = read("web/style.css");
  const length = (selector, property) => {
    const start = css.indexOf(`${selector} {`);
    assert.ok(start >= 0, `CSS-Regel für ${selector}`);
    const value = new RegExp(`(?:[;{]\\s*)${property}:\\s*([^;]+);`).exec(css.slice(start, css.indexOf("}", start)))?.[1];
    return px(value);
  };
  const radius = Math.max(...["inline-size", "block-size"].map((p) => length(".simulator .fup-pin-face", p))) / 2;
  const stroke = Math.max(...[".simulator .fup-wire", '.simulator .fup-wire[data-net-highlight="true"]']
    .map((selector) => length(selector, "stroke-width")));
  const svg = f.root.querySelector("svg");
  const paths = wirePaths(svg).map(wireRuns);
  const pins = new Map(f.root.querySelectorAll(".fup-pin").map((button) => [button, pinPoint(button)]));
  const near = ({ axis, fixed, lo, hi }, [x, y]) => {
    const [along, across] = axis === "H" ? [x, y] : [y, x];
    return Math.hypot(across - fixed, Math.max(lo - along, along - hi, 0));
  };
  const owners = new Map();
  for (const { from, to, pin } of edges) {
    const start = f.get(`out-${from}`), end = f.get(`in-${to}-${pin}`);
    const touches = (run, button) => run.axis === "H" && near(run, pins.get(button)) === 0;
    const sourcePaths = paths.filter((runs) => runs.some((run) => touches(run, start)));
    assert.equal(sourcePaths.length, 1, `Genau ein Leitungszug am Ausgang von Block ${from}`);
    const [source] = sourcePaths;
    assert.ok(source.some((run) => touches(run, end)), `Abgriff an Block ${to}, Pin ${pin} fehlt`);
    if (!owners.has(source)) owners.set(source, new Set());
    owners.get(source).add(start).add(end);
  }
  for (const runs of paths) for (const run of runs) for (const [button, center] of pins) {
    const distance = near(run, center);
    if (run.axis === "H" && owners.get(runs)?.has(button) && distance === 0) continue;
    const clearance = distance - radius - stroke / 2;
    assert.ok(clearance > 0, `Pinfläche ${button.dataset.fupFocus}: freier Abstand ${clearance}px (${JSON.stringify(run)})`);
  }
  return { paths, stroke };
}

function graphError(action, location) {
  assert.throws(action, (error) => {
    assert.equal(error.name, "Error");
    assert.equal(error.field, "graph");
    assert.match(error.message, location);
    return true;
  });
}

const replaceNode = (index, fields, source = minimal) => {
  const plan = clone(source);
  Object.assign(plan.nodes[index], fields);
  return plan;
};

test("FUP: Minimalplan und Beispiel haben unabhängige kanonische Daten in Listenreihenfolge", () => {
  const api = load();
  assert.deepEqual(clone(api.create([5])), minimal);
  assert.deepEqual(clone(api.create([125, 0])), graph([
    block(1, "IN", 0, 0, "S125.I0"), block(2, "OUT", 1, 0, "S125.Q0"),
  ], [wire(1, 2)]));
  for (const addresses of [[], [2], [5, 5], ["5"], [-1], [126], [5.5]]) {
    graphError(() => api.create(addresses), /Stationsliste/);
  }
  assert.deepEqual(JSON.parse(exampleFile), { version: 4, ...exampleProject });
  const original = clone(example);
  original.nodes.reverse();
  original.wires.reverse();
  const copy = api.normalize(original);
  assert.deepEqual(clone(copy), original);
  original.nodes[0].operand = "S5.Q15";
  original.wires[0].pin = 1;
  copy.nodes.pop();
  assert.equal(copy.nodes[0].operand, "Lampe");
  assert.equal(copy.wires[0].pin, 0);
  assert.equal(original.nodes.length, example.nodes.length);
});

test("FUP: exakte Objektfelder, dichte Listen und ganzzahlige Raster-/ID-Grenzen", () => {
  const { normalize } = load();
  const nodes = Array.from({ length: 64 }, (_, i) => i === 0
    ? block(65535, "IN", 15, 15, "s125.i15") : block(i, "AND", i % 16, Math.floor(i / 16)));
  const wires = nodes.slice(1).flatMap(({ id }, i) => [wire(nodes[i].id, id), wire(nodes[i].id, id, 1)]);
  const maximum = graph(nodes, wires); // 126 Treiber: erster Block ohne Eingang, danach je zwei.
  assert.deepEqual(clone(normalize(maximum)), maximum);
  for (const [invalid, diagnostic] of [
    [null, /Funktionsplan.*Felder/], [[], /Funktionsplan.*Felder/],
    [{ ...minimal, language: "KOP" }, /Sprache/], [{ ...minimal, program: "" }, /Funktionsplan.*Felder/],
    [{ language: "FUP", nodes: minimal.nodes }, /Funktionsplan.*Felder/],
    [graph([]), /Blöcke/], [graph({ 0: minimal.nodes[0], length: 1 }), /Blöcke/], [graph(new Array(1)), /Blöcke/],
    [graph(Object.assign([minimal.nodes[0]], { extra: true })), /Blöcke/],
    [graph([...nodes, block(64, "OR", 0, 8)]), /Blöcke.*64/],
    [graph(nodes, [...wires, wires[0], wires[0], wires[0]]), /Leitungen.*128/],
    [graph(minimal.nodes, [null]), /Leitung 1/], [graph(minimal.nodes, new Array(1)), /Leitungen/],
    [graph([null]), /Block.*1/], [replaceNode(0, { extra: true }), /Block.*1.*Felder/],
    [replaceNode(0, { type: "and" }), /Block.*1.*Blocktyp/], [replaceNode(0, { type: "constructor" }), /Block.*1.*Blocktyp/],
    [graph([block(1, "IN", 0, 0)]), /Block.*1.*operand/], [graph([block(1, "AND", 0, 0, "S5.I0")]), /Block.*1.*Felder/],
    [replaceNode(1, { id: 1 }), /Block.*1.*mehrfach/],
    [replaceNode(1, { x: 0 }), /Block.*2.*Rasterzelle.*Block.*1/],
    [graph(minimal.nodes, [{ ...wire(1, 2), extra: true }]), /Leitung 1.*Felder/],
    [graph(minimal.nodes, [{ from: 1, to: 2 }]), /Leitung 1.*pin/],
  ]) graphError(() => normalize(invalid), diagnostic);
  for (const [field, values] of Object.entries({ id: ["1", true, 0, 65536, 1.5, Infinity],
    x: ["0", -1, 16, 0.5], y: [null, -1, 16, NaN] })) {
    for (const value of values) graphError(() => normalize(replaceNode(0, { [field]: value })), /Block.*1.*Ganzzahl/);
  }
});

test("FUP: Operandensyntax entspricht Ein-/Ausgangskanälen und ASCII-Aliasen; Auflösung bleibt separat", () => {
  const { normalize } = load();
  for (const operand of ["s0.i0", "S125.I15", "_Eingang09", "A".repeat(64), "S2.I1"]) {
    const candidate = replaceNode(0, { operand });
    assert.deepEqual(clone(normalize(candidate)), candidate);
  }
  for (const [index, values] of [[0, ["", "S5.Q0", "S05.I0", "S5.I00", "S5.I16", "S126.I0", "S5.I0 OR TRUE",
    "Start\n", " Start", "ſtart", "A".repeat(65), 1, null]], [1, ["S5.I0", "S5.Q00", "S125.Q16", "Lampé"]]]) {
    for (const operand of values) graphError(() => normalize(replaceNode(index, { operand })), new RegExp(`Block.*${index + 1}`));
  }
});

test("FUP: Anschlussregeln verwerfen unbekannte IDs, falsche Pins, Zweittreiber, Selbstkanten und Zyklen", () => {
  const { normalize } = load();
  const nodes = [minimal.nodes[0], minimal.nodes[1], block(3, "NOT", 1, 1), block(4, "AND", 2, 1), block(5, "OR", 2, 0)];
  for (const [edges, diagnostic] of [
    [[wire("1", 2)], /Leitung 1.*Ganzzahlen/], [[wire(1, 2.5)], /Leitung 1.*Ganzzahlen/],
    [[wire(0, 2)], /Leitung 1.*Ganzzahlen/], [[wire(1, 65536)], /Leitung 1.*Ganzzahlen/],
    [[wire(99, 2)], /Leitung 1.*Quelle.*99/], [[wire(1, 99)], /Leitung 1.*Ziel.*99/],
    [[wire(2, 3)], /Leitung 1.*Block.*3.*Pin 0.*keinen Ausgang/], [[wire(3, 1)], /Leitung 1.*Block.*1.*keine Eingangspins/],
    [[wire(1, 2, "0")], /Leitung 1.*Block.*2.*Eingangspin/], [[wire(1, 3, 1)], /Leitung 1.*Block.*3.*Eingangspin/],
    [[wire(1, 4, 2)], /Leitung 1.*Block.*4.*Eingangspin/], [[wire(1, 5, -1)], /Leitung 1.*Block.*5.*Eingangspin/],
    [[wire(1, 5, 0.5)], /Leitung 1.*Block.*5.*Eingangspin/],
    [[wire(1, 2), wire(3, 2)], /Leitung 2.*Block.*2.*Pin 0.*Treiber/],
    [[wire(1, 2), wire(1, 2)], /Leitung 2.*Pin 0.*Treiber/],
    [[wire(3, 3)], /Leitung 1.*Block.*3.*Pin 0.*Selbstverbindung/],
    [[wire(3, 4), wire(4, 3)], /Leitung 2.*Pin 0.*Zyklus/],
    [[wire(3, 4), wire(4, 5, 1), wire(5, 3)], /Leitung 3.*Pin 0.*Zyklus/],
  ]) graphError(() => normalize(graph(nodes, edges)), diagnostic);
  const branched = graph(nodes, [wire(1, 4), wire(1, 4, 1), wire(4, 5), wire(1, 5, 1), wire(5, 2)]);
  assert.deepEqual(clone(normalize(branched)), branched);
});

test("FUP: echtes Raster, Blocktypen, beschriftete Pins, Leitungs-SVG und Abzweigpunkte des Beispiels", () => {
  const f = mount(example, { symbols: exampleProject.symbols });
  const grid = f.root.querySelector(".fup-grid");
  const cells = grid.querySelectorAll(".fup-cell");
  assert.equal(cells.length, 5 * 4);
  const axis = (start, size, samples) => {
    let edge = 0;
    for (const cell of samples) {
      assert.equal(px(cell.style[start]), edge);
      assert.ok(px(cell.style[size]) > 0);
      edge += px(cell.style[size]);
    }
    assert.equal(px(grid.style[size]), edge);
  };
  axis("left", "width", cells.slice(0, 5));
  axis("top", "height", cells.filter((_, i) => i % 5 === 0));
  for (const { id, type, x, y, operand } of example.nodes) {
    const body = f.get(`node-${id}`);
    assert.equal(body.closest(".fup-cell"), cells[y * 5 + x]);
    assert.match(body.getAttribute("aria-label"), new RegExp(`Block.*${id}.*${type}.*Spalte ${x}, Zeile ${y}`));
    if (operand) assert.equal(body.querySelector(".fup-block-operand").textContent, operand);
  }
  assert.equal(f.get("in-1-0"), undefined);
  assert.equal(f.get("out-8"), undefined);
  assert.equal(f.get("in-4-1"), undefined);
  assert.match(f.get("out-1").getAttribute("aria-label"), /2 Leitungen/);
  assert.match(f.get("in-5-0").getAttribute("aria-label"), /von Block.*1/);
  assert.match(f.get("in-5-1").getAttribute("aria-label"), /von Block.*2/);
  const svg = grid.querySelector("svg");
  assert.equal(svg.getAttribute("aria-hidden"), "true");
  const runs = wirePaths(svg).flatMap(wireRuns);
  assert.deepEqual(new Set(runs.map(({ axis }) => axis)), new Set(["H", "V"]));
  assert.ok(svg.querySelectorAll("circle").some((node) => node.getAttribute("data-net-highlight") === "true"), "Echte Verzweigung des gewählten Quellsignals");
  assert.match(f.root.querySelector(".fup-diagnostics").textContent, /Keine offenen Anschlüsse oder Bezüge/);
  assert.deepEqual(f.proposals, []);
});

test("FUP-Stromfluss folgt Block-IDs, Pins und verzweigten Leitungszügen unabhängig von der Auswahl", () => {
  // Absichtlich keine Sortierung nach ID oder Berechnungsreihenfolge. Beide
  // Fan-outs (IN und NOT) versorgen je zwei Blöcke mit unterschiedlichen Pins.
  const initial = graph([
    block(41, "IN", 0, 1, "S5.I0"), block(208, "OUT", 3, 3, "S5.Q1"), block(92, "AND", 2, 0),
    block(3, "NOT", 1, 2), block(72, "OUT", 3, 0, "S5.Q0"), block(11, "OR", 2, 3),
  ], [wire(41, 3), wire(41, 92), wire(3, 92, 1), wire(41, 11), wire(3, 11, 1), wire(92, 72), wire(11, 208)]);
  const sample = (scan_seq, values) => ({ language: "FUP", scan_seq, age_ms: 4,
    nodes: initial.nodes.map(({ id }, index) => ({ id, value: values[index] })) });
  const a = sample(23, [true, true, false, false, false, true]);
  const b = sample(24, [false, true, false, true, false, true]);
  const original = clone(initial);
  const f = mount(initial, { editable: false });
  const board = () => f.root.querySelector(".fup-grid");
  const scroll = () => f.root.querySelector(".fup-scroll");
  const canvas = () => board().querySelector("svg");
  const banner = () => f.root.querySelector(".scan-flow-status");
  const drawing = () => [...wirePaths(canvas()), ...canvas().querySelectorAll("circle")];
  const neutral = (key) => {
    const node = f.get(key);
    return [node.getAttribute("aria-label"), node.title];
  };
  const neutralNot = neutral("node-3"), neutralPin = neutral("in-92-0");

  function assertProbe(probe, selected) {
    const values = new Map(probe.nodes.map(({ id, value }) => [id, String(value)]));
    const pin = (key, value) => {
      const node = f.get(key);
      assert.equal(node.dataset.flow, value, key);
      assert.match(node.getAttribute("aria-label"), new RegExp(`Wert ${value.toUpperCase()}$`), key);
    };
    assert.equal(banner().hidden, false);
    assert.match(banner().textContent, new RegExp(`Scan #${probe.scan_seq}.*TRUE.*FALSE`));
    for (const { id, type } of initial.nodes) {
      const body = f.get(`node-${id}`), value = values.get(id);
      assert.equal(body.dataset.flow, value, `Block ${id}`);
      assert.equal(body.getAttribute("aria-pressed"), String(id === selected), `Auswahl Block ${id}`);
      const badge = body.querySelector(".fup-flow-value");
      assert.equal(badge.hidden, false);
      assert.equal(badge.textContent, value.toUpperCase(), `Block ${id} (${type})`);
      assert.match(body.getAttribute("aria-label"), new RegExp(`Wert ${value.toUpperCase()}$`));
      if (type !== "OUT") pin(`out-${id}`, value);
    }
    const paths = wirePaths(canvas()).map((path) => ({ path, runs: wireRuns(path) }));
    function attached({ runs }, button) {
      const [x, y] = pinPoint(button);
      return runs.some(({ axis, fixed, lo, hi }) => axis === "H" && fixed === y && lo <= x && x <= hi);
    }
    for (const { from, to, pin: index } of initial.wires) {
      const input = `in-${to}-${index}`, label = `${from} → ${to}:${index}`;
      pin(input, values.get(from)); // Bei NOT/AND/OR zählt hier der Treiber und nicht der Zielwert.
      const nets = paths.filter((net) => attached(net, f.get(`out-${from}`)));
      assert.equal(nets.length, 1, label);
      assert.ok(attached(nets[0], f.get(input)), label);
      assert.equal(nets[0].path.getAttribute("data-flow"), values.get(from), label);
      assert.equal(nets[0].path.getAttribute("data-net-highlight"), String(from === selected), label);
    }
    const highlight = drawing().filter((node) => node.getAttribute("data-net-highlight") === "true");
    assert.ok(highlight.some((node) => svgClass(node, "fup-wire-vertical")), "Senkrechter Leitungszug des gewählten Fan-outs");
    assert.ok(highlight.some((node) => svgClass(node, "fup-junction")), "Sichtbarer Abzweig am gewählten Fan-out");
    assert.ok(highlight.every((node) => node.getAttribute("data-flow") === values.get(selected)));
    assert.ok(drawing().every((node) => ["true", "false"].includes(node.getAttribute("data-flow"))));
    assert.equal(canvas().querySelectorAll("path").find((path) => svgClass(path, "fup-wire-preview")).getAttribute("data-flow"), null);
  }

  f.observe(null, "RUN");
  assert.equal(banner().textContent, "Kein aktueller Stromfluss");
  const grid = board(), viewport = scroll(), svg = canvas(), paths = drawing(), focus = f.get("in-92-0");
  Object.assign(viewport, { scrollLeft: 81, scrollTop: 49 });
  focus.focus();
  f.observe(a, "RUN");
  assertProbe(a, 41);
  f.sync({ graph: clone(initial) });
  f.observe(b, "RUN");
  assertProbe(b, 41);
  assert.equal(board(), grid);
  assert.equal(canvas(), svg);
  assert.equal(scroll(), viewport);
  paths.forEach((node, index) => assert.equal(drawing()[index], node));
  assert.equal(f.get("in-92-0"), focus);
  assert.equal(f.document.activeElement, focus);
  assert.deepEqual([scroll().scrollLeft, scroll().scrollTop], [81, 49]);

  f.click("node-3", 0);
  assert.equal(f.document.activeElement, f.get("selection-info", "p"));
  assert.deepEqual([scroll().scrollLeft, scroll().scrollTop], [81, 49]);
  assertProbe(b, 3);
  f.click("extent", 0);
  assert.equal(f.document.activeElement, f.get("extent"));
  assertProbe(b, 3);
  // Nächster Scan mit umgekehrten Pegeln an beiden Fan-outs.
  const c = { ...a, scan_seq: 25 };
  f.observe(c, "RUN");
  assertProbe(c, 3);

  const selected = f.get("node-3"), active = f.document.activeElement, afterExtent = scroll();
  f.observe(null, "RUN");
  assert.equal(scroll(), afterExtent);
  assert.equal(f.document.activeElement, active);
  assert.equal(f.get("node-3"), selected);
  assert.equal(selected.getAttribute("aria-pressed"), "true");
  assert.deepEqual(neutral("node-3"), neutralNot);
  assert.deepEqual(neutral("in-92-0"), neutralPin);
  assert.equal(banner().textContent, "Kein aktueller Stromfluss");
  assert.ok(drawing().every((node) => node.getAttribute("data-flow") === null));
  assert.ok(drawing().some((node) => node.getAttribute("data-net-highlight") === "true"));
  for (const node of f.root.querySelectorAll("button")) {
    assert.equal(node.dataset.flow, undefined);
    assert.doesNotMatch(node.getAttribute("aria-label") ?? "", /TRUE|FALSE/);
  }
  assert.ok(f.root.querySelectorAll(".scan-flow-value").every((badge) => badge.hidden && badge.textContent === ""));
  assert.doesNotMatch(f.root.textContent, /\b(?:TRUE|FALSE)\b/);
  f.observe(null, "STOP");
  assert.equal(banner().hidden, true);
  assert.deepEqual(f.plan(), original);
  assert.deepEqual(initial, original);
  assert.deepEqual(f.proposals, []);
  assert.deepEqual(f.changes, []);
});

test("FUP: eine Leitung zur Nachbarspalte bleibt vor einem unverdrahteten Fremd-Pin sichtbar", () => {
  const draft = graph([
    block(1, "IN", 0, 0, "S5.I0"), block(2, "OUT", 1, 2, "S5.Q0"), block(3, "IN", 0, 1, "S5.I1"),
  ], [wire(1, 2)]);
  const f = mount(draft);
  assert.match(f.get("out-3").title, /0 Leitungen/);
  const { paths } = routing(f, draft.wires);
  const [x0, y0] = pinPoint(f.get("out-1")), [x1, y1] = pinPoint(f.get("in-2-0"));
  const runs = paths.flat();
  const spans = ({ lo, hi }, n) => lo <= n && n <= hi;
  const reaches = (run, x, y) => run.axis === "H" && run.fixed === y && spans(run, x);
  const seen = new Set(runs.filter((run) => reaches(run, x0, y0)));
  // Ohne fremdes Netz gibt es keine Kreuzungslücken: Die SVG-Teilstücke müssen sich berühren.
  for (const a of seen) for (const b of runs) {
    const joins = a.axis === b.axis ? a.fixed === b.fixed && a.lo <= b.hi && b.lo <= a.hi
      : spans(a, b.fixed) && spans(b, a.fixed);
    if (joins) seen.add(b);
  }
  assert.ok([...seen].some((run) => reaches(run, x1, y1)), "Durchgehender Leitungszug vom Quell- zum Zielpin");
});

test("FUP: zehn Netze trennen ihre Spuren in beiden Gassen, auch bei anderer Blockwahl", () => {
  // Zehn Quellen in einer Spalte und zehn Senken in einer gemeinsamen Zeile
  // lassen alle Netze durch denselben senkrechten und waagerechten Querschnitt laufen.
  const count = 10;
  const sources = Array.from({ length: count }, (_, i) => block(i + 1, "IN", 2, i + 2, `S5.I${i}`));
  const sinks = sources.map(({ id }, i) => block(id + count, "OUT", i + 4, 13, `S5.Q${i}`));
  const draft = graph([...sources, ...sinks], sources.map(({ id }) => wire(id, id + count)));
  const f = mount(draft);
  const { paths, stroke } = routing(f, draft.wires);
  const firstSource = f.get("node-1").closest(".fup-cell").style;
  const lastSource = f.get(`node-${count}`).closest(".fup-cell").style;
  const firstSink = f.get(`node-${count + 1}`).closest(".fup-cell").style;
  const x = (px(firstSource.left) + px(firstSource.width) + px(firstSink.left)) / 2;
  const y = (px(lastSource.top) + px(lastSource.height) + px(firstSink.top)) / 2;
  for (const [axis, cut] of [["H", x], ["V", y]]) {
    const tracks = paths.flatMap((runs) => {
      const crossing = runs.filter((run) => run.axis === axis && run.lo < cut && cut < run.hi);
      assert.ok(crossing.length <= 1, `${axis}: höchstens eine Spur pro Netz am Querschnitt`);
      return crossing.map(({ fixed }) => fixed);
    }).sort((a, b) => a - b);
    assert.equal(tracks.length, count, `${axis}: zehn Leitungen am Querschnitt ${cut}`);
    for (let i = 1; i < tracks.length; i++) {
      const clearance = tracks[i] - tracks[i - 1] - stroke;
      assert.ok(clearance > 0, `${axis}: freier Abstand zwischen Spuren ${i} und ${i + 1}: ${clearance}px`);
    }
  }

  const geometry = () => {
    const svg = f.root.querySelector("svg");
    return [svg.getAttribute("width"), svg.getAttribute("height"),
      svg.querySelectorAll("path").map((p) => p.getAttribute("d") ?? "").sort(),
      svg.querySelectorAll("circle").map((p) => ["cx", "cy", "r"].map((a) => p.getAttribute(a)).join(" ")).sort()];
  };
  const highlighted = () => wirePaths(f.root.querySelector("svg"))
    .filter((p) => p.getAttribute("data-net-highlight") === "true").map((p) => p.getAttribute("d"));
  const before = geometry(), highlight = highlighted();
  assert.ok(highlight.length);
  f.click("node-2");
  assert.equal(f.get("node-2").getAttribute("aria-pressed"), "true");
  assert.ok(highlighted().length);
  assert.notDeepEqual(highlighted(), highlight, "Die Hervorhebung wechselt tatsächlich das Netz");
  assert.deepEqual(geometry(), before, "Nur die Markierung ändert sich, nicht die SVG-Geometrie");
  assert.deepEqual(f.proposals, []);
});

test("FUP: korrigierbare Entwürfe bleiben sichtbar und markieren Pin, Alias und doppelte physische Spule", () => {
  const draft = graph([
    block(1, "IN", 0, 0, "Fehlt"), block(2, "OUT", 2, 0, "Lampe"), block(3, "OUT", 2, 1, "s5.q0"),
    block(4, "AND", 1, 0), block(5, "IN", 0, 1, "S8.I0"), block(6, "IN", 0, 2, "Lampe"),
  ], [wire(1, 4), wire(4, 2), wire(4, 3)]);
  assert.deepEqual(clone(load().normalize(draft)), draft);
  const f = mount(draft, { symbols: exampleProject.symbols });
  const notes = () => f.root.querySelector(".fup-diagnostics").textContent;
  for (const marker of [/Unfertiger Entwurf/, /Block.*1: Symbol fehlt/, /Block.*2: Ausgang S5.Q0.*mehrfach/,
    /Block.*3: Ausgang S5.Q0.*mehrfach/, /Block.*4, Pin 1:.*nicht verbunden/, /Block.*5:.*keinem OUT/,
    /Block.*5: Station 8.*nicht konfiguriert/, /Block.*6:.*keinen Eingang/]) assert.match(notes(), marker);
  assert.equal(f.get("in-4-0").dataset.pinState, "linked");
  assert.equal(f.get("in-4-1").dataset.pinState, "open");
  const pinHint = f.root.querySelector(".fup-diagnostics").querySelectorAll("button").find((node) => /Block.*4, Pin 1/.test(node.textContent));
  dispatch(pinHint, "click", { detail: 0 });
  assert.equal(f.document.activeElement, f.get("in-4-1"));
  f.sync({ graph: graph([draft.nodes[0]]) });
  assert.match(notes(), /Mindestens ein OUT-Block fehlt/);
  assert.equal(f.get("delete").disabled, true);
  assert.deepEqual(f.proposals, []);
  f.sync({ graph: replaceNode(1, { x: 0 }) });
  assert.equal(f.root.querySelector(".fup-grid"), null);
  assert.match(f.root.querySelector(".fup-schema-error").textContent, /Rasterzelle/);
  f.sync({ graph: null });
  assert.equal(f.root.children.length, 0);
});

test("FUP: Palette → Block → echte Verbindungen per Drag-and-drop, dann Verschieben und Löschen", () => {
  const original = graph(clone(minimal.nodes));
  const f = mount(original);
  drop(f.get("cell-17"), beginDrag(f.get("palette-AND"), "new", "copy"), "copy");
  const nodes = [...minimal.nodes, block(3, "AND", 1, 1)];
  assert.deepEqual(f.plan(), graph(nodes));
  assert.deepEqual(original, graph(minimal.nodes));
  const preview = () => f.root.querySelector("svg").querySelectorAll("path")
    .find((path) => path.getAttribute("class") === "fup-wire-preview");
  const first = beginDrag(f.get("out-1"), "wire", "link");
  const face = f.get("in-3-0").querySelector("span");
  dragOver(face, first, "link");
  assert.match(preview().getAttribute("d"), /^M.+ C/);
  assert.equal(dispatch(face, "drop", { dataTransfer: first }).defaultPrevented, true);
  assert.equal(preview().getAttribute("d"), null);
  drop(f.get("in-3-1"), beginDrag(f.get("out-1"), "wire", "link"), "link");
  drop(f.get("in-2-0"), beginDrag(f.get("out-3"), "wire", "link"), "link");
  const edges = [wire(1, 3), wire(1, 3, 1), wire(3, 2)];
  assert.deepEqual(f.plan(), graph(nodes, edges));
  assert.equal(f.get("in-2-0").dataset.pinState, "linked");
  assert.ok(f.root.querySelector("svg").querySelector("circle"));
  assert.deepEqual(clone(f.proposals), [graph(nodes), graph(nodes, edges.slice(0, 1)), graph(nodes, edges.slice(0, 2)), graph(nodes, edges)]);

  const before = f.root.querySelector("svg").querySelectorAll("path").map((p) => p.getAttribute("d"));
  drop(f.get("cell-18"), beginDrag(f.get("node-3"), "move", "move"), "move");
  const moved = graph([...minimal.nodes, block(3, "AND", 2, 1)], edges);
  assert.deepEqual(f.plan(), moved);
  assert.notDeepEqual(f.root.querySelector("svg").querySelectorAll("path").map((p) => p.getAttribute("d")), before);
  assert.equal(f.document.activeElement, f.get("node-3"));
  f.click("unlink-3-1");
  assert.deepEqual(f.plan().wires, [edges[0], edges[2]]);
  f.click("delete");
  assert.deepEqual(f.plan(), graph(minimal.nodes));
  assert.equal(f.get("in-2-0").dataset.pinState, "open");
  assert.deepEqual(clone(f.proposals[4]), moved, "Spätere Aktionen verändern frühere Proposals nicht");
});

test("FUP: fremde, abgebrochene und unzulässige Drops ändern keinen Graphen", () => {
  const initial = graph([...minimal.nodes, block(3, "NOT", 1, 1), block(4, "NOT", 2, 1)], [wire(1, 2), wire(3, 4)]);
  const f = mount(initial);
  const empty = f.get("cell-2");
  const foreign = new Transfer();
  foreign.setData(mime, "new");
  assert.equal(dispatch(empty, "dragover", { dataTransfer: foreign }).defaultPrevented, false);
  assert.equal(dispatch(empty, "drop", { dataTransfer: foreign }).defaultPrevented, false);
  const cancelled = beginDrag(f.get("palette-OUT"), "new", "copy");
  const site = dragOver(empty, cancelled, "copy");
  dispatch(f.get("palette-OUT"), "dragend", { dataTransfer: cancelled });
  assert.equal(site.dataset.drop, undefined);
  assert.equal(dispatch(empty, "drop", { dataTransfer: cancelled }).defaultPrevented, false);
  drop(f.get("node-1"), beginDrag(f.get("palette-OR"), "new", "copy"), "none");
  assert.match(f.status(), /Rasterzelle.*belegt/);
  drop(f.get("node-1"), beginDrag(f.get("node-3"), "move", "move"), "none");
  drop(f.get("in-2-0"), beginDrag(f.get("out-3"), "wire", "link"), "none");
  assert.match(f.status(), /Block.*2.*Pin 0.*Treiber/);
  drop(f.get("in-3-0"), beginDrag(f.get("out-3"), "wire", "link"), "none");
  assert.match(f.status(), /Selbstverbindung/);
  const backedge = beginDrag(f.get("out-4"), "wire", "link");
  // Der Pin ist frei, die neue Kante wäre aber Teil eines Zyklus.
  dispatch(f.get("in-3-0"), "dragover", { dataTransfer: backedge });
  dispatch(f.get("in-3-0"), "drop", { dataTransfer: backedge });
  assert.match(f.status(), /Zyklus/);
  const wrongTarget = beginDrag(f.get("out-4"), "wire", "link");
  assert.equal(dispatch(f.get("node-1"), "dragover", { dataTransfer: wrongTarget, clientX: 10, clientY: 10 }).defaultPrevented, false);
  dispatch(f.get("node-1"), "drop", { dataTransfer: wrongTarget });
  assert.deepEqual(f.plan(), initial);
  assert.deepEqual(f.proposals, []);
});

test("FUP: Klick und Tastatur können einsetzen, verbinden und über Koordinaten verschieben", () => {
  const f = mount(graph(clone(minimal.nodes)));
  f.click("palette-NOT", 0); // detail 0 wie bei nativer Tastaturaktivierung eines Buttons.
  assert.equal(f.document.activeElement, f.get("position-submit"));
  f.click("to-raster", 0);
  assert.equal(f.document.activeElement, f.get("cell-2"));
  assert.equal(dispatch(f.get("cell-2"), "keydown", { key: "ArrowDown" }).defaultPrevented, true);
  assert.equal(f.document.activeElement, f.get("cell-18"));
  assert.equal(f.get("cell-18").tabIndex, 0);
  f.click("cell-18", 0);
  assert.deepEqual(f.plan().nodes[2], block(3, "NOT", 2, 1));
  f.click("out-1");
  f.click("in-3-0");
  assert.deepEqual(f.plan().wires, [wire(1, 3)]);
  f.click("wire-start", 0);
  const destination = f.get("wire-target", "select");
  assert.equal(f.document.activeElement, destination);
  assert.equal(f.get("connect").disabled, true);
  assert.deepEqual(destination.children.map((option) => option.value), ["", "2:0"]);
  f.choose("wire-target", "2:0");
  assert.equal(f.get("connect").disabled, false);
  f.submit(".fup-position");
  assert.deepEqual(f.plan().wires, [wire(1, 3), wire(3, 2)]);
  assert.equal(f.document.activeElement, f.get("in-2-0"));
  f.choose("block-picker", 3);
  f.click("move", 0);
  f.choose("column", 15);
  f.choose("row", 15);
  f.submit(".fup-position");
  assert.deepEqual(f.plan().nodes[2], block(3, "NOT", 15, 15));
  f.choose("block-type", "IN");
  f.click("type-apply", 0);
  assert.match(f.status(), /keine Eingangspins/);
  assert.equal(f.proposals.length, 4, "Ungültiger Typwechsel emittiert keine Grafik");
});

test("FUP: Rohoperand bleibt bei Poll, ungültigem Submit, Strukturversuchen und RUN erhalten", () => {
  const f = mount(clone(minimal));
  f.click("node-1", 0);
  const raw = "  S5.I3 + ";
  const input = f.type(raw);
  input.focus();
  input.setSelectionRange(2, 5);
  const board = f.root.querySelector(".fup-grid");
  f.sync({ graph: clone(minimal), addresses: [5], symbols: [] });
  assert.equal(f.root.querySelector(".fup-grid"), board);
  assert.equal(f.get("operand", "input"), input);
  assert.equal(f.document.activeElement, input);
  assert.deepEqual([input.value, input.selectionStart, input.selectionEnd], [raw, 2, 5]);
  f.choose("block-picker", 2);
  assert.equal(f.get("block-picker", "select").value, "1");
  f.click("node-2", 0);
  f.click("palette-OUT");
  f.click("delete");
  const dt = new Transfer();
  assert.equal(dispatch(f.get("out-1"), "dragstart", { dataTransfer: dt }).defaultPrevented, true);
  assert.deepEqual(dt.types, []);
  f.submit(".fup-operand");
  assert.equal(input.getAttribute("aria-invalid"), "true");
  assert.match(f.status(), /Block.*1.*ASCII/);
  assert.deepEqual(f.plan(), minimal);
  assert.deepEqual(f.proposals, []);
  assert.deepEqual(f.changes, [true]);

  const staleForm = f.root.querySelector(".fup-operand");
  f.sync({ editable: false });
  const locked = f.get("operand", "input");
  assert.equal(locked.readOnly, true);
  assert.equal(locked.value, raw);
  assert.match(f.root.textContent, /Nur Anzeige/);
  assert.equal(f.get("operand-apply"), undefined);
  assert.equal(f.get("delete"), undefined);
  assert.equal(f.get("palette-OUT"), undefined);
  assert.equal(f.get("out-1").draggable, false);
  input.value = "S5.I12";
  dispatch(input, "input");
  dispatch(staleForm, "submit");
  assert.equal(locked.value, raw);
  assert.deepEqual(f.proposals, []);
  f.sync({ editable: true });
  assert.equal(f.get("operand", "input").value, raw);
  f.type("S5.I3");
  f.submit(".fup-operand");
  assert.deepEqual(f.plan(), replaceNode(0, { operand: "S5.I3" }));
  assert.equal(f.proposals.length, 1);
  assert.deepEqual(f.changes, [true, false]);

  f.type("Noch offen");
  f.sync({ graph: replaceNode(0, { operand: "S5.I12" }) });
  assert.equal(f.get("operand", "input").value, "Noch offen");
  assert.equal(f.get("operand", "input").readOnly, true);
  f.click("operand-revert");
  f.discardOperand();
  assert.equal(f.get("operand", "input").value, "S5.I12");
  assert.deepEqual(f.changes, [true, false, true, false]);
  assert.equal(f.proposals.length, 1);
});

// Host-Komponentengrenze: echtes Markup und app.js, ausschließlich In-Memory-I/O.
const flush = () => new Promise(setImmediate);
const epoch = (revision) => String(revision).padStart(32, "0");
const st = { addresses: [5], symbols: [], program: "S5.Q0 := S5.I0;" };
async function host(initial) {
  const downloads = [], posts = [], prompts = [];
  let current = initial, mode = "STOP", revision = 1, allow = false, blob;
  const { document, root } = offline(read("web/index.html"), (link) => {
    assert.equal(link.href, "blob:offline-fup");
    assert.equal(link.download, "sentinel-projekt.json");
    downloads.push(blob);
  });
  const window = Object.assign(new EventTarget(), { confirm(message) { prompts.push(message); return allow; } });
  const snapshot = () => {
    const { addresses, ...project } = current;
    return { ...project, mode, cycle_ms: 0.125, run_epoch: epoch(revision),
      stations: addresses.map((address) => ({ address, inputs: 0, outputs: 0 })) };
  };
  const context = {
    document, window, location: { hostname: "sentinel.invalid" }, performance: { now: () => 0 },
    AbortSignal: { timeout() {} }, setTimeout() {}, clearTimeout() {}, setInterval() {}, Blob, TextDecoder,
    URL: { createObjectURL(value) { blob = value; return "blob:offline-fup"; }, revokeObjectURL() {} },
    async fetch(path, { method, body }) {
      let data;
      if (method === "GET") {
        if (path === "/api/state") data = snapshot();
        else if (path === "/api/hardware") data = { active: false, stations: [], timestamp: null, message: "Offline" };
      } else if (method === "POST") {
        const payload = JSON.parse(body);
        posts.push({ path, payload });
        if (path === "/api/validate") data = { valid: true, diagnostics: [] };
        else if (path === "/api/project") {
          const { expected, ...saved } = payload;
          current = saved;
          revision++;
          data = snapshot();
        } else if (path === "/api/mode") {
          mode = payload.mode;
          if (mode === "STOP") revision++;
          data = snapshot();
        }
      }
      assert.ok(data, `Keine Offline-Antwort für ${method} ${path}`);
      return { ok: true, status: 200, json: async () => clone(data) };
    },
  };
  load(context);
  runInNewContext(read("web/kop.js"), context, { filename: "web/kop.js" });
  runInNewContext(read("web/app.js"), context, { filename: "web/app.js" });
  await flush();
  const $ = document.getElementById;
  assert.equal($("connection").textContent, "Simulator verbunden");
  return { $, window, root, posts, prompts, downloads, ...controls($("fup-editor")),
    confirm: (value) => { allow = value; },
    async imported(text) {
      const input = $("project-file");
      input.files = [new Blob([text])];
      dispatch(input, "change");
      await flush();
    },
    async exported() {
      const before = downloads.length;
      $("export").click();
      assert.equal(downloads.length, before + 1);
      return downloads.at(-1).text();
    },
  };
}

test("V4-Import: malformed, doppelte Schlüssel und Nicht-Ganzzahl-Schreibweisen werden vor Übernahme abgewiesen", async () => {
  const f = await host(st);
  f.confirm(true);
  const scripts = f.root.querySelectorAll("script");
  const fupScript = scripts.findIndex((script) => /^\/?fup\.js$/.test(script.getAttribute("src") ?? ""));
  const appScript = scripts.findIndex((script) => /^\/?app\.js$/.test(script.getAttribute("src") ?? ""));
  assert.ok(fupScript >= 0 && fupScript < appScript && scripts[fupScript].getAttribute("defer") !== null);
  assert.equal(f.$("fup-new").textContent, "Neuer Funktionsplan");
  const valid = exampleFile.trim();
  const version = JSON.parse(valid);
  for (const [text, message] of [
    [valid.slice(0, -2), /Import fehlgeschlagen/],
    [valid.replace('"version":4', '"version":4.0'), /JSON-Ganzzahlen/],
    [valid.replace('"id":1', '"id":1e0'), /JSON-Ganzzahlen/],
    [valid.replace('"pin":0', '"pin":0.0'), /JSON-Ganzzahlen/],
    [valid.replace('"x":0', '"x":0e+0'), /JSON-Ganzzahlen/],
    [valid.replace('"version":4', '"version":4,"version":4'), /Doppelter JSON-Schlüssel/],
    [valid.replace('"id":1', '"id":1,"\\u0069d":1'), /Doppelter JSON-Schlüssel/],
    [JSON.stringify({ ...version, version: 3 }), /Kontaktplan/],
    [JSON.stringify({ ...version, version: 2 }), /Unbekannte Felder/],
    [JSON.stringify({ ...version, graph: { language: "KOP", rungs: [] } }), /Funktionsplan/],
    [JSON.stringify({ ...version, program: st.program }), /leeren Programmtext/],
    [JSON.stringify({ ...version, symbols: undefined }), /Symbolliste/],
    [JSON.stringify({ ...version, extra: true }), /Unbekannte Felder/],
    [JSON.stringify({ ...version, graph: replaceNode(1, { y: 1 }, example) }), /Rasterzelle/],
    [valid.padEnd(65537, " "), /64 KiB/],
  ]) {
    await f.imported(text);
    assert.match(f.$("feedback").textContent, /^Import fehlgeschlagen:/);
    assert.match(f.$("feedback").textContent, message);
    assert.equal(f.$("fup-panel").hidden, true);
    assert.equal(f.$("editor").value, st.program);
  }
  assert.deepEqual(f.prompts, [], "Ungültige Importe fragen nicht nach Verwerfen");
  const alias = valid.replaceAll('"Wahl"', '"Wahl1e0"');
  const exact = alias.padEnd(65536, " ");
  assert.equal(Buffer.byteLength(exact), 65536);
  await f.imported(exact);
  assert.equal(f.$("fup-panel").hidden, false);
  assert.equal(f.$("kop-panel").hidden, true);
  assert.equal(f.$("validate").textContent, "FUP prüfen");
  assert.equal(f.$("kop-st").hidden, false);
  assert.equal(f.$("kop-new").hidden, false);
  assert.equal(f.$("editor").disabled, true);
  assert.ok(f.root.querySelectorAll(".st-only").every((node) => node.hidden));
  assert.equal(f.window.SentinelSimulatorSnapshot.get().project, null);
  assert.equal(await f.exported(), JSON.stringify(JSON.parse(alias)), "V4-Export ist kompakt und enthält nur die Vertragsfelder");
  assert.deepEqual(f.posts, []);
});

test("V4-Entwürfe können erneut importiert werden, ohne Prüfen/Speichern/Ausführen am Server auszulösen", async () => {
  const f = await host(st);
  f.confirm(true);
  for (const [draft, diagnostic] of [
    [graph([minimal.nodes[0]]), /OUT-Block/],
    [graph(minimal.nodes), /Block 2, Pin 0.*nicht verbunden/],
    [graph([...minimal.nodes, block(3, "IN", 0, 1, "S5.I1")], minimal.wires), /Block 3.*keinem OUT/],
    [replaceNode(0, { operand: "NichtVorhanden" }), /Block 1.*Unbekannter Alias/],
    [graph([...minimal.nodes, block(3, "OUT", 1, 1, "Lampe")], [wire(1, 2), wire(1, 3)]), /Block 3.*S5.Q0.*Spule/],
  ]) {
    const file = { version: 4, ...exampleProject, graph: draft };
    await f.imported(JSON.stringify(file));
    assert.match(f.$("draft").textContent, diagnostic);
    assert.equal(f.$("save").disabled, true);
    assert.equal(f.$("run").disabled, true);
    f.$("validate").click();
    assert.match(f.$("diagnostics").textContent, /Funktionsplan/);
    assert.match(f.$("diagnostics").textContent, diagnostic);
    const exported = await f.exported();
    assert.deepEqual(JSON.parse(exported), file);
    await f.imported(exported);
    assert.deepEqual(JSON.parse(await f.exported()), file);
  }
  assert.deepEqual(f.posts, []);
});

test("FUP-Host validiert den Graphen, speichert mit vollständigem expected, startet mit Epoch und sperrt im RUN", async () => {
  const f = await host(st);
  f.confirm(true);
  await f.imported(exampleFile);
  for (const id of ["validate", "save"]) {
    assert.equal(f.$(id).disabled, false);
    f.$(id).click();
    await flush();
  }
  assert.equal(f.$("run").disabled, false);
  const oldDelete = f.get("delete");
  const transfer = beginDrag(f.get("out-1"), "wire", "link");
  f.$("run").click();
  await flush();
  assert.equal(f.$("mode").dataset.mode, "RUN");
  assert.deepEqual(f.posts, [
    { path: "/api/validate", payload: exampleProject },
    { path: "/api/project", payload: { ...exampleProject, expected: st } },
    { path: "/api/mode", payload: { mode: "RUN", expected: exampleProject, run_epoch: epoch(2) } },
  ]);
  for (const id of ["run", "save", "import", "kop-st", "kop-new"]) assert.equal(f.$(id).disabled, true, id);
  assert.equal(f.get("operand", "input").readOnly, true);
  assert.equal(f.get("out-1").draggable, false);
  assert.equal(f.get("palette-NOT"), undefined);
  dispatch(oldDelete, "click");
  assert.equal(dispatch(f.get("in-4-0"), "drop", { dataTransfer: transfer }).defaultPrevented, false);
  await f.imported(JSON.stringify({ version: 4, ...exampleProject, graph: minimal }));
  assert.match(f.$("feedback").textContent, /nur in STOP/);
  assert.deepEqual(JSON.parse(await f.exported()), { version: 4, ...exampleProject });
  assert.equal(f.posts.length, 3);
  f.$("stop").click();
  await flush();
  assert.equal(f.$("mode").dataset.mode, "STOP");
  assert.deepEqual(f.posts.at(-1), { path: "/api/mode", payload: { mode: "STOP" } });
  assert.equal(f.get("out-1").draggable, true);
  assert.notEqual(f.get("operand", "input").readOnly, true);
});

test("FUP-Host verwirft offenen Rohtext und wechselt das Profil nur nach Bestätigung", async () => {
  const f = await host(exampleProject);
  const raw = "nicht übernommen + ";
  f.type(raw);
  for (const id of ["run", "save", "validate", "export"]) assert.equal(f.$(id).disabled, true, id);
  const unload = new Event("beforeunload", { cancelable: true });
  Object.defineProperty(unload, "returnValue", { value: undefined, writable: true });
  f.window.dispatchEvent(unload);
  assert.equal(unload.defaultPrevented, true);
  f.$("kop-new").click();
  assert.match(f.prompts.at(-1), /Funktionsplan.*KOP[\s\S]*Operandentext/);
  assert.equal(f.$("fup-panel").hidden, false);
  assert.equal(f.get("operand", "input").value, raw);
  assert.equal(f.downloads.length, 0);
  f.confirm(true);
  f.$("kop-new").click();
  assert.equal(f.$("kop-panel").hidden, false);
  assert.equal(f.$("fup-panel").hidden, true);
  assert.equal(f.$("fup-new").hidden, false);
  assert.equal(JSON.parse(await f.exported()).version, 3);
  f.$("fup-new").click();
  assert.match(f.prompts.at(-1), /Kontaktplan.*FUP/);
  assert.deepEqual(JSON.parse(await f.exported()), { version: 4, ...exampleProject, graph: minimal });
  f.confirm(false);
  f.$("kop-st").click();
  assert.match(f.prompts.at(-1), /Funktionsplan.*ST/);
  assert.equal(f.$("fup-panel").hidden, false);
  f.confirm(true);
  f.$("kop-st").click();
  assert.equal(f.$("fup-panel").hidden, true);
  assert.equal(f.$("kop-panel").hidden, true);
  assert.equal(f.$("editor").disabled, false);
  assert.deepEqual(JSON.parse(await f.exported()), { version: 2, addresses: [5], symbols: exampleProject.symbols, program: "" });
  assert.deepEqual(f.posts, []);
});
