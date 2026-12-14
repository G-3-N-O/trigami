"use strict";
/* A tiny stand-in for the DOM, enough for markdown.js: elements keep their tag, attributes and
   children, text nodes keep their text. Nothing here ever parses markup, which is the point:
   a test can walk the tree and see exactly which elements and attributes the renderer made. */

class FakeNode {
  constructor(tag) {
    this.tagName = tag; this.attrs = {}; this.children = []; this.className = ""; this._text = null; this.listeners = {};
  }
  get textContent() { return this._text !== null ? this._text : this.children.map((c) => c.textContent).join(""); }
  set textContent(v) { this._text = String(v); this.children = []; }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  removeAttribute(k) { delete this.attrs[k]; }
  getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
  appendChild(c) {
    this._text = null;
    if (c instanceof FakeFragment) { c.children.forEach((k) => this.children.push(k)); c.children = []; } else this.children.push(c);
    return c;
  }
  get firstChild() { return this.children.length ? this.children[0] : null; }
  insertBefore(c, ref) {
    if (!ref) return this.appendChild(c);
    const index = this.children.indexOf(ref);
    if (index < 0) throw Error("Reference node is not a child");
    this._text = null;
    this.children.splice(index, 0, c);
    return c;
  }
  removeChild(c) { const i = this.children.indexOf(c); if (i >= 0) this.children.splice(i, 1); return c; }
  addEventListener(ev, fn) { (this.listeners[ev] = this.listeners[ev] || []).push(fn); }
  /* test helper: run the handlers registered for an event */
  fire(ev, e) { const o = Object.assign({ preventDefault() { this.prevented = true; }, stopPropagation() {} }, e || {}); (this.listeners[ev] || []).forEach((f) => f(o)); return o; }
  focus() { this.focused = true; this.fire("focus"); }
  blur() { this.focused = false; this.fire("blur"); }
  select() {}
  set href(v) { this.attrs.href = String(v); } get href() { return this.attrs.href; }
  set target(v) { this.attrs.target = String(v); }
  set rel(v) { this.attrs.rel = String(v); }
  set title(v) { this.attrs.title = String(v); }
  set type(v) { this.attrs.type = String(v); }
}
class FakeText { constructor(t) { this.textContent = String(t); this.isText = true; } }
class FakeFragment extends FakeNode { constructor() { super("#fragment"); } }

const fakeDoc = {
  createElement: (t) => new FakeNode(String(t).toLowerCase()),
  createTextNode: (t) => new FakeText(t),
  createDocumentFragment: () => new FakeFragment(),
};

function walk(node, fn, parent) {
  fn(node, parent);
  (node.children || []).forEach((c) => walk(c, fn, node));
}
function toText(node) { return node.textContent; }

module.exports = { fakeDoc, walk, toText, FakeNode, FakeText };
