'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const { runInNewContext } = require('node:vm');
const bus = require('../../web/bus-plan.js');
const gsd = require('../../web/gsd.js');
const dp = require('../../web/dp-diagnosis.js');
const ioMap = require('../../web/io-map.js');

const example = (name) => fs.readFileSync(path.join(__dirname, "../..", 'examples', name));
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

function rejectsEdits(cases, fresh = planFromFile) {
  for (const [label, change] of cases) {
    const plan = fresh();
    change(plan);
    rejects(() => bus.validate(plan), label);
    rejects(() => bus.decode(bytes(JSON.stringify(plan))), label);
  }
}

test('GSD-Vergleich prüft den ganzen Typstand, nicht individuelle Stationsparameter', () => {
  const plan = planFromFile();
  const model = modelFromGsd();
  const equal = { ident: 23089, addresses: [5, 9], changes: [], modules: [], equal: true };
  assert.deepEqual(bus.compareType(plan, reverseKeys(model)), equal);
  const missing = bus.compareType(plan, { ...model, ident: 1 });
  assert.deepEqual(missing, { ident: 1, addresses: [], changes: [], modules: [], equal: false });
  for (const [key, value] of Object.entries({
    name: 'Anders', vendor: 'Beispiel', revision: 3, userPrmData: [0, 3, 16], maxUserPrmDataLen: 3,
    maxModules: 5, maxInputLen: 0, maxOutputLen: null, maxDataLen: 17,
  })) {
    const changed = { ...model, [key]: value };
    assert.deepEqual(bus.compareType(plan, changed), { ...equal, equal: false, changes: [key] });
    assert.throws(() => bus.addStation(plan, changed, 11), /anderen Typstand/);
  }
  const other = modelFromGsd();
  other.modules[0].config[0]++;
  other.modules[1].name = 'Neu';
  other.modules.pop();
  assert.deepEqual(bus.compareType(plan, other), { ...equal, equal: false, changes: ['modules'], modules: [1, 2, 3] });
  assert.deepEqual(bus.compareType(plan, { ...model, modules: [...model.modules].reverse() }).modules, [1, 3]);
  assert.deepEqual(plan, planFromFile());
  assert.deepEqual(model, modelFromGsd());
});

test('Typvergleich bei vollem Plan, abweichendem Format und ungültigen Daten', () => {
  const model = modelFromGsd();
  let plan = bus.empty();
  for (let i = 3; i < 35; i++) plan = bus.addStation(plan, model, i);
  const result = bus.compareType(plan, model);
  assert.equal(result.equal, true);
  assert.equal(result.addresses.length, 32);
  result.addresses.pop();
  assert.equal(plan.stations.length, 32);
  assert.throws(() => bus.addStation(plan, model, 35), /32 Stationen/);
  assert.throws(() => bus.compareType(bus.addFixedStation(bus.empty(), 5), { ...model, ident: 23 }), /DP-Runner/);
  rejects(() => bus.compareType(plan, { ...model, modular: false }));
  rejects(() => bus.compareType(plan, { ...model, maxModules: 65 }));
  rejects(() => bus.compareType(plan, { ...model, extra: true }));
  rejects(() => bus.compareType({ ...plan, master: 3 }, model));
  let touched = false;
  const getter = { ...model, get revision() { touched = true; return model.revision; } };
  rejects(() => bus.compareType(plan, getter));
  assert.equal(touched, false);
});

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

// Erwartungswerte unabhängig vom Produktivexport und von der Beispieldatei.
const runnerType = () => ({
  kind: 'dp-runner-et200l-v1', ident: 23, baud: 19200, config: [33, 17],
  userPrmData: [0, 0, 0, 0, 0], inputBytes: 2, outputBytes: 2, byteOrder: 'little',
  watchdogMs: 1000, minTsdr: 30,
});
const runnerStation = (id, address) => ({ id, address, ident: 23, slots: [], parameters: [] });
const runnerPlan = () => ({
  format: 'sentinel-dp-plan', version: 2, master: 2, types: [runnerType()],
  stations: [runnerStation(1, 5), runnerStation(2, 9)],
});
const gsdIdent23 = () => gsd.parse(bytes(gsdFixture.toString('utf8').replace('Ident_Number=0x5A31', 'Ident_Number=0x0017')));

test('Runner-Profil ist exakt und tief eingefroren; Beispieldatei und kanonischer Download stimmen', () => {
  const expected = runnerPlan();
  assert.deepEqual(bus.RUNNER_TYPE, runnerType());
  for (const part of [bus.RUNNER_TYPE, bus.RUNNER_TYPE.config, bus.RUNNER_TYPE.userPrmData]) {
    assert.equal(Object.isFrozen(part), true);
  }
  assert.throws(() => { bus.RUNNER_TYPE.baud = 9600; }, TypeError);
  assert.throws(() => { bus.RUNNER_TYPE.config[0] = 17; }, TypeError);
  assert.throws(() => { bus.RUNNER_TYPE.userPrmData.push(0); }, TypeError);
  assert.deepEqual(bus.RUNNER_TYPE, runnerType());

  const file = example('et200l-runner.bus.json');
  assert.deepEqual(JSON.parse(file.toString('utf8')), expected);
  const decoded = bus.decode(file);
  assert.deepEqual(decoded, expected);
  assert.equal(bus.isFixed(decoded), true);
  assert.deepEqual(bus.validate(decoded), expected);
  const canonical = bus.encode(decoded);
  assert.deepEqual(JSON.parse(canonical), expected);
  assert.deepEqual(bus.decode(bytes(canonical)), expected);
  assert.equal(bus.encode(bus.decode(bytes(canonical))), canonical);
  assert.equal(bus.encode(reverseKeys({ ...expected,
    types: expected.types.map(reverseKeys), stations: expected.stations.map(reverseKeys),
  })), canonical);
});

test('Runner-Stationen: nur explizites Hinzufügen aus leerem V1/Master 2 oder V2; Rückkehr zu leerem V1', () => {
  const initial = bus.empty();
  const original = JSON.parse(JSON.stringify(initial));
  assert.equal(bus.isFixed(initial), false);
  const one = bus.addFixedStation(initial, 0);
  const both = bus.addFixedStation(one, 125);
  assert.deepEqual(initial, original);
  assert.equal(bus.isFixed(one), true);
  const [first, second] = both.stations;
  assert.notEqual(first.id, second.id);
  assert.deepEqual(one, { ...runnerPlan(), stations: [runnerStation(first.id, 0)] });
  assert.deepEqual(both, { ...runnerPlan(), stations: [runnerStation(first.id, 0), runnerStation(second.id, 125)] });
  assert.deepEqual(bus.validate({ ...one, stations: [runnerStation(2147483647, 0)] }).stations,
    [runnerStation(2147483647, 0)]);
  for (const address of [-1, 126, '5', 5.5, undefined]) {
    assert.throws(() => bus.addFixedStation(one, address), /Adresse/i);
  }
  assert.throws(() => bus.addFixedStation(one, 2), /Master/i);
  assert.throws(() => bus.addFixedStation(one, 0), /Adresse.*(?:bereits|belegt|vergeben|doppelt)/i);
  const wrongMaster = { ...initial, master: 0 };
  assert.throws(() => bus.addFixedStation(wrongMaster, 5), /Master.*\b2\b/i);
  assert.deepEqual(wrongMaster, { ...original, master: 0 });
  const rest = bus.removeStation(both, first.id);
  assert.deepEqual(rest, { ...runnerPlan(), stations: [second] });
  assert.equal(bus.isFixed(rest), true);
  const cleared = bus.removeStation(rest, second.id);
  assert.deepEqual(cleared, original);
  assert.equal(bus.isFixed(cleared), false);
  assert.deepEqual(both.stations, [runnerStation(first.id, 0), runnerStation(second.id, 125)]);
});

test('GSD-V1 bleibt auch mit Ident 23 ein eigener Typ; Mischpläne und falsche Versionen werden abgewiesen', () => {
  const model = gsdIdent23();
  assert.equal(model.ident, 23);
  const learning = bus.addStation(bus.empty(), model, 5);
  const fixed = runnerPlan();
  assert.equal(learning.version, 1);
  assert.equal(bus.isFixed(learning), false);
  assert.deepEqual(bus.decode(bytes(bus.encode(learning))), learning);
  for (const current of [learning, planFromFile()]) {
    const before = bus.encode(current);
    assert.throws(() => bus.addFixedStation(current, 11), /GSD|misch|leer/i);
    assert.equal(bus.encode(current), before);
    const mislabeled = { ...current, version: 2 };
    assert.throws(() => bus.validate(mislabeled), /Version 1/);
    assert.throws(() => bus.decode(bytes(JSON.stringify(mislabeled))), /Version 1/);
  }
  assert.throws(() => bus.addStation(fixed, model, 11), /Runner|Festprofil|GSD|misch/i);
  assert.deepEqual(fixed, runnerPlan());
  rejectsEdits([
    ['Runner-Typ im V1', (p) => { p.version = 1; }],
    ['GSD und Runner in V2', (p) => { p.types.push(modelFromGsd()); }],
    ['GSD-Station in V2', (p) => { p.stations.push(planFromFile().stations[0]); }],
  ], runnerPlan);
});

test('V2-Schema weist Manipulationen aller Festwerte, Felder, Adressen und IDs ab', () => {
  const changedType = {
    kind: 'gsd', ident: 24, baud: 9600, config: [17, 33], userPrmData: [0, 1, 0, 0, 0],
    inputBytes: 4, outputBytes: 1, byteOrder: 'big', watchdogMs: 999, minTsdr: 31,
  };
  rejectsEdits([
    ...Object.entries(changedType).map(([field, value]) => [`geändertes Festfeld ${field}`, (p) => { p.types[0][field] = value; }]),
    ...Object.keys(changedType).map((field) => [`fehlendes Festfeld ${field}`, (p) => { delete p.types[0][field]; }]),
    ...['vendor', 'revision', 'modules'].map((field) => [`unbelegtes Festfeld ${field}`, (p) => { p.types[0][field] = null; }]),
    ['anderes Format', (p) => { p.format = 'sentinel-projekt'; }],
    ['Version als Text', (p) => { p.version = '2'; }],
    ['Zusatzfeld am Plan', (p) => { p.note = ''; }],
    ['Live-Master 0', (p) => { p.master = 0; }],
    ['Master als Text', (p) => { p.master = '2'; }],
    ['kein Typ', (p) => { p.types = []; }],
    ['doppelter Typ', (p) => { p.types.push(runnerType()); }],
    ['kein Teilnehmer', (p) => { p.stations = []; }],
    ['33 Teilnehmer', (p) => { p.stations = Array.from({ length: 33 }, (_, i) => runnerStation(i + 1, i + 3)); }],
    ['Masteradresse belegt', (p) => { p.stations[0].address = 2; }],
    ['doppelte Adresse', (p) => { p.stations[1].address = 5; }],
    ['doppelte ID', (p) => { p.stations[1].id = 1; }],
    ...[-1, 126, 5.5, '5'].map((address) => [`Adresse ${JSON.stringify(address)}`, (p) => { p.stations[0].address = address; }]),
    ...[0, 2147483648, 1.5, '1'].map((id) => [`ID ${JSON.stringify(id)}`, (p) => { p.stations[0].id = id; }]),
    ['abweichende Stationsidentität', (p) => { p.stations[0].ident = 24; }],
    ['Identität als Text', (p) => { p.stations[0].ident = '23'; }],
    ['erfundener Steckplatz', (p) => { p.stations[0].slots.push({ position: 1, ident: 23, module: 0 }); }],
    ['bearbeitbare Stationsparameter', (p) => { p.stations[0].parameters = runnerType().userPrmData; }],
    ['Parameter sind keine Liste', (p) => { p.stations[0].parameters = {}; }],
    ['fehlende Slots', (p) => { delete p.stations[0].slots; }],
    ['erfundene Klemmen', (p) => { p.stations[0].terminals = []; }],
    ...[-1, 256, 33.5, '33', null].map((byte) => [`Konfigurationsbyte ${JSON.stringify(byte)}`, (p) => { p.types[0].config[0] = byte; }]),
    ['verlängerte Typ-Parameter', (p) => { p.types[0].userPrmData.push(0); }],
  ], runnerPlan);
  const max = { ...runnerPlan(), stations: Array.from({ length: 32 }, (_, i) => runnerStation(i + 1, i + 3)) };
  assert.deepEqual(bus.decode(bytes(bus.encode(max))), max);
  assert.throws(() => bus.addFixedStation(max, 125), /32/);
});

test('V2 verwendet dieselben strikten JSON- und Direkt-API-Regeln wie V1', () => {
  const valid = JSON.stringify(runnerPlan());
  for (const text of [
    valid.replace('"version":2', '"version":2,"version":2'),
    valid.replace('"baud":19200', String.raw`"ba\u0075d":19200,"baud":19200`),
    valid.replace('"id":1', '"id":1,"id":1'),
  ]) {
    assert.notEqual(text, valid);
    assert.deepEqual(JSON.parse(text), runnerPlan());
    rejects(() => bus.decode(bytes(text)), 'doppelter JSON-Schlüssel in V2');
  }
  const escapedOnce = valid.replace('"baud"', String.raw`"ba\u0075d"`);
  assert.deepEqual(bus.decode(bytes(escapedOnce)), runnerPlan());
  rejects(() => bus.decode(bytes(valid + '{}')), 'zweites JSON-Objekt');
  const deep = valid.replace('"slots":[]', `"slots":${'['.repeat(15000)}0${']'.repeat(15000)}`);
  rejects(() => bus.decode(bytes(deep)), 'übertiefe V2-Slots');
  for (const tamper of [
    (p) => { delete p.types[0].config[0]; },
    (p) => { p.types[0].userPrmData.note = 0; },
    (p) => { p.stations[0].slots[Symbol('extra')] = 0; },
    (p) => { Object.defineProperty(p.types[0], 'baud', { get() { return 19200; } }); },
  ]) {
    const plan = runnerPlan();
    tamper(plan);
    rejects(() => bus.validate(plan), 'kein exakter JSON-Datensnapshot');
    rejects(() => bus.encode(plan), 'kein exakter JSON-Download');
  }
});

test('Offline-Replay vergleicht V2 nach Adresse, Ident und Master 2, aber löst MAP ausschließlich für V1 auf', () => {
  const capture = bytes('SENTINEL-DP-DIAG 1\nMAP 5 0017 1 1 0\nAT 0\n'
    + '5 RX 08 0C 00 02 00 17 42 02 81 83 21\n'
    + '9 RX 00 0C 00 00 5A 31\n12 RX 00 0C 00 02 00 17\n'
    + 'AT 1\n9 RX 00 0C 00 02 00 17\n');
  const plan = bus.decode(bytes(JSON.stringify(runnerPlan())));
  const result = dp.analyze(capture, plan);
  const steps = dp.analyzeSteps(capture, plan);
  let step;
  do { step = steps.next(); } while (!step.done);
  assert.deepEqual(step.value, result, 'derselbe Auswertungspfad wie im Offline-Panel');
  const [initial, next] = result.frames;
  assert.deepEqual(initial.rows.map(({ address, expected, ident, master }) => [address, expected, ident, master]), [
    [5, 23, 23, 2], [9, 23, 23089, 0], [12, null, 23, 2],
  ]);
  const [matched, mismatch, unplanned] = initial.rows;
  assert.match(matched.notes.join(' '), /stimmt.*überein/i);
  assert.doesNotMatch(matched.notes.join(' '), /Fremdmaster/i);
  assert.match(mismatch.notes.join(' '), /abweich.*Typ.*0x5A31.*0x0017/i);
  assert.match(mismatch.notes.join(' '), /Fremdmaster.*\b0\b.*\b2\b/i);
  assert.match(unplanned.notes.join(' '), /ungeplant|nicht.*geplant/i);
  assert.equal(next.rows[0].kind, 'unseen');
  assert.equal(next.rows[0].expected, 23);
  assert.match(matched.notes.join(' '), /MAP.*(?:nicht angewendet|ignoriert).*\broh\b/i);
  assert.deepEqual(matched.faults.map(({ ref, slot, moduleName, channel }) => [ref, slot, moduleName, channel]), [
    [1, null, null, null], [1, null, null, 3],
  ]);

  const learning = bus.addStation(bus.empty(), gsdIdent23(), 5);
  learning.stations[0].slots = [{ position: 1, ident: 23, module: 0 }];
  const resolved = dp.analyze(capture, learning).frames[0].rows[0];
  assert.deepEqual(resolved.faults.map(({ ref, slot, moduleName, channel }) => [ref, slot, moduleName, channel]), [
    [1, 1, '8 DI', null], [1, 1, '8 DI', 3],
  ]);
});

test('Diagnose-Replay liest bei passendem MAP nie .modules des Festprofils', () => {
  const sources = ['bus-plan.js', 'dp-diagnosis.js'].map((file) => fs.readFileSync(path.join(__dirname, "../..", 'web', file), 'utf8'));
  // Nur im isolierten VM-Kontext beobachten: Ein exakter Runner-Snapshot besitzt kein Feld modules.
  const reads = runInNewContext(`${sources.join('\n;\n')}
    let reads = 0;
    Object.defineProperty(Object.prototype, 'modules', {
      get() { if (this.kind === 'dp-runner-et200l-v1') reads++; },
    });
    window.SentinelDPDiagnosis.analyze(capture, JSON.parse(planText));
    reads;
  `, { window: {}, TextEncoder, TextDecoder, planText: JSON.stringify(runnerPlan()),
    capture: bytes('SENTINEL-DP-DIAG 1\nMAP 5 0017 1 1 0\nAT 0\n5 RX 08 0C 00 02 00 17 42 02\n'),
  });
  assert.equal(reads, 0);
});

test('E/A-Modell lehnt V2 als aktuellen Plan und in einer Zuordnungsdatei mit eigener Begründung ab', () => {
  const learningFile = example('lernstation.io.json');
  const learning = JSON.parse(learningFile.toString('utf8'));
  const fixed = runnerPlan();
  const forged = { ...learning, plan: fixed };
  const reason = /Runner|Festprofil|festes Profil|(?:Busentwurf|Busplan).*Version 2/i;
  assert.deepEqual(ioMap.decode(learningFile, learning.plan, learning.project), learning);
  for (const action of [
    () => ioMap.create(fixed, learning.project),
    () => ioMap.validate(forged),
    () => ioMap.encode(forged),
    () => ioMap.channels(forged),
    () => ioMap.decode(learningFile, fixed, learning.project),
    () => ioMap.decode(bytes(JSON.stringify(forged)), learning.plan, learning.project),
  ]) {
    assert.throws(action, reason);
  }
  assert.deepEqual(fixed, runnerPlan());
  assert.deepEqual(ioMap.decode(learningFile, learning.plan, learning.project), learning);
});
