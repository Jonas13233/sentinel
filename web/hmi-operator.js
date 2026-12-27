// Nur im separaten HTTPS-HMI-Dienst. Das Bild und seine Datei enthalten nie Rechte oder Tickets.
(() => {
  "use strict";
  const token = value => typeof value === "string" && /^[a-f0-9]{32}$/.test(value);
  const word = value => Number.isInteger(value) && value >= 0 && value <= 65535;
  const roles = ["Beobachtung", "Bedienung", "Instandhaltung", "Leitung"];

  function check(data, model) {
    const { project, stations, mode, run_epoch, access, ticket, scan_error, cycle_age_ns, watchdog } = data;
    const saved = model.snapshotProject(project);
    const operate = ["Bedienung", "Leitung"].includes(access?.role);
    const inputs = new Set(saved.symbols.filter(s => s.port === "I").map(s => s.name));
    if (!roles.includes(access?.role) || typeof access.name !== "string"
        || !/^[A-Za-z][A-Za-z0-9_.-]{0,47}$/.test(access.name)
        || !["RUN", "STOP"].includes(mode) || !token(run_epoch) || typeof scan_error !== "boolean"
        || !Number.isInteger(cycle_age_ns) || cycle_age_ns < 0 || cycle_age_ns >= 1500000000
        || (watchdog !== undefined && (watchdog !== true || !scan_error))
        || (scan_error && mode !== "STOP") || access.can_run !== (mode === "STOP" && access.role === "Leitung")
        || !Array.isArray(access.inputs) || new Set(access.inputs).size !== access.inputs.length
        || !access.inputs.every(name => inputs.has(name))
        || (operate ? !token(ticket) || !access.inputs.length : ticket !== null || access.inputs.length)
        || !Array.isArray(stations) || stations.length !== saved.addresses.length
        || !stations.every((s, i) => s.address === saved.addresses[i] && word(s.inputs)
          && word(s.outputs) && (mode === "RUN" || s.outputs === 0))) throw new Error("Unstimmiger HMI-Zustand.");
    const canAck = ["Instandhaltung", "Leitung"].includes(access.role);
    const enabled = data.alarm_status !== undefined;
    const valid = enabled && access.can_ack === canAck
      && (data.ack_ticket === null || (canAck && token(data.ack_ticket) && data.ack_ticket !== ticket));
    const alarmStatus = !enabled ? undefined : valid ? data.alarm_status : null;
    const ackTicket = valid ? data.ack_ticket : null;
    const recipeBlocked = data.recipe_token === undefined ? "Rezeptübernahme nicht freigeschaltet (--local-recipes)."
      : !operate ? "Keine Berechtigung zur Rezeptübernahme."
      : scan_error ? "Scanfehler. Keine Rezeptübernahme."
      : mode !== "STOP" || access.can_recipe !== true || inputs.size !== access.inputs.length
        || !token(data.recipe_token) || data.recipe_token === ticket || data.recipe_token === data.ack_ticket
        ? "Keine vollständige Rezeptfreigabe für dieses Projekt." : "";
    return { project: saved, stations, mode, runEpoch: run_epoch, access, ticket, fault: scan_error,
      cycleAge: cycle_age_ns / 1e6, watchdog, alarmStatus, ackTicket, recipeBlocked,
      recipeTicket: recipeBlocked ? null : data.recipe_token };
  }

  function mount(browser, model) {
    const doc = browser.document;
    const get = id => doc.getElementById("op-" + id);
    const stop = get("stop"), run = get("run"), confirm = get("confirm");
    const mode = get("mode"), status = get("status"), result = get("result");
    const listeners = new Set();
    const retiredRecipes = new Set();
    let sample = null, reading = null, writing = null, visible = true, timer = null, sequence = 0;
    let reviewed = null, reviewStart, pictureFailed = false;
    let alarms, ackProject = null;
    const alarmRoot = doc.getElementById("alarm-root");
    try {
      alarms = browser.SentinelAlarms?.mountOperator(alarmRoot, (read, target) => {
        const s = current();
        if (!s || s.readId !== read || !s.access.can_ack || !s.ackTicket || reading || writing) return;
        void send("ack", { ticket: s.ackTicket, ...target }, s);
      });
    } catch { alarmRoot.textContent = "Alarmanzeige nicht verfügbar."; }
    const available = () => visible && !doc.hidden;
    const clock = () => browser.performance.now();
    const remaining = item => {
      if (!item || !available()) return 0;
      const duration = clock() - item.start, elapsed = browser.Date.now() - item.wall;
      return duration >= 0 && elapsed >= 0 ? 1500 - item.cycleAge - Math.max(duration, elapsed) : 0;
    };
    const current = () => remaining(sample) > 0 ? sample : null;
    const sameRecipe = (a, b) => a?.recipeTicket && b.recipeTicket
      && a.access.name === b.access.name && a.access.role === b.access.role && a.runEpoch === b.runEpoch
      && model.sameProject(a.project, b.project) && a.stations.every((s, i) => s.inputs === b.stations[i].inputs);
    const sameStart = (a, b) => a && b && a.access.can_run && b.access.can_run
      && a.access.name === b.access.name && a.runEpoch === b.runEpoch && a.fault === b.fault && a.watchdog === b.watchdog
      && model.sameProject(a.project, b.project) && a.stations.every((s, i) => s.inputs === b.stations[i].inputs);
    const update = (node, text) => { if (node.textContent !== text) node.textContent = text; };

    function paint(message) {
      const now = current();
      if (!sameStart(reviewed, now)) {
        reviewed = null;
        confirm.checked = false;
      }
      confirm.disabled = !now?.access.can_run;
      run.disabled = !!reading || !reviewed || !confirm.checked;
      stop.disabled = writing?.action === "stop";
      update(mode, now?.mode ?? "Unbekannt");
      if (ackProject && now && now.alarmStatus?.project_id !== ackProject) {
        update(result, "");
        ackProject = null;
      }
      if (now?.mode === "RUN" && result.dataset.action === "stop") {
        update(result, "Nach STOP erneut RUN gemeldet. Aktuellen Zustand prüfen.");
        delete result.dataset.action;
      }
      if (now) mode.dataset.mode = now.mode;
      else delete mode.dataset.mode;
      update(get("user"), now ? now.access.name + " · " + now.access.role : "Kein bestätigter Benutzer.");
      update(status, message ?? (!now ? "Kein aktueller Zustand bestätigt."
        : now.watchdog ? "Zyklustakt wieder da · STOP nach Taktausfall. Eingänge und Ursache vor RUN prüfen."
        : now.fault ? "Scanfehler · STOP. Ursache vor dem Neustart prüfen."
          : now.access.inputs.length ? "Eingänge freigegeben: " + now.access.inputs.join(", ")
          : now.access.can_ack ? "Keine Eingabefreigabe. Quittierrecht für Scanalarme." : "Nur Beobachtung."));
      update(get("program"), now?.project.program ?? "");
      update(get("inputs"), now ? now.stations.map(s => "S" + s.address + " · IW " + s.inputs).join("\n") : "");
      // Ein Fehler im lokalen Bild darf insbesondere keinen STOP unterbrechen.
      for (const listener of listeners) {
        try { listener(); } catch { pictureFailed = true; }
      }
      if (pictureFailed) {
        doc.getElementById("hmi-panel").hidden = true;
        confirm.disabled = run.disabled = true;
        update(status, "Bildfehler. Bedienung gesperrt, STOP bleibt verfügbar. Seite neu laden.");
      }
      try {
        alarms?.sync(now && { status: now.alarmStatus, canAck: now.access.can_ack, readId: now.readId,
          offered: !!now.ackTicket, locked: !!reading || pictureFailed });
      } catch {
        alarms = null;
        alarmRoot.textContent = "Alarmanzeige gestört. Quittierung gesperrt.";
      }
    }

    function clear(message) {
      sample = null;
      browser.clearTimeout(timer);
      timer = null;
      paint(message);
    }

    function expire(item) {
      if (sample !== item) return;
      const left = remaining(item);
      if (left > 0) timer = browser.setTimeout(() => expire(item), Math.ceil(left));
      else clear();
    }

    const options = () => ({ mode: "same-origin", redirect: "error", cache: "no-store",
      signal: browser.AbortSignal.timeout(3000) });

    async function poll() {
      if (sample && !current()) clear();
      if (reading || writing || !available()) return;
      const item = { start: clock(), wall: browser.Date.now(), readId: ++sequence };
      reading = item;
      try {
        if (sample) paint();
        const response = await browser.fetch("/api/hmi/state", options());
        if (!response.ok) {
          const stalled = response.status === 503 && (await response.json())?.code === "CYCLE_TIMEOUT";
          if (reading === item) clear(stalled ? "Zyklustakt ausgefallen. Keine aktuellen Werte. STOP bleibt bedienbar."
            : response.status === 403 ? "Keine Leseberechtigung." : "Abruf fehlgeschlagen.");
          return;
        }
        const data = check(await response.json(), model);
        if (reading !== item) return;
        if (retiredRecipes.has(data.runEpoch)) {
          clear("Überholter Stand vor einer Rezeptübernahme. Neuer Abruf erforderlich.");
          return;
        }
        item.cycleAge = data.cycleAge;
        if (!(remaining(item) > 0)) { clear(); return; }
        if (sample && !current()) clear();
        // Nur eine lokale Vorschaukennung weiterreichen. Jeder GET ersetzt das echte Angebot.
        if (data.recipeTicket) {
          data.previewKey = sameRecipe(sample, data) ? sample.previewKey : item.readId.toString(16).padStart(32, "0");
        }
        browser.clearTimeout(timer);
        reading = null;
        sample = Object.assign(item, data, { receivedAt: browser.Date.now() });
        paint();
        expire(item);
      } catch {
        if (reading === item) clear("Kein gültiger HMI-Zustand empfangen.");
      } finally {
        if (reading === item) reading = null;
      }
    }

    async function send(action, body, expected) {
      if (action === "stop" ? writing?.action === "stop" : writing) return;
      const job = { action };
      const request = { ...options(), method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body) };
      if (action !== "stop" && (pictureFailed || reading || !expected || expected !== current())) {
        update(result, "Nicht gesendet. Neuen Zustand prüfen.");
        if (!current()) clear();
        return;
      }
      writing = job;
      reading = null;
      ackProject = null;
      delete result.dataset.action;
      update(result, "");
      clear(action === "stop" ? "STOP angefordert …" : action === "ack" ? "Quittierung läuft …" : "Änderung angefordert …");
      try {
        if (writing !== job) return;
        if (expected && (pictureFailed || !(remaining(expected) > 0))) {
          update(result, "Nicht gesendet. Bestätigung abgelaufen.");
          return;
        }
        const response = await browser.fetch("/api/hmi/" + action, request);
        const data = await response.json();
        if (writing !== job) return;
        if (response.ok && action === "recipe") {
          if (Object.keys(data).length !== 3 || data.accepted !== true || data.mode !== "STOP"
              || !token(data.run_epoch) || data.run_epoch === expected.runEpoch
              || retiredRecipes.has(data.run_epoch)) throw new Error();
          retiredRecipes.add(expected.runEpoch);
          if (retiredRecipes.size > 32) retiredRecipes.delete(retiredRecipes.values().next().value);
          update(result, "Rezept im STOP angenommen. Aktuelles Eingangsabbild erneut prüfen.");
          return true;
        } else if (response.ok && action === "ack") {
          if (Object.keys(data).length !== 4 || data.acknowledged !== true || data.project_id !== body.project_id
              || data.seq !== body.seq || !Number.isSafeInteger(data.revision)
              || data.revision !== body.revision + 1) throw new Error();
          alarms.expect(data);
          ackProject = data.project_id;
          update(result, "Quittierung für Scanfehler #" + data.seq + " bestätigt. Alarmstand erneut prüfen.");
        } else if (response.ok && (action === "stop" ? data.mode === "STOP" : data.accepted === true)) {
          result.dataset.action = action;
          update(result, action === "stop" ? "STOP bestätigt." : "Auftrag angenommen. Zustand erneut prüfen.");
        } else if (action === "recipe" && response.status === 409) {
          update(result, "Rezept abgelehnt: Stand oder Angebot überholt. Nur einen Tab pro Benutzer verwenden und erneut vorprüfen.");
        } else if (response.status === 403 || response.status === 409) {
          update(result, "Auftrag abgelehnt. Rechte und aktuellen Stand prüfen.");
        } else throw new Error();
      } catch {
        const label = action === "stop" ? "STOP" : action === "ack" ? "Quittierung" : "Änderung";
        if (writing === job) update(result, label + " nicht bestätigt. Zustand prüfen.");
      } finally {
        if (writing === job) {
          writing = null;
          clear();
          void poll();
        }
      }
    }

    browser.SentinelRecipeBridge = Object.freeze({
      async apply(payload) {
        const s = current();
        if (reading || writing || pictureFailed || !s?.recipeTicket || browser.navigator?.onLine === false
            || s.previewKey !== payload?.recipe_token || s.runEpoch !== payload.run_epoch
            || !model.sameProject(s.project, payload.expected)) return false;
        const inputs = s.stations.map(({ address, inputs }) => ({ address, inputs }));
        const points = s.project.symbols.filter(point => point.port === "I");
        if (!Array.isArray(payload.inputs) || inputs.length !== payload.inputs.length
            || !inputs.every((row, i) => row.address === payload.inputs[i]?.address && row.inputs === payload.inputs[i].inputs)
            || !Array.isArray(payload.values) || points.length !== payload.values.length) return false;
        const values = [];
        for (const [i, { name }] of points.entries()) {
          const entry = payload.values[i];
          if (entry?.name !== name || typeof entry.value !== "boolean") return false;
          values.push({ name, value: entry.value });
        }
        return (await send("recipe", { expected: s.project, run_epoch: s.runEpoch,
          recipe_token: s.recipeTicket, inputs, values, confirmed: true }, s)) === true;
      },
    });

    confirm.parentNode.addEventListener("pointerdown", () => { reviewStart = current(); });
    confirm.parentNode.addEventListener("pointercancel", () => { reviewStart = null; });
    confirm.addEventListener("keydown", event => {
      if (event.key === " " && !event.repeat) reviewStart = current();
    });
    confirm.addEventListener("change", () => {
      const active = current();
      const unchanged = reviewStart === undefined || sameStart(reviewStart, active);
      reviewStart = undefined;
      reviewed = unchanged && confirm.checked && active?.access.can_run ? active : null;
      paint();
    });
    run.addEventListener("click", () => {
      const active = current();
      if (!run.disabled && confirm.checked && sameStart(reviewed, active)) {
        void send("run", { ticket: active.ticket, confirmed: true }, active);
      } else paint();
    });
    stop.addEventListener("click", () => { void send("stop", {}); });
    function interrupt() {
      reading = null;
      clear();
    }
    browser.addEventListener("offline", interrupt);
    browser.addEventListener("pagehide", () => { visible = false; interrupt(); });
    browser.addEventListener("pageshow", () => { visible = true; });
    doc.addEventListener("visibilitychange", () => { if (doc.hidden) interrupt(); });
    clear();
    void poll();
    browser.setInterval(poll, 750);
    return Object.freeze({
      subscribe(fn) { listeners.add(fn); return () => listeners.delete(fn); },
      get() {
        const s = current();
        if (!s) return null;
        const { project, stations, mode, readId, receivedAt, runEpoch } = s;
        return { project, stations, mode, readId, receivedAt, runEpoch, inputs: s.access.inputs,
          refreshing: !!reading, recipeToken: s.previewKey, recipeBlocked: s.recipeBlocked };
      },
      setInput(symbol, value, readId) {
        const s = current();
        if (!s || s.readId !== readId || !s.access.inputs.includes(symbol) || typeof value !== "boolean") return;
        void send("input", { ticket: s.ticket, symbol, value }, s);
      },
    });
  }

  if (typeof module === "object" && module.exports) module.exports = { check, mount };
  if (typeof window !== "undefined" && window.document?.getElementById("op-stop")) {
    window.SentinelSimulatorSnapshot = mount(window, window.SentinelHMIModel);
  }
})();
