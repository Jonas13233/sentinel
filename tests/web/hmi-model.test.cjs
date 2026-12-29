'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const hmi = require('../../web/hmi-model.js');

const bytes = (text) => new TextEncoder().encode(text);
const example = (name) => fs.readFileSync(path.join(__dirname, "../..", 'examples', name));
const project = () => {
  const { addresses, program, symbols } = JSON.parse(example('symbolik.json'));
  return { addresses, program, symbols };
};
const tile = (id, type, label, x, y, point) => ({ id, type, label, x, y, point });
const items = () => [
  tile(1, 'lamp', 'Betrieb', 0, 0, 'Lampe'),
  tile(2, 'display', 'Startsignal', 1, 0, 'Start'),
  tile(3, 'chart', 'Lampenverlauf', 2, 0, 'Lampe'),
  tile(4, 'button', 'Verläufe leeren', 3, 0, null),
];
const doc = (p = project(), tiles = items()) => ({ format: 'sentinel-hmi', version: 1, project: p, items: tiles });
const json = (value) => bytes(JSON.stringify(value));
const range = (n, make) => Array.from({ length: n }, (_, i) => make(i));

// V2-Speicherform aus project_store.py: eingerückt, direktes UTF-8 und ein Schluss-LF.
function storedV2Bytes({ addresses, program, symbols }) {
  const stored = { version: 2, program: program.replace(/\r\n?/g, '\n'), addresses, symbols };
  return bytes(`${JSON.stringify(stored, null, 2)}\n`).byteLength;
}

function reverseKeys(value) {
  if (Array.isArray(value)) return value.map(reverseKeys);
  if (value !== null && typeof value === 'object') {
    return Object.fromEntries(Object.entries(value).reverse().map(([key, child]) => [key, reverseKeys(child)]));
  }
  return value;
}

function freezeTree(value) {
  if (value !== null && typeof value === 'object') {
    Object.values(value).forEach(freezeTree);
    Object.freeze(value);
  }
  return value;
}

function assertIndependent(a, b) {
  if (a !== null && typeof a === 'object') {
    assert.notEqual(a, b);
    for (const key of Object.keys(a)) assertIndependent(a[key], b[key]);
  }
}

function invalid(bad, message, decodeMessage = message) {
  assert.throws(() => hmi.validate(bad), message);
  assert.throws(() => hmi.encode(bad), message);
  assert.throws(() => hmi.decode(json(bad)), decodeMessage);
}

test('Beispiel bindet genau den symbolischen Projektstand und vier festgelegte Elemente', () => {
  const source = example('symbolik.hmi.json');
  const expected = doc();
  assert.deepEqual(JSON.parse(source), expected);
  const imported = hmi.decode(source);
  assert.deepEqual(imported, expected);
  assert.equal(hmi.sameProject(imported.project, project()), true);
  assert.equal(hmi.encode(imported), JSON.stringify(expected));
  assert.deepEqual(hmi.decode(bytes(hmi.encode(imported))), expected);
});

test('Browser-Global nutzt denselben Parser, ohne DOM, Busplan oder Gerätekatalog als Projektdaten', () => {
  const context = vm.createContext({ TextEncoder, TextDecoder, Uint8Array, source: example('symbolik.hmi.json') });
  context.window = context;
  for (const name of ['bus-plan.js', 'hmi-model.js']) {
    const filename = path.join(__dirname, "../..", 'web', name);
    vm.runInContext(fs.readFileSync(filename, 'utf8'), context, { filename });
  }
  const browser = context.SentinelHMIModel;
  assert.equal(browser.MAX_BYTES, 1_048_576);
  assert.equal(browser.encode(browser.decode(context.source)), hmi.encode(doc()));
  assert.equal(browser.sameProject(browser.decode(context.source).project, project()), true);
});

test('Kanonische Schlüsselreihenfolge und tiefer unabhängiger Snapshot bei unveränderten Listen', () => {
  const input = doc(project(), [items()[3], items()[0], items()[2]]);
  const expected = hmi.validate(input);
  const source = freezeTree(reverseKeys(input));
  const copy = hmi.validate(source);
  assert.deepEqual(copy, input);
  assertIndependent(copy, source);
  assert.equal(hmi.encode(source), JSON.stringify(input));
  assert.deepEqual(hmi.decode(json(source)), expected);
  copy.project.addresses.push(42);
  copy.project.symbols[0].name = 'Umbenannt';
  copy.items[0].label = 'Geändert';
  assert.deepEqual(source, input);
  assert.deepEqual(expected, input);
});

test('Rastergröße, Eckkoordinaten, Elementzahl, IDs und Unicode-Beschriftung', () => {
  const grid = range(32, (i) => tile(i + 65_504, 'lamp', '🌱'.repeat(48), i % 4, Math.floor(i / 4), 'Lampe'));
  for (const tiles of [[], [tile(1, 'button', 'X', 3, 7, null)], grid]) {
    assert.deepEqual(hmi.decode(bytes(hmi.encode(doc(project(), tiles)))), doc(project(), tiles));
  }
  invalid(doc(project(), [...grid, grid[0]]), /HMI-Elemente: Anzahl/);
  invalid(doc(project(), [grid[0], { ...grid[1], id: grid[0].id }]), /ID ist bereits vergeben/);
  invalid(doc(project(), [grid[0], { ...grid[1], x: grid[0].x }]), /Rasterzelle ist bereits belegt/);
  for (const [field, values, message] of [
    ['id', [0, 65_536, 1.5, '1'], /ID muss eine Ganzzahl/],
    ['x', [-1, 4, '0', 0.1], /Spalte muss eine Ganzzahl/],
    ['y', [-1, 8, '0', 0.1], /Zeile muss eine Ganzzahl/],
    ['type', ['Lamp', 'output', null], /Erlaubt sind Lampe, Textanzeige, Diagramm und Taster\./],
    ['label', ['', ' A', 'A ', '\u00a0A', 'a'.repeat(49), '🌱'.repeat(49), 'a\nb', 'a\x7fb', 'a\x85b', '\ud800', '\udc00', 42], /Beschriftung/],
  ]) {
    for (const value of values) {
      const fractional = typeof value === 'number' && !Number.isInteger(value);
      invalid(doc(project(), [{ ...grid[0], [field]: value }]), message, fractional ? /ganzzahlig/ : message);
    }
  }
  assert.equal(hmi.validate(doc(project(), [{ ...grid[0], label: 'Verlauf 👩‍🔬' }])).items[0].label, 'Verlauf 👩‍🔬');
});

test('Eingangstaster nur ab HMI-Version 2 an exakt gebundenem I-Symbol', () => {
  const picture = hmi.decode(example('symbolik.bedienung.hmi.json'));
  assert.equal(picture.version, 2);
  assert.equal(picture.items[0].type, 'input');
  assert.equal(picture.items[0].point, 'Start');
  assert.deepEqual(picture.project, project());
  assert.deepEqual(hmi.decode(bytes(hmi.encode(picture))), picture);
  invalid({ ...picture, version: 1 }, /Eingangstaster benötigen HMI-Version 2/);
  invalid({ ...picture, version: 3 }, /Version/);
  for (const point of ['Lampe', 'START', 'S5.I0', null]) {
    invalid({ ...picture, items: [{ ...picture.items[0], point }] }, /I-Symbol|Symbolnamen/);
  }
  invalid({ ...picture, items: [{ ...picture.items[0], role: 'Leitung' }] }, /nicht erlaubte Felder/);
});

test('Signalbindung ist exakt; Mehrfachverwendung erlaubt; Taster hat nur null', () => {
  assert.deepEqual(hmi.validate(doc()).items.filter(({ point }) => point === 'Lampe').map(({ id }) => id), [1, 3]);
  for (const type of ['lamp', 'display', 'chart']) {
    for (const point of ['LAMPE', 'lampe', 'Lampe ', '5.Q0', null, 0]) {
      invalid(doc(project(), [tile(1, type, 'X', 0, 0, point)]), /Das Signal muss exakt einem Symbolnamen des gespeicherten ST-Entwurfs entsprechen\./);
    }
  }
  for (const point of ['Lampe', false, '']) {
    invalid(doc(project(), [tile(1, 'button', 'X', 0, 0, point)]), /Ein Taster für „Verläufe leeren“ darf kein Signal haben\./);
  }
});

test('Projektvergleich ist ordnungs-, schreibungs- und quelltextgetreu; ungültig ist auch mit sich selbst ungleich', () => {
  const base = project();
  base.addresses.push(0, 125);
  assert.equal(hmi.sameProject(base, reverseKeys(base)), true);
  for (const different of [
    { ...base, addresses: [...base.addresses].reverse() },
    { ...base, addresses: [...base.addresses, 3] },
    { ...base, symbols: [...base.symbols].reverse() },
    { ...base, symbols: [{ ...base.symbols[0], name: 'START' }, base.symbols[1]] },
    { ...base, symbols: [{ ...base.symbols[0], bit: 1 }, base.symbols[1]] },
    { ...base, symbols: [{ ...base.symbols[0], address: 0 }, base.symbols[1]] },
    { ...base, symbols: [{ ...base.symbols[0], port: 'Q', bit: 1 }, base.symbols[1]] },
    { ...base, program: base.program.replace('Start', 'START') },
    { ...base, program: base.program.replace('\n', '\r\n') },
    { ...base, program: base.program.trimEnd() },
  ]) {
    assert.equal(hmi.sameProject(base, different), false);
    assert.equal(hmi.sameProject(different, base), false);
    assert.deepEqual(hmi.decode(bytes(hmi.encode(doc(different, [])))).project, different);
  }
  for (const bad of [null, {}, { ...base, version: 2 }, { ...base, symbols: [] }]) {
    assert.equal(hmi.sameProject(base, bad), false);
    assert.equal(hmi.sameProject(bad, bad), false);
  }
});

test('V2-Projektgrenzen ohne ST-Ausführung, Busplan oder Gerätekatalog', () => {
  const base = project();
  const addresses = range(126, (i) => i).filter((i) => i !== 2);
  const symbols = range(256, (i) => ({ name: `Signal_${i}`, address: addresses[i >> 5], port: i & 16 ? 'Q' : 'I', bit: i & 15 }));
  const fullTables = { addresses, program: '🧪'.repeat(4_096), symbols };
  assert.ok(storedV2Bytes(fullTables) < 65_536);
  assert.deepEqual(hmi.decode(json(doc(fullTables, []))).project, fullTables);
  const smallest = { addresses: [0], program: '', symbols: [{ name: '_A', address: 0, port: 'Q', bit: 15 }] };
  assert.deepEqual(hmi.decode(json(doc(smallest, []))).project, smallest);
  const withFirst = (patch) => ({ ...base, symbols: [{ ...base.symbols[0], ...patch }, base.symbols[1]] });
  for (const [bad, message, decodeMessage] of [
    [null, /ST-Entwurf muss ein Objekt sein\./],
    [{ ...base, version: 2 }, /nicht erlaubte Felder/],
    [{ ...base, addresses: [] }, /Stationsadressen: Anzahl/],
    [{ ...base, addresses: [...addresses, 3] }, /Stationsadressen: Anzahl/],
    [{ ...base, addresses: [5, 5] }, /mehrfach vergeben/],
    [{ ...base, addresses: [2, 5] }, /Master reserviert/],
    [{ ...base, addresses: [126] }, /Stationsadresse.*Ganzzahl/],
    [{ ...base, addresses: ['5'] }, /Stationsadresse.*Ganzzahl/],
    [{ ...base, program: false }, /ST-Programmtext/],
    [{ ...base, program: '\ud800' }, /gültiger Unicode/],
    [{ ...base, symbols: [] }, /V2-Symbole: Anzahl/],
    [{ ...fullTables, symbols: [...symbols, { ...symbols[0], name: 'Ueberzahl', address: 125 }] }, /V2-Symbole: Anzahl/,
      /^Error: Eine JSON-Liste enthält zu viele Einträge für einen HMI-Bildentwurf\.$/],
    [withFirst({ name: 'Bö' }), /ASCII-Bezeichner/],
    [withFirst({ name: 'X\n' }), /ASCII-Bezeichner/],
    [withFirst({ name: 'tRuE' }), /reserviert/],
    [withFirst({ name: 's005' }), /reserviert/],
    [withFirst({ name: 'lAmPe' }), /Symbolname ist mehrfach vergeben/],
    [withFirst({ address: 125 }), /fehlt in der Simulator-Adressliste/],
    [withFirst({ port: 'q' }), /Port muss I oder Q sein/],
    [withFirst({ port: 'Q' }), /Signal hat bereits ein Symbol/],
    [withFirst({ bit: 16 }), /Bit muss eine Ganzzahl/],
    [withFirst({ value: true }), /nicht erlaubte Felder/],
  ]) {
    invalid(doc(bad, []), message, decodeMessage);
    assert.equal(hmi.sameProject(bad, bad), false);
  }
});

test('64 KiB für den gespeicherten V2-Entwurf, ohne ST-Kompilierung oder Umschreiben der Bindung', () => {
  const seed = { ...project(), program: '🧪ä"\\\t\u0000\r\n\r'.repeat(16) };
  const atLimit = { ...seed, program: seed.program + 'X'.repeat(65_536 - storedV2Bytes(seed)) };
  const overLimit = { ...atLimit, program: `${atLimit.program}X` };
  assert.equal(storedV2Bytes(atLimit), 65_536);
  assert.equal(storedV2Bytes(overLimit), 65_537);
  // Selbst das zu große V2-Projekt bleibt im kompakten HMI-JSON unter 64 KiB.
  assert.ok(json(doc(overLimit, [])).byteLength < 65_536);

  const image = freezeTree(doc(atLimit, []));
  const normalized = { ...atLimit, program: atLimit.program.replace(/\r\n?/g, '\n') };
  assert.deepEqual(hmi.validate(image), image);
  assert.deepEqual(hmi.decode(json(image)), image);
  assert.deepEqual(hmi.decode(bytes(hmi.encode(image))), image);
  assert.equal(hmi.sameProject(atLimit, atLimit), true);
  assert.equal(hmi.sameProject(atLimit, normalized), false);
  invalid(doc(overLimit, []), /Der eingebettete ST-Entwurf überschreitet als V2-Projektdatei die Grenze von 64 KiB \(65\.536 UTF-8-Bytes\)\./);
  assert.equal(hmi.sameProject(overLimit, overLimit), false);
});

test('Nur eigene Datenfelder der exakten Form; kein Verlauf, Live-Wert oder Steuerrecht', () => {
  invalid({ ...doc(), version: 0 }, /Version/);
  invalid({ ...doc(), format: 'sentinel-io-map' }, /Format/);
  invalid({ ...doc(), trend: [] }, /nicht erlaubte Felder/);
  for (const extra of [{ value: true }, { writable: true }, { action: 'start' }, { history: [] }]) {
    invalid(doc(project(), [{ ...items()[0], ...extra }]), /nicht erlaubte Felder/);
  }
  const { point, ...noPoint } = items()[0];
  invalid(doc(project(), [noPoint]), /Feld point fehlt/);
  const getter = Object.defineProperty({ ...noPoint }, 'point', {
    enumerable: true, get() { assert.fail('Ein Getter darf nicht ausgeführt werden.'); },
  });
  assert.throws(() => hmi.validate(doc(project(), [getter])), /kein eigenes Datenfeld/);
  assert.throws(() => hmi.validate(doc(project(), Array(1))), /fehlenden Einträge/);
  assert.throws(() => hmi.validate(doc(project(), Object.assign(items(), { extra: true }))), /Zusatzfelder/);
  const proxy = new Proxy(doc(), { ownKeys() { throw new Error('fremder Fehlertext'); } });
  assert.throws(() => hmi.validate(proxy), /^Error: Die Daten des HMI-Bilds konnten nicht gelesen werden\.$/);
});

test('1 MiB für die HMI-Rohdatei einschließlich JSON-Leerraum, unabhängig von der V2-Größe', () => {
  const image = doc();
  const text = JSON.stringify(image);
  assert.ok(storedV2Bytes(image.project) < 65_536);
  assert.equal(hmi.MAX_BYTES, 1_048_576);
  const rawAtLimit = text + ' '.repeat(hmi.MAX_BYTES - bytes(text).byteLength);
  const rawOverLimit = bytes(`${rawAtLimit} `);
  assert.equal(bytes(rawAtLimit).byteLength, 1_048_576);
  assert.equal(rawOverLimit.byteLength, 1_048_577);
  assert.deepEqual(hmi.decode(bytes(rawAtLimit)), image);
  assert.throws(() => hmi.decode(rawOverLimit), /1 MiB/);
});

test('Strikte UTF-8-Dateibytes', () => {
  const text = hmi.encode(doc());
  assert.throws(() => hmi.decode(text), /Uint8Array/);
  assert.throws(() => hmi.decode(new Int8Array([0x7b, 0x7d])), /Uint8Array/);
  for (const malformed of [[0xc0, 0xaf], [0xed, 0xa0, 0x80], [0xf0, 0x9f], [0xff]]) {
    assert.throws(() => hmi.decode(Uint8Array.from(malformed)), /kein gültiger UTF-8-Text/);
  }
  assert.throws(() => hmi.decode(bytes(`\ufeff${text}`)), /Ungültiges JSON/);
});

test('1 MiB für die kanonische HMI-Ausgabe mit wiederholtem Verweis auf ein V2-Symbol', () => {
  const tiles = range(32, (i) => tile(i + 1, 'lamp', 'X', i % 4, Math.floor(i / 4), 'Lampe'));
  const large = doc(project(), tiles);
  const remaining = hmi.MAX_BYTES - json(large).byteLength;
  const copies = tiles.length + 1; // Name im Projekt und ein Verweis pro Element.
  const symbol = large.project.symbols.find(({ name }) => name === 'Lampe');
  symbol.name += 'Z'.repeat(Math.floor(remaining / copies));
  for (const entry of tiles) entry.point = symbol.name;
  large.project.program += ' '.repeat(remaining % copies);
  assert.ok(storedV2Bytes(large.project) < 65_536);
  const encoded = hmi.encode(large);
  assert.equal(bytes(encoded).byteLength, 1_048_576);
  assert.deepEqual(hmi.decode(bytes(encoded)), large);
  large.project.program += ' ';
  assert.ok(storedV2Bytes(large.project) < 65_536);
  assert.throws(() => hmi.validate(large), /1 MiB/);
  assert.throws(() => hmi.encode(large), /1 MiB/);
});

test('Strikter Schlüssel-, Ganzzahl- und Tiefentest vor der normalen JSON-Auswertung', () => {
  const text = hmi.encode(doc());
  for (const [original, replacement] of [
    ['"version":1', '"version":1,"version":1'],
    ['"project":{', '"project":{},"pr\\u006fject":{'],
    ['"address":5', '"address":5,"addr\\u0065ss":5'],
    ['"point":"Lampe"', '"point":null,"poin\\u0074":"Lampe"'],
    ['"point":"Lampe"', '"point":"Lampe","__proto__":null,"__pr\\u006fto__":null'],
  ]) {
    assert.throws(() => hmi.decode(bytes(text.replace(original, replacement))), /Doppelter JSON-Schlüssel/);
  }
  assert.throws(() => hmi.decode(bytes(text.replace('"items":', '"__proto__":null,"items":'))), /nicht erlaubte Felder/);
  for (const field of ['version', 'id']) {
    for (const number of ['1.0', '10e-1']) {
      assert.deepEqual(hmi.decode(bytes(text.replace(`"${field}":1`, `"${field}":${number}`))), doc());
    }
    for (const number of ['1.1', '1.00000000000000001', '100000000000000001e-17', '1e-9999']) {
      assert.throws(() => hmi.decode(bytes(text.replace(`"${field}":1`, `"${field}":${number}`))),
        /Der Zahlenwert im HMI-Bildentwurf muss ganzzahlig sein/);
    }
  }
  assert.deepEqual(hmi.decode(bytes(text.replace('"version":1', '"versi\\u006fn":1'))), doc());
  assert.throws(() => hmi.decode(bytes(text.replace('"name":"Start"', '"name":{"extra":1}'))), /zu tief verschachtelt/);
  assert.throws(() => hmi.decode(bytes(`${text}\n{}`)), /Ungültiges JSON/);
});
