'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const bus = require('../../web/bus-plan.js');
const hmi = require('../../web/hmi-model.js');
const runner = require('../../web/runner-map.js');

const API_METHODS = ['create', 'validate', 'encode', 'decode', 'channels'];
const FILE = 'et200l-runner.map.json';
const bytes = (text) => new TextEncoder().encode(text);
const json = (value) => bytes(JSON.stringify(value));
const example = (name) => fs.readFileSync(path.join(__dirname, "../..", 'examples', name));
const plan = () => JSON.parse(example('et200l-runner.bus.json'));
const project = () => {
  const { addresses, program, symbols } = JSON.parse(example('symbolik.json'));
  return { addresses, program, symbols };
};
const link = (stationId, port, bit, symbol) => ({ stationId, port, bit, symbol });
const links = () => [link(2, 'I', 3, 'Start'), link(2, 'Q', 5, 'Lampe')];
const doc = (p = plan(), draft = project(), bindings = links()) => ({
  format: 'sentinel-runner-map', version: 1, plan: p, project: draft, links: bindings,
});
const clone = (value) => JSON.parse(JSON.stringify(value));
const range = (n, make) => Array.from({ length: n }, (_, i) => make(i));
const channelList = (stationId, address, bindings = []) => ['I', 'Q'].flatMap((port) =>
  range(16, (bit) => ({ stationId, address, port, bit,
    symbol: bindings.find((entry) => entry.stationId === stationId && entry.port === port && entry.bit === bit)?.symbol ?? null,
  })));

function rejects(action, label, pattern) {
  assert.throws(action, (error) => {
    assert.ok(error instanceof Error && error.message.trim(), label);
    assert.doesNotMatch(error.message, /unexpected (?:token|end)|not valid for encoding|cannot read|maximum call stack/i, label);
    if (pattern) assert.match(error.message, pattern, label);
    return true;
  }, label);
}

function rejectsDoc(value, label) {
  rejects(() => runner.validate(value), `${label}: Validierung`);
  rejects(() => runner.encode(value), `${label}: Export`);
  rejects(() => runner.decode(json(value), value.plan, value.project), `${label}: Import`);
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

function nodes(value, collected = new Set()) {
  if (value !== null && typeof value === 'object' && !collected.has(value)) {
    collected.add(value);
    for (const child of Object.values(value)) nodes(child, collected);
  }
  return collected;
}

function independent(a, b, label) {
  const original = nodes(a);
  for (const node of nodes(b)) assert.ok(!original.has(node), label);
}

// Wie snapshotProject: eingerückte V2-Projektdatei, LF für die Größenmessung, ein Schluss-LF.
function storedV2Bytes({ addresses, program, symbols }) {
  const stored = { version: 2, program: program.replace(/\r\n?/g, '\n'), addresses, symbols };
  return bytes(`${JSON.stringify(stored, null, 2)}\n`).byteLength;
}

test('Dateibeispiel entspricht dem Original-Festplan, ST-Entwurf und genau zwei expliziten Bindungen', () => {
  const expected = doc();
  assert.deepEqual(JSON.parse(example(FILE)), expected);
  assert.deepEqual(bus.validate(expected.plan), expected.plan);
  assert.equal(bus.isFixed(expected.plan), true);
  assert.deepEqual(hmi.snapshotProject(expected.project), expected.project);
  const imported = runner.decode(example(FILE), expected.plan, expected.project);
  assert.deepEqual(imported, expected);
  assert.deepEqual(imported.project.symbols, [
    { name: 'Start', address: 5, port: 'I', bit: 0 },
    { name: 'Lampe', address: 5, port: 'Q', bit: 0 },
  ]);
  const channels = runner.channels(imported, 2);
  assert.deepEqual(channels, channelList(2, 9, links()));
  assert.deepEqual(channels.filter(({ symbol }) => symbol !== null), [
    { stationId: 2, address: 9, port: 'I', bit: 3, symbol: 'Start' },
    { stationId: 2, address: 9, port: 'Q', bit: 5, symbol: 'Lampe' },
  ]);
  assert.deepEqual(runner.channels(imported, 1), channelList(1, 5));
  const encoded = runner.encode(imported);
  assert.equal(typeof encoded, 'string');
  assert.deepEqual(JSON.parse(encoded), expected);
  assert.deepEqual(runner.decode(bytes(encoded), plan(), project()), expected);
});

test('Browser und CommonJS liefern die eingefrorene API und dieselbe Offline-Zuordnung', () => {
  const context = vm.createContext({ TextEncoder, TextDecoder, Uint8Array, source: example(FILE),
    planText: JSON.stringify(plan()), projectText: JSON.stringify(project()) });
  context.window = context;
  for (const name of ['bus-plan.js', 'hmi-model.js', 'runner-map.js']) {
    const filename = path.join(__dirname, "../..", 'web', name);
    vm.runInContext(fs.readFileSync(filename, 'utf8'), context, { filename });
  }
  for (const api of [runner, context.SentinelRunnerMap]) {
    assert.ok(api && Object.isFrozen(api));
    assert.equal(api.MAX_BYTES, 2_097_152);
    for (const method of API_METHODS) assert.equal(typeof api[method], 'function', method);
  }
  assert.equal(typeof context.SentinelHMIModel.snapshotProject, 'function');
  const encoded = vm.runInContext(`SentinelRunnerMap.encode(SentinelRunnerMap.decode(
    source, JSON.parse(planText), JSON.parse(projectText)))`, context);
  assert.equal(encoded, runner.encode(doc()));
});

test('Keine automatische Bindung; explizit setzen und lösen; immer I0–I15 vor Q0–Q15', () => {
  const p = plan();
  const draft = project();
  const empty = runner.create(p, draft);
  assert.deepEqual(empty, doc(p, draft, []));
  assert.deepEqual(runner.channels(empty, 1), channelList(1, 5)); // Identische Bus-/Simulatoradresse S5.
  assert.deepEqual(runner.channels(empty, 2), channelList(2, 9));
  for (const invalidId of [5, 9, '2', null, 0]) {
    rejects(() => runner.channels(empty, invalidId), `keine Stations-ID: ${JSON.stringify(invalidId)}`);
  }
  const single = runner.validate({ ...empty, links: [link(1, 'Q', 15, 'Lampe')] });
  assert.deepEqual(runner.channels(single, 1), channelList(1, 5, single.links));
  assert.deepEqual(runner.channels(single, 2), channelList(2, 9));
  assert.deepEqual(runner.decode(bytes(runner.encode(single)), p, draft), single);
  const released = runner.validate({ ...single, links: [] });
  assert.deepEqual(runner.decode(bytes(runner.encode(released)), p, draft), empty);
  assert.equal(single.links.length, 1);
});

test('Endpunkt, exakter Symbolname, Richtung und BOOL-Bit sind strikt', () => {
  for (const [label, patch] of [
    ['Busadresse statt ID', { stationId: 9 }], ['ID als Text', { stationId: '2' }],
    ['negative ID', { stationId: -1 }], ['fehlende ID im Plan', { stationId: 3 }],
    ['Port in Kleinschreibung', { port: 'i' }], ['fremder Port', { port: 'DI' }],
    ['I-Symbol am Q-Port', { port: 'Q' }], ['Q-Symbol am I-Port', { symbol: 'Lampe' }],
    ['unbekanntes Symbol', { symbol: 'Fehlt' }], ['abweichende Schreibung', { symbol: 'sTaRt' }],
    ['Rand-Leerraum', { symbol: 'Start ' }], ['unbelegt ist kein Link', { symbol: null }],
    ...[-1, 16, 3.5, '3', null, true].map((bit) => [`ungültiges Bit ${JSON.stringify(bit)}`, { bit }]),
  ]) rejectsDoc(doc(plan(), project(), [{ ...links()[0], ...patch }]), label);

  const draft = project();
  draft.symbols.push({ name: 'StartZwei', address: 5, port: 'I', bit: 1 });
  const first = link(2, 'I', 3, 'Start');
  rejectsDoc(doc(plan(), draft, [first, first]), 'identischer Link doppelt');
  rejectsDoc(doc(plan(), draft, [first, link(2, 'I', 3, 'StartZwei')]), 'zwei Symbole am selben Endpunkt');
  rejectsDoc(doc(plan(), draft, [first, link(1, 'I', 3, 'Start')]), 'ein Symbol an zwei Stationen');
  const distinct = doc(plan(), draft, [first, link(1, 'I', 3, 'StartZwei'), link(2, 'Q', 3, 'Lampe')]);
  assert.deepEqual(runner.decode(bytes(runner.encode(distinct)), distinct.plan, draft), distinct);
});

test('Nur ein von BusPlan validierbarer V2-Festplan; V1-GSD bleibt auch mit Ident 23 ein Fremdprofil', () => {
  const v1 = JSON.parse(example('lernstation.bus.json'));
  const ident23 = clone(v1);
  ident23.types[0].ident = 23;
  for (const station of ident23.stations) {
    station.ident = 23;
    for (const slot of station.slots) slot.ident = 23;
  }
  for (const p of [v1, ident23, bus.empty()]) {
    assert.deepEqual(bus.validate(p), p);
    assert.equal(bus.isFixed(p), false);
    rejects(() => runner.create(p, project()), 'aktueller Plan ist V1');
    const foreign = doc(p, project(), []);
    rejectsDoc(foreign, 'eingebetteter Plan ist V1');
    rejects(() => runner.channels(foreign, 1), 'V1-Plan liefert keine Runner-Kanäle');
    rejects(() => runner.decode(example(FILE), p, project()), 'V2-Datei darf V1-Kontext nicht ersetzen');
  }
  for (const [label, alter] of [
    ['kein Live-/Prüfstand-Master 0', (p) => { p.master = 0; }],
    ['Profilbytes nicht unverbindlich', (p) => { p.types[0].config.reverse(); }],
    ['Byte-Reihenfolge ist fest', (p) => { p.types[0].byteOrder = 'big'; }],
    ['mindestens eine Station', (p) => { p.stations = []; }],
    ['Stations-IDs müssen eindeutig sein', (p) => { p.stations[1].id = p.stations[0].id; }],
    ['kein Mischtyp', (p) => { p.types.push(v1.types[0]); }],
    ['fremde Felder im Plan', (p) => { p.stations[0].online = true; }],
  ]) {
    const p = plan();
    alter(p);
    assert.equal(bus.isFixed(p), true, 'Versionsmerkmal allein genügt nicht');
    rejects(() => runner.create(p, project()), label);
    rejectsDoc(doc(p, project(), []), `eingebettet: ${label}`);
    rejects(() => runner.decode(example(FILE), p, project()), `Aktivstand: ${label}`);
  }
  const io = require('../../web/io-map.js');
  rejects(() => io.create(plan(), project()), 'Runner-Festplan bleibt für die virtuelle Lernzuordnung gesperrt');
});

test('Keine Zusatzfelder oder Fremdtypen, nur HMI-kompatibler symbolischer ST-Entwurf', () => {
  for (const [label, alter] of [
    ['falsches Format', (d) => { d.format = 'sentinel-io-map'; }],
    ['falsche Version', (d) => { d.version = 2; }],
    ['Version als String', (d) => { d.version = '1'; }],
    ['fehlende Links', (d) => { delete d.links; }],
    ['Links nicht als Liste', (d) => { d.links = {}; }],
    ['zusätzliches Dokumentfeld', (d) => { d.approved = true; }],
    ['fehlendes Linkfeld', (d) => { delete d.links[0].symbol; }],
    ['Busadresse ist kein Linkfeld', (d) => { d.links[0].address = 9; }],
    ['auch kein Signalwert', (d) => { d.links[0].value = true; }],
  ]) {
    const d = doc();
    alter(d);
    rejectsDoc(d, label);
  }
  const base = project();
  for (const [label, draft] of [
    ['ST-Dateiversion statt Entwurf', { ...base, version: 2 }], ['keine Adressen', { ...base, addresses: [] }],
    ['Masteradresse im Entwurf', { ...base, addresses: [2, 5] }], ['ST-Text fehlt', { ...base, program: null }],
    ['ungültiger Unicode', { ...base, program: '\ud800' }], ['V1-Entwurf ohne Symbole', { addresses: [5], program: '' }],
    ['keine V2-Symbole', { ...base, symbols: [] }],
    ...[
      ['reservierter Symbolname', { name: 'bOoL' }], ['Namenskonflikt trotz anderer Schreibung', { name: 'lAmPe' }],
      ['Symboladresse fehlt im Entwurf', { address: 9 }], ['ungültiger Port', { port: 'DI' }],
      ['ungültiges Symbolbit', { bit: 16 }], ['kein separates Typsystem', { type: 'BOOL' }],
    ].map(([label, patch]) => [label, { ...base, symbols: [{ ...base.symbols[0], ...patch }, base.symbols[1]] }]),
  ]) {
    rejects(() => runner.create(plan(), draft), label);
    rejectsDoc(doc(plan(), draft, []), label);
  }
  let accessed = false;
  const getter = Object.defineProperty(links()[0], 'symbol', {
    enumerable: true, get() { accessed = true; return 'Start'; },
  });
  for (const badLinks of [[getter], Array(1), Object.assign(links(), { extra: true })]) {
    rejects(() => runner.validate(doc(plan(), project(), badLinks)), 'Linkliste enthält keine reinen JSON-Datenfelder');
  }
  assert.equal(accessed, false, 'Validierung ruft keinen Getter auf');
});

test('Vollbelegung mit 256 individuellen Links; keine 257. Bindung', () => {
  const p = plan();
  p.stations = range(9, (i) => ({ id: i < 8 ? 100 + i : 2_147_483_647, address: 40 + i, ident: 23,
    slots: [], parameters: [] }));
  const addresses = [0, 1, 3, 4, 5, 6, 7, 125];
  const draft = { addresses, program: '', symbols: [] };
  const bindings = [];
  for (const [i, address] of addresses.entries()) {
    for (const port of ['I', 'Q']) {
      for (let bit = 0; bit < 16; bit++) {
        const name = `Signal_${address}_${port}${bit}`;
        draft.symbols.push({ name, address, port, bit });
        bindings.push(link(p.stations[i].id, port, bit, name));
      }
    }
  }
  const full = doc(p, draft, bindings.reverse());
  assert.equal(full.links.length, 256);
  assert.deepEqual(runner.validate(full), full);
  assert.deepEqual(runner.decode(bytes(runner.encode(full)), p, draft), full);
  for (const { id, address } of p.stations.slice(0, 8)) {
    const channels = runner.channels(full, id);
    assert.deepEqual(channels, channelList(id, address, bindings));
    assert.ok(channels.every(({ symbol }) => symbol !== null));
  }
  assert.deepEqual(runner.channels(full, 2_147_483_647), channelList(2_147_483_647, 48));
  // Bei höchstens 256 Symbolen muss der 257. Link ein Symbol wiederverwenden, auch an freiem Endpunkt.
  rejectsDoc({ ...full, links: [...bindings, link(2_147_483_647, 'I', 0, 'Signal_0_I0')] }, '257 Links');
});

test('Stände müssen beidseitig übereinstimmen, einschließlich Reihenfolge, Schreibung und Zeilenenden', () => {
  const p = plan();
  const draft = { ...project(), addresses: [5, 8], program: 'IF ??? ä\r\n(* ohne ST-Prüfung *)\r\n' };
  const expected = doc(p, draft, links().reverse());
  const raw = bytes(JSON.stringify(reverseKeys(expected), null, 2).replace(/\n/g, '\r\n'));
  assert.deepEqual(runner.decode(raw, reverseKeys(p), reverseKeys(draft)), expected);
  assert.equal(runner.encode(reverseKeys(expected)), runner.encode(expected));
  assert.deepEqual(runner.create(p, draft).project, draft);
  for (const [label, alter] of [
    ['Adresse der nicht verlinkten Busstation', (next) => { next.stations[0].address = 7; }],
    ['ID der nicht verlinkten Busstation', (next) => { next.stations[0].id = 41; }],
    ['weitere Busstation', (next) => { next.stations.push({ ...next.stations[0], id: 3, address: 10 }); }],
    ['Bus-Stationsreihenfolge', (next) => { next.stations.reverse(); }],
  ]) {
    const next = clone(p);
    alter(next);
    assert.deepEqual(runner.create(next, draft).plan, next, label);
    rejects(() => runner.decode(raw, next, draft), `anderer aktueller Busplan: ${label}`);
    rejects(() => runner.decode(json({ ...expected, plan: next }), p, draft), `anderer gespeicherter Busplan: ${label}`);
  }
  for (const [label, alter] of [
    ['Zeilenenden', (next) => { next.program = next.program.replace(/\r\n/g, '\n'); }],
    ['ST-Leerraum', (next) => { next.program += ' '; }],
    ['fehlender Schlussumbruch', (next) => { next.program = next.program.trimEnd(); }],
    ['Simulator-Adressreihenfolge', (next) => { next.addresses.reverse(); }],
    ['Symbolreihenfolge', (next) => { next.symbols.reverse(); }],
    ['Schreibung des Symbolnamens', (next) => { next.symbols[0].name = 'start'; }],
    ['anderes Symbolbit', (next) => { next.symbols[0].bit++; }],
    ['andere Symboladresse', (next) => { next.symbols[0].address = 8; }],
  ]) {
    const next = clone(draft);
    alter(next);
    assert.deepEqual(runner.create(p, next).project, next, label);
    rejects(() => runner.decode(raw, p, next), `anderer aktueller ST-Entwurf: ${label}`);
    // Leere Links trennen den Vergleich der Projektstände von eventuellen Symbolkonflikten in der Datei.
    rejects(() => runner.decode(json(doc(p, next, [])), p, draft), `anderer gespeicherter ST-Entwurf: ${label}`);
  }
  rejects(() => runner.decode(raw, undefined, draft), 'fehlender aktueller Plan');
  rejects(() => runner.decode(raw, p, undefined), 'fehlender aktueller Entwurf');
});

test('Beide Snapshots und Links sind tiefe Kopien; keine Mutation von Eingabe, Kontext oder Dateibytes', () => {
  const original = freezeTree(reverseKeys(doc()));
  const current = freezeTree({ p: plan(), draft: project() });
  const raw = json(original);
  const savedBytes = Uint8Array.from(raw);
  const copies = [runner.validate(original), runner.decode(raw, current.p, current.draft), runner.create(original.plan, original.project)];
  for (const [i, copy] of copies.entries()) {
    assert.deepEqual(copy, i < 2 ? doc() : doc(plan(), project(), []));
    independent(original, copy, 'keine Referenzen auf Eingabe');
    independent(current, copy, 'keine Referenzen auf aktuelle Snapshots');
    for (const other of copies.slice(0, i)) independent(other, copy, 'keine geteilten Ausgabereferenzen');
  }
  const channels = runner.channels(original, 2);
  independent(original, channels, 'Kanalmodell kopiert');
  independent(channels, runner.channels(original, 2), 'kein geteiltes Kanalmodell');
  assert.deepEqual(JSON.parse(runner.encode(original)), doc());
  assert.deepEqual(raw, savedBytes);
  assert.deepEqual(original, reverseKeys(doc()));
});

test('Strikter Dateiimport: doppelte und maskierte Schlüssel, Tiefe, Ganzzahlen und UTF-8', () => {
  const text = JSON.stringify(doc());
  for (const [key, duplicate] of [
    ['"version":1', '"version":1,"version":1'],
    ['"config":', '"config":[],"c\\u006fnfig":'],
    ['"program":', '"program":"verworfen","pr\\u006fgram":'],
    ['"symbol":"Start"', '"symbol":"Start","\\u0073ymbol":"Start"'],
  ]) {
    const bad = text.replace(key, duplicate);
    assert.notEqual(bad, text);
    assert.deepEqual(JSON.parse(bad), doc(), 'JSON.parse allein verliert den doppelten Schlüssel');
    rejects(() => runner.decode(bytes(bad), plan(), project()), `doppelter Schlüssel ${key}`, /Doppelter JSON-Schlüssel/i);
  }
  const nested = '['.repeat(40) + '"Start"' + ']'.repeat(40);
  rejects(() => runner.decode(bytes(text.replace('"symbol":"Start"', `"symbol":${nested}`)), plan(), project()),
    'Tiefengrenze', /zu tief verschachtelt/i);
  const rounded = text.replace('"bit":3', '"bit":3.00000000000000001');
  assert.deepEqual(JSON.parse(rounded), doc());
  rejects(() => runner.decode(bytes(rounded), plan(), project()), 'gerundete Nicht-Ganzzahl', /ganzzahlig/i);
  for (const bad of [text.slice(0, -1), `${text}\n{}`, 'null', '[]', '{}', `\ufeff${text}`]) {
    rejects(() => runner.decode(bytes(bad), plan(), project()), 'ungültiges JSON oder Wurzelobjekt');
  }
  for (const bad of [text, bytes(text).buffer, new Uint16Array(8)]) {
    rejects(() => runner.decode(bad, plan(), project()), 'keine Uint8Array-Dateibytes', /Uint8Array/);
  }
  // Ungültiges UTF-8 innerhalb eines Strings, nicht lediglich ein ohnehin ungültiges JSON-Zeichen.
  const replacement = doc(plan(), { ...project(), program: '\uFFFD' });
  const parts = JSON.stringify(replacement).split('\uFFFD');
  assert.equal(parts.length, 2);
  const invalid = Uint8Array.from([...bytes(parts[0]), 0xff, ...bytes(parts[1])]);
  assert.deepEqual(runner.decode(json(replacement), replacement.plan, replacement.project), replacement);
  rejects(() => runner.decode(invalid, replacement.plan, replacement.project), 'kein Ersatz für ungültiges UTF-8', /UTF-8/i);
});

test('Rohdateigrenze von 2 MiB zählt UTF-8-Bytes und JSON-Leerraum', () => {
  const draft = { ...project(), program: '(* Größe: 🧪 *)\r\nLampe := Start;\n' };
  const expected = doc(plan(), draft);
  const text = JSON.stringify(expected);
  const atLimit = text + ' '.repeat(2_097_152 - bytes(text).byteLength);
  assert.equal(bytes(atLimit).byteLength, runner.MAX_BYTES);
  assert.deepEqual(runner.decode(bytes(atLimit), expected.plan, draft), expected);
  const over = `${atLimit} `;
  assert.ok(over.length < runner.MAX_BYTES, 'eine Zeichenzählung würde die zu große Datei akzeptieren');
  assert.equal(bytes(over).byteLength, 2_097_153);
  rejects(() => runner.decode(bytes(over), expected.plan, draft), '2 MiB plus ein Byte', /2\s*MiB|2[.\s]?097[.\s]?152/i);
});

test('64 KiB V2-Projektgrenze gilt vor Import und Export, ohne Quelltextnormalisierung im Runner-Snapshot', () => {
  const seed = { ...project(), program: '🧪ä"\\\t\r\n\r'.repeat(16) };
  const atLimit = { ...seed, program: seed.program + 'x'.repeat(65_536 - storedV2Bytes(seed)) };
  const overLimit = { ...atLimit, program: `${atLimit.program}x` };
  assert.equal(storedV2Bytes(atLimit), 65_536);
  assert.equal(storedV2Bytes(overLimit), 65_537);
  const full = doc(plan(), atLimit);
  assert.deepEqual(runner.validate(full), full);
  assert.deepEqual(runner.create(full.plan, atLimit).project, atLimit);
  const output = bytes(runner.encode(full));
  // Eindeutige Symbolreferenzen und die Grenzen der Snapshots verhindern gültige 2-MiB-Exporte.
  assert.ok(output.byteLength <= runner.MAX_BYTES);
  assert.deepEqual(runner.decode(output, full.plan, atLimit), full);
  const tooLarge = doc(full.plan, overLimit);
  assert.ok(json(tooLarge).byteLength < runner.MAX_BYTES, 'innere Grenze, nicht die Dateigröße');
  for (const action of [() => runner.create(full.plan, overLimit), () => runner.validate(tooLarge),
    () => runner.encode(tooLarge), () => runner.decode(json(tooLarge), full.plan, overLimit)]) {
    rejects(action, 'V2-Projekt einen UTF-8-Byte zu groß', /64\s*KiB|65[.\s]?536/i);
  }
});
