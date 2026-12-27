(() => {
  "use strict";

  const types = { lamp: "Lampe", display: "Textanzeige", chart: "Diagramm", button: "Taster", input: "Eingangstaster" };
  const mounted = new WeakMap();
  const limit = 64;
  const focusOutset = 5; // Outline und Abstand aus :focus-visible.
  const signal = ({ address, port, bit }) => `S${address}.${port}${bit}`;
  const bool = (value) => value === undefined ? "Unbekannt" : value ? "TRUE" : "FALSE";
  const validReadId = (id) => Number.isSafeInteger(id) && id > 0;
  const word = (mask) => Number.isInteger(mask) && mask >= 0 && mask <= 0xffff;

  function readImage(snapshot) {
    const { project, stations, mode, readId, receivedAt, runEpoch, error } = snapshot ?? {};
    if (!Array.isArray(project?.addresses) || project.addresses.length === 0 || error
        || !Array.isArray(stations) || stations.length !== project.addresses.length
        || (mode !== "RUN" && mode !== "STOP") || !validReadId(readId)
        || !Number.isSafeInteger(receivedAt) || receivedAt < 0
        || typeof runEpoch !== "string" || runEpoch.length !== 32 || /[^0-9a-f]/.test(runEpoch)) return null;
    const missing = new Set(project.addresses);
    const masks = new Map();
    for (const row of stations) {
      if (!row || !missing.delete(row.address) || !word(row.inputs) || !word(row.outputs)) return null;
      masks.set(row.address, [row.inputs, row.outputs]);
    }
    return { project, mode, readId, receivedAt, runEpoch, masks };
  }

  function sameImage(a, b, model) {
    return a.mode === b.mode && a.receivedAt === b.receivedAt && a.runEpoch === b.runEpoch
      && model.sameProject(a.project, b.project) && a.masks.size === b.masks.size
      && [...a.masks].every(([address, [inputs, outputs]]) => {
        const other = b.masks.get(address);
        return other?.[0] === inputs && other[1] === outputs;
      });
  }

  function valueOf(image, symbol) {
    const mask = image?.masks.get(symbol.address)?.[symbol.port === "I" ? 0 : 1];
    return mask === undefined ? undefined : (mask & (1 << symbol.bit)) !== 0;
  }

  function mount(root, model, source, browser) {
    if (!root || !model || typeof source?.get !== "function" || typeof source.subscribe !== "function" || !browser?.document) return null;
    if (mounted.has(root)) return mounted.get(root);
    const doc = browser.document;
    const timeFormat = new Intl.DateTimeFormat("de-DE", {
      year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit", fractionalSecondDigits: 3,
    });
    const element = (tag, text, id, className) => {
      const node = doc.createElement(tag);
      if (text) node.textContent = text;
      if (id) node.id = id;
      if (className) node.className = className;
      return node;
    };
    const setText = (node, text) => { if (node.textContent !== text) node.textContent = text; };
    const button = (text, id) => {
      const node = element("button", text, id);
      node.type = "button";
      return node;
    };
    const status = (id) => {
      const node = element("p", "", id, "hmi-note");
      node.setAttribute("role", "status");
      return node;
    };
    const label = (text, input) => {
      const node = element("label", text);
      node.htmlFor = input.id;
      return node;
    };
    const select = (id, entries) => {
      const node = element("select", "", id);
      for (const [value, text] of entries) {
        const option = element("option", text);
        option.value = value;
        node.append(option);
      }
      return node;
    };
    const scroll = (grid, description) => {
      const node = element("div", "", "", "hmi-scroll");
      if (description) {
        node.tabIndex = 0;
        node.setAttribute("role", "region");
        node.setAttribute("aria-label", description);
      }
      node.append(grid);
      return node;
    };
    const svgNode = (tag, attrs = {}) => {
      const node = doc.createElementNS("http://www.w3.org/2000/svg", tag);
      for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
      return node;
    };

    let picture = null;
    let importedBaseline = null;
    let pictureDirty = false;
    let view = "view";
    let selected = null;
    let originalFields = null;
    let roving = 0;
    let pending = null;
    let latest = null;
    let latestImage = null;
    let seenId = 0;
    let downloadUrl = null;
    let warning = false;
    let destroyed = false;
    const tracks = new Map();
    const cards = [];
    let symbols = new Map();

    const newButton = button("Neues Bild", "hmi-new");
    const viewButton = button("Bedienen", "hmi-mode-view");
    const editButton = button("Bearbeiten", "hmi-mode-edit");
    const downloadButton = button("Bilddatei herunterladen", "hmi-export");
    const file = element("input", "", "hmi-import-file");
    file.type = "file";
    file.accept = ".json,application/json";
    const toolbar = element("div", "", "", "hmi-toolbar");
    const modes = element("div", "", "", "hmi-toolbar");
    modes.setAttribute("role", "group");
    modes.setAttribute("aria-label", "HMI-Ansicht");
    modes.append(viewButton, editButton);
    toolbar.append(newButton, modes, downloadButton);

    const fileBox = element("div", "", "", "hmi-file");
    const fileField = element("div", "", "", "hmi-file-field");
    fileField.append(label("HMI-Bilddatei auswählen", file), file);
    const fileStatus = status("hmi-import-status");
    const preview = element("section", "", "hmi-import-preview", "hmi-preview");
    const previewTitle = element("h3", "Importvorschau · Layout ohne Werte", "hmi-import-title");
    preview.setAttribute("aria-labelledby", previewTitle.id);
    const previewSummary = element("p", "", "hmi-import-summary", "hmi-note");
    const previewBinding = element("p", "", "hmi-import-binding", "hmi-note");
    const previewGrid = element("div", "", "hmi-import-grid", "hmi-picture-grid");
    preview.append(previewTitle, previewSummary, previewBinding, scroll(previewGrid, "Raster der Importvorschau"));
    const fileActions = element("div", "", "", "hmi-toolbar");
    const take = button("Bild übernehmen", "hmi-import-accept");
    const cancelFile = button("Import abbrechen", "hmi-import-cancel");
    fileActions.append(take, cancelFile);
    fileBox.append(fileField, fileStatus, preview, fileActions);

    const feedback = status("hmi-message");
    const dirtyText = element("p", "", "hmi-file-state", "hmi-note");
    const binding = status("hmi-binding");
    const operation = element("section", "", "hmi-view");
    const operationTitle = element("h3", "Bedienansicht", "hmi-view-title");
    operation.setAttribute("aria-labelledby", operationTitle.id);
    const runtime = element("p", "", "hmi-runtime", "hmi-runtime");
    const grid = element("div", "", "hmi-view-grid", "hmi-picture-grid");
    const empty = element("p", "", "hmi-empty", "hmi-note");
    const pictureScroll = scroll(grid, "Raster der Bedienansicht");
    operation.append(operationTitle, runtime, empty, pictureScroll);

    const editor = element("section", "", "hmi-editor");
    const editorTitle = element("h3", "Entwurfsansicht", "hmi-editor-title");
    editor.setAttribute("aria-labelledby", editorTitle.id);
    const editorHint = element("p", "Ein freies Feld startet ein neues Element, ein belegtes öffnet dessen Formular unter dem Raster. Pfeiltasten bewegen den Rasterfokus; Eingabe oder Leertaste wählt das Feld.", "hmi-grid-help", "hmi-note");
    const positions = element("div", "", "hmi-edit-grid", "hmi-edit-grid");
    positions.setAttribute("role", "group");
    positions.setAttribute("aria-label", "Positionsraster: vier Spalten, acht Zeilen");
    positions.setAttribute("aria-describedby", editorHint.id);
    const add = button("Element hinzufügen", "hmi-add");
    const form = element("form", "", "hmi-form", "hmi-form");
    form.noValidate = true;
    const formTitle = element("h4", "", "hmi-form-title");
    form.setAttribute("aria-labelledby", formTitle.id);
    const typeInput = select("hmi-type", Object.entries(types));
    const labelInput = element("input", "", "hmi-label");
    labelInput.type = "text";
    labelInput.autocomplete = "off";
    labelInput.setAttribute("aria-describedby", "hmi-label-help");
    const labelHint = element("small", "1–48 Zeichen, ohne Steuerzeichen.", "hmi-label-help", "hmi-note");
    const pointInput = select("hmi-point", []);
    const xInput = select("hmi-x", Array.from({ length: 4 }, (_, i) => [i, String(i + 1)]));
    const yInput = select("hmi-y", Array.from({ length: 8 }, (_, i) => [i, String(i + 1)]));
    const fields = element("div", "", "", "hmi-fields");
    const field = (text, input, hint) => {
      const node = element("div");
      node.append(label(text, input), input);
      if (hint) node.append(hint);
      return node;
    };
    const pointField = field("BOOL-Signal", pointInput);
    const localHint = element("p", "Lokale Tasterfunktion: Verläufe leeren. Keine Simulatoraktion.", "hmi-button-function", "hmi-note");
    fields.append(field("Typ", typeInput), field("Beschriftung", labelInput, labelHint), pointField,
      field("Spalte", xInput), field("Zeile", yInput));
    const formActions = element("div", "", "", "hmi-toolbar");
    const apply = button("Element hinzufügen", "hmi-apply");
    apply.type = "submit";
    const remove = button("Element löschen", "hmi-delete");
    const cancel = button("Bearbeitung schließen", "hmi-item-cancel");
    formActions.append(apply, remove, cancel);
    const formStatus = status("hmi-form-status");
    form.append(formTitle, fields, localHint, formActions, formStatus);
    const editorScroll = scroll(positions);
    editor.append(editorTitle, editorHint, add, editorScroll, form);

    const cells = Array.from({ length: 32 }, (_, i) => {
      const x = i % 4;
      const y = Math.floor(i / 4);
      const cell = button("", `hmi-cell-${x}-${y}`);
      cell.dataset.x = x;
      cell.dataset.y = y;
      cell.addEventListener("focus", () => {
        setRoving(i);
        revealGridCell(cell);
      });
      cell.addEventListener("click", () => {
        const item = picture?.items.find((entry) => entry.x === x && entry.y === y);
        selectCell(x, y, item, false);
      });
      cell.addEventListener("keydown", (event) => {
        const nextX = event.key === "ArrowLeft" ? x - 1 : event.key === "ArrowRight" ? x + 1 : x;
        const nextY = event.key === "ArrowUp" ? y - 1 : event.key === "ArrowDown" ? y + 1 : y;
        if (nextX === x && nextY === y) return;
        event.preventDefault();
        sync();
        if (nextX >= 0 && nextX < 4 && nextY >= 0 && nextY < 8) focusGridCell(cells[nextY * 4 + nextX]);
      });
      positions.append(cell);
      return cell;
    });

    const operator = typeof source.setInput === "function";
    root.replaceChildren(
      element("p", operator
        ? "Eingangstaster setzen simulierte Vorgaben dauerhaft auf EIN oder AUS. Keine Anlagenbedienung."
        : "Lokales Bild für den Simulator. Eingangstaster sind hier gesperrt. Verläufe leeren wirkt nur im Browser.", "", "hmi-note"),
      toolbar, dirtyText, fileBox, feedback, binding, operation, editor,
    );

    function setRoving(index) {
      roving = index;
      cells.forEach((cell, i) => { cell.tabIndex = i === roving ? 0 : -1; });
    }

    function revealGridCell(cell) {
      if (!editorScroll.clientWidth) return;
      const rect = cell.getBoundingClientRect();
      const left = editorScroll.getBoundingClientRect().left + editorScroll.clientLeft;
      const before = rect.left - left - focusOutset;
      const after = rect.right - left - editorScroll.clientWidth + focusOutset;
      // Nur den internen horizontalen Ausschnitt verschieben, nicht die Seite.
      if (before < 0) editorScroll.scrollLeft += Math.floor(before);
      else if (after > 0) editorScroll.scrollLeft += Math.ceil(after);
    }

    function focusGridCell(cell) {
      cell.focus({ preventScroll: true });
      const height = doc.documentElement?.clientHeight;
      if (!height) return;
      const rect = cell.getBoundingClientRect();
      const above = rect.top - focusOutset;
      const below = rect.bottom + focusOutset - height;
      // Äußerer Bildlauf nur vertikal und nur, wenn die Zeile nicht sichtbar ist.
      if (above < 0 && below <= 0) browser.scrollBy({ top: above, behavior: "instant" });
      else if (below > 0 && above >= 0) browser.scrollBy({ top: below, behavior: "instant" });
    }

    function useFields() {
      return {
        type: typeInput.value,
        label: labelInput.value,
        point: typeInput.value === "button" ? null : pointInput.value,
        x: Number(xInput.value),
        y: Number(yInput.value),
      };
    }

    const formDirty = () => originalFields !== null && originalFields !== JSON.stringify(useFields());

    function beforeUnload(event) {
      event.preventDefault();
      event.returnValue = true;
    }

    function showDirty() {
      const editing = formDirty();
      const next = pictureDirty || editing;
      if (warning !== next) {
        warning = next;
        if (warning) browser.addEventListener("beforeunload", beforeUnload);
        else browser.removeEventListener("beforeunload", beforeUnload);
      }
      setText(dirtyText, !picture ? "Bilddateien werden nur auf Anforderung gelesen oder heruntergeladen."
        : (pictureDirty ? "Bild ohne bestätigten Dateistand (ein Download bestätigt kein Speichern)."
          : "Bild unverändert seit der Dateiübernahme.") + (editing ? " Im Formular stehen noch nicht übernommene Änderungen." : ""));
    }

    function confirmDiscard(text) {
      try {
        return typeof browser.confirm === "function" && browser.confirm(text);
      } finally {
        // Während des Dialogs kann die Frist ablaufen, ohne dass der Timer schon lief.
        sync();
      }
    }

    const allowFormDiscard = () => !formDirty() || confirmDiscard("Nicht übernommene Änderungen am Element verwerfen?");
    const allowReplace = () => !(pictureDirty || formDirty())
      || confirmDiscard("Das aktuelle HMI-Bild und noch nicht übernommene Bearbeitungen verwerfen?");

    function clearFile(message = "") {
      pending = null;
      file.value = "";
      preview.hidden = true;
      previewGrid.replaceChildren();
      fileActions.hidden = true;
      take.hidden = true;
      setText(fileStatus, message);
      if (operator) sync();
    }

    function cancelPending() {
      if (pending) clearFile("HMI-Import abgebrochen.");
    }

    function bindingMatches(target) {
      return !!target && !latest?.error && model.sameProject(target.project, latest?.project);
    }

    function refreshBinding() {
      const matches = bindingMatches(picture);
      const image = matches ? latestImage : null;
      setText(binding, !picture ? (latest?.project && !latest?.error
        ? "Neues Bild kann an den aktuellen symbolischen ST-Entwurf gebunden werden."
        : "Neues Bild benötigt einen gültigen symbolischen ST-Entwurf mit mindestens einem Symbol.")
        : !latest?.project || latest.error ? "Kein gültiger symbolischer ST-Entwurf verfügbar. Keine Livewerte."
          : !matches ? "Das Bild gehört zu einem anderen ST-Projekt. Bearbeitung möglich, keine Livewerte."
            : image ? "ST-Projekt stimmt inhaltlich überein. Frisches, bestätigtes Simulatorabbild."
              : "ST-Projekt stimmt inhaltlich überein. Kein frisches, gültiges Simulatorabbild; keine Livewerte.");
      setText(runtime, operator && !image ? "Keine bestätigten Werte für das Bild. Betriebsart siehe Kopfzeile."
        : `Simulator-Betriebsart: ${image ? image.mode : "unbekannt"}. Lokale Tasterfunktion „Verläufe leeren“ unabhängig davon.`);
      if (pending?.picture) setText(previewBinding, bindingMatches(pending.picture)
        ? "Der aktuelle ST-Entwurf stimmt mit der Projektbindung überein."
        : "Keine Übereinstimmung mit einem gültigen aktuellen ST-Entwurf. Das Bild kann ohne Livewerte übernommen werden.");
      return image;
    }

    function reconcileTracks() {
      const points = new Set(picture.items.filter((item) => item.type === "chart").map((item) => item.point));
      for (const point of tracks.keys()) if (!points.has(point)) tracks.delete(point);
      for (const point of points) if (!tracks.has(point)) tracks.set(point, { samples: [], interrupted: false });
    }

    function record(image, fresh) {
      for (const [point, track] of tracks) {
        const previous = track.samples.at(-1);
        if (!image) {
          if (previous) track.interrupted = true;
          continue;
        }
        if (!fresh) continue;
        const value = valueOf(image, symbols.get(point));
        if (value === undefined) {
          if (previous) track.interrupted = true;
          continue;
        }
        const { readId, receivedAt, mode, runEpoch } = image;
        const breaks = [];
        if (previous) {
          if (track.interrupted || readId !== previous.readId + 1) breaks.push("fehlende oder ungültige Beobachtung");
          if (receivedAt < previous.receivedAt) breaks.push("Empfangszeit gesunken");
          if (mode !== previous.mode) breaks.push(`Betriebsart ${previous.mode} → ${mode}`);
          if (runEpoch !== previous.runEpoch) breaks.push("Simulator-Epoche gewechselt");
        }
        track.samples.push({ readId, receivedAt, mode, runEpoch, value, breaks });
        if (track.samples.length > limit) track.samples.shift();
        track.interrupted = false;
      }
    }

    function refreshSnapshot() {
      // Lokaler Getter: prüft die GET-Frist auch dann, wenn der Ablauftimer noch nicht lief.
      try { latest = source.get(); } catch { latest = null; }
      const incoming = readImage(latest);
      const fresh = !!incoming && incoming.readId > seenId;
      if (fresh) latestImage = incoming;
      else if (!incoming || !latestImage || incoming.readId !== seenId || !sameImage(latestImage, incoming, model)) latestImage = null;
      // Auch eine bereits entwertete ID darf durch eine spätere Meldung nicht wieder gültig werden.
      if (validReadId(latest?.readId)) seenId = Math.max(seenId, latest.readId);
      const image = refreshBinding();
      record(image, fresh);
      return image;
    }

    function sync() {
      if (!destroyed) paintValues(refreshSnapshot());
    }

    function sampleTime(ms) {
      const time = element("time");
      const date = new Date(ms);
      if (!Number.isFinite(date.getTime())) return element("span", `${ms} ms seit 01.01.1970 UTC`);
      time.dateTime = date.toISOString();
      time.textContent = timeFormat.format(date);
      return time;
    }

    function createChart(card, item) {
      const chartStatus = element("p", "", `hmi-chart-status-${item.id}`, "hmi-note");
      const chartTime = element("p", "", `hmi-chart-time-${item.id}`, "hmi-note");
      const plot = element("div", "", "", "hmi-plot-frame");
      const axis = element("div", "", "", "hmi-plot-axis");
      axis.setAttribute("aria-hidden", "true");
      axis.append(element("span", "TRUE"), element("span", "FALSE"));
      const svg = svgNode("svg", { id: `hmi-chart-${item.id}`, preserveAspectRatio: "none", focusable: "false", "aria-hidden": "true" });
      svg.classList.add("hmi-plot");
      const plotScroll = scroll(svg, `Diagramm: ${item.label} (ältere Proben links)`);
      plotScroll.classList.add("hmi-plot-scroll");
      plot.append(axis, plotScroll);
      const details = element("details", "", `hmi-chart-details-${item.id}`);
      const summary = element("summary", "Empfangszeiten, Werte und Lücken");
      summary.addEventListener("click", sync);
      details.append(summary);
      const table = element("table", "", "", "hmi-samples");
      // Tabellenstruktur auch bei der Kartenanordnung per CSS erhalten.
      table.setAttribute("role", "table");
      const caption = element("caption", "Ein Punkt je GET-Beobachtung, von alt nach neu. Die Abstände sind keine Zeitachse.", `hmi-chart-caption-${item.id}`);
      table.setAttribute("aria-labelledby", caption.id);
      table.append(caption);
      const header = element("tr");
      header.setAttribute("role", "row");
      for (const name of ["Lokal empfangen", "BOOL", "Modus", "Trennung davor"]) {
        const heading = element("th", name);
        heading.scope = "col";
        heading.setAttribute("role", "columnheader");
        header.append(heading);
      }
      const head = element("thead");
      head.setAttribute("role", "rowgroup");
      head.append(header);
      const body = element("tbody", "", `hmi-chart-samples-${item.id}`);
      body.setAttribute("role", "rowgroup");
      table.append(head, body);
      const tableScroll = scroll(table, "Verlaufstabelle");
      details.append(tableScroll);
      card.append(chartStatus, chartTime, plot, details);
      return { chartStatus, chartTime, plot, plotScroll, svg, tableScroll, body, lastSample: null, hadImage: null };
    }

    function sampleCell(label, value) {
      const cell = element("td");
      cell.setAttribute("role", "cell");
      const compactLabel = element("span", "", "", "hmi-sample-label");
      compactLabel.dataset.label = label;
      compactLabel.setAttribute("aria-hidden", "true");
      cell.append(compactLabel, value);
      return cell;
    }

    function plotViewportLeft(plotScroll) {
      if (!(plotScroll.clientWidth > 0)) return null;
      const rect = plotScroll.getBoundingClientRect?.();
      return Number.isFinite(rect?.left) ? rect.left + (plotScroll.clientLeft ?? 0) : null;
    }

    function sampleX(circle, viewportLeft) {
      const rect = circle?.getBoundingClientRect?.();
      return rect?.right > rect?.left ? (rect.left + rect.right) / 2 - viewportLeft : NaN;
    }

    function plotAnchor(plotScroll, svg, samples) {
      const left = plotViewportLeft(plotScroll);
      if (left === null) return null;
      const retained = new Set(samples.map((sample) => String(sample.readId)));
      // Die SVG-Kinder stehen von links nach rechts.
      for (const circle of svg.children) {
        const id = circle.getAttribute("data-read-id");
        if (!retained.has(id)) continue;
        const x = sampleX(circle, left);
        if (x >= 0 && x < plotScroll.clientWidth) return { id, x };
      }
      return null;
    }

    function paintChart(card, image) {
      const { track, chartStatus, chartTime, plot, plotScroll, svg, tableScroll, body } = card;
      const samples = image ? track.samples : [];
      const last = samples.at(-1) ?? null;
      setText(chartStatus, !image ? "Unterbrochen · keine frischen Werte."
        : !last ? "Noch keine Probe · wartet auf die nächste GET-Beobachtung."
          : `${samples.length} von höchstens ${limit} GET-Beobachtungen · nach Empfangsreihenfolge.`);
      if (card.lastSample === last && card.hadImage === !!image) return;
      const scrollLeft = plotScroll.scrollLeft;
      const anchor = last && scrollLeft ? plotAnchor(plotScroll, svg, samples) : null;
      card.lastSample = last;
      card.hadImage = !!image;
      plot.hidden = !last;
      tableScroll.hidden = !last;
      if (!last) {
        chartTime.replaceChildren();
        svg.replaceChildren();
        body.replaceChildren();
        return;
      }
      chartTime.replaceChildren("Zuletzt lokal empfangen: ", sampleTime(last.receivedAt));
      const ticks = samples.length + samples.slice(1).filter((sample) => sample.breaks.length).length;
      const width = Math.max(96, ticks * 8); // Mindestens 8 CSS-px je Probe oder Trennung.
      svg.setAttribute("viewBox", `0 0 ${width} 60`);
      svg.style.minWidth = `${width}px`;
      const x = (tick) => (tick + .5) * width / ticks;
      const drawing = [15, 45].map((y) => svgNode("line", { x1: 0, x2: width, y1: y, y2: y, class: "hmi-guide" }));
      let tick = 0;
      const previousRows = new Map(Array.from(body.children, (row) => [row.dataset.readId, row]));
      // Beibehaltene Zeilen bleiben Scrollanker, auch wenn alte Proben entfallen.
      for (const [id, row] of previousRows) {
        if (Number(id) >= samples[0].readId) break;
        row.remove();
      }
      samples.forEach((sample, index) => {
        if (index && sample.breaks.length) {
          const split = x(tick++);
          drawing.push(svgNode("line", { x1: split, x2: split, y1: 3, y2: 57, class: "hmi-break" }));
        }
        const id = String(sample.readId);
        drawing.push(svgNode("circle", {
          cx: x(tick++), cy: sample.value ? 15 : 45, r: 2, "data-read-id": id,
          class: sample.value ? "hmi-true" : "hmi-false",
        }));
        if (previousRows.has(id)) return;
        const row = element("tr");
        row.setAttribute("role", "row");
        row.dataset.readId = id;
        row.dataset.break = String(sample.breaks.length > 0);
        row.append(sampleCell("Zeit", sampleTime(sample.receivedAt)), sampleCell("Wert", bool(sample.value)),
          sampleCell("Modus", sample.mode), sampleCell("Trennung davor", sample.breaks.length ? sample.breaks.join("; ") : "—"));
        body.append(row);
      });
      svg.replaceChildren(...drawing);
      if (scrollLeft === 0) plotScroll.scrollLeft = 0;
      else if (anchor) {
        const left = plotViewportLeft(plotScroll);
        if (left === null) return;
        const circle = drawing.find((node) => node.getAttribute("data-read-id") === anchor.id);
        const x = sampleX(circle, left);
        // In RTL ist scrollLeft nach links negativ; der Browser begrenzt es am Rand.
        if (Number.isFinite(x)) plotScroll.scrollLeft += x - anchor.x;
      }
    }

    function paintValues(image) {
      // Bei Polls bleiben die interaktiven Bedienelemente und das ganze Formular im DOM.
      for (const card of cards) {
        const value = valueOf(image, card.symbol);
        const state = value === undefined ? "unknown" : value ? "on" : "off";
        if (card.node.dataset.state !== state) card.node.dataset.state = state;
        const text = card.type === "lamp" && value !== undefined ? (value ? "EIN" : "AUS") : bool(value);
        setText(card.value, text);
        if (card.controls) {
          const enabled = operator && !pending && image && !latest.refreshing && latest.inputs?.includes(card.symbol.name);
          for (const [button, target] of card.controls) button.disabled = !enabled || value === target;
          setText(card.note, !operator ? "Nur im HMI-Dienst bedienbar."
            : pending ? "Import offen." : !image ? "Keine aktuellen Werte."
            : latest.refreshing ? "Abruf läuft."
            : !enabled ? "Keine Eingabefreigabe." : "Bleibt bis zur Änderung gesetzt.");
        }
        if (card.track) paintChart(card, image);
      }
    }

    function clearTrends() {
      if (destroyed || view !== "view") return;
      const image = refreshSnapshot();
      for (const track of tracks.values()) {
        track.samples.length = 0;
        track.interrupted = false;
      }
      paintValues(image);
      setText(feedback, "Lokale HMI-Verläufe geleert. Der Simulator wurde nicht verändert.");
    }

    function inputControls(card, id) {
      const box = element("div", "", "", "hmi-toolbar");
      card.note = element("p", "", `hmi-input-note-${id}`, "hmi-note");
      card.controls = new Map();
      for (const target of [true, false]) {
        const key = target ? "on" : "off";
        const trigger = button(target ? "EIN" : "AUS", `hmi-${key}-${id}`);
        trigger.disabled = true;
        trigger.setAttribute("aria-describedby", `hmi-signal-${id} ${card.note.id}`);
        let held;
        const remember = () => { held = trigger.disabled ? null : latestImage?.readId; };
        trigger.addEventListener("pointerdown", remember);
        trigger.addEventListener("pointercancel", () => { held = null; });
        trigger.addEventListener("keydown", event => {
          if (event.key === " " || event.key === "Enter") remember();
        });
        trigger.addEventListener("click", () => {
          const selectedRead = held === undefined ? latestImage?.readId : held;
          held = undefined;
          if (!operator || destroyed || pending || view !== "view" || !cards.includes(card)) return;
          sync();
          if (trigger.disabled || !latestImage || selectedRead !== latestImage.readId) {
            setText(feedback, "Eingabe nicht gesendet. Aktuellen Stand prüfen.");
            return;
          }
          source.setInput(card.symbol.name, target, selectedRead);
        });
        card.controls.set(trigger, target);
        box.append(trigger);
      }
      card.node.append(box, card.note);
    }

    function tile(item, isPreview, forSymbols) {
      const node = element(isPreview ? "div" : "article", "", isPreview ? `hmi-preview-item-${item.id}` : `hmi-tile-${item.id}`, "hmi-tile");
      node.dataset.type = item.type;
      node.style.gridColumn = String(item.x + 1);
      node.style.gridRow = String(item.y + 1);
      const title = element(isPreview ? "p" : "h4", item.label);
      const description = isPreview ? `${types[item.type]} · Spalte ${item.x + 1}, Zeile ${item.y + 1}` : types[item.type];
      node.append(title, element("p", description, "", "hmi-note"));
      if (item.type === "button") {
        if (isPreview) node.append(element("p", "Lokale Funktion: Verläufe leeren", "", "hmi-note"));
        else {
          const trigger = button(item.label, `hmi-trigger-${item.id}`);
          const action = element("p", "Lokale Funktion: Verläufe leeren", `hmi-action-${item.id}`, "hmi-note");
          trigger.setAttribute("aria-describedby", action.id);
          trigger.addEventListener("click", clearTrends);
          title.remove();
          node.append(trigger, action);
        }
      } else {
        const symbol = forSymbols.get(item.point);
        node.append(element("p", `${symbol.name} · ${signal(symbol)}`, isPreview ? "" : `hmi-signal-${item.id}`, "hmi-signal"));
        if (!isPreview) {
          const value = element("p", "", `hmi-value-${item.id}`, "hmi-value");
          node.append(value);
          const chart = item.type === "chart" ? { ...createChart(node, item), track: tracks.get(item.point) } : {};
          const card = { node, type: item.type, symbol, value, ...chart };
          if (item.type === "input") inputControls(card, item.id);
          cards.push(card);
        }
      }
      return node;
    }

    function rebuildPicture() {
      cards.length = 0;
      grid.replaceChildren(...(picture?.items ?? []).map((item) => tile(item, false, symbols)));
      empty.hidden = !!picture?.items.length;
      pictureScroll.hidden = !empty.hidden;
      setText(empty, picture ? "Dieses Bild enthält noch keine Elemente." : "Noch kein Bild. Erstellen Sie ein neues oder übernehmen Sie eine HMI-Bilddatei.");
    }

    function paintCells() {
      const occupied = new Map(picture.items.map((item) => [item.y * 4 + item.x, item]));
      cells.forEach((cell, i) => {
        const position = `${i % 4 + 1}/${Math.floor(i / 4) + 1}`;
        const item = occupied.get(i);
        setText(cell, item ? `${position} · ${item.label}` : `${position} · frei`);
        cell.setAttribute("aria-label", `Spalte ${i % 4 + 1}, Zeile ${Math.floor(i / 4) + 1}: ${item ? `${types[item.type]} ${item.label}` : "frei"}`);
        cell.setAttribute("aria-pressed", String(selected !== null && (selected.id !== null
          ? item?.id === selected.id : selected.x === i % 4 && selected.y === Math.floor(i / 4))));
      });
      add.disabled = occupied.size === 32;
    }

    function showView() {
      operation.hidden = view !== "view";
      editor.hidden = view !== "edit";
      viewButton.setAttribute("aria-pressed", String(view === "view"));
      editButton.setAttribute("aria-pressed", String(view === "edit"));
      editButton.disabled = !picture;
      downloadButton.disabled = !picture;
      form.hidden = selected === null;
    }

    function showType() {
      const local = typeInput.value === "button";
      pointField.hidden = local;
      pointInput.disabled = local;
      localHint.hidden = !local;
    }

    function loadFields(x, y, item) {
      selected = { id: item?.id ?? null, x, y };
      form.hidden = false;
      typeInput.value = item?.type ?? "lamp";
      labelInput.value = item?.label ?? "";
      pointInput.value = item?.point ?? symbols.keys().next().value;
      xInput.value = String(x);
      yInput.value = String(y);
      originalFields = JSON.stringify(useFields());
      showType();
      setText(formTitle, item ? `Element ${item.id} bearbeiten` : "Neues Element");
      setText(apply, item ? "Änderungen übernehmen" : "Element hinzufügen");
      remove.hidden = !item;
      setText(formStatus, "");
      setRoving(y * 4 + x);
      paintCells();
      showDirty();
    }

    function resetFields() {
      selected = null;
      originalFields = null;
      form.hidden = true;
      setText(formStatus, "");
    }

    function selectCell(x, y, item, focusFields) {
      sync();
      if (view !== "edit" || !picture) return;
      if (selected?.x === x && selected.y === y && selected.id === (item?.id ?? null)) {
        if (focusFields) labelInput.focus();
        return;
      }
      if (!allowFormDiscard()) return;
      cancelPending();
      loadFields(x, y, item);
      if (focusFields) labelInput.focus();
    }

    function changeItems(items) {
      const version = items.some(item => item.type === "input") ? 2 : picture.version;
      const next = model.validate({ ...picture, items, version });
      const dirty = importedBaseline === null || model.encode(next) !== importedBaseline;
      picture = next;
      pictureDirty = dirty;
      reconcileTracks();
      rebuildPicture();
      sync();
    }

    function installPicture(next, baseline, nextView) {
      picture = next;
      importedBaseline = baseline;
      pictureDirty = baseline === null;
      symbols = new Map(picture.project.symbols.map((symbol) => [symbol.name, symbol]));
      const options = select("", [...symbols].map(([name, symbol]) => [name, `${name} · ${signal(symbol)}`]));
      pointInput.replaceChildren(...options.children);
      tracks.clear();
      reconcileTracks();
      resetFields();
      setRoving(0);
      paintCells();
      view = nextView;
      rebuildPicture();
      sync();
      showView();
      showDirty();
    }

    newButton.addEventListener("click", () => {
      sync();
      if (!latest?.project || latest.error) {
        setText(feedback, "Für ein neues Bild ist ein gültiger symbolischer ST-Entwurf erforderlich.");
        return;
      }
      try {
        const next = model.validate({ format: "sentinel-hmi", version: 1, project: latest.project, items: [] });
        if (!allowReplace()) return;
        installPicture(next, null, "edit");
        cancelPending();
        setText(feedback, "Neues Bild an den aktuellen ST-Entwurf gebunden. Wählen Sie ein Rasterfeld oder fügen Sie ein Element hinzu.");
        add.focus();
      } catch (error) {
        setText(feedback, error.message);
      }
    });

    function changeView(next) {
      sync();
      if (next === view || !picture || !allowFormDiscard()) return;
      cancelPending();
      resetFields();
      view = next;
      paintCells();
      showView();
      showDirty();
    }
    viewButton.addEventListener("click", () => changeView("view"));
    editButton.addEventListener("click", () => changeView("edit"));

    add.addEventListener("click", () => {
      const i = cells.findIndex((_, index) => !picture.items.some((item) => item.y * 4 + item.x === index));
      if (i !== -1) selectCell(i % 4, Math.floor(i / 4), null, true);
    });

    function fieldEdited() {
      sync();
      if (!selected) return;
      cancelPending();
      showType();
      setText(formStatus, "");
      showDirty();
    }
    form.addEventListener("input", fieldEdited);
    form.addEventListener("change", fieldEdited);
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      sync();
      if (!selected || view !== "edit") return;
      cancelPending();
      let id = selected.id;
      if (id === null) {
        id = 1;
        while (picture.items.some((item) => item.id === id)) id++;
      }
      const fields = useFields();
      if (picture.items.some((item) => item.id !== id && item.x === fields.x && item.y === fields.y)) {
        setText(formStatus, "Dieses Rasterfeld ist bereits belegt. Wählen Sie eine freie Spalte und Zeile.");
        return;
      }
      try {
        const item = { id, ...fields, label: fields.label.trim() };
        const items = selected.id === null ? [...picture.items, item] : picture.items.map((entry) => entry.id === id ? item : entry);
        changeItems(items);
        const saved = picture.items.find((entry) => entry.id === id);
        loadFields(saved.x, saved.y, saved);
        setText(formStatus, "Element ins lokale Bild übernommen.");
      } catch (error) {
        setText(formStatus, error.message);
      }
    });

    remove.addEventListener("click", () => {
      if (view !== "edit" || selected?.id == null) return;
      const text = formDirty() ? "Element löschen und offene Änderungen daran verwerfen?" : "Dieses Element aus dem HMI-Bild löschen?";
      if (!confirmDiscard(text)) return;
      cancelPending();
      const focusCell = cells[selected.y * 4 + selected.x];
      try {
        changeItems(picture.items.filter((item) => item.id !== selected.id));
        resetFields();
        paintCells();
        showDirty();
        focusGridCell(focusCell);
        setText(feedback, "Element aus dem lokalen Bild gelöscht.");
      } catch (error) {
        setText(formStatus, error.message);
      }
    });
    cancel.addEventListener("click", () => {
      sync();
      if (!selected || !allowFormDiscard()) return;
      cancelPending();
      const focusCell = cells[selected.y * 4 + selected.x];
      resetFields();
      paintCells();
      showDirty();
      focusGridCell(focusCell);
    });

    file.addEventListener("change", async () => {
      sync();
      const selectedFile = file.files?.[0];
      clearFile();
      if (!selectedFile) return;
      if (!Number.isSafeInteger(selectedFile.size) || selectedFile.size < 0 || selectedFile.size > model.MAX_BYTES) {
        setText(fileStatus, "HMI-Bilddatei überschreitet die zulässige Größe (1 MiB) oder hat keine gültige Größenangabe.");
        return;
      }
      const request = {};
      pending = request;
      if (operator) sync();
      fileActions.hidden = false;
      setText(fileStatus, "HMI-Bilddatei wird lokal gelesen …");
      let buffer;
      try {
        buffer = await selectedFile.arrayBuffer();
      } catch {
        if (pending === request) {
          sync();
          clearFile("HMI-Bilddatei konnte nicht lokal gelesen werden.");
        }
        return;
      }
      if (pending !== request) return;
      try {
        request.picture = model.decode(new Uint8Array(buffer));
        const forSymbols = new Map(request.picture.project.symbols.map((symbol) => [symbol.name, symbol]));
        previewGrid.replaceChildren(...request.picture.items.map((item) => tile(item, true, forSymbols)));
        setText(previewSummary, `${selectedFile.name} · ${request.picture.items.length} Elemente · ${request.picture.project.symbols.length} ST-Symbole`);
        sync();
        preview.hidden = false;
        take.hidden = false;
        setText(fileStatus, "Datei gültig. Das aktuelle Bild bleibt bis zur Übernahme unverändert.");
      } catch (error) {
        if (pending === request) {
          sync();
          clearFile(`HMI-Bilddatei nicht eingelesen: ${error.message}`);
        }
      }
    });
    cancelFile.addEventListener("click", () => {
      sync();
      clearFile("HMI-Import abgebrochen.");
      file.focus();
    });
    take.addEventListener("click", () => {
      sync();
      if (!pending?.picture || !allowReplace()) return;
      try {
        const next = pending.picture;
        const baseline = model.encode(next);
        clearFile("HMI-Bild übernommen. Das ST-Projekt wurde nicht verändert.");
        installPicture(next, baseline, "view");
        viewButton.focus();
      } catch (error) {
        setText(fileStatus, `HMI-Bild nicht übernommen: ${error.message}`);
      }
    });

    downloadButton.addEventListener("click", () => {
      sync();
      if (!picture) return;
      cancelPending();
      if (formDirty()) {
        setText(feedback, "Übernehmen oder verwerfen Sie zuerst die offenen Änderungen am Element.");
        return;
      }
      try {
        const json = model.encode(picture);
        if (downloadUrl !== null) browser.URL.revokeObjectURL(downloadUrl);
        downloadUrl = null;
        downloadUrl = browser.URL.createObjectURL(new browser.Blob([json], { type: "application/json;charset=utf-8" }));
        const link = element("a");
        link.href = downloadUrl;
        link.download = "bild.hmi.json";
        link.hidden = true;
        root.append(link);
        try { link.click(); } finally { link.remove(); }
        setText(feedback, "Download angestoßen. Ob die Datei gespeichert wurde, kann der Browser hier nicht bestätigen.");
      } catch {
        setText(feedback, "HMI-Bild konnte nicht zum Download bereitgestellt werden.");
      }
    });

    clearFile();
    showView();
    showDirty();
    rebuildPicture();
    const unsubscribe = source.subscribe(sync);
    const controller = Object.freeze({ destroy() {
      if (destroyed) return;
      destroyed = true;
      if (typeof unsubscribe === "function") unsubscribe();
      if (warning) browser.removeEventListener("beforeunload", beforeUnload);
      if (downloadUrl !== null) browser.URL.revokeObjectURL(downloadUrl);
      pending = null;
      root.replaceChildren();
      mounted.delete(root);
    } });
    mounted.set(root, controller);
    sync();
    return controller;
  }

  const api = Object.freeze({ mount });
  if (typeof module === "object" && module.exports) module.exports = api;
  if (typeof window !== "undefined" && window.document) {
    window.SentinelHMIPanel = api;
    const start = () => {
      if (!window.document.body?.classList.contains("simulator")) return;
      const root = window.document.querySelector("#hmi-panel #hmi-root");
      if (root) mount(root, window.SentinelHMIModel, window.SentinelSimulatorSnapshot, window);
    };
    if (window.document.readyState === "loading") window.document.addEventListener("DOMContentLoaded", start, { once: true });
    else start();
  }
})();
