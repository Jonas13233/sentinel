"use strict";

const assert = require("node:assert/strict");
const { Blob } = require("node:buffer");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { test } = require("node:test");
const { runInNewContext } = require("node:vm");
const { htmlDocument } = require("./support/offline-dom.cjs");

const read = (path) => readFileSync(join(__dirname, "../..", path), "utf8");
const html = read("web/index.html");
const samplePlan = () => JSON.parse(read("examples/lernstation.bus.json"));
const fixedPlan = () => JSON.parse(read("examples/et200l-runner.bus.json"));
const sampleMap = () => JSON.parse(read("examples/lernstation.io.json"));
const sampleProject = () => sampleMap().project;
const link = (direction, channel, symbol) => ({ stationId: 2, slot: 2, direction, channel, type: "BOOL", symbol });
const scripts = ["bus-plan.js", "bus-panel.js", "io-map.js", "io-map-panel.js"];
const enc = new TextEncoder();
const MAX_BYTES = 2 * 1024 * 1024;
const flush = () => new Promise(setImmediate);
const texts = (nodes) => nodes.map((node) => node.textContent);
const state = (node) => [node.tagName, node.id, node.value, node.textContent, node.className, node.href,
  node.disabled, node.hidden, node.open, [...node.attributes], { ...node.dataset }, node.children.map(state)];

function freezeTree(value) {
  if (value && typeof value === "object" && !Object.isFrozen(value)) {
    Object.values(value).forEach(freezeTree);
    Object.freeze(value);
  }
  return value;
}

function file(payload, { name = "sentinel-io-map.json", size, read } = {}) {
  const data = enc.encode(typeof payload === "string" ? payload : JSON.stringify(payload));
  return { name, size: size ?? data.byteLength, reads: 0,
    arrayBuffer() { this.reads++; return read ? read(data.buffer) : Promise.resolve(data.buffer); } };
}

function slowFile(payload, name) {
  let finish;
  const selected = file(payload, { name, read: (bytes) => new Promise((resolve, reject) => {
    finish = (error) => error ? reject(error) : resolve(bytes);
  }) });
  return { selected, finish: (error) => { assert.equal(selected.reads, 1); finish(error); return flush(); } };
}

function fixture(t, project = sampleProject()) {
  const effects = [], downloads = [], timers = [], confirmations = [], listeners = new Set(), urls = new Map();
  let nextUrl = 0;
  let rescueDownload = false;
  let snapshot = freezeTree({ project, error: null, stations: null, mode: null });
  const adapter = Object.freeze({
    get: () => snapshot,
    subscribe(listener) { listeners.add(listener); return () => listeners.delete(listener); },
  });
  // Kontrollierte Adaptergrenze; keine Server-Antworten, Polls oder Simulator-Ereignisse nachstellen.
  function stageSnapshot(patch) {
    snapshot = freezeTree({ ...snapshot, ...patch });
  }
  function publish(patch) {
    stageSnapshot(patch);
    for (const listener of listeners) listener();
  }
  const forbid = (what) => () => { effects.push(what); throw new Error(`Nicht erlaubter Zugriff: ${what}`); };
  const { root, document } = htmlDocument(html, forbid, (anchor) => {
    const blob = urls.get(anchor.href);
    if (!blob || !anchor.download || (!rescueDownload && anchor.download !== "sentinel-io-map.json")) {
      return forbid("Navigation oder fremder Download")();
    }
    downloads.push({ blob, name: anchor.download });
  });
  const $ = (id) => document.getElementById(id);
  const I = (key) => $(`iomap-${key}`);
  const B = (key) => $(`bus-${key}`);
  const panel = $("io-map");
  const createElement = document.createElement;
  document.createElement = (tag) => {
    if (/^(audio|embed|form|iframe|img|link|object|script|source|video)$/i.test(tag)) forbid(`Dynamisches Element ${tag}`)();
    return createElement(tag);
  };
  const guards = {
    ...Object.fromEntries(["fetch", "XMLHttpRequest", "WebSocket", "WebTransport", "EventSource", "Worker",
      "SharedWorker", "RTCPeerConnection", "Image", "open", "postMessage"].map((key) => [key, forbid(key)])),
    ...Object.fromEntries(["localStorage", "sessionStorage", "indexedDB", "caches", "location"].map((key) => [key,
      new Proxy({}, { get: forbid(`${key} lesen`), set: forbid(`${key} schreiben`) })])),
    navigator: { sendBeacon: forbid("sendBeacon"), serviceWorker: { register: forbid("serviceWorker") },
      usb: { requestDevice: forbid("USB") }, serial: { requestPort: forbid("Serial") },
      hid: { requestDevice: forbid("HID") }, bluetooth: { requestDevice: forbid("Bluetooth") } },
  };
  const browser = Object.assign(new EventTarget(), guards, {
    document, Blob, TextEncoder, TextDecoder, SentinelSimulatorSnapshot: adapter,
    confirm(message) {
      const expected = confirmations.shift();
      if (!expected || !expected.pattern.test(message)) forbid(`Unerwartete Bestätigung: ${message}`)();
      return expected.answer;
    },
    URL: {
      createObjectURL(blob) {
        assert.ok(blob instanceof Blob);
        assert.ok(blob.size <= MAX_BYTES, "Eine Datei über 2 MiB darf nicht zum Download gelangen");
        const url = `blob:sentinel-iomap-test/${++nextUrl}`;
        urls.set(url, blob);
        return url;
      },
      revokeObjectURL(url) { assert.ok(urls.delete(url), "Nur erstellte Objekt-URLs freigeben"); },
    },
    setTimeout(callback) { timers.push(callback); },
  });
  document.defaultView = browser;
  $("editor").value = "VAR Test : BOOL; END_VAR\nTest := TRUE;";
  $("addresses").value = "5, 6";
  $("mode").textContent = "Modus: STOP";
  $("station-cards").textContent = "Simulierte Stationen: 5, 6";
  for (const id of ["editor", "addresses", "project-file", "save", "export", "import", "run", "stop", "bench-download", "open-live"]) {
    for (const event of ["click", "input", "change", "submit"]) $(id).addEventListener(event, forbid(`#${id}:${event}`));
  }
  const outside = ["programm", "symbols", "mode", "stationen", "hardware", "save", "run", "stop"].map($);
  const outsideBefore = outside.map(state);
  t.after(() => {
    for (const callback of timers.splice(0)) callback();
    assert.equal(urls.size, 0, "Objekt-URLs werden freigegeben");
    assert.deepEqual(effects, [], "Kein Netzwerk, keine fremden UI-Aktionen, kein Speicher- oder Gerätezugriff");
    assert.equal(confirmations.length, 0, "Erwartete Bestätigung fehlt");
    assert.deepEqual(outside.map(state), outsideBefore, "ST-, Simulator- und Hardware-DOM bleiben unverändert");
  });

  const tags = root.querySelectorAll("script");
  const local = tags.filter((tag) => scripts.includes(tag.getAttribute("src")));
  assert.deepEqual(local.map((tag) => tag.getAttribute("src")), scripts);
  const simulatorScript = tags.findIndex((tag) => tag.getAttribute("src") === "app.js");
  assert.ok(simulatorScript >= 0 && simulatorScript < tags.indexOf(local.at(-1)),
    "Die Seite lädt den Simulatoradapter vor dem Mapping; im Offlinetest ersetzt ihn nur der kontrollierte Adapter");
  const sources = local.map((tag) => {
    assert.notEqual(tag.getAttribute("defer"), null);
    return read(`web/${tag.getAttribute("src")}`);
  });
  runInNewContext(sources.join("\n;\n"), { ...guards, window: browser, document, TextEncoder, TextDecoder, URL: browser.URL },
    { filename: "index.html: Offline-Bus und E/A-Zuordnung" });

  function visible(node) {
    assert.ok(node, "Bedienelement fehlt");
    assert.equal(node.disabled, false, node.id ?? node.textContent);
    for (let ancestor = node; ancestor; ancestor = ancestor.parentNode) {
      assert.equal(ancestor.hidden, false, `Verstecktes Bedienelement: ${node.id ?? node.textContent}`);
      if (ancestor.tagName === "DETAILS" && !ancestor.open) assert.equal(node, ancestor.querySelector("summary"));
    }
  }
  function click(node) { visible(node); node.click(); }
  const press = (key) => click(I(key));
  function choose(node, value) {
    visible(node);
    const option = node.children.find((entry) => entry.value === value);
    assert.ok(option && !option.disabled, `Nicht wählbare Option in #${node.id}`);
    node.value = value;
    node.dispatchEvent(new Event("change"));
  }
  function pick(input, selected) {
    assert.equal(input.type, "file");
    input.files = [selected];
    input.dispatchEvent(new Event("change"));
    return flush();
  }
  let fileDialogs = 0;
  I("file").addEventListener("click", () => { fileDialogs++; });
  const plan = () => JSON.parse(JSON.stringify(browser.SentinelBusPanel.getDiagnosisPlan()));
  const tile = (key) => I("channels").querySelectorAll(".iomap-channel").find((node) => node.querySelector("strong").textContent === `${key} · BOOL`);
  const values = () => texts(I("probe-items").querySelectorAll(".iomap-value"));
  return { $, I, B, root, panel, click, press, choose, publish, stageSnapshot, plan, tile, values, downloads,
    confirm(pattern, answer = true) { confirmations.push({ pattern, answer }); },
    warnsBeforeUnload() {
      const event = new Event("beforeunload", { cancelable: true });
      // BeforeUnloadEvent hat anders als das Node-Event ein beschreibbares returnValue.
      Object.defineProperty(event, "returnValue", { value: "", writable: true });
      browser.dispatchEvent(event);
      return event.defaultPrevented || String(event.returnValue) !== "";
    },
    guardBus() {
      const before = [plan(), state(B("plan"))];
      return () => assert.deepEqual([plan(), state(B("plan"))], before, "Mapping ändert weder Busplan noch seinen DOM");
    },
    async previewPlan(next = samplePlan()) {
      click(B("load"));
      await pick(B("file"), file(next, { name: "lernstation.bus.json" }));
      assert.equal(B("file-accept").hidden, false, B("file-status").textContent);
      assert.equal(plan(), null, "Erst die Übernahme macht den Plan gültig");
    },
    async loadPlan(next) { await this.previewPlan(next); click(B("file-accept")); },
    selectFile(selected) {
      const before = fileDialogs;
      press("choose");
      assert.equal(fileDialogs, before + 1, "Dateiauswahl öffnet den lokalen Datei-Dialog");
      return pick(I("file"), selected);
    },
    editChannel(key, symbol) {
      click(tile(key));
      if (symbol) { choose(I("symbol"), symbol); press("assign"); }
    },
    async download(key = "save") {
      const count = downloads.length;
      rescueDownload = key === "rescue";
      try { press(key); } finally { rescueDownload = false; }
      assert.equal(downloads.length, count + 1, I("file-status").textContent);
      const saved = downloads.at(-1);
      assert.match(saved.blob.type, /^application\/json;charset=utf-8$/i);
      assert.ok(panel.querySelectorAll("a").every((anchor) => !anchor.download), "Temporärer Download-Link wurde entfernt");
      return JSON.parse(await saved.blob.text());
    },
  };
}

function coverage(f, links, unused) {
  assert.match(f.I("coverage").textContent, new RegExp(
    `Teilstand mit Lücken.*Zuordnungen: ${links} · Freie Kanäle: ${48 - links} · Nicht zugeordnete ST-Symbole: ${unused}\\. Keine Freigabe`, "s"));
}

function lock(f) {
  assert.equal(f.I("work").hidden, true);
  assert.equal(f.I("file-actions").hidden, true);
  assert.equal(f.I("accept").disabled, true);
  assert.ok(f.values().every((value) => value === "—"), "Veraltete Werte sofort entfernen");
  assert.match(f.I("status").textContent, /Zuordnung und Signalprobe sind gesperrt/);
  const count = f.downloads.length;
  f.I("save").click(); // Direkt ausgelöster Callback darf auch bei gesperrtem Stand nichts exportieren.
  assert.equal(f.downloads.length, count);
}

test("Virtuelles Lernstationsprofil: Auswahl, Richtung, Zuordnung, Ersetzen und Lösen ohne Seiteneffekte", async (t) => {
  const project = sampleProject();
  project.symbols.push({ name: "Ersatz", address: 5, port: "I", bit: 15 });
  const f = fixture(t, project);
  const { I, press, choose, tile, click } = f;
  assert.equal(f.panel.getAttribute("aria-labelledby"), "iomap-title");
  assert.match(f.root.querySelector("nav").querySelectorAll("a").find((a) => a.href === "#io-map")?.textContent ?? "", /Virtuelle E\/A-Zuordnung/);
  assert.match(f.panel.textContent, /lernstation-v1/);
  assert.match(f.panel.textContent, /keine physische Rückmeldung/);
  assert.match(I("file-help").textContent, /vollständige Kopien.*Busentwurfs.*ST-Entwurfs.*Quelltext.*Stationsadressen.*Symbolen/s);
  assert.equal(I("save").getAttribute("aria-describedby"), "iomap-file-help");
  await f.previewPlan();
  assert.equal(I("couple").disabled, true);
  assert.equal(I("work").hidden, true);
  click(f.B("file-accept"));
  const busUnchanged = f.guardBus();
  assert.equal(I("work").hidden, true, "Ein gültiger Stand koppelt sich nicht selbst");
  press("couple");
  coverage(f, 0, 3);
  assert.deepEqual(texts(I("station").children), ["Station 1 · Busadresse 5", "Station 2 · Busadresse 9"]);
  assert.deepEqual(texts(I("slot").children), ["Steckplatz 1 · 8 DI", "Steckplatz 2 · 8 DO"]);
  const channelNames = () => texts(I("channels").querySelectorAll("strong"));
  const range = (dir, n) => Array.from({ length: n }, (_, i) => `${dir}${i} · BOOL`);
  assert.deepEqual(channelNames(), range("DI", 8));
  choose(I("slot"), "2");
  assert.deepEqual(channelNames(), range("DO", 8));
  choose(I("station"), "2");
  assert.deepEqual(texts(I("slot").children), ["Steckplatz 2 · 16 DI / 16 DO"]);
  assert.deepEqual(channelNames(), [...range("DI", 16), ...range("DO", 16)]);
  assert.match(tile("DI3").textContent, /Frei/);
  assert.deepEqual(texts(I("unused").querySelectorAll("li")), ["Start · S5.I0", "Lampe · S5.Q0", "Ersatz · S5.I15"]);
  click(tile("DI3"));
  assert.equal(tile("DI3").getAttribute("aria-pressed"), "true");
  assert.equal(I("assign").disabled, true);
  assert.deepEqual(I("symbol").children.slice(1).map((node) => node.value), ["START", "ERSATZ"]);
  choose(I("symbol"), "START");
  assert.match(tile("DI3").textContent, /Frei/, "Symbolwahl allein verdrahtet nichts");
  press("assign");
  assert.equal(tile("DI3").dataset.linked, "true");
  assert.match(tile("DI3").textContent, /Start$/);
  coverage(f, 1, 2);
  assert.deepEqual(texts(I("unused").querySelectorAll("li")), ["Lampe · S5.Q0", "Ersatz · S5.I15"]);

  choose(I("station"), "1");
  assert.deepEqual(channelNames(), range("DI", 8), "Beim Stationswechsel den neuen Steckplatz auswählen");
  click(tile("DI3"));
  assert.equal(I("symbol").children.find((option) => option.value === "START").disabled, true, "Auch stationsübergreifend keine Doppelbelegung");
  choose(I("station"), "2");
  click(tile("DI3"));
  choose(I("symbol"), "ERSATZ");
  f.confirm(/bestehende Zuordnung.*ersetzen/, false);
  press("assign");
  assert.match(tile("DI3").textContent, /Start$/);
  f.confirm(/bestehende Zuordnung.*ersetzen/);
  press("assign");
  assert.match(tile("DI3").textContent, /Ersatz$/);
  click(tile("DO5"));
  assert.deepEqual(I("symbol").children.slice(1).map((node) => node.value), ["LAMPE"]);
  assert.equal(I("unlink").disabled, true);
  assert.equal(f.downloads.length, 0, "Kein Speichern bei Kopplung, Auswahl und Bearbeitung");
  assert.deepEqual(await f.download(), { ...sampleMap(), project, links: [link("DI", 3, "Ersatz")] });
  click(tile("DI3"));
  press("unlink");
  assert.match(tile("DI3").textContent, /Frei$/);
  coverage(f, 0, 3);
  assert.match(I("status").textContent, /Zuordnung gelöst/);
  assert.deepEqual(await f.download(), { ...sampleMap(), project, links: [] });
  busUnchanged();
});

test("Passendes Simulator-Abbild: Signalbits lesend per Symboladresse, Ablauf ohne Verlust der Zuordnung", async (t) => {
  const project = sampleProject();
  project.addresses.push(6);
  project.symbols[1] = { ...project.symbols[1], address: 6, bit: 15 };
  const f = fixture(t, project);
  await f.loadPlan();
  const busUnchanged = f.guardBus();
  f.press("couple");
  f.choose(f.I("station"), "2");
  f.editChannel("DI3", "START");
  f.editChannel("DO5", "LAMPE");
  assert.deepEqual(f.values(), ["—", "—"]);
  assert.match(f.I("probe-status").textContent, /kein frisches, eindeutig passendes Simulator-Abbild/);
  const rows = [{ address: 6, inputs: 0x8000, outputs: 0 }, { address: 5, inputs: 1, outputs: 0x8000 }];
  f.publish({ stations: rows, mode: "STOP" });
  assert.deepEqual(f.values(), ["TRUE", "FALSE"], "Symboladresse, Port und Bit, keine Busadresse oder Kanalnummer");
  assert.match(f.I("probe-status").textContent, /passendes Simulator-Abbild · STOP/);
  assert.match(f.I("probe-items").textContent, /Busadresse 9.*DI3.*Start · S5\.I0.*DO5.*Lampe · S6\.Q15/s);
  f.publish({ stations: [{ address: 5, inputs: 0, outputs: 1 }, { address: 6, inputs: 1, outputs: 0x8000 }], mode: "RUN" });
  assert.deepEqual(f.values(), ["FALSE", "TRUE"]);
  for (const stations of [[rows[0]], [rows[0], rows[0]], [rows[0], { ...rows[1], address: 9 }],
    [rows[0], { ...rows[1], inputs: 0x10000 }], [rows[0], { ...rows[1], outputs: "1" }]]) {
    f.publish({ stations });
    assert.deepEqual(f.values(), ["—", "—"], "Mehrdeutige oder unvollständige Abbilder nicht teilweise anzeigen");
  }
  f.publish({ stations: rows, mode: "STOP" });
  assert.deepEqual(f.values(), ["TRUE", "FALSE"]);
  // Nach Fristablauf liefert get() kein Abbild mehr; die Benachrichtigung steht noch aus.
  f.stageSnapshot({ stations: null, mode: null });
  assert.deepEqual(f.values(), ["TRUE", "FALSE"], "Noch kein Adapter-Notify und kein erneutes Rendern");
  for (const [key, value] of [["station", "1"], ["slot", "2"], ["station", "2"]]) {
    f.choose(f.I(key), value);
    assert.ok(f.values().every((bit) => bit === "—"), "Beim Blättern keine abgelaufenen Werte anzeigen");
  }
  assert.deepEqual(f.values(), ["—", "—"], "Die Links bleiben sichtbar, aber ohne alte Signalwerte");
  f.publish({ stations: null, mode: null });
  assert.deepEqual(f.values(), ["—", "—"]);
  assert.equal(f.I("work").hidden, false);
  assert.deepEqual((await f.download()).links, sampleMap().links);
  busUnchanged();
});

test("Exakter Lernstation-Typstand; echte Planeingabe und ST-Wechsel sperren bis zur bewussten Neukopplung", async (t) => {
  const f = fixture(t, null);
  const different = samplePlan();
  different.types[0].vendor += " (abweichender Snapshot)";
  await f.loadPlan(different);
  assert.deepEqual(f.plan(), different, "Der reale Busentwurf akzeptiert diesen Plan unabhängig vom Mappingprofil");
  assert.equal(f.I("couple").disabled, true);
  f.publish({ project: sampleProject() });
  assert.match(f.I("source").textContent, /exakten Lernstation-Typstand/);
  assert.equal(f.I("couple").disabled, true);

  await f.loadPlan();
  f.press("couple");
  f.choose(f.I("station"), "2");
  f.editChannel("DI3", "START");
  f.publish({ stations: [{ address: 5, inputs: 1, outputs: 0 }], mode: "STOP" });
  assert.deepEqual(f.values(), ["TRUE"]);
  f.click(f.B("station-1"));
  assert.equal(f.I("work").hidden, false, "Reine Navigation im Busentwurf ändert den Stand nicht");
  const master = f.B("master");
  master.value = "3";
  master.dispatchEvent(new Event("input"));
  lock(f);
  assert.equal(f.plan(), null);
  assert.equal(f.I("couple").disabled, true);
  assert.equal(master.value, "3", "Offene Planeingabe bleibt unangetastet");
  f.click(f.B("master-reset"));
  lock(f);
  f.confirm(/für denselben Stand wieder aktivieren/, false);
  f.press("couple");
  lock(f);
  f.confirm(/für denselben Stand wieder aktivieren/);
  f.press("couple");
  assert.deepEqual(f.values(), ["TRUE"]);

  const reordered = { symbols: sampleProject().symbols, program: "Lampe := Start;\r\n", addresses: [5] };
  f.publish({ project: reordered });
  assert.equal(f.I("work").hidden, false, "Nur Schlüsselreihenfolge und Zeilenenden sind normalisierbar");
  const edited = sampleProject();
  edited.symbols[0].bit = 1;
  f.publish({ project: edited, stations: null, mode: null });
  lock(f);
  f.confirm(/gesperrte Zuordnung verwerfen.*unverdrahteten Zuordnung/);
  f.press("couple");
  coverage(f, 0, 2);
  assert.deepEqual(f.values(), []);
  f.publish({ project: { ...edited, program: "Lampe := NOT Start;\n" } });
  lock(f);
  f.confirm(/gesperrte Zuordnung verwerfen/);
  f.press("couple");
  master.value = "3";
  master.dispatchEvent(new Event("input"));
  f.click(f.B("master-apply"));
  lock(f);
  assert.deepEqual(f.plan(), { ...samplePlan(), master: 3 });
  f.confirm(/gesperrte Zuordnung verwerfen/);
  f.press("couple");
  coverage(f, 0, 2);
  assert.equal(f.downloads.length, 0);
});

test("Busplan V2 sperrt alte Lernzuordnung und Signalprobe, behält aber den alten Entwurf", async (t) => {
  const f = fixture(t);
  const { I, press, selectFile } = f;
  await f.loadPlan();
  press("couple");
  f.choose(I("station"), "2");
  f.editChannel("DI3", "START");
  const rows = [{ address: 5, inputs: 1, outputs: 0 }];
  f.publish({ stations: rows, mode: "STOP" });
  assert.deepEqual(f.values(), ["TRUE"]);
  const pending = slowFile(sampleMap(), "alter-lernstand.json");
  await selectFile(pending.selected);

  const fixed = fixedPlan();
  const reason = /DP-Runner-Festprofil \(Busplan V2\).*E\/A-Zuordnung.*Dateiimport.*Signalprobe.*gesperrt/;
  await f.previewPlan(fixed);
  assert.match(I("source").textContent, /offene Planeingaben/);
  assert.doesNotMatch(I("source").textContent, reason, "Eine bloße V2-Dateivorschau aktiviert das Festprofil nicht");
  f.click(f.B("file-accept"));
  assert.deepEqual(f.plan(), fixed);
  assert.match(I("source").textContent, reason);
  assert.match(I("status").textContent, reason);
  assert.equal(I("couple").disabled, true);
  assert.equal(I("locked").hidden, false);
  assert.equal(I("work").hidden, true);
  assert.equal(I("file-actions").hidden, true);
  assert.equal(I("accept").disabled, true);
  assert.deepEqual(f.values(), ["—"]);
  assert.equal(f.warnsBeforeUnload(), true, "Ungesicherte Lernzuordnung bleibt erhalten");

  await f.previewPlan();
  assert.equal(f.plan(), null, "Auch unter V2 wird bei offenen Eingaben kein Snapshot freigegeben");
  assert.match(I("source").textContent, /offene Planeingaben/);
  assert.match(I("source").textContent, reason, "Die Sperre folgt dem aktiven V2-Profil, nicht der V1-Vorschau");
  assert.match(I("status").textContent, reason);
  assert.equal(I("couple").disabled, true);
  const busUnchanged = f.guardBus();
  const lockedFile = file(sampleMap());
  let dialogs = 0;
  I("file").addEventListener("click", () => { dialogs++; });
  I("choose").click();
  assert.equal(dialogs, 0);
  I("file").files = [lockedFile];
  I("file").dispatchEvent(new Event("change"));
  I("accept").click();
  I("unlink").click();
  I("save").click();
  await pending.finish();
  assert.equal(lockedFile.reads, 0);
  assert.equal(I("file-status").textContent, "", "Verspätete Lern-Datei erzeugt unter V2 keine Vorschau");
  assert.equal(I("file-actions").hidden, true);
  assert.equal(I("accept").disabled, true);
  assert.equal(f.downloads.length, 0);
  I("probe").dispatchEvent(new Event("toggle"));
  f.publish({ stations: rows, mode: "RUN", project: null });
  assert.match(I("source").textContent, reason, "Sperrgrund auch ohne ST-Entwurf");
  assert.deepEqual(f.values(), ["—"]);
  busUnchanged();

  f.publish({ project: sampleProject() });
  f.click(f.B("file-accept"));
  assert.deepEqual(f.plan(), samplePlan());
  assert.doesNotMatch(I("source").textContent, reason, "Der alte V2-Stand liefert keinen Sperrgrund für V1");
  assert.equal(I("work").hidden, true, "Keine automatische Reaktivierung");
  f.confirm(/für denselben Stand wieder aktivieren/);
  press("couple");
  coverage(f, 1, 1);
  assert.deepEqual((await f.download()).links, [link("DI", 3, "Start")]);
});

test("Dateiimport: beide Stände und Struktur prüfen, erst bewusst übernehmen, keinen ST ausführen", async (t) => {
  const project = { ...sampleProject(), program: "IF ???\n" }; // Der lokale ST-Entwurf muss nicht syntaktisch freigegeben sein.
  const expected = { ...sampleMap(), project };
  const f = fixture(t, project);
  const { I, press, selectFile } = f;
  await f.loadPlan();
  const busUnchanged = f.guardBus();
  assert.match(I("source").textContent, /ST-Syntax ungeprüft/);
  press("couple");
  f.editChannel("DI0", "START");
  const unchanged = () => {
    coverage(f, 1, 1);
    assert.match(f.tile("DI0").textContent, /Start$/);
    assert.equal(f.downloads.length, 0);
    busUnchanged();
  };
  for (const [invalid, error] of [
    [{ ...expected, plan: fixedPlan() }, /DP-Runner-Festprofil.*Dateiimport.*gesperrt/],
    [{ ...expected, plan: { ...samplePlan(), master: 3 } }, /anderer Planstand/],
    [{ ...expected, project: { ...project, program: "IF ??? \n" } }, /anderer ST- oder Symbolstand/],
    [JSON.stringify(expected).replace('"version":1', '"version":1,"versio\\u006e":1'), /Doppelter JSON-Schlüssel/],
    [{ ...expected, approved: true }, /Felder|Eigenschaften|Feld/],
    [{ ...expected, links: [link("DI", 3, "Lampe")] }, /Richtung DI.*Port I/],
    [{ ...expected, links: [link("DI", 3, "Start"), link("DI", 4, "START")] }, /Symbol.*bereits zugeordnet/],
    [{ ...expected, links: [link("DO", 5, "Lampe"), link("DO", 5, "Lampe")] }, /Kanal.*bereits zugeordnet/],
    [{ ...expected, links: [link("DO", 16, "Lampe")] }, /Kanal DO.*0 bis 15/],
    [{ ...expected, project: { ...project, symbols: [{ ...project.symbols[0], bit: 16 }, project.symbols[1]] } }, /Bit.*0 bis 15/],
  ]) {
    await selectFile(file(invalid));
    assert.equal(I("file-status").dataset.error, "true");
    assert.match(I("file-status").textContent, error);
    assert.equal(I("accept").disabled, true);
    unchanged();
  }

  const reordered = (value) => Array.isArray(value) ? value.map(reordered) : value && typeof value === "object"
    ? Object.fromEntries(Object.entries(value).reverse().map(([key, child]) => [key, reordered(child)])) : value;
  const valid = reordered(expected);
  valid.project.program = "IF ???\r\n";
  valid.links[0].symbol = "sTaRt";
  const selected = file(valid, { name: "Datei <img src=x>.json" });
  await selectFile(selected);
  unchanged();
  assert.equal(selected.reads, 1);
  assert.equal(I("file-status").querySelector("bdi").textContent, selected.name);
  assert.equal(f.panel.querySelector("img"), null);
  assert.match(I("file-status").textContent, /passt zu beiden Entwürfen.*Noch nicht übernommen/);
  assert.match(I("accept").textContent, /übernehmen.*bisherige Zuordnung ersetzen/);
  assert.equal(I("file-actions").hidden, false);
  press("accept");
  assert.match(I("file-status").textContent, /Datei übernommen.*unverändert/);
  assert.equal(I("file-actions").hidden, true);
  coverage(f, 2, 0);
  f.choose(I("station"), "2");
  assert.match(f.tile("DI3").textContent, /Start$/);
  assert.match(f.tile("DO5").textContent, /Lampe$/);
  assert.deepEqual(await f.download(), expected);
  busUnchanged();
});

test("Dateiauswahl, Verwerfen, Bus- und ST-Wechsel: verspätete Leseergebnisse übernehmen nichts", async (t) => {
  const f = fixture(t);
  const { I, press, selectFile } = f;
  await f.loadPlan();
  press("couple");
  function fileUI() { return ["file-actions", "file-status", "coverage"].map((key) => state(I(key))); }
  const first = slowFile(sampleMap(), "alt.json");
  await selectFile(first.selected);
  assert.equal(I("accept").disabled, true);
  assert.match(I("file-status").textContent, /wird lokal gelesen/);
  const other = { ...sampleMap(), links: [link("DI", 3, "Start")] };
  await selectFile(file(other, { name: "aktuell.json" }));
  const preview = fileUI();
  await first.finish();
  assert.deepEqual(fileUI(), preview, "Verspätete ältere Datei ersetzt auch keine bereits geprüfte Vorschau");
  press("accept");
  coverage(f, 1, 1);

  const discarded = slowFile(sampleMap(), "verworfen.json");
  await selectFile(discarded.selected);
  press("cancel");
  const canceled = fileUI();
  await discarded.finish(new Error("Verspäteter Lesefehler"));
  assert.deepEqual(fileUI(), canceled);

  const oldPlan = slowFile(sampleMap(), "alter-plan.json");
  await selectFile(oldPlan.selected);
  await f.previewPlan({ ...samplePlan(), master: 3 });
  lock(f);
  f.click(f.B("file-cancel"));
  f.confirm(/für denselben Stand wieder aktivieren/);
  press("couple");
  const restored = fileUI();
  await oldPlan.finish();
  assert.deepEqual(fileUI(), restored, "Auch beim bewusst wieder aktivierten Plan bleibt das alte Ergebnis ungültig");

  const oldST = slowFile(sampleMap(), "alter-st.json");
  await selectFile(oldST.selected);
  f.publish({ project: { ...sampleProject(), program: "Lampe := FALSE;\n" } });
  lock(f);
  f.confirm(/gesperrte Zuordnung verwerfen/);
  press("couple");
  const recoupled = fileUI();
  await oldST.finish();
  assert.deepEqual(fileUI(), recoupled);
  assert.equal(I("accept").disabled, true);
  coverage(f, 0, 2);
  assert.equal(f.downloads.length, 0);
});

test("Laufender ST-Import (project=null) entwertet Dateivorschau und ausstehenden Lesevorgang", async (t) => {
  const f = fixture(t);
  const { I, press, selectFile } = f;
  await f.loadPlan();
  press("couple");
  f.choose(I("station"), "2");
  f.editChannel("DI3", "START");

  const pending = slowFile(sampleMap(), "noch-nicht-gelesen.json");
  for (const [selected, ready] of [[file(sampleMap()), true], [pending.selected, false]]) {
    await selectFile(selected);
    assert.equal(I("file-actions").hidden, false);
    assert.equal(I("accept").disabled, !ready);
    f.publish({ project: null });
    lock(f);
    f.publish({ project: sampleProject() });
    lock(f);
    f.confirm(/für denselben Stand wieder aktivieren/);
    press("couple");
    assert.equal(I("work").hidden, false);
    assert.equal(I("file-actions").hidden, true);
    assert.equal(I("accept").disabled, true);
    coverage(f, 1, 1);
  }
  const status = state(I("file-status"));
  await pending.finish();
  assert.deepEqual(state(I("file-status")), status, "Die verspätete Datei darf auch nach der Neukopplung nicht wieder erscheinen");
  assert.equal(I("file-actions").hidden, true);
  assert.equal(I("accept").disabled, true);
  coverage(f, 1, 1);
  assert.equal(f.downloads.length, 0);
});

test("Gesperrte Zuordnung: Rettungsdownload nur bestätigt, mit Originaldaten und ohne Reaktivierung", async (t) => {
  const f = fixture(t);
  const originalPlan = samplePlan();
  const originalProject = sampleProject();
  await f.loadPlan(originalPlan);
  f.press("couple");
  f.choose(f.I("station"), "2");
  f.editChannel("DI3", "START");
  f.editChannel("DO0", "LAMPE");

  const master = f.B("master");
  master.value = "3";
  master.dispatchEvent(new Event("input"));
  f.click(f.B("master-apply"));
  f.publish({ project: { ...originalProject, program: "Lampe := FALSE;\n" } });
  lock(f);
  assert.equal(f.downloads.length, 0);
  const busUnchanged = f.guardBus();

  f.confirm(/\S/, false);
  f.press("rescue");
  assert.equal(f.downloads.length, 0, "Abgebrochene Rettung darf nichts herunterladen");
  lock(f);

  f.confirm(/\S/);
  assert.deepEqual(await f.download("rescue"), {
    ...sampleMap(), plan: originalPlan, project: originalProject,
    links: [link("DI", 3, "Start"), link("DO", 0, "Lampe")],
  });
  lock(f);
  busUnchanged();
});

test("beforeunload warnt bei ungesicherten Linkänderungen auch nach Downloadstart", async (t) => {
  const f = fixture(t);
  assert.equal(f.warnsBeforeUnload(), false, "Kein Hinweis ohne Zuordnung");
  await f.loadPlan();
  f.press("couple");
  f.choose(f.I("station"), "2");
  f.editChannel("DI3");
  f.choose(f.I("symbol"), "START");
  assert.equal(f.warnsBeforeUnload(), false, "Kopplung und Auswahl sind noch keine Linkänderung");
  f.press("assign");
  assert.equal(f.warnsBeforeUnload(), true, "Ungesicherte Zuweisung beim Seitenwechsel melden");
  assert.deepEqual((await f.download()).links, [link("DI", 3, "Start")]);
  assert.equal(f.warnsBeforeUnload(), true, "Ein gestarteter Download bestätigt keine Speicherung und darf die Warnung nicht aufheben");
  f.editChannel("DO5");
  f.editChannel("DI3");
  f.press("unlink");
  assert.equal(f.warnsBeforeUnload(), false, "Wiederherstellung der leeren Ausgangsbasis hebt die Warnung auf");

  await f.selectFile(file({ ...sampleMap(), links: [link("DI", 3, "Start")] }));
  f.press("accept");
  coverage(f, 1, 1);
  assert.equal(f.warnsBeforeUnload(), false, "Übernommene Links bilden eine neue Ausgangsbasis");
  f.choose(f.I("station"), "2");
  f.editChannel("DI3");
  f.press("unlink");
  coverage(f, 0, 2);
  assert.equal(f.warnsBeforeUnload(), true, "Löschung eines übernommenen Links melden");
  f.publish({ project: { ...sampleProject(), program: "Lampe := FALSE;\n" } });
  lock(f);
  assert.equal(f.warnsBeforeUnload(), true, "Die Sperre allein sichert keine Linkänderung");
});

test("2 MiB UTF-8: echte Download-Grenze, Übermaß vor und nach Dateilesen abweisen", async (t) => {
  const project = { ...sampleProject(), program: "(* Größe *)\n" };
  const map = { ...sampleMap(), project, links: [] };
  const padding = MAX_BYTES - enc.encode(JSON.stringify(map)).byteLength;
  // ASCII-Symbolname plus Mehrbyte-ST: exakt 2 MiB, weniger als 2 MiB Zeichen.
  project.symbols[0].name += "x".repeat(padding);
  const text = JSON.stringify(map);
  assert.ok(text.length < MAX_BYTES);
  assert.equal(enc.encode(text).byteLength, MAX_BYTES);
  const f = fixture(t, project);
  await f.loadPlan();
  f.press("couple");
  assert.equal(f.downloads.length, 0);
  const saved = await f.download();
  assert.equal(f.downloads[0].blob.size, MAX_BYTES);
  assert.equal(saved.project.program, project.program);
  assert.ok(saved.project.symbols[0].name === project.symbols[0].name);
  f.choose(f.I("slot"), "2");
  f.editChannel("DO0", "LAMPE"); // Schon der kurze zusätzliche Link überschreitet die Gesamtgrenze.
  assert.match(f.I("status").textContent, /2 MiB/);
  coverage(f, 0, 2);
  assert.equal(f.downloads.length, 1);

  const tooLarge = file(`${text} `);
  await f.selectFile(tooLarge);
  assert.equal(tooLarge.reads, 0);
  assert.match(f.I("file-status").textContent, /2 MiB/);
  const understated = file(`${text} `, { size: MAX_BYTES });
  await f.selectFile(understated);
  assert.equal(understated.reads, 1);
  assert.match(f.I("file-status").textContent, /2 MiB/);
  assert.equal(f.I("accept").disabled, true);
  const exact = file(text);
  await f.selectFile(exact);
  assert.equal(exact.reads, 1);
  assert.equal(f.I("accept").disabled, false, f.I("file-status").textContent);
  f.press("accept");
  coverage(f, 0, 2);
  assert.equal(f.downloads.length, 1, "Import ist kein Download");
});
