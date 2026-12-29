"use strict";

const assert = require("node:assert/strict");
const { Blob } = require("node:buffer");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { test } = require("node:test");
const { runInNewContext } = require("node:vm");
const { htmlDocument } = require("./support/offline-dom.cjs");

const read = (file) => readFileSync(join(__dirname, "../..", file), "utf8");
const source = read("web/kop.js");
const exampleFile = read("examples/kontaktplan.json");
const json = (value) => JSON.parse(JSON.stringify(value));
const contact = (operand = "S5.I0", negated = false) => ({ operand, negated });
const section = (...branches) => ({ branches });
const rung = (coil = "S5.Q0", ...sections) => ({ coil, sections: sections.length ? sections : [section([contact()])] });
const graphOf = (...rungs) => ({ language: "KOP", rungs: rungs.length ? rungs : [rung()] });
const example = graphOf(rung("Lampe", section([contact("Start")]),
  section([contact("Freigabe")], [contact("Hand")]), section([contact("Sperre", true)])));
const { symbols } = JSON.parse(exampleFile);
const first = (graph) => graph.rungs[0].sections[0].branches[0];
const filled = (n, make) => Array.from({ length: n }, (_, index) => make(index));

function load(context = { window: {} }) {
  runInNewContext(source, context, { filename: "web/kop.js" });
  return context.window.SentinelKOP;
}

const forbid = (what) => () => assert.fail(`Unzulässige Operation im Offline-Test: ${what}`);

// Nur die fehlenden DOM-Operationen lokal ergänzen; keine KOP-Handler nachbauen.
function offline(markup, follow = forbid("Navigation/Download")) {
  const { root, document } = htmlDocument(markup, forbid, follow);
  function augment(node) {
    node.removeAttribute = (name) => node.attributes.delete(name);
    node.setSelectionRange = (selectionStart, selectionEnd, selectionDirection) => {
      Object.assign(node, { selectionStart, selectionEnd, selectionDirection });
    };
    node.contains = (other) => {
      for (; other; other = other.parentNode) if (other === node) return true;
      return false;
    };
    const classes = () => (node.className ?? "").split(/\s+/).filter(Boolean);
    node.classList = {
      contains: (name) => classes().includes(name),
      add: (name) => { node.className = [...new Set([...classes(), name])].join(" "); },
      remove: (name) => { node.className = classes().filter((part) => part !== name).join(" "); },
    };
    node.closest = (selector) => {
      assert.match(selector, /^\.[\w-]+$/);
      for (let at = node; at; at = at.parentNode) if (at.classList.contains(selector.slice(1))) return at;
      return null;
    };
    for (const child of node.children) augment(child);
    return node;
  }
  augment(root);
  const create = document.createElement;
  document.createElement = (tag) => augment(create(tag));
  document.createElementNS = (namespace, tag) => {
    assert.equal(namespace, "http://www.w3.org/2000/svg");
    return document.createElement(tag);
  };
  document.querySelectorAll = root.querySelectorAll.bind(root);
  document.addEventListener = root.addEventListener.bind(root);
  return { document, root };
}

function dispatch(node, type, properties = {}) {
  assert.ok(node, `DOM-Ziel für ${type}`);
  const event = new Event(type, { bubbles: true, cancelable: true });
  // EventTarget aus Node hat keine DOM-Eltern. Der Pfad wird vor Ausführung der
  // nativen Listener festgehalten; target bleibt auch an Eltern der Ursprung.
  Object.defineProperties(event, Object.fromEntries(Object.entries({ target: node, ...properties })
    .map(([key, value]) => [key, { value }])));
  const path = [];
  for (let at = node; at; at = at.parentNode) path.push(at);
  for (const at of path) {
    at.dispatchEvent(event);
    if (event.cancelBubble) break;
  }
  return event;
}

class DataTransferDouble {
  #data = new Map();
  effectAllowed = "uninitialized";
  dropEffect = "none";
  get types() { return [...this.#data.keys()]; }
  setData(type, data) { this.#data.set(String(type).toLowerCase(), String(data)); }
  getData(type) { return this.#data.get(String(type).toLowerCase()) ?? ""; }
}

function dragFrom(node, effect) {
  assert.equal(node.draggable, true);
  const dataTransfer = new DataTransferDouble();
  const evt = dispatch(node, "dragstart", { dataTransfer });
  assert.equal(evt.defaultPrevented, false);
  assert.equal(dataTransfer.effectAllowed, effect);
  assert.deepEqual(dataTransfer.types, ["application/x-sentinel-kop"]);
  assert.equal(dataTransfer.getData(dataTransfer.types[0]), "contact");
  return dataTransfer;
}

function dropOn(node, dataTransfer, effect) {
  assert.equal(dispatch(node, "dragover", { dataTransfer }).defaultPrevented, true);
  assert.equal(dataTransfer.dropEffect, effect);
  assert.equal(node.classList.contains("kop-drop-ready"), true);
  assert.equal(dispatch(node, "drop", { dataTransfer }).defaultPrevented, true);
  assert.equal(node.classList.contains("kop-drop-ready"), false);
}

const find = (root, key, tag = "button") => root.querySelectorAll(tag).find((node) => node.dataset.kopFocus === key);
function controls(root) {
  const get = (...args) => find(root, ...args);
  function click(key) {
    const node = get(key);
    assert.ok(node && !node.disabled, `Aktives Bedienelement: ${key}`);
    node.click();
  }
  function type(value) {
    const input = get("operand", "input");
    assert.ok(input, "Operanden-Eingabe");
    input.value = value;
    dispatch(input, "input");
    return input;
  }
  function submit() {
    const input = get("operand", "input");
    assert.ok(input, "Operanden-Eingabe");
    assert.equal(dispatch(input.closest(".kop-operand-form"), "submit").defaultPrevented, true);
    return input;
  }
  function apply(value) {
    type(value);
    return submit();
  }
  function discardInput() {
    const button = root.querySelectorAll("button").find((node) => /Eingabe verwerfen/i.test(node.textContent));
    assert.ok(button && !button.disabled, "Aktive Aktion: Eingabe verwerfen");
    button.click();
  }
  function network(value) {
    const nav = get("network", "select");
    nav.value = String(value);
    assert.equal(nav.value, String(value));
    dispatch(nav, "change");
  }
  return { get, click, type, submit, apply, discardInput, network, status: () => root.querySelector(".kop-status").textContent };
}

function mount(graph = graphOf(), options = {}, onDraftChange) {
  const { document } = offline('<div id="kop-editor"></div>');
  const root = document.getElementById("kop-editor");
  const proposals = [];
  const prompts = [];
  let view = { graph, addresses: [5], symbols: [], editable: true, ...options };
  function sync(update) {
    view = { ...view, ...update };
    editor.sync(view);
  }
  // Gleicher Rückkanal wie im Host: eine akzeptierte Struktur wird zurückgespielt.
  const window = { confirm(message) { prompts.push(message); return false; } };
  const editor = load({ document, window, fetch: forbid("fetch") }).mount(root, (next) => {
    proposals.push(json(next));
    sync({ graph: next });
  }, onDraftChange && ((dirty) => onDraftChange(dirty, sync)));
  sync({});
  return {
    document, root, proposals, prompts, sync, discardOperand: () => editor.discardOperand(),
    observe: (sample, mode) => editor.observe(sample, mode), graph: () => json(view.graph), ...controls(root),
  };
}

test("KOP normalisiert exakt verschachtelte V3-Daten als unabhängige Kopie", () => {
  const api = load();
  const raw = json(example);
  const normalized = api.normalize(raw);
  assert.deepEqual(json(normalized), example);
  assert.notEqual(normalized.rungs[0].sections[0].branches[0][0], first(raw)[0]);
  first(raw)[0].operand = "Geaendert";
  assert.equal(first(normalized)[0].operand, "Start");
  assert.deepEqual(json(api.create([125, 0])), graphOf(rung("S125.Q0", section([contact("S125.I0")]))));
  for (const addresses of [[], [2], [5, 5], ["5"], [-1], [126]]) assert.throws(() => api.create(addresses));
});

test("KOP akzeptiert inklusive Grenzen und meldet jede Überschreitung mit Ort", () => {
  const { normalize } = load();
  const rungs = filled(16, (i) => rung(`S5.Q${i}`));
  const sections = filled(16, () => section([contact()]));
  const full = section(...filled(8, () => filled(8, () => contact())));
  for (const valid of [graphOf(...rungs), graphOf(rung("S5.Q0", ...sections)),
    graphOf(rung("S5.Q0", full), rung("S5.Q1", full)),
    graphOf(rung("s0.q0", section([contact("s125.i15"), contact("A".repeat(64), true)])))]) {
    assert.deepEqual(json(normalize(valid)), valid);
  }
  for (const [invalid, diagnostic] of [
    [graphOf(...rungs, rung("S6.Q0")), /Netzwerke.*1 bis 16/],
    [graphOf(rung(), rung("S5.Q1", ...sections, sections[0])), /Netzwerk 2.*Abschnitte.*1 bis 16/],
    [graphOf(rung("S5.Q0", sections[0], section(...filled(9, () => [contact()])))), /Netzwerk 1, Abschnitt 2.*Zweige.*1 bis 8/],
    [graphOf(rung("S5.Q0", section([contact()], filled(9, () => contact())))), /Abschnitt 1, Zweig 2.*Kontakte.*1 bis 8/],
    [graphOf(rung("S5.Q0", full, sections[0])), /Netzwerk 1, Abschnitt 2, Zweig 1, Kontakt 1.*64 Kontakte/],
  ]) assert.throws(() => normalize(invalid), diagnostic);
});

test("KOP verwirft leere Gruppen, Extrafelder, fehlende Einträge und ungeeignete Operanden", () => {
  const { normalize } = load();
  for (const [invalid, diagnostic] of [
    [{ ...graphOf(), language: "ST" }, /Sprache/],
    [{ ...graphOf(), program: "" }, /Kontaktplan.*Felder/],
    [{ language: "KOP", rungs: [] }, /Netzwerke/],
    [graphOf({ ...rung(), note: "" }), /Netzwerk 1.*Felder/],
    [graphOf({ coil: "S5.Q0", sections: [] }), /Netzwerk 1.*Abschnitte/],
    [graphOf(rung("S5.Q0", { ...section([contact()]), comment: "" })), /Abschnitt 1.*Felder/],
    [graphOf(rung("S5.Q0", section())), /Abschnitt 1.*Zweige/],
    [graphOf(rung("S5.Q0", section([]))), /Zweig 1.*Kontakte/],
    [graphOf(rung("S5.Q0", section(new Array(1)))), /Zweig 1.*Kontakte/],
    [graphOf(rung("S5.Q0", section(Object.assign([contact()], { extra: true })))), /Zweig 1.*Kontakte/],
    [graphOf(rung("S5.I0")), /Netzwerk 1, Endspule.*Ausgang/],
  ]) assert.throws(() => normalize(invalid), diagnostic);
  for (const part of [
    "S5.I0", null, { operand: "Start" }, { ...contact(), text: "S5.I1" },
    ...[0, 1, "false", null].map((negated) => contact("Start", negated)),
    ...["S05.I0", "S5.I00", "S5.I16", "S126.I0", "S5.Q0", "S5.I0 OR TRUE", "Start\n", "ſtart", "A".repeat(65), 1]
      .map((operand) => contact(operand)),
  ]) {
    assert.throws(() => normalize(graphOf(rung("S5.Q0", section([contact(), part])))),
      /Netzwerk 1, Abschnitt 1, Zweig 1, Kontakt 2/, JSON.stringify(part));
  }
});

test("Stromlaufplan zeigt Reihenabschnitte, Parallelzweige, Öffner und rechte Endspule", () => {
  const f = mount(example, { symbols });
  const circuit = f.root.querySelector(".kop-circuit");
  const [left, a, b, c, terminal, right] = circuit.children;
  assert.equal(left.className, "kop-rail");
  assert.equal(right.className, "kop-rail");
  const operands = (node) => node.querySelectorAll(".kop-operand").map((part) => part.textContent);
  assert.deepEqual([a, b, c].map((group) => group.children.map(operands)), [[["Start"]], [["Freigabe"], ["Hand"]], [["Sperre"]]]);
  assert.deepEqual(operands(terminal), ["Lampe"]);
  const closer = f.get("part-0.0.0.0");
  const opener = f.get("part-0.2.0.0");
  const coil = f.get("part-0");
  assert.match(closer.getAttribute("aria-label"), /Netzwerk 1.*Schließer: Start/);
  assert.match(opener.getAttribute("aria-label"), /Abschnitt 3.*Öffner: Sperre/);
  assert.match(coil.getAttribute("aria-label"), /Endspule: Lampe/);
  assert.notEqual(closer.querySelector("path").getAttribute("d"), opener.querySelector("path").getAttribute("d"));
  assert.equal(coil.querySelector("svg").getAttribute("aria-hidden"), "true");
  dispatch(opener, "click", { detail: 0 }); // Tastaturaktivierung statt Ziehen.
  assert.equal(f.document.activeElement, f.get("operand", "input"));
  assert.equal(f.document.activeElement.value, "Sperre");
  assert.equal(f.proposals.length, 0);
});

test("KOP-Stromfluss markiert Kontakte, Leitungsstücke und Sammelpunkte des gewählten Netzwerks", () => {
  const initial = graphOf(rung("S5.Q0",
    section([contact(), contact("S5.I1"), contact()], [contact("S5.I0", true)], [contact("S5.I1", true)]),
    section([contact("S5.I2")]), section([contact(), contact("S5.I1", true)])), rung("S5.Q1"));
  // Festes Scan-Ergebnis für I0=TRUE, I1=FALSE, I2=FALSE, kein Eingangswort im Editor.
  const bit = (value, flow) => ({ value, flow });
  const probe = { language: "KOP", scan_seq: 12, age_ms: 3, rungs: [
    { sections: [
      { branches: [[bit(true, true), bit(false, false), bit(true, false)], [bit(true, false)], [bit(false, true)]], flow: true },
      { branches: [[bit(false, false)]], flow: false },
      { branches: [[bit(true, false), bit(false, false)]], flow: false },
    ], coil: false },
    { sections: [{ branches: [[bit(true, true)]], flow: true }], coil: true },
  ] };
  const original = json(initial);
  const f = mount(initial, { editable: false });
  const find = (selector) => f.root.querySelector(selector);
  const all = (selector) => f.root.querySelectorAll(selector);
  const banner = () => find(".scan-flow-status");
  const flow = (nodes) => nodes.map((node) => node.dataset.flow);
  const scroll = () => find(".kop-scroll");
  const neutralLabel = f.get("part-0.0.1.0").getAttribute("aria-label");
  const neutralTitle = f.get("part-0.0.1.0").title;
  function part(key, incoming, outgoing, value) {
    const node = f.get(`part-${key}`);
    assert.deepEqual([node.dataset.flowIn, node.dataset.flow], [incoming, outgoing], key);
    const badge = node.querySelector(".kop-flow-value");
    assert.equal(badge.hidden, false, key);
    assert.equal(badge.textContent, value, key);
    assert.match(node.getAttribute("aria-label"), new RegExp(key.includes(".")
      ? `Eingangswert ${value}, Durchgang ${outgoing.toUpperCase()}` : `Spule ${value}`));
  }
  function firstRung() {
    const groups = all(".kop-section");
    assert.deepEqual(groups.map((node) => [node.dataset.flowIn, node.dataset.flow]), [
      ["true", "true"], ["true", "false"], ["false", "false"],
    ]);
    assert.match(groups[0].getAttribute("aria-label"), /Speisung TRUE, Sammelpunkt TRUE/);
    assert.match(groups[1].getAttribute("aria-label"), /Speisung TRUE, Sammelpunkt FALSE/);
    assert.deepEqual(groups.map((node) => flow(node.children)), [["false", "false", "true"], ["false"], ["false"]]);
    assert.deepEqual(flow(all(".kop-flow-feed")), ["true", "true", "true", "true", "false"]);
    assert.deepEqual(flow(all(".kop-flow-return")), ["false", "false", "true", "false", "false"]);
    assert.deepEqual(flow(all(".kop-flow-gap")), ["true", "false", "false"], "Längsleitungen folgen dem jeweils vorigen Kontakt");
    assert.deepEqual(flow(all(".kop-rail")), ["true", "false"]);
    assert.ok(all(".kop-flow-link").every((line) => !line.hidden));
    part("0.0.0.0", "true", "true", "TRUE");
    part("0.0.0.1", "true", "false", "FALSE");
    part("0.0.0.2", "false", "false", "TRUE");
    part("0.0.1.0", "true", "false", "TRUE");
    part("0.0.2.0", "true", "true", "FALSE");
    part("0.1.0.0", "true", "false", "FALSE");
    part("0.2.0.0", "false", "false", "TRUE");
    part("0.2.0.1", "false", "false", "FALSE");
    part("0", "false", "false", "FALSE");
  }

  f.observe(null, "RUN");
  assert.equal(banner().textContent, "Kein aktueller Stromfluss");
  const viewport = scroll(), firstContact = f.get("part-0.0.0.0");
  viewport.scrollLeft = 85;
  firstContact.focus();
  f.observe(probe, "RUN");
  f.sync({ graph: json(initial) }); // Äquivalentes Host-Echo wie beim Poll.
  f.observe({ ...probe, age_ms: 11 }, "RUN");
  assert.equal(scroll(), viewport);
  assert.equal(f.get("part-0.0.0.0"), firstContact);
  assert.equal(f.document.activeElement, firstContact);
  assert.equal(scroll().scrollLeft, 85);
  assert.equal(banner().hidden, false);
  assert.match(banner().textContent, /Scan #12.*Blau.*Grau.*TRUE\/FALSE/);
  firstRung();

  dispatch(f.get("part-0.0.1.0"), "click", { detail: 0 });
  assert.equal(f.get("part-0.0.1.0").getAttribute("aria-pressed"), "true");
  assert.equal(f.get("part-0.0.0.0").getAttribute("aria-pressed"), "false");
  assert.equal(f.document.activeElement, f.get("selection-info", "h4"));
  assert.equal(scroll().scrollLeft, 85);
  firstRung();
  f.get("network", "select").focus();
  f.network(1);
  assert.equal(f.document.activeElement, f.get("network", "select"));
  assert.equal(f.get("network", "select").value, "1");
  assert.deepEqual(flow(all(".kop-rail")), ["true", "true"]);
  part("1.0.0.0", "true", "true", "TRUE");
  part("1", "true", "true", "TRUE");
  f.network(0);
  firstRung();

  const selected = f.get("part-0.0.1.0");
  const afterNavigation = scroll();
  selected.focus();
  afterNavigation.scrollLeft = 23;
  f.observe(null, "RUN");
  assert.equal(scroll(), afterNavigation);
  assert.equal(scroll().scrollLeft, 23);
  assert.equal(f.document.activeElement, selected);
  assert.equal(selected.getAttribute("aria-label"), neutralLabel);
  assert.equal(selected.title, neutralTitle);
  assert.equal(banner().textContent, "Kein aktueller Stromfluss");
  for (const selector of [".kop-rail", ".kop-section", ".kop-branch", ".kop-flow-link", ".kop-part"]) {
    for (const node of all(selector)) {
      assert.equal(node.dataset.flow, undefined, selector);
      assert.equal(node.dataset.flowIn, undefined, selector);
      assert.doesNotMatch(node.getAttribute("aria-label") ?? "", /TRUE|FALSE/);
    }
  }
  assert.ok(all(".kop-flow-link").every((line) => line.hidden));
  assert.ok(all(".kop-flow-value").every((badge) => badge.hidden && badge.textContent === ""));
  assert.doesNotMatch(f.root.textContent, /\b(?:TRUE|FALSE)\b/);
  f.observe(null, "STOP");
  assert.equal(banner().hidden, true);
  assert.deepEqual(f.graph(), original);
  assert.deepEqual(initial, original);
  assert.deepEqual(f.proposals, []);
});

test("DOM-Drag aus der Palette kopiert an die gewählte Position, Abbruch und fremde Drops ändern nichts", () => {
  const f = mount(graphOf(rung("Lampe", section([contact("Start"), contact("Freigabe")]))), { symbols });
  const opener = f.get("palette-1");
  const slot = f.get("insert-0.0.0.1");
  const dt = dragFrom(opener, "copy");
  assert.equal(dispatch(slot, "dragover", { dataTransfer: dt }).defaultPrevented, true);
  assert.equal(slot.classList.contains("kop-drop-ready"), true);
  dispatch(slot, "dragleave", { dataTransfer: dt, relatedTarget: opener });
  assert.equal(slot.classList.contains("kop-drop-ready"), false);
  dispatch(opener, "dragend", { dataTransfer: dt });
  assert.equal(dispatch(slot, "drop", { dataTransfer: dt }).defaultPrevented, false);
  const foreign = new DataTransferDouble();
  foreign.setData("text/plain", "S5.Q0 := TRUE;");
  assert.equal(dispatch(slot, "dragover", { dataTransfer: foreign }).defaultPrevented, false);
  assert.equal(dispatch(slot, "drop", { dataTransfer: foreign }).defaultPrevented, false);
  assert.equal(f.proposals.length, 0);
  dropOn(slot, dragFrom(opener, "copy"), "copy");
  assert.deepEqual(first(f.graph()), [contact("Start"), contact("S5.I0", true), contact("Freigabe")]);
  assert.equal(f.proposals.length, 1);
  assert.equal(f.document.activeElement, f.get("part-0.0.0.1"));
});

test("DOM-Drag ordnet Kontakte vorwärts um, verschiebt in einen Parallelzweig und verhindert leere Quellzweige", () => {
  const f = mount(graphOf(rung("Lampe", section([contact("Start"), contact("Freigabe"), contact("Sperre", true)], [contact("Hand")]))), { symbols });
  let dt = dragFrom(f.get("part-0.0.0.0"), "move");
  dropOn(f.get("insert-0.0.0.3"), dt, "move");
  assert.deepEqual(first(f.graph()), [contact("Freigabe"), contact("Sperre", true), contact("Start")]);
  dt = dragFrom(f.get("part-0.0.0.1"), "move");
  dropOn(f.get("insert-0.0.1.0"), dt, "move");
  const branches = () => f.graph().rungs[0].sections[0].branches;
  assert.deepEqual(branches(), [[contact("Freigabe"), contact("Start")], [contact("Sperre", true), contact("Hand")]]);
  f.click("del-contact");
  dt = dragFrom(f.get("part-0.0.1.0"), "move");
  const target = f.get("insert-0.0.0.0");
  assert.equal(dispatch(target, "dragover", { dataTransfer: dt }).defaultPrevented, false);
  assert.equal(target.classList.contains("kop-drop-ready"), false);
  dispatch(target, "drop", { dataTransfer: dt }); // Auch ein künstlich zugestellter Drop darf nicht ändern.
  assert.match(f.status(), /Quellzweig.*nicht leer/);
  assert.deepEqual(branches(), [[contact("Freigabe"), contact("Start")], [contact("Hand")]]);
  assert.equal(f.proposals.length, 3);
});

test("Klick-/Touch-Alternative kann einfügen, umpolen, verschieben und ohne leere Gruppen löschen", () => {
  const f = mount(graphOf(rung("Lampe", section([contact("Start")]))), { symbols });
  for (const key of ["del-contact", "del-branch", "del-section", "del-network", "move"]) assert.equal(f.get(key).disabled, true, key);
  f.click("palette-1");
  assert.equal(f.get("palette-1").getAttribute("aria-pressed"), "true");
  f.click("insert-0.0.0.1");
  assert.deepEqual(first(f.graph()), [contact("Start"), contact("S5.I0", true)]);
  f.click("type");
  assert.deepEqual(first(f.graph()), [contact("Start"), contact()]);
  f.click("move");
  assert.equal(f.document.activeElement, f.get("move-cancel"));
  f.click("move-cancel");
  assert.equal(f.proposals.length, 2);
  f.click("move");
  f.click("insert-0.0.0.0");
  assert.deepEqual(first(f.graph()), [contact(), contact("Start")]);
  f.click("del-contact");
  assert.deepEqual(first(f.graph()), [contact("Start")]);
  f.click("add-branch");
  f.click("add-section");
  assert.deepEqual(f.graph().rungs[0].sections, [section([contact("Start")], [contact("S5.I0", true)]), section([contact("S5.I0", true)])]);
  f.click("del-section");
  f.click("part-0.0.1.0");
  f.click("del-branch");
  f.click("add-network");
  assert.deepEqual(f.graph(), graphOf(rung("Lampe", section([contact("Start")])), rung("S5.Q1")));
  assert.equal(f.get("network", "select").value, "1");
  f.click("del-network");
  assert.deepEqual(f.graph(), graphOf(rung("Lampe", section([contact("Start")]))));
  assert.equal(f.get("network", "select").value, "0");
  for (const key of ["del-contact", "del-branch", "del-section", "del-network"]) assert.equal(f.get(key).disabled, true, key);
});

test("Bediengrenzen sperren Hinzufügen am jeweiligen Maximum ohne Entwurfsänderung", () => {
  const full = section(...filled(8, () => filled(8, () => contact())));
  const f = mount(graphOf(...filled(16, (i) => rung(`S5.Q${i}`, i === 0 ? full : section([contact()])))), { addresses: [5, 6] });
  assert.equal(f.get("add-network").disabled, true);
  assert.equal(f.get("add-section").disabled, true);
  assert.equal(f.get("add-branch").disabled, true);
  const slot = f.get("insert-0.0.0.8");
  assert.equal(slot.getAttribute("aria-disabled"), "true");
  f.click("insert-0.0.0.8");
  assert.match(f.status(), /8 Kontakte je Zweig/);
  f.sync({ graph: graphOf(rung("S5.Q0", ...filled(16, () => section([contact()])))) });
  assert.equal(f.get("add-section").disabled, true);
  assert.equal(f.get("add-branch").disabled, false);
  f.sync({ graph: graphOf(rung("S5.Q0", section(...filled(8, () => [contact()])))) });
  assert.equal(f.get("add-branch").disabled, true);
  assert.equal(f.get("add-section").disabled, false);
  const atContactLimit = rung("S5.Q0", section(...filled(8, (i) => filled(i ? 8 : 7, () => contact()))), section([contact()]));
  assert.equal(atContactLimit.sections.flatMap(({ branches }) => branches.flat()).length, 64);
  f.sync({ graph: graphOf(atContactLimit) });
  f.click("insert-0.0.0.7");
  assert.match(f.status(), /64 Kontakte je Netzwerk/);
  assert.equal(f.proposals.length, 0);
});

test("Kontakt und Spule zeigen nur passende Aliasvorschläge; Bezüge und doppelte physische Spulen bleiben sichtbar", () => {
  const g = graphOf(rung("lAmPe", section([contact("sTaRt")])), rung("s5.q0"));
  const f = mount(g, { symbols });
  const options = () => f.root.querySelector("datalist").children.map(({ value }) => value);
  assert.match(f.root.querySelector(".kop-inspector").textContent, /sTaRt → S5\.I0/);
  assert.ok(options().includes("Start") && options().includes("S5.I15"));
  assert.ok(!options().includes("Lampe") && !options().includes("S5.Q15"));
  assert.equal(f.apply("S5.Q0").getAttribute("aria-invalid"), "true");
  assert.match(f.status(), /Kontakt 1.*Eingang/);
  assert.equal(f.proposals.length, 0);
  f.apply("Lampe"); // Syntaktisch ein Alias, semantisch der falsche Pol.
  assert.equal(f.get("part-0.0.0.0").dataset.invalid, "true");
  assert.match(f.root.querySelector(".kop-inspector").textContent, /keinen Eingang/);
  f.apply("sTaRt");
  assert.equal(f.get("part-0.0.0.0").dataset.invalid, undefined);
  f.click("part-0");
  assert.equal(f.get("part-0").dataset.invalid, "true");
  assert.match(f.root.querySelector(".kop-inspector").textContent, /S5\.Q0.*bereits einem anderen Netzwerk als Endspule zugeordnet/);
  assert.ok(options().includes("Lampe") && options().includes("S5.Q15"));
  assert.ok(!options().includes("Start") && !options().includes("S5.I15"));
  assert.equal(f.apply("S5.I0").getAttribute("aria-invalid"), "true");
  f.discardInput();
  f.network(1);
  assert.equal(f.get("part-1").dataset.invalid, "true");
  f.click("part-1");
  f.apply("S5.Q15");
  assert.equal(f.get("part-1").dataset.invalid, undefined);
  f.network(0);
  assert.equal(f.get("part-0").dataset.invalid, undefined);
  assert.match(f.get("part-0").title, /lAmPe/);
  f.sync({ addresses: [6], symbols: [] });
  assert.match(f.get("part-0.0.0.0").title, /Symbol fehlt/);
  f.network(1);
  assert.match(f.get("part-1").title, /Station 5.*nicht konfiguriert/);
  assert.equal(f.proposals.length, 3);
  assert.equal(first(f.graph())[0].operand, "sTaRt");
  assert.equal(f.graph().rungs[0].coil, "lAmPe");
});

test("Operanden-Callback meldet nur synchrone Dirty-Wechsel, auch bei synchronem Host-Echo", () => {
  const changes = [];
  let reporting = false;
  const f = mount(example, { symbols }, (dirty, sync) => {
    assert.equal(typeof dirty, "boolean");
    assert.equal(reporting, false, "sync darf den Callback nicht rekursiv auslösen");
    assert.notEqual(changes.at(-1), dirty);
    reporting = true;
    changes.push(dirty);
    sync({});
    reporting = false;
  });
  assert.deepEqual(changes, []);
  f.type("Start");
  assert.deepEqual(changes, []);
  f.type(" S5.I9 + ");
  assert.deepEqual(changes, [true]);
  f.type("S5.Q0");
  assert.equal(f.submit().getAttribute("aria-invalid"), "true");
  assert.deepEqual(changes, [true]);
  assert.deepEqual(f.proposals, []);
  f.type("Start");
  assert.deepEqual(changes, [true, false]);
  f.apply("S5.I9");
  assert.deepEqual(changes, [true, false, true, false]);
  assert.equal(f.proposals.length, 1);
  assert.equal(first(f.graph())[0].operand, "S5.I9");
  f.type("Nicht übernommen");
  f.discardOperand();
  f.discardOperand();
  assert.deepEqual(changes, [true, false, true, false, true, false]);
  assert.equal(f.get("operand", "input").value, "S5.I9");
  assert.equal(f.proposals.length, 1);
  f.type("Noch ein Entwurf");
  f.discardInput();
  assert.deepEqual(changes, [true, false, true, false, true, false, true, false]);
  assert.equal(f.get("operand", "input").value, "S5.I9");
  assert.equal(f.proposals.length, 1);
});

test("Offener Operand schützt Auswahl, Struktur und Drag/Drop bis zum ausdrücklichen Verwerfen", () => {
  const initial = graphOf(rung("Lampe", section([contact("Start"), contact("Freigabe")]),
    section([contact("Sperre", true)])), rung("S5.Q1"));
  const f = mount(initial, { symbols });
  const started = dragFrom(f.get("palette-1"), "copy");
  const raw = "  S5.I9 + ";
  const protectedDraft = () => {
    assert.equal(f.get("network", "select").value, "0");
    assert.equal(f.get("operand", "input").value, raw);
    assert.deepEqual(f.graph(), initial);
    assert.deepEqual(f.proposals, []);
  };
  f.type(raw);
  if (!f.get("network", "select").disabled) f.network(1);
  protectedDraft();
  for (const key of ["part-0", "part-0.0.0.1", "type", "move", "del-contact", "del-section", "del-network",
    "add-network", "add-section", "add-branch", "palette-1", "insert-0.0.0.1"]) {
    const button = f.get(key);
    if (button && !button.disabled) dispatch(button, "click", { detail: 0 });
    protectedDraft();
  }
  const slot = f.get("insert-0.0.0.1");
  if (slot) {
    dispatch(slot, "dragover", { dataTransfer: started });
    assert.equal(slot.classList.contains("kop-drop-ready"), false);
    dispatch(slot, "drop", { dataTransfer: started });
  }
  protectedDraft();
  for (const key of ["palette-1", "part-0.0.0.0"]) {
    const source = f.get(key);
    if (source?.draggable) {
      const dt = new DataTransferDouble();
      dispatch(source, "dragstart", { dataTransfer: dt });
      assert.deepEqual(dt.types, [], `Kein Drag im Dirty-Zustand: ${key}`);
    }
  }
  protectedDraft();
  assert.match([f.status(), ...f.prompts].join(" "), /noch nicht|übernehmen|verwerfen|unbestätigt/i);
  f.discardInput();
  assert.equal(f.get("operand", "input").value, "Start");
  f.click("part-0.0.0.1");
  assert.equal(f.get("operand", "input").value, "Freigabe");
  f.network(1);
  assert.equal(f.get("network", "select").value, "1");
  assert.deepEqual(f.proposals, []);
});

function assertReadOnlyOperand(root, get, raw) {
  const picker = root.querySelector(".kop-operand-form");
  const input = get("operand", "input");
  assert.ok(picker && input && picker.contains(input), "Geschützter Rohtext bleibt im Lesemodus sichtbar");
  assert.equal(input.value, raw);
  assert.equal(input.readOnly, true);
  assert.equal(picker.tagName, "DIV");
  assert.equal(picker.querySelector("button"), null);
  assert.equal(picker.querySelector("datalist"), null);
  for (const key of ["add-network", "del-network", "type", "move", "del-contact", "del-section",
    "add-section", "add-branch", "palette-0", "palette-1", "insert-0.0.0.0", "insert-0.0.0.1"]) {
    assert.equal(get(key), undefined, `Keine Bearbeitungsaktion im Lesemodus: ${key}`);
  }
  assert.notEqual(get("part-0.0.0.0").draggable, true);
}

function assertWritableOperand(get, raw) {
  const input = get("operand", "input");
  assert.equal(input.value, raw);
  assert.notEqual(input.readOnly, true);
  assert.equal(input.closest(".kop-operand-form").tagName, "FORM");
  for (const key of ["operand-apply", "operand-discard"]) {
    assert.equal(get(key)?.disabled, false, `Aktion wieder verfügbar: ${key}`);
  }
}

test("Lesemodus verwehrt auch bereits begonnene und veraltete Bearbeitungsereignisse", () => {
  const f = mount(example, { symbols });
  const dt = dragFrom(f.get("palette-1"), "copy");
  const add = f.get("add-network");
  const type = f.get("type");
  const slot = f.get("insert-0.0.0.0");
  const form = f.root.querySelector(".kop-operand-form");
  const raw = "  S5.I9 + ";
  const oldInput = f.type(raw);
  f.sync({ editable: false });
  assert.match(f.root.textContent, /Nur Anzeige/);
  assertReadOnlyOperand(f.root, f.get, raw);
  assert.equal(f.root.querySelector(".kop-add-contact"), null);
  const blocked = new DataTransferDouble();
  dispatch(f.get("part-0.0.0.0"), "dragstart", { dataTransfer: blocked });
  assert.deepEqual(blocked.types, []);
  for (const oldControl of [add, type, slot]) dispatch(oldControl, "click");
  oldInput.value = "S5.I10";
  dispatch(oldInput, "input");
  dispatch(form, "submit");
  dispatch(slot, "dragover", { dataTransfer: dt });
  dispatch(slot, "drop", { dataTransfer: dt });
  dispatch(f.get("part-0"), "click", { detail: 0 });
  assert.deepEqual(f.graph(), example);
  assert.equal(f.proposals.length, 0);
  f.sync({ editable: true });
  assertWritableOperand(f.get, raw);
  f.discardInput();
  f.sync({ editable: false });
  dispatch(f.get("part-0"), "click", { detail: 0 });
  assert.equal(f.document.activeElement, f.get("selection-info", "h4"));
  assert.match(f.root.querySelector(".kop-inspector").textContent, /Endspule/);
  f.sync({ editable: true });
  assert.equal(f.get("operand", "input").value, "Lampe");
  f.click("part-0.0.0.0");
  assert.equal(f.get("operand", "input").value, "Start");
});

const flush = () => new Promise(setImmediate);
const kopProject = (graph = example, table = symbols) => ({ addresses: [5], symbols: table, program: "", graph });
const stProject = { addresses: [5], symbols: [], program: "S5.Q0 := S5.I0;" };
const mockEpoch = (revision) => revision.toString(16).padStart(32, "0");
function stateOf(project, mode, inputs = 0) {
  const { addresses, ...logic } = project;
  return { ...logic, mode, cycle_ms: 0.125, stations: addresses.map((address) => ({ address, inputs, outputs: 0 })) };
}

// Tatsächliches Host-Skript und reales Markup, aber alle API-Antworten im Speicher.
async function host(project, initialMode = "STOP") {
  const calls = [];
  const exports = new Map();
  const downloads = [];
  const intervals = [];
  const prompts = [];
  let accept = false;
  let nextState = stateOf(project, initialMode);
  let epochRevision = 1;
  const stateResponse = () => ({ ...nextState, run_epoch: mockEpoch(epochRevision) });
  const { document } = offline(read("web/index.html"), (anchor) => {
    assert.equal(anchor.download, "sentinel-projekt.json");
    const blob = exports.get(anchor.href);
    assert.ok(blob, "Download bleibt im Speicher");
    downloads.push(blob);
  });
  const window = Object.assign(new EventTarget(), {
    confirm(message) { prompts.push(message); return accept; },
  });
  const ctx = {
    window, document, location: { hostname: "sentinel.invalid" },
    performance: { now: () => 0 }, setTimeout() {}, clearTimeout() {},
    setInterval(callback) { intervals.push(callback); },
    AbortSignal: { timeout() {} }, Blob,
    URL: {
      createObjectURL(blob) { const url = `blob:mock/${exports.size}`; exports.set(url, blob); return url; },
      revokeObjectURL() {},
    },
    async fetch(path, { method, body }) {
      const payload = body === undefined ? undefined : JSON.parse(body);
      calls.push({ path, method, payload });
      let data;
      if (method === "GET" && path === "/api/state") data = stateResponse();
      else if (method === "GET" && path === "/api/hardware") data = { active: false, stations: [], message: "Offline-Fixture", timestamp: null };
      else if (method === "POST" && path === "/api/validate") data = { valid: true, diagnostics: [] };
      else if (method === "POST" && path === "/api/project") {
        const { expected, ...saved } = payload;
        nextState = stateOf(saved, "STOP");
        epochRevision++;
        data = stateResponse();
      } else if (method === "POST" && path === "/api/mode") {
        nextState = { ...nextState, mode: payload.mode };
        if (payload.mode === "STOP") epochRevision++;
        data = stateResponse();
      } else return { ok: false, status: 400, json: async () => ({ error: "Keine Offline-Antwort" }) };
      return { ok: true, status: 200, json: async () => json(data) };
    },
  };
  load(ctx);
  runInNewContext(read("web/app.js"), ctx, { filename: "web/app.js" });
  await flush();
  const $ = document.getElementById;
  assert.equal($("connection").textContent, "Simulator verbunden");
  return {
    $, document, window, prompts, ...controls($("kop-editor")),
    confirm: (value) => { accept = value; },
    posts: () => calls.filter(({ method }) => method === "POST").map(({ path, payload }) => ({ path, payload })),
    downloadCount: () => downloads.length,
    unloadWarns() {
      const event = new Event("beforeunload", { cancelable: true });
      Object.defineProperty(event, "returnValue", { value: undefined, writable: true });
      window.dispatchEvent(event);
      return event.defaultPrevented || event.returnValue === "";
    },
    async poll(next) { nextState = next; intervals[0](); await flush(); },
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
      return JSON.parse(await downloads.at(-1).text());
    },
  };
}

test("Simulator-Poll erhält KOP-Entwurf, Fokus und noch nicht übernommene Eingabe; keine stillen POSTs oder Profilwechsel", async () => {
  const initial = kopProject();
  const f = await host(initial);
  assert.equal(f.$("editor").disabled, true);
  assert.equal(f.window.SentinelSimulatorSnapshot.get().project, null);
  f.click("type");
  assert.equal(f.$("save").disabled, false, "Übernommene Strukturänderung wäre ohne offenen Operanden speicherbar");
  const input = f.type("Unfertig");
  f.$("save").click();
  await flush();
  assert.deepEqual(f.posts(), []);
  input.focus();
  input.setSelectionRange(2, 4);
  const localGraph = json(example);
  first(localGraph)[0].negated = true;
  await f.poll(stateOf(initial, "STOP", 7));
  assert.equal(f.$("station-5").querySelector("button").textContent, "I0: 1");
  assert.equal(f.get("operand", "input"), input);
  assert.equal(f.document.activeElement, input);
  assert.deepEqual([input.value, input.selectionStart, input.selectionEnd], ["Unfertig", 2, 4]);
  assert.deepEqual(f.posts(), []);
  f.$("export").click();
  assert.equal(f.downloadCount(), 0);
  const remote = json(example);
  first(remote)[0].operand = "S5.I11";
  await f.poll(stateOf(kopProject(remote), "STOP"));
  assert.equal(f.$("save").disabled, true);
  assert.match(f.$("draft").textContent, /Serverprojekt geändert/);
  await f.poll(stateOf(stProject, "STOP"));
  assert.equal(f.$("kop-panel").hidden, false);
  assert.equal(f.get("operand", "input").value, "Unfertig");
  f.discardInput();
  assert.deepEqual(await f.exported(), { version: 3, ...kopProject(localGraph) });
  assert.deepEqual(f.posts(), []);
});

test("App schützt einen ausschließlich im Operandenfeld offenen Entwurf vor Aktionen und Poll; STOP bleibt möglich", async () => {
  const initial = kopProject();
  const f = await host(initial);
  const raw = "  S5.I9 + ";
  assert.equal(f.$("run").disabled, false);
  assert.equal(f.unloadWarns(), false);
  f.type(raw);
  assert.equal(f.unloadWarns(), true, "Dirty-Callback muss sofort bis zur App wirken");
  for (const id of ["run", "save", "validate", "export"]) {
    f.$(id).click();
  }
  await flush();
  assert.deepEqual(f.posts(), []);
  assert.equal(f.downloadCount(), 0);
  assert.equal(f.get("operand", "input").value, raw);

  const remote = json(example);
  first(remote)[0].operand = "S5.I11";
  await f.poll(stateOf(kopProject(remote), "RUN", 1));
  assert.equal(f.$("mode").dataset.mode, "RUN");
  assertReadOnlyOperand(f.$("kop-editor"), f.get, raw);
  for (const id of ["run", "save", "validate", "export"]) assert.equal(f.$(id).disabled, true, id);
  assert.deepEqual(f.posts(), []);
  assert.equal(f.unloadWarns(), true);
  assert.equal(f.$("stop").disabled, false);
  f.$("stop").click();
  await flush();
  assert.deepEqual(f.posts(), [{ path: "/api/mode", payload: { mode: "STOP" } }]);
  assert.equal(f.$("mode").dataset.mode, "STOP");
  assertWritableOperand(f.get, raw);
  assert.equal(f.unloadWarns(), true);
  f.discardInput();
  assert.equal(f.unloadWarns(), false);
  assert.equal(f.get("operand", "input").value, "Start", "Poll darf den lokalen Bezugsoperanden nicht still ersetzen");
  assert.deepEqual(await f.exported(), { version: 3, ...initial });
});

test("App verwirft offenen Operanden beim Serverstandladen, Import und Sprachwechsel nur nach Bestätigung", async () => {
  const initial = kopProject();
  const raw = "  nicht übernommen + ";
  const replacement = json(example);
  first(replacement)[0].operand = "S5.I11";
  const replacementFile = { version: 3, ...kopProject(replacement) };
  for (const [label, replace, expected] of [
    ["Serverstand laden", (f) => f.$("discard").click(), { version: 3, ...initial }],
    ["Projektimport", (f) => f.imported(JSON.stringify(replacementFile)), replacementFile],
    ["Sprachwechsel", (f) => f.$("kop-st").click(), { version: 2, addresses: [5], symbols, program: "" }],
  ]) {
    const f = await host(initial);
    f.type(raw);
    if (label === "Projektimport") {
      f.confirm(true);
      await f.imported(JSON.stringify({ ...replacementFile, graph: { language: "KOP", rungs: [] } }));
      assert.match(f.$("feedback").textContent, /Import fehlgeschlagen/);
      assert.equal(f.get("operand", "input").value, raw);
      assert.equal(f.unloadWarns(), true);
    }
    f.confirm(false);
    const before = f.prompts.length;
    await replace(f);
    assert.ok(f.prompts.length > before, `${label} muss trotz unverändertem Graph bestätigen lassen`);
    assert.equal(f.get("operand", "input").value, raw, label);
    assert.equal(f.unloadWarns(), true, label);
    f.confirm(true);
    await replace(f);
    // Eine bestätigte Projektänderung kann selbst noch ungespeichert sein;
    // Exportbereitschaft prüft gezielt, dass kein offener Operand übrig ist.
    assert.deepEqual(await f.exported(), expected, label);
    if (label === "Sprachwechsel") {
      assert.equal(f.$("kop-panel").hidden, true);
    } else {
      assert.equal(f.get("operand", "input").value, first(expected.graph)[0].operand, label);
    }
    assert.deepEqual(f.posts(), [], label);
  }
});

test("RUN vom echten Host sperrt KOP-Änderungen in der Oberfläche; STOP gibt sie wieder frei", async () => {
  const initial = kopProject();
  const f = await host(initial);
  const oldType = f.get("type");
  assert.ok(oldType);
  await f.poll(stateOf(initial, "RUN", 1));
  assert.equal(f.$("mode").dataset.mode, "RUN");
  assert.equal(f.$("save").disabled, true);
  assert.equal(f.$("kop-editor").querySelector(".kop-operand-form"), null, "Im RUN darf der Host keine KOP-Bearbeitung anbieten");
  assert.equal(f.get("palette-1"), undefined);
  assert.equal(f.get("insert-0.0.0.1"), undefined);
  assert.notEqual(f.get("part-0.0.0.0").draggable, true);
  dispatch(oldType, "click");
  assert.deepEqual(await f.exported(), { version: 3, ...initial });
  assert.deepEqual(f.posts(), []);
  await f.poll(stateOf(initial, "STOP"));
  f.click("type");
  assert.equal(first((await f.exported()).graph)[0].negated, true);
});

test("Host importiert V3 bis genau 64 KiB, validiert strukturiert und speichert/startet mit vollem expected", async () => {
  const f = await host(stProject);
  const v3 = JSON.parse(exampleFile);
  assert.deepEqual(v3, { version: 3, ...kopProject() });
  assert.deepEqual(await f.exported(), { version: 1, addresses: [5], program: stProject.program });
  const exact = exampleFile.padEnd(65536 - (Buffer.byteLength(exampleFile) - exampleFile.length), " ");
  assert.equal(Buffer.byteLength(exact), 65536);
  f.confirm(true);
  for (const raw of [exact + " ", JSON.stringify({ ...v3, program: stProject.program }),
    JSON.stringify({ ...v3, symbols: undefined }), JSON.stringify({ ...v3, source: "" }),
    JSON.stringify({ ...v3, version: 2 }), JSON.stringify({ ...v3, graph: { ...example, rungs: [] } })]) {
    await f.imported(raw);
    assert.match(f.$("feedback").textContent, /Import fehlgeschlagen/);
    assert.equal(f.$("kop-panel").hidden, true);
    assert.equal(f.$("editor").value, stProject.program);
  }
  assert.equal(f.prompts.length, 0);
  await f.imported(exact);
  assert.equal(f.$("kop-panel").hidden, false);
  assert.equal(f.$("editor").value, "");
  assert.match(f.prompts.at(-1), /ST.*KOP/);
  assert.equal(f.$("run").disabled, true);
  assert.deepEqual(await f.exported(), v3);
  f.$("validate").click();
  await flush();
  assert.match(f.$("diagnostics").textContent, /Entwurf ist gültig/);
  f.$("save").click();
  await flush();
  assert.equal(f.$("run").disabled, false);
  f.$("run").click();
  await flush();
  assert.deepEqual(f.posts(), [
    { path: "/api/validate", payload: kopProject() },
    { path: "/api/project", payload: { ...kopProject(), expected: stProject } },
    { path: "/api/mode", payload: { mode: "RUN", expected: kopProject(), run_epoch: mockEpoch(2) } },
  ]);
  assert.equal(f.$("mode").dataset.mode, "RUN");
});

test("Leerer V3-Symbolbestand bleibt explizit; sauberen KOP-Stand nur bestätigt in V2-ST überführen", async () => {
  const initial = kopProject(graphOf(), []);
  const f = await host(initial);
  const file = { version: 3, ...initial };
  assert.deepEqual(await f.exported(), file);
  await f.poll(stateOf(stProject, "STOP"));
  assert.equal(f.$("kop-panel").hidden, false);
  assert.equal(f.$("save").disabled, true);
  assert.deepEqual(await f.exported(), file);
  await f.poll(stateOf(initial, "STOP"));
  assert.deepEqual(f.posts(), []);

  f.$("kop-st").click(); // Dialog zunächst ablehnen.
  assert.match(f.prompts.at(-1), /Kontaktplan.*ST/);
  assert.deepEqual(await f.exported(), file);
  f.confirm(true);
  f.$("kop-st").click();
  assert.equal(f.$("kop-panel").hidden, true);
  assert.deepEqual(await f.exported(), { version: 1, addresses: [5], program: "" });
  const next = { ...stProject, symbols: [symbols[0]], program: "S5.Q0 := Start;" };
  await f.imported(JSON.stringify({ version: 2, ...next }));
  assert.deepEqual(await f.exported(), { version: 2, ...next });
  assert.deepEqual(f.posts(), []);
  f.$("save").click();
  await flush();
  assert.deepEqual(f.posts(), [{ path: "/api/project", payload: { ...next, expected: initial } }]);
  assert.match(f.$("feedback").textContent, /Projekt gespeichert/);
});
