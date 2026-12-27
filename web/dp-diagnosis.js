// Passive Auswertung des SENTINEL-Aufzeichnungsprofils, keine Buskommunikation.
// Die MAP-Tabelle beschreibt nur die Referenzkonvention der Aufnahme, nicht die Geräteauslegung.
(() => {
  "use strict";

  const MAX_BYTES = 262144;
  const MAX_FRAMES = 256;
  const MAX_MS = 86400000;
  const MAX_ADDRESS = 125;
  const NO_MASTER = 255;
  const MAX_RX_BYTES = 244;
  const MAX_FAULTS = 16384;
  const BYTE_STEP = 4096;
  const HEADER = "SENTINEL-DP-DIAG 1";
  const commonJS = typeof module === "object" && module?.exports;
  const typedArray = Object.getPrototypeOf(Uint8Array.prototype);
  const arrayKind = Object.getOwnPropertyDescriptor(typedArray, Symbol.toStringTag).get;
  const byteLength = Object.getOwnPropertyDescriptor(typedArray, "byteLength").get;
  const byteOffset = Object.getOwnPropertyDescriptor(typedArray, "byteOffset").get;
  const buffer = Object.getOwnPropertyDescriptor(typedArray, "buffer").get;
  const hex = (value, width) => `0x${value.toString(16).toUpperCase().padStart(width, "0")}`;
  const statusText = (values) => values.map((value) => hex(value, 2)).join(" ");
  const masterText = (value) => value === NO_MASTER ? "nicht zugeordnet (0xFF)" : String(value);
  const TIMEOUT = "Antwortausfall (Timeout) aufgezeichnet: keine Antwort in dieser Runde; kein Nachweis physischer Abwesenheit.";
  const INVALID = "Ungültige oder mehrdeutige Antwort aufgezeichnet; keine Identitätsaussage.";

  function fail(line, message) {
    throw Object.assign(new Error(message), { line });
  }

  function* utf8ErrorLine(bytes, decoder) {
    // Nur im Fehlerfall einzelne physische Zeilen prüfen. Ein gültiges UTF-8-Zeichen
    // kann sich nicht über ein ASCII-Zeilenende erstrecken.
    const length = bytes.length;
    let line = 1;
    let nextPause = BYTE_STEP;
    for (let start = 0, end = 0, nonAscii = false; end <= length; end++) {
      if (end >= nextPause) {
        yield 4;
        nextPause += BYTE_STEP;
      }
      const byte = bytes[end];
      if (end === length || byte === 10 || byte === 13) {
        if (nonAscii) {
          yield 1;
          try {
            decoder.decode(bytes.subarray(start, end));
          } catch {
            return line;
          }
        }
        if (byte === 13 && bytes[end + 1] === 10) end++;
        start = end + 1;
        nonAscii = false;
        line++;
      } else if (byte >= 128) {
        nonAscii = true;
      }
    }
    return null;
  }

  function* decodeText(bytes) {
    if (arrayKind.call(bytes) !== "Uint8Array") {
      fail(null, "Zur Diagnoseauswertung werden Dateibytes (Uint8Array) benötigt.");
    }
    const length = byteLength.call(bytes);
    if (length > MAX_BYTES) fail(null, `Die Diagnoseaufzeichnung überschreitet ${MAX_BYTES} UTF-8-Bytes.`);
    let view;
    try {
      view = new Uint8Array(buffer.call(bytes), byteOffset.call(bytes), length);
    } catch {
      fail(null, "Die Dateibytes sind nicht mehr verfügbar.");
    }
    const decoder = new TextDecoder("utf-8", { fatal: true }); // Ein führendes BOM wird entfernt.
    const parts = [];
    try {
      for (let start = 0; start < length; start += BYTE_STEP) {
        parts.push(decoder.decode(view.subarray(start, start + BYTE_STEP), { stream: true }));
        yield 4;
      }
      parts.push(decoder.decode());
      return parts.join("");
    } catch {
      const line = yield* utf8ErrorLine(view, new TextDecoder("utf-8", { fatal: true }));
      fail(line, "Die Diagnoseaufzeichnung enthält ungültiges UTF-8.");
    }
  }

  function trimHorizontal(text) {
    let start = 0;
    let end = text.length;
    while (text[start] === " " || text[start] === "\t") start++;
    while (end > start && (text[end - 1] === " " || text[end - 1] === "\t")) end--;
    return text.slice(start, end);
  }

  function integer(token, line, label, min, max) {
    const value = Number(token);
    if (!/^[0-9]+$/.test(token) || value < min || value > max) {
      fail(line, `${label} muss eine Dezimalzahl von ${min} bis ${max} sein.`);
    }
    return value;
  }

  function readMapping(fields, line, mappings) {
    if (fields.length !== 5) fail(line, "Erwartet wird MAP <Adresse> <Identnummer> <Referenz> <Steckplatz> <Modulindex>.");
    const address = integer(fields[0], line, "MAP-Adresse", 0, MAX_ADDRESS);
    const ident = Number.parseInt(fields[1], 16);
    if (!/^[0-9a-fA-F]{4}$/.test(fields[1]) || ident < 1 || ident > 65534) {
      fail(line, "MAP-Identnummer muss aus vier Hexziffern von 0001 bis FFFE bestehen.");
    }
    const ref = integer(fields[2], line, "MAP-Referenz", 0, 63);
    const slot = integer(fields[3], line, "MAP-Steckplatz", 1, 64);
    const moduleIndex = integer(fields[4], line, "MAP-Modulindex", 0, 255);
    if (!mappings.has(address)) mappings.set(address, { ident, refs: new Map(), slots: new Set() });
    const entry = mappings.get(address);
    if (entry.ident !== ident) fail(line, `MAP enthält verschiedene Identnummern für Adresse ${address}.`);
    if (entry.refs.has(ref) || entry.slots.has(slot)) {
      fail(line, `MAP enthält eine doppelte Referenz oder einen doppelten Steckplatz für Adresse ${address}.`);
    }
    entry.refs.set(ref, { slot, moduleIndex });
    entry.slots.add(slot);
  }

  function readObservation(kind, fields, line) {
    if (kind === "TIMEOUT" || kind === "INVALID") {
      if (fields.length) fail(line, `${kind} erlaubt nach der Kennung keine weiteren Felder.`);
      return { kind: kind.toLowerCase(), line };
    }
    if (kind !== "RX") fail(line, "Erwartet wird eine Beobachtung mit RX, TIMEOUT oder INVALID.");
    if (fields.length < 6 || fields.length > MAX_RX_BYTES) {
      fail(line, `RX erwartet 6 bis ${MAX_RX_BYTES} Hexbytefelder (Slave_Diag-Nutzbytes ohne FDL).`);
    }
    const bytes = fields.map((token, index) => {
      if (!/^[0-9a-fA-F]{2}$/.test(token)) fail(line, `RX-Byte ${index + 1} muss aus genau zwei Hexziffern bestehen.`);
      return Number.parseInt(token, 16);
    });
    return { kind: "rx", bytes, line };
  }

  function checkRound(frame) {
    if (frame && frame.observations.size === 0) fail(frame.line, "Ein AT-Zeitpunkt braucht mindestens eine Beobachtung.");
  }

  function* readRecording(recordingText) {
    const mappings = new Map();
    const frames = [];
    const endings = /\r\n|\n|\r/g;
    let headerLine = null;
    let frame = null;
    let line = 0;
    for (let start = 0; start <= recordingText.length;) {
      line++;
      const ending = endings.exec(recordingText);
      const end = ending?.index ?? recordingText.length;
      const text = trimHorizontal(recordingText.slice(start, end));
      start = ending ? endings.lastIndex : end + 1;
      yield 1; // Auch Leerzeilen und Kommentare kosten Arbeit im Parsing-Paket.
      if (!text || text.startsWith(";")) continue;
      if (headerLine === null) {
        if (text !== HEADER) fail(line, `Erste Inhaltszeile muss „${HEADER}“ lauten.`);
        headerLine = line;
        continue;
      }
      // Ein weiteres Feld als für eine maximale RX-Zeile zulässig genügt zum Ablehnen.
      const [tag, ...fields] = text.split(/[ \t]+/, MAX_RX_BYTES + 3);
      if (tag === "MAP") {
        if (frame) fail(line, "MAP ist nur vor dem ersten AT-Zeitpunkt erlaubt.");
        readMapping(fields, line, mappings);
      } else if (tag === "AT") {
        checkRound(frame);
        if (fields.length !== 1) fail(line, "Erwartet wird AT <Millisekunden>.");
        if (frames.length >= MAX_FRAMES) fail(line, `Höchstens ${MAX_FRAMES} AT-Zeitpunkte sind erlaubt.`);
        const ms = integer(fields[0], line, "AT-Zeitpunkt in Millisekunden", 0, MAX_MS);
        if (frame && ms <= frame.ms) fail(line, "AT-Zeitpunkte müssen streng aufsteigend sein.");
        frame = { ms, line, observations: new Map() };
        frames.push(frame);
      } else {
        if (!frame) fail(line, "Vor einer Beobachtung muss ein AT-Zeitpunkt stehen.");
        const address = integer(tag, line, "Beobachtete Adresse", 0, MAX_ADDRESS);
        if (frame.observations.has(address)) fail(line, `Adresse ${address} ist in dieser AT-Runde doppelt aufgezeichnet.`);
        // 0..125 und nur eine Beobachtung pro Adresse begrenzen jede Runde auf 126 Beobachtungen.
        frame.observations.set(address, readObservation(fields[0], fields.slice(1), line));
      }
    }
    if (headerLine === null) fail(line, `Der Dateikopf „${HEADER}“ fehlt.`);
    if (!frame) fail(headerLine, "Die Diagnoseaufzeichnung enthält keinen AT-Zeitpunkt.");
    checkRound(frame);
    return { frames, mappings };
  }

  function checkedPlan(plan) {
    const api = commonJS ? require("./bus-plan.js") : window.SentinelBusPlan;
    if (typeof api?.validate !== "function") fail(null, "Das lokale Busentwurfsmodell ist nicht verfügbar.");
    try {
      return api.validate(plan);
    } catch {
      fail(null, "Für die Diagnoseauswertung wird ein gültiger Busentwurf benötigt.");
    }
  }

  function* matchMappings(mappings, stations, types) {
    const result = new Map();
    for (const [address, mapping] of mappings) {
      const station = stations.get(address);
      if (station?.ident !== mapping.ident) continue;
      const modules = types.get(station.ident).modules;
      const slots = new Map(station.slots.map((entry) => [entry.position, entry]));
      const matching = new Map();
      for (const [ref, { slot, moduleIndex }] of mapping.refs) {
        const entry = slots.get(slot);
        if (entry?.ident === mapping.ident && entry.module === moduleIndex) {
          matching.set(ref, { slot, moduleName: modules[moduleIndex].name });
        }
        yield 1;
      }
      result.set(address, matching);
    }
    return result;
  }

  function statusNotes([status1, status2, status3], extended = false) {
    const notes = [];
    if (status1 & 0x02) notes.push("Gerätestörung: Station nicht bereit.");
    if (status1 & 0x04) notes.push("Gerätestörung: Konfigurationsfehler.");
    if (status1 & 0x10) notes.push("Angeforderte Funktion nicht unterstützt.");
    if (status1 & 0x40) notes.push("Gerätestörung: Parametrierfehler.");
    if (status1 & 0x80) notes.push("Master-Sperre im Stationsstatus gemeldet.");
    if (status1 & 0x21) notes.push(`Stationsstatus 1: nicht ausgewertete Bits ${hex(status1 & 0x21, 2)}.`);

    if (status2 & 0x01) notes.push("Station fordert Parametrierung an.");
    if (status2 & 0x02) notes.push("Statische Diagnose gemeldet.");
    if (!(status2 & 0x04)) notes.push("Stationsstatus 2: erwartetes Bit 2 ist nicht gesetzt.");
    if (status2 & 0x08) notes.push("Watchdog-Bit im Stationsstatus gesetzt.");
    if (status2 & 0xf0) notes.push(`Stationsstatus 2: nicht ausgewertete Bits ${hex(status2 & 0xf0, 2)}.`);

    if (status3 & 0x80) notes.push("Diagnoseüberlauf gemeldet; Diagnosen können fehlen.");
    if (status3 & 0x7f) notes.push(`Stationsstatus 3: nicht ausgewertete Bits ${hex(status3 & 0x7f, 2)}.`);

    if (status1 & 0x08) {
      notes.push(extended ? "Erweiterte Diagnose aufgezeichnet."
        : "ExtDiag-Bit gesetzt, aber keine erweiterten Diagnosedaten aufgezeichnet.");
    } else if (extended) {
      notes.push("Erweiterte Diagnosedaten aufgezeichnet, obwohl das ExtDiag-Bit nicht gesetzt ist.");
    }
    return notes;
  }

  const DIRECTIONS = ["herstellerspezifisch", "Eingang", "Ausgang", "kombiniert"];

  function* decodeBlocks(bytes, line, mapping, notes, faults, faultBudget) {
    let deviceBlocks = 0;
    let emptyBitmaps = 0;
    let hasRawRef = false;
    let hasUnresolvedChannel = false;
    function fault(ref, channelField = null, direction = null, resolution = null, error = null) {
      if (faultBudget.remaining === 0) fail(line, `Die Diagnoseaufzeichnung überschreitet ${MAX_FAULTS} Einzelmeldungen.`);
      faultBudget.remaining--;
      const match = mapping?.get(ref);
      if (!match) hasRawRef = true;
      faults.push({ ref, slot: match?.slot ?? null, moduleName: match?.moduleName ?? null,
        channel: resolution === 0 ? null : channelField, rawChannel: resolution === 0 ? channelField : null,
        direction, resolution, error });
    }
    for (let i = 6; i < bytes.length;) {
      const header = bytes[i];
      const kind = header >> 6;
      const low = header & 0x3f;
      if (kind === 3) fail(line, `Diagnoseblock ab RX-Byte ${i + 1}: Kennung 11 wird nicht unterstützt.`);
      const length = kind === 2 ? 3 : low;
      if (length < (kind === 1 ? 2 : 1)) fail(line, `Diagnoseblock ab RX-Byte ${i + 1}: ungültige Länge.`);
      if (i + length > bytes.length) fail(line, `Diagnoseblock ab RX-Byte ${i + 1} ist abgeschnitten.`);
      if (kind === 0) {
        deviceBlocks++;
      } else if (kind === 1) {
        const before = faults.length;
        for (let j = 1; j < length; j++) {
          for (let bit = 0; bit < 8; bit++) {
            if (bytes[i + j] & (1 << bit)) fault((j - 1) * 8 + bit);
          }
          yield 1;
        }
        if (faults.length === before) emptyBitmaps++;
      } else {
        const resolution = bytes[i + 2] >> 5;
        // Der Code 0 lässt in diesem Profil keinen einzelnen Kanal sicher erkennen.
        if (resolution === 0) hasUnresolvedChannel = true;
        fault(low, bytes[i + 1] & 0x3f, DIRECTIONS[bytes[i + 1] >> 6], resolution, bytes[i + 2] & 0x1f);
      }
      i += length;
      yield 1;
    }
    if (deviceBlocks) {
      notes.push(`Gerätebezogene Diagnose nicht aufgelöst (${deviceBlocks} ${deviceBlocks === 1 ? "Block" : "Blöcke"}); nur Stationshinweis.`);
    }
    if (emptyBitmaps) notes.push("Kennungsbezogene Diagnose ohne gesetzte Referenz aufgezeichnet.");
    if (hasRawRef) notes.push("Mindestens eine Diagnosereferenz ist nicht sicher einem Steckplatz zugeordnet; nur Rohreferenz.");
    if (hasUnresolvedChannel) notes.push("Auflösungscode 0: kein einzelner Kanal sicher ableitbar.");
  }

  function* evaluateRow(address, observation, station, types, master, mapping, faultBudget, profile) {
    const row = { address, kind: observation?.kind ?? "unseen", expected: station?.ident ?? null,
      ident: null, master: null, status: [], notes: [], faults: [] };
    const { notes } = row;
    if (!station) notes.push(row.kind === "rx" ? "Antwort an einer ungeplanten Adresse."
      : "Keine Station für diese Adresse geplant.");
    else if (profile.fixed) {
      notes.push(profile.fixed + ": MAP wird nicht angewendet. Diagnose- und Kanalreferenzen bleiben roh; "
        + "keine Steckplatz-, Modul- oder E/A-Zuordnung.");
    }
    if (row.kind === "unseen") notes.push("Geplante Adresse in dieser Runde nicht geprüft (kein Datensatz).");
    if (row.kind === "timeout") notes.push(TIMEOUT);
    if (row.kind === "invalid") notes.push(INVALID);
    if (row.kind !== "rx") return row;

    // Slave_Diag: Status 1..3, Masteradresse, Identnummer High/Low.
    const { bytes, line } = observation;
    row.status = bytes.slice(0, 3);
    row.master = bytes[3];
    row.ident = (bytes[4] << 8) | bytes[5];
    if (row.master > MAX_ADDRESS && row.master !== NO_MASTER) {
      fail(line, "RX enthält eine ungültige Masteradresse; erwartet wird 0 bis 125 oder FF.");
    }
    if (row.ident < 1 || row.ident > 65534) fail(line, "RX-Identnummer muss zwischen 0001 und FFFE liegen.");

    if (station) {
      notes.push(row.ident === row.expected ? "Gelesene Typ-ID stimmt mit dem Solltyp überein."
        : `Abweichender Typ: gelesen ${hex(row.ident, 4)}, geplant ${hex(row.expected, 4)}.`);
    }
    if (!types.has(row.ident)) notes.push(`Unbekannter Gerätetyp: Typ-ID ${hex(row.ident, 4)} fehlt im ${profile.source}.`);
    else if (!station) notes.push(`Gelesene Typ-ID ist im ${profile.source} bekannt, aber nicht an dieser Adresse geplant.`);
    if (row.master === NO_MASTER) notes.push("Keine Masterzuordnung aufgezeichnet (0xFF).");
    else if (row.master !== master) notes.push(`Fremdmaster aufgezeichnet: Adresse ${row.master} statt Offline-Soll ${master}.`);

    notes.push(...statusNotes(row.status, bytes.length > 6));
    yield* decodeBlocks(bytes, line, row.ident === row.expected ? mapping : null, notes, row.faults, faultBudget);
    if (row.ident === row.expected && row.master === master && bytes.length === 6 &&
        row.status[0] === 0 && (row.status[1] & ~0x08) === 0x04 && row.status[2] === 0) {
      notes.push("Zum Aufnahmezeitpunkt kein Störhinweis in den ausgewerteten Statusbytes.");
    }
    return row;
  }

  function sameBytes(left, right, start, end) {
    for (let i = start; i < end; i++) if (left[i] !== right[i]) return false;
    return true;
  }

  function responseChanges(previous, row, bytes) {
    const changes = [];
    if (previous.ident !== row.ident) changes.push(`Typ-ID ${hex(previous.ident, 4)} → ${hex(row.ident, 4)}`);
    if (previous.master !== row.master) changes.push(`Master ${masterText(previous.master)} → ${masterText(row.master)}`);
    if (!sameBytes(previous.bytes, bytes, 0, 3)) {
      changes.push(`Stationsstatus ${statusText(previous.bytes.slice(0, 3))} → ${statusText(row.status)}`);
    }
    if (previous.bytes.length !== bytes.length || !sameBytes(previous.bytes, bytes, 6, bytes.length)) {
      changes.push("erweiterte Diagnosedaten geändert");
    }
    return changes.length ? `Änderung gegenüber der letzten auswertbaren Antwort: ${changes.join("; ")}.` : "";
  }

  function recordEvent(events, history, ms, row, observation) {
    // Nicht geprüfte Runden erzeugen weder einen Timeout noch beenden sie einen aufgezeichneten Ausfall.
    if (!observation) return;
    const { address, kind } = row;
    const state = history.get(address) ?? { kind: null, previousRX: null, timeout: false };
    const text = [];
    if (kind === "timeout") {
      if (state.kind !== kind) text.push(TIMEOUT);
      state.timeout = true;
    } else if (kind === "invalid") {
      if (state.kind !== kind) text.push(INVALID);
    } else {
      const previous = state.previousRX;
      const answer = previous ? "Wieder eine auswertbare Antwort" : "Erste auswertbare Antwort";
      if (state.timeout) {
        const recovery = previous ? "Rückkehr einer auswertbaren Antwort nach aufgezeichnetem Timeout."
          : "Erste auswertbare Antwort nach aufgezeichnetem Timeout.";
        text.push(recovery);
        row.notes.push(recovery);
      } else if (state.kind === "invalid") text.push(`${answer} nach ungültiger oder mehrdeutiger Antwort.`);
      else if (!previous) text.push(`${answer} aufgezeichnet (Typ-ID ${hex(row.ident, 4)}).`);
      if (previous) {
        const changes = responseChanges(previous, row, observation.bytes);
        if (changes) text.push(changes);
      }
      state.timeout = false;
      state.previousRX = { ident: row.ident, master: row.master, bytes: observation.bytes };
    }
    state.kind = kind;
    history.set(address, state);
    if (text.length) events.push({ ms, address, text: text.join(" ") });
  }

  // Yields melden nur Arbeitseinheiten, niemals ein Teilergebnis. Bytepakete und
  // Stationszeilen werden höher gewichtet als einzelne Parse- und Blockschritte.
  function* analyzeSteps(bytes, plan) {
    return yield* evaluate(bytes, checkedPlan(plan));
  }

  function* analyzeMixedSteps(bytes, doc) {
    const api = commonJS ? require("./dp-profile.js") : window.SentinelMixedDraft;
    if (!api?.encode) fail(null, "Mischprofil nicht verfügbar.");
    const {master, stations} = JSON.parse(api.encode(doc));
    return yield* evaluate(bytes, {master, stations, types: stations}, true);
  }

  function* evaluate(bytes, snapshot, mixed = false) {
    const text = yield* decodeText(bytes);
    const recording = yield* readRecording(text);
    const stations = new Map(snapshot.stations.map((station) => [station.address, station]));
    const types = new Map(snapshot.types.map((type) => [type.ident, type]));
    // Nur GSD-Pläne haben Module und Steckplätze. Die Identnummer allein ist kein Plantyp.
    const profile = {source: mixed ? "Mischprofil" : "Busentwurf",
      fixed: mixed ? "ET-200L-Mischprofil" : snapshot.version === 2 ? "DP-Runner-Festprofil" : null};
    const mappings = profile.fixed ? null : (yield* matchMappings(recording.mappings, stations, types));
    const events = [];
    const history = new Map();
    const faultBudget = { remaining: MAX_FAULTS };
    const frames = [];
    const byAddress = (a, b) => a.address - b.address;
    for (const { ms, observations } of recording.frames) {
      // In Dateireihenfolge auswerten, damit das Limit die tatsächlich überschreitende Zeile meldet.
      const addresses = new Set([...observations.keys(), ...stations.keys()]);
      const rows = [];
      const roundEvents = [];
      for (const address of addresses) {
        const observation = observations.get(address);
        const row = yield* evaluateRow(address, observation, stations.get(address), types, snapshot.master,
          mappings?.get(address), faultBudget, profile);
        recordEvent(roundEvents, history, ms, row, observation);
        rows.push(row);
        yield 4;
      }
      events.push(...roundEvents.sort(byAddress));
      frames.push({ ms, rows: rows.sort(byAddress) });
    }
    return { frames, events };
  }

  function analyze(bytes, plan) {
    const steps = analyzeSteps(bytes, plan);
    let step;
    do { step = steps.next(); } while (!step.done);
    return step.value;
  }

  const api = Object.freeze({ MAX_BYTES, analyze, analyzeSteps, analyzeMixedSteps, statusNotes });
  if (commonJS) module.exports = api;
  if (typeof window !== "undefined") window.SentinelDPDiagnosis = api;
})();
