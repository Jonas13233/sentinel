const assert = require("node:assert/strict");
const { Blob } = require("node:buffer");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { test } = require("node:test");
const { runInNewContext } = require("node:vm");

const source = readFileSync(join(__dirname, "../..", "web", "app.js"), "utf8");
const flush = () => new Promise(setImmediate);

// Nur die von app.js und den Grafikmodulen benutzten DOM-Operationen.
class Element extends EventTarget {
  #nodes = [];
  #value;
  dataset = {};
  attributes = new Map();
  style = { setProperty: (name, value) => { this.style[name] = String(value); } };
  disabled = false;

  constructor(tag, document) {
    super();
    this.tag = tag;
    this.document = document;
  }

  get ownerDocument() { return this.document; }
  classList = {
    add: (name) => { if (!this.classList.contains(name)) this.className = `${this.className ?? ""} ${name}`.trim(); },
    remove: (name) => { this.className = (this.className ?? "").split(/\s+/).filter((part) => part !== name).join(" "); },
    contains: (name) => (this.className ?? "").split(/\s+/).includes(name),
  };
  closest(selector) {
    if (selector === this.tag || (selector.startsWith(".") && this.classList.contains(selector.slice(1)))) return this;
    return this.parent?.closest(selector) ?? null;
  }
  contains(node) { return node === this || this.children.some((child) => child.contains(node)); }
  get children() { return this.#nodes.filter((node) => typeof node !== "string"); }
  get textContent() {
    return this.#nodes.map((node) => typeof node === "string" ? node : node.textContent).join("");
  }
  set textContent(text) { this.replaceChildren(String(text)); }
  get options() {
    return this.children.flatMap((child) => child.tag === "optgroup" ? child.children : child.tag === "option" ? [child] : []);
  }
  get value() {
    return this.#value ?? (this.tag === "select" ? this.options[0]?.value ?? "" : "");
  }
  set value(value) {
    value = String(value);
    this.#value = this.tag !== "select" || this.options.some((option) => option.value === value)
      ? value : "";
  }
  get selectedIndex() { return this.options.findIndex((option) => option.value === this.value); }
  set selectedIndex(index) { this.value = this.options[index]?.value ?? ""; }
  append(...nodes) {
    for (const node of nodes) {
      if (node?.tag === "#fragment") {
        this.append(...node.#nodes.slice());
        node.#nodes = [];
        continue;
      }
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
      if (selector === child.tag || selector === `.${child.className}` || (child.id && selector === `#${child.id}`)) return child;
      const found = child.querySelector(selector);
      if (found) return found;
    }
    return null;
  }
  setAttribute(name, value) { this.attributes.set(name, String(value)); }
  getAttribute(name) { return this.attributes.get(name) ?? null; }
  removeAttribute(name) {
    this.attributes.delete(name);
    if (name === "data-drop") delete this.dataset.drop;
  }
  getBoundingClientRect() { return { left: 0, top: 0 }; }
  setSelectionRange(start, end, direction) {
    Object.assign(this, { selectionStart: start, selectionEnd: end, selectionDirection: direction });
  }
  focus() { if (!this.disabled) this.document.activeElement = this; }
  click() { if (!this.disabled) this.dispatchEvent(new Event("click")); }
}

const RUN_EPOCH = "0123456789ab4def8123456789abcdef";
const NEXT_RUN_EPOCH = "fedcba98765443218876543210fedcba";
const THIRD_RUN_EPOCH = "0123456789ab4def8123456789abcdee";
const WALL_START = 1704067200123;
const NO_SNAPSHOT_OBSERVATION = { stations: null, mode: null, readId: null, receivedAt: null, runEpoch: null, recipeToken: null };
const runPost = (expected, runEpoch) => ({
  path: "/api/mode",
  payload: { mode: "RUN", expected, ...(runEpoch === undefined ? {} : { run_epoch: runEpoch }) },
});
const stopPost = { path: "/api/mode", payload: { mode: "STOP" } };
const START = { name: "Start", address: 5, port: "I", bit: 0 };
const LAMP = { name: "Lamp", address: 6, port: "Q", bit: 15 };
const BASE = { addresses: [5, 6], program: "S5.Q0 := Start;", symbols: [START] };
const LOCAL_PROJECT = { ...BASE, program: `VAR
  M : BOOL;
  DB1 : STRUCT Lampe : BOOL; END_STRUCT;
  T1 : TON;
  C1 : CTU;
END_VAR
M := Start;
T1(IN := M, PT := T#100ms);
C1(CU := M, R := FALSE, PV := 3);
DB1.Lampe := T1.Q;
S5.Q0 := DB1.Lampe;` };
const SCALE_PROJECT = { ...BASE, addresses: [5, 6, 9], program: `VAR
    Messung : STD.SCALE_U16;
END_VAR
Messung(IN := S5.IW, RAW_MIN := 1000, RAW_MAX := 5000, OUT_MIN := 0, OUT_MAX := 10000);
S6.QW := Messung.VALUE;
S9.Q0 := Messung.VALID;
` };
const scaleLocals = (raw = 0, value = 0, valid = false) => ({
  "MESSUNG.RAW": raw, "MESSUNG.VALUE": value, "MESSUNG.VALID": valid,
});
const PID_PROJECT = { ...BASE, addresses: [5, 6, 9], program: `VAR
    Messung : STD.SCALE_U16;
    Regler : STD.PID_U16;
END_VAR
Messung(IN := S5.IW, RAW_MIN := 0, RAW_MAX := 10000, OUT_MIN := 0, OUT_MAX := 10000);
Regler(EN := S9.I0, PV := Messung.VALUE, SP := 5000, KP := 1000, KI := 500, KD := 10, TS := T#100ms, MAX := 10000);
S6.QW := Regler.OUT;
S9.Q0 := Regler.VALID;
S9.Q1 := Regler.LIMIT;
S9.Q2 := Regler.FAULT;
` };
const pidLocals = (out = 0, error = 0, integral = 0, { armed = false, fault = false, limit = false, valid = false } = {}) => ({
  "REGLER.ARMED": armed, "REGLER.ERROR": error, "REGLER.FAULT": fault, "REGLER.INTEGRAL": integral,
  "REGLER.LIMIT": limit, "REGLER.OUT": out, "REGLER.VALID": valid,
});
const resetPIDRows = [
  ["REGLER.ARMED", "FALSE"], ["REGLER.ERROR", "0 · Simulator-Regelfehler"], ["REGLER.FAULT", "FALSE"],
  ["REGLER.INTEGRAL", "0,000000 · Simulator-I-Anteil"], ["REGLER.LIMIT", "FALSE"],
  ["REGLER.OUT", "0 · Simulator-Stellwort"], ["REGLER.VALID", "FALSE"],
];
const stateOf = (project = BASE, { mode = "STOP", io = {}, scanError, locals, runEpoch } = {}) => ({
  mode, cycle_ms: 0.125, program: project.program,
  ...(runEpoch === undefined ? {} : { run_epoch: runEpoch }),
  ...(scanError === undefined ? {} : { scan_error: scanError }),
  ...(locals === undefined ? {} : { locals }),
  ...(project.symbols === undefined ? {} : { symbols: project.symbols }),
  stations: project.addresses.map((address) => ({ address, inputs: 0, outputs: 0, ...io[address] })),
});

function deferred() {
  let resolve, reject;
  const promise = new Promise((done, fail) => { resolve = done; reject = fail; });
  return { promise, resolve, reject };
}

function tracePanel(document, nodes) {
  function add(tag, name, parent, props = {}) {
    const node = Object.assign(document.createElement(tag), { id: `trace-${name}`, ...props });
    nodes.set(node.id, node);
    parent?.append(node);
    return node;
  }
  const root = add("section", "panel");
  add("select", "address", root, { disabled: true });
  add("button", "fetch", root, { disabled: true });
  add("summary", "channel-summary", root);
  add("p", "channel-status", root);
  add("div", "channels", root);
  add("p", "status", root);
  const result = add("div", "result", root, { hidden: true });
  add("p", "info", result);
  const view = add("div", "view", result, { hidden: true });
  const zoom = add("select", "zoom", view);
  for (const value of ["0", "128", "32", "1"]) zoom.append(Object.assign(document.createElement("option"), { value }));
  add("select", "tick", view);
  add("p", "axis", view);
  add("div", "chart", view, { scrollLeft: 0, clientWidth: 300 });
  add("p", "legend", view);
  add("p", "tick-info", view);
  add("dl", "bits", view);
}

function eventsPanel(document, nodes) {
  const root = Object.assign(document.createElement("section"), { id: "events-panel" });
  nodes.set(root.id, root);
  for (const [tag, name, props] of [
    ["button", "fetch", { disabled: true }], ["p", "status", {}], ["ol", "list", { hidden: true }],
  ]) {
    const node = Object.assign(document.createElement(tag), { id: `events-${name}`, ...props });
    nodes.set(node.id, node);
    root.append(node);
  }
}

async function fixture(state = stateOf(), {
  kop = false, fup = false, sfc = false, trace = false, events = false, stateHeaders,
} = {}) {
  const nodes = new Map();
  const downloads = [];
  const document = Object.assign(new EventTarget(), {
    hidden: false,
    getElementById: (id) => nodes.get(id) ?? null,
    createElement(tag) {
      const node = new Element(tag, document);
      if (tag === "a") node.addEventListener("click", () => downloads.push({ href: node.href, filename: node.download }));
      return node;
    },
    createElementNS(_namespace, tag) { return this.createElement(tag); },
    createDocumentFragment() { return this.createElement("#fragment"); },
  });
  for (const [tag, ids] of Object.entries({
    a: "open-live", textarea: "editor", input: "addresses project-file bench-confirm library-file",
    tbody: "symbol-rows local-rows bench-truth", section: "local-observation bench-result library library-result kop-panel io-map",
    details: "bench-transfer", ul: "bench-channels library-exports library-diagnostics", pre: "bench-program library-source",
    p: "bench-status bench-warning library-filename library-status library-identity station-observation-status local-status",
    button: "add-symbol validate run stop save discard export import bench-inspect bench-preview bench-download " +
      "library-choose library-check library-insert kop-new kop-st",
    div: "diagnostics draft mode cycle connection feedback scan-error station-cards station-links station-summary " +
      "hardware-status hardware-message hardware-timestamp hardware-summary hardware-stations hardware-details bench-mapping " +
      "hardware-timing hardware-count hardware-intervals hardware-min hardware-mean hardware-max hardware-long " +
      "kop-editor logic-builder",
  })) {
    for (const id of ids.split(" ")) nodes.set(id, document.createElement(tag));
  }
  if (trace) tracePanel(document, nodes);
  if (events) eventsPanel(document, nodes);
  const $ = document.getElementById;
  for (const prefix of [...(fup ? ["fup"] : []), ...(sfc ? ["sfc"] : [])]) {
    for (const [suffix, tag] of [["new", "button"], ["panel", "section"], ["editor", "div"]]) {
      nodes.set(`${prefix}-${suffix}`, document.createElement(tag));
    }
    $(`${prefix}-panel`).append($(`${prefix}-editor`));
  }
  if (fup || sfc) {
    for (const [id, wrapped] of [["st-editor", "editor"], ["builder-panel", "logic-builder"]]) {
      const wrapper = document.createElement("div");
      wrapper.hidden = false;
      wrapper.append($(wrapped));
      nodes.set(id, wrapper);
    }
    for (const id of ["st-editor", "builder-panel", "bench-transfer", "library", "io-map"]) $(id).classList.add("st-only");
    document.querySelectorAll = (selector) => [...nodes.values()]
      .filter((node) => selector === ".st-only" && node.classList.contains("st-only"));
  }
  for (const id of ["local-observation", "bench-mapping", "bench-result", "bench-warning", "library-result", "library-diagnostics"]) {
    $(id).hidden = true;
  }
  $("bench-confirm").checked = false;
  const calls = [];
  const traceSyncs = [];
  const locations = [];
  const intervals = [];
  const timers = new Map();
  let now = 0;
  let wallTime = WALL_START;
  let nextTimer = 0;
  const exports = [];
  const replies = new Map([
    ["GET /api/state", async () => {
      if (state instanceof Error) throw state;
      const headers = stateHeaders;
      return { data: await state, headers };
    }],
    ["GET /api/hardware", () => ({ data: { active: false, stations: [], message: "Offline-Fixture", timestamp: null } })],
  ]);
  const window = Object.assign(new EventTarget(), {
    confirm: () => true,
    navigator: { onLine: true },
    STEditor: { refresh() {}, locate: (...position) => locations.push(position) },
  });
  const context = {
    document, window, navigator: window.navigator, location: { hostname: "sentinel.invalid" },
    performance: { now: () => now },
    Date: class extends Date { static now() { return wallTime; } },
    setInterval: (callback) => intervals.push(callback),
    setTimeout(callback, delay) {
      const id = ++nextTimer;
      timers.set(id, { callback, at: now + delay });
      return id;
    },
    clearTimeout: (id) => timers.delete(id),
    Blob, TextDecoder,
    URL: {
      createObjectURL(blob) { exports.push(blob); return "blob:sentinel.invalid/test"; },
      revokeObjectURL() {},
    },
    AbortSignal: { timeout() { window.prepareFetch?.(); } },
    async fetch(path, { method, body, mode, redirect, cache, signal }) {
      const payload = body === undefined ? undefined : JSON.parse(body);
      const request = { method, path, payload, mode, redirect };
      if (path.startsWith("/api/trace") || path.startsWith("/api/events")) Object.assign(request, { cache, signal });
      calls.push(request);
      const reply = replies.get(`${method} ${path}`);
      if (!reply) throw new Error(`Keine Mock-Antwort für ${method} ${path}`);
      const { data, status = 200, json = async () => data, headers } = await reply(payload);
      return { ok: status >= 200 && status < 300, status, json,
        ...(headers === undefined ? {} : { headers: new Headers(headers) }) };
    },
  };
  if (trace || events) {
    document.defaultView = window;
    const { fetch, setTimeout, clearTimeout } = context;
    Object.assign(window, { fetch, setTimeout, clearTimeout, AbortController });
  }
  for (const [name, enabled] of [["kop", kop], ["fup", fup], ["sfc", sfc], ["trace", trace], ["events", events]]) {
    if (enabled) runInNewContext(readFileSync(join(__dirname, "../..", "web", `${name}.js`), "utf8"), context, { filename: `web/${name}.js` });
  }
  if (trace) {
    const { mount, parse } = window.SentinelTrace;
    window.SentinelTrace = {
      parse,
      mount(root) {
        const panel = mount(root);
        return {
          sync(options) {
            traceSyncs.push({ ...options });
            panel.sync(options);
          },
        };
      },
    };
  }
  runInNewContext(source, context, { filename: "web/app.js" });
  await flush();
  assert.equal($("connection").textContent, "Simulator verbunden");
  return {
    $, document, window, locations, exports, downloads, calls, traceSyncs,
    snapshot: window.SentinelSimulatorSnapshot,
    advance(ms, runTimers = true) {
      now += ms;
      wallTime += ms;
      if (runTimers) {
        for (const [id, { callback, at }] of timers) {
          if (at > now) continue;
          timers.delete(id);
          callback();
        }
      }
    },
    setClock(ms) { now = ms; },
    setWallClock(ms) { wallTime = ms; },
    startStatePoll(next) {
      state = next;
      intervals[0]();
    },
    hardware(next) {
      replies.set("GET /api/hardware", async () => ({ data: await next }));
      intervals[1]();
      return flush();
    },
    localRows: () => $("local-rows").children.map(({ children }) => [children[0].textContent, children[2].textContent]),
    localTypes: () => $("local-rows").children.map(({ children }) => children[1].textContent),
    row(index) {
      const [name, address, port, bit, value, remove] = $("symbol-rows").children[index].children
        .map((cell) => cell.children[0]);
      return { name, address, port, bit, value, remove };
    },
    posts: () => calls.filter(({ method }) => method === "POST").map(({ path, payload }) => ({ path, payload })),
    replyTrace: (address, handler) => replies.set(`GET /api/trace?address=${address}`, handler),
    replyEvents: (handler) => replies.set("GET /api/events", handler),
    reply: (path, handler, status = 200, headers) => replies.set(`POST /api/${path}`, async (payload) => ({
      data: await handler(payload), status, headers,
    })),
    setState(next) { state = next; },
    async importProject(project) {
      const field = $("project-file");
      field.files = [project instanceof Blob ? project : { text: async () => JSON.stringify(project) }];
      field.dispatchEvent(new Event("change"));
      await flush();
    },
    async poll(next, headers) {
      state = next;
      stateHeaders = headers;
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

const EVENTS_PROJECT_A = "1".repeat(31) + "a";
const EVENTS_PROJECT_B = "2".repeat(31) + "b";
const EVENTS_UTC = 1704067200123;
const changeEvent = (seq, kind = "RUN", utc_ms = EVENTS_UTC) => ({
  seq, utc_ms, kind, mode: kind === "RUN" || kind === "RECOVERED" ? "RUN" : "STOP",
  message: { RUN: "Simulator in RUN.", STOP: "Simulator in STOP.", SCAN_ERROR: "Scanfehler im Simulator.",
    RECOVERED: "Erster erfolgreicher RUN-Zyklus nach dem Scanfehler." }[kind],
});
const eventData = (events = [changeEvent(1)], project_id = EVENTS_PROJECT_A, discarded = 0) =>
  ({ version: 1, project_id, capacity: 128, discarded, events });
const eventCalls = (f) => f.calls.filter(({ path }) => path.startsWith("/api/events"));
const eventRows = ({ $ }) => $("events-list").children.map(({ textContent }) => textContent);
const eventSequences = ({ $ }) => $("events-list").children.map((row) => row.querySelector(".events-sequence").textContent);
const eventProjectHeaders = (id) => ({ "X-Sentinel-Event-Project": id });

async function getEvents(f, data) {
  f.replyEvents(() => ({ data }));
  f.$("events-fetch").click();
  await flush();
}

async function beginEventsJSON(f) {
  const body = deferred(); // Simuliert JSON-Lesen, das auch nach Abort noch fertig wird.
  let reading = false;
  f.replyEvents(() => ({ json() { reading = true; return body.promise; } }));
  f.$("events-fetch").click();
  await flush();
  assert.ok(reading, "Der Abruf hat mit dem JSON-Lesen begonnen");
  return { body, request: eventCalls(f).at(-1) };
}

test("Fehlerhistorie: Simulator-HTML bindet eigenen Abschnitt, Navigation und Modul vor dem Host ein", () => {
  const html = readFileSync(join(__dirname, "../..", "web", "index.html"), "utf8");
  const scripts = [...html.matchAll(/<script\b[^>]*\bsrc="\/?([^"]+)"[^>]*\bdefer\b[^>]*>/g)].map(([, src]) => src);
  assert.ok(scripts.includes("events.js") && scripts.includes("app.js") && scripts.indexOf("events.js") < scripts.indexOf("app.js"));
  assert.match(html, /<link\b[^>]*rel="stylesheet"[^>]*href="\/?events\.css"/);
  assert.match(html, /<a\b[^>]*href="#events-panel"[^>]*>Fehlerhistorie<\/a>/);
  const panel = html.match(/<section\b[^>]*id="events-panel"[^>]*>[\s\S]*?<\/section>/)?.[0];
  assert.ok(panel);
  assert.match(panel, /Historische Momentaufnahme, keine aktuelle Diagnose/);
  assert.match(panel, /<button\b[^>]*id="events-fetch"[^>]*>Historie abrufen<\/button>/);
  assert.match(panel, /<p\b[^>]*id="events-status"[^>]*role="status"/);
  assert.match(panel, /<ol\b[^>]*id="events-list"[^>]*\bhidden\b/);
  assert.equal((panel.match(/<button\b/g) ?? []).length, 1, "Kein Löschen oder Schalten in der Historie");
});

test("Fehlerhistorie: echter Host ohne Trace, nur manueller GET und keine aus Status oder Entwurf gebildeten Zeilen", async () => {
  const running = stateOf(BASE, { mode: "RUN", runEpoch: RUN_EPOCH });
  const failed = stateOf(BASE, { scanError: "Nur aktuelle Diagnose", runEpoch: NEXT_RUN_EPOCH });
  const f = await fixture(running, { events: true });
  const { $ } = f;
  assert.equal(f.window.SentinelTrace, undefined);
  assert.equal($("events-fetch").disabled, false);
  await f.poll(failed);
  assert.match($("scan-error").textContent, /Nur aktuelle Diagnose/);
  assert.equal($("events-list").hidden, true);
  assert.deepEqual(eventRows(f), []);
  assert.deepEqual(eventCalls(f), []);

  await getEvents(f, eventData([]));
  assert.match($("events-status").textContent, /Historische Momentaufnahme.*keine Ereignisse.*verworfen: 0/i);
  assert.equal($("events-list").hidden, true);
  const message = '<img src=x alt="Nur Text"> & '.padEnd(240, "ä");
  await getEvents(f, eventData([
    changeEvent(1), { ...changeEvent(2, "SCAN_ERROR", EVENTS_UTC - 123), message },
    changeEvent(3, "STOP", EVENTS_UTC - 123), changeEvent(4, "RUN", null),
    changeEvent(5, "RECOVERED", EVENTS_UTC - 123),
  ]));
  for (const { method, path, payload, cache, redirect, signal } of eventCalls(f)) {
    assert.deepEqual({ method, path, payload, cache, redirect },
      { method: "GET", path: "/api/events", payload: undefined, cache: "no-store", redirect: "error" });
    assert.ok(signal instanceof AbortSignal && !signal.aborted);
  }
  assert.equal($("events-list").hidden, false);
  const rows = eventRows(f);
  assert.deepEqual(eventSequences(f), ["#5", "#4", "#3", "#2", "#1"]);
  assert.match(rows[0], /01\.01\.2024 00:00:00\.000 UTC.*Wiederkehr.*Modus: RUN/);
  assert.match(rows[1], /Zeit unbekannt.*Moduswechsel.*Modus: RUN/);
  assert.match(rows[2], /Moduswechsel.*Modus: STOP/);
  assert.match(rows[3], /Scanfehler.*Modus: STOP/);
  assert.ok(rows[3].endsWith(message), "Auch die vollständige Meldung mit Markup bleibt Text");
  assert.equal($("events-list").querySelector("img"), null);
  assert.match(rows[4], /01\.01\.2024 00:00:00\.123 UTC/);
  assert.doesNotMatch($("events-list").textContent, /Nur aktuelle Diagnose|Offline-Fixture/);
  assert.match($("scan-error").textContent, /Nur aktuelle Diagnose/);

  edit($("editor"), "S5.Q0 := FALSE;");
  await f.importProject({ version: 2, ...BASE, addresses: [5, 9], program: "S5.Q0 := TRUE;" });
  assert.match($("feedback").textContent, /Nur als Entwurf importiert/);
  await f.poll(stateOf(BASE, { runEpoch: NEXT_RUN_EPOCH }));
  assert.equal($("addresses").value, "5, 9");
  assert.equal($("scan-error").textContent, "");
  assert.deepEqual(eventRows(f), rows);
  assert.equal(eventCalls(f).length, 2);
  assert.deepEqual(f.posts(), []);
});

test("Fehlerhistorie: erst bestätigtes Speichern entfernt die alte Aufnahme, auch bei verspätetem JSON", async () => {
  const initial = stateOf(BASE, { runEpoch: RUN_EPOCH });
  const f = await fixture(initial, { events: true });
  const { $ } = f;
  const next = { ...BASE, program: "S5.Q0 := FALSE;" };
  await getEvents(f, eventData());
  const historical = eventRows(f);
  edit($("editor"), next.program);
  f.reply("project", () => ({ error: "Übernahme abgelehnt" }), 409);
  $("save").click();
  await flush();
  assert.match($("feedback").textContent, /Übernahme abgelehnt/);
  assert.deepEqual(eventRows(f), historical);
  assert.equal($("events-list").hidden, false);
  assert.equal(eventCalls(f).length, 1);

  const old = await beginEventsJSON(f);
  const saved = deferred();
  f.reply("project", () => saved.promise);
  $("save").click();
  await flush();
  const post = { path: "/api/project", payload: { ...next, expected: BASE } };
  assert.deepEqual(f.posts(), [post, post]);
  assert.equal(old.request.signal.aborted, false, "Ein offener POST ist noch kein Projektwechsel");
  assert.deepEqual(eventRows(f), historical);

  saved.resolve(stateOf(next, { runEpoch: NEXT_RUN_EPOCH }));
  await flush();
  assert.match($("feedback").textContent, /Projekt gespeichert/);
  assert.equal(old.request.signal.aborted, true);
  assert.equal($("events-list").hidden, true);
  assert.deepEqual(eventRows(f), []);
  assert.equal(eventCalls(f).length, 2);
  await getEvents(f, eventData([changeEvent(1, "SCAN_ERROR", null)], EVENTS_PROJECT_B));
  const fresh = eventRows(f);
  assert.equal(fresh.length, 1);
  assert.deepEqual(eventSequences(f), ["#1"]);
  assert.match(fresh[0], /Zeit unbekannt.*Scanfehler/);
  const status = $("events-status").textContent;
  old.body.resolve(eventData([changeEvent(1), changeEvent(2, "STOP")]));
  await flush();
  assert.deepEqual(eventRows(f), fresh);
  assert.equal($("events-status").textContent, status);
  assert.equal(eventCalls(f).length, 3);
});

test("Fehlerhistorie: neue Laufepoche entwertet den Abruf, extern bestätigter Inhalt trennt die Projekte", async () => {
  const initial = stateOf(BASE, { runEpoch: RUN_EPOCH });
  const f = await fixture(initial, { events: true });
  const { $ } = f;
  const oldData = eventData([changeEvent(1), changeEvent(2, "STOP")]);
  await getEvents(f, oldData);
  const historical = eventRows(f);
  const old = await beginEventsJSON(f);
  await f.poll(initial);
  assert.equal(old.request.signal.aborted, false);
  await f.poll(stateOf(BASE, { runEpoch: NEXT_RUN_EPOCH }));
  assert.equal(old.request.signal.aborted, true);
  assert.match($("events-status").textContent, /abgebrochen.*historische Momentaufnahme/i);
  assert.deepEqual(eventRows(f), historical, "Eine Laufepoche allein kann auch nur STOP bedeuten");
  old.body.resolve(eventData([], EVENTS_PROJECT_B));
  await flush();
  assert.deepEqual(eventRows(f), historical);
  assert.equal(eventCalls(f).length, 2);

  await getEvents(f, eventData([changeEvent(1, "SCAN_ERROR")], EVENTS_PROJECT_B));
  assert.equal(eventRows(f).length, 1, "Neue Server-ID ersetzt die Historie auch bei gleichem Inhalt");
  assert.match(eventRows(f)[0], /Scanfehler/);
  const external = { ...BASE, program: "S5.Q0 := TRUE;" };
  edit($("editor"), "S5.Q0 := FALSE;");
  const pending = await beginEventsJSON(f);
  await f.poll(stateOf(external, { runEpoch: NEXT_RUN_EPOCH })); // Nur der bestätigte Inhalt wechselt.
  assert.equal(pending.request.signal.aborted, true);
  assert.equal($("events-list").hidden, true);
  assert.equal($("editor").value, "S5.Q0 := FALSE;");
  pending.body.resolve(eventData([changeEvent(1, "SCAN_ERROR")], EVENTS_PROJECT_B));
  await flush();
  assert.deepEqual(eventRows(f), []);
  assert.equal(eventCalls(f).length, 4);
});

test("Fehlerhistorie: Zustandsheader trennt selbst inhaltsgleiche Projekte und sperrt abweichende Abrufe", async () => {
  const stopped = () => stateOf(BASE, { runEpoch: RUN_EPOCH });
  const f = await fixture(stopped(), { events: true, stateHeaders: eventProjectHeaders(EVENTS_PROJECT_A) });
  const { $ } = f;
  const fromA = eventData([changeEvent(1), changeEvent(2, "STOP")]);
  await getEvents(f, fromA);
  assert.deepEqual(eventSequences(f), ["#2", "#1"]);
  const old = await beginEventsJSON(f);

  await f.poll(stopped(), eventProjectHeaders(EVENTS_PROJECT_B)); // Weder Inhalt noch Laufepoche ändern sich.
  assert.equal(old.request.signal.aborted, true);
  assert.equal($("events-list").hidden, true);
  assert.deepEqual(eventRows(f), []);
  assert.equal(eventCalls(f).length, 2, "Der Zustandswechsel löst keinen Historienabruf aus");
  const status = $("events-status").textContent;
  old.body.resolve(fromA);
  await flush();
  assert.deepEqual(eventRows(f), []);
  assert.equal($("events-status").textContent, status);

  await getEvents(f, eventData([changeEvent(1, "STOP")], "c".repeat(32))); // Gültige, aber nie bestätigte ID.
  assert.equal($("events-list").hidden, true);
  assert.deepEqual(eventRows(f), []);
  assert.match($("events-status").textContent, /unbestätigt|nicht bestätigt/i);
  assert.equal($("events-status").dataset.error, "true");
  await getEvents(f, eventData([changeEvent(1, "SCAN_ERROR")], EVENTS_PROJECT_B));
  assert.deepEqual(eventSequences(f), ["#1"]);
  assert.match(eventRows(f)[0], /Scanfehler im Simulator\./);
  assert.equal(eventCalls(f).length, 4);
});

test("Fehlerhistorie: bestätigtes STOP mit gleicher Projekt-ID behält Zeilen, nicht den ausstehenden Abruf", async () => {
  const headers = eventProjectHeaders(EVENTS_PROJECT_A);
  const f = await fixture(stateOf(BASE, { mode: "RUN", runEpoch: RUN_EPOCH }), { events: true, stateHeaders: headers });
  const { $ } = f;
  await getEvents(f, eventData());
  const historical = eventRows(f);
  assert.deepEqual(eventSequences(f), ["#1"]);
  const old = await beginEventsJSON(f);
  f.reply("mode", () => stateOf(BASE, { runEpoch: NEXT_RUN_EPOCH }), 200, headers);
  $("stop").click();
  await flush();
  assert.match($("feedback").textContent, /STOP bestätigt/);
  assert.equal($("mode").textContent, "Modus: STOP");
  assert.deepEqual(f.posts(), [stopPost]);
  assert.equal(old.request.signal.aborted, true);
  assert.equal($("events-list").hidden, false);
  assert.deepEqual(eventRows(f), historical);
  assert.match($("events-status").textContent, /abgebrochen.*historische Momentaufnahme/i);

  const latest = eventData([changeEvent(1), changeEvent(2, "STOP")]);
  old.body.resolve(latest);
  await flush();
  assert.deepEqual(eventRows(f), historical);
  assert.equal(eventCalls(f).length, 2);
  await getEvents(f, latest);
  assert.deepEqual(eventSequences(f), ["#2", "#1"]);
});

test("Fehlerhistorie: erfolgreiche Projekt-POST-Antwort bindet den Abruf vor dem nächsten Zustandspoll", async () => {
  const f = await fixture(stateOf(BASE, { runEpoch: RUN_EPOCH }), {
    events: true, stateHeaders: eventProjectHeaders(EVENTS_PROJECT_A),
  });
  const { $ } = f;
  await getEvents(f, eventData());
  const next = { ...BASE, program: "S5.Q0 := FALSE;" };
  edit($("editor"), next.program);
  f.reply("project", () => stateOf(next, { runEpoch: NEXT_RUN_EPOCH }), 200, eventProjectHeaders(EVENTS_PROJECT_B));
  $("save").click();
  await flush();
  assert.match($("feedback").textContent, /Projekt gespeichert/);
  assert.deepEqual(f.posts(), [{ path: "/api/project", payload: { ...next, expected: BASE } }]);
  assert.deepEqual(structuredClone(f.snapshot.get().project), next);
  assert.deepEqual(eventRows(f), []);
  await getEvents(f, eventData([changeEvent(1, "SCAN_ERROR")], EVENTS_PROJECT_B));
  assert.deepEqual(eventSequences(f), ["#1"]);
  assert.match(eventRows(f)[0], /Scanfehler im Simulator\./);
  assert.equal(f.calls.filter(({ path }) => path === "/api/state").length, 1);
});

test("Fehlerhistorie: fehlende oder ungültige Projektbindung kann nach bekanntem Header keinen Abruf bestätigen", async () => {
  for (const [failure, headers] of [
    ["fehlender Header", {}],
    ["Großbuchstaben", eventProjectHeaders(EVENTS_PROJECT_A.toUpperCase())],
    ["zu kurze Kennung", eventProjectHeaders(EVENTS_PROJECT_A.slice(1))],
    ["mehrdeutiger Header", eventProjectHeaders(`${EVENTS_PROJECT_A}, ${EVENTS_PROJECT_B}`)],
  ]) {
    const stopped = () => stateOf(BASE, { runEpoch: RUN_EPOCH });
    const confirmed = eventProjectHeaders(EVENTS_PROJECT_A);
    const f = await fixture(stopped(), { events: true, stateHeaders: confirmed });
    const { $ } = f;
    const old = await beginEventsJSON(f);
    await f.poll(stopped(), headers);
    assert.equal($("connection").textContent, "Simulator verbunden", failure);
    old.body.resolve(eventData());
    await flush();
    assert.deepEqual(eventRows(f), [], failure);
    await getEvents(f, eventData());
    assert.deepEqual(eventRows(f), [], failure);
    assert.match($("events-status").textContent, /unbestätigt|nicht bestätigt/i, failure);

    await f.poll(stopped(), confirmed);
    await getEvents(f, eventData());
    assert.deepEqual(eventSequences(f), ["#1"], failure);
  }
});

test("Fehlerhistorie: eine abgelöste Kennung bleibt bei A → B → A gesperrt", async () => {
  const stopped = () => stateOf(BASE, { runEpoch: RUN_EPOCH });
  const projectA = eventProjectHeaders(EVENTS_PROJECT_A);
  const f = await fixture(stopped(), { events: true, stateHeaders: projectA });
  const fromA = eventData([changeEvent(1), changeEvent(2, "STOP")]);
  await getEvents(f, fromA);
  assert.deepEqual(eventSequences(f), ["#2", "#1"]);
  await f.poll(stopped(), eventProjectHeaders(EVENTS_PROJECT_B));
  await getEvents(f, eventData([changeEvent(1, "SCAN_ERROR")], EVENTS_PROJECT_B));
  assert.deepEqual(eventSequences(f), ["#1"]);

  await f.poll(stopped(), projectA);
  assert.equal(f.$("events-list").hidden, true);
  assert.deepEqual(eventRows(f), []);
  await getEvents(f, fromA);
  assert.equal(f.$("events-list").hidden, true);
  assert.deepEqual(eventRows(f), []);
});

test("Fehlerhistorie: Offline entwertet offene Antworten und ein alter Zustandspoll verbindet nicht neu", async () => {
  for (const failure of ["browser", "state"]) {
    const initial = stateOf(BASE, { runEpoch: RUN_EPOCH });
    const f = await fixture(initial, { events: true });
    const { $, window } = f;
    await getEvents(f, eventData());
    const historical = eventRows(f);
    const old = await beginEventsJSON(f);
    if (failure === "browser") {
      const stale = deferred();
      f.startStatePoll(stale.promise);
      window.navigator.onLine = false;
      window.dispatchEvent(new Event("offline"));
      stale.resolve(initial);
      await flush();
      assert.equal($("events-fetch").disabled, true, "Ein vor Offline begonnener Poll darf nicht reaktivieren");
    } else await f.poll(new Error("Offline-Fixture"));
    assert.equal(old.request.signal.aborted, true, failure);
    assert.equal($("events-fetch").disabled, true, failure);
    assert.match($("events-status").textContent, /nicht verbunden.*historische Momentaufnahme/i, failure);
    assert.deepEqual(eventRows(f), historical, failure);
    $("events-fetch").click();
    window.navigator.onLine = true;
    window.dispatchEvent(new Event("online"));
    assert.equal($("events-fetch").disabled, true, failure);
    await f.poll(initial);
    assert.equal($("events-fetch").disabled, false, failure);
    assert.equal(eventCalls(f).length, 2, failure);
    await getEvents(f, eventData([changeEvent(1), changeEvent(2, "STOP")]));
    const fresh = eventRows(f);
    assert.equal(fresh.length, 2, failure);
    old.body.resolve(eventData([changeEvent(1), changeEvent(2, "STOP"), changeEvent(3)]));
    await flush();
    assert.deepEqual(eventRows(f), fresh, failure);
    assert.equal(eventCalls(f).length, 3, failure);
  }
});

test("Fehlerhistorie: verspäteter Zustands-GET blendet nach Offline oder pagehide das abgelöste Projekt aus", async () => {
  for (const disconnect of ["offline", "pagehide"]) {
    const stopped = () => stateOf(BASE, { runEpoch: RUN_EPOCH });
    const projectA = eventProjectHeaders(EVENTS_PROJECT_A);
    const projectB = eventProjectHeaders(EVENTS_PROJECT_B);
    const f = await fixture(stopped(), { events: true, stateHeaders: projectA });
    const { $, window } = f;
    const fromA = eventData([changeEvent(1), changeEvent(2, "STOP")]);
    await getEvents(f, fromA);
    assert.deepEqual(eventSequences(f), ["#2", "#1"], disconnect);
    const historical = eventRows(f);
    const old = await beginEventsJSON(f);

    const late = deferred();
    await f.poll(late.promise, projectB);
    if (disconnect === "offline") window.navigator.onLine = false;
    window.dispatchEvent(new Event(disconnect));
    assert.equal(old.request.signal.aborted, true, disconnect);
    assert.equal($("events-fetch").disabled, true, disconnect);
    assert.equal($("events-list").hidden, false, disconnect);
    assert.match($("events-status").textContent, /nicht verbunden.*historische Momentaufnahme/i, disconnect);
    assert.deepEqual(eventRows(f), historical, disconnect);

    late.resolve(stopped()); // Bestätigtes B bei unverändertem Inhalt und unveränderter Laufepoche.
    await flush();
    assert.equal($("events-fetch").disabled, true, disconnect);
    assert.equal($("events-list").hidden, true, disconnect);
    assert.deepEqual(eventRows(f), [], disconnect);
    $("events-fetch").click();
    assert.equal(eventCalls(f).length, 2, disconnect);
    old.body.resolve(fromA);
    await flush();
    assert.deepEqual(eventRows(f), [], disconnect);

    window.navigator.onLine = true;
    window.dispatchEvent(new Event(disconnect === "offline" ? "online" : "pageshow"));
    assert.equal($("events-fetch").disabled, true, disconnect);
    await f.poll(stopped(), projectA);
    assert.equal($("connection").textContent, "Simulator verbunden", disconnect);
    assert.equal($("events-fetch").disabled, true, disconnect);
    await getEvents(f, fromA);
    assert.deepEqual(eventRows(f), [], disconnect);
    assert.equal(eventCalls(f).length, 2, disconnect);

    await f.poll(stopped(), projectB);
    assert.equal($("events-fetch").disabled, false, disconnect);
    await getEvents(f, eventData([changeEvent(1, "SCAN_ERROR")], EVENTS_PROJECT_B));
    assert.match(eventRows(f)[0], /Scanfehler im Simulator\./, disconnect);
    assert.equal(eventCalls(f).length, 3, disconnect);
  }
});

test("Fehlerhistorie: erstmals im verspäteten Offline-GET bestätigte Kennung bindet spätere Statusantworten", async () => {
  const stopped = () => stateOf(BASE, { runEpoch: RUN_EPOCH });
  const f = await fixture(stopped(), { events: true });
  const { $, window } = f;
  assert.equal($("events-fetch").disabled, false, "Echter Legacy-Status ohne Header");

  const late = deferred();
  const projectA = eventProjectHeaders(EVENTS_PROJECT_A);
  await f.poll(late.promise, projectA);
  window.navigator.onLine = false;
  window.dispatchEvent(new Event("offline"));
  late.resolve(stopped());
  await flush();
  assert.equal($("events-fetch").disabled, true);

  window.navigator.onLine = true;
  window.dispatchEvent(new Event("online"));
  await f.poll(stopped(), {});
  assert.equal($("connection").textContent, "Simulator verbunden");
  assert.equal($("events-fetch").disabled, true, "Ein fehlender Header ist nun keine Legacy-Antwort mehr");
  assert.match($("events-status").textContent, /unbestätigt|nicht bestätigt/i);
  await getEvents(f, eventData());
  assert.deepEqual(eventCalls(f), []);
  assert.deepEqual(eventRows(f), []);

  await f.poll(stopped(), eventProjectHeaders(EVENTS_PROJECT_B));
  assert.equal($("events-fetch").disabled, false);
  await f.poll(stopped(), projectA);
  assert.equal($("events-fetch").disabled, true, "B hat die offline bestätigte Kennung A abgelöst");
  await getEvents(f, eventData());
  assert.deepEqual(eventCalls(f), []);
  assert.deepEqual(eventRows(f), []);
});

test("Fehlerhistorie: ein ungültiger Header schon im ersten Status ist keine Legacy-Antwort", async () => {
  const stopped = () => stateOf(BASE, { runEpoch: RUN_EPOCH });
  // Der Host übersetzt den vorhandenen, aber ungültigen Header in eventProject: null.
  const f = await fixture(stopped(), { events: true, stateHeaders: eventProjectHeaders("") });
  const { $ } = f;
  assert.equal($("events-fetch").disabled, true);
  assert.match($("events-status").textContent, /unbestätigt|nicht bestätigt/i);
  await getEvents(f, eventData());
  assert.deepEqual(eventCalls(f), []);
  assert.deepEqual(eventRows(f), []);

  await f.poll(stopped(), {});
  assert.equal($("events-fetch").disabled, true);
  await getEvents(f, eventData());
  assert.deepEqual(eventCalls(f), []);
  assert.deepEqual(eventRows(f), []);

  await f.poll(stopped(), eventProjectHeaders(EVENTS_PROJECT_A));
  assert.equal($("events-fetch").disabled, false);
  await getEvents(f, eventData());
  assert.deepEqual(eventSequences(f), ["#1"]);
  assert.equal(eventCalls(f).length, 1);
});

test("Fehlerhistorie: Überlauf, Überlappung und Rückschritt derselben Projekt-ID", async () => {
  const f = await fixture(stateOf(), { events: true });
  const { $ } = f;
  const sequence = Array.from({ length: 130 }, (_, i) => changeEvent(i + 1, i % 2 ? "STOP" : "RUN"));
  const prior = eventData(sequence.slice(0, 3));
  const overflow = eventData(sequence.slice(2), EVENTS_PROJECT_A, 2); // #3 überlappt den vorherigen Stand.
  await getEvents(f, prior);
  await getEvents(f, overflow);
  const historical = eventRows(f);
  assert.equal(historical.length, 128);
  assert.deepEqual(eventSequences(f), Array.from({ length: 128 }, (_, i) => `#${130 - i}`));
  assert.match($("events-status").textContent, /128 von 128.*Ringüberlauf verworfen: 2/);

  const inconsistent = structuredClone(overflow);
  inconsistent.events[0].utc_ms++;
  for (const data of [prior, inconsistent]) {
    await getEvents(f, data);
    assert.match($("events-status").textContent, /veraltet|widersprüchlich/i);
    assert.match($("events-status").textContent, /historische Momentaufnahme/i);
    assert.deepEqual(eventRows(f), historical);
  }
  assert.equal(eventCalls(f).length, 4);
});

test("Fehlerhistorie: Abruf- und Fristfehler bleiben lokal; STOP und Prüfung sind weiter bedienbar", async () => {
  const f = await fixture(stateOf(BASE, { mode: "RUN", runEpoch: RUN_EPOCH }), { events: true });
  const { $ } = f;
  const good = eventData();
  await getEvents(f, good);
  const historical = eventRows(f);
  const assertFailure = (pattern) => {
    const status = $("events-status").textContent;
    assert.match(status, pattern);
    assert.match(status, /historische Momentaufnahme/i);
    assert.equal($("events-status").dataset.error, "true");
    assert.equal($("events-list").hidden, false);
    assert.deepEqual(eventRows(f), historical);
    assert.equal($("connection").textContent, "Simulator verbunden");
    assert.equal($("mode").textContent, "Modus: RUN");
    assert.equal($("stop").disabled, false);
    assert.equal($("validate").disabled, false);
  };
  for (const [reply, message] of [
    [() => { throw new Error("Technischer Transportfehler"); }, /fehlgeschlagen/i],
    [() => ({ status: 500, data: good }), /nicht abgerufen/i],
    [() => ({ status: 503, data: good }), /nicht verfügbar/i],
    [() => ({ json: async () => { throw new SyntaxError("JSON-Fehler"); } }), /ungültig/i],
    [() => ({ data: { ...good, events: [{ ...good.events[0], extra: true }] } }), /ungültig/i],
  ]) {
    f.replyEvents(reply);
    $("events-fetch").click();
    await flush();
    assertFailure(message);
    assert.doesNotMatch($("events-status").textContent, /Technischer Transportfehler|JSON-Fehler/);
  }
  const pending = await beginEventsJSON(f);
  $("events-fetch").click();
  assert.equal(eventCalls(f).length, 7, "Kein paralleler Abruf durch Doppelklick");
  f.advance(60_000);
  assert.equal(pending.request.signal.aborted, true);
  assertFailure(/Zeitlimit/i);
  assert.equal($("events-fetch").getAttribute("aria-disabled"), "false");
  pending.body.resolve(eventData([changeEvent(1), changeEvent(2, "STOP")]));
  await flush();
  assertFailure(/Zeitlimit/i);

  f.reply("mode", () => stateOf(BASE, { runEpoch: NEXT_RUN_EPOCH }));
  $("stop").click();
  await flush();
  assert.equal($("mode").textContent, "Modus: STOP");
  assert.match($("feedback").textContent, /STOP bestätigt/);
  assert.deepEqual(eventRows(f), historical, "Die STOP-Antwort ergänzt keinen lokalen Verlaufseintrag");
  f.reply("validate", () => ({ valid: true, diagnostics: [] }));
  $("validate").click();
  await flush();
  assert.match($("diagnostics").textContent, /Entwurf ist gültig/);
  assert.deepEqual(f.posts(), [stopPost, { path: "/api/validate", payload: BASE }]);
  assert.equal(eventCalls(f).length, 7);
});

test("Fehlerhistorie: Parser prüft exaktes Schema und liefert eine unabhängige Kopie", async () => {
  const { window } = await fixture(stateOf(), { events: true });
  const { parse } = window.SentinelEvents;
  const good = eventData([changeEvent(1, "RUN", 253402300799999), changeEvent(2, "SCAN_ERROR", 0),
    changeEvent(3, "STOP", 0), changeEvent(4, "RUN", null), changeEvent(5, "RECOVERED", null)]);
  const normalized = parse(good);
  assert.deepEqual(structuredClone(normalized), good);
  assert.notEqual(normalized, good);
  assert.notEqual(normalized.events, good.events);
  assert.notEqual(normalized.events[0], good.events[0]);
  const empty = eventData([]);
  assert.deepEqual(structuredClone(parse(empty)), empty);
  for (const [name, mutate] of [
    ["Version", (data) => { data.version = "1"; }],
    ["ID", (data) => { data.project_id = data.project_id.toUpperCase(); }],
    ["Zusatzfeld", (data) => { data.run_epoch = RUN_EPOCH; }],
    ["Kapazität", (data) => { data.capacity = 127; }],
    ["Teilring mit Überlauf", (data) => { data.discarded = 1; }],
    ["Negativer Zähler", (data) => { data.discarded = -1; }],
    ["Zu viele Ereignisse", (data) => { data.events = Array.from({ length: 129 }, (_, i) => changeEvent(i + 1)); }],
    ["Unsichere Sequenz nach Überlauf", (data) => {
      data.discarded = Number.MAX_SAFE_INTEGER;
      data.events = Array.from({ length: 128 }, (_, i) => changeEvent(data.discarded + i + 1));
    }],
    ["Sequenzsprung", (data) => { data.events[2].seq++; }],
    ["Falscher Sequenzstart", (data) => { data.events[0].seq = 0; }],
    ["Zeit zu groß", (data) => { data.events[0].utc_ms++; }],
    ["Negative Zeit", (data) => { data.events[1].utc_ms = -1; }],
    ["Gebrochene Zeit", (data) => { data.events[1].utc_ms = 0.1; }],
    ["Zeit als Text", (data) => { data.events[1].utc_ms = "0"; }],
    ["Feld fehlt", (data) => { delete data.events[3].utc_ms; }],
    ["Rohdetail", (data) => { data.events[1].detail = "Technisches Fehlerdetail"; }],
    ["Art", (data) => { data.events[1].kind = "RECORDER_ERROR"; }],
    ["Geerbte Art", (data) => { data.events[1].kind = "constructor"; }],
    ["Modus zur Art", (data) => { data.events[1].mode = "RUN"; }],
    ["Leere Meldung", (data) => { data.events[1].message = "  "; }],
    ["Zu lange Meldung", (data) => { data.events[1].message = "ä".repeat(241); }],
    ["Steuerzeichen", (data) => { data.events[1].message = "Scanfehler\nRohdetail"; }],
  ]) {
    const data = structuredClone(good);
    mutate(data);
    assert.throws(() => parse(data), /Ungültige Fehlerhistorie/, name);
  }
});

const TRACE_PROJECT_A = "1234567890abcdef1234567890abcdef";
const TRACE_PROJECT_B = "fedcba0987654321fedcba0987654321";
const traceTick = (seq, t_us, { mode = "RUN", stop_generation = 0, inputs = 0, outputs = 0 } = {}) =>
  ({ seq, t_us, mode, stop_generation, inputs, outputs });
const errorTick = (seq, generation) => traceTick(seq, null, {
  mode: "ERROR", stop_generation: generation, inputs: null, outputs: null,
});
const traceData = (address = 5, samples = [traceTick(1, 0)], project_id = TRACE_PROJECT_A, discarded = 0) =>
  ({ version: 1, project_id, address, capacity: 512, discarded, samples });
const traceCalls = (f) => f.calls.filter(({ path }) => path.startsWith("/api/trace"));
const traceAddresses = ({ $ }) => $("trace-address").options.map(({ value }) => value);
const traceBits = ({ $ }) => Object.fromEntries($("trace-bits").children.map(({ children: [label, value] }) =>
  [label.textContent, value.textContent]));

async function getTrace(f, data) {
  f.replyTrace(data.address, () => ({ data }));
  f.$("trace-fetch").click();
  await flush();
}

async function beginTraceJSON(f, address) {
  const body = deferred(); // Der Mock liefert die Antwort selbst nach einem Abort weiter.
  let reading = false;
  f.replyTrace(address, () => ({ json() { reading = true; return body.promise; } }));
  f.$("trace-fetch").click();
  await flush();
  assert.ok(reading, "Der Abruf hat mit dem JSON-Lesen begonnen");
  return { body, request: traceCalls(f).at(-1) };
}

test("Signalaufzeichnung: ausgeliefertes Simulator-HTML bindet Modul, eigenen Stil und Nav-Ziel ein", () => {
  const html = readFileSync(join(__dirname, "../..", "web", "index.html"), "utf8");
  const scripts = [...html.matchAll(/<script\b[^>]*\bsrc="([^"]+)"[^>]*\bdefer\b[^>]*>/g)].map(([, src]) => src);
  assert.ok(scripts.includes("trace.js") && scripts.indexOf("trace.js") < scripts.indexOf("app.js"));
  assert.match(html, /<link\b[^>]*rel="stylesheet"[^>]*href="trace\.css"/);
  assert.match(html, /<a\b[^>]*href="#trace-panel"[^>]*>Signalaufzeichnung<\/a>/);
  const panel = html.match(/<section\b[^>]*id="trace-panel"[^>]*>[\s\S]*?<\/section>/)?.[0];
  assert.ok(panel);
  assert.match(panel, /Historische Momentaufnahme, keine Live-Anzeige/);
  assert.match(panel, /<button\b[^>]*id="trace-fetch"[^>]*>Aufzeichnung abrufen<\/button>/);
  for (const id of ["address", "tick", "axis", "chart", "bits", "zoom", "status", "channels", "channel-status",
    "channel-summary", "result", "info", "view", "legend", "tick-info"]) assert.ok(panel.includes(`id="trace-${id}"`), id);
});

test("Signalaufzeichnung: echte Host-Einbindung benutzt nur bestätigte Stationen und manuelle GETs", async () => {
  const f = await fixture(stateOf(), { trace: true });
  const { $ } = f;
  assert.deepEqual(traceAddresses(f), ["5", "6"]);
  assert.equal($("trace-fetch").disabled, false);
  const checks = $("trace-channels").children.flatMap((group) => group.children[1].children.map((label) => label.children[0]));
  assert.equal(checks.length, 32);
  assert.deepEqual(checks.flatMap((check, index) => check.checked ? [index] : []), [0, 16]);
  edit($("addresses"), "5, 9");
  await f.poll(stateOf(BASE, { mode: "RUN", io: { 5: { outputs: 255 } } }));
  assert.equal($("addresses").value, "5, 9");
  assert.equal($("mode").textContent, "Modus: RUN");
  assert.deepEqual(traceAddresses(f), ["5", "6"]);
  edit($("trace-address"), "6");
  edit($("trace-zoom"), "32");
  assert.equal(traceCalls(f).length, 0);
  await getTrace(f, traceData(6));
  const [{ method, path, payload, cache, signal }] = traceCalls(f);
  assert.deepEqual({ method, path, payload, cache }, { method: "GET", path: "/api/trace?address=6", payload: undefined, cache: "no-store" });
  assert.ok(signal instanceof AbortSignal && !signal.aborted);
  assert.match($("trace-info").textContent, /Historische Aufnahme · Station 6/);
  assert.deepEqual(traceBits(f), { I0: "0", Q0: "0" });
  assert.equal($("trace-result").hidden, false);
  await f.poll(stateOf()); // Bestätigter Projektinhalt gleich, obwohl Modus und Entwurf anders sind.
  assert.equal($("trace-result").hidden, false);
  await f.poll(stateOf({ ...BASE, addresses: [5, 7] }));
  assert.deepEqual(traceAddresses(f), ["5", "7"]);
  assert.equal($("addresses").value, "5, 9");
  assert.equal($("trace-result").hidden, true);
  assert.equal($("trace-channels").children.length, 2); // Kein erneutes Mount beim Statuswechsel.
  assert.equal(traceCalls(f).length, 1);
  assert.deepEqual(f.posts(), []);
});

test("Signalaufzeichnung: Stationswechsel verwirft auch bereits in JSON-Lesen befindliche Antworten", async () => {
  const f = await fixture(stateOf(), { trace: true });
  const { $ } = f;
  await getTrace(f, traceData());
  const old = await beginTraceJSON(f, 5);
  $("trace-fetch").click();
  assert.equal(traceCalls(f).length, 2, "Doppelklick startet keinen zweiten offenen Abruf");
  edit($("trace-address"), "6");
  assert.ok(old.request.signal.aborted);
  assert.equal($("trace-result").hidden, true);
  assert.equal(traceCalls(f).length, 2);
  await getTrace(f, traceData(6, [traceTick(1, 0, { outputs: 1 })]));
  old.body.resolve(traceData(5, [traceTick(1, 0), traceTick(2, 1)]));
  await flush();
  assert.match($("trace-info").textContent, /Station 6/);
  assert.match($("trace-tick-info").textContent, /Tick #1/);
  assert.deepEqual(traceBits(f), { I0: "0", Q0: "1" });
  assert.equal($("trace-status").dataset.error, "false");
  assert.deepEqual(traceCalls(f).map(({ path }) => path), [5, 5, 6].map((addr) => `/api/trace?address=${addr}`));
});

test("Signalaufzeichnung: erst die bestätigte Projektübernahme trennt offene und historische Daten", async () => {
  const f = await fixture(stateOf(), { trace: true });
  const { $ } = f;
  await getTrace(f, traceData());
  const saved = deferred();
  f.reply("project", () => saved.promise);
  const project = { ...BASE, program: "S5.Q0 := NOT Start;" };
  const old = await beginTraceJSON(f, 5);
  edit($("editor"), project.program);
  $("save").click();
  await flush();
  assert.deepEqual(f.posts(), [{ path: "/api/project", payload: { ...project, expected: BASE } }]);
  assert.equal(old.request.signal.aborted, false);
  assert.equal($("trace-result").hidden, false);
  saved.resolve(stateOf(project));
  await flush();
  assert.match($("feedback").textContent, /Projekt gespeichert/);
  assert.ok(old.request.signal.aborted);
  assert.equal($("trace-result").hidden, true);
  assert.equal(traceCalls(f).length, 2);
  await getTrace(f, traceData(5, [traceTick(1, 0, { outputs: 1 })], TRACE_PROJECT_B));
  old.body.resolve(traceData());
  await flush();
  assert.deepEqual(traceBits(f), { I0: "0", Q0: "1" });
  assert.equal($("trace-status").dataset.error, "false");
  assert.equal(traceCalls(f).length, 3);

  // Abgelehnte Übernahme: erneute Zustandsabfrage liefert unverändert den alten Stand.
  f.setState(stateOf(project));
  f.reply("project", () => ({ error: "Speichern abgelehnt" }), 409);
  edit($("editor"), BASE.program);
  $("save").click();
  await flush();
  assert.match($("feedback").textContent, /Speichern abgelehnt/);
  assert.equal($("trace-result").hidden, false);
  assert.deepEqual(traceBits(f), { I0: "0", Q0: "1" });
  assert.equal(traceCalls(f).length, 3);
});

test("Signalaufzeichnung: externer Austausch bei gleicher Stationsliste und bei gleichem Inhalt", async () => {
  const f = await fixture(stateOf(), { trace: true });
  const { $ } = f;
  await getTrace(f, traceData(5, [traceTick(1, 0), traceTick(2, 3012)]));
  const old = await beginTraceJSON(f, 5);
  edit($("editor"), "S5.Q0 := FALSE;"); // Ein externer Wechsel ist nicht am lokalen Entwurf erkennbar.
  const external = { ...BASE, program: "S5.Q0 := TRUE;" };
  await f.poll(stateOf(external));
  assert.equal(f.traceSyncs.at(-1).projectChanged, true);
  assert.ok(old.request.signal.aborted);
  assert.equal($("trace-result").hidden, true);
  assert.equal($("editor").value, "S5.Q0 := FALSE;");
  old.body.resolve(traceData());
  await flush();
  assert.equal($("trace-result").hidden, true);
  await getTrace(f, traceData(5, [traceTick(1, 0), traceTick(2, 5005), traceTick(3, 9100)], TRACE_PROJECT_B));
  await f.poll(stateOf(external, { runEpoch: NEXT_RUN_EPOCH }));
  assert.equal($("trace-result").hidden, false);
  assert.equal($("trace-tick").options.length, 3);
  // Dieselbe Projektkonfiguration, aber neue Runtime: Ein zurückgesetzter Ring ist jetzt zulässig.
  await getTrace(f, traceData(5, [traceTick(1, 0, { inputs: 1 })], "0123456789abcdef0123456789abcdef"));
  assert.equal($("trace-tick").options.length, 1);
  assert.deepEqual(traceBits(f), { I0: "1", Q0: "0" });
  assert.match($("trace-status").textContent, /neue.+runtime.+historische/i);
  assert.equal(traceCalls(f).length, 4);
});

test("Signalaufzeichnung: neue run_epoch bei gleichem Projekt verwirft nur offene Abrufe", async () => {
  const initial = stateOf(BASE, { runEpoch: RUN_EPOCH });
  const f = await fixture(initial, { trace: true });
  const { $ } = f;
  await getTrace(f, traceData(5, [traceTick(1, 0), traceTick(2, 20, { outputs: 1 })]));
  const assertHistorical = () => {
    assert.equal($("trace-result").hidden, false);
    assert.equal($("trace-tick").options.length, 2);
    assert.deepEqual(traceBits(f), { I0: "0", Q0: "1" });
  };
  const old = await beginTraceJSON(f, 5);
  await f.poll(initial);
  assert.notEqual(f.traceSyncs.at(-1).epochChanged, true);
  assert.equal(old.request.signal.aborted, false);

  // Ein anderes Fenster hat dasselbe Projekt nochmals übernommen: Nur die Epoch hat sich geändert.
  const external = stateOf(BASE, { runEpoch: NEXT_RUN_EPOCH });
  await f.poll(external);
  assert.equal(f.traceSyncs.at(-1).epochChanged, true);
  assert.equal(f.traceSyncs.at(-1).projectChanged, false);
  assert.equal(old.request.signal.aborted, true);
  assert.equal($("trace-fetch").getAttribute("aria-disabled"), "false");
  const abortMessage = $("trace-status").textContent;
  assert.match(abortMessage, /abgebrochen|verworfen/i);
  assertHistorical();

  old.body.resolve(traceData(5, [traceTick(1, 0, { inputs: 1 })], TRACE_PROJECT_B));
  await f.poll(external);
  assert.notEqual(f.traceSyncs.at(-1).epochChanged, true);
  assert.equal($("trace-status").textContent, abortMessage);
  assertHistorical();
  assert.equal(traceCalls(f).length, 2, "Kein automatischer Wiederholungsabruf");

  await getTrace(f, traceData(5, [traceTick(1, 0, { inputs: 1 })], TRACE_PROJECT_B));
  assert.equal(traceCalls(f).length, 3);
  assert.equal($("trace-tick").options.length, 1);
  assert.deepEqual(traceBits(f), { I0: "1", Q0: "0" });
});

test("Signalaufzeichnung: Offline bricht offene Abrufe ab und verbindet sich ohne automatischen Abruf", async () => {
  for (const failure of ["browser", "state"]) {
    const f = await fixture(stateOf(), { trace: true });
    const { $, window } = f;
    await getTrace(f, traceData());
    const old = await beginTraceJSON(f, 5);
    if (failure === "browser") {
      window.navigator.onLine = false;
      window.dispatchEvent(new Event("offline"));
    } else await f.poll(new Error("Offline-Fixture"));
    assert.ok(old.request.signal.aborted, failure);
    assert.equal($("trace-fetch").disabled, true, failure);
    assert.match($("trace-status").textContent, /nicht verbunden.*historische Aufnahme/, failure);
    assert.equal($("trace-result").hidden, false, failure);
    $("trace-fetch").click();
    window.navigator.onLine = true;
    await f.poll(stateOf());
    assert.equal($("trace-fetch").disabled, false, failure);
    assert.equal(traceCalls(f).length, 2, failure);
    const fresh = traceData(5, [traceTick(1, 0), traceTick(2, 2012, { inputs: 1 })]);
    await getTrace(f, fresh);
    old.body.resolve(traceData(5, [...fresh.samples, traceTick(3, 3015, { outputs: 1 })]));
    await flush();
    assert.equal($("trace-tick").options.length, 2, failure);
    assert.deepEqual(traceBits(f), { I0: "1", Q0: "0" }, failure);
    assert.equal(traceCalls(f).length, 3, failure);
  }
});

test("Verlauf nach Seitenwechsel: Abrufe abbrechen, Historie behalten, nur manuell ersetzen", async () => {
  const f = await fixture(stateOf(), { trace: true, events: true });
  const { $, window } = f;
  await getTrace(f, traceData());
  await getEvents(f, eventData());
  const oldTrace = await beginTraceJSON(f, 5);
  const oldEvents = await beginEventsJSON(f);
  const checkHistory = (locked) => {
    assert.equal($("trace-fetch").disabled, locked);
    assert.equal($("events-fetch").disabled, locked);
    assert.equal($("trace-result").hidden, false);
    assert.equal($("trace-tick").options.length, 1);
    assert.deepEqual(eventSequences(f), ["#1"]);
    assert.equal(traceCalls(f).length, 2);
    assert.equal(eventCalls(f).length, 2);
  };
  window.dispatchEvent(new Event("pagehide"));
  assert.ok(oldTrace.request.signal.aborted, "Offener Trace beim Verlassen nicht abgebrochen");
  assert.ok(oldEvents.request.signal.aborted);
  checkHistory(true);
  window.dispatchEvent(new Event("pageshow"));
  checkHistory(true);
  await f.poll(stateOf());
  checkHistory(false);
  oldTrace.body.resolve(traceData(5, [traceTick(1, 0), traceTick(2, 20)]));
  oldEvents.body.resolve(eventData([changeEvent(1), changeEvent(2)]));
  await flush();
  checkHistory(false);
  await getTrace(f, traceData(5, [traceTick(1, 0), traceTick(2, 40)]));
  await getEvents(f, eventData([changeEvent(1), changeEvent(2, "STOP")]));
  assert.equal($("trace-tick").options.length, 2);
  assert.deepEqual(eventSequences(f), ["#2", "#1"]);
});

test("Verlauf nach Seitenwechsel: kein Freigeben durch alte Statusantworten", async (t) => {
  for (const phase of ["vor pagehide", "zwischen pagehide und pageshow", "erneut verlassen"]) {
    await t.test(phase, async () => {
      const f = await fixture(stateOf(), { trace: true, events: true });
      const { $, window } = f;
      const hide = () => window.dispatchEvent(new Event("pagehide"));
      const show = () => window.dispatchEvent(new Event("pageshow"));
      await getTrace(f, traceData());
      await getEvents(f, eventData());
      const pending = deferred();
      if (phase === "zwischen pagehide und pageshow") hide();
      if (phase === "erneut verlassen") { hide(); show(); }
      f.startStatePoll(pending.promise);
      if (phase !== "zwischen pagehide und pageshow") hide();
      show();
      const changed = { ...BASE, program: "S5.Q0 := NOT Start;" };
      pending.resolve(stateOf(changed, { mode: "RUN", runEpoch: RUN_EPOCH }));
      await flush();
      const locked = () => {
        assert.equal($("events-fetch").disabled, true, "Alte Antwort gibt Fehlerhistorie frei");
        assert.equal($("trace-fetch").disabled, true, "Alte Antwort gibt Trace frei");
        assert.equal($("trace-result").hidden, true);
        assert.equal($("events-list").hidden, true);
      };
      locked();
      f.reply("mode", () => stateOf(changed, { runEpoch: NEXT_RUN_EPOCH }));
      $("stop").click();
      await flush();
      assert.match($("feedback").textContent, /STOP bestätigt/);
      locked();
      await f.poll(new Error("Status fehlt"));
      locked();
      await f.poll(stateOf(changed, { runEpoch: NEXT_RUN_EPOCH }));
      assert.equal($("trace-fetch").disabled, false);
      assert.equal($("events-fetch").disabled, false);
      assert.equal(traceCalls(f).length, 1);
      assert.equal(eventCalls(f).length, 1);
    });
  }
});

test("Signalaufzeichnung: ein vor Offline gestarteter Zustands-GET gibt den Abruf nicht frei", async (t) => {
  for (const [name, project] of [
    ["gleiches Projekt", BASE],
    ["anderes Projekt bei gleicher Stationsliste", { ...BASE, program: "S5.Q0 := NOT Start;" }],
  ]) {
    await t.test(name, async () => {
      const f = await fixture(stateOf(), { trace: true });
      const { $, window } = f;
      const fetchButton = $("trace-fetch");
      const result = $("trace-result");
      const readCapture = () => ({
        info: $("trace-info").textContent,
        ticks: $("trace-tick").options.map(({ value, textContent }) => [value, textContent]),
        selected: $("trace-tick-info").textContent,
        bits: traceBits(f),
      });
      await getTrace(f, traceData(5, [traceTick(1, 0), traceTick(2, 20, { outputs: 1 })]));
      assert.equal(result.hidden, false);
      assert.equal(fetchButton.disabled, false);
      assert.equal(traceCalls(f).length, 1);
      const historical = readCapture();
      const assertHistorical = () => {
        assert.equal(result.hidden, false);
        assert.deepEqual(readCapture(), historical);
      };
      const assertAfterReply = () => {
        if (project === BASE) assertHistorical();
        else {
          assert.equal(result.hidden, true, "Fremde Historie muss bereits mit der späten Antwort verschwinden");
          assert.equal($("trace-tick").options.length, 0);
        }
      };

      const late = deferred();
      f.startStatePoll(late.promise);
      window.navigator.onLine = false;
      window.dispatchEvent(new Event("offline"));
      assert.equal(fetchButton.disabled, true);
      assertHistorical();

      late.resolve(stateOf(project, { mode: "RUN", runEpoch: RUN_EPOCH }));
      await flush();
      assertAfterReply();
      assert.equal(fetchButton.disabled, true, "Eine vor Offline gestartete Antwort darf nicht freigeben");
      assert.equal(traceCalls(f).length, 1, "Kein automatischer Abruf durch die späte Antwort");

      f.reply("mode", () => stateOf(project, { runEpoch: NEXT_RUN_EPOCH }));
      $("stop").click();
      await flush();
      assert.match($("feedback").textContent, /STOP bestätigt/);
      assert.equal(fetchButton.disabled, true, "STOP bleibt möglich, ersetzt aber keinen frischen GET");
      assertAfterReply();

      window.navigator.onLine = true;
      window.dispatchEvent(new Event("online"));
      assert.equal(fetchButton.disabled, true, "Das Online-Ereignis allein darf nicht freigeben");
      const fresh = deferred();
      f.startStatePoll(fresh.promise);
      await flush();
      assert.equal(fetchButton.disabled, true, "Auch ein neuer GET muss zuerst erfolgreich antworten");
      assertAfterReply();
      assert.equal(traceCalls(f).length, 1);

      fresh.resolve(stateOf(project, { runEpoch: NEXT_RUN_EPOCH }));
      await flush();
      assert.equal(fetchButton.disabled, false);
      assertAfterReply();
      assert.equal(traceCalls(f).length, 1, "Die Wiederverbindung löst keinen automatischen Trace-Abruf aus");
    });
  }
});

test("Signalaufzeichnung: HTTP-, Format-, Stale- und Fristfehler bleiben lokal; STOP und Prüfung funktionieren", async () => {
  const running = stateOf(BASE, { mode: "RUN", runEpoch: RUN_EPOCH });
  const f = await fixture(running, { trace: true });
  const { $ } = f;
  const good = traceData(5, [traceTick(1, 0), traceTick(2, 9703, { outputs: 1 })]);
  await getTrace(f, good);
  const expected = { I0: "0", Q0: "1" };
  const assertFailure = (message) => {
    assert.match($("trace-status").textContent, message);
    assert.equal($("trace-status").dataset.error, "true");
    assert.equal($("trace-result").hidden, false);
    assert.deepEqual(traceBits(f), expected);
    assert.equal($("connection").textContent, "Simulator verbunden");
    assert.equal($("mode").textContent, "Modus: RUN");
    assert.equal($("stop").disabled, false);
    assert.equal($("validate").disabled, false);
  };
  for (const [reply, message] of [
    [() => { throw new Error("Transportfehler"); }, /Abruf fehlgeschlagen/],
    [() => ({ status: 500, data: good }), /nicht abgerufen/],
    [() => ({ status: 503, data: good }), /nicht verfügbar.*Recorderfehler/i],
    [() => ({ data: { ...good, address: 6 } }), /Ungültige Signalaufzeichnung/],
    [() => ({ data: traceData() }), /Veraltete oder widersprüchliche/],
    [() => ({ data: traceData(5, [traceTick(1, 0, { inputs: 1 }), good.samples[1]]) }), /Veraltete oder widersprüchliche/],
  ]) {
    f.replyTrace(5, reply);
    $("trace-fetch").click();
    await flush();
    assertFailure(message);
  }
  const pending = await beginTraceJSON(f, 5);
  f.advance(60_000);
  assert.ok(pending.request.signal.aborted);
  assertFailure(/Zeitlimit/);
  pending.body.resolve(traceData(5, [...good.samples, traceTick(3, 23100)]));
  await flush();
  assertFailure(/Zeitlimit/);

  // STOP muss direkt aus dem sichtbaren Recorder-Fehler heraus funktionieren.
  f.replyTrace(5, () => ({ status: 503, data: { recorder_error: true } }));
  $("trace-fetch").click();
  await flush();
  assertFailure(/nicht verfügbar.*Recorderfehler/i);
  f.reply("mode", () => stateOf(BASE, { runEpoch: NEXT_RUN_EPOCH }));
  $("stop").click();
  await flush();
  assert.equal($("mode").textContent, "Modus: STOP");
  assert.match($("feedback").textContent, /STOP bestätigt/);
  assert.equal(f.traceSyncs.at(-1).epochChanged, true);
  assert.equal(f.traceSyncs.at(-1).projectChanged, false);
  assert.equal($("trace-result").hidden, false);
  assert.deepEqual(traceBits(f), expected);
  assert.doesNotMatch($("trace-status").textContent, /abgebrochen|verworfen/i);
  f.reply("validate", () => ({ valid: true, diagnostics: [] }));
  $("validate").click();
  await flush();
  assert.match($("diagnostics").textContent, /Entwurf ist gültig/);
  assert.deepEqual(f.posts().map(({ path }) => path), ["/api/mode", "/api/validate"]);
  assert.deepEqual(f.posts()[0], stopPost);
  assert.equal(traceCalls(f).length, 9);
});

test("Signalaufzeichnung: Parser prüft exaktes Format, Wörter, Sequenz und Lücken und kopiert Daten", async () => {
  const { window } = await fixture(stateOf(), { trace: true });
  const { parse } = window.SentinelTrace;
  const good = traceData(5, [traceTick(1, 0), errorTick(2, 1), traceTick(3, 29, { stop_generation: 1, inputs: 65535 })]);
  assert.deepEqual(structuredClone(parse(good, 5)), good);
  const copy = parse(good, 5);
  copy.samples[0].inputs = 7;
  copy.samples.push(traceTick(4, 29));
  assert.equal(good.samples[0].inputs, 0);
  assert.equal(good.samples.length, 3);
  const cases = [
    ["Version", (data) => { data.version = "1"; }],
    ["Adressbezug", (data) => { data.address = 6; }],
    ["ID", (data) => { data.project_id = data.project_id.toUpperCase(); }],
    ["zusätzliches Feld", (data) => { data.run_epoch = RUN_EPOCH; }],
    ["Kapazität", (data) => { data.capacity = 513; }],
    ["Teilring mit Überlauf", (data) => { data.discarded = 1; }],
    ["Sequenzsprung", (data) => { data.samples[2].seq++; }],
    ["Startzeit", (data) => { data.samples[0].t_us = 1; }],
    ["unsichere Zeit", (data) => { data.samples[2].t_us = Number.MAX_SAFE_INTEGER + 1; }],
    ["Zeit trotz Fehler", (data) => { data.samples[1].t_us = 15; }],
    ["Wert trotz Fehler", (data) => { data.samples[1].outputs = 0; }],
    ["fehlendes Fehlerfeld", (data) => { delete data.samples[1].inputs; }],
    ["Gen. rückläufig", (data) => { data.samples[2].stop_generation = 0; }],
    ["Modus", (data) => { data.samples[2].mode = "PAUSE"; }],
    ["Worttyp", (data) => { data.samples[2].inputs = true; }],
    ["Wortgrenze", (data) => { data.samples[2].outputs = 65536; }],
  ];
  for (const [name, mutate] of cases) {
    const data = structuredClone(good);
    mutate(data);
    assert.throws(() => parse(data, 5), /Ungültige Signalaufzeichnung/, name);
  }
  const backwards = traceData(5, [traceTick(1, 0), traceTick(2, 60), errorTick(3, 1), traceTick(4, 59, { stop_generation: 1 })]);
  assert.throws(() => parse(backwards, 5), /Ungültige Signalaufzeichnung/);
  for (const address of [2, -1, 126, "5"]) assert.throws(() => parse(traceData(address), address), /Ungültige Signalaufzeichnung/);
  const tooMany = Array.from({ length: 513 }, (_, i) => traceTick(i + 1, i));
  assert.throws(() => parse(traceData(5, tooMany), 5), /Ungültige Signalaufzeichnung/);
  assert.deepEqual(structuredClone(parse(traceData(125, []), 125)), traceData(125, []));
});

function traceSVG({ $ }, className) {
  const nodes = [];
  function walk(node) {
    if (node.getAttribute("class") === className) nodes.push(node);
    node.children.forEach(walk);
  }
  walk($("trace-chart"));
  return nodes;
}

test("Signalaufzeichnung: gestufter Einzel-Scan-Impuls, reale Zeitabstände und getrennte Segmente", async () => {
  const f = await fixture(stateOf(), { trace: true });
  const { $ } = f;
  const samples = [traceTick(1, 0), traceTick(2, 7010, { inputs: 32769, outputs: 32769 }), traceTick(3, 20200),
    traceTick(4, 30000, { mode: "STOP" }), traceTick(5, 35000), traceTick(6, 45000, { stop_generation: 1 }),
    errorTick(7, 2), traceTick(8, 70046, { mode: "STOP", stop_generation: 2 }),
    traceTick(9, 100050, { mode: "STOP", stop_generation: 2 })];
  await getTrace(f, traceData(5, samples));
  assert.match($("trace-info").textContent, /Fehl-Ticks ohne Messwerte: 1.*Ringüberlauf verworfen: 0/);
  assert.deepEqual(traceSVG(f, "trace-lane").map(({ textContent }) => textContent), ["I0", "Q0"]);
  const cursorX = new Map();
  const cursorY = new Map();
  for (const [index, sample] of samples.entries()) {
    edit($("trace-tick"), String(index));
    const dots = traceSVG(f, "trace-cursor-dot");
    const tickInfo = $("trace-tick-info").textContent;
    if (sample.mode === "ERROR") {
      assert.equal(dots.length, 0);
      assert.match(tickInfo, /#7.*Fehler.*Zeit und Signalwerte unbekannt/);
      assert.doesNotMatch(tickInfo, /Eingangswort|Sollausgangswort|0x[\da-f]+/i);
      assert.deepEqual(traceBits(f), { I0: "—", Q0: "—" });
    } else {
      assert.equal(dots.length, 2);
      cursorX.set(sample.seq, Number(dots[0].getAttribute("cx")));
      cursorY.set(sample.seq, Number(dots[0].getAttribute("cy")));
      assert.deepEqual(traceBits(f), { I0: String(sample.inputs & 1), Q0: String(sample.outputs & 1) });
      if (sample.seq === 2) assert.match(tickInfo, /Eingangswort 0x8001 · Sollausgangswort 0x8001/);
    }
  }
  const x = (seq) => cursorX.get(seq);
  const y = (seq) => cursorY.get(seq);
  const ratio = (x(2) - x(1)) / (x(9) - x(1));
  assert.ok(Math.abs(ratio - 7010 / 100050) < 1e-10, "X-Abstand muss Zeit und nicht Tickindex abbilden");
  assert.ok(y(2) < y(1) && y(1) === y(3));
  const steps = traceSVG(f, "trace-step");
  assert.equal(steps.length, 2);
  assert.equal(steps[0].getAttribute("d"), `M${x(1)} ${y(1)}H${x(2)}V${y(2)}H${x(3)}V${y(3)}M${x(8)} ${y(8)}H${x(9)}`);
  assert.equal(traceSVG(f, "trace-break").length, 3);
  const gaps = traceSVG(f, "trace-gap");
  assert.equal(gaps.length, 1);
  assert.equal(Number(gaps[0].getAttribute("x")), x(6));
  assert.equal(Number(gaps[0].getAttribute("width")), x(8) - x(6));
  $("trace-chart").dispatchEvent(Object.assign(new Event("click"), { clientX: x(2) }));
  assert.equal($("trace-tick").value, "1");
  const checks = $("trace-channels").children.flatMap((group) => group.children[1].children.map((label) => label.children[0]));
  function check(index, checked) {
    checks[index].checked = checked;
    checks[index].dispatchEvent(new Event("change"));
  }
  check(16, false);
  check(0, false);
  assert.equal(checks[0].checked, true);
  assert.match($("trace-channel-status").textContent, /Mindestens ein Kanal/);
  check(31, true);
  for (let index = 1; index <= 6; index++) check(index, true);
  check(7, true);
  assert.equal(checks[7].checked, false);
  assert.match($("trace-channel-status").textContent, /Höchstens acht Kanäle/);
  assert.deepEqual(traceBits(f), { I0: "1", I1: "0", I2: "0", I3: "0", I4: "0", I5: "0", I6: "0", Q15: "1" });
  edit($("trace-zoom"), "1");
  assert.match($("trace-axis").textContent, /#2–#2/);
  assert.equal(traceSVG(f, "trace-step").length, 0);
  assert.equal(traceCalls(f).length, 1);
});

test("Signalaufzeichnung: voller Überlaufring mit zeitgleichen Ticks bleibt exakt auswählbar", async () => {
  const f = await fixture(stateOf(), { trace: true });
  const { $ } = f;
  const samples = Array.from({ length: 512 }, (_, i) => traceTick(i + 4, [181, 181, 182][i] ?? 181 + 20000 * i,
    { outputs: i === 1 ? 1 : 0 }));
  await getTrace(f, traceData(5, samples, TRACE_PROJECT_A, 3));
  assert.match($("trace-info").textContent, /Ticks 4–515 \(512 von 512\).*Fehl-Ticks ohne Messwerte: 0.*Ringüberlauf verworfen: 3/);
  assert.equal($("trace-tick").options.length, 512);
  assert.equal(traceSVG(f, "trace-dense").length, 1);
  const x = [];
  const y = [];
  for (const index of [0, 1, 2]) {
    edit($("trace-tick"), String(index));
    const tickInfo = $("trace-tick-info").textContent;
    assert.match(tickInfo, new RegExp(`#${index + 4}.*${samples[index].t_us} µs`));
    if (index === 1) assert.match(tickInfo, /Eingangswort 0x0000 · Sollausgangswort 0x0001/);
    const dots = traceSVG(f, "trace-cursor-dot");
    assert.equal(dots.length, 2);
    x.push(Number(dots[1].getAttribute("cx")));
    y.push(dots.map((dot) => Number(dot.getAttribute("cy"))));
    assert.deepEqual(traceBits(f), { I0: "0", Q0: index === 1 ? "1" : "0" });
  }
  assert.equal(x[0], x[1], "Nur der Wert, nicht der Zeitabstand, unterscheidet diese Ticks");
  assert.ok(x[2] > x[1] && x[2] - x[1] < 0.5);
  const [i0Low, q0Low] = y[0];
  const q0High = y[1][1];
  assert.ok(q0High < q0Low);
  assert.equal(y[2][1], q0Low);
  const steps = traceSVG(f, "trace-step");
  assert.equal(steps.length, 2);
  // Bei 181 µs keine Stufe: erst vom letzten dortigen Pegel einmal nach 182 µs verbinden.
  const starts = [[`M${x[1]} ${i0Low}`, `H${x[2]}`], [`M${x[1]} ${q0High}`, `H${x[2]}`, `V${q0Low}`]];
  for (const [lane, start] of starts.entries()) {
    const commands = steps[lane].getAttribute("d").match(/[MHV][^MHV]*/g);
    assert.deepEqual(commands.slice(0, start.length), start, lane === 0 ? "I0" : "Q0");
    assert.ok(commands.slice(start.length).every((command) => command.startsWith("H") && Number(command.slice(1)) > x[2]));
  }
  assert.equal(traceCalls(f).length, 1);
});

test("Mapping-Snapshot stellt Kopien ohne Requests bereit und isoliert Listenerfehler", async () => {
  const f = await fixture(stateOf(BASE, { io: { 5: { inputs: 3, outputs: 9, ignored: true } } }));
  const { snapshot } = f;
  const observed = [];
  const unsubscribeThrowing = snapshot.subscribe(() => { throw new Error("Listenerfehler"); });
  const unsubscribeRejecting = snapshot.subscribe(async () => { throw new Error("Async-Listenerfehler"); });
  const unsubscribe = snapshot.subscribe((...args) => observed.push([args, snapshot.get().mode]));
  const calls = f.calls.length;
  const expected = { project: BASE, error: null, mode: "STOP", stations: [
    { address: 5, inputs: 3, outputs: 9 }, { address: 6, inputs: 0, outputs: 0 },
  ], readId: 1, receivedAt: WALL_START, runEpoch: null, recipeToken: null };
  assert.deepEqual(structuredClone(snapshot.get()), expected);
  const copy = snapshot.get();
  copy.project.addresses.push(42);
  copy.project.symbols[0].name = "Mutiert";
  copy.project.program = "(* mutiert *)";
  copy.stations[0].inputs = 0;
  copy.stations.pop();
  assert.deepEqual(structuredClone(snapshot.get()), expected);
  assert.equal(f.calls.length, calls);
  assert.deepEqual(observed, []);

  const serverProject = { ...BASE, program: "S5.Q0 := NOT Start;" };
  await f.poll(stateOf(serverProject, { mode: "RUN", io: { 5: { inputs: 4, outputs: 8 } } }));
  assert.deepEqual(observed, [[[], "RUN"]]);
  assert.equal(snapshot.get().project.program, serverProject.program);
  assert.equal(snapshot.get().stations[0].outputs, 8);
  unsubscribe();
  unsubscribe();
  unsubscribeThrowing();
  unsubscribeRejecting();
  await f.poll(new Error("Offline"));
  assert.deepEqual(observed, [[[], "RUN"]]);
});

const dpReport = (timestamp, age_ms = 0) => ({
  timestamp, age_ms, message: "DP-Meldung", active: true,
  stations: [{ address: 5, inputs: 32768, outputs: 32, online: true }],
});

function assertNoHardware(f) {
  const { $ } = f;
  assert.equal($("hardware-details").hidden, true);
  assert.equal($("hardware-timing").hidden, true);
  assert.equal($("hardware-long").hidden, true);
  assert.deepEqual(timingTexts(f), ["", "", "", ""]);
  for (const suffix of ["summary", "stations", "timestamp"]) assert.equal($("hardware-" + suffix).textContent, "");
  assert.doesNotMatch($("hardware-status").textContent, /Hardware (?:in)?aktiv|freigegeben|abgeschaltet/i);
}

const dpTiming = { scans: 4, min_ns: 40000000, max_ns: 60000000, span_ns: 150000000 };
const timedReport = (timestamp, timing = dpTiming, age = 0) => ({
  ...dpReport(timestamp, age), scan_timing: timing,
});

function timingTexts(f) {
  return ["count", "min", "mean", "max"].map(key => f.$("hardware-" + key).textContent);
}

test("DP-Meldung: Gesamtstatistik, einzelne Runde, Nullbetrieb und Altdaten bleiben getrennt", async () => {
  const f = await fixture();
  await f.hardware(timedReport(1));
  assert.equal(f.$("hardware-timing").hidden, false);
  assert.equal(f.$("hardware-intervals").hidden, false);
  assert.deepEqual(timingTexts(f), ["4 Scans · 3 Abstände", "40,000 ms", "50,000 ms", "60,000 ms"]);
  await f.hardware(timedReport(2, { scans: 3, min_ns: 999999, max_ns: 2000000, span_ns: 2999999 }));
  assert.deepEqual(timingTexts(f).slice(1), ["0,999999 ms", "1,500 ms", "2,000 ms"]);
  await f.hardware(timedReport(3, { scans: 2, min_ns: 399000000, max_ns: 399000000, span_ns: 399000000 }));
  assert.deepEqual(timingTexts(f), ["2 Scans · 1 Abstand", "399,000 ms", "399,000 ms", "399,000 ms"]);
  assert.equal(f.$("hardware-long").hidden, false);
  for (const scans of [1, 0]) {
    await f.hardware({ ...timedReport(5 - scans, { scans, min_ns: null, max_ns: null, span_ns: 0 }), active: false });
    assert.equal(f.$("hardware-intervals").hidden, true);
    assert.equal(f.$("hardware-long").hidden, true);
    assert.deepEqual(timingTexts(f), [(scans ? "1 Scan" : "0 Scans") + " · Noch kein Startabstand.", "", "", ""]);
  }
  await f.hardware(dpReport(6));
  assert.equal(f.$("hardware-details").hidden, false);
  assert.equal(f.$("hardware-timing").hidden, true);
  assert.deepEqual(timingTexts(f), ["", "", "", ""]);
  assert.deepEqual(f.posts(), []);
});

test("DP-Meldung: Zeitstempel bindet ungerundete Statistik, GET und Wiederholung verbrauchen Restzeit", async () => {
  const f = await fixture();
  await f.hardware(timedReport(10));
  await f.hardware(timedReport(10, { ...dpTiming, span_ns: dpTiming.span_ns + 1 }));
  assertNoHardware(f);
  await f.hardware(timedReport(10));
  assertNoHardware(f);
  await f.hardware(timedReport(11, dpTiming, 2990));
  f.advance(9);
  await f.hardware(timedReport(11));
  assert.equal(f.$("hardware-intervals").hidden, false);
  f.advance(1);
  assertNoHardware(f);
  const held = deferred();
  await f.hardware(held.promise);
  f.advance(20);
  held.resolve(timedReport(12, dpTiming, 2980));
  await flush();
  assertNoHardware(f);
  await f.hardware(timedReport(13));
  await f.hardware(timedReport(13, null));
  await f.hardware(timedReport(13));
  assertNoHardware(f);
  await f.hardware(timedReport(14));
  f.window.dispatchEvent(new Event("offline"));
  assertNoHardware(f);
});

test("DP-Meldung: unmögliche Zeitfenster verwerfen die ganze Anzeige", async () => {
  const f = await fixture();
  let stamp = 1;
  for (const timing of [null, [], {}, { ...dpTiming, other: 0 }, { ...dpTiming, min_ns: false },
    { ...dpTiming, span_ns: 139999999 }, { ...dpTiming, span_ns: 160000001 }, { ...dpTiming, scans: 1 },
    { ...dpTiming, scans: 2, span_ns: 50000000 }, { ...dpTiming, scans: 3.5 }, { ...dpTiming, span_ns: "150000000" },
    { scans: 0, min_ns: null, max_ns: null, span_ns: 0 }, { scans: 1, min_ns: null, max_ns: 0, span_ns: 0 },
    { scans: 60001, min_ns: 1000000, max_ns: 1000000, span_ns: 60000000000 },
    { scans: 2, min_ns: 0, max_ns: 0, span_ns: 0 },
    { scans: 2, min_ns: 600000001, max_ns: 600000001, span_ns: 600000001 },
    { scans: 1000, min_ns: 1000000, max_ns: 300000000, span_ns: 60000000001 }]) {
    await f.hardware(timedReport(stamp++));
    assert.equal(f.$("hardware-timing").hidden, false);
    await f.hardware({ ...dpReport(stamp++), scan_timing: timing });
    assertNoHardware(f);
  }
  await f.hardware({ ...timedReport(stamp++), stations: [] });
  assertNoHardware(f);
  await f.hardware(timedReport(stamp++, { scans: 60000, min_ns: 1000000, max_ns: 1000000, span_ns: 59999000000 }));
  assert.deepEqual(timingTexts(f), ["60000 Scans · 59999 Abstände", "1,000 ms", "1,000 ms", "1,000 ms"]);
  for (const ns of [299999999, 300000000, 600000000]) {
    await f.hardware(timedReport(stamp++, { scans: 2, min_ns: ns, max_ns: ns, span_ns: ns }));
    assert.equal(f.$("hardware-long").hidden, ns < 300000000);
    if (ns < 300000000) assert.equal(f.$("hardware-max").textContent, "299,999999 ms");
  }
});

test("DP-Meldung: fehlende Meldung ist kein AUS, der Antwortweg verbraucht die Restzeit", async () => {
  const f = await fixture();
  assertNoHardware(f);
  const held = deferred();
  await f.hardware(held.promise);
  f.advance(749);
  held.resolve(dpReport(1000, 2250));
  await flush();
  assert.equal(f.$("hardware-details").hidden, false);
  assert.match(f.$("hardware-status").textContent, /Sollausgänge freigegeben/);
  assert.match(f.$("hardware-stations").textContent, /32768.*32/);
  f.advance(1);
  assertNoHardware(f);
  const late = deferred();
  await f.hardware(late.promise);
  f.advance(1000);
  late.resolve(dpReport(1001, 2000));
  await flush();
  assertNoHardware(f);
  await f.hardware({ ...dpReport(1002), active: false, stations: [] });
  assert.match(f.$("hardware-status").textContent, /keine Sollausgänge freigegeben/i);
  assert.match(f.$("hardware-stations").textContent, /Keine Stationen/);
  assert.deepEqual(f.posts(), []);
});

test("DP-Meldung: auch ohne Ablaufcallback prüft der nächste Zustandspoll beide Uhren", async () => {
  for (const move of [(f) => f.advance(101, false), (f) => f.setWallClock(WALL_START + 101)]) {
    const f = await fixture();
    await f.hardware({ ...dpReport(1000, 2900), stations: [] });
    assert.match(f.$("hardware-status").textContent, /Sollausgänge freigegeben/);
    assert.match(f.$("hardware-stations").textContent, /Keine Stationen/);
    move(f);
    f.startStatePoll(stateOf());
    assertNoHardware(f);
    await flush();
  }
});

test("DP-Meldung: gleiches Datum verlängert nichts, Widerspruch und Rücksprung neutralisieren", async () => {
  const f = await fixture();
  await f.hardware(dpReport(123, 2900));
  f.advance(90);
  await f.hardware(dpReport(123, 0));
  f.advance(10);
  assertNoHardware(f);
  await f.hardware(dpReport(123, 0));
  assertNoHardware(f);
  await f.hardware(dpReport(124));
  assert.equal(f.$("hardware-details").hidden, false);
  await f.hardware({ ...dpReport(124), active: false });
  assertNoHardware(f);
  await f.hardware(dpReport(124));
  assertNoHardware(f);
  await f.hardware(dpReport(125));
  await f.hardware(dpReport(124));
  assertNoHardware(f);
  await f.hardware(dpReport(126));
  assert.equal(f.$("hardware-details").hidden, false);
});

test("DP-Meldung: bei Verbindungsverlust und Seitenwechsel zählen alte GETs nicht", async () => {
  const f = await fixture();
  let time = 20;
  for (const transition of [
    () => f.window.dispatchEvent(new Event("offline")),
    () => { for (const hidden of [true, false]) {
      f.document.hidden = hidden;
      f.document.dispatchEvent(new Event("visibilitychange"));
    } },
    () => { f.window.dispatchEvent(new Event("pagehide")); f.window.dispatchEvent(new Event("pageshow")); },
  ]) {
    await f.hardware(dpReport(time++));
    assert.equal(f.$("hardware-details").hidden, false);
    const held = deferred();
    await f.hardware(held.promise);
    transition();
    assertNoHardware(f);
    held.resolve(dpReport(time++));
    await flush();
    assertNoHardware(f);
  }
});

test("DP-Meldung: unplausible Werte ergeben keine aktuelle Anzeige", async () => {
  const f = await fixture(), sample = dpReport(50), row = sample.stations[0];
  for (const patch of [{ age_ms: 3000 }, { age_ms: -1 }, { age_ms: 0.1 }, { age_ms: undefined },
    { timestamp: null }, { timestamp: Infinity }, { stations: [row, row] }, { stations: [{ ...row, address: 2 }] },
    { stations: [{ ...row, inputs: 65536 }] }, { stations: [{ ...row, online: 1 }] }, { stations: [{ ...row, outputs: -1 }] }]) {
    await f.hardware({ ...sample, ...patch });
    assertNoHardware(f);
  }
});

test("Runner-Entwurfsadapter liest auch bei frischem GET keine Prozesswerte", async () => {
  const state = stateOf();
  const { snapshot, $ } = await fixture(state);
  let reads = 0;
  for (const station of state.stations) {
    for (const key of ["inputs", "outputs"]) {
      const value = station[key];
      Object.defineProperty(station, key, { configurable: true, get() { reads++; return value; } });
    }
  }
  assert.deepEqual(structuredClone(snapshot.getDraft()), { project: BASE, error: null });
  assert.equal(reads, 0);
  assert.equal(snapshot.get().stations.length, 2);
  assert.ok(reads > 0, "Kontrolle: der normale Snapshot liest das beobachtete Abbild");
  edit($("addresses"), "2");
  assert.equal(snapshot.getDraft().project, null);
  assert.match(snapshot.getDraft().error, /Adressliste/);
});

test("Mapping-Snapshot prüft Entwurfsdaten und gibt Runtime-Daten nur für den exakten Entwurf frei", async () => {
  const f = await fixture();
  const { $, snapshot } = f;
  const observed = [];
  snapshot.subscribe(() => {
    const { project, mode } = snapshot.get();
    observed.push([project?.program, mode]);
  });
  const program = "S5.Q0 := NOT Start;";
  edit($("editor"), program);
  assert.deepEqual(observed.at(-1), [program, null]);
  assert.deepEqual(structuredClone(snapshot.get()), {
    project: { ...BASE, program }, error: null, ...NO_SNAPSHOT_OBSERVATION,
  });
  edit($("editor"), BASE.program);
  assert.deepEqual(observed.at(-1), [BASE.program, null]);
  await f.poll(stateOf());
  assert.deepEqual(observed.at(-1), [BASE.program, "STOP"]);
  edit($("addresses"), "6, 5");
  assert.equal(snapshot.get().stations, null);
  edit($("addresses"), "6, 2");
  assert.equal(snapshot.get().project, null);
  assert.match(snapshot.get().error, /Adressliste/);
  edit($("addresses"), "5, 6");
  assert.equal(snapshot.get().stations, null);
  await f.poll(stateOf());
  assert.equal(snapshot.get().stations.length, 2);
  const row = f.row(0);
  edit(row.bit, "1");
  assert.equal(snapshot.get().project.symbols[0].bit, 1);
  assert.equal(snapshot.get().mode, null);
  edit(row.name, "TRUE");
  assert.equal(snapshot.get().project, null);
  assert.match(snapshot.get().error, /reserviert/);
  edit(row.name, START.name);
  edit(row.bit, "0");
  assert.equal(snapshot.get().stations, null);
  await f.poll(stateOf());
  assert.equal(snapshot.get().stations.length, 2);
  row.remove.click();
  assert.equal(snapshot.get().project, null);
  assert.match(snapshot.get().error, /1 bis 256/);

  const addresses = Array.from({ length: 9 }, (_, i) => i + 5);
  const symbols = Array.from({ length: 257 }, (_, i) => ({
    name: `Signal_${i}`, address: addresses[Math.floor(i / 32)], port: i % 32 < 16 ? "I" : "Q", bit: i % 16,
  }));
  await f.importProject({ version: 2, addresses, symbols: symbols.slice(0, 256), program: "" });
  assert.equal(snapshot.get().project.symbols.length, 256);
  await f.importProject({ version: 2, addresses, symbols, program: "" });
  assert.equal($("symbol-rows").children.length, 257);
  assert.equal(snapshot.get().project, null);
  assert.match(snapshot.get().error, /1 bis 256/);
});

for (const [field, change] of [
  ["ST-Text", (f, changed) => edit(f.$("editor"), changed ? "S5.Q0 := NOT Start;" : BASE.program)],
  ["Symbol", (f, changed) => edit(f.row(0).bit, changed ? "1" : "0")],
]) {
  test(`Mapping-Snapshot ignoriert nach Rückkehr alte GETs: ${field}`, async () => {
    const f = await fixture();
    const { snapshot } = f;
    for (const beforeEdit of [true, false]) {
      const pending = deferred();
      const calls = f.calls.length;
      if (beforeEdit) f.startStatePoll(pending.promise);
      change(f, true);
      assert.equal(snapshot.get().stations, null);
      if (!beforeEdit) f.startStatePoll(pending.promise);
      change(f, false);
      assert.deepEqual(structuredClone(snapshot.get()), { project: BASE, error: null, ...NO_SNAPSHOT_OBSERVATION });
      pending.resolve(stateOf(BASE, { mode: "RUN", io: { 5: { outputs: 1 } } }));
      await flush();
      assert.equal(f.$("mode").textContent, "Modus: RUN");
      assert.equal(snapshot.get().stations, null);
      assert.equal(f.calls.length, calls + 1);
      await f.poll(stateOf(BASE, { io: { 5: { outputs: 8 } } }));
      assert.equal(snapshot.get().mode, "STOP");
      assert.equal(snapshot.get().stations[0].outputs, 8);
    }
  });
}

test("Mapping-Snapshot entwertet hängende GETs und zählt die Anfragedauer zur Frische", async () => {
  const f = await fixture();
  const { snapshot } = f;
  const modes = [];
  snapshot.subscribe(() => modes.push(snapshot.get().mode));
  f.advance(750);
  const slow = deferred();
  f.startStatePoll(slow.promise);
  f.advance(749);
  assert.equal(snapshot.get().mode, "STOP");
  f.advance(1, false); // Throttled timer cannot bypass the synchronous deadline check.
  assert.equal(snapshot.get().mode, null);
  assert.deepEqual(modes, []);
  f.advance(0);
  assert.deepEqual(modes, [null]);
  f.advance(700);
  slow.resolve(stateOf(BASE, { mode: "RUN" })); // 1450 ms of this GET's budget elapsed.
  await flush();
  assert.equal(snapshot.get().mode, "RUN");
  f.advance(49);
  assert.equal(snapshot.get().mode, "RUN");
  f.advance(1);
  assert.deepEqual(modes, [null, "RUN", null]);

  const late = deferred();
  f.startStatePoll(late.promise);
  f.advance(1501);
  late.resolve(stateOf());
  await flush();
  assert.equal(f.$("mode").textContent, "Modus: STOP");
  assert.equal(snapshot.get().stations, null);
  assert.deepEqual(modes, [null, "RUN", null, null]);
  await f.poll(stateOf());
  assert.equal(snapshot.get().mode, "STOP");
});

test("Mapping-Snapshot blendet Schreiben, Konflikt, Scanfehler und Offline aus", async () => {
  const f = await fixture();
  const { $, snapshot } = f;
  const modes = [];
  snapshot.subscribe(() => modes.push(snapshot.get().mode));
  const writing = deferred();
  f.reply("mode", () => writing.promise);
  $("run").click();
  assert.equal(modes.at(-1), null);
  assert.equal(snapshot.get().stations, null);
  await flush();
  writing.resolve(stateOf(BASE, { mode: "RUN" }));
  await flush();
  assert.equal(snapshot.get().mode, null); // POST is not a fresh GET confirmation.
  await f.poll(stateOf());
  assert.equal(snapshot.get().mode, "STOP");

  const changed = { ...BASE, program: "S5.Q0 := NOT Start;" };
  edit($("editor"), changed.program);
  await f.poll(stateOf(changed));
  assert.match($("draft").textContent, /Serverprojekt geändert/);
  assert.equal(snapshot.get().project.program, changed.program);
  assert.equal(modes.at(-1), null); // Even though the draft matches the new server project.
  $("discard").click();
  assert.equal(modes.at(-1), "STOP");
  await f.poll(stateOf(changed, { scanError: "Scan fehlgeschlagen." }));
  assert.equal(snapshot.get().stations, null);
  assert.equal(modes.at(-1), null);
  await f.poll(stateOf(changed));
  assert.equal(modes.at(-1), "STOP");
  await f.poll(new Error("Offline"));
  assert.equal(modes.at(-1), null);
  assert.deepEqual(structuredClone(snapshot.get()), { project: changed, error: null, ...NO_SNAPSHOT_OBSERVATION });
});

for (const beforeImport of [true, false]) {
  test(`Mapping-Snapshot sperrt den ST-Import und entwertet GETs von ${beforeImport ? "vor dem Import" : "während des Imports"}`, async () => {
    const f = await fixture();
    const { $, snapshot } = f;
    const observed = [];
    snapshot.subscribe(() => observed.push(structuredClone(snapshot.get())));
    const pending = deferred();
    const importing = deferred();
    const calls = f.calls.length;
    if (beforeImport) f.startStatePoll(pending.promise);
    const field = $("project-file");
    field.files = [{ text: () => importing.promise }];
    field.dispatchEvent(new Event("change"));
    const blocked = structuredClone(snapshot.get());
    assert.deepEqual(observed, [blocked]);
    assert.equal(blocked.project, null);
    assert.match(blocked.error, /ST-Projektdatei wird importiert/);
    assert.equal(blocked.stations, null);
    assert.equal(blocked.mode, null);
    if (!beforeImport) f.startStatePoll(pending.promise);
    importing.resolve(JSON.stringify({ version: 2, ...BASE }));
    await flush();
    const unconfirmed = { project: BASE, error: null, ...NO_SNAPSHOT_OBSERVATION };
    assert.deepEqual(observed.at(-1), unconfirmed);
    pending.resolve(stateOf(BASE, { mode: "RUN" }));
    await flush();
    assert.equal($("mode").textContent, "Modus: RUN");
    assert.deepEqual(observed.at(-1), unconfirmed);
    assert.equal(f.calls.length, calls + 1);
    await f.poll(stateOf());
    assert.equal(observed.at(-1).mode, "STOP");
  });
}

test("Mapping-Snapshot entwertet beim Verlassen und akzeptiert keine alten Seiten-GETs", async () => {
  const f = await fixture();
  const { document, window, snapshot } = f;
  const modes = [];
  snapshot.subscribe(() => modes.push(snapshot.get().mode));
  const pending = deferred();
  f.startStatePoll(pending.promise);
  window.dispatchEvent(new Event("pagehide"));
  assert.deepEqual(modes, [null]);
  assert.equal(snapshot.get().stations, null);
  window.dispatchEvent(new Event("pageshow"));
  pending.resolve(stateOf(BASE, { mode: "RUN" }));
  await flush();
  assert.equal(modes.at(-1), null);
  await f.poll(stateOf(BASE, { mode: "RUN" }));
  assert.equal(modes.at(-1), "RUN");

  document.hidden = true;
  document.dispatchEvent(new Event("visibilitychange"));
  assert.equal(modes.at(-1), null);
  await f.poll(stateOf());
  assert.equal(modes.at(-1), null);
  document.hidden = false;
  document.dispatchEvent(new Event("visibilitychange"));
  assert.equal(snapshot.get().mode, null);
  await f.poll(stateOf());
  assert.equal(modes.at(-1), "STOP");
});

test("ST-Snapshot: GET-Kennung und lokale Empfangszeit bleiben bis zur Frist unverändert", async () => {
  const stopped = stateOf(BASE, { runEpoch: RUN_EPOCH });
  const running = stateOf(BASE, { mode: "RUN", runEpoch: NEXT_RUN_EPOCH });
  const f = await fixture(stopped);
  const { $, snapshot } = f;
  const samples = [];
  snapshot.subscribe(() => samples.push(snapshot.get().readId));
  assert.deepEqual(samples, [], "Abonnieren ersetzt das initiale get() nicht");
  const check = (readId, receivedAt, mode, runEpoch) => {
    const current = snapshot.get();
    assert.deepEqual([current.readId, current.receivedAt, current.mode, current.runEpoch], [readId, receivedAt, mode, runEpoch]);
  };
  const initialCalls = f.calls.length;
  check(1, WALL_START, "STOP", RUN_EPOCH);
  f.advance(750);
  const pending = deferred();
  f.startStatePoll(pending.promise);
  f.advance(749);
  $("editor").dispatchEvent(new Event("input")); // Benachrichtigung ohne Projektänderung oder GET.
  check(1, WALL_START, "STOP", RUN_EPOCH);
  assert.deepEqual(samples, [1]);
  assert.equal(f.calls.length, initialCalls + 1);
  f.advance(1, false); // Die GET-Antwort kommt vor dem fälligen Ablauf-Timer.
  check(null, null, null, null);
  pending.resolve(running);
  await flush();
  assert.deepEqual(samples, [1, null, 2], "Auch ein verzögerter Timer lässt die Lücke sichtbar");
  check(2, WALL_START + 1500, "RUN", NEXT_RUN_EPOCH);
  f.advance(749);
  check(2, WALL_START + 1500, "RUN", NEXT_RUN_EPOCH);
  f.advance(1);
  check(null, null, null, null);
  assert.deepEqual(samples, [1, null, 2, null]);
  assert.equal(f.calls.length, initialCalls + 1);
  const late = deferred();
  f.startStatePoll(late.promise);
  f.advance(1500, false);
  late.resolve(stopped);
  await flush();
  check(null, null, null, null);
  assert.deepEqual(samples, [1, null, 2, null, null]);
  assert.deepEqual(f.posts(), []);
});

test("ST-Snapshot: nach Konfliktübernahme liefert erst ein neu gestarteter GET HMI-Metadaten", async () => {
  const changed = { ...BASE, program: "S5.Q0 := NOT Start;" };
  const server = stateOf(changed, { runEpoch: NEXT_RUN_EPOCH, io: { 5: { outputs: 8 } } });
  const f = await fixture(stateOf(BASE, { runEpoch: RUN_EPOCH }));
  const { $, snapshot } = f;
  const samples = [];
  snapshot.subscribe(() => samples.push(snapshot.get().readId));
  const stateGetCount = () => f.calls.filter(({ method, path }) => method === "GET" && path === "/api/state").length;
  const initialStateGets = stateGetCount();
  assert.equal(snapshot.get().readId, 1);

  edit($("editor"), changed.program);
  f.advance(100);
  await f.poll(server);
  assert.match($("draft").textContent, /Serverprojekt geändert/);
  assert.deepEqual(structuredClone(snapshot.get()), { project: changed, error: null, ...NO_SNAPSHOT_OBSERVATION });

  f.advance(100);
  const pending = deferred();
  f.startStatePoll(pending.promise);
  assert.equal(stateGetCount(), initialStateGets + 2);
  const callsBeforeDiscard = f.calls.length;
  $("discard").click();
  assert.doesNotMatch($("draft").textContent, /Serverprojekt geändert/);
  assert.deepEqual(structuredClone(snapshot.get()), { project: changed, error: null,
    stations: server.stations, mode: "STOP", readId: null, receivedAt: null, runEpoch: null, recipeToken: null });
  assert.equal(f.calls.length, callsBeforeDiscard, "Die Übernahme startet keine Anfrage");

  f.advance(100);
  const running = stateOf(changed, { mode: "RUN", runEpoch: NEXT_RUN_EPOCH, io: { 5: { outputs: 16 } } });
  pending.resolve(running);
  await flush();
  assert.equal($("mode").dataset.mode, "RUN", "Der Host nimmt den alten GET weiterhin an");
  assert.deepEqual(samples, [null, null, null, null]);
  const { readId, receivedAt, runEpoch } = snapshot.get();
  assert.deepEqual([readId, receivedAt, runEpoch], [null, null, null]);

  f.advance(100);
  await f.poll(running);
  assert.deepEqual(samples, [null, null, null, null, 4]);
  assert.deepEqual(structuredClone(snapshot.get()), { project: changed, error: null, stations: running.stations,
    mode: "RUN", readId: 4, receivedAt: WALL_START + 400, runEpoch: NEXT_RUN_EPOCH, recipeToken: null });
  assert.equal(stateGetCount(), initialStateGets + 3);
  assert.deepEqual(f.posts(), []);
});

test("ST-Snapshot: nur vollständige UInt16-Abbilder und gültige Zeitdaten; Legacy ohne Epoch bleibt lesbar", async () => {
  const stopped = stateOf(BASE, { runEpoch: RUN_EPOCH });
  const f = await fixture(stopped);
  const { snapshot } = f;
  const noObservation = { project: BASE, error: null, ...NO_SNAPSHOT_OBSERVATION };
  const goodImage = stateOf(BASE, { mode: "RUN", runEpoch: NEXT_RUN_EPOCH,
    io: { 5: { inputs: 0, outputs: 0xffff }, 6: { inputs: 0xffff, outputs: 0 } } });
  const checkNoObservation = () => assert.deepEqual(structuredClone(snapshot.get()), noObservation);
  for (const bad of [
    ...[-1, 0x10000, 1.5, "1", undefined].flatMap((mask) => [
      stateOf(BASE, { runEpoch: RUN_EPOCH, io: { 6: { inputs: mask } } }),
      stateOf(BASE, { runEpoch: RUN_EPOCH, io: { 6: { outputs: mask } } }),
    ]),
    { ...stopped, stations: [...stopped.stations, stopped.stations[0]] },
    { ...stopped, run_epoch: RUN_EPOCH.toUpperCase() },
    { ...stopped, run_epoch: `${RUN_EPOCH.slice(1)}\n` },
    { ...stopped, run_epoch: null },
    { ...stopped, scan_error: "" },
  ]) {
    await f.poll(bad);
    checkNoObservation();
    await f.poll(stopped);
    assert.equal(snapshot.get().runEpoch, RUN_EPOCH, "Ein gültiger GET bestätigt wieder");
  }
  // Ein lokaler Entwurf verhindert, dass die geänderte Stationsliste als Projekt übernommen wird.
  const program = `${BASE.program} (* lokal *)`;
  edit(f.$("editor"), program);
  await f.poll({ ...stopped, stations: stopped.stations.slice(0, 1) });
  assert.deepEqual(structuredClone(snapshot.get()), { ...noObservation, project: { ...BASE, program } });
  edit(f.$("editor"), BASE.program);
  checkNoObservation();
  for (const invalid of [-1, 1.5, Number.MAX_SAFE_INTEGER + 1, NaN]) {
    f.setWallClock(invalid);
    await f.poll(stopped);
    checkNoObservation();
  }
  f.setWallClock(100);
  await f.poll(goodImage);
  const first = snapshot.get();
  assert.deepEqual(structuredClone(first.stations), goodImage.stations);
  assert.equal(first.receivedAt, 100);
  assert.equal(first.runEpoch, NEXT_RUN_EPOCH);
  await f.poll(new Error("Offline-Fixture"));
  checkNoObservation();
  f.setWallClock(0);
  await f.poll(goodImage);
  const second = snapshot.get();
  assert.equal(second.readId, first.readId + 2, "Der fehlgeschlagene GET hinterlässt eine Lücke");
  assert.equal(second.receivedAt, 0, "Die empfangene Wandzeit bleibt auch bei Rücksprung unverfälscht");
  assert.equal(second.runEpoch, NEXT_RUN_EPOCH);
  await f.poll(stateOf());
  const legacy = snapshot.get();
  assert.equal(legacy.readId, second.readId + 1);
  assert.equal(legacy.receivedAt, 0);
  assert.equal(legacy.runEpoch, null);
  assert.equal(legacy.mode, "STOP");
  assert.deepEqual(structuredClone(legacy.stations), stopped.stations);
});

test("ST-Snapshot: Offline, pagehide und hidden sperren laufende GETs; nur ein späterer GET bestätigt", async (t) => {
  for (const [name, lose, restore] of [
    ["offline", ({ window }) => { window.navigator.onLine = false; window.dispatchEvent(new Event("offline")); }, () => {}],
    ["pagehide", ({ window }) => window.dispatchEvent(new Event("pagehide")), ({ window }) => window.dispatchEvent(new Event("pageshow"))],
    ["hidden", ({ document }) => { document.hidden = true; document.dispatchEvent(new Event("visibilitychange")); },
      ({ document }) => { document.hidden = false; document.dispatchEvent(new Event("visibilitychange")); }],
  ]) {
    await t.test(name, async () => {
      const stopped = stateOf(BASE, { runEpoch: RUN_EPOCH });
      const late = stateOf(BASE, { mode: "RUN", runEpoch: NEXT_RUN_EPOCH });
      const f = await fixture(stopped);
      const { snapshot } = f;
      const samples = [];
      snapshot.subscribe(() => samples.push(snapshot.get().readId));
      const pending = deferred();
      const initialCalls = f.calls.length;
      f.startStatePoll(pending.promise);
      assert.equal(snapshot.get().readId, 1);
      const noObservation = { project: BASE, error: null, ...NO_SNAPSHOT_OBSERVATION };
      lose(f);
      assert.deepEqual(structuredClone(snapshot.get()), noObservation);
      assert.deepEqual(samples, [null]);
      restore(f);
      assert.deepEqual(structuredClone(snapshot.get()), noObservation);
      pending.resolve(late);
      await flush();
      assert.equal(f.$("mode").dataset.mode, "RUN", "Der normale Host nimmt den Zustand weiterhin an");
      assert.deepEqual(structuredClone(snapshot.get()), noObservation);
      assert.deepEqual(samples, [null, null]);
      assert.equal(f.calls.length, initialCalls + 1, "Weder Ereignisse noch get() starten einen Request");
      await f.poll(stopped);
      assert.deepEqual(samples, [null, null, 3]);
      assert.equal(snapshot.get().runEpoch, RUN_EPOCH);
      assert.deepEqual(f.posts(), []);
    });
  }
});

test("ST-Snapshot: Schreiben unterdrückt den bereits laufenden GET und POST bestätigt keine Beobachtung", async (t) => {
  const changed = { ...BASE, program: "S5.Q0 := NOT Start;" };
  for (const [button, path, finalProject, mode, post] of [
    ["run", "mode", BASE, "RUN", runPost(BASE, RUN_EPOCH)],
    ["save", "project", changed, "STOP", { path: "/api/project", payload: { ...changed, expected: BASE } }],
  ]) {
    await t.test(button, async () => {
      const stopped = stateOf(BASE, { runEpoch: RUN_EPOCH });
      const next = stateOf(finalProject, { mode, runEpoch: NEXT_RUN_EPOCH });
      const f = await fixture(stopped);
      const { $, snapshot } = f;
      if (button === "save") edit($("editor"), changed.program);
      const pendingGET = deferred();
      const pendingPOST = deferred();
      f.startStatePoll(pendingGET.promise);
      f.reply(path, () => pendingPOST.promise);
      const samples = [];
      snapshot.subscribe(() => samples.push(snapshot.get().readId));
      $(button).click();
      const noObservation = { project: finalProject, error: null, ...NO_SNAPSHOT_OBSERVATION };
      assert.deepEqual(structuredClone(snapshot.get()), noObservation);
      assert.deepEqual(f.posts(), []);
      pendingGET.resolve(stopped);
      await flush();
      assert.deepEqual(f.posts(), [post]);
      pendingPOST.resolve(next);
      await flush();
      assert.deepEqual(structuredClone(snapshot.get()), noObservation);
      assert.ok(samples.length > 0 && samples.every((readId) => readId === null));
      await f.poll(next);
      assert.equal(samples.at(-1), 3);
      assert.equal(snapshot.get().runEpoch, NEXT_RUN_EPOCH);
      assert.equal(snapshot.get().mode, mode);
      assert.deepEqual(f.posts(), [post]);
    });
  }
});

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

test("ST: RUN sendet mit und ohne Epoche das vollständige Projekt; STOP bleibt bedingungslos", async () => {
  const legacy = { addresses: [5], program: "S5.Q0 := S5.I0;" };
  for (const project of [BASE, legacy]) {
    for (const runEpoch of [undefined, RUN_EPOCH]) {
      const f = await fixture(stateOf(project, { runEpoch }));
      f.reply("mode", ({ mode }) => stateOf(project, {
        mode, runEpoch: runEpoch && mode === "STOP" ? NEXT_RUN_EPOCH : runEpoch,
      }));
      f.$("run").click();
      await flush();
      assert.equal(f.$("mode").dataset.mode, "RUN");
      f.$("stop").click();
      await flush();
      assert.equal(f.$("mode").dataset.mode, "STOP");
      assert.deepEqual(f.posts(), [runPost({ ...project, symbols: project.symbols ?? [] }, runEpoch), stopPost]);
    }
  }
});

test("Online angefordertes STOP wartet auf den GET und wird auch nach dessen Fehlschlag gesendet", async () => {
  const f = await fixture(stateOf(BASE, { mode: "RUN" }));
  const { $ } = f;
  const pending = deferred();
  const response = deferred();
  f.reply("mode", () => response.promise);
  const polling = f.poll(pending.promise);

  assert.equal($("stop").disabled, false);
  $("stop").click();
  await polling;
  assert.deepEqual(f.posts(), []);

  const failure = new Error("Offline-Fixture");
  f.setState(failure);
  pending.reject(failure);
  await flush();
  assert.match($("connection").textContent, /Zustand nicht aktuell/);
  assert.deepEqual(f.posts(), [{ path: "/api/mode", payload: { mode: "STOP" } }]);

  response.resolve(stateOf());
  await flush();
  assert.equal($("connection").textContent, "Simulator verbunden");
  assert.equal($("mode").dataset.mode, "STOP");
});

for (const [action, control, feedback] of [
  ["RUN", (f) => f.$("run"), /Start abgebrochen/],
  ["Speichern", (f) => {
    edit(f.$("editor"), "S5.Q0 := NOT Start;");
    return f.$("save");
  }, /Speichern abgebrochen/],
  ["Eingang ändern", (f) => f.$("station-cards").children[0].children[3].children[0].children[0],
    /Änderung abgebrochen/],
]) {
  test(`${action} bleibt nach einem fehlgeschlagenen GET gesperrt`, async () => {
    const f = await fixture(stateOf(BASE, { runEpoch: RUN_EPOCH }));
    const button = control(f);
    const pending = deferred();
    const polling = f.poll(pending.promise);
    assert.equal(button.disabled, false);
    button.click();
    await polling;
    assert.deepEqual(f.posts(), []);

    const failure = new Error("Offline-Fixture");
    f.setState(failure);
    pending.reject(failure);
    await flush();
    assert.deepEqual(f.posts(), []);
    assert.match(f.$("feedback").textContent, feedback);
  });
}

const stationCard = (f, address) => f.$("station-cards").querySelector(`#station-${address}`);
const stationWords = (f, address) => stationCard(f, address).querySelector(".station-words").children
  .map(({ children: [, value] }) => value.textContent);

test("E/A-Monitor: abgelaufene Wörter, Bits und Symbole verschwinden auch während eines GET", async () => {
  const image = stateOf(BASE, { mode: "RUN", runEpoch: RUN_EPOCH, io: { 5: { inputs: 1, outputs: 1 } } });
  const f = await fixture(image);
  const card = stationCard(f, 5), button = card.querySelector("button"), output = card.querySelector("span");
  const check = (fresh) => {
    assert.deepEqual(stationWords(f, 5), fresh ? ["1", "1"] : ["—", "—"]);
    assert.equal(button.getAttribute("aria-pressed"), fresh ? "true" : null);
    assert.equal(button.disabled, !fresh);
    assert.equal(output.dataset.active, fresh ? "true" : undefined);
    assert.equal(f.row(0).value.textContent, fresh ? "TRUE" : "—");
    assert.equal(f.$("stop").disabled, false);
  };
  check(true);
  f.advance(750);
  const pending = deferred();
  f.startStatePoll(pending.promise);
  f.advance(749);
  check(true);
  f.advance(1);
  check(false);
  pending.resolve(image);
  await flush();
  check(true); // Während dieses GET ist die Vorgängerprobe abgelaufen.
  f.advance(750);
  check(false);
  const late = deferred();
  f.startStatePoll(late.promise);
  f.advance(1500, false);
  late.resolve(image);
  await flush();
  check(false);
  await f.poll(image);
  check(true);
  f.window.dispatchEvent(new Event("offline"));
  check(false);
  button.dispatchEvent(new Event("click"));
  await flush();
  assert.deepEqual(f.posts(), []);
});

test("E/A-Monitor: Klick nach Uhrwechsel, verspätetem Timer oder ungültigem IW bleibt wirkungslos", async () => {
  const image = stateOf(BASE, { runEpoch: RUN_EPOCH });
  for (const move of [f => f.advance(1500, false), f => f.setWallClock(WALL_START + 1500),
    f => f.setWallClock(WALL_START - 1)]) {
    const f = await fixture(image);
    const input = stationCard(f, 5).querySelector("button");
    move(f);
    input.click();
    await flush();
    assert.deepEqual(stationWords(f, 5), ["—", "—"]);
    assert.equal(input.disabled, true);
    assert.deepEqual(f.posts(), []);
  }
  const f = await fixture(stateOf());
  const input = stationCard(f, 5).querySelector("button");
  assert.equal(input.disabled, true); // Ohne Laufkennung nur lesen.
  assert.deepEqual(stationWords(f, 5), ["0", "0"]);
  await f.poll(stateOf(BASE, { runEpoch: RUN_EPOCH, io: { 5: { inputs: -1, outputs: 65536 } } }));
  assert.deepEqual(stationWords(f, 5), ["—", "—"]);
  assert.equal(input.disabled, true);
  assert.equal(input.getAttribute("aria-pressed"), null);
  assert.equal(f.row(0).value.textContent, "—");
  input.dispatchEvent(new Event("click"));
  await flush();
  assert.deepEqual(f.posts(), []);
});

test("E/A-Monitor: verdeckte Seite und Offline-Ereignis entwerten ausstehende Bestätigungen", async () => {
  const image = stateOf(BASE, { runEpoch: RUN_EPOCH });
  for (const reason of ["offline", "pagehide", "hidden"]) {
    const f = await fixture(image);
    const late = deferred();
    f.startStatePoll(late.promise);
    if (reason === "hidden") {
      f.document.hidden = true;
      f.document.dispatchEvent(new Event("visibilitychange"));
      f.document.hidden = false;
      f.document.dispatchEvent(new Event("visibilitychange"));
    } else {
      f.window.dispatchEvent(new Event(reason));
      if (reason === "pagehide") f.window.dispatchEvent(new Event("pageshow"));
    }
    assert.deepEqual(stationWords(f, 5), ["—", "—"]);
    late.resolve(image);
    await flush();
    assert.deepEqual(stationWords(f, 5), ["—", "—"]);
    await f.poll(image);
    assert.deepEqual(stationWords(f, 5), ["0", "0"]);
  }
});

test("E/A-Monitor: vorgemerkter Eingabeklick gehört zum angezeigten Stand und Wort", async () => {
  const image = stateOf(BASE, { runEpoch: RUN_EPOCH });
  for (const [next, delay] of [
    [{ ...image, program: "S5.Q0 := FALSE;" }, 0],
    [{ ...image, run_epoch: NEXT_RUN_EPOCH }, 0],
    [{ ...image, mode: "RUN" }, 0],
    [stateOf(BASE, { runEpoch: RUN_EPOCH, io: { 5: { inputs: 32768 } } }), 0],
    [image, 1500],
  ]) {
    const f = await fixture(image);
    f.advance(500);
    const pending = deferred();
    f.startStatePoll(pending.promise);
    stationCard(f, 5).querySelector("button").click();
    f.advance(Math.max(0, delay - 500), false);
    pending.resolve(next);
    await flush();
    assert.deepEqual(f.posts(), []);
    assert.match(f.$("feedback").textContent, /Änderung abgebrochen/);
  }
});

test("E/A-Monitor: Druck und Loslassen dürfen nicht zwei verschiedene Wörter verwenden", async () => {
  const image = stateOf(BASE, { runEpoch: RUN_EPOCH });
  for (const press of [new Event("pointerdown"), Object.assign(new Event("keydown"), { key: " " })]) {
    const f = await fixture(image);
    const input = stationCard(f, 5).querySelector("button");
    input.dispatchEvent(press);
    await f.poll(stateOf(BASE, { runEpoch: RUN_EPOCH, io: { 5: { inputs: 1 } } }));
    input.click();
    await flush();
    assert.deepEqual(f.posts(), []);
    assert.match(f.$("feedback").textContent, /Änderung abgebrochen/);
    assert.equal(input.textContent, "I0: 1");
    f.reply("input", () => image);
    input.dispatchEvent(press);
    await f.poll(stateOf(BASE, { runEpoch: RUN_EPOCH, io: { 5: { inputs: 1, outputs: 1 } } }));
    input.click();
    await flush();
    assert.deepEqual(f.posts(), [{ path: "/api/input", payload: { address: 5, bit: 0, value: false,
      if_current: { run_epoch: RUN_EPOCH, mode: "STOP", inputs: 1 } } }]);
  }
});

test("E/A-Monitor: Verfall beim Vorbereiten des POST verhindert noch den Versand", async () => {
  const f = await fixture(stateOf(BASE, { runEpoch: RUN_EPOCH }));
  f.advance(1499);
  f.window.prepareFetch = () => f.advance(1, false);
  stationCard(f, 5).querySelector("button").click();
  await flush();
  assert.deepEqual(f.posts(), []);
  assert.match(f.$("feedback").textContent, /Änderung abgebrochen/);
  assert.deepEqual(stationWords(f, 5), ["—", "—"]);
  assert.equal(f.$("stop").disabled, false);
});

test("E/A-Monitor: entfernte Karte bleibt gesperrt, spätes POST bestätigt keine Werte", async () => {
  const image = stateOf(BASE, { runEpoch: RUN_EPOCH });
  const f = await fixture(image);
  const old = stationCard(f, 5).querySelector("button");
  await f.poll(stateOf({ program: "", addresses: [6] }, { runEpoch: NEXT_RUN_EPOCH }));
  await f.poll({ ...image, run_epoch: THIRD_RUN_EPOCH });
  old.dispatchEvent(new Event("click"));
  await flush();
  assert.deepEqual(f.posts(), []);
  const pending = deferred();
  f.reply("input", () => pending.promise);
  stationCard(f, 5).querySelector("button").click();
  await flush();
  assert.deepEqual(f.posts(), [{ path: "/api/input", payload: { address: 5, bit: 0, value: true,
    if_current: { run_epoch: THIRD_RUN_EPOCH, mode: "STOP", inputs: 0 } } }]);
  f.advance(1500);
  pending.resolve(stateOf(BASE, { runEpoch: THIRD_RUN_EPOCH, io: { 5: { inputs: 1 } } }));
  await flush();
  assert.deepEqual(stationWords(f, 5), ["—", "—"]);
  assert.equal(f.$("stop").disabled, false);
});

test("Stationsmonitor zeigt uint16-Wörter und erhält die bestehenden Bits", async () => {
  const running = (io) => stateOf(SCALE_PROJECT, { mode: "RUN", io });
  const f = await fixture(running({ 5: { inputs: 65535, outputs: 32768 }, 6: { outputs: 65535 } }));
  const card = stationCard(f, 5);
  assert.deepEqual(card.querySelector(".station-words").children.map(({ children: [label] }) => label.textContent),
    ["Simuliertes Eingangswort (IW)", "Simuliertes Sollausgangswort (QW)"]);
  assert.deepEqual(stationWords(f, 5), ["65535", "32768"]);
  assert.deepEqual(stationWords(f, 6), ["0", "65535"]);
  const [, , , inputs, , outputs] = card.children;
  assert.equal(inputs.children.length, 16);
  assert.equal(outputs.children.length, 16);
  for (const [list, low, high] of [[inputs, "I0: 1", "I15: 1"], [outputs, "Q0: 0", "Q15: 1"]]) {
    assert.equal(list.children[0].textContent, low);
    assert.equal(list.children[15].textContent, high);
  }
  await f.poll(running({ 5: { inputs: -1, outputs: 65536 }, 6: { inputs: 32768, outputs: -1 } }));
  assert.deepEqual(stationWords(f, 5), ["—", "—"]);
  assert.deepEqual(stationWords(f, 6), ["32768", "—"]);
  await f.poll(running({ 5: { inputs: 1.5 } }));
  assert.match(f.$("connection").textContent, /Ungültige Zustandsantwort/);
  assert.deepEqual(stationWords(f, 6), ["—", "—"]);
  await f.poll(running({ 5: { inputs: 1000 }, 6: { outputs: 10000 } }));
  assert.deepEqual(stationWords(f, 5), ["1000", "0"]);
  assert.deepEqual(stationWords(f, 6), ["0", "10000"]);
  await f.poll(new Error("Offline-Fixture"));
  assert.deepEqual(stationWords(f, 5), ["—", "—"]);
  assert.deepEqual(stationWords(f, 6), ["—", "—"]);
  assert.deepEqual(f.posts(), []);
});

test("Rezeptmonitor sperrt Stationswörter sowie Skalier- und Reglerwerte bis zum bestätigenden GET", async () => {
  const stopped = (inputs, runEpoch, recipe_token) => ({
    ...stateOf(PID_PROJECT, { runEpoch, io: { 5: { inputs } }, locals: { ...scaleLocals(), ...pidLocals() } }), recipe_token,
  });
  const before = stopped(32768, RUN_EPOCH, "a".repeat(32));
  const f = await fixture(before);
  const status = f.$("station-observation-status");
  const input = stationCard(f, 5).querySelector("button");
  assert.deepEqual(stationWords(f, 5), ["32768", "0"]);
  assert.equal(f.$("local-observation").hidden, false);
  const answer = deferred();
  f.reply("recipe", () => answer.promise);
  const payload = { expected: PID_PROJECT, run_epoch: RUN_EPOCH, recipe_token: before.recipe_token,
    inputs: before.stations.map(({ address, inputs }) => ({ address, inputs })), values: [{ name: "Start", value: true }] };
  const completion = f.window.SentinelRecipeBridge.apply(payload);
  await flush();
  const checkBlocked = () => {
    for (const address of PID_PROJECT.addresses) assert.deepEqual(stationWords(f, address), ["—", "—"]);
    assert.equal(f.$("local-observation").hidden, true);
    assert.deepEqual(f.localRows(), []);
    assert.equal(input.disabled, true);
  };
  assert.match(status.textContent, /Rezeptübernahme angefragt/);
  checkBlocked();
  const applied = stopped(32769, NEXT_RUN_EPOCH, "b".repeat(32));
  answer.resolve(applied);
  assert.equal(await completion, true);
  assert.match(status.textContent, /Serverantwort zur Rezeptübernahme/);
  checkBlocked();
  assert.equal(f.calls.filter(({ path }) => path === "/api/state").length, 1);
  await f.poll(before);
  checkBlocked();
  const late = deferred();
  f.startStatePoll(late.promise);
  f.advance(1500);
  late.resolve(applied);
  await flush();
  checkBlocked();
  await f.poll(stopped(65535, NEXT_RUN_EPOCH, "c".repeat(32)));
  assert.equal(status.textContent, "");
  assert.deepEqual(stationWords(f, 5), ["65535", "0"]);
  assert.equal(input.disabled, false);
  assert.deepEqual(f.localRows(), [
    ["MESSUNG.RAW", "0 · Simulator-Rohwert"], ["MESSUNG.VALID", "FALSE"], ["MESSUNG.VALUE", "0 · Simulator-Skalenwert"],
    ...resetPIDRows,
  ]);
  assert.deepEqual(f.posts(), [{ path: "/api/recipe", payload }]);
});

test("Scanfehler in STOP: Live-Meldung, keine alten E/A bei Timeout, Neustart nur per RUN", async () => {
  const html = readFileSync(join(__dirname, "../..", "web", "index.html"), "utf8");
  assert.match(html, /<p\b[^>]*id="scan-error"[^>]*role="alert"/);
  assert.match(html, /<button\b[^>]*id="run"[^>]*aria-describedby="scan-error"/);

  const io = { 5: { inputs: 1, outputs: 1 } };
  const running = stateOf(BASE, { mode: "RUN", io });
  const scanError = "ST-Laufzeitfehler bei <S5.Q0>.";
  const stopped = stateOf(BASE, { scanError, io: { 5: { inputs: 1 } } });
  const f = await fixture(running);
  const { $ } = f;
  const [, status, , inputs, , outputs] = $("station-cards").children[0].children;
  const [input] = inputs.children[0].children;
  const [output] = outputs.children[0].children;
  assert.equal(output.textContent, "Q0: 1");

  await f.poll(stopped);
  assert.equal($("mode").dataset.mode, "STOP");
  assert.equal($("connection").textContent, "Simulator verbunden");
  assert.match($("scan-error").textContent, /Simulator in STOP/);
  assert.ok($("scan-error").textContent.includes(scanError));
  assert.match($("scan-error").textContent, /nur mit RUN/);
  assert.equal($("run").disabled, false);
  assert.equal($("stop").disabled, true);
  assert.equal(output.textContent, "Q0: 0");

  await f.poll(Object.assign(new Error(), { name: "TimeoutError" }));
  assert.match($("connection").textContent, /Zustand nicht aktuell: Zeitüberschreitung/);
  assert.match($("scan-error").textContent, /Zuletzt gemeldeter Scanfehler/);
  assert.equal($("mode").dataset.mode, undefined);
  assert.equal($("run").disabled, true);
  assert.equal(input.disabled, true);
  assert.match(status.textContent, /E\/A-Werte nicht verfügbar/);
  assert.deepEqual([input.textContent, output.textContent, f.row(0).value.textContent], ["I0: —", "Q0: —", "—"]);
  assert.equal(input.getAttribute("aria-pressed"), null);
  assert.equal(output.dataset.active, undefined);
  $("run").click();
  input.click();

  await f.poll(stopped);
  await f.poll(stopped);
  assert.equal($("connection").textContent, "Simulator verbunden");
  assert.ok($("scan-error").textContent.includes(scanError));
  assert.deepEqual([input.textContent, output.textContent, f.row(0).value.textContent], ["I0: 1", "Q0: 0", "TRUE"]);
  assert.deepEqual(f.posts(), []);

  f.reply("mode", () => stopped); // Auch die RUN-Antwort kann schon einen Fehler melden.
  $("run").click();
  await flush();
  assert.ok($("scan-error").textContent.includes(scanError));
  assert.match($("feedback").textContent, /RUN fehlgeschlagen/);
  await f.poll(stopped);
  const run = { path: "/api/mode", payload: { mode: "RUN", expected: BASE } };
  assert.deepEqual(f.posts(), [run]);

  f.reply("mode", () => running);
  $("run").click();
  await flush();
  assert.deepEqual(f.posts(), [run, run]);
  assert.equal($("mode").dataset.mode, "RUN");
  assert.equal($("scan-error").textContent, "");
});

test("Scanfehler bleibt beim Bearbeiten sichtbar und endet erst mit bestätigtem Projektwechsel", async () => {
  const f = await fixture(stateOf(BASE, { scanError: "Scan fehlgeschlagen." }));
  const { $ } = f;
  const project = { ...BASE, program: "S5.Q0 := NOT Start;" };
  const saved = deferred();
  f.reply("project", () => saved.promise);
  edit($("editor"), project.program);
  assert.equal($("run").disabled, true);
  assert.match($("scan-error").textContent, /Scan fehlgeschlagen/);
  $("save").click();
  await flush();
  assert.match($("scan-error").textContent, /Scan fehlgeschlagen/);
  saved.resolve(stateOf(project));
  await flush();
  assert.equal($("mode").dataset.mode, "STOP");
  assert.equal($("scan-error").textContent, "");
  assert.equal($("run").disabled, false);
  assert.deepEqual(f.posts(), [{ path: "/api/project", payload: { ...project, expected: BASE } }]);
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

function localSample(seq, locals = { M: true }, age = 0, project = LOCAL_PROJECT, runEpoch = RUN_EPOCH) {
  return { ...stateOf(project, { mode: "RUN", locals, runEpoch }), local_scan: { scan_seq: seq, age_ms: age } };
}

test("ST-Scan: Alter plus GET-Laufzeit, keine Verlängerung durch gleiche Sequenz", async () => {
  const f = await fixture(localSample(7, {M: true}, 1400));
  assert.match(f.$("local-status").textContent, /Scan #7/);
  f.advance(80);
  await f.poll(localSample(7));
  f.advance(19);
  assert.deepEqual(f.localRows(), [["M", "TRUE"]]);
  f.advance(1);
  assert.deepEqual(f.localRows(), []);
  await f.poll(localSample(7));
  assert.deepEqual(f.localRows(), []);
  const late = deferred();
  f.startStatePoll(late.promise);
  f.advance(1);
  late.resolve(localSample(8, {M: false}, 1499));
  await flush();
  assert.deepEqual(f.localRows(), []);
  await f.poll(localSample(9));
  f.advance(1500, false);
  const waiting = deferred();
  f.startStatePoll(waiting.promise);
  assert.deepEqual(f.localRows(), []);
  waiting.resolve(localSample(10, {M: false}));
  await flush();
  assert.deepEqual(f.localRows(), [["M", "FALSE"]]);
  assert.match(f.$("local-status").textContent, /Scan #10/);
});

test("ST-Scan: Ablauf während Tabellenaufbau neutralisiert noch vor dem nächsten Timer", async () => {
  const f = await fixture(stateOf(LOCAL_PROJECT, {runEpoch: RUN_EPOCH}));
  const rows = f.$("local-rows"), replace = rows.replaceChildren.bind(rows);
  rows.replaceChildren = (...next) => {
    if (next.length) f.advance(1, false);
    replace(...next);
  };
  await f.poll(localSample(3, {M: true}, 1499));
  assert.deepEqual(f.localRows(), []);
  assert.match(f.$("local-status").textContent, /Keine aktuellen/);
  await f.poll(localSample(4, {M: false}, 1498));
  assert.deepEqual(f.localRows(), [["M", "FALSE"]]);
  f.advance(1);
  assert.deepEqual(f.localRows(), []);
});

test("ST-Scan: widersprüchliche lokale Werte oder Q sperren die Sequenz, aber nicht ein geändertes I", async () => {
  const f = await fixture(localSample(8));
  const input = localSample(8);
  input.stations[0].inputs = 1;
  await f.poll(input);
  assert.deepEqual(f.localRows(), [["M", "TRUE"]]);
  await f.poll(localSample(7));
  assert.deepEqual(f.localRows(), []);
  await f.poll(localSample(8, {M: false}));
  assert.deepEqual(f.localRows(), []);
  await f.poll(localSample(8));
  assert.deepEqual(f.localRows(), []);
  const output = localSample(9);
  await f.poll(output);
  assert.deepEqual(f.localRows(), [["M", "TRUE"]]);
  output.stations[0].outputs = 2;
  await f.poll(output);
  assert.deepEqual(f.localRows(), []);
  await f.poll(localSample(9));
  assert.deepEqual(f.localRows(), []);
  await f.poll(localSample(10));
  assert.match(f.$("local-status").textContent, /Scan #10/);
});

test("ST-Scan: STOP-Werte bleiben getrennt von RUN vor erstem Scan und veralteten Epochen", async () => {
  const f = await fixture(localSample(8));
  const stopped = stateOf(LOCAL_PROJECT, {locals: {M: true}, scanError: "Prüffehler", runEpoch: NEXT_RUN_EPOCH});
  await f.poll(stopped);
  assert.match(f.$("local-status").textContent, /^STOP .*kein aktiver Scan/);
  assert.deepEqual(f.localRows(), [["M", "TRUE"]]);
  f.advance(1500);
  assert.deepEqual(f.localRows(), []);
  const restart = localSample(9, {M: false}, 0, LOCAL_PROJECT, NEXT_RUN_EPOCH);
  const before = {...restart};
  delete before.local_scan;
  await f.poll(before);
  assert.deepEqual(f.localRows(), []);
  await f.poll(restart);
  assert.deepEqual(f.localRows(), [["M", "FALSE"]]);
  await f.poll(localSample(10));
  await f.poll(localSample(11));
  assert.deepEqual(f.localRows(), []);
  assert.equal(f.$("stop").disabled, false);
});

test("ST-Scan: STOP ohne neue Epoche lässt den vorherigen Lauf nicht wieder aufleben", async () => {
  for (const runEpoch of [undefined, RUN_EPOCH]) {
    const f = await fixture(localSample(8));
    await f.poll(stateOf(LOCAL_PROJECT, {locals: {M: false}, runEpoch}));
    assert.doesNotMatch(f.$("local-status").textContent, /Scan #/);
    for (const seq of [8, 8, 9]) {
      await f.poll(localSample(seq));
      assert.deepEqual(f.localRows(), []);
    }
    const next = localSample(1, {M: false}, 0, LOCAL_PROJECT, NEXT_RUN_EPOCH);
    await f.poll(next);
    await f.poll(next);
    assert.deepEqual(f.localRows(), [["M", "FALSE"]]);
  }
});

test("ST-Scan: fehlende oder beschädigte Scanbindung zeigt keine RUN-Werte", async () => {
  const f = await fixture(localSample(1));
  for (const local_scan of [null, {}, {scan_seq: 0, age_ms: 0}, {scan_seq: 1.5, age_ms: 0},
    {scan_seq: 3, age_ms: -1}, {scan_seq: 4, age_ms: 1.5}, {scan_seq: 5, age_ms: 0, extra: 1}]) {
    await f.poll({...localSample(2), local_scan});
    assert.deepEqual(f.localRows(), []);
  }
  await f.poll(stateOf(LOCAL_PROJECT, {mode: "RUN", locals: {M: true}}));
  assert.deepEqual(f.localRows(), []);
  assert.equal(f.$("stop").disabled, false);
  assert.deepEqual(f.posts(), []);
});

test("ST-Scan: Offline-Signal, veraltete Antwort, versteckter Tab, Uhrsprung und Schreibantwort", async () => {
  const f = await fixture(localSample(1));
  const late = deferred();
  f.startStatePoll(late.promise);
  f.window.dispatchEvent(new Event("offline"));
  assert.deepEqual(f.localRows(), []);
  late.resolve(localSample(2));
  await flush();
  assert.deepEqual(f.localRows(), []);
  await f.poll(localSample(3));
  assert.deepEqual(f.localRows(), [["M", "TRUE"]]);
  f.document.hidden = true;
  f.document.dispatchEvent(new Event("visibilitychange"));
  assert.deepEqual(f.localRows(), []);
  f.document.hidden = false;
  f.document.dispatchEvent(new Event("visibilitychange"));
  assert.deepEqual(f.localRows(), []);
  f.setClock(200);
  const reversed = deferred();
  f.startStatePoll(reversed.promise);
  f.setClock(199);
  reversed.resolve(localSample(4));
  await flush();
  assert.deepEqual(f.localRows(), []);
  f.setClock(300);
  await f.poll(localSample(5));
  assert.deepEqual(f.localRows(), [["M", "TRUE"]]);
  f.reply("input", () => localSample(6));
  stationCard(f, 5).querySelector("button").click();
  assert.deepEqual(f.localRows(), []);
  await flush();
  assert.deepEqual(f.localRows(), []);
  assert.equal(f.posts()[0].path, "/api/input");
  await f.poll(localSample(7));
  assert.match(f.$("local-status").textContent, /Scan #7/);
});

test("Lokale Beobachtung zeigt BOOL, .ET in ms und .CV nur aus aktuellem Simulatorzustand", async () => {
  const html = readFileSync(join(__dirname, "../..", "web", "index.html"), "utf8");
  assert.match(html, /<section\b[^>]*id="local-observation"[^>]*\bhidden\b/);
  assert.match(html, /<tbody id="local-rows">/);
  const f = await fixture(stateOf(LOCAL_PROJECT, { runEpoch: RUN_EPOCH }));
  const panel = f.$("local-observation");
  assert.equal(panel.hidden, true);

  let seq = 0;
  const live = (locals) => ({...localSample(++seq), locals});
  await f.poll(live({ M: true, "DB1.LAMPE": false, "T1.Q": false, "T1.ET": 0, "C1.CV": 1 }));
  assert.equal(panel.hidden, false);
  assert.deepEqual(f.localTypes(), ["UINT", "BOOL", "BOOL", "TIME", "BOOL"]);
  assert.match(f.$("local-status").textContent, /RUN · Scan #1/);
  assert.deepEqual(f.localRows(), [
    ["C1.CV", "1"], ["DB1.LAMPE", "FALSE"], ["M", "TRUE"], ["T1.ET", "0 ms"], ["T1.Q", "FALSE"],
  ]);
  await f.poll(live({ M: true, "DB1.LAMPE": true, "T1.Q": true, "T1.ET": 100, "C1.CV": 2 }));
  assert.deepEqual(f.localRows(), [
    ["C1.CV", "2"], ["DB1.LAMPE", "TRUE"], ["M", "TRUE"], ["T1.ET", "100 ms"], ["T1.Q", "TRUE"],
  ]);

  await f.poll(new Error("Offline-Fixture"));
  assert.match(f.$("connection").textContent, /Zustand nicht aktuell/);
  assert.equal(panel.hidden, true);
  assert.deepEqual(f.localRows(), []);
  await f.poll(live({ "C1.CV": 0 }));
  assert.equal(panel.hidden, false);
  assert.deepEqual(f.localRows(), [["C1.CV", "0"]]);

  for (const locals of [undefined, null, {}, [true], { M: null }]) {
    await f.poll(live(locals));
    assert.equal(f.$("connection").textContent, "Simulator verbunden");
    assert.equal(panel.hidden, true);
    assert.deepEqual(f.localRows(), []);
  }
  await f.poll(live({ "<img src=x onerror=alert(1)>": true, M: "<b>kein BOOL</b>" }));
  assert.deepEqual(f.localRows(), [["<img src=x onerror=alert(1)>", "TRUE"]]);
  assert.equal(f.$("local-rows").querySelector("img"), null);
});

test("Lokaler ST-Monitor unterscheidet Simulator-Rohwert, Skalenwert und BOOL", async () => {
  let seq = 0;
  const running = (locals) => localSample(++seq, locals, 0, SCALE_PROJECT);
  const f = await fixture(running(scaleLocals(0, 0, false)));
  const expectScale = (raw, value, valid) => assert.deepEqual(f.localRows(), [
    ["MESSUNG.RAW", `${raw} · Simulator-Rohwert`], ["MESSUNG.VALID", valid ? "TRUE" : "FALSE"],
    ["MESSUNG.VALUE", `${value} · Simulator-Skalenwert`],
  ]);
  expectScale(0, 0, false);
  assert.deepEqual(f.localTypes(), ["UINT", "BOOL", "UINT"]);
  await f.poll(running(scaleLocals(1001, 3, true)));
  expectScale(1001, 3, true);
  await f.poll(running(scaleLocals(65535, 0, false)));
  expectScale(65535, 0, false);
  await f.poll(running(scaleLocals(-1, 65536, false)));
  assert.deepEqual(f.localRows(), [["MESSUNG.RAW", "—"], ["MESSUNG.VALID", "FALSE"], ["MESSUNG.VALUE", "—"]]);
  await f.poll(stateOf(SCALE_PROJECT, { locals: scaleLocals() }));
  expectScale(0, 0, false);
  const boolProject = { ...BASE, program: "VAR\nDB1 : STRUCT RAW : BOOL; VALUE : BOOL; END_STRUCT;\nEND_VAR\nDB1.VALUE := TRUE;" };
  await f.poll(stateOf(boolProject, { locals: { "DB1.RAW": false, "DB1.VALUE": true } }));
  assert.deepEqual(f.localTypes(), ["BOOL", "BOOL"]);
  assert.deepEqual(f.localRows(), [["DB1.RAW", "FALSE"], ["DB1.VALUE", "TRUE"]]);
  await f.poll(new Error("Offline-Fixture"));
  assert.deepEqual(f.localRows(), []);
  assert.deepEqual(f.posts(), []);
});

test("Lokaler ST-Monitor zeigt PID-Werte exakt, typgetreu und nur aus verfügbarem Simulatorzustand", async () => {
  const pidProject = { ...PID_PROJECT, program: PID_PROJECT.program.replace(", MAX := 10000);", ", MAX := 65535);") };
  let seq = 0;
  const running = (locals) => localSample(++seq, locals, 0, pidProject);
  const f = await fixture(running(pidLocals(65535, -65535, 65_534_999_999, { armed: true, limit: true, valid: true })));
  const panel = f.$("local-observation");
  assert.equal(panel.hidden, false);
  assert.deepEqual(f.localTypes(), ["BOOL", "DINT", "BOOL", "Festkomma", "BOOL", "UINT", "BOOL"]);
  assert.deepEqual(f.localRows(), [
    ["REGLER.ARMED", "TRUE"], ["REGLER.ERROR", "-65535 · Simulator-Regelfehler"], ["REGLER.FAULT", "FALSE"],
    ["REGLER.INTEGRAL", "65534,999999 · Simulator-I-Anteil"], ["REGLER.LIMIT", "TRUE"],
    ["REGLER.OUT", "65535 · Simulator-Stellwort"], ["REGLER.VALID", "TRUE"],
  ]);
  const values = () => Object.fromEntries(f.localRows());
  await f.poll(running(pidLocals(65535, 65535, 65_535_000_000, { armed: true, valid: true })));
  assert.equal(values()["REGLER.ERROR"], "65535 · Simulator-Regelfehler");
  assert.equal(values()["REGLER.INTEGRAL"], "65535,000000 · Simulator-I-Anteil");
  await f.poll(running(pidLocals(1, -1, 1, { armed: true, valid: true })));
  assert.equal(values()["REGLER.INTEGRAL"], "0,000001 · Simulator-I-Anteil");
  await f.poll(running(pidLocals(0, 0, 0, { fault: true })));
  assert.deepEqual(f.localRows(), resetPIDRows.map(([name, value]) => [name, name === "REGLER.FAULT" ? "TRUE" : value]));

  for (const [out, error, integral] of [[-1, -65536, -1], [65536, 65536, 65_535_000_001]]) {
    await f.poll(running(pidLocals(out, error, integral)));
    for (const field of ["OUT", "ERROR", "INTEGRAL"]) assert.equal(values()[`REGLER.${field}`], "—");
  }
  await f.poll(running({ "REGLER.INTEGRAL": Number.MAX_SAFE_INTEGER + 1, "REGLER.OUT": 0.5 }));
  assert.deepEqual(f.localRows(), []);
  for (const scanError of [undefined, "Scanfehler-Fixture"]) {
    await f.poll(stateOf(pidProject, { locals: pidLocals(), scanError }));
    assert.deepEqual(f.localRows(), resetPIDRows);
  }
  await f.poll(running(pidLocals(1, -1, 1, { armed: true, valid: true })));
  await f.poll(new Error("Offline-Fixture"));
  assert.equal(panel.hidden, true);
  assert.deepEqual(f.localRows(), []);

  const boolProject = { ...BASE, program: `VAR
DB1 : STRUCT OUT : BOOL; ERROR : BOOL; INTEGRAL : BOOL; VALID : BOOL; FAULT : BOOL; LIMIT : BOOL; ARMED : BOOL; END_STRUCT;
END_VAR
DB1.OUT := TRUE;` };
  await f.poll(stateOf(boolProject, { locals: {
    "DB1.OUT": true, "DB1.ERROR": false, "DB1.INTEGRAL": true, "DB1.VALID": false,
    "DB1.FAULT": true, "DB1.LIMIT": false, "DB1.ARMED": true,
  } }));
  assert.deepEqual(f.localRows(), [
    ["DB1.ARMED", "TRUE"], ["DB1.ERROR", "FALSE"], ["DB1.FAULT", "TRUE"], ["DB1.INTEGRAL", "TRUE"],
    ["DB1.LIMIT", "FALSE"], ["DB1.OUT", "TRUE"], ["DB1.VALID", "FALSE"],
  ]);
  assert.deepEqual(f.posts(), []);
});

test("Änderungen lokaler Laufwerte ändern weder Entwurf noch Projektkonflikt oder Export", async () => {
  let seq = 0;
  const live = (project, locals) => localSample(++seq, locals, 0, project);
  const f = await fixture(live(LOCAL_PROJECT, { M: false }));
  const { $ } = f;
  const clean = $("draft").textContent;
  assert.match(clean, /Entspricht dem zuletzt gelesenen Simulatorprojekt/);
  await f.poll(live(LOCAL_PROJECT, { M: true }));
  assert.deepEqual(f.localRows(), [["M", "TRUE"]]);
  assert.equal($("draft").textContent, clean);
  assert.equal($("discard").disabled, true);

  const program = "VAR\n  AndererName : BOOL;\nEND_VAR\nAndererName := TRUE;";
  edit($("editor"), program);
  await f.poll(live(LOCAL_PROJECT, { M: false, "T1.ET": 0 }));
  assert.equal($("editor").value, program);
  assert.match($("draft").textContent, /Ungespeicherte Änderungen/);
  assert.deepEqual(f.localRows(), []);
  assert.match($("local-status").textContent, /Keine aktuellen/);
  $("export").click();
  const exported = { version: 2, ...LOCAL_PROJECT, program };
  assert.deepEqual(JSON.parse(await f.exports[0].text()), exported);

  const newer = { ...LOCAL_PROJECT, program: "VAR\n  N : BOOL;\nEND_VAR\nN := Start;" };
  await f.poll(live(newer, { N: false }));
  const conflict = $("draft").textContent;
  assert.match(conflict, /Serverprojekt geändert/);
  await f.poll(live(newer, { N: true }));
  assert.equal($("draft").textContent, conflict);
  assert.equal($("editor").value, program);
  assert.deepEqual(f.localRows(), []);
  $("discard").click();
  assert.deepEqual(f.localRows(), []);
  await f.poll(live(newer, { N: true }));
  assert.deepEqual(f.localRows(), [["N", "TRUE"]]);
  assert.deepEqual(f.posts(), []);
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

const BENCH_PROJECT = { ...BASE, program: "S5.Q0 := NOT (Start OR S6.I15);" };
const BENCH_CHANNELS = [
  { source: "S5.I0", name: START.name },
  { source: "S6.I15", name: null },
  { source: "S5.Q0", name: null },
];
const BENCH_MAPPING = { "S5.I0": "S3.I1", "S6.I15": "S3.I0", "S5.Q0": "S2.Q0" };
const BENCH_PREVIEW = {
  channels: BENCH_CHANNELS.map((channel) => ({ ...channel, target: BENCH_MAPPING[channel.source] })),
  program: "S2.Q0 := NOT (S3.I1 OR S3.I0);",
  starts_on: true,
  truth: [
    { switch: true, feedback: true, command: false },
    { switch: false, feedback: true, command: false },
    { switch: true, feedback: false, command: false },
    { switch: false, feedback: false, command: true },
  ],
};

function benchTargets({ $ }) {
  return $("bench-channels").children.map((row) => row.querySelector("select"));
}

function confirmBenchPreview({ $ }) {
  const confirm = $("bench-confirm");
  assert.equal(confirm.disabled, false);
  confirm.checked = true;
  confirm.dispatchEvent(new Event("change"));
  assert.equal($("bench-download").disabled, false);
}

function assertBenchRequests(f, checks) {
  // Die beiden regulären GETs sind gemockt; kein Live-, Schalt- oder Speichervorgang.
  assert.deepEqual(f.calls.map(({ method, path }) => `${method} ${path}`), [
    "GET /api/state", "GET /api/hardware", ...Array(checks).fill("POST /api/bench-preview"),
  ]);
  for (const { method, mode, redirect } of f.calls) {
    if (method === "POST") assert.deepEqual({ mode, redirect }, { mode: "same-origin", redirect: "error" });
  }
}

test("Prüfstandsentwurf: manuelle eindeutige Zuordnung, Warnvorschau und bestätigter V1-Download", async () => {
  const f = await fixture();
  const { $ } = f;
  f.reply("bench-preview", ({ mapping }) => mapping ? BENCH_PREVIEW : { channels: BENCH_CHANNELS });
  edit($("editor"), BENCH_PROJECT.program);
  $("bench-transfer").open = true;
  $("bench-transfer").dispatchEvent(new Event("toggle"));
  await flush();
  assert.equal($("bench-mapping").hidden, true);
  assert.equal($("bench-preview").disabled, true);
  assert.equal($("bench-download").disabled, true);
  assertBenchRequests(f, 0);

  $("bench-inspect").click();
  await flush();
  assert.equal($("bench-mapping").hidden, false);
  assert.deepEqual(f.posts(), [{ path: "/api/bench-preview", payload: { project: BENCH_PROJECT } }]);
  const targets = benchTargets(f);
  assert.deepEqual(targets.map((select) => [select.dataset.source, select.value]),
    BENCH_CHANNELS.map(({ source }) => [source, ""]));
  assert.deepEqual(targets.map((select) => select.children.map((option) => option.value)), [
    ["", "S3.I0", "S3.I1"], ["", "S3.I0", "S3.I1"], ["", "S2.Q0"],
  ]);
  assert.match($("bench-channels").textContent, /S5\.I0 · Start/);

  const [first, second, output] = targets;
  edit(first, "S3.I1");
  edit(output, "S2.Q0");
  assert.equal($("bench-preview").disabled, true);
  edit(second, "S3.I1");
  assert.match($("bench-status").textContent, /nur einmal belegt/);
  assert.equal($("bench-preview").disabled, true);
  $("bench-preview").click();
  assertBenchRequests(f, 1);

  edit(second, "S3.I0");
  await flush();
  assert.equal($("bench-preview").disabled, false);
  assert.equal($("bench-result").hidden, true);
  assertBenchRequests(f, 1);
  $("bench-preview").click();
  await flush();
  assert.deepEqual(f.posts()[1], {
    path: "/api/bench-preview", payload: { project: BENCH_PROJECT, mapping: BENCH_MAPPING },
  });
  assert.equal($("bench-result").hidden, false);
  assert.equal($("bench-program").textContent, BENCH_PREVIEW.program);
  assert.deepEqual($("bench-truth").children.map((row) => row.children.map((cell) => cell.textContent)), [
    ["AUS", "AUS", "EIN"], ["AUS", "EIN", "AUS"], ["EIN", "AUS", "AUS"], ["EIN", "EIN", "AUS"],
  ]);
  assert.equal($("bench-warning").hidden, false);
  assert.match($("bench-warning").textContent, /Schütz-Soll.*Schalter AUS.*offenem Hilfskontakt EIN/);
  assert.equal($("bench-confirm").checked, false);
  assert.equal($("bench-download").disabled, true);
  $("bench-download").click();
  assert.deepEqual(f.exports, []);
  assert.deepEqual(f.downloads, []);

  confirmBenchPreview(f);
  assert.deepEqual(f.downloads, []);
  $("bench-download").click();
  assert.deepEqual(f.downloads, [{ href: "blob:sentinel.invalid/test", filename: "sentinel-pruefstand-entwurf.json" }]);
  assert.equal(f.exports.length, 1);
  assert.equal(f.exports[0].type, "application/json");
  assert.deepEqual(JSON.parse(await f.exports[0].text()), { version: 1, addresses: [2, 3], program: BENCH_PREVIEW.program });
  assert.equal($("editor").value, BENCH_PROJECT.program);
  assertBenchRequests(f, 2);
});

for (const [action, change, keepsChannels = false] of [
  ["Programmänderung", ({ $ }) => edit($("editor"), "S5.Q0 := Start;")],
  ["Adressänderung", ({ $ }) => edit($("addresses"), "5, 6, 7")],
  ["Symboländerung", (f) => edit(f.row(0).bit, "1")],
  ["Zuordnungsänderung", (f) => edit(benchTargets(f)[0], ""), true],
  ["Import desselben Entwurfs", (f) => f.importProject({ version: 2, ...BENCH_PROJECT })],
]) {
  for (const late of [false, true]) {
    test(`Prüfstandsentwurf: ${action} verwirft ${late ? "verspätete" : "bestätigte"} Vorschau`, async () => {
      const f = await fixture(stateOf(BENCH_PROJECT));
      const { $ } = f;
      const pending = deferred();
      f.reply("bench-preview", ({ mapping }) => !mapping ? { channels: BENCH_CHANNELS }
        : late ? pending.promise : BENCH_PREVIEW);
      $("bench-inspect").click();
      await flush();
      for (const select of benchTargets(f)) edit(select, BENCH_MAPPING[select.dataset.source]);
      assert.equal($("bench-preview").disabled, false);
      $("bench-preview").click();
      if (late) assert.equal($("bench-status").getAttribute("aria-busy"), "true");
      else {
        await flush();
        confirmBenchPreview(f);
      }

      await change(f);
      assert.equal($("bench-status").getAttribute("aria-busy"), null);
      assert.match($("bench-status").textContent, keepsChannels ? /für jeden Kanal ein Ziel/ : /Kanäle erneut/);
      const assertCleared = (canPreview = false) => {
        assert.equal($("bench-mapping").hidden, !keepsChannels);
        assert.equal(benchTargets(f).length, keepsChannels ? BENCH_CHANNELS.length : 0);
        assert.equal($("bench-preview").disabled, !canPreview);
        assert.equal($("bench-result").hidden, true);
        assert.equal($("bench-program").textContent, "");
        assert.equal($("bench-truth").children.length, 0);
        assert.equal($("bench-warning").hidden, true);
        assert.equal($("bench-confirm").checked, false);
        assert.equal($("bench-confirm").disabled, true);
        assert.equal($("bench-download").disabled, true);
        $("bench-download").click();
        assert.deepEqual(f.exports, []);
        assert.deepEqual(f.downloads, []);
      };
      assertCleared();
      if (late) {
        // Auch die Rückkehr zur alten Zuordnung darf die alte Antwort nicht wieder gültig machen.
        if (keepsChannels) {
          const [select] = benchTargets(f);
          edit(select, BENCH_MAPPING[select.dataset.source]);
        }
        const status = $("bench-status").textContent;
        pending.resolve(BENCH_PREVIEW);
        await flush();
        assertCleared(keepsChannels);
        assert.equal($("bench-status").textContent, status);
        assert.equal($("bench-status").getAttribute("aria-busy"), null);
      }
      assertBenchRequests(f, 2);
    });
  }
}

test("Prüfstandsentwurf: eine verspätete Kanalliste überschreibt nach Import keine neue Anfrage", async () => {
  const f = await fixture(stateOf(BENCH_PROJECT));
  const { $ } = f;
  const old = deferred();
  const current = deferred();
  f.reply("bench-preview", () => old.promise);
  $("bench-inspect").click();
  assert.equal($("bench-status").getAttribute("aria-busy"), "true");
  await f.importProject({ version: 2, ...BENCH_PROJECT });
  assert.match($("feedback").textContent, /Nur als Entwurf importiert/);
  assert.equal($("bench-status").getAttribute("aria-busy"), null);

  f.reply("bench-preview", () => current.promise);
  $("bench-inspect").click();
  const status = $("bench-status").textContent;
  old.resolve({ channels: BENCH_CHANNELS.slice(0, 1) });
  await flush();
  assert.equal($("bench-status").textContent, status);
  assert.equal($("bench-status").getAttribute("aria-busy"), "true");
  assert.equal($("bench-mapping").hidden, true);
  assert.deepEqual(benchTargets(f), []);

  current.resolve({ channels: BENCH_CHANNELS });
  await flush();
  assert.equal($("bench-status").getAttribute("aria-busy"), null);
  assert.equal($("bench-mapping").hidden, false);
  assert.deepEqual(benchTargets(f).map((select) => [select.dataset.source, select.value]),
    BENCH_CHANNELS.map(({ source }) => [source, ""]));
  assert.equal($("bench-preview").disabled, true);
  assertBenchRequests(f, 2);
});

const ST_LIBRARY = `(* SENTINEL LIBRARY Grund 1.0.0 *)
(* <b>Quelltext mit Umlaut und Leerraum:</b> Ä *)
FUNCTION Grund_Frei_V1_0_0 : BOOL
VAR_INPUT Start : BOOL; Sperre : BOOL; END_VAR
Grund_Frei_V1_0_0 := Start AND NOT Sperre;
END_FUNCTION

FUNCTION_BLOCK Grund_Merker_V1_0_0
VAR_INPUT Setzen : BOOL; Loeschen : BOOL; END_VAR
VAR_OUTPUT Aktiv : BOOL; END_VAR
Aktiv := Grund_Frei_V1_0_0(Start := Aktiv OR Setzen, Sperre := Loeschen);
END_FUNCTION_BLOCK`;
const LIBRARY_EXPORTS = ["GRUND_FREI_V1_0_0", "GRUND_MERKER_V1_0_0"];
const libraryAnswer = (program = BASE.program, prefix = ST_LIBRARY + "\n") => ({
  valid: true, name: "Grund", version: "1.0.0", exports: LIBRARY_EXPORTS, program: prefix + program,
});

function libraryFile(contents = ST_LIBRARY, name = "Grund_1_0_0.st") {
  return Object.assign(new Blob([contents]), { name });
}

function selectLibrary({ $ }, file = libraryFile()) {
  const field = $("library-file");
  field.files = [file];
  field.dispatchEvent(new Event("change"));
  return flush();
}

function assertNoLibraryPreview({ $ }) {
  assert.equal($("library-result").hidden, true);
  assert.equal($("library-source").textContent, "");
  assert.deepEqual($("library-exports").children, []);
  assert.equal($("library-insert").disabled, true);
}

for (const [version, project, original, shown, prefix] of [
  [1, { addresses: [5], program: "S5.Q0 := S5.I0;" }, ST_LIBRARY, ST_LIBRARY, ST_LIBRARY + "\n"],
  [2, BASE, (ST_LIBRARY + "  \n\n").replaceAll("\n", "\r\n"), ST_LIBRARY + "  \n\n", ST_LIBRARY + "  \n\n"],
]) {
  test(`ST-Bibliothek: V${version} prüft schreibfrei und übernimmt erst durch Bestätigung`, async () => {
    const f = await fixture(stateOf(project));
    const { $ } = f;
    const payload = { source: original, project: { ...project, symbols: project.symbols ?? [] } };
    const preview = libraryAnswer(project.program, prefix);
    f.reply("library-preview", () => preview);
    let opened = 0;
    $("library-file").addEventListener("click", () => opened++);
    $("library-choose").click();
    assert.equal(opened, 1);
    assert.equal($("library-check").disabled, true);
    await selectLibrary(f, libraryFile(original, "Grund_" + "lang".repeat(60) + ".st"));
    assert.equal($("library-check").disabled, false);
    assertNoLibraryPreview(f);
    assert.deepEqual(f.posts(), []);

    $("library-check").click();
    assert.equal($("library-status").getAttribute("aria-busy"), "true");
    await flush();
    assert.equal($("library-status").getAttribute("aria-busy"), null);
    assert.deepEqual(f.calls, [
      { method: "GET", path: "/api/state", payload: undefined, mode: undefined, redirect: undefined },
      { method: "GET", path: "/api/hardware", payload: undefined, mode: undefined, redirect: undefined },
      { method: "POST", path: "/api/library-preview", payload, mode: "same-origin", redirect: "error" },
    ]);
    assert.equal($("library-result").hidden, false);
    assert.equal($("library-identity").textContent, "Grund · Version 1.0.0");
    assert.deepEqual($("library-exports").children.map((li) => li.textContent), LIBRARY_EXPORTS);
    assert.equal($("library-source").textContent, shown);
    assert.equal($("library-source").querySelector("b"), null);
    assert.equal($("editor").value, project.program);
    assert.equal($("save").disabled, true);
    assert.equal($("library-insert").disabled, false);

    $("library-insert").click();
    await flush();
    assertNoLibraryPreview(f);
    assert.equal($("editor").value, preview.program);
    assert.equal($("addresses").value, project.addresses.join(", "));
    assert.equal($("symbol-rows").children.length, (project.symbols ?? []).length);
    assert.equal($("mode").dataset.mode, "STOP");
    assert.equal($("save").disabled, false);
    assert.equal($("run").disabled, true);
    assert.deepEqual(f.posts(), [{ path: "/api/library-preview", payload }]);
    assert.deepEqual(f.downloads, []);
    $("export").click();
    assert.deepEqual(JSON.parse(await f.exports[0].text()), { version, ...project, program: preview.program });
  });
}

test("ST-Bibliothek: bestehende Prüf-, Speicher- und Betriebs-APIs bleiben unverändert", async () => {
  const f = await fixture();
  const { $ } = f;
  const draft = { ...BASE, program: "\nS5.Q0 := NOT Start;\n" };
  const preview = libraryAnswer(draft.program);
  const merged = { ...draft, program: preview.program };
  f.reply("library-preview", () => preview);
  f.reply("validate", () => ({ valid: true, diagnostics: [] }));
  f.reply("project", () => stateOf(merged));
  f.reply("mode", ({ mode }) => stateOf(merged, { mode }));
  edit($("editor"), draft.program);
  await selectLibrary(f);
  $("library-check").click();
  await flush();
  $("library-insert").click();
  await flush();
  assert.equal($("editor").value, merged.program);

  for (const action of ["validate", "save", "run", "stop"]) {
    assert.equal($(action).disabled, false, action);
    $(action).click();
    await flush();
  }
  assert.deepEqual(f.posts(), [
    { path: "/api/library-preview", payload: { source: ST_LIBRARY, project: draft } },
    { path: "/api/validate", payload: merged },
    { path: "/api/project", payload: { ...merged, expected: BASE } },
    { path: "/api/mode", payload: { mode: "RUN", expected: merged } },
    { path: "/api/mode", payload: { mode: "STOP" } },
  ]);
});

test("ST-Bibliothek: Dateityp, Byte-Grenze und striktes UTF-8 schon lokal prüfen", async () => {
  const f = await fixture();
  const { $ } = f;
  let reads = 0;
  for (const [file, message] of [
    [{ name: "falsch.txt", size: 2, arrayBuffer() { reads++; } }, /Endung \.st/],
    [{ name: "zu-groß.st", size: 65537, arrayBuffer() { reads++; } }, /höchstens 65 536 Bytes/],
    [libraryFile("ä".repeat(32769)), /höchstens 65 536 Bytes/],
    [libraryFile(Uint8Array.of(0xc0, 0xaf)), /kein gültiges UTF-8/],
    [{ name: "Lesefehler.st", size: 1, arrayBuffer() { throw new Error("Lesefehler"); } }, /nicht gelesen/],
  ]) {
    await selectLibrary(f, file);
    assert.match($("library-status").textContent, message);
    assert.equal($("library-status").getAttribute("aria-busy"), null);
    assert.equal($("library-check").disabled, true);
    $("library-check").click();
    assertNoLibraryPreview(f);
  }
  assert.equal(reads, 0);
  assert.deepEqual(f.posts(), []);

  const maxBytes = "ä".repeat(32768);
  await selectLibrary(f, libraryFile(maxBytes, "Grenze.ST"));
  assert.equal($("library-check").disabled, false);
  f.reply("library-preview", () => ({ valid: false, scope: "library", diagnostics: [{ field: "program", message: "Kopf fehlt" }] }));
  $("library-check").click();
  await flush();
  assert.deepEqual(f.posts(), [{ path: "/api/library-preview", payload: { source: maxBytes, project: BASE } }]);
});

test("ST-Bibliothek: Diagnosen zeigen ihre Quelle und Koordinaten ohne Sprung in falschen Text", async () => {
  const f = await fixture();
  const { $ } = f;
  const sourceWithBOM = "\uFEFF" + ST_LIBRARY;
  await selectLibrary(f, libraryFile(sourceWithBOM));
  f.reply("library-preview", () => ({ valid: false, scope: "library", diagnostics: [
    { field: "program", message: "Ungültiger Kopf <mark>", line: 1, column: 1 },
  ] }));
  $("library-check").click();
  await flush();
  const diagnostics = $("library-diagnostics");
  assert.equal(f.posts()[0].payload.source, sourceWithBOM);
  assert.equal(diagnostics.hidden, false);
  assert.match(diagnostics.getAttribute("aria-label"), /Bibliotheksquelltext/);
  assert.equal(diagnostics.children[0].textContent, "Programm · Zeile 1, Spalte 1: Ungültiger Kopf <mark>");
  assert.equal(diagnostics.querySelector("mark"), null);
  assertNoLibraryPreview(f);

  await selectLibrary(f);
  f.reply("library-preview", () => ({ valid: false, scope: "project", diagnostics: [
    { field: "program", message: "Name doppelt", line: 13, column: 7 },
    { field: "symbols", message: "Symbolfehler" },
  ] }));
  $("library-check").click();
  await flush();
  assert.match($("library-status").textContent, /Gesamtentwurf/);
  assert.match(diagnostics.getAttribute("aria-label"), /Gesamtentwurf/);
  assert.deepEqual(diagnostics.children.map((li) => li.textContent), [
    "Programm · Zeile 13, Spalte 7: Name doppelt", "Symbole: Symbolfehler",
  ]);
  assert.equal(diagnostics.querySelector("button"), null);
  assert.equal($("diagnostics").textContent, "");
  assertNoLibraryPreview(f);
  assert.equal($("editor").value, BASE.program);
});

test("ST-Bibliothek: fehlerhafte Hüllen, Antworttypen und abweichenden Programmtext verwerfen", async () => {
  const f = await fixture();
  const { $ } = f;
  await selectLibrary(f);
  for (const answer of [
    null, { valid: "true" }, { ...libraryAnswer(), name: "Andere" }, { ...libraryAnswer(), version: "1.0.1" },
    { ...libraryAnswer(), program: libraryAnswer().program + "\nS5.Q1 := TRUE;" },
    { ...libraryAnswer(), exports: [] }, { ...libraryAnswer(), exports: ["GRUND__V1_0_0"] },
    { ...libraryAnswer(), exports: ["GRUND_FREI_V1_0_1"] },
    { ...libraryAnswer(), exports: ["GRUND_FREI_V1_0_0", "Grund_Frei_V1_0_0"] },
    { valid: false, scope: "global", diagnostics: [{ field: "program", message: "Fehler" }] },
    { valid: false, scope: "library", diagnostics: [{ field: "program", message: "Fehler", line: 0 }] },
  ]) {
    f.reply("library-preview", () => answer);
    $("library-check").click();
    await flush();
    assert.match($("library-status").textContent, /Ungültige Bibliotheksantwort/);
    assert.equal($("library-status").getAttribute("aria-busy"), null);
    assertNoLibraryPreview(f);
    assert.equal($("library-diagnostics").hidden, true);
    assert.equal($("editor").value, BASE.program);
  }
  f.reply("library-preview", () => ({ error: "Ungültige Anfrage" }), 400);
  $("library-check").click();
  await flush();
  assert.match($("library-status").textContent, /Bibliotheksprüfung nicht möglich: Ungültige Anfrage/);
  assertNoLibraryPreview(f);
});

for (const [description, change] of [
  ["ST-Änderung", ({ $ }) => edit($("editor"), "S5.Q0 := NOT Start;")],
  ["Adressänderung", ({ $ }) => edit($("addresses"), "5, 6, 7")],
  ["Symboländerung", (f) => edit(f.row(0).bit, "1")],
  ["JSON-Import auch desselben Entwurfs", (f) => f.importProject({ version: 2, ...BASE })],
  ["Moduswechsel", (f) => f.poll(stateOf(BASE, { mode: "RUN" }))],
  ["Verbindungsverlust", (f) => f.poll(new Error("Offline-Fixture"))],
  ["neues Serverprojekt", (f) => f.poll(stateOf({ ...BASE, symbols: [{ ...START, bit: 2 }] }))],
]) {
  for (const late of [false, true]) {
    test(`ST-Bibliothek: ${description} verwirft ${late ? "verspätete" : "frühere"} Vorschau`, async () => {
      const f = await fixture();
      const { $ } = f;
      const pending = deferred();
      f.reply("library-preview", () => late ? pending.promise : libraryAnswer());
      await selectLibrary(f);
      $("library-check").click();
      await flush();
      assert.equal(f.posts().length, 1);
      assert.equal($("library-insert").disabled, late);

      await change(f);
      const program = $("editor").value;
      const message = $("library-status").textContent;
      assert.match(message, /erneut/);
      assertNoLibraryPreview(f);
      assert.equal($("library-status").getAttribute("aria-busy"), null);
      if (late) {
        pending.resolve(libraryAnswer());
        await flush();
        assert.equal($("library-status").textContent, message);
        assertNoLibraryPreview(f);
      }
      $("library-insert").click();
      await flush();
      assert.equal($("editor").value, program);
      assert.equal(f.posts().length, 1);
    });
  }
}

test("ST-Bibliothek: Zwischenänderung bleibt nach Rückkehr zum alten ST ungültig", async () => {
  const f = await fixture();
  const { $ } = f;
  const pending = deferred();
  await selectLibrary(f);
  f.reply("library-preview", () => pending.promise);
  $("library-check").click();
  await flush();
  edit($("editor"), "S5.Q0 := FALSE;");
  edit($("editor"), BASE.program);
  pending.resolve(libraryAnswer());
  await flush();
  assertNoLibraryPreview(f);
  assert.match($("library-status").textContent, /erneut/);
  assert.equal($("library-check").disabled, false);
});

test("ST-Bibliothek: spätes Dateilesen und alte Prüfantwort überschreiben keinen neueren Stand", async () => {
  const f = await fixture();
  const { $ } = f;
  const slowRead = deferred();
  await selectLibrary(f, { name: "alt.st", size: 3, arrayBuffer: () => slowRead.promise });
  assert.equal($("library-check").disabled, true);
  await selectLibrary(f);
  slowRead.resolve(Uint8Array.of(0xc0, 0xaf).buffer);
  await flush();
  assert.match($("library-filename").textContent, /Grund_1_0_0.st/);
  assert.match($("library-status").textContent, /Datei gelesen/);
  assert.equal($("library-check").disabled, false);

  const old = deferred();
  const current = deferred();
  f.reply("library-preview", () => old.promise);
  $("library-check").click();
  await flush();
  await selectLibrary(f, libraryFile(ST_LIBRARY + "\n\n", "neu.st"));
  assertNoLibraryPreview(f);
  f.reply("library-preview", () => current.promise);
  $("library-check").click();
  await flush();
  const status = $("library-status").textContent;
  old.resolve(libraryAnswer());
  await flush();
  assert.equal($("library-status").textContent, status);
  assert.equal($("library-status").getAttribute("aria-busy"), "true");
  assertNoLibraryPreview(f);
  assert.equal(f.posts().length, 2);
  current.resolve(libraryAnswer(BASE.program, ST_LIBRARY + "\n\n"));
  await flush();
  assert.equal($("library-result").hidden, false);
  assert.equal($("library-source").textContent, ST_LIBRARY + "\n\n");
});

test("ST-Bibliothek: Prüfung und Einfügen warten auf laufende Statusabfragen", async () => {
  const f = await fixture();
  const { $ } = f;
  const pendingMode = deferred();
  const pollMode = f.poll(pendingMode.promise);
  await selectLibrary(f);
  $("library-check").click();
  await pollMode;
  assert.deepEqual(f.posts(), []);
  pendingMode.resolve(stateOf(BASE, { mode: "RUN" }));
  await flush();
  assert.equal($("library-check").disabled, true);
  assert.deepEqual(f.posts(), []);

  await f.poll(stateOf());
  assert.equal($("library-check").disabled, false);
  f.reply("library-preview", () => libraryAnswer("S5.Q0 := NOT Start;"));
  edit($("editor"), "S5.Q0 := NOT Start;");
  $("library-check").click();
  await flush();
  assert.equal($("library-insert").disabled, false);
  const pendingProject = deferred();
  const pollProject = f.poll(pendingProject.promise);
  $("library-insert").click();
  await pollProject;
  assert.equal($("editor").value, "S5.Q0 := NOT Start;");
  pendingProject.resolve(stateOf({ ...BASE, program: "S5.Q0 := FALSE;" }));
  await flush();
  assert.equal($("editor").value, "S5.Q0 := NOT Start;");
  assert.match($("draft").textContent, /Serverprojekt geändert/);
  assert.equal($("library-check").disabled, true);
  assertNoLibraryPreview(f);
  assert.deepEqual(f.posts().map(({ path }) => path), ["/api/library-preview"]);
});

test("ST-Bibliothek: verlinkter Simulatorbereich mit Dateifilter, Fokus und getrennten Aktionen", () => {
  const html = readFileSync(join(__dirname, "../..", "web", "index.html"), "utf8");
  assert.match(html, /href="#library"/);
  assert.match(html, /<section\b[^>]*id="library"[^>]*tabindex="-1"/);
  assert.match(html, /<input\b[^>]*id="library-file"[^>]*type="file"[^>]*accept="\.st"/);
  assert.match(html, /<pre\b[^>]*id="library-source"[^>]*tabindex="0"/);
  assert.match(html, /<button\b[^>]*id="library-check"[^>]*disabled[^>]*>[^<]*STOP/);
  assert.match(html, /<button\b[^>]*id="library-insert"[^>]*disabled[^>]*>[^<]*bestätigen/);
});

const KOP = {
  addresses: [5], symbols: [], program: "",
  graph: { language: "KOP", rungs: [{ coil: "S5.Q0", sections: [
    { branches: [[{ operand: "S5.I0", negated: false }]] },
    { branches: [[{ operand: "S5.I1", negated: false }], [{ operand: "S5.I2", negated: false }]] },
    { branches: [[{ operand: "S5.I3", negated: true }]] },
  ] }] },
};
const kopRunPost = (expected = KOP, runEpoch = RUN_EPOCH) => runPost(expected, runEpoch);
const v3 = (project) => ({ version: 3, ...project });
const kopState = (project = KOP, options) => ({
  ...stateOf(project, { runEpoch: RUN_EPOCH, ...options }), graph: project.graph,
});
const kopFixture = (state = kopState()) => fixture(state, { kop: true });

const kopMapExample = readFileSync(join(__dirname, "../..", "examples", "kontaktplan.json"), "utf8");
const kopMapChannels = readFileSync(join(__dirname, "../..", "examples", "kontaktplan.kanaele.json"), "utf8");

test("KOP-Kanaldatei: benutzte Signale aus expliziter Datei, ohne Editor- oder Laufzeitänderung", async () => {
  const f = await kopFixture(kopState(KOP, {mode:"RUN"}));
  const reader = f.window.SentinelKopSource;
  const before = await exportedProject(f);
  const doc = JSON.parse(kopMapExample);
  const r = doc.graph.rungs[0];
  r.coil = "s5.q0";
  r.sections[0].branches[0].push({operand:"s5.i0",negated:true});
  r.sections[0].branches[0][0].operand = "sTaRt";
  doc.addresses.push(...Array.from({length:16}, (_,i) => 10+i));
  for (let i=0; i<252; i++) doc.symbols.push({name:"Frei"+i, address:10+(i>>4), port:"I", bit:i%16});
  doc.symbols.reverse();
  const text = JSON.stringify(doc);
  const selection = reader.read(text.padEnd(65536));
  assert.deepEqual([...selection.inputs], ["Start","Freigabe","Hand","Sperre"]);
  assert.deepEqual(Array.from(selection.symbols,s=>s.name), [...selection.inputs, "Lampe"]);
  selection.symbols[0].name = "Geändert";
  assert.equal(reader.read(text).symbols[0].name, "Start");
  assert.throws(()=>reader.read(text.padEnd(65537)), /64 KiB/);
  assert.deepEqual(await exportedProject(f), before);
  assert.deepEqual(f.posts(), []);
});

test("KOP-Kanaldatei: Dateifehler, direkte Kanäle ohne Alias und 13 Eingänge ablehnen", async () => {
  const f = await kopFixture(), read = f.window.SentinelKopSource.read;
  for (const text of [kopMapExample.replace('"version": 3','"version": 3.0'),
    kopMapExample.replace('"coil":','"coil":"Lampe","coil":'),
    kopMapExample.replace('"negated": false','"negated": 0'),
    kopMapExample.replace('"operand": "Start"','"operand": "Lampe"'),
    kopMapExample.replace('"program": ""','"program": "text"'),
    kopMapExample.replace('"port": "I"','"port": "Q"'),
    "\ufeff"+kopMapExample, readFileSync(join(__dirname, "../..","examples","symbolik.json"), "utf8")])
    assert.throws(()=>read(text));
  assert.throws(()=>read(JSON.stringify(v3(KOP))),/fehlt ein Symbol/);
  const doc = JSON.parse(kopMapExample);
  const r = doc.graph.rungs[0];
  doc.graph.rungs.push({...r, coil:"S5.Q0"});
  assert.throws(()=>read(JSON.stringify(doc)),/bereits als Spule/);
  doc.graph.rungs.pop();
  for(let i=4; i<13; i++) {
    doc.symbols.push({name:"Input"+i, address:5, port:"I", bit:i});
    r.sections.push({branches:[[{operand:"Input"+i,negated:false}]]});
    if(i===11) assert.equal(read(JSON.stringify(doc)).inputs.length,12);
  }
  assert.throws(()=>read(JSON.stringify(doc)),/höchstens 12/);
  assert.deepEqual(f.posts(), []);
});

async function kopMappingPanel({fup = false, sfc = false} = {}) {
  const f = sfc ? await sfcFixture() : fup ? await fupFixture() : await kopFixture();
  const {htmlDocument} = require("./support/offline-dom.cjs");
  const pm = require("../../web/profile-map.js");
  const {createHash} = require("node:crypto");
  const files = [], dialogs = [], requests = [];
  const {document} = htmlDocument(readFileSync(join(__dirname, "../..","web","index.html"),"utf8"),
    name=>()=>assert.fail(name), a=>files.push(a.download));
  const field = name=>document.getElementById("pm-"+name);
  const browser = Object.assign(new EventTarget(), {
    SentinelKopSource:f.window.SentinelKopSource, SentinelFupSource:f.window.SentinelFupSource,
    SentinelSfcSource:f.window.SentinelSfcSource,
    yes:true, Blob, AbortSignal,
    confirm(text){ dialogs.push(text); return this.yes; },
    URL:{createObjectURL(blob){ browser.saved=blob; return "blob:test"; }, revokeObjectURL(){}},
    setTimeout(){},
    crypto:{subtle:{digest: (_, data)=>createHash("sha256").update(data).digest()}},
    fetch(url,options){ return new Promise(resolve=>requests.push({url,options,resolve})); }
  });
  const plan = JSON.parse(kopMapChannels);
  const listeners = [];
  document.createElementNS = (ns, tag) => document.createElement(tag);
  const draft = {getPlan:()=>structuredClone(plan),onChange:fn=>listeners.push(fn),
    originalProfile:require("../../web/dp-profile.js").originalProfile,
    recordedExport:require("../../web/dp-profile.js").recordedExport};
  const notify = (type="plan")=>listeners.forEach(fn=>fn(type));
  pm.mount(document.getElementById("mp-map"),draft,browser);
  const edit = (name,value)=>{
    field(name).value=value;
    field(name).dispatchEvent(new Event("change"));
  };
  const pick = async (id,text)=>{
    field(id).files = [typeof text==="string" ? new Blob([text]) : text];
    field(id).dispatchEvent(new Event("change"));
    await flush();
  };
  return {f, document, field, browser, plan, files, dialogs, requests, notify, edit, pick};
}

test("KOP-Kanaldatei: bei Planwechsel sperren und nach Wiederherstellung auf Terminal verweisen", async () => {
  const {field, plan, pick, notify, requests, files} = await kopMappingPanel();
  await pick("source-kop",kopMapExample);
  await pick("file",kopMapChannels);
  assert.equal(field("links").children.length,5,field("status").textContent);
  plan.stations.reverse();
  notify();
  assert.ok(field("edit").hidden && field("check").disabled);
  field("save").click();
  assert.deepEqual(files,[]);
  plan.stations.reverse();
  notify();
  assert.ok(!field("edit").hidden && field("check").disabled && field("check").hidden);
  assert.match(field("status").textContent,/Terminal/);
  assert.deepEqual(requests,[]);
});

async function openV2Mapping(panel, options = {}) {
  const {field, pick, requests} = panel;
  const sha = text => require("node:crypto").createHash("sha256").update(text).digest("hex");
  const source = options.project ?? readFileSync(join(__dirname, "../..","examples","symbolik.json"), "utf8");
  const mapping = options.mapping ?? readFileSync(join(__dirname, "../..","examples","mischprofil.kanaele.json"), "utf8");
  await pick("source", source);
  await pick("file", mapping);
  field("check").click();
  const request = requests.at(-1);
  assert.equal(request.url, "/api/profile-map-preview");
  assert.deepEqual(JSON.parse(request.options.body), {source,mapping});
  const target = JSON.stringify({format:"sentinel-dp-shadow", master:0, program:options.program ?? "S6.Q15 := S7.I31;\n",
    stations:JSON.parse(mapping).stations, version:1});
  const review = sha(["sentinel-profile-export-v1",sha(source),sha(mapping),sha(target)].join("\n"));
  const at_zero = [0,0,null], zero_sha256 = sha("sentinel-profile-zero-v1\n"+review+"\n"+JSON.stringify(at_zero));
  return async ()=>{
    request.resolve({ok:true, json:async ()=>({target, review, at_zero, zero_sha256})});
    await flush();
  };
}

test("V2-Einzelrevision: Wechsel zu KOP oder FUP entwertet die vorbereitete Datei", async () => {
  for (const language of ["kop", "fup"]) {
    const panel = await fupMappingPanel();
    const {field, pick, requests, files} = panel;
    const answer = await openV2Mapping(panel);
    await answer();
    field("prepare").click();
    await flush();
    assert.equal(field("download").disabled, false);
    await pick("source-" + language, language === "kop" ? kopMapExample : fupMapExample);
    await pick("file", language === "kop" ? kopMapChannels : fupMapChannels);
    assert.ok(!field("bundle").hidden && field("review").hidden);
    assert.ok(field("prepare").disabled && field("download").disabled);
    assert.equal(field("revision-status").textContent, "");
    field("download").click();
    assert.equal(requests.length, 1);
    assert.deepEqual(files, []);
  }
});

test("KOP-Kanaldatei: abgebrochene Dateiauswahl belässt V2-Prüfung, echter Wechsel trennt V2", async () => {
  const panel = await kopMappingPanel();
  const {field,pick,requests} = panel;
  const answer = await openV2Mapping(panel);
  await answer();
  assert.equal(field("review").hidden, false);
  field("open-kop").click();
  field("source-kop").dispatchEvent(new Event("cancel"));
  assert.equal(field("review").hidden, false);
  assert.equal(field("inputs").children.length, 1);
  await pick("source-kop",kopMapExample);
  assert.ok(field("review").hidden && field("check").disabled);
  assert.equal(field("inputs").children.length,0);
  assert.equal(field("program").textContent,"");
  assert.equal(field("links").children.length,0);
  assert.equal(requests.length,1);
});

test("KOP-Kanaldatei: Teilentwurf, explizite Bitwahl, Lösen und Wiederöffnen ohne Server", async () => {
  const {field, document, pick, browser, files, edit, requests} = await kopMappingPanel();
  await pick("source-kop",kopMapExample);
  const channels = JSON.parse(kopMapChannels);
  assert.equal(document.activeElement,field("symbol"));
  assert.equal(field("symbol").value,"");
  assert.match(field("kop-state").textContent,/Noch offen: Start, Freigabe, Hand, Sperre, Lampe/);
  assert.ok(field("kop-next").hidden);
  assert.equal(field("save").textContent,"Kanalentwurf herunterladen");
  for (const {symbol,address,port,bit} of channels.links) {
    edit("symbol",symbol);
    assert.equal(field("station").value,"");
    if (port==="Q") assert.ok(!field("station").children.some(row=>row.value==="7"));
    edit("station",String(address));
    const bits = field("bits").children;
    if (symbol==="Hand") assert.ok(bits[31].disabled);
    assert.equal(bits[bit].getAttribute("aria-label"),symbol+" mit S"+address+"."+port+bit+" verbinden");
    bits[bit].click();
    if (symbol==="Start") {
      field("save").click();
      const draft = await browser.saved.text();
      assert.deepEqual(JSON.parse(draft), {...channels, links:channels.links.slice(0,1)});
      field("links").querySelector("button").click();
      assert.equal(field("links").children.length,0);
      await pick("file",draft);
      assert.equal(field("links").children.length,1);
    }
  }
  assert.equal(document.activeElement,field("save"));
  assert.equal(field("kop-next").hidden,false);
  assert.match(field("kop-inputs").textContent,/Start, Freigabe, Hand, Sperre · 16 Eingangsbilder/);
  assert.match(field("links").textContent,/Lampe · S5.Q0 → S6.Q15/);
  field("save").click();
  assert.deepEqual(JSON.parse(await browser.saved.text()),channels);
  await pick("file",kopMapChannels);
  field("save").click();
  assert.equal(await browser.saved.text(),kopMapChannels);
  assert.deepEqual(files,Array(3).fill("kontaktplan.kanaele.json"));
  field("check").dispatchEvent(new Event("click"));
  field("run-probe").click();
  assert.deepEqual(requests,[]);
});

test("KOP-Kanaldatei: falsche Bindung und widersprüchliche Links lassen den Entwurf unangetastet", async () => {
  const {field, pick, browser, requests} = await kopMappingPanel();
  await pick("source-kop",kopMapExample);
  await pick("file",kopMapChannels);
  const map = JSON.parse(kopMapChannels);
  for (const alter of [
    m=>m.stations.reverse(), m=>m.stations[0].ident=21, m=>m.master=1,
    m=>m.links[0].bit=32, m=>m.links.at(-1).address=7, m=>m.links.at(-1).port="I",
    m=>m.links[1].symbol="Start", m=>m.links[2].bit=31, m=>m.links[0].symbol="start",
    m=>m.links.push({symbol:"Unbenutzt",address:7,port:"I",bit:1}),
  ]) {
    const changed = structuredClone(map);
    alter(changed);
    await pick("file",JSON.stringify(changed));
    assert.equal(field("status").dataset.error,"true");
    field("save").click();
    assert.equal(await browser.saved.text(),kopMapChannels);
  }
  browser.yes=false;
  await pick("source-kop",kopMapExample+" ");
  assert.match(field("status").textContent,/Nicht übernommen/);
  assert.equal(field("links").children.length,5);
  browser.yes=true;
  await pick("source-kop",kopMapExample.replaceAll("\n","\r\n"));
  await pick("file",kopMapChannels);
  assert.match(field("status").textContent,/exakten Projektdatei/);
  assert.equal(field("links").children.length,0);
  assert.deepEqual(requests,[]);
});

test("KOP-Kanaldatei: spätes V2-Ergebnis, überholte Dateilesung und SHA-Berechnung", async () => {
  const panel = await kopMappingPanel();
  const {field, pick, browser, plan, notify, requests, files} = panel;
  const answer = await openV2Mapping(panel);
  let deliver;
  await pick("source-kop",{size:1,arrayBuffer:()=>new Promise(resolve=>{deliver=resolve;})});
  await answer();
  assert.ok(field("edit").hidden && field("review").hidden && field("check").disabled);
  field("save").click();
  assert.deepEqual(files,[]);
  await pick("source-kop",kopMapExample);
  await pick("file",kopMapChannels);
  deliver(Buffer.from(kopMapExample+" "));
  await flush();
  assert.equal(field("links").children.length,5);
  browser.crypto.subtle.digest=()=>new Promise(resolve=>{deliver=resolve;});
  await pick("source-kop",kopMapExample);
  assert.ok(field("edit").hidden);
  plan.master=1;
  notify();
  deliver(new Uint8Array(32));
  await flush();
  plan.master=0;
  notify();
  assert.equal(field("links").children.length,5);
  browser.crypto={};
  await pick("source-kop",kopMapExample);
  assert.match(field("status").textContent,/SHA-256 fehlt/);
  assert.equal(requests.length,1);
  assert.ok(field("review").hidden && field("check").disabled);
});

const fupMapExample = readFileSync(join(__dirname, "../..", "examples", "funktionsplan.json"), "utf8");
const fupMapChannels = readFileSync(join(__dirname, "../..", "examples", "funktionsplan.kanaele.json"), "utf8");
const fupMappingPanel = () => kopMappingPanel({fup:true});

function fupInputs(count) {
  const draft = v4(structuredClone(FUP));
  const {nodes, wires} = draft.graph;
  nodes.length = wires.length = 0;
  let previous;
  const add = (type,operand) => {
    const id = nodes.length + 1;
    nodes.push({id,type,x:id%16,y:Math.floor(id/16),operand});
    return id;
  };
  for (let bit=0; bit<count; bit++) {
    const name = "Sensor"+bit;
    draft.symbols.push({name,address:5,port:"I",bit});
    const input = add("IN",name);
    if (!bit) previous = input;
    else {
      const to = add("AND");
      wires.push({from:previous,to,pin:0},{from:input,to,pin:1});
      previous = to;
    }
  }
  draft.symbols.push({name:"Lampe",address:5,port:"Q",bit:0});
  wires.push({from:previous,to:add("OUT","Lampe"),pin:0});
  return JSON.stringify(draft);
}

test("FUP-Kanaldatei: abgelehnte Übernahme bewahrt abgeschlossene V2-Vorschau ohne erneuten Versand", async () => {
  const panel = await fupMappingPanel();
  const {field, pick, browser, requests} = panel;
  const answer = await openV2Mapping(panel);
  await answer();
  assert.equal(field("review").hidden,false);
  const proof = field("hashes").textContent;
  field("inputs").children[0].click();
  browser.yes=false;
  await pick("source-fup",fupMapExample);
  assert.match(field("status").textContent,/Nicht übernommen/);
  assert.equal(field("review").hidden,false);
  assert.equal(field("hashes").textContent,proof);
  assert.equal(field("inputs").children[0].getAttribute("aria-pressed"),"true");
  assert.equal(requests.length,1);
});

test("FUP-Kanaldatei: 12 Eingänge prüfbar, 13 nur als gekennzeichneter Entwurf", async () => {
  const {field, pick, browser, edit, files, requests} = await fupMappingPanel();
  await pick("source-fup",fupInputs(12));
  assert.match(field("kop-inputs").textContent,/4096 Eingangsbilder/);
  await pick("source-fup",fupInputs(13));
  assert.match(field("kop-inputs").textContent,/13 Eingänge.*höchstens 12/);
  for (let bit=0; bit<=13; bit++) {
    edit("symbol",bit===13?"Lampe":"Sensor"+bit);
    edit("station","5");
    field("bits").children[bit].click();
  }
  assert.equal(field("links").children.length,14);
  assert.ok(field("graph").hidden && field("graph-check").disabled);
  assert.ok(field("kop-next").hidden && field("check").disabled);
  assert.equal(field("command").textContent,"");
  assert.equal(field("save").textContent,"Kanalentwurf herunterladen");
  field("save").click();
  assert.deepEqual(files,["funktionsplan.kanaele.json"]);
  assert.match(field("status").textContent,/nicht prüfbar/);
  assert.equal(JSON.parse(await browser.saved.text()).links.length,14);
  assert.deepEqual(requests,[]);
});

test("FUP-Kanaldatei: Abzweig hinter NOT zeigt beide erreichbaren Ausgänge", async () => {
  const {field, pick, edit} = await fupMappingPanel();
  const draft = JSON.parse(fupMapExample);
  draft.symbols.push({name:"Anzeige",address:5,port:"Q",bit:1});
  draft.graph.nodes = [draft.graph.nodes[0],draft.graph.nodes[3],draft.graph.nodes[7],
    {id:9,type:"OUT",x:4,y:3,operand:"Anzeige"}];
  draft.graph.wires = [{from:1,to:4,pin:0},{from:4,to:8,pin:0},{from:4,to:9,pin:0}];
  await pick("source-fup",JSON.stringify(draft));
  edit("symbol","Wahl");
  assert.match(field("pins").textContent,/IN #1 → #4 · Pin 0.*OUT #8, #9/);
});

test("FUP-Kanaldatei: nur benutzte Signale in Maskenreihenfolge, Original und RUN unverändert", async () => {
  const f = await fupFixture(fupState(FUP,{mode:"RUN"}));
  const read = f.window.SentinelFupSource.read;
  const before = await exportedProject(f);
  const doc = JSON.parse(fupMapExample);
  doc.graph.nodes[0].operand = "s5.i0";
  doc.graph.nodes[1].operand = "wAhL";
  doc.graph.nodes[2].operand = "s9.i15";
  doc.graph.nodes[7].operand = "lampe";
  doc.graph.nodes.reverse();
  doc.graph.wires.reverse();
  doc.addresses.unshift(9);
  doc.symbols.push({name:"Hand",address:9,port:"I",bit:15});
  doc.addresses.push(...Array.from({length:16}, (_,i) => 10+i));
  for (let i=0; i<252; i++) doc.symbols.push({name:"Frei"+i, address:10+(i>>4), port:"I", bit:i%16});
  doc.symbols.reverse();
  const text = JSON.stringify(doc);
  const result = read(text.padEnd(65536));
  assert.deepEqual([...result.inputs],["Wahl","Hand"]);
  assert.deepEqual(Array.from(result.symbols,s=>s.name),["Wahl","Hand","Lampe"]);
  assert.match(result.connections.get("S5.I0"),/IN #2.*IN #1/);
  assert.throws(()=>read(text.padEnd(65537)),/64 KiB/);
  assert.deepEqual(await exportedProject(f),before);
  assert.deepEqual(f.posts(),[]);
});

test("FUP-Kanaldatei: vollständige Verdrahtung und Aliase verlangen, Entwurf im Editor weiter öffnen", async () => {
  const f = await fupFixture();
  const read = f.window.SentinelFupSource.read;
  for (const text of [kopMapExample, "\ufeff"+fupMapExample, fupMapExample.replace('"id":1','"id":1.0'),
    fupMapExample.replace('"id":1','"id":1,"id":1'), JSON.stringify(v4())]) {
    assert.throws(()=>read(text));
  }
  for (const mutate of [
    d=>d.graph.wires.pop(),
    d=>d.graph.nodes.push({id:9,type:"IN",x:7,y:2,operand:"Wahl"}),
    d=>d.graph.wires[0].pin=1,
    d=>d.graph.wires[0].from=7,
    d=>d.graph.wires.push(d.graph.wires[0]),
    d=>d.graph.nodes[0].operand="Lampe",
    d=>d.graph.nodes[0].operand="S5.I4",
    d=>d.symbols.push({name:"Reserviert",address:6,port:"I",bit:3}),
    d=>{d.graph.nodes.push({id:9,type:"OUT",x:7,y:2,operand:"S5.Q0"});
        d.graph.wires.push({from:7,to:9,pin:0});},
  ]) {
    const doc = JSON.parse(fupMapExample);
    mutate(doc);
    assert.throws(()=>read(JSON.stringify(doc)));
  }
  const draft = JSON.parse(fupMapExample);
  draft.graph.wires.pop();
  assert.throws(()=>read(JSON.stringify(draft)),/Block 8, Pin 0/);
  await f.importProject(draft);
  assert.match(f.$("fup-editor").textContent,/Unfertiger Entwurf/);
  assert.deepEqual(await exportedProject(f),draft);
  assert.deepEqual(f.posts(),[]);
});

test("FUP-Kanaldatei: explizite Verbindung, Teilentwurf und erneute Freigabe von I31", async () => {
  const {field, document, pick, browser, edit, requests} = await fupMappingPanel();
  await pick("source-fup",fupMapExample);
  const channels = JSON.parse(fupMapChannels);
  assert.equal(document.activeElement,field("symbol"));
  assert.match(field("kop-state").textContent,/Noch offen: Wahl, Links, Rechts, Lampe/);
  assert.equal(field("command").textContent,"");
  for (const {symbol,address,port,bit} of channels.links) {
    edit("symbol",symbol);
    assert.equal(field("station").value,"");
    if (port==="Q") assert.ok(!field("station").children.some(row=>row.value==="7"));
    edit("station",String(address));
    const bits = field("bits").children;
    if (symbol==="Rechts") assert.ok(bits[31].disabled);
    if (symbol==="Wahl") assert.match(field("pins").textContent,/#4 · Pin 0, #5 · Pin 0/);
    bits[bit].click();
    if (symbol==="Wahl") {
      field("save").click();
      const draft = await browser.saved.text();
      assert.deepEqual(JSON.parse(draft), {...channels, links:channels.links.slice(0,1)});
      field("links").querySelector("button").click();
      edit("symbol","Wahl");
      edit("station","7");
      assert.ok(!field("bits").children[31].disabled);
      await pick("file",draft);
    }
  }
  assert.equal(document.activeElement,field("save"));
  assert.match(field("command").textContent,/--fup PROJEKT.json funktionsplan.kanaele.json$/);
  assert.match(field("kop-state").textContent,/noch nicht geprüft/);
  field("save").click();
  assert.deepEqual(JSON.parse(await browser.saved.text()),channels);
  field("check").dispatchEvent(new Event("click"));
  field("run-probe").dispatchEvent(new Event("click"));
  assert.deepEqual(requests,[]);
});

test("FUP-Kanaldatei: exakte Datei und Reihenfolge, ungültige Zuordnungen ersetzen keine Links", async () => {
  const {field,pick,browser,plan,notify,requests} = await fupMappingPanel();
  await pick("source-fup",fupMapExample);
  await pick("file",fupMapChannels);
  for (const mutate of [
    m=>m.stations.reverse(), m=>m.stations[2].ident=23, m=>m.master=1,
    m=>m.links[0].bit=32, m=>m.links.at(-1).address=7, m=>m.links.at(-1).port="I",
    m=>m.links[1].symbol="Wahl", m=>m.links[2].bit=31, m=>m.links[0].symbol="wahl",
    m=>m.links.push({symbol:"Unbenutzt",address:7,port:"I",bit:1}),
  ]) {
    const map = JSON.parse(fupMapChannels);
    mutate(map);
    await pick("file",JSON.stringify(map));
    assert.equal(field("status").dataset.error,"true");
    field("save").click();
    assert.equal(await browser.saved.text(),fupMapChannels);
  }
  plan.stations.reverse();
  notify();
  assert.ok(field("edit").hidden && field("save").disabled);
  plan.stations.reverse();
  notify();
  assert.match(field("status").textContent,/FUP-Prüfung am Terminal/);
  await pick("source-fup",fupMapExample+" ");
  await pick("file",fupMapChannels);
  assert.match(field("status").textContent,/exakten Projektdatei/);
  assert.equal(field("links").children.length,0);
  assert.deepEqual(requests,[]);
});

test("FUP-Kanaldatei: V2-Probe, Datei und SHA überholt, Wechsel FUP → KOP → V2", async () => {
  const panel = await fupMappingPanel();
  const {field,pick,browser,requests,notify,plan} = panel;
  const answer = await openV2Mapping(panel);
  await answer();
  field("open-fup").click();
  field("source-fup").dispatchEvent(new Event("cancel"));
  assert.ok(!field("review").hidden);
  field("run-probe").click();
  assert.equal(requests[1].url,"/api/profile-map-probe");
  let deliver;
  await pick("source-fup",{size:1,arrayBuffer:()=>new Promise(resolve=>{deliver=resolve;})});
  requests[1].resolve({ok:false,json:async()=>({error:"veraltet"})});
  await pick("source-fup",fupMapExample);
  await pick("file",fupMapChannels);
  deliver(Buffer.from(fupMapExample+" "));
  await flush();
  assert.equal(field("links").children.length,4);
  assert.equal(field("probe-status").textContent,"");
  assert.ok(field("review").hidden && field("check").disabled);
  const crypto = browser.crypto;
  browser.crypto={subtle:{digest:()=>new Promise(resolve=>{deliver=resolve;})}};
  await pick("source-fup",fupMapExample);
  plan.master=1;
  notify();
  deliver(new Uint8Array(32));
  await flush();
  plan.master=0;
  notify();
  assert.equal(field("links").children.length,4);
  browser.crypto={};
  await pick("source-fup",fupMapExample);
  assert.match(field("status").textContent,/SHA-256 fehlt/);
  browser.crypto=crypto;
  await pick("source-kop",kopMapExample);
  await pick("file",kopMapChannels);
  assert.match(field("command").textContent,/--kop /);
  assert.equal(field("links").querySelector("small"),null);
  const later = await openV2Mapping(panel);
  await pick("source-fup",fupMapExample);
  await later();
  assert.ok(field("review").hidden && field("check").disabled);
  assert.equal(field("hashes").textContent,"");
  assert.equal(requests.length,3);
  assert.ok(requests.every(r=>JSON.parse(JSON.parse(r.options.body).source).version===2));
});

test("FUP-Kanaldatei: zweiter abgebrochener Grafikdialog beendet nur die Lesung", async () => {
  const panel = await fupMappingPanel();
  const {field,pick,requests} = panel;
  const answer = await openV2Mapping(panel);
  await answer();
  const proof = field("hashes").textContent;
  let deliver;
  await pick("source-fup",{size:1,arrayBuffer:()=>new Promise(resolve=>{deliver=resolve;})});
  assert.equal(field("review").hidden,true);
  field("open-fup").click();
  field("source-fup").dispatchEvent(new Event("cancel"));
  deliver(Buffer.from(fupMapExample));
  await flush();
  assert.equal(field("review").hidden,false);
  assert.equal(field("hashes").textContent,proof);
  assert.equal(requests.length,1);
});

test("Grafikziel: abgelehnter Wechsel beendet laufende Paketprüfung, nicht die V2-Vorschau", async () => {
  const panel = await fupMappingPanel();
  const {field, browser, pick, requests} = panel;
  const answer = await openV2Mapping(panel);
  await answer();
  const hashes = field("hashes").textContent;
  const digest = browser.crypto.subtle.digest;
  let finish;
  browser.crypto.subtle.digest = (...args) => new Promise(resolve=>{finish=()=>resolve(digest(...args));});
  const line = field("package-line");
  line.value = ["SENTINEL-MISCHPAKET 1","b".repeat(32),...Array(4).fill("a".repeat(64))].join(" ");
  line.dispatchEvent(new Event("input"));
  field("package-check").click();
  assert.ok(field("package-check").disabled);
  browser.crypto.subtle.digest = digest;
  browser.yes = false;
  await pick("source-kop",kopMapExample);
  finish();
  await flush();
  assert.equal(field("review").hidden,false);
  assert.equal(field("hashes").textContent,hashes);
  assert.equal(field("package-status").textContent,"");
  assert.ok(!field("package-check").disabled);
  assert.equal(requests.length,1);
});

const graphDigest = data => require("node:crypto").createHash("sha256").update(data).digest("hex");
function graphLine({language="FUP", id="a".repeat(32), project=fupMapExample, mapping=fupMapChannels,
                    generated="neu", profile=generated, target=generated}={}) {
  const values = [project,mapping,generated,profile,target].map(graphDigest);
  const text = ["SENTINEL-GRAFIKZIEL 1",language,id,...values].join(" ");
  return text+" "+graphDigest(text);
}

function bundleLine({language="FUP", id="a".repeat(32), project=fupMapExample,
                     mapping=fupMapChannels, target="Export"} = {}) {
  const values = [project,mapping,target].map(graphDigest);
  const body = ["SENTINEL-GRAFIKPAKET","1",language,id,...values].join(" ");
  return body+" "+graphDigest(body);
}

const graphicRecords = [
  ["kop",kopMapExample,kopMapChannels,"kontaktplan","{\"format\":\"sentinel-dp-shadow\",\"master\":0,\"program\":\"S6.Q15 := S7.I31 AND (S5.I0 OR S7.I16) AND NOT S6.I15;\\n\",\"stations\":[{\"address\":5,\"ident\":23},{\"address\":6,\"ident\":23},{\"address\":7,\"ident\":21}],\"version\":1}"],
  ["fup",fupMapExample,fupMapChannels,"funktionsplan","{\"format\":\"sentinel-dp-shadow\",\"master\":0,\"program\":\"S6.Q15 := S7.I31 AND S5.I0 OR NOT S7.I31 AND S7.I16;\\n\",\"stations\":[{\"address\":5,\"ident\":23},{\"address\":6,\"ident\":23},{\"address\":7,\"ident\":21}],\"version\":1}"],
].map(([language, project, mapping, stem, target]) => ({language, project, mapping, target,
  text:readFileSync(join(__dirname, "../..","examples",stem+".verlauf.txt"),"utf8")}));

async function openGraphicHistory(panel, record) {
  const {pick,field} = panel;
  await pick("source-"+record.language,record.project);
  assert.ok(field("past").hidden);
  await pick("file",record.mapping);
  assert.ok(!field("past").hidden,field("status").textContent);
  const p = key => field("past-"+key);
  const paste = text => {
    p("text").value = text;
    p("text").dispatchEvent(new Event("input"));
  };
  const show = async text => {
    paste(text);
    assert.ok(!p("load").disabled && p("view").hidden);
    p("load").click();
    await flush();
    assert.equal(panel.document.activeElement,p("status"));
  };
  paste(record.text);
  assert.ok(p("load").disabled);
  await pick("bundle-file",record.target);
  return {p,paste,show};
}

// Referenz unabhängig vom Browser-Erzeuger, einschließlich beider Belegzeilen.
function revisionExample(language, options = {}) {
  const v2 = language === "V2";
  const record = graphicRecords.find(row => row.language === language.toLowerCase());
  const sample = name => readFileSync(join(__dirname,"../..","examples",name),"utf8");
  const project = options.project ?? (v2 ? sample("symbolik.json") : record.project);
  const mapping = options.mapping ?? (v2 ? sample("mischprofil.kanaele.json") : record.mapping);
  const target = options.target ?? (v2 ? JSON.stringify({format:"sentinel-dp-shadow", master:0,
    program:"S6.Q15 := S7.I31;\n",stations:JSON.parse(mapping).stations,version:1}) : record.target);
  const stem = language === "KOP" ? "kontaktplan" : "funktionsplan";
  const source = v2 ? {"mischprofil.kanaele.json":mapping, "mischprofil.shadow.json":target, "projekt.json":project}
    : {[stem+".json"]:project, [stem+".kanaele.json"]:mapping, "mischprofil.shadow.json":target};
  const format = "sentinel-dp-" + (v2 ? "" : language.toLowerCase()+"-") + "package-revision";
  const payload = {created_utc:"2026-03-01T18:17:12.123456Z",format,label:"Prüfung",number:256,
    sha256:graphDigest(JSON.stringify(source)),source,version:1,...options.fields};
  const original = JSON.stringify({checksum:graphDigest(JSON.stringify(payload)),...payload}, null, 2);
  const raw = options.modify ? options.modify(original) : original;
  const digest = graphDigest(raw);
  const rows = v2 ? [0,1,0].map((bit,i) => "#"+(i+1)+" +"+i*40+".000000 ms · S5 IW=0 berechnet=0 · S6 IW=0 berechnet="+
    (options.constant ? 0 : bit*32768)+" · S7 IW="+(bit*2147483648)+" keine Ausgänge") : record.text.trim().split("\n").slice(1,-1);
  const header = ["SENTINEL-MISCHLAUF 2","d".repeat(16),options.ram ?? "e".repeat(32),rows.length,
    graphDigest(target),graphDigest(target)].join(" ");
  const run = header + " " + graphDigest([header,...rows].join("\n"));
  const prefix = ["SENTINEL-REVISIONSLAUF 1",language,"0256",digest,graphDigest(project),graphDigest(mapping)].join(" ");
  const revision = prefix + " " + graphDigest(prefix+"\n"+run);
  const file = Object.assign(new Blob([raw]),{name:"0256.sentinel-rev"});
  return {file,digest,raw,rows,revision,run,text:[...rows,revision,run].join("\n")};
}

async function revisionPanel(language) {
  const panel = await fupMappingPanel();
  const {field,pick} = panel;
  if (language === "V2") {
    const answer = await openV2Mapping(panel);
    assert.ok(field("past").hidden);
    await answer();
  } else {
    await openGraphicHistory(panel,graphicRecords.find(row=>row.language===language.toLowerCase()));
  }
  assert.equal(field("past").hidden,false);
  const p = key => field("past-"+key);
  const edit = (name,value) => { p(name).value=value; p(name).dispatchEvent(new Event("input")); };
  const show = async ({file,digest,text}) => {
    await pick("past-revision",file);
    edit("hash",digest);
    edit("text",text);
    assert.ok(!p("load").disabled);
    p("load").click();
    await flush();
  };
  return {...panel,p,change:edit,show};
}

async function revisionWatchFixture(language="V2", example=revisionExample(language)) {
  const panel = await revisionPanel(language);
  const {p, field, pick, change, browser, requests} = panel;
  const w = name=>field("watch-"+name);
  const times = new Map();
  let tick=0, now=0;
  Object.assign(browser,{
    location:{protocol:"http:",hostname:"127.0.0.1"}, AbortController,
    Date:{now:()=>1700000000000+now}, performance:{now:()=>now},
    setTimeout(cb, delay) { times.set(++tick,{cb,due:now+delay}); return tick; },
    clearTimeout(id) { times.delete(id); },
  });
  async function advance(delta) {
    now+=delta;
    for (const [id,{cb,due}] of [...times]) if (due<=now && times.delete(id)) cb();
    await flush();
  }
  const button=w("toggle"), view=w("result"), state=w("state");
  const baseline=requests.length;
  assert.ok(button.disabled && view.hidden);
  await pick("past-revision",example.file);
  assert.ok(button.disabled);
  change("hash",example.digest);
  assert.equal(requests.length,baseline);
  const values={run:"a".repeat(16),phase:"NULL",scans:1,rounds:256,age_ns:0,
    same_revision:true,same_plan:true};
  const calls=()=>requests.slice(baseline);
  return {...panel,w,button,view,state,times,advance,example,values,calls,
    async start() { button.click(); await flush(); },
    async answer(data={},status=200,request=calls().at(-1)) {
      request.resolve({status,ok:status===200,arrayBuffer:async()=>new TextEncoder()
        .encode(typeof data==="string" ? data : JSON.stringify({...values,...data})).buffer});
      await flush();
    },
    empty() {
      assert.ok(view.hidden);
      for(const field of ["file","plan","info"]) assert.equal(w(field).textContent,"");
      assert.equal(times.size,0);
      assert.equal(button.textContent,"Revisionsstand abfragen");
    },
  };
}

test("Revisionsstand: erst auf Klick und nur zwei Hashes für V2, KOP und FUP",async()=>{
  for (const language of ["V2","KOP","FUP"]) {
    const f=await revisionWatchFixture(language);
    const {w,p,button,view,state,example,files}=f;
    assert.equal(button.disabled,false);
    await f.start();
    assert.equal(f.calls().length,1,state.textContent);
    const [{url,options}]=f.calls();
    assert.equal(url,"/api/shadow-revision");
    assert.deepEqual(JSON.parse(options.body),{revision_sha256:example.digest,
      plan_sha256:graphDigest(JSON.parse(example.raw).source["mischprofil.shadow.json"])});
    assert.deepEqual([options.method,options.mode,options.cache,options.redirect],
      ["POST","same-origin","no-store","error"]);
    assert.deepEqual(options.headers,{"Content-Type":"application/json"});
    await f.answer({same_revision:language!=="KOP"});
    assert.equal(view.hidden,false,state.textContent);
    assert.ok(w("file").textContent.startsWith(language+" · Revision 0256: "+(language==="KOP"?"abweichend":"gleich")));
    assert.equal(w("file").dataset.equal,String(language!=="KOP"));
    assert.match(w("plan").textContent,/Plan und ST: gleich/);
    assert.match(w("info").textContent,/1 von 256/);
    assert.ok(p("view").hidden);
    assert.deepEqual(files,[]);
    button.click();
    f.empty();
    assert.ok(options.signal.aborted);
    assert.equal(p("hash").value,example.digest);
  }
});

test("Revisionsstand: unpassende oder unvollständige Referenz bleibt lokal",async()=>{
  const ex=revisionExample("V2"), src=JSON.parse(ex.raw).source;
  for (const bad of [revisionExample("KOP"),revisionExample("V2",{project:src["projekt.json"]+" "}),
    revisionExample("V2",{mapping:src["mischprofil.kanaele.json"]+" "}),
    revisionExample("V2",{target:src["mischprofil.shadow.json"]+" "}),
    revisionExample("V2",{fields:{sha256:"d".repeat(64)}}),
    {...ex,digest:"0".repeat(64)}, {...ex,file:Object.assign(new Blob([ex.raw]),{name:"0000.sentinel-rev"})}]) {
    const f=await revisionWatchFixture("V2",bad);
    await f.start();
    assert.deepEqual(f.calls(),[]);
    f.empty();
    assert.equal(f.state.dataset.error,"true");
  }
  const f=await revisionWatchFixture("FUP");
  await f.pick("bundle-file",JSON.parse(f.example.raw).source["mischprofil.shadow.json"]+" ");
  await f.start();
  f.empty();
  assert.deepEqual(f.calls(),[]);
  f.field("bundle-open").click();
  assert.ok(f.button.disabled);
});

test("Revisionsstand: keine Profilantwort, Prozesswerte oder Ausweichroute akzeptieren",async()=>{
  for(const [data,code] of [[{same_file:true,same_revision:undefined},200],[{iw:1},200],
    [{same_plan:false},200],[{same_revision:0},200],[{scans:256},200],[{age_ns:300000000},200],
    [{},403],[{},404],[{},409]]) {
    const f=await revisionWatchFixture();
    await f.start();
    await f.answer(data,code);
    f.empty();
    assert.equal(f.state.dataset.error,"true");
    assert.deepEqual(f.calls().map(r=>r.url),["/api/shadow-revision"]);
  }
  for(const change of [f=>f.browser.location.hostname="192.0.2.1",f=>delete f.browser.crypto]) {
    const f=await revisionWatchFixture();
    change(f);
    await f.start();
    assert.deepEqual(f.calls(),[]);
    f.empty();
  }
});

test("Revisionsstand: Anfragezeit zählt, 503 nach Ergebnis löscht es, keine Verlängerung",async()=>{
  const f=await revisionWatchFixture();
  await f.start();
  await f.advance(90);
  await f.answer({age_ns:209000000});
  assert.equal(f.view.hidden,false);
  await f.advance(1);
  f.empty();
  await f.start();
  await f.advance(90);
  await f.answer({age_ns:210000000});
  f.empty();
  await f.start();
  await f.answer({},503);
  assert.match(f.state.textContent,/Warte/);
  await f.advance(99);
  assert.equal(f.calls().length,3);
  await f.advance(1);
  await f.answer({same_revision:false,same_plan:false});
  assert.equal(f.w("plan").dataset.equal,"false");
  await f.advance(100);
  await f.answer({},503);
  f.empty();
  await f.start();
  await f.answer();
  await f.advance(100);
  await f.answer();
  await f.advance(200);
  f.empty();
});

test("Revisionsstand: späte Antwortkörper, Submillisekunden und verzögerte Timer",async()=>{
  for (const [elapsed,age] of [[300,0],[90,210000000],[90,209999999]]) {
    const f=await revisionWatchFixture();
    await f.start();
    let finish;
    f.calls()[0].resolve({ok:true,status:200,arrayBuffer:()=>new Promise(resolve=>{finish=resolve;})});
    await flush();
    f.browser.performance.now=()=>elapsed;
    finish(new TextEncoder().encode(JSON.stringify({...f.values,age_ns:age})).buffer);
    await flush();
    f.empty();
    assert.ok(f.calls()[0].options.signal.aborted);
  }
  const f=await revisionWatchFixture();
  let paint;
  f.browser.requestAnimationFrame=cb=>{paint=cb;return 1;};
  f.browser.cancelAnimationFrame=()=>{paint=null;};
  await f.start();
  await f.answer({age_ns:100000001});
  assert.equal(f.view.hidden,false);
  assert.deepEqual([...f.times.values()].map(t=>t.due).sort(),[100,199]);
  const first=paint;
  first();
  assert.ok(paint && paint!==first);
  f.browser.performance.now=()=>200;
  paint();
  f.empty();
  assert.equal(paint,null);
  assert.equal(f.calls().length,1);
});

test("Revisionsstand: Projektbezug vor und nach jeder Antwort, Historie bleibt getrennt",async()=>{
  const f=await revisionWatchFixture();
  await f.show(f.example);
  const sequence=f.p("sequences").textContent;
  await f.start();
  const old=f.calls()[0];
  f.button.click();
  await f.start();
  await f.answer();
  await f.answer({same_revision:false},200,old);
  assert.equal(f.w("file").dataset.equal,"true");
  assert.ok(!f.p("view").hidden && f.p("sequences").textContent===sequence);
  f.p("clear").click();
  f.empty();
  assert.ok(f.button.disabled && f.p("view").hidden);
  for(const mutate of [g=>g.p("hash").value="0".repeat(64),g=>g.p("revision").files=[],
      g=>g.field("bundle-file").files=[],g=>g.plan.stations.reverse(),g=>g.notify(),
      g=>g.browser.dispatchEvent(new Event("offline"))]) {
    const g=await revisionWatchFixture("KOP");
    await g.start();
    await g.answer();
    await g.advance(100);
    mutate(g);
    await g.answer({scans:2});
    g.empty();
    assert.ok(g.calls().at(-1).options.signal.aborted);
  }
});

test("Revisionsstand: Änderung während des Einlesens und Abbruch nach 15 Sekunden",async()=>{
  for(const cause of ["hash","clear","time"]) {
    let release;
    const ex=revisionExample("V2"), file=ex.file;
    const f=await revisionWatchFixture("V2",{...ex,file:{name:file.name,size:file.size,
      arrayBuffer:()=>new Promise(resolve=>{release=resolve;})}});
    await f.start();
    assert.ok(release);
    if(cause==="hash") f.change("hash","a".repeat(64));
    if(cause==="clear") f.p("forget").click();
    if(cause==="time") await f.advance(15000);
    f.empty();
    release(await file.arrayBuffer());
    await flush();
    assert.deepEqual(f.calls(),[]);
  }
});

test("Revisionslauf: ST, KOP, FUP nur lokal und bytegenau; Rückmeldung und Löschen",async()=>{
  for (const language of ["V2","KOP","FUP"]) {
    const {p,show,field,requests,files,edit} = await revisionPanel(language);
    const example = revisionExample(language);
    await show({...example,text:example.text.replaceAll("\n","\r\n")+"\r\n"});
    assert.equal(p("view").hidden,false,p("status").textContent);
    assert.match(p("status").textContent,new RegExp(language+" · Revision 0256"));
    assert.match(p("status").textContent,/kein Abschlussnachweis.*nicht nachgerechnet/);
    assert.equal(p("round").children.length,language==="V2" ? 3 : 6);
    assert.match(p("sequences").textContent,language==="V2" ? /Start · 010\nLampe · 010/ :
      language==="KOP" ? /Lampe · 010100/ : /Lampe · 011010/);
    edit("past-contact","63");
    p("next").click();
    assert.equal(p("round").value,"1");
    assert.match(p("values").textContent,/S7\.I31 = 1.*Nullvorgabe/);
    assert.equal(requests.length,language==="V2" ? 1 : 0);
    assert.deepEqual(files,[]);
    p("clear").click();
    assert.ok(p("view").hidden && !p("chart").children.length);
    assert.equal(p("hash").value,"");
    assert.equal(p("revision").files.length,0);
    assert.equal(p("text").value,"");
    assert.equal(field("review").hidden,language!=="V2");
  }
});

test("Revisionslauf: keine Spur bei vertauschten Dateien, Prüfsummen, Zeiten oder Belegen",async()=>{
  const {show,p,requests,browser} = await revisionPanel("V2");
  const good = revisionExample("V2");
  const {digest,text,run,revision,rows} = good;
  const modified = options=>revisionExample("V2",options);
  const project = readFileSync(join(__dirname,"../..","examples","symbolik.json"),"utf8");
  const mapping = readFileSync(join(__dirname,"../..","examples","mischprofil.kanaele.json"),"utf8");
  for (const bad of [{digest:""},{digest:digest.toUpperCase()},{digest:"a".repeat(64)},
    {file:{name:"0256.sentinel-rev",size:524289}},{file:{name:"0001.sentinel-rev",size:12}},
    {file:{name:"0256.sentinel-rev",size:2,arrayBuffer:async()=>new ArrayBuffer(1)}},
    {file:{name:"0256.sentinel-rev",size:1,arrayBuffer:async()=>{throw Error("intern");}}},
    {file:modified({fields:{label:"Andere"}}).file},
    {text:text.replace("+40.", "+41.")},{text:text.replace("IW=0","IW=1")},
    {text:[...rows,run].join("\n")},{text:[...rows,run,revision].join("\n")},
    {text:text.replace("MISCHLAUF 2","MISCHLAUF 1")},{text:text.replace("0256","0000")},
    {text:text.replace(" 0256 "," 0257 ")},{text:text.replace("REVISIONSLAUF 1","REVISIONSLAUF 2")},
    {text:text+"\n\n"},{text:"x".repeat(65537)},modified({ram:"-"}),
    modified({project:project+" "}), modified({mapping:mapping+"\n"}),modified({target:"{}"}),
    modified({fields:{number:1}}),modified({fields:{created_utc:"2025-02-29T11:00:00Z"}}),
    modified({fields:{label:"\u202e"}}),modified({fields:{foo:1}}),modified({fields:{sha256:digest}}),
    modified({modify:s=>s.replace('"number": 256','"number": 256.0')}),
    modified({modify:s=>s.replace('"version": 1','"version": 1,"version": 1')}),
    modified({modify:s=>s.replace('"Prüfung"','"Falsche Prüfsumme"')})]) {
    await show({...good,...bad});
    assert.ok(p("view").hidden,p("status").textContent);
    assert.equal(p("status").dataset.error,"true");
    assert.equal(p("values").textContent,"");
    assert.equal(p("chart").children.length,0);
  }
  browser.crypto={};
  await show(good);
  assert.match(p("status").textContent,/SHA-256 fehlt/);
  assert.equal(requests.length,1);
});

test("Revisionslauf: kein Rückfall auf Grafikpaket bei begonnener Revisionsprüfung",async()=>{
  const {show,p,change,pick,requests} = await revisionPanel("KOP");
  const good = revisionExample("KOP");
  await show(good);
  assert.equal(p("view").hidden,false);
  change("text",graphicRecords[0].text);
  p("load").click();
  await flush();
  assert.ok(p("view").hidden);
  p("forget").click();
  p("load").click();
  await flush();
  assert.equal(p("view").hidden,false,p("status").textContent);
  assert.doesNotMatch(p("status").textContent,/Revision/);
  await pick("bundle-file",graphicRecords[0].target+" ");
  await show(good);
  assert.ok(p("view").hidden);
  assert.match(p("status").textContent,/ST-Export/);
  assert.deepEqual(requests,[]);
});

test("Revisionslauf: Wechsel während Datei- und Hashprüfung verwirft auch verspätete Ergebnisse",async()=>{
  for (const action of ["file","hash","text","plan","clear","cancel","silent"]) {
    const {p,show,pick,change,plan,notify,browser,field} = await revisionPanel("V2");
    const example = revisionExample("V2");
    let deliver;
    const pending = {name:example.file.name,size:example.file.size,
      arrayBuffer:()=>new Promise(resolve=>{deliver=()=>resolve(Buffer.from(example.raw));})};
    await show({...example,file:pending});
    assert.equal(typeof deliver,"function");
    if (action==="file") await pick("past-revision",example.file);
    if (action==="silent") p("hash").value = "";
    if (action==="hash") change("hash","0".repeat(64));
    if (action==="text") change("text","neu");
    if (action==="plan") {plan.master=1; notify();}
    if (action==="clear") p("clear").click();
    if (action==="cancel") {browser.yes=false;await pick("source-kop",kopMapExample);}
    deliver();
    await flush();
    assert.ok(p("view").hidden,action);
    assert.doesNotMatch(p("status").textContent,/stimmen überein/);
    if (action==="plan") assert.ok(field("past").hidden);
  }
});

test("Revisionslauf: konstantes ST ohne Eingangssymbol zeigt den gewählten Stationskanal",async()=>{
  const panel = await fupMappingPanel();
  const {field,edit,pick} = panel;
  const source = JSON.parse(readFileSync(join(__dirname,"../..","examples","symbolik.json"),"utf8"));
  source.symbols = source.symbols.filter(s=>s.port==="Q");
  source.program = "Lampe := FALSE;\n";
  const project = JSON.stringify(source);
  const map = JSON.parse(readFileSync(join(__dirname,"../..","examples","mischprofil.kanaele.json"),"utf8"));
  map.project_sha256 = graphDigest(project);
  map.links = map.links.filter(s=>s.port==="Q");
  const mapping = JSON.stringify(map), program = "S6.Q15 := FALSE;\n";
  await (await openV2Mapping(panel,{project,mapping,program}))();
  const target = JSON.stringify({format:"sentinel-dp-shadow", master:0,program,stations:map.stations,version:1});
  const sample = revisionExample("V2",{project,mapping,target,constant:true});
  await pick("past-revision",sample.file);
  const p = key=>field("past-"+key);
  for (const [key,value] of [["hash",sample.digest],["text",sample.text]]) {
    p(key).value=value;
    p(key).dispatchEvent(new Event("input"));
  }
  p("load").click();
  await flush();
  assert.equal(p("view").hidden,false,p("status").textContent);
  assert.equal(p("in").children.length,64);
  edit("past-in","63");
  assert.match(p("sequences").textContent,/S7\.I31 · ohne Quellsymbol · 010\nLampe · 000/);
});

test("Grafikverlauf: beide Originaldateien, Quellsymbole, Zeiten und Spuren ohne Anfrage", async () => {
  const panel = await fupMappingPanel();
  const {field,edit,requests,files,notify} = panel;
  for (const record of graphicRecords) {
    const {p,show} = await openGraphicHistory(panel,record);
    const kop = record.language === "kop";
    await show(record.text.replaceAll("\n","\r\n"));
    assert.ok(!p("view").hidden,p("status").textContent);
    assert.match(p("status").textContent,/6 Runden\. .*nicht nachgerechnet oder authentifiziert/);
    assert.equal(p("in").children.length,kop ? 4 : 3);
    assert.equal(p("out").children.length,1);
    assert.equal(p("in").children[0].textContent,(kop ? "Start" : "Wahl")+" · S5.I0 ← S7.I31");
    assert.equal(p("out").children[0].textContent,"Lampe · S5.Q0 → S6.Q15");
    assert.equal(p("sequences").textContent,(kop ? "Start" : "Wahl")+" · 011100\nLampe · "+(kop ? "010100" : "011010"));
    assert.match(p("stats").textContent,/40 \/ 50 \/ 60/);
    edit("past-round","2");
    assert.equal(Number(p("chart").querySelector("line").getAttribute("x1")),6+788*90/250);
    assert.ok(p("values").textContent.endsWith("S6.Q15 berechnet = "+(kop ? 0 : 1)));
    edit("past-in","2");
    assert.match(p("sequences").textContent,/000110/);
    assert.match(p("values").textContent,/S5.I2 ← S7.I16 = 0/);
    notify("program");
    assert.ok(!p("view").hidden && !field("bundle-status").textContent);
    await show(record.text.replace("berechnet=32768","berechnet=1"));
    assert.match(p("sequences").textContent,kop ? /Lampe · 000100/ : /Lampe · 001010/);
    assert.match(p("status").textContent,/Nur Berichtswerte/);
    p("clear").click();
    assert.ok(p("view").hidden && p("load").disabled && !p("sequences").textContent);
    assert.equal(panel.document.activeElement,p("text"));
  }
  assert.deepEqual([requests,files],[[],[]]);
});

test("Rückmeldespur: KOP und FUP verwenden explizite Zielkanäle auch ohne Quellsymbol", async () => {
  for (const record of graphicRecords) {
    const panel = await fupMappingPanel();
    const {p,show} = await openGraphicHistory(panel, record);
    await show(record.text);
    assert.ok(p("feedback").hidden);
    const [header,...rows] = record.text.trimEnd().split("\n");
    const prefix = rows.pop().replace("MISCHLAUF 1","MISCHLAUF 2");
    const checked = () => [header,...rows,prefix+" "+graphDigest([prefix,...rows].join("\n"))].join("\n");
    await show(checked());
    assert.match(p("for").textContent,/S6.Q15/);
    assert.equal(p("contact").children.length,65);
    const bits = record.language === "kop" ? "010100" : "011010";
    panel.edit("past-contact","32");
    assert.equal(p("sequences").textContent,"S7.I0 · 000100\nLampe · "+bits+"\nNullvorgabe · 000000");
    assert.match(p("deviation").textContent,/1 von 6 .*Runde 4 .*150 ms/);
    p("next").click();
    assert.match(p("values").textContent,/Runde 4 .*S7.I0 = 1 .*S6.Q15 laut Bericht = .*Abweichung/);
    panel.edit("past-contact","-");
    assert.ok(p("sequences").textContent.endsWith("Lampe · "+bits));
    assert.doesNotMatch(p("sequences").textContent,/Nullvorgabe/);
    // Ein neu gebundener falscher Rechenwert bleibt ein Berichtswert, kein Browser-Scan.
    rows[3] = rows[3].replace(/S6 IW=0 berechnet=\d+/, "S6 IW=0 berechnet=1");
    await show(checked());
    panel.edit("past-contact","32");
    p("next").click();
    assert.match(p("values").textContent,/S7.I0 = 1 .*S6.Q15 laut Bericht = 0 .*Abweichung/);
    await panel.pick("bundle-file",record.target);
    assert.ok(p("feedback").hidden && p("view").hidden && p("next").hidden);
    assert.equal(p("deviation").textContent,"");
    assert.equal(p("sequences").textContent,"");
    assert.deepEqual([panel.files,panel.requests],[[],[]]);
  }
});

test("Grafikverlauf V2: Laufzeile und jede Runde prüfen, Paketzeile getrennt behandeln", async () => {
  for (const record of graphicRecords) {
    const panel = await fupMappingPanel();
    const {p,show} = await openGraphicHistory(panel, record);
    const [header,...rows] = record.text.trimEnd().split("\n");
    const prefix = rows.pop().replace("MISCHLAUF 1","MISCHLAUF 2");
    const receipt = prefix+" "+graphDigest([prefix,...rows].join("\n"));
    const text = [header,...rows,receipt].join("\r\n");
    await show(text);
    assert.ok(!p("view").hidden,p("status").textContent);
    assert.match(p("status").textContent,/Rundenprüfsumme V2 stimmt · kein Abschlussnachweis/);
    for (const changed of [text.replace("+90.", "+91."),text.replace("berechnet=32768","berechnet=1"),
      text.replace(receipt.split(" ")[2],"f".repeat(16))]) {
      await show(changed);
      assert.match(p("status").textContent,/Rundenprüfsumme stimmt nicht/);
      assert.ok(p("view").hidden);
      assert.equal(p("chart").children.length,0);
      assert.equal(p("sequences").textContent,"");
    }
    await show(text.replace(header,header.slice(0,-1)+(header.endsWith("f") ? "0":"f")));
    assert.match(p("status").textContent,/Prüfsumme/);
    assert.ok(p("view").hidden);
    assert.equal(panel.requests.length,0);
  }
});

test("Grafikverlauf: zu einer anderen Lauf-ID kopierte Runden bleiben fremde Stichproben", async () => {
  const panel = await fupMappingPanel();
  const record = graphicRecords[0];
  const {p,show} = await openGraphicHistory(panel,record);
  await show(record.text.replace("0000000000000003","fedcba9876543210"));
  assert.ok(!p("view").hidden);
  assert.match(p("status").textContent,/Lauf-ID der Kopie: fedcba9876543210/);
  assert.match(p("status").textContent,/Runden sind nicht an diese ID gebunden/);
  assert.match(p("scale").textContent,/Zwischenwerte unbekannt/);
});

test("Grafikverlauf: falsche Bindung oder letzte Runde verwirft alle Werte", async () => {
  const panel = await fupMappingPanel();
  const {pick,requests,browser} = panel;
  const [kop,record] = graphicRecords;
  const {p,show} = await openGraphicHistory(panel,record);
  const rows = record.text.trimEnd().split("\n"), receipt = rows.at(-1);
  const invalid = async (text, message) => {
    await show(text);
    assert.ok(p("view").hidden && !p("chart").children.length && !p("round").children.length);
    assert.equal(p("values").textContent+p("sequences").textContent,"");
    assert.equal(p("status").dataset.error,"true");
    assert.doesNotMatch(p("status").textContent,/Lauf-ID der Kopie/);
    assert.match(p("status").textContent,message);
  };
  await show(record.text);
  assert.ok(!p("view").hidden);
  await invalid(kop.text,/Grafiksprache/);
  await invalid(record.text.replace(rows[0],rows[0].slice(0,-1)+(rows[0].endsWith("0")?"1":"0")),/Prüfsumme/);
  await invalid(record.text.replace(rows[0],bundleLine({mapping:record.mapping+" ",target:record.target})),/Dateien/);
  await invalid(record.text.replace(rows[0],bundleLine({project:record.project+" ",target:record.target})),/Projektbindung/);
  await invalid(record.text.replace(receipt,receipt.replace("4".repeat(32),"a".repeat(32))),/RAM-IDs/);
  await invalid(record.text.replace(receipt,receipt.replace("4".repeat(32),"-")),/RAM-IDs/);
  const digest = graphDigest(record.target);
  for (const index of [5,6]) {
    const changed = receipt.split(" ");
    changed[index] = "f".repeat(64);
    await invalid(record.text.replace(receipt,changed.join(" ")),/Laufzeile/);
  }
  for (const last of [rows.at(-2).replace("#6","#5"), rows.at(-2).replace("+250","+500"),
    rows.at(-2).replace("+250.000000","+199.999999"), rows.at(-2).replace("S6 IW=0","S6 IW=65536"),
    "#6 +250.000000 ms · S6 IW=0 berechnet=0 · S5 IW=0 berechnet=0 · S7 IW=0 keine Ausgänge",
    rows.at(-2).replace("S7 IW=0","S7 IW=4294967296"), rows.at(-2).replace("keine Ausgänge","berechnet=1")])
    await invalid(record.text.replace(rows.at(-2),last),/Rechenrunden/);
  await invalid(record.text.slice(0,-4),/Vergleichszeile/);
  await invalid("ä".repeat(32769),/64 KiB/);
  await pick("bundle-file",record.target+"\n");
  await invalid(record.text,/Dateien/);
  for (const [target,message] of [[record.target+"\n", /Laufzeile/],
          [record.target.replace('"master":0','"master":1'), /Stationsplan/]]) {
    await pick("bundle-file",target);
    const line = bundleLine({id:"4".repeat(32),target});
    await invalid(record.text.replace(rows[0],line).replaceAll(digest,graphDigest(target)),message);
  }
  await pick("bundle-file",record.target);
  browser.crypto = null;
  await invalid(record.text,/SHA-256/);
  assert.deepEqual(requests,[]);
});

test("Grafikverlauf: 1 bis 256 Runden, gleiche Zeiten und volle Wortbreite", async () => {
  const record=graphicRecords[0], panel=await fupMappingPanel();
  const {p,show} = await openGraphicHistory(panel,record);
  const rows=record.text.trimEnd().split("\n");
  const history = n => [rows[0],...Array.from({length:n},(_,i) =>
    rows[1].replace("#1","#"+(i+1)).replace("S7 IW=0","S7 IW=4294967295").replace("S6 IW=0 berechnet=0","S6 IW=65535 berechnet=65535")),
    rows.at(-1).replace(" 6 "," "+n+" ")].join("\n");
  await show(history(1));
  assert.match(p("stats").textContent,/kein Startabstand/);
  await show(history(256));
  assert.equal(p("round").children.length,256);
  assert.match(p("scale").textContent,/Gleiche Zeiten/);
  assert.equal(p("sequences").textContent,"Start · "+"1".repeat(256)+"\nLampe · "+"1".repeat(256));
  panel.edit("past-round","255");
  assert.match(p("values").textContent,/Runde 256/);
  await show(history(257));
  assert.ok(p("view").hidden && !p("sequences").textContent);
});

test("Grafikverlauf: später Export oder Hash nach Plan-, Projekt- und Kopiewechsel", async () => {
  const panel = await fupMappingPanel();
  const {field,notify,plan,pick,browser,requests} = panel;
  const record=graphicRecords[1];
  for (const change of ["file","plan","links","text","project","open","digest"]) {
    const {p,paste,show}=await openGraphicHistory(panel,record);
    let finish;
    const digest=browser.crypto.subtle.digest;
    if (change==="digest") {
      browser.crypto.subtle.digest=(algo,data)=>data.length!==record.target.length ? digest(algo,data)
        : new Promise(resolve=>{finish=()=>resolve(digest(algo,data));});
    } else await pick("bundle-file",{size:record.target.length,arrayBuffer:()=>new Promise(resolve=>{
      finish=()=>resolve(new TextEncoder().encode(record.target).buffer);
    })});
    await show(record.text);
    assert.ok(finish && p("load").disabled);
    browser.crypto.subtle.digest=digest;
    if (change==="file" || change==="digest") {
      await pick("bundle-file","anders");
      await show(record.text);
      assert.match(p("status").textContent,/Dateien/);
    } else if (change==="open") field("bundle-open").click();
    else if (change==="text") paste("neu");
    else if (change==="project") await pick("source-kop",graphicRecords[0].project);
    else if (change==="links") field("links").querySelector("button").click();
    else {
      plan.stations.reverse();
      notify();
      plan.stations.reverse();
      notify();
    }
    const before=p("status").textContent;
    finish();
    await flush();
    assert.ok(p("view").hidden && !p("sequences").textContent && !p("chart").children.length);
    assert.equal(p("status").textContent,before);
    assert.doesNotMatch(before,/Lauf-ID der Kopie|wird lokal geprüft/);
  }
  assert.deepEqual(requests,[]);
});

test("Grafikpaket: drei Bytevergleiche, defekte und fremde Kopien, kein ST-Parser", async () => {
  const {compareGraphPackage, compareGraph, comparePackage} = require("../../web/profile-map.js");
  const {subtle} = require("node:crypto").webcrypto;
  const proof = {language:"FUP",projectHash:graphDigest(fupMapExample),mapping:fupMapChannels};
  const line = bundleLine(), file = new Blob(["Export"]);
  const check = (text, selected = file) => compareGraphPackage(text,proof,subtle,selected);
  const equal = {installation:"a".repeat(32),language:"FUP",sameProject:true,sameMap:true,sameTarget:true};
  for (const suffix of ["","\n","\r\n"]) assert.deepEqual(await check(line+suffix),equal);
  assert.deepEqual(await check(line,new Blob(["Export\n"])),{...equal,sameTarget:false});
  assert.deepEqual(await check(bundleLine({mapping:fupMapChannels+" "})),{...equal,sameMap:false});
  assert.deepEqual(await check(bundleLine({project:"alt",mapping:"alt"})),
    {...equal,sameProject:false,sameMap:false});
  const large = Buffer.alloc(65536,0xff);
  assert.deepEqual(await check(bundleLine({target:large}),new Blob([large])),equal);
  for (const bad of [null, graphLine(), line+" ", "\n"+line, line+"\n\n", line+"\r", line.repeat(2),
    line.replace(" 1 "," 2 "), line.replace("FUP","ST"), bundleLine({id:"A".repeat(32)}),
    bundleLine({id:"b".repeat(31)}), line.slice(0,-1), line.replace("GRAFIKPAKET","MISCHPAKET")])
    await assert.rejects(check(bad),/vollständige SENTINEL-GRAFIKPAKET/);
  await assert.rejects(check(line.replace(graphDigest("Export"),graphDigest("anders"))),/Prüfsumme/);
  await assert.rejects(check(bundleLine({language:"KOP"})),/Grafiksprache/);
  await assert.rejects(check(bundleLine({project:"alt"})),/Projektbindung/);
  await assert.rejects(compareGraph(line,proof,subtle),/GRAFIKZIEL/);
  await assert.rejects(comparePackage(line,proof,subtle),/MISCHPAKET/);
  await assert.rejects(compareGraphPackage(line,proof,null,file),/SHA-256 fehlt/);
  await assert.rejects(check(line,new Blob()),/64 KiB/);
  await assert.rejects(check(line,{size:65537,arrayBuffer:()=>assert.fail()}),/64 KiB/);
  await assert.rejects(check(line,{size:2,arrayBuffer:()=>Buffer.of(1)}),/unvollständig/);
  await assert.rejects(check(line,{size:1,arrayBuffer:()=>{throw Error("intern");}}),/nicht lesbar/);
});

function bundlePaste(field, text) {
  field("bundle-line").value=text;
  field("bundle-line").dispatchEvent(new Event("input"));
}

test("Grafikpaket: beide Sprachen, ST-Datei ausdrücklich wählen, Zielvergleich bleibt separat", async () => {
  const panel = await fupMappingPanel();
  const {field, document, pick, requests, dialogs, files} = panel;
  const button = field("bundle-check"), result = field("bundle-status");
  for (const [language,project,mapping] of [["KOP",kopMapExample,kopMapChannels],["FUP",fupMapExample,fupMapChannels]]) {
    await pick("source-"+language.toLowerCase(),project);
    assert.ok(field("bundle").hidden && button.disabled);
    await pick("file",mapping);
    const line=bundleLine({language,project,mapping});
    const count=dialogs.length;
    bundlePaste(field,line);
    assert.ok(!field("bundle").hidden && button.disabled && !result.textContent);
    await pick("bundle-file","Export");
    assert.ok(!button.disabled);
    button.click();
    await flush();
    assert.equal(document.activeElement,result);
    assert.match(result.textContent,/Alle drei Dateihashes stimmen überein/);
    assert.ok(result.textContent.includes(language+"-Projekt: gleich\nKanaldatei: gleich\nZielprofil: gleich"));
    assert.match(result.textContent,/Keine Live-Abfrage/);
    assert.equal(result.dataset.error,"false");
    assert.equal(field("graph-line").value,"");
    field("bundle-open").click();
    assert.ok(button.disabled && !result.textContent && !field("bundle-file").files.length);
    assert.equal(field("bundle-name").textContent,"Kein ST-Export gewählt.");
    assert.equal(field("bundle-line").value,line);
    await pick("bundle-file","Export ");
    assert.equal(result.textContent,"");
    button.click();
    await flush();
    assert.match(result.textContent,/Zielprofil: abweichend/);
    assert.equal(result.dataset.error,"true");
    bundlePaste(field,graphLine({language,project,mapping}));
    assert.equal(result.textContent,"");
    button.click();
    await flush();
    assert.match(result.textContent,/vollständige SENTINEL-GRAFIKPAKET/);
    assert.doesNotMatch(result.textContent,/RAM-ID|gleich/);
    field("bundle-file").value="";
    field("bundle-file").dispatchEvent(new Event("change"));
    assert.ok(button.disabled && !result.textContent);
    assert.equal(dialogs.length,count);
    assert.deepEqual([requests,files],[[],[]]);
  }
  await pick("source-fup",fupInputs(13));
  assert.ok(field("bundle").hidden && button.disabled);
});

test("Grafikpaket: bei Datei-, Plan-, Zuordnungs- und Zeilenwechsel kein spätes Ergebnis", async () => {
  const {field,pick,plan,notify,browser,requests} = await fupMappingPanel();
  const button=field("bundle-check"), result=field("bundle-status");
  await pick("source-fup",fupMapExample);
  const start = async () => {
    await pick("file",fupMapChannels);
    bundlePaste(field,bundleLine());
    let finish;
    await pick("bundle-file",{size:6,arrayBuffer:()=>new Promise(resolve=>{finish=()=>resolve(Buffer.from("Export"));})});
    button.click();
    await flush();
    assert.ok(finish && button.disabled);
    return finish;
  };
  for (const change of ["file","plan","links","line","project"]) {
    const finish=await start();
    if (change==="file") {
      await pick("bundle-file","anders");
      button.click();
      await flush();
      assert.match(result.textContent,/Zielprofil: abweichend/);
    } else if (change==="plan") {
      plan.stations.reverse();
      notify();
      assert.ok(field("bundle").hidden);
      plan.stations.reverse();
      notify();
    } else if (change==="links") field("links").querySelector("button").click();
    else if (change==="line") bundlePaste(field,"neu");
    else await pick("source-fup",fupMapExample);
    const expected=result.textContent;
    finish();
    await flush();
    assert.equal(result.textContent,expected);
    if (change!=="file") assert.equal(result.textContent,"");
    if (change!=="line" && change!=="file") {
      assert.equal(field("bundle-line").value,"");
      assert.equal(field("bundle-file").files.length,0);
      assert.ok(button.disabled);
    }
  }
  await pick("file",fupMapChannels);
  bundlePaste(field,bundleLine());
  await pick("bundle-file","Export");
  const hash=browser.crypto.subtle.digest;
  let finish;
  browser.crypto.subtle.digest=(algo,data)=>data.length!==6 ? hash(algo,data)
    : new Promise(resolve=>{finish=()=>resolve(hash(algo,data));});
  button.click();
  await flush();
  assert.ok(finish && button.disabled);
  await pick("bundle-file","Export\n");
  finish();
  await flush();
  assert.ok(!button.disabled && !result.textContent);
  assert.deepEqual(requests,[]);
});

test("Grafikziel: genaue Dateibytes und Sprache, Zeilenformat, Prüfsumme und Widersprüche", async () => {
  const {compareGraph} = require("../../web/profile-map.js");
  const {subtle} = require("node:crypto").webcrypto;
  const proof = {language:"FUP",projectHash:graphDigest(fupMapExample),mapping:fupMapChannels};
  const check = text=>compareGraph(text,proof,subtle);
  const line = graphLine(), expected = {installation:"a".repeat(32),sameBytes:true,sameTarget:true};
  for (const suffix of ["","\n","\r\n"]) assert.deepEqual(await check(line+suffix),expected);
  assert.deepEqual(await check(graphLine({profile:"anders eingerückt"})),{...expected,sameBytes:false});
  assert.deepEqual(await check(graphLine({profile:"alt",target:"alt"})),
    {...expected,sameBytes:false,sameTarget:false});
  for (const bad of [false,null,{},line+"\r",line+"\n\n",line.repeat(2)," "+line,line+" ",line.slice(0,-1),
    line.replace(" 1 "," 2 "),line.replace(" 1 ","  1 "),line.replace(" FUP "," SFC "),
    line.replace(" FUP a"," FUP A"),line.replace("FUP","KOP"),line.replace(" a"," b"),
    line.replace(graphDigest("neu"),graphDigest("modifiziert")),graphLine({id:"a".repeat(31)}),
    line.replace("GRAFIKZIEL","MISCHPAKET"),"x".repeat(481)]) {
    await assert.rejects(check(bad),/GRAFIKZIEL|Prüfsumme/);
  }
  await assert.rejects(check(graphLine({target:"anders"})),/Widersprüchliche/);
  await assert.rejects(check(graphLine({language:"KOP"})),/Grafiksprache/);
  await assert.rejects(check(graphLine({project:fupMapExample+" "})),/Projektbytes/);
  await assert.rejects(check(graphLine({mapping:fupMapChannels+"\n"})),/Kanaldatei/);
  await assert.rejects(compareGraph(line,proof,null),/SHA-256 fehlt/);
  await assert.rejects(compareGraph(line,proof,{digest:()=>new Uint8Array(31)}),/berechnet/);
});

function pasted(panel, value) {
  const line = panel.field("graph-line");
  line.value=value;
  line.dispatchEvent(new Event("input"));
}

test("Grafikziel: vollständige KOP- und FUP-Zuordnung, nur lokale Kopie und keine Übernahme", async () => {
  const panel = await fupMappingPanel();
  const {field, document, pick, browser, requests, dialogs} = panel;
  const button = field("graph-check"), result = field("graph-status");
  for (const [language,project,mapping] of [["KOP",kopMapExample,kopMapChannels],["FUP",fupMapExample,fupMapChannels]]) {
    await pick("source-"+language.toLowerCase(),project);
    assert.ok(field("graph").hidden && button.disabled);
    const args = {language,project,mapping};
    pasted(panel,graphLine(args));
    button.dispatchEvent(new Event("click"));
    assert.ok(button.disabled);
    await pick("file",mapping);
    assert.ok(!field("graph").hidden && button.disabled);
    assert.ok(field("graph-command").textContent.startsWith(language.toLowerCase()+"-vergleichen ID ORDNER"));
    assert.equal(field("graph-line").value,"");
    const count = dialogs.length;
    for (const [extra,bytes,target] of [[{},"gleich","gleich"],[{profile:"formatiert"},"abweichend","gleich"],
      [{profile:"alt",target:"alt"},"abweichend","abweichend"]]) {
      pasted(panel,graphLine({...args,...extra}));
      assert.equal(result.textContent,"");
      button.click();
      await flush();
      assert.equal(document.activeElement,result);
      assert.ok(result.textContent.includes("Profilbytes: "+bytes+"\nPlan und ST: "+target));
      assert.ok(result.textContent.includes("RAM-ID der Kopie: "+"a".repeat(32)));
      assert.match(result.textContent,/Keine Live-Abfrage/);
      assert.equal(result.dataset.error,String(target!=="gleich"));
    }
    for (const bad of [graphLine({...args,mapping:mapping+" "}),graphLine({...args,project:project+" "}),"x"]) {
      pasted(panel,bad);
      button.click();
      await flush();
      assert.equal(result.dataset.error,"true");
      assert.doesNotMatch(result.textContent,/RAM-ID|Plan und ST|Profilbytes:/);
    }
    assert.equal(dialogs.length,count);
    field("save").click();
    assert.equal(await browser.saved.text(),mapping);
    field("links").querySelector("button").click();
    assert.ok(field("graph").hidden && button.disabled);
    assert.equal(result.textContent,"");
  }
  await pick("source-fup",fupInputs(13));
  assert.ok(field("graph").hidden && button.disabled);
  assert.deepEqual(requests,[]);
});

test("Grafikziel: alte Ergebnisse bei Eingabe, Lösen, Plan- und Dateiwechsel verwerfen", async () => {
  const panel = await fupMappingPanel();
  const {field,pick,browser,plan,notify,requests} = panel;
  const button = field("graph-check"), result = field("graph-status");
  const hash = browser.crypto.subtle.digest;
  const start = async slow => {
    let finish, calls=0;
    browser.crypto.subtle.digest=(...args)=>++calls!==slow ? hash(...args)
      : new Promise(resolve=>{finish=()=>resolve(hash(...args));});
    pasted(panel,graphLine());
    button.click();
    await flush();
    assert.ok(button.disabled && finish);
    browser.crypto.subtle.digest=hash;
    return finish;
  };
  await pick("source-fup",fupMapExample);
  await pick("file",fupMapChannels);
  const first = await start(1);
  pasted(panel,graphLine({profile:"alt",target:"alt"}));
  button.click();
  await flush();
  first();
  await flush();
  assert.match(result.textContent,/Plan und ST: abweichend/);
  const second = await start(2);
  plan.stations.reverse();
  notify();
  assert.ok(field("graph").hidden);
  plan.stations.reverse();
  notify();
  second();
  await flush();
  assert.ok(!field("graph").hidden && button.disabled);
  assert.equal(result.textContent,"");
  const third = await start(2);
  field("links").querySelector("button").click();
  await pick("file",fupMapChannels);
  third();
  await flush();
  assert.equal(result.textContent,"");
  const fourth = await start(1);
  let deliver;
  await pick("source-kop",{size:1,arrayBuffer:()=>new Promise(resolve=>{deliver=resolve;})});
  assert.ok(field("graph").hidden && button.disabled);
  fourth();
  deliver(Buffer.from(kopMapExample));
  await flush();
  assert.equal(result.textContent,"");
  assert.equal(field("graph-line").value,"");
  assert.deepEqual(requests,[]);
  const answer = await openV2Mapping(panel);
  await answer();
  assert.ok(field("graph").hidden && !field("review").hidden);
  pasted(panel,graphLine());
  button.dispatchEvent(new Event("click"));
  assert.equal(result.textContent,"");
  assert.equal(requests.length,1);
});

test("Grafikziel: abgebrochener Wechsel entwertet die offene Signalprobe, nicht deren Eingänge", async () => {
  const panel = await fupMappingPanel();
  const {field, browser, pick, requests} = panel;
  const answer = await openV2Mapping(panel);
  await answer();
  const start = field("inputs").children[0];
  start.click();
  field("run-probe").click();
  assert.equal(requests[1].url,"/api/profile-map-probe");
  browser.yes=false;
  await pick("source-fup",fupMapExample);
  requests[1].resolve({ok:false,json:async()=>({error:"veraltet"})});
  await flush();
  assert.ok(!field("review").hidden && !field("run-probe").disabled);
  assert.equal(start.getAttribute("aria-pressed"),"true");
  assert.equal(field("inputs").children[0],start);
  assert.ok(field("values").hidden);
  assert.doesNotMatch(field("probe-status").textContent,/veraltet/);
  assert.equal(requests.length,2);
});

function flipContact(project = KOP, section = 0) {
  const changed = structuredClone(project);
  const contact = changed.graph.rungs[0].sections[section].branches[0][0];
  contact.negated = !contact.negated;
  return changed;
}

function findDescendant(root, matches) {
  if (matches(root)) return root;
  for (const child of root.children) {
    const found = findDescendant(child, matches);
    if (found) return found;
  }
  return null;
}

function kopControl(f, key, root = f.$("kop-editor")) {
  return findDescendant(root, (node) => node.dataset.kopFocus === key);
}

function submitOperand(input) {
  input.parent.dispatchEvent(new Event("submit", { cancelable: true }));
}

async function assertKopLocked(f) {
  const { $ } = f;
  for (const id of ["addresses", "add-symbol", "run", "save"]) assert.equal($(id).disabled, true, id);
  for (const key of ["operand", "type", "palette-0"]) assert.equal(kopControl(f, key), null, key);
  assert.match($("kop-editor").textContent, /Nur Anzeige:.*nicht bearbeitet/);
  assert.match(kopControl(f, "part-0.0.0.0").getAttribute("aria-label"), /Schließer: S5\.I0/);
  assert.deepEqual(await exportedProject(f), v3(KOP));
}

function warnOnUnload(f) {
  const event = new Event("beforeunload", { cancelable: true });
  Object.defineProperty(event, "returnValue", { value: true, writable: true });
  f.window.dispatchEvent(event);
  return event.defaultPrevented;
}

function dragKop(f, source, target) {
  const tile = kopControl(f, source);
  const site = kopControl(f, target);
  assert.ok(tile && site);
  if (!tile.draggable) return;
  const dataTransfer = { setData() {} };
  function dispatch(node, type, target = node) {
    const event = new Event(type, { cancelable: true });
    Object.defineProperties(event, { dataTransfer: { value: dataTransfer }, target: { value: target } });
    return node.dispatchEvent(event);
  }
  if (!dispatch(tile, "dragstart")) return;
  const root = f.$("kop-editor");
  if (!dispatch(root, "dragover", site)) dispatch(root, "drop", site);
  dispatch(root, "dragend", site);
}

function clickKop(f, key) {
  const control = kopControl(f, key);
  assert.ok(control, `KOP-Bedienelement ${key} fehlt`);
  assert.equal(control.disabled, false);
  control.click();
}

async function exportedProject(f) {
  const count = f.exports.length;
  assert.equal(f.$("export").disabled, false);
  f.$("export").click();
  assert.equal(f.exports.length, count + 1);
  assert.equal(f.exports.at(-1).type, "application/json");
  assert.equal(f.downloads.at(-1).filename, "sentinel-projekt.json");
  return JSON.parse(await f.exports.at(-1).text());
}

function recordConfirm(f, accepted) {
  const questions = [];
  f.window.confirm = (question) => { questions.push(question); return accepted; };
  return questions;
}

function assertKopDraft(f) {
  const { $ } = f;
  assert.equal($("kop-panel").hidden, false);
  assert.equal($("kop-new").hidden, true);
  assert.equal($("kop-st").hidden, false);
  assert.equal($("validate").textContent, "KOP prüfen");
  assert.equal($("editor").value, "");
  assert.equal($("editor").disabled, true);
  for (const id of ["editor", "bench-transfer", "library", "logic-builder", "io-map"]) {
    assert.equal($(id).hidden, true, `${id} soll im Kontaktplan verborgen sein`);
  }
  for (const id of ["bench-inspect", "bench-preview", "bench-download", "library-choose", "library-check", "library-insert"]) {
    assert.equal($(id).disabled, true, `${id} soll im Kontaktplan gesperrt sein`);
  }
  const { project, error, stations, mode } = f.snapshot.get();
  assert.deepEqual({ project, stations, mode }, { project: null, stations: null, mode: null });
  assert.match(error, /nicht für die ST-E\/A-Zuordnung/);
}

test("KOP: echte Beispieldatei aus ST importieren, zeichnen, prüfen, speichern, starten und exportieren", async () => {
  const f = await kopFixture(stateOf());
  const { $ } = f;
  const text = readFileSync(join(__dirname, "../..", "examples", "kontaktplan.json"), "utf8");
  const { version, ...project } = JSON.parse(text);
  assert.equal(version, 3);
  const aliases = ["Start", "Freigabe", "Hand", "Sperre", "Lampe"];
  const expected = structuredClone(KOP);
  expected.symbols = aliases.map((name, index) => ({
    name, address: 5, port: name === "Lampe" ? "Q" : "I", bit: name === "Lampe" ? 0 : index,
  }));
  const rung = expected.graph.rungs[0];
  rung.coil = "Lampe";
  rung.sections.flatMap(({ branches }) => branches.flat()).forEach((contact, i) => { contact.operand = aliases[i]; });
  assert.deepEqual(project, expected);

  const declined = recordConfirm(f, false);
  await f.importProject(new Blob([text]));
  assert.equal(declined.length, 1);
  assert.match(declined[0], /ST-Quelltext verwerfen.*KOP/);
  assert.equal($("editor").value, BASE.program);
  assert.deepEqual(f.posts(), []);

  const accepted = recordConfirm(f, true);
  await f.importProject(new Blob([text]));
  assert.deepEqual(accepted, declined);
  assertKopDraft(f);
  assert.equal($("addresses").value, "5");
  assert.equal($("symbol-rows").children.length, 5);
  assert.match(kopControl(f, "part-0.1.1.0").getAttribute("aria-label"), /Abschnitt 2, Zweig 2, Kontakt 1, Schließer: Hand/);
  assert.match(kopControl(f, "part-0.2.0.0").getAttribute("aria-label"), /Öffner: Sperre/);
  assert.match(kopControl(f, "part-0").getAttribute("aria-label"), /Endspule: Lampe/);
  assert.equal($("run").disabled, true);
  assert.equal($("save").disabled, false);
  assert.deepEqual(await exportedProject(f), v3(project));
  assert.deepEqual(f.posts(), []);

  f.reply("validate", () => ({ valid: true, diagnostics: [] }));
  $("validate").click();
  await flush();
  assert.match($("diagnostics").textContent, /Entwurf ist gültig/);
  f.reply("project", () => kopState(project, { runEpoch: NEXT_RUN_EPOCH }));
  $("save").click();
  await flush();
  assert.match($("feedback").textContent, /Projekt gespeichert/);
  assert.equal($("save").disabled, true);
  const pending = deferred();
  f.startStatePoll(pending.promise);
  f.reply("mode", ({ mode }) => kopState(project, {
    mode, runEpoch: mode === "RUN" ? NEXT_RUN_EPOCH : THIRD_RUN_EPOCH,
  }));
  $("run").click();
  await flush();
  assert.equal(f.posts().length, 2);
  pending.resolve(kopState(project, { runEpoch: NEXT_RUN_EPOCH }));
  await flush();
  assert.equal($("mode").dataset.mode, "RUN");
  $("stop").click();
  await flush();
  assert.equal($("mode").dataset.mode, "STOP");
  await f.poll(kopState(project, { runEpoch: THIRD_RUN_EPOCH, io: { 5: { inputs: 3, outputs: 0 } } }));
  assertKopDraft(f);
  assert.deepEqual(await exportedProject(f), v3(project));
  assert.deepEqual(f.posts(), [
    { path: "/api/validate", payload: project },
    { path: "/api/project", payload: { ...project, expected: BASE } },
    kopRunPost(project, NEXT_RUN_EPOCH),
    stopPost,
  ]);
});

test("KOP: leerer Symboltisch bleibt V3; verschachtelte Importfehler lassen den Entwurf vollständig erhalten", async () => {
  const f = await kopFixture();
  clickKop(f, "type");
  const draft = flipContact();
  const bogusContact = structuredClone(KOP.graph);
  bogusContact.rungs[0].sections[1].branches[1][0].negated = 1;
  const bogusOperand = structuredClone(KOP.graph);
  bogusOperand.rungs[0].sections[2].branches[0][0].operand = "NOT S5.I3";
  const bogusSection = structuredClone(KOP.graph);
  bogusSection.rungs[0].sections[0].extra = "ST";
  const missingSymbols = { version: 3, addresses: [5], program: "", graph: KOP.graph };
  const confirm = recordConfirm(f, true);
  for (const [file, problem] of [
    [{ ...v3(KOP), program: " " }, /leeren Programmtext/],
    [missingSymbols, /Symbolliste/],
    [{ ...v3(KOP), extra: true }, /Unbekannte Felder/],
    [{ ...v3(KOP), run_epoch: RUN_EPOCH }, /Unbekannte Felder/],
    [v3({ ...KOP, graph: bogusContact }), /Netzwerk 1, Abschnitt 2, Zweig 2, Kontakt 1.*true oder false/],
    [v3({ ...KOP, graph: bogusOperand }), /Netzwerk 1, Abschnitt 3, Zweig 1, Kontakt 1/],
    [v3({ ...KOP, graph: bogusSection }), /Netzwerk 1, Abschnitt 1.*Felder/],
  ]) {
    await f.importProject(file);
    assert.match(f.$("feedback").textContent, /Import fehlgeschlagen/);
    assert.match(f.$("feedback").textContent, problem);
    assert.deepEqual(await exportedProject(f), v3(draft));
  }
  assert.deepEqual(confirm, []);
  assert.deepEqual(f.posts(), []);
});

test("KOP: Projektdatei hat dieselbe Grenze von 64 KiB, ein Byte darüber ersetzt nichts", async () => {
  const f = await kopFixture();
  const changed = flipContact();
  const text = JSON.stringify(v3(changed));
  const max = 64 * 1024;
  assert.ok(text.length < max);
  const boundary = text.padEnd(max, " ");
  await f.importProject(new Blob([boundary, "\n"]));
  assert.match(f.$("feedback").textContent, /Import fehlgeschlagen.*64 KiB/);
  assert.deepEqual(await exportedProject(f), v3(KOP));
  await f.importProject(new Blob([boundary]));
  assert.match(f.$("feedback").textContent, /als Entwurf importiert/);
  assert.deepEqual(await exportedProject(f), v3(changed));
  assert.deepEqual(f.posts(), []);
});

test("KOP: V3 weist doppelte Schlüssel auch bei escaped Schreibweise vor dem Ersetzen zurück", async () => {
  const f = await kopFixture();
  clickKop(f, "type");
  const confirm = recordConfirm(f, true);
  const text = JSON.stringify(v3(KOP)).replace('"negated":false', String.raw`"negated":true,"n\u0065gated":false`);
  assert.deepEqual(JSON.parse(text), v3(KOP)); // Natives JSON.parse würde den ersten Wert still verlieren.
  await f.importProject(new Blob([text]));
  assert.match(f.$("feedback").textContent, /Import fehlgeschlagen/);
  assert.match(f.$("feedback").textContent, /doppelt|mehrfach|duplikat/i);
  assert.deepEqual(confirm, []);
  assert.deepEqual(await exportedProject(f), v3(flipContact()));
  assert.deepEqual(f.posts(), []);
});

test("KOP: 65536 kompakte V3-Bytes bleiben ohne LF importierbar; 65537 Bytes sperren Export und Import", async () => {
  const short = "A".repeat(60);
  const long = "B".repeat(61);
  const contacts = [];
  const project = {
    addresses: [5], symbols: [short, long].map((name, bit) => ({ name, address: 5, port: "I", bit })), program: "",
    graph: { language: "KOP", rungs: Array.from({ length: 11 }, (_, r) => ({
      coil: `S5.Q${r}`, sections: [{ branches: Array.from({ length: 8 }, () => Array.from({ length: 8 }, () => {
        const contact = { operand: short, negated: false };
        contacts.push(contact);
        return contact;
      })) }],
    })) },
  };
  const extra = 65536 - Buffer.byteLength(JSON.stringify(v3(project)));
  assert.ok(extra > 0 && extra < contacts.length);
  for (const contact of contacts.slice(-extra)) contact.operand = long;
  const compact = JSON.stringify(v3(project));
  assert.equal(Buffer.byteLength(compact), 65536);
  const f = await kopFixture(kopState(project));
  assert.deepEqual(await exportedProject(f), v3(project));
  const [file] = f.exports;
  assert.equal(file.size, 65536);
  assert.equal(await file.text(), compact);

  const target = await kopFixture();
  await target.importProject(file);
  assert.match(target.$("feedback").textContent, /als Entwurf importiert/);
  assert.deepEqual(await exportedProject(target), v3(project));

  const operand = kopControl(f, "operand");
  edit(operand, long);
  submitOperand(operand);
  const oversized = structuredClone(project);
  oversized.graph.rungs[0].sections[0].branches[0][0].operand = long;
  const tooLarge = new Blob([JSON.stringify(v3(oversized))]);
  assert.equal(tooLarge.size, 65537);
  assert.match(kopControl(f, "part-0.0.0.0").getAttribute("aria-label"), new RegExp(long));
  f.$("export").click();
  assert.equal(f.exports.length, 1);
  assert.equal(f.downloads.length, 1);
  await target.importProject(tooLarge);
  assert.match(target.$("feedback").textContent, /Import fehlgeschlagen.*64 KiB/);
  assert.deepEqual(await exportedProject(target), v3(project));
  assert.deepEqual(f.posts(), []);
  assert.deepEqual(target.posts(), []);
});

test("KOP: mount meldet Dirty-Wechsel synchron und verträgt sync aus beiden Callbacks", async () => {
  const f = await kopFixture();
  const root = f.document.createElement("div");
  const input = () => kopControl(f, "operand", root);
  const { mount } = f.window.SentinelKOP;
  const changes = [];
  const dirtyStates = [];
  let view = { ...KOP, editable: true };
  const mounted = mount(root, (graph) => {
    changes.push(structuredClone(graph));
    view = { ...view, graph };
    mounted.sync(view);
  }, (dirty) => {
    dirtyStates.push(dirty);
    mounted.sync(view);
  });
  mounted.sync(view);
  assert.deepEqual(dirtyStates, []);
  edit(input(), "S5.I0");
  assert.deepEqual(dirtyStates, []);
  edit(input(), "ungültig!");
  assert.deepEqual(dirtyStates, [true]);
  submitOperand(input());
  assert.equal(input().value, "ungültig!");
  assert.deepEqual(changes, []);
  edit(input(), "S5.I7");
  mounted.sync(view = { ...view, editable: false });
  mounted.sync(view = { ...view, editable: true });
  assert.equal(input().value, "S5.I7");
  assert.deepEqual(dirtyStates, [true]);
  edit(input(), "S5.I0");
  assert.deepEqual(dirtyStates, [true, false]);
  edit(input(), "S5.I7");
  submitOperand(input());
  const accepted = structuredClone(KOP.graph);
  accepted.rungs[0].sections[0].branches[0][0].operand = "S5.I7";
  assert.deepEqual(changes, [accepted]);
  assert.deepEqual(dirtyStates, [true, false, true, false]);
  edit(input(), "S5.I6");
  mounted.discardOperand();
  mounted.discardOperand();
  assert.equal(input().value, "S5.I7");
  assert.deepEqual(dirtyStates, [true, false, true, false, true, false]);
  assert.deepEqual(changes, [accepted]);
});

test("KOP: offene Operanden blockieren RUN und Editoraktionen; Poll und STOP erhalten den Rohtext", async () => {
  const project = structuredClone(KOP);
  project.graph.rungs.push({ coil: "S5.Q1", sections: [{ branches: [[{ operand: "S5.I9", negated: false }]] }] });
  const f = await kopFixture(kopState(project));
  const { $ } = f;
  assert.equal($("run").disabled, false);
  assert.equal(warnOnUnload(f), false);
  recordConfirm(f, false);
  const raw = " S5.I7 ";
  edit(kopControl(f, "operand"), raw);
  assert.equal(warnOnUnload(f), true);
  for (const id of ["run", "save", "validate", "export"]) {
    assert.equal($(id).disabled, true, id);
    $(id).click();
  }
  await flush();
  assert.deepEqual(f.posts(), []);
  assert.deepEqual(f.downloads, []);

  for (const key of ["part-0.1.0.0", "type", "add-section", "del-section", "add-network", "insert-0.0.0.1"]) {
    const control = kopControl(f, key);
    assert.ok(control, key);
    control.click();
    assert.equal(kopControl(f, "operand").value, raw, key);
    assert.equal(kopControl(f, "part-0.0.0.0").getAttribute("aria-pressed"), "true", key);
  }
  edit(kopControl(f, "network"), "1");
  assert.equal(kopControl(f, "network").value, "0");
  dragKop(f, "palette-1", "insert-0.0.0.1");
  assert.equal(kopControl(f, "operand").value, raw);

  const remote = flipContact(project, 2);
  await f.poll(kopState(remote, { mode: "RUN", runEpoch: NEXT_RUN_EPOCH }));
  assert.equal(kopControl(f, "operand").value, raw);
  assert.equal(kopControl(f, "operand").readOnly, true);
  assert.match(kopControl(f, "part-0.2.0.0").getAttribute("aria-label"), /Öffner: S5.I3/);
  assert.equal($("stop").disabled, false);
  f.reply("mode", () => kopState(remote, { runEpoch: THIRD_RUN_EPOCH }));
  $("stop").click();
  await flush();
  assert.equal($("mode").dataset.mode, "STOP");
  assert.equal(kopControl(f, "operand").value, raw);
  await f.poll(kopState(project));
  assert.equal(kopControl(f, "operand").value, raw);
  assert.notEqual(kopControl(f, "operand").readOnly, true);
  assert.equal($("run").disabled, true);
  recordConfirm(f, true);
  const discard = findDescendant($("kop-editor"), (node) => node.tag === "button" && /Eingabe verwerfen/.test(node.textContent));
  assert.ok(discard);
  assert.equal(discard.disabled, false);
  discard.click();
  assert.equal(kopControl(f, "operand").value, "S5.I0");
  assert.equal(warnOnUnload(f), false);
  assert.deepEqual(await exportedProject(f), v3(project));
  assert.deepEqual(f.posts(), [{ path: "/api/mode", payload: { mode: "STOP" } }]);

  // Positivkontrolle: Derselbe Drag/Drop ändert ohne offene Eingabe den Graphen.
  dragKop(f, "palette-1", "insert-0.0.0.1");
  const inserted = structuredClone(project);
  inserted.graph.rungs[0].sections[0].branches[0].push({ operand: "S5.I0", negated: true });
  assert.deepEqual(await exportedProject(f), v3(inserted));
});

test("KOP: SAVE bricht nach laufendem GET auch ohne zusätzliche Graphänderung bei offener Eingabe ab", async () => {
  const f = await kopFixture();
  clickKop(f, "type");
  const pending = deferred();
  f.startStatePoll(pending.promise);
  assert.equal(f.$("save").disabled, false);
  f.$("save").click();
  edit(kopControl(f, "operand"), "S5.I7");
  pending.resolve(kopState());
  await flush();
  assert.deepEqual(f.posts(), []);
  assert.equal(f.$("mode").dataset.mode, "STOP");
  assert.equal(f.$("save").disabled, true);
  assert.equal(kopControl(f, "operand").value, "S5.I7");
});

test("KOP: RUN sperrt den Editor schon während des GET; vorgemerktes STOP verhindert den RUN-POST", async () => {
  const f = await kopFixture();
  const { $ } = f;
  const pending = deferred();
  f.reply("mode", () => kopState(KOP, { runEpoch: NEXT_RUN_EPOCH }));
  f.startStatePoll(pending.promise);
  assert.equal($("run").disabled, false);
  $("run").click();
  await assertKopLocked(f);
  assert.equal($("stop").disabled, false);
  $("stop").click();
  assert.match($("feedback").textContent, /STOP vorgemerkt/);
  assert.deepEqual(f.posts(), []);

  pending.resolve(kopState());
  await flush();
  assert.deepEqual(f.posts(), [stopPost]);
  assert.equal($("mode").dataset.mode, "STOP");
  clickKop(f, "type");
  assert.deepEqual(await exportedProject(f), v3(flipContact()));
});

test("KOP: misslungener oder abgebrochener Import verliert weder Graphentwurf noch offenen Operand", async () => {
  const f = await kopFixture();
  clickKop(f, "type");
  assert.equal(f.$("save").disabled, false);
  edit(kopControl(f, "operand"), "S5.I7");
  assert.equal(f.$("save").disabled, true);
  const pending = deferred();
  const file = f.$("project-file");
  file.files = [{ text: () => pending.promise }];
  file.dispatchEvent(new Event("change"));
  assert.equal(f.$("import").disabled, true);
  assert.equal(warnOnUnload(f), true);
  const declined = recordConfirm(f, false);
  pending.resolve('{"version":3');
  await flush();
  assert.match(f.$("feedback").textContent, /Import fehlgeschlagen/);
  assert.deepEqual(declined, []);
  assert.equal(kopControl(f, "operand").value, "S5.I7");

  file.files = [];
  file.dispatchEvent(new Event("change"));
  await f.importProject(v3(flipContact(KOP, 2)));
  assert.equal(declined.length, 1);
  assert.equal(kopControl(f, "operand").value, "S5.I7");
  assert.equal(warnOnUnload(f), true);
  for (const id of ["run", "save", "validate", "export"]) assert.equal(f.$(id).disabled, true, id);
  assert.deepEqual(f.posts(), []);
  submitOperand(kopControl(f, "operand"));
  const expected = flipContact();
  expected.graph.rungs[0].sections[0].branches[0][0].operand = "S5.I7";
  assert.equal(f.$("save").disabled, false);
  assert.deepEqual(await exportedProject(f), v3(expected));
});

for (const [action, expected, replace] of [
  ["Serverstand laden", v3(KOP), (f) => f.$("discard").click()],
  ["V3 importieren", v3(flipContact(KOP, 2)), (f) => f.importProject(v3(flipContact(KOP, 2)))],
  ["zu ST wechseln", { version: 1, addresses: KOP.addresses, program: "" }, (f) => f.$("kop-st").click()],
]) {
  test(`KOP: ${action} verwirft auch einen allein offenen Operand erst nach Bestätigung`, async () => {
    const f = await kopFixture();
    edit(kopControl(f, "operand"), "S5.I7");
    const declined = recordConfirm(f, false);
    await replace(f);
    assert.equal(declined.length, 1);
    assert.equal(kopControl(f, "operand").value, "S5.I7");
    assert.equal(warnOnUnload(f), true);
    assert.equal(f.$("run").disabled, true);
    const accepted = recordConfirm(f, true);
    await replace(f);
    assert.deepEqual(accepted, declined);
    assert.equal(f.$("validate").disabled, false);
    assert.equal(warnOnUnload(f), action !== "Serverstand laden");
    assert.deepEqual(await exportedProject(f), expected);
    assert.deepEqual(f.posts(), []);
  });
}

test("KOP: echte Bearbeitung entwertet verspätete Prüfungen, aktuelle Graphdiagnose bleibt präzise", async () => {
  const f = await kopFixture();
  const { $ } = f;
  const pending = deferred();
  f.reply("validate", () => pending.promise);
  $("validate").click();
  assert.equal($("diagnostics").getAttribute("aria-busy"), "true");
  // Syntaktisch gültiges, aber nicht konfiguriertes Eingangssignal: Serverdiagnose testen.
  const operand = kopControl(f, "operand");
  edit(operand, "S6.I0");
  operand.parent.dispatchEvent(new Event("submit", { cancelable: true }));
  const draft = structuredClone(KOP);
  draft.graph.rungs[0].sections[0].branches[0][0].operand = "S6.I0";
  assert.equal($("diagnostics").textContent, "");
  assert.equal($("diagnostics").getAttribute("aria-busy"), null);
  pending.resolve({ valid: true, diagnostics: [] });
  await flush();
  assert.equal($("diagnostics").textContent, "");

  const message = "Netzwerk 1, Abschnitt 1, Zweig 1, Kontakt 1: Station 6 ist nicht konfiguriert.";
  f.reply("validate", () => ({ valid: false, diagnostics: [{ field: "graph", message }] }));
  $("validate").click();
  await flush();
  assert.match($("diagnostics").textContent, /ungültig/);
  assert.ok($("diagnostics").textContent.includes(`Kontaktplan: ${message}`));
  assert.equal($("diagnostics").querySelector("button"), null);
  assert.deepEqual(f.locations, []);

  f.reply("project", () => ({ error: message }), 400);
  $("save").click();
  await flush();
  assert.ok($("feedback").textContent.includes(message));
  assert.equal($("run").disabled, true);
  assert.deepEqual(await exportedProject(f), v3(draft));
  assert.deepEqual(f.posts(), [
    { path: "/api/validate", payload: KOP },
    { path: "/api/validate", payload: draft },
    { path: "/api/project", payload: { ...draft, expected: KOP } },
  ]);
});

test("KOP: fehlende oder fehlerhafte Validierungsantwort ändert weder Zustand noch Projektart", async () => {
  const f = await kopFixture();
  const { $ } = f;
  for (const [status, response, error] of [
    [404, null, /HTTP 404/],
    [200, null, /Ungültige Prüfantwort/],
    [200, { valid: false, diagnostics: [{ field: "kop", message: "Unbekanntes Feld" }] }, /Ungültige Prüfantwort/],
  ]) {
    f.reply("validate", () => response, status);
    $("validate").click();
    await flush();
    assert.match($("diagnostics").textContent, /Prüfung nicht möglich/);
    assert.match($("diagnostics").textContent, error);
    assert.equal($("diagnostics").getAttribute("aria-busy"), null);
    assert.equal($("mode").dataset.mode, "STOP");
    assertKopDraft(f);
  }
  assert.deepEqual(await exportedProject(f), v3(KOP));
  assert.deepEqual(f.posts(), Array.from({ length: 3 }, () => ({ path: "/api/validate", payload: KOP })));
});

test("KOP: beide expliziten Sprachwechsel bestätigen; Rückwechsel speichert vollständiges expected und V1", async () => {
  const f = await kopFixture(stateOf());
  const { $ } = f;
  const declined = recordConfirm(f, false);
  $("kop-new").click();
  assert.equal(declined.length, 1);
  assert.match(declined[0], /ST-Quelltext verwerfen.*KOP/);
  assert.equal($("editor").value, BASE.program);
  assert.equal($("kop-panel").hidden, true);
  assert.deepEqual(f.posts(), []);

  const accepted = recordConfirm(f, true);
  $("kop-new").click();
  assert.deepEqual(accepted, declined);
  assertKopDraft(f);
  const created = structuredClone({ ...KOP, addresses: BASE.addresses, symbols: BASE.symbols });
  created.graph.rungs[0].sections.length = 1;
  assert.deepEqual(await exportedProject(f), v3(created));
  f.reply("project", () => kopState(created, { runEpoch: NEXT_RUN_EPOCH }));
  $("save").click();
  await flush();

  const keepGraph = recordConfirm(f, false);
  $("kop-st").click();
  assert.equal(keepGraph.length, 1);
  assert.match(keepGraph[0], /Kontaktplan verwerfen.*ST/);
  assert.deepEqual(await exportedProject(f), v3(created));
  const leaveGraph = recordConfirm(f, true);
  $("kop-st").click();
  assert.deepEqual(leaveGraph, keepGraph);
  assert.equal($("kop-panel").hidden, true);
  assert.equal($("editor").disabled, false);
  assert.equal($("editor").value, "");
  assert.equal($("run").disabled, true);
  assert.equal($("bench-inspect").disabled, true); // Serverprojekt bis zum Speichern noch KOP.
  f.row(0).remove.click();
  const st = { addresses: BASE.addresses, symbols: [], program: "S5.Q0 := S5.I0;" };
  edit($("editor"), st.program);
  f.reply("project", () => stateOf(st, { runEpoch: THIRD_RUN_EPOCH }));
  $("save").click();
  await flush();
  assert.equal($("run").disabled, false);
  assert.equal($("bench-inspect").disabled, false);
  assert.equal($("library-choose").disabled, false);
  assert.deepEqual(await exportedProject(f), { version: 1, addresses: st.addresses, program: st.program });
  assert.deepEqual(f.posts(), [
    { path: "/api/project", payload: { ...created, expected: BASE } },
    { path: "/api/project", payload: { ...st, expected: created } },
  ]);
});

test("KOP: ohne Editor keine Neuanlage, kein V3-Import, kein editierter KOP-Speicherpfad und kein ST-Fallback", async () => {
  const st = await fixture();
  assert.equal(st.$("kop-new").disabled, true);
  await st.importProject(v3(KOP));
  assert.match(st.$("feedback").textContent, /Import fehlgeschlagen: Kontaktplan-Editor.*nicht verfügbar/);
  assert.equal(st.$("editor").value, BASE.program);
  assert.deepEqual(st.posts(), []);

  const f = await fixture(kopState());
  const { $ } = f;
  assertKopDraft(f);
  assert.match($("draft").textContent, /Kontaktplan-Editor nicht verfügbar.*nur lesbar/);
  for (const id of ["addresses", "add-symbol", "save"]) assert.equal($(id).disabled, true, id);
  assert.equal($("kop-editor").children.length, 0);
  await f.importProject(v3(flipContact()));
  assert.match($("feedback").textContent, /Kontaktplan-Editor.*nicht verfügbar/);
  assert.deepEqual(await exportedProject(f), v3(KOP));
  assert.deepEqual(f.posts(), []);
});

test("KOP: in RUN bleibt der Kontaktplan unverändert und ist erst nach STOP wieder bearbeitbar", async () => {
  const f = await kopFixture(kopState(KOP, { mode: "RUN" }));
  const { $ } = f;
  await assertKopLocked(f);
  $("save").click();
  assert.deepEqual(f.posts(), []);
  await f.poll(kopState(KOP, { mode: "RUN", io: { 5: { inputs: 3, outputs: 1 } } }));
  await assertKopLocked(f);
  f.reply("mode", () => kopState(KOP, { runEpoch: NEXT_RUN_EPOCH }));
  assert.equal($("stop").disabled, false);
  $("stop").click();
  await flush();
  assert.equal($("mode").dataset.mode, "STOP");
  assert.equal($("run").disabled, false);
  assert.equal($("save").disabled, true);
  clickKop(f, "type");
  assert.equal($("save").disabled, false);
  assert.equal($("run").disabled, true);
  assert.deepEqual(await exportedProject(f), v3(flipContact()));
  assert.deepEqual(f.posts(), [stopPost]);
});

for (const timedOut of [false, true]) {
  test(`KOP: STOP nach gesendetem RUN bleibt bis ${timedOut ? "zum RUN-Timeout" : "zur RUN-Antwort"} vorgemerkt`, async () => {
    const f = await kopFixture();
    const { $ } = f;
    const run = deferred();
    const stop = deferred();
    f.reply("mode", ({ mode }) => mode === "RUN" ? run.promise : stop.promise);
    $("run").click();
    await flush();
    const start = kopRunPost();
    assert.deepEqual(f.posts(), [start]);
    await assertKopLocked(f);
    assert.equal($("stop").disabled, false);
    $("stop").click();
    assert.match($("feedback").textContent, /STOP vorgemerkt/);
    assert.equal($("stop").disabled, true);
    await flush();
    assert.deepEqual(f.posts(), [start]);

    if (timedOut) run.reject(Object.assign(new Error(), { name: "TimeoutError" }));
    else run.resolve(kopState(KOP, { mode: "RUN" }));
    await flush();
    assert.deepEqual(f.posts(), [start, stopPost]);
    const stopped = kopState(KOP, { runEpoch: NEXT_RUN_EPOCH });
    stop.resolve(stopped);
    await flush();
    await f.poll(stopped);
    assert.equal($("mode").dataset.mode, "STOP");
    assert.equal($("run").disabled, false);
    assert.deepEqual(f.posts(), [start, stopPost]);
    f.reply("mode", () => kopState(KOP, { mode: "RUN", runEpoch: NEXT_RUN_EPOCH }));
    $("run").click();
    await flush();
    assert.deepEqual(f.posts(), [start, stopPost, kopRunPost(KOP, NEXT_RUN_EPOCH)]);
    assert.equal($("mode").dataset.mode, "RUN");
  });
}

test("KOP: STOP ist auch nach einem RUN-Timeout und einer STOP-Zwischenabfrage noch möglich", async () => {
  const f = await kopFixture();
  const { $ } = f;
  const run = deferred();
  const recovery = deferred();
  f.setState(recovery.promise);
  f.reply("mode", ({ mode }) => mode === "RUN" ? run.promise : kopState(KOP, { runEpoch: NEXT_RUN_EPOCH }));
  $("run").click();
  await flush();
  assert.deepEqual(f.posts(), [kopRunPost()]);
  run.reject(Object.assign(new Error(), { name: "TimeoutError" }));
  await flush();
  assert.equal($("stop").disabled, false);

  // Der GET kann STOP sehen, bevor der Server den bereits abgeschickten RUN verarbeitet hat.
  recovery.resolve(kopState());
  await flush();
  assert.equal($("mode").dataset.mode, "STOP");
  assert.equal($("stop").disabled, false);
  $("stop").click();
  await flush();
  await f.poll(kopState(KOP, { runEpoch: NEXT_RUN_EPOCH }));
  assert.deepEqual(f.posts(), [kopRunPost(), stopPost]);
  assert.equal($("mode").dataset.mode, "STOP");
});

test("KOP: ein nach dem RUN-Klick eintreffender GET bindet den Start nicht an eine neue Epoche", async () => {
  const f = await kopFixture();
  const { $ } = f;
  const pending = deferred();
  const stopped = kopState(KOP, { runEpoch: NEXT_RUN_EPOCH });
  f.startStatePoll(pending.promise);
  f.reply("mode", () => ({ error: "RUN-Epoche veraltet." }), 409);
  assert.equal($("run").disabled, false);
  $("run").click();
  await flush();
  assert.deepEqual(f.posts(), []);

  pending.resolve(stopped);
  await flush();
  await f.poll(stopped);
  assert.deepEqual(f.posts(), []);
  assert.match($("feedback").textContent, /Start abgebrochen/);
  assert.equal($("mode").dataset.mode, "STOP");
  assert.equal($("run").disabled, false);

  f.reply("mode", () => kopState(KOP, { mode: "RUN", runEpoch: NEXT_RUN_EPOCH }));
  $("run").click();
  await flush();
  assert.deepEqual(f.posts(), [kopRunPost(KOP, NEXT_RUN_EPOCH)]);
  assert.equal($("mode").dataset.mode, "RUN");
});

test("KOP: fehlende RUN-Epoche sperrt nur den Start, auch wenn vorher eine Epoche bekannt war", async () => {
  const legacyState = kopState(KOP, { runEpoch: undefined });
  const f = await kopFixture(legacyState);
  const { $ } = f;
  assert.equal($("run").disabled, true);
  $("run").click();
  await f.poll(kopState());
  assert.equal($("run").disabled, false);
  await f.poll(legacyState);
  assert.equal($("connection").textContent, "Simulator verbunden");
  assert.equal($("run").disabled, true);
  $("run").click();
  assert.deepEqual(await exportedProject(f), v3(KOP));
  assert.deepEqual(f.posts(), []);

  await f.poll(kopState(KOP, { mode: "RUN", runEpoch: undefined }));
  assert.equal($("stop").disabled, false);
  f.reply("mode", () => kopState(KOP, { runEpoch: NEXT_RUN_EPOCH }));
  $("stop").click();
  await flush();
  assert.deepEqual(f.posts(), [stopPost]);
  assert.equal($("mode").dataset.mode, "STOP");
  assert.equal($("run").disabled, false);
});

test("KOP: GET ohne Graph wechselt nicht still zu ST; Laden des Serverstands verlangt Zustimmung", async () => {
  const f = await kopFixture();
  const { $ } = f;
  const st = { addresses: [5], program: "", symbols: [] };
  await f.poll(stateOf(st));
  assertKopDraft(f);
  assert.match($("draft").textContent, /Serverprojekt geändert.*Serverprojekt: ST, Entwurf: KOP/);
  assert.equal($("run").disabled, true);
  assert.equal($("save").disabled, true);
  assert.deepEqual(await exportedProject(f), v3(KOP));
  const declined = recordConfirm(f, false);
  $("discard").click();
  assert.equal(declined.length, 1);
  assert.match(declined[0], /Kontaktplan verwerfen.*ST/);
  assertKopDraft(f);
  const accepted = recordConfirm(f, true);
  $("discard").click();
  assert.deepEqual(accepted, declined);
  assert.equal($("editor").disabled, false);
  assert.equal($("kop-panel").hidden, true);
  assert.equal($("run").disabled, false);
  assert.deepEqual(await exportedProject(f), { version: 1, addresses: [5], program: "" });
  assert.deepEqual(f.posts(), []);
});

test("KOP: unvollständige und inkonsistente Zustände sperren Betrieb, bis wieder ein gültiges V3 vorliegt", async () => {
  const f = await kopFixture();
  const { $ } = f;
  const withoutSymbols = kopState();
  delete withoutSymbols.symbols;
  const malformed = structuredClone(KOP.graph);
  malformed.rungs[0].sections[1].branches[1] = [];
  for (const [label, response] of [
    ["keine Antwort", null],
    ["fehlende Symbole", withoutSymbols],
    ["ST-Parallelquelle", { ...kopState(), program: BASE.program }],
    ["Graph null", { ...kopState(), graph: null }],
    ["falsche Sprache", { ...kopState(), graph: { ...KOP.graph, language: "ST" } }],
    ["leerer Zweig", { ...kopState(), graph: malformed }],
  ]) {
    await f.poll(response);
    assert.match($("connection").textContent, /Zustand nicht aktuell/, label);
    for (const id of ["run", "save", "validate"]) assert.equal($(id).disabled, true, `${label}: ${id}`);
    assertKopDraft(f);
    assert.deepEqual(await exportedProject(f), v3(KOP));
  }
  await f.poll(kopState());
  assert.equal($("connection").textContent, "Simulator verbunden");
  assert.equal($("run").disabled, false);
  assert.deepEqual(f.posts(), []);
});

for (const action of ["run", "save"]) {
  test(`KOP: ${action} wartet auf einen laufenden GET und bricht bei reiner Graphänderung ab`, async () => {
    const f = await kopFixture();
    const { $ } = f;
    if (action === "save") clickKop(f, "type");
    assert.equal($(action).disabled, false);
    const pending = deferred();
    f.startStatePoll(pending.promise);
    $(action).click();
    await flush();
    assert.deepEqual(f.posts(), []);

    const latest = flipContact(KOP, 2);
    pending.resolve(kopState(latest, { runEpoch: NEXT_RUN_EPOCH }));
    await flush();
    assert.deepEqual(f.posts(), []);
    assert.match($("feedback").textContent, action === "run" ? /Start abgebrochen/ : /Speichern abgebrochen/);
    if (action === "save") assert.match($("draft").textContent, /Serverprojekt geändert/);
    assert.deepEqual(await exportedProject(f), v3(action === "run" ? latest : flipContact()));
  });
}

test("KOP: verspätetes Speichern lässt neuere Strukturänderungen stehen und GET wartet auf POST", async () => {
  const f = await kopFixture();
  const { $ } = f;
  const pending = deferred();
  clickKop(f, "type");
  const submitted = flipContact();
  f.reply("project", () => pending.promise);
  $("save").click();
  await flush();
  assert.deepEqual(f.posts(), [{ path: "/api/project", payload: { ...submitted, expected: KOP } }]);

  clickKop(f, "part-0.2.0.0");
  clickKop(f, "type");
  const latest = flipContact(submitted, 2);
  const stateGets = () => f.calls.filter(({ method, path }) => method === "GET" && path === "/api/state").length;
  const before = stateGets();
  f.startStatePoll(kopState());
  assert.equal(stateGets(), before);
  pending.resolve(kopState(submitted, { runEpoch: NEXT_RUN_EPOCH }));
  await flush();
  assert.match($("feedback").textContent, /Neuere Änderungen bleiben/);
  assert.equal($("save").disabled, false);
  assert.equal($("run").disabled, true);
  assert.deepEqual(await exportedProject(f), v3(latest));

  await f.poll(kopState(submitted, { runEpoch: NEXT_RUN_EPOCH }));
  assert.equal(stateGets(), before + 1);
  assert.deepEqual(await exportedProject(f), v3(latest));
  f.reply("project", () => kopState(latest, { runEpoch: THIRD_RUN_EPOCH }));
  $("save").click();
  await flush();
  assert.deepEqual(f.posts().at(-1), { path: "/api/project", payload: { ...latest, expected: submitted } });
  assert.equal($("run").disabled, false);
});

test("KOP: verspätetes Speichern darf bestätigten Import eines ST-Entwurfs nicht überschreiben", async () => {
  const f = await kopFixture();
  const { $ } = f;
  const pending = deferred();
  const submitted = flipContact();
  clickKop(f, "type");
  f.reply("project", () => pending.promise);
  $("save").click();
  await flush();
  const confirm = recordConfirm(f, true);
  const st = { addresses: BASE.addresses, symbols: [], program: BASE.program.replace("Start", "S5.I0") };
  const file = { version: 1, addresses: st.addresses, program: st.program };
  await f.importProject(file);
  assert.equal(confirm.length, 1);
  assert.match(confirm[0], /Kontaktplan verwerfen.*ST/);
  assert.equal($("save").disabled, true);
  pending.resolve(kopState(submitted, { runEpoch: NEXT_RUN_EPOCH }));
  await flush();
  assert.match($("feedback").textContent, /Neuere Änderungen bleiben/);
  assert.deepEqual(await exportedProject(f), file);
  assert.equal($("run").disabled, true);
  f.reply("project", () => stateOf(st, { runEpoch: THIRD_RUN_EPOCH }));
  $("save").click();
  await flush();
  assert.deepEqual(f.posts(), [
    { path: "/api/project", payload: { ...submitted, expected: KOP } },
    { path: "/api/project", payload: { ...st, expected: submitted } },
  ]);
  assert.equal($("run").disabled, false);
});

for (const [action, api, mode] of [["save", "project", "STOP"], ["run", "mode", "RUN"]]) {
  test(`KOP: ${action} bestätigt keine fehlende oder vom Auftrag abweichende Projektantwort`, async (t) => {
    for (const [label, response] of [
      ["HTTP 404", undefined],
      ["leere Antwort", null],
      ["nur ST-Hülle", stateOf(KOP, { mode })],
      ["anderer Kontaktplan", kopState(flipContact(KOP, 2), { mode })],
    ]) {
      await t.test(label, async () => {
        const f = await kopFixture();
        const { $ } = f;
        if (action === "save") clickKop(f, "type");
        const draft = action === "save" ? flipContact() : KOP;
        const recovery = deferred();
        f.setState(recovery.promise);
        f.reply(api, () => response, response === undefined ? 404 : 200);
        $(action).click();
        await flush();
        assert.deepEqual(f.posts(), [action === "save"
          ? { path: `/api/${api}`, payload: { ...draft, expected: KOP } } : kopRunPost()]);
        const feedback = $("feedback").textContent;
        const exported = await exportedProject(f);
        recovery.resolve(kopState());
        await flush();
        assert.match(feedback, /Änderung nicht bestätigt/);
        assert.deepEqual(exported, v3(draft));
        assert.equal($("mode").dataset.mode, "STOP");
        assertKopDraft(f);
      });
    }
  });
}

const FUP = {
  addresses: [5], program: "", symbols: [], graph: { language: "FUP", nodes: [
    { id: 1, type: "IN", x: 0, y: 0, operand: "S5.I0" },
    { id: 2, type: "OUT", x: 1, y: 0, operand: "S5.Q0" },
  ], wires: [{ from: 1, to: 2, pin: 0 }] },
};
const v4 = (project = FUP) => ({ version: 4, ...project });
const fupState = (project = FUP, options) => ({
  ...stateOf(project, { runEpoch: RUN_EPOCH, ...options }), graph: project.graph,
});
const fupFixture = (state = fupState()) => fixture(state, { kop: true, fup: true });
const fupControl = (f, key, root = f.$("fup-editor")) => findDescendant(root, (node) => node.dataset.fupFocus === key);

function clickFup(f, key) {
  const control = fupControl(f, key);
  assert.ok(control, `FUP-Bedienelement ${key} fehlt`);
  assert.equal(control.disabled, false, key);
  control.click();
}

function submitFup(f, key) {
  const control = fupControl(f, key);
  assert.ok(control, `FUP-Formularaktion ${key} fehlt`);
  assert.equal(control.disabled, false, key);
  control.parent.dispatchEvent(new Event("submit", { cancelable: true }));
}

function moveFupInput(f, x) {
  clickFup(f, "node-1");
  clickFup(f, "move");
  edit(fupControl(f, "column"), String(x));
  submitFup(f, "position-submit");
}

function fupWithLayout(x) {
  const project = structuredClone(FUP);
  project.graph.nodes[0].x = x;
  return project;
}

function assertFupView(f) {
  const { $ } = f;
  assert.equal($("fup-panel").hidden, false);
  assert.equal($("fup-new").hidden, true);
  assert.equal($("kop-panel").hidden, true);
  assert.equal($("kop-new").hidden, false);
  assert.equal($("kop-st").hidden, false);
  assert.equal($("validate").textContent, "FUP prüfen");
  assert.equal($("editor").value, "");
  assert.equal($("editor").disabled, true);
  for (const id of ["st-editor", "bench-transfer", "library", "builder-panel", "io-map"]) {
    assert.equal($(id).hidden, true, `${id} soll im Funktionsplan verborgen sein`);
  }
  for (const id of ["bench-inspect", "bench-preview", "bench-download", "library-choose", "library-check", "library-insert"]) {
    assert.equal($(id).disabled, true, `${id} soll im Funktionsplan gesperrt sein`);
  }
  const { project, error, stations, mode } = f.snapshot.get();
  assert.deepEqual({ project, stations, mode }, { project: null, stations: null, mode: null });
  assert.match(error, /Funktionspläne.*nicht für die ST-E\/A-Zuordnung/);
}

test("FUP: ausgeliefertes HTML bindet KOP und FUP vor app.js ein", () => {
  const html = readFileSync(join(__dirname, "../..", "web", "index.html"), "utf8");
  const scripts = [...html.matchAll(/<script\b[^>]*\bsrc="([^"]+)"[^>]*\bdefer\b[^>]*>/g)].map(([, src]) => src);
  for (const file of ["kop.js", "fup.js"]) assert.ok(scripts.includes(file) && scripts.indexOf(file) < scripts.indexOf("app.js"), file);
  assert.match(html, /<button\b[^>]*id="fup-new"[^>]*>Neuer Funktionsplan<\/button>/);
  assert.match(html, /<section\b[^>]*id="fup-panel"[^>]*>[\s\S]*?<div\b[^>]*id="fup-editor"/);
});

test("FUP: echtes V4-Beispiel importieren, zeichnen, prüfen, speichern, starten und stoppen", async () => {
  const f = await fupFixture(stateOf());
  const { $ } = f;
  const text = readFileSync(join(__dirname, "../..", "examples", "funktionsplan.json"), "utf8");
  const { version, ...project } = JSON.parse(text);
  assert.equal(version, 4);
  assert.deepEqual(project, {
    addresses: [5], program: "", symbols: ["Wahl", "Links", "Rechts", "Lampe"].map((name, i) => ({
      name, address: 5, port: i === 3 ? "Q" : "I", bit: i === 3 ? 0 : i,
    })),
    graph: { language: "FUP", nodes: [
      [1, "IN", 0, 1, "Wahl"], [2, "IN", 0, 0, "Links"], [3, "IN", 0, 3, "Rechts"],
      [4, "NOT", 1, 2], [5, "AND", 2, 0], [6, "AND", 2, 3], [7, "OR", 3, 1], [8, "OUT", 4, 1, "Lampe"],
    ].map(([id, type, x, y, operand]) => ({ id, type, x, y, ...(operand === undefined ? {} : { operand }) })),
    wires: [[1, 4, 0], [1, 5, 0], [2, 5, 1], [4, 6, 0], [3, 6, 1], [5, 7, 0], [6, 7, 1], [7, 8, 0]]
      .map(([from, to, pin]) => ({ from, to, pin })) },
  });

  const declined = recordConfirm(f, false);
  await f.importProject(new Blob([text]));
  assert.equal(declined.length, 1);
  assert.match(declined[0], /ST-Quelltext verwerfen.*FUP/);
  assert.equal($("editor").value, BASE.program);
  assert.equal($("fup-panel").hidden, true);
  const accepted = recordConfirm(f, true);
  await f.importProject(new Blob([text]));
  assert.deepEqual(accepted, declined);
  assertFupView(f);
  assert.equal($("symbol-rows").children.length, 4);
  assert.match(fupControl(f, "node-8").getAttribute("aria-label"), /Block #8.*OUT.*Lampe/);
  assert.match(fupControl(f, "in-7-1").getAttribute("aria-label"), /Eingangspin 1 von Block #6/);
  assert.match(fupControl(f, "out-1").getAttribute("aria-label"), /2 Leitungen/);
  assert.ok(findDescendant($("fup-editor"), (node) => node.tag === "circle" && node.getAttribute("class") === "fup-junction"));
  await selectLibrary(f);
  $("bench-inspect").click();
  assertNoLibraryPreview(f);
  assert.deepEqual(f.posts(), []);
  assert.equal($("run").disabled, true);
  assert.deepEqual(await exportedProject(f), v4(project));
  assert.equal(await f.exports.at(-1).text(), JSON.stringify(v4(project)));

  f.reply("validate", () => ({ valid: false, diagnostics: [{ field: "graph", message: "Block 8, Pin 0: Testmeldung." }] }));
  $("validate").click();
  await flush();
  assert.match($("diagnostics").textContent, /Entwurf ist ungültig.*Funktionsplan: Block 8, Pin 0/);
  assert.equal($("diagnostics").querySelector("button"), null);
  f.reply("validate", () => ({ valid: true, diagnostics: [] }));
  $("validate").click();
  await flush();
  assert.match($("diagnostics").textContent, /Entwurf ist gültig/);

  assert.equal($("save").disabled, false);
  f.reply("project", () => fupState(project, { runEpoch: NEXT_RUN_EPOCH }));
  $("save").click();
  await flush();
  assert.match($("feedback").textContent, /Projekt gespeichert/);
  assert.equal($("save").disabled, true);
  assert.equal($("run").disabled, false);

  f.reply("mode", ({ mode }) => fupState(project, mode === "RUN"
    ? { mode, runEpoch: NEXT_RUN_EPOCH, io: { 5: { inputs: 3, outputs: 1 } } }
    : { mode, runEpoch: THIRD_RUN_EPOCH, io: { 5: { inputs: 3, outputs: 0 } } }));
  $("run").click();
  await flush();
  assert.equal($("mode").dataset.mode, "RUN");
  assert.match($("fup-editor").textContent, /Nur Anzeige/);
  assert.equal(fupControl(f, "palette-IN"), null);
  assert.equal(fupControl(f, "operand").readOnly, true);
  for (const id of ["addresses", "add-symbol", "kop-new", "kop-st", "save", "import"]) assert.equal($(id).disabled, true, id);
  await f.importProject(v3(KOP)); // Auch direkt ausgelöste Dateiwechsel sind in RUN gesperrt.
  assert.match($("feedback").textContent, /nur in STOP importiert/);
  assertFupView(f);
  $("stop").click();
  await flush();
  assert.equal($("mode").dataset.mode, "STOP");
  assert.match($("feedback").textContent, /STOP bestätigt/);
  assert.ok(fupControl(f, "palette-IN"));
  assert.deepEqual(await exportedProject(f), v4(project));
  assert.deepEqual(f.posts(), [
    { path: "/api/validate", payload: project },
    { path: "/api/validate", payload: project },
    { path: "/api/project", payload: { ...project, expected: BASE } },
    runPost(project, NEXT_RUN_EPOCH),
    stopPost,
  ]);
});

test("FUP: V4-Import ersetzt Symbole aus sauberem V2-ST ohne Quelltext erst nach Bestätigung", async () => {
  const st = { addresses: [5], program: "", symbols: [START] };
  const f = await fupFixture(stateOf(st));
  const before = { version: 2, ...st };
  const incoming = v4({ ...FUP, symbols: [{ ...START, name: "Ersatz" }] });
  assert.deepEqual(await exportedProject(f), before);
  assert.equal(warnOnUnload(f), false);

  const declined = recordConfirm(f, false);
  await f.importProject(incoming);
  assert.equal(declined.length, 1);
  assert.equal(f.$("fup-panel").hidden, true);
  assert.equal(warnOnUnload(f), false);
  assert.deepEqual(await exportedProject(f), before);

  const accepted = recordConfirm(f, true);
  await f.importProject(incoming);
  assert.deepEqual(accepted, declined);
  assertFupView(f);
  assert.deepEqual(await exportedProject(f), incoming);
  assert.deepEqual(f.posts(), []);
});

test("FUP: Versionsbindung, doppelte Schlüssel und Zahlenschreibweise werden vor Ersetzung geprüft", async () => {
  const f = await fupFixture();
  moveFupInput(f, 2);
  const local = v4(fupWithLayout(2));
  const plain = JSON.stringify(v4());
  const questions = recordConfirm(f, true);
  const cases = [
    [v4(KOP), /Version 4.*Funktionsplan/],
    [v3(FUP), /Version 3.*Kontaktplan/],
    [{ ...v4(), version: 1 }, /Unbekannte Felder/],
    [{ ...v4(), version: 2, symbols: [START] }, /Unbekannte Felder/],
    [{ ...v4(), program: " " }, /leeren Programmtext/],
    [{ ...v4(), run_epoch: RUN_EPOCH }, /Unbekannte Felder/],
  ].map(([file, message]) => [JSON.stringify(file), message]);
  for (const [member, replacement, message] of [
    ['"version":4', String.raw`"version":3,"vers\u0069on":4`, /Doppelter JSON-Schlüssel/],
    ['"id":1', String.raw`"id":99,"\u0069d":1`, /Doppelter JSON-Schlüssel/],
    ['"pin":0', '"pin":1,"pin":0', /Doppelter JSON-Schlüssel/],
    ['"version":4', String.raw`"vers\u0069on":4.0`, /Version 4.*Ganzzahlen/],
    ['"id":1', '"id":1e0', /Version 4.*Ganzzahlen/],
    ['"x":0', '"x":0.0', /Version 4.*Ganzzahlen/],
    ['"pin":0', '"pin":0e+0', /Version 4.*Ganzzahlen/],
    ['[5]', '[5.0]', /Version 4.*Ganzzahlen/],
  ]) {
    const text = plain.replace(member, replacement);
    assert.notEqual(text, plain);
    assert.deepEqual(JSON.parse(text), v4()); // Der native Parser würde keinen Unterschied erkennen.
    cases.push([text, message]);
  }
  for (const [text, message] of cases) {
    await f.importProject(new Blob([text]));
    assert.match(f.$("feedback").textContent, /Import fehlgeschlagen/);
    assert.match(f.$("feedback").textContent, message);
    assert.deepEqual(await exportedProject(f), local);
  }
  assert.deepEqual(questions, []);

  const alias = "wahl1e0";
  const valid = structuredClone(FUP);
  valid.symbols = [{ ...START, name: alias }];
  valid.graph.nodes[0].operand = alias;
  const validText = JSON.stringify(v4(valid));
  const boundary = validText.padEnd(65536, " ");
  assert.equal(Buffer.byteLength(boundary), 65536);
  await f.importProject(new Blob([boundary, "\n"]));
  assert.match(f.$("feedback").textContent, /Import fehlgeschlagen.*64 KiB/);
  assert.deepEqual(await exportedProject(f), local);
  await f.importProject(new Blob([boundary]));
  assert.match(f.$("feedback").textContent, /als Entwurf importiert/);
  assert.equal(questions.length, 1);
  assert.deepEqual(await exportedProject(f), v4(valid));
  assert.equal(await f.exports.at(-1).text(), validText);
  assert.deepEqual(f.posts(), []);
});

test("FUP: doppeltes pin und Exponentschreibweise nennen die zweite Leitung beim V4-Import", async () => {
  const f = await fupFixture();
  moveFupInput(f, 2);
  const local = v4(fupWithLayout(2));
  const incoming = structuredClone(v4());
  incoming.graph.nodes.push({ id: 3, type: "OUT", x: 1, y: 1, operand: "S5.Q1" });
  incoming.graph.wires.push({ from: 1, to: 3, pin: 0 });
  const questions = recordConfirm(f, true);
  const plain = JSON.stringify(incoming);
  const secondWire = '"from":1,"to":3,"pin":';
  for (const [invalidPin, message] of [
    ['1,"pin":0', /Doppelter JSON-Schlüssel/i],
    ["0e0", /Ganzzahl|Exponent/i],
  ]) {
    const text = plain.replace(secondWire + "0", secondWire + invalidPin);
    assert.notEqual(text, plain);
    assert.deepEqual(JSON.parse(text), incoming);
    await f.importProject(new Blob([text]));
    const feedback = f.$("feedback").textContent;
    assert.match(feedback, /Import fehlgeschlagen/);
    assert.match(feedback, /\bLeitung(?: an Position)?\s+2\b/i);
    assert.match(feedback, message);
    assert.deepEqual(await exportedProject(f), local);
  }
  assert.deepEqual(questions, []);
  assert.deepEqual(f.posts(), []);
});

test("FUP: strukturell ungültige Pläne ersetzen keinen laufenden Entwurf", async () => {
  const f = await fupFixture();
  moveFupInput(f, 2);
  const questions = recordConfirm(f, true);
  const gate = (id, x, type = "NOT") => ({ id, type, x, y: 1 });
  const wire = (from, to, pin = 0) => ({ from, to, pin });
  for (const [mutate, message] of [
    [(g) => { g.extra = 0; }, /Funktionsplan.*Felder/],
    [(g) => { g.nodes = []; }, /Blöcke.*1 bis 64/],
    [(g) => { g.nodes.length = 65; }, /Blöcke.*1 bis 64/],
    [(g) => { g.wires.length = 129; }, /Leitungen.*0 bis 128/],
    [(g) => { g.nodes[0].type = "ST"; }, /Block #1.*Blocktyp/],
    [(g) => { g.nodes[1].id = 1; }, /Block #1.*mehrfach/],
    [(g) => { g.nodes[1].id = "2"; }, /Block an Position 2.*Ganzzahl/],
    [(g) => { g.nodes[1].id = 65536; }, /Block an Position 2.*65535/],
    [(g) => { g.nodes[1].x = 0; }, /Block #2.*Rasterzelle.*belegt/],
    [(g) => { g.nodes[1].y = 16; }, /Block #2.*0 bis 15/],
    [(g) => { delete g.nodes[0].operand; }, /Block #1.*Felder/],
    [(g) => { g.nodes[0].operand = "S5.Q0"; }, /Block #1.*Eingang/],
    [(g) => { g.nodes[0].operand = "S05.I0"; }, /Block #1.*führende Nullen/],
    [(g) => { g.nodes[1].operand = "S5.I0"; }, /Block #2.*Ausgang/],
    [(g) => { g.nodes[1].operand = "ä"; }, /Block #2.*ASCII/],
    [(g) => { g.nodes[1].operand = "Z".repeat(65); }, /Block #2.*64 Zeichen/],
    [(g) => { g.nodes.push({ ...gate(3, 0), operand: "S5.I0" }); }, /Block #3.*Felder/],
    [(g) => { g.wires[0].extra = false; }, /Leitung 1.*Felder/],
    [(g) => { g.wires[0].to = 0; }, /Leitung 1.*Ganzzahl/],
    [(g) => { g.wires[0].from = 99; }, /Leitung 1.*Block #99.*nicht/],
    [(g) => { g.wires[0].pin = true; }, /Leitung 1.*Block #2.*Eingangspin/],
    [(g) => { g.wires[0].pin = 1; }, /Leitung 1.*Block #2.*Eingangspin/],
    [(g) => { g.nodes.push(gate(3, 0)); g.wires.push(wire(3, 1)); }, /Leitung 2.*Block #1.*keine Eingangspins/],
    [(g) => { g.nodes.push(gate(3, 0)); g.wires.push(wire(2, 3)); }, /Leitung 2.*Pin 0.*Senke/],
    [(g) => { g.nodes.push(gate(3, 0)); g.wires.push(wire(3, 3)); }, /Leitung 2.*Pin 0.*Selbstverbindungen/],
    [(g) => { g.nodes.push(gate(3, 0)); g.wires.push(wire(3, 2)); }, /Leitung 2.*Block #2.*Pin 0.*Treiber/],
    [(g) => {
      g.nodes.push(gate(3, 0), gate(4, 1, "AND"));
      g.wires.push(wire(3, 4), wire(4, 3));
    }, /Leitung 3.*Block #3.*Pin 0.*Zyklus/],
  ]) {
    const file = structuredClone(v4());
    mutate(file.graph);
    await f.importProject(file);
    assert.match(f.$("feedback").textContent, /Import fehlgeschlagen/);
    assert.match(f.$("feedback").textContent, message);
    assert.deepEqual(await exportedProject(f), v4(fupWithLayout(2)));
  }
  assert.deepEqual(questions, []);
  assert.deepEqual(f.posts(), []);
});

test("FUP: azyklische Entwürfe mit fachlichen Lücken bleiben sichtbar und als V4 austauschbar", async () => {
  const f = await fupFixture();
  const second = await fupFixture();
  const { $ } = f;
  for (const [mutate, ui, diagnostic] of [
    [({ graph }) => { graph.nodes.pop(); graph.wires.pop(); }, /Mindestens ein OUT-Block fehlt/, /Mindestens ein OUT-Block/],
    [({ graph }) => { graph.wires.pop(); }, /Block #2, Pin 0.*nicht verbunden/, /Block 2, Pin 0.*nicht verbunden/],
    [({ graph }) => { graph.nodes.push({ id: 3, type: "IN", x: 2, y: 0, operand: "S5.I1" }); }, /Block #3.*keinem OUT/, /Block 3.*keinem OUT/],
    [({ graph }) => { graph.nodes[0].operand = "Unbekannt"; }, /Block #1.*Symbol fehlt/, /Block 1.*Unbekannter Alias/],
    [({ graph }) => { graph.nodes[0].operand = "s6.i0"; }, /Block #1.*Station 6.*nicht konfiguriert/, /Block 1.*Station S6.*nicht konfiguriert/],
    [(draft) => { draft.symbols = [START]; draft.graph.nodes[1].operand = "start"; }, /Block #2.*keinen Ausgang/, /Block 2.*Ausgang/],
    [(draft) => {
      draft.symbols = [{ name: "Lampe", address: 5, port: "Q", bit: 0 }];
      draft.graph.nodes.push({ id: 3, type: "OUT", x: 1, y: 1, operand: "lampe" });
      draft.graph.wires.push({ from: 1, to: 3, pin: 0 });
    }, /Block #3.*Ausgang S5\.Q0.*mehrfach/, /Block 3.*Ausgang S5\.Q0.*bereits/],
  ]) {
    const draft = structuredClone(FUP);
    mutate(draft);
    await f.importProject(v4(draft));
    assert.match($("feedback").textContent, /als Entwurf importiert/);
    assertFupView(f);
    assert.match($("fup-editor").textContent, /Unfertiger Entwurf/);
    assert.match($("fup-editor").textContent, ui);
    for (const id of ["run", "save"]) {
      assert.equal($(id).disabled, true, id);
      $(id).click();
    }
    $("validate").click();
    await flush();
    assert.match($("diagnostics").textContent, /Entwurf ist ungültig.*Funktionsplan:/);
    assert.match($("diagnostics").textContent, diagnostic);
    assert.deepEqual(await exportedProject(f), v4(draft));
    await second.importProject(f.exports.at(-1));
    assert.match(second.$("fup-editor").textContent, ui);
    assert.deepEqual(await exportedProject(second), v4(draft));
  }
  assert.deepEqual(f.posts(), []);
  assert.deepEqual(second.posts(), []);
});

test("FUP: Stationswechsel auf S6 erhält S5-Symbole und Operanden im austauschbaren V4-Entwurf", async () => {
  const original = structuredClone(FUP);
  original.symbols = [START];
  original.graph.nodes[0].operand = START.name;
  const f = await fupFixture(fupState(original));
  assert.equal(f.$("run").disabled, false);
  const draft = v4({ ...original, addresses: [6] });
  const assertBlocked = async (target) => {
    assertFupView(target);
    assert.equal(target.$("addresses").value, "6");
    assert.equal(target.row(0).address.value, "5");
    for (const id of ["save", "run"]) {
      assert.equal(target.$(id).disabled, true, id);
      target.$(id).click();
    }
    await flush();
    assert.deepEqual(target.posts(), []);
  };

  edit(f.$("addresses"), "6");
  await assertBlocked(f);
  assert.deepEqual(await exportedProject(f), draft);

  const reimport = await fupFixture();
  await reimport.importProject(f.exports.at(-1));
  assert.match(reimport.$("feedback").textContent, /als Entwurf importiert/);
  await assertBlocked(reimport);
  assert.deepEqual(await exportedProject(reimport), draft);
});

test("FUP: echtes Verdrahten erlaubt dasselbe Quellsignal an beiden Pins eines Gatters", async () => {
  const f = await fupFixture();
  const { $ } = f;
  clickFup(f, "node-2");
  clickFup(f, "unlink-2-0");
  clickFup(f, "palette-AND");
  edit(fupControl(f, "column"), "2");
  submitFup(f, "position-submit");
  assert.match($("fup-editor").textContent, /Unfertiger Entwurf/);
  const connect = (from, target) => {
    clickFup(f, `out-${from}`);
    edit(fupControl(f, "wire-target"), target);
    submitFup(f, "connect");
  };
  connect(1, "3:0");
  assert.equal($("save").disabled, true);
  connect(1, "3:1");
  connect(3, "2:0");
  assert.equal($("save").disabled, false);
  assert.equal($("run").disabled, true);
  assert.match(fupControl(f, "in-3-0").getAttribute("aria-label"), /Pin 0 von Block #1/i);
  assert.match(fupControl(f, "in-3-1").getAttribute("aria-label"), /Pin 1 von Block #1/i);
  const graph = {
    language: "FUP", nodes: [...FUP.graph.nodes, { id: 3, type: "AND", x: 2, y: 0 }],
    wires: [{ from: 1, to: 3, pin: 0 }, { from: 1, to: 3, pin: 1 }, { from: 3, to: 2, pin: 0 }],
  };
  assert.deepEqual(await exportedProject(f), v4({ ...FUP, graph }));
  assert.deepEqual(f.posts(), []);
});

test("FUP: Normalisierung und Mount-Callbacks geben unabhängige Graphen ohne Sync-Schleife weiter", async () => {
  const f = await fupFixture();
  const { normalize, mount } = f.window.SentinelFUP;
  const original = structuredClone(FUP.graph);
  original.nodes.reverse();
  const canonical = normalize(original);
  assert.deepEqual(structuredClone(canonical), original);
  canonical.nodes[0].x = 15;
  canonical.wires[0].pin = 1;
  assert.deepEqual(original.nodes.map(({ id, x }) => [id, x]), [[2, 1], [1, 0]]);
  assert.deepEqual(original.wires, FUP.graph.wires);
  assert.throws(() => normalize(canonical), (error) => error.field === "graph" && /Leitung 1.*Block #2.*Eingangspin/.test(error.message));

  const root = f.document.createElement("div");
  const input = () => fupControl(f, "operand", root);
  const changes = [], flags = [];
  let view = { ...FUP, editable: true };
  const mounted = mount(root, (graph) => {
    assert.equal(changes.length, 0, "onChange darf nicht erneut durch sync ausgelöst werden");
    changes.push(structuredClone(graph));
    mounted.sync(view = { ...view, graph: structuredClone(graph) });
    graph.nodes[0].operand = "S5.I15";
  }, (dirty) => {
    flags.push(dirty);
    mounted.sync(view);
  });
  mounted.sync(view);
  edit(input(), "S5.I7");
  assert.deepEqual(flags, [true]);
  submitOperand(input());
  const expected = structuredClone(FUP.graph);
  expected.nodes[0].operand = "S5.I7";
  assert.deepEqual(changes, [expected]);
  assert.deepEqual(flags, [true, false]);
  assert.equal(input().value, "S5.I7");
  assert.equal(FUP.graph.nodes[0].operand, "S5.I0");
  edit(input(), "S5.I6");
  mounted.discardOperand();
  mounted.discardOperand();
  assert.deepEqual(changes, [expected]);
  assert.deepEqual(flags, [true, false, true, false]);
  assert.equal(input().value, "S5.I7");
  assert.deepEqual(f.posts(), []);
});

test("FUP: Rohoperand überlebt unveränderte Polls, fremden KOP in RUN, STOP und abgelehntes Laden", async () => {
  const f = await fupFixture();
  const { $ } = f;
  const raw = " S5.I7 ";
  const operand = fupControl(f, "operand");
  assert.equal(warnOnUnload(f), false);
  edit(operand, raw);
  submitFup(f, "operand-apply");
  assert.equal(operand.getAttribute("aria-invalid"), "true");
  operand.setSelectionRange(1, 4, "forward");
  const schematic = fupControl(f, "schematic");
  await f.poll(fupState(structuredClone(FUP), { io: { 5: { inputs: 1 } } }));
  assert.equal(fupControl(f, "schematic"), schematic, "Reiner E/A-Poll darf nicht neu aufbauen");
  assert.equal(fupControl(f, "operand"), operand);
  assert.equal(f.document.activeElement, operand);
  assert.deepEqual([operand.selectionStart, operand.selectionEnd], [1, 4]);
  assert.equal(warnOnUnload(f), true);
  for (const id of ["run", "save", "validate", "export"]) assert.equal($(id).disabled, true, id);
  clickFup(f, "palette-NOT");
  assert.equal(fupControl(f, "position-submit"), null);
  const declined = recordConfirm(f, false);
  $("kop-new").click();
  await f.importProject(v3(KOP));
  assert.equal(declined.length, 2);
  for (const question of declined) assert.match(question, /Funktionsplan verwerfen.*KOP[\s\S]*Operandentext verwerfen/);
  assert.equal(fupControl(f, "operand").value, raw);
  assert.deepEqual(f.posts(), []);

  await f.poll(kopState(KOP, { mode: "RUN", runEpoch: NEXT_RUN_EPOCH }));
  assertFupView(f);
  assert.match($("draft").textContent, /Serverprojekt: KOP, Entwurf: FUP/);
  assert.equal(fupControl(f, "operand").value, raw);
  assert.equal(fupControl(f, "operand").readOnly, true);
  assert.equal(fupControl(f, "palette-NOT"), null);
  assert.equal($("stop").disabled, false);
  f.reply("mode", () => kopState(KOP, { runEpoch: THIRD_RUN_EPOCH }));
  $("stop").click();
  await flush();
  assert.equal($("mode").dataset.mode, "STOP");
  assert.equal(fupControl(f, "operand").value, raw);
  $("discard").click();
  assert.equal(declined.length, 3);
  assert.match(declined.at(-1), /Funktionsplan verwerfen.*KOP[\s\S]*Operandentext verwerfen/);
  assert.equal(fupControl(f, "operand").value, raw);
  const accepted = recordConfirm(f, true);
  $("discard").click();
  assert.deepEqual(accepted, [declined.at(-1)]);
  assert.equal(fupControl(f, "operand"), null);
  assert.equal(warnOnUnload(f), false);
  assert.equal($("fup-new").hidden, false);
  assert.equal($("fup-panel").hidden, true);
  assert.equal($("fup-editor").children.length, 0);
  assert.equal($("kop-panel").hidden, false);
  assert.match(kopControl(f, "part-0").getAttribute("aria-label"), /Endspule: S5\.Q0/);
  assert.deepEqual(await exportedProject(f), v3(KOP));
  assert.deepEqual(f.posts(), [stopPost]);
});

test("FUP: Profilknöpfe verlangen Zustimmung und erzeugen den Minimalgraph an der ersten Station", async () => {
  const kop = { ...KOP, addresses: [6, 5] };
  const f = await fupFixture(kopState(kop));
  const { $ } = f;
  const declined = recordConfirm(f, false);
  $("fup-new").click();
  assert.equal(declined.length, 1);
  assert.match(declined[0], /Kontaktplan verwerfen.*FUP/);
  assert.deepEqual(await exportedProject(f), v3(kop));
  const accepted = recordConfirm(f, true);
  $("fup-new").click();
  assert.deepEqual(accepted, declined);
  assertFupView(f);
  assert.equal($("kop-editor").children.length, 0);
  const created = structuredClone(FUP);
  created.addresses = [6, 5];
  created.graph.nodes[0].operand = "S6.I0";
  created.graph.nodes[1].operand = "S6.Q0";
  assert.deepEqual(await exportedProject(f), v4(created));

  const keepFup = recordConfirm(f, false);
  $("kop-st").click();
  assert.equal(keepFup.length, 1);
  assert.match(keepFup[0], /Funktionsplan verwerfen.*ST/);
  assert.deepEqual(await exportedProject(f), v4(created));
  const leaveFup = recordConfirm(f, true);
  $("kop-st").click();
  assert.deepEqual(leaveFup, keepFup);
  assert.equal($("fup-panel").hidden, true);
  assert.equal($("kop-st").hidden, true);
  assert.equal($("st-editor").hidden, false);
  assert.equal($("editor").disabled, false);
  assert.equal($("validate").textContent, "ST prüfen");
  assert.deepEqual(await exportedProject(f), { version: 1, addresses: [6, 5], program: "" });
  assert.deepEqual(f.posts(), []);
});

test("FUP: reine Layoutdifferenz schützt SAVE vor spätem GET; erwarteter Graph bleibt vollständig", async () => {
  const f = await fupFixture();
  const { $ } = f;
  moveFupInput(f, 2);
  const local = fupWithLayout(2);
  assert.equal($("save").disabled, false);
  assert.equal($("run").disabled, true);
  assert.deepEqual(await exportedProject(f), v4(local));
  const pending = deferred();
  f.startStatePoll(pending.promise);
  $("save").click();
  await flush();
  assert.deepEqual(f.posts(), []);
  const remote = fupWithLayout(3);
  pending.resolve(fupState(remote, { runEpoch: NEXT_RUN_EPOCH }));
  await flush();
  assert.match($("feedback").textContent, /Speichern abgebrochen/);
  assert.match($("draft").textContent, /Serverprojekt geändert/);
  assert.deepEqual(f.posts(), []);
  assert.deepEqual(await exportedProject(f), v4(local));

  $("discard").click();
  assert.deepEqual(await exportedProject(f), v4(remote));
  moveFupInput(f, 2);
  f.reply("project", () => fupState(local, { runEpoch: THIRD_RUN_EPOCH }));
  $("save").click();
  await flush();
  assert.equal($("run").disabled, false);
  assert.deepEqual(f.posts(), [{ path: "/api/project", payload: { ...local, expected: remote } }]);
});

test("FUP: RUN nach spätem GET mit reiner Layoutänderung braucht einen neuen Klick", async () => {
  const f = await fupFixture();
  const { $ } = f;
  const pending = deferred();
  f.startStatePoll(pending.promise);
  $("run").click();
  await flush();
  assert.deepEqual(f.posts(), []);
  const moved = fupWithLayout(2);
  pending.resolve(fupState(moved)); // Gleiche Epoche: Nur der vollständige expected-Vergleich erkennt die Änderung.
  await flush();
  assert.deepEqual(f.posts(), []);
  assert.match($("feedback").textContent, /Start abgebrochen.*aktuellen Projektstand/);
  assert.equal($("run").disabled, false);
  assert.deepEqual(await exportedProject(f), v4(moved));
  f.reply("mode", () => fupState(moved, { mode: "RUN" }));
  $("run").click();
  await flush();
  assert.equal($("mode").dataset.mode, "RUN");
  assert.deepEqual(f.posts(), [runPost(moved, RUN_EPOCH)]);
});

test("FUP: RUN übernimmt keine geänderte Epoche aus spätem GET; vorgemerktes STOP verhindert Start", async () => {
  const f = await fupFixture(fupState(FUP, { runEpoch: undefined }));
  const { $ } = f;
  assert.equal($("run").disabled, true);
  $("run").click();
  assert.deepEqual(f.posts(), []);
  await f.poll(fupState());
  const pending = deferred();
  f.startStatePoll(pending.promise);
  assert.equal($("run").disabled, false);
  $("run").click();
  assert.equal($("addresses").disabled, true);
  assert.equal(fupControl(f, "palette-IN"), null);
  const stopped = fupState(FUP, { runEpoch: NEXT_RUN_EPOCH });
  pending.resolve(stopped);
  await flush();
  assert.match($("feedback").textContent, /Start abgebrochen.*Startfreigabe hat sich geändert/);
  assert.deepEqual(f.posts(), []);
  assert.equal($("run").disabled, false);

  const later = deferred();
  f.startStatePoll(later.promise);
  f.reply("mode", ({ mode }) => fupState(FUP, { mode, runEpoch: THIRD_RUN_EPOCH }));
  $("run").click();
  assert.equal($("stop").disabled, false);
  $("stop").click();
  assert.match($("feedback").textContent, /STOP vorgemerkt/);
  assert.deepEqual(f.posts(), []);
  later.resolve(stopped);
  await flush();
  assert.deepEqual(f.posts(), [stopPost]);
  assert.equal($("mode").dataset.mode, "STOP");
  assert.equal($("run").disabled, false);
  assert.deepEqual(await exportedProject(f), v4());
});

const SFC = {
  addresses: [5], program: "", symbols: [], graph: { language: "SFC", steps: [
    { id: 1, name: "Start", x: 1, y: 0, initial: true, action: null },
    { id: 2, name: "Aktiv", x: 1, y: 1, initial: false, action: "S5.Q0" },
  ], transitions: [{ from: 1, to: 2, operand: "S5.I0", negated: false }] },
};
const v5 = (project = SFC) => ({ version: 5, ...project });
const READY = { active: 1, executed: null };
// Ordinary 750-ms polls skip several scans. Sequence tests pass explicit stamps.
let sfcTestScan = 0;
const sfcState = (project = SFC, { status = READY, scan, ...options } = {}) => ({
  ...stateOf(project, { runEpoch: RUN_EPOCH, ...options }), graph: project.graph,
  ...(status === null ? {} : { sfc: status }),
  ...(options.mode === "RUN" && status?.executed != null && scan !== null
    ? { sfc_scan: scan ?? { scan_seq: (sfcTestScan += 15), age_ms: 0 } } : {}),
});
const sfcFixture = (state = sfcState()) => fixture(state, { kop: true, fup: true, sfc: true });
const sfcMapExample = readFileSync(join(__dirname, "../..","examples","schrittkette.json"),"utf8");
const sfcMapChannels = readFileSync(join(__dirname, "../..","examples","schrittkette.kanaele.json"),"utf8");

test("SFC-Kanaldatei: nur benutzte Aliase und beide Transitionen mit Pegel", async () => {
  const f = await sfcFixture();
  const read = f.window.SentinelSfcSource?.read;
  assert.ok(read,"SFC-Kanalleser fehlt");
  const source = JSON.parse(sfcMapExample);
  source.symbols.reverse();
  source.symbols.push({name:"Reserve", address:5,port:"Q",bit:15});
  source.graph.transitions[1].operand = "s5.i0";
  source.graph.steps[1].action = "lInKs";
  const {symbols,inputs,connections} = read(JSON.stringify(source));
  assert.deepEqual(Array.from(symbols, row=>row.name), ["Wahl","Weiter","Reset","Links","Rechts","Fertig"]);
  assert.deepEqual(Array.from(inputs), ["Wahl","Weiter","Reset"]);
  assert.equal(connections.get("S5.I0"), "Übergang #1 → #2 bei 1; Übergang #1 → #3 bei 0");
  assert.equal(connections.get("S5.Q0"), "Aktion #2 · Linksweg");
  assert.deepEqual(f.posts(), []);
});

const sfcMappingPanel = () => kopMappingPanel({sfc:true});

const diagramExample = () => {
  const sha = value=>require("node:crypto").createHash("sha256").update(value).digest("hex");
  const document = {format:"sentinel-sfc-probe",
    history:readFileSync(join(__dirname, "../..","examples","schrittkette.verlauf-v2.txt"),"utf8"),
    mapping_sha256:sha(sfcMapChannels), profile:readFileSync(join(__dirname, "../..","examples","mischprofil.shadow.json"),"utf8"),
    project_sha256:sha(sfcMapExample),
    rows:[[1,2,[0,0,null]],[2,2,[0,32768,null]],[2,4,[0,32768,null]],[4,1,[8,0,null]],
      [1,3,[0,0,null]],[3,4,[0,1,null]],[4,4,[8,0,null]]],version:1};
  return {document,sha};
};

async function diagramPanel() {
  const panel = await sfcMappingPanel();
  const {field,pick} = panel;
  assert.ok(field("sd"),"SFC-Zeitdiagramm fehlt");
  await pick("source-sfc",sfcMapExample);
  assert.ok(field("sd").hidden);
  await pick("file",sfcMapChannels);
  assert.ok(!field("sd").hidden);
  const {document,sha} = diagramExample();
  const show = async (value=JSON.stringify(document),digest=sha(value))=>{
    await pick("sd-file",value);
    field("sd-hash").value = digest;
    field("sd-hash").dispatchEvent(new Event("input"));
    field("sd-read").click();
    await flush();
    return field("sd-status").textContent;
  };
  return {...panel,data:document,sha,show};
}

test("SFC-Diagramm: Originalprofil, V2, Schrittfolge und getrennte Rechenwerte", async ()=>{
  const {field,edit,requests,show,data,sha,f} = await diagramPanel();
  const digest = sha(JSON.stringify(data));
  assert.equal(digest,"ac1c045cd92aee4bad0d9a2ced7c6608401e9d5337c53f92e3dced58b13a7244");
  const status = await show(JSON.stringify(data),digest.toUpperCase());
  assert.equal(field("sd-view").hidden,false,status);
  assert.match(status,/0000000000000004/);
  assert.match(field("sd-values").textContent,/#1 Start → #2 Linksweg/);
  assert.match(field("sd-values").textContent,/S7\.I31 = 1/);
  edit("sd-round","1");
  assert.match(field("sd-values").textContent,/\+40,000001 ms/);
  assert.match(field("sd-values").textContent,/S6\.Q15 · ST-Bericht = 0 · SFC-Probe = 1/);
  assert.equal(field("sd-chart").querySelectorAll("circle").length,28);
  assert.equal(field("sd-chart").querySelectorAll("path").length,0,"keine erfundenen Zwischenpegel");
  assert.deepEqual(requests,[]);
  assert.deepEqual(f.posts(),[]);
});

test("SFC-Diagramm: abgebrochene Auswahl behält fertigen Vergleich, Übernahme löscht ihn", async ()=>{
  const {field,edit,pick,show,browser} = await diagramPanel();
  await show();
  edit("sd-round","3");
  const check = () => {
    assert.ok(!field("sd").hidden && !field("sd-view").hidden);
    assert.equal(field("sd-round").value,"3");
    assert.equal(field("sd-hash").value.length,64);
    assert.match(field("sd-values").textContent,/#4 Ende → #1 Start/);
  };
  check();
  field("load").click();
  check();
  browser.yes=false;
  await pick("file",sfcMapChannels);
  await pick("source-sfc",sfcMapExample);
  check();
  browser.yes=true;
  await pick("file",sfcMapChannels);
  assert.ok(field("sd-view").hidden);
  assert.equal(field("sd-hash").value,"");
  assert.equal(field("sd-chart").children.length,0);
});

test("SFC-Diagramm: V2, Originalprofil, Projektbytes, Zuordnung und vollständige Zeilen sind Pflicht", async ()=>{
  const {field,show,data} = await diagramPanel();
  await show();
  assert.ok(!field("sd-view").hidden);
  for (const change of [
    doc=>doc.format="sentinel-dp-shadow", doc=>doc.version=true, doc=>doc.more=1,
    doc=>doc.profile+=" ", doc=>doc.profile=doc.profile.replace("I31","I30"),
    doc=>doc.history=doc.history.replace("IW=1","IW=3"),
    doc=>doc.history=doc.history.replace("LAUF 2","LAUF 1").replace(/ [0-9a-f]{64}\n?$/,""),
    doc=>doc.history=doc.history.slice(doc.history.indexOf("#2")),
    doc=>doc.rows.pop(), doc=>doc.rows.push(doc.rows[0]), doc=>doc.rows[2]=true,
    doc=>doc.project_sha256="0".repeat(64), doc=>doc.mapping_sha256="0".repeat(64),
    doc=>doc.rows[0][0]=2, doc=>doc.rows[0][1]=3, doc=>doc.rows[6][1]=1,
    doc=>doc.rows[5][1]=3, doc=>doc.rows[3][2][0]=1, doc=>doc.rows[5][2][1]=true,
    doc=>doc.rows[6][2][2]=0, doc=>doc.rows[5][2].push(null),
    doc=>doc.rows[1][1]=4, doc=>doc.rows[6].push("Fremd")
  ]) {
    const next=structuredClone(data);
    change(next);
    await show(JSON.stringify(next));
    assert.equal(field("sd-status").dataset.error,"true",String(change));
    assert.ok(field("sd-view").hidden && !field("sd-values").textContent);
    assert.equal(field("sd-chart").children.length,0);
    assert.equal(field("sd-st").textContent,"");
  }
  for(const key of ['"version":1,"version":1','"version":1.0','"version":1e0'])
    assert.match(await show(JSON.stringify(data).replace('"version":1}',key+'}')),/JSON|Ganzzahl|doppelt/);
});

test("SFC-Diagramm: Datei einmal und erst mit SHA lesen, kein ungeprüfter Rückfall",async ()=>{
  const {field,show,data,sha,browser,pick} = await diagramPanel();
  const raw=Buffer.from(JSON.stringify(data));
  let reads=0;
  const file={size:raw.length,arrayBuffer:()=>{reads++;return raw;}};
  for(const bad of [""," ",sha(raw)+" ","g".repeat(64)]){
    assert.match(await show(file,bad),/64 Hexzeichen/);
  }
  assert.equal(reads,0);
  assert.match(await show(file,"5".repeat(64)),/stimmt nicht/);
  assert.equal(reads,1);
  assert.match(await show(file,sha(raw)),/stimmt ·/);
  assert.equal(reads,2);
  field("sd-hash").dispatchEvent(new Event("input"));
  assert.ok(field("sd-view").hidden && !field("sd-st").textContent);
  assert.match(await show({...file,size:raw.length-1},sha(raw)),/Dateigröße/);
  for (const subtle of [null,{digest(){return new Uint8Array(31)}},{digest:()=>Promise.reject(Error("Ausfall"))}]){
    browser.crypto.subtle=subtle;
    await show(file,sha(raw));
    assert.ok(field("sd-view").hidden);
    assert.equal(field("sd-status").dataset.error,"true");
  }
  await pick("sd-file",{size:524289,arrayBuffer:()=>assert.fail("zu groß")});
  assert.match(field("sd-status").textContent,/512 KiB/);
  assert.ok(field("sd-read").disabled);
});

test("SFC-Diagramm: keine späte Freigabe nach Dateiwahl, Zuordnungsänderung oder Abbruch",async ()=>{
  for(const action of ["file","hash","clear","remove","plan","hide","picker"]){
    const {field,show,data,sha,browser,pick,plan,notify} = await diagramPanel();
    let release;
    const raw=Buffer.from(JSON.stringify(data));
    await show({size:raw.length,arrayBuffer:()=>new Promise(r=>{release=r})},sha(raw));
    assert.ok(field("sd-read").disabled);
    if(action==="file")await pick("sd-file",JSON.stringify(data));
    if(action==="hash")field("sd-hash").value="0".repeat(64);
    if(action==="clear")field("sd-clear").click();
    if(action==="remove")field("links").querySelector("button").click();
    if(action==="plan"){plan.stations.reverse();notify();}
    if(action==="hide")browser.dispatchEvent(new Event("pagehide"));
    if(action==="picker")field("sd-open").click();
    release(raw);
    await flush();
    assert.ok(field("sd-view").hidden,action);
    assert.equal(field("sd-chart").children.length,0);
    assert.equal(field("sd-st").textContent,"");
    if(["remove","plan"].includes(action))assert.ok(field("sd").hidden);
  }
});

test("SFC-Diagramm: verspätete WebCrypto-Antwort entwertet den neueren Vergleich nicht",async ()=>{
  const {field,show,browser,edit} = await diagramPanel();
  const digest=browser.crypto.subtle.digest;
  let release;
  browser.crypto.subtle.digest=(...args)=>new Promise(resolve=>{release=()=>resolve(digest(...args))});
  await show();
  assert.equal(typeof release,"function");
  browser.crypto.subtle.digest=digest;
  await show();
  edit("sd-round","5");
  release();
  await flush();
  assert.equal(field("sd-round").value,"5");
  assert.match(field("sd-values").textContent,/#3 Rechtsweg → #4 Ende/);
});

test("SFC-Diagramm: Kanäle, Zeitpositionen und Sprung zum Wechsel, kein Gleichsetzen von ST und SFC",async ()=>{
  const {field,edit,show,notify,pick,data,plan,sha} = await diagramPanel();
  await show();
  const select = id=>field("sd-"+id);
  assert.equal(select("in").children.length,64);
  assert.equal(select("out").children.length,32);
  assert.equal(select("step").children.length,4);
  assert.equal(select("round").children.length,7);
  const levels=()=>Array.from(select("chart").querySelectorAll("circle"),(p,i)=>
    (48+Math.floor(i/7)*64-Number(p.getAttribute("cy")))/36).join("");
  assert.equal(levels(),"1000010"+"1000100"+"0000000"+"0110000");
  edit("sd-in","2");edit("sd-out","2");edit("sd-step","3");
  assert.equal(levels(),"0001010"+"0001001"+"0000000"+"0001001");
  for (const index of [2,3,4,5,0]){
    select("next").click();
    assert.equal(select("round").value,String(index));
  }
  notify("program");
  assert.ok(!select("view").hidden);
  const source=JSON.parse(sfcMapChannels);
  plan.stations.reverse();
  notify();
  await pick("source-sfc",sfcMapExample);
  source.stations.reverse();
  await pick("file",JSON.stringify(source));
  data.mapping_sha256=sha(JSON.stringify(source));
  assert.match(await show(JSON.stringify(data)),/Stationsplan/);
  assert.ok(select("view").hidden);
});

function assertSequenceOnly(field) {
  for (const id of ["graph","bundle","past","review","check","mask-help","command-help"])
    assert.equal(field(id).hidden,true,id);
  for (const id of ["graph-check","bundle-check","past-load","check","run-probe","prepare"])
    assert.equal(field(id).disabled,true,id);
  assert.equal(field("graph-command").textContent,"");
  assert.doesNotMatch(field("kop-inputs").textContent,/Masken|12 Eingänge/);
  assert.match(field("kop-inputs").textContent,/1 bis 256 Bilder/);
}

test("SFC-Kanaldatei: I31, Q15, Teilentwurf, erneutes Öffnen und lokaler Ablauf statt ST", async () => {
  const {field, document, pick, browser, edit, files, requests, f} = await sfcMappingPanel();
  const map = JSON.parse(sfcMapChannels);
  assert.equal(field("open-sfc").disabled,false);
  await pick("source-sfc",sfcMapExample);
  assert.match(field("bound").textContent,/SFC V5/);
  assert.match(field("kop-state").textContent,/Noch offen: Wahl, Weiter, Reset, Links, Rechts, Fertig/);
  assert.equal(document.activeElement,field("symbol"));
  assertSequenceOnly(field);
  for (const {symbol,address,port,bit} of map.links) {
    assert.equal(field("command").textContent,"");
    edit("symbol",symbol);
    assert.equal(field("station").value,"");
    if (port==="Q") assert.ok(!field("station").children.some(o=>o.value==="7"));
    if (symbol==="Weiter") assert.match(field("pins").textContent,/#2 → #4 bei 1; Übergang #3 → #4 bei 1/);
    edit("station",String(address));
    const bits = field("bits").children;
    if (symbol==="Reset") assert.equal(bits[31].disabled,true);
    if (symbol==="Rechts") assert.equal(bits[15].disabled,true);
    bits[bit].click();
    if (symbol==="Wahl") {
      assert.match(field("save").textContent,/entwurf/);
      field("save").click();
      const draft = await browser.saved.text();
      assert.deepEqual(JSON.parse(draft), {...map, links:map.links.slice(0,1)});
      field("links").querySelector("button").click();
      assert.equal(field("links").children.length,0);
      await pick("file",draft);
    }
  }
  assertSequenceOnly(field);
  assert.match(field("links").textContent,/Aktion #4 · Ende/);
  assert.equal(field("kop-next").hidden,false);
  assert.equal(field("sfc-help").hidden,false);
  assert.equal(field("command").textContent,"python3 -B sfc_profile.py PROJEKT.json schrittkette.kanaele.json" +
    " --bild S5:0000 S6:0000 S7:00000000".repeat(2));
  assert.equal(document.activeElement,field("save"));
  field("save").click();
  assert.deepEqual(files,["schrittkette.kanaele.json","schrittkette.kanaele.json"]);
  const text = await browser.saved.text();
  assert.deepEqual(JSON.parse(text),map);
  await pick("source-sfc",sfcMapExample);
  assert.equal(field("links").children.length,0);
  await pick("file",text);
  assert.equal(field("links").children.length,6);
  for (const name of ["check","run-probe","graph-check","bundle-check","past-load","prepare"])
    field(name).dispatchEvent(new Event("click"));
  await flush();
  assert.deepEqual(requests,[]);
  assert.deepEqual(f.posts(),[]);
  field("links").querySelector("button").click();
  assert.ok(field("kop-next").hidden);
  assert.equal(field("command").textContent,"");
});

test("SFC-Kanaldatei: direkte Operanden ohne Alias, Entwürfe und uneindeutige Zweige abweisen", async () => {
  const read = (await sfcFixture()).window.SentinelSfcSource.read;
  for (const edit of [
    doc=>{doc.graph.steps[1].action="S5.Q8";},
    doc=>{doc.graph.transitions[3].operand="S5.I13";},
    doc=>{doc.graph.transitions[1].negated=false;},
    doc=>{doc.graph.transitions[1].operand="Reset";},
    doc=>{doc.graph.transitions[1].operand="Rechts";},
    doc=>{doc.graph.transitions[0].operand="Unbekannt";},
    doc=>{doc.graph.steps[0].initial=false;},
    doc=>{doc.graph.transitions.splice(0,1);},
    doc=>{doc.symbols.push({name:"Frei",address:6,bit:4,port:"Q"});},
    doc=>{doc.program="S5.Q0 := S5.I0;";},
  ]) {
    const doc = JSON.parse(sfcMapExample);
    edit(doc);
    assert.throws(()=>read(JSON.stringify(doc)));
  }
  assert.throws(()=>read(fupMapExample),/Version 5/);
  assert.throws(()=>read(sfcMapExample.replace('"version"', '"version":5,"version"')));
  assert.throws(()=>read(sfcMapExample.padEnd(65537)));
  assert.equal(read(sfcMapExample.padEnd(65536)).symbols.length,6);
});

test("SFC-Kanaldatei: 32 Schritte, 64 Kanten und 32 Eingänge statt Maskengrenze", async () => {
  const {field,pick,edit,browser} = await sfcMappingPanel();
  const doc = v5({addresses:[5,6],symbols:[],program:"",graph:{language:"SFC",steps:[],transitions:[]}});
  for (let i=0;i<32;i++) {
    const id=i+1, operand="Wahl"+id;
    doc.symbols.push({name:operand,address:i<16?5:6,port:"I",bit:i%16});
    doc.graph.steps.push({id,name:"Weg"+id,x:i%16,y:i>>4,initial:i===0,action:null});
    for (const negated of [true,false])
      doc.graph.transitions.push({from:id,to:(i+(negated?31:1))%32+1,operand,negated});
  }
  await pick("source-sfc", JSON.stringify(doc));
  for (let i=0;i<32;i++) {
    edit("symbol","Wahl"+(i+1));
    edit("station","7");
    field("bits").children[i].click();
  }
  assert.match(field("count").textContent,/32 von 32/);
  assertSequenceOnly(field);
  field("save").click();
  assert.equal(JSON.parse(await browser.saved.text()).links.length,32);
  assert.match(field("command").textContent,/sfc_profile/);
  doc.symbols=[];
  doc.graph.steps.length=1;
  doc.graph.transitions=[];
  await pick("source-sfc",JSON.stringify(doc));
  assert.match(field("count").textContent,/0 von 0/);
  assert.match(field("command").textContent,/sfc_profile/);
  assertSequenceOnly(field);
});

test("SFC-Kanaldatei: falscher Stand, Konflikte und Planwechsel erhalten die bestätigten Verbindungen", async () => {
  const {field,pick,plan,notify,browser,requests} = await sfcMappingPanel();
  await pick("source-sfc",sfcMapExample);
  await pick("file",sfcMapChannels);
  for (const edit of [
    doc=>doc.stations.reverse(), doc=>{doc.master=3;}, doc=>{doc.links[0].bit=32;},
    doc=>{doc.links[0].bit=16;}, doc=>{doc.links[3].address=7;}, doc=>{doc.links[3].bit=16;},
    doc=>{doc.links[2].symbol="Wahl";}, doc=>{doc.links[2].port="Q";},
    doc=>{doc.links[2].symbol="Reserve";}, doc=>{doc.stations[1].ident=21;},
  ]) {
    const doc=JSON.parse(sfcMapChannels);
    edit(doc);
    await pick("file",JSON.stringify(doc));
    assert.equal(field("status").dataset.error,"true");
    field("save").click();
    assert.equal(await browser.saved.text(),sfcMapChannels);
  }
  plan.stations.reverse();
  notify();
  assert.ok(field("edit").hidden && field("save").disabled);
  plan.stations.reverse();
  notify();
  assertSequenceOnly(field);
  const changed = sfcMapExample + "\r\n";
  await pick("source-sfc",changed);
  await pick("file",sfcMapChannels);
  assert.match(field("status").textContent,/exakten Projektdatei/);
  assert.equal(field("links").children.length,0);
  field("save").click();
  assert.equal(JSON.parse(await browser.saved.text()).project_sha256,
    require("node:crypto").createHash("sha256").update(changed).digest("hex"));
  assert.deepEqual(requests,[]);
});

test("SFC-Kanaldatei: Dialogabbruch, spätes Lesen und Prüfsumme, Wechsel zwischen Grafikarten", async () => {
  const panel = await sfcMappingPanel();
  const {field,pick,plan,notify,browser,requests} = panel;
  const answer = await openV2Mapping(panel);
  await answer();
  const proof=field("hashes").textContent;
  browser.yes=false;
  await pick("source-sfc",sfcMapExample);
  assert.equal(field("review").hidden,false);
  assert.equal(field("hashes").textContent,proof);
  browser.yes=true;
  let deliver;
  await pick("source-sfc",{size:sfcMapExample.length,arrayBuffer:()=>new Promise(r=>{deliver=r;})});
  field("open-sfc").click();
  field("source-sfc").dispatchEvent(new Event("cancel"));
  deliver(Buffer.from(sfcMapExample));
  await flush();
  assert.equal(field("review").hidden,false);
  assert.equal(field("hashes").textContent,proof);
  await pick("source-fup",fupMapExample);
  await pick("file",fupMapChannels);
  assert.ok(!field("graph").hidden);
  const crypto=browser.crypto;
  browser.crypto={subtle:{digest:()=>new Promise(r=>{deliver=r;})}};
  await pick("source-sfc",sfcMapExample);
  plan.master=1;
  notify();
  deliver(new Uint8Array(32));
  await flush();
  plan.master=0;
  notify();
  assert.match(field("bound").textContent,/FUP V4/);
  browser.crypto=crypto;
  await pick("source-sfc",{size:1,arrayBuffer:()=>Buffer.from(sfcMapExample)});
  assert.match(field("status").textContent,/Dateigröße/);
  assert.match(field("bound").textContent,/FUP V4/);
  await pick("source-sfc",sfcMapExample);
  await pick("file",sfcMapChannels);
  assertSequenceOnly(field);
  await pick("source-kop",kopMapExample);
  await pick("file",kopMapChannels);
  assert.match(field("command").textContent,/--kop /);
  assert.ok(!field("graph").hidden && field("sfc-help").hidden && !field("mask-help").hidden);
  assert.equal(requests.length,1);
});

test("SFC-Kanaldatei: abgelehnte Datei erhält fertige Grafikvergleiche und Verlauf", async () => {
  const panel = await sfcMappingPanel();
  const {field, pick, browser} = panel;
  const record=graphicRecords[1], {p,show}=await openGraphicHistory(panel,record);
  await show(record.text);
  assert.ok(!p("view").hidden);
  const line=record.text.split("\n")[0];
  bundlePaste(field,line);
  field("bundle-check").click();
  await flush();
  const result=field("bundle-status").textContent;
  assert.match(result,/Alle drei Dateihashes/);
  const file=field("bundle-file").files[0];
  browser.yes=false;
  await pick("source-sfc",sfcMapExample);
  assert.equal(field("bundle-line").value,line);
  assert.equal(field("bundle-status").textContent,result);
  assert.equal(field("bundle-file").files[0],file);
  assert.equal(p("text").value,record.text);
  assert.ok(!p("view").hidden && !field("past").hidden);
  browser.yes=true;
  await pick("source-sfc",sfcMapExample);
  assertSequenceOnly(field);
  assert.equal(field("bundle-line").value,"");
  assert.equal(p("text").value,"");
});

test("SFC-Kanaldatei: fertige V2-Revision nur bei tatsächlichem Wechsel entfernen", async () => {
  const panel=await sfcMappingPanel();
  const {field,pick,browser}=panel;
  await (await openV2Mapping(panel))();
  field("prepare").click();
  await flush();
  assert.ok(!field("download").disabled);
  const receipt=field("revision-status").textContent;
  browser.yes=false;
  await pick("source-sfc",sfcMapExample);
  assert.ok(!field("download").disabled);
  assert.equal(field("revision-status").textContent,receipt);
  browser.yes=true;
  await pick("source-sfc",sfcMapExample);
  assert.ok(field("download").disabled && field("review").hidden);
  assert.equal(field("revision-status").textContent,"");
});

const sfcFind = (f, key) => findDescendant(f.$("sfc-editor"), (node) => node.dataset.sfcFocus === key);
function sfcControl(f, key) {
  const node = sfcFind(f, key);
  assert.ok(node, `SFC-Bedienelement ${key} fehlt`);
  return node;
}
function clickSfc(f, key) {
  const node = sfcControl(f, key);
  assert.equal(node.disabled, false, key);
  node.click();
}

// Node-EventTarget kennt anders als der Browser kein DOM-Bubbling.
function dispatchSfc(target, type, properties = {}) {
  const event = new Event(type, { cancelable: true, bubbles: true });
  for (const [key, value] of Object.entries({ target, ...properties })) Object.defineProperty(event, key, { value });
  for (let node = target; node && !event.cancelBubble; node = node.parent) node.dispatchEvent(event);
  return !event.defaultPrevented;
}
function editSfc(f, key, value) {
  const node = sfcControl(f, key);
  assert.equal(node.disabled, false, key);
  assert.notEqual(node.readOnly, true, key);
  if (node.type === "checkbox") node.checked = value;
  else {
    node.value = value;
    assert.equal(node.value, value, key);
  }
  dispatchSfc(node, node.tag === "select" || node.type === "checkbox" ? "change" : "input");
  return node;
}
function applySfc(f) {
  const node = sfcControl(f, "apply");
  assert.equal(node.disabled, false);
  assert.equal(dispatchSfc(node.closest("form"), "submit"), false);
}
function withSfcChange(change, original = SFC) {
  const project = structuredClone(original);
  change(project.graph, project);
  return project;
}
function assertSfcView(f) {
  const { $ } = f;
  assert.equal($("validate").textContent, "SFC prüfen");
  assert.equal($("sfc-panel").hidden, false);
  assert.equal($("sfc-new").hidden, true);
  for (const id of ["kop-panel", "fup-panel", "st-editor", "builder-panel", "io-map", "library", "bench-transfer"]) {
    assert.equal($(id).hidden, true, id);
  }
  for (const id of ["kop-new", "fup-new", "kop-st"]) assert.equal($(id).hidden, false, id);
  for (const id of ["editor", "bench-inspect", "bench-preview", "bench-download", "library-choose", "library-check", "library-insert"]) {
    assert.equal($(id).disabled, true, id);
  }
  assert.equal($("editor").value, "");
  const { project, stations, mode, error } = f.snapshot.get();
  assert.deepEqual({ project, stations, mode }, { project: null, stations: null, mode: null });
  assert.match(error, /Schrittketten.*nicht für die ST-E\/A-Zuordnung/);
}
function sfcStatusText(f) {
  const node = f.$("sfc-editor").querySelector(".sfc-runtime");
  assert.ok(node, "SFC-Laufzustandsanzeige fehlt");
  return node.textContent;
}
function assertSfcStatus(f, mode = null, active, executed, project = SFC) {
  for (const { id } of project.graph.steps) {
    const node = sfcControl(f, `step-${id}`);
    assert.deepEqual([node.dataset.ready, node.dataset.next, node.dataset.executed],
      [mode === "STOP" && active === id, mode === "RUN" && active === id, mode === "RUN" && executed === id].map(String), `Schritt ${id}`);
  }
  const text = sfcStatusText(f);
  if (mode === "STOP") assert.match(text, /^STOP.*bereit.*Keine Schrittaktion aktiv/);
  else if (mode === "RUN") assert.match(text, /^RUN.*Folgezyklus.*Zuletzt für Ausgänge ausgewertet/);
  else assert.match(text, /Kein bestätigter aktueller SFC-Laufzustand/);
}

test("SFC: HTML bindet den echten Editor mit defer vor app.js ein", () => {
  const html = readFileSync(join(__dirname, "../..", "web", "index.html"), "utf8");
  const scripts = [...html.matchAll(/<script\b[^>]*\bsrc="([^"]+)"[^>]*\bdefer\b[^>]*>/g)].map(([, src]) => src);
  for (const file of ["kop.js", "fup.js", "sfc.js"]) assert.ok(scripts.includes(file) && scripts.indexOf(file) < scripts.indexOf("app.js"), file);
  assert.match(html, /<button\b[^>]*id="sfc-new"[^>]*>Neue Schrittkette<\/button>/);
  assert.match(html, /<section\b[^>]*id="sfc-panel"[^>]*>[^]*?<div\b[^>]*id="sfc-editor"/);
});

test("SFC: Minimalgraph und verlustgeschützte Wechsel zwischen ST, KOP, FUP und SFC", async () => {
  const f = await sfcFixture(stateOf({ ...BASE, addresses: [5] }));
  const { $ } = f;
  const decline = recordConfirm(f, false);
  $("sfc-new").click();
  assert.deepEqual(await exportedProject(f), { version: 2, ...BASE, addresses: [5] });
  assert.equal($("sfc-panel").hidden, true);
  assert.match(decline[0], /ST-Quelltext verwerfen.*SFC/);

  const accept = recordConfirm(f, true);
  $("sfc-new").click();
  assert.deepEqual(accept, decline);
  assertSfcView(f);
  const initial = { ...SFC, symbols: [START] };
  assert.deepEqual(await exportedProject(f), v5(initial));
  assert.match(sfcControl(f, "step-2").getAttribute("aria-label"), /Aktiv \(#2\).*S5\.Q0/);
  assert.match(sfcControl(f, "edge-0").getAttribute("aria-label"), /Start → Aktiv.*S5\.I0/);
  assertSfcStatus(f);

  const keep = recordConfirm(f, false);
  for (const id of ["kop-new", "fup-new", "kop-st"]) $(id).click();
  assert.equal(keep.length, 3);
  for (const [i, kind] of ["KOP", "FUP", "ST"].entries()) assert.match(keep[i], new RegExp(`Schrittkette verwerfen.*${kind}`));
  assert.deepEqual(await exportedProject(f), v5(initial));

  recordConfirm(f, true);
  $("kop-new").click();
  assert.equal($("sfc-editor").children.length, 0);
  assert.equal($("kop-panel").hidden, false);
  assert.equal($("kop-st").hidden, false);
  assert.equal((await exportedProject(f)).version, 3);
  $("fup-new").click();
  assert.equal($("fup-panel").hidden, false);
  assert.equal($("kop-st").hidden, false);
  assert.equal((await exportedProject(f)).version, 4);
  edit($("addresses"), "6, 5");
  $("sfc-new").click();
  const firstStation = withSfcChange((graph, project) => {
    project.addresses = [6, 5];
    graph.steps[1].action = "S6.Q0";
    graph.transitions[0].operand = "S6.I0";
  }, initial);
  assertSfcView(f);
  assert.deepEqual(await exportedProject(f), v5(firstStation));
  $("kop-st").click();
  assert.equal($("sfc-editor").children.length, 0);
  assert.equal($("kop-st").hidden, true);
  assert.equal($("st-editor").hidden, false);
  assert.equal($("validate").textContent, "ST prüfen");
  assert.deepEqual(await exportedProject(f), { version: 2, addresses: [6, 5], program: "", symbols: [START] });
  assert.deepEqual(f.posts(), []);
});

test("SFC: echtes V5-Beispiel austauschen, prüfen, speichern, starten und stoppen ohne Laufstatus in Projektdaten", async () => {
  const f = await sfcFixture(stateOf());
  const { $ } = f;
  const file = readFileSync(join(__dirname, "../..", "examples", "schrittkette.json"), "utf8");
  const project = {
    addresses: [5], program: "", symbols: ["Wahl", "Weiter", "Reset", "Links", "Rechts", "Fertig"].map((name, i) => ({
      name, address: 5, port: i < 3 ? "I" : "Q", bit: i % 3,
    })), graph: { language: "SFC", steps: [
      [1, "Start", 1, 0, true, null], [2, "Linksweg", 0, 1, false, "Links"],
      [3, "Rechtsweg", 2, 1, false, "Rechts"], [4, "Ende", 1, 2, false, "Fertig"],
    ].map(([id, name, x, y, initial, action]) => ({ id, name, x, y, initial, action })), transitions: [
      [1, 2, "Wahl", false], [1, 3, "Wahl", true], [2, 4, "Weiter", false], [3, 4, "Weiter", false], [4, 1, "Reset", false],
    ].map(([from, to, operand, negated]) => ({ from, to, operand, negated })) },
  };
  assert.deepEqual(JSON.parse(file), v5(project));
  await f.importProject(new Blob([file]));
  assertSfcView(f);
  assert.deepEqual(await exportedProject(f), v5(project));
  assert.equal(await f.exports.at(-1).text(), JSON.stringify(v5(project)));
  assert.match(sfcControl(f, "edge-1").getAttribute("aria-label"), /Start → Rechtsweg.*NICHT Wahl/);
  assert.match(sfcControl(f, "edge-4").getAttribute("aria-label"), /Ende → Start.*Reset/);
  assert.equal($("run").disabled, true);
  await selectLibrary(f);
  $("bench-inspect").click();
  assertNoLibraryPreview(f);
  assert.deepEqual(f.posts(), []);

  f.reply("validate", () => ({ valid: false, diagnostics: [{ field: "graph", message: "Testdiagnose SFC" }] }));
  $("validate").click();
  await flush();
  assert.match($("diagnostics").textContent, /ungültig.*Schrittkette: Testdiagnose SFC/);
  assert.equal($("diagnostics").querySelector("button"), null);
  const stopped = sfcState(project, { runEpoch: NEXT_RUN_EPOCH });
  f.reply("project", () => stopped);
  assert.equal($("save").disabled, false);
  $("save").click();
  await flush();
  assert.match($("feedback").textContent, /Projekt gespeichert/);
  assert.equal($("save").disabled, true);
  assert.equal($("run").disabled, false);
  assertSfcStatus(f, null, null, null, project); // POST bestätigt keinen Live-Status.
  await f.poll(stopped);
  assertSfcStatus(f, "STOP", 1, null, project);
  f.reply("validate", () => ({ valid: true, diagnostics: [] }));
  $("validate").click();
  await flush();
  assert.match($("diagnostics").textContent, /Entwurf ist gültig/);

  const running = sfcState(project, { mode: "RUN", runEpoch: NEXT_RUN_EPOCH, status: { active: 2, executed: 1 }, io: { 5: { inputs: 3 } } });
  const stopReply = deferred();
  f.reply("mode", ({ mode }) => mode === "RUN" ? running : stopReply.promise);
  $("run").click();
  assertSfcStatus(f, null, null, null, project);
  await flush();
  assert.equal($("mode").dataset.mode, "RUN");
  assertSfcStatus(f, null, null, null, project);
  for (const id of ["addresses", "add-symbol", "kop-new", "fup-new", "kop-st", "save", "import"]) assert.equal($(id).disabled, true, id);
  assert.equal(sfcFind(f, "palette"), null);
  assert.equal(sfcControl(f, "name").readOnly, true);
  await f.importProject(v4());
  assert.match($("feedback").textContent, /nur in STOP importiert/);
  await f.poll(running);
  assertSfcStatus(f, "RUN", 2, 1, project); // Wahl und Weiter liegen an: nur der Serverstand gilt.
  assert.match(sfcStatusText(f), /Folgezyklus: Linksweg.*ausgewertet: Start/);
  const raster = sfcControl(f, "raster"), inspector = sfcControl(f, "name");
  raster.scrollLeft = 63;
  inspector.focus();
  inspector.setSelectionRange(1, 4, "forward");
  await f.poll(sfcState(project, { mode: "RUN", runEpoch: NEXT_RUN_EPOCH, status: { active: 4, executed: 2 }, io: { 5: { inputs: 7, outputs: 1 } } }));
  assertSfcStatus(f, "RUN", 4, 2, project);
  assert.match(sfcStatusText(f), /Folgezyklus: Ende.*ausgewertet: Linksweg/);
  assert.equal(sfcControl(f, "raster"), raster);
  assert.equal(raster.scrollLeft, 63);
  assert.equal(sfcControl(f, "name"), inspector);
  assert.equal(f.document.activeElement, inspector);
  assert.deepEqual([inspector.selectionStart, inspector.selectionEnd], [1, 4]);
  assert.deepEqual(await exportedProject(f), v5(project));

  $("stop").click();
  assertSfcStatus(f, null, null, null, project);
  await flush();
  const success = sfcState(project, { runEpoch: THIRD_RUN_EPOCH });
  stopReply.resolve(success);
  await flush();
  assert.equal($("mode").dataset.mode, "STOP");
  assert.match($("feedback").textContent, /STOP bestätigt/);
  assertSfcStatus(f, null, null, null, project);
  await f.poll(success);
  assertSfcStatus(f, "STOP", 1, null, project);
  assert.ok(sfcControl(f, "palette"));
  assertSfcView(f);
  assert.deepEqual(f.locations, []);
  assert.deepEqual(f.posts(), [
    { path: "/api/validate", payload: project },
    { path: "/api/project", payload: { ...project, expected: BASE } },
    { path: "/api/validate", payload: project },
    runPost(project, NEXT_RUN_EPOCH), stopPost,
  ]);
  assert.deepEqual([...new Set(f.calls.filter(({ method }) => method === "GET").map(({ path }) => path))].sort(),
    ["/api/hardware", "/api/state"]);
});

test("SFC: Dateiversion, exakte Felder, doppelte Schlüssel und Ganzzahlschreibweise schützen den Entwurf", async () => {
  const f = await sfcFixture();
  editSfc(f, "name", "Start_Lokal");
  applySfc(f);
  const local = v5(withSfcChange(({ steps }) => { steps[0].name = "Start_Lokal"; }));
  const questions = recordConfirm(f, true);
  const plain = JSON.stringify(v5());
  const cases = [
    [v3(SFC), /Version 3.*Kontaktplan/], [v4(SFC), /Version 4.*Funktionsplan/],
    [v5(KOP), /Version 5.*Schrittkette/], [v5(FUP), /Version 5.*Schrittkette/],
    [{ ...v5(), program: " " }, /leeren Programmtext/],
    [{ ...v5(), sfc: READY }, /Unbekannte Felder/],
    [v5(withSfcChange((graph) => { graph.sfc = READY; })), /Felder/],
    [v5(withSfcChange(({ steps }) => { steps[0].retain = true; })), /Schritt.*Felder/],
    [v5(withSfcChange(({ transitions }) => { delete transitions[0].negated; })), /Transition.*Felder/],
  ].map(([object, message]) => [JSON.stringify(object), message]);
  for (const [member, replacement, message] of [
    ['"version":5', String.raw`"version":4,"vers\u0069on":5`, /Doppelter JSON-Schlüssel/],
    ['"id":1', String.raw`"id":99,"\u0069d":1`, /Schritt.*Doppelter JSON-Schlüssel/],
    ['"negated":false', '"negated":true,"negated":false', /Transition.*Doppelter JSON-Schlüssel/],
    ['"version":5', '"version":5.0', /Version 5.*Ganzzahlen/],
    ['"id":1', '"id":1e0', /Schritt.*Version 5.*Ganzzahlen/],
    ['"y":0', '"y":0.0', /Schritt.*Version 5.*Ganzzahlen/],
    ['"from":1', '"from":1e0', /Transition.*Version 5.*Ganzzahlen/],
    ['"to":2', '"to":2.0', /Transition.*Version 5.*Ganzzahlen/],
    ['[5]', '[5.0]', /Version 5.*Ganzzahlen/],
  ]) {
    const text = plain.replace(member, replacement);
    assert.notEqual(text, plain);
    assert.deepEqual(JSON.parse(text), v5());
    cases.push([text, message]);
  }
  const boundary = plain.padEnd(65536, " ");
  cases.push([boundary + "\n", /64 KiB/]);
  for (const [text, message] of cases) {
    await f.importProject(new Blob([text]));
    assert.match(f.$("feedback").textContent, /Import fehlgeschlagen/);
    assert.match(f.$("feedback").textContent, message);
    assert.deepEqual(await exportedProject(f), local);
  }
  assert.deepEqual(questions, []);
  assert.equal(Buffer.byteLength(boundary), 65536);
  await f.importProject(new Blob([boundary]));
  assert.equal(questions.length, 1);
  assert.deepEqual(await exportedProject(f), v5());
  assert.equal(await f.exports.at(-1).text(), plain);
  assert.deepEqual(f.posts(), []);
});

test("SFC: strukturell ungültige Schritte und Kanten ersetzen keine V5-Datei", async () => {
  const f = await sfcFixture();
  const questions = recordConfirm(f, true);
  const edge = (to) => ({ from: 1, to, operand: "S5.I0", negated: false });
  const step = (id) => ({ id, name: `S_${id}`, x: id % 16, y: Math.floor(id / 16), initial: false, action: null });
  for (const [label, change] of [
    ["kein Schritt", (g) => { g.steps = []; }],
    ["33 Schritte", (g) => { g.steps = Array.from({ length: 33 }, (_, i) => step(i + 1)); }],
    ["65 Transitionen", (g) => { g.transitions = Array.from({ length: 65 }, () => edge(2)); }],
    ["doppelte ID", (g) => { g.steps[1].id = 1; }],
    ["ID außerhalb des Bereichs", (g) => { g.steps[1].id = 65536; }],
    ["Name mit Nicht-ASCII", (g) => { g.steps[1].name = "Schrëtt"; }],
    ["Name zu lang", (g) => { g.steps[1].name = "a".repeat(33); }],
    ["Name ungeachtet der Schreibweise doppelt", (g) => { g.steps[1].name = "sTART"; }],
    ["doppelte Zelle", (g) => { g.steps[1].y = 0; }],
    ["Zelle außerhalb des Rasters", (g) => { g.steps[1].x = 16; }],
    ["zwei Initialschritte", (g) => { g.steps[1].initial = true; }],
    ["initial als Zahl", (g) => { g.steps[0].initial = 1; }],
    ["negated als String", (g) => { g.transitions[0].negated = "false"; }],
    ["Eingang als Aktion", (g) => { g.steps[1].action = "S5.I0"; }],
    ["Ausgang als Übergang", (g) => { g.transitions[0].operand = "S5.Q0"; }],
    ["mehrere Operanden", (g) => { g.transitions[0].operand = "S5.I0 OR S5.I1"; }],
    ["Operand mit führender Null", (g) => { g.transitions[0].operand = "S05.I0"; }],
    ["fehlender Zielschritt", (g) => { g.transitions[0].to = 3; }],
    ["Selbstübergang", (g) => { g.transitions[0].to = 1; }],
    ["doppeltes Kantenpaar", (g) => { g.transitions.push({ ...edge(2), negated: true }); }],
    ["drei Ausgänge am selben Schritt", (g) => { g.steps.push(step(3), step(4)); g.transitions.push(edge(3), edge(4)); }],
  ]) {
    await f.importProject(v5(withSfcChange(change)));
    assert.match(f.$("feedback").textContent, /Import fehlgeschlagen/, label);
    assert.deepEqual(await exportedProject(f), v5(), label);
    assert.equal(warnOnUnload(f), false, label);
  }
  assert.deepEqual(questions, []);
  assert.deepEqual(f.posts(), []);
});

test("SFC: fachliche Lücken bleiben als V5 austauschbar, Diagnose stoppt Validierung, Save und RUN lokal", async () => {
  const f = await sfcFixture();
  const { $ } = f;
  const fork = (g, operand, negated) => {
    g.steps.push({ id: 3, name: "Zweig", x: 2, y: 1, initial: false, action: "S5.Q0" });
    g.transitions.push({ from: 1, to: 3, operand, negated });
  };
  for (const [change, diagnosis] of [
    [(g) => { g.steps[0].initial = false; }, /Initialschritt fehlt/],
    [(g) => { g.transitions = []; }, /nicht erreichbar/],
    [(g) => { g.steps[1].action = "FehlenderAusgang"; }, /FehlenderAusgang.*Symbol/],
    [(g) => { g.transitions[0].operand = "S6.I0"; }, /Station 6.*nicht konfiguriert/],
    [(g) => fork(g, "S5.I1", true), /Alternativzweige.*denselben.*Eingang/],
    [(g) => fork(g, "S5.I0", false), /Alternativzweige.*negiert/],
  ]) {
    const draft = withSfcChange(change);
    await f.importProject(v5(draft));
    assertSfcView(f);
    assert.match($("feedback").textContent, /Nur als Entwurf importiert/);
    assert.match($("draft").textContent, diagnosis);
    assert.match($("sfc-editor").textContent, diagnosis);
    assert.equal(warnOnUnload(f), true);
    assert.equal($("run").disabled, true);
    assert.equal($("save").disabled, true);
    assert.equal($("validate").disabled, false);
    $("run").click();
    $("save").click();
    $("validate").click();
    await flush();
    assert.match($("diagnostics").textContent, /Entwurf ist ungültig.*Schrittkette:/);
    assert.match($("diagnostics").textContent, diagnosis);
    assert.deepEqual(await exportedProject(f), v5(draft));
    assert.deepEqual(f.posts(), []);
  }
  const repaired = withSfcChange((g, p) => {
    p.symbols = [START];
    g.transitions[0].operand = "sTart";
    fork(g, "s5.i0", true);
  });
  await f.importProject(v5(repaired));
  assert.equal($("save").disabled, false); // Physisch gleicher Eingang per Alias und Direktadresse; geteilter Ausgang.
  f.reply("validate", () => ({ valid: true, diagnostics: [] }));
  $("validate").click();
  await flush();
  assert.match($("diagnostics").textContent, /Entwurf ist gültig/);
  assert.deepEqual(await exportedProject(f), v5(repaired));
  assert.deepEqual(f.posts(), [{ path: "/api/validate", payload: repaired }]);
});

test("SFC: Schrittpalette und Zielauswahl bearbeiten den einzigen Graphen; Verbindungen machen den Entwurf speicherbar", async () => {
  const f = await sfcFixture();
  const { $ } = f;
  const submit = (key) => {
    const control = sfcControl(f, key);
    assert.equal(control.disabled, false);
    assert.equal(dispatchSfc(control.closest("form"), "submit"), false);
  };
  clickSfc(f, "palette");
  editSfc(f, "place-x", "2");
  editSfc(f, "place-y", "1");
  submit("place");
  assert.match($("draft").textContent, /nicht erreichbar/);
  assert.equal($("save").disabled, true);
  clickSfc(f, "port-1");
  editSfc(f, "wire-target", "3");
  submit("connect");
  assert.match(sfcControl(f, "edge-1").getAttribute("aria-label"), /Start → Schritt3.*NICHT S5\.I0/);
  assert.equal($("save").disabled, false);

  clickSfc(f, "port-2");
  editSfc(f, "wire-target", "3");
  submit("connect");
  editSfc(f, "target", "1");
  assert.equal($("save").disabled, true);
  applySfc(f);
  assert.equal($("save").disabled, false);
  const project = withSfcChange((g) => {
    g.steps.push({ id: 3, name: "Schritt3", x: 2, y: 1, initial: false, action: null });
    g.transitions.push({ from: 1, to: 3, operand: "S5.I0", negated: true }, { from: 2, to: 1, operand: "S5.I0", negated: false });
  });
  assert.deepEqual(await exportedProject(f), v5(project));
  assert.deepEqual(f.posts(), []);
});

test("SFC: normalize liefert tiefe unabhängige Kopien in Listenreihenfolge", async () => {
  const f = await sfcFixture();
  const { normalize } = f.window.SentinelSFC;
  const graph = withSfcChange((g) => {
    g.steps.reverse();
    g.transitions.unshift({ from: 2, to: 1, operand: "S5.I1", negated: false });
  }).graph;
  const before = structuredClone(graph);
  const normalized = normalize(graph);
  assert.deepEqual(structuredClone(normalized), before);
  normalized.steps[0].x = 15;
  normalized.transitions[0].negated = true;
  normalized.steps.reverse();
  assert.deepEqual(graph, before);
  graph.steps[0].name = "Mutiert";
  assert.equal(normalized.steps[1].name, "Aktiv");
  assert.throws(() => normalize({ ...before, executed: 2 }), /Felder/);
});

test("SFC: unbestätigte Schritt- und Transitionseingaben sperren Hostaktionen bis Übernahme oder Verwerfen", async () => {
  const f = await sfcFixture();
  const { $ } = f;
  for (const [selection, edits] of [
    ["step-1", [["name", "Neuer_Name"], ["action", "S5.Q1"], ["column", "2"], ["row", "2"], ["initial", false]]],
    ["edge-0", [["operand", "S5.I1"], ["negated", true]]],
  ]) {
    for (const [key, value] of edits) {
      await f.poll(sfcState());
      assertSfcStatus(f, "STOP", 1, null);
      clickSfc(f, selection);
      editSfc(f, key, value);
      assert.equal(warnOnUnload(f), true, key);
      assertSfcStatus(f);
      for (const id of ["run", "save", "validate", "export"]) assert.equal($(id).disabled, true, `${key}: ${id}`);
      assert.equal(sfcControl(f, "apply").disabled, false, key);
      clickSfc(f, "discard");
      assert.equal(warnOnUnload(f), false, key);
      assertSfcStatus(f); // Verwerfen darf die alte Bestätigung nicht reaktivieren.
      assert.deepEqual(await exportedProject(f), v5());
    }
  }
  clickSfc(f, "edge-0");
  editSfc(f, "operand", "S5.I5");
  editSfc(f, "negated", true);
  applySfc(f);
  assert.equal(sfcControl(f, "apply").disabled, true);
  assert.equal($("save").disabled, false);
  assert.deepEqual(await exportedProject(f), v5(withSfcChange(({ transitions }) => {
    Object.assign(transitions[0], { operand: "S5.I5", negated: true });
  })));
  assert.deepEqual(f.posts(), []);
});

test("SFC: Poll und STOP schützen offene Rohtexte, Fokus, Auswahl und Scroll; Wechsel erst nach Zustimmung", async () => {
  const f = await sfcFixture();
  const { $ } = f;
  const raw = " Offener Name ";
  const name = editSfc(f, "name", raw);
  name.focus();
  name.setSelectionRange(1, 5, "backward");
  editSfc(f, "action", "Noch_Offen");
  applySfc(f); // Der ungültige Name bleibt Rohtext, nicht Projektbestandteil.
  assert.match($("sfc-editor").textContent, /ASCII-Schrittname/);
  const raster = sfcControl(f, "raster");
  raster.scrollLeft = 111;
  raster.scrollTop = 73;
  for (let i = 0; i < 10; i++) {
    f.advance(750);
    await f.poll(sfcState(structuredClone(SFC), { io: { 5: { inputs: i } } }));
    assert.equal(sfcControl(f, "raster"), raster);
    assert.equal(sfcControl(f, "name"), name);
    assert.equal(f.document.activeElement, name);
    assert.deepEqual([name.value, name.selectionStart, name.selectionEnd, name.selectionDirection], [raw, 1, 5, "backward"]);
    assert.deepEqual([raster.scrollLeft, raster.scrollTop], [111, 73]);
    assertSfcStatus(f);
  }
  clickSfc(f, "step-2");
  assert.equal(sfcControl(f, "name").value, raw);
  const declined = recordConfirm(f, false);
  $("fup-new").click();
  $("kop-st").click();
  await f.importProject(v3(KOP));
  assert.equal(declined.length, 3);
  for (const question of declined) assert.match(question, /Schrittkette verwerfen[\s\S]*Eingaben verwerfen/);
  assert.equal(sfcControl(f, "name").value, raw);

  await f.poll(kopState(KOP, { mode: "RUN", runEpoch: NEXT_RUN_EPOCH }));
  assertSfcView(f);
  assert.match($("draft").textContent, /Serverprojekt: KOP, Entwurf: SFC/);
  assert.equal(sfcControl(f, "name").readOnly, true);
  assert.equal(sfcControl(f, "name").value, raw);
  assert.equal(sfcControl(f, "action").value, "Noch_Offen");
  f.reply("mode", () => kopState(KOP, { runEpoch: THIRD_RUN_EPOCH }));
  $("stop").click();
  await flush();
  assert.equal($("mode").dataset.mode, "STOP");
  assert.equal(sfcControl(f, "name").value, raw);
  $("discard").click();
  assert.equal(declined.length, 4);
  assert.equal(sfcControl(f, "name").value, raw);
  assert.equal(warnOnUnload(f), true);
  const accept = recordConfirm(f, true);
  $("discard").click();
  assert.deepEqual(accept, [declined.at(-1)]);
  assert.equal($("sfc-editor").children.length, 0);
  assert.equal($("kop-panel").hidden, false);
  assert.equal(warnOnUnload(f), false);
  assert.deepEqual(await exportedProject(f), v3(KOP));
  assert.deepEqual(f.posts(), [stopPost]);
});

test("SFC: laufender Raster-Drag überlebt Polls; Layoutdifferenz schützt Save auch bei spätem GET", async () => {
  const f = await sfcFixture();
  const { $ } = f;
  const moved = (x) => withSfcChange(({ steps }) => { steps[1].x = x; });
  const raster = sfcControl(f, "raster");
  const tile = sfcControl(f, "step-2");
  const grid = raster.querySelector(".sfc-grid");
  const cell = findDescendant(grid, (node) => String(node.dataset.x) === "2" && String(node.dataset.y) === "1");
  assert.ok(cell);
  assert.equal(tile.draggable, true);
  raster.scrollTop = 59;
  const dataTransfer = { setData() {} };
  const drag = { dataTransfer, clientX: 0, clientY: 0 };
  assert.equal(dispatchSfc(tile, "dragstart", drag), true);
  assert.equal(dispatchSfc(cell, "dragover", drag), false);
  assert.equal(grid.dataset.drag, "move");
  assert.equal(cell.dataset.drop, "ready");
  for (let i = 0; i < 4; i++) {
    f.advance(i === 0 ? 1500 : 750);
    await f.poll(sfcState(structuredClone(SFC)));
    assert.equal(sfcControl(f, "raster"), raster);
    assert.equal(raster.scrollTop, 59);
    assert.equal(sfcControl(f, "step-2"), tile);
    assert.equal(grid.dataset.drag, "move");
    assert.equal(cell.dataset.drop, "ready");
  }
  assert.equal(dispatchSfc(cell, "drop", drag), false);
  assert.equal(grid.dataset.drag, undefined);
  const local = moved(2);
  assertSfcStatus(f);
  assert.equal($("save").disabled, false);
  assert.equal($("run").disabled, true);
  assert.deepEqual(await exportedProject(f), v5(local));
  const pending = deferred();
  f.startStatePoll(pending.promise);
  $("save").click();
  await flush();
  assert.deepEqual(f.posts(), []);
  const remote = moved(3);
  pending.resolve(sfcState(remote));
  await flush();
  assert.match($("feedback").textContent, /Speichern abgebrochen/);
  assert.match($("draft").textContent, /Serverprojekt geändert/);
  assert.deepEqual(f.posts(), []);
  assert.deepEqual(await exportedProject(f), v5(local));

  // Auch eine GET-Antwort passend zum Draft reicht bei abweichender Baseline nicht.
  await f.poll(sfcState(local));
  assertSfcStatus(f);
  $("discard").click();
  assertSfcStatus(f);
  await f.poll(sfcState(local));
  assertSfcStatus(f, "STOP", 1, null);
  clickSfc(f, "step-2");
  editSfc(f, "column", "3");
  applySfc(f);
  f.reply("project", () => sfcState(remote, { runEpoch: NEXT_RUN_EPOCH }));
  $("save").click();
  await flush();
  assert.deepEqual(f.posts(), [{ path: "/api/project", payload: { ...remote, expected: local } }]);
  assert.equal($("run").disabled, false);
  assertSfcStatus(f);
});

test("SFC: RUN braucht vollständiges expected und aktuelle Epoche; spätes GET und vorgemerktes STOP verhindern den Start", async () => {
  const f = await sfcFixture(sfcState(SFC, { runEpoch: undefined }));
  const { $ } = f;
  assert.equal($("run").disabled, true);
  $("run").click();
  assert.deepEqual(f.posts(), []);
  await f.poll(sfcState());

  const moved = withSfcChange(({ steps }) => { steps[1].x = 2; });
  for (const [next, message] of [
    [sfcState(moved), /Start abgebrochen.*aktuellen Projektstand/],
    [sfcState(moved, { runEpoch: NEXT_RUN_EPOCH }), /Start abgebrochen.*Startfreigabe hat sich geändert/],
  ]) {
    const pending = deferred();
    f.startStatePoll(pending.promise);
    assert.equal($("run").disabled, false);
    $("run").click();
    assertSfcStatus(f);
    assert.equal($("addresses").disabled, true);
    assert.equal(sfcFind(f, "palette"), null);
    await flush();
    assert.deepEqual(f.posts(), []);
    pending.resolve(next);
    await flush();
    assert.match($("feedback").textContent, message);
    assert.deepEqual(f.posts(), []);
    assert.deepEqual(await exportedProject(f), v5(moved));
    assertSfcStatus(f);
  }
  const pending = deferred();
  const stopped = sfcState(moved, { runEpoch: THIRD_RUN_EPOCH });
  f.startStatePoll(pending.promise);
  f.reply("mode", () => stopped);
  $("run").click();
  $("stop").click();
  assert.match($("feedback").textContent, /STOP vorgemerkt/);
  await flush();
  assert.deepEqual(f.posts(), []);
  pending.resolve(sfcState(moved, { runEpoch: NEXT_RUN_EPOCH }));
  await flush();
  assert.deepEqual(f.posts(), [stopPost]);
  assert.equal($("mode").dataset.mode, "STOP");
  assertSfcStatus(f);
  await f.poll(stopped);
  assertSfcStatus(f, "STOP", 1, null);
  f.reply("mode", () => sfcState(moved, { mode: "RUN", runEpoch: THIRD_RUN_EPOCH }));
  $("run").click();
  await flush();
  assert.deepEqual(f.posts(), [stopPost, runPost(moved, THIRD_RUN_EPOCH)]);
});

function sfcSample(seq, age = 0, active = 2, executed = 1) {
  return sfcState(SFC, { mode: "RUN", status: { active, executed },
    io: { 5: { outputs: executed === 2 ? 1 : 0 } }, scan: { scan_seq: seq, age_ms: age } });
}

test("SFC: Alter plus GET-Dauer, keine Fristverlängerung und keine Wiederbelebung", async () => {
  const f = await sfcFixture(sfcSample(7, 1400));
  assert.match(sfcStatusText(f), /Scan #7 ·/);
  f.advance(99);
  await f.poll(sfcSample(7));
  assertSfcStatus(f, "RUN", 2, 1);
  f.advance(1);
  assertSfcStatus(f);
  await f.poll(sfcSample(7));
  assertSfcStatus(f);
  const late = deferred();
  f.startStatePoll(late.promise);
  f.advance(1, false);
  late.resolve(sfcSample(8, 1499, 2, 2));
  await flush();
  assertSfcStatus(f);
  await f.poll(sfcSample(9, 1500, 2, 2));
  assertSfcStatus(f);
  await f.poll(sfcSample(10, 0, 2, 2));
  assertSfcStatus(f, "RUN", 2, 2);
  await f.poll(sfcSample(11, 0, 2, 2));
  assert.match(sfcStatusText(f), /Scan #11 ·/);
  f.advance(1500, false);
  sfcControl(f, "step-2").click();
  assertSfcStatus(f);
  assert.deepEqual(f.posts(), []);
});

test("SFC: Fristablauf während des lokalen Kartenaufbaus löscht alle Markierungen", async () => {
  const f = await sfcFixture(sfcSample(7, 1499));
  const root = f.$("sfc-editor"), replace = root.replaceChildren.bind(root);
  let delayed = false;
  root.replaceChildren = (...args) => {
    replace(...args);
    const card = sfcControl(f, "step-2"), set = card.setAttribute.bind(card);
    card.setAttribute = (key, value) => {
      if (key === "aria-label" && value.includes("Folgezyklus")) {
        delayed = true;
        f.advance(1, false);
      }
      set(key, value);
    };
  };
  sfcControl(f, "step-2").click();
  assert.equal(delayed, true);
  assertSfcStatus(f);
});

test("SFC: nur bekannte, konsistente Scanfolgen; keine Rekonstruktion aus aktuellen Eingängen", async () => {
  const f = await sfcFixture(sfcSample(1, 0, 2, 2)); // Scan 1 muss beim Initialschritt beginnen.
  assertSfcStatus(f);
  await f.poll(sfcSample(7));
  assertSfcStatus(f, "RUN", 2, 1);
  const changedI = sfcSample(7);
  changedI.stations[0].inputs = 1;
  await f.poll(changedI);
  assertSfcStatus(f, "RUN", 2, 1);
  await f.poll(sfcSample(8)); // Die direkte Folge muss bei 2 beginnen.
  assertSfcStatus(f);
  await f.poll(sfcSample(8, 0, 2, 2));
  assertSfcStatus(f);
  await f.poll(sfcSample(11, 0, 1));
  assertSfcStatus(f, "RUN", 1, 1);
  await f.poll(sfcSample(11)); // Gleiches Q, aber widersprüchlicher Folgeschritt.
  assertSfcStatus(f);
  await f.poll(sfcSample(11, 0, 1));
  assertSfcStatus(f);
  await f.poll(sfcSample(10));
  assertSfcStatus(f);
  await f.poll(sfcSample(12));
  assertSfcStatus(f, "RUN", 2, 1);
  await f.poll(sfcSample(13, 0, 2, 2));
  assertSfcStatus(f, "RUN", 2, 2);
  await f.poll(sfcState(SFC, { mode: "RUN" }));
  assertSfcStatus(f); // Nicht zurück auf „noch kein Schritt“.
});

test("SFC: ohne gültigen Stempel oder Epoche keine ausgeführten Schritte, STOP ohne Wiederbelebung", async () => {
  const f = await sfcFixture();
  for (const scan of [null, {}, { scan_seq: 0, age_ms: 0 }, { scan_seq: 1.5, age_ms: 0 },
    { scan_seq: 7, age_ms: -1 }, { scan_seq: 8, age_ms: "0" }, { scan_seq: 9, age_ms: 0, extra: 1 }]) {
    await f.poll(sfcState(SFC, { mode: "RUN", status: { active: 2, executed: 1 }, scan }));
    assertSfcStatus(f);
  }
  const missing = sfcSample(10);
  delete missing.run_epoch;
  await f.poll(missing);
  assertSfcStatus(f);
  for (const runEpoch of [undefined, RUN_EPOCH, NEXT_RUN_EPOCH]) {
    const g = await sfcFixture(sfcSample(11));
    assertSfcStatus(g, "RUN", 2, 1);
    await g.poll(sfcState(SFC, { runEpoch }));
    assertSfcStatus(g, runEpoch === RUN_EPOCH ? null : "STOP", 1, null);
    await g.poll(sfcSample(12, 0, 2, 2));
    await g.poll(sfcSample(13, 0, 2, 2));
    assertSfcStatus(g);
  }
});

test("SFC: Status läuft per Timer ab und zählt die gesamte GET-Dauer zur 1500-ms-Frist", async () => {
  const f = await sfcFixture();
  const running = sfcState(SFC, { mode: "RUN", status: { active: 2, executed: 1 } });
  assertSfcStatus(f, "STOP", 1, null);
  f.advance(750);
  const slow = deferred();
  f.startStatePoll(slow.promise);
  f.advance(749);
  assertSfcStatus(f, "STOP", 1, null);
  f.advance(1);
  assertSfcStatus(f);
  f.advance(749);
  slow.resolve(running); // Dieser GET hat noch genau 1 ms seines Frischebudgets.
  await flush();
  assertSfcStatus(f, "RUN", 2, 1);
  f.advance(1);
  assertSfcStatus(f);

  const tooLate = deferred();
  f.startStatePoll(tooLate.promise);
  f.advance(1500, false); // Auch wenn der Timer nicht ausgeführt werden konnte.
  const stopped = sfcState(SFC, {runEpoch: NEXT_RUN_EPOCH});
  tooLate.resolve(stopped);
  await flush();
  assert.equal(f.$("mode").dataset.mode, "STOP");
  assertSfcStatus(f);
  await f.poll(stopped);
  assertSfcStatus(f, "STOP", 1, null);
});

test("SFC: pagehide, hidden, Import und Entwurfs-Rückwechsel verwerfen alte GET-Bestätigungen", async () => {
  const f = await sfcFixture();
  const { $, document, window } = f;
  const pendingPage = deferred();
  f.startStatePoll(pendingPage.promise);
  window.dispatchEvent(new Event("pagehide"));
  assertSfcStatus(f);
  window.dispatchEvent(new Event("pageshow"));
  pendingPage.resolve(sfcState());
  await flush();
  assertSfcStatus(f);
  await f.poll(sfcState());
  assertSfcStatus(f, "STOP", 1, null);
  document.hidden = true;
  document.dispatchEvent(new Event("visibilitychange"));
  assertSfcStatus(f);
  await f.poll(sfcState());
  assertSfcStatus(f);
  document.hidden = false;
  document.dispatchEvent(new Event("visibilitychange"));
  assertSfcStatus(f);
  await f.poll(sfcState());
  assertSfcStatus(f, "STOP", 1, null);

  for (const startedBefore of [true, false]) {
    const pending = deferred();
    if (startedBefore) f.startStatePoll(pending.promise);
    editSfc(f, "name", "Anderer_Name");
    applySfc(f);
    assertSfcStatus(f);
    if (!startedBefore) f.startStatePoll(pending.promise);
    editSfc(f, "name", "Start");
    applySfc(f);
    assert.equal(warnOnUnload(f), false);
    pending.resolve(sfcState());
    await flush();
    assertSfcStatus(f);
    await f.poll(sfcState());
    assertSfcStatus(f, "STOP", 1, null);
  }

  const importFile = deferred(), duringImport = deferred();
  $("project-file").files = [{ text: () => importFile.promise }];
  $("project-file").dispatchEvent(new Event("change"));
  assertSfcStatus(f);
  f.startStatePoll(duringImport.promise);
  importFile.resolve(JSON.stringify(v5()));
  await flush();
  assertSfcStatus(f);
  duringImport.resolve(sfcState());
  await flush();
  assertSfcStatus(f);
  await f.poll(sfcState());
  assertSfcStatus(f, "STOP", 1, null);
  assert.deepEqual(f.posts(), []);
});

test("SFC: nur konsistente serverseitige Schrittwerte; STOP zeigt Bereitschaft, Scanfehler und Offline zeigen nichts", async () => {
  const project = withSfcChange(({ steps }) => { steps[0].action = "S5.Q1"; });
  const f = await sfcFixture(sfcState(project));
  const assertStatus = (mode, active, executed) => assertSfcStatus(f, mode, active, executed, project);
  assertStatus("STOP", 1, null); // Selbst bei konfigurierter Startaktion nicht als ausgeführt markieren.
  await f.poll(sfcState(project, { mode: "RUN" }));
  assertStatus("RUN", 1, null);
  assert.match(sfcStatusText(f), /noch kein Schritt/);
  let runEpoch = RUN_EPOCH;
  const stopEpochs = [NEXT_RUN_EPOCH, THIRD_RUN_EPOCH];
  for (const [mode, status, outputs = 0] of [
    ["RUN", null], ["RUN", {}], ["RUN", { active: 1 }],
    ["STOP", { active: 2, executed: null }], ["STOP", { active: 1, executed: 1 }],
    ["RUN", { active: 2, executed: null }], ["RUN", { active: 3, executed: 1 }, 2],
    ["RUN", { active: 2, executed: 3 }], ["RUN", { active: "2", executed: 1 }, 2],
    ["RUN", { active: 1, executed: 2 }, 1], ["RUN", { active: 2, executed: 1, retained: true }, 2],
  ]) {
    await f.poll(sfcState(project, { mode: "RUN", runEpoch, status: { active: 2, executed: 1 }, io: { 5: { outputs: 2 } } }));
    assertStatus("RUN", 2, 1);
    if (mode === "STOP") runEpoch = stopEpochs.shift();
    await f.poll(sfcState(project, { mode, runEpoch, status, io: { 5: { outputs } } }));
    assertStatus(null);
  }
  await f.poll(sfcState(project, { mode: "RUN", runEpoch, status: { active: 2, executed: 2 }, io: { 5: { outputs: 1 } } }));
  assertStatus("RUN", 2, 2); // Endschritt, kein künstliches Fortschalten im Browser.
  runEpoch = "d".repeat(32);
  await f.poll(sfcState(project, { runEpoch, scanError: "Test-Scanfehler" }));
  assert.match(f.$("scan-error").textContent, /Test-Scanfehler.*nur mit RUN/);
  assertStatus(null);
  await f.poll(sfcState(project, { runEpoch }));
  assertStatus("STOP", 1, null);
  await f.poll(new Error("Offline"));
  assertStatus(null);
  assert.equal(f.$("run").disabled, true);
  assert.deepEqual(await exportedProject(f), v5(project));
  assert.deepEqual(f.posts(), []);
});

test("SFC: das simulierte Ausgangsabbild muss genau der ausgeführten Aktion entsprechen", async (t) => {
  const project = withSfcChange((g, p) => {
    p.addresses = [5, 6];
    p.symbols = [LAMP];
    g.steps[0].action = "lAmP";
    g.steps.push({ id: 3, name: "Ende", x: 1, y: 2, initial: false, action: null });
    g.transitions.push({ from: 2, to: 3, operand: "S5.I1", negated: false });
  });
  const f = await sfcFixture(sfcState(project));
  const beforeScan = { mode: "RUN" };
  const noAction = { mode: "RUN", status: { active: 3, executed: 3 } };
  const alias = { mode: "RUN", status: { active: 2, executed: 1 }, io: { 6: { outputs: 0x8000 } } };
  const direct = { mode: "RUN", status: { active: 3, executed: 2 }, io: { 5: { outputs: 1 } } };
  for (const [label, valid, io] of [
    ["Restbit bei STOP", {}, { 6: { outputs: 0x8000 } }],
    ["Restbit vor dem ersten Scan", beforeScan, { 5: { outputs: 1 } }],
    ["Restbit bei ausgeführtem Schritt ohne Aktion", noAction, { 5: { outputs: 1 } }],
    ["Aliasbit fehlt", alias, {}],
    ["Gleiches Aliasbit an falscher Station", alias, { 5: { outputs: 0x8000 } }],
    ["Ausgang des Folgeschritts statt des ausgeführten Schritts", alias, { 5: { outputs: 1 } }],
    ["Zusatzbit im selben Wort", alias, { 6: { outputs: 0x8001 } }],
    ["Zusatzbit an anderer Station", alias, { 5: { outputs: 1 }, 6: { outputs: 0x8000 } }],
    ["Falsches Bit bei direkter Q-Adresse", direct, { 5: { outputs: 2 } }],
  ]) {
    await t.test(label, async () => {
      const { mode = "STOP", status = READY } = valid;
      await f.poll(sfcState(project, valid));
      assertSfcStatus(f, mode, status.active, status.executed, project);
      await f.poll(sfcState(project, { ...valid, io }));
      assertSfcStatus(f, null, null, null, project);
    });
  }
  assert.deepEqual(f.posts(), []);
});

test("SFC: komplementäre Übergänge erzwingen einen Folgeschritt, unabhängig vom aktuellen Eingangspegel", async () => {
  const project = withSfcChange((g, p) => {
    p.symbols = [START];
    g.steps[0].action = "S5.Q1";
    g.steps.push({ id: 3, name: "Alternativ", x: 2, y: 1, initial: false, action: null });
    g.transitions.push({ from: 1, to: 3, operand: "sTart", negated: true });
  });
  const f = await sfcFixture(sfcState(project));
  for (const [active, inputs] of [[2, 0], [3, 1]]) {
    // Der im GET sichtbare Pegel darf vom Pegel im bereits ausgeführten Scan abweichen.
    const running = (next) => sfcState(project, { mode: "RUN", status: { active: next, executed: 1 }, io: { 5: { inputs, outputs: 2 } } });
    await f.poll(running(active));
    assertSfcStatus(f, "RUN", active, 1, project);
    await f.poll(running(1));
    assertSfcStatus(f, null, null, null, project);
  }
  assert.deepEqual(f.posts(), []);
});

test("SFC: window offline entwertet Anzeige und laufenden GET; ein neuer Simulator-GET genügt", async () => {
  const running = sfcState(SFC, { mode: "RUN", status: { active: 2, executed: 2 }, io: { 5: { outputs: 1 } } });
  const f = await sfcFixture(running);
  const pending = deferred();
  f.startStatePoll(pending.promise);
  assertSfcStatus(f, "RUN", 2, 2);
  f.window.navigator.onLine = false;
  f.window.dispatchEvent(new Event("offline"));
  assertSfcStatus(f);
  assert.equal(f.$("mode").dataset.mode, "RUN");

  pending.resolve(running);
  await flush();
  assertSfcStatus(f);
  await f.poll(new Error("Simulator vorübergehend nicht erreichbar"));
  assertSfcStatus(f);
  // Der lokale Simulator kann antworten, bevor oder ohne dass der Browser wieder online meldet.
  await f.poll(running);
  assertSfcStatus(f, "RUN", 2, 2);
  assert.deepEqual(await exportedProject(f), v5());
  assert.deepEqual(f.posts(), []);
});

// Fest vorgegebene Scanproben: bewusst nicht aus den E/A-Wörtern oder dem Editor berechnet.
const contactScan = (value, flow) => ({ value, flow });
const KOP_FLOW_PROJECT = {
  addresses: [5, 6], program: "", symbols: [LAMP], graph: { language: "KOP", rungs: [
    { coil: "lAmP", sections: [
      { branches: [[{ operand: "S5.I0", negated: false }, { operand: "S5.I4", negated: false }]] },
      KOP.graph.rungs[0].sections[1], KOP.graph.rungs[0].sections[2],
    ] },
    { coil: "S5.Q1", sections: [
      { branches: [[{ operand: "S5.I1", negated: false }, { operand: "S5.I0", negated: false }]] },
      { branches: [[{ operand: "S5.I4", negated: false }]] },
    ] },
  ] },
};
const KOP_SCAN = { language: "KOP", scan_seq: 1, age_ms: 0, rungs: [
  { sections: [
    { branches: [[contactScan(true, true), contactScan(true, true)]], flow: true },
    { branches: [[contactScan(false, false)], [contactScan(true, true)]], flow: true },
    { branches: [[contactScan(false, true)]], flow: true },
  ], coil: true },
  { sections: [
    { branches: [[contactScan(false, false), contactScan(true, false)]], flow: false },
    { branches: [[contactScan(true, false)]], flow: false },
  ], coil: false },
] };
const FUP_FLOW_PROJECT = {
  addresses: [5], program: "", symbols: [], graph: {
    language: "FUP",
    nodes: [
      [8, "OUT", 4, 1, "S5.Q0"], [3, "IN", 0, 3, "S5.I2"], [1, "IN", 0, 1, "S5.I0"], [7, "OR", 3, 1],
      [2, "IN", 0, 0, "S5.I1"], [6, "AND", 2, 3], [4, "NOT", 1, 2], [5, "AND", 2, 0],
    ].map(([id, type, x, y, operand]) => ({ id, type, x, y, ...(operand === undefined ? {} : { operand }) })),
    wires: [[1, 4, 0], [1, 5, 0], [2, 5, 1], [4, 6, 0], [3, 6, 1], [5, 7, 0], [6, 7, 1], [7, 8, 0]]
      .map(([from, to, pin]) => ({ from, to, pin })),
  },
};
const FUP_SCAN = { language: "FUP", scan_seq: 1, age_ms: 0, nodes: [
  [8, true], [3, true], [1, true], [7, true], [2, true], [6, false], [4, false], [5, true],
].map(([id, value]) => ({ id, value })) };

function kopFlowState(observation = KOP_SCAN, io = { 5: { inputs: 0 }, 6: { outputs: 0x8000 } }) {
  return { ...kopState(KOP_FLOW_PROJECT, { mode: "RUN", io }), observation };
}
function fupFlowState(scan_seq = 1, age_ms = 0, opts = {}, project = FUP) {
  return {
    ...fupState(project, { mode: "RUN", io: { 5: { inputs: 0, outputs: 1 } }, ...opts }),
    observation: { language: "FUP", scan_seq, age_ms, nodes: [{ id: 1, value: true }, { id: 2, value: true }] },
  };
}
function flowRoot(f, language) { return f.$(`${language.toLowerCase()}-editor`); }
function flowStatus(f, language) {
  const node = flowRoot(f, language).querySelector(".scan-flow-status");
  assert.ok(node, `${language}-Stromflusshinweis fehlt`);
  return node.textContent;
}
function assertFlowScan(f, language, seq) {
  assert.match(flowStatus(f, language), new RegExp(`\\bScan #${seq}\\b`));
}
function assertNeutralFlow(f, language, run = false) {
  const root = flowRoot(f, language);
  if (run) assert.match(flowStatus(f, language), /Kein aktueller Stromfluss/);
  assert.doesNotMatch(root.textContent, /Scan #\d+/);
  const stale = findDescendant(root, (node) => node.dataset.flow !== undefined || node.dataset.flowIn !== undefined
    || node.getAttribute("data-flow") !== null || node.getAttribute("data-flow-in") !== null
    || /\b(?:TRUE|FALSE)\b/.test(node.getAttribute("aria-label") ?? "")
    || (node.classList.contains("scan-flow-value") && (node.textContent !== "" || !node.hidden)));
  assert.equal(stale, null, `${language}: Veraltete Markierung, BOOL-Plakette oder ARIA-Wert`);
}
function assertFlowBadge(node, value) {
  const badge = findDescendant(node, (el) => el.classList.contains("scan-flow-value"));
  assert.ok(badge, "BOOL-Plakette fehlt");
  assert.equal(badge.hidden, false);
  assert.equal(badge.textContent, value ? "TRUE" : "FALSE");
}

test("KOP-Stromfluss: Reihenkontakte, Parallelzweige, Öffner, Sammelpunkt und Spulen aus derselben GET-Probe", async () => {
  const f = await kopFixture(kopFlowState());
  const part = (key) => kopControl(f, `part-${key}`);
  const section = (i) => findDescendant(flowRoot(f, "KOP"), (node) => node.classList.contains("kop-section")
    && node.getAttribute("aria-label").startsWith(`Abschnitt ${i} ·`));
  assertFlowScan(f, "KOP", 1); // Bereits der initiale GET darf bestätigen.
  const selected = part("0.0.0.0");
  selected.focus();
  await f.poll(structuredClone(kopFlowState({ ...KOP_SCAN, age_ms: 50 }, { 5: { inputs: 0xffff }, 6: { outputs: 0x8000 } })));
  assert.equal(part("0.0.0.0"), selected, "Poll hat den Editor neu aufgebaut");
  assert.equal(f.document.activeElement, selected);
  assert.equal(part("0.0.0.1").dataset.flowIn, "true");
  assert.equal(part("0.0.0.1").dataset.flow, "true");
  assert.deepEqual(section(2).children.map((row) => row.dataset.flow), ["false", "true"]);
  assert.equal(section(2).dataset.flow, "true");
  const opener = part("0.2.0.0");
  assert.equal(opener.dataset.flow, "true");
  assert.match(opener.getAttribute("aria-label"), /Öffner.*Eingangswert FALSE, Durchgang TRUE/);
  assertFlowBadge(opener, false);
  assert.equal(part("0").dataset.flow, "true");
  clickKop(f, "part-0.1.0.0");
  assert.equal(part("0.1.0.0").getAttribute("aria-pressed"), "true");
  assert.equal(part("0.1.0.0").dataset.flow, "false");
  assert.equal(part("0.1.1.0").getAttribute("aria-pressed"), "false");
  assert.equal(part("0.1.1.0").dataset.flow, "true");

  const requests = f.calls.length;
  edit(kopControl(f, "network"), "1");
  assertFlowScan(f, "KOP", 1);
  assert.equal(section(1).dataset.flowIn, "true"); // Jedes Netzwerk wird separat eingespeist.
  assert.equal(part("1.0.0.1").dataset.flowIn, "false"); // Reihenleitung hinter dem ersten Schließer.
  assert.match(part("1.0.0.1").getAttribute("aria-label"), /Eingangswert TRUE, Durchgang FALSE/);
  assert.equal(section(2).dataset.flowIn, "false");
  assert.match(part("1.1.0.0").getAttribute("aria-label"), /Eingangswert TRUE, Durchgang FALSE/);
  assert.equal(part("1").dataset.flow, "false");
  edit(kopControl(f, "network"), "0");
  assert.equal(part("0").dataset.flow, "true");
  assert.deepEqual(await exportedProject(f), v3(KOP_FLOW_PROJECT));
  assert.equal(f.calls.length, requests, "Lokale Navigation/Export darf keinen Request auslösen");
});

test("FUP-Stromfluss: Blockreihenfolge, OUT, Fan-out, Pins und Leitungen bleiben bei Auswahl und Poll korrekt", async () => {
  const running = { ...fupState(FUP_FLOW_PROJECT, { mode: "RUN", io: { 5: { inputs: 0, outputs: 1 } } }), observation: FUP_SCAN };
  const f = await fupFixture(running);
  const node = (id) => fupControl(f, `node-${id}`);
  for (const [id, value] of [[8, true], [6, false], [4, false], [3, true]]) {
    assert.equal(node(id).dataset.flow, String(value));
    assert.match(node(id).getAttribute("aria-label"), new RegExp(`Wert ${value ? "TRUE" : "FALSE"}`));
    assertFlowBadge(node(id), value);
  }
  for (const pin of ["out-1", "in-4-0", "in-5-0", "in-8-0"]) assert.equal(fupControl(f, pin).dataset.flow, "true", pin);
  assert.equal(fupControl(f, "in-7-1").dataset.flow, "false");
  const root = flowRoot(f, "FUP");
  assert.ok(findDescendant(root, (el) => el.tag === "circle" && el.getAttribute("class") === "fup-junction"
    && el.getAttribute("data-flow") === "true"));
  const requests = f.calls.length;
  clickFup(f, "node-6");
  assertFlowScan(f, "FUP", 1);
  assert.equal(node(6).getAttribute("aria-pressed"), "true");
  assert.equal(node(6).dataset.flow, "false");
  const wire = (flow, highlight) => findDescendant(root, (el) => el.tag === "path"
    && el.getAttribute("class")?.split(" ").includes("fup-wire")
    && el.getAttribute("data-flow") === flow && el.getAttribute("data-net-highlight") === highlight);
  assert.ok(wire("false", "true"), "Ausgewählter Leiter bleibt FALSE");
  assert.ok(wire("true", "false"), "Nicht ausgewählter Leiter bleibt TRUE");
  assert.equal(f.calls.length, requests);
  const out = node(8);
  out.focus();
  await f.poll(structuredClone({ ...running, stations: [{ address: 5, inputs: 0xffff, outputs: 1 }] }));
  assert.equal(node(8), out);
  assert.equal(f.document.activeElement, out);
  assertFlowScan(f, "FUP", 1);
  await f.poll(fupState(FUP_FLOW_PROJECT, { mode: "RUN" }));
  assertNeutralFlow(f, "FUP", true);
  assert.equal(node(6).getAttribute("aria-pressed"), "true");
  assert.deepEqual(await exportedProject(f), v4(FUP_FLOW_PROJECT));
});

test("Grafik-Stromfluss: falsche Slots, Pfade, Kennungen und Ausgangswörter entwerten nur die Anzeige", async () => {
  const k = await kopFixture(kopFlowState());
  for (const [i, corrupt] of [
    (probe) => { probe.rungs[0].sections[0].branches[0].pop(); },
    (probe) => { probe.rungs[0].sections[2].branches[0][0].value = true; }, // Öffner offen, behauptet aber Durchgang.
    (probe) => { probe.rungs[1].sections[1].branches[0][0].flow = true; }, // Eingang TRUE, Zweig ungespeist.
    (probe) => { probe.rungs[0].sections[1].flow = false; },
    (probe) => { probe.rungs[0].coil = false; },
  ].entries()) {
    const sample = structuredClone({ ...KOP_SCAN, scan_seq: 2 + i * 2 });
    corrupt(sample);
    await k.poll(kopFlowState(sample));
    assertNeutralFlow(k, "KOP", true);
    await k.poll(kopFlowState({ ...KOP_SCAN, scan_seq: 3 + i * 2 }));
    assertFlowScan(k, "KOP", 3 + i * 2);
  }
  await k.poll(kopFlowState({ ...KOP_SCAN, scan_seq: 12 }, { 5: { outputs: 1 }, 6: { outputs: 0x8000 } }));
  assertNeutralFlow(k, "KOP", true); // Unerwartetes Sollbit einer anderen Station.
  assert.equal(k.$("stop").disabled, false);

  const running = { ...fupState(FUP_FLOW_PROJECT, { mode: "RUN", io: { 5: { outputs: 1 } } }), observation: FUP_SCAN };
  const f = await fupFixture(running);
  for (const [i, corrupt] of [
    (sample) => { sample.nodes.shift(); }, // OUT fehlt.
    (sample) => { sample.nodes.reverse(); },
    (sample) => { sample.nodes[1].id = 8; },
    (sample) => { sample.nodes[6].value = true; }, // NOT behauptet TRUE trotz TRUE-Pin.
    (sample) => { sample.nodes[0].value = false; }, // OUT stimmt nicht mit seinem Pin überein.
    (sample) => { sample.nodes[1].value = 1; },
    (sample) => { sample.language = "KOP"; },
    (sample) => { sample.scan_seq = 0; },
    (sample) => { sample.age_ms = -1; },
    (sample) => { sample.age_ms = 0.5; },
  ].entries()) {
    const sample = structuredClone({ ...FUP_SCAN, scan_seq: 2 + i * 2 });
    corrupt(sample);
    await f.poll({ ...running, observation: sample });
    assertNeutralFlow(f, "FUP", true);
    const seq = 3 + i * 2;
    await f.poll({ ...running, observation: { ...FUP_SCAN, scan_seq: seq } });
    assertFlowScan(f, "FUP", seq);
  }
  await f.poll({ ...running, observation: { ...FUP_SCAN, scan_seq: 22 }, stations: [{ address: 5, inputs: 7, outputs: 0 }] });
  assertNeutralFlow(f, "FUP", true); // Fehlendes Sollbit trotz passender Live-Eingänge.
  assert.equal(f.$("connection").textContent, "Simulator verbunden");
  f.reply("mode", () => fupState(FUP_FLOW_PROJECT));
  f.$("stop").click();
  await flush();
  assert.deepEqual(f.posts(), [stopPost]);
});

test("Grafik-Stromfluss: 1499/1500 ms zählen ab GET-Start inklusive Serveralter; gleicher Scan verlängert nichts", async () => {
  const f = await fupFixture();
  f.advance(100);
  const pending = deferred();
  f.startStatePoll(pending.promise);
  f.advance(1299);
  pending.resolve(fupFlowState(1, 200));
  await flush();
  assertFlowScan(f, "FUP", 1); // Anfrage 1299 ms + Alter 200 ms.
  await f.poll(fupFlowState(1)); // Geringeres gemeldetes Alter macht daraus keinen neuen Scan.
  assertFlowScan(f, "FUP", 1);
  f.advance(1);
  assertNeutralFlow(f, "FUP", true);
  await f.poll(fupFlowState(1));
  assertNeutralFlow(f, "FUP", true);

  const tooLate = deferred();
  f.startStatePoll(tooLate.promise);
  f.advance(1, false);
  tooLate.resolve(fupFlowState(2, 1499));
  await flush();
  assertNeutralFlow(f, "FUP", true);
  await f.poll(fupFlowState(3, 1500));
  assertNeutralFlow(f, "FUP", true);
  await f.poll(fupFlowState(4));
  assertFlowScan(f, "FUP", 4);
});

test("Grafik-Stromfluss: lokales Neuzeichnen prüft die Frist auch ohne Timer-Callback", async (t) => {
  await t.test("KOP-Netzwerkwechsel", async () => {
    const f = await kopFixture(kopFlowState());
    const requests = f.calls.length;
    f.advance(1499, false);
    edit(kopControl(f, "network"), "1");
    assertFlowScan(f, "KOP", 1);
    const contact = kopControl(f, "part-1.0.0.1");
    assert.equal(contact.dataset.flowIn, "false");
    assertFlowBadge(contact, true);

    f.advance(1, false);
    edit(kopControl(f, "network"), "0");
    assert.equal(kopControl(f, "network").value, "0");
    assert.ok(kopControl(f, "part-0.0.0.0"));
    assertNeutralFlow(f, "KOP", true);
    assert.equal(f.calls.length, requests);
  });

  await t.test("FUP-Blockauswahl", async () => {
    const f = await fupFixture(fupFlowState());
    const requests = f.calls.length;
    f.advance(1499, false);
    clickFup(f, "node-1");
    assertFlowScan(f, "FUP", 1);
    assertFlowBadge(fupControl(f, "node-1"), true);

    f.advance(1, false);
    clickFup(f, "node-2");
    assert.equal(fupControl(f, "node-2").getAttribute("aria-pressed"), "true");
    assertNeutralFlow(f, "FUP", true);
    assert.equal(f.calls.length, requests);
  });
});

test("Grafik-Stromfluss: Rückwärts- und Fehluhr erlauben keine GET-Bestätigung", async (t) => {
  for (const [name, start, end] of [
    ["Antwort vor GET-Start", 200, 199],
    ["NaN bei GET-Start", NaN, 250],
    ["NaN bei Antwort", 200, NaN],
    ["unendlicher Antwortzeitpunkt", 200, Infinity],
  ]) {
    await t.test(name, async () => {
      const f = await fupFixture();
      f.setClock(100);
      await f.poll(fupFlowState(1));
      assertFlowScan(f, "FUP", 1);
      f.setClock(start);
      const pending = deferred();
      f.startStatePoll(pending.promise);
      f.setClock(end);
      pending.resolve(fupFlowState(2));
      await flush();
      assertNeutralFlow(f, "FUP", true);
      f.setClock(300);
      await f.poll(fupFlowState(3));
      assertFlowScan(f, "FUP", 3);
    });
  }
});

test("Grafik-Stromfluss: Rückschritt und Widerspruch bleiben selbst nach Entwertung gesperrt; neue Sequenz/Epoche erholt sich", async () => {
  const running = { ...fupState(FUP_FLOW_PROJECT, { mode: "RUN", io: { 5: { outputs: 1 } } }), observation: { ...FUP_SCAN, scan_seq: 7 } };
  const f = await fupFixture(running);
  assertFlowScan(f, "FUP", 7);
  await f.poll({ ...running, observation: { ...running.observation, scan_seq: 6 } });
  assertNeutralFlow(f, "FUP", true);
  await f.poll(running);
  assertFlowScan(f, "FUP", 7);
  f.document.hidden = true;
  f.document.dispatchEvent(new Event("visibilitychange"));
  assertNeutralFlow(f, "FUP", true);
  const contradictory = structuredClone(running);
  contradictory.observation.age_ms = 50;
  contradictory.observation.nodes[1].value = false; // I2 ändert sich, NOT-Zweig und Sollausgang bleiben gleich.
  await f.poll(contradictory); // Widerspruch kommt aus einem GET im verborgenen Tab.
  assertNeutralFlow(f, "FUP", true);
  f.document.hidden = false;
  f.document.dispatchEvent(new Event("visibilitychange"));
  await f.poll(running);
  assertNeutralFlow(f, "FUP", true); // Auch die zuerst bestätigte Variante ist jetzt nicht mehr eindeutig.
  for (let i = 0; i < 2; i++) {
    await f.poll(contradictory);
    assertNeutralFlow(f, "FUP", true); // Wiederholung macht die widersprüchliche Sequenz nicht eindeutig.
  }
  await f.poll({ ...contradictory, observation: { ...contradictory.observation, scan_seq: 8 } });
  assertFlowScan(f, "FUP", 8);
  const restarted = { ...running, run_epoch: NEXT_RUN_EPOCH, observation: FUP_SCAN };
  await f.poll(restarted);
  assertNeutralFlow(f, "FUP", true);
  await f.poll(restarted);
  assertFlowScan(f, "FUP", 1);
});

test("FUP-Stromfluss: nach 48 Epochen bleibt die zuletzt abgelöste Epoche gesperrt", async () => {
  const epoch = (n) => `0123456789ab4def81234567${n.toString(16).padStart(8, "0")}`;
  const running = (n, seq) => fupFlowState(seq, 0, { runEpoch: epoch(n) });
  const f = await fupFixture(running(1, 7));
  assertFlowScan(f, "FUP", 7);

  for (let n = 2; n <= 48; n++) {
    const next = running(n, 7);
    await f.poll(next);
    assertNeutralFlow(f, "FUP", true);
    await f.poll(next);
    assertFlowScan(f, "FUP", 7);
    assertFlowBadge(fupControl(f, "node-2"), true);
  }

  // Strukturell gültige Proben der zuletzt abgelösten Epoche, darunter eine
  // wiederholte Sequenz unterhalb ihrer zuvor bestätigten 7.
  for (const seq of [6, 6, 7, 8]) {
    await f.poll(running(47, seq));
    assertNeutralFlow(f, "FUP", true);
  }

  const fresh = running(49, 1);
  await f.poll(fresh);
  assertNeutralFlow(f, "FUP", true);
  await f.poll(fresh);
  assertFlowScan(f, "FUP", 1);
  assertFlowBadge(fupControl(f, "node-2"), true);
  assert.deepEqual(f.posts(), []);
});

test("FUP-Stromfluss: bestätigtes STOP ohne Probe sperrt die alte Epoche sofort", async (t) => {
  for (const source of ["externer GET", "STOP-POST"]) {
    await t.test(source, async () => {
      const old = (seq) => fupFlowState(seq, 0, { runEpoch: RUN_EPOCH });
      const f = await fupFixture(old(7));
      assertFlowScan(f, "FUP", 7);
      assertFlowBadge(fupControl(f, "node-2"), true);

      const stopped = fupState(FUP, { mode: "STOP", runEpoch: NEXT_RUN_EPOCH });
      if (source === "STOP-POST") {
        f.reply("mode", () => stopped);
        f.$("stop").click();
        await flush();
        assert.match(f.$("feedback").textContent, /STOP bestätigt/);
      } else {
        await f.poll(stopped);
      }
      assert.deepEqual(f.posts(), source === "STOP-POST" ? [stopPost] : []);
      assert.equal(f.$("mode").dataset.mode, "STOP");
      assertNeutralFlow(f, "FUP");

      // Frische, gültige Proben vor dem ersten Sample einer neuen Epoche.
      for (const seq of [8, 8, 9]) {
        await f.poll(old(seq));
        assertNeutralFlow(f, "FUP");
      }

      const restarted = fupFlowState(1, 0, { runEpoch: THIRD_RUN_EPOCH });
      await f.poll(restarted);
      assertNeutralFlow(f, "FUP", true);
      await f.poll(restarted);
      assertFlowScan(f, "FUP", 1);
      assertFlowBadge(fupControl(f, "node-2"), true);

      // Erneute Altantworten dürfen auch die inzwischen bestätigte Epoche nicht ausmustern.
      for (const seq of [10, 10]) {
        await f.poll(old(seq));
        assertNeutralFlow(f, "FUP");
      }
      const next = fupFlowState(2, 0, { runEpoch: THIRD_RUN_EPOCH });
      await f.poll(next);
      await f.poll(next);
      assertFlowScan(f, "FUP", 2);
    });
  }
});

test("Grafik-Stromfluss: Seitenwechsel, Tab und Offline sperren alte GETs ohne Verlängerung der ersten Frist", async (t) => {
  for (const [name, lose, restore] of [
    ["pagehide", (f) => f.window.dispatchEvent(new Event("pagehide")), (f) => f.window.dispatchEvent(new Event("pageshow"))],
    ["hidden", (f) => { f.document.hidden = true; f.document.dispatchEvent(new Event("visibilitychange")); },
      (f) => { f.document.hidden = false; f.document.dispatchEvent(new Event("visibilitychange")); }],
    ["offline", (f) => { f.window.navigator.onLine = false; f.window.dispatchEvent(new Event("offline")); }, () => {}],
  ]) {
    await t.test(name, async () => {
      const running = fupFlowState();
      const f = await fupFixture(running);
      f.advance(500);
      const pending = deferred();
      f.startStatePoll(pending.promise);
      lose(f);
      assertNeutralFlow(f, "FUP", true);
      restore(f);
      pending.resolve(running);
      await flush();
      assertNeutralFlow(f, "FUP", true);
      await f.poll(running); // Bei Offline genügt ein erfolgreicher lokaler GET ohne Browser-online-Event.
      assertFlowScan(f, "FUP", 1);
      f.advance(999);
      assertFlowScan(f, "FUP", 1);
      f.advance(1);
      assertNeutralFlow(f, "FUP", true);
      await f.poll(running);
      assertNeutralFlow(f, "FUP", true);
    });
  }
});

test("Grafik-Stromfluss: entwertete GETs setzen Sequenzuntergrenze und Frist, ohne anzuzeigen", async (t) => {
  const setHidden = (f, hidden) => {
    f.document.hidden = hidden;
    f.document.dispatchEvent(new Event("visibilitychange"));
  };
  for (const [name, initial, invalidate, restore, restoreBeforeResponse] of [
    ["Tabwechsel", fupFlowState(9), (f) => setHidden(f, true), (f) => setHidden(f, false), false],
    ["Offline", fupFlowState(9), (f) => {
      f.window.navigator.onLine = false;
      f.window.dispatchEvent(new Event("offline"));
    }, () => {}, false],
    ["Kontextwechsel mit Entwurfs-Rückkehr", fupState(), (f) => edit(f.$("addresses"), "5, 6"),
      (f) => edit(f.$("addresses"), "5"), true],
  ]) {
    await t.test(name, async () => {
      const f = await fupFixture(initial);
      if (initial.mode === "RUN") assertFlowScan(f, "FUP", 9);
      const pending = deferred();
      f.startStatePoll(pending.promise); // GET-Start bei 0 ms.
      invalidate(f);
      f.advance(750, false);
      if (restoreBeforeResponse) restore(f);
      pending.resolve(fupFlowState(11, 400)); // Diese Probe ist höchstens bis 1100 ms frisch.
      await flush();
      assertNeutralFlow(f, "FUP", true);
      if (!restoreBeforeResponse) restore(f);
      assertNeutralFlow(f, "FUP", true);

      await f.poll(fupFlowState(10));
      assertNeutralFlow(f, "FUP", true); // Unsichtbare 11 sperrt rückläufige 10.
      await f.poll(fupFlowState(11, 750)); // Allein ergäbe dieser GET Frist 1500 ms.
      assertFlowScan(f, "FUP", 11);
      f.advance(349);
      assertFlowScan(f, "FUP", 11);
      f.advance(1);
      assertNeutralFlow(f, "FUP", true);
      await f.poll(fupFlowState(11));
      assertNeutralFlow(f, "FUP", true);
      await f.poll(fupFlowState(12));
      assertFlowScan(f, "FUP", 12);
    });
  }
});

test("Grafik-Stromfluss: späterer GET im verborgenen Tab kann die Frist gleicher Sequenz verkürzen", async () => {
  const f = await fupFixture(fupFlowState(11)); // Zunächst Frist 1500 ms.
  assertFlowScan(f, "FUP", 11);
  f.advance(500);
  f.document.hidden = true;
  f.document.dispatchEvent(new Event("visibilitychange"));
  await f.poll(fupFlowState(11, 1100)); // Neue, frühere Frist 900 ms.
  assertNeutralFlow(f, "FUP", true);
  f.document.hidden = false;
  f.document.dispatchEvent(new Event("visibilitychange"));
  assertNeutralFlow(f, "FUP", true);
  await f.poll(fupFlowState(11));
  assertFlowScan(f, "FUP", 11);
  f.advance(399);
  assertFlowScan(f, "FUP", 11);
  f.advance(1);
  assertNeutralFlow(f, "FUP", true);
});

test("Grafik-Stromfluss: Input-WRITE und STOP-Vormerkung neutralisieren sofort; POST allein bestätigt nie", async () => {
  const running = fupFlowState();
  const f = await fupFixture(running);
  const { $ } = f;
  const input = findDescendant($("station-cards"), (node) => node.getAttribute("aria-label") === "Station 5, Eingang I0");
  assert.ok(input);
  f.advance(500);
  const old = deferred(), writing = deferred();
  f.startStatePoll(old.promise);
  f.reply("input", () => writing.promise);
  input.click();
  assertNeutralFlow(f, "FUP", true);
  assert.deepEqual(f.posts(), []);
  const changedInput = fupFlowState(2, 0, { io: { 5: { inputs: 1, outputs: 1 } } });
  old.resolve(fupFlowState(2, 500)); // GET während der WRITE-Vormerkung; Frist 1500 ms.
  await flush();
  assertNeutralFlow(f, "FUP", true);
  assert.deepEqual(f.posts(), [{ path: "/api/input", payload: { address: 5, bit: 0, value: true,
    if_current: { run_epoch: RUN_EPOCH, mode: "RUN", inputs: 0 } } }]);
  writing.resolve(changedInput);
  await flush();
  assertNeutralFlow(f, "FUP", true);
  await f.poll(fupFlowState(1, 0, { io: { 5: { inputs: 1, outputs: 1 } } }));
  assertNeutralFlow(f, "FUP", true); // Der alte GET darf nicht anzeigen, setzt aber die Untergrenze.
  await f.poll(changedInput);
  assertFlowScan(f, "FUP", 2);
  f.advance(999);
  assertFlowScan(f, "FUP", 2);
  f.advance(1);
  assertNeutralFlow(f, "FUP", true); // Die ursprüngliche Frist läuft trotz WRITE und erneuter Bestätigung.

  await f.poll(fupFlowState(3));
  assertFlowScan(f, "FUP", 3);
  const second = deferred(), stopping = deferred();
  f.reply("input", () => second.promise);
  f.reply("mode", () => stopping.promise);
  input.click();
  $("stop").click();
  assert.match($("feedback").textContent, /STOP vorgemerkt/);
  assertNeutralFlow(f, "FUP", true);
  second.resolve(fupFlowState(4));
  await flush();
  assert.deepEqual(f.posts().at(-1), stopPost);
  assertNeutralFlow(f, "FUP", true);
  stopping.resolve(fupFlowState(4, 0, { mode: "STOP", runEpoch: NEXT_RUN_EPOCH }));
  await flush();
  assert.equal($("mode").dataset.mode, "STOP");
  assertNeutralFlow(f, "FUP");
  f.reply("mode", () => fupFlowState(1, 0, { runEpoch: THIRD_RUN_EPOCH }));
  $("run").click();
  await flush();
  assert.deepEqual(f.posts().at(-1), runPost(FUP, NEXT_RUN_EPOCH)); // Kein Sample in expected.
  assertNeutralFlow(f, "FUP", true);
  await f.poll(fupFlowState(1, 0, { runEpoch: THIRD_RUN_EPOCH }));
  assertFlowScan(f, "FUP", 1);
});

test("KOP-Stromfluss: inhaltsgleicher externer Projektersatz braucht trotz gleicher Grafik einen Folge-GET", async () => {
  const running = kopFlowState({ ...KOP_SCAN, scan_seq: 10 });
  const f = await kopFixture(running);
  assertFlowScan(f, "KOP", 10); // Erstes Laden darf bestätigen.
  const pending = deferred();
  f.startStatePoll(pending.promise);
  const replacement = structuredClone({ ...running, run_epoch: NEXT_RUN_EPOCH, observation: KOP_SCAN });
  pending.resolve(replacement);
  await flush();
  assertNeutralFlow(f, "KOP", true);
  assert.deepEqual(await exportedProject(f), v3(KOP_FLOW_PROJECT));
  await f.poll(replacement);
  assertFlowScan(f, "KOP", 1);
  assert.deepEqual(f.posts(), []);
});

test("Grafik-Stromfluss: neuer Serverstand erfordert neuen GET, Scanfehler/Netzfehler/fehlende Epoche zeigen nichts", async () => {
  const f = await fupFixture(fupFlowState());
  const replacement = fupWithLayout(2);
  const running = fupFlowState(1, 0, { runEpoch: NEXT_RUN_EPOCH }, replacement);
  await f.poll(running);
  assertNeutralFlow(f, "FUP", true);
  assert.deepEqual(await exportedProject(f), v4(replacement));
  await f.poll(running);
  assertFlowScan(f, "FUP", 1);
  await f.poll({ ...running, mode: "STOP", scan_error: "Scan nach vorbereiteten Ausgängen abgebrochen" });
  assertNeutralFlow(f, "FUP");
  assert.match(f.$("scan-error").textContent, /vorbereiteten Ausgängen/);
  await f.poll({ ...running, scan_error: "Defekte RUN-Antwort" });
  assertNeutralFlow(f, "FUP", true);
  const legacy = { ...running };
  delete legacy.run_epoch;
  await f.poll(legacy);
  assertNeutralFlow(f, "FUP", true);
  await f.poll(running);
  assertNeutralFlow(f, "FUP", true); // GET begann noch ohne bekannte Epoche.
  await f.poll(running);
  assertNeutralFlow(f, "FUP", true); // STOP muss die vorherige RUN-Epoche beenden.
  const restarted = { ...running, run_epoch: THIRD_RUN_EPOCH };
  await f.poll(restarted);
  assertNeutralFlow(f, "FUP", true);
  await f.poll(restarted);
  assertFlowScan(f, "FUP", 1);
  await f.poll(new Error("Simulator nicht erreichbar"));
  assertNeutralFlow(f, "FUP");
  assert.equal(f.$("stop").disabled, false);
});

test("Grafik-Stromfluss: offener Operand, Entwurfs-Rückkehr und Import lassen keinen alten GET durch", async () => {
  const f = await fupFixture();
  const { $ } = f;
  const stale = deferred();
  f.startStatePoll(stale.promise);
  edit(fupControl(f, "operand"), "S5.I2");
  assert.equal(warnOnUnload(f), true);
  clickFup(f, "operand-revert");
  assert.equal(warnOnUnload(f), false);
  stale.resolve(fupFlowState());
  await flush();
  assertNeutralFlow(f, "FUP", true);
  await f.poll(fupFlowState());
  assertFlowScan(f, "FUP", 1);

  await f.poll(fupState(FUP, { runEpoch: NEXT_RUN_EPOCH }));
  edit($("addresses"), "5, 6");
  const whileDirty = deferred();
  f.startStatePoll(whileDirty.promise);
  edit($("addresses"), "5");
  const second = fupFlowState(2, 0, { runEpoch: NEXT_RUN_EPOCH });
  whileDirty.resolve(second);
  await flush();
  assertNeutralFlow(f, "FUP", true);
  await f.poll(second);
  assertFlowScan(f, "FUP", 2);

  await f.poll(fupState(FUP, { runEpoch: THIRD_RUN_EPOCH }));
  await f.importProject({ ...v4(FUP), observation: fupFlowState().observation });
  assert.match($("feedback").textContent, /Import fehlgeschlagen/);
  assertNeutralFlow(f, "FUP");
  const file = deferred(), duringImport = deferred();
  $("project-file").files = [{ text: () => file.promise }];
  $("project-file").dispatchEvent(new Event("change"));
  f.startStatePoll(duringImport.promise);
  file.resolve(JSON.stringify(v4(FUP)));
  await flush();
  const third = fupFlowState(3, 0, { runEpoch: THIRD_RUN_EPOCH });
  duringImport.resolve(third);
  await flush();
  assertNeutralFlow(f, "FUP", true);
  assert.deepEqual(await exportedProject(f), v4(FUP));
  await f.poll(third);
  assertFlowScan(f, "FUP", 3);
  assert.deepEqual(f.posts(), []);
});

test("Grafik-Stromfluss: Konflikt zeigt keinen Fremdgraphen; auch nach Übernahme muss ein neuer GET bestätigen", async () => {
  const f = await fupFixture();
  edit(f.$("addresses"), "5, 6");
  const latest = kopFlowState();
  await f.poll(latest);
  assert.match(f.$("draft").textContent, /Serverprojekt geändert.*Serverprojekt: KOP, Entwurf: FUP/);
  assertNeutralFlow(f, "FUP", true);
  assertNeutralFlow(f, "KOP");
  assert.deepEqual(await exportedProject(f), v4({ ...FUP, addresses: [5, 6] }));

  const pending = deferred();
  f.startStatePoll(pending.promise);
  f.$("discard").click();
  assert.equal(f.$("kop-panel").hidden, false);
  assertNeutralFlow(f, "KOP", true);
  pending.resolve(latest);
  await flush();
  assertNeutralFlow(f, "KOP", true);
  await f.poll(latest);
  assertFlowScan(f, "KOP", 1);
  assert.deepEqual(await exportedProject(f), v3(KOP_FLOW_PROJECT));
  assert.deepEqual(f.posts(), []);
});

test("Grafik-Stromfluss: STOP-Klick entwertet schon vor POST und vor einem noch laufenden GET", async () => {
  const f = await kopFixture(kopFlowState());
  assertFlowScan(f, "KOP", 1);
  const pending = deferred(), stopped = deferred();
  f.startStatePoll(pending.promise);
  f.reply("mode", () => stopped.promise);
  f.$("stop").click();
  assertNeutralFlow(f, "KOP", true);
  assert.deepEqual(f.posts(), []);
  pending.resolve(kopFlowState({ ...KOP_SCAN, scan_seq: 2 }));
  await flush();
  assertNeutralFlow(f, "KOP", true);
  assert.deepEqual(f.posts(), [stopPost]);
  const stop = { ...kopState(KOP_FLOW_PROJECT, { mode: "STOP", runEpoch: NEXT_RUN_EPOCH }), observation: KOP_SCAN };
  stopped.resolve(stop);
  await flush();
  assertNeutralFlow(f, "KOP");
  await f.poll(stop);
  assertNeutralFlow(f, "KOP");
});

test("Grafik-Stromfluss bleibt von ST-E/A, SFC-Laufstatus und Hardwareabfrage getrennt", async () => {
  const st = {
    ...stateOf(LOCAL_PROJECT, { mode: "RUN", locals: { M: true }, io: { 5: { inputs: 1 } }, runEpoch: RUN_EPOCH }),
    local_scan: { scan_seq: 1, age_ms: 0 },
    observation: FUP_SCAN,
  };
  const f = await sfcFixture(st);
  assert.deepEqual(f.localRows(), [["M", "TRUE"]]);
  assert.equal(f.snapshot.get().mode, "RUN");
  assert.equal(f.snapshot.get().stations[0].inputs, 1);
  const running = {
    ...sfcState(SFC, { mode: "RUN", runEpoch: NEXT_RUN_EPOCH, status: { active: 2, executed: 2 }, io: { 5: { outputs: 1 } } }),
    observation: KOP_SCAN,
  };
  await f.poll(running);
  f.$("discard").click();
  await f.poll(running);
  assertSfcStatus(f, "RUN", 2, 2);
  assert.deepEqual(f.localRows(), []);
  assertNeutralFlow(f, "KOP");
  assertNeutralFlow(f, "FUP");
  assert.ok(f.calls.some(({ path }) => path === "/api/hardware"));
  assert.ok(f.calls.every(({ method, path }) => method === "GET" && ["/api/state", "/api/hardware"].includes(path)));
  assert.deepEqual(await exportedProject(f), v5());
});

test("DP-Ziel: nur Kennung, Zeitpunkt und Stationsfolge ohne zusätzlichen Abruf", async () => {
  const f = await fixture(), api = f.window.SentinelRunnerReport;
  const digest = "ae".repeat(32);
  const data = { ...timedReport(300), target_sha256: digest };
  data.stations.push({ ...data.stations[0], address: 0 });
  assert.equal(api.getTarget(), null);
  const log = [];
  api.subscribe(() => { throw new Error("Editor nicht verfügbar"); });
  const unsubscribe = api.subscribe(() => log.push(api.getTarget()));
  await f.hardware(data);
  const value = api.getTarget();
  assert.ok(Object.isFrozen(value) && Object.isFrozen(value.addresses));
  assert.deepEqual(JSON.parse(JSON.stringify(value)), { timestamp: 300, digest, addresses: [5, 0] });
  assert.equal(log.at(-1), value);
  f.advance(2999);
  await f.hardware(data);
  assert.ok(api.getTarget());
  f.advance(1, false);
  assert.equal(api.getTarget(), null);
  await f.hardware({ ...data, timestamp: 301 });
  assert.ok(api.getTarget());
  await f.hardware(dpReport(302));
  assert.equal(log.at(-1), null);
  assert.equal(f.$("hardware-details").hidden, false);
  unsubscribe();
  const length = log.length;
  await f.hardware({ ...data, timestamp: 303 });
  f.window.dispatchEvent(new Event("offline"));
  assert.equal(log.length, length);
  assert.equal(api.getTarget(), null);
  assert.deepEqual(f.posts(), []);
});

test("DP-Ziel: kein Wiederaufleben nach Lücke, ungültigem Hash oder Widerspruch", async () => {
  const f = await fixture(), api = f.window.SentinelRunnerReport;
  const digest = "a".repeat(64);
  let stamp = 400;
  for (const bad of [null, 1, [], digest.toUpperCase(), digest.slice(1), digest + "\n", "z".repeat(64)]) {
    await f.hardware({ ...dpReport(++stamp), target_sha256: bad });
    assertNoHardware(f);
    assert.equal(api.getTarget(), null);
  }
  await f.hardware({ ...dpReport(++stamp), active: false, stations: [], target_sha256: digest });
  assertNoHardware(f);
  for (const change of [{target_sha256: "b".repeat(64)}, {target_sha256: ""}, {},
    { timestamp: null, active: false, stations: [], message: "Nicht lesbar." }]) {
    const row = { ...timedReport(++stamp), target_sha256: digest };
    await f.hardware(row);
    assert.ok(api.getTarget());
    await f.hardware({ ...timedReport(stamp), ...change });
    assertNoHardware(f);
    await f.hardware(row);
    assert.equal(api.getTarget(), null);
  }
});
