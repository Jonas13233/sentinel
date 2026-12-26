(() => {
  "use strict";

  const POLL_MS = 2000;
  const RUN_POLL_MS = 200;
  const STALE_MS = 60000;
  const PROGRAM_FRESH_MS = 1500;
  const PROGRAM_ACK_MS = 350;
  const MAX_WAIT_MS = 800;
  const API = "/api/live";
  const PATH = "Ausgang S2.Q0 → Eingang S3.I1";
  const BUSY = { idle: "Bereit", scan: "Stationsscan läuft", program: "Hardware-Programmbetrieb belegt", reset: "Ruhelage wird geprüft" };
  const PROGRAM_PHASE = {
    idle: "Kein laufendes Programm bestätigt",
    checking: "Programm wird geprüft; noch kein Zyklus quittiert",
    running: "Programmzyklus quittiert",
    stopping: "Programm wird gestoppt",
    stale: "Keine frische Zyklusquittung",
  };
  const ET200L = 0x0017;

  function programClock(wall = Date.now()) {
    return { wall, monotonic: globalThis.performance?.now() ?? wall };
  }

  function freshProgramTime(since, now = programClock()) {
    // Die Wanduhr erfasst auch Schlafpausen, die monotone Uhr überbrückt Uhrkorrekturen.
    const wall = now.wall - since.wall;
    const monotonic = now.monotonic - since.monotonic;
    return wall >= 0 && wall < PROGRAM_FRESH_MS && monotonic >= 0 && monotonic < PROGRAM_FRESH_MS;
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
    const hex = (text, length) => typeof text === "string" && text.length === length && /^[0-9a-f]+$/.test(text);
    const identity = (item) => item === null || (item && hex(item.id, 32) && hex(item.sha256, 64));
    return value && typeof value.phase === "string" && Object.hasOwn(PROGRAM_PHASE, value.phase)
      && identity(value.candidate) && identity(value.current) && identity(value.last)
      && Number.isSafeInteger(value.cycles) && value.cycles >= 0
      && (value.age_ms === null || duration(value.age_ms))
      && ((value.min_ms === null && value.mean_ms === null && value.max_ms === null)
        || (duration(value.min_ms) && duration(value.mean_ms) && duration(value.max_ms)
          && value.min_ms <= value.mean_ms && value.mean_ms <= value.max_ms));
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
    const scan = element("p");
    const details = element("p");
    const cycle = element("p");
    const history = element("details");
    const trace = element("pre");
    history.append(element("summary", "Letzte 32 erfasste E/A-Wechsel (seit RUN)"), trace);
    const stations = element("ul");
    stations.setAttribute("aria-label", "Reale PROFIBUS-Stationen");
    const stop = element("button", "Programm stoppen");
    const reset = element("button", "Sperre zurücksetzen");
    reset.type = "button";
    const editorLabel = element("label", "ST-Programm für die reale Hardware:");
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
      renderProgram();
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
        try { window.localStorage.setItem("sentinel.live.st", editor.value); } catch {}
        importResult.textContent = "Nur Entwurf geladen. Simulierte Adressen an die reale Verdrahtung anpassen.";
        renderProgram();
      } catch {
        if (revision === draftRevision) {
          importResult.textContent = "Kein gültiger SENTINEL-Projektexport (ST maximal 4096 Zeichen).";
        }
      }
    });
    const deploy = element("button", "Programm auf Hardware starten …");
    deploy.type = "button";
    stop.type = "button";
    const startResult = element("p");
    const stopResult = element("p");
    startResult.setAttribute("role", "status");
    stopResult.setAttribute("role", "status");
    root.replaceChildren(
      element("h2", "Programmsteuerung · Reale Hardware (kein Simulator)"),
      element("p", "Verdrahtung: " + PATH + ". Der Web-Stopp ersetzt keinen Not-Halt."),
      status, scan, details, cycle, history, stations,
      element("h2", "Hardware programmieren · Structured Text"),
      element("p", "Eine Zuweisung an S2.Q0; Eingänge: S3.I0 (Schalter) und S3.I1 (Hilfskontakt). AND, OR, XOR, NOT, TRUE, FALSE und Klammern sind möglich. Der Entwurf startet nicht automatisch."),
      importLabel, importResult, editorLabel, programInfo, programStats, comparison,
      element("p", "Der Vergleich betrifft nur den ST-Text, nicht die physische Rückmeldung."),
      deploy, stop, reset, startResult, stopResult,
      element("p", "Der Pi führt den bestätigten Programmstand auch bei geschlossenem Browser aus. Der Ausgang kann ohne Zeitlimit EIN bleiben. STOP und Fehlerüberwachung bleiben wirksam. Kein automatischer Wiederanlauf. Schalter zum Start AUS."),
    );

    let data = null;
    let connection = "Lade Live-Status …";
    let received = 0;
    let serverTime = 0;
    let reading = false;
    let starting = false;
    let stopping = false;
    let stopRevision = 0;
    let generation = 0;
    let lastQuery = -Infinity;
    let stationVersion = "";
    let programSample = null;
    let visibilityRevision = 0;
    let pageHidden = false;
    let fingerprint = null;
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
        renderProgram();
      });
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
              if (fingerprint?.source !== editor.value) fingerprintDraft(editor.value);
              if (fingerprint.hash === undefined) result = "ST-Textvergleich wird lokal berechnet …";
              else if (fingerprint.hash !== null) {
                result = fingerprint.hash === sample.current.sha256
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

    function scanState(now) {
      if (data?.scanned_at == null) return "Kein Scan vorhanden";
      const age = serverTime - data.scanned_at * 1000 + (now - received);
      return age < -1000 || age > STALE_MS || connection || now - received > POLL_MS * 3
        ? "Veraltet (stale)" : "Aktuell";
    }

    function blockReason(now = Date.now()) {
      if (starting || stopping) return "Anfrage läuft";
      if (!data || connection || now - received > POLL_MS * 3) return "Kein aktueller Live-Status";
      if (data.busy !== "idle") return BUSY[data.busy];
      if (!data.enabled) return "Programmstart nicht freigegeben";
      if (data.scan_error !== null || scanState(now) !== "Aktuell") return "Kein aktueller, fehlerfreier Scan";
      return "";
    }

    function render() {
      const reason = blockReason();
      const label = connection || (BUSY[data.busy] + (reason ? " · Start gesperrt: " + reason : ""));
      if (status.textContent !== label) status.textContent = label;
      const stamp = data?.scanned_at == null ? "—" : new Date(data.scanned_at * 1000).toLocaleString("de-DE");
      scan.textContent = data?.busy === "program" ? "Stationsscan pausiert im Programmbetrieb." : "Letzter Scan: " + stamp + " · " + scanState(Date.now());
      deploy.disabled = Boolean(reason);
      reset.hidden = !data?.locked;
      reset.disabled = !data?.can_reset || data.busy !== "idle" || starting || stopping
        || !!connection || scanState(Date.now()) !== "Aktuell";
      stop.disabled = stopping;
      renderProgram();
    }

    async function request(url, options = {}) {
      const response = await fetch(url, {
        cache: "no-store", credentials: "omit", redirect: "error", mode: "same-origin",
        signal: AbortSignal.timeout(5000), ...options,
      });
      if (!response.ok) {
        if (response.status === 400) {
          const error = new Error("HTTP 400");
          error.detail = (await response.json()).error;
          throw error;
        }
        throw new Error("HTTP " + response.status);
      }
      return response;
    }

    async function poll() {
      render();
      if (reading) return;
      reading = true;
      lastQuery = Date.now();
      const version = generation;
      const visibility = visibilityRevision;
      const queried = programClock(lastQuery);
      const visible = !document.hidden && !pageHidden;
      try {
        const wait = data?.busy === "program" && Number.isSafeInteger(data.edge_revision) && !connection;
        const response = await request(wait ? API + "/wait?after=" + data.edge_revision : API, { method: "GET" });
        const next = await response.json();
        if (version !== generation) return;
        if (!validStatus(next)) throw new Error("ungültiger Status");
        data = next;
        connection = "";
        received = Date.now();
        const at = programClock(received);
        programSample = visible && !document.hidden && !pageHidden && visibility === visibilityRevision
          && freshProgramTime(queried, at)
          ? {
            at,
            status: validProgramStatus(next.program_status) ? next.program_status : null,
            responseDelay: programResponseDelay(queried, at, wait ? next.wait_ms : 0),
          } : null;
        serverTime = Date.parse(response.headers?.get("Date") || "") || received;
        details.textContent = [data.message, data.scan_error === null ? "" : "Scanfehler: " + data.scan_error]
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
      } catch {
        if (version === generation) {
          connection = "Live-Status nicht verfügbar · Start gesperrt";
          programSample = null;
        }
      } finally {
        reading = false;
        render();
      }
    }

    function invalidateStatus() {
      generation++;
      programSample = null;
      connection = "Warte auf aktuellen Live-Status …";
      render();
    }

    deploy.addEventListener("click", submit);
    async function submit() {
      startResult.textContent = "";
      const source = editor.value;
      if (blockReason()) return;
      const ticket = data.ticket;
      const question = "Programm starten? S2.Q0 kann sofort anziehen. Der Pi läuft auch ohne Browser bis STOP oder Schutzabschaltung.";
      if (!window.confirm(question + "\n" + PATH
        + "\nIch bestätige: isolierter Prüfstand ohne zweiten Master; nur das Schütz an S2.Q0, Hilfskontakt an S3.I1. Lastkreise getrennt, S3.I0 AUS und physische Abschaltung griffbereit.")) return;
      const refresh = Boolean(blockReason());
      starting = true;
      invalidateStatus();
      startResult.textContent = "Programmstart wird angefordert …";
      try {
        if (refresh) {
          const latest = await (await request(API, { method: "GET" })).json();
          if (!validStatus(latest) || !latest.enabled || latest.busy !== "idle"
              || latest.scan_error !== null || latest.ticket !== ticket) {
            startResult.textContent = "Freigabe inzwischen geändert. Kein Start; aktuellen Scan abwarten.";
            return;
          }
        }
        await request(API + "/program", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ source, ticket, confirmed: true }),
        });
        startResult.textContent = "Programmstart angefordert. Maßgeblich ist der aktuelle Live-Status.";
      } catch (error) {
        startResult.textContent = error.message === "HTTP 400" ? "Kein Start: " + error.detail
          : error.message === "HTTP 403" ? "Zugriff verweigert. HTTPS-Adresse prüfen."
          : error.message === "HTTP 409" ? "Kein Start: Bus belegt oder Freigabe inzwischen geändert."
          : "Programmstart nicht bestätigt. Das Programm kann trotzdem laufen; Live-Status prüfen.";
      } finally {
        starting = false;
        invalidateStatus();
        void poll();
      }
    }

    reset.addEventListener("click", async () => {
      if (reset.disabled || !window.confirm("Prüfstand vor Ort kontrolliert, Fehlerursache behoben, Schalter AUS und Schütz abgefallen? Der Pi prüft die Ruhelage. Es wird kein Programm gestartet.")) return;
      const ticket = data.ticket;
      const revision = stopRevision;
      starting = true;
      invalidateStatus();
      try {
        await request(API + "/reset", {method:"POST", headers:{"Content-Type":"application/json"},
          body:JSON.stringify({ticket, confirmed:true})});
        if (revision === stopRevision) stopResult.textContent = "Reset angefordert. Das Ergebnis steht im Hardwarestatus.";
      } catch {
        if (revision === stopRevision) stopResult.textContent = "Reset nicht bestätigt. Aktuellen Status prüfen.";
      } finally {
        starting = false;
        invalidateStatus();
        void poll();
      }
    });

    stop.addEventListener("click", async () => {
      if (stopping) return;
      stopping = true;
      stopRevision++;
      invalidateStatus();
      stopResult.textContent = "Stopp wird angefordert …";
      try {
        const response = await request(API + "/stop", {
          method: "POST",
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
      programSample = null;
      renderProgram();
    });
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
      renderProgram();
      if (reading || document.hidden) return;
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
