const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { test } = require("node:test");
const { runInNewContext } = require("node:vm");

const source = readFileSync(join(__dirname, "../..", "web", "logic-builder.js"), "utf8");

// Minimal DOM double; execute the classic script, not a separate logic implementation.
class Element extends EventTarget {
  constructor(tag) {
    super();
    this.tag = tag;
    this.children = [];
    this.dataset = {};
    this.attributes = {};
    this.textContent = "";
    this.disabled = this.readOnly = this.checked = false;
  }
  get value() {
    return this.selected ?? (this.tag === "select" ? this.children[0]?.value ?? "" : "");
  }
  set value(value) {
    this.selected = this.tag !== "select" || this.children.some((option) => option.value === value)
      ? value : "";
  }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) {
    this.children = children;
    this.selected = undefined;
  }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  matches(selector) { return selector === ":disabled" && this.disabled; }
  fire(type) { this.dispatchEvent(new Event(type, { bubbles: true })); }
}

function fixture({ mounted = true, ready = true } = {}) {
  const root = new Element("section");
  const editor = new Element("textarea");
  const addresses = new Element("input");
  const mode = new Element("span");
  const nodes = { "logic-builder": mounted ? root : null, editor, addresses, mode };
  const observers = [];
  const document = Object.assign(new EventTarget(), {
    getElementById: (id) => nodes[id],
    createElement: (tag) => new Element(tag),
    createElementNS: (_, tag) => new Element(tag),
    readyState: ready ? "complete" : "loading",
  });
  addresses.value = "5, 6  125";
  mode.dataset.mode = "STOP";
  const context = {
    document, Event, editor: "bestehendes app.js-Binding",
    MutationObserver: class {
      constructor(callback) { this.callback = callback; }
      observe(node, options) { observers.push({ node, options, callback: this.callback }); }
    },
  };
  runInNewContext("const byId = () => {}; function element() { return 'app.js'; }", context);
  const globalNames = Object.keys(context);
  runInNewContext(source, context);
  assert.equal(context.editor, "bestehendes app.js-Binding");
  assert.equal(context.element(), "app.js");
  assert.deepEqual(Object.keys(context), globalNames);
  if (!ready) {
    assert.equal(root.children.length, 0);
    document.dispatchEvent(new Event("DOMContentLoaded"));
  }
  const notify = (node, attribute) => {
    const entries = observers.filter((entry) => entry.node === node
      && entry.options.attributeFilter.includes(attribute));
    assert.ok(entries.length, attribute);
    for (const entry of entries) entry.callback();
  };
  if (!mounted) return { root, observers };

  const [, controls, diagram, previewLine, insert, status] = root.children;
  const [a, b, gate, q] = controls.children;
  const selects = (group) => [group.children[1].children[0], group.children[3].children[0]];
  const [stationA, bitA] = selects(a);
  const [stationB, bitB] = selects(b);
  const [target, output] = selects(q);
  const [operator, invert] = selects(gate);
  function choose() {
    stationA.value = "5";
    bitA.value = "15";
    stationB.value = "6";
    bitB.value = "1";
    target.value = "125";
    output.value = "3";
    controls.fire("change");
  }
  return {
    editor, addresses, mode, diagram, insert, status, preview: previewLine.children[0],
    controls, operator, invert, stationA, stationB, target, choose, notify,
  };
}

test("optional, ohne globale Namen; initialisiert auch vor DOMContentLoaded", () => {
  const { root, observers } = fixture({ mounted: false });
  assert.equal(root.children.length, 0);
  assert.equal(observers.length, 0);
  assert.equal(fixture({ ready: false }).insert.disabled, true);
});

test("Auswahl steuert Signalbild und Vorschau für AND, OR und XOR mit optionalem NOT", () => {
  const f = fixture();
  f.choose();
  for (const op of ["AND", "OR", "XOR"]) {
    f.operator.value = op;
    f.invert.checked = false;
    f.controls.fire("change");
    assert.equal(f.preview.textContent, `S125.Q3 := S5.I15 ${op} S6.I1;`);
    f.invert.checked = true;
    f.controls.fire("change");
    assert.equal(f.preview.textContent, `S125.Q3 := NOT (S5.I15 ${op} S6.I1);`);
    assert.equal(f.diagram.attributes["aria-label"], `S5.I15 und S6.I1 → ${op} → NOT → S125.Q3`);
  }
  assert.equal(f.editor.value, "");
});

test("hängt nur ST an und sendet je Klick genau ein natives, bubbelndes input-Event", () => {
  const f = fixture();
  f.choose();
  assert.equal(f.insert.type, "button");
  const original = "  S5.Q0 := TRUE;  ";
  const line = "\nS125.Q3 := S5.I15 AND S6.I1;\n";
  const values = [];
  f.editor.value = original;
  f.editor.addEventListener("input", (event) => {
    assert.ok(event instanceof Event);
    assert.equal(event.bubbles, true);
    values.push(f.editor.value);
  });
  f.insert.fire("click");
  f.insert.fire("click");
  assert.deepEqual(values, [original + line, original + line + line.slice(1)]);
  assert.match(f.status.textContent, /angehängt/);
});

test("blockiert RUN, unbekannten Modus, disabled und readonly auch bei veraltetem Buttonzustand", () => {
  const f = fixture();
  f.choose();
  f.editor.value = "Entwurf";
  let inputs = 0;
  f.editor.addEventListener("input", () => { inputs++; });
  for (const [node, attribute, block, restore] of [
    [f.mode, "data-mode", () => { f.mode.dataset.mode = "RUN"; }, () => { f.mode.dataset.mode = "STOP"; }],
    [f.mode, "data-mode", () => { delete f.mode.dataset.mode; }, () => { f.mode.dataset.mode = "STOP"; }],
    [f.editor, "readonly", () => { f.editor.readOnly = true; }, () => { f.editor.readOnly = false; }],
    [f.editor, "disabled", () => { f.editor.disabled = true; }, () => { f.editor.disabled = false; }],
  ]) {
    assert.equal(f.insert.disabled, false);
    block();
    f.insert.fire("click"); // Noch bevor der Observer läuft.
    assert.equal(f.editor.value, "Entwurf");
    assert.equal(inputs, 0);
    assert.equal(f.insert.disabled, true);
    restore();
    f.notify(node, attribute);
    assert.equal(f.insert.disabled, false);
  }
});

test("Adressänderungen aktualisieren die Auswahl ohne entfernte Stationen zu ersetzen", () => {
  const f = fixture();
  f.choose();
  f.addresses.value = "0, 5 125";
  f.notify(f.addresses, "aria-invalid"); // app.js ersetzt den Entwurf ohne input-Event.
  assert.deepEqual(f.stationA.children.map((option) => option.value), ["", "0", "5", "125"]);
  assert.equal(f.stationA.value, "5");
  assert.equal(f.stationB.value, "");
  assert.equal(f.target.value, "125");
  assert.equal(f.insert.disabled, true);
  f.stationB.value = "0";
  f.controls.fire("change");
  assert.equal(f.insert.disabled, false);

  // Auch ohne Event darf eine inzwischen entfernte Station nicht übernommen werden.
  f.addresses.value = "5,125";
  f.insert.fire("click");
  assert.equal(f.editor.value, "");
  assert.equal(f.insert.disabled, true);

  for (const invalid of ["5,,6", "5, 05", "2", "126", "-1", "5; TRUE"]) {
    f.addresses.value = invalid;
    f.addresses.fire("input");
    assert.equal(f.preview.textContent, "—");
    assert.equal(f.insert.disabled, true);
    assert.match(f.status.textContent, /ungültig/);
    assert.equal(f.stationA.children.length, 1);
  }
  f.addresses.value = "  ";
  f.addresses.fire("input");
  assert.match(f.status.textContent, /Keine Stationsadressen/);
});
