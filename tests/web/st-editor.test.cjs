const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { test } = require("node:test");
const { runInNewContext } = require("node:vm");

const source = readFileSync(join(__dirname, "../..", "web", "st-editor.js"), "utf8");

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
    "S5.Q0 := T1.Q AND TON AND TOF AND TP AND CTU AND CTD AND R_TRIG AND F_TRIG " +
      "AND IN AND PT AND PV AND CU AND R AND CD AND LD AND CLK;",
  ].join("\n");
  const { editor, highlight } = fixture(program);
  assert.equal(editor.value, program);
  assert.equal(highlight.textContent, program);
  const spans = highlighted(highlight);
  assert.deepEqual(spans.filter(([kind]) => kind === "st-keyword").map(([, text]) => text), [
    "vAr", "bOoL", "TRUE", "Struct", "BOOL", "BOOL", "TRUE", "End_Struct",
    "tOn", "TOF", "TP", "CTU", "CTD", "R_TRIG", "F_TRIG", "eNd_VaR",
    "t1", "PT", "IN", "T2", "IN", "PT", "T3", "IN", "PT",
    "C1", "PV", "CU", "R", "FALSE", "C2", "PV", "CD", "LD", "TRUE", "E1", "CLK", "F1", "CLK",
  ]);
  const pinNames = ["IN", "PT", "PV", "CU", "R", "CD", "LD", "CLK"];
  assert.deepEqual(spans.filter(([kind, text]) => kind === "st-symbol" && pinNames.includes(text))
    .map(([, text]) => text), pinNames);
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
    [`${retain}\n(* between *)\n${regular}\n${call}`, [...retainKeywords, ...regularKeywords, "T1", "IN", "PT"], true],
    [`${regular}\n(* between *)\n${retain}\n${call}`, [...regularKeywords, ...retainKeywords, "T1", "IN", "PT"], true],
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

test("standard extensions require a leading declaration and never color a partial time literal", () => {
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

test("custom definitions, VAR sections, nested calls and FB outputs are highlighted in context", () => {
  const program = [
    "(* FUNCTION Fake : BOOL *) fuNcTion Freigabe : bOoL",
    "  vAr_iNpUt Start : BOOL; Sperre : BOOL; eNd_VaR",
    "  VAR Temp : BOOL; END_VAR",
    "  Temp := Start AND NOT Sperre; Freigabe := Temp;",
    "eNd_FuNcTiOn",
    "FUNCTION_BLOCK MerkerFB",
    "  VAR_INPUT Setzen : BOOL; Loeschen : BOOL; END_VAR",
    "  VAR_OUTPUT Aktiv : BOOL; END_VAR",
    "  VAR Gemerkt : BOOL; END_VAR",
    "  Gemerkt := freigabe (* call *) (Start := (Gemerkt OR Setzen), Sperre := Loeschen);",
    "  Aktiv := Gemerkt;",
    "END_FUNCTION_BLOCK",
    "VAR RETAIN DB1 : STRUCT Aktiv : BOOL; END_STRUCT; END_VAR",
    "VAR A : merkerfb; T1 : TON; END_VAR",
    "a(Setzen := Freigabe(Sperre := S5.I1, Start := S5.I0), Loeschen := FALSE);",
    "T1(IN := A.aktiv, PT := T#1s);",
    "S5.Q0 := A.Aktiv AND DB1.Aktiv AND TON AND MerkerFB;",
  ].join("\n");
  const { highlight } = fixture(program);
  assert.equal(highlight.textContent, program);
  const spans = highlighted(highlight);
  assert.deepEqual(spans.filter(([kind]) => kind === "st-keyword").map(([, text]) => text), [
    "fuNcTion", "Freigabe", "bOoL", "vAr_iNpUt", "BOOL", "BOOL", "eNd_VaR",
    "VAR", "BOOL", "END_VAR", "eNd_FuNcTiOn", "FUNCTION_BLOCK", "MerkerFB",
    "VAR_INPUT", "BOOL", "BOOL", "END_VAR", "VAR_OUTPUT", "Aktiv", "BOOL", "END_VAR",
    "VAR", "BOOL", "END_VAR", "freigabe", "Start", "Sperre", "END_FUNCTION_BLOCK",
    "VAR", "RETAIN", "STRUCT", "BOOL", "END_STRUCT", "END_VAR",
    "VAR", "merkerfb", "TON", "END_VAR", "a", "Setzen", "Freigabe", "Sperre", "Start", "Loeschen", "FALSE",
    "T1", "IN", "aktiv", "PT", "Aktiv",
  ]);
  assert.deepEqual(spans.filter(([kind]) => kind === "st-address").map(([, text]) => text),
    ["S5.I1", "S5.I0", "S5.Q0"]);
  for (const name of ["Gemerkt", "Temp", "Freigabe", "Start", "Sperre", "MerkerFB", "TON", "Aktiv"]) {
    assert.ok(spans.some(([kind, text]) => kind === "st-symbol" && text === name), name);
  }
  assert.ok(spans.some(([kind, text]) => kind === "st-number" && text === "T#1s"));
});

test("custom FB type references must be ASCII symbol tokens before case folding", () => {
  const program = "FUNCTION_BLOCK SS VAR_OUTPUT Q : BOOL; END_VAR Q := TRUE; END_FUNCTION_BLOCK\n" +
    "VAR Falsch : ß; Gueltig : sS; END_VAR\n" +
    "Falsch(); Gueltig(); S5.Q0 := Falsch.Q AND Gueltig.Q;";
  const { highlight } = fixture(program);
  assert.equal(highlight.textContent, program);
  const spans = highlighted(highlight);
  assert.deepEqual(spans.filter(([, text]) => ["SS", "ß", "sS", "Falsch", "Gueltig", "Q"].includes(text)), [
    ["st-keyword", "SS"], ["st-keyword", "Q"], ["st-symbol", "Q"],
    ["st-symbol", "Falsch"], ["st-symbol", "Gueltig"], ["st-keyword", "sS"],
    ["st-symbol", "Falsch"], ["st-keyword", "Gueltig"],
    ["st-symbol", "Falsch"], ["st-symbol", "Q"], ["st-symbol", "Gueltig"], ["st-keyword", "Q"],
  ]);
});

test("qualified scale types, pins, word addresses and outputs are colored in context", () => {
  const program = [
    "VAR Messung : sTd (* Typ *) . scale_u16; END_VAR",
    "messung(oUt_Max := 10000, RAW_MAX := 5000, in := s05 (* Wort *) . iw, RAW_MIN := 1000, OUT_MIN := 0);",
    "s6.qw := Messung.vAlUe; S9.Q0 := NOT Messung.vaLid;",
  ].join("\n");
  const { highlight } = fixture(program);
  assert.equal(highlight.textContent, program);
  const spans = highlighted(highlight);
  assert.deepEqual(spans.filter(([kind]) => kind === "st-keyword").map(([, text]) => text), [
    "VAR", "sTd", "scale_u16", "END_VAR", "messung", "oUt_Max", "RAW_MAX", "in", "RAW_MIN", "OUT_MIN",
    "vAlUe", "vaLid",
  ]);
  assert.deepEqual(spans.filter(([kind]) => kind === "st-address").map(([, text]) => text),
    ["s05", ".", "iw", "s6.qw", "S9.Q0"]);
  assert.deepEqual(spans.filter(([kind]) => kind === "st-number").map(([, text]) => text),
    ["10000", "5000", "1000", "0"]);
  assert.deepEqual(spans.filter(([kind]) => kind === "st-comment").map(([, text]) => text),
    ["(* Typ *)", "(* Wort *)"]);
});

test("a scale instance coexists with a custom SCALE_U16 and ordinary identifiers", () => {
  const program = [
    "FUNCTION_BLOCK SCALE_U16",
    "  VAR_INPUT RAW_MIN : BOOL; END_VAR VAR_OUTPUT VALUE : BOOL; END_VAR",
    "  VALUE := RAW_MIN;",
    "END_FUNCTION_BLOCK",
    "VAR STD : SCALE_U16; Messung : STD.SCALE_U16; VALID : BOOL;",
    "  DB : STRUCT IW : BOOL; QW : BOOL; END_STRUCT; END_VAR",
    "STD(RAW_MIN := DB.IW);",
    "Messung(IN := S5.IW, RAW_MIN := 1000, RAW_MAX := 5000, OUT_MIN := 0, OUT_MAX := 10000);",
    "VALID := Messung.VALID AND STD.VALUE; S6.QW := Messung.VALUE; S9.Q0 := VALID AND DB.QW;",
  ].join("\n");
  const { highlight } = fixture(program);
  assert.equal(highlight.textContent, program);
  const spans = highlighted(highlight);
  assert.deepEqual(spans.filter(([, text]) => ["STD", "SCALE_U16", "VALUE", "VALID", "IW", "QW"].includes(text)), [
    ["st-keyword", "SCALE_U16"], ["st-keyword", "VALUE"], ["st-symbol", "VALUE"],
    ["st-symbol", "STD"], ["st-keyword", "SCALE_U16"], ["st-keyword", "STD"], ["st-keyword", "SCALE_U16"],
    ["st-symbol", "VALID"], ["st-symbol", "IW"], ["st-symbol", "QW"], ["st-keyword", "STD"], ["st-symbol", "IW"],
    ["st-symbol", "VALID"], ["st-keyword", "VALID"], ["st-symbol", "STD"], ["st-keyword", "VALUE"],
    ["st-keyword", "VALUE"], ["st-symbol", "VALID"], ["st-symbol", "QW"],
  ]);
  assert.deepEqual(spans.filter(([kind]) => kind === "st-address").map(([, text]) => text),
    ["S5.IW", "S6.QW", "S9.Q0"]);
  const legacy = fixture("VALUE := STD OR SCALE_U16 AND VALID; S5.Q0 := VALUE;");
  assert.deepEqual(highlighted(legacy.highlight).filter(([kind]) => kind === "st-symbol").map(([, text]) => text),
    ["VALUE", "STD", "SCALE_U16", "VALID", "VALUE"]);
});

test("scale syntax stays out of retained and POU declarations and does not reserve unrelated names", () => {
  const program = [
    "FUNCTION F : BOOL VAR Local : STD.SCALE_U16; END_VAR",
    "  S4.QW := Local.VALUE; F := Local.VALID; END_FUNCTION",
    "VAR RETAIN Sticky : STD.SCALE_U16; END_VAR",
    "VAR A : STD.SCALE_U16; Wrong : ſTD.SCALE_U16; END_VAR",
    "Local(IN := S4.IW); Sticky(IN := S5.IW); Wrong(IN := S6.IW);",
    "A(OTHER := S7.IW, IN := S8.IW); S9.Q0 := A.VALID AND A.RAW AND Sticky.VALID;",
  ].join("\n");
  const { highlight } = fixture(program);
  assert.equal(highlight.textContent, program);
  const spans = highlighted(highlight);
  assert.deepEqual(spans.filter(([kind]) => kind === "st-keyword").map(([, text]) => text), [
    "FUNCTION", "F", "BOOL", "VAR", "END_VAR", "END_FUNCTION", "VAR", "RETAIN", "END_VAR",
    "VAR", "STD", "SCALE_U16", "END_VAR", "A", "IN", "VALID",
  ]);
  assert.deepEqual(spans.filter(([kind]) => kind === "st-address").map(([, text]) => text), ["S8.IW", "S9.Q0"]);
  assert.ok(spans.some(([kind, text]) => kind === "st-symbol" && text === "RAW"));
});

test("qualified PID pins and outputs are colored alongside the scaler", () => {
  const program = [
    "VAR",
    "  Messung : STD.SCALE_U16;",
    "  Regler : sTd (* Typ *) . pid_u16;",
    "END_VAR",
    "Messung(IN := S5.IW, RAW_MIN := 0, RAW_MAX := 10000, OUT_MIN := 0, OUT_MAX := 10000);",
    "regler(MAX := 10000, en := (S9.I0), PV := Messung.VALUE, SP := 5000,",
    "  KP := 1000, KI := 500, KD := 10, ts := T#100ms);",
    "S6.QW := Regler.oUt;",
    "S9.Q0 := Regler.VALID; S9.Q1 := Regler.LIMIT; S9.Q2 := Regler.FAULT;",
  ].join("\n");
  const { highlight } = fixture(program);
  assert.equal(highlight.textContent, program);
  const spans = highlighted(highlight);
  assert.deepEqual(spans.filter(([kind]) => kind === "st-keyword").map(([, text]) => text), [
    "VAR", "STD", "SCALE_U16", "sTd", "pid_u16", "END_VAR",
    "Messung", "IN", "RAW_MIN", "RAW_MAX", "OUT_MIN", "OUT_MAX",
    "regler", "MAX", "en", "PV", "VALUE", "SP", "KP", "KI", "KD", "ts",
    "oUt", "VALID", "LIMIT", "FAULT",
  ]);
  assert.deepEqual(spans.filter(([kind]) => kind === "st-address").map(([, text]) => text),
    ["S5.IW", "S9.I0", "S6.QW", "S9.Q0", "S9.Q1", "S9.Q2"]);
  assert.ok(spans.some(([kind, text]) => kind === "st-number" && text === "T#100ms"));
});

test("custom PID_U16 POU keeps its own inputs and outputs beside STD.PID_U16", () => {
  const program = [
    "FUNCTION_BLOCK PID_U16",
    "  VAR_INPUT Start : BOOL; END_VAR VAR_OUTPUT Ready : BOOL; END_VAR",
    "  Ready := Start; END_FUNCTION_BLOCK",
    "VAR STD : PID_U16; Regler : STD.PID_U16; OUT : BOOL; END_VAR",
    "STD(Start := OUT); Regler(EN := STD.Ready);",
    "OUT := STD.Ready AND Regler.VALID;",
  ].join("\n");
  const { highlight } = fixture(program);
  assert.equal(highlight.textContent, program);
  const spans = highlighted(highlight);
  assert.deepEqual(spans.filter(([kind]) => kind === "st-keyword").map(([, text]) => text), [
    "FUNCTION_BLOCK", "PID_U16", "VAR_INPUT", "BOOL", "END_VAR", "VAR_OUTPUT", "Ready", "BOOL", "END_VAR",
    "END_FUNCTION_BLOCK", "VAR", "PID_U16", "STD", "PID_U16", "BOOL", "END_VAR",
    "STD", "Start", "Regler", "EN", "Ready", "Ready", "VALID",
  ]);
  assert.deepEqual(spans.filter(([, text]) => text === "OUT").map(([kind]) => kind),
    ["st-symbol", "st-symbol", "st-symbol"]);
});

test("PID syntax requires a qualified main VAR type and excludes monitor-only fields", () => {
  const program = [
    "FUNCTION F : BOOL VAR_INPUT Local : STD.PID_U16; END_VAR F := Local.VALID; END_FUNCTION",
    "VAR RETAIN Sticky : STD.PID_U16; END_VAR",
    "VAR PID_U16 : STRUCT OUT : BOOL; VALID : BOOL; END_STRUCT;",
    "  A : STD.PID_U16; Bare : PID_U16; Wrong : ſTD.PID_U16; END_VAR",
    "Local(EN := TRUE); Sticky(EN := TRUE); Bare(EN := TRUE); Wrong(EN := TRUE);",
    "A(IN := S5.IW, EN := PID_U16.VALID);",
    "S9.Q0 := PID_U16.OUT AND Sticky.VALID AND A.VALID;",
    "S9.Q1 := A.ERROR AND A.ARMED AND A.INTEGRAL;",
  ].join("\n");
  const { highlight } = fixture(program);
  assert.equal(highlight.textContent, program);
  const spans = highlighted(highlight);
  assert.deepEqual(spans.filter(([kind]) => kind === "st-keyword").map(([, text]) => text), [
    "FUNCTION", "F", "BOOL", "VAR_INPUT", "END_VAR", "END_FUNCTION", "VAR", "RETAIN", "END_VAR",
    "VAR", "STRUCT", "BOOL", "BOOL", "END_STRUCT", "STD", "PID_U16", "END_VAR",
    "TRUE", "TRUE", "TRUE", "TRUE", "A", "EN", "VALID",
  ]);
  assert.deepEqual(spans.filter(([kind]) => kind === "st-address").map(([, text]) => text), ["S9.Q0", "S9.Q1"]);
  for (const field of ["IN", "OUT", "ERROR", "ARMED", "INTEGRAL"]) {
    assert.ok(spans.some(([kind, text]) => kind === "st-symbol" && text === field), field);
  }
  const legacy = fixture("OUT := STD OR PID_U16 AND VALID; S9.Q0 := OUT;");
  assert.deepEqual(highlighted(legacy.highlight).filter(([kind]) => kind === "st-symbol").map(([, text]) => text),
    ["OUT", "STD", "PID_U16", "VALID", "OUT"]);
});

test("scanner skips Python re whitespace but keeps FEFF significant", () => {
  for (const space of ["\u0085", "\u001c", "\u001d", "\u001e", "\u001f"]) {
    const program = `${space}VAR${space}T1 :${space}TON; END_VAR T1(IN := S5${space}.${space}I0, PT := T#1s);`;
    const { highlight } = fixture(program);
    assert.equal(highlight.textContent, program);
    const spans = highlighted(highlight);
    assert.deepEqual(spans.filter(([kind]) => kind === "st-keyword").map(([, text]) => text),
      ["VAR", "TON", "END_VAR", "T1", "IN", "PT"]);
    assert.deepEqual(spans.filter(([kind]) => kind === "st-address").map(([, text]) => text), ["S5", ".", "I0"]);
  }
  const program = "\ufeffVAR T1 : TON; END_VAR T1(IN := S5\ufeff.I0, PT := T#1s);";
  const { highlight } = fixture(program);
  assert.equal(highlight.textContent, program);
  const spans = highlighted(highlight);
  assert.ok(spans.some(([kind, text]) => kind === "st-symbol" && text === "VAR"));
  assert.ok(!spans.some(([kind]) => kind === "st-keyword" || kind === "st-address"));
});

test("optional semicolons after definitions preserve following declarations and calls", () => {
  const program = [
    "FUNCTION Konstante : BOOL Konstante := TRUE; END_FUNCTION (* Trenner *);",
    "FUNCTION_BLOCK Merker VAR_OUTPUT Q : BOOL; END_VAR Q := Konstante(); END_FUNCTION_BLOCK;",
    "VAR RETAIN Zustand : BOOL; END_VAR",
    "VAR Instanz : Merker; END_VAR",
    "Instanz(); S5.Q0 := Instanz.Q;",
  ].join("\n");
  const { highlight } = fixture(program);
  assert.equal(highlight.textContent, program);
  assert.deepEqual(highlighted(highlight).filter(([kind]) => kind === "st-keyword").map(([, text]) => text), [
    "FUNCTION", "Konstante", "BOOL", "TRUE", "END_FUNCTION",
    "FUNCTION_BLOCK", "Merker", "VAR_OUTPUT", "Q", "BOOL", "END_VAR", "Konstante", "END_FUNCTION_BLOCK",
    "VAR", "RETAIN", "BOOL", "END_VAR", "VAR", "Merker", "END_VAR", "Instanz", "Q",
  ]);
});

test("function calls work without main VAR; aliases and unknown call names stay symbols", () => {
  const program = "FUNCTION Negiere : BOOL VAR_INPUT Wert : BOOL; END_VAR Negiere := NOT Wert; END_FUNCTION\n" +
    "S5.Q0 := Negiere(Wert := Negiere(Wert := VAR_OUTPUT)) AND FUNCTION_BLOCK; Unknown(Wert := TRUE);";
  const { highlight } = fixture(program);
  assert.equal(highlight.textContent, program);
  const spans = highlighted(highlight);
  assert.deepEqual(spans.filter(([kind]) => kind === "st-keyword").map(([, text]) => text), [
    "FUNCTION", "Negiere", "BOOL", "VAR_INPUT", "BOOL", "END_VAR", "END_FUNCTION",
    "Negiere", "Wert", "Negiere", "Wert", "TRUE",
  ]);
  assert.deepEqual(spans.filter(([kind]) => kind === "st-symbol").map(([, text]) => text), [
    "Wert", "Negiere", "Wert", "VAR_OUTPUT", "FUNCTION_BLOCK", "Unknown", "Wert",
  ]);
  for (const name of ["FUNCTION", "FUNCTION_BLOCK", "VAR"]) {
    const legacy = fixture(`${name} := VAR_INPUT AND END_FUNCTION;`);
    assert.deepEqual(highlighted(legacy.highlight).filter(([kind]) => kind === "st-symbol")
      .map(([, text]) => text), [name, "VAR_INPUT", "END_FUNCTION"]);
  }
});

test("an unfinished custom definition keeps its completed header and calls highlighted", () => {
  const program = "FUNCTION Echo : BOOL VAR_INPUT Pin : BOOL; END_VAR Echo := Pin; END_FUNCTION\n" +
    "FUNCTION_BLOCK InArbeit\nVAR_OUTPUT Q : BOOL; END_VAR\nQ := Echo(Pin := (* noch offen";
  const { highlight } = fixture(program);
  assert.equal(highlight.textContent, program);
  assert.deepEqual(highlighted(highlight).slice(-7), [
    ["st-symbol", "Q"], ["st-operator", ":="], ["st-keyword", "Echo"], ["st-operator", "("],
    ["st-keyword", "Pin"], ["st-operator", ":="], ["st-comment", "(* noch offen"],
  ]);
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
