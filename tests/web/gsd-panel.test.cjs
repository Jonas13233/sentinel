const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { test } = require("node:test");
const { runInNewContext } = require("node:vm");
const parser = require("../../web/gsd.js");

const panelSource = readFileSync(join(__dirname, "../..", "web", "gsd-panel.js"), "utf8");
const example = readFileSync(join(__dirname, "../..", "examples", "lernstation.gsd"), "ascii");
const flush = () => new Promise(setImmediate);
const MAX_BYTES = 262144;

// Nur die benötigten DOM-Operationen. HTML-Parsing ist im Test absichtlich verboten.
class Element extends EventTarget {
  #nodes = [];
  dataset = {};
  attributes = new Map();
  value = "";
  hidden = false;
  disabled = false;
  parentNode = null;

  constructor(tag, document) {
    super();
    this.tag = tag;
    this.ownerDocument = document;
  }
  get children() { return this.#nodes.filter((node) => typeof node !== "string"); }
  get textContent() { return this.#nodes.map((node) => typeof node === "string" ? node : node.textContent).join(""); }
  set textContent(value) { this.replaceChildren(String(value)); }
  set innerHTML(_) { throw new Error("GSD-Daten dürfen nicht als HTML eingefügt werden."); }
  set outerHTML(_) { throw new Error("GSD-Daten dürfen nicht als HTML eingefügt werden."); }
  insertAdjacentHTML() { throw new Error("GSD-Daten dürfen nicht als HTML eingefügt werden."); }
  append(...nodes) {
    for (const node of nodes) {
      if (typeof node !== "string") {
        node.remove();
        node.parentNode = this;
      }
      this.#nodes.push(node);
    }
  }
  replaceChildren(...nodes) {
    for (const child of this.children) child.parentNode = null;
    this.#nodes = [];
    this.append(...nodes);
  }
  remove() {
    if (!this.parentNode) return;
    const nodes = this.parentNode.#nodes;
    nodes.splice(nodes.indexOf(this), 1);
    this.parentNode = null;
  }
  get nextElementSibling() { return this.sibling(1); }
  get previousElementSibling() { return this.sibling(-1); }
  sibling(offset) {
    const siblings = this.parentNode?.children ?? [];
    return siblings[siblings.indexOf(this) + offset] ?? null;
  }
  querySelector(selector) {
    for (const child of this.children) {
      if (selector === child.tag || selector === `#${child.id}` || selector === `.${child.className}`) return child;
      const found = child.querySelector(selector);
      if (found) return found;
    }
    return null;
  }
  setAttribute(name, value) { this.attributes.set(name, String(value)); }
  focus() { if (!this.disabled) this.ownerDocument.activeElement = this; }
  click() { if (!this.disabled) this.dispatchEvent(new Event("click")); }
}

function deferred() {
  let resolve, reject;
  const promise = new Promise((done, fail) => { resolve = done; reject = fail; });
  return { promise, resolve, reject };
}

function file(name, payload = example, { size, read } = {}) {
  const bytes = typeof payload === "string" ? new TextEncoder().encode(payload) : payload;
  return {
    name, size: size ?? bytes.byteLength, reads: 0,
    async arrayBuffer() {
      this.reads++;
      return read ? read() : bytes.buffer;
    },
  };
}

function sourceFor(ident, name = "Lernstation") {
  return example.replace(/^\s*Ident_Number\s*=.*$/im, `Ident_Number=0x${ident.toString(16)}`)
    .replace(/^(\s*Model_Name\s*=\s*)"Lernstation"/im, (_, prefix) => `${prefix}"${name}"`);
}

function fixture(parse = parser.parse) {
  const effects = [];
  const fail = (what) => () => { effects.push(what); throw new Error(`Unerlaubter Zugriff: ${what}`); };
  const nodes = new Map();
  const document = {
    getElementById: (id) => nodes.get(id) ?? null,
    createElement: (tag) => new Element(tag, document),
  };
  const create = (tag, id) => {
    const node = document.createElement(tag);
    node.id = id;
    nodes.set(id, node);
    return node;
  };
  const panel = create("section", "gsd-catalog");
  for (const [tag, ids] of Object.entries({
    input: "file", button: "choose discard accept", p: "status count catalog-status",
    section: "preview", div: "preview-body", h3: "entries-title", ul: "entries",
  })) {
    for (const id of ids.split(" ")) panel.append(create(tag, `gsd-${id}`));
  }
  const $ = (id) => nodes.get(`gsd-${id}`);
  // Anfangszustand der statischen Bedienelemente vor der Skriptausführung.
  for (const id of ["choose", "discard", "accept"]) $(id).disabled = true;
  $("preview").hidden = true;
  $("preview").append($("preview-body"), $("accept"));
  const editor = create("textarea", "editor");
  editor.value = "Ungesicherter Entwurf";
  for (const event of ["input", "change"]) editor.addEventListener(event, () => effects.push(`editor:${event}`));
  const mode = create("div", "mode");
  mode.textContent = "STOP";
  const live = create("a", "open-live");
  live.href = "/live.html";
  live.addEventListener("click", () => effects.push("live:click"));
  const storage = Object.fromEntries(["getItem", "setItem", "removeItem", "clear"].map((name) => [name, fail(name)]));
  const guards = {
    fetch: fail("fetch"), XMLHttpRequest: fail("XMLHttpRequest"), WebSocket: fail("WebSocket"),
    navigator: { sendBeacon: fail("sendBeacon") }, localStorage: storage, sessionStorage: storage,
  };
  const parsed = [];
  runInNewContext(panelSource, {
    document, Uint8Array, ...guards, window: { ...guards, SentinelGSD: {
      MAX_BYTES: parser.MAX_BYTES, parse(bytes) { parsed.push(bytes); return parse(bytes); },
    } },
  }, { filename: "web/gsd-panel.js" });
  return {
    $, document, parsed, rows: () => $("entries").children,
    select(selected) {
      const input = $("file");
      input.files = selected ? [selected] : [];
      input.dispatchEvent(new Event("change"));
      return flush();
    },
    assertIsolated() {
      assert.deepEqual(effects, []);
      assert.equal(editor.value, "Ungesicherter Entwurf");
      assert.equal(mode.textContent, "STOP");
      assert.equal(live.href, "/live.html");
    },
  };
}

function assertNoPreview(f) {
  assert.equal(f.$("preview").hidden, true);
  assert.equal(f.$("preview-body").children.length, 0);
  assert.equal(f.$("preview-body").textContent, "");
  assert.equal(f.$("accept").disabled, true);
  // Auch ein programmgesteuert zugestelltes Ereignis darf kein altes Modell übernehmen.
  const rows = f.rows();
  f.$("accept").dispatchEvent(new Event("click"));
  assert.deepEqual(f.rows(), rows);
}

function fields(list) {
  return Object.fromEntries(list.children.map((row) => row.children.map((cell) => cell.textContent)));
}

function assertModel(body, name, firstModule, parameterLimit) {
  const descriptions = body.children.filter((node) => node.tag === "dl");
  assert.deepEqual(fields(descriptions[0]), {
    Modell: name, Hersteller: "SENTINEL Beispiel", Identnummer: "0x5A31", "GSD-Revision": "2", Aufbau: "Modular",
  });
  assert.deepEqual(body.querySelector("ol").children.map((row) => row.children.map((cell) => cell.textContent)), [
    [firstModule, "0x10"], ["8 DO", "0x20"], ["16 DI / 16 DO", "0x11 0x21"],
  ]);
  assert.equal(body.children.find((node) => node.tag === "code").textContent, "0x00 0x02 0x10");
  assert.deepEqual(fields(descriptions[1]), {
    Modulplätze: "4", "Parameterlänge": parameterLimit,
    "Eingabelänge": "8 Byte", "Ausgabelänge": "8 Byte", "Gesamtdatenlänge": "16 Byte",
  });
}

function toggleDetails(row, open) {
  const details = row.querySelector("details");
  details.open = open;
  details.dispatchEvent(new Event("toggle"));
  return details.querySelector(".gsd-model");
}

test("Browser-GSD-Panel: lokale Prüfung, Textvorschau und explizite Übernahme ohne Nebeneffekte", async () => {
  const f = fixture();
  const name = "Labor <img src=x onerror=alert(1)> & Test";
  const moduleName = "<svg onload=alert(1)> & DI";
  const source = sourceFor(0x5a31, name).replace('"8 DI"', `"${moduleName}"`)
    .replace(/^\s*Max_User_Prm_Data_Len\s*=.*$/im, "");
  const selected = file("Lernen <b>.GsG", `${source}\nMax_User_Prm_Data_Len=7\n`);
  let pickerClicks = 0;
  f.$("file").addEventListener("click", () => pickerClicks++);
  f.$("choose").click();
  assert.equal(pickerClicks, 1);
  await f.select(selected);
  assert.equal(selected.reads, 1);
  assert.ok(f.parsed[0] instanceof Uint8Array);
  assert.equal(f.$("preview").hidden, false);
  assert.equal(f.$("accept").disabled, false);
  assert.equal(f.$("status").querySelector("bdi").textContent, selected.name);
  assert.equal(f.$("status").querySelector("b"), null);
  const model = f.$("preview-body").querySelector(".gsd-model");
  assertModel(model, name, moduleName, "7 Byte");
  assert.equal(model.querySelector("img"), null);
  assert.equal(model.querySelector("svg"), null);
  assert.equal(f.rows().length, 0);
  assert.equal(f.$("entries").hidden, true);

  f.$("accept").click();
  assertNoPreview(f);
  assert.equal(f.rows().length, 1);
  assert.equal(f.$("entries").hidden, false);
  assert.match(f.$("count").textContent, /1 von 32/);
  assert.match(f.$("catalog-status").textContent, /0x5A31.*übernommen/);
  assert.equal(f.rows()[0].querySelector("summary").textContent, `0x5A31 · ${name}`);
  assertModel(toggleDetails(f.rows()[0], true), name, moduleName, "7 Byte");
  assert.equal(toggleDetails(f.rows()[0], false), null);
  assert.equal(fixture().rows().length, 0); // Neumontage ohne persistenten Katalog.
  f.assertIsolated();
});

test("Browser-GSD-Panel: fehlende Parametergrenze in Vorschau und Katalog", async () => {
  const f = fixture();
  const source = example.replace(/^\s*Max_User_Prm_Data_Len\s*=.*$/im, "");
  await f.select(file("ohne-parametergrenze.gsd", source));
  assertModel(f.$("preview-body").querySelector(".gsd-model"), "Lernstation", "8 DI", "Nicht angegeben");

  f.$("accept").click();
  assert.equal(f.rows().length, 1);
  assertModel(toggleDetails(f.rows()[0], true), "Lernstation", "8 DI", "Nicht angegeben");
  f.assertIsolated();
});

test("Browser-GSD-Panel: ungültig und nicht unterstützt mit Datei/Zeile; keine Teilübernahme", async () => {
  const readError = new Error("Lesefehler");
  const f = fixture((bytes) => {
    // Definierte Parserdiagnosen unabhängig von Parserwortlaut und Grammatik-Tests.
    if (bytes.length === 1) {
      throw Object.assign(new Error(bytes[0] === 1 ? "Unzulässiges Feld." : "Option nicht im Teilumfang."), {
        code: bytes[0] === 1 ? "invalid" : "unsupported", line: bytes[0] === 1 ? 7 : null,
      });
    }
    return parser.parse(bytes);
  });
  await f.select(file("erstes.GSD"));
  f.$("accept").click();
  assert.equal(f.rows().length, 1);
  const existing = f.rows()[0];
  for (const [selected, diagnostic] of [
    [file("defekt.gsd", Uint8Array.of(1)), /Ungültig.*defekt\.gsd.*Zeile 7.*Unzulässiges Feld/],
    [file("Option.GSE", Uint8Array.of(2)), /Nicht unterstützt.*Option\.GSE.*Dateiebene.*nicht im Teilumfang/],
    [file("Konfiguration.gsdml"), /Nicht unterstützt.*Konfiguration\.gsdml.*Dateiebene.*kein GSDML/],
    [file("defekter-Datenträger.gsd", example, { read: () => Promise.reject(readError) }), /Nicht lesbar.*defekter-Datenträger\.gsd.*Dateiebene/],
  ]) {
    await f.select(file("Vorschau.gsd", sourceFor(0x5a32)));
    assert.equal(f.$("accept").disabled, false);
    const pending = f.select(selected);
    assertNoPreview(f);
    await pending;
    assertNoPreview(f);
    assert.equal(f.$("status").dataset.error, "true");
    assert.match(f.$("status").textContent, diagnostic);
    assert.deepEqual(f.rows(), [existing]);
    if (selected.name.endsWith(".gsdml")) assert.equal(selected.reads, 0);
  }
  await f.select(file("ohne-Modell.gsd", example.replace(/^\s*Model_Name\s*=.*$/im, "")));
  assertNoPreview(f);
  assert.match(f.$("status").textContent, /Ungültig.*ohne-Modell\.gsd.*Model_Name/);
  assert.deepEqual(f.rows(), [existing]);
  f.assertIsolated();
});

test("Browser-GSD-Panel: Dateigröße vor und nach dem Lesen begrenzt", async () => {
  const f = fixture(() => parser.parse(new TextEncoder().encode(example)));
  const oversized = file("gemeldet.gsd", example, { size: MAX_BYTES + 1 });
  const actualOversized = file("tatsaechlich.gsd", new Uint8Array(MAX_BYTES + 1), { size: 1 });
  for (const [candidate, reads] of [[oversized, 0], [actualOversized, 1]]) {
    await f.select(candidate);
    assertNoPreview(f);
    assert.equal(candidate.reads, reads);
    assert.equal(f.$("status").querySelector("bdi").textContent, candidate.name);
    assert.match(f.$("status").textContent, /Nicht unterstützt.*Dateigröße.*262[.\s]?144 Bytes/);
    assert.equal(f.parsed.length, 0);
  }
  await f.select(file("genau-Grenze.gsd", new Uint8Array(MAX_BYTES)));
  assert.equal(f.parsed[0].byteLength, MAX_BYTES);
  assert.equal(f.$("accept").disabled, false);
  f.assertIsolated();
});

test("Browser-GSD-Panel: verspätete Leseergebnisse nach Folgeauswahl oder Verwerfen ignorieren", async () => {
  const f = fixture();
  const bytes = () => new TextEncoder().encode(example).buffer;
  const lateSuccess = deferred();
  const first = f.select(file("alt.gsd", example, { read: () => lateSuccess.promise }));
  await f.select(file("falsch.xml"));
  const invalidStatus = f.$("status").textContent;
  lateSuccess.resolve(bytes());
  await first;
  assertNoPreview(f);
  assert.equal(f.$("status").textContent, invalidStatus);
  assert.equal(f.parsed.length, 0);

  const lateFailure = deferred();
  const second = f.select(file("alt-und-defekt.gse", example, { read: () => lateFailure.promise }));
  await f.select(file("neu.gsd", sourceFor(0x5a32)));
  const currentStatus = f.$("status").textContent;
  lateFailure.reject(new Error("zu spät"));
  await second;
  assert.equal(f.$("status").textContent, currentStatus);
  assert.equal(f.$("accept").disabled, false);
  f.$("accept").click();
  assert.match(f.rows()[0].textContent, /0x5A32/);

  const discarded = deferred();
  const third = f.select(file("verwerfen.gsg", example, { read: () => discarded.promise }));
  f.$("discard").click();
  discarded.resolve(bytes());
  await third;
  assertNoPreview(f);
  assert.match(f.$("status").textContent, /verworfen/);
  assert.equal(f.document.activeElement, f.$("choose"));
  assert.equal(f.parsed.length, 1);

  await f.select(file("Picker.gsd"));
  assert.equal(f.$("accept").disabled, false);
  f.$("choose").click(); // Abgebrochener Picker: Browser liefert kein change-Ereignis.
  assertNoPreview(f);
  assert.equal(f.rows().length, 1);
  f.assertIsolated();
});

test("Browser-GSD-Panel: Katalogschlüssel ist Identnummer; Löschen ermöglicht explizite Übernahme", async () => {
  const f = fixture();
  await f.select(file("original.gsd"));
  f.$("accept").click();
  const original = f.rows()[0];
  await f.select(file("ersatz.gse", sourceFor(0x5a31, "Anderer Modellname")));
  assert.equal(f.$("preview").hidden, false);
  assert.equal(f.$("accept").disabled, true);
  assert.match(f.$("status").textContent, /0x5A31.*bereits im Katalog/);
  f.$("accept").dispatchEvent(new Event("click"));
  assert.deepEqual(f.rows(), [original]);
  assert.match(original.textContent, /Lernstation/);

  original.querySelector("button").click();
  assert.equal(f.rows().length, 0);
  assert.equal(f.$("entries").hidden, true);
  assert.equal(f.document.activeElement, f.$("entries-title"));
  assert.match(f.$("catalog-status").textContent, /0x5A31.*entfernt/);
  assert.equal(f.$("accept").disabled, false);
  f.$("accept").click();
  assert.equal(f.rows().length, 1);
  assert.match(f.rows()[0].textContent, /0x5A31.*Anderer Modellname/);
  original.querySelector("button").click(); // Eine alte Zeile darf den neuen Eintrag nicht entfernen.
  assert.equal(f.rows().length, 1);
  f.assertIsolated();
});

test("Browser-GSD-Panel: Sitzungskatalog nimmt maximal 32 Geräte auf und behält vorhandene Einträge", async () => {
  const f = fixture();
  for (let index = 0; index < 32; index++) {
    await f.select(file(`modell-${index}.gsd`, sourceFor(0x5a00 + index)));
    assert.equal(f.$("accept").disabled, false, `Eintrag ${index + 1}`);
    f.$("accept").click();
  }
  const original = f.rows();
  assert.equal(original.length, 32);
  assert.match(f.$("count").textContent, /32 von 32/);
  await f.select(file("platz-33.gsd", sourceFor(0x5b00)));
  assert.equal(f.$("preview").hidden, false);
  assert.equal(f.$("accept").disabled, true);
  assert.match(f.$("status").textContent, /Katalog ist voll.*32/);
  f.$("accept").dispatchEvent(new Event("click"));
  assert.deepEqual(f.rows(), original);
  original[0].querySelector("button").click();
  assert.match(f.$("count").textContent, /31 von 32/);
  assert.equal(f.document.activeElement, original[1].querySelector("button"));
  assert.equal(f.$("accept").disabled, false);
  f.$("accept").click();
  assert.equal(f.rows().length, 32);
  assert.deepEqual(f.rows().slice(0, -1), original.slice(1));
  assert.match(f.rows().at(-1).textContent, /0x5B00/);
  f.assertIsolated();
});
