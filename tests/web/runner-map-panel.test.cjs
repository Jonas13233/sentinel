"use strict";

const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { test } = require("node:test");
const { runInNewContext } = require("node:vm");
const { htmlDocument } = require("./support/offline-dom.cjs");

const read = (file) => readFileSync(join(__dirname, "../..", file), "utf8");
const json = (file) => JSON.parse(read(file));
const plan = () => json("examples/et200l-runner.bus.json");
const learning = () => json("examples/lernstation.bus.json");
function draft() {
  const { addresses, program, symbols } = json("examples/symbolik.json");
  return { addresses, program, symbols };
}
const link = (port, bit, symbol, stationId = 2) => ({ stationId, port, bit, symbol });
const exampleLinks = () => [link("I", 3, "Start"), link("Q", 5, "Lampe")];
const mapping = (links = exampleLinks(), project = draft(), bus = plan()) => ({
  format: "sentinel-runner-map", version: 1, plan: bus, project, links,
});
const MAX_BYTES = 2 * 1024 * 1024;
const enc = new TextEncoder();
const flush = () => new Promise(setImmediate);
const change = (node) => node.dispatchEvent(new Event("change"));
const walk = (node) => [node, ...node.children.flatMap(walk)];
const normalized = (text) => text.replace(/\s+/g, " ").trim();
const copy = (value) => JSON.parse(JSON.stringify(value));
function freeze(value) {
  if (value && typeof value === "object") {
    Object.values(value).forEach(freeze);
    Object.freeze(value);
  }
  return value;
}
const bits = ["I", "Q"].flatMap((port) => Array.from({ length: 16 }, (_, bit) => `${port}${bit}`));

function file(payload, { size, name = "sentinel-runner.map.json", readBytes = (buffer) => Promise.resolve(buffer) } = {}) {
  const bytes = enc.encode(typeof payload === "string" ? payload : JSON.stringify(payload));
  return { name, size: size ?? bytes.byteLength, reads: 0,
    arrayBuffer() { this.reads++; return readBytes(bytes.buffer); } };
}

function deferredFile(payload) {
  let finish;
  const selected = file(payload, { readBytes: (buffer) => new Promise((resolve, reject) => {
    finish = (error) => error ? reject(error) : resolve(buffer);
  }) });
  return { selected, async finish(error) {
    assert.equal(selected.reads, 1, "Genau ein wartender lokaler Lesevorgang");
    finish(error);
    await flush();
  } };
}

// Nur der Downloadpfad ist nachgebildet. Kein Dateisystem-Write, Browser, Bus oder Simulator.
class FakeBlob {
  constructor(parts, { type } = {}) {
    this.type = type;
    this.text = parts.map((part) => typeof part === "string" ? part : new TextDecoder().decode(part)).join("");
    this.size = enc.encode(this.text).byteLength;
  }
}

function controlled(initial) {
  let value = initial;
  const listeners = new Set();
  return {
    get: () => value,
    subscribe(listener) { listeners.add(listener); return () => listeners.delete(listener); },
    set(next, notify = true) {
      value = next;
      if (notify) for (const listener of [...listeners]) listener();
    },
  };
}

function visible(node) {
  for (let child = node; child; child = child.parentNode) {
    if (child.hidden || child.getAttribute("aria-hidden") === "true") return false;
    const parent = child.parentNode;
    if (parent?.tagName === "DETAILS" && !parent.open && child.tagName !== "SUMMARY") return false;
  }
  return Boolean(node);
}

function visibleText(node) {
  if (!visible(node)) return "";
  // Der DOM-Stub bietet kein childNodes: Textlücken zwischen Kindknoten bewahren.
  const text = node.textContent;
  let offset = 0, result = "";
  for (const child of node.children) {
    const from = text.indexOf(child.textContent, offset);
    result += text.slice(offset, from) + visibleText(child);
    offset = from + child.textContent.length;
  }
  return result + text.slice(offset);
}

function fixture(t, { project = draft(), currentPlan = plan(), realBus = false, checkFetch } = {}) {
  const sideEffects = [], downloads = [], timers = [], urls = new Map(), confirmations = [];
  let nextUrl = 0, optionalConfirm;
  const forbidden = (what) => () => {
    sideEffects.push(what);
    throw new Error(`Nicht erlaubter Zugriff: ${what}`);
  };
  const sourceState = controlled(null);
  const hardware = controlled(null);
  function source(next, notify = true) {
    const snapshot = { project: next === null ? null : freeze(copy(next)), error: next === null ? "ST-Entwurf nicht verfügbar (Import oder Eingabe)." : null };
    for (const key of ["stations", "mode", "recipeToken", "stamp", "inputs", "outputs"]) {
      Object.defineProperty(snapshot, key, { enumerable: true, get: forbidden(`Simulatordaten: ${key}`) });
    }
    sourceState.set(Object.freeze(snapshot), notify);
  }
  source(project);
  const sourceAdapter = Object.freeze({
    getDraft: sourceState.get, get: forbidden("Simulatorabbild"), subscribe: sourceState.subscribe,
  });
  const busState = controlled(currentPlan === null ? null : freeze(copy(currentPlan)));
  let fixed = currentPlan?.version === 2;
  const fakeBus = Object.freeze({
    getDiagnosisPlan: busState.get,
    onDiagnosisPlanChange: busState.subscribe,
    isFixedPlan: () => fixed,
  });
  function bus(next, notify = true) {
    if (next !== null) fixed = next.version === 2;
    busState.set(next === null ? null : freeze(copy(next)), notify);
  }
  const { root, document } = htmlDocument(read("web/index.html"), forbidden, (anchor) => {
    const blob = urls.get(anchor.href);
    if (!blob || anchor.download !== "sentinel-runner.map.json") return forbidden("Navigation oder fremder Download")();
    downloads.push(blob);
  });
  const $ = (id) => document.getElementById(id);
  const panel = $("runner-map");
  assert.ok(panel, "web/index.html benötigt die statische Wurzel #runner-map");
  function rm(key) {
    const id = `rm-${key}`;
    const matches = panel.querySelectorAll(`#${id}`);
    assert.equal(matches.length, 1, `Genau ein #${id} in #runner-map`);
    assert.equal($(id), matches[0], `#${id} darf nicht außerhalb der Panelwurzel liegen`);
    return matches[0];
  }
  const createElement = document.createElement;
  document.createElement = (tag) => {
    if (/^(audio|embed|form|iframe|img|link|object|script|source|video)$/i.test(tag)) forbidden(`Dynamisches Element ${tag}`)();
    return createElement(tag);
  };
  const globals = {
    ...Object.fromEntries(["fetch", "XMLHttpRequest", "WebSocket", "WebTransport", "EventSource", "Worker",
      "SharedWorker", "RTCPeerConnection", "Image", "open", "postMessage"].map((api) => [api, forbidden(api)])),
    ...Object.fromEntries(["localStorage", "sessionStorage", "indexedDB", "caches", "location"].map((api) => [api,
      new Proxy({}, { get: forbidden(`${api} lesen`), set: forbidden(`${api} schreiben`) })])),
    navigator: { sendBeacon: forbidden("sendBeacon"), serviceWorker: { register: forbidden("serviceWorker") },
      usb: { requestDevice: forbidden("USB") }, serial: { requestPort: forbidden("Serial") },
      hid: { requestDevice: forbidden("HID") }, bluetooth: { requestDevice: forbidden("Bluetooth") } },
  };
  const browser = Object.assign(new EventTarget(), globals, {
    document, Blob: FakeBlob, TextEncoder, TextDecoder, SentinelSimulatorSnapshot: sourceAdapter,
    SentinelRunnerReport: { getTarget: hardware.get, subscribe: hardware.subscribe },
    confirm(message) {
      const expected = confirmations.shift() ?? optionalConfirm;
      if (!expected?.pattern.test(message)) return forbidden("Unerwartete Bestätigung")();
      expected.during?.();
      return expected.answer;
    },
    URL: {
      createObjectURL(blob) {
        assert.ok(blob instanceof FakeBlob);
        assert.ok(blob.size <= MAX_BYTES, "Kein Download über 2 MiB");
        const url = `blob:sentinel-runner-map-test/${++nextUrl}`;
        urls.set(url, blob);
        return url;
      },
      revokeObjectURL(url) { assert.ok(urls.delete(url), "Nur erstellte Objekt-URLs freigeben"); },
    },
    setTimeout(callback) { timers.push(callback); return timers.length; },
  });
  if (checkFetch) {
    browser.fetch = checkFetch;
    browser.AbortSignal = { timeout: (ms) => ({ ms }) };
  }
  if (!realBus) browser.SentinelBusPanel = fakeBus;
  const documentEvents = new EventTarget();
  document.defaultView = browser;
  document.readyState = "interactive";
  document.addEventListener = documentEvents.addEventListener.bind(documentEvents);
  document.removeEventListener = documentEvents.removeEventListener.bind(documentEvents);
  for (const id of ["editor", "addresses", "project-file", "save", "export", "import", "run", "stop", "bench-download", "open-live"]) {
    assert.ok($(id), `Vorhandener Fremdbereich: #${id}`);
    for (const event of ["click", "input", "change", "submit"]) $(id).addEventListener(event, forbidden(`#${id}:${event}`));
  }
  const outside = ["programm", "symbols", "mode", "stationen", "hardware"].map($);
  const state = (node) => [node.tagName, node.id, node.value, node.textContent, node.className,
    node.disabled, node.hidden, node.open, [...node.attributes], { ...node.dataset }, node.children.map(state)];
  const untouched = outside.map(state);
  t.after(() => {
    for (const callback of timers.splice(0)) callback();
    assert.equal(urls.size, 0, "Objekt-URLs freigeben");
    assert.deepEqual(sideEffects, [], "Kein Fremdzugriff und keine Signal-Auswertung");
    assert.equal(confirmations.length, 0, "Erwartete Bestätigung fehlt");
    assert.deepEqual(outside.map(state), untouched, "ST-, Simulator- und Hardware-DOM nicht verändern");
  });

  const scripts = ["bus-plan.js", ...(realBus ? ["bus-panel.js", "io-map.js", "io-map-panel.js"] : []),
    "hmi-model.js", "runner-map.js", "runner-map-panel.js"];
  // Bewusst nicht app.js (oder andere nicht benötigte Skripte) ausführen.
  const tags = root.querySelectorAll("script");
  for (const [first, second] of [["bus-plan.js", "runner-map.js"], ["hmi-model.js", "runner-map.js"],
    ["runner-map.js", "runner-map-panel.js"], ["bus-panel.js", "runner-map-panel.js"], ["app.js", "runner-map-panel.js"]]) {
    const refs = [first, second].map((file) => {
      const matches = tags.filter((tag) => tag.getAttribute("src")?.replace(/^\//, "") === file);
      assert.equal(matches.length, 1, `Genau eine Scriptreferenz für ${file}`);
      const [tag] = matches;
      assert.notEqual(tag.getAttribute("defer"), null, `${file} erst nach Aufbau des statischen DOM ausführen`);
      return tags.indexOf(tag);
    });
    assert.ok(refs[0] < refs[1], `${first} muss vor ${second} geladen werden`);
  }
  const context = { ...globals, document, window: browser, TextEncoder, TextDecoder, Blob: FakeBlob, URL: browser.URL };
  const localScript = (name) => read(`web/${name}`);
  const code = scripts.map((name) => {
    if (name !== "io-map-panel.js") return localScript(name);
    // Nur das alte Lernpanel darf das (hier leere) Simulator-Abbild abfragen.
    return `{
      const runnerSource = window.SentinelSimulatorSnapshot;
      window.SentinelSimulatorSnapshot = {
        get() { const { project, error } = runnerSource.getDraft(); return { project, error, stations: null, mode: null }; },
        subscribe: runnerSource.subscribe,
      };
      ${localScript(name)}
      window.SentinelSimulatorSnapshot = runnerSource;
    }`;
  });
  runInNewContext(code.join("\n;\n"), context, { filename: "SENTINEL Runner-Mapping offline" });
  documentEvents.dispatchEvent(new Event("DOMContentLoaded"));
  assert.equal(typeof browser.SentinelRunnerMapPanel?.mount, "function", "Browser-API und automatischer Mount");
  assert.ok(Object.isFrozen(browser.SentinelRunnerMap));
  assert.equal(browser.SentinelRunnerMap.MAX_BYTES, MAX_BYTES);
  for (const key of ["new", "recheck", "station", "symbol", "assign", "remove", "status", "links", "download", "file", "apply", "cancel"]) rm(key);
  assert.equal(rm("station").tagName, "SELECT");
  assert.equal(rm("symbol").tagName, "SELECT");
  assert.equal(rm("file").type, "file");

  const enabled = (key) => { const node = rm(key); return visible(node) && !node.disabled; };
  function click(node) {
    assert.ok(node && visible(node) && !node.disabled, `Nicht bedienbar: ${node?.id ?? node?.textContent ?? "fehlt"}`);
    node.click();
  }
  const press = (key) => click(rm(key));
  const force = (key) => rm(key).dispatchEvent(new Event("click", { cancelable: true }));
  function choose(key, value) {
    const node = rm(key);
    assert.ok(enabled(key), `#rm-${key} muss wählbar sein`);
    assert.ok(node.children.some((item) => item.value === value && !item.disabled), `${value} fehlt in #rm-${key}`);
    node.value = value;
    change(node);
  }
  const tiles = () => panel.querySelectorAll("button").filter((button) => button.dataset.rmBit ?? button.getAttribute("data-rm-bit"));
  function tile(key) {
    const matches = tiles().filter((button) => (button.dataset.rmBit ?? button.getAttribute("data-rm-bit")) === key && visible(button));
    assert.equal(matches.length, 1, `Sichtbare Kachel für ${key}`);
    return matches[0];
  }
  const select = (bit, symbol) => { click(tile(bit)); if (symbol) choose("symbol", symbol); };
  async function pick(selected, input = rm("file")) {
    input.files = [selected];
    change(input);
    await flush();
  }
  const count = () => downloads.length;
  function downloaded(previous, action = () => press("download")) {
    action();
    assert.equal(count(), previous + 1, "Genau eine lokale Zuordnungsdatei herunterladen");
    assert.match(downloads.at(-1).type, /^application\/json(?:\s*;|$)/i);
    return JSON.parse(downloads.at(-1).text);
  }
  function optional(pattern, action, during, answer = true) {
    optionalConfirm = { pattern, answer, during };
    try { return action(); } finally { optionalConfirm = undefined; }
  }
  function rescue() {
    const action = walk(panel).find((node) => /^(A|BUTTON)$/.test(node.tagName) && visible(node) && !node.disabled
      && /alt(?:en|er|em|e)?\s+(?:Stand|Zuordnung)/i.test(node.getAttribute("aria-label") || node.textContent)
      && /rett|herunterlad|download|export|speicher/i.test(node.getAttribute("aria-label") || node.textContent));
    assert.ok(action, "Explizite Aktion zum Retten des alten Stands");
    return downloaded(count(), () => optional(/alt(?:en|er|em|e)?\s+(?:Stand|Zuordnung)|ursprünglich/i, () => click(action)));
  }
  function warns() {
    const event = new Event("beforeunload", { cancelable: true });
    Object.defineProperty(event, "returnValue", { value: "", writable: true });
    browser.dispatchEvent(event);
    return event.defaultPrevented || String(event.returnValue) !== "";
  }
  return { $, panel, document, rm, press, force, enabled, click, choose, tile, tiles, select, pick, source, bus, downloaded,
    hardware: hardware.set, browser,
    count, rescue, warns, confirm(pattern, answer = true, during) { confirmations.push({ pattern, answer, during }); },
    apply() { optional(/übernehm|ersetz|verwerf|überschreib/i, () => press("apply")); },
    recheck() { optional(/prüf|aktivier|bestätig|verbind/i, () => press("recheck")); },
    currentPlan: () => copy(browser.SentinelBusPanel.getDiagnosisPlan()),
  };
}

function locked(f) {
  for (const key of ["assign", "remove", "apply"]) assert.equal(f.enabled(key), false, `#rm-${key} ist gesperrt`);
  assert.equal(f.tiles().some((node) => visible(node) && !node.disabled), false, "Keine alten Kanäle sind editierbar");
  assert.match(f.rm("status").textContent, /gesperrt|alt(?:en|er|em|e)?\s+Stand|veraltet/i);
}

function assertPairs(node, ...pairs) {
  const texts = walk(node).filter(visible).map((child) => normalized(visibleText(child)));
  for (const [runner, symbol, simulator, stationId] of pairs) {
    const candidates = texts.filter((text) => [runner, symbol, simulator].every((value) => text.includes(value)));
    const pair = candidates.reduce((shortest, text) => !shortest || shortest.length > text.length ? text : shortest, "");
    assert.ok(pair, `Sichtbares Zuordnungspaar: ${runner} ↔ ${symbol} (${simulator})`);
    if (stationId !== undefined) {
      const station = new RegExp(`\\b${stationId}\\b`);
      assert.ok(candidates.some((text) => station.test(text) && pairs.every(([, other, , otherId]) =>
        otherId === stationId || !text.includes(other))), `Stations-ID für ${runner}`);
    }
    for (const [, other] of pairs) {
      if (other !== symbol) assert.ok(!pair.includes(other), `Zuordnungspaar für ${symbol} muss von ${other} unterscheidbar sein`);
    }
  }
}

const examplePairs = [["S9.I3", "Start", "S5.I0", 2], ["S9.Q5", "Lampe", "S5.Q0", 2]];

test("Runner-Modell: exportierte API, exakte Referenzen, tiefe Snapshots und Beispiel", () => {
  const model = require("../../web/runner-map.js");
  const panel = require("../../web/runner-map-panel.js");
  const hmi = require("../../web/hmi-model.js");
  assert.ok(Object.isFrozen(model));
  assert.equal(typeof panel.mount, "function");
  assert.equal(typeof hmi.snapshotProject, "function");
  assert.equal(model.MAX_BYTES, MAX_BYTES);
  const example = json("examples/et200l-runner.map.json");
  assert.deepEqual(example, mapping());
  assert.deepEqual(model.decode(enc.encode(read("examples/et200l-runner.map.json")), plan(), draft()), example);
  const p = plan(), project = draft();
  project.addresses.push(6);
  project.program = "IF ???\r\n (* Größe *)\r\n";
  project.symbols.reverse();
  p.stations.reverse();
  const input = mapping(exampleLinks().reverse(), project, p);
  const expected = copy(input);
  const empty = model.create(p, project);
  const validated = model.validate(input);
  const reorder = (value) => Array.isArray(value) ? value.map(reorder) : value && typeof value === "object"
    ? Object.fromEntries(Object.entries(value).reverse().map(([key, child]) => [key, reorder(child)])) : value;
  const decoded = model.decode(enc.encode(JSON.stringify(reorder(input))), reorder(p), reorder(project));
  assert.equal(model.encode(reorder(input)), model.encode(validated), "Schlüssel kanonisch, Listenreihenfolge exakt");
  p.types[0].config[0] = 0;
  p.stations[0].address = 10;
  project.addresses[0] = 4;
  project.symbols[0].name = "NeuerName";
  project.program = "ersetzt";
  input.links[0].bit = 15;
  assert.deepEqual(empty, { ...expected, links: [] });
  assert.deepEqual(validated, expected);
  assert.deepEqual(decoded, expected);
  const expectedChannels = bits.map((key) => ({ stationId: 2, address: 9, port: key[0], bit: Number(key.slice(1)),
    symbol: { I3: "Start", Q5: "Lampe" }[key] ?? null }));
  assert.deepEqual(model.channels(decoded, 2), expectedChannels);
  assert.ok(model.channels(decoded, 1).every(({ symbol }) => symbol === null), "Gleiche Adresse ist keine Zuordnung");
});

test("Runner-Modell: nur gültiger Festplan, exakt symbolischer ST-Entwurf und gültige eindeutige BOOL-Bindungen", () => {
  const model = require("../../web/runner-map.js");
  const bytes = enc.encode(JSON.stringify(mapping()));
  assert.throws(() => model.create(learning(), draft()));
  assert.throws(() => model.create({ ...plan(), master: 0 }, draft()));
  const alteredType = plan();
  alteredType.types[0].config[0] = 32;
  assert.throws(() => model.create(alteredType, draft()));
  for (const project of [{ ...draft(), version: 2 }, { ...draft(), symbols: [] }, { ...draft(), graph: {} }]) {
    assert.throws(() => model.create(plan(), project));
  }
  for (const invalid of [
    { ...mapping(), approved: true }, { ...mapping(), version: 2 },
    mapping([link("I", 3, "Start", 9)]), mapping([link("I", 3, "Start", "2")]),
    mapping([link("DI", 3, "Start")]), mapping([link("I", 16, "Start")]), mapping([link("I", 3.5, "Start")]),
    mapping([link("I", 3, "START")]), mapping([link("I", 3, "Lampe")]), mapping([link("Q", 5, "Start")]),
    mapping([link("I", 3, "Start"), link("I", 4, "Start", 1)]),
    mapping([link("I", 3, "Start"), link("I", 3, "Reserve")], { ...draft(), symbols: [
      ...draft().symbols, { name: "Reserve", address: 5, port: "I", bit: 1 },
    ] }),
    mapping([{ ...link("I", 3, "Start"), type: "BOOL" }]), mapping(Array(257).fill(link("I", 3, "Start"))),
  ]) {
    assert.throws(() => model.validate(invalid));
    assert.throws(() => model.encode(invalid));
    assert.throws(() => model.decode(enc.encode(JSON.stringify(invalid)), plan(), draft()));
  }
  const changedPlan = plan();
  changedPlan.stations[1].address = 8;
  for (const current of [changedPlan, { ...plan(), stations: plan().stations.reverse() }, null]) {
    assert.throws(() => model.decode(bytes, current, draft()));
  }
  for (const project of [
    { ...draft(), program: draft().program.replace("\n", "\r\n") },
    { ...draft(), symbols: draft().symbols.reverse() }, { ...draft(), symbols: [{ ...draft().symbols[0], name: "start" }, draft().symbols[1]] },
    { ...draft(), addresses: [6, 5] },
  ]) assert.throws(() => model.decode(bytes, plan(), project));
  const multiAddress = { ...draft(), addresses: [5, 6] };
  assert.throws(() => model.decode(enc.encode(JSON.stringify(mapping(exampleLinks(), multiAddress))), plan(), { ...multiAddress, addresses: [6, 5] }));
});

test("Runner-Modell: der strenge JSON-Leser meldet maskierte Duplikate, Übermaß, Tiefe und fehlerhafte UTF-8-Bytes", () => {
  const model = require("../../web/runner-map.js");
  const payload = JSON.stringify(mapping());
  const decode = (bytes) => model.decode(bytes, plan(), draft());
  assert.throws(() => decode(enc.encode(payload.replace('"bit":3', '"bit":3,"b\\u0069t":3'))), /doppelt/i);
  assert.throws(() => decode(enc.encode("[".repeat(128) + payload + "]".repeat(128))), /tief|Ebenen/i);
  const badUtf8 = enc.encode(payload);
  badUtf8[1] = 0xff;
  assert.throws(() => decode(badUtf8), /UTF-8/i);
  assert.throws(() => decode(enc.encode(payload.padEnd(MAX_BYTES + 1, " "))), /2\s*MiB|2[.\s]?097[.\s]?152/i);
});

test("Browser: echter V2-Busentwurf sperrt die Lernzuordnung, offene Busdatei ist noch kein bestätigter Festplan", async (t) => {
  const f = fixture(t, { realBus: true });
  assert.match(normalized(f.panel.textContent), /ET 200L · Kanalzuordnung/);
  assert.match(normalized(f.panel.textContent), /Lokaler Entwurf – keine automatische Prüfung, Übertragung an den Prüfstand oder Freigabe\./);
  assert.match(f.panel.textContent, /ungespeichert/i);
  assert.match(f.rm("new").textContent, /Neu verbinden/i);
  assert.match(f.rm("recheck").textContent, /Erneut prüfen/i);
  assert.equal(f.enabled("new"), false, "Leerer V1-Busplan ist kein Runner-Festplan");
  async function preview(next) {
    f.click(f.$("bus-load"));
    await f.pick(file(next), f.$("bus-file"));
    assert.equal(f.currentPlan(), null, "Bus-Dateivorschau sperrt den Adapter");
  }
  await preview(learning());
  f.click(f.$("bus-file-accept"));
  assert.equal(f.$("iomap-couple").disabled, false, "Kontrolle: virtueller Lernplan ist im Lernpanel koppelbar");
  assert.equal(f.enabled("new"), false);
  await preview(plan());
  assert.equal(f.enabled("new"), false, "Vorschau alleine darf nicht verbinden");
  f.click(f.$("bus-file-accept"));
  assert.deepEqual(f.currentPlan(), plan());
  assert.equal(f.$("iomap-couple").disabled, true, "Runner-V2 bleibt im Lernpanel gesperrt");
  assert.match(f.$("iomap-source").textContent, /DP-Runner-Festprofil.*gesperrt/s);
  assert.equal(f.enabled("new"), true);
  assert.equal(f.enabled("assign"), false, "Noch keine automatische Verbindung");
  f.press("new");
  await preview({ ...plan(), stations: plan().stations.slice(0, 1) });
  locked(f);
  assert.equal(f.enabled("recheck"), false);
  f.click(f.$("bus-file-cancel"));
  assert.deepEqual(f.currentPlan(), plan());
  locked(f);
  f.recheck();
  assert.equal(f.tiles().filter(visible).length, 32);
  assert.deepEqual(f.currentPlan(), plan(), "Runner-Panel ändert nicht den Busplan");
});

test("Bedienung: 32 Kacheln pro ID, exakte Symbolwahl, echte Zuweisung und Fokus bei inhaltsgleichen Polls", (t) => {
  const project = { ...draft(), program: "IF ???\r\n", symbols: [
    ...draft().symbols, { name: "Reserve", address: 5, port: "I", bit: 15 },
  ] };
  const f = fixture(t, { project });
  assert.equal(f.warns(), false);
  assert.equal(f.enabled("assign"), false);
  assert.equal(f.tiles().some((node) => visible(node) && !node.disabled), false);
  f.press("new");
  assert.equal(f.rm("free").children.length, 3);
  assert.deepEqual(f.rm("station").children.filter((option) => option.value).map((option) => option.value), ["1", "2"]);
  assert.match(f.rm("station").children.find((option) => option.value === "2").textContent, /2.*(?:Bus(?:adresse)?\D{0,6}9|S9)/i);
  for (const station of ["1", "2"]) {
    f.choose("station", station);
    assert.deepEqual(f.tiles().filter(visible).map((tile) => tile.dataset.rmBit ?? tile.getAttribute("data-rm-bit")).sort(), [...bits].sort());
    assert.ok(f.tiles().filter(visible).every((tile) => /frei/i.test(tile.textContent)), "Keine automatische Bindung, auch nicht bei S5.I0");
  }
  f.select("I3");
  assert.equal(f.enabled("assign"), false);
  const choices = () => f.rm("symbol").children.filter((node) => node.value);
  assert.deepEqual(choices().map((option) => option.value).sort(), ["Reserve", "Start"]);
  assert.match(choices().find((option) => option.value === "Start").textContent, /S5\.I0/);
  f.choose("symbol", "Start");
  assert.match(f.tile("I3").textContent, /frei/i);
  assert.equal(f.warns(), false, "Auswahl allein setzt keine Zuordnung");
  const picker = f.rm("symbol");
  picker.focus();
  f.source({ symbols: project.symbols, program: project.program, addresses: project.addresses });
  f.bus(plan());
  assert.equal(f.document.activeElement, picker);
  assert.ok(f.panel.contains(f.document.activeElement));
  assert.equal(f.rm("station").value, "2");
  assert.equal(f.rm("symbol").value, "Start");
  f.tile("I3").focus();
  f.source(project);
  assert.equal(f.document.activeElement, f.tile("I3"), "Gleicher Poll erhält auch den Fokus auf der Kachel");
  assert.equal(f.rm("symbol").value, "Start");
  f.press("assign");
  assert.match(f.tile("I3").textContent, /Start/);
  f.select("Q5");
  assert.deepEqual(choices().map((option) => option.value), ["Lampe"]);
  assert.equal(f.enabled("remove"), false);
  f.choose("symbol", "Lampe");
  f.press("assign");
  assert.match(f.tile("Q5").textContent, /Lampe/);
  assertPairs(f.rm("links"), ...examplePairs);
  assert.equal(f.rm("free").children.length, 1);
  assert.match(f.rm("free").textContent, /Reserve.*S5\.I15/);
  assert.match(f.panel.textContent, /Runner(?:-Operand)?|Busoperand/i);
  assert.match(f.panel.textContent, /Simulator(?:-?Operand)?/i);
  assert.deepEqual(f.downloaded(0), mapping(exampleLinks(), project));
  assert.equal(f.warns(), true, "Dateidownload ist kein Speichernachweis");
  f.select("I3");
  f.press("remove");
  f.select("Q5");
  f.press("remove");
  assert.match(f.tile("Q5").textContent, /frei/i);
  assert.equal(f.rm("free").children.length, 3);
  assert.equal(f.warns(), false, "Rückkehr zur leeren Ausgangsbasis");
});

test("Ersetzen und stationsübergreifendes Verschieben nur bestätigt und ohne doppelte Bindung", (t) => {
  const project = { ...draft(), symbols: [...draft().symbols, { name: "Reserve", address: 5, port: "I", bit: 15 }] };
  const f = fixture(t, { project });
  f.press("new");
  f.choose("station", "2");
  f.select("I3", "Start");
  f.press("assign");
  f.select("I3", "Reserve");
  f.confirm(/ersetz/i, false);
  f.press("assign");
  assert.match(f.tile("I3").textContent, /Start/);
  f.confirm(/ersetz/i);
  f.press("assign");
  assert.match(f.tile("I3").textContent, /Reserve/);
  f.choose("station", "1");
  f.select("I8", "Reserve");
  f.confirm(/verschieb/i, false);
  f.press("assign");
  assert.match(f.tile("I8").textContent, /frei/i);
  assertPairs(f.rm("links"), ["S9.I3", "Reserve", "S5.I15", 2]);
  f.confirm(/verschieb/i);
  f.press("assign");
  assert.match(f.tile("I8").textContent, /Reserve/);
  f.choose("station", "2");
  assert.match(f.tile("I3").textContent, /frei/i);
  assert.deepEqual(f.downloaded(0), mapping([link("I", 8, "Reserve", 1)], project));
});

test("Temporäre Quellenwechsel sperren und erhalten den alten Stand; keine Reaktivierung ohne exakte erneute Prüfung", (t) => {
  const f = fixture(t);
  f.press("new");
  f.choose("station", "2");
  f.select("I3", "Start");
  f.press("assign");
  f.source({ ...draft(), program: "Lampe := Start;\r\n" });
  locked(f);
  assert.equal(f.enabled("recheck"), false, "Zeilenenden sind Teil der exakten Entwurfskopie");
  assert.deepEqual(f.rescue(), mapping([link("I", 3, "Start")]));
  assert.equal(f.warns(), true);
  locked(f);
  f.source(draft());
  locked(f);
  assert.equal(f.enabled("recheck"), true);
  f.recheck();
  f.choose("station", "2");
  assert.match(f.tile("I3").textContent, /Start/);
  f.source(null); // Offene/ungültige Eingabe oder ST-Dateiimport laut Adapter.
  locked(f);
  f.source(draft());
  locked(f);
  f.recheck();
  f.bus(null); // Offene Planeingabe bzw. Bus-Dateivorschau.
  locked(f);
  assert.equal(f.enabled("new"), false);
  assert.equal(f.enabled("recheck"), false);
  f.bus(plan());
  locked(f);
  f.recheck();
  assert.equal(f.warns(), true, "Erneute Prüfung ändert den Ausgangsstand nicht");
  const newDraft = { ...draft(), program: "(* ungespeichert *)\n" };
  f.source(newDraft);
  f.confirm(/verwerf|ersetz|überschreib/i, false);
  f.press("new");
  locked(f);
  assert.equal(f.warns(), true);
  f.confirm(/verwerf|ersetz|überschreib/i);
  f.press("new");
  assert.deepEqual(f.downloaded(1), mapping([], newDraft));
  assert.equal(f.warns(), false, "Bewusst verworfene Änderungen sind nicht mehr offen");
});

test("Klick prüft Stände vor und nach Dialogen, auch ohne Adapter-Benachrichtigung", (t) => {
  const project = { ...draft(), symbols: [...draft().symbols, { name: "Reserve", address: 5, port: "I", bit: 15 }] };
  const f = fixture(t, { project });
  f.press("new");
  f.choose("station", "2");
  f.select("I3", "Start");
  f.press("assign");
  f.select("I3", "Reserve");
  const other = { ...project, program: "(* geändert *)\n" };
  f.source(other, false);
  f.press("assign"); // Vor dem Bestätigungsdialog muss die veraltete Aktion scheitern.
  locked(f);
  assert.equal(f.count(), 0);
  f.source(project);
  f.recheck();
  f.choose("station", "2");
  f.select("I3", "Reserve");
  f.confirm(/ersetz/i, true, () => f.source(other, false));
  f.press("assign");
  locked(f);
  assert.deepEqual(f.rescue(), mapping([link("I", 3, "Start")], project));
  f.confirm(/verwerf|ersetz|überschreib/i, true, () => f.bus(null, false));
  f.press("new");
  locked(f);
  assert.equal(f.enabled("new"), false);
  assert.equal(f.warns(), true);
  f.bus(plan());
  f.source(project);
  f.recheck();
  assert.deepEqual(f.downloaded(1), mapping([link("I", 3, "Start")], project));
});

test("Strikter Dateiimport: Paare in der Vorschau, Verwerfen oder getrennte Übernahme, kein Dateiname als HTML", async (t) => {
  const f = fixture(t);
  f.press("new");
  f.choose("station", "2");
  f.select("I1", "Start");
  f.press("assign");
  assert.equal(f.warns(), true);
  const payload = JSON.stringify(mapping());
  const depth = "[".repeat(128) + "0" + "]".repeat(128);
  for (const invalid of [
    payload.replace('"version":1', '"version":1,"versio\\u006e":1'),
    payload.replace('"bit":3', '"bit":3,"b\\u0069t":3'),
    payload.slice(0, -1) + ',"extra":' + depth + '}',
    JSON.stringify(mapping(exampleLinks(), { ...draft(), program: "Lampe := Start;\r\n" })),
    JSON.stringify(mapping(exampleLinks(), draft(), { ...plan(), stations: plan().stations.reverse() })),
  ]) {
    await f.pick(file(invalid));
    assert.equal(f.enabled("apply"), false);
    assert.equal(f.warns(), true);
    assert.match(f.tile("I1").textContent, /Start/);
  }
  const selected = file(payload, { name: "<img src=x>.json" });
  await f.pick(selected);
  assert.equal(selected.reads, 1);
  assert.equal(f.panel.querySelector("img"), null);
  assert.equal(f.enabled("apply"), true);
  assertPairs(f.panel, ...examplePairs.map((pair) => pair.slice(0, 3)));
  assert.equal(f.warns(), true, "Vorschau ist keine Übernahme");
  f.press("cancel");
  assert.equal(f.enabled("apply"), false);
  assert.deepEqual(f.downloaded(0), mapping([link("I", 1, "Start")]));
  await f.pick(file(payload));
  f.apply();
  assert.equal(f.enabled("apply"), false);
  assert.equal(f.warns(), false, "Ausdrücklich übernommene Datei ist neue Ausgangsbasis");
  assert.deepEqual(f.downloaded(1), mapping());
  assertPairs(f.rm("links"), ...examplePairs);
  f.choose("station", "2");
  f.select("I3");
  f.press("remove");
  assert.equal(f.warns(), true);
  f.select("I3", "Start");
  f.press("assign");
  assert.equal(f.warns(), false, "Identische Zuordnung trotz anderer Link-Einfügereihenfolge");
});

test("Dateiraces: Abbruch, Auswahl nach Abbruch, Quellenwechsel und veraltete Übernahme", async (t) => {
  const f = fixture(t);
  f.press("new");
  f.choose("station", "2");
  f.select("I1", "Start");
  f.press("assign");
  f.select("Q1", "Lampe");
  const first = deferredFile(mapping());
  await f.pick(first.selected);
  assert.equal(f.enabled("apply"), false);
  f.force("assign");
  assert.equal(f.enabled("apply"), false);
  f.press("cancel");
  await f.pick(file(mapping([link("Q", 5, "Lampe")])));
  assert.equal(f.enabled("apply"), true);
  assertPairs(f.panel, examplePairs[1].slice(0, 3));
  const preview = visibleText(f.panel);
  await first.finish();
  assert.equal(f.enabled("apply"), true, "Veraltetes Lesen darf neuere Vorschau nicht entwerten");
  assert.equal(visibleText(f.panel), preview, "Verspätetes Lesen darf die konkreten Vorschaupaare nicht ersetzen");
  f.press("cancel");
  assert.deepEqual(f.downloaded(0), mapping([link("I", 1, "Start")]), "Mutation während des Lesens bleibt ohne Wirkung");

  const waiting = deferredFile(mapping());
  await f.pick(waiting.selected);
  f.source(null);
  locked(f);
  f.source(draft());
  f.recheck();
  const before = f.rm("status").textContent;
  await waiting.finish(new Error("Verspäteter Lesefehler"));
  assert.equal(f.rm("status").textContent, before);
  assert.equal(f.enabled("apply"), false);
  assert.equal(f.enabled("cancel"), false);

  const successfulButStale = deferredFile(mapping());
  await f.pick(successfulButStale.selected);
  f.bus(null);
  locked(f);
  f.bus(plan());
  f.recheck();
  await successfulButStale.finish();
  assert.equal(f.enabled("apply"), false, "Auch erfolgreiches altes Lesen bleibt nach erneutem Prüfen unwirksam");

  await f.pick(file(mapping()));
  assert.equal(f.enabled("apply"), true);
  f.bus(null, false);
  f.press("apply");
  locked(f);
  f.bus(plan());
  f.recheck();
  assert.equal(f.enabled("apply"), false);
  assert.deepEqual(f.downloaded(1), mapping([link("I", 1, "Start")]));
  assert.equal(f.warns(), true);
});

test("Dateigröße: mehr als 2 MiB vor und nach Lesen abweisen; genau 2 MiB UTF-8 zulassen", async (t) => {
  const project = { ...draft(), program: "(* Größe *)\r\n" };
  const f = fixture(t, { project });
  f.press("new");
  const compact = JSON.stringify(mapping([], project));
  const limit = compact + " ".repeat(MAX_BYTES - enc.encode(compact).byteLength);
  assert.equal(enc.encode(limit).byteLength, MAX_BYTES);
  assert.ok(limit.length < MAX_BYTES, "Byte- statt Zeichengrenze");
  const oversized = file(limit + " ");
  await f.pick(oversized);
  assert.equal(oversized.reads, 0);
  assert.equal(f.enabled("apply"), false);
  assert.match(f.panel.textContent, /2\s*MiB|2[.\s]?097[.\s]?152/i);
  const understated = file(limit + " ", { size: MAX_BYTES });
  await f.pick(understated);
  assert.equal(understated.reads, 1);
  assert.equal(f.enabled("apply"), false);
  const exact = file(limit);
  await f.pick(exact);
  assert.equal(exact.reads, 1);
  assert.equal(f.enabled("apply"), true);
  f.apply();
  assert.equal(f.count(), 0, "Dateiübernahme ist kein Download");
  assert.deepEqual(f.downloaded(0), mapping([], project));
});

test("Gesamtliste enthält alle 256 Bindungen unabhängig von der ausgewählten Station", async (t) => {
  const largePlan = plan();
  const project = { addresses: [], program: "(* nur lokaler Entwurf *)\n", symbols: [] };
  const links = [], pairs = [];
  largePlan.stations = Array.from({ length: 8 }, (_, i) => {
    const id = 100 + i, address = 30 + i, simulator = 50 + i;
    project.addresses.push(simulator);
    for (const key of bits) {
      const port = key[0], bit = Number(key.slice(1)), name = `Kanal_${id}_${key}_Ende`;
      project.symbols.push({ name, address: simulator, port, bit });
      links.push(link(port, bit, name, id));
      pairs.push([`S${address}.${key}`, name, `S${simulator}.${key}`, id]);
    }
    return { ...plan().stations[0], id, address };
  });
  const f = fixture(t, { project, currentPlan: largePlan });
  f.press("new");
  await f.pick(file(mapping(links, project, largePlan)));
  assert.equal(f.enabled("apply"), true);
  assertPairs(f.panel, pairs[0].slice(0, 3), pairs.at(-1).slice(0, 3));
  f.apply();
  const list = f.rm("links");
  assert.equal(f.rm("free").children.length, 0);
  assert.match(f.rm("free-title").textContent, /Alle ST-Symbole sind zugeordnet/);
  for (const station of ["100", "107"]) {
    f.choose("station", station);
    assert.equal(f.tiles().filter(visible).length, 32);
    assertPairs(list, ...pairs);
    assert.match(list.textContent, /\b100\b/);
    assert.match(list.textContent, /\b107\b/);
  }
  assert.deepEqual(f.downloaded(0), mapping(links, project, largePlan));
});

function checkFixture(t, project = draft()) {
  const calls = [];
  const f = fixture(t, { project, checkFetch(path, options) {
    return new Promise((resolve, reject) => calls.push({ path, options, resolve, reject }));
  } });
  f.press("new");
  f.choose("station", "2");
  f.select("I3", "Start");
  f.press("assign");
  f.select("Q5", "Lampe");
  f.press("assign");
  const check = (answer = true, during) => {
    f.confirm(/Busplan.*ST-Quelltext.*Simulatorserver/, answer, during);
    f.press("check");
  };
  const reply = (data, status = 200) => ({ status, json: async () => data });
  const report = {
    target: { version: 1, addresses: [5, 9], program: "S9.Q5 := S9.I3;\n" },
    channels: examplePairs.map(([target, symbol, source]) => ({ symbol, source, target })),
    multi_station: true, starts_on: [],
  };
  return { ...f, calls, check, report, reply };
}

test("Runner-Prüfung: nur nach Bestätigung, exakt der lokale Stand, bei Änderung keine alte Vorschau", async (t) => {
  const f = checkFixture(t);
  f.check(false);
  assert.equal(f.calls.length, 0);
  f.check();
  f.force("check");
  assert.equal(f.calls.length, 1);
  const [{ path, options, resolve }] = f.calls;
  assert.equal(path, "/api/runner-preview");
  assert.deepEqual(JSON.parse(options.body), mapping());
  assert.deepEqual([options.method, options.mode, options.credentials, options.redirect, options.cache,
    options.headers["Content-Type"], options.signal.ms], ["POST", "same-origin", "omit", "error", "no-store", "application/json", 5000]);
  assert.equal(f.enabled("check"), false);
  f.source(draft());
  resolve(f.reply(f.report));
  await flush();
  assert.equal(f.rm("program").textContent, f.report.target.program);
  assert.equal(f.rm("result").hidden, false);
  assert.match(f.rm("zero").textContent, /AUS/);
  assert.match(f.rm("stations").textContent, /5, 9.*gesperrt/);
  assert.equal(f.warns(), true);
  f.press("remove");
  assert.equal(f.rm("program").textContent, "");
  assert.equal(f.rm("result").hidden, true);
  assert.equal(f.calls.length, 1);
});

test("Runner-Prüfung: Fokus bei Erfolg und Ablehnung; während der Prüfung gewechselter Fokus bleibt erhalten", async (t) => {
  const f = checkFixture(t);
  for (const status of [200, 400, 200]) {
    f.rm("check").focus();
    f.check();
    assert.equal(f.document.activeElement.id, "rm-check-status");
    assert.equal(f.rm("check-status").getAttribute("tabindex"), "-1");
    const changed = f.calls.length === 3;
    if (changed) f.rm("station").focus();
    f.calls.at(-1).resolve(f.reply(status === 200 ? f.report : { error: "Zuordnung fehlt" }, status));
    await flush();
    assert.equal(f.document.activeElement.id, changed ? "rm-station" : "rm-check-status");
  }
});

test("Runner-Prüfung: auch nach Rückkehr und neuer Prüfung bleibt die alte Antwort wirkungslos", async (t) => {
  const project = { ...draft(), program: "Lampe := NOT Start;" };
  const f = checkFixture(t, project);
  f.check(true, () => f.source(draft(), false));
  assert.equal(f.calls.length, 0);
  locked(f);
  f.source(project);
  f.recheck();
  f.check();
  let finish;
  f.calls[0].resolve({ status: 200, json: () => new Promise((resolve) => { finish = resolve; }) });
  await flush();
  f.bus(null);
  f.bus(plan());
  locked(f);
  f.recheck();
  f.check();
  f.report.target.program = "S9.Q5 := NOT S9.I3;\n";
  f.calls[1].resolve(f.reply({ ...f.report, starts_on: ["S9.Q5"] }));
  await flush();
  finish(f.report);
  await flush();
  assert.match(f.rm("zero").textContent, /WARNUNG.*S9\.Q5/);
  assert.equal(f.rm("zero").dataset.error, "true");
  f.check();
  await f.pick(file(mapping(exampleLinks(), project)));
  f.calls[2].resolve(f.reply(f.report));
  await flush();
  assert.equal(f.rm("program").textContent, "");
  assert.equal(f.enabled("check"), false);
  f.press("cancel");
  assert.equal(f.enabled("check"), true);
  assert.equal(f.calls.length, 3);
});

test("Runner-Prüfung: abgelehnte übergroße Datei entwertet den laufenden Abruf und erlaubt erneutes Prüfen", async (t) => {
  const f = checkFixture(t);
  f.check();
  const oversized = file(mapping(), { size: MAX_BYTES + 1 });
  await f.pick(oversized);
  assert.equal(oversized.reads, 0);
  assert.match(f.rm("file-status").textContent, /2 MiB/);
  f.calls[0].resolve(f.reply(f.report));
  await flush();
  assert.equal(f.rm("result").hidden, true);
  assert.equal(f.enabled("check"), true);
  f.check();
  f.calls[1].resolve(f.reply(f.report));
  await flush();
  assert.equal(f.rm("result").hidden, false);
});

test("Runner-Prüfung: Nullbild mit AND vor XOR vor OR, Klammern, NOT und Wiederholungen", async (t) => {
  for (const [expression, high] of [
    ["TRUE OR FALSE XOR TRUE AND S9.I3", true],
    ["NOT (S9.I3 OR TRUE) XOR TRUE AND NOT S9.I3", true],
    ["NOT NOT S9.I3 OR FALSE AND TRUE", false],
    ["NOT ".repeat(32) + "S9.I3", false],
    ["NOT " + Array(128).fill("S9.I3").join(" XOR "), true],
  ]) {
    const project = { ...draft(), program: `Lampe := ${expression.replaceAll("S9.I3", "Start")};\n` };
    const f = checkFixture(t, project);
    f.report.target.program = `S9.Q5 := ${expression};\n`;
    f.report.starts_on = high ? ["S9.Q5"] : [];
    f.check();
    f.calls[0].resolve(f.reply(f.report));
    await flush();
    assert.equal(f.rm("program").textContent, f.report.target.program);
    assert.equal(f.rm("zero").dataset.error, String(high));
  }
});

test("Runner-Prüfung: widersprüchliche Antworten, Abbruch und Syntaxfehler ohne Teilziel oder automatische Wiederholung", async (t) => {
  const f = checkFixture(t);
  const badPrograms = ["TRUE", "NOT S9.I3", "S9.I4", "S9.I3 OR TRUE", "S9.I3 OR", "S9.I3; S9.Q5 := FALSE"];
  for (const expression of badPrograms) {
    f.check();
    f.calls.at(-1).resolve(f.reply({ ...f.report, target: { ...f.report.target, program: `S9.Q5 := ${expression};\n` } }));
    await flush();
    assert.equal(f.rm("program").textContent, "", expression);
    assert.equal(f.rm("zero").textContent, "");
    assert.equal(f.rm("check-status").dataset.error, "true");
  }
  for (const patch of [{ target: { ...f.report.target, addresses: [9, 5] } }, { channels: [] },
    { channels: [f.report.channels[1], f.report.channels[1]] }, { starts_on: ["S9.I3"] },
    { multi_station: false }, { starts_on: ["S9.Q5", "S9.Q5"] }]) {
    f.check();
    f.calls.at(-1).resolve(f.reply({ ...f.report, ...patch }));
    await flush();
    assert.equal(f.rm("program").textContent, "");
    assert.equal(f.rm("check-status").dataset.error, "true");
    assert.equal(f.enabled("check"), true);
  }
  f.check();
  f.calls.at(-1).reject(new Error("Timeout"));
  await flush();
  assert.match(f.rm("check-status").textContent, /nicht bestätigt/);
  f.check();
  f.calls.at(-1).resolve(f.reply({ error: "Zeile 1, Spalte 10: Ausdruck erwartet" }, 400));
  await flush();
  assert.match(f.rm("check-status").textContent, /Zeile 1, Spalte 10/);
  assert.equal(f.rm("result").hidden, true);
  assert.equal(f.calls.length, 8 + badPrograms.length);
  assert.deepEqual(f.downloaded(0), mapping());
});

const exampleHash = "9a9288d6dd0c5066263d31e063b1c6f1d7b687e9b0a66da09f278c4c1d7ea29c";
const exampleStatus = { addresses: [5, 9], timestamp: 1024, digest: exampleHash };
async function checked(t, crypto) {
  const f = checkFixture(t);
  f.browser.crypto = crypto;
  assert.equal(f.enabled("compare"), false);
  f.check();
  f.calls[0].resolve(f.reply(f.report));
  await flush();
  assert.equal(f.enabled("compare"), true);
  assert.equal(f.rm("comparison").textContent, "");
  return f;
}

test("V1-Ziel: lokal geprüfte Vorschau folgt nur vollständigen DP-Meldungen", async t => {
  const f = await checked(t, { subtle: { digest(algorithm, bytes) {
    assert.equal(algorithm, "SHA-256");
    assert.equal(new TextDecoder().decode(bytes), '{"addresses":[5,9],"program":"S9.Q5 := S9.I3;\\n","version":1}');
    return require("node:crypto").createHash("sha256").update(bytes).digest();
  } } });
  const message = () => f.rm("comparison").textContent;
  f.press("compare");
  await flush();
  assert.match(message(), /Kein aktueller/);
  assert.ok(f.rm("target-digest").textContent.endsWith(exampleHash));
  f.hardware(exampleStatus);
  assert.match(message(), /stimmt mit/);
  assert.match(f.rm("comparison-time").textContent, /1970-01-01T00:17:04/);
  f.hardware({ ...exampleStatus, addresses: [9, 5] });
  assert.match(message(), /Stationsfolge verschieden/);
  f.hardware({ ...exampleStatus, digest: "0".repeat(64) });
  assert.match(message(), /Zielprüfsumme verschieden/);
  assert.equal(f.rm("comparison").dataset.error, "true");
  f.hardware(null);
  assert.match(message(), /Kein aktueller/);
  assert.equal(f.rm("comparison-time").textContent, "");
  f.hardware(exampleStatus);
  assert.match(message(), /stimmt mit/);
  f.select("Q5", "Lampe");
  f.press("remove");
  f.hardware(exampleStatus);
  assert.equal(message(), "");
  assert.equal(f.rm("target-digest").textContent, "");
  assert.equal(f.calls.length, 1);
});

test("V1-Ziel: laufender Digest hält weder DP-Stand noch überholte Quelle fest", async t => {
  for (const change of ["source", "plan", "new", "expired", "different"]) {
    let finish;
    const f = await checked(t, { subtle: { digest: () => new Promise(resolve => { finish = resolve; }) } });
    f.hardware(exampleStatus);
    f.press("compare");
    if (change === "source") f.source(null, false);
    if (change === "plan") f.bus(null);
    if (change === "new") f.check();
    if (change === "expired") f.hardware(null);
    if (change === "different") f.hardware({ ...exampleStatus, digest: "f".repeat(64) });
    finish(Buffer.from(exampleHash, "hex"));
    await flush();
    const message = f.rm("comparison").textContent;
    if (change === "expired") assert.match(message, /Kein aktueller/);
    else if (change === "different") assert.match(message, /weicht ab/);
    else assert.equal(message, "");
    assert.equal(f.calls.length, change === "new" ? 2 : 1);
  }
});

test("V1-Ziel: kein positives Ergebnis ohne SHA-256 oder bei ungültiger Vorschau", async t => {
  const f = await checked(t);
  f.hardware(exampleStatus);
  f.press("compare");
  assert.match(f.rm("comparison").textContent, /SHA-256 fehlt/);
  f.browser.crypto = { subtle: { digest: async () => new Uint8Array(31) } };
  f.press("compare");
  await flush();
  assert.match(f.rm("comparison").textContent, /fehlgeschlagen/);
  f.check();
  f.report.target.extra = true;
  f.calls[1].resolve(f.reply(f.report));
  await flush();
  assert.equal(f.enabled("compare"), false);
  assert.equal(f.rm("comparison").textContent, "");
});
