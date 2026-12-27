// Getrennte lokale Profilquelle, keine E/A- oder Programmbrücke zum laufenden Simulator.
(() => {
  "use strict";
  const limit = 65536;
  const sizeError = "Das Mischprofil darf höchstens 64 KiB groß sein.";
  const address = value => Number.isInteger(value) && value >= 0 && value <= 125;
  const word = value => Number.isInteger(value) && value >= 0 && value <= 65535;
  const bytes = text => new TextEncoder().encode(text);
  const zeros = ident => ident === 21 ? "00000000" : "0000";
  const keys = (value, names) => value && typeof value === "object" && !Array.isArray(value)
    && Object.keys(value).length === names.length && names.every(name => Object.hasOwn(value, name));

  function encode(doc) {
    if (!keys(doc, ["format", "version", "master", "stations", "program"])
        || doc.format !== "sentinel-dp-shadow" || doc.version !== 1 || typeof doc.program !== "string"
        || /[\uD800-\uDFFF]/u.test(doc.program)) throw Error("Ungültiges ST-Mischprofil.");
    if (!address(doc.master)) throw Error("Masteradresse von 0 bis 125 angeben.");
    if (!Array.isArray(doc.stations) || !doc.stations.length || doc.stations.length > 32)
      throw Error("1 bis 32 Stationen erforderlich.");
    const seen = new Set([doc.master]);
    for (const [index, row] of doc.stations.entries()) {
      if (!keys(row, ["address", "ident"]) || !address(row.address) || ![21, 23].includes(row.ident))
        throw Error("Station " + (index + 1) + ": Adresse oder Typ ungültig.");
      if (seen.has(row.address)) throw Error("Adresse " + row.address + " ist bereits belegt (Master oder Station).");
      seen.add(row.address);
    }
    const raw = JSON.stringify(doc);
    if (bytes(raw).length > limit) throw Error(sizeError);
    return raw;
  }

  function decode(raw, bus) {
    const doc = bus.readStrictJson(raw, { maxBytes: limit, maxDepth: 3, subject: "Mischprofil",
      file: "Profildatei", sizeMessage: sizeError, integerSyntax: true });
    encode(doc);
    return doc;
  }

  function results(data, doc, inputs) {
    const invalid = () => { throw Error("Die Prüfantwort passt nicht zum Mischprofil."); };
    if (!keys(data, ["master", "stations"]) || data.master !== doc.master
        || !Array.isArray(data.stations) || data.stations.length !== doc.stations.length) invalid();
    const isZero = inputs.every(value => /^0+$/.test(value));
    const lines = [];
    let warning = false;
    for (const [i, row] of data.stations.entries()) {
      const expected = doc.stations[i];
      if (!keys(row, ["address", "ident", "input", "computed", "at_zero"])
          || row.address !== expected.address || row.ident !== expected.ident
          || row.input !== inputs[i].toLowerCase()) invalid();
      const label = "S" + row.address + " · E " + row.input.toUpperCase();
      if (row.ident === 21) {
        if (row.computed !== null || row.at_zero !== null) invalid();
        lines.push(label + " · keine Ausgänge");
      } else {
        if (!word(row.computed) || !word(row.at_zero) || (isZero && row.computed !== row.at_zero)) invalid();
        warning ||= row.at_zero !== 0;
        lines.push(label + " · berechnet " + row.computed + " · bei Eingängen 0: " + row.at_zero);
      }
    }
    return { lines, warning };
  }

  async function compareReceipt(text, doc, subtle) {
    const invalid = () => { throw Error("Vollständige Vergleichszeile eines Mischprofil-Prüflaufs erforderlich."); };
    if (typeof text !== "string" || text.length > 220) invalid();
    const match = /^SENTINEL-MISCHLAUF 1 ([0-9a-f]{16}) (-|[0-9a-f]{32}) ([1-9]\d{0,2}) ([0-9a-f]{64}) ([0-9a-f]{64})(?:\r?\n)?$/.exec(text);
    if (!match || Number(match[3]) > 256) invalid();
    if (!subtle?.digest) throw Error("Kein lokales SHA-256 verfügbar. Vergleich benötigt einen sicheren Browserkontext.");
    const [, run, installation, rounds, source, target] = match;
    const profile = encode(doc);
    // Feldreihenfolge wie canonical_json in runner_service.py (sortierte Schlüssel).
    const canonical = JSON.stringify({ format: doc.format, master: doc.master, program: doc.program,
      stations: doc.stations.map(({address, ident}) => ({address, ident})), version: doc.version });
    const hash = async raw => {
      const digest = new Uint8Array(await subtle.digest("SHA-256", bytes(raw)));
      if (digest.length !== 32) throw Error("Lokaler Vergleich fehlgeschlagen.");
      return Array.from(digest, b => b.toString(16).padStart(2, "0")).join("");
    };
    const [download, plan] = await Promise.all([hash(profile), hash(canonical)]);
    if (download === source && plan !== target) throw Error("Widersprüchliche Vergleichszeile.");
    if (plan === target && doc.stations.length > 3) invalid();
    return { run, installation, rounds: Number(rounds), sameBytes: download === source, samePlan: plan === target };
  }

  function mount(root, bus, browser) {
    if (!bus?.readStrictJson) return;
    const document = root.ownerDocument;
    const get = id => root.querySelector("#mp-" + id);
    const el = (tag, text) => {
      const node = document.createElement(tag);
      if (text !== undefined) node.textContent = text;
      return node;
    };
    const master = get("master"), program = get("program"), list = get("stations");
    const status = get("status"), result = get("result"), file = get("file");
    const add = get("add"), save = get("save"), check = get("check");
    const receipt = get("receipt"), compare = get("compare"), comparison = get("comparison");
    const rows = [];
    let generation = 0, dirty = false, confirming = false;
    let comparisonId = 0;

    function clearComparison() {
      comparisonId++;
      comparison.dataset.error = "false";
      comparison.textContent = "Kein Lauf verglichen.";
      compare.disabled = !rows.length || !receipt.value;
    }

    function say(text, error = false) {
      status.dataset.error = String(error);
      status.textContent = text;
    }
    function clear() {
      generation++;
      clearComparison();
      result.replaceChildren();
      result.hidden = true;
      save.disabled = check.disabled = !rows.length;
      add.disabled = rows.length >= 32;
    }
    function edited() {
      clear();
      dirty = true;
      say("Entwurf geändert · nicht geprüft.");
    }
    function confirm(message) {
      if (confirming) return false;
      const before = generation;
      confirming = true;
      try { return browser.confirm(message) && generation === before; }
      finally { confirming = false; }
    }
    function append(station) {
      const group = el("div");
      group.className = "mp-row";
      const field = (title, control) => {
        const label = el("label", title);
        label.append(control);
        group.append(label);
        return control;
      };
      const addr = field("Adresse", el("input"));
      addr.inputMode = "numeric";
      addr.value = station?.address ?? "";
      const type = field("Bauart", el("select"));
      for (const [ident, name] of [[23, "0x0017 · 16 DI / 16 DO"], [21, "0x0015 · 32 DI"]]) {
        const option = el("option", name);
        option.value = String(ident);
        type.append(option);
      }
      type.value = station?.ident ?? 23;
      const input = field("Prüfbytes", el("input"));
      input.spellcheck = false;
      input.value = zeros(Number(type.value));
      const remove = el("button", "Entfernen");
      remove.type = "button";
      group.append(remove);
      const row = { addr, type, input };
      const reset = () => { input.value = zeros(Number(type.value)); edited(); };
      addr.addEventListener("input", reset);
      type.addEventListener("change", reset);
      input.addEventListener("input", edited);
      remove.addEventListener("click", () => {
        if (!rows.includes(row) || !confirm("Station mit ihren Prüfbytes entfernen? ST bleibt unverändert.")) return;
        const index = rows.indexOf(row);
        rows.splice(index, 1);
        group.remove();
        edited();
        (rows[index]?.addr ?? add).focus();
      });
      list.append(group);
      rows.push(row);
      return addr;
    }
    const number = node => /^(0|[1-9]\d{0,2})$/.test(node.value) ? Number(node.value) : null;
    function snapshot() {
      const doc = { format: "sentinel-dp-shadow", version: 1, master: number(master),
        stations: rows.map(r => ({ address: number(r.addr), ident: Number(r.type.value) })), program: program.value };
      return { doc, profile: encode(doc), inputs: rows.map(r => r.input.value) };
    }
    function replace(doc) {
      if (!confirm("Lokalen Entwurf und Prüfbytes ersetzen? Master " + doc.master + " · "
          + doc.stations.map(s => "S" + s.address + (s.ident === 21 ? " (32 DI)" : " (16 DI/DO)")).join(", ")
          + ". ST wird nicht ausgeführt.")) return say("Nicht übernommen.");
      master.value = doc.master;
      program.value = doc.program.replace(/\r\n?/g, "\n");
      list.replaceChildren();
      rows.length = 0;
      doc.stations.forEach(append);
      dirty = false;
      clear();
      say("Profil geladen · ST noch nicht geprüft. Alle Prüfbytes sind 0.");
      master.focus();
    }
    receipt.disabled = false;
    receipt.addEventListener("input", clearComparison);
    compare.addEventListener("click", async () => {
      if (compare.disabled || confirming) return;
      const id = ++comparisonId, text = receipt.value;
      comparison.dataset.error = "false";
      comparison.textContent = "Vergleich läuft …";
      comparison.focus();
      compare.disabled = true;
      try {
        const {doc, profile} = snapshot();
        const result = await compareReceipt(text, doc, browser.crypto?.subtle);
        if (id !== comparisonId) return;
        if (text !== receipt.value || profile !== snapshot().profile) return clearComparison();
        const stand = result.installation === "-" ? "Dateiaufruf" : "RAM-Stand " + result.installation;
        comparison.dataset.error = String(!result.samePlan);
        comparison.textContent = "Historischer Vergleich · kein Online-Status\nLauf " + result.run +
          " · " + stand + " · Rechenrunden: " + result.rounds +
          "\nPlan und ST: " + (result.samePlan ? "gleich" : "abweichend") +
          "\nAktueller Download gegenüber Laufdatei: " + (result.sameBytes ? "bytegleich" : "abweichend");
      } catch (error) {
        if (id !== comparisonId) return;
        comparison.dataset.error = "true";
        comparison.textContent = error.message || "Vergleich fehlgeschlagen.";
      } finally {
        if (id === comparisonId) compare.disabled = !rows.length || !receipt.value;
      }
    });
    master.addEventListener("input", edited);
    program.addEventListener("input", edited);
    add.addEventListener("click", () => {
      if (rows.length >= 32) return;
      append().focus();
      edited();
    });
    get("example").addEventListener("click", () => {
      clear();
      replace({ master: 0, stations: [{ address: 5, ident: 23 }, { address: 6, ident: 23 }, { address: 7, ident: 21 }],
        program: "S5.Q15 := S7.I31 AND S6.I0;\nS6.Q0 := S7.I0;" });
    });
    get("choose").addEventListener("click", () => {
      clear();
      file.value = "";
      say("Profildatei auswählen · bisheriger Entwurf bleibt bis zur Bestätigung erhalten.");
      file.click();
    });
    file.addEventListener("change", async () => {
      clear();
      const start = generation;
      const item = file.files?.[0];
      if (!item) return;
      say("Profildatei wird gelesen …");
      try {
        if (item.size > limit) throw Error(sizeError);
        const raw = new Uint8Array(await item.arrayBuffer());
        if (start === generation) replace(decode(raw, bus));
      } catch (error) {
        if (start === generation) say(error.message, true);
      }
    });
    save.addEventListener("click", () => {
      clear();
      try {
        const { profile } = snapshot();
        const link = el("a");
        link.download = "sentinel.shadow.json";
        const url = browser.URL.createObjectURL(new browser.Blob([profile], { type: "application/json" }));
        link.href = url;
        try { link.click(); }
        finally { browser.setTimeout(() => browser.URL.revokeObjectURL(url), 30000); }
        say("Download angefordert · Speicherung kontrollieren. ST nicht geprüft.");
      } catch (error) { say(error.message, true); }
    });
    check.addEventListener("click", async () => {
      if (confirming || check.disabled) return;
      clear();
      const start = generation;
      try {
        const { doc, profile, inputs } = snapshot();
        const samples = inputs.map((text, i) => {
          const station = doc.stations[i];
          if (text.length !== zeros(station.ident).length || !/^[0-9a-f]+$/i.test(text))
            throw Error("S" + station.address + ": " + zeros(station.ident).length + " Hexziffern erforderlich.");
          return "S" + station.address + ":" + text;
        });
        if (!confirm("Vollständiges Mischprofil mit ST und Prüfbytes an den Simulatorserver dieser Seite senden? Kein Buszugriff.")) {
          if (start === generation) say("Prüfung abgebrochen.");
          return;
        }
        say("Beispielrunde wird geprüft …");
        status.focus();
        check.disabled = true;
        const response = await browser.fetch("/api/profile-check", { method: "POST", mode: "same-origin",
          redirect: "error", cache: "no-store", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ profile, inputs: samples }), signal: browser.AbortSignal.timeout(6000) });
        if (start !== generation) return;
        const data = await response.json();
        if (start !== generation) return;
        const current = snapshot();
        if (profile !== current.profile || inputs.some((text, i) => text !== current.inputs[i]))
          return edited();
        if (!response.ok) throw Error(typeof data?.error === "string" ? data.error : "Prüfung abgelehnt.");
        const { lines, warning } = results(data, doc, inputs);
        result.replaceChildren(...lines.map(text => el("p", text)));
        result.hidden = false;
        say(warning ? "Warnung: Bei Eingängen 0 wären Ausgänge EIN." : "Beispielrunde berechnet · keine Buswerte.", warning);
      } catch (error) {
        if (start === generation) say(error.message || "Prüfung fehlgeschlagen.", true);
      } finally {
        if (start === generation) check.disabled = !rows.length;
      }
    });
    browser.addEventListener("beforeunload", event => {
      if (dirty) { event.preventDefault(); event.returnValue = ""; }
    });
    for (const id of ["master", "program", "example", "choose", "file"]) get(id).disabled = false;
    clear();
    say("Leerer Entwurf. Beispiel laden oder Master und Stationen eintragen.");
  }

  const api = Object.freeze({ encode, decode, results, compareReceipt, mount });
  if (typeof module === "object" && module.exports) module.exports = api;
  else {
    const root = document.getElementById("dp-profile");
    if (root) mount(root, window.SentinelBusPlan, window);
  }
})();
