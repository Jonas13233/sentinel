// Offline-Editor für explizite Verbindungen im ET-200L-Festprofil.
(() => {
  "use strict";

  const operand = ({ address, port, bit }) => `S${address}.${port}${bit}`;
  const bitKey = ({ port, bit }) => `${port}${bit}`;
  const channelKey = ({ stationId, port, bit }) => `${stationId}/${port}${bit}`;

  // Adapter-Polls liefern neue Kopien. Feldreihenfolge ist unerheblich,
  // Listenreihenfolge und ST-Text (einschließlich Zeilenenden) sind exakt.
  function same(a, b) {
    if (a === b) return true;
    if (!a || !b || typeof a !== "object" || typeof b !== "object" || Array.isArray(a) !== Array.isArray(b)) return false;
    if (Array.isArray(a) && a.length !== b.length) return false;
    const keys = Object.keys(a);
    return keys.length === Object.keys(b).length && keys.every((key) => Object.hasOwn(b, key) && same(a[key], b[key]));
  }

  function matches(doc, plan, project) {
    return Boolean(doc && same(doc.plan, plan) && same(doc.project, project));
  }

  // Nur die kanonische BOOL-Ausgabe des Servers gegen das Nullbild prüfen.
  // Keine Auswertung des freien ST-Entwurfs oder von Live-Eingängen.
  function zeroReportMatches(data, inputs, outputs) {
    const lines = data.target.program.split("\n");
    if (!outputs.size || lines.pop() !== "" || lines.length !== outputs.size) return false;
    const used = new Set(), high = [];
    for (const line of lines) {
      const assignment = /^(S\d+\.Q\d+) := (.+);$/.exec(line);
      if (!assignment || !outputs.delete(assignment[1])) return false;
      const text = assignment[2];
      let pos = 0, steps = 0;
      function take(token) {
        if (!text.startsWith(token, pos)) return false;
        pos += token.length;
        return true;
      }
      function expression(depth, minimum = 1) {
        if (depth > 32) throw new Error("Verschachtelung zu tief");
        let value;
        if (take("(")) {
          value = expression(depth + 1);
          if (!take(")")) throw new Error("Offene Klammer");
        } else {
          if (++steps > 256) throw new Error("Zu viele Schritte");
          if (take("NOT ")) value = !expression(depth + 1, 4);
          else if (take("TRUE")) value = true;
          else if (take("FALSE")) value = false;
          else {
            const name = /^S\d+\.I\d+/.exec(text.slice(pos))?.[0];
            if (!inputs.has(name)) throw new Error("Fremder Eingang");
            used.add(name);
            pos += name.length;
            value = false;
          }
        }
        while (true) {
          const rank = minimum <= 3 && take(" AND ") ? 3 : minimum <= 2 && take(" XOR ") ? 2
            : minimum <= 1 && take(" OR ") ? 1 : 0;
          if (!rank) return value;
          if (++steps > 256) throw new Error("Zu viele Schritte");
          const right = expression(depth, rank + 1);
          value = rank === 3 ? value && right : rank === 2 ? value !== right : value || right;
        }
      }
      if (expression(0)) high.push(assignment[1]);
      if (pos !== text.length) return false;
    }
    return used.size === inputs.size && same(high, data.starts_on);
  }

  function matchingReport(data, doc) {
    const addresses = doc.plan.stations.map(({ address }) => address);
    if (data?.target?.version !== 1 || Object.keys(data.target).length !== 3 || !same(data.target.addresses, addresses)
        || data.multi_station !== (addresses.length > 1)
        || typeof data.target.program !== "string" || !data.target.program.trim()
        || data.target.program.length > 65536
        || !Array.isArray(data.channels) || data.channels.length !== doc.links.length
        || !Array.isArray(data.starts_on) || data.starts_on.length > doc.links.length) return false;
    const stations = new Map(doc.plan.stations.map(({ id, address }) => [id, address]));
    const symbols = new Map(doc.project.symbols.map((item) => [item.name, operand(item)]));
    const outputs = new Set(), inputs = new Set(), expected = new Map();
    for (const { stationId, port, bit, symbol } of doc.links) {
      const target = operand({ address: stations.get(stationId), port, bit });
      (port === "Q" ? outputs : inputs).add(target);
      expected.set(symbol, { symbol, source: symbols.get(symbol), target });
    }
    if (!data.channels.every((row) => expected.has(row?.symbol)
      && same(expected.get(row.symbol), row) && expected.delete(row.symbol))) return false;
    try { return zeroReportMatches(data, inputs, outputs); }
    catch { return false; }
  }

  function mount(root, model, bus, source, browser = root.ownerDocument.defaultView) {
    const document = root.ownerDocument;
    const $ = (key) => root.querySelector(`#rm-${key}`);
    const status = $("status"), fileStatus = $("file-status"), station = $("station"), picker = $("symbol");
    const assign = $("assign"), remove = $("remove"), file = $("file"), choose = $("choose");
    const apply = $("apply"), cancel = $("cancel"), fresh = $("new"), recheck = $("recheck");
    const save = $("download"), rescue = $("rescue"), work = $("work"), locked = $("locked");
    const check = $("check"), checkStatus = $("check-status");
    const compare = $("compare"), comparison = $("comparison"), runner = browser.SentinelRunnerReport;

    function setText(node, text) {
      if (node.textContent !== text) node.textContent = text;
    }

    function report(node, message, error = false) {
      node.dataset.error = String(error);
      setText(node, message);
    }

    function element(tag, text = "", className = "") {
      const node = document.createElement(tag);
      if (text) node.textContent = text;
      if (className) node.className = className;
      return node;
    }

    function option(value, text) {
      const node = element("option", text);
      node.value = value;
      return node;
    }

    if (!Number.isSafeInteger(model?.MAX_BYTES)
        || !["create", "validate", "encode", "decode", "channels"].every((key) => typeof model[key] === "function")
        || typeof bus?.getDiagnosisPlan !== "function" || typeof bus.onDiagnosisPlanChange !== "function"
        || typeof source?.getDraft !== "function" || typeof source.subscribe !== "function") {
      setText($("source"), "Kanalzuordnung nicht verfügbar: Lokales Modell, Busentwurf oder ST-Entwurfsadapter fehlt.");
      return;
    }

    let context = null; // Unveränderliche Kopie der aktuell verfügbaren Quellen, noch ohne Bindungen.
    let map = null;
    let active = false;
    let confirming = false;
    let pending = null; // Identität dieses Tickets bindet Lesen und Vorschau an genau einen Vorgang.
    let checking = null;
    let checkedTarget = null;
    let baseline = new Map();
    let dirty = false;
    let selected = null;
    let tiles = [];
    let stations = new Map(), symbols = new Map(), byChannel = new Map(), bySymbol = new Map();

    function editable() { return active && pending === null; }
    function currentLink() { return selected && byChannel.get(channelKey(selected)); }

    function updateControls() {
      const editing = editable();
      const current = currentLink();
      const choice = picker.selectedOptions[0];
      const reviewing = Boolean(pending?.preview);
      fresh.disabled = !context || active;
      recheck.disabled = active || !context || !matches(map, context.plan, context.project);
      work.hidden = !active;
      locked.hidden = !map || active;
      rescue.disabled = locked.hidden;
      station.disabled = !editing;
      picker.disabled = !editing || !selected;
      assign.disabled = picker.disabled || !choice?.value || choice.disabled || choice.value === current?.symbol;
      remove.disabled = !editing || !current;
      for (const { control } of tiles) control.disabled = !editing;
      save.disabled = choose.disabled = file.disabled = !editing;
      check.disabled = !editing || checking !== null;
      $("file-actions").hidden = !pending;
      $("preview").hidden = !reviewing;
      apply.disabled = !active || !reviewing;
      cancel.disabled = !active || !pending;
    }

    function clearCheck() {
      checking = null;
      checkedTarget = null;
      compare.disabled = true;
      report(comparison, "");
      setText($("comparison-time"), "");
      setText($("target-digest"), "");
      $("result").hidden = true;
      for (const field of ["program", "zero", "stations"]) setText($(field), "");
      report(checkStatus, "");
    }

    function clearImport() {
      clearCheck();
      pending = null;
      file.value = "";
      $("preview-links").replaceChildren();
      report(fileStatus, "");
    }

    function sync() {
      let plan, snapshot;
      try { plan = bus.getDiagnosisPlan(); } catch { plan = null; }
      try { snapshot = source.getDraft(); } catch { snapshot = null; }
      const project = snapshot?.project;
      if (matches(context, plan, project)) return; // Normaler Poll: DOM, Auswahl und Fokus bleiben unangetastet.

      const focusWasInEditor = active && work.contains(document.activeElement);
      context = null;
      if (active) {
        active = false;
        clearImport();
        report(status, "Kanalzuordnung gesperrt: Quellen geändert oder offene Eingabe/Dateivorschau. Der alte Stand bleibt erhalten.", true);
      }
      let message;
      if (!plan) message = "Busentwurf nicht verfügbar. Offene Eingaben oder Bus-Dateivorschau zuerst übernehmen oder verwerfen.";
      else if (plan.version !== 2) message = "Ein übernommener V2-Festplan für den DP-Runner ist erforderlich.";
      else if (!project) message = snapshot?.error || "Kein lokaler ST-Entwurf mit Symbolen verfügbar.";
      else {
        try {
          context = model.create(plan, project);
          message = "Bus- und ST-Entwurf verfügbar. Die Kanalzuordnung allein prüft keine ST-Syntax.";
        } catch (error) { message = error.message; }
      }
      setText($("source"), message);
      updateControls();
      if (focusWasInEditor) status.focus();
    }

    // Auch ein stiller Adapterwechsel während eines Dialogs muss die Aktion stoppen.
    // Eine zwischenzeitlich beobachtete Sperre bleibt auch nach Rückkehr erkennbar.
    function confirmCurrent(message) {
      const originalContext = context, originalMap = map, wasActive = active, ticket = pending;
      confirming = true;
      let answer;
      try { answer = browser.confirm(message); }
      finally {
        confirming = false;
        sync();
      }
      return answer && context === originalContext && map === originalMap && active === wasActive && pending === ticket;
    }

    function warnBeforeUnload(event) {
      event.preventDefault();
      event.returnValue = true;
    }

    function updateWarning() {
      const changed = map.links.length !== baseline.size
        || map.links.some((link) => baseline.get(channelKey(link)) !== link.symbol);
      if (changed === dirty) return;
      dirty = changed;
      if (dirty) browser.addEventListener("beforeunload", warnBeforeUnload);
      else browser.removeEventListener("beforeunload", warnBeforeUnload);
    }

    function renderPairs(list, doc) {
      list.replaceChildren(...doc.links.map((link) => {
        const address = stations.get(link.stationId).address;
        const row = element("li");
        row.append(`Station ${link.stationId} · Bus `, element("code", operand({ ...link, address })),
          " ↔ ", element("strong", link.symbol), " · Simulator ", element("code", operand(symbols.get(link.symbol))));
        return row;
      }));
    }

    function updateTiles() {
      for (const { channel, control, label } of tiles) {
        const link = byChannel.get(channelKey(channel));
        setText(label, link?.symbol ?? "Frei");
        control.dataset.linked = String(Boolean(link));
        control.setAttribute("aria-pressed", String(channel === selected));
      }
    }

    function renderPicker() {
      $("editor").hidden = !selected;
      if (!selected) return;
      setText($("symbol-label"), `${operand(selected)}: ST-Symbol für Port ${selected.port}`);
      const current = currentLink();
      const choices = [];
      for (const symbol of symbols.values()) {
        if (symbol.port !== selected.port) continue;
        const used = bySymbol.get(symbol.name);
        const target = used && used !== current ? ` · belegt an Station ${used.stationId}, ${bitKey(used)}` : "";
        choices.push(option(symbol.name, `${symbol.name} · ${operand(symbol)}${target}`));
      }
      const placeholder = option("", choices.length ? "ST-Symbol wählen" : "Keine passenden ST-Symbole");
      placeholder.disabled = true;
      picker.replaceChildren(placeholder, ...choices);
      picker.value = current?.symbol ?? "";
    }

    function renderStation() {
      selected = null;
      tiles = [];
      const box = $("channels");
      box.replaceChildren();
      const stationId = Number(station.value);
      if (!stations.has(stationId)) return;
      const channels = model.channels(map, stationId);
      for (const [port, title] of [["I", "Eingänge (I)"], ["Q", "Ausgänge (Q)"]]) {
        const grid = element("div", "", "rm-grid");
        box.append(element("h3", title), grid);
        for (const channel of channels.filter((entry) => entry.port === port)) {
          const control = element("button", "", "rm-channel");
          control.type = "button";
          control.dataset.rmBit = bitKey(channel);
          const label = element("span");
          control.append(element("strong", operand(channel)), label);
          control.addEventListener("click", () => {
            if (confirming) return;
            sync();
            if (!editable() || !box.contains(control)) return;
            selected = channel;
            updateTiles();
            renderPicker();
            updateControls();
            picker.focus();
          });
          grid.append(control);
          tiles.push({ channel, control, label });
        }
      }
    }

    function refreshMap() {
      clearCheck();
      byChannel = new Map(map.links.map((link) => [channelKey(link), link]));
      bySymbol = new Map(map.links.map((link) => [link.symbol, link]));
      const count = map.links.length;
      const free = map.project.symbols.filter(({ name }) => !bySymbol.has(name));
      setText($("count"), `${count} von ${symbols.size} BOOL-Symbolen zugeordnet · ${stations.size * 32 - count} freie Kanäle.`);
      renderPairs($("links"), map);
      setText($("free-title"), free.length ? `Noch nicht zugeordnete ST-Symbole (${free.length})` : "Alle ST-Symbole sind zugeordnet.");
      $("free").replaceChildren(...free.map((symbol) => element("li", `${symbol.name} · Simulator ${operand(symbol)}`)));
      updateWarning();
      updateTiles();
      renderPicker();
      updateControls();
    }

    function activate(doc) {
      clearImport();
      map = doc;
      active = true;
      baseline = new Map(map.links.map((link) => [channelKey(link), link.symbol]));
      stations = new Map(map.plan.stations.map((entry) => [entry.id, entry]));
      symbols = new Map(map.project.symbols.map((entry) => [entry.name, entry]));
      const options = [...stations.values()].map(({ id, address }) => option(String(id), `Station ${id} · Busadresse ${address}`));
      station.replaceChildren(...options);
      station.value = options[0]?.value ?? "";
      renderStation();
      refreshMap();
    }

    function changeLink(unlink) {
      if (confirming) return;
      sync();
      if (!editable() || !selected || station.value !== String(selected.stationId) || (unlink ? remove : assign).disabled) return;
      const channel = selected;
      const key = channelKey(channel);
      const current = currentLink();
      const symbol = symbols.get(picker.value);
      if (!unlink && (!symbol || symbol.port !== channel.port || current?.symbol === symbol.name)) return;
      const occupied = !unlink && bySymbol.get(symbol.name);
      if (!unlink && (occupied || current)) {
        const message = occupied
          ? `„${symbol.name}“ von Station ${occupied.stationId}, ${bitKey(occupied)} nach Station ${channel.stationId}, ${bitKey(channel)} verschieben?`
            + (current ? " Die Zielzuordnung wird ersetzt." : "")
          : `Zuordnung zu „${current.symbol}“ durch „${symbol.name}“ ersetzen?`;
        if (!confirmCurrent(message) || selected !== channel || picker.value !== symbol.name || station.value !== String(channel.stationId)) return;
      }
      const links = map.links.filter((link) => channelKey(link) !== key && link !== occupied);
      if (!unlink) {
        const { stationId, port, bit } = channel;
        links.push({ stationId, port, bit, symbol: symbol.name });
      }
      try {
        map = model.validate({ ...map, links });
        refreshMap();
        report(status, unlink ? "Zuordnung gelöst." : "Symbol im lokalen Entwurf zugeordnet.");
        picker.focus();
      } catch (error) { report(status, error.message, true); }
    }

    fresh.addEventListener("click", () => {
      if (confirming) return;
      sync();
      if (!context || active) return;
      if (map && !confirmCurrent("Alten Stand verwerfen und die aktuellen Entwürfe ohne Bindungen neu verbinden?")) return;
      activate(context);
      report(status, "Lokale Entwürfe verbunden. Alle Kanäle sind zunächst frei.");
      station.focus();
    });
    recheck.addEventListener("click", () => {
      if (confirming) return;
      sync();
      if (active || !context || !matches(map, context.plan, context.project)) return;
      active = true;
      updateControls();
      report(status, "Exakt passender Stand erneut verbunden. Keine ST-Prüfung oder Freigabe.");
      station.focus();
    });
    station.addEventListener("change", () => {
      if (confirming) return;
      sync();
      if (!editable()) return;
      renderStation();
      updateTiles();
      renderPicker();
      updateControls();
    });
    picker.addEventListener("change", () => {
      if (confirming) return;
      sync();
      updateControls();
    });
    assign.addEventListener("click", () => changeLink(false));
    remove.addEventListener("click", () => changeLink(true));

    check.addEventListener("click", async () => {
      if (confirming) return;
      sync();
      if (!editable() || checking) return;
      if (!confirmCurrent("Vollständigen Busplan, ST-Quelltext, Symbole und Bindungen jetzt an den Simulatorserver zur Prüfung senden? Kein Speichern, kein Busstart.")) return;
      clearCheck();
      const ticket = { doc: map };
      checking = ticket;
      report(checkStatus, "Prüfung läuft …");
      // Vor dem Deaktivieren wechseln; die Antwort holt den Fokus nicht zurück.
      checkStatus.focus();
      updateControls();
      try {
        const response = await browser.fetch("/api/runner-preview", {
          method: "POST", mode: "same-origin", credentials: "omit", redirect: "error", cache: "no-store",
          headers: { "Content-Type": "application/json" }, body: model.encode(ticket.doc),
          signal: browser.AbortSignal.timeout(5000),
        });
        if (checking !== ticket) return;
        const data = await response.json();
        sync();
        if (checking !== ticket) return;
        if (response.status !== 200 || !matchingReport(data, ticket.doc)) {
          const reason = response.status === 400 && typeof data?.error === "string" && data.error.trim()
            ? data.error : "Keine passende Antwort vom Simulatorserver.";
          report(checkStatus, "Prüfung fehlgeschlagen: " + reason, true);
          return;
        }
        // Gleiche Feldreihenfolge wie canonical_json in der STOP-Konsole.
        const { addresses, program } = data.target;
        const bytes = new TextEncoder().encode(JSON.stringify({ addresses, program, version: 1 }));
        if (bytes.length > 65536) throw new Error("V1-Ziel zu groß.");
        checkedTarget = { bytes, addresses: addresses.slice() };
        compare.disabled = false;
        setText($("stations"), "DP-Stationen: " + data.target.addresses.join(", ")
          + (data.multi_station ? " · Reale Nichtnull-Ausgaben für mehrere Stationen gesperrt." : ""));
        report($("zero"), data.starts_on.length
          ? "WARNUNG – bei Eingangswörtern 0 bereits EIN: " + data.starts_on.join(", ")
          : "Bei Eingangswörtern 0 sind alle Sollausgänge AUS.", data.starts_on.length > 0);
        setText($("program"), data.target.program);
        $("result").hidden = false;
        report(checkStatus, "Zieltext V1 vom Simulatorserver geprüft. Keine Gerätefreigabe.");
      } catch {
        sync();
        if (checking === ticket) report(checkStatus, "Prüfung nicht bestätigt. Simulatorserver oder Antwort nicht verfügbar.", true);
      } finally {
        if (checking === ticket) {
          checking = null;
          updateControls();
        }
      }
    });

    function renderComparison() {
      if (!checkedTarget?.digest) return;
      sync();
      if (!checkedTarget?.digest) return;
      setText($("comparison-time"), "");
      try {
        const current = runner.getTarget();
        if (!current) {
          report(comparison, "Kein aktueller V1-Zielstand gemeldet. Vergleich wartet auf eine neue DP-Meldung.");
          return;
        }
        const stamp = new Date(current.timestamp * 1000).toISOString();
        const ordered = same(checkedTarget.addresses, current.addresses);
        const equal = ordered && checkedTarget.digest === current.digest;
        report(comparison, equal ? "V1-Ziel stimmt mit der DP-Meldung überein."
          : ordered ? "V1-Ziel weicht ab. Stationsfolge gleich, Zielprüfsumme verschieden."
            : "V1-Ziel weicht ab. Stationsfolge verschieden.", !equal);
        setText($("comparison-time"), "DP-Meldung (UTC): " + stamp);
      } catch {
        report(comparison, "DP-Meldung nicht vergleichbar.", true);
      }
    }

    compare.addEventListener("click", async () => {
      sync();
      if (!editable() || !checkedTarget || compare.disabled || confirming) return;
      if (!runner || typeof runner.getTarget !== "function" || typeof runner.subscribe !== "function") {
        report(comparison, "Lokale DP-Meldung nicht verfügbar.", true);
        return;
      }
      if (!browser.crypto?.subtle) {
        report(comparison, "Lokales SHA-256 fehlt. Vergleich benötigt einen sicheren Browserkontext.", true);
        return;
      }
      const ticket = checkedTarget;
      report(comparison, "Zielprüfsumme wird lokal berechnet …");
      comparison.focus();
      compare.disabled = true;
      try {
        const bytes = await browser.crypto.subtle.digest("SHA-256", ticket.bytes);
        sync();
        if (checkedTarget !== ticket) return;
        const hash = new Uint8Array(bytes);
        if (hash.length !== 32) throw new Error("Ungültige Prüfsumme.");
        ticket.digest = Array.from(hash, byte => byte.toString(16).padStart(2, "0")).join("");
        setText($("target-digest"), "Vorschau SHA-256: " + ticket.digest);
        renderComparison();
      } catch {
        if (checkedTarget !== ticket) return;
        compare.disabled = false;
        report(comparison, "Lokale Zielprüfung fehlgeschlagen.", true);
      }
    });

    choose.addEventListener("click", () => {
      if (confirming) return;
      sync();
      if (editable()) file.click();
    });
    cancel.addEventListener("click", () => {
      if (confirming) return;
      sync();
      if (!active || !pending) return;
      clearImport();
      updateControls();
      choose.focus();
    });
    file.addEventListener("change", async () => {
      if (confirming) return;
      const selectedFile = file.files?.[0];
      sync();
      if (!selectedFile || !editable()) return;
      clearImport();
      const sizeError = "Die Zuordnungsdatei überschreitet die Grenze von 2 MiB.";
      if (selectedFile.size > model.MAX_BYTES) {
        report(fileStatus, sizeError, true);
        updateControls();
        return;
      }
      const ticket = { plan: map.plan, project: map.project, preview: null };
      pending = ticket;
      report(fileStatus, "Zuordnungsdatei wird lokal gelesen … Die Bearbeitung pausiert bis zur Übernahme oder zum Verwerfen.");
      updateControls();
      cancel.focus();
      let buffer, readError = false;
      try { buffer = await selectedFile.arrayBuffer(); } catch { readError = true; }
      if (pending !== ticket) return;
      sync();
      if (pending !== ticket) return;
      try {
        if (readError) throw new Error("Die lokale Datei konnte nicht gelesen werden.");
        if (buffer.byteLength > model.MAX_BYTES) throw new Error(sizeError);
        const bytes = new Uint8Array(buffer);
        if (bytes.byteLength > model.MAX_BYTES) throw new Error(sizeError);
        ticket.preview = model.decode(bytes, ticket.plan, ticket.project);
        report(fileStatus, "");
        const count = ticket.preview.links.length;
        fileStatus.replaceChildren("Datei „", element("bdi", selectedFile.name),
          `“: ${count} ${count === 1 ? "Bindung" : "Bindungen"}. Die bisherige Zuordnung bleibt bis zur Übernahme unverändert.`);
        renderPairs($("preview-links"), ticket.preview);
      } catch (error) {
        clearImport();
        report(fileStatus, error.message, true);
      }
      const refocus = !pending && document.activeElement === cancel;
      updateControls();
      if (refocus) choose.focus();
    });
    apply.addEventListener("click", () => {
      if (confirming) return;
      sync();
      if (!active || !pending?.preview) return;
      if (dirty && !confirmCurrent("Die ungespeicherten Zuordnungen durch die Importvorschau ersetzen?")) return;
      activate(pending.preview);
      report(status, "Zuordnungsdatei übernommen. Bus- und ST-Entwurf bleiben unverändert.");
      choose.focus();
    });

    function download(doc, message) {
      try {
        const blob = new browser.Blob([model.encode(doc)], { type: "application/json;charset=utf-8" });
        if (blob.size > model.MAX_BYTES) throw new Error("Die Zuordnungsdatei überschreitet die Grenze von 2 MiB.");
        const url = browser.URL.createObjectURL(blob);
        try {
          const link = element("a");
          link.href = url;
          link.download = "sentinel-runner.map.json";
          link.hidden = true;
          root.append(link);
          try { link.click(); } finally { link.remove(); }
        } finally { browser.setTimeout(() => browser.URL.revokeObjectURL(url), 1000); }
        report(status, message);
      } catch (error) { report(status, `Download nicht möglich: ${error.message}`, true); }
    }

    save.addEventListener("click", () => {
      if (confirming) return;
      sync();
      if (editable()) download(map, "Download gestartet. Prüfen Sie, ob die Datei gespeichert wurde.");
    });
    rescue.addEventListener("click", () => {
      if (confirming) return;
      sync();
      if (active || !map || !confirmCurrent("Alten Stand mit ursprünglichem Busplan und ST-Quelltext herunterladen? Er bleibt gesperrt.")) return;
      download(map, "Download des alten Stands gestartet. Die Kanalzuordnung bleibt gesperrt.");
    });

    bus.onDiagnosisPlanChange(sync);
    source.subscribe(sync);
    runner?.subscribe?.(renderComparison);
    sync();
  }

  const api = Object.freeze({ mount });
  if (typeof module === "object" && module.exports) {
    module.exports = api;
  } else {
    window.SentinelRunnerMapPanel = api;
    const start = () => {
      const root = document.getElementById("runner-map");
      if (root) mount(root, window.SentinelRunnerMap, window.SentinelBusPanel, window.SentinelSimulatorSnapshot);
    };
    if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start, { once: true });
    else start();
  }
})();
