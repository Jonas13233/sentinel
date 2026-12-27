// Lokale Zuordnung: unveränderliche Entwurfskopien und ausschließlich lesende Signalprobe.
(() => {
  "use strict";

  const PAGE_SIZE = 12;
  const fold = (name) => name.toUpperCase(); // Das Modell erlaubt ausschließlich ASCII-Bezeichner.
  const port = (direction) => direction === "DI" ? "I" : "Q";
  const channelKey = ({ stationId, slot, direction, channel }) => `${stationId}/${slot}/${direction}/${channel}`;
  const channelName = ({ direction, channel, type }) => `${direction}${channel} · ${type}`;
  const symbolName = ({ name, address, port, bit }) => `${name} · S${address}.${port}${bit}`;
  const busName = ({ id, address }) => `Station ${id} · Busadresse ${address}`;
  const lf = (text) => typeof text === "string" ? text.replace(/\r\n?/g, "\n") : text;
  const ordered = (a, b, same) => Array.isArray(a) && Array.isArray(b) && a.length === b.length
    && a.every((value, i) => same(value, b[i]));
  const fields = (a, b, keys) => a && b && Object.keys(a).length === keys.length
    && Object.keys(b).length === keys.length && keys.every((key) => Object.hasOwn(a, key) && Object.hasOwn(b, key));
  const equal = (a, b) => a === b;
  const symbolFields = ["name", "address", "port", "bit"];

  function sameProject(a, b) {
    if (!a || !b) return a === b;
    return fields(a, b, ["addresses", "program", "symbols"])
      && (a.program === b.program || lf(a.program) === lf(b.program))
      && ordered(a.addresses, b.addresses, equal)
      && ordered(a.symbols, b.symbols, (x, y) => fields(x, y, symbolFields)
        && symbolFields.every((key) => x[key] === y[key]));
  }

  function mount(panel, model, bus, simulator, browser = panel.ownerDocument.defaultView) {
    const document = panel.ownerDocument;
    const find = (key) => panel.querySelector(`#iomap-${key}`);
    const source = find("source");
    const couple = find("couple");
    const status = find("status");
    const work = find("work");
    const coverage = find("coverage");
    const stationSelect = find("station");
    const slotSelect = find("slot");
    const channelBox = find("channels");
    const editor = find("editor");
    const symbolSelect = find("symbol");
    const symbolLabel = find("symbol-label");
    const assign = find("assign");
    const unlink = find("unlink");
    const probe = find("probe");
    const probeStatus = find("probe-status");
    const fileInput = find("file");
    const fileStatus = find("file-status");
    const fileActions = find("file-actions");
    const accept = find("accept");
    const locked = find("locked");
    const rescue = find("rescue");
    const rescueStatus = find("rescue-status");

    function setText(node, text) {
      if (node.textContent !== text) node.textContent = text;
    }

    function element(tag, text = "", className = "") {
      const node = document.createElement(tag);
      node.textContent = text;
      if (className) node.className = className;
      return node;
    }

    function button(text, action) {
      const node = element("button", text);
      node.type = "button";
      node.addEventListener("click", action);
      return node;
    }

    function option(value, text) {
      const node = element("option", text);
      node.value = value;
      return node;
    }

    function report(node, message, error = false) {
      node.dataset.error = String(error);
      setText(node, message);
    }

    if (!model || !["create", "validate", "encode", "decode", "channels"].every((key) => typeof model[key] === "function") ||
        typeof model.FIXED_PLAN_MESSAGE !== "string" ||
        typeof bus?.getDiagnosisPlan !== "function" || typeof bus.onDiagnosisPlanChange !== "function" ||
        typeof simulator?.get !== "function" || typeof simulator.subscribe !== "function") {
      setText(source, "E/A-Zuordnung nicht verfügbar: Lokales Modell, Busentwurf oder ST-Entwurfsadapter fehlt.");
      return;
    }

    let plan = null;
    let planKey = "null";
    let lastFixed = false;
    let lastDraft = null;
    let context = null;
    let contextError = "";
    let map = null;
    let active = false;
    let pending = null;
    let channels = [];
    let stationsById = new Map();
    let typesByIdent = new Map();
    let symbolsByName = new Map();
    let linksByChannel = new Map();
    // Ausgangspunkt ist die leere Kopplung oder eine bewusst übernommene Datei.
    // Ein Browser-Download bestätigt keine Speicherung und ändert den Ausgangspunkt nicht.
    let baselineLinks = new Map();
    let used = new Set();
    let tiles = [];
    let selectedChannel = null;
    let probeRows = [];

    function pager(container, label, emptyText, draw) {
      const nav = element("div", "", "actions");
      const back = button("Zurück", () => { if (page > 0) { page--; render(); } });
      const forward = button("Weiter", () => { if ((page + 1) * PAGE_SIZE < items.length) { page++; render(); } });
      const position = element("span", "", "hint");
      const list = element("ul", "", "iomap-list");
      const empty = element("p", emptyText, "hint");
      back.setAttribute("aria-label", `${label}: vorherige Seite`);
      forward.setAttribute("aria-label", `${label}: nächste Seite`);
      position.setAttribute("role", "status");
      nav.append(back, forward, position);
      container.append(nav, list, empty);
      let items = [];
      let page = 0;

      function render() {
        const pages = Math.ceil(items.length / PAGE_SIZE);
        nav.hidden = pages < 2;
        empty.hidden = items.length > 0;
        list.hidden = !items.length;
        back.disabled = page === 0;
        forward.disabled = page + 1 >= pages;
        setText(position, pages ? `Seite ${page + 1} von ${pages}` : "");
        draw(list, items.slice(page * PAGE_SIZE, (page + 1) * PAGE_SIZE));
      }

      return (next) => {
        items = next;
        page = 0;
        render();
      };
    }

    const showUnused = pager(find("unused"), "Nicht zugeordnete ST-Symbole", "Keine nicht zugeordneten ST-Symbole.",
      (list, items) => list.replaceChildren(...items.map((symbol) => element("li", symbolName(symbol)))));
    const showProbe = pager(find("probe-items"), "Signalprobe", "Noch keine Signale zugeordnet.", (list, items) => {
      probeRows = items.map((link) => {
        const symbol = symbolsByName.get(fold(link.symbol));
        const station = stationsById.get(link.stationId);
        const value = element("span", "—", "iomap-value");
        const row = element("li", `${busName(station)} · Steckplatz ${link.slot} · ${channelName(link)} → ${symbolName(symbol)}: `);
        row.append(value);
        return { row, value, symbol };
      });
      list.replaceChildren(...probeRows.map(({ row }) => row));
      sync(true);
    });

    function image(snapshot) {
      // Nur der Adapter darf Frische und Übereinstimmung mit dem Serverstand bescheinigen.
      // Hier zusätzlich Mehrdeutigkeit oder fehlende Werte im gelieferten Abbild ausschließen.
      const rows = snapshot?.stations;
      if (!active || !probe.open || !Array.isArray(rows) || rows.length !== map.project.addresses.length) return null;
      const addresses = new Set(map.project.addresses);
      const word = (mask) => Number.isInteger(mask) && mask >= 0 && mask <= 0xffff;
      const byAddress = new Map();
      for (const row of rows) {
        if (!row || !addresses.delete(row.address) || !word(row.inputs) || !word(row.outputs)) return null;
        byAddress.set(row.address, row);
      }
      return byAddress;
    }

    function paintProbe(snapshot) {
      const stations = image(snapshot);
      const mode = snapshot?.mode;
      setText(probeStatus, stations
        ? `Aktuelles, passendes Simulator-Abbild${mode === "RUN" || mode === "STOP" ? ` · ${mode}` : ""}.`
        : "Keine Signalwerte: Es liegt kein frisches, eindeutig passendes Simulator-Abbild vor.");
      for (const { symbol, value } of probeRows) {
        const station = stations?.get(symbol.address);
        const mask = station?.[symbol.port === "I" ? "inputs" : "outputs"];
        setText(value, mask === undefined ? "—" : (mask & (1 << symbol.bit)) !== 0 ? "TRUE" : "FALSE");
      }
    }

    function clearFile() {
      pending = null; // Auch ein bereits laufendes arrayBuffer-Ergebnis ist damit ungültig.
      fileInput.value = "";
      fileActions.hidden = true;
      accept.disabled = true;
      report(fileStatus, "");
    }

    function warnBeforeUnload(event) {
      event.preventDefault();
      event.returnValue = true;
    }

    function updateUnloadWarning() {
      const changed = map.links.length !== baselineLinks.size
        || map.links.some((link) => baselineLinks.get(channelKey(link)) !== link.symbol);
      if (changed) browser.addEventListener("beforeunload", warnBeforeUnload);
      else browser.removeEventListener("beforeunload", warnBeforeUnload);
    }

    function lock() {
      active = false;
      clearFile();
      work.hidden = true;
      locked.hidden = false;
      report(rescueStatus, "");
    }

    function sync(readPlan = false) {
      let planChanged = false;
      if (readPlan) {
        try { plan = bus.getDiagnosisPlan(); } catch { plan = null; }
        // getDiagnosisPlan() liefert bereits den BusPlan-validierten Snapshot in fester Schlüsselreihenfolge.
        const key = JSON.stringify(plan);
        planChanged = key !== planKey;
        planKey = key;
      }
      // Ohne Snapshot liefert der Adapter nur den Profilstatus des übernommenen Plans.
      const fixed = plan === null ? bus.isFixedPlan?.() === true : plan.version === 2;
      const fixedChanged = fixed !== lastFixed;
      lastFixed = fixed;
      // Auch beim Blättern und Öffnen direkt lesen: Ein verzögerter Ablauf-Timer
      // oder fehlender Callback darf keine alten Signalwerte sichtbar lassen.
      let snapshot;
      try { snapshot = simulator.get(); } catch { snapshot = null; }
      const draft = snapshot?.project ?? null;
      const draftChanged = !sameProject(lastDraft, draft);
      if (draftChanged || planChanged || fixedChanged) {
        // Auch project=null während des ST-Imports entwertet die Zuordnungsdatei-Vorschau.
        if (active) lock();
        // Entwurfsdaten im Adapter können pro Benachrichtigung neue Objekte sein.
        // Nur den Inhalt vergleichen; insbesondere bleibt die Reihenfolge der Listen relevant.
        if (draftChanged) lastDraft = draft === null ? null : {
          ...draft,
          addresses: Array.isArray(draft.addresses) ? draft.addresses.slice() : draft.addresses,
          symbols: Array.isArray(draft.symbols) ? draft.symbols.map((symbol) => ({ ...symbol })) : draft.symbols,
        };
        context = null;
        contextError = "";
        if (plan && draft && !fixed) {
          try { context = model.create(plan, draft); }
          catch (error) { contextError = error.message; }
        }
        if (!active && map) {
          report(status, fixed ? `${model.FIXED_PLAN_MESSAGE} Die bisherige Zuordnung bleibt als alter Stand erhalten.`
            : "Busentwurf oder ST-Entwurf (einschließlich Symbole) geändert. Zuordnung und Signalprobe sind gesperrt. "
              + "Die bisherige Zuordnung ist ein alter Stand. Koppeln oder bestätigen Sie den Stand bewusst erneut.", true);
        }
      }
      setText(source, !plan ? "Kein gültiger Busentwurf. Übernehmen oder verwerfen Sie zuerst offene Planeingaben."
          + (fixed ? ` ${model.FIXED_PLAN_MESSAGE}` : "")
        : fixed ? model.FIXED_PLAN_MESSAGE
        : !draft ? snapshot?.error || "Kein ST-Entwurf für die lokale Zuordnung verfügbar."
        : contextError || "Plan und ST-Entwurfsdaten passen zum Zuordnungsformat. ST-Syntax ungeprüft.");
      couple.disabled = !context || active;
      paintProbe(snapshot);
    }

    function renderEditor() {
      editor.hidden = !selectedChannel;
      if (!selectedChannel) return;
      const { direction } = selectedChannel;
      const current = linksByChannel.get(channelKey(selectedChannel));
      const picked = current ? fold(current.symbol) : "";
      const choices = [option("", "Nicht zugeordnet — Symbol wählen")];
      choices[0].disabled = true;
      for (const [name, symbol] of symbolsByName) {
        if (symbol.port !== port(direction)) continue;
        const item = option(name, symbolName(symbol));
        item.disabled = name !== picked && used.has(name);
        choices.push(item);
      }
      if (!current && choices.every((choice) => choice.disabled)) {
        setText(choices[0], `Kein freies ST-Symbol am Port ${port(direction)}`);
      }
      setText(symbolLabel, `${channelName(selectedChannel)}: ST-Symbol (${port(direction)})`);
      symbolSelect.replaceChildren(...choices);
      symbolSelect.value = picked;
      unlink.disabled = !current;
      updateAssign();
    }

    function updateAssign() {
      const chosen = symbolSelect.selectedOptions[0];
      const previous = selectedChannel && linksByChannel.get(channelKey(selectedChannel));
      assign.disabled = !active || !selectedChannel || !chosen?.value || chosen.disabled || chosen.value === (previous && fold(previous.symbol));
    }

    function updateTiles() {
      for (const { channel, control, label } of tiles) {
        const current = linksByChannel.get(channelKey(channel));
        setText(label, current ? symbolsByName.get(fold(current.symbol)).name : "Frei");
        control.dataset.linked = String(Boolean(current));
        control.setAttribute("aria-pressed", String(channel === selectedChannel));
      }
    }

    function renderChannels() {
      selectedChannel = null;
      tiles = [];
      channelBox.replaceChildren();
      const inSlot = channels.filter(({ stationId, slot }) => stationId === Number(stationSelect.value) && slot === Number(slotSelect.value));
      for (const [direction, title] of [["DI", "Digitale Eingänge"], ["DO", "Digitale Ausgänge"]]) {
        const entries = inSlot.filter((channel) => channel.direction === direction);
        if (!entries.length) continue;
        const grid = element("div", "", "iomap-grid");
        channelBox.append(element("h3", title), grid);
        for (const channel of entries) {
          const control = button("", () => {
            sync(true);
            if (!active) return;
            selectedChannel = channel;
            updateTiles();
            renderEditor();
            symbolSelect.focus();
          });
          control.className = "iomap-channel";
          const label = element("span");
          control.append(element("strong", channelName(channel)), label);
          grid.append(control);
          tiles.push({ channel, control, label });
        }
      }
      if (!tiles.length) channelBox.append(element("p", "Keine Kanäle an einem bestückten Steckplatz.", "hint"));
      updateTiles();
      renderEditor();
    }

    function renderSlots() {
      const station = stationsById.get(Number(stationSelect.value));
      const slots = station ? station.slots.map(({ position, module }) =>
        option(String(position), `Steckplatz ${position} · ${typesByIdent.get(station.ident).modules[module].name}`)) : [];
      slotSelect.disabled = slots.length === 0;
      slotSelect.replaceChildren(...(slots.length ? slots : [option("", "Kein bestückter Steckplatz")]));
      renderChannels();
    }

    function refreshLinks() {
      updateUnloadWarning();
      linksByChannel = new Map(map.links.map((link) => [channelKey(link), link]));
      used = new Set(map.links.map((link) => fold(link.symbol)));
      const unused = map.project.symbols.filter((symbol) => !used.has(fold(symbol.name)));
      const free = channels.length - map.links.length;
      setText(coverage, `${free || unused.length ? "Teilstand mit Lücken." : "Keine Zuordnungslücken."} `
        + `Zuordnungen: ${map.links.length} · Freie Kanäle: ${free} · Nicht zugeordnete ST-Symbole: ${unused.length}. Keine Freigabe.`);
      updateTiles();
      renderEditor();
      showUnused(unused);
      showProbe(map.links);
    }

    function activate(next, keepBaseline = false) {
      clearFile();
      map = next;
      if (!keepBaseline) baselineLinks = new Map(next.links.map((link) => [channelKey(link), link.symbol]));
      active = true;
      locked.hidden = true;
      work.hidden = false;
      couple.disabled = true;
      channels = model.channels(map);
      stationsById = new Map(map.plan.stations.map((station) => [station.id, station]));
      typesByIdent = new Map(map.plan.types.map((type) => [type.ident, type]));
      symbolsByName = new Map(map.project.symbols.map((symbol) => [fold(symbol.name), symbol]));
      stationSelect.disabled = !map.plan.stations.length;
      stationSelect.replaceChildren(...(map.plan.stations.length
        ? map.plan.stations.map((station) => option(String(station.id), busName(station)))
        : [option("", "Keine Busstation geplant")]));
      linksByChannel.clear();
      renderSlots();
      refreshLinks();
    }

    function changeLink(remove) {
      sync(true);
      const channel = selectedChannel;
      if (!active || !channel || (remove ? unlink.disabled : assign.disabled)) return;
      const key = channelKey(channel);
      const current = linksByChannel.get(key);
      const symbol = symbolsByName.get(symbolSelect.value);
      if (!remove && !symbol) return;
      if (!remove && current) {
        const previous = map;
        if (!browser.confirm("Die bestehende Zuordnung dieses Kanals ersetzen?")) return;
        sync(true);
        if (!active || map !== previous || selectedChannel !== channel) return;
      }
      const links = map.links.filter((link) => channelKey(link) !== key);
      if (!remove) links.push({ ...channel, symbol: symbol.name });
      try {
        map = model.validate({ ...map, links });
        clearFile();
        refreshLinks();
        if (!active) return;
        report(status, remove ? "Zuordnung gelöst." : "Symbol zugeordnet.");
        symbolSelect.focus();
      } catch (error) { report(status, error.message, true); }
    }

    couple.addEventListener("click", () => {
      sync(true);
      if (!context || active) return;
      const selected = context;
      const previous = map;
      const restore = previous && JSON.stringify(previous.plan) === planKey && sameProject(previous.project, selected.project);
      if (previous) {
        if (!browser.confirm(restore ? "Die gesperrte Zuordnung für denselben Stand wieder aktivieren?"
          : "Die gesperrte Zuordnung verwerfen und mit einer unverdrahteten Zuordnung beginnen?")) return;
        sync(true);
        if (context !== selected || map !== previous || active) return;
      }
      activate(restore ? previous : selected, restore);
      if (!active) return;
      report(status, restore ? "Zuordnung für den bestätigten Stand wieder aktiviert."
        : "Busentwurf und ST-Entwurf gekoppelt. Alle Kanäle sind zunächst frei.");
      (stationSelect.disabled ? find("choose") : stationSelect).focus();
    });
    stationSelect.addEventListener("change", () => {
      sync(true);
      if (active) renderSlots();
    });
    slotSelect.addEventListener("change", () => {
      sync(true);
      if (active) renderChannels();
    });
    symbolSelect.addEventListener("change", updateAssign);
    assign.addEventListener("click", () => changeLink(false));
    unlink.addEventListener("click", () => changeLink(true));
    probe.querySelector("summary").addEventListener("click", () => { if (!probe.open) sync(true); });
    probe.addEventListener("toggle", () => sync(true));

    find("choose").addEventListener("click", () => {
      sync(true);
      if (active) fileInput.click();
    });
    find("cancel").addEventListener("click", () => { clearFile(); find("choose").focus(); });
    fileInput.addEventListener("change", async () => {
      const file = fileInput.files[0];
      if (!file) return;
      clearFile();
      sync(true);
      if (!active) return;
      if (file.size > model.MAX_BYTES) {
        report(fileStatus, "Die Zuordnungsdatei überschreitet die Grenze von 2 MiB.", true);
        return;
      }
      const ticket = { plan: map.plan, project: map.project, map: null };
      pending = ticket;
      fileActions.hidden = false;
      report(fileStatus, "Zuordnungsdatei wird lokal gelesen …");
      let bytes;
      try { bytes = new Uint8Array(await file.arrayBuffer()); }
      catch {
        if (pending !== ticket) return;
        sync(true);
        if (!active || pending !== ticket) return;
        clearFile();
        report(fileStatus, "Die lokale Datei konnte nicht gelesen werden.", true);
        return;
      }
      if (pending !== ticket) return;
      sync(true);
      if (!active || pending !== ticket) return;
      try {
        ticket.map = model.decode(bytes, ticket.plan, ticket.project);
        accept.disabled = false;
        const count = ticket.map.links.length;
        fileStatus.replaceChildren("Datei „", element("bdi", file.name), `“ passt zu beiden Entwürfen. `
          + `Zuordnungen: ${count} · Freie Kanäle: ${channels.length - count} · `
          + `Nicht zugeordnete ST-Symbole: ${map.project.symbols.length - count}. Noch nicht übernommen.`);
      } catch (error) {
        clearFile();
        report(fileStatus, error.message, true);
      }
    });
    accept.addEventListener("click", () => {
      sync(true);
      if (!active || !pending?.map) return;
      activate(pending.map);
      if (!active) return;
      report(fileStatus, "Datei übernommen. Bus- und ST-Entwurf sind unverändert.");
      find("choose").focus();
    });
    function download(next, output) {
      try {
        const text = model.encode(next);
        const url = browser.URL.createObjectURL(new browser.Blob([text], { type: "application/json;charset=utf-8" }));
        try {
          const link = element("a");
          link.href = url;
          link.download = "sentinel-io-map.json";
          link.hidden = true;
          panel.append(link);
          try { link.click(); } finally { link.remove(); }
        } finally { browser.setTimeout(() => browser.URL.revokeObjectURL(url), 1000); }
        return true;
      } catch (error) {
        report(output, `Download nicht möglich: ${error.message}`, true);
        return false;
      }
    }

    find("save").addEventListener("click", () => {
      sync(true);
      if (active) download(map, fileStatus);
    });
    rescue.addEventListener("click", () => {
      if (active || !map) return;
      const previous = map;
      if (!browser.confirm("Alter Stand: Die vollständige Datei enthält den ursprünglichen ST-Quelltext und Busplan. "
        + "Kein Abgleich mit dem neuen Stand, keine Übernahme oder Reaktivierung. Trotzdem herunterladen?")) return;
      if (active || map !== previous) return;
      if (download(previous, rescueStatus)) {
        report(rescueStatus, "Download des alten Stands gestartet. Prüfen Sie, ob die Datei gespeichert wurde.");
      }
    });

    bus.onDiagnosisPlanChange(() => sync(true));
    simulator.subscribe(() => sync());
    sync(true);
  }

  if (typeof module === "object" && module.exports) {
    module.exports = { mount };
  } else {
    const panel = document.getElementById("io-map");
    if (panel) mount(panel, window.SentinelIOMap, window.SentinelBusPanel, window.SentinelSimulatorSnapshot);
  }
})();
