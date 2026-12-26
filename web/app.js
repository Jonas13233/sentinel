"use strict";

const byId = (id) => document.getElementById(id);
byId("open-live").href = "https://" + location.hostname + ":8443/";
const editor = byId("editor");
const addressesField = byId("addresses");
const projectFile = byId("project-file");
const symbolRows = byId("symbol-rows");
const addSymbol = byId("add-symbol");
const validateButton = byId("validate");
const diagnostics = byId("diagnostics");
const bits = 16;
// Keep the offline symbol checks in sync with runtime.py's _ST_KEYWORDS.
const stKeywords = new Set(`
  ABSTRACT ACTION AND ANY ANY_BIT ANY_DATE ANY_DERIVED ANY_ELEMENTARY ANY_INT
  ANY_MAGNITUDE ANY_NUM ANY_REAL ANY_STRING ARRAY AS AT BOOL BYTE BY CASE CHAR
  CLASS CONFIGURATION CONSTANT CONTINUE DATE DATE_AND_TIME DINT DO DT DWORD ELSE
  ELSIF END_ACTION END_CASE END_CLASS END_CONFIGURATION END_FOR END_FUNCTION
  END_FUNCTION_BLOCK END_IF END_INTERFACE END_METHOD END_NAMESPACE END_PROGRAM
  END_REPEAT END_RESOURCE END_STEP END_STRUCT END_TRANSITION END_TYPE END_VAR
  END_WHILE EN ENO EXIT EXTENDS F_EDGE FALSE FINAL FOR FROM FUNCTION FUNCTION_BLOCK
  IF IMPLEMENTS INITIAL_STEP INT INTERFACE INTERNAL LDATE LDATE_AND_TIME LDT LINT
  LREAL LTIME LTIME_OF_DAY LTOD LWORD METHOD MOD NAMESPACE NON_RETAIN NOT NULL OF
  ON OR OVERRIDE POINTER PRIVATE PROGRAM PROTECTED PUBLIC R_EDGE READ_ONLY
  READ_WRITE REAL REF REF_TO REPEAT RESOURCE RETAIN RETURN SINT STEP STRING STRUCT
  SUPER TASK THEN THIS TIME TIME_OF_DAY TO TOD TRANSITION TRUE TYPE UDINT UINT
  ULINT UNTIL USINT USING VAR VAR_ACCESS VAR_CONFIG VAR_EXTERNAL VAR_GLOBAL
  VAR_IN_OUT VAR_INPUT VAR_INST VAR_OUTPUT VAR_TEMP VOID WCHAR WHILE WITH WORD
  WSTRING XOR
`.trim().split(/\s+/));
const symbolControls = { name: "Name", address: "Station", port: "Port", bit: "Bit", remove: "Entfernen" };
const diagnosticFields = { program: "Programm", symbols: "Symbole", addresses: "Stationsadressen", project: "Projekt" };
const stationViews = new Map();
const symbolViews = [];
const localViews = new Map();
let state = null;
let baseline = null;
let online = false;
let reading = null;
let writing = null;
let importing = false;
let hardwareReading = false;
let validationDraft = null;
const simulatorFreshnessMs = 1500;
const simulatorListeners = new Set();
let simulatorDeadline = null;
let simulatorExpiryTimer = null;
let simulatorPageActive = true;
let simulatorEpoch = 0;
let simulatorDraft = null;

const bitSet = (mask, bit) => (mask & (1 << bit)) !== 0;
const normalizeProgram = (program) => program.replace(/\r\n?/g, "\n");
const sameAddresses = (a, b) => a === b || (a !== null && b !== null
  && a.length === b.length && a.every((value, i) => value === b[i]));
const sameSymbol = (a, b) => a.name === b.name && a.address === b.address && a.port === b.port && a.bit === b.bit;
const sameSymbols = (a, b) => a.length === b.length && a.every((symbol, i) => sameSymbol(symbol, b[i]));
const sameProject = (a, b) => a.program === b.program && sameAddresses(a.addresses, b.addresses)
  && sameSymbols(a.symbols, b.symbols);
const projectOf = (snapshot) => ({
  addresses: snapshot.stations.map((station) => station.address),
  program: snapshot.program,
  symbols: (snapshot.symbols ?? []).map(({ name, address, port, bit }) => ({ name, address, port, bit })),
});
const addressMessage = "Ungültige Adressliste: nur eindeutige ganze Zahlen von 0 bis 125, außer 2.";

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

function symbolProblem(symbols, addresses) {
  if (!Array.isArray(symbols)) return { message: "Die Symbolliste muss ein Array sein." };
  const names = new Set();
  const signals = new Set();
  for (const [index, symbol] of symbols.entries()) {
    const problem = (key, message) => ({ index, key, message: `Symbol ${index + 1}: ${message}` });
    if (!symbol || typeof symbol !== "object" || Object.keys(symbol).length !== 4
        || !["name", "address", "port", "bit"].every((key) => Object.hasOwn(symbol, key))) {
      return problem("name", "Name, Station, Port und Bit sind erforderlich.");
    }
    const { name } = symbol;
    if (typeof name !== "string" || !/^[A-Za-z_][A-Za-z0-9_]*$/.test(name)) {
      return problem("name", "Name muss ein ASCII-Bezeichner sein (z. B. Start_1).");
    }
    const folded = name.toUpperCase();
    if (stKeywords.has(folded) || /^S[0-9]+$/.test(folded)) {
      return problem("name", "Der Name ist reserviert.");
    }
    if (names.has(folded)) return problem("name", "Der Name ist bereits vergeben (Groß-/Kleinschreibung egal).");
    names.add(folded);
    if (!Number.isInteger(symbol.address) || (addresses && !addresses.includes(symbol.address))) {
      return problem("address", "Eine Station aus der Adressliste wählen.");
    }
    if (symbol.port !== "I" && symbol.port !== "Q") return problem("port", "Port muss I oder Q sein.");
    if (!Number.isInteger(symbol.bit) || symbol.bit < 0 || symbol.bit >= bits) {
      return problem("bit", "Bit muss eine ganze Zahl von 0 bis 15 sein.");
    }
    const signal = `${symbol.address}.${symbol.port}${symbol.bit}`;
    if (signals.has(signal)) return problem("bit", "Dieses Signal ist bereits einem Symbol zugeordnet.");
    signals.add(signal);
  }
  return null;
}

function readSymbols() {
  return symbolViews.map(({ name, address, port, bit }) => ({
    name: name.value,
    address: address.value === "" ? null : Number(address.value),
    port: port.value,
    bit: Number(bit.value),
  }));
}

function readDraft() {
  return { addresses: readAddresses(), program: normalizeProgram(editor.value), symbols: readSymbols() };
}

function getSimulatorSnapshot() {
  if (importing) return {
    project: null, error: "ST-Projektdatei wird importiert. Warten Sie, bis der Import abgeschlossen ist.",
    stations: null, mode: null,
  };
  const draft = readDraft();
  const error = !validAddresses(draft.addresses) ? addressMessage
    : draft.symbols.length === 0 || draft.symbols.length > 256 ? "Für das Mapping sind 1 bis 256 Symbole erforderlich."
    : symbolProblem(draft.symbols, draft.addresses)?.message ?? null;
  const project = error === null ? draft : null;
  let stations = null;
  let mode = null;
  if (project && state && baseline && online && !writing && !state.scan_error
      && simulatorPageVisible() && simulatorDeadline !== null && performance.now() < simulatorDeadline) {
    const confirmed = projectOf(state);
    if (sameProject(baseline, confirmed) && sameProject(project, confirmed)) {
      stations = state.stations.map(({ address, inputs, outputs }) => ({ address, inputs, outputs }));
      mode = state.mode;
    }
  }
  return { project, error, stations, mode };
}

window.SentinelSimulatorSnapshot = {
  get: getSimulatorSnapshot,
  subscribe(listener) {
    if (typeof listener !== "function") throw new TypeError("Ein Listener muss eine Funktion sein.");
    const subscription = { listener };
    simulatorListeners.add(subscription);
    return () => { simulatorListeners.delete(subscription); };
  },
};

function notifySimulatorSnapshot() {
  for (const subscription of [...simulatorListeners]) {
    if (!simulatorListeners.has(subscription)) continue;
    try {
      const listener = subscription.listener;
      const result = listener();
      if (result?.then) void Promise.resolve(result).catch(() => {});
    } catch {
      // A mapping listener must not interrupt state handling or other listeners.
    }
  }
}

function clearSimulatorConfirmation() {
  simulatorDeadline = null;
  if (simulatorExpiryTimer !== null) clearTimeout(simulatorExpiryTimer);
  simulatorExpiryTimer = null;
}

function simulatorPageVisible() {
  return simulatorPageActive && !document.hidden;
}

function confirmSimulatorRead({ started, epoch }) {
  clearSimulatorConfirmation();
  const deadline = started + simulatorFreshnessMs;
  if (!simulatorPageVisible() || importing || epoch !== simulatorEpoch || performance.now() >= deadline) return;
  simulatorDeadline = deadline;
  function expire() {
    const remaining = deadline - performance.now();
    if (remaining > 0) {
      simulatorExpiryTimer = setTimeout(expire, Math.ceil(remaining));
      return;
    }
    clearSimulatorConfirmation();
    notifySimulatorSnapshot();
  }
  simulatorExpiryTimer = setTimeout(expire, Math.ceil(deadline - performance.now()));
}

function invalidateSimulatorConfirmation() {
  simulatorEpoch++;
  clearSimulatorConfirmation();
}

function invalidateSimulatorPage() {
  invalidateSimulatorConfirmation();
  notifySimulatorSnapshot();
}

function dirty(draft = readDraft()) {
  return baseline !== null && (draft.program !== normalizeProgram(baseline.program)
    || draft.addresses === null || !sameAddresses(draft.addresses, baseline.addresses)
    || !sameSymbols(draft.symbols, baseline.symbols));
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
  const draft = readDraft();
  // Reverting an edit must not revive values from a GET started before the revert.
  if (simulatorDraft && !sameProject(simulatorDraft, draft)) invalidateSimulatorConfirmation();
  simulatorDraft = draft;
  const { addresses } = draft;
  const problem = symbolProblem(draft.symbols, addresses);
  const invalid = (addresses === null ? addressMessage : problem?.message) ?? "";
  const changed = dirty(draft);
  const conflict = state && !sameProject(baseline, projectOf(state));
  editor.disabled = state === null;
  addressesField.disabled = state?.mode !== "STOP";
  addressesField.setAttribute("aria-invalid", String(addresses === null));
  byId("run").disabled = !enabled || importing || state.mode === "RUN" || changed || conflict;
  byId("stop").disabled = !enabled || state.mode === "STOP";
  byId("save").disabled = !enabled || importing || state.mode !== "STOP" || !changed || conflict || !!invalid;
  byId("discard").disabled = !enabled || importing || (!changed && !conflict);
  byId("export").disabled = !state || !!invalid;
  byId("import").disabled = !state || importing;
  validateButton.disabled = !online || importing;
  addSymbol.disabled = !state;
  setText(byId("draft"), !state ? "" : conflict
    ? "Serverprojekt geändert. Der Entwurf bleibt erhalten. Sichern Sie ihn vor dem Laden des Serverstands."
      + (invalid ? ` Für den JSON-Export korrigieren: ${invalid}` : "")
    : invalid || (changed ? "Ungespeicherte Änderungen" : "Entspricht dem zuletzt gelesenen Simulatorprojekt"));
  if (changed) window.addEventListener("beforeunload", warnBeforeUnload);
  else window.removeEventListener("beforeunload", warnBeforeUnload);
  for (const view of stationViews.values()) {
    for (const button of view.inputs) button.disabled = !enabled;
    setText(view.status, online ? "Im Simulator vorhanden" : "E/A-Werte nicht verfügbar");
  }
  updateSymbolRows(draft, problem);
  if (validationDraft && (!online || !validationIsCurrent(validationDraft, draft))) clearValidation();
  bench?.sync(draft);
  library?.sync(draft);
  notifySimulatorSnapshot();
}

function setInputValue(field, value) {
  if (field.value === value) return;
  const { selectionStart, selectionEnd, selectionDirection, scrollLeft, scrollTop } = field;
  field.value = value;
  field.setSelectionRange(selectionStart, selectionEnd, selectionDirection);
  field.scrollLeft = scrollLeft;
  field.scrollTop = scrollTop;
}

function option(value, label) {
  const node = element("option", label);
  node.value = value;
  return node;
}

function setStationOptions(view, addresses, selected = view.address.value) {
  const key = addresses?.join(",") ?? "";
  const missing = selected !== "" && !addresses?.includes(Number(selected)) ? selected : "";
  if (view.addressKey !== key || view.missingAddress !== missing) {
    const options = [option("", "Station wählen"), ...(addresses ?? []).map((address) => option(String(address), "S" + address))];
    if (missing) {
      // Preserve mappings to removed stations in the draft until corrected or removed.
      const orphan = option(missing, "S" + missing + " (nicht in der Adressliste)");
      orphan.disabled = true;
      options.push(orphan);
    }
    view.address.replaceChildren(...options);
    view.addressKey = key;
    view.missingAddress = missing;
  }
  if (view.address.value !== selected) view.address.value = selected;
}

function createSymbolRow() {
  const row = element("tr");
  const name = element("input");
  name.type = "text";
  name.autocomplete = "off";
  name.spellcheck = false;
  const address = element("select");
  const port = element("select");
  port.append(option("I", "I"), option("Q", "Q"));
  const bit = element("select");
  for (let i = 0; i < bits; i++) bit.append(option(String(i), String(i)));
  const value = element("span", "—");
  const remove = element("button", "Entfernen");
  remove.type = "button";
  const view = { row, name, address, port, bit, value, remove };
  for (const control of [name, address, port, bit, value, remove]) {
    const cell = element("td");
    cell.append(control);
    row.append(cell);
  }
  name.addEventListener("input", updateControls);
  for (const select of [address, port, bit]) {
    select.addEventListener("input", updateControls);
    select.addEventListener("change", updateControls);
  }
  remove.addEventListener("click", () => {
    const index = symbolViews.indexOf(view);
    symbolViews.splice(index, 1);
    row.remove();
    updateControls();
    (symbolViews[index]?.name ?? symbolViews[index - 1]?.name ?? addSymbol).focus();
  });
  symbolViews.push(view);
  symbolRows.append(row);
  return view;
}

function updateSymbolRows(draft, problem) {
  if (!symbolViews.length) return;
  const saved = new Map((state?.symbols ?? []).map((symbol) => [symbol.name, symbol]));
  const stations = new Map((state?.stations ?? []).map((station) => [station.address, station]));
  const ambiguous = new Set();
  const seen = new Set();
  for (const { name } of draft.symbols) {
    const folded = name.toUpperCase();
    if (seen.has(folded)) ambiguous.add(folded);
    seen.add(folded);
  }
  for (const [index, view] of symbolViews.entries()) {
    setStationOptions(view, draft.addresses);
    for (const [key, label] of Object.entries(symbolControls)) {
      const control = view[key];
      const ariaLabel = `Symbol ${index + 1}: ${label}`;
      if (control.getAttribute("aria-label") !== ariaLabel) control.setAttribute("aria-label", ariaLabel);
      if (key !== "remove") {
        const invalid = String(problem?.index === index && problem.key === key);
        if (control.getAttribute("aria-invalid") !== invalid) control.setAttribute("aria-invalid", invalid);
      }
    }
    const symbol = draft.symbols[index];
    const stored = !ambiguous.has(symbol.name.toUpperCase()) && saved.get(symbol.name);
    const station = stored && sameSymbol(symbol, stored) ? stations.get(stored.address) : null;
    setText(view.value, online && station
      ? (bitSet(symbol.port === "I" ? station.inputs : station.outputs, symbol.bit) ? "TRUE" : "FALSE")
      : "—");
    const title = station ? (online ? "Gespeicherte Zuordnung" : "Wert nicht aktuell") : "Keine eindeutige gespeicherte Zuordnung";
    if (view.value.title !== title) view.value.title = title;
  }
}

function setDraftSymbols(symbols, addresses) {
  while (symbolViews.length > symbols.length) symbolViews.pop().row.remove();
  for (const [index, symbol] of symbols.entries()) {
    const view = symbolViews[index] ?? createSymbolRow();
    setInputValue(view.name, symbol.name);
    setStationOptions(view, addresses, String(symbol.address));
    if (view.port.value !== symbol.port) view.port.value = symbol.port;
    if (view.bit.value !== String(symbol.bit)) view.bit.value = String(symbol.bit);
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
      const input = view.inputs[bit];
      const output = view.outputs[bit];
      if (online) {
        const inputSet = bitSet(station.inputs, bit);
        const outputSet = bitSet(station.outputs, bit);
        input.setAttribute("aria-pressed", String(inputSet));
        output.dataset.active = String(outputSet);
        setText(input, `I${bit}: ${Number(inputSet)}`);
        setText(output, `Q${bit}: ${Number(outputSet)}`);
      } else {
        input.removeAttribute("aria-pressed");
        delete output.dataset.active;
        setText(input, `I${bit}: —`);
        setText(output, `Q${bit}: —`);
      }
    }
  }
  setText(byId("station-summary"), stations.length
    ? stations.length + (stations.length === 1 ? " Station" : " Stationen")
    : "Keine Stationen im Simulationszustand.");
}

function renderLocals() {
  const values = online ? state?.locals : null;
  const entries = values && typeof values === "object" && !Array.isArray(values)
    ? Object.entries(values).filter(([, value]) => typeof value === "boolean" || Number.isSafeInteger(value))
    : [];
  byId("local-observation").hidden = entries.length === 0;
  const rows = byId("local-rows");
  if (entries.length !== localViews.size || entries.some(([name]) => !localViews.has(name))) {
    localViews.clear();
    rows.replaceChildren(...entries.map(([name]) => name).sort().map((name) => {
      const row = element("tr");
      const heading = element("th", name);
      heading.scope = "row";
      const value = element("td");
      localViews.set(name, value);
      row.append(heading, value);
      return row;
    }));
  }
  for (const [name, value] of entries) {
    const text = typeof value === "boolean" ? (value ? "TRUE" : "FALSE")
      : name.endsWith(".ET") ? `${value} ms` : String(value);
    setText(localViews.get(name), text);
  }
}

function setProgram(program) {
  const value = normalizeProgram(program);
  if (editor.value !== value) {
    setInputValue(editor, value);
    window.STEditor?.refresh();
  }
}

function showDraft(project) {
  bench?.invalidateDraft();
  library?.invalidateDraft();
  setProgram(project.program);
  setInputValue(addressesField, project.addresses.join(", "));
  setDraftSymbols(project.symbols, project.addresses);
}

function applyState(next, { discard = false, savedDraft = null, simulatorRead = null } = {}) {
  const project = projectOf(next);
  if (savedDraft) {
    // Nach dem Absenden bearbeitete Felder nicht durch die Antwort ersetzen.
    if (editor.value === savedDraft.program) setProgram(project.program);
    if (addressesField.value === savedDraft.addressText) setInputValue(addressesField, project.addresses.join(", "));
    if (sameSymbols(readSymbols(), savedDraft.symbols)) setDraftSymbols(project.symbols, readAddresses());
    baseline = project;
  } else if (discard || (writing !== "project" && (!baseline || (!sameProject(baseline, project) && !dirty())))) {
    baseline = project;
    showDraft(project);
    // Adopting this GET's own project is not a local draft change.
    if (simulatorRead) simulatorDraft = readDraft();
  }
  state = next;
  online = true;
  setText(byId("connection"), "Simulator verbunden");
  renderRuntime();
  if (simulatorRead) confirmSimulatorRead(simulatorRead);
  updateControls();
}

function renderRuntime() {
  const mode = byId("mode");
  if (online) mode.dataset.mode = state.mode;
  else delete mode.dataset.mode;
  setText(mode, "Modus: " + (online ? state.mode : "—"));
  setText(byId("cycle"), "Rechenzeit: " + (online ? state.cycle_ms.toFixed(3) + " ms" : "—"));
  const scanError = state?.mode === "STOP" && state.scan_error;
  setText(byId("scan-error"), !scanError ? "" : online
    ? `Scanfehler – Simulator in STOP: ${scanError} Erneut starten nur mit RUN.`
    : `Zuletzt gemeldeter Scanfehler (STOP): ${scanError}`);
  if (state) renderStations(state.stations);
  renderLocals();
}

function markOffline(message) {
  online = false;
  clearSimulatorConfirmation();
  setText(byId("connection"), message);
  renderRuntime();
}

async function requestJSON(path, payload, options = {}) {
  const response = await fetch("/api/" + path, {
    method: payload === undefined ? "GET" : "POST",
    headers: payload === undefined ? undefined : { "Content-Type": "application/json" },
    body: payload === undefined ? undefined : JSON.stringify(payload),
    cache: "no-store",
    signal: AbortSignal.timeout(5000),
    ...options,
  });
  const data = await response.json().catch(() => null);
  if (response.status === 404 && ["project", "validate", "hardware", "bench-preview", "library-preview"].includes(path)) {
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
      || (Object.hasOwn(data, "scan_error") && typeof data.scan_error !== "string")
      || !data.stations.every((station) => station
        && Number.isInteger(station.inputs) && Number.isInteger(station.outputs))
      || !validAddresses(data.stations.map((station) => station.address))
      || (Object.hasOwn(data, "symbols") && symbolProblem(data.symbols, data.stations.map((station) => station.address)))) {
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
  // Count the whole GET, including parsing, and bind it to the current page and draft.
  const simulatorRead = {
    started: performance.now(),
    epoch: simulatorPageVisible() && !importing ? simulatorEpoch : null,
  };
  reading = requestState("state")
    .then((next) => applyState(next, { simulatorRead }))
    .catch((error) => {
      const prefix = state ? "Zustand nicht aktuell: " : "Zustand nicht verfügbar: ";
      markOffline(prefix + errorText(error));
      updateControls();
    })
    .finally(() => { reading = null; });
}

async function write(path, payload, savedDraft = null) {
  if (writing || !online) return;
  writing = path;
  updateControls();
  setText(byId("feedback"), "Übertrage Änderung …");
  try {
    // Ein älterer GET darf eine bestätigte Änderung nicht überschreiben.
    await reading;
    if (path === "mode" && payload.mode === "RUN"
        && (!online || dirty() || importing || !sameProject(payload.expected, projectOf(state)))) {
      setText(byId("feedback"), "Start abgebrochen: Prüfen Sie den aktuellen Projektstand.");
      return;
    }
    if (path === "project" && (!online || state.mode !== "STOP" || !sameProject(payload.expected, projectOf(state)))) {
      setText(byId("feedback"), "Speichern abgebrochen: Prüfen Sie den aktuellen Projektstand und Modus.");
      return;
    }
    // Ein noch online angefordertes STOP benötigt nach dem GET keinen aktuellen Zustand.
    if (!online && !(path === "mode" && payload.mode === "STOP")) {
      setText(byId("feedback"), "Änderung abgebrochen: Aktueller Zustand nicht verfügbar.");
      return;
    }
    // A write may change the observed values. Only the next fresh GET confirms them again.
    clearSimulatorConfirmation();
    const next = await requestState(path, payload);
    applyState(next, { savedDraft });
    const failedStart = path === "mode" && payload.mode === "RUN" && next.mode === "STOP" && next.scan_error;
    setText(byId("feedback"), savedDraft
      ? (dirty() ? "Projekt gespeichert. Neuere Änderungen bleiben im Entwurf." : "Projekt gespeichert.")
      : failedStart ? "RUN fehlgeschlagen: Simulator bleibt in STOP." : "Änderung übernommen.");
  } catch (error) {
    markOffline("Zustand unbestätigt – erneute Abfrage");
    setText(byId("feedback"), "Änderung nicht bestätigt: " + errorText(error));
  } finally {
    writing = null;
    updateControls();
    if (!online) poll();
  }
}

function validationIsCurrent(snapshot, draft = readDraft()) {
  return validationDraft === snapshot && snapshot.addressText === addressesField.value
    && snapshot.program === draft.program && sameSymbols(snapshot.symbols, draft.symbols);
}

function clearValidation() {
  validationDraft = null;
  setText(diagnostics, "");
  diagnostics.removeAttribute("aria-busy");
}

function showDiagnostics(valid, entries, problem = null) {
  diagnostics.removeAttribute("aria-busy");
  const status = element("p", valid ? "Entwurf ist gültig." : "Entwurf ist ungültig.");
  const list = element("ul");
  for (const entry of entries) {
    const item = element("li");
    const position = entry.line === undefined ? "" : ` · Zeile ${entry.line}, Spalte ${entry.column ?? 1}`;
    item.append(element("span", `${diagnosticFields[entry.field]}${position}: ${entry.message}`));
    let go;
    if (entry.field === "program" && entry.line !== undefined) {
      go = () => window.STEditor?.locate(entry.line, entry.column ?? 1);
    } else if (entry.field === "symbols") {
      const control = problem ? symbolViews[problem.index]?.[problem.key] : null;
      go = () => (control ?? symbolViews[0]?.name ?? addSymbol).focus();
    } else if (entry.field === "addresses" && !addressesField.disabled) {
      go = () => addressesField.focus();
    }
    if (go) {
      const button = element("button", "Zur Fehlerstelle");
      button.type = "button";
      button.addEventListener("click", go);
      item.append(" ", button);
    }
    list.append(item);
  }
  diagnostics.replaceChildren(status);
  if (entries.length) diagnostics.append(list);
}

function validDiagnostic(entry) {
  const validPosition = (value) => value === undefined || (Number.isSafeInteger(value) && value >= 1);
  return entry && typeof entry.message === "string" && typeof entry.field === "string"
    && Object.hasOwn(diagnosticFields, entry.field) && validPosition(entry.line) && validPosition(entry.column);
}

async function validateDraft() {
  if (!online || importing) return;
  const draft = readDraft();
  const snapshot = { ...draft, addressText: addressesField.value };
  validationDraft = snapshot;
  if (!draft.addresses) {
    showDiagnostics(false, [{ field: "addresses", message: addressMessage }]);
    return;
  }
  const problem = symbolProblem(draft.symbols, draft.addresses);
  if (draft.symbols.some(({ address }) => address === null)) {
    // An unselected station cannot be represented as a numeric API address.
    showDiagnostics(false, [{ field: "symbols", message: problem.message }], problem);
    return;
  }
  setText(diagnostics, "Prüfe Entwurf …");
  diagnostics.setAttribute("aria-busy", "true");
  try {
    const data = await requestJSON("validate", draft);
    if (!validationIsCurrent(snapshot)) return;
    if (typeof data?.valid !== "boolean" || !Array.isArray(data.diagnostics) || !data.diagnostics.every(validDiagnostic)) {
      throw new Error("Ungültige Prüfantwort");
    }
    showDiagnostics(data.valid, data.diagnostics, problem);
  } catch (error) {
    if (!validationIsCurrent(snapshot)) return;
    diagnostics.removeAttribute("aria-busy");
    setText(diagnostics, "Prüfung nicht möglich: " + errorText(error));
  } finally {
    if (validationDraft === snapshot && !validationIsCurrent(snapshot)) clearValidation();
  }
}

function mountBenchTransfer() {
  const inspectButton = byId("bench-inspect");
  const mappingPanel = byId("bench-mapping");
  const channelList = byId("bench-channels");
  const previewButton = byId("bench-preview");
  const status = byId("bench-status");
  const result = byId("bench-result");
  const program = byId("bench-program");
  const truth = byId("bench-truth");
  const warning = byId("bench-warning");
  const confirmation = byId("bench-confirm");
  const download = byId("bench-download");
  const inputTargets = [["S3.I0", "Schalter"], ["S3.I1", "Hilfskontakt"]];
  const outputTargets = [["S2.Q0", "Schütz"]];
  let snapshot = null;
  let channels = [];
  let pending = null;
  let preview = null;

  function projectMatches(draft = readDraft()) {
    return snapshot && snapshot.addressText === addressesField.value && snapshot.project.program === draft.program
      && sameSymbols(snapshot.project.symbols, draft.symbols);
  }

  function currentMapping() {
    const entries = channels.map(({ source, select }) => [source, select.value]);
    const targets = entries.map(([, target]) => target);
    return targets.length && targets.every(Boolean) && new Set(targets).size === targets.length
      ? Object.fromEntries(entries) : null;
  }

  function mappingMatches(mapping) {
    const current = currentMapping();
    return current !== null && channels.every(({ source }) => mapping[source] === current[source]);
  }

  function clearPreview() {
    preview = null;
    confirmation.checked = false;
    result.hidden = true;
    program.textContent = "";
    truth.replaceChildren();
    warning.hidden = true;
    warning.textContent = "";
  }

  function clearRequest() {
    // Eine verspätete Antwort darf weder einen neueren Stand noch dessen Meldung ersetzen.
    pending = null;
    status.removeAttribute("aria-busy");
  }

  function invalidateDraft() {
    if (!snapshot) return;
    snapshot = null;
    channels = [];
    channelList.replaceChildren();
    mappingPanel.hidden = true;
    clearRequest();
    clearPreview();
    setText(status, "Entwurf geändert oder neu geladen. Ermitteln Sie die Kanäle erneut.");
  }

  function sync(draft = readDraft()) {
    if (snapshot && !projectMatches(draft)) invalidateDraft();
    const disabled = !state || importing;
    inspectButton.disabled = disabled || pending !== null;
    previewButton.disabled = disabled || pending !== null || !currentMapping();
    confirmation.disabled = disabled || !preview;
    download.disabled = confirmation.disabled || !confirmation.checked;
  }

  function mappingChanged() {
    clearRequest();
    clearPreview();
    const targets = channels.map(({ select }) => select.value).filter(Boolean);
    setText(status, new Set(targets).size !== targets.length ? "Jeder Zielkanal darf nur einmal belegt sein."
      : targets.length === channels.length ? "Zuordnung vollständig. Prüfen Sie die Vorschau."
        : "Wählen Sie für jeden Kanal ein Ziel.");
    sync();
  }

  function showChannels(data) {
    const allowed = new Set(snapshot.project.addresses.flatMap((address) =>
      ["I", "Q"].flatMap((port) => Array.from({ length: bits }, (_, bit) => `S${address}.${port}${bit}`))));
    if (!Array.isArray(data?.channels) || data.channels.length === 0
        || !data.channels.every((entry) => entry && allowed.has(entry.source)
          && (entry.name === null || typeof entry.name === "string"))
        || new Set(data.channels.map(({ source }) => source)).size !== data.channels.length) {
      throw new Error("Ungültige Kanalantwort");
    }
    channels = data.channels.map(({ source, name }, index) => {
      const select = element("select");
      select.id = `bench-target-${index}`;
      select.dataset.source = source;
      const targets = source.includes(".I") ? inputTargets : outputTargets;
      select.append(option("", "Ziel wählen"), ...targets.map(([target, role]) => option(target, `${target} · ${role}`)));
      select.addEventListener("input", mappingChanged);
      select.addEventListener("change", mappingChanged);
      const label = element("label");
      label.append(element("span", name === null ? source : `${source} · ${name}`), select);
      const row = element("li");
      row.append(label);
      channelList.append(row);
      return { source, name, select };
    });
    mappingPanel.hidden = false;
    setText(status, "Wählen Sie für jeden Kanal ein Ziel.");
  }

  function showPreview(data, mapping) {
    const rank = ({ switch: sw, feedback }) => Number(sw) * 2 + Number(feedback);
    if (typeof data?.program !== "string" || !data.program.trim() || typeof data.starts_on !== "boolean"
        || !Array.isArray(data.channels) || data.channels.length !== channels.length
        || !channels.every(({ source, name }) => data.channels.some((entry) =>
          entry && entry.source === source && entry.name === name && entry.target === mapping[source]))
        || !Array.isArray(data.truth) || data.truth.length !== 4
        || !data.truth.every((row) => row && [row.switch, row.feedback, row.command].every((v) => typeof v === "boolean"))
        || new Set(data.truth.map(rank)).size !== 4
        || data.truth.find((row) => rank(row) === 0).command !== data.starts_on) {
      throw new Error("Ungültige Vorschauantwort");
    }
    program.textContent = data.program;
    truth.replaceChildren(...[...data.truth].sort((a, b) => rank(a) - rank(b)).map(({ switch: sw, feedback, command }) => {
      const row = element("tr");
      row.append(...[sw, feedback, command].map((value) => element("td", value ? "EIN" : "AUS")));
      row.children[2].dataset.command = String(command);
      return row;
    }));
    warning.hidden = !data.starts_on;
    if (data.starts_on) setText(warning, "Warnung: Das Schütz-Soll ist bereits bei Schalter AUS und offenem Hilfskontakt EIN.");
    preview = { program: data.program, mapping };
    result.hidden = false;
    setText(status, "Vorschau geprüft. Vergleichen Sie die Ziellogik und bestätigen Sie den Entwurf vor dem Download.");
  }

  async function check(mapping) {
    const request = {};
    pending = request;
    status.setAttribute("aria-busy", "true");
    setText(status, mapping ? "Prüfe Ziellogik …" : "Ermittle verwendete Kanäle …");
    sync();
    try {
      const payload = { project: snapshot.project };
      if (mapping) payload.mapping = mapping;
      const data = await requestJSON("bench-preview", payload, { mode: "same-origin", redirect: "error" });
      if (pending !== request || !projectMatches() || (mapping && !mappingMatches(mapping))) return;
      if (mapping) showPreview(data, mapping);
      else showChannels(data);
    } catch (error) {
      if (pending === request && projectMatches() && (!mapping || mappingMatches(mapping))) {
        setText(status, "Prüfstandsentwurf nicht verfügbar: " + errorText(error));
      }
    } finally {
      if (pending === request) {
        clearRequest();
        sync();
      }
    }
  }

  inspectButton.addEventListener("click", () => {
    if (inspectButton.disabled) return;
    invalidateDraft();
    const project = readDraft();
    const problem = symbolProblem(project.symbols, project.addresses);
    if (!project.addresses || problem) {
      setText(status, !project.addresses ? addressMessage : problem.message);
      sync();
      return;
    }
    snapshot = { project, addressText: addressesField.value };
    void check();
  });
  previewButton.addEventListener("click", () => {
    const mapping = currentMapping();
    if (previewButton.disabled || !mapping || !projectMatches()) return;
    clearPreview();
    void check(mapping);
  });
  confirmation.addEventListener("change", () => sync());
  download.addEventListener("click", () => {
    if (download.disabled || !preview || !confirmation.checked || !projectMatches() || !mappingMatches(preview.mapping)) return;
    downloadJSON({ version: 1, addresses: [2, 3], program: preview.program }, "sentinel-pruefstand-entwurf.json");
  });
  return { sync, invalidateDraft };
}

function mountLibrary() {
  const fileInput = byId("library-file");
  const filename = byId("library-filename");
  const checkButton = byId("library-check");
  const insertButton = byId("library-insert");
  const status = byId("library-status");
  const errors = byId("library-diagnostics");
  const result = byId("library-result");
  const identity = byId("library-identity");
  const exportsList = byId("library-exports");
  const sourceView = byId("library-source");
  const maxBytes = 65536;
  const header = /^\(\* SENTINEL LIBRARY ([A-Za-z][A-Za-z0-9_]{0,15}) ((?:0|[1-9][0-9]{0,2})(?:\.(?:0|[1-9][0-9]{0,2})){2}) \*\)$/;
  let selected = null;
  let attempt = null;

  function canCheck() {
    return online && !writing && !importing && state?.mode === "STOP" && sameProject(baseline, projectOf(state));
  }

  function isCurrent(record, draft = readDraft(), available = canCheck()) {
    return attempt === record && selected === record.file && available && sameProject(baseline, record.server)
      && record.addressText === addressesField.value && record.project.program === draft.program
      && sameSymbols(record.project.symbols, draft.symbols);
  }

  function clearAttempt() {
    attempt = null;
    status.removeAttribute("aria-busy");
    errors.hidden = true;
    errors.replaceChildren();
    result.hidden = true;
    identity.textContent = "";
    exportsList.replaceChildren();
    sourceView.textContent = "";
  }

  function invalidateDraft() {
    if (!attempt) return;
    clearAttempt();
    setText(status, "Entwurf oder Simulatorzustand geändert. Prüfen Sie die Bibliothek erneut.");
  }

  function sync(draft = readDraft()) {
    const available = canCheck();
    if (attempt && !isCurrent(attempt, draft, available)) invalidateDraft();
    checkButton.disabled = !available || selected?.source === undefined || !!attempt?.busy;
    insertButton.disabled = !attempt?.program || !!attempt.busy;
  }

  function showErrors(scope, entries) {
    const title = scope === "library" ? "Bibliotheksquelltext" : "Gesamtentwurf (Bibliothek + bisheriges ST)";
    errors.setAttribute("aria-label", `Diagnosen: ${title}`);
    errors.replaceChildren(...entries.map(({ field, message, line, column }) => {
      const coordinates = [line === undefined ? "" : `Zeile ${line}`,
        column === undefined ? "" : `Spalte ${column}`].filter(Boolean).join(", ");
      return element("li", `${diagnosticFields[field]}${coordinates ? ` · ${coordinates}` : ""}: ${message}`);
    }));
    errors.hidden = false;
    setText(status, `${title} ist ungültig.`);
  }

  function showPreview(data, record) {
    const source = normalizeProgram(record.file.source);
    const firstLine = source.split("\n", 1)[0];
    const match = header.exec(firstLine);
    const prefix = source.endsWith("\n") ? source : source + "\n";
    if (!match || match[0] !== firstLine || data.name !== match[1] || data.version !== match[2]
        || data.program !== prefix + record.project.program || !Array.isArray(data.exports)
        || data.exports.length === 0 || data.exports.length > 32) {
      throw new Error("Ungültige Bibliotheksantwort");
    }
    const start = `${data.name.toUpperCase()}_`;
    const end = `_V${data.version.replaceAll(".", "_")}`;
    const names = new Set();
    for (const name of data.exports) {
      if (typeof name !== "string" || !/^[A-Za-z][A-Za-z0-9_]*$/.test(name)) {
        throw new Error("Ungültige Bibliotheksantwort");
      }
      const folded = name.toUpperCase();
      if (!folded.startsWith(start) || !folded.endsWith(end) || folded.length <= start.length + end.length
          || names.has(folded)) {
        throw new Error("Ungültige Bibliotheksantwort");
      }
      names.add(folded);
    }
    record.program = data.program;
    identity.textContent = `${data.name} · Version ${data.version}`;
    exportsList.replaceChildren(...data.exports.map((name) => element("li", name)));
    sourceView.textContent = source;
    result.hidden = false;
    setText(status, "Vorschau bereit: Bibliothek und Gesamtentwurf sind gültig.");
  }

  byId("library-choose").addEventListener("click", () => fileInput.click());
  fileInput.addEventListener("change", async () => {
    const file = fileInput.files[0];
    fileInput.value = "";
    if (!file) return;
    clearAttempt();
    const selection = {};
    selected = selection;
    setText(filename, `Ausgewählt: ${file.name}`);
    sync();
    if (!/\.st$/i.test(file.name)) {
      setText(status, "Wählen Sie eine Datei mit der Endung .st.");
      return;
    }
    const tooLarge = "Die Bibliotheksdatei darf höchstens 65 536 Bytes groß sein.";
    if (file.size > maxBytes) {
      setText(status, tooLarge);
      return;
    }
    setText(status, "Lese lokale Bibliotheksdatei …");
    status.setAttribute("aria-busy", "true");
    try {
      const bytes = await file.arrayBuffer();
      if (selected !== selection) return;
      if (bytes.byteLength > maxBytes) {
        setText(status, tooLarge);
        return;
      }
      try {
        // Preserve a BOM as source text; it is not part of the exact library header.
        selection.source = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(bytes);
      } catch {
        setText(status, "Die Datei enthält kein gültiges UTF-8.");
        return;
      }
      setText(status, "Datei gelesen. Prüfen Sie die Bibliothek in STOP.");
    } catch (error) {
      if (selected === selection) setText(status, "Datei konnte nicht gelesen werden: " + errorText(error));
    } finally {
      if (selected === selection) {
        status.removeAttribute("aria-busy");
        sync();
      }
    }
  });

  checkButton.addEventListener("click", async () => {
    if (checkButton.disabled || !canCheck() || selected?.source === undefined) return;
    clearAttempt();
    const project = readDraft();
    const record = { file: selected, project, addressText: addressesField.value, server: baseline, busy: false };
    attempt = record;
    if (!project.addresses) {
      showErrors("project", [{ field: "addresses", message: addressMessage }]);
      sync();
      return;
    }
    if (project.symbols.some(({ address }) => address === null)) {
      showErrors("project", [{ field: "symbols", message: symbolProblem(project.symbols, project.addresses).message }]);
      sync();
      return;
    }
    record.busy = true;
    setText(status, "Prüfe Bibliotheksquelltext und Gesamtentwurf …");
    status.setAttribute("aria-busy", "true");
    sync();
    try {
      // A state poll already in progress may report a changed saved project or mode.
      await reading;
      if (!isCurrent(record)) return;
      const answer = await requestJSON("library-preview", { source: record.file.source, project },
        { mode: "same-origin", redirect: "error" });
      await reading;
      if (!isCurrent(record)) return;
      if (answer?.valid === true) showPreview(answer, record);
      else if (answer?.valid === false && ["library", "project"].includes(answer.scope)
          && Array.isArray(answer.diagnostics) && answer.diagnostics.length && answer.diagnostics.every(validDiagnostic)) {
        showErrors(answer.scope, answer.diagnostics);
      } else throw new Error("Ungültige Bibliotheksantwort");
    } catch (error) {
      if (isCurrent(record)) setText(status, "Bibliotheksprüfung nicht möglich: " + errorText(error));
    } finally {
      if (attempt === record) {
        record.busy = false;
        status.removeAttribute("aria-busy");
        sync();
      }
    }
  });

  insertButton.addEventListener("click", async () => {
    const record = attempt;
    if (insertButton.disabled || !record?.program || !isCurrent(record)) return;
    record.busy = true;
    sync();
    await reading;
    if (!isCurrent(record)) {
      if (attempt === record) sync();
      return;
    }
    clearAttempt();
    setProgram(record.program);
    setText(status, "Nur in den ST-Entwurf eingefügt. Das Simulatorprojekt bleibt unverändert.");
    updateControls();
    if (window.STEditor) window.STEditor.locate(1, 1);
    else editor.focus();
  });
  return { sync, invalidateDraft };
}

editor.addEventListener("input", updateControls);
addressesField.addEventListener("input", updateControls);
validateButton.addEventListener("click", () => void validateDraft());
addSymbol.addEventListener("click", () => {
  if (!state) return;
  const view = createSymbolRow();
  const addresses = readAddresses();
  setStationOptions(view, addresses, addresses ? String(addresses[0]) : "");
  updateControls();
  view.name.focus();
});
byId("save").addEventListener("click", () => {
  if (byId("save").disabled) return;
  const draft = readDraft();
  if (!draft.addresses || symbolProblem(draft.symbols, draft.addresses)) return;
  void write("project", { ...draft, expected: baseline }, { ...draft, addressText: addressesField.value });
});
byId("discard").addEventListener("click", () => {
  if (byId("discard").disabled || !state || (dirty() && !window.confirm("Entwurf verwerfen und Serverstand laden?"))) return;
  applyState(state, { discard: true });
  setText(byId("feedback"), "Serverstand geladen.");
});
byId("run").addEventListener("click", () => {
  if (!byId("run").disabled) void write("mode", { mode: "RUN", expected: baseline });
});
byId("stop").addEventListener("click", () => void write("mode", { mode: "STOP" }));

function downloadJSON(project, filename) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(project, null, 2) + "\n"], {
    type: "application/json",
  }));
  const link = element("a");
  link.href = url;
  link.download = filename;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

byId("export").addEventListener("click", () => {
  const { addresses, program, symbols } = readDraft();
  if (!addresses || symbolProblem(symbols, addresses)) return;
  const project = symbols.length ? { version: 2, addresses, program, symbols } : { version: 1, addresses, program };
  downloadJSON(project, "sentinel-projekt.json");
});

byId("import").addEventListener("click", () => projectFile.click());
projectFile.addEventListener("change", async () => {
  const file = projectFile.files[0];
  projectFile.value = "";
  if (!file || importing) return;
  importing = true;
  invalidateSimulatorConfirmation();
  bench?.invalidateDraft();
  updateControls();
  try {
    const project = JSON.parse(await file.text());
    if (![1, 2].includes(project?.version) || !validAddresses(project.addresses) || typeof project.program !== "string") {
      throw new Error("Erwartet: Version 1 (ohne Symbole) oder Version 2, gültige Stationsadressen und Programmtext.");
    }
    const fields = project.version === 1 ? ["version", "addresses", "program"] : ["version", "addresses", "program", "symbols"];
    if (Object.keys(project).some((key) => !fields.includes(key))) {
      throw new Error("Unbekannte Felder in der Projektdatei.");
    }
    if (project.version === 2 && (!Array.isArray(project.symbols) || !project.symbols.length)) {
      throw new Error("Version 2 benötigt eine nicht leere Symbolliste.");
    }
    const symbols = project.symbols ?? [];
    const problem = symbolProblem(symbols, project.addresses);
    if (problem) throw new Error(problem.message);
    if (dirty() && !window.confirm("Ungespeicherten Entwurf durch die importierte Datei ersetzen?")) return;
    showDraft({ ...project, symbols });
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

const bench = byId("bench-transfer") ? mountBenchTransfer() : null;
const library = byId("library") ? mountLibrary() : null;
window.addEventListener("pagehide", () => {
  simulatorPageActive = false;
  invalidateSimulatorPage();
});
window.addEventListener("pageshow", () => { simulatorPageActive = true; });
document.addEventListener("visibilitychange", () => {
  if (document.hidden) invalidateSimulatorPage();
});
updateControls();
poll();
setInterval(poll, 750);
pollHardware();
setInterval(pollHardware, 3000);
