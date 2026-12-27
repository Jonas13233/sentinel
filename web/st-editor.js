(() => {
  "use strict";

  const editor = document.getElementById("editor");
  const gutter = document.getElementById("line-numbers");
  const highlight = document.getElementById("highlight");
  const cursor = document.getElementById("cursor");
  const container = editor?.closest(".st-editor");
  if (!container || !gutter || !highlight || !cursor) return;

  const blockTypes = new Set(["R_TRIG", "F_TRIG", "TON", "TOF", "TP", "CTU", "CTD"]);
  const scale = {
    pins: new Set(["IN", "RAW_MIN", "RAW_MAX", "OUT_MIN", "OUT_MAX"]),
    outputs: new Set(["VALUE", "VALID"]),
  };
  const qualifiedBlocks = new Map([
    ["SCALE_U16", scale],
    ["PID_U16", {
      pins: new Set(["EN", "PV", "SP", "KP", "KI", "KD", "TS", "MAX"]),
      // ERROR, ARMED and INTEGRAL are only visible in the monitor.
      outputs: new Set(["OUT", "VALID", "LIMIT", "FAULT"]),
    }],
  ]);
  const stationName = /^S[0-9]{1,3}$/;
  const definitionEnds = new Map([["FUNCTION", "END_FUNCTION"], ["FUNCTION_BLOCK", "END_FUNCTION_BLOCK"]]);
  const definitionSections = new Set(["VAR_INPUT", "VAR_OUTPUT", "VAR"]);

  function tokenize(source) {
    // Like the parser, take whole ASCII words and consume non-nested comments
    // before recognizing anything inside them. Keep unfinished comments visible.
    // Python re's \s includes U+001C–U+001F and excludes U+FEFF.
    const scan = /\(\*|:=|[A-Za-z0-9_]+|[^\p{White_Space}\x1c-\x1f]/gu;
    const durationSuffix = /#[0-9]+(?:ms|s)(?![A-Za-z0-9_])/iy;
    const tokens = [];
    const significant = [];
    let extended = false;
    for (let match; (match = scan.exec(source));) {
      const token = { start: match.index, end: scan.lastIndex, kind: "" };
      tokens.push(token);
      if (match[0] === "(*") {
        const close = source.indexOf("*)", token.end);
        token.end = scan.lastIndex = close < 0 ? source.length : close + 2;
        token.kind = "comment";
        continue;
      }
      token.word = match[0].toUpperCase();
      if (!significant.length) extended = token.word === "VAR" || definitionEnds.has(token.word);
      durationSuffix.lastIndex = token.end;
      if (extended && token.word === "T" && durationSuffix.test(source)) {
        token.end = scan.lastIndex = durationSuffix.lastIndex;
        token.word = source.slice(token.start, token.end).toUpperCase();
        token.kind = "number";
      } else if (/^(TRUE|FALSE)$/.test(token.word)) token.kind = "keyword";
      else if (/^(AND|OR|XOR|NOT|:=|[().;])$/.test(token.word)) token.kind = "operator";
      else if (/^[0-9]+$/.test(match[0])) token.kind = "number";
      else if (/^[A-Za-z_][A-Za-z0-9_]*$/.test(match[0])) token.kind = "symbol";
      significant.push(token);
    }

    if (extended) highlightDeclarationsAndCalls(significant);

    // Whitespace and comments can separate the three tokens of an address.
    for (let i = 0; i + 2 < significant.length; i++) {
      const [station, dot, port] = [significant[i], significant[i + 1], significant[i + 2]];
      if (stationName.test(station.word) && dot.word === "." && /^[IQ][0-9]{1,2}$/.test(port.word)) {
        station.kind = dot.kind = port.kind = "address";
        i += 2;
      }
    }
    return tokens;
  }

  function highlightDeclarationsAndCalls(tokens) {
    const functions = new Set();
    const blocks = new Map();
    const instances = new Map();
    const bodies = [];
    let i = 0;

    // Recognize a header, not an assignment to an alias with the same spelling.
    const hasHeader = (index) => !tokens[index + 1] || tokens[index + 1].kind === "symbol";
    while (definitionEnds.has(tokens[i]?.word) && hasHeader(i)) {
      const endWord = definitionEnds.get(tokens[i].word);
      tokens[i++].kind = "keyword";
      const name = tokens[i++];
      if (!name) return;
      name.kind = "keyword";
      const outputs = new Set();
      if (endWord === "END_FUNCTION") {
        functions.add(name.word);
        if (tokens[i]?.word === ":") {
          tokens[i++].kind = "operator";
          if (tokens[i]?.word === "BOOL") tokens[i++].kind = "keyword";
        }
      } else {
        blocks.set(name.word, outputs);
      }
      let end = i;
      for (; end < tokens.length; end++) {
        const previous = tokens[end - 1]?.word;
        if (tokens[end].word === endWord && (end === i || previous === ";" || previous === "END_VAR") &&
            ![":", ":=", "("].includes(tokens[end + 1]?.word)) break;
      }
      while (i < end && definitionSections.has(tokens[i].word) && hasHeader(i)) {
        const fields = tokens[i].word === "VAR_OUTPUT" ? outputs : null;
        i = highlightSection(i, end, false, fields);
      }
      bodies.push([i, end]);
      if (tokens[end]) tokens[end].kind = "keyword";
      i = end + 1;
      if (tokens[i]?.word === ";") i++;
    }

    // Only leading declaration sections are special, including after definitions.
    for (let section = 0; section < 2 && tokens[i]?.word === "VAR" && hasHeader(i); section++) {
      i = highlightSection(i, tokens.length, true, null);
    }
    for (const [start, end] of bodies) highlightBody(start, end, false);
    highlightBody(i, tokens.length, true);

    function highlightSection(start, end, main, outputs) {
      tokens[start++].kind = "keyword";
      const retained = main && tokens[start]?.word === "RETAIN";
      if (retained) tokens[start++].kind = "keyword";
      let struct = false;
      for (let j = start; j < end; j++) {
        const token = tokens[j];
        if (token.word === "END_VAR") {
          token.kind = "keyword";
          return j + 1;
        } else if (struct && token.word === "END_STRUCT") {
          token.kind = "keyword";
          struct = false;
        } else if (token.word === ":") {
          token.kind = "operator";
        } else if (j > start && tokens[j - 1].word === ":") {
          const name = tokens[j - 2];
          const qualifier = tokens[j + 2];
          const qualified = token.word === "STD" && tokens[j + 1]?.word === "." &&
            qualifier?.kind === "symbol" ? qualifiedBlocks.get(qualifier.word) : undefined;
          // Types and pin names are contextual; ordinary operands stay symbols.
          if (token.word === "BOOL") {
            token.kind = "keyword";
            if (outputs && name?.kind === "symbol") {
              outputs.add(name.word);
              name.kind = "keyword";
            }
          } else if (main && !struct && token.word === "STRUCT") {
            token.kind = "keyword";
            struct = true;
          } else if (main && !retained && !struct && name?.kind === "symbol" &&
              token.kind === "symbol" && qualified) {
            token.kind = qualifier.kind = "keyword";
            instances.set(name.word, qualified);
            j += 2;
          } else if (main && !struct && token.kind === "symbol" && tokens[j + 1]?.word !== "." &&
              (blockTypes.has(token.word) || blocks.has(token.word))) {
            token.kind = "keyword";
            if (name?.kind === "symbol") instances.set(name.word, { outputs: blocks.get(token.word) });
          }
        }
      }
      return end;
    }

    function highlightBody(start, end, main) {
      const calls = [];
      for (let j = start; j < end; j++) {
        const token = tokens[j];
        const previous = tokens[j - 1];
        const next = tokens[j + 1];
        const atStatement = j === start || previous?.word === ";";
        const instance = main && atStatement ? instances.get(token.word) : undefined;
        if (token.kind === "symbol" && next?.word === "(" && previous?.word !== "." &&
            (instance || functions.has(token.word))) {
          token.kind = "keyword";
          const call = instance ?? {};
          calls.push(call);
          highlightPin(j + 2, end, call);
          j++; // Opening parenthesis already counted for this call.
        } else if (token.word === "(") {
          calls.push(null);
        } else if (token.word === ")") {
          calls.pop();
        } else if (token.word === ",") {
          token.kind = "operator";
          highlightPin(j + 1, end, calls[calls.length - 1]);
        } else if (main && token.word === "." && previous?.kind === "symbol" && next?.kind === "symbol" &&
            instances.get(previous.word)?.outputs?.has(next.word)) {
          next.kind = "keyword";
        } else if (main && atStatement && j + 3 < end && tokens[j + 3].word === ":=") {
          highlightWordAddress(j, end, "QW");
        }
      }
    }

    function highlightPin(index, end, call) {
      if (call && index + 1 < end && tokens[index].kind === "symbol" && tokens[index + 1].word === ":=" &&
          (!call.pins || call.pins.has(tokens[index].word))) {
        tokens[index].kind = "keyword";
        if (call === scale && tokens[index].word === "IN") highlightWordAddress(index + 2, end, "IW");
      }
    }

    function highlightWordAddress(index, end, port) {
      if (index + 2 >= end) return;
      const station = tokens[index];
      const dot = tokens[index + 1];
      const word = tokens[index + 2];
      if (stationName.test(station.word) && dot.word === "." && word.word === port) {
        station.kind = dot.kind = word.kind = "address";
      }
    }
  }

  let source;
  let lines;
  let lineStarts;
  let textNodes;

  function paint(value) {
    source = value;
    lines = source.split("\n");
    let offset = 0;
    lineStarts = lines.map((line) => {
      const start = offset;
      offset += line.length + 1;
      return start;
    });
    gutter.textContent = lines.map((_, index) => index + 1).join("\n");

    const fragment = document.createDocumentFragment();
    textNodes = [];
    function append(text, start, kind) {
      if (!text) return;
      const node = document.createTextNode(text);
      textNodes.push({ node, start });
      if (kind) {
        const span = document.createElement("span");
        span.className = `st-${kind}`;
        span.append(node);
        fragment.append(span);
      } else {
        fragment.append(node);
      }
    }

    const tokens = tokenize(source);
    let end = 0;
    for (let i = 0; i < tokens.length; i++) {
      const { start, kind } = tokens[i];
      append(source.slice(end, start), end, "");
      end = tokens[i].end;
      // A contiguous address should render as one span (e.g. S5.Q0).
      while (kind === "address" && tokens[i + 1]?.kind === kind && tokens[i + 1].start === end) {
        end = tokens[++i].end;
      }
      append(source.slice(start, end), start, kind);
    }
    append(source.slice(end), end, "");
    // A terminal LF in a <pre> needs a following zero-width glyph to give
    // its empty line a line box, as the textarea does natively.
    if (source === "" || source.endsWith("\n")) append("\u200b", source.length, "");
    highlight.replaceChildren(fragment);
  }

  function syncScroll() {
    highlight.scrollTop = gutter.scrollTop = editor.scrollTop;
    highlight.scrollLeft = editor.scrollLeft;
  }

  function syncViewport() {
    // Hidden overflow on the mirrors has no scrollbar gutter. Match the
    // textarea's client box so they can scroll to the same right/bottom edge.
    if (editor.clientWidth && editor.clientHeight) {
      highlight.style.maxWidth = `${editor.clientWidth + highlight.offsetWidth - highlight.clientWidth}px`;
      for (const layer of [highlight, gutter]) {
        layer.style.maxHeight = `${editor.clientHeight + layer.offsetHeight - layer.clientHeight}px`;
      }
    }
    syncScroll();
  }

  function lineAt(offset) {
    let low = 0;
    let high = lineStarts.length;
    while (low + 1 < high) {
      const middle = Math.floor((low + high) / 2);
      if (lineStarts[middle] <= offset) low = middle;
      else high = middle;
    }
    return low;
  }

  function updateCursor() {
    const offset = editor.selectionDirection === "backward" ? editor.selectionStart : editor.selectionEnd;
    const line = lineAt(offset);
    const column = Array.from(source.slice(lineStarts[line], offset)).length + 1;
    const label = `Zeile ${line + 1}, Spalte ${column}`;
    if (cursor.textContent !== label) cursor.textContent = label;
  }

  function refresh() {
    if (source !== editor.value) {
      paint(editor.value);
      syncViewport();
    } else {
      syncScroll();
    }
    updateCursor();
  }

  function reveal(start, length) {
    // The mirror gives actual glyph geometry, including tabs and wide Unicode.
    // Measure against the textarea viewport; move only its own scroll position.
    if (!document.createRange || !editor.clientWidth || !editor.clientHeight) return;
    let low = 0;
    let high = textNodes.length;
    while (low + 1 < high) {
      const middle = Math.floor((low + high) / 2);
      if (textNodes[middle].start <= start) low = middle;
      else high = middle;
    }
    const { node, start: nodeStart } = textNodes[low];
    const range = document.createRange();
    range.setStart(node, start - nodeStart);
    range.setEnd(node, start - nodeStart + length);
    const rect = range.getClientRects()[0];
    if (!rect) return;
    const viewport = editor.getBoundingClientRect();
    const left = viewport.left + editor.clientLeft;
    const top = viewport.top + editor.clientTop;
    const right = left + editor.clientWidth;
    const bottom = top + editor.clientHeight;
    if (rect.left < left) editor.scrollLeft += Math.floor(rect.left - left);
    else if (rect.right > right) editor.scrollLeft += Math.ceil(rect.right - right);
    if (rect.top < top) editor.scrollTop += Math.floor(rect.top - top);
    else if (rect.bottom > bottom) editor.scrollTop += Math.ceil(rect.bottom - bottom);
  }

  function locate(line, column) {
    if (!Number.isInteger(line) || line < 1 || !Number.isInteger(column) || column < 1 || editor.disabled) return;
    refresh();
    const row = Math.min(line, lines.length) - 1;
    const text = lines[row];
    let index = 0;
    for (const point of text) {
      if (column-- === 1) break;
      index += point.length;
    }
    const point = text.codePointAt(index);
    const length = point === undefined ? 0 : point > 0xffff ? 2 : 1;
    const start = lineStarts[row] + index;
    editor.focus();
    editor.setSelectionRange(start, start + length, "backward");
    syncScroll();
    reveal(start, length);
    syncScroll();
    updateCursor();
  }

  editor.addEventListener("input", refresh);
  editor.addEventListener("scroll", syncScroll, { passive: true });
  for (const event of ["selectionchange", "select", "focus", "keyup", "click"]) {
    editor.addEventListener(event, updateCursor);
  }
  refresh();
  container.classList.add("st-ready");
  syncViewport();
  if (typeof ResizeObserver !== "undefined") new ResizeObserver(syncViewport).observe(editor);
  window.STEditor = { refresh, locate };
})();
