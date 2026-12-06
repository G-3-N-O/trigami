"use strict";
/* Build 46 front end: the pure helpers for pictures, the model picker, the vision panel and the camera bar.
   The block between the B46-PURE markers in app.js is cut out and run with no page.
   Run with: node --test tests/js/build46.test.js */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const SRC = fs.readFileSync(path.join(__dirname, "..", "..", "trigami", "ui", "static", "app.js"), "utf8");
const BLOCK = SRC.slice(SRC.indexOf("/* B46-PURE-BEGIN"), SRC.indexOf("/* B46-PURE-END */"));
assert.ok(BLOCK.length > 2000, "markers found");
const P = new Function(BLOCK + `; return { picShrinkSize, picPlan, picUploadBody, picRunBody, picUrl, picNotes, picErrorText, picIsImage, modelSeesTag, modelOptionText,
  modelPinText, needsVisionView, camEvery, camBarView, camErrorText, camFrameBody, lookLine, visionSettings, modelExtras, visionChoice, PIC_MAX_SIDE, CAM_MIN_EVERY };`)();

test("shrink math: the long side is at most 1600, the shape is kept, small pictures are untouched", () => {
  assert.deepEqual(P.picShrinkSize(3200, 1600), { w: 1600, h: 800, changed: true });
  assert.deepEqual(P.picShrinkSize(1000, 4000), { w: 400, h: 1600, changed: true });
  assert.deepEqual(P.picShrinkSize(1600, 900), { w: 1600, h: 900, changed: false });
  assert.deepEqual(P.picShrinkSize(640, 480), { w: 640, h: 480, changed: false });
  assert.equal(P.picShrinkSize(1601, 1).h >= 1, true);
  assert.deepEqual(P.picShrinkSize(0, 0), { w: 0, h: 0, changed: false });
});

test("plan: png stays png, photos become jpeg 0.85, a small file is passed through", () => {
  const shot = P.picPlan("image/png", 2560, 1440, 900000);
  assert.equal(shot.type, "image/png"); assert.equal(shot.w, 1600); assert.equal(shot.h, 900); assert.equal(shot.passThrough, false);
  const photo = P.picPlan("image/jpeg", 4000, 3000, 3000000);
  assert.equal(photo.type, "image/jpeg"); assert.equal(photo.quality, 0.85); assert.equal(photo.w, 1600); assert.equal(photo.h, 1200);
  const small = P.picPlan("image/png", 800, 600, 120000);
  assert.equal(small.passThrough, true);
  const heavy = P.picPlan("image/png", 800, 600, 9 * 1024 * 1024);
  assert.equal(heavy.passThrough, false);   /* small on screen but too many bytes: redraw it */
  assert.equal(P.picPlan("image/webp", 5000, 5000, 100).type, "image/jpeg");
});

test("upload body: the data URL front is cut off and the source is kept", () => {
  assert.deepEqual(P.picUploadBody("data:image/png;base64,QUJD", "a.png", "paste"), { data: "QUJD", name: "a.png", source: "paste" });
  assert.deepEqual(P.picUploadBody("data:image/jpeg;base64,/9j/4AAQ==", "", ""), { data: "/9j/4AAQ==", name: "picture", source: "attach" });
  assert.equal(P.picUploadBody("QUJD", "x", "drop").data, "QUJD");
  assert.equal(P.picUploadBody("data:image/png;base64," + "A".repeat(10), "n".repeat(300), "x").name.length, 120);
});

test("run body: attachments are the returned paths, only finished ones, at most six; model only when chosen", () => {
  const pics = [{ path: ".trigami/attachments/a.png" }, { path: "" }, { path: ".trigami/attachments/b.jpg" }];
  assert.deepEqual(P.picRunBody("hi", pics, ""), { task: "hi", stream: true, attachments: [".trigami/attachments/a.png", ".trigami/attachments/b.jpg"] });
  assert.deepEqual(P.picRunBody("hi", [], "qwen"), { task: "hi", stream: true, model: "qwen" });
  assert.equal(P.picRunBody("hi", Array.from({ length: 9 }, (_, i) => ({ path: "p" + i })), "").attachments.length, 6);
  assert.equal("attachments" in P.picRunBody("hi", undefined, ""), false);
});

test("saved turns: [picture: path] notes become thumbnails and leave the text clean", () => {
  const r = P.picNotes("What is this?\n[picture: .trigami/attachments/a b.png]\n[picture: .trigami/attachments/c.png]");
  assert.equal(r.text, "What is this?");
  assert.deepEqual(r.paths, [".trigami/attachments/a b.png", ".trigami/attachments/c.png"]);
  assert.equal(P.picUrl(r.paths[0]), "/api/project-file?path=.trigami%2Fattachments%2Fa%20b.png");
  assert.deepEqual(P.picNotes("plain"), { text: "plain", paths: [] });
});

test("upload errors: 413 and 400 get plain words", () => {
  assert.match(P.picErrorText(413, "x"), /too big.*12 MB/);
  assert.match(P.picErrorText(400, ""), /png, jpeg, gif and webp/);
  assert.equal(P.picErrorText(500, "Boom"), "Boom");
  assert.equal(P.picIsImage("image/svg+xml"), false);
  assert.equal(P.picIsImage("image/webp"), true);
});

test("model picker text: name, can-see tag and the state label", () => {
  const m = { name: "qwen-vl", sees: "yes", state: "will_load", label: "will load, about 12 s" };
  assert.equal(P.modelOptionText(m, "basalt"), "qwen-vl - can see pictures - will load, about 12 s");
  assert.equal(P.modelOptionText({ name: "basalt", sees: "no", state: "ready", label: "ready" }, "basalt"), "basalt (main) - text only - ready");
  assert.equal(P.modelOptionText({ name: "x", sees: "unknown", state: "ready" }, "y"), "x - not checked for pictures - ready");
  assert.match(P.modelOptionText({ name: "x", sees: "yes", label: "would unload basalt", pinned_chat: true }, "y"), /would unload basalt - pinned to this chat$/);
  assert.match(P.modelOptionText({ name: "x", sees: "yes", pinned_project: true }, "y"), /pinned to this project$/);
  assert.match(P.modelPinText({ chat: "a", project: "b" }), /^Pinned to this chat: a/);
  assert.match(P.modelPinText({ project: "b" }), /^Pinned to this project: b/);
  assert.match(P.modelPinText({}), /^Not pinned/);
});

test("needs_vision card: message and the recommended model, with safe fallbacks", () => {
  const v = P.needsVisionView({ message: "No eyes.", recommended: { name: "qwen2.5-vl", why: "Small.", how: "Models > Find.", size_gb: 4.5 } });
  assert.deepEqual(v, { message: "No eyes.", name: "qwen2.5-vl", why: "Small.", how: "Models > Find.", size: "4.5 GB" });
  const none = P.needsVisionView(null);
  assert.equal(none.name, ""); assert.match(none.message, /cannot look at pictures/);
});

test("camera interval: whole seconds, at least 3, default 10", () => {
  assert.equal(P.camEvery("abc"), 10); assert.equal(P.camEvery(""), 10);
  assert.equal(P.camEvery(1), 3); assert.equal(P.camEvery(3), 3); assert.equal(P.camEvery("12.4"), 12); assert.equal(P.camEvery(99999), 3600);
  assert.equal(P.CAM_MIN_EVERY, 3);
});

test("camera bar: shown only while the camera is on, and names the source", () => {
  assert.deepEqual(P.camBarView(null), { visible: false, text: "" });
  assert.equal(P.camBarView({ on: false, source: "webcam" }).visible, false);
  assert.match(P.camBarView({ on: true, source: "webcam" }).text, /^Camera on \(webcam\)\./);
  assert.match(P.camBarView({ on: true, source: "phone" }).text, /^Camera on \(phone\)\./);
  assert.match(P.camBarView({ on: true }).text, /^Camera on\./);
  assert.match(P.camBarView({ on: true, source: "webcam" }).text, /Save this picture/);
});

test("camera errors are said in plain words", () => {
  assert.match(P.camErrorText(null, { hasApi: false }), /not secure/);
  assert.match(P.camErrorText({ name: "NotAllowedError" }, { hasApi: true, secure: true }), /blocked/);
  assert.match(P.camErrorText({ name: "NotFoundError" }, { hasApi: true, secure: true }), /No camera was found/);
  assert.match(P.camErrorText({ name: "NotReadableError" }, {}), /busy/);
  assert.match(P.camErrorText({ name: "SecurityError" }, {}), /not secure/);
  assert.match(P.camErrorText({ name: "Weird", message: "odd" }, {}), /could not start \(odd\)/);
});

test("camera frame body: raw base64, mode, trimmed question", () => {
  assert.deepEqual(P.camFrameBody("data:image/jpeg;base64,QQ==", "  what is that?  ", "live"), { data: "QQ==", mode: "live", question: "what is that?" });
  assert.deepEqual(P.camFrameBody("data:image/jpeg;base64,QQ==", "", "snapshot"), { data: "QQ==", mode: "snapshot" });
  assert.equal(P.camFrameBody("data:image/jpeg;base64,QQ==", "", "weird").mode, "snapshot");
});

test("look line", () => {
  assert.equal(P.lookLine({ model: "qwen-vl", seconds: 3.24 }), "Looked at the picture with qwen-vl (3.2 s).");
  assert.equal(P.lookLine({ model: "qwen-vl", seconds: 14.6 }), "Looked at the picture with qwen-vl (15 s).");
  assert.equal(P.lookLine({ model: "qwen-vl" }), "Looked at the picture with qwen-vl.");
});

test("vision settings: the graphics card is sent only after a yes, the timer is clamped", () => {
  const base = { mode: "on_demand", model: "", strategy: "auto", linger_s: "120", device: "cpu" };
  assert.deepEqual(P.visionSettings(base, false), { mode: "on_demand", model: "", strategy: "auto", linger_s: 120, device: "cpu", gpu_ok: false });
  assert.equal(P.visionSettings(Object.assign({}, base, { device: "gpu" }), false).device, "cpu");
  assert.deepEqual(P.visionSettings(Object.assign({}, base, { device: "gpu" }), true), { mode: "on_demand", model: "", strategy: "auto", linger_s: 120, device: "gpu", gpu_ok: true });
  assert.equal(P.visionSettings(Object.assign({}, base, { linger_s: "-5" }), false).linger_s, 0);
  assert.equal(P.visionSettings(Object.assign({}, base, { linger_s: "99999" }), false).linger_s, 3600);
  assert.equal(P.visionSettings(Object.assign({}, base, { linger_s: "abc" }), false).linger_s, 120);
  assert.equal(P.visionSettings(Object.assign({}, base, { mode: "bogus", strategy: "bogus" }), false).mode, "on_demand");
});

test("model entry fields: left empty when on Detect or Automatic", () => {
  assert.deepEqual(P.modelExtras({ vision: "auto", device: "auto", pinned: false, memory_gb: "", load_seconds: "" }), {});
  assert.deepEqual(P.modelExtras({ vision: "yes", device: "gpu", pinned: true, memory_gb: "6.5", load_seconds: "12" }), { vision: true, device: "gpu", pinned: true, memory_gb: 6.5, load_seconds: 12 });
  assert.deepEqual(P.modelExtras({ vision: "no", device: "cpu", pinned: false, memory_gb: "x", load_seconds: "-1" }), { vision: false, device: "cpu" });
  assert.equal(P.visionChoice(true), "yes"); assert.equal(P.visionChoice(false), "no"); assert.equal(P.visionChoice(undefined), "auto");
});
