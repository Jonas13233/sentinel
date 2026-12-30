// Offline-Busentwurf: gültiges Modell, rohe Eingaben und Dateivorschau bleiben getrennt im RAM.
(() => {
  "use strict";

  const ADDRESS_MAX_LENGTH = 16;
  const PARAMETER_MAX_LENGTH = 8192;
  const RUNNER_NAME = "DP-Runner · ET 200L 0x0017";
  const RUNNER_WARNING = "Keine Hersteller-GSD. Keine Geräteprüfung oder Freigabe.";
  const STALE_SELECTION = "Die Stationsauswahl ist veraltet: Der ursprünglich gewählte Katalogeintrag ist nicht mehr vorhanden. "
    + "Verwerfen Sie die Stationsauswahl und wählen Sie den Typ im Sitzungskatalog erneut.";
  const hex = (value, width) => `0x${value.toString(16).toUpperCase().padStart(width, "0")}`;
  const bytesText = (values) => values.map((value) => hex(value, 2)).join(" ");

  function addressOf(text) {
    const value = text.trim();
    if (text.length > ADDRESS_MAX_LENGTH || !/^[0-9]{1,3}$/.test(value) || Number(value) > 125) {
      throw new Error("Geben Sie eine ganze Dezimaladresse von 0 bis 125 ein.");
    }
    return Number(value);
  }

  function parametersOf(text, count) {
    if (text.length > PARAMETER_MAX_LENGTH) throw new Error("Die Eingabe der Parameterbytes ist zu lang.");
    const tokens = text.trim().split(/\s*,\s*|\s+/, count + 1);
    if (tokens.length !== count) throw new Error(`Genau ${count} Parameterbytes sind erforderlich.`);
    return tokens.map((token, index) => {
      if (!/^(?:[0-9]{1,3}|0x[0-9a-f]{1,2})$/i.test(token) || Number(token) > 255) {
        throw new Error(`Byte ${index + 1}: Erlaubt sind 0–255 oder 0x00–0xFF.`);
      }
      return Number(token);
    });
  }

  function mount(panel, api, browser = panel.ownerDocument.defaultView) {
    const document = panel.ownerDocument;
    const find = (name) => panel.querySelector(`#bus-${name}`);
    const status = find("status");
    const dirty = find("dirty");
    const strand = find("strand");
    const line = find("line");
    const load = find("load");
    const download = find("download");
    const reset = find("reset");
    const fileInput = find("file");
    const fileStatus = find("file-status");
    const fileActions = find("file-actions");
    const fileAccept = find("file-accept");
    const fileCancel = find("file-cancel");
    const addBox = find("add");
    const addRunner = find("add-runner");
    const addAddress = find("add-address");
    const addAccept = find("add-accept");
    const addCancel = find("add-cancel");
    const masterInput = find("master");
    const masterApply = find("master-apply");
    const masterReset = find("master-reset");

    function report(message, error = false) {
      status.dataset.error = String(error);
      status.textContent = message;
    }

    if (!api || api.MAX_BYTES !== 1048576 ||
        !["empty", "validate", "encode", "decode", "addStation", "removeStation"].every((name) => typeof api[name] === "function")) {
      report("Busentwurf nicht verfügbar: Das lokale Planmodell fehlt oder ist nicht kompatibel.", true);
      return undefined;
    }

    let plan = api.empty();
    let basePlan = plan;
    let downloadedPlan = null;
    let pendingFile = null;
    let pendingStation = null;
    let openStation = null;
    let openSlot = null;
    const stationNodes = [];
    const drafts = new Map();
    const diagnosisListeners = new Set();
    let lastDiagnosisPlan = plan;
    let lastDiagnosisBlocked = false;

    function fixedPlan(candidate = plan) {
      return api.isFixed?.(candidate) === true;
    }

    // Nur das Profil des übernommenen Plans melden, auch wenn der Snapshot gesperrt ist.
    function isFixedPlan() {
      return fixedPlan();
    }

    function diagnosisBlocked() {
      return Boolean(drafts.size || pendingStation || pendingFile);
    }

    function getDiagnosisPlan() {
      return diagnosisBlocked() ? null : api.validate(plan);
    }

    function onDiagnosisPlanChange(listener) {
      diagnosisListeners.add(listener);
      return () => diagnosisListeners.delete(listener);
    }

    function updateDiagnosisPlan() {
      const blocked = diagnosisBlocked();
      if (lastDiagnosisPlan === plan && lastDiagnosisBlocked === blocked) return;
      lastDiagnosisPlan = plan;
      lastDiagnosisBlocked = blocked;
      for (const listener of diagnosisListeners) listener();
    }

    function element(tag, text = "", className = "") {
      const node = document.createElement(tag);
      if (text) node.textContent = text;
      if (className) node.className = className;
      return node;
    }

    function button(text, action) {
      const control = element("button", text);
      control.type = "button";
      control.addEventListener("click", action);
      return control;
    }

    function warnBeforeUnload(event) {
      event.preventDefault();
      event.returnValue = true;
    }

    function updateNotice() {
      const raw = Boolean(drafts.size || pendingStation);
      const changed = basePlan !== plan;
      const note = `${plan.stations.length} von 32 Teilnehmern geplant. `
        + (downloadedPlan === plan ? "Download für diesen Stand gestartet; gespeicherte Datei prüfen."
          : changed ? "Busentwurf im Browser geändert." : "Keine lokalen Planänderungen.")
        + (raw ? " Nicht übernommene Eingaben oder Stationsauswahl vorhanden." : "");
      if (dirty.textContent !== note) dirty.textContent = note;
      if (changed || raw) browser?.addEventListener?.("beforeunload", warnBeforeUnload);
      else browser?.removeEventListener?.("beforeunload", warnBeforeUnload);
      updateDiagnosisPlan();
    }

    function clearFile() {
      // Nur den Zustand ändern: Aufrufer veröffentlichen den fertigen Übergang.
      pendingFile = null;
      fileInput.value = "";
      fileStatus.hidden = true;
      fileStatus.replaceChildren();
      fileActions.hidden = true;
      fileAccept.hidden = true;
    }

    function markInput(field, key, initial) {
      clearFile();
      if (field.value === initial) drafts.delete(key);
      else drafts.set(key, { value: field.value, invalid: false });
      field.setAttribute("aria-invalid", "false");
      updateNotice();
    }

    function showInput(field, key, initial) {
      const draft = drafts.get(key);
      field.value = draft?.value ?? initial;
      field.setAttribute("aria-invalid", String(Boolean(draft?.invalid)));
    }

    function rejectInput(field, key, message, blockApply = false) {
      drafts.set(key, { value: field.value, invalid: true, inputError: blockApply ? message : undefined });
      field.setAttribute("aria-invalid", "true");
      updateNotice();
      report(message, true);
      field.focus();
    }

    function watchText(field, key, initial, limit, label) {
      field.maxLength = limit;
      const tooLong = `${label}: Die Eingabe ist zu lang (höchstens ${limit} Zeichen). `
        + "Der bisherige Wert bleibt unverändert. Bearbeiten Sie das Feld erneut, bevor Sie es übernehmen.";
      field.addEventListener("paste", (event) => {
        if (field.disabled) return;
        const text = event.clipboardData?.getData("text/plain");
        const start = field.selectionStart ?? field.value.length;
        const end = field.selectionEnd ?? start;
        // Native maxlength can silently truncate a paste to a valid-looking value.
        if (typeof text === "string" && text.length > limit - (field.value.length - (end - start))) {
          event.preventDefault();
          clearFile();
          rejectInput(field, key, `Einfügen abgelehnt. ${tooLong}`, true);
        }
      });
      field.addEventListener("input", () => {
        if (field.disabled) return;
        if (field.value.length > limit) {
          clearFile();
          showInput(field, key, initial());
          rejectInput(field, key, tooLong, true);
          return;
        }
        markInput(field, key, initial());
      });
    }

    function hasRejectedInput(field, key) {
      const message = drafts.get(key)?.inputError;
      if (!message) return false;
      report(message, true);
      field.focus();
      return true;
    }

    function editReset(field, key, initial) {
      clearFile();
      drafts.delete(key);
      showInput(field, key, initial);
      updateNotice();
      report("Eingabe auf den übernommenen Wert zurückgesetzt.");
      field.focus();
    }

    function applyEdit(field, key, makePlan, redraw, message) {
      if (hasRejectedInput(field, key)) return;
      try {
        plan = api.validate(makePlan(field.value));
      } catch (error) {
        rejectInput(field, key, error.message);
        return;
      }
      clearFile();
      drafts.delete(key);
      redraw();
      updateNotice();
      report(message);
    }

    function amendedStation(id, edit) {
      return { ...plan, stations: plan.stations.map((station) => station.id === id ? { ...station, ...edit } : station) };
    }

    function editorField(field, labelText, key, initial, makePlan, message) {
      const group = element("div", "", "bus-editor-field");
      const label = element("label", labelText);
      label.htmlFor = field.id;
      showInput(field, key, initial);
      if (field.tagName === "SELECT") field.addEventListener("change", () => markInput(field, key, initial));
      else watchText(field, key, () => initial, field.tagName === "TEXTAREA" ? PARAMETER_MAX_LENGTH : ADDRESS_MAX_LENGTH, labelText);
      const actions = element("div", "", "actions");
      const apply = button(`${labelText} übernehmen`, () => applyEdit(field, key, makePlan, () => {
        renderStations();
        panel.querySelector(`#${field.id}`)?.focus();
      }, message));
      apply.id = `${field.id}-apply`;
      const revert = button("Eingabe zurücksetzen", () => editReset(field, key, initial));
      revert.id = `${field.id}-reset`;
      actions.append(apply, revert);
      group.append(label, field, actions);
      return group;
    }

    function slotEditor(station, type, position, current) {
      const select = element("select");
      select.id = "bus-slot-module";
      const empty = element("option", "Leer · Modul entfernen");
      empty.value = "";
      select.append(empty);
      type.modules.forEach((module, index) => {
        const option = element("option", `${index + 1} · ${module.name}`);
        option.value = String(index);
        select.append(option);
      });
      const group = editorField(select, `Steckplatz ${position}`, `${station.id}:slot:${position}`, current ? String(current.module) : "", (value) => {
        const slots = station.slots.filter((slot) => slot.position !== position);
        if (value !== "") slots.push({ position, ident: type.ident, module: Number(value) });
        slots.sort((a, b) => a.position - b.position);
        return amendedStation(station.id, { slots });
      }, `Steckplatz ${position} aktualisiert.`);
      if (current) {
        const config = element("p", "Konfigurationsbytes der aktuellen Belegung: ", "hint");
        config.append(element("code", bytesText(type.modules[current.module].config)));
        group.append(config);
      }
      return group;
    }

    function appendGsdFields(editor, station, type) {
      const slots = new Map(station.slots.map((slot) => [slot.position, slot]));
      const slotList = element("ul", "", "bus-slots");
      slotList.setAttribute("role", "list");
      slotList.setAttribute("aria-label", "Nummerierte Steckplätze");
      for (let position = 1; position <= type.maxModules; position++) {
        const slot = slots.get(position);
        const entry = element("li");
        const tile = button(`Platz ${position}`, () => {
          openSlot = position;
          renderStations();
          find("slot-module").focus();
        });
        tile.id = `bus-slot-${position}`;
        tile.setAttribute("aria-pressed", String(openSlot === position));
        tile.append(element("bdi", slot ? type.modules[slot.module].name : "Leer"));
        entry.append(tile);
        slotList.append(entry);
      }
      editor.append(element("h4", "Steckplätze"), slotList);
      if (openSlot !== null) editor.append(slotEditor(station, type, openSlot, slots.get(openSlot)));

      if (station.parameters.length) {
        const field = element("textarea");
        field.id = "bus-parameters";
        field.rows = 3;
        field.spellcheck = false;
        field.setAttribute("aria-describedby", "bus-parameters-help");
        const group = editorField(field, "Parameterbytes", `${station.id}:parameters`, bytesText(station.parameters),
          (value) => amendedStation(station.id, { parameters: parametersOf(value, station.parameters.length) }), "Parameterbytes übernommen.");
        const help = element("p", `Genau ${station.parameters.length} Bytes, dezimal oder mit 0x-Präfix, durch Leerzeichen oder Kommas getrennt.`, "hint");
        help.id = "bus-parameters-help";
        group.append(help);
        editor.append(group);
      } else {
        editor.append(element("p", "Dieser Typ hat keine stationseigenen Parameterbytes.", "hint"));
      }
    }

    function stationEditor(station, type, fixed) {
      const editor = element("div", "", "bus-station-editor");
      editor.id = `bus-editor-${station.id}`;
      const address = element("input");
      address.id = "bus-station-address";
      address.type = "text";
      address.inputMode = "numeric";
      address.autocomplete = "off";
      address.spellcheck = false;
      editor.append(editorField(address, "Teilnehmeradresse", `${station.id}:address`, String(station.address),
        (value) => amendedStation(station.id, { address: addressOf(value) }), "Teilnehmeradresse übernommen."));
      if (!fixed) appendGsdFields(editor, station, type);
      const controls = element("div", "", "actions");
      const remove = button("Station entfernen", () => removeStation(station, fixed));
      remove.id = "bus-station-remove";
      controls.append(remove);
      editor.append(controls);
      return editor;
    }

    function appendRunnerProfile(card, type) {
      const fields = element("dl", "", "bus-runner-profile");
      const hexBytes = (values) => values.map((value) => hex(value, 2).slice(2)).join(" ");
      const baud = String(type.baud).replace(/\B(?=(\d{3})+(?!\d))/g, "\u202f");
      const byteOrder = type.byteOrder === "little" ? "Little Endian" : type.byteOrder;
      for (const [label, value, code] of [
        ["Offline-Master", String(plan.master)], ["Übertragungsrate", `${baud} Baud`],
        ["Konfiguration (Hex)", hexBytes(type.config), true], ["Parameter (Hex)", hexBytes(type.userPrmData), true],
        ["Eingang", `${type.inputBytes} Byte · I0…I${8 * type.inputBytes - 1}`],
        ["Sollausgang", `${type.outputBytes} Byte · Q0…Q${8 * type.outputBytes - 1}`],
        ["Byte-Reihenfolge", byteOrder], ["Gerätewatchdog", `${type.watchdogMs} ms`],
        ["minTSDR", String(type.minTsdr)],
      ]) {
        const item = element("div");
        const data = element("dd");
        data.append(code ? element("code", value) : value);
        item.append(element("dt", label), data);
        fields.append(item);
      }
      card.append(fields, element("p", RUNNER_WARNING, "hint"));
    }

    function renderStations() {
      for (const row of stationNodes.splice(0)) row.remove();
      find("empty").hidden = plan.stations.length > 0;
      const types = new Map(plan.types.map((type) => [type.ident, type]));
      const fixed = fixedPlan();
      for (const station of plan.stations) {
        const type = types.get(station.ident);
        const row = element("li", "", "bus-node");
        const card = element("div", "", "bus-card");
        const expanded = openStation === station.id;
        const toggle = button(`Adresse ${station.address} · `, () => {
          openStation = openStation === station.id ? null : station.id;
          openSlot = null;
          renderStations();
          find(`station-${station.id}`).focus();
        });
        toggle.id = `bus-station-${station.id}`;
        toggle.className = "bus-station-toggle";
        toggle.setAttribute("aria-expanded", String(expanded));
        if (expanded) toggle.setAttribute("aria-controls", `bus-editor-${station.id}`);
        toggle.append(element("bdi", fixed ? RUNNER_NAME : type.name));
        card.append(toggle);
        if (fixed) {
          appendRunnerProfile(card, type);
        } else {
          const note = `${hex(type.ident, 4)} · ${station.slots.length}/${type.maxModules} Steckplätze belegt`
            + (station.slots.length ? "" : " · Unvollständig (unbestückt)");
          card.append(element("p", note, "hint"));
        }
        if (expanded) card.append(stationEditor(station, type, fixed));
        row.append(card);
        line.append(row);
        stationNodes.push(row);
      }
    }

    function renderMaster() {
      const fixed = fixedPlan();
      find("master-title").textContent = fixed ? "DP-Master · festes Runner-Profil" : "DP-Master · neutrales Offlineprofil";
      find("master-current").textContent = `Adresse ${plan.master}`;
      find("master-editor").hidden = fixed;
      find("master-fixed").hidden = !fixed;
      for (const control of [masterInput, masterApply, masterReset]) control.disabled = fixed;
      showInput(masterInput, "master", String(plan.master));
    }

    function clearAdd() {
      pendingStation = null;
      drafts.delete("add");
      addBox.hidden = true;
      find("add-title").textContent = "Station planen";
      find("add-model").replaceChildren();
      addAddress.value = "";
      addAddress.setAttribute("aria-invalid", "false");
    }

    function removeStation(station, fixed) {
      const removed = fixed ? "nicht übernommenen Eingaben" : "Belegung, Parameterbytes und nicht übernommenen Eingaben";
      if (!browser?.confirm?.(`Station an Adresse ${station.address} samt ${removed} entfernen?`)) {
        report("Entfernen abgebrochen. Der Busentwurf bleibt unverändert.");
        return;
      }
      try {
        plan = api.removeStation(plan, station.id);
      } catch (error) {
        report(error.message, true);
        return;
      }
      clearFile();
      for (const key of drafts.keys()) if (key.startsWith(`${station.id}:`)) drafts.delete(key);
      openStation = openSlot = null;
      renderMaster();
      renderStations();
      updateNotice();
      const emptiedRunner = fixed && !plan.stations.length;
      report(`Station an Adresse ${station.address} entfernt.`
        + (emptiedRunner ? " Ein leerer Entwurf mit Masteradresse 2 ist geöffnet." : ""));
      const firstStation = find(`station-${plan.stations[0]?.id}`);
      (firstStation || (emptiedRunner ? addRunner : masterInput)).focus();
    }

    function replacePlan(next, message) {
      clearFile();
      clearAdd();
      drafts.clear();
      plan = basePlan = next;
      downloadedPlan = null;
      openStation = openSlot = null;
      strand.open = true;
      renderMaster();
      renderStations();
      updateNotice();
      report(message);
      (fixedPlan() ? find(`station-${plan.stations[0].id}`) : masterInput).focus();
    }

    function showStaleSelection() {
      report(STALE_SELECTION, true);
      addCancel.focus();
    }

    function selectionCurrent() {
      return pendingStation.fixed || pendingStation.isCurrent();
    }

    function hasPendingStation() {
      if (!pendingStation) return false;
      if (!selectionCurrent()) showStaleSelection();
      else {
        report("Eine Station ist bereits ausgewählt. Übernehmen oder verwerfen Sie diese Auswahl zuerst.", true);
        addAddress.focus();
      }
      return true;
    }

    function beginStation(selection, name, note) {
      clearFile();
      pendingStation = selection;
      find("add-title").textContent = selection.fixed ? "Runner-Station planen" : "Station planen";
      find("add-model").replaceChildren(element("bdi", name), note);
      addBox.hidden = false;
      updateNotice();
      report("Die Station ist ausgewählt. Geben Sie die Teilnehmeradresse ein und bestätigen Sie die Übernahme.");
      addAddress.focus();
    }

    function rejectGsdInRunner() {
      if (!fixedPlan()) return false;
      report("GSD-Stationen und das Runner-Profil dürfen nicht gemischt werden. Verwenden Sie einen separaten GSD-Entwurf.", true);
      status.focus();
      return true;
    }

    function rejectRunnerInGsd() {
      if (fixedPlan()) return false;
      if (plan.stations.length) {
        report("Das Runner-Profil kann nicht mit GSD-Stationen gemischt werden. Verwenden Sie einen separaten leeren Entwurf mit Master 2.", true);
        status.focus();
      } else if (drafts.has("master")) {
        report("Übernehmen oder verwerfen Sie zuerst die offene Eingabe der Masteradresse. Das Runner-Profil benötigt Master 2.", true);
        masterInput.focus();
      } else if (plan.master !== 2) {
        report("Das Runner-Profil benötigt Masteradresse 2. Stellen Sie diese im leeren Entwurf ausdrücklich ein.", true);
        masterInput.focus();
      } else {
        return false;
      }
      return true;
    }

    function planRunnerStation() {
      strand.open = true;
      if (hasPendingStation() || rejectRunnerInGsd()) return;
      beginStation({ fixed: true }, RUNNER_NAME, ` · ${RUNNER_WARNING}`);
    }

    function planStation(model, isCurrent) {
      strand.open = true;
      if (rejectGsdInRunner() || hasPendingStation()) return;
      if (typeof isCurrent !== "function" || !isCurrent()) {
        report("Dieser Gerätetyp ist nicht mehr im Sitzungskatalog. Wählen Sie einen aktuellen Eintrag.", true);
        status.focus();
        return;
      }
      if (!model.modular || !Number.isInteger(model.maxModules) || model.maxModules < 1 || model.maxModules > 64) {
        report("Der Busentwurf unterstützt nur modulare GSD-Modelle mit 1–64 Steckplätzen.", true);
        status.focus();
        return;
      }
      beginStation({ fixed: false, model, isCurrent }, model.name, ` · ${hex(model.ident, 4)}`);
    }

    function reportFile(file, message, error = false) {
      fileStatus.hidden = false;
      fileStatus.dataset.error = String(error);
      fileStatus.replaceChildren("Datei „", element("bdi", file.name), `“: ${message}`);
    }

    async function readFile(file) {
      clearFile();
      if (!file) {
        updateDiagnosisPlan();
        return;
      }
      const candidate = { plan: null };
      pendingFile = candidate;
      fileActions.hidden = false;
      updateDiagnosisPlan();
      if (!/\.json$/i.test(file.name)) {
        reportFile(file, "Erwartet wird eine Busentwurf-Datei mit der Endung .json.", true);
        return;
      }
      if (!Number.isSafeInteger(file.size) || file.size < 0 || file.size > api.MAX_BYTES) {
        reportFile(file, "Ungültige Dateigröße oder größer als 1 MiB (1.048.576 Bytes).", true);
        return;
      }
      reportFile(file, "Wird lokal gelesen und geprüft …");
      let bytes;
      try {
        const buffer = await file.arrayBuffer();
        if (pendingFile !== candidate) return;
        if (Object.prototype.toString.call(buffer) !== "[object ArrayBuffer]") {
          reportFile(file, "Der Browser hat keine Dateibytes geliefert.", true);
          return;
        }
        bytes = new Uint8Array(buffer);
      } catch {
        if (pendingFile === candidate) reportFile(file, "Der Browser konnte die Datei nicht lesen.", true);
        return;
      }
      if (bytes.byteLength > api.MAX_BYTES) {
        reportFile(file, "Die gelesenen Daten überschreiten 1 MiB (1.048.576 Bytes).", true);
        return;
      }
      try {
        candidate.plan = api.decode(bytes);
      } catch (error) {
        reportFile(file, error.message, true);
        return;
      }
      const profile = fixedPlan(candidate.plan) ? `Festes Planprofil (Version 2): ${RUNNER_NAME}. ${RUNNER_WARNING} ` : "";
      reportFile(file, `Struktur geprüft: ${candidate.plan.stations.length} Teilnehmer, Masteradresse ${candidate.plan.master}. `
        + profile + "Erst die Übernahme ersetzt den aktuellen Entwurf einschließlich aller nicht übernommenen Eingaben.");
      fileAccept.hidden = false;
    }

    function revealOpenInput() {
      const message = "Bitte übernehmen oder verwerfen Sie offene Eingaben und die Stationsauswahl vor dem Download.";
      strand.open = true;
      const keys = [...drafts.keys()];
      for (const station of plan.stations) {
        const key = keys.find((candidate) => candidate.startsWith(`${station.id}:`));
        if (!key) continue;
        const [, kind, slot] = key.split(":");
        const position = kind === "slot" ? Number(slot) : null;
        if (openStation !== station.id || (position !== null && openSlot !== position)) {
          openStation = station.id;
          openSlot = position;
          renderStations();
        }
        const [label, field] = kind === "slot" ? [`Steckplatz ${position}`, "slot-module"]
          : kind === "address" ? ["Teilnehmeradresse", "station-address"] : ["Parameterbytes", "parameters"];
        report(`${message} Station an Adresse ${station.address}: ${label}.`, true);
        find(field).focus();
        return;
      }
      if (drafts.has("master")) {
        report(`${message} DP-Master: Masteradresse (aktuell ${plan.master}).`, true);
        masterInput.focus();
      } else if (pendingStation && selectionCurrent()) {
        const type = pendingStation.fixed ? RUNNER_NAME : `Typ ${hex(pendingStation.model.ident, 4)}`;
        report(`${message} Offene Stationsauswahl: Teilnehmeradresse für ${type}.`, true);
        addAddress.focus();
      } else if (pendingStation) {
        report(`${message} ${STALE_SELECTION}`, true);
        addCancel.focus();
      } else {
        report(message, true);
        status.focus();
      }
    }

    load.addEventListener("click", () => {
      clearFile();
      updateDiagnosisPlan();
      fileInput.click();
    });
    fileInput.addEventListener("change", () => void readFile(fileInput.files?.[0]));
    fileCancel.addEventListener("click", () => {
      clearFile();
      updateDiagnosisPlan();
      report("Dateiauswahl verworfen. Der Busentwurf bleibt unverändert.");
      load.focus();
    });
    fileAccept.addEventListener("click", () => {
      if (pendingFile?.plan) replacePlan(pendingFile.plan, "Busentwurf aus der Datei übernommen. Der Sitzungskatalog bleibt unverändert.");
    });
    download.addEventListener("click", () => {
      if (drafts.size || pendingStation) {
        revealOpenInput();
        return;
      }
      clearFile();
      updateDiagnosisPlan();
      let url;
      try {
        const json = api.encode(plan);
        const blob = new browser.Blob([json], { type: "application/json;charset=utf-8" });
        if (blob.size > api.MAX_BYTES) {
          report("Der UTF-8-Download würde 1 MiB (1.048.576 Bytes) überschreiten.", true);
          return;
        }
        url = browser.URL.createObjectURL(blob);
        const link = element("a");
        link.href = url;
        link.download = "sentinel-dp-plan.json";
        link.click();
        // Der Browser meldet nicht, ob der Nutzer den angeforderten Download wirklich speichert.
        downloadedPlan = plan;
        updateNotice();
        report("JSON-Download gestartet. Prüfen Sie, ob der Browser die Datei gespeichert hat.");
      } catch {
        report("Der JSON-Download konnte nicht gestartet werden.", true);
      } finally {
        if (url) browser.setTimeout(() => browser.URL.revokeObjectURL(url), 1000);
      }
    });
    reset.addEventListener("click", () => {
      if ((plan.stations.length || plan.master !== 2 || drafts.size || pendingStation) &&
          !browser?.confirm?.("Den aktuellen Busentwurf samt nicht übernommenen Eingaben verwerfen?")) {
        report("Verwerfen abgebrochen. Der Busentwurf bleibt unverändert.");
        return;
      }
      replacePlan(api.empty(), "Busentwurf verworfen. Ein leerer Entwurf ist geöffnet.");
    });
    watchText(masterInput, "master", () => String(plan.master), ADDRESS_MAX_LENGTH, "Masteradresse");
    masterReset.addEventListener("click", () => {
      if (!fixedPlan()) editReset(masterInput, "master", String(plan.master));
    });
    masterApply.addEventListener("click", () => {
      if (fixedPlan()) return;
      applyEdit(masterInput, "master", (value) => ({ ...plan, master: addressOf(value) }),
        renderMaster, "Masteradresse übernommen.");
    });
    if (addRunner && typeof api.addFixedStation === "function" && typeof api.isFixed === "function") {
      addRunner.disabled = false;
      addRunner.addEventListener("click", planRunnerStation);
    }
    watchText(addAddress, "add", () => "", ADDRESS_MAX_LENGTH, "Teilnehmeradresse");
    addCancel.addEventListener("click", () => {
      if (!pendingStation) return;
      const focus = pendingStation.fixed ? addRunner : status;
      clearFile();
      clearAdd();
      updateNotice();
      report("Stationsauswahl verworfen. Der Busentwurf bleibt unverändert.");
      focus.focus();
    });
    addAccept.addEventListener("click", () => {
      if (!pendingStation) return;
      if (!selectionCurrent()) {
        showStaleSelection();
        return;
      }
      const fixed = pendingStation.fixed;
      if ((fixed ? rejectRunnerInGsd() : rejectGsdInRunner()) || hasRejectedInput(addAddress, "add")) return;
      let address;
      try {
        address = addressOf(addAddress.value);
        if (address === plan.master) throw new Error(`Adresse ${address} ist für den Offline-Master reserviert.`);
        if (plan.stations.some((station) => station.address === address)) {
          throw new Error(`Adresse ${address} ist bereits an eine Station vergeben.`);
        }
      } catch (error) {
        rejectInput(addAddress, "add", error.message);
        return;
      }
      addAddress.setAttribute("aria-invalid", "false");
      try {
        plan = fixed ? api.addFixedStation(plan, address) : api.addStation(plan, pendingStation.model, address);
      } catch (error) {
        report(error.message, true);
        addAccept.focus();
        return;
      }
      clearFile();
      clearAdd();
      openStation = plan.stations.find((station) => station.address === address).id;
      openSlot = null;
      renderMaster();
      renderStations();
      updateNotice();
      report(`Station an Adresse ${address} übernommen. `
        + (fixed ? "Die Werte stammen aus dem festen Runner-Profil." : "Bestücken Sie die Steckplätze im Entwurf."));
      find(`station-${openStation}`).focus();
    });

    clearFile();
    clearAdd();
    renderMaster();
    renderStations();
    updateNotice();
    for (const control of [load, download, reset]) control.disabled = false;
    function compareType(model) {
      if (diagnosisBlocked()) return null;
      return api.compareType(plan, model);
    }

    return { planStation, getDiagnosisPlan, isFixedPlan, onDiagnosisPlanChange, compareType };
  }

  if (typeof module === "object" && module.exports) {
    module.exports = { mount };
  } else {
    const panel = document.getElementById("bus-plan");
    window.SentinelBusPanel = { mount, ...(panel ? mount(panel, window.SentinelBusPlan, window) : undefined) };
  }
})();
