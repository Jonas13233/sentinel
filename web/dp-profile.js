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

  function receiptFields(text) {
    const invalid = () => { throw Error("Vollständige Vergleichszeile eines Mischprofil-Prüflaufs erforderlich."); };
    if (typeof text !== "string" || text.length > 285) invalid();
    const match = /^SENTINEL-MISCHLAUF ([12]) ([0-9a-f]{16}) (-|[0-9a-f]{32}) ([1-9]\d{0,2}) ([0-9a-f]{64}) ([0-9a-f]{64})(?: ([0-9a-f]{64}))?(?:\r?\n)?$/.exec(text);
    if (!match) invalid();
    const [, version, run, installation, rounds, source, target, checksum] = match;
    if (Number(rounds) > 256 || (version === "2") !== Boolean(checksum)) invalid();
    const receipt = {run, installation, rounds: Number(rounds), source, target};
    if (checksum) receipt.checksum = checksum;
    return receipt;
  }

  async function compareReceipt(text, doc, subtle) {
    const {source, target, ...receipt} = receiptFields(text);
    const result = await compareHashes(doc, source, target, subtle);
    if (result.samePlan && doc.stations.length > 3)
      throw Error("Vollständige Vergleichszeile eines Mischprofil-Prüflaufs erforderlich.");
    return { ...receipt, ...result };
  }

  function canonicalProfile(doc) {
    // Feldreihenfolge wie canonical_json in runner_service.py (sortierte Schlüssel).
    return JSON.stringify({ format: doc.format, master: doc.master, program: doc.program,
      stations: doc.stations.map(({address, ident}) => ({address, ident})), version: doc.version });
  }

  // Nur der bytegenaue kanonische Export ist als Grafikpaketziel zulässig.
  // Keine Prüfung oder Ausführung des ST-Programms im Browser.
  function recordedExport(raw, bus, line, digest) {
    const doc = decode(raw, bus);
    const receipt = receiptFields(line);
    if (receipt.source !== digest || receipt.target !== digest ||
        canonicalProfile(doc) !== new TextDecoder("utf-8", {fatal:true, ignoreBOM:true}).decode(raw))
      throw Error("Laufzeile und ST-Export passen nicht zusammen.");
    return {doc, receipt};
  }

  async function originalProfile(raw, bus, line, subtle) {
    const doc = decode(raw, bus);
    const receipt = receiptFields(line);
    if (!receipt.checksum || !doc.program.trim() ||
        await hash(raw, subtle) !== receipt.source || await hash(canonicalProfile(doc), subtle) !== receipt.target)
      throw Error("V2-Laufzeile und ST-Original stimmen nicht überein.");
    return {doc, receipt};
  }

  async function compareStand(text, doc, subtle) {
    const match = typeof text === "string" && text.length <= 190 &&
      /^SENTINEL-MISCHSTAND 1 ([0-9a-f]{32}) ([0-9a-f]{64}) ([0-9a-f]{64})(?:\r?\n)?$/.exec(text);
    if (!match) throw Error("Vollständige Vergleichszeile der STOP-Konsole erforderlich.");
    const [, installation, source, target] = match;
    return { installation, ...await compareHashes(doc, source, target, subtle) };
  }

  // Bestehende stand-Ausgabe des Dienstes, kein weiterer Befehl im Busbetrieb.
  // Das Alter galt bei der Ausgabe. Eine Kopie kann nie Aktualität bestätigen.
  async function compareService(text, doc, subtle) {
    const invalid = () => { throw Error("Vollständige Momentaufnahme eines damals frischen Dienstscans erforderlich."); };
    if (typeof text !== "string" || text.length > 512) invalid();
    const parts = text.replace(/\r?\n$/, "").split(" · ");
    if (parts.length !== 10 || parts[0] !== "Momentaufnahme" || parts[5] !== "Nullprüfbetrieb"
        || parts[9] !== "keine AUS-Bestätigung") invalid();
    const run = /^Lauf ([0-9a-f]{16})$/.exec(parts[1])?.[1];
    const installation = /^RAM-Stand ([0-9a-f]{32})$/.exec(parts[2])?.[1];
    const source = /^Datei SHA-256: ([0-9a-f]{64})$/.exec(parts[3])?.[1];
    const target = /^Plan und ST SHA-256: ([0-9a-f]{64})$/.exec(parts[4])?.[1];
    const counts = /^([1-9]\d{0,2})\/([1-9]\d{0,2}) Scans$/.exec(parts[6]);
    if (!run || !installation || !source || !target || !counts) invalid();
    const scans = Number(counts[1]), rounds = Number(counts[2]);
    const ms = /^(?:0|[1-9]\d?|[12]\d\d)\.\d{6}$/;
    const age = /^letzter Scanstart vor (\S+) ms$/.exec(parts[7])?.[1];
    if (scans > rounds || rounds > 256 || !ms.test(age)) invalid();
    if (scans === 1) {
      if (parts[8] !== "noch kein Startabstand") invalid();
    } else {
      const times = /^Startabstände bisher Min\/Mittel\/Max \[ms\]: (\S+) \/ (\S+) \/ (\S+)$/.exec(parts[8]);
      if (!times || !times.slice(1).every(value => ms.test(value))) invalid();
      const [min, mean, max] = times.slice(1).map(value => Number(value.replace(".", "")));
      // Auf ganze ns gerundetes Mittel; Minimum und Maximum müssen beide vorkommen.
      const n = scans - 1, total = mean * n, tolerance = Math.floor(n / 2);
      const lower = Math.max(total - tolerance, (n - 1) * min + max);
      const upper = Math.min(total + tolerance, (n - 1) * max + min);
      if (min > mean || mean > max || lower > upper || lower >= 1e10) invalid();
    }
    const result = await compareHashes(doc, source, target, subtle);
    if (result.samePlan && doc.stations.length > 3) invalid();
    return { run, installation, scans, rounds, ...result };
  }

  async function compareDiagnosis(text, doc, subtle) {
    const invalid = () => { throw Error("Vollständige Vergleichszeile des Typabgleichs erforderlich."); };
    if (typeof text !== "string" || text.length > 1200) invalid();
    const [format, version, source, target, ...fields] = text.replace(/\r?\n$/, "").split(" ");
    const digest = value => /^[0-9a-f]{64}$/.test(value);
    if (format !== "SENTINEL-MISCHDIAG" || version !== "1" || !digest(source) || !digest(target)) invalid();
    const result = await compareHashes(doc, source, target, subtle);
    if (!result.samePlan) throw Error("Plan oder ST weichen vom Typabgleich ab. Keine Stationszuordnung.");
    if (fields.length !== doc.stations.length) invalid();

    function reading(value) {
      if (value === "-") return null;
      if (!/^[0-9A-F]{12}$/.test(value)) invalid();
      const [a, b, c, master, hi, lo] = value.match(/../g).map(s => parseInt(s, 16));
      const ident = hi * 256 + lo;
      // Wie _DiagnosticLink._diag und _ProfileLink.identify: kein Teilbefund bei Fremdbindung.
      if (!(b & 4) || (a & 128) || (master !== 255 && master !== doc.master)
          || !ident || ident === 65535) invalid();
      return {ident, master, status: [a, b, c]};
    }

    const stations = doc.stations.map(({address, ident}, i) => {
      const prefix = "S" + address + "=";
      if (!fields[i].startsWith(prefix)) invalid();
      const windows = fields[i].slice(prefix.length).split("/");
      if (windows.length !== 2) invalid();
      const seen = windows.map(reading);
      const ids = new Set(seen.filter(Boolean).map(r => r.ident));
      const matches = !seen.includes(null) && ids.size === 1 && ids.has(ident);
      const verdict = !ids.size ? "Keine Antwort" : ids.size > 1 ? "Wechselnde Identnummer"
        : !ids.has(ident) ? "Abweichende Identnummer" : !matches ? "Nur eine passende Beobachtung"
        : "Identnummer in beiden Antwortfenstern passend";
      return {address, ident, seen, matches, verdict};
    });
    return { ...result, stations };
  }

  async function hash(raw, subtle) {
    const digest = new Uint8Array(await subtle.digest("SHA-256", typeof raw === "string" ? bytes(raw) : raw));
    if (digest.length !== 32) throw Error("Lokaler Vergleich fehlgeschlagen.");
    return Array.from(digest, b => b.toString(16).padStart(2, "0")).join("");
  }

  async function compareHashes(doc, source, target, subtle) {
    if (!subtle?.digest) throw Error("Kein lokales SHA-256 verfügbar. Vergleich benötigt einen sicheren Browserkontext.");
    const profile = encode(doc);
    const canonical = canonicalProfile(doc);
    const [download, plan] = await Promise.all([hash(profile, subtle), hash(canonical, subtle)]);
    if (download === source && plan !== target) throw Error("Widersprüchliche Vergleichszeile.");
    return { sameBytes: download === source, samePlan: plan === target };
  }

  function directLink(doc, from, input, to, output) {
    encode(doc);
    const source = doc.stations.find(s => s.address === from);
    const target = doc.stations.find(s => s.address === to);
    if (!source || target?.ident !== 23 || !Number.isInteger(input) || input < 0
        || input >= (source.ident === 21 ? 32 : 16) || !Number.isInteger(output) || output < 0 || output > 15)
      throw Error("Gültigen Ein- und Ausgang auswählen.");
    const line = "S" + to + ".Q" + output + " := S" + from + ".I" + input + ";";
    const separator = doc.program && !doc.program.endsWith("\n") ? "\n" : "";
    const candidate = { ...doc, program: doc.program + separator + line };
    const profile = encode(candidate);
    const inputs = doc.stations.map(s => {
      const zero = zeros(s.ident);
      if (s !== source) return zero;
      const start = 2 * Math.floor(input / 8);
      const hex = (1 << (input % 8)).toString(16).padStart(2, "0");
      return zero.slice(0, start) + hex + zero.slice(start + 2);
    });
    return { line, candidate, profile, inputs, to, output };
  }

  function usageRows(data, doc) {
    const invalid = () => { throw Error("Die Kanalbelegung passt nicht zum Mischprofil."); };
    if (!keys(data, ["master", "stations"]) || data.master !== doc.master
        || !Array.isArray(data.stations) || data.stations.length !== doc.stations.length) invalid();
    const bits = (mask, width) => {
      if (!Number.isInteger(mask) || mask < 0 || mask >= 2 ** width) invalid();
      return Array.from({ length: width }, (_, index) => Boolean((mask >>> index) & 1));
    };
    const rows = doc.stations.map(({address, ident}, i) => {
      const row = data.stations[i];
      if (!keys(row, ["address", "ident", "read_mask", "write_mask"])
          || row.address !== address || row.ident !== ident || (ident === 21 && row.write_mask !== null)) invalid();
      return { address, inputs: bits(row.read_mask, ident === 21 ? 32 : 16),
        outputs: ident === 21 ? [] : bits(row.write_mask, 16) };
    });
    if (!rows.some(row => row.outputs.includes(true))) invalid();
    return rows;
  }

  function ranges(port, bits, used) {
    const groups = [];
    for (let i = 0; i < bits.length; i++) {
      if (bits[i] !== used) continue;
      const start = i;
      while (bits[i + 1] === used) i++;
      groups.push(port + start + (i === start ? "" : "–" + port + i));
    }
    return groups.join(", ") || "keine";
  }

  // Der Dienst meldet nur Zwischenstände. Den Bezug zum Entwurf bis zur
  // Anzeige prüfen; weder eine neue Abfrage noch dieselbe Runde erneuert sie.
  function watchPanel(get, browser, document, read, bus, subject = "Entwurf", revision = null) {
    // Gleiche Fristen und Abbruchregeln, aber nie von der Antwort auf den Modus schließen.
    const path = revision ? "/api/shadow-revision" : "/api/shadow-status";
    const field = revision ? "same_revision" : "same_file";
    const startLabel = revision ? "Revisionsstand abfragen" : "Stand abfragen";
    const button = get("watch-toggle"), state = get("watch-state"), view = get("watch-result");
    const info = get("watch-info"), plan = get("watch-plan"), file = get("watch-file");
    const expired = "Stand nicht mehr frisch. Abfrage beendet.";
    const rejected = "Zwischenstand nicht bestätigt. Abfrage beendet.";
    let active = null;

    function say(text, error = false) {
      state.dataset.error = String(error);
      state.textContent = text;
    }
    function end(text, error = true) {
      const job = active;
      active = null;
      view.hidden = true;
      info.textContent = plan.textContent = file.textContent = "";
      button.textContent = startLabel;
      say(text, error);
      if (job) {
        browser.clearTimeout(job.expiry);
        browser.clearTimeout(job.next);
        if (job.frame !== undefined) browser.cancelAnimationFrame?.(job.frame);
        job.controller.abort();
      }
    }
    function time(job) {
      const now = browser.performance.now(), wall = browser.Date.now();
      if (!Number.isFinite(now) || now < 0 || !Number.isSafeInteger(wall) || wall < 0
          || now < job.now || wall < job.wall) throw Error("Zeitbasis ungültig.");
      // Erst relativ zum Start rechnen: Beim Unix-Zeitstempel gingen
      // Restfristen von wenigen Nanosekunden durch Rundung verloren.
      job.origin ??= [now, wall];
      job.now = now;
      job.wall = wall;
      return [now - job.origin[0], wall - job.origin[1]];
    }
    function remaining(until, [now, wall]) {
      return Math.min(until[0] - now, until[1] - wall);
    }
    function guard(job, schedule = true) {
      if (job !== active) return false;
      if (document.hidden || (revision ? !revision.matches(job.profile, read()) : job.profile !== read())) {
        end(subject + " oder Ansicht geändert. Abfrage beendet.");
        return false;
      }
      const stamp = time(job);
      const left = Math.min(remaining(job.limit, stamp), remaining(job.request, stamp),
        remaining(job.valid, stamp));
      // Beim Revisionsvergleich keine Restfrist auf eine spätere Millisekunde aufrunden.
      const delay = revision ? Math.floor(left) : Math.ceil(left);
      if (delay <= 0) {
        end(remaining(job.limit, stamp) <= 0 ? "Abfrage nach 15 Sekunden beendet." : expired);
        return false;
      }
      if (!schedule) return true;
      browser.clearTimeout(job.expiry);
      job.expiry = browser.setTimeout(() => {
        try { guard(job); }
        catch { if (job === active) end(rejected); }
      }, delay);
      return true;
    }
    // Timer können sich verzögern. Auch vor dem nächsten Bild prüfen, ohne
    // die Frist zu erneuern oder eine weitere Serverabfrage zu starten.
    function beforePaint(job) {
      try {
        if (guard(job, false)) job.frame = browser.requestAnimationFrame(() => beforePaint(job));
      } catch { if (job === active) end(rejected); }
    }
    function accept(job, data, start) {
      if (!keys(data, ["run", "phase", "scans", "rounds", "age_ns", field, "same_plan"])
          || typeof data.run !== "string" || !/^[0-9a-f]{16}$/.test(data.run) || data.phase !== "NULL"
          || !Number.isInteger(data.scans) || !Number.isInteger(data.rounds)
          || data.scans < 1 || data.scans >= data.rounds || data.rounds > 256
          || !Number.isInteger(data.age_ns) || data.age_ns < 0 || data.age_ns >= 300000000
          || typeof data[field] !== "boolean" || typeof data.same_plan !== "boolean"
          || (data[field] && !data.same_plan)) throw Error();
      const last = job.last;
      if (last && (last.run !== data.run || last.rounds !== data.rounds || last.scans > data.scans
          || last[field] !== data[field] || last.same_plan !== data.same_plan
          || (last.scans === data.scans && last.age_ns > data.age_ns))) throw Error();
      const ttl = 300 - data.age_ns / 1e6;
      job.valid = start.map((t, i) => last?.scans === data.scans
        ? Math.min(job.valid[i], t + ttl) : t + ttl);
      job.last = data;
      if (!guard(job)) return;
      if (!last) {
        const match = revision ? (data[field] ? "Revision gleich. " : "Revision abweichend. ") : "";
        say(match + "Momentaufnahme aus dem Nullprüfbetrieb · Abfrage läuft.");
        if (browser.requestAnimationFrame) job.frame = browser.requestAnimationFrame(() => beforePaint(job));
      }
      info.textContent = "Lauf " + data.run + " · " + data.scans + " von " + data.rounds + " Scans";
      plan.dataset.equal = String(data.same_plan);
      plan.textContent = "Plan und ST: " + (data.same_plan ? "gleich" : "abweichend") + " · Dienst ↔ " + subject;
      file.dataset.equal = String(data[field]);
      file.textContent = (revision ? job.label : "Dateibytes") + ": " + (data[field] ? "gleich" : "abweichend")
        + (revision ? " · Dienst ↔ Sollrevision" : " · Dienst ↔ Serverreferenz");
      view.hidden = false;
    }
    async function poll(job) {
      try {
        if (!guard(job)) return;
        const start = time(job);
        job.request = start.map(t => t + 300);
        if (!guard(job)) return;
        const response = await browser.fetch(path, {
          method: "POST", mode: "same-origin", cache: "no-store", redirect: "error",
          headers: {"Content-Type": "application/json"}, body: job.body, signal: job.controller.signal,
        });
        if (!guard(job)) return;
        if (response.status === 503 && !job.last) {
          await response.arrayBuffer();
          if (!guard(job)) return;
          if (!job.waiting) say("Warte auf einen frischen Zwischenstand …");
          job.waiting = true;
        } else if (response.status === 200 && response.ok) {
          const raw = new Uint8Array(await response.arrayBuffer());
          const data = bus.readStrictJson(raw, {maxBytes: 512, maxDepth: 2, integerSyntax: true});
          if (!guard(job)) return;
          accept(job, data, start);
        } else {
          return end(response.status === 409 ? subject + " passt nicht zur Serverreferenz. Abfrage beendet."
            : response.status === 404 ? "Standkanal nicht freigeschaltet."
            : response.status === 403 ? "Lokale Abfrage nicht erlaubt." : rejected);
        }
        job.request = job.limit;
        if (guard(job)) job.next = browser.setTimeout(() => poll(job), 100);
      } catch {
        if (job === active) end(rejected);
      }
    }
    button.addEventListener("click", async () => {
      if (active) return end("Abfrage beendet.", false);
      const location = browser.location;
      if (location?.protocol !== "http:" || !["127.0.0.1", "localhost"].includes(location.hostname)
          || !browser.crypto?.subtle) return end("Nur im lokalen Engineering mit SHA-256 verfügbar.");
      let job;
      try {
        const profile = read();
        job = {profile, controller: new browser.AbortController(), now: 0, wall: 0};
        job.limit = job.request = job.valid = time(job).map(t => t + 15000);
        active = job;
        button.textContent = "Abfrage beenden";
        say(revision ? "Prüfe Originalrevision und Paket …" : "Prüfe Plan und ST …");
        if (!guard(job)) return;
        if (revision) {
          const {label, digest} = await revision.prepare(profile, browser.crypto.subtle);
          job.label = label;
          job.body = JSON.stringify({plan_sha256:digest, revision_sha256:profile.expected});
        } else {
          const digest = await hash(canonicalProfile(JSON.parse(profile)), browser.crypto.subtle);
          job.body = JSON.stringify({plan_sha256: digest});
        }
        if (job !== active) return;
        await poll(job);
      } catch {
        if (!job || job === active) end(revision ? "Originalrevision, Sollwert und Paket nicht bestätigt."
          : subject + " oder Prüfsumme nicht verfügbar.");
      }
    });
    function leave() {
      if (active) end("Ansicht oder Verbindung verlassen. Abfrage beendet.");
    }
    browser.addEventListener("pagehide", leave);
    browser.addEventListener("beforeunload", leave);
    browser.addEventListener("offline", leave);
    document.addEventListener?.("visibilitychange", () => { if (document.hidden) leave(); });
    return disabled => {
      if (active) end("Abfrage beendet.", false);
      else say("Keine Abfrage aktiv.");
      button.disabled = disabled;
    };
  }

  // Eigene Leseansicht: nur die ausdrücklich gelesene Kopie, keine
  // editierbaren Felder, keine Zeilenenden-Normalisierung im Textfeld.
  function mountReader(root, bus, browser) {
    if (!bus?.readStrictJson) return;
    const get = id => root.querySelector("#mp-" + id);
    const choose = get("choose"), file = get("file"), clear = get("clear");
    const status = get("status"), source = get("source");
    let selected = null, generation = 0;
    const resetWatch = watchPanel(get, browser, root.ownerDocument, () => {
      if (!selected) throw Error();
      return selected;
    }, bus, "Profil");

    function reset(message, error = false) {
      generation++;
      selected = null;
      resetWatch(true);
      file.value = "";
      clear.disabled = true;
      source.hidden = true;
      get("details").open = false;
      for (const id of ["name", "stations", "program", "digest", "plan-digest"]) get(id).textContent = "";
      status.dataset.error = String(error);
      status.textContent = message;
    }
    choose.addEventListener("click", () => {
      reset("Profil auswählen …");
      file.click();
    });
    file.addEventListener("cancel", () => reset("Keine Datei gewählt."));
    clear.addEventListener("click", () => {
      reset("Auswahl gelöscht.");
      choose.focus();
    });
    browser.addEventListener("pagehide", () => reset("Kein Profil gewählt."));
    file.addEventListener("change", async () => {
      const item = file.files?.length === 1 ? file.files[0] : null;
      reset("Kein Profil gewählt.");
      if (!item) return;
      const id = generation;
      clear.disabled = false;
      status.textContent = "Profil wird gelesen …";
      try {
        if (!browser.crypto?.subtle) return reset("SHA-256 ist nicht verfügbar.", true);
        if (item.size > limit) return reset(sizeError, true);
        const raw = new Uint8Array(await item.arrayBuffer());
        if (id !== generation) return;
        if (raw.length !== item.size) throw Error();
        const doc = decode(raw, bus);
        const [digest, plan] = await Promise.all([
          hash(raw, browser.crypto.subtle), hash(canonicalProfile(doc), browser.crypto.subtle),
        ]);
        if (id !== generation) return;
        get("name").textContent = item.name;
        get("stations").textContent = "Master " + doc.master + " · " + doc.stations.map(row =>
          "S" + row.address + (row.ident === 21 ? " (32 DI)" : " (16 DI/DO)")).join(" → ");
        get("program").textContent = doc.program;
        get("digest").textContent = digest;
        get("plan-digest").textContent = plan;
        selected = encode(doc);
        source.hidden = false;
        status.textContent = "Lokale Kopie geladen · ST nicht ausgeführt.";
        resetWatch(false);
      } catch {
        if (id === generation) reset("Mischprofil nicht lesbar oder ungültig.", true);
      }
    });
    reset("Kein Profil gewählt.");
    file.disabled = choose.disabled = false;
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
    const findings = get("findings");
    const usage = get("usage"), usageStatus = get("usage-status"), usageList = get("usage-list");
    const allocation = get("allocation");
    let usageId = 0, occupancy = null;
    const rows = [];
    let generation = 0, dirty = false, confirming = false;
    let comparisonId = 0;
    const listeners = new Set();
    let importing = false;
    const resetHistory = browser.SentinelProfileHistory?.mount(root, browser, snapshot, compareReceipt);
    const resetWatch = watchPanel(get, browser, document, () => {
      if (importing || confirming) throw Error();
      return encode(draft());
    }, bus);

    function clearComparison() {
      comparisonId++;
      findings.replaceChildren();
      comparison.dataset.error = "false";
      comparison.textContent = "Kein Vergleich durchgeführt.";
      compare.disabled = !rows.length || !receipt.value;
    }

    function say(text, error = false) {
      status.dataset.error = String(error);
      status.textContent = text;
    }
    function clear(loading = false, change) {
      generation++;
      importing = loading;
      resetWatch(loading || !rows.length);
      for (const listener of listeners) listener(change);
      resetHistory?.();
      clearComparison();
      clearUsage();
      resetLink();
      result.replaceChildren();
      result.hidden = true;
      save.disabled = check.disabled = !rows.length;
      add.disabled = rows.length >= 32;
    }
    function edited(change) {
      clear(false, change);
      dirty = true;
      say("Entwurf geändert · nicht geprüft.");
    }
    function confirm(message) {
      if (confirming) return false;
      // Modale Dialoge können die Frist-Timer des Dokuments anhalten.
      resetWatch(importing || !rows.length);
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
      input.addEventListener("input", () => edited("sample"));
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
    function draft() {
      return { format: "sentinel-dp-shadow", version: 1, master: number(master),
        stations: rows.map(r => ({ address: number(r.addr), ident: Number(r.type.value) })), program: program.value };
    }
    function snapshot() {
      const doc = draft();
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
      planKey = null;
      dirty = false;
      clear();
      const changed = program.value !== doc.program;
      say("Profil geladen · ST noch nicht geprüft. Alle Prüfbytes sind 0."
        + (changed ? " ST-Zeilenenden auf LF geändert. Der Planhash weicht von der Importdatei ab." : ""));
      master.focus();
    }
    const from = get("from"), to = get("to"), line = get("line"), linkStatus = get("link-status");
    const testLine = get("test-line"), appendLine = get("append");
    let planKey = null, linkId = 0, approved = null;
    const di = { select: from, grid: get("di"), port: "I", bit: null };
    const dout = { select: to, grid: get("do"), port: "Q", bit: null };

    function linkMessage(text, error = false) {
      linkStatus.dataset.error = String(error);
      linkStatus.textContent = text;
    }
    const topology = doc => JSON.stringify([doc.master, doc.stations]);
    function proposal() {
      if (!from.value || !to.value) throw Error("Beide Stationen auswählen.");
      const doc = draft();
      if (topology(doc) !== planKey || di.station !== from.value || dout.station !== to.value)
        throw Error("Stationsauswahl geändert. Stationen und Bits erneut auswählen.");
      return directLink(doc, Number(from.value), di.bit, Number(to.value), dout.bit);
    }
    function showAllocation() {
      allocation.hidden = true;
      allocation.textContent = "";
      if (!occupancy) return;
      if (occupancy.program !== program.value || occupancy.plan !== topology(draft())) return clearUsage();
      if (!line.textContent || di.station !== from.value || dout.station !== to.value) return;
      const read = occupancy.report.find(row => row.address === Number(from.value)).inputs[di.bit];
      const written = occupancy.report.find(row => row.address === Number(to.value)).outputs[dout.bit];
      allocation.textContent = "Im bisherigen ST: Eingang " + (read ? "gelesen" : "nicht gelesen") +
        " · Ausgang " + (written ? "bereits beschrieben. Kein zweiter Schreiber zulässig." : "nicht beschrieben.");
      allocation.dataset.error = String(written);
      allocation.hidden = false;
    }
    function updateLink() {
      linkId++;
      approved = null;
      appendLine.disabled = testLine.disabled = true;
      line.textContent = "";
      showAllocation();
      if (di.bit === null || dout.bit === null) {
        return linkMessage(to.disabled ? "Eine Station mit Ausgängen (0x0017) ist erforderlich."
          : "Eingangsbit und Ausgangsbit auswählen.");
      }
      try {
        line.textContent = proposal().line;
        showAllocation();
        linkMessage("Vorschlag · noch nicht geprüft oder angehängt.");
        testLine.disabled = false;
      } catch (error) { linkMessage(error.message, true); }
    }
    function resetLink() {
      let doc;
      try { doc = snapshot().doc; }
      catch (error) {
        planKey = null;
        for (const side of [di, dout]) {
          side.select.disabled = true;
          side.select.replaceChildren();
          side.grid.replaceChildren();
          side.bit = null;
        }
        updateLink();
        return linkMessage(error.message, true);
      }
      const key = topology(doc);
      if (key !== planKey) {
        planKey = key;
        for (const side of [di, dout]) {
          const placeholder = el("option", "Station wählen");
          placeholder.value = "";
          side.select.replaceChildren(placeholder);
          side.grid.replaceChildren();
          side.bit = null;
          for (const station of doc.stations) {
            if (side === dout && station.ident !== 23) continue;
            const option = el("option", "S" + station.address + " · " +
              (station.ident === 21 ? "32 DI" : "16 DI / 16 DO"));
            option.value = String(station.address);
            side.select.append(option);
          }
          side.select.disabled = side.select.children.length === 1;
        }
      }
      updateLink();
    }
    for (const side of [di, dout]) {
      side.select.addEventListener("change", () => {
        side.station = side.select.value;
        side.bit = null;
        side.grid.replaceChildren();
        const selected = rows.find(row => row.addr.value === side.select.value);
        if (selected && side.select.value) {
          const count = side === di && selected.type.value === "21" ? 32 : 16;
          for (let bit = 0; bit < count; bit++) {
            const button = el("button", side.port + bit);
            button.type = "button";
            button.setAttribute("aria-label", "S" + side.select.value + "." + button.textContent);
            button.setAttribute("aria-pressed", "false");
            button.addEventListener("click", () => {
              if (!side.grid.contains(button) || confirming) return;
              for (const item of side.grid.children) item.setAttribute("aria-pressed", String(item === button));
              side.bit = bit;
              updateLink();
            });
            side.grid.append(button);
          }
        }
        updateLink();
      });
    }
    function post(path, body) {
      return browser.fetch(path, { method: "POST", mode: "same-origin",
        redirect: "error", cache: "no-store", headers: { "Content-Type": "application/json" },
        body, signal: browser.AbortSignal.timeout(6000) });
    }
    const request = (profile, inputs) => post("/api/profile-check", JSON.stringify({ profile, inputs }));
    function clearUsage() {
      usageId++;
      occupancy = null;
      usageList.hidden = true;
      usageList.replaceChildren();
      usageStatus.dataset.error = "false";
      usageStatus.textContent = "Belegung im ST nicht geprüft. Keine Aussage über Verdrahtung oder Signalzustand.";
      usage.disabled = !rows.length;
      allocation.hidden = true;
      allocation.textContent = "";
    }
    usage.addEventListener("click", async () => {
      if (usage.disabled || confirming) return;
      clearUsage();
      const id = usageId;
      try {
        const {doc, profile} = snapshot();
        if (!confirm("Aktuelles Mischprofil mit ST zur Belegungsprüfung an den Simulatorserver dieser Seite senden? " +
            "Ohne Vorschlagszeile und Prüfbytes. Kein Scan oder Buszugriff.")) {
          if (id === usageId) usageStatus.textContent = "Belegungsprüfung abgebrochen.";
          return;
        }
        if (id !== usageId || snapshot().profile !== profile) return;
        usageStatus.textContent = "Kanalbelegung wird geprüft …";
        usageStatus.focus();
        usage.disabled = true;
        const response = await post("/api/profile-usage", profile);
        if (id !== usageId) return;
        const data = await response.json();
        if (id !== usageId) return;
        if (snapshot().profile !== profile) return edited();
        if (!response.ok) throw Error(typeof data?.error === "string" ? data.error : "Belegung nicht ermittelbar.");
        const report = usageRows(data, doc);
        const cards = report.map(({address, inputs, outputs}) => {
          const card = el("div");
          card.append(el("strong", "S" + address),
            el("p", "Gelesen: " + ranges("I", inputs, true)),
            el("p", "Nicht gelesen: " + ranges("I", inputs, false)));
          if (outputs.length) card.append(el("p", "Beschrieben: " + ranges("Q", outputs, true)),
            el("p", "Nicht beschrieben: " + ranges("Q", outputs, false)));
          else card.append(el("p", "Keine Ausgänge"));
          return card;
        });
        occupancy = { report, program: doc.program, plan: topology(doc) };
        showAllocation();
        usageList.replaceChildren(...cards);
        usageList.hidden = false;
        usageStatus.textContent = "Belegung im aktuellen ST · ohne Vorschlagszeile. Keine Verdrahtung oder Signalwerte.";
      } catch (error) {
        if (id !== usageId) return;
        clearUsage();
        usageStatus.dataset.error = "true";
        usageStatus.textContent = error.message || "Belegungsprüfung fehlgeschlagen.";
      } finally {
        if (id === usageId) usage.disabled = !rows.length;
      }
    });
    testLine.addEventListener("click", async () => {
      if (confirming || testLine.disabled) return;
      updateLink();
      const id = linkId;
      try {
        const job = proposal();
        if (!confirm("Vollständigen Entwurf mit zusätzlicher Zeile " + job.line +
          " und künstlichem Einzelbitbild an den Simulatorserver dieser Seite senden? Kein Buszugriff.")) {
          if (id === linkId) linkMessage("Prüfung abgebrochen. ST unverändert.");
          return;
        }
        if (id !== linkId) return;
        if (proposal().profile !== job.profile) return resetLink();
        linkMessage("Verbindung wird geprüft …");
        linkStatus.focus();
        testLine.disabled = true;
        const samples = job.inputs.map((value, i) => "S" + job.candidate.stations[i].address + ":" + value);
        const response = await request(job.profile, samples);
        if (id !== linkId) return;
        const data = await response.json();
        if (id !== linkId) return;
        if (proposal().profile !== job.profile) return resetLink();
        if (!response.ok) throw Error(typeof data?.error === "string" ? data.error : "Vorschlag abgelehnt.");
        const { warning } = results(data, job.candidate, job.inputs);
        const target = data.stations.find(s => s.address === job.to);
        const mask = 1 << job.output;
        if ((target.at_zero & mask) || !(target.computed & mask))
          throw Error("Zielbit folgt der Probe nicht. ST unverändert.");
        approved = job;
        appendLine.disabled = false;
        linkMessage("Zielbit bei Nullbild: 0 · beim gewählten Eingang: 1. Noch nicht angehängt." +
          (warning ? " Warnung: Andere Ausgänge wären bei Eingängen 0 EIN." : ""), warning);
      } catch (error) {
        if (id === linkId) linkMessage(error.message || "Prüfung fehlgeschlagen.", true);
      } finally {
        if (id === linkId) testLine.disabled = false;
      }
    });
    appendLine.addEventListener("click", () => {
      if (confirming || appendLine.disabled || !approved) return;
      try {
        if (proposal().profile !== approved.profile) return resetLink();
        program.value = approved.candidate.program;
        planKey = null;
        edited("program");
        linkMessage("ST-Zeile angehängt · nur im Entwurf, nicht installiert.");
        say("Verbindung an den ST-Entwurf angehängt. Manuelle Prüfbytes unverändert.");
        program.focus();
      } catch (error) { resetLink(); }
    });
    function showDiagnosis(result) {
      const hex = (n, width) => n.toString(16).toUpperCase().padStart(width, "0");
      const cards = result.stations.map(row => {
        const card = el("div");
        card.append(el("strong", "S" + row.address + " · Soll 0x" + hex(row.ident, 4) + " · " + row.verdict));
        card.dataset.error = String(!row.matches);
        row.seen.forEach((value, i) => {
          const label = "Fenster " + (i + 1) + ": ";
          if (!value) return card.append(el("p", label + "Timeout"));
          const {ident, master, status} = value;
          card.append(el("p", label + "0x" + hex(ident, 4) + " · Master "
            + (master === 255 ? "nicht zugeordnet" : master)
            + " · Status " + status.map(n => hex(n, 2)).join(" ")));
          for (const note of browser.SentinelDPDiagnosis.statusNotes(status)) card.append(el("p", note));
        });
        return card;
      });
      const matches = result.stations.filter(row => row.matches).length;
      comparison.dataset.error = String(matches !== cards.length);
      comparison.textContent = "Kopie des Typabgleichs · kein Online-Status\nPlan und ST: gleich"
        + "\nAktueller Download gegenüber Prüfdatei: " + (result.sameBytes ? "bytegleich" : "abweichend")
        + "\nIdentnummer in beiden Fenstern passend: " + matches + " von " + cards.length
        + ". Status gesondert prüfen. Nur Standardbytes, kein Modulbefund und keine Freigabe.";
      findings.replaceChildren(...cards);
    }
    receipt.disabled = false;
    receipt.addEventListener("input", clearComparison);
    compare.addEventListener("click", async () => {
      if (compare.disabled || confirming) return;
      const id = ++comparisonId, text = receipt.value;
      findings.replaceChildren();
      comparison.dataset.error = "false";
      comparison.textContent = "Vergleich läuft …";
      comparison.focus();
      compare.disabled = true;
      try {
        const {doc, profile} = snapshot();
        const stopped = text.startsWith("SENTINEL-MISCHSTAND");
        const diagnosis = text.startsWith("SENTINEL-MISCHDIAG");
        const service = text.startsWith("Momentaufnahme");
        const compareLine = service ? compareService : diagnosis ? compareDiagnosis : stopped ? compareStand : compareReceipt;
        const result = await compareLine(text, doc, browser.crypto?.subtle);
        if (id !== comparisonId) return;
        if (text !== receipt.value || profile !== snapshot().profile) return clearComparison();
        if (diagnosis) {
          if (!browser.SentinelDPDiagnosis?.statusNotes) throw Error("Statusauswertung nicht verfügbar.");
          return showDiagnosis(result);
        }
        const stand = result.installation === "-" ? "Dateiaufruf" : "RAM-Stand " + result.installation;
        comparison.dataset.error = String(!result.samePlan);
        const title = stopped ? "Kopie aus der STOP-Konsole · kein Online-Status\n" + stand
          : service ? "Kopie aus dem Nullprüfbetrieb · kein Online-Status und kein Abschlussnachweis\nLauf " +
            result.run + " · " + stand + " · damals " + result.scans + "/" + result.rounds + " Scans"
          : "Historischer Vergleich · kein Online-Status\nLauf " + result.run +
            " · " + stand + " · Rechenrunden: " + result.rounds +
            (result.checksum ? "\nRundenprüfsumme nur mit vollständigem Verlauf prüfbar." : "");
        comparison.textContent = title +
          "\nPlan und ST: " + (result.samePlan ? "gleich" : "abweichend") +
          "\nAktueller Download gegenüber " + (stopped ? "übernommener Datei" : "Laufdatei") +
          ": " + (result.sameBytes ? "bytegleich" : "abweichend");
      } catch (error) {
        if (id !== comparisonId) return;
        comparison.dataset.error = "true";
        comparison.textContent = error.message || "Vergleich fehlgeschlagen.";
      } finally {
        if (id === comparisonId) compare.disabled = !rows.length || !receipt.value;
      }
    });
    master.addEventListener("input", () => edited());
    program.addEventListener("input", () => edited("program"));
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
      const item = file.files?.[0];
      clear(!!item);
      const start = generation;
      if (!item) return;
      say("Profildatei wird gelesen …");
      try {
        if (item.size > limit) throw Error(sizeError);
        const raw = new Uint8Array(await item.arrayBuffer());
        if (start === generation) replace(decode(raw, bus));
      } catch (error) {
        if (start === generation) say(error.message, true);
      } finally {
        if (start === generation && importing) {
          importing = false;
          resetWatch(!rows.length);
          // Auch nach abgelehntem oder fehlerhaftem Import ist der alte Plan wieder verfügbar.
          for (const listener of listeners) listener();
        }
      }
    });
    save.addEventListener("click", () => {
      clear(false, "profile");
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
      clear(false, "profile");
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
        const response = await request(profile, samples);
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
    return Object.freeze({
      encode,
      decode,
      canonicalProfile,
      watchPanel,
      recordedExport,
      originalProfile,
      getPlan() {
        if (importing || confirming) throw Error("Mischprofil-Auswahl noch nicht abgeschlossen.");
        const doc = draft();
        encode({...doc, program: ""});
        return {master: doc.master, stations: doc.stations};
      },
      get() {
        if (importing || confirming) throw Error("Mischprofil-Auswahl noch nicht abgeschlossen.");
        const doc = draft();
        encode(doc);
        return doc;
      },
      onChange(listener) { listeners.add(listener); },
    });
  }

  const api = Object.freeze({ encode, decode, canonicalProfile, watchPanel, recordedExport, originalProfile,
    results, compareReceipt, compareStand, compareService, compareDiagnosis, directLink, mount, mountReader });
  if (typeof module === "object" && module.exports) module.exports = api;
  else {
    const root = document.getElementById("dp-profile");
    const reader = document.getElementById("stand-view");
    if (reader) mountReader(reader, window.SentinelBusPlan, window);
    else if (root) window.SentinelMixedDraft = mount(root, window.SentinelBusPlan, window);
  }
})();
