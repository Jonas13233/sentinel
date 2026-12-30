// Offline-Entwurf: prüft Struktur und Werte, nicht die Geräteauslegung.
(() => {
  "use strict";

  const FORMAT = "sentinel-dp-plan";
  const VERSION = 1;
  const RUNNER_VERSION = 2;
  const RUNNER_MASTER = 2;
  const RUNNER_TYPE = Object.freeze({
    kind: "dp-runner-et200l-v1",
    ident: 23,
    baud: 19200,
    config: Object.freeze([33, 17]),
    userPrmData: Object.freeze([0, 0, 0, 0, 0]),
    inputBytes: 2,
    outputBytes: 2,
    byteOrder: "little",
    watchdogMs: 1000,
    minTsdr: 30,
  });
  const RUNNER_TYPE_KEYS = Object.keys(RUNNER_TYPE);
  const MAX_BYTES = 1024 * 1024;
  const MAX_BYTES_MESSAGE = "Die Busentwurfsdatei überschreitet die Grenze von 1 MiB (1.048.576 UTF-8-Bytes).";
  const MAX_STATIONS = 32;
  const MAX_TYPES = 32;
  const MAX_SLOTS = 64;
  const MAX_ID = 2147483647;
  const MAX_MODULE_DEFINITIONS = 256;
  const MAX_GSD_BYTES_PER_LIST = 244;
  const MAX_GSD_LINE = 4096;
  const MAX_WORD = 65535;
  // Tiefster Pfad: Entwurf → Typen → Typ → Module → Modul → Konfigurationsbytes.
  const MAX_DEPTH = 6;
  const BAD_GSD_TEXT = /["\x00-\x1F\x7F-\x9F\u2028\u2029\uD800-\uDFFF\p{Cf}]/u;

  const PLAN_KEYS = ["format", "version", "master", "types", "stations"];
  // Genau das exportierte Modell aus gsd.js, ohne Ursprungsdatei oder Zusatzfelder.
  const TYPE_KEYS = ["name", "vendor", "ident", "revision", "modular", "modules", "userPrmData",
    "maxUserPrmDataLen", "maxModules", "maxInputLen", "maxOutputLen", "maxDataLen"];
  const MODULE_KEYS = ["name", "config"];
  const STATION_KEYS = ["id", "address", "ident", "slots", "parameters"];
  const SLOT_KEYS = ["position", "ident", "module"];
  const objectSource = Function.prototype.toString.call(Object);
  const typedArrayPrototype = Object.getPrototypeOf(Uint8Array.prototype);
  const typedArrayKind = Object.getOwnPropertyDescriptor(typedArrayPrototype, Symbol.toStringTag).get;
  const typedArrayByteLength = Object.getOwnPropertyDescriptor(typedArrayPrototype, "byteLength").get;
  const utf8 = new TextEncoder();

  const diagnostics = new WeakSet();

  function fail(message) {
    const error = new Error(message);
    diagnostics.add(error);
    throw error;
  }

  function withInputDiagnosis(read, message) {
    try {
      return read();
    } catch (error) {
      // Nur eigene Diagnosen weitergeben; fremde Fehlertexte nicht auslesen.
      if (diagnostics.has(error)) throw error;
      fail(message);
    }
  }

  function tooLarge() {
    fail(MAX_BYTES_MESSAGE);
  }

  function empty() {
    return { format: FORMAT, version: VERSION, master: 2, types: [], stations: [] };
  }

  // Versionsmerkmal für bereits validierte Pläne; die Identnummer allein reicht nicht.
  function isFixed(plan) {
    return plan?.format === FORMAT && plan.version === RUNNER_VERSION;
  }

  function integer(value, min, max, label) {
    if (!Number.isInteger(value) || value < min || value > max) {
      fail(`${label} muss eine Ganzzahl von ${min} bis ${max} sein.`);
    }
    return value === 0 ? 0 : value;
  }

  function ownData(value, key, label) {
    const descriptor = Object.getOwnPropertyDescriptor(value, key);
    if (!descriptor || !descriptor.enumerable || !Object.hasOwn(descriptor, "value")) {
      fail(`${label} fehlt oder ist kein eigenes Datenfeld.`);
    }
    return descriptor.value;
  }

  function isRecord(value) {
    if (value === null || typeof value !== "object" || Array.isArray(value)) return false;
    const prototype = Object.getPrototypeOf(value);
    if (prototype === null || prototype === Object.prototype) return true;
    // Normale JSON-Objekte aus einem anderen Browser-Kontext ebenfalls zulassen.
    const constructor = Object.getOwnPropertyDescriptor(prototype, "constructor")?.value;
    return Object.getPrototypeOf(prototype) === null && typeof constructor === "function"
      && Function.prototype.toString.call(constructor) === objectSource;
  }

  class Snapshot {
    constructor() {
      this.size = 0;
    }

    // Zählt den kompakten JSON-Download bereits während der validierten Kopie.
    // Nur einzelne, längenbegrenzte Texte werden für ihre UTF-8-Länge serialisiert.
    charge(bytes) {
      this.size += bytes;
      if (this.size > MAX_BYTES) tooLarge();
    }

    record(value, keys, label) {
      if (!isRecord(value)) fail(`${label} muss ein Objekt sein.`);
      if (Reflect.ownKeys(value).length > keys.length) fail(`${label} enthält nicht erlaubte Felder.`);
      const fields = Object.create(null);
      for (const key of keys) fields[key] = ownData(value, key, `${label}: Feld ${key}`);
      this.charge(2 + keys.length - 1 + keys.reduce((sum, key) => sum + key.length + 3, 0));
      return fields;
    }

    list(value, min, max, label, copyItem) {
      if (!Array.isArray(value)) fail(`${label} muss eine Liste sein.`);
      const length = value.length;
      if (!Number.isInteger(length) || length < min || length > max) {
        fail(min === max ? `${label} muss genau ${min} Einträge enthalten.`
          : `${label} muss ${min} bis ${max} Einträge enthalten.`);
      }
      if (Reflect.ownKeys(value).length !== length + 1) {
        fail(`${label} darf keine fehlenden Einträge oder Zusatzfelder enthalten.`);
      }
      this.charge(2 + Math.max(0, length - 1));
      const result = [];
      for (let i = 0; i < length; i++) {
        result.push(copyItem(ownData(value, i, `${label}: Eintrag ${i + 1}`), i));
      }
      return result;
    }

    number(value, min, max, label) {
      const result = integer(value, min, max, label);
      this.charge(String(result).length);
      return result;
    }

    wordOrNull(value, label) {
      if (value === null) {
        this.charge(4);
        return null;
      }
      return this.number(value, 0, MAX_WORD, label);
    }

    text(value, maxLength, label) {
      if (typeof value !== "string" || value.length > maxLength || !value.trim() || BAD_GSD_TEXT.test(value)) {
        fail(`${label} muss ein nichtleerer GSD-Name mit höchstens ${maxLength} Zeichen ohne Anführungs-, Steuer- oder Formatzeichen sein.`);
      }
      this.charge(utf8.encode(JSON.stringify(value)).byteLength);
      return value;
    }

    bytes(value, min, max, label) {
      return this.list(value, min, max, label,
        (byte, i) => this.number(byte, 0, 255, `${label}: Byte ${i + 1}`));
    }

    runnerType(value) {
      const label = "Festes DP-Runner-Profil (Version 2)";
      const source = this.record(value, RUNNER_TYPE_KEYS, label);
      const type = {};
      for (const key of RUNNER_TYPE_KEYS) {
        const expected = RUNNER_TYPE[key];
        const field = `${label}: ${key}`;
        if (Array.isArray(expected)) {
          const bytes = this.bytes(source[key], expected.length, expected.length, field);
          if (bytes.some((byte, i) => byte !== expected[i])) fail(`${field} weicht vom festen Profilwert ab.`);
          type[key] = bytes;
        } else {
          if (source[key] !== expected) fail(`${field} weicht vom festen Profilwert ab.`);
          this.charge(JSON.stringify(expected).length);
          type[key] = expected;
        }
      }
      return type;
    }

    type(value, label) {
      const source = this.record(value, TYPE_KEYS, label);
      if (source.modular !== true) fail(`${label}: Nur modulare GSD-Gerätemodelle sind im Busentwurf erlaubt.`);
      this.charge(4); // true
      const maxModules = this.number(source.maxModules, 1, MAX_SLOTS, `${label}: Max_Module`);
      const name = this.text(source.name, MAX_GSD_LINE - 'Model_Name=""'.length, `${label}: Modellname`);
      const vendor = this.text(source.vendor, MAX_GSD_LINE - 'Vendor_Name=""'.length, `${label}: Herstellername`);
      const ident = this.number(source.ident, 1, 65534, `${label}: Identnummer`);
      const revision = this.number(source.revision, 0, 5, `${label}: GSD-Revision`);
      const modules = this.list(source.modules, 1, MAX_MODULE_DEFINITIONS, `${label}: Moduldefinitionen`, (item, i) => {
        const moduleLabel = `${label}, Moduldefinition ${i + 1}`;
        const module = this.record(item, MODULE_KEYS, moduleLabel);
        return {
          name: this.text(module.name, MAX_GSD_LINE - 'Module="" 0'.length, `${moduleLabel}: Name`),
          config: this.bytes(module.config, 1, MAX_GSD_BYTES_PER_LIST, `${moduleLabel}: Konfigurationsbytes`),
        };
      });
      const userPrmData = this.bytes(source.userPrmData, 0, MAX_GSD_BYTES_PER_LIST, `${label}: Globale Parameterbytes`);
      const maxUserPrmDataLen = this.wordOrNull(source.maxUserPrmDataLen, `${label}: Max_User_Prm_Data_Len`);
      if (maxUserPrmDataLen !== null && userPrmData.length > maxUserPrmDataLen) {
        fail(`${label}: Die globalen Parameterbytes überschreiten Max_User_Prm_Data_Len.`);
      }
      const maxInputLen = this.wordOrNull(source.maxInputLen, `${label}: Max_Input_Len`);
      const maxOutputLen = this.wordOrNull(source.maxOutputLen, `${label}: Max_Output_Len`);
      const maxDataLen = this.wordOrNull(source.maxDataLen, `${label}: Max_Data_Len`);
      return { name, vendor, ident, revision, modular: true, modules, userPrmData, maxUserPrmDataLen,
        maxModules, maxInputLen, maxOutputLen, maxDataLen };
    }
  }

  function validate(plan) {
    return withInputDiagnosis(() => snapshotPlan(plan), "Die Daten des Busentwurfs konnten nicht gelesen werden.");
  }

  function hasOnlyGsdTypes(types) {
    // Nur zur alten Versionsdiagnose; keine Getter auf unvalidierten Typen aufrufen.
    if (!Array.isArray(types)) return false;
    const length = types.length;
    if (!Number.isInteger(length) || length < 1 || length > MAX_TYPES) return false;
    for (let i = 0; i < length; i++) {
      const type = Object.getOwnPropertyDescriptor(types, i)?.value;
      if (!isRecord(type) || Object.getOwnPropertyDescriptor(type, "modular")?.value !== true
        || !Array.isArray(Object.getOwnPropertyDescriptor(type, "modules")?.value)) return false;
    }
    return true;
  }

  function snapshotPlan(plan) {
    const snapshot = new Snapshot();
    const source = snapshot.record(plan, PLAN_KEYS, "Busentwurf");
    if (source.format !== FORMAT) fail("Die Datei hat nicht das erwartete Format sentinel-dp-plan.");
    const { version } = source;
    const fixed = isFixed(source);
    if (fixed && hasOnlyGsdTypes(source.types)) {
      fail("Die Busentwurfsversion wird nicht unterstützt; erwartet wird Version 1.");
    }
    if (version !== VERSION && !fixed) {
      fail("Die Busentwurfsversion wird nicht unterstützt; erwartet wird Version 1 (GSD) oder Version 2 (festes DP-Runner-Profil).");
    }
    snapshot.charge(FORMAT.length + 2 + String(version).length);
    const master = snapshot.number(source.master, 0, 125, "Offline-Masteradresse");
    if (fixed && master !== RUNNER_MASTER) fail(`Das feste DP-Runner-Profil benötigt Offline-Masteradresse ${RUNNER_MASTER}.`);
    const typesByIdent = new Map();
    const types = snapshot.list(source.types, fixed ? 1 : 0, fixed ? 1 : MAX_TYPES,
      fixed ? "Typenliste für das feste DP-Runner-Profil (Version 2)" : "Gerätetypen", (item, i) => {
        const type = fixed ? snapshot.runnerType(item) : snapshot.type(item, `Gerätetyp ${i + 1}`);
        if (typesByIdent.has(type.ident)) fail(`Für Identnummer ${type.ident} darf nur ein Typstand eingetragen sein.`);
        typesByIdent.set(type.ident, type);
        return type;
      });
    const usedTypes = new Set();
    const ids = new Set();
    const addresses = new Set();
    const stations = snapshot.list(source.stations, fixed ? 1 : 0, MAX_STATIONS, "Stationen", (item, i) => {
      const label = `Station ${i + 1}`;
      const station = snapshot.record(item, STATION_KEYS, label);
      const id = snapshot.number(station.id, 1, MAX_ID, `${label}: Stations-ID`);
      if (ids.has(id)) fail(`${label}: Stations-ID ${id} ist mehrfach vergeben.`);
      ids.add(id);
      const address = snapshot.number(station.address, 0, 125, `${label}: Stationsadresse`);
      if (address === master) fail(`${label}: Adresse ${address} ist für den Offline-Master reserviert.`);
      if (addresses.has(address)) fail(`${label}: Adresse ${address} ist bereits an eine Station vergeben.`);
      addresses.add(address);
      const ident = snapshot.number(station.ident, 1, 65534, `${label}: Identnummer`);
      const type = typesByIdent.get(ident);
      if (!type) {
        fail(fixed ? `${label}: Das feste DP-Runner-Profil benötigt Identnummer ${RUNNER_TYPE.ident}.`
          : `${label}: Zu Identnummer ${ident} fehlt der Gerätetyp.`);
      }
      usedTypes.add(ident);
      if (fixed) {
        const slots = snapshot.list(station.slots, 0, 0, `${label}: Steckplatzliste im festen DP-Runner-Profil`);
        const parameters = snapshot.bytes(station.parameters, 0, 0, `${label}: Stationsparameterliste im festen DP-Runner-Profil`);
        return { id, address, ident, slots, parameters };
      }
      let previousPosition = 0;
      const slots = snapshot.list(station.slots, 0, type.maxModules, `${label}: Steckplätze`, (entry, j) => {
        const slotLabel = `${label}, Steckplatzeintrag ${j + 1}`;
        const slot = snapshot.record(entry, SLOT_KEYS, slotLabel);
        const position = snapshot.number(slot.position, 1, type.maxModules, `${slotLabel}: Position`);
        if (position <= previousPosition) fail(`${slotLabel}: Positionen müssen eindeutig und aufsteigend sortiert sein.`);
        previousPosition = position;
        const slotIdent = snapshot.number(slot.ident, 1, 65534, `${slotLabel}: Typ-Identnummer`);
        if (slotIdent !== ident) fail(`${slotLabel}: Das Modul gehört nicht zum Gerätetyp der Station.`);
        const module = snapshot.number(slot.module, 0, type.modules.length - 1, `${slotLabel}: Modulindex`);
        return { position, ident: slotIdent, module };
      });
      const length = type.userPrmData.length;
      const parameters = snapshot.bytes(station.parameters, length, length, `${label}: Parameterbytes`);
      return { id, address, ident, slots, parameters };
    });
    for (const type of types) {
      if (!usedTypes.has(type.ident)) fail(`Der Gerätetyp mit Identnummer ${type.ident} wird von keiner Station verwendet.`);
    }
    return { format: FORMAT, version, master, types, stations };
  }

  function encode(plan) {
    return JSON.stringify(validate(plan));
  }

  // JSON.parse allein würde doppelte (auch unterschiedlich maskierte) Schlüssel
  // überschreiben. Vorab die Struktur begrenzt ablaufen, bevor Objekte entstehen.
  function checkJson(text, maxDepth, subject, integerSyntax) {
    const atom = /(?:true|false|null|-?(0|[1-9][0-9]*)(?:\.([0-9]+))?(?:[eE]([+-]?[0-9]+))?)/y;
    let offset = 0;

    function syntax() {
      fail(`Ungültiges JSON im ${subject} (Zeichen ${offset + 1}).`);
    }

    function space() {
      while (text[offset] === " " || text[offset] === "\t" || text[offset] === "\n" || text[offset] === "\r") offset++;
    }

    function string() {
      const start = offset++;
      while (offset < text.length) {
        const char = text[offset++];
        if (char === '"') return start;
        if (char === "\\") offset++; // Maskierung beim anschließenden JSON.parse prüfen.
      }
      syntax();
    }

    function value(depth) {
      space();
      const first = text[offset];
      if (first === '"') {
        string();
      } else if (first === "{" || first === "[") {
        if (depth >= maxDepth) fail(`Das JSON ist zu tief verschachtelt (höchstens ${maxDepth} Ebenen).`);
        const keys = first === "{" ? new Set() : null;
        const end = keys ? "}" : "]";
        offset++;
        space();
        if (text[offset] === end) {
          offset++;
          return;
        }
        let count = 0;
        for (;;) {
          if (keys) {
            if (text[offset] !== '"') syntax();
            const start = string();
            let key;
            try {
              key = JSON.parse(text.slice(start, offset));
            } catch {
              syntax();
            }
            if (keys.has(key)) fail(`Doppelter JSON-Schlüssel im ${subject} (Zeichen ${start + 1}).`);
            keys.add(key);
            if (keys.size > TYPE_KEYS.length) fail(`Ein JSON-Objekt enthält zu viele Felder für einen ${subject}.`);
            space();
            if (text[offset++] !== ":") syntax();
          } else if (++count > MAX_MODULE_DEFINITIONS) {
            fail(`Eine JSON-Liste enthält zu viele Einträge für einen ${subject}.`);
          }
          value(depth + 1);
          space();
          if (text[offset] === end) {
            offset++;
            return;
          }
          if (text[offset++] !== ",") syntax();
          space();
        }
      } else {
        atom.lastIndex = offset;
        const token = atom.exec(text);
        if (!token) syntax();
        const [, whole, decimal = "", exponent = "0"] = token;
        if (token[2] !== undefined || token[3] !== undefined) {
          if (integerSyntax) fail(`Nur Ganzzahlschreibweise im ${subject} (Zeichen ${offset + 1}).`);
          // JSON.parse kann Nachkommastellen zu einer erlaubten Ganzzahl runden.
          let end = whole.length + decimal.length;
          while (end > 0 && (end > whole.length ? decimal[end - whole.length - 1] : whole[end - 1]) === "0") end--;
          if (end > 0 && end > whole.length + Number(exponent)) {
            fail(`Der Zahlenwert im ${subject} muss ganzzahlig sein (Zeichen ${offset + 1}).`);
          }
        }
        offset = atom.lastIndex;
      }
    }

    value(0);
    space();
    if (offset !== text.length) syntax();
  }

  // Auch das E/A-Zuordnungspaket enthält nur Ganzzahlen und einen Busentwurf.
  function readStrictJson(bytes, { maxBytes = MAX_BYTES, maxDepth = MAX_DEPTH, subject = "Busentwurf",
    file = "Busentwurfsdatei", sizeMessage = MAX_BYTES_MESSAGE, integerSyntax = false } = {}) {
    if (typedArrayKind.call(bytes) !== "Uint8Array") {
      fail(`Zum Laden des ${subject}s werden Dateibytes (Uint8Array) benötigt.`);
    }
    if (typedArrayByteLength.call(bytes) > maxBytes) fail(sizeMessage);
    let text;
    try {
      text = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(bytes);
    } catch {
      fail(`Die ${file} ist kein gültiger UTF-8-Text.`);
    }
    checkJson(text, maxDepth, subject, integerSyntax);
    try {
      return JSON.parse(text);
    } catch {
      fail(`Die ${file} enthält ungültiges JSON.`);
    }
  }

  function decode(bytes) {
    return validate(readStrictJson(bytes));
  }

  function nextStationId(stations) {
    const ids = new Set(stations.map((station) => station.id));
    let id = Math.max(0, ...ids) + 1;
    if (id > MAX_ID) {
      id = 1;
      while (ids.has(id)) id++;
    }
    return id;
  }

  function matchType(copy, model) {
    const candidate = withInputDiagnosis(() => new Snapshot().type(model, "Ausgewählter Gerätetyp"),
      "Die Daten des ausgewählten Gerätetyps konnten nicht gelesen werden.");
    const existing = copy.types.find((type) => type.ident === candidate.ident);
    // Beide Seiten sind vollständige, normalisierte Snapshots, nie externe Getter.
    const changes = existing
      ? TYPE_KEYS.filter((key) => JSON.stringify(existing[key]) !== JSON.stringify(candidate[key]))
      : [];
    return { candidate, existing, changes };
  }

  function compareType(plan, model) {
    const copy = validate(plan);
    if (isFixed(copy)) fail("Das feste DP-Runner-Profil enthält keinen GSD-Typstand.");
    const { candidate, existing, changes } = matchType(copy, model);
    const addresses = copy.stations.filter((station) => station.ident === candidate.ident)
      .map((station) => station.address);
    const modules = [];
    if (changes.includes("modules")) {
      for (let i = 0; i < Math.max(existing.modules.length, candidate.modules.length); i++) {
        if (JSON.stringify(existing.modules[i]) !== JSON.stringify(candidate.modules[i])) modules.push(i + 1);
      }
    }
    return { ident: candidate.ident, addresses, changes, modules, equal: Boolean(existing) && !changes.length };
  }

  function addStation(plan, model, address) {
    const copy = validate(plan);
    if (isFixed(copy)) fail("GSD-Gerätetypen und das feste DP-Runner-Profil dürfen nicht gemischt werden.");
    if (copy.stations.length >= MAX_STATIONS) fail(`Der Busentwurf ist auf ${MAX_STATIONS} Stationen begrenzt.`);
    const { candidate, existing, changes } = matchType(copy, model);
    if (changes.length) {
      fail(`Für Identnummer ${candidate.ident} verwendet der Busentwurf bereits einen anderen Typstand.`);
    }
    const id = nextStationId(copy.stations);
    const type = existing ?? candidate;
    if (!existing) copy.types.push(type);
    copy.stations.push({ id, address, ident: type.ident, slots: [], parameters: type.userPrmData.slice() });
    return validate(copy);
  }

  function addFixedStation(plan, address) {
    const copy = validate(plan);
    if (!isFixed(copy)) {
      if (copy.stations.length !== 0) fail("GSD-Gerätetypen und das feste DP-Runner-Profil dürfen nicht gemischt werden.");
      if (copy.master !== RUNNER_MASTER) {
        fail(`Für das feste DP-Runner-Profil muss die Offline-Masteradresse des leeren Entwurfs bereits ${RUNNER_MASTER} sein.`);
      }
      copy.version = RUNNER_VERSION;
      copy.types = [RUNNER_TYPE];
    }
    if (copy.stations.length >= MAX_STATIONS) fail(`Der Busentwurf ist auf ${MAX_STATIONS} Stationen begrenzt.`);
    const id = nextStationId(copy.stations);
    copy.stations.push({ id, address, ident: RUNNER_TYPE.ident, slots: [], parameters: [] });
    return validate(copy);
  }

  function removeStation(plan, id) {
    const copy = validate(plan);
    const target = integer(id, 1, MAX_ID, "Stations-ID");
    const index = copy.stations.findIndex((station) => station.id === target);
    if (index < 0) fail(`Im Busentwurf gibt es keine Station mit ID ${target}.`);
    const [removed] = copy.stations.splice(index, 1);
    if (isFixed(copy) && copy.stations.length === 0) return empty();
    if (!copy.stations.some((station) => station.ident === removed.ident)) {
      copy.types = copy.types.filter((type) => type.ident !== removed.ident);
    }
    return copy;
  }

  const api = Object.freeze({ MAX_BYTES, empty, validate, encode, decode, addStation, removeStation, readStrictJson,
    addFixedStation, isFixed, RUNNER_TYPE, compareType });
  if (typeof module === "object" && module?.exports) module.exports = api;
  if (typeof window !== "undefined") window.SentinelBusPlan = api;
})();
