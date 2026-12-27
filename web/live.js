(() => {
  "use strict";

  const POLL_MS = 2000;
  const RUN_POLL_MS = 200;
  const STALE_MS = 60000;
  const PROGRAM_FRESH_MS = 1500;
  const PROGRAM_ACK_MS = 350;
  const BENCH_CONFIRM_MS = 30000;
  const RETIRED_FEEDBACK_LIMIT = 32;
  const MAX_WAIT_MS = 800;
  const API = "/api/live";
  const PATH = "Ausgang S2.Q0 → Eingang S3.I1";
  const BENCH_CONFIRMATION = "Ich bestätige: isolierter Prüfstand ohne zweiten Master; nur das Schütz an S2.Q0, Hilfskontakt an S3.I1. Lastkreise getrennt, S3.I0 AUS und physische Abschaltung griffbereit.";
  const START_PENDING = "Programmstart wird angefordert …";
  const RESET_PENDING = "Reset wird angefordert …";
  const INSTALL_UNKNOWN = "Übertragung nicht bestätigt: Ergebnis unklar. Der Dienststand kann sich geändert haben. Aktuellen Live-Status prüfen; keine automatische Wiederholung.";
  const INSTALL_STOP_UNKNOWN = "Übernahme möglicherweise bereits erfolgt – Ergebnis unklar. STOP löscht den Dienststand nicht.";
  const BUSY = { idle: "Bereit", scan: "Stationsscan läuft", program: "Hardware-Programmbetrieb belegt", reset: "Ruhelage wird geprüft" };
  const RIGHTS = {
    Beobachtung: [false, false], Bedienung: [true, false],
    Instandhaltung: [false, true], Leitung: [true, true],
  };
  class AccessError extends Error {}

  function validAccess(access) {
    return access && typeof access === "object" && Object.keys(access).length === 4
      && ["name", "role", "can_program", "can_reset"].every((key) => Object.hasOwn(access, key))
      && typeof access.name === "string" && access.name.length <= 48
      && /^[A-Za-z]/.test(access.name) && !/[^A-Za-z0-9_.-]/.test(access.name)
      && typeof access.role === "string" && Object.hasOwn(RIGHTS, access.role)
      && access.can_program === RIGHTS[access.role][0] && access.can_reset === RIGHTS[access.role][1];
  }

  function sameAccess(previous, current) {
    return previous.name === current.name && previous.role === current.role
      && previous.can_program === current.can_program && previous.can_reset === current.can_reset;
  }
  const PROGRAM_PHASE = {
    idle: "Kein laufendes Programm bestätigt",
    checking: "Programm wird geprüft; noch kein Zyklus quittiert",
    running: "Programmzyklus quittiert",
    stopping: "Programm wird gestoppt",
    stale: "Keine frische Zyklusquittung",
  };
  const ET200L = 0x0017;
  const FEEDBACK_NEUTRAL = "Rückmeldung nicht bestätigt.";
  const FEEDBACK_MISSING = "Rückmeldung fehlt.";
  const FEEDBACK_STALE = "Rückmeldung veraltet.";

  function programClock(wall = Date.now()) {
    return { wall, monotonic: globalThis.performance?.now() ?? wall };
  }

  function freshTime(since, limit, now = programClock()) {
    // Die Wanduhr erfasst auch Schlafpausen, die monotone Uhr überbrückt Uhrkorrekturen.
    const wall = now.wall - since.wall;
    const monotonic = now.monotonic - since.monotonic;
    return wall >= 0 && wall < limit && monotonic >= 0 && monotonic < limit;
  }

  function freshProgramTime(since, now = programClock()) {
    return freshTime(since, PROGRAM_FRESH_MS, now);
  }

  function hex(text, length) {
    return typeof text === "string" && text.length === length && !/[^0-9a-f]/.test(text);
  }

  function exactKeys(value, ...keys) {
    return value && typeof value === "object" && !Array.isArray(value)
      && Object.keys(value).length === keys.length && keys.every((key) => Object.hasOwn(value, key));
  }

  function installedIdentity(value) {
    return exactKeys(value, "id", "sha256") && hex(value.id, 32) && hex(value.sha256, 64);
  }

  function installedOf(snapshot) {
    const value = snapshot?.installed;
    return value == null ? null : installedIdentity(value) ? value : undefined;
  }

  function sameInstalled(a, b) {
    return a === null ? b === null : Boolean(a && b && a.id === b.id && a.sha256 === b.sha256);
  }

  function validBenchSource(source) {
    return source.length <= 8192 && [...source].length <= 4096 && !/[\uD800-\uDFFF]/u.test(source);
  }

  function programResponseDelay(queried, at, waitMs) {
    // Nur plausibel gemeldete Wartezeit vor dem Snapshot zählt nicht zum Alter.
    const elapsed = Math.max(at.wall - queried.wall, at.monotonic - queried.monotonic);
    const waited = Number.isInteger(waitMs) && waitMs >= 0 && waitMs <= MAX_WAIT_MS && waitMs <= elapsed
      ? waitMs : 0;
    return Math.max(0, elapsed - waited);
  }

  function validProgramStatus(value) {
    const duration = (ms) => Number.isFinite(ms) && ms >= 0;
    const identity = (item) => item === null || (item && hex(item.id, 32) && hex(item.sha256, 64));
    return value && typeof value.phase === "string" && Object.hasOwn(PROGRAM_PHASE, value.phase)
      && identity(value.candidate) && identity(value.current) && identity(value.last)
      && Number.isSafeInteger(value.cycles) && value.cycles >= 0
      && (value.age_ms === null || duration(value.age_ms))
      && ((value.min_ms === null && value.mean_ms === null && value.max_ms === null)
        || (duration(value.min_ms) && duration(value.mean_ms) && duration(value.max_ms)
          && value.min_ms <= value.mean_ms && value.mean_ms <= value.max_ms));
  }

  function validFeedbackStatus(value, program) {
    const bits = ["expected", "actual", "command", "waiting"];
    return value && typeof value === "object" && Object.keys(value).length === 7
      && ["run_id", "cycle", "age_ms", ...bits].every((key) => Object.hasOwn(value, key))
      && value.run_id === program.current.id && value.cycle === program.cycles
      && Number.isFinite(value.age_ms) && value.age_ms >= program.age_ms
      && bits.every((key) => typeof value[key] === "boolean")
      && (value.cycle !== 1 || (!value.expected && !value.actual && !value.waiting))
      && (!value.waiting || (!value.command && !value.expected));
  }

  function validStatus(data) {
    return data && typeof data.busy === "string" && Object.hasOwn(BUSY, data.busy)
      && typeof data.enabled === "boolean" && typeof data.ticket === "string" && typeof data.message === "string"
      && (data.scan_error === null || typeof data.scan_error === "string")
      && (data.scanned_at === null || (Number.isFinite(data.scanned_at)
        && Number.isFinite(new Date(data.scanned_at * 1000).getTime())))
      && Array.isArray(data.stations) && data.stations.every((station) => station
        && Number.isInteger(station.address) && station.address >= 0 && station.address <= 126
        && Number.isInteger(station.ident) && station.ident >= 0 && station.ident <= 0xffff);
  }

  function mount() {
    const root = document.getElementById("live-control");
    if (!root) return;

    function element(tag, label = "") {
      const node = document.createElement(tag);
      node.textContent = label;
      return node;
    }

    const status = element("p", "Lade Live-Status …");
    status.setAttribute("role", "status");
    const userStatus = element("p");
    userStatus.setAttribute("role", "status");
    const scan = element("p");
    const details = element("p");
    const cycle = element("p");
    const feedback = element("section");
    const feedbackHeading = element("h3", "Aktueller Soll/Ist-Vergleich am Prüfstand");
    feedbackHeading.id = "live-feedback-heading";
    feedback.setAttribute("aria-labelledby", feedbackHeading.id);
    const feedbackResult = element("p", FEEDBACK_NEUTRAL);
    feedbackResult.setAttribute("role", "status");
    const feedbackValues = element("p");
    const feedbackCommand = element("p");
    const feedbackWaiting = element("p");
    feedbackValues.hidden = feedbackCommand.hidden = feedbackWaiting.hidden = true;
    feedback.append(feedbackHeading, feedbackResult, feedbackValues, feedbackCommand, feedbackWaiting,
      element("p", "Busquittung ist keine Kontaktbestätigung. Softwarediagnose, keine physische Verifikation."));
    const history = element("details");
    const trace = element("pre");
    history.append(element("summary", "Historische E/A-Wechsel (bis zu 32, seit RUN)"), trace);
    const stations = element("ul");
    stations.setAttribute("aria-label", "Reale PROFIBUS-Stationen");
    const stop = element("button", "Programm stoppen");
    const reset = element("button", "Sperre zurücksetzen");
    reset.type = "button";
    const editorLabel = element("label", "Lokaler ST-Entwurf für die reale Hardware:");
    const editor = element("textarea");
    editor.rows = 6;
    editor.maxLength = 4096;
    editor.spellcheck = false;
    editor.value = "S2.Q0 := S3.I0;";
    try { editor.value = window.localStorage.getItem("sentinel.live.st") ?? editor.value; } catch {}
    let draftRevision = 0;
    editor.addEventListener("input", () => {
      draftRevision++;
      try { window.localStorage.setItem("sentinel.live.st", editor.value); } catch {}
      draftChanged();
    });
    editorLabel.append(editor);
    const importLabel = element("label", "Simulator-Export als ST-Entwurf laden (JSON): ");
    const file = element("input");
    file.type = "file";
    file.accept = ".json,application/json";
    importLabel.append(file);
    const importResult = element("p");
    const programInfo = element("p");
    const programStats = element("p");
    programStats.hidden = true;
    const comparison = element("p");
    comparison.setAttribute("role", "status");
    file.addEventListener("change", async () => {
      const selected = file.files?.[0];
      file.value = "";
      if (!selected) return;
      const revision = ++draftRevision;
      draftChanged();
      try {
        if (selected.size > 65536) throw new Error();
        const text = await selected.text();
        if (revision !== draftRevision) return;
        const project = JSON.parse(text);
        if (project?.version !== 1 || !Array.isArray(project.addresses)
            || typeof project.program !== "string" || project.program.length > editor.maxLength) throw new Error();
        if (!window.confirm("Aktuellen ST-Entwurf durch den Import ersetzen? Es wird nichts geschaltet.")
            || revision !== draftRevision) return;
        editor.value = project.program;
        draftRevision++;
        try { window.localStorage.setItem("sentinel.live.st", editor.value); } catch {}
        importResult.textContent = "Nur Entwurf geladen. Simulierte Adressen an die reale Verdrahtung anpassen.";
        draftChanged();
      } catch {
        if (revision === draftRevision) {
          importResult.textContent = "Kein gültiger SENTINEL-Projektexport (ST maximal 4096 Zeichen).";
        }
      }
    });
    const installedPanel = element("section");
    installedPanel.id = "live-installed";
    const installedHeading = element("h3", "Dienststand im RAM");
    installedHeading.id = "live-installed-heading";
    installedPanel.setAttribute("aria-labelledby", installedHeading.id);
    const installedStatus = element("p");
    installedStatus.id = "live-installed-status";
    const installedComparison = element("p");
    installedComparison.id = "live-installed-comparison";
    installedComparison.setAttribute("role", "status");
    const benchLabel = element("label");
    const benchConfirmed = element("input");
    benchConfirmed.type = "checkbox";
    benchConfirmed.id = "live-bench-confirmed";
    benchLabel.append(benchConfirmed, element("span", "Prüfstand bestätigt. " + BENCH_CONFIRMATION));
    const previewButton = element("button", "Übertragung prüfen");
    previewButton.type = "button";
    previewButton.id = "live-install-preview";
    const truth = element("ul");
    truth.id = "live-install-truth";
    truth.setAttribute("aria-label", "Vier Sollwerte der Übertragungsvorschau");
    const warning = element("p");
    warning.id = "live-install-warning";
    warning.setAttribute("role", "alert");
    const installButton = element("button", "In Dienst-RAM übertragen");
    installButton.type = "button";
    installButton.id = "live-install";
    const installResult = element("p");
    installResult.id = "live-install-result";
    installResult.setAttribute("role", "status");
    installedPanel.append(installedHeading,
      element("p", "Festes V1-Prüfstandsprofil: Master 0, Stationen 2 und 3. S2.Q0 wird nur aus S3.I0 (Schalter) und S3.I1 (Hilfskontakt) berechnet."),
      element("p", "ST-Eingabe und Import ändern nur den lokalen Entwurf. Nur die Leitung darf ihn in den flüchtigen Dienst-RAM übernehmen. Vorschau und Übernahme führen nichts aus. STOP löscht den Dienststand nicht; nach einem Dienstneustart ist eine neue Übernahme nötig."),
      installedStatus, installedComparison, benchLabel,
      element("p", "Die Prüfstandsbestätigung gilt höchstens 30 Sekunden und wird bei Änderungen ungültig. Ein Hardwarestart braucht eine separate Bestätigung."),
      previewButton, truth, warning, installButton, installResult);
    const deploy = element("button", "Programm auf Hardware starten …");
    deploy.type = "button";
    stop.type = "button";
    const startResult = element("p");
    const stopResult = element("p");
    const resetResult = element("p");
    for (const result of [startResult, stopResult, resetResult]) result.setAttribute("role", "status");
    root.replaceChildren(
      element("h2", "Programmsteuerung · Reale Hardware (kein Simulator)"),
      element("p", "Verdrahtung: " + PATH + ". Der Web-Stopp braucht eine erreichbare HTTPS-Verbindung und ersetzt keinen Not-Halt."),
      userStatus, status, scan, feedback, details, cycle, history, stations,
      element("h2", "Hardware programmieren · Structured Text"),
      element("p", "Eine Zuweisung an S2.Q0; Eingänge: S3.I0 (Schalter) und S3.I1 (Hilfskontakt). AND, OR, XOR, NOT, TRUE, FALSE und Klammern sind möglich. Der Entwurf startet nicht automatisch."),
      importLabel, importResult, editorLabel, programInfo, programStats, comparison,
      element("p", "Der Vergleich mit dem quittierten Lauf betrifft nur den ST-Text, nicht die physische Rückmeldung."),
      installedPanel, deploy, stop, reset, startResult, stopResult, resetResult,
      element("p", "Der Pi führt den bestätigten Programmstand auch bei geschlossenem Browser aus. Der Ausgang kann ohne Zeitlimit EIN bleiben. STOP und Fehlerüberwachung bleiben wirksam. Kein automatischer Wiederanlauf. Schalter zum Start AUS."),
    );

    let data = null;
    let connection = "Lade Live-Status …";
    let accessBlocked = false;
    let received = 0;
    let serverTime = 0;
    let reading = false;
    let starting = false;
    let stopping = false;
    let generation = 0;
    let lastQuery = -Infinity;
    let stationVersion = "";
    let programSample = null;
    let feedbackRun = null;
    const retiredFeedbackRuns = new Set();
    let feedbackProbe = null;
    let feedbackNote = FEEDBACK_NEUTRAL;
    let feedbackTimer = null;
    let visibilityRevision = 0;
    let pageHidden = false;
    let fingerprint = null;
    let approval = null;
    let review = null;
    let shownReview;
    let transfer = null;
    let attemptedInstallTicket = null;
    const msFormat = new Intl.NumberFormat("de-DE", { maximumFractionDigits: 2 });
    const ms = (value) => msFormat.format(value) + " ms";

    async function digestDraft(source) {
      try {
        const subtle = window.crypto?.subtle;
        if (!subtle || /[\uD800-\uDFFF]/u.test(source)) return null;
        const bytes = new TextEncoder().encode("sentinel-bench-st-v1\n" + source.replace(/\r\n?/g, "\n"));
        const hash = await subtle.digest("SHA-256", bytes);
        return Array.from(new Uint8Array(hash), (byte) => byte.toString(16).padStart(2, "0")).join("");
      } catch {
        return null;
      }
    }

    function fingerprintDraft(source) {
      const draft = fingerprint = { source, hash: undefined };
      void digestDraft(source).then((hash) => {
        if (fingerprint !== draft) return;
        draft.hash = hash;
        renderDraft();
      });
    }

    function draftHash() {
      if (fingerprint?.source !== editor.value) fingerprintDraft(editor.value);
      return fingerprint.hash;
    }

    function renderDraft() {
      renderProgram();
      renderEditorActions();
    }

    function draftChanged() {
      revokeApproval("ST-Entwurf geändert. Prüfstand und Übertragung neu prüfen.");
      renderDraft();
    }

    function renderProgram() {
      if (programSample && !freshProgramTime(programSample.at)) programSample = null;
      const sample = programSample?.status;
      let info = "Kein frischer Programmstatus";
      let result = "ST-Text nicht vergleichbar.";
      let stats = "";
      if (document.hidden || pageHidden) {
        info = "Programmstatus im Hintergrund nicht bestätigt";
      } else if (stopping) {
        info = "Stopp angefordert; Programmstatus nicht bestätigt";
      } else if (!starting && !connection && programSample) {
        if (!sample) {
          info = "Programmstatus nicht verfügbar oder unbekannt";
        } else {
          let phase = PROGRAM_PHASE[sample.phase];
          if (sample.phase === "running") {
            if (data.locked !== false || data.enabled !== false || data.scan_error !== null || data.busy !== "program"
                || sample.candidate !== null || !sample.current || !sample.last
                || sample.last.id !== sample.current.id || sample.last.sha256 !== sample.current.sha256
                || !sample.cycles || (sample.cycles === 1) !== (sample.min_ms === null)) {
              phase = "Kein gültiger laufender Programmstand bestätigt";
            } else if (sample.age_ms === null || sample.age_ms + programSample.responseDelay >= PROGRAM_ACK_MS) {
              phase = "Keine frische Zyklusquittung";
            } else {
              phase += " (Quittungsalter bei Abfrage: " + ms(sample.age_ms) + ")";
              const hash = draftHash();
              if (hash === undefined) result = "ST-Textvergleich wird lokal berechnet …";
              else if (hash !== null) {
                result = hash === sample.current.sha256
                  ? "ST-Text stimmt mit dem quittierten Programmstand der letzten bestätigten Abfrage überein."
                  : "ST-Text weicht vom quittierten Programmstand der letzten bestätigten Abfrage ab.";
              }
            }
          }
          info = "Stand der letzten bestätigten Abfrage: " + phase;
          stats = "Quittierte Programmzyklen: " + sample.cycles;
          if (sample.cycles > 1 && sample.min_ms !== null) {
            stats += " · Zyklusintervalle: Minimum " + ms(sample.min_ms) + " · Mittel " + ms(sample.mean_ms)
              + " · Maximum " + ms(sample.max_ms);
          }
        }
      }
      if (programInfo.textContent !== info) programInfo.textContent = info;
      if (programStats.textContent !== stats) {
        programStats.textContent = stats;
        programStats.hidden = !stats;
      }
      if (comparison.textContent !== result) comparison.textContent = result;
    }

    function clearFeedback(note = FEEDBACK_NEUTRAL) {
      if (feedbackTimer !== null) clearTimeout(feedbackTimer);
      feedbackTimer = feedbackProbe = null;
      feedbackNote = note;
    }

    function feedbackAge(probe, now) {
      const wall = now.wall - probe.at.wall;
      const monotonic = now.monotonic - probe.at.monotonic;
      return wall >= 0 && monotonic >= 0 ? probe.age + Math.max(wall, monotonic) : Infinity;
    }

    function renderFeedback() {
      if (document.hidden || pageHidden || connection || starting || stopping) clearFeedback();
      else if (feedbackProbe && feedbackAge(feedbackProbe, programClock()) >= PROGRAM_ACK_MS) clearFeedback(FEEDBACK_STALE);
      const probe = feedbackProbe?.record;
      const bit = (value) => value ? "EIN" : "AUS";
      const result = probe ? (probe.expected === probe.actual ? "Stimmt überein"
        : "Abweichung – Nachführung ausstehend") : feedbackNote;
      if (feedbackResult.textContent !== result) feedbackResult.textContent = result;
      const values = probe ? "Zyklus " + probe.cycle + ": S2.Q0 Soll bei Abtastung: " + bit(probe.expected)
        + " ↔ S3.I1 Hilfskontakt (Ist): " + bit(probe.actual) : "";
      const command = probe ? "Danach gesendeter und busquittierter S2-Befehl (S2.Q0): " + bit(probe.command) : "";
      const waiting = probe?.waiting ? "Warten vor Wiedereinschalten: S3.I1 noch nicht stabil offen." : "";
      for (const [node, text] of [[feedbackValues, values], [feedbackCommand, command], [feedbackWaiting, waiting]]) {
        if (node.textContent !== text) {
          node.textContent = text;
          node.hidden = !text;
        }
      }
    }

    function armFeedbackExpiry(probe) {
      feedbackTimer = setTimeout(() => {
        if (feedbackProbe !== probe) return;
        feedbackTimer = null;
        // Der Timer weckt nur; renderFeedback prüft das tatsächliche Alter erneut.
        renderFeedback();
        if (feedbackProbe === probe) armFeedbackExpiry(probe);
      }, Math.max(0, PROGRAM_ACK_MS - feedbackAge(probe, programClock())));
    }

    function rememberRetiredFeedbackRun(id) {
      retiredFeedbackRuns.add(id);
      if (retiredFeedbackRuns.size > RETIRED_FEEDBACK_LIMIT) {
        retiredFeedbackRuns.delete(retiredFeedbackRuns.values().next().value);
      }
    }

    function retireFeedbackRun() {
      if (feedbackRun) rememberRetiredFeedbackRun(feedbackRun.id);
      feedbackRun = null;
      clearFeedback();
    }

    function confirmFeedback(program, at, responseDelay, timely) {
      // Sperre oder Busstatus allein entwerten nur die Anzeige, nicht die Laufkennung.
      const idle = data.busy === "idle";
      const ended = timely && typeof data.locked === "boolean"
        && ((program?.phase === "idle" && data.busy !== "program")
          || (program?.phase === "stopping" && data.busy === "program" && data.scan_error === null))
        && program.current === null && program.candidate === null
        && (!data.enabled || (idle && !data.locked && data.scan_error === null))
        && (data.can_reset !== true || (idle && data.locked && data.scan_error === null))
        && (!feedbackRun || program.last?.id !== feedbackRun.id || program.last.sha256 === feedbackRun.sha256);
      if (ended) {
        retireFeedbackRun();
        if (program.last) rememberRetiredFeedbackRun(program.last.id);
        return;
      }
      if (data.locked !== false || data.busy !== "program" || data.scan_error !== null
          || data.enabled !== false || data.can_reset === true) {
        clearFeedback();
        return;
      }
      if (program?.phase !== "running" || !program.current || program.candidate !== null || !program.last
          || program.last.id !== program.current.id || program.last.sha256 !== program.current.sha256
          || !program.cycles || program.age_ms === null || (program.cycles === 1) !== (program.min_ms === null)) {
        clearFeedback(program?.phase === "stale" ? FEEDBACK_STALE : FEEDBACK_NEUTRAL);
        return;
      }

      const identity = program.current;
      if (retiredFeedbackRuns.has(identity.id) || (feedbackRun?.id === identity.id && feedbackRun.sha256 !== identity.sha256)) {
        clearFeedback();
        return;
      }
      const record = data.feedback_status;
      const valid = validFeedbackStatus(record, program);
      if (feedbackRun?.id !== identity.id) {
        // Erst ein konsistent quittierter Lauf löst den bisherigen ab, nicht ein Kandidat oder ein fremder Record.
        if (!valid) {
          clearFeedback(FEEDBACK_MISSING);
          return;
        }
        if (feedbackRun && (!timely || program.age_ms + responseDelay >= PROGRAM_ACK_MS)) {
          clearFeedback(FEEDBACK_STALE);
          return;
        }
        retireFeedbackRun();
        feedbackRun = { ...identity, cycle: 0, record: null, ackAge: null, sampleToAck: null };
      }
      const run = feedbackRun;
      const repeated = program.cycles === run.cycle;
      if (program.cycles < run.cycle) {
        clearFeedback(FEEDBACK_MISSING);
        return;
      }
      const previous = !repeated && program.cycles - run.cycle === 1 ? run.record : null;
      const same = repeated ? run.record : null;
      const sampleToAck = valid ? record.age_ms - program.age_ms : null;
      run.cycle = program.cycles;
      if (!valid || (previous !== null && record.expected !== previous.command)
          || (repeated && (!same || record.age_ms < same.age_ms || program.age_ms < run.ackAge
            // Dieselbe S3-Abtastung und dieselbe S2-Quittung; nur Float-Rundungsrest zulassen.
            || Math.abs(sampleToAck - run.sampleToAck) > 2 * Number.EPSILON * record.age_ms
            || ["expected", "actual", "command", "waiting"].some((key) => record[key] !== same[key])))) {
        run.record = null;
        clearFeedback(FEEDBACK_MISSING);
        return;
      }
      run.record = record;
      run.ackAge = program.age_ms;
      if (!repeated) run.sampleToAck = sampleToAck;
      let age = record.age_ms + responseDelay;
      if (repeated) {
        // Ein GET desselben Zyklus kann die ursprüngliche Frist nur verkürzen.
        if (!feedbackProbe) {
          clearFeedback(age >= PROGRAM_ACK_MS || !timely || feedbackNote === FEEDBACK_STALE ? FEEDBACK_STALE : FEEDBACK_MISSING);
          return;
        }
        age = Math.max(age, feedbackAge(feedbackProbe, at));
      }
      if (!timely || age >= PROGRAM_ACK_MS) {
        clearFeedback(FEEDBACK_STALE);
        return;
      }
      clearFeedback();
      feedbackProbe = { record, at, age };
      armFeedbackExpiry(feedbackProbe);
    }

    function scanState(now, snapshot = data, observed = received, clock = serverTime, unavailable = !!connection) {
      if (snapshot?.scanned_at == null) return "Kein Scan vorhanden";
      const age = clock - snapshot.scanned_at * 1000 + (now - observed);
      return age < -1000 || age > STALE_MS || unavailable || now - observed > POLL_MS * 3
        ? "Veraltet (stale)" : "Aktuell";
    }

    function visibleOnline() {
      return !document.hidden && !pageHidden && window.navigator?.onLine !== false;
    }

    function currentStatus(now = Date.now()) {
      return data && !connection && visibleOnline() && now >= received && now - received <= POLL_MS * 3;
    }

    function standby(snapshot) {
      // enabled enthält die serverseitige Prüfung der realen Stationsidentitäten.
      return snapshot?.enabled === true && snapshot.locked === false && snapshot.busy === "idle"
        && snapshot.scan_error === null && snapshot.scanned_at !== null && snapshot.ticket !== "";
    }

    function blockReason(now = Date.now()) {
      if (starting || stopping) return "Anfrage läuft";
      if (!currentStatus(now)) return "Kein aktueller Live-Status";
      if (data.busy !== "idle") return BUSY[data.busy];
      if (!standby(data)) return "Programmstart nicht freigegeben";
      if (scanState(now) !== "Aktuell") return "Kein aktueller, fehlerfreier Scan";
      return "";
    }

    function matchesApproval(context, snapshot) {
      return standby(snapshot) && sameAccess(context.access, snapshot.access)
        && snapshot.ticket === context.ticket && snapshot.scanned_at === context.scannedAt
        && sameInstalled(context.installed, installedOf(snapshot));
    }

    function heldApproval(context) {
      return context && approval === context && benchConfirmed.checked === true
        && context.version === generation && freshTime(context.at, BENCH_CONFIRM_MS)
        && context.revision === draftRevision && context.source === editor.value
        && !connection && visibleOnline() && !starting && !stopping && matchesApproval(context, data);
    }

    function checkApproval(context) {
      return heldApproval(context) && !blockReason();
    }

    function revokeApproval(message = "") {
      if (approval || review) installResult.textContent = transfer?.sent ? INSTALL_UNKNOWN : message;
      approval = review = null;
      benchConfirmed.checked = false;
    }

    function differentDraft(sha256) {
      const hash = draftHash();
      return typeof hash === "string" && hash !== sha256;
    }

    function awaitingNewTicket() {
      return attemptedInstallTicket !== null && data?.ticket === attemptedInstallTicket;
    }

    function renderEditorActions() {
      const active = currentStatus();
      const access = active ? data.access : null;
      const installed = active ? installedOf(data) : undefined;
      const ready = !blockReason() && access?.can_program === true && installed !== undefined && !awaitingNewTicket();
      if (approval && !(transfer?.context === approval ? currentTransfer(transfer) : checkApproval(approval))) {
        revokeApproval("Bestätigung abgelaufen oder Status geändert. Erneut prüfen.");
      }
      if (review && differentDraft(review.sha256)) revokeApproval("Vorschau passt nicht zum ST-Entwurf. Keine Übernahme.");
      const checked = Boolean(approval);
      const sourceValid = validBenchSource(editor.value);
      const lead = access?.role === "Leitung";
      benchConfirmed.disabled = !checked && (!ready || Boolean(transfer) || !sourceValid);
      previewButton.hidden = installButton.hidden = !lead;
      previewButton.disabled = !lead || !ready || !checked || Boolean(transfer) || !sourceValid;
      installButton.disabled = previewButton.disabled || !review;
      deploy.disabled = !ready || !installed || !checked || Boolean(transfer)
        || !sourceValid || differentDraft(installed.sha256);

      const waiting = transfer?.sent || (active && awaitingNewTicket());
      const statusText = waiting ? "Warte auf Live-Status mit frischem Ticket; aktueller Dienststand nicht bestätigt."
        : installed ? "Ein Programm ist im flüchtigen Dienst-RAM installiert. Das bestätigt keinen Lauf."
          : installed === null ? "Kein startbarer Dienststand im RAM." : "Kein bestätigter Dienststand verfügbar.";
      const hash = installed && !waiting ? draftHash() : null;
      const compareText = hash === undefined ? "ST-Textvergleich mit dem Dienststand wird lokal berechnet …"
        : hash === null ? "ST-Textvergleich mit dem Dienststand: lokal unbekannt."
          : hash === installed.sha256 ? "Lokaler ST-Entwurf stimmt mit dem installierten Dienststand überein."
            : "Lokaler ST-Entwurf weicht vom installierten Dienststand ab. Kein Start.";
      if (installedStatus.textContent !== statusText) installedStatus.textContent = statusText;
      if (installedComparison.textContent !== compareText) installedComparison.textContent = compareText;
      if (shownReview !== review) {
        shownReview = review;
        const bit = (on) => on ? "EIN (1)" : "AUS (0)";
        truth.replaceChildren(...(review?.outputs ?? []).map((output, sample) => element("li",
          "Schalter S3.I0: " + bit(sample & 1) + " · Hilfskontakt S3.I1: " + bit(sample & 2)
          + " → S2.Q0 Soll: " + bit(output))));
        truth.hidden = !review;
        warning.textContent = review?.outputs[0]
          ? "Warnung: Bei einem späteren Start kann S2.Q0 auch aus 00 (Schalter und Hilfskontakt AUS) EIN werden." : "";
        warning.hidden = !warning.textContent;
      }
    }

    benchConfirmed.addEventListener("change", () => {
      if (benchConfirmed.checked && !transfer && !blockReason() && data.access.can_program
          && !awaitingNewTicket() && installedOf(data) !== undefined && validBenchSource(editor.value)) {
        const installed = installedOf(data);
        approval = { version: generation, access: { ...data.access }, ticket: data.ticket,
          installed: installed && { ...installed }, scannedAt: data.scanned_at,
          source: editor.value, revision: draftRevision, at: programClock() };
        review = null;
        installResult.textContent = "";
      } else {
        revokeApproval("Prüfstand nicht bestätigt. Keine neue Aktion freigegeben.");
      }
      renderDraft();
    });

    function resetReady(snapshot) {
      return snapshot?.can_reset === true && snapshot.locked === true && snapshot.busy === "idle"
        && snapshot.scan_error === null;
    }

    function render() {
      const reason = blockReason();
      const label = connection || (BUSY[data.busy] + (reason ? " · Start gesperrt: " + reason : ""));
      if (status.textContent !== label) status.textContent = label;
      const access = connection ? null : data?.access;
      const userLabel = access ? "Serverbestätigt: " + access.name + " · Rolle: " + access.role
        + " · Status lesen erlaubt · Programmstart " + (access.can_program ? "erlaubt" : "nicht erlaubt")
        + " · Reset " + (access.can_reset ? "erlaubt" : "nicht erlaubt")
        : accessBlocked ? "Benutzerzugriff gesperrt: Status, Programmstart und Reset nicht freigegeben."
          : "Keine aktuell bestätigten Benutzerrechte.";
      if (userStatus.textContent !== userLabel) userStatus.textContent = userLabel;
      const stamp = data?.scanned_at == null ? "—" : new Date(data.scanned_at * 1000).toLocaleString("de-DE");
      scan.textContent = data?.busy === "program" ? "Stationsscan pausiert im Programmbetrieb." : "Letzter Scan: " + stamp + " · " + scanState(Date.now());
      reset.hidden = !data?.locked;
      reset.disabled = !resetReady(data) || access?.can_reset !== true || starting || stopping
        || scanState(Date.now()) !== "Aktuell";
      stop.disabled = stopping;
      renderDraft();
      renderFeedback();
    }

    async function request(url, options = {}) {
      const response = await fetch(url, {
        cache: "no-store", credentials: "omit", redirect: "error", mode: "same-origin",
        signal: AbortSignal.timeout(5000), ...options,
      });
      if (!response.ok) {
        const error = new Error("HTTP " + response.status);
        error.status = response.status;
        if (response.status === 400) error.detail = (await response.json()).error;
        throw error;
      }
      return response;
    }

    async function requestStatus(url) {
      const response = await request(url, { method: "GET", credentials: "same-origin" });
      let next;
      try { next = await response.json(); } catch (error) {
        if (error instanceof SyntaxError) throw new AccessError();
        throw error;
      }
      if (!validAccess(next?.access)) throw new AccessError();
      return { next, response };
    }

    function statusTime(response, fallback) {
      return Date.parse(response.headers?.get("Date") || "") || fallback;
    }

    function clearStatus({ stoppedTransfer = false } = {}) {
      // Nur der neutrale lokale Hinweis darf eine Statusentwertung überdauern.
      const keepInstallNotice = stoppedTransfer || installResult.textContent === INSTALL_STOP_UNKNOWN;
      data = programSample = feedbackRun = fingerprint = null;
      received = serverTime = 0;
      stationVersion = "";
      retiredFeedbackRuns.clear();
      clearFeedback();
      history.hidden = true;
      history.open = false;
      details.textContent = cycle.textContent = trace.textContent = "";
      stations.replaceChildren();
      starting = false;
      startResult.textContent = resetResult.textContent = "";
      revokeApproval();
      transfer = null;
      installResult.textContent = keepInstallNotice ? INSTALL_STOP_UNKNOWN : "";
    }

    function denyAccess() {
      generation++;
      clearStatus();
      accessBlocked = true;
      connection = "Live-Status gesperrt · Benutzerzugriff nicht bestätigt";
      render();
    }

    function accessError(error) {
      return error instanceof AccessError || error?.status === 403;
    }

    function applyStatus(next, response, queried, visibleReply, feedbackAllowed, waitMs = 0) {
      if (!validStatus(next)) throw new Error("ungültiger Status");
      data = next;
      accessBlocked = false;
      connection = "";
      received = Date.now();
      const at = programClock(received);
      const program = visibleReply && validProgramStatus(next.program_status) ? next.program_status : null;
      const timely = visibleReply && freshProgramTime(queried, at);
      const responseDelay = visibleReply ? programResponseDelay(queried, at, waitMs) : 0;
      programSample = timely ? { at, status: program, responseDelay } : null;
      if (visibleReply && feedbackAllowed && !starting && !stopping) confirmFeedback(program, at, responseDelay, timely);
      else clearFeedback();
      serverTime = statusTime(response, received);
      details.textContent = [data.message ? "Letzte Statusmeldung (historisch): " + data.message : "",
        data.scan_error === null ? "" : "Scanfehler: " + data.scan_error]
        .filter(Boolean).join(" · ");
      cycle.textContent = data.busy === "program" && Number.isFinite(data.cycle_ms)
        ? "Letzter gemessener Eingangszyklus: " + data.cycle_ms + " ms"
          + (Number.isFinite(data.peak_ms) ? " · Maximum seit RUN: " + data.peak_ms + " ms" : "") : "";
      history.hidden = !Array.isArray(data.edges) || !data.edges.length;
      if (!history.hidden) {
        const shown = data.edges.map(([ms,i,q,fb,wait,tx,ack]) => "+" + ms + " ms   I0=" + i
          + "   I1 Kontakt=" + fb + "   Q0 Soll=" + q
          + (Number.isFinite(ack) ? "   Auftrag +" + tx + " ms · Busquittung +" + ack + " ms" : "")
          + (wait ? "   Wiedereinschalten wartet" : "")).join("\n");
        if (trace.textContent !== shown) trace.textContent = shown;
      } else {
        trace.textContent = "";
      }
      const versionKey = JSON.stringify(data.stations);
      if (versionKey !== stationVersion) {
        stationVersion = versionKey;
        stations.replaceChildren(...data.stations.map(({ address, ident }) => element("li",
          "Adresse " + address + ": Ident 0x" + ident.toString(16).padStart(4, "0").toUpperCase()
          + " · " + (ident === ET200L ? "ET 200L · 16 DI / 16 DO" :
            ident === 0x0015 ? "ET 200L · 32 DI" : "Unbekannter Typ"))));
        if (!data.stations.length) stations.append(element("li", "Keine Stationen gemeldet."));
      }
    }

    async function poll() {
      render();
      if (reading || stopping || transfer?.sent || window.navigator?.onLine === false) return;
      reading = true;
      lastQuery = Date.now();
      let version = generation;
      const visibility = visibilityRevision;
      const queried = programClock(lastQuery);
      const visible = !document.hidden && !pageHidden;
      const feedbackAllowed = !starting && !stopping;
      try {
        const wait = data?.busy === "program" && Number.isSafeInteger(data.edge_revision) && !connection;
        const { next, response } = await requestStatus(wait ? API + "/wait?after=" + data.edge_revision : API);
        if (version !== generation) return;
        if (data && !sameAccess(data.access, next.access)) {
          version = ++generation;
          clearStatus();
        }
        const visibleReply = visible && !document.hidden && !pageHidden && visibility === visibilityRevision;
        applyStatus(next, response, queried, visibleReply, feedbackAllowed, wait ? next.wait_ms : 0);
      } catch (error) {
        if (version === generation) {
          if (accessError(error)) denyAccess();
          else {
            accessBlocked = false;
            connection = "Live-Status nicht verfügbar · Verbindung oder Statusantwort prüfen";
            programSample = null;
            clearFeedback();
          }
        }
      } finally {
        reading = false;
        render();
      }
    }

    function invalidateStatus({ startingAction = false } = {}) {
      generation++;
      starting = startingAction;
      if (startResult.textContent === START_PENDING) startResult.textContent = "";
      if (resetResult.textContent === RESET_PENDING) resetResult.textContent = "";
      revokeApproval();
      programSample = null;
      clearFeedback();
      if (!accessBlocked) connection = "Warte auf aktuellen Live-Status …";
      render();
    }

    // STOP, ein Zugriffsverlust oder ein Benutzerwechsel entwertet einen noch wartenden Refresh.
    async function refreshForAction(version, access, permission, ticket, ready) {
      const { next, response } = await requestStatus(API);
      if (version !== generation) return false;
      if (!sameAccess(access, next.access) || !next.access[permission]) throw new AccessError();
      const now = Date.now();
      return validStatus(next) && next.ticket === ticket && ready(next)
        && scanState(now, next, now, statusTime(response, now), false) === "Aktuell";
    }

    function finishAction(version) {
      // Nur der noch gültige Auftrag darf Aktionen freigeben oder Meldungen ändern.
      if (version !== generation) return;
      invalidateStatus();
      void poll();
    }

    function postJSON(path, body) {
      return request(API + path, {
        method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
    }

    async function postAction(path, body) {
      const response = await postJSON(path, body);
      if (response.status !== 202 || (await response.json())?.accepted !== true) {
        throw new Error("Auftrag nicht bestätigt");
      }
    }

    function currentTransfer(operation) {
      if (transfer !== operation) return false;
      // Die Übernahme bestätigt Scan und Status per Pflicht-GET, nicht per alter Browserkopie.
      return operation.review ? review === operation.review && heldApproval(operation.context)
        : checkApproval(operation.context);
    }

    function refreshTransfer(context) {
      return refreshForAction(context.version, context.access, "can_program", context.ticket,
        (next) => matchesApproval(context, next));
    }

    previewButton.addEventListener("click", async () => {
      const context = approval;
      if (transfer || !checkApproval(context) || context.access.role !== "Leitung" || !validBenchSource(context.source)) return;
      // Ausschließlich der bewusst gewählte Live-ST-Text, keine simulierten Adressen oder Zuordnungen.
      const project = { version: 1, addresses: [2, 3], program: context.source };
      const operation = transfer = { context };
      review = null;
      installResult.textContent = "Übertragungsvorschau wird geprüft …";
      renderDraft();
      try {
        if (!currentTransfer(operation)) return;
        const response = await postJSON("/install-preview", { project });
        const answer = await response.json();
        if (!currentTransfer(operation)) return;
        if (response.status !== 200 || !exactKeys(answer, "sha256", "outputs") || !hex(answer.sha256, 64)
            || !Array.isArray(answer.outputs) || answer.outputs.length !== 4
            || !answer.outputs.every((bit) => typeof bit === "boolean")) throw new Error("Ungültige Vorschau");
        const ready = await refreshTransfer(context);
        if (!currentTransfer(operation)) return;
        if (!ready || differentDraft(answer.sha256)) {
          revokeApproval("Status oder ST-Vorschau nicht bestätigt. Keine Übernahme.");
          return;
        }
        review = { project, sha256: answer.sha256, outputs: answer.outputs };
        installResult.textContent = "Vier Sollwerte der reinen ST-Auswertung; keine Hardwareaktion, keine Verifikation der Kontakte oder Anlauflogik.";
      } catch (error) {
        if (transfer !== operation || context.version !== generation) return;
        if (accessError(error)) denyAccess();
        else if (currentTransfer(operation)) {
          installResult.textContent = error?.status === 400 && typeof error.detail === "string"
            ? "Vorschau abgelehnt: " + error.detail : "Vorschau nicht bestätigt. Nichts übertragen.";
        }
      } finally {
        if (transfer === operation) {
          transfer = null;
          renderDraft();
        }
      }
    });

    installButton.addEventListener("click", async () => {
      const context = approval;
      const checkedReview = review;
      if (transfer || !checkedReview || !checkApproval(context) || context.access.role !== "Leitung"
          || differentDraft(checkedReview.sha256)) return;
      const caution = checkedReview.outputs[0] ? "\nWarnung: Ein späterer Start kann S2.Q0 auch aus 00 einschalten." : "";
      const operation = transfer = { context, review: checkedReview, sent: false };
      if (!window.confirm("Geprüften ST-Entwurf in den flüchtigen Dienst-RAM übertragen und den bisherigen Stand ersetzen? Es wird kein Programm gestartet." + caution)
          || !currentTransfer(operation) || differentDraft(checkedReview.sha256)) {
        if (transfer === operation) {
          transfer = null;
          renderDraft();
        }
        return;
      }
      const expectedId = context.installed?.id ?? null;
      installResult.textContent = "Freigabe zur Übernahme wird erneut geprüft …";
      renderDraft();
      let postReturned = false;
      let verified = false;
      try {
        const ready = await refreshTransfer(context);
        if (!currentTransfer(operation)) return;
        if (!ready || differentDraft(checkedReview.sha256)) {
          revokeApproval("Dienststand, Freigabe oder ST-Entwurf inzwischen geändert. Keine Übernahme.");
          return;
        }
        // Keine vor dem POST abgeschickte Statusabfrage darf den Folge-GET ersetzen.
        context.version = ++generation;
        operation.sent = true;
        attemptedInstallTicket = context.ticket;
        const pending = postJSON("/install", {
          project: checkedReview.project, expected_id: expectedId, ticket: context.ticket, confirmed: true,
        });
        installResult.textContent = "Übernahme angefordert; warte auf einen neuen bestätigten Dienststatus …";
        renderDraft();
        const response = await pending;
        postReturned = true;
        const answer = await response.json();
        if (!currentTransfer(operation)) return;
        if (response.status !== 200 || !installedIdentity(answer) || answer.id === expectedId
            || answer.sha256 !== checkedReview.sha256) throw new Error("Ungültige Übernahmeantwort");
        const queried = programClock();
        const { next, response: statusResponse } = await requestStatus(API);
        if (!currentTransfer(operation)) return;
        if (!sameAccess(context.access, next.access) || next.access.role !== "Leitung") throw new AccessError();
        const now = Date.now();
        if (!validStatus(next) || !standby(next) || next.ticket === context.ticket || next.scanned_at !== context.scannedAt
            || !sameInstalled(answer, installedOf(next)) || differentDraft(answer.sha256)
            || scanState(now, next, now, statusTime(statusResponse, now), false) !== "Aktuell") {
          throw new Error("Neuer Dienststand nicht bestätigt");
        }
        revokeApproval();
        applyStatus(next, statusResponse, queried, true, true);
        verified = true;
        installResult.textContent = "Übernahme in den Dienst-RAM durch frischen Live-Status bestätigt. Kein Programm gestartet. Vor einem Start den Prüfstand erneut bestätigen.";
      } catch (error) {
        if (transfer !== operation || context.version !== generation) return;
        if (operation.sent && !postReturned && [400, 403, 409].includes(error?.status)) attemptedInstallTicket = null;
        if (accessError(error)) {
          denyAccess();
          if (operation.sent && (postReturned || error.status !== 403)) installResult.textContent = INSTALL_UNKNOWN;
        } else if (currentTransfer(operation)) {
          revokeApproval();
          installResult.textContent = !operation.sent ? "Freigabe nicht abrufbar. Keine Übernahme."
            : !postReturned && error?.status === 409 ? "Keine Übernahme: Dienststand oder Freigabe inzwischen geändert."
              : !postReturned && error?.status === 400 ? "Keine Übernahme: Server hat die Übertragung abgelehnt."
                : INSTALL_UNKNOWN;
        }
      } finally {
        if (transfer === operation) {
          // Bei einem unklaren POST-Ergebnis nur Status neu lesen, niemals den POST wiederholen.
          revokeApproval();
          transfer = null;
          if (operation.sent && !verified) {
            invalidateStatus();
            void poll();
          } else {
            renderDraft();
          }
        }
      }
    });

    deploy.addEventListener("click", submit);
    async function submit() {
      startResult.textContent = "";
      const context = approval;
      if (transfer || !checkApproval(context) || !context.installed || !context.access.can_program
          || !validBenchSource(context.source) || differentDraft(context.installed.sha256)) return;
      const { access, ticket, source, revision, installed } = context;
      const question = "Installiertes Programm starten? S2.Q0 kann sofort anziehen. Der Pi läuft auch ohne Browser bis STOP oder Schutzabschaltung.";
      if (!window.confirm(question + "\n" + PATH + "\n" + BENCH_CONFIRMATION)) return;
      // Nach dem modalen Dialog darf nur der verpflichtende neue GET den Scan wieder bestätigen.
      if (!heldApproval(context) || differentDraft(installed.sha256)) {
        renderDraft();
        return;
      }
      const visibility = visibilityRevision;
      invalidateStatus({ startingAction: true });
      let version = generation;
      startResult.textContent = START_PENDING;
      let sent = false;
      try {
        const ready = await refreshForAction(version, access, "can_program", ticket,
          (next) => matchesApproval(context, next));
        if (version !== generation) return;
        if (!ready || !matchesApproval(context, data) || !visibleOnline() || visibility !== visibilityRevision
            || !freshTime(context.at, BENCH_CONFIRM_MS) || revision !== draftRevision || source !== editor.value
            || differentDraft(installed.sha256)) {
          startResult.textContent = "Dienststand, Freigabe oder ST-Entwurf inzwischen geändert. Kein Programmstart.";
          return;
        }
        sent = true;
        // source ist nur der erwartete Text. Der Dienst darf allein die installierte Instanz starten.
        await postAction("/program", { installed_id: installed.id, source, ticket, confirmed: true });
        if (version === generation) {
          startResult.textContent = "Programmstart angefordert. Maßgeblich ist der aktuelle Live-Status.";
        }
      } catch (error) {
        if (version !== generation) return;
        if (accessError(error)) {
          denyAccess();
          version = generation;
          startResult.textContent = "Kein Start: Benutzer oder Startrecht nicht bestätigt.";
        } else if (!sent) {
          startResult.textContent = "Kein Start: Live-Status für die Freigabe nicht abrufbar.";
        } else {
          startResult.textContent = error?.status === 400 && typeof error.detail === "string" ? "Kein Start: " + error.detail
            : error?.status === 409 ? "Kein Start: Dienststand, ST-Text oder Freigabe passt nicht (mehr)."
            : "Programmstart nicht bestätigt. Das Programm kann trotzdem laufen; Live-Status prüfen.";
        }
      } finally {
        finishAction(version);
      }
    }

    reset.addEventListener("click", async () => {
      resetResult.textContent = "";
      if (starting || stopping || connection || !resetReady(data) || data.access.can_reset !== true
          || scanState(Date.now()) !== "Aktuell") return;
      const { access, ticket } = data;
      const beforeDialog = generation;
      if (!window.confirm("Prüfstand vor Ort kontrolliert, Fehlerursache behoben, Schalter AUS und Schütz abgefallen? Der Pi prüft die Ruhelage. Es wird kein Programm gestartet.")) return;
      if (beforeDialog !== generation || starting || stopping || connection || !visibleOnline()
          || !resetReady(data) || !sameAccess(access, data.access) || data.ticket !== ticket) return;
      invalidateStatus({ startingAction: true });
      let version = generation;
      resetResult.textContent = RESET_PENDING;
      let sent = false;
      try {
        const ready = await refreshForAction(version, access, "can_reset", ticket, resetReady);
        if (version !== generation) return;
        if (!ready) {
          resetResult.textContent = "Freigabe inzwischen geändert. Kein Reset.";
          return;
        }
        sent = true;
        await postAction("/reset", { ticket, confirmed: true });
        if (version === generation) resetResult.textContent = "Reset angefordert. Das Ergebnis steht im Hardwarestatus.";
      } catch (error) {
        if (version !== generation) return;
        if (accessError(error)) {
          denyAccess();
          version = generation;
          resetResult.textContent = "Kein Reset: Benutzer oder Resetrecht nicht bestätigt.";
        } else {
          resetResult.textContent = sent ? "Reset nicht bestätigt. Aktuellen Status prüfen."
            : "Kein Reset: Live-Status für die Freigabe nicht abrufbar.";
        }
      } finally {
        finishAction(version);
      }
    });

    stop.addEventListener("click", async () => {
      if (stopping) return;
      stopping = true;
      // Verdrängte Antworten können auch Zugriffsablehnungen sein. Erst nach STOP neu lesen.
      clearStatus({ stoppedTransfer: transfer?.sent === true });
      invalidateStatus();
      stopResult.textContent = "Stopp wird angefordert …";
      try {
        const response = await request(API + "/stop", {
          method: "POST", credentials: "omit",
          headers: { "Content-Type": "application/json" },
          body: "{}",
        });
        let resetAlreadyDecided = false;
        if (response.status !== 204) {
          try { resetAlreadyDecided = (await response.json())?.reset_already_decided === true; } catch {
            // Auch ohne lesbaren JSON-Body wurde die Anfrage beantwortet.
          }
        }
        stopResult.textContent = "Stoppanforderung beantwortet. "
          + (resetAlreadyDecided ? "Reset bereits entschieden. " : "")
          + "Das bestätigt keine physische Abschaltung.";
      } catch {
        stopResult.textContent = "Stoppanforderung nicht bestätigt. Live-Status prüfen.";
      } finally {
        stopping = false;
        invalidateStatus();
        void poll();
      }
    });

    document.addEventListener("visibilitychange", () => {
      visibilityRevision++;
      if (document.hidden) revokeApproval("Live-Ansicht verlassen. Prüfstand und Übertragung neu prüfen.");
      programSample = null;
      clearFeedback();
      renderDraft();
      renderFeedback();
    });
    window.addEventListener("offline", () => invalidateStatus());
    window.addEventListener("online", () => { void poll(); });
    window.addEventListener("pagehide", () => {
      pageHidden = true;
      invalidateStatus();
    });
    window.addEventListener("pageshow", (event) => {
      pageHidden = false;
      if (!event.persisted) return;
      void poll();
    });
    void poll();
    setInterval(() => {
      renderDraft();
      renderFeedback();
      if (reading || stopping || transfer?.sent || document.hidden || window.navigator?.onLine === false) return;
      const interval = data?.busy !== "program" ? POLL_MS
        : Number.isSafeInteger(data.edge_revision) && !connection ? 50 : RUN_POLL_MS;
      if (Date.now() < lastQuery || Date.now() - lastQuery >= interval) void poll();
    }, 50);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", mount, { once: true });
  } else {
    mount();
  }
})();
