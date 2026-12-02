"use strict";

const byId = (id) => document.getElementById(id);
const editor = byId("editor");
const bits = 16;
const stationViews = new Map();
let state = null;
let baseline = "";
let editorRevision = 0;
let online = false;
let reading = null;
let writing = null;

const dirty = () => editor.value !== baseline;
const bitSet = (mask, bit) => (mask & (1 << bit)) !== 0;
const normalizeProgram = (program) => program.replace(/\r\n?/g, "\n");

function setText(node, value) {
  if (node.textContent !== value) node.textContent = value;
}

function element(tag, label, className) {
  const node = document.createElement(tag);
  if (label) node.textContent = label;
  if (className) node.className = className;
  return node;
}

function updateControls() {
  const enabled = online && !writing;
  editor.disabled = state === null;
  byId("run").disabled = !enabled || state.mode === "RUN" || dirty();
  byId("stop").disabled = !enabled || state.mode === "STOP";
  const conflict = state && baseline !== normalizeProgram(state.program);
  byId("save").disabled = !enabled || state.mode !== "STOP" || !dirty() || conflict;
  byId("discard").disabled = !enabled || (!dirty() && !conflict);
  setText(byId("draft"), !state ? "" : conflict ? "Programm in anderem Tab geändert. Entwurf kopieren oder verwerfen." : dirty() ? "Ungespeicherte Änderungen" : "Im Simulator übernommen");
  for (const view of stationViews.values()) {
    for (const button of view.inputs) button.disabled = !enabled;
    setText(view.status, online ? "Im Simulator vorhanden" : "Letzter bekannter Stand");
  }
}

function createStation(address) {
  const title = "Station " + address;
  const card = element("article", "", "station");
  card.id = "station-" + address;
  const status = element("p", "", "station-status");
  card.append(element("h3", title), status);
  const item = element("li");
  const link = element("a", title);
  link.href = "#" + card.id;
  item.append(link);

  const inputs = [];
  const outputs = [];
  for (const isInput of [true, false]) {
    const list = element("ul", "", "bits");
    card.append(element("h4", isInput ? "Eingänge" : "Sollausgänge"), list);
    for (let bit = 0; bit < bits; bit++) {
      const cell = element("li");
      const name = (isInput ? "I" : "Q") + bit;
      const indicator = element(isInput ? "button" : "span", "", "bit");
      if (isInput) {
        indicator.type = "button";
        indicator.setAttribute("aria-label", title + ", Eingang " + name);
        indicator.addEventListener("click", () => {
          const station = state?.stations.find((entry) => entry.address === address);
          if (station) void write("input", { address, bit, value: !bitSet(station.inputs, bit) });
        });
        inputs.push(indicator);
      } else {
        outputs.push(indicator);
      }
      cell.append(indicator);
      list.append(cell);
    }
  }
  return { card, item, status, inputs, outputs };
}

function renderStations(stations) {
  const cards = byId("station-cards");
  const links = byId("station-links");
  const addresses = new Set(stations.map((station) => station.address));
  for (const [address, view] of stationViews) {
    if (!addresses.has(address)) {
      view.card.remove();
      view.item.remove();
      stationViews.delete(address);
    }
  }
  if (!stations.length && !links.querySelector(".empty")) {
    links.replaceChildren(element("li", "Keine Stationen", "empty"));
  } else if (stations.length) {
    links.querySelector(".empty")?.remove();
    if (!stationViews.size) links.replaceChildren();
  }

  for (const station of stations) {
    let view = stationViews.get(station.address);
    if (!view) {
      view = createStation(station.address);
      stationViews.set(station.address, view);
      cards.append(view.card);
      links.append(view.item);
    }
    for (let bit = 0; bit < bits; bit++) {
      const input = bitSet(station.inputs, bit);
      const output = bitSet(station.outputs, bit);
      view.inputs[bit].setAttribute("aria-pressed", String(input));
      setText(view.inputs[bit], "I" + bit + ": " + Number(input));
      view.outputs[bit].dataset.active = String(output);
      setText(view.outputs[bit], "Q" + bit + ": " + Number(output));
    }
  }
  setText(byId("station-summary"), stations.length
    ? stations.length + (stations.length === 1 ? " Station" : " Stationen")
    : "Keine Stationen im Simulationszustand.");
}

function applyState(next, preserveDraft) {
  const keepDraft = preserveDraft ?? dirty();
  state = next;
  if (!keepDraft) {
    baseline = normalizeProgram(next.program);
    if (editor.value !== baseline) editor.value = baseline;
  }
  online = true;
  const mode = byId("mode");
  mode.dataset.mode = state.mode;
  setText(mode, "Modus: " + state.mode);
  setText(byId("cycle"), "Rechenzeit: " + state.cycle_ms.toFixed(3) + " ms");
  setText(byId("connection"), "Simulator verbunden");
  renderStations(state.stations);
  updateControls();
}

async function request(path, payload) {
  const response = await fetch("/api/" + path, {
    method: payload === undefined ? "GET" : "POST",
    headers: payload === undefined ? undefined : { "Content-Type": "application/json" },
    body: payload === undefined ? undefined : JSON.stringify(payload),
    cache: "no-store",
    signal: AbortSignal.timeout(5000),
  });
  const data = await response.json().catch(() => null);
  if (typeof data?.error === "string") throw new Error(data.error);
  if (!response.ok) throw new Error("HTTP " + response.status);
  if (!data || !["RUN", "STOP"].includes(data.mode) || !Number.isFinite(data.cycle_ms)
      || typeof data.program !== "string" || !Array.isArray(data.stations)
      || !data.stations.every((station) => station && Number.isInteger(station.address)
        && Number.isInteger(station.inputs) && Number.isInteger(station.outputs))) {
    throw new Error("Ungültige Zustandsantwort");
  }
  return data;
}

function errorText(error) {
  if (error.name === "TimeoutError") return "Zeitüberschreitung";
  if (error instanceof TypeError) return "Netzwerkfehler";
  return error.message || "Unbekannter Fehler";
}

function poll() {
  if (reading || writing) return;
  reading = request("state")
    .then((next) => applyState(next, writing === "program" || dirty()))
    .catch((error) => {
      online = false;
      const prefix = state ? "Zustand nicht aktuell: " : "Zustand nicht verfügbar: ";
      setText(byId("connection"), prefix + errorText(error));
      updateControls();
    })
    .finally(() => { reading = null; });
}

async function write(path, payload) {
  if (writing || !online) return;
  const savedRevision = editorRevision;
  writing = path;
  updateControls();
  setText(byId("feedback"), "Übertrage Änderung …");
  try {
    // Ein älterer GET darf eine bestätigte Änderung nicht überschreiben.
    await reading;
    const next = await request(path, payload);
    if (path === "program") baseline = normalizeProgram(next.program);
    applyState(next, path === "program" ? editorRevision !== savedRevision : undefined);
    setText(byId("feedback"), path === "program" ? "Programm gespeichert." : "Änderung übernommen.");
  } catch (error) {
    online = false;
    setText(byId("connection"), "Zustand unbestätigt – erneute Abfrage");
    setText(byId("feedback"), "Änderung nicht bestätigt: " + errorText(error));
  } finally {
    writing = null;
    updateControls();
    if (!online) poll();
  }
}

editor.addEventListener("input", () => {
  editorRevision++;
  updateControls();
});
byId("save").addEventListener("click", () => {
  if (dirty()) void write("program", { program: editor.value, expected: baseline });
});
byId("discard").addEventListener("click", () => { if (state) applyState(state, false); });
byId("run").addEventListener("click", () => void write("mode", { mode: "RUN" }));
byId("stop").addEventListener("click", () => void write("mode", { mode: "STOP" }));
poll();
setInterval(poll, 750);
