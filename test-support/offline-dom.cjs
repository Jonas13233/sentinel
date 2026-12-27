"use strict";

const assert = require("node:assert/strict");

// Natives Laden, CSS und Browser-Navigation werden nicht ausgeführt.
class Element extends EventTarget {
  #nodes = [];
  #value;
  attributes = new Map();
  dataset = {};
  parentNode = null;
  hidden = false;
  disabled = false;
  open = false;

  constructor(tag, document) {
    super();
    this.tagName = tag.toUpperCase();
    this.ownerDocument = document;
  }
  get children() { return this.#nodes.filter((node) => typeof node !== "string"); }
  get textContent() { return this.#nodes.map((node) => typeof node === "string" ? node : node.textContent).join(""); }
  set textContent(value) { this.replaceChildren(String(value)); }
  set innerHTML(_) { this.ownerDocument.forbid("innerHTML")(); }
  set outerHTML(_) { this.ownerDocument.forbid("outerHTML")(); }
  insertAdjacentHTML() { this.ownerDocument.forbid("insertAdjacentHTML")(); }
  // Einfache Einzelauswahl: implizit die erste aktive Option, per .value auch eine deaktivierte.
  get selectedOptions() {
    if (this.tagName !== "SELECT") return undefined;
    const options = this.children.filter((node) => node.tagName === "OPTION");
    const selected = this.#value === undefined ? options.find((option) => !option.disabled)
      : options.find((option) => option.value === this.#value);
    return selected ? [selected] : [];
  }
  get value() { return this.tagName === "SELECT" ? this.selectedOptions[0]?.value ?? "" : this.#value ?? ""; }
  set value(raw) {
    const value = String(raw);
    this.#value = this.tagName !== "SELECT" || this.children.some((option) => option.value === value) ? value : null;
    if (this.type === "file" && value === "") this.files = [];
  }
  append(...nodes) {
    for (const node of nodes) {
      if (typeof node !== "string") {
        node.remove();
        node.parentNode = this;
      }
      this.#nodes.push(node);
    }
  }
  replaceChildren(...nodes) {
    for (const child of this.children) child.parentNode = null;
    this.#nodes = [];
    if (this.tagName === "SELECT") this.#value = undefined;
    this.append(...nodes);
  }
  remove() {
    if (!this.parentNode) return;
    const nodes = this.parentNode.#nodes;
    nodes.splice(nodes.indexOf(this), 1);
    this.parentNode = null;
  }
  contains(node) {
    for (let current = node; current != null; current = current.parentNode) {
      if (current === this) return true;
    }
    return false;
  }
  get nextElementSibling() { return this.sibling(1); }
  get previousElementSibling() { return this.sibling(-1); }
  sibling(offset) {
    const siblings = this.parentNode?.children ?? [];
    return siblings[siblings.indexOf(this) + offset] ?? null;
  }
  querySelectorAll(selector) {
    assert.match(selector, /^[.#]?[\w-]+$/, "Nicht unterstützter Testselektor");
    const matches = (node) => selector === `#${node.id}` || selector === node.tagName.toLowerCase()
      || (selector[0] === "." && node.className?.split(/\s+/).includes(selector.slice(1)));
    return this.children.flatMap((node) => [...(matches(node) ? [node] : []), ...node.querySelectorAll(selector)]);
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0] ?? null; }
  setAttribute(name, value) { this.attributes.set(name, String(value)); }
  getAttribute(name) { return this.attributes.get(name) ?? null; }
  focus() { if (!this.disabled) this.ownerDocument.activeElement = this; }
  click() {
    if (this.disabled) return;
    const event = new Event("click", { cancelable: true });
    if (!this.dispatchEvent(event)) return;
    if (this.tagName === "A") this.ownerDocument.follow(this);
    if (this.tagName === "SUMMARY" && this.parentNode?.tagName === "DETAILS") {
      this.parentNode.open = !this.parentNode.open;
      this.parentNode.dispatchEvent(new Event("toggle"));
    }
  }
}

// Kleiner Parser für das statische, explizit geschlossene Markup dieser Seite;
// insbesondere keine hartcodierten IDs, Tags, Initialzustände oder Elternknoten.
function htmlDocument(html, forbid, follow) {
  const document = { forbid, follow, createElement: (tag) => new Element(tag, document) };
  const root = document.createElement("document");
  document.getElementById = (id) => root.querySelector(`#${id}`);
  const voidTags = new Set(["area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"]);
  const stack = [root];
  const tokens = html.match(/<!--[^]*?-->|<!doctype[^>]*>|<\/?[a-z][\w-]*(?:[^"'<>]|"[^"]*"|'[^']*')*>|[^<]+/gi);
  assert.equal(tokens.join(""), html, "Statisches HTML wurde nicht vollständig gelesen");
  for (const token of tokens) {
    if (token.startsWith("<!")) continue;
    const parent = stack.at(-1);
    if (!token.startsWith("<")) { parent.append(token.replaceAll("&nbsp;", "\u00a0")); continue; }
    const [, closing, tag, raw] = /^<(\/?)([\w-]+)([^]*)>$/.exec(token);
    if (closing) {
      assert.equal(stack.pop().tagName, tag.toUpperCase(), `Schließendes Tag ${token}`);
      continue;
    }
    const node = document.createElement(tag);
    for (const [, name, quoted, single, bare] of raw.matchAll(/([^\s=/>]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+)))?/g)) {
      const value = quoted ?? single ?? bare ?? "";
      node.setAttribute(name, value);
      if (["id", "type", "accept", "href", "value"].includes(name)) node[name] = value;
      if (name === "class") node.className = value;
      if (["hidden", "disabled", "open"].includes(name)) node[name] = true;
    }
    parent.append(node);
    if (!voidTags.has(tag) && !raw.endsWith("/")) stack.push(node);
  }
  assert.deepEqual(stack, [root]);
  return { document, root };
}

module.exports = { htmlDocument };
