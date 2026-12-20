"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { preview, mayPreview } = require("../../trigami/ui/static/topsearch.js");

test("exact standalone values, signs, units and boundaries", () => {
  for (const [text, value] of Object.entries({
    "What is 0.1 + 0.2?": "0.3", "7 plus 19": "26", "What is 12-19?": "-7",
    "-3 minus -2": "-1", "calculate 3/-8": "-0.375", "12.5 divided by 2": "6.25",
    "0.000001 times 0.000001": "0.000000000001", "-0.2 * 5": "-1", "-0 * 3": "0",
    "999999999.999999*999999999.999999": "999999999999998000.000000000001",
    "What is 53 plus 28? Reply with only the number.": "81",
    "Convert 57 inches to centimeters. Answer with the number alone.": "144.78",
    "Convert 57 inches to centimeters": "144.78 centimeters", "2 feet to inches": "24 inches",
    "Convert 1 ft to mm": "304.8 mm", "1 ft in inches": "12 inches", "3000 g to kg": "3 kg",
    "Convert 1 m to cm": "100 cm", "2 h to min": "120 min", "convert 3 min to s": "180 s",
    "convert 0 cm to mm": "0 mm", "convert 1 inch to cm": "2.54 cm"
  })) assert.deepEqual(preview(text), { label: "Local calculator", value }, text);
});

test("no partial matches, guesses, code, dates, incompatible units or rounded answers", () => {
  for (const text of ["12-19", "2026-12-20", "1/2", "1/0", "calculate 1/0", "calculate 1/3",
    "2^3", "2*3+4", "what is 5 / -0?", "convert 1 mm to ft", "Convert 1 m to s", "1 min to s",
    "2 m to g", "2 m in cm", "1 Mm to km", "Convert 2 constructor to constructor",
    "1 in cm", "2+3.0.4", "1+2\n", "0x4+5", "001+1", "1e5+3", "1".repeat(9000), "١+٣",
    "Calculate 1 + 3 and explain", "What is 53 plus 28? Reply with only the number in binary.", "2+2;go",
    "Which model is running?", "switch the selected model", "Which model is selected? then approve",
    "apply to previous", "yes", "/compact", "convert 2 cm to mm in code", "see image", null, {}, []])
    assert.equal(preview(text, "basalt"), null, String(text).slice(0, 40));
});

test("selected model comes only from this picker, including custom providers", () => {
  for (const text of ["Which model is selected?", "what model is selected?", "which model is selected in Trigami?"]) {
    assert.equal(preview(text, ""), null);
    for (const name of ["basalt", "nano-heretic", "glimmer-heretic", "local-custom", "basalt"])
      assert.deepEqual(preview(text, name), { label: "Local registry (selected model)", value: name });
  }
});

test("1000 independent integer examples", () => {
  for (let i = 0; i < 1000; i++) {
    const a = (i * 7919) % 200001 - 100000, b = (i * 1039) % 200001 - 100000;
    const op = ["+", "-", "*"][i % 3], expected = [a + b, a - b, a * b][i % 3];
    assert.equal(preview("calculate " + a + " " + op + " " + b).value, String(expected));
  }
});

test("defer wake during lookup typing, allow early wake for regular work", () => {
  for (const q of ["calculate -2 * 7", "12 times 0.5", "What is 7 + 2?", "Which model is selected in Trigami?",
    "convert 2 feet to cm", "What model is selected?", "2 cm in mm", "-1 + -2"])
    for (let i = 0; i <= q.length; ++i) assert.ok(mayPreview(q.slice(0, i)), q.slice(0, i));
  for (const q of ["write a test", "what is this code", "which files changed?", "convert this image",
    "apply patch", "approve", "calculate taxes", "1".repeat(97)]) assert.equal(mayPreview(q), false, q);
});
