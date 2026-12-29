const assert = require("node:assert/strict");
const { createHash, webcrypto } = require("node:crypto");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { test } = require("node:test");
const { runInNewContext } = require("node:vm");

const source = readFileSync(join(__dirname, "../..", "web", "live.js"), "utf8");
const flush = () => new Promise(setImmediate);
const EPOCH = 1733150000;
const LEAD = Object.freeze({ name: "TestLeitung", role: "Leitung", can_program: true, can_reset: true });
const DEFAULT_ST = "S2.Q0 := S3.I0;";
const INSTALLED_ID = "c".repeat(32);
const NEXT_INSTALLED_ID = "d".repeat(32);
const installedIdentity = (lfSource = DEFAULT_ST, id = INSTALLED_ID) => programIdentity(lfSource, id);
const accepted = () => ({ ok: true, status: 202, json: async () => ({ accepted: true }) });

class Element extends EventTarget {
  constructor(tag, htmlWrites) {
    super();
    this.tag = tag;
    this.htmlWrites = htmlWrites;
    this.children = [];
    this.attributes = {};
    this.ownText = this.value = "";
    this.disabled = this.checked = this.hidden = false;
    this.style = {};
    this.dataset = {};
  }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.ownText = ""; this.children = children; }
  set textContent(value) { this.ownText = String(value); this.children = []; }
  get textContent() { return this.ownText + this.children.map((node) => node.textContent).join(""); }
  set innerHTML(value) { this.htmlWrites.push(value); }
  setAttribute(name, value) { this.attributes[name] = value; }
  click() { if (!this.disabled) this.dispatchEvent(new Event("click")); }
  get text() { return [this.ownText, ...this.children.map((node) => node.text)].join("\n"); }
}

function fixture({ mounted = true, ready = true, jsonGets = false, modelAbort = false, beforeMount = () => {} } = {}) {
  const htmlWrites = [];
  const root = new Element("section", htmlWrites);
  const document = Object.assign(new EventTarget(), {
    getElementById: (id) => mounted && id === "live-control" ? root : null,
    createElement: (tag) => new Element(tag, htmlWrites),
    readyState: ready ? "complete" : "loading",
  });
  let now = EPOCH * 1000;
  let monotonic = 0;
  let timeoutId = 0;
  const timeouts = new Map();
  const f = {
    root, document, htmlWrites, calls: [], timers: [], timeoutDelays: [], confirmations: [],
    approve: () => false,
    state: {
      access: LEAD,
      // Prüfstandsprofil aus live_wire.py (_MASTER = 0, _IDS); nur synthetischer Status.
      stations: [{ address: 2, ident: 0x0017 }, { address: 3, ident: 0x0015 }],
      installed: installedIdentity(),
      scanned_at: EPOCH,
      ticket: "status-version",
      busy: "idle",
      enabled: true,
      locked: false,
      message: "Stationsscan abgeschlossen.",
      scan_error: null,
    },
    snapshot: (path) => path.startsWith("/api/live/wait?") ? { ...f.state, wait_ms: 0 } : f.state,
    get: (path) => {
      if (!jsonGets) return { ok: true, json: async () => f.snapshot(path) };
      const body = JSON.stringify(f.snapshot(path));
      return { ok: true, json: async () => JSON.parse(body) };
    },
    post: (path) => path === "/api/live/stop" ? { ok: true, status: 204 } : accepted(),
    tick: async (ms = 2000) => {
      f.advance(ms);
      f.runTimeouts();
      f.timers.forEach((timer) => timer());
      await flush();
    },
    advance: (ms) => { now += ms; monotonic += ms; },
    // Modellzeit: explizite Timer-Aufrufe, getrennt vom Poll und ohne Browser-Clamping.
    // Ein vom Callback neu geplanter Timer läuft frühestens beim nächsten Aufruf.
    runTimeouts(early = 0) {
      for (const id of [...timeouts.keys()]) {
        const timer = timeouts.get(id);
        if (!timer || timer.at > monotonic + early) continue;
        timeouts.delete(id);
        timer.callback();
      }
    },
    shiftWallClock: (ms) => { now += ms; },
  };
  const digests = [];
  f.finishDigests = async () => { await flush(); await Promise.allSettled(digests); await flush(); };
  const window = f.window = Object.assign(new EventTarget(), {
    confirm: (message) => { f.confirmations.push(message); return f.approve(); },
    crypto: { subtle: { digest(algorithm, bytes) {
      const promise = webcrypto.subtle.digest(algorithm, bytes);
      digests.push(promise);
      return promise;
    } } },
  });
  function setModelTimeout(callback, ms) {
    const id = ++timeoutId;
    f.timeoutDelays.push(ms);
    timeouts.set(id, { at: monotonic + ms, callback });
    return id;
  }
  const clockSignal = { timeout(ms) {
    const controller = new AbortController();
    setModelTimeout(() => controller.abort(new DOMException("Modellfrist abgelaufen", "TimeoutError")), ms);
    return controller.signal;
  } };
  beforeMount(f);
  runInNewContext(source, {
    document, window, AbortController, AbortSignal: modelAbort ? clockSignal : AbortSignal, DOMException, TextEncoder,
    Date: class extends Date { static now() { return now; } },
    performance: { now: () => monotonic },
    setInterval(callback, ms) { assert.ok(ms > 0); f.timers.push(callback); },
    setTimeout: setModelTimeout,
    clearTimeout(id) { timeouts.delete(id); },
    async fetch(path, options) {
      f.calls.push({ path, ...options });
      const reply = options.method === "GET" ? f.get(path) : f.post(path, options);
      const signal = options.signal;
      if (!modelAbort || !signal) return reply;
      if (signal.aborted) throw signal.reason;
      let abort;
      try {
        return await Promise.race([reply, new Promise((_, reject) => {
          abort = () => reject(signal.reason);
          signal.addEventListener("abort", abort, { once: true });
        })]);
      } finally {
        signal.removeEventListener("abort", abort);
      }
    },
  });
  if (!ready) {
    assert.equal(f.calls.length, 0);
    document.dispatchEvent(new Event("DOMContentLoaded"));
  }
  const [start, stop, reset] = root.children.filter((node) => node.tag === "button");
  const stopResult = reset && root.children[root.children.indexOf(reset) + 2];
  return Object.assign(f, { start, stop, reset, stopResult, posts: () => f.calls.filter((call) => call.method === "POST") });
}

test("optional; beim Laden nur GET, mit Datum, Scan-Alter und Ident/Typ", async () => {
  const absent = fixture({ mounted: false });
  assert.equal(absent.calls.length, 0);
  assert.equal(absent.timers.length, 0);
  const f = fixture({ ready: false });
  assert.equal(f.start.disabled, true);
  await flush();
  assert.equal(f.start.disabled, true); // Ein bestätigter GET ersetzt keine Prüfstandbestätigung.
  confirmBench(f);
  assert.equal(f.start.disabled, false);
  assert.deepEqual(f.calls.map(({ path, method }) => [method, path]), [["GET", "/api/live"]]);
  assert.match(f.root.text, /Reale Hardware \(kein Simulator\)/);
  assert.match(f.root.text, /S2\.Q0 → Eingang S3\.I1/);
  assert.ok(f.root.text.includes("Letzter Scan: " + new Date(EPOCH * 1000).toLocaleString("de-DE") + " · Aktuell"));
  assert.match(f.root.text, /Adresse 2: Ident 0x0017 · ET 200L/);
  assert.match(f.root.text, /Adresse 3: Ident 0x0015 · ET 200L/);
  const unknown = fixture({ beforeMount(f) { f.state.stations[1].ident = 0xabcd; } });
  await flush();
  assert.match(unknown.root.text, /Adresse 3: Ident 0xABCD · Unbekannter Typ/);
  f.window.dispatchEvent(new Event("pagehide"));
  assert.equal(f.start.disabled, true);
  f.window.dispatchEvent(Object.assign(new Event("pageshow"), { persisted: true }));
  await flush();
  confirmBench(f);
  assert.equal(f.start.disabled, false);
  assert.equal(f.posts().length, 0);
});

test("Hardware-Editor überträgt nur den explizit bestätigten ST-Schnappschuss", async () => {
  const f = fixture();
  await flush();
  const editor = f.root.children.flatMap(n => n.children).find(n => n.tag === "textarea");
  const run = f.root.children.find(n => n.textContent.startsWith("Programm auf Hardware starten"));
  const file = f.root.children.flatMap(n => n.children).find(n => n.type === "file");
  file.files = [{size:100, text:async () => JSON.stringify({version:1, addresses:[5], program:"S5.Q0 := S5.I0;"})}];
  f.approve = () => true;
  file.dispatchEvent(new Event("change"));
  await flush();
  assert.equal(editor.value, "S5.Q0 := S5.I0;");
  assert.equal(f.posts().length, 0);
  f.approve = () => false;
  editor.value = "S2.Q0 := NOT S3.I0;";
  editor.dispatchEvent(new Event("input"));
  f.state.installed = installedIdentity(editor.value);
  await f.tick();
  await f.finishDigests();
  confirmBench(f);
  assert.equal(run.disabled, false);
  run.click(); // Abbrechen
  assert.equal(f.posts().length, 0);
  f.approve = () => true;
  run.click();
  await flush();
  assert.equal(f.posts().length, 1);
  assert.equal(f.posts()[0].path, "/api/live/program");
  assert.deepEqual(JSON.parse(f.posts()[0].body), {
    installed_id: INSTALLED_ID, source: editor.value, ticket: "status-version", confirmed: true,
  });
});

function importControls(f) {
  const { children } = f.root;
  const importIndex = children.findIndex((node) => node.children.some((child) => child.type === "file"));
  const file = children[importIndex].children[0];
  const editor = children.flatMap((node) => node.children).find((node) => node.tag === "textarea");
  const writes = [];
  f.window.localStorage = { setItem: (key, value) => writes.push([key, value]) };
  return {
    editor, result: children[importIndex + 1], writes,
    select() {
      let resolve, reject;
      const reading = new Promise((ok, fail) => { resolve = ok; reject = fail; });
      file.files = [{ size: 100, text: () => reading }];
      file.dispatchEvent(new Event("change"));
      return { finish: (program) => resolve(JSON.stringify({ version: 1, addresses: [5], program })), reject };
    },
  };
}

for (const [outcome, finishA] of [
  ["gültig", (a) => a.finish("S5.Q0 := FALSE;")],
  ["Lesefehler", (a) => a.reject(new Error("Datei nicht lesbar"))],
]) {
  test(`Verspäteter Import A (${outcome}) lässt bestätigten Import B und seine Meldung unverändert`, async () => {
    const f = fixture();
    await flush();
    const { editor, result, select, writes } = importControls(f);
    f.approve = () => true;
    const a = select();
    const b = select();
    const programB = "S5.Q0 := TRUE;";
    b.finish(programB);
    await flush();
    assert.equal(editor.value, programB);
    assert.equal(f.confirmations.length, 1);
    const messageB = result.textContent;
    assert.match(messageB, /^Nur Entwurf geladen\./);

    finishA(a);
    await flush();
    assert.equal(editor.value, programB);
    assert.equal(result.textContent, messageB);
    assert.equal(f.confirmations.length, 1);
    assert.deepEqual(writes, [["sentinel.live.st", programB]]);
    assert.deepEqual(f.calls.map(({ method, path }) => [method, path]), [["GET", "/api/live"]]);
  });
}

test("Verzögerte Live-Status-GETs rund um den bestätigten Import lassen den Entwurf unverändert", async () => {
  const f = fixture();
  await flush();
  const { editor, result, select, writes } = importControls(f);
  const replies = [];
  f.get = () => new Promise((resolve) => {
    replies.push((message) => resolve({ ok: true, json: async () => ({ ...f.state, message }) }));
  });
  f.approve = () => true;
  await f.tick();
  assert.equal(replies.length, 1);

  const program = "S5.Q0 := TRUE;";
  select().finish(program);
  await flush();
  assert.equal(f.confirmations.length, 1);
  const importMessage = result.textContent;
  assert.match(importMessage, /^Nur Entwurf geladen\./);
  const assertImportUnchanged = () => {
    assert.equal(editor.value, program);
    assert.deepEqual(writes, [["sentinel.live.st", program]]);
    assert.equal(result.textContent, importMessage);
    assert.equal(f.posts().length, 0);
  };
  assertImportUnchanged();

  await f.tick();
  assert.equal(replies.length, 1); // Kein zweiter Poll, solange der erste GET offen ist.
  replies[0]("Verspäteter Status von vor dem Import");
  await flush();
  assert.match(f.root.text, /Verspäteter Status von vor dem Import/);
  assertImportUnchanged();

  await f.tick();
  assert.equal(replies.length, 2);
  replies[1]("Neuer Status nach dem Import");
  await flush();
  assert.match(f.root.text, /Neuer Status nach dem Import/);
  assertImportUnchanged();
  assert.deepEqual(f.calls.map(({ method, path }) => [method, path]), Array.from(
    { length: 3 }, () => ["GET", "/api/live"],
  ));
});

test("Manuelle Bearbeitung während des Dateilesens verwirft den ausstehenden Import", async () => {
  const f = fixture();
  await flush();
  const { editor, result, select, writes } = importControls(f);
  f.approve = () => true;
  const pending = select();
  const manual = "S2.Q0 := NOT S3.I0;";
  editor.value = manual;
  editor.dispatchEvent(new Event("input"));
  pending.finish("S5.Q0 := TRUE;");
  await flush();
  assert.equal(editor.value, manual);
  assert.equal(result.textContent, "");
  assert.equal(f.confirmations.length, 0);
  assert.deepEqual(writes, [["sentinel.live.st", manual]]);
  assert.deepEqual(f.calls.map(({ method, path }) => [method, path]), [["GET", "/api/live"]]);
});

test("RUN: Änderungsabfrage zeigt Rückmeldewechsel und getrennte Buszeitpunkte", async () => {
  const f = fixture();
  await flush();
  f.state = {...f.state, busy:"program", enabled:false, cycle_ms:42.5, peak_ms:55, edge_revision:3, edges:[]};
  await f.tick();
  const before = f.calls.length;
  f.state.edges = [[80,1,1,0,0,80,100],[122,1,1,1,0,122,142],[164,0,0,1,0,164,184]];
  await f.tick(50);
  assert.equal(f.calls.length, before+1);
  assert.match(f.root.text, /42.5 ms/);
  assert.equal(f.calls.at(-1).path,"/api/live/wait?after=3");
  assert.match(f.root.text, /\+80 ms.*Kontakt=0.*Busquittung \+100 ms\n\+122 ms.*Kontakt=1.*\n\+164 ms/);
  assert.equal(f.posts().length,0);
});

test("pollt weiter und sperrt den Start ohne frischen, fehlerfreien und freigegebenen Leerlauf", async () => {
  const f = fixture();
  await flush();
  for (const [changes, text] of [
    [{ busy: "scan" }, /Stationsscan läuft/],
    [{ busy: "program" }, /Hardware-Programmbetrieb belegt/],
    [{ enabled: false }, /nicht freigegeben/],
    [{ scanned_at: null }, /Kein Scan vorhanden/],
    [{ scanned_at: EPOCH - 61 }, /Veraltet \(stale\)/],
    [{ scan_error: "<b>Busfehler</b>" }, /Scanfehler: <b>Busfehler<\/b>/],
    [{ stations: null }, /Live-Status nicht verfügbar/],
  ]) {
    const healthy = f.state;
    f.state = { ...healthy, ...changes };
    await f.tick();
    assert.match(f.root.text, text);
    assert.equal(f.start.disabled, true);
    f.state = healthy;
  }
  await f.tick();
  confirmBench(f);
  assert.equal(f.start.disabled, false);
  f.get = () => Promise.reject(new Error("offline"));
  await f.tick();
  assert.equal(f.start.disabled, true);
  assert.match(f.root.text, /Veraltet \(stale\)/);
  assert.equal(f.posts().length, 0);
});

test("Tab schließen bei RUN sendet kein STOP; nach Wiederöffnen bleibt STOP verfügbar", async () => {
  const f = fixture();
  f.state = { ...f.state, busy: "program", enabled:false };
  await flush();
  f.window.dispatchEvent(new Event("pagehide"));
  f.window.dispatchEvent(Object.assign(new Event("pageshow"), {persisted:true}));
  await flush();
  assert.equal(f.start.disabled,true);
  assert.equal(f.posts().length,0);
  assert.match(f.root.text, /Hardware-Programmbetrieb belegt/);
  assert.doesNotMatch(f.root.text, /Hardwareprogramm läuft/);
  f.stop.click();
  await flush();
  assert.equal(f.posts()[0].path,"/api/live/stop");
});

test("Langsame Bestätigung prüft das Ticket erneut und sendet bei Änderung keinen Impuls", async () => {
  const f = fixture({ jsonGets: true });
  await f.finishDigests();
  confirmBench(f);
  const refreshed = deferredGet(f);
  const before = f.calls.length;
  f.approve = () => { f.advance(7000); f.state.ticket = "neu"; return true; };
  f.start.click();
  assert.equal(f.posts().length, 0);
  await flush();
  assert.equal(refreshed.replies.length, 1);
  assert.deepEqual(f.calls.slice(before).map(({ method, path }) => [method, path]), [["GET", "/api/live"]]);
  assert.doesNotMatch(f.root.text, /Freigabe(?: oder ST-Entwurf)? inzwischen geändert/);
  refreshed.restore();
  refreshed.replies[0]();
  await flush();
  assert.equal(f.posts().length, 0);
  assert.match(f.root.text, /Freigabe(?: oder ST-Entwurf)? inzwischen geändert/);
});

test("Abweichende Browseruhr und langsame Bestätigung bei unverändertem Ticket", async () => {
  const f = fixture();
  await flush();
  f.advance(86400000);
  f.get = () => ({ok:true, headers:{get:()=>new Date(EPOCH * 1000).toUTCString()}, json:async()=>f.state});
  await f.tick();
  confirmBench(f);
  assert.equal(f.start.disabled, false);
  f.approve = () => { f.advance(7000); return true; };
  f.start.click();
  await flush();
  assert.equal(f.posts().length, 1);
});

test("Stopp ist eine getrennte Anforderung ohne Token, auch bei verlorener Pulse-Antwort", async () => {
  const f = fixture();
  await flush();
  f.approve = () => true;
  f.post = () => {
    f.state = { ...f.state, busy: "program" };
    return Promise.reject(new Error("Antwort verloren"));
  };
  confirmBench(f);
  f.start.click();
  await flush();
  assert.equal(f.posts().length, 1);
  assert.equal(f.start.disabled, true);
  assert.match(f.root.text, /Programm kann trotzdem laufen/);
  f.post = () => ({ ok: true });
  f.stop.click();
  f.stop.click();
  await flush();
  const stop = f.posts()[1];
  assert.equal(f.posts().length, 2);
  assert.equal(f.confirmations.length, 1);
  assert.equal(stop.path, "/api/live/stop");
  assert.equal(stop.credentials, "omit");
  assert.deepEqual(Object.keys(stop.headers), ["Content-Type"]);
  assert.equal(stop.body, "{}");
  assert.match(f.root.text, /keine physische Abschaltung/);
});

const STOP_GENERIC = "Stoppanforderung beantwortet. Das bestätigt keine physische Abschaltung.";
const STOP_RESET_DECIDED = "Stoppanforderung beantwortet. Reset bereits entschieden. Das bestätigt keine physische Abschaltung.";
const stopReply = (body) => ({ ok: true, status: 200, json: async () => body });
const stopAccepted = (reset_already_decided) => ({
  ok: true, status: 202, json: async () => ({ reset_already_decided }),
});

test("STOP zeigt die Reset-Entscheidung aus seiner Antwort auch nach weiteren Statusabfragen", async () => {
  const f = fixture();
  Object.assign(f.state, { locked: true, enabled: false });
  await flush();
  f.post = () => stopAccepted(true);
  f.stop.click();
  await flush();
  assert.equal(f.stopResult.textContent, STOP_RESET_DECIDED);
  assert.equal(f.start.disabled, true);

  f.state.message = "Neuer Status nach STOP";
  f.state.reset_already_decided = false;
  await f.tick();
  assert.match(f.root.text, /Neuer Status nach STOP/);
  assert.equal(f.stopResult.textContent, STOP_RESET_DECIDED);
  assert.equal(f.start.disabled, true);
  assert.equal(f.confirmations.length, 0);
  assert.deepEqual(f.calls.map(({ method, path }) => [method, path]), [
    ["GET", "/api/live"], ["POST", "/api/live/stop"], ["GET", "/api/live"], ["GET", "/api/live"],
  ]);
});

test("STOP wertet weder Statusfeld noch fehlende, ungültige oder nicht boolesche Antwortfelder als Reset-Entscheidung", async () => {
  for (const [label, post, expected = STOP_GENERIC] of [
    ["204", () => ({ ok: true, status: 204 })],
    ["fehlendes Feld", () => stopReply({})],
    ["false", () => stopReply({ reset_already_decided: false })],
    ["String", () => stopReply({ reset_already_decided: "true" })],
    ["Zahl", () => stopReply({ reset_already_decided: 1 })],
    ["null", () => stopReply(null)],
    ["ungültiges JSON", () => ({ ok: true, status: 200, json: async () => { throw new SyntaxError(); } })],
    ["HTTP-Fehler", () => ({ ...stopReply({ reset_already_decided: true }), ok: false, status: 500 }),
      "Stoppanforderung nicht bestätigt. Live-Status prüfen."],
  ]) {
    const f = fixture();
    f.state.reset_already_decided = true;
    await flush();
    f.post = post;
    f.stop.click();
    await flush();
    assert.equal(f.stopResult.textContent, expected, label);
    assert.deepEqual(f.calls.map(({ method, path }) => [method, path]), [
      ["GET", "/api/live"], ["POST", "/api/live/stop"], ["GET", "/api/live"],
    ], label);
  }
});

for (const ok of [true, false]) {
  test(`Verspätete Reset-Antwort (${ok ? "Erfolg" : "Fehler"}) löst keinen Statusabruf aus und überschreibt das STOP-Ergebnis nicht`, async () => {
    const f = fixture();
    Object.assign(f.state, { locked: true, can_reset: true, enabled: false });
    f.approve = () => true;
    await flush();
    let finishReset;
    f.post = (path) => path === "/api/live/reset"
      ? new Promise((resolve) => { finishReset = resolve; })
      : stopAccepted(true);
    f.reset.click();
    await flush();
    assert.deepEqual(f.posts().map((call) => call.path), ["/api/live/reset"]);
    f.stop.click();
    await flush();
    assert.equal(f.stopResult.textContent, STOP_RESET_DECIDED);
    assert.deepEqual(f.calls.map(({ method, path }) => [method, path]), [
      ["GET", "/api/live"], ["GET", "/api/live"], ["POST", "/api/live/reset"],
      ["POST", "/api/live/stop"], ["GET", "/api/live"],
    ]);
    const callsAfterStop = f.calls.length;
    finishReset(ok ? accepted() : { ok: false, status: 409 });
    await flush();
    assert.equal(f.calls.length, callsAfterStop);
    assert.equal(f.stopResult.textContent, STOP_RESET_DECIDED);
    assert.equal(f.start.disabled, true);
  });
}

const TEXT_MATCH = /ST-Text stimmt mit dem quittierten Programmstand der letzten bestätigten Abfrage überein/;
const TEXT_DIFFERS = /ST-Text weicht vom quittierten Programmstand der letzten bestätigten Abfrage ab/;
const NOT_COMPARABLE = /ST-Text nicht vergleichbar/;

function programIdentity(lfSource, id = "a".repeat(32)) {
  return { id, sha256: createHash("sha256").update("sentinel-bench-st-v1\n" + lfSource, "utf8").digest("hex") };
}

function programStatus(changes = {}) {
  const current = programIdentity(DEFAULT_ST);
  return {
    phase: "running", candidate: null, current, last: current,
    age_ms: 25.5, cycles: 1, min_ms: null, mean_ms: null, max_ms: null, ...changes,
  };
}

function programState(f, status = programStatus()) {
  f.state = { ...f.state, busy: "program", enabled: false, locked: false, edge_revision: 7, edges: [], program_status: status };
}

function assertNotComparable(f) {
  assert.match(f.root.text, NOT_COMPARABLE);
  assert.doesNotMatch(f.root.text, TEXT_MATCH);
  assert.doesNotMatch(f.root.text, TEXT_DIFFERS);
}

function deferredGet(f) {
  const previous = f.get;
  const replies = [];
  f.get = (path) => {
    const snapshot = JSON.parse(JSON.stringify(f.snapshot(path)));
    return new Promise((resolve) => replies.push((reply = snapshot) => {
      const body = JSON.stringify(reply);
      resolve({ ok: true, json: async () => JSON.parse(body) });
    }));
  };
  return { replies, restore: () => { f.get = previous; } };
}

test("Vergleicht erst nach frischer Quittung und zeigt Laufstatistik auch ohne E/A-Flanke", async () => {
  const f = fixture();
  await flush();
  programState(f, programStatus({ phase: "checking", candidate: programIdentity(DEFAULT_ST), current: null, last: null, age_ms: null, cycles: 0 }));
  await f.tick();
  assert.match(f.root.text, /Programm wird geprüft; noch kein Zyklus quittiert/);
  assert.doesNotMatch(f.root.text, /Hardwareprogramm läuft/);
  assertNotComparable(f);

  programState(f);
  await f.tick(50);
  await f.finishDigests();
  assert.match(f.root.text, TEXT_MATCH);
  assert.match(f.root.text, /Stand der letzten bestätigten Abfrage: Programmzyklus quittiert.*25,5 ms/);
  assert.match(f.root.text, /Quittierte Programmzyklen: 1/);
  assert.doesNotMatch(f.root.text, /Zyklusintervalle:/);

  programState(f, programStatus({ cycles: 4, min_ms: 35, mean_ms: 42.5, max_ms: 50 }));
  await f.tick(50);
  assert.match(f.root.text, TEXT_MATCH);
  assert.match(f.root.text, /Quittierte Programmzyklen: 4 · Zyklusintervalle: Minimum 35 ms · Mittel 42,5 ms · Maximum 50 ms/);
  assert.deepEqual(f.calls.map(({ method, path }) => [method, path]), [
    ["GET", "/api/live"], ["GET", "/api/live"], ["GET", "/api/live/wait?after=7"], ["GET", "/api/live/wait?after=7"],
  ]);
});

test("Lokaler SHA-256 verwendet UTF-8 und nur LF-Normalisierung; Editieren sendet nichts", async () => {
  const f = fixture();
  await flush();
  const { editor } = importControls(f);
  const editText = (text) => { editor.value = text; editor.dispatchEvent(new Event("input")); };
  editText("(* Café *)\r\nS2.Q0 :=\r S3.I0; ");
  const current = programIdentity("(* Café *)\nS2.Q0 :=\n S3.I0; ");
  programState(f, programStatus({ current, last: current }));
  await f.tick();
  await f.finishDigests();
  assert.match(f.root.text, TEXT_MATCH);
  const before = f.calls.length;
  editText(editor.value.trimEnd());
  assert.doesNotMatch(f.root.text, TEXT_MATCH);
  await f.finishDigests();
  assert.match(f.root.text, TEXT_DIFFERS);
  editText("(* Cafe\u0301 *)\nS2.Q0 :=\n S3.I0; ");
  await f.finishDigests();
  assert.match(f.root.text, TEXT_DIFFERS);
  editText("\uD800");
  await flush();
  assertNotComparable(f);
  assert.equal(f.calls.length, before);
});

test("STOP, Fehler, historischer, unbekannter oder zu alter Status erlauben keinen Vergleich", async () => {
  const f = fixture();
  await flush();
  programState(f);
  await f.tick();
  await f.finishDigests();
  assert.match(f.root.text, TEXT_MATCH);
  const historical = programIdentity(DEFAULT_ST);
  for (const [status, changes] of [
    [programStatus({ phase: "stopping" })],
    [programStatus({ phase: "idle", current: null, last: historical, age_ms: null }), { busy: "idle", enabled: true }],
    [programStatus({ phase: "stale", last: historical })],
    [programStatus({ phase: "checking", candidate: historical, current: null, last: historical })],
    [programStatus({ age_ms: 350 })],
    [programStatus({ age_ms: null })],
    [programStatus({ cycles: 0 })],
    [programStatus({ cycles: 2 })],
    [programStatus({ min_ms: 35, mean_ms: 42, max_ms: 50 })],
    [programStatus({ candidate: historical })],
    [programStatus({ candidate: undefined })],
    [programStatus({ current: null, last: historical })],
    [programStatus({ last: null })],
    [programStatus({ last: { ...historical, id: "b".repeat(32) } })],
    [programStatus({ last: { ...historical, sha256: "b".repeat(64) } })],
    [programStatus({ phase: "unknown" })],
    [programStatus({ current: { ...historical, sha256: "A".repeat(64) } })],
    [null],
    [programStatus(), { scan_error: "Busfehler" }],
    [programStatus(), { enabled: true }],
    [programStatus(), { locked: true }],
    [programStatus(), { locked: 0 }],
    [programStatus(), { locked: undefined }],
    [programStatus({ last: undefined })],
  ]) {
    programState(f, status);
    f.state = { ...f.state, scan_error: null, ...changes };
    if (f.state.locked === undefined) delete f.state.locked;
    if (status && status.last === undefined) delete status.last;
    await f.tick();
    assertNotComparable(f);
    if (f.state.busy === "idle") confirmBench(f);
    assert.equal(f.start.disabled, f.state.busy !== "idle");
    assert.equal(f.stop.disabled, false);
  }
  delete f.state.program_status;
  await f.tick();
  assertNotComparable(f);
  assert.equal(f.posts().length, 0);
});

test("Normaler Longpoll ist brauchbar; ausbleibende und verspätete Antworten entwerten die Anzeige", async () => {
  const f = fixture();
  await flush();
  programState(f);
  await f.tick();
  await f.finishDigests();
  assert.match(f.root.text, TEXT_MATCH);
  const { replies, restore } = deferredGet(f);
  await f.tick(50);
  assert.equal(f.calls.at(-1).path, "/api/live/wait?after=7");
  await f.tick(800);
  replies[0]({ ...f.state, wait_ms: 800, program_status: programStatus({ age_ms: 26 }) });
  await flush();
  assert.match(f.root.text, TEXT_MATCH);
  assert.match(f.root.text, /Quittungsalter bei Abfrage: 26 ms/);

  await f.tick(50);
  await f.tick(1450); // 1500 ms seit Antwort, obwohl der nächste Poll noch läuft.
  assertNotComparable(f);
  assert.match(f.root.text, /Kein frischer Programmstatus/);
  assert.equal(replies.length, 2);
  await f.tick(50); // Auch die Laufzeit des neuen Polls erreicht nun 1500 ms.
  f.shiftWallClock(-1000); // Die Korrektur darf die verspätete Antwort nicht wieder gültig machen.
  replies[1]();
  await flush();
  assertNotComparable(f);
  assert.match(f.root.text, /Kein frischer Programmstatus/);
  f.shiftWallClock(1000);
  restore();
  await f.tick(50);
  assert.match(f.root.text, TEXT_MATCH);
  f.get = () => Promise.reject(new Error("offline"));
  await f.tick(50);
  assertNotComparable(f);
  assert.equal(f.posts().length, 0);
});

for (const [label, longPoll, waited, delivery, waitField, comparable] of [
  ["Direktes GET mit 400 ms Verzögerung", false, 0, 400, {}, false],
  ["Direktes GET ignoriert auch plausibel aussehendes wait_ms", false, 0, 400, { wait_ms: 400 }, false],
  ["Longpoll mit 800 ms Wartezeit und 400 ms Verzögerung", true, 800, 400, { wait_ms: 800 }, false],
  ["Longpoll knapp unter der Altersgrenze", true, 800, 324, { wait_ms: 800 }, true],
  ["Longpoll genau an der Altersgrenze", true, 800, 325, { wait_ms: 800 }, false],
  ["Longpoll ohne wait_ms", true, 400, 0, {}, false],
  ["Longpoll ignoriert wait_ms in program_status", true, 400, 0, { program_status: programStatus({ wait_ms: 400 }) }, false],
  ["Longpoll mit wait_ms über der gemessenen Anfragedauer", true, 400, 0, { wait_ms: 800 }, false],
  ["Longpoll mit wait_ms über 800 ms", true, 800, 100, { wait_ms: 801 }, false],
  ["Longpoll mit wait_ms als Text", true, 800, 0, { wait_ms: "800" }, false],
  ["Longpoll mit nicht ganzzahligem wait_ms", true, 800, 0, { wait_ms: 799.5 }, false],
]) {
  test(label, async () => {
    const f = fixture();
    await flush();
    programState(f, programStatus({ age_ms: 25 }));
    if (longPoll) await f.tick(); // Erst die Edge-Revision per direktem GET erhalten.
    const { replies } = deferredGet(f);
    await f.tick(longPoll ? 50 : 2000);
    assert.equal(f.calls.at(-1).path, longPoll ? "/api/live/wait?after=7" : "/api/live");
    assert.equal(replies.length, 1);
    f.advance(waited);
    const snapshot = { ...f.state, ...waitField };
    f.advance(delivery);
    replies[0](snapshot);
    await f.finishDigests();
    if (comparable) assert.match(f.root.text, TEXT_MATCH);
    else {
      assertNotComparable(f);
      assert.match(f.root.text, /Stand der letzten bestätigten Abfrage: Keine frische Zyklusquittung/);
    }
  });
}

test("Tabwechsel und lokale STOP-Anforderung entwerten ausstehende Polls für den Vergleich", async () => {
  const f = fixture();
  await flush();
  programState(f);
  await f.tick();
  await f.finishDigests();
  assert.match(f.root.text, TEXT_MATCH);
  const { replies, restore } = deferredGet(f);
  await f.tick(50);
  const before = f.calls.length;
  f.document.hidden = true;
  f.document.dispatchEvent(new Event("visibilitychange"));
  assertNotComparable(f);
  f.document.hidden = false;
  f.document.dispatchEvent(new Event("visibilitychange"));
  assertNotComparable(f);
  assert.equal(f.calls.length, before);
  replies[0]();
  await flush();
  assertNotComparable(f);
  restore();
  await f.tick(50);
  assert.match(f.root.text, TEXT_MATCH);

  const waiting = deferredGet(f);
  await f.tick(50);
  let confirmStop;
  f.post = () => new Promise((resolve) => { confirmStop = resolve; });
  f.stop.click();
  assertNotComparable(f);
  assert.equal(f.posts().length, 1);
  waiting.replies[0]();
  await flush();
  assertNotComparable(f);
  waiting.restore();
  programState(f, programStatus({ phase: "stopping" }));
  confirmStop({ ok: true });
  await flush();
  assertNotComparable(f);
  assert.equal(f.stop.disabled, false);
});

test("Überholte Digests aus Eingabe oder Import überschreiben weder neuen Entwurf noch neueren Poll", async () => {
  // Dieser Ablauf prüft nur den quittierten Lauf, ohne parallelen Dienststandvergleich.
  const f = fixture({ beforeMount(f) { f.state.installed = null; } });
  await flush();
  const { editor, select } = importControls(f);
  const pending = [];
  f.window.crypto = { subtle: { digest(algorithm, bytes) {
    const computing = webcrypto.subtle.digest(algorithm, bytes);
    return new Promise((resolve) => pending.push(async () => { resolve(await computing); await flush(); }));
  } } };
  programState(f);
  await f.tick();
  editor.value = "S2.Q0 := FALSE;";
  editor.dispatchEvent(new Event("input"));
  const imported = "S2.Q0 := TRUE;";
  f.approve = () => true;
  select().finish(imported);
  await flush();
  assert.equal(editor.value, imported);
  assert.equal(pending.length, 3);

  const current = programIdentity(imported, "b".repeat(32));
  programState(f, programStatus({ current, last: current }));
  await f.tick(50);
  await pending[0](); // Alter, ehemals passender ST-Text.
  assert.doesNotMatch(f.root.text, TEXT_MATCH);
  assert.match(f.root.text, /ST-Textvergleich wird lokal berechnet/);
  await pending[2]();
  assert.match(f.root.text, TEXT_MATCH);
  await pending[1]();
  assert.match(f.root.text, TEXT_MATCH);
  assert.equal(editor.value, imported);

  editor.value = imported + " ";
  editor.dispatchEvent(new Event("input"));
  assert.doesNotMatch(f.root.text, TEXT_MATCH);
  f.advance(1500); // Ablauf ohne Timer; auch Digest-Abschluss prüft die Frische.
  await pending[3]();
  assertNotComparable(f);
  assert.equal(f.posts().length, 0);
});

test("Fehlende oder ablehnende WebCrypto-Unterstützung beeinflusst Start und STOP nicht", async () => {
  for (const crypto of [undefined, { subtle: { digest: async () => { throw new Error("nicht verfügbar"); } } }]) {
    const f = fixture();
    f.window.crypto = crypto;
    await flush();
    confirmBench(f);
    assert.equal(f.start.disabled, false);
    programState(f);
    await f.tick();
    assertNotComparable(f);
    assert.match(f.root.text, /Programmzyklus quittiert/);
    assert.equal(f.stop.disabled, false);
    f.stop.click();
    await flush();
    assert.equal(f.posts().length, 1);
    assert.equal(f.posts()[0].path, "/api/live/stop");
  }
});

const FEEDBACK_AGREES = "Stimmt überein";
const FEEDBACK_DIFFERS = "Abweichung – Nachführung ausstehend";
const FEEDBACK_MISSING = "Rückmeldung fehlt.";
const FEEDBACK_STALE = "Rückmeldung veraltet.";
const FEEDBACK_NEUTRAL = "Rückmeldung nicht bestätigt.";

function feedbackState(f, { cycle = 1, ackAge = 25, age = 40, run = programIdentity(DEFAULT_ST),
  expected = false, actual = false, command = false, waiting = false, status = {} } = {}) {
  const intervals = cycle > 1 ? { min_ms: 35, mean_ms: 42, max_ms: 50 } : {};
  programState(f, programStatus({ current: run, last: run, age_ms: ackAge, cycles: cycle, ...intervals, ...status }));
  f.state.feedback_status = { run_id: run.id, cycle, age_ms: age, expected, actual, command, waiting };
}

function feedbackPanel(f) {
  const panel = f.root.children.find((node) => node.children.some((child) => child.tag === "h3"
    && /Soll\/Ist-Vergleich/.test(child.textContent)));
  assert.ok(panel, "eigenständiger aktueller Soll/Ist-Bereich");
  return panel;
}

function visibleFeedback(f) {
  return feedbackPanel(f).children.filter((node) => !node.hidden).map((node) => node.textContent).join("\n");
}

function assertFeedback(f, label) {
  const panel = feedbackPanel(f);
  const announcement = panel.children.find((node) => node.attributes.role === "status");
  assert.ok(announcement && !announcement.hidden);
  assert.equal(announcement.textContent, label);
  if (label !== FEEDBACK_AGREES && label !== FEEDBACK_DIFFERS) {
    assert.doesNotMatch(visibleFeedback(f), /Soll bei Abtastung:|Hilfskontakt \(Ist\):|busquittierter S2-Befehl|Warten vor Wiedereinschalten|sicher ausgeschaltet/i);
  }
}

function assertSample(f, { cycle, expected, actual, command, waiting = false }) {
  const bit = (on) => on ? "EIN" : "AUS";
  assertFeedback(f, expected === actual ? FEEDBACK_AGREES : FEEDBACK_DIFFERS);
  const text = visibleFeedback(f);
  assert.ok(text.includes(`Zyklus ${cycle}: S2.Q0 Soll bei Abtastung: ${bit(expected)} ↔ S3.I1 Hilfskontakt (Ist): ${bit(actual)}`));
  assert.ok(text.includes(`Danach gesendeter und busquittierter S2-Befehl (S2.Q0): ${bit(command)}`));
  assert.match(text, /Busquittung ist keine Kontaktbestätigung/);
  assert.match(text, /keine physische Verifikation/);
  assert.equal(text.includes("Warten vor Wiedereinschalten"), waiting);
}

test("Kontaktvergleich nutzt den Befehl bei S3-Abtastung, nicht den neuen Befehl oder die historische Flanke", async () => {
  const f = fixture();
  await flush();
  const edge = [80, 1, 1, 1, 0, 80, 100];
  const message = "Stationsscan abgeschlossen.";
  const history = () => {
    const node = f.root.children.find((child) => child.tag === "details");
    assert.equal(node.hidden, false);
    assert.match(node.children[0].textContent, /Historische E\/A-Wechsel/);
    assert.equal(node.children[1].textContent, "+80 ms   I0=1   I1 Kontakt=1   Q0 Soll=1   Auftrag +80 ms · Busquittung +100 ms");
    assert.ok(f.root.text.includes("Letzte Statusmeldung (historisch): " + message));
    assert.ok(!feedbackPanel(f).text.includes(message));
  };
  const samples = [
    { cycle: 1, expected: false, actual: false, command: true },
    { cycle: 2, expected: true, actual: false, command: true },
    { cycle: 3, expected: true, actual: true, command: false },
    { cycle: 4, expected: false, actual: false, command: false, waiting: true },
    { cycle: 5, expected: false, actual: false, command: true }, // Zweite offene Kontaktprobe gibt EIN frei.
    { cycle: 6, expected: true, actual: true, command: true },
    { cycle: 7, expected: true, actual: true, command: true },
  ];
  for (const sample of samples) {
    feedbackState(f, sample);
    f.state.edges = [edge]; // Gleiche Edge-Revision und gleiche historische Zeile in allen Antworten.
    await f.tick(sample.cycle === 1 ? 2000 : 50);
    assertSample(f, sample);
    history();
  }
  f.advance(309);
  f.runTimeouts();
  assertSample(f, samples.at(-1)); // Neuer Zyklus zählt trotz unveränderter Bits und Edge-Revision.
  f.advance(1);
  f.runTimeouts();
  assertFeedback(f, FEEDBACK_STALE);
  history();
  assert.equal(f.posts().length, 0);
});

test("Altersgrenze bezieht sich auf S3: 349,99 ms gültig, 350 ms veraltet trotz frischer S2-Quittung", async () => {
  for (const [age, label] of [[349.99, FEEDBACK_AGREES], [350, FEEDBACK_STALE]]) {
    const f = fixture();
    await flush();
    feedbackState(f, { ackAge: 12, age });
    await f.tick();
    assertFeedback(f, label);
    assert.match(f.root.text, /Programmzyklus quittiert \(Quittungsalter bei Abfrage: 12 ms\)/);
  }
});

test("Rendern derselben Probe prüft 349,99 und 350 ms auch ohne ausgeführten Ablauf-Timer", async () => {
  for (const [extra, label] of [[49.99, FEEDBACK_AGREES], [50, FEEDBACK_STALE]]) {
    const f = fixture();
    await flush();
    feedbackState(f, { age: 250 });
    await f.tick();
    assertFeedback(f, FEEDBACK_AGREES);
    const { replies } = deferredGet(f);
    await f.tick(50);
    assert.equal(f.calls.at(-1).path, "/api/live/wait?after=7");
    assert.equal(replies.length, 1);
    feedbackState(f, { age: 300, ackAge: 75 }); // Dieselbe Probe 50 ms später am Server.
    f.advance(extra); // Die GET-Antwort rendert, ohne dass der Modell-Timer ausgeführt wird.
    replies[0]({ ...f.state, wait_ms: 0 });
    await flush();
    assertFeedback(f, label);
  }
});

for (const [label, longPoll, delay, waitField, result] of [
  ["GET: 300 + 49 ms", false, 49, {}, FEEDBACK_AGREES],
  ["GET: 300 + 50 ms; wait_ms ignoriert", false, 50, { wait_ms: 50 }, FEEDBACK_STALE],
  ["Longpoll: 300 + 849 − 800 ms", true, 849, { wait_ms: 800 }, FEEDBACK_AGREES],
  ["Longpoll: 300 + 850 − 800 ms", true, 850, { wait_ms: 800 }, FEEDBACK_STALE],
  ["Longpoll ohne wait_ms", true, 100, {}, FEEDBACK_STALE],
  ["Longpoll mit zu großer Wartezeit", true, 100, { wait_ms: 101 }, FEEDBACK_STALE],
  ["Longpoll mit Wartezeit über 800 ms", true, 801, { wait_ms: 801 }, FEEDBACK_STALE],
  ["Longpoll mit negativer Wartezeit", true, 100, { wait_ms: -1 }, FEEDBACK_STALE],
  ["Longpoll mit nicht ganzzahliger Wartezeit", true, 100, { wait_ms: 99.5 }, FEEDBACK_STALE],
  ["Longpoll mit Wartezeit als String", true, 100, { wait_ms: "100" }, FEEDBACK_STALE],
]) {
  test(`S3-Alter bei Empfang: ${label}`, async () => {
    const f = fixture();
    await flush();
    if (longPoll) {
      feedbackState(f);
      await f.tick();
    }
    feedbackState(f, { cycle: 2, age: 300 });
    const { replies } = deferredGet(f);
    await f.tick(longPoll ? 50 : 2000);
    assert.equal(f.calls.at(-1).path, longPoll ? "/api/live/wait?after=7" : "/api/live");
    assert.equal(replies.length, 1);
    f.advance(delay);
    replies[0]({ ...f.state, ...waitField });
    await flush();
    assertFeedback(f, result);
  });
}

test("Eigenständiger Ablauf-Timer entwertet bei 350 ms auch mitten im unbeantworteten Longpoll", async () => {
  const f = fixture();
  await flush();
  feedbackState(f, { age: 100 });
  await f.tick();
  assertFeedback(f, FEEDBACK_AGREES);
  const { replies } = deferredGet(f);
  await f.tick(50);
  assert.equal(f.calls.at(-1).path, "/api/live/wait?after=7");
  assert.equal(replies.length, 1);
  const calls = f.calls.length;

  f.advance(199);
  f.runTimeouts();
  assertFeedback(f, FEEDBACK_AGREES);
  f.advance(1);
  f.runTimeouts(); // Kein f.tick(), kein GET-Abschluss, kein DOM-Ereignis.
  assertFeedback(f, FEEDBACK_STALE);
  assert.equal(f.calls.length, calls);
  assert.equal(f.stop.disabled, false);

  f.advance(600);
  feedbackState(f, { cycle: 2 });
  replies[0]({ ...f.state, wait_ms: 800 });
  await flush();
  assertFeedback(f, FEEDBACK_AGREES);
  assert.match(visibleFeedback(f), /Zyklus 2:/);
});

test("Ablauf-Timer fordert bei weniger als 1 ms Restzeit keine 1-ms-Mindestwartezeit an", async () => {
  const f = fixture();
  await flush();
  const before = f.timeoutDelays.length;
  feedbackState(f, { age: 349.5 });
  await f.tick();
  assertFeedback(f, FEEDBACK_AGREES);
  assert.ok(f.timeoutDelays.slice(before).some((delay) => delay >= 0 && delay < 1));
  const calls = f.calls.length;

  f.advance(0.25);
  f.runTimeouts(0.25); // Bewusst zu früher Callback: Die Modellzeit bleibt knapp vor der Grenze.
  assertFeedback(f, FEEDBACK_AGREES);
  f.advance(0.25);
  f.runTimeouts();
  assertFeedback(f, FEEDBACK_STALE);
  assert.equal(f.calls.length, calls);
});

test("Wiederholte GETs desselben Zyklus verlängern seine Frist nicht und beleben ihn nicht wieder", async () => {
  const f = fixture();
  await flush();
  feedbackState(f, { age: 150 });
  await f.tick();
  await f.tick(100); // Identisches, an sich noch plausibles Zahlenpaar: keine neue S3-Abtastung.
  assertFeedback(f, FEEDBACK_AGREES);
  f.advance(99);
  f.runTimeouts();
  assertFeedback(f, FEEDBACK_AGREES);
  f.advance(1);
  f.runTimeouts();
  assertFeedback(f, FEEDBACK_STALE);
  await f.tick(50);
  assertFeedback(f, FEEDBACK_STALE);

  feedbackState(f, { cycle: 2, age: 150 });
  await f.tick(50);
  assertFeedback(f, FEEDBACK_AGREES);
  assert.match(visibleFeedback(f), /Zyklus 2:/);
});

test("Rückschritt, Widerspruch und Rückkehr eines abgelösten Laufes liefern keine bestätigte Probe", async () => {
  const f = fixture();
  await flush();
  feedbackState(f, { cycle: 4 });
  await f.tick();
  assertFeedback(f, FEEDBACK_AGREES);
  for (const cycle of [3, 4]) {
    feedbackState(f, { cycle });
    await f.tick(50);
    assertFeedback(f, FEEDBACK_MISSING);
  }

  feedbackState(f, { cycle: 5 });
  await f.tick(50);
  assertFeedback(f, FEEDBACK_AGREES);
  for (const actual of [true, false]) {
    feedbackState(f, { cycle: 5, actual });
    await f.tick(50);
    assertFeedback(f, FEEDBACK_MISSING);
  }

  feedbackState(f, { cycle: 6, command: true });
  await f.tick(50);
  assertFeedback(f, FEEDBACK_AGREES);
  feedbackState(f, { cycle: 7, expected: false }); // Widerspricht dem quittierten Befehl des direkten Vorgängers.
  await f.tick(50);
  assertFeedback(f, FEEDBACK_MISSING);

  feedbackState(f, { cycle: 8, command: true });
  await f.tick(50);
  assertSample(f, { cycle: 8, expected: false, actual: false, command: true });
  const oldProbe = f.state.feedback_status;
  const run = programIdentity(DEFAULT_ST, "b".repeat(32));
  feedbackState(f, { run, cycle: 8 });
  f.state.feedback_status = oldProbe; // Passende Zyklusnummer macht die Probe nicht laufübergreifend gültig.
  await f.tick(50);
  assertFeedback(f, FEEDBACK_MISSING);
  feedbackState(f, { run, cycle: 9 });
  await f.tick(50);
  assertSample(f, { cycle: 9, expected: false, actual: false, command: false });
  feedbackState(f, { cycle: 10 });
  await f.tick(50);
  assertFeedback(f, FEEDBACK_NEUTRAL);
});

test("Unbestätigte fremde Laufkennung verdrängt den bestätigten Lauf erst bei konsistenter Quittung", async () => {
  const f = fixture();
  await flush();
  const runA = programIdentity(DEFAULT_ST);
  const runB = programIdentity(DEFAULT_ST, "b".repeat(32));
  feedbackState(f, { run: runA });
  await f.tick();
  assertFeedback(f, FEEDBACK_AGREES);

  for (const [status, nextCycleA] of [
    [{ phase: "checking", candidate: runB, current: null, last: runA, age_ms: null, cycles: 0 }, 2],
    [{ current: runB, last: runA }, 3],
  ]) {
    feedbackState(f, { run: runB, status });
    if (status.phase === "checking") f.state.feedback_status = null;
    await f.tick(50);
    assertFeedback(f, FEEDBACK_NEUTRAL);
    feedbackState(f, { run: runA, cycle: nextCycleA });
    await f.tick(50);
    assertSample(f, { cycle: nextCycleA, expected: false, actual: false, command: false });
  }

  feedbackState(f, { run: runB });
  await f.tick(50);
  assertFeedback(f, FEEDBACK_AGREES);
  feedbackState(f, { run: runA, cycle: 4 });
  await f.tick(50);
  assertFeedback(f, FEEDBACK_NEUTRAL);
});

for (const [label, contradiction] of [
  ["busy=idle", { busy: "idle" }],
  ["locked=true", { locked: true }],
]) {
  for (const lockout of [false, true]) {
    const end = lockout ? "Lockout" : "Leerlauf";
    test(`Widersprüchlicher Fremd-GET (${label}) neutralisiert sofort; erst konsistenter ${end} beendet den bestätigten Lauf`, async () => {
      const direct = "/api/live";
      const wait = "/api/live/wait?after=7";
      const f = fixture({ jsonGets: true });
      await flush();
      const requests = (from = 0) => f.calls.slice(from).map(({ method, path }) => [method, path]);
      assert.deepEqual(requests(), [["GET", direct]]);
      const expectPoll = async (interval, path) => {
        const before = f.calls.length;
        await f.tick(interval - 1);
        assert.equal(f.calls.length, before, `Kein GET vor ${interval} ms`);
        await f.tick(1);
        assert.deepEqual(requests(before), [["GET", path]]);
      };

      const runA = programIdentity(DEFAULT_ST);
      const runB = programIdentity(DEFAULT_ST, "b".repeat(32));
      feedbackState(f, { run: runA, command: true });
      await expectPoll(2000, direct); // Initial wurde Leerlauf geliefert.
      assertSample(f, { cycle: 1, expected: false, actual: false, command: true });

      feedbackState(f, { run: runB, status: { last: runA } });
      Object.assign(f.state, contradiction); // phase=running, current=B, last=A.
      await expectPoll(50, wait); // Zuletzt quittierter Programmbetrieb A.
      assertFeedback(f, FEEDBACK_NEUTRAL);
      assert.equal(f.start.disabled, true);
      assert.equal(f.stop.disabled, false);

      const nextA = { cycle: 2, expected: true, actual: true, command: false };
      feedbackState(f, { run: runA, ...nextA });
      if (contradiction.busy === "idle") await expectPoll(2000, direct);
      else await expectPoll(50, wait); // locked=true ändert busy=program nicht.
      assertSample(f, nextA);

      Object.assign(f.state, {
        busy: "idle", enabled: !lockout, locked: lockout, can_reset: lockout, feedback_status: null,
        program_status: { ...f.state.program_status, phase: "idle", current: null, age_ms: 75 },
      });
      await expectPoll(50, wait); // A wurde erneut als laufend geliefert.
      assertFeedback(f, FEEDBACK_NEUTRAL);
      if (!lockout) confirmBench(f);
      assert.equal(f.start.disabled, lockout);
      assert.equal(f.stop.disabled, false);

      feedbackState(f, { run: runA, cycle: 3 });
      f.state.can_reset = false;
      await expectPoll(2000, direct); // Auch im konsistenten Lockout war busy=idle.
      assertFeedback(f, FEEDBACK_NEUTRAL);
      assert.equal(f.start.disabled, true);
      assert.equal(f.stop.disabled, false);
      assert.equal(f.posts().length, 0);
    });
  }
}

test("Nur die letzten 32 abgelösten Laufkennungen bleiben gesperrt", async () => {
  const f = fixture();
  await flush();
  const runs = Array.from({ length: 34 }, (_, index) =>
    programIdentity(DEFAULT_ST, (index + 1).toString(16).padStart(32, "0")));
  for (const run of runs) {
    feedbackState(f, { run });
    await f.tick();
    assertFeedback(f, FEEDBACK_AGREES);
  }
  for (const run of [runs[1], runs.at(-2)]) {
    feedbackState(f, { run, cycle: 2 });
    await f.tick();
    assertFeedback(f, FEEDBACK_NEUTRAL);
  }
  feedbackState(f, { run: runs[0], cycle: 2 });
  await f.tick();
  assertFeedback(f, FEEDBACK_AGREES); // Die älteste der 33 abgelösten Kennungen wurde verdrängt.
});

test("Bei gleicher Probe muss die Differenz von S3- und S2-Alter bis auf Float-Rundung gleich bleiben", async () => {
  for (const [ackAge, label] of [
    [75 + Number.EPSILON * 64, FEEDBACK_AGREES],
    [74, FEEDBACK_MISSING],
    [76, FEEDBACK_MISSING],
  ]) {
    const f = fixture();
    await flush();
    feedbackState(f);
    await f.tick();
    assertFeedback(f, FEEDBACK_AGREES);
    assert.notEqual(90 - ackAge, 40 - 25); // Auch das zulässige Beispiel enthält einen echten Rundungsrest.
    feedbackState(f, { age: 90, ackAge }); // Beide Alterswerte steigen; nur die Differenz ändert sich.
    await f.tick(50);
    assertFeedback(f, label);
    feedbackState(f, { cycle: 2, age: 40, ackAge: 20 }); // Andere Probe, andere Abtastung-bis-Quittung-Dauer.
    await f.tick(50);
    assertFeedback(f, FEEDBACK_AGREES);
  }
});

test("Gleiche Sequenz darf mit rückwärts springendem S3- oder S2-Alter nicht neu bestätigt werden", async () => {
  for (const changes of [{ age: 39 }, { ackAge: 24 }]) {
    const f = fixture();
    await flush();
    feedbackState(f);
    await f.tick();
    assertFeedback(f, FEEDBACK_AGREES);
    feedbackState(f, changes);
    await f.tick(50);
    assertFeedback(f, FEEDBACK_MISSING);
  }
});

test("Unmögliche Signale im ersten Zyklus oder beim Wiedereinschaltwarten sind kein Kontaktbeleg", async () => {
  for (const [sample, predecessor] of [
    [{ expected: true }],
    [{ actual: true }],
    [{ waiting: true }],
    [{ cycle: 2, expected: true, waiting: true }, { command: true }],
    [{ cycle: 2, command: true, waiting: true }, { command: false }],
  ]) {
    const f = fixture();
    await flush();
    if (predecessor) {
      feedbackState(f, predecessor);
      await f.tick();
      assertFeedback(f, FEEDBACK_AGREES);
    }
    feedbackState(f, sample);
    await f.tick(predecessor ? 50 : 2000);
    assertFeedback(f, FEEDBACK_MISSING);
    assert.equal(f.start.disabled, true);
    assert.equal(f.stop.disabled, false);
    assert.equal(f.posts().length, 0);
  }
});

test("Fehlende oder inkonsistente Probe ist kein Kontaktbeleg; alte GETs bleiben bedienbar", async () => {
  for (const changes of [
    null, { run_id: "b".repeat(32) }, { cycle: 0 }, { cycle: 2 }, { cycle: "1" },
    { cycle: Number.MAX_SAFE_INTEGER + 1 }, { age_ms: 24 }, { age_ms: -1 }, { age_ms: "40" },
    { age_ms: NaN }, { age_ms: Infinity }, { actual: 0 }, { command: 0 },
    { waiting: "false" }, { extra: false },
  ]) {
    const f = fixture();
    await flush();
    feedbackState(f);
    f.state.feedback_status = changes === null ? null : { ...f.state.feedback_status, ...changes };
    await f.tick();
    assertFeedback(f, FEEDBACK_MISSING);
    assert.equal(f.start.disabled, true);
    assert.equal(f.stop.disabled, false);
  }

  const f = fixture();
  await flush();
  assertFeedback(f, FEEDBACK_NEUTRAL); // Ohne feedback_status im kompatiblen Leerlauf.
  confirmBench(f);
  assert.equal(f.start.disabled, false);
  feedbackState(f);
  delete f.state.feedback_status;
  await f.tick();
  assertFeedback(f, FEEDBACK_MISSING);
  assert.match(f.root.text, /Programmzyklus quittiert/);
  assert.equal(f.stop.disabled, false);
  assert.equal(f.posts().length, 0);
});

test("Ungültiger Programmstatus, Lockout, Scanfehler und bestätigte Abschaltung entwerten sofort", async () => {
  const identity = programIdentity(DEFAULT_ST);
  for (const [status, top] of [
    [{ phase: "stopping" }], [{ phase: "idle", current: null }, { busy: "idle", enabled: true }],
    [{ phase: "checking", candidate: identity, current: null }], [{ phase: "unknown" }],
    [{ candidate: identity }], [{ last: null }], [{ last: { ...identity, sha256: "b".repeat(64) } }],
    [{ age_ms: null }], [{ age_ms: -1 }], [{ cycles: 0 }], [{ cycles: Number.MAX_SAFE_INTEGER + 1 }],
    [{ min_ms: 99 }], [{ current: { ...identity, id: "A".repeat(32) } }],
    [{}, { locked: true }], [{}, { locked: undefined }], [{}, { can_reset: true }],
    [{}, { scan_error: "Busfehler" }], [{}, { enabled: true }], [{}, { busy: "reset" }],
  ]) {
    const f = fixture();
    await flush();
    feedbackState(f);
    await f.tick();
    assertFeedback(f, FEEDBACK_AGREES);
    feedbackState(f, { cycle: 2, status });
    Object.assign(f.state, top);
    await f.tick(50);
    assertFeedback(f, FEEDBACK_NEUTRAL);
    assert.equal(f.stop.disabled, false);
  }
});

test("Fehlendes S3 und Nachführungsabschaltung lassen die historische Statusmeldung unverändert sichtbar", async () => {
  const f = fixture();
  await flush();
  feedbackState(f, { command: true });
  await f.tick();
  assertFeedback(f, FEEDBACK_AGREES);
  const mismatch = { cycle: 2, expected: true, actual: false, command: true };
  feedbackState(f, mismatch);
  await f.tick(50);
  assertSample(f, mismatch);
  feedbackState(f, { cycle: 3, expected: true, command: true });
  f.state.feedback_status = null;
  f.state.message = "S3: keine Antwort";
  await f.tick(50);
  assertFeedback(f, FEEDBACK_MISSING);
  assert.match(f.root.text, /Letzte Statusmeldung \(historisch\): S3: keine Antwort/);

  feedbackState(f, { cycle: 4, expected: true });
  Object.assign(f.state, { locked: true, message: "Nachführung fehlgeschlagen: Programm abgeschaltet." });
  await f.tick(50);
  assertFeedback(f, FEEDBACK_NEUTRAL);
  assert.match(f.root.text, /Letzte Statusmeldung \(historisch\): Nachführung fehlgeschlagen: Programm abgeschaltet\./);
  assert.equal(f.stop.disabled, false);
});

test("Offline und Tabwechsel entwerten sofort; eine über den Tabwechsel laufende Antwort zählt nicht", async () => {
  const f = fixture();
  await flush();
  feedbackState(f);
  await f.tick();
  assertFeedback(f, FEEDBACK_AGREES);
  const get = f.get;
  f.get = () => Promise.reject(new Error("offline"));
  await f.tick(50);
  assertFeedback(f, FEEDBACK_NEUTRAL);
  assert.match(f.root.text, /Live-Status nicht verfügbar/);
  assert.equal(f.stop.disabled, false);
  f.get = get;
  feedbackState(f, { cycle: 2 });
  await f.tick(200);
  assertFeedback(f, FEEDBACK_AGREES);

  feedbackState(f, { cycle: 3 });
  const pending = deferredGet(f);
  await f.tick(50);
  f.document.hidden = true;
  f.document.dispatchEvent(new Event("visibilitychange"));
  assertFeedback(f, FEEDBACK_NEUTRAL);
  f.document.hidden = false;
  f.document.dispatchEvent(new Event("visibilitychange"));
  pending.replies[0]();
  await flush();
  assertFeedback(f, FEEDBACK_NEUTRAL);
  pending.restore();
  await f.tick(50);
  assertFeedback(f, FEEDBACK_AGREES);
  f.window.dispatchEvent(new Event("pagehide"));
  assertFeedback(f, FEEDBACK_NEUTRAL);
  assert.equal(f.posts().length, 0);
});

test("STOP hat Vorrang: Anzeige verschwindet vor POST-Antwort und ignoriert ausstehende/pendente GETs", async () => {
  const f = fixture();
  await flush();
  feedbackState(f, { command: true });
  await f.tick();
  assertFeedback(f, FEEDBACK_AGREES);
  feedbackState(f, { cycle: 2, expected: true, actual: false });
  const pending = deferredGet(f);
  await f.tick(50);
  let finishStop;
  f.post = () => new Promise((resolve) => { finishStop = resolve; });
  assert.equal(f.stop.disabled, false);
  f.stop.click();
  assertFeedback(f, FEEDBACK_NEUTRAL);
  assert.deepEqual(f.posts().map(({ path, body }) => [path, body]), [["/api/live/stop", "{}"]]);
  pending.replies[0]();
  await flush();
  assertFeedback(f, FEEDBACK_NEUTRAL);
  pending.restore();
  await f.tick(200);
  assertFeedback(f, FEEDBACK_NEUTRAL);

  feedbackState(f, { cycle: 2, status: { phase: "idle", current: null } });
  Object.assign(f.state, { busy: "idle", enabled: true });
  finishStop({ ok: true, status: 204 });
  await flush();
  assertFeedback(f, FEEDBACK_NEUTRAL);
  assert.equal(f.stopResult.textContent, STOP_GENERIC);
  assert.equal(f.stop.disabled, false);
  confirmBench(f);
  assert.equal(f.start.disabled, false); // Die Diagnose ist keine neue Startvoraussetzung.

  feedbackState(f, { cycle: 3 }); // Selbst ein scheinbar neuer Zyklus des beendeten Laufs zählt nicht.
  await f.tick();
  assertFeedback(f, FEEDBACK_NEUTRAL);
  assert.equal(f.stop.disabled, false);
});

for (const [action, path] of [["start", "/api/live/program"], ["reset", "/api/live/reset"]]) {
  test(`Laufender ${action}-POST hält selbst einen gültigen GET bis zum Abschluss neutral`, async () => {
    const f = fixture();
    if (action === "reset") Object.assign(f.state, { locked: true, enabled: false, can_reset: true });
    f.approve = () => true;
    let finishPost;
    f.post = () => new Promise((resolve) => { finishPost = resolve; });
    await flush();
    if (action === "start") confirmBench(f);
    f[action].click();
    await flush();
    assert.deepEqual(f.posts().map((call) => call.path), [path]);
    feedbackState(f);
    f.state.can_reset = false;
    await f.tick();
    assertFeedback(f, FEEDBACK_NEUTRAL);
    assert.equal(f.stop.disabled, false);
    finishPost(accepted());
    await flush();
    assertFeedback(f, FEEDBACK_AGREES);
  });
}

// 6e-L: Nur synthetische Antworten auf die im VM-DOM abgefangenen Fetch-Aufrufe.
const OBSERVER = Object.freeze({ name: "TestBeobachtung", role: "Beobachtung", can_program: false, can_reset: false });
const OPERATOR = Object.freeze({ name: "TestBedienung", role: "Bedienung", can_program: true, can_reset: false });
const MAINTAINER = Object.freeze({ name: "TestInstandhaltung", role: "Instandhaltung", can_program: false, can_reset: true });
const ACCESS_DENIED = /Zugriff (?:gesperrt|verweigert|nicht bestätigt)|Live-Status gesperrt/i;
const ACTION_SUCCESS = /Programmstart angefordert\.|Reset angefordert\./;
const SERVER_DETAIL = "<img src=x onerror=synthetisch> InternesTestdetail";
const denied = () => ({ ok: false, status: 403, json: async () => ({ error: SERVER_DETAIL, access: LEAD }) });

function assertStopCall(call) {
  assert.equal(call.method, "POST");
  assert.equal(call.path, "/api/live/stop");
  assert.equal(call.credentials, "omit");
  assert.deepEqual(Object.keys(call.headers), ["Content-Type"]);
  assert.equal(call.body, "{}");
}

function assertNoAccess(f) {
  assert.match(f.root.text, ACCESS_DENIED);
  assert.equal(f.start.disabled, true);
  assert.equal(f.reset.disabled, true);
  assert.equal(f.stop.disabled, false);
  assert.doesNotMatch(f.root.text, /TestLeitung|TestBeobachtung|TestBedienung|TestInstandhaltung|InternesTestdetail/);
  assert.deepEqual(f.htmlWrites, []);
}

for (const access of [OBSERVER, OPERATOR, MAINTAINER, LEAD]) {
  test(`6e-L: ${access.role} zeigt bestätigte Identität und trennt Rechte vom Bench-Zustand`, async () => {
    const f = fixture({ jsonGets: true, beforeMount(f) {
      f.state.access = access;
      if (access === OBSERVER) f.state.ticket = "";
    } });
    await flush();
    if (access.can_program) confirmBench(f);
    assert.equal(f.start.disabled, !access.can_program);
    assert.equal(f.reset.disabled, true); // Reset ist fachlich noch nicht möglich.
    assert.equal(f.stop.disabled, false);
    const userStatus = f.root.children.find((node) => node.textContent.includes(access.name));
    assert.ok(userStatus);
    assert.match(userStatus.textContent, new RegExp(`Rolle: ${access.role}`));
    assert.match(userStatus.textContent, /Status lesen erlaubt/);
    assert.match(userStatus.textContent, new RegExp(`Programmstart ${access.can_program ? "" : "nicht "}erlaubt`));
    assert.match(userStatus.textContent, new RegExp(`Reset ${access.can_reset ? "" : "nicht "}erlaubt`));
    assert.ok(f.root.children.some((node) => node !== userStatus && /\bBereit\b/.test(node.textContent)));
    assert.match(f.root.text, /Adresse 2: Ident 0x0017/);

    Object.assign(f.state, { enabled: false, locked: true, can_reset: true });
    await f.tick();
    assert.equal(f.start.disabled, true); // Auch Programmrecht umgeht keine fachliche Sperre.
    assert.equal(f.reset.hidden, false);
    assert.equal(f.reset.disabled, !access.can_reset);
    assert.equal(f.stop.disabled, false);
    assert.equal(f.posts().length, 0);
    assert.deepEqual(f.htmlWrites, []);
  });
}

for (const [label, access] of [
  ["fehlt", undefined], ["null", null], ["kein Objekt", "Leitung"],
  ["nicht zugelassene Rolle", { ...LEAD, role: "Administrator" }],
  ["Objekt-Prototypname als Rolle", { ...LEAD, role: "__proto__" }],
  ["Programmrecht widerspricht Rolle", { ...OBSERVER, can_program: true }],
  ["Resetrecht widerspricht Rolle", { ...OPERATOR, can_reset: true }],
  ["Recht fehlt", { ...LEAD, can_reset: undefined }],
  ["Recht ist Text", { ...LEAD, can_program: "true" }],
  ["Recht ist Zahl", { ...LEAD, can_reset: 1 }],
  ["Name fehlt", { ...LEAD, name: undefined }], ["Name leer", { ...LEAD, name: "" }],
  ["Name mit Markup", { ...LEAD, name: SERVER_DETAIL }],
  ["zusätzliches Feld", { ...LEAD, extra: true }],
]) {
  test(`6e-L: Unbrauchbares access (${label}) sperrt auch bei fachlicher Freigabe`, async () => {
    const f = fixture({ jsonGets: true, beforeMount(f) { f.state.access = access; } });
    f.approve = () => true;
    await flush();
    assertNoAccess(f);
    assert.doesNotMatch(f.root.text, /Adresse 2: Ident/);
    f.start.click();
    Object.assign(f.state, { enabled: false, locked: true, can_reset: true });
    await f.tick();
    assertNoAccess(f);
    f.reset.click();
    assert.equal(f.confirmations.length, 0);
    assert.equal(f.posts().length, 0);
  });
}

for (const [action, path] of [["start", "/api/live/program"], ["reset", "/api/live/reset"]]) {
  function actionFixture() {
    const storage = [];
    const f = fixture({ jsonGets: true, beforeMount(f) {
      if (action === "reset") Object.assign(f.state, { locked: true, enabled: false, can_reset: true });
      const storageDouble = (kind) => ({
        getItem(key) { storage.push([kind, "read", key]); return null; },
        setItem(key, value) { storage.push([kind, "write", key, value]); },
      });
      f.window.localStorage = storageDouble("local");
      f.window.sessionStorage = storageDouble("session");
      Object.defineProperty(f.document, "cookie", {
        get() { storage.push(["cookie", "read"]); return ""; },
        set(value) { storage.push(["cookie", "write", value]); },
      });
      f.approve = () => true;
    } });
    return { f, storage };
  }

  test(`6e-L: ${path} prüft access erneut und sendet weder Identität noch mehr als die Auftragsdaten`, async () => {
    const { f, storage } = actionFixture();
    await flush();
    assert.equal(f.calls.length, 1);
    if (action === "start") confirmBench(f);
    f[action].click();
    assert.equal(f.posts().length, 0, "vor dem neuen Status-GET kein POST");
    await flush();
    assert.equal(f.confirmations.length, 1);
    assert.deepEqual(f.calls.slice(0, 3).map(({ method, path, credentials }) => [method, path, credentials]), [
      ["GET", "/api/live", "same-origin"], ["GET", "/api/live", "same-origin"], ["POST", path, "same-origin"],
    ]);
    assert.equal(f.posts().length, 1);
    const [post] = f.posts();
    assert.deepEqual(Object.keys(post.headers), ["Content-Type"]);
    assert.deepEqual(JSON.parse(post.body), action === "start"
      ? { installed_id: INSTALLED_ID, source: DEFAULT_ST, ticket: "status-version", confirmed: true }
      : { ticket: "status-version", confirmed: true });
    assert.ok(f.calls.filter((call) => call.method === "GET").every((call) => call.headers === undefined));
    assert.deepEqual(storage, [["local", "read", "sentinel.live.st"]]);
    assert.match(f.root.text, ACTION_SUCCESS);
  });

  for (const [label, next] of [
    ["anderer Benutzer mit gleichen Rechten", { ...LEAD, name: "NeuerBenutzer" }],
    ["andere Rolle trotz weiterhin erlaubter Aktion", { ...(action === "start" ? OPERATOR : MAINTAINER), name: LEAD.name }],
    ["Recht entzogen", { ...OBSERVER, name: LEAD.name }],
  ]) {
    test(`6e-L: ${path} bei unverändertem Ticket nicht nach Wechsel (${label})`, async () => {
      const { f } = actionFixture();
      await flush();
      f.approve = () => { f.state.access = next; return true; };
      if (action === "start") confirmBench(f);
      f[action].click();
      await flush();
      assert.equal(f.confirmations.length, 1);
      assert.equal(f.calls[1]?.method, "GET");
      assert.equal(f.calls[1]?.path, "/api/live");
      assert.equal(f.posts().length, 0);
      assert.doesNotMatch(f.root.text, ACTION_SUCCESS);
      assert.equal(f.stop.disabled, false);
    });
  }

  for (const label of ["403", "ungültiges access"]) {
    test(`6e-L: ${path} bei ${label} im Refresh ohne alten Status oder Auftragsversuch`, async () => {
      const { f } = actionFixture();
      f.state.message = "DiagnoseAusAlterSitzung";
      await flush();
      const { editor } = importControls(f);
      editor.value = "S2.Q0 := FALSE;";
      editor.dispatchEvent(new Event("input"));
      f.state.installed = installedIdentity(editor.value);
      f.post = (path) => path === "/api/live/stop" ? stopAccepted(true) : accepted();
      f.stop.click();
      await flush();
      assert.equal(f.stopResult.textContent, STOP_RESET_DECIDED);
      assert.match(f.root.text, /DiagnoseAusAlterSitzung/);
      const scannedAt = new Date(EPOCH * 1000).toLocaleString("de-DE");
      assert.ok(f.root.text.includes(scannedAt));
      await f.finishDigests();
      f.approve = () => {
        if (label === "403") f.get = denied;
        else f.state.access = { ...LEAD, can_reset: "true" };
        return true;
      };
      if (action === "start") confirmBench(f);
      f[action].click();
      await flush();
      assert.equal(f.confirmations.length, 1);
      assertNoAccess(f);
      assert.doesNotMatch(f.root.text, /DiagnoseAusAlterSitzung|Adresse 2: Ident/);
      assert.ok(!f.root.text.includes(scannedAt));
      assert.doesNotMatch(f.root.text, ACTION_SUCCESS);
      assert.equal(editor.value, "S2.Q0 := FALSE;");
      assert.equal(f.stopResult.textContent, STOP_RESET_DECIDED);
      assert.equal(f.posts().length, 1);
      assertStopCall(f.posts()[0]);
    });
  }

  test(`6e-L: STOP während des Status-Refresh verhindert den noch nicht gesendeten Auftrag ${path}`, async () => {
    const { f } = actionFixture();
    await flush();
    const refresh = deferredGet(f);
    if (action === "start") confirmBench(f);
    f[action].click();
    await flush();
    assert.equal(refresh.replies.length, 1);
    assert.equal(f.posts().length, 0);
    assert.equal(f.stop.disabled, false);
    f.post = () => stopAccepted(true);
    f.stop.click();
    await flush();
    refresh.restore();
    refresh.replies.forEach((reply) => reply());
    await flush();
    assert.equal(f.posts().length, 1);
    assertStopCall(f.posts()[0]);
    assert.equal(f.stopResult.textContent, STOP_RESET_DECIDED);
    assert.equal(f.stop.disabled, false);
    assert.doesNotMatch(f.root.text, ACTION_SUCCESS);
  });

  test(`6e-L: POST-403 auf ${path} ist kein Erfolg und wird nicht selbsttätig wiederholt`, async () => {
    const { f } = actionFixture();
    await flush();
    f.post = denied;
    if (action === "start") confirmBench(f);
    f[action].click();
    await flush();
    await f.tick();
    assert.deepEqual(f.posts().map((call) => call.path), [path]);
    assert.doesNotMatch(f.root.text, ACTION_SUCCESS);
    assert.doesNotMatch(f.root.text, /InternesTestdetail/);
    assert.equal(f.stop.disabled, false);
  });
}

test("6e-L: STOP bleibt vor Anmeldung und nach Status-403 ohne Identität oder Bestätigung verfügbar", async () => {
  let authorizedGet;
  const f = fixture({ jsonGets: true, beforeMount(f) { authorizedGet = f.get; f.get = denied; } });
  await flush();
  assertNoAccess(f);
  for (const authenticatedBeforeDenial of [false, true]) {
    if (authenticatedBeforeDenial) {
      f.get = authorizedGet;
      await f.tick();
      confirmBench(f);
      assert.equal(f.start.disabled, false);
      f.get = denied;
      await f.tick();
      assertNoAccess(f);
    }
    let reply;
    f.post = () => new Promise((resolve) => { reply = resolve; });
    const count = f.posts().length;
    f.stop.click();
    f.stop.click();
    await flush();
    assert.equal(f.stop.disabled, true);
    assert.equal(f.posts().length, count + 1);
    assertStopCall(f.posts().at(-1));
    reply(stopAccepted(authenticatedBeforeDenial));
    await flush();
    assertNoAccess(f);
    assert.equal(f.stopResult.textContent, authenticatedBeforeDenial ? STOP_RESET_DECIDED : STOP_GENERIC);
  }
  assert.equal(f.confirmations.length, 0);
  assert.ok(f.calls.filter((call) => call.method === "GET").every((call) => call.credentials === "same-origin"));
});

for (const denyAt of ["/api/live", "/api/live/wait?after=7"]) {
  test(`6e-L: 403 auf ${denyAt} entfernt Diagnose und Caches auch für verborgene DOM-Inhalte`, async () => {
    const f = fixture({ jsonGets: true });
    await flush();
    const draft = "(* Lokaler Entwurf bleibt *)\n" + DEFAULT_ST;
    const { editor } = importControls(f);
    editor.value = draft;
    editor.dispatchEvent(new Event("input"));
    const run = programIdentity(draft);
    const sample = { run, cycle: 83, command: true };
    feedbackState(f, sample);
    Object.assign(f.state, {
      stations: [{ address: 61, ident: 0xfab1 }],
      message: "AltDiagnose " + SERVER_DETAIL,
      edges: [[876, 1, 1, 0, 0, 876, 895]],
      cycle_ms: 47.25,
    });
    if (denyAt === "/api/live") delete f.state.edge_revision;
    await f.tick();
    await f.finishDigests();
    assert.match(f.root.text, /AltDiagnose <img src=x onerror=synthetisch> InternesTestdetail/);
    assert.match(f.root.text, /Adresse 61: Ident 0xFAB1/);
    assert.match(f.root.text, /\+876 ms.*Busquittung \+895 ms/);
    assert.match(f.root.text, /47\.25 ms/);
    assert.match(f.root.text, /Quittierte Programmzyklen: 83/);
    assert.match(f.root.text, TEXT_MATCH);
    assertSample(f, { ...sample, expected: false, actual: false });
    assert.deepEqual(f.htmlWrites, []);

    const originalGet = f.get;
    f.get = denied;
    await f.tick(denyAt === "/api/live" ? 200 : 50);
    assert.equal(f.calls.at(-1).path, denyAt);
    assert.equal(f.calls.at(-1).credentials, "same-origin");
    assertNoAccess(f);
    // root.text enthält absichtlich auch hidden- und zugeklappte Knoten.
    assert.doesNotMatch(f.root.text, /AltDiagnose|0xFAB1|\+876 ms|47\.25 ms|Quittungsalter|Quittierte Programmzyklen: 83|Zyklus 83:|busquittierter S2-Befehl/);
    assertNotComparable(f);
    assertFeedback(f, FEEDBACK_NEUTRAL);
    assert.equal(editor.value, draft);
    assert.equal(f.posts().length, 0);

    f.get = () => Promise.reject(new Error("synthetischer Transportfehler"));
    await f.tick();
    assert.match(f.root.text, /Live-Status nicht verfügbar|Transportfehler|Verbindungsfehler|Verbindung[^\n]*fehlgeschlagen/i);
    assert.doesNotMatch(f.root.text, /AltDiagnose|0xFAB1|TestLeitung/);
    assert.equal(f.stop.disabled, false);

    Object.assign(f.state, { access: OBSERVER, ticket: "", message: "NeueDiagnose", edges: [] });
    f.get = originalGet;
    await f.tick();
    await f.finishDigests();
    assert.match(f.root.text, /TestBeobachtung/);
    assert.match(f.root.text, /NeueDiagnose/);
    assert.match(f.root.text, /Adresse 61: Ident 0xFAB1/); // Gleiche Liste darf nicht am alten Anzeige-Cache scheitern.
    assertSample(f, { ...sample, expected: false, actual: false }); // Derselbe Zyklus kommt aus einem neu bestätigten Snapshot.
    assert.doesNotMatch(f.root.text, /TestLeitung|AltDiagnose|\+876 ms/);
    assert.equal(f.start.disabled, true);
    assert.equal(f.reset.disabled, true);
    assert.equal(f.stop.disabled, false);
    assert.equal(f.posts().length, 0);
  });
}

test("6e-L: Nach erneut bestätigtem Zugriff enthält der Start nur das neue Ticket", async () => {
  const f = fixture({ jsonGets: true });
  await flush();
  const authorizedGet = f.get;
  f.get = denied;
  await f.tick();
  assertNoAccess(f);
  f.start.click();
  assert.equal(f.posts().length, 0);

  Object.assign(f.state, { access: OPERATOR, ticket: "neue-freigabe" });
  f.get = authorizedGet;
  await f.tick();
  confirmBench(f);
  assert.equal(f.start.disabled, false);
  assert.match(f.root.text, /TestBedienung/);
  assert.doesNotMatch(f.root.text, /TestLeitung/);
  f.approve = () => true;
  f.start.click();
  await flush();
  assert.deepEqual(f.posts().map(({ path, body }) => [path, JSON.parse(body)]), [
    ["/api/live/program", { installed_id: INSTALLED_ID, source: DEFAULT_ST, ticket: "neue-freigabe", confirmed: true }],
  ]);
});

test("6e-L: Ein vor dem Start-Refresh begonnener Poll kann nach dessen 403 keinen alten Benutzer wiederherstellen", async () => {
  const f = fixture({ jsonGets: true });
  await flush();
  let finishOld;
  f.get = () => {
    if (finishOld) return denied();
    return new Promise((resolve) => { finishOld = resolve; });
  };
  await f.tick();
  assert.ok(finishOld);
  confirmBench(f);
  assert.equal(f.start.disabled, false);
  f.approve = () => true;
  f.start.click();
  await flush();
  assertNoAccess(f);
  assert.equal(f.posts().length, 0);
  finishOld({ ok: true, json: async () => ({ ...f.state, message: "ÜberholteStatusDiagnose" }) });
  await flush();
  assertNoAccess(f);
  assert.doesNotMatch(f.root.text, /ÜberholteStatusDiagnose|Adresse 2: Ident/);
  assert.equal(f.posts().length, 0);
});

const statusReply = (snapshot) => ({ ok: true, json: async () => snapshot });
const stopRaceReplies = [
  ["403", denied],
  ["ungültiges access", (snapshot) => statusReply({ ...snapshot, access: { ...LEAD, can_reset: "true" } })],
];

async function stopRaceFixture(action) {
  const draft = "(* Lokaler Entwurf bleibt *)\n" + DEFAULT_ST;
  const f = fixture({ jsonGets: true, beforeMount(f) {
    f.state.installed = installedIdentity(draft);
    if (!action) feedbackState(f, { cycle: 83 });
    if (action === "reset") Object.assign(f.state, { locked: true, enabled: false, can_reset: true });
    Object.assign(f.state, {
      stations: [{ address: 61, ident: 0xfab1 }],
      message: "DiagnoseVorStopp",
      edges: [[876, 1, 1, 0, 0, 876, 895]],
      cycle_ms: 47.25,
    });
  } });
  await flush();
  const { editor } = importControls(f);
  editor.value = draft;
  editor.dispatchEvent(new Event("input"));
  await f.finishDigests();
  assert.match(f.root.text, /TestLeitung/);
  assert.match(f.root.text, /DiagnoseVorStopp/);
  assert.match(f.root.text, /Adresse 61: Ident 0xFAB1/);
  assert.match(f.root.text, /\+876 ms.*Busquittung \+895 ms/);
  const scannedAt = new Date(EPOCH * 1000).toLocaleString("de-DE");
  if (action) assert.ok(f.root.text.includes(scannedAt));
  else assert.match(f.root.text, /47\.25 ms/);

  const path = action ? "/api/live" : "/api/live/wait?after=7";
  const snapshot = JSON.parse(JSON.stringify(f.snapshot(path)));
  let finishOld;
  const get = f.get;
  f.get = () => new Promise((resolve) => { finishOld = resolve; });
  const before = f.calls.length;
  if (action) {
    f.approve = () => true;
    if (action === "start") confirmBench(f);
    assert.equal(f[action].disabled, false);
    f[action].click();
    await flush();
    assert.equal(f.confirmations.length, 1);
  } else {
    await f.tick(50);
  }
  assert.deepEqual(f.calls.slice(before).map(({ method, path, credentials }) => [method, path, credentials]),
    [["GET", path, "same-origin"]]);
  assert.equal(f.posts().length, 0);
  assert.equal(f.stop.disabled, false);
  f.get = get;
  f.post = (path) => path === "/api/live/stop" ? stopAccepted(true) : accepted();
  return { f, editor, draft, snapshot, scannedAt, finishOld };
}

for (const [source, action] of [["Longpoll", null], ["Start-Refresh", "start"], ["Reset-Refresh", "reset"]]) {
  for (const [label, reply] of stopRaceReplies) {
    test(`6e-L: ${source} vor STOP, dann ${label} und Transportfehler lassen keine alte Diagnose stehen`, async () => {
      const { f, editor, draft, snapshot, scannedAt, finishOld } = await stopRaceFixture(action);
      let finishStop, failTransport;
      const transport = new Promise((resolve) => { failTransport = resolve; });
      let transportFailures = 0;
      f.get = async () => {
        await transport;
        transportFailures++;
        throw new Error("synthetischer Transportfehler");
      };
      f.post = (path) => path === "/api/live/stop" ? new Promise((resolve) => { finishStop = resolve; }) : accepted();
      const beforeStop = f.calls.length;
      const newGets = () => f.calls.slice(beforeStop).filter(({ method }) => method === "GET").length;
      f.stop.click(); // Echte STOP-Invalidierung, während der alte GET noch aussteht.
      assertStopCall(f.posts().at(-1));
      assert.equal(f.stop.disabled, true);
      assert.equal(newGets(), 0, "vor der STOP-Antwort kein neuer GET");

      finishStop(stopAccepted(true));
      await flush();
      const immediateGets = action ? 1 : 0;
      assert.equal(newGets(), immediateGets, "nur ein offener Longpoll blockiert den sofortigen GET nach STOP");
      if (!action) {
        await f.tick();
        assert.equal(newGets(), 0, "kein zweiter Poll, solange der alte Longpoll offen ist");
      }

      finishOld(reply(snapshot));
      await flush();
      assert.equal(newGets(), immediateGets, "die überholte Antwort startet keinen GET");
      if (!action) {
        await f.tick();
        assert.equal(newGets(), 1, "genau ein GET beim nächsten Poll nach Ende des Longpolls");
      }
      failTransport();
      await flush();
      assert.equal(newGets(), 1);
      assert.equal(transportFailures, 1);
      // Auch ausgeblendete bzw. zugeklappte DOM-Knoten dürfen nichts behalten.
      assert.doesNotMatch(f.root.text, /TestLeitung|DiagnoseVorStopp|0xFAB1|\+876 ms|47\.25 ms|Quittierte Programmzyklen: 83|Zyklus 83:|InternesTestdetail/);
      assert.ok(!f.root.text.includes(scannedAt));
      assertFeedback(f, FEEDBACK_NEUTRAL);
      assert.equal(editor.value, draft);
      assert.equal(f.stopResult.textContent, STOP_RESET_DECIDED);
      assert.equal(f.stop.disabled, false);
      assert.equal(f.start.disabled, true);
      assert.equal(f.reset.disabled, true);
      assert.equal(f.posts().length, 1);
    });
  }
}

for (const [action, access] of [["start", OPERATOR], ["reset", MAINTAINER]]) {
  for (const [label, reply] of [...stopRaceReplies, ["gültiger alter Status", statusReply]]) {
    test(`6e-L: ${label} aus ${action}-Refresh vor STOP überschreibt keinen danach bestätigten Benutzer`, async () => {
      const { f, editor, draft, snapshot, finishOld } = await stopRaceFixture(action);
      Object.assign(f.state, {
        access, ticket: "neue-freigabe", message: "NeuBestaetigteDiagnose",
        stations: [{ address: 62, ident: 0xbeef }], edges: [],
      });
      const beforeStop = f.calls.length;
      f.stop.click();
      await flush();
      assert.deepEqual(f.calls.slice(beforeStop).map(({ method, path }) => [method, path]), [
        ["POST", "/api/live/stop"], ["GET", "/api/live"],
      ]);
      const assertNewStatus = () => {
        assert.match(f.root.text, new RegExp(`Serverbestätigt: ${access.name} · Rolle: ${access.role}`));
        assert.match(f.root.text, /NeuBestaetigteDiagnose/);
        assert.match(f.root.text, /Adresse 62: Ident 0xBEEF/);
        assert.doesNotMatch(f.root.text, /TestLeitung|DiagnoseVorStopp|0xFAB1|InternesTestdetail/);
      };
      assertNewStatus(); // Der neue Benutzer ist bereits im DOM, bevor der alte GET antwortet.
      if (action === "start") confirmBench(f);
      assert.equal(f[action].disabled, false, "der alte Refresh darf die neue Aktion nicht blockieren");

      // Kein weiterer erfolgreicher Poll darf eine zwischenzeitliche Überschreibung verdecken.
      const later = deferredGet(f);
      try {
        finishOld(reply(snapshot));
        await flush();
        assert.equal(later.replies.length, 0, "der überholte Refresh startet keinen GET");
        assertNewStatus();
        assert.equal(f[action].disabled, false);
        assert.equal(editor.value, draft);
        assert.equal(f.stopResult.textContent, STOP_RESET_DECIDED);
        assert.equal(f.posts().length, 1);
        assertStopCall(f.posts()[0]);
      } finally {
        later.restore();
        later.replies.forEach((reply) => reply());
        await flush();
      }
    });
  }
}

for (const [displaced, action] of [["start", "start"], ["reset", "reset"], ["reset", "start"]]) {
  test(`STOP entkoppelt alten ${displaced}-Refresh von laufender neuer ${action}-Aktion`, async () => {
    const { f, draft, snapshot, finishOld } = await stopRaceFixture(displaced);
    const isStart = action === "start";
    const path = isStart ? "/api/live/program" : "/api/live/reset";
    const pendingText = isStart ? "Programmstart wird angefordert …" : "Reset wird angefordert …";
    Object.assign(f.state, {
      access: isStart ? OPERATOR : MAINTAINER, ticket: "nach-stop", locked: !isStart,
      enabled: isStart, can_reset: !isStart,
    });
    f.stop.click();
    assert.doesNotMatch(f.root.text, /(?:Programmstart|Reset) wird angefordert/);
    await f.finishDigests();
    assert.equal(f.stopResult.textContent, STOP_RESET_DECIDED);
    assert.equal(f.posts().length, 1);
    assertStopCall(f.posts()[0]);

    if (isStart) confirmBench(f);
    assert.equal(f[action].disabled, false);
    const fresh = deferredGet(f);
    const post = deferredPost(f, path);
    const before = f.calls.length;
    f[action].click();
    await flush();
    assert.equal(f.confirmations.length, 2);
    assert.equal(fresh.replies.length, 1);
    assert.deepEqual(f.calls.slice(before).map(({ method, path }) => [method, path]), [["GET", "/api/live"]]);
    const result = f.root.children.find((node) => node.textContent === pendingText);
    assert.ok(result);

    finishOld(statusReply(snapshot));
    await flush();
    assert.equal(f.calls.length, before + 1, "alter Abschluss löst weder POST noch zusätzlichen GET aus");
    assert.equal(result.textContent, pendingText);
    assert.equal(f.stopResult.textContent, STOP_RESET_DECIDED);
    fresh.restore();
    fresh.replies[0]();
    await flush();
    assert.equal(post.replies.length, 1);
    const body = { ticket: "nach-stop", confirmed: true };
    assert.deepEqual(postBodies(f), [
      ["/api/live/stop", {}],
      [path, isStart ? { ...body, installed_id: INSTALLED_ID, source: draft } : body],
    ]);
    await f.tick(); // Ein neuer Poll darf die noch laufende Aktion nicht wieder freigeben.
    assert.equal(f[action].disabled, true);
    assert.equal(result.textContent, pendingText);
    assert.equal(f.posts().length, 2);
    post.restore();
    post.replies[0](accepted());
    await flush();
    assert.match(result.textContent, ACTION_SUCCESS);
    assert.equal(f.stopResult.textContent, STOP_RESET_DECIDED);
    assert.equal(f.posts().length, 2);
  });
}

test("6e-L: Überholter Longpoll kann Darstellung nach STOP und verweigertem Status nicht zurückbringen", async () => {
  const f = fixture({ jsonGets: true });
  await flush();
  feedbackState(f);
  await f.tick();
  assertFeedback(f, FEEDBACK_AGREES);
  let finishOld;
  let deniedGets = 0;
  f.get = (path) => {
    if (!finishOld && path === "/api/live/wait?after=7") {
      return new Promise((resolve) => { finishOld = resolve; });
    }
    deniedGets++;
    return denied();
  };
  await f.tick(50);
  assert.ok(finishOld);
  assert.equal(f.calls.at(-1).credentials, "same-origin");
  f.post = () => stopAccepted(true);
  f.stop.click();
  await flush();
  assertStopCall(f.posts().at(-1));
  assert.equal(f.stopResult.textContent, STOP_RESET_DECIDED);

  finishOld({ ok: true, json: async () => ({ ...f.state, wait_ms: 0, message: "ÜberholteLongpollDiagnose" }) });
  await flush();
  assert.doesNotMatch(f.root.text, /ÜberholteLongpollDiagnose/);
  assertFeedback(f, FEEDBACK_NEUTRAL);
  await f.tick();
  assert.ok(deniedGets > 0);
  assertNoAccess(f);
  assert.doesNotMatch(f.root.text, /ÜberholteLongpollDiagnose|Adresse 2: Ident/);
  assert.equal(f.stopResult.textContent, STOP_RESET_DECIDED);
  assert.equal(f.posts().length, 1);
});

// 1c-B: DOM, Fetch und Zeit bleiben vollständig synthetisch.
const PREVIEW = "/api/live/install-preview";
const INSTALL = "/api/live/install";
const PROGRAM = "/api/live/program";
const WARN_ST = "S2.Q0 := NOT S3.I0 OR S3.I1;";
const WARN_PROJECT = Object.freeze({ version: 1, addresses: [2, 3], program: WARN_ST });
const PREVIEW_ROWS = [true, false, true, true]; // Samples 0,1,2,3: I0 ist Bit 0, I1 ist Bit 1.
const PREVIEW_WARNING = /Warnung|Achtung/i;
const INSTALL_UNCLEAR = /unklar|nicht bestätigt|unbestätigt/i;
const INSTALL_CONFLICT = /Konflikt|geändert|409|nicht übernommen|nicht übertragen|abgelehnt/i;
const postBodies = (f) => f.posts().map(({ path, body }) => [path, JSON.parse(body)]);
const descendants = (node) => [node, ...node.children.flatMap(descendants)];
const visibleNodes = (node) => node.hidden ? [] : [node, ...node.children.flatMap(visibleNodes)];
const shownText = (node) => visibleNodes(node).map((child) => child.ownText).join("\n");
const okJson = (data) => ({ ok: true, status: 200, json: async () => data });
const previewReply = () => okJson({ sha256: installedIdentity(WARN_ST).sha256, outputs: PREVIEW_ROWS.slice() });
const transferred = () => installedIdentity(WARN_ST, NEXT_INSTALLED_ID);

function installControls(f) {
  const panel = descendants(f.root).find((node) => node.tag === "section"
    && node.children.some((child) => /^h[2-4]$/.test(child.tag) && child.textContent.includes("Dienststand im RAM")));
  assert.ok(panel, "eigenständiger Bereich für den Dienststand");
  const byButtonText = (text) => descendants(panel).find((node) => node.tag === "button" && node.textContent.includes(text));
  const editor = descendants(f.root).find((node) => node.tag === "textarea");
  const checkbox = descendants(panel).find((node) => node.tag === "input" && node.type === "checkbox");
  const preview = byButtonText("Übertragung prüfen");
  const install = byButtonText("In Dienst-RAM übertragen");
  return { panel, editor, checkbox, preview, install };
}

const actionable = (f, control) => Boolean(control && !control.disabled && visibleNodes(f.root).includes(control));

function acknowledge(checkbox, checked = true) {
  assert.ok(checkbox, "Prüfstand-Bestätigung vorhanden");
  checkbox.checked = checked;
  checkbox.dispatchEvent(new Event("input", { bubbles: true }));
  checkbox.dispatchEvent(new Event("change", { bubbles: true }));
}

function confirmBench(f) {
  const { checkbox } = installControls(f);
  assert.equal(actionable(f, checkbox), true);
  acknowledge(checkbox);
}

function editDraft(editor, value) {
  editor.value = value;
  editor.dispatchEvent(new Event("input", { bubbles: true }));
}

function deferredPost(f, target) {
  const previous = f.post;
  const replies = [];
  f.post = (path, options) => path === target
    ? new Promise((resolve) => replies.push(resolve)) : previous(path, options);
  return { replies, restore: () => { f.post = previous; } };
}

async function installFixture({ installed = null, beforeMount = () => {}, ...options } = {}) {
  const f = fixture({ jsonGets: true, ...options, beforeMount(f) {
    f.state.installed = installed;
    f.approve = () => true;
    const previous = f.post;
    f.post = (path, fetchOptions) => path === PREVIEW ? previewReply() : previous(path, fetchOptions);
    beforeMount(f);
  } });
  await flush();
  const controls = installControls(f);
  editDraft(controls.editor, WARN_ST);
  await f.finishDigests();
  return { f, ...controls };
}

async function readyPreview(t) {
  acknowledge(t.checkbox);
  assert.equal(actionable(t.f, t.preview), true);
  t.preview.click();
  await flush();
  assert.deepEqual(postBodies(t.f), [[PREVIEW, { project: WARN_PROJECT }]]);
  assert.equal(actionable(t.f, t.install), true);
}

function assertTruthTable(panel) {
  const nodes = visibleNodes(panel);
  const text = shownText(panel);
  assert.match(text, /Schalter/i);
  assert.match(text, /Hilfskontakt/i);
  assert.match(text, /S2\.Q0/);
  const rows = nodes.filter((node) => (node.tag === "tr" || node.tag === "li") && /\b(?:EIN|AUS)\b/.test(shownText(node)));
  const bit = (on) => on ? "EIN" : "AUS";
  assert.deepEqual(rows.map((row) => shownText(row).match(/\b(?:EIN|AUS)\b/g)),
    PREVIEW_ROWS.map((output, sample) => [bit(sample & 1), bit(sample & 2), bit(output)]));
  const warning = nodes.find((node) => node.attributes.role === "alert" && PREVIEW_WARNING.test(node.textContent));
  assert.ok(warning, "sichtbare 00-Warnung mit Warnrolle");
  assert.match(warning.textContent, /(?:\b00\b|\bbeide\b|(?:I0|Schalter)[^\n]*?(?:\b0\b|AUS)[^\n]*?(?:I1|Hilfskontakt)[^\n]*?(?:\b0\b|AUS))/i);
  assert.match(warning.textContent, /S2\.Q0.*\bEIN\b/);
}

for (const [label, changes] of [
  ...[OBSERVER, OPERATOR, MAINTAINER].map((access) => [access.role, { access, installed: installedIdentity() }]),
  ["nicht serverbestätigte Leitung", { access: { ...LEAD, can_install: true } }],
  ["Scan läuft", { busy: "scan" }], ["Lauf aktiv", { busy: "program", enabled: false }],
  ["nicht freigegeben", { enabled: false }], ["gesperrt", { locked: true, enabled: false }],
  ["alter Scan", { scanned_at: EPOCH - 61 }], ["kein Ticket", { ticket: "" }],
  ["Scanfehler", { scan_error: "synthetisch" }],
]) {
  test(`1c-B: Keine Übertragungsvorschau ohne wirksame Leitung und freien Prüfstand (${label})`, async () => {
    const { f, checkbox, preview, install } = await installFixture({ beforeMount(f) { Object.assign(f.state, changes); } });
    if (checkbox && !checkbox.disabled) acknowledge(checkbox);
    for (const control of [preview, install]) {
      assert.equal(actionable(f, control), false);
      control?.click();
    }
    await flush();
    assert.equal(f.posts().length, 0);
    assert.equal(f.confirmations.length, 0);
    assert.equal(f.stop.disabled, false);
  });
}

test("1c-B: Vier Vorschauwerte mit 00-Warnung, bewusste Übernahme und erst später getrennter Start", async () => {
  const t = await installFixture();
  const { f, checkbox, preview, install, panel, editor } = t;
  assert.match(shownText(panel), /Master\s*0/i);
  assert.equal(checkbox.checked, false);
  assert.equal(actionable(f, preview), false);
  assert.equal(actionable(f, install), false);
  assert.equal(f.start.disabled, true);
  assert.deepEqual(f.calls.map(({ method, path }) => [method, path]), [["GET", "/api/live"]]);

  await readyPreview(t);
  assertTruthTable(panel);
  assert.equal(f.start.disabled, true);
  assert.equal(f.confirmations.length, 0);
  f.approve = () => false;
  install.click();
  await flush();
  assert.equal(f.confirmations.length, 1);
  assert.deepEqual(postBodies(f), [[PREVIEW, { project: WARN_PROJECT }]]);

  // Falls das abgebrochene Dialogfenster die Vorschau verwirft, ist eine neue bewusste Vorschau nötig.
  if (!actionable(f, install)) {
    acknowledge(checkbox);
    preview.click();
    await flush();
    assert.equal(actionable(f, install), true);
  }
  const installPost = deferredPost(f, INSTALL);
  f.approve = () => true;
  install.click();
  await flush();
  assert.equal(f.confirmations.length, 2);
  assert.equal(installPost.replies.length, 1);
  const requests = f.posts();
  assert.ok(requests.every(({ credentials, headers }) => credentials === "same-origin"
    && JSON.stringify(Object.keys(headers)) === '["Content-Type"]'));
  assert.deepEqual(postBodies(f).at(-1), [INSTALL, {
    project: WARN_PROJECT, expected_id: null, ticket: "status-version", confirmed: true,
  }]);
  assert.equal(requests.filter(({ path }) => path === INSTALL).length, 1);
  assert.equal(f.stop.disabled, false);
  assert.equal(f.start.disabled, true);

  const beforeReply = f.calls.length;
  Object.assign(f.state, { installed: transferred(), ticket: "nach-der-uebernahme" });
  const status = deferredGet(f);
  installPost.replies[0](okJson(transferred()));
  await flush();
  assert.ok(f.calls.slice(beforeReply).some(({ method, path }) => method === "GET" && path === "/api/live"));
  assert.ok(status.replies.length > 0);
  assert.equal(f.start.disabled, true, "POST-Empfang allein ist keine neue Startfreigabe");
  assert.equal(f.stop.disabled, false);
  status.restore();
  status.replies.forEach((reply) => reply());
  await f.finishDigests();
  assert.equal(checkbox.checked, false);
  assert.equal(editor.value, WARN_ST);
  assert.equal(f.posts().filter(({ path }) => path === PROGRAM).length, 0);

  acknowledge(checkbox);
  assert.equal(f.start.disabled, false);
  const beforeStart = f.calls.length;
  f.start.click();
  assert.equal(f.posts().filter(({ path }) => path === PROGRAM).length, 0, "separater Status-Refresh vor Start");
  await flush();
  assert.equal(f.confirmations.length, 3);
  const startCalls = f.calls.slice(beforeStart);
  const startIndex = startCalls.findIndex(({ path }) => path === PROGRAM);
  assert.ok(startIndex > 0 && startCalls.slice(0, startIndex).some(({ method, path }) => method === "GET" && path === "/api/live"));
  assert.deepEqual(postBodies(f).at(-1), [PROGRAM, {
    installed_id: NEXT_INSTALLED_ID, source: WARN_ST, ticket: "nach-der-uebernahme", confirmed: true,
  }]);
});

for (const [label, changes] of [
  ["unveränderter Status", null],
  ["anderer Benutzer gleicher Rolle", { access: { ...LEAD, name: "NeueTestLeitung" } }],
  ["Leitungsrecht entzogen", { access: { ...OPERATOR, name: LEAD.name } }],
  ["neues Ticket", { ticket: "anderes-ticket" }],
  ["andere Installations-ID bei gleichem Hash", { installed: installedIdentity(DEFAULT_ST, NEXT_INSTALLED_ID) }],
  ["anderer Scan", { scanned_at: EPOCH + 1 }],
  ["Prüfstand nicht freigegeben", { enabled: false }],
  ["Scanfehler", { scan_error: "synthetischer Scanfehler" }],
]) {
  test(`1c-B: Langer Installationsdialog wartet auf Pflicht-GET (${label})`, async () => {
    const t = await installFixture({ installed: installedIdentity() });
    const { f, install } = t;
    await readyPreview(t);
    const refresh = deferredGet(f);
    const pending = deferredPost(f, INSTALL);
    const before = f.calls.length;
    f.approve = () => {
      f.advance(7000); // Status > 6 s alt, Prüfstandsbestätigung weiterhin < 30 s alt.
      if (changes) Object.assign(f.state, changes);
      return true;
    };
    install.click();
    await flush();
    assert.equal(f.confirmations.length, 1);
    assert.equal(refresh.replies.length, 1);
    assert.deepEqual(f.calls.slice(before).map(({ method, path }) => [method, path]), [["GET", "/api/live"]]);
    assert.deepEqual(postBodies(f), [[PREVIEW, { project: WARN_PROJECT }]]);

    refresh.restore();
    refresh.replies[0]();
    await flush();
    const expected = [[PREVIEW, { project: WARN_PROJECT }]];
    if (!changes) expected.push([INSTALL, {
      project: WARN_PROJECT, expected_id: INSTALLED_ID, ticket: "status-version", confirmed: true,
    }]);
    assert.deepEqual(postBodies(f), expected);
    assert.equal(pending.replies.length, changes ? 0 : 1);
    assert.equal(f.stop.disabled, false);
    pending.restore();
    if (!changes) {
      Object.assign(f.state, { installed: transferred(), ticket: "nach-der-uebernahme" });
      pending.replies[0](okJson(transferred()));
      await f.finishDigests();
      assert.deepEqual(postBodies(f), expected);
    }
  });
}

for (const [label, delay, invalidate] of [
  ["Bestätigung läuft beim GET ab", 29000, ({ f }) => f.advance(1001)],
  ["Entwurf während des GET geändert und zurückgesetzt", 7000, ({ editor }) => {
    editDraft(editor, WARN_ST + " ");
    editDraft(editor, WARN_ST);
  }],
]) {
  test(`1c-B: Langer Installationsdialog sendet nichts, wenn ${label}`, async () => {
    const t = await installFixture({ installed: installedIdentity() });
    const { f, install } = t;
    await readyPreview(t);
    const refresh = deferredGet(f);
    f.approve = () => { f.advance(delay); return true; };
    install.click();
    await flush();
    assert.equal(f.confirmations.length, 1);
    assert.equal(refresh.replies.length, 1);
    assert.deepEqual(postBodies(f), [[PREVIEW, { project: WARN_PROJECT }]]);
    invalidate(t);
    refresh.restore();
    refresh.replies[0]();
    await f.finishDigests();
    assert.deepEqual(postBodies(f), [[PREVIEW, { project: WARN_PROJECT }]]);
    assert.equal(f.stop.disabled, false);
  });
}

test("1c-B: Eine neue Vorschau mit 00 → AUS übernimmt keine Warnung aus der alten Vorschau", async () => {
  const t = await installFixture();
  const { f, panel, checkbox, editor, preview } = t;
  await readyPreview(t);
  assertTruthTable(panel);
  editDraft(editor, DEFAULT_ST);
  assert.doesNotMatch(shownText(panel), PREVIEW_WARNING);
  const previous = f.post;
  f.post = (path, options) => path === PREVIEW ? okJson({
    sha256: installedIdentity().sha256, outputs: [false, true, false, true],
  }) : previous(path, options);
  acknowledge(checkbox);
  preview.click();
  await flush();
  assert.equal(actionable(f, t.install), true);
  assert.doesNotMatch(shownText(panel), PREVIEW_WARNING);
  assert.deepEqual(postBodies(f), [
    [PREVIEW, { project: WARN_PROJECT }],
    [PREVIEW, { project: { ...WARN_PROJECT, program: DEFAULT_ST } }],
  ]);
});

test("1c-B: Übernahmeantwort und GET mit unverändertem Ticket ergeben keine Startfreigabe", async () => {
  const t = await installFixture({ installed: installedIdentity(WARN_ST) });
  const { f, checkbox, install } = t;
  await readyPreview(t);
  f.post = (path) => path === INSTALL ? okJson(transferred()) : accepted();
  install.click();
  await flush(); // Der synthetische Status meldet unverändert den alten Stand und das alte Ticket.
  assert.equal(checkbox.checked, false);
  if (actionable(f, checkbox)) acknowledge(checkbox);
  assert.equal(f.start.disabled, true);
  f.start.click();
  await flush();
  assert.deepEqual(f.posts().map(({ path }) => path), [PREVIEW, INSTALL]);
  assert.equal(f.stop.disabled, false);
});

for (const failure of ["409", "Timeout"]) {
  test(`1c-B: ${failure} bei Übernahme startet und wiederholt nichts`, async () => {
    const t = await installFixture({ installed: installedIdentity(), modelAbort: true });
    const { f, install, panel, editor } = t;
    await readyPreview(t);
    const pending = deferredPost(f, INSTALL);
    install.click();
    await flush();
    assert.equal(pending.replies.length, 1);
    assert.deepEqual(postBodies(f).at(-1), [INSTALL, {
      project: WARN_PROJECT, expected_id: INSTALLED_ID, ticket: "status-version", confirmed: true,
    }]);
    assert.equal(f.stop.disabled, false);
    if (failure === "409") pending.replies[0]({ ok: false, status: 409 });
    else {
      f.advance(6001);
      f.runTimeouts(); // Der POST wurde gesendet; sein Ergebnis bleibt ohne Antwort unbekannt.
    }
    await flush();
    assert.match(shownText(panel), failure === "409" ? INSTALL_CONFLICT : INSTALL_UNCLEAR);
    assert.equal(actionable(f, install), false);
    assert.equal(editor.value, WARN_ST);
    await f.tick();
    if (failure === "Timeout") {
      const afterTimeout = f.calls.length;
      pending.replies[0](okJson(transferred()));
      await flush();
      assert.equal(f.calls.length, afterTimeout, "eine verspätete Antwort nach Timeout löst keinen Folgeabruf aus");
      assert.equal(actionable(f, install), false);
    }
    assert.deepEqual(f.posts().map(({ path }) => path), [PREVIEW, INSTALL]);
    assert.equal(f.stop.disabled, false);
  });
}

const installChanges = [
  ["andere Installations-ID bei gleichem Hash", async ({ f }) => {
    f.state.installed = { ...f.state.installed, id: NEXT_INSTALLED_ID };
    await f.tick();
  }],
  ["anderer Benutzer gleicher Rolle", async ({ f }) => {
    f.state.access = { ...LEAD, name: "NeueTestLeitung" };
    await f.tick();
  }],
  ["Rollenwechsel bei gleichem Namen", async ({ f }) => {
    f.state.access = { ...OPERATOR, name: LEAD.name };
    await f.tick();
  }],
  ["neues Ticket", async ({ f }) => { f.state.ticket = "anderes-ticket"; await f.tick(); }],
  ["Scan nicht mehr bereit", async ({ f }) => {
    Object.assign(f.state, { enabled: false, scan_error: "synthetischer Scanfehler" });
    await f.tick();
  }],
  ["Edit mit Rückkehr zum identischen Text", async ({ editor }) => {
    editDraft(editor, WARN_ST + " ");
    editDraft(editor, WARN_ST);
    await flush();
  }],
  ["Checkbox erneut abgewählt", async ({ checkbox }) => { acknowledge(checkbox, false); await flush(); }],
  ["Status-403", async ({ f }) => { f.get = denied; await f.tick(); assertNoAccess(f); }],
  ["Offline", async ({ f }) => { f.get = () => Promise.reject(new Error("synthetisch offline")); await f.tick(); }],
  ["Ablauf ohne neue Bestätigung", async ({ f }) => { await f.tick(61001); }],
];

for (const [label, change] of installChanges) {
  test(`1c-B: Fertige Vorschau wird nach ${label} nicht zur Übernahme`, async () => {
    const t = await installFixture({ installed: installedIdentity() });
    await readyPreview(t);
    await change(t);
    // Auch ein schon eingereihtes Klickereignis muss die Bedingungen im Handler prüfen.
    t.install.dispatchEvent(new Event("click"));
    await flush();
    assert.equal(actionable(t.f, t.install), false);
    assert.deepEqual(t.f.posts().map(({ path }) => path), [PREVIEW]);
    assert.equal(t.f.stop.disabled, false);
  });

  test(`1c-B: Verspätete Vorschauantwort nach ${label} wird nicht nutzbar`, async () => {
    const t = await installFixture({ installed: installedIdentity() });
    const pending = deferredPost(t.f, PREVIEW);
    acknowledge(t.checkbox);
    t.preview.click();
    await flush();
    assert.equal(pending.replies.length, 1);
    await change(t);
    const beforeReply = t.f.calls.length;
    pending.replies[0](previewReply());
    await flush();
    assert.equal(t.f.calls.length, beforeReply);
    assert.equal(actionable(t.f, t.install), false);
    t.install.dispatchEvent(new Event("click"));
    await flush();
    assert.deepEqual(t.f.posts().map(({ path }) => path), [PREVIEW]);
    assert.equal(t.f.stop.disabled, false);
  });
}

for (const label of ["Benutzerwechsel", "Edit mit Rückkehr zum identischen Text", "Status-403"]) {
  test(`1c-B: Nach ${label} bestätigt eine alte Übernahmeantwort keinen neuen Dienststand`, async () => {
    const t = await installFixture({ installed: installedIdentity() });
    await readyPreview(t);
    const pending = deferredPost(t.f, INSTALL);
    t.install.click();
    await flush();
    assert.equal(pending.replies.length, 1);
    if (label === "Edit mit Rückkehr zum identischen Text") {
      editDraft(t.editor, WARN_ST + " ");
      editDraft(t.editor, WARN_ST);
    } else {
      // Der auf den POST folgende Status-GET, nicht ein zweiter unkoordinierter Poll,
      // zeigt den inzwischen geltenden Zugriff und den neuen Stand.
      Object.assign(t.f.state, { installed: transferred(), ticket: "nach-der-uebernahme" });
      if (label === "Status-403") t.f.get = denied;
      else t.f.state.access = { ...LEAD, name: "NeueTestLeitung" };
    }
    pending.replies[0](okJson(transferred()));
    await flush();
    if (label === "Status-403") assertNoAccess(t.f);
    assert.equal(t.checkbox.checked, false);
    assert.equal(actionable(t.f, t.install), false);
    assert.equal(t.f.start.disabled, true);
    assert.equal(t.f.stop.disabled, false);
    assert.doesNotMatch(shownText(t.panel), /Übertragung erfolgreich|Übernahme[^.]*bestätigt\.|erfolgreich übertragen/i);
    assert.deepEqual(t.f.posts().map(({ path }) => path), [PREVIEW, INSTALL]);
  });
}

const STOP_INSTALL_UNKNOWN = "Übernahme möglicherweise bereits erfolgt – Ergebnis unklar. STOP löscht den Dienststand nicht.";

for (const [interrupted, slowDigest] of [[PREVIEW, false], [INSTALL, false], [PREVIEW, true], [INSTALL, true]]) {
  test(`1c-B: STOP hat Vorrang vor offener Antwort auf ${interrupted}${slowDigest ? " bei verspätetem neuem Digest" : ""}`, async () => {
    const t = await installFixture({ installed: installedIdentity(WARN_ST) });
    const { f, checkbox, preview, install, panel, editor } = t;
    const pending = deferredPost(f, interrupted);
    if (interrupted === PREVIEW) {
      acknowledge(checkbox);
      preview.click();
      await flush();
    } else {
      await readyPreview(t);
      install.click();
      await flush();
    }
    assert.equal(pending.replies.length, 1);
    assert.equal(f.stop.disabled, false);
    let finishStop;
    const previous = f.post;
    f.post = (path, options) => path === "/api/live/stop"
      ? new Promise((resolve) => { finishStop = resolve; }) : previous(path, options);
    const delayedDigests = [];
    if (slowDigest) {
      const digest = f.window.crypto.subtle.digest;
      f.window.crypto.subtle.digest = (...args) => new Promise((resolve) => {
        delayedDigests.push(() => resolve(digest(...args)));
      });
    }
    const beforeStop = f.calls.length;
    f.stop.click();
    assert.ok(finishStop);
    assertStopCall(f.posts().at(-1));
    assert.equal(actionable(f, install), false);
    assert.equal(f.start.disabled, true);
    const hasNotice = () => visibleNodes(panel).some((node) =>
      node.attributes.role === "status" && node.textContent === STOP_INSTALL_UNKNOWN);
    assert.equal(hasNotice(), interrupted === INSTALL, "Hinweis nur für bereits gesendete Übernahme");
    Object.assign(f.state, { ticket: "nach-stop", message: "NeuBestaetigteDiagnoseNachSTOP" });
    finishStop(stopAccepted(true));
    if (slowDigest) await flush();
    else await f.finishDigests();
    assert.deepEqual(f.calls.slice(beforeStop).map(({ method, path }) => [method, path]), [
      ["POST", "/api/live/stop"], ["GET", "/api/live"],
    ]);
    assert.equal(hasNotice(), interrupted === INSTALL);
    assert.match(f.root.text, /NeuBestaetigteDiagnoseNachSTOP/);
    const text = shownText(panel);
    const freshText = f.root.text;
    const count = f.calls.length;
    const computing = "ST-Textvergleich mit dem Dienststand wird lokal berechnet …";
    const matching = "Lokaler ST-Entwurf stimmt mit dem installierten Dienststand überein.";
    assert.ok(text.includes(slowDigest ? computing : matching));
    assert.equal(f.stopResult.textContent, STOP_RESET_DECIDED);
    pending.replies[0](interrupted === PREVIEW ? previewReply() : okJson(transferred()));
    await f.finishDigests();
    assert.equal(shownText(panel), text);
    assert.equal(f.root.text, freshText, "die alte Antwort darf den frischen Status nicht überschreiben");
    if (slowDigest) {
      assert.equal(delayedDigests.length, 1);
      delayedDigests[0]();
      await f.finishDigests();
      assert.equal(shownText(panel), text.replace(computing, matching), "nur der neue lokale Vergleich darf sich ändern");
    }
    assert.equal(f.calls.length, count);
    assert.equal(editor.value, WARN_ST);
    assert.equal(actionable(f, install), false);
    assert.equal(f.stop.disabled, false);
    assert.equal(f.stopResult.textContent, STOP_RESET_DECIDED);
    assert.deepEqual(f.posts().map(({ path }) => path), interrupted === PREVIEW
      ? [PREVIEW, "/api/live/stop"] : [PREVIEW, INSTALL, "/api/live/stop"]);
  });
}

for (const changed of [null, "missing", installedIdentity(DEFAULT_ST, NEXT_INSTALLED_ID)]) {
  test(`1c-B: Start-Refresh ohne ursprüngliche Installations-ID (${changed?.id || changed})`, async () => {
    const f = fixture({ jsonGets: true });
    await f.finishDigests();
    confirmBench(f);
    assert.equal(f.start.disabled, false);
    const before = f.calls.length;
    f.approve = () => {
      if (changed === "missing") delete f.state.installed;
      else f.state.installed = changed;
      return true;
    };
    f.start.click();
    await flush();
    assert.equal(f.confirmations.length, 1);
    assert.deepEqual(f.calls.slice(before, before + 1).map(({ method, path }) => [method, path]), [["GET", "/api/live"]]);
    assert.equal(f.posts().length, 0);
    assert.equal(f.stop.disabled, false);
  });
}

test("1c-B: Lokaler Vergleich mit RAM-Dienststand bleibt vom quittierten Lauf getrennt", async () => {
  const lf = "(* Café *)\n" + DEFAULT_ST;
  const t = await installFixture({ installed: installedIdentity(lf) });
  const { f, panel, editor } = t;
  const matches = /(?:überein|identisch|entspricht|gleich)/i;
  const differs = /(?:weicht|abweich|unterschied|nicht identisch|stimmt nicht)/i;
  editDraft(editor, lf.replace("\n", "\r\n"));
  programState(f);
  await f.tick();
  await f.finishDigests();
  assert.match(shownText(panel), matches);
  assert.doesNotMatch(shownText(panel), differs);
  assert.match(f.root.text, TEXT_DIFFERS);
  assert.doesNotMatch(shownText(panel), /Café/);

  editDraft(editor, DEFAULT_ST);
  await f.finishDigests();
  assert.match(shownText(panel), differs);
  assert.match(f.root.text, TEXT_MATCH);
  Object.assign(f.state, { enabled: true, busy: "idle", program_status: null });
  await f.tick(50);
  confirmBench(f);
  assert.equal(f.start.disabled, true, "bekannt abweichender Dienststand kann nicht gestartet werden");
  f.start.dispatchEvent(new Event("click"));
  await flush();
  assert.equal(f.posts().length, 0);
});

for (const report of [null, "missing", installedIdentity()]) {
  test(`1c-B: Ohne WebCrypto entscheidet nur ein vorhandener Dienststand über Startfähigkeit (${report?.id || report})`, async () => {
    const f = fixture({ jsonGets: true, beforeMount(f) {
      f.window.crypto = undefined;
      if (report === "missing") delete f.state.installed;
      else f.state.installed = report;
    } });
    await flush();
    const { panel, editor } = installControls(f);
    editDraft(editor, WARN_ST); // Mit WebCrypto wäre der Text nachweislich abweichend.
    await flush();
    const present = report && report !== "missing";
    if (present) confirmBench(f);
    assert.equal(f.start.disabled, !present);
    assert.equal(f.stop.disabled, false);
    if (present) assert.match(shownText(panel), /nicht vergleichbar|unbekannt|WebCrypto|nicht verfügbar/i);
    f.approve = () => true;
    f.post = () => ({ ok: false, status: 409 }); // Der Server prüft den vollständigen Erwartungswert.
    f.start.click();
    await flush();
    assert.deepEqual(postBodies(f), present ? [[PROGRAM, {
      installed_id: INSTALLED_ID, source: WARN_ST, ticket: "status-version", confirmed: true,
    }]] : []);
    assert.doesNotMatch(f.root.text, ACTION_SUCCESS);
  });
}
