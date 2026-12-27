// Historische Simulatoraufzeichnung. Ein Abruf findet nur im Klick-Handler statt.
(() => {
  "use strict";

  const CAPACITY = 512;
  const TIMEOUT_MS = 5000;
  const INTERVAL_LIMIT_US = 100000;
  const RESPONSE_KEYS = ["version", "project_id", "address", "capacity", "discarded", "samples"];
  const RECORDER_ERROR_KEYS = [...RESPONSE_KEYS, "recorder_error"];
  const RECORDER_WARNING = "Warnung: Interner Recorderfehler. Die Aufzeichnung kann unvollständig sein.";
  const SAMPLE_KEYS = ["seq", "t_us", "mode", "stop_generation", "inputs", "outputs"];
  const SVG = "http://www.w3.org/2000/svg";
  const number = new Intl.NumberFormat("de-DE", { maximumFractionDigits: 6 });
  const fmt = (value) => number.format(value);
  const fmtMs = (microseconds) => {
    // Erst den Rest abtrennen, damit große ganzzahlige Zeitwerte bei der Division keine µs verlieren.
    const remainder = microseconds % 1000;
    const whole = (microseconds - remainder) / 1000;
    const fraction = remainder ? `,${String(remainder).padStart(3, "0").replace(/0+$/, "")}` : "";
    return `${fmt(whole)}${fraction}\u00a0ms`;
  };
  const hexWord = (value) => `0x${value.toString(16).toUpperCase().padStart(4, "0")}`;
  const channelName = (index) => `${index < 16 ? "I" : "Q"}${index % 16}`;
  const bit = (sample, index) => ((index < 16 ? sample.inputs : sample.outputs) >>> (index % 16)) & 1;
  const uint = (value, max = Number.MAX_SAFE_INTEGER) => Number.isSafeInteger(value) && value >= 0 && value <= max;
  const validAddress = (address) => uint(address, 125) && address !== 2;
  const owns = (object, key) => Object.prototype.hasOwnProperty.call(object, key);
  const exactKeys = (object, keys) => object !== null && typeof object === "object" && !Array.isArray(object)
    && Object.keys(object).length === keys.length && keys.every((key) => owns(object, key));
  const sameSegment = (before, after) => before.mode === after.mode && before.stop_generation === after.stop_generation;

  function parse(data, address) {
    const invalid = () => { throw new Error("Ungültige Signalaufzeichnung."); };
    const recorderError = data != null && owns(data, "recorder_error");
    if (!validAddress(address) || !exactKeys(data, recorderError ? RECORDER_ERROR_KEYS : RESPONSE_KEYS)
      || (recorderError && data.recorder_error !== true)) invalid();
    const { version, project_id, address: source, capacity, discarded, samples } = data;
    if (version !== 1 || typeof project_id !== "string" || project_id.length !== 32 || !/^[0-9a-f]{32}$/.test(project_id)
      || source !== address || capacity !== CAPACITY || !uint(discarded) || !Array.isArray(samples)
      || samples.length > CAPACITY || (discarded > 0 && samples.length !== CAPACITY)
      || !uint(discarded + samples.length)) invalid();

    let time = null;
    let generation = 0;
    const copy = [];
    for (let i = 0; i < samples.length; i++) {
      const sample = samples[i];
      if (!exactKeys(sample, SAMPLE_KEYS)) invalid();
      const { seq, t_us, mode, stop_generation, inputs, outputs } = sample;
      if (seq !== discarded + i + 1 || !uint(stop_generation) || stop_generation < generation) invalid();
      if (mode === "ERROR") {
        if (t_us !== null || inputs !== null || outputs !== null) invalid();
      } else {
        // Ohne Überlauf ist die erste gültige Messzeit auch nach führenden ERRORs der Nullpunkt.
        if ((mode !== "STOP" && mode !== "RUN") || !uint(t_us) || !uint(inputs, 65535) || !uint(outputs, 65535)
          || (time !== null ? t_us < time : discarded === 0 && t_us !== 0)) invalid();
        time = t_us;
      }
      generation = stop_generation;
      copy.push({ seq, t_us, mode, stop_generation, inputs, outputs });
    }
    return { version, project_id, address: source, capacity, discarded, samples: copy,
      ...(recorderError ? { recorder_error: true } : {}) };
  }

  // [start, end) sind Indizes im validierten Originalarray, nicht in den SVG-Messpunkten.
  function collectIntervals(samples, start, end) {
    let count = 0, min_us = null, max_us = null, total = 0, over_limit = 0;
    for (let index = start + 1; index < end; index++) {
      const before = samples[index - 1], after = samples[index];
      if (before.mode !== "RUN" || !sameSegment(before, after) || after.seq !== before.seq + 1) continue;
      const delta = after.t_us - before.t_us;
      count++;
      min_us = min_us === null ? delta : Math.min(min_us, delta);
      max_us = max_us === null ? delta : Math.max(max_us, delta);
      total += delta;
      if (delta > INTERVAL_LIMIT_US) over_limit++;
    }
    return { count, min_us, total, max_us, over_limit };
  }

  function intervalStats(samples, start, end) {
    const { count, min_us, total, max_us, over_limit } = collectIntervals(samples, start, end);
    return { count, min_us, mean_us: count ? total / count : null, max_us, over_limit };
  }

  function mount(root) {
    const document = root.ownerDocument;
    const browser = document.defaultView;
    const find = (key) => root.querySelector(`#trace-${key}`);
    const addressField = find("address"), fetchButton = find("fetch"), status = find("status");
    const channelBox = find("channels"), channelSummary = find("channel-summary"), channelStatus = find("channel-status");
    const result = find("result"), info = find("info"), stats = find("stats"), view = find("view"), zoom = find("zoom");
    const tickField = find("tick"), axis = find("axis"), chart = find("chart"), legend = find("legend");
    const tickInfo = find("tick-info"), bitValues = find("bits");

    const channels = new Set([0, 16]);
    let addresses = [];
    let online = null;
    let pending = null;
    let capture = null;
    let latest = null;
    let cursor = 0;
    let plot = null;

    function element(tag, text = "") {
      const node = document.createElement(tag);
      node.textContent = text;
      return node;
    }
    function svg(tag, attributes = {}, text = "") {
      const node = document.createElementNS(SVG, tag);
      for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
      if (text) node.textContent = text;
      return node;
    }
    function option(value, text) {
      const node = element("option", text);
      node.value = value;
      return node;
    }
    function report(message, error = false) {
      status.dataset.error = String(error);
      status.textContent = message;
    }
    function orderedChannels() {
      return [...channels].sort((a, b) => a - b);
    }

    for (const [start, title] of [[0, "Eingänge (I)"], [16, "Sollausgänge (Q)"]]) {
      const group = element("fieldset");
      const grid = element("div");
      grid.className = "trace-channel-grid";
      group.append(element("legend", title), grid);
      for (let index = start; index < start + 16; index++) {
        const input = element("input");
        input.type = "checkbox";
        input.checked = channels.has(index);
        const label = element("label");
        label.append(input, channelName(index));
        grid.append(label);
        input.addEventListener("change", () => {
          if (input.checked && channels.size === 8) {
            input.checked = false;
            channelStatus.textContent = "Höchstens acht Kanäle sind möglich. Wählen Sie zuerst einen anderen ab.";
          } else if (!input.checked && channels.size === 1) {
            input.checked = true;
            channelStatus.textContent = "Mindestens ein Kanal muss ausgewählt bleiben.";
          } else {
            if (input.checked) channels.add(index);
            else channels.delete(index);
            channelSummary.textContent = `BOOL-Kanäle wählen (${channels.size} von 8)`;
            channelStatus.textContent = "1 bis 8 Kanäle; die Auswahl ändert nur die Darstellung.";
            if (capture?.samples.length) renderCursor(true);
          }
        });
      }
      channelBox.append(group);
    }

    function updateControls() {
      const available = online && addresses.length > 0;
      addressField.disabled = !available;
      fetchButton.disabled = !available;
      fetchButton.setAttribute("aria-disabled", String(!available || pending !== null));
    }
    function release(request) {
      pending = null;
      browser.clearTimeout(request.timer);
      updateControls();
    }
    function cancel() {
      if (!pending) return false;
      const request = pending;
      release(request);
      request.controller.abort();
      return true;
    }
    function clearCapture() {
      capture = plot = null;
      cursor = 0;
      result.hidden = true;
      stats?.replaceChildren();
      tickField.replaceChildren();
      chart.replaceChildren();
    }
    function readyMessage() {
      return addresses.length ? "Station wählen und Aufzeichnung manuell abrufen." : "Keine bestätigte Simulatorstation verfügbar.";
    }

    function sync({ addresses: confirmed, online: connected, projectChanged, epochChanged }) {
      const wasOnline = online;
      online = connected === true;
      let changed = false;
      if (online) {
        const next = Array.isArray(confirmed) ? [...new Set(confirmed.filter(validAddress))].sort((a, b) => a - b) : [];
        changed = next.length !== addresses.length || next.some((value, i) => value !== addresses[i]);
        if (changed) {
          const before = addressField.value;
          addresses = next;
          addressField.replaceChildren(...(addresses.length ? addresses.map((address) => option(address, `Station ${address}`))
            : [option("", "Keine Auswahl")]));
          if (before !== "" && addresses.includes(Number(before))) addressField.value = before;
        }
      }
      const canceled = (projectChanged || changed || !online || epochChanged === true) && cancel();
      if (projectChanged || changed) clearCapture();
      if (canceled) {
        const reason = !online ? "Simulator nicht verbunden."
          : projectChanged ? "Das Projekt wurde gewechselt."
          : epochChanged === true ? "Der Simulator meldet eine neue Laufepoche."
          : "Die verfügbaren Stationen haben sich geändert.";
        report(`Abruf abgebrochen: ${reason}${capture ? " Die bisherige historische Aufnahme bleibt sichtbar." : ""}`, true);
      } else if (!online && (wasOnline !== false || projectChanged)) {
        report(capture ? "Simulator nicht verbunden. Die bisherige historische Aufnahme bleibt sichtbar."
          : "Simulator nicht verbunden. Ein Abruf ist nicht möglich.");
      } else if (online && (!wasOnline || projectChanged || changed)) {
        report(capture ? "Die bisherige historische Aufnahme bleibt sichtbar. Nur ein manueller Abruf ersetzt sie."
          : readyMessage());
      }
      updateControls();
    }

    addressField.addEventListener("change", () => {
      const canceled = cancel();
      clearCapture();
      report(canceled ? "Abruf abgebrochen: Die Stationsauswahl wurde geändert." : readyMessage(), canceled);
    });

    // Ringfortschritt ist stationsübergreifend; überlappende Werte sind je Station unveränderlich.
    function consistent(snapshot, end, timed) {
      if (latest?.project_id !== snapshot.project_id) return true;
      if (end < latest.end || (timed && latest.timed && timed.t_us < latest.timed.t_us)) return false;
      const prior = latest.byAddress.get(snapshot.address);
      for (const sample of snapshot.samples) {
        if (sample.seq >= latest.end && sample.stop_generation < latest.generation) return false;
        if (latest.timed && sample.t_us !== null && sample.seq >= latest.timed.seq && sample.t_us < latest.timed.t_us) return false;
        const previous = prior?.samples[sample.seq - prior.discarded - 1];
        if (previous && SAMPLE_KEYS.some((key) => previous[key] !== sample[key])) return false;
      }
      return true;
    }

    function remember(snapshot, end, timed) {
      if (latest?.project_id !== snapshot.project_id) {
        latest = { project_id: snapshot.project_id, byAddress: new Map(), timed: null };
      }
      latest.end = end;
      latest.generation = snapshot.samples[snapshot.samples.length - 1]?.stop_generation ?? 0;
      // Ein reines ERROR-Fenster liefert keine neue Zeitbasis.
      if (timed) latest.timed = timed;
      for (const [address, prior] of latest.byAddress) {
        if (prior.discarded + prior.samples.length <= snapshot.discarded) latest.byAddress.delete(address);
      }
      latest.byAddress.set(snapshot.address, snapshot);
    }

    fetchButton.addEventListener("click", async () => {
      if (!online || pending || addressField.value === "") return;
      const address = Number(addressField.value);
      if (!addresses.includes(address)) return;
      if (typeof browser.AbortController !== "function" || typeof browser.fetch !== "function") {
        report("Dieser Browser unterstützt keinen abbrechbaren Abruf der Aufzeichnung.", true);
        return;
      }
      const request = { controller: new browser.AbortController() };
      pending = request; // Identität des Requests ist das Stale-Token, auch nach Ende des JSON-Lesens.
      request.timer = browser.setTimeout(() => {
        if (pending !== request) return;
        cancel();
        report("Abruf abgebrochen: Zeitlimit erreicht. Die Anzeige bleibt unverändert.", true);
      }, TIMEOUT_MS);
      updateControls();
      report(`Historische Aufzeichnung für Station ${address} wird abgerufen …`);
      try {
        const response = await browser.fetch(`/api/trace?address=${address}`, {
          method: "GET", cache: "no-store", signal: request.controller.signal,
        });
        if (pending !== request || addressField.value !== String(address)) return;
        if (!response.ok) {
          report(response.status === 503
            ? "Aufzeichnung nicht verfügbar: interner Recorderfehler. Die Anzeige bleibt unverändert."
            : "Aufzeichnung konnte nicht abgerufen werden. Die Anzeige bleibt unverändert.", true);
          return;
        }
        let snapshot;
        try {
          snapshot = parse(await response.json(), address);
        } catch {
          if (pending === request && addressField.value === String(address)) {
            report("Ungültige Signalaufzeichnung. Die Anzeige bleibt unverändert.", true);
          }
          return;
        }
        if (pending !== request || addressField.value !== String(address)) return;
        const end = snapshot.discarded + snapshot.samples.length;
        let timed = null;
        for (let i = snapshot.samples.length - 1; i >= 0; i--) {
          if (snapshot.samples[i].t_us === null) continue;
          timed = snapshot.samples[i];
          break;
        }
        if (!consistent(snapshot, end, timed)) {
          report("Veraltete oder widersprüchliche Signalaufzeichnung. Die Anzeige bleibt unverändert.", true);
          return;
        }
        const switched = latest !== null && latest.project_id !== snapshot.project_id;
        showCapture(snapshot);
        remember(snapshot, end, timed);
        const message = switched ? "Neue Simulator-Runtime erkannt. Angezeigt wird nur die historische Aufnahme dieses Abrufs."
          : "Historische Aufnahme aus diesem Abruf übernommen.";
        report(snapshot.recorder_error ? `${RECORDER_WARNING} ${message}` : message, snapshot.recorder_error === true);
      } catch {
        if (pending === request) report("Abruf fehlgeschlagen. Die bisherige Anzeige bleibt unverändert.", true);
      } finally {
        if (pending === request) release(request);
      }
    });

    function showCapture(snapshot) {
      capture = snapshot;
      plot = null;
      const { samples, address, discarded } = snapshot;
      result.hidden = false;
      view.hidden = samples.length === 0;
      info.dataset.recorderError = String(snapshot.recorder_error === true);
      const warning = snapshot.recorder_error ? `${RECORDER_WARNING} ` : "";
      const summary = `${warning}Historische Aufnahme · Station ${address}. `;
      if (!samples.length) {
        info.textContent = `${summary}Noch keine Ticks im Ring.`;
        renderStats(0, 0);
        tickField.replaceChildren();
        chart.replaceChildren();
        return;
      }
      const errors = samples.filter((sample) => sample.mode === "ERROR").length;
      info.textContent = `${summary}Ticks ${fmt(samples[0].seq)}–${fmt(samples[samples.length - 1].seq)} (${samples.length} von ${CAPACITY}). `
        + `Fehl-Ticks ohne Messwerte: ${errors}. Durch Ringüberlauf verworfen: ${fmt(discarded)}.`;
      tickField.replaceChildren(...samples.map((sample, index) => option(index,
        `#${fmt(sample.seq)} · ${sample.mode === "ERROR" ? "Fehler" : sample.mode}`)));
      cursor = samples.length - 1;
      renderCursor(true);
    }

    function selectTick(index) {
      if (!capture || !uint(index, capture.samples.length - 1)) return;
      cursor = index;
      renderCursor(false);
    }
    tickField.addEventListener("change", () => selectTick(tickField.selectedIndex));
    zoom.addEventListener("change", () => { if (capture?.samples.length) renderCursor(true); });
    chart.addEventListener("click", (event) => {
      if (!plot?.graphic) return;
      const x = event.clientX - plot.graphic.getBoundingClientRect().left;
      if (x < plot.left || x > plot.right) return;
      let closest = null;
      for (const point of plot.points) {
        const distance = Math.abs(point.x - x);
        if (closest === null || distance < closest.distance ||
            (distance === closest.distance && Math.abs(point.index - cursor) < Math.abs(closest.point.index - cursor))) {
          closest = { point, distance };
        }
      }
      if (closest) selectTick(closest.point.index);
    });

    function renderCursor(redraw) {
      const sample = capture.samples[cursor];
      const chosen = orderedChannels();
      tickField.selectedIndex = cursor;
      tickInfo.textContent = sample.mode === "ERROR"
        ? `Tick #${fmt(sample.seq)} · Fehler · STOP-Generation ${fmt(sample.stop_generation)} · Zeit und Signalwerte unbekannt.`
        : `Tick #${fmt(sample.seq)} · ${sample.mode} · STOP-Generation ${fmt(sample.stop_generation)} · ${fmt(sample.t_us)} µs seit erster gültiger Ringzeit. · Eingangswort ${hexWord(sample.inputs)} · Sollausgangswort ${hexWord(sample.outputs)}`;
      bitValues.replaceChildren(...chosen.map((channel) => {
        const item = element("div");
        const value = sample.mode === "ERROR" ? "—" : String(bit(sample, channel));
        item.append(element("dt", channelName(channel)), element("dd", value));
        return item;
      }));
      if (redraw || !plot || cursor < plot.start || cursor >= plot.end) {
        const count = Math.min(capture.samples.length, Number(zoom.value) || CAPACITY);
        const start = Math.max(0, Math.min(cursor - Math.floor(count / 2), capture.samples.length - count));
        drawPlot(start, start + count, chosen);
      }
      moveMarker(sample, chosen);
    }

    function moveMarker(sample, chosen) {
      if (!plot?.marker) return;
      const point = plot.byIndex.get(cursor);
      if (!point) {
        plot.marker.replaceChildren();
        return;
      }
      const { x } = point;
      plot.marker.replaceChildren(svg("path", { d: `M${x} 12V${plot.bottom}`, class: "trace-cursor" }),
        ...chosen.map((channel, lane) => svg("circle", {
          cx: x, cy: level(lane, bit(sample, channel)), r: 4, class: "trace-cursor-dot",
        })));
      const { scrollLeft, clientWidth } = chart;
      if (x < scrollLeft + 5 || x > scrollLeft + clientWidth - 5) chart.scrollLeft = x - clientWidth / 2;
    }

    const level = (lane, value) => 21 + lane * 40 + (value ? 0 : 20);

    function renderStats(start, end) {
      if (!stats) return; // Auch ältere DOM-Mocks ohne Statistikbereich bleiben verwendbar.
      const { samples } = capture;
      const range = start < end
        ? `Tickbereich: #${fmt(samples[start].seq)}–#${fmt(samples[end - 1].seq)}.`
        : "Tickbereich: keine Ticks im Ring.";
      const { count, min_us, total, max_us, over_limit } = collectIntervals(samples, start, end);
      const content = [element("h3", "Simulator-Zyklusstatistik"), element("p", range)];
      if (count) {
        // Den Mittelwert ohne gerundeten Gleitkommaquotienten auf ganze µs runden.
        const rest = total % count;
        const roundedMeanUs = (total - rest) / count + (2 * rest >= count ? 1 : 0);
        content.push(element("p", `Ausgewertete Intervalle: ${fmt(count)}`));
        const values = element("dl");
        for (const [label, value] of [["Minimum", min_us], ["Mittelwert", roundedMeanUs], ["Maximum", max_us]]) {
          const item = element("div");
          item.append(element("dt", label), element("dd", fmtMs(value)));
          values.append(item);
        }
        const limit = element("p");
        const text = `Überschreitungen (> 100 ms): ${fmt(over_limit)}`;
        if (over_limit) {
          limit.className = "trace-stats-exceeded";
          limit.append(element("strong", text));
        } else {
          limit.textContent = text;
        }
        content.push(values, limit);
      } else {
        content.push(element("p", "Keine auswertbaren RUN-Startabstände"));
      }
      const note = element("p", "Gemessene Abstände zwischen aufeinanderfolgenden RUN-Starts derselben STOP-Generation, "
        + "keine Ausführungsdauer (cycle_ms) und kein nomineller 50-ms-Takt. 100 ms sind eine informative Diagnosegrenze, "
        + "kein Watchdog und keine harte Frist; die Anzeige hat keine Auswirkung auf den Betrieb.");
      note.className = "hint";
      stats.replaceChildren(...content, note);
    }

    function drawPlot(start, end, chosen) {
      if (!plot || start !== plot.start || end !== plot.end) renderStats(start, end);
      let firstTime = null;
      const points = [];
      for (let index = start; index < end; index++) {
        const sample = capture.samples[index];
        if (sample.t_us === null) continue;
        if (firstTime === null) firstTime = sample.t_us;
        points.push({ index, sample });
      }
      chart.hidden = legend.hidden = points.length === 0;
      const range = `Fenster: #${fmt(capture.samples[start].seq)}–#${fmt(capture.samples[end - 1].seq)}.`;
      if (!points.length) {
        axis.textContent = `${range} Keine gültige Messzeit und keine Kurven in diesem Fenster.`;
        chart.replaceChildren();
        plot = { start, end };
        return;
      }
      const viewport = chart.clientWidth;
      const left = 54;
      const width = Math.max(300, viewport, left + 24 + points.length * 4);
      const right = width - 18;
      const bottom = 14 + chosen.length * 40;
      const span = points[points.length - 1].sample.t_us - firstTime;
      const xAt = (offset) => span ? left + offset / span * (right - left) : (left + right) / 2;
      const unit = span >= 1e6 ? [1e6, "s"] : span >= 1e3 ? [1e3, "ms"] : [1, "µs"];
      const leading = points[0].index - start;
      const trailing = end - 1 - points[points.length - 1].index;
      axis.textContent = `${range} Zeit ab erster gültiger Ringzeit: ${fmt(firstTime)} bis ${fmt(firstTime + span)} µs. `
        + (span ? `Achse: Abstand ab ${fmt(firstTime)} µs in ${unit[1]}.` : "Nur eine gültige Zeitposition in diesem Fenster.")
        + (leading || trailing ? ` Fehl-Ticks ohne Zeit am Fensterrand: ${leading} vorne, ${trailing} hinten.` : "");

      const graphic = svg("svg", { width, height: bottom + 32, "aria-hidden": "true", focusable: "false" });
      const hatch = svg("pattern", { id: "trace-error-hatch", patternUnits: "userSpaceOnUse", width: 7, height: 7 });
      hatch.append(svg("path", { d: "M-2 2L2 -2M0 7L7 0M5 9L9 5" }));
      const defs = svg("defs");
      defs.append(hatch);
      graphic.append(defs);

      // Nur identische Messzeiten teilen einen Markerplatz; Pixelabstände ändern keine Zeitpunkte.
      const groups = [];
      let group = null;
      let previous = null;
      const gaps = [];
      const breaks = [];
      for (const point of points) {
        point.x = xAt(point.sample.t_us - firstTime);
        if (!previous || point.sample.t_us !== previous.sample.t_us) {
          group = [];
          groups.push(group);
        }
        group.push(point);
        point.group = group;
        if (previous) {
          if (point.index !== previous.index + 1) {
            const gap = { from: previous.x, to: point.x };
            // Auch gleichzeitige Fehlergrenzen brauchen eine Markierung, aber keine behauptete Dauer.
            if (gap.to - gap.from < 1.5) {
              const middle = (gap.to + gap.from) / 2;
              gap.from = middle - .75;
              gap.to = middle + .75;
            }
            gaps.push(gap);
          } else if (!sameSegment(previous.sample, point.sample)) {
            breaks.push(point);
          }
        }
        previous = point;
      }
      for (const { from, to } of gaps) {
        graphic.append(svg("rect", { x: from, y: 12, width: to - from, height: bottom - 12, class: "trace-gap" }));
      }
      for (const group of groups) {
        if (group.length > 1) {
          graphic.append(svg("path", { d: `M${group[0].x - 1.5} 6h3`, class: "trace-dense" }));
        }
      }
      for (const { x } of breaks) graphic.append(svg("path", { d: `M${x} 12V${bottom}`, class: "trace-break" }));

      let grid = `M${left} ${bottom}H${right}`;
      const axisTick = (offset, anchor = "middle") => {
        const x = xAt(offset);
        grid += `M${x} 12V${bottom + 4}`;
        graphic.append(svg("text", { x, y: bottom + 21, "text-anchor": anchor }, fmt(offset / unit[0])));
      };
      axisTick(0);
      if (span) {
        const target = span / Math.max(1, (right - left) / 110);
        const magnitude = 10 ** Math.floor(Math.log10(target));
        const step = Math.max(1, [1, 2, 5, 10].find((factor) => factor * magnitude >= target) * magnitude);
        const clearance = 16 + 7 * fmt(span / unit[0]).length + 3.5 * fmt(step / unit[0]).length;
        for (let offset = step; offset < span && xAt(offset) <= right - clearance; offset += step) axisTick(offset);
        axisTick(span, "end");
      }
      for (const [lane, channel] of chosen.entries()) {
        graphic.append(svg("text", { x: 7, y: level(lane, 1) + 13, class: "trace-lane" }, channelName(channel)));
        for (const value of [1, 0]) {
          const y = level(lane, value);
          grid += `M${left} ${y}H${right}`;
          graphic.append(svg("text", { x: left - 11, y: y + 4, "text-anchor": "end" }, String(value)));
        }
      }
      graphic.append(svg("path", { d: grid, class: "trace-grid-lines" }));

      for (const [lane, channel] of chosen.entries()) {
        let steps = "";
        let last = null;
        let drawing = false;
        for (const point of points) {
          const y = level(lane, bit(point.sample, channel));
          if (last && point.index === last.index + 1 && point.group !== last.group && sameSegment(last.sample, point.sample)) {
            if (!drawing) steps += `M${last.x} ${level(lane, bit(last.sample, channel))}`;
            steps += `H${point.x}`;
            if (bit(last.sample, channel) !== bit(point.sample, channel)) steps += `V${y}`;
            drawing = true;
          } else {
            drawing = false;
          }
          last = point;
        }
        let dots = "";
        let squares = "";
        for (const group of groups) {
          if (group.length === 1) {
            const [{ x, sample }] = group;
            dots += `M${x - 1.5} ${level(lane, bit(sample, channel))}a1.5 1.5 0 1 0 3 0a1.5 1.5 0 1 0 -3 0z`;
          } else {
            // Gleichzeitige Pegel am selben X markieren; die Tickauswahl zeigt jeden Einzelwert.
            const values = new Set(group.map(({ sample }) => bit(sample, channel)));
            for (const value of values) squares += `M${group[0].x - 1.5} ${level(lane, value) - 2}h3v4h-3z`;
          }
        }
        if (steps) graphic.append(svg("path", { d: steps, class: "trace-step" }));
        if (dots) graphic.append(svg("path", { d: dots, class: "trace-point" }));
        if (squares) graphic.append(svg("path", { d: squares, class: "trace-point" }));
      }
      const marker = svg("g", { "pointer-events": "none" });
      graphic.append(marker);
      chart.replaceChildren(graphic);
      plot = { start, end, viewport, graphic, left, right, bottom, marker, points,
        byIndex: new Map(points.map((point) => [point.index, point])) };
    }

    if (typeof browser.ResizeObserver === "function") {
      const observer = new browser.ResizeObserver(() => {
        if (capture?.samples.length && !chart.hidden && plot?.viewport !== chart.clientWidth) renderCursor(true);
      });
      observer.observe(chart);
    }
    return { sync };
  }

  window.SentinelTrace = Object.freeze({ mount, parse, intervalStats });
})();
