"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const {createHash, webcrypto} = require("node:crypto");
const {File} = require("node:buffer");
const {htmlDocument} = require("./support/offline-dom.cjs");
const {parse, read, mount} = require("../../web/taktspur.js");
const html = fs.readFileSync(__dirname + "/../../web/taktspur.html", "utf8");

const sum = bytes => createHash("sha256").update(bytes).digest("hex");
const file = text => new File([text], "speicher.taktspur");
const encode = doc => JSON.stringify(doc);
const sample = () => ({
  addresses:[125, 0], format:"sentinel-memory-trace", language:"SFC",
  period_ns:20000000, planned:4, project_sha256:"a".repeat(64),
  samples:[
    {executed:1, following:2, iw:[65535, 0], qw:[0, 0], start_ns:0},
    {executed:2, following:4, iw:[0, 32768], qw:[0, 32768], start_ns:20000001},
    {executed:4, following:1, iw:[1, 0], qw:[4, 0], start_ns:43000000}
  ],
  stop_qw:[0, 0], version:1
});

function ui(protocol = "file:") {
  const forbid = name => () => assert.fail(name);
  const {document} = htmlDocument(html, forbid, forbid("navigation"));
  document.createElementNS = (_, tag) => document.createElement(tag);
  const browser = Object.assign(new EventTarget(), {location:{protocol}, crypto:webcrypto});
  mount(document, browser);
  const el = document.getElementById;
  const choose = (source, hash) => {
    el("file").files = [source];
    el("file").dispatchEvent(new Event("change"));
    el("digest").value = hash;
    el("digest").dispatchEvent(new Event("input"));
    el("check").click();
  };
  async function load(text, digest = sum(text)) {
    choose(file(text), digest);
    for (let i = 0; el("check").disabled && i < 100; i++)
      await new Promise(resolve => setTimeout(resolve, 2));
    assert.equal(el("check").disabled, false);
  }
  return {el, choose, load, browser};
}

test("V1: Einzelbild, 125 Stationen und 256 volle Bildpaare", () => {
  for (const language of ["ST", "KOP", "FUP"]) {
    const doc = sample();
    doc.language = language;
    doc.addresses = Array.from({length:126}, (_, a) => a).filter(a => a !== 2);
    doc.stop_qw = doc.addresses.map(() => 0);
    const iw = doc.addresses.map(() => 65535);
    doc.samples = [{iw, qw:iw, start_ns:0}];
    assert.equal(parse(encode(doc)).stats, null);
    doc.planned = 256;
    doc.samples = Array.from({length:256}, (_, i) => ({iw, qw:iw, start_ns:i * doc.period_ns}));
    const data = parse(encode(doc));
    assert.deepEqual(data.stats, [20000000, 20000000, 20000000]);
    assert.equal(data.rows.length, 256);
    assert.equal(data.span, 5100000000);
  }
});

test("Kein Umdeuten von Feldern, Zahlen, Zeiten, Stationen, STOP oder Schritten", () => {
  for (const change of [
    d => d.addresses.push(3), d => d.addresses[0] = 2, d => d.addresses[0] = 0,
    d => d.addresses[0] = 126, d => d.addresses[1] = -1, d => d.language = "ST",
    d => d.version = true, d => d.project_sha256 = "A".repeat(64), d => d.format += "2",
    d => d.period_ns++, d => d.period_ns = 9000000, d => d.planned = 257, d => d.planned = 2,
    d => { d.period_ns = 1000000000; d.planned = 61; d.samples.length = 1; },
    d => d.samples.length = 0, d => d.samples[0].start_ns++, d => d.samples[1].start_ns = 19999999,
    d => d.samples[1].start_ns = 40000000, d => d.samples[2].start_ns = 60000000,
    d => d.stop_qw.pop(), d => d.stop_qw[1] = 1, d => d.stop_qw[0] = false,
    d => d.samples[0].iw[0] = 65536, d => d.samples[0].qw[1] = null,
    d => d.samples[1].qw.pop(), d => d.samples[1].iw[1] = 1.5, d => d.samples[1].extra = 1,
    d => d.samples[1].executed = 3, d => d.samples[1].qw[0] = 1, d => d.samples[2].qw[0] = 3,
    d => d.samples[0].executed = 4, d => d.samples[2].following = 0, d => d.samples[2].following = 65536
  ]) {
    const doc = sample();
    change(doc);
    assert.throws(() => parse(encode(doc)), String(change));
  }
  const text = encode(sample());
  for (const bad of [text + "\n", text.replace("65535", "65535.000000000001"),
    text.replace('"version":1', '"version":0,"version":1'), text.replace('"version":1', '"version":1e0'),
    text.replace('"addresses"', '"__proto__"'), "[".repeat(20000) + "]".repeat(20000)])
    assert.throws(() => parse(bad), /Taktspur/);
});

test("SFC: verschiedene Folgen eines Schritts brauchen ein gemeinsames unterscheidendes Bit", () => {
  const doc = sample();
  const row = (i, following, iw) => ({executed:1, following, iw, qw:[0, 0], start_ns:i * 20000000});
  doc.samples = [row(0, 1, [0, 0]), row(1, 2, [0, 0])];
  assert.throws(() => parse(encode(doc)), /Schrittfolge/);
  doc.samples = [row(0, 1, [0, 0]), row(1, 1, [1, 2]), row(2, 2, [1, 0])];
  assert.throws(() => parse(encode(doc)), /Schrittfolge/);
  doc.samples[2].iw[1] = 32768;
  assert.equal(parse(encode(doc)).rows[2].following, 2);
});

test("SFC: erste und letzte mögliche Zeit, Schrittzahl und Zeitgrenze", () => {
  const doc = sample();
  doc.period_ns = 1000000000;
  doc.planned = 60;
  doc.samples = Array.from({length:60}, (_, i) => ({
    executed:i % 32 + 1, following:(i + 1) % 32 + 1, iw:[0, 1], qw:[0, 0],
    start_ns:i * doc.period_ns + (i % 2 ? 999999999 : 0)
  }));
  assert.equal(parse(encode(doc)).stats[0], 1);
  doc.samples[59].start_ns++;
  assert.throws(() => parse(encode(doc)), /Taktfenster/);
  doc.samples[59].start_ns--;
  doc.samples[59].following = 33;
  assert.throws(() => parse(encode(doc)), /Schrittfolge/);
});

test("Originalbytes, fehlender Hash, ungültiges UTF-8 und Größenlimit vor Lesen", async () => {
  const text = encode(sample());
  assert.equal((await read(file(text), sum(text), webcrypto.subtle)).span, 43000000);
  for (const hash of ["", "a".repeat(64), sum(text).toUpperCase()])
    await assert.rejects(read(file(text), hash, webcrypto.subtle), /Spur-SHA/);
  for (const size of [0, 524289, NaN]) {
    const source = {size, arrayBuffer() { assert.fail(); }};
    await assert.rejects(read(source, sum(text), webcrypto.subtle), /512 KiB/);
  }
  for (const bytes of [Buffer.from([255]), Buffer.from("\uFEFF" + text)])
    await assert.rejects(read(file(bytes), sum(bytes), webcrypto.subtle), /gelesen|Taktspur/);
});

test("Lokales SVG mit Zeitachse, Schritt, Stationstausch, I15 und Q15, kein STOP-Punkt", async () => {
  const {el, load, browser} = ui();
  await load(encode(sample()));
  assert.equal(el("result").hidden, false);
  assert.match(el("title").textContent, /3 von 4 Bildern · Bediener-STOP/);
  assert.match(el("stats").textContent, /20,000001 ms \/ 21,5 ms \/ 22,999999 ms/);
  const chart = el("chart");
  assert.equal(chart.querySelectorAll("circle").length, 6);
  assert.equal(chart.querySelectorAll("path").length, 2);
  assert.equal(chart.querySelector("line").getAttribute("x1"), "6");
  el("station").value = "1";
  el("input").value = el("output").value = "15";
  el("output").dispatchEvent(new Event("change"));
  el("next").click();
  assert.equal(el("iw").textContent, "I15 = 1");
  assert.equal(el("qw").textContent, "Q15 = 1");
  assert.match(el("reading").textContent, /20,000001 ms · S0 · IW 32768 · Soll-QW 32768 · Schritt 2 → 4/);
  assert.equal(+chart.querySelector("line").getAttribute("x1"), 6 + 788 * 20000001 / 43000000);
  el("next").click();
  assert.equal(el("next").disabled, true);
  assert.equal(chart.querySelector("line").getAttribute("x1"), "794");
  el("prev").click();
  assert.equal(el("index").value, "2");
  browser.dispatchEvent(new Event("pagehide"));
  assert.equal(el("result").hidden, true);
  assert.equal(chart.children.length, 0);
  assert.equal(el("digest").value, "");
});

test("Fehler und Änderung entfernen alte Werte, verspätetes Lesen bleibt wirkungslos", async () => {
  const {el, choose, load} = ui();
  const text = encode(sample());
  await load(text);
  el("digest").dispatchEvent(new Event("input"));
  assert.equal(el("project").textContent, "");
  assert.equal(el("result").hidden, true);
  let finish;
  const pending = new Promise(resolve => { finish = resolve; });
  choose({size:Buffer.byteLength(text), arrayBuffer:() => pending}, sum(text));
  el("clear").click();
  await load(text, sum("andere Spur"));
  assert.match(el("status").textContent, /stimmt nicht/);
  finish(await file(text).arrayBuffer());
  await new Promise(resolve => setTimeout(resolve, 20));
  assert.equal(el("result").hidden, true);
  assert.equal(el("chart").children.length, 0);
  assert.equal(el("reading").textContent, "");
  assert.match(el("status").textContent, /stimmt nicht/);
});

test("Ohne Dateikontext gesperrt, kein Server- oder Speicherzugriff", () => {
  const {el} = ui("https:");
  assert.equal(el("file").disabled, true);
  assert.equal(el("check").disabled, true);
  assert.match(html, /connect-src 'none'/);
  for (const name of ["taktspur.js", "profile-history.js"]) {
    const js = fs.readFileSync(__dirname + "/../../web/" + name, "utf8");
    assert.doesNotMatch(js, /fetch\(|WebSocket|XMLHttpRequest|localStorage|sessionStorage|sendBeacon/);
  }
});
