"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const profile = require("./web/dp-profile.js");
const bus = require("./web/bus-plan.js");
const { htmlDocument } = require("./test-support/offline-dom.cjs");

const html = fs.readFileSync(__dirname + "/web/index.html", "utf8");
const example = fs.readFileSync(__dirname + "/examples/mischprofil.shadow.json", "utf8");
const doc = JSON.parse(example);
const flush = () => new Promise(resolve => setImmediate(resolve));
const data = () => ({ master: 0, stations: [
  {address: 5, ident: 23, input: "0000", computed: 32768, at_zero: 0},
  {address: 6, ident: 23, input: "0100", computed: 1, at_zero: 0},
  {address: 7, ident: 21, input: "01000080", computed: null, at_zero: null},
] });
const inputs = ["0000", "0100", "01000080"];
const file = text => ({ size: Buffer.byteLength(text), arrayBuffer: async () => new TextEncoder().encode(text).buffer });

function fixture() {
  const calls = [], files = [], dialogs = [];
  const { document } = htmlDocument(html, name => () => assert.fail(name), link => files.push(link.download));
  const get = id => document.getElementById("mp-" + id);
  const win = Object.assign(new EventTarget(), {
    confirm(message) { dialogs.push(message); return win.yes; },
    yes: true, Blob, AbortSignal,
    URL: { createObjectURL(blob) { win.saved = blob; return "blob:test"; }, revokeObjectURL() {} },
    setTimeout() {},
    fetch(url, options) {
      return new Promise((resolve, reject) => {
        calls.push({url, options, fail: reject, answer: (body, ok = true) => resolve({ ok, json: async () => body })});
      });
    },
  });
  const click = id => get(id).click();
  const edit = (node, value) => {
    node.value = value;
    node.dispatchEvent(new Event(node.tagName === "SELECT" ? "change" : "input"));
  };
  const rows = () => get("stations").children.map(group => {
    const [addr, input] = group.querySelectorAll("input");
    return { addr, input, type: group.querySelector("select"), remove: group.querySelector("button") };
  });
  const load = item => {
    get("file").files = [item];
    get("file").dispatchEvent(new Event("change"));
  };
  const sample = () => {
    click("example");
    rows().forEach((row, i) => edit(row.input, inputs[i]));
  };
  profile.mount(document.getElementById("dp-profile"), bus, win);
  return { document, get, win, click, calls, files, dialogs, edit, rows, load, sample };
}

test("Mischprofil: Originaldatei, Unicode, Duplikate, strikte Zahlen und Größenlimit", () => {
  const decode = text => profile.decode(Buffer.from(text), bus);
  assert.deepEqual(decode(example), doc);
  for (const raw of [example.replace('"version": 1', '"version": 1.0'), example.replace("23", "23e0"),
    example.replace('"master": 0', '"master": 9, "ma\\u0073ter": 0'), example.replace("23", "true"),
    example.replace('"master": 0', '"master": 7'), example.replace("S7.I0", "\\ud800"), example.padEnd(65537)]) {
    assert.throws(() => decode(raw));
  }
  assert.deepEqual(decode(example.padEnd(65536)), doc);
  const empty = { ...doc, program: "" };
  const program = "x".repeat(65532 - Buffer.byteLength(profile.encode(empty))) + "🧪";
  assert.equal(Buffer.byteLength(profile.encode({ ...doc, program })), 65536);
  assert.throws(() => profile.encode({ ...doc, program: program + "x" }));
});

test("Mischprofil: bestätigte vollständige Anfrage, zwei berechnete Ausgänge und Eingangsstation", async () => {
  const f = fixture();
  f.sample();
  f.win.yes = false;
  f.click("check");
  assert.equal(f.calls.length, 0);
  f.win.yes = true;
  f.click("check");
  f.click("check");
  assert.equal(f.calls.length, 1);
  const [{url, options, answer}] = f.calls;
  assert.equal(url, "/api/profile-check");
  assert.deepEqual([options.method, options.mode, options.redirect], ["POST", "same-origin", "error"]);
  assert.deepEqual(JSON.parse(options.body), {profile: JSON.stringify(doc), inputs: ["S5:0000", "S6:0100", "S7:01000080"]});
  assert.equal(f.document.activeElement.id, "mp-status");
  f.get("program").focus();
  answer(data());
  await flush();
  assert.equal(f.document.activeElement.id, "mp-program");
  assert.equal(f.get("result").hidden, false);
  assert.match(f.get("result").textContent, /32768.*berechnet 1.*keine Ausgänge/);
  f.edit(f.get("master"), "5");
  assert.equal(f.get("result").textContent, "");
  f.click("check");
  assert.match(f.get("status").textContent, /belegt/);
  assert.equal(f.calls.length, 1);
});

test("Mischprofil: Prüfbytes zurücksetzen, Zeilengrenzen und Löschbestätigung", () => {
  const f = fixture();
  f.sample();
  const { addr, input, type, remove } = f.rows()[2];
  f.edit(addr, "9");
  assert.equal(input.value, "00000000");
  f.edit(type, "23");
  assert.equal(input.value, "0000");
  f.edit(input, "ab");
  f.click("check");
  assert.match(f.get("status").textContent, /4 Hexziffern/);
  assert.equal(f.calls.length, 0);
  f.win.yes = false;
  remove.click();
  assert.equal(f.rows().length, 3);
  f.win.yes = true;
  remove.click();
  assert.equal(f.rows().length, 2);
  for (let i = 0; i < 31; i++) f.click("add");
  assert.equal(f.rows().length, 32);
  assert.equal(f.get("add").disabled, true);
  assert.equal(f.rows()[31].addr.value, "");
});

test("Mischprofil: geänderter Stand, veraltete Antwort und HTTP-Fehler ohne Teilziel", async () => {
  const f = fixture();
  f.sample();
  f.click("check");
  f.edit(f.get("program"), "abc");
  f.edit(f.get("program"), doc.program);
  f.click("check");
  f.calls[0].answer(data());
  await flush();
  assert.equal(f.get("check").disabled, true);
  assert.equal(f.get("result").hidden, true);
  f.calls[1].answer({ error: "Fehler in Zeile 1" }, false);
  await flush();
  assert.match(f.get("status").textContent, /Zeile 1/);
  f.click("check");
  f.calls[2].fail(Error("Timeout"));
  await flush();
  assert.equal(f.get("result").textContent, "");
  assert.equal(f.get("check").disabled, false);
  assert.equal(f.calls.length, 3);
});

test("Mischprofil: widersprüchliche Ergebnisse bleiben unsichtbar, Nullwarnung sichtbar", async () => {
  const f = fixture();
  f.sample();
  for (const patch of [r => r.master++, r => r.stations.reverse(), r => r.stations[2].computed = 0,
    r => r.stations[0].input = "FFFF", r => r.stations[0].computed = 65536, r => r.stations[0].at_zero = null]) {
    const value = data();
    patch(value);
    f.click("check");
    f.calls.at(-1).answer(value);
    await flush();
    assert.equal(f.get("result").hidden, true);
  }
  const value = data();
  value.stations[0].at_zero = 1;
  f.click("check");
  f.calls.at(-1).answer(value);
  await flush();
  assert.match(f.get("status").textContent, /Warnung.*EIN/);
  assert.equal(f.get("result").hidden, false);
  f.click("example");
  value.stations.forEach(row => row.input = "0".repeat(row.input.length));
  f.click("check");
  f.calls.at(-1).answer(value);
  await flush();
  assert.equal(f.get("result").hidden, true);
});

test("Mischprofil: Dateiaustausch ohne API-Aufruf, kein Überschreiben verspäteter Edits", async () => {
  const f = fixture();
  f.sample();
  f.click("save");
  assert.deepEqual(f.files, ["sentinel.shadow.json"]);
  assert.deepEqual(JSON.parse(await f.win.saved.text()), doc);
  const unload = new Event("beforeunload", { cancelable: true });
  f.win.dispatchEvent(unload);
  assert.equal(unload.defaultPrevented, true);
  let release;
  f.load({size: 123, arrayBuffer() { return new Promise(r => release = r); }});
  f.edit(f.get("program"), "mein Entwurf");
  release(Buffer.from(example));
  await flush();
  assert.equal(f.get("program").value, "mein Entwurf");
  f.win.yes = false;
  f.load(file(example));
  await flush();
  assert.equal(f.get("program").value, "mein Entwurf");
  f.win.yes = true;
  f.load(file(example));
  await flush();
  assert.equal(f.get("program").value, doc.program);
  assert.equal(f.rows()[2].input.value, "00000000");
  f.load(file("x".repeat(65537)));
  await flush();
  assert.match(f.get("status").textContent, /64 KiB/);
  assert.equal(f.get("check").disabled, false);
  assert.equal(f.calls.length, 0);
});
