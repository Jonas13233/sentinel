// Nur die optionale Alarmanzeige für den installierten Simulatorstand; kein eigener Poll.
(() => {
  "use strict";

  const CAPACITY = 32;
  const RETIRED_LIMIT = 32;
  const MAX_UTC_MS = 253402300799999;
  const GET_FRESH_MS = 1500;
  const ACK_TIMEOUT_MS = 3000;
  const STATUS_KEYS = ["version", "project_id", "capacity", "discarded", "revision", "alarms"];
  const ALARM_KEYS = ["seq", "kind", "active", "acknowledged", "raised_ms", "cleared_ms", "ack_ms"];
  const ACK_KEYS = ["project_id", "seq", "acknowledged", "revision"];
  const number = new Intl.NumberFormat("de-DE");
  const uint = (value) => Number.isSafeInteger(value) && value >= 0;
  const time = (value) => value === null || (uint(value) && value <= MAX_UTC_MS);
  const projectId = (value) => typeof value === "string" && /^[0-9a-f]{32}$/u.test(value) && value.length === 32;
  const exactKeys = (object, keys) => object !== null && typeof object === "object" && !Array.isArray(object)
    && Object.keys(object).length === keys.length && keys.every((key) => Object.prototype.hasOwnProperty.call(object, key));
  const total = (status) => status.discarded + status.alarms.length;
  // One revision per raise, clear and first acknowledgement (including evicted occurrences).
  const ackCount = (status) => status.revision - total(status)
    - (total(status) - (status.alarms[status.alarms.length - 1]?.active === true ? 1 : 0));
  const findAlarm = (status, seq) => status?.alarms[seq - status.discarded - 1];

  function parse(data) {
    if (!exactKeys(data, STATUS_KEYS)) return null;
    const { version, project_id, capacity, discarded, revision, alarms } = data;
    if (version !== 1 || !projectId(project_id) || capacity !== CAPACITY || !uint(discarded)
      || !uint(revision) || !Array.isArray(alarms) || alarms.length > CAPACITY
      || (discarded > 0 && alarms.length !== CAPACITY) || !uint(discarded + alarms.length)) return null;

    const snapshot = { version, project_id, capacity, discarded, revision, alarms: [] };
    let acknowledgedCount = 0;
    for (let i = 0; i < alarms.length; i++) {
      const alarm = alarms[i];
      if (!exactKeys(alarm, ALARM_KEYS)) return null;
      const { seq, kind, active, acknowledged, raised_ms, cleared_ms, ack_ms } = alarm;
      if (seq !== discarded + i + 1 || kind !== "SCAN_ERROR"
        || typeof active !== "boolean" || typeof acknowledged !== "boolean"
        || !time(raised_ms) || !time(cleared_ms) || !time(ack_ms)
        || (active && (i !== alarms.length - 1 || cleared_ms !== null))
        || (!acknowledged && ack_ms !== null)) return null;
      if (acknowledged) acknowledgedCount++;
      snapshot.alarms.push({ seq, kind, active, acknowledged, raised_ms, cleared_ms, ack_ms });
    }
    const allAcknowledged = ackCount(snapshot);
    return allAcknowledged >= acknowledgedCount && allAcknowledged <= acknowledgedCount + discarded ? snapshot : null;
  }

  function consistent(previous, next) {
    if (previous?.project_id !== next.project_id) return true;
    if (next.revision < previous.revision || next.discarded < previous.discarded || total(next) < total(previous)) return false;
    if (next.revision === previous.revision) {
      return next.discarded === previous.discarded && next.alarms.length === previous.alarms.length
        && next.alarms.every((alarm, i) => ALARM_KEYS.every((key) => alarm[key] === previous.alarms[i][key]));
    }

    // A jump can include ACKs of entries since evicted, but never undo an observed transition.
    let minimum = 0;
    let maximum = Math.max(0, next.discarded - total(previous));
    for (const old of previous.alarms) {
      if (!findAlarm(next, old.seq) && !old.acknowledged) maximum++;
    }
    for (const alarm of next.alarms) {
      const old = findAlarm(previous, alarm.seq);
      if (old && (old.raised_ms !== alarm.raised_ms
        || (!old.active && (alarm.active || old.cleared_ms !== alarm.cleared_ms))
        || (old.acknowledged && (!alarm.acknowledged || old.ack_ms !== alarm.ack_ms)))) return false;
      if (alarm.acknowledged && !old?.acknowledged) {
        minimum++;
        maximum++;
      }
    }
    const added = ackCount(next) - ackCount(previous);
    return added >= minimum && added <= maximum;
  }

  function ackRevisionLimit(snapshot, seq, lastOpen) {
    const slots = (seq - total(snapshot)) + (CAPACITY - 1);
    const active = snapshot.alarms[snapshot.alarms.length - 1]?.active === true ? 1 : 0;
    if (slots >= 0) {
      // Before eviction, each new occurrence adds at most three revisions. Only
      // retained open entries and the active fault can still change in this ring.
      const open = snapshot.alarms.filter((alarm) => !alarm.acknowledged).length;
      return snapshot.revision + 3 * slots + open + active;
    }
    // An evicted target must have been acknowledged before enough raises and
    // clears to evict it, and that ACK cannot be one of the visible transitions.
    const visibleAcks = snapshot.alarms.filter((alarm) => alarm.acknowledged
      && !findAlarm(lastOpen, alarm.seq)?.acknowledged).length;
    if (ackCount(snapshot) - ackCount(lastOpen) <= visibleAcks) return 0;
    return snapshot.revision + 2 * slots + active;
  }

  function panel(root, bind) {
    const document = root.ownerDocument;
    const rows = new Map();
    function element(tag, { id, className, text } = {}) {
      const node = document.createElement(tag);
      if (id) node.id = id;
      if (className) node.className = className;
      if (text !== undefined) node.textContent = text;
      return node;
    }

    const help = element("p", { id: "alarm-help", text: "Nur für den installierten Stand des lokalen Simulators, nicht für den lokalen Entwurf oder Live-Betrieb. Quittieren vermerkt nur die Bearbeitung eines Vorkommnisses. Die Störung wird dadurch nicht behoben und der Simulator weder gestartet noch gestoppt." });
    const statusLine = element("p", { id: "alarm-status", text: "Warte auf einen bestätigten Simulatorstand …" });
    const result = element("p", { id: "alarm-feedback" });
    result.setAttribute("role", "status");
    result.setAttribute("aria-atomic", "true");
    const snapshotView = element("div", { id: "alarm-snapshot" });
    const projectLine = element("p", { id: "alarm-project" });
    const discardedLine = element("p", { id: "alarm-discarded" });
    const empty = element("p", { id: "alarm-empty" });
    const list = element("ol", { id: "alarm-list" });
    list.setAttribute("role", "list");
    list.setAttribute("aria-label", "Scanfehler im Simulator, neueste zuerst");
    snapshotView.hidden = true;
    snapshotView.append(projectLine, discardedLine, empty, list);
    root.replaceChildren(help, statusLine, result, snapshotView);

    function text(node, value) {
      if (node.textContent !== value) node.textContent = value;
    }

    function attribute(node, name, value) {
      if (node.getAttribute(name) !== value) node.setAttribute(name, value);
    }

    function stamp(node, label, value) {
      if (node.alarmDate === value) return;
      node.alarmDate = value;
      if (value === null) {
        node.textContent = `${label}: Datum und Uhrzeit unbekannt`;
        return;
      }
      const iso = new Date(value).toISOString();
      const utc = `${iso.slice(8, 10)}.${iso.slice(5, 7)}.${iso.slice(0, 4)} ${iso.slice(11, 23)} UTC`;
      const date = element("time", { text: utc });
      date.setAttribute("datetime", iso);
      node.replaceChildren(document.createTextNode(`${label}: `), date);
    }

    function createRow(alarm, project) {
      const label = `Scanfehler #${number.format(alarm.seq)}`;
      const entry = element("li", { id: `alarm-entry-${alarm.seq}`, className: "alarm-entry" });
      const head = element("div", { className: "alarm-entry-head" });
      const condition = element("span", { className: "alarm-condition" });
      const handling = element("span", { className: "alarm-handling" });
      head.append(element("strong", { text: label }), condition, handling);
      const times = element("div", { className: "alarm-times" });
      const raised = element("span");
      const cleared = element("span");
      const ack = element("span");
      times.append(raised, cleared, ack);
      const button = element("button", { id: `alarm-ack-${alarm.seq}`, className: "alarm-ack" });
      button.type = "button";
      button.setAttribute("aria-describedby", "alarm-help alarm-status");
      const view = { label, entry, condition, handling, raised, cleared, ack, button, project, alarm };
      bind(view);
      entry.append(head, times, button);
      return view;
    }

    function render(snapshot) {
      text(projectLine, `Installierte Simulatorinstanz: ${snapshot.project_id}`);
      text(discardedLine, `Durch Ringüberlauf verdrängt: ${number.format(snapshot.discarded)}. Kapazität: ${CAPACITY} Vorkommnisse.`);
      for (const [seq, view] of rows) {
        if (view.project !== snapshot.project_id || !findAlarm(snapshot, seq)) {
          view.entry.remove();
          rows.delete(seq);
        }
      }
      for (const alarm of snapshot.alarms) {
        let view = rows.get(alarm.seq);
        if (!view) {
          view = createRow(alarm, snapshot.project_id);
          rows.set(alarm.seq, view);
          list.prepend(view.entry);
        }
        view.alarm = alarm;
        text(view.condition, alarm.active ? "Störung: aktiv" : "Störung: behoben");
        text(view.handling, alarm.acknowledged ? "Bearbeitung: quittiert" : "Bearbeitung: offen");
        stamp(view.raised, "Aufgetreten", alarm.raised_ms);
        view.cleared.hidden = alarm.active;
        if (!alarm.active) stamp(view.cleared, "Behoben", alarm.cleared_ms);
        view.ack.hidden = !alarm.acknowledged;
        if (alarm.acknowledged) stamp(view.ack, "Quittiert", alarm.ack_ms);
        text(view.button, alarm.acknowledged ? "Quittiert" : "Quittieren");
        attribute(view.button, "aria-label", `${view.label}: ${alarm.acknowledged ? "quittiert" : "quittieren"}`);
      }
    }

    return { rows, list, statusLine, snapshotView, empty, result, text, attribute, render };
  }

  function mount(root, browser = root.ownerDocument.defaultView) {
    const document = root.ownerDocument;
    const now = () => typeof browser.performance?.now === "function" ? browser.performance.now() : Date.now();
    const supportsAck = typeof browser.fetch === "function" && typeof browser.AbortController === "function";
    const retired = new Set();
    const { rows, list, statusLine, snapshotView, empty, result, text, attribute, render } =
      panel(root, view => view.button.addEventListener("click", () => acknowledge(view)));
    let latest = null; // Displayed, confirmed snapshot.
    let observed = null; // Includes fresh snapshots barred from display by the ACK gate.
    let lease = null;
    let pending = null;
    let gate = null;
    let online = false;
    let pageActive = true;
    let confirmationBoundary = 0;
    let lastGetId = 0;
    let highestStarted = 0;
    let getIdSource = null;

    function pageVisible() {
      return pageActive && !document.hidden && (document.visibilityState ?? "visible") === "visible";
    }

    function feedback(message, error = false) {
      result.dataset.error = String(error);
      text(result, message);
    }

    function clearSuccessFeedback() {
      if (result.dataset.error === "false" && result.textContent) feedback("");
    }

    function updateControls() {
      for (const view of rows.values()) {
        const allowed = !!lease && !pending && !gate && supportsAck && !view.alarm.acknowledged;
        // Unlike native disabling, this preserves focus across a poll or acknowledgement.
        attribute(view.button, "aria-disabled", String(!allowed));
        const tabIndex = allowed ? 0 : -1;
        if (view.button.tabIndex !== tabIndex) view.button.tabIndex = tabIndex;
      }
    }

    function report(message, confirmed = false, hideSnapshot = false) {
      const showing = !hideSnapshot && latest !== null;
      attribute(statusLine, "data-confirmed", String(confirmed));
      text(statusLine, message + (showing && !confirmed ? " Die Liste zeigt nur den zuletzt bestätigten Stand." : ""));
      if (snapshotView.hidden === showing) snapshotView.hidden = !showing;
      const showEmpty = showing && confirmed && latest.alarms.length === 0;
      if (empty.hidden === showEmpty) empty.hidden = !showEmpty;
      if (showEmpty) text(empty, "Keine Scanfehler in diesem Simulatorstand erfasst.");
      updateControls();
    }

    function clearLease() {
      if (lease) browser.clearTimeout(lease.timer);
      lease = null;
    }

    function expire() {
      clearLease();
      if (!pending) {
        clearSuccessFeedback();
        report("Simulatorstand nicht mehr frisch. Quittierung gesperrt.");
      }
    }

    function freshness(candidate) {
      if (!candidate || !online || !pageVisible()) return "unconfirmed";
      const beforeDeadline = now() < candidate.deadline;
      try {
        const fresh = candidate.fresh();
        if (fresh !== true) {
          // The host can reach its GET deadline before the panel's local estimate.
          return fresh === false && typeof candidate.expiredOnly === "function" && candidate.expiredOnly() === true
            ? "expired" : "unconfirmed";
        }
        return beforeDeadline && now() < candidate.deadline ? "fresh" : "expired";
      } catch {
        return "unconfirmed";
      }
    }

    function startedThrough(source) {
      try {
        const id = source();
        if (uint(id) && id > 0 && id >= highestStarted) {
          highestStarted = id;
          return id;
        }
      } catch {
        // Missing or broken ordering information must not re-enable controls.
      }
      return Infinity;
    }

    function markConfirmationBoundary() {
      if (getIdSource) confirmationBoundary = Math.max(confirmationBoundary, startedThrough(getIdSource));
    }

    function release(request, accepted = null) {
      const afterGetId = startedThrough(request.latestGetId);
      pending = null;
      browser.clearTimeout(request.timer);
      gate = { project: request.project, seq: request.seq, lastOpen: request.lastOpen, afterGetId, revision: accepted };
    }

    function cancel(message) {
      if (!pending) return;
      const request = pending;
      release(request); // Ignore all late completions, even if the implementation does not honour abort.
      request.controller.abort();
      feedback(`${message} Ergebnis nicht bestätigt.`, true);
    }

    function invalidate(message, hideSnapshot = false) {
      markConfirmationBoundary();
      clearLease();
      clearSuccessFeedback();
      cancel("Quittierung abgebrochen.");
      report(message, false, hideSnapshot);
    }

    function sync({ status, online: connected, confirmed, expired, fresh, expiredOnly, remainingMs, getId, latestGetId }) {
      const checkedAt = now();
      online = connected === true;
      if (online && pageVisible() && confirmed === false && expired === true) {
        // Only the GET lease expired; a POST already in flight has its own deadline.
        expire();
        return;
      }
      if (!online || !pageVisible() || confirmed !== true) {
        invalidate(!online ? "Keine bestätigte Verbindung zum Simulator. Quittierung gesperrt."
          : "Installierter Simulatorstand nicht bestätigt. Quittierung gesperrt.");
        return;
      }
      const upperGetId = startedThrough(latestGetId);
      if (!uint(getId) || getId === 0 || !uint(upperGetId) || getId > upperGetId) {
        invalidate("Reihenfolge der Statusabfragen nicht bestätigt. Quittierung gesperrt.");
        return;
      }
      const behindBoundary = getId <= confirmationBoundary;
      if (getId <= lastGetId || (behindBoundary && !gate)) return;
      lastGetId = getId;
      if (!behindBoundary) getIdSource = latestGetId;
      const reject = (message, hideSnapshot) => {
        if (!behindBoundary) invalidate(message, hideSnapshot);
      };
      if (status === undefined || status === null) {
        reject(status === undefined ? "Die lokale Alarmoption (--local-alarms) wird vom Simulator nicht angeboten. Quittierung gesperrt."
          : "Alarmanzeige im Simulator gestört. Quittierung gesperrt.", true);
        return;
      }
      const stale = () => reject("Simulatorstand nicht mehr frisch. Quittierung gesperrt.");
      if (!Number.isFinite(remainingMs) || remainingMs < 0 || remainingMs > GET_FRESH_MS) {
        stale();
        return;
      }
      // A late GET may disprove the current instance without granting a new lease.
      const snapshot = parse(status);
      if (!snapshot) {
        reject("Ungültiger Alarmstatus des Simulators. Quittierung gesperrt.");
        return;
      }
      if (retired.has(snapshot.project_id) || !consistent(observed, snapshot)) {
        reject("Veralteter oder widersprüchlicher Alarmstatus. Quittierung gesperrt.");
        return;
      }
      // remainingMs covers the whole GET; only GET IDs establish ordering.
      const candidate = { deadline: checkedAt + remainingMs, fresh, expiredOnly, latestGetId };
      const age = freshness(candidate);
      if (age === "unconfirmed" || (behindBoundary && age !== "fresh")) {
        stale();
        return;
      }
      if (behindBoundary) {
        // A pre-invalidation reply cannot confirm an instance switch or unlock,
        // but a plausible revision of the observed instance still counts.
        if (observed?.project_id === snapshot.project_id) observed = snapshot;
        return;
      }
      if (observed && observed.project_id !== snapshot.project_id) {
        retired.add(observed.project_id);
        if (retired.size > RETIRED_LIMIT) retired.delete(retired.values().next().value);
        if (age === "expired") {
          // Retire the old identity, but require a fresh GET to adopt the new snapshot.
          observed = null;
          feedback("");
          invalidate("Simulatorinstanz hat gewechselt. Quittierung gesperrt.");
          return;
        }
        if (pending) {
          cancel("Quittierung wegen Instanzwechsel abgebrochen.");
          report("Warte auf einen neuen bestätigten Simulatorstand. Quittierung gesperrt.");
        }
      }
      if (age === "expired") {
        expire();
        return;
      }
      observed = snapshot;
      if (pending) {
        // Track the evidence without displaying an ACK from a GET seen during the POST.
        const alarm = findAlarm(snapshot, pending.seq);
        if (alarm?.acknowledged) {
          pending.observedAck = true;
          pending.maxRevision = Math.min(pending.maxRevision, snapshot.revision);
        } else if (alarm) {
          pending.lastOpen = snapshot;
        } else if (!pending.observedAck) {
          // Revisions and ring positions alone cannot verify the evicted target's ACK.
          pending.maxRevision = 0;
        }
        pending.maxRevision = Math.min(pending.maxRevision, ackRevisionLimit(snapshot, pending.seq, pending.lastOpen));
        return;
      }
      if (gate) {
        if (getId <= gate.afterGetId || (gate.project === snapshot.project_id && gate.revision !== null && (
          snapshot.revision < gate.revision || (gate.seq > snapshot.discarded
            ? !findAlarm(snapshot, gate.seq)?.acknowledged
            : gate.revision > ackRevisionLimit(snapshot, gate.seq, gate.lastOpen))
        ))) return;
      }
      clearLease();
      // Compare with the displayed instance: a gated GET may already have changed observed.
      const changedProject = latest?.project_id !== snapshot.project_id;
      if (changedProject && latest) feedback("");
      if (changedProject || latest.revision !== snapshot.revision) render(snapshot);
      latest = snapshot;
      if (freshness(candidate) !== "fresh") {
        expire();
        return;
      }
      gate = null;
      lease = candidate;
      candidate.timer = browser.setTimeout(() => { if (lease === candidate) expire(); },
        Math.max(0, Math.floor(candidate.deadline - now())));
      report(supportsAck ? "Alarmstatus für den installierten Simulatorstand bestätigt."
        : "Alarmstatus bestätigt. Dieser Browser unterstützt keine abbrechbare Quittierung.", true);
    }

    async function acknowledge(view) {
      const alarm = findAlarm(latest, view.alarm.seq);
      if (!supportsAck || pending || gate || !lease || !alarm || alarm.acknowledged
        || latest.project_id !== view.project || rows.get(alarm.seq) !== view
        || view.entry.parentNode !== list || !root.contains(view.button)) return;
      const candidate = lease;
      if (freshness(candidate) !== "fresh" || lease !== candidate) {
        if (lease === candidate) expire();
        return;
      }
      const request = {
        project: latest.project_id, seq: alarm.seq, lastOpen: latest, observedAck: false,
        maxRevision: Math.min(3 * (alarm.seq + (CAPACITY - 1)), ackRevisionLimit(latest, alarm.seq, latest)),
        latestGetId: candidate.latestGetId,
        controller: new browser.AbortController(), deadline: now() + ACK_TIMEOUT_MS,
      };
      pending = request;
      clearLease();
      report("Quittierung läuft. Weitere Quittierungen gesperrt.");
      feedback("");
      const finish = (message, error, revision = null) => {
        release(request, revision);
        report("Warte auf einen neuen bestätigten Simulatorstand. Quittierung gesperrt.");
        feedback(message, error);
      };
      const timeout = () => {
        if (pending !== request) return;
        cancel("Quittierung abgebrochen: Zeitlimit erreicht.");
        report("Warte auf einen neuen bestätigten Simulatorstand. Quittierung gesperrt.");
      };
      request.timer = browser.setTimeout(timeout, Math.max(0, Math.floor(request.deadline - now())));
      function current() {
        if (pending !== request) return false;
        if (!online || !pageVisible() || latest?.project_id !== request.project) {
          invalidate("Installierter Simulatorstand nicht bestätigt. Quittierung gesperrt.");
          return false;
        }
        if (!(now() < request.deadline)) {
          timeout();
          return false;
        }
        return true;
      }
      try {
        const response = await browser.fetch("/api/alarms/ack", {
          method: "POST", cache: "no-store", redirect: "error", signal: request.controller.signal,
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ project_id: request.project, seq: request.seq }),
        });
        if (!current()) return;
        if (response.status !== 200 || !response.ok) {
          finish(response.status === 409 ? "Quittierung nicht bestätigt: Instanz oder Vorkommnis nicht mehr aktuell."
            : "Quittierung vom Simulator nicht bestätigt.", true);
          return;
        }
        const data = await response.json();
        if (!current()) return;
        if (!exactKeys(data, ACK_KEYS) || data.project_id !== request.project || data.seq !== request.seq
          || data.acknowledged !== true || !uint(data.revision) || data.revision <= request.lastOpen.revision
          || data.revision > request.maxRevision) {
          finish("Quittierung nicht bestätigt: Ungültige Antwort des Simulators.", true);
          return;
        }
        finish(`${view.label}: Quittierung vom Simulator bestätigt (Revision ${number.format(data.revision)}). Maßgeblich für die Liste ist der bestätigte Simulatorstand.`, false, data.revision);
      } catch {
        if (current()) finish("Quittierung nicht bestätigt: Antwort konnte nicht gelesen werden.", true);
      }
    }

    browser.addEventListener?.("offline", () => sync({ online: false, confirmed: false }));
    browser.addEventListener?.("pagehide", () => {
      pageActive = false;
      invalidate("Simulatorseite nicht aktiv. Quittierung gesperrt.");
    });
    browser.addEventListener?.("pageshow", () => {
      if (!pageActive) markConfirmationBoundary();
      pageActive = true;
    });
    document.addEventListener?.("visibilitychange", () => {
      if (!pageVisible()) invalidate("Simulatorseite nicht sichtbar. Quittierung gesperrt.");
      else markConfirmationBoundary();
    });
    return { sync };
  }

  // Eigenständige HMI: keine Engineering-Requests, kein eigener Poll oder Timer.
  // Aktualität, Rollen und Einzelangebote gehören dem HMI-Client.
  function mountOperator(root, submit) {
    let observed = null, activeRead = null, confirmed = null;
    const retired = new Set();
    const ui = panel(root, view => {
      let held;
      const remember = () => { held = activeRead; };
      view.button.addEventListener("pointerdown", remember);
      view.button.addEventListener("pointercancel", () => { held = null; });
      view.button.addEventListener("keydown", event => {
        if (!event.repeat && (event.key === " " || event.key === "Enter")) remember();
      });
      view.button.addEventListener("click", () => {
        const selected = held === undefined ? activeRead : held;
        held = undefined;
        const { seq, acknowledged } = view.alarm;
        if (!selected || selected !== activeRead || acknowledged || ui.rows.get(seq) !== view
            || ui.snapshotView.hidden || !root.contains(view.button)) return;
        submit(selected, { project_id: observed.project_id, revision: observed.revision, seq });
      });
    });

    function sync(data) {
      activeRead = null;
      const next = parse(data?.status);
      const project = next?.project_id;
      const open = next?.alarms.some(row => !row.acknowledged);
      const ackMissing = next && confirmed && confirmed.project_id === project
        && (next.revision < confirmed.revision || (next.discarded < confirmed.seq
          ? !findAlarm(next, confirmed.seq)?.acknowledged
          : confirmed.revision > ackRevisionLimit(next, confirmed.seq, observed)));
      const valid = next && !ackMissing && !retired.has(project) && consistent(observed, next)
        && data.offered === (data.canAck && open);
      if (valid) {
        const changed = observed?.project_id !== project;
        if (changed && observed) {
          retired.add(observed.project_id);
          if (retired.size > RETIRED_LIMIT) retired.delete(retired.values().next().value);
        }
        if (changed || observed.revision !== next.revision) ui.render(next);
        observed = next;
        confirmed = null;
        if (data.offered && !data.locked) activeRead = data.readId;
        ui.empty.hidden = next.alarms.length > 0;
        ui.text(ui.empty, "Keine Scanfehler erfasst.");
      }
      ui.snapshotView.hidden = !valid;
      ui.attribute(ui.statusLine, "data-confirmed", String(!!valid));
      ui.text(ui.statusLine, !data ? "Kein aktueller Alarmstand."
        : data.status === undefined ? "Scanalarme sind nicht freigeschaltet."
        : !valid ? "Alarmstand nicht bestätigt. Quittierung gesperrt."
        : !data.canAck ? "Nur Anzeige · keine Quittierberechtigung."
        : !open ? "Keine offenen Quittierungen."
        : data.locked ? "Quittierung vorübergehend gesperrt." : "Offene Scanfehler einzeln quittieren.");
      for (const { button, alarm } of ui.rows.values()) {
        const enabled = !!activeRead && !alarm.acknowledged;
        ui.attribute(button, "aria-disabled", String(!enabled));
        button.tabIndex = enabled ? 0 : -1;
      }
    }

    return { sync, expect(receipt) { confirmed = receipt; } };
  }

  const api = Object.freeze({ mount, mountOperator });
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  if (typeof window !== "undefined") window.SentinelAlarms = api;
})();
