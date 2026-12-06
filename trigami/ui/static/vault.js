/* vault.js: a plug-in script, loaded before app.js (build 69, package B5; build 77 adds levels, switches, "Unlock everything" and "Recent sign-ins").
   Settings > Safety > "Saved logins". Plain words only. Everything that comes from the server reaches the page through textContent (the h() helper).
   A password or a one-time-code key is typed into a masked box, sent once, and the box and the variable are cleared at once, whatever the
   answer. The server never sends one back, so there is nothing to show: a saved password can only be replaced or deleted.
   From another device on the home network (status.via === "home") the page can lower use and turn things off, never widen them, and hides the
   password boxes unless the page came over https. The server enforces the same rules; this only keeps the page honest. */
(function (root) {
  "use strict";

  var TITLE = "Trigami - Saved logins and passwords";  // "password" in the window title makes Eyes (screen watching) pause itself

  var AT_COMPUTER = "Turn this on at the computer Trigami runs on.";
  var NEEDS_HTTPS = "Saved passwords can be sent from another device only over a secure (https) connection.";
  var ASK_LABEL = "How may Trigami use this login?";

  // The server sends the same words with the status; these are only the fallback if it ever does not.
  var LEVELS = [
    { id: "ask", label: "Ask me once per chat" },
    { id: "present", label: "Use without asking while I am here" },
    { id: "unattended", label: "Use without asking, even when nobody is watching" }
  ];
  var ACT_LABEL = "May also post, send, delete and download when nobody is watching";

  var STEPS = [
    "Type the web address of the sign-in page, for example https://accounts.example.com. Only secure (https) addresses can be saved.",
    "Type the user name (or email) you sign in with.",
    "Type the password. It is saved in Windows Credential Manager on this computer and cannot be shown again.",
    "If you also use an authenticator app for this site, you can paste its setup key in the last box. Leave it empty if you do not.",
    "Press Save login."
  ];

  var NOTICE = [
    "Trigami types the saved password into the page itself. The assistant is only told something like \"login: example.com (sam)\" and never sees the password or a one-time code.",
    "Each login works only on its exact web address, only over a secure connection, and never in a box that belongs to another website.",
    "Each login has its own setting, \"" + ASK_LABEL + "\". A new login starts on \"Ask me once per chat\": the first time in each chat that the assistant wants to use it, a card asks you.",
    "Every use is written to the activity record without the password. Saved logins are not used while desktop control is on or while a command Trigami started is still running. Your own browser, a visible Trigami window, runs where nobody is watching and Braveheart each have their own switch, and all of them start off.",
    "Windows lets someone who is signed in as you read these passwords in Credential Manager, as it does for any saved Windows password. A website sees what is typed into it. Keeping the password and the one-time-code key on the same computer removes the \"second\" in two-step sign-in. Keep the computer's clock set to automatic, or the code will be wrong."
  ];

  function reasonLine(st) {
    if (!st) return "";
    if (!st.available) return "Saved logins need Windows Credential Manager, which this computer does not have, so they cannot be turned on here.";
    if (st.desktop_control) return "Desktop control is on, so saved logins cannot be changed or used right now.";
    return "";
  }

  function isHome(st) { return !!st && st.via === "home"; }
  function secretsHidden(st) { return isHome(st) && !st.tls; }
  function rank(levels, id) { for (var i = 0; i < levels.length; i++) if (levels[i].id === id) return i; return 0; }

  /* The one confirmation for "Unlock everything": the question and every risk sentence the server sent. */
  function confirmText(switches) {
    return "Turn on all four? " + (switches || []).map(function (s) { return s.label + ": " + s.risk; }).join(" ");
  }

  var PATH_WORDS = { headless: "in Trigami's own hidden browser", visible: "in a visible Trigami window", ext: "in your own browser" };

  /* One plain sentence for a row of "Recent sign-ins". */
  function activityLine(r) {
    var who = r.login ? " " + r.login : "";
    var d = r.decision || "";
    var k = r.kind || "";
    var what;
    if (k === "vault_fill") what = d === "start" ? "Started signing in." : "Sign-in step: " + d + ".";
    else if (k === "vault_fill_result") what = d === "ok" ? "Signed in." : "Sign-in did not go through (" + d + ").";
    else if (k === "vault_after") what = d === "auto" ? "A step after signing in went ahead without asking (allowed for this login)."
      : "A step after signing in was " + (d === "allow" || d === "ok" ? "allowed" : "stopped (" + d + ")") + ".";
    else if (k.indexOf("vault_admin_") === 0) what = "Saved logins were changed (" + k.slice(12).replace(/_/g, " ") + (d === "deny" ? ", refused" : "") + (r.via === "home" ? ", from another device" : "") + ").";
    else what = "Saved-login activity (" + k.replace(/^vault_/, "").replace(/_/g, " ") + ").";
    var more = [];
    if (PATH_WORDS[r.path]) more.push(PATH_WORDS[r.path]);
    if (r.asked === "card") more.push("you were asked");
    else if (r.asked === "remembered") more.push("you had already said yes for this chat");
    else if (r.asked === "level") more.push("allowed by the login's setting");
    if (r.run_kind) more.push("run: " + r.run_kind);
    var when = String(r.time || "").replace("T", " ").replace(/\+00:00$/, " UTC");
    return (when ? when + ". " : "") + what + who + (more.length ? " (" + more.join("; ") + ")" : "");
  }

  function render(body, ctx) {
    var h = ctx.h;
    var box = h("section", { cls: "panel", attrs: { "data-setting": "safety.vault" } }, h("div", { cls: "panel-head" }, h("h2", { text: "Saved logins" })));
    var info = h("div"), list = h("div"), form = h("div"), extra = h("div");
    box.appendChild(info); box.appendChild(list); box.appendChild(form); box.appendChild(extra);
    body.appendChild(box);

    /* The "password" window title (Eyes pauses itself on it) is set only while this section is open on screen. Launch build (U7):
       Settings > Safety folds it to one row, so the title no longer changes just because the Safety tab is open. */
    var oldTitle = document.title, titled = false;
    function shownNow() { return !!box.isConnected && box.offsetParent !== null && !(box.closest && box.closest("details:not([open])")); }
    function syncTitle() {
      var want = shownNow();
      if (want && !titled) { oldTitle = document.title; document.title = TITLE; titled = true; }
      else if (!want && titled) { document.title = oldTitle; titled = false; }
    }
    function onToggle() { syncTitle(); }
    if (document.addEventListener) document.addEventListener("toggle", onToggle, true);
    var timer = setInterval(function () {
      syncTitle();
      if (!box.isConnected) { clearInterval(timer); if (document.removeEventListener) document.removeEventListener("toggle", onToggle, true); }
    }, 1000);

    function wipe() { info.textContent = ""; list.textContent = ""; form.textContent = ""; extra.textContent = ""; }
    function note(text) { wipe(); info.appendChild(h("p", { cls: "hint", text: text })); }
    function say(e) { ctx.toast((e && e.message) || "That did not work", true); }

    function load() {
      return ctx.api("GET", "/api/vault/status").then(function (st) {
        if (st.desktop_control && st.enabled) { note(reasonLine(st)); return null; }
        if (!st.enabled) return paintOff(st);
        return ctx.api("GET", "/api/vault/entries").then(function (r) { paintOn(st, r.entries || []); });
      }).catch(function () {
        note("Saved logins can only be managed at this computer's own screen, or from a device on your home network when Settings > Safety > Trust devices on my home network is on.");
      });
    }

    function paintOff(st) {
      wipe();
      info.appendChild(h("p", { text: "Off. The assistant cannot sign in to websites for you." }));
      var why = reasonLine(st);
      NOTICE.forEach(function (t) { info.appendChild(h("p", { cls: "hint", text: t })); });
      if (why) { info.appendChild(h("p", { cls: "hint", text: why })); return; }
      if (isHome(st)) { info.appendChild(h("p", { cls: "hint", text: AT_COMPUTER })); return; }
      var ack = h("input", { type: "checkbox" });
      var go = h("button", { type: "button", cls: "btn primary", text: "Turn saved logins on", on: { click: function () {
        if (!ack.checked) { ctx.toast("Turn on the switch to say you have read the notice.", true); return; }
        ctx.api("POST", "/api/vault/switch", { on: true, understood: true }).then(function () { ctx.toast("Saved logins are on."); return load(); }).catch(say);
      } } });
      form.appendChild(h("label", { cls: "row" }, ack, " I have read the notice above."));
      form.appendChild(h("div", { cls: "row" }, go));
    }

    function field(label, input, hint) {
      return h("label", { cls: "field" }, h("span", { text: label }), input, hint ? h("span", { cls: "hint", text: hint }) : null);
    }

    function paintOn(st, rows) {
      wipe();
      var why = reasonLine(st), locked = !!why, home = isHome(st), noSecrets = secretsHidden(st);
      var levels = (st.levels && st.levels.length) ? st.levels : LEVELS;
      var actLabel = st.act_label || ACT_LABEL;
      info.appendChild(h("p", { text: "On. " + (rows.length ? rows.length + " saved login(s)." : "No saved logins yet.") }));
      if (why) info.appendChild(h("p", { cls: "hint", text: why }));
      if (home) info.appendChild(h("p", { cls: "hint", text: "You are on another device on your home network. You can lower how a login is used, replace or delete it and turn settings off. Turning things on or widening use is done at the computer Trigami runs on." }));
      if (noSecrets) info.appendChild(h("p", { cls: "hint", text: NEEDS_HTTPS }));
      info.appendChild(h("p", { cls: "hint", text: "A saved password cannot be shown again, not even to you. You can replace it or delete the login." }));

      rows.forEach(function (r) {
        var line = h("div", { cls: "panel", attrs: { "data-login": r.id } },
          h("p", { text: r.ok ? (r.host + " (" + (r.label || r.username) + ")") : "A damaged saved login" }),
          r.ok ? h("p", { cls: "hint", text: "Address: " + r.address + ". User name: " + r.username + ". " + (r.has_totp ? "Has a one-time-code key. " : "") + "Saved " + (r.created || "") + "." }) : h("p", { cls: "hint", text: "It cannot be used. Delete it and save it again." }));
        if (r.ok) {
          var cur = { use: r.use || (r.always ? "present" : "ask"), act: !!r.act_unattended };
          var tickBox = h("div", { attrs: { "data-act": "1" } });
          var sel = h("select", { attrs: { "data-use": "1" }, disabled: locked });
          levels.forEach(function (lv) {
            var o = h("option", { text: lv.label });
            o.value = lv.id;
            if (home && rank(levels, lv.id) > rank(levels, cur.use)) o.disabled = true;   // a home device cannot raise a level
            sel.appendChild(o);
          });
          sel.value = cur.use;
          function syncTick() {
            tickBox.textContent = "";
            if (cur.use !== "unattended") return;   // the tick exists only for the top level
            var cb = h("input", { type: "checkbox", checked: cur.act, disabled: locked || (home && !cur.act), attrs: { "data-act-box": "1" }, on: { change: function () {
              var want = cb.checked;
              ctx.api("PUT", "/api/vault/entries/" + encodeURIComponent(r.id), { act_unattended: want }).then(function () { cur.act = want; ctx.toast(want ? "This login may now act when nobody is watching." : "This login will only sign in when nobody is watching."); syncTick(); })
                .catch(function (e) { cb.checked = !want; say(e); });
            } } });
            tickBox.appendChild(h("label", { cls: "switch-line" }, cb, h("span", { text: actLabel })));
            if (home && !cur.act) tickBox.appendChild(h("p", { cls: "hint", text: AT_COMPUTER }));
          }
          sel.addEventListener("change", function () {
            var want = sel.value;
            ctx.api("PUT", "/api/vault/entries/" + encodeURIComponent(r.id), { use: want }).then(function (out) {
              var e = (out && out.entry) || {};
              cur.use = e.use || want; cur.act = !!e.act_unattended;
              ctx.toast("Saved. " + (levels[rank(levels, cur.use)] || {}).label + ".");
              syncTick();
            }).catch(function (err) { sel.value = cur.use; say(err); });
          });
          line.appendChild(h("label", { cls: "field" }, h("span", { text: ASK_LABEL }), sel));
          line.appendChild(tickBox);
          syncTick();
        }
        if (r.ok && !noSecrets) {
          var pw = h("input", { type: "password", autocomplete: "new-password", placeholder: "New password" });
          var seed = h("input", { type: "password", autocomplete: "new-password", placeholder: "New one-time-code key" });
          var rep = h("button", { type: "button", cls: "btn", text: "Replace password", disabled: locked, on: { click: function () {
            var v = pw.value; pw.value = "";
            ctx.api("PUT", "/api/vault/entries/" + encodeURIComponent(r.id) + "/password", { password: v }).then(function () { ctx.toast("Password replaced."); }).catch(say);
            v = "";
          } } });
          var rseed = h("button", { type: "button", cls: "btn", text: "Replace code key", disabled: locked, on: { click: function () {
            var v = seed.value; seed.value = "";
            ctx.api("PUT", "/api/vault/entries/" + encodeURIComponent(r.id) + "/seed", { seed: v }).then(function () { ctx.toast("One-time-code key replaced."); return load(); }).catch(say);
            v = "";
          } } });
          line.appendChild(h("div", { cls: "row" }, pw, rep));
          line.appendChild(h("div", { cls: "row" }, seed, rseed));
        }
        var del = h("button", { type: "button", cls: "btn", text: "Delete", disabled: locked, on: { click: function () {
          ctx.api("DELETE", "/api/vault/entries/" + encodeURIComponent(r.id)).then(function () { ctx.toast("Deleted."); return load(); }).catch(say);
        } } });
        line.appendChild(h("div", { cls: "row" }, del));
        list.appendChild(line);
      });

      // the add form: plain numbered steps (not shown to a home device that came without https: it would send the password in the clear)
      if (!noSecrets) {
        form.appendChild(h("h3", { text: "Save a new login" }));
        var ol = h("ol");
        STEPS.forEach(function (t) { ol.appendChild(h("li", { text: t })); });
        form.appendChild(ol);
        var addr = h("input", { type: "text", placeholder: "https://accounts.example.com", autocomplete: "off" });
        var shown = h("p", { cls: "hint", text: "" });
        var user = h("input", { type: "text", autocomplete: "off" });
        var lab = h("input", { type: "text", autocomplete: "off", placeholder: "Optional name, for example Work" });
        var pass = h("input", { type: "password", autocomplete: "new-password" });
        var seed2 = h("input", { type: "password", autocomplete: "new-password", placeholder: "Optional" });
        addr.addEventListener("change", function () {
          if (!addr.value.trim()) { shown.textContent = ""; return; }
          ctx.api("POST", "/api/vault/preview", { address: addr.value }).then(function (r) { shown.textContent = r.ok ? "Will be saved for exactly: " + r.origin : r.error; }).catch(function () { shown.textContent = ""; });
        });
        var save = h("button", { type: "button", cls: "btn primary", text: "Save login", disabled: locked, on: { click: function () {
          var data = { address: addr.value, username: user.value, label: lab.value, password: pass.value, seed: seed2.value };
          pass.value = ""; seed2.value = "";  // cleared at once, whatever the answer
          ctx.api("POST", "/api/vault/entries", data).then(function () { data = null; addr.value = ""; user.value = ""; lab.value = ""; shown.textContent = ""; ctx.toast("Saved. It starts on \"Ask me once per chat\"."); return load(); }).catch(function (e) { data = null; say(e); });
          data = null;
        } } });
        form.appendChild(field("1. Web address", addr)); form.appendChild(shown);
        form.appendChild(field("2. User name", user));
        form.appendChild(field("Name for this login (optional)", lab));
        form.appendChild(field("3. Password", pass));
        form.appendChild(field("4. One-time-code key (optional)", seed2));
        form.appendChild(h("div", { cls: "row" }, save));
      }

      paintSwitches(st, locked, home);

      var off = h("button", { type: "button", cls: "btn", text: "Turn saved logins off", on: { click: function () {
        ctx.api("POST", "/api/vault/switch", { on: false }).then(function () { ctx.toast("Saved logins are off."); return load(); }).catch(say);
      } } });
      var all = h("button", { type: "button", cls: "btn", text: "Delete all saved logins", disabled: locked || home || !rows.length, on: { click: function () {
        ctx.api("DELETE", "/api/vault/entries").then(function (r) { ctx.toast("Removed " + r.removed + " saved login(s)."); return load(); }).catch(say);
      } } });
      extra.appendChild(h("div", { cls: "row" }, off, all));
      if (home) extra.appendChild(h("p", { cls: "hint", text: "Delete all saved logins: " + AT_COMPUTER }));

      paintActivity();
    }

    function paintSwitches(st, locked, home) {
      var wrap = h("div", { attrs: { "data-vault-switches": "1" } });
      wrap.appendChild(h("h3", { text: "Where saved logins may be used" }));
      wrap.appendChild(h("p", { cls: "hint", text: "All of these start off. Each one says what it risks." }));
      var sw = st.switches || [];
      sw.forEach(function (s) {
        var id = "vault-sw-" + s.key;
        var cb = h("input", { type: "checkbox", checked: !!s.on, disabled: locked || (home && !s.on), attrs: { id: id, "data-key": s.key } });
        cb.addEventListener("change", function () {
          var want = cb.checked;
          ctx.api("POST", "/api/vault/switches", { key: s.key, on: want }).then(function (out) { s.on = !!(out && out.on); cb.checked = s.on; ctx.toast(s.on ? "Turned on." : "Turned off."); }).catch(function (e) { cb.checked = !want; say(e); });
        });
        wrap.appendChild(h("label", { cls: "setting-row", for: id }, h("span", { cls: "lab", text: s.label }), h("span", { cls: "switch" }, cb, h("span", { cls: "track" }))));
        wrap.appendChild(h("p", { cls: "hint", text: s.risk }));
        if (home && !s.on) wrap.appendChild(h("p", { cls: "hint", text: AT_COMPUTER }));
      });
      var unlock = h("button", { type: "button", cls: "btn", text: "Unlock everything", disabled: locked || home, attrs: { "data-unlock": "1" } });
      var holder = h("div", { attrs: { "data-confirm-holder": "1" } });
      unlock.addEventListener("click", function () {
        holder.textContent = "";
        var yes = h("button", { type: "button", cls: "btn primary", text: "Yes, turn on all four", on: { click: function () {
          ctx.api("POST", "/api/vault/unlock-all", {}).then(function () { ctx.toast("All four are on."); return load(); }).catch(say);
        } } });
        var no = h("button", { type: "button", cls: "btn", text: "Cancel", on: { click: function () { holder.textContent = ""; } } });
        var card = h("div", { cls: "panel", attrs: { "data-confirm": "1", role: "alertdialog" } }, h("p", { cls: "confirm-text", text: confirmText(sw) }), h("div", { cls: "row" }, yes, no));
        holder.appendChild(card);
      });
      wrap.appendChild(h("div", { cls: "row" }, unlock));
      if (home) wrap.appendChild(h("p", { cls: "hint", text: "Unlock everything: " + AT_COMPUTER }));
      wrap.appendChild(holder);
      form.appendChild(wrap);
    }

    function paintActivity() {
      var wrap = h("div", { attrs: { "data-recent": "1" } });
      wrap.appendChild(h("h3", { text: "Recent sign-ins" }));
      var out = h("div");
      wrap.appendChild(out);
      extra.appendChild(wrap);
      ctx.api("GET", "/api/vault/activity?limit=50").then(function (r) {
        var rows = (r && r.rows) || [];
        if (!rows.length) { out.appendChild(h("p", { cls: "hint", text: "Nothing yet. Each sign-in Trigami does with a saved login will show here, without the password." })); return; }
        var ul = h("ul");
        rows.forEach(function (x) { ul.appendChild(h("li", { text: activityLine(x) })); });
        out.appendChild(ul);
      }).catch(function () { out.appendChild(h("p", { cls: "hint", text: "Recent sign-ins could not be loaded." })); });
    }

    load();
  }

  var api = { render: render, STEPS: STEPS, NOTICE: NOTICE, TITLE: TITLE, reasonLine: reasonLine, confirmText: confirmText, activityLine: activityLine,
              AT_COMPUTER: AT_COMPUTER, NEEDS_HTTPS: NEEDS_HTTPS, ASK_LABEL: ASK_LABEL, LEVELS: LEVELS, ACT_LABEL: ACT_LABEL };

  if (typeof window !== "undefined") {
    var T = root.Trigami = root.Trigami || {};
    ["settingsSections", "cardFooter", "composerMenu", "statusLine"].forEach(function (k) { if (!Array.isArray(T[k])) T[k] = []; });
    T.settingsSections.push({ tab: "safety", id: "vault", render: render });
    root.TrigamiVault = api;
  }
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})(typeof window !== "undefined" ? window : this);
