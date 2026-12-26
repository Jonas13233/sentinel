const assert = require("node:assert/strict");
const { createHash, webcrypto } = require("node:crypto");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { test } = require("node:test");
const { runInNewContext } = require("node:vm");

const source = readFileSync(join(__dirname, "web", "live.js"), "utf8");
const flush = () => new Promise(setImmediate);
const EPOCH = 1733150000;

class Element extends EventTarget {
  constructor(tag) {
    super();
    this.tag = tag;
    this.children = [];
    this.attributes = {};
    this.textContent = this.value = "";
    this.disabled = false;
  }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.children = children; }
  setAttribute(name, value) { this.attributes[name] = value; }
  click() { if (!this.disabled) this.dispatchEvent(new Event("click")); }
  get text() { return [this.textContent, ...this.children.map((node) => node.text)].join("\n"); }
}

function fixture({ mounted = true, ready = true } = {}) {
  const root = new Element("section");
  const document = Object.assign(new EventTarget(), {
    getElementById: (id) => mounted && id === "live-control" ? root : null,
    createElement: (tag) => new Element(tag),
    readyState: ready ? "complete" : "loading",
  });
  let now = EPOCH * 1000;
  let monotonic = 0;
  const f = {
    root, document, calls: [], timers: [], confirmations: [],
    approve: () => false,
    state: {
      stations: [{ address: 2, ident: 0x0017 }, { address: 3, ident: 0xabcd }],
      scanned_at: EPOCH,
      ticket: "status-version",
      busy: "idle",
      enabled: true,
      locked: false,
      message: "Stationsscan abgeschlossen.",
      scan_error: null,
    },
    snapshot: (path) => path.startsWith("/api/live/wait?") ? { ...f.state, wait_ms: 0 } : f.state,
    get: (path) => ({ ok: true, json: async () => f.snapshot(path) }),
    post: () => ({ ok: true, status: 204 }),
    tick: async (ms = 2000) => { f.advance(ms); f.timers.forEach((timer) => timer()); await flush(); },
    advance: (ms) => { now += ms; monotonic += ms; },
    shiftWallClock: (ms) => { now += ms; },
  };
  const digests = [];
  f.finishDigests = async () => { await Promise.allSettled(digests); await flush(); };
  const window = f.window = Object.assign(new EventTarget(), {
    confirm: (message) => { f.confirmations.push(message); return f.approve(); },
    crypto: { subtle: { digest(algorithm, bytes) {
      const promise = webcrypto.subtle.digest(algorithm, bytes);
      digests.push(promise);
      return promise;
    } } },
  });
  runInNewContext(source, {
    document, window, AbortSignal, TextEncoder,
    Date: class extends Date { static now() { return now; } },
    performance: { now: () => monotonic },
    setInterval(callback, ms) { assert.ok(ms > 0); f.timers.push(callback); },
    async fetch(path, options) {
      f.calls.push({ path, ...options });
      return options.method === "GET" ? f.get(path) : f.post(path);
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
  assert.equal(f.start.disabled, false);
  assert.deepEqual(f.calls.map(({ path, method }) => [method, path]), [["GET", "/api/live"]]);
  assert.match(f.root.text, /Reale Hardware \(kein Simulator\)/);
  assert.match(f.root.text, /S2\.Q0 → Eingang S3\.I1/);
  assert.ok(f.root.text.includes("Letzter Scan: " + new Date(EPOCH * 1000).toLocaleString("de-DE") + " · Aktuell"));
  assert.match(f.root.text, /Adresse 2: Ident 0x0017 · ET 200L/);
  assert.match(f.root.text, /Adresse 3: Ident 0xABCD · Unbekannter Typ/);
  f.window.dispatchEvent(new Event("pagehide"));
  assert.equal(f.start.disabled, true);
  f.window.dispatchEvent(Object.assign(new Event("pageshow"), { persisted: true }));
  await flush();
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
  run.click(); // Abbrechen
  assert.equal(f.posts().length, 0);
  f.approve = () => true;
  run.click();
  await flush();
  assert.equal(f.posts().length, 1);
  assert.equal(f.posts()[0].path, "/api/live/program");
  assert.deepEqual(JSON.parse(f.posts()[0].body), {source: editor.value, ticket:"status-version", confirmed:true});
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
  const f = fixture();
  await flush();
  f.approve = () => { f.advance(7000); f.state.ticket = "neu"; return true; };
  f.start.click();
  assert.equal(f.posts().length, 0);
  await flush();
  assert.equal(f.posts().length, 0);
  assert.match(f.root.text, /Freigabe inzwischen geändert/);
});

test("Abweichende Browseruhr und langsame Bestätigung bei unverändertem Ticket", async () => {
  const f = fixture();
  await flush();
  f.advance(86400000);
  f.get = () => ({ok:true, headers:{get:()=>new Date(EPOCH * 1000).toUTCString()}, json:async()=>f.state});
  await f.tick();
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
  f.post = () => Promise.reject(new Error("Antwort verloren"));
  f.start.click();
  f.state = { ...f.state, busy: "program" };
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

test("STOP zeigt die Reset-Entscheidung aus seiner Antwort auch nach weiteren Statusabfragen", async () => {
  const f = fixture();
  Object.assign(f.state, { locked: true, enabled: false });
  await flush();
  f.post = () => stopReply({ reset_already_decided: true });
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
  test(`Verspätete Reset-Antwort (${ok ? "Erfolg" : "Fehler"}) überschreibt das STOP-Ergebnis nicht`, async () => {
    const f = fixture();
    Object.assign(f.state, { locked: true, can_reset: true, enabled: false });
    f.approve = () => true;
    await flush();
    let finishReset;
    f.post = (path) => path === "/api/live/reset"
      ? new Promise((resolve) => { finishReset = resolve; })
      : stopReply({ reset_already_decided: true });
    f.reset.click();
    f.stop.click();
    await flush();
    assert.equal(f.stopResult.textContent, STOP_RESET_DECIDED);
    finishReset({ ok, status: ok ? 204 : 409 });
    await flush();
    assert.equal(f.stopResult.textContent, STOP_RESET_DECIDED);
    assert.equal(f.start.disabled, true);
    assert.deepEqual(f.calls.map(({ method, path }) => [method, path]), [
      ["GET", "/api/live"], ["POST", "/api/live/reset"], ["POST", "/api/live/stop"],
      ["GET", "/api/live"], ["GET", "/api/live"],
    ]);
  });
}

const DEFAULT_ST = "S2.Q0 := S3.I0;";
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
    const snapshot = f.snapshot(path);
    return new Promise((resolve) => replies.push((reply = snapshot) => resolve({ ok: true, json: async () => reply })));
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
  const f = fixture();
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
