"use strict";
/* Build 69 (package B4): trigami/ui/static/voice.js, with stubs for SpeechRecognition and speechSynthesis.
   Run with: node --test tests/js/voice.test.js */
const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");

const full = path.join(__dirname, "..", "..", "trigami", "ui", "static", "voice.js");
delete require.cache[require.resolve(full)];
const V = require(full);

function memStore(init) { const m = Object.assign({}, init); return { getItem: (k) => (k in m ? m[k] : null), setItem: (k, v) => { m[k] = String(v); }, _m: m }; }
function FakeRec() { FakeRec.last = this; this.started = false; this.stopped = false; }
FakeRec.prototype.start = function () { this.started = true; };
FakeRec.prototype.stop = function () { this.stopped = true; if (this.onend) this.onend(); };
function makeSynth() { const s = { spoken: [], cancels: 0, speak(u) { s.spoken.push(u); }, cancel() { s.cancels++; } }; return s; }
function Utter(t) { this.text = t; }
function input() { return { value: "", focus() {}, dispatchEvent() {} }; }
function ctxFor(inp) { const toasts = []; return { toasts, input: inp, toast: (m, bad) => toasts.push({ m, bad: !!bad }), h: null }; }
function msg(kind, text) { return { className: "msg " + kind, textContent: text, querySelector: () => null }; }
function setup(over) {
  const synth = makeSynth();
  V._reset();
  V._setEnv(Object.assign({ SR: FakeRec, synth, Utter, store: memStore({}), doc: null, lang: "en-US" }, over || {}));
  return synth;
}

test("both switches are off until the person turns them on", () => {
  setup();
  assert.equal(V.listenOn(), false);
  assert.equal(V.speakOn(), false);
  const store = memStore({});
  setup({ store });
  assert.equal(V.listenOn(), false);
  store.setItem(V.KEY_LISTEN, "1");
  assert.equal(V.listenOn(), true);
  setup({ store: null });
  assert.equal(V.listenOn(), false, "no storage means off, never an error");
});

test("hidden with a plain reason when the browser lacks speech", () => {
  setup({ SR: null, synth: null, Utter: null });
  assert.equal(V.canListen(), false);
  assert.equal(V.canSpeak(), false);
  assert.match(V.modeText("none"), /cannot turn speech into text/);
  const store = memStore({ [V.KEY_LISTEN]: "1" });
  setup({ SR: null, store });
  V.syncMenu();   /* no registry here: must not throw */
  const c = ctxFor(input());
  return V.startListening(c).then((r) => { assert.equal(r, false); assert.equal(c.toasts[0].bad, true); assert.match(c.toasts[0].m, /cannot turn speech into text/); });
});

test("dictation does nothing while its switch is off", async () => {
  setup();
  const c = ctxFor(input());
  assert.equal(await V.startListening(c), false);
  FakeRec.last = undefined;
  assert.equal(await V.startListening(c), false);
  assert.equal(FakeRec.last, undefined, "no recognizer was even created");
  assert.match(c.toasts[0].m, /off/i);
  assert.equal(V.isListening(), false);
});

test("dictated words go in the box and are never sent", async () => {
  const store = memStore({ [V.KEY_LISTEN]: "1" });
  setup({ store });
  const inp = input(); inp.value = "Please";
  let sent = 0; inp.form = { submit: () => { sent++; } };
  const c = ctxFor(inp);
  assert.equal(await V.startListening(c), true);
  const r = FakeRec.last;
  assert.equal(r.started, true);
  assert.equal(r.continuous, false, "one phrase, then it stops");
  assert.equal(r.interimResults, false);
  assert.equal(V.isListening(), true);
  r.onresult({ resultIndex: 0, results: [[{ transcript: "add a tax line" }]] });
  assert.equal(inp.value, "Please add a tax line");
  assert.equal(sent, 0);
  r.onend();
  assert.equal(V.isListening(), false);
});

test("a second click stops listening", async () => {
  setup({ store: memStore({ [V.KEY_LISTEN]: "1" }) });
  const c = ctxFor(input());
  await V.startListening(c);
  const r = FakeRec.last;
  await V.startListening(c);
  assert.equal(r.stopped, true);
  assert.equal(V.isListening(), false);
});

test("on-device recognition is used when the browser offers it, and the text says which is in use", async () => {
  function Local() { FakeRec.call(this); }
  Local.prototype = Object.create(FakeRec.prototype);
  Local.available = () => Promise.resolve("available");
  setup({ SR: Local, store: memStore({ [V.KEY_LISTEN]: "1" }) });
  assert.equal(await V.recMode(), "device");
  const c = ctxFor(input());
  await V.startListening(c);
  assert.equal(FakeRec.last.processLocally, true);
  assert.match(c.toasts[0].m, /on this computer/);
  assert.match(V.modeText("device"), /stays on this computer/);

  function Online() { FakeRec.call(this); }
  Online.prototype = Object.create(FakeRec.prototype);
  Online.available = () => Promise.resolve("unavailable");
  setup({ SR: Online, store: memStore({ [V.KEY_LISTEN]: "1" }) });
  assert.equal(await V.recMode(), "online");
  const c2 = ctxFor(input());
  await V.startListening(c2);
  assert.notEqual(FakeRec.last.processLocally, true);
  assert.match(c2.toasts[0].m, /online service/);
  assert.match(V.modeText("online"), /Google.*Microsoft/);

  setup();   /* no available() at all: online, never claimed to be local */
  assert.equal(await V.recMode(), "online");
});

test("permission and language errors get plain words", async () => {
  setup({ store: memStore({ [V.KEY_LISTEN]: "1" }) });
  const c = ctxFor(input());
  await V.startListening(c);
  FakeRec.last.onerror({ error: "not-allowed" });
  FakeRec.last.onerror({ error: "no-speech" });
  assert.equal(c.toasts.filter((t) => t.bad).length, 1);
  assert.match(c.toasts[c.toasts.length - 1].m, /microphone/);
});

test("the final answer is the last assistant message after the person's last message", () => {
  const a1 = msg("assistant", "first"), a2 = msg("assistant", "final answer"), tool = msg("system", "ran shell");
  assert.equal(V.finalAnswer([msg("user", "do it"), a1, tool, a2, tool]), a2);
  assert.equal(V.finalAnswer([a1, msg("user", "next"), tool]), null, "no answer this run: an older answer is not read again");
  assert.equal(V.finalAnswer([]), null);
});

test("code blocks are not read, and long text is split", () => {
  const pre = { parentNode: null };
  const box = { textContent: "Done. code here", cloneNode() { const c = { textContent: "Done.", querySelectorAll: () => [pre] }; pre.parentNode = { removeChild() { c.textContent = "Done."; } }; return c; } };
  assert.equal(V.plainText({ querySelector: () => box }), "Done.");
  const parts = V.splitForSpeech("Word. ".repeat(200));
  assert.ok(parts.length > 1);
  assert.ok(parts.every((p) => p.length <= 220));
  assert.deepEqual(V.splitForSpeech("   "), []);
});

test("reading aloud: off does nothing, on speaks the final answer once, stop cancels", () => {
  const answer = msg("assistant", "All done.");
  const log = { children: [msg("user", "go"), msg("system", "tool output: secret"), answer] };
  const doc = { querySelector: (s) => (s === "#chat-log" ? log : null) };
  const store = memStore({});
  let synth = setup({ store, doc });
  V.onCard(null, { state: "done" }, null);
  assert.equal(synth.spoken.length, 0, "off by default");

  store.setItem(V.KEY_SPEAK, "1");
  V.onCard(null, { state: "failed" }, null);
  assert.equal(synth.spoken.length, 0, "a failed run is not read");
  V.onCard(null, { state: "done" }, null);
  assert.deepEqual(synth.spoken.map((u) => u.text), ["All done."]);
  assert.equal(V.isSpeaking(), true);
  V.onCard(null, { state: "done" }, null);
  assert.equal(synth.spoken.length, 1, "the same answer is not read twice");
  const before = synth.cancels;
  V.stopSpeaking();
  assert.ok(synth.cancels > before);
  assert.equal(V.isSpeaking(), false);
});

test("reading aloud adds a Stop reading button under the card", () => {
  const log = { children: [msg("user", "go"), msg("assistant", "Hello there.")] };
  const store = memStore({ [V.KEY_SPEAK]: "1" });
  setup({ store, doc: { querySelector: () => log } });
  const added = [];
  const h = (tag, props, ...kids) => ({ tag, props, kids });
  const node = { appendChild: (n) => added.push(n) };
  V.onCard(node, { state: "done" }, { h });
  assert.equal(added.length, 1);
  assert.equal(added[0].kids[0].props.text, "Stop reading");
});

test("nothing is read without a speech engine", () => {
  const store = memStore({ [V.KEY_SPEAK]: "1" });
  setup({ store, synth: null, Utter: null, doc: { querySelector: () => ({ children: [msg("user", "x"), msg("assistant", "y")] }) } });
  assert.equal(V.speak("hello"), false);
  V.onCard(null, { state: "done" }, null);
});

test("in a page: registers a Settings section and a card hook, and the menu item only while dictation is on", () => {
  const vm = require("node:vm"), fs = require("node:fs");
  const src = fs.readFileSync(full, "utf8");
  function page(store, over) {
    const win = Object.assign({ localStorage: store, SpeechRecognition: FakeRec, speechSynthesis: makeSynth(), SpeechSynthesisUtterance: Utter, navigator: { language: "en-US" }, addEventListener() {} }, over || {});
    win.window = win;
    vm.runInNewContext(src, win);
    return win.Trigami;
  }
  const store = memStore({});
  const T = page(store);
  assert.equal(T.settingsSections.filter((s) => s.tab === "general" && s.id === "voice").length, 1);
  assert.equal(T.cardFooter.length, 1);
  assert.equal(T.composerMenu.length, 0, "no menu item while the switch is off");
  store.setItem("trigami.voice.listen", "1");
  const T2 = page(store);
  assert.equal(T2.composerMenu.length, 1);
  assert.match(T2.composerMenu[0].label, /Dictate/);
  assert.equal(T2.statusLine[0](), "");
  assert.equal(page(store, { SpeechRecognition: undefined }).composerMenu.length, 0, "a browser without recognition gets no item");
});
