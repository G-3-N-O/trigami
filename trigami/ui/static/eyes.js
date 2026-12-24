/* Trigami GUI: the Eyes panel (ARCHITECTURE 1.28). Loaded before app.js, which calls TrigamiEyes.init(helpers) and
   forwards the "eyes" server events to TrigamiEyes.onEvent. Same rules as app.js: text only through textContent
   (the h() helper), markup only through DOM calls, no style attributes. The panel never receives a picture of the
   screen, only the model's short tips. */
(function () {
  "use strict";
  var C = null;                       /* helpers handed over by app.js */
  var V = null;                       /* last view from /api/eyes */
  var UI = { open: false, source: "screen", mode: "coach", target: "screen", win: 0, windows: [], keep: false, busy: false };
  var panel = null, button = null, light = null, bodyBox = null;
  var baseTitle = "";

  function h() { return C.h.apply(null, arguments); }

  /* ---------- the light and the button: always visible while Eyes is on ---------- */
  function paintLight() {
    var s = V && V.state;
    var on = !!(s && s.on);
    light.hidden = !on;
    light.setAttribute("data-state", on ? (s.paused ? "paused" : "on") : "off");
    light.textContent = on ? (s.paused ? "Eyes paused" : "Eyes on") : "";
    button.setAttribute("data-on", on ? (s.paused ? "paused" : "on") : "off");
    button.setAttribute("aria-label", on ? "Eyes is " + (s.paused ? "paused" : "on") + ". Open the Eyes panel." : "Eyes, the screen helper. Open the Eyes panel.");
    if (!baseTitle) baseTitle = document.title || "Trigami";
    document.title = on ? (s.paused ? "|| Eyes paused - " : "(o) Eyes on - ") + baseTitle : baseTitle;
  }

  function call(method, path, body) {
    UI.busy = true;
    return C.api(method, path, body).then(function (v) { UI.busy = false; if (v && v.state) { V = v; } paint(); return v; },
      function (e) { UI.busy = false; paint(); C.fail(e); throw e; });
  }

  function refresh() {
    return C.api("GET", "/api/eyes").then(function (v) { V = v; paint(); }).catch(function () { /* quiet */ });
  }

  /* ---------- the camera (build 46) ----------
     Off at every start. Nothing here runs by itself: the person presses "Turn camera on". The webcam stream lives in this page only
     (never saved, never kept across a reload); the phone camera is handled by the phone console. The red bar on every screen is app.js's. */
  var CAM = { gen: 0, stream: null, timer: 0, inflight: false, mode: "snapshot", every: 10, question: "", answer: "", answerModel: "", lastFrame: "",
    error: "", slow: false, waitTimer: 0, busy: false, saved: "", server: {}, box: null, ui: {}, shownOn: false, shownSrc: "" };

  function camActive() { return !!(CAM.stream || (CAM.server && CAM.server.on)); }

  /* let go of the webcam and the timer on this page (the server is told separately) */
  function camStopLocal() {
    CAM.gen++;
    if (CAM.timer) { clearInterval(CAM.timer); CAM.timer = 0; }
    if (CAM.waitTimer) { clearTimeout(CAM.waitTimer); CAM.waitTimer = 0; }
    if (CAM.stream) { CAM.stream.getTracks().forEach(function (t) { try { t.stop(); } catch (e) { /* already stopped */ } }); CAM.stream = null; }
    if (CAM.ui.video) { CAM.ui.video.srcObject = null; CAM.ui.video.hidden = true; }
    CAM.inflight = false; CAM.busy = false; CAM.slow = false;
  }
  function camStop() {
    camStopLocal();
    return C.api("POST", "/api/camera/stop", {}).then(function () { C.setCamera({ on: false, source: "" }); camUpdate(); })
      .catch(function (e) { C.fail(e); camUpdate(); });
  }

  function camCapture() {
    var v = CAM.ui.video;
    if (!v || !CAM.stream || !v.videoWidth) return "";
    var long = Math.max(v.videoWidth, v.videoHeight), k = long > 1280 ? 1280 / long : 1;
    var c = document.createElement("canvas");
    c.width = Math.max(1, Math.round(v.videoWidth * k)); c.height = Math.max(1, Math.round(v.videoHeight * k));
    c.getContext("2d").drawImage(v, 0, 0, c.width, c.height);
    return c.toDataURL("image/jpeg", 0.85);
  }
  /* one still (or one live tick) to the model; a tick is skipped while the last one is still being answered */
  function camSend(mode) {
    if (CAM.inflight || !CAM.stream) return;
    var url = camCapture();
    if (!url) { if (mode !== "live") { CAM.error = "The camera is not showing a picture yet. Wait a moment and try again."; camUpdate(); } return; }
    CAM.lastFrame = url; CAM.inflight = true; CAM.error = ""; camUpdate();
    var gen = CAM.gen;
    C.api("POST", "/api/camera/frame", C.camFrameBody(url, CAM.question, mode)).then(function (r) {
      CAM.inflight = false;
      if (gen !== CAM.gen) return;
      if (!(r && r.dropped)) { CAM.answer = (r && r.text) || "No answer came back."; CAM.answerModel = (r && r.model) || ""; CAM.saved = ""; }
      camUpdate();
    }).catch(function (e) {
      CAM.inflight = false;
      if (gen !== CAM.gen) return;
      CAM.error = e && e.message ? e.message : "The picture could not be sent."; camUpdate();
    });
  }
  function camLiveStart() {
    if (CAM.timer) clearInterval(CAM.timer);
    CAM.timer = setInterval(function () { camSend("live"); }, C.camEvery(CAM.every) * 1000);
    camSend("live");
  }

  function camStart() {
    CAM.error = ""; CAM.answer = ""; CAM.saved = ""; CAM.lastFrame = "";
    var src = UI.source, mode = CAM.mode, every = C.camEvery(CAM.every);
    CAM.every = every;
    var md = navigator.mediaDevices;
    if (src === "webcam" && (!md || !md.getUserMedia || window.isSecureContext === false)) {
      CAM.error = C.camErrorText(null, { hasApi: !!(md && md.getUserMedia), secure: window.isSecureContext !== false }); camUpdate(); return;
    }
    var gen = ++CAM.gen;
    CAM.busy = true; camUpdate();
    C.api("POST", "/api/camera/start", { source: src, mode: mode, every_s: every }).then(function (cam) {
      C.setCamera(cam && typeof cam === "object" && "on" in cam ? cam : { on: true, source: src, mode: mode });
      if (src !== "webcam") { CAM.busy = false; camUpdate(); return null; }
      CAM.waitTimer = setTimeout(function () { CAM.slow = true; camUpdate(); }, 12000);
      return md.getUserMedia({ video: { width: { ideal: 1280 }, height: { ideal: 720 } }, audio: false }).then(function (stream) {
        clearTimeout(CAM.waitTimer); CAM.waitTimer = 0; CAM.slow = false;
        if (gen !== CAM.gen) { stream.getTracks().forEach(function (t) { t.stop(); }); return; }   /* Stop was pressed while the browser was asking */
        CAM.stream = stream;
        stream.getTracks().forEach(function (t) { t.addEventListener("ended", function () { if (CAM.stream === stream) camStop(); }); });
        var v = CAM.ui.video; v.srcObject = stream; v.hidden = false;
        if (v.play) { var pr = v.play(); if (pr && pr.catch) pr.catch(function () { /* autoplay can wait for the first frame */ }); }
        CAM.busy = false; camUpdate();
        if (mode === "live") camLiveStart();
      }, function (err) {
        /* no camera after all: switch the server side back off so the red bar does not stay on */
        clearTimeout(CAM.waitTimer); CAM.waitTimer = 0;
        if (gen !== CAM.gen) return;
        CAM.error = C.camErrorText(err, { hasApi: true, secure: window.isSecureContext !== false }); CAM.showBrowser = true;
        camStopLocal();
        return C.api("POST", "/api/camera/stop", {}).then(function () { C.setCamera({ on: false, source: "" }); }).catch(function () { /* the poll will correct the bar */ }).then(camUpdate);
      });
    }).catch(function (e) {
      CAM.busy = false; if (gen === CAM.gen) { CAM.error = e && e.message ? e.message : "The camera could not be turned on."; }
      camUpdate();
    });
  }

  function camSave() {
    if (!CAM.lastFrame) return;
    var b = C.camFrameBody(CAM.lastFrame, "", "snapshot");
    C.api("POST", "/api/camera/save", { data: b.data, name: "camera picture.jpg" }).then(function (r) {
      CAM.saved = "Saved" + (r && r.path ? " as " + r.path : "") + "."; camUpdate();
    }).catch(function (e) { CAM.error = e && e.message ? e.message : "The picture could not be saved."; camUpdate(); });
  }

  /* the camera controls are built once and kept, so a repaint of the panel never removes the live preview or the box you are typing in */
  function camBox() {
    if (CAM.box) return CAM.box;
    var U = CAM.ui;
    U.video = h("video", { cls: "cam-video", hidden: true, muted: true, autoplay: true, attrs: { playsinline: "", "aria-label": "Camera preview" } });
    U.video.muted = true;
    U.intro = h("p", { cls: "hint" });
    U.phone = h("p", { cls: "hint" });
    U.modeSnap = h("input", { type: "radio", name: "cam-mode", value: "snapshot", checked: true, on: { change: function () { CAM.mode = "snapshot"; camUpdate(); } } });
    U.modeLive = h("input", { type: "radio", name: "cam-mode", value: "live", on: { change: function () { CAM.mode = "live"; camUpdate(); } } });
    U.every = h("input", { type: "number", min: String(C.camMin), max: "3600", step: "1", value: String(C.camDefault), attrs: { "aria-label": "Seconds between pictures" },
      on: { change: function () { CAM.every = C.camEvery(U.every.value); U.every.value = String(CAM.every); } } });
    U.everyRow = h("div", { cls: "field" }, h("div", { cls: "lab", text: "Look every (seconds, at least " + C.camMin + ")" }), U.every);
    U.question = h("input", { type: "text", placeholder: "What should it look for? (optional)", attrs: { "aria-label": "Question about the camera picture" }, maxLength: 300,
      on: { input: function () { CAM.question = U.question.value; } } });
    U.start = h("button", { type: "button", cls: "btn primary", text: "Turn camera on", on: { click: camStart } });
    U.stop = h("button", { type: "button", cls: "btn danger-soft", text: "Stop camera", on: { click: camStop } });
    U.stopRow = h("div", { cls: "cam-stop-row" }, U.stop);
    U.snap = h("button", { type: "button", cls: "btn", text: "Take a picture and ask", on: { click: function () { camSend("snapshot"); } } });
    U.status = h("p", { cls: "hint", attrs: { role: "status" } });
    U.error = h("p", { cls: "eyes-problem", attrs: { role: "alert" } });
    U.browser = h("p", { cls: "hint" }, "If the camera does not start in this window, open Trigami in your browser instead: ",
      h("a", { href: location.href, target: "_blank", rel: "noopener", text: "Open in your browser" }), ".");
    U.answer = h("div", { cls: "cam-answer", attrs: { "aria-live": "polite" } });
    U.save = h("button", { type: "button", cls: "btn small", text: "Save this picture", on: { click: camSave } });
    U.saved = h("p", { cls: "hint" });
    U.saveRow = h("div", { cls: "row" }, U.save, h("span", { cls: "hint", text: "Nothing is kept unless you press this." }));
    CAM.box = h("div", { cls: "cam-box" }, U.intro, U.stopRow, U.video, U.phone,
      h("div", { cls: "field" }, h("div", { cls: "lab", text: "How should it look?" }), h("div", { cls: "eyes-opts" },
        h("label", { cls: "eyes-radio" }, U.modeSnap, h("span", { text: "Snapshot (one picture when I ask)" })),
        h("label", { cls: "eyes-radio" }, U.modeLive, h("span", { text: "Live (a picture every few seconds)" })))),
      U.everyRow, U.question, U.start, U.snap, U.status, U.error, U.browser, U.answer, U.saveRow, U.saved);
    return CAM.box;
  }
  function camUpdate() {
    if (!CAM.box) return;
    var U = CAM.ui, srv = CAM.server || {}, on = camActive(), src = on ? (srv.source || UI.source) : UI.source, webcam = src === "webcam";
    U.intro.textContent = webcam
      ? "The camera is off until you turn it on. Pictures stay in this page and go only to the model you use. Nothing is saved unless you press Save this picture. It turns off when you close or reload this page."
      : "The phone camera is handled on the phone. It is off until you turn it on here and tap Camera in Trigami on your phone. Nothing is saved unless you press Save this picture.";
    U.start.hidden = on; U.start.disabled = CAM.busy;
    U.stopRow.hidden = !on;
    U.video.hidden = !CAM.stream;
    U.phone.hidden = webcam;
    U.phone.textContent = "Open Trigami on your phone and tap Camera." + (srv.on && srv.source === "phone" ? " Camera on (phone)" + (srv.frames != null ? ", pictures received: " + srv.frames : "") + "." : "");
    U.modeSnap.checked = CAM.mode === "snapshot"; U.modeLive.checked = CAM.mode === "live";
    U.modeSnap.disabled = U.modeLive.disabled = on;
    U.everyRow.hidden = CAM.mode !== "live"; U.every.disabled = on;
    U.question.hidden = !webcam;
    U.snap.hidden = !(webcam && CAM.stream && CAM.mode === "snapshot"); U.snap.disabled = CAM.inflight;
    var st = CAM.busy ? "Starting the camera. Your browser may ask for permission." : CAM.inflight ? "Looking..." : on && webcam && CAM.stream ? (CAM.mode === "live" ? "Live: a picture every " + C.camEvery(CAM.every) + " seconds." : "Ready. Press Take a picture and ask.") : "";
    if (CAM.slow && CAM.busy) st += " Still waiting. If no permission box appeared, this window may not allow the camera.";
    U.status.textContent = st; U.status.hidden = !st;
    U.error.textContent = CAM.error; U.error.hidden = !CAM.error;
    U.browser.hidden = !(webcam && (CAM.showBrowser || CAM.slow || window.pywebview));
    U.answer.hidden = !CAM.answer; U.answer.textContent = CAM.answer ? (CAM.answerModel ? CAM.answerModel + ": " : "") + CAM.answer : "";
    U.saveRow.hidden = !(CAM.answer && CAM.lastFrame); U.saved.textContent = CAM.saved; U.saved.hidden = !CAM.saved;
  }
  function cameraView() {
    var box = camBox();
    camUpdate();
    return [box];
  }

  /* ---------- the panel ---------- */
  function build() {
    panel = h("aside", { id: "eyes-panel", cls: "eyes-panel", hidden: true, attrs: { "aria-label": "Eyes" } });
    document.body.appendChild(panel);
    button = h("button", { id: "btn-eyes", type: "button", cls: "btn ghost small eyes-btn", title: "Eyes: let it watch your screen and coach you (off until you start it)",
      on: { click: toggle } },
      h("span", { cls: "eyes-ico", attrs: { "aria-hidden": "true" } }), h("span", { text: "Eyes" }));
    light = h("span", { id: "eyes-light", cls: "eyes-light", hidden: true, attrs: { role: "status" } });
    var bar = document.querySelector(".topbar");
    var pal = document.getElementById("adv-toggle");
    if (bar) { bar.insertBefore(light, pal); bar.insertBefore(button, pal); }
    document.addEventListener("keydown", function (e) {
      if (e.key === "Pause" && V && V.state && V.state.on) { e.preventDefault(); pause(); }
    });
  }

  function toggle() {
    UI.open = !UI.open;
    panel.hidden = !UI.open;
    button.setAttribute("aria-expanded", UI.open ? "true" : "false");
    if (UI.open) refresh();
  }

  function pause() {
    if (!V || !V.state.on) return;
    call("POST", "/api/eyes/pause", { paused: !V.state.paused });
  }

  function save(body) {
    return C.api("PUT", "/api/eyes/settings", body).then(function (v) { V = v; paint(); return v; }).catch(C.fail);
  }

  function field(label, hint, control) {
    return h("div", { cls: "field" }, h("div", { cls: "lab", text: label }), control, hint ? h("div", { cls: "hint", text: hint }) : null);
  }
  function radio(name, val, text, checked, onPick) {
    return h("label", { cls: "eyes-radio" },
      h("input", { type: "radio", name: name, value: val, checked: checked, on: { change: function () { onPick(val); } } }), h("span", { text: text }));
  }

  function loadWindows() {
    return C.api("GET", "/api/eyes/windows").then(function (r) {
      UI.windows = r.windows || [];
      if (UI.windows.length && !UI.windows.some(function (w) { return w.id === UI.win; })) UI.win = UI.windows[0].id;
      paint();
    }).catch(C.fail);
  }

  function start() {
    var body = { mode: UI.mode, target: UI.target === "window" ? { kind: "window", id: UI.win } : { kind: "screen" },
      model: V.model, keep_recording: UI.keep };
    var go = function (confirmed) { body.confirmed = confirmed; return call("POST", "/api/eyes/start", body).catch(function () {}); };
    if (UI.keep) {
      C.askConfirm({ title: "Keep a recording?", message: "Pictures of your screen will be saved on this computer, in Trigami's settings folder, until you delete them. Nothing is saved unless you say yes here.",
        confirmLabel: "Yes, keep pictures" }).then(function (ok) { if (ok) go(true); });
    } else go(false);
  }

  function cloudToggle(allow) {
    var send = function () { return call("POST", "/api/eyes/cloud", { allow: allow, confirmed: true }); };
    if (!allow) { send(); return; }
    C.askConfirm({ title: "Send your screen to a cloud model?", danger: true, confirmLabel: "Allow for this session",
      message: "Eyes would send pictures of your screen over the internet to the model you chose, and that may cost money. This stays on only until you close Trigami, and it stops after " + V.cloud_cap + " pictures. Only allow it if you trust that service with what is on your screen." })
      .then(function (ok) { if (ok) send(); });
  }

  function setupView() {
    var s = V.state;
    var kids = [];
    kids.push(h("p", { cls: "hint", text: "Eyes looks at your screen only while it is on, and only gives tips. It never clicks or types. Nothing is saved unless you turn on recordings." }));
    kids.push(field("What should it do?", "", h("div", { cls: "eyes-opts" },
      radio("eyes-mode", "coach", "Coach me (watch me work)", UI.mode === "coach", function (v) { UI.mode = v; paint(); }),
      radio("eyes-mode", "watch", "Watch the AI (an app or test Trigami runs)", UI.mode === "watch", function (v) { UI.mode = v; if (v === "watch") { UI.target = "window"; loadWindows(); } paint(); }))));
    var tgt = [radio("eyes-target", "screen", "The whole screen", UI.target === "screen", function (v) { UI.target = v; paint(); }),
      radio("eyes-target", "window", "One window", UI.target === "window", function (v) { UI.target = v; loadWindows(); })];
    var sel = null;
    if (UI.target === "window") {
      sel = h("select", { attrs: { "aria-label": "Window to watch" }, on: { change: function (e) { UI.win = Number(e.target.value); } } },
        UI.windows.map(function (w) { return h("option", { value: String(w.id), text: (w.process ? w.process + ": " : "") + w.title, selected: w.id === UI.win }); }));
      tgt.push(sel, h("button", { type: "button", cls: "link", text: "Refresh the list", on: { click: loadWindows } }));
    }
    kids.push(field("What should it see?", "", h("div", { cls: "eyes-opts" }, tgt)));
    var cur = (V.models || []).filter(function (m) { return m.name === V.model; })[0];
    var msel = h("select", { attrs: { "aria-label": "Model for Eyes" }, on: { change: function (e) { save({ model: e.target.value }); } } },
      (V.models || []).map(function (m) { return h("option", { value: m.name, selected: m.name === V.model, text: C.modelLabel(m.name) + (m.vision === "yes" ? "" : m.vision === "no" ? " (cannot see images)" : " (not marked as a vision model)") + (m.cloud ? " [cloud]" : "") }); }));
    kids.push(field("Model", "Eyes needs a model that can see images. A model on this computer keeps your screen on this computer.", msel));
    if (V.model_problem) kids.push(h("p", { cls: "eyes-problem", role: "alert", text: V.model_problem }));
    if (cur && cur.vision === "unknown") {
      kids.push(h("label", { cls: "eyes-radio" }, h("input", { type: "checkbox", on: { change: function (e) {
        var cfg = V.config; var list = (cfg.see_models || []).filter(function (n) { return n !== cur.name; });
        if (e.target.checked) list.push(cur.name); save({ see_models: list }); } } }), h("span", { text: "This model can see images" })));
    }
    if (cur && cur.cloud) {
      kids.push(h("label", { cls: "eyes-radio" }, h("input", { type: "checkbox", checked: V.cloud_allowed, on: { change: function (e) { cloudToggle(e.target.checked); e.target.checked = V.cloud_allowed; } } }),
        h("span", { text: "Allow sending my screen to this cloud model (this session only)" })));
    }
    kids.push(h("label", { cls: "eyes-radio" }, h("input", { type: "checkbox", checked: UI.keep, on: { change: function (e) { UI.keep = e.target.checked; } } }),
      h("span", { text: "Keep a recording of what it looks at (off)" })));
    kids.push(h("button", { type: "button", cls: "btn primary", text: "Start Eyes", disabled: !!V.model_problem || UI.busy || (UI.target === "window" && !UI.win), on: { click: start } }));
    kids.push(privateList());
    if (V.recordings) kids.push(h("p", { cls: "hint" }, V.recordings + " saved picture" + (V.recordings === 1 ? "" : "s") + ". ",
      h("button", { type: "button", cls: "link", text: "Delete recordings", on: { click: function () { call("DELETE", "/api/eyes/recordings"); } } })));
    return kids;
  }

  function privateList() {
    var ta = h("textarea", { rows: 3, attrs: { "aria-label": "Private list" }, value: (V.config.extra_deny || []).join("\n"), placeholder: "One program or word per line, for example: mybank.exe" });
    return h("details", { cls: "fold" }, h("summary", { text: "Windows Eyes never looks at" }),
      h("p", { cls: "hint", text: "Password managers and windows with sign-in, password or bank words in the title are always skipped. Add your own here. " + (V.limits[1] || "") }),
      ta, h("button", { type: "button", cls: "btn small", text: "Save the list", on: { click: function () {
        save({ extra_deny: ta.value.split("\n") }).then(function () { C.toast("Saved"); }); } } }));
  }

  function runView() {
    var s = V.state;
    var kids = [];
    kids.push(h("div", { cls: "row" },
      h("button", { type: "button", cls: "btn", text: s.paused ? "Resume (Pause key)" : "Pause (Pause key)", on: { click: pause } }),
      h("button", { type: "button", cls: "btn danger-soft", text: "Stop Eyes", on: { click: function () { call("POST", "/api/eyes/stop", {}); } } })));
    kids.push(h("p", { cls: "eyes-status", role: "status", text: s.status + (s.in_flight ? " ..." : "") }));
    kids.push(h("p", { cls: "hint", text: (s.mode === "watch" ? "Watching the AI" : "Coaching you") + " with " + C.modelLabel(s.model) + (s.cloud ? " (a cloud model)" : " on your side") +
      ". Pictures sent: " + s.frames_sent + (V.pause_key ? "." : ". The Pause key works inside Trigami only.") }));
    var list = h("ol", { cls: "eyes-tips", attrs: { "aria-label": "Tips" } });
    (s.suggestions || []).slice().reverse().forEach(function (t) {
      list.appendChild(h("li", null, h("span", { cls: "eyes-tip-time", text: t.at }), h("span", { cls: "eyes-tip-text", text: t.text })));
    });
    kids.push(list.children.length ? list : h("p", { cls: "hint", text: "Tips show up here when Eyes has something useful to say." }));
    return kids;
  }

  /* Source: the screen (Eyes, as before) or a camera. A camera does not need screen capture, so it works even where Eyes is unavailable. */
  function sourceView() {
    var disabled = camActive();
    function r(val, text) {
      return h("label", { cls: "eyes-radio" }, h("input", { type: "radio", name: "eyes-source", value: val, checked: UI.source === val, disabled: disabled,
        on: { change: function () { UI.source = val; paint(); } } }), h("span", { text: text }));
    }
    return field("What should it look at?", "", h("div", { cls: "eyes-opts" }, r("screen", "Screen"), r("webcam", "Webcam (this computer)"), r("phone", "Phone camera")));
  }

  function paint() {
    if (!panel || !V) return;
    paintLight();
    if (!UI.open) return;
    C.clear(panel);
    var head = h("div", { cls: "eyes-head" }, h("h2", { text: "Eyes" }),
      h("button", { type: "button", cls: "btn icon ghost", attrs: { "aria-label": "Close the Eyes panel" }, on: { click: toggle } }, h("span", { text: "×", attrs: { "aria-hidden": "true" } })));
    var body = h("div", { cls: "eyes-body" });
    var eyesRunning = !!(V.available && V.state && V.state.on);
    if (eyesRunning) {
      runView().forEach(function (k) { body.appendChild(k); });
      if (camActive()) cameraView().forEach(function (k) { body.appendChild(k); });
    } else {
      body.appendChild(sourceView());
      if (UI.source !== "screen") cameraView().forEach(function (k) { body.appendChild(k); });
      else if (!V.available) body.appendChild(h("p", { text: V.unavailable_reason }));
      else setupView().forEach(function (k) { body.appendChild(k); });
    }
    panel.appendChild(head); panel.appendChild(body);
  }

  window.TrigamiEyes = {
    init: function (helpers) {
      C = helpers; build(); refresh();
      /* closing or reloading the page lets go of the webcam, and the server is told (a page that owns no stream leaves the phone camera alone) */
      window.addEventListener("pagehide", function () { if (CAM.stream) { camStopLocal(); if (C.stopOnLeave) C.stopOnLeave(); } });
    },
    /* the server's view of the camera (state, the SSE event, the poll): the bar is app.js's, this keeps the panel and the stream honest */
    cameraSync: function (cam) {
      if (!C) return;
      cam = cam || {};
      var prevOn = !!(CAM.server && CAM.server.on), prevSrc = CAM.server && CAM.server.source;
      CAM.server = { on: !!cam.on, source: cam.source || "", frames: cam.frames, message: cam.message, mode: cam.mode };
      if (!cam.on && (CAM.stream || CAM.timer)) camStopLocal();   /* turned off elsewhere (another tab, the phone, the bar) */
      if (cam.on && !prevOn && !UI.open) { UI.source = cam.source === "phone" ? "phone" : cam.source === "webcam" ? "webcam" : UI.source; }
      camUpdate();
      if (UI.open && (prevOn !== !!cam.on || prevSrc !== (cam.source || ""))) paint();
    },
    cameraStop: function () { return camStop(); },
    onEvent: function (p) {
      if (!C) return;
      if (p && p.event === "suggestion" && V && p.suggestion) {
        V.state.suggestions = (V.state.suggestions || []).concat([p.suggestion]).slice(-50); paint();
        if (!UI.open) C.toast("Eyes: " + p.suggestion.text);
      } else refresh();
    }
  };
})();
