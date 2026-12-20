"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const app = fs.readFileSync(path.join(__dirname, "../../trigami/ui/static/app.js"), "utf8");
function setup(api) {
  const start = app.indexOf("function quickAccessRules(");
  const end = app.indexOf("function quickSettings(", start);
  assert.ok(start > 0 && end > start);
  return new Function("api", app.slice(start, end) +
    "return { quickAccessRules, quickMode, quickLogLevel, quickLogs, quickSaveLogs };")(api);
}
test("quick settings classify existing permissions without changing them", () => {
  const {quickAccessRules, quickMode} = setup();
  for (const mode of ["Safe", "Automatic"]) {
    const policy = quickAccessRules(mode);
    assert.equal(policy.sandbox, "on");
    assert.equal(policy.sandbox_network, "block");
    assert.equal(quickMode(policy, false), mode);
    assert.equal(quickMode(policy, true), "Braveheart");
    policy.auto_allow.shell = true;
    assert.equal(quickMode(policy, false), "Custom");
    assert.equal(policy.auto_allow.shell, true);
    assert.equal(quickMode({...quickAccessRules(mode), profile:"trusted-machine"}, false), "Custom");
  }
});
test("all eight combinations of optional logs have a level", () => {
  const {quickLogLevel} = setup();
  assert.deepEqual(Array.from({length:8}, (_, i) => quickLogLevel(i.toString(2).padStart(3, "0"))),
    ["Off", "Custom", "Custom", "Custom", "Basic", "Custom", "Detailed", "Full"]);
});
function logs(failAt) {
  const calls = [], flags = [false,false,false];
  const ui = setup(async (method, url, body) => {
    if (method === "GET") return { enabled:flags[0], detailed_logging:flags[1], full_logs:flags[2] };
    calls.push(body);
    if (calls.length === failAt) throw new Error("save failed");
    if (url === "/api/outcomes") { assert.equal(body.op,"toggle"); flags[0] = body.enabled; }
    else if (url === "/api/diag/logging") flags[1] = body.on;
    else if (url === "/api/advanced") flags[2] = body.full_logs;
    else assert.fail(url);
  });
  return {ui, calls};
}
test("logging changes only the selected switches and leaves history alone", async () => {
  const {ui,calls} = logs();
  await ui.quickSaveLogs("000","111");
  assert.deepEqual(calls,[{op:"toggle",enabled:true},{on:true},{full_logs:true}]);
  await ui.quickSaveLogs("111","110");
  assert.deepEqual(calls.slice(3),[{full_logs:false}]);
});
test("partial logging failure restores the previous levels", async () => {
  for (const step of [1,2,3]) {
    const {ui} = logs(step);
    await assert.rejects(ui.quickSaveLogs("000","111"), /save failed/);
    assert.equal(await ui.quickLogs(),"000");
  }
});
test("stale preferences and invalid levels never start a write", async () => {
  const {ui,calls} = logs();
  await assert.rejects(ui.quickSaveLogs("010","111"));
  await assert.rejects(ui.quickSaveLogs("000","bad"));
  assert.deepEqual(calls,[]);
});
