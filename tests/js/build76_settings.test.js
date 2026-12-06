"use strict";
/* Build 76 (items 170 and 173): the Settings page pass. Source-level checks (one button size, one field look, one on/off control, Copy on the
   values a person carries elsewhere, no copy button on the token) and the Microsoft 365 sign-in split into address and code.
   Run by: node --test tests/js/build76_settings.test.js */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { fakeDoc, walk } = require("./fake_dom.js");

const STATIC = path.join(__dirname, "..", "..", "trigami", "ui", "static");
const read = (n) => fs.readFileSync(path.join(STATIC, n), "utf8");
const CSS = read("app.css");
const BLOCK = CSS.slice(CSS.indexOf("Build 76 (items 170 and 173)"));

test("the Settings block gives every button one size, with primary and secondary as the only difference", () => {
  assert.ok(BLOCK.length > 500, "the build 76 block exists");
  const rule = /#screen-settings \.btn:not\(\.icon\):not\(\.small\) \{([^}]*)\}/   /* build 83: a .small button is the one shared small size (--ctl-h-sm), set in the site-wide .btn.small rule */.exec(BLOCK);
  assert.ok(rule, "one rule sizes every .btn on the page");
  assert.match(rule[1], /min-height: var\(--ctl-h\)/);   /* build 83: 40 px (44 px on touch) comes from the shared token */
  assert.match(rule[1], /padding: 0 16px/);
  assert.match(rule[1], /font-size: \.875rem/);
  /* no second size inside the block: a .small, .large or pill variant would bring the random sizes back */
  assert.doesNotMatch(BLOCK, /#screen-settings \.btn\.(small|large|pill)[^{]*\{[^}]*(min-height|padding)/);
});

test("fields: a field with no type attribute gets the standard look, and the shelf has no bare input", () => {
  /* review fix: the untyped-field rule is scoped to Settings only, never added to the site-wide field rule */
  assert.doesNotMatch(CSS, /(^|[\s,}])input:not\(\[type\]\), input\[type="text"\]/);
  assert.match(BLOCK, /#screen-settings input:not\(\[type\]\)/);
  const shelf = read("shelf.js");
  assert.doesNotMatch(shelf, /el\(doc, "input"\)\s*,\s*dev/);
  assert.match(shelf, /textBox\(doc,/);
  assert.match(shelf, /labeled\(doc, "Path of the file"/);
  assert.match(shelf, /labeled\(doc, "Device or software \(optional\)"/);
  assert.match(shelf, /labeled\(doc, "Version \(optional\)"/);
  assert.doesNotMatch(shelf, /placeholder = "Device or software \(optional\)"/, "the long label is no longer the placeholder, so it cannot be cut off");
});

test("on/off: a checkbox on Settings is drawn as the same switch, and the known raw checkboxes sit in a label with a gap", () => {
  assert.match(BLOCK, /#screen-settings input\[type="checkbox"\]:not\(\.switch input\) \{[^}]*appearance: none/);
  assert.match(BLOCK, /#screen-settings input\[type="checkbox"\]:not\(\.switch input\):checked/);
  assert.match(BLOCK, /\.switch-line \{[^}]*gap: var\(--s3\)/);
  assert.match(read("shelf.js"), /el\(doc, "label", "switch-line"\)/);
  assert.match(read("desktop.js"), /cls: "switch-line" \}, ack/);
  assert.match(read("graph.js"), /switchLine\(sp, /);
  assert.match(read("graph.js"), /switchLine\(fw, /);
  assert.match(read("graph.js"), /switchLine\(ack, /);
});

test("spacing: sub-headings and button rows get space, and the Save row sits above the collapsed prices section", () => {
  assert.match(BLOCK, /#screen-settings h3, #screen-settings h4, #screen-settings \.sub-h \{ margin: var\(--s5\) 0 var\(--s2\)/);
  assert.match(BLOCK, /\.row:has\(> \.btn\)[^{]*\{ margin: var\(--s3\) 0; \}/);
  assert.match(read("adminhelper.js"), /C\.h\("h4", \{ cls: "sub-h", text: LABEL \}\)/);
  const app = read("app.js");
  assert.match(app, /outerBox\.insertBefore\(h\("div", \{ cls: "row save-row" \}, save,[^\n]*foldTune\)/);
});

test("type: Settings text is one step smaller on a 1.5 line, and codes and values use the monospace face", () => {
  assert.match(BLOCK, /#screen-settings \{ font-size: \.875rem; line-height: 1\.5; \}/);
  assert.match(BLOCK, /\.copy-value\.mono \{ font-family: var\(--mono\); \}/);
  assert.match(BLOCK, /user-select: all/);
});

test("copy.js loads before the other scripts, and the page lists it", () => {
  const html = read("index.html");
  assert.ok(html.indexOf('/copy.js') > 0 && html.indexOf('/copy.js') < html.indexOf('/help.js'));
  assert.ok(html.indexOf('/copy.js') < html.indexOf('/app.js'));
});

test("the sign-in address, the sign-in code, topic, link and pairing values each have a Copy button", () => {
  assert.match(read("graph.js"), /valueRow\(h, uri, \{ label: "Address"/);
  assert.match(read("graph.js"), /valueRow\(h, String\(f\.user_code/);
  assert.match(read("notifyui.js"), /copyValue\("Topic name:", nt\.topic, "Copy topic name"/);
  assert.match(read("notifyui.js"), /copyValue\("Web address, if the code does not work:"/);
  const app = read("app.js");
  assert.match(app, /valueRow\(h, String\(v\.pairing\.link\)/);
  assert.match(app, /valueRow\(h, String\(pr\.address\)/);
  assert.match(app, /valueRow\(h, String\(pr\.code\)/);
});

test("the auth token never gets a copy button or a copy call", () => {
  ["app.js", "graph.js", "notifyui.js", "desktop.js", "shelf.js", "adminhelper.js", "copy.js"].forEach((name) => {
    read(name).split("\n").forEach((line, i) => {
      if (!/TrigamiCopy|valueRow|copyButton|copyToClipboard|copyText|copyValue/.test(line)) return;
      assert.doesNotMatch(line, /auth[_ -]?token|X-Trigami-Token|session[_ -]?token|\btoken\b/i, name + ":" + (i + 1) + " mixes copy with a token");
    });
  });
});

test("Microsoft 365 sign-in: the address and the code are two pieces, the address is a link, each has Copy", async () => {
  const G = require(path.join(STATIC, "graph.js"));
  function h(tag, opts) {
    const el = fakeDoc.createElement(tag);
    opts = opts || {};
    if (opts.cls) el.className = opts.cls;
    if (opts.text != null) el.textContent = opts.text;
    Object.keys(opts.attrs || {}).forEach((k) => el.setAttribute(k, opts.attrs[k]));
    ["href", "target", "rel", "type", "value"].forEach((k) => { if (opts[k] != null) { if (k === "value") el.value = opts[k]; else el[k] = opts[k]; } });
    if (opts.on) Object.keys(opts.on).forEach((k) => el.addEventListener(k, opts.on[k]));
    for (let i = 2; i < arguments.length; i++) if (arguments[i]) el.appendChild(arguments[i]);
    return el;
  }
  const status = { secure_store: true, connected: false, settings: {}, flow: { state: "waiting", verification_uri: "https://microsoft.com/devicelogin", user_code: "ABCD1234" } };
  const realSet = global.setTimeout;
  global.setTimeout = () => 0;   /* the page re-polls every 3 seconds while waiting: not in a test */
  try {
    const body = fakeDoc.createElement("div");
    G.render(body, { h, api: () => Promise.resolve(status), toast() {} });
    await new Promise((r) => realSet(r, 0));
    const nodes = []; walk(body, (n) => nodes.push(n));
    const a = nodes.find((n) => n.tagName === "a");
    assert.ok(a, "the address is a link");
    assert.equal(a.attrs.href, "https://microsoft.com/devicelogin");
    assert.equal(a.attrs.target, "_blank");
    assert.equal(a.attrs.rel, "noopener noreferrer");
    const values = nodes.filter((n) => /copy-value/.test(n.className || "")).map((n) => n.textContent);
    assert.deepEqual(values, ["https://microsoft.com/devicelogin", "ABCD1234"]);
    assert.equal(nodes.filter((n) => n.tagName === "button" && /copy-btn/.test(n.className)).length, 2);
    assert.doesNotMatch(body.textContent, /enter this code: /, "no longer one plain sentence");
  } finally { global.setTimeout = realSet; }
});

test("no raw browser input is left in the Settings scripts: every input has a styled type, and a file input is hidden behind a button", () => {
  const STYLED = new Set(["text", "password", "number", "url", "email", "search", "checkbox", "radio", "range"]);
  /* every script that adds a Settings section, plus the scripts app.js hands its helpers to */
  const files = fs.readdirSync(STATIC).filter((n) => n.endsWith(".js")).filter((n) => {
    const src = read(n);
    return n === "app.js" || /settingsSections\.push/.test(src) || ["adminhelper.js", "usage.js", "notifyui.js"].includes(n);
  });
  assert.ok(files.includes("shelf.js") && files.includes("graph.js") && files.includes("catalog.js") && files.includes("app.js"));
  let seen = 0;
  files.forEach((name) => {
    const lines = read(name).split("\n");
    lines.forEach((line, i) => {
      const where = name + ":" + (i + 1);
      const m = /\bh\("input", \{([^\n]*)/.exec(line);
      if (m) {
        seen++;
        const t = /\btype: "([a-z]+)"/.exec(m[1]);
        const computed = /\btype: (?:type \|\| "text"|secret \? "password" : "text")/.test(m[1]);   /* two inputs choose between text, number and password */
        assert.ok(t || computed, where + " an input with no type is drawn as a raw browser box");
        if (!t) return;
        if (t[1] === "file") assert.match(m[1], /hidden: true/, where + " a visible file input is a raw browser control: hide it and open it from a button");
        else assert.ok(STYLED.has(t[1]), where + " unstyled input type " + t[1]);
      }
      if (/\bel\(doc, "input"\)/.test(line)) {
        seen++;
        assert.match(lines.slice(i, i + 3).join("\n"), /\.type = "[a-z]+"/, where + " an input made with el() needs its type set");
      }
    });
  });
  assert.ok(seen > 40, "the scan really looked at the inputs (saw " + seen + ")");
});

test("a switch label carries its track, so the switch is drawn (the browser-on-another-computer switch had none)", () => {
  const app = read("app.js");
  assert.match(app, /h\("label", \{ cls: "switch" \}, other, h\("span", \{ cls: "track" \}\)/);
});
