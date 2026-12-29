'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const bus = require('../../web/bus-plan.js');
const dp = require('../../web/dp-diagnosis.js');

const example = (name) => fs.readFileSync(path.join(__dirname, "../..", 'examples', name));
const bytes = (text) => new TextEncoder().encode(text);
const plan = () => bus.decode(example('lernstation.bus.json'));
const header = 'SENTINEL-DP-DIAG 1';
const ident = 0x5a31;
const ok = '00 0C 00 02 5A 31';
const base = (body) => `${header}\nAT 0\n${body}`;
const analyze = (text, p = plan()) => dp.analyze(bytes(text), p);
const station = (frame, address) => {
  const row = frame.rows.find((entry) => entry.address === address);
  assert.ok(row, `Adresse ${address} fehlt in Runde ${frame.ms}`);
  return row;
};
const notes = (row) => row.notes.join('\n');

function mixed(raw, draft) {
  const steps = dp.analyzeMixedSteps(raw, draft);
  let result;
  do { result = steps.next(); } while (!result.done);
  return result.value;
}

test('Typabgleich: beide Speicherbusrunden mit Rohreferenzen, Timeout und erster Antwort', () => {
  const draft = JSON.parse(example('mischprofil.shadow.json'));
  const before = JSON.stringify(draft);
  const {frames, events} = mixed(example('typabgleich.dpdiag'), draft);
  assert.equal(JSON.stringify(draft), before);
  assert.deepEqual(frames.map(f => f.ms), [0, 85]);
  assert.deepEqual(frames.map(f => f.rows.map(r => r.ident)), [[null, 23, 21], [23, 21, 21]]);
  assert.equal(station(frames[0], 5).kind, 'timeout');
  assert.match(notes(station(frames[1], 5)), /Erste auswertbare Antwort nach aufgezeichnetem Timeout/);
  assert.match(notes(station(frames[1], 6)), /Abweichender Typ/);
  const row = station(frames[0], 7);
  assert.deepEqual(row.status, [8, 4, 0]);
  assert.deepEqual(row.faults.map(f => [f.ref, f.slot, f.moduleName, f.channel, f.error]),
    [[1, null, null, null, null], [1, null, null, 31, 1]]);
  assert.equal(station(frames[1], 7).faults.length, 0);
  assert.ok(events.some(e => e.ms === 85 && e.address === 7 && /erweiterte Diagnosedaten geändert/.test(e.text)));
});

test('Mischprofil: nur explizites Soll, 32 Stationen, ungültige Zuordnungsdaten nicht übergehen', () => {
  const doc = JSON.parse(example('mischprofil.shadow.json'));
  const profile = {...doc, stations: Array.from({length: 32}, (_, i) => ({address: i + 1, ident: i === 6 ? 21 : 23}))};
  const data = example('mischprofil.dpdiag');
  const {frames} = mixed(data, profile);
  assert.equal(frames[0].rows.length, 32);
  assert.equal(station(frames[0], 32).kind, 'unseen');
  const row = station(frames[0], 7);
  assert.deepEqual(row.faults.map(f => [f.ref, f.slot, f.moduleName, f.channel]), [[1, null, null, null], [1, null, null, 31]]);
  assert.throws(() => dp.analyze(data, profile), /Busentwurf/);
  assert.throws(() => mixed(data, plan()), /Mischprofil/);
  assert.throws(() => mixed(data, {...doc, master: 7}), /belegt/);
  assert.throws(() => mixed(bytes(data.toString().replace('0015 1 2 1', '0015 1 0 1')), doc), /Steckplatz/);
  assert.throws(() => mixed(bytes(base('7 RX 08 04 00 00 00 15 81 5F')), doc), /abgeschnitten/);
});

function rejectsFile(input, label, line) {
  assert.throws(() => dp.analyze(typeof input === 'string' ? bytes(input) : input, bus.empty()), (error) => {
    assert.ok(error instanceof Error, label);
    assert.ok(error.message.trim(), label);
    assert.doesNotMatch(error.message, /unexpected (?:token|end)|not valid for encoding|maximum call stack size exceeded/i, label);
    assert.ok(error.line === null || (Number.isInteger(error.line) && error.line > 0), `${label}: .line`);
    if (line !== undefined) assert.equal(error.line, line, label);
    return true;
  }, label);
}

function withoutResponse(row, kind, expected) {
  assert.equal(row.kind, kind);
  assert.equal(row.expected, expected);
  assert.equal(row.ident, null);
  assert.equal(row.master, null);
  assert.deepEqual(row.status, []);
  assert.deepEqual(row.faults, []);
}

function unmapped(fault, ref) {
  assert.equal(fault.ref, ref);
  assert.equal(fault.slot, null);
  assert.equal(fault.moduleName, null);
}

function freezeTree(value) {
  if (value !== null && typeof value === 'object') {
    for (const child of Object.values(value)) freezeTree(child);
    Object.freeze(value);
  }
  return value;
}

test('synthetische Lernstation: Adressabgleich, Statusbytes, Modul und Kanal', () => {
  const { frames } = dp.analyze(example('lernstation.dpdiag'), plan());
  assert.deepEqual(frames.map(({ ms }) => ms), [0, 100, 200, 300, 400]);
  assert.deepEqual(frames.map(({ rows }) => rows.map(({ address }) => address)), [
    [5, 9], [5, 9, 12], [5, 9], [5, 9], [5, 9],
  ]);
  const healthy = station(frames[0], 5);
  assert.equal(healthy.kind, 'rx');
  assert.equal(healthy.expected, ident);
  assert.equal(healthy.ident, ident);
  assert.equal(healthy.master, 2);
  assert.deepEqual(healthy.status, [0, 0x0c, 0]);
  assert.deepEqual(healthy.faults, []);
  const unseen = station(frames[0], 9);
  withoutResponse(unseen, 'unseen', ident);
  assert.match(notes(unseen), /nicht (?:geprüft|erfasst|beobachtet)|keine Beobachtung/i);

  const faulty = station(frames[1], 5);
  assert.equal(faulty.kind, 'rx');
  assert.deepEqual(faulty.status, [8, 0x0c, 0]);
  assert.match(notes(faulty), /diagnos|störung|fehler/i);
  const { faults } = faulty;
  assert.equal(faults.length, 2);
  const bitmap = faults.find((fault) => fault.channel === null);
  const channel = faults.find((fault) => fault.channel === 3);
  assert.ok(bitmap && channel, 'Bitmap- und Kanaldiagnose bleiben einzeln erhalten');
  for (const fault of [bitmap, channel]) {
    assert.equal(fault.ref, 1);
    assert.equal(fault.slot, 2);
    assert.equal(fault.moduleName, '8 DO');
  }
  assert.equal(bitmap.direction, null);
  assert.equal(bitmap.resolution, null);
  assert.equal(bitmap.error, null);
  assert.match(channel.direction, /ausgang|output/i);
  assert.equal(channel.resolution, 1);
  assert.equal(channel.error, 1);
  assert.equal(station(frames[1], 9).ident, ident);

  const unknown = station(frames[1], 12);
  assert.equal(unknown.kind, 'rx');
  assert.equal(unknown.expected, null);
  assert.equal(unknown.ident, 0x2468);
  assert.match(notes(unknown), /unbekannt|nicht bekannt/i);
  assert.match(notes(unknown), /ungeplant|nicht (?:einge)?plant|ohne (?:Planung|Soll)|kein(?:e|en)? (?:Plan|Soll)/i);

  const timeout = station(frames[2], 5);
  withoutResponse(timeout, 'timeout', ident);
  assert.match(notes(timeout), /timeout|keine antwort|zeitüberschreitung/i);
  assert.notEqual(notes(timeout), notes(unseen));
  assert.doesNotMatch(notes(timeout), /\b(?:ist|war) (?:physisch )?(?:abwesend|nicht vorhanden|nicht angeschlossen)\b/i);
  const mismatch = station(frames[2], 9);
  assert.equal(mismatch.kind, 'rx');
  assert.equal(mismatch.expected, ident);
  assert.equal(mismatch.ident, 0x5a32);
  assert.match(notes(mismatch), /abweich|stimmt nicht|ungleich|unterschied|verschieden/i);

  const invalid = station(frames[3], 9);
  withoutResponse(invalid, 'invalid', ident);
  assert.match(notes(invalid), /ungültig|mehrdeutig/i);
  const foreign = station(frames[4], 9);
  assert.equal(foreign.master, 3);
  assert.equal(foreign.ident, ident);
  assert.match(notes(foreign), /fremd|ander(?:er|en) Master|Master.*(?:abweich|stimmt nicht)/i);
});

test('Verlauf: Ausfall, Wiederkehr und Zustandswechsel liegen an ihren Aufnahmezeitpunkten', () => {
  const { events } = dp.analyze(example('lernstation.dpdiag'), plan());
  assert.ok(events.every(({ ms, address, text }, i) => Number.isInteger(ms) && Number.isInteger(address)
    && typeof text === 'string' && text.trim() && (i === 0 || events[i - 1].ms <= ms)));
  const at = (ms, address) => events.filter((event) => event.ms === ms && event.address === address)
    .map(({ text }) => text).join('\n');
  assert.match(at(200, 5), /ausfall|timeout|antwort(?:verlust|.*ausgeblieben)|keine antwort|zeitüberschreitung/i);
  assert.match(at(300, 5), /wieder|rückkehr|erneut/i);
  assert.ok(at(100, 5), 'Änderung der Diagnose bei gleichbleibender Identnummer');
  assert.ok(at(200, 9), 'Änderung der Identnummer');
  assert.ok(at(400, 9), 'Wechsel zu Antwort mit Fremdmaster');
  assert.doesNotMatch(at(100, 9), /rückkehr|antwortet wieder|wiederkehr/i);

  const gap = analyze(`${base(`5 RX ${ok}`)}\nAT 1\n9 INVALID\nAT 2\n5 RX ${ok}`);
  withoutResponse(station(gap.frames[1], 5), 'unseen', ident);
  assert.doesNotMatch(gap.events.filter((event) => event.address === 5).map(({ text }) => text).join('\n'),
    /ausfall|timeout|rückkehr|antwortet wieder|wiederkehr/i);
});

test('ohne Plan und mit bekanntem Typ an ungeplanter Adresse getrennt auswertbar', () => {
  const text = base(`0 RX ${ok}\n125 TIMEOUT`);
  const empty = analyze(text, bus.empty()).frames[0];
  assert.deepEqual(empty.rows.map(({ address }) => address), [0, 125]);
  assert.equal(station(empty, 0).expected, null);
  assert.equal(station(empty, 0).ident, ident);
  assert.match(notes(station(empty, 0)), /unbekannt|nicht bekannt/i);
  withoutResponse(station(empty, 125), 'timeout', null);
  const known = station(analyze(text).frames[0], 0);
  assert.equal(known.expected, null);
  assert.equal(known.ident, ident);
  assert.doesNotMatch(notes(known), /unbekannt|nicht bekannt/i);

  const twoTypes = plan();
  const otherIdent = 0x5a32;
  twoTypes.types.push({ ...twoTypes.types[0], ident: otherIdent, name: 'Synthetischer Vergleichstyp' });
  twoTypes.stations[1].ident = otherIdent;
  for (const slot of twoTypes.stations[1].slots) slot.ident = otherIdent;
  const wrongKnown = station(analyze(base('5 RX 00 0C 00 02 5A 32'), bus.validate(twoTypes)).frames[0], 5);
  assert.equal(wrongKnown.expected, ident);
  assert.equal(wrongKnown.ident, otherIdent);
  assert.match(notes(wrongKnown), /abweich|stimmt nicht|ungleich|unterschied|verschieden/i);
  assert.doesNotMatch(notes(wrongKnown), /unbekannt|nicht bekannt/i);
});

test('Bitmap: LSB zuerst, Bytegrenzen und letzte Referenz 63; keine implizite Modulzuordnung', () => {
  const text = `${header}\nMAP 5 5a31 8 1 0\nAT 0\n5 RX 08 0C 00 02 5A 31 49 81 01 00 00 00 00 00 80`;
  const row = station(analyze(text).frames[0], 5);
  const faults = [...row.faults].sort((a, b) => a.ref - b.ref);
  assert.deepEqual(faults.map(({ ref }) => ref), [0, 7, 8, 63]);
  unmapped(faults[0], 0); // Ein passend aussehender Platz im Plan genügt nicht.
  unmapped(faults[1], 7);
  assert.equal(faults[2].slot, 1);
  assert.equal(faults[2].moduleName, '8 DI');
  unmapped(faults[3], 63);
  assert.match(notes(row), /diagnos|zuordn|referenz/i);
});

test('JSON-Roundtrip erhält aufgelöste Referenzen und explizite null-Werte', () => {
  const text = `${header}\nMAP 5 5A31 1 2 1\nAT 0\n5 RX 08 0C 00 02 5A 31 42 03`;
  const { frames } = JSON.parse(JSON.stringify(analyze(text)));
  assert.deepEqual(station(frames[0], 5).faults, [
    { ref: 0, slot: null, moduleName: null, channel: null, rawChannel: null, direction: null, resolution: null, error: null },
    { ref: 1, slot: 2, moduleName: '8 DO', channel: null, rawChannel: null, direction: null, resolution: null, error: null },
  ]);
});

test('MAP verlangt passende Adresse, Identnummer und tatsächlich bestückten Modulindex', () => {
  const source = (map, address = 5, type = '5A 31') => `${header}\n${map}\nAT 0\n${address} RX 08 0C 00 02 ${type} 42 02`;
  const correct = 'MAP 5 5A31 1 2 1';
  const resolved = station(analyze(source(correct)).frames[0], 5).faults[0];
  assert.equal(resolved.slot, 2);
  assert.equal(resolved.moduleName, '8 DO');
  for (const [map, address, type] of [
    ['MAP 9 5A31 1 2 2', 5], // richtige Identnummer, falsche Stationsadresse
    ['MAP 5 5A32 1 2 1', 5], // MAP-Identnummer stimmt nicht mit RX überein
    ['MAP 5 5A32 1 2 1', 5, '5A 32'], // RX/MAP stimmen überein, der Plan nicht
    ['MAP 5 5A31 1 2 0', 5], // anderes Modul am Platz verbaut
    ['MAP 5 5A31 1 3 1', 5], // nicht bestückter Platz
    ['MAP 12 5A31 1 2 1', 12], // keine Station an dieser Adresse geplant
  ]) {
    const row = station(analyze(source(map, address, type)).frames[0], address);
    assert.equal(row.faults.length, 1, map);
    unmapped(row.faults[0], 1);
    assert.match(notes(row), /diagnos|zuordn|referenz/i);
  }
  const changed = plan();
  changed.stations[0].slots = changed.stations[0].slots.filter(({ position }) => position !== 2);
  unmapped(station(analyze(source(correct), bus.validate(changed)).frames[0], 5).faults[0], 1);
});

test('V2-Festprofil: Master, Adresse und Typ-ID vergleichen, MAP und Kanäle bleiben roh', () => {
  const p = freezeTree(bus.decode(example('et200l-runner.bus.json')));
  assert.equal(p.version, 2);
  const original = JSON.stringify(p);
  const validMap = 'MAP 5 0017 1 2 1';
  const text = `${header}\n${validMap}\nAT 0\n5 RX 08 0C 00 02 00 17 42 02 81 83 21\n12 RX 00 0C 00 02 00 17`
    + '\nAT 10\n5 TIMEOUT\n9 RX 00 0C 00 00 00 18';
  const { frames } = analyze(text, p);
  assert.deepEqual(frames[0].rows.map(({ address }) => address), [5, 9, 12]);
  const matched = station(frames[0], 5);
  assert.equal(matched.expected, 23);
  assert.equal(matched.ident, 23);
  assert.equal(matched.master, 2);
  assert.match(notes(matched), /Typ-ID stimmt mit dem Solltyp überein/);
  assert.doesNotMatch(notes(matched), /Fremdmaster|Unbekannter Gerätetyp/);
  assert.match(notes(matched), /MAP wird nicht angewendet.*Kanalreferenzen bleiben roh/);
  assert.equal(matched.faults.length, 2);
  for (const fault of matched.faults) unmapped(fault, 1);
  assert.equal(matched.faults[1].channel, 3);
  assert.equal(matched.faults[1].error, 1);

  withoutResponse(station(frames[0], 9), 'unseen', 23);
  withoutResponse(station(frames[1], 5), 'timeout', 23);
  const unplanned = station(frames[0], 12);
  assert.equal(unplanned.expected, null);
  assert.equal(unplanned.ident, 23);
  assert.match(notes(unplanned), /bekannt, aber nicht an dieser Adresse geplant/);
  const mismatch = station(frames[1], 9);
  assert.equal(mismatch.expected, 23);
  assert.equal(mismatch.ident, 24);
  assert.equal(mismatch.master, 0);
  assert.match(notes(mismatch), /Abweichender Typ: gelesen 0x0018, geplant 0x0017/);
  assert.match(notes(mismatch), /Fremdmaster aufgezeichnet: Adresse 0 statt Offline-Soll 2/);

  assert.throws(() => analyze(text.replace(validMap, 'MAP 5 0017 1 0 1'), p), { line: 2, message: /MAP-Steckplatz/ });
  assert.throws(() => analyze(text, { ...p, master: 0 }), { line: null, message: /gültiger Busentwurf/ });
  assert.equal(JSON.stringify(p), original);
});

test('V2: Auflösungscode 0 behält Kanal-Rohfeld ohne Einzelkanal oder MAP-Zuordnung', () => {
  const p = bus.decode(example('et200l-runner.bus.json'));
  const rx = '5 RX 08 04 00 02 00 17 81 43 01';
  for (const text of [base(rx), `${header}\nMAP 5 0017 1 2 1\nAT 0\n${rx}`]) {
    const row = station(analyze(text, p).frames[0], 5);
    assert.deepEqual(row.faults, [
      { ref: 1, slot: null, moduleName: null, channel: null, rawChannel: 3, direction: 'Eingang', resolution: 0, error: 1 },
    ]);
    assert.match(notes(row), /Auflösungscode 0: kein einzelner Kanal/);
  }
});

test('V1 mit Identnummer 0x0017 bleibt ein GSD-Plan mit regulärer MAP-Auflösung', () => {
  const p = plan();
  p.types[0].ident = 23;
  for (const station of p.stations) {
    station.ident = 23;
    for (const slot of station.slots) slot.ident = 23;
  }
  const text = `${header}\nMAP 5 0017 1 2 1\nAT 0\n5 RX 08 0C 00 02 00 17 42 02 81 43 01`;
  const row = station(analyze(text, p).frames[0], 5);
  assert.equal(row.expected, 23);
  assert.deepEqual(row.faults, [
    { ref: 1, slot: 2, moduleName: '8 DO', channel: null, rawChannel: null, direction: null, resolution: null, error: null },
    { ref: 1, slot: 2, moduleName: '8 DO', channel: null, rawChannel: 3, direction: 'Eingang', resolution: 0, error: 1 },
  ]);
  assert.doesNotMatch(notes(row), /DP-Runner-Festprofil/);
});

test('Kanaldiagnose dekodiert Richtung und Codes; Auflösung 0 bezeichnet keinen Einzelkanal', () => {
  const text = base('5 RX 08 0C 00 02 5A 31 BF 7F FF 81 C5 32 80 37 01');
  const { faults } = station(analyze(text).frames[0], 5);
  assert.equal(faults.length, 3);
  const input = faults.find(({ ref }) => ref === 63);
  const combined = faults.find(({ ref }) => ref === 1);
  const vendor = faults.find(({ ref }) => ref === 0);
  unmapped(input, 63);
  assert.equal(input.channel, 63);
  assert.equal(input.rawChannel, null);
  assert.match(input.direction, /eingang|input/i);
  assert.equal(input.resolution, 7);
  assert.equal(input.error, 31);
  assert.equal(combined.channel, 5);
  assert.equal(combined.rawChannel, null);
  assert.match(combined.direction, /kombin|(?:ein|in).*?(?:aus|out)|bidirektional|bidirectional/i);
  assert.equal(combined.resolution, 1);
  assert.equal(combined.error, 18);
  assert.equal(vendor.channel, null);
  assert.equal(vendor.rawChannel, 55);
  assert.match(vendor.direction, /hersteller|vendor|manufacturer/i);
  assert.equal(vendor.resolution, 0);
  assert.equal(vendor.error, 1);
});

test('Geräteblock bleibt Stationshinweis; danach folgende Blöcke werden normal gelesen', () => {
  const source = (payload) => `${header}\nMAP 5 5A31 1 2 1\nAT 0\n5 RX ${payload}`;
  const device = '08 0C 00 02 5A 31 04 42 02 C0';
  const raw = station(analyze(source(device)).frames[0], 5);
  assert.deepEqual(raw.faults, []);
  assert.match(notes(raw), /geräte(?:bezogen|spezifisch|diagnos|block)|nicht (?:aufgelöst|aufgeschlüsselt|interpretiert|zugeordnet)|nicht unterstützt/i);
  const mixed = station(analyze(source(`${device} 42 02`)).frames[0], 5);
  assert.equal(mixed.faults.length, 1);
  assert.equal(mixed.faults[0].slot, 2);
  assert.equal(mixed.faults[0].moduleName, '8 DO');
});

test('Stationsstatus einzeln prüfen; reservierte Abweichungen und ExtDiag-Widerspruch bleiben sichtbar', () => {
  const rowFor = (payload) => station(analyze(base(`5 RX ${payload}`)).frames[0], 5);
  const baseline = notes(rowFor(ok));
  for (const [code, hint] of [
    ['02', /bereit/i], ['04', /konfig/i], ['10', /unterstütz/i],
    ['40', /parametrier/i], ['80', /master|sperr/i],
  ]) {
    const row = rowFor(`${code} 0C 00 02 5A 31`);
    assert.deepEqual(row.status, [parseInt(code, 16), 0x0c, 0]);
    assert.match(notes(row), hint, `Stationsstatus 1 = ${code}`);
  }
  for (const [code, hint] of [['0D', /parametrier/i], ['0E', /statisch/i]]) {
    const row = rowFor(`00 ${code} 00 02 5A 31`);
    assert.deepEqual(row.status, [0, parseInt(code, 16), 0]);
    assert.match(notes(row), hint, `Stationsstatus 2 = ${code}`);
  }
  assert.match(notes(rowFor('00 0C 80 02 5A 31')), /überlauf|overflow/i);
  for (const payload of [
    '01 0C 00 02 5A 31', '20 0C 00 02 5A 31', '00 08 00 02 5A 31',
    '00 4C 00 02 5A 31', '00 0C 01 02 5A 31',
    '08 0C 00 02 5A 31', '00 0C 00 02 5A 31 42 00',
  ]) {
    const row = rowFor(payload);
    assert.deepEqual(row.status, payload.split(' ').slice(0, 3).map((b) => parseInt(b, 16)));
    assert.ok(notes(row).trim(), payload);
    assert.notEqual(notes(row), baseline, payload);
    assert.doesNotMatch(notes(row), /\b(?:gesund|störungsfrei|fehlerfrei|unauffällig)\b/i, payload);
  }
  const unassigned = rowFor('00 0C 00 FF 5A 31');
  assert.equal(unassigned.master, 255);
  assert.match(notes(unassigned), /nicht zugeordnet|ohne (?:Master|Zuordnung)|kein(?:e|em|en)? Master/i);
  assert.doesNotMatch(notes(unassigned), /fremdmaster/i);
  assert.equal(rowFor('00 04 00 00 5A 31').master, 0);
  assert.equal(rowFor('00 0C 00 7D 5A 31').master, 125);
});

test('feste Grammatik und physische Zeilen einschließlich BOM, LF, CRLF und CR', () => {
  const text = `\uFEFF; Synthetische Messung\r\n\r${header}\n; Zeitpunkt\rAT 0\r\n5 RX 00 0c 00 02 5a 31\r\nAT 86400000\r9 TIMEOUT\n`;
  assert.deepEqual(analyze(text).frames.map(({ ms }) => ms), [0, 86400000]);
  rejectsFile(text.replace('9 TIMEOUT', '9 TIMEOUT extra'), 'physische Zeile nach gemischten Umbrüchen', 8);
  rejectsFile(`; Kommentar\nSENTINEL-DP-DIAG 2\nAT 0\n5 TIMEOUT`, 'falsche Version', 2);
  rejectsFile(`${header}`, 'keine Runde');
  rejectsFile(`${header}\nAT 0\n; keine Beobachtung`, 'leere Runde');
  rejectsFile(`${header}\n5 TIMEOUT`, 'Beobachtung vor AT', 2);
  rejectsFile(`${base('5 TIMEOUT')}\nAT 0\n9 TIMEOUT`, 'doppelter Zeitpunkt', 4);
  rejectsFile(`${header}\nAT 1\n5 TIMEOUT\nAT 0\n9 TIMEOUT`, 'rückläufiger Zeitpunkt', 4);
  for (const token of ['-1', '86400001', '9007199254740993', '1.0', '1e2']) {
    rejectsFile(`${header}\nAT ${token}\n5 TIMEOUT`, `AT ${token}`, 2);
  }
  for (const body of [
    '-1 TIMEOUT', '126 TIMEOUT', '5.0 TIMEOUT', '5 TIMEOUT 00', '5 INVALID 00', '5 ANDERES',
    '5 TIMEOUT ; kein Ganzzeilenkommentar', '5 RX 00 0C 00 02 5A',
    '5 RX 00 0C 0 02 5A 31', '5 RX 00 0C 00 02 5Z 31', '5 RX 0x00 0C 00 02 5A 31',
  ]) rejectsFile(base(body), body, 3);
  rejectsFile(base('5 TIMEOUT\n5 INVALID'), 'Adresse je Runde nur einmal', 4);
});

test('MAP-Grenzen, Eindeutigkeit pro Adresse und Position vor allen Runden', () => {
  const withMaps = (...maps) => `${header}\n${maps.join('\n')}\nAT 0\n5 TIMEOUT`;
  assert.equal(analyze(withMaps('MAP 0 0001 0 1 0', 'MAP 125 fffe 63 64 255')).frames.length, 1);
  for (const map of [
    'MAP 126 5A31 1 2 1', 'MAP 5 0000 1 2 1', 'MAP 5 FFFF 1 2 1', 'MAP 5 5A3 1 2 1',
    'MAP 5 5A31 -1 2 1', 'MAP 5 5A31 64 2 1', 'MAP 5 5A31 1 0 1', 'MAP 5 5A31 1 65 1',
    'MAP 5 5A31 1 2 -1', 'MAP 5 5A31 1 2 256', 'MAP 5 5A31 1 2',
  ]) rejectsFile(withMaps(map), map, 2);
  const first = 'MAP 5 5A31 1 2 1';
  for (const map of [first, 'MAP 5 5A31 1 3 0', 'MAP 5 5A31 2 2 1', 'MAP 5 5A32 2 3 0']) {
    rejectsFile(withMaps(first, map), `widersprüchliche Zuordnung ${map}`, 3);
  }
  assert.equal(analyze(withMaps(first, 'MAP 9 5A31 1 2 2')).frames.length, 1);
  rejectsFile(`${base('5 TIMEOUT')}\n${first}`, 'MAP nach AT', 4);
});

test('kaputter Slave_Diag-Datensatz verhindert die Übernahme der ganzen Datei und nennt seine Zeile', () => {
  for (const payload of [
    '00 0C 00 7E 5A 31', '00 0C 00 FE 5A 31',
    '00 0C 00 02 00 00', '00 0C 00 02 FF FF',
    '08 0C 00 02 5A 31 40', '08 0C 00 02 5A 31 41', '08 0C 00 02 5A 31 42',
    '08 0C 00 02 5A 31 81', '08 0C 00 02 5A 31 81 83',
    '08 0C 00 02 5A 31 00', '08 0C 00 02 5A 31 04 42 02',
    '08 0C 00 02 5A 31 C2 00',
    '08 0C 00 02 5A 31 42 02 81 83', // gültiger Block, aber abgeschnittener Folgedatensatz
  ]) {
    rejectsFile(`${base(`5 RX ${ok}`)}\nAT 1\n5 RX ${payload}`, payload, 5);
  }
});

test('Dateigrenzen: UTF-8-Bytes mit BOM, Anzahl Runden und Nutzbytefelder', () => {
  assert.equal(dp.MAX_BYTES, 262144);
  const prefix = `\uFEFF${base('5 TIMEOUT')}\n;`;
  const remaining = dp.MAX_BYTES - bytes(prefix).byteLength;
  const limit = prefix + 'ä'.repeat(Math.floor(remaining / 2)) + 'x'.repeat(remaining % 2);
  assert.equal(bytes(limit).byteLength, dp.MAX_BYTES);
  assert.equal(analyze(limit, bus.empty()).frames.length, 1);
  rejectsFile(`${limit}x`, 'ein UTF-8-Byte zu viel');
  rejectsFile(Uint8Array.from([...bytes(`${base('5 TIMEOUT')}\n;`), 0xc3, 0x28]), 'ungültiges UTF-8');

  const rounds = Array.from({ length: 256 }, (_, i) => `AT ${i}\n5 TIMEOUT`).join('\n');
  assert.equal(analyze(`${header}\n${rounds}`, bus.empty()).frames.length, 256);
  rejectsFile(`${header}\n${rounds}\nAT 256\n5 TIMEOUT`, '257. Runde', 514);
  const allAddresses = Array.from({ length: 126 }, (_, i) => `${125 - i} TIMEOUT`).join('\n');
  assert.deepEqual(analyze(base(allAddresses), bus.empty()).frames[0].rows.map(({ address }) => address),
    Array.from({ length: 126 }, (_, i) => i));

  const deviceBlock = (n) => ` ${n.toString(16).padStart(2, '0')}${' 00'.repeat(n - 1)}`;
  const maxRx = `5 RX 08 0C 00 02 5A 31${deviceBlock(63).repeat(3)}${deviceBlock(49)}`;
  assert.equal(maxRx.split(' ').length - 2, 244);
  assert.equal(analyze(base(maxRx), bus.empty()).frames[0].rows[0].kind, 'rx');
  rejectsFile(base(`5 RX 08 0C 00 02 5A 31${deviceBlock(63).repeat(3)}${deviceBlock(50)}`), '245 Nutzbytes', 3);
});

test('Dateiweites Fault-Limit zählt einzelne Bitmap-Bits über Runden und Adressen', () => {
  const bitmap = `49${' FF'.repeat(8)}`;
  const addresses = Array.from({ length: 8 }, (_, address) => address);
  const timestamps = Array.from({ length: 32 }, (_, ms) => ms);
  const lines = [header, ...timestamps.flatMap((ms) => [
    `AT ${ms}`,
    ...addresses.map((address) => `${address} RX 08 0C 00 02 5A 31 ${bitmap}`),
  ])];
  const limit = lines.join('\n');
  const { frames } = analyze(limit, bus.empty());
  assert.deepEqual(frames.map(({ ms }) => ms), timestamps);
  for (const { rows } of frames) {
    assert.deepEqual(rows.map(({ address }) => address), addresses);
    assert.ok(rows.every(({ faults }) => faults.length === 64));
  }
  assert.equal(frames.flatMap(({ rows }) => rows).reduce((total, { faults }) => total + faults.length, 0), 16_384);

  // Ein zusätzliches gesetztes Bit in der letzten RX-Zeile verwirft die ganze Datei.
  rejectsFile(`${limit} 42 01`, '16.385. Fault: keine Teilübernahme', lines.length);
});

test('Auswertung verändert Plan und Bytes nicht und ist wiederholbar', () => {
  const p = freezeTree(plan());
  const original = JSON.stringify(p);
  const input = Uint8Array.from(example('lernstation.dpdiag'));
  const copy = Uint8Array.from(input);
  const result = dp.analyze(input, p);
  assert.deepEqual(dp.analyze(input, p), result);
  assert.deepEqual(input, copy);
  assert.equal(JSON.stringify(p), original);
  const invalid = bytes(base('5 RX 08 0C 00 02 5A 31 42'));
  const invalidCopy = Uint8Array.from(invalid);
  assert.throws(() => dp.analyze(invalid, p));
  assert.deepEqual(invalid, invalidCopy);
  assert.equal(JSON.stringify(p), original);
});
