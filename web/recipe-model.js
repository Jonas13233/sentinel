// Offline-Dateimodell für Sätze simulierter BOOL-Eingänge; keine Laufzeit- oder Gerätezugriffe.
(() => {
  "use strict";

  const FORMAT = "sentinel-recipes";
  const VERSION = 1;
  const MAX_BYTES = 1048576;
  const MAX_BYTES_MESSAGE = "Die Rezeptdatei überschreitet die Grenze von 1 MiB (1.048.576 UTF-8-Bytes).";
  const BAD_NAME = /[\p{Cc}\u2028\u2029\uD800-\uDFFF]/u;
  const objectSource = Function.prototype.toString.call(Object);
  const commonJS = typeof module === "object" && module?.exports;
  const diagnostics = new WeakSet();
  const utf8 = new TextEncoder();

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

  function isRecord(value) {
    if (value === null || typeof value !== "object" || Array.isArray(value)) return false;
    const prototype = Object.getPrototypeOf(value);
    if (prototype === null || prototype === Object.prototype) return true;
    const constructor = Object.getOwnPropertyDescriptor(prototype, "constructor")?.value;
    return Object.getPrototypeOf(prototype) === null && typeof constructor === "function"
      && Function.prototype.toString.call(constructor) === objectSource;
  }

  function record(value, keys, label) {
    if (!isRecord(value)) fail(`${label} muss ein Objekt sein.`);
    if (Reflect.ownKeys(value).length > keys.length) fail(`${label} enthält nicht erlaubte Felder.`);
    const fields = Object.create(null);
    for (const key of keys) fields[key] = ownData(value, key, `${label}: Feld ${key}`);
    return fields;
  }

  function list(value, min, max, label, copyItem) {
    if (!Array.isArray(value)) fail(`${label} muss eine Liste sein.`);
    const length = Object.getOwnPropertyDescriptor(value, "length")?.value;
    if (!Number.isInteger(length) || length < min || length > max) {
      fail(min === max ? `${label} muss genau ${min} Einträge enthalten.`
        : `${label} muss ${min} bis ${max} Einträge enthalten.`);
    }
    if (Reflect.ownKeys(value).length !== length + 1) {
      fail(`${label} darf keine fehlenden Einträge oder Zusatzfelder enthalten.`);
    }
    const result = [];
    for (let i = 0; i < length; i++) result.push(copyItem(ownData(value, i, `${label}: Eintrag ${i + 1}`), i));
    return result;
  }

  function snapshotProject(value) {
    const hmi = commonJS ? require("./hmi-model.js") : globalThis.window?.SentinelHMIModel;
    if (typeof hmi?.validate !== "function") fail("Das lokale V2-Projektmodell für Rezepte ist nicht verfügbar.");
    // Der leere HMI-Rahmen nutzt dieselben V2-Regeln, Größenmessung und exakte Bindung.
    let project;
    try {
      ({ project } = hmi.validate({ format: "sentinel-hmi", version: 1, project: value, items: [] }));
    } catch (error) {
      fail(`Ungültige Rezeptbindung: ${error.message}`);
    }
    if (!project.symbols.some(({ port }) => port === "I")) {
      fail("Der eingebettete ST-Entwurf muss mindestens ein Eingangssymbol (I) enthalten.");
    }
    return project;
  }

  function snapshotDocument(value) {
    const source = record(value, ["format", "version", "project", "recipes"], "Rezeptentwurf");
    if (source.format !== FORMAT) fail("Die Datei hat nicht das erwartete Format sentinel-recipes.");
    if (source.version !== VERSION) fail("Die Rezeptversion wird nicht unterstützt; erwartet wird Version 1.");
    const project = snapshotProject(source.project);
    const inputs = project.symbols.filter(({ port }) => port === "I");
    const names = new Set();
    // Untergrenze der Dateigröße, bevor wiederholte Symbolnamen serialisiert werden.
    let symbolBytes = project.symbols.reduce((sum, { name }) => sum + name.length, 0);
    const recipes = list(source.recipes, 1, 32, "Rezeptliste", (entry, i) => {
      const label = `Rezept ${i + 1}`;
      const recipe = record(entry, ["name", "values"], label);
      const { name } = recipe;
      if (typeof name !== "string" || name.length === 0 || name.length > 96 || name !== name.trim()
          || BAD_NAME.test(name) || Array.from(name).length > 48) {
        fail(`${label}: Der Name muss aus 1 bis 48 Unicode-Zeichen ohne Rand-Leerraum, Steuerzeichen oder Zeilenwechsel bestehen.`);
      }
      const key = name.toLowerCase().toUpperCase();
      if (names.has(key)) fail(`${label}: Der Rezeptname ist mehrfach vergeben (Groß-/Kleinschreibung egal).`);
      names.add(key);
      const values = list(recipe.values, inputs.length, inputs.length, `${label}: Eingangswerte`, (entry, j) => {
        const field = `${label}, Eingangswert ${j + 1}`;
        const { name, value } = record(entry, ["name", "value"], field);
        if (name !== inputs[j].name) {
          fail(`${field}: Der Name muss dem Eingangssymbol an dieser Position im ST-Entwurf exakt entsprechen.`);
        }
        if (typeof value !== "boolean") fail(`${field}: Der Wert muss true oder false (BOOL) sein.`);
        symbolBytes += name.length;
        if (symbolBytes > MAX_BYTES) fail(MAX_BYTES_MESSAGE);
        return { name, value };
      });
      return { name, values };
    });
    return { format: FORMAT, version: VERSION, project, recipes };
  }

  function checkedDocument(doc, result) {
    try {
      const snapshot = snapshotDocument(doc);
      const text = JSON.stringify(snapshot);
      if (text.length > MAX_BYTES || utf8.encode(text).byteLength > MAX_BYTES) fail(MAX_BYTES_MESSAGE);
      return result(snapshot, text);
    } catch (error) {
      if (diagnostics.has(error)) throw error;
      fail("Die Daten des Rezeptentwurfs konnten nicht gelesen werden.");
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
    if (typeof parser?.readStrictJson !== "function") fail("Der lokale strenge JSON-Leser für Rezeptdateien ist nicht verfügbar.");
    // Tiefster Objektpfad: Entwurf → Rezeptliste → Rezept → Werteliste → Eingangswert.
    return validate(parser.readStrictJson(bytes, { maxBytes: MAX_BYTES, maxDepth: 5,
      subject: "Rezeptentwurf", file: "Rezeptdatei", sizeMessage: MAX_BYTES_MESSAGE }));
  }

  function sameProject(a, b) {
    try {
      return JSON.stringify(snapshotProject(a)) === JSON.stringify(snapshotProject(b));
    } catch {
      return false;
    }
  }

  const api = Object.freeze({ MAX_BYTES, validate, encode, decode, sameProject });
  if (commonJS) module.exports = api;
  if (typeof window !== "undefined") window.SentinelRecipeModel = api;
})();
