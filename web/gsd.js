// Lokaler Katalogparser für klassische PROFIBUS-DP-Slave-GSD (Revision 0–5).
// Kein vollständiger Standardparser und keine Geräte-, Hersteller- oder Busfreigabe.
// Akzeptiert ausschließlich die unten typisierten Kopfdaten, statische Geräteparameter
// und einfache Module mit unveränderten Konfigurationsbytes. Zusatzfelder werden nur
// geprüft, nicht exportiert. Max_Module zählt Plätze, nicht Definitionen; deklarierte
// Grenzen werden nicht aus den Bytes abgeleitet. Konfigurationsbytes werden nicht
// in E/A-Kanäle übersetzt oder auf eine betriebsfähige Kombination geprüft.
// Ein UTF-8-BOM verlangt UTF-8; ohne BOM ist Windows-1252 der Text-Fallback.
// Grenzen des Imports: 256 KiB, 4096 Zeichen pro physischer und 8192 Zeichen pro
// logischer Zeile, 256 Teile pro Fortsetzung, 256 Moduldefinitionen, 244 Bytes pro Liste.
// Fehlerzeilen sind physisch und 1-basiert; fehlende Pflichtfelder sind Dateifehler.
(() => {
  "use strict";

  const MAX_BYTES = 262144;
  const MAX_LINE = 4096;
  const MAX_STATEMENT = 8192;
  const MAX_PARTS = 256;
  const MAX_MODULES = 256;
  const MAX_LIST = 244;
  const UINT16 = 65535;
  const CONTROL = /[\x00-\x08\x0B\x0C\x0E-\x1F\x7F-\x9F\u2028\u2029\p{Cf}]/u;
  const FIELD = /^([a-z0-9_][a-z0-9_.]*)(?:[ \t]*\(([0-9]+)\))?[ \t]*=[ \t]*(.*)$/i;
  const MODULE_VALUE = /^("[^"]*")[ \t]+(.+)$/;
  const UNSIGNED = /^(?:[0-9]+|0x[0-9a-f]+)$/i;
  const CONTINUED_BYTES = /^(?:(?:[0-9]+|0x[0-9a-f]+)[ \t]*,[ \t]*)+$/i;
  const CP1252 = "\u20AC\u0081\u201A\u0192\u201E\u2026\u2020\u2021\u02C6\u2030\u0160\u2039\u0152\u008D\u017D\u008F"
    + "\u0090\u2018\u2019\u201C\u201D\u2022\u2013\u2014\u02DC\u2122\u0161\u203A\u0153\u009D\u017E\u0178";

  function fail(code, line, message) {
    throw Object.assign(new Error(message), { code, line });
  }

  function decode(bytes) {
    if (!ArrayBuffer.isView(bytes) || Object.prototype.toString.call(bytes) !== "[object Uint8Array]") {
      fail("invalid", null, "Es wurden keine Dateibytes (Uint8Array) übergeben.");
    }
    if (bytes.byteLength > MAX_BYTES) fail("unsupported", null, `Die Datei überschreitet ${MAX_BYTES} Bytes.`);
    if ((bytes[0] === 0xff && bytes[1] === 0xfe) || (bytes[0] === 0xfe && bytes[1] === 0xff)) {
      fail("unsupported", null, "UTF-16 wird nicht unterstützt; erwartet wird klassische GSD in UTF-8 oder Windows-1252 (kein GSDML).");
    }
    const bom = bytes[0] === 0xef && bytes[1] === 0xbb && bytes[2] === 0xbf;
    try {
      return new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(bom ? bytes.subarray(3) : bytes);
    } catch (error) {
      if (!(error instanceof TypeError)) throw error;
      if (bom) fail("invalid", null, "Nach dem UTF-8-BOM folgen ungültige UTF-8-Bytes.");
    }
    // Explizite Abbildung für identische Ergebnisse in Browser und CommonJS.
    // Nicht belegte Windows-1252-Bytes bleiben Steuerzeichen und werden abgelehnt.
    const chunks = [];
    for (let i = 0; i < bytes.length; i += 4096) {
      chunks.push(String.fromCharCode(...bytes.subarray(i, i + 4096)));
    }
    return chunks.join("").replace(/[\x80-\x9F]/g, (char) => CP1252[char.charCodeAt(0) - 0x80]);
  }

  function trim(text) {
    let start = 0;
    let end = text.length;
    while (text[start] === " " || text[start] === "\t") start++;
    while (end > start && (text[end - 1] === " " || text[end - 1] === "\t")) end--;
    return text.slice(start, end);
  }

  function stripComment(text, line) {
    let inString = false;
    for (let i = 0; i < text.length; i++) {
      if (text[i] === '"') inString = !inString;
      if (text[i] === ";" && !inString) return trim(text.slice(0, i));
    }
    if (inString) fail("invalid", line, "Ein doppelt zitierter Text ist nicht geschlossen.");
    return trim(text);
  }

  function continuedBytes(part, firstPart) {
    if (!firstPart) return CONTINUED_BYTES.test(part);
    const field = FIELD.exec(part);
    if (!field || field[2] !== undefined) return false;
    switch (field[1].toLowerCase()) {
      case "user_prm_data": return CONTINUED_BYTES.test(field[3]);
      case "module": {
        const def = MODULE_VALUE.exec(field[3]);
        return !!def && CONTINUED_BYTES.test(def[2]);
      }
      default: return false;
    }
  }

  function* statements(text) {
    const lines = text.split(/\r\n|\n|\r/);
    let joined = "";
    let parts = [];
    let first = true;
    for (let i = 0; i < lines.length; i++) {
      const line = i + 1;
      const raw = lines[i];
      if (CONTROL.test(raw)) fail("invalid", line, "Die Datei enthält Steuer- oder Binärzeichen.");
      if (raw.length > MAX_LINE) fail("unsupported", line, `Die physische Zeile überschreitet ${MAX_LINE} Zeichen.`);
      if (first && /^[ \t]*</.test(raw)) {
        fail("unsupported", line, "XML/GSDML wird nicht unterstützt; erwartet wird klassische PROFIBUS-DP-GSD.");
      }
      let part = stripComment(raw, line);
      if (!part) continue;
      first = false;
      const continues = part.endsWith("\\");
      if (continues) {
        part = trim(part.slice(0, -1));
        if (!continuedBytes(part, parts.length === 0)) {
          fail("invalid", line, "Eine Fortsetzung ist nur nach einem Komma in einer begonnenen Byteliste erlaubt.");
        }
      }
      if (parts.length) joined += " ";
      parts.push({ offset: joined.length, line });
      joined += part;
      if (parts.length > MAX_PARTS || joined.length > MAX_STATEMENT) {
        fail("unsupported", line, "Die fortgesetzte Zeile überschreitet die Importgrenze.");
      }
      if (!continues) {
        yield { text: joined, line: parts[0].line, parts };
        joined = "";
        parts = [];
      }
    }
    if (parts.length) fail("invalid", parts[parts.length - 1].line, "Die Fortsetzung endet ohne weitere Zeile.");
  }

  function lineAt(parts, offset) {
    for (let i = parts.length - 1; i > 0; i--) {
      if (offset >= parts[i].offset) return parts[i].line;
    }
    return parts[0].line;
  }

  function unsigned(text, line, label, min, max) {
    if (!UNSIGNED.test(text)) {
      fail("invalid", line, `${label} erwartet eine nichtnegative Dezimal- oder Hexzahl (0x…).`);
    }
    const value = Number(text);
    if (value < min || value > max) fail("invalid", line, `${label} muss zwischen ${min} und ${max} liegen.`);
    return value;
  }

  function quoted(text, line, label) {
    const match = /^"([^"]*)"$/.exec(text);
    if (!match || !match[1].trim() || match[1].includes("\t")) {
      fail("invalid", line, `${label} erwartet einen nichtleeren, doppelt zitierten Text ohne Tabulatoren.`);
    }
    return match[1];
  }

  function byteList(text, stmt, label) {
    let offset = stmt.text.length - text.length;
    const values = [];
    for (const token of text.split(",")) {
      const pad = /^[ \t]*/.exec(token)[0].length;
      const line = lineAt(stmt.parts, offset + pad);
      const byte = unsigned(trim(token), line, `${label}: Byte ${values.length + 1}`, 0, 255);
      if (values.length >= MAX_LIST) fail("unsupported", line, `${label} überschreitet die Importgrenze von ${MAX_LIST} Bytes.`);
      values.push(byte);
      offset += token.length + 1;
    }
    return values;
  }

  const number = (min, max) => (value, { line }, key) => unsigned(value, line, key, min, max);
  const flag = number(0, 1);
  const word = number(0, UINT16);
  const string = (value, { line }, key) => quoted(value, line, key);
  const onlyZero = (message) => (value, { line }, key) => {
    if (unsigned(value, line, key, 0, 255) !== 0) fail("unsupported", line, message);
    return 0;
  };
  const fields = new Map([
    ["gsd_revision", (value, { line }, key) => {
      const revision = unsigned(value, line, key, 0, Infinity);
      if (revision > 5) fail("unsupported", line, "GSD_Revision größer als 5 wird nicht unterstützt.");
      return revision;
    }],
    ["vendor_name", string], ["model_name", string], ["ident_number", number(1, 65534)],
    ["protocol_ident", onlyZero("Nur PROFIBUS DP mit Protocol_Ident = 0 wird unterstützt.")],
    ["station_type", onlyZero("Nur DP-Slaves mit Station_Type = 0 werden unterstützt.")],
    ["modular_station", flag], ["max_module", word],
    ["max_input_len", word], ["max_output_len", word], ["max_data_len", word],
    ["user_prm_data_len", word], ["user_prm_data", byteList], ["max_user_prm_data_len", word],
    // Dokumentationsfelder und Fähigkeitsangaben; ohne Wirkung im Katalog.
    ["revision", string], ["hardware_release", string], ["software_release", string],
    ["implementation_type", string], ["revision_number", number(0, 255)],
    ["max_diag_data_len", number(0, MAX_LIST)], ["min_slave_intervall", word],
    ["fms_supp", onlyZero("FMS (FMS_supp ungleich 0) gehört nicht zum unterstützten DP-Teilumfang.")],
    ["freeze_mode_supp", flag], ["sync_mode_supp", flag], ["auto_baud_supp", flag], ["set_slave_add_supp", flag],
  ]);
  for (const baud of ["9.6", "19.2", "45.45", "93.75", "187.5", "500", "1.5m", "3m", "6m", "12m"]) {
    fields.set(`${baud}_supp`, flag);
    fields.set(`maxtsdr_${baud}`, word);
  }
  const required = ["GSD_Revision", "Vendor_Name", "Model_Name", "Ident_Number", "Protocol_Ident", "Station_Type", "Modular_Station"];

  function parse(bytes) {
    const seen = new Map();
    const modules = [];
    let marker = false;
    let open = null;
    for (const stmt of statements(decode(bytes))) {
      const { text, line } = stmt;
      if (!marker) {
        if (!/^#profibus_dp$/i.test(text)) fail("invalid", line, "Als erste Inhaltszeile wird #Profibus_DP erwartet.");
        marker = true;
        continue;
      }
      if (/^#profibus_dp$/i.test(text)) fail("invalid", line, "Der Marker #Profibus_DP ist mehrfach angegeben.");
      if (/^endmodule$/i.test(text)) {
        if (!open) fail("invalid", line, "EndModule ohne geöffneten Modulblock.");
        modules.push(open.module);
        open = null;
        continue;
      }
      if (/^(?:endprmtext|endextuserprmdata)$/i.test(text)) {
        fail("unsupported", line, "Erweiterte Parametrierblöcke werden nicht unterstützt.");
      }
      if (open && /^[0-9]+$/.test(text)) {
        fail("unsupported", line, "Numerische Modulreferenzen werden nicht unterstützt.");
      }
      const field = FIELD.exec(text);
      if (!field || !field[3]) fail("invalid", line, "Erwartet wird eine Feldzuweisung mit Wert oder EndModule.");
      const [, label, index, value] = field;
      const key = label.toLowerCase();
      if (key === "endmodule") fail("invalid", line, "EndModule darf keinen Wert haben.");
      if (key === "module") {
        if (open) fail("invalid", line, "Vor dem nächsten Module fehlt EndModule.");
        if (index !== undefined) fail("invalid", line, "Module darf keinen Feldindex tragen.");
        if (modules.length >= MAX_MODULES) fail("unsupported", line, `Es sind höchstens ${MAX_MODULES} Moduldefinitionen erlaubt.`);
        const def = MODULE_VALUE.exec(value);
        if (!def) fail("invalid", line, "Module erwartet einen doppelt zitierten Namen und mindestens ein Konfigurationsbyte.");
        const name = quoted(def[1], line, "Modulname");
        open = { line, module: { name, config: byteList(def[2], stmt, "Modulkonfiguration") } };
        continue;
      }
      const read = fields.get(key);
      if (open) {
        if (read) fail("invalid", line, `Kopffeld ${label} ist innerhalb eines Modulblocks nicht erlaubt.`);
        fail("unsupported", line, `Modul-Unterfeld ${label} wird nicht unterstützt; erlaubt sind nur einfache Modulblöcke.`);
      }
      if (!read) {
        if (/^(?:ext_?user_?prm_?data|prmtext)/i.test(key)) {
          fail("unsupported", line, `Erweiterte Parametrierung (${label}) wird nicht unterstützt.`);
        }
        fail("unsupported", line, `Das Feld ${label} gehört nicht zum unterstützten GSD-Teilumfang.`);
      }
      if (index !== undefined) fail("invalid", line, `${label} darf keinen Feldindex tragen.`);
      if (seen.has(key)) fail("invalid", line, `${label} ist bereits in Zeile ${seen.get(key).line} angegeben.`);
      seen.set(key, { value: read(value, stmt, label), line });
    }
    if (open) fail("invalid", open.line, "Der Modulblock wurde nicht mit EndModule geschlossen.");
    if (!marker) fail("invalid", null, "Der Dateimarker #Profibus_DP fehlt.");
    const missing = required.filter((key) => !seen.has(key.toLowerCase()));
    if (missing.length) fail("invalid", null, `Pflichtfelder fehlen: ${missing.join(", ")}.`);
    if (!modules.length) fail("invalid", null, "Mindestens ein Modulblock mit Konfigurationsbytes ist erforderlich.");

    const get = (key) => seen.get(key)?.value ?? null;
    const modular = get("modular_station") === 1;
    const maxModules = get("max_module");
    if (modular && !maxModules) {
      fail("invalid", seen.get("max_module")?.line ?? null, "Bei Modular_Station = 1 muss Max_Module die Anzahl verfügbarer Plätze (> 0) angeben.");
    }
    const userPrmData = get("user_prm_data") ?? [];
    const prmLen = get("user_prm_data_len");
    const maxPrmLen = get("max_user_prm_data_len");
    // Erst die tatsächlich vorhandene Liste prüfen, nicht allein anhand der Längenangabe klassifizieren.
    if (prmLen > MAX_LIST) {
      fail("invalid", seen.get("user_prm_data_len").line, `User_Prm_Data_Len darf höchstens ${MAX_LIST} sein.`);
    }
    if (userPrmData.length !== (prmLen ?? 0)) {
      const line = (seen.get("user_prm_data") ?? seen.get("user_prm_data_len")).line;
      const message = prmLen === null ? "Zu User_Prm_Data fehlt User_Prm_Data_Len."
        : `User_Prm_Data enthält ${userPrmData.length} Bytes; User_Prm_Data_Len gibt ${prmLen} an.`;
      fail("invalid", line, message);
    }
    if (maxPrmLen !== null && userPrmData.length > maxPrmLen) {
      fail("invalid", seen.get("max_user_prm_data_len").line, `Die Parameterdaten überschreiten Max_User_Prm_Data_Len (${maxPrmLen} Bytes).`);
    }

    return {
      name: get("model_name"), vendor: get("vendor_name"), ident: get("ident_number"), revision: get("gsd_revision"),
      modular, modules, userPrmData, maxUserPrmDataLen: maxPrmLen, maxModules, maxInputLen: get("max_input_len"),
      maxOutputLen: get("max_output_len"), maxDataLen: get("max_data_len"),
    };
  }

  const api = Object.freeze({ parse, MAX_BYTES });
  if (typeof module === "object" && module?.exports) module.exports = api;
  if (typeof window !== "undefined") window.SentinelGSD = api;
})();
