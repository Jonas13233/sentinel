'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const bus = require('./web/bus-plan.js');
const gsd = require('./web/gsd.js');

const example = (name) => fs.readFileSync(path.join(__dirname, 'examples', name));
const fixture = example('lernstation.bus.json');
const gsdFixture = example('lernstation.gsd');
const fixtureText = fixture.toString('utf8');
const planFromFile = () => JSON.parse(fixtureText);
const modelFromGsd = () => gsd.parse(Uint8Array.from(gsdFixture));
const bytes = (text) => new TextEncoder().encode(text);
const reverseKeys = (object) => Object.fromEntries(Object.entries(object).reverse());

function rejects(action, label) {
  assert.throws(action, (error) => {
    assert.ok(error instanceof Error, label);
    assert.ok(error.message.trim(), label);
    // Native Fehler dieser Art wären keine deutschsprachige Dateidiagnose.
    assert.doesNotMatch(error.message, /unexpected (?:token|end)|not valid for encoding|maximum call stack size exceeded/i, label);
    return true;
  }, label);
}

function rejectsEdits(cases) {
  for (const [label, change] of cases) {
    const plan = planFromFile();
    change(plan);
    rejects(() => bus.validate(plan), label);
    rejects(() => bus.decode(bytes(JSON.stringify(plan))), label);
  }
}

test('Node-Roundtrip: Beispieldatei, vollständiger Snapshot aus echter GSD und kanonischer Download', () => {
  const expected = {
    format: 'sentinel-dp-plan', version: 1, master: 2, types: [modelFromGsd()],
    stations: [
      { id: 1, address: 5, ident: 23089, slots: [
        { position: 1, ident: 23089, module: 0 },
        { position: 2, ident: 23089, module: 1 },
      ], parameters: [0, 2, 16] },
      { id: 2, address: 9, ident: 23089, slots: [
        { position: 2, ident: 23089, module: 2 },
      ], parameters: [0, 3, 16] },
    ],
  };
  assert.deepEqual(planFromFile(), expected);
  const decoded = bus.decode(Uint8Array.from(fixture));
  assert.deepEqual(decoded, expected);
  assert.deepEqual(bus.validate(decoded), expected);
  const canonical = bus.encode(decoded);
  assert.equal(typeof canonical, 'string');
  assert.deepEqual(JSON.parse(canonical), expected);
  assert.deepEqual(bus.decode(bytes(canonical)), expected);
  assert.equal(bus.encode(bus.decode(bytes(canonical))), canonical);
  const reordered = reverseKeys({ ...expected,
    types: expected.types.map((type) => reverseKeys({ ...type, modules: type.modules.map(reverseKeys) })),
    stations: expected.stations.map((station) => reverseKeys({ ...station, slots: station.slots.map(reverseKeys) })),
  });
  assert.equal(bus.encode(reordered), canonical);
});

test('leerer Plan und unbestückte Station sind speicherbare Entwürfe; Adressgrenzen sind inklusiv', () => {
  const initial = bus.empty();
  assert.deepEqual(initial, { format: 'sentinel-dp-plan', version: 1, master: 2, types: [], stations: [] });
  assert.deepEqual(bus.decode(bytes(bus.encode(initial))), initial);
  const left = bus.addStation({ ...initial, master: 125 }, modelFromGsd(), 0);
  assert.equal(left.stations[0].address, 0);
  const right = bus.validate({ ...left, master: 0, stations: [{ ...left.stations[0], address: 125, id: 2147483647 }] });
  assert.deepEqual(right.stations[0], { id: 2147483647, address: 125, ident: 23089, slots: [], parameters: [0, 2, 16] });
  assert.deepEqual(bus.decode(bytes(bus.encode(right))), right);
});

test('Dateigröße: gültiges JSON bei genau 1 MiB, nicht ein Byte darüber', () => {
  assert.equal(bus.MAX_BYTES, 1024 * 1024);
  const empty = bus.empty();
  const small = JSON.stringify(empty);
  const atLimit = bytes(small.padEnd(bus.MAX_BYTES, ' '));
  assert.equal(atLimit.byteLength, bus.MAX_BYTES);
  assert.deepEqual(bus.decode(atLimit), empty);
  rejects(() => bus.decode(bytes(small.padEnd(bus.MAX_BYTES + 1, ' '))), 'Dateigröße');
});

test('validate und encode begrenzen den gesamten Download in UTF-8-Bytes, nicht JS-Zeichen', () => {
  const plan = bus.empty();
  const prefix = gsdFixture.toString('utf8').split('Module="8 DI"')[0];
  const modules = Array.from({ length: 64 }, (_, i) => `Module="${i} ${'ä'.repeat(1000)}" 0x10\nEndModule`).join('\n');
  for (let i = 0; i < 9; i++) {
    const type = gsd.parse(bytes(prefix.replace('Ident_Number=0x5A31', `Ident_Number=${i + 1}`) + modules));
    const station = { id: i + 1, address: i + 10, ident: type.ident, slots: [], parameters: type.userPrmData.slice() };
    assert.deepEqual(bus.validate({ ...bus.empty(), types: [type], stations: [station] }).types, [type]);
    plan.types.push(type);
    plan.stations.push(station);
  }
  const text = JSON.stringify(plan);
  assert.ok(text.length < bus.MAX_BYTES);
  assert.ok(bytes(text).byteLength > bus.MAX_BYTES);
  rejects(() => bus.validate(plan), 'aggregierte Downloadgröße');
  rejects(() => bus.encode(plan), 'aggregierte Downloadgröße');
});

test('kanonischer Download: genau 1 MiB mit UTF-8, JSON-Escapes, Flag, Zahlen und Bytefeldern', () => {
  const plan = planFromFile();
  const type = plan.types[0];
  plan.master = -0;
  plan.stations[0].id = 2147483647;
  plan.stations[0].parameters = [9, 10, 255];
  type.maxInputLen = null;
  type.maxOutputLen = 65535;
  const values = [0, 9, 10, 99, 100, 255];
  type.modules = Array.from({ length: 256 }, (_, i) => ({
    name: `Karte ${i} ä🙂\\`,
    config: Array.from({ length: 244 }, (_, j) => values[j % values.length]),
  }));
  let missing = bus.MAX_BYTES - bytes(JSON.stringify(plan)).byteLength;
  assert.ok(missing > 0);
  for (const module of type.modules) {
    const padding = Math.min(missing, 5000);
    module.name += 'ä'.repeat(Math.floor(padding / 2)) + 'x'.repeat(padding % 2);
    missing -= padding;
    if (missing === 0) break;
  }
  assert.equal(bytes(JSON.stringify(plan)).byteLength, bus.MAX_BYTES);
  const validated = bus.validate(plan);
  assert.equal(validated.master, 0);
  const canonical = bytes(bus.encode(plan));
  assert.equal(canonical.byteLength, bus.MAX_BYTES);
  assert.deepEqual(bus.decode(canonical), validated);

  type.modules[0].config[1] = 10; // Eine Ziffer mehr, alle Einzelgrenzen bleiben erfüllt.
  assert.equal(bytes(JSON.stringify(plan)).byteLength, bus.MAX_BYTES + 1);
  const tooLarge = { message: /^Die Busentwurfsdatei überschreitet die Grenze von 1 MiB/ };
  assert.throws(() => bus.validate(plan), tooLarge);
  assert.throws(() => bus.encode(plan), tooLarge);
});

test('direkte JS-API gibt für nicht lesbare Eingaben feste deutsche Diagnosen aus', () => {
  const { proxy, revoke } = Proxy.revocable([], {});
  revoke();
  const diagnosePlan = { message: 'Die Daten des Busentwurfs konnten nicht gelesen werden.' };
  assert.throws(() => bus.validate(proxy), diagnosePlan);
  const plan = planFromFile();
  plan.types[0].modules[0].config = proxy;
  assert.throws(() => bus.validate(plan), diagnosePlan);
  assert.throws(() => bus.encode(plan), diagnosePlan);

  const model = new Proxy(modelFromGsd(), {
    ownKeys() { throw new Error('Untrusted trap message'); },
  });
  assert.throws(() => bus.addStation(bus.empty(), model, 5), {
    message: 'Die Daten des ausgewählten Gerätetyps konnten nicht gelesen werden.',
  });
});

test('decode weist falsche Rohdatentypen, ungültiges UTF-8, Syntaxfehler und große Tiefe ab', () => {
  for (const input of [fixtureText, [...fixture], new Uint16Array(8), new ArrayBuffer(8)]) {
    rejects(() => bus.decode(input), 'kein Uint8Array');
  }
  const badUtf8 = Buffer.from(fixture);
  const word = badUtf8.indexOf('Lernstation');
  assert.ok(word >= 0);
  badUtf8[word] = 0xff; // JSON wäre mit einem Ersetzungszeichen weiterhin syntaktisch gültig.
  rejects(() => bus.decode(Uint8Array.from(badUtf8)), 'ungültiges UTF-8');
  for (const input of ['', '{', `${fixtureText}{}`, fixtureText.replace('"version": 1', '"version": 1,')]) {
    rejects(() => bus.decode(bytes(input)), 'ungültige JSON-Syntax');
  }
  const deep = fixtureText.replace('[0, 2, 16]', '['.repeat(20000) + '0' + ']'.repeat(20000));
  assert.ok(bytes(deep).byteLength < bus.MAX_BYTES);
  rejects(() => bus.decode(bytes(deep)), 'übertiefe JSON-Struktur');
});

test('decode weist doppelte Schlüssel auch verschachtelt und mit Unicode-Escape ab', () => {
  const valid = planFromFile();
  for (const input of [
    fixtureText.replace('"version": 1', '"version": 1, "version": 1'),
    fixtureText.replace('"maxModules": 4', String.raw`"max\u004dodules": 4, "maxModules": 4`),
    fixtureText.replace('"position": 1', String.raw`"position": 1, "pos\u0069tion": 1`),
  ]) {
    assert.notEqual(input, fixtureText);
    assert.deepEqual(JSON.parse(input), valid); // Normales JSON.parse allein würde das Duplikat übergehen.
    rejects(() => bus.decode(bytes(input)), 'doppelter JSON-Schlüssel');
  }
  const escapedOnce = fixtureText.replace('"position": 1', String.raw`"pos\u0069tion": 1`);
  assert.deepEqual(bus.decode(bytes(escapedOnce)), valid);
});

test('Paketstruktur und exaktes Snapshot-Schema: Version, fehlende und fremde Felder', () => {
  rejectsEdits([
    ['Formatkennung', (p) => { p.format = 'sentinel-projekt'; }],
    ['unbekannte Version', (p) => { p.version = 2; }],
    ['Version als String', (p) => { p.version = '1'; }],
    ['Zusatzfeld am Plan', (p) => { p.comment = 'lokal'; }],
    ['Stationen sind keine Liste', (p) => { p.stations = {}; }],
    ['Typen sind keine Liste', (p) => { p.types = null; }],
    ['Zusatzfeld am Typ', (p) => { p.types[0].fileName = 'lernstation.gsd'; }],
    ['Pflichtfeld maxUserPrmDataLen fehlt', (p) => { delete p.types[0].maxUserPrmDataLen; }],
    ['Zusatzfeld am Modul', (p) => { p.types[0].modules[0].position = 1; }],
    ['Zusatzfeld an der Station', (p) => { p.stations[0].name = 'Station'; }],
    ['Zusatzfeld am Slot', (p) => { p.stations[0].slots[0].name = 'Modul'; }],
  ]);
});

test('Paketgrenzen für Stationen und Typen', () => {
  const model = modelFromGsd();
  const base = bus.empty();
  const stations = Array.from({ length: 33 }, (_, i) => ({
    id: i + 1, address: i + 10, ident: model.ident, slots: [], parameters: model.userPrmData.slice(),
  }));
  assert.equal(bus.validate({ ...base, types: [model], stations: stations.slice(0, 32) }).stations.length, 32);
  rejects(() => bus.validate({ ...base, types: [model], stations }), '33 Stationen');
  const types = stations.map((_, i) => ({ ...model, ident: i + 1 }));
  const typedStations = stations.map((station, i) => ({ ...station, ident: types[i].ident }));
  assert.equal(bus.validate({ ...base, types: types.slice(0, 32), stations: typedStations.slice(0, 32) }).types.length, 32);
  // 33 benutzte Typen setzen gleichzeitig mindestens 33 Stationen voraus.
  rejects(() => bus.validate({ ...base, types, stations: typedStations }), '33 verwendete Typen und Stationen');
});

test('Master, Slaveadressen und stabile IDs werden unabhängig geprüft', () => {
  rejectsEdits([
    ...[-1, 126, 2.5, '2'].map((value) => [`Master ${JSON.stringify(value)}`, (p) => { p.master = value; }]),
    ...[-1, 126, 5.5, '5'].map((value) => [`Slave ${JSON.stringify(value)}`, (p) => { p.stations[0].address = value; }]),
    ['Slave gleich Master', (p) => { p.stations[0].address = p.master; }],
    ['doppelte Slaveadresse', (p) => { p.stations[1].address = p.stations[0].address; }],
    ...[0, 2147483648, 1.5, '1'].map((value) => [`ID ${JSON.stringify(value)}`, (p) => { p.stations[0].id = value; }]),
    ['doppelte Stations-ID', (p) => { p.stations[1].id = p.stations[0].id; }],
  ]);
});

test('Snapshot-Grenzen für GSD-Gerätemodell und Konfigurationsbytes', () => {
  rejectsEdits([
    ['nicht modular', (p) => { p.types[0].modular = false; }],
    ['Modularflag ist kein Boolean', (p) => { p.types[0].modular = 1; }],
    ['null Modulplätze', (p) => { p.types[0].maxModules = 0; }],
    ['65 Modulplätze', (p) => { p.types[0].maxModules = 65; }],
    ['GSD-Revision über 5', (p) => { p.types[0].revision = 6; }],
    ['Ident 65535 trotz korrekter Referenzen', (p) => {
      p.types[0].ident = 65535;
      for (const station of p.stations) {
        station.ident = 65535;
        for (const slot of station.slots) slot.ident = 65535;
      }
    }],
    ['GSD-E/A-Grenze über Uint16', (p) => { p.types[0].maxOutputLen = 65536; }],
    ['fehlende Moduldefinitionen', (p) => {
      p.types[0].modules = [];
      for (const station of p.stations) station.slots = [];
    }],
    ['257 Moduldefinitionen', (p) => {
      p.types[0].modules = Array.from({ length: 257 }, () => ({ name: 'Karte', config: [0] }));
    }],
    ['leere Konfigurationsbytes', (p) => { p.types[0].modules[0].config = []; }],
    ['245 Konfigurationsbytes', (p) => { p.types[0].modules[0].config = Array(245).fill(0); }],
    ['Konfigurationsbyte außerhalb des Bereichs', (p) => { p.types[0].modules[0].config[0] = 256; }],
    ['unzulässiges Steuerzeichen im Modellnamen', (p) => { p.types[0].name = 'Lern\u0000station'; }],
    ['Modulname überschreitet die physische GSD-Zeilenlänge', (p) => { p.types[0].modules[0].name = 'M'.repeat(4097); }],
  ]);
});

test('Parametersnapshot und Stationsbytes haben getrennte Wertebereiche und gleiche Länge', () => {
  rejectsEdits([
    ['deklarierte GSD-Grenze zu klein', (p) => { p.types[0].maxUserPrmDataLen = 2; }],
    ['deklarierte GSD-Grenze über Uint16', (p) => { p.types[0].maxUserPrmDataLen = 65536; }],
    ['245 Parameterbytes bei passenden Stationslängen', (p) => {
      p.types[0].userPrmData = Array(245).fill(0);
      for (const station of p.stations) station.parameters = Array(245).fill(0);
    }],
    ['ungültiges Byte im GSD-Parameterdefault', (p) => { p.types[0].userPrmData[0] = -1; }],
    ['abweichende Stationslänge', (p) => { p.stations[0].parameters.pop(); }],
    ['fehlendes Byte bei passender Listenlänge', (p) => { delete p.stations[0].parameters[1]; }],
    ['Parameterbytes sind keine Liste', (p) => { p.stations[0].parameters = '0,2,16'; }],
    ...[-1, 256, 1.5, '2'].map((value) => [`Stationsbyte ${JSON.stringify(value)}`, (p) => { p.stations[0].parameters[0] = value; }]),
  ]);
});

test('zulässige Obergrenzen, Lücken und Wiederholung ohne Geräteeignungsprüfung', () => {
  const prefix = gsdFixture.toString('utf8').split('Module="8 DI"')[0];
  const source = prefix.replace('Max_Module=4', 'Max_Module=64')
    .replace('Max_Input_Len=8', 'Max_Input_Len=0')
    .replace('Max_Output_Len=8', 'Max_Output_Len=0')
    .replace('Max_Data_Len=16', 'Max_Data_Len=0')
    .replace('User_Prm_Data_Len=3', 'User_Prm_Data_Len=244\nMax_User_Prm_Data_Len=65535')
    .replace('0x00,0x02,0x10', Array(244).fill(0).join(','));
  const modules = Array.from({ length: 256 }, (_, i) => `Module="Karte ${i}" ${Array(244).fill(255).join(',')}\nEndModule`).join('\n');
  const model = gsd.parse(bytes(source + modules));
  const plan = bus.addStation(bus.empty(), model, 5);
  plan.stations[0].slots = [1, 64].map((position) => ({ position, ident: model.ident, module: 255 }));
  plan.stations[0].parameters[243] = 255;
  assert.deepEqual(bus.decode(bytes(bus.encode(plan))), plan);
});

test('Typstände, Referenzen, Slotpositionen und Modulindizes sind konsistent', () => {
  rejectsEdits([
    ['unbenutzter Typ', (p) => { p.types.push({ ...p.types[0], ident: 23090 }); }],
    ['doppelter Typstand', (p) => { p.types.push({ ...p.types[0] }); }],
    ['widersprüchliche Typstände', (p) => { p.types.push({ ...p.types[0], name: 'Anderer Typstand' }); }],
    ['Station ohne Typ', (p) => { p.stations[0].ident = 23090; p.stations[0].slots = []; }],
    ['doppelter Slot', (p) => { p.stations[0].slots[1].position = 1; }],
    ['Slots nicht aufsteigend', (p) => { p.stations[0].slots.reverse(); }],
    ['Slot nullbasiert', (p) => { p.stations[0].slots[0].position = 0; }],
    ['Slot oberhalb Max_Module', (p) => { p.stations[1].slots[0].position = 5; }],
    ['negativer Modulindex', (p) => { p.stations[0].slots[0].module = -1; }],
    ['unbekannter Modulindex', (p) => { p.stations[0].slots[0].module = 3; }],
    ['Modulindex als String', (p) => { p.stations[0].slots[0].module = '0'; }],
    ['Fremdmodul mit im Plan vorhandenem Typ und gültigem Index', (p) => {
      const ident = 23090;
      p.types.push({ ...p.types[0], ident });
      p.stations[1].ident = ident;
      p.stations[1].slots[0].ident = ident;
      p.stations[0].slots[0].ident = ident;
    }],
  ]);
});

test('addStation verwendet semantisch gleiche Snapshots, weist Konflikte ab und isoliert Parameter', () => {
  const initial = bus.empty();
  const model = modelFromGsd();
  const one = bus.addStation(initial, model, 5);
  const original = JSON.parse(JSON.stringify(one));
  const reorder = reverseKeys({ ...model, modules: model.modules.map(reverseKeys) });
  const both = bus.addStation(one, reorder, 9);
  assert.deepEqual(initial, bus.empty());
  assert.deepEqual(both.types, [model]);
  assert.equal(both.stations.length, 2);
  const [first, second] = both.stations;
  assert.deepEqual(first, one.stations[0]);
  assert.equal(second.address, 9);
  assert.equal(second.ident, model.ident);
  assert.ok(Number.isInteger(second.id) && second.id > 0);
  assert.notEqual(first.id, second.id);
  assert.deepEqual(second.slots, []);
  assert.deepEqual(second.parameters, model.userPrmData);
  rejects(() => bus.addStation(one, model, 5), 'belegte Adresse');
  rejects(() => bus.addStation(one, { ...model, modules: [...model.modules].reverse() }, 9), 'verschiedener Typstand');
  first.parameters[1] = 123;
  both.types[0].userPrmData[1] = 234;
  both.types[0].modules[0].config[0] = 255;
  assert.deepEqual(second.parameters, [0, 2, 16]);
  assert.deepEqual(model, modelFromGsd());
  assert.deepEqual(one, original);
});

test('validate erstellt tiefe, auch bei geteilten Eingabelisten aliasfreie Kopien', () => {
  const plan = planFromFile();
  plan.stations[0].parameters = plan.types[0].userPrmData;
  plan.stations[1].parameters = plan.types[0].userPrmData;
  const copy = bus.validate(plan);
  assert.deepEqual(copy, plan);
  copy.stations[0].parameters[1] = 10;
  copy.stations[0].slots[0].module = 2;
  copy.types[0].modules[0].config[0] = 255;
  assert.deepEqual(copy.stations[1].parameters, [0, 2, 16]);
  assert.deepEqual(copy.types[0].userPrmData, [0, 2, 16]);
  assert.deepEqual(plan.stations[0].parameters, [0, 2, 16]);
  assert.equal(plan.stations[0].slots[0].module, 0);
  assert.deepEqual(plan.types[0].modules[0].config, [16]);
});

test('removeStation entfernt per ID nur die Zielstation und räumt Typen erst nach letzter Verwendung auf', () => {
  const plan = planFromFile();
  const other = { ...modelFromGsd(), ident: 23090 };
  const mixed = bus.addStation(plan, other, 11);
  const original = JSON.parse(JSON.stringify(mixed));
  const oneLess = bus.removeStation(mixed, 1);
  assert.deepEqual(oneLess.stations, original.stations.slice(1));
  assert.deepEqual(oneLess.types, original.types);
  const onlyOther = bus.removeStation(oneLess, 2);
  assert.deepEqual(onlyOther.types, [other]);
  assert.deepEqual(onlyOther.stations, original.stations.slice(2));
  assert.deepEqual(bus.removeStation(onlyOther, original.stations[2].id), bus.empty());
  onlyOther.stations[0].parameters[0] = 255;
  onlyOther.types[0].modules[0].config[0] = 255;
  assert.deepEqual(oneLess.stations, original.stations.slice(1));
  assert.deepEqual(oneLess.types, original.types);
  assert.deepEqual(mixed, original);
});
