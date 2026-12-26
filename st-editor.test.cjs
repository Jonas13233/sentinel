const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { test } = require("node:test");
const { runInNewContext } = require("node:vm");

const source = readFileSync(join(__dirname, "web", "st-editor.js"), "utf8");

class Element extends EventTarget {
  children = [];
  style = {};
  classList = new Set();
  scrollLeft = 0;
  scrollTop = 0;

  constructor(tag) {
    super();
    this.tag = tag;
  }

  get textContent() { return this.children.map((child) => child.textContent).join(""); }
  set textContent(text) { this.children = [{ textContent: String(text) }]; }
  set innerHTML(_) { assert.fail("Editor text must not be interpreted as HTML"); }
  append(node) { this.children.push(node); }
  replaceChildren(fragment) { this.children = [...fragment.children]; }
  fire(type) { return this.dispatchEvent(new Event(type, { cancelable: true })); }
}

function fixture(value = "", { incomplete = false } = {}) {
  const container = new Element("div");
  const gutter = Object.assign(new Element("pre"), { offsetHeight: 125, clientHeight: 123 });
  const highlight = Object.assign(new Element("pre"), {
    offsetWidth: 255, clientWidth: 253, offsetHeight: 125, clientHeight: 123,
  });
  const cursor = new Element("span");
  const editor = Object.assign(new Element("textarea"), {
    value, disabled: false, selectionStart: 0, selectionEnd: 0, selectionDirection: "none",
    clientWidth: 240, clientHeight: 110, clientLeft: 1, clientTop: 1,
    closest: (selector) => selector === ".st-editor" ? container : null,
    getBoundingClientRect: () => ({ left: 20, top: 10 }),
    focus() { this.focused = true; this.fire("focus"); },
    setSelectionRange(start, end, direction) {
      Object.assign(this, { selectionStart: start, selectionEnd: end, selectionDirection: direction });
    },
  });
  const nodes = { editor, "line-numbers": gutter, highlight: incomplete ? null : highlight, cursor };
  const tags = [];
  const ranges = [];
  let resize;
  let rangeRect;
  const document = {
    getElementById: (id) => nodes[id],
    createElement(tag) { tags.push(tag); return new Element(tag); },
    createTextNode: (text) => ({ nodeType: 3, textContent: text }),
    createDocumentFragment: () => new Element("fragment"),
    createRange() {
      const offsets = {};
      ranges.push(offsets);
      return {
        setStart(node, offset) { offsets.node = node; offsets.start = offset; },
        setEnd(node, offset) { assert.equal(node, offsets.node); offsets.end = offset; },
        getClientRects() { return rangeRect ? [rangeRect] : []; },
      };
    },
  };
  const window = {};
  runInNewContext(source, {
    document, window,
    ResizeObserver: class {
      constructor(callback) { resize = callback; }
      observe(node) { assert.equal(node, editor); }
    },
  });
  return {
    container, editor, gutter, highlight, cursor, api: window.STEditor, tags, ranges,
    resize: () => resize(), setRangeRect: (rect) => { rangeRect = rect; },
  };
}

const highlighted = (node) => node.children.filter((child) => child.className)
  .map((child) => [child.className, child.textContent]);

test("deferred startup is inert without complete markup", () => {
  const { api, container } = fixture("S5.Q0 := TRUE;", { incomplete: true });
  assert.equal(api, undefined);
  assert.equal(container.classList.has("st-ready"), false);
});

test("case-insensitive ST tokens and literal DOM text, including split addresses", () => {
  const program = "s05.q01 := nOt (false aNd Motor_2 xor S5 (* .fake *) . i0) oR TRUE;\n" +
    "ANDY := 42; <img src=x onerror=alert(1)>";
  const { container, editor, gutter, highlight, cursor, tags } = fixture(program);
  assert.ok(container.classList.has("st-ready"));
  assert.equal(editor.value, program);
  assert.equal(highlight.textContent, program);
  assert.equal(gutter.textContent, "1\n2");
  assert.equal(cursor.textContent, "Zeile 1, Spalte 1");
  assert.ok(tags.length && tags.every((tag) => tag === "span"));
  assert.deepEqual(highlighted(highlight).slice(0, 23), [
    ["st-address", "s05.q01"], ["st-operator", ":="], ["st-operator", "nOt"],
    ["st-operator", "("], ["st-keyword", "false"], ["st-operator", "aNd"],
    ["st-symbol", "Motor_2"], ["st-operator", "xor"], ["st-address", "S5"],
    ["st-comment", "(* .fake *)"], ["st-address", "."], ["st-address", "i0"],
    ["st-operator", ")"], ["st-operator", "oR"], ["st-keyword", "TRUE"],
    ["st-operator", ";"], ["st-symbol", "ANDY"], ["st-operator", ":="],
    ["st-number", "42"], ["st-operator", ";"], ["st-symbol", "img"],
    ["st-symbol", "src"], ["st-symbol", "x"],
  ]);
});

test("declarations, FB calls and time literals are colored without changing the source", () => {
  const program = [
    "(* VAR *) vAr",
    "  M : bOoL := TRUE;",
    "  DB1 : Struct Lampe : BOOL; Frei : BOOL := TRUE; End_Struct;",
    "  T1 : (* Timer *) tOn; T2 : TOF; T3 : TP;",
    "  C1 : CTU; C2 : CTD; E1 : R_TRIG; F1 : F_TRIG;",
    "eNd_VaR",
    "t1 (* call *) (PT := t#100MS, IN := TON);",
    "T2(IN := DB1.Frei, PT := T#1s); T3(IN := M, PT := T#0ms);",
    "C1(PV := 3, CU := M, R := FALSE); C2(PV := 3, CD := M, LD := TRUE);",
    "E1(CLK := M); F1(CLK := t1.Q);",
    "S5.Q0 := T1.Q AND TON AND TOF AND TP AND CTU AND CTD AND R_TRIG AND F_TRIG;",
  ].join("\n");
  const { editor, highlight } = fixture(program);
  assert.equal(editor.value, program);
  assert.equal(highlight.textContent, program);
  const spans = highlighted(highlight);
  assert.deepEqual(spans.filter(([kind]) => kind === "st-keyword").map(([, text]) => text), [
    "vAr", "bOoL", "TRUE", "Struct", "BOOL", "BOOL", "TRUE", "End_Struct",
    "tOn", "TOF", "TP", "CTU", "CTD", "R_TRIG", "F_TRIG", "eNd_VaR",
    "t1", "T2", "T3", "C1", "FALSE", "C2", "TRUE", "E1", "F1",
  ]);
  assert.deepEqual(spans.filter(([kind]) => kind === "st-number").map(([, text]) => text),
    ["t#100MS", "T#1s", "T#0ms", "3", "3"]);
  for (const name of ["TON", "TOF", "TP", "CTU", "CTD", "R_TRIG", "F_TRIG", "Frei", "T1", "Q"]) {
    assert.ok(spans.some(([kind, text]) => kind === "st-symbol" && text === name), name);
  }
  assert.ok(spans.some(([kind, text]) => kind === "st-address" && text === "S5.Q0"));
  assert.ok(spans.some(([kind, text]) => kind === "st-operator" && text === ":"));
  assert.ok(spans.some(([kind, text]) => kind === "st-operator" && text === ","));
});

test("leading VAR RETAIN sections are colored alone or in either order with VAR", () => {
  const retain = "vAr (* block modifier *) ReTaIn\n" +
    "  M : bOoL; DB1 : Struct Lampe : BOOL; End_Struct;\n" +
    "eNd_VaR";
  const regular = "VAR T1 : TON; END_VAR";
  const retainKeywords = ["vAr", "ReTaIn", "bOoL", "Struct", "BOOL", "End_Struct", "eNd_VaR"];
  const regularKeywords = ["VAR", "TON", "END_VAR"];
  const call = "T1(IN := DB1.Lampe, PT := T#1s);";
  for (const [body, keywords, hasCall] of [
    [`${retain}\nS5.Q0 := M;`, retainKeywords, false],
    [`${retain}\n(* between *)\n${regular}\n${call}`, [...retainKeywords, ...regularKeywords, "T1"], true],
    [`${regular}\n(* between *)\n${retain}\n${call}`, [...regularKeywords, ...retainKeywords, "T1"], true],
  ]) {
    const program = `(* VAR RETAIN *)\n${body}`;
    const { highlight } = fixture(program);
    assert.equal(highlight.textContent, program);
    const spans = highlighted(highlight);
    assert.deepEqual(spans.filter(([kind]) => kind === "st-keyword").map(([, text]) => text), keywords);
    assert.ok(spans.some(([kind, text]) => kind === "st-comment" && text === "(* block modifier *)"));
    assert.equal(spans.some(([kind, text]) => kind === "st-number" && text === "T#1s"), hasCall);
  }
});

test("extensions require a leading VAR and never color a partial time literal", () => {
  const legacy = fixture("(* VAR RETAIN *) TON := TOF OR TP; S5.Q0 := TON AND RETAIN;");
  assert.deepEqual(highlighted(legacy.highlight).filter(([kind]) => kind === "st-symbol"), [
    ["st-symbol", "TON"], ["st-symbol", "TOF"], ["st-symbol", "TP"], ["st-symbol", "TON"],
    ["st-symbol", "RETAIN"],
  ]);
  const program = "VAR T1 : TON; END_VAR T1(IN := TRUE, PT := T#1msExtra);" +
    " T1(IN := TRUE, PT := T #1s); Unknown(IN := TRUE, PT := T#1.5s);";
  const { highlight } = fixture(program);
  assert.equal(highlight.textContent, program);
  const spans = highlighted(highlight);
  assert.ok(spans.some(([kind, text]) => kind === "st-symbol" && text === "Unknown"));
  assert.ok(!spans.some(([kind, text]) => kind === "st-number" && /^t#/i.test(text)));
});

test("comments span lines, close on the first terminator and can be unfinished", () => {
  const first = "(* TRUE\n(* S5.Q0 *)";
  const unfinished = "(* <script>\nNOT FALSE";
  const program = `${first} TRUE\n${unfinished}`;
  const { gutter, highlight } = fixture(program);
  assert.equal(highlight.textContent, program);
  assert.equal(gutter.textContent, "1\n2\n3\n4");
  assert.deepEqual(highlighted(highlight), [
    ["st-comment", first], ["st-keyword", "TRUE"], ["st-comment", unfinished],
  ]);
});

test("input and refresh reflect programmatic edits, blank lines and Unicode cursor positions", () => {
  const { api, editor, gutter, highlight, cursor } = fixture();
  assert.equal(gutter.textContent, "1");
  editor.value = "(*😀*)\n\n";
  editor.setSelectionRange(4, 4, "none");
  api.refresh();
  assert.equal(cursor.textContent, "Zeile 1, Spalte 4");
  assert.equal(gutter.textContent, "1\n2\n3");
  assert.equal(highlight.textContent, `${editor.value}\u200b`);
  editor.setSelectionRange(2, 4, "backward");
  editor.fire("selectionchange");
  assert.equal(cursor.textContent, "Zeile 1, Spalte 3");
  editor.setSelectionRange(2, 4, "forward");
  editor.fire("select");
  assert.equal(cursor.textContent, "Zeile 1, Spalte 4");
  editor.value = "\tFALSE\n";
  editor.setSelectionRange(editor.value.length, editor.value.length, "none");
  editor.fire("input");
  assert.equal(gutter.textContent, "1\n2");
  assert.equal(highlight.textContent, `${editor.value}\u200b`);
  assert.equal(cursor.textContent, "Zeile 2, Spalte 1");
  for (const key of ["Tab", "Enter", "ArrowLeft", "x"]) {
    const event = Object.assign(new Event("keydown", { cancelable: true }), { key });
    assert.equal(editor.dispatchEvent(event), true);
    assert.equal(event.defaultPrevented, false);
  }
});

test("diagnostic navigation focuses and selects a complete Unicode code point", () => {
  const { api, cursor, editor, ranges } = fixture("TRUE\n(*😀a*)\n");
  api.locate(2, 3);
  assert.equal(editor.focused, true);
  assert.equal(editor.value.slice(editor.selectionStart, editor.selectionEnd), "😀");
  assert.equal(cursor.textContent, "Zeile 2, Spalte 3");
  assert.deepEqual([ranges.at(-1).start, ranges.at(-1).end], [2, 4]);
  api.locate(2, 4);
  assert.equal(editor.value.slice(editor.selectionStart, editor.selectionEnd), "a");
  api.locate(2, 99);
  assert.equal(editor.selectionStart, editor.value.lastIndexOf("\n"));
  assert.equal(editor.selectionStart, editor.selectionEnd);
  api.locate(99, 99);
  assert.equal(editor.selectionStart, editor.value.length);
  assert.equal(editor.selectionStart, editor.selectionEnd);
  editor.focused = false;
  api.locate(0, 1);
  assert.equal(editor.focused, false);
  editor.disabled = true;
  api.locate(1, 1);
  assert.equal(editor.focused, false);
});

test("scroll and resize keep both mirrors aligned and locate reveals offscreen text", () => {
  const { api, editor, gutter, highlight, resize, setRangeRect } = fixture("(* mit\tTab *)");
  assert.equal(highlight.style.maxWidth, "242px");
  assert.equal(highlight.style.maxHeight, "112px");
  assert.equal(gutter.style.maxHeight, "112px");
  editor.scrollTop = 38;
  editor.scrollLeft = 57;
  editor.fire("scroll");
  assert.deepEqual([highlight.scrollTop, gutter.scrollTop, highlight.scrollLeft, gutter.scrollLeft], [38, 38, 57, 0]);
  editor.clientWidth = 210;
  editor.clientHeight = 100;
  resize();
  assert.equal(highlight.style.maxWidth, "212px");
  assert.equal(gutter.style.maxHeight, "102px");
  setRangeRect({ left: 246, right: 255, top: 122, bottom: 135 });
  api.locate(1, 9);
  assert.deepEqual([editor.scrollTop, gutter.scrollTop, highlight.scrollTop, editor.scrollLeft, highlight.scrollLeft],
    [62, 62, 62, 81, 81]);
});
