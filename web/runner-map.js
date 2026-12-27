// Rein lokale Planung: keine ST-Auswertung, Live-Tickets oder Signalwerte.
(() => {
  "use strict";
  const commonJS = typeof module === "object" && module?.exports;
  const bus = commonJS ? require("./bus-plan.js") : window.SentinelBusPlan;
  const hmi = commonJS ? require("./hmi-model.js") : window.SentinelHMIModel;
  const FORMAT = "sentinel-runner-map";
  const MAX_BYTES = 2 * 1024 * 1024;
  const sizeMessage = "Die Kanalzuordnungsdatei überschreitet die Grenze von 2 MiB.";

  function create(plan, project) {
    if (!bus?.validate || !hmi?.snapshotProject) throw new Error("Busplan- oder ST-Modell fehlt.");
    const fixed = bus.validate(plan);
    if (!bus.isFixed(fixed)) throw new Error("Nur ein V2-Festplan des DP-Runners ist zulässig.");
    return { format: FORMAT, version: 1, plan: fixed, project: hmi.snapshotProject(project), links: [] };
  }

  function validate(doc) {
    const { record, list, integer } = hmi.fields;
    const source = record(doc, ["format", "version", "plan", "project", "links"], "Kanalzuordnung");
    if (source.format !== FORMAT || source.version !== 1) {
      throw new Error("Erwartet wird eine Kanalzuordnung sentinel-runner-map, Version 1.");
    }
    const result = create(source.plan, source.project);
    const stations = new Set(result.plan.stations.map(({ id }) => id));
    const symbols = new Map(result.project.symbols.map(({ name, port }) => [name, port]));
    const assigned = new Set(), occupied = new Set();
    result.links = list(source.links, 0, 256, "Bindungen", (entry, i) => {
      const label = "Bindung " + (i + 1);
      const link = record(entry, ["stationId", "port", "bit", "symbol"], label);
      const { stationId, port, symbol } = link;
      const bit = integer(link.bit, 0, 15, label + ": Bit");
      if (!stations.has(stationId)) throw new Error(label + ": Stations-ID fehlt im Busplan.");
      if (!symbols.has(symbol)) throw new Error(label + ": unbekanntes Symbol oder falsche Schreibweise.");
      if (symbols.get(symbol) !== port) throw new Error(label + ": Richtung passt nicht zum Symbol.");
      const endpoint = stationId + "/" + port + bit;
      if (occupied.has(endpoint)) throw new Error(label + ": Kanal ist bereits belegt.");
      if (assigned.has(symbol)) throw new Error(label + ": Symbol ist bereits zugeordnet.");
      occupied.add(endpoint);
      assigned.add(symbol);
      return { stationId, port, bit, symbol };
    });
    return result;
  }

  function channels(doc, stationId) {
    const { plan, links } = validate(doc);
    const station = plan.stations.find(({ id }) => id === stationId);
    if (!station) throw new Error("Stations-ID fehlt im Busplan.");
    const bindings = new Map(links.filter((link) => link.stationId === stationId)
      .map(({ port, bit, symbol }) => [port + bit, symbol]));
    return ["I", "Q"].flatMap((port) => Array.from({ length: 16 }, (_, bit) => ({
      stationId, address: station.address, port, bit, symbol: bindings.get(port + bit) ?? null,
    })));
  }

  function encode(doc) {
    const text = JSON.stringify(validate(doc));
    if (new TextEncoder().encode(text).byteLength > MAX_BYTES) throw new Error(sizeMessage);
    return text;
  }

  function decode(bytes, plan, project) {
    const current = create(plan, project);
    const parsed = bus.readStrictJson(bytes, { maxBytes: MAX_BYTES, maxDepth: 7,
      subject: "Kanalentwurf", file: "Kanalzuordnungsdatei", sizeMessage });
    const result = validate(parsed);
    // Beide Validatoren konstruieren dieselbe Feldreihenfolge. Listen bleiben geordnet.
    if (JSON.stringify(result.plan) !== JSON.stringify(current.plan)) {
      throw new Error("Der Busplan der Datei weicht vom aktuellen Festplan ab.");
    }
    if (JSON.stringify(result.project) !== JSON.stringify(current.project)) {
      throw new Error("Der ST-Entwurf der Datei weicht vom aktuellen Entwurf ab.");
    }
    return result;
  }

  const api = Object.freeze({ MAX_BYTES, create, validate, encode, decode, channels });
  if (commonJS) module.exports = api;
  if (typeof window !== "undefined") window.SentinelRunnerMap = api;
})();
