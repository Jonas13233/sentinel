// Offline-Dateimodell für genau ein HMI-Bild im Simulator. Kein ST-Interpreter und keine Gerätekommunikation.
(() => {
  "use strict";

  const FORMAT = "sentinel-hmi";
  const VERSION = 1;
  const MAX_BYTES = 1048576;
  const MAX_BYTES_MESSAGE = "Die HMI-Bilddatei überschreitet die Grenze von 1 MiB (1.048.576 UTF-8-Bytes).";
  const MAX_PROJECT_BYTES = 65536;
  const MAX_PROJECT_BYTES_MESSAGE = "Der eingebettete ST-Entwurf überschreitet als V2-Projektdatei die Grenze von 64 KiB (65.536 UTF-8-Bytes).";
  const types = new Set(["lamp", "display", "chart", "button", "input"]);
  const identifier = /^[A-Za-z_][A-Za-z0-9_]*$/;
  const objectSource = Function.prototype.toString.call(Object);
  const diagnostics = new WeakSet();
  const utf8 = new TextEncoder();
  const commonJS = typeof module === "object" && module?.exports;

  // V2-Symbolregeln aus io-map.js. Dort ist der Projektvalidator nicht separat exportiert.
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

  function integer(value, min, max, label) {
    if (!Number.isInteger(value) || value < min || value > max) {
      fail(`${label} muss eine Ganzzahl von ${min} bis ${max} sein.`);
    }
    return value === 0 ? 0 : value;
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

  function checkProgram(source) {
    if (typeof source !== "string") fail("ST-Programmtext mit höchstens 65.536 Zeichen erforderlich.");
    // Nur CRLF kann zwei UTF-16-Codeeinheiten auf ein UTF-8-Byte verkleinern.
    if (source.length > 2 * MAX_PROJECT_BYTES) fail(MAX_PROJECT_BYTES_MESSAGE);
    if (/[\uD800-\uDFFF]/u.test(source)) fail("Der ST-Programmtext muss gültiger Unicode-Text sein.");
  }

  function projectFields(value) {
    const source = record(value, ["addresses", "program", "symbols"], "ST-Entwurf");
    const addressesSeen = new Set();
    const addresses = list(source.addresses, 1, 125, "Simulator-Stationsadressen", (value, i) => {
      const address = integer(value, 0, 125, `Simulator-Stationsadresse ${i + 1}`);
      if (address === 2) fail("Die Adresse 2 ist im Simulator für den Master reserviert.");
      if (addressesSeen.has(address)) fail(`Die Simulator-Stationsadresse ${address} ist mehrfach vergeben.`);
      addressesSeen.add(address);
      return address;
    });
    checkProgram(source.program);
    let symbolBytes = 0;
    const names = new Set();
    const signals = new Set();
    const symbols = list(source.symbols, 1, 256, "V2-Symbole", (value, i) => {
      const label = `V2-Symbol ${i + 1}`;
      const { name, address: inputAddress, port, bit: inputBit } = record(value, ["name", "address", "port", "bit"], label);
      if (typeof name !== "string" || !identifier.test(name)) fail(`${label}: Symbolname muss ein ASCII-Bezeichner sein.`);
      // ASCII-Symbolnamen sind eine Untergrenze der Projektdateigröße.
      symbolBytes += name.length;
      if (symbolBytes > MAX_PROJECT_BYTES) fail(MAX_PROJECT_BYTES_MESSAGE);
      const key = name.toUpperCase();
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
    return { addresses, program: source.program, symbols };
  }

  function snapshotProject(value) {
    const project = projectFields(value);
    const {addresses, symbols} = project;
    const normalizedProgram = project.program.replace(/\r\n?/g, "\n");
    // project_store.py: V2 mit Einrückung 2, UTF-8 ohne ASCII-Zwang und genau einem Schluss-LF.
    const stored = JSON.stringify({ version: 2, program: normalizedProgram, addresses, symbols }, null, 2) + "\n";
    if (utf8.encode(stored).byteLength > MAX_PROJECT_BYTES) fail(MAX_PROJECT_BYTES_MESSAGE);
    // Nur für die Messung normalisieren, nicht für die Bindung im HMI-Bild.
    return project;
  }

  function snapshotDocument(value) {
    const source = record(value, ["format", "version", "project", "items"], "HMI-Bild");
    if (source.format !== FORMAT) fail("Die Datei hat nicht das erwartete Format sentinel-hmi.");
    if (source.version !== VERSION && source.version !== 2) fail("Erwartet wird HMI-Version 1 oder 2.");
    const project = snapshotProject(source.project);
    // Untergrenze der Dateigröße: mehrfache lange Symbolreferenzen vor dem Serialisieren begrenzen.
    let symbolBytes = project.symbols.reduce((sum, { name }) => sum + name.length, 0);
    const names = new Set(project.symbols.map(({ name }) => name));
    const ids = new Set();
    const cells = new Set();
    const items = list(source.items, 0, 32, "HMI-Elemente", (value, i) => {
      const title = `HMI-Element ${i + 1}`;
      const input = record(value, ["id", "type", "label", "x", "y", "point"], title);
      const id = integer(input.id, 1, 65535, `${title}: ID`);
      if (ids.has(id)) fail(`${title}: Die ID ist bereits vergeben.`);
      ids.add(id);
      const { type, label, point } = input;
      if (!types.has(type)) fail(`${title}: Erlaubt sind Lampe, Textanzeige, Diagramm und Taster.`);
      if (type === "input" && source.version !== 2) fail(`${title}: Eingangstaster benötigen HMI-Version 2.`);
      if (typeof label !== "string" || label.length === 0 || label.length > 96 || label !== label.trim()
          || /[\p{Cc}\uD800-\uDFFF]/u.test(label) || Array.from(label).length > 48) {
        fail(`${title}: Die Beschriftung muss aus 1 bis 48 Unicode-Zeichen ohne Rand-Leerraum oder Steuerzeichen bestehen.`);
      }
      const x = integer(input.x, 0, 3, `${title}: Spalte`);
      const y = integer(input.y, 0, 7, `${title}: Zeile`);
      const cell = y * 4 + x;
      if (cells.has(cell)) fail(`${title}: Die Rasterzelle ist bereits belegt.`);
      cells.add(cell);
      if (type === "button") {
        if (point !== null) fail(`${title}: Ein Taster für „Verläufe leeren“ darf kein Signal haben.`);
      } else {
        if (!names.has(point)) fail(`${title}: Das Signal muss exakt einem Symbolnamen des gespeicherten ST-Entwurfs entsprechen.`);
        if (type === "input" && !project.symbols.some(s => s.name === point && s.port === "I")) {
          fail(`${title}: Ein Eingangstaster benötigt ein I-Symbol, keinen Sollausgang.`);
        }
        symbolBytes += point.length;
        if (symbolBytes > MAX_BYTES) fail(MAX_BYTES_MESSAGE);
      }
      return { id, type, label, x, y, point };
    });
    return { format: FORMAT, version: source.version, project, items };
  }

  function boundedJson(snapshot) {
    const text = JSON.stringify(snapshot);
    if (text.length > MAX_BYTES || utf8.encode(text).byteLength > MAX_BYTES) fail(MAX_BYTES_MESSAGE);
    return text;
  }

  function checkedDocument(doc, result) {
    try {
      const snapshot = snapshotDocument(doc);
      return result(snapshot, boundedJson(snapshot));
    } catch (error) {
      if (diagnostics.has(error)) throw error;
      fail("Die Daten des HMI-Bilds konnten nicht gelesen werden.");
    }
  }

  function validate(doc) {
    return checkedDocument(doc, (snapshot) => snapshot);
  }

  function encode(doc) {
    return checkedDocument(doc, (_snapshot, text) => text);
  }

  function decode(bytes) {
    const parser = commonJS ? require("./bus-plan.js") : globalThis.window?.SentinelBusPlan;
    if (typeof parser?.readStrictJson !== "function") fail("Der lokale strenge JSON-Leser für HMI-Bilddateien ist nicht verfügbar.");
    // Tiefster Objektpfad: Bild → Projekt → Symbolliste → Symbol.
    return validate(parser.readStrictJson(bytes, { maxBytes: MAX_BYTES, maxDepth: 4,
      subject: "HMI-Bildentwurf", file: "HMI-Bilddatei", sizeMessage: MAX_BYTES_MESSAGE }));
  }

  function sameProject(a, b) {
    const emptyImage = (project) => ({ format: FORMAT, version: VERSION, project, items: [] });
    try {
      const left = encode(emptyImage(a));
      return left === JSON.stringify(snapshotDocument(emptyImage(b)));
    } catch {
      return false;
    }
  }

  // Auch die Runner-Zuordnung bindet einen unveränderten V2-Entwurf ein.
  const api = Object.freeze({ MAX_BYTES, validate, encode, decode, sameProject, snapshotProject,
    fields: Object.freeze({ record, list, integer, projectFields }) });
  if (commonJS) module.exports = api;
  if (typeof window !== "undefined") window.SentinelHMIModel = api;
})();
