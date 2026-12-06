"use strict";
/* Update notice and Settings rows (build 83, trigami/ui/static/update.js). Run: node --test tests/js/update.test.js */

const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const U = require(path.join(__dirname, "..", "..", "trigami", "ui", "static", "update.js"));
const { fakeDoc, walk } = require("./fake_dom.js");

function status(over) {
  return Object.assign({
    enabled: true, test_mode: false, current: { version: "1.19.0", build: "83" },
    last_check: { at: null, result: "never", text: "" },
    available: { version: "1.19.1", build: "84", notes: "Fixes.\nMore fixes.", date: "2026-11-25", size: 70000000, too_old: false, min_version: "1.19.0" },
    show_notice: true, can_install: true, why_not: "", busy: false, phase: "idle", progress: { done: 0, total: 0 },
    message: "", last_install: null, download_page: "https://trigami.dev/download",
  }, over || {});
}
function find(node, pred) { let r = null; walk(node, (n) => { if (!r && pred(n)) r = n; }); return r; }
function buttons(node) { const b = []; walk(node, (n) => { if (n.tagName === "button") b.push(n); }); return b; }
function btn(node, label) { return find(node, (n) => n.tagName === "button" && n.textContent === label); }

test("notice: title, current version, date and notes", () => {
  const n = U.renderNotice(fakeDoc, status(), {});
  assert.equal(n.getAttribute("role"), "region");
  assert.ok(n.getAttribute("aria-label"));
  assert.equal(find(n, (x) => x.tagName === "strong").textContent, "Trigami 1.19.1 is available");
  assert.equal(find(n, (x) => x.className === "up-cur").textContent, "You have 1.19.0. Released 2026-11-25.");
  assert.equal(find(n, (x) => x.className === "up-notes").textContent, "Fixes.\nMore fixes.");
  assert.deepEqual(buttons(n).map((b) => b.textContent), ["Update now", "Later", "Skip this version"]);
});

test("notice: markup in the notes stays text, no element is made from it", () => {
  const notes = "<img src=x onerror=alert(1)> and <b>bold</b>";
  const n = U.renderNotice(fakeDoc, status({ available: Object.assign(status().available, { notes }) }), {});
  const tags = []; walk(n, (x) => tags.push(x.tagName));
  assert.ok(!tags.includes("img"));
  assert.ok(!tags.includes("b"));
  assert.equal(find(n, (x) => x.className === "up-notes").textContent, notes);
});

test("notice: nothing to show returns null", () => {
  assert.equal(U.renderNotice(fakeDoc, status({ show_notice: false }), {}), null);
  assert.equal(U.renderNotice(fakeDoc, status({ available: null, show_notice: false }), {}), null);
});

test("notice: can_install false disables Update now and shows why_not", () => {
  const why = "Updates can be started only at this computer's own screen.";
  const n = U.renderNotice(fakeDoc, status({ can_install: false, why_not: why }), {});
  assert.equal(btn(n, "Update now").disabled, true);
  assert.equal(find(n, (x) => x.className === "hint up-why").textContent, why);
});

test("notice: the buttons post the right requests", () => {
  const calls = [];
  const n = U.renderNotice(fakeDoc, status(), { act: (p, b) => calls.push([p, b]) });
  btn(n, "Update now").fire("click");
  btn(n, "Skip this version").fire("click");
  btn(n, "Later").fire("click");
  assert.deepEqual(calls, [
    ["/api/update/install", { version: "1.19.1", build: "84" }],
    ["/api/update/skip", { version: "1.19.1", build: "84" }],
    ["/api/update/later", {}],
  ]);
});

test("notice: too_old shows no Update now, and the link only for https://trigami.dev/", () => {
  const old = status({ available: Object.assign(status().available, { too_old: true }) });
  const n = U.renderNotice(fakeDoc, old, {});
  assert.equal(btn(n, "Update now"), null);
  assert.equal(find(n, (x) => x.tagName === "a").href, "https://trigami.dev/download");
  assert.equal(find(n, (x) => x.className === "up-old").textContent, "This version is too old to update from here. Download Trigami 1.19.1 from trigami.dev.");
  for (const bad of ["http://trigami.dev/download", "https://trigami.dev.evil.com/x", "javascript:alert(1)", "https://evil.example/https://trigami.dev/", "", null]) {
    const n2 = U.renderNotice(fakeDoc, Object.assign({}, old, { download_page: bad }), {});
    assert.equal(find(n2, (x) => x.tagName === "a"), null, String(bad));
  }
});

test("notice: a busy reply offers Ask me again when the task ends and Cancel", () => {
  const calls = [];
  const busy = status({ can_install: false, busy: true, why_not: "A task is running or waiting." });
  const n = U.renderNotice(fakeDoc, busy, { act: (p, b) => calls.push([p, b]) });
  assert.deepEqual(buttons(n).map((b) => b.textContent), ["Ask me again when the task ends", "Cancel"]);
  btn(n, "Ask me again when the task ends").fire("click");
  assert.deepEqual(calls[0], ["/api/update/install", { version: "1.19.1", build: "84", when_idle: true }]);
  assert.ok(btn(U.renderNotice(fakeDoc, status(), { offerIdle: true }), "Ask me again when the task ends"));
});

test("notice: progress lines and Cancel while downloading", () => {
  const dl = status({ phase: "downloading", progress: { done: 34 * 1048576, total: 69 * 1048576 } });
  const n = U.renderNotice(fakeDoc, dl, {});
  assert.equal(find(n, (x) => x.className === "up-progress").textContent, "Downloading: 34 of 69 MB");
  assert.ok(btn(n, "Cancel"));
  assert.equal(btn(n, "Update now"), null);
  assert.equal(U.progressText(status({ phase: "verifying" })), "Checking the download...");
  assert.equal(U.progressText(status({ phase: "installing" })), "Starting the installer. Trigami will close and open again in about a minute.");
  assert.equal(btn(U.renderNotice(fakeDoc, status({ phase: "installing" }), {}), "Cancel"), null);
});

test("notice: a failure message is shown as text", () => {
  const msg = "The update was not installed: the download did not match its checksum. Nothing was changed.<b>x</b>";
  const n = U.renderNotice(fakeDoc, status({ phase: "failed", message: msg }), {});
  assert.equal(find(n, (x) => x.className === "up-progress").textContent, msg);
  assert.equal(find(n, (x) => x.tagName === "b"), null);
});

test("notice: last_install lines, Close, and local dismissal", () => {
  const ok = status({ show_notice: false, available: null, last_install: { from: "1.19.0", to: "1.19.1", ok: true, text: "Updated to Trigami 1.19.1.", at: "t1" } });
  let dismissed = null;
  const n = U.renderNotice(fakeDoc, ok, { onDismissInstall: (li) => { dismissed = li.at; } });
  assert.equal(find(n, (x) => x.className === "up-last").textContent, "Updated to Trigami 1.19.1.");
  btn(n, "Close").fire("click");
  assert.equal(dismissed, "t1");
  assert.equal(U.renderNotice(fakeDoc, ok, { dismissedAt: "t1" }), null);
  const bad = status({ show_notice: false, available: null, last_install: { from: "1.19.0", to: "1.19.1", ok: false, code: 5, at: "t2" } });
  assert.equal(find(U.renderNotice(fakeDoc, bad, {}), (x) => /^up-last/.test(x.className)).textContent, "The update to 1.19.1 did not finish. You still have 1.19.0.");
});

test("settings: switch, hint, Check now and the last-checked line", () => {
  const calls = [];
  const w = U.renderSettings(fakeDoc, status(), { setCheck: (v) => calls.push(["set", v]), checkNow: () => calls.push(["check"]) });
  const sw = find(w, (x) => x.tagName === "input");
  assert.equal(sw.attrs.type, "checkbox");
  assert.equal(sw.checked, true);
  assert.equal(sw.getAttribute("aria-label"), "Check for updates");
  assert.ok(find(w, (x) => x.className === "lab" && x.textContent === "Check for updates"));
  assert.ok(find(w, (x) => x.className === "hint" && x.textContent === "Once a day Trigami asks trigami.dev whether a newer version is out. Nothing about you or this computer is sent."));
  sw.checked = false; sw.fire("change");
  btn(w, "Check now").fire("click");
  assert.deepEqual(calls, [["set", false], ["check"]]);
  assert.equal(find(w, (x) => /up-last-check/.test(x.className)).textContent, "Not checked yet.");
});

test("settings: last-checked text uses the server's words", () => {
  const st = status({ last_check: { at: "2026-11-20T10:00:00Z", result: "current", text: "you have the latest version." } });
  assert.match(U.lastCheckLine(st), /^Last checked .+: you have the latest version\.$/);
  assert.equal(U.lastCheckLine(status()), "Not checked yet.");
  const w = U.renderSettings(fakeDoc, st, { message: "Updates can be started only at this computer's own screen." });
  assert.ok(find(w, (x) => /up-msg/.test(x.className)));
});


test("notice: a failed update shows the reason with Update now, Later, Skip this version and Close (build 83 review)", () => {
  const s = status({ phase: "failed", message: "The update was not installed: the signature is not valid. Nothing was changed." });
  const n = U.renderNotice(fakeDoc, s, { act() {} });
  assert.ok(find(n, (x) => String(x.textContent || "").includes("the signature is not valid")));
  assert.deepEqual(buttons(n).map((b) => b.textContent), ["Update now", "Later", "Skip this version", "Close"]);
});
