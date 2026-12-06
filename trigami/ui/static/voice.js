"use strict";
/* Build 69 (package B4): voice in and out. A plug-in script, loaded before app.js; it adds itself to the registries on window.Trigami.
     Voice in:  a "Dictate" item in the composer's "+" menu. It uses the browser's own speech recognition. What is heard is put in the
                message box for the person to read and fix; it is never sent by itself. It listens only after the item is clicked,
                for one phrase, and then stops. There is no always-on listening and no wake word.
     Voice out: "Read answers aloud". The final answer of a finished run is spoken with the voices on this computer. Tool output,
                commands and code blocks are not read. A "Stop reading" button sits under the card and in Settings.
     Both switches are OFF by default and live only in this browser (localStorage); nothing is stored on the server.
     Trigami itself never records, stores or sends audio. Tests: tests/js/voice.test.js. */
(function (root) {
  var KEY_LISTEN = "trigami.voice.listen", KEY_SPEAK = "trigami.voice.speak";
  var MAX_SPOKEN = 6000, CHUNK = 220;
  var MENU_ID = "voice-dictate";

  /* ---------- the browser pieces, looked up late so tests can swap them ---------- */
  var envOverride = null;
  function env() {
    if (envOverride) return envOverride;
    var w = typeof window !== "undefined" ? window : {};
    var store = null;
    try { store = w.localStorage || null; } catch (e) { store = null; }
    return {
      SR: w.SpeechRecognition || w.webkitSpeechRecognition || null,
      synth: w.speechSynthesis || null,
      Utter: w.SpeechSynthesisUtterance || null,
      store: store,
      doc: typeof document !== "undefined" ? document : null,
      lang: (w.navigator && w.navigator.language) || "en-US"
    };
  }

  /* ---------- the two switches (off unless the person turned them on in this browser) ---------- */
  function getFlag(key) { try { var s = env().store; return !!s && s.getItem(key) === "1"; } catch (e) { return false; } }
  function setFlag(key, on) { try { var s = env().store; if (s) s.setItem(key, on ? "1" : "0"); } catch (e) { /* ignore */ } }
  function listenOn() { return getFlag(KEY_LISTEN); }
  function speakOn() { return getFlag(KEY_SPEAK); }

  function canListen() { return !!env().SR; }
  function canSpeak() { var e = env(); return !!(e.synth && e.Utter); }

  var WHY_NO_LISTEN = "This browser cannot turn speech into text. Chrome, Edge and Safari can. You can still type.";
  var WHY_NO_SPEAK = "This browser cannot read text aloud, so this switch does nothing here.";

  /* ---------- text to read: only the final answer of the run ---------- */
  function cls(n) { return String((n && n.className) || ""); }
  function hasKind(n, kind) { return new RegExp("(^|\\s)msg(\\s|$)").test(cls(n)) && new RegExp("(^|\\s)" + kind + "(\\s|$)").test(cls(n)); }
  function plainText(n) {
    if (!n) return "";
    var box = (n.querySelector && n.querySelector(".md")) || n;
    var src = box;
    if (box.cloneNode) {
      src = box.cloneNode(true);
      if (src.querySelectorAll) { var codes = src.querySelectorAll("pre"); for (var i = 0; i < codes.length; i++) if (codes[i].parentNode) codes[i].parentNode.removeChild(codes[i]); }
    }
    return String(src.textContent || "").replace(/\s+/g, " ").trim();
  }
  /* children: the chat log's messages in order. The final answer is the last assistant message after the last message from the person;
     with none there (a run that ended without an answer) nothing is read, so an older answer is never read twice. */
  function finalAnswer(children) {
    var list = Array.prototype.slice.call(children || []);
    for (var i = list.length - 1; i >= 0; i--) {
      if (hasKind(list[i], "user")) return null;
      if (hasKind(list[i], "assistant")) return list[i];
    }
    return null;
  }
  function splitForSpeech(text) {
    text = String(text || "").replace(/\s+/g, " ").trim().slice(0, MAX_SPOKEN);
    var out = [], rest = text;
    while (rest.length > CHUNK) {
      var cut = -1, m, re = /[.!?;:]\s/g;
      while ((m = re.exec(rest)) && m.index < CHUNK) cut = m.index + 1;
      if (cut < 40) { cut = rest.lastIndexOf(" ", CHUNK); if (cut < 40) cut = CHUNK; }
      out.push(rest.slice(0, cut).trim()); rest = rest.slice(cut).trim();
    }
    if (rest) out.push(rest);
    return out;
  }

  /* ---------- voice out ---------- */
  var speaking = false, lastSpoken = null;
  function refresh() { try { if (root.Trigami && typeof root.Trigami.refresh === "function") root.Trigami.refresh(); } catch (e) { /* ignore */ } }
  function stopSpeaking() {
    var e = env();
    try { if (e.synth) e.synth.cancel(); } catch (x) { /* ignore */ }
    if (speaking) { speaking = false; refresh(); }
  }
  function speak(text) {
    var e = env();
    if (!speakOn() || !canSpeak()) return false;
    var parts = splitForSpeech(text);
    if (!parts.length) return false;
    try {
      e.synth.cancel();
      speaking = true;
      parts.forEach(function (p, i) {
        var u = new e.Utter(p);
        if (i === parts.length - 1) { u.onend = function () { speaking = false; refresh(); }; u.onerror = u.onend; }
        e.synth.speak(u);
      });
    } catch (x) { speaking = false; return false; }
    refresh();
    return true;
  }
  /* the end-of-run hook: node is the card, card is its data, ctx has h */
  function onCard(node, card, ctx) {
    if (!speakOn() || !canSpeak()) return;
    if (card && card.state === "failed") return;
    var e = env(), log = e.doc && e.doc.querySelector ? e.doc.querySelector("#chat-log") : null;
    if (!log) return;
    var msg = finalAnswer(log.children);
    if (!msg || msg === lastSpoken) return;
    var text = plainText(msg);
    if (!text) return;
    lastSpoken = msg;
    if (!speak(text)) return;
    if (node && node.appendChild && ctx && ctx.h) {
      node.appendChild(ctx.h("div", { cls: "row" }, ctx.h("button", { type: "button", cls: "btn small", text: "Stop reading", on: { click: function () { stopSpeaking(); } } })));
    }
  }

  /* ---------- voice in ---------- */
  var rec = null, listening = false;
  function recMode() {
    /* Resolves "device" when this browser can recognize speech on this computer, "online" when it sends the audio to a service, "none" when it cannot. */
    var e = env();
    if (!e.SR) return Promise.resolve("none");
    try {
      if (typeof e.SR.available === "function") {
        return Promise.resolve(e.SR.available({ langs: [e.lang], processLocally: true })).then(function (r) { return r === "available" ? "device" : "online"; }, function () { return "online"; });
      }
    } catch (x) { /* fall through */ }
    return Promise.resolve("online");
  }
  function modeText(mode) {
    if (mode === "device") return "This browser can recognize speech on this computer, so Trigami asks it to. Your voice stays on this computer.";
    if (mode === "online") return "This browser sends what it hears to its maker's online service (Google for Chrome, Microsoft for Edge, Apple for Safari) to turn it into text. It has no on-device option for your language right now.";
    return WHY_NO_LISTEN;
  }
  function putInBox(input, text) {
    text = String(text || "").trim();
    if (!input || !text) return false;
    var cur = String(input.value || "");
    input.value = cur && !/\s$/.test(cur) ? cur + " " + text : cur + text;
    try { if (typeof input.dispatchEvent === "function" && typeof root.Event === "function") input.dispatchEvent(new root.Event("input", { bubbles: true })); } catch (x) { /* ignore */ }
    try { if (input.focus) input.focus(); } catch (x2) { /* ignore */ }
    return true;
  }
  function stopListening() {
    var r = rec;
    if (r) { try { r.stop(); } catch (e) { /* ignore */ } }
  }
  function startListening(ctx) {
    var e = env();
    if (!listenOn()) { ctx.toast("Dictation is off. Turn it on in Settings, General, Voice."); return Promise.resolve(false); }
    if (!e.SR) { ctx.toast(WHY_NO_LISTEN, true); return Promise.resolve(false); }
    if (listening) { stopListening(); return Promise.resolve(false); }
    return recMode().then(function (mode) {
      if (listening) return false;
      var r = new e.SR();
      r.lang = e.lang; r.continuous = false; r.interimResults = false; r.maxAlternatives = 1;
      if (mode === "device") { try { r.processLocally = true; } catch (x) { /* ignore */ } }
      r.onresult = function (ev) {
        var out = "";
        try { for (var i = ev.resultIndex || 0; i < ev.results.length; i++) if (ev.results[i].isFinal !== false) out += ev.results[i][0].transcript; } catch (x) { /* ignore */ }
        putInBox(ctx.input, out);   /* never sent: the person reads it, fixes it and presses Send */
      };
      r.onerror = function (ev) {
        var code = ev && ev.error;
        if (code === "not-allowed" || code === "service-not-allowed") ctx.toast("The browser did not let Trigami use the microphone. Allow it in the address bar, then try again.", true);
        else if (code === "language-not-supported") ctx.toast("This browser cannot recognize speech in your language on this computer. Nothing was sent.", true);
        else if (code && code !== "no-speech" && code !== "aborted") ctx.toast("Dictation stopped: " + code, true);
      };
      r.onend = function () { listening = false; rec = null; refresh(); };
      rec = r;
      try { r.start(); } catch (x) { rec = null; ctx.toast("Could not start the microphone.", true); return false; }
      listening = true; refresh();
      ctx.toast(mode === "device" ? "Listening, on this computer. Speak, then pause." : "Listening. This browser sends your voice to its online service. Speak, then pause.");
      return true;
    });
  }

  /* ---------- the composer menu item (only while the switch is on and the browser can listen) ---------- */
  var menuItem = { id: MENU_ID, label: "Dictate (microphone)", onClick: function (ctx) { startListening(ctx); } };
  function syncMenu() {
    var T = root.Trigami; if (!T || !Array.isArray(T.composerMenu)) return;
    var at = T.composerMenu.indexOf(menuItem), want = listenOn() && canListen();
    if (want && at < 0) T.composerMenu.push(menuItem);
    else if (!want && at >= 0) T.composerMenu.splice(at, 1);
    refresh();
  }

  /* ---------- Settings > General > Voice ---------- */
  function renderSection(body, ctx) {
    var h = ctx.h;
    var box = h("section", { cls: "panel", attrs: { "data-setting": "general.voice" } }, h("div", { cls: "panel-head" }, h("h2", { text: "Voice" })));
    function row(label, cb) { return h("div", { cls: "setting-row" }, h("span", { cls: "lab", text: label }), h("label", { cls: "switch" }, cb, h("span", { cls: "track" }), h("span", { cls: "sr-only", text: label }))); }

    var inCb = h("input", { type: "checkbox" }), inNote = h("p", { cls: "hint" });
    inCb.checked = listenOn() && canListen();
    if (!canListen()) { inCb.disabled = true; inNote.textContent = WHY_NO_LISTEN; }
    else {
      inNote.textContent = "Off by default. When on, the \"+\" menu in the message box gets a Dictate item. Trigami listens only after you click it, for one phrase, and the words go into the message box for you to read. They are never sent by themselves. Checking how your browser does this...";
      recMode().then(function (m) { inNote.textContent = "Off by default. When on, the \"+\" menu in the message box gets a Dictate item. Trigami listens only after you click it, for one phrase, and the words go into the message box for you to read. They are never sent by themselves. " + modeText(m); });
    }
    box.appendChild(row("Dictate with the microphone", inCb)); box.appendChild(inNote);
    inCb.addEventListener("change", function () { setFlag(KEY_LISTEN, inCb.checked); if (!inCb.checked) stopListening(); syncMenu(); ctx.toast(inCb.checked ? "Dictation is on" : "Dictation is off"); });

    var outCb = h("input", { type: "checkbox" }), outNote = h("p", { cls: "hint" });
    outCb.checked = speakOn() && canSpeak();
    if (!canSpeak()) { outCb.disabled = true; outNote.textContent = WHY_NO_SPEAK; }
    else outNote.textContent = "Off by default. When on, the final answer of each finished run is read aloud with the voices already on this computer. Tool output, commands and code blocks are not read. Nothing is sent anywhere for this.";
    box.appendChild(row("Read answers aloud", outCb)); box.appendChild(outNote);
    outCb.addEventListener("change", function () { setFlag(KEY_SPEAK, outCb.checked); if (!outCb.checked) stopSpeaking(); ctx.toast(outCb.checked ? "Answers will be read aloud" : "Reading aloud is off"); });
    if (canSpeak()) box.appendChild(h("div", { cls: "row" }, h("button", { type: "button", cls: "btn small", text: "Stop reading", on: { click: function () { stopSpeaking(); } } })));

    box.appendChild(h("p", { cls: "hint", text: "Trigami itself never records, stores or sends your voice. These two switches are remembered in this browser only. Braveheart does not turn them on." }));
    body.appendChild(box);
  }

  var api = {
    KEY_LISTEN: KEY_LISTEN, KEY_SPEAK: KEY_SPEAK, listenOn: listenOn, speakOn: speakOn, canListen: canListen, canSpeak: canSpeak,
    finalAnswer: finalAnswer, plainText: plainText, splitForSpeech: splitForSpeech, speak: speak, stopSpeaking: stopSpeaking, onCard: onCard,
    startListening: startListening, stopListening: stopListening, recMode: recMode, modeText: modeText, putInBox: putInBox,
    renderSection: renderSection, syncMenu: syncMenu, menuItem: menuItem,
    isSpeaking: function () { return speaking; }, isListening: function () { return listening; },
    _setEnv: function (e) { envOverride = e || null; }, _reset: function () { rec = null; listening = false; speaking = false; lastSpoken = null; }
  };

  if (typeof window !== "undefined" && root === window) {
    var T = root.Trigami = root.Trigami || {};
    ["settingsSections", "cardFooter", "composerMenu", "statusLine"].forEach(function (k) { if (!Array.isArray(T[k])) T[k] = []; });
    if (!T.sse || typeof T.sse !== "object") T.sse = {};
    T.settingsSections.push({ tab: "general", id: "voice", render: renderSection });
    T.cardFooter.push(onCard);
    T.statusLine.push(function () { return listening ? "Listening" : (speaking ? "Reading aloud" : ""); });
    syncMenu();
    if (root.addEventListener) root.addEventListener("pagehide", function () { stopSpeaking(); stopListening(); });
  }
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})(typeof window !== "undefined" ? window : this);
