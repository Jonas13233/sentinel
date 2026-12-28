// Nur eine gespeicherte, beidseitig beendete Probe darstellen. Kein Scan oder Serverzugriff.
(() => {
  "use strict";
  const common = typeof module === "object" && module?.exports;
  const history = common ? require("./profile-history.js") : window.SentinelProfileHistory;
  const limit = 512 * 1024;
  const ms = ns => "+" + history.ms(ns) + " ms";
  const tag = step => "#" + step.id + " " + step.name;
  const pin = link => "S" + link.address + "." + link.port + link.bit;

  // Die Datei muss bereits jede Zeile enthalten. Nur deren Konsistenz prüfen,
  // niemals fehlende Schritte ergänzen oder aus dem vorherigen Zustand scannen.
  function joinRows(rows, samples, graph, symbols, links, stations) {
    const invalid = () => { throw Error("Schritte, Übergänge oder Zielwörter der SFC-Probe widersprechen sich."); };
    if (!Array.isArray(rows) || rows.length !== samples.length) invalid();
    const steps = new Map(graph.steps.map(step => [step.id, step]));
    const targets = new Map();
    for (const link of links) {
      const symbol = symbols.find(item => item.name === link.symbol);
      targets.set(pin(symbol), link);
      targets.set(symbol.name.toUpperCase(), link);
    }
    const initial = graph.steps.find(step => step.initial).id;
    return samples.map((sample, index) => {
      const row = rows[index];
      if (!Array.isArray(row) || row.length !== 3) invalid();
      const [id, next, outputs] = row;
      const step = steps.get(id), following = steps.get(next);
      if (!step || !following || id !== (index ? rows[index - 1][1] : initial) ||
          !Array.isArray(outputs) || outputs.length !== stations.length) invalid();
      const action = step.action === null ? null : targets.get(step.action.toUpperCase());
      if (action === undefined) invalid();
      stations.forEach(({address, ident}, i) => {
        const word = ident === 21 ? null : action?.address === address ? 2 ** action.bit : 0;
        if (outputs[i] !== word) invalid();
      });
      const edges = graph.transitions.filter(edge => edge.from === id);
      if (next !== id && !edges.some(edge => edge.to === next)) invalid();
      for (const edge of edges) {
        const link = targets.get(edge.operand.toUpperCase());
        const i = stations.findIndex(item => item.address === link.address);
        const high = Boolean((sample.words[i].input >>> link.bit) & 1);
        if ((edge.to === next) !== (high !== edge.negated)) invalid();
      }
      return {...sample, step, following, outputs};
    });
  }

  function channels(stations, links, port) {
    const list = [];
    stations.forEach(({address, ident}, station) => {
      const width = ident === 23 ? 16 : port === "I" ? 32 : 0;
      for (let bit = 0; bit < width; bit++) {
        const name = pin({address, port, bit});
        const ordinal = links.findIndex(link => pin(link) === name);
        const label = ordinal < 0 ? name : links[ordinal].symbol + " · " + name;
        list.push({station, bit, name, label, order:ordinal < 0 ? Infinity : ordinal});
      }
    });
    return list.sort((a, b) => a.order - b.order);
  }

  async function decode(raw, expected, binding, deps) {
    const {bus, record, originalProfile, hashBytes, planKey, subtle} = deps;
    if (await hashBytes(raw, subtle) !== expected)
      throw Error("SHA-256 stimmt nicht mit der Eingabe überein.");
    const doc = bus.readStrictJson(raw, {maxBytes:limit, maxDepth:4, subject:"SFC-Diagramm",
      file:"Diagrammdatei", integerSyntax:true});
    record(doc, ["format","version","project_sha256","mapping_sha256","history","profile","rows"], "Diagramm");
    if (doc.format !== "sentinel-sfc-probe" || doc.version !== 1 || typeof doc.history !== "string" ||
        typeof doc.profile !== "string" || /[\uD800-\uDFFF]/u.test(doc.profile))
      throw Error("SFC-Diagramm Version 1 erforderlich.");
    const bytes = value => new TextEncoder().encode(value);
    const {src, mapping, links, plan} = binding;
    if (doc.project_sha256 !== src.digest || doc.mapping_sha256 !== await hashBytes(bytes(mapping), subtle))
      throw Error("Projekt- oder Kanaldatei weicht ab. Auch Leerzeichen und Reihenfolge zählen.");
    const lines = history.splitHistory(doc.history);
    const last = lines.pop();
    const {doc:profile, receipt} = await originalProfile(bytes(doc.profile), bus, last, subtle);
    if (planKey(profile) !== planKey(plan)) throw Error("Stationsplan weicht vom ST-Original ab.");
    const {samples, span, deltas} = await history.checkedRows(lines, profile, receipt, last, subtle);
    const {graph} = JSON.parse(src.text);
    return {span, deltas, steps:graph.steps, profile, receipt,
      inputs:channels(plan.stations, links, "I"), outputs:channels(plan.stations, links, "Q"),
      samples:joinRows(doc.rows, samples, graph, src.symbols, links, plan.stations)};
  }

  function mount(root, browser, snapshot, deps) {
    const document = root.ownerDocument;
    const get = name => root.querySelector("#pm-sd-" + name);
    const panel = root.querySelector("#pm-sd");
    const file = get("file"), expected = get("hash"), read = get("read"), clear = get("clear");
    const status = get("status"), view = get("view"), chart = get("chart");
    const round = get("round"), input = get("in"), output = get("out"), step = get("step");
    const next = get("next");
    let current, selected, generation = 0;
    function say(text, error = false) {
      status.dataset.error = String(error);
      status.textContent = text;
    }
    function reset(drop = true) {
      generation++;
      current = null;
      view.hidden = true;
      for (const id of ["in","out","step","round","scale","chart","values","st","list"]) get(id).replaceChildren();
      if (drop) {
        selected = null;
        expected.value = file.value = "";
      }
      expected.disabled = clear.disabled = read.disabled = !selected;
      say(selected ? "Diagramm gewählt. Speicherbestätigung prüfen." : "Kein Diagramm geladen.");
    }
    function options(field, labels, index = 0) {
      field.replaceChildren(...labels.map((text, i) => {
        const node = document.createElement("option");
        node.value = String(i);
        node.textContent = text;
        return node;
      }));
      field.value = String(index);
    }
    function draw() {
      if (!current) return;
      const {samples, span, inputs, outputs, steps} = current;
      const sample = samples[Number(round.value)];
      const left = inputs[Number(input.value)], right = outputs[Number(output.value)];
      const active = steps[Number(step.value)];
      if (!sample || !left || !right || !active) return reset();
      const tracks = [
        {label:"Eingang\n" + left.name, value:s => (s.words[left.station].input >>> left.bit) & 1, color:"#12577b"},
        {label:"Schritt\n#" + active.id, value:s => Number(s.step === active), color:"#7d4607"},
        {label:"ST-Bericht\n" + right.name, value:s => (s.words[right.station].output >>> right.bit) & 1, color:"#714082"},
        {label:"SFC-Probe\n" + right.name, value:s => (s.outputs[right.station] >>> right.bit) & 1, color:"#20634a"}
      ];
      const labels = document.createElement("div");
      for (const track of tracks) {
        const label = document.createElement("span");
        label.textContent = track.label;
        labels.append(label);
      }
      chart.replaceChildren(labels, history.plotSignals(document, samples, span, sample, tracks, {pointsOnly:true}));
      const [iw, ran, st, sfc] = tracks.map(track => track.value(sample));
      get("values").textContent = "Runde " + (Number(round.value) + 1) + " · " + ms(sample.ns) +
        "\nAusgeführt → folgt: " + tag(sample.step) + " → " + tag(sample.following) +
        "\n" + left.name + " = " + iw + " · Schrittspur #" + active.id + " = " + ran +
        "\n" + right.name + " · ST-Bericht = " + st + " · SFC-Probe = " + sfc;
    }
    function display(data) {
      const {samples, span, inputs, outputs, steps, deltas} = data;
      if (!outputs.length) throw Error("Im ST-Bericht fehlt eine Station mit Ausgang.");
      options(input, inputs.map(c => c.label));
      options(output, outputs.map(c => c.label));
      options(step, steps.map(tag), steps.indexOf(samples[0].step));
      options(round, samples.map((s, i) => "#" + (i + 1) + " · " + ms(s.ns)));
      get("st").textContent = data.profile.program;
      get("list").textContent = samples.map((s, i) =>
        "#" + (i + 1) + " · " + ms(s.ns) + " · " + tag(s.step) + " → " + tag(s.following)).join("\n");
      get("scale").textContent = (span ? "0 bis " + history.ms(span) + " ms" : "Nur eine Zeitposition") +
        " · Oben 1, unten 0. Gestrichelt: gewählte Runde. Punkte: Stichproben, Zwischenwerte unbekannt." +
        (deltas.includes(0) ? " Gleiche Zeiten überlagern sich." : "");
      next.disabled = !samples.some(s => s.step !== s.following);
      current = data;
      draw();
      view.hidden = false;
      say("SHA-256 stimmt · V2-Lauf " + data.receipt.run + " · " + samples.length +
        (samples.length === 1 ? " Runde." : " Runden.") + " Zuordnung geprüft. Keine Neuberechnung im Browser.");
      status.focus();
    }
    for (const selector of [round, input, output, step]) selector.addEventListener("change", draw);
    next.addEventListener("click", () => {
      if (!current || next.disabled) return;
      const change = s => s.step !== s.following;
      const index = current.samples.findIndex((s, i) => i > Number(round.value) && change(s));
      round.value = String(index < 0 ? current.samples.findIndex(change) : index);
      draw();
    });
    get("open").addEventListener("click", () => { reset(); file.click(); });
    clear.addEventListener("click", () => { reset(); get("open").focus(); });
    file.addEventListener("change", () => {
      const item = file.files?.[0];
      reset();
      if (!item || panel.hidden) return;
      if (!Number.isInteger(item.size) || item.size < 1 || item.size > limit)
        return say("Diagramm mit 1 Byte bis 512 KiB wählen.", true);
      selected = item;
      reset(false);
      expected.focus();
    });
    expected.addEventListener("input", () => reset(false));
    read.addEventListener("click", async () => {
      const binding = snapshot();
      if (!binding || panel.hidden || !selected || read.disabled) return;
      reset(false);
      const item = selected, code = expected.value, start = generation;
      if (!/^[a-fA-F0-9]{64}$/.test(code)) {
        say("Genau 64 Hexzeichen aus der Speicherbestätigung eingeben.", true);
        return expected.focus();
      }
      read.disabled = true;
      say("Datei und Zuordnung werden lokal geprüft …");
      try {
        const raw = new Uint8Array(await item.arrayBuffer()).slice();
        if (start !== generation) return;
        if (raw.length !== item.size) throw Error("Dateigröße stimmt nicht mit der Auswahl überein.");
        const data = await decode(raw, code.toLowerCase(), binding, {...deps, subtle:browser.crypto?.subtle});
        if (start !== generation) return;
        if (code !== expected.value || !snapshot()) return reset();
        display(data);
      } catch (error) {
        if (start === generation) {
          reset(false);
          say(error.message || "Diagramm nicht bestätigt.", true);
          status.focus();
        }
      } finally {
        if (start === generation) read.disabled = false;
      }
    });
    browser.addEventListener("pagehide", () => reset());
    return (ready, keep) => {
      panel.hidden = !ready;
      if (!ready || !keep || !current) reset();
    };
  }

  const api = Object.freeze({mount, decode});
  if (common) module.exports = api;
  else window.SentinelSfcHistory = api;
})();
