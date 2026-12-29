// Lokale Dateientwürfe. Nur V2 darf nach Bestätigung zur Servervorschau.
(() => {
  "use strict";
  const common = typeof module === "object" && module?.exports;
  const bus = common ? require("./bus-plan.js") : window.SentinelBusPlan;
  const history = common ? require("./profile-history.js") : window.SentinelProfileHistory;
  const model = common ? require("./hmi-model.js") : window.SentinelHMIModel;
  const maxBytes = 65536;
  const sizeMessage = "Eine UTF-8-Datei mit 1 Byte bis 64 KiB wählen.";
  const bytes = text => new TextEncoder().encode(text);
  const channel = row => "S" + row.address + "." + row.port + row.bit;
  const width = (ident, port) => ident === 23 ? 16 : port === "I" ? 32 : 0;
  const planOf = doc => ({ master: doc.master, stations: doc.stations.map(({address, ident}) => ({address, ident})) });
  const planKey = doc => JSON.stringify(planOf(doc));
  const serialize = (src, plan, links) => JSON.stringify({format: "sentinel-profile-map", version: 1,
    project_sha256: src.digest, ...planOf(plan), links});

  function read(raw, file) {
    return bus.readStrictJson(raw, {maxBytes, maxDepth: 3, subject: file, file, sizeMessage, integerSyntax: true});
  }
  function hash(text, subtle) {
    return hashBytes(bytes(text), subtle);
  }
  async function hashBytes(raw, subtle) {
    if (!subtle?.digest) throw Error("SHA-256 fehlt. Einen sicheren Browserkontext verwenden.");
    const digest = new Uint8Array(await subtle.digest("SHA-256", raw));
    if (digest.length !== 32) throw Error("SHA-256 konnte nicht berechnet werden.");
    return Array.from(digest, n => n.toString(16).padStart(2, "0")).join("");
  }
  async function source(raw, subtle) {
    const {version, ...project} = read(raw, "Projektdatei");
    if (version !== 2) throw Error("Symbolisches ST-Projekt Version 2 erforderlich.");
    // Hier zählen nur die Originalbytes, nicht das Speicherformat eingebetteter Projekte.
    const snapshot = model.fields.projectFields(project);
    const text = new TextDecoder("utf-8", {fatal: true, ignoreBOM: true}).decode(raw);
    return {...snapshot, text, digest: await hash(text, subtle)};
  }

  const kop = {language: "KOP", label: "KOP V3", option: "--kop", file: "kontaktplan.kanaele.json"};
  const fup = {language: "FUP", label: "FUP V4", option: "--fup", file: "funktionsplan.kanaele.json"};
  const sfc = {language: "SFC", label: "SFC V5", file: "schrittkette.kanaele.json"};

  function exampleCommand(format, plan) {
    if (format !== sfc) return "python3 -B profile_map.py " + format.option + " PROJEKT.json " + format.file;
    const image = "--bild " + plan.stations.map(({address, ident}) =>
      "S" + address + ":" + (ident === 21 ? "00000000" : "0000")).join(" ");
    return "python3 -B sfc_profile.py PROJEKT.json " + format.file + " " + image + " " + image;
  }

  async function graphSource(raw, subtle, reader, format) {
    if (!reader?.read) throw Error(format.language + "-Projektleser nicht verfügbar.");
    if (!raw.byteLength || raw.byteLength > maxBytes) throw Error(sizeMessage);
    const text = new TextDecoder("utf-8", {fatal:true, ignoreBOM:true}).decode(raw);
    const {symbols, inputs, connections} = reader.read(text);
    const result = {symbols, inputs, text, digest: await hash(text, subtle)};
    if (connections) result.connections = connections;
    return result;
  }

  async function kopSource(raw, subtle, reader) {
    return {kop: true, ...await graphSource(raw, subtle, reader, kop)};
  }

  function mapping(raw, src, plan) {
    const {record, list} = model.fields;
    const doc = record(read(raw, "Kanaldatei"),
      ["format", "version", "project_sha256", "master", "stations", "links"], "Kanaldatei");
    if (doc.format !== "sentinel-profile-map" || doc.version !== 1) throw Error("Kanaldatei Version 1 erforderlich.");
    if (doc.project_sha256 !== src.digest) throw Error("Kanaldatei gehört nicht zur exakten Projektdatei.");
    const stations = list(doc.stations, 1, 32, "Stationen", row => record(row, ["address", "ident"], "Station"));
    if (planKey({master: doc.master, stations}) !== planKey(plan))
      throw Error("Master, Stationstypen, Adressen oder Reihenfolge weichen ab.");
    const assigned = new Set(), occupied = new Set();
    return list(doc.links, 0, 256, "Zuordnungen", link => {
      const row = record(link, ["symbol", "address", "port", "bit"], "Kanal");
      const symbol = src.symbols.find(item => item.name === row.symbol);
      const station = plan.stations.find(item => item.address === row.address);
      if (!symbol || symbol.port !== row.port || !station || !Number.isInteger(row.bit)
          || row.bit < 0 || row.bit >= width(station.ident, row.port))
        throw Error("Symbol, Richtung oder Zielkanal passt nicht.");
      if (assigned.has(row.symbol) || occupied.has(channel(row))) throw Error("Symbol oder Kanal doppelt belegt.");
      assigned.add(row.symbol);
      occupied.add(channel(row));
      return {...row};
    });
  }

  function signalPath(link, logical) {
    const symbol = link.symbol + " (" + logical + ")";
    return link.port === "I" ? channel(link) + " → " + symbol : symbol + " → " + channel(link);
  }

  async function verifyOriginal(reply, src, text, plan, subtle) {
    const data = model.fields.record(reply,
      ["project_sha256", "mapping_sha256", "master", "stations", "inputs", "outputs"], "Paarprüfung");
    const stations = plan.stations.map(({address, ident}) => ident === 21 ? [address,4,0] : [address,2,2]);
    const inputs = [], outputs = [], lines = [];
    for (const link of mapping(bytes(text), src, plan)) {
      const logical = channel(src.symbols.find(s => s.name === link.symbol));
      const mixed = channel(link);
      if (link.port === "I") inputs.push([mixed, logical]);
      else outputs.push([logical, mixed]);
      lines.push(signalPath(link, logical));
    }
    const mapHash = await hash(text, subtle);
    if (!outputs.length || data.project_sha256 !== src.digest || data.mapping_sha256 !== mapHash ||
        data.master !== plan.master || JSON.stringify(data.stations) !== JSON.stringify(stations) ||
        JSON.stringify(data.inputs) !== JSON.stringify(inputs) || JSON.stringify(data.outputs) !== JSON.stringify(outputs))
      throw Error("Prüfantwort passt nicht zum ST-Original und seinen Kanälen.");
    return ["Projekt SHA-256 " + src.digest, "Kanaldatei SHA-256 " + mapHash,
      "Master " + plan.master + " · Bytes E/A: " + stations.map(([a,i,q]) => "S" + a + ":" + i + "/" + q).join(" "),
      ...lines].join("\n");
  }

  async function verify(reply, src, text, plan, subtle) {
    const {target, review, at_zero: zero, zero_sha256: zeroHash} = model.fields.record(reply,
      ["target", "review", "at_zero", "zero_sha256"], "Antwort");
    const invalid = () => { throw Error("Prüfantwort passt nicht zur Zuordnung."); };
    if (typeof target !== "string" || !Array.isArray(zero) || zero.length !== plan.stations.length) invalid();
    const doc = read(bytes(target), "Zielprofil");
    const canonical = {format: "sentinel-dp-shadow", master: plan.master, program: doc?.program,
      stations: planOf(plan).stations, version: 1};
    if (typeof doc?.program !== "string" || !doc.program.trim() || JSON.stringify(canonical) !== target) invalid();
    const [mapHash, targetHash] = await Promise.all([hash(text, subtle), hash(target, subtle)]);
    if (review !== await hash(["sentinel-profile-export-v1", src.digest, mapHash, targetHash].join("\n"), subtle))
      invalid();
    const words = plan.stations.map(({address, ident}, i) => {
      const value = zero[i];
      if (ident === 21 ? value !== null : !Number.isInteger(value) || value < 0 || value > 65535) invalid();
      return "S" + address + ": " + (value === null ? "keine Ausgänge" : value);
    });
    if (zeroHash !== await hash("sentinel-profile-zero-v1\n" + review + "\n" + JSON.stringify(zero), subtle)) invalid();
    return {target, program: doc.program, words, zero, warning: zero.some(Boolean),
      projectHash: src.digest, mapHash, targetHash, review};
  }

  async function comparePackage(text, proof, subtle) {
    const match = typeof text === "string" && text.length <= 320 &&
      /^SENTINEL-MISCHPAKET 1 ([0-9a-f]{32}) ([0-9a-f]{64}) ([0-9a-f]{64}) ([0-9a-f]{64}) ([0-9a-f]{64})(?:\r?\n)?$/.exec(text);
    if (!match) throw Error("Genau eine vollständige SENTINEL-MISCHPAKET-Zeile erforderlich.");
    const [, installation, project, mapping, target, checksum] = match;
    if (checksum !== await hash(text.slice(0, text.lastIndexOf(" ")), subtle))
      throw Error("Prüfsumme der Paketzeile stimmt nicht. Zeile erneut kopieren.");
    const sameProject = project === proof.projectHash, sameMap = mapping === proof.mapHash;
    // Eine identische Kanaldatei bindet immer dieselben V2-Projektbytes.
    if (sameMap && !sameProject) throw Error("Paketzeile widerspricht der Projektbindung der Kanaldatei.");
    return {installation, sameProject, sameMap, sameTarget: target === proof.targetHash};
  }

  async function graphFields(text, proof, subtle, expected) {
    const bundle = expected === "SENTINEL-GRAFIKPAKET";
    const fields = typeof text === "string" && text.length <= (bundle ? 340 : 480)
      ? text.replace(/\r?\n$/, "").split(" ") : [];
    const [tag, version, language, installation] = fields;
    if (fields.length !== (bundle ? 8 : 10) || tag !== expected || version !== "1" ||
        !["KOP", "FUP"].includes(language) || !/^[0-9a-f]{32}$/.test(installation) ||
        !fields.slice(4).every(value => /^[0-9a-f]{64}$/.test(value)))
      throw Error("Genau eine vollständige " + expected + "-Zeile erforderlich.");
    const checksum = fields.pop();
    if (checksum !== await hash(fields.join(" "), subtle)) {
      const label = bundle ? "Grafikpaketzeile" : "Grafikzeile";
      throw Error("Prüfsumme der " + label + " stimmt nicht. Zeile erneut kopieren.");
    }
    if (language !== proof.language) throw Error("Die Kopie gehört nicht zur gewählten Grafiksprache.");
    return fields.slice(3);
  }

  async function readExport(file) {
    // Nie den ST-Entwurf aus dem Mischprofil-Editor einsetzen oder das Ziel neu formatieren.
    if (!file?.size || file.size > maxBytes) throw Error("ST-Export mit 1 Byte bis 64 KiB wählen.");
    let raw;
    try { raw = new Uint8Array(await file.arrayBuffer()); }
    catch { throw Error("ST-Export nicht lesbar. Datei erneut wählen."); }
    if (raw.byteLength !== file.size) throw Error("ST-Export unvollständig gelesen.");
    return raw;
  }

  async function readBundle(text, proof, subtle, file) {
    const [installation, project, mapping, target] =
      await graphFields(text, proof, subtle, "SENTINEL-GRAFIKPAKET");
    const mapHash = await hash(proof.mapping, subtle);
    if (mapping === mapHash && project !== proof.projectHash)
      throw Error("Grafikpaketzeile widerspricht der Projektbindung der Kanaldatei.");

    const raw = await readExport(file);
    const targetHash = await hashBytes(raw, subtle);
    const result = {installation, language: proof.language, sameProject: project === proof.projectHash,
      sameMap: mapping === mapHash, sameTarget: target === targetHash};
    return {result, raw, targetHash};
  }

  async function compareGraphPackage(text, proof, subtle, file) {
    return (await readBundle(text, proof, subtle, file)).result;
  }

  async function revisionSource(file, expected, language, number, subtle) {
    if (!/^[0-9a-f]{64}$/.test(expected)) throw Error("Vorher festgehaltenen SHA-256-Sollwert angeben.");
    const limit = 512 * 1024;
    if (file?.name !== number + ".sentinel-rev" || !file.size || file.size > limit)
      throw Error("Originalrevision " + number + ".sentinel-rev mit höchstens 512 KiB wählen.");
    let raw;
    try { raw = new Uint8Array(await file.arrayBuffer()); }
    catch { throw Error("Revisionsdatei nicht lesbar."); }
    if (raw.length !== file.size || await hashBytes(raw, subtle) !== expected)
      throw Error("Revisionsdatei weicht vom Sollwert ab.");
    const record = model.fields.record;
    const doc = record(bus.readStrictJson(raw, {maxBytes:limit, maxDepth:2, integerSyntax:true,
      subject:"Revision", file:"Revisionsdatei"}),
      ["format","version","number","created_utc","label","source","sha256","checksum"], "Revision");
    const kind = language === "V2" ? "" : language.toLowerCase() + "-";
    if (doc.format !== "sentinel-dp-" + kind + "package-revision" || doc.version !== 1 || doc.number !== Number(number))
      throw Error("Sprache, Version oder Nummer der Revision weicht ab.");
    const {created_utc: utc, label} = doc;
    if (typeof utc !== "string" || !/^(?!0000)\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z$/.test(utc) ||
        !Number.isFinite(Date.parse(utc.slice(0,19) + "Z")) ||
        new Date(utc.slice(0,19) + "Z").toISOString().slice(0,19) !== utc.slice(0,19) ||
        typeof label !== "string" || !label || label.trim() !== label || [...label].length > 80 ||
        /[\p{Cc}\p{Cf}\p{Cs}\p{Zl}\p{Zp}]/u.test(label)) throw Error("Ungültige Revisionsangaben.");
    const stem = language === "KOP" ? "kontaktplan" : "funktionsplan";
    const names = language === "V2" ? ["projekt.json", "mischprofil.kanaele.json"]
      : [stem + ".json", stem + ".kanaele.json"];
    names.push("mischprofil.shadow.json");
    const files = record(doc.source, names, "Revisionsdateien");
    for (const value of Object.values(files)) {
      if (typeof value !== "string" || !value || /[\uD800-\uDFFF]/u.test(value) || bytes(value).length > maxBytes)
        throw Error("Ungültige Quelldatei in der Revision.");
    }
    // Nur die festen ASCII-Feldnamen sortieren. Keine Quelldatei neu formatieren.
    const source = Object.fromEntries([...names].sort().map(key => [key, files[key]]));
    const payload = {created_utc:utc, format:doc.format, label, number:doc.number,
      sha256:doc.sha256, source, version:1};
    if (doc.sha256 !== await hash(JSON.stringify(source), subtle) ||
        doc.checksum !== await hash(JSON.stringify(payload), subtle))
      throw Error("Interne Prüfsummen der Revision stimmen nicht.");
    return names.map(key => files[key]);
  }

  async function revisionTarget(context, number, subtle) {
    const {profile, proof:{language, mapping}, expected, revisionFile} = context;
    const [source, map, target] = await revisionSource(revisionFile, expected, language, number, subtle);
    if (source !== context.project || map !== mapping)
      throw Error("Projekt oder Kanaldatei weichen von der Revision oder dem Beleg ab.");
    const raw = bytes(target);
    if (language === "V2") {
      if (profile !== target) throw Error("Geprüftes ST-Ziel weicht von der Revision ab.");
    } else {
      const file = await readExport(profile);
      if (file.length !== raw.length || !file.every((byte, i) => byte === raw[i]))
        throw Error("Gewählter ST-Export weicht von der Revision ab.");
    }
    return target;
  }

  function revisionWatch(tools) {
    return {
      matches(before, now) {
        return before.proof === now.proof && before.profile === now.profile &&
          before.revisionFile === now.revisionFile && before.expected === now.expected;
      },
      async prepare(context, subtle) {
        const number = /^(\d{4})\.sentinel-rev$/.exec(context.revisionFile?.name)?.[1];
        if (!number || Number(number) < 1 || Number(number) > 256) throw Error();
        const target = await revisionTarget(context, number, subtle);
        const raw = bytes(target), doc = tools.decode(raw, bus);
        if (!doc.program.trim() || doc.stations.length > 3 || planKey(doc) !== planKey(context.plan) ||
            tools.canonicalProfile(doc) !== target) throw Error();
        return {label:context.proof.language + " · Revision " + number, digest:await hashBytes(raw, subtle)};
      },
    };
  }

  async function revisionHistory(lines, last, context, subtle, recordedExport) {
    const {proof, plan, expected} = context;
    const {language, projectHash, mapping} = proof;
    const fields = lines.pop().split(" ");
    const [tag, version, kind, number, revision, project, channels, binding] = fields;
    if (fields.length !== 8 || tag !== "SENTINEL-REVISIONSLAUF" || version !== "1" || kind !== language ||
        !/^\d{4}$/.test(number) || Number(number) < 1 || Number(number) > 256 ||
        !fields.slice(4).every(value => /^[0-9a-f]{64}$/.test(value)))
      throw Error("Passenden Revisionsbeleg direkt vor der V2-Laufzeile einfügen.");
    if (revision !== expected) throw Error("Revisionsbeleg weicht vom SHA-256-Sollwert ab.");
    if (binding !== await hash(fields.slice(0,7).join(" ") + "\n" + last, subtle))
      throw Error("Revisionsbeleg und Laufzeile passen nicht zusammen.");
    if (project !== projectHash || channels !== await hash(mapping, subtle))
      throw Error("Projekt oder Kanaldatei weichen von der Revision oder dem Beleg ab.");
    const raw = bytes(await revisionTarget(context, number, subtle));
    const {doc, receipt} = recordedExport(raw, bus, last, await hashBytes(raw, subtle));
    if (!receipt.checksum || receipt.installation === "-" || !doc.program.trim())
      throw Error("V2-Laufzeile mit RAM-ID und ST-Ziel erforderlich.");
    if (planKey(doc) !== planKey(plan)) throw Error("Stationsplan im ST-Export weicht ab.");
    const rows = await history.checkedRows(lines, doc, receipt, last, subtle);
    return {rows, doc, receipt, label:language + " · Revision " + number +
      " · Sollwert, Projekt, Kanäle und ST-Ziel stimmen überein"};
  }

  async function graphHistory(lines, last, {profile, proof, plan}, subtle, recordedExport) {
    const {result, raw, targetHash} = await readBundle(lines.shift(), proof, subtle, profile);
    if (!result.sameProject || !result.sameMap || !result.sameTarget)
      throw Error("Dateien weichen von der Paketzeile ab. Die drei Dateien oben vergleichen.");
    const {doc, receipt} = recordedExport(raw, bus, last, targetHash);
    if (receipt.installation !== result.installation) throw Error("RAM-IDs in Paket- und Laufzeile weichen ab.");
    if (planKey(doc) !== planKey(plan)) throw Error("Stationsplan im ST-Export weicht ab.");
    const rows = await history.checkedRows(lines, doc, receipt, last, subtle);
    return {rows, doc, receipt, label:proof.language};
  }

  async function packageHistory(text, context, subtle, recordedExport) {
    const {proof, symbols, links, expected, revisionFile} = context;
    const lines = history.splitHistory(text);
    if (lines.length < 3 || lines.length > 258)
      throw Error("Paket- oder Revisionsbeleg, 1 bis 256 Runden und Laufzeile einfügen.");
    const last = lines.pop();
    const revision = proof.language === "V2" || expected || revisionFile || lines.at(-1).startsWith("SENTINEL-REVISIONSLAUF");
    const readHistory = revision ? revisionHistory : graphHistory;
    const {rows, doc, receipt, label} = await readHistory(lines, last, context, subtle, recordedExport);
    const signals = symbols.filter(symbol => links.some(row => row.symbol === symbol.name)).map(symbol => {
      const link = links.find(row => row.symbol === symbol.name);
      const station = doc.stations.findIndex(row => row.address === link.address);
      const input = symbol.port === "I";
      const label = symbol.name + " · " + channel(symbol) + (input ? " ← " : " → ") + channel(link);
      return {name: symbol.name, label, station, port: input ? "input" : "output", bit: link.bit};
    });
    // Ein konstantes ST-Programm kann ohne Eingangssymbol auskommen.
    if (!signals.some(signal => signal.port === "input")) {
      doc.stations.forEach(({address, ident}, station) => {
        for (let bit = 0; bit < width(ident, "I"); bit++)
          signals.push({station, port:"input", bit, label:"S" + address + ".I" + bit + " · ohne Quellsymbol"});
      });
    }
    const notice = label + " · RAM-ID der Kopie: " + receipt.installation +
      ". Nur Berichtswerte, nicht nachgerechnet oder authentifiziert. Kein Online-Status.";
    return {...rows, doc, signals, receipt, notice};
  }

  async function compareGraph(text, proof, subtle) {
    const [installation, project, mapping, generated, profile, target] =
      await graphFields(text, proof, subtle, "SENTINEL-GRAFIKZIEL");
    if (project !== proof.projectHash) throw Error("Die Kopie gehört zu anderen Projektbytes. Projektdatei prüfen.");
    if (mapping !== await hash(proof.mapping, subtle))
      throw Error("Kanaldatei weicht von der Kopie ab. Auch Leerzeichen und Reihenfolge zählen.");
    // Der neu erzeugte Export ist bereits kanonisch. Bytegleichheit
    // schließt daher einen abweichenden Plan oder ST-Text aus.
    if (generated === profile && generated !== target) throw Error("Widersprüchliche Zielhashes in der Kopie.");
    return {installation, sameBytes: generated === profile, sameTarget: generated === target};
  }

  function graphMessage({installation, sameBytes, sameTarget}) {
    const label = same => same ? "gleich" : "abweichend";
    const text = ["Projekt und Kanaldatei passen zur Kopie.",
      "Übersetzung gegenüber dem damaligen RAM-Stand:",
      "Profilbytes: " + label(sameBytes), "Plan und ST: " + label(sameTarget),
      "RAM-ID der Kopie: " + installation, "Keine Live-Abfrage oder Freigabe."];
    return [text.join("\n"), !sameTarget];
  }

  function packageMessage({installation, sameProject, sameMap, sameTarget, language = "V2"}) {
    const equal = sameProject && sameMap && sameTarget;
    const label = same => same ? "gleich" : "abweichend";
    return [[equal ? "Alle drei Dateihashes stimmen überein." : "Paket weicht ab.",
      language + "-Projekt: " + label(sameProject), "Kanaldatei: " + label(sameMap),
      "Zielprofil: " + label(sameTarget), "RAM-ID der Kopie: " + installation].join("\n") +
      (language === "V2" ? "" : "\nKeine Live-Abfrage oder Freigabe."), !equal];
  }

  function copyPanel(get, browser, current, prefix, compare, describe, file = null) {
    const line = get(prefix + "-line"), button = get(prefix + "-check"), status = get(prefix + "-status");
    let proof, revision = 0;
    function say(message, error = false) {
      status.dataset.error = String(error);
      status.textContent = message;
    }
    function invalidate() {
      revision++;
      button.disabled = !proof || !line.value || (file !== null && !file.files?.[0]);
      if (file) get(prefix + "-name").textContent = file.files?.[0]?.name || "Kein ST-Export gewählt.";
      say("");
    }
    line.addEventListener("input", invalidate);
    if (file) {
      file.addEventListener("change", invalidate);
      get(prefix + "-open").addEventListener("click", () => {
        if (!proof || !current()) return;
        file.value = "";
        invalidate();
        file.click();
      });
    }
    button.addEventListener("click", async () => {
      if (!proof || button.disabled || !current()) return;
      const start = ++revision, text = line.value, selected = file?.files?.[0];
      const valid = () => revision === start && line.value === text && file?.files?.[0] === selected && current();
      button.disabled = true;
      say(prefix === "graph" ? "Grafikzeile wird geprüft …" : "Paketzeile wird geprüft …");
      status.focus();
      try {
        const result = await compare(text, proof, browser.crypto?.subtle, selected);
        if (valid()) say(...describe(result));
      } catch (error) {
        if (valid()) say(error.message || "Vergleich fehlgeschlagen.", true);
      } finally {
        if (revision === start) {
          if (valid()) button.disabled = false;
          else invalidate();
        }
      }
    });
    return {
      reset(next) {
        proof = next;
        if (file) file.value = "";
        line.value = "";
        invalidate();
      },
      cancelPending(discardLine = false) {
        if (button.disabled && line.value && (!file || file.files?.[0])) {
          if (discardLine) line.value = "";
          invalidate();
        }
      },
    };
  }

  async function sample(data, job, active, subtle) {
    const {stations, sample_sha256: digest} = model.fields.record(data, ["stations", "sample_sha256"], "Signalprobe");
    const fail = () => { throw Error("Antwort passt nicht zum geprüften Signalbild."); };
    if (!Array.isArray(stations) || stations.length !== job.plan.stations.length) fail();
    const outputs = new Map();
    const lines = job.plan.stations.map(({address, ident}, i) => {
      const row = stations[i];
      if (!Array.isArray(row) || row.length !== 3 || row[0] !== address) fail();
      const [, hex, word] = row;
      const bytes = new Uint8Array(ident === 21 ? 4 : 2);
      let mask = 0;
      for (const link of job.links) {
        if (link.address !== address) continue;
        if (link.port === "Q") mask |= 1 << link.bit;
        else if (active.includes(link.symbol)) bytes[link.bit >> 3] |= 1 << (link.bit % 8);
      }
      if (hex !== Array.from(bytes, b => b.toString(16).padStart(2, "0")).join("")) fail();
      if (ident === 21 ? word !== null : !Number.isInteger(word) || word < 0 || word > 65535 || (word & ~mask)) fail();
      if (!active.length && word !== job.zero[i]) fail();
      outputs.set(address, word);
      return "S" + address + " · E " + hex.toUpperCase() + (word === null ? " · keine Ausgänge" : " · QW " + word);
    });
    const binding = "sentinel-profile-probe-v1\n" + JSON.stringify([job.review, active, stations]);
    if (digest !== await hash(binding, subtle)) fail();
    const symbols = job.links.filter(link => link.port === "Q").map(link => {
      const value = outputs.get(link.address) & (1 << link.bit);
      return link.symbol + " · " + channel(link) + " = " + (value ? "EIN" : "AUS");
    });
    return {symbols, lines};
  }

  function post(browser, path, body) {
    return browser.fetch(path, {
      method: "POST", mode: "same-origin", redirect: "error", cache: "no-store",
      headers: {"Content-Type":"application/json"}, signal: browser.AbortSignal.timeout(5000),
      body: JSON.stringify(body),
    });
  }

  function probePanel(get, el, browser, current) {
    const inputs = get("inputs"), button = get("run-probe"), status = get("probe-status"), values = get("values");
    const enabled = new Set();
    let job, revision = 0;
    function say(text, error = false) {
      status.dataset.error = String(error);
      status.textContent = text;
    }
    function invalidate() {
      revision++;
      values.hidden = true;
      values.replaceChildren();
      button.disabled = !job;
      say(job ? "Noch kein Vergleich für dieses Bild." : "");
    }
    function reset(next) {
      job = next;
      enabled.clear();
      inputs.replaceChildren();
      invalidate();
      if (!job) return;
      for (const link of job.links) {
        if (link.port !== "I") continue;
        const toggle = el("button");
        toggle.type = "button";
        const refresh = () => {
          const on = enabled.has(link.symbol);
          toggle.setAttribute("aria-pressed", String(on));
          toggle.textContent = link.symbol + " · " + channel(link) + " = " + (on ? "EIN" : "AUS");
        };
        toggle.addEventListener("click", () => {
          if (!inputs.contains(toggle) || !current()) return;
          if (!enabled.delete(link.symbol)) enabled.add(link.symbol);
          refresh();
          invalidate();
        });
        refresh();
        inputs.append(toggle);
      }
      if (!inputs.children.length) inputs.textContent = "Keine zugeordneten Eingänge · konstantes Programm.";
    }
    button.addEventListener("click", async () => {
      if (!job || !current() || button.disabled) return;
      invalidate();
      const start = revision, request = job;
      const valid = () => start === revision && current();
      const active = request.links.filter(l => enabled.has(l.symbol)).map(l => l.symbol);
      button.disabled = true;
      try {
        const accepted = browser.confirm("V2-Projekt, Kanaldatei und Symbolbild an den Simulatorserver dieser Seite senden? Nur Vergleich, kein Buszugriff.\nEIN: " +
          (active.join(", ") || "kein Eingang"));
        if (!valid()) return;
        if (!accepted) return say("Vergleich abgebrochen.");
        say("Signalbild wird verglichen …");
        status.focus();
        const {source, mapping, review} = request;
        const response = await post(browser, "/api/profile-map-probe", {source, mapping, review, active});
        if (!valid()) return;
        const data = await response.json();
        if (!valid()) return;
        if (!response.ok) throw Error(typeof data?.error === "string" ? data.error : "Signalprobe abgelehnt.");
        const {symbols, lines} = await sample(data, request, active, browser.crypto?.subtle);
        if (!valid()) return;
        values.replaceChildren(...symbols.map(s => el("strong", s)), ...lines.map(s => el("div", s)));
        values.hidden = false;
        say("Quelle und Ziel stimmen für dieses Bild überein · keine Buswerte.");
      } catch (error) {
        if (valid()) say(error.message || "Vergleich fehlgeschlagen.", true);
      } finally {
        if (start === revision) button.disabled = !current();
      }
    });
    return {reset, cancelPending() { if (button.disabled) invalidate(); }};
  }

  // Einzelrevision wie project_versions.py: feste ASCII-Schlüssel in sortierter
  // Reihenfolge, die drei Dateitexte selbst niemals neu serialisieren.
  async function revisionFile(project, mapping, target, subtle) {
    const source = {"mischprofil.kanaele.json": mapping, "mischprofil.shadow.json": target, "projekt.json": project};
    for (const text of Object.values(source)) {
      if (typeof text !== "string" || !text || bytes(text).length > maxBytes) throw Error(sizeMessage);
    }
    const sha256 = await hash(JSON.stringify(source), subtle);
    const record = {created_utc: new Date().toISOString(), format: "sentinel-dp-package-revision",
      label: "Engineering V2", number: 1, sha256, source, version: 1};
    if (!/^(?!0000)\d{4}-/.test(record.created_utc)) throw Error("Datum der Browseruhr prüfen.");
    const checksum = await hash(JSON.stringify(record), subtle);
    const file = JSON.stringify({checksum, ...record});
    if (bytes(file).length > 512 * 1024) throw Error("Revision überschreitet 512 KiB.");
    const digest = await hash(file, subtle);
    return {file, proof: "Mischpaket SHA-256: " + sha256 + "\nRevisionsdatei SHA-256: " + digest};
  }

  function revisionPanel(get, el, browser, current) {
    const prepare = get("prepare"), save = get("download"), status = get("revision-status");
    let job, ready, generation = 0;
    function say(message, error = false) {
      status.dataset.error = String(error);
      status.textContent = message;
    }
    function reset(next, keepReady = false) {
      generation++;
      if (keepReady && ready && job === next) return;
      job = next;
      ready = null;
      prepare.disabled = !job;
      save.disabled = true;
      say("");
    }
    prepare.addEventListener("click", async () => {
      if (!job || prepare.disabled || !current()) return;
      const start = ++generation;
      const valid = () => generation === start && current();
      prepare.disabled = true;
      save.disabled = true;
      ready = null;
      say("Paket wird lokal erstellt …");
      try {
        const result = await revisionFile(job.project, job.mapping, job.target, browser.crypto?.subtle);
        if (!valid()) return;
        ready = result;
        say(ready.proof);
        save.disabled = false;
        status.focus();
      } catch (error) {
        if (valid()) say(error.message || "Paket konnte nicht erstellt werden.", true);
      } finally {
        if (generation === start) prepare.disabled = !current();
      }
    });
    save.addEventListener("click", () => {
      if (!ready || save.disabled || !current()) return;
      const start = generation;
      const valid = () => generation === start && current();
      const name = "0001.sentinel-rev";
      const {proof} = ready;
      try {
        const ok = browser.confirm("Vollständiges V2-Projekt, Kanaldatei und Zielprofil als " + name +
          " herunterladen?\n" + job.bus + "\n" + job.zero + "\n" + proof +
          "\nNur in einem neuen privaten Ordner speichern. Keine Übernahme oder Startfreigabe.");
        if (!valid()) return;
        if (!ok) return say(proof + "\nDownload abgebrochen.");
        const a = el("a");
        a.download = name;
        const url = browser.URL.createObjectURL(new browser.Blob([ready.file], {type: "application/octet-stream"}));
        try {
          a.href = url;
          if (!valid()) return;
          a.click();
        } finally { browser.setTimeout(() => browser.URL.revokeObjectURL(url), 30000); }
        if (valid()) say(proof + "\nDownload angefordert. Datei und Prüfsummen in STOP prüfen.");
      } catch {
        if (valid()) say(proof + "\nDownload nicht bestätigt. Zielordner prüfen.", true);
      }
    });
    return reset;
  }

  function mount(root, draft, browser) {
    if (!draft || !model || !bus) return;
    const get = id => root.querySelector("#pm-" + id);
    const el = (tag, text) => {
      const node = root.ownerDocument.createElement(tag);
      if (text !== undefined) node.textContent = text;
      return node;
    };
    const station = get("station"), symbol = get("symbol"), status = get("status");
    let src, plan, links = [], text, reviewed, generation = 0, dirty = false, reading = false;
    const say = (message, error = false) => {
      status.dataset.error = String(error);
      status.textContent = message;
    };
    function current() {
      try { return !!plan && planKey(plan) === planKey(draft.getPlan()); }
      catch { return false; }
    }
    const available = () => !reading && current();
    const resetRevision = revisionPanel(get, el, browser, available);
    const probe = probePanel(get, el, browser, available);
    const packageCopy = copyPanel(get, browser, available, "package", comparePackage, packageMessage);
    const graphCopy = copyPanel(get, browser, available, "graph", compareGraph, graphMessage);
    const targetFile = get("bundle-file");
    const bundleCopy = copyPanel(get, browser, available, "bundle", compareGraphPackage, packageMessage, targetFile);
    let historyProof;
    const original = get("past-revision"), expected = get("past-hash");
    const historyReady = () => !!historyProof && available() &&
      (historyProof.language === "V2" || !!targetFile.files?.[0]);
    function packageSnapshot() {
      if (!historyReady()) throw Error("Paket oder ST-Export fehlt.");
      return {profile: historyProof.target ?? targetFile.files[0], proof:historyProof, plan,
        symbols:src.symbols, links, project:src.text, expected:expected.value, revisionFile:original.files?.[0]};
    }
    const resetHistory = history?.mountView(root, "pm-past-", packageSnapshot,
      (source, context) => packageHistory(source, context, browser.crypto?.subtle, draft.recordedExport), historyReady);
    const tools = common ? require("./dp-profile.js") : draft;
    const resetWatch = tools.watchPanel(get, browser, root.ownerDocument, packageSnapshot, bus,
      "Paket", revisionWatch(tools));
    function stopWatch() {
      resetWatch(!historyReady() || !original.files?.[0] || !/^[0-9a-f]{64}$/.test(expected.value));
    }
    function resetComparison() {
      stopWatch();
      resetHistory?.();
    }
    function updateRevision() {
      const file = original.files?.[0];
      get("past-name").textContent = !file ? "Keine Originalrevision gewählt." :
        /^\d{4}\.sentinel-rev$/.test(file.name) ? file.name : "Dateiname muss NNNN.sentinel-rev sein.";
      resetComparison();
    }
    function clearRevisionInputs() {
      original.value = expected.value = "";
      updateRevision();
    }
    get("past-open").addEventListener("click", () => { stopWatch(); original.click(); });
    original.addEventListener("change", updateRevision);
    expected.addEventListener("input", resetComparison);
    get("past-clear").addEventListener("click", clearRevisionInputs);
    get("past-forget").addEventListener("click", clearRevisionInputs);
    targetFile.addEventListener("change", resetComparison);
    get("bundle-open").addEventListener("click", resetComparison);
    const draftOnly = () => src?.graphic === fup && src.inputs.length > 12;
    const graphReady = () => !!src?.graphic && links.length === src.symbols.length && !draftOnly();
    const diagram = common ? require("./sfc-history.js") : browser.SentinelSfcHistory;
    const bindDiagram = diagram?.mount(root, browser, () =>
      available() && graphReady() && src.graphic === sfc ? {src, mapping:text, links, plan} : null,
      {bus, record:model.fields.record, originalProfile:draft.originalProfile, hashBytes, planKey});
    function showComparisons(visible, showHistory = false) {
      get("graph").hidden = get("bundle").hidden = !visible;
      get("past").hidden = !showHistory || !resetHistory;
    }
    function bindGraph(active, keepReview = false) {
      bindDiagram?.(active && graphReady() && src.graphic === sfc, keepReview);
      // KOP/FUP verwenden den gewählten ST-Export, V2 nur die bestätigte Vorschau.
      const ready = active && graphReady() && (src.graphic === kop || src.graphic === fup);
      showComparisons(ready, ready || reviewed);
      get("past-legacy").hidden = !ready;
      get("past-v2").hidden = !reviewed;
      if ((ready || reviewed) && keepReview && historyProof) {
        // Noch kein bestätigter Wechsel: keine fertigen Vergleiche,
        // Verlaufseingaben oder die manuelle ST-Dateiauswahl löschen.
        stopWatch();
        graphCopy.cancelPending(true);
        bundleCopy.cancelPending(true);
        if (get("past-view").hidden) resetHistory?.();
        return;
      }
      get("graph-command").textContent = ready
        ? src.graphic.language.toLowerCase() + "-vergleichen ID ORDNER · " +
          (src.graphic === kop ? "kontaktplan.json" : "funktionsplan.json") + " und " + src.graphic.file : "";
      const proof = ready ? {language: src.graphic.language, projectHash: src.digest, mapping: text} : null;
      graphCopy.reset(proof);
      bundleCopy.reset(proof);
      historyProof = reviewed ? {language:"V2", target:reviewed.target, mapping:text, projectHash:src.digest} : proof;
      get("past-text").value = "";
      clearRevisionInputs();
    }
    const pairCheck = get("pair-check"), pairStatus = get("pair-status"), pairResult = get("pair-result");
    function pairMessage(message, error = false, result = "") {
      pairResult.textContent = result;
      pairResult.hidden = !result;
      pairStatus.dataset.error = String(error);
      pairStatus.textContent = message;
    }
    pairCheck.addEventListener("click", async () => {
      if (pairCheck.disabled || !available() || src.graphic) return;
      const start = generation;
      const valid = () => generation === start && available();
      pairCheck.disabled = true;
      try {
        const accepted = browser.confirm("Vollständiges V2-ST-Original und aktuelle Kanaldatei an den " +
          "Simulatorserver dieser Seite senden? Nur statische Prüfung. Keine Übersetzung, Übernahme oder Busverbindung.");
        if (!valid()) return;
        if (!accepted) return pairMessage("Paarprüfung abgebrochen.");
        pairMessage("ST-Original und Kanäle werden geprüft …");
        pairStatus.focus();
        if (!valid()) return;
        const response = await post(browser, "/api/profile-map-original", {source:src.text, mapping:text});
        if (!valid()) return;
        const data = await response.json();
        if (!valid()) return;
        if (!response.ok) throw Error(typeof data?.error === "string" ? data.error : "Paarprüfung abgelehnt.");
        const result = await verifyOriginal(data, src, text, plan, browser.crypto?.subtle);
        if (valid()) pairMessage("Alle verwendeten E/A passen. Kein Scan, keine Übernahme.", false, result);
      } catch (error) {
        if (valid()) pairMessage("Paarprüfung fehlgeschlagen: " + error.message, true);
      } finally {
        if (start === generation) pairCheck.disabled = !available();
      }
    });
    function clear(keepReview = false) {
      generation++;
      reading = false;
      const active = current();
      // Nur abgeschlossene Ergebnisse des unveränderten Projekts dürfen
      // bei abgelehntem Grafikwechsel zurückkehren, nie laufende Vergleiche.
      if (!keepReview || !active || src.graphic) reviewed = null;
      resetRevision(reviewed, keepReview);
      if (reviewed) {
        probe.cancelPending();
        packageCopy.cancelPending();
      } else {
        probe.reset();
        packageCopy.reset();
        for (const id of ["program", "zero", "hashes"]) get(id).textContent = "";
      }
      bindGraph(active, keepReview);
      get("review").hidden = !reviewed;
      get("edit").hidden = get("load").disabled = get("save").disabled = !active;
      get("pair").hidden = get("check-hint").hidden = get("check").hidden = !!src?.graphic;
      pairCheck.disabled = !active || !!src?.graphic;
      if (!keepReview || pairCheck.disabled || pairResult.hidden) pairMessage("");
      get("check").disabled = !active || !!src?.graphic;
      return active;
    }
    draft.onChange(change => {
      // Prüfbytes, direktes ST und dessen Download oder Prüfung ändern den Plan nicht.
      if ((change === "sample" || change === "program" || change === "profile") &&
          (reading || (current() && !get("edit").hidden))) return;
      if (!src) { clear(); say("Noch kein Projekt gewählt."); return; }
      if (!clear()) return say("Plan nicht bestätigt. Gebundenen Plan wiederherstellen oder Projekt neu wählen.", true);
      if (draftOnly()) return say("Plan passt · FUP nur als Kanalentwurf, nicht prüfbar.");
      say(src.graphic ? "Plan passt · " + src.graphic.language + "-Prüfung am Terminal."
        : "Plan passt · Original oder Übersetzung erneut prüfen.");
    });
    function options(select, label, rows) {
      select.replaceChildren(...[["", label], ...rows].map(([value, name]) => {
        const node = el("option", name);
        node.value = value;
        return node;
      }));
      select.value = "";
    }
    function selectSymbol() {
      get("bits").replaceChildren();
      const entry = src.symbols.find(row => row.name === symbol.value);
      const pins = get("pins");
      pins.textContent = entry && src.connections ? src.connections.get(channel(entry)) : "";
      pins.hidden = !pins.textContent;
      const choices = !entry ? [] : plan.stations.filter(row => width(row.ident, entry.port))
        .map(row => [row.address, "S" + row.address + " · " + (row.ident === 21 ? "32 DI" : "16 DI/DO")]);
      options(station, entry && !choices.length ? "Keine passende Station" : "Station wählen", choices);
      station.disabled = !choices.length;
    }
    function render() {
      options(symbol, "Symbol wählen", src.symbols.filter(s => !links.some(l => l.symbol === s.name))
        .map(s => [s.name, s.name + " · " + channel(s)]));
      symbol.disabled = links.length === src.symbols.length;
      selectSymbol();
      get("count").textContent = links.length + " von " + src.symbols.length + " Symbolen verbunden";
      const format = src.graphic;
      get("kop").hidden = !format;
      const ready = graphReady();
      bindGraph(current());
      get("save").textContent = format && !ready ? "Kanalentwurf herunterladen" : "Kanaldatei herunterladen";
      get("command").textContent = ready ? exampleCommand(format, plan) : "";
      get("mask-help").hidden = get("command-help").hidden = format === sfc;
      get("sfc-help").hidden = format !== sfc;
      if (format) {
        const missing = src.symbols.filter(s => !links.some(l => l.symbol === s.name));
        get("kop-state").textContent = missing.length ? "Noch offen: " + missing.map(s => s.name).join(", ")
          : "Alle verwendeten Signale verbunden · noch nicht geprüft";
        if (format === sfc) {
          get("kop-inputs").textContent = "SFC · 1 bis 256 Bilder in Folge. Die Aktion gehört zum ausgeführten " +
            "Schritt, der Folgeschritt beginnt im nächsten Scan. Nur Offline-Probe, kein ST-Export oder Transfer.";
        } else {
          get("kop-inputs").textContent = draftOnly()
            ? src.inputs.length + " Eingänge · nur Entwurf. Der FUP-Vergleich erlaubt höchstens 12."
            : "Maskenbits ab Bit 0: " + src.inputs.join(", ") + " · " + (2 ** src.inputs.length) + " Eingangsbilder";
        }
        get("kop-next").hidden = !ready;
      } else {
        get("kop-state").textContent = get("kop-inputs").textContent = "";
        get("kop-next").hidden = true;
      }
      get("links").replaceChildren(...links.map(link => {
        const row = el("div");
        const from = channel(src.symbols.find(s => s.name === link.symbol));
        const label = format ? link.symbol + " · " + from + " → " + channel(link) : signalPath(link, from);
        const remove = el("button", "Lösen");
        remove.type = "button";
        remove.setAttribute("aria-label", label + " lösen");
        remove.addEventListener("click", () => {
          if (current() && links.includes(link)) change(links.filter(item => item !== link));
        });
        const description = el("span", label);
        if (src.connections) description.append(el("small", src.connections.get(from)));
        row.append(description, remove);
        return row;
      }));
    }
    function focusNext() {
      (symbol.disabled ? get(src.graphic ? "save" : "pair-check") : symbol).focus();
    }
    function change(next) {
      clear();
      const raw = serialize(src, plan, next);
      try { links = mapping(bytes(raw), src, plan); }
      catch (error) { say(error.message, true); return; }
      text = raw;
      dirty = true;
      render();
      say(src.graphic ? "Zuordnung geändert · ungeprüft." : "Kanalzuordnung lokal geändert.");
      focusNext();
    }
    symbol.addEventListener("change", selectSymbol);
    station.addEventListener("change", () => {
      const entry = src.symbols.find(row => row.name === symbol.value);
      const target = plan.stations.find(row => String(row.address) === station.value);
      const grid = get("bits");
      grid.replaceChildren();
      if (!entry || !target) return;
      const {port, name} = entry;
      for (let bit = 0; bit < width(target.ident, port); bit++) {
        const link = {symbol: name, address: target.address, port, bit};
        const button = el("button", port + bit);
        const taken = links.find(item => channel(item) === channel(link));
        button.type = "button";
        button.disabled = !!taken;
        button.setAttribute("aria-label", taken ? channel(link) + " belegt: " + taken.symbol
          : name + " mit " + channel(link) + " verbinden");
        button.addEventListener("click", () => {
          if (current() && grid.contains(button) && symbol.value === name && station.value === String(target.address))
            change([...links, link]);
        });
        grid.append(button);
      }
    });

    function picker(trigger, id, readProject, graphic = null) {
      const project = !!readProject;
      const preserve = () => !!graphic || src?.graphic === sfc;
      const file = get(id);
      get(trigger).addEventListener("click", () => {
        // Der Grafikdialog ersetzt noch keine geprüfte V2-Datei.
        // Eine bereits laufende Dateilesung dagegen immer entwerten.
        if (!graphic || reading) {
          clear(preserve());
          say("Datei wählen. Bisherige Zuordnung bleibt bis zur Bestätigung erhalten.");
        }
        file.value = "";
        file.click();
      });
      file.addEventListener("change", async () => {
        const item = file.files?.[0];
        if (!item) return;
        clear(preserve());
        const start = generation;
        // Während des Einlesens nicht versehentlich den alten Entwurf
        // herunterladen oder zur Vorprüfung an den Server senden.
        reading = true;
        showComparisons(false);
        get("sd").hidden = true;
        get("review").hidden = get("edit").hidden = get("save").disabled = get("check").disabled = true;
        try {
          const selected = draft.getPlan();
          if (!project && !current()) throw Error("Gebundener Plan fehlt.");
          if (!item.size || item.size > maxBytes) throw Error(sizeMessage);
          say("Datei wird gelesen …");
          const raw = new Uint8Array(await item.arrayBuffer());
          if (start !== generation) return;
          if (raw.byteLength !== item.size) throw Error("Dateigröße stimmt nicht mit der Auswahl überein.");
          const next = project ? await readProject(raw, browser.crypto?.subtle) : src;
          if (graphic) next.graphic = graphic;
          const rows = project ? [] : mapping(raw, next, selected);
          if (start !== generation) return;
          const label = "Master " + selected.master + " · " + selected.stations.map(row =>
            "S" + row.address + (row.ident === 21 ? " (32 DI)" : " (16 DI/DO)")).join(", ");
          const type = next.graphic?.label ?? "V2-Projekt";
          const accept = browser.confirm((project ? type + " öffnen und Zuordnung leeren?"
            : "Zuordnung durch " + rows.length + " Dateiverbindungen ersetzen?") + "\n" + label +
            "\n" + type + " · SHA-256: " + next.digest);
          if (start !== generation) return;
          if (!accept) return say("Nicht übernommen.");
          if (planKey(selected) !== planKey(draft.getPlan())) throw Error("Plan geändert.");
          plan = selected;
          src = next;
          links = rows;
          text = project ? serialize(src, plan, links)
            : new TextDecoder("utf-8", {fatal:true, ignoreBOM:true}).decode(raw);
          dirty = false;
          get("bound").textContent = type + " · " + label + " · Projekt-SHA-256: " + src.digest.slice(0, 12) + "…";
          get("original").textContent = (src.graphic ? src.text : src.program) + "\nSHA-256: " + src.digest;
          clear();
          render();
          say(src.graphic ? src.graphic.language + " lokal geladen · nur verwendete Symbole. Keine Übernahme."
            : "Lokal geladen · noch nicht übersetzt.");
          focusNext();
        } catch (error) {
          if (start === generation) say("Nicht übernommen: " + error.message, true);
        } finally {
          if (start === generation) clear(preserve());
        }
      });
    }
    picker("open", "source", source);
    picker("open-kop", "source-kop", (raw, subtle) => kopSource(raw, subtle, browser.SentinelKopSource), kop);
    picker("open-fup", "source-fup", (raw, subtle) => graphSource(raw, subtle, browser.SentinelFupSource, fup), fup);
    picker("open-sfc", "source-sfc", (raw, subtle) => graphSource(raw, subtle, browser.SentinelSfcSource, sfc), sfc);
    picker("load", "file");
    get("open").disabled = false;
    get("open-kop").disabled = !browser.SentinelKopSource?.read;
    get("open-fup").disabled = !browser.SentinelFupSource?.read;
    get("open-sfc").disabled = !browser.SentinelSfcSource?.read;
    browser.addEventListener("beforeunload", event => {
      if (dirty) { event.preventDefault(); event.returnValue = ""; }
    });
    get("save").addEventListener("click", () => {
      if (get("save").disabled || !current()) return;
      const a = el("a");
      a.download = src.graphic?.file ?? "mischprofil.kanaele.json";
      try {
        const url = browser.URL.createObjectURL(new browser.Blob([text], {type:"application/json"}));
        a.href = url;
        try { a.click(); }
        finally { browser.setTimeout(() => browser.URL.revokeObjectURL(url), 30000); }
        if (draftOnly()) return say("Kanalentwurf angefordert · mit mehr als 12 Eingängen nicht prüfbar.");
        say(src.graphic && !symbol.disabled ? "Unvollständiger Entwurf angefordert · fehlende Signale ergänzen."
          : "Kanaldatei angefordert · Speicherung prüfen. Kein Export des Zielprogramms.");
      } catch { say("Download fehlgeschlagen.", true); }
    });
    get("check").addEventListener("click", async () => {
      if (src?.graphic || get("check").disabled || !clear()) return;
      const start = generation;
      const valid = () => start === generation && current();
      try {
        const confirmed = browser.confirm("Vollständige V2-Projektdatei und Kanaldatei an den Simulatorserver dieser Seite senden? Keine Übernahme, kein Buszugriff.");
        if (!valid()) return;
        if (!confirmed) return say("Prüfung abgebrochen.");
        get("check").disabled = true;
        say("Übersetzung wird geprüft …");
        status.focus();
        if (!valid()) return;
        const response = await post(browser, "/api/profile-map-preview", {source: src.text, mapping: text});
        if (!valid()) return;
        const data = await response.json();
        if (!valid()) return;
        if (!response.ok) throw Error(typeof data?.error === "string" ? data.error : "Übersetzung abgelehnt.");
        const proof = await verify(data, src, text, plan, browser.crypto?.subtle);
        if (!valid()) return;
        get("program").textContent = proof.program;
        get("zero").dataset.error = String(proof.warning);
        get("zero").textContent = (proof.warning ? "Warnung: Ausgänge EIN! " : "") +
          "Alle Eingänge 0 · berechnete Ausgangswörter · " + proof.words.join(" · ");
        get("hashes").textContent = "Kanaldatei SHA-256: " + proof.mapHash + "\nZieldatei SHA-256: " +
          proof.targetHash + "\nPrüfsumme für Export: " + proof.review;
        packageCopy.reset(proof);
        probe.reset({source: src.text, mapping: text, review: proof.review, zero: proof.zero, plan, links});
        reviewed = {project: src.text, mapping: text, target: proof.target,
          bus: get("bound").textContent, zero: get("zero").textContent};
        resetRevision(reviewed);
        bindGraph(true);
        get("review").hidden = false;
        say(proof.warning ? "Warnung: Bei Eingängen 0 wären Ausgänge EIN." : "Übersetzung und Nullbild geprüft.", proof.warning);
      } catch (error) {
        if (valid()) say(error.message || "Prüfung fehlgeschlagen.", true);
      } finally {
        if (start === generation) get("check").disabled = !current();
      }
    });
  }

  if (common) module.exports = {source, kopSource, mapping, verify, verifyOriginal, comparePackage, compareGraphPackage, compareGraph, mount};
  else {
    const root = document.getElementById("mp-map");
    if (root) mount(root, window.SentinelMixedDraft, window);
  }
})();
