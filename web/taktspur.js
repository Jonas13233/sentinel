// Lokale Ansicht der Originalspur. Keine Übernahme ins Engineering oder in eine Laufzeit.
(() => {
  "use strict";
  const common = typeof module === "object" && module.exports;
  const history = common ? require("./profile-history.js") : window.SentinelProfileHistory;
  const limit = 512 * 1024;
  const hash = value => typeof value === "string" && /^[0-9a-f]{64}$/.test(value);
  const number = (x, min, max) => Number.isSafeInteger(x) && x >= min && x <= max;
  const fields = (obj, keys) => obj && typeof obj === "object" && !Array.isArray(obj) &&
    JSON.stringify(Object.keys(obj)) === JSON.stringify(keys.split(" "));
  const word = x => number(x, 0, 65535);
  const ms = ns => history.ms(ns) + " ms";

  // SFC V5: Bleiben/Wechseln oder zwei komplementäre Zweige auf einem Bit.
  // Bei verschiedenen Folgen muss mindestens ein Bit alle beobachteten
  // Wechsel erklären. Ohne Original ist die tatsächliche Kante unbekannt.
  function checkStep(steps, row) {
    const {executed, following, iw, qw} = row;
    if (!steps.has(executed)) {
      steps.set(executed, {first:row, targets:new Set(), candidates:iw.map(() => 65535)});
    }
    const {first, targets, candidates} = steps.get(executed);
    targets.add(following);
    if (targets.size > 2 || qw.some((q, i) => q !== first.qw[i])) return false;
    iw.forEach((value, i) => {
      const changed = value ^ first.iw[i];
      candidates[i] &= following === first.following ? ~changed : changed;
    });
    return targets.size === 1 || candidates.some(Boolean);
  }

  function parse(text) {
    const invalid = () => { throw Error("Keine unveränderte SENTINEL-Taktspur V1."); };
    if (typeof text !== "string" || text.length > limit) invalid();
    let doc;
    try { doc = JSON.parse(text); } catch { invalid(); }
    // Der Export verwendet sortierte Schlüssel und ausschließlich ASCII.
    if (!fields(doc, "addresses format language period_ns planned project_sha256 samples stop_qw version") ||
        doc.format !== "sentinel-memory-trace" || doc.version !== 1 || !hash(doc.project_sha256) ||
        !["ST", "KOP", "FUP", "SFC"].includes(doc.language)) invalid();
    const {addresses, period_ns:period, planned, samples, stop_qw:stop} = doc;
    if (!Array.isArray(addresses) || !number(addresses.length, 1, 125) ||
        !addresses.every(a => number(a, 0, 125) && a !== 2) ||
        new Set(addresses).size !== addresses.length) invalid();
    const words = list => Array.isArray(list) && list.length === addresses.length && list.every(word);
    if (!words(stop) || stop.some(q => q !== 0)) throw Error("STOP-Nullbild fehlt oder ist ungültig.");
    if (!number(period, 10000000, 1000000000) || period % 1000000 ||
        !number(planned, 2, 256) || (planned - 1) * period >= 60000000000 ||
        !Array.isArray(samples) || !number(samples.length, 1, planned)) invalid();

    const sfc = doc.language === "SFC";
    const ids = new Set(), steps = new Map(), intervals = [];
    const rows = samples.map((row, i) => {
      if (!fields(row, sfc ? "executed following iw qw start_ns" : "iw qw start_ns") ||
          !words(row.iw) || !words(row.qw)) invalid();
      const ns = row.start_ns;
      if (!number(ns, i * period, (i + 1) * period - 1) || ns >= 60000000000 || (!i && ns !== 0))
        throw Error("Scanstart außerhalb des Taktfensters.");
      if (i) intervals.push(ns - samples[i - 1].start_ns);
      if (sfc) {
        const {executed, following, qw} = row;
        ids.add(executed).add(following);
        const active = qw.filter(Boolean);
        if (!number(executed, 1, 65535) || !number(following, 1, 65535) || ids.size > 32 ||
            (i && executed !== samples[i - 1].following) || active.length > 1 ||
            (active.length && (active[0] & (active[0] - 1))) ||
            !checkStep(steps, row))
          throw Error("Schrittfolge oder SFC-Aktion widersprüchlich.");
      }
      return {...row, ns};
    });
    // Erst nach der Tiefenbegrenzung erneut kodieren: auch doppelte Schlüssel,
    // alternative Zahlenschreibweisen und gerundete Werte zurückweisen.
    if (JSON.stringify(doc) !== text) invalid();
    const span = rows[rows.length - 1].ns;
    const stats = intervals.length ? [Math.min(...intervals), span / intervals.length, Math.max(...intervals)] : null;
    return {doc, rows, span, stats};
  }

  async function read(file, expected, subtle) {
    if (!file || !number(file.size, 1, limit)) throw Error("Eine Taktspur bis 512 KiB wählen.");
    if (!hash(expected)) throw Error("Spur-SHA-256 als 64 kleine Hexzeichen eingeben.");
    let text, actual;
    try {
      const bytes = await file.arrayBuffer();
      if (bytes.byteLength !== file.size) throw Error();
      const digest = new Uint8Array(await subtle.digest("SHA-256", bytes));
      actual = Array.from(digest, b => b.toString(16).padStart(2, "0")).join("");
      text = new TextDecoder("utf-8", {fatal:true, ignoreBOM:true}).decode(bytes);
    } catch { throw Error("Datei oder SHA-256 konnte nicht gelesen werden."); }
    if (actual !== expected) throw Error("Spur-SHA-256 stimmt nicht mit der Datei überein.");
    return parse(text);
  }

  function mount(document, browser) {
    const el = id => document.getElementById(id);
    const file = el("file"), digest = el("digest"), status = el("status");
    const station = el("station"), input = el("input"), output = el("output"), index = el("index");
    let ticket = 0, trace = null;

    function reset(message = "Datei und Spur-SHA-256 wählen.", error = false) {
      ticket++;
      trace = null;
      el("result").hidden = true;
      el("more").open = false;
      for (const id of ["title", "stats", "project", "station", "iw", "qw", "first", "last", "chart", "reading"])
        el(id).replaceChildren();
      index.max = index.value = "1";
      el("chosen").textContent = file.files?.[0] ? "Datei ausgewählt" : "Keine Datei gewählt";
      el("check").disabled = false;
      status.textContent = message;
      status.dataset.error = String(error);
    }

    function clear() {
      file.value = digest.value = "";
      reset();
    }

    function options(select, labels) {
      select.replaceChildren(...labels.map((label, i) => {
        const node = document.createElement("option");
        node.value = String(i);
        node.textContent = label;
        return node;
      }));
      select.value = "0";
    }

    function draw() {
      if (!trace) return;
      const {doc, rows, span} = trace;
      const i = Number(index.value) - 1, a = Number(station.value), selected = rows[i];
      const iw = row => (row.iw[a] >>> Number(input.value)) & 1;
      const qw = row => (row.qw[a] >>> Number(output.value)) & 1;
      el("iw").textContent = "I" + input.value + " = " + iw(selected);
      el("qw").textContent = "Q" + output.value + " = " + qw(selected);
      el("chart").replaceChildren(history.plotSignals(document, rows, span, selected, [
        {value:iw, color:"#006258"}, {value:qw, color:"#254f9b"}
      ]));
      el("prev").disabled = i === 0;
      el("next").disabled = i === rows.length - 1;
      el("reading").textContent = "Bild " + (i + 1) + "/" + rows.length + " · +" + ms(selected.ns) +
        " · S" + doc.addresses[a] + " · IW " + selected.iw[a] + " · Soll-QW " + selected.qw[a] +
        (doc.language === "SFC" ? " · Schritt " + selected.executed + " → " + selected.following : "");
    }

    function show(data) {
      trace = data;
      const {doc, rows, span, stats} = data;
      options(station, doc.addresses.map(a => "S" + a));
      input.value = output.value = "0";
      index.max = String(rows.length);
      index.value = "1";
      index.disabled = rows.length === 1;
      el("title").textContent = doc.language + " · " + rows.length + " von " + doc.planned +
        " Bildern · " + (rows.length === doc.planned ? "Anzahl erreicht" : "Bediener-STOP");
      el("stats").textContent = "Solltakt " + ms(doc.period_ns) + (stats ?
        " · Startabstände Min / Mittel / Max: " + stats.map(ms).join(" / ") : " · Kein Startabstand");
      el("first").textContent = span ? "0 ms" : "Einzelbild bei 0 ms";
      el("last").textContent = span ? ms(span) : "";
      el("project").textContent = doc.project_sha256;
      draw();
      el("result").hidden = false;
      status.textContent = "Spur-SHA-256 und Format stimmen.";
    }

    if (browser.location.protocol !== "file:" || !browser.crypto?.subtle || !history?.plotSignals) {
      status.textContent = "taktspur.html lokal mit unterstütztem Browser und allen Begleitdateien öffnen.";
      return;
    }
    options(input, Array.from({length:16}, (_, i) => "I" + i));
    options(output, Array.from({length:16}, (_, i) => "Q" + i));
    for (const select of [station, input, output]) select.addEventListener("change", draw);
    index.addEventListener("input", draw);
    for (const [id, delta] of [["prev", -1], ["next", 1]]) {
      el(id).addEventListener("click", () => {
        if (!trace) return;
        index.value = String(Math.max(1, Math.min(trace.rows.length, Number(index.value) + delta)));
        draw();
      });
    }
    el("check").addEventListener("click", async () => {
      reset("Spur wird geprüft …");
      const current = ticket;
      const chosen = file.files?.[0], expected = digest.value.trim();
      el("check").disabled = true;
      try {
        const data = await read(chosen, expected, browser.crypto.subtle);
        if (ticket !== current) return;
        if (chosen !== file.files?.[0] || expected !== digest.value.trim()) return reset();
        show(data);
      } catch (error) {
        if (ticket === current) reset(error.message, true);
      } finally {
        if (ticket === current) el("check").disabled = false;
      }
    });
    el("choose").addEventListener("click", () => file.click());
    file.addEventListener("change", () => reset());
    digest.addEventListener("input", () => reset());
    el("clear").addEventListener("click", clear);
    browser.addEventListener("pagehide", clear);
    el("choose").disabled = file.disabled = digest.disabled = el("clear").disabled = false;
    clear();
  }

  if (common) module.exports = {parse, read, mount};
  else mount(document, window);
})();
