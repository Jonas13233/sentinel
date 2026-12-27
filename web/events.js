// Nur serverseitige Simulatorereignisse. sync() fragt keine Historie ab.
(() => {
  "use strict";

  const CAPACITY = 128;
  const RETIRED_PROJECT_LIMIT = 32;
  const MAX_UTC_MS = 253402300799999;
  const TIMEOUT_MS = 5000;
  const RESPONSE_KEYS = ["version", "project_id", "capacity", "discarded", "events"];
  const EVENT_KEYS = ["seq", "utc_ms", "kind", "mode", "message"];
  const MODES = { RUN: "RUN", STOP: "STOP", SCAN_ERROR: "STOP", RECOVERED: "RUN" };
  const LABELS = { RUN: "Moduswechsel", STOP: "Moduswechsel", SCAN_ERROR: "Scanfehler", RECOVERED: "Wiederkehr" };
  const number = new Intl.NumberFormat("de-DE");
  const uint = (value, max = Number.MAX_SAFE_INTEGER) => Number.isSafeInteger(value) && value >= 0 && value <= max;
  const owns = (object, key) => Object.prototype.hasOwnProperty.call(object, key);
  const isProjectId = (value) => typeof value === "string" && value.length === 32 && /^[0-9a-f]{32}$/.test(value);
  const exactKeys = (object, keys) => object !== null && typeof object === "object" && !Array.isArray(object)
    && Object.keys(object).length === keys.length && keys.every((key) => owns(object, key));

  function parse(data) {
    const invalid = () => { throw new Error("Ungültige Fehlerhistorie."); };
    if (!exactKeys(data, RESPONSE_KEYS)) invalid();
    const { version, project_id, capacity, discarded, events } = data;
    if (version !== 1 || !isProjectId(project_id)
      || capacity !== CAPACITY || !uint(discarded) || !Array.isArray(events) || events.length > CAPACITY
      || (discarded > 0 && events.length !== CAPACITY) || !uint(discarded + events.length)) invalid();

    const copy = [];
    for (let i = 0; i < events.length; i++) {
      const event = events[i];
      if (!exactKeys(event, EVENT_KEYS)) invalid();
      const { seq, utc_ms, kind, mode, message } = event;
      if (seq !== discarded + i + 1 || (utc_ms !== null && !uint(utc_ms, MAX_UTC_MS))
        || typeof kind !== "string" || !owns(MODES, kind) || mode !== MODES[kind]
        || typeof message !== "string" || message.length > 480 || [...message].length > 240
        || !message.trim() || /[\u0000-\u001f\u007f-\u009f\u2028-\u202e\u2066-\u2069]/u.test(message)) invalid();
      copy.push({ seq, utc_ms, kind, mode, message });
    }
    return { version, project_id, capacity, discarded, events: copy };
  }

  function consistent(previous, next) {
    if (previous?.project_id !== next.project_id) return true;
    const end = previous.discarded + previous.events.length;
    if (next.discarded + next.events.length < end) return false;
    for (const event of next.events) {
      const earlier = previous.events[event.seq - previous.discarded - 1];
      if (earlier && EVENT_KEYS.some((key) => earlier[key] !== event[key])) return false;
    }
    return true;
  }

  function mount(root) {
    const document = root.ownerDocument;
    const browser = document.defaultView;
    const button = root.querySelector("#events-fetch");
    const status = root.querySelector("#events-status");
    const list = root.querySelector("#events-list");
    let online = null;
    let pending = null;
    let latest = null;
    let showing = false;
    let projectId = null;
    let bindingRequired = false;
    let unconfirmed = false;
    const retiredProjects = new Set();

    function updateControl() {
      button.disabled = online !== true || unconfirmed;
      // Do not disable the focused native button while an online request is pending.
      button.setAttribute("aria-disabled", String(button.disabled || pending !== null));
    }

    function report(message, error = false, previous = true) {
      if (showing) {
        const heading = previous ? "Bisherige historische Momentaufnahme" : "Historische Momentaufnahme";
        const count = latest.events.length;
        const entries = count ? `${number.format(count)} von ${CAPACITY} Ereignissen im Ring.` : "Noch keine Ereignisse erfasst.";
        message += ` ${heading}: ${entries} Durch Ringüberlauf verworfen: ${number.format(latest.discarded)}.`;
      }
      status.dataset.error = String(error);
      if (status.textContent !== message) status.textContent = message;
    }

    function release(request) {
      pending = null;
      browser.clearTimeout(request.timer);
      updateControl();
    }

    function cancel() {
      if (!pending) return false;
      const request = pending;
      release(request); // A cancelled request stays invalid even if fetch or JSON reading finishes later.
      request.controller.abort();
      return true;
    }

    function selectProject(id) {
      if (projectId === id) return false;
      const replaced = projectId !== null;
      if (replaced) {
        retiredProjects.add(projectId);
        if (retiredProjects.size > RETIRED_PROJECT_LIMIT) {
          retiredProjects.delete(retiredProjects.values().next().value);
        }
      }
      projectId = id;
      latest = null;
      return replaced;
    }

    function hideHistory() {
      showing = false;
      list.hidden = true;
      list.replaceChildren();
    }

    function sync({ online: connected, projectChanged, epochChanged, eventProject }) {
      const wasOnline = online;
      const wasUnconfirmed = unconfirmed;
      const wasBound = bindingRequired;
      online = connected === true;
      let idChanged = false;
      if (online || eventProject !== undefined) {
        // A status can supply a binding even offline; a bare offline notification cannot.
        if (eventProject !== undefined) bindingRequired = true;
        unconfirmed = bindingRequired && (!isProjectId(eventProject) || retiredProjects.has(eventProject));
        if (bindingRequired && !unconfirmed) idChanged = selectProject(eventProject);
      }
      const changed = projectChanged === true || idChanged;
      const bindingStarted = bindingRequired && !wasBound;
      const canceled = (!online || changed || epochChanged === true || unconfirmed || bindingStarted) && cancel();
      const confirmationLost = unconfirmed && !wasUnconfirmed;
      if (idChanged || confirmationLost || (changed && !bindingRequired)) hideHistory();
      if (!online && (wasOnline !== false || changed || canceled || confirmationLost)) {
        report(canceled ? "Abruf abgebrochen: Simulator nicht verbunden." : "Simulator nicht verbunden.", true);
      } else if (online && unconfirmed) {
        report("Projektstand nicht bestätigt: Die Zustandsantwort enthält keine gültige aktuelle Kennung der Fehlerhistorie.", true);
      } else if (canceled) {
        report(changed ? "Abruf abgebrochen: Das Simulatorprojekt wurde gewechselt."
          : epochChanged === true ? "Abruf abgebrochen: Der Simulator meldet eine neue Laufepoche."
          : "Abruf abgebrochen: Die Projektkennung der Fehlerhistorie wurde bestätigt.", true);
      } else if (online && (!wasOnline || changed || wasUnconfirmed)) {
        report("Simulator verbunden. Historie kann manuell abgerufen werden.");
      }
      updateControl();
    }

    function element(tag, className, value) {
      const node = document.createElement(tag);
      node.className = className;
      if (value !== undefined) node.textContent = value;
      return node;
    }

    function row({ seq, utc_ms, kind, mode, message }) {
      const entry = element("li", "events-entry");
      entry.dataset.kind = kind;
      const meta = element("div", "events-meta");
      const sequence = element("span", "events-sequence", `#${number.format(seq)}`);
      let time;
      if (utc_ms === null) {
        time = element("span", "events-time", "Zeit unbekannt");
      } else {
        const iso = new Date(utc_ms).toISOString();
        const utc = `${iso.slice(8, 10)}.${iso.slice(5, 7)}.${iso.slice(0, 4)} ${iso.slice(11, 23)} UTC`;
        time = element("time", "events-time", utc);
        time.setAttribute("datetime", iso);
      }
      meta.append(sequence, time, element("span", "events-kind", LABELS[kind]),
        element("span", "events-mode", `Modus: ${mode}`));
      entry.append(meta, element("p", "events-message", message));
      return entry;
    }

    button.addEventListener("click", async () => {
      if (!online || unconfirmed || pending) return;
      if (typeof browser.AbortController !== "function" || typeof browser.fetch !== "function") {
        report("Dieser Browser unterstützt keinen abbrechbaren Abruf der Fehlerhistorie.", true);
        return;
      }
      const request = {
        controller: new browser.AbortController(), eventProject: bindingRequired ? projectId : null,
      };
      pending = request;
      request.timer = browser.setTimeout(() => {
        if (pending !== request) return;
        cancel();
        report("Abruf abgebrochen: Zeitlimit erreicht.", true);
      }, TIMEOUT_MS);
      updateControl();
      report("Fehlerhistorie wird abgerufen …");
      try {
        const response = await browser.fetch("/api/events", {
          method: "GET", cache: "no-store", redirect: "error", signal: request.controller.signal,
        });
        if (pending !== request) return;
        if (!response.ok) {
          report(response.status === 503 ? "Fehlerhistorie auf dem Simulator nicht verfügbar."
            : "Fehlerhistorie konnte nicht abgerufen werden.", true);
          return;
        }
        let snapshot;
        try {
          const data = await response.json();
          if (pending !== request) return;
          if (request.eventProject !== null && data?.project_id !== request.eventProject) {
            report("Projektstand nicht bestätigt: Die Fehlerhistorie passt nicht zur Projektkennung der Zustandsantwort. Antwort nicht übernommen.", true);
            return;
          }
          snapshot = parse(data);
        } catch {
          if (pending === request) report("Ungültige Fehlerhistorie. Antwort nicht übernommen.", true);
          return;
        }
        if (retiredProjects.has(snapshot.project_id)) {
          report("Projektstand nicht bestätigt: Die Antwort enthält eine abgelöste Projektkennung. Antwort nicht übernommen.", true);
          return;
        }
        if (!consistent(latest, snapshot)) {
          report("Veraltete oder widersprüchliche Fehlerhistorie. Antwort nicht übernommen.", true);
          return;
        }
        const rows = [];
        for (let i = snapshot.events.length - 1; i >= 0; i--) rows.push(row(snapshot.events[i]));
        list.replaceChildren(...rows);
        list.hidden = rows.length === 0;
        const switched = selectProject(snapshot.project_id);
        latest = snapshot;
        showing = true;
        report(switched ? "Neu geladenes Simulatorprojekt erkannt. Nur dessen Ereignisse werden angezeigt."
          : "Abruf abgeschlossen.", false, false);
      } catch {
        if (pending === request) report("Abruf der Fehlerhistorie fehlgeschlagen.", true);
      } finally {
        if (pending === request) release(request);
      }
    });

    // Reconnection is confirmed by the host, never by a browser 'online' event.
    browser.addEventListener?.("offline", () => sync({ online: false }));
    browser.addEventListener?.("pagehide", () => {
      if (cancel()) report("Abruf abgebrochen: Simulatorseite verlassen.", true);
    });
    updateControl();
    return { sync };
  }

  window.SentinelEvents = Object.freeze({ mount, parse });
})();
