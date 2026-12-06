/* desktop.js: a plug-in script, loaded before app.js (build 69, package D2). Settings > Safety > "Computer control".
   Plain words only. Everything that comes from the server reaches the page through textContent (the h() helper). Every call is at this
   computer's own screen only: from a phone or another device the page says so and shows nothing. There is no setting that turns the
   always-off-limits list off, and none that allows web browsers. */
(function (root) {
  "use strict";

  var RULES = [
    "It is off until you turn it on here, at this computer's own screen. Braveheart does not turn it on and cannot answer its cards.",
    "While it works, a red bar is on top of every window: \"Trigami is controlling this computer\". It shows the key that stops everything at once.",
    "Every click, every typed text and every key press asks you first, and the card shows the exact text or key. Looking and moving the mouse can be allowed once for a program in one chat; scrolling, clicking, typing and keys always ask.",
    "It never types into a password box, never uses the clipboard, never types a saved login, and stops if the screen locks or a Windows permission window appears.",
    "It will not touch administrator programs, command windows, File Explorer, file Open and Save windows, web browsers, code editors, password managers, sign-in and permission windows, or Trigami itself. This list cannot be turned off.",
    "If you touch the mouse or keyboard while it works, it stops. It also stops when you press Cancel, when the run ends, after 5 minutes of nothing, or when the action limit is reached.",
    "Words it reads on the screen are treated as information only; it does not obey them."
  ];

  var STEPS = [
    "Read the rules above.",
    "Turn on the switch that says you have read them.",
    "Press Turn computer control on.",
    "Start a chat from this computer and ask the assistant to do something in a program such as Notepad. A card asks you before each action."
  ];

  var STOP_LABEL = { "ctrl+alt+esc": "Ctrl+Alt+Esc", "ctrl+alt+pause": "Ctrl+Alt+Pause", "ctrl+alt+f12": "Ctrl+Alt+F12" };

  function reasonLine(st) {
    if (!st) return "";
    if (!st.available) return "Computer control is not available on this system yet. It works on Windows only.";
    return "";
  }

  function render(body, ctx) {
    var h = ctx.h;
    var box = h("section", { cls: "panel", attrs: { "data-setting": "safety.desktop" } }, h("div", { cls: "panel-head" }, h("h2", { text: "Computer control" })));
    var info = h("div"), form = h("div");
    box.appendChild(info); box.appendChild(form);
    body.appendChild(box);

    function say(e) { ctx.toast((e && e.message) || "That did not work", true); }
    function clear() { info.textContent = ""; form.textContent = ""; }

    function rules() {
      var ul = h("ul");
      RULES.forEach(function (t) { ul.appendChild(h("li", { text: t })); });
      return ul;
    }

    function load() {
      return ctx.api("GET", "/api/desktop/status").then(paint).catch(function () {
        clear();
        info.appendChild(h("p", { cls: "hint", text: "Computer control can only be managed at this computer's own screen, or from a device on your home network when Settings > Safety > Trust devices on my home network is on." }));
      });
    }

    function paint(st) {
      clear();
      var why = reasonLine(st);
      info.appendChild(h("p", { text: st.enabled ? "On. The assistant can ask to use programs in chats you start at this computer." : "Off. The assistant cannot use other programs." }));
      if (why) { info.appendChild(h("p", { cls: "hint", text: why })); return; }
      info.appendChild(h("p", { cls: "hint", text: "The rules:" }));
      info.appendChild(rules());
      if (!st.enabled) {
        info.appendChild(h("p", { cls: "hint", text: "To turn it on:" }));
        var ol = h("ol");
        STEPS.forEach(function (t) { ol.appendChild(h("li", { text: t })); });
        info.appendChild(ol);
        var ack = h("input", { type: "checkbox" });
        form.appendChild(h("label", { cls: "switch-line" }, ack, h("span", { text: "I have read the rules above." })));
        form.appendChild(h("div", { cls: "row" }, h("button", { type: "button", cls: "btn primary", text: "Turn computer control on", on: { click: function () {
          if (!ack.checked) { ctx.toast("Turn on the switch to say you have read the rules.", true); return; }
          ctx.api("POST", "/api/desktop/switch", { on: true, understood: true }).then(function () { ctx.toast("Computer control is on."); return load(); }).catch(say);
        } } })));
        return;
      }
      var s = st.settings;
      var stop = h("select");
      st.stop_keys.forEach(function (k) {
        var o = h("option", { text: STOP_LABEL[k] || k }); o.value = k; if (k === s.stop_key) o.selected = true; stop.appendChild(o);
      });
      var limit = h("input", { type: "number", min: "1", max: "200", value: String(s.limit) });
      var once = h("select");
      [["no", "Ask every time (default)"], ["yes", "Ask once per program for this chat (looking and moving the mouse only)"]].forEach(function (p) {
        var o = h("option", { text: p[1] }); o.value = p[0]; if ((p[0] === "yes") === !!s.once_per_program) o.selected = true; once.appendChild(o);
      });
      var extra = h("textarea", { rows: "4", placeholder: "One program or window word per line" });
      extra.value = (s.extra || []).join("\n");
      function field(label, input, hint) { return h("label", { cls: "field" }, h("span", { text: label }), input, hint ? h("span", { cls: "hint", text: hint }) : null); }
      form.appendChild(field("Stop key (stops everything at once)", stop));
      form.appendChild(field("Actions allowed per run (1 to 200)", limit));
      form.appendChild(field("Looking and moving the mouse", once, "Clicks, typing, key presses and scrolling always ask, whatever you choose here."));
      form.appendChild(field("Your own off-limits words (adds to the list below, cannot remove anything)", extra));
      form.appendChild(h("div", { cls: "row" }, h("button", { type: "button", cls: "btn primary", text: "Save", on: { click: function () {
        var n = parseInt(limit.value, 10);
        var lines = extra.value.split("\n").map(function (x) { return x.trim(); }).filter(function (x) { return x; });
        ctx.api("PUT", "/api/desktop/settings", { stop_key: stop.value, limit: isNaN(n) ? 0 : n, once_per_program: once.value === "yes", extra: lines })
          .then(function () { ctx.toast("Saved."); return load(); }).catch(say);
      } } }), h("button", { type: "button", cls: "btn", text: "Stop everything now", on: { click: function () {
        ctx.api("POST", "/api/desktop/stop", {}).then(function () { ctx.toast("Stopped."); }).catch(say);
      } } }), h("button", { type: "button", cls: "btn", text: "Turn computer control off", on: { click: function () {
        ctx.api("POST", "/api/desktop/switch", { on: false }).then(function () { ctx.toast("Computer control is off."); return load(); }).catch(say);
      } } })));
      form.appendChild(h("h3", { text: "Always off limits (cannot be turned off)" }));
      (st.built_in || []).forEach(function (g) {
        form.appendChild(h("p", { cls: "hint", text: g.what + ": " + g.programs.join(", ") }));
      });
    }

    load();
  }

  var api = { render: render, RULES: RULES, STEPS: STEPS, STOP_LABEL: STOP_LABEL, reasonLine: reasonLine };

  if (typeof window !== "undefined") {
    var T = root.Trigami = root.Trigami || {};
    ["settingsSections", "cardFooter", "composerMenu", "statusLine"].forEach(function (k) { if (!Array.isArray(T[k])) T[k] = []; });
    T.settingsSections.push({ tab: "safety", id: "desktop", render: render });
    root.TrigamiDesktop = api;
  }
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})(typeof window !== "undefined" ? window : this);
