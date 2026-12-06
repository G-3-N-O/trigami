/* Trigami GUI: the end-of-run card in the chat, and Settings > Phone and alerts (build 44).
   Loaded before app.js, which calls TrigamiNotifyUI.init(helpers). Same rules as app.js: every piece of text,
   including everything the model wrote in the card, reaches the page through textContent (the h() helper). No
   markup strings are ever built here. The only things sent anywhere are same-origin /api/notify/* calls. */
(function () {
  "use strict";
  var C = null;

  function h() { return C.h.apply(null, arguments); }

  /* ================= the end-of-run card ================= */
  var CARD_STATES = { finished: "Finished", needs_you: "Finished, needs you", stopped: "Stopped", failed: "Failed" };
  var cardSeq = 0;

  function took(sec) {
    sec = Math.max(0, Math.round(Number(sec) || 0));
    if (!sec) return "";
    var m = Math.floor(sec / 60), s = sec % 60;
    return m ? m + " min " + s + " s" : s + " s";
  }
  function strList(v) { return Array.isArray(v) ? v.filter(function (x) { return typeof x === "string" && x.trim(); }).slice(0, 12) : []; }

  /* A step that is a shell command gets a copy button: "Run: python bot.py --login" copies the command part. */
  var CMD_PREFIX = /^\s*(?:run|type|enter|execute)\s*:\s*(\S[\s\S]*)$/i;
  var CMD_START = /^\s*(?:python|python3|py|pip|pip3|npm|npx|node|git|cd|uv|winget|curl|docker|cargo|go|dotnet|\.[\\/]|[\w.-]+\.(?:bat|cmd|ps1|sh)\b)/i;
  function commandOf(step) {
    var m = CMD_PREFIX.exec(step);
    if (m) return m[1].trim();
    return CMD_START.test(step) ? step.trim() : "";
  }
  /* build 76: works over plain http on the home network too (copy.js falls back to a selected text box) */
  function copyText(text) {
    var CP = window.TrigamiCopy;
    if (CP) { CP.copyText(text).then(function (ok) { if (ok) C.toast("Copied"); else C.toast("Select the text and copy it", true); }); return; }
    try { navigator.clipboard.writeText(text).then(function () { C.toast("Copied"); }, function () { C.toast("Select the text and copy it", true); }); }
    catch (e) { C.toast("Select the text and copy it", true); }
  }
  /* a captioned value with a Copy button; the plain-text fallback keeps the page usable when copy.js did not load */
  function copyValue(caption, value, buttonText, what) {
    var CP = window.TrigamiCopy;
    if (!CP) return h("div", {}, h("p", { cls: "hint", text: caption }), h("p", { cls: "nt-url", text: value }));
    return CP.valueRow(h, String(value), { label: caption, what: what, copyLabel: buttonText });
  }

  function card(c) {
    if (!c || typeof c !== "object" || Array.isArray(c)) return null;
    var state = CARD_STATES[c.state] ? c.state : "stopped";
    var label = typeof c.label === "string" && c.label.trim() ? c.label.trim().slice(0, 60) : CARD_STATES[state];
    var steps = strList(c.next_steps), verified = strList(c.verified), notVerified = strList(c.not_verified);
    var id = "rc" + (++cardSeq);
    var t = took(c.seconds);
    var node = h("section", { cls: "runcard rc-" + state, attrs: { role: "group", "aria-label": "End of run summary" } },
      h("div", { cls: "rc-head" },
        h("span", { cls: "rc-dot", attrs: { "aria-hidden": "true" } }),
        h("strong", { cls: "rc-label", text: label }),
        t ? h("span", { cls: "rc-time", text: "in " + t }) : null));
    if (steps.length) {
      var ol = h("ol", { cls: "rc-steps", attrs: { "aria-labelledby": id + "-n" } });
      steps.forEach(function (s, i) {
        var cb = h("input", { type: "checkbox", id: id + "-s" + i });  /* local only: never sent or saved */
        var cmd = commandOf(s);
        ol.appendChild(h("li", { cls: "rc-step" },
          cb,
          h("label", { for: id + "-s" + i, cls: "rc-step-text", text: s }),
          cmd ? h("button", { type: "button", cls: "btn small rc-copy", text: "Copy", attrs: { "aria-label": "Copy the command: " + cmd.slice(0, 60) }, on: { click: function () { copyText(cmd); } } }) : null));
      });
      node.appendChild(h("h3", { cls: "rc-h", id: id + "-n", text: "Your next steps" }));
      node.appendChild(ol);
    }
    function bullets(title, list, cls) {
      if (!list.length) return;
      node.appendChild(h("h3", { cls: "rc-h " + cls, text: title }));
      var ul = h("ul", { cls: "rc-list " + cls });
      list.forEach(function (s) { ul.appendChild(h("li", { text: s })); });
      node.appendChild(ul);
    }
    bullets("Done", strList(c.done), "rc-ok");   /* build 61 (9f): done, not done, left behind, then what was checked */
    bullets("Not done", strList(c.not_done), "rc-warn");
    bullets("Left behind", strList(c.left_behind), "rc-warn");
    bullets("Verified", verified, "rc-ok");
    bullets("Not verified", notVerified, "rc-warn");
    return node;
  }

  /* ================= web push (the same steps as the standalone /notify page) ================= */
  function keyBytes(b64) {
    var pad = "=".repeat((4 - b64.length % 4) % 4);
    var raw = atob((b64 + pad).replace(/-/g, "+").replace(/_/g, "/"));
    var out = new Uint8Array(raw.length);
    for (var i = 0; i < raw.length; i++) { out[i] = raw.charCodeAt(i); }
    return out;
  }
  function pushSupported() {
    return window.isSecureContext === true && "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
  }
  function isIos() { return /iPad|iPhone|iPod/.test(navigator.userAgent || "") || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1); }
  function isStandalone() { return window.navigator.standalone === true || !!(window.matchMedia && window.matchMedia("(display-mode: standalone)").matches); }

  function subscribe(label) {
    var reg;
    return Notification.requestPermission().then(function (perm) {
      if (perm !== "granted") { throw new Error("Notifications were not allowed. You can allow them in this browser's site settings."); }
      return navigator.serviceWorker.register("/sw.js");
    }).then(function () { return navigator.serviceWorker.ready; })
      .then(function (r) { reg = r; return C.api("GET", "/api/notify/vapid"); })
      .then(function (k) { return reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: keyBytes(k.key) }); })
      .then(function (sub) {
        var j = sub.toJSON();
        return C.api("POST", "/api/notify/devices", { endpoint: j.endpoint, keys: j.keys, label: label });
      });
  }

  /* ================= Settings > Phone and alerts ================= */
  var TOAST_KEY = "trigami.notice.toast";
  function toastsOn() { try { return window.localStorage.getItem(TOAST_KEY) !== "0"; } catch (e) { return true; } }
  function setToasts(on) { try { window.localStorage.setItem(TOAST_KEY, on ? "1" : "0"); } catch (e) { /* private mode */ } }

  function testButton(channel) {
    var b = h("button", { type: "button", cls: "btn small", text: "Test" });
    b.addEventListener("click", function () {
      b.disabled = true;
      C.api("POST", "/api/notify/test/" + channel, {}).then(function (r) { C.toast((r && r.message) || "Test sent"); })
        .catch(C.fail).then(function () { b.disabled = false; });
    });
    return b;
  }
  function chanPanel(title, sw, testBtn) {
    var head = h("div", { cls: "panel-head nt-head" }, h("h2", { text: title }), testBtn || null);
    return h("section", { cls: "panel nt-panel" }, head, sw ? sw.node : null);
  }
  function save(patch) {
    return C.api("POST", "/api/notify/settings", patch);
  }

  /* ================= Start tasks from Telegram (build 69) ================= */
  function intakePanel(host) {
    function draw(v) {
      C.clear(host);
      var sec = h("section", { cls: "panel nt-panel" }, h("div", { cls: "panel-head nt-head" }, h("h2", { text: "Start tasks from Telegram" })));
      sec.appendChild(C.hintP("Optional. Send a message to your Telegram bot and Trigami starts it as a task, the same as if you typed it here. It is off until you turn it on in this window. Only the phone you connected above can do it; messages from anyone else are ignored."));
      var steps = h("ol", { cls: "nt-steps" });
      ["Connect your phone and turn on \"Send approval questions to my phone\" in the Telegram box above. Questions that need your OK then come to your phone, and a question nobody answers counts as no.",
       "Turn on the switch below.",
       "On your phone, open the chat with your bot and write a task, for example: tidy up the notes folder.",
       "Trigami replies Started, then sends the answer when it is done, with a link to open it here.",
       "Other things you can send: /new followed by a task (a fresh chat), /status, /stop, /projects, and /use followed by a project name."
      ].forEach(function (t) { steps.appendChild(h("li", { text: t })); });
      sec.appendChild(steps);
      if (v.braveheart) sec.appendChild(h("p", { cls: "warnbox", text: "Braveheart is on. " + v.warning }));
      sec.appendChild(h("p", { cls: "hint", text: "Limits: at most " + v.per_hour + " tasks an hour from the phone, and messages up to " + v.max_chars + " characters. A task started from the phone cannot create, change or delete schedules." }));
      if (!v.available) sec.appendChild(h("p", { cls: "hint", text: v.reason }));
      var sw = C.switchRow("Let my phone start tasks", !!v.enabled, null, "notifications.telegram_tasks.enabled");
      sw.control.disabled = !v.available && !v.enabled;
      sw.control.addEventListener("change", function () {
        var want = sw.control.checked;
        function go() {
          return C.api("POST", "/api/telegram/intake", { enabled: want }).then(function (r) { C.toast(want ? "Your phone can now start tasks" : "Your phone can no longer start tasks"); draw(r); });
        }
        function undo(e) { sw.control.checked = !want; C.fail(e); }
        if (!want) { go().catch(undo); return; }
        var msg = "Anyone holding your connected phone could then start tasks on this computer." + (v.braveheart ? " " + v.warning : " Tasks follow your normal safety settings, and approval questions come to the phone first.");
        C.askConfirm({ title: "Let your phone start tasks?", message: msg, confirmLabel: "Turn on" }).then(function (ok) {
          if (!ok) { sw.control.checked = false; return; }
          go().catch(undo);
        });
      });
      sec.appendChild(sw.node);
      host.appendChild(sec);
    }
    return C.api("GET", "/api/telegram/intake").then(draw).catch(function (e) {
      C.clear(host);
      if (e && e.status === 403) host.appendChild(h("p", { cls: "hint", text: "Starting tasks from Telegram can only be turned on from this computer's own Trigami window." }));
    });
  }

  function panels(box) {
    return C.api("GET", "/api/notify/settings").then(function (v) {
      C.clear(box);
      var redraw = function () { return panels(box); };
      box.appendChild(h("h2", { cls: "group-title", text: "Alerts", attrs: { "data-setting": "notifications" } }));
      box.appendChild(C.pageIntro("Trigami tells you when a run ends or needs you. Run-end notifications are free. Pick where they go. Each channel has a Test button."));
      if (v.available === false) {
        box.appendChild(h("p", { cls: "warnbox", text: "This computer has no secure place to keep the push key and the email password, so web push and email are not available here. In-app notices still work." }));
      }

      /* Build 67: tell me when a lesson or skill waits for my OK (every channel below that is set up) */
      var wk = v.kinds || {};
      var wkSw = C.switchRow("Lessons or skills wait for my OK", wk.approval_waiting !== false, null, "notifications.approval_waiting");
      wkSw.control.addEventListener("change", function () {
        save({ kinds: { approval_waiting: wkSw.control.checked } }).then(function () { C.toast(wkSw.control.checked ? "You will be told when something waits for your OK" : "No notice when something waits for your OK"); })
          .catch(function (e) { wkSw.control.checked = !wkSw.control.checked; C.fail(e); });
      });
      var pk = chanPanel("When something waits for you", wkSw, null);
      pk.appendChild(C.hintP("Sends one short notice, such as 2 lessons wait for your OK, to the places set up below. It never shows the lesson or skill itself, and it sends at most one notice every 10 minutes."));
      box.appendChild(pk);

      /* Build 79: one notice the first time a job's limits are raised */
      var gjSw = C.switchRow("A job got more room", wk.job_grew !== false, null, "notifications.job_grew");
      gjSw.control.addEventListener("change", function () {
        save({ kinds: { job_grew: gjSw.control.checked } }).then(function () { C.toast(gjSw.control.checked ? "You will be told when a job gets more room" : "No notice when a job gets more room"); })
          .catch(function (e) { gjSw.control.checked = !gjSw.control.checked; C.fail(e); });
      });
      var pg = chanPanel("When a job gets more room", gjSw, null);
      pg.appendChild(C.hintP("Sends one short notice the first time a running job's step and time limits are raised because its milestones are passing. It never shows the job's text."));
      box.appendChild(pg);

      /* In-app */
      var inapp = C.switchRow("Show a message in Trigami when a run ends or needs you", toastsOn(), null, "notifications.inapp");
      inapp.control.addEventListener("change", function () { setToasts(inapp.control.checked); C.toast(inapp.control.checked ? "In-app messages are on" : "In-app messages are off"); });
      var tIn = h("button", { type: "button", cls: "btn small", text: "Test", on: { click: function () { if (toastsOn()) C.toast("Test: this is how a notice looks"); else C.toast("In-app messages are off on this device", true); } } });
      var p1 = chanPanel("In Trigami", inapp, tIn);
      p1.appendChild(C.hintP("The unread dot and Done, needs you in your chat list always work. This switch only controls the pop-up message on this browser."));
      box.appendChild(p1);

      /* Web push */
      var wp = v.webpush || {};
      var wpSw = C.switchRow("Send to phones and browsers I have added", wp.enabled !== false, null, "notifications.webpush");
      wpSw.control.addEventListener("change", function () { save({ webpush: { enabled: wpSw.control.checked } }).then(function () { C.toast(wpSw.control.checked ? "Web push is on" : "Web push is off"); }).catch(C.fail); });
      var p2 = chanPanel("Web push (phone or browser)", wpSw, testButton("webpush"));
      p2.appendChild(C.hintP("Works even when Trigami is closed on the phone. The message is encrypted and only says the run's title and where to open it. It travels through Google's, Apple's or Mozilla's push service."));
      var msg = h("p", { cls: "hint", attrs: { role: "status" } });
      var go = h("button", { type: "button", cls: "btn primary", text: "Notify me on this phone/browser" });
      if (isIos() && !isStandalone()) {
        msg.textContent = "On iPhone, add Trigami to your Home Screen first (Share, then Add to Home Screen) and open it from the icon. Then come back here.";
      } else if (!pushSupported()) {
        go.disabled = true;
        msg.textContent = "This browser cannot show notifications on this address. Push needs a secure (https) address, or localhost on this computer.";
      }
      go.addEventListener("click", function () {
        go.disabled = true; msg.textContent = "Asking your browser...";
        subscribe(isIos() ? "My iPhone" : "This browser").then(function () { C.toast("Done. This device will get Trigami notifications."); return redraw(); })
          .catch(function (e) { msg.textContent = (e && e.message) || "That did not work."; go.disabled = false; });
      });
      var tr = v.trusted || {};
      if (tr.line) {   /* "No trusted address needed" is normal, not an error: say what to do next */
        var calm = !!tr.url || /^No trusted address needed/.test(tr.line);
        p2.appendChild(h("p", { cls: calm ? "hint nt-note" : "warnbox", text: tr.line + (!tr.url && calm ? " To get alerts on a phone, use ntfy or Telegram below (they need no address), or open Trigami on the phone first." : "") }));
      }
      if (tr.url) {
        p2.appendChild(h("p", { cls: "hint", text: "On your phone, use the trusted address: phones refuse push on a certificate Trigami made itself. Open " + tr.url + "/notify on the phone (pair it first with the QR code under Open on your phone)." }));
        p2.appendChild(h("div", { cls: "row" }, h("button", { type: "button", cls: "btn small", text: "Copy " + tr.url + "/notify", on: { click: function () { copyText(tr.url + "/notify"); } } })));
      }
      p2.appendChild(h("div", { cls: "row" }, go));
      p2.appendChild(msg);
      var devs = wp.devices || [];
      if (devs.length) {
        var ul = h("ul", { cls: "nt-devices", attrs: { "aria-label": "Devices that get notifications" } });
        devs.forEach(function (d) {
          ul.appendChild(h("li", null, h("span", { text: String(d.label || "Device") }),
            h("button", { type: "button", cls: "btn small deny", text: "Remove device", attrs: { "aria-label": "Remove device " + String(d.label || "") },
              on: { click: function () { C.api("DELETE", "/api/notify/devices/" + encodeURIComponent(d.id)).then(function () { C.toast("Removed"); return redraw(); }).catch(C.fail); } } })));
        });
        p2.appendChild(ul);
      } else {
        p2.appendChild(C.hintP("No device added yet."));
      }
      box.appendChild(p2);

      /* ntfy */
      var nt = v.ntfy || {};
      var ntSw = C.switchRow("Send to ntfy", !!nt.enabled, null, "notifications.ntfy");
      ntSw.control.addEventListener("change", function () { save({ ntfy: { enabled: ntSw.control.checked } }).then(function () { return redraw(); }).catch(C.fail); });
      var p3 = chanPanel("ntfy (a free notification app)", ntSw, nt.enabled ? testButton("ntfy") : null);
      p3.appendChild(C.hintP(nt.note || "ntfy.sh is a public service: anyone who knows your topic name can read what is sent to it. Trigami uses a long random topic and sends only a short title."));
      if (nt.enabled && nt.topic) {
        /* Build 69 (item 83): numbered steps a person can follow with the phone in hand. The Test button that step 5 names is in this panel's header. */
        var steps = h("ol", { cls: "nt-steps" });
        ["Install the ntfy app on your phone (free, from Google Play or the App Store).",
         "In the app, tap the + button.",
         "Paste the topic name shown below.",
         "Leave \"Use another server\" turned off, then tap Subscribe.",
         "Press Test here, next to the switch above. A notice should arrive within a few seconds."].forEach(function (t) { steps.appendChild(h("li", { text: t })); });
        p3.appendChild(steps);
        /* build 76 (item 170): each value is one selectable piece with its own Copy button, and keeps working over plain http on the home network */
        p3.appendChild(copyValue("Topic name:", nt.topic, "Copy topic name", "the topic name"));
        if (nt.qr) {
          p3.appendChild(h("img", { cls: "qr", src: nt.qr, alt: "QR code that opens the ntfy app on this topic", attrs: { width: "200", height: "200" } }));
          p3.appendChild(h("p", { cls: "hint", text: "On an Android phone with the ntfy app installed, scanning this code opens the app and subscribes. It does not work on an iPhone: use the steps above." }));
        }
        p3.appendChild(copyValue("Web address, if the code does not work:", nt.url || nt.topic, "Copy address", "the address"));
        p3.appendChild(h("div", { cls: "row" },
          h("button", { type: "button", cls: "btn small", text: "Make a new topic", on: { click: function () {
            C.askConfirm({ title: "Make a new topic?", message: "The old topic stops working. You will need to subscribe to the new one on your phone.", confirmLabel: "Make new topic" }).then(function (ok) {
              if (ok) save({ ntfy: { regenerate: true } }).then(redraw).catch(C.fail);
            });
          } } })));
      }
      box.appendChild(p3);

      /* Telegram: one panel, set up and switched on in the same place (app.js secPhone, passed in as C.telegram) */
      var tgHost = h("div", { attrs: { "data-setting": "notifications.telegram" } });
      box.appendChild(tgHost);
      var tgDone = C.telegram ? C.telegram(tgHost) : null;
      /* Build 69: start tasks from the paired Telegram chat (a switch that only works at this computer's own window) */
      var tkHost = h("div", { attrs: { "data-setting": "notifications.telegram_tasks" } });
      box.appendChild(tkHost);
      intakePanel(tkHost);

      /* Email */
      var em = v.email || {};
      var emSw = C.switchRow("Send email", !!em.enabled, null, "notifications.email");
      var host = h("input", { type: "text", id: "nt-host", value: em.host || "", maxLength: 200, attrs: { autocomplete: "off", spellcheck: "false", placeholder: "smtp.example.com" } });
      var port = h("input", { type: "number", id: "nt-port", value: String(em.port || 587), min: "1", max: "65535" });
      var sec = C.selectField("Security", "nt-sec", [["starttls", "STARTTLS (usually port 587)"], ["ssl", "SSL (port 465)"], ["none", "None (no sign-in allowed)"]],
        Number(em.port) === 465 ? "ssl" : em.starttls ? "starttls" : "none", null, null);
      var user = h("input", { type: "text", id: "nt-user", value: em.user || "", maxLength: 200, attrs: { autocomplete: "off", spellcheck: "false" } });
      var from = h("input", { type: "email", id: "nt-from", value: em.from || "", maxLength: 200, attrs: { autocomplete: "off" } });
      var to = h("input", { type: "email", id: "nt-to", value: em.to || "", maxLength: 200, attrs: { autocomplete: "off" } });
      /* write-only: the saved password is never sent back, so this box is always empty */
      var pw = h("input", { type: "password", id: "nt-pw", value: "", maxLength: 500, attrs: { autocomplete: "new-password", placeholder: em.password_set ? "Saved. Type a new one to replace it" : "" } });
      var p5 = chanPanel("Email", emSw, testButton("email"));
      p5.appendChild(C.hintP("Uses your own mail server (SMTP). The password is kept in this computer's secure store and is never shown again."));
      p5.appendChild(C.field("Server", host)); p5.appendChild(C.field("Port", port)); p5.appendChild(sec.node);
      p5.appendChild(C.field("User name (leave empty if none)", user)); p5.appendChild(C.field("Password", pw));
      p5.appendChild(C.field("From address", from)); p5.appendChild(C.field("To address", to));
      var emErr = h("p", { cls: "status-bad", attrs: { role: "alert" } });
      function saveEmail(enabledOnly) {
        var mode = sec.control.value, p = Number(port.value);
        if (mode === "ssl" && p !== 465) { p = 465; port.value = "465"; }
        var body = { enabled: emSw.control.checked };
        if (!enabledOnly) {
          body.host = host.value; body.port = p; body.starttls = mode === "starttls"; body.user = user.value; body.from = from.value; body.to = to.value;
          if (pw.value) body.password = pw.value;
        }
        emErr.textContent = "";
        return save({ email: body }).then(function () { pw.value = ""; return redraw(); }).catch(function (e) { emErr.textContent = e.message; });
      }
      emSw.control.addEventListener("change", function () { saveEmail(true); });
      p5.appendChild(h("div", { cls: "row" }, h("button", { type: "button", cls: "btn primary", text: "Save email settings", on: { click: function () { saveEmail(false).then(function () { if (!emErr.textContent) C.toast("Saved"); }); } } }),
        em.password_set ? h("button", { type: "button", cls: "btn small", text: "Forget saved password", on: { click: function () { save({ email: { password: "" } }).then(redraw).catch(C.fail); } } }) : null));
      p5.appendChild(emErr);
      box.appendChild(p5);
      return tgDone;
    }).catch(function (e) {
      C.clear(box);
      box.appendChild(C.pageIntro("Trigami tells you when a run ends or needs you."));
      box.appendChild(h("p", { cls: "warnbox", text: e && e.status === 403 ? "Notification settings can only be changed from this computer's own Trigami window. To add this phone, open the Notify me page: /notify" : (e && e.message) || "Could not load notification settings." }));
      if (e && e.status === 403) box.appendChild(h("p", {}, h("a", { attrs: { href: "/notify" }, text: "Open the Notify me page" })));
      if (C.telegram) return C.telegram(box);
    });
  }

  window.TrigamiNotifyUI = {
    init: function (helpers) { C = helpers; },
    card: card,
    settings: panels,
    commandOf: commandOf,
    toastsOn: toastsOn
  };
})();
