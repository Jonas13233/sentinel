'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const bus = require('../../web/bus-plan.js');
const gsd = require('../../web/gsd.js');
const io = require('../../web/io-map.js');

const example = (name) => Uint8Array.from(fs.readFileSync(path.join(__dirname, "../..", 'examples', name)));
const bytes = (text) => new TextEncoder().encode(text);
const parseExample = (name) => JSON.parse(new TextDecoder().decode(example(name)));
const plan = () => parseExample('lernstation.bus.json');
const project = () => {
  const { addresses, program, symbols } = parseExample('symbolik.json');
  return { addresses, program, symbols };
};
const ch = (stationId, slot, direction, channel) => ({ stationId, slot, direction, channel, type: 'BOOL' });
const link = (stationId, slot, direction, channel, symbol) => ({ ...ch(stationId, slot, direction, channel), symbol });
const knownLinks = () => [link(2, 2, 'DI', 3, 'Start'), link(2, 2, 'DO', 5, 'Lampe')];
const mapping = (p = plan(), draft = project(), links = knownLinks()) => ({
  format: 'sentinel-io-map', version: 1, profile: 'lernstation-v1', plan: p, project: draft, links,
});
const json = (value) => bytes(JSON.stringify(value));
const dataCopy = (value) => JSON.parse(JSON.stringify(value));

function rejects(action, label) {
  assert.throws(action, (error) => {
    assert.ok(error instanceof Error && error.message.trim(), label);
    assert.doesNotMatch(error.message, /unexpected (?:token|end)|not valid for encoding|maximum call stack size exceeded/i, label);
    return true;
  }, label);
}

function rejectsMap(map, label) {
  rejects(() => io.validate(map), `${label}: validate`);
  rejects(() => io.decode(json(map), plan(), project()), `${label}: decode`);
}

function freezeTree(value) {
  if (value !== null && typeof value === 'object') {
    Object.values(value).forEach(freezeTree);
    Object.freeze(value);
  }
  return value;
}

function recordNodes(value, nodes = new Set()) {
  if (value !== null && typeof value === 'object' && !nodes.has(value)) {
    nodes.add(value);
    for (const child of Object.values(value)) recordNodes(child, nodes);
  }
  return nodes;
}

function disjoint(source, result, label) {
  const sourceNodes = recordNodes(source);
  for (const node of recordNodes(result)) assert.ok(!sourceNodes.has(node), label);
}

function reverseKeys(value) {
  if (Array.isArray(value)) return value.map(reverseKeys);
  if (value !== null && typeof value === 'object') {
    return Object.fromEntries(Object.entries(value).reverse().map(([key, child]) => [key, reverseKeys(child)]));
  }
  return value;
}

const sortChannels = (list) => [...list].sort((a, b) => a.stationId - b.stationId || a.slot - b.slot
  || a.direction.localeCompare(b.direction) || a.channel - b.channel);

function range(n, make) {
  return Array.from({ length: n }, (_, index) => make(index));
}

test('Beispieldatei enthält beide Originalstände und genau die zwei virtuellen BOOL-Zuordnungen', () => {
  const p = plan();
  const draft = project();
  const expected = mapping(p, draft);
  assert.deepEqual(p.types, [gsd.parse(example('lernstation.gsd'))]);
  assert.deepEqual(parseExample('lernstation.io.json'), expected);
  assert.deepEqual(io.create(p, draft), { ...expected, links: [] });
  assert.deepEqual(io.decode(example('lernstation.io.json'), p, draft), expected);
  const encoded = io.encode(expected);
  assert.equal(typeof encoded, 'string');
  assert.deepEqual(JSON.parse(encoded), expected);
  assert.deepEqual(io.decode(bytes(encoded), p, draft), expected);
  assert.equal(p.stations.find(({ id }) => id === 2).address, 9);
  assert.deepEqual(draft.symbols.map(({ address }) => address), [5, 5]);
});

test('Browser-Global bietet denselben Offline-Modellvertrag wie CommonJS', () => {
  const context = vm.createContext({ TextEncoder, TextDecoder, Uint8Array });
  context.window = context;
  for (const name of ['bus-plan.js', 'io-map.js']) {
    const filename = path.join(__dirname, "../..", 'web', name);
    vm.runInContext(fs.readFileSync(filename, 'utf8'), context, { filename });
  }
  const model = context.SentinelIOMap;
  assert.ok(model);
  assert.equal(model.MAX_BYTES, io.MAX_BYTES);
  assert.equal(model.FIXED_PLAN_MESSAGE, io.FIXED_PLAN_MESSAGE);
  for (const key of ['create', 'validate', 'channels', 'encode', 'decode']) assert.equal(typeof model[key], 'function', key);
  context.planText = JSON.stringify(plan());
  context.projectText = JSON.stringify(project());
  context.fileBytes = example('lernstation.io.json');
  const encoded = vm.runInContext(`SentinelIOMap.encode(SentinelIOMap.decode(
    fileBytes, JSON.parse(planText), JSON.parse(projectText)))`, context);
  assert.deepEqual(JSON.parse(encoded), mapping());
});

test('Kanäle folgen nur bestückten Plätzen und beginnen je Richtung bei Null', () => {
  const map = io.create(plan(), project());
  const expected = [
    ...range(8, (index) => ch(1, 1, 'DI', index)),
    ...range(8, (index) => ch(1, 2, 'DO', index)),
    ...range(16, (index) => ch(2, 2, 'DI', index)),
    ...range(16, (index) => ch(2, 2, 'DO', index)),
  ];
  assert.deepEqual(sortChannels(io.channels(map)), expected);
  assert.deepEqual(sortChannels(io.channels({ ...map, links: knownLinks() })), expected);
  const unbestueckt = plan();
  unbestueckt.stations[0].slots = [];
  assert.deepEqual(sortChannels(io.channels(io.create(unbestueckt, project()))), expected.slice(16));
});

test('Bewusstes Zuordnen und Lösen: leere und lückenhafte Stände bleiben speicherbar', () => {
  const p = plan();
  const draft = project();
  const empty = freezeTree(io.create(p, draft));
  const first = io.validate({ ...empty, links: [link(2, 2, 'DI', 3, 'sTaRt')] });
  assert.equal(first.links.length, 1);
  assert.equal(first.links[0].symbol.toUpperCase(), 'START');
  assert.equal(first.project.symbols[0].name, 'Start');
  assert.deepEqual(first.project.symbols, draft.symbols);
  const imported = io.decode(bytes(io.encode(first)), p, draft);
  assert.deepEqual(imported, first);
  assert.equal(io.channels(imported).length, 48);
  const released = io.validate({ ...imported, links: [] });
  assert.deepEqual(released, empty);
  assert.deepEqual(io.decode(bytes(io.encode(released)), p, draft), empty);
  assert.equal(imported.links.length, 1);
});

test('Kanalidentität umfasst Station, Steckplatz und Richtung; auch oberste Kanäle sind gültig', () => {
  const draft = project();
  draft.symbols.push({ name: 'StartZwei', address: 5, port: 'I', bit: 15 });
  const acrossStationsAndDirections = [
    link(1, 1, 'DI', 0, 'Start'), link(2, 2, 'DI', 0, 'StartZwei'), link(2, 2, 'DO', 0, 'Lampe'),
  ];
  assert.deepEqual(io.validate(mapping(plan(), draft, acrossStationsAndDirections)).links, acrossStationsAndDirections);
  for (const [station, slot, hi] of [[1, 1, 7], [2, 2, 15]]) {
    assert.equal(io.validate(mapping(plan(), draft, [link(station, slot, 'DI', hi, 'Start')])).links[0].channel, hi);
  }
  for (const [station, slot, hi] of [[1, 2, 7], [2, 2, 15]]) {
    assert.equal(io.validate(mapping(plan(), draft, [link(station, slot, 'DO', hi, 'Lampe')])).links[0].channel, hi);
  }
  const twoSlots = plan();
  twoSlots.stations[1].slots.push({ position: 3, ident: 23089, module: 2 });
  const links = [link(2, 2, 'DI', 0, 'Start'), link(2, 3, 'DI', 0, 'StartZwei')];
  assert.deepEqual(io.validate(mapping(twoSlots, draft, links)).links, links);
});

test('Kanal- und Symbolkonflikte, falsche Richtung, unbelegte Plätze und ungültige Kanäle werden abgelehnt', () => {
  const withInput = (patch) => [{ ...knownLinks()[0], ...patch }];
  for (const [label, links] of [
    ['doppelter Link', [...knownLinks(), knownLinks()[0]]],
    ['gleiches Symbol an anderem Kanal, andere Schreibung', [...knownLinks(), link(1, 1, 'DI', 3, 'START')]],
    ['unbekanntes Symbol', withInput({ symbol: 'Fehlt' })],
    ['DI mit Q-Symbol', withInput({ symbol: 'Lampe' })],
    ['DO mit I-Symbol', [link(2, 2, 'DO', 3, 'Start')]],
    ['keine Richtung I', withInput({ direction: 'I' })],
    ['keine Richtung di', withInput({ direction: 'di' })],
    ['nur BOOL', withInput({ type: 'BYTE' })],
    ['Stationsadresse statt Stations-ID', withInput({ stationId: 9 })],
    ['Stations-ID als String', withInput({ stationId: '2' })],
    ['unbestückter Platz', withInput({ slot: 1 })],
    ['Platz als String', withInput({ slot: '2' })],
    ['kein DI auf DO-Modul', withInput({ stationId: 1 })],
    ['kein DO auf DI-Modul', [link(1, 1, 'DO', 3, 'Lampe')]],
    ['DI8 am 8-DI-Modul', [link(1, 1, 'DI', 8, 'Start')]],
    ['DO8 am 8-DO-Modul', [link(1, 2, 'DO', 8, 'Lampe')]],
    ['DO16 am Kombimodul', [link(2, 2, 'DO', 16, 'Lampe')]],
    ...[-1, 1.5, 16, '3', null, true].map((channel) => [`DI-Kanal ${JSON.stringify(channel)}`, withInput({ channel })]),
  ]) rejectsMap(mapping(plan(), project(), links), label);

  const draft = project();
  draft.symbols.push({ name: 'StartZwei', address: 5, port: 'I', bit: 1 });
  const conflict = mapping(plan(), draft, [link(2, 2, 'DI', 3, 'Start'), link(2, 2, 'DI', 3, 'StartZwei')]);
  rejects(() => io.validate(conflict), 'zwei gültige I-Symbole am selben Kanal');
  rejects(() => io.decode(json(conflict), conflict.plan, draft), 'derselbe Konflikt bei exakt passendem Kontext');
});

test('Erlaubt ist der vollständige GSD-Modellstand, nicht nur Identnummer, Namen oder Kanalbytes', () => {
  for (const [field, alter] of [
    ['Modellname', (type) => { type.name += ' 2'; }],
    ['Hersteller', (type) => { type.vendor += ' 2'; }],
    ['Revision', (type) => { type.revision++; }],
    ['Max_Module', (type) => { type.maxModules++; }],
    ['Max_Input_Len', (type) => { type.maxInputLen++; }],
    ['Max_Output_Len', (type) => { type.maxOutputLen++; }],
    ['Max_Data_Len', (type) => { type.maxDataLen++; }],
    ['Max_User_Prm_Data_Len', (type) => { type.maxUserPrmDataLen = 3; }],
    ['Parameter-Vorgabe', (type) => { type.userPrmData[2]++; }],
    ['Modulname', (type) => { type.modules[1].name += ' 2'; }],
    ['Konfigurationsbyte', (type) => { type.modules[2].config[0]++; }],
    ['Reihenfolge der Moduldefinitionen', (type) => { type.modules.reverse(); }],
    ['zusätzliche Definition', (type) => { type.modules.push({ name: 'Leer', config: [0] }); }],
  ]) {
    const p = plan();
    alter(p.types[0]);
    assert.deepEqual(bus.validate(p), p, `isolierte, BusPlan-gültige Änderung: ${field}`);
    const draft = project();
    const map = mapping(p, draft, []);
    rejects(() => io.create(p, draft), `${field}: gleicher Typ, anderer Modellstand`);
    rejects(() => io.validate(map), `${field}: eingebetteter Modellstand`);
    rejects(() => io.decode(json(map), p, draft), `${field}: auch bei passendem Fremdstand`);
  }

  const mixed = plan();
  const otherIdent = mixed.types[0].ident + 1;
  const otherType = { ...dataCopy(mixed.types[0]), ident: otherIdent };
  mixed.types.push(otherType);
  const station = mixed.stations[0];
  station.ident = otherIdent;
  station.slots = []; // Fremdtyp auch unbestückt ablehnen; verlinkt ist nur die Lernstation.
  assert.deepEqual(bus.validate(mixed), mixed);
  rejects(() => io.create(mixed, project()), 'weiterer, fremder Gerätetyp');
});

test('Das DP-Runner-Festprofil sperrt die alte Lernzuordnung auch ohne Links und beim Import', () => {
  const fixed = freezeTree(bus.addFixedStation(bus.addFixedStation(bus.empty(), 5), 9));
  const draft = project();
  const learningMap = mapping();
  const reason = /DP-Runner-Festprofil \(Busplan V2\).*E\/A-Zuordnung.*Dateiimport.*Signalprobe.*gesperrt/;
  assert.equal(bus.validate(fixed).version, 2);
  assert.throws(() => io.create(fixed, draft), reason);
  assert.throws(() => io.decode(json(learningMap), fixed, draft), reason);
  for (const links of [[], knownLinks()]) {
    const imported = freezeTree(mapping(fixed, draft, links));
    assert.throws(() => io.validate(imported), reason);
    assert.throws(() => io.channels(imported), reason);
    assert.throws(() => io.encode(imported), reason);
    assert.throws(() => io.decode(json(imported), plan(), draft), reason);
  }
  assert.deepEqual(io.decode(json(learningMap), plan(), project()), learningMap);

  const v1Ident23 = plan();
  v1Ident23.types[0].ident = 23;
  for (const station of v1Ident23.stations) {
    station.ident = 23;
    for (const slot of station.slots) slot.ident = 23;
  }
  assert.deepEqual(bus.validate(v1Ident23), v1Ident23);
  assert.throws(() => io.create(v1Ident23, draft), /exakten Lernstation-Typstand/);
  assert.throws(() => io.create({ ...plan(), version: 2 }, draft), /Ungültiger Busentwurf/);
});

test('Beim aktiven Festprofil hat die Importsperre Vorrang vor Dateidiagnosen', () => {
  const fixed = bus.addFixedStation(bus.empty(), 5);
  const draft = project();
  for (const [invalid, fileError] of [
    [new Uint8Array(io.MAX_BYTES + 1), /Grenze von 2 MiB/],
    [Uint8Array.of(0xff), /kein gültiger UTF-8-Text/],
    [bytes('{'), /JSON/],
    [null, /Dateibytes \(Uint8Array\)/],
  ]) {
    assert.throws(() => io.decode(invalid, fixed, draft), { message: io.FIXED_PLAN_MESSAGE });
    assert.throws(() => io.decode(invalid, plan(), draft), fileError);
  }
  const invalidFixed = { ...fixed, master: 3 };
  assert.throws(() => io.decode(Uint8Array.of(0xff), invalidFixed, draft), /kein gültiger UTF-8-Text/);
  assert.throws(() => io.decode(json(mapping()), invalidFixed, draft), /Ungültiger Busentwurf/);
});

test('Datei und Entwurf erzwingen exakte Felder, V2-Symbole sowie gültige Adressen und Bits', () => {
  for (const [field, alter] of [
    ['falsches Format', (map) => { map.format = 'sentinel-dp-plan'; }],
    ['falsche Version', (map) => { map.version = 2; }],
    ['Version als String', (map) => { map.version = '1'; }],
    ['fremdes Profil', (map) => { map.profile = 'anderes-v1'; }],
    ['Zusatzfeld am Mapping', (map) => { map.approved = true; }],
    ['fehlende Links', (map) => { delete map.links; }],
    ['Links nicht als Array', (map) => { map.links = {}; }],
    ['Zusatzfeld am Link', (map) => { map.links[0].address = 9; }],
    ['fehlender Linktyp', (map) => { delete map.links[0].type; }],
    ['Zusatzfeld im Plan', (map) => { map.plan.stations[1].slots[0].label = 'DI/DO'; }],
    ['doppelte Bus-Stations-ID', (map) => { map.plan.stations[0].id = 2; }],
    ['Bus-Modulindex nicht definiert', (map) => { map.plan.stations[1].slots[0].module = 3; }],
    ['Bus-Platz nicht als Ganzzahl', (map) => { map.plan.stations[1].slots[0].position = 2.5; }],
  ]) {
    const map = mapping();
    alter(map);
    rejectsMap(map, field);
  }
  rejects(() => io.encode({ ...mapping(), version: 2 }), 'Export kein ungültiges Mapping');
  for (const [field, alter] of [
    ['Projektversion gehört nicht zum Entwurf', (draft) => { draft.version = 2; }],
    ['kein ST-Text', (draft) => { draft.program = null; }],
    ['keine Adressen', (draft) => { draft.addresses = []; }],
    ['Adresse doppelt', (draft) => { draft.addresses.push(5); }],
    ['reservierte Adresse', (draft) => { draft.addresses.push(2); }],
    ['Adresse außerhalb des Bereichs', (draft) => { draft.addresses.push(126); }],
    ['Adresse als String', (draft) => { draft.addresses = ['5']; }],
    ['Symbole fehlen', (draft) => { delete draft.symbols; }],
    ['keine V2-Symbole', (draft) => { draft.symbols = []; }],
    ['Zusatzfeld am Symbol', (draft) => { draft.symbols[0].type = 'BOOL'; }],
    ['reservierter Symbolname', (draft) => { draft.symbols[0].name = 'bOoL'; }],
    ['reservierter direkter Stationsname', (draft) => { draft.symbols[0].name = 's05'; }],
    ['nicht-ASCII Symbolname', (draft) => { draft.symbols[0].name = 'Stärt'; }],
    ['Symbolname enthält Satzzeichen', (draft) => { draft.symbols[0].name = 'Start!'; }],
    ['Symbolname ungeachtet Schreibung doppelt', (draft) => { draft.symbols[1].name = 'START'; }],
    ['Signal doppelt', (draft) => { draft.symbols[1].port = 'I'; }],
    ['Symboladresse nicht im Entwurf', (draft) => { draft.symbols[0].address = 9; }],
    ['unbekannter Port', (draft) => { draft.symbols[0].port = 'DI'; }],
    ...[-1, 16, 0.5, '0', null, false].map((bit) => [
      `Symbolbit ${JSON.stringify(bit)}`, (draft) => { draft.symbols[0].bit = bit; },
    ]),
  ]) {
    const p = plan();
    const draft = project();
    alter(draft);
    rejects(() => io.create(p, draft), field);
    rejectsMap(mapping(p, draft, []), field); // Keine unbekannten Linknamen als konkurrierender Fehler.
  }
});

test('Die bestehende BusPlan-Grenze von 32 Stationen bleibt wirksam', () => {
  const p = plan();
  const draft = project();
  const addStation = (index) => ({
    id: index + 3, address: index + 20, ident: p.types[0].ident, slots: [], parameters: [0, 2, 16],
  });
  p.stations.push(...range(30, addStation));
  const atLimit = mapping(p, draft);
  assert.equal(io.create(p, draft).plan.stations.length, 32);
  assert.deepEqual(io.decode(json(atLimit), p, draft), atLimit);
  const tooMany = dataCopy(p);
  tooMany.stations.push(addStation(30));
  rejects(() => io.create(tooMany, draft), '33 Busstationen');
  rejectsMap(mapping(tooMany, draft), '33 eingebettete Busstationen');
});

test('JSON-Zeilen und ST-Zeilenenden sind normalisierbar, Objektschlüsselreihenfolge ist unerheblich', () => {
  const draft = project();
  draft.program = '(* Zeile mit "plan" und {Klammern} *)\nLampe := Start;\n';
  const expected = mapping(plan(), draft);
  const input = reverseKeys(dataCopy(expected));
  input.project.program = '(* Zeile mit "plan" und {Klammern} *)\r\nLampe := Start;\r';
  const encoded = JSON.stringify(input, null, 2).replace(/\n/g, '\r\n');
  const local = reverseKeys(dataCopy(draft));
  local.program = draft.program.replace(/\n/g, '\r\n');
  assert.deepEqual(io.decode(bytes(encoded), reverseKeys(plan()), draft), expected);
  assert.deepEqual(io.decode(json(expected), reverseKeys(plan()), local), expected);
  assert.deepEqual(io.create(plan(), local).project, draft);
  assert.deepEqual(JSON.parse(io.encode(input)), expected);
});

test('Schon eine gültige Kontextänderung lässt den eingebetteten Stand veralten', () => {
  const p = plan();
  const draft = project();
  draft.addresses.push(6);
  const original = mapping(p, draft);
  const source = json(original);
  assert.deepEqual(io.decode(source, p, draft), original);
  for (const [field, alter] of [
    ['Master', (next) => { next.master = 3; }],
    ['Busadresse einer nicht verlinkten Station', (next) => { next.stations[0].address = 7; }],
    ['Parameter an einer nicht verlinkten Station', (next) => { next.stations[0].parameters[1]++; }],
    ['zusätzliche Bestückung', (next) => { next.stations[0].slots.push({ position: 3, ident: 23089, module: 0 }); }],
    ['Reihenfolge der Stationen', (next) => { next.stations.reverse(); }],
  ]) {
    const next = dataCopy(p);
    alter(next);
    assert.deepEqual(io.validate(mapping(next, draft)).plan, next, `gültige Abweichung: ${field}`);
    rejects(() => io.decode(source, next, draft), `anderer Busplan: ${field}`);
  }
  for (const [field, alter] of [
    ['anderer ST-Text', (next) => { next.program = 'Lampe := NOT Start;\n'; }],
    ['zusätzliches Leerzeichen im ST-Text', (next) => { next.program = next.program.replace(';', '; '); }],
    ['fehlender finaler Zeilenumbruch', (next) => { next.program = next.program.trimEnd(); }],
    ['andere Reihenfolge der Simulatoradressen', (next) => { next.addresses.reverse(); }],
    ['andere Reihenfolge der Symbole', (next) => { next.symbols.reverse(); }],
    ['andere Originalschreibung eines Symbolnamens', (next) => { next.symbols[0].name = 'start'; }],
    ['geändertes Symbolbit', (next) => { next.symbols[0].bit++; }],
    ['geänderte Symboladresse', (next) => { next.symbols[0].address = 6; }],
  ]) {
    const next = dataCopy(draft);
    alter(next);
    assert.deepEqual(io.create(p, next).project, next, `gültige Abweichung: ${field}`);
    rejects(() => io.decode(source, p, next), `anderer ST-Entwurf: ${field}`);
  }
  rejects(() => io.decode(source, null, draft), 'fehlender aktueller Plan');
  rejects(() => io.decode(source, p, undefined), 'fehlender aktueller Entwurf');
});

test('JSON-Import weist auch maskierte doppelte Schlüssel und ungültige Eingabebytes zurück', () => {
  const original = JSON.stringify(mapping());
  for (const [key, duplicate] of [
    ['"version":1', '"version":1,"version":1'],
    ['"program":', '"program":"verworfen","pr\\u006fgram":'],
    ['"ident":23089', '"ident":23089,"\\u0069dent":23089'],
    ['"position":2', '"position":2,"position":2'],
    ['"symbol":"Start"', '"symbol":"Start","\\u0073ymbol":"Start"'],
  ]) {
    const bad = original.replace(key, duplicate);
    assert.notEqual(bad, original);
    assert.deepEqual(JSON.parse(bad), mapping(), 'JSON.parse allein verliert den doppelten Schlüssel');
    rejects(() => io.decode(bytes(bad), plan(), project()), `doppelter Schlüssel ${key}`);
  }
  for (const bad of [original.slice(0, -1), `${original}null`, 'null', '[]', '{}', '']) {
    rejects(() => io.decode(bytes(bad), plan(), project()), 'ungültiges JSON oder Wurzelobjekt');
  }
  for (const bad of [original, [...bytes(original)], bytes(original).buffer, new Uint16Array(8)]) {
    rejects(() => io.decode(bad, plan(), project()), 'Dateieingabe ist kein Uint8Array');
  }

  const draft = { ...project(), program: '(* Ersatz: \uFFFD *)\n' };
  const text = JSON.stringify(mapping(plan(), draft));
  const [before, after] = text.split('\uFFFD');
  assert.ok(after);
  const bad = Uint8Array.from([...bytes(before), 0xff, ...bytes(after)]);
  assert.deepEqual(io.decode(bytes(text), plan(), draft).project, draft);
  rejects(() => io.decode(bad, plan(), draft), 'ungültiges UTF-8 darf nicht mit Ersatzzeichen importiert werden');
});

test('2 MiB begrenzen UTF-8-Dateibytes einschließlich Leerraum, nicht Zeichen', () => {
  assert.equal(io.MAX_BYTES, 2 * 1024 * 1024);
  const p = plan();
  const draft = { ...project(), program: '(* äußere Größe *)\nLampe := Start;\n' };
  const value = mapping(p, draft);
  const source = JSON.stringify(value);
  const exact = source + ' '.repeat(io.MAX_BYTES - bytes(source).byteLength);
  assert.equal(bytes(exact).byteLength, io.MAX_BYTES);
  assert.deepEqual(io.decode(bytes(exact), p, draft), value);
  assert.ok(`${exact} `.length < io.MAX_BYTES);
  rejects(() => io.decode(bytes(`${exact} `), p, draft), '2 MiB plus ein UTF-8-Byte');
});

test('Entwurfsgrenzen: 65.536 ST-Zeichen, 1 bis 256 Symbole und 0 bis 256 Links', () => {
  const long = { ...project(), program: '(*' + 'x'.repeat(65532) + '*)' };
  assert.equal(long.program.length, 65536);
  const atProgramLimit = io.create(plan(), long);
  assert.deepEqual(io.decode(bytes(io.encode(atProgramLimit)), plan(), long), atProgramLimit);
  const overlong = { ...long, program: long.program + ' ' };
  rejects(() => io.create(plan(), overlong), '65.537 ST-Zeichen');
  rejects(() => io.decode(json(mapping(plan(), overlong, [])), plan(), overlong), 'zu langer ST-Text beim Import');

  const minimum = { ...project(), symbols: project().symbols.slice(0, 1) };
  assert.equal(io.create(plan(), minimum).project.symbols.length, 1);
  const addresses = [0, 1, 3, 4, 5, 6, 7, 125];
  const p = plan();
  p.stations = addresses.map((_, index) => ({
    ...dataCopy(p.stations[1]), id: index + 1, address: 10 + index,
  }));
  const draft = { addresses, program: '', symbols: [] };
  const links = [];
  for (const [index, address] of addresses.entries()) {
    for (const [port, direction] of [['I', 'DI'], ['Q', 'DO']]) {
      for (let bit = 0; bit < 16; bit++) {
        const name = `Signal_${address}_${port}${bit}`;
        draft.symbols.push({ name, address, port, bit });
        links.push(link(index + 1, 2, direction, bit, name));
      }
    }
  }
  assert.equal(io.create(p, draft).project.symbols.length, 256);
  const full = mapping(p, draft, links);
  assert.equal(links.length, 256);
  assert.deepEqual(io.validate(full), full);
  assert.deepEqual(io.decode(bytes(io.encode(full)), p, draft), full);
  const overSymbols = { ...draft, addresses: [...addresses, 124], symbols: [
    ...draft.symbols, { name: 'Ausserhalb', address: 124, port: 'Q', bit: 15 },
  ] };
  rejects(() => io.create(p, overSymbols), '257 ansonsten gültige Symbole');
  rejects(() => io.decode(json(mapping(p, overSymbols, [])), p, overSymbols), '257 Symbole beim Import');

  // Bei 256 Symbolen kann der 257. Link nicht auch ein neues Symbol belegen.
  const otherChannel = dataCopy(p);
  otherChannel.stations[0].slots.push({ position: 3, ident: 23089, module: 2 });
  const overLinks = mapping(otherChannel, draft, [...links, link(1, 3, 'DI', 0, 'Signal_0_I0')]);
  rejects(() => io.validate(overLinks), '257 Links');
  rejects(() => io.decode(json(overLinks), otherChannel, draft), '257 Links beim Import');
});

test('Mapping gibt keine ST-Syntaxfreigabe und speichert ST lediglich als Text', () => {
  const draft = { ...project(), program: 'IF ???\n' };
  const value = mapping(plan(), draft);
  assert.deepEqual(io.validate(value), value);
  assert.deepEqual(io.decode(bytes(io.encode(value)), plan(), draft), value);
});

test('Modellfunktionen verändern weder Eingaben noch teilen Kopien verschachtelte Referenzen', () => {
  const source = freezeTree(mapping());
  const input = json(source);
  const originalBytes = Uint8Array.from(input);
  const created = io.create(source.plan, source.project);
  const validated = io.validate(source);
  const decoded = io.decode(input, source.plan, source.project);
  assert.deepEqual(validated, source);
  assert.deepEqual(decoded, source);
  assert.deepEqual(JSON.parse(io.encode(source)), source);
  assert.deepEqual(input, originalBytes);
  for (const [label, value] of [['create', created], ['validate', validated], ['decode', decoded]]) {
    disjoint(source, value, `${label} muss eine tiefe Kopie liefern`);
  }
  disjoint(validated, io.validate(source), 'erneute Validierung darf keine Kopie teilen');
  disjoint(decoded, io.decode(input, source.plan, source.project), 'erneuter Import darf keine Kopie teilen');
  const channels = io.channels(source);
  disjoint(source, channels, 'Kanalmodell unabhängig vom Mapping');
  const changedContext = freezeTree({ ...source.project, program: 'Lampe := FALSE;\n' });
  rejects(() => io.decode(input, source.plan, changedContext), 'veraltete Datei bleibt auch im Fehlerfall unverändert');
  assert.deepEqual(input, originalBytes);
  assert.deepEqual(source, mapping());
});
