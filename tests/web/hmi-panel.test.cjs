"use strict";

const assert = require("node:assert/strict");
const { Blob } = require("node:buffer");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { test } = require("node:test");
const { createContext, runInContext } = require("node:vm");
const { htmlDocument } = require("./support/offline-dom.cjs");
const model = require("../../web/hmi-model.js");
const panel = require("../../web/hmi-panel.js");

const read = (file) => readFileSync(join(__dirname, "../..", file), "utf8");
const html = read("web/index.html");
const enc = new TextEncoder();
const example = () => model.decode(enc.encode(read("examples/symbolik.hmi.json")));
const wall = 1_704_067_200_123;
const epoch = "0123456789ab4def8123456789abcdef";
const nextEpoch = "fedcba98765443218876543210fedcba";
const PROJECT_FILE_LIMIT = 65536;
const HMI_FILE_LIMIT = 1048576;
const unavailable = { stations: null, mode: null, readId: null, receivedAt: null, runEpoch: null };
const flush = () => new Promise(setImmediate);

function deferred() {
  let resolve, reject;
  const promise = new Promise((ok, fail) => { resolve = ok; reject = fail; });
  return { promise, resolve, reject };
}

function localFile(payload, { size, name = "symbolik.hmi.json", response } = {}) {
  const data = payload instanceof Uint8Array ? payload : enc.encode(typeof payload === "string" ? payload : model.encode(payload));
  return { name, size: size ?? data.byteLength, reads: 0,
    arrayBuffer() { this.reads++; return response ? response(data.buffer) : Promise.resolve(data.buffer); },
  };
}

function slowFile(payload, name) {
  const handle = deferred();
  let bytes;
  const file = localFile(payload, { name, response: (data) => { bytes = data; return handle.promise; } });
  return { file, async finish(error) {
    assert.equal(file.reads, 1);
    if (error) handle.reject(error); else handle.resolve(bytes);
    await flush();
  } };
}

function freezeTree(value) {
  if (value && typeof value === "object" && !Object.isFrozen(value)) {
    Object.values(value).forEach(freezeTree);
    Object.freeze(value);
  }
  return value;
}

function domState(node) {
  return [node.tagName, node.id, node.value, node.textContent, node.className, node.href,
    node.disabled, node.hidden, node.open, node.checked, [...node.attributes], { ...node.dataset }, node.children.map(domState)];
}

// Die gemeinsame Hilfe parst nur das echte HTML. Fokus, Bubbling, Formular-Default
// und SVG werden ausschließlich hier ergänzt; weder Layout noch ein Netz werden emuliert.
function browserDOM(forbid, follow, simulator) {
  const { root, document } = htmlDocument(html, forbid, follow);
  const events = new EventTarget();
  document.addEventListener = events.addEventListener.bind(events);
  document.removeEventListener = events.removeEventListener.bind(events);
  document.dispatchEvent = events.dispatchEvent.bind(events);
  document.body = root.querySelector("body");
  if (!simulator) document.body.className = "live";
  document.activeElement = document.body;
  document.readyState = "loading";
  document.hidden = false;
  document.querySelectorAll = (selector) => selector.trim().split(/\s+/).reduce(
    (nodes, part) => nodes.flatMap((node) => node.querySelectorAll(part)), [root]);
  document.querySelector = (selector) => document.querySelectorAll(selector)[0] ?? null;

  function contains(node, target) {
    for (let ancestor = target; ancestor; ancestor = ancestor.parentNode) if (ancestor === node) return true;
    return false;
  }

  function enhance(node) {
    node.style = { setProperty(name, value) { this[name] = String(value); } };
    node.classList = {
      contains: (name) => (node.className ?? "").split(/\s+/).includes(name),
      add: (name) => { if (!node.classList.contains(name)) node.className = `${node.className ?? ""} ${name}`.trim(); },
      remove: (name) => { node.className = (node.className ?? "").split(/\s+/).filter((entry) => entry !== name).join(" "); },
    };
    node.removeAttribute = (name) => { node.attributes.delete(name); if (name === "hidden") node.hidden = false; };
    node.toggleAttribute = (name, force = !node.attributes.has(name)) => {
      if (force) node.setAttribute(name, ""); else node.removeAttribute(name);
      if (name === "hidden") node.hidden = force;
      return force;
    };
    node.setSelectionRange = (start, end) => { node.selectionStart = start; node.selectionEnd = end; };
    const dispatch = node.dispatchEvent.bind(node);
    node.dispatchEvent = (event) => {
      if (!event.target) Object.defineProperty(event, "target", { value: node });
      dispatch(event);
      if (event.bubbles && !event.cancelBubble && node.parentNode) node.parentNode.dispatchEvent(event);
      return !event.defaultPrevented;
    };
    node.focus = () => {
      if (node.disabled || node === document.activeElement) return;
      document.activeElement = node;
      node.dispatchEvent(new Event("focus"));
    };
    const remove = node.remove.bind(node);
    node.remove = () => {
      if (node.parentNode && contains(node, document.activeElement)) document.activeElement = document.body;
      remove();
    };
    const replace = node.replaceChildren.bind(node);
    node.replaceChildren = (...children) => {
      if (node !== document.activeElement && contains(node, document.activeElement)) document.activeElement = document.body;
      replace(...children);
    };
    const click = node.click.bind(node);
    node.click = () => {
      if (node.disabled) return;
      if (node.tagName !== "BUTTON") { click(); return; }
      if (!node.dispatchEvent(new Event("click", { bubbles: true, cancelable: true }))) return;
      if ((node.type || "submit") !== "submit") return;
      let form = node.parentNode;
      while (form && form.tagName !== "FORM") form = form.parentNode;
      if (form && form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }))) {
        forbid("Native Formularnavigation")();
      }
    };
    node.children.forEach(enhance);
    return node;
  }

  const create = document.createElement;
  document.createElement = (tag) => {
    if (/^(audio|embed|iframe|img|link|object|script|source|video)$/i.test(tag)) forbid(`Dynamisches Element ${tag}`)();
    return enhance(create(tag));
  };
  document.createElementNS = (namespace, tag) => {
    assert.equal(namespace, "http://www.w3.org/2000/svg");
    return document.createElement(tag);
  };
  enhance(root);
  return { root, document };
}

function fixture(t, { project = example().project, simulator = true, realAdapter = false, setInput } = {}) {
  const effects = [], downloads = [], confirmations = [], listeners = new Set(), urls = new Map();
  let nextUrl = 0;
  let snapshot = freezeTree({ project, error: null, ...unavailable });
  let reads = 0;
  const source = Object.freeze({
    ...(setInput ? { setInput } : {}),
    get() { reads++; return snapshot; },
    subscribe(listener) { listeners.add(listener); return () => listeners.delete(listener); },
  });
  const forbid = (what) => () => { effects.push(what); throw new Error(`Nicht erlaubter Zugriff: ${what}`); };
  const { root, document } = browserDOM(forbid, (anchor) => {
    const blob = urls.get(anchor.href);
    if (!blob || !anchor.download || !/\.hmi\.json$/i.test(anchor.download)) forbid("Navigation oder fremder Download")();
    downloads.push({ blob, name: anchor.download });
  }, simulator);
  const $ = (id) => document.getElementById(id);
  const H = (name) => $(`hmi-${name}`);
  const guards = {
    ...Object.fromEntries(["fetch", "XMLHttpRequest", "WebSocket", "WebTransport", "EventSource", "Worker",
      "SharedWorker", "RTCPeerConnection", "Image", "open", "postMessage", "setInterval", "setTimeout", "requestAnimationFrame"]
      .map((key) => [key, forbid(key)])),
    ...Object.fromEntries(["localStorage", "sessionStorage", "indexedDB", "caches", "location"].map((key) => [key,
      new Proxy({}, { get: forbid(`${key} lesen`), set: forbid(`${key} schreiben`) })])),
    navigator: { onLine: true, sendBeacon: forbid("sendBeacon"), serviceWorker: { register: forbid("serviceWorker") },
      usb: { requestDevice: forbid("USB") }, serial: { requestPort: forbid("Serial") },
      hid: { requestDevice: forbid("HID") }, bluetooth: { requestDevice: forbid("Bluetooth") } },
  };
  const browser = Object.assign(new EventTarget(), guards, {
    document, Blob, TextEncoder, TextDecoder,
    confirm(message) {
      const expected = confirmations.shift();
      if (!expected || !expected.pattern.test(message)) forbid(`Unerwartete Bestätigung: ${message}`)();
      return expected.answer;
    },
    URL: {
      createObjectURL(blob) {
        assert.ok(blob instanceof Blob && blob.size <= model.MAX_BYTES);
        const url = `blob:sentinel-hmi-test/${++nextUrl}`;
        urls.set(url, blob);
        return url;
      },
      revokeObjectURL(url) { assert.ok(urls.delete(url), "Nur erstellte Objekt-URLs freigeben"); },
    },
  });
  document.defaultView = browser;
  const outside = ["programm", "symbols", "mode", "stationen", "hardware", "trace-panel", "save", "run", "stop"].map($);
  for (const id of ["editor", "addresses", "project-file", "save", "export", "import", "run", "stop", "bench-download", "trace-fetch", "open-live"]) {
    for (const name of ["click", "input", "change", "submit"]) $(id).addEventListener(name, forbid(`#${id}:${name}`));
  }
  const outsideState = () => outside.map(domState);
  const before = outsideState();
  t.after(() => {
    assert.deepEqual(effects, [], "HMI: kein Netz/Poll, keine Projekt-, Trace-, Geräte- oder Speicheraktion");
    assert.equal(confirmations.length, 0, "Erwartete Bestätigung fehlt");
    if (!realAdapter) assert.deepEqual(outsideState(), before, "ST-, Simulator-, Trace- und Hardware-DOM bleiben unverändert");
  });

  const scripts = root.querySelectorAll("script");
  const findScript = (name) => scripts.find((tag) => tag.getAttribute("src") === name);
  const run = (context, script) => {
    assert.ok(findScript(script), `Skript fehlt im Simulator: ${script}`);
    runInContext(read(`web/${script}`), context, { filename: `web/${script}` });
  };
  let host;
  if (realAdapter) {
    // Nur der vorhandene Simulator läuft mit synthetischen Antworten und virtueller Uhr.
    // Eigenes HMI-fetch bleibt in dessen VM und auf window jederzeit gesperrt.
    let now = 0, timerId = 0;
    const timers = new Map(), intervals = [], requests = [], pending = [];
    const hostContext = createContext({ window: browser, document, navigator: browser.navigator,
      location: { hostname: "sentinel.invalid" }, performance: { now: () => now },
      Date: class extends Date { static now() { return wall + now; } },
      AbortSignal: { timeout() {} }, Blob, TextDecoder,
      setInterval(fn, ms) { intervals.push({ fn, ms }); },
      setTimeout(fn, ms) { const id = ++timerId; timers.set(id, { fn, at: now + ms }); return id; },
      clearTimeout: (id) => timers.delete(id),
      async fetch(path, { method, body }) {
        requests.push({ path, method });
        if (method !== "GET" || body !== undefined) return forbid(`${method} ${path}`)();
        if (path === "/api/hardware" && requests.filter((request) => request.path === path).length === 1) {
          return { ok: true, json: async () => ({ active: false, stations: [], timestamp: null }) };
        }
        if (path !== "/api/state") return forbid(`${method} ${path}`)();
        const reply = deferred();
        pending.push(reply);
        return { ok: true, json: () => reply.promise };
      },
    });
    run(hostContext, "app.js");
    host = { requests,
      advance(ms, { runTimers = true } = {}) {
        now += ms;
        if (runTimers) for (const [id, timer] of timers) if (timer.at <= now) { timers.delete(id); timer.fn(); }
      },
      start() {
        const prior = requests.length;
        const statePoll = intervals.find((interval) => interval.ms === 750);
        assert.ok(statePoll, "Der vorhandene Simulator muss den Zustands-GET auslösen");
        statePoll.fn();
        assert.deepEqual(requests.slice(prior), [{ path: "/api/state", method: "GET" }]);
      },
      async reply({ stations, mode = "RUN", runEpoch = epoch } = {}) {
        assert.equal(pending.length, 1);
        pending.shift().resolve({ mode, run_epoch: runEpoch, cycle_ms: 0.125, program: project.program,
          symbols: project.symbols, stations: stations ?? project.addresses.map((address) => ({ address, inputs: 1, outputs: 1 })) });
        await flush();
      },
    };
  } else {
    browser.SentinelSimulatorSnapshot = source;
  }
  const context = createContext({ ...guards, window: browser, document, Blob, TextEncoder, TextDecoder, URL: browser.URL });
  for (const file of ["bus-plan.js", "hmi-model.js", "hmi-panel.js"]) run(context, file);

  function visible(node) {
    if (!node || node.disabled) return false;
    for (let ancestor = node; ancestor; ancestor = ancestor.parentNode) if (ancestor.hidden) return false;
    return true;
  }
  function click(node) {
    assert.ok(visible(node), `Bedienelement nicht erreichbar: ${node?.id ?? "fehlt"}`);
    if (node.tagName === "BUTTON" || node.tagName === "SUMMARY") node.focus();
    node.click();
  }
  const press = (key) => click(H(key));
  function field(key, value, { focus = true } = {}) {
    const node = H(key);
    assert.ok(visible(node), `Feld nicht erreichbar: ${key}`);
    if (node.tagName === "SELECT") assert.ok(node.children.some((option) => option.value === String(value) && !option.disabled));
    if (focus) node.focus();
    node.value = value;
    node.dispatchEvent(new Event(node.tagName === "SELECT" ? "change" : "input", { bubbles: true }));
    return node;
  }
  function key(node, name) {
    assert.equal(document.activeElement, node);
    const event = new Event("keydown", { bubbles: true, cancelable: true });
    Object.defineProperty(event, "key", { value: name });
    if (node.dispatchEvent(event) && node.tagName === "BUTTON" && (name === "Enter" || name === " ")) node.click();
  }
  function publish(patch) {
    assert.equal(realAdapter, false);
    snapshot = freezeTree({ ...snapshot, ...patch });
    for (const listener of listeners) listener(); // Adapter-Vertrag: kein Ereignisargument.
  }
  function obs(readId, patch = {}) {
    publish({ error: null, readId, receivedAt: wall + readId, mode: "RUN", runEpoch: epoch,
      stations: snapshot.project.addresses.map((address) => ({ address, inputs: 1, outputs: 1 })), ...patch });
  }
  function pick(file) {
    const input = H("import-file");
    assert.ok(visible(input) && input.type === "file");
    input.files = [file];
    input.dispatchEvent(new Event("change", { bubbles: true }));
    return flush();
  }
  const value = (id) => H(`value-${id}`).textContent;
  const rows = (id = 3) => H(`chart-samples-${id}`).children.map((row) => {
    const [time, bool, mode, gap] = row.children;
    return { id: Number(row.dataset.readId), ms: Date.parse(time.querySelector("time").dateTime),
      bool: bool.textContent, mode: mode.textContent, gap: gap.textContent };
  });
  function plot(id = 3) {
    // Der Fake-DOM spiegelt per setAttribute gesetzte SVG-IDs nicht als .id.
    const svg = H(`tile-${id}`).querySelectorAll("svg").find((node) => node.getAttribute("id") === `hmi-chart-${id}`);
    assert.ok(svg, `Diagramm ${id} fehlt`);
    return svg;
  }
  const splits = (id = 3) => plot(id).querySelectorAll("line").filter((line) => line.getAttribute("class") === "hmi-break");
  const oldRoot = H("root");
  function start() {
    document.readyState = "interactive";
    document.dispatchEvent(new Event("DOMContentLoaded"));
  }
  t.after(() => {
    if (simulator && H("new")) browser.SentinelHMIPanel.mount(oldRoot, browser.SentinelHMIModel,
      browser.SentinelSimulatorSnapshot, browser).destroy();
    assert.equal(urls.size, 0, "Objekt-URLs werden freigegeben");
    assert.equal(listeners.size, 0, "Abonnement wird freigegeben");
  });
  return { $, H, root, browser, document, source, start, host, visible, click, press, key, field, publish, obs, pick,
    value, rows, plot, splits, outsideState, reads: () => reads, subscriptions: () => listeners.size, downloads,
    confirm(pattern, answer = true) { confirmations.push({ pattern, answer }); },
    async importPicture(doc = example()) {
      await pick(localFile(doc));
      assert.ok(visible(H("import-preview")), H("import-status").textContent);
      press("import-accept");
    },
    async download() {
      const prior = downloads.length;
      press("export");
      assert.equal(downloads.length, prior + 1, H("message").textContent);
      const { blob } = downloads.at(-1);
      assert.match(blob.type, /^application\/json;charset=utf-8$/i);
      assert.equal(oldRoot.querySelector("a"), null, "Kein dauerhafter Download-Link");
      return model.decode(new Uint8Array(await blob.arrayBuffer()));
    },
    warns() {
      const event = new Event("beforeunload", { cancelable: true });
      // Natives BeforeUnloadEvent hat im Browser ein beschreibbares returnValue.
      Object.defineProperty(event, "returnValue", { value: "", writable: true });
      browser.dispatchEvent(event);
      return event.defaultPrevented || event.returnValue !== "";
    },
  };
}

function assertUnknown(f) {
  for (const id of [1, 2, 3]) assert.match(f.value(id), /unbekannt/i, `Element ${id}: unbekannt ist weder AUS noch FALSE`);
  assert.match(f.H("runtime").textContent, /Betriebsart: unbekannt/i);
  assert.deepEqual(f.rows(), []);
}

function editableExample(project = example().project) {
  const doc = example();
  doc.project = project;
  doc.items[3].label = "Rückblick verwerfen";
  return doc;
}

test("Simulator-Shell: verlinkt, zugänglich, lokale Defer-Assets und genau ein Mount", (t) => {
  const f = fixture(t);
  const section = f.H("panel");
  const root = f.H("root");
  assert.equal(section.tagName, "SECTION");
  assert.ok(section.classList.contains("panel"));
  assert.equal(section.getAttribute("aria-labelledby"), "hmi-title");
  assert.equal(section.getAttribute("tabindex"), "-1");
  assert.equal(f.H("title").textContent, "HMI-Bild");
  const recipes = f.$("recipes-panel");
  const stations = f.$("stationen");
  assert.ok(recipes && stations);
  assert.equal(section.nextElementSibling, recipes);
  assert.equal(recipes.nextElementSibling, stations);
  assert.ok(f.root.querySelector("nav").querySelectorAll("a").some((link) => link.href === "#hmi-panel" && link.textContent === "HMI-Bild"));
  assert.ok(f.root.querySelectorAll("link").some((link) => link.href === "hmi.css" && link.getAttribute("rel") === "stylesheet"));
  const scripts = f.root.querySelectorAll("script");
  const index = (name) => scripts.findIndex((tag) => tag.getAttribute("src") === name);
  for (const name of ["app.js", "io-map.js", "hmi-model.js", "hmi-panel.js"]) {
    assert.ok(index(name) >= 0);
    assert.notEqual(scripts[index(name)].getAttribute("defer"), null);
  }
  assert.ok(Math.max(index("app.js"), index("io-map.js")) < index("hmi-model.js") && index("hmi-model.js") < index("hmi-panel.js"));
  assert.doesNotMatch(read("web/live.html"), /#hmi-panel|hmi-(?:model|panel)\.js|hmi\.css/);
  assert.equal(root.children.length, 1);
  assert.match(root.textContent, /nicht verfügbar/i);
  assert.equal(f.reads(), 0);
  f.start();
  const newButton = f.H("new");
  assert.equal(newButton.textContent, "Neues Bild");
  assert.ok(f.reads() >= 1, "Nach subscribe muss der Anfangsstand gelesen werden");
  const api = f.browser.SentinelHMIPanel;
  const instance = api.mount(root, f.browser.SentinelHMIModel, f.source, f.browser);
  assert.equal(instance, api.mount(root, f.browser.SentinelHMIModel, f.source, f.browser));
  f.start();
  assert.equal(f.subscriptions(), 1);
  assert.equal(f.H("new"), newButton);
  assert.equal(f.H("view-grid").children.length, 0, "Kein Autoload, auch bei vorhandenem ST-Projekt");
  assert.equal(f.H("export").disabled, true);
  assert.equal(f.warns(), false);
});

test("Kein automatisches Mount außerhalb des Simulators; CommonJS-Mount erhält seine Abhängigkeiten", (t) => {
  const f = fixture(t, { simulator: false });
  f.start();
  assert.equal(f.reads(), 0);
  assert.equal(f.subscriptions(), 0);
  assert.match(f.H("root").textContent, /nicht verfügbar/i);
  const handle = panel.mount(f.H("root"), model, f.source, f.browser);
  try {
    assert.equal(f.H("new").textContent, "Neues Bild");
    assert.equal(f.subscriptions(), 1);
  } finally { handle.destroy(); }
});

test("Entwurf: explizite Bindung, Tastatur-/Klickwahl, Kollision, Änderung, Verschieben und Löschen", async (t) => {
  const project = example().project;
  const f = fixture(t, { project: null });
  f.start();
  f.press("new");
  assert.match(f.H("message").textContent, /gültiger symbolischer ST-Entwurf/i);
  f.publish({ project });
  assert.equal(f.H("editor").hidden, true, "Projektbenachrichtigung öffnet kein Bild");
  f.press("new");
  assert.equal(f.H("editor").hidden, false);
  assert.equal(f.H("view").hidden, true);
  assert.equal(f.H("edit-grid").querySelectorAll("button").length, 32);
  assert.equal(f.H("cell-0-0").tabIndex, 0);
  f.H("cell-0-0").focus();
  f.key(f.H("cell-0-0"), "ArrowRight");
  assert.equal(f.document.activeElement, f.H("cell-1-0"));
  assert.equal(f.H("cell-0-0").tabIndex, -1);
  f.key(f.H("cell-1-0"), "ArrowDown");
  f.key(f.H("cell-1-1"), "Enter");
  assert.equal(f.H("cell-1-1").getAttribute("aria-pressed"), "true");
  assert.equal(f.H("x").value, "1");
  assert.equal(f.H("y").value, "1");
  f.field("type", "display");
  f.field("label", "  Eingang prüfen  ");
  f.field("point", "Start");
  f.press("apply");
  assert.match(f.H("cell-1-1").textContent, /Eingang prüfen/);
  f.press("cell-0-0");
  f.field("type", "button");
  assert.equal(f.H("point").disabled, true);
  assert.match(f.H("button-function").textContent, /Verläufe leeren/);
  f.field("label", "Rückblick zurücksetzen");
  f.press("apply");
  f.press("cell-1-1");
  f.field("x", 0);
  f.field("y", 0);
  f.press("apply");
  assert.match(f.H("form-status").textContent, /belegt/i);
  assert.match(f.H("cell-1-1").textContent, /Eingang prüfen/, "Kollision ändert das Bild nicht");
  f.field("x", 3);
  f.field("y", 7);
  f.field("label", "Startkontrolle");
  f.press("apply");
  assert.match(f.H("cell-1-1").textContent, /frei/i);
  assert.match(f.H("cell-3-7").textContent, /Startkontrolle/);
  assert.deepEqual(await f.download(), { ...example(), items: [
    { id: 1, type: "display", label: "Startkontrolle", x: 3, y: 7, point: "Start" },
    { id: 2, type: "button", label: "Rückblick zurücksetzen", x: 0, y: 0, point: null },
  ] });
  f.confirm(/Element.*löschen/i, false);
  f.press("delete");
  assert.match(f.H("cell-3-7").textContent, /Startkontrolle/);
  f.confirm(/Element.*löschen/i);
  f.press("delete");
  assert.match(f.H("cell-3-7").textContent, /frei/i);
  assert.equal(f.document.activeElement, f.H("cell-3-7"));
  f.press("mode-view");
  assert.equal(f.H("editor").hidden, true);
  assert.equal(f.H("view").hidden, false);
  assert.equal(f.visible(f.H("apply")), false);
  assert.match(f.H("trigger-2").textContent, /Rückblick zurücksetzen/);
  assert.match(f.H("action-2").textContent, /Verläufe leeren/);
});

test("Projektabweichung sperrt Livewerte, nicht den Entwurf oder dessen exakte Exportbindung", async (t) => {
  const doc = example();
  doc.project.addresses.push(9);
  const f = fixture(t, { project: doc.project });
  f.start();
  await f.importPicture(doc);
  f.obs(1);
  assert.equal(f.value(1), "EIN");
  const p = doc.project;
  let readId = 1;
  for (const project of [
    { ...p, addresses: [9, 5] },
    { ...p, program: p.program.replace("Start", "START") },
    { ...p, program: p.program.trimEnd() },
    { ...p, symbols: [...p.symbols].reverse() },
    { ...p, symbols: [{ ...p.symbols[0], name: "START" }, p.symbols[1]] },
  ]) {
    f.publish({ project, ...unavailable });
    // Auch ein neuer, in sich plausibler Live-GET für ein anderes Projekt reicht nicht.
    f.obs(++readId);
    assertUnknown(f);
    assert.match(f.H("binding").textContent, /ander.*ST-Projekt.*Bearbeitung möglich/i);
  }
  f.press("mode-edit");
  f.press("cell-1-0");
  assert.deepEqual(f.H("point").children.map((option) => option.value), ["Start", "Lampe"]);
  f.field("label", "Dateibindung bleibt");
  f.press("apply");
  const saved = await f.download();
  assert.deepEqual(saved.project, p);
  assert.equal(saved.items[1].label, "Dateibindung bleibt");
});

test("Eingangskachel bearbeiten, V2 exportieren und im normalen Simulator nur ablesen", async t => {
  const f = fixture(t);
  f.start();
  f.press("new");
  f.press("cell-0-0");
  f.field("type", "input");
  f.field("label", "Startsignal");
  f.field("point", "Lampe");
  f.press("apply");
  assert.match(f.H("form-status").textContent, /I-Symbol/);
  f.field("point", "Start");
  f.press("apply");
  const picture = await f.download();
  assert.equal(picture.version, 2);
  assert.deepEqual(picture.items, [{ id: 1, type: "input", label: "Startsignal", x: 0, y: 0, point: "Start" }]);
  f.press("mode-view");
  f.obs(1, { inputs: ["Start"] });
  assert.equal(f.value(1), "TRUE");
  for (const key of ["on-1", "off-1"]) assert.equal(f.H(key).disabled, true);
  assert.match(f.H("input-note-1").textContent, /Nur im HMI-Dienst/);
});

test("Eingangstaster prüfen Bild, Freigabe und neueste GET-Kennung auch im Klickhandler", async t => {
  const commands = [];
  const f = fixture(t, { setInput: (...args) => commands.push(args) });
  f.start();
  f.obs(1, { inputs: [] });
  assert.match(f.H("runtime").textContent, /Betriebsart siehe Kopfzeile/);
  const picture = model.decode(enc.encode(read("examples/symbolik.bedienung.hmi.json")));
  await f.importPicture(picture);
  const off = f.H("off-1"), on = f.H("on-1");
  const force = node => node.dispatchEvent(new Event("click"));
  force(off);
  f.obs(2, { inputs: ["Start"] });
  assert.equal(on.disabled, true);
  assert.equal(off.disabled, false);
  f.publish({ refreshing: true });
  assert.equal(off.disabled, true);
  assert.match(f.H("input-note-1").textContent, /Abruf läuft/);
  force(off);
  f.publish({ refreshing: false });
  assert.equal(off.disabled, false);
  force(on);
  off.dispatchEvent(new Event("pointerdown"));
  f.obs(3);
  force(off);
  assert.deepEqual(commands, []);
  f.press("off-1");
  assert.deepEqual(commands, [["Start", false, 3]]);
  f.obs(4, { stations: [{ address: 5, inputs: 0, outputs: 1 }] });
  f.press("on-1");
  assert.deepEqual(commands[1], ["Start", true, 4]);
  f.obs(5, { project: { ...picture.project, program: "Lampe := FALSE;" } });
  force(off);
  f.obs(6, { project: picture.project });
  await f.pick(localFile(picture));
  assert.equal(off.disabled, true);
  force(off);
  f.press("import-accept");
  force(off); // entferntes Element nach Übernahme desselben Bildes
  f.press("mode-edit");
  force(f.H("off-1"));
  f.press("mode-view");
  f.publish(unavailable);
  force(f.H("off-1"));
  assert.equal(commands.length, 2);
});

test("Echte Bildwerte aus vollständigen UInt16-Abbildern; Legacy, Fehler und veraltete IDs sind unbekannt", async (t) => {
  const doc = example();
  doc.project.addresses.push(9);
  doc.project.symbols[0] = { name: "Start", address: 9, port: "I", bit: 15 };
  doc.project.symbols[1].bit = 15;
  const f = fixture(t, { project: doc.project });
  f.start();
  await f.importPicture(doc);
  assertUnknown(f);
  const a = { address: 5, inputs: 0xffff, outputs: 0x8000 };
  const b = { address: 9, inputs: 0x7fff, outputs: 0xffff };
  f.obs(1, { stations: [b, a] }); // Reihenfolge der Zeilen ist nicht die Projektidentität.
  assert.equal(f.value(1), "EIN");
  assert.equal(f.value(2), "FALSE");
  assert.match(f.H("signal-2").textContent, /Start.*S9\.I15/);
  assert.match(f.H("signal-1").textContent, /Lampe.*S5\.Q15/);
  f.obs(2, { stations: [{ ...a, outputs: 0x7fff }, { ...b, inputs: 0x8000 }], mode: "STOP" });
  assert.equal(f.value(1), "AUS");
  assert.equal(f.value(2), "TRUE");
  assert.match(f.H("runtime").textContent, /Betriebsart: STOP/);
  const invalid = [
    { stations: null }, { stations: [a] }, { stations: [a, a] }, { stations: [a, { ...b, address: 7 }] },
    { stations: [a, b, { ...b, address: 7 }] }, { stations: [a, null] }, { stations: [a, { address: 9, inputs: 0 }] },
    ...[-1, 65536, 0.5, "1", NaN].map((outputs) => ({ stations: [a, { ...b, outputs }] })),
    { stations: [a, { ...b, inputs: 65536 }] }, { mode: "PAUSE" }, { error: "Scanfehler" },
    ...[null, "", epoch.toUpperCase(), `${epoch}\n`].map((runEpoch) => ({ runEpoch })),
    ...[null, -1, 0.5, Number.MAX_SAFE_INTEGER + 1].map((receivedAt) => ({ receivedAt })),
    ...[null, 0, 0.5, "99", Number.MAX_SAFE_INTEGER + 1].map((readId) => ({ readId })),
  ];
  let id = 2;
  for (const patch of invalid) {
    f.obs(++id, { stations: [a, b] });
    assert.equal(f.value(1), "EIN");
    f.obs(++id, { stations: [a, b], ...patch });
    assertUnknown(f);
  }
  f.obs(++id, { stations: [a, b] });
  f.publish(unavailable);
  f.obs(id, { stations: [a, b] });
  assertUnknown(f);
  f.obs(id - 1, { stations: [a, b] });
  assertUnknown(f);
  f.obs(++id, { stations: [a, b] });
  assert.equal(f.value(1), "EIN");
  assert.match(f.rows().at(-1).gap, /fehlende|ungültige/i);
  f.publish({ stations: [{ ...a, outputs: 0 }, b] }); // Geänderter Inhalt unter derselben ID.
  assertUnknown(f);
  f.obs(++id, { stations: [a, b] });
  assert.equal(f.value(1), "EIN");
  assert.match(f.rows().at(-1).gap, /fehlende|ungültige/i);
});

test("Trends: je GET ein Punkt mit Empfangszeit, echte Lücken und maximal 64 frische Proben", async (t) => {
  const f = fixture(t);
  f.start();
  f.obs(1);
  await f.importPicture();
  assert.equal(f.value(1), "EIN");
  assert.deepEqual(f.rows(), [], "Ein vorhandenes Abbild wird bei der Übernahme nicht als neue Probe ausgegeben");
  f.obs(2);
  const [first] = f.rows();
  assert.deepEqual(first, { id: 2, ms: wall + 2, bool: "TRUE", mode: "RUN", gap: "—" });
  const details = f.H("chart-details-3");
  const summary = details.querySelector("summary");
  f.click(summary);
  assert.equal(details.open, true);
  const row = f.H("chart-samples-3").children[0];
  f.publish({});
  f.publish({});
  assert.equal(f.H("chart-samples-3").children[0], row);
  assert.deepEqual(f.rows(), [first], "Meldungen und Klicks erzeugen und verlängern keine Beobachtung");
  f.obs(3, { stations: [{ address: 5, inputs: 1, outputs: 0 }] });
  assert.equal(f.rows().at(-1).bool, "FALSE");
  assert.equal(f.rows().at(-1).gap, "—");
  assert.equal(f.document.activeElement, summary, "Frischer GET darf keinen Fokus stehlen");
  assert.equal(f.H("chart-details-3"), details);
  assert.equal(details.open, true);
  f.obs(4, { mode: "STOP" });
  assert.match(f.rows().at(-1).gap, /RUN.*STOP/);
  f.obs(5, { mode: "RUN" });
  assert.match(f.rows().at(-1).gap, /STOP.*RUN/);
  f.obs(6, { runEpoch: nextEpoch });
  assert.match(f.rows().at(-1).gap, /Epoche/i);
  f.obs(7, { runEpoch: nextEpoch, receivedAt: wall - 1 });
  assert.equal(f.rows().at(-1).ms, wall - 1, "Rücksprung nicht glattziehen oder sortieren");
  assert.match(f.rows().at(-1).gap, /Empfangszeit/i);
  f.obs(8, { runEpoch: nextEpoch, receivedAt: wall - 1 });
  assert.equal(f.rows().at(-1).gap, "—", "Gleiche Empfangszeit ist kein Rücksprung");
  f.obs(10, { runEpoch: nextEpoch });
  assert.match(f.rows().at(-1).gap, /fehlende|ungültige/i, "Übersprungene GET-ID ist eine Lücke");
  f.publish(unavailable);
  assertUnknown(f);
  f.obs(11, { runEpoch: nextEpoch });
  assert.match(f.rows().at(-1).gap, /fehlende|ungültige/i, "Entwertung bei fortlaufender GET-ID bleibt eine Lücke");
  assert.deepEqual(f.rows().map(({ id }) => id), [2, 3, 4, 5, 6, 7, 8, 10, 11]);
  assert.equal(f.splits().length, 6);
  assert.equal(f.plot().querySelectorAll("circle").length, 9);
  assert.equal(f.plot().querySelectorAll("path").length + f.plot().querySelectorAll("polyline").length, 0,
    "Die Punktdarstellung zeichnet keine Verbindung über Unterbrechungen");
  for (let id = 12; id <= 80; id++) f.obs(id, { runEpoch: nextEpoch });
  assert.deepEqual(f.rows().map(({ id }) => id), Array.from({ length: 64 }, (_, i) => i + 17));
  assert.equal(f.plot().querySelectorAll("circle").length, 64);
  assert.equal(f.splits().length, 0);
  assert.equal(f.document.activeElement, summary);
});

test("Dichter Trend: 64 Einzelpunkte und 63 getrennte Lücken ohne Interpolation", async (t) => {
  const f = fixture(t);
  f.start();
  await f.importPicture();
  // Gleicher BOOL-Wert: Keine vertikale Staffelung kann zu enge Punkte verstecken.
  for (let id = 1; id <= 64; id++) f.obs(id, { mode: id % 2 ? "RUN" : "STOP" });
  assert.deepEqual(f.rows().map(({ id }) => id), Array.from({ length: 64 }, (_, i) => i + 1));
  const svg = f.plot();
  const [x0, , width, height] = svg.getAttribute("viewBox").trim().split(/\s+/).map(Number);
  const dots = svg.querySelectorAll("circle");
  const gaps = f.splits();
  assert.equal(dots.length, 64);
  assert.equal(gaps.length, 63);
  assert.equal(svg.querySelectorAll("path").length + svg.querySelectorAll("polyline").length, 0);

  // Der Offline-DOM berechnet kein Layout. Mindestmaße und Scrollursprung aus den Deklarationen ableiten.
  const css = read("web/hmi.css");
  const rule = (selector) => {
    const start = css.indexOf(`${selector} {`);
    assert.ok(start >= 0, `CSS-Regel für ${selector}`);
    return css.slice(start, css.indexOf("}", start));
  };
  const minWidth = Number(svg.style.minWidth?.match(/^([\d.]+)px$/)?.[1]);
  const minHeight = Number(rule(":is(.hmi-plot, .hmi-plot-axis)").match(/height:\s*(?:max\()?([\d.]+)px\b/)?.[1]);
  const gapStroke = Number(rule(".hmi-plot .hmi-break").match(/stroke-width:\s*([\d.]+)px\b/)?.[1]);
  const scaleX = minWidth / width;
  const minScale = Math.min(scaleX, minHeight / height);
  let previousRight = x0;
  for (const [i, dot] of dots.entries()) {
    const center = Number(dot.getAttribute("cx"));
    const radius = Number(dot.getAttribute("r"));
    const [left, right] = [center - radius, center + radius];
    assert.ok(2 * radius * minScale >= 3, `Probe ${i + 1}: mindestens 3 CSS-px Durchmesser`);
    assert.ok(left >= x0 && right <= x0 + width, `Probe ${i + 1} liegt ganz im SVG`);
    if (i) {
      const split = Number(gaps[i - 1].getAttribute("x1"));
      const clearance = Math.min(split - previousRight, left - split) * scaleX - gapStroke / 2;
      assert.ok(clearance >= 1, `Lücke vor Probe ${i + 1}: mindestens 1 CSS-px frei neben der Markierung`);
    }
    previousRight = right;
  }
  const viewport = svg.parentNode;
  assert.ok(viewport.classList.contains("hmi-scroll") && viewport.classList.contains("hmi-plot-scroll"));
  assert.match(rule(".hmi-scroll"), /overflow-x:\s*auto\b/);
  assert.match(rule(".hmi-plot-scroll"), /direction:\s*rtl\b/, "Scrollursprung rechts bei der neuesten Probe");
  viewport.scrollLeft = -40;
  f.obs(65);
  assert.equal(f.rows().at(-1).id, 65);
  assert.equal(f.plot().parentNode, viewport);
  assert.equal(viewport.scrollLeft, -40, "Ohne Layout bleibt der bisherige Scrollwert erhalten");
});

// Nur für die Ankerregression: Layout aus den SVG-Attributen und dem aktuellen RTL-Scrollwert ableiten.
function layoutTrend(f, scale) {
  const viewport = f.plot().parentNode;
  const left = 123.5, top = 40, width = 151, height = 96;
  const rect = (x, y, w, h) => ({ x, y, left: x, right: x + w, top: y, bottom: y + h, width: w, height: h });
  const plotWidth = (svg) => Math.max(width, (parseFloat(svg?.style.minWidth) || 0) * scale);
  const clamp = (x) => Math.max(width - viewport.scrollWidth, Math.min(0, x));
  let scrollLeft = 0;
  Object.defineProperties(viewport, {
    clientWidth: { value: width },
    scrollWidth: { get: () => Math.ceil(plotWidth(viewport.querySelector("svg"))) },
    scrollLeft: { get: () => (scrollLeft = clamp(scrollLeft)), set: (x) => { scrollLeft = clamp(x); } },
  });
  viewport.getBoundingClientRect = () => rect(left, top, width, height);

  const create = f.document.createElementNS;
  f.document.createElementNS = (namespace, tag) => {
    const node = create(namespace, tag);
    if (tag === "circle") node.getBoundingClientRect = () => {
      let svg = node.parentNode;
      while (svg && svg.parentNode !== viewport) svg = svg.parentNode;
      if (!svg) return rect(0, 0, 0, 0);
      const [x0, y0, w, h] = svg.getAttribute("viewBox").trim().split(/\s+/).map(Number);
      const [cx, cy, r] = ["cx", "cy", "r"].map((attr) => Number(node.getAttribute(attr)));
      const span = plotWidth(svg), sx = span / w, sy = height / h;
      return rect(left + width - span - viewport.scrollLeft + (cx - x0 - r) * sx,
        top + (cy - y0 - r) * sy, 2 * r * sx, 2 * r * sy);
    };
    return node;
  };
  return viewport;
}

for (const [label, scale, gapsAt] of [["ohne Lücken", 1, []], ["mit wechselnden Lücken", 1.375, [1, 23, 55]]]) {
  test(`Voller Trend ${label}: GET hält denselben sichtbaren Punkt, am rechten Rand folgt er weiter`, async (t) => {
    const f = fixture(t);
    f.start();
    await f.importPicture();
    const viewport = layoutTrend(f, scale);
    const points = () => f.plot().querySelectorAll("circle");
    const ids = () => f.rows().map(({ id }) => id);
    const centerX = (point) => {
      const { left, right } = point.getBoundingClientRect();
      return (left + right) / 2 - viewport.getBoundingClientRect().left;
    };
    const inView = (x) => x >= 0 && x <= viewport.clientWidth;
    let id = 0;
    for (let i = 0; i < 64; i++) {
      id += gapsAt.includes(i) ? 2 : 1;
      f.obs(id);
    }
    assert.equal(f.splits().length, gapsAt.length);
    viewport.scrollLeft = -(viewport.scrollWidth - viewport.clientWidth) / 2;
    const before = viewport.scrollLeft;
    assert.ok(before < 0, "Das Diagramm ist vom rechten Rand weggescrollt");
    const oldIds = ids();
    // SVG und Tabelle zeigen dieselbe Probenfolge; so prüft die Regression die Position
    // unabhängig davon, ob die neue Kennzeichnung am SVG schon vorhanden ist.
    const index = points().findIndex((point, i) => i > 0 && inView(centerX(point)));
    assert.ok(index > 0, "Eine bleibende Probe liegt sichtbar im Viewport");
    const readId = oldIds[index], x = centerX(points()[index]);

    id += gapsAt.length ? 3 : 1;
    f.obs(id);
    assert.deepEqual(ids(), [...oldIds.slice(1), id]);
    assert.equal(f.rows().at(-1).gap === "—", gapsAt.length === 0);
    const samePoint = points()[ids().indexOf(readId)];
    const nextX = centerX(samePoint);
    assert.ok(Math.abs(nextX - x) < 0.01, `GET ${readId} wanderte von X=${x} auf X=${nextX}`);
    viewport.scrollLeft = before;
    assert.ok(Math.abs(centerX(samePoint) - x) > 1, "Nur den alten Scrollwert zu halten würde den Punkt verschieben");
    assert.deepEqual(points().map((point) => point.getAttribute("data-read-id")), ids().map(String));

    viewport.scrollLeft = 0;
    f.obs(++id);
    assert.equal(viewport.scrollLeft, 0, "Am neuesten Ende bleibt der rechte Scrollursprung erhalten");
    const newest = points().at(-1);
    assert.equal(newest.getAttribute("data-read-id"), String(id));
    assert.ok(inView(centerX(newest)), "Die neue Probe erscheint sichtbar am rechten Ende");
  });
}

test("Polls lassen offene Eingaben, Auswahl und Fokus stehen; lokale Taste leert nur HMI-Trends", async (t) => {
  const doc = editableExample();
  doc.items.push({ id: 5, type: "chart", label: "Eingangsverlauf", x: 0, y: 1, point: "Start" });
  const f = fixture(t);
  f.start();
  await f.importPicture(doc);
  f.obs(1, { stations: [{ address: 5, inputs: 0, outputs: 1 }] });
  assert.equal(f.rows()[0].bool, "TRUE");
  assert.equal(f.rows(5)[0].bool, "FALSE");
  f.press("mode-edit");
  f.press("cell-1-0");
  const input = f.field("label", "Offener Text");
  input.setSelectionRange(2, 6);
  const point = f.H("point");
  f.obs(2, { mode: "STOP" });
  f.publish({});
  assert.equal(f.document.activeElement, input);
  assert.equal(f.H("label"), input);
  assert.deepEqual([input.value, input.selectionStart, input.selectionEnd], ["Offener Text", 2, 6]);
  assert.equal(f.H("point"), point);
  assert.equal(point.value, "Start");
  assert.equal(f.H("cell-1-0").getAttribute("aria-pressed"), "true");
  assert.equal(f.warns(), true);
  f.confirm(/Änderungen.*verwerfen/i);
  f.press("mode-view");
  assert.equal(f.warns(), false);
  const trigger = f.H("trigger-4");
  assert.equal(trigger.textContent, "Rückblick verwerfen");
  assert.match(f.$(trigger.getAttribute("aria-describedby")).textContent, /Verläufe leeren/);
  const before = [f.value(1), f.value(2), f.H("runtime").textContent, f.outsideState()];
  f.press("trigger-4");
  assert.deepEqual(f.rows(), []);
  assert.deepEqual(f.rows(5), []);
  assert.deepEqual([f.value(1), f.value(2), f.H("runtime").textContent, f.outsideState()], before);
  assert.equal(f.document.activeElement, trigger);
  assert.match(f.H("message").textContent, /lokale.*Verläufe geleert.*Simulator wurde nicht verändert/i);
  assert.equal(f.warns(), false);
  f.publish({});
  assert.deepEqual(f.rows(), [], "Dieselbe GET-ID darf nach dem Leeren nicht erneut in den Verlauf kommen");
  assert.deepEqual(await f.download(), doc, "Keine Werte, Proben oder Betriebsart in der Bilddatei");
  f.obs(3);
  assert.deepEqual(f.rows().map(({ id, gap }) => [id, gap]), [[3, "—"]]);
  assert.deepEqual(f.rows(5).map(({ id }) => id), [3]);
  f.publish(unavailable);
  assert.ok(f.visible(trigger), "Lokale Taste bleibt ohne bestätigte Simulator-Betriebsart bedienbar");
  f.press("trigger-4");
  f.obs(4);
  assert.deepEqual(f.rows().map(({ id, gap }) => [id, gap]), [[4, "—"]]);
});

test("Import ist explizit, vor dem Lesen begrenzt, strikt und ohne erfundene Vorschauwerte", async (t) => {
  const f = fixture(t);
  f.start();
  await f.importPicture();
  f.obs(1);
  const valid = model.encode(example());
  for (const spelling of ["1.0", "10e-1"]) {
    const raw = valid.replace('"version":1', `"version":${spelling}`).replace('"id":1', `"id":${spelling}`);
    assert.deepEqual(model.decode(enc.encode(raw)), example());
    await f.pick(localFile(raw));
    assert.ok(f.visible(f.H("import-accept")), f.H("import-status").textContent);
    f.press("import-cancel");
  }
  for (const bytes of [
    new Uint8Array([0xff]),
    valid.replace('"version":1', '"version":1,"\\u0076ersion":1'),
    valid.replace('"version":1', '"version":1.00000000000000001'),
    valid.replace('"id":1', '"id":1.00000000000000001'),
    valid.replace('"x":0', '"x":1e-1000'),
    valid.replace('"x":0', '"x":[[[[0]]]]'),
    valid.replace('"point":"Lampe"', '"point":"LAMPE"'),
    valid.replace('"point":"Lampe"', '"point":"Lampe","writable":true'),
  ]) {
    const file = localFile(bytes, { size: 10 }); // Tatsächliche Bytes erneut prüfen, nicht size vertrauen.
    await f.pick(file);
    assert.equal(file.reads, 1);
    assert.match(f.H("import-status").textContent, /nicht eingelesen/i);
    assert.equal(f.visible(f.H("import-accept")), false);
    assert.equal(f.H("view-grid").children.length, 4);
    assert.equal(f.value(1), "EIN");
  }
  const incoming = editableExample();
  incoming.items[0].label = '<img src=x onerror="run()">';
  const current = f.H("tile-1");
  const previewFile = localFile(incoming, { name: "<script>Run</script>.hmi.json" });
  await f.pick(previewFile);
  assert.equal(previewFile.reads, 1);
  assert.ok(f.visible(f.H("import-preview")));
  assert.match(f.H("import-summary").textContent, /<script>Run<\/script>/);
  assert.match(f.H("preview-item-1").textContent, /<img src=x onerror="run\(\)">/);
  assert.equal(f.H("import-preview").querySelector("img"), null);
  assert.equal(f.H("import-preview").querySelector("script"), null);
  assert.equal(f.H("import-preview").querySelector("svg"), null);
  assert.doesNotMatch(f.H("import-grid").textContent, /\b(?:EIN|AUS|TRUE|FALSE|RUN|STOP)\b/);
  assert.equal(f.H("tile-1"), current);
  f.press("import-cancel");
  assert.equal(f.visible(f.H("import-preview")), false);
  assert.equal(f.H("tile-1"), current);
  await f.pick(localFile(incoming));
  f.press("import-accept");
  assert.notEqual(f.H("tile-1"), current);
  assert.equal(f.H("tile-1").querySelector("h4").textContent, incoming.items[0].label);
  assert.equal(f.warns(), false);
});

test("Importgrenze der HMI-Rohdatei: exakt 1 MiB UTF-8, unabhängig vom kleinen V2-Projekt", async (t) => {
  const f = fixture(t);
  f.start();
  const doc = example();
  doc.items[0].label = "Betrieb 🚦";
  const json = JSON.stringify(doc);
  const raw = json + " ".repeat(HMI_FILE_LIMIT - enc.encode(json).byteLength);
  assert.equal(enc.encode(raw).byteLength, HMI_FILE_LIMIT);
  const exact = localFile(raw);
  await f.pick(exact);
  assert.equal(exact.reads, 1);
  assert.ok(f.visible(f.H("import-accept")), f.H("import-status").textContent);
  f.press("import-cancel");

  const over = `${raw} `;
  assert.equal(enc.encode(over).byteLength, HMI_FILE_LIMIT + 1);
  assert.ok(over.length < HMI_FILE_LIMIT, "Eine Zeichenprüfung würde die Überschreitung übersehen");
  for (const [file, reads] of [[localFile(over), 0], [localFile(over, { size: exact.size }), 1]]) {
    await f.pick(file);
    assert.equal(file.reads, reads, "Vor dem Lesen und anhand der tatsächlichen Bytes begrenzen");
    assert.match(f.H("import-status").textContent, /1 MiB/);
    assert.equal(f.visible(f.H("import-accept")), false);
  }
});

test("Projektgrenze: gespeicherte V2-Form bei exakt 64 KiB, Bindung und ST-Text unverändert", async (t) => {
  // Unabhängige Größenreferenz: project_store.py normalisiert den ST-Text vor der
  // Speicherung; V2 schreibt Einrückung 2, Unicode direkt und genau ein Schluss-LF.
  const storedBytes = ({ program, addresses, symbols }) => enc.encode(JSON.stringify({
    version: 2, program: program.replace(/\r\n?/g, "\n"), addresses, symbols,
  }, null, 2) + "\n").byteLength;
  const doc = example();
  doc.project.program = 'Kein kompilierbares ST: "ä🚦"\r\nZeile\rEnde\n';
  doc.project.program += "a".repeat(PROJECT_FILE_LIMIT - storedBytes(doc.project));
  assert.equal(storedBytes(doc.project), PROJECT_FILE_LIMIT);
  assert.deepEqual(model.validate(doc), doc);
  assert.deepEqual(model.decode(enc.encode(model.encode(doc))), doc);
  assert.equal(model.sameProject(doc.project, { ...doc.project, program: doc.project.program.replace(/\r\n?/g, "\n") }), false);

  const f = fixture(t, { project: doc.project });
  f.start();
  await f.importPicture(doc);
  assert.deepEqual((await f.download()).project, doc.project);

  const over = { ...doc, project: { ...doc.project, program: `${doc.project.program}a` } };
  const raw = JSON.stringify(over);
  assert.equal(storedBytes(over.project), PROJECT_FILE_LIMIT + 1);
  assert.ok(enc.encode(raw).byteLength < HMI_FILE_LIMIT, "Nur die V2-Grenze darf hier greifen");
  const projectLimit = /64\s*KiB|65[.,\s]?536/i;
  assert.throws(() => model.validate(over), projectLimit);
  assert.throws(() => model.encode(over), projectLimit);
  assert.throws(() => model.decode(enc.encode(raw)), projectLimit);
  await f.pick(localFile(raw));
  assert.match(f.H("import-status").textContent, projectLimit);
  assert.equal(f.visible(f.H("import-accept")), false);
});

test("Import-Rennen: verspätete Ergebnisse überschreiben weder neuere Auswahl noch Abbruch oder Bearbeitung", async (t) => {
  const f = fixture(t);
  f.start();
  await f.importPicture();
  const late = slowFile(editableExample(), "alt.hmi.json");
  await f.pick(late.file);
  assert.equal(f.visible(f.H("import-accept")), false);
  await f.pick(localFile(example(), { name: "neu.hmi.json" }));
  const afterNewer = f.H("import-summary").textContent;
  assert.match(afterNewer, /neu\.hmi\.json/);
  await late.finish();
  assert.equal(f.H("import-summary").textContent, afterNewer);
  f.press("import-accept");
  const aborted = slowFile(editableExample());
  await f.pick(aborted.file);
  f.press("import-cancel");
  await aborted.finish(new Error("zu spät"));
  assert.match(f.H("import-status").textContent, /abgebrochen/i);
  assert.equal(f.visible(f.H("import-preview")), false);
  f.press("mode-edit");
  f.press("cell-0-0");
  const overwritten = slowFile(editableExample());
  await f.pick(overwritten.file);
  f.field("label", "Neuere lokale Bearbeitung");
  await overwritten.finish();
  assert.equal(f.visible(f.H("import-preview")), false);
  assert.equal(f.H("label").value, "Neuere lokale Bearbeitung");
  f.press("apply");
  const replaced = slowFile(editableExample());
  await f.pick(replaced.file);
  f.confirm(/HMI-Bild.*verwerfen/i);
  f.press("new");
  await replaced.finish();
  assert.equal(f.visible(f.H("import-preview")), false);
  assert.match(f.H("cell-0-0").textContent, /frei/i);
});

for (const stage of ["laufendes Lesen", "offene Vorschau"]) {
  test(`Verläufe leeren lässt ${stage} unberührt`, async (t) => {
    const f = fixture(t);
    f.start();
    await f.importPicture();
    f.obs(1);
    const incoming = editableExample();
    const reading = stage === "laufendes Lesen" ? slowFile(incoming, "ausstehend.hmi.json") : null;
    const file = reading?.file ?? localFile(incoming, { name: "ausstehend.hmi.json" });
    await f.pick(file);
    assert.equal(file.reads, 1);
    assert.equal(f.visible(f.H("import-accept")), !reading);
    const status = f.H("import-status").textContent;
    const previewTile = f.H("preview-item-4");
    const currentTile = f.H("tile-1");
    const input = f.H("import-file");
    const clearedFiles = input.files;
    assert.deepEqual(clearedFiles, [], "Der Dateieingang wird bereits beim Lesestart geleert");
    f.press("trigger-4");
    assert.deepEqual(f.rows(), []);
    assert.equal(f.value(1), "EIN");
    assert.equal(f.H("tile-1"), currentTile);
    assert.equal(f.H("import-status").textContent, status);
    assert.equal(f.H("import-file"), input);
    // Der Test-DOM erzeugt bei jedem Zurücksetzen des Eingabewerts eine neue Dateiliste.
    assert.equal(input.files, clearedFiles, "Verläufe leeren setzt den Dateieingang nicht erneut zurück");
    assert.equal(f.visible(f.H("import-cancel")), true);
    assert.equal(f.H("preview-item-4"), previewTile);
    f.publish({});
    assert.deepEqual(f.rows(), [], "Die aktuelle GET-ID bleibt auch bei laufendem Import verbraucht");
    if (reading) await reading.finish();
    assert.equal(file.reads, 1);
    assert.ok(f.visible(f.H("import-accept")), f.H("import-status").textContent);
    assert.match(f.H("import-summary").textContent, /ausstehend\.hmi\.json/);
    assert.match(f.H("preview-item-4").textContent, /Rückblick verwerfen/);
    f.press("import-accept");
    assert.equal(f.H("trigger-4").textContent, "Rückblick verwerfen");
  });
}

for (const stage of ["laufendes Lesen", "offene Vorschau"]) {
  for (const invalidProject of [false, true]) {
    const reason = invalidProject ? "ungültigem ST-Projekt" : "abgelehnter Ersetzung";
    test(`Neues Bild erhält ${stage} bei ${reason}`, async (t) => {
      const f = fixture(t);
      f.start();
      await f.importPicture();
      f.press("mode-edit");
      f.press("cell-0-0");
      const label = f.field("label", "Nicht übernommen");
      const incoming = editableExample();
      const name = "ausstehend.hmi.json";
      const reading = stage === "laufendes Lesen" ? slowFile(incoming, name) : null;
      const file = reading?.file ?? localFile(incoming, { name });
      await f.pick(file);
      const status = f.H("import-status").textContent;
      const previewTile = f.H("preview-item-4");
      assert.equal(f.visible(f.H("import-accept")), !reading);
      if (invalidProject) {
        f.publish({ project: { ...incoming.project, symbols: [] } });
      } else {
        f.confirm(/HMI-Bild.*verwerfen/i, false);
      }
      f.press("new");
      if (invalidProject) assert.match(f.H("message").textContent, /V2-Symbole/);
      assert.equal(f.H("label"), label);
      assert.equal(label.value, "Nicht übernommen");
      assert.equal(f.H("import-status").textContent, status);
      assert.equal(f.visible(f.H("import-cancel")), true);
      assert.equal(f.visible(f.H("import-accept")), !reading);
      assert.equal(f.H("preview-item-4"), previewTile);
      if (reading) await reading.finish();
      assert.equal(file.reads, 1);
      assert.ok(f.visible(f.H("import-accept")), f.H("import-status").textContent);
      assert.ok(f.H("import-summary").textContent.includes(name));
      f.confirm(/HMI-Bild.*verwerfen/i);
      f.press("import-accept");
      assert.equal(f.H("trigger-4").textContent, "Rückblick verwerfen");
    });
  }
}

test("Verlustschutz für offenes Formular und Bild: Wechsel/Ersetzen bestätigen, Download hebt Warnung nicht auf", async (t) => {
  const f = fixture(t);
  f.start();
  await f.importPicture();
  assert.equal(f.warns(), false);
  f.press("mode-edit");
  f.press("cell-0-0");
  f.field("label", "Nicht übernommen");
  assert.equal(f.warns(), true);
  f.confirm(/Änderungen.*verwerfen/i, false);
  f.press("cell-1-0");
  assert.equal(f.H("label").value, "Nicht übernommen");
  f.confirm(/Änderungen.*verwerfen/i, false);
  f.press("mode-view");
  assert.equal(f.H("editor").hidden, false);
  await f.pick(localFile(editableExample()));
  f.confirm(/HMI-Bild.*verwerfen/i, false);
  f.press("import-accept");
  assert.equal(f.H("label").value, "Nicht übernommen", "Auch ein noch unverändertes Bild schützt ein offenes Formular");
  f.press("import-cancel");
  f.press("export");
  assert.equal(f.downloads.length, 0);
  assert.match(f.H("message").textContent, /offene.*Änderungen/i);
  f.press("apply");
  assert.equal(f.warns(), true);
  assert.equal((await f.download()).items[0].label, "Nicht übernommen");
  assert.match(f.H("message").textContent, /Download.*nicht bestätigen/i);
  assert.equal(f.warns(), true, "Ein Download ist keine Speicherbestätigung");
  f.confirm(/HMI-Bild.*verwerfen/i, false);
  f.press("new");
  assert.match(f.H("cell-0-0").textContent, /Nicht übernommen/);
  await f.pick(localFile(editableExample()));
  assert.ok(f.visible(f.H("import-preview")));
  f.confirm(/HMI-Bild.*verwerfen/i, false);
  f.press("import-accept");
  assert.ok(f.visible(f.H("import-preview")));
  assert.match(f.H("cell-0-0").textContent, /Nicht übernommen/);
  assert.equal(f.warns(), true);
  f.confirm(/HMI-Bild.*verwerfen/i);
  f.press("import-accept");
  assert.equal(f.H("editor").hidden, true);
  assert.equal(f.H("tile-1").querySelector("h4").textContent, "Betrieb");
  assert.equal(f.warns(), false);
});

test("Echter ST-Snapshot: ohne Folge-GET läuft das Abbild nach 1500 ms ab GET-Start ab", async (t) => {
  const f = fixture(t, { realAdapter: true });
  f.start();
  f.host.advance(900);
  await f.host.reply();
  await f.importPicture();
  assert.equal(f.value(1), "EIN");
  f.host.advance(599);
  assert.equal(f.value(1), "EIN");
  f.press("trigger-4"); // Bedienung kurz vor Ablauf darf die Frist nicht verlängern.
  f.host.advance(1);
  assertUnknown(f);
  f.press("trigger-4");
  assert.equal(f.host.requests.length, 2, "Kein neuer GET oder POST aus der HMI");
  f.host.start();
  f.host.advance(1500);
  await f.host.reply();
  assertUnknown(f);
  f.host.start();
  f.host.advance(7);
  await f.host.reply();
  assert.equal(f.value(1), "EIN");
  assert.deepEqual(f.rows(), [{ id: 3, ms: wall + 3007, bool: "TRUE", mode: "RUN", gap: "—" }]);
});

for (const { name, prepare, act, resets = false } of [
  {
    name: "Dateivorschau anzeigen",
    act: async (f) => {
      await f.pick(localFile(editableExample()));
      assert.ok(f.visible(f.H("import-accept")));
    },
  },
  {
    name: "Bild mit passender Bindung übernehmen",
    async prepare(f) { await f.pick(localFile(editableExample())); },
    act(f) {
      f.press("import-accept");
      assert.equal(f.H("trigger-4").textContent, "Rückblick verwerfen");
    },
    resets: true,
  },
  {
    name: "Rasterfeld anklicken",
    prepare(f) { f.press("mode-edit"); },
    act(f) {
      f.press("cell-0-0");
      assert.equal(f.H("cell-0-0").getAttribute("aria-pressed"), "true");
    },
  },
  {
    name: "Betriebsansicht öffnen",
    prepare(f) { f.press("mode-edit"); },
    act(f) {
      f.press("mode-view");
      assert.equal(f.visible(f.H("view")), true);
    },
  },
  {
    name: "Neue Signalkachel anlegen",
    prepare(f) {
      f.press("mode-edit");
      f.press("add");
      f.field("label", "Neue Kachel");
    },
    act(f) {
      f.press("apply");
      assert.match(f.H("tile-5").textContent, /Neue Kachel/);
      assert.match(f.value(5), /unbekannt/i);
    },
  },
  {
    name: "Verläufe leeren",
    act(f) { f.press("trigger-4"); },
    resets: true,
  },
]) {
  test(`Abgelaufener GET vor verspätetem Timer: ${name} zeigt keine alten Werte als frisch`, async (t) => {
    const f = fixture(t, { realAdapter: true });
    f.start();
    await f.host.reply();
    await f.importPicture();
    f.host.start();
    await f.host.reply();
    await prepare?.(f);
    assert.equal(f.value(1), "EIN");
    assert.deepEqual(f.rows().map(({ id }) => id), [2]);
    const requests = f.host.requests.slice();
    f.host.advance(1500, { runTimers: false });
    assert.equal(f.value(1), "EIN", "Der Ablauf-Callback hat das DOM noch nicht aktualisiert");
    await act(f);
    assertUnknown(f);
    assert.match(f.H("binding").textContent, /kein frisches/i);
    assert.deepEqual(f.host.requests, requests, "Lokale Aktion prüft nur den Adapter, ohne zusätzlichen Request");
    f.host.advance(0); // Erst jetzt erhält der alte Ablauf-Callback CPU-Zeit.
    assertUnknown(f);
    f.host.start();
    await f.host.reply({ stations: [{ address: 5, inputs: 0, outputs: 0 }] });
    assert.equal(f.value(1), "AUS");
    assert.deepEqual(f.rows().map(({ id }) => id), resets ? [3] : [2, 3], "Keine doppelte Erfassung derselben GET-ID");
    if (!resets) assert.match(f.rows().at(-1).gap, /fehlende|ungültige/i);
  });
}

test("Echter ST-Snapshot: offline, pagehide und hidden entwerten sofort und sperren laufende GETs", async (t) => {
  const f = fixture(t, { realAdapter: true });
  f.start();
  await f.host.reply();
  await f.importPicture();
  f.host.start();
  await f.host.reply();
  assert.deepEqual(f.rows().map(({ id }) => id), [2]);
  for (const [index, [leave, back]] of [
    [() => f.browser.dispatchEvent(new Event("offline")), () => {}],
    [() => f.browser.dispatchEvent(new Event("pagehide")), () => f.browser.dispatchEvent(new Event("pageshow"))],
    [() => { f.document.hidden = true; f.document.dispatchEvent(new Event("visibilitychange")); },
      () => { f.document.hidden = false; f.document.dispatchEvent(new Event("visibilitychange")); }],
  ].entries()) {
    f.host.start();
    f.host.advance(10);
    leave();
    assertUnknown(f);
    back();
    await f.host.reply();
    assertUnknown(f);
    f.host.start();
    f.host.advance(10);
    await f.host.reply();
    assert.equal(f.value(1), "EIN");
    assert.equal(f.rows().at(-1).id, 4 + 2 * index);
    assert.match(f.rows().at(-1).gap, /fehlende|ungültige/i);
  }
  assert.deepEqual(f.rows().map(({ id }) => id), [2, 4, 6, 8]);
  assert.equal(f.splits().length, 3);
});
