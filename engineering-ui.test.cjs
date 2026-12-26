const assert = require("node:assert/strict");
const { Blob } = require("node:buffer");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { test } = require("node:test");
const { runInNewContext } = require("node:vm");

const source = readFileSync(join(__dirname, "web", "app.js"), "utf8");
const flush = () => new Promise(setImmediate);

// Nur die von app.js benutzten DOM-Operationen; Eingaben laufen über echte Events.
class Element extends EventTarget {
  #nodes = [];
  #value;
  dataset = {};
  attributes = new Map();
  disabled = false;

  constructor(tag, document) {
    super();
    this.tag = tag;
    this.document = document;
  }

  get children() { return this.#nodes.filter((node) => typeof node !== "string"); }
  get textContent() {
    return this.#nodes.map((node) => typeof node === "string" ? node : node.textContent).join("");
  }
  set textContent(text) { this.replaceChildren(String(text)); }
  get value() {
    return this.#value ?? (this.tag === "select" ? this.children[0]?.value ?? "" : "");
  }
  set value(value) {
    this.#value = this.tag !== "select" || this.children.some((option) => option.value === value)
      ? value : "";
  }
  append(...nodes) {
    for (const node of nodes) {
      if (typeof node !== "string") {
        node.remove();
        node.parent = this;
      }
      this.#nodes.push(node);
    }
  }
  replaceChildren(...nodes) {
    for (const child of this.children) child.parent = null;
    this.#nodes = [];
    if (this.tag === "select") this.#value = undefined;
    this.append(...nodes);
  }
  remove() {
    if (this.parent) {
      this.parent.#nodes.splice(this.parent.#nodes.indexOf(this), 1);
      this.parent = null;
    }
  }
  querySelector(selector) {
    for (const child of this.children) {
      if (selector === child.tag || selector === `.${child.className}`) return child;
      const found = child.querySelector(selector);
      if (found) return found;
    }
    return null;
  }
  setAttribute(name, value) { this.attributes.set(name, String(value)); }
  getAttribute(name) { return this.attributes.get(name) ?? null; }
  removeAttribute(name) { this.attributes.delete(name); }
  setSelectionRange(start, end, direction) {
    Object.assign(this, { selectionStart: start, selectionEnd: end, selectionDirection: direction });
  }
  focus() { if (!this.disabled) this.document.activeElement = this; }
  click() { if (!this.disabled) this.dispatchEvent(new Event("click")); }
}

const START = { name: "Start", address: 5, port: "I", bit: 0 };
const LAMP = { name: "Lamp", address: 6, port: "Q", bit: 15 };
const BASE = { addresses: [5, 6], program: "S5.Q0 := Start;", symbols: [START] };
const stateOf = (project = BASE, { mode = "STOP", io = {} } = {}) => ({
  mode, cycle_ms: 0.125, program: project.program,
  ...(project.symbols === undefined ? {} : { symbols: project.symbols }),
  stations: project.addresses.map((address) => ({ address, inputs: 0, outputs: 0, ...io[address] })),
});

function deferred() {
  let resolve;
  const promise = new Promise((done) => { resolve = done; });
  return { promise, resolve };
}

async function fixture(state = stateOf()) {
  const nodes = new Map();
  const document = {
    getElementById: (id) => nodes.get(id) ?? null,
    createElement: (tag) => new Element(tag, document),
  };
  for (const [tag, ids] of Object.entries({
    a: "open-live", textarea: "editor", input: "addresses project-file", tbody: "symbol-rows",
    button: "add-symbol validate run stop save discard export import",
    div: "diagnostics draft mode cycle connection feedback station-cards station-links station-summary " +
      "hardware-status hardware-message hardware-timestamp hardware-summary hardware-stations hardware-details",
  })) {
    for (const id of ids.split(" ")) nodes.set(id, document.createElement(tag));
  }
  const $ = document.getElementById;
  const calls = [];
  const locations = [];
  const intervals = [];
  const exports = [];
  const replies = new Map([
    ["GET /api/state", async () => {
      if (state instanceof Error) throw state;
      return { data: await state };
    }],
    ["GET /api/hardware", () => ({ data: { active: false, stations: [], message: "Offline-Fixture", timestamp: null } })],
  ]);
  const window = Object.assign(new EventTarget(), {
    confirm: () => true,
    STEditor: { refresh() {}, locate: (...position) => locations.push(position) },
  });
  runInNewContext(source, {
    document, window, location: { hostname: "sentinel.invalid" },
    setInterval: (callback) => intervals.push(callback),
    setTimeout: (callback) => callback(),
    Blob,
    URL: {
      createObjectURL(blob) { exports.push(blob); return "blob:sentinel.invalid/test"; },
      revokeObjectURL() {},
    },
    AbortSignal: { timeout() {} },
    async fetch(path, { method, body }) {
      const payload = body === undefined ? undefined : JSON.parse(body);
      calls.push({ method, path, payload });
      const reply = replies.get(`${method} ${path}`);
      if (!reply) throw new Error(`Keine Mock-Antwort für ${method} ${path}`);
      const { data, status = 200 } = await reply(payload);
      return { ok: status >= 200 && status < 300, status, json: async () => data };
    },
  }, { filename: "web/app.js" });
  await flush();
  assert.equal($("connection").textContent, "Simulator verbunden");
  return {
    $, document, locations, exports,
    row(index) {
      const [name, address, port, bit, value, remove] = $("symbol-rows").children[index].children
        .map((cell) => cell.children[0]);
      return { name, address, port, bit, value, remove };
    },
    posts: () => calls.filter(({ method }) => method === "POST").map(({ path, payload }) => ({ path, payload })),
    reply: (path, handler, status = 200) => replies.set(`POST /api/${path}`, async (payload) => ({
      data: await handler(payload), status,
    })),
    setState(next) { state = next; },
    async importProject(project) {
      const field = $("project-file");
      field.files = [{ text: async () => JSON.stringify(project) }];
      field.dispatchEvent(new Event("change"));
      await flush();
    },
    async poll(next) {
      state = next;
      for (const callback of intervals) callback();
      await flush();
    },
  };
}

function edit(control, value) {
  assert.equal(control.disabled, false);
  control.value = value;
  assert.equal(control.value, value);
  control.dispatchEvent(new Event(control.tag === "select" ? "change" : "input"));
}

test("Symbol hinzufügen, lokal prüfen, zur fehlenden Station springen und entfernen", async () => {
  const f = await fixture();
  const { $ } = f;
  $("add-symbol").click();
  const row = f.row(1);
  assert.equal(f.document.activeElement, row.name);
  assert.equal(row.name.getAttribute("aria-invalid"), "true");
  assert.deepEqual(row.address.children.map((option) => option.value), ["", "5", "6"]);
  assert.deepEqual([row.address.value, row.port.value, row.bit.value], ["5", "I", "0"]);
  assert.equal($("save").disabled, true);

  edit(row.name, "sTaRt");
  assert.match($("draft").textContent, /Name ist bereits vergeben/);
  edit(row.name, LAMP.name);
  assert.equal(row.bit.getAttribute("aria-invalid"), "true"); // S5.I0 ist bereits belegt.
  edit(row.address, "");
  $("validate").click();
  assert.match($("diagnostics").textContent, /Station aus der Adressliste/);
  $("diagnostics").querySelector("button").click();
  assert.equal(f.document.activeElement, row.address);
  assert.deepEqual(f.posts(), []);

  edit(row.address, "6");
  edit(row.port, "Q");
  edit(row.bit, "15");
  assert.equal($("diagnostics").textContent, "");
  assert.equal($("save").disabled, false);
  assert.equal($("run").disabled, true);
  row.remove.click();
  assert.equal($("symbol-rows").children.length, 1);
  assert.equal($("save").disabled, true);
  assert.equal($("run").disabled, false);
});

test("Validierung ignoriert eine nach Symboländerung veraltete Antwort und springt zum aktuellen ST-Fehler", async () => {
  const f = await fixture();
  const { $ } = f;
  const diagnostics = $("diagnostics");
  const late = deferred();
  f.reply("validate", () => late.promise);
  const program = "(* Kommentar *)\nS5.Q0 := ;";
  edit($("editor"), program);
  $("validate").click();
  assert.equal(diagnostics.getAttribute("aria-busy"), "true");
  assert.deepEqual(f.posts(), [{ path: "/api/validate", payload: { ...BASE, program } }]);

  edit(f.row(0).bit, "1");
  assert.equal(diagnostics.getAttribute("aria-busy"), null);
  late.resolve({ valid: true, diagnostics: [] });
  await flush();
  assert.equal(diagnostics.textContent, "");

  f.reply("validate", () => ({ valid: false, diagnostics: [
    { field: "program", line: 2, column: 10, message: "Boolescher Ausdruck erwartet" },
  ] }));
  $("validate").click();
  await flush();
  assert.equal(f.posts().length, 2);
  assert.deepEqual(f.posts()[1], {
    path: "/api/validate", payload: { ...BASE, program, symbols: [{ ...START, bit: 1 }] },
  });
  assert.equal(diagnostics.getAttribute("aria-busy"), null);
  assert.match(diagnostics.textContent, /Zeile 2, Spalte 10: Boolescher Ausdruck erwartet/);
  diagnostics.querySelector("button").click();
  assert.deepEqual(f.locations, [[2, 10]]);
});

test("STOP speichert den Entwurf mit expected und behält Änderungen während des Requests", async () => {
  const f = await fixture();
  const { $ } = f;
  const pending = deferred();
  f.reply("project", () => pending.promise);
  const program = "(* Kommentar *)\nS5.Q0 := NOT Start;";
  edit($("addresses"), "5 6 7");
  edit($("editor"), program);
  edit(f.row(0).bit, "1");
  const submitted = { addresses: [5, 6, 7], program, symbols: [{ ...START, bit: 1 }] };
  $("save").click();
  await flush();
  assert.deepEqual(f.posts(), [{ path: "/api/project", payload: { ...submitted, expected: BASE } }]);
  assert.equal($("save").disabled, true);

  edit(f.row(0).bit, "2");
  pending.resolve(stateOf(submitted));
  await flush();
  assert.equal(f.row(0).bit.value, "2");
  assert.match($("feedback").textContent, /Neuere Änderungen bleiben/);
  assert.equal($("save").disabled, false);
  assert.equal($("run").disabled, true);

  const latest = { ...submitted, symbols: [{ ...START, bit: 2 }] };
  f.reply("project", () => stateOf(latest));
  $("save").click();
  await flush();
  assert.equal(f.posts().length, 2);
  assert.deepEqual(f.posts()[1], { path: "/api/project", payload: { ...latest, expected: submitted } });
  assert.equal($("save").disabled, true);
  assert.equal($("discard").disabled, true);
  assert.equal($("run").disabled, false);
});

test("RUN sendet auch ohne Symbole das vollständige Projekt; STOP sendet keine Erwartung", async () => {
  const legacy = { addresses: [5], program: "S5.Q0 := S5.I0;" };
  for (const project of [BASE, legacy]) {
    const f = await fixture(stateOf(project));
    f.reply("mode", ({ mode }) => stateOf(project, { mode }));
    f.$("run").click();
    await flush();
    assert.equal(f.$("mode").dataset.mode, "RUN");
    f.$("stop").click();
    await flush();
    assert.equal(f.$("mode").dataset.mode, "STOP");
    assert.deepEqual(f.posts(), [
      { path: "/api/mode", payload: { mode: "RUN", expected: { ...project, symbols: project.symbols ?? [] } } },
      { path: "/api/mode", payload: { mode: "STOP" } },
    ]);
  }
});

test("RUN bricht ab, wenn eine bereits laufende Abfrage einen neueren Projektstand meldet", async () => {
  const f = await fixture();
  const pending = deferred();
  const polling = f.poll(pending.promise);
  f.$("run").click();
  pending.resolve(stateOf({ ...BASE, symbols: [{ ...START, bit: 1 }] }));
  await polling;
  assert.deepEqual(f.posts(), []);
  assert.equal(f.$("mode").dataset.mode, "STOP");
  assert.match(f.$("feedback").textContent, /Start abgebrochen/);
});

test("RUN zeigt einen Serverkonflikt an und lädt den aktuellen STOP-Stand erneut", async () => {
  const f = await fixture();
  f.setState(stateOf({ ...BASE, symbols: [{ ...START, bit: 1 }] }));
  f.reply("mode", () => ({ error: "Projektstand geändert." }), 409);
  f.$("run").click();
  await flush();
  assert.deepEqual(f.posts(), [{ path: "/api/mode", payload: { mode: "RUN", expected: BASE } }]);
  assert.match(f.$("feedback").textContent, /Änderung nicht bestätigt: Projektstand geändert/);
  assert.equal(f.$("mode").dataset.mode, "STOP");
  assert.equal(f.row(0).bit.value, "1");
});

test("RUN zeigt aktuelle E/A-Werte nur für unveränderte gespeicherte Zuordnungen", async () => {
  const project = { ...BASE, symbols: [START, LAMP] };
  const running = (inputs, outputs) => stateOf(project, { mode: "RUN", io: { 5: { inputs }, 6: { outputs } } });
  const f = await fixture(running(1, 0));
  const { $ } = f;
  const start = f.row(0);
  const lamp = f.row(1);
  assert.equal($("mode").dataset.mode, "RUN");
  assert.equal($("addresses").disabled, true);
  assert.equal($("validate").disabled, false);
  assert.deepEqual([start.value.textContent, lamp.value.textContent], ["TRUE", "FALSE"]);

  edit(start.bit, "1");
  assert.equal(start.value.textContent, "—");
  $("save").click();
  await f.poll(running(2, 1 << 15));
  assert.equal(f.row(0).bit.value, "1");
  assert.deepEqual([f.row(0).value.textContent, f.row(1).value.textContent], ["—", "TRUE"]);
  assert.equal($("save").disabled, true);
  assert.match($("draft").textContent, /Ungespeicherte Änderungen/);
  edit(f.row(0).bit, "0");
  assert.equal(f.row(0).value.textContent, "FALSE");
  assert.deepEqual(f.posts(), []);
});

test("BOOL blendet bei Namensmehrdeutigkeit unabhängig von der Schreibweise und offline Werte aus", async () => {
  const live = (inputs) => stateOf({ ...BASE, symbols: [START, LAMP] }, { io: { 5: { inputs } } });
  const f = await fixture(live(1));
  const start = f.row(0);
  const lamp = f.row(1);
  assert.deepEqual([start.value.textContent, lamp.value.textContent], ["TRUE", "FALSE"]);
  edit(lamp.name, "sTaRt");
  assert.deepEqual([start.value.textContent, lamp.value.textContent], ["—", "—"]);
  edit(lamp.name, LAMP.name);
  assert.deepEqual([start.value.textContent, lamp.value.textContent], ["TRUE", "FALSE"]);

  await f.poll(new Error("Offline-Fixture"));
  assert.match(f.$("connection").textContent, /Zustand nicht aktuell/);
  assert.deepEqual([start.value.textContent, lamp.value.textContent], ["—", "—"]);
  await f.poll(live(0));
  assert.deepEqual([start.value.textContent, lamp.value.textContent], ["FALSE", "FALSE"]);
});

test("Import lehnt unbekannte Top-Level-Felder in V1 und V2 ab und erhält den Entwurf", async () => {
  const f = await fixture();
  const program = "S5.Q0 := NOT Start;";
  edit(f.$("editor"), program);
  for (const project of [
    { version: 1, addresses: [7], program: "" },
    { version: 2, addresses: [6], program: "Lamp := TRUE;", symbols: [LAMP] },
  ]) {
    await f.importProject({ ...project, extra: true });
    assert.match(f.$("feedback").textContent, /Import fehlgeschlagen: Unbekannte Felder/);
    assert.equal(f.$("editor").value, program);
    assert.equal(f.$("addresses").value, "5, 6");
    assert.equal(f.row(0).name.value, START.name);
  }
  assert.deepEqual(f.posts(), []);
});

test("V2-Import bleibt Entwurf und der V2-Export enthält Adressen, Programm und alle Symbole", async () => {
  const f = await fixture();
  const project = { version: 2, addresses: [6, 5], program: "Lamp := Start;\r\n", symbols: [LAMP, START] };
  const normalized = { ...project, program: "Lamp := Start;\n" };
  await f.importProject(project);
  assert.match(f.$("feedback").textContent, /Nur als Entwurf importiert/);
  assert.equal(f.$("editor").value, normalized.program);
  assert.equal(f.$("addresses").value, "6, 5");
  assert.equal(f.$("symbol-rows").children.length, 2);
  assert.equal(f.$("save").disabled, false);
  assert.equal(f.$("run").disabled, true);

  f.$("export").click();
  assert.equal(f.exports.length, 1);
  assert.equal(f.exports[0].type, "application/json");
  assert.deepEqual(JSON.parse(await f.exports[0].text()), normalized);
  assert.deepEqual(f.posts(), []);
});

test("Eine reine Serversymboländerung erzeugt einen Konflikt, ohne den Entwurf zu überschreiben", async () => {
  const f = await fixture();
  const { $ } = f;
  edit(f.row(0).bit, "2");
  assert.equal($("save").disabled, false);
  await f.poll(stateOf({ ...BASE, symbols: [{ ...START, bit: 1 }] }));
  assert.match($("draft").textContent, /Serverprojekt geändert/);
  assert.equal(f.row(0).bit.value, "2");
  assert.equal($("save").disabled, true);
  assert.equal($("discard").disabled, false);
  $("save").click();
  assert.deepEqual(f.posts(), []);

  $("discard").click();
  assert.equal(f.row(0).bit.value, "1");
  assert.doesNotMatch($("draft").textContent, /Serverprojekt geändert/);
  assert.equal($("discard").disabled, true);
  assert.equal($("run").disabled, false);
  assert.deepEqual(f.posts(), []);
});
