// Offline-Zuordnungsentwurf für die virtuelle Lernstation. Keine ST-Prüfung oder Gerätekommunikation.
(() => {
  "use strict";

  const FORMAT = "sentinel-io-map";
  const VERSION = 1;
  const PROFILE = "lernstation-v1";
  const FIXED_PLAN_MESSAGE = "DP-Runner-Festprofil (Busplan V2): Virtuelle E/A-Zuordnung einschließlich Dateiimport "
    + "und Signalprobe sind gesperrt. Sie sind nur für das steckplatzbasierte Lernprofil vorgesehen.";
  const MAX_BYTES = 2 * 1024 * 1024;
  const MAX_BYTES_MESSAGE = "Die E/A-Zuordnungsdatei überschreitet die Grenze von 2 MiB (2.097.152 UTF-8-Bytes).";
  const MAX_SYMBOLS = 256;
  const MAX_LINKS = 256;
  const MAX_PROGRAM_CHARS = 65536;
  const TYPE = "BOOL";
  const PORT = { DI: "I", DO: "Q" };
  const utf8 = new TextEncoder();
  const commonJS = typeof module === "object" && module?.exports;
  const objectSource = Function.prototype.toString.call(Object);
  const diagnostics = new WeakSet();

  // Vollständiger, kanonischer Typ-Snapshot aus examples/lernstation.gsd (BusPlan.validate).
  // Die Kanalzahlen sind Festlegungen dieses virtuellen Profils, keine Interpretation der Bytes.
  const learningType = JSON.stringify({
    name: "Lernstation", vendor: "SENTINEL Beispiel", ident: 0x5a31, revision: 2, modular: true,
    modules: [{ name: "8 DI", config: [0x10] }, { name: "8 DO", config: [0x20] },
      { name: "16 DI / 16 DO", config: [0x11, 0x21] }],
    userPrmData: [0x00, 0x02, 0x10], maxUserPrmDataLen: null, maxModules: 4,
    maxInputLen: 8, maxOutputLen: 8, maxDataLen: 16,
  });
  const moduleChannels = [{ DI: 8, DO: 0 }, { DI: 0, DO: 8 }, { DI: 16, DO: 16 }];

  // V2-Symbolregeln wie in app.js (symbolProblem) und runtime.py (_validate_symbols).
  const identifier = /^[A-Za-z_][A-Za-z0-9_]*$/;
  const stKeywords = new Set(`
    ABSTRACT ACTION AND ANY ANY_BIT ANY_DATE ANY_DERIVED ANY_ELEMENTARY ANY_INT
    ANY_MAGNITUDE ANY_NUM ANY_REAL ANY_STRING ARRAY AS AT BOOL BYTE BY CASE CHAR
    CLASS CONFIGURATION CONSTANT CONTINUE DATE DATE_AND_TIME DINT DO DT DWORD ELSE
    ELSIF END_ACTION END_CASE END_CLASS END_CONFIGURATION END_FOR END_FUNCTION
    END_FUNCTION_BLOCK END_IF END_INTERFACE END_METHOD END_NAMESPACE END_PROGRAM
    END_REPEAT END_RESOURCE END_STEP END_STRUCT END_TRANSITION END_TYPE END_VAR
    END_WHILE EN ENO EXIT EXTENDS F_EDGE FALSE FINAL FOR FROM FUNCTION FUNCTION_BLOCK
    IF IMPLEMENTS INITIAL_STEP INT INTERFACE INTERNAL LDATE LDATE_AND_TIME LDT LINT
    LREAL LTIME LTIME_OF_DAY LTOD LWORD METHOD MOD NAMESPACE NON_RETAIN NOT NULL OF
    ON OR OVERRIDE POINTER PRIVATE PROGRAM PROTECTED PUBLIC R_EDGE READ_ONLY
    READ_WRITE REAL REF REF_TO REPEAT RESOURCE RETAIN RETURN SINT STEP STRING STRUCT
    SUPER TASK THEN THIS TIME TIME_OF_DAY TO TOD TRANSITION TRUE TYPE UDINT UINT
    ULINT UNTIL USINT USING VAR VAR_ACCESS VAR_CONFIG VAR_EXTERNAL VAR_GLOBAL
    VAR_IN_OUT VAR_INPUT VAR_INST VAR_OUTPUT VAR_TEMP VOID WCHAR WHILE WITH WORD
    WSTRING XOR
  `.trim().split(/\s+/));

  function fail(message) {
    const error = new Error(message);
    diagnostics.add(error);
    throw error;
  }

  function tooLarge() {
    fail(MAX_BYTES_MESSAGE);
  }

  function busPlan() {
    const api = commonJS ? require("./bus-plan.js") : globalThis.window?.SentinelBusPlan;
    if (typeof api?.validate !== "function" || typeof api.readStrictJson !== "function") {
      fail("Das lokale Busentwurfsmodell mit strengem JSON-Leser ist nicht verfügbar.");
    }
    return api;
  }

  function ownData(value, key, label) {
    const descriptor = Object.getOwnPropertyDescriptor(value, key);
    if (!descriptor?.enumerable || !Object.hasOwn(descriptor, "value")) {
      fail(`${label} fehlt oder ist kein eigenes Datenfeld.`);
    }
    return descriptor.value;
  }

  function record(value, keys, label) {
    if (value === null || typeof value !== "object" || Array.isArray(value)) fail(`${label} muss ein Objekt sein.`);
    const prototype = Object.getPrototypeOf(value);
    if (prototype !== null && prototype !== Object.prototype) {
      // Normale JSON-Objekte aus einem anderen Browser-Kontext zulassen.
      const constructor = Object.getOwnPropertyDescriptor(prototype, "constructor")?.value;
      if (Object.getPrototypeOf(prototype) !== null || typeof constructor !== "function"
          || Function.prototype.toString.call(constructor) !== objectSource) fail(`${label} muss ein Objekt sein.`);
    }
    if (Reflect.ownKeys(value).length > keys.length) fail(`${label} enthält nicht erlaubte Felder.`);
    const fields = Object.create(null);
    for (const key of keys) fields[key] = ownData(value, key, `${label}: Feld ${key}`);
    return fields;
  }

  function list(value, min, max, label, copyItem) {
    if (!Array.isArray(value)) fail(`${label} muss eine Liste sein.`);
    const length = integer(Object.getOwnPropertyDescriptor(value, "length")?.value, min, max, `${label}: Anzahl`);
    if (Reflect.ownKeys(value).length !== length + 1) {
      fail(`${label} darf keine fehlenden Einträge oder Zusatzfelder enthalten.`);
    }
    const result = [];
    for (let i = 0; i < length; i++) result.push(copyItem(ownData(value, i, `${label}: Eintrag ${i + 1}`), i));
    return result;
  }

  function integer(value, min, max, label) {
    if (!Number.isInteger(value) || value < min || value > max) {
      fail(`${label} muss eine Ganzzahl von ${min} bis ${max} sein.`);
    }
    return value === 0 ? 0 : value;
  }

  function symbolKey(name, label) {
    if (typeof name !== "string") fail(`${label}: Symbolname muss ein ASCII-Bezeichner sein.`);
    if (name.length > MAX_BYTES) tooLarge();
    if (!identifier.test(name)) fail(`${label}: Symbolname muss ein ASCII-Bezeichner sein.`);
    return name.toUpperCase();
  }

  function snapshotProgram(source) {
    const lengthError = "ST-Programmtext mit höchstens 65.536 Zeichen erforderlich.";
    if (typeof source !== "string" || source.length > 2 * MAX_PROGRAM_CHARS) fail(lengthError);
    const program = source.replace(/\r\n?/g, "\n");
    if (/[\uD800-\uDFFF]/u.test(program)) fail("Der ST-Programmtext muss gültiger Unicode-Text sein.");
    // Wie die Simulator-Laufzeit Unicode-Zeichen zählen, nicht UTF-16-Codeeinheiten.
    if (program.length > MAX_PROGRAM_CHARS && Array.from(program).length > MAX_PROGRAM_CHARS) fail(lengthError);
    return program;
  }

  function snapshotProject(project) {
    const source = record(project, ["addresses", "program", "symbols"], "ST-Entwurf");
    const addressesSeen = new Set();
    const addresses = list(source.addresses, 1, 125, "Simulator-Stationsadressen", (value, i) => {
      const address = integer(value, 0, 125, `Simulator-Stationsadresse ${i + 1}`);
      if (address === 2) fail("Die Adresse 2 ist im Simulator für den Master reserviert.");
      if (addressesSeen.has(address)) fail(`Die Simulator-Stationsadresse ${address} ist mehrfach vergeben.`);
      addressesSeen.add(address);
      return address;
    });
    const program = snapshotProgram(source.program);
    const names = new Set();
    const signals = new Set();
    let nameChars = 0;
    const symbols = list(source.symbols, 1, MAX_SYMBOLS, "V2-Symbole", (value, i) => {
      const label = `V2-Symbol ${i + 1}`;
      const { name, address: inputAddress, port, bit: inputBit } = record(value, ["name", "address", "port", "bit"], label);
      const key = symbolKey(name, label);
      nameChars += name.length;
      if (nameChars > MAX_BYTES) tooLarge();
      if (stKeywords.has(key) || /^S[0-9]+$/.test(key)) fail(`${label}: Der Symbolname ist reserviert.`);
      if (names.has(key)) fail(`${label}: Der Symbolname ist mehrfach vergeben (Groß-/Kleinschreibung egal).`);
      names.add(key);
      const address = integer(inputAddress, 0, 125, `${label}: Stationsadresse`);
      if (!addressesSeen.has(address)) fail(`${label}: Die Stationsadresse fehlt in der Simulator-Adressliste.`);
      if (port !== "I" && port !== "Q") fail(`${label}: Der Port muss I oder Q sein.`);
      const bit = integer(inputBit, 0, 15, `${label}: Bit`);
      const signal = `${address}.${port}${bit}`;
      if (signals.has(signal)) fail(`${label}: Das Simulator-Signal hat bereits ein Symbol.`);
      signals.add(signal);
      return { name, address, port, bit };
    });
    return { addresses, program, symbols };
  }

  function snapshotPlan(source) {
    const api = busPlan();
    let plan;
    try {
      plan = api.validate(source);
    } catch (error) {
      // BusPlan.validate gibt bereits ausschließlich eigene feste Diagnosen aus.
      fail(`Ungültiger Busentwurf für die E/A-Zuordnung: ${error.message}`);
    }
    if (plan.version === 2) fail(FIXED_PLAN_MESSAGE);
    if (plan.types.some((type) => JSON.stringify(type) !== learningType)) {
      fail("Das virtuelle Profil lernstation-v1 unterstützt nur den exakten Lernstation-Typstand aus examples/lernstation.gsd.");
    }
    return plan;
  }

  function snapshotLinks(source, plan, project) {
    const slots = new Map(plan.stations.map((station) => [station.id,
      new Map(station.slots.map(({ position, module }) => [position, moduleChannels[module]]))]));
    const symbols = new Map(project.symbols.map((symbol) => [symbol.name.toUpperCase(), symbol]));
    const usedChannels = new Set();
    const usedSymbols = new Set();
    return list(source, 0, MAX_LINKS, "E/A-Zuordnungen", (value, i) => {
      const label = `E/A-Zuordnung ${i + 1}`;
      const fields = record(value, ["stationId", "slot", "direction", "channel", "type", "symbol"], label);
      const stationId = integer(fields.stationId, 1, 2147483647, `${label}: Stations-ID`);
      const slot = integer(fields.slot, 1, 64, `${label}: Steckplatz`);
      const { direction, type } = fields;
      if (direction !== "DI" && direction !== "DO") fail(`${label}: Die Richtung muss DI oder DO sein.`);
      if (type !== TYPE) fail(`${label}: Nur der Typ BOOL ist erlaubt.`);
      const counts = slots.get(stationId)?.get(slot);
      if (!counts) fail(`${label}: Die Station oder der bestückte Steckplatz fehlt im Busentwurf.`);
      if (counts[direction] === 0) fail(`${label}: Der Steckplatz hat keine Kanäle in Richtung ${direction}.`);
      const channel = integer(fields.channel, 0, counts[direction] - 1, `${label}: Kanal ${direction}`);
      const key = `${stationId}/${slot}/${direction}/${channel}`;
      if (usedChannels.has(key)) fail(`${label}: Der Kanal ist bereits zugeordnet.`);
      usedChannels.add(key);
      const name = symbolKey(fields.symbol, label);
      const symbol = symbols.get(name);
      if (!symbol) fail(`${label}: Das V2-Symbol fehlt im ST-Entwurf.`);
      if (symbol.port !== PORT[direction]) fail(`${label}: Richtung ${direction} benötigt ein Symbol am Port ${PORT[direction]}.`);
      if (usedSymbols.has(name)) fail(`${label}: Das V2-Symbol ist bereits zugeordnet (Groß-/Kleinschreibung egal).`);
      usedSymbols.add(name);
      return { stationId, slot, direction, channel, type, symbol: symbol.name };
    });
  }

  function snapshotMap(map) {
    try {
      const source = record(map, ["format", "version", "profile", "plan", "project", "links"], "E/A-Zuordnungsentwurf");
      if (source.format !== FORMAT) fail("Die Datei hat nicht das erwartete Format sentinel-io-map.");
      if (source.version !== VERSION) fail("Die Version der E/A-Zuordnung wird nicht unterstützt; erwartet wird Version 1.");
      if (source.profile !== PROFILE) fail("Erwartet wird das virtuelle Kanalprofil lernstation-v1.");
      const plan = snapshotPlan(source.plan);
      const project = snapshotProject(source.project);
      const links = snapshotLinks(source.links, plan, project);
      return { format: FORMAT, version: VERSION, profile: PROFILE, plan, project, links };
    } catch (error) {
      if (diagnostics.has(error)) throw error;
      fail("Die Daten des E/A-Zuordnungsentwurfs konnten nicht gelesen werden.");
    }
  }

  function boundedJson(snapshot) {
    const text = JSON.stringify(snapshot);
    if (utf8.encode(text).byteLength > MAX_BYTES) tooLarge();
    return text;
  }

  function validate(map) {
    const snapshot = snapshotMap(map);
    boundedJson(snapshot);
    return snapshot;
  }

  function create(plan, project) {
    return validate({ format: FORMAT, version: VERSION, profile: PROFILE, plan, project, links: [] });
  }

  function encode(map) {
    return boundedJson(snapshotMap(map));
  }

  function isFixedImportPlan(api, plan) {
    try {
      return Object.getOwnPropertyDescriptor(plan ?? {}, "version")?.value === 2
        && api.validate(plan).version === 2;
    } catch {
      // Ungültige Pläne wie bisher erst nach der Dateiprüfung diagnostizieren.
      return false;
    }
  }

  function decode(bytes, plan, project) {
    const api = busPlan();
    if (isFixedImportPlan(api, plan)) fail(FIXED_PLAN_MESSAGE);
    // Eine zusätzliche Ebene gegenüber dem alleinstehenden Busentwurf.
    const map = validate(api.readStrictJson(bytes, { maxBytes: MAX_BYTES, maxDepth: 7,
      subject: "E/A-Zuordnungsentwurf", file: "E/A-Zuordnungsdatei", sizeMessage: MAX_BYTES_MESSAGE }));
    const current = create(plan, project);
    // Beide Validatoren bauen Objektschlüssel in fester Reihenfolge neu auf. Listen bleiben unverändert geordnet.
    if (JSON.stringify(map.plan) !== JSON.stringify(current.plan)) {
      fail("Die Datei gehört nicht zum ausgewählten Busentwurf (anderer Planstand).");
    }
    if (JSON.stringify(map.project) !== JSON.stringify(current.project)) {
      fail("Die Datei gehört nicht zum ausgewählten ST-Entwurf (anderer ST- oder Symbolstand).");
    }
    return map;
  }

  function channels(map) {
    const { plan } = validate(map);
    const result = [];
    for (const station of plan.stations) {
      for (const slot of station.slots) {
        const counts = moduleChannels[slot.module];
        for (const direction of ["DI", "DO"]) {
          for (let channel = 0; channel < counts[direction]; channel++) {
            result.push({ stationId: station.id, slot: slot.position, direction, channel, type: TYPE });
          }
        }
      }
    }
    return result;
  }

  const api = Object.freeze({ MAX_BYTES, FIXED_PLAN_MESSAGE, create, validate, encode, decode, channels });
  if (commonJS) module.exports = api;
  if (typeof window !== "undefined") window.SentinelIOMap = api;
})();
