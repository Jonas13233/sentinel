(() => {
  "use strict";

  const mounted = new WeakMap();
  const inputsOf = (project) => project.symbols.filter(({ port }) => port === "I");
  const addressOf = ({ address, bit }) => `S${address}.I${bit}`;
  const bool = (value) => value ? "TRUE" : "FALSE";
  const word = (value) => Number.isInteger(value) && value >= 0 && value <= 0xffff;
  const hex = (value) => typeof value === "string" && value.length === 32 && !/[^0-9a-f]/.test(value);
  const documentOf = (project, recipes) => ({ format: "sentinel-recipes", version: 1, project, recipes });

  // Freshness and exact matching of the editor and server project belong to the app's GET adapter.
  function readStop(snapshot, project) {
    const { mode, stations, readId, receivedAt, recipeToken, runEpoch, error } = snapshot ?? {};
    if (error || mode !== "STOP" || !Number.isSafeInteger(readId) || readId <= 0
        || !Number.isSafeInteger(receivedAt) || receivedAt < 0 || !hex(runEpoch) || !hex(recipeToken)
        || !Array.isArray(stations) || stations.length !== project.addresses.length) return null;
    const image = [];
    for (const [i, address] of project.addresses.entries()) {
      const station = stations[i];
      if (station?.address !== address || !word(station.inputs) || !word(station.outputs)) return null;
      image.push({ address, inputs: station.inputs, outputs: station.outputs });
    }
    return { image, readId, receivedAt, recipeToken, runEpoch };
  }

  function covers(held, next, seen) {
    return next && next.runEpoch === held.runEpoch && next.recipeToken === held.recipeToken
      && ((next.readId === seen.readId && next.receivedAt === seen.receivedAt) || next.readId === seen.readId + 1)
      && held.image.every(({ inputs, outputs }, i) => inputs === next.image[i].inputs && outputs === next.image[i].outputs);
  }

  function mount(root, model, source, bridge, browser) {
    if (!root || !model || typeof source?.get !== "function" || typeof source.subscribe !== "function" || !browser?.document) return null;
    if (mounted.has(root)) return mounted.get(root);
    const doc = browser.document;
    let project = null, recipes = [], selected = -1, draft = null, checks = [];
    let importJob = null, preview = null, applying = false, usedReadId = 0;
    let edited = false, warning = false, destroyed = false, downloadUrl = null;

    function element(tag, text = "", id = "", className = "") {
      const node = doc.createElement(tag);
      if (text) node.textContent = text;
      if (id) node.id = `recipes-${id}`;
      if (className) node.className = className;
      return node;
    }
    const setText = (node, text) => { if (node.textContent !== text) node.textContent = text; };
    const button = (text, id) => Object.assign(element("button", text, id), { type: "button" });
    const label = (text, input) => Object.assign(element("label", text), { htmlFor: input.id });
    function status(id) {
      const node = element("p", "", id, "recipes-note");
      node.setAttribute("role", "status");
      return node;
    }
    function actions(...items) {
      const row = element("div", "", "", "recipes-actions");
      row.append(...items);
      return row;
    }
    function group(id, title, ...items) {
      const section = element("section", "", id, "recipes-group");
      const heading = element("h3", title, `${id}-title`);
      section.setAttribute("aria-labelledby", heading.id);
      section.append(heading, ...items);
      return { section, heading };
    }
    function scroll(id, name, content) {
      const box = element("div", "", id, "recipes-scroll");
      box.tabIndex = 0;
      box.setAttribute("role", "region");
      box.setAttribute("aria-label", name);
      box.append(content);
      return box;
    }

    const intro = element("p", "Rezepte speichern Sollwerte für benannte simulierte BOOL-Eingänge eines ST-Projekts. Der Editor arbeitet lokal im Browser; er ändert weder das ST-Projekt noch Ausgänge und startet den Simulator nicht.", "", "recipes-note");
    const binding = status("binding");
    const fileState = element("p", "", "file-state", "recipes-note");
    const chooser = element("select", "", "select");
    const add = button("Rezept anlegen", "add");
    const edit = button("Rezept bearbeiten", "edit");
    const remove = button("Rezept löschen", "delete");
    const newFile = button("Neue Rezeptdatei zum ST-Entwurf", "new");
    const localStatus = status("local-status");
    const library = group("library", "Lokale Rezepte", binding, fileState, label("Rezept auswählen", chooser), chooser,
      actions(add, edit, remove, newFile), localStatus);

    const name = Object.assign(element("input", "", "name"), { type: "text", autocomplete: "off" });
    const nameHelp = element("p", "1–48 Unicode-Zeichen, ohne Steuerzeichen oder Zeilenwechsel. Namen müssen eindeutig sein.", "name-help", "recipes-note");
    name.setAttribute("aria-describedby", nameHelp.id);
    const signals = element("ul", "", "signals", "recipes-signals");
    const save = button("Rezept lokal speichern", "save");
    save.type = "submit";
    const discard = button("Bearbeitung schließen", "discard");
    const formStatus = status("form-status");
    const form = element("form", "", "form", "recipes-group");
    const formHeading = element("h3", "Rezept bearbeiten", "form-title");
    form.setAttribute("aria-labelledby", formHeading.id);
    form.append(formHeading, label("Rezeptname", name), name, nameHelp,
      element("p", "Markiert = TRUE, nicht markiert = FALSE. Alle Eingänge gehören zum Rezept.", "", "recipes-note"),
      scroll("signals-scroll", "BOOL-Eingänge des Rezepts", signals), actions(save, discard), formStatus);

    const file = Object.assign(element("input", "", "import-file"), { type: "file", accept: ".json,application/json" });
    const download = button("Rezeptdatei herunterladen", "export");
    const importStatus = status("import-status");
    const importSummary = element("p", "", "import-summary", "recipes-note");
    const importBinding = element("p", "", "import-binding", "recipes-note");
    const importNames = element("ul", "", "import-names", "recipes-names");
    const takeImport = button("Datei lokal übernehmen", "import-accept");
    const cancelImport = button("Import abbrechen", "import-cancel");
    const importView = group("import-preview", "Importvorschau", importSummary, importBinding,
      scroll("import-scroll", "Enthaltene Rezepte", importNames), takeImport);
    const files = group("files", "Rezeptdatei", element("p", "JSON bis 1 MiB mit vollständiger ST-Projektbindung. Der eingebettete ST-Text wird nicht ins Projekt übernommen oder ausgeführt.", "", "recipes-note"),
      label("Rezeptdatei auswählen", file), file, actions(download, cancelImport), importStatus, importView.section);

    const simulatorStatus = status("simulator-status");
    const result = status("result");
    const prepare = button("Übernahme vorprüfen", "preview");
    const confirmApply = button("Im Simulator übernehmen", "apply");
    const cancelApply = button("Vorprüfung abbrechen", "preview-cancel");
    const previewName = element("p", "", "preview-name");
    const difference = element("tbody", "", "diff");
    const changes = element("table", "", "", "recipes-diff");
    const headers = element("tr");
    for (const text of ["Eingang", "Alt (GET) → Neu (Rezept)"]) headers.append(Object.assign(element("th", text), { scope: "col" }));
    const thead = element("thead");
    thead.append(headers);
    changes.append(thead, difference);
    const previewView = group("apply-preview", "Vorprüfung · simulierte Eingänge im STOP", previewName,
      scroll("diff-scroll", "Vollständiger Sollwertvergleich", changes),
      element("p", "Nicht benannte Bits bleiben unverändert. Das Programm verarbeitet die neuen Eingänge erst nach einem separat gewählten RUN. Die Übernahme führt keinen Zyklus aus.", "", "recipes-note"),
      actions(confirmApply, cancelApply));
    previewView.heading.tabIndex = -1;
    const simulator = group("simulator", "Übernahme im Simulator", simulatorStatus, actions(prepare), previewView.section, result);
    simulator.heading.tabIndex = -1;
    root.replaceChildren(intro, library.section, form, files.section, simulator.section);

    function getSnapshot() {
      try { return source.get(); } catch { return null; }
    }
    function newDraftPossible(snapshot) {
      return !snapshot?.error && Array.isArray(snapshot?.project?.symbols) && snapshot.project.symbols.some(({ port }) => port === "I");
    }
    function draftDirty() {
      return !!draft && (name.value !== draft.name || checks.some((check, i) => check.checked !== draft.values[i].value));
    }
    function beforeUnload(event) {
      event.preventDefault();
      event.returnValue = "";
    }
    function syncWarning() {
      const needed = edited || draftDirty();
      if (needed !== warning) {
        warning = needed;
        if (needed) browser.addEventListener?.("beforeunload", beforeUnload);
        else browser.removeEventListener?.("beforeunload", beforeUnload);
      }
      setText(fileState, edited ? "Lokale Änderungen im Browser. Ein Download bestätigt nicht, dass die Datei gespeichert wurde."
        : "Rezepte bleiben hier nur bis zum Verlassen der Seite verfügbar.");
    }
    function ask(text) {
      return typeof browser.confirm === "function" && browser.confirm(text) === true;
    }
    function populateChooser() {
      const options = recipes.map(({ name }, i) => Object.assign(element("option", name), { value: String(i) }));
      chooser.replaceChildren(...(options.length ? options : [Object.assign(element("option", "Kein Rezept"), { value: "" })]));
      chooser.value = selected < 0 ? "" : String(selected);
    }
    function closeDraft() {
      draft = null;
      checks = [];
      signals.replaceChildren();
      name.value = "";
      setText(formStatus, "");
    }
    function clearPreview(message) {
      if (!preview) return;
      preview = null;
      previewView.section.hidden = true;
      difference.replaceChildren();
      if (message) setText(result, message);
    }
    function clearImport(message = "") {
      importJob = null;
      file.value = "";
      importNames.replaceChildren();
      setText(importStatus, message);
    }

    function refresh() {
      if (destroyed) return null;
      const snapshot = getSnapshot();
      const visible = !doc.hidden && (doc.visibilityState ?? "visible") === "visible";
      const connected = browser.navigator?.onLine !== false;
      const matched = !!project && !snapshot?.error && !!snapshot?.project && model.sameProject(project, snapshot.project);
      const sourceProject = newDraftPossible(snapshot);
      const locked = applying || !!importJob;
      chooser.disabled = locked || !!draft || recipes.length === 0;
      add.disabled = locked || !!draft || recipes.length >= 32 || (!project && !sourceProject);
      newFile.hidden = !project;
      newFile.disabled = locked || !!draft || !sourceProject;
      edit.disabled = remove.disabled = locked || !!draft || selected < 0;
      file.disabled = applying;
      download.disabled = locked || !!draft || recipes.length === 0;
      form.hidden = !draft;
      // Do not rebuild controls or reset focus, typed text, checked states or scroll positions on GETs.
      name.disabled = save.disabled = discard.disabled = locked;
      for (const check of checks) if (check.disabled !== locked) check.disabled = locked;
      importView.section.hidden = !importJob?.document;
      cancelImport.hidden = !importJob;
      takeImport.disabled = applying || !importJob?.document;
      setText(takeImport, project ? "Datei übernehmen und lokale Rezeptdatei ersetzen" : "Datei lokal übernehmen");
      if (importJob?.document) {
        const same = !snapshot?.error && snapshot?.project && model.sameProject(importJob.document.project, snapshot.project);
        setText(importBinding, same ? "Datei passt exakt zum aktuellen ST-Entwurf."
          : "Datei passt nicht zum aktuellen ST-Entwurf oder es gibt keinen passenden ST-Entwurf. Nur lokale Bearbeitung mit der enthaltenen Projektbindung.");
      }
      setText(binding, project
        ? `Gebunden an ${inputsOf(project).length} BOOL-Eingänge · Stationen: ${project.addresses.join(", ")} · ${matched ? "Passend zum aktuellen ST-Entwurf." : "Nicht passend zum aktuellen ST-Entwurf; lokal weiter bearbeitbar."}`
        : sourceProject ? "Ein neues Rezept wird an den aktuellen ST-Entwurf gebunden."
          : `Zum Anlegen ist ein V2-ST-Entwurf mit mindestens einem Eingangs-Symbol nötig. Ein Import bleibt möglich.${snapshot?.error ? ` ${snapshot.error}` : ""}`);
      syncWarning();

      const fresh = matched && visible && connected ? readStop(snapshot, project) : null;
      const blocker = applying ? "Anfrage läuft. STOP bleibt im Simulator unabhängig bedienbar."
        : importJob ? "Import zuerst übernehmen oder abbrechen."
        : draft ? "Rezeptentwurf zuerst lokal speichern oder schließen."
        : typeof bridge?.apply !== "function" ? "Nur lokaler Editor: Simulator-Übernahme nicht verfügbar."
        : selected < 0 ? "Zuerst ein lokales Rezept auswählen."
        : !matched ? "Nur lokaler Editor: Rezept und aktueller ST-Entwurf müssen exakt übereinstimmen. Grafische Programme werden nicht unterstützt."
        : !visible || !connected ? "Nur lokaler Editor: Seite nicht sichtbar oder Browser offline."
        : snapshot?.mode === "RUN" ? "Keine Übernahme in RUN. STOP bei Bedarf separat im Simulator wählen."
        : snapshot?.mode !== "STOP" ? "Keine frische Bestätigung des unveränderten aktiven ST-Projekts im STOP."
        : snapshot.recipeBlocked ? snapshot.recipeBlocked
        : snapshot.refreshing ? "Abruf läuft. Rezeptübernahme kurzzeitig gesperrt."
        : !hex(snapshot.recipeToken) ? "Nur lokaler Editor: Keine lokale Rezeptfreigabe für diesen STOP-Stand. Sie erfordert einen geeigneten lokalen Simulator mit --local-recipes."
        : !fresh || fresh.readId <= usedReadId ? "Warte auf ein frisches, vollständiges Eingangsabbild aus einem Zustandsabruf im STOP."
        : "Die Übernahme beginnt mit einer Vorprüfung und erfordert danach eine eigene Bestätigung.";
      const available = !locked && !draft && selected >= 0 && typeof bridge?.apply === "function" && fresh && fresh.readId > usedReadId;
      setText(simulatorStatus, blocker);
      let hidFocusedPreview = false;
      if (preview) {
        if (!available || !covers(preview.held, fresh, preview.seen)) {
          hidFocusedPreview = previewView.section.contains(doc.activeElement);
          clearPreview("Vorprüfung ungültig: Stand geändert oder nicht durchgängig bestätigt. Bitte erneut vorprüfen.");
        } else {
          preview.seen = { readId: fresh.readId, receivedAt: fresh.receivedAt };
        }
      }
      const ready = available && !snapshot.refreshing;
      prepare.disabled = !ready;
      confirmApply.disabled = !preview || !ready;
      previewView.section.hidden = !preview;
      if (hidFocusedPreview) {
        const active = doc.activeElement;
        // Hiding can leave focus on the document or briefly on the now-hidden control.
        if (!active || active === doc.body || active === doc.documentElement || previewView.section.contains(active)) {
          simulator.heading.focus();
        }
      }
      return ready ? fresh : null;
    }

    function openDraft(kind) {
      if (applying || importJob || draft) return;
      const recipe = kind === "edit" ? recipes[selected] : null;
      if ((kind === "edit" && !recipe) || (kind === "add" && recipes.length >= 32)) return;
      clearPreview("Vorprüfung verworfen, weil ein lokaler Rezeptentwurf geöffnet wurde.");
      setText(localStatus, "");
      try {
        const replacement = kind === "new" || !project;
        const target = replacement ? getSnapshot() : null;
        let bound = project;
        if (replacement) {
          if (!newDraftPossible(target)) throw new Error("Kein ST-Entwurf mit BOOL-Eingängen verfügbar.");
          // Use the same model for validating and copying the binding as for a file.
          const blank = { name: "Entwurf", values: inputsOf(target.project).map(({ name }) => ({ name, value: false })) };
          bound = model.validate(documentOf(target.project, [blank])).project;
        }
        const points = inputsOf(bound);
        const values = recipe?.values ?? points.map(({ name }) => ({ name, value: false }));
        draft = { project: bound, replacement, index: recipe ? selected : -1, name: recipe?.name ?? "", values };
        name.value = draft.name;
        const rows = points.map((point, i) => {
          const check = Object.assign(element("input", "", `value-${i}`), { type: "checkbox", checked: values[i].value });
          const description = label("", check);
          description.append(check, element("span", point.name), element("code", addressOf(point)));
          const row = element("li");
          row.append(description);
          checks.push(check);
          return row;
        });
        signals.replaceChildren(...rows);
        setText(formHeading, recipe ? "Rezept bearbeiten und umbenennen" : replacement ? "Erstes Rezept zur neuen Rezeptdatei" : "Rezept anlegen");
        setText(formStatus, kind === "new" && project ? "Die bisherige lokale Rezeptdatei bleibt bis zum bestätigten Ersetzen erhalten." : "");
        refresh();
        name.focus();
      } catch (error) {
        closeDraft();
        setText(localStatus, error.message);
        refresh();
      }
    }
    add.addEventListener("click", () => openDraft("add"));
    edit.addEventListener("click", () => openDraft("edit"));
    newFile.addEventListener("click", () => openDraft("new"));
    chooser.addEventListener("change", () => {
      if (applying || importJob || draft) return;
      const index = Number(chooser.value);
      if (chooser.value === "" || !Number.isInteger(index) || !recipes[index] || selected === index) return;
      selected = index;
      clearPreview("Vorprüfung verworfen, weil ein anderes Rezept ausgewählt wurde.");
      refresh();
    });
    function editedFields() {
      if (draft && !importJob && !applying) {
        setText(formStatus, "");
        syncWarning();
      }
    }
    form.addEventListener("input", editedFields);
    form.addEventListener("change", editedFields);
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      if (!draft || applying || importJob) return;
      try {
        if (/[\p{Cc}\u2028\u2029\uD800-\uDFFF]/u.test(name.value)) throw new Error("Der Rezeptname darf keine Steuerzeichen oder Zeilenwechsel enthalten.");
        const entry = { name: name.value.trim(), values: draft.values.map(({ name }, i) => ({ name, value: checks[i].checked })) };
        const items = draft.replacement ? [] : [...recipes];
        const index = draft.index < 0 ? items.length : draft.index;
        items[index] = entry;
        const next = model.validate(documentOf(draft.project, items));
        if (draft.replacement && project && !ask("Die bisherige lokale Rezeptdatei mit allen Rezepten ersetzen? Das ST-Projekt bleibt unverändert.")) return;
        project = next.project;
        recipes = next.recipes;
        selected = index;
        edited = true;
        closeDraft();
        populateChooser();
        setText(localStatus, "Rezept lokal übernommen. Am Simulator wurde nichts geändert.");
        refresh();
        chooser.focus();
      } catch (error) {
        setText(formStatus, error.message);
      }
    });
    discard.addEventListener("click", () => {
      if (!draft || applying || importJob || (draftDirty() && !ask("Offene Änderungen im Rezeptentwurf verwerfen?"))) return;
      closeDraft();
      refresh();
      (selected >= 0 ? chooser : add).focus();
    });
    remove.addEventListener("click", () => {
      if (applying || importJob || draft || selected < 0 || !ask(`Das lokale Rezept „${recipes[selected].name}“ löschen?`)) return;
      clearPreview("Vorprüfung verworfen, weil das Rezept gelöscht wurde.");
      recipes = recipes.filter((_, i) => i !== selected);
      selected = Math.min(selected, recipes.length - 1);
      edited = true;
      populateChooser();
      setText(localStatus, "Rezept lokal gelöscht. Am Simulator wurde nichts geändert.");
      refresh();
      (selected >= 0 ? chooser : add).focus();
    });

    file.addEventListener("change", async () => {
      if (applying || destroyed) return;
      const picked = file.files?.[0];
      clearImport();
      if (!picked) { refresh(); return; }
      clearPreview("Vorprüfung verworfen, weil ein Import begonnen wurde.");
      if (!Number.isSafeInteger(picked.size) || picked.size < 0 || picked.size > model.MAX_BYTES) {
        setText(importStatus, "Ungültige Dateigröße oder Grenze von 1 MiB überschritten.");
        refresh();
        return;
      }
      const job = {};
      importJob = job;
      setText(importStatus, "Rezeptdatei wird lokal gelesen …");
      refresh();
      let buffer;
      try {
        buffer = await picked.arrayBuffer();
      } catch {
        if (destroyed || importJob !== job) return;
        clearImport("Rezeptdatei konnte nicht lokal gelesen werden.");
        refresh();
        return;
      }
      if (destroyed || importJob !== job) return;
      try {
        if (Object.prototype.toString.call(buffer) !== "[object ArrayBuffer]"
            || buffer.byteLength > model.MAX_BYTES) {
          throw new Error("Ungültige Dateigröße oder Grenze von 1 MiB nach dem Lesen überschritten.");
        }
        const bytes = new Uint8Array(buffer);
        job.document = model.decode(bytes);
        const { project: bound, recipes: imported } = job.document;
        setText(importSummary, `${picked.name} · ${imported.length} Rezepte · ${inputsOf(bound).length} BOOL-Eingänge · Stationen: ${bound.addresses.join(", ")}`);
        importNames.replaceChildren(...imported.map(({ name, values }) => {
          const on = values.filter(({ value }) => value).length;
          return element("li", `${name} · ${on} TRUE, ${values.length - on} FALSE`);
        }));
        setText(importStatus, "Datei geprüft. Der lokale Stand bleibt bis zur Übernahme unverändert.");
      } catch (error) {
        if (destroyed || importJob !== job) return;
        clearImport(`Rezeptdatei nicht eingelesen: ${error.message}`);
      }
      refresh();
    });
    cancelImport.addEventListener("click", () => {
      if (!importJob || applying) return;
      clearImport("Import abgebrochen. Der lokale Stand blieb unverändert.");
      refresh();
      file.focus();
    });
    takeImport.addEventListener("click", () => {
      const job = importJob;
      if (!job?.document || applying) return;
      if (project || draftDirty()) {
        const text = project ? "Die bisherige lokale Rezeptdatei ersetzen?" : "Diesen Import übernehmen?";
        if (!ask(draftDirty() ? `${text} Offene Änderungen im Rezeptentwurf gehen verloren.` : text)) return;
      }
      if (destroyed || importJob !== job || applying) return;
      ({ project, recipes } = job.document);
      selected = 0;
      edited = false;
      closeDraft();
      clearImport("Datei lokal übernommen. Das ST-Projekt und der Simulator blieben unverändert.");
      populateChooser();
      refresh();
      chooser.focus();
    });
    download.addEventListener("click", () => {
      if (applying || importJob || draft || !recipes.length) return;
      try {
        const json = model.encode(documentOf(project, recipes));
        if (downloadUrl !== null) browser.URL.revokeObjectURL(downloadUrl);
        downloadUrl = null;
        downloadUrl = browser.URL.createObjectURL(new browser.Blob([json], { type: "application/json;charset=utf-8" }));
        const link = element("a");
        Object.assign(link, { href: downloadUrl, download: "sentinel.recipes.json", hidden: true });
        root.append(link);
        try { link.click(); } finally { link.remove(); }
        setText(localStatus, "Download angestoßen. Ob die Datei gespeichert wurde, kann der Browser hier nicht bestätigen.");
      } catch {
        setText(localStatus, "Rezeptdatei konnte nicht zum Download bereitgestellt werden.");
      }
    });

    prepare.addEventListener("click", () => {
      const held = refresh();
      if (!held) return;
      const { name, values } = recipes[selected];
      const points = inputsOf(project);
      const masks = new Map(held.image.map(({ address, inputs }) => [address, inputs]));
      let changed = 0;
      const rows = points.map((point, i) => {
        const old = (masks.get(point.address) & (1 << point.bit)) !== 0;
        const next = values[i].value;
        if (old !== next) changed++;
        const key = Object.assign(element("th", ""), { scope: "row" });
        key.append(element("span", point.name), element("code", addressOf(point)));
        const cell = element("td");
        cell.append(element("code", `${bool(old)} → ${bool(next)}`),
          element("span", old === next ? "Unverändert" : "Ändert sich", "", old === next ? "recipes-note" : "recipes-changed"));
        const row = element("tr");
        row.append(key, cell);
        return row;
      });
      preview = { held, seen: held, project, name, values: values.map(({ name, value }) => ({ name, value })) };
      difference.replaceChildren(...rows);
      setText(previewName, `Rezept „${name}“ · ${changed} von ${points.length} benannten Eingängen ändern sich.`);
      setText(result, "");
      previewView.section.hidden = false;
      confirmApply.disabled = false;
      previewView.heading.focus();
    });
    cancelApply.addEventListener("click", () => {
      clearPreview("Vorprüfung abgebrochen. Kein Auftrag gesendet.");
      refresh();
      prepare.focus();
    });
    confirmApply.addEventListener("click", async () => {
      const heldPreview = preview;
      const now = refresh();
      if (!heldPreview || !now || preview !== heldPreview || applying) return;
      const { held, project: expected, values, name } = heldPreview;
      const payload = { expected: {
        addresses: [...expected.addresses], program: expected.program, symbols: expected.symbols.map((point) => ({ ...point })),
      }, run_epoch: held.runEpoch, recipe_token: held.recipeToken,
      inputs: held.image.map(({ address, inputs }) => ({ address, inputs })), values };
      // Consume the exact preview before calling the bridge; even a synchronous failure cannot resubmit it.
      applying = true;
      usedReadId = now.readId;
      clearPreview();
      setText(result, `Übernahme von „${name}“ angefragt …`);
      refresh();
      let confirmed = false;
      try { confirmed = (await bridge.apply(payload)) === true; } catch { /* No retry; result is unconfirmed. */ }
      if (destroyed) return;
      applying = false;
      setText(result, confirmed
        ? `Serverantwort: Übernahme von „${name}“ im STOP bestätigt. Das ist keine neue Istwertabfrage. Das Programm verarbeitet Eingänge erst nach einem separat gewählten RUN.`
        : `Übernahme von „${name}“ unbestätigt. Kein automatischer Wiederholungsversuch; vor einer neuen Vorprüfung ist ein frischer Zustandsabruf nötig.`);
      refresh();
    });

    populateChooser();
    const unsubscribe = source.subscribe(() => refresh());
    const controller = Object.freeze({ destroy() {
      if (destroyed) return;
      destroyed = true;
      if (typeof unsubscribe === "function") unsubscribe();
      if (warning) browser.removeEventListener?.("beforeunload", beforeUnload);
      if (downloadUrl !== null) browser.URL.revokeObjectURL(downloadUrl);
      importJob = preview = null;
      root.replaceChildren();
      mounted.delete(root);
    } });
    mounted.set(root, controller);
    refresh();
    return controller;
  }

  const api = Object.freeze({ mount });
  if (typeof module === "object" && module.exports) module.exports = api;
  if (typeof window !== "undefined") {
    window.SentinelRecipes = api;
    const doc = window.document;
    if (!doc) return;
    const start = () => {
      if (!doc.body?.classList.contains("simulator")) return;
      const root = doc.querySelector("#recipes-panel #recipes-root");
      if (root) mount(root, window.SentinelRecipeModel, window.SentinelSimulatorSnapshot, window.SentinelRecipeBridge, window);
    };
    if (doc.readyState === "loading") doc.addEventListener("DOMContentLoaded", start, { once: true });
    else start();
  }
})();
