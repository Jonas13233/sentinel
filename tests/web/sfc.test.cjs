"use strict";

const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { test } = require("node:test");
const { runInNewContext } = require("node:vm");
const { htmlDocument } = require("./support/offline-dom.cjs");

const read = (file) => readFileSync(join(__dirname, "../..", file), "utf8");
const source = read("web/sfc.js");
const json = (value) => JSON.parse(JSON.stringify(value));
const forbidden = (what) => () => assert.fail(`Nicht offline isoliert: ${what}`);
const step = (id, name, x, y, initial = false, action = null) => ({ id, name, x, y, initial, action });
const edge = (from, to, operand = "S5.I0", negated = false) => ({ from, to, operand, negated });
const graph = (steps, transitions = []) => ({ language: "SFC", steps, transitions });
const minimal = graph([step(1, "Start", 1, 0, true), step(2, "Aktiv", 1, 1, false, "S5.Q0")], [edge(1, 2)]);
const symbols = [["Wahl", "I", 0], ["Weiter", "I", 1], ["Reset", "I", 2],
  ["Links", "Q", 0], ["Rechts", "Q", 1], ["Fertig", "Q", 2]]
  .map(([name, port, bit]) => ({ name, address: 5, port, bit }));
const example = graph([
  step(1, "Start", 1, 0, true), step(2, "Linksweg", 0, 1, false, "Links"),
  step(3, "Rechtsweg", 2, 1, false, "Rechts"), step(4, "Ende", 1, 2, false, "Fertig"),
], [edge(1, 2, "Wahl"), edge(1, 3, "Wahl", true), edge(2, 4, "Weiter"), edge(3, 4, "Weiter"), edge(4, 1, "Reset")]);

function load(document) {
  const window = { fetch: forbidden("window.fetch") };
  runInNewContext(source, { window, document, fetch: forbidden("fetch"), XMLHttpRequest: forbidden("XHR") }, { filename: "web/sfc.js" });
  return window.SentinelSFC;
}

// Nur Plattformlücken des gemeinsamen Offline-DOM ergänzen, keine Editor-Logik.
function offline() {
  const { root, document } = htmlDocument('<div id="sfc-editor"></div>', forbidden, forbidden("Navigation"));
  const descendants = (node) => {
    const path = [];
    for (let at = node; at; at = at.parentNode) path.push(at);
    return path;
  };
  function augment(node) {
    node.nodeType = 1;
    node.style = { setProperty(name, value) { this[name] = value; } };
    node.getBoundingClientRect = () => ({ left: 19, top: 31 });
    node.setSelectionRange = (selectionStart, selectionEnd, selectionDirection) => {
      Object.assign(node, { selectionStart, selectionEnd, selectionDirection });
    };
    node.contains = (target) => descendants(target).includes(node);
    node.closest = (selector) => {
      assert.match(selector, /^\.[\w-]+$/);
      return descendants(node).find((at) => at.className?.split(/\s+/).includes(selector.slice(1))) ?? null;
    };
    node.removeAttribute = (name) => {
      node.attributes.delete(name);
      if (name === "data-drop") delete node.dataset.drop;
    };
    const append = node.append.bind(node);
    node.append = (...children) => append(...children.flatMap((child) => child.nodeType === 11 ? child.children : [child]));
    if (node.tagName === "SELECT") {
      let selected;
      Object.defineProperties(node, {
        options: { get: () => node.querySelectorAll("option") },
        selectedOptions: { get: () => {
          const option = selected === undefined ? node.options.find((item) => !item.disabled) : selected;
          return option ? [option] : [];
        } },
        value: { get: () => node.selectedOptions[0]?.value ?? "",
          set: (raw) => { selected = node.options.find((item) => item.value === String(raw)) ?? null; } },
      });
    }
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
  document.createDocumentFragment = () => Object.assign(document.createElement("fragment"), { nodeType: 11 });
  return document;
}

function dispatch(node, type, fields = {}) {
  assert.ok(node, `DOM-Ziel für ${type}`);
  const event = new Event(type, { bubbles: true, cancelable: true });
  for (const [key, value] of Object.entries({ target: node, ...fields })) Object.defineProperty(event, key, { value });
  const path = [];
  for (let at = node; at; at = at.parentNode) path.push(at);
  for (const at of path) {
    at.dispatchEvent(event);
    if (event.cancelBubble) break;
  }
  return event;
}

function mount(initial = minimal, options = {}) {
  const document = offline(), root = document.getElementById("sfc-editor");
  const proposals = [], dirty = [];
  let view = { graph: initial, addresses: [5], symbols: [], editable: true, status: null, ...options };
  const editor = load(document).mount(root, (candidate) => {
    proposals.push(json(candidate));
    assert.ok(proposals.length < 20, "sync darf onChange nicht rekursiv auslösen");
    sync({ graph: json(candidate) }); // Host nimmt den JSON-Entwurf als eigene Kopie an.
  }, (open) => dirty.push(open));
  function sync(update) {
    view = { ...view, ...update };
    editor.sync(view);
  }
  function get(key) {
    return ["button", "input", "select", "div"].flatMap((tag) => root.querySelectorAll(tag))
      .find((node) => node.dataset.sfcFocus === key);
  }
  function activate(key, viaKeyboard = false) {
    const node = get(key);
    assert.ok(node?.tagName === "BUTTON" && !node.disabled, `Aktiver Button: ${key}`);
    if (viaKeyboard) {
      node.focus();
      if (dispatch(node, "keydown", { key: "Enter" }).defaultPrevented) return;
    }
    // Native Standardaktion, die Node EventTarget nicht erzeugt: Enter aktiviert einen Button
    // mit click.detail=0; ein nicht verhinderter Submit-Button schickt sein Formular ab.
    if (!dispatch(node, "click", { detail: viaKeyboard ? 0 : 1 }).defaultPrevented && node.type === "submit") {
      let form = node.parentNode;
      while (form && form.tagName !== "FORM") form = form.parentNode;
      assert.equal(dispatch(form, "submit", { submitter: node }).defaultPrevented, true);
    }
  }
  function set(key, value) {
    const node = get(key);
    assert.ok(node && !node.disabled && !node.readOnly, `Aktives Feld: ${key}`);
    if (node.type === "checkbox") node.checked = value;
    else node.value = String(value);
    assert.equal(node.type === "checkbox" ? node.checked : node.value, node.type === "checkbox" ? value : String(value));
    dispatch(node, node.type === "text" ? "input" : "change");
    return node;
  }
  function cell(x, y) {
    return root.querySelectorAll(".sfc-cell").find((node) => Number(node.dataset.x) === x && Number(node.dataset.y) === y);
  }
  sync({});
  return { document, root, proposals, dirty, sync, get, activate, set, cell, discardOperand: editor.discardOperand,
    plan: () => json(view.graph), text: (selector) => root.querySelector(selector)?.textContent };
}

function withStep(i, changes, plan = minimal) {
  return graph(plan.steps.map((item, index) => index === i ? { ...item, ...changes } : item), plan.transitions);
}
function withEdge(i, changes, plan = minimal) {
  return graph(plan.steps, plan.transitions.map((item, index) => index === i ? { ...item, ...changes } : item));
}
function diagnostic(value, message) {
  assert.equal(value?.field, "graph");
  assert.match(value.message, message);
  return true;
}

test("SFC: kanonischer Minimalplan und V5-Beispiel; normalize kopiert tief und erhält die Listenreihenfolge", () => {
  const api = load();
  assert.deepEqual(json(api.create([5])), minimal);
  assert.deepEqual(json(api.create([125, 0])), graph([
    step(1, "Start", 1, 0, true), step(2, "Aktiv", 1, 1, false, "S125.Q0"),
  ], [edge(1, 2, "S125.I0")]));
  for (const addresses of [null, [], [2], [5, 5], ["5"], [-1], [126], [5.5]]) {
    assert.throws(() => api.create(addresses), /Stationsliste/);
  }
  assert.deepEqual(JSON.parse(read("examples/schrittkette.json")), { version: 5, addresses: [5], program: "", symbols, graph: example });
  const original = json(example);
  original.steps.reverse();
  original.transitions.reverse();
  const normalized = api.normalize(original);
  assert.deepEqual(json(normalized), original);
  original.steps[0].action = null;
  original.transitions[0].operand = "S5.I15";
  normalized.steps.pop();
  normalized.transitions[1].negated = true;
  assert.equal(normalized.steps[0].action, "Fertig");
  assert.equal(normalized.transitions[0].operand, "Reset");
  assert.equal(original.steps.length, 4);
  assert.equal(original.transitions[1].negated, false);
});

test("SFC: Strukturgrenzen, exakte Felder, Raster, Adressen und unzulässige Kanten", () => {
  const { normalize } = load();
  const ids = [...Array.from({ length: 31 }, (_, i) => i + 1), 65535];
  const steps = ids.map((id, i) => i === 31 ? step(id, `_${"N".repeat(31)}`, 15, 15, false, "s125.q15")
    : step(id, `X${i}`, i % 16, Math.floor(i / 16), i === 0));
  const transitions = ids.flatMap((id, i) => [edge(id, ids[(i + 1) % 32], "s0.i0"), edge(id, ids[(i + 2) % 32], "s0.i0", true)]);
  assert.deepEqual(json(normalize(graph(steps, transitions))), graph(steps, transitions));
  const aliasBoundary = withStep(1, { action: "A".repeat(64) }, withEdge(0, { operand: `_${"Z".repeat(63)}` }));
  assert.deepEqual(json(normalize(aliasBoundary)), aliasBoundary);
  const missingFields = json(minimal);
  delete missingFields.steps[0].action;
  delete missingFields.transitions[0].negated;
  for (const [bad, message] of [
    [null, /Felder/], [[], /Felder/], [{ ...minimal, language: "KOP" }, /Sprache/],
    [{ ...minimal, sfc: { active: 1, executed: null } }, /Felder/], [{ language: "SFC", steps: minimal.steps }, /Felder/],
    [graph([]), /Schritte/], [graph(new Array(1)), /Schritte/], [graph({ 0: minimal.steps[0], length: 1 }), /Schritte/],
    [graph(Object.assign([minimal.steps[0]], { extra: true })), /Schritte/], [graph([null]), /Schritt 1.*Felder/],
    [graph([...steps, step(32, "Z", 0, 15)]), /Schritte.*32/], [graph(steps, [...transitions, edge(1, 4)]), /Transitionen.*64/],
    [graph(minimal.steps, new Array(1)), /Transitionen/], [graph(minimal.steps, [{}]), /Transition 1.*Felder/],
    [graph(missingFields.steps), /Schritt 1.*action/], [graph(minimal.steps, missingFields.transitions), /Transition 1.*negated/],
    [withStep(0, { extra: true }), /Schritt 1.*Felder/], [withEdge(0, { priority: 1 }), /Transition 1.*Felder/],
    [withStep(1, { id: 1 }), /Schritt 2.*eindeutige.*ID/], [withStep(1, { y: 0 }), /Schritt 2.*Rasterzelle/],
    [withStep(1, { name: "sTART" }), /Schritt 2.*mehrfach/], [withStep(1, { initial: true }), /Initialschritt/],
    [withEdge(0, { from: 99 }), /vorhandene Schritte/], [withEdge(0, { to: 99 }), /vorhandene Schritte/],
    [withEdge(0, { to: 1 }), /Selbstübergang/],
    [graph(minimal.steps, [edge(1, 2), edge(1, 2, "S5.I0", true)]), /Kantenpaar/],
    [graph(example.steps, [edge(1, 2), edge(1, 3, "S5.I0", true), edge(1, 4)]), /höchstens zwei/],
  ]) assert.throws(() => normalize(bad), (err) => diagnostic(err, message));
  for (const [field, values] of Object.entries({
    id: ["1", true, 0, 65536, 1.5, Infinity], x: [-1, 16, "1", true, 1.5], y: [-1, 16, null, NaN],
    name: ["", "1Anfang", "Mit Leerzeichen", "Übergang", "Start\n", "A".repeat(33)], initial: [1, "true", null],
    action: ["", "S5.I0", "S05.Q0", "S5.Q00", "S5.Q16", "S126.Q0", "Q0 OR Q1", "Lampe\n", "A".repeat(65), 1],
  })) for (const value of values) assert.throws(() => normalize(withStep(0, { [field]: value })), /Schritt 1/);
  for (const [field, values] of Object.entries({
    from: ["1", true, 0, 65536, 1.5], to: ["2", false, -1, 65536, Infinity], negated: [0, "false", null],
    operand: [null, "", "S5.Q0", "S05.I0", "S5.I00", "S5.I16", "S126.I0", "S5.I0 OR TRUE", "ſtart", "A".repeat(65)],
  })) for (const value of values) assert.throws(() => normalize(withEdge(0, { [field]: value })), /Transition 1/);
});

test("SFC: semantisch unfertige Entwürfe bleiben JSON, nur aufgelöst komplementäre Zweige sind gültig", () => {
  const { normalize, problem } = load();
  const mixed = withEdge(1, { operand: "s5.i0" }, withEdge(0, { operand: "wAhL" }, example));
  for (const plan of [minimal, example, mixed, graph([minimal.steps[0]]),
    graph([...mixed.steps].reverse(), [...mixed.transitions].reverse()),
    withStep(2, { action: "s5.q0" }, example)]) {
    assert.equal(problem(plan, [5], symbols), null);
  }
  for (const [draft, message, addresses = [5], table = symbols] of [
    [withStep(0, { initial: false }), /Initialschritt.*fehlt/],
    [graph(minimal.steps), /Aktiv.*nicht erreichbar/],
    [graph(example.steps, example.transitions.filter(({ to }) => to !== 3)), /Rechtsweg.*nicht erreichbar/],
    [withStep(1, { action: "LampeNeu" }), /Aktiv.*LampeNeu.*Symbol/],
    [withStep(1, { action: "Wahl" }), /Wahl.*keinen Ausgang/],
    [withEdge(0, { operand: "Rechts" }), /Rechts.*keinen Eingang/],
    [withEdge(0, { operand: "S6.I3" }), /Station 6.*nicht konfiguriert/],
    [withEdge(0, { operand: "Wahl" }), /Wahl.*Station 6.*nicht konfiguriert/, [5], [{ ...symbols[0], address: 6 }]],
    [withEdge(0, { operand: "Wahl" }), /Wahl.*nicht eindeutig/, [5], [symbols[0], { ...symbols[0], name: "WAHL", bit: 3 }]],
    [withEdge(0, { operand: "Wahl" }), /Wahl.*mehrfach zugeordnet/, [5], [symbols[0], { ...symbols[0], name: "Choice" }]],
    [withEdge(1, { negated: false }, mixed), /Alternativzweige.*negiert/],
    [withEdge(1, { operand: "Weiter" }, mixed), /Alternativzweige.*denselben.*Eingang/],
  ]) {
    assert.deepEqual(json(normalize(draft)), draft);
    diagnostic(problem(draft, addresses, table), message);
  }
  diagnostic(problem(withEdge(0, { to: 99 }), [5], []), /vorhandene Schritte/);
  const f = mount(mixed, { symbols });
  f.activate("edge-0");
  assert.match(f.text(".sfc-inspector"), /wAhL → S5\.I0/);
  f.set("operand", "Offen");
  f.activate("apply");
  assert.equal(f.plan().transitions[0].operand, "Offen");
  assert.match(f.text(".sfc-diagnostics"), /Offen.*Symbol/);
  assert.match(f.text(".sfc-diagnostics"), /Alternativzweige/);
});

test("SFC: malformed sync zeigt eine Diagnose, lässt keine Bearbeitung zu und erholt sich", () => {
  const f = mount();
  const old = f.get("palette");
  for (const malformed of [[], withStep(0, { name: "<img src=x>" }), withEdge(0, { negated: "false" })]) {
    f.sync({ graph: malformed });
    assert.ok(f.text(".sfc-schema-error"));
    assert.equal(f.root.querySelector(".sfc-grid"), null);
    assert.equal(f.root.querySelector("img"), null);
    assert.equal(f.get("palette"), undefined);
    dispatch(old, "click", { detail: 1 });
    assert.deepEqual(f.proposals, []);
  }
  f.sync({ graph: null });
  assert.equal(f.root.children.length, 0);
  f.sync({ graph: minimal });
  assert.ok(f.get("step-1"));
  assert.equal(f.root.querySelector(".sfc-schema-error"), null);
  assert.deepEqual(f.dirty, []);
});

function px(value) {
  assert.match(value, /^-?\d+(?:\.\d+)?px$/);
  return parseFloat(value);
}
const svgNodes = (root, name) => root.querySelectorAll("path")
  .filter((node) => node.getAttribute("class")?.split(/\s+/).includes(name));
function box(card) {
  const cell = card.parentNode.style;
  const x = px(cell.left) + px(cell["--body-x"]), y = px(cell.top) + px(cell["--body-y"]);
  const half = px(cell["--card-w"]) / 2;
  return { left: x - half, right: x + half, top: y, bottom: y + px(cell["--card-h"]), x };
}

function assertLayout(f, plan) {
  const drawing = f.root.querySelector("svg"), width = Number(drawing.getAttribute("width")), height = Number(drawing.getAttribute("height"));
  const cards = new Map(plan.steps.map(({ id, x, y }) => {
    const card = f.get(`step-${id}`);
    assert.equal(card.parentNode, f.cell(x, y));
    return [id, box(card)];
  }));
  const wires = svgNodes(drawing, "sfc-wire"), arrows = svgNodes(drawing, "sfc-arrow");
  assert.equal(wires.length, plan.transitions.length);
  assert.equal(arrows.length, plan.transitions.length);
  plan.transitions.forEach(({ from, to, operand, negated }, i) => {
    const runs = wires[i].getAttribute("d").split(/\s+(?=M)/).map((part) => {
      const match = /^M(\d+(?:\.\d+)?) (\d+(?:\.\d+)?)([HV])(\d+(?:\.\d+)?)$/.exec(part);
      assert.ok(match, `Orthogonales Teilstück: ${part}`);
      const [, rawX, rawY, axis, rawEnd] = match;
      const x = Number(rawX), y = Number(rawY), end = Number(rawEnd);
      const x2 = axis === "H" ? end : x, y2 = axis === "V" ? end : y;
      assert.ok(x <= x2 && x2 <= width && y <= y2 && y2 <= height && (x !== x2 || y !== y2), part);
      for (const rect of cards.values()) {
        assert.ok(x2 <= rect.left || x >= rect.right || y2 <= rect.top || y >= rect.bottom, `${part} führt durch eine Schrittkarte`);
      }
      return { x, y, x2, y2 };
    });
    const [, arrowX, arrowY] = /^M(\d+) (\d+)l/.exec(arrows[i].getAttribute("d")) ?? [];
    const target = cards.get(to);
    assert.equal(Number(arrowY), target.top);
    assert.ok(target.left < Number(arrowX) && Number(arrowX) < target.right);
    assert.ok(runs.some(({ x, x2, y2 }) => x === Number(arrowX) && x === x2 && y2 === target.top), `Kante ${from} → ${to} endet nicht am Pfeil`);
    const label = f.get(`edge-${i}`), origin = cards.get(from), x = px(label.style.left), y = px(label.style.top);
    assert.ok(origin.left < x && x < origin.right && y > origin.bottom && y < height);
    assert.ok(runs.some((run) => run.x === x && run.x2 === x && run.y <= y && y <= run.y2), `Bedingung ${i + 1} liegt nicht auf dem Abgang`);
    assert.equal(label.textContent, `${negated ? "¬ " : ""}${operand}`);
    const [a, b] = [from, to].map((id) => plan.steps.find((item) => item.id === id).name);
    assert.ok(label.getAttribute("aria-label").includes(`${a} → ${b}`));
  });
}

test("SFC: Rasterlayout zeichnet Verzweigung, Konvergenz und Rückführung ohne Schritte zu durchqueren", () => {
  const f = mount(example, { symbols });
  assertLayout(f, example);
  const exits = [0, 1].map((i) => f.get(`edge-${i}`));
  assert.notEqual(exits[0].style.left, exits[1].style.left);
  assert.equal(exits[0].style.top, exits[1].style.top);
  assert.ok(svgNodes(f.root, "sfc-branch-line")[0].getAttribute("d"));
  assert.equal(f.root.querySelectorAll(".sfc-cell").length, 9);
  f.activate("extent", true);
  assert.equal(f.root.querySelectorAll(".sfc-cell").length, 256);
  assert.ok(f.cell(15, 15));
  assertLayout(f, example);
  assert.deepEqual(f.proposals, []);
});

test("SFC: 31 Eingangspfeile an Schritt 32 liegen getrennt und überdecken sich nicht", () => {
  const steps = Array.from({ length: 32 }, (_, i) => step(i + 1, `Schritt${i + 1}`, i % 2, Math.floor(i / 2), i === 0));
  const transitions = steps.slice(0, -1).flatMap(({ id }) => id === 31
    ? [edge(id, id + 1)] : [edge(id, id + 1), edge(id, 32, "S5.I0", true)]);
  const f = mount(graph(steps, transitions)), target = box(f.get("step-32"));
  const number = "([+-]?(?:\\d+(?:\\.\\d*)?|\\.\\d+)(?:[eE][+-]?\\d+)?)";
  const triangle = new RegExp(`^M${number} ${number}l${number} ${number}h${number}[Zz]$`);
  const entries = svgNodes(f.root.querySelector("svg"), "sfc-arrow").map((node) => {
    const path = node.getAttribute("d"), match = triangle.exec(path);
    assert.ok(match, `Dreieckiger SVG-Pfeil: ${path}`);
    const [x, y, dx, dy, width] = match.slice(1).map(Number);
    assert.ok(dy < 0 && width > 0, `Pfeilbasis oberhalb der Spitze: ${path}`);
    return { x, y, height: -dy, left: dx, right: dx + width };
  }).filter(({ x, y }) => y === target.top && target.left < x && x < target.right)
    .sort((a, b) => a.x - b.x);
  assert.equal(entries.length, 31);
  assert.equal(new Set(entries.map(({ x }) => x)).size, 31, "Jeder Eingang hat seine eigene Pfeilspitze");
  for (const [i, a] of entries.entries()) {
    for (const b of entries.slice(i + 1)) {
      // Die Dreiecksseiten verlaufen linear. Am oberen Ende der gemeinsamen
      // Höhe genügt ein Vergleich der Querschnitte; an den Spitzen sind sie getrennt.
      const shared = Math.min(a.height, b.height);
      assert.ok(a.right * (shared / a.height) - b.left * (shared / b.height) <= b.x - a.x,
        `SVG-Eingangspfeile bei x=${a.x} und x=${b.x} überdecken sich`);
    }
  }
});

class Transfer {
  #items = new Map();
  effectAllowed = "uninitialized";
  dropEffect = "none";
  get types() { return [...this.#items.keys()]; }
  setData(type, value) { this.#items.set(type.toLowerCase(), String(value)); }
  getData(type) { return this.#items.get(type.toLowerCase()) ?? ""; }
}
function begin(node, kind, effect) {
  assert.equal(node?.draggable, true);
  const dataTransfer = new Transfer();
  assert.equal(dispatch(node, "dragstart", { dataTransfer }).defaultPrevented, false);
  const mime = "application/x-sentinel-sfc";
  assert.deepEqual(dataTransfer.types, [mime]);
  assert.equal(dataTransfer.getData(mime), kind);
  assert.equal(dataTransfer.effectAllowed, effect);
  return dataTransfer;
}
function dropEvent(f, node, type, dataTransfer) {
  const cell = node.closest(".sfc-cell"), { left, top } = f.root.querySelector(".sfc-grid").getBoundingClientRect();
  return dispatch(node, type, { dataTransfer, clientX: left + px(cell.style.left) + px(cell.style.width) / 2,
    clientY: top + px(cell.style.top) + px(cell.style.height) / 2 });
}
function dragOver(f, node, dataTransfer, effect) {
  assert.equal(dropEvent(f, node, "dragover", dataTransfer).defaultPrevented, true);
  assert.equal(dataTransfer.dropEffect, effect);
  const mark = (dataTransfer.effectAllowed === "link" ? node.closest(".sfc-step") : node.closest(".sfc-cell"));
  assert.equal(mark.dataset.drop, effect === "none" ? "busy" : "ready");
  return mark;
}
function drop(f, node, dataTransfer, effect) {
  const mark = dragOver(f, node, dataTransfer, effect);
  assert.equal(dropEvent(f, node, "drop", dataTransfer).defaultPrevented, true);
  assert.equal(mark.dataset.drop, undefined, "Drop-Markierung wurde entfernt");
}

test("SFC: Palette, Ziehen vom Schrittanschluss zur echten Transition, Verschieben und Löschen", () => {
  const f = mount();
  drop(f, f.cell(2, 0), begin(f.get("palette"), "new", "copy"), "copy");
  assert.deepEqual(f.plan(), graph([...minimal.steps, step(3, "Schritt3", 2, 0)], minimal.transitions));
  assert.match(f.text(".sfc-diagnostics"), /Schritt3.*nicht erreichbar/);
  const target = f.get("step-3").querySelector(".sfc-step-name");
  const drag = begin(f.get("port-1"), "wire", "link");
  dragOver(f, target, drag, "link");
  assert.match(svgNodes(f.root, "sfc-preview")[0].getAttribute("d"), /^M.* C/);
  assert.equal(f.proposals.length, 1, "Dragover darf keine Kante anlegen");
  drop(f, target, drag, "link");
  assert.deepEqual(f.plan().transitions, [edge(1, 2), edge(1, 3, "S5.I0", true)]);
  assert.equal(f.document.activeElement, f.get("operand"));
  assert.equal(f.root.querySelector(".sfc-diagnostics"), null);
  assert.equal(f.get("port-1"), undefined, "Dritter Zweig darf nicht begonnen werden");
  assertLayout(f, f.plan());
  const previous = svgNodes(f.root, "sfc-wire")[1].getAttribute("d");
  drop(f, f.cell(2, 1), begin(f.get("step-3"), "move", "move"), "move");
  assert.deepEqual(f.plan().steps[2], step(3, "Schritt3", 2, 1));
  assert.deepEqual(f.plan().transitions, [edge(1, 2), edge(1, 3, "S5.I0", true)]);
  assert.notEqual(svgNodes(f.root, "sfc-wire")[1].getAttribute("d"), previous);
  assertLayout(f, f.plan());
  f.activate("port-3");
  f.activate("step-2");
  assert.deepEqual(f.plan().transitions.at(-1), edge(3, 2));
  f.activate("step-3");
  f.activate("delete");
  assert.deepEqual(f.plan(), minimal, "Schritt löschen entfernt ein- und ausgehende Kanten");
  f.activate("edge-0");
  f.activate("delete");
  assert.deepEqual(f.plan(), graph(minimal.steps));
  assert.match(f.text(".sfc-diagnostics"), /Aktiv.*nicht erreichbar/);
  assert.deepEqual(f.dirty, [], "Direkte Graphoperationen sind keine offenen Formularwerte");
});

test("SFC: belegte Zellen, Selbstkanten, Duplikate, leere Ziele und externe Drops werden abgewiesen", () => {
  const f = mount();
  drop(f, f.get("step-2"), begin(f.get("step-1"), "move", "move"), "none");
  assert.match(f.text(".sfc-notice"), /belegt/);
  drop(f, f.get("step-1"), begin(f.get("palette"), "new", "copy"), "none");
  for (const id of [1, 2]) {
    drop(f, f.get(`step-${id}`), begin(f.get("port-1"), "wire", "link"), "none");
    assert.match(f.text(".sfc-notice"), /zulässigen Zielschritt/);
  }
  const local = begin(f.get("port-1"), "wire", "link");
  const empty = f.cell(2, 0);
  assert.equal(dropEvent(f, empty, "dragover", local).defaultPrevented, false);
  assert.equal(empty.dataset.drop, undefined);
  assert.equal(dropEvent(f, empty, "drop", local).defaultPrevented, true);
  const external = new Transfer();
  external.setData("application/x-sentinel-sfc", "wire");
  assert.equal(dropEvent(f, f.get("step-2"), "dragover", external).defaultPrevented, false);
  assert.equal(dropEvent(f, f.get("step-2"), "drop", external).defaultPrevented, false);
  assert.deepEqual(f.proposals, []);
  assert.deepEqual(f.plan(), minimal);
});

test("SFC: Klick und Tastatur bieten Palette, Position, Zielschritt und Rückführung ohne Drag-and-drop", () => {
  const f = mount();
  f.activate("palette", true);
  assert.equal(f.document.activeElement, f.get("place-x"));
  f.set("place-x", 15);
  f.set("place-y", 15);
  f.activate("place", true);
  assert.deepEqual(f.plan().steps[2], step(3, "Schritt3", 15, 15));
  assert.equal(f.document.activeElement, f.get("step-3"));
  f.activate("port-2");
  assert.deepEqual(f.get("wire-target").options.map(({ value }) => value), ["", "1", "3"]);
  f.activate("step-3");
  f.activate("step-3", true);
  assert.equal(f.document.activeElement, f.get("name"));
  f.activate("add-edge", true);
  assert.equal(f.document.activeElement, f.get("wire-target"));
  assert.equal(f.get("connect").disabled, true);
  f.set("wire-target", 1);
  f.activate("connect", true);
  assert.equal(f.document.activeElement, f.get("operand"));
  assert.deepEqual(f.plan().transitions, [edge(1, 2), edge(2, 3), edge(3, 1)]);
  assert.equal(f.root.querySelector(".sfc-diagnostics"), null);
  f.set("picker", "step-2");
  f.activate("show", true);
  assert.equal(f.document.activeElement, f.get("step-2"));
  assertLayout(f, f.plan());
});

for (const startFull of [false, true]) {
  const toggle = startFull ? "Belegten Ausschnitt zeigen" : "Gesamtes Raster zeigen";

  test(`SFC: ${toggle} erhält die gewählte freie Spalte und Zeile`, () => {
    const f = mount();
    if (startFull) f.activate("extent");
    f.activate("palette");
    f.set("place-x", 15);
    f.set("place-y", 14);
    assert.equal(f.get("extent").textContent, toggle);
    f.activate("extent");
    assert.equal(Boolean(f.cell(15, 15)), !startFull);
    assert.equal(f.get("palette").getAttribute("aria-pressed"), "true");
    assert.equal(f.get("place-x").value, "15");
    assert.equal(f.get("place-y").value, "14");
    assert.equal(f.get("place").disabled, false);
    assert.deepEqual(f.proposals, []);
    f.activate("place");
    assert.deepEqual(f.plan().steps.at(-1), step(3, "Schritt3", 15, 14));
    assert.deepEqual(f.dirty, []);
  });

  test(`SFC: ${toggle} erhält den gewählten Transitionszielschritt und die Übernahme`, () => {
    const f = mount(example, { symbols });
    if (startFull) f.activate("extent");
    f.activate("port-4");
    assert.equal(f.get("connect").disabled, true);
    f.set("wire-target", 3);
    assert.equal(f.get("connect").disabled, false);
    assert.equal(f.get("extent").textContent, toggle);
    f.activate("extent");
    assert.equal(Boolean(f.cell(15, 15)), !startFull);
    assert.equal(f.get("port-4").getAttribute("aria-pressed"), "true");
    assert.equal(f.get("wire-target").value, "3");
    assert.equal(f.get("connect").disabled, false);
    assert.deepEqual(f.proposals, []);
    f.activate("connect");
    assert.deepEqual(f.plan().transitions.map(({ from, to }) => [from, to]), [[1, 2], [1, 3], [2, 4], [3, 4], [4, 1], [4, 3]]);
    assert.deepEqual(f.dirty, []);
  });
}

test("SFC: offene Aktion, Name, Raster und Eingangsbedingung verlangen Übernehmen oder Verwerfen", () => {
  const f = mount(minimal, { symbols });
  f.set("action", " Unfertig ");
  f.set("name", "NeuerStart");
  f.set("column", 2);
  f.activate("step-2");
  assert.match(f.text(".sfc-notice"), /noch offen/);
  assert.equal(f.get("name").value, "NeuerStart");
  assert.deepEqual(f.proposals, []);
  assert.deepEqual(f.dirty, [true]);
  assert.equal(dispatch(f.get("port-1"), "dragstart", { dataTransfer: new Transfer() }).defaultPrevented, true);
  f.activate("apply", true);
  assert.match(f.text(".sfc-notice"), /ASCII-Symbolname/);
  assert.equal(f.get("action").value, " Unfertig ");
  assert.deepEqual(f.proposals, []);
  f.set("action", "Links");
  f.activate("apply");
  assert.deepEqual(f.plan().steps[0], step(1, "NeuerStart", 2, 0, true, "Links"));
  assert.deepEqual(f.dirty, [true, false]);
  f.activate("edge-0", true);
  f.set("operand", "Weiter");
  f.set("negated", true);
  f.activate("discard");
  assert.equal(f.get("operand").value, "S5.I0");
  assert.equal(f.get("negated").checked, false);
  f.set("operand", "nicht vorhanden");
  f.discardOperand();
  assert.equal(f.get("operand").value, "S5.I0");
  f.set("operand", "Weiter");
  f.set("negated", true);
  f.activate("apply", true);
  assert.deepEqual(f.plan().transitions, [edge(1, 2, "Weiter", true)]);
  assert.deepEqual(f.dirty, [true, false, true, false, true, false, true, false]);
  assert.equal(f.proposals.length, 2);
});

test("SFC: Initialmarkierung kann entfernt oder explizit einem anderen Schritt zugewiesen werden", () => {
  const f = mount(minimal);
  f.set("initial", false);
  assert.equal(f.plan().steps[0].initial, true);
  f.activate("apply");
  assert.deepEqual(f.plan(), withStep(0, { initial: false }));
  assert.match(f.text(".sfc-diagnostics"), /Initialschritt fehlt/);
  f.set("initial", true);
  f.activate("apply");
  f.activate("step-2");
  f.set("initial", true);
  f.activate("apply");
  assert.deepEqual(f.plan().steps.map(({ initial }) => initial), [false, true]);
  assert.match(f.text(".sfc-diagnostics"), /Start.*nicht erreichbar/);
  assert.deepEqual(f.dirty, [true, false, true, false, true, false]);
});

test("SFC: RUN sperrt schreibende Bedienelemente und beendet Drag; Rohtext bleibt verwerfbar", () => {
  const f = mount();
  const transfer = begin(f.get("step-1"), "move", "move");
  dragOver(f, f.cell(2, 0), transfer, "move");
  const run = { mode: "RUN", active: 2, executed: 1 };
  f.sync({ editable: false, status: run });
  for (const key of ["palette", "port-1", "delete", "apply", "add-edge"]) assert.equal(f.get(key), undefined, key);
  assert.equal(f.get("step-1").draggable, false);
  assert.equal(f.get("name").readOnly, true);
  assert.equal(f.get("initial").disabled, true);
  assert.equal(dispatch(f.get("step-1"), "dragstart", { dataTransfer: new Transfer() }).defaultPrevented, true);
  assert.equal(dropEvent(f, f.cell(2, 0), "drop", transfer).defaultPrevented, false);
  f.activate("edge-0", true);
  assert.equal(f.get("operand").readOnly, true);
  assert.equal(f.get("negated").disabled, true);
  f.sync({ editable: true, status: null });
  f.set("operand", "offen   ");
  f.sync({ editable: false, status: run });
  assert.equal(f.get("operand").readOnly, true);
  assert.equal(f.get("operand").value, "offen   ");
  f.activate("discard");
  assert.equal(f.get("operand").value, "S5.I0");
  assert.deepEqual(f.dirty, [true, false]);
  assert.deepEqual(f.proposals, []);
  assert.deepEqual(f.plan(), minimal);
});

test("SFC: Zustandsabfragen markieren Folgezyklus/Auswertung separat, im STOP nur Bereitschaft; kein DOM-Neuaufbau", () => {
  const f = mount(minimal, { editable: false });
  f.activate("edge-0", true);
  const field = f.get("operand"), region = f.get("raster"), drawing = f.root.querySelector("svg");
  const cards = [f.get("step-1"), f.get("step-2")], label = f.get("edge-0");
  field.setSelectionRange(1, 4, "backward");
  region.scrollLeft = 121;
  region.scrollTop = 73;
  const built = f.root.replaceChildren;
  f.root.replaceChildren = forbidden("DOM-Neuaufbau bei Statuswechsel");
  const markers = () => cards.map(({ dataset }) => [dataset.next, dataset.executed, dataset.ready]);
  for (let i = 0; i < 30; i++) {
    const run = { mode: "RUN", active: 2, executed: i % 2 + 1 };
    f.sync({ status: run, graph: json(minimal), addresses: [5], symbols: [] });
    assert.deepEqual(markers(), [["false", String(i % 2 === 0), "false"], ["true", String(i % 2 === 1), "false"]]);
    assert.match(f.text(".sfc-runtime"), /Folgezyklus: Aktiv.*Zuletzt für Ausgänge ausgewertet:/);
    assert.match(cards[i % 2].getAttribute("aria-label"), /Ausgewertet/);
    assert.match(cards[1].getAttribute("aria-label"), /Folgezyklus/);
  }
  f.sync({ status: { mode: "RUN", active: 1, executed: null } });
  assert.deepEqual(markers(), [["true", "false", "false"], ["false", "false", "false"]]);
  assert.match(f.text(".sfc-runtime"), /noch kein Schritt/);
  f.sync({ status: { mode: "STOP", active: 1, executed: null } });
  assert.deepEqual(markers(), [["false", "false", "true"], ["false", "false", "false"]]);
  assert.match(cards[0].getAttribute("aria-label"), /Bereit/);
  assert.match(f.text(".sfc-runtime"), /STOP.*Start.*bereit.*Keine Schrittaktion aktiv/);
  for (const status of [{ mode: "STOP", active: 2, executed: null }, { mode: "RUN", active: 1, executed: 99 }, null]) {
    f.sync({ status });
    assert.deepEqual(markers(), Array.from({ length: 2 }, () => ["false", "false", "false"]));
    assert.match(f.text(".sfc-runtime"), /Kein bestätigter aktueller SFC-Laufzustand/);
  }
  assert.equal(f.root.querySelector("svg"), drawing);
  assert.equal(f.get("edge-0"), label);
  assert.equal(label.getAttribute("aria-pressed"), "true");
  assert.equal(f.get("operand"), field);
  assert.equal(f.document.activeElement, field);
  assert.deepEqual([field.selectionStart, field.selectionEnd, field.selectionDirection], [1, 4, "backward"]);
  assert.equal(f.get("raster"), region);
  assert.deepEqual([region.scrollLeft, region.scrollTop], [121, 73]);
  f.root.replaceChildren = built;
  assert.deepEqual(f.proposals, []);
  assert.deepEqual(f.dirty, []);
});

function withSwappedContinuations() {
  const [left, right, continueLeft, continueRight, reset] = json(example.transitions);
  return graph(json(example.steps), [left, right, continueRight, continueLeft, reset]);
}

function continuationButton(f, name) {
  return f.root.querySelectorAll(".sfc-transition").find((node) => node.getAttribute("aria-label").includes(`${name} → Ende`));
}

for (const focusOperand of [false, true]) {
  test(`SFC: fremdes sync erhält bei vertauschten Weiter-Transitionen Auswahl und ${focusOperand ? "Textfokus" : "Kantenfokus"}`, () => {
    const f = mount(json(example), { symbols });
    const left = continuationButton(f, "Linksweg");
    left.focus(); // Nativer Fokus beim Mausklick.
    dispatch(left, "click", { detail: focusOperand ? 0 : 1 });
    const input = f.get("operand"), clickedLeft = continuationButton(f, "Linksweg");
    assert.ok(clickedLeft && f.root.contains(clickedLeft), "Linksweg → Ende ist nach dem Klick im DOM");
    assert.notEqual(clickedLeft, left, "Der Klick hat den Kantenbutton neu gerendert");
    assert.equal(f.document.activeElement, focusOperand ? input : clickedLeft,
      focusOperand ? "Fokus im Operandenfeld" : "Fokus bleibt auf Linksweg → Ende (2 → 4)");
    assert.equal(input.value, "Weiter");
    if (focusOperand) input.setSelectionRange(1, 4, "forward");

    const foreign = withSwappedContinuations();
    f.sync({ graph: foreign });
    const reorderedLeft = continuationButton(f, "Linksweg");
    assert.ok(reorderedLeft && f.root.contains(reorderedLeft), "Linksweg → Ende ist nach dem Sync im DOM");
    assert.notEqual(reorderedLeft, clickedLeft, "Der Reihenfolgenwechsel erzeugt einen neuen Kantenbutton");
    assert.equal(reorderedLeft.getAttribute("aria-pressed"), "true");
    assert.equal(continuationButton(f, "Rechtsweg").getAttribute("aria-pressed"), "false");
    if (focusOperand) {
      const restored = f.get("operand");
      assert.equal(f.document.activeElement, restored);
      assert.deepEqual([restored.selectionStart, restored.selectionEnd, restored.selectionDirection], [1, 4, "forward"]);
    } else {
      assert.equal(f.document.activeElement, reorderedLeft,
        "Fokus folgt nach dem Reihenfolgenwechsel derselben Kante Linksweg → Ende (2 → 4)");
    }
    assert.deepEqual(f.plan(), foreign);
    assert.deepEqual(f.proposals, []);
    assert.deepEqual(f.dirty, []);
  });
}

test("SFC: fremdes sync fällt bei entfernter Transition ohne Textfeldfokus auf den Initialschritt zurück", () => {
  const f = mount(json(example), { symbols });
  f.activate("edge-2", true);
  assert.equal(f.document.activeElement, f.get("operand"));
  const foreign = json(example);
  foreign.transitions.splice(2, 1); // Rechtsweg → Ende belegt jetzt den bisherigen Index.
  foreign.steps.push(foreign.steps.shift()); // Der Initialschritt ist nicht der erste Listeneintrag.
  f.sync({ graph: foreign });
  assert.equal(f.get("step-1").getAttribute("aria-pressed"), "true");
  assert.equal(continuationButton(f, "Rechtsweg").getAttribute("aria-pressed"), "false");
  assert.equal(f.get("name").value, "Start");
  assert.equal(f.get("operand"), undefined);
  assert.ok(!f.root.querySelectorAll("input").some((node) => node.type === "text" && node === f.document.activeElement),
    "Der bisherige Textfokus darf nicht in ein anderes Textfeld wandern");
  assert.deepEqual(f.proposals, []);
  assert.deepEqual(f.dirty, []);
});

test("SFC: selbst übernommene Zieländerung behält die bearbeitete Transition ausgewählt", () => {
  const f = mount(json(example), { symbols });
  f.activate("edge-2", true);
  f.set("target", 3);
  f.activate("apply");
  assert.deepEqual(f.plan(), withEdge(2, { to: 3 }, example));
  assert.match(f.get("edge-2").getAttribute("aria-label"), /Linksweg → Rechtsweg/);
  assert.equal(f.get("edge-2").getAttribute("aria-pressed"), "true");
  assert.equal(f.get("target").value, "3");
  assert.deepEqual(f.dirty, [true, false]);
  assert.equal(f.proposals.length, 1);
});

test("SFC: vertauschte Weiter-Transitionen verdrängen offenen Rohtext erst nach dem Verwerfen", () => {
  const f = mount(json(example), { symbols });
  f.activate("edge-2", true);
  f.set("operand", " Zwischenstand ");
  f.sync({ graph: withSwappedContinuations() });
  assert.equal(continuationButton(f, "Linksweg").getAttribute("aria-pressed"), "true");
  assert.equal(f.get("operand").value, " Zwischenstand ");
  assert.equal(f.get("operand").readOnly, true);
  assert.deepEqual(f.dirty, [true]);
  f.activate("discard");
  assert.equal(continuationButton(f, "Linksweg").getAttribute("aria-pressed"), "true");
  assert.equal(continuationButton(f, "Rechtsweg").getAttribute("aria-pressed"), "false");
  assert.equal(f.get("operand").value, "Weiter");
  assert.equal(f.get("operand").readOnly, false);
  assert.deepEqual(f.dirty, [true, false]);
  assert.deepEqual(f.proposals, []);
});

test("SFC: unveränderte Polls stören einen laufenden Drag oder offene Rohtexte nicht", () => {
  const f = mount();
  const status = { active: 1, executed: null, mode: "STOP" };
  const transfer = begin(f.get("step-2"), "move", "move"), target = f.cell(2, 1);
  dragOver(f, target, transfer, "move");
  for (let i = 0; i < 15; i++) f.sync({ graph: json(minimal), status: { ...status } });
  assert.equal(f.cell(2, 1), target);
  assert.equal(target.dataset.drop, "ready");
  drop(f, target, transfer, "move");
  assert.deepEqual(f.plan().steps[1], step(2, "Aktiv", 2, 1, false, "S5.Q0"));
  f.activate("edge-0", true);
  const input = f.set("operand", " Zwischenstand ");
  input.setSelectionRange(2, 7, "forward");
  const unchanged = f.plan();
  for (let i = 0; i < 15; i++) f.sync({ graph: json(unchanged), status: i % 2 ? status : null });
  assert.equal(f.get("operand"), input);
  assert.equal(f.document.activeElement, input);
  assert.equal(input.value, " Zwischenstand ");
  assert.deepEqual([input.selectionStart, input.selectionEnd, input.selectionDirection], [2, 7, "forward"]);
  assert.deepEqual(f.plan(), unchanged);
  assert.deepEqual(f.dirty, [true]);
  f.sync({ graph: withEdge(0, { operand: "S5.I2" }, unchanged) });
  assert.equal(f.get("operand").value, " Zwischenstand ");
  assert.equal(f.get("operand").readOnly, true);
  assert.match(f.text(".sfc-notice"), /bisherigen Entwurf/);
  f.activate("discard");
  assert.equal(f.get("operand").value, "S5.I2");
  assert.equal(f.get("operand").readOnly, false);
  assert.deepEqual(f.dirty, [true, false]);
  assert.equal(f.proposals.length, 1);
});
