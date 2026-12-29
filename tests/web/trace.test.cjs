"use strict";

const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { test } = require("node:test");
const { runInNewContext } = require("node:vm");
const { htmlDocument } = require("./support/offline-dom.cjs");

const read = (path) => readFileSync(join(__dirname, "../..", path), "utf8");
const html = read("web/index.html");
const source = read("web/trace.js");
const ID_A = "0123456789abcdef0123456789abcdef";
const ID_B = "fedcba9876543210fedcba9876543210";
const CAPACITY = 512;
const scan = (seq, t_us, inputs = 0, outputs = 0, mode = "RUN", stop_generation = 0) =>
  ({ seq, t_us, mode, stop_generation, inputs, outputs });
const gap = (seq, generation = 0) => scan(seq, null, null, null, "ERROR", generation);
const recording = (samples, { address = 5, project_id = ID_A, discarded = 0 } = {}) =>
  ({ version: 1, project_id, address, capacity: CAPACITY, discarded, samples });
const single = (inputs = 1, options) => recording([scan(1, 0, inputs)], options);
const copy = (object) => JSON.parse(JSON.stringify(object));
const flush = () => new Promise(setImmediate);

function load(window, globals = {}) {
  runInNewContext(source, { window, ...globals }, { filename: "web/trace.js" });
  return window.SentinelTrace;
}

function deferred() {
  let resolve, reject;
  const promise = new Promise((ok, fail) => { resolve = ok; reject = fail; });
  return { promise, resolve, reject };
}

function event(target, type, fields = {}) {
  const e = Object.assign(new Event(type, { cancelable: true }), fields);
  target.dispatchEvent(e);
  return e;
}

function tree(node) {
  return [node.tagName, node.value, node.textContent, node.hidden, node.disabled,
    [...node.attributes], { ...node.dataset }, node.children.map(tree)];
}

function fixture(t) {
  const requests = [], effects = [], timers = new Map();
  let timerId = 0;
  let expectFetch = false;
  const forbid = (what) => () => { effects.push(what); throw new Error(`Nicht erlaubter Zugriff: ${what}`); };
  const { root, document } = htmlDocument(html, forbid, forbid("Navigation/Download"));
  const $ = (id) => document.getElementById(id);
  const panel = $("trace-panel");
  const T = (key) => $(`trace-${key}`);
  const chart = T("chart"), ticks = T("tick");
  assert.ok(panel);

  // Nur im Test fehlende DOM-Primitive ergänzen; kein Ersatz für trace.js oder sein HTML.
  const lifecycle = new EventTarget();
  document.addEventListener = lifecycle.addEventListener.bind(lifecycle);
  document.removeEventListener = lifecycle.removeEventListener.bind(lifecycle);
  document.dispatchEvent = lifecycle.dispatchEvent.bind(lifecycle);
  document.hidden = false;
  Object.defineProperty(document, "visibilityState", { get: () => document.hidden ? "hidden" : "visible" });
  const create = document.createElement;
  document.createElement = (tag) => {
    if (/^(a|audio|embed|form|iframe|img|link|object|script|source|video)$/i.test(tag)) forbid(`Dynamisches Element ${tag}`)();
    return create(tag);
  };
  document.createElementNS = (ns, tag) => {
    assert.equal(ns, "http://www.w3.org/2000/svg");
    const node = create(tag);
    const set = node.setAttribute.bind(node);
    node.setAttribute = (name, value) => {
      set(name, value);
      if (name === "class") node.className = String(value);
    };
    node.getBoundingClientRect = () => ({ left: 37 - chart.scrollLeft });
    return node;
  };
  Object.defineProperty(ticks, "selectedIndex", {
    get() { return this.children.indexOf(this.selectedOptions[0]); },
    set(index) { this.value = this.children[index]?.value; },
  });
  Object.defineProperty(chart, "clientWidth", { get: () => chart.hidden || T("result").hidden ? 0 : 472 });
  Object.defineProperty(chart, "scrollLeft", {
    get() { return this.testScroll ?? 0; },
    set(value) {
      const limit = Math.max(0, Number(this.querySelector("svg")?.getAttribute("width")) - this.clientWidth);
      this.testScroll = Math.min(limit, Math.max(0, value));
    },
  });

  $("editor").value = "VAR Test : BOOL; END_VAR\nTest := TRUE;";
  $("addresses").value = "17, 18";
  $("mode").textContent = "Modus: STOP";
  const outside = ["programm", "symbols", "mode", "stationen", "hardware", "save", "run", "stop"].map($);
  const outsideBefore = outside.map(tree);
  for (const id of ["editor", "addresses", "project-file", "save", "export", "import", "run", "stop", "bench-download", "open-live"]) {
    for (const type of ["click", "input", "change", "submit"]) $(id).addEventListener(type, forbid(`#${id}:${type}`));
  }
  const guards = {
    ...Object.fromEntries(["XMLHttpRequest", "WebSocket", "WebTransport", "EventSource", "Worker",
      "SharedWorker", "RTCPeerConnection", "Image", "open", "postMessage", "setInterval"].map((key) => [key, forbid(key)])),
    ...Object.fromEntries(["localStorage", "sessionStorage", "indexedDB", "caches"].map((key) => [key,
      new Proxy({}, { get: forbid(`${key} lesen`), set: forbid(`${key} schreiben`) })])),
    navigator: { sendBeacon: forbid("sendBeacon"), usb: { requestDevice: forbid("USB") }, serial: { requestPort: forbid("Serial") } },
  };
  const api = {
    ...guards, document, AbortController,
    fetch(url, options) {
      if (!expectFetch) forbid(`Fetch ohne explizite Aktivierung: ${url}`)();
      assert.equal(url, `/api/trace?address=${T("address").value}`);
      assert.equal(options.method, "GET");
      assert.equal(options.cache, "no-store");
      assert.equal(options.body, undefined);
      assert.ok(options.signal instanceof AbortSignal);
      assert.equal(options.signal.aborted, false);
      assert.equal(timers.size, 1, "Genau eine lokale Abruffrist ist aktiv");
      const headers = deferred(), body = deferred();
      const request = {
        url, signal: options.signal, reads: 0, aborts: 0,
        headers(ok = true, status = ok ? 200 : 500) {
          headers.resolve({ ok, status, json() { request.reads++; return body.promise; } });
          return flush();
        },
        body(value) { body.resolve(value); return flush(); },
        badJSON() { body.reject(new SyntaxError("JSON")); return flush(); },
        fail() { headers.reject(new TypeError("Offline-Stub")); return flush(); },
        async answer(value) { await this.headers(); return this.body(value); },
      };
      request.signal.addEventListener("abort", () => { request.aborts++; });
      requests.push(request);
      // Absichtlich keine automatische Promise-Ablehnung bei abort: Stale-Token separat prüfen.
      return headers.promise;
    },
    setTimeout(callback, delay) {
      assert.ok(Number.isSafeInteger(delay) && delay > 0 && delay <= 30000, "Endliche lokale Abruffrist");
      timers.set(++timerId, callback);
      return timerId;
    },
    clearTimeout(id) { timers.delete(id); },
  };
  const browser = Object.assign(new EventTarget(), api);
  document.defaultView = browser;

  t.after(() => {
    assert.deepEqual(effects, [], "Kein weiterer Netz-, Speicher-, Geräte- oder fremder UI-Zugriff");
    assert.equal(timers.size, 0, "Keine Abruffrist bleibt offen");
    assert.deepEqual(outside.map(tree), outsideBefore, "Editor, STOP, E/A-Monitor und Hardware-DOM bleiben unverändert");
  });
  // app.js bleibt aus: sync() ist die einzige kontrollierte Host-Grenze dieser Komponentenprüfung.
  const trace = load(browser, api).mount(panel);
  function sync(addresses = [5, 6], online = true, projectChanged = false) {
    trace.sync({ addresses, online, projectChanged });
  }
  function visible(node) {
    for (let ancestor = node; ancestor; ancestor = ancestor.parentNode) {
      if (ancestor.hidden || (ancestor.tagName === "DETAILS" && !ancestor.open && node !== ancestor.querySelector("summary"))) return false;
    }
    return true;
  }
  function visibleText(node = panel) {
    if (!visible(node)) return "";
    const text = node.textContent;
    let offset = 0, result = "";
    for (const child of node.children) {
      const start = text.indexOf(child.textContent, offset);
      if (!child.textContent || start < 0) continue;
      result += text.slice(offset, start) + visibleText(child);
      offset = start + child.textContent.length;
    }
    return result + text.slice(offset);
  }
  function interactive(node) { assert.ok(node && visible(node) && !node.disabled, node?.id); }
  function choose(node, value) {
    interactive(node);
    assert.ok(node.children.some((option) => option.value === String(value) && !option.disabled));
    node.value = value;
    event(node, "change");
  }
  function channel(key) {
    const label = T("channels").querySelectorAll("label").find((item) => item.textContent === key);
    assert.ok(label, key);
    return label.querySelector("input");
  }
  // Native Standardaktionen (Tab, Select-Pfeile, Space/Enter) führt der Node-DOM nicht selbst aus.
  function key(node, key) {
    interactive(node);
    assert.equal(document.activeElement, node);
    if (event(node, "keydown", { key }).defaultPrevented) return;
    if (key === "Tab") {
      const walk = (item) => item.children.flatMap((child) => [child, ...walk(child)]);
      const focusable = walk(panel).filter((item) => visible(item) && !item.disabled &&
        (["BUTTON", "INPUT", "SELECT", "SUMMARY"].includes(item.tagName) || item.getAttribute("tabindex") === "0"));
      focusable[focusable.indexOf(node) + 1]?.focus();
    } else if (node.tagName === "SELECT") {
      const index = node.children.indexOf(node.selectedOptions[0]);
      const next = { ArrowUp: index - 1, ArrowDown: index + 1, Home: 0, End: node.children.length - 1 }[key];
      if (node.children[next]) choose(node, node.children[next].value);
    } else if (key === "Enter" && ["BUTTON", "SUMMARY"].includes(node.tagName)) node.click();
    else if (key === " " && node.type === "checkbox") {
      node.checked = !node.checked;
      event(node, "change");
    }
  }
  function start(byKey = false) {
    const button = T("fetch");
    interactive(button);
    assert.notEqual(button.getAttribute("aria-disabled"), "true");
    const before = requests.length;
    expectFetch = true;
    try {
      if (byKey) { button.focus(); key(button, "Enter"); }
      else button.click();
    } finally { expectFetch = false; }
    assert.equal(requests.length, before + 1);
    return requests.at(-1);
  }
  return { root, document, panel, T, chart, ticks, requests, sync, choose, key, start, channel,
    result: () => tree(T("result")), graphic: () => chart.querySelector("svg"),
    bits: () => Object.fromEntries(T("bits").children.map((row) => [row.querySelector("dt").textContent, row.querySelector("dd").textContent])),
    status: () => T("status").textContent, visibleText,
    tap(x) { event(chart, "click", { clientX: x + 37 - chart.scrollLeft }); },
    tabHidden(hidden) { document.hidden = hidden; event(document, "visibilitychange"); },
    deadline() { assert.equal(timers.size, 1); return timers.values().next().value; },
  };
}

const { parse, intervalStats } = load({});
const emptyStats = { count: 0, min_us: null, mean_us: null, max_us: null, over_limit: 0 };
const statsOf = (samples, start = 0, end = samples.length) => intervalStats(samples, start, end);
const measure = (count, min_us, mean_us, max_us, over_limit = 0) => ({ count, min_us, mean_us, max_us, over_limit });
const statSeries = [0, 0, 50000, 150000, 270000].map((time, i) => scan(i + 1, time, i % 2));
const noRunIntervals = /Keine auswertbaren RUN-Startabstände/;

function statsText(f) {
  const node = f.T("stats");
  assert.ok(node, "Die Statistik steht unter #trace-stats");
  const text = f.visibleText(node) && (node.children.length
    ? node.children.map((child) => f.visibleText(child)).join(" ") : f.visibleText(node));
  return text.replace(/\s+/gu, " ").trim();
}

// Bereich und Anzahl unabhängig von Abschnittstrennzeichen und optionalen #-Präfixen prüfen.
function assertStatsWindow(text, first, last, count) {
  assert.match(text, new RegExp(`\\b${first}\\s*(?:[–—-]|bis)\\s*#?${last}\\b`));
  assert.match(text, new RegExp(`(?:\\b${count}\\s+(?:ausgewertete\\w*\\s+)?Intervalle?\\b|\\bIntervalle?[^0-9.;]*${count}\\b)`, "i"));
}

test("intervalStats: exakt in µs, strikt > 100 ms und halboffene Fenster", () => {
  const { samples } = parse(recording(statSeries), 5);
  samples.forEach(Object.freeze);
  Object.freeze(samples);
  assert.deepEqual({ ...statsOf(samples) }, measure(4, 0, 67500, 120000, 1));
  assert.deepEqual({ ...statsOf(samples, 0, 2) }, measure(1, 0, 0, 0));
  assert.deepEqual({ ...statsOf(samples, 1, 4) }, measure(2, 50000, 75000, 100000));
  assert.deepEqual({ ...statsOf(samples, 3, 5) }, measure(1, 120000, 120000, 120000, 1));
  for (const [start, end] of [[0, 0], [0, 1], [1, 1], [2, 3], [4, 5]]) {
    assert.deepEqual({ ...statsOf(samples, start, end) }, emptyStats);
  }
  assert.deepEqual({ ...statsOf([]) }, emptyStats);
});

test("intervalStats: hohe Zeitstempel und 100001 µs getrennt von exakt 100000 µs", () => {
  const high = Number.MAX_SAFE_INTEGER;
  const samples = parse(recording([scan(1, 0), scan(2, high - 200001), scan(3, high - 100001), scan(4, high)]), 5).samples;
  assert.deepEqual({ ...statsOf(samples, 1, 3) }, measure(1, 100000, 100000, 100000));
  assert.deepEqual({ ...statsOf(samples, 2, 4) }, measure(1, 100001, 100001, 100001, 1));
  assert.deepEqual({ ...statsOf(samples, 1, 4) }, measure(2, 100000, 100000.5, 100001, 1));
});

test("intervalStats: ERROR, STOP, Generation und nicht benachbarte Sequenzen trennen RUN-Abschnitte", () => {
  const samples = parse(recording([scan(1, 0), scan(2, 7), gap(3), scan(4, 300000),
    scan(5, 500000, 0, 0, "STOP"), scan(6, 700000, 0, 0, "STOP"), scan(7, 900000),
    scan(8, 1100000, 0, 0, "RUN", 1), scan(9, 1100010, 0, 0, "RUN", 1)]), 5).samples;
  assert.deepEqual({ ...statsOf(samples) }, measure(2, 7, 8.5, 10));
  assert.deepEqual({ ...statsOf(samples, 1, 8) }, emptyStats);
  // Beide Einzelproben stammen aus validierten Daten; die Sequenzlücke bleibt auch ohne ERROR-Eintrag eine Grenze.
  assert.deepEqual({ ...statsOf([samples[1], samples[3]]) }, emptyStats);
});

test("intervalStats: Referenzfolge aus AUFZEICHNUNG.md ohne Vorabrundung", () => {
  const rows = [scan(1, 0, 0, 0, "STOP"), scan(2, 50123), scan(3, 60001, 1, 1), scan(4, 121544),
    scan(5, 121545, 1, 1, "RUN", 1), gap(6, 2), scan(7, 300002, 1, 0, "STOP", 2), scan(8, 300002, 1, 0, "STOP", 2)];
  assert.deepEqual({ ...statsOf(parse(recording(rows), 5).samples) }, measure(2, 9878, 35710.5, 61543));
});

test("intervalStats: ein überlaufener Ring hat genau 511 beobachtbare Intervalle", () => {
  const discarded = Number.MAX_SAFE_INTEGER - CAPACITY;
  const rows = Array.from({ length: CAPACITY }, (_, i) => scan(discarded + i + 1, 200000 + i));
  assert.deepEqual({ ...statsOf(parse(recording(rows, { discarded }), 5).samples) }, measure(511, 1, 1, 1));
});

test("parse akzeptiert leere, vollständige und überlaufene Ringe und erzeugt eine unabhängige Kopie", () => {
  for (const address of [0, 1, 3, 5, 125]) {
    const empty = recording([], { address });
    assert.deepEqual(copy(parse(empty, address)), empty);
  }
  const input = recording([gap(1), scan(2, 0, 65535, 32768, "STOP", 1),
    scan(3, 0, 32768, 65535, "RUN", 1), gap(4, 2), scan(5, Number.MAX_SAFE_INTEGER, 0, 0, "STOP", 2)]);
  input.samples.forEach(Object.freeze);
  Object.freeze(input.samples);
  Object.freeze(input);
  const result = parse(input, 5);
  assert.deepEqual(copy(result), input);
  assert.notEqual(result, input);
  assert.notEqual(result.samples, input.samples);
  result.samples.forEach((sample, index) => assert.notEqual(sample, input.samples[index]));
  const discarded = Number.MAX_SAFE_INTEGER - CAPACITY;
  const full = recording(Array.from({ length: CAPACITY }, (_, i) => scan(i + discarded + 1, 1800 + i)), { discarded });
  assert.deepEqual(copy(parse(full, 5)), full);
});

test("parse weist Typfehler, nicht kanonische Adressen, Zusatzfelder und unplausible Ringdaten ab", () => {
  const valid = recording([scan(1, 0), scan(2, 21, 65535, 65535, "RUN", 1), gap(3, 2), scan(4, 23, 0, 0, "STOP", 2)]);
  const badTop = [null, [], {}, "JSON", { ...valid, run_epoch: 0 }];
  for (const patch of [{ version: "1" }, { version: 2 }, { capacity: 511 }, { capacity: "512" },
    { project_id: ID_A.toUpperCase() }, { project_id: ID_A.slice(1) }, { project_id: ID_A + "\n" }, { project_id: 0 },
    { address: 6 }, { address: "5" }, { discarded: -1 }, { discarded: 0.5 }, { discarded: "0" }, { discarded: 1 },
    { discarded: Infinity }, { discarded: Number.MAX_SAFE_INTEGER + 1 }, { samples: {} }, { samples: new Array(2) },
    { samples: Array.from({ length: 513 }, (_, i) => scan(i + 1, i)) }]) badTop.push({ ...valid, ...patch });
  const noCapacity = { ...valid }; delete noCapacity.capacity;
  badTop.push(noCapacity, recording([], { discarded: 1 }));
  const discarded = Number.MAX_SAFE_INTEGER - CAPACITY + 1;
  badTop.push(recording(Array.from({ length: CAPACITY }, (_, i) => scan(discarded + i + 1, i)), { discarded }));
  for (const [index, response] of badTop.entries()) assert.throws(() => parse(response, 5), { name: "Error" }, `Hülle ${index}`);
  for (const address of [2, -1, 126, "5", "05", null, false, 1.25]) {
    assert.throws(() => parse({ ...valid, address }, address), { name: "Error" }, `Adresse ${address}`);
  }
  for (const [index, patch] of [
    [0, { seq: 0 }], [0, { t_us: 1 }], [1, { seq: "2" }], [1, { seq: 1 }], [1, { seq: 3 }],
    [1, { stop_generation: "1" }], [1, { stop_generation: -1 }], [1, { stop_generation: 1.1 }],
    [1, { stop_generation: Number.MAX_SAFE_INTEGER + 1 }], [1, { stop_generation: false }],
    [1, { t_us: null }], [1, { t_us: "21" }], [1, { t_us: -1 }], [1, { t_us: 21.1 }], [1, { t_us: NaN }],
    [1, { t_us: Number.MAX_SAFE_INTEGER + 1 }], [1, { mode: "stop" }], [1, { mode: "AUTO" }],
    [1, { inputs: -1 }], [1, { inputs: null }], [1, { inputs: "1" }], [1, { inputs: 65536 }],
    [1, { outputs: false }], [1, { outputs: null }], [1, { outputs: 0.5 }], [1, { outputs: 65536 }],
    [1, { words: [] }], [2, { t_us: 22 }], [2, { inputs: 0 }], [2, { outputs: 0 }],
    [3, { t_us: 20 }], [3, { stop_generation: 1 }],
  ]) {
    const samples = valid.samples.map((sample, i) => i === index ? { ...sample, ...patch } : sample);
    assert.throws(() => parse({ ...valid, samples }, 5), { name: "Error" }, `Tick ${index + 1}: ${Object.keys(patch)}`);
  }
  const missing = { ...valid.samples[0] }; delete missing.outputs;
  for (const sample of [null, [], missing]) assert.throws(() => parse(recording([sample]), 5), { name: "Error" });
});

test("parse verlangt beim ersten gültigen Tick ohne Überlauf den Ringnullpunkt, auch nach Fehlerlücken", () => {
  const leading = [gap(1), gap(2, 1)];
  const valid = recording([...leading, scan(3, 0, 1, 0, "STOP", 1), scan(4, 100, 0, 0, "STOP", 1)]);
  assert.deepEqual(copy(parse(valid, 5)), valid);
  for (const t_us of [1, 100]) {
    assert.throws(() => parse(recording([...leading, { ...valid.samples[2], t_us }, valid.samples[3]]), 5), { name: "Error" });
  }
});

test("parse akzeptiert ausschließlich literal true als optionales recorder_error auf oberster Ebene", () => {
  const normal = recording([scan(1, 0, 1), gap(2), scan(3, 100)]);
  assert.deepEqual(copy(parse(normal, 5)), normal);
  const flagged = { ...normal, recorder_error: true };
  assert.deepEqual(copy(parse(flagged, 5)), flagged);
  for (const value of [false, null, 0, 1, "true", [], {}, undefined]) {
    assert.throws(() => parse({ ...normal, recorder_error: value }, 5), { name: "Error" }, `recorder_error=${JSON.stringify(value)}`);
  }
  assert.throws(() => parse(recording([scan(1, 0), { ...gap(2), recorder_error: true }]), 5), { name: "Error" });
});

test("nur expliziter Abruf für bestätigte Stationen; echte Seiteneinbindung und lokale Kanalwahl", async (t) => {
  const f = fixture(t);
  const { T, root, panel } = f;
  const scripts = root.querySelectorAll("script");
  const traceScript = scripts.find((node) => node.getAttribute("src") === "trace.js");
  const appScript = scripts.find((node) => node.getAttribute("src") === "app.js");
  assert.ok(traceScript && appScript && scripts.indexOf(traceScript) < scripts.indexOf(appScript));
  assert.notEqual(traceScript.getAttribute("defer"), null);
  assert.ok(root.querySelectorAll("link").some((node) => node.href === "trace.css" && node.getAttribute("rel") === "stylesheet"));
  assert.equal(root.querySelector("nav").querySelectorAll("a").find((node) => node.href === "#trace-panel")?.textContent, "Signalaufzeichnung");
  assert.equal(panel.getAttribute("aria-labelledby"), "trace-title");
  assert.match(panel.textContent, /Historische Momentaufnahme, keine Live-Anzeige/);
  assert.equal(T("fetch").textContent, "Aufzeichnung abrufen");
  assert.equal(T("fetch").disabled, true);
  f.sync([], true, true);
  assert.equal(T("address").disabled, true);
  T("fetch").click();
  f.sync([125, 5, 0], true, true);
  assert.deepEqual(T("address").children.map((option) => option.value), ["0", "5", "125"]);
  assert.equal(T("address").value, "0");
  f.choose(T("address"), 125);
  f.sync([0, 5, 125]);
  assert.equal(T("address").value, "125");
  assert.equal(f.requests.length, 0);
  assert.equal(T("result").hidden, true);
  const request = f.start(true);
  assert.equal(f.document.activeElement, T("fetch"));
  assert.equal(T("fetch").getAttribute("aria-disabled"), "true");
  T("fetch").click();
  assert.equal(f.requests.length, 1, "Kein zweiter Abruf während eines offenen Requests");
  await request.answer(recording([scan(1, 0, 0x8001, 0x8000)], { address: 125 }));
  assert.equal(f.document.activeElement, T("fetch"));
  assert.deepEqual(f.bits(), { I0: "1", Q0: "0" });
  assert.equal(f.channel("I15").checked, false);
  assert.equal(f.channel("Q15").checked, false);
  assert.equal(T("channels").querySelectorAll("input").length, 32);
  f.key(T("fetch"), "Tab");
  assert.equal(f.document.activeElement, T("channel-summary"));
  f.key(T("channel-summary"), "Enter");
  const toggle = (name) => { const node = f.channel(name); node.focus(); f.key(node, " "); };
  for (const name of ["I1", "I2", "I3", "I4", "I15", "Q15"]) toggle(name);
  assert.equal(f.document.activeElement, f.channel("Q15"));
  assert.deepEqual(f.bits(), { I0: "1", I1: "0", I2: "0", I3: "0", I4: "0", I15: "1", Q0: "0", Q15: "1" });
  assert.match(T("channel-summary").textContent, /8 von 8/);
  toggle("Q14");
  assert.equal(f.channel("Q14").checked, false);
  assert.match(T("channel-status").textContent, /Höchstens acht/);
  for (const name of ["I0", "I1", "I2", "I3", "I4", "I15", "Q0"]) toggle(name);
  toggle("Q15");
  assert.match(T("channel-status").textContent, /Mindestens ein Kanal/);
  assert.equal(f.channel("Q15").checked, true);
  assert.deepEqual(f.bits(), { Q15: "1" });
  assert.equal(f.requests.length, 1, "Kanalwahl darf den Server nicht fragen");
});

function assertStatsValues(f, expected) {
  const terms = f.T("stats").querySelectorAll("dt").map((node) => f.visibleText(node));
  const values = f.T("stats").querySelectorAll("dd").map((node) => f.visibleText(node).replace(/\s+/gu, " "));
  assert.deepEqual(terms, ["Minimum", "Mittelwert", "Maximum"]);
  assert.deepEqual(values, expected.map((value) => `${value} ms`));
}

const limitLine = (count) => new RegExp(`Überschreitungen\\s*\\(>\\s*100 ms\\)\\s*:\\s*${count}\\b`);

test("DOM-Zyklusstatistik zeigt echte Startabstände und folgt ausschließlich dem gezeichneten Fenster", async (t) => {
  const f = fixture(t);
  f.sync();
  await f.start().answer(recording(statSeries));
  const { T } = f;
  let text = statsText(f);
  assertStatsWindow(text, 1, 5, 4);
  assertStatsValues(f, ["0", "67,5", "120"]);
  assert.match(text, limitLine(1));
  const emphasized = T("stats").querySelectorAll("strong").find((node) => limitLine(1).test(f.visibleText(node).replace(/\s+/gu, " ")));
  assert.ok(emphasized, "Überschreitungen sind durch Text und semantische Hervorhebung erkennbar, nicht nur durch Farbe");
  for (let node = emphasized; node; node = node.parentNode) assert.notEqual(node.getAttribute("aria-hidden"), "true");
  assert.match(text, /gemessene Abstände.*RUN-Starts/i);
  assert.match(text, /keine Ausführungsdauer.*cycle_ms.*kein nomineller.*50.ms/i);
  assert.match(text, /informative Diagnosegrenze.*kein Watchdog.*keine harte Frist.*keine Auswirkung auf den Betrieb/i);

  f.choose(T("zoom"), 2);
  text = statsText(f);
  assertStatsWindow(text, 4, 5, 1);
  assertStatsValues(f, ["120", "120", "120"]);
  assert.match(text, limitLine(1));
  f.choose(f.ticks, 3); // Cursor bleibt im gezeigten Fenster #4–#5.
  assert.equal(statsText(f), text);
  f.choose(f.ticks, 1); // Cursor verlässt das Fenster: #1–#2, beide Starts bei t=0.
  text = statsText(f);
  assertStatsWindow(text, 1, 2, 1);
  assertStatsValues(f, ["0", "0", "0"]);
  assert.match(text, limitLine(0));
  assert.doesNotMatch(text, noRunIntervals);
  f.choose(f.ticks, 2); // #2–#3: weder linker Nullabstand noch rechter 100-ms-Abstand.
  assertStatsWindow(statsText(f), 2, 3, 1);
  assertStatsValues(f, ["50", "50", "50"]);
  f.choose(f.ticks, 3);
  assertStatsWindow(statsText(f), 3, 4, 1);
  assertStatsValues(f, ["100", "100", "100"]);
  assert.match(statsText(f), limitLine(0), "Exakt 100 ms sind keine Überschreitung");
  f.choose(T("zoom"), 1);
  assert.match(statsText(f), noRunIntervals);
  assert.match(statsText(f), /#4\s*[–-]\s*#4/);
  assert.equal(T("stats").querySelectorAll("dd").length, 0);
  f.choose(T("zoom"), 0);
  assertStatsWindow(statsText(f), 1, 5, 4);
  assertStatsValues(f, ["0", "67,5", "120"]);
  assert.equal(f.requests.length, 1, "Zoom und Tickauswahl verwenden ausschließlich die lokale Aufnahme");
});

test("DOM-Zyklusstatistik trennt ERROR, STOP und Generation; Recorderwarnung bleibt sichtbar", async (t) => {
  const f = fixture(t);
  f.sync();
  // AUFZEICHNUNG.md: Nur #2→#3 und #3→#4 gehen in die Statistik ein.
  const samples = [scan(1, 0, 0, 0, "STOP"), scan(2, 50123), scan(3, 60001, 1, 1), scan(4, 121544),
    scan(5, 121545, 1, 1, "RUN", 1), gap(6, 2), scan(7, 300002, 1, 0, "STOP", 2), scan(8, 300002, 1, 0, "STOP", 2)];
  await f.start().answer({ ...recording(samples), recorder_error: true });
  assertStatsWindow(statsText(f), 1, 8, 2);
  assertStatsValues(f, ["9,878", "35,711", "61,543"]);
  assert.match(statsText(f), limitLine(0));
  assert.match(f.visibleText(), recorderWarning);
  f.choose(f.T("zoom"), 2);
  f.choose(f.ticks, 5); // #5–#6 enthält RUN und ERROR, aber kein auswertbares Intervall.
  assert.match(statsText(f), /#5\s*[–-]\s*#6/);
  assert.match(statsText(f), noRunIntervals);
  assert.match(f.visibleText(), recorderWarning);
  f.sync([], false);
  assert.match(statsText(f), noRunIntervals);
  assert.match(f.visibleText(), recorderWarning);
  assert.equal(f.requests.length, 1);
});

test("DOM-Zyklusstatistik zeigt einen schemaerlaubten Extremabstand mikrosekundengenau in ms", async (t) => {
  const f = fixture(t);
  f.sync();
  await f.start().answer(recording([scan(1, 0), scan(2, 9_007_199_254_740_989)]));
  const text = statsText(f);
  assertStatsWindow(text, 1, 2, 1);
  // Eine Umrechnung per Fließkommadivision würde hier auf ,988 enden.
  const exact = "9.007.199.254.740,989";
  assertStatsValues(f, [exact, exact, exact]);
  assert.match(text, limitLine(1));
});

test("DOM-Zyklusstatistik rundet den Mittelwert großer RUN-Abstände auf ganze Mikrosekunden", async (t) => {
  const f = fixture(t);
  f.sync();
  const high = 9_007_199_254_740_988;
  const samples = [0, 0, 0, high].map((time, i) => scan(i + 1, time));
  await f.start().answer(recording(samples));
  const text = statsText(f);
  assertStatsWindow(text, 1, 4, 3);
  assertStatsValues(f, ["0", "3.002.399.751.580,329", "9.007.199.254.740,988"]);
  assert.match(text, limitLine(1));
});

test("DOM-Zyklusstatistik behält gültige Historie und übernimmt keine Werte bei Stations- und Runtime-Wechseln", async (t) => {
  const f = fixture(t);
  f.sync();
  await f.start().answer(recording(statSeries));
  f.choose(f.T("zoom"), 2);
  const original = statsText(f);
  assertStatsWindow(original, 4, 5, 1);
  const sameStation = (time) => recording([scan(1, 0), scan(2, time)]);
  for (const bad of [sameStation(900000), recording([scan(1, 1), scan(2, 900000)])]) {
    await f.start().answer(bad);
    assert.equal(f.T("status").dataset.error, "true");
    assert.equal(statsText(f), original);
  }
  f.choose(f.T("address"), 6);
  assert.equal(statsText(f), "");
  await f.start().answer(recording(statSeries, { address: 6 }));
  assert.equal(statsText(f), original);
  const replacement = [0, 0, 50000, 150000, 250001].map((time, i) => scan(i + 1, time));
  await f.start().answer(recording(replacement, { address: 6, project_id: ID_B }));
  assertStatsWindow(statsText(f), 4, 5, 1);
  assertStatsValues(f, ["100,001", "100,001", "100,001"]);
  assert.match(statsText(f), limitLine(1));
  f.sync([5, 6], true, true);
  assert.equal(statsText(f), "");
  assert.equal(f.requests.length, 5, "Zustandswechsel lösen keinen Abruf aus");
});

test("SVG: echte Zeitabstände, Einzeltickimpuls, unabhängige Segmentgrenzen und Fehlerlücke", async (t) => {
  const f = fixture(t);
  f.sync();
  // Bei 472 px Viewport liegt die Zeitachse bei X=54..454. 1.000 µs Spanne => 0,4 px/µs.
  // I0-Impuls nur im Tick 2: Start 100 µs -> 94 px, Ende 300 µs -> 174 px (nicht Tickabstand).
  // #4→#5: nur Moduswechsel; #6→#7: nur Generation; #7→#9: gleiche Generation/Modus, aber Fehler dazwischen.
  const samples = [scan(1, 0), scan(2, 100, 1), scan(3, 300, 0, 1), scan(4, 350, 0, 0, "STOP", 1),
    scan(5, 400, 1, 0, "RUN", 1), scan(6, 500, 0, 0, "RUN", 1), scan(7, 625, 1, 1, "RUN", 2),
    gap(8, 2), scan(9, 800, 0, 0, "RUN", 2), scan(10, 900, 1, 0, "STOP", 3), scan(11, 1000, 0, 0, "STOP", 3)];
  await f.start().answer(recording(samples));
  const graphic = f.graphic();
  assert.equal(graphic.getAttribute("width"), "472");
  assert.deepEqual(graphic.querySelectorAll("text").slice(0, 3).map((label) => [label.getAttribute("x"), label.textContent]),
    [["54", "0"], ["254", "0,5"], ["454", "1"]]);
  assert.deepEqual(graphic.querySelectorAll(".trace-lane").map((label) => label.textContent), ["I0", "Q0"]);
  assert.deepEqual(graphic.querySelectorAll(".trace-step").map((node) => node.getAttribute("d")), [
    "M54 41H94V21H174V41M214 21H254V41M414 21H454V41",
    "M54 81H94H174V61M214 81H254M414 81H454",
  ]);
  assert.deepEqual(graphic.querySelectorAll(".trace-break").map((node) => node.getAttribute("d")),
    ["M194 12V94", "M214 12V94", "M304 12V94", "M414 12V94"]);
  assert.deepEqual(graphic.querySelectorAll(".trace-gap").map((node) => ["x", "y", "width", "height"].map((attr) => +node.getAttribute(attr))),
    [[304, 12, 70, 82]]);
  assert.match(f.T("axis").textContent, /0 bis 1\.000 µs.*in ms/);
  assert.match(f.T("info").textContent, /Fehl-Ticks ohne Messwerte: 1.*Ringüberlauf verworfen: 0/);
  assert.equal(f.ticks.children.length, 11);
  assert.equal(f.ticks.selectedIndex, 10);
  f.tap(12); // Beschriftung links neben der Zeitachse ist kein Tick.
  assert.equal(f.ticks.selectedIndex, 10);

  f.tap(95);
  assert.equal(f.ticks.selectedIndex, 1);
  assert.deepEqual(f.bits(), { I0: "1", Q0: "0" });
  assert.match(f.T("tick-info").textContent, /Tick #2.*RUN.*STOP-Generation 0.*100 µs/);
  assert.deepEqual(graphic.querySelectorAll(".trace-cursor-dot").map((node) => [node.getAttribute("cx"), node.getAttribute("cy")]),
    [["94", "21"], ["94", "81"]]);

  f.T("zoom").focus();
  f.key(f.T("zoom"), "Tab");
  assert.equal(f.document.activeElement, f.chart);
  f.key(f.chart, "Tab");
  assert.equal(f.document.activeElement, f.ticks);
  f.key(f.ticks, "ArrowDown");
  assert.equal(f.document.activeElement, f.ticks);
  assert.equal(f.ticks.selectedIndex, 2);
  assert.deepEqual(f.bits(), { I0: "0", Q0: "1" });
  f.choose(f.ticks, 7);
  assert.match(f.T("tick-info").textContent, /Tick #8.*Fehler.*STOP-Generation 2.*Zeit und Signalwerte unbekannt/);
  assert.deepEqual(f.bits(), { I0: "—", Q0: "—" });
  assert.equal(graphic.querySelector(".trace-cursor"), null);
  f.choose(f.T("zoom"), 1);
  assert.equal(f.chart.hidden, true);
  assert.match(f.T("axis").textContent, /Keine gültige Messzeit/);
  f.key(f.ticks, "ArrowDown");
  assert.equal(f.chart.hidden, false);
  assert.equal(f.document.activeElement, f.ticks);
  assert.match(f.T("axis").textContent, /800 bis 800 µs.*Nur eine gültige Zeitposition/);
  assert.equal(f.graphic().querySelector(".trace-step"), null);
  assert.equal(f.requests.length, 1);
});

test("überlaufener Ring bleibt exakt ablesbar, zeitgleiche Ticks werden nicht mehrfach überzeichnet", async (t) => {
  const f = fixture(t);
  f.sync();
  const discarded = 512;
  // 511 Ticks exakt bei 0 µs (abwechselnde I0-Werte), danach 1 s Abstand.
  const samples = Array.from({ length: CAPACITY }, (_, i) => scan(discarded + i + 1,
    i === CAPACITY - 1 ? 1000000 : 0, i % 2, 0));
  await f.start().answer(recording(samples, { discarded }));
  const graphic = f.graphic();
  assert.equal(f.ticks.children.length, CAPACITY);
  assert.match(f.T("info").textContent, /Ticks 513–1\.024 \(512 von 512\).*Fehl-Ticks ohne Messwerte: 0.*Ringüberlauf verworfen: 512/);
  assertStatsWindow(statsText(f), 513, "1\\.024", 511);
  assertStatsValues(f, ["0", "1,957", "1.000"]);
  assert.match(statsText(f), limitLine(1));
  assert.match(f.T("axis").textContent, /0 bis 1\.000\.000 µs.*in s\./);
  assert.ok(Number(graphic.getAttribute("width")) > f.chart.clientWidth, "Breiter Inhalt liegt im lokalen Scrollbereich");
  assert.ok(f.chart.scrollLeft > 0, "Cursor am letzten Tick scrollt das Diagramm lokal");
  assert.equal(graphic.querySelectorAll(".trace-dense").length, 1);
  const steps = graphic.querySelectorAll(".trace-step");
  assert.equal(steps.length, 2);
  for (const step of steps) {
    const path = /^M([\d.]+) \d+H([\d.]+)(?:V\d+)?$/.exec(step.getAttribute("d"));
    assert.ok(path, "Nur eine Verbindung von den zeitgleichen Ticks zur nächsten Zeitposition");
    assert.equal(+path[1], 54);
    assert.equal(+path[2], Number(graphic.getAttribute("width")) - 18);
  }
  const densePoints = graphic.querySelectorAll(".trace-point").flatMap((node) => node.getAttribute("d").match(/h3v4h-3z/g) ?? []);
  assert.equal(densePoints.length, 3, "Nur beobachtete Pegel markieren: I0 zwei, Q0 einen");
  f.ticks.focus();
  f.key(f.ticks, "Home");
  assert.match(f.T("tick-info").textContent, /#513.*0 µs/);
  assert.deepEqual(f.bits(), { I0: "0", Q0: "0" });
  f.key(f.ticks, "ArrowDown");
  assert.match(f.T("tick-info").textContent, /#514.*0 µs/);
  assert.deepEqual(f.bits(), { I0: "1", Q0: "0" });
  assert.equal(f.chart.scrollLeft, 0);
  assert.equal(f.requests.length, 1);
});

test("SVG: dicht aufeinanderfolgende Ticks verlieren weder Impulse noch STOP-Grenzen", async (t) => {
  const f = fixture(t);
  f.sync();
  const end = 1035000;
  const samples = Array.from({ length: CAPACITY }, (_, i) => {
    const seq = i + 1;
    return scan(seq, seq === CAPACITY ? end : i * 1000, +(seq === 2 || seq === 401), 0,
      "RUN", seq >= 400 ? 2 : seq >= 20 ? 1 : 0);
  });
  await f.start().answer(recording(samples));
  const graphic = f.graphic();
  const x = (seq) => 54 + (Number(graphic.getAttribute("width")) - 72) * samples[seq - 1].t_us / end;
  const tolerance = 0.1; // Unterhalb des Abstands zweier Nachbarticks; toleriert SVG-Rundung.
  const near = (a, b) => Math.abs(a - b) < tolerance;
  assert.ok(x(2) - x(1) < 3, "Aufeinanderfolgende Ticks liegen im früheren Kettenaggregationsbereich");

  const breaks = graphic.querySelectorAll(".trace-break").flatMap((node) =>
    [...node.getAttribute("d").matchAll(/M([\d.]+)\s+12\s*V94/g)].map((match) => +match[1]));
  assert.equal(breaks.length, 2);
  for (const seq of [20, 400]) assert.ok(breaks.some((pos) => near(pos, x(seq))), `STOP-Grenze #${seq} bei X=${x(seq)}`);

  const points = [];
  for (const node of graphic.querySelectorAll(".trace-step")) {
    let px, py;
    for (const [, command, a, b] of node.getAttribute("d").matchAll(/([MHV])([\d.]+)(?:\s+([\d.]+))?/g)) {
      if (command === "M") [px, py] = [+a, +b];
      if (command === "H") {
        for (const seq of [20, 400]) {
          const border = x(seq) - tolerance;
          assert.ok(!(px < border && +a >= border), `Keine Verbindung über STOP-Grenze #${seq}`);
        }
        px = +a;
      }
      if (command === "V") py = +a;
      points.push([px, py]);
    }
  }
  for (const node of graphic.querySelectorAll(".trace-point")) {
    for (const [, left, top] of node.getAttribute("d").matchAll(/M([\d.]+)\s+([\d.]+)h3v4h-3z/g)) {
      points.push([+left + 1.5, +top + 2]);
    }
  }
  for (const [seq, y] of [[2, 21], [3, 41], [401, 21], [402, 41]]) {
    assert.ok(points.some(([px, py]) => near(px, x(seq)) && py === y), `I0-Pegel #${seq} bei X=${x(seq)}, Y=${y}`);
  }
  assert.equal(f.ticks.children.length, CAPACITY);
  for (const [seq, value, generation] of [[2, "1", 0], [3, "0", 0], [20, "0", 1], [400, "0", 2], [401, "1", 2], [402, "0", 2]]) {
    f.choose(f.ticks, seq - 1);
    assert.deepEqual(f.bits(), { I0: value, Q0: "0" });
    assert.match(f.T("tick-info").textContent, new RegExp(`#${seq}\\b.*STOP-Generation ${generation}\\b`));
    const cursor = graphic.querySelector(".trace-cursor-dot");
    assert.ok(cursor && near(Number(cursor.getAttribute("cx")), x(seq)), `Cursor #${seq} bei seiner wahren Zeit`);
  }
});

test("leerer Ring und Ticks ohne Zeit bleiben unterscheidbar und erfinden keine SVG-Werte", async (t) => {
  const f = fixture(t);
  f.sync();
  await f.start().answer(recording([]));
  assert.equal(f.T("result").hidden, false);
  assert.equal(f.T("view").hidden, true);
  assert.match(f.T("info").textContent, /Noch keine Ticks/);
  assert.match(statsText(f), noRunIntervals);
  assert.match(statsText(f), /keine Ticks/i);
  assert.equal(f.T("stats").querySelectorAll("dd").length, 0);
  assert.equal(f.graphic(), null);
  await f.start().answer(recording([gap(1), gap(2, 1)]));
  assert.match(statsText(f), noRunIntervals);
  assert.match(statsText(f), /#1\s*[–-]\s*#2/);
  assert.equal(f.T("view").hidden, false);
  assert.equal(f.chart.hidden, true);
  assert.match(f.T("info").textContent, /Fehl-Ticks ohne Messwerte: 2/);
  assert.match(f.T("axis").textContent, /Keine gültige Messzeit/);
  assert.equal(f.graphic(), null);
  assert.deepEqual(f.bits(), { I0: "—", Q0: "—" });
  await f.start().answer(recording([gap(1), gap(2, 1), scan(3, 0, 1, 1, "STOP", 1), gap(4, 1)]));
  assert.match(f.T("axis").textContent, /Fehl-Ticks ohne Zeit am Fensterrand: 2 vorne, 1 hinten/);
  assert.equal(f.chart.hidden, false);
  assert.equal(f.graphic().querySelector(".trace-step"), null);
  assert.equal(f.graphic().querySelector(".trace-cursor"), null);
  f.choose(f.ticks, 2);
  assert.deepEqual(f.bits(), { I0: "1", Q0: "1" });
  assert.match(f.T("tick-info").textContent, /#3.*STOP.*0 µs/);
});

test("ungültige, widersprüchliche und rückläufige Abrufe überschreiben keine gültige Aufnahme", async (t) => {
  const f = fixture(t);
  f.sync();
  const samples = [scan(1, 0, 1, 0), scan(2, 200, 1, 1)];
  await f.start().answer(recording(samples));
  const before = f.result();
  for (const response of [single(), recording([scan(1, 0, 1, 0), scan(2, 200, 0, 1)]), single(1, { address: 6 }),
    { ...recording(samples), project_id: "ungültig" }]) {
    await f.start().answer(response);
    assert.equal(f.T("status").dataset.error, "true");
    assert.match(f.status(), /Ungültige|Veraltete oder widersprüchliche/);
    assert.deepEqual(f.result(), before);
  }
  const http = f.start();
  await http.headers(false);
  assert.equal(http.reads, 0);
  assert.match(f.status(), /konnte nicht abgerufen werden/);
  assert.deepEqual(f.result(), before);
  const malformed = f.start();
  await malformed.headers();
  await malformed.badJSON();
  assert.match(f.status(), /Ungültige/);
  assert.deepEqual(f.result(), before);
  await f.start().fail();
  assert.match(f.status(), /Abruf fehlgeschlagen/);
  assert.deepEqual(f.result(), before);
  // Externer inhaltsgleicher Austausch, vom Status nicht als Projektwechsel erkennbar.
  f.sync();
  assert.deepEqual(f.result(), before);
  await f.start().answer(single(0, { project_id: ID_B }));
  assert.match(f.status(), /Neue Simulator-Runtime erkannt/);
  assert.match(f.T("info").textContent, /Historische Aufnahme · Station 5/);
  assert.equal(f.ticks.children.length, 1);
  assert.deepEqual(f.bits(), { I0: "0", Q0: "0" });
});

for (const address of [5, 6]) {
  test(`Aufnahme läuft bei neuerem Endpunkt ohne Überlappung nicht rückwärts (Station ${address})`, async (t) => {
    const f = fixture(t);
    f.sync();
    await f.start().answer(recording([scan(1, 0), scan(2, 1200, 1, 0, "RUN", 7), gap(3, 8)]));
    if (address !== 5) f.choose(f.T("address"), address);
    const before = f.result();
    const discarded = 30;
    const next = (firstTime, firstGeneration, lastTime = 1800) => recording(
      Array.from({ length: CAPACITY }, (_, i) => scan(discarded + i + 1,
        i === 0 ? firstTime : lastTime, 0, 1, "RUN", i === 0 ? firstGeneration : 8)), { address, discarded });
    for (const [reason, response] of [["Zeit am neuen Fensteranfang", next(1199, 8)],
      ["Zeit bis zum neuen Fensterende", next(1100, 8, 1199)], ["STOP-Generation", next(1200, 7)]]) {
      assert.doesNotThrow(() => parse(response, address), reason);
      await f.start().answer(response);
      assert.equal(f.T("status").dataset.error, "true", reason);
      assert.match(f.status(), /Veraltete oder widersprüchliche/, reason);
      assert.deepEqual(f.result(), before, reason);
    }
    await f.start().answer(next(1200, 8));
    assert.equal(f.T("result").hidden, false);
    assert.match(f.T("info").textContent, new RegExp(`Historische Aufnahme · Station ${address}`));
    assert.deepEqual(f.bits(), { I0: "0", Q0: "1" });
  });
}

test("bei gleichem Endpunkt nach Stationswechsel bleiben Zeit und Generation, nicht die E/A-Werte, vergleichbar", async (t) => {
  const f = fixture(t);
  f.sync();
  await f.start().answer(recording([scan(1, 0), scan(2, 200, 1, 0, "STOP", 2), scan(3, 300, 1, 0, "RUN", 3)]));
  f.choose(f.T("address"), 6);
  const next = (endTime, endGeneration) => recording([scan(1, 0, 0, 1),
    scan(2, 200, 0, 1, "STOP", 2), scan(3, endTime, 0, 1, "RUN", endGeneration)], { address: 6 });
  for (const response of [next(299, 3), next(300, 2)]) {
    assert.doesNotThrow(() => parse(response, 6));
    await f.start().answer(response);
    assert.equal(f.T("status").dataset.error, "true");
    assert.match(f.status(), /Veraltete oder widersprüchliche/);
    assert.equal(f.T("result").hidden, true);
  }
  await f.start().answer(next(300, 3));
  assert.equal(f.T("result").hidden, false);
  assert.deepEqual(f.bits(), { I0: "0", Q0: "1" });
});

test("geänderte überlappende Ticks derselben Station werden auch mit neuerem Endpunkt abgelehnt", async (t) => {
  const f = fixture(t);
  f.sync();
  const samples = [scan(1, 0), scan(2, 100, 1, 1, "STOP", 1), scan(3, 200, 0, 0, "RUN", 2)];
  await f.start().answer(recording(samples));
  const before = f.result();
  const tail = scan(4, 300, 1, 0, "RUN", 2);
  for (const changed of [{ inputs: 0 }, { outputs: 0 }, { t_us: 101 }, { mode: "RUN" }, { stop_generation: 0 }, gap(2, 1)]) {
    const response = recording([samples[0], { ...samples[1], ...changed }, samples[2], tail]);
    assert.doesNotThrow(() => parse(response, 5));
    await f.start().answer(response);
    assert.equal(f.T("status").dataset.error, "true");
    assert.match(f.status(), /Veraltete oder widersprüchliche/);
    assert.deepEqual(f.result(), before);
  }
  await f.start().answer(recording([...samples, tail]));
  assert.equal(f.ticks.children.length, 4);
  assert.deepEqual(f.bits(), { I0: "1", Q0: "0" });
});

const recorderWarning = /Recorder[- ]?fehler|Aufzeichnungsfehler|(?:interner Fehler|Fehler (?:im|bei der)).*(?:Recorder|Aufzeichnung)|(?:Recorder|Aufzeichnung).*(?:intern.*Fehler|gestört)/i;

test("nur ein interner Recorderfehler warnt sichtbar, auch in der historischen Aufnahme", async (t) => {
  const f = fixture(t);
  f.sync();
  const samples = [scan(1, 0, 1), scan(2, 100), gap(3), scan(4, 300, 1), scan(5, 400)];
  await f.start().answer(recording(samples));
  assert.match(f.T("info").textContent, /Fehl-Ticks ohne Messwerte: 1/);
  assert.doesNotMatch(f.visibleText(), recorderWarning, "Normale Messlücken sind keine Recorderfehler");

  const flagged = { ...recording(samples), recorder_error: true };
  await f.start().answer(flagged);
  assert.match(f.visibleText(), recorderWarning);
  assert.equal(f.T("result").hidden, false);
  assert.deepEqual(f.graphic().querySelectorAll(".trace-step").map((node) => node.getAttribute("d")), [
    "M54 21H154V41M354 21H454V41",
    "M54 81H154M354 81H454",
  ], "Keine Linie verbindet die Ticks vor und nach der Recorderlücke");
  f.choose(f.ticks, 2);
  assert.match(f.T("tick-info").textContent, /Zeit und Signalwerte unbekannt/);
  assert.deepEqual(f.bits(), { I0: "—", Q0: "—" });
  await f.start().answer(flagged);
  assert.match(f.visibleText(), recorderWarning, "Auch ein weiterer Abruf mit Flag warnt");
  f.sync([], false);
  assert.match(f.status(), /nicht verbunden.*historische Aufnahme/);
  assert.equal(f.T("result").hidden, false);
  assert.match(f.visibleText(), recorderWarning, "Warnung bleibt in der historischen Ansicht sichtbar");
  f.sync([5, 6], true, true);
  await f.start().answer(recording([], { project_id: ID_B }));
  assert.doesNotMatch(f.visibleText(), recorderWarning, "Eine neue fehlerfreie Runtime erbt die Warnung nicht");
});

test("HTTP 503 meldet Aufnahme als nicht verfügbar wegen Recorderfehler und zeigt keine Rohdetails", async (t) => {
  const f = fixture(t);
  f.sync();
  const unavailable = f.start();
  await unavailable.headers(false, 503);
  const raw = "RecorderRawStack: database corruption in internal fallback";
  await unavailable.body({ error: raw });
  assert.equal(f.T("status").dataset.error, "true");
  assert.match(f.visibleText(), /nicht verfügbar|nicht abrufbar/i);
  assert.match(f.visibleText(), recorderWarning);
  assert.doesNotMatch(f.visibleText(), /RecorderRawStack|database corruption/);
  assert.equal(f.T("result").hidden, true);
  assert.equal(f.graphic(), null);
});

test("Stationswechsel verwirft offene Header, bestätigter Projektwechsel offenen Body auch bei gleicher Adresse", async (t) => {
  const f = fixture(t);
  f.sync([5, 6], true, true);
  await f.start().answer(single());
  const oldHeaders = f.start();
  f.choose(f.T("address"), 6);
  assert.equal(oldHeaders.signal.aborted, true);
  assert.equal(oldHeaders.aborts, 1);
  assert.equal(f.T("result").hidden, true);
  const replacement = f.start();
  await oldHeaders.headers();
  assert.equal(oldHeaders.reads, 0);
  assert.match(f.status(), /für Station 6 wird abgerufen/);
  await replacement.answer(single(1, { address: 6 }));
  const oldBody = f.start();
  await oldBody.headers();
  assert.equal(oldBody.reads, 1);
  f.sync([5, 6], true, true);
  assert.equal(oldBody.signal.aborted, true);
  assert.equal(f.T("address").value, "6");
  assert.equal(f.T("result").hidden, true);
  await f.start().answer(single(0, { address: 6, project_id: ID_B }));
  const stable = [f.result(), f.status()];
  await oldBody.body(single(1, { address: 6 }));
  assert.deepEqual([f.result(), f.status()], stable);
});

test("Tabwechsel löst keinen Abruf aus; Timeout und Verbindungsverlust neutralisieren verspätete Ergebnisse", async (t) => {
  const f = fixture(t);
  f.sync();
  await f.start().answer(single());
  const before = f.result();
  const waiting = f.start();
  await waiting.headers();
  const expire = f.deadline();
  f.tabHidden(true);
  assert.deepEqual(f.result(), before, "Tabwechsel ändert die historische Aufnahme nicht");
  assert.equal(f.requests.length, 2);
  expire();
  assert.equal(waiting.signal.aborted, true);
  assert.equal(waiting.aborts, 1);
  assert.match(f.status(), /Zeitlimit/);
  assert.deepEqual(f.result(), before);
  f.tabHidden(false);
  f.sync();
  assert.equal(f.requests.length, 2, "Kein Nachholen beim Zurückkehren in den Browser-Tab");
  const offline = f.start();
  expire(); // Bereits eingereihte alte Timerfunktion darf den neuen Abruf nicht abbrechen.
  assert.equal(offline.signal.aborted, false);
  f.sync([], false);
  assert.equal(offline.signal.aborted, true);
  assert.equal(f.T("fetch").disabled, true);
  assert.match(f.status(), /nicht verbunden.*historische Aufnahme/);
  await offline.headers();
  assert.equal(offline.reads, 0);
  f.sync();
  await f.start().answer(recording([scan(1, 0, 1), scan(2, 10, 0)]));
  const stable = [f.result(), f.status()];
  await waiting.body(single(0, { project_id: ID_B }));
  assert.deepEqual([f.result(), f.status()], stable);
});
