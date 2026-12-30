"use strict";

const assert = require("node:assert/strict");
const { Blob } = require("node:buffer");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { test } = require("node:test");
const { runInNewContext } = require("node:vm");
const { htmlDocument } = require("./support/offline-dom.cjs");
const gsd = require("../../web/gsd.js");

const read = (path) => readFileSync(join(__dirname, "../..", path), "utf8");
const html = read("web/index.html");
const example = read("examples/lernstation.gsd");
const packageText = read("examples/lernstation.bus.json");
const examplePlan = () => JSON.parse(packageText);
const bytes = (text) => new TextEncoder().encode(text);
const flush = () => new Promise(setImmediate);
const MAX_BYTES = 1024 * 1024;
const emptyPlan = { format: "sentinel-dp-plan", version: 1, master: 2, types: [], stations: [] };
const offlineScripts = ["gsd.js", "bus-plan.js", "bus-panel.js", "gsd-panel.js"];
const ioScripts = ["io-map.js", "io-map-panel.js"];
const runnerLabel = /DP-Runner\s*·\s*ET\s*200L\s+0x0017/i;
const noGsd = /Keine Hersteller-GSD\.\s*Keine Geräteprüfung oder Freigabe\./i;
const fixedReason = /DP-Runner|Festprofil|festes Profil|(?:Busentwurf|Busplan).*Version 2/i;
const runnerExample = () => read("examples/et200l-runner.bus.json");
const learningMap = () => read("examples/lernstation.io.json");

function file(name, payload = packageText, options = {}) {
  const data = typeof payload === "string" ? bytes(payload) : Uint8Array.from(payload);
  return {
    name, size: options.size ?? data.byteLength, reads: 0,
    async arrayBuffer() { this.reads++; return options.read ? options.read() : data.buffer; },
  };
}

function deferred() {
  let resolve, reject;
  const promise = new Promise((ok, fail) => { resolve = ok; reject = fail; });
  return { promise, resolve, reject };
}

function fixture(t, project = null) {
  const effects = [], downloads = [], confirms = [], confirmations = [], revoked = [], timers = [];
  const urls = new Map();
  const listeners = new Set();
  let snapshot = { project, error: null, stations: null, mode: null };
  // Synthetische Veröffentlichung am vorhandenen Simulatoradapter; kein app.js und kein Polling.
  const adapter = Object.freeze({ get: () => snapshot,
    subscribe(listener) { listeners.add(listener); return () => listeners.delete(listener); } });
  let nextUrl = 0;
  const faults = {};
  const forbid = (what) => () => { effects.push(what); throw new Error(`Nicht erlaubter Zugriff: ${what}`); };
  const { document, root } = htmlDocument(html, forbid, (link) => {
    if (!link.download || !urls.has(link.href)) return forbid(`Navigation: ${link.href}`)();
    if (faults.click) throw new Error("Download blockiert");
    downloads.push({ name: link.download, blob: urls.get(link.href), url: link.href });
  });
  const $ = (id) => document.getElementById(id);
  const B = (name) => $(`bus-${name}`);
  const G = (name) => $(`gsd-${name}`);
  const preserved = ["programm", "symbols", "mode", "stationen", "hardware", "save", "run", "stop"];
  $("editor").value = "VAR Test : BOOL; END_VAR\nTest := TRUE;";
  $("addresses").value = "5, 6";
  $("mode").textContent = "Modus: STOP";
  $("station-cards").textContent = "Simulierte Stationen: 5, 6";
  $("hardware-status").textContent = "Keine Verbindung";
  for (const id of ["editor", "addresses", "project-file", "save", "export", "import", "run", "stop", "bench-download", "open-live"]) {
    for (const name of ["click", "input", "change", "submit"]) $(id).addEventListener(name, forbid(`#${id}:${name}`));
  }
  const domState = (node) => [node.tagName, node.id, node.value, node.textContent, node.className, node.href,
    node.disabled, node.hidden, node.open, [...node.attributes], { ...node.dataset }, node.children.map(domState)];
  const before = preserved.map((id) => domState($(id)));
  const storage = (name) => new Proxy({}, {
    get: (_, key) => forbid(`${name}.${String(key)} lesen`)(),
    set: (_, key) => forbid(`${name}.${String(key)} schreiben`)(),
  });
  const network = Object.fromEntries(["fetch", "XMLHttpRequest", "WebSocket", "EventSource", "Worker", "SharedWorker"].map((name) => [name, forbid(name)]));
  const guards = {
    ...network, localStorage: storage("localStorage"), sessionStorage: storage("sessionStorage"),
    indexedDB: { open: forbid("indexedDB.open") }, caches: { open: forbid("caches.open") },
    open: forbid("window.open"),
    navigator: { sendBeacon: forbid("sendBeacon"), usb: { requestDevice: forbid("USB") }, serial: { requestPort: forbid("Serial") } },
  };
  const browser = Object.assign(new EventTarget(), guards, {
    document, Blob, TextEncoder, TextDecoder, SentinelSimulatorSnapshot: adapter,
    confirm(message) { confirms.push(message); return confirmations.shift() ?? false; },
    URL: {
      createObjectURL(blob) {
        assert.ok(blob instanceof Blob);
        if (faults.url) throw new Error("Keine Objekt-URL");
        const url = `blob:sentinel-test/${++nextUrl}`;
        urls.set(url, blob);
        return url;
      },
      revokeObjectURL(url) {
        assert.equal(urls.delete(url), true, "Nur tatsächlich erstellte Objekt-URLs freigeben");
        revoked.push(url);
      },
    },
    setTimeout(callback) { timers.push(callback); },
  });
  document.defaultView = browser;
  t.after(() => {
    for (const timer of timers.splice(0)) timer();
    assert.equal(urls.size, 0, "Objekt-URLs dürfen nicht liegen bleiben");
    assert.deepEqual(effects, [], "Kein Netzwerk-, Speicher-, Hardware- oder fremder UI-Zugriff");
    assert.deepEqual(preserved.map((id) => domState($(id))), before, "ST, Simulator und Hardware-UI unverändert");
  });
  const wantedScripts = project === null ? offlineScripts : [...offlineScripts, ...ioScripts];
  const scripts = root.querySelectorAll("script").filter((tag) => wantedScripts.includes(tag.getAttribute("src")));
  assert.deepEqual(scripts.map((tag) => tag.getAttribute("src")), wantedScripts);
  const sources = scripts.map((tag) => {
    assert.notEqual(tag.getAttribute("defer"), null);
    return read(`web/${tag.getAttribute("src")}`);
  });
  runInNewContext(sources.join("\n;\n"), { window: browser, document, Blob, TextEncoder, TextDecoder, ...guards }, { filename: "index.html: Offline-Skripte" });

  function click(node) {
    assert.ok(node, "Bedienelement fehlt");
    assert.equal(node.disabled, false);
    for (let ancestor = node; ancestor; ancestor = ancestor.parentNode) {
      assert.equal(ancestor.hidden, false, `Verstecktes Bedienelement: ${node.id ?? node.textContent}`);
      if (ancestor.tagName === "DETAILS" && !ancestor.open) assert.equal(node, ancestor.querySelector("summary"));
    }
    node.click();
  }
  function pick(input, selected) {
    assert.equal(input.type, "file");
    input.files = selected ? [selected] : [];
    input.dispatchEvent(new Event("change"));
    return flush();
  }
  const rows = () => G("entries").children;
  function action(row, label) {
    const button = row.querySelectorAll("button").find((node) => node.textContent === label);
    assert.ok(button, `Katalogaktion fehlt: ${label}`);
    return button;
  }
  const clickBus = (name) => click(B(name));
  function input(name, value) {
    const node = B(name);
    assert.ok(node, `Eingabefeld fehlt: ${name}`);
    node.value = value;
    assert.equal(node.value, value);
    node.dispatchEvent(new Event(node.tagName === "SELECT" ? "change" : "input"));
  }
  return {
    B, G, document, root, rows, action, click, clickBus, input, downloads, revoked, confirms, confirmations, faults,
    bus: browser.SentinelBusPanel,
    I: (name) => $(`iomap-${name}`),
    publish(patch) { snapshot = { ...snapshot, ...patch }; for (const listener of listeners) listener(); },
    pickBus: (selected) => pick(B("file"), selected),
    pickGsd: (selected) => pick(G("file"), selected),
    pickMap: (selected) => pick($("iomap-file"), selected),
    async importGsd(name = "lernstation.gsd", text = example) {
      click(G("choose"));
      await pick(G("file"), file(name, text));
      assert.equal(G("preview").hidden, false, G("status").textContent);
      click(G("accept"));
      return rows().at(-1);
    },
    start(row = rows()[0]) { click(action(row, "Station planen")); },
    add(address, row = rows()[0]) { click(action(row, "Station planen")); input("add-address", address); clickBus("add-accept"); },
    stations() { return B("line").querySelectorAll(".bus-station-toggle"); },
    error(pattern, name = "status") {
      assert.equal(B(name).dataset.error, "true", B(name).textContent);
      assert.match(B(name).textContent, pattern);
    },
    warns() {
      const event = new Event("beforeunload", { cancelable: true });
      // Node-Event hat nicht dieselbe beschreibbare returnValue-Eigenschaft wie BeforeUnloadEvent.
      Object.defineProperty(event, "returnValue", { value: "", writable: true });
      browser.dispatchEvent(event);
      return event.defaultPrevented;
    },
    runTimers() { for (const timer of timers.splice(0)) timer(); },
    async download() {
      const count = downloads.length;
      clickBus("download");
      assert.equal(downloads.length, count + 1, B("status").textContent);
      const saved = downloads.at(-1);
      assert.equal(saved.name, "sentinel-dp-plan.json");
      assert.match(saved.blob.type, /^application\/json(?:;.*utf-8)?$/i);
      return JSON.parse(await saved.blob.text());
    },
  };
}

test("index.html und GSD-Anbindung: Strang, lokale Auswahl und expliziter Einstieg erst aus dem Sitzungskatalog", async (t) => {
  const f = fixture(t);
  const link = f.root.querySelector("nav").querySelectorAll("a").find((item) => item.href === "#bus-plan");
  assert.match(link?.textContent ?? "", /PROFIBUS-Busentwurf/);
  assert.equal(f.B("plan").getAttribute("aria-labelledby"), "bus-title");
  assert.equal(f.B("strand").tagName, "DETAILS");
  const summary = f.B("strand").children[0];
  assert.equal(summary.tagName, "SUMMARY");
  assert.match(summary.textContent, /PROFIBUS-DP-Strang/);
  assert.match(f.B("line").textContent, /neutrales Offlineprofil/);
  assert.equal(f.B("master-current").textContent, "Adresse 2");
  assert.deepEqual(await f.download(), emptyPlan);
  assert.equal(f.warns(), false);
  f.click(summary);
  assert.equal(f.B("strand").open, false);

  await f.pickGsd(file("unbrauchbar.gsd", "nicht GSD"));
  assert.equal(f.G("status").dataset.error, "true");
  assert.equal(f.G("accept").disabled, true);
  assert.equal(f.rows().length, 0);
  await f.pickGsd(file("lernstation.gsd", example));
  assert.equal(f.G("preview").hidden, false);
  assert.equal(f.G("catalog").querySelectorAll("button").some((node) => node.textContent === "Station planen"), false);
  assert.equal(f.B("add").hidden, true);
  f.click(f.G("accept"));
  assert.equal(f.rows().length, 1);
  assert.equal(f.B("strand").open, false);
  assert.equal(f.B("add").hidden, true);
  assert.equal(f.stations().length, 0);

  const stale = f.action(f.rows()[0], "Station planen");
  f.click(f.action(f.rows()[0], "Entfernen"));
  stale.dispatchEvent(new Event("click")); // Auch ein altes UI-Handle darf keine Station mehr auswählen.
  assert.equal(f.B("add").hidden, true);
  await f.importGsd();
  f.start();
  assert.equal(f.B("strand").open, true);
  assert.equal(f.B("add").hidden, false);
  assert.match(f.B("add-model").textContent, /Lernstation.*0x5A31/);
  assert.equal(f.document.activeElement, f.B("add-address"));
  assert.equal(f.B("add-address").value, "");
  assert.equal(f.stations().length, 0);
  assert.equal(f.warns(), true);
  f.clickBus("add-accept");
  f.error(/Dezimaladresse von 0 bis 125/);
  f.clickBus("add-cancel");
  assert.equal(f.B("add").hidden, true);
  assert.equal(f.warns(), false);
  assert.deepEqual(await f.download(), emptyPlan);
});

test("Entfernter Katalogeintrag: offene Stationsauswahl verfällt auch bei gleicher Identnummer, angelegte Station bleibt", async (t) => {
  const f = fixture(t);
  const a = await f.importGsd();
  f.add("5", a);
  f.clickBus("slot-2");
  f.input("slot-module", "0");
  f.clickBus("slot-module-apply");
  const before = await f.download();

  f.start(a);
  f.input("add-address", "6");
  assert.match(f.B("add-model").textContent, /Lernstation.*0x5A31/);
  f.click(f.action(a, "Entfernen"));
  assert.equal(f.rows().length, 0);
  const b = await f.importGsd("ersatz.gsd", example.replace('"Lernstation"', '"Ersatztyp"'));
  assert.match(b.querySelector("summary").textContent, /Ersatztyp/);

  // Auch eine verspätete Bestätigung darf weder A noch dessen Ersatz B anlegen.
  f.B("add-accept").dispatchEvent(new Event("click"));
  assert.equal(f.stations().length, 1);
  assert.match(f.B("station-1").textContent, /^Adresse 5 .*Lernstation/);
  if (!f.B("add").hidden) f.clickBus("add-cancel");
  assert.deepEqual(await f.download(), before);
});

test("Master und Stationen: inklusive Grenzen, Konflikte, stabile IDs und bestätigtes Entfernen", async (t) => {
  const f = fixture(t);
  await f.importGsd();
  f.input("master", "126");
  f.clickBus("master-apply");
  f.error(/Dezimaladresse von 0 bis 125/);
  assert.equal(f.B("master").getAttribute("aria-invalid"), "true");
  assert.equal(f.B("master-current").textContent, "Adresse 2");
  f.clickBus("master-reset");
  assert.equal(f.B("master").value, "2");
  assert.equal(f.B("master").getAttribute("aria-invalid"), "false");
  assert.equal(f.warns(), false);
  f.input("master", "125");
  f.clickBus("master-apply");
  assert.equal(f.B("master-current").textContent, "Adresse 125");
  f.add("125");
  f.error(/für den Offline-Master reserviert/);
  f.input("add-address", "0");
  f.clickBus("add-accept");
  assert.equal(f.B("station-1").getAttribute("aria-controls"), "bus-editor-1");
  f.add("0");
  f.error(/bereits an eine Station vergeben/);
  f.input("add-address", "6");
  f.clickBus("add-accept");
  f.input("master", "0");
  f.clickBus("master-apply");
  f.error(/für den Offline-Master reserviert/);
  assert.equal(f.B("master-current").textContent, "Adresse 125");
  f.clickBus("master-reset");
  for (const [value, message] of [["0", /bereits an eine Station vergeben/], ["125", /für den Offline-Master reserviert/], ["1.5", /Dezimaladresse/]]) {
    f.input("station-address", value);
    f.clickBus("station-address-apply");
    f.error(message);
    assert.match(f.B("station-2").textContent, /^Adresse 6 /);
  }
  f.input("station-address", "9");
  f.clickBus("station-address-apply");
  assert.match(f.B("station-2").textContent, /^Adresse 9 /);
  assert.equal(f.document.activeElement, f.B("station-address"));
  const saved = await f.download();
  assert.equal(saved.master, 125);
  assert.deepEqual(saved.stations.map(({ id, address }) => [id, address]), [[1, 0], [2, 9]]);
  assert.equal(saved.types.length, 1);
  f.input("station-address", "7");
  f.confirmations.push(false);
  f.clickBus("station-remove");
  assert.match(f.confirms.at(-1), /Adresse 9.*entfernen/);
  assert.match(f.B("status").textContent, /Entfernen abgebrochen/);
  assert.equal(f.B("station-address").value, "7");
  f.confirmations.push(true);
  f.clickBus("station-remove");
  assert.equal(f.B("station-2"), null);
  assert.doesNotMatch(f.B("dirty").textContent, /Nicht übernommene/);
  assert.deepEqual((await f.download()).stations, [saved.stations[0]]);
  f.clickBus("station-1");
  f.confirmations.push(true);
  f.clickBus("station-remove");
  assert.equal(f.B("empty").hidden, false);
  assert.deepEqual(await f.download(), { ...emptyPlan, master: 125 });
});

test("Steckplatzkacheln und Parameter: Entwurf mit Lücken, wiederholte Module und getrennte Stationsbytes", async (t) => {
  const f = fixture(t);
  const source = example.replace('Model_Name="Lernstation"', 'Model_Name="Übung <img src=x>"')
    .replace("Max_Input_Len=8", "Max_Input_Len=0").replace("Max_Output_Len=8", "Max_Output_Len=0")
    .replace("Max_Data_Len=16", "Max_Data_Len=0").replace("User_Prm_Data_Len=3", "User_Prm_Data_Len=3\nMax_User_Prm_Data_Len=7");
  const snapshot = gsd.parse(bytes(source));
  await f.importGsd("nicht-im-export.gsd", source);
  f.add("5");
  f.add("6");
  assert.equal(f.B("station-2").querySelector("bdi").textContent, snapshot.name);
  assert.equal(f.B("line").querySelector("img"), null);
  assert.match(f.B("line").textContent, /0\/4 Steckplätze belegt · Unvollständig/);
  const draft = await f.download();
  assert.deepEqual(draft, { ...emptyPlan, types: [snapshot], stations: [1, 2].map((id) => ({
    id, address: id + 4, ident: 23089, slots: [], parameters: [0, 2, 16],
  })) });

  f.clickBus("station-1");
  assert.deepEqual(f.B("editor-1").querySelector(".bus-slots").querySelectorAll("button").map((node) => node.id),
    [1, 2, 3, 4].map((n) => `bus-slot-${n}`));
  assert.equal(f.B("station-1").getAttribute("aria-expanded"), "true");
  f.clickBus("slot-4");
  assert.equal(f.B("slot-4").getAttribute("aria-pressed"), "true");
  assert.equal(f.document.activeElement, f.B("slot-module"));
  assert.deepEqual(f.B("slot-module").children.map((node) => node.value), ["", "0", "1", "2"]);
  f.input("slot-module", "2");
  f.clickBus("slot-1");
  assert.equal(f.B("slot-module").value, "");
  f.clickBus("slot-4");
  assert.equal(f.B("slot-module").value, "2");
  f.clickBus("slot-module-apply");
  assert.equal(f.B("slot-4").querySelector("bdi").textContent, "16 DI / 16 DO");
  assert.equal(f.B("editor-1").querySelector("code").textContent, "0x11 0x21");
  f.clickBus("slot-1");
  f.input("slot-module", "2");
  f.clickBus("slot-module-apply");

  for (const [value, message] of [["1 2", /Genau 3 Parameterbytes/], ["1 256 16", /Byte 2.*0–255/]]) {
    f.input("parameters", value);
    f.clickBus("parameters-apply");
    f.error(message);
    assert.equal(f.B("parameters").getAttribute("aria-invalid"), "true");
  }
  f.clickBus("download");
  f.error(/offene Eingaben/);
  assert.equal(f.downloads.length, 1, "Ungültige rohe Parameter dürfen keinen Download auslösen");
  f.clickBus("parameters-reset");
  assert.equal(f.B("parameters").value, "0x00 0x02 0x10");
  f.input("parameters", "255, 0xA0, 0");
  f.clickBus("station-1");
  assert.equal(f.B("station-1").getAttribute("aria-expanded"), "false");
  f.clickBus("station-2");
  assert.equal(f.B("parameters").value, "0x00 0x02 0x10");
  f.clickBus("station-1");
  assert.equal(f.B("parameters").value, "255, 0xA0, 0");
  f.clickBus("parameters-apply");
  assert.equal(f.B("parameters").value, "0xFF 0xA0 0x00");
  const filled = await f.download();
  const slot = (position) => ({ position, ident: 23089, module: 2 });
  assert.deepEqual(filled, { ...draft, stations: [
    { ...draft.stations[0], slots: [slot(1), slot(4)], parameters: [255, 160, 0] }, draft.stations[1],
  ] });
  f.clickBus("slot-1");
  f.input("slot-module", "");
  f.clickBus("slot-module-apply");
  assert.equal(f.B("slot-1").querySelector("bdi").textContent, "Leer");
  assert.deepEqual((await f.download()).stations[0].slots, [slot(4)]);
});

test("Datei-Rundtrip mit echtem Downloadinhalt und ohne Katalog: Vorschau, Verwerfen, Übernahme", async (t) => {
  const origin = fixture(t);
  await origin.importGsd("einmalig.gsd", example.replace('"Lernstation"', '"Prüfgerät Ä"'));
  origin.add("5");
  origin.clickBus("slot-2");
  origin.input("slot-module", "0");
  origin.clickBus("slot-module-apply");
  const expected = await origin.download();
  const saved = origin.downloads[0];
  const payload = new Uint8Array(await saved.blob.arrayBuffer());
  assert.ok(payload.byteLength > (await saved.blob.text()).length, "UTF-8-Rundtrip mit Nicht-ASCII-Namen");

  const f = fixture(t);
  assert.equal(f.B("file").hidden, true);
  assert.match(f.B("file").accept, /\.json/);
  let pickerClicks = 0;
  f.B("file").addEventListener("click", () => pickerClicks++);
  f.clickBus("load");
  assert.equal(pickerClicks, 1);
  assert.equal(f.rows().length, 0);
  f.input("master", "13");
  f.clickBus("master-apply");
  f.input("master", "17");
  const first = file("Entwurf <img>.JSON", payload);
  await f.pickBus(first);
  assert.equal(first.reads, 1);
  assert.equal(f.B("file-status").querySelector("bdi").textContent, first.name);
  assert.equal(f.B("file-status").querySelector("img"), null);
  assert.match(f.B("file-status").textContent, /Struktur geprüft: 1 Teilnehmer, Masteradresse 2/);
  assert.equal(f.B("file-accept").hidden, false);
  assert.equal(f.stations().length, 0);
  assert.equal(f.B("master-current").textContent, "Adresse 13");
  f.clickBus("file-cancel");
  assert.equal(f.B("file-actions").hidden, true);
  assert.equal(f.B("master").value, "17");
  assert.equal(f.warns(), true);
  await f.pickBus(file(saved.name, payload));
  f.clickBus("file-accept");
  assert.match(f.B("status").textContent, /übernommen.*Sitzungskatalog bleibt unverändert/);
  assert.equal(f.B("master").value, "2");
  assert.equal(f.B("file-status").hidden, true);
  assert.equal(f.warns(), false);
  assert.equal(f.rows().length, 0);
  assert.match(f.B("station-1").textContent, /Prüfgerät Ä/);
  assert.deepEqual(await f.download(), expected);
  f.runTimers();
  assert.deepEqual(f.revoked, f.downloads.map((item) => item.url));
});

test("Dateifehler sind deutsch diagnostiziert und lassen übernommenen Plan und rohe Eingaben intakt", async (t) => {
  const f = fixture(t);
  await f.pickBus(file("gut.json"));
  f.clickBus("file-accept");
  f.clickBus("station-1");
  f.input("parameters", "roh, nicht übernehmen");
  await f.pickBus(file("vorherige-vorschau.json", JSON.stringify(emptyPlan)));
  assert.equal(f.B("file-accept").hidden, false);
  const malformed = (edit) => {
    const plan = examplePlan();
    edit(plan);
    return file("falscher-plan.json", JSON.stringify(plan));
  };
  const cases = [
    [file("falsch.gsd"), /Endung .json/, 0],
    [file("zu-groß.json", "", { size: MAX_BYTES + 1 }), /Dateigröße.*1 MiB/, 0],
    [file("negative-größe.json", "", { size: -1 }), /Ungültige Dateigröße/, 0],
    [file("größenabweichung.json", " ".repeat(MAX_BYTES + 1), { size: 1 }), /gelesenen Daten überschreiten 1 MiB/, 1],
    [file("keine-bytes.json", "", { read: () => ({}) }), /keine Dateibytes/, 1],
    [file("lesefehler.json", "", { read: () => Promise.reject(new Error("EACCES")) }), /Browser konnte die Datei nicht lesen/, 1],
    [file("encoding.json", [0xff]), /kein gültiger UTF-8-Text/, 1],
    [file("syntax.json", "{"), /Ungültiges JSON/, 1],
    [malformed((p) => { p.version = 2; }), /Version 1/, 1],
    [malformed((p) => { p.note = "nicht erlaubt"; }), /nicht erlaubte Felder/, 1],
    [malformed((p) => { p.master = "2"; }), /Masteradresse muss eine Ganzzahl/, 1],
    [malformed((p) => { p.master = p.stations[0].address; }), /für den Offline-Master reserviert/, 1],
    [malformed((p) => { p.stations[1].address = p.stations[0].address; }), /bereits an eine Station vergeben/, 1],
    [malformed((p) => { p.types.push({ ...p.types[0], name: "Zweiter Typstand" }); }), /nur ein Typstand/, 1],
    [malformed((p) => { p.stations[0].ident = 7; }), /fehlt der Gerätetyp/, 1],
    [malformed((p) => { p.stations[0].slots[0].ident = 7; }), /Modul gehört nicht zum Gerätetyp/, 1],
    [malformed((p) => { p.stations[0].slots[0].module = 3; }), /Modulindex muss eine Ganzzahl/, 1],
    [malformed((p) => { p.stations[0].parameters.pop(); }), /Parameterbytes muss genau 3 Einträge/, 1],
    [malformed((p) => { p.stations[0].parameters[0] = 256; }), /Byte 1 muss eine Ganzzahl von 0 bis 255/, 1],
  ];
  for (const [selected, diagnostic, reads] of cases) {
    await f.pickBus(selected);
    assert.equal(selected.reads, reads, selected.name);
    f.error(diagnostic, "file-status");
    assert.equal(f.B("file-accept").hidden, true);
    f.B("file-accept").dispatchEvent(new Event("click")); // Auch nicht sichtbare Bestätigung ist wirkungslos.
    assert.equal(f.B("parameters").value, "roh, nicht übernehmen");
    assert.equal(f.stations().length, 2);
    assert.equal(f.warns(), true);
  }
  const atLimit = file("genau-ein-mib.json", packageText.padEnd(MAX_BYTES, " "));
  assert.equal(atLimit.size, MAX_BYTES);
  await f.pickBus(atLimit);
  assert.equal(f.B("file-accept").hidden, false);
  f.clickBus("file-cancel");
  f.clickBus("parameters-reset");
  assert.deepEqual(await f.download(), examplePlan());
});

test("Veraltete Dateiauswahl: neueres Ergebnis, Verwerfen, Picker und Eingabe gewinnen gegen späte Antworten", async (t) => {
  const f = fixture(t);
  await f.importGsd();
  f.add("7");
  const slowSelection = () => {
    const result = deferred();
    return { ...result, begun: f.pickBus(file("alt.json", "", { read: () => result.promise })) };
  };
  const drop = [
    () => f.clickBus("file-cancel"),
    () => f.clickBus("load"),
    () => f.input("master", "27"),
  ];
  for (const invalidate of drop) {
    const slow = slowSelection();
    await slow.begun;
    assert.match(f.B("file-status").textContent, /Wird lokal gelesen/);
    assert.equal(f.B("file-accept").hidden, true);
    invalidate();
    slow.resolve(bytes(packageText).buffer);
    await flush();
    assert.equal(f.B("file-status").hidden, true);
    assert.equal(f.B("file-actions").hidden, true);
    f.B("file-accept").dispatchEvent(new Event("click"));
    assert.match(f.B("station-1").textContent, /^Adresse 7 /);
  }
  for (const finish of [(pending) => pending.resolve(bytes(packageText).buffer), (pending) => pending.reject(new Error("alt"))]) {
    const slow = slowSelection();
    await slow.begun;
    await f.pickBus(file("neu.json", JSON.stringify({ ...emptyPlan, master: 99 })));
    finish(slow);
    await flush();
    assert.match(f.B("file-status").textContent, /neu\.json.*Masteradresse 99/);
    assert.equal(f.B("file-accept").hidden, false);
  }
  f.clickBus("file-accept");
  assert.equal(f.B("master").value, "99");
  assert.equal(f.stations().length, 0);
  assert.equal(f.rows().length, 1);
  assert.doesNotMatch(f.B("dirty").textContent, /Nicht übernommene/);
  assert.deepEqual(await f.download(), { ...emptyPlan, master: 99 });
});

test("GSD-Vorschau vergleicht ohne Katalogübernahme, auch bei belegter Identnummer", async (t) => {
  const f = fixture(t);
  const compare = () => f.click(f.G("compare"));
  const result = f.G("comparison");
  assert.equal(result.getAttribute("role"), "status");
  await f.pickGsd(file("probe.gsd", example));
  compare();
  assert.match(result.textContent, /0x5A31.*nicht vorhanden/);
  await f.pickBus(file("entwurf.json"));
  assert.match(result.textContent, /erneut vergleichen/);
  compare();
  assert.match(result.textContent, /offene Eingaben/);
  f.clickBus("file-accept");
  const before = f.bus.getDiagnosisPlan();
  compare();
  assert.match(result.textContent, /0x5A31.*S5, S9.*stimmt überein/);
  assert.equal(f.rows().length, 0);
  assert.equal(f.warns(), false);
  f.click(f.G("accept"));
  assert.equal(result.textContent, "");
  const other = example.replace("GSD_Revision=2", "GSD_Revision=3").replace('"8 DO" 0x20', '"8 DO" 0x21');
  await f.pickGsd(file("andere.gsd", other));
  assert.equal(f.G("accept").disabled, true);
  compare();
  assert.match(result.textContent, /weicht ab: GSD-Revision · Moduldefinitionen Nr. 2/);
  assert.equal(result.dataset.error, "true");
  assert.equal(f.rows().length, 1);
  assert.deepEqual(f.bus.getDiagnosisPlan(), before);
  assert.equal(f.downloads.length, 0);
  assert.equal(f.B("add").hidden, true);
  f.click(f.G("discard"));
  f.G("compare").dispatchEvent(new Event("click"));
  assert.equal(result.textContent, "");
  assert.deepEqual(await f.download(), examplePlan());
});

test("Keine alte Typbestätigung bei Rohentwurf, offener Stationswahl, Dateitausch und Runner", async (t) => {
  const f = fixture(t);
  await f.importGsd();
  await f.pickBus(file("plan.json"));
  f.clickBus("file-accept");
  const result = () => f.G("comparison").textContent;
  const compare = () => f.click(f.G("compare"));
  await f.pickGsd(file("typ.gsd", example));
  compare();
  assert.match(result(), /stimmt überein/);
  f.clickBus("station-1");
  f.input("station-address", "8");
  assert.match(result(), /erneut vergleichen/);
  compare();
  assert.match(result(), /offene Eingaben/);
  f.clickBus("station-address-reset");
  assert.doesNotMatch(result(), /stimmt überein/);
  compare();
  f.start();
  assert.match(result(), /erneut vergleichen/);
  compare();
  assert.match(result(), /offene Eingaben/);
  f.clickBus("add-cancel");
  compare();
  assert.match(result(), /stimmt überein/);
  const late = deferred();
  const pending = f.pickGsd(file("alt.gsd", example, { read: () => late.promise }));
  assert.equal(result(), "");
  await f.pickGsd(file("neu.gsd", example.replace("0x5A31", "0x0017")));
  late.resolve(bytes(example).buffer);
  await pending;
  await flush();
  compare();
  assert.match(result(), /0x0017.*nicht vorhanden/);
  await f.pickBus(file("runner.json", runnerExample()));
  f.clickBus("file-accept");
  compare();
  assert.match(result(), /DP-Runner/);
  assert.equal(f.G("comparison").dataset.error, "true");
  assert.equal(f.bus.getDiagnosisPlan().version, 2);
});

test("Typstandkonflikt zwischen Datei und GSD-Katalog; nicht planbare Typen bleiben im Katalog", async (t) => {
  const f = fixture(t);
  const changedGsd = example.replace('"Lernstation"', '"Abweichender Typstand"');
  const catalogType = await f.importGsd("abweichend.gsd", changedGsd);
  await f.pickBus(file("entwurf.json"));
  f.clickBus("file-accept");
  assert.deepEqual(f.rows(), [catalogType]);
  assert.match(catalogType.querySelector("summary").textContent, /Abweichender Typstand/);
  assert.match(f.B("station-1").textContent, /Lernstation/);
  f.add("11", catalogType);
  f.error(/bereits einen anderen Typstand/);
  assert.equal(f.stations().length, 2);
  assert.equal(f.B("add-address").value, "11");
  assert.notEqual(f.B("add-address").getAttribute("aria-invalid"), "true");
  f.clickBus("add-cancel");
  assert.deepEqual(await f.download(), examplePlan());

  for (const [name, source] of [
    ["kompakt.gsd", example.replace("0x5A31", "0x5A32").replace("Modular_Station=1", "Modular_Station=0")],
    ["zu-viele-steckplätze.gsd", example.replace("0x5A31", "0x5A33").replace("Max_Module=4", "Max_Module=65")],
  ]) {
    const row = await f.importGsd(name, source);
    f.start(row);
    f.error(/nur modulare GSD-Modelle mit 1–64 Steckplätzen/);
    assert.equal(f.B("add").hidden, true);
    assert.equal(f.stations().length, 2);
  }
  assert.equal(f.rows().length, 3);
  f.click(f.action(catalogType, "Entfernen"));
  const original = await f.importGsd();
  f.add("11", original);
  const extended = await f.download();
  assert.deepEqual(extended.types, examplePlan().types);
  assert.equal(extended.stations.length, 3);
  assert.deepEqual(extended.stations[2], { id: 3, address: 11, ident: 23089, slots: [], parameters: [0, 2, 16] });
});

test("Download mit verdecktem Steckplatzentwurf nennt den betroffenen Platz und öffnet die Stationskarte", async (t) => {
  const f = fixture(t);
  await f.importGsd();
  f.add("5");
  f.clickBus("slot-3");
  f.input("slot-module", "1");
  f.add("6");
  assert.equal(f.B("station-1").getAttribute("aria-expanded"), "false");
  assert.equal(f.B("station-2").getAttribute("aria-expanded"), "true");

  f.clickBus("download");
  assert.equal(f.downloads.length, 0);
  f.error(/\bSteckplatz\s+3\b/i);
  assert.equal(f.B("station-1").getAttribute("aria-expanded"), "true");
  assert.equal(f.B("slot-3").getAttribute("aria-pressed"), "true");
  assert.equal(f.B("slot-module").value, "1");
  f.clickBus("slot-module-apply");
  const saved = await f.download();
  assert.deepEqual(saved.stations[0].slots, [{ position: 3, ident: 23089, module: 1 }]);
  assert.deepEqual(saved.stations[1].slots, []);
});

test("Download blockiert offene Eingaben; kein falscher Speichererfolg bei Browserfehler oder Abbruch", async (t) => {
  const f = fixture(t);
  await f.importGsd();
  f.start();
  f.clickBus("download");
  f.error(/offene Eingaben und die Stationsauswahl/);
  assert.equal(f.downloads.length, 0);
  f.input("add-address", "5");
  f.clickBus("add-accept");
  f.clickBus("slot-3");
  f.input("slot-module", "1");
  f.clickBus("download");
  f.error(/offene Eingaben/);
  assert.equal(f.downloads.length, 0);
  assert.match(f.B("dirty").textContent, /Nicht übernommene Eingaben/);
  f.confirmations.push(false);
  f.clickBus("reset");
  assert.match(f.confirms.at(-1), /Busentwurf samt nicht übernommenen Eingaben verwerfen/);
  assert.match(f.B("status").textContent, /Verwerfen abgebrochen/);
  assert.equal(f.B("slot-module").value, "1");
  assert.equal(f.warns(), true);
  f.clickBus("slot-module-reset");
  for (const fault of ["url", "click"]) {
    f.faults[fault] = true;
    f.clickBus("download");
    f.error(/JSON-Download konnte nicht gestartet werden/);
    assert.equal(f.downloads.length, 0);
    assert.doesNotMatch(f.B("dirty").textContent, /Download .* gestartet/);
    assert.equal(f.warns(), true);
    f.faults[fault] = false;
  }
  f.runTimers();
  assert.equal(f.revoked.length, 1, "Auch bei abgebrochenem Klick wird die erstellte URL freigegeben");
  const expected = await f.download();
  assert.deepEqual(expected.stations[0].slots, []);
  assert.match(f.B("status").textContent, /Download gestartet.*Prüfen Sie, ob der Browser die Datei gespeichert hat/);
  assert.equal(f.warns(), true, "Download-Anforderung bestätigt keine Speicherung");
  f.confirmations.push(true);
  f.clickBus("reset");
  assert.equal(f.warns(), false);
  assert.equal(f.rows().length, 1);
  assert.deepEqual(await f.download(), emptyPlan);
});

test("Diagnose-Profil folgt nur dem übernommenen Plan; abgewiesener Download erhält die Dateivorschau", async (t) => {
  for (const [current, preview, fixed] of [
    [packageText, runnerExample(), false],
    [runnerExample(), packageText, true],
  ]) {
    const f = fixture(t);
    const { getDiagnosisPlan, isFixedPlan } = f.bus;
    await f.pickBus(file("aktuell.bus.json", current));
    assert.equal(isFixedPlan(), false, "Ein leerer V1-Plan wird durch die Vorschau nicht zum Festprofil");
    assert.equal(getDiagnosisPlan(), null);
    f.clickBus("file-accept");
    const adopted = getDiagnosisPlan();
    assert.equal(adopted.version, fixed ? 2 : 1);
    assert.equal(isFixedPlan(), fixed);

    f.clickBus("station-1");
    f.input("station-address", "8");
    assert.equal(getDiagnosisPlan(), null);
    assert.equal(isFixedPlan(), fixed);
    await f.pickBus(file("vorschau.bus.json", preview));
    const status = f.B("file-status").textContent;
    assert.equal(f.B("file-accept").hidden, false);
    assert.equal(getDiagnosisPlan(), null);
    assert.equal(isFixedPlan(), fixed, "Auch eine geprüfte Vorschau ist noch nicht übernommen");

    f.clickBus("download");
    f.error(/offene Eingaben.*Teilnehmeradresse/i);
    assert.equal(f.downloads.length, 0);
    assert.equal(f.B("file-status").textContent, status);
    assert.equal(f.B("file-actions").hidden, false);
    assert.equal(f.B("file-accept").hidden, false);
    assert.equal(f.document.activeElement, f.B("station-address"));
    assert.equal(getDiagnosisPlan(), null, "Das Profilmerkmal gibt keinen Snapshot frei");
    assert.equal(isFixedPlan(), fixed);

    f.clickBus("file-cancel");
    assert.equal(f.B("file-actions").hidden, true);
    assert.equal(f.B("station-address").value, "8");
    assert.equal(getDiagnosisPlan(), null, "Nach Datei-Abbruch blockiert der Adressentwurf weiter");
    assert.equal(isFixedPlan(), fixed);
    f.clickBus("station-address-reset");
    assert.deepEqual(getDiagnosisPlan(), adopted);

    await f.pickBus(file("vorschau.bus.json", preview));
    assert.equal(getDiagnosisPlan(), null);
    assert.equal(isFixedPlan(), fixed);
    f.clickBus("file-accept");
    assert.equal(getDiagnosisPlan().version, fixed ? 1 : 2);
    assert.equal(isFixedPlan(), !fixed);
  }
});

test("Runner-Aktion verlangt eine explizite Adresse; Profilwerte sind pro Station sichtbar, nur die Adresse editierbar", async (t) => {
  const f = fixture(t);
  const add = f.B("add-runner");
  assert.equal(add.textContent, "ET 200L aus Runner-Profil hinzufügen");
  assert.ok(f.B("strand").contains(add));
  const help = f.document.getElementById(add.getAttribute("aria-describedby")).textContent;
  assert.match(help, /Live-Prüfstand.*Master\s+0/i);
  assert.match(help, /keine automatische Zuordnung oder Übertragung/i);
  f.click(add);
  assert.match(f.B("add-model").textContent, runnerLabel);
  assert.equal(f.B("add-address").value, "");
  assert.equal(f.document.activeElement, f.B("add-address"));
  assert.equal(f.warns(), true);
  f.clickBus("add-accept");
  f.error(/Dezimaladresse von 0 bis 125/);
  assert.equal(f.stations().length, 0);
  f.clickBus("download");
  f.error(/offene Eingaben|Stationsauswahl/i);
  assert.equal(f.downloads.length, 0);
  assert.equal(f.bus.getDiagnosisPlan(), null);
  assert.equal(f.bus.isFixedPlan(), false, "Eine offene Runner-Auswahl ist kein übernommenes Festprofil");
  f.clickBus("add-cancel");
  assert.equal(f.bus.getDiagnosisPlan().version, 1);
  assert.equal(f.document.activeElement, add);
  assert.equal(f.warns(), false);
  assert.deepEqual(await f.download(), emptyPlan);

  f.click(add);
  f.input("add-address", "2");
  f.clickBus("add-accept");
  f.error(/für den Offline-Master reserviert/);
  f.input("add-address", "5");
  f.clickBus("add-accept");
  assert.equal(f.document.activeElement, f.B("station-1"));
  f.click(add);
  f.input("add-address", "5");
  f.clickBus("add-accept");
  f.error(/bereits an eine Station vergeben/);
  assert.equal(f.document.activeElement, f.B("add-address"));
  assert.equal(f.stations().length, 1);
  f.input("add-address", "9");
  f.clickBus("add-accept");
  assert.equal(f.document.activeElement, f.B("station-2"));
  assert.equal(f.rows().length, 0);
  const values = [
    [/Master/, /^2$/], [/Übertragungsrate|Baud/i, /^19\s?200 Baud$/i],
    [/Konfiguration/, /^(?:0x)?21\s+(?:0x)?11$/i], [/Parameter/, /^(?:(?:0x)?00\s+){4}(?:0x)?00$/i],
    [/^Eingang/, /2 Byte.*I0\s*(?:…|\.\.\.|[–-]|bis)\s*I15/i],
    [/^Sollausgang/, /2 Byte.*Q0\s*(?:…|\.\.\.|[–-]|bis)\s*Q15/i],
    [/Byte-Reihenfolge/, /Little[ -]Endian/i], [/Watchdog/i, /^1000\s*ms$/i], [/minTSDR/i, /^30$/],
  ];
  for (const toggle of f.stations()) {
    assert.match(toggle.textContent, runnerLabel);
    const card = toggle.parentNode;
    assert.match(card.textContent, noGsd);
    const labels = card.querySelectorAll("dt");
    for (const [label, expected] of values) {
      const field = labels.find((node) => label.test(node.textContent));
      assert.ok(field, `${toggle.textContent}: ${label} fehlt`);
      assert.equal(field.nextElementSibling?.tagName, "DD");
      assert.match(field.nextElementSibling.textContent, expected, `${toggle.textContent}: ${label}`);
    }
  }
  assert.equal(f.B("editor-2").querySelector("select"), null);
  assert.equal(f.B("editor-2").querySelector("textarea"), null);
  assert.equal(f.B("editor-2").querySelector(".bus-slots"), null);
  assert.equal(f.B("master-current").textContent, "Adresse 2");
  assert.equal(f.B("master").disabled, true);
  assert.equal(f.B("master-apply").disabled, true);
  // Selbst ein künstliches Event auf einem gesperrten Feld setzt keine Master-Änderung um.
  f.input("master", "0");
  f.B("master-apply").dispatchEvent(new Event("click"));
  assert.deepEqual(await f.download(), JSON.parse(runnerExample()));

  f.input("station-address", "5");
  f.clickBus("station-address-apply");
  f.error(/bereits an eine Station vergeben/);
  assert.equal(f.document.activeElement, f.B("station-address"));
  assert.match(f.B("station-2").textContent, /^Adresse 9/);
  f.input("station-address", "8");
  f.clickBus("station-1");
  f.clickBus("download");
  f.error(/offene Eingaben.*Teilnehmeradresse/i);
  assert.equal(f.B("station-address").value, "8");
  assert.equal(f.document.activeElement, f.B("station-address"));
  f.clickBus("station-address-apply");
  assert.equal(f.document.activeElement, f.B("station-address"));
  const updated = JSON.parse(runnerExample());
  updated.stations[1].address = 8;
  assert.deepEqual(await f.download(), updated);

  f.confirmations.push(false);
  f.clickBus("station-remove");
  assert.match(f.B("status").textContent, /Entfernen abgebrochen/);
  assert.deepEqual(await f.download(), updated);
  f.confirmations.push(true);
  f.clickBus("station-remove");
  assert.equal(f.document.activeElement, f.B("station-1"));
  assert.deepEqual(await f.download(), { ...updated, stations: updated.stations.slice(0, 1) });
  f.clickBus("station-1");
  f.confirmations.push(true);
  f.clickBus("station-remove");
  assert.equal(f.stations().length, 0);
  assert.equal(f.B("master").disabled, false);
  assert.ok([add, f.B("master")].includes(f.document.activeElement));
  assert.deepEqual(await f.download(), emptyPlan);
});

test("Runner und GSD werden trotz gleicher Identnummer nicht gemischt; Master und offene Eingaben bleiben erhalten", async (t) => {
  const f = fixture(t);
  f.input("master", "13");
  f.clickBus("master-apply");
  f.clickBus("add-runner");
  f.error(/Master.*\b2\b/i);
  assert.equal(f.B("add").hidden, true);
  assert.deepEqual(await f.download(), { ...emptyPlan, master: 13 });
  f.input("master", "2");
  f.clickBus("add-runner");
  f.error(/Master.*\b2\b/i);
  assert.equal(f.B("master").value, "2");
  assert.equal(f.B("master-current").textContent, "Adresse 13");
  assert.equal(f.B("add").hidden, true);
  f.clickBus("master-apply");
  const row = await f.importGsd("synthetisch-0017.gsd", example.replace("Ident_Number=0x5A31", "Ident_Number=0x0017"));
  f.clickBus("add-runner");
  f.input("add-address", "5");
  f.clickBus("add-accept");
  const fixed = await f.download();
  f.start(row);
  f.error(/GSD.*Runner|Runner.*GSD/i);
  assert.equal(f.B("add").hidden, true);
  assert.deepEqual(await f.download(), fixed);
  assert.deepEqual(f.rows(), [row]);

  f.confirmations.push(true);
  f.clickBus("reset");
  f.add("5", row);
  assert.match(f.B("station-1").textContent, /Lernstation/);
  assert.doesNotMatch(f.B("station-1").textContent, runnerLabel);
  assert.ok(f.B("editor-1").querySelector(".bus-slots"));
  const gsdPlan = await f.download();
  assert.equal(gsdPlan.version, 1);
  assert.equal(gsdPlan.stations[0].ident, 23);
  f.input("parameters", "255 2 16");
  f.clickBus("add-runner");
  f.error(/Runner.*GSD|GSD.*Runner/i);
  assert.equal(f.B("add").hidden, true);
  assert.equal(f.B("parameters").value, "255 2 16");
  f.clickBus("parameters-reset");
  assert.deepEqual(await f.download(), gsdPlan);
});

test("Runner-JSON bleibt Vorschau bis zur Übernahme; Verwerfen und ungültige Dateien erhalten offene Eingaben", async (t) => {
  const f = fixture(t);
  await f.pickBus(file("lernen.json"));
  f.clickBus("file-accept");
  f.clickBus("station-1");
  f.input("station-address", "7");
  const runner = runnerExample();
  const source = file("et200l-runner.bus.json", runner);
  await f.pickBus(source);
  assert.equal(source.reads, 1);
  assert.match(f.B("file-status").textContent, /2 Teilnehmer, Masteradresse 2/);
  assert.match(f.B("file-status").textContent, runnerLabel);
  assert.match(f.B("station-1").textContent, /Lernstation/);
  assert.equal(f.B("station-address").value, "7");
  assert.equal(f.B("master").disabled, false);
  f.clickBus("file-cancel");
  assert.equal(f.document.activeElement, f.B("load"));
  assert.equal(f.B("station-address").value, "7");
  assert.equal(f.warns(), true);

  const pending = deferred();
  await f.pickBus(file("später-runner.bus.json", runner, { read: () => pending.promise }));
  f.input("station-address", "8");
  pending.resolve(bytes(runner).buffer);
  await flush();
  assert.equal(f.B("file-accept").hidden, true);
  f.B("file-accept").dispatchEvent(new Event("click"));
  assert.match(f.B("station-1").textContent, /Lernstation/);
  assert.equal(f.B("station-address").value, "8");

  const forged = JSON.parse(runner);
  forged.types[0].config[0] = 17;
  await f.pickBus(file("manipuliert.bus.json", JSON.stringify(forged)));
  f.error(/Konfig|config|Runner|Festprofil/i, "file-status");
  assert.equal(f.B("file-accept").hidden, true);
  f.B("file-accept").dispatchEvent(new Event("click"));
  assert.match(f.B("station-1").textContent, /Lernstation/);
  assert.equal(f.B("station-address").value, "8");

  await f.pickBus(source);
  f.clickBus("file-accept");
  assert.match(f.B("station-1").textContent, runnerLabel);
  assert.equal(f.B("master").disabled, true);
  assert.equal(f.rows().length, 0);
  assert.equal(f.warns(), false);
  assert.deepEqual(await f.download(), JSON.parse(runner));
  const payload = new Uint8Array(await f.downloads.at(-1).blob.arrayBuffer());
  const reloaded = fixture(t);
  await reloaded.pickBus(file("heruntergeladen.bus.json", payload));
  assert.equal(reloaded.stations().length, 0);
  reloaded.clickBus("file-accept");
  assert.deepEqual(await reloaded.download(), JSON.parse(runner));
});

test("V2 sperrt alte Lernzuordnung und Signalprobe auch bei passenden Simulatorwerten; V1 bleibt wiederherstellbar", async (t) => {
  const mapping = JSON.parse(learningMap());
  const f = fixture(t, mapping.project);
  const { I } = f;
  const values = () => I("probe-items").querySelectorAll(".iomap-value").map((node) => node.textContent);
  let dialogs = 0;
  I("file").addEventListener("click", () => { dialogs++; });
  await f.pickBus(file("lernen.json"));
  f.clickBus("file-accept");
  f.click(I("couple"));
  f.click(I("choose"));
  assert.equal(dialogs, 1);
  await f.pickMap(file("lernstation.io.json", learningMap()));
  f.click(I("accept"));
  f.publish({ stations: [{ address: 5, inputs: 1, outputs: 0 }], mode: "STOP" });
  assert.deepEqual(values(), ["TRUE", "FALSE"]);

  const forged = { ...mapping, plan: JSON.parse(runnerExample()) };
  await f.pickMap(file("festprofil.io.json", JSON.stringify(forged)));
  assert.equal(I("accept").disabled, true);
  assert.match(I("file-status").textContent, fixedReason);
  assert.deepEqual(values(), ["TRUE", "FALSE"], "Der abgewiesene Import ändert den aktiven Lernstand nicht");
  await f.pickMap(file("noch-nicht-übernommen.io.json", JSON.stringify({ ...mapping, links: [] })));
  assert.equal(I("accept").disabled, false);
  await f.pickBus(file("festprofil.bus.json", runnerExample()));
  f.clickBus("file-accept");
  assert.equal(I("work").hidden, true);
  assert.equal(I("couple").disabled, true);
  assert.equal(I("file-actions").hidden, true);
  assert.equal(I("accept").disabled, true);
  const explanation = `${I("source").textContent} ${I("status").textContent}`;
  assert.match(explanation, fixedReason);
  assert.match(explanation, /Dateiimport.*Signalprobe.*gesperrt/i);
  assert.ok(values().every((value) => value === "—"));
  for (const key of ["choose", "accept", "assign", "unlink", "save"]) {
    I(key).dispatchEvent(new Event("click"));
  }
  assert.equal(dialogs, 1);
  assert.equal(f.downloads.length, 0);
  const late = file("verspätet.io.json", learningMap());
  await f.pickMap(late);
  assert.equal(late.reads, 0, "Keine Zuordnungsdatei lesen, solange V2 aktiv ist");

  f.clickBus("station-1");
  const address = f.B("station-address");
  address.focus();
  f.input("station-address", "8");
  f.publish({ stations: [{ address: 5, inputs: 0, outputs: 1 }], mode: "RUN" });
  assert.ok(values().every((value) => value === "—"), "Publikation reaktiviert keine alte Probe");
  assert.equal(f.document.activeElement, address);
  assert.equal(f.B("station-address"), address);
  assert.equal(address.value, "8");
  f.clickBus("station-address-reset");
  assert.equal(f.document.activeElement, address);
  assert.deepEqual(await f.download(), JSON.parse(runnerExample()));

  await f.pickBus(file("zurück-zu-lernen.json"));
  f.clickBus("file-accept");
  assert.equal(I("work").hidden, true, "Kein automatisches Wiederankoppeln");
  f.confirmations.push(true);
  f.click(I("couple"));
  assert.equal(I("work").hidden, false);
  assert.deepEqual(values(), ["FALSE", "TRUE"], "Die alte V1-Zuordnung blieb unverändert und ist nur explizit nutzbar");
});
