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
const source = read("web/alarms.js");
const ID_A = "0123456789abcdef0123456789abcdef";
const ID_B = "fedcba9876543210fedcba9876543210";
const UTC = 1704067200123;
const CAPACITY = 32;
const MAX_UTC = 253402300799999;
const FRESH_MS = 1500;
const ACK_MS = 3000;
const ACK_PATH = "/api/alarms/ack";
const flush = () => new Promise(setImmediate);
const alarm = (seq, patch = {}) => ({
  seq, kind: "SCAN_ERROR", active: true, acknowledged: false,
  raised_ms: UTC, cleared_ms: null, ack_ms: null, ...patch,
});
const open = (project = ID_A) => snapshot([alarm(1)], 1, project);
const cleared = () => snapshot([alarm(1, { active: false, cleared_ms: UTC - 1 })], 2);
const acked = () => snapshot([alarm(1, { acknowledged: true, ack_ms: UTC })], 2);
const clearedAcked = () => snapshot([alarm(1, { active: false, cleared_ms: UTC - 1, acknowledged: true, ack_ms: UTC })], 3);
const empty = () => snapshot([], 0);
const ackReply = (revision = 2, patch = {}) => ({ project_id: ID_A, seq: 1, acknowledged: true, revision, ...patch });

function snapshot(alarms, revision, project_id = ID_A, discarded = 0) {
  return { version: 1, project_id, capacity: CAPACITY, discarded, revision, alarms };
}

function ring(last) {
  return snapshot(Array.from({ length: CAPACITY }, (_, i) => {
    const seq = last - CAPACITY + i + 1;
    return alarm(seq, { active: seq === last, raised_ms: seq === last ? null : UTC - seq,
      cleared_ms: seq === last ? null : UTC - seq - 1 });
  }), 2 * last - 1, ID_A, last - CAPACITY);
}

function deferred() {
  let resolve, reject;
  const promise = new Promise((ok, fail) => { resolve = ok; reject = fail; });
  return { promise, resolve, reject };
}

function lab(t, { app = false } = {}) {
  let now = 0, timerId = 0, expectedRequest = null;
  const calls = [], errors = [], forbidden = [], timers = new Map(), intervals = [];
  const forbid = (what) => () => { forbidden.push(what); throw new Error(`Nicht erlaubt: ${what}`); };
  const { root, document } = htmlDocument(app ? html : '<div id="alarm-root"></div>', forbid, forbid("Navigation/Download"));
  const $ = document.getElementById;
  const element = Object.getPrototypeOf(root);
  // Die kleine gemeinsame Test-DOM kennt diese Browseroperationen noch nicht.
  element.contains = function (node) { return this === node || this.children.some((child) => child.contains(node)); };
  element.prepend = function (...nodes) {
    const inserted = new Set(nodes);
    this.replaceChildren(...nodes, ...this.children.filter((child) => !inserted.has(child)));
  };
  element.setSelectionRange = function () {};
  element.removeAttribute = function (name) { this.attributes.delete(name); };
  const docEvents = new EventTarget();
  Object.assign(document, {
    addEventListener: docEvents.addEventListener.bind(docEvents),
    removeEventListener: docEvents.removeEventListener.bind(docEvents),
    dispatchEvent: docEvents.dispatchEvent.bind(docEvents),
    querySelector: root.querySelector.bind(root),
    querySelectorAll: root.querySelectorAll.bind(root),
    createTextNode: (text) => String(text),
    hidden: false,
  });
  Object.defineProperty(document, "visibilityState", { get: () => document.hidden ? "hidden" : "visible" });
  const guards = Object.fromEntries(["XMLHttpRequest", "WebSocket", "WebTransport", "EventSource", "Worker",
    "SharedWorker", "Image", "open"].map((name) => [name, forbid(name)]));
  const hardware = { active: false, stations: [], timestamp: null, message: "Offline-Fixture" };
  function fetch(path, options = {}) {
    const { method, signal } = options;
    const key = `${method} ${path}`;
    const isHardwarePoll = app && key === "GET /api/hardware";
    const autoStatePoll = app && key === "GET /api/state";
    if (!isHardwarePoll && !autoStatePoll && key !== expectedRequest) forbid(`Fetch: ${key}`)();
    const head = deferred(), body = deferred();
    const call = {
      key, path, options, started: now, aborts: 0, reads: 0,
      payload: options.body === undefined ? undefined : JSON.parse(options.body),
      headers(status = 200) {
        head.resolve({ ok: status >= 200 && status < 300, status, headers: { get: () => null },
          json() { call.reads++; return body.promise; } });
        return flush();
      },
      body(data) { body.resolve(data); return flush(); },
      badJSON() { body.reject(new SyntaxError("ROHFEHLER_JSON")); return flush(); },
      fail() { head.reject(new TypeError("ROHFEHLER_TRANSPORT")); return flush(); },
      async answer(data, status = 200) { await this.headers(status); await this.body(data); },
    };
    signal?.addEventListener("abort", () => { call.aborts++; });
    calls.push(call);
    if (isHardwarePoll) return Promise.resolve({ ok: true, status: 200, json: async () => hardware });
    // Der Stub lässt Fetch und JSON auch nach Abort weiterlaufen, damit verworfene Spätantworten prüfbar sind.
    return head.promise;
  }
  const browser = Object.assign(new EventTarget(), guards, {
    document, AbortController, fetch, performance: { now: () => now },
    confirm(message) { assert.match(message, /Entwurf verwerfen/); return true; },
    navigator: { onLine: true, sendBeacon: forbid("sendBeacon"), usb: { requestDevice: forbid("USB") },
      serial: { requestPort: forbid("Serial") } },
    setTimeout(callback, delay) {
      assert.ok(Number.isFinite(delay) && delay >= 0, "Endliche Timerfrist");
      timers.set(++timerId, { callback, due: now + delay });
      return timerId;
    },
    clearTimeout(id) { timers.delete(id); },
    setInterval(callback, delay) {
      if (!app) forbid("Eigener Poll")();
      intervals.push({ callback, delay });
    },
  });
  document.defaultView = browser;
  const context = {
    ...guards, ...browser, Blob, window: browser, location: { hostname: "sentinel.invalid" },
    AbortSignal: { timeout() { return new AbortController().signal; } },
    console: { error: (...args) => errors.push(args) },
  };
  t.after(() => assert.deepEqual(forbidden, [], "Kein echter oder unerwarteter Netz-, Geräte-, Navigations- oder HTML-Zugriff"));
  runInNewContext(source, context, { filename: "web/alarms.js" });

  function advance(ms, runTimers = true) {
    now += ms;
    if (!runTimers) return;
    for (const [id, timer] of [...timers].sort((a, b) => a[1].due - b[1].due)) {
      if (timer.due <= now && timers.delete(id)) timer.callback();
    }
  }
  function expectPost(path, action) {
    const prior = calls.length;
    expectedRequest = `POST ${path}`;
    let completion;
    try { completion = action(); } catch (error) { expectedRequest = null; throw error; }
    function check() {
      expectedRequest = null;
      assert.equal(calls.length, prior + 1, `Genau ein POST ${path}`);
      assert.equal(calls[prior].key, `POST ${path}`);
      return calls[prior];
    }
    return completion?.then ? completion.then(check) : check();
  }
  const button = (seq = 1) => $(`alarm-ack-${seq}`);
  const feedback = () => $("alarm-feedback").textContent;
  return {
    root, document, $, context, browser, calls, errors, timers, intervals, advance, button, feedback, expectPost,
    now: () => now,
    windowEvent(type) { browser.dispatchEvent(new Event(type)); },
    hidden(value) { document.hidden = value; document.dispatchEvent(new Event("visibilitychange")); },
    allowed(seq = 1) {
      const node = button(seq);
      if (!node || node.disabled || node.getAttribute("aria-disabled") === "true") return false;
      for (let cursor = node; cursor; cursor = cursor.parentNode) if (cursor.hidden) return false;
      return true;
    },
    blockedClick(seq = 1) {
      const before = calls.length;
      if (button(seq)) button(seq).dispatchEvent(new Event("click")); // Auch CSS/ARIA allein dürfen nichts freigeben.
      assert.equal(calls.length, before, `Kein POST für gesperrtes Vorkommnis ${seq}`);
    },
    startAck(seq = 1, project = ID_A) {
      const target = button(seq);
      assert.ok(target && target.tabIndex >= 0, `Quittierung #${seq} muss per Tastatur erreichbar sein`);
      const request = expectPost(ACK_PATH, () => target.click());
      assert.deepEqual(request.payload, { project_id: project, seq });
      const type = Object.entries(request.options.headers).find(([name]) => name.toLowerCase() === "content-type")?.[1];
      assert.equal(type, "application/json");
      assert.ok(request.options.signal instanceof AbortSignal && !request.options.signal.aborted);
      return request;
    },
  };
}

function panel(t) {
  const f = lab(t);
  assert.equal(f.$("alarm-root").children.length, 0, "Kein Auto-Mount");
  const view = f.browser.SentinelAlarms.mount(f.$("alarm-root"), f.browser);
  let lastStarted = 0;
  const latestGetId = () => lastStarted;
  return Object.assign(f, {
    startGet() { return { id: ++lastStarted, started: f.now() }; },
    sync: (options) => view.sync(options),
    deliver(ticket, status, patch = {}) {
      view.sync({ status, online: true, confirmed: true, getId: ticket.id, latestGetId,
        remainingMs: FRESH_MS - (f.now() - ticket.started), fresh: () => f.now() - ticket.started < FRESH_MS, ...patch });
    },
    receive(status, patch) { const ticket = this.startGet(); this.deliver(ticket, status, patch); return ticket; },
  });
}

function state(alarm_status, { mode = "STOP", scanError, project = {} } = {}) {
  return {
    stations: [{ address: 5, inputs: 0, outputs: 0 }], symbols: [], program: "S5.Q0 := S5.I0;",
    mode, cycle_ms: 0.125, run_epoch: ID_A, ...project,
    ...(scanError === undefined ? {} : { scan_error: scanError }),
    ...(alarm_status === undefined ? {} : { alarm_status }),
  };
}

function host(t, { fail = "", missing = false, beforeAlarmSync } = {}) {
  const f = lab(t, { app: true });
  const syncs = [], mounts = [];
  const original = f.browser.SentinelAlarms;
  f.browser.SentinelAlarms = missing ? undefined : {
    mount(root, browser) {
      mounts.push(root);
      if (fail === "mount") throw new Error("ROHFEHLER_MOUNT");
      const view = original.mount(root, browser);
      return { sync(options) {
        syncs.push(options);
        if (fail === "sync") throw new Error("ROHFEHLER_SYNC");
        beforeAlarmSync?.(options, f);
        return view.sync(options);
      } };
    },
  };
  runInNewContext(read("web/app.js"), f.context, { filename: "web/app.js" });
  assert.deepEqual(f.intervals.map(({ delay }) => delay).sort((a, b) => a - b), [750, 1000], "Nur bisheriger Zustandspoll und Hardwarediagnose");
  const gets = () => f.calls.filter(({ key }) => key === "GET /api/state");
  assert.equal(gets().length, 1, "Genau ein initialer Zustandsabruf");
  return Object.assign(f, {
    syncs, mounts, first: gets()[0], gets, lastConfirmation: () => syncs.filter(({ confirmed }) => confirmed).at(-1),
    startPoll() {
      const before = gets().length;
      f.intervals.find(({ delay }) => delay === 750).callback();
      assert.equal(gets().length, before + 1, "Ein GET tatsächlich im Fake-Fetch gestartet");
      return gets().at(-1);
    },
    async poll(data) { await this.startPoll().answer(data); },
  });
}

test("Simulator-Markup: eigene Sektion vor Fehlerhistorie, Menülink, defer und gescopte CSS-Datei, nicht Live", () => {
  const forbid = () => assert.fail("Kein aktiver Browserzugriff erwartet");
  const { root, document } = htmlDocument(html, () => forbid, forbid);
  const alarmPanel = document.getElementById("alarm-panel");
  const historyPanel = document.getElementById("events-panel");
  const workspace = document.getElementById("workspace");
  assert.ok(alarmPanel && historyPanel && workspace);
  assert.equal(alarmPanel.tagName, "SECTION");
  assert.ok(alarmPanel.querySelector("#alarm-root"));
  assert.equal(alarmPanel.parentNode, workspace);
  assert.ok(workspace.children.indexOf(alarmPanel) < workspace.children.indexOf(historyPanel));
  assert.match(root.querySelector("nav").querySelectorAll("a").find((link) => link.href === "#alarm-panel")?.textContent ?? "", /alarm/i);
  const scripts = root.querySelectorAll("script");
  const findScript = (file) => scripts.find((node) => [file, `/${file}`].includes(node.getAttribute("src")));
  const alarms = findScript("alarms.js"), app = findScript("app.js");
  assert.ok(alarms && app && scripts.indexOf(alarms) < scripts.indexOf(app));
  assert.notEqual(alarms.getAttribute("defer"), null);
  assert.ok(root.querySelectorAll("link").some((node) => /^\/?alarms\.css$/.test(node.href ?? "") && node.getAttribute("rel") === "stylesheet"));
  assert.doesNotMatch(read("web/live.html"), /alarm(?:s\.js|s\.css|-panel|-root)/);
  assert.match(read("web/alarms.css"), /#alarm-panel\b/);
  assert.equal(typeof require("../../web/alarms.js").mount, "function");
});

test("Option fehlt, Alarmgeber gestört, unbekannter und bestätigter leerer Stand sind unterscheidbar", (t) => {
  const f = panel(t);
  const status = () => f.$("alarm-status").textContent;
  const noControl = () => {
    assert.equal(f.$("alarm-root").querySelectorAll("button").length, 0);
    assert.equal(f.$("alarm-empty").hidden, true);
  };
  f.sync({ online: false, confirmed: false });
  noControl();
  f.receive(undefined);
  assert.match(status(), /--local-alarms|nicht angeboten|nicht freigeschaltet/i);
  assert.doesNotMatch(status(), /gestört/i);
  noControl();
  f.receive(null);
  assert.match(status(), /gestört|ausgefallen/i);
  noControl();
  f.receive(empty());
  assert.equal(f.$("alarm-empty").hidden, false);
  assert.match(f.$("alarm-empty").textContent, /keine.*(?:Scanfehler|Alarm)/i);
  f.sync({ online: true, confirmed: false });
  noControl();
  assert.equal(f.calls.length, 0);
});

test("Anzeige: UTC, unbekannte Zeiten, unabhängige Flags, seq statt Zeit und ausdrücklich 32er-Ringüberlauf", (t) => {
  const f = panel(t);
  const first = alarm(1, { raised_ms: MAX_UTC, active: false, cleared_ms: 0 });
  const second = alarm(2, { raised_ms: null, acknowledged: true });
  f.receive(snapshot([first, second], 4));
  assert.match(f.$("alarm-project").textContent, new RegExp(ID_A));
  assert.match(f.$("alarm-root").textContent, /installiert/i);
  assert.match(f.$("alarm-root").textContent, /lokalen Entwurf/i);
  assert.deepEqual(f.$("alarm-list").children.map(({ id }) => id), ["alarm-entry-2", "alarm-entry-1"]);
  assert.match(f.$("alarm-entry-1").textContent, /behoben.*offen/i);
  assert.match(f.$("alarm-entry-2").textContent, /aktiv.*quittiert/i);
  assert.match(f.$("alarm-entry-2").textContent, /(?:Datum|Uhrzeit).*unbekannt/i);
  assert.deepEqual(f.$("alarm-entry-1").querySelectorAll("time").map((node) => node.getAttribute("datetime")),
    ["9999-12-31T23:59:59.999Z", "1970-01-01T00:00:00.000Z"]);
  assert.match(f.$("alarm-entry-1").textContent, /UTC/);
  assert.ok(f.allowed(1));
  assert.equal(f.allowed(2), false);
  f.blockedClick(2);

  const full = ring(34);
  f.receive({ ...full, project_id: ID_B });
  assert.equal(f.$("alarm-list").children.length, 32);
  assert.equal(f.$("alarm-list").children.at(-1).id, "alarm-entry-3");
  assert.match(f.$("alarm-discarded").textContent, /(?:verdrängt|verworfen)[^0-9]*2\b/i);
});

test("Ungültige Schemata, Zeit-/Flag-/Ring-/Revisionskombinationen nicht als frisch oder leer behandeln", (t) => {
  const f = panel(t);
  const a = alarm(1);
  const invalid = [
    [], {}, { ...open(), version: "1" }, { ...open(), capacity: 31 }, { ...open(), raw: "<img src=x>" },
    { ...open(), project_id: ID_A.toUpperCase() }, { ...open(), project_id: ID_A + "\n" },
    { ...open(), discarded: -1 }, { ...open(), discarded: 1 }, { ...open(), discarded: "0" },
    { ...open(), revision: true }, { ...open(), revision: 1.5 }, { ...open(), revision: Number.MAX_SAFE_INTEGER + 1 },
    { ...open(), alarms: new Array(1) }, snapshot([], 1), snapshot([a], 0), snapshot([a], 2),
    snapshot([a, alarm(2)], 3), snapshot([...ring(32).alarms, alarm(33)], 65),
    ...[{ kind: "<img src=x>" }, { seq: 2 }, { seq: false }, { active: 1 }, { acknowledged: "false" },
      { raised_ms: undefined }, { raised_ms: -1 }, { raised_ms: MAX_UTC + 1 }, { raised_ms: NaN },
      { raised_ms: "0" }, { raised_ms: 0.25 }, { cleared_ms: 0 }, { ack_ms: 0 }, { ack_ms: true },
    ].map((patch) => snapshot([{ ...a, ...patch }], 1)),
  ];
  for (const data of invalid) {
    f.receive(open());
    assert.ok(f.allowed());
    f.receive(data);
    assert.equal(f.allowed(), false, `Ungültiger Status: ${JSON.stringify(data)}`);
    assert.equal(f.$("alarm-empty").hidden, true);
    assert.doesNotMatch(f.$("alarm-root").textContent, /<img src=x>/);
    f.blockedClick();
  }
});

test("Stale und widersprüchliche Revisionen, Rückkehr zur alten Instanz und abgelöste Handler sperren", (t) => {
  const f = panel(t);
  f.receive(open());
  const old = f.button();
  f.receive(cleared());
  assert.ok(f.allowed());
  f.receive(open());
  assert.equal(f.allowed(), false);
  assert.match(f.$("alarm-entry-1").textContent, /behoben/);
  f.receive(acked()); // Plausibel für sich, aber andere Zustände bei derselben Revision.
  assert.equal(f.allowed(), false);
  f.receive(cleared());
  assert.ok(f.allowed());
  f.receive(open(ID_B));
  assert.ok(f.allowed());
  old.dispatchEvent(new Event("click"));
  f.receive(open());
  assert.match(f.$("alarm-project").textContent, new RegExp(ID_B));
  assert.equal(f.allowed(), false);
  f.blockedClick();
  assert.equal(f.calls.length, 0);
});

test("GET-Alter zählt ab Start: Ablauf aktiv sowie Freshness-Prüfung beim Klick bei verzögertem Timer", (t) => {
  const f = panel(t);
  const slow = f.startGet();
  f.advance(1000);
  f.deliver(slow, open());
  f.advance(499);
  assert.ok(f.allowed());
  f.advance(1);
  assert.equal(f.allowed(), false, "Lease endet aktiv exakt bei 1500 ms Gesamtalter");
  assert.equal(f.timers.size, 0);
  f.deliver(slow, open());
  assert.equal(f.allowed(), false);
  f.receive(open());
  assert.ok(f.allowed());
  f.advance(1500, false);
  f.blockedClick();
  assert.equal(f.allowed(), false);
  let valid = true;
  f.receive(open(), { fresh: () => valid });
  assert.ok(f.allowed());
  valid = false;
  f.blockedClick();
  assert.equal(f.allowed(), false);
  f.receive(open(), { remainingMs: FRESH_MS + 1 });
  assert.equal(f.allowed(), false);
});

test("Nur konkrete Quittierung (auch behoben); Pending sofort global, GET nicht optimistisch, Fokus erhalten", async (t) => {
  const f = panel(t);
  const both = snapshot([alarm(1, { active: false }), alarm(2)], 3);
  f.receive(both);
  assert.equal(f.$("alarm-root").querySelectorAll("button").length, 2, "Kein Sammelbutton");
  const target = f.button(1);
  target.focus();
  f.receive({ ...both, alarms: both.alarms.map((row) => ({ ...row })) });
  assert.equal(f.button(1), target, "Identischer Poll ersetzt fokussierte Zeile nicht");
  assert.equal(f.document.activeElement, target);
  const post = f.startAck();
  assert.equal(f.allowed(1), false);
  assert.equal(f.allowed(2), false);
  f.blockedClick(1);
  f.blockedClick(2);
  await post.headers();
  assert.equal(post.reads, 1);
  assert.match(f.$("alarm-entry-1").textContent, /offen/);
  await post.body(ackReply(4));
  assert.match(f.feedback(), /Quittierung vom Simulator bestätigt/i);
  assert.match(f.$("alarm-entry-1").textContent, /offen/, "POST schreibt keine optimistischen Zeilenflags");
  assert.equal(f.allowed(2), false);
  f.receive(both);
  assert.equal(f.allowed(2), false, "Später gestarteter, aber inhaltlich alter GET genügt nicht");
  f.receive(snapshot([{ ...both.alarms[0], acknowledged: true, ack_ms: UTC }, both.alarms[1]], 4));
  assert.match(f.$("alarm-entry-1").textContent, /behoben.*quittiert/i);
  assert.equal(f.allowed(1), false);
  assert.ok(f.allowed(2));
  assert.equal(f.document.activeElement, target);
  const feedback = f.feedback();
  f.receive(snapshot([{ ...both.alarms[0], acknowledged: true, ack_ms: UTC }, both.alarms[1]], 4));
  assert.equal(f.feedback(), feedback, "Normale Polls erzeugen keine neue Benutzer-Rückmeldung");
  assert.equal(f.calls.length, 1);
});

test("Race 1: Vor ACK-Ende gestarteter GET darf auch über einen Instanzwechsel nicht freigeben", async (t) => {
  const f = panel(t);
  f.receive(open());
  const post = f.startAck();
  // Dieser GET hat noch kein sync geliefert, wenn der POST endet. Nur latestGetId kennt ihn.
  const inFlight = f.startGet();
  f.advance(20);
  await post.answer(ackReply());
  assert.match(f.feedback(), /Quittierung vom Simulator bestätigt/i);
  f.deliver(inFlight, open(ID_B));
  assert.equal(f.allowed(), false, "Projektwechsel ist kein Ausweg aus der GET-Startschranke");
  f.blockedClick();
  f.receive(open(ID_B));
  assert.ok(f.allowed());
  assert.equal(f.calls.length, 1);
});

test("Race 2: Beobachtetes behoben/offen in Revision 2 widerlegt ACK-Antwort Revision 2", async (t) => {
  const f = panel(t);
  f.receive(open());
  const post = f.startAck();
  await post.headers();
  f.receive(cleared());
  assert.equal(f.allowed(), false);
  await post.body(ackReply(2));
  assert.match(f.feedback(), /nicht bestätigt|ungültig|widersprüchlich/i);
  f.receive(open());
  assert.equal(f.allowed(), false, "Auch gesperrt beobachtete Revision 2 verhindert späteren Rückschritt");
  f.receive(cleared());
  assert.ok(f.allowed());
  assert.match(f.$("alarm-entry-1").textContent, /behoben.*offen/i);
});

test("Während Pending und danach gesperrt beobachtete Revisionen zählen, ohne die Zeile vorzeitig umzuschalten", async (t) => {
  const f = panel(t);
  f.receive(open());
  const post = f.startAck();
  f.receive(acked());
  const inFlight = f.startGet();
  assert.match(f.$("alarm-entry-1").textContent, /offen/);
  await post.answer(ackReply());
  assert.match(f.feedback(), /Quittierung vom Simulator bestätigt/i);
  f.deliver(inFlight, clearedAcked()); // Höchste beobachtete Revision trotz weiter bestehender Startschranke.
  assert.match(f.$("alarm-entry-1").textContent, /aktiv.*offen/i);
  f.receive(acked());
  assert.match(f.$("alarm-entry-1").textContent, /aktiv.*offen/i, "Revision 2 darf den Stand nach beobachteter Revision 3 nicht bestätigen");
  f.receive(clearedAcked());
  assert.match(f.$("alarm-entry-1").textContent, /behoben.*quittiert/i);
  assert.equal(f.calls.length, 1);
});

test("Race 3: Alt-GET und echter Folge-GET bei identischer Uhrzeit nur per Start-ID unterscheiden (echte App)", async (t) => {
  const f = host(t);
  await f.first.answer(state(open()));
  assert.ok(f.allowed());
  const first = f.lastConfirmation();
  assert.ok(Number.isSafeInteger(first.getId) && first.getId > 0);
  assert.equal(first.latestGetId(), first.getId);
  const old = f.startPoll();
  const controls = () => ["run", "stop", "save", "editor", "addresses", "scan-error", "mode", "station-cards", "trace-panel", "events-panel"]
    .map((id) => { const node = f.$(id); return [node.textContent, node.value, node.disabled, node.hidden]; });
  const beforeAck = controls();
  const post = f.startAck();
  assert.equal(old.started, post.started);
  const cutoff = first.latestGetId();
  assert.ok(Number.isSafeInteger(cutoff) && cutoff > first.getId, "Callback zählt schon gestarteten, noch laufenden GET");
  await old.headers(); // JSON bleibt bis nach dem ACK offen.
  assert.equal(old.reads, 1);
  await post.answer(ackReply());
  assert.match(f.feedback(), /Quittierung vom Simulator bestätigt/i);
  assert.deepEqual(controls(), beforeAck, "ACK allein lässt Steuerung, E/A, Entwurf, Diagnose und andere Ansichten unberührt");
  await old.body(state(open(ID_B)));
  assert.equal(f.lastConfirmation().getId, cutoff);
  assert.equal(f.allowed(), false, "Auch gleiche Uhrzeit und eine andere Instanz machen den Alt-GET nicht neu");
  f.blockedClick();
  const next = f.startPoll();
  assert.equal(next.started, old.started);
  assert.ok(first.latestGetId() > cutoff, "Callback-Referenz des Klicks sieht auch später gestartete GETs");
  await next.answer(state(open(ID_B)));
  assert.ok(f.lastConfirmation().getId > cutoff);
  assert.ok(f.allowed(), "Echter neuer GET darf trotz identischer Uhrzeit freigeben");
  assert.match(f.$("alarm-project").textContent, new RegExp(ID_B));
  assert.match(f.$("alarm-entry-1").textContent, /aktiv.*offen/i);
  assert.equal(f.feedback(), "", "Neben offenem #1 der neuen Instanz darf kein ACK-Feedback für altes #1 stehen");
  assert.equal(f.mounts.length, 1);
  assert.equal(f.mounts[0], f.$("alarm-root"));
});

test("App: Beobachteter Ringüberlauf bestätigt keinen ACK allein aus Index und Revision", async (t) => {
  for (const [name, last, revision, observedAck] of [
    // Bei Rev. 67 müssen das Aufnehmen und das Quittieren von #33 nach dem ACK für #1 liegen.
    ["#1 verdrängt: ACK in Revision 66 käme zu spät", 33, 66, false],
    // Der unsichtbare ACK in Rev. 6 kann #1 oder #2 gegolten haben; beide sind verdrängt.
    ["#1 und #2 verdrängt: plausibler ACK nicht zuordenbar", 34, 6, false],
    ["Bereits per GET belegter ACK übersteht Ringüberlauf", 33, 2, true],
  ]) {
    await t.test(name, async (t) => {
      const f = host(t);
      await f.first.answer(state(open()));
      const post = f.startAck();
      await post.headers();
      if (observedAck) await f.poll(state(acked()));
      const wrapped = ring(last);
      Object.assign(wrapped.alarms.at(-1), { acknowledged: true, ack_ms: UTC });
      wrapped.revision += 2; // Ein sichtbarer und ein verdrängter ACK.
      const firstRetained = wrapped.discarded + 1;
      await f.poll(state(wrapped));
      assert.equal(f.lastConfirmation().status.revision, wrapped.revision);
      assert.equal(f.lastConfirmation().status.discarded, wrapped.discarded);
      assert.equal(post.aborts, 0);
      assert.match(f.$("alarm-entry-1").textContent, /aktiv.*offen/i, "Der GET belegt den Überlauf, rendert aber noch nicht");
      f.blockedClick();
      const old = f.startPoll();
      await old.headers();
      await post.body(ackReply(revision));
      assert.match(f.feedback(), observedAck ? /Quittierung vom Simulator bestätigt/i : /nicht bestätigt/i);
      assert.equal(f.allowed(), false);
      await old.body(state(wrapped));
      assert.equal(f.allowed(firstRetained), false, "Vor ACK-Ende gestarteter GET hebt die Sperre nicht auf");
      await f.poll(state(wrapped));
      assert.equal(f.$("alarm-entry-1"), null);
      assert.match(f.$("alarm-discarded").textContent, new RegExp(`verdrängt[^0-9]*${wrapped.discarded}\\b`, "i"));
      assert.match(f.$(`alarm-entry-${firstRetained}`).textContent, /behoben.*offen/i);
      assert.match(f.$(`alarm-entry-${last}`).textContent, /aktiv.*quittiert/i);
      assert.ok(f.allowed(firstRetained), "Ein neuer gültiger GET lässt weitere offene Vorkommnisse quittieren");
      assert.equal(f.calls.filter(({ path }) => path === ACK_PATH).length, 1);
    });
  }
});

test("App: Reiner Ablauf der Altprobe verwirft keinen frischen Folge-GET mit Ringüberlauf", async (t) => {
  const f = host(t);
  const initial = ring(32);
  const wrapped = ring(33);
  wrapped.alarms.find(({ seq }) => seq === 32).raised_ms = initial.alarms.at(-1).raised_ms;
  Object.assign(wrapped.alarms.at(-1), { acknowledged: true, ack_ms: UTC });
  wrapped.revision += 2; // Eine verdrängte und eine sichtbare Quittierung.
  await f.first.answer(state(initial));
  assert.equal(f.lastConfirmation().status.revision, 63);
  f.advance(750);
  const next = f.startPoll();
  await next.headers();
  f.advance(650);
  const post = f.startAck();
  await post.headers();
  f.advance(100);
  assert.deepEqual({ ...f.syncs.at(-1) }, { online: true, confirmed: false, expired: true });
  assert.equal(post.aborts, 0);
  f.advance(10);
  assert.equal(f.now() - next.started, 760);
  await next.body(state(wrapped));
  assert.equal(post.aborts, 0);
  assert.match(f.$("alarm-entry-1").textContent, /behoben.*offen/i, "Der Folge-GET rendert während des ACK noch nicht");
  f.blockedClick(2);
  await post.body(ackReply(66));
  assert.match(f.feedback(), /nicht bestätigt/i, "Rev. 67 mit verdrängtem #1 und quittiertem #33 widerlegt den ACK in Rev. 66");
  assert.equal(f.lastConfirmation().status.revision, 67, "Die bei Ablauf der Altprobe laufende Anfrage erreicht das Panel");
  assert.equal(f.gets().length, 2, "Weder Ablauf noch ACK starten einen Zustandspoll");
  assert.equal(f.allowed(2), false);
  f.blockedClick(2);
  await f.poll(state(wrapped));
  assert.equal(f.$("alarm-entry-1"), null);
  assert.match(f.$("alarm-entry-33").textContent, /aktiv.*quittiert/i);
  assert.ok(f.allowed(2), "Erst der nach ACK-Ende gestartete GET gibt wieder frei");
});

test("ACK-Validierung: plausibler Folgeschritt akzeptiert, Antwort oberhalb 3*(seq+31) nicht, kein Rohfehler", async (t) => {
  await t.test("Behoben/offen in Revision 2, danach bestätigte Quittierung in Revision 3", async (t) => {
    const f = panel(t);
    f.receive(open());
    const post = f.startAck();
    f.receive(cleared());
    await post.answer(ackReply(3));
    assert.match(f.feedback(), /Quittierung vom Simulator bestätigt/i);
    f.receive(clearedAcked());
    assert.match(f.$("alarm-entry-1").textContent, /behoben.*quittiert/i);
    assert.equal(f.allowed(), false);
  });
  for (const [name, reply] of [
    ["verdrängte seq bei Revision 97", (post) => post.answer(ackReply(97))],
    ["Revision außerhalb sicherer Ganzzahlen", (post) => post.answer(ackReply(Number.MAX_SAFE_INTEGER + 1))],
    ["fremde Instanz", (post) => post.answer(ackReply(2, { project_id: ID_B }))],
    ["fremde seq", (post) => post.answer(ackReply(2, { seq: 2 }))],
    ["falscher Wert", (post) => post.answer(ackReply(2, { acknowledged: 1 }))],
    ["zusätzliches Feld", (post) => post.answer(ackReply(2, { extra: "<img src=x>" }))],
    ["falscher Erfolgsstatus", (post) => post.answer(ackReply(), 201)],
    ["Konflikt", (post) => post.answer({ error: "ROHFEHLER_HTTP" }, 409)],
    ["defekter Alarmgeber", (post) => post.answer({ error: "ROHFEHLER_HTTP" }, 503)],
    ["schlechtes JSON", async (post) => { await post.headers(); await post.badJSON(); }],
    ["Transportfehler", (post) => post.fail()],
  ]) {
    await t.test(name, async (t) => {
      const f = panel(t);
      f.receive(open());
      const post = f.startAck();
      const inFlight = f.startGet();
      await reply(post);
      assert.match(f.feedback(), /nicht bestätigt|ungültig/i);
      assert.doesNotMatch(f.feedback(), /ROHFEHLER|<img/);
      assert.equal(f.timers.size, 0);
      f.deliver(inFlight, open());
      assert.equal(f.allowed(), false);
      f.receive(open());
      assert.ok(f.allowed());
      assert.equal(f.calls.length, 1, "Kein automatischer Retry");
    });
  }
});

test("POST-Frist gilt bis nach JSON; Offline, Pagehide, hidden und Instanzwechsel verwerfen Spätantworten", async (t) => {
  for (const [name, interrupt, project] of [
    ["3s einschließlich JSON (Timer)", (f) => f.advance(100), ID_A],
    ["offline", (f) => f.windowEvent("offline"), ID_A],
    ["pagehide", (f) => f.windowEvent("pagehide"), ID_A],
    ["hidden", (f) => f.hidden(true), ID_A],
    ["Instanzwechsel", (f) => f.receive(open(ID_B)), ID_B],
  ]) {
    await t.test(name, async (t) => {
      const f = panel(t);
      f.receive(open());
      const post = f.startAck();
      await post.headers();
      assert.equal(post.reads, 1);
      if (name.startsWith("3s")) {
        f.advance(2900);
        assert.equal(post.aborts, 0);
      }
      const old = f.startGet();
      interrupt(f);
      assert.equal(post.aborts, 1);
      assert.equal(f.allowed(), false);
      assert.equal(f.timers.size, 0);
      assert.match(f.feedback(), /abgebrochen|nicht bestätigt|Zeitlimit/i);
      const feedback = f.feedback();
      await post.body(ackReply());
      assert.equal(f.feedback(), feedback, "Späte JSON-Antwort ändert keine Meldung");
      if (name === "pagehide") f.windowEvent("pageshow");
      if (name === "hidden") f.hidden(false);
      f.deliver(old, open(project));
      assert.equal(f.allowed(), false, "Auch nach Abbruch muss ein GET nach der erfassten Obergrenze beginnen");
      f.receive(open(project));
      assert.ok(f.allowed());
      if (project === ID_B) {
        assert.match(f.$("alarm-project").textContent, new RegExp(ID_B));
        assert.match(f.$("alarm-entry-1").textContent, /aktiv.*offen/i);
        assert.equal(f.feedback(), "", "Erst der freigebende GET bestätigt den Wechsel und löscht das frühere Feedback");
      }
      assert.equal(f.calls.length, 1);
    });
  }
  await t.test("Fetch-Header kommen erst nach Abort; JSON wird nicht mehr gelesen", async (t) => {
    const f = panel(t);
    f.receive(open());
    const post = f.startAck();
    f.advance(3000);
    assert.equal(post.aborts, 1);
    const feedback = f.feedback();
    await post.answer(ackReply());
    assert.equal(post.reads, 0);
    assert.equal(f.feedback(), feedback);
    assert.equal(f.allowed(), false);
    assert.equal(f.timers.size, 0);
  });
  await t.test("JSON kommt an der Frist an; Timer wurde noch nicht zugestellt", async (t) => {
    const f = panel(t);
    f.receive(open());
    const post = f.startAck();
    await post.headers();
    f.advance(2999, false);
    assert.equal(post.aborts, 0);
    f.advance(1, false);
    await post.body(ackReply());
    assert.equal(post.aborts, 1);
    assert.match(f.feedback(), /nicht bestätigt|Zeitlimit/i);
    assert.equal(f.allowed(), false);
    assert.equal(f.timers.size, 0);
  });
});

test("App: Reiner GET-Altersablauf und 3-s-ACK-Frist einschließlich JSON sind unabhängig", async (t) => {
  for (const timeout of [false, true]) {
    await t.test(timeout ? "JSON bei 3 s offen" : "Gültiges JSON kurz vor 3 s", async (t) => {
      const f = host(t);
      const both = snapshot([alarm(1, { active: false }), alarm(2)], 3);
      const afterAck = snapshot([{ ...both.alarms[0], acknowledged: true, ack_ms: UTC }, both.alarms[1]], 4);
      await f.first.answer(state(both));
      const probe = f.lastConfirmation();
      f.advance(1400);
      assert.equal(probe.fresh(), true);
      const post = f.startAck();
      await post.headers();
      assert.equal(post.reads, 1);
      f.advance(99);
      assert.equal(probe.fresh(), true);
      assert.equal(post.aborts, 0);
      f.advance(1);
      assert.equal(f.now() - f.first.started, FRESH_MS);
      assert.equal(probe.fresh(), false);
      assert.deepEqual({ ...f.syncs.at(-1) }, { online: true, confirmed: false, expired: true });
      assert.equal(post.aborts, 0, "Die bei Klick noch 100 ms gültige Probe verkürzt die ACK-Frist nicht");
      assert.equal(f.allowed(2), false);
      f.blockedClick(2);

      f.advance(ACK_MS - (f.now() - post.started) - 1);
      assert.equal(post.aborts, 0, "Bis 2999 ms darf ein offener POST-Body noch beantwortet werden");
      const old = f.startPoll();
      await old.headers();
      assert.equal(old.reads, 1);
      const oldId = probe.latestGetId();
      if (timeout) {
        f.advance(1);
        assert.equal(f.now() - post.started, ACK_MS);
        assert.equal(post.aborts, 1);
        assert.match(f.feedback(), /Zeitlimit/i);
        assert.match(f.feedback(), /nicht bestätigt/i);
        const feedback = f.feedback();
        await post.body(ackReply(4));
        assert.equal(f.feedback(), feedback, "Spätes JSON ändert die Zeitüberschreitung nicht");
      } else {
        await post.body(ackReply(4));
        assert.equal(post.aborts, 0);
        assert.match(f.feedback(), /Quittierung vom Simulator bestätigt/i);
        assert.match(f.$("alarm-entry-1").textContent, /behoben.*offen/i, "POST verändert keine Alarmzeile");
      }
      const nextState = state(timeout ? both : afterAck);
      await old.body(nextState);
      assert.equal(f.lastConfirmation().getId, oldId, "Der alte GET war frisch genug für den Host");
      assert.equal(f.allowed(2), false, "Ein bei ACK-Ende ausstehender GET kann nicht erneut freigeben");
      f.blockedClick(2);
      await f.poll(nextState);
      assert.ok(f.lastConfirmation().getId > oldId);
      assert.ok(f.allowed(2));
      assert.equal(f.calls.filter(({ path }) => path === ACK_PATH).length, 1);
    });
  }
});

test("App: GET-Frist läuft zwischen Restzeitmessung im Host und Freshness-Prüfung im Panel ab", async (t) => {
  for (const outcome of ["ACK gültig", "ACK-Zeitlimit", "Instanzwechsel"]) {
    await t.test(outcome, async (t) => {
      let crossDeadline = false, handoff;
      const f = host(t, { beforeAlarmSync(sync, fixture) {
        if (!crossDeadline) return;
        crossDeadline = false;
        fixture.advance(1, false); // Nur die Uhr überschreitet die Grenze; kein Expiry-Timer läuft dazwischen.
        handoff = { remainingMs: sync.remainingMs, fresh: sync.fresh?.(), expiredOnly: sync.expiredOnly?.() };
      } });
      const both = snapshot([alarm(1, { active: false }), alarm(2)], 3);
      const afterAck = snapshot([{ ...both.alarms[0], acknowledged: true, ack_ms: UTC }, both.alarms[1]], 4);
      const changed = outcome === "Instanzwechsel";
      const other = state(open(ID_B), { project: { program: "S5.Q1 := TRUE;" } });
      await f.first.answer(state(both));
      f.advance(1400);
      const post = f.startAck();
      await post.headers();
      f.advance(100);
      assert.equal(post.aborts, 0);
      // Erst nach dem vorigen Ablauf starten, um unabhängig von dessen GET-Startschranke zu testen.
      const slow = f.startPoll();
      await slow.headers();
      f.advance(FRESH_MS - 1);
      crossDeadline = true;
      await slow.body(changed ? other : state(both));
      assert.equal(f.now() - slow.started, FRESH_MS);
      assert.equal(post.aborts, changed ? 1 : 0, changed ? "Instanzwechsel bleibt hart" : "Reiner Fristablauf lässt den ACK laufen");
      if (changed) assert.notEqual(handoff.expiredOnly, true);
      else assert.deepEqual(handoff, { remainingMs: 1, fresh: false, expiredOnly: true });
      assert.equal(f.allowed(2), false);
      f.blockedClick(2);

      const timeout = outcome === "ACK-Zeitlimit";
      if (changed) {
        assert.match(f.feedback(), /nicht bestätigt/i);
        const feedback = f.feedback();
        await post.body(ackReply(4));
        assert.equal(f.feedback(), feedback, "Späte Antwort der alten Instanz bleibt wirkungslos");
      } else {
        f.advance(ACK_MS - (f.now() - post.started) - 1);
        assert.equal(post.aborts, 0);
        if (timeout) f.advance(1, false);
        assert.equal(f.now() - post.started, timeout ? ACK_MS : ACK_MS - 1);
        await post.body(ackReply(4));
        assert.equal(post.aborts, timeout ? 1 : 0);
        assert.match(f.feedback(), timeout ? /Zeitlimit/i : /Quittierung vom Simulator bestätigt/i);
      }
      assert.equal(f.gets().length, 2, "Kein zusätzlicher Zustandspoll durch Ablauf, ACK oder Abbruch");
      assert.equal(f.allowed(), false);
      assert.equal(f.allowed(2), false);
      await f.poll(changed ? other : state(timeout ? both : afterAck));
      assert.ok(f.allowed(changed ? 1 : 2), "Ein später gestarteter und frischer GET gibt wieder frei");
      if (changed) assert.match(f.$("alarm-project").textContent, new RegExp(ID_B));
    });
  }
});

test("App: Identitätsverlust beim GET-Ablauf in der Übergabe bricht ACK auch ohne Ereignis-Header ab", async (t) => {
  for (const [name, incoming, project] of [
    ["Neue Alarm-Instanz bei identischem Projektinhalt", open(ID_B), ID_B],
    ["Fehlender Alarmstatus", undefined, ID_A],
    ["Ungültiger Alarmstatus mit bisheriger Instanz-ID", snapshot([alarm(1, { active: "true" })], 1), ID_A],
  ]) {
    await t.test(name, async (t) => {
      let reachDeadlineOnHandoff = false;
      const f = host(t, { beforeAlarmSync(_sync, fixture) {
        if (!reachDeadlineOnHandoff) return;
        reachDeadlineOnHandoff = false;
        fixture.advance(1, false); // Die GET-Frist endet exakt bei der Übergabe, ohne Timerausführung.
      } });
      await f.first.answer(state(open()));
      f.advance(FRESH_MS - 100);
      const post = f.startAck();
      await post.headers();
      assert.equal(post.reads, 1);
      f.advance(100);
      assert.equal(post.aborts, 0, "Der reine Ablauf des ersten GET lässt den ACK laufen");

      const slow = f.startPoll();
      await slow.headers();
      f.advance(FRESH_MS - 1);
      reachDeadlineOnHandoff = true;
      await slow.body(state(incoming)); // Alle Zustandsteile außer alarm_status bleiben identisch.
      assert.equal(f.now() - slow.started, FRESH_MS);
      assert.ok(f.now() - post.started < ACK_MS, "Das ACK-Zeitlimit ist noch nicht erreicht");
      assert.equal(f.$("connection").textContent, "Simulator verbunden");
      assert.equal(post.aborts, 1, "Fehlende Bestätigung der alten Instanz entwertet den laufenden ACK sofort");
      assert.equal(f.allowed(), false, "Der abgelaufene GET gibt keine Quittierung frei");
      f.blockedClick();

      const feedback = f.feedback();
      assert.match(feedback, /nicht bestätigt/i);
      await post.body(ackReply()); // Gültige Erfolgsmeldung der alten Instanz, trotz Abort noch geliefert.
      assert.equal(f.feedback(), feedback, "Späte ACK-Antwort darf keinen alten Erfolg anzeigen");
      assert.equal(f.allowed(), false, "Die Spätantwort gibt die Quittierung nicht wieder frei");
      f.blockedClick();
      assert.equal(f.gets().length, 2, "Kein zusätzlicher GET durch Ablauf oder Abbruch");

      await f.poll(state(open(project)));
      assert.match(f.$("alarm-project").textContent, new RegExp(project));
      assert.ok(f.allowed(), "Erst ein neu gestarteter, frischer GET gibt wieder frei");
    });
  }
});

test("App: Ablauf und direkt gemeldeter Geberausfall entwerten nur ACK-Erfolgsfeedback", async (t) => {
  const both = snapshot([alarm(1, { active: false, cleared_ms: UTC - 1 }), alarm(2)], 3);
  const afterAck = snapshot([{ ...both.alarms[0], acknowledged: true, ack_ms: UTC }, both.alarms[1]], 4);
  for (const [cause, expires] of [["GET-Ablauf", true], ["direkter null-Geber", false]]) {
    for (const outcome of ["Erfolg", "HTTP-Fehler", "Zeitlimit-Abbruch"]) {
      await t.test(`${cause}: ${outcome}`, async (t) => {
        const f = host(t);
        await f.first.answer(state(both));
        const post = f.startAck();
        const success = outcome === "Erfolg";
        if (success) {
          await post.answer(ackReply(4));
          assert.match(f.feedback(), /Quittierung vom Simulator bestätigt/i);
        } else if (outcome === "HTTP-Fehler") {
          await post.answer({}, 409);
          assert.match(f.feedback(), /nicht bestätigt/i);
        } else {
          await post.headers();
          f.advance(ACK_MS);
          assert.equal(post.aborts, 1);
          assert.match(f.feedback(), /abgebrochen.*Zeitlimit/i);
        }
        const feedback = f.feedback();
        assert.equal(f.$("alarm-feedback").dataset.error, String(!success));

        await f.poll(state(success ? afterAck : both));
        const probe = f.lastConfirmation();
        f.advance(FRESH_MS - 1);
        assert.equal(probe.fresh(), true);
        assert.equal(f.$("alarm-snapshot").hidden, false);
        assert.match(f.$("alarm-entry-1").textContent, success ? /behoben.*quittiert/i : /behoben.*offen/i);
        assert.match(f.$("alarm-entry-2").textContent, /aktiv.*offen/i);
        assert.ok(f.allowed(2), "Erst der frische Folge-GET gibt den zweiten Alarm wieder frei");
        assert.equal(f.feedback(), feedback, "Der frische Folge-GET lässt das Feedback bestehen");

        if (expires) {
          f.advance(1);
          assert.equal(probe.fresh(), false);
          assert.match(f.$("alarm-status").textContent, /nicht mehr frisch.*zuletzt bestätigten Stand/i);
          assert.match(f.$("alarm-entry-2").textContent, /aktiv.*offen/i);
        } else {
          await f.poll(state(null)); // Ohne Uhrfortschritt und ohne vorherigen Ablauf.
          assert.equal(f.lastConfirmation().status, null);
          assert.ok(f.now() - f.gets().at(-2).started < FRESH_MS);
          assert.match(f.$("alarm-status").textContent, /Alarmanzeige.*gestört/i);
        }
        assert.equal(f.$("alarm-status").getAttribute("data-confirmed"), "false");
        assert.equal(f.$("alarm-snapshot").hidden, !expires, "Nur bei Ablauf bleibt die letzte Liste sichtbar");
        assert.equal(f.allowed(2), false);
        f.blockedClick(2);
        assert.equal(f.feedback(), success ? "" : feedback);
        if (!success) assert.equal(f.$("alarm-feedback").dataset.error, "true");
      });
    }
  }
});

test("App: Beim Eintreffen zu alter GET meldet ebenfalls nur Altersablauf", async (t) => {
  const f = host(t);
  await f.first.headers();
  f.advance(FRESH_MS);
  await f.first.body(state(open()));
  assert.deepEqual({ ...f.syncs.at(-1) }, { online: true, confirmed: false, expired: true });
  assert.equal(f.allowed(), false);
  f.blockedClick();
  await f.poll(state(open()));
  assert.ok(f.allowed());
});

test("App: Entwurfsänderung entwertet einen Pending-ACK auch nach weichem GET-Ablauf hart", async (t) => {
  const f = host(t);
  await f.first.answer(state(open()));
  const post = f.startAck();
  await post.headers();
  f.advance(FRESH_MS);
  assert.deepEqual({ ...f.syncs.at(-1) }, { online: true, confirmed: false, expired: true });
  assert.equal(post.aborts, 0);
  const editor = f.$("editor");
  editor.value = "S5.Q0 := TRUE;";
  editor.dispatchEvent(new Event("input"));
  const sync = f.syncs.at(-1);
  assert.equal(sync.online, true);
  assert.equal(sync.confirmed, false);
  assert.notEqual(sync.expired, true);
  assert.equal(post.aborts, 1, "Eine Folgeentwertung darf nicht mit dem weichen Ablauf dedupliziert werden");
  assert.match(f.feedback(), /nicht bestätigt/i);
  const feedback = f.feedback();
  await post.body(ackReply());
  assert.equal(f.feedback(), feedback);
  assert.equal(f.allowed(), false);
  f.blockedClick();
});

test("App bestätigt Alarmstatus unabhängig von ST/KOP/FUP/SFC auch bei STOP mit Scanfehler", async (t) => {
  for (const [kind, example] of [["ST"], ["KOP", "kontaktplan"], ["FUP", "funktionsplan"], ["SFC", "schrittkette"]]) {
    await t.test(kind, async (t) => {
      const f = host(t);
      // Die Projektarten kommen als installierte Serverdaten; Grafikeditoren sind für diese Anzeige optional.
      let project;
      if (example) {
        const { program, symbols, graph } = JSON.parse(read(`examples/${example}.json`));
        project = { program, symbols, graph };
      }
      const scanError = "Echter Scanfehler im Zustandsstub";
      await f.first.answer(state(open(), { scanError, project }));
      assert.equal(f.$("mode").textContent, "Modus: STOP");
      assert.match(f.$("scan-error").textContent, new RegExp(scanError));
      assert.doesNotMatch(f.$("alarm-root").textContent, new RegExp(scanError));
      assert.ok(f.allowed());
      const sync = f.lastConfirmation();
      assert.equal(sync.status.project_id, ID_A);
      assert.equal(sync.online, true);
      assert.equal(sync.fresh(), true);
      assert.ok(sync.remainingMs > 0 && sync.remainingMs <= FRESH_MS);
      f.advance(FRESH_MS);
      assert.equal(sync.fresh(), false);
      assert.equal(f.allowed(), false);
      f.blockedClick();
      assert.equal(f.gets().length, 1);
    });
  }
});

test("App: Echter ACK-Klick unter STOP mit Scanfehler quittiert, ohne den Fehler zu beheben", async (t) => {
  const f = host(t);
  const scanError = "S5.Q0: Scan abgebrochen";
  await f.first.answer(state(open(), { scanError }));
  const stop = f.$("mode").textContent;
  const error = f.$("scan-error").textContent;
  assert.equal(stop, "Modus: STOP");
  assert.ok(error.includes(scanError));
  assert.ok(f.allowed());
  const post = f.startAck();
  await post.answer(ackReply());
  assert.match(f.feedback(), /Quittierung vom Simulator bestätigt/i);
  assert.match(f.$("alarm-entry-1").textContent, /aktiv.*offen/i);
  assert.equal(f.gets().length, 1, "ACK selbst startet keinen Zustandspoll");
  await f.poll(state(acked(), { scanError }));
  assert.match(f.$("alarm-entry-1").textContent, /aktiv.*quittiert/i);
  assert.equal(f.$("mode").textContent, stop);
  assert.equal(f.$("scan-error").textContent, error);
  f.blockedClick();
  assert.deepEqual(f.calls.filter(({ options }) => options.method === "POST").map(({ path }) => path), [ACK_PATH]);
});

test("App: Entwurf/Konflikt, Statusfehler, versteckte Seite und STOP-POST entwerten alte GETs", async (t) => {
  const f = host(t);
  await f.first.answer(state(open()));
  assert.ok(f.allowed());
  const editor = f.$("editor"), initial = editor.value;
  const edit = (value) => { editor.value = value; editor.dispatchEvent(new Event("input")); };

  const startedBeforeEdit = f.startPoll();
  const status = f.$("alarm-status");
  assert.equal(status.getAttribute("data-confirmed"), "true");
  edit("S5.Q0 := TRUE;");
  assert.equal(f.allowed(), false);
  f.blockedClick();
  assert.match(f.$("draft").textContent, /ungespeicherte Änderungen/i);
  assert.equal(f.$("connection").textContent, "Simulator verbunden");
  assert.equal(status.getAttribute("data-confirmed"), "false");
  assert.match(status.textContent, /zuletzt bestätigten Stand/i);
  assert.doesNotMatch(status.textContent, /keine bestätigte Verbindung/i);
  assert.match(f.$("alarm-entry-1").textContent, /aktiv.*offen/i);
  edit(initial);
  await startedBeforeEdit.answer(state(open()));
  assert.equal(f.allowed(), false, "Rücknahme des Entwurfs reaktiviert keinen älteren GET");
  await f.poll(state(open()));
  assert.ok(f.allowed());

  edit("S5.Q0 := FALSE;");
  const other = state(open(ID_B), { project: { program: "S5.Q1 := TRUE;" } });
  await f.poll(other);
  assert.match(f.$("draft").textContent, /Serverprojekt geändert/);
  f.blockedClick();
  const beforeAdoption = f.lastConfirmation();
  const oldConflictGet = f.startPoll();
  await oldConflictGet.headers();
  assert.equal(oldConflictGet.reads, 1);
  assert.equal(f.$("discard").disabled, false);
  f.$("discard").click();
  assert.match(f.$("feedback").textContent, /Serverstand geladen/i);
  assert.equal(f.allowed(), false, "Entwurf verwerfen allein bestätigt keinen Alarmstatus");
  await oldConflictGet.body(other);
  assert.equal(f.lastConfirmation(), beforeAdoption, "Vor Konfliktübernahme gestarteter GET darf nicht bestätigen");
  assert.equal(f.allowed(), false);
  f.blockedClick();
  await f.poll(other);
  assert.ok(f.allowed());
  assert.match(f.$("alarm-project").textContent, new RegExp(ID_B));

  const beforeHide = f.startPoll();
  f.hidden(true);
  f.hidden(false);
  await beforeHide.answer(other);
  assert.equal(f.allowed(), false);
  await f.poll(other);
  assert.ok(f.allowed());

  const beforeWrite = f.startPoll();
  const stop = await f.expectPost("/api/mode", async () => {
    f.$("stop").click();
    assert.equal(f.allowed(), false, "Vor POST und während Warten auf alten GET entwertet");
    await beforeWrite.answer(other);
    assert.equal(f.allowed(), false);
  });
  assert.deepEqual(stop.payload, { mode: "STOP" });
  await stop.answer(other); // Selbst injiziertes alarm_status in einer POST-Antwort ist keine Freigabe.
  assert.equal(f.allowed(), false);
  await f.poll(other);
  assert.ok(f.allowed());
  await f.poll({ ...other, mode: "ungültig" });
  f.blockedClick();
  assert.equal(f.allowed(), false);
  await f.poll(other);
  assert.ok(f.allowed());
});

test("App: fehlendes, nicht initialisierbares oder fehlerhaftes optionales Modul stoppt Zustandspoll nicht", async (t) => {
  for (const option of [{ missing: true }, { fail: "mount" }, { fail: "sync" }]) {
    await t.test(option.fail ?? "Altinstallation", async (t) => {
      const f = host(t, option);
      await f.first.answer(state(undefined));
      assert.equal(f.$("connection").textContent, "Simulator verbunden");
      await f.poll(state(open(), { mode: "RUN" }));
      assert.equal(f.$("connection").textContent, "Simulator verbunden");
      assert.equal(f.$("mode").textContent, "Modus: RUN");
      assert.equal(f.mounts.length, option.missing ? 0 : 1);
      assert.equal(f.calls.some(({ path }) => path === ACK_PATH), false);
    });
  }
});
