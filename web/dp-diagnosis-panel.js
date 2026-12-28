// Passive Auswertung: Datei, Plan-Kopie und Ergebnis verbleiben in diesem Panel im RAM.
(() => {
  "use strict";

  const WORK_PER_SLICE = 256;
  const RUNNER_NAME = "DP-Runner · ET 200L";
  const KINDS = { rx: "Antwort aufgezeichnet", timeout: "Timeout", invalid: "Ungültige Antwort", unseen: "Nicht geprüft" };
  const OPEN_INPUT = "Auswertung abgebrochen: Übernehmen oder verwerfen Sie zuerst die offenen Eingaben und Auswahlen im Busentwurf."
    + " Wählen Sie anschließend die Diagnoseaufzeichnung erneut.";
  const hex = (value, width) => value.toString(16).toUpperCase().padStart(width, "0");
  const ident = (value) => value === null ? "—" : `0x${hex(value, 4)}`;
  const masterText = (value) => value === null ? "—" : value === 255 ? "0xFF · nicht zugeordnet" : `Adresse ${value}`;
  const rawStatus = (status) => status.map((byte) => hex(byte, 2)).join(" ");
  const timestamp = (ms) => `${ms} ms`;

  function mount(panel, model, bus, browser = panel.ownerDocument.defaultView) {
    const document = panel.ownerDocument;
    const find = (key) => panel.querySelector(`#dpdiag-${key}`);
    const choose = find("choose");
    const input = find("file");
    const expected = find("expected");
    const proof = find("proof");
    const status = find("status");
    const actions = find("selection-actions");
    const analyze = find("analyze");
    const mixed = find("mixed");
    const draft = browser.SentinelMixedDraft;
    const canCompareMixed = typeof draft?.get === "function" && typeof draft.encode === "function"
      && typeof draft.onChange === "function"
      && typeof model?.analyzeMixedSteps === "function";
    const cancel = find("cancel");
    const result = find("result");
    const time = find("time");
    const timeStatus = find("time-status");
    const prev = find("prev");
    const next = find("next");
    const details = find("details");
    const detailTitle = find("details-title");
    const detailClose = find("details-close");
    const fields = find("fields");
    const historyToggle = find("history-toggle");
    const history = find("history");
    const historyEmpty = find("history-empty");

    function element(tag, text = "", className = "") {
      const node = document.createElement(tag);
      if (text) node.textContent = text;
      if (className) node.className = className;
      return node;
    }

    function report(message, error = false, filename = undefined) {
      status.dataset.error = String(error);
      if (filename === undefined) status.textContent = message;
      else status.replaceChildren("Datei „", element("bdi", filename), `“: ${message}`);
    }

    if (!model || model.MAX_BYTES !== 262144 || typeof model.analyzeSteps !== "function" ||
        typeof bus?.getDiagnosisPlan !== "function" || typeof bus.onDiagnosisPlanChange !== "function") {
      report("Diagnoseaufzeichnung nicht verfügbar: Das lokale Diagnosemodell oder der Busentwurf fehlt.", true);
      return;
    }
    if (typeof browser?.FileReader !== "function") {
      report("Dieser Browser unterstützt kein abbrechbares lokales Lesen von Dateien.", true);
      return;
    }

    let selection = null;
    let comparison = null;
    let typeNames = null;
    let fixedProfile = false;
    let frameIndex = 0;
    let openStation = null;

    function pager(container, label, limit, render, onTurn) {
      const list = element("ul", "", "dpdiag-list");
      const nav = element("div", "", "actions dpdiag-pages");
      const back = element("button", "Vorherige Seite");
      const forward = element("button", "Nächste Seite");
      const position = element("span", "", "hint");
      back.type = forward.type = "button";
      back.setAttribute("aria-label", `${label}: vorherige Seite`);
      forward.setAttribute("aria-label", `${label}: nächste Seite`);
      list.setAttribute("role", "list");
      position.setAttribute("role", "status");
      position.setAttribute("aria-atomic", "true");
      nav.append(back, forward, position);
      container.append(nav, list);
      let items = [];
      let page = 0;

      function redraw() {
        const start = page * limit;
        const pages = Math.ceil(items.length / limit);
        list.replaceChildren(...items.slice(start, start + limit).map(render));
        container.hidden = !items.length;
        nav.hidden = pages <= 1;
        back.disabled = page === 0;
        forward.disabled = page + 1 >= pages;
        position.textContent = pages > 1 ? `Einträge ${start + 1}–${Math.min(start + limit, items.length)} von ${items.length}` : "";
      }

      function turn(offset, button, other) {
        if (button.disabled || !current()) return;
        onTurn?.();
        page += offset;
        redraw();
        if (button.disabled && document.activeElement === button) other.focus();
      }

      back.addEventListener("click", () => turn(-1, back, forward));
      forward.addEventListener("click", () => turn(1, forward, back));
      return (source) => {
        items = source;
        page = 0;
        redraw();
      };
    }

    const showNotes = pager(find("notes"), "Stationshinweise", 8, (note) => element("li", note));
    const showFaults = pager(find("faults"), "Erweiterte Diagnose", 8, (fault) => {
      const entry = element("li", `Referenz ${fault.ref}`);
      if (fixedProfile) {
        entry.append(" · nur Rohreferenz");
      } else {
        entry.append(fault.slot === null ? " · nicht zugeordnet" : ` · Steckplatz ${fault.slot}`);
        if (fault.moduleName !== null) entry.append(" · ", element("bdi", fault.moduleName));
      }
      if (fault.channel !== null) entry.append(` · Kanal ${fault.channel}${fixedProfile ? " (roh)" : ""}`);
      else if (fault.rawChannel !== null) entry.append(` · Kanal-Rohfeld: ${fault.rawChannel} (kein Einzelkanal)`);
      if (fault.direction !== null) entry.append(` · Richtung: ${fault.direction}`);
      if (fault.resolution !== null) entry.append(` · Auflösungscode ${fault.resolution}`);
      if (fault.error !== null) entry.append(` · Fehlercode ${fault.error}`);
      return entry;
    });
    const showEvents = pager(find("events"), "Änderungsverlauf", 10, (event) =>
      element("li", `${timestamp(event.ms)} · Adresse ${event.address}: ${event.text}`));
    const showRows = pager(find("rows"), "Stationsliste", 8, stationItem, closeStation);

    function field(label, ...values) {
      const group = element("div");
      const value = element("dd");
      value.append(...values);
      group.append(element("dt", label), value);
      return group;
    }

    function closeStation() {
      openStation?.setAttribute("aria-expanded", "false");
      openStation = null;
      details.hidden = true;
      detailTitle.textContent = "";
      fields.replaceChildren();
      showNotes([]);
      showFaults([]);
    }

    function showStation(row, button) {
      openStation = button;
      button.setAttribute("aria-expanded", "true");
      detailTitle.textContent = `Adresse ${row.address} · ${KINDS[row.kind]}`;
      const name = typeNames.get(row.expected);
      const expected = field("Solltyp", row.expected === null ? "Nicht geplant" : ident(row.expected));
      if (name) expected.querySelector("dd").append(" · ", element("bdi", name));
      fields.replaceChildren(field("Typ-ID (Ist)", ident(row.ident)), expected, field("Master", masterText(row.master)),
        field("Stationsstatus 1 / 2 / 3", row.status.length ? element("code", rawStatus(row.status)) : "—"));
      showNotes(row.notes);
      showFaults(row.faults);
      details.hidden = false;
      detailTitle.focus();
    }

    function stationItem(row) {
      const entry = element("li", "", "dpdiag-station");
      const button = element("button", `Adresse ${row.address} · ${KINDS[row.kind]}`);
      button.type = "button";
      button.setAttribute("aria-expanded", "false");
      button.setAttribute("aria-controls", details.id);
      button.addEventListener("click", () => {
        if (!result.contains(button) || !current()) return;
        const wasOpen = openStation === button;
        closeStation();
        if (!wasOpen) showStation(row, button);
      });
      const expected = row.expected === null ? "nicht geplant" : ident(row.expected);
      const summary = element("p", `Typ-ID Ist: ${ident(row.ident)} · Soll: ${expected}`, "hint");
      if (row.kind === "rx") {
        summary.append(` · Master: ${masterText(row.master)} · Status 1 / 2 / 3: `, element("code", rawStatus(row.status)));
      }
      if (row.faults.length) summary.append(` · ${row.faults.length} Diagnoseeinträge`);
      entry.append(button, summary);
      return entry;
    }

    function showFrame(index) {
      const frames = comparison.frames;
      frameIndex = index;
      time.value = String(index);
      timeStatus.textContent = `Runde ${index + 1} von ${frames.length} · ${timestamp(frames[index].ms)} seit Aufzeichnungsbeginn`;
      prev.disabled = index === 0;
      next.disabled = index + 1 === frames.length;
      closeStation();
      showRows(frames[index].rows);
    }

    function setHistory(open) {
      history.hidden = !open;
      historyToggle.textContent = open ? "Verlauf ausblenden" : "Verlauf anzeigen";
      historyToggle.setAttribute("aria-expanded", String(open));
      showEvents(open ? comparison.events : []);
      historyEmpty.hidden = !open || comparison.events.length !== 0;
    }

    function clearSelection() {
      const candidate = selection;
      selection = null;
      if (candidate) {
        if (candidate.timer !== null) browser.clearTimeout?.(candidate.timer);
        candidate.steps = null;
        if (candidate.reader?.readyState === 1) candidate.reader.abort();
      }
      comparison = typeNames = null;
      fixedProfile = false;
      expected.readOnly = false;
      expected.value = proof.textContent = "";
      delete proof.dataset.checked;
      input.value = "";
      analyze.disabled = true;
      mixed.disabled = true;
      actions.hidden = result.hidden = true;
      time.replaceChildren();
      timeStatus.textContent = "";
      closeStation();
      showRows([]);
      setHistory(false);
    }

    function fail(message, filename) {
      const focused = [expected, analyze, mixed, cancel].includes(document.activeElement);
      clearSelection();
      report(message, true, filename);
      if (focused) status.focus();
    }

    function current(message = "Mischprofil während der Auswertung geändert. Aufzeichnung erneut wählen.") {
      if (selection?.expected !== undefined && expected.value !== selection.expected) {
        fail("Prüfsumme geändert. Aufzeichnung erneut wählen.");
        return false;
      }
      if (!selection?.mixed) return !!selection;
      try {
        if (draft.encode(draft.get()) === selection.profile) return true;
      } catch { /* Auch ungültig gewordene Entwürfe verwerfen. */ }
      fail(message);
      return false;
    }

    function select(file) {
      clearSelection();
      if (!/\.dpdiag$/i.test(file.name)) {
        fail("Erwartet wird eine Datei mit der Endung .dpdiag.", file.name);
        return;
      }
      if (!Number.isSafeInteger(file.size) || file.size < 0 || file.size > model.MAX_BYTES) {
        fail("Ungültige Dateigröße oder größer als 262.144 Bytes.", file.name);
        return;
      }
      selection = { file, reader: null, steps: null, timer: null };
      actions.hidden = false;
      analyze.hidden = analyze.disabled = false;
      mixed.hidden = mixed.disabled = !canCompareMixed;
      cancel.textContent = "Auswahl verwerfen";
      report("Ausgewählt, noch nicht gelesen. Starten Sie den Vergleich ausdrücklich.", false, file.name);
      expected.focus();
    }

    function publish(candidate, finished, plan, filename) {
      candidate.file = null;
      comparison = finished;
      fixedProfile = candidate.mixed || plan.version === 2;
      typeNames = candidate.mixed ? new Map([[23, "16 DI / 16 DO"], [21, "32 DI"]])
        : new Map(plan.types.map((type) => [type.ident, fixedProfile ? RUNNER_NAME : type.name]));
      for (const [index, frame] of comparison.frames.entries()) {
        const option = element("option", timestamp(frame.ms));
        option.value = String(index);
        time.append(option);
      }
      analyze.hidden = mixed.hidden = true;
      cancel.textContent = "Auswertung verwerfen";
      showFrame(0);
      proof.dataset.checked = String(!!candidate.expected);
      proof.textContent = candidate.expected
        ? "SHA-256 stimmt mit der Eingabe überein. Kein Nachweis der Herkunft oder des Sollprofils."
        : "Dateiprüfsumme nicht geprüft. Auswertung ohne SHA-256-Vergleich.";
      result.hidden = false;
      const count = plan.stations.length;
      const profile = candidate.mixed ? " ET-200L-Mischprofil · nur Sollvergleich, keine Herkunftsprüfung."
        + " MAP bleibt ungenutzt. Keine Modul- oder E/A-Zuordnung."
        : fixedProfile ? ` ${RUNNER_NAME} ${ident(plan.types[0].ident)} (Offline-Festprofil).`
        + " Keine Hersteller-GSD. Keine Geräteprüfung oder Freigabe." : "";
      report(`${comparison.frames.length} Diagnoserunden · ${count ? `${count} geplante Teilnehmer` : "keine Teilnehmer geplant"}`
        + ` · Masteradresse im Entwurf: ${plan.master}.${profile}`, false, filename);
      if (document.activeElement === cancel) time.focus();
    }

    async function verify(candidate, bytes, plan) {
      const filename = candidate.file.name;
      report("SHA-256 der Datei wird lokal geprüft …", false, filename);
      let actual;
      try {
        const digest = await browser.crypto.subtle.digest("SHA-256", bytes);
        if (Object.prototype.toString.call(digest) !== "[object ArrayBuffer]" || digest.byteLength !== 32) {
          throw Error();
        }
        actual = Array.from(new Uint8Array(digest), b => b.toString(16).padStart(2, "0")).join("");
      } catch {
        if (selection === candidate) fail("SHA-256 konnte lokal nicht geprüft werden. Keine Auswertung.", filename);
        return;
      }
      if (selection !== candidate || !current()) return;
      if (actual !== candidate.expected.toLowerCase()) {
        fail("SHA-256 stimmt nicht mit der Eingabe überein. Datei und Speicherbestätigung prüfen.", filename);
        return;
      }
      analyzeRecording(candidate, bytes, plan);
    }

    function analyzeRecording(candidate, bytes, plan) {
      const filename = candidate.file.name;
      try {
        const steps = candidate.mixed ? model.analyzeMixedSteps : model.analyzeSteps;
        candidate.steps = steps(bytes, plan);
      } catch {
        fail("Aufzeichnung konnte nicht ausgewertet werden.", filename);
        return;
      }
      report("Wird lokal ausgewertet …", false, filename);

      function advance() {
        // Auch ein schon eingereihter Timer darf eine andere Auswahl nicht verändern.
        if (selection !== candidate || !candidate.steps) return;
        candidate.timer = null;
        try {
          for (let remaining = WORK_PER_SLICE; remaining > 0;) {
            const step = candidate.steps.next();
            if (selection !== candidate) return;
            if (step.done) {
              candidate.steps = null;
              if (!current()) return;
              publish(candidate, step.value, plan, filename);
              return;
            }
            remaining -= step.value;
          }
          candidate.timer = browser.setTimeout(advance, 0);
        } catch (error) {
          if (selection !== candidate) return;
          const line = Number.isInteger(error?.line) && error.line > 0 ? `Zeile ${error.line}: ` : "";
          const message = typeof error?.message === "string" ? error.message : "Aufzeichnung konnte nicht ausgewertet werden.";
          fail(line + message, filename);
        }
      }

      advance();
    }

    function start(useMixed) {
      const candidate = selection;
      if (!candidate?.file || candidate.expected !== undefined) return;
      const { file } = candidate;
      const value = expected.value;
      if (value !== "" && !/^[0-9a-fA-F]{64}$/.test(value)) {
        report("SHA-256: genau 64 Hexzeichen eingeben oder das Feld vollständig leeren.", true, file.name);
        expected.focus();
        return;
      }
      candidate.expected = value;
      expected.readOnly = true;
      candidate.mixed = useMixed;
      let plan;
      try {
        plan = useMixed ? draft.get() : bus.getDiagnosisPlan();
        if (useMixed) candidate.profile = draft.encode(plan);
      } catch (error) {
        fail(useMixed ? "Mischprofil prüfen: " + error.message
          : "Es konnte keine gültige Kopie des Busentwurfs erstellt werden.", file.name);
        return;
      }
      if (!plan) {
        fail(OPEN_INPUT, file.name);
        return;
      }
      analyze.disabled = mixed.disabled = true;
      cancel.textContent = "Auswertung abbrechen";
      cancel.focus();
      report("Wird lokal gelesen …", false, file.name);

      try {
        const reader = new browser.FileReader();
        candidate.reader = reader;
        reader.addEventListener("error", () => {
          if (selection === candidate && candidate.reader === reader) fail("Der Browser konnte die Datei nicht lesen.", file.name);
        });
        reader.addEventListener("load", () => {
          if (selection !== candidate || candidate.reader !== reader) return;
          candidate.reader = null;
          if (!current()) return;
          const data = reader.result;
          if (Object.prototype.toString.call(data) !== "[object ArrayBuffer]") {
            fail("Der Browser hat keine Dateibytes geliefert.", file.name);
            return;
          }
          if (data.byteLength > model.MAX_BYTES) {
            fail("Die gelesenen Daten überschreiten 262.144 Bytes.", file.name);
            return;
          }
          if (data.byteLength !== file.size) {
            fail("Dateigröße stimmt nicht mit der Auswahl überein.", file.name);
            return;
          }
          // Nur diese lokale Kopie prüfen und auswerten. Kein zweiter Dateizugriff.
          const bytes = new Uint8Array(data.slice(0));
          if (candidate.expected) verify(candidate, bytes, plan);
          else analyzeRecording(candidate, bytes, plan);
        });
        reader.readAsArrayBuffer(file);
      } catch {
        fail("Der Browser konnte die Datei nicht lesen.", file.name);
      }
    }

    expected.addEventListener("input", () => {
      if (selection?.expected !== undefined) current();
      else if (selection?.file) report("Ausgewählt, noch nicht gelesen.", false, selection.file.name);
    });
    choose.addEventListener("click", () => {
      clearSelection();
      report("Aufzeichnung wählen.");
      input.click();
    });
    input.addEventListener("change", () => {
      const file = input.files?.[0];
      if (file) select(file);
    });
    analyze.addEventListener("click", () => start(false));
    if (canCompareMixed) {
      mixed.addEventListener("click", () => start(true));
      draft.onChange(() => {
        if (!selection?.mixed) return;
        current("Mischprofil geändert oder Import begonnen. Aufzeichnung erneut wählen.");
      });
    }
    cancel.addEventListener("click", () => {
      clearSelection();
      report("Auswahl und Auswertung verworfen.");
      choose.focus();
    });
    prev.addEventListener("click", () => { if (!prev.disabled && comparison && current()) showFrame(frameIndex - 1); });
    next.addEventListener("click", () => { if (!next.disabled && comparison && current()) showFrame(frameIndex + 1); });
    time.addEventListener("change", () => {
      if (!current()) return;
      const index = Number(time.value);
      if (time.value !== "" && Number.isInteger(index) && index >= 0 && index < (comparison?.frames.length ?? 0)) showFrame(index);
    });
    detailClose.addEventListener("click", () => {
      const button = openStation;
      closeStation();
      button?.focus();
    });
    historyToggle.addEventListener("click", () => { if (comparison && current()) setHistory(history.hidden); });
    bus.onDiagnosisPlanChange(() => {
      if (!selection || selection.mixed) return;
      clearSelection();
      report("Busentwurf oder offene Eingaben geändert. Die bisherige Auswahl und Auswertung sind ungültig. "
        + "Schließen Sie gegebenenfalls offene Planeingaben und wählen Sie die Aufzeichnung erneut.");
    });
    choose.disabled = false;
  }

  if (typeof module === "object" && module.exports) {
    module.exports = { mount };
  } else {
    const panel = document.getElementById("dp-diagnosis");
    if (panel) mount(panel, window.SentinelDPDiagnosis, window.SentinelBusPanel, window);
  }
})();
