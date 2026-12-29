"use strict";

const assert = require("node:assert/strict");
const { test } = require("node:test");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { htmlDocument } = require("./support/offline-dom.cjs");
const model = require("../../web/hmi-model.js");
const operator = require("../../web/hmi-operator.js");

const html = readFileSync(join(__dirname, "../..", "web/hmi-operator.html"), "utf8");
const { project } = JSON.parse(readFileSync(join(__dirname, "../..", "examples/symbolik.bedienung.hmi.json")));
const flush = () => new Promise(resolve => setImmediate(resolve));
const state = (changes = {}) => ({
  project, stations: [{ address: 5, inputs: 0, outputs: 0 }], mode: "STOP", scan_error: false, cycle_age_ns: 0,
  run_epoch: "a".repeat(32), ticket: "b".repeat(32),
  access: { name: "Test", role: "Leitung", can_run: true, inputs: ["Start"] }, ...changes,
});
function fixture() {
  let now = 0, wall = 1000, interval, next = 0;
  const timers = new Map(), calls = [];
  const { document } = htmlDocument(html);
  const create = document.createElement;
  document.createTextNode = text => String(text);
  document.createElement = tag => {
    const node = create(tag);
    node.prepend = child => node.replaceChildren(child, ...node.children.filter(other => other !== child));
    return node;
  };
  const events = new EventTarget();
  document.addEventListener = events.addEventListener.bind(events);
  const browser = Object.assign(new EventTarget(), {
    document, SentinelAlarms: require("../../web/alarms.js"),
    performance: { now: () => now }, Date: { now: () => wall },
    AbortSignal: { timeout(ms) { assert.equal(ms, 3000); return {}; } },
    setInterval(fn, ms) { interval = fn; assert.equal(ms, 750); },
    setTimeout(fn, ms) { timers.set(++next, { fn, at: now + ms }); return next; },
    clearTimeout(id) { timers.delete(id); },
    fetch(path, options) {
      assert.equal(options.cache, "no-store");
      assert.equal(options.redirect, "error");
      assert.equal(options.mode, "same-origin");
      return new Promise((resolve, reject) => {
        calls.push({ path, data: options.method === "POST" ? JSON.parse(options.body) : null,
          async answer(data, status = 200) { resolve({ ok: status === 200, status, json: async () => data }); await flush(); },
          async fail() { reject(new Error("Fixture")); await flush(); } });
      });
    },
  });
  const source = operator.mount(browser, model);
  const get = id => document.getElementById("op-" + id);
  return { calls, source, get, browser, poll: interval, alarm: id => document.getElementById("alarm-" + id),
    advance(delta, fire = true) {
      now += delta;
      wall += delta;
      if (fire) for (const [id, timer] of timers) if (timer.at <= now) { timers.delete(id); timer.fn(); }
    },
    jump(ms) { wall += ms; },
    review() { get("confirm").checked = true; get("confirm").dispatchEvent(new Event("change")); },
    hide(value) { document.hidden = value; events.dispatchEvent(new Event("visibilitychange")); },
  };
}

test("Zyklustakt: Abrufzeit und Dienstalter addieren, Überalterung sperrt auch ohne Timer", async () => {
  for (const age of [null, undefined, "1", false, 1.5, -1, 1500000000]) {
    assert.throws(() => operator.check(state({ cycle_age_ns: age }), model));
  }
  assert.throws(() => operator.check(state({ watchdog: true }), model));
  const f = fixture();
  f.advance(99);
  await f.calls[0].answer(state({ cycle_age_ns: 1400000000 }));
  f.review();
  assert.equal(f.get("run").disabled, false);
  f.advance(1, false);
  f.get("run").click();
  assert.equal(f.calls.length, 1);
  assert.equal(f.source.get(), null);
  f.poll();
  f.advance(100);
  await f.calls[1].answer(state({ cycle_age_ns: 1400000000 }));
  assert.equal(f.source.get(), null);
  assert.equal(f.get("stop").disabled, false);
});

test("Zyklustakt: Ausfall verwirft RUN-Prüfung, Rückkehr bleibt STOP, späte 503 ersetzt keinen STOP", async () => {
  const f = fixture();
  await f.calls[0].answer(state());
  f.review();
  f.poll();
  await f.calls[1].answer({ code: "CYCLE_TIMEOUT" }, 503);
  assert.match(f.get("status").textContent, /Zyklustakt ausgefallen/);
  assert.equal(f.get("confirm").checked, false);
  assert.equal(f.get("stop").disabled, false);
  assert.equal(f.source.get(), null);
  f.poll();
  await f.calls[2].answer(state({ run_epoch: "3".repeat(32), watchdog: true, scan_error: true }));
  assert.match(f.get("status").textContent, /STOP nach Taktausfall/);
  assert.equal(f.get("run").disabled, true);
  assert.equal(f.calls.length, 3);
  f.poll();
  f.get("stop").click();
  await f.calls[4].answer({ mode: "STOP" });
  await f.calls[3].answer({ code: "CYCLE_TIMEOUT" }, 503);
  assert.equal(f.get("result").textContent, "STOP bestätigt.");
  assert.doesNotMatch(f.get("status").textContent, /Zyklustakt ausgefallen/);
});

test("Operator: Anzeige und RUN sind an Rolle, Benutzer, aktuelles IW und bestätigten Stand gebunden", async () => {
  for (const patch of [
    { access: { ...state().access, name: "Andere" } },
    { run_epoch: "d".repeat(32) },
    { project: { ...project, program: "Lampe := FALSE;" } },
    { stations: [{ address: 5, inputs: 1, outputs: 0 }] },
    { scan_error: true },
    { access: { ...state().access, role: "Bedienung", can_run: false } },
  ]) {
    const f = fixture();
    await f.calls[0].answer(state());
    assert.equal(f.get("run").disabled, true);
    assert.equal(f.get("program").textContent, project.program);
    f.review();
    assert.equal(f.get("run").disabled, false);
    const p = f.poll();
    await f.calls[1].answer(state(patch));
    await p;
    assert.equal(f.get("confirm").checked, false);
    f.get("run").dispatchEvent(new Event("click"));
    assert.deepEqual(f.calls.filter(c => c.data), []);
  }
});

test("Operator: gleiche Bestätigung verwendet das jüngste Angebot, nie einen automatischen Start", async () => {
  const f = fixture();
  await f.calls[0].answer(state());
  f.review();
  const ticket = "c".repeat(32);
  f.poll();
  await f.calls[1].answer(state({ ticket }));
  assert.equal(f.get("run").disabled, false);
  f.get("run").click();
  assert.equal(f.calls[2].path, "/api/hmi/run");
  assert.deepEqual(f.calls[2].data, { ticket, confirmed: true });
  assert.equal(f.source.get(), null);
  assert.equal(f.get("confirm").checked, false);
  await f.calls[2].answer({ accepted: true });
  assert.equal(f.calls[3].path, "/api/hmi/state");
  assert.equal(f.source.get(), null);
  await f.calls[3].answer(state({ mode: "RUN", access: { ...state().access, can_run: false } }));
  assert.equal(f.source.get().mode, "RUN");
  assert.equal(f.get("confirm").disabled, true);
  assert.equal(f.calls.filter(c => c.data).length, 1);
});

test("Operator: kein Ticket im Bild, keine Freigabe für unbelegte Datenpunkte oder alte Abrufe", async () => {
  const f = fixture();
  const send = (...args) => f.source.setInput(...args);
  await f.calls[0].answer(state());
  const snap = f.source.get();
  assert.equal("ticket" in snap, false);
  for (const args of [["Lampe", true, 1], ["Start", 1, 1], ["Start", true, 0]]) send(...args);
  f.poll();
  send("Start", true, snap.readId);
  assert.equal(f.calls.length, 2);
  await f.calls[1].answer(state());
  send("Start", true, snap.readId);
  assert.equal(f.calls.length, 2);
  send("Start", true, f.source.get().readId);
  assert.deepEqual(f.calls[2].data, { ticket: state().ticket, symbol: "Start", value: true });
  assert.equal(f.calls[2].path, "/api/hmi/input");
  await f.calls[2].answer({}, 409);
  assert.match(f.get("result").textContent, /abgelehnt/);
  await f.calls[3].answer(state({ ticket: null, access: { name: "A", role: "Beobachtung", can_run: false, inputs: [] } }));
  send("Start", true, f.source.get().readId);
  assert.equal(f.calls.length, 4);
});

test("Operator: STOP hat Vorrang vor offenen Schreib- und Leseantworten, auch ohne Zuordnung", async () => {
  for (const previous of ["input", "get", "denied", "run"]) {
    const f = fixture();
    if (previous !== "get") await f.calls[0].answer(state(), previous === "denied" ? 403 : 200);
    if (previous === "input") f.source.setInput("Start", true, 1);
    if (previous === "run") { f.review(); f.get("run").click(); }
    const late = f.calls.at(-1);
    assert.equal(f.get("stop").disabled, false);
    f.get("stop").click();
    const stop = f.calls.at(-1);
    assert.equal(stop.path, "/api/hmi/stop");
    assert.deepEqual(stop.data, {});
    await stop.answer({ mode: "STOP" });
    await f.calls.at(-1).answer(state({ run_epoch: "c".repeat(32) }));
    if (previous !== "denied") await late.answer(previous === "get" ? state() : { accepted: true });
    assert.equal(f.source.get().runEpoch, "c".repeat(32));
    assert.equal(f.get("result").textContent, "STOP bestätigt.");
    assert.equal(f.get("run").disabled, true);
  }
});

test("Operator: 503 nach RUN oder STOP bestätigt keinen Modus und wiederholt keinen Auftrag", async () => {
  for (const action of ["run", "stop"]) {
    const f = fixture();
    await f.calls[0].answer(state());
    if (action === "run") f.review();
    f.get(action).click();
    assert.equal(f.calls[1].path, "/api/hmi/" + action);
    await f.calls[1].answer({ error: "Aktion eventuell ausgeführt. Simulatorzustand neu abrufen." }, 503);
    assert.match(f.get("result").textContent, /nicht bestätigt/);
    assert.doesNotMatch(f.get("result").textContent, /abgelehnt/);
    assert.equal(f.source.get(), null);
    assert.equal(f.get("run").disabled, true);
    assert.equal(f.get("stop").disabled, false);
    assert.equal(f.calls[2].path, "/api/hmi/state");
    const actual = action === "run" ? state({ watchdog: true, scan_error: true })
      : state({ mode: "RUN", access: { ...state().access, can_run: false } });
    await f.calls[2].answer(actual);
    assert.equal(f.get("mode").textContent, actual.mode);
    assert.equal(f.get("confirm").checked, false);
    assert.equal(f.calls.filter(c => c.data).length, 1);
  }
});

test("Operator: kein automatisches Wiederholen nach unbestätigter Eingabe oder STOP", async () => {
  for (const stop of [false, true]) {
    const f = fixture();
    await f.calls[0].answer(state());
    if (stop) f.get("stop").click(); else f.source.setInput("Start", true, 1);
    await f.calls[1].fail();
    assert.match(f.get("result").textContent, /nicht bestätigt/);
    await f.calls[2].answer(state());
    f.poll();
    assert.equal(f.calls.filter(c => c.data).length, 1);
    assert.equal(f.get("stop").disabled, false);
  }
});

test("Operator: 1500 ms inklusive GET, verzögerter Timer, Uhrwechsel, verdeckte Seite und Offline", async () => {
  for (const expire of [f => f.advance(1), f => f.advance(1, false), f => f.jump(1), f => f.jump(-1500),
    f => f.hide(true), f => f.browser.dispatchEvent(new Event("offline"))]) {
    const f = fixture();
    f.advance(1499);
    await f.calls[0].answer(state());
    assert.equal(f.source.get().readId, 1);
    f.review();
    expire(f);
    f.get("run").dispatchEvent(new Event("click"));
    assert.equal(f.source.get(), null);
    f.source.setInput("Start", true, 1);
    assert.equal(f.calls.length, 1);
    assert.equal(f.get("stop").disabled, false);
  }
  const f = fixture();
  f.hide(true);
  f.hide(false);
  await f.calls[0].answer(state());
  assert.equal(f.source.get(), null);
  f.poll();
  f.advance(1500);
  await f.calls[1].answer(state());
  assert.equal(f.source.get(), null);
});

test("Operator: widersprüchliche oder unvollständige Rechte, E/A und Projekte werden nicht angezeigt", async () => {
  const f = fixture();
  for (const patch of [
    { ticket: null }, { run_epoch: "bad" }, { access: null }, { mode: "RUN" }, { project: {} },
    { access: { ...state().access, inputs: ["Lampe"] } },
    { access: { ...state().access, role: "Beobachtung" } },
    { stations: [] }, { stations: [{ address: 5, inputs: 0, outputs: 1 }] },
  ]) {
    await f.calls.at(-1).answer(state(patch));
    assert.equal(f.source.get(), null);
    assert.equal(f.get("run").disabled, true);
    await flush();
    f.poll();
  }
});

test("Operator: während des Folgeabrufs keine scheinbar verfügbaren Befehle, STOP bleibt aktiv", async () => {
  const f = fixture();
  await f.calls[0].answer(state());
  f.review();
  const updates = [];
  f.source.subscribe(() => updates.push(f.source.get()?.refreshing));
  const pending = f.poll();
  assert.equal(f.get("run").disabled, true);
  assert.equal(f.get("stop").disabled, false);
  assert.equal(f.source.get().stations[0].inputs, 0);
  assert.deepEqual(updates, [true]);
  await f.calls[1].answer(state({ ticket: "c".repeat(32) }));
  await pending;
  assert.equal(f.get("run").disabled, false);
  assert.deepEqual(updates, [true, false]);
});

test("Operator: nach fremdem Neustart steht keine alte STOP-Bestätigung neben RUN", async () => {
  const f = fixture();
  await f.calls[0].answer(state());
  f.get("stop").click();
  await f.calls[1].answer({ mode: "STOP" });
  await f.calls[2].answer(state({ run_epoch: "d".repeat(32) }));
  assert.equal(f.get("result").textContent, "STOP bestätigt.");
  f.poll();
  await f.calls[3].answer(state({ mode: "RUN", run_epoch: "d".repeat(32),
    access: { ...state().access, can_run: false } }));
  assert.equal(f.get("mode").textContent, "RUN");
  assert.doesNotMatch(f.get("result").textContent, /STOP bestätigt/);
});

test("Operator: ein defektes Bild verhindert keinen STOP", async () => {
  const f = fixture();
  await f.calls[0].answer(state());
  f.source.subscribe(() => { throw new Error("Bild"); });
  f.get("stop").click();
  assert.equal(f.calls[1]?.path, "/api/hmi/stop");
  await f.calls[1].answer({ mode: "STOP" });
  assert.equal(f.get("stop").disabled, false);
  assert.equal(f.get("run").disabled, true);
});

test("Operator: geändertes IW während des Prüf-Häkchens und Ablauf während des Sendens", async () => {
  const f = fixture();
  await f.calls[0].answer(state());
  f.get("confirm").parentNode.dispatchEvent(new Event("pointerdown"));
  f.poll();
  await f.calls[1].answer(state({ stations: [{ address: 5, inputs: 1, outputs: 0 }] }));
  f.review();
  assert.equal(f.get("confirm").checked, false);
  assert.equal(f.get("run").disabled, true);
  f.review();
  f.source.subscribe(() => f.advance(1500, false));
  f.get("run").click();
  assert.match(f.get("result").textContent, /abgelaufen/);
  assert.equal(f.calls.filter(c => c.data).length, 0);
});

test("Operator: Abwahl bleibt lokal; Rollenwechsel und Lesefehler löschen die Freigabe", async () => {
  const f = fixture();
  await f.calls[0].answer(state());
  f.review();
  f.get("confirm").checked = false;
  f.get("confirm").dispatchEvent(new Event("change"));
  assert.equal(f.get("run").disabled, true);
  assert.equal(f.calls.length, 1);
  f.review();
  f.poll();
  await f.calls[1].answer({}, 403);
  assert.equal(f.get("confirm").checked, false);
  assert.equal(f.source.get(), null);
  assert.equal(f.get("stop").disabled, false);
  f.poll();
  await f.calls[2].answer(state({ ticket: null,
    access: { name: "Test", role: "Instandhaltung", can_run: false, inputs: [] } }));
  assert.equal(f.get("confirm").disabled, true);
  assert.deepEqual(f.source.get().inputs, []);
  assert.equal(f.calls.filter(c => c.data).length, 0);
});

function alarmState(role = "Instandhaltung", acknowledged = false) {
  const can_ack = ["Leitung", "Instandhaltung"].includes(role);
  const operate = ["Leitung", "Bedienung"].includes(role);
  return state({
    scan_error: true, ticket: operate ? "b".repeat(32) : null,
    access: { role, name: "Test", inputs: operate ? ["Start"] : [], can_run: role === "Leitung", can_ack },
    ack_ticket: can_ack && !acknowledged ? "c".repeat(32) : null,
    alarm_status: { version: 1, project_id: "d".repeat(32), capacity: 32, discarded: 0,
      revision: acknowledged ? 2 : 1,
      alarms: [{ kind: "SCAN_ERROR", seq: 1, active: true, acknowledged,
        raised_ms: 1234, ack_ms: acknowledged ? 2345 : null, cleared_ms: null }] },
  });
}

const receipt = { seq: 1, project_id: "d".repeat(32), revision: 2, acknowledged: true };

test("HMI-Alarm: nur Instandhaltung und Leitung, ausschließlich separates Angebot und eigene Route", async () => {
  for (const role of ["Leitung", "Instandhaltung", "Bedienung", "Beobachtung"]) {
    const f = fixture();
    const before = alarmState(role);
    await f.calls[0].answer(before);
    const button = f.alarm("ack-1");
    assert.equal(f.alarm("snapshot").hidden, false);
    assert.match(f.alarm("entry-1").textContent, /aktiv.*offen.*01\.01\.1970/);
    const allowed = before.access.can_ack;
    assert.equal(button.getAttribute("aria-disabled"), String(!allowed));
    button.click();
    button.click();
    if (!allowed) {
      assert.equal(f.calls.length, 1);
      continue;
    }
    assert.equal(f.calls.length, 2);
    assert.equal(f.calls[1].path, "/api/hmi/ack");
    assert.deepEqual(f.calls[1].data, { ticket: before.ack_ticket, project_id: receipt.project_id, revision: 1, seq: 1 });
    assert.equal(f.alarm("snapshot").hidden, true);
    assert.equal(f.get("stop").disabled, false);
    await f.calls[1].answer(receipt);
    assert.equal(f.alarm("snapshot").hidden, true);
    assert.equal(f.calls[2].path, "/api/hmi/state");
    await f.calls[2].answer(before); // veralteter GET trotz neuer Anfragenummer
    assert.equal(f.alarm("snapshot").hidden, true);
    button.click();
    f.poll();
    await f.calls[3].answer(alarmState(role, true));
    assert.equal(f.alarm("snapshot").hidden, false);
    assert.match(f.alarm("entry-1").textContent, /aktiv.*quittiert/);
    assert.match(f.get("status").textContent, /Scanfehler/);
    assert.equal(f.get("mode").textContent, "STOP");
    assert.equal(f.get("confirm").checked, false);
    assert.equal(f.calls.filter(c => c.data).length, 1);
  }
});

test("HMI-Alarm: Bestätigung gehört zur Instanz, nicht zur wiederverwendeten Nummer", async () => {
  for (const immediate of [false, true]) {
    const f = fixture();
    await f.calls[0].answer(alarmState());
    f.alarm("ack-1").click();
    await f.calls[1].answer(receipt);
    if (!immediate) {
      await f.calls[2].answer(alarmState("Instandhaltung", true));
      assert.match(f.get("result").textContent, /#1 bestätigt/);
      f.poll();
    }
    const other = alarmState();
    other.alarm_status.project_id = "e".repeat(32);
    await f.calls.at(-1).answer(other);
    assert.match(f.alarm("entry-1").textContent, /aktiv.*offen/);
    assert.doesNotMatch(f.get("result").textContent, /#1 bestätigt/);
    assert.equal(f.alarm("ack-1").getAttribute("aria-disabled"), "false");
  }
});

test("HMI-Alarm: auch nach Verdrängung muss die bestätigte Quittierung zur Revision passen", async () => {
  const f = fixture();
  await f.calls[0].answer(alarmState());
  f.alarm("ack-1").click();
  await f.calls[1].answer(receipt);
  const next = alarmState();
  const status = next.alarm_status;
  status.alarms = Array.from({ length: 32 }, (_, i) =>
    ({ ...status.alarms[0], seq: i + 2, active: i === 31 }));
  status.discarded = 1;
  status.revision = 65; // 33 Meldungen + 32 Behebungen, keine Quittierung.
  await f.calls[2].answer(next);
  assert.equal(f.alarm("snapshot").hidden, true);
  f.poll();
  await f.calls[3].answer({ ...next, alarm_status: { ...status, revision: 66 } });
  assert.equal(f.alarm("snapshot").hidden, false);
  assert.equal(f.alarm("ack-1"), null);
  assert.equal(f.alarm("list").children.length, 32);
  assert.equal(f.alarm("ack-33").getAttribute("aria-disabled"), "false");
});

test("HMI-Alarm: Rollenwechsel, Abruf, alte Taste und Ablauf ohne Timer erlauben kein Quittieren", async () => {
  const f = fixture();
  await f.calls[0].answer(alarmState());
  const button = f.alarm("ack-1");
  button.focus();
  button.dispatchEvent(new Event("pointerdown"));
  f.poll();
  assert.equal(button.getAttribute("aria-disabled"), "true");
  await f.calls[1].answer(alarmState("Leitung"));
  assert.equal(f.browser.document.activeElement, button);
  button.click();
  f.poll();
  button.click();
  await f.calls[2].answer(alarmState("Bedienung"));
  button.click();
  const next = alarmState();
  next.alarm_status.project_id = "e".repeat(32);
  f.poll();
  await f.calls[3].answer(next);
  assert.notEqual(button, f.alarm("ack-1"));
  button.click();
  f.advance(1500, false);
  f.alarm("ack-1").click();
  f.poll();
  await f.calls[4].answer(alarmState());
  assert.equal(f.alarm("snapshot").hidden, true);
  assert.equal(f.calls.filter(c => c.data).length, 0);
});

test("HMI-Alarm: fehlende Option, Berechtigung und fehlerhafte Alarme beeinträchtigen STOP nicht", async () => {
  for (const patch of [
    { alarm_status: undefined }, { alarm_status: null }, { alarm_status: { alarms: [] } },
    { ack_ticket: null }, { ack_ticket: "b".repeat(32) },
    { access: { ...alarmState("Leitung").access, can_ack: false } },
  ]) {
    const f = fixture();
    await f.calls[0].answer({ ...alarmState("Leitung"), ...patch });
    assert.equal(f.alarm("snapshot").hidden, true);
    assert.equal(f.get("mode").textContent, "STOP");
    f.get("stop").click();
    assert.equal(f.calls[1].path, "/api/hmi/stop");
  }
});

test("HMI-Alarm: verspätete Quittierantwort überschreibt STOP nicht", async () => {
  const f = fixture();
  await f.calls[0].answer(alarmState());
  f.alarm("ack-1").click();
  f.get("stop").click();
  assert.equal(f.calls[2].path, "/api/hmi/stop");
  await f.calls[2].answer({ mode: "STOP" });
  await f.calls[3].answer(alarmState());
  await f.calls[1].answer(receipt);
  assert.equal(f.get("result").textContent, "STOP bestätigt.");
  assert.equal(f.calls.length, 4);
  assert.equal(f.alarm("snapshot").hidden, false);
});

test("HMI-Alarm: unpassende Quittierantwort, Ablehnung und Ausfall, keine automatische Wiederholung", async () => {
  for (const response of [{ ...receipt, revision: 3 }, { ...receipt, seq: 2 },
    { ...receipt, acknowledged: false }, { accepted: true }, 403, 409, null]) {
    const f = fixture();
    await f.calls[0].answer(alarmState());
    f.alarm("ack-1").click();
    if (!response) await f.calls[1].fail();
    else await f.calls[1].answer(response, typeof response === "number" ? response : 200);
    assert.match(f.get("result").textContent, /nicht bestätigt|abgelehnt/);
    await f.calls[2].answer(alarmState());
    assert.equal(f.calls.length, 3);
    assert.equal(f.alarm("ack-1").getAttribute("aria-disabled"), "false");
  }
});

function recipeState(patch = {}) {
  return state({ recipe_token: "7".repeat(32), access: { ...state().access, can_recipe: true }, ...patch });
}

async function recipePanel(data = recipeState()) {
  const f = fixture();
  const { browser, source } = f;
  const r = id => browser.document.getElementById("recipes-" + id);
  require("../../web/recipes.js").mount(r("root"), require("../../web/recipe-model.js"), source, browser.SentinelRecipeBridge, browser);
  await f.calls[0].answer(data);
  const bytes = Uint8Array.from(readFileSync(join(__dirname, "../..", "examples/symbolik.recipes.json")));
  r("import-file").files = [{ name: "test.json", size: bytes.length, arrayBuffer: async () => bytes.buffer }];
  r("import-file").dispatchEvent(new Event("change"));
  await flush();
  assert.equal(r("import-accept").disabled, false);
  r("import-accept").click();
  r("select").value = "1";
  r("select").dispatchEvent(new Event("change"));
  r("preview").click();
  assert.equal(f.calls.length, 1);
  return { ...f, r };
}

test("HMI-Rezept: stabile Vorschau, frisches Einzelangebot und Bestätigung nur für STOP mit neuer Epoche", async () => {
  const f = await recipePanel();
  const { r } = f;
  assert.equal(r("apply").disabled, false);
  assert.match(r("diff").textContent, /FALSE → TRUE/);
  const first = f.source.get().recipeToken;
  assert.notEqual(first, recipeState().recipe_token);
  const p = f.poll();
  assert.equal(r("apply").disabled, true);
  r("apply").dispatchEvent(new Event("click"));
  assert.equal(f.calls.length, 2);
  const newer = recipeState({ recipe_token: "8".repeat(32) });
  await f.calls[1].answer(newer);
  await p;
  assert.equal(f.source.get().recipeToken, first);
  assert.equal(r("apply").disabled, false);
  f.review();
  r("apply").click();
  r("apply").click();
  assert.equal(f.calls.length, 3);
  assert.equal(f.calls[2].path, "/api/hmi/recipe");
  assert.deepEqual(f.calls[2].data, { confirmed: true, expected: project, inputs: [{ address: 5, inputs: 0 }],
    run_epoch: newer.run_epoch, recipe_token: newer.recipe_token, values: [{ name: "Start", value: true }] });
  assert.equal(f.source.get(), null);
  assert.equal(f.get("confirm").checked, false);
  const next = "c".repeat(32);
  await f.calls[2].answer({ accepted: true, mode: "STOP", run_epoch: next });
  assert.match(r("result").textContent, /im STOP bestätigt/);
  assert.equal(f.source.get(), null);
  await f.calls[3].answer(newer);
  assert.equal(f.source.get(), null, "vor der Übernahme abgelöste Epoche");
  f.poll();
  await f.calls[4].answer(recipeState({ run_epoch: next, stations: [{ address: 5, inputs: 1, outputs: 0 }] }));
  assert.equal(f.source.get().stations[0].inputs, 1);
  assert.equal(f.get("run").disabled, true);
  assert.equal(f.calls.filter(c => c.data).length, 1);
});

test("HMI-Rezept: Freigabe und durchgängige Bindung an Person, Stand, IW und Projekt", async () => {
  for (const patch of [
    { access: { ...recipeState().access, name: "Andere" } },
    { access: { ...recipeState().access, role: "Bedienung", can_run: false } },
    { access: { ...recipeState().access, can_recipe: false } }, { recipe_token: state().ticket },
    { recipe_token: null }, { scan_error: true }, { run_epoch: "d".repeat(32) },
    { project: { ...project, program: "Lampe := FALSE;" } },
    { stations: [{ address: 5, inputs: 2, outputs: 0 }] },
  ]) {
    const f = await recipePanel();
    assert.equal(f.r("apply").disabled, false);
    f.poll();
    await f.calls[1].answer(recipeState(patch));
    assert.equal(f.r("apply-preview").hidden, true);
    f.r("apply").dispatchEvent(new Event("click"));
    assert.equal(f.calls.length, 2);
  }
  for (const role of ["Instandhaltung", "Beobachtung"]) {
    const f = await recipePanel(recipeState({ ticket: null,
      access: { name: "Test", role, can_run: false, inputs: [], can_recipe: true } }));
    assert.equal(f.r("preview").disabled, true);
    assert.match(f.r("simulator-status").textContent, /Keine Berechtigung/);
  }
});

test("HMI-Rezept: Abbruch, Frist, Ablehnung, unklare Antworten und überholte Antwort nach STOP", async () => {
  for (const scenario of ["cancel", "expiry", "failed", "late", "unchanged", "run", "denied", "conflict"]) {
    const f = await recipePanel();
    if (scenario === "cancel") f.r("preview-cancel").click();
    if (scenario === "expiry") f.advance(1500, false);
    f.r("apply").dispatchEvent(new Event("click"));
    if (scenario === "expiry" || scenario === "cancel") {
      assert.equal(f.calls.length, 1);
      continue;
    }
    const answer = { accepted: true, mode: "STOP", run_epoch: "c".repeat(32) };
    if (scenario === "late") {
      f.get("stop").click();
      assert.equal(f.calls[2].path, "/api/hmi/stop");
      await f.calls[2].answer({ mode: "STOP" });
      await f.calls[3].answer(recipeState({ run_epoch: "d".repeat(32) }));
      await f.calls[1].answer(answer);
      assert.equal(f.get("result").textContent, "STOP bestätigt.");
    } else if (scenario === "failed") await f.calls[1].fail();
    else if (scenario === "denied" || scenario === "conflict") await f.calls[1].answer({}, scenario === "denied" ? 403 : 409);
    else await f.calls[1].answer(scenario === "run" ? { ...answer, mode: "RUN" } : { ...answer, run_epoch: state().run_epoch });
    assert.match(f.r("result").textContent, /unbestätigt/);
    if (scenario === "conflict") assert.match(f.get("result").textContent, /Tab.*vorprüfen/);
    assert.equal(f.calls.filter(c => c.path === "/api/hmi/recipe").length, 1);
  }
});
