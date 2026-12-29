// Ausschließlich die eingefügten Zeilen eines begrenzten Mischprofil-Prüflaufs.
(() => {
  "use strict";

  function parseRows(lines, doc, rounds) {
    const invalid = () => { throw Error("Unvollständige oder widersprüchliche Rechenrunden."); };
    if (lines.length !== rounds || rounds < 1 || rounds > 256 || doc.stations.length > 3) invalid();
    let previous = 0;
    const deltas = [];
    const samples = lines.map((line, index) => {
      const [head, ...rows] = line.split(" · ");
      const match = /^#([1-9]\d{0,2}) \+(0|[1-9]\d{0,3})\.(\d{6}) ms$/.exec(head);
      if (!match || Number(match[1]) !== index + 1 || rows.length !== doc.stations.length) invalid();
      const ns = Number(match[2]) * 1000000 + Number(match[3]);
      if ((!index && ns !== 0) || ns < previous || ns - previous >= 300000000) invalid();
      if (index) deltas.push(ns - previous);
      previous = ns;
      const words = rows.map((row, i) => {
        const station = doc.stations[i];
        const fields = /^S(0|[1-9]\d{0,2}) IW=(0|[1-9]\d{0,9}) (?:berechnet=(0|[1-9]\d{0,4})|keine Ausgänge)$/.exec(row);
        if (!fields || Number(fields[1]) !== station.address) invalid();
        const input = Number(fields[2]), output = fields[3] === undefined ? null : Number(fields[3]);
        if (station.ident === 21 ? input > 4294967295 || output !== null
          : input > 65535 || output === null || output > 65535) invalid();
        return { input, output };
      });
      return { ns, words };
    });
    return { samples, span: previous, deltas };
  }

  function splitHistory(text) {
    if (!text || text.length > 65536 || new TextEncoder().encode(text).length > 65536)
      throw Error("Verlauf mit höchstens 64 KiB einfügen.");
    return text.replace(/\r\n/g, "\n").replace(/\n$/, "").split("\n");
  }

  async function checkedRows(lines, doc, receipt, last, subtle) {
    // Die Laufzeile wurde bereits formal und gegen das Ziel geprüft.
    // Nur vollständige Kopien können auch die Rundenprüfsumme bestätigen.
    if (receipt.checksum) {
      const prefix = last.slice(0, last.lastIndexOf(" "));
      const data = new TextEncoder().encode([prefix, ...lines].join("\n"));
      const digest = new Uint8Array(await subtle.digest("SHA-256", data));
      const hex = Array.from(digest, b => b.toString(16).padStart(2, "0")).join("");
      if (hex !== receipt.checksum)
        throw Error("Rundenprüfsumme stimmt nicht. Gesamten Verlauf erneut kopieren.");
    }
    return parseRows(lines, doc, receipt.rounds);
  }

  async function decode(text, doc, subtle, compare) {
    const lines = splitHistory(text);
    if (lines.length < 2 || lines.length > 257) throw Error("1 bis 256 Runden und Vergleichszeile erforderlich.");
    const last = lines.pop();
    const receipt = await compare(last, doc, subtle);
    if (!receipt.samePlan) throw Error("Plan oder ST weichen vom Entwurf ab.");
    return { receipt, ...await checkedRows(lines, doc, receipt, last, subtle) };
  }

  const ms = ns => (ns / 1e6).toFixed(6).replace(/\.?0+$/, "").replace(".", ",");
  const level = (sample, channel) => (sample.words[channel.station][channel.port] >>> channel.bit) & 1;

  function plotSignals(document, samples, span, selected, tracks, {pointsOnly = false} = {}) {
    function svg(tag, attributes) {
      const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
      for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
      return node;
    }
    const x = sample => span ? 6 + 788 * sample.ns / span : 400;
    const height = tracks.length * 64 - 4;
    const plot = svg("svg", { viewBox: "0 0 800 " + height, preserveAspectRatio: "none", focusable: "false" });
    const cursor = svg("line", { x1: x(selected), x2: x(selected), y1: 0, y2: height,
      stroke: "#7d2235", "stroke-dasharray": "4 3", "stroke-width": 2, "vector-effect": "non-scaling-stroke" });
    if (pointsOnly) plot.append(cursor);
    tracks.forEach(({value, color, warn}, index) => {
      const y = sample => 48 + index * 64 - 36 * value(sample);
      if (!pointsOnly) {
        let path = "M" + x(samples[0]) + " " + y(samples[0]);
        for (const sample of samples.slice(1)) path += " H" + x(sample) + " V" + y(sample);
        plot.append(svg("path", { d: path, fill: "none", stroke: color, "stroke-width": 2,
          "vector-effect": "non-scaling-stroke" }));
      }
      for (const sample of samples) {
        const alert = warn && value(sample);
        plot.append(svg("circle", { cx: x(sample), cy: y(sample), r: alert ? 5 : 3,
          fill: alert ? "#9a253a" : color,
          ...(pointsOnly ? {stroke:color, "stroke-width":3, "vector-effect":"non-scaling-stroke"} : {}) }));
      }
    });
    if (!pointsOnly) plot.append(cursor);
    return plot;
  }

  function mount(root, browser, snapshot, compare) {
    return mountView(root, "mp-past-", snapshot, async (text, {doc}) => {
      const history = await decode(text, doc, browser.crypto?.subtle, compare);
      return {...history, doc, notice: "Vergleichszeile passt zum Entwurf. Herkunft und Werte ungeprüft, kein Online-Status."};
    });
  }

  function mountView(root, prefix, snapshot, resolve, ready = () => true) {
    const document = root.ownerDocument;
    const get = name => root.querySelector("#" + prefix + name);
    const text = get("text"), load = get("load"), remove = get("clear");
    const status = get("status"), view = get("view"), chart = get("chart");
    const input = get("in"), output = get("out"), round = get("round");
    const stats = get("stats"), scale = get("scale"), values = get("values");
    const sequences = get("sequences"), feedback = get("feedback"), contact = get("contact");
    const deviation = get("deviation"), next = get("next");
    let generation = 0, current = null;
    const option = (index, label) => {
      const node = document.createElement("option");
      node.value = String(index);
      node.textContent = label;
      return node;
    };
    function reset() {
      generation++;
      current = null;
      view.hidden = feedback.hidden = next.hidden = true;
      get("source").hidden = false;
      chart.className = "";
      deviation.dataset.mismatch = "false";
      for (const field of [input, output, round, chart, stats, scale, values, contact, deviation, get("for")])
        field.replaceChildren();
      if (sequences) sequences.replaceChildren();
      remove.disabled = !text.value;
      load.disabled = !text.value || !ready();
      status.dataset.error = "false";
      status.textContent = text.value ? "Verlauf nicht ausgewertet." : "Kein Verlauf geladen.";
    }
    function channels({doc, signals}, port, field) {
      const list = [];
      function add(item) {
        field.append(option(list.length, item.label));
        list.push(item);
      }
      if (signals) {
        for (const signal of signals) if (signal.port === port) add(signal);
      } else {
        doc.stations.forEach(({address, ident}, station) => {
          const count = ident === 23 ? 16 : port === "input" ? 32 : 0;
          for (let bit = 0; bit < count; bit++) {
            const label = "S" + address + (port === "input" ? ".I" : ".Q") + bit;
            add({ station, port, bit, label });
          }
        });
      }
      if (!list.length) throw Error("Keine passenden Kanäle im Entwurf.");
      field.value = "0";
      return list;
    }
    function draw(advance = false) {
      const { samples, span, inputs, outputs, contacts, deltas } = current;
      const right = outputs[Number(output.value)];
      const compare = contacts.length > 0 && contact.value !== "-";
      const left = compare ? contacts[Number(contact.value)] : inputs[Number(input.value)];
      const high = [];
      if (compare) samples.forEach((s, i) => { if (level(s, left)) high.push(i); });
      if (advance && high.length)
        round.value = String(high.find(i => i > Number(round.value)) ?? high[0]);
      const selected = samples[Number(round.value)];
      get("source").hidden = compare;
      const target = "S" + current.doc.stations[right.station].address + ".Q" + right.bit;
      if (contacts.length) {
        get("for").textContent = "Rückmeldeeingang für " + target + " (1 = aktiv)";
      }
      next.hidden = !high.length;
      deviation.dataset.mismatch = String(high.length > 0);
      deviation.textContent = compare ? "Abweichung von Null: " + high.length + " von " + samples.length +
        (samples.length === 1 ? " Runde" : " Runden") +
        (high.length ? " · zuerst Runde " + (high[0] + 1) + " · +" + ms(samples[high[0]].ns) + " ms" : "") : "";
      scale.textContent = (span ? "0 bis " + ms(span) + " ms" : "Nur eine Zeitposition") +
        (compare ? " · Rechenbit laut Bericht, kein Sendebeleg." +
          " Keine Prüfung der ST-Belegung oder Verdrahtung, kein AUS-Nachweis."
          : " · oben Eingang, unten berechneter Ausgang.") +
        " Je Spur oben 1, unten 0. Gestrichelt: gewählte Runde. Punkte: Stichproben. Zwischenwerte unbekannt." +
        (deltas.includes(0) ? " Gleiche Zeiten überlagern sich." : "");

      const tracks = [{value: sample => level(sample, left), color: "#12577b", warn: compare},
                      {value: sample => level(sample, right), color: "#714082"}];
      // Die dritte Spur ist die feste Vorgabe des Nullversuchs, kein Messwert.
      if (compare) tracks.push({value: () => 0, color: "#20634a"});
      chart.className = compare ? "past-triple" : "";
      chart.replaceChildren(plotSignals(document, samples, span, selected, tracks));
      if (compare) {
        const labels = document.createElement("div");
        for (const caption of ["Eingang\n" + left.label, "Bericht\n" + target, "Vorgabe\nNull"]) {
          const label = document.createElement("span");
          label.textContent = caption;
          labels.append(label);
        }
        chart.append(labels);
      }
      values.textContent = "Runde " + (Number(round.value) + 1) + " · +" + ms(selected.ns) + " ms · " +
        left.label + " = " + level(selected, left) + " · " + right.label +
        (compare ? " laut Bericht = " : " berechnet = ") + level(selected, right) +
        (compare ? " · Nullvorgabe = 0" + (level(selected, left) ? " · Abweichung" : "") : "");
      if (sequences) {
        const bits = signal => samples.map(sample => level(sample, signal)).join("");
        sequences.textContent = (left.name || left.label) + " · " + bits(left) + "\n" + right.name + " · " + bits(right) +
          (compare ? "\nNullvorgabe · " + "0".repeat(samples.length) : "");
      }
    }

    text.disabled = false;
    text.addEventListener("input", reset);
    remove.addEventListener("click", () => { text.value = ""; reset(); text.focus(); });
    function matches(context) {
      const now = snapshot();
      return now.profile === context.profile && now.proof === context.proof &&
        now.expected === context.expected && now.revisionFile === context.revisionFile;
    }
    function refresh(field) {
      if (!current) return;
      try {
        if (current.source !== text.value || !matches(current.context)
            || !input.value || !output.value || !round.value) return reset();
        // Kein automatisches Übertragen einer Paarung auf ein anderes Ziel.
        if (current.contacts.length) {
          if (current.output !== output.value) contact.value = "-";
          else if (field !== contact && current.contact !== contact.value) return reset();
          if (!contact.value) return reset();
          current.output = output.value;
          current.contact = contact.value;
        }
        draw(field === next);
      } catch {
        reset();
      }
    }
    for (const field of [input, output, round, contact]) field.addEventListener("change", () => refresh(field));
    next.addEventListener("click", () => refresh(next));
    load.addEventListener("click", async () => {
      if (load.disabled) return;
      reset();
      const id = generation, source = text.value;
      try {
        const context = snapshot();
        status.textContent = "Verlauf wird lokal geprüft …";
        status.focus();
        load.disabled = true;
        const history = await resolve(source, context);
        if (id !== generation) return;
        if (text.value !== source || !matches(context)) return reset();
        const { receipt, samples, span, deltas } = history;
        const inputs = channels(history, "input", input), outputs = channels(history, "output", output);
        samples.forEach((s, i) => round.append(option(i, "#" + (i + 1) + " · +" + ms(s.ns) + " ms")));
        round.value = "0";
        stats.textContent = deltas.length ? "Startabstände Min / Mittel / Max [ms]: " +
          [Math.min(...deltas), span / deltas.length, Math.max(...deltas)].map(ms).join(" / ")
          : "Nur eine Runde · kein Startabstand.";
        let contacts = [];
        if (receipt.checksum) {
          contact.append(option("-", "Kein Vergleich"));
          // Auch Eingänge ohne Quellsymbol können eine Rückmeldung liefern.
          contacts = channels({doc: history.doc}, "input", contact);
          contact.value = "-";
          feedback.hidden = false;
        }
        current = { ...history, inputs, outputs, source, context, contacts, output: output.value, contact: contact.value };
        draw();
        status.textContent = "Lauf-ID der Kopie: " + receipt.run + " · " + samples.length +
          (samples.length === 1 ? " Runde" : " Runden") +
          (receipt.checksum ? ". Rundenprüfsumme V2 stimmt · kein Abschlussnachweis. "
            : ". Die Runden sind nicht an diese ID gebunden. ") +
          history.notice;
        view.hidden = false;
      } catch (error) {
        if (id !== generation) return;
        reset();
        status.dataset.error = "true";
        status.textContent = error.message || "Nachschau fehlgeschlagen.";
      } finally {
        if (id === generation) load.disabled = !text.value || !ready();
      }
    });
    return reset;
  }

  const api = Object.freeze({ decode, mount, mountView, splitHistory, parseRows, checkedRows, plotSignals, ms });
  if (typeof module === "object" && module.exports) module.exports = api;
  else window.SentinelProfileHistory = api;
})();
