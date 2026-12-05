(() => {
  "use strict";

  const POLL_MS = 2000;
  const STALE_MS = 60000;
  const API = "/api/live";
  const PATH = "Ausgang S2.Q0 → Eingang S3.I1";
  const BUSY = { idle: "Bereit", scan: "Stationsscan läuft", pulse: "Live-Test läuft", program: "Hardwareprogramm läuft" };
  const ET200L = 0x0017;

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
    const stations = element("ul");
    stations.setAttribute("aria-label", "Reale PROFIBUS-Stationen");
    const durationLabel = element("label", "Testdauer: ");
    const duration = element("select");
    for (let seconds = 1; seconds <= 5; seconds++) {
      const option = element("option", seconds === 1 ? "1 Sekunde" : seconds + " Sekunden");
      option.value = String(seconds);
      duration.append(option);
    }
    duration.value = "1";
    durationLabel.append(duration);
    const start = element("button", "Live-Test starten …");
    const stop = element("button", "Hardware stoppen (Test oder Programm)");
    const editorLabel = element("label", "ST-Programm für die reale Hardware:");
    const editor = element("textarea");
    editor.rows = 6;
    editor.maxLength = 4096;
    editor.spellcheck = false;
    editor.value = "S2.Q0 := S3.I0;";
    try { editor.value = window.localStorage.getItem("sentinel.live.st") ?? editor.value; } catch {}
    editor.addEventListener("input", () => {
      try { window.localStorage.setItem("sentinel.live.st", editor.value); } catch {}
    });
    editorLabel.append(editor);
    const importLabel = element("label", "Simulator-Export als ST-Entwurf laden (JSON): ");
    const file = element("input");
    file.type = "file";
    file.accept = ".json,application/json";
    importLabel.append(file);
    const importResult = element("p");
    file.addEventListener("change", async () => {
      const selected = file.files?.[0];
      file.value = "";
      if (!selected) return;
      try {
        if (selected.size > 65536) throw new Error();
        const project = JSON.parse(await selected.text());
        if (project?.version !== 1 || !Array.isArray(project.addresses)
            || typeof project.program !== "string" || project.program.length > editor.maxLength) throw new Error();
        if (!window.confirm("Aktuellen ST-Entwurf durch den Import ersetzen? Es wird nichts geschaltet.")) return;
        editor.value = project.program;
        try { window.localStorage.setItem("sentinel.live.st", editor.value); } catch {}
        importResult.textContent = "Nur Entwurf geladen. Simulierte Adressen an die reale Verdrahtung anpassen.";
      } catch {
        importResult.textContent = "Kein gültiger SENTINEL-Projektexport (ST maximal 4096 Zeichen).";
      }
    });
    const deploy = element("button", "Programm auf Hardware starten …");
    deploy.type = "button";
    start.type = stop.type = "button";
    const startResult = element("p");
    const stopResult = element("p");
    startResult.setAttribute("role", "status");
    stopResult.setAttribute("role", "status");
    root.replaceChildren(
      element("h2", "Live-Test · Reale Hardware (kein Simulator)"),
      element("p", "Fester Prüfpfad: " + PATH + ". Der Test schaltet einen realen Ausgang. Lasten vorher trennen."),
      element("p", "Impulsdauer 1–5 Sekunden. Danach fordert der Pi AUS an und prüft den Kontakt; bei Busfehler ist das Abschalten nicht garantiert. "
        + "Der Stopp fordert nur das Herunterfahren eines bereits laufenden Tests an; er ist kein Not-Aus."),
      status, scan, details, stations, durationLabel, start, stop, startResult, stopResult,
      element("h2", "Hardware programmieren · Structured Text"),
      element("p", "Eine Zuweisung an S2.Q0; Eingänge: S3.I0 (Schalter) und S3.I1 (Hilfskontakt). AND, OR, XOR, NOT, TRUE, FALSE und Klammern sind möglich. Der Entwurf startet nicht automatisch."),
      importLabel, importResult, editorLabel, deploy,
      element("p", "Der Pi führt den bestätigten Programmstand zyklisch bis STOP oder maximal 60 s aus, auch wenn der Browser geschlossen wird. Zum Start muss der Schalter AUS sein."),
    );

    let data = null;
    let connection = "Lade Live-Status …";
    let received = 0;
    let serverTime = 0;
    let reading = false;
    let starting = false;
    let stopping = false;
    let generation = 0;

    function scanState(now) {
      if (data?.scanned_at == null) return "Kein Scan vorhanden";
      const age = serverTime - data.scanned_at * 1000 + (now - received);
      return age < -1000 || age > STALE_MS || connection || now - received > POLL_MS * 3
        ? "Veraltet (stale)" : "Aktuell";
    }

    function blockReason(now = Date.now()) {
      if (starting || stopping) return "Anfrage läuft";
      if (!data || connection || now - received > POLL_MS * 3) return "Kein aktueller Live-Status";
      if (!data.enabled) return "Live-Test nicht freigegeben";
      if (data.busy !== "idle") return BUSY[data.busy];
      if (data.scan_error !== null || scanState(now) !== "Aktuell") return "Kein aktueller, fehlerfreier Scan";
      return "";
    }

    function render() {
      const reason = blockReason();
      const label = connection || (BUSY[data.busy] + (reason ? " · Start gesperrt: " + reason : ""));
      if (status.textContent !== label) status.textContent = label;
      const stamp = data?.scanned_at == null ? "—" : new Date(data.scanned_at * 1000).toLocaleString("de-DE");
      scan.textContent = "Letzter Scan: " + stamp + " · " + scanState(Date.now());
      start.disabled = Boolean(reason);
      deploy.disabled = Boolean(reason);
      stop.disabled = stopping;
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
      const version = generation;
      try {
        const response = await request(API, { method: "GET" });
        const next = await response.json();
        if (version !== generation) return;
        if (!validStatus(next)) throw new Error("ungültiger Status");
        data = next;
        connection = "";
        received = Date.now();
        serverTime = Date.parse(response.headers?.get("Date") || "") || received;
        details.textContent = [data.message, data.scan_error === null ? "" : "Scanfehler: " + data.scan_error]
          .filter(Boolean).join(" · ");
        stations.replaceChildren(...data.stations.map(({ address, ident }) => element("li",
          "Adresse " + address + ": Ident 0x" + ident.toString(16).padStart(4, "0").toUpperCase()
          + " · " + (ident === ET200L ? "ET 200L · 16 DI / 16 DO" :
            ident === 0x0015 ? "ET 200L · 32 DI" : "Unbekannter Typ"))));
        if (!data.stations.length) stations.append(element("li", "Keine Stationen gemeldet."));
      } catch {
        if (version === generation) connection = "Live-Status nicht verfügbar · Start gesperrt";
      } finally {
        reading = false;
        render();
      }
    }

    function invalidateStatus() {
      generation++;
      connection = "Warte auf aktuellen Live-Status …";
      render();
    }

    start.addEventListener("click", () => submit(false));
    deploy.addEventListener("click", () => submit(true));
    async function submit(program) {
      startResult.textContent = "";
      const seconds = Number(duration.value);
      const source = editor.value;
      if (blockReason() || (!program && (!Number.isInteger(seconds) || seconds < 1 || seconds > 5))) return;
      const ticket = data.ticket;
      const question = program ? "Diesen ST-Stand auf dem Pi ausführen? S2.Q0 kann sofort anziehen. Bis STOP oder 60 s."
        : "Realen Live-Test für " + seconds + " s starten?";
      if (!window.confirm(question + "\n" + PATH
        + "\nIch bestätige: isolierter Prüfstand ohne zweiten Master; nur das Schütz an S2.Q0, Hilfskontakt an S3.I1. Lastkreise getrennt, S3.I0 AUS und physische Abschaltung griffbereit.")) return;
      const refresh = Boolean(blockReason());
      starting = true;
      invalidateStatus();
      startResult.textContent = "Live-Test wird angefordert …";
      try {
        if (refresh) {
          const latest = await (await request(API, { method: "GET" })).json();
          if (!validStatus(latest) || !latest.enabled || latest.busy !== "idle"
              || latest.scan_error !== null || latest.ticket !== ticket) {
            startResult.textContent = "Freigabe inzwischen geändert. Kein Start; aktuellen Scan abwarten.";
            return;
          }
        }
        await request(API + (program ? "/program" : "/pulse"), {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(program ? { source, ticket, confirmed: true } : { seconds, ticket, confirmed: true }),
        });
        startResult.textContent = "Testanforderung bestätigt. Maßgeblich ist der aktuelle Live-Status.";
      } catch (error) {
        startResult.textContent = error.message === "HTTP 400" ? "Kein Start: " + error.detail
          : error.message === "HTTP 403" ? "Zugriff verweigert. HTTPS-Adresse prüfen."
          : error.message === "HTTP 409" ? "Kein Start: Bus belegt oder Freigabe inzwischen geändert."
          : "Testanforderung nicht bestätigt. Der Test kann trotzdem laufen; Live-Status prüfen.";
      } finally {
        starting = false;
        invalidateStatus();
        void poll();
      }
    }

    stop.addEventListener("click", async () => {
      if (stopping) return;
      stopping = true;
      invalidateStatus();
      stopResult.textContent = "Stopp wird angefordert …";
      try {
        await request(API + "/stop", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: "{}",
        });
        stopResult.textContent = "Stoppanforderung beantwortet. Das bestätigt keine physische Abschaltung.";
      } catch {
        stopResult.textContent = "Stoppanforderung nicht bestätigt. Live-Status prüfen.";
      } finally {
        stopping = false;
        invalidateStatus();
        void poll();
      }
    });

    window.addEventListener("pagehide", () => {
      invalidateStatus();
    });
    window.addEventListener("pageshow", (event) => {
      if (!event.persisted) return;
      void poll();
    });
    void poll();
    setInterval(poll, POLL_MS);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", mount, { once: true });
  } else {
    mount();
  }
})();
