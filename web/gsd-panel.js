// Lokaler Sitzungskatalog. Der Typvergleich liest nur; erst „Station planen“ öffnet die Auswahl.
(() => {
  "use strict";

  const CATALOG_LIMIT = 32;
  const hex = (value, width) => `0x${value.toString(16).toUpperCase().padStart(width, "0")}`;
  const bytesText = (values) => values.length ? values.map((value) => hex(value, 2)).join(" ") : "Keine Bytes angegeben.";

  function mount(panel, parser, onPlan, bus) {
    const find = (id) => panel.querySelector(`#${id}`);
    const input = find("gsd-file");
    const choose = find("gsd-choose");
    const discard = find("gsd-discard");
    const status = find("gsd-status");
    const preview = find("gsd-preview");
    const previewBody = find("gsd-preview-body");
    const compare = find("gsd-compare");
    const comparison = find("gsd-comparison");
    const accept = find("gsd-accept");
    const catalogTitle = find("gsd-entries-title");
    const catalogList = find("gsd-entries");
    const catalogCount = find("gsd-count");
    const catalogStatus = find("gsd-catalog-status");
    const document = panel.ownerDocument;
    const catalog = new Map();
    let selection = null;

    function element(tag, text = "", className = "") {
      const node = document.createElement(tag);
      if (text) node.textContent = text;
      if (className) node.className = className;
      return node;
    }

    function field(list, label, value) {
      const row = element("div");
      const description = element("dd");
      description.append(value);
      row.append(element("dt", label), description);
      list.append(row);
    }

    function renderModel(model) {
      const body = element("div", "", "gsd-model");
      const identity = element("dl", "", "gsd-fields");
      field(identity, "Modell", element("bdi", model.name));
      field(identity, "Hersteller", element("bdi", model.vendor));
      field(identity, "Identnummer", element("code", hex(model.ident, 4)));
      field(identity, "GSD-Revision", String(model.revision));
      field(identity, "Aufbau", model.modular ? "Modular" : "Kompakt (nicht modular)");
      body.append(identity, element("h4", `Module und Konfigurationsbytes (${model.modules.length})`));
      if (model.modules.length) {
        const scroll = element("div", "", "gsd-module-scroll");
        scroll.tabIndex = 0;
        scroll.setAttribute("role", "region");
        scroll.setAttribute("aria-label", "Module und Konfigurationsbytes");
        const list = element("ol", "", "gsd-modules");
        for (const module of model.modules) {
          const item = element("li");
          item.append(element("bdi", module.name), element("code", bytesText(module.config), "gsd-bytes"));
          list.append(item);
        }
        scroll.append(list);
        body.append(scroll);
      } else {
        body.append(element("p", "Keine Module im importierten Modell angegeben.", "hint"));
      }
      body.append(element("h4", "Geräteparameter (User_Prm_Data)"),
        element("code", bytesText(model.userPrmData), "gsd-bytes"), element("h4", "Angegebene Obergrenzen"));
      const limits = element("dl", "", "gsd-fields");
      for (const [label, value, unit] of [
        ["Modulplätze", model.maxModules, ""],
        ["Parameterlänge", model.maxUserPrmDataLen, " Byte"],
        ["Eingabelänge", model.maxInputLen, " Byte"],
        ["Ausgabelänge", model.maxOutputLen, " Byte"],
        ["Gesamtdatenlänge", model.maxDataLen, " Byte"],
      ]) {
        field(limits, label, value === null ? "Nicht angegeben" : `${value}${unit}`);
      }
      body.append(limits);
      return body;
    }

    function report(fileName, prefix, message, { line = null, error = false } = {}) {
      status.dataset.error = String(error);
      status.replaceChildren(`${prefix} – Datei „`, element("bdi", fileName),
        `“${error ? (line === null ? " (Dateiebene)" : `, Zeile ${line}`) : ""}: ${message}`);
    }

    function showComparison(text, error = false) {
      comparison.dataset.error = String(error);
      comparison.textContent = text;
    }

    function comparePreview() {
      const model = selection?.model;
      if (!model) return;
      try {
        const result = bus.compareType(model);
        if (!result) {
          showComparison("Zuerst offene Eingaben, Stations- oder Dateiauswahl im Busentwurf übernehmen oder verwerfen.", true);
          return;
        }
        const ident = hex(result.ident, 4);
        if (!result.addresses.length) {
          showComparison(`${ident} ist im Busentwurf nicht vorhanden.`);
          return;
        }
        const stations = result.addresses.map((address) => `S${address}`).join(", ");
        const prefix = `${ident} · ${stations}: `;
        if (result.equal) {
          showComparison(prefix + "GSD-Typstand stimmt überein.");
          return;
        }
        const labels = {
          name: "Modellname", vendor: "Hersteller", revision: "GSD-Revision",
          userPrmData: "Parameterbytes", maxModules: "Modulplätze",
          maxUserPrmDataLen: "Parameterlänge", maxInputLen: "Eingabelänge",
          maxOutputLen: "Ausgabelänge", maxDataLen: "Gesamtdatenlänge",
          modules: "Moduldefinitionen Nr. " + result.modules.slice(0, 8).join(", ")
            + (result.modules.length > 8 ? ` und ${result.modules.length - 8} weitere` : ""),
        };
        const changes = result.changes.map((key) => labels[key] ?? key);
        showComparison(prefix + "GSD-Typstand weicht ab: " + changes.join(" · ") + ".", true);
      } catch (error) {
        showComparison("Kein Typvergleich: " + error.message, true);
      }
    }

    function resetSelection() {
      selection = null;
      if (comparison) showComparison("");
      input.value = "";
      discard.disabled = true;
      accept.disabled = true;
      preview.hidden = true;
      previewBody.replaceChildren();
      status.dataset.error = "false";
      status.textContent = "";
    }

    function catalogBlock(model) {
      if (catalog.has(model.ident)) {
        return `Identnummer ${hex(model.ident, 4)} ist bereits im Katalog. Entfernen Sie den vorhandenen Eintrag, wenn Sie diesen übernehmen möchten.`;
      }
      if (catalog.size >= CATALOG_LIMIT) return `Der Katalog ist voll (${CATALOG_LIMIT} Geräte). Entfernen Sie zuerst einen Eintrag.`;
      return "";
    }

    function refreshPreviewAction() {
      if (!selection?.model) return;
      const block = catalogBlock(selection.model);
      accept.disabled = Boolean(block);
      report(selection.name, "Teilumfang geprüft", block || "Die Vorschau kann in den Sitzungskatalog übernommen werden.");
    }

    async function selectFile(file) {
      resetSelection();
      if (!file) return;
      const candidate = { name: file.name, model: null };
      selection = candidate;
      discard.disabled = false;
      const fail = (prefix, message, line = null) => report(candidate.name, prefix, message, { line, error: true });
      const tooLarge = () => fail("Nicht unterstützt", `Die Dateigröße überschreitet ${parser.MAX_BYTES.toLocaleString("de-DE")} Bytes.`);
      if (!/\.(gsd|gsg|gse)$/i.test(file.name)) {
        fail("Nicht unterstützt", "Erlaubt sind nur .gsd, .gsg und .gse (kein GSDML).");
        return;
      }
      if (file.size > parser.MAX_BYTES) {
        tooLarge();
        return;
      }
      report(candidate.name, "Datei wird gelesen", "Die Prüfung findet lokal im Browser statt.");
      let bytes;
      try {
        bytes = new Uint8Array(await file.arrayBuffer());
      } catch {
        if (selection === candidate) fail("Nicht lesbar", "Der Browser konnte die Datei nicht lesen.");
        return;
      }
      // A newer selection or an explicit discard invalidates the entire pending read.
      if (selection !== candidate) return;
      if (bytes.byteLength > parser.MAX_BYTES) {
        tooLarge();
        return;
      }
      try {
        const model = parser.parse(bytes);
        previewBody.replaceChildren(renderModel(model));
        candidate.model = model;
      } catch (error) {
        if (error?.code === "invalid" || error?.code === "unsupported") {
          const line = Number.isInteger(error.line) && error.line > 0 ? error.line : null;
          fail(error.code === "invalid" ? "Ungültig" : "Nicht unterstützt", error.message, line);
        } else {
          fail("Prüfung fehlgeschlagen", "Die Datei konnte nicht geprüft werden.");
        }
        return;
      }
      preview.hidden = false;
      refreshPreviewAction();
    }

    function refreshCatalog() {
      catalogList.hidden = catalog.size === 0;
      catalogCount.textContent = catalog.size
        ? `${catalog.size} von ${CATALOG_LIMIT} Plätzen belegt.`
        : `Keine Geräte im Sitzungskatalog (0 von ${CATALOG_LIMIT} Plätzen belegt).`;
    }

    function catalogRow(model) {
      const ident = hex(model.ident, 4);
      const row = element("li", "", "gsd-entry");
      const details = element("details");
      details.setAttribute("name", "gsd-device-details");
      const summary = element("summary");
      summary.append(element("code", ident), " · ", element("bdi", model.name));
      const body = element("div", "", "gsd-entry-body");
      details.append(summary, body);
      details.addEventListener("toggle", () => {
        if (details.open) body.replaceChildren(renderModel(model));
        else body.replaceChildren();
      });
      const remove = element("button", "Entfernen");
      remove.type = "button";
      remove.setAttribute("aria-label", `Entfernen: Gerät ${ident}`);
      remove.addEventListener("click", () => {
        if (row.parentNode !== catalogList || !catalog.delete(model.ident)) return;
        const next = row.nextElementSibling || row.previousElementSibling;
        row.remove();
        refreshCatalog();
        refreshPreviewAction();
        catalogStatus.textContent = `Gerät ${ident} aus dem Sitzungskatalog entfernt.`;
        (next?.querySelector("button") || catalogTitle).focus();
      });
      row.append(details);
      if (typeof onPlan === "function") {
        const actions = element("div", "", "actions gsd-entry-actions");
        const plan = element("button", "Station planen");
        plan.type = "button";
        plan.setAttribute("aria-label", `Station planen: Gerät ${ident}`);
        const isCurrent = () => catalog.get(model.ident) === model;
        plan.addEventListener("click", () => {
          if (row.parentNode === catalogList && isCurrent()) onPlan(model, isCurrent);
        });
        actions.append(remove, plan);
        row.append(actions);
      } else {
        row.append(remove);
      }
      return row;
    }

    if (!parser || typeof parser.parse !== "function" || parser.MAX_BYTES !== 262144) {
      status.dataset.error = "true";
      status.textContent = "GSD-Import nicht verfügbar: Der lokale Parser fehlt oder ist nicht kompatibel.";
      return;
    }
    choose.disabled = false;
    if (compare && comparison && typeof bus?.compareType === "function"
        && typeof bus.onDiagnosisPlanChange === "function") {
      bus.onDiagnosisPlanChange(() => {
        if (comparison.textContent) showComparison("Busentwurf geändert. Bitte erneut vergleichen.");
      });
      compare.addEventListener("click", comparePreview);
      compare.disabled = false;
    }
    refreshCatalog();
    choose.addEventListener("click", () => {
      resetSelection(); // Opening the picker supersedes the old preview, even if canceled.
      input.click();
    });
    input.addEventListener("change", () => void selectFile(input.files?.[0]));
    discard.addEventListener("click", () => {
      resetSelection();
      status.textContent = "Dateiauswahl verworfen.";
      choose.focus();
    });
    accept.addEventListener("click", () => {
      const model = selection?.model;
      if (!model || catalogBlock(model)) return;
      const row = catalogRow(model);
      catalog.set(model.ident, model);
      catalogList.append(row);
      refreshCatalog();
      resetSelection();
      catalogStatus.textContent = `Gerät ${hex(model.ident, 4)} in den Sitzungskatalog übernommen.`;
      choose.focus();
    });
  }

  if (typeof module === "object" && module.exports) {
    module.exports = { mount };
  } else {
    const panel = document.getElementById("gsd-catalog");
    if (panel) mount(panel, window.SentinelGSD, window.SentinelBusPanel?.planStation, window.SentinelBusPanel);
  }
})();
