'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const model = require('../../web/recipe-model.js');

const bytes = (text) => new TextEncoder().encode(text);
const json = (value) => bytes(JSON.stringify(value));
const example = (name) => fs.readFileSync(path.join(__dirname, "../..", 'examples', name));
const range = (n, make) => Array.from({ length: n }, (_, i) => make(i));

function project() {
  const { addresses, program, symbols } = JSON.parse(example('symbolik.json'));
  return { addresses, program, symbols };
}

const value = (name, state) => ({ name, value: state });
const recipe = (name, ...values) => ({ name, values });
const recipes = () => [recipe('Ruhe', value('Start', false)), recipe('Startsignal', value('Start', true))];
const doc = (p = project(), entries = recipes()) => ({ format: 'sentinel-recipes', version: 1, project: p, recipes: entries });

function invalid(input, message) {
  assert.throws(() => model.validate(input), message);
  assert.throws(() => model.encode(input), message);
  assert.throws(() => model.decode(json(input)), message);
}

// V2-Speicherform: Einrückung 2, normalisierte Zeilenenden im Quelltext und Schluss-LF.
function storedV2Bytes({ addresses, program, symbols }) {
  return bytes(`${JSON.stringify({ version: 2, program: program.replace(/\r\n?/g, '\n'), addresses, symbols }, null, 2)}\n`).byteLength;
}

function reverseKeys(input) {
  if (Array.isArray(input)) return input.map(reverseKeys);
  if (input === null || typeof input !== 'object') return input;
  return Object.fromEntries(Object.entries(input).reverse().map(([key, child]) => [key, reverseKeys(child)]));
}

function freezeTree(input) {
  if (input !== null && typeof input === 'object') {
    Object.values(input).forEach(freezeTree);
    Object.freeze(input);
  }
  return input;
}

function assertIndependent(copy, source) {
  if (source !== null && typeof source === 'object') {
    assert.notEqual(copy, source);
    for (const key of Object.keys(source)) assertIndependent(copy[key], source[key]);
  }
}

const multiProject = () => {
  const base = project();
  base.addresses.push(11);
  base.symbols.push({ name: 'Freigabe', address: 11, port: 'I', bit: 15 });
  base.program = 'Lampe := Start AND Freigabe;\n';
  return base;
};

const multiValues = () => [value('Start', false), value('Freigabe', true)];

test('Beispieldatei enthält genau Ruhe und Startsignal am unveränderten V2-Symbolikentwurf', () => {
  const source = example('symbolik.recipes.json');
  const expected = doc();
  assert.deepEqual(JSON.parse(source), expected);
  const imported = model.decode(source);
  assert.deepEqual(imported, expected);
  assert.equal(model.sameProject(imported.project, project()), true);
  assert.equal(model.encode(imported), JSON.stringify(expected));
  assert.deepEqual(model.decode(bytes(model.encode(imported))), expected);
});

test('Browser-Global und CommonJS liefern denselben Offline-Vertrag ohne DOM', () => {
  const source = example('symbolik.recipes.json');
  const context = vm.createContext({ TextEncoder, TextDecoder, Uint8Array });
  context.window = context;
  for (const name of ['bus-plan.js', 'hmi-model.js', 'recipe-model.js']) {
    const filename = path.join(__dirname, "../..", 'web', name);
    vm.runInContext(fs.readFileSync(filename, 'utf8'), context, { filename });
  }
  const browser = context.SentinelRecipeModel;
  assert.equal(browser.MAX_BYTES, model.MAX_BYTES);
  const decoded = browser.decode(source);
  assert.equal(browser.encode(decoded), model.encode(doc()));
  assert.equal(browser.sameProject(decoded.project, project()), true);
});

test('Kanonische Schlüsselreihenfolge, unveränderte Listen und unabhängige tiefe Kopie', () => {
  const expected = doc(multiProject(), [recipe('Zuerst', ...multiValues()), recipe('Danach', ...multiValues().map(({ name, value: state }) => value(name, !state)))]);
  const source = freezeTree(reverseKeys(expected));
  const copy = model.validate(source);
  assert.deepEqual(copy, expected);
  assertIndependent(copy, source);
  assert.equal(model.encode(source), JSON.stringify(expected));
  assert.deepEqual(model.decode(json(source)), expected);
  copy.project.addresses.push(4);
  copy.project.symbols[0].name = 'Geändert';
  copy.recipes[0].values[0].value = true;
  assert.deepEqual(source, reverseKeys(expected));
});

test('Projektbindung ist exakt für Listenreihenfolge, Schreibweise, Station, Port, Bit und ST-Text', () => {
  const base = multiProject();
  assert.equal(model.sameProject(base, reverseKeys(base)), true);
  const withFirst = (patch) => ({ ...base, symbols: [{ ...base.symbols[0], ...patch }, ...base.symbols.slice(1)] });
  for (const different of [
    { ...base, addresses: [...base.addresses].reverse() },
    { ...base, addresses: [...base.addresses, 3] },
    { ...base, symbols: [...base.symbols].reverse() },
    withFirst({ name: 'START' }),
    withFirst({ address: 11 }),
    withFirst({ port: 'Q', bit: 1 }),
    withFirst({ bit: 1 }),
    { ...base, program: base.program.replace('Start', 'START') },
    { ...base, program: base.program.replace('\n', '\r\n') },
    { ...base, program: base.program.trimEnd() },
  ]) {
    const entries = [recipe('Satz', ...different.symbols.filter(({ port }) => port === 'I').map(({ name }) => value(name, false)))];
    const bound = model.decode(json(doc(different, entries))).project;
    assert.deepEqual(bound, different);
    assert.equal(model.sameProject(base, bound), false);
    assert.equal(model.sameProject(bound, base), false);
  }
});

test('V2-Snapshot muss gültig sein und mindestens ein I-Symbol enthalten', () => {
  const base = project();
  const withFirst = (patch) => ({ ...base, symbols: [{ ...base.symbols[0], ...patch }, base.symbols[1]] });
  for (const bad of [
    null, {}, { ...base, version: 2 }, { ...base, symbols: [] }, { ...base, symbols: [base.symbols[1]] },
    { ...base, addresses: [2, 5] }, { ...base, addresses: [5, 5] }, { ...base, program: '\ud800' },
    withFirst({ port: 'i' }), withFirst({ bit: 16 }), withFirst({ address: 11 }),
    withFirst({ name: 'lAmPe' }), withFirst({ name: 'TRUE' }), withFirst({ value: false }),
  ]) {
    invalid(doc(bad));
    assert.equal(model.sameProject(base, bad), false);
    assert.equal(model.sameProject(bad, bad), false);
  }
});

test('Jeder Satz enthält alle und nur I-Symbole exakt einmal in Projekt-Reihenfolge mit BOOL-Werten', () => {
  const p = multiProject(); // Die Lampe (Q) liegt im Projekt zwischen den beiden Eingängen.
  const [start, freigabe] = multiValues();
  const expected = doc(p, [recipe('Vollständig', start, freigabe)]);
  assert.deepEqual(model.decode(json(expected)), expected);
  for (const values of [
    [], [start], [freigabe], [freigabe, start], [start, start],
    [value('START', false), freigabe], [value('Start ', false), freigabe],
    [value('Fremd', false), freigabe], [value('5.I0', false), freigabe],
    [value('Lampe', false), freigabe], [start, freigabe, value('Lampe', false)],
    [start, freigabe, start], [{ name: 'Start' }, freigabe],
    ...[0, 1, 'true', 'false', null, [], {}].map((state) => [value('Start', state), freigabe]),
  ]) {
    invalid(doc(p, [recipe('Vollständig', start, freigabe), recipe('Ungültig', ...values)]));
  }
});

test('Erlaubt sind genau 1 bis 32 Rezepte und keine Namen, die sich nur durch Groß-/Kleinschreibung unterscheiden', () => {
  const entries = range(33, (i) => recipe(`Satz ${i + 1}`, value('Start', i % 2 === 0)));
  for (const n of [1, 32]) {
    const expected = doc(project(), entries.slice(0, n));
    assert.deepEqual(model.validate(expected), expected);
    assert.deepEqual(model.decode(bytes(model.encode(expected))), expected);
  }
  invalid(doc(project(), []));
  invalid(doc(project(), entries));
  for (const [a, b] of [['Ruhe', 'Ruhe'], ['Ruhe', 'rUHE'], ['Übung', 'üBUNG']]) {
    invalid(doc(project(), [recipe(a, value('Start', false)), recipe(b, value('Start', true))]));
  }
});

test('Rezeptnamen: 1 bis 48 Unicode-Codepoints, getrimmt, keine Steuerzeichen, Zeilenwechsel oder isolierten Surrogate', () => {
  for (const name of ['Ä', '🌱'.repeat(48), '🌱'.repeat(47) + 'ä', 'Prüfung 👩‍🔬', 'e\u0301']) {
    const expected = doc(project(), [recipe(name, value('Start', true))]);
    assert.deepEqual(model.decode(bytes(model.encode(expected))), expected);
  }
  for (const name of ['', ' ', ' Ruhe', 'Ruhe ', '\u00a0Ruhe', 'a'.repeat(49), '🌱'.repeat(49),
    'a\x00b', 'a\tb', 'a\nb', 'a\rb', 'a\x7fb', 'a\x85b', 'a\u2028b', 'a\u2029b', 'a\ud800b', 'a\udc00b', 42]) {
    invalid(doc(project(), [recipe(name, value('Start', true))]));
  }
});

test('Exakte Datenfelder auf jeder Ebene; keine Laufzeit-, Berechtigungs- oder Operandenfelder', () => {
  for (const bad of [
    { ...doc(), version: 2 }, { ...doc(), format: 'sentinel-hmi' }, { ...doc(), run: true },
    { ...doc(), recipes: {} }, doc(project(), [{ name: 'Ohne Werte' }]),
    doc(project(), [{ ...recipes()[0], writable: true }]),
    doc(project(), [recipe('Satz', { ...value('Start', false), address: 5 })]),
    doc(project(), [recipe('Satz', { operand: '5.I0', value: true })]),
  ]) invalid(bad);
  let getterCalled = false;
  const getter = Object.defineProperty({ name: 'Satz' }, 'values', {
    enumerable: true, get() { getterCalled = true; return [value('Start', false)]; },
  });
  assert.throws(() => model.validate(doc(project(), [getter])));
  assert.equal(getterCalled, false);
});

test('V2-Dateigrenze: 65.536 UTF-8-Bytes mit normalisierten Zeilenenden, Bindung behält den Originaltext', () => {
  const seed = { ...project(), program: '🧪ä"\\\t\r\n\r'.repeat(16) };
  const atLimit = { ...seed, program: seed.program + 'X'.repeat(65_536 - storedV2Bytes(seed)) };
  const overLimit = { ...atLimit, program: atLimit.program + 'X' };
  assert.equal(storedV2Bytes(atLimit), 65_536);
  assert.equal(storedV2Bytes(overLimit), 65_537);
  assert.ok(json(doc(overLimit)).byteLength < model.MAX_BYTES);
  const expected = doc(atLimit);
  assert.deepEqual(model.decode(bytes(model.encode(expected))), expected);
  assert.equal(model.sameProject(atLimit, atLimit), true);
  assert.equal(model.sameProject(atLimit, { ...atLimit, program: atLimit.program.replace(/\r\n?/g, '\n') }), false);
  invalid(doc(overLimit), /64 KiB/);
  assert.equal(model.sameProject(overLimit, overLimit), false);
});

test('1 MiB für die Rohdatei einschließlich Leerraum und Mehrbytezeichen', () => {
  assert.equal(model.MAX_BYTES, 1_048_576);
  const expected = doc(project(), [recipe('Prüfung 🌱', value('Start', true))]);
  const text = JSON.stringify(expected);
  const atLimit = text + ' '.repeat(model.MAX_BYTES - bytes(text).byteLength);
  assert.equal(bytes(atLimit).byteLength, model.MAX_BYTES);
  assert.deepEqual(model.decode(bytes(atLimit)), expected);
  assert.throws(() => model.decode(bytes(atLimit + ' ')), /1 MiB|1\.048\.576/);
});

test('1 MiB für die kompakte UTF-8-Ausgabe trotz einzeln kleinem Projekt und gültigen Rezepten', () => {
  const p = project();
  const entries = range(32, (i) => recipe(`🌱 Satz ${i}`, value('Start', false)));
  const expected = doc(p, entries);
  const room = model.MAX_BYTES - json(expected).byteLength;
  const copies = entries.length + 1; // Symbolname im Projekt und einmal pro Rezept.
  const name = p.symbols[0].name + 'X'.repeat(Math.floor(room / copies));
  p.symbols[0].name = name;
  p.program += ' '.repeat(room % copies);
  for (const entry of entries) entry.values[0].name = name;
  assert.ok(storedV2Bytes(p) < 65_536);
  assert.equal(json(expected).byteLength, model.MAX_BYTES);
  const encoded = model.encode(expected);
  assert.equal(bytes(encoded).byteLength, model.MAX_BYTES);
  assert.deepEqual(model.decode(bytes(encoded)), expected);
  p.program += ' ';
  assert.equal(json(expected).byteLength, model.MAX_BYTES + 1);
  assert.ok(storedV2Bytes(p) < 65_536);
  invalid(expected, /1 MiB|1\.048\.576/);
});

test('Strikter Leser: UTF-8-Bytes, keine doppelten Schlüssel, exakte Ganzzahlen und begrenzte Schachtelung', () => {
  const text = JSON.stringify(doc());
  for (const bad of [text, new Int8Array([0x7b, 0x7d])]) {
    assert.throws(() => model.decode(bad), /Uint8Array/);
  }
  for (const malformed of [[0xc0, 0xaf], [0xed, 0xa0, 0x80], [0xf0, 0x9f], [0xff]]) {
    assert.throws(() => model.decode(Uint8Array.from(malformed)), /UTF-8/);
  }
  for (const [target, replacement] of [
    ['"version":1', '"version":1,"version":1'],
    ['"addresses":', '"addresses":[],"addr\\u0065sses":'],
    ['"name":"Ruhe"', '"name":"Ruhe","n\\u0061me":"Ruhe"'],
    ['"value":false', '"value":false,"valu\\u0065":false'],
  ]) {
    assert.throws(() => model.decode(bytes(text.replace(target, replacement))), /Doppelter JSON-Schlüssel/);
  }
  assert.deepEqual(model.decode(bytes(text.replace('"version":1', '"version":10e-1'))), doc());
  for (const [target, replacement] of [
    ['"version":1', '"version":1.00000000000000001'],
    ['"bit":0', '"bit":1e-9999'],
  ]) {
    assert.throws(() => model.decode(bytes(text.replace(target, replacement))), /ganzzahlig/);
  }
  assert.throws(() => model.decode(bytes(text.replace('"value":false', '"value":[[[[[[false]]]]]]'))), /zu tief verschachtelt/);
  assert.throws(() => model.decode(bytes(`\ufeff${text}`)), /Ungültiges JSON/);
  assert.throws(() => model.decode(bytes(`${text}\n{}`)), /Ungültiges JSON/);
});
