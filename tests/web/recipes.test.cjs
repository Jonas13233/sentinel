"use strict";

const assert = require("node:assert/strict");
const { Blob } = require("node:buffer");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { test } = require("node:test");
const { createContext, Script } = require("node:vm");
const { htmlDocument } = require("./support/offline-dom.cjs");
const model = require("../../web/recipe-model.js");
const panel = require("../../web/recipes.js");

const read = (file) => readFileSync(join(__dirname, "../..", file), "utf8");
const html = read("web/index.html");
const code = Object.fromEntries(["bus-plan.js", "hmi-model.js", "recipe-model.js", "recipes.js"].map((name) =>
  [name, new Script(read(`web/${name}`), { filename: `web/${name}` })]));
const enc = new TextEncoder();
const flush = () => new Promise(setImmediate);
const TOKEN = "00112233445566778899aabbccddeeff";
const NEW_TOKEN = "ffeeddccbbaa99887766554433221100";
const EPOCH = "f00d".repeat(8);
const NEW_EPOCH = "0ddf".repeat(8);
const { version: _version, ...symbolik } = JSON.parse(read("examples/symbolik.json"));
const exampleFile = read("examples/symbolik.recipes.json");
const documentOf = (project, recipes) => ({ format: "sentinel-recipes", version: 1, project, recipes });
const value = (name, state) => ({ name, value: state });

function project() {
  return {
    addresses: [5, 11, 7], program: "Lampe := Start AND Freigabe;\n",
    symbols: [
      { name: "Start", address: 5, port: "I", bit: 0 },
      { name: "Lampe", address: 5, port: "Q", bit: 0 },
      { name: "Freigabe", address: 11, port: "I", bit: 15 },
      { name: "Reserve", address: 11, port: "I", bit: 4 },
    ],
  };
}

const target = () => [value("Start", true), value("Freigabe", false), value("Reserve", true)];
const image = () => [{ address: 5, inputs: 0x0080 }, { address: 11, inputs: 0x8018 }, { address: 7, inputs: 0xffff }];
const changedImage = () => [{ address: 5, inputs: 0x0081 }, { address: 11, inputs: 0x0018 }, { address: 7, inputs: 0xffff }];
const stationRows = (entries) => entries.map((entry) => ({ ...entry, outputs: 0 }));
const absent = { mode: null, stations: null, readId: null, receivedAt: null, runEpoch: null, recipeToken: null };
function stop(p = project(), entries = image()) {
  return { project: p, error: null, mode: "STOP", stations: stationRows(entries), readId: 7,
    receivedAt: 1_704_067_200_123, runEpoch: EPOCH, recipeToken: TOKEN };
}

function deferred() {
  let resolve, reject;
  const promise = new Promise((ok, fail) => { resolve = ok; reject = fail; });
  return { promise, resolve, reject };
}

function localFile(input, { size, name = "lokal.recipes.json", gate } = {}) {
  const bytes = input instanceof Uint8Array ? input : enc.encode(typeof input === "string" ? input : model.encode(input));
  return { name, size: size ?? bytes.byteLength, reads: 0,
    async arrayBuffer() {
      this.reads++;
      if (gate) await gate.promise;
      return bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength);
    },
  };
}

function freezeTree(value) {
  if (value && typeof value === "object" && !Object.isFrozen(value)) {
    Object.values(value).forEach(freezeTree);
    Object.freeze(value);
  }
  return value;
}

function inspectTree(node) {
  return [node.tagName, node.id, node.className, node.textContent, node.value, node.hidden, node.disabled,
    node.open, node.checked, node.href, [...node.attributes], { ...node.dataset }, node.children.map(inspectTree)];
}

function fixture(t, { snapshot = stop(), service = () => true, hasBridge = true, auto = false,
  simulator = true, ready = "loading" } = {}) {
  const forbidden = [], confirmations = [], listeners = new Set(), calls = [], downloads = [], urls = new Map();
  let numberOfUrls = 0, reads = 0, subscriptions = 0;
  let current = freezeTree(snapshot);
  const forbid = (what) => () => { forbidden.push(what); throw new Error(`Nicht erlaubter Zugriff: ${what}`); };
  const { root, document } = htmlDocument(simulator ? html : read("web/live.html"), forbid, (anchor) => {
    const blob = urls.get(anchor.href);
    if (!blob || !/\.recipes\.json$/i.test(anchor.download ?? "")) return forbid("Navigation oder fremder Download")();
    downloads.push({ blob, name: anchor.download });
  });
  const events = new EventTarget();
  document.addEventListener = events.addEventListener.bind(events);
  document.dispatchEvent = events.dispatchEvent.bind(events);
  document.body = root.querySelector("body");
  document.activeElement = document.body;
  document.readyState = ready;
  document.hidden = false;
  document.visibilityState = "visible";
  document.querySelectorAll = (selector) => selector.trim().split(/\s+/).reduce(
    (nodes, part) => nodes.flatMap((node) => node.querySelectorAll(part)), [root]);
  document.querySelector = (selector) => document.querySelectorAll(selector)[0] ?? null;

  function enhance(node) {
    node.classList = { contains: (name) => (node.className ?? "").split(/\s+/).includes(name) };
    node.setSelectionRange = (start, end) => { node.selectionStart = start; node.selectionEnd = end; };
    const dispatch = node.dispatchEvent.bind(node);
    node.dispatchEvent = (event) => {
      if (!event.target) Object.defineProperty(event, "target", { value: node });
      dispatch(event);
      if (event.bubbles && !event.cancelBubble) node.parentNode?.dispatchEvent(event);
      return !event.defaultPrevented;
    };
    const click = node.click.bind(node);
    node.click = () => {
      if (node.tagName !== "BUTTON") return click();
      if (node.disabled || !node.dispatchEvent(new Event("click", { bubbles: true, cancelable: true }))) return;
      if ((node.type || "submit") !== "submit") return;
      let form = node.parentNode;
      while (form && form.tagName !== "FORM") form = form.parentNode;
      if (form && form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }))) forbid("Native Formularnavigation")();
    };
    node.children.forEach(enhance);
    return node;
  }
  enhance(root);
  const create = document.createElement;
  document.createElement = (tag) => {
    if (/^(audio|embed|iframe|img|link|object|script|source|video)$/i.test(tag)) forbid(`Dynamisches Element ${tag}`)();
    return enhance(create(tag));
  };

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
  const source = Object.freeze({
    get() { reads++; return current; },
    subscribe(listener) { subscriptions++; listeners.add(listener); return () => listeners.delete(listener); },
  });
  const bridge = hasBridge ? Object.freeze({ apply(payload) {
    calls.push(structuredClone(payload));
    return service(payload);
  } }) : undefined;
  const browser = Object.assign(new EventTarget(), guards, {
    document, Blob, TextDecoder, TextEncoder,
    SentinelSimulatorSnapshot: source, SentinelRecipeBridge: bridge,
    confirm(message) {
      const expected = confirmations.shift();
      if (!expected || !expected.pattern.test(message)) return forbid(`Unerwartete Bestätigung: ${message}`)();
      return expected.answer;
    },
    URL: {
      createObjectURL(blob) {
        assert.ok(blob instanceof Blob && blob.size <= model.MAX_BYTES);
        const url = `blob:sentinel-recipes-test/${++numberOfUrls}`;
        urls.set(url, blob);
        return url;
      },
      revokeObjectURL(url) { assert.ok(urls.delete(url), "Nur erstellte Objekt-URLs freigeben"); },
    },
  });
  document.defaultView = browser;
  const get = (id) => document.getElementById(id);
  const R = (suffix) => get(`recipes-${suffix}`);
  const panels = ["hmi-panel", "programm", "symbols", "mode", "stationen", "hardware", "trace-panel", "alarm-panel",
    "project-file", "save", "export", "import", "run", "stop", "bench-download", "trace-fetch", "open-live"]
    .map(get).filter(Boolean);
  for (const node of panels) for (const name of ["click", "input", "change", "submit"]) {
    node.addEventListener(name, forbid(`#${node.id}:${name}`));
  }
  const outside = panels.map(inspectTree);
  const context = createContext({ ...guards, window: browser, document, Blob, TextEncoder, TextDecoder, URL: browser.URL });
  for (const script of Object.values(code)) script.runInContext(context);
  let controller;
  if (!auto) controller = browser.SentinelRecipes.mount(R("root"), browser.SentinelRecipeModel, source, bridge, browser);
  const send = (suffix, name) => R(suffix).dispatchEvent(new Event(name, { bubbles: true, cancelable: true }));
  const click = (suffix) => {
    const node = R(suffix);
    assert.ok(node, `Fehlendes Panel-Element: ${suffix}`);
    assert.equal(node.disabled, false, `Unerwartet gesperrt: ${suffix}`);
    for (let ancestor = node; ancestor; ancestor = ancestor.parentNode) assert.equal(ancestor.hidden, false, suffix);
    node.click();
  };
  const type = (text) => { R("name").value = text; send("name", "input"); };
  const check = (i, state) => { R(`value-${i}`).checked = state; send(`value-${i}`, "change"); };
  const pick = (file) => { R("import-file").files = [file]; send("import-file", "change"); };
  const notify = () => { for (const listener of [...listeners]) listener(); };
  t.after(() => {
    controller?.destroy();
    assert.deepEqual(forbidden, [], "Kein Netz, Poll, Storage, Gerätezugriff oder Navigation durch das Rezeptpanel");
    assert.equal(confirmations.length, 0, "Eine erwartete Verlust-/Ersetzen-Bestätigung blieb aus");
    assert.deepEqual(panels.map(inspectTree), outside, "Projekt-, HMI-, Alarm- und Simulatorbedienung bleiben unberührt");
    assert.equal(urls.size, 0, "Download-Objekt-URLs werden spätestens beim Abbau freigegeben");
  });
  return { R, browser, document, calls, downloads, source, bridge, controller, click, send, type, check, pick, notify,
    counts: () => ({ reads, subscriptions, listeners: listeners.size }),
    snapshot: () => current,
    set(next, publish = true) { current = freezeTree(next); if (publish) notify(); },
    next(patch = {}) { this.set({ ...current, readId: current.readId + 1, receivedAt: current.receivedAt + 750, ...patch }); },
    proceed(pattern, answer) { confirmations.push({ pattern, answer }); },
    ready() { document.readyState = "interactive"; document.dispatchEvent(new Event("DOMContentLoaded")); },
    warning() {
      const event = new Event("beforeunload", { cancelable: true });
      // Anders als in Node ist BeforeUnloadEvent.returnValue im Browser beschreibbar.
      Object.defineProperty(event, "returnValue", { value: "", writable: true });
      browser.dispatchEvent(event);
      return event.defaultPrevented;
    },
    names() { return R("select").children.map((node) => node.textContent); },
    select(index) { R("select").value = String(index); send("select", "change"); },
    async load(file) { pick(file); await flush(); },
    async exportDocument() { click("export"); return model.decode(new Uint8Array(await downloads.at(-1).blob.arrayBuffer())); },
  };
}

function add(f, name = "Schichtstart") {
  f.click("add");
  f.type(name);
  f.check(0, true);
  f.check(2, true);
  f.click("save");
}

function visibleDiff(f) {
  return f.R("diff").children.map((row) => row.children.flatMap((cell) => cell.children.map(({ textContent }) => textContent)));
}

function assertUnconfirmed(f) {
  assert.match(f.R("result").textContent, /unbestätigt/i);
  assert.doesNotMatch(f.R("result").textContent, /Serverantwort:/i);
}

test("Simulator lädt das echte Panel einmal nach App und Modell; Live enthält weder Panel noch Assets", (t) => {
  assert.equal(typeof panel.mount, "function");
  const f = fixture(t, { auto: true });
  const live = fixture(t, { auto: true, simulator: false });
  const scripts = f.document.querySelectorAll("script").map((node) => node.getAttribute("src"));
  for (const [first, second] of [["app.js", "recipes.js"], ["bus-plan.js", "recipe-model.js"],
    ["hmi-model.js", "recipe-model.js"], ["recipe-model.js", "recipes.js"]]) {
    assert.ok(scripts.indexOf(first) >= 0 && scripts.indexOf(first) < scripts.indexOf(second), `${first} vor ${second}`);
  }
  for (const name of ["recipe-model.js", "recipes.js"]) assert.equal(scripts.filter((entry) => entry === name).length, 1);
  assert.ok(f.document.querySelectorAll("link").some((node) => node.getAttribute("href") === "recipes.css"));
  assert.equal(f.R("root").parentNode, f.R("panel"));
  assert.equal(f.R("panel").tagName, "SECTION");
  assert.notEqual(f.document.getElementById("hmi-panel"), null);
  assert.equal(f.document.getElementById("hmi-panel").querySelector("#recipes-panel"), null);
  assert.equal(f.counts().subscriptions, 0);
  f.ready();
  const addControl = f.R("add");
  f.ready();
  assert.equal(f.counts().subscriptions, 1);
  const controller = f.browser.SentinelRecipes.mount(f.R("root"), f.browser.SentinelRecipeModel, f.source, f.bridge, f.browser);
  assert.equal(f.R("add"), addControl);
  assert.equal(f.counts().subscriptions, 1);
  controller.destroy();
  assert.equal(f.counts().listeners, 0);
  live.ready();
  assert.equal(live.R("panel"), null);
  assert.equal(live.counts().subscriptions, 0);
  assert.ok([...live.document.querySelectorAll("script"), ...live.document.querySelectorAll("link")].every((node) =>
    !/\b(?:recipes\.(?:js|css)|recipe-model\.js)$/.test(node.getAttribute("src") ?? node.getAttribute("href") ?? "")));
});

test("Lokales Anlegen, Umbenennen, Auswählen, Löschen und Export brauchen weder Bridge noch lokale Freigabe", async (t) => {
  const f = fixture(t, { hasBridge: false, snapshot: { ...stop(), recipeToken: null } });
  f.click("add");
  assert.equal(f.document.activeElement, f.R("name"));
  assert.deepEqual(f.R("signals").children.map((row) => row.textContent), ["StartS5.I0", "FreigabeS11.I15", "ReserveS11.I4"]);
  assert.ok([0, 1, 2].every((i) => f.R(`value-${i}`).checked === false));
  f.type("  Ruhe  ");
  f.click("save");
  assert.deepEqual(f.names(), ["Ruhe"]);
  add(f, "Zweiter Satz");
  f.select(1);
  f.click("edit");
  assert.deepEqual([0, 1, 2].map((i) => f.R(`value-${i}`).checked), [true, false, true]);
  f.type("rUHe");
  f.click("save");
  assert.equal(f.R("form").hidden, false);
  assert.match(f.R("form-status").textContent, /mehrfach|eindeutig/i);
  f.type("Neuer Name 🌱");
  f.click("save");
  assert.deepEqual(f.names(), ["Ruhe", "Neuer Name 🌱"]);
  assert.match(f.R("simulator-status").textContent, /nur lokaler editor.*nicht verfügbar/i);
  assert.equal(f.R("preview").disabled, true);
  assert.equal(f.warning(), true);
  assert.deepEqual(await f.exportDocument(), documentOf(project(), [
    { name: "Ruhe", values: target().map(({ name }) => value(name, false)) },
    { name: "Neuer Name 🌱", values: target() },
  ]));
  assert.match(f.R("local-status").textContent, /nicht bestätigen/i);
  assert.equal(f.warning(), true, "Ein Download räumt den Verlustschutz nicht ab");
  f.select(0);
  f.proceed(/„Ruhe“.*löschen/i, false);
  f.click("delete");
  assert.deepEqual(f.names(), ["Ruhe", "Neuer Name 🌱"]);
  f.proceed(/„Ruhe“.*löschen/i, true);
  f.click("delete");
  assert.deepEqual(f.names(), ["Neuer Name 🌱"]);
  assert.deepEqual(f.calls, []);
});

test("Identische Folge-GETs erhalten Fokus, Eingaben, Caret und Scrollposition; Entwurf bleibt an seiner Projektkopie", async (t) => {
  const f = fixture(t);
  f.click("add");
  const name = f.R("name"), check = f.R("value-2"), scroll = f.R("signals-scroll");
  f.type("Wird bearbeitet");
  name.focus();
  name.setSelectionRange(3, 8);
  f.check(2, true);
  scroll.scrollTop = 90;
  f.next();
  f.next({ ...absent });
  const foreign = { ...project(), program: "Lampe := NOT Start;\n" };
  f.set({ ...stop(foreign), readId: 11 });
  assert.equal(f.R("name"), name);
  assert.equal(f.R("value-2"), check);
  assert.equal(f.document.activeElement, name);
  assert.deepEqual([name.value, name.selectionStart, name.selectionEnd, check.checked, scroll.scrollTop], ["Wird bearbeitet", 3, 8, true, 90]);
  assert.equal(f.warning(), true);
  f.proceed(/entwurf verwerfen/i, false);
  f.click("discard");
  assert.equal(name.value, "Wird bearbeitet");
  f.click("save");
  assert.match(f.R("binding").textContent, /nicht passend/i);
  assert.equal(f.R("preview").disabled, true);
  assert.deepEqual((await f.exportDocument()).project, project());
  f.click("new");
  f.type("Andere Bindung");
  f.proceed(/rezeptdatei.*ersetzen/i, false);
  f.click("save");
  assert.deepEqual(f.names(), ["Wird bearbeitet"]);
  f.proceed(/rezeptdatei.*ersetzen/i, true);
  f.click("save");
  assert.deepEqual((await f.exportDocument()).project, foreign);
  assert.deepEqual(f.calls, []);
});

test("Ohne Opt-in oder bei Graphen bleibt der Editor lokal; fremde Importbindung wird nie still ersetzt", async (t) => {
  const f = fixture(t, { snapshot: { ...stop(), recipeToken: null } });
  add(f);
  assert.match(f.R("simulator-status").textContent, /--local-recipes/);
  assert.equal(f.R("preview").disabled, true);
  f.set({ project: null, error: "Kontaktpläne sind nicht für die ST-E/A-Zuordnung verfügbar.", ...absent });
  assert.match(f.R("simulator-status").textContent, /grafische programme/i);
  await f.load(localFile(exampleFile));
  assert.equal(f.R("import-preview").hidden, false);
  assert.match(f.R("import-binding").textContent, /passt nicht.*nur lokal/i);
  assert.deepEqual(f.names(), ["Schichtstart"]);
  assert.deepEqual(f.R("import-names").children.map((node) => node.textContent), ["Ruhe · 0 TRUE, 1 FALSE", "Startsignal · 1 TRUE, 0 FALSE"]);
  f.proceed(/rezeptdatei ersetzen/i, true);
  f.click("import-accept");
  assert.equal(f.warning(), false);
  assert.deepEqual(f.names(), ["Ruhe", "Startsignal"]);
  assert.equal(f.R("preview").disabled, true);
  f.set(stop());
  assert.equal(f.R("preview").disabled, true);
  const exported = await f.exportDocument();
  assert.deepEqual(exported, JSON.parse(exampleFile));
  f.set(stop(symbolik, [{ address: 5, inputs: 0 }]));
  assert.equal(f.R("preview").disabled, false, "Erst das exakt passende ST-Projekt erlaubt eine Vorprüfung");
  assert.deepEqual(f.calls, []);
});

test("Importvorschau schützt ungespeicherten Entwurf und bestehenden Satz beim Abbrechen und beim Ersetzen", async (t) => {
  const f = fixture(t);
  add(f);
  f.click("edit");
  f.type("Nicht gespeichert");
  f.check(1, true);
  await f.load(localFile(exampleFile));
  assert.equal(f.R("name").disabled, true);
  f.proceed(/ersetzen.*offene Änderungen.*verloren/i, false);
  f.click("import-accept");
  assert.deepEqual(f.names(), ["Schichtstart"]);
  assert.equal(f.R("import-preview").hidden, false);
  f.click("import-cancel");
  assert.equal(f.R("name").disabled, false);
  assert.equal(f.R("name").value, "Nicht gespeichert");
  assert.equal(f.R("value-1").checked, true);
  assert.equal(f.warning(), true);
  await f.load(localFile(exampleFile));
  f.proceed(/ersetzen.*offene Änderungen.*verloren/i, true);
  f.click("import-accept");
  assert.equal(f.R("form").hidden, true);
  assert.equal(f.R("import-preview").hidden, true);
  assert.deepEqual(f.names(), ["Ruhe", "Startsignal"]);
  assert.equal(f.warning(), false);
  assert.deepEqual(f.calls, []);
});

test("Dateirennen: nur die jüngste Auswahl zählt, kein verspätetes Ergebnis nach Abbruch", async (t) => {
  const f = fixture(t);
  const slow = deferred(), cancelled = deferred();
  const old = localFile(exampleFile, { name: "ALT.recipes.json", gate: slow });
  f.pick(old);
  assert.equal(old.reads, 1);
  const incoming = documentOf(project(), [{ name: "<b>Neu</b>", values: target() }]);
  await f.load(localFile(incoming, { name: "NEU.recipes.json" }));
  assert.match(f.R("import-summary").textContent, /NEU\.recipes\.json/);
  assert.match(f.R("import-names").textContent, /<b>Neu<\/b>/);
  slow.resolve();
  await flush();
  assert.match(f.R("import-summary").textContent, /NEU\.recipes\.json/);
  assert.deepEqual(f.names(), ["Kein Rezept"]);
  f.click("import-accept");
  assert.deepEqual(f.names(), ["<b>Neu</b>"]);
  const removed = localFile(exampleFile, { gate: cancelled });
  f.pick(removed);
  assert.equal(removed.reads, 1);
  f.click("import-cancel");
  cancelled.reject(new Error("verspäteter Lesefehler"));
  await flush();
  assert.equal(f.R("import-preview").hidden, true);
  assert.match(f.R("import-status").textContent, /abgebrochen/i);
  assert.deepEqual(f.names(), ["<b>Neu</b>"]);
  assert.deepEqual(f.calls, []);
});

test("Importgrenze wird vor und nach dem Lesen geprüft; ungültige Daten ersetzen nie den lokalen Stand", async (t) => {
  const f = fixture(t);
  add(f);
  const advertised = localFile(exampleFile, { size: model.MAX_BYTES + 1 });
  await f.load(advertised);
  assert.equal(advertised.reads, 0);
  assert.match(f.R("import-status").textContent, /1 MiB/);
  const afterRead = localFile(new Uint8Array(model.MAX_BYTES + 1), { size: 12 });
  await f.load(afterRead);
  assert.equal(afterRead.reads, 1);
  assert.match(f.R("import-status").textContent, /1 MiB.*nach dem Lesen/);
  const malformed = [
    exampleFile.replace('"version": 1', '"version": 1, "version": 1'),
    ...[target().slice(0, 2), [...target(), value("Lampe", true)], [...target()].reverse()].map((values) =>
      JSON.stringify(documentOf(project(), [{ name: "Nicht übernehmen", values }]))),
  ];
  for (const raw of malformed) {
    await f.load(localFile(raw));
    assert.match(f.R("import-status").textContent, /nicht eingelesen/i);
    assert.equal(f.R("import-preview").hidden, true);
    assert.deepEqual(f.names(), ["Schichtstart"]);
    assert.equal(f.warning(), true);
  }
  assert.deepEqual(f.calls, []);
});

test("Vorprüfung zeigt jedes I-Symbol mit Alt→Neu; zweiter Klick sendet nur den unveränderten vollständigen Klickstand", async (t) => {
  const reply = deferred();
  let f;
  f = fixture(t, { service() {
    assert.equal(f.R("preview").disabled, true, "Sperre muss schon innerhalb des Bridge-Aufrufs gelten");
    assert.equal(f.R("apply").disabled, true);
    assert.equal(f.R("import-file").disabled, true);
    return reply.promise;
  } });
  add(f);
  f.click("preview");
  assert.equal(f.R("apply-preview").hidden, false);
  assert.match(f.R("preview-name").textContent, /„Schichtstart“.*2 von 3/);
  assert.match(f.R("apply-preview").textContent, /separat gewählten RUN/);
  assert.deepEqual(visibleDiff(f), [
    ["Start", "S5.I0", "FALSE → TRUE", "Ändert sich"],
    ["Freigabe", "S11.I15", "TRUE → FALSE", "Ändert sich"],
    ["Reserve", "S11.I4", "TRUE → TRUE", "Unverändert"],
  ]);
  assert.deepEqual(f.calls, []);
  const rows = [...f.R("diff").children];
  f.R("apply").focus();
  f.notify();
  f.next();
  assert.equal(f.R("diff").children.length, rows.length);
  rows.forEach((row, i) => assert.equal(f.R("diff").children[i], row));
  assert.equal(f.document.activeElement, f.R("apply"));
  const { reads } = f.counts();
  f.click("apply");
  assert.ok(f.counts().reads > reads, "Der Bestätigungsklick muss source.get() neu abfragen");
  assert.deepEqual(f.calls, [{ expected: project(), run_epoch: EPOCH, recipe_token: TOKEN, inputs: image(), values: target() }]);
  assert.equal(f.R("apply-preview").hidden, true);
  f.send("apply", "click");
  f.send("preview", "click");
  const blockedFile = localFile(exampleFile);
  f.pick(blockedFile);
  assert.equal(blockedFile.reads, 0);
  assert.equal(f.calls.length, 1);
  assert.match(f.R("simulator-status").textContent, /anfrage läuft.*stop/i);
  reply.resolve(true);
  await flush();
  assert.match(f.R("result").textContent, /Serverantwort:.*bestätigt.*keine neue Istwertabfrage/i);
  assert.equal(f.R("preview").disabled, true, "Antwort ersetzt weder den GET noch bestätigt sie eine neue Vorschau");
  assert.equal(f.R("diff").children.length, 0);
  f.next({ runEpoch: NEW_EPOCH, recipeToken: NEW_TOKEN, stations: stationRows(changedImage()) });
  assert.equal(f.calls.length, 1, "Der nächste GET darf nie automatisch senden");
  f.click("preview");
  assert.match(f.R("preview-name").textContent, /0 von 3/);
  assert.equal(visibleDiff(f).filter((row) => row[3] === "Unverändert").length, 3);
  assert.equal(f.calls.length, 1, "Die neue Epoche erfordert wieder den zweiten Klick");
  f.click("apply");
  await flush();
  assert.deepEqual(f.calls[1], { expected: project(), run_epoch: NEW_EPOCH, recipe_token: NEW_TOKEN,
    inputs: changedImage(), values: target() });
  assert.equal(f.calls.length, 2);
});

test("Polls erhalten den Fokus; nur beim Ausblenden der fokussierten Vorprüfung wechselt er zur sichtbaren Simulatorüberschrift", (t) => {
  const f = fixture(t);
  add(f);
  const preview = f.R("apply-preview"), apply = f.R("apply"), heading = f.R("simulator-title");
  f.click("preview");
  assert.equal(preview.hidden, false);
  apply.focus();
  assert.equal(f.document.activeElement, apply);
  f.notify();
  assert.equal(f.document.activeElement, apply, "Wiederholte Meldung verschiebt den Fokus nicht");
  f.next();
  assert.equal(preview.hidden, false);
  assert.equal(f.document.activeElement, apply, "Passender Folge-GET verschiebt den Fokus nicht");

  f.next({ mode: "RUN" });
  assert.equal(preview.hidden, true);
  assert.equal(f.R("preview").disabled, true, "In RUN ist keine neue Vorprüfung möglich");
  assert.equal(heading.tagName, "H3");
  assert.equal(heading.tabIndex, -1, "Überschrift ist programmatisch fokussierbar, aber kein Tabstopp");
  for (let node = heading; node; node = node.parentNode) assert.equal(node.hidden, false);
  assert.equal(f.document.activeElement, heading);

  f.next({ mode: "STOP" });
  f.click("preview");
  assert.equal(preview.hidden, false);
  const outside = f.document.getElementById("programm");
  outside.focus();
  assert.equal(f.document.activeElement, outside);
  f.next({ mode: "RUN" });
  assert.equal(preview.hidden, true);
  assert.equal(f.document.activeElement, outside, "Außerhalb des Panels bleibt der Fokus unverändert");
  assert.deepEqual(f.calls, []);
});

const stationChange = (index, replacement) => ({ stations: stationRows(image()).map((station, i) => i === index ? { ...station, ...replacement } : station) });
for (const [label, patch] of [
  ["RUN", () => ({ mode: "RUN" })],
  ["fehlender Zustandsabruf", () => ({ ...absent })],
  ["geänderte Epoche", () => ({ runEpoch: NEW_EPOCH })],
  ["fehlende Epoche", () => ({ runEpoch: null })],
  ["neues Token bei sonst gleichen Werten (ABA)", () => ({ recipeToken: NEW_TOKEN })],
  ["fehlendes Token", () => ({ recipeToken: null })],
  ["ungültiges Token", () => ({ recipeToken: TOKEN.toUpperCase() })],
  ["fremder ST-Text bei identischer E/A-Zuordnung", () => ({ project: { ...project(), program: "Lampe := Start XOR Freigabe;\n" } })],
  ["geänderte Symbolreihenfolge", () => ({ project: { ...project(), symbols: project().symbols.reverse() } })],
  ["Projektimport oder ungültiger Entwurf", () => ({ error: "Projekt wird bearbeitet", ...absent })],
  ["geänderter unbenannter Eingang", () => stationChange(0, { inputs: 0x0084 })],
  ["geändertes Wort einer unbenannten Station", () => stationChange(2, { inputs: 0xfffe })],
  ["fehlendes Stationswort", () => ({ stations: stationRows(image().slice(0, 2)) })],
  ["doppelte Station", () => stationChange(2, { address: 11 })],
  ["umgeordnete Stationen", () => ({ stations: stationRows(image()).reverse() })],
  ["Eingangsmaske außerhalb uint16", () => stationChange(1, { inputs: 0x10000 })],
  ["negative Eingangsmaske", () => stationChange(1, { inputs: -1 })],
  ["BOOL statt Eingangsmaske", () => stationChange(0, { inputs: true })],
  ["gebrochene Eingangsmaske", () => stationChange(0, { inputs: 1.5 })],
  ["fehlender Zeitstempel", () => ({ receivedAt: null })],
  ["unbeobachtete GET-Lücke", () => ({ readId: 9 })],
]) {
  test(`Bestätigung ohne erneute Vorprüfung sendet nicht: ${label}`, (t) => {
    const f = fixture(t);
    add(f);
    f.click("preview");
    const old = f.snapshot();
    // Der Adapter ändert sich zwischen den zwei Klicks, ohne den Listener vorher aufzurufen.
    f.set({ ...old, readId: 8, receivedAt: old.receivedAt + 750, ...patch() }, false);
    f.click("apply");
    assert.deepEqual(f.calls, []);
    assert.equal(f.R("apply-preview").hidden, true);
    assert.match(f.R("result").textContent, /vorprüfung ungültig/i);
    f.set({ ...old, readId: 10, receivedAt: old.receivedAt + 2250 });
    assert.equal(f.R("apply-preview").hidden, true, "Zurückkehrender passender Zustand darf alte Vorschau nicht reaktivieren");
    assert.equal(f.R("preview").disabled, false);
  });
}

test("Beobachtete GET-Lücke, Auswahl, Rezeptentwurf, Import und Sichtbarkeitswechsel verwerfen Vorschauen", async (t) => {
  const f = fixture(t);
  add(f);
  add(f, "Anderer Satz");
  const valid = f.snapshot();
  const cleared = () => {
    assert.equal(f.R("apply-preview").hidden, true);
    assert.equal(f.R("apply").disabled, true);
    f.send("apply", "click");
    assert.deepEqual(f.calls, []);
  };
  f.click("preview");
  f.set({ ...valid, ...absent });
  f.set({ ...valid, readId: 8 });
  cleared();
  f.click("preview");
  f.select(0);
  cleared();
  f.click("preview");
  f.click("edit");
  cleared();
  f.click("discard");
  cleared();
  f.click("preview");
  await f.load(localFile(exampleFile));
  f.click("import-cancel");
  cleared();
  f.click("preview");
  f.document.hidden = true;
  f.click("apply");
  cleared();
  f.document.hidden = false;
  f.notify();
  f.click("preview");
  f.browser.navigator.onLine = false;
  f.click("apply");
  cleared();
  f.browser.navigator.onLine = true;
  f.notify();
  f.click("preview");
  f.click("preview-cancel");
  cleared();
});

for (const outcome of ["false", "Ablehnung/Timeout", "synchroner Fehler", "kein echtes true"]) {
  test(`Bridge-Ergebnis ${outcome}: unbestätigt, ohne Retry und mit erneuter expliziter Vorprüfung`, async (t) => {
    const pending = deferred();
    const f = fixture(t, { service() {
      if (outcome === "synchroner Fehler") throw new Error("lokaler Fehler");
      return pending.promise;
    } });
    add(f);
    f.click("preview");
    f.click("apply");
    f.send("apply", "click");
    if (outcome === "Ablehnung/Timeout") pending.reject(new DOMException("Zeit abgelaufen", "TimeoutError"));
    else pending.resolve(outcome === "kein echtes true" ? { ok: true } : false);
    await flush();
    assertUnconfirmed(f);
    assert.equal(f.calls.length, 1);
    assert.equal(f.R("preview").disabled, true);
    f.notify();
    assert.equal(f.R("preview").disabled, true);
    f.next();
    f.click("preview");
    assert.equal(f.calls.length, 1);
  });
}

test("Editor und Vorprüfung bleiben bei 256 Eingängen vollständig, einschließlich höchster Bits und letzter Station", async (t) => {
  const addresses = Array.from({ length: 16 }, (_, i) => 5 + i);
  const symbols = addresses.flatMap((address, a) => Array.from({ length: 16 }, (_, bit) =>
    ({ name: `Eingang_${16 * a + bit}`, address, port: "I", bit })));
  const p = { addresses, symbols, program: "S5.Q0 := Eingang_0;\n" };
  const inputs = addresses.map((address) => ({ address, inputs: 0x8000 }));
  const f = fixture(t, { snapshot: stop(p, inputs), service: () => false });
  f.click("add");
  f.type("Vollständiger Satz");
  assert.equal(f.R("signals").children.length, 256);
  assert.match(f.R("signals").children[255].textContent, /Eingang_255.*S20\.I15/);
  f.check(255, true);
  f.click("save");
  f.click("preview");
  assert.equal(visibleDiff(f).length, 256);
  assert.deepEqual(visibleDiff(f)[0], ["Eingang_0", "S5.I0", "FALSE → FALSE", "Unverändert"]);
  assert.deepEqual(visibleDiff(f)[255], ["Eingang_255", "S20.I15", "TRUE → TRUE", "Unverändert"]);
  assert.match(f.R("preview-name").textContent, /15 von 256/);
  f.click("apply");
  assert.equal(f.calls.length, 1);
  assert.deepEqual(f.calls[0], { expected: p, inputs, recipe_token: TOKEN, run_epoch: EPOCH,
    values: symbols.map(({ name }, i) => value(name, i === 255)) });
  await flush();
  assertUnconfirmed(f);
});
