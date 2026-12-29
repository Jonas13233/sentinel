"use strict";

const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { test } = require("node:test");
const { runInNewContext } = require("node:vm");
const { htmlDocument } = require("./support/offline-dom.cjs");

const read = (path) => readFileSync(join(__dirname, "../..", path));
const html = read("web/index.html").toString("utf8");
const planBytes = read("examples/lernstation.bus.json");
const diagBytes = read("examples/lernstation.dpdiag");
const MAX_BYTES = 262144;
const HEADER = "SENTINEL-DP-DIAG 1";
const RX = "00 0C 00 02 5A 31";
const scripts = ["gsd.js", "bus-plan.js", "bus-panel.js", "gsd-panel.js", "dp-diagnosis.js", "dp-profile.js", "dp-diagnosis-panel.js"];
const exampleFile = () => file("lernstation.dpdiag", diagBytes);
const source = (body, ms = 0) => `${HEADER}\nAT ${ms}\n${body}`;
const texts = (nodes) => nodes.map((node) => node.textContent);
const state = (node) => [node.tagName, node.id, node.value, node.textContent, node.disabled, node.hidden,
  node.open, node.className, [...node.attributes], { ...node.dataset }, node.children.map(state)];

function file(name, payload, size) {
  const data = typeof payload === "string" ? new TextEncoder().encode(payload) : Uint8Array.from(payload);
  return { name, size: size ?? data.byteLength, data: data.buffer, reads: 0,
    async arrayBuffer() { this.reads++; return this.data; } };
}

function fixture(t) {
  const readers = [], effects = [], confirmations = [];
  const timers = new Map();
  let timerId = 0;
  function nextTimer() {
    assert.equal(timers.size, 1, "Genau ein Rechenpaket ist eingeplant");
    return timers.entries().next().value;
  }
  const clock = {
    pending: () => timers.size,
    // Referenz behalten, um auch einen bereits zur Ausführung eingereihten Timer zu simulieren.
    queuedCallback: () => nextTimer()[1],
    tick() {
      const [id, callback] = nextTimer();
      timers.delete(id);
      callback();
    },
  };
  const forbid = (what) => function () { effects.push(what); throw new Error(`Nicht erlaubter Zugriff: ${what}`); };
  const { root, document } = htmlDocument(html, forbid, forbid("Navigation/Download"));
  const $ = (id) => document.getElementById(id);
  const D = (key) => $(`dpdiag-${key}`);
  const B = (key) => $(`bus-${key}`);
  const G = (key) => $(`gsd-${key}`);
  const createElement = document.createElement;
  document.createElement = (tag) => {
    if (/^(a|audio|embed|form|iframe|img|link|object|script|source|video)$/i.test(tag)) forbid(`Dynamisches Element ${tag}`)();
    return createElement(tag);
  };
  class FileReaderStub extends EventTarget {
    readyState = 0;
    aborts = 0;
    readAsArrayBuffer(selected) {
      assert.equal(this.readyState, 0);
      this.readyState = 1;
      this.file = selected;
      selected.reads++;
      readers.push(this);
    }
    abort() {
      assert.equal(this.readyState, 1);
      this.aborts++;
      this.readyState = 2;
      this.dispatchEvent(new Event("abort"));
    }
    // Auch nach abort nutzbar: simuliert einen verspäteten Callback der alten Auswahl.
    load(result = this.file.data) {
      this.result = result;
      this.readyState = 2;
      this.dispatchEvent(new Event("load"));
    }
    error() {
      this.readyState = 2;
      this.dispatchEvent(new Event("error"));
    }
  }
  const blocked = Object.fromEntries(["fetch", "XMLHttpRequest", "WebSocket", "WebTransport", "EventSource", "Worker",
    "SharedWorker", "RTCPeerConnection", "Image", "open", "postMessage"].map((key) => [key, forbid(key)]));
  const guarded = Object.assign(blocked, {
    navigator: { sendBeacon: forbid("sendBeacon"), serviceWorker: { register: forbid("serviceWorker") },
      usb: { requestDevice: forbid("USB") }, serial: { requestPort: forbid("Serial") } },
    URL: { createObjectURL: forbid("Objekt-URL") },
    ...Object.fromEntries(["localStorage", "sessionStorage", "indexedDB", "caches", "location"].map((key) => [key,
      new Proxy({}, { get: forbid(`${key} lesen`), set: forbid(`${key} schreiben`) })])),
  });
  const browser = Object.assign(new EventTarget(), guarded, {
    document, TextEncoder, TextDecoder, FileReader: FileReaderStub,
    setTimeout(callback, delay) {
      if (delay !== 0 || typeof callback !== "function") forbid("Unerwarteter Timer")();
      timers.set(++timerId, callback);
      return timerId;
    },
    clearTimeout(id) { timers.delete(id); },
    confirm(message) {
      const expected = confirmations.shift();
      if (!expected || !expected.test(message)) forbid(`Unerwartete Bestätigung: ${message}`)();
      return true;
    },
  });
  document.defaultView = browser;
  $("editor").value = "VAR Test : BOOL; END_VAR\nTest := TRUE;";
  $("addresses").value = "5, 6";
  const outside = ["programm", "symbols", "mode", "stationen", "hardware", "save", "run", "stop"].map($);
  const outsideBefore = outside.map(state);
  for (const id of ["editor", "addresses", "project-file", "save", "export", "import", "run", "stop", "bench-download", "open-live"]) {
    for (const event of ["click", "input", "change", "submit"]) $(id).addEventListener(event, forbid(`#${id}:${event}`));
  }
  t.after(() => {
    assert.deepEqual(effects, [], "Kein Netzwerk-, Speicher-, Hardware- oder fremder UI-Zugriff");
    assert.equal(confirmations.length, 0, "Erwartete Planbestätigung fehlt");
    assert.equal(clock.pending(), 0, "Kein Rechen-Timer bleibt offen");
    assert.deepEqual(outside.map(state), outsideBefore, "ST, Simulator und Live-/Hardware-UI bleiben unverändert");
  });
  const tags = root.querySelectorAll("script").filter((tag) => scripts.includes(tag.getAttribute("src")));
  assert.deepEqual(tags.map((tag) => tag.getAttribute("src")), scripts);
  const sources = tags.map((tag) => {
    assert.notEqual(tag.getAttribute("defer"), null);
    return read(`web/${tag.getAttribute("src")}`).toString("utf8");
  });
  runInNewContext(sources.join("\n;\n"),
    { ...guarded, window: browser, document, TextEncoder, TextDecoder, FileReader: FileReaderStub }, { filename: "index.html: Offline-Skripte" });

  function click(node) {
    assert.ok(node, "Bedienelement fehlt");
    assert.equal(node.disabled, false, node.id ?? node.textContent);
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
  }
  function start() {
    const count = readers.length;
    click(D("analyze"));
    assert.equal(readers.length, count + 1, D("status").textContent);
    return readers.at(-1);
  }
  const snapshot = () => JSON.parse(JSON.stringify(browser.SentinelBusPanel.getDiagnosisPlan()));
  function noResult() {
    assert.equal(D("result").hidden, true);
    assert.equal(D("details").hidden, true);
    assert.equal(D("history").hidden, true);
    assert.equal(D("time-status").textContent, "");
    for (const key of ["time", "fields"]) assert.equal(D(key).children.length, 0, key);
    for (const key of ["rows", "notes", "faults", "events"]) assert.equal(D(key).querySelectorAll("li").length, 0, key);
  }
  function clear(expected) {
    noResult();
    assert.equal(D("selection-actions").hidden, !expected);
    assert.equal(D("analyze").disabled, !expected);
  }
  function computing() {
    noResult();
    assert.equal(clock.pending(), 1);
    assert.equal(D("selection-actions").hidden, false);
    assert.equal(D("analyze").disabled, true);
    assert.equal(D("cancel").disabled, false);
    assert.match(D("cancel").textContent, /Auswertung abbrechen/);
    assert.match(D("status").textContent, /Wird lokal ausgewertet/);
    assert.equal(D("status").dataset.error, "false");
  }
  const select = (selected) => { click(D("choose")); pick(D("file"), selected); };
  const items = (key) => D(key).querySelectorAll("li");
  const stations = () => D("rows").querySelectorAll(".dpdiag-station").map((row) => row.querySelector("button"));
  return { $, D, B, G, document, root, readers, confirmations, click, pick, select, start, snapshot, clear, items, stations,
    browser, clock, computing,
    async previewPlan(bytes = planBytes, name = "lernstation.bus.json") {
      click(B("load"));
      pick(B("file"), file(name, bytes));
      await new Promise(setImmediate);
      assert.equal(B("file-accept").hidden, false, B("file-status").textContent);
    },
    run(selected = exampleFile()) {
      select(selected);
      start().load();
      assert.equal(D("result").hidden, false, D("status").textContent);
    },
    detail(address, kind) {
      const button = stations().find((node) => node.textContent.startsWith(`Adresse ${address} ·`));
      assert.equal(button?.textContent, `Adresse ${address} · ${kind}`);
      click(button);
      assert.equal(button.getAttribute("aria-expanded"), "true");
      assert.equal(D("details").hidden, false);
      return Object.fromEntries(D("fields").children.map((row) => [row.querySelector("dt").textContent, row.querySelector("dd").textContent]));
    },
    value(node, value) {
      node.value = value;
      assert.equal(node.value, value);
      node.dispatchEvent(new Event(node.tagName === "SELECT" ? "change" : "input"));
    },
    page(key, label) {
      const button = D(key).querySelectorAll("button").find((node) => node.getAttribute("aria-label") === label);
      assert.ok(button, label);
      return button;
    },
  };
}

test("mitgelieferte synthetische Lernstation: explizite Auswertung, Soll/Ist, Modul, Kanal, Zeit und Verlauf", async (t) => {
  const f = fixture(t);
  const { D, B, G, click } = f;
  const panel = f.$("dp-diagnosis");
  assert.equal(panel.getAttribute("aria-labelledby"), "dpdiag-title");
  assert.equal(f.root.querySelector("nav").querySelectorAll("a").find((a) => a.href === "#dp-diagnosis")?.textContent, "Diagnoseaufzeichnung");
  assert.match(panel.textContent, /Nur der Aufzeichnungszeitpunkt.*Keine Live-Diagnose/s);
  assert.equal(D("file").accept, ".dpdiag");
  assert.equal(D("file").hidden, true);
  f.clear(false);

  await f.previewPlan();
  assert.equal(f.snapshot(), null, "Eine bloße Vorschau ist kein gültiger Vergleichsplan");
  click(B("file-accept"));
  const before = f.snapshot();
  assert.deepEqual(before, JSON.parse(planBytes));
  const planUI = state(B("plan")), catalogUI = state(G("catalog"));

  let opened = 0;
  D("file").addEventListener("click", () => opened++);
  const selected = file("Lernstation <img src=x>.DPDIAG", diagBytes);
  f.select(selected);
  assert.equal(opened, 1);
  f.clear(true);
  assert.equal(selected.reads, 0);
  assert.match(D("status").textContent, /noch nicht gelesen/);
  assert.equal(D("status").querySelector("bdi").textContent, selected.name);
  assert.equal(panel.querySelector("img"), null);
  assert.equal(f.document.activeElement, D("expected"));
  const reader = f.start();
  assert.equal(D("result").hidden, true);
  assert.equal(D("analyze").disabled, true);
  assert.match(D("status").textContent, /lokal gelesen/);
  reader.load();
  assert.equal(selected.reads, 1);
  assert.equal(D("result").hidden, false);
  assert.equal(f.document.activeElement, D("time"));
  assert.match(D("status").textContent, /5 Diagnoserunden · 2 geplante Teilnehmer · Masteradresse im Entwurf: 2/);
  assert.deepEqual(texts(D("time").children), ["0 ms", "100 ms", "200 ms", "300 ms", "400 ms"]);
  assert.match(D("time-status").textContent, /1 von 5 · 0 ms seit Aufzeichnungsbeginn/);
  assert.equal(D("prev").disabled, true);
  assert.deepEqual(texts(f.stations()), ["Adresse 5 · Antwort aufgezeichnet", "Adresse 9 · Nicht geprüft"]);
  assert.equal(f.detail(5, "Antwort aufgezeichnet")["Stationsstatus 1 / 2 / 3"], "00 0C 00");
  assert.match(D("notes").textContent, /Zum Aufnahmezeitpunkt kein Störhinweis/);
  assert.deepEqual(f.detail(9, "Nicht geprüft"), { "Typ-ID (Ist)": "—", Solltyp: "0x5A31 · Lernstation",
    Master: "—", "Stationsstatus 1 / 2 / 3": "—" });
  assert.match(D("notes").textContent, /kein Datensatz/);
  assert.doesNotMatch(D("notes").textContent, /Timeout/);

  click(D("next"));
  assert.equal(D("time").value, "1");
  assert.match(D("time-status").textContent, /2 von 5 · 100 ms/);
  assert.equal(D("details").hidden, true);
  assert.equal(D("fields").children.length, 0);
  assert.deepEqual(f.detail(5, "Antwort aufgezeichnet"), { "Typ-ID (Ist)": "0x5A31", Solltyp: "0x5A31 · Lernstation",
    Master: "Adresse 2", "Stationsstatus 1 / 2 / 3": "08 0C 00" });
  assert.match(D("notes").textContent, /Erweiterte Diagnose/);
  assert.deepEqual(texts(f.items("faults")), ["Referenz 1 · Steckplatz 2 · 8 DO",
    "Referenz 1 · Steckplatz 2 · 8 DO · Kanal 3 · Richtung: Ausgang · Auflösungscode 1 · Fehlercode 1"]);
  click(D("details-close"));
  assert.equal(D("details").hidden, true);
  assert.equal(f.document.activeElement, f.stations()[0]);
  assert.equal(f.detail(12, "Antwort aufgezeichnet")["Typ-ID (Ist)"], "0x2468");
  assert.match(D("notes").textContent, /ungeplanten Adresse.*Unbekannter Gerätetyp/s);

  f.value(D("time"), "4");
  assert.equal(D("next").disabled, true);
  assert.match(D("time-status").textContent, /5 von 5 · 400 ms/);
  assert.equal(f.detail(9, "Antwort aufgezeichnet").Master, "Adresse 3");
  assert.match(D("notes").textContent, /Fremdmaster/);
  click(D("prev"));
  assert.equal(D("time").value, "3");
  assert.equal(f.detail(9, "Ungültige Antwort")["Typ-ID (Ist)"], "—");
  assert.match(D("notes").textContent, /keine Identitätsaussage/);
  f.detail(5, "Antwort aufgezeichnet");
  assert.match(D("notes").textContent, /Rückkehr.*Timeout/);
  click(D("prev"));
  assert.match(D("time-status").textContent, /200 ms/);
  assert.equal(f.detail(5, "Timeout")["Typ-ID (Ist)"], "—");
  assert.match(D("notes").textContent, /kein Nachweis physischer Abwesenheit/);
  assert.equal(f.detail(9, "Antwort aufgezeichnet")["Typ-ID (Ist)"], "0x5A32");
  assert.match(D("notes").textContent, /Abweichender Typ.*0x5A32.*0x5A31/s);

  assert.equal(D("history").hidden, true);
  assert.equal(f.items("events").length, 0);
  click(D("history-toggle"));
  assert.equal(D("history-toggle").getAttribute("aria-expanded"), "true");
  const history = texts(f.items("events"));
  for (const pattern of [/^100 ms · Adresse 5: Änderung/, /^200 ms · Adresse 5: Antwortausfall.*Timeout/,
    /^300 ms · Adresse 5: Rückkehr/, /^400 ms · Adresse 9: .*Master 2 → 3/]) {
    assert.ok(history.some((text) => pattern.test(text)), `${pattern}: ${history.join("\n")}`);
  }
  click(D("history-toggle"));
  assert.equal(D("history").hidden, true);
  assert.equal(f.items("events").length, 0);
  assert.deepEqual(f.snapshot(), before);
  assert.deepEqual(state(B("plan")), planUI);
  assert.deepEqual(state(G("catalog")), catalogUI);
});

function mixedFixture(t) {
  const f = fixture(t);
  f.confirmations.push(/Lokalen Entwurf/);
  f.click(f.$("mp-example"));
  f.mixed = (selected = file("mischprofil.dpdiag", read("examples/mischprofil.dpdiag"))) => {
    f.select(selected);
    f.click(f.D("mixed"));
    return f.readers.at(-1);
  };
  return f;
}

const { createHash, webcrypto } = require("node:crypto");
const sum = raw => createHash("sha256").update(raw).digest("hex");
const capture = read("examples/typabgleich.dpdiag");

test("SHA-256: einmal lesen, Terminalwert vor der Mischprofilauswertung prüfen", async t => {
  const f = mixedFixture(t), { D } = f;
  const selected = file("typabgleich.dpdiag", capture);
  f.select(selected);
  assert.ok(D("expected"), "Eingabe für Terminalprüfsumme fehlt");
  f.browser.crypto = webcrypto;
  f.value(D("expected"), sum(capture));
  assert.equal(selected.reads, 0);
  f.click(D("mixed"));
  f.readers[0].load();
  assert.equal(D("result").hidden, true);
  assert.match(D("status").textContent, /SHA-256/);
  await settled(f);
  assert.equal(selected.reads, 1);
  assert.equal(D("result").hidden, false, D("status").textContent);
  assert.match(D("proof").textContent, /SHA-256 stimmt/);
  assert.equal(D("proof").dataset.checked, "true");
  assert.equal(f.document.activeElement, D("time"));
  assert.equal(D("time").getAttribute("aria-describedby"), D("proof").id);
  assert.deepEqual(texts(D("time").children), ["0 ms", "85 ms"]);
  f.detail(7, "Antwort aufgezeichnet");
  assert.match(D("faults").textContent, /Kanal 31 \(roh\)/);
  f.click(D("cancel"));
  assert.equal(D("expected").value, "");
  assert.equal(D("proof").textContent, "");
});

async function settled(f) {
  for (let n = 0; n < 100 && f.D("result").hidden && !f.D("selection-actions").hidden
      && !f.clock.pending(); n++) {
    await new Promise(resolve => setTimeout(resolve, 1));
  }
}

test("SHA-256: leer bleibt ungeprüft, ungültige Eingabe nie automatisch leeren", t => {
  const f = fixture(t), { D } = f;
  const data = exampleFile();
  f.select(data);
  const digest = sum(diagBytes);
  for (const bad of [" ", digest + " ", digest.slice(1), "x" + digest.slice(1), digest + "a",
    digest + "\n", "SHA-256 " + digest]) {
    f.value(D("expected"), bad);
    f.click(D("analyze"));
    assert.match(D("status").textContent, /64 Hexzeichen/);
    assert.equal(D("expected").value, bad);
    assert.equal(data.reads, 0);
    f.clear(true);
  }
  f.value(D("expected"), "");
  f.start().load();
  assert.equal(data.reads, 1);
  assert.equal(D("proof").dataset.checked, "false");
  assert.match(D("proof").textContent, /Dateiprüfsumme nicht geprüft/);
  assert.equal(D("time").getAttribute("aria-describedby"), D("proof").id);
  assert.equal(D("expected").readOnly, true);
});

test("SHA-256: BOM, Zeilenenden und Kommentare gehören zu den Dateibytes", async t => {
  const f = fixture(t), { D } = f;
  f.browser.crypto = webcrypto;
  const data = "\uFEFF; Öl\r\n" + source("7 TIMEOUT").replaceAll("\n", "\r\n") + "\r\n";
  for (const text of [data.slice(1), data.replaceAll("\r",""), data.replace("Öl", "ÖL"), data]) {
    const picked = file("test.dpdiag", text);
    f.select(picked);
    f.value(D("expected"), sum(data).toUpperCase());
    f.start().load();
    await settled(f);
    assert.equal(picked.reads, 1);
    if (text !== data) {
      f.clear(false);
      assert.match(D("status").textContent, /SHA-256 stimmt nicht/);
    } else {
      assert.equal(D("result").hidden, false, D("status").textContent);
      assert.equal(D("proof").dataset.checked, "true");
      assert.equal(f.stations()[0].textContent, "Adresse 7 · Timeout");
    }
  }
});

test("SHA-256: Fehler vor Parser, keine Bestätigung nach Parserfehler oder falscher Länge", async t => {
  const f = fixture(t), { D } = f;
  f.browser.crypto = webcrypto;
  const bad = source("7 RX 01");
  for (const [hash, message] of [[sum(capture), /SHA-256 stimmt nicht/], [sum(bad), /Zeile 3:.*RX/]]) {
    f.select(file("falsch.dpdiag", bad));
    f.value(D("expected"), hash);
    f.start().load();
    await settled(f);
    f.clear(false);
    assert.equal(D("proof").textContent, "");
    assert.match(D("status").textContent, message);
  }
  f.select(file("kurz.dpdiag", capture, capture.length + 1));
  f.value(D("expected"), sum(capture));
  f.start().load();
  f.clear(false);
  assert.match(D("status").textContent, /Dateigröße stimmt nicht/);
});

test("SHA-256: fehlende, abgelehnte und ungültige Browserantworten verwerfen", async t => {
  const f = fixture(t), { D } = f;
  for (const digest of [null, () => { throw Error("Detail"); }, async () => { throw Error("Detail"); },
    async () => new ArrayBuffer(31), async () => new ArrayBuffer(33), async () => new Uint8Array(32)]) {
    f.browser.crypto = digest && {subtle: {digest}};
    f.select(exampleFile());
    f.value(D("expected"), "0".repeat(64));
    f.start().load();
    await settled(f);
    f.clear(false);
    assert.match(D("status").textContent, /SHA-256 konnte lokal nicht geprüft werden/);
    assert.doesNotMatch(D("status").textContent, /Detail/);
  }
});

function pendingDigest(f, mixed = true, selected = file("typ.dpdiag", capture)) {
  const gate = Promise.withResolvers();
  let calls = 0;
  f.browser.crypto = {subtle: {digest(name, bytes) {
    calls++;
    assert.equal(name, "SHA-256");
    assert.deepEqual(Buffer.from(bytes), Buffer.from(selected.data));
    return gate.promise;
  }}};
  const digest = createHash("sha256").update(new Uint8Array(selected.data)).digest();
  f.select(selected);
  f.value(f.D("expected"), digest.toString("hex"));
  f.click(f.D(mixed ? "mixed" : "analyze"));
  f.readers.at(-1).load();
  assert.equal(calls, 1);
  assert.equal(f.D("expected").readOnly, true);
  assert.equal(f.D("result").hidden, true);
  assert.equal(f.clock.pending(), 0);
  return async (reject = false) => {
    if (reject) gate.reject(Error("verspätet"));
    else gate.resolve(Uint8Array.from(digest).buffer);
    await new Promise(setImmediate);
    assert.equal(calls, 1);
    assert.equal(selected.reads, 1);
  };
}

test("SHA-256: eine private Kopie bis zum Parser, keine zweite Auswertung während Digest", async t => {
  const f = mixedFixture(t), { D } = f;
  const selected = file("typ.dpdiag", capture);
  const release = pendingDigest(f, true, selected);
  new Uint8Array(selected.data).fill(0);
  D("analyze").dispatchEvent(new Event("click"));
  D("mixed").dispatchEvent(new Event("click"));
  await release();
  assert.equal(f.readers.length, 1);
  assert.equal(D("result").hidden, false, D("status").textContent);
  assert.equal(D("proof").dataset.checked, "true");
  f.click(D("history-toggle"));
  f.value(D("expected"), "");
  f.clear(false);
  assert.equal(D("proof").textContent, "");
  assert.match(D("status").textContent, /Prüfsumme geändert/);
});

test("SHA-256: späte Antwort nach Dateiersatz, Dialogabbruch oder Verwerfen inert", async t => {
  const f = mixedFixture(t), { D } = f;
  for (const action of ["cancel", "choose", "replace"]) {
    const late = pendingDigest(f);
    if (action === "replace") f.run();
    else {
      f.click(D(action));
      f.clear(false);
    }
    const before = state(f.$("dp-diagnosis"));
    await late(action === "replace");
    assert.deepEqual(state(f.$("dp-diagnosis")), before);
    assert.equal(D("expected").value, "");
    assert.equal(D("proof").dataset.checked, action === "replace" ? "false" : undefined);
  }
});

test("SHA-256: Profil-, Plan- und Prüfsummenwechsel während WebCrypto", async t => {
  const f = mixedFixture(t), { D } = f;
  let late = pendingDigest(f);
  f.$("mp-master").value = "1";
  await late();
  f.clear(false);
  assert.match(D("status").textContent, /Mischprofil während/);
  late = pendingDigest(f);
  D("expected").value = "0".repeat(64);
  await late();
  f.clear(false);
  assert.match(D("status").textContent, /Prüfsumme geändert/);
  late = pendingDigest(f, false);
  await f.previewPlan();
  f.clear(false);
  const status = D("status").textContent;
  await late();
  f.clear(false);
  assert.equal(D("status").textContent, status);
});

test("SHA-256: Abbruch auch nach bestätigten 262144 Bytes vor erster Anzeige", async t => {
  const f = fixture(t);
  const release = pendingDigest(f, false, largeRecording());
  await release();
  f.computing();
  assert.equal(f.D("proof").textContent, "");
  cancelAfterRead(f, f.readers[0]);
});

test("Mischprofil: erweiterte Blöcke ohne MAP, Fremdmaster, Ausfall und Rückkehr", (t) => {
  const f = mixedFixture(t), {D, click} = f;
  const original = state(f.$("dp-profile"));
  f.mixed().load();
  assert.match(D("status").textContent, /3 Diagnoserunden.*3 geplante Teilnehmer.*Masteradresse im Entwurf: 0.*Mischprofil/);
  assert.equal(f.detail(7, "Antwort aufgezeichnet").Solltyp, "0x0015 · 32 DI");
  assert.match(D("notes").textContent, /Mischprofil: MAP wird nicht angewendet/);
  assert.deepEqual(texts(f.items("faults")), ["Referenz 1 · nur Rohreferenz",
    "Referenz 1 · nur Rohreferenz · Kanal 31 (roh) · Richtung: Eingang · Auflösungscode 1 · Fehlercode 1"]);
  click(D("next"));
  assert.equal(f.detail(6, "Antwort aufgezeichnet").Solltyp, "0x0017 · 16 DI / 16 DO");
  assert.match(D("notes").textContent, /Abweichender Typ.*Fremdmaster/);
  f.detail(7, "Timeout");
  f.detail(5, "Nicht geprüft");
  click(D("next"));
  f.detail(5, "Ungültige Antwort");
  f.detail(7, "Antwort aufgezeichnet");
  click(D("history-toggle"));
  assert.match(D("events").textContent, /200 ms · Adresse 7: .*Timeout/);
  assert.deepEqual(state(f.$("dp-profile")), original);
  f.value(f.$("mp-program"), "S5.Q0 := TRUE;");
  f.clear(false);
  assert.match(D("status").textContent, /Mischprofil geändert/);
});

test("Mischprofil: leeres und kollidierendes Soll ohne Dateilesung oder Ausweichen auf Busentwurf", (t) => {
  const f = fixture(t);
  function reject(invalid) {
    const data = exampleFile();
    f.select(data);
    f.click(f.D("mixed"));
    f.clear(false);
    assert.match(f.D("status").textContent, invalid);
    assert.equal(data.reads, 0);
    assert.equal(f.readers.length, 0);
  }
  reject(/Masteradresse/);
  f.value(f.$("mp-master"), "0");
  reject(/1 bis 32/);
  f.confirmations.push(/Lokalen Entwurf/);
  f.click(f.$("mp-example"));
  f.value(f.$("mp-master"), "7");
  reject(/bereits belegt/);
  f.run();
  assert.doesNotMatch(f.D("status").textContent, /Mischprofil/);
});

test("Mischprofil: Wechsel während Lesen, stiller Änderung und Rechenpause", (t) => {
  const f = mixedFixture(t), master = f.$("mp-master");
  const old = f.mixed();
  f.value(master, "1");
  assert.equal(old.aborts, 1);
  const second = f.mixed();
  old.load();
  assert.equal(f.D("result").hidden, true);
  master.value = "0";
  second.load();
  f.clear(false);
  assert.match(f.D("status").textContent, /während der Auswertung geändert/);
  f.mixed(file("lang.dpdiag", HEADER + Array.from({length: 100}, (_, i) => "\nAT " + i + "\n7 TIMEOUT").join(""))).load();
  f.computing();
  const late = f.clock.queuedCallback();
  f.value(master, "1");
  f.clear(false);
  f.run();
  const status = f.D("status").textContent;
  late();
  f.value(master, "2");
  assert.equal(f.D("status").textContent, status);
  assert.equal(f.D("result").hidden, false);
});

test("Mischprofil: ungeplante Stationen nur hier einordnen, unveränderter Entwurf bleibt gültig", (t) => {
  const f = mixedFixture(t);
  f.mixed(file("d.dpdiag", source("8 RX 00 04 00 00 00 17\n9 RX 00 04 00 00 24 68"))).load();
  f.detail(8, "Antwort aufgezeichnet");
  assert.match(f.D("notes").textContent, /im Mischprofil bekannt/);
  f.detail(9, "Antwort aufgezeichnet");
  assert.match(f.D("notes").textContent, /fehlt im Mischprofil/);
  const create = f.document.createElement;
  f.document.createElement = tag => {
    if (tag === "a") throw Error("Kein Download");
    return create(tag);
  };
  try { f.click(f.$("mp-save")); }
  finally { f.document.createElement = create; }
  assert.match(f.$("mp-status").textContent, /Kein Download/);
  assert.equal(f.D("result").hidden, false);
  assert.match(f.D("notes").textContent, /fehlt im Mischprofil/);
});

test("Mischprofil: stille Änderung nach Auswertung und alte Stationsknöpfe im nächsten Plan", (t) => {
  const f = mixedFixture(t);
  f.mixed().load();
  const old = f.stations()[2];
  f.$("mp-master").value = "7";
  f.click(f.D("next"));
  f.clear(false);
  f.value(f.$("mp-master"), "0");
  f.run();
  old.click();
  assert.equal(f.D("details").hidden, true);
  assert.equal(f.items("faults").length, 0);
  f.mixed().load();
  f.$("mp-program").value += " ";
  f.click(f.stations()[0]);
  f.clear(false);
});

test("Mischprofil: ausstehender Import sperrt die alte Kopie, Abbruch lässt neuen Vergleich zu", async (t) => {
  const f = mixedFixture(t);
  let release;
  f.pick(f.$("mp-file"), {size: 1, arrayBuffer: () => new Promise(resolve => { release = resolve; })});
  f.mixed();
  f.clear(false);
  assert.match(f.D("status").textContent, /noch nicht abgeschlossen/);
  assert.equal(f.readers.length, 0);
  f.value(f.$("mp-master"), "1");
  release(new Uint8Array([0]).buffer);
  await new Promise(setImmediate);
  f.mixed().load();
  assert.match(f.D("status").textContent, /Masteradresse im Entwurf: 1/);
});

test("V2-Offline-Festprofil: Solltyp, Fremdmaster und rohe Diagnose ohne Steckplatzzuordnung", async (t) => {
  const f = fixture(t);
  const { D, B, click } = f;
  const name = "et200l-runner.bus.json";
  await f.previewPlan(read(`examples/${name}`), name);
  click(B("file-accept"));
  const before = f.snapshot(), planUI = state(B("plan"));
  assert.equal(before.version, 2);
  f.run(file("runner-synthetisch.dpdiag", `${HEADER}\nMAP 5 0017 1 2 1\nAT 0\n5 RX 08 0C 00 02 00 17 42 02 81 83 21`
    + "\nAT 20\n9 RX 00 0C 00 00 00 18"));
  assert.match(D("status").textContent, /Masteradresse im Entwurf: 2.*DP-Runner · ET 200L 0x0017 \(Offline-Festprofil\)/);
  assert.match(D("status").textContent, /Keine Hersteller-GSD\. Keine Geräteprüfung oder Freigabe\./);
  assert.deepEqual(texts(f.stations()), ["Adresse 5 · Antwort aufgezeichnet", "Adresse 9 · Nicht geprüft"]);
  assert.deepEqual(f.detail(5, "Antwort aufgezeichnet"), { "Typ-ID (Ist)": "0x0017", Solltyp: "0x0017 · DP-Runner · ET 200L",
    Master: "Adresse 2", "Stationsstatus 1 / 2 / 3": "08 0C 00" });
  assert.match(D("notes").textContent, /MAP wird nicht angewendet.*Kanalreferenzen bleiben roh/);
  assert.deepEqual(texts(f.items("faults")), ["Referenz 1 · nur Rohreferenz",
    "Referenz 1 · nur Rohreferenz · Kanal 3 (roh) · Richtung: Ausgang · Auflösungscode 1 · Fehlercode 1"]);
  assert.doesNotMatch(D("faults").textContent, /Steckplatz|Modul|\b[IQ]\d+\b/);

  click(D("next"));
  assert.equal(f.detail(9, "Antwort aufgezeichnet")["Typ-ID (Ist)"], "0x0018");
  assert.match(D("notes").textContent, /Abweichender Typ.*Fremdmaster aufgezeichnet: Adresse 0 statt Offline-Soll 2/s);
  assert.equal(f.items("faults").length, 0);
  click(D("cancel"));
  f.clear(false);
  assert.equal(f.document.activeElement, D("choose"));
  assert.deepEqual(f.snapshot(), before);
  assert.deepEqual(state(B("plan")), planUI);
});

test("V2: Auflösungscode 0 zeigt das Kanal-Rohfeld, nicht einen Einzelkanal", async (t) => {
  const f = fixture(t);
  const name = "et200l-runner.bus.json";
  await f.previewPlan(read(`examples/${name}`), name);
  f.click(f.B("file-accept"));
  const rx = "5 RX 08 04 00 02 00 17";
  f.run(file("rohes-kanalfeld.dpdiag", source(`${rx} 81 43 01`)));
  f.detail(5, "Antwort aufgezeichnet");
  assert.deepEqual(texts(f.items("faults")), [
    "Referenz 1 · nur Rohreferenz · Kanal-Rohfeld: 3 (kein Einzelkanal) · Richtung: Eingang · Auflösungscode 0 · Fehlercode 1",
  ]);

  f.run(file("vergleich.dpdiag", source(`${rx} 80 37 01 81 43 21 80 00 01`)));
  f.detail(5, "Antwort aufgezeichnet");
  assert.deepEqual(texts(f.items("faults")), [
    "Referenz 0 · nur Rohreferenz · Kanal-Rohfeld: 55 (kein Einzelkanal) · Richtung: herstellerspezifisch · Auflösungscode 0 · Fehlercode 1",
    "Referenz 1 · nur Rohreferenz · Kanal 3 (roh) · Richtung: Eingang · Auflösungscode 1 · Fehlercode 1",
    "Referenz 0 · nur Rohreferenz · Kanal-Rohfeld: 0 (kein Einzelkanal) · Richtung: herstellerspezifisch · Auflösungscode 0 · Fehlercode 1",
  ]);
});

test("ohne geplante Stationen: Sitzungskatalog zählt nicht; unauflösbare Daten bleiben roh", async (t) => {
  const f = fixture(t);
  const { D, G, click } = f;
  click(G("choose"));
  f.pick(G("file"), file("lernstation.gsd", read("examples/lernstation.gsd")));
  await new Promise(setImmediate);
  click(G("accept"));
  assert.equal(G("entries").children.length, 1);
  const before = f.snapshot();
  const catalogUI = state(G("catalog"));
  f.run(file("roh.dpdiag", source("5 RX 0A 0C 80 FF 5A 31 03 81 83 81 83 01")));
  assert.match(D("status").textContent, /keine Teilnehmer geplant/);
  assert.deepEqual(f.detail(5, "Antwort aufgezeichnet"), { "Typ-ID (Ist)": "0x5A31", Solltyp: "Nicht geplant",
    Master: "0xFF · nicht zugeordnet", "Stationsstatus 1 / 2 / 3": "0A 0C 80" });
  for (const pattern of [/Unbekannter Gerätetyp/, /Keine Masterzuordnung/, /Station nicht bereit/, /Diagnoseüberlauf/,
    /Gerätebezogene Diagnose nicht aufgelöst.*Stationshinweis/]) assert.match(D("notes").textContent, pattern);
  assert.deepEqual(texts(f.items("faults")), [
    "Referenz 1 · nicht zugeordnet · Kanal-Rohfeld: 3 (kein Einzelkanal) · Richtung: Ausgang · Auflösungscode 0 · Fehlercode 1",
  ]);
  click(f.page("notes", "Stationshinweise: nächste Seite"));
  assert.match(D("notes").textContent, /Rohreferenz.*kein einzelner Kanal/s);
  assert.doesNotMatch(D("notes").textContent, /gesund|störungsfrei/i);
  assert.deepEqual(f.snapshot(), before);
  assert.deepEqual(state(G("catalog")), catalogUI);
});

test("Dateifehler und abgeschnittene Blöcke: kein Teilresultat und keine Änderung am bestehenden Plan", async (t) => {
  const f = fixture(t);
  const { D, B, click } = f;
  await f.previewPlan();
  click(B("file-accept"));
  const before = f.snapshot(), planUI = state(B("plan"));
  function error(pattern, name) {
    assert.equal(D("status").dataset.error, "true", D("status").textContent);
    assert.match(D("status").textContent, pattern);
    assert.equal(D("status").querySelector("bdi").textContent, name);
    assert.equal(f.$("dp-diagnosis").querySelector("img"), null);
    f.clear(false);
    assert.deepEqual(f.snapshot(), before);
    assert.deepEqual(state(B("plan")), planUI);
  }
  for (const [bad, pattern] of [
    [file("falsch <img src=x>.txt", diagBytes), /Endung.*\.dpdiag/],
    [file("zu-groß.dpdiag", diagBytes, MAX_BYTES + 1), /262\.144 Bytes/],
  ]) {
    f.run();
    click(D("history-toggle"));
    f.select(bad);
    error(pattern, bad.name);
    assert.equal(bad.reads, 0);
  }
  for (const [name, finish, pattern] of [
    ["struktur.dpdiag", (r) => r.load(), /Zeile 2:.*AT-Zeitpunkt/],
    ["block <img src=x>.dpdiag", (r) => r.load(), /Zeile 7:.*Diagnoseblock.*abgeschnitten/],
    ["lesefehler.dpdiag", (r) => r.error(), /Datei nicht lesen/],
    ["keine-bytes.dpdiag", (r) => r.load({}), /keine Dateibytes/],
    ["mehr-als-gemeldet.dpdiag", (r) => r.load(new ArrayBuffer(MAX_BYTES + 1)), /gelesenen Daten.*262\.144 Bytes/],
  ]) {
    const payload = name === "struktur.dpdiag" ? `${HEADER}\n5 INVALID` :
      `\uFEFF; Synthetisch\r\n${HEADER}\rAT 0\n5 RX ${RX}\n\nAT 1\r5 RX 08 0C 00 02 5A 31 81 83`;
    const bad = file(name, payload);
    f.select(bad);
    finish(f.start());
    error(pattern, name);
    assert.equal(bad.reads, 1);
  }
  f.run();
  assert.equal(D("status").dataset.error, "false", "Nach Fehlern ist ein neuer Vergleich möglich");
});

test("Verwerfen, Abbruch und Dateiersatz: verspätete Reader-Ereignisse übernehmen nichts", (t) => {
  const f = fixture(t);
  const { D, click } = f;
  const before = f.snapshot();
  const notRead = exampleFile();
  f.select(notRead);
  click(D("cancel"));
  f.clear(false);
  assert.equal(notRead.reads, 0);
  assert.equal(f.document.activeElement, D("choose"));

  f.select(exampleFile());
  const aborted = f.start();
  assert.match(D("cancel").textContent, /Auswertung abbrechen/);
  click(D("cancel"));
  assert.equal(aborted.aborts, 1);
  f.clear(false);
  const canceledStatus = D("status").textContent;
  aborted.load();
  aborted.error();
  assert.equal(D("status").textContent, canceledStatus);
  f.clear(false);

  f.select(exampleFile());
  const replaced = f.start();
  f.select(file("neu.dpdiag", source("9 INVALID", 42)));
  assert.equal(replaced.aborts, 1);
  f.clear(true);
  const current = f.start();
  replaced.load();
  assert.equal(D("result").hidden, true);
  assert.match(D("status").textContent, /neu\.dpdiag.*lokal gelesen/s);
  current.load();
  f.detail(9, "Ungültige Antwort");
  click(D("history-toggle"));
  const shown = state(D("result"));
  replaced.error();
  assert.deepEqual(state(D("result")), shown);
  assert.deepEqual(texts(D("time").children), ["42 ms"]);
  f.select(exampleFile());
  f.clear(true);
  f.start().load();
  assert.equal(D("result").hidden, false);
  click(D("cancel"));
  f.clear(false);
  assert.deepEqual(f.snapshot(), before);
});

test("Planwechsel und offene Rohwerte oder Stationsauswahl: Vergleich wird ungültig und erfordert Neuauswahl", async (t) => {
  const f = fixture(t);
  const { D, B, G, click } = f;
  const first = JSON.parse(planBytes);
  first.types[0].name = "Lernstation <img src=x>";
  first.types[0].modules[1].name = "8 DO <img src=x>";
  await f.previewPlan(JSON.stringify(first));
  click(B("file-accept"));
  f.run();
  click(D("next"));
  f.detail(5, "Antwort aufgezeichnet");
  assert.equal(D("fields").querySelector("bdi").textContent, first.types[0].name);
  assert.equal(D("faults").querySelector("bdi").textContent, first.types[0].modules[1].name);
  assert.equal(f.$("dp-diagnosis").querySelector("img"), null);
  click(D("history-toggle"));

  function invalidated() {
    f.clear(false);
    assert.match(D("status").textContent, /Auswahl und Auswertung sind ungültig/);
  }
  function blocked() {
    const recording = exampleFile();
    const count = f.readers.length;
    f.select(recording);
    click(D("analyze"));
    f.clear(false);
    assert.equal(D("status").dataset.error, "true");
    assert.match(D("status").textContent, /offenen Eingaben und Auswahlen im Busentwurf.*erneut/s);
    assert.equal(f.readers.length, count, "Kein Dateizugriff ohne eindeutigen Plan");
    assert.equal(recording.reads, 0);
  }

  const second = JSON.parse(planBytes);
  second.master = 3;
  second.stations[0].slots[1].module = 2;
  await f.previewPlan(JSON.stringify(second));
  invalidated();
  blocked();
  click(B("file-accept"));
  f.clear(false);
  f.run();
  assert.match(D("status").textContent, /Masteradresse im Entwurf: 3/);
  click(D("next"));
  f.detail(5, "Antwort aufgezeichnet");
  assert.match(D("notes").textContent, /Fremdmaster.*Adresse 2 statt Offline-Soll 3/);
  assert.equal(f.items("faults").length, 2);
  assert.ok(texts(f.items("faults")).every((entry) => entry.startsWith("Referenz 1 · nicht zugeordnet")));
  assert.doesNotMatch(D("faults").textContent, /Steckplatz 2|8 DO/);

  f.select(exampleFile());
  const pending = f.start();
  f.value(B("master"), "126");
  invalidated();
  assert.equal(pending.aborts, 1);
  pending.load();
  invalidated();
  blocked();
  assert.equal(B("master").value, "126", "Diagnose darf die rohe Eingabe nicht verwerfen");
  assert.equal(B("master-current").textContent, "Adresse 3");
  click(B("master-reset"));
  f.clear(false);
  assert.deepEqual(f.snapshot(), second);

  f.select(exampleFile());
  click(B("station-1"));
  click(B("slot-2"));
  f.clear(true); // Reine Navigation im Plan ohne Änderung.
  f.value(B("slot-module"), "1");
  invalidated();
  blocked();
  assert.equal(B("slot-module").value, "1");
  click(B("slot-module-reset"));
  assert.deepEqual(f.snapshot(), second);

  click(G("choose"));
  f.pick(G("file"), file("lernstation.gsd", read("examples/lernstation.gsd")));
  await new Promise(setImmediate);
  click(G("accept"));
  f.run();
  click(G("entries").querySelectorAll("button").find((button) => button.textContent === "Station planen"));
  invalidated();
  blocked();
  assert.equal(B("add").hidden, false);
  click(B("add-cancel"));
  f.clear(false);
  assert.deepEqual(f.snapshot(), second);

  // Wirksame Planänderung ohne vorherige Rohwerte oder Dateivorschau.
  f.run();
  if (!B("editor-1")) click(B("station-1"));
  f.confirmations.push(/Adresse 5.*entfernen/);
  click(B("station-remove"));
  invalidated();
  f.run();
  assert.equal(f.detail(5, "Antwort aufgezeichnet").Solltyp, "Nicht geplant");
  assert.deepEqual(f.snapshot(), { ...second, stations: [second.stations[1]] });
});

function largeRecording() {
  const faults = Array.from({ length: 79 }, (_, i) => `${(0x80 + i % 64).toString(16)} 83 21`).join(" ");
  const rounds = Array.from({ length: 256 }, (_, ms) => {
    const count = ms === 0 || ms === 255 ? 126 : 70;
    const observations = Array.from({ length: count }, (_, i) => {
      const address = count - i - 1;
      if (ms === 0 && address === 0) return `0 RX 08 0C 00 02 5A 31 ${faults}`;
      return `${address} ${ms % 2 ? "INVALID" : "TIMEOUT"}`;
    });
    return [`AT ${ms}`, ...observations].join("\n");
  });
  const base = `${HEADER}\n${rounds.join("\n")}\n;`;
  // ASCII: exakt 262144 UTF-8-Bytes mit einem abschließenden Kommentar.
  const recording = file("grenze.dpdiag", base + "x".repeat(MAX_BYTES - base.length));
  assert.equal(recording.size, MAX_BYTES);
  return recording;
}

function loadLarge(f) {
  const recording = largeRecording();
  f.select(recording);
  const reader = f.start();
  assert.equal(f.clock.pending(), 0, "Vor Leseende wird kein Rechenpaket eingeplant");
  reader.load();
  assert.equal(recording.reads, 1);
  assert.equal(reader.readyState, 2);
  f.computing();
  return reader;
}

function assertLateTimerInert(f, late) {
  const observed = ["status", "selection-actions", "result"].map(f.D);
  const before = observed.map(state);
  const focused = f.document.activeElement;
  assert.equal(f.clock.pending(), 0, "Das ausstehende Rechenpaket wurde abbestellt");
  late();
  assert.equal(f.clock.pending(), 0, "Der alte Timer plant kein weiteres Paket ein");
  assert.deepEqual(observed.map(state), before, "Der alte Timer ändert weder Status noch Ergebnis");
  assert.equal(f.document.activeElement, focused);
}

function cancelAfterRead(f, reader) {
  f.computing();
  const late = f.clock.queuedCallback();
  f.click(f.D("cancel"));
  assert.equal(reader.aborts, 0, "Eine vollständig gelesene Datei wird nicht erneut abgebrochen");
  f.clear(false);
  assert.match(f.D("status").textContent, /Auswahl und Auswertung verworfen/);
  assert.equal(f.document.activeElement, f.D("choose"));
  assertLateTimerInert(f, late);
}

test("Abbruch direkt nach Leseende stoppt die noch laufende Auswertung", (t) => {
  const f = fixture(t);
  cancelAfterRead(f, loadLarge(f));
});

test("Planwechsel und Dateiaustausch während der Berechnung: verspätete Timer veröffentlichen nichts", async (t) => {
  const f = fixture(t);
  const { D, B, click, clock } = f;
  await f.previewPlan();
  click(B("file-accept"));
  const before = f.snapshot();

  const oldPlanReader = loadLarge(f);
  clock.tick();
  f.computing();
  const oldPlanTimer = clock.queuedCallback();
  click(B("station-1"));
  f.computing();
  f.confirmations.push(/Adresse 5.*entfernen/);
  click(B("station-remove"));
  assert.deepEqual(f.snapshot(), { ...before, stations: [before.stations[1]] });
  assert.equal(oldPlanReader.aborts, 0);
  f.clear(false);
  assert.match(D("status").textContent, /Auswahl und Auswertung sind ungültig/);
  assertLateTimerInert(f, oldPlanTimer);

  const oldFileReader = loadLarge(f);
  clock.tick();
  f.computing();
  const oldFileTimer = clock.queuedCallback();
  f.select(file("neu.dpdiag", source("9 INVALID", 42)));
  assert.equal(oldFileReader.aborts, 0);
  assert.equal(clock.pending(), 0);
  f.clear(true);
  f.start().load();
  assert.match(D("status").textContent, /neu\.dpdiag.*1 Diagnoserunden/s);
  assert.deepEqual(texts(D("time").children), ["42 ms"]);
  f.detail(9, "Ungültige Antwort");
  assertLateTimerInert(f, oldFileTimer);
});

test("Größen- und Rundengrenze: vollständige Auswertung in Paketen, begrenzter DOM und Abbruch vor dem letzten Paket", (t) => {
  const f = fixture(t);
  const { D, click, clock } = f;
  const elementCount = (node) => 1 + node.children.reduce((count, child) => count + elementCount(child), 0);
  loadLarge(f);
  const emptySize = elementCount(D("result"));
  let ticks = 0;
  while (clock.pending()) {
    f.computing(); // Vor jedem Paket bleibt auch der versteckte Ergebnis-DOM leer.
    assert.ok(++ticks <= 1024, "Die Berechnung muss terminieren");
    clock.tick();
  }
  assert.ok(ticks >= 2, "Die große Eingabe benötigt mehrere separat getaktete Timer");
  assert.equal(D("result").hidden, false, D("status").textContent);
  assert.equal(f.document.activeElement, D("time"));
  assert.match(D("status").textContent, /256 Diagnoserunden/);
  assert.equal(D("time").children.length, 256);
  assert.equal(D("time").children.at(-1).textContent, "255 ms");
  assert.equal(f.items("rows").length, 8);
  assert.match(D("rows").textContent, /Einträge 1–8 von 126/);
  f.detail(0, "Antwort aufgezeichnet");
  assert.equal(f.items("faults").length, 8);
  const moreFaults = f.page("faults", "Erweiterte Diagnose: nächste Seite");
  for (let page = 1; page < 10; page++) {
    click(moreFaults);
    assert.ok(f.items("faults").length <= 8);
  }
  assert.equal(moreFaults.disabled, true);
  assert.match(D("faults").textContent, /Einträge 73–79 von 79/);
  assert.match(f.items("faults").at(-1).textContent, /^Referenz 14 .*Kanal 3/);
  assert.equal(f.items("events").length, 0, "Verlauf wird erst auf Anforderung gerendert");
  click(D("history-toggle"));
  assert.equal(f.items("events").length, 10);
  assert.match(D("events").textContent, /Einträge 1–10 von 18032/);
  assert.ok(elementCount(D("result")) <= emptySize + 256 + 80,
    "Neben den Zeitoptionen wachsen Stationsliste, Details und Verlauf nur um wenige Seitenelemente");
  click(f.page("events", "Änderungsverlauf: nächste Seite"));
  assert.equal(f.items("events").length, 10);
  assert.match(f.items("events")[0].textContent, /^0 ms · Adresse 10:/);

  const moreRows = f.page("rows", "Stationsliste: nächste Seite");
  for (let page = 1; page < 16; page++) {
    click(moreRows);
    assert.equal(D("details").hidden, true);
    assert.equal(f.items("faults").length, 0);
    assert.ok(f.items("rows").length <= 8);
  }
  assert.equal(moreRows.disabled, true);
  assert.match(D("rows").textContent, /Einträge 121–126 von 126/);
  assert.equal(f.stations().at(-1).textContent, "Adresse 125 · Timeout");
  click(f.page("rows", "Stationsliste: vorherige Seite"));
  assert.equal(f.stations()[0].textContent, "Adresse 112 · Timeout");
  f.value(D("time"), "255");
  assert.match(D("time-status").textContent, /256 von 256 · 255 ms/);
  assert.equal(D("next").disabled, true);
  assert.equal(f.stations()[0].textContent, "Adresse 0 · Ungültige Antwort");
  assert.equal(f.page("rows", "Stationsliste: vorherige Seite").disabled, true);
  click(D("prev"));
  assert.match(D("rows").textContent, /Einträge 1–8 von 70/);
  assert.equal(f.stations()[0].textContent, "Adresse 0 · Timeout");

  // Dieselbe Eingabe mit demselben Plan: Der nächste Timer wäre der Veröffentlichungstakt.
  const reader = loadLarge(f);
  for (let i = 1; i < ticks; i++) {
    clock.tick();
    f.computing();
  }
  cancelAfterRead(f, reader);
});
