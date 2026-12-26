(() => {
  "use strict";

  const editor = document.getElementById("editor");
  const gutter = document.getElementById("line-numbers");
  const highlight = document.getElementById("highlight");
  const cursor = document.getElementById("cursor");
  const container = editor?.closest(".st-editor");
  if (!container || !gutter || !highlight || !cursor) return;

  const blockTypes = new Set(["R_TRIG", "F_TRIG", "TON", "TOF", "TP", "CTU", "CTD"]);

  function tokenize(source) {
    // Like the parser, take whole ASCII words and consume non-nested comments
    // before recognizing anything inside them. Keep unfinished comments visible.
    const scan = /\(\*|:=|[A-Za-z0-9_]+|\S/gu;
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
      if (!significant.length) extended = token.word === "VAR";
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
      if (/^S[0-9]{1,3}$/.test(station.word) && dot.word === "." && /^[IQ][0-9]{1,2}$/.test(port.word)) {
        station.kind = dot.kind = port.kind = "address";
        i += 2;
      }
    }
    return tokens;
  }

  function highlightDeclarationsAndCalls(tokens) {
    const instances = new Set();
    let i = 0;
    // Only leading declaration sections are special. Comments are not in this list.
    for (let section = 0; section < 2 && tokens[i]?.word === "VAR"; section++) {
      tokens[i++].kind = "keyword";
      if (tokens[i]?.word === "RETAIN") tokens[i++].kind = "keyword";
      let struct = false;
      for (; i < tokens.length; i++) {
        const token = tokens[i];
        if (token.word === "END_VAR") {
          tokens[i++].kind = "keyword";
          break;
        } else if (struct && token.word === "END_STRUCT") {
          token.kind = "keyword";
          struct = false;
        } else if (token.word === ":") {
          token.kind = "operator";
        } else if (tokens[i - 1].word === ":") {
          // FB type names also remain legal V2 I/O aliases. Color them as
          // types only after a declaration colon, not as ordinary operands.
          if (token.word === "BOOL") token.kind = "keyword";
          else if (!struct && token.word === "STRUCT") {
            token.kind = "keyword";
            struct = true;
          } else if (!struct && blockTypes.has(token.word)) {
            token.kind = "keyword";
            const name = tokens[i - 2];
            if (name?.kind === "symbol") instances.add(name.word);
          }
        }
      }
    }
    for (; i < tokens.length; i++) {
      const token = tokens[i];
      const previous = tokens[i - 1];
      if (token.word === ",") {
        token.kind = "operator";
      } else if ((previous.word === "END_VAR" || previous.word === ";") &&
                 tokens[i + 1]?.word === "(" && instances.has(token.word)) {
        token.kind = "keyword";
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
