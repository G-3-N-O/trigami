"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const A = require("../../trigami/ui/static/activity.js");

const run = {running:true, now:97000, started:11000, step:5, limit:12, model:"Fixture",
  speed:{live:true, exact:false, rate:33.55}, context:{pct:34.8}};
test("live summary distinguishes elapsed time, step limit and estimated speed", () => {
  const v = A.runSnapshot(run);
  assert.equal(v.elapsed,"1:26");
  assert.equal(v.step,"5 / 12");
  assert.match(v.speed,/^≈33\./);
  assert.equal(v.context,"35%");
  assert.equal(v.state,"Working");
});
test("disconnection overrides pending requests and old metrics", () => {
  const v = A.runSnapshot({...run, lost:true,waiting:true});
  assert.equal(v.state,"Disconnected");
  for (const key of ["elapsed","speed","step","context"]) assert.equal(v[key],"—");
});
test("approval and thinking states remain distinct", () => {
  assert.equal(A.runSnapshot({...run,thinking:true}).state,"Thinking");
  assert.equal(A.runSnapshot({...run,thinking:true,waiting:true}).state,"Answer needed");
  assert.equal(A.runSnapshot({...run,speed:{live:false,exact:true,rate:15}}).speedLabel,"Last reply");
  assert.equal(A.runSnapshot({}).state,"Idle");
});
test("activity filter respects audit verdicts and confirmation", () => {
  assert.equal(A.activityGroup({tool:"gate", verdict:"end_tests_failed"}),"attention");
  assert.equal(A.activityGroup({tool:"shell",verdict:"deny"}),"attention");
  assert.equal(A.activityGroup({verdict:"confirm",confirmed:false}),"attention");
  assert.equal(A.activityGroup({verdict:"confirm",confirmed:true}),"approved");
  assert.equal(A.activityGroup({verdict:"allow",auto_allowed:true}),"allowed");
});
