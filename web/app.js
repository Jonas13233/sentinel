"use strict";

const byId = (id) => document.getElementById(id);
byId("open-live").href = "https://" + location.hostname + ":8443/";
const editor = byId("editor");
const addressesField = byId("addresses");
const projectFile = byId("project-file");
const bits = 16;
const stationViews = new Map();
let state = null;
let baseline = null;
let online = false;
let reading = null;
let writing = null;
let importing = false;
let hardwareReading = false;

const bitSet = (mask, bit) => (mask & (1 << bit)) !== 0;
const normalizeProgram = (program) => program.replace(/\r\n?/g, "\n");
const sameAddresses = (a, b) => a.length === b.length && a.every((value, i) => value === b[i]);
const sameProject = (a, b) => a.program === b.program && sameAddresses(a.addresses, b.addresses);
const projectOf = (snapshot) => ({
  addresses: snapshot.stations.map((station) => station.address),
  program: snapshot.program,
});

function validAddresses(addresses) {
  return Array.isArray(addresses) && addresses.length > 0 && addresses.every((address) =>
    Number.isInteger(address) && address >= 0 && address <= 125 && address !== 2)
    && new Set(addresses).size === addresses.length;
}

function readAddresses() {
  const value = addressesField.value.trim();
  if (!value) return null;
  const parts = value.split(/\s*,\s*|\s+/);
  if (!parts.every((part) => /^[0-9]+$/.test(part))) return null;
  const addresses = parts.map(Number);
  return validAddresses(addresses) ? addresses : null;
}

function dirty(addresses = readAddresses()) {
  return baseline !== null && (editor.value !== normalizeProgram(baseline.program)
    || addresses === null || !sameAddresses(addresses, baseline.addresses));
}

function warnBeforeUnload(event) {
  event.preventDefault();
  event.returnValue = "";
}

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
  const addresses = readAddresses();
  const changed = dirty(addresses);
  const conflict = state && !sameProject(baseline, projectOf(state));
  editor.disabled = state === null;
  addressesField.disabled = state?.mode !== "STOP";
  addressesField.setAttribute("aria-invalid", String(addresses === null));
  byId("run").disabled = !enabled || importing || state.mode === "RUN" || changed || conflict;
  byId("stop").disabled = !enabled || state.mode === "STOP";
  byId("save").disabled = !enabled || importing || state.mode !== "STOP"
    || !changed || conflict || addresses === null;
  byId("discard").disabled = !enabled || importing || (!changed && !conflict);
  byId("export").disabled = !state || addresses === null;
  byId("import").disabled = !state || importing;
  setText(byId("draft"), !state ? "" : conflict
    ? "Serverprojekt geändert. Der Entwurf bleibt erhalten. Sichern Sie ihn vor dem Laden des Serverstands."
      + (addresses === null ? " Die Adressliste muss für den JSON-Export gültig sein." : "")
    : addresses === null ? "Ungültige Adressliste: nur eindeutige ganze Zahlen von 0 bis 125, außer 2."
      : changed ? "Ungespeicherte Änderungen" : "Entspricht dem zuletzt gelesenen Simulatorprojekt");
  if (changed) window.addEventListener("beforeunload", warnBeforeUnload);
  else window.removeEventListener("beforeunload", warnBeforeUnload);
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

function showDraft(project) {
  editor.value = normalizeProgram(project.program);
  addressesField.value = project.addresses.join(", ");
}

function applyState(next, { discard = false, savedDraft = null } = {}) {
  const project = projectOf(next);
  if (savedDraft) {
    // Nach dem Absenden bearbeitete Felder nicht durch die Antwort ersetzen.
    if (editor.value === savedDraft.program) editor.value = normalizeProgram(project.program);
    if (addressesField.value === savedDraft.addressText) addressesField.value = project.addresses.join(", ");
    baseline = project;
  } else if (discard || (writing !== "project" && !dirty() && (!baseline || !sameProject(baseline, project)))) {
    baseline = project;
    showDraft(project);
  }
  state = next;
  online = true;
  const mode = byId("mode");
  mode.dataset.mode = state.mode;
  setText(mode, "Modus: " + state.mode);
  setText(byId("cycle"), "Rechenzeit: " + state.cycle_ms.toFixed(3) + " ms");
  setText(byId("connection"), "Simulator verbunden");
  renderStations(state.stations);
  updateControls();
}

async function requestJSON(path, payload) {
  const response = await fetch("/api/" + path, {
    method: payload === undefined ? "GET" : "POST",
    headers: payload === undefined ? undefined : { "Content-Type": "application/json" },
    body: payload === undefined ? undefined : JSON.stringify(payload),
    cache: "no-store",
    signal: AbortSignal.timeout(5000),
  });
  const data = await response.json().catch(() => null);
  if (response.status === 404 && (path === "project" || path === "hardware")) {
    throw new Error("/api/" + path + " auf diesem Server nicht verfügbar (HTTP 404).");
  }
  if (typeof data?.error === "string") throw new Error(data.error);
  if (!response.ok) throw new Error("HTTP " + response.status);
  return data;
}

async function requestState(path, payload) {
  const data = await requestJSON(path, payload);
  if (!data || !["RUN", "STOP"].includes(data.mode) || !Number.isFinite(data.cycle_ms)
      || typeof data.program !== "string" || !Array.isArray(data.stations)
      || !data.stations.every((station) => station
        && Number.isInteger(station.inputs) && Number.isInteger(station.outputs))
      || !validAddresses(data.stations.map((station) => station.address))) {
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
  reading = requestState("state")
    .then((next) => applyState(next))
    .catch((error) => {
      online = false;
      const prefix = state ? "Zustand nicht aktuell: " : "Zustand nicht verfügbar: ";
      setText(byId("connection"), prefix + errorText(error));
      updateControls();
    })
    .finally(() => { reading = null; });
}

async function write(path, payload, savedDraft = null) {
  if (writing || !online) return;
  const startProject = baseline;
  writing = path;
  updateControls();
  setText(byId("feedback"), "Übertrage Änderung …");
  try {
    // Ein älterer GET darf eine bestätigte Änderung nicht überschreiben.
    await reading;
    if (path === "mode" && payload.mode === "RUN"
        && (!online || dirty() || importing || !sameProject(startProject, projectOf(state)))) {
      setText(byId("feedback"), "Start abgebrochen: Prüfen Sie den aktuellen Projektstand.");
      return;
    }
    const next = await requestState(path, payload);
    applyState(next, { savedDraft });
    setText(byId("feedback"), savedDraft ? "Projekt gespeichert." : "Änderung übernommen.");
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

editor.addEventListener("input", updateControls);
addressesField.addEventListener("input", updateControls);
byId("save").addEventListener("click", () => {
  if (byId("save").disabled) return;
  const program = editor.value;
  void write("project", { addresses: readAddresses(), program, expected: baseline },
    { program, addressText: addressesField.value });
});
byId("discard").addEventListener("click", () => {
  if (!state || (dirty() && !window.confirm("Entwurf verwerfen und Serverstand laden?"))) return;
  applyState(state, { discard: true });
  setText(byId("feedback"), "Serverstand geladen.");
});
byId("run").addEventListener("click", () => void write("mode", { mode: "RUN" }));
byId("stop").addEventListener("click", () => void write("mode", { mode: "STOP" }));

byId("export").addEventListener("click", () => {
  const addresses = readAddresses();
  if (!addresses) return;
  const project = { version: 1, addresses, program: editor.value };
  const url = URL.createObjectURL(new Blob([JSON.stringify(project, null, 2) + "\n"], {
    type: "application/json",
  }));
  const link = element("a");
  link.href = url;
  link.download = "sentinel-projekt.json";
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
});

byId("import").addEventListener("click", () => projectFile.click());
projectFile.addEventListener("change", async () => {
  const file = projectFile.files[0];
  projectFile.value = "";
  if (!file || importing) return;
  importing = true;
  updateControls();
  try {
    const project = JSON.parse(await file.text());
    if (project?.version !== 1 || !validAddresses(project.addresses) || typeof project.program !== "string") {
      throw new Error("Erwartet: Version 1, gültige Stationsadressen und Programmtext.");
    }
    if (dirty() && !window.confirm("Ungespeicherten Entwurf durch die importierte Datei ersetzen?")) return;
    showDraft(project);
    setText(byId("feedback"), "Nur als Entwurf importiert. Zum Übernehmen in STOP speichern.");
  } catch (error) {
    setText(byId("feedback"), "Import fehlgeschlagen: " + errorText(error));
  } finally {
    importing = false;
    updateControls();
  }
});

async function pollHardware() {
  if (hardwareReading) return;
  hardwareReading = true;
  try {
    const data = await requestJSON("hardware");
    if (typeof data?.active !== "boolean" || !Array.isArray(data.stations)
        || typeof data.message !== "string"
        || (data.timestamp !== null && !Number.isFinite(data.timestamp))) {
      throw new Error("Ungültige Diagnoseantwort");
    }
    setText(byId("hardware-status"), data.active ? "Hardware aktiv" : "Hardware inaktiv");
    setText(byId("hardware-message"), data.message);
    setText(byId("hardware-timestamp"), "Zeitstempel: " + (data.timestamp ?? "—"));
    setText(byId("hardware-summary"), "Diagnosedaten · Stationen: " + data.stations.length);
    setText(byId("hardware-stations"), data.stations.length ? JSON.stringify(data.stations, null, 2) : "Keine Stationen gemeldet.");
    byId("hardware-details").hidden = false;
  } catch (error) {
    setText(byId("hardware-status"), "Hardwarediagnose nicht verfügbar: " + errorText(error));
    setText(byId("hardware-message"), "");
    setText(byId("hardware-timestamp"), "");
    byId("hardware-details").hidden = true;
  } finally {
    hardwareReading = false;
  }
}

poll();
setInterval(poll, 750);
pollHardware();
setInterval(pollHardware, 3000);
