"use strict";
/* Build 79 (NEXT_BUILD 198): the job card shows the limits a job has earned and the one line saying why, the Advanced page has the
   "Let big jobs grow" select, and Notification settings has the "A job got more room" switch.
   The job-card block of app.js is cut out and run over a tiny stand-in for h(). Run with: node --test tests/js/build79.test.js */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const STATIC = path.join(__dirname, "..", "..", "trigami", "ui", "static");
const SRC = fs.readFileSync(path.join(STATIC, "app.js"), "utf8");
const NOTIFY = fs.readFileSync(path.join(STATIC, "notifyui.js"), "utf8");
const start = SRC.indexOf("var JOB_WORDS");
const end = SRC.indexOf("function setJob(");
assert.ok(start > 0 && end > start, "job card block found");

function h(tag, props) {
  const node = { tag, cls: (props && props.cls) || "", text: (props && props.text) || "", kids: [] };
  for (let i = 2; i < arguments.length; i++) if (arguments[i]) node.kids.push(arguments[i]);
  node.appendChild = (k) => { node.kids.push(k); return k; };
  return node;
}
const noop = () => ({ catch() {}, then() { return this; } });
const C = new Function("h", "api", "toast", "fail", SRC.slice(start, end) + "; return { jobSpent, jobBlock };")(h, noop, noop, noop);
const all = (n, out = []) => { out.push(n); (n.kids || []).forEach((k) => all(k, out)); return out; };

const job = (extra) => Object.assign({
  state: "running", goal: "Build it", milestones: [{ title: "One", state: "passed", tries: 1 }, { title: "Two", state: "running" }],
  spent: { steps: 120, minutes: 30.4 }, caps: { max_total_steps: 800, max_minutes: 480 },
}, extra);

test("the meter reads the job's own caps when no limits came with it", () => {
  assert.equal(C.jobSpent(job()), "120 of 800 steps, 30 of 480 minutes");
});

test("the meter reads the earned limits when the job has them", () => {
  assert.equal(C.jobSpent(job({ limits: { steps: 1000, minutes: 540 } })), "120 of 1000 steps, 30 of 540 minutes");
});

test("the growth note is shown as one plain line under the meter, as text", () => {
  const note = "The job's limit was raised from 800 to 1000 steps and from 8 hours to 9 hours because 1 milestone is done.";
  const card = C.jobBlock(job({ limits: { steps: 1000, minutes: 540 }, growth: { note } }));
  const lines = all(card).filter((n) => /job-grew/.test(n.cls));
  assert.equal(lines.length, 1);
  assert.equal(lines[0].text, note);
  assert.equal(lines[0].tag, "div");
  const kids = card.kids.map((k) => k.cls);
  assert.ok(kids.findIndex((c) => /job-spent/.test(c)) < kids.findIndex((c) => /job-grew/.test(c)), "the note sits under the meter");
});

test("no note, no line", () => {
  for (const g of [undefined, {}, { note: "" }, { note: 5 }]) {
    const card = C.jobBlock(job(g === undefined ? {} : { growth: g }));
    assert.equal(all(card).filter((n) => /job-grew/.test(n.cls)).length, 0);
  }
});

test("the note is set as text and never as HTML", () => {
  const block = SRC.slice(start, end);
  assert.match(block, /h\("div", \{ cls: "job-grew hint", text: j\.growth\.note \}\)/);
  assert.doesNotMatch(block, /innerHTML/);
});

test("Advanced has the Let big jobs grow select with its two options and saves it with the form", () => {
  assert.match(SRC, /selectField\("Let big jobs grow", "adv-grow_jobs", \[\["on", "On"\], \["off", "Off"\]\], a\.grow_jobs === "off" \? "off" : "on"/);
  assert.match(SRC, /grow_jobs: gj\.control\.value/);
  assert.match(SRC, /On: a run on a local model keeps going while it shows real progress \(a check that passes, a real change\); it stops when it stops earning more room or you press Stop\. Paid models keep their limits\. Off: runs keep the step limit you set\./);
  assert.match(SRC, /\["Let big jobs grow", "advanced", "advanced\.grow_jobs"/);
});

test("Notification settings has the A job got more room switch, on unless saved off", () => {
  assert.match(NOTIFY, /C\.switchRow\("A job got more room", wk\.job_grew !== false/);
  assert.match(NOTIFY, /save\(\{ kinds: \{ job_grew: gjSw\.control\.checked \} \}\)/);
});
