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
const graphToST = byId("kop-st");
const graphEditors = {
  KOP: { label: "Kontaktplan", version: 3, button: byId("kop-new"), panel: byId("kop-panel"), root: byId("kop-editor"), api: window.SentinelKOP, view: null },
  FUP: { label: "Funktionsplan", version: 4, button: byId("fup-new"), panel: byId("fup-panel"), root: byId("fup-editor"), api: window.SentinelFUP, view: null },
  SFC: { label: "Schrittkette", version: 5, button: byId("sfc-new"), panel: byId("sfc-panel"), root: byId("sfc-editor"), api: window.SentinelSFC, view: null },
};
const graphKinds = Object.entries(graphEditors);
const allowsOrphanSymbols = (kind) => kind === "FUP" || kind === "SFC";
const bits = 16;
const maxProjectBytes = 65536;
const projectTooLargeMessage = "Projektdatei überschreitet 64 KiB.";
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
const diagnosticFields = { program: "Programm", graph: "Kontaktplan", symbols: "Symbole", addresses: "Stationsadressen", project: "Projekt" };
const stationViews = new Map();
const symbolViews = [];
const localViews = new Map();
let localValues = [];
let state = null;
let baseline = null;
let online = false;
let reading = null;
let writing = null;
let stopQueued = false;
let importing = false;
let operandDirty = false;
let hardwareReading = null;
let lastHardwareReport = null;
let hardwareExpiry = null;
const hardwareLifetime = 3000;
let validationDraft = null;
let draftGraph;
let draftReplacement = 0;
const hiddenST = new Map();
const simulatorFreshnessMs = 1500;
const simulatorListeners = new Set();
let simulatorDeadline = null;
let simulatorExpiryTimer = null;
let simulatorReadCount = 0;
let hmiReadCutoff = 0;
let recipeMonitorPending = null;
let stationSample = null;
let stationGeneration = 0;
const recipeSupersededEpochs = new Set();
const recipeSupersededEpochLimit = 32;
let simulatorObservation = null;
const noSimulatorStamp = { readId: null, receivedAt: null, runEpoch: null, recipeToken: null };
const noSimulatorObservation = { stations: null, mode: null, ...noSimulatorStamp };
let simulatorPageActive = true;
let simulatorEpoch = 0;
let simulatorDraft = null;
let simulatorAddressText;
let sfcStatusShown = false;
let simulatorOfflineEpoch = 0;
let historyReadCutoff = null;
let scanConfirmation = null;
let scanExpiryTimer = null;
let activeScanEpoch;
let lastObservedScan = null;
const retiredScanEpochs = new Set();
const retiredScanEpochLimit = 32;
let scanClockFloor = 0;
let syncingGraphEditors = false;
let eventsProject = null;
const stateEventProjects = new WeakMap();
let alarmGetId = 0;
const latestAlarmGetId = () => alarmGetId;
let alarmGetCutoff = 0;
let alarmOnline = false;
let alarmConfirmation = null;
let alarmUnconfirmed = null;

const bitSet = (mask, bit) => (mask & (1 << bit)) !== 0;
const isWord = (value) => Number.isInteger(value) && value >= 0 && value <= 0xffff;
const isStateToken = (value) => typeof value === "string" && value.length === 32 && !/[^0-9a-f]/.test(value);
const normalizeProgram = (program) => program.replace(/\r\n?/g, "\n");
const sameAddresses = (a, b) => a === b || (a !== null && b !== null
  && a.length === b.length && a.every((value, i) => value === b[i]));
const sameSymbol = (a, b) => a.name === b.name && a.address === b.address && a.port === b.port && a.bit === b.bit;
const sameSymbols = (a, b) => a.length === b.length && a.every((symbol, i) => sameSymbol(symbol, b[i]));
// Array order is part of the project; JSON object member order isn't.
function sameGraph(a, b) {
  if (a === b) return true;
  if (!a || !b || typeof a !== "object" || typeof b !== "object" || Array.isArray(a) !== Array.isArray(b)) return false;
  const keys = Object.keys(a);
  return keys.length === Object.keys(b).length && keys.every((key) => Object.hasOwn(b, key) && sameGraph(a[key], b[key]));
}

const projectKind = (project) => project?.graph?.language ?? "ST";
const sameProject = (a, b) => a === b || (!!a && !!b && a.program === b.program && sameAddresses(a.addresses, b.addresses)
  && sameSymbols(a.symbols, b.symbols) && sameGraph(a.graph, b.graph));
const projectOf = (snapshot) => ({
  addresses: snapshot.stations.map((station) => station.address),
  program: snapshot.program,
  symbols: (snapshot.symbols ?? []).map(({ name, address, port, bit }) => ({ name, address, port, bit })),
  ...(Object.hasOwn(snapshot, "graph") ? { graph: snapshot.graph } : {}),
});
const addressMessage = "Ungültige Adressliste: nur eindeutige ganze Zahlen von 0 bis 125, außer 2.";

const validStationAddress = (address) => Number.isInteger(address) && address >= 0 && address <= 125 && address !== 2;

function validAddresses(addresses) {
  return Array.isArray(addresses) && addresses.length > 0 && addresses.every(validStationAddress)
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

function symbolProblem(symbols, addresses, { allowOrphans = false } = {}) {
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
    if (!Number.isInteger(symbol.address) || (allowOrphans ? !validStationAddress(symbol.address)
      : addresses && !addresses.includes(symbol.address))) {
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
  const project = { addresses: readAddresses(), program: draftGraph === undefined ? normalizeProgram(editor.value) : "", symbols: readSymbols() };
  if (draftGraph !== undefined) project.graph = draftGraph;
  return project;
}

const stToolsAvailable = () => draftGraph === undefined && projectKind(state) === "ST";

// Offline-Werkzeuge brauchen ausschließlich den Entwurf, auch während eines RUN.
function getSymbolicDraft() {
  if (!stToolsAvailable()) return {
    project: null,
    error: ({ KOP: "Kontaktpläne", FUP: "Funktionspläne", SFC: "Schrittketten" })[draftGraph?.language ?? projectKind(state)]
      + " sind nicht für die ST-E/A-Zuordnung verfügbar.",
  };
  if (importing) return {
    project: null, error: "ST-Projektdatei wird importiert. Warten Sie, bis der Import abgeschlossen ist.",
  };
  const draft = readDraft();
  const error = !validAddresses(draft.addresses) ? addressMessage
    : draft.symbols.length === 0 || draft.symbols.length > 256 ? "Für das Mapping sind 1 bis 256 Symbole erforderlich."
    : symbolProblem(draft.symbols, draft.addresses)?.message ?? null;
  return { project: error === null ? draft : null, error };
}

function getSimulatorSnapshot(checkingRecipeWrite = false) {
  const { project, error } = getSymbolicDraft();
  // Only the write path may recheck its held GET while public observations are hidden.
  if (project && state && baseline && online && (!writing || (checkingRecipeWrite && writing === "recipe"))
      && !stopQueued && !operandDirty && simulatorObservation?.source === state
      && simulatorPageVisible() && performance.now() < simulatorDeadline) {
    const confirmed = projectOf(state);
    if (sameProject(baseline, confirmed) && sameProject(project, confirmed)) {
      const stamp = simulatorObservation.stamp.readId > hmiReadCutoff ? simulatorObservation.stamp : noSimulatorStamp;
      const recipeToken = window.navigator?.onLine !== false && (document.visibilityState ?? "visible") === "visible"
        ? stamp.recipeToken : null;
      return { project, error,
        stations: state.stations.map(({ address, inputs, outputs }) => ({ address, inputs, outputs })),
        mode: state.mode, ...stamp, recipeToken };
    }
  }
  return { project, error, ...noSimulatorObservation };
}

window.SentinelSimulatorSnapshot = {
  getDraft: getSymbolicDraft,
  get: () => getSimulatorSnapshot(),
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
  simulatorObservation = null;
  if (simulatorExpiryTimer !== null) clearTimeout(simulatorExpiryTimer);
  simulatorExpiryTimer = null;
}

function simulatorPageVisible() {
  return simulatorPageActive && !document.hidden;
}

function readSFCStatus({ graph, mode, sfc, stations, symbols }) {
  if (!sfc || typeof sfc !== "object" || Object.keys(sfc).length !== 2
      || !Object.hasOwn(sfc, "active") || !Object.hasOwn(sfc, "executed")) return null;
  // Check consistency only; the inputs in a GET need not be the last scan's input image.
  const { active, executed } = sfc;
  const initial = graph.steps.filter((step) => step.initial === true);
  if (initial.length !== 1 || !graph.steps.some(({ id }) => id === active)) return null;
  let target = null;
  if (mode === "STOP" || executed === null) {
    if (active !== initial[0].id || executed !== null) return null;
  } else {
    const step = graph.steps.find(({ id }) => id === executed);
    if (!step) return null;
    const outgoing = graph.transitions.filter(({ from }) => from === executed);
    // The graph validity check requires two outgoing transitions to be complementary.
    if (active === executed ? outgoing.length === 2 : !outgoing.some(({ to }) => to === active)) return null;
    if (step.action !== null) {
      const operand = step.action.toUpperCase();
      target = directSignal(operand) ?? symbols.find(({ name }) => name.toUpperCase() === operand);
      if (target?.port !== "Q" || !stations.some(({ address }) => address === target.address)) return null;
    }
  }
  if (!stations.every(({ address, outputs }) => outputs === (address === target?.address ? 1 << target.bit : 0))) return null;
  return { active, executed, mode };
}

function confirmSimulatorRead({ started, epoch, offlineEpoch, readId, receivedAt }) {
  const expiredST = simulatorObservation && performance.now() >= simulatorDeadline;
  clearSimulatorConfirmation();
  // If the timer was delayed, publish the gap before publishing another observation.
  if (expiredST) notifySimulatorSnapshot();
  const deadline = started + simulatorFreshnessMs;
  if (!simulatorPageVisible() || importing || recipeMonitorPending || epoch !== simulatorEpoch
      || offlineEpoch !== simulatorOfflineEpoch || performance.now() >= deadline) return;
  if (!stToolsAvailable() || writing || stopQueued || operandDirty || Object.hasOwn(state, "scan_error")
      || readId === null || !Number.isSafeInteger(receivedAt) || receivedAt < 0
      || !state.stations.every(({ inputs, outputs }) => isWord(inputs) && isWord(outputs))) return;
  // Older servers still provide the E/A mapping image, but not an HMI epoch.
  const runEpoch = Object.hasOwn(state, "run_epoch") ? state.run_epoch : null;
  const recipeToken = state.mode === "STOP" && runEpoch !== null && state.symbols?.some(({ port }) => port === "I")
      && Object.hasOwn(state, "recipe_token") && isStateToken(state.recipe_token) ? state.recipe_token : null;
  simulatorObservation = { source: state, stamp: { readId, receivedAt, runEpoch, recipeToken } };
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

const hasPowerFlow = (kind) => kind === "KOP" || kind === "FUP";
const exactFields = (value, ...keys) => value && typeof value === "object" && !Array.isArray(value)
  && Reflect.ownKeys(value).length === keys.length && keys.every((key) => Object.hasOwn(value, key));
const alignedList = (list, graphList) => Array.isArray(list) && list.length === graphList.length
  && Reflect.ownKeys(list).length === list.length + 1 && graphList.every((_, i) => Object.hasOwn(list, i));

function validKOPFlow(graph, rungs, signal) {
  if (!alignedList(rungs, graph.rungs)) return false;
  for (const [r, { sections, coil }] of graph.rungs.entries()) {
    const rung = rungs[r];
    if (!exactFields(rung, "sections", "coil") || !alignedList(rung.sections, sections)) return false;
    let supply = true;
    for (const [s, { branches }] of sections.entries()) {
      const section = rung.sections[s];
      if (!exactFields(section, "branches", "flow") || !alignedList(section.branches, branches)) return false;
      let joined = false;
      for (const [b, branch] of branches.entries()) {
        const contacts = section.branches[b];
        if (!alignedList(contacts, branch)) return false;
        let flow = supply;
        for (const [c, { operand, negated }] of branch.entries()) {
          const contact = contacts[c];
          if (!exactFields(contact, "value", "flow") || typeof contact.value !== "boolean"
              || !signal(operand, "I", contact.value)) return false;
          flow = flow && contact.value !== negated;
          if (contact.flow !== flow) return false;
        }
        joined ||= flow;
      }
      if (section.flow !== joined) return false;
      supply = joined;
    }
    if (rung.coil !== supply || !signal(coil, "Q", rung.coil)) return false;
  }
  return true;
}

function validFUPFlow(graph, nodes, signal) {
  if (!alignedList(nodes, graph.nodes)) return false;
  const values = new Map();
  const pins = new Map();
  for (const [i, { id }] of graph.nodes.entries()) {
    const node = nodes[i];
    if (!exactFields(node, "id", "value") || node.id !== id || typeof node.value !== "boolean") return false;
    values.set(id, node.value);
    pins.set(id, []);
  }
  for (const { from, to, pin } of graph.wires) pins.get(to)[pin] = values.get(from);
  for (const { id, type, operand } of graph.nodes) {
    const value = values.get(id);
    const [a, b] = pins.get(id);
    switch (type) {
      case "IN": if (!signal(operand, "I", value)) return false; break;
      case "OUT": if (value !== a || !signal(operand, "Q", value)) return false; break;
      case "NOT": if (a === undefined || value !== !a) return false; break;
      case "AND": if (a === undefined || b === undefined || value !== (a && b)) return false; break;
      case "OR": if (a === undefined || b === undefined || value !== (a || b)) return false; break;
      default: return false;
    }
  }
  return true;
}

function validGraphFlow({ graph, symbols, stations }, probe, key) {
  if (!exactFields(probe, "language", "scan_seq", "age_ms", key) || probe.language !== graph.language) return false;
  const aliases = new Map(symbols.map((symbol) => [symbol.name.toUpperCase(), symbol]));
  const outputs = new Map(stations.map(({ address }) => [address, 0]));
  const inputs = new Map();
  const coils = new Set();
  // Check repeated readings and the committed output image, never the current input image.
  const signal = (operand, port, value) => {
    const name = operand.toUpperCase();
    const target = directSignal(name) ?? aliases.get(name);
    if (!target || target.port !== port || !outputs.has(target.address) || target.bit >= bits) return false;
    const { address, bit } = target;
    const key = `${address}:${bit}`;
    if (port === "I") {
      if (inputs.has(key)) return inputs.get(key) === value;
      inputs.set(key, value);
    } else {
      if (coils.has(key)) return false;
      coils.add(key);
      if (value) outputs.set(address, outputs.get(address) | (1 << bit));
    }
    return true;
  };
  const valid = key === "rungs" ? validKOPFlow(graph, probe.rungs, signal) : validFUPFlow(graph, probe.nodes, signal);
  return valid && stations.every(({ address, outputs: word }) => word === outputs.get(address));
}

function clearScanConfirmation() {
  scanConfirmation = null;
  if (scanExpiryTimer !== null) clearTimeout(scanExpiryTimer);
  scanExpiryTimer = null;
}

function scanMatchesSimulator(draft, stopped = false) {
  if (!online || writing || stopQueued || importing || operandDirty || !simulatorPageVisible()
      || (stopped ? state.mode !== "STOP"
        : state.mode !== "RUN" || Object.hasOwn(state, "scan_error") || state.run_epoch === undefined)) return false;
  const project = projectOf(state);
  return sameProject(baseline, project) && sameProject(draft, project);
}

const validScanClock = (now) => Number.isFinite(now) && now >= scanClockFloor;

function noteScanTime(now) {
  if (!validScanClock(now)) return false;
  scanClockFloor = now;
  return true;
}

function showScanObservation(draft = readDraft()) {
  if (syncingGraphEditors) return;
  const kind = projectKind(draft);
  if (scanConfirmation) {
    const now = performance.now();
    if (!noteScanTime(now) || now >= scanConfirmation.deadline) clearScanConfirmation();
  }
  const confirmed = scanConfirmation;
  const matches = confirmed && scanMatchesSimulator(draft, confirmed.stopped);
  if (!matches || !confirmed?.sfc) clearSFCStatusView();
  renderLocals(matches && confirmed.local ? confirmed : null);
  if (matches && confirmed.local && !confirmed.fresh()) {
    // Building a large table can consume the rest of the scan's display time.
    if (confirmed === scanConfirmation) clearScanConfirmation();
    renderLocals(null);
  }
  const sample = matches ? confirmed.observation : null;
  for (const language of ["KOP", "FUP"]) {
    const { view } = graphEditors[language];
    if (typeof view?.observe !== "function") continue;
    const mode = online && kind === language ? state.mode : null;
    if (sample?.language === language) view.observe(sample, mode, confirmed.fresh);
    else view.observe(null, mode);
  }
}

function adoptScanEpoch(runEpoch, mode) {
  // Validated status responses can advance the epoch even without an observation.
  if (retiredScanEpochs.has(runEpoch)) return;
  // STOP after a RUN scan must end that epoch, even on an incomplete or contradictory response.
  if (runEpoch === undefined || runEpoch === activeScanEpoch) {
    if (mode !== "STOP" || !lastObservedScan) return;
    runEpoch = undefined;
  }
  if (activeScanEpoch !== undefined) {
    retiredScanEpochs.add(activeScanEpoch);
    if (retiredScanEpochs.size > retiredScanEpochLimit) {
      retiredScanEpochs.delete(retiredScanEpochs.values().next().value);
    }
  }
  activeScanEpoch = runEpoch;
  lastObservedScan = null;
}

function recordScan({ started, scanClockAtStart }, project, language, stepStatus) {
  const local = language === "ST";
  const steps = language === "SFC";
  const probe = local ? state.local_scan : steps ? state.sfc_scan : state.observation;
  const runEpoch = state.run_epoch;
  const seq = probe?.scan_seq;
  if (runEpoch === undefined || runEpoch !== activeScanEpoch || !Number.isSafeInteger(seq) || seq < 1) return null;
  const previous = lastObservedScan;
  if (previous && seq < previous.seq) return null;
  const key = language === "KOP" ? "rungs" : "nodes";
  const ageValid = Number.isSafeInteger(probe.age_ms) && probe.age_ms >= 0;
  // Inputs may change between scans. The committed step, outputs and locals must not.
  let data = null;
  if (ageValid && (local || steps)) {
    if (exactFields(probe, "scan_seq", "age_ms") && state.mode === "RUN" && !Object.hasOwn(state, "scan_error")) {
      if (local && localValues.length && state.stations.every(s => isWord(s.outputs))) {
        data = { locals: state.locals, outputs: state.stations.map(s => s.outputs) };
      } else if (steps && stepStatus?.executed != null) {
        // Only adjacent observations prove which step had to run next. Polls can skip scans.
        const first = seq === 1 && project.graph.steps.find(step => step.initial);
        const adjacent = previous?.data && seq === previous.seq + 1;
        if ((!first || first.id === stepStatus.executed)
            && (!previous || sameProject(previous.project, project))
            && (!adjacent || previous.data.active === stepStatus.executed)) data = stepStatus;
      }
    }
  } else if (ageValid && hasPowerFlow(language) && typeof graphEditors[language].api?.normalize === "function"
      && validGraphFlow(state, probe, key)) data = probe[key];
  const deadline = scanClockAtStart && ageValid ? started + (simulatorFreshnessMs - probe.age_ms) : -Infinity;
  if (previous?.seq === seq) {
    // Never extend a scan's lease or rehabilitate conflicting data.
    previous.deadline = Math.min(previous.deadline, deadline);
    if (!data || !sameProject(previous.project, project) || !sameGraph(previous.data, data)) previous.data = null;
    return previous;
  }
  const scan = { project, seq, deadline, data: data ? JSON.parse(JSON.stringify(data)) : null };
  lastObservedScan = scan;
  return scan;
}

function confirmScanRead(read, project) {
  const { epoch, offlineEpoch, baselineAtStart, projectAtStart, runEpochAtStart } = read;
  const language = projectKind(project);
  const local = language === "ST";
  const steps = language === "SFC";
  const stopped = (local || steps) && state.mode === "STOP";
  const stepStatus = steps && graphEditors.SFC.view ? readSFCStatus(state) : null;
  const waiting = steps && !stopped && stepStatus?.executed === null;
  // Ineligible GETs still constrain later observations of this epoch.
  const scan = recordScan(read, project, language, stepStatus);
  if (recipeMonitorPending || !read.scanClockAtStart || retiredScanEpochs.has(state.run_epoch)) return;
  if (local) {
    if (!localValues.length || read.readId === null || read.readId <= hmiReadCutoff
        || (stopped && Object.hasOwn(state, "local_scan"))) return;
  } else if (steps) {
    if (!stepStatus || Object.hasOwn(state, "scan_error") || (waiting && lastObservedScan)
        || ((stopped || waiting) && Object.hasOwn(state, "sfc_scan"))) return;
  } else if (!hasPowerFlow(language) || typeof graphEditors[language].view?.observe !== "function") return;
  if (!stopped && !waiting && !scan?.data) return;
  const deadline = stopped || waiting ? read.started + simulatorFreshnessMs : scan.deadline;
  const now = performance.now();
  if (!noteScanTime(now) || now >= deadline
      || epoch !== simulatorEpoch || offlineEpoch !== simulatorOfflineEpoch
      || (!stopped && baselineAtStart !== null && baselineAtStart !== baseline)
      || (!stopped && projectAtStart !== null && (runEpochAtStart !== state.run_epoch || !sameProject(projectAtStart, project)))) return;
  const draft = readDraft();
  if (!scanMatchesSimulator(draft, stopped) || (!local && graphDraftProblem(draft))) return;
  const confirmed = {
    deadline, local, stopped, seq: scan?.seq,
    sfc: stepStatus,
    observation: hasPowerFlow(language) ? JSON.parse(JSON.stringify(state.observation)) : null,
    // A local redraw can run before the expiry timer, or retain an obsolete callback.
    fresh: () => {
      if (scanConfirmation !== confirmed || !simulatorPageVisible()) return false;
      const current = performance.now();
      return validScanClock(current) && current < deadline;
    },
  };
  scanConfirmation = confirmed;
  function expire() {
    if (scanConfirmation !== confirmed) return;
    const current = performance.now();
    if (noteScanTime(current) && current < deadline) {
      scanExpiryTimer = setTimeout(expire, Math.ceil(deadline - current));
      return;
    }
    clearScanConfirmation();
    showScanObservation();
  }
  scanExpiryTimer = setTimeout(expire, Math.ceil(deadline - now));
}

function invalidateSimulatorConfirmation() {
  simulatorEpoch++;
  clearSimulatorConfirmation();
  clearScanConfirmation();
  invalidateAlarmConfirmation();
}

function invalidateSimulatorPage() {
  invalidateSimulatorConfirmation();
  clearSFCStatusView();
  showScanObservation();
  notifySimulatorSnapshot();
}

function dirty(draft = readDraft()) {
  return baseline !== null && !sameProject(draft, { ...baseline, program: normalizeProgram(baseline.program) });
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

function showProjectKind(kind) {
  // Preserve the elements' previous visibility when returning to ST.
  if (kind !== "ST") {
    for (const node of stOnly) {
      if (!hiddenST.has(node)) {
        const display = legacySTHooks && node.style ? node.style.display ?? "" : undefined;
        hiddenST.set(node, { hidden: node.hidden, display });
        // Older style sheets may override the browser's default [hidden] rule.
        if (legacySTHooks && node.style) node.style.display = "none";
      }
      if (!node.hidden) node.hidden = true;
    }
  } else {
    for (const [node, { hidden, display }] of hiddenST) {
      node.hidden = hidden;
      if (display !== undefined) node.style.display = display;
    }
    hiddenST.clear();
  }
  for (const [language, { panel, button }] of graphKinds) {
    if (panel) panel.hidden = kind !== language;
    if (button) button.hidden = kind === language;
  }
  if (graphToST) graphToST.hidden = kind === "ST";
  setText(validateButton, `${kind} prüfen`);
}

const graphLocked = () => !online || state?.mode !== "STOP" || writing === "RUN";
const usesGraph = () => draftGraph !== undefined || projectKind(state) !== "ST";
const canSwitchDraft = () => !graphLocked() && !writing && !importing;
const canEditGraph = (kind) => !!graphEditors[kind].view && draftGraph?.language === kind && !graphLocked() && !importing;
const graphRunBlocked = () => projectKind(state) !== "ST" && state.run_epoch === undefined;
const monitorValuesAvailable = () => online && !recipeMonitorPending;
const stationRequest = (started = performance.now()) => ({
  started, wall: Date.now(), generation: simulatorPageVisible() ? stationGeneration : null,
});

function stationRemaining(sample) {
  if (!sample || sample.generation !== stationGeneration || !simulatorPageVisible()) return 0;
  const elapsed = performance.now() - sample.started, wall = Date.now() - sample.wall;
  if (!(elapsed >= 0 && wall >= 0)) return 0;
  return simulatorFreshnessMs - Math.max(elapsed, wall);
}

function clearStationSample() {
  if (stationSample) clearTimeout(stationSample.timer);
  stationSample = null;
}

function invalidateStationMonitor(pageChanged = false) {
  if (pageChanged) stationGeneration++;
  clearStationSample();
  if (!state) return;
  renderStations(state.stations);
  for (const { inputs } of stationViews.values()) {
    for (const button of inputs) button.disabled = true;
  }
  for (const { value } of symbolViews) {
    setText(value, "—");
    value.title = "Wert nicht aktuell";
  }
}

function checkStationSample() {
  if (stationSample && !(stationRemaining(stationSample) > 0)) invalidateStationMonitor();
}

function acceptStationSample(sample) {
  clearStationSample();
  if (!sample || recipeMonitorPending || retiredScanEpochs.has(state.run_epoch)
      || !(stationRemaining(sample) > 0)) return;
  stationSample = sample;
  function expire() {
    if (stationSample !== sample) return;
    const remaining = stationRemaining(sample);
    if (remaining > 0) sample.timer = setTimeout(expire, Math.ceil(remaining));
    else invalidateStationMonitor();
  }
  expire();
}

const stationValuesAvailable = () => monitorValuesAvailable() && stationRemaining(stationSample) > 0;
const canSetInput = () => stationValuesAvailable() && isStateToken(state.run_epoch) && !writing;
// In STOP, a new STOP can still invalidate a pending RUN from another client.
const canStop = () => !!state && !stopQueued && writing !== "STOP"
  && (!online || state.mode === "RUN" || writing === "RUN" || state.run_epoch !== undefined || projectKind(state) !== "ST");

function syncGraphEditor(language, view, draft, status = null) {
  const options = { graph: draft.graph?.language === language ? draft.graph : null,
    addresses: draft.addresses, symbols: draft.symbols, editable: canEditGraph(language) };
  if (language === "SFC") {
    options.status = status;
    sfcStatusShown = status !== null;
  }
  view.sync(options);
}

function clearSFCStatusView() {
  if (sfcStatusShown) syncGraphEditor("SFC", graphEditors.SFC.view, readDraft());
}

function updateControls({ syncGraphs = true } = {}) {
  const enabled = online && !writing;
  const draft = readDraft();
  const kind = projectKind(draft);
  const stateKind = projectKind(state);
  const graphEditor = graphEditors[kind];
  const readOnlyGraph = graphEditor && !graphEditor.view;
  // Reverting an edit must not revive values from a GET started before the revert.
  if (simulatorDraft && (!sameProject(simulatorDraft, draft)
      || ((kind === "SFC" || hasPowerFlow(kind)) && simulatorAddressText !== addressesField.value))) invalidateSimulatorConfirmation();
  simulatorDraft = draft;
  simulatorAddressText = addressesField.value;
  const { addresses } = draft;
  const problem = symbolProblem(draft.symbols, addresses);
  const invalid = (addresses === null ? addressMessage : problem?.message) ?? "";
  // V4/V5 file exchange permits orphaned station mappings, unlike validation and SAVE.
  const exportProblem = allowsOrphanSymbols(kind) && problem ? symbolProblem(draft.symbols, addresses, { allowOrphans: true }) : problem;
  const exportInvalid = (addresses === null ? addressMessage : exportProblem?.message) ?? "";
  const tooLarge = !exportInvalid && kind === "SFC" && sfcProjectTooLarge(draft);
  const incomplete = invalid ? null : graphDraftProblem(draft, tooLarge);
  const changed = dirty(draft);
  const conflict = state && !sameProject(baseline, projectOf(state));
  if (alarmsView && (!alarmPageVisible() || !online || writing || stopQueued || importing || operandDirty || changed || conflict)) {
    invalidateAlarmConfirmation();
  }
  editor.disabled = state === null || kind !== "ST";
  showProjectKind(kind);
  for (const [language, { button, view, api }] of graphKinds) {
    if (button) button.disabled = kind === language || !canSwitchDraft() || !view || typeof api.create !== "function" || !addresses;
  }
  if (graphToST) graphToST.disabled = kind === "ST" || !canSwitchDraft();
  const symbolsLocked = !!readOnlyGraph || (usesGraph() && (graphLocked() || importing || operandDirty));
  addressesField.disabled = state?.mode !== "STOP" || symbolsLocked;
  addressesField.setAttribute("aria-invalid", String(addresses === null));
  byId("run").disabled = !enabled || importing || operandDirty || state.mode === "RUN" || changed || conflict || graphRunBlocked()
    || !!incomplete || (allowsOrphanSymbols(kind) && !!invalid);
  byId("stop").disabled = !canStop();
  byId("save").disabled = !enabled || importing || operandDirty || state.mode !== "STOP" || !changed || conflict || !!invalid || !!readOnlyGraph || !!incomplete;
  byId("discard").disabled = !enabled || importing || (!operandDirty && !changed && !conflict);
  byId("export").disabled = !state || operandDirty || !!exportInvalid || tooLarge;
  byId("import").disabled = !state || importing || (usesGraph() && graphLocked());
  validateButton.disabled = !online || importing || operandDirty;
  addSymbol.disabled = !state || symbolsLocked;
  const draftStatus = !state ? "" : conflict
    ? "Serverprojekt geändert. Der Entwurf bleibt erhalten. Sichern Sie ihn vor dem Laden des Serverstands."
      + (stateKind !== kind ? ` Serverprojekt: ${stateKind}, Entwurf: ${kind}.` : "")
      + (exportInvalid ? ` Für den JSON-Export korrigieren: ${exportInvalid}` : invalid ? ` ${invalid}` : "")
    : invalid || (changed ? "Ungespeicherte Änderungen" : "Entspricht dem zuletzt gelesenen Simulatorprojekt");
  const operandStatus = !operandDirty ? "" : kind === "SFC" ? " Eingabe noch nicht übernommen. Übernehmen oder verwerfen."
    : " Operand noch nicht übernommen. Eingabe übernehmen oder verwerfen.";
  const runStatus = online && graphRunBlocked() ? ` RUN nicht verfügbar: Der Simulator meldet keine Startfreigabe für ${stateKind}.` : "";
  const editorStatus = readOnlyGraph ? ` ${graphEditor.label}-Editor nicht verfügbar (nur lesbar).` : "";
  setText(byId("draft"), draftStatus + (incomplete ? ` ${kind}-Entwurf: ${incomplete.message}` : "")
    + (tooLarge && invalid ? ` ${projectTooLargeMessage}` : "") + operandStatus + runStatus + editorStatus);
  if (changed || operandDirty) window.addEventListener("beforeunload", warnBeforeUnload);
  else window.removeEventListener("beforeunload", warnBeforeUnload);
  const inputEnabled = canSetInput();
  for (const view of stationViews.values()) {
    for (const button of view.inputs) button.disabled = !inputEnabled || !view.validInput;
  }
  updateSymbolRows(draft, problem, symbolsLocked);
  checkStationSample();
  if (validationDraft && (!online || !validationIsCurrent(validationDraft, draft))) clearValidation();
  if (syncGraphs) {
    syncingGraphEditors = true;
    try {
      for (const [language, { view }] of graphKinds) {
        if (!view) continue;
        const status = language === "SFC" && scanConfirmation?.sfc && !invalid && !incomplete
          && scanConfirmation.fresh() && scanMatchesSimulator(draft, scanConfirmation.stopped)
          ? { ...scanConfirmation.sfc, seq: scanConfirmation.seq, fresh: scanConfirmation.fresh } : null;
        syncGraphEditor(language, view, draft, status);
      }
    } finally {
      syncingGraphEditors = false;
    }
  } else if (!scanConfirmation?.sfc) {
    clearSFCStatusView();
  }
  showScanObservation(draft);
  bench?.sync(draft);
  library?.sync(draft);
  if (syncGraphs) notifySimulatorSnapshot();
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
    if (remove.disabled) return;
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

function updateSymbolRows(draft, problem, readOnly) {
  if (!symbolViews.length) return;
  const valuesAvailable = stationValuesAvailable();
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
      control.disabled = readOnly;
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
    const word = symbol.port === "I" ? station?.inputs : station?.outputs;
    setText(view.value, valuesAvailable && isWord(word)
      ? (bitSet(word, symbol.bit) ? "TRUE" : "FALSE")
      : "—");
    const title = station ? (valuesAvailable && isWord(word) ? "Gespeicherte Zuordnung" : "Wert nicht aktuell") : "Keine eindeutige gespeicherte Zuordnung";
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
        let pressed;
        const capture = () => {
          checkStationSample();
          if (!canSetInput() || indicator.disabled || stationViews.get(address)?.card !== card) return null;
          const station = state?.stations.find((entry) => entry.address === address);
          if (!isWord(station?.inputs)) return null;
          return { sample: stationSample, request: {
            address, bit, value: !bitSet(station.inputs, bit),
            if_current: { run_epoch: state.run_epoch, mode: state.mode, inputs: station.inputs },
          } };
        };
        indicator.addEventListener("pointerdown", () => { pressed = capture(); });
        indicator.addEventListener("pointercancel", () => { pressed = null; });
        indicator.addEventListener("keydown", (event) => {
          if (event.key === " " || event.key === "Enter") pressed = event.repeat ? null : capture();
        });
        indicator.addEventListener("click", () => {
          // A poll can update this same DOM button between pressing and releasing it.
          const action = pressed === undefined ? capture() : pressed;
          pressed = undefined;
          checkStationSample();
          if (!action || !canSetInput() || indicator.disabled || stationViews.get(address)?.card !== card) return;
          void write("input", action);
        });
        inputs.push(indicator);
      } else {
        outputs.push(indicator);
      }
      cell.append(indicator);
      list.append(cell);
    }
  }
  const words = element("dl", "", "station-words");
  const [inputWord, outputWord] = ["Simuliertes Eingangswort (IW)", "Simuliertes Sollausgangswort (QW)"].map((label) => {
    const group = element("div");
    const value = element("dd");
    group.append(element("dt", label), value);
    words.append(group);
    return value;
  });
  card.append(words);
  return { card, item, status, inputs, outputs, inputWord, outputWord };
}

function renderStations(stations) {
  const cards = byId("station-cards");
  const links = byId("station-links");
  const monitorStatus = byId("station-observation-status");
  const valuesAvailable = stationValuesAvailable();
  const stationStatus = recipeMonitorPending ? "E/A-Werte nicht durch GET bestätigt"
    : !valuesAvailable ? "E/A-Werte nicht verfügbar"
    : !isStateToken(state.run_epoch) ? "Nur Anzeige · Laufkennung fehlt" : "Im Simulator vorhanden";
  if (monitorStatus) {
    const phase = recipeMonitorPending?.responseReceived ? "Serverantwort zur Rezeptübernahme"
      : online && writing === "recipe" ? "Rezeptübernahme angefragt" : "Rezeptübernahme unbestätigt";
    setText(monitorStatus, recipeMonitorPending
      ? `${phase} – aktuelles Eingangsabbild noch nicht durch GET bestätigt` : "");
  }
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
    view.validInput = isWord(station.inputs);
    setText(view.status, stationStatus);
    setText(view.inputWord, valuesAvailable && isWord(station.inputs) ? String(station.inputs) : "—");
    setText(view.outputWord, valuesAvailable && isWord(station.outputs) ? String(station.outputs) : "—");
    for (let bit = 0; bit < bits; bit++) {
      const input = view.inputs[bit];
      const output = view.outputs[bit];
      if (valuesAvailable && view.validInput) {
        const inputSet = bitSet(station.inputs, bit);
        input.setAttribute("aria-pressed", String(inputSet));
        setText(input, `I${bit}: ${Number(inputSet)}`);
      } else {
        input.removeAttribute("aria-pressed");
        setText(input, `I${bit}: —`);
      }
      if (valuesAvailable && isWord(station.outputs)) {
        const outputSet = bitSet(station.outputs, bit);
        output.dataset.active = String(outputSet);
        setText(output, `Q${bit}: ${Number(outputSet)}`);
      } else {
        delete output.dataset.active;
        setText(output, `Q${bit}: —`);
      }
    }
  }
  setText(byId("station-summary"), stations.length
    ? stations.length + (stations.length === 1 ? " Station" : " Stationen")
    : "Keine Stationen im Simulationszustand.");
}

function localEntries(values) {
  return values && typeof values === "object" && !Array.isArray(values)
    ? Object.entries(values).filter(([, value]) => typeof value === "boolean" || Number.isSafeInteger(value))
    : [];
}

function renderLocals(confirmed) {
  const visible = monitorValuesAvailable() && localValues.length > 0;
  const entries = visible && confirmed ? localValues : [];
  byId("local-observation").hidden = !visible;
  setText(byId("local-status"), !visible ? "" : !confirmed ? "Keine aktuellen lokalen Werte bestätigt."
    : confirmed.stopped ? "STOP · Simulatorzustand, kein aktiver Scan."
    : "RUN · Scan #" + confirmed.seq + " · Simulator");
  const rows = byId("local-rows");
  if (entries.length !== localViews.size || entries.some(([name]) => !localViews.has(name))) {
    localViews.clear();
    rows.replaceChildren(...entries.map(([name]) => name).sort().map((name) => {
      const row = element("tr");
      const heading = element("th", name);
      heading.scope = "row";
      const value = element("td");
      const type = element("td");
      localViews.set(name, { value, type });
      row.append(heading, type, value);
      return row;
    }));
  }
  for (const [name, value] of entries) {
    // User-defined BOOL fields can have the same names as standard block fields.
    let text;
    if (typeof value === "boolean") text = value ? "TRUE" : "FALSE";
    else if (name.endsWith(".RAW")) text = isWord(value) ? `${value} · Simulator-Rohwert` : "—";
    else if (name.endsWith(".VALUE")) text = isWord(value) ? `${value} · Simulator-Skalenwert` : "—";
    else if (name.endsWith(".OUT")) text = isWord(value) ? `${value} · Simulator-Stellwort` : "—";
    else if (name.endsWith(".ERROR")) text = isWord(Math.abs(value)) ? `${value} · Simulator-Regelfehler` : "—";
    else if (name.endsWith(".INTEGRAL")) {
      const million = 1_000_000;
      if (value < 0 || value > 0xffff * million) text = "—";
      else {
        const fraction = value % million;
        text = `${(value - fraction) / million},${String(fraction).padStart(6, "0")} · Simulator-I-Anteil`;
      }
    } else text = name.endsWith(".ET") ? `${value} ms` : String(value);
    const view = localViews.get(name);
    setText(view.type, typeof value === "boolean" ? "BOOL" : name.endsWith(".ET") ? "TIME"
      : name.endsWith(".INTEGRAL") ? "Festkomma" : name.endsWith(".ERROR") ? "DINT" : "UINT");
    setText(view.value, text);
  }
}

function setProgram(program) {
  const value = normalizeProgram(program);
  if (editor.value !== value) {
    setInputValue(editor, value);
    window.STEditor?.refresh();
  }
}

function setDraftLogic(project) {
  draftReplacement++;
  bench?.invalidateDraft();
  library?.invalidateDraft();
  if (validationDraft) clearValidation();
  draftGraph = project.graph;
  setProgram(project.program);
}

function showDraft(project) {
  setDraftLogic(project);
  setInputValue(addressesField, project.addresses.join(", "));
  setDraftSymbols(project.symbols, project.addresses);
}

function syncTrace(connected, acceptedProject, previous, projectReplaced = false) {
  if (!trace) return;
  try {
    trace.sync({
      addresses: state?.stations.map(({ address }) => address) ?? [],
      online: connected,
      projectChanged: acceptedProject !== undefined && (projectReplaced || previous === null
        || !sameProject(projectOf(previous), acceptedProject)),
      // STOP can advance the epoch without replacing the project or its recording.
      ...(acceptedProject !== undefined && previous !== null && state.run_epoch !== undefined
        && state.run_epoch !== previous.run_epoch ? { epochChanged: true } : {}),
    });
  } catch {
    // The historical view must not interrupt state handling or STOP.
    console.error("Signalaufzeichnung konnte nicht synchronisiert werden.");
  }
}

function syncEvents(connected, project, epoch, projectReplaced = false, eventProject) {
  if (!eventsView) return;
  const accepted = project !== undefined;
  const previous = eventsProject;
  const previousID = previous?.eventProject;
  // Omit the binding only for offline notifications and genuinely headerless legacy responses.
  if (accepted && eventProject === undefined && previousID !== undefined) eventProject = null;
  const hasID = typeof eventProject === "string";
  if (accepted) eventsProject = { project, epoch, eventProject: hasID ? eventProject : previousID ?? eventProject };
  try {
    eventsView.sync({
      online: connected,
      projectChanged: accepted && (hasID ? eventProject !== previousID
        : projectReplaced || previous === null || !sameProject(previous.project, project)),
      epochChanged: accepted && previous !== null && previous.epoch !== epoch,
      ...(eventProject === undefined ? {} : { eventProject }),
    });
  } catch {
    // History is independent of the current status, recorder and STOP handling.
    console.error("Fehlerhistorie konnte nicht synchronisiert werden.");
  }
}

function alarmPageVisible() {
  return simulatorPageVisible() && (document.visibilityState ?? "visible") === "visible";
}

function syncAlarms(options) {
  try {
    alarmsView.sync(options);
    return true;
  } catch {
    console.error("Alarmanzeige konnte nicht synchronisiert werden.");
    return false;
  }
}

function invalidateAlarmConfirmation({ expired = false } = {}) {
  const connected = alarmOnline && alarmPageVisible();
  const reason = !connected ? "offline" : expired ? "expired" : "online";
  // Age alone expires the snapshot, not a newer GET with its own deadline.
  if (reason !== "expired") alarmGetCutoff = latestAlarmGetId();
  if (!alarmsView) return;
  if (alarmConfirmation) clearTimeout(alarmConfirmation.timer);
  alarmConfirmation = null;
  // A hard invalidation must still reach the view after an age-only expiry.
  if (alarmUnconfirmed === reason) return;
  alarmUnconfirmed = reason;
  syncAlarms(reason === "expired" ? { online: true, confirmed: false, expired: true }
    : { online: connected, confirmed: false });
}

function alarmMatchesSimulator() {
  return alarmOnline && online && alarmPageVisible() && !writing && !stopQueued && !importing && !operandDirty
    && state !== null && baseline !== null && sameProject(baseline, projectOf(state)) && !dirty();
}

function confirmAlarmRead({ getId, alarmStarted, alarmVisibleAtStart }, projectChanged, firstState) {
  if (!alarmsView) return;
  if (getId === null || getId <= alarmGetCutoff || !alarmVisibleAtStart) {
    if (projectChanged) invalidateAlarmConfirmation();
    return;
  }
  const deadline = alarmStarted + simulatorFreshnessMs;
  const remaining = () => {
    const now = performance.now();
    return Number.isFinite(alarmStarted) && Number.isFinite(now) && now >= alarmStarted ? deadline - now : NaN;
  };
  const matches = alarmMatchesSimulator();
  const remainingMs = remaining();
  if (!matches || !Number.isFinite(remainingMs)) {
    invalidateAlarmConfirmation();
    return;
  }
  if (remainingMs <= 0 && firstState) {
    // There is no earlier alarm instance or pending ACK to check on the first state.
    invalidateAlarmConfirmation({ expired: !projectChanged });
    return;
  }
  if (alarmConfirmation) clearTimeout(alarmConfirmation.timer);
  const source = state;
  const candidate = { timer: null };
  const matchesCandidate = () => alarmConfirmation === candidate && state === source && alarmMatchesSimulator();
  const fresh = () => matchesCandidate() && remaining() > 0;
  // The panel separately checks the alarm status and its instance before accepting an age-only expiry.
  const expiredOnly = () => !projectChanged && matchesCandidate() && remaining() <= 0;
  function expire() {
    if (alarmConfirmation !== candidate) return;
    const left = remaining();
    if (left > 0) candidate.timer = setTimeout(expire, Math.ceil(left));
    else invalidateAlarmConfirmation({ expired: left <= 0 && matchesCandidate() });
  }
  alarmConfirmation = candidate;
  alarmUnconfirmed = null;
  if (remainingMs > 0) candidate.timer = setTimeout(expire, Math.ceil(remainingMs));
  if (!syncAlarms({ status: source.alarm_status, online: true, confirmed: true, fresh, expiredOnly,
    remainingMs: Math.max(0, remainingMs), getId, latestGetId: latestAlarmGetId })) invalidateAlarmConfirmation();
}

function confirmRecipeMonitor(read, next) {
  const pending = recipeMonitorPending;
  if (!pending) return;
  const now = performance.now();
  if (!Number.isSafeInteger(read.readId) || read.readId <= pending.afterReadId
      || read.epoch !== simulatorEpoch || read.offlineEpoch !== simulatorOfflineEpoch || !simulatorPageVisible()
      || !Number.isFinite(read.started) || !Number.isFinite(now) || now < read.started
      || now - read.started >= simulatorFreshnessMs || Object.hasOwn(next, "scan_error")
      || !isStateToken(next.run_epoch) || pending.retiredEpochs.has(next.run_epoch)
      || !next.stations.every(({ inputs, outputs }) => isWord(inputs) && isWord(outputs))) return;
  // GET confirms the current image, not the recipe POST's historical context or result.
  recipeMonitorPending = null;
}

function applyState(next, { discard = false, savedDraft = null, simulatorRead = null, projectReplaced = false,
  stationRead = simulatorRead?.stationRead,
  offlineEpoch = simulatorRead?.offlineEpoch ?? simulatorOfflineEpoch } = {}) {
  // A superseded response cannot replace the state or leave its previous observation confirmed.
  if (simulatorRead && recipeSupersededEpochs.has(next.run_epoch)) {
    recipeMonitorPending ??= { afterReadId: simulatorReadCount, responseReceived: true,
      writeEpoch: state?.run_epoch, retiredEpochs: new Set(retiredScanEpochs) };
    invalidateSimulatorConfirmation();
    renderRuntime();
    updateControls();
    return;
  }
  const previous = state;
  clearScanConfirmation();
  adoptScanEpoch(next.run_epoch, next.mode);
  const project = projectOf(next);
  if (savedDraft) {
    // Bewahre nach dem Absenden ersetzte Entwürfe und einzeln geänderte Felder.
    if (!operandDirty && draftReplacement === savedDraft.replacement) {
      if (draftGraph === undefined && editor.value === savedDraft.program) setProgram(project.program);
      if (sameGraph(draftGraph, savedDraft.graph)) draftGraph = project.graph;
      if (addressesField.value === savedDraft.addressText) setInputValue(addressesField, project.addresses.join(", "));
      if (sameSymbols(readSymbols(), savedDraft.symbols)) setDraftSymbols(project.symbols, readAddresses());
    }
    baseline = project;
  } else if (discard || (!operandDirty && writing !== "project" && (!baseline
      || (projectKind(baseline) === projectKind(project) && !sameProject(baseline, project) && !dirty())))) {
    baseline = project;
    showDraft(project);
    // Adopting this GET's own project is not a local draft change.
    if (simulatorRead) {
      simulatorDraft = readDraft();
      simulatorAddressText = addressesField.value;
    }
  }
  state = next;
  localValues = projectKind(next) === "ST" ? localEntries(next.locals) : [];
  online = true;
  if (simulatorRead?.alarmVisibleAtStart && alarmPageVisible() && offlineEpoch === simulatorOfflineEpoch) alarmOnline = true;
  if (!discard) {
    // Alte Antworten dürfen die Historie verwerfen, aber nicht wieder freigeben.
    const active = simulatorPageActive && offlineEpoch === simulatorOfflineEpoch;
    if (active && historyReadCutoff !== null && simulatorRead?.readId > historyReadCutoff) {
      historyReadCutoff = null;
    }
    const historyOnline = active && historyReadCutoff === null;
    syncEvents(historyOnline, project, next.run_epoch, projectReplaced, stateEventProjects.get(next));
    syncTrace(historyOnline, project, previous, projectReplaced);
  }
  setText(byId("connection"), "Simulator verbunden");
  if (simulatorRead) confirmRecipeMonitor(simulatorRead, next);
  if (!discard) acceptStationSample(stationRead);
  renderRuntime();
  if (simulatorRead) {
    confirmSimulatorRead(simulatorRead);
    confirmScanRead(simulatorRead, project);
  }
  updateControls();
  if (simulatorRead && alarmsView) {
    // Auto-adoption can leave the draft clean even though this GET switched projects.
    const projectChanged = projectReplaced || (previous !== null && !sameProject(projectOf(previous), project));
    confirmAlarmRead(simulatorRead, projectChanged, previous === null);
  }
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
}

function markOffline(message) {
  online = false;
  clearStationSample();
  alarmOnline = false;
  invalidateAlarmConfirmation();
  syncEvents(false);
  syncTrace(false);
  clearSimulatorConfirmation();
  clearScanConfirmation();
  setText(byId("connection"), message);
  renderRuntime();
}

async function requestJSON(path, payload, { onResponse, beforeSend, ...options } = {}) {
  const request = {
    method: payload === undefined ? "GET" : "POST",
    headers: payload === undefined ? undefined : { "Content-Type": "application/json" },
    body: payload === undefined ? undefined : JSON.stringify(payload),
    cache: "no-store",
    signal: AbortSignal.timeout(5000),
    ...options,
  };
  beforeSend?.();
  const response = await fetch("/api/" + path, request);
  const data = await response.json().catch(() => null);
  if (response.status === 404 && ["project", "validate", "hardware", "bench-preview", "library-preview"].includes(path)) {
    throw new Error("/api/" + path + " auf diesem Server nicht verfügbar (HTTP 404).");
  }
  if (typeof data?.error === "string") throw new Error(data.error);
  if (!response.ok) throw new Error("HTTP " + response.status);
  onResponse?.(response);
  return data;
}

async function requestState(path, payload, beforeSend) {
  let eventProject;
  const data = await requestJSON(path, payload, {
    ...(path === "recipe" || path === "input" ? { mode: "same-origin", redirect: "error" } : {}),
    beforeSend,
    onResponse(response) {
      try {
        const id = response.headers?.get?.("X-Sentinel-Event-Project");
        if (id != null) eventProject = typeof id === "string" && id.length === 32 && !/[^0-9a-f]/.test(id) ? id : null;
      } catch {
        eventProject = null;
      }
    },
  });
  if (!data || !["RUN", "STOP"].includes(data.mode) || !Number.isFinite(data.cycle_ms)
      || typeof data.program !== "string" || !Array.isArray(data.stations)
      || (Object.hasOwn(data, "scan_error") && typeof data.scan_error !== "string")
      || (Object.hasOwn(data, "run_epoch") && !isStateToken(data.run_epoch))
      || !data.stations.every((station) => station
        && Number.isInteger(station.inputs) && Number.isInteger(station.outputs))
      || !validAddresses(data.stations.map((station) => station.address))
      || (Object.hasOwn(data, "symbols") && symbolProblem(data.symbols, data.stations.map((station) => station.address)))) {
    throw new Error("Ungültige Zustandsantwort");
  }
  if (Object.hasOwn(data, "graph")) {
    const kind = projectKind(data);
    if (!graphKinds.some(([language]) => language === kind)) throw new Error("Ungültige grafische Zustandsantwort");
    const expectedLists = { KOP: ["rungs"], FUP: ["nodes", "wires"], SFC: ["steps", "transitions"] }[kind];
    if (data.program !== "" || !Object.hasOwn(data, "symbols") || !expectedLists.every((key) => Array.isArray(data.graph[key]))) {
      throw new Error(`Ungültige ${kind}-Zustandsantwort`);
    }
    // Validate without replacing the graph used to compare against the submitted project.
    // Without the optional editor, retain the graph as read-only, not ST.
    const { api } = graphEditors[kind];
    if (typeof api?.normalize === "function") api.normalize(data.graph);
  }
  stateEventProjects.set(data, eventProject);
  return data;
}

function errorText(error) {
  if (error.name === "TimeoutError") return "Zeitüberschreitung";
  if (error instanceof TypeError) return "Netzwerkfehler";
  return error.message || "Unbekannter Fehler";
}

function poll() {
  recheckHardware();
  checkStationSample();
  if (reading || writing) return;
  // Count the whole GET, including parsing, and bind it to the current page and draft.
  const started = performance.now();
  const scanClockAtStart = noteScanTime(started);
  if (scanConfirmation && (!scanClockAtStart || started >= scanConfirmation.deadline)) {
    clearScanConfirmation();
    showScanObservation();
  }
  const simulatorRead = {
    started,
    stationRead: stationRequest(started),
    // Count all started polls so an unpublished GET leaves a sequence gap.
    readId: simulatorReadCount < Number.MAX_SAFE_INTEGER ? ++simulatorReadCount : null,
    scanClockAtStart,
    epoch: simulatorPageVisible() && !importing ? simulatorEpoch : null,
    offlineEpoch: simulatorOfflineEpoch,
    baselineAtStart: baseline,
    projectAtStart: state ? projectOf(state) : null,
    runEpochAtStart: state?.run_epoch,
  };
  const alarmVisibleAtStart = !!alarmsView && alarmPageVisible();
  const alarmStarted = alarmsView ? performance.now() : started;
  // Count actual GET starts, including responses that never become eligible for confirmation.
  if (alarmGetId === Number.MAX_SAFE_INTEGER) invalidateAlarmConfirmation();
  const getId = alarmGetId < Number.MAX_SAFE_INTEGER ? ++alarmGetId : null;
  reading = requestState("state")
    .then((next) => applyState(next, { simulatorRead: {
      ...simulatorRead, getId, alarmStarted, alarmVisibleAtStart, receivedAt: Date.now(),
    } }))
    .catch((error) => {
      const prefix = state ? "Zustand nicht aktuell: " : "Zustand nicht verfügbar: ";
      markOffline(prefix + errorText(error));
      updateControls();
    })
    .finally(() => { reading = null; });
}

function matchesRecipeBaseline({ expected, run_epoch, recipe_token, inputs }, snapshot) {
  const { project, mode, runEpoch, recipeToken, stations } = snapshot;
  return mode === "STOP" && isStateToken(runEpoch) && isStateToken(recipeToken)
    && run_epoch === runEpoch && recipe_token === recipeToken && sameGraph(expected, project)
    && alignedList(inputs, stations) && stations.every(({ address, inputs: word }, i) => {
      const entry = inputs[i];
      return exactFields(entry, "address", "inputs") && entry.address === address && entry.inputs === word;
    });
}

function prepareRecipeWrite(payload) {
  if (reading || writing || stopQueued || !exactFields(payload, "expected", "run_epoch", "recipe_token", "inputs", "values")) return null;
  const snapshot = getSimulatorSnapshot();
  if (!matchesRecipeBaseline(payload, snapshot)) return null;
  const { expected, values } = payload;
  const { project, stations, runEpoch, recipeToken } = snapshot;
  if (!exactFields(expected, "addresses", "program", "symbols") || !alignedList(expected.addresses, project.addresses)
      || !alignedList(expected.symbols, project.symbols)
      || !expected.symbols.every((symbol) => exactFields(symbol, "name", "address", "port", "bit"))) return null;
  const inputSymbols = project.symbols.filter(({ port }) => port === "I");
  if (inputSymbols.length === 0 || !alignedList(values, inputSymbols)) return null;
  const inputs = stations.map(({ address, inputs }) => ({ address, inputs }));
  const result = new Map(inputs.map(({ address, inputs }) => [address, inputs]));
  const heldValues = [];
  for (const [i, { name, address, bit }] of inputSymbols.entries()) {
    const entry = values[i];
    if (!exactFields(entry, "name", "value") || entry.name !== name) return null;
    const { value } = entry;
    if (typeof value !== "boolean") return null;
    const word = result.get(address);
    result.set(address, value ? word | (1 << bit) : word & ~(1 << bit));
    heldValues.push({ name, value });
  }
  // Copy the matched click data before yielding; never substitute a newer epoch, token or image.
  return { payload: { expected: project, run_epoch: runEpoch, recipe_token: recipeToken, inputs, values: heldValues }, result };
}

window.SentinelRecipeBridge = {
  async apply(payload) {
    return (await write("recipe", payload)) === true;
  },
};

class InputChanged extends Error {}

function checkInputBeforeSend(clicked, payload) {
  const expected = payload.if_current;
  if (stopQueued || expected.run_epoch !== state.run_epoch || expected.mode !== state.mode
      || state.stations.find(s => s.address === payload.address)?.inputs !== expected.inputs
      || !sameProject(clicked.project, projectOf(state))
      || !stationValuesAvailable() || !(stationRemaining(clicked.sample) > 0)) {
    throw new InputChanged("Änderung abgebrochen: Simulatorstand oder Eingangswort erneut prüfen.");
  }
}

async function write(path, payload, savedDraft = null, runNotice = "") {
  const operation = path === "mode" ? payload.mode : path;
  const clicked = operation === "input" ? { sample: payload.sample, project: projectOf(state) } : null;
  if (clicked) payload = payload.request;
  const starting = operation === "RUN";
  const stopping = operation === "STOP";
  const recipe = operation === "recipe" ? prepareRecipeWrite(payload) : null;
  if (operation === "recipe" && !recipe) return false;
  if (recipe) payload = recipe.payload;
  const report = (message) => setText(byId("feedback"), runNotice ? `${runNotice} ${message}` : message);
  if (stopping ? !state : !online) return;
  if (writing) {
    if (stopping && writing !== "STOP" && !stopQueued) {
      stopQueued = true;
      updateControls();
      report("STOP vorgemerkt …");
    }
    return;
  }
  writing = operation;
  if (draftGraph?.language === "SFC" || projectKind(state) === "SFC"
      || hasPowerFlow(draftGraph?.language) || hasPowerFlow(projectKind(state))) invalidateSimulatorConfirmation();
  updateControls();
  report(stopping ? "Übertrage STOP …" : "Übertrage Änderung …");
  let runFailure = "";
  try {
    // Ein älterer GET darf eine bestätigte Änderung nicht überschreiben.
    await reading;
    if (starting) {
      if (stopQueued) {
        runFailure = "Start abgebrochen: STOP wurde vorgemerkt.";
      } else if (!online || operandDirty || dirty() || importing || !sameProject(payload.expected, projectOf(state))) {
        runFailure = "Start abgebrochen: Prüfen Sie den aktuellen Projektstand.";
      } else if (payload.run_epoch !== state.run_epoch) {
        // Never replace the epoch captured at the click with one seen by this GET.
        runFailure = "Start abgebrochen: Startfreigabe hat sich geändert. Für einen neuen Start erneut RUN wählen.";
      }
      if (runFailure) {
        report(runFailure);
        return;
      }
    }
    if (operation === "project" && (!online || operandDirty || state.mode !== "STOP" || !sameProject(payload.expected, projectOf(state)))) {
      setText(byId("feedback"), "Speichern abgebrochen: Prüfen Sie den aktuellen Projektstand und Modus.");
      return;
    }
    if (recipe && (reading || !matchesRecipeBaseline(payload, getSimulatorSnapshot(true)))) {
      report("Rezept nicht gesendet: STOP vorgemerkt oder Vorprüfung nicht mehr aktuell.");
      return false;
    }
    // STOP ist auch bei einem unbestätigten Zustand zulässig.
    if (!online && !stopping) {
      setText(byId("feedback"), "Änderung abgebrochen: Aktueller Zustand nicht verfügbar.");
      return;
    }
    // A write may change the observed values. Only the next fresh GET confirms them again.
    clearSimulatorConfirmation();
    invalidateAlarmConfirmation();
    const offlineEpoch = simulatorOfflineEpoch;
    if (recipe) {
      // An ineligible GET must not retire an epoch for the next eligible GET.
      recipeMonitorPending = { afterReadId: simulatorReadCount, responseReceived: false,
        writeEpoch: payload.run_epoch, retiredEpochs: new Set(retiredScanEpochs) };
      renderRuntime();
      updateControls({ syncGraphs: false });
    }
    const stationRead = stationRequest();
    const next = await requestState(path, payload, clicked ? () => checkInputBeforeSend(clicked, payload) : undefined);
    const failedStart = starting && next.mode === "STOP" && next.scan_error;
    const graphInvolved = [next, payload, payload.expected].some((project) => projectKind(project) !== "ST");
    if (operation === "project" && graphInvolved && (next.mode !== "STOP" || !sameProject(payload, projectOf(next)))) {
      throw new Error("Speicherantwort stimmt nicht mit dem gesendeten Projekt in STOP überein.");
    }
    if (starting && graphInvolved && ((!failedStart && next.mode !== "RUN") || !sameProject(payload.expected, projectOf(next)))) {
      throw new Error("RUN-Antwort stimmt nicht mit dem erwarteten Projekt und Modus überein.");
    }
    if (stopping && next.mode !== "STOP") throw new Error("STOP wurde nicht bestätigt.");
    if (recipe && (next.mode !== "STOP" || Object.hasOwn(next, "scan_error") || !isStateToken(next.run_epoch)
        || next.run_epoch === payload.run_epoch || !sameProject(payload.expected, projectOf(next))
        || !next.stations.every(({ address, inputs }) => inputs === recipe.result.get(address)))) {
      throw new Error("Rezeptantwort stimmt nicht mit dem erwarteten Projekt, Eingangsabbild oder STOP überein.");
    }
    if (recipe) {
      recipeMonitorPending.responseReceived = true;
      recipeSupersededEpochs.add(payload.run_epoch);
      if (recipeSupersededEpochs.size > recipeSupersededEpochLimit) {
        recipeSupersededEpochs.delete(recipeSupersededEpochs.values().next().value);
      }
    }
    if (recipeMonitorPending && isStateToken(next.run_epoch)) {
      // A later successful write (e.g. queued STOP) can retire an epoch but cannot confirm the monitor.
      const pending = recipeMonitorPending;
      if (pending.writeEpoch !== next.run_epoch) pending.retiredEpochs.add(pending.writeEpoch);
      pending.writeEpoch = next.run_epoch;
      pending.afterReadId = simulatorReadCount;
    }
    applyState(next, { savedDraft, offlineEpoch, stationRead, projectReplaced: operation === "project" || operation === "program" });
    if (failedStart) runFailure = "RUN fehlgeschlagen: Simulator bleibt in STOP.";
    report(savedDraft
      ? ((operandDirty || dirty()) ? "Projekt gespeichert. Neuere Änderungen bleiben im Entwurf." : "Projekt gespeichert.")
      : runFailure || (stopping ? "STOP bestätigt." : recipe ? "Rezept per Serverantwort bestätigt." : "Änderung übernommen."));
    if (recipe) return true;
  } catch (error) {
    if (error instanceof InputChanged) {
      report(error.message);
      return;
    }
    markOffline("Zustand unbestätigt – erneute Abfrage");
    const reason = errorText(error);
    if (starting) runFailure = `RUN nicht bestätigt: ${reason}.`;
    report(`${stopping ? "STOP" : recipe ? "Rezept" : "Änderung"} nicht bestätigt: ${reason}`);
    if (recipe) return false;
  } finally {
    if (recipe) clearSimulatorConfirmation();
    writing = null;
    if (stopQueued) {
      // Wait for the earlier write's browser-side outcome, even on timeout.
      stopQueued = false;
      void write("mode", { mode: "STOP" }, null, runFailure);
    } else {
      updateControls();
      if (!online) poll();
    }
  }
}

function validationIsCurrent(snapshot, draft = readDraft()) {
  return !importing && !operandDirty && validationDraft === snapshot && snapshot.addressText === addressesField.value && sameProject(snapshot, draft);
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
    const label = entry.field === "graph" ? graphEditors[projectKind(validationDraft)]?.label ?? diagnosticFields.graph : diagnosticFields[entry.field];
    item.append(element("span", `${label}${position}: ${entry.message}`));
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
  if (!online || importing || operandDirty) return;
  const draft = readDraft();
  const snapshot = { ...draft, addressText: addressesField.value };
  validationDraft = snapshot;
  if (!draft.addresses) {
    showDiagnostics(false, [{ field: "addresses", message: addressMessage }]);
    return;
  }
  const problem = symbolProblem(draft.symbols, draft.addresses);
  if (draft.symbols.some(({ address }) => address === null) || (allowsOrphanSymbols(projectKind(draft)) && problem)) {
    // An unselected station cannot be represented as a numeric API address.
    showDiagnostics(false, [{ field: "symbols", message: problem.message }], problem);
    return;
  }
  const incomplete = graphDraftProblem(draft);
  if (incomplete) {
    showDiagnostics(false, [incomplete]);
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
    return stToolsAvailable() && snapshot && snapshot.addressText === addressesField.value && sameProject(snapshot.project, draft);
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
    const disabled = !state || importing || !stToolsAvailable();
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
  const chooseButton = byId("library-choose");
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
    return stToolsAvailable() && online && !writing && !importing && state?.mode === "STOP" && sameProject(baseline, projectOf(state));
  }

  function isCurrent(record, draft = readDraft(), available = canCheck()) {
    return attempt === record && selected === record.file && available && sameProject(baseline, record.server)
      && record.addressText === addressesField.value && sameProject(record.project, draft);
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
    chooseButton.disabled = !stToolsAvailable();
    if (chooseButton.disabled && selected) {
      selected = null;
      status.removeAttribute("aria-busy");
      setText(filename, "Keine Datei ausgewählt.");
      setText(status, "");
    }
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

  chooseButton.addEventListener("click", () => {
    if (stToolsAvailable()) fileInput.click();
  });
  fileInput.addEventListener("change", async () => {
    const file = fileInput.files[0];
    fileInput.value = "";
    if (!file || !stToolsAvailable()) return;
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

function switchPrompt(draft, targetKind) {
  const kind = projectKind(draft);
  if (kind === targetKind) return null;
  const source = graphEditors[kind]?.label ?? (draft.program ? "ST-Quelltext" : null);
  return source ? `${source} verwerfen und zu ${targetKind} wechseln?` : null;
}

function confirmDraftReplacement(prompt) {
  if (!operandDirty) return !prompt || window.confirm(prompt);
  const warning = draftGraph?.language === "SFC" ? "Nicht übernommene Eingaben verwerfen?" : "Nicht übernommenen Operandentext verwerfen?";
  if (!window.confirm(prompt ? `${prompt}\n${warning}` : warning)) return false;
  graphEditors[draftGraph?.language]?.view?.discardOperand?.();
  // The editor reports the new dirty state synchronously. Do not lose the text
  // if an incomplete host implementation did not actually discard it.
  return !operandDirty;
}

editor.addEventListener("input", updateControls);
addressesField.addEventListener("input", updateControls);
validateButton.addEventListener("click", () => void validateDraft());
for (const [language, { button, api, label }] of graphKinds) {
  button?.addEventListener("click", () => {
    if (button.disabled || !canSwitchDraft() || !graphEditors[language].view) return;
    const draft = readDraft();
    if (projectKind(draft) === language || !draft.addresses) return;
    let graph;
    try {
      graph = api.normalize(api.create(draft.addresses));
    } catch (error) {
      setText(byId("feedback"), `${label} konnte nicht angelegt werden: ${errorText(error)}`);
      return;
    }
    if (!confirmDraftReplacement(switchPrompt(draft, language))) return;
    setDraftLogic({ program: "", graph });
    setText(byId("feedback"), `${label} als Entwurf angelegt. Zum Übernehmen in STOP speichern.`);
    updateControls();
  });
}
graphToST?.addEventListener("click", () => {
  if (graphToST.disabled || !canSwitchDraft()) return;
  const prompt = switchPrompt(readDraft(), "ST");
  if (!prompt || !confirmDraftReplacement(prompt)) return;
  setDraftLogic({ program: "" });
  setText(byId("feedback"), "Zu einem leeren ST-Entwurf gewechselt. Zum Übernehmen in STOP speichern.");
  updateControls();
});
addSymbol.addEventListener("click", () => {
  if (!state || addSymbol.disabled) return;
  const view = createSymbolRow();
  const addresses = readAddresses();
  setStationOptions(view, addresses, addresses ? String(addresses[0]) : "");
  updateControls();
  view.name.focus();
});
byId("save").addEventListener("click", () => {
  if (byId("save").disabled) return;
  const draft = readDraft();
  if (!draft.addresses || symbolProblem(draft.symbols, draft.addresses) || graphDraftProblem(draft)) return;
  void write("project", { ...draft, expected: baseline }, {
    ...draft, addressText: addressesField.value, replacement: draftReplacement,
  });
});
byId("discard").addEventListener("click", () => {
  if (byId("discard").disabled || !state) return;
  const draft = readDraft();
  const prompt = switchPrompt(draft, projectKind(state)) ?? ((operandDirty || dirty(draft)) ? "Entwurf verwerfen und Serverstand laden?" : null);
  if (!confirmDraftReplacement(prompt)) return;
  // Keep the fresh mapping image, but require a GET started after adoption for HMI samples.
  if (projectKind(state) === "ST") hmiReadCutoff = simulatorReadCount;
  if (hasPowerFlow(projectKind(draft)) || hasPowerFlow(projectKind(state))) invalidateSimulatorConfirmation();
  invalidateAlarmConfirmation();
  applyState(state, { discard: true });
  setText(byId("feedback"), "Serverstand geladen.");
});
byId("run").addEventListener("click", () => {
  if (byId("run").disabled) return;
  const runEpoch = state.run_epoch;
  void write("mode", { mode: "RUN", expected: baseline, ...(runEpoch === undefined ? {} : { run_epoch: runEpoch }) });
});
byId("stop").addEventListener("click", () => {
  if (canStop()) void write("mode", { mode: "STOP" });
});

function sfcProjectFile({ addresses, program, symbols, graph }) {
  return { version: 5, addresses, program, symbols, graph };
}

function sfcProjectTooLarge(draft) {
  return new Blob([JSON.stringify(sfcProjectFile(draft))]).size > maxProjectBytes;
}

function downloadJSON(project, filename) {
  const graphical = project.version === 3 || project.version === 4 || project.version === 5;
  // Match the server's compact encoding; nesting must not inflate valid graphs past 64 KiB.
  const text = graphical ? JSON.stringify(project) : JSON.stringify(project, null, 2) + "\n";
  const file = new Blob([text], { type: "application/json" });
  if (graphical && file.size > maxProjectBytes) {
    setText(byId("feedback"), `Export nicht möglich: ${projectTooLargeMessage}`);
    return;
  }
  const url = URL.createObjectURL(file);
  const link = element("a");
  link.href = url;
  link.download = filename;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

byId("export").addEventListener("click", () => {
  if (operandDirty) return;
  const draft = readDraft();
  const { addresses, program, symbols, graph } = draft;
  const kind = projectKind(draft);
  if (!addresses || symbolProblem(symbols, addresses, { allowOrphans: allowsOrphanSymbols(kind) })) return;
  const version = graphEditors[kind]?.version;
  const project = version === 3 ? { version, addresses, symbols, program, graph }
    : version === 4 ? { version, addresses, program, symbols, graph }
    : version === 5 ? sfcProjectFile(draft)
    : symbols.length ? { version: 2, addresses, program, symbols } : { version: 1, addresses, program };
  downloadJSON(project, "sentinel-projekt.json");
});

// Check number spelling before parsing the project. JSON.parse will validate the
// grammar, but would lose the distinction between e.g. 1, 1.0 and 1e0.
function checkProjectJSON(text) {
  const scopes = [];
  const objects = [];
  const tokens = /"(?:\\[\s\S]|[^"\\])*"|[{}\[\]:,]|-?[0-9]+(\.[0-9]+)?([eE][+-]?[0-9]+)?/g;
  const versionValue = /[\t\n\r ]*(-?[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?)[\t\n\r ]*(?=[,}])/y;
  const asciiKey = (raw) => raw?.replace(/\\(?:u([0-9a-fA-F]{4})|[\s\S])/g,
    (escape, hex) => hex ? String.fromCharCode(parseInt(hex, 16)) : escape);
  // Only the path through graph → group → entry is needed, even for an invalid nested value.
  const childPath = (scope) => !scope ? [] : scope.path.length >= 3 ? scope.path
    : [...scope.path, scope.members ? asciiKey(scope.members.at(-1)) : scope.index];
  const graphLocation = ([root, group, index]) => {
    if (root !== '"graph"' || (version !== 4 && version !== 5)) return "";
    if (version === 5) {
      if (Number.isInteger(index) && group === '"steps"') return `Schritt an Position ${index + 1}: `;
      if (Number.isInteger(index) && group === '"transitions"') return `Transition ${index + 1}: `;
      return "SFC-Graph: ";
    }
    if (Number.isInteger(index)) {
      if (group === '"nodes"') return `Block an Position ${index + 1}: `;
      if (group === '"wires"') return `Leitung ${index + 1}: `;
    }
    return "FUP-Graph: ";
  };
  let previous;
  let version;
  let nonIntegerPath;
  for (const match of text.matchAll(tokens)) {
    const [token, fraction, exponent] = match;
    const scope = scopes.at(-1);
    if (token === "{") {
      const object = { members: [], path: childPath(scope) };
      objects.push(object);
      scopes.push(object);
    } else if (token === "[") scopes.push({ index: 0, path: childPath(scope) });
    else if (token === "}" || token === "]") scopes.pop();
    else if (token === "," && scope?.index !== undefined) scope.index++;
    else if (token === ":" && previous?.startsWith('"') && scope?.members) {
      scope.members.push(previous);
      // Only a root member named version sets the format, including escaped ASCII.
      if (scopes.length === 1 && asciiKey(previous) === '"version"') {
        versionValue.lastIndex = match.index + 1;
        version = Number(versionValue.exec(text)?.[1]);
      }
    } else if ((fraction || exponent) && !nonIntegerPath) nonIntegerPath = childPath(scope);
    previous = token;
  }
  if ((version === 3 || version === 4 || version === 5) && nonIntegerPath) {
    const location = graphLocation(nonIntegerPath);
    throw new Error(`${location}Version ${version} benötigt JSON-Ganzzahlen ohne Nachkomma oder Exponent.`);
  }
  for (const { members, path } of objects) {
    const keys = new Set();
    for (const member of members) {
      const key = JSON.parse(member);
      if (keys.has(key)) {
        const location = graphLocation(!path.length && key === "graph" ? ['"graph"'] : path);
        throw new Error(`${location}Doppelter JSON-Schlüssel in der Projektdatei.`);
      }
      keys.add(key);
    }
  }
}

function directSignal(name) {
  const direct = /^S([0-9]+)\.([IQ])([0-9]+)$/.exec(name); // Syntax was checked by normalize.
  return direct ? { address: Number(direct[1]), port: direct[2], bit: Number(direct[3]) } : null;
}

function signalResolver(addresses, symbols) {
  const stations = new Set(addresses);
  const aliases = new Map(symbols.map((symbol) => [symbol.name.toUpperCase(), symbol]));
  return (operand, port, where) => {
    const name = operand.toUpperCase();
    const signal = directSignal(name) ?? aliases.get(name);
    if (!signal) throw new Error(`${where}: Unbekannter Alias in der Symboltabelle.`);
    if (!stations.has(signal.address)) throw new Error(`${where}: Station S${signal.address} ist nicht konfiguriert.`);
    if (signal.port !== port) throw new Error(`${where}: Operand muss ${port === "I" ? "einen Eingang (I)" : "einen Ausgang (Q)"} bezeichnen.`);
    return `S${signal.address}.${port}${signal.bit}`;
  };
}

function checkKOPReferences({ graph, addresses, symbols }, used) {
  const resolve = signalResolver(addresses, symbols);
  const coils = new Set();
  graph.rungs.forEach(({ coil, sections }, r) => {
    const where = `Netzwerk ${r + 1}`;
    const target = resolve(coil, "Q", `${where}, Endspule`);
    if (coils.has(target)) throw new Error(`${where}, Endspule: Ausgang ${target} ist bereits als Spule belegt.`);
    coils.add(target);
    used?.add(target);
    sections.forEach(({ branches }, s) => branches.forEach((branch, b) => branch.forEach(({ operand }, c) => {
      const input = resolve(operand, "I", `${where}, Abschnitt ${s + 1}, Zweig ${b + 1}, Kontakt ${c + 1}`);
      used?.add(input);
    })));
  });
}

// Structural failures are rejected by normalize. These errors describe a plan that
// can remain open, be corrected or exported, but is not yet a server project.
function fupDraftProblem({ graph, addresses, symbols }, onSignal) {
  if (graph?.language !== "FUP" || typeof graphEditors.FUP.api?.normalize !== "function") return null;
  const problem = (message) => ({ field: "graph", message });
  const { nodes, wires } = graph;
  const outputs = nodes.filter(({ type }) => type === "OUT");
  if (!outputs.length) return problem("Mindestens ein OUT-Block ist erforderlich.");
  const drivers = new Map(nodes.map(({ id }) => [id, []]));
  for (const { from, to, pin } of wires) drivers.get(to)[pin] = from;
  const pinCount = { IN: 0, NOT: 1, OUT: 1, AND: 2, OR: 2 };
  for (const { id, type } of nodes) {
    for (let pin = 0; pin < pinCount[type]; pin++) {
      if (drivers.get(id)[pin] === undefined) return problem(`Block ${id}, Pin ${pin}: Eingang ist nicht verbunden.`);
    }
  }
  const contributing = new Set();
  const upstream = outputs.map(({ id }) => id);
  while (upstream.length) {
    const id = upstream.pop();
    if (contributing.has(id)) continue;
    contributing.add(id);
    upstream.push(...drivers.get(id));
  }
  const unused = nodes.find(({ id }) => !contributing.has(id));
  if (unused) return problem(`Block ${unused.id}: Trägt zu keinem OUT-Block bei.`);
  const resolve = signalResolver(addresses, symbols);
  const coils = new Set();
  try {
    for (const { id, type, operand } of nodes) {
      if (type !== "IN" && type !== "OUT") continue;
      const where = `Block ${id}`;
      const signal = resolve(operand, type === "IN" ? "I" : "Q", where);
      onSignal?.(signal, type, id);
      if (type === "OUT") {
        if (coils.has(signal)) return problem(`${where}: Ausgang ${signal} ist bereits als Spule belegt.`);
        coils.add(signal);
      }
    }
  } catch (error) {
    return problem(error.message);
  }
  return null;
}

function graphDraftProblem(draft, tooLarge) {
  if (projectKind(draft) !== "SFC") return fupDraftProblem(draft);
  if (tooLarge ?? sfcProjectTooLarge(draft)) return { field: "project", message: projectTooLargeMessage };
  const { api } = graphEditors.SFC;
  if (typeof api?.problem !== "function") return { field: "graph", message: "SFC-Prüfung nicht verfügbar." };
  return api.problem(draft.graph, draft.addresses, draft.symbols);
}

function parseProjectFile(text, mappingSignals) {
  // Only legacy ST imports allow a UTF-8 BOM.
  const bom = text.startsWith("\ufeff");
  const json = bom ? text.slice(1) : text;
  checkProjectJSON(json);
  const project = JSON.parse(json);
  if (![1, 2, 3, 4, 5].includes(project?.version) || !validAddresses(project.addresses) || typeof project.program !== "string") {
    throw new Error("Erwartet: Projektversion 1 oder 2 (ST), Version 3 (KOP), Version 4 (FUP) oder Version 5 (SFC) und gültige Stationsadressen.");
  }
  const { version, addresses, program } = project;
  const kind = graphKinds.find(([, entry]) => entry.version === version)?.[0] ?? "ST";
  const graphical = kind !== "ST";
  if (graphical && bom) throw new Error(`Version ${version} erwartet UTF-8-JSON ohne BOM.`);
  const fields = ["version", "addresses", "program"];
  if (version >= 2) fields.push("symbols");
  if (graphical) fields.push("graph");
  if (Object.keys(project).some((key) => !fields.includes(key))) {
    throw new Error("Unbekannte Felder in der Projektdatei.");
  }
  if (version === 2 && (!Array.isArray(project.symbols) || !project.symbols.length)) {
    throw new Error("Version 2 benötigt eine nicht leere Symbolliste.");
  }
  if (graphical && (program !== "" || !Array.isArray(project.symbols) || project.graph?.language !== kind)) {
    const name = { KOP: "einen Kontaktplan", FUP: "einen Funktionsplan", SFC: "eine Schrittkette" }[kind];
    throw new Error(`Version ${version} benötigt ${name}, eine Symbolliste und einen leeren Programmtext.`);
  }
  const symbols = project.symbols ?? [];
  const problem = symbolProblem(symbols, addresses, { allowOrphans: !mappingSignals && allowsOrphanSymbols(kind) });
  if (problem) throw new Error(problem.message);
  const draft = { addresses, program, symbols };
  if (graphical) {
    const { api, view, label } = graphEditors[kind];
    if (!view) throw new Error(`${label}-Editor für den Import nicht verfügbar.`);
    draft.graph = api.normalize(project.graph);
    if (kind === "KOP") checkKOPReferences(draft, mappingSignals);
  }
  return draft;
}

// Verbindungen statt logischer Abhängigkeiten: eine Leitung kann auch
// zu einem durch andere Signale gesperrten Ausgang führen. Je IN jeden
// Block höchstens einmal verfolgen, auch bei erneut vereinten Zweigen.
function fupConnections({nodes, wires}) {
  const edges = new Map(nodes.map(n => [n.id, []]));
  const outputs = new Set(nodes.filter(n => n.type === "OUT").map(n => n.id));
  for (const wire of wires) edges.get(wire.from).push(wire);
  return (type, id) => {
    if (type === "OUT") return `OUT #${id} ← #${wires.find(w => w.to === id).from}`;
    const pins = edges.get(id).map(w => `#${w.to} · Pin ${w.pin}`);
    const seen = new Set([id]);
    for (const block of seen) {
      for (const wire of edges.get(block)) seen.add(wire.to);
    }
    const ends = [...outputs].filter(block => seen.has(block)).map(block => "#" + block);
    return `IN #${id} → ${pins.join(", ")} · bis OUT ${ends.join(", ")}`;
  };
}

// Nur die ausdrücklich gewählte Datei auflösen, weder den Editor noch das
// laufende Projekt lesen oder verändern. Auch direkte Operanden brauchen
// für die Kanaldatei ein eindeutiges Symbol.
function graphChannels(text, language) {
  if (typeof text !== "string" || text.length > maxProjectBytes || new Blob([text]).size > maxProjectBytes)
    throw new Error(projectTooLargeMessage);
  const used = new Set();
  const draft = parseProjectFile(text, used);
  const editor = graphEditors[language];
  if (draft.graph?.language !== language) throw new Error(`${language}-Projekt Version ${editor.version} erforderlich.`);
  const connections = new Map();
  function record(signal, path) {
    used.add(signal);
    const previous = connections.get(signal);
    connections.set(signal, previous ? previous + "; " + path : path);
  }
  if (language === "SFC") {
    // Die Originalbytes sind bereits begrenzt. Keine Größenprüfung anhand
    // der neu eingerückten Projektdatei und keine Übernahme in den Editor.
    if (!editor.api?.problem) throw new Error("SFC-Prüfung nicht verfügbar.");
    const problem = editor.api.problem(draft.graph, draft.addresses, draft.symbols, (signal, item) => {
      record(signal, "from" in item
        ? `Übergang #${item.from} → #${item.to} bei ${item.negated ? 0 : 1}`
        : `Aktion #${item.id} · ${item.name}`);
    });
    if (problem) throw new Error(problem.message);
  } else if (language === "FUP") {
    // Der normale Editor darf unfertige Entwürfe laden. Die Kanaldatei
    // dagegen benötigt einen ausführbaren Plan, nicht nur gültige JSON-Struktur.
    const describe = fupConnections(draft.graph);
    const problem = fupDraftProblem(draft, (signal, type, id) => record(signal, describe(type, id)));
    if (problem) throw new Error(problem.message);
  }
  const byChannel = new Map(draft.symbols.map(s => [`S${s.address}.${s.port}${s.bit}`, s]));
  const selected = Array.from(used, name => {
    if (!byChannel.has(name)) throw new Error(`Für ${name} fehlt ein Symbol. Im ${editor.label} ergänzen.`);
    return byChannel.get(name);
  });
  selected.sort((a, b) => a.port === b.port ? a.address - b.address || a.bit - b.bit : a.port === "I" ? -1 : 1);
  const inputs = selected.filter(s => s.port === "I").map(s => s.name);
  if (language === "KOP" && inputs.length > 12)
    throw new Error("KOP-Vergleich: höchstens 12 verschiedene benutzte Eingänge.");
  return language === "KOP" ? {symbols: selected, inputs} : {symbols: selected, inputs, connections};
}

window.SentinelKopSource = Object.freeze({read: text => graphChannels(text, "KOP")});
window.SentinelFupSource = Object.freeze({read: text => graphChannels(text, "FUP")});
window.SentinelSfcSource = Object.freeze({read: text => graphChannels(text, "SFC")});

async function readProjectFile(file) {
  if (file.size > maxProjectBytes) throw new Error(projectTooLargeMessage);
  if (typeof file.arrayBuffer === "function" && typeof TextDecoder === "function") {
    const bytes = await file.arrayBuffer();
    if (bytes.byteLength > maxProjectBytes) throw new Error(projectTooLargeMessage);
    try {
      return new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(bytes);
    } catch {
      throw new Error("Projektdatei enthält kein gültiges UTF-8.");
    }
  }
  const text = await file.text(); // Legacy local file mocks expose only text().
  if (new Blob([text]).size > maxProjectBytes) throw new Error(projectTooLargeMessage);
  return text;
}

byId("import").addEventListener("click", () => {
  if (!byId("import").disabled) projectFile.click();
});
projectFile.addEventListener("change", async () => {
  const file = projectFile.files[0];
  projectFile.value = "";
  if (!file || importing || !state) return;
  importing = true;
  invalidateSimulatorConfirmation();
  bench?.invalidateDraft();
  updateControls();
  try {
    const project = parseProjectFile(await readProjectFile(file));
    const draft = readDraft();
    const kind = projectKind(project);
    if ((usesGraph() || kind !== "ST") && graphLocked()) {
      const language = [kind, projectKind(draft), projectKind(state)].find((entry) => entry !== "ST");
      throw new Error(`${language}-Projekte können nur in STOP importiert oder ersetzt werden.`);
    }
    let prompt = switchPrompt(draft, kind) ?? (dirty(draft) ? "Ungespeicherten Entwurf durch die importierte Datei ersetzen?" : null);
    if (!prompt && kind !== "ST" && projectKind(draft) === "ST"
        && draft.symbols.some((symbol) => !project.symbols.some((imported) => sameSymbol(symbol, imported)))) {
      prompt = `Nicht übernommene ST-Symbole verwerfen und ${kind}-Projekt importieren?`;
    }
    if (!confirmDraftReplacement(prompt)) return;
    showDraft(project);
    const problem = allowsOrphanSymbols(kind) && symbolProblem(project.symbols, project.addresses);
    const incomplete = problem || (kind === "SFC" && graphDraftProblem(project));
    setText(byId("feedback"), incomplete ? `Nur als Entwurf importiert. Vor dem Speichern korrigieren: ${incomplete.message}`
      : "Nur als Entwurf importiert. Zum Übernehmen in STOP speichern.");
  } catch (error) {
    setText(byId("feedback"), "Import fehlgeschlagen: " + errorText(error));
  } finally {
    importing = false;
    updateControls();
  }
});

// Für den Zielvergleich ausschließlich die Identität derselben Meldung
// freigeben. Kein zweiter GET, keine Prozesswörter, kein eigener Zeitgeber.
const runnerReportListeners = new Set();

window.SentinelRunnerReport = Object.freeze({
  getTarget() {
    const sample = lastHardwareReport;
    if (hardwareExpiry === null || !sample?.target || sample.invalid || !simulatorPageVisible()
        || !hardwareRemaining(sample)) return null;
    return sample.target;
  },
  subscribe(listener) {
    if (typeof listener !== "function") throw new TypeError("Ein Listener muss eine Funktion sein.");
    runnerReportListeners.add(listener);
    return () => runnerReportListeners.delete(listener);
  },
});

function notifyRunnerReport() {
  for (const listener of runnerReportListeners) {
    try { listener(); } catch { /* Die passive Diagnose bleibt unabhängig vom Editor. */ }
  }
}

function hardwareRemaining(sample) {
  const ms = Math.min(sample.deadline - performance.now(), sample.wallDeadline - Date.now());
  return ms > 0 && ms <= hardwareLifetime ? ms : 0;
}

function clearHardware(message = "Keine aktuelle Busmeldung.") {
  // Nach einer Lücke auch die letzte Zielidentität nicht wiederbeleben.
  if (lastHardwareReport) lastHardwareReport.invalid = true;
  if (hardwareExpiry !== null) clearTimeout(hardwareExpiry);
  hardwareExpiry = null;
  setText(byId("hardware-status"), "DP-Status nicht bestätigt.");
  setText(byId("hardware-message"), message);
  for (const id of ["hardware-timestamp", "hardware-summary", "hardware-stations"]) setText(byId(id), "");
  showHardwareTiming(null);
  byId("hardware-details").hidden = true;
  notifyRunnerReport();
}

function invalidateHardware() {
  hardwareReading = null;
  clearHardware();
}

function hardwareRows(stations) {
  const seen = new Set();
  const word = (value) => Number.isInteger(value) && value >= 0 && value <= 65535;
  return stations.map(({ address, inputs, outputs, online }) => {
    if (!Number.isInteger(address) || address < 0 || address > 125 || address === 2 || seen.has(address)
        || !word(inputs) || !word(outputs) || typeof online !== "boolean") {
      throw new Error("Ungültige Stationsmeldung.");
    }
    seen.add(address);
    return `S${address} · ${online ? "Antwort gemeldet" : "nicht online gemeldet"} · IW ${inputs} · Soll-QW ${outputs}`;
  });
}

function hardwareTiming(data) {
  if (!Object.hasOwn(data, "scan_timing")) return null; // Meldung vor Einführung der Statistik
  const row = data.scan_timing;
  if (!exactFields(row, "scans", "min_ns", "max_ns", "span_ns")) {
    throw new Error("Ungültige Scanstatistik.");
  }
  const { scans, min_ns: low, max_ns: high, span_ns: span } = row;
  const within = (value, limit) => Number.isSafeInteger(value) && value >= 0 && value <= limit;
  if (!data.stations.length || !within(scans, 60000) || (data.active && !scans)
      || !within(span, 60000000000) || (scans < 2
        ? low !== null || high !== null || span !== 0
        : !within(high, 600000000) || !within(low, high) || low < 999999
          || span < (scans - 2) * low + high || span > (scans - 2) * high + low)) {
    throw new Error("Widersprüchliche Scanstatistik.");
  }
  return [scans, low, high, span];
}

function showHardwareTiming(timing) {
  const [scans, low, high, span] = timing || [];
  const available = scans >= 2;
  const ms = (ns) => (Math.round(ns) / 1e6).toFixed(6).replace(/(\.\d{3})000$/, "$1").replace(".", ",") + " ms";
  setText(byId("hardware-count"), !timing ? "" : available
    ? `${scans} Scans · ${scans - 1} ${scans === 2 ? "Abstand" : "Abstände"}`
    : (scans ? "1 Scan" : "0 Scans") + " · Noch kein Startabstand.");
  setText(byId("hardware-min"), available ? ms(low) : "");
  setText(byId("hardware-mean"), available ? ms(span / (scans - 1)) : "");
  setText(byId("hardware-max"), available ? ms(high) : "");
  byId("hardware-long").hidden = !available || high < 300000000;
  byId("hardware-intervals").hidden = !available;
  byId("hardware-timing").hidden = !timing;
}

function recheckHardware() {
  // Ein verzögerter Timer darf die Anzeige beim nächsten UI-Takt nicht verlängern.
  if (hardwareExpiry !== null) expireHardware(lastHardwareReport, false);
}

function expireHardware(sample, schedule = true) {
  if (lastHardwareReport !== sample) return;
  const remaining = hardwareRemaining(sample);
  if (!remaining) {
    sample.invalid = true;
    clearHardware();
    return;
  }
  if (schedule) hardwareExpiry = setTimeout(() => expireHardware(sample), Math.ceil(remaining));
}

async function pollHardware() {
  recheckHardware();
  if (hardwareReading || !simulatorPageVisible()) return;
  const read = { start: performance.now(), wall: Date.now() };
  hardwareReading = read;
  try {
    const data = await requestJSON("hardware");
    if (hardwareReading !== read || !simulatorPageVisible()) return;
    if (typeof data?.active !== "boolean" || !Array.isArray(data.stations)
        || data.stations.length > 125 || typeof data.message !== "string") {
      throw new Error("Ungültige Diagnoseantwort");
    }
    if (data.timestamp === null && !data.active && !data.stations.length) return clearHardware(data.message);
    const { timestamp, age_ms: age } = data;
    if (!Number.isFinite(timestamp) || !Number.isInteger(age) || age < 0 || age >= hardwareLifetime
        || performance.now() < read.start || Date.now() < read.wall) return clearHardware();
    const rows = hardwareRows(data.stations);
    const timing = hardwareTiming(data);
    let target = null;
    if (Object.hasOwn(data, "target_sha256")) {
      const digest = data.target_sha256;
      if (!rows.length || typeof digest !== "string" || digest.length !== 64 || /[^0-9a-f]/.test(digest)) {
        throw new Error("Ungültige Zielprüfsumme.");
      }
      target = Object.freeze({ digest, timestamp, addresses: Object.freeze(data.stations.map(row => row.address)) });
    }
    const sample = {
      timestamp, target, content: JSON.stringify([data.active, data.message, rows, timing, target?.digest]),
      deadline: read.start + hardwareLifetime - age, wallDeadline: read.wall + hardwareLifetime - age,
    };
    const prior = lastHardwareReport;
    if (prior && timestamp <= prior.timestamp) {
      if (timestamp < prior.timestamp || prior.invalid || sample.content !== prior.content) {
        prior.invalid = true;
        return clearHardware("Ältere oder widersprüchliche Busmeldung.");
      }
      sample.deadline = Math.min(sample.deadline, prior.deadline);
      sample.wallDeadline = Math.min(sample.wallDeadline, prior.wallDeadline);
    }
    if (hardwareExpiry !== null) clearTimeout(hardwareExpiry);
    lastHardwareReport = sample;
    expireHardware(sample);
    if (sample.invalid) return;
    setText(byId("hardware-status"), data.active
      ? "DP-Runner meldet: Sollausgänge freigegeben."
      : "DP-Runner meldet: keine Sollausgänge freigegeben.");
    setText(byId("hardware-message"), data.message);
    setText(byId("hardware-timestamp"), "Meldung (UTC): " + new Date(timestamp * 1000).toISOString());
    setText(byId("hardware-summary"), "Diagnosedaten · Stationen: " + rows.length);
    setText(byId("hardware-stations"), rows.join("\n") || "Keine Stationen gemeldet.");
    showHardwareTiming(timing);
    byId("hardware-details").hidden = false;
    notifyRunnerReport();
    expireHardware(sample, false);
  } catch {
    if (hardwareReading === read) clearHardware("Hardwarediagnose nicht verfügbar.");
  } finally {
    if (hardwareReading === read) hardwareReading = null;
  }
}

function mountTrace() {
  const root = byId("trace-panel");
  if (!root || typeof window.SentinelTrace?.mount !== "function") return null;
  try {
    return window.SentinelTrace.mount(root);
  } catch {
    console.error("Signalaufzeichnung konnte nicht initialisiert werden.");
    return null;
  }
}

function mountEvents() {
  const root = byId("events-panel");
  if (!root || typeof window.SentinelEvents?.mount !== "function") return null;
  try {
    return window.SentinelEvents.mount(root);
  } catch {
    console.error("Fehlerhistorie konnte nicht initialisiert werden.");
    return null;
  }
}

function mountAlarms() {
  const root = byId("alarm-root");
  try {
    if (!root || typeof window.SentinelAlarms?.mount !== "function") return null;
    return window.SentinelAlarms.mount(root, window);
  } catch {
    console.error("Alarmanzeige konnte nicht initialisiert werden.");
    return null;
  }
}

const bench = byId("bench-transfer") ? mountBenchTransfer() : null;
const library = byId("library") ? mountLibrary() : null;
const trace = mountTrace();
const eventsView = mountEvents();
const alarmsView = mountAlarms();
const stOnly = new Set(document.querySelectorAll?.(".st-only") ?? []);
const legacySTHooks = stOnly.size === 0;
// An older host may lack the class hooks. Keep the shared diagnosis visible.
if (legacySTHooks) {
  for (const node of [document.querySelector?.(".sheet-title"), editor.closest?.(".st-editor") ?? editor,
    document.querySelector?.(".st-help"), byId("library"), byId("bench-transfer"), byId("logic-builder"), byId("io-map")]) {
    if (node) stOnly.add(node);
  }
}
for (const [language, graphEditor] of graphKinds) {
  const { panel, root, api, label } = graphEditor;
  if (!panel || !root || typeof api?.mount !== "function" || typeof api.normalize !== "function") continue;
  graphEditor.view = api.mount(root, (nextGraph) => {
    if (!canEditGraph(language)) return;
    try {
      const graph = api.normalize(nextGraph);
      if (sameGraph(draftGraph, graph)) return;
      draftGraph = graph;
    } catch (error) {
      setText(byId("feedback"), `${label}änderung nicht übernommen: ${errorText(error)}`);
      return;
    }
    updateControls();
  }, (unconfirmed) => {
    if (draftGraph?.language !== language || operandDirty === unconfirmed) return;
    operandDirty = unconfirmed;
    invalidateSimulatorConfirmation();
    // sync() may be accepting an applied operand right now. Update host controls
    // and neutralize any invalidated observation without synchronizing again.
    updateControls({ syncGraphs: false });
  });
}
window.addEventListener("pagehide", () => {
  invalidateHardware();
  simulatorPageActive = false;
  invalidateStationMonitor(true);
  syncEvents(false);
  syncTrace(false);
  invalidateSimulatorPage();
});
window.addEventListener("pageshow", () => {
  const wasActive = simulatorPageActive;
  simulatorPageActive = true;
  if (!wasActive) {
    // Auch ein während der Abwesenheit begonnener GET ist zu alt.
    historyReadCutoff = simulatorReadCount;
    invalidateAlarmConfirmation();
  }
  showScanObservation();
});
window.addEventListener("offline", () => {
  invalidateHardware();
  invalidateStationMonitor(true);
  // A later GET can still reach the local simulator regardless of browser online status.
  simulatorOfflineEpoch++;
  historyReadCutoff = simulatorReadCount;
  alarmOnline = false;
  invalidateAlarmConfirmation();
  clearSimulatorConfirmation();
  syncEvents(false);
  syncTrace(false);
  clearScanConfirmation();
  clearSFCStatusView();
  showScanObservation();
  notifySimulatorSnapshot();
});
document.addEventListener("visibilitychange", () => {
  if (document.hidden) {
    invalidateHardware();
    invalidateStationMonitor(true);
    invalidateSimulatorPage();
  } else {
    invalidateAlarmConfirmation();
    showScanObservation();
  }
});
updateControls();
poll();
setInterval(poll, 750);
pollHardware();
// Rechtzeitig vor Ablauf nachfragen; die Frist der bisherigen Meldung bleibt unverändert.
setInterval(pollHardware, 1000);
