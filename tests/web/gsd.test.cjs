'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const gsdPath = path.join(__dirname, "../..", 'web', 'gsd.js');
const fixturePath = path.join(__dirname, "../..", 'examples', 'lernstation.gsd');
const gsd = require(gsdPath);

const fields = [
  '#Profibus_DP',
  'GSD_Revision=0',
  'Vendor_Name="Labor"',
  'Model_Name="Prüfstation"',
  'Ident_Number=1',
  'Protocol_Ident=0',
  'Station_Type=0',
  'Modular_Station=0',
];
const moduleLines = ['Module="Eingang" 0x10', 'EndModule'];
const minimal = [...fields, ...moduleLines].join('\n');
const bytes = (text, encoding = 'utf8') => Uint8Array.from(Buffer.from(text, encoding));
const withFields = (...extra) => [...fields, ...extra, ...moduleLines].join('\n');
const parseText = (text) => gsd.parse(bytes(text));

// Compare only the documented API fields so additive, documented fields remain possible.
function model(value) {
  const { name, vendor, ident, revision, modular, modules, userPrmData,
    maxUserPrmDataLen, maxModules, maxInputLen, maxOutputLen, maxDataLen } = value;
  assert.ok(Array.isArray(modules));
  assert.ok(Array.isArray(userPrmData));
  return {
    name, vendor, ident, revision, modular,
    modules: Array.from(modules, ({ name, config }) => {
      assert.ok(Array.isArray(config));
      return { name, config: Array.from(config) };
    }),
    userPrmData: Array.from(userPrmData), maxUserPrmDataLen, maxModules, maxInputLen, maxOutputLen, maxDataLen,
  };
}

const expectedFixture = {
  name: 'Lernstation', vendor: 'SENTINEL Beispiel', ident: 0x5a31, revision: 2,
  modular: true,
  modules: [
    { name: '8 DI', config: [0x10] },
    { name: '8 DO', config: [0x20] },
    { name: '16 DI / 16 DO', config: [0x11, 0x21] },
  ],
  userPrmData: [0, 2, 16], maxUserPrmDataLen: null, maxModules: 4, maxInputLen: 8, maxOutputLen: 8, maxDataLen: 16,
};

function rejects(input, code, line) {
  const data = typeof input === 'string' ? bytes(input) : input;
  assert.throws(() => gsd.parse(data), (error) => {
    assert.ok(error instanceof Error);
    assert.equal(error.code, code);
    assert.equal(error.line, line);
    assert.ok(error.message.trim().length > 0);
    return true;
  });
}

test('synthetische ASCII-Datei: vollständiges Gerätemodell und unveränderte Konfigurationsbytes', () => {
  assert.equal(gsd.MAX_BYTES, 262144);
  const fixture = fs.readFileSync(fixturePath);
  assert.ok(fixture.every((byte) => byte <= 0x7f));
  assert.ok(fixture.toString('ascii').split(/\r?\n/).includes('#Profibus_DP'));
  assert.deepEqual(model(gsd.parse(Uint8Array.from(fixture))), expectedFixture);
});

test('gleicher Parservertrag ohne CommonJS im Browserkontext', () => {
  const sandbox = { Uint8Array, TextDecoder, TextEncoder };
  sandbox.window = sandbox;
  vm.runInNewContext(fs.readFileSync(gsdPath, 'utf8'), sandbox, { filename: gsdPath });
  assert.equal(sandbox.SentinelGSD.MAX_BYTES, gsd.MAX_BYTES);
  assert.deepEqual(model(sandbox.SentinelGSD.parse(Uint8Array.from(fs.readFileSync(fixturePath)))), expectedFixture);
});

test('kompakte Station: fehlende optionale Grenzen und Parameter bleiben leer', () => {
  assert.deepEqual(model(parseText(minimal)), {
    name: 'Prüfstation', vendor: 'Labor', ident: 1, revision: 0, modular: false,
    modules: [{ name: 'Eingang', config: [16] }], userPrmData: [],
    maxUserPrmDataLen: null, maxModules: null, maxInputLen: null, maxOutputLen: null, maxDataLen: null,
  });
  assert.deepEqual(parseText(withFields('User_Prm_Data_Len=0')).userPrmData, []);
  assert.equal(parseText(withFields('Max_User_Prm_Data_Len=0')).maxUserPrmDataLen, 0);
});

test('UTF-8-BOM, CRLF, Kommentare, gemischte Schreibweise und Listenfortsetzung', () => {
  const text = [
    '\ufeff', '  ; vor dem Marker', '', '  #Profibus_DP  ',
    '   gsd_REVISION \t= 5 ; Versionsgrenze',
    'vendor_NAME = "Labor; Süd" ; außerhalb des Strings',
    ' MODEL_name = "Übungsgerät"', 'ident_number = 65534',
    'protocol_IDENT = 0', 'STATION_type = 0', 'modular_station = 0',
    'user_prm_data_len=3', 'user_prm_data = 0x00, \\', '  128, 0xFF ; Ende der Liste',
    '', 'mOdUlE = "Karte; links" 0x10, \\', '   255 ; Konfigurationsliste', 'endMODULE',
  ].join('\r\n');
  const result = model(parseText(text));
  assert.equal(result.vendor, 'Labor; Süd');
  assert.equal(result.name, 'Übungsgerät');
  assert.equal(result.revision, 5);
  assert.equal(result.ident, 65534);
  assert.deepEqual(result.userPrmData, [0, 128, 255]);
  assert.deepEqual(result.modules, [{ name: 'Karte; links', config: [16, 255] }]);
});

test('Fortsetzung nur nach einem Byte und Komma, Fehler in der ersten betroffenen physischen Zeile', () => {
  const slash = '\\';
  for (const [head, tail] of [
    ['User_Prm_Data ', '=0x10'],
    ['User_Prm_Data= ', '0x10'],
    ['User_Prm_Data=, ', '0x10'],
    ['User_Prm_Data=0x', '10'],
    ['User_Prm_Data=0x10 ', ',0x20'],
    ['Module ', '="Karte" 0x10'],
    ['Module="Karte" ', '0x10'],
    ['Module="Kar', 'te" 0x10'],
    ['Max_Module=1, ', '2'],
  ]) {
    rejects(withFields(`${head}${slash}`, tail), 'invalid', 9);
  }
  rejects(withFields(`User_Prm_Data=0, ${slash}`, '; Kommentar', `1 ${slash}`, ',2'), 'invalid', 11);
  rejects(withFields(`User_Prm_Data=0, ${slash}`, '; Kommentar', '256'), 'invalid', 11);
  rejects(minimal.replace('EndModule', `EndModule ${slash}\n; Kommentar`), 'invalid', 10);

  const text = withFields('User_Prm_Data_Len=3', `User_Prm_Data=0, ${slash}`, '; Kommentar',
    `\t1, ${slash}`, '\t2');
  assert.deepEqual(parseText(text).userPrmData, [0, 1, 2]);
});

test('Tabulatoren sind kein Bestandteil zitierter Namen', () => {
  rejects(minimal.replace('Labor', 'La\tbor'), 'invalid', 3);
  rejects(minimal.replace('Prüfstation', 'Prüf\tstation'), 'invalid', 4);
  rejects(minimal.replace('Eingang', 'Ein\tgang'), 'invalid', 9);
  assert.equal(parseText(minimal.replace('"Eingang" 0x10', '"Eingang"\t0x10')).modules[0].name, 'Eingang');
});

test('klassisches Windows-1252 als Rückfall, einschließlich Eurozeichen', () => {
  const source = minimal.replace('"Labor"', '"S\xfcd \x80"');
  const result = parseText(minimal);
  const legacy = gsd.parse(bytes(source, 'latin1'));
  assert.equal(result.name, 'Prüfstation');
  assert.equal(legacy.name, 'Prüfstation');
  assert.equal(legacy.vendor, 'Süd €');
});

test('Modulplätze sind nicht die Zahl der Katalogdefinitionen; E/A-Limits sind deklarativ', () => {
  const text = [
    ...fields.slice(0, -1), 'Modular_Station=1', 'Max_Module=1',
    'Max_Input_Len=1', 'Max_Output_Len=2', 'Max_Data_Len=3',
    'Module="Karte A" 0x1F', 'EndModule', 'Module="Karte B" 0x2F', 'EndModule',
  ].join('\n');
  const result = model(parseText(text));
  assert.equal(result.modular, true);
  assert.equal(result.maxModules, 1);
  assert.equal(result.modules.length, 2);
  assert.deepEqual([result.maxInputLen, result.maxOutputLen, result.maxDataLen], [1, 2, 3]);
});

test('übliche typisierte Angaben sind möglich und keine Ausnahme für Tippfehler', () => {
  const result = parseText(withFields(
    'Hardware_Release="A"', 'Software_Release="1.2"',
    '9.6_supp=1', 'MaxTsdr_9.6=60', 'Max_Diag_Data_Len=6',
    'User_Prm_Data_Len=2', 'User_Prm_Data=0xFE,255', 'Max_User_Prm_Data_Len=2',
  ));
  assert.deepEqual(result.userPrmData, [254, 255]);
  assert.equal(result.maxUserPrmDataLen, 2);
  rejects(withFields('9.6_supp=ja'), 'invalid', 9);
  rejects(withFields('Revision=1.2'), 'invalid', 9);
});

test('nicht unterstütztes Format, Version, erweiterte Parametrierung und unbekanntes Feld', () => {
  rejects('<?xml version="1.0"?>\n<ISO15745Profile xmlns="http://www.profibus.com/GSDML/2003/11/DeviceProfile"/>', 'unsupported', 1);
  rejects(minimal.replace('GSD_Revision=0', 'GSD_Revision=6'), 'unsupported', 2);
  rejects(minimal.replace('Station_Type=0', 'Station_Type=1'), 'unsupported', 7);
  rejects(minimal.replace('Protocol_Ident=0', 'Protocol_Ident=1'), 'unsupported', 6);
  rejects(withFields('Ext_User_Prm_Data=1 "Erweitert"'), 'unsupported', 9);
  rejects(withFields('Unbekannte_Option=0'), 'unsupported', 9);
});

test('Syntaxfehler und doppelte Felder melden die physische Zeile', () => {
  rejects('; Kommentar\r\n\r\n' + minimal.replace('Ident_Number=1', 'Ident_Number=0xG'), 'invalid', 7);
  rejects(minimal.replace('"Labor"', 'Labor'), 'invalid', 3);
  rejects(minimal.replace('"Labor"', '"Labor'), 'invalid', 3);
  rejects(minimal.replace('"Labor"', '""'), 'invalid', 3);
  rejects(withFields('MODEL_NAME="Zweite Station"'), 'invalid', 9);
  rejects(minimal.replace('Ident_Number=1', 'Ident_Number=0'), 'invalid', 5);
  rejects(minimal.replace('Ident_Number=1', 'Ident_Number=65535'), 'invalid', 5);
  rejects(minimal.replace('Modular_Station=0', 'Modular_Station=2'), 'invalid', 8);
});

test('fehlende Pflichtfelder, Module und Modulplätze verhindern Übernahme', () => {
  for (const required of fields.slice(1)) {
    rejects([...fields.filter((line) => line !== required), ...moduleLines].join('\n'), 'invalid', null);
  }
  rejects(fields.join('\n'), 'invalid', null);
  const modular = minimal.replace('Modular_Station=0', 'Modular_Station=1');
  rejects(modular, 'invalid', null);
  rejects(modular.replace('Module="', 'Max_Module=0\nModule="'), 'invalid', 9);
});

test('Modulblöcke sind nicht leer, korrekt geschlossen und enthalten nur Headerbytes', () => {
  rejects(minimal.replace('Module="Eingang" 0x10', 'Module="Eingang"'), 'invalid', 9);
  rejects(minimal.replace('\nEndModule', ''), 'invalid', 9);
  rejects(minimal.replace('EndModule', 'Module="Verschachtelt" 0x20\nEndModule\nEndModule'), 'invalid', 10);
  rejects(minimal.replace('\nEndModule', ', \\'), 'invalid', 9);
  rejects(minimal.replace('0x10', '0x100'), 'invalid', 9);
  rejects(minimal.replace('0x10', '0x10,,0x20'), 'invalid', 9);
  rejects(minimal.replace('EndModule', 'EndModule\nEndModule'), 'invalid', 11);
  for (const header of ['User_Prm_Data_Len=0', 'mOdEl_NaMe="Karte"', '9.6_supp=1']) {
    rejects(minimal.replace('EndModule', `${header}\nEndModule`), 'invalid', 10);
  }
  for (const unsupported of ['Unbekanntes_Unterfeld=0', '  12\t; Siemens-Modulreferenz']) {
    rejects(minimal.replace('EndModule', `${unsupported}\nEndModule`), 'unsupported', 10);
  }
  rejects(minimal.replace('EndModule', '12x\nEndModule'), 'invalid', 10);
  rejects(withFields('12'), 'invalid', 9);
});

test('globale Parameterbytes brauchen passende Länge und halten das Maximum ein', () => {
  rejects(withFields('User_Prm_Data=0x10'), 'invalid', 9);
  rejects(withFields('User_Prm_Data_Len=1'), 'invalid', 9);
  rejects(withFields('User_Prm_Data_Len=0', 'User_Prm_Data=0x10'), 'invalid', 10);
  rejects(withFields('User_Prm_Data_Len=2', 'User_Prm_Data=0x10'), 'invalid', 10);
  rejects(withFields('User_Prm_Data_Len=1', 'User_Prm_Data=0x10,0x20'), 'invalid', 10);
  rejects(withFields('User_Prm_Data_Len=2', 'User_Prm_Data=0x10,0x20', 'Max_User_Prm_Data_Len=1'), 'invalid', 11);
  rejects(withFields('User_Prm_Data_Len=1', 'User_Prm_Data=256'), 'invalid', 10);
});

test('Bytegrenze unterscheidet 245 gültige Bytes von einem Schlusskomma nach 244 Bytes', () => {
  const values = Array(244).fill(16);
  const list = values.join(',');
  const params = (value) => withFields('User_Prm_Data_Len=244', `User_Prm_Data=${value}`);
  const config = (value) => minimal.replace('0x10', () => value);
  assert.deepEqual(parseText(params(list)).userPrmData, values);
  assert.deepEqual(parseText(config(list)).modules[0].config, values);
  rejects(withFields('User_Prm_Data_Len=245', `User_Prm_Data=${list},0`), 'unsupported', 10);
  rejects(withFields('User_Prm_Data_Len=245'), 'invalid', 9);
  for (const [makeText, line] of [[params, 10], [config, 9]]) {
    rejects(makeText(`${list},`), 'invalid', line);
    rejects(makeText(`${list},256`), 'invalid', line);
    rejects(makeText(`${list},0`), 'unsupported', line);
    rejects(makeText(`${list}, \\\n  0`), 'unsupported', line + 1);
    rejects(makeText(`${values.slice(1).join(',')}, \\\n  16,`), 'invalid', line + 1);
  }
});

test('Dateigröße, Steuerzeichen und Binärdaten werden abgewiesen', () => {
  rejects(bytes(minimal.padEnd(262145, ' ')), 'unsupported', null);
  rejects(minimal.replace('Labor', 'La\u0000bor'), 'invalid', 3);
  rejects(minimal.replace('Labor', 'La\u001bbor'), 'invalid', 3);
  rejects(Uint8Array.of(0x00, 0x01, 0x89, 0xff), 'invalid', 1);
});

test('überlange Einzelzeilen, fortgesetzte Byte-Listen und Modulkataloge werden begrenzt', () => {
  // Stay below MAX_BYTES so these cases exercise content limits, not file size.
  const line = minimal.replace('Labor', 'L'.repeat(100000));
  const chunk = '0'.repeat(2200);
  const list = minimal.replace('0x10', Array(4).fill(chunk).join(', \\\n'));
  const catalog = [...fields.slice(0, -1), 'Modular_Station=1', 'Max_Module=1',
    ...Array.from({ length: 3000 }, (_, i) => `Module="Karte ${i}" 0x10\nEndModule`),
  ].join('\n');
  for (const input of [line, list, catalog]) {
    assert.ok(bytes(input).length < 262144);
  }
  rejects(line, 'unsupported', 3);
  rejects(list, 'unsupported', 12);
  rejects(catalog, 'unsupported', 522);
});
