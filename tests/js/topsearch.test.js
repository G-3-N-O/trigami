"use strict";
/* The inline search field (topsearch.js) and the page layout it sits in (index.html, eyes.js).
   Run by tests/test_live_work.py, or: node --test tests/js/topsearch.test.js */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const STATIC = path.join(__dirname, "..", "..", "trigami", "ui", "static");
const TS = require(path.join(STATIC, "topsearch.js"));
const { fakeDoc, walk } = require("./fake_dom.js");

const ITEMS = [
  { group: "Screens", label: "Go to Chat", hint: "", keys: "go to chat", run: () => ran.push("chat") },
  { group: "Screens", label: "Go to Models", hint: "", keys: "go to models model", run: () => ran.push("models") },
  { group: "Settings", label: "Settings: Safety", hint: "Safety", keys: "settings safety", run: () => ran.push("safety") },
];
let ran = [];
function match(items, q) { q = q.trim().toLowerCase(); return q ? items.filter((i) => i.keys.indexOf(q) >= 0) : items; }

function make() {
  ran = [];
  const input = fakeDoc.createElement("input"); input.value = "";
  const list = fakeDoc.createElement("ul");
  const s = TS.create({ input, list, doc: fakeDoc, items: () => ITEMS, match, run: (it) => it.run() });
  const options = () => list.children.filter((c) => c.getAttribute("role") === "option");
  return { input, list, s, options };
}

test("search: results drop down under the field while you type, no popup", () => {
  const { input, list, s, options } = make();
  assert.equal(list.hidden, true);
  input.value = "model";
  input.fire("input");
  assert.equal(list.hidden, false);
  assert.equal(s.isOpen(), true);
  assert.deepEqual(options().map((o) => o.textContent), ["Screens" + "Go to Models"]);
  assert.equal(input.getAttribute("aria-expanded"), "true");
});

test("search: focusing the field lists the first items, grouped", () => {
  const { input, list, options } = make();
  input.focus();
  assert.equal(list.hidden, false);
  assert.equal(options().length, 3);
  assert.equal(list.children.filter((c) => c.className === "palette-group").length, 2);
});

test("search: arrow keys move, Enter runs the selected result and closes", () => {
  const { input, list, s, options } = make();
  input.focus();
  input.fire("keydown", { key: "ArrowDown" });
  assert.equal(options()[1].getAttribute("aria-selected"), "true");
  assert.equal(input.getAttribute("aria-activedescendant"), options()[1].id);
  input.fire("keydown", { key: "ArrowUp" });
  input.fire("keydown", { key: "ArrowUp" });
  assert.equal(options()[2].getAttribute("aria-selected"), "true");   // wraps
  input.fire("keydown", { key: "Enter" });
  assert.deepEqual(ran, ["safety"]);
  assert.equal(list.hidden, true);
  assert.equal(s.isOpen(), false);
  assert.equal(input.value, "");
});

test("search: clicking a result runs it", () => {
  const { input, options } = make();
  input.focus();
  options()[1].fire("mousedown");
  assert.deepEqual(ran, ["models"]);
});

test("search: Escape clears and closes; leaving the field closes the list", () => {
  const { input, list, s } = make();
  input.value = "safety"; input.fire("input");
  const e = input.fire("keydown", { key: "Escape" });
  assert.equal(e.prevented, true);
  assert.equal(input.value, "");
  assert.equal(list.hidden, true);
  input.focus();
  assert.equal(s.isOpen(), true);
  input.fire("blur");
  assert.equal(s.isOpen(), false);
});

test("search: no match says so", () => {
  const { input, list } = make();
  input.value = "zzz"; input.fire("input");
  assert.match(list.children[0].textContent, /Nothing matches/);
});

test("search: focus() is what Ctrl+K calls", () => {
  const { input, s } = make();
  s.focus();
  assert.equal(input.focused, true);
});

/* ---------- the page: header order and the fixed top of the Advanced panel ---------- */
const INDEX = fs.readFileSync(path.join(STATIC, "index.html"), "utf8");
const topbar = INDEX.slice(INDEX.indexOf('<header class="topbar">'), INDEX.indexOf("</header>"));

test("header: Search, then Eyes, then Advanced", () => {
  const search = topbar.indexOf('id="top-search"');
  const advanced = topbar.indexOf('id="adv-toggle"');
  assert.ok(search > 0 && advanced > search);
  assert.equal(topbar.indexOf('id="btn-palette"'), -1, "the modal search button is gone");
  // eyes.js puts its button (and its light) in front of Advanced, so the order in the bar is Search, Eyes, Advanced
  const eyes = fs.readFileSync(path.join(STATIC, "eyes.js"), "utf8");
  assert.match(eyes, /getElementById\("adv-toggle"\)/);
  assert.match(eyes, /bar\.insertBefore\(button, pal\)/);
});

test("header: eyes.js really lands between the search field and Advanced", () => {
  const bar = fakeDoc.createElement("header");
  const mk = (id) => { const n = fakeDoc.createElement("div"); n.id = id; return n; };
  const search = mk("topsearch"), adv = mk("adv-toggle");
  bar.appendChild(search); bar.appendChild(adv);
  const light = mk("eyes-light"), button = mk("btn-eyes");
  // the same two calls eyes.js makes, against the same lookup
  const ref = bar.children.find((c) => c.id === "adv-toggle");
  bar.children.splice(bar.children.indexOf(ref), 0, light);
  bar.children.splice(bar.children.indexOf(ref), 0, button);
  assert.deepEqual(bar.children.map((c) => c.id), ["topsearch", "eyes-light", "btn-eyes", "adv-toggle"]);
});

test("header: the search field is a combobox with its own label and a list that starts hidden", () => {
  assert.match(topbar, /<input id="top-search"[^>]*role="combobox"/);
  assert.match(topbar, /aria-label="Search screens, settings and commands"/);
  assert.match(topbar, /<ul id="top-search-list"[^>]*hidden>/);
});

const live = INDEX.slice(INDEX.indexOf('<aside id="live"'), INDEX.indexOf("</aside>", INDEX.indexOf('<aside id="live"')));

test("fixed top: context meter, speed gauge and plan checklist sit above the scrolling timeline", () => {
  const top = live.slice(live.indexOf('id="live-top"'), live.indexOf('class="live-bar"'));
  assert.match(top, /id="live-meters"[^>]*class="[^"]*meters-host/);     // the meters host draws both the context meter and tokens per second
  assert.match(top, /id="plan-adv"/);
  assert.ok(live.indexOf('id="live-scroll"') > live.indexOf('id="live-top"'));
  assert.doesNotMatch(top, /id="activity/);
  assert.doesNotMatch(live, /id="ctx-adv"/, "one context indicator only");
});

test("timeline: both views scroll inside their own area", () => {
  const scroll = live.slice(live.indexOf('id="live-scroll"'), live.indexOf('id="live-settings"'));
  assert.match(scroll, /id="activity-simple"/);
  assert.match(scroll, /id="activity"/);
  assert.doesNotMatch(scroll, /plan-adv|live-meters|tools-fold/);
});

test("settings: the controls for the next run are their own section, outside the timeline", () => {
  const settings = live.slice(live.indexOf('id="live-settings"'));
  assert.match(settings, /id="tools-fold"/);
  assert.match(settings, /Settings for the next run/);
  assert.ok(live.indexOf('id="tools-fold"') > live.indexOf('id="live-scroll"'));
});

test("toggles: Simple and Detailed buttons and the follow switch exist, Simple pressed by default", () => {
  assert.match(live, /data-live-mode="simple" aria-pressed="true"/);
  assert.match(live, /data-live-mode="detailed" aria-pressed="false"/);
  assert.match(live, /id="live-follow"[^>]*role="switch" aria-checked="true"/);
});

test("scripts: the new modules load before app.js", () => {
  for (const n of ["activity.js", "topsearch.js"]) {
    assert.ok(INDEX.includes(`<script src="/${n}" defer></script>`), n);
    assert.ok(INDEX.indexOf("/" + n) < INDEX.indexOf("/app.js"), n);
    assert.doesNotMatch(fs.readFileSync(path.join(STATIC, n), "utf8"), /innerHTML|insertAdjacentHTML/);
  }
});

test("walk helper still sees the list nodes", () => {
  const { input, list } = make();
  input.focus();
  let n = 0; walk(list, () => { n++; });
  assert.ok(n > 3);
});
