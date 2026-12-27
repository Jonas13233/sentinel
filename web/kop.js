"use strict";

// Stand-alone editor for the structured simulator format. The host owns the draft,
// validation, persistence and all runtime operations.
(() => {
  const LIMIT = { rungs: 16, sections: 16, branches: 8, perBranch: 8, perRung: 64 };
  const identifier = /^[A-Za-z_][A-Za-z0-9_]{0,63}(?![\s\S])/;
  const channel = /^[Ss]([0-9]|[1-9][0-9]|1[01][0-9]|12[0-5])\.([IiQq])([0-9]|1[0-5])(?![\s\S])/;
  // The shared simulator symbol table also reserves ST keywords and station names.
  const reserved = new Set(`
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
  const types = ["Schließer", "Öffner"];
  const glyphs = {
    normal: "M0 12h16 M16 4v16 M32 4v16 M32 12h16",
    negated: "M0 12h16 M16 4v16 M32 4v16 M32 12h16 M13 22L35 2",
    coil: "M0 12h14 M21 4c-9 4-9 12 0 16 M27 4c9 4 9 12 0 16 M34 12h14",
  };
  let mounts = 0;

  const keyOf = (path) => path.join(".");
  const place = ([r, s, b, c]) => [
    `Netzwerk ${r + 1}`, s === undefined ? null : `Abschnitt ${s + 1}`,
    b === undefined ? null : `Zweig ${b + 1}`, c === undefined ? null : `Kontakt ${c + 1}`,
  ].filter(Boolean).join(", ");
  const invalid = (where, message) => { throw new Error(`${where}: ${message}`); };
  const signalName = (address, port, bit) => `S${address}.${port}${bit}`;
  const countContacts = (rung) => rung.sections.reduce((total, section) =>
    section.branches.reduce((count, branch) => count + branch.length, total), 0);

  function fields(value, names, where) {
    if (!value || Object.prototype.toString.call(value) !== "[object Object]"
        || Reflect.ownKeys(value).length !== names.length || !names.every((name) => Object.hasOwn(value, name))) {
      invalid(where, `Genau diese Felder sind erforderlich: ${names.join(", ")}.`);
    }
  }

  function list(value, limit, where, label) {
    if (!Array.isArray(value) || value.length < 1 || value.length > limit
        || Reflect.ownKeys(value).length !== value.length + 1) {
      invalid(where, `${label}: Eine vollständige Liste mit 1 bis ${limit} Einträgen ist erforderlich.`);
    }
    const copy = [];
    for (let i = 0; i < value.length; i++) {
      if (!Object.hasOwn(value, i)) invalid(where, `${label}: Eintrag ${i + 1} fehlt.`);
      copy.push(value[i]);
    }
    return copy;
  }

  function operandProblem(value, port) {
    if (typeof value !== "string" || value.length > 64) return "Operand muss Text mit höchstens 64 Zeichen sein.";
    const match = channel.exec(value);
    if (match) {
      if (match[2].toUpperCase() !== port) return port === "I" ? "Ein Eingang ist erforderlich." : "Ein Ausgang ist erforderlich.";
    } else if (!identifier.test(value)) {
      return `ASCII-Symbolname oder ${port === "I" ? "Eingangsadresse (z. B. S5.I0)" : "Ausgangsadresse (z. B. S5.Q0)"} ohne führende Nullen erforderlich.`;
    }
    return null;
  }

  function normalize(graph) {
    fields(graph, ["language", "rungs"], "Kontaktplan");
    if (graph.language !== "KOP") invalid("Kontaktplan", 'Sprache muss "KOP" sein.');
    return { language: "KOP", rungs: list(graph.rungs, LIMIT.rungs, "Kontaktplan", "Netzwerke").map((rung, r) => {
      const at = place([r]);
      fields(rung, ["coil", "sections"], at);
      const coilProblem = operandProblem(rung.coil, "Q");
      if (coilProblem) invalid(`${at}, Endspule`, coilProblem);
      let count = 0;
      const sections = list(rung.sections, LIMIT.sections, at, "Abschnitte").map((section, s) => {
        const at = place([r, s]);
        fields(section, ["branches"], at);
        const branches = list(section.branches, LIMIT.branches, at, "Zweige").map((branch, b) =>
          list(branch, LIMIT.perBranch, place([r, s, b]), "Kontakte").map((contact, c) => {
            const at = place([r, s, b, c]);
            if (++count > LIMIT.perRung) invalid(at, `Höchstens ${LIMIT.perRung} Kontakte je Netzwerk.`);
            fields(contact, ["operand", "negated"], at);
            const problem = operandProblem(contact.operand, "I");
            if (problem) invalid(at, problem);
            if (typeof contact.negated !== "boolean") invalid(at, "Kontaktart (negated) muss true oder false sein.");
            return { operand: contact.operand, negated: contact.negated };
          }));
        return { branches };
      });
      return { coil: rung.coil, sections };
    }) };
  }

  function configured(addresses) {
    if (!Array.isArray(addresses) || addresses.length < 1 || addresses.length > 125) return [];
    const seen = new Set();
    for (const address of addresses) {
      if (!Number.isInteger(address) || address < 0 || address > 125 || address === 2 || seen.has(address)) return [];
      seen.add(address);
    }
    return [...seen];
  }

  const contactAt = (address, negated) => ({ operand: signalName(address, "I", 0), negated });
  const sectionAt = (contact) => ({ branches: [[contact]] });
  const rungAt = (address, coil) => ({ coil, sections: [sectionAt(contactAt(address, false))] });

  function create(addresses) {
    const [address] = configured(addresses);
    if (address === undefined) invalid("Kontaktplan", "Eine gültige Stationsliste ist erforderlich.");
    return { language: "KOP", rungs: [rungAt(address, signalName(address, "Q", 0))] };
  }

  // Resolve only for display and suggestions. The original operands always stay in the graph.
  function referenceIndex(addresses, symbols) {
    const stations = new Set(addresses);
    const byName = new Map();
    const byChannel = new Map();
    for (const symbol of symbols) {
      if (typeof symbol.name !== "string" || !identifier.test(symbol.name)) continue;
      const name = symbol.name.toUpperCase();
      const { address, port, bit } = symbol;
      const validChannel = Number.isInteger(address) && address >= 0 && address <= 125
        && (port === "I" || port === "Q") && Number.isInteger(bit) && bit >= 0 && bit <= 15;
      const signal = validChannel ? signalName(address, port, bit) : null;
      byName.set(name, byName.has(name) ? null : { ...symbol, signal });
      if (signal) byChannel.set(signal, (byChannel.get(signal) ?? 0) + 1);
    }
    function resolve(operand, port) {
      const name = operand.toUpperCase();
      const direct = channel.exec(name);
      if (direct) {
        const address = Number(direct[1]);
        return stations.has(address) ? { address, signal: name } : { problem: `Station ${address} ist nicht konfiguriert.` };
      }
      if (reserved.has(name) || /^S[0-9]+$/.test(name)) return { problem: "Der Symbolname ist reserviert." };
      if (!byName.has(name)) return { problem: "Symbol fehlt in der Symboltabelle." };
      const symbol = byName.get(name);
      if (!symbol) return { problem: "Der Symbolname ist nicht eindeutig." };
      if (!symbol.signal) return { problem: "Dem Symbol fehlt eine gültige Kanaladresse." };
      if (!stations.has(symbol.address)) return { problem: `Station ${symbol.address} des Symbols ist nicht konfiguriert.` };
      if (symbol.port !== port) return { problem: port === "I" ? "Das Symbol bezeichnet keinen Eingang." : "Das Symbol bezeichnet keinen Ausgang." };
      if (byChannel.get(symbol.signal) > 1) return { problem: "Die Kanaladresse des Symbols ist mehrfach zugeordnet." };
      return { address: symbol.address, signal: symbol.signal };
    }
    return { resolve, names: [...byName.values()].filter(Boolean).map(({ name }) => name) };
  }

  function at(graph, [r, s, b, c]) {
    const rung = graph?.rungs[r];
    return s === undefined ? rung?.coil : rung?.sections[s]?.branches[b]?.[c];
  }

  const boolText = (bit) => bit ? "TRUE" : "FALSE";

  // The host confirms freshness and program identity. Copy the nested data
  // against the displayed graph; the renderer never executes the contacts.
  function copyObservation(sample, graph) {
    if (!graph || sample?.language !== "KOP" || !Number.isSafeInteger(sample.scan_seq) || sample.scan_seq < 1
        || !Number.isSafeInteger(sample.age_ms) || sample.age_ms < 0) return null;
    function aligned(items, source, copy) {
      if (!Array.isArray(items) || items.length !== source.length) throw new Error();
      return source.map((_, i) => copy(items[i], source[i]));
    }
    function bit(value) {
      if (typeof value !== "boolean") throw new Error();
      return value;
    }
    return { scan: sample.scan_seq, rungs: aligned(sample.rungs, graph.rungs, (rung, plan) => ({
      coil: bit(rung.coil), sections: aligned(rung.sections, plan.sections, (section, structure) => ({
        flow: bit(section.flow), branches: aligned(section.branches, structure.branches, (branch, contacts) =>
          aligned(branch, contacts, (contact) => ({ value: bit(contact.value), flow: bit(contact.flow) }))),
      })),
    })) };
  }

  function mount(root, onChange, onDraftChange = () => {}) {
    const doc = root.ownerDocument;
    const prefix = `sentinel-kop-${++mounts}`;
    const el = (tag, className, text) => {
      const node = doc.createElement(tag);
      if (className) node.className = className;
      if (text !== undefined) node.textContent = text;
      return node;
    };
    let view = null;
    let selection = [0, 0, 0, 0];
    let palette = false;
    let moving = null;
    let drag = null;
    let dropMark = null;
    let pending = null;
    let focusNodes = new Map();
    let status;
    let notice = "";
    let noticeError = false;
    let operandDraft = null;
    let reportedDirty = false;
    let deferred = null;
    const dropSites = new Map();
    const flowStatus = el("p", "scan-flow-status");
    let mode = null, observation = null, flowTargets = [];

    function bindFlow(node, read, { incoming, badge, describe, decoration = false } = {}) {
      const label = describe && node.getAttribute("aria-label");
      const title = badge && node.title;
      flowTargets.push((sample) => {
        function setBit(key, value) {
          if (value === undefined) {
            if (node.dataset[key] !== undefined) delete node.dataset[key];
          } else if (node.dataset[key] !== String(value)) node.dataset[key] = String(value);
        }
        setBit("flow", sample ? read(sample) : undefined);
        if (incoming) setBit("flowIn", sample ? incoming(sample) : undefined);
        if (decoration && node.hidden === Boolean(sample)) node.hidden = !sample;
        if (badge) {
          const text = sample ? boolText(badge.read(sample)) : "";
          if (badge.node.textContent !== text) badge.node.textContent = text;
          if (badge.node.hidden === Boolean(sample)) badge.node.hidden = !sample;
        }
        if (describe) {
          const suffix = sample ? ` · ${describe(sample)}` : "";
          if (node.getAttribute("aria-label") !== label + suffix) node.setAttribute("aria-label", label + suffix);
          if (badge && node.title !== title + suffix) node.title = title + suffix;
        }
      });
    }

    function paintObservation() {
      if (!view) return;
      // A local redraw can run after expiry but before the host's timer.
      if (observation?.fresh && !observation.fresh()) observation = null;
      const shown = !deferred && !operandDraft ? observation : null;
      const text = shown ? `Online-Stromfluss · Scan #${shown.scan} · Blau/dick: gespeist · Grau/dünn: kein Durchgang · Kontaktwert: TRUE/FALSE vor Negation`
        : mode === "RUN" ? "Kein aktueller Stromfluss" : "";
      if (flowStatus.textContent !== text) flowStatus.textContent = text;
      flowStatus.hidden = !text;
      if (!view.graph) {
        if (text && !flowStatus.parentNode) root.append(flowStatus);
        else if (!text) flowStatus.remove();
      }
      const rung = shown?.rungs[selection[0]];
      for (const paint of flowTargets) paint(rung);
    }

    function observe(sample, nextMode, fresh) {
      mode = nextMode;
      observation = null;
      if (mode === "RUN" && !deferred && !operandDraft) {
        try {
          observation = copyObservation(sample, view?.graph);
          if (observation) observation.fresh = fresh;
        } catch { /* A bad sample must not interfere with the editor. */ }
      }
      paintObservation();
    }

    function markFocus(node, key) {
      node.dataset.kopFocus = key;
      focusNodes.set(key, node);
      return node;
    }

    function button(text, key, handler, disabled = false, className) {
      const node = markFocus(el("button", className, text), key);
      node.type = "button";
      node.disabled = disabled;
      node.addEventListener("click", handler);
      return node;
    }

    function announce(text, error = false) {
      notice = text;
      noticeError = error;
      if (status) {
        if (status.textContent !== text) status.textContent = text;
        status.dataset.error = String(error);
      }
    }

    const canEdit = () => view?.editable === true && deferred === null;

    function draftMessage() {
      if (deferred) return deferred.editable
        ? "Der Kontaktplan hat sich geändert. Die Eingabe gehört zum bisherigen Plan. Mit „Eingabe verwerfen“ zum aktuellen Plan wechseln."
        : "Der Kontaktplan hat sich geändert. Die Eingabe bleibt beim bisherigen Plan erhalten.";
      return canEdit()
        ? "Operand noch nicht übernommen. Bitte „Operand übernehmen“ oder „Eingabe verwerfen“ wählen."
        : "Der Kontaktplan ist momentan schreibgeschützt. Die nicht übernommene Eingabe bleibt erhalten.";
    }

    function reportDraft() {
      const dirty = operandDraft !== null;
      if (dirty === reportedDirty) return;
      reportedDirty = dirty;
      onDraftChange(dirty);
    }

    function blockDraft() {
      if (!operandDraft) return false;
      announce(draftMessage(), true);
      return true;
    }

    function discardOperand() {
      if (!operandDraft) return;
      operandDraft = null;
      pending = null;
      announce("");
      // Install a held update before notifying the host, whose callback may sync again.
      if (deferred) updateView(deferred);
      else {
        render();
        reportDraft();
      }
    }

    function select(path, focus = null) {
      if (keyOf(path) === keyOf(selection)) {
        if (focus) focusNodes.get(focus)?.focus();
        return true;
      }
      if (blockDraft()) return false;
      const changeRung = path[0] !== selection[0];
      selection = path;
      announce("");
      render({ focus, resetScroll: changeRung });
      return true;
    }

    function change(mutate, next = selection, focus = null, applying = null) {
      if (!canEdit() || !view.graph || (!applying && blockDraft())) return;
      try {
        const draft = normalize(view.graph);
        mutate(draft);
        const proposal = normalize(draft);
        const signature = JSON.stringify(proposal);
        if (signature === view.signature) {
          if (moving) {
            moving = null;
            render({ focus });
            announce("Die Kontaktfolge bleibt unverändert.");
          } else {
            announce("");
          }
          return;
        }
        pending = { signature, next, focus, applying };
        onChange(proposal);
      } catch (error) {
        pending = null;
        announce(error.message, true);
      }
    }

    function newRung() {
      change((draft) => {
        if (draft.rungs.length >= LIMIT.rungs) invalid("Kontaktplan", "Netzwerkgrenze erreicht.");
        const [address] = view.addresses;
        if (address === undefined) invalid("Kontaktplan", "Zuerst eine gültige Station konfigurieren.");
        for (const station of view.addresses) {
          for (let bit = 0; bit < 16; bit++) {
            const coil = signalName(station, "Q", bit);
            if (view.coils.has(coil)) continue;
            draft.rungs.push(rungAt(address, coil));
            return;
          }
        }
        invalid("Kontaktplan", "Kein freier Spulenausgang an den konfigurierten Stationen.");
      }, [view.graph.rungs.length, 0, 0, 0], "network");
    }

    function movePlan(source, target) {
      const [r, s, b, index] = target;
      const rung = view.graph.rungs[r];
      const branch = rung.sections[s].branches[b];
      if (source.kind === "new") {
        if (!view.addresses.length) return { problem: "Zuerst eine gültige Station konfigurieren." };
        if (branch.length >= LIMIT.perBranch) return { problem: `Höchstens ${LIMIT.perBranch} Kontakte je Zweig.` };
        if (countContacts(rung) >= LIMIT.perRung) return { problem: `Höchstens ${LIMIT.perRung} Kontakte je Netzwerk.` };
        return { index };
      }
      const [sr, ss, sb, sc] = source.path;
      const sameBranch = sr === r && ss === s && sb === b;
      if (sameBranch) {
        const adjusted = sc < index ? index - 1 : index;
        return adjusted === sc ? { problem: "Der Kontakt steht bereits dort." } : { index: adjusted };
      }
      if (view.graph.rungs[sr].sections[ss].branches[sb].length < 2) {
        return { problem: "Der Quellzweig darf nicht leer werden. Fügen Sie dort zuerst einen Kontakt hinzu." };
      }
      if (branch.length >= LIMIT.perBranch) return { problem: `Höchstens ${LIMIT.perBranch} Kontakte je Zweig.` };
      if (r !== sr && countContacts(rung) >= LIMIT.perRung) return { problem: `Höchstens ${LIMIT.perRung} Kontakte je Netzwerk.` };
      return { index };
    }

    function insert(target, source) {
      if (!canEdit() || blockDraft()) return;
      const where = place(target.slice(0, 3));
      const { index, problem } = movePlan(source, target);
      if (problem) return announce(`${where}: ${problem}`, true);
      const [r, s, b] = target;
      const next = [r, s, b, index];
      change((draft) => {
        let contact;
        if (source.kind === "new") contact = contactAt(view.addresses[0], source.negated);
        else {
          const [sr, ss, sb, sc] = source.path;
          [contact] = draft.rungs[sr].sections[ss].branches[sb].splice(sc, 1);
        }
        draft.rungs[r].sections[s].branches[b].splice(index, 0, contact);
      }, next, `part-${keyOf(next)}`);
    }

    function clearDrop() {
      dropMark?.classList.remove("kop-drop-ready");
      dropMark = null;
    }

    function makeDraggable(node, source) {
      node.draggable = canEdit();
      node.addEventListener("dragstart", (event) => {
        if (!canEdit() || blockDraft() || !event.dataTransfer) return event.preventDefault();
        drag = source;
        event.dataTransfer.effectAllowed = source.kind === "new" ? "copy" : "move";
        event.dataTransfer.setData("application/x-sentinel-kop", "contact");
      });
    }

    function dropTarget(event) {
      const node = event.target.closest?.(".kop-add-contact");
      return node && dropSites.has(node) ? node : null;
    }

    root.addEventListener("dragover", (event) => {
      if (!canEdit() || operandDraft || !drag) return;
      const node = dropTarget(event);
      if (node !== dropMark) clearDrop();
      if (!node || movePlan(drag, dropSites.get(node)).problem) return;
      event.preventDefault();
      if (event.dataTransfer) event.dataTransfer.dropEffect = drag.kind === "new" ? "copy" : "move";
      node.classList.add("kop-drop-ready");
      dropMark = node;
    });
    root.addEventListener("dragleave", (event) => {
      if (dropMark && !dropMark.contains(event.relatedTarget)) clearDrop();
    });
    root.addEventListener("dragend", () => { drag = null; clearDrop(); });
    root.addEventListener("drop", (event) => {
      const node = dropTarget(event);
      if (!canEdit() || !drag || !node) return;
      event.preventDefault();
      const source = drag;
      drag = null;
      clearDrop();
      insert(dropSites.get(node), source);
    });

    function glyph(kind) {
      const ns = "http://www.w3.org/2000/svg";
      const svg = doc.createElementNS(ns, "svg");
      svg.setAttribute("viewBox", "0 0 48 24");
      svg.setAttribute("aria-hidden", "true");
      svg.setAttribute("focusable", "false");
      function stroke(d, name) {
        const path = doc.createElementNS(ns, "path");
        path.setAttribute("class", name);
        path.setAttribute("d", d);
        path.setAttribute("fill", "none");
        path.setAttribute("stroke", "currentColor");
        path.setAttribute("stroke-width", "2");
        path.setAttribute("vector-effect", "non-scaling-stroke");
        if (name !== "kop-flow-glyph-base" && name !== "kop-flow-glyph-coil") path.setAttribute("display", "none");
        svg.append(path);
      }
      stroke(glyphs[kind], kind === "coil" ? "kop-flow-glyph-coil" : "kop-flow-glyph-base");
      if (kind !== "coil") {
        stroke("M0 12h16 M16 4v16", "kop-flow-glyph-in");
        stroke(kind === "negated" ? "M32 4v16 M32 12h16 M13 22L35 2" : "M32 4v16 M32 12h16", "kop-flow-glyph-out");
        stroke("M16 12h16", "kop-flow-glyph-bridge");
      }
      return svg;
    }

    function component(path) {
      const coil = path.length === 1;
      const part = at(view.graph, path);
      const negated = !coil && part.negated;
      const operand = coil ? part : part.operand;
      const kind = coil ? "Endspule" : types[Number(negated)];
      const where = place(path);
      const problem = view.problems.get(keyOf(path));
      const node = button(undefined, `part-${keyOf(path)}`, (event) => {
        // Keyboard/assistive activation goes straight to the detail controls.
        select(path, event.detail === 0 ? (canEdit() ? "operand" : "selection-info") : null);
      }, false, "kop-part");
      node.title = `${kind}: ${operand}${problem ? ` · ${problem}` : ""}`;
      node.setAttribute("aria-label", `${where}, ${node.title}`);
      node.setAttribute("aria-pressed", String(keyOf(selection) === keyOf(path)));
      if (problem) node.dataset.invalid = "true";
      node.append(el("span", "kop-operand", operand), glyph(coil ? "coil" : negated ? "negated" : "normal"));
      if (problem) node.append(el("span", "kop-problem-mark", "!"));
      if (!coil && canEdit()) makeDraggable(node, { kind: "move", path });
      const valueBadge = el("span", "scan-flow-value kop-flow-value");
      valueBadge.hidden = true;
      valueBadge.setAttribute("aria-hidden", "true");
      node.append(valueBadge);
      const [, s, b, c] = path;
      const partSample = (sample) => sample.sections[s].branches[b][c];
      const flow = (sample) => coil ? sample.coil : partSample(sample).flow;
      const value = (sample) => coil ? sample.coil : partSample(sample).value;
      bindFlow(node, flow, {
        incoming: (sample) => coil ? sample.coil : branchFeed(sample, s, b, c),
        badge: { node: valueBadge, read: value },
        describe: (sample) => coil ? `Spule ${boolText(value(sample))}`
          : `Eingangswert ${boolText(value(sample))}, Durchgang ${boolText(flow(sample))}`,
      });
      return node;
    }

    function insertButton(path) {
      const normalSource = moving ? { kind: "move", path: moving } : { kind: "new", negated: palette };
      const atPosition = path[3] + 1;
      const action = moving ? "Kontakt verschieben" : `${types[Number(palette)]} einfügen`;
      const node = button(undefined, `insert-${keyOf(path)}`, () => insert(path, normalSource), false, "kop-add-contact");
      const mark = el("span", "kop-add-mark", "+");
      mark.setAttribute("aria-hidden", "true");
      node.append(mark);
      const { problem } = movePlan(normalSource, path);
      node.title = `${action}: Position ${atPosition}${problem ? ` · ${problem}` : ""}`;
      node.setAttribute("aria-label", `${place(path.slice(0, 3))}, ${node.title}`);
      if (problem) node.setAttribute("aria-disabled", "true");
      dropSites.set(node, path);
      return node;
    }

    // A segment takes its value from the preceding probe field, never from
    // the operand or the negation symbol on screen.
    const sectionFeed = (sample, s) => s === 0 || sample.sections[s - 1].flow;
    const branchFeed = (sample, s, b, c) => c === 0 ? sectionFeed(sample, s) : sample.sections[s].branches[b][c - 1].flow;

    function schematic(r, rung) {
      const scroll = markFocus(el("div", "kop-scroll"), "schematic");
      scroll.tabIndex = 0;
      scroll.setAttribute("role", "region");
      scroll.setAttribute("aria-label", `Stromlaufplan, Netzwerk ${r + 1}, bei Bedarf horizontal scrollen`);
      const circuit = el("div", "kop-circuit");
      const rail = (read) => {
        const node = el("div", "kop-rail");
        node.setAttribute("aria-hidden", "true");
        bindFlow(node, read);
        return node;
      };
      function link(row, kind, read) {
        const wire = el("span", `kop-flow-link ${kind}`);
        wire.hidden = true;
        wire.setAttribute("aria-hidden", "true");
        row.append(wire);
        bindFlow(wire, read, { decoration: true });
      }
      circuit.append(rail(() => true));
      rung.sections.forEach(({ branches }, s) => {
        const section = el("div", "kop-section");
        section.setAttribute("role", "group");
        section.setAttribute("aria-label", `Abschnitt ${s + 1}`);
        const feed = (sample) => sectionFeed(sample, s);
        const collected = (sample) => sample.sections[s].flow;
        bindFlow(section, collected, { incoming: feed,
          describe: (sample) => `Speisung ${boolText(feed(sample))}, Sammelpunkt ${boolText(collected(sample))}` });
        branches.forEach((branch, b) => {
          const row = el("div", "kop-branch");
          row.setAttribute("role", "group");
          row.setAttribute("aria-label", `Zweig ${b + 1}`);
          const before = (c) => (sample) => branchFeed(sample, s, b, c);
          const end = before(branch.length);
          bindFlow(row, end, { describe: (sample) => `Durchgang ${boolText(end(sample))}` });
          link(row, "kop-flow-edge kop-flow-feed", feed);
          branch.forEach((_, c) => {
            const arriving = before(c);
            if (c > 0) link(row, "kop-flow-gap", arriving);
            if (canEdit()) {
              const insert = insertButton([r, s, b, c]);
              bindFlow(insert, arriving);
              row.append(insert);
              link(row, "kop-flow-gap", arriving);
            }
            row.append(component([r, s, b, c]));
          });
          if (canEdit()) {
            link(row, "kop-flow-gap", end);
            const insert = insertButton([r, s, b, branch.length]);
            bindFlow(insert, end);
            row.append(insert);
          }
          link(row, "kop-flow-edge kop-flow-return", end);
          section.append(row);
        });
        circuit.append(section);
      });
      const terminal = el("div", "kop-branch kop-terminal");
      const output = (sample) => sample.coil;
      bindFlow(terminal, output);
      link(terminal, "kop-flow-edge", output);
      terminal.append(component([r]));
      link(terminal, "kop-flow-edge", output);
      circuit.append(terminal, rail(output));
      scroll.append(circuit);
      return scroll;
    }

    function inspector(rung) {
      const [r, s, b, c] = selection;
      const coil = s === undefined;
      const part = at(view.graph, selection);
      const operand = coil ? part : part.operand;
      const id = keyOf(selection);
      const panel = el("section", "kop-inspector");
      const title = markFocus(el("h4", null, coil ? `${place(selection)} · Endspule`
        : `${place(selection)} · ${types[Number(part.negated)]}`), "selection-info");
      title.id = `${prefix}-selection`;
      title.tabIndex = -1;
      panel.setAttribute("aria-labelledby", title.id);
      panel.append(title);
      const problem = view.problems.get(id);
      const ref = view.references.resolve(operand, coil ? "Q" : "I");
      const description = el("p", problem ? "kop-error" : "hint", problem
        ? `${operand}: ${problem}` : `Operand: ${operand}${ref.signal.toUpperCase() === operand.toUpperCase() ? "" : ` → ${ref.signal}`}`);
      description.id = `${prefix}-reference`;
      panel.append(description);
      const back = button("Gewähltes Element im Plan", "selection-back", () => {
        focusNodes.get(`part-${keyOf(selection)}`)?.focus();
      });
      const writable = canEdit();
      const discard = () => button("Eingabe verwerfen", "operand-discard", () => {
        discardOperand();
        focusNodes.get("operand")?.focus();
      }, operandDraft === null);
      if (!writable && !operandDraft) {
        panel.append(back);
        return panel;
      }

      const port = coil ? "Q" : "I";
      const picker = el(writable ? "form" : "div", "kop-operand-form");
      const label = el("label", null, writable ? "Operand (Adresse oder Symbol)" : "Nicht übernommener Operand");
      const input = markFocus(el("input"), "operand");
      input.id = `${prefix}-operand`;
      input.type = "text";
      input.value = operandDraft?.value ?? operand;
      input.maxLength = 64;
      input.autocomplete = "off";
      input.spellcheck = false;
      input.setAttribute("aria-describedby", `${description.id} ${prefix}-status`);
      label.htmlFor = input.id;
      picker.append(label, input);
      if (!writable) {
        input.readOnly = true;
        if (deferred?.editable) picker.append(discard());
        panel.append(picker, back);
        return panel;
      }

      const suggestions = el("datalist");
      suggestions.id = `${prefix}-suggestions`;
      input.setAttribute("list", suggestions.id);
      const station = ref.address ?? view.addresses[0];
      const options = station === undefined ? [] : Array.from({ length: 16 }, (_, bit) => signalName(station, port, bit));
      for (const name of view.references.names) {
        if (options.length >= 80) break;
        if (!view.references.resolve(name, port).problem) options.push(name);
      }
      for (const value of options) {
        const option = el("option");
        option.value = value;
        suggestions.append(option);
      }
      const revert = discard();
      const apply = markFocus(el("button", null, "Operand übernehmen"), "operand-apply");
      apply.type = "submit";
      apply.disabled = operandDraft === null;
      picker.append(suggestions, apply, revert);
      function trackInput() {
        const value = input.value;
        if (value === (operandDraft?.value ?? operand)) return;
        pending = null;
        operandDraft = value === operand ? null : { value };
        drag = null;
        clearDrop();
        input.removeAttribute("aria-invalid");
        apply.disabled = revert.disabled = operandDraft === null;
        announce(operandDraft ? draftMessage() : "");
        reportDraft();
      }
      const currentInput = () => canEdit() && focusNodes.get("operand") === input;
      input.addEventListener("input", () => { if (currentInput()) trackInput(); });
      picker.addEventListener("submit", (event) => {
        event.preventDefault();
        if (!currentInput()) return;
        trackInput();
        if (!currentInput() || !operandDraft) return;
        const applying = operandDraft;
        const problem = operandProblem(applying.value, port);
        if (problem) {
          input.setAttribute("aria-invalid", "true");
          input.focus();
          return announce(`${place(selection)}: ${problem}`, true);
        }
        change((draft) => {
          if (coil) draft.rungs[r].coil = applying.value;
          else at(draft, selection).operand = applying.value;
        }, selection, "operand", applying);
      });
      panel.append(picker);
      if (coil) {
        panel.append(back);
        return panel;
      }

      const section = rung.sections[s];
      const branch = section.branches[b];
      const full = countContacts(rung) >= LIMIT.perRung;
      const seedUnavailable = full || !view.addresses.length;
      const tools = el("div", "actions");
      tools.setAttribute("role", "group");
      tools.setAttribute("aria-label", "Kontakt bearbeiten");
      tools.append(
        button(`Zu ${types[Number(!part.negated)]} ändern`, "type", () => change((draft) => {
          at(draft, selection).negated = !part.negated;
        })),
        button("Kontakt verschieben", "move", () => {
          if (!canEdit() || blockDraft()) return;
          moving = [...selection];
          render({ focus: "move-cancel" });
        }, branch.length === 1),
        button("Kontakt löschen", "del-contact", () => change((draft) => {
          draft.rungs[r].sections[s].branches[b].splice(c, 1);
        }, [r, s, b, Math.min(c, branch.length - 2)], "selection"), branch.length === 1),
      );
      const groups = el("div", "actions");
      groups.setAttribute("role", "group");
      groups.setAttribute("aria-label", "Abschnitt und Zweig bearbeiten");
      groups.append(
        button("Abschnitt dahinter hinzufügen", "add-section", () => change((draft) => {
          draft.rungs[r].sections.splice(s + 1, 0, sectionAt(contactAt(view.addresses[0], palette)));
        }, [r, s + 1, 0, 0], "selection"), seedUnavailable || rung.sections.length >= LIMIT.sections),
        button("Abschnitt löschen", "del-section", () => change((draft) => {
          draft.rungs[r].sections.splice(s, 1);
        }, [r, Math.min(s, rung.sections.length - 2), 0, 0], "selection"), rung.sections.length === 1),
        button("Parallelen Zweig hinzufügen", "add-branch", () => change((draft) => {
          draft.rungs[r].sections[s].branches.push([contactAt(view.addresses[0], palette)]);
        }, [r, s, section.branches.length, 0], "selection"), seedUnavailable || section.branches.length >= LIMIT.branches),
        button("Zweig löschen", "del-branch", () => change((draft) => {
          draft.rungs[r].sections[s].branches.splice(b, 1);
        }, [r, s, Math.min(b, section.branches.length - 2), 0], "selection"), section.branches.length === 1),
      );
      panel.append(tools, groups, back);
      return panel;
    }

    function render({ focus, resetScroll = false } = {}) {
      const active = doc.activeElement;
      const activeKey = root.contains(active) ? active.dataset.kopFocus : null;
      const inputSelection = activeKey === "operand" ? [active.selectionStart, active.selectionEnd] : null;
      const oldScroll = resetScroll ? 0 : (focusNodes.get("schematic")?.scrollLeft ?? 0);
      focusNodes = new Map();
      drag = null;
      dropSites.clear();
      clearDrop();
      status = null;
      flowTargets = [];
      if (!view.graph) {
        root.replaceChildren(...(view.error ? [el("p", "kop-error", view.error)] : []));
        paintObservation();
        return;
      }
      const [r] = selection;
      const rung = view.graph.rungs[r];
      const heading = el("div", "actions kop-toolbar");
      const nav = markFocus(el("select"), "network");
      nav.id = `${prefix}-network`;
      const label = el("label", null, "Netzwerk");
      label.htmlFor = nav.id;
      view.graph.rungs.forEach(({ coil }, index) => {
        const option = el("option", null, `${index + 1} · ${coil}${view.issueRungs.has(index) ? " · Bezug prüfen" : ""}`);
        option.value = String(index);
        nav.append(option);
      });
      nav.value = String(r);
      nav.addEventListener("change", () => {
        if (Number(nav.value) !== selection[0] && !select([Number(nav.value), 0, 0, 0])) {
          nav.value = String(selection[0]);
        }
      });
      heading.append(label, nav);
      if (canEdit()) {
        heading.append(
          button("Netzwerk hinzufügen", "add-network", newRung, view.graph.rungs.length >= LIMIT.rungs || !view.addresses.length),
          button("Netzwerk löschen", "del-network", () => change((draft) => {
            draft.rungs.splice(r, 1);
          }, [Math.min(r, view.graph.rungs.length - 2), 0, 0, 0], "network"), view.graph.rungs.length === 1),
        );
      }
      const content = [el("p", "hint", "Reihenschaltung: UND. Parallele Zweige: ODER. Öffner: NICHT. Die rechte Spule schreibt den simulierten Ausgang."), heading];
      if (view.problems.size) content.push(el("p", "kop-error", `Bezüge prüfen: ${view.problems.size} betroffene Elemente, ${view.issueRungs.size} betroffene Netzwerke. Markierte Elemente (!) auswählen.`));
      if (canEdit()) {
        const toolbar = el("div", "actions kop-toolbar");
        toolbar.setAttribute("role", "group");
        toolbar.setAttribute("aria-label", "Kontaktpalette");
        toolbar.append(el("strong", null, "Kontaktpalette"));
        types.forEach((name, index) => {
          const negated = Boolean(index);
          const tile = button(name, `palette-${index}`, () => {
            if (!canEdit() || (palette === negated && !moving) || blockDraft()) return;
            palette = negated;
            moving = null;
            announce("");
            render();
          });
          tile.setAttribute("aria-pressed", String(!moving && negated === palette));
          makeDraggable(tile, { kind: "new", negated });
          toolbar.append(tile);
        });
        if (moving) toolbar.append(button("Verschieben abbrechen", "move-cancel", () => {
          moving = null;
          render({ focus: "palette-" + Number(palette) });
        }));
        content.push(toolbar, el("p", "hint", moving
          ? `${place(moving)} verschieben: „+“ am Ziel wählen. Der Quellzweig darf nicht leer werden.`
          : "Kontakt aus der Palette auf „+“ ziehen oder erst die Kontaktart, dann „+“ wählen. Vorhandene Kontakte ziehen oder im Detailbereich „Kontakt verschieben“ wählen. Der Plan lässt sich seitlich scrollen."));
      } else {
        content.push(el("p", "hint", deferred
          ? "Bisheriger Kontaktplan · nur Anzeige, solange die nicht übernommene Eingabe vorliegt."
          : "Nur Anzeige: Der Kontaktplan kann derzeit nicht bearbeitet werden."));
      }
      status = el("p", "kop-status");
      status.id = `${prefix}-status`;
      status.setAttribute("role", "status");
      status.setAttribute("aria-atomic", "true");
      const scroll = schematic(r, rung);
      root.replaceChildren(...content, flowStatus, scroll, inspector(rung), status);
      paintObservation();
      scroll.scrollLeft = oldScroll;
      announce(notice, noticeError);
      const wanted = focus === "selection" ? `part-${keyOf(selection)}` : (focus || activeKey);
      const target = focusNodes.get(wanted);
      if (target && !target.disabled) {
        target.focus({ preventScroll: true });
        if (inputSelection && wanted === "operand") target.setSelectionRange(...inputSelection);
        if (focus) target.scrollIntoView?.({ block: "nearest", inline: "nearest" });
      } else if (activeKey) {
        (focusNodes.get(`part-${keyOf(selection)}`) ?? nav).focus({ preventScroll: true });
      }
    }

    function sync({ graph, addresses, symbols, editable }) {
      let normalized = null;
      let error = null;
      if (graph !== null && graph !== undefined) {
        try { normalized = normalize(graph); }
        catch (failure) { error = failure.message; }
      }
      const signature = normalized ? JSON.stringify(normalized) : null;
      const stations = normalized ? configured(addresses) : [];
      const table = normalized && Array.isArray(symbols) ? symbols.map((entry) => ({
        name: typeof entry?.name === "string" ? entry.name : null,
        address: Number.isInteger(entry?.address) ? entry.address : null,
        port: typeof entry?.port === "string" ? entry.port : null,
        bit: Number.isInteger(entry?.bit) ? entry.bit : null,
      })).filter(Boolean) : [];
      updateView({ normalized, signature, stations, table, editable: editable === true, error });
    }

    function updateView(next) {
      const { normalized, signature, stations, table, editable, error } = next;
      const enabled = normalized !== null && editable;
      const context = JSON.stringify([stations, table, enabled, error]);
      const graphChanged = view?.signature !== signature;
      if (graphChanged) observation = null;
      const accepted = pending?.signature === signature ? pending : null;
      const applied = accepted?.applying && accepted.applying === operandDraft;
      if (operandDraft && graphChanged && !applied) {
        // Index paths identify elements only within the original graph. Keep it and
        // its selection visible, and do not let an old input mutate the new graph.
        const refresh = deferred?.editable !== editable;
        deferred = next;
        pending = null;
        moving = null;
        if (refresh) {
          announce(draftMessage());
          render();
        } else paintObservation();
        return;
      }
      const wasDeferred = deferred !== null;
      deferred = null;
      if (!graphChanged && view.context === context && !wasDeferred) return;
      // A context-only sync (e.g. entering read-only mode) is not an answer to
      // an operand proposal. It remains dirty until the host supplies that graph.
      if (graphChanged || !pending?.applying) pending = null;
      const references = referenceIndex(stations, table);
      const problems = new Map();
      const issueRungs = new Set();
      const coils = new Map();
      function check(operand, port, path) {
        const ref = references.resolve(operand, port);
        if (ref.problem) {
          problems.set(keyOf(path), ref.problem);
          issueRungs.add(path[0]);
        }
        return ref.signal;
      }
      normalized?.rungs.forEach((rung, r) => {
        const signal = check(rung.coil, "Q", [r]);
        if (signal) {
          if (!coils.has(signal)) coils.set(signal, []);
          coils.get(signal).push(r);
        }
        rung.sections.forEach(({ branches }, s) => branches.forEach((branch, b) =>
          branch.forEach(({ operand }, c) => check(operand, "I", [r, s, b, c]))));
      });
      for (const [signal, owners] of coils) {
        if (owners.length < 2) continue;
        for (const r of owners) {
          problems.set(String(r), `${signal} ist bereits einem anderen Netzwerk als Endspule zugeordnet.`);
          issueRungs.add(r);
        }
      }
      const previousRung = selection[0];
      if (accepted) selection = accepted.next;
      if (normalized && at(normalized, selection) === undefined) {
        selection = [Math.min(selection[0], normalized.rungs.length - 1), 0, 0, 0];
      }
      view = { graph: normalized, signature, context, addresses: stations, editable: enabled, error, references, problems, issueRungs, coils };
      if (applied) operandDraft = null;
      if (graphChanged || !enabled) moving = null;
      if (graphChanged || wasDeferred || !enabled || operandDraft) announce(operandDraft ? draftMessage() : "");
      if (!normalized) { selection = [0, 0, 0, 0]; palette = false; }
      render({ focus: accepted?.focus, resetScroll: previousRung !== selection[0] });
      reportDraft();
    }

    return { sync, observe, discardOperand };
  }

  window.SentinelKOP = { create, normalize, mount };
})();
