/* The Wisdom screen (build 61, item 11): the lessons the assistant saved after a fix worked, so it does not repeat a mistake.
   app.js hands this file its small toolkit (api, h, clear, switchRow, toast). Text is always set with textContent (the h helper
   does that), never as HTML: a lesson is model-written text.
   Build 64 (Wisdom 2) adds: pins, who verified a lesson, the Changes tab with Undo, the "right on the first try" number, the settings,
   packs, and the chat-side helpers (the /wisdom and /remember commands, thumbs and Save correction) under TrigamiWisdom.chat. */
(function () {
  "use strict";

  /* build 63 preview: plain words for where a lesson applies */
  function scopeText(scope, projectKey) {
    scope = String(scope || "global");
    if (scope === "global") return "every project";
    if (scope.indexOf("project:") === 0) return projectKey && scope === "project:" + projectKey ? "this project" : "another project";
    if (scope.indexOf("machine:") === 0) return "machine " + scope.slice(8);
    return scope;
  }

  /* who gave the OK, in plain words */
  var VERIFIED_BY = { user: "verified by you", phone: "verified by your phone", test: "verified by test", retry: "verified by retry",
    "all-setting": "approved by the All setting", migrated: "verified before this update", home: "approved from your home network" };
  function verifiedText(x) {
    if (x.source === "builtin") return "";
    return VERIFIED_BY[x.verified_by] || "";
  }

  function capitalize(s) { s = String(s || ""); return s.charAt(0).toUpperCase() + s.slice(1); }

  function sizeText(n) {
    n = Number(n) || 0;
    if (n < 1024) return n + " bytes";
    if (n < 1024 * 1024) return Math.round(n / 1024) + " KB";
    return (Math.round(n / 1024 / 104.8576) / 10) + " MB";
  }

  function whenText(sec) {
    var d = new Date(Number(sec) * 1000);
    return isNaN(d.getTime()) ? "" : d.toLocaleString();
  }

  function shareText(s, label) {
    if (!s || !s.runs) return "";
    return Math.round(s.share * 100) + "% of " + s.runs + " task" + (s.runs === 1 ? "" : "s") + " in the last " + label;
  }

  function download(name, text) {
    var blob = new Blob([text], { type: "application/json" });
    var a = document.createElement("a");
    a.href = URL.createObjectURL(blob); a.download = name;
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(function () { URL.revokeObjectURL(a.href); }, 2000);
  }

  /* build 67 (item D): the Wisdom settings, built once and used by Settings > Wisdom and memory (idp keeps the ids apart). The Wisdom
     page itself no longer draws them (UI review 4); it only shows a status line and a button that opens that tab.
     hooks: { fail(e), after() (called after a saved choice), settingKey (data-setting of the "other devices" switch), enableKey }.
     Returns the pieces so a caller can place them: enableRow + enableHint (Use Wisdom), autoField (approve its own lessons), capField +
     sizeLine (Lessons to keep), remoteRow + remoteHint (approve from other devices), node (all of them in that order), and apply(list payload). */
  function lessonSettings(ctx, idp, hooks) {
    var h = ctx.h, api = ctx.api;
    var esw = ctx.switchRow("Use Wisdom", true, null, hooks.enableKey || "wisdom.enabled");
    esw.control.addEventListener("change", function () {
      var want = esw.control.checked;
      api("POST", "/api/wisdom/enable", { enabled: want }).then(function () { return hooks.after ? hooks.after() : null; })
        .catch(function (e) { esw.control.checked = !want; hooks.fail(e); });
    });
    var enableHint = h("p", { cls: "hint", text: "On by default. Turn it off and nothing is looked up or saved; your lessons stay. Nothing is saved in Private mode." });
    var autoSel = h("select", { id: idp + "auto", attrs: { "aria-label": "Let Trigami approve its own lessons" } });
    [["off", "Off"], ["safe", "Safe ones only"], ["all", "All"]].forEach(function (o) { autoSel.appendChild(h("option", { value: o[0], text: o[1] })); });
    autoSel.addEventListener("change", function () {
      var want = autoSel.value, was = autoSel.dataset.was || "safe";
      api("POST", "/api/wisdom/settings", { auto_approve: want }).then(function () { return hooks.after ? hooks.after() : null; })
        .catch(function (e) { autoSel.value = was; hooks.fail(e); });
    });
    var autoField = h("div", { cls: "field" }, h("label", { cls: "lab", for: idp + "auto", text: "Let Trigami approve its own lessons" }), autoSel,
      h("span", { cls: "hint", text: "Off: every lesson waits for you. Safe ones only: a lesson is approved by itself only after a fix that a test or a retry proved, in a task that read nothing from the web or another computer. All: any lesson that passed the safety checks. Each one is listed under Changes, where you can undo it." }));
    var capSel = h("select", { id: idp + "cap", attrs: { "aria-label": "How many lessons to keep" } });
    [2000, 10000, 50000].forEach(function (n) { capSel.appendChild(h("option", { value: String(n), text: n.toLocaleString() })); });
    capSel.addEventListener("change", function () {
      var was = capSel.dataset.was || "2000";
      api("POST", "/api/wisdom/settings", { size_cap: Number(capSel.value) }).then(function () { return hooks.after ? hooks.after() : null; })
        .catch(function (e) { capSel.value = was; hooks.fail(e); });
    });
    var sizeLine = h("p", { cls: "hint" });
    var capField = h("div", { cls: "field", attrs: hooks.capKey ? { "data-setting": hooks.capKey } : {} }, h("label", { cls: "lab", for: idp + "cap", text: "Lessons to keep" }), capSel,
      h("span", { cls: "hint", text: "When there are more, the least helpful are archived (never deleted)." }));
    var rsw = ctx.switchRow("Allow approving lessons from other devices", false, null, hooks.settingKey || "wisdom.remote_approve");
    rsw.control.addEventListener("change", function () {
      var want = rsw.control.checked;
      api("POST", "/api/wisdom/remote-approve", { enabled: want }).then(function () { return hooks.after ? hooks.after() : null; })
        .catch(function (e) { rsw.control.checked = !want; hooks.fail(e); });
    });
    var remoteHint = h("p", { cls: "hint", text: "Off by default. When on, a lesson can be approved from another device (a remote page or your phone's page) only after you tap Approve on your paired phone, which shows what is being approved. It can only be switched on from this computer's own screen." });
    var lockNote = h("p", { cls: "hint", hidden: true });
    var node = h("div", { cls: "wisdom-settings" }, esw.node, enableHint, autoField, capField, sizeLine, rsw.node, remoteHint, lockNote);
    function apply(r) {
      var st = (r && r.settings) || {};
      esw.control.checked = !!(r && r.enabled);
      rsw.control.checked = !!(r && r.allow_remote_approve);
      autoSel.value = st.auto_approve || "safe"; autoSel.dataset.was = autoSel.value;
      capSel.value = String(st.size_cap || 2000); capSel.dataset.was = capSel.value;
      autoSel.disabled = !!(r && r.remote);
      capSel.disabled = !!(r && r.remote);
      sizeLine.textContent = r && r.size_bytes != null ? "Wisdom takes up " + sizeText(r.size_bytes) + " on disk." : "";
      lockNote.hidden = !(r && r.remote);
      lockNote.textContent = r && r.remote ? "These two settings can only be changed from this computer's own screen, or from a device on your home network when Settings > Safety > Trust devices on my home network is on." : "";
    }
    return { autoSel: autoSel, autoField: autoField, capField: capField, sizeLine: sizeLine, enableRow: esw.node, enableHint: enableHint, remoteRow: rsw.node, remoteHint: remoteHint, node: node, apply: apply };
  }

  /* One message about a refused or failed action, drawn next to the list where the button was pressed (not in a settings box far above).
     When the server sends `goto` (a Settings tab id) there is one button that opens that tab: say what to do, then one button. */
  var GOTO_WORDS = { phone: "Open Phone and alerts", safety: "Open Safety", memory: "Open Wisdom and memory", connections: "Open Connections", general: "Open General", advanced: "Open Advanced", about: "Open About" };
  function problem(ctx, box, e) {
    var h = ctx.h;
    while (box.firstChild) box.removeChild(box.firstChild);
    box.appendChild(h("span", { text: (e && e.message) || "Something went wrong" }));
    var g = e && e.data && typeof e.data.goto === "string" ? e.data.goto : "";
    if (g && GOTO_WORDS[g] && ctx.openSettings) {
      box.appendChild(h("button", { type: "button", cls: "btn small", text: GOTO_WORDS[g], on: { click: function () { ctx.openSettings(g); } } }));
    }
    box.hidden = false;
    if (box.scrollIntoView) box.scrollIntoView({ block: "nearest" });   /* on a phone the list can be long: the message must be in view */
  }

  /* build 67 (item D): Settings > Wisdom and memory > "Wisdom": all the Wisdom settings plus Draft skills, drawn by the shared code above.
     ctx: { api, h, clear, switchRow, openWisdom() }. Returns the section's node; it fills itself in. */
  function settingsSection(ctx) {
    var h = ctx.h;
    var err = h("div", { cls: "status-bad wisdom-problem", attrs: { role: "alert" }, hidden: true });
    var sec = h("section", { cls: "panel", attrs: { "data-setting": "memory.lessons" } }, h("h2", { text: "Wisdom" }),
      h("p", { cls: "hint", text: "Lessons are what the assistant learned after a fix worked; skills are saved how-tos. Open Wisdom to read them." }));
    function fail(e) { problem(ctx, err, e); }
    var ls = lessonSettings(ctx, "mem-wisdom-", { fail: fail, settingKey: "memory.lessons.remote_approve", enableKey: "memory.lessons.enabled", capKey: "memory.lessons.size_cap", after: function () { err.hidden = true; return load(); } });
    sec.appendChild(ls.node);
    if (window.TrigamiSkills && window.TrigamiSkills.draftSetting) {
      var dsHost = h("div");
      sec.appendChild(dsHost);
      ctx.api("GET", "/api/skills?archived=0").then(function (r) { dsHost.appendChild(window.TrigamiSkills.draftSetting(ctx, !!(r && r.remote), "mem-")); })
        .catch(function () { dsHost.appendChild(window.TrigamiSkills.draftSetting(ctx, false, "mem-")); });
    }
    sec.appendChild(h("div", { cls: "row" }, h("button", { type: "button", cls: "btn small", text: "Open Wisdom", on: { click: function () { if (ctx.openWisdom) ctx.openWisdom(); } } })));
    sec.appendChild(err);
    function load() {
      return ctx.api("GET", "/api/wisdom").then(function (r) {
        ls.apply(r);
      }).catch(function (e) { ls.autoSel.disabled = true; fail(e); });
    }
    load();
    return sec;
  }

  var wantTab = "";

  /* The Wisdom page (UI review 4 to 6): one status line, tabs (Waiting for your OK first when anything waits), the lessons, and
     "Export, import and tips" at the bottom. ctx: { api, h, clear, switchRow, toast, askConfirm, openSettings(tab) }. */
  function render(root, ctx) {
    var h = ctx.h, clear = ctx.clear, api = ctx.api;
    clear(root);
    root.appendChild(h("p", { cls: "hint page-intro", text: "Lessons and skills Trigami has learned. They are advice it reads when a task matches; they never change what it is allowed to do." }));
    var statusLine = h("p", { cls: "wisdom-status", attrs: { role: "status" } });
    var counts = h("p", { cls: "hint" });
    var firstTry = h("p", { cls: "hint wisdom-firsttry" });
    var sizeLine = h("p", { cls: "hint" });
    var err = h("div", { cls: "status-bad wisdom-problem", attrs: { role: "alert" }, hidden: true });
    var note = h("p", { cls: "hint", attrs: { role: "status" }, hidden: true });
    var remoteNow = false, held = [], skillsWait = [], maxBatch = 20, projectKey = "", view = "", data = null, changes = null, skillData = null;
    var packMode = false, chosen = {};
    if (window.TrigamiSkills && window.TrigamiSkills.wantsOpen && window.TrigamiSkills.wantsOpen()) view = "skills";
    if (wantTab) { view = wantTab === "learned" || wantTab === "lessons" ? "learned" : wantTab; wantTab = ""; }   /* Ctrl K and #wisdom/waiting can land on a tab */
    var q = h("input", { type: "search", id: "wisdom-q", placeholder: "Search lessons", autocomplete: "off", attrs: { "aria-label": "Search lessons" } });
    var exp = h("button", { type: "button", cls: "btn small", text: "Export list", on: { click: function () {
      api("GET", "/api/wisdom/export").then(function (r) { download("wisdom-lessons.json", JSON.stringify(r.lessons, null, 2)); }).catch(fail);
    } } });
    var packBtn = h("button", { type: "button", cls: "btn small", text: "Export pack", on: { click: function () { packMode = !packMode; chosen = {}; paint(); } } });
    var file = h("input", { type: "file", accept: ".json,application/json", hidden: true, attrs: { "aria-label": "Choose a Wisdom pack file" } });
    var impBtn = h("button", { type: "button", cls: "btn small", text: "Import pack", on: { click: function () { file.value = ""; file.click(); } } });
    file.addEventListener("change", function () {
      var f = file.files && file.files[0];
      if (!f) return;
      if (f.size > 1000000) { fail({ message: "That file is over 1 MB, so it cannot be a Wisdom pack." }); return; }
      f.text().then(function (text) {
        return api("POST", "/api/wisdom/import-pack", { pack: text });
      }).then(function (r) {
        showNote(r.added + " lesson" + (r.added === 1 ? "" : "s") + " arrived, waiting for your OK (under Waiting for your OK). " + r.skipped + " " + (r.skipped === 1 ? "was" : "were") + " refused or already here."
          + (r.problems && r.problems.length ? " First reasons: " + r.problems.slice(0, 3).join("; ") : ""));
        view = "waiting"; return load();
      }).catch(fail);
    });
    /* build 69 (item 90): the same order the assistant uses, and marks for cleanup. "Most helpful" ranks by the share of showings that were
       followed by a successful next step, never by how often a lesson was shown. */
    var sortBy = "helpful";
    var sortSel = h("select", { id: "wisdom-sort", attrs: { "aria-label": "Sort lessons" } });
    [["helpful", "Most helpful"], ["used", "Most used"], ["newest", "Newest"], ["never", "Never used"]].forEach(function (o) { sortSel.appendChild(h("option", { value: o[0], text: o[1] })); });
    sortSel.addEventListener("change", function () { sortBy = sortSel.value; paint(); });
    var sortRow = h("div", { cls: "row wisdom-sortrow" }, h("label", { text: "Sort by", attrs: { "for": "wisdom-sort" } }), sortSel);
    function sortLessons(rows) {
      var a = rows.slice();
      function num(v) { return typeof v === "number" ? v : 0; }
      a.sort(function (p, q2) {
        if (sortBy === "used") return num(q2.shown) - num(p.shown) || num(q2.helped) - num(p.helped);
        if (sortBy === "newest") return num(q2.created) - num(p.created);
        if (sortBy === "never") return (q2.never_used ? 1 : 0) - (p.never_used ? 1 : 0) || (num(p.shown) - num(q2.shown)) || num(p.created) - num(q2.created);
        /* most helpful: a lesson that is held back for a rewrite last; the others by the share of judged showings that helped (not judged enough
           yet counts as in the middle), then by how many times it helped, then by how recently */
        var pr = p.helped_rate == null ? 0.5 : p.helped_rate, qr = q2.helped_rate == null ? 0.5 : q2.helped_rate;
        return (p.needs_rewrite ? 1 : 0) - (q2.needs_rewrite ? 1 : 0) || qr - pr || num(q2.helped) - num(p.helped) || num(q2.last_helped) - num(p.last_helped);
      });
      return a;
    }
    var packBar = h("div", { cls: "row wisdom-packbar", hidden: true });
    var list = h("div", { cls: "wisdom-list", id: "wisdom-panel", attrs: { role: "tabpanel", "aria-labelledby": "wtab-learned", tabindex: "-1" } });
    var VIEWS = [["waiting", "Waiting for your OK"], ["learned", "Lessons"], ["skills", "Skills"], ["builtin", "Built in"], ["archived", "Archived"], ["changes", "Changes"]];
    var tabs = h("div", { cls: "tabs wisdom-tabs", attrs: { role: "tablist", "aria-label": "Lessons and skills" } });
    var tabBtns = {};
    VIEWS.forEach(function (v, i) {
      var b = h("button", { type: "button", cls: "tab", id: "wtab-" + v[0], attrs: { role: "tab", "aria-selected": v[0] === view ? "true" : "false", "aria-controls": "wisdom-panel", tabindex: v[0] === view ? "0" : "-1" } });
      b.textContent = v[1];
      b.addEventListener("click", function () { show(v[0]); });
      b.addEventListener("keydown", function (e) {
        var step = e.key === "ArrowRight" ? 1 : e.key === "ArrowLeft" ? -1 : e.key === "Home" ? -9 : e.key === "End" ? 9 : 0;
        if (!step) return;
        e.preventDefault();
        var n = step === 9 ? VIEWS.length - 1 : step === -9 ? 0 : (i + step + VIEWS.length) % VIEWS.length;
        show(VIEWS[n][0]); tabBtns[view].focus();
      });
      tabBtns[v[0]] = b; tabs.appendChild(b);
    });
    /* launch build (U10): on a phone the same dropdown as Settings replaces the tab strip (it scrolled sideways) */
    var tabPick = h("select", { id: "wisdom-tab-select", cls: "tabs-select wisdom-tab-select", attrs: { "aria-label": "Lessons and skills section" } });
    var tabOpts = {};
    VIEWS.forEach(function (v) { tabOpts[v[0]] = tabPick.appendChild(h("option", { value: v[0], text: v[1] })); });
    tabPick.value = view;
    tabPick.addEventListener("change", function () { show(tabPick.value); });
    /* the waiting tab counts skills too, so it re-reads both lists when it is opened */
    function show(v) { view = v; tabPick.value = v; if (v === "waiting") load(); else paint(); }

    var headRow = h("div", { cls: "row wisdom-head" }, statusLine, h("span", { cls: "grow" }),
      h("button", { type: "button", cls: "btn small", id: "wisdom-open-settings", text: "Wisdom settings", on: { click: function () { if (ctx.openSettings) ctx.openSettings("memory"); } } }));
    var tools = h("details", { cls: "fold wisdom-tools" }, h("summary", { text: "Export, import and tips" }));
    tools.appendChild(h("div", { cls: "row" }, exp, packBtn, impBtn, file));
    tools.appendChild(packBar);
    tools.appendChild(counts);
    tools.appendChild(firstTry);
    tools.appendChild(sizeLine);
    tools.appendChild(h("p", { cls: "hint", text: "In a chat, type /wisdom followed by a lesson (or \"what went wrong -> what works\") to add one yourself, and /remember followed by a note for Memory. Under an answer, Save correction teaches it what was right." }));
    root.appendChild(headRow);
    root.appendChild(tabPick);
    root.appendChild(tabs);
    root.appendChild(h("div", { cls: "row wisdom-searchrow" }, q));
    root.appendChild(sortRow);
    root.appendChild(note);
    var offerBox = h("div", { cls: "wisdom-offer", id: "wisdom-scope-offer", hidden: true });
    root.appendChild(offerBox);
    root.appendChild(err);
    root.appendChild(list);
    root.appendChild(tools);

    function fail(e) { problem(ctx, err, e); }
    function showNote(t) { note.textContent = t; note.hidden = false; }
    function say(t) { err.textContent = t; err.hidden = false; if (err.scrollIntoView) err.scrollIntoView({ block: "nearest" }); }

    function approve(items) {
      var body = remoteNow ? { lessons: items.slice(0, maxBatch).map(function (x) { return { id: x.id, hash: x.hash }; }) } : { id: items[0].id };
      if (remoteNow) say("Waiting for your phone: tap Approve there (2 minutes).");
      return api("POST", "/api/wisdom/approve", body).then(load).catch(fail);
    }

    /* build 67 (item B): Approve all (N). Sent in chunks of max_batch with the hash of each lesson; the server skips any lesson that looks like a
       command or script file, and the line below says how many. A device that needs the phone gets one phone tap per chunk, as before. */
    function approveAll() {
      var items = held.filter(function (x) { return !x.outside && !x.one_at_a_time; }), n = items.length;
      if (!n) return Promise.resolve();
      return ctx.askConfirm({ title: "Approve " + n + " lesson" + (n === 1 ? "" : "s") + "?",
        message: "Approve " + n + " lesson" + (n === 1 ? "" : "s") + "? The assistant will be shown them as advice.", confirmLabel: "Approve all" }).then(function (ok) {
        if (!ok) return null;
        var done = 0, skipped = 0, chunks = [];
        for (var i = 0; i < items.length; i += maxBatch) chunks.push(items.slice(i, i + maxBatch));
        function line() { return "Approved " + done + "." + (skipped ? " " + skipped + (skipped === 1 ? " was" : " were") + " skipped (open " + (skipped === 1 ? "it" : "them") + " to approve " + (skipped === 1 ? "it" : "them") + " on its own)." : ""); }
        function next(k) {
          if (k >= chunks.length) { showNote(line()); return load(); }
          if (remoteNow) say("Waiting for your phone: tap Approve there (2 minutes).");
          var body = { lessons: chunks[k].map(function (x) { return { id: x.id, hash: x.hash }; }), bulk: true };
          return api("POST", "/api/wisdom/approve", body).then(function (r) {
            err.hidden = true;
            var a = r && Array.isArray(r.approved) ? r.approved.length : chunks[k].length - (r && Array.isArray(r.skipped) ? r.skipped.length : 0);
            done += a; skipped += r && Array.isArray(r.skipped) ? r.skipped.length : 0;
            return next(k + 1);
          });
        }
        return next(0).catch(function (e) { if (done || skipped) showNote(line()); fail(e); return load(); });
      });
    }

    function canPack(x) { return x.source !== "builtin" && x.status === "verified" && !x.pending && !x.archived; }

    /* UI review 5: Problem and Fix on their own lines; the small line says only what helps decide; counters only once the lesson was used. */
    var WHO = { builtin: "built in", user: "you wrote it", correction: "from your correction", retry: "Trigami learned it from a retry", test: "Trigami learned it from a test", phone: "approved on your phone" };
    function row(x) {
      var card = h("div", { cls: "panel-sub wisdom-item", attrs: { "data-id": x.id } });
      var line = h("div", { cls: "wisdom-text" },
        h("div", { cls: "wl" }, h("span", { cls: "wl-lab", text: "Problem" }), h("span", { text: x.wrong })),
        h("div", { cls: "wl" }, h("span", { cls: "wl-lab", text: "Fix" }), h("strong", { text: x.works })));
      var by = verifiedText(x);
      var bits = [capitalize(scopeText(x.scope, projectKey)), WHO[x.source] || ("from " + x.source)];
      if (x.untrusted) bits.push("Untrusted pack" + (x.pack_id ? " (" + x.pack_id + ")" : ""));
      if (x.software) bits.push("for " + x.software + (x.version ? " " + x.version : ""));
      if (x.shown) bits.push("used " + x.shown + (x.shown === 1 ? " time" : " times") + ", helped " + x.helped + (x.unhelped ? ", did not help " + x.unhelped : ""));
      if (x.thumbs_up || x.thumbs_down) bits.push(x.thumbs_up + " thumbs up, " + x.thumbs_down + " thumbs down");
      if (by && !x.pending && (x.verified_by === "home" || x.verified_by === "phone" || x.verified_by === "all-setting")) bits.push(capitalize(by));
      if (x.help_source) bits.push(x.help_source === "web" ? "Learned after a web search helped" : "Learned after the fallback model helped");
      if (x.pinned) bits.push("pinned");
      if (x.retired) bits.push("retired (not used)"); else if (x.archived) bits.push("archived (not used)");
      if (x.disabled) bits.push("switched off");
      /* build 69 (items 70 and 90): what helped, and the marks that say a lesson is worth cleaning up */
      if (x.helped_rate != null) bits.push("helped " + Math.round(x.helped_rate * 100) + "% of the times it was judged");
      if (x.needs_rewrite) bits.push("Needs a rewrite: it was shown several times and did not help, so it is not used until you rewrite it");
      else if (x.unhelpful) bits.push("Did not help: worth rewriting or deleting");
      if (x.never_used && !x.pending) bits.push("Never used: worth deleting if you do not need it");
      var meta = h("p", { cls: "hint" + (x.needs_rewrite ? " wisdom-flag" : ""), text: bits.join(" \u00b7 ") });
      var btns = h("div", { cls: "row" });
      if (packMode && canPack(x)) {
        var cb = h("input", { type: "checkbox", checked: !!chosen[x.id], attrs: { "aria-label": "Include this lesson in the pack" } });
        cb.addEventListener("change", function () { if (cb.checked) chosen[x.id] = true; else delete chosen[x.id]; packCount(); });
        btns.appendChild(h("label", { cls: "row" }, cb, h("span", { text: "Include in pack" })));
      }
      if (x.source === "builtin") {
        btns.appendChild(h("button", { type: "button", cls: "btn small", text: x.disabled ? "Switch on" : "Switch off", on: { click: function () {
          api("POST", "/api/wisdom/builtin", { id: x.id, enabled: !!x.disabled }).then(load).catch(fail);
        } } }));
      } else {
        if (x.pending) btns.appendChild(h("button", { type: "button", cls: "btn small primary", text: "Approve", on: { click: function () {
          approve([x]);
        } } }));
        if (x.needs_rewrite && !x.archived) btns.appendChild(h("button", { type: "button", cls: "btn small", text: "Use it again", on: { click: function () {
          api("POST", "/api/wisdom/restore", { id: x.id }).then(load).catch(fail);   /* the did-not-help marks start over */
        } } }));
        /* build 69 (item 82): a lesson applies in every project unless you say it is about one project; a machine lesson keeps its machine */
        if (!x.archived && String(x.scope || "global").indexOf("machine:") !== 0) {
          if (x.only_project) btns.appendChild(h("button", { type: "button", cls: "btn small", text: "Use in every project", on: { click: function () {
            api("POST", "/api/wisdom/edit", { id: x.id, scope: "global" }).then(load).catch(fail);
          } } }));
          else if (projectKey) btns.appendChild(h("button", { type: "button", cls: "btn small", text: "Only this project", on: { click: function () {
            api("POST", "/api/wisdom/edit", { id: x.id, scope: "project" }).then(load).catch(fail);
          } } }));
        }
        /* build 69 round 2 (review M1): a lesson Trigami learned is shown to a cloud model only in the project it was learned in, until you allow it */
        if (!x.archived && !x.cloud_ok && x.source !== "builtin" && String(x.scope || "global") === "global") {
          btns.appendChild(h("button", { type: "button", cls: "btn small", text: "Also show to cloud models", on: { click: function () {
            api("POST", "/api/wisdom/edit", { id: x.id, scope: "global" }).then(load).catch(fail);
          } } }));
        }
        if (x.archived) btns.appendChild(h("button", { type: "button", cls: "btn small", text: "Restore", on: { click: function () {
          api("POST", "/api/wisdom/restore", { id: x.id }).then(load).catch(fail);
        } } }));
        else btns.appendChild(h("button", { type: "button", cls: "btn small", text: x.pinned ? "Unpin" : "Pin", attrs: { "aria-pressed": x.pinned ? "true" : "false" }, on: { click: function () {
          api("POST", "/api/wisdom/pin", { id: x.id, on: !x.pinned }).then(load).catch(fail);
        } } }));
        btns.appendChild(h("button", { type: "button", cls: "btn small", text: "Edit", on: { click: function () { editor(card, x); } } }));
        btns.appendChild(h("button", { type: "button", cls: "btn small danger-soft", text: "Delete", on: { click: function () {
          api("POST", "/api/wisdom/delete", { id: x.id }).then(load).catch(fail);
        } } }));
      }
      card.appendChild(line); card.appendChild(meta); card.appendChild(btns);
      return card;
    }

    function editor(card, x) {
      clear(card);
      var wrong = h("textarea", { rows: 2, attrs: { "aria-label": "What went wrong" } }); wrong.value = x.wrong;
      var works = h("textarea", { rows: 2, attrs: { "aria-label": "What works" } }); works.value = x.works;
      var soft = h("input", { type: "text", attrs: { "aria-label": "Software, for example python" }, placeholder: "python", maxLength: 40 }); soft.value = x.software || "";
      var ver = h("input", { type: "text", attrs: { "aria-label": "Version, for example 3.13" }, placeholder: "3.13", maxLength: 20 }); ver.value = x.version || "";
      var tags = h("input", { type: "text", attrs: { "aria-label": "Search words" }, placeholder: "copy folder robocopy", maxLength: 200 }); tags.value = x.tags || "";
      var save = h("button", { type: "button", cls: "btn small primary", text: "Save", on: { click: function () {
        api("POST", "/api/wisdom/edit", { id: x.id, wrong: wrong.value, works: works.value, software: soft.value, version: ver.value, tags: tags.value }).then(load).catch(fail);
      } } });
      var cancel = h("button", { type: "button", cls: "btn small", text: "Cancel", on: { click: load } });
      card.appendChild(h("label", { text: "What went wrong" })); card.appendChild(wrong);
      card.appendChild(h("label", { text: "What works" })); card.appendChild(works);
      card.appendChild(h("p", { cls: "hint", text: "At most 300 characters together. No web addresses or commands." }));
      card.appendChild(h("div", { cls: "row" },
        h("label", { text: "Software" }), soft, h("label", { text: "Version" }), ver));
      card.appendChild(h("label", { text: "Search words (optional)" })); card.appendChild(tags);
      card.appendChild(h("p", { cls: "hint", text: "Software and version keep the lesson from being used for a different version. Search words help it be found." }));
      card.appendChild(h("div", { cls: "row" }, save, cancel));
      wrong.focus();
    }

    function packCount() {
      var n = Object.keys(chosen).length;
      clear(packBar);
      packBar.hidden = !packMode;
      packBtn.textContent = packMode ? "Cancel pack" : "Export pack";
      if (!packMode) return;
      var all = h("button", { type: "button", cls: "btn small", text: "Choose all verified", on: { click: function () {
        (data ? data.lessons : []).forEach(function (x) { if (canPack(x)) chosen[x.id] = true; }); paint();
      } } });
      var go = h("button", { type: "button", cls: "btn small primary", text: "Download " + n + " in a pack", on: { click: function () {
        var ids = Object.keys(chosen);
        if (!ids.length) { fail({ message: "Tick the lessons to put in the pack first." }); return; }
        api("POST", "/api/wisdom/export-pack", { ids: ids }).then(function (r) {
          download("wisdom-pack.json", JSON.stringify(r.pack, null, 2));
          showNote(r.count + " lesson" + (r.count === 1 ? "" : "s") + " saved to a pack file. It holds the wording only: no scopes, counts, approvals or Memory.");
          packMode = false; chosen = {}; paint();
        }).catch(fail);
      } } });
      go.disabled = !n;
      packBar.appendChild(all); packBar.appendChild(go);
      packBar.appendChild(h("span", { cls: "hint", text: "Only verified lessons can go in a pack. Whoever imports it still has to approve each one." }));
    }

    function load() {
      return Promise.all([
        api("GET", "/api/wisdom?q=" + encodeURIComponent(q.value.trim())),
        /* the skills list is only for the waiting count and the waiting tab; a failure here leaves the lessons working */
        api("GET", "/api/skills?archived=1").catch(function () { return null; })
      ]).then(function (both) {
        var r = both[0];
        skillData = both[1];
        remoteNow = !!r.remote; maxBatch = r.max_batch || 20; projectKey = r.project_key || "";
        counts.textContent = r.counts.learned.toLocaleString() + " of " + r.counts.limit.toLocaleString() + " learned lessons"
          + (r.counts.pending ? ", " + r.counts.pending + " waiting for your OK" : "") + (r.counts.archived ? ", " + r.counts.archived + " archived" : "") + ", plus " + r.counts.builtin + " built-in. "
          + "Up to 20 new lessons a day; the least helpful are archived when the bank is full." + (r.key_note ? " " + r.key_note : "");
        var s7 = shareText(r.first_try && r.first_try["7"], "7 days"), s30 = shareText(r.first_try && r.first_try["30"], "30 days");
        firstTry.textContent = s7 || s30 ? "Right on the first try: " + [s7, s30].filter(Boolean).join("; ") + "." : "Right on the first try: not enough tasks yet to say.";
        /* build 69 round 2: how often Wisdom answered a problem that used to need the web or the fallback model */
        var ah = r.answered_instead_of_help || {};
        if (ah["7"] && ah["7"].shown) {
          firstTry.textContent += " Wisdom answered a problem that used to need a web search or the fallback model " + ah["7"].answered + (ah["7"].answered === 1 ? " time" : " times") + " in the last 7 days (shown " + ah["7"].shown + " times).";
        }
        var st = r.settings || {};
        if (st.tampered) counts.textContent += " Warning: a Wisdom setting was changed outside this screen, so automatic approval is off until you set it again in Settings.";
        if (st.origin_redirected) counts.textContent += " Your Trigami folder (or its lessons folder) is a link to another place (a junction, symlink or synced folder). For safety, Trigami does not seal lessons there. Move the folder back to a plain folder to turn sealing back on.";
        if (st.origin_changed || (st.origin_tampered && !st.origin_redirected)) counts.textContent += " Trigami found signs that the lessons file was changed outside the app. Lessons that came from other places are not treated as your own until you review them.";
        sizeLine.textContent = "Wisdom takes up " + sizeText(r.size_bytes) + " on disk.";
        data = r;
        offerInfo = r.scope_offer || null;
        if (offerInfo && offerInfo.show) offerOpen = true;
        if (!offerInfo || !offerInfo.n) { offerOpen = false; offerChoose = false; }
        paintOffer();
        var waitingLessons = r.lessons.filter(function (x) { return x.pending && !x.archived; }).length;
        var waitingSkills = ((skillData && skillData.skills) || []).filter(function (x) { return x.status === "pending"; }).length;
        if (!view) view = waitingLessons + waitingSkills ? "waiting" : "learned";   /* opens on Lessons when nothing waits */
        /* the count does not follow the search box: it uses the server's own total of waiting lessons */
        statusLine.textContent = statusText(r, st, (r.counts.pending || 0) + waitingSkills);
        return (view === "changes" ? loadChanges() : Promise.resolve()).then(function () { paint(); err.hidden = true; });
      }).catch(fail);
    }

    /* "Wisdom is on · Trigami approves safe lessons itself · 3 waiting for your OK", from the real values */
    function statusText(r, st, waiting) {
      var auto = { off: "you approve every lesson", safe: "Trigami approves safe lessons itself", all: "Trigami approves all lessons itself" }[st.auto_approve || "safe"] || "Trigami approves safe lessons itself";
      var parts = [r.enabled ? "Wisdom is on" : "Wisdom is off"];
      if (r.enabled) parts.push(auto);
      if (waiting) parts.push(waiting + " waiting for your OK");
      return parts.join(" \u00b7 ");
    }

    /* build 69 (W2, item 82): the one-time question about lessons learned in single projects. Only this computer's own screen is sent it. */
    var offerInfo = null, offerOpen = false, offerChoose = false, offerPick = {};
    function offerAnswer(body, text) {
      return api("POST", "/api/wisdom/edit", body).then(function (r) {
        offerOpen = false; offerChoose = false; offerPick = {};
        if (text) showNote(text(r));
        return load();
      }).catch(fail);
    }
    function paintOffer() {
      clear(offerBox);
      var n = offerInfo ? offerInfo.n : 0;
      if (!offerInfo || !n) { offerBox.hidden = true; return; }
      offerBox.hidden = false;
      var many = n === 1 ? "1 lesson" : n + " lessons";
      if (!offerOpen && !offerChoose) {
        offerBox.appendChild(h("button", { type: "button", cls: "btn small", id: "wisdom-offer-link", text: "Use " + many + " learned in single projects in every project", on: { click: function () { offerChoose = true; paintOffer(); } } }));
        return;
      }
      var card = h("div", { cls: "panel-sub wisdom-offer-card", attrs: { role: "group", "aria-label": "Lessons learned in single projects" } });
      card.appendChild(h("p", { text: "You have " + many + " learned in single projects. Use " + (n === 1 ? "it" : "them") + " in every project?" }));
      if (!offerChoose) {
        card.appendChild(h("div", { cls: "row" },
          h("button", { type: "button", cls: "btn small primary", id: "wisdom-offer-all", text: "Yes, all", on: { click: function () {
            offerAnswer({ scope_offer: "all" }, function (r) { return "Done. " + r.widened + " lesson" + (r.widened === 1 ? " is" : "s are") + " now used in every project." + (r.skipped ? " " + r.skipped + " could not be changed." : ""); });
          } } }),
          h("button", { type: "button", cls: "btn small", id: "wisdom-offer-choose", text: "Let me choose", on: { click: function () { offerChoose = true; paintOffer(); } } }),
          h("button", { type: "button", cls: "btn small", id: "wisdom-offer-later", text: "Not now", on: { click: function () {
            offerAnswer({ scope_offer: "later" }, function () { return "All right. You can do this later with the link at the top of this page."; });
          } } })));
      } else {
        card.appendChild(h("p", { cls: "hint", text: "Tick the lessons to use in every project. The others stay in the project they were learned in." }));
        var ul = h("div", { cls: "wisdom-offer-list" });
        (offerInfo.lessons || []).forEach(function (x) {
          var cb = h("input", { type: "checkbox", id: "wo-" + x.id, attrs: { "aria-label": "Use in every project: " + x.wrong } });
          cb.checked = !!offerPick[x.id];
          cb.addEventListener("change", function () { if (cb.checked) offerPick[x.id] = true; else delete offerPick[x.id]; });
          ul.appendChild(h("label", { cls: "row", attrs: { "for": "wo-" + x.id } }, cb, h("span", { text: " " + x.wrong + " → " + x.works + " (" + x.project + ")" })));
        });
        card.appendChild(ul);
        card.appendChild(h("div", { cls: "row" },
          h("button", { type: "button", cls: "btn small primary", id: "wisdom-offer-use", text: "Use the ticked ones in every project", on: { click: function () {
            var ids = Object.keys(offerPick);
            if (!ids.length) { say("Tick at least one lesson first."); return; }
            offerAnswer({ scope_offer: "some", ids: ids }, function (r) { return "Done. " + r.widened + " lesson" + (r.widened === 1 ? " is" : "s are") + " now used in every project."; });
          } } }),
          h("button", { type: "button", cls: "btn small", id: "wisdom-offer-cancel", text: "Cancel", on: { click: function () { offerChoose = false; offerPick = {}; paintOffer(); } } })));
      }
      offerBox.appendChild(card);
    }

    function loadChanges() {
      return api("GET", "/api/wisdom/changes").then(function (r) { changes = r.changes || []; });
    }

    var CHANGE_WORDS = { "auto-approve": "Approved by itself", "tidy-merge": "Tidy-up: merged duplicates", "tidy-retire": "Tidy-up: retired", "tidy-sharpen": "Tidy-up: sharpened", flag: "Held back: it kept not helping, so it waits for a rewrite",
      archive: "Archived", retire: "Retired" };
    function changeRow(c) {
      var card = h("div", { cls: "panel-sub wisdom-item", attrs: { "data-change": String(c.id) } });
      card.appendChild(h("div", { cls: "wisdom-text" }, h("span", { text: (c.wrong ? c.wrong + " " : "") }), h("strong", { text: c.works || "(lesson no longer here)" })));
      card.appendChild(h("p", { cls: "hint", text: (CHANGE_WORDS[c.kind] || c.kind) + " | " + whenText(c.at) + (c.why ? " | " + c.why : "") + (c.undone ? " | undone" : "") }));
      if (!c.undone) {
        var b = h("button", { type: "button", cls: "btn small", text: "Undo", on: { click: function () {
          api("POST", "/api/wisdom/undo", { id: c.id }).then(function () { return loadChanges(); }).then(load).catch(fail);
        } } });
        if (remoteNow) { b.disabled = true; b.title = "Undo is for this computer's own screen."; }
        card.appendChild(h("div", { cls: "row" }, b));
      }
      return card;
    }

    /* The tabs: Waiting for your OK (lessons, then skills), Lessons, Skills, Built in, Archived, Changes. */
    function paint() {
      if (!data) return;
      var r = data, searching = !!q.value.trim();
      held = r.lessons.filter(function (x) { return x.pending && !x.archived; });
      skillsWait = ((skillData && skillData.skills) || []).filter(function (x) { return x.status === "pending"; });
      var learned = r.lessons.filter(function (x) { return x.source !== "builtin" && !x.pending && !x.archived; });
      var builtin = r.lessons.filter(function (x) { return x.source === "builtin"; });
      var archived = r.lessons.filter(function (x) { return x.archived && x.source !== "builtin"; });
      var skillCount = skillData ? (skillData.skills || []).filter(function (x) { return x.status !== "archived"; }).length : null;
      var n = { waiting: held.length + skillsWait.length, learned: learned.length, skills: skillCount, builtin: builtin.length, archived: archived.length, changes: changes ? changes.length : null };
      VIEWS.forEach(function (v) {
        var b = tabBtns[v[0]], on = v[0] === view;
        b.textContent = v[1] + (n[v[0]] == null ? "" : " (" + n[v[0]] + ")");
        b.setAttribute("aria-selected", on ? "true" : "false"); b.tabIndex = on ? 0 : -1;
        if (tabOpts[v[0]]) tabOpts[v[0]].textContent = b.textContent;
      });
      tabPick.value = view;
      list.setAttribute("aria-labelledby", "wtab-" + view);
      sortRow.hidden = !(view === "learned" || view === "archived");   /* build 69: the sort belongs to the lesson lists */
      clear(list);
      packCount();
      if (view === "skills") {   /* build 65: skills have their own panel (skillsui.js) */
        if (!window.TrigamiSkills) { list.appendChild(h("p", { cls: "hint", text: "Skills could not load." })); return; }
        window.TrigamiSkills.paint(list, ctx, { fail: fail, showNote: showNote, query: function () { return q.value.trim(); },
          setCount: function (c) { tabBtns.skills.textContent = "Skills (" + c + ")"; } });
        return;
      }
      if (view === "changes") {
        if (changes === null) { loadChanges().then(paint).catch(fail); return; }
        if (!changes.length) list.appendChild(h("p", { cls: "hint", text: "Nothing has been changed by itself yet. When Trigami approves one of its own lessons, or tidies up, it is listed here with an Undo." }));
        changes.forEach(function (c) { list.appendChild(changeRow(c)); });
        return;
      }
      if (view === "waiting") {
        if (!held.length && !skillsWait.length) {
          list.appendChild(h("p", { cls: "hint", text: searching ? "No lesson matches." : "Nothing is waiting for your OK. New lessons and skills Trigami learns appear here until you approve them." }));
          return;
        }
        if (held.length) {
          var sec = h("div", { cls: "panel wisdom-waiting" });
          var head = h("div", { cls: "row wisdom-sechead wisdom-approve-all" }, h("h3", { text: "Lessons (" + held.length + ")" }), h("span", { cls: "grow" }));
          var plainN = held.filter(function (x) { return !x.outside && !x.one_at_a_time; }).length;
          if (ctx.askConfirm && plainN && (!remoteNow || r.allow_remote_approve)) {
            head.appendChild(h("button", { type: "button", cls: "btn small primary", id: "wisdom-approve-all", text: "Approve all " + plainN + " lesson" + (plainN === 1 ? "" : "s"), on: { click: function () { approveAll(); } } }));
          }
          sec.appendChild(head);
          sec.appendChild(h("p", { cls: "hint", text: "New lessons stay here, unused, until you approve them. Read each one: approve it only if it is plain advice you agree with, or delete it." }));
          held.forEach(function (x) { sec.appendChild(row(x)); });
          list.appendChild(sec);
        }
        if (skillsWait.length && window.TrigamiSkills && window.TrigamiSkills.waitingBlock) {
          list.appendChild(window.TrigamiSkills.waitingBlock(ctx, { skills: skillsWait, canBulk: skillData && skillData.can_bulk_skills === true }, {
            fail: fail, showNote: showNote, refresh: load,
            open: function (name) { window.TrigamiSkills.open(name); view = "skills"; paint(); }
          }));
        }
        return;
      }
      var rows = view === "learned" ? learned : view === "builtin" ? builtin : archived;
      if (!rows.length) {
        list.appendChild(h("p", { cls: "hint", text: searching ? "No lesson matches." : view === "learned" ? "No lessons yet. They appear here after the assistant fixes something and saves what it learned."
          : view === "builtin" ? "No built-in lessons." : "Nothing archived. Lessons that go unused for a long time, or stop helping, are kept here, not deleted; Restore brings one back." }));
      }
      (view === "builtin" ? rows : sortLessons(rows)).forEach(function (x) { list.appendChild(row(x)); });
    }
    var timer = null;
    q.addEventListener("input", function () { clearTimeout(timer); timer = setTimeout(load, 200); });
    return load();
  }


  /* ---- the chat side (build 64): /wisdom and /remember, thumbs and Save correction ------------------------------------------ */
  var SLASH = /^\/(remember|wisdom)(?:\s+([\s\S]*))?$/i;   /* /skill is handled by skillsui.js */

  /* null when the text is not one of the two commands, else a promise of {ok, text} for the little note in the chat. Never sent to /api/run. */
  function slash(api, text) {
    var m = SLASH.exec(String(text || "").trim());
    if (!m) return null;
    var cmd = m[1].toLowerCase(), arg = (m[2] || "").trim();
    if (!arg) {
      return Promise.resolve({ ok: false, text: cmd === "remember"
        ? "Write the note after /remember, for example: /remember I prefer short answers. Start with project: to keep it to this project. To keep a picture, attach it and write: /remember pet Luna (my dog)."
        : "Write the lesson after /wisdom, for example: /wisdom robocopy needs /E to copy folders, or: /wisdom robocopy skipped my folders -> add /E." });
    }
    return api("POST", cmd === "remember" ? "/api/memory/remember" : "/api/wisdom/add", { text: arg }).then(function (r) {
      if (cmd === "remember") return { ok: true, text: "Remembered" + (r.scope === "project" ? " for this project" : " for every project") + ": " + r.text };
      return { ok: true, text: r.message || "Saved." };
    }).catch(function (e) { return { ok: false, text: (e && e.message) || "That did not work." }; });
  }

  function field(ctx, label, ta, ph) {
    var h = ctx.h;
    var n = ta ? h("textarea", { rows: 2, placeholder: ph || "", attrs: { "aria-label": label }, maxLength: 350 }) : h("input", { type: "text", placeholder: ph || "", attrs: { "aria-label": label }, maxLength: 60 });
    return n;
  }

  /* The small Save correction form, put right after `after`. A second click on its button closes it. */
  function openCorrection(ctx, runId, after) {
    var h = ctx.h, api = ctx.api;
    var old = after.nextSibling;
    if (old && old.classList && old.classList.contains("fb-form")) { old.remove(); return; }
    var wrong = field(ctx, "What was wrong", true, "What was wrong");
    var right = field(ctx, "What is right", true, "What is right");
    var soft = field(ctx, "Software (optional)", false, "Software (optional), for example python");
    var ver = field(ctx, "Version (optional)", false, "Version (optional), for example 3.13");
    var tags = field(ctx, "Search words (optional)", false, "Search words (optional)");
    var msg = h("p", { cls: "hint", attrs: { role: "status" } });
    var form = h("div", { cls: "fb-form" }, h("strong", { text: "Save correction" }), wrong, right, h("div", { cls: "row" }, soft, ver), tags, msg);
    var save = h("button", { type: "button", cls: "btn small primary", text: "Save", on: { click: function () {
      if (!wrong.value.trim() || !right.value.trim()) { msg.textContent = "Say what was wrong and what is right."; return; }
      save.disabled = true;
      api("POST", "/api/wisdom/correction", { wrong: wrong.value, right: right.value, software: soft.value, version: ver.value, tags: tags.value, run_id: runId }).then(function (r) {
        msg.textContent = r.message || "Saved.";
        clearTimeout(form._t); form._t = setTimeout(function () { if (form.parentNode) form.remove(); }, 4000);
      }).catch(function (e) { save.disabled = false; msg.textContent = (e && e.message) || "That did not save."; });
    } } });
    form.appendChild(h("div", { cls: "row" }, save, h("button", { type: "button", cls: "btn small", text: "Cancel", on: { click: function () { form.remove(); } } })));
    after.parentNode.insertBefore(form, after.nextSibling);
    wrong.focus();
  }

  /* Thumbs and Save correction under an answer. One vote per answer; the buttons say so after it. */
  function feedbackBar(ctx, runId, info) {
    var h = ctx.h, api = ctx.api;
    if (!runId) return null;
    var bar = h("div", { cls: "fb-bar", attrs: { role: "group", "aria-label": "Rate this answer", "data-run": runId } });
    var status = h("span", { cls: "hint", attrs: { role: "status" } });
    var up = h("button", { type: "button", cls: "btn small", text: "Helpful", attrs: { "aria-label": "Thumbs up: this answer was right" } });
    var down = h("button", { type: "button", cls: "btn small", text: "Not helpful", attrs: { "aria-label": "Thumbs down: this answer was wrong" } });
    function vote(isUp) {
      up.disabled = down.disabled = true;
      api("POST", "/api/wisdom/feedback", { run_id: runId, up: isUp }).then(function (r) {
        status.textContent = r.counted ? "Thanks. Noted." : "Already noted for this answer.";
      }).catch(function (e) { up.disabled = down.disabled = false; status.textContent = (e && e.message) || "That did not work."; });
    }
    up.addEventListener("click", function () { vote(true); });
    down.addEventListener("click", function () { vote(false); });
    var fix = h("button", { type: "button", cls: "btn small", text: "Save correction", on: { click: function () { openCorrection(ctx, runId, bar); } } });
    bar.appendChild(up); bar.appendChild(down); bar.appendChild(fix);
    if (window.TrigamiSkills && info && info.task) {   /* build 65: turn this task into a skill (a pre-filled form you edit) */
      bar.appendChild(h("button", { type: "button", cls: "btn small", text: "Save as skill", on: { click: function () { window.TrigamiSkills.openDraft(ctx, info, bar); } } }));
    }
    bar.appendChild(status);
    return bar;
  }

  /* A small Save correction button for a failed step line. */
  function stepButton(ctx, runId, line) {
    if (!runId) return null;
    return ctx.h("button", { type: "button", cls: "btn small", text: "Save correction", on: { click: function () { openCorrection(ctx, runId, line); } } });
  }

  window.TrigamiWisdom = { render: render, settingsSection: settingsSection, lessonSettings: lessonSettings, problem: problem, wantTab: function (t) { wantTab = String(t || ""); }, chat: { slash: slash, feedbackBar: feedbackBar, stepButton: stepButton, isSlash: function (t) { return SLASH.test(String(t || "").trim()); } } };
})();
