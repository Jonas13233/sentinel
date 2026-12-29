"use strict";

const assert = require("node:assert/strict");
const { Blob } = require("node:buffer");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { test } = require("node:test");
const { createContext, runInContext } = require("node:vm");
const { htmlDocument } = require("./support/offline-dom.cjs");

const read = (file) => readFileSync(join(__dirname, "../..", file), "utf8");
const html = read("web/index.html");
const epochA = "a".repeat(32), epochB = "b".repeat(32), epochC = "c".repeat(32);
const tokenA = "1".repeat(32), tokenB = "2".repeat(32), tokenC = "3".repeat(32);
const { version: _version, ...example } = JSON.parse(read("examples/symbolik.json"));
const multi = {
  addresses: [5, 9, 3], program: "Lampe := Start AND Freigabe AND Betrieb;\n",
  symbols: [example.symbols[0], example.symbols[1],
    { name: "Freigabe", address: 9, port: "I", bit: 15 }, { name: "Betrieb", address: 9, port: "I", bit: 3 }],
};
const initial = [0x8002, 0x9008, 0xa5a5];
const result = [0x8003, 0x1008, 0xa5a5];
const values = [{ name: "Start", value: true }, { name: "Freigabe", value: false }, { name: "Betrieb", value: true }];
const flush = () => new Promise(setImmediate);

function stateOf(project, words, patch = {}) {
  const { addresses, version: _version, ...logic } = project;
  return { ...logic, stations: addresses.map((address, i) => ({ address, inputs: words[i], outputs: 0 })),
    mode: "STOP", cycle_ms: 0.125, run_epoch: epochA, recipe_token: tokenA, ...patch };
}
const state = (patch, words = initial) => stateOf(multi, words, patch);
const reply = (patch) => state({ run_epoch: epochB, recipe_token: tokenB, ...patch }, result);
function payloadFor(expected = multi, words = initial, selected = values) {
  return structuredClone({ expected, run_epoch: epochA, recipe_token: tokenA,
    inputs: expected.addresses.map((address, i) => ({ address, inputs: words[i] })), values: selected });
}

function deferred() {
  let resolve, reject;
  const promise = new Promise((ok, fail) => { resolve = ok; reject = fail; });
  return { promise, resolve, reject };
}

function lab(t, { panel = false, alarms = false } = {}) {
  const effects = [], requests = [], allowedPosts = [], intervals = [], timers = new Map(), deadlines = new WeakMap();
  let now = 0, timerId = 0;
  const forbid = (what) => () => { effects.push(what); throw new Error(`Nicht erlaubt: ${what}`); };
  const { document, root } = htmlDocument(html, forbid, forbid("Navigation/Download"));
  const $ = (id) => document.getElementById(id);
  const R = (id) => $(`recipes-${id}`);
  const docEvents = new EventTarget();
  Object.assign(document, {
    readyState: "loading", hidden: false, body: root.querySelector("body"),
    addEventListener: docEvents.addEventListener.bind(docEvents), dispatchEvent: docEvents.dispatchEvent.bind(docEvents),
    removeEventListener: docEvents.removeEventListener.bind(docEvents),
    querySelectorAll: (selector) => selector.split(/\s+/).reduce(
      (nodes, part) => nodes.flatMap((node) => node.querySelectorAll(part)), [root]),
  });
  document.querySelector = (selector) => document.querySelectorAll(selector)[0] ?? null;
  Object.defineProperty(document, "visibilityState", { get: () => document.hidden ? "hidden" : "visible" });
  document.body.classList = { contains: (name) => document.body.className.split(/\s+/).includes(name) };
  const element = Object.getPrototypeOf(root);
  element.removeAttribute = function (name) { this.attributes.delete(name); };
  element.setSelectionRange = function () {};

  const guards = Object.fromEntries(["XMLHttpRequest", "WebSocket", "WebTransport", "EventSource", "Worker",
    "SharedWorker", "Image", "open"].map((name) => [name, forbid(name)]));
  const panelGuards = { fetch: forbid("Panel-fetch"), setInterval: forbid("Panel-Poll"), setTimeout: forbid("Panel-Timer") };
  const browser = Object.assign(new EventTarget(), guards, panelGuards, {
    document, navigator: { onLine: true, sendBeacon: forbid("sendBeacon"), usb: { requestDevice: forbid("USB") },
      serial: { requestPort: forbid("Serial") } },
    confirm: forbid("Unerwartete Bestätigung"),
  });
  document.defaultView = browser;

  function setTimer(callback, delay) {
    assert.ok(Number.isFinite(delay) && delay >= 0);
    timers.set(++timerId, { callback, at: now + delay });
    return timerId;
  }
  function advance(ms, runTimers = true) {
    const end = now + ms;
    if (runTimers) {
      for (;;) {
        const earliest = [...timers].filter(([, timer]) => timer.at <= end).sort((a, b) => a[1].at - b[1].at)[0];
        if (!earliest) break;
        const [id, timer] = earliest;
        now = Math.max(now, timer.at);
        timers.delete(id);
        timer.callback();
      }
    }
    now = end;
  }
  function fetch(path, options) {
    const key = `${options.method} ${path}`;
    const hardware = key === "GET /api/hardware";
    const getState = key === "GET /api/state";
    if (!hardware && !getState && key !== allowedPosts.shift()) forbid(`Unerwarteter Request: ${key}`)();
    const head = deferred(), body = deferred();
    const call = {
      key, options, deadline: deadlines.get(options.signal), jsonReads: 0,
      payload: options.body === undefined ? undefined : JSON.parse(options.body),
      headers(status = 200) {
        head.resolve({ ok: status >= 200 && status < 300, status, headers: { get: () => null }, json() {
          call.jsonReads++;
          return body.promise;
        } });
        return flush();
      },
      async answer(data, status = 200) { await this.headers(status); await this.body(data); },
      body(data) { body.resolve(JSON.parse(JSON.stringify(data))); return flush(); },
    };
    requests.push(call);
    if (hardware) {
      return Promise.resolve({ ok: true, status: 200, json: async () => ({ active: false, stations: [], timestamp: null, message: "Offline" }) });
    }
    options.signal.addEventListener("abort", () => {
      if (call.jsonReads) body.reject(options.signal.reason);
      else head.reject(options.signal.reason);
    }, { once: true });
    return head.promise;
  }

  t.after(() => {
    assert.deepEqual(effects, [], "Kein echter oder unerwarteter Netz-, Geräte- oder Navigationszugriff");
    assert.deepEqual(allowedPosts, [], "Erwarteter POST wurde nicht gesendet");
  });
  const hostContext = createContext({ ...guards, window: browser, document, fetch, Blob,
    location: { hostname: "sentinel.invalid" }, performance: { now: () => now },
    Date: class extends Date { static now() { return 1_704_067_200_123 + now; } },
    AbortSignal: { timeout(ms) {
      const controller = new AbortController();
      deadlines.set(controller.signal, now + ms);
      setTimer(() => controller.abort(new DOMException("Virtueller Request-Timeout", "TimeoutError")), ms);
      return controller.signal;
    } },
    setTimeout: setTimer, clearTimeout: (id) => timers.delete(id),
    setInterval(callback, ms) { intervals.push({ callback, ms }); },
  });
  const scripts = root.querySelectorAll("script").map((script) => script.getAttribute("src"));
  const run = (context, script) => {
    assert.ok(scripts.includes(script), `${script} fehlt im ausgelieferten Simulator-HTML`);
    const file = `web/${script.replace(/^\//, "")}`;
    runInContext(read(file), context, { filename: file });
  };
  if (alarms) {
    element.prepend = function (...nodes) {
      const inserted = new Set(nodes);
      this.replaceChildren(...nodes, ...this.children.filter((child) => !inserted.has(child)));
    };
    // Echte Alarmansicht mit virtuellen Timern; window.fetch bleibt gesperrt.
    Object.assign(browser, { AbortController, setTimeout: setTimer, clearTimeout: (id) => timers.delete(id),
      performance: { now: () => now } });
    run(hostContext, "/alarms.js");
  }
  run(hostContext, "app.js");
  if (panel) {
    // Der echte Host behält sein Fetch; im Realm und auf window des echten Panels ist Fetch gesperrt.
    const panelContext = createContext({ ...guards, ...panelGuards, window: browser, document, TextEncoder, TextDecoder });
    const chain = ["bus-plan.js", "hmi-model.js", "recipe-model.js", "recipes.js"];
    const index = (name) => scripts.indexOf(name);
    assert.ok(index("app.js") < index("recipes.js") && chain.every((name, i) => i === 0 || index(chain[i - 1]) < index(name)));
    assert.equal(R("root").parentNode, R("panel"));
    for (const script of chain) run(panelContext, script);
    assert.equal(R("preview"), null, "Panel wartet auf DOMContentLoaded");
    document.readyState = "interactive";
    document.dispatchEvent(new Event("DOMContentLoaded"));
    assert.ok(R("preview"), "Tatsächlicher Auto-Mount im Simulator");
  }
  assert.deepEqual(requests.map(({ key }) => key), ["GET /api/state", "GET /api/hardware"]);
  assert.deepEqual(intervals.map(({ ms }) => ms), [750, 1000], "Kein eigener Rezept-Poll");
  const first = requests[0];
  const source = browser.SentinelSimulatorSnapshot;
  const get = () => structuredClone(source.get());
  const apply = (payload) => browser.SentinelRecipeBridge.apply(payload);
  const posts = () => requests.filter(({ key }) => key.startsWith("POST"));
  const gets = () => requests.filter(({ key }) => key === "GET /api/state");
  const tick = () => intervals.find(({ ms }) => ms === 750).callback();
  function startPoll(ms = 750) {
    advance(ms);
    const before = gets().length;
    tick();
    assert.equal(gets().length, before + 1, "Genau ein tatsächlicher Zustands-GET");
    return gets().at(-1);
  }
  function confirmAbsent() {
    const { mode, stations, readId, receivedAt, runEpoch, recipeToken } = get();
    assert.deepEqual({ mode, stations, readId, receivedAt, runEpoch, recipeToken }, {
      mode: null, stations: null, readId: null, receivedAt: null, runEpoch: null, recipeToken: null,
    }, "Kein HMI-/Rezept-Istwert ohne bestätigenden frischen GET");
  }
  function allow(path) { allowedPosts.push(`POST /api/${path}`); }
  async function sent(path, prior = 0) {
    await flush();
    assert.deepEqual(posts().slice(prior).map(({ key }) => key), [`POST /api/${path}`]);
    return posts().at(-1);
  }
  function hidden(value) {
    document.hidden = value;
    document.dispatchEvent(new Event("visibilitychange"));
  }
  async function importExample() {
    const file = Buffer.from(read("examples/symbolik.recipes.json"));
    R("import-file").files = [{ name: "symbolik.recipes.json", size: file.byteLength,
      arrayBuffer: async () => Uint8Array.from(file).buffer }];
    R("import-file").dispatchEvent(new Event("change"));
    await flush();
    assert.equal(R("import-preview").hidden, false, R("import-status").textContent);
    R("import-accept").click();
    R("select").value = "1";
    R("select").dispatchEvent(new Event("change"));
    assert.equal(R("select").selectedOptions[0].textContent, "Startsignal");
    assert.equal(posts().length, 0, "Import und Auswahl bleiben lokal");
  }
  return { $, R, first, source, get, apply, posts, gets, tick, advance, startPoll, confirmAbsent, allow, sent, hidden,
    importExample, activeElement: () => document.activeElement, offline(value) {
      browser.navigator.onLine = !value;
      browser.dispatchEvent(new Event(value ? "offline" : "online"));
    }, timeout(call) {
      assert.ok(call.deadline > now);
      advance(call.deadline - now);
      assert.equal(call.options.signal.aborted, true);
    }, async poll(data, ms) { await startPoll(ms).answer(data); } };
}

const monitorSuffix = " – aktuelles Eingangsabbild noch nicht durch GET bestätigt";
const recipeResponseNotice = "Serverantwort zur Rezeptübernahme" + monitorSuffix;
const recipeUnconfirmedNotice = "Rezeptübernahme unbestätigt" + monitorSuffix;

function checkMonitor(f, notice, { stations }) {
  const status = f.$("station-observation-status");
  assert.equal(status.parentNode, f.$("stationen"), "Bestätigungsstand steht direkt am E/A-Monitor");
  assert.equal(status.hidden, false);
  assert.equal(status.getAttribute("role"), "status");
  assert.equal(status.textContent, notice);
  for (const { address, inputs, outputs } of stations) {
    const card = f.$(`station-${address}`);
    assert.equal(card.querySelector(".station-status").textContent,
      notice ? "E/A-Werte nicht durch GET bestätigt" : "Im Simulator vorhanden");
    const inputBits = card.querySelectorAll("button");
    const outputBits = card.querySelectorAll("span");
    assert.equal(inputBits.length, 16);
    assert.equal(outputBits.length, 16);
    for (let bit = 0; bit < 16; bit++) {
      const input = (inputs >>> bit) & 1;
      const output = (outputs >>> bit) & 1;
      assert.equal(inputBits[bit].textContent, `I${bit}: ${notice ? "—" : input}`, `Station ${address}`);
      assert.equal(outputBits[bit].textContent, `Q${bit}: ${notice ? "—" : output}`, `Station ${address}`);
      assert.equal(inputBits[bit].getAttribute("aria-pressed"), notice ? null : String(Boolean(input)));
      assert.equal(outputBits[bit].dataset.active, notice ? undefined : String(Boolean(output)));
    }
  }
}

async function acceptRecipe(f, applied = reply()) {
  f.allow("recipe");
  const completion = f.apply(payloadFor());
  await (await f.sent("recipe")).answer(applied);
  assert.equal(await completion, true);
}

const postPaths = (f) => f.posts().map(({ key }) => key);

test("Bridge: exakter Klickstand, serialisierter POST und erst ein neuer GET bestätigt Beobachtungen", async (t) => {
  const f = lab(t);
  f.confirmAbsent();
  await f.first.answer(state());
  const before = f.get();
  assert.equal(before.mode, "STOP");
  assert.equal(before.recipeToken, tokenA);
  assert.equal(before.runEpoch, epochA);
  assert.deepEqual(before.stations, state().stations);

  const payload = payloadFor();
  const seen = [];
  const unsubscribe = f.source.subscribe(() => seen.push(f.get()));
  f.allow("recipe");
  const completion = f.apply(payload);
  f.confirmAbsent();
  // Der Aufrufer ändert seine Objekte vor der await-Grenze im Host.
  payload.expected.program = "Lampe := FALSE;\n";
  payload.inputs[0].inputs = 0;
  payload.values[0].value = false;
  payload.run_epoch = epochC;
  payload.recipe_token = tokenB;
  const call = await f.sent("recipe");
  assert.deepEqual(call.payload, payloadFor());
  assert.equal(call.options.headers["Content-Type"], "application/json");
  assert.equal(call.options.mode, "same-origin");
  assert.equal(call.options.redirect, "error");
  assert.equal(await f.apply(payloadFor()), false, "Kein konkurrierendes Rezept");
  f.tick();
  assert.equal(f.gets().length, 1, "GET und Rezept-POST überlappen nicht");
  assert.equal(f.$("run").disabled, true, "Kein RUN während Rezept-POST");
  assert.equal(f.$("stop").disabled, false, "STOP bleibt bedienbar");

  await call.answer(reply());
  assert.equal(await completion, true);
  f.confirmAbsent(); // Auch ein gültiges Token aus der POST-Antwort ist keine Freigabe.
  assert.ok(seen.length && seen.every(({ recipeToken, stations }) => recipeToken === null && stations === null));
  assert.equal(f.gets().length, 1, "Erfolg ist kein eigener GET oder Retry");
  assert.equal(await f.apply(payloadFor()), false);
  await f.poll(reply());
  assert.equal(f.get().recipeToken, tokenB);
  assert.equal(f.get().runEpoch, epochB);
  assert.ok(f.get().readId > before.readId);
  assert.deepEqual(f.get().stations, reply().stations);
  unsubscribe();
  assert.equal(await f.apply(payloadFor()), false, "Kein stilles Ersetzen der alten Epoche oder des alten Tokens");
  f.allow("mode");
  f.$("run").click();
  const run = await f.sent("mode", 1);
  assert.deepEqual(run.payload, { mode: "RUN", expected: multi, run_epoch: epochB });
  await run.answer(reply({ mode: "RUN", run_epoch: epochC, recipe_token: undefined }));
  f.confirmAbsent();
});

test("E/A-Monitor: Rezeptantwort bleibt bis zum frischen passenden GET als unbestätigt markiert", async (t) => {
  const f = lab(t);
  const before = state();
  await f.first.answer(before);
  checkMonitor(f, "", before);

  f.allow("recipe");
  const completion = f.apply(payloadFor());
  const post = await f.sent("recipe");
  checkMonitor(f, "Rezeptübernahme angefragt" + monitorSuffix, before);
  f.confirmAbsent();
  const applied = reply();
  await post.answer(applied);
  assert.equal(await completion, true);
  assert.equal(f.gets().length, 1, "Noch kein GET nach der tatsächlichen Rezeptantwort");
  checkMonitor(f, recipeResponseNotice, applied);
  f.confirmAbsent();

  const mismatch = f.startPoll();
  await mismatch.headers();
  assert.equal(mismatch.jsonReads, 1);
  checkMonitor(f, recipeResponseNotice, applied);
  f.confirmAbsent();
  await mismatch.body(before); // Ein neuer GET mit der alten Epoche reicht nicht.
  checkMonitor(f, recipeResponseNotice, before);

  const late = f.startPoll();
  f.advance(1500);
  await late.answer(applied);
  checkMonitor(f, recipeResponseNotice, applied);
  f.confirmAbsent();
  await f.poll(reply({ scan_error: "Offline-Fixture" }));
  checkMonitor(f, recipeResponseNotice, applied);
  await f.startPoll().answer({ error: "Offline-Fixture" }, 503);
  checkMonitor(f, recipeResponseNotice, applied);
  f.confirmAbsent();

  // Der passende GET bestätigt das aktuelle Bild, nicht die historischen Bits der POST-Antwort.
  const observed = state({ run_epoch: epochB, recipe_token: tokenC }, [0x8002, result[1], result[2]]);
  observed.stations[0].outputs = 0x8001;
  await f.poll(observed);
  checkMonitor(f, "", observed);
  assert.deepEqual(f.get().stations, observed.stations);
  assert.equal(f.get().recipeToken, tokenC);
  assert.deepEqual(f.posts().map(({ key }) => key), ["POST /api/recipe"]);
});

test("E/A-Monitor: I0 bleibt ohne GET gesperrt, auch bei direkt ausgelöstem Klickhandler", async (t) => {
  const f = lab(t);
  await f.first.answer(state());
  const inputs = () => f.$("station-5").querySelectorAll("button");
  const modes = () => [f.$("run").disabled, f.$("stop").disabled];
  assert.equal(inputs()[0].disabled, false);
  assert.deepEqual(modes(), [false, false]);

  await acceptRecipe(f);
  assert.equal(inputs()[0].textContent, "I0: —");
  inputs()[0].dispatchEvent(new Event("click")); // Umgeht die Sperre des nativen .click().
  await flush();
  assert.deepEqual(postPaths(f), ["POST /api/recipe"], "Der Handler darf keinen Input-POST senden");
  for (const { address } of state().stations) {
    assert.ok(f.$(`station-${address}`).querySelectorAll("button").every(({ disabled }) => disabled));
  }
  assert.deepEqual(modes(), [false, false], "Keine zusätzliche Sperre für RUN oder STOP");
  assert.equal(f.gets().length, 1, "Kein impliziter GET durch den gesperrten Klick");

  await f.poll(reply());
  assert.equal(inputs()[0].textContent, "I0: 1");
  assert.equal(inputs()[0].disabled, false);
  assert.deepEqual(modes(), [false, false]);
  f.allow("input");
  inputs()[0].click();
  const input = await f.sent("input", 1);
  assert.deepEqual(input.payload, { address: 5, bit: 0, value: false,
    if_current: { run_epoch: epochB, mode: "STOP", inputs: result[0] } }, "Schaltet anhand des GET, nicht anhand eines Blindwerts");
  await input.answer(state({ run_epoch: epochB }, [result[0] & ~1, result[1], result[2]]));
});

test("E/A-Monitor: externer STOP oder RUN gibt das aktuelle Abbild statt des historischen POST-Abbilds frei", async (t) => {
  for (const [label, mode, run_epoch, recipe_token] of [
    ["Externer STOP mit neuer Epoche", "STOP", epochC, tokenC],
    ["Externer STOP ohne neues Rezept-Token", "STOP", epochC, undefined],
    ["Externer RUN in der Rezept-Epoche", "RUN", epochB, undefined],
  ]) {
    await t.test(label, async (sub) => {
      const f = lab(sub);
      await f.first.answer(state());
      await acceptRecipe(f);
      checkMonitor(f, recipeResponseNotice, reply());
      f.confirmAbsent();

      const observed = state({ mode, run_epoch, recipe_token }); // I0 ist wieder 0, nicht 1 wie im POST.
      if (mode === "RUN") observed.stations[0].outputs = 0x8001;
      await f.poll(observed);
      checkMonitor(f, "", observed);
      const snapshot = f.get();
      assert.deepEqual(snapshot.stations, observed.stations);
      assert.equal(snapshot.mode, mode);
      assert.equal(snapshot.runEpoch, run_epoch);
      assert.equal(snapshot.recipeToken, recipe_token ?? null);
      assert.deepEqual(postPaths(f), ["POST /api/recipe"]);
    });
  }
});

test("E/A-Monitor: neue Projektinstanz löst die Rezept-Epoche ab, ohne Entwurf oder Alarmbindung zu übergehen", async (t) => {
  const oldId = "4".repeat(32), newId = "5".repeat(32);
  const alarm = (project_id) => ({ version: 1, project_id, capacity: 32, discarded: 0, revision: 2,
    alarms: [{ seq: 1, kind: "SCAN_ERROR", active: false, acknowledged: false, raised_ms: null, cleared_ms: null, ack_ms: null }] });
  const updated = { ...multi, addresses: [5, 9], program: "Lampe := Freigabe AND Betrieb;\n" };
  for (const [label, project, localEdit] of [
    ["Inhaltsgleiche Neuinstallation", multi, false],
    ["Geänderter Serverstand bei sauberem Entwurf", updated, false],
    ["Geänderter Serverstand bei abweichendem Entwurf", updated, true],
  ]) {
    await t.test(label, async (sub) => {
      const f = lab(sub, { alarms: true });
      const status = f.$("alarm-status");
      await f.first.answer(state({ alarm_status: alarm(oldId) }));
      assert.equal(status.getAttribute("data-confirmed"), "true");
      const oldAck = f.$("alarm-ack-1");
      assert.equal(oldAck.getAttribute("aria-disabled"), "false");
      await acceptRecipe(f, reply({ alarm_status: alarm(newId) }));
      assert.equal(status.getAttribute("data-confirmed"), "false", "Auch ein mitgelieferter Alarmstatus aus dem POST bindet nicht neu");

      const editor = f.$("editor");
      const draft = "Lampe := FALSE;\n";
      if (localEdit) {
        editor.value = draft;
        editor.dispatchEvent(new Event("input"));
      }
      const observed = stateOf(project, initial, { run_epoch: epochC, recipe_token: tokenC, alarm_status: alarm(newId) });
      await f.poll(observed);
      checkMonitor(f, "", observed);
      if (project === updated) assert.equal(f.$("station-3"), null);
      if (localEdit) {
        assert.equal(editor.value, draft);
        assert.match(f.$("draft").textContent, /Serverprojekt geändert/);
        assert.equal(f.$("run").disabled, true, "RUN bleibt im Entwurfskonflikt gesperrt");
        assert.equal(f.$("discard").disabled, false);
        f.confirmAbsent();
        assert.equal(status.getAttribute("data-confirmed"), "false");
        assert.match(f.$("alarm-project").textContent, new RegExp(oldId));
        assert.equal(oldAck.getAttribute("aria-disabled"), "true");
      } else {
        assert.equal(editor.value, project.program);
        assert.deepEqual(f.get().project, project);
        assert.deepEqual(f.get().stations, observed.stations);
        assert.equal(f.get().runEpoch, epochC);
        assert.equal(f.get().recipeToken, tokenC);
        assert.equal(status.getAttribute("data-confirmed"), "true");
        assert.match(f.$("alarm-project").textContent, new RegExp(newId));
        assert.notEqual(f.$("alarm-ack-1"), oldAck, "Gleiche Alarmnummer ist kein ACK für die alte Instanz");
        assert.equal(f.$("alarm-ack-1").getAttribute("aria-disabled"), "false");
      }
      oldAck.dispatchEvent(new Event("click"));
      await flush();
      assert.deepEqual(postPaths(f), ["POST /api/recipe"]);
    });
  }
});

test("HMI/Rezept: vom Monitor abgelehnte GETs veröffentlichen bis zur neuen Bestätigung weder Istwerte noch Token", async (t) => {
  const f = lab(t);
  await f.first.answer(state());
  await acceptRecipe(f);
  f.confirmAbsent();
  const seen = [];
  const unsubscribe = f.source.subscribe(() => seen.push(f.get()));
  t.after(unsubscribe);

  const rejected = state({ run_epoch: epochA, recipe_token: tokenC }, [0x8001, 0x1000, 0xa5a4]);
  rejected.stations[0].outputs = 0xffff;
  await f.poll(rejected);
  checkMonitor(f, recipeResponseNotice, rejected);
  f.confirmAbsent();
  const stalePayload = payloadFor(multi, rejected.stations.map(({ inputs }) => inputs));
  stalePayload.recipe_token = tokenC;
  assert.equal(await f.apply(stalePayload), false, "Auch ein passender Rezeptauftrag für den Alt-GET bleibt gesperrt");

  const oldRun = { ...rejected, mode: "RUN", recipe_token: undefined };
  await f.poll(oldRun);
  checkMonitor(f, recipeResponseNotice, oldRun);
  f.confirmAbsent(); // Ein Moduswechsel macht die ausdrücklich abgelöste Klick-Epoche nicht wieder gültig.

  const late = f.startPoll();
  await late.headers();
  f.advance(1500);
  await late.body(reply({ recipe_token: tokenC }));
  checkMonitor(f, recipeResponseNotice, reply());
  f.confirmAbsent();

  for (const rejected of [reply({ run_epoch: undefined, recipe_token: tokenC }),
    reply({ scan_error: "Offline-Fixture", recipe_token: tokenC }),
    state({ run_epoch: epochB, recipe_token: tokenC }, [0x10000, result[1], result[2]])]) {
    await f.poll(rejected);
    checkMonitor(f, recipeResponseNotice, rejected);
    f.confirmAbsent();
  }
  assert.ok(seen.every(({ mode, stations, readId, receivedAt, runEpoch, recipeToken }) =>
    [mode, stations, readId, receivedAt, runEpoch, recipeToken].every((value) => value === null)),
    "Auch kurzzeitige Freigaben an Snapshot-Abonnenten sind unzulässig");

  const observed = state({ run_epoch: epochB, recipe_token: tokenC });
  await f.poll(observed);
  checkMonitor(f, "", observed);
  assert.deepEqual(f.get().stations, observed.stations);
  assert.equal(f.get().recipeToken, tokenC);
  assert.equal(seen.at(-1)?.recipeToken, tokenC, "Erst der akzeptierte GET veröffentlicht das neue Token");
  assert.deepEqual(postPaths(f), ["POST /api/recipe"], "Keine impliziten Wiederholungen oder Eingangsänderungen");
});

test("Monitor/HMI/Rezept: nach A → B → C bleiben beide abgelösten Epochen gesperrt", async (t) => {
  const f = lab(t);
  const previousA = state(), previousB = reply();
  await f.first.answer(previousA);
  await acceptRecipe(f, previousB);
  await f.poll(previousB);
  assert.equal(f.get().recipeToken, tokenB);
  assert.equal(f.get().runEpoch, epochB);

  const second = payloadFor(multi, result, values.map(({ name, value }) => ({ name, value: !value })));
  Object.assign(second, { run_epoch: epochB, recipe_token: tokenB });
  const current = state({ run_epoch: epochC, recipe_token: tokenC }, [0x8002, 0x9000, 0xa5a5]);
  f.allow("recipe");
  const completion = f.apply(second);
  const post = await f.sent("recipe", 1);
  assert.deepEqual(post.payload, second);
  await post.answer(current);
  assert.equal(await completion, true);
  f.confirmAbsent();

  const seen = [];
  t.after(f.source.subscribe(() => seen.push(f.get())));
  function checkCurrent(afterReadId = 0) {
    checkMonitor(f, "", current);
    const snapshot = f.get();
    assert.deepEqual(snapshot.stations, current.stations);
    assert.equal(snapshot.mode, "STOP");
    assert.equal(snapshot.runEpoch, epochC);
    assert.equal(snapshot.recipeToken, tokenC);
    assert.ok(snapshot.readId > afterReadId, "C braucht einen neuerlichen bestätigten GET");
    assert.deepEqual(seen.at(-1), snapshot);
    return snapshot.readId;
  }
  await f.poll(current);
  let confirmed = checkCurrent();

  for (const [label, stale] of [["A", previousA], ["B", previousB]]) {
    const delayed = f.startPoll();
    await delayed.headers();
    assert.equal(delayed.jsonReads, 1);
    const start = seen.length;
    await delayed.body(stale); // HTTP 200, gültiger STOP-Stand und Token, aber eine abgelöste Epoche.
    f.confirmAbsent();
    const notice = f.$("station-observation-status").textContent;
    assert.match(notice, /nicht durch GET bestätigt/, `Alt-GET aus ${label} bestätigt den Monitor nicht`);
    checkMonitor(f, notice, stale);

    const staleClick = payloadFor(multi, stale.stations.map(({ inputs }) => inputs));
    Object.assign(staleClick, { run_epoch: stale.run_epoch, recipe_token: stale.recipe_token });
    assert.equal(await f.apply(staleClick), false, `Keine Rezeptfreigabe für ${label}`);
    const fresh = f.startPoll();
    await fresh.headers();
    f.confirmAbsent();
    assert.ok(seen.slice(start).every(({ mode, stations, readId, receivedAt, runEpoch, recipeToken }) =>
      [mode, stations, readId, receivedAt, runEpoch, recipeToken].every((value) => value === null)),
    `Keine kurzzeitige Freigabe an Snapshot-Abonnenten nach Alt-GET aus ${label}`);
    await fresh.body(current);
    confirmed = checkCurrent(confirmed);
  }
  assert.deepEqual(postPaths(f), ["POST /api/recipe", "POST /api/recipe"], "Keine weiteren POSTs, auch kein RUN oder STOP");
});

test("Bridge: nach Rezept-Timeout gibt ein echter GET die weiterhin gültige vorige Epoche frei", async (t) => {
  const f = lab(t);
  await f.first.answer(state());
  f.allow("recipe");
  const completion = f.apply(payloadFor());
  const post = await f.sent("recipe");
  await post.headers();
  assert.equal(post.jsonReads, 1, "Timeout umfasst auch die Verarbeitung des Antwortkörpers");
  f.timeout(post);
  assert.equal(await completion, false);
  assert.equal(f.gets().length, 2, "Nach dem Timeout nur ein neuer Zustands-GET");
  const read = f.gets().at(-1);
  await post.body(reply()); // Die verspätete 2xx-Antwort darf weder Abbild noch Epoche freigeben.
  checkMonitor(f, recipeUnconfirmedNotice, state());
  f.confirmAbsent();

  const observed = state({ recipe_token: tokenC }, [0x8000, 0x9008, 0xa5a5]);
  await read.answer(observed);
  checkMonitor(f, "", observed);
  assert.deepEqual(f.get().stations, observed.stations);
  assert.equal(f.get().runEpoch, epochA);
  assert.equal(f.get().recipeToken, tokenC);
  assert.deepEqual(postPaths(f), ["POST /api/recipe"]);
});

test("Bridge: laufender GET inklusive JSON-Verarbeitung lehnt sofort ohne Senden ab", async (t) => {
  const f = lab(t);
  await f.first.answer(state());
  const get = f.startPoll();
  await get.headers();
  assert.equal(get.jsonReads, 1);
  const notFinished = Symbol("wartet auf laufenden GET");
  assert.equal(await Promise.race([f.apply(payloadFor()), flush().then(() => notFinished)]), false);
  assert.equal(f.get().recipeToken, tokenA, "Ein zuvor frischer GET kann noch für die Anzeige dienen");
  await get.body(state({ recipe_token: tokenB }));
  assert.equal(f.get().recipeToken, tokenB);
  assert.equal(await f.apply(payloadFor()), false);
  assert.deepEqual(f.posts(), []);
});

test("Bridge: Form, Projekt, Epoche, Token, Eingangsabbild und BOOL-Liste vor dem Senden prüfen", async (t) => {
  const f = lab(t);
  await f.first.answer(state());
  for (const [label, change] of [
    ["Payload-Zusatzfeld", (p) => { p.mode = "STOP"; }],
    ["ST-Text", (p) => { p.expected.program += "\n"; }],
    ["Stationsreihenfolge des Projekts", (p) => p.expected.addresses.reverse()],
    ["Symbolreihenfolge", (p) => p.expected.symbols.reverse()],
    ["Schreibweise im Projekt", (p) => { p.expected.symbols[0].name = "start"; }],
    ["zusätzliches Symbolfeld", (p) => { p.expected.symbols[0].value = true; }],
    ["alte Epoche", (p) => { p.run_epoch = epochC; }],
    ["altes Token", (p) => { p.recipe_token = tokenB; }],
    ["Station fehlt", (p) => p.inputs.pop()],
    ["Stationsreihenfolge der Eingänge", (p) => p.inputs.reverse()],
    ["unbenanntes Bit im erwarteten Wort", (p) => { p.inputs[2].inputs ^= 1; }],
    ["BOOL statt uint16", (p) => { p.inputs[0].inputs = true; }],
    ["Ausgangswert als Zusatzfeld", (p) => { p.inputs[0].outputs = 0; }],
    ["fehlender Eingang", (p) => p.values.pop()],
    ["Lücke statt eines Listeintrags", (p) => { delete p.values[0]; }],
    ["doppelter Eingang", (p) => { p.values[1].name = "Start"; }],
    ["direkter Operand", (p) => { p.values[0].name = "S5.I0"; }],
    ["Ausgang", (p) => { p.values[0].name = "Lampe"; }],
    ["Schreibweise des Werts", (p) => { p.values[0].name = "start"; }],
    ["Zahl statt BOOL", (p) => { p.values[0].value = 1; }],
  ]) {
    const changed = payloadFor();
    change(changed);
    assert.equal(await f.apply(changed), false, label);
  }
  assert.equal(f.get().recipeToken, tokenA, "Lokal abgelehnte Aufträge verbrauchen keine Beobachtung");
  assert.deepEqual(f.posts(), []);
});

test("Bridge: Entwurf, Sichtbarkeit, Offline und abgelaufene GET-Frische sperren die Übernahme", async (t) => {
  const f = lab(t);
  await f.first.answer(state());
  const editor = f.$("editor");
  function edit(program) { editor.value = program; editor.dispatchEvent(new Event("input")); }
  edit(multi.program + "\n");
  assert.equal(await f.apply(payloadFor()), false);
  f.confirmAbsent();
  edit(multi.program);
  assert.equal(await f.apply(payloadFor()), false, "Rückkehr zum gleichen Entwurf reaktiviert keinen alten GET");
  await f.poll(state());
  f.hidden(true);
  f.confirmAbsent();
  assert.equal(await f.apply(payloadFor()), false);
  f.hidden(false);
  f.confirmAbsent();
  await f.poll(state());
  f.offline(true);
  assert.equal(await f.apply(payloadFor()), false);
  await f.poll(state());
  assert.equal(f.get().recipeToken, null, "Browser offline, trotz antwortendem lokalen GET");
  assert.equal(await f.apply(payloadFor()), false);
  f.offline(false);
  await f.poll(state());
  assert.equal(f.get().recipeToken, tokenA);
  f.advance(1500, false); // Auch wenn der Ablauf-Timer verspätet ausgeführt wird.
  f.confirmAbsent();
  assert.equal(await f.apply(payloadFor()), false);
  const late = f.startPoll(0);
  f.advance(1500);
  await late.answer(state());
  f.confirmAbsent(); // Die Frist zählt ab GET-Start, nicht ab Eingang der Antwort.
  assert.equal(await f.apply(payloadFor()), false);
  assert.deepEqual(f.posts(), []);
});

test("Bridge: bestehender Input-POST hat Vorrang und kann kein Rezept-Token bestätigen", async (t) => {
  const f = lab(t);
  await f.first.answer(state());
  f.allow("input");
  f.$("station-5").querySelector("button").click();
  const input = await f.sent("input");
  assert.deepEqual(input.payload, { address: 5, bit: 0, value: true,
    if_current: { run_epoch: epochA, mode: "STOP", inputs: initial[0] } }, "Prüft den angezeigten Stand ohne Rezept-Token");
  assert.equal(await f.apply(payloadFor()), false);
  f.confirmAbsent();
  const changed = state({ recipe_token: tokenB }, [result[0], initial[1], initial[2]]);
  await input.answer(changed);
  f.confirmAbsent();
  assert.equal(await f.apply(payloadFor()), false);
  await f.poll(changed);
  assert.equal(f.get().recipeToken, tokenB);
  assert.equal(await f.apply(payloadFor()), false);
  assert.deepEqual(f.posts().map(({ key }) => key), ["POST /api/input"]);
});

test("STOP gewinnt noch vor dem Rezept-POST; STOP benötigt keine Epoche", async (t) => {
  const f = lab(t);
  await f.first.answer(state());
  const completion = f.apply(payloadFor());
  f.allow("mode");
  assert.equal(f.$("stop").disabled, false);
  f.$("stop").click();
  const stop = await f.sent("mode");
  assert.equal(await completion, false);
  assert.deepEqual(stop.payload, { mode: "STOP" });
  f.confirmAbsent();
  await stop.answer(state({ run_epoch: epochB, recipe_token: tokenB }));
  f.confirmAbsent();
  assert.deepEqual(f.posts().map(({ key }) => key), ["POST /api/mode"]);
});

test("Rezept-POST-Timeout: STOP bleibt bedienbar und folgt genau einmal, kein Retry und keine Bestätigung aus Spätantwort", async (t) => {
  const f = lab(t);
  await f.first.answer(state());
  f.allow("recipe");
  const completion = f.apply(payloadFor());
  const call = await f.sent("recipe");
  assert.equal(f.$("stop").disabled, false);
  f.$("stop").click();
  f.$("stop").click();
  f.$("run").click();
  await flush();
  assert.equal(f.posts().length, 1, "STOP wartet auf den Browser-Ausgang des einzelnen laufenden POST");
  f.confirmAbsent();

  f.allow("mode");
  f.timeout(call);
  const stop = await f.sent("mode", 1);
  assert.equal(await completion, false);
  assert.deepEqual(stop.payload, { mode: "STOP" });
  await call.answer(reply());
  f.confirmAbsent();
  checkMonitor(f, recipeUnconfirmedNotice, state());
  // Timeout ist kein Rollback: STOP und der folgende echte GET können das schon angewandte Bild melden.
  const afterStop = reply({ run_epoch: epochC, recipe_token: undefined });
  await stop.answer(afterStop);
  f.confirmAbsent();
  checkMonitor(f, recipeUnconfirmedNotice, afterStop);
  await f.poll({ ...afterStop, recipe_token: tokenC });
  checkMonitor(f, "", afterStop);
  assert.deepEqual(f.get().stations, afterStop.stations);
  assert.equal(f.get().runEpoch, epochC);
  assert.equal(f.get().recipeToken, tokenC);
  assert.deepEqual(f.posts().map(({ key }) => key), ["POST /api/recipe", "POST /api/mode"]);
});

test("Bridge: nur passende Erfolgsantworten bestätigen eine Übernahme", async (t) => {
  for (const [label, body, status] of [
    ["HTTP-Konflikt", reply(), 409],
    ["RUN", reply({ mode: "RUN" })],
    ["Scanfehler im STOP", reply({ scan_error: "Offline-Fixture" })],
    ["alte Epoche", reply({ run_epoch: epochA })],
    ["fehlende Epoche", reply({ run_epoch: undefined })],
    ["ungültige Epoche", reply({ run_epoch: "B".repeat(32) })],
    ["anderes ST-Projekt", reply({ program: `${multi.program}\n` })],
    ["andere Symbolreihenfolge", reply({ symbols: [...multi.symbols].reverse() })],
    ["Station fehlt", reply({ stations: reply().stations.slice(0, -1) })],
    ["andere Stationsreihenfolge", reply({ stations: reply().stations.reverse() })],
    ["benanntes Bit nicht gesetzt", state({ run_epoch: epochB, recipe_token: tokenB })],
    ["unbenanntes Bit verloren", state({ run_epoch: epochB, recipe_token: tokenB }, [result[0] & 0x7fff, result[1], result[2]])],
    ["Teilantwort", { mode: "STOP", run_epoch: epochB }],
  ]) {
    await t.test(label, async (sub) => {
      const f = lab(sub);
      await f.first.answer(state());
      f.allow("recipe");
      const completion = f.apply(payloadFor());
      await (await f.sent("recipe")).answer(body, status);
      assert.equal(await completion, false);
      f.confirmAbsent();
      checkMonitor(f, recipeUnconfirmedNotice, state());
      assert.equal(f.$("editor").value, multi.program, "Falsche POST-Antwort ändert den Projektentwurf nicht");
      assert.deepEqual(f.posts().map(({ key }) => key), ["POST /api/recipe"]);
      assert.equal(f.gets().length, 2, "Der Host darf anschließend nur den Zustand neu abfragen");
      await f.gets().at(-1).answer(state());
      assert.equal(f.get().recipeToken, tokenA);
      checkMonitor(f, "", state());
    });
  }
});

test("GET gibt kein Rezept-Token bei ungeeignetem STOP-Stand oder bei RUN frei", async (t) => {
  const f = lab(t);
  await f.first.answer(state());
  for (const [label, data] of [
    ["kein Opt-in", state({ recipe_token: undefined })],
    ["kein run_epoch (ST-Legacy)", state({ run_epoch: undefined })],
    ["Großbuchstaben", state({ recipe_token: "A".repeat(32) })],
    ["Zeilenwechsel", state({ recipe_token: `${tokenA.slice(1)}\n` })],
    ["RUN", state({ mode: "RUN" })],
    ["Scanfehler", state({ scan_error: "Offline-Fixture" })],
    ["kein uint16-Abbild", state({}, [0x10000, 0, 0])],
    ["nur Q-Symbole", stateOf({ addresses: [5], program: "Lampe := FALSE;", symbols: [example.symbols[1]] }, [0])],
  ]) {
    await f.poll(data);
    const snapshot = f.get();
    assert.equal(snapshot.recipeToken, null, label);
    assert.equal(await f.apply(payloadFor()), false, label);
    if (label === "kein Opt-in") {
      assert.equal(snapshot.mode, "STOP");
      assert.deepEqual(snapshot.stations, data.stations, "Übrige GET-Beobachtungen bleiben verfügbar");
    }
    if (label === "RUN") assert.equal(snapshot.mode, "RUN", "RUN bleibt normal beobachtbar");
  }
  assert.deepEqual(f.posts(), []);
});

test("Legacy-ST-RUN ohne Epoche bleibt möglich, Graph und V1 bieten keine Rezeptübernahme", async (t) => {
  for (const version of [1, 2, 3]) {
    await t.test(`Projektversion ${version}`, async (sub) => {
      const f = lab(sub);
      const project = version === 1 ? { addresses: [5], program: "S5.Q0 := S5.I0;" }
        : version === 2 ? example : JSON.parse(read("examples/kontaktplan.json"));
      const data = stateOf(project, [0x8000]);
      if (version !== 3) delete data.run_epoch;
      // Selbst ein Token im Legacy-/Graph-GET darf keine Freigabe ergeben.
      await f.first.answer(data);
      const snapshot = f.get();
      assert.equal(snapshot.recipeToken, null);
      assert.equal(await f.apply(payloadFor(example, [0x8000], [values[0]])), false);
      if (version === 3) {
        assert.equal(snapshot.project, null);
        assert.match(snapshot.error, /Kontaktpläne/);
        assert.deepEqual(f.posts(), []);
      } else {
        f.allow("mode");
        assert.equal(f.$("run").disabled, false);
        f.$("run").click();
        const run = await f.sent("mode");
        assert.deepEqual(run.payload, { mode: "RUN", expected: { ...project, symbols: project.symbols ?? [] } });
        await run.answer({ ...data, mode: "RUN" });
        assert.equal(f.$("mode").dataset.mode, "RUN");
      }
    });
  }
});

test("Echter Auto-Mount: Import → vollständige Vorprüfung → ein Bridge-POST → Serverantwort und separater GET", async (t) => {
  const f = lab(t, { panel: true });
  const image = [0x8000];
  await f.first.answer(stateOf(example, image, { recipe_token: undefined }));
  await f.importExample();
  assert.equal(f.R("preview").disabled, true, "Ohne Freigabe bleibt der Import rein lokal");
  assert.match(f.R("simulator-status").textContent, /--local-recipes/);
  await f.poll(stateOf(example, image));
  assert.equal(f.R("preview").disabled, false);
  f.R("preview").click();
  const preview = f.R("apply-preview");
  assert.equal(preview.hidden, false);
  assert.match(f.R("preview-name").textContent, /Startsignal/);
  const rows = f.R("diff").children;
  assert.equal(rows.length, 1);
  assert.equal(rows[0].querySelector("th").querySelector("span").textContent, "Start");
  assert.equal(rows[0].querySelector("th").querySelector("code").textContent, "S5.I0");
  assert.equal(rows[0].querySelector("td").querySelector("code").textContent, "FALSE → TRUE");
  assert.equal(rows[0].querySelector("td").querySelector("span").textContent, "Ändert sich");
  assert.match(preview.textContent, /separat gewählten RUN/);
  assert.deepEqual(f.posts(), [], "Vorprüfung allein sendet nichts");

  await f.poll(stateOf(example, image));
  assert.equal(preview.hidden, false, "Lückenloser Folge-GET gleichen Inhalts erhält die Vorprüfung");
  f.allow("recipe");
  f.R("apply").click();
  f.R("apply").dispatchEvent(new Event("click")); // Auch erzwungenes zweites Event darf nichts senden.
  const call = await f.sent("recipe");
  assert.deepEqual(call.payload, payloadFor(example, image, [values[0]]));
  assert.equal(preview.hidden, true);
  assert.equal(f.R("preview").disabled, true);
  assert.equal(f.$("stop").disabled, false);
  const applied = stateOf(example, [0x8001], { run_epoch: epochB, recipe_token: tokenB });
  await call.answer(applied);
  assert.match(f.R("result").textContent, /Serverantwort:.*Startsignal.*STOP bestätigt.*keine neue Istwertabfrage/);
  f.confirmAbsent();
  assert.equal(f.R("preview").disabled, true);
  await f.poll(applied);
  assert.equal(f.R("preview").disabled, false);
  f.R("preview").click();
  assert.equal(f.R("diff").querySelector("td").querySelector("code").textContent, "TRUE → TRUE");
  assert.equal(f.R("diff").querySelector("td").querySelector("span").textContent, "Unverändert");
  assert.deepEqual(f.posts().map(({ key }) => key), ["POST /api/recipe"], "Kein implizites RUN, STOP, Input oder Retry");
});

test("Echter Auto-Mount: Tokenwechsel verwirft Vorprüfung; parallel laufender GET führt zu keiner Wiederholung", async (t) => {
  const f = lab(t, { panel: true });
  const stopped = stateOf(example, [0x8000]);
  await f.first.answer(stopped);
  await f.importExample();
  f.R("preview").click();
  const preview = f.R("apply-preview");
  const apply = f.R("apply");
  assert.equal(preview.hidden, false);
  assert.ok(preview.contains(apply));
  apply.focus();
  assert.equal(f.activeElement(), apply);
  await f.poll(stopped);
  assert.equal(preview.hidden, false);
  assert.equal(f.activeElement(), apply, "Unveränderter Folge-GET belässt den Fokus in der Vorprüfung");

  const newer = { ...stopped, recipe_token: tokenB };
  await f.poll(newer);
  assert.equal(preview.hidden, true);
  assert.match(f.R("result").textContent, /Vorprüfung ungültig/);
  const target = f.R("simulator-title");
  assert.equal(f.activeElement(), target, "Entwertung mit Fokus im verborgenen Bereich braucht ein stabiles Ziel");
  assert.equal(target.parentNode, f.R("simulator"));
  assert.equal(target.tabIndex, -1, "Die sichtbare Überschrift ist programmatisch fokussierbar");
  assert.equal(preview.contains(target), false);
  for (let node = target; node; node = node.parentNode) assert.equal(node.hidden, false);
  apply.dispatchEvent(new Event("click"));
  assert.deepEqual(f.posts(), []);

  f.R("preview").click();
  assert.equal(preview.hidden, false);
  const chooser = f.R("select");
  chooser.focus();
  assert.equal(f.activeElement(), chooser);
  const latest = { ...stopped, recipe_token: tokenC };
  await f.poll(latest);
  assert.equal(preview.hidden, true);
  assert.equal(f.activeElement(), chooser, "Entwertung darf keinen Fokus außerhalb der Vorprüfung stehlen");
  await f.poll(latest);
  assert.equal(f.activeElement(), chooser, "Auch normales Nachladen darf den Fokus nicht verschieben");

  f.R("preview").click();
  const get = f.startPoll();
  f.R("apply").click();
  await flush();
  assert.match(f.R("result").textContent, /unbestätigt/);
  assert.equal(f.R("preview").disabled, true);
  await get.answer(latest);
  assert.equal(f.R("preview").disabled, false);
  assert.equal(f.R("apply-preview").hidden, true);
  assert.deepEqual(f.posts(), [], "GET-Ende sendet einen abgelehnten Klick nicht nachträglich");
});
