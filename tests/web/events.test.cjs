"use strict";

const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { test } = require("node:test");
const { runInNewContext } = require("node:vm");
const { htmlDocument } = require("./support/offline-dom.cjs");

const html = readFileSync(join(__dirname, "../..", "web/index.html"), "utf8");
const source = readFileSync(join(__dirname, "../..", "web/events.js"), "utf8");
const ID_A = "0123456789abcdef0123456789abcdef";
const ID_B = "fedcba9876543210fedcba9876543210";
const CAPACITY = 128;
const UTC = 1798000000123;
const MAX_UTC = 253402300799999;
const modes = { RUN: "RUN", STOP: "STOP", SCAN_ERROR: "STOP", RECOVERED: "RUN" };
const messages = {
  RUN: "Simulator auf RUN geschaltet.",
  STOP: "Simulator auf STOP geschaltet.",
  SCAN_ERROR: "Simulatorzyklus fehlgeschlagen: ungültiges Eingangsabbild.",
  RECOVERED: "Erster erfolgreicher RUN-Zyklus nach einem Scanfehler.",
};
const entry = (seq, kind, utc_ms = UTC, message = messages[kind]) => ({ seq, utc_ms, kind, mode: modes[kind], message });
const history = (events, project_id = ID_A, discarded = 0) => ({ version: 1, project_id, capacity: CAPACITY, discarded, events });
const ring = (discarded, utc = UTC) => history(Array.from({ length: CAPACITY }, (_, i) => {
  const seq = discarded + i + 1;
  return entry(seq, seq % 2 ? "RUN" : "STOP", utc);
}), ID_A, discarded);
const first = () => history([entry(1, "RUN")]);
const flush = () => new Promise(setImmediate);
const plain = (value) => JSON.parse(JSON.stringify(value));

function load(window, globals = {}) {
  runInNewContext(source, { ...globals, window }, { filename: "web/events.js" });
  return window.SentinelEvents;
}

function deferred() {
  let resolve, reject;
  const promise = new Promise((ok, fail) => { resolve = ok; reject = fail; });
  return { promise, resolve, reject };
}

function fixture(t) {
  const requests = [], effects = [], timers = new Map();
  let allowFetch = false, timerId = 0;
  const forbid = (what) => () => { effects.push(what); throw new Error(`Nicht erlaubter Zugriff: ${what}`); };
  const { root, document } = htmlDocument(html, forbid, forbid("Navigation/Download"));
  const get = (id) => document.getElementById(id);
  const panel = get("events-panel"), button = get("events-fetch"), list = get("events-list"), status = get("events-status");
  assert.ok(panel && button && list && status);
  assert.equal(panel.querySelector("#events-fetch"), button);
  assert.equal(panel.querySelector("#events-list"), list);
  assert.equal(panel.querySelector("#events-status"), status);

  const create = document.createElement;
  document.createElement = (tag) => {
    if (/^(a|audio|embed|form|iframe|img|link|object|script|source|video)$/i.test(tag)) forbid(`Dynamisches Element ${tag}`)();
    return create(tag);
  };
  const lifecycle = new EventTarget();
  document.addEventListener = lifecycle.addEventListener.bind(lifecycle);
  document.removeEventListener = lifecycle.removeEventListener.bind(lifecycle);
  document.hidden = false;
  Object.defineProperty(document, "visibilityState", { get: () => document.hidden ? "hidden" : "visible" });
  get("scan-error").textContent = "Nur aktuelle lokale Diagnose";
  const controlled = ["save", "run", "stop", "editor", "addresses", "trace-panel", "hardware"].map(get);
  for (const node of controlled) {
    for (const type of ["click", "input", "change", "submit"]) node.addEventListener(type, forbid(`#${node.id}:${type}`));
  }
  function tree(node) {
    return [node.tagName, node.className, node.value, node.textContent, node.hidden, node.disabled,
      [...node.attributes], { ...node.dataset }, node.children.map(tree)];
  }
  const outside = [...controlled, get("scan-error"), get("mode")];
  const original = outside.map(tree);
  const guards = {
    ...Object.fromEntries(["XMLHttpRequest", "WebSocket", "WebTransport", "EventSource", "Worker",
      "SharedWorker", "RTCPeerConnection", "Image", "open", "setInterval"].map((name) => [name, forbid(name)])),
    ...Object.fromEntries(["localStorage", "sessionStorage", "indexedDB", "caches"].map((name) => [name,
      new Proxy({}, { get: forbid(`${name} lesen`), set: forbid(`${name} schreiben`) })])),
    navigator: { sendBeacon: forbid("sendBeacon"), usb: { requestDevice: forbid("USB") }, serial: { requestPort: forbid("Serial") } },
  };
  const api = {
    ...guards, document, AbortController,
    fetch(url, options) {
      if (!allowFetch) forbid(`Fetch ohne Klick: ${url}`)();
      assert.equal(url, "/api/events");
      assert.equal(options.method, "GET");
      assert.equal(options.cache, "no-store");
      assert.equal(options.body, undefined);
      assert.ok(options.signal instanceof AbortSignal);
      assert.equal(options.signal.aborted, false);
      const headers = deferred(), body = deferred();
      const request = {
        signal: options.signal, reads: 0, aborts: 0,
        headers(status = 200) {
          headers.resolve({ ok: status === 200, status, json() { request.reads++; return body.promise; } });
          return flush();
        },
        body(data) { body.resolve(data); return flush(); },
        badJSON() { body.reject(new SyntaxError("Vertraulicher JSON-Rohfehler")); return flush(); },
        fail() { headers.reject(new TypeError("Vertraulicher Transport-Rohfehler")); return flush(); },
        async answer(data) { await this.headers(); return this.body(data); },
      };
      request.signal.addEventListener("abort", () => { request.aborts++; });
      requests.push(request);
      // Abort allein erfüllt den Test nicht: verspätete Fetch-/JSON-Promises laufen im Stub bewusst weiter.
      return headers.promise;
    },
    setTimeout(callback, delay) {
      assert.ok(Number.isSafeInteger(delay) && delay > 0 && delay <= 30000, "Endliche Abruffrist");
      timers.set(++timerId, callback);
      return timerId;
    },
    clearTimeout(id) { timers.delete(id); },
  };
  const browser = Object.assign(new EventTarget(), api);
  document.defaultView = browser;
  // app.js bleibt aus: sync() ist die Host-Grenze; Oberfläche und events.js sind unverändert echt.
  const view = load(browser, api).mount(panel);
  t.after(() => {
    assert.deepEqual(effects, [], "Kein weiterer Netz-, Speicher-, Geräte- oder Steuerzugriff");
    assert.equal(timers.size, 0, "Keine verwaiste Abruffrist");
    assert.deepEqual(outside.map(tree), original, "Aktuelle Diagnose, Bedienung und fremde Ansichten bleiben unverändert");
  });
  return {
    root, document, panel, button, list, status, requests,
    sync(options) { view.sync({ online: true, projectChanged: false, epochChanged: false, ...options }); },
    start() {
      assert.equal(button.disabled, false);
      assert.notEqual(button.getAttribute("aria-disabled"), "true");
      const count = requests.length;
      allowFetch = true;
      try { button.click(); } finally { allowFetch = false; }
      assert.equal(requests.length, count + 1, "Nur der manuelle Klick startet genau einen lesenden Abruf");
      return requests.at(-1);
    },
    deadline() { assert.equal(timers.size, 1); return timers.values().next().value; },
    windowEvent(type) { browser.dispatchEvent(new Event(type)); },
    tabHidden(hidden) { document.hidden = hidden; lifecycle.dispatchEvent(new Event("visibilitychange")); },
    rows: () => list.children.map((row) => ({
      seq: row.querySelector(".events-sequence").textContent,
      kind: row.dataset.kind,
      label: row.querySelector(".events-kind").textContent,
      mode: row.querySelector(".events-mode").textContent,
      time: row.querySelector(".events-time").textContent,
      dateTime: row.querySelector("time")?.getAttribute("datetime") ?? null,
      message: row.querySelector(".events-message").textContent,
    })),
    displayed: () => tree(list),
  };
}

const { parse } = load({});
const historical = /bisherige historische Momentaufnahme/i;

// RUN-Befehl, Scanfehler und scanbedingtes STOP sind eigenständige Ereignisse. Weder der
// erste Neustart mit anschließendem STOP noch der gescheiterte Neustart ist eine Wiederkehr.
const failure = history([
  entry(1, "RUN"), entry(2, "SCAN_ERROR"),
  entry(3, "STOP", UTC, "Simulator durch Scanfehler auf STOP gewechselt."),
  entry(4, "SCAN_ERROR", null, "Simulatorzyklus fehlgeschlagen: ungültige oder rückläufige Scanzeit."),
  entry(5, "RUN", UTC - 1), entry(6, "STOP", UTC - 1), entry(7, "RUN", UTC - 2),
  entry(8, "SCAN_ERROR", UTC - 2), entry(9, "STOP", UTC - 2, "Simulator durch Scanfehler auf STOP gewechselt."),
  entry(10, "RUN", UTC - 3), entry(11, "RECOVERED", UTC - 3),
]);

test("parse akzeptiert leeren Ring, UTC-Grenzen, fehlende Uhr und rückläufige Zeit; kopiert unabhängig", () => {
  assert.deepEqual(plain(parse(history([]))), history([]));
  for (const input of [plain(failure), ring(Number.MAX_SAFE_INTEGER - CAPACITY, MAX_UTC), history([
    entry(1, "RUN", MAX_UTC), entry(2, "STOP", 0, "ä".repeat(240)),
  ])]) {
    input.events.forEach(Object.freeze);
    Object.freeze(input.events);
    Object.freeze(input);
    const result = parse(input);
    assert.deepEqual(plain(result), input);
    assert.notEqual(result, input);
    assert.notEqual(result.events, input.events);
    result.events.forEach((value, i) => assert.notEqual(value, input.events[i]));
  }
});

test("parse verlangt exaktes Schema, konsistenten 128er-Ring und gültige Ereignisfelder", () => {
  const valid = first();
  for (const bad of [null, [], "JSON", {}, history([], ID_A, 1), { ...ring(0), events: [...ring(0).events, entry(129, "RUN")] },
    { ...valid, recorder_error: true }, { ...valid, run_epoch: 0 }, { ...valid, version: "1" }, { ...valid, version: 2 },
    { ...valid, project_id: ID_A.toUpperCase() }, { ...valid, project_id: ID_A + "\n" }, { ...valid, project_id: ID_A.slice(1) },
    { ...valid, capacity: 127 }, { ...valid, capacity: "128" }, { ...valid, discarded: -1 }, { ...valid, discarded: "0" },
    { ...valid, discarded: 0.1 }, { ...valid, discarded: 1 }, { ...valid, discarded: Infinity }, { ...valid, events: {} },
    { ...valid, events: new Array(1) }, ring(Number.MAX_SAFE_INTEGER - CAPACITY + 1)]) {
    assert.throws(() => parse(bad), { name: "Error" });
  }
  const e = valid.events[0];
  const missingTime = { ...e };
  delete missingTime.utc_ms;
  for (const bad of [null, [], missingTime, { ...e, source: "HARDWARE" },
    ...[{ seq: "1" }, { seq: 0 }, { seq: 2 }, { utc_ms: false }, { utc_ms: "0" }, { utc_ms: 0.1 }, { utc_ms: -1 },
      { utc_ms: MAX_UTC + 1 }, { utc_ms: NaN }, { utc_ms: undefined }, { kind: "RECORDER_ERROR" }, { kind: "toString" },
      { kind: "__proto__" }, { kind: "SCAN_ERROR" }, { mode: "STOP" }, { mode: "run" }, { message: null },
      { message: "" }, { message: " " }, { message: "ä".repeat(241) }, { message: "Zeile\nRohtext" }, { message: "Text\u202e" },
    ].map((patch) => ({ ...e, ...patch }))]) {
    assert.throws(() => parse(history([bad])), { name: "Error" });
  }
  for (const seq of [1, 3]) assert.throws(() => parse(history([e, entry(seq, "STOP")])), { name: "Error" });
});

test("echter Abschnitt mit Navigation und nur manuellem, lesendem Abruf; leere Historie bleibt leer", async (t) => {
  const f = fixture(t);
  const scripts = f.root.querySelectorAll("script");
  const script = scripts.find((node) => node.getAttribute("src") === "/events.js");
  const app = scripts.find((node) => /^(?:\/)?app\.js$/.test(node.getAttribute("src") ?? ""));
  assert.ok(script && app && scripts.indexOf(script) < scripts.indexOf(app));
  assert.notEqual(script.getAttribute("defer"), null);
  assert.ok(f.root.querySelectorAll("link").some((node) => node.href === "/events.css" && node.getAttribute("rel") === "stylesheet"));
  assert.equal(f.root.querySelector("nav").querySelectorAll("a").find((node) => node.href === "#events-panel")?.textContent, "Fehlerhistorie");
  assert.match(f.panel.textContent, /historische Momentaufnahme, keine aktuelle Diagnose/i);
  assert.equal(f.status.getAttribute("role"), "status");
  assert.deepEqual(f.panel.querySelectorAll("button"), [f.button]);
  assert.equal(f.button.textContent, "Historie abrufen");
  assert.equal(f.button.disabled, true);
  f.button.click();
  f.sync({ online: false });
  f.button.click();
  f.sync({ projectChanged: true });
  f.sync();
  assert.equal(f.requests.length, 0);
  assert.equal(f.list.hidden, true);
  f.button.focus();
  const request = f.start();
  assert.equal(f.button.getAttribute("aria-disabled"), "true");
  f.button.click();
  assert.equal(f.requests.length, 1);
  await request.answer(history([]));
  assert.equal(f.document.activeElement, f.button);
  assert.equal(f.button.getAttribute("aria-disabled"), "false");
  assert.equal(f.list.hidden, true);
  assert.equal(f.list.children.length, 0);
  assert.match(f.status.textContent, /noch keine Ereignisse/i);
  assert.match(f.status.textContent, /Ringüberlauf verworfen: 0/);
});

test("Störsequenz: nur Serverereignisse, neueste seq zuerst, UTC-Millisekunden oder Zeit unbekannt", async (t) => {
  const f = fixture(t);
  f.sync();
  await f.start().answer(history(failure.events.slice(0, -1)));
  assert.equal(f.rows().length, failure.events.length - 1);
  assert.equal(f.rows()[0].kind, "RUN");
  assert.ok(f.rows().every(({ kind }) => kind !== "RECOVERED"), "RUN allein belegt keine Wiederkehr");
  await f.start().answer(failure);
  assert.equal(f.list.hidden, false);
  const rows = f.rows(), newest = [...failure.events].reverse();
  assert.deepEqual(rows.map(({ seq, kind, mode, message }) => [seq, kind, mode, message]),
    newest.map((e) => [`#${e.seq}`, e.kind, `Modus: ${e.mode}`, e.message]));
  assert.equal(rows.find((row) => row.seq === "#4").time, "Zeit unbekannt");
  assert.equal(rows.find((row) => row.seq === "#4").dateTime, null);
  for (const row of rows.filter((row) => row.seq !== "#4")) {
    const raw = newest.find((e) => `#${e.seq}` === row.seq).utc_ms;
    assert.equal(row.dateTime, new Date(raw).toISOString());
    assert.match(row.time, /\d{2}\.\d{2}\.\d{4} \d{2}:\d{2}:\d{2}\.\d{3} UTC$/);
  }
  assert.match(rows[0].label, /Wiederkehr/i);
  assert.match(rows[1].label, /Moduswechsel/i);
  assert.match(rows.find((row) => row.seq === "#8").label, /Scanfehler/i);
  assert.doesNotMatch(f.list.textContent, /Nur aktuelle lokale Diagnose/);
});

test("Meldung bleibt vollständig als Text erhalten und wird nicht als HTML interpretiert", async (t) => {
  const f = fixture(t);
  const markup = "<b>Nur Text</b><img src=x onerror=alert(1)> & ";
  const message = markup.padEnd(240, "ä");
  f.sync();
  await f.start().answer(history([entry(1, "SCAN_ERROR", MAX_UTC, message), entry(2, "RUN", 0)]));
  const [epoch, upper] = f.rows();
  assert.equal(upper.message, message);
  assert.equal(upper.time, "31.12.9999 23:59:59.999 UTC");
  assert.equal(epoch.time, "01.01.1970 00:00:00.000 UTC");
  assert.equal(f.list.querySelector("img"), null);
  assert.equal(f.list.querySelector("b"), null);
});

test("Ringüberlauf: echte Überschreibungszahl, keine Duplikate oder vermischten Fenster", async (t) => {
  const f = fixture(t);
  f.sync();
  await f.start().answer(ring(0));
  await f.start().answer(ring(4));
  assert.deepEqual(f.rows().map(({ seq }) => seq), Array.from({ length: CAPACITY }, (_, i) => `#${132 - i}`));
  assert.match(f.status.textContent, /128 von 128.*Ringüberlauf verworfen: 4\b/);
  const before = f.displayed();
  const conflicting = ring(5);
  conflicting.events[0].utc_ms--;
  await f.start().answer(conflicting);
  assert.match(f.status.textContent, /widersprüchlich/i);
  assert.deepEqual(f.displayed(), before);
  // Eine spätere, disjunkte Momentaufnahme darf eine frühere UTC-Zeit haben.
  await f.start().answer(ring(1200, 0));
  assert.equal(f.rows().length, CAPACITY);
  assert.equal(f.rows()[0].seq, "#1.328");
  assert.equal(f.rows().at(-1).seq, "#1.201");
  assert.match(f.status.textContent, /Ringüberlauf verworfen: 1\.200/);
});

test("Rückschritt, Widerspruch, Schema-, HTTP- und Transportfehler markieren nur die vorige Historie", async (t) => {
  const f = fixture(t);
  f.sync();
  const valid = history([entry(1, "RUN"), entry(2, "STOP")]);
  await f.start().answer(valid);
  const before = f.displayed();
  const preserved = (reason) => {
    assert.equal(f.status.dataset.error, "true");
    assert.match(f.status.textContent, reason);
    assert.match(f.status.textContent, historical);
    assert.deepEqual(f.displayed(), before);
  };
  await f.start().answer(first());
  preserved(/veraltet|widersprüchlich/i);
  for (const changed of [{ utc_ms: null }, { message: "Andere Statusmeldung." }, { kind: "SCAN_ERROR" }]) {
    await f.start().answer(history([valid.events[0], { ...valid.events[1], ...changed }, entry(3, "RUN")]));
    preserved(/veraltet|widersprüchlich/i);
  }
  await f.start().answer({ ...valid, events: [{ ...valid.events[0], utc_ms: "defekt" }] });
  preserved(/ungültig/i);
  const brokenJSON = f.start();
  await brokenJSON.headers();
  await brokenJSON.badJSON();
  preserved(/ungültig/i);
  const unavailable = f.start();
  await unavailable.headers(503);
  await unavailable.body({ error: "Vertraulicher HTTP-Rohfehler", ...valid });
  assert.equal(unavailable.reads, 0, "HTTP-Fehler dürfen keine Teilhistorie oder ihren Rohtext übernehmen");
  preserved(/nicht verfügbar/i);
  await f.start().fail();
  preserved(/fehlgeschlagen/i);
  assert.doesNotMatch(f.panel.textContent, /Vertraulicher/);
  await f.start().answer(valid);
  assert.equal(f.status.dataset.error, "false");
  assert.doesNotMatch(f.status.textContent, historical);
});

test("bestätigter Projektwechsel blendet alte Historie aus und entwertet einen noch offenen JSON-Body", async (t) => {
  const f = fixture(t);
  f.sync();
  await f.start().answer(first());
  const old = f.start();
  await old.headers();
  assert.equal(old.reads, 1);
  f.sync({ projectChanged: true });
  assert.equal(old.signal.aborted, true);
  assert.equal(old.aborts, 1);
  assert.equal(f.list.hidden, true);
  assert.equal(f.list.children.length, 0);
  assert.doesNotMatch(f.status.textContent, historical);
  assert.equal(f.requests.length, 2);
  await f.start().answer(history([entry(1, "SCAN_ERROR", null)], ID_B));
  const stable = [f.displayed(), f.status.textContent];
  await old.body(history([entry(1, "RUN"), entry(2, "STOP")]));
  assert.deepEqual([f.displayed(), f.status.textContent], stable);
  assert.deepEqual(f.rows().map(({ kind }) => kind), ["SCAN_ERROR"]);
  f.sync({ projectChanged: true, online: false });
  assert.equal(f.button.disabled, true);
  assert.equal(f.list.hidden, true);
  assert.equal(f.list.children.length, 0);
  assert.doesNotMatch(f.status.textContent, historical);
  assert.equal(f.requests.length, 3);
});

test("neue Projekt-ID aus manuellem Serverabruf ersetzt die Historie auch ohne sichtbare Projektänderung", async (t) => {
  const f = fixture(t);
  f.sync();
  await f.start().answer(failure);
  f.sync();
  assert.equal(f.requests.length, 1);
  await f.start().answer(history([], ID_B));
  assert.equal(f.list.hidden, true);
  assert.equal(f.list.children.length, 0);
  assert.match(f.status.textContent, /neu geladenes Simulatorprojekt.*noch keine Ereignisse/i);
});

test("Epochwechsel: alte Header werden ignoriert, bisherige Historie bleibt und neuer Abruf läuft weiter", async (t) => {
  const f = fixture(t);
  f.sync();
  await f.start().answer(first());
  const before = f.displayed();
  const old = f.start();
  f.sync({ epochChanged: true });
  assert.equal(old.signal.aborted, true);
  assert.match(f.status.textContent, /Laufepoche/i);
  assert.match(f.status.textContent, historical);
  assert.deepEqual(f.displayed(), before);
  assert.equal(f.requests.length, 2);
  const next = f.start();
  await old.headers();
  await old.body(history([], ID_B));
  assert.equal(old.reads, 0);
  assert.equal(next.signal.aborted, false);
  assert.equal(f.button.getAttribute("aria-disabled"), "true");
  assert.deepEqual(f.displayed(), before);
  await next.answer(history([entry(1, "RUN"), entry(2, "STOP")]));
  assert.deepEqual(f.rows().map(({ kind }) => kind), ["STOP", "RUN"]);
});

test("Tabwechsel fragt nicht nach; Timeout und Offline entwerten späte Antworten ohne neue Steueraktion", async (t) => {
  const f = fixture(t);
  f.sync();
  await f.start().answer(first());
  const before = f.displayed();
  const timed = f.start();
  await timed.headers();
  const expire = f.deadline();
  f.tabHidden(true);
  f.tabHidden(false);
  assert.equal(f.requests.length, 2);
  assert.deepEqual(f.displayed(), before);
  expire();
  assert.equal(timed.signal.aborted, true);
  assert.equal(timed.aborts, 1);
  assert.match(f.status.textContent, /Zeitlimit/i);
  assert.match(f.status.textContent, historical);
  assert.deepEqual(f.displayed(), before);
  const offline = f.start();
  expire(); // Bereits eingereihte alte Timerfunktion darf den nächsten Request nicht entwerten.
  assert.equal(offline.signal.aborted, false);
  f.windowEvent("offline");
  assert.equal(offline.signal.aborted, true);
  assert.equal(f.button.disabled, true);
  assert.match(f.status.textContent, /nicht verbunden/i);
  assert.match(f.status.textContent, historical);
  assert.deepEqual(f.displayed(), before);
  f.windowEvent("online");
  assert.equal(f.button.disabled, true, "Browser-online ist keine Simulatorbestätigung");
  f.button.click();
  assert.equal(f.requests.length, 3);
  f.sync();
  await f.start().answer(history([entry(1, "RUN"), entry(2, "STOP")]));
  const stable = [f.displayed(), f.status.textContent];
  await offline.headers();
  await offline.body(history([], ID_B));
  await timed.body(history([entry(1, "SCAN_ERROR", null)], ID_B));
  assert.equal(offline.reads, 0);
  assert.deepEqual([f.displayed(), f.status.textContent], stable);
});

test("Verlassen der Seite bricht Abruf ab; verspäteter JSON-Fehler überschreibt Status nicht", async (t) => {
  const f = fixture(t);
  f.sync();
  await f.start().answer(first());
  const pending = f.start();
  await pending.headers();
  f.windowEvent("pagehide");
  assert.equal(pending.signal.aborted, true);
  assert.equal(pending.aborts, 1);
  assert.match(f.status.textContent, /abgebrochen/i);
  assert.match(f.status.textContent, historical);
  const stable = [f.displayed(), f.status.textContent];
  await pending.badJSON();
  f.windowEvent("pageshow");
  assert.equal(f.requests.length, 2);
  assert.deepEqual([f.displayed(), f.status.textContent], stable);
});
