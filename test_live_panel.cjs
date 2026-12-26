const assert = require("node:assert/strict");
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
  const f = {
    root, document, calls: [], timers: [], confirmations: [],
    approve: () => false,
    state: {
      stations: [{ address: 2, ident: 0x0017 }, { address: 3, ident: 0xabcd }],
      scanned_at: EPOCH,
      ticket: "status-version",
      busy: "idle",
      enabled: true,
      message: "Stationsscan abgeschlossen.",
      scan_error: null,
    },
    get: () => ({ ok: true, json: async () => f.state }),
    post: () => ({ ok: true, status: 204 }),
    tick: async (ms = 2000) => { now += ms; f.timers.forEach((timer) => timer()); await flush(); },
    advance: (ms) => { now += ms; },
  };
  const window = f.window = Object.assign(new EventTarget(), {
    confirm: (message) => { f.confirmations.push(message); return f.approve(); },
  });
  runInNewContext(source, {
    document, window, AbortSignal,
    Date: class extends Date { static now() { return now; } },
    setInterval(callback, ms) { assert.ok(ms > 0); f.timers.push(callback); },
    async fetch(path, options) {
      f.calls.push({ path, ...options });
      return options.method === "GET" ? f.get() : f.post();
    },
  });
  if (!ready) {
    assert.equal(f.calls.length, 0);
    document.dispatchEvent(new Event("DOMContentLoaded"));
  }
  const [start, stop] = root.children.filter((node) => node.tag === "button");
  return Object.assign(f, { start, stop, posts: () => f.calls.filter((call) => call.method === "POST") });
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
    [{ busy: "program" }, /Hardwareprogramm läuft/],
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
  assert.match(f.root.text,/Hardwareprogramm läuft/);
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
