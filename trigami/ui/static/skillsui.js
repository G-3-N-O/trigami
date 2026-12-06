/* The Skills tab of the Wisdom screen (build 65, 1.12.0), and the chat side: /skill and "Save as skill".
   wisdom.js hands paint() the tab's box; app.js hands it the same small toolkit (api, h, clear). Everything a skill contains (names,
   descriptions, file text) is model- or stranger-written text, so it is ONLY ever set with textContent: never as HTML, and a skill's
   markdown is shown as plain text. A skill's scripts are never run by Trigami. */
(function () {
  "use strict";

  var STATUS = { pending: "Waiting for your OK (not used)", verified: "Approved", retired: "Retired (not used)", archived: "Archived (not used)" };
  var SOURCE = { user: "from you", agent: "made by Trigami", imported: "imported", builtin: "built in" };
  var TRUST = { yours: "yours", agent: "Trigami's own draft", imported: "from outside: not trusted", builtin: "ships with Trigami, read only" };
  var CHANGE_WORDS = { stale: "Marked unused", archive: "Archived", restore: "Restored", "auto-approve": "Approved by itself", "hash-mismatch": "Changed on disk: waiting again", retire: "Retired" };
  var state = { pendingOpen: "", count: null };

  function whenText(sec) { var d = new Date(Number(sec) * 1000); return isNaN(d.getTime()) ? "" : d.toLocaleString(); }
  function sizeText(n) { n = Number(n) || 0; return n < 1024 ? n + " bytes" : Math.round(n / 1024) + " KB"; }

  function marks(x) {
    var out = [];
    if (x.has_scripts || (x.has_code && !x.has_commands)) out.push("Contains scripts");
    if (x.has_commands) out.push("Contains commands");
    return out;
  }

  function metaLine(x) {
    if (x.builtin) return ["Built in: ships with Trigami, read only", x.version ? "version " + x.version : "", "shown " + x.shown + ", opened " + x.viewed,
      "used automatically when Word, Excel, PowerPoint or LibreOffice is installed"].filter(Boolean).join(" | ");
    var bits = [x.status === "verified" && x.approved_how === "home" ? "Approved from your home network" : (STATUS[x.status] || x.status), (SOURCE[x.source] || x.source) + (x.trust ? ", " + (TRUST[x.trust] || x.trust) : "")];
    if (x.version) bits.push("version " + x.version);
    bits.push("score " + x.score);
    bits.push("shown " + x.shown + ", opened " + x.viewed + (x.auto_loaded ? " (" + x.auto_loaded + " loaded for you)" : "") + ", helped " + x.helped + ", did not help " + x.unhelped);
    if (x.scope && x.scope !== "global") bits.push("only for " + (x.scope.indexOf("project:") === 0 ? "a project" : x.scope));
    if (x.pinned) bits.push("pinned");
    if (x.shadows_builtin) bits.push("your skill uses the name of a built-in skill, so the built-in one is not used");
    if (x.tainted_origin) bits.push("drafted in a task that read outside content");
    return bits.join(" | ");
  }

  function save(name, blob) {
    var a = document.createElement("a");
    a.href = URL.createObjectURL(blob); a.download = name;
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(function () { URL.revokeObjectURL(a.href); }, 2000);
  }

  function b64(buf) {
    var bytes = new Uint8Array(buf), s = "", i, step = 0x8000;
    for (i = 0; i < bytes.length; i += step) s += String.fromCharCode.apply(null, bytes.subarray(i, i + step));
    return btoa(s);
  }

  /* ---- the "Save this as a skill?" card under a finished run (build 66, 1.12.1) ------------------------------------------------
     State comes from the "skill_draft" event and from GET /api/skills/offers. Every word that comes from the server (the skill's
     name, the reason) is set with textContent only. A card that has nothing to say (queued, dismissed, expired) stays empty. */
  var OFFERS = {};   /* offer id -> { data: {...}, nodes: [element], ctx } */
  var DRAFT_MODES = [["on", "On"], ["ask", "Ask me each time"], ["off", "Off"]];

  function cleanText(v, n) { return String(v == null ? "" : v).replace(/\s+/g, " ").trim().slice(0, n || 200); }

  function paintOffer(node, entry, ctx) {
    var h = ctx.h, o = entry.data, st = String(o.state || "");
    while (node.firstChild) node.removeChild(node.firstChild);
    node.hidden = false;
    node.setAttribute("data-state", st);
    if (st === "offered") {
      var note = h("span", { cls: "hint skill-offer-note", attrs: { role: "status" } });
      var draftBtn = h("button", { type: "button", cls: "btn small primary", text: "Draft it" });
      var laterBtn = h("button", { type: "button", cls: "btn small", text: "Not now" });
      draftBtn.addEventListener("click", function () {
        draftBtn.disabled = true; laterBtn.disabled = true; note.textContent = "";
        ctx.api("POST", "/api/skills/draft", { offer: o.offer }).then(function (r) {
          /* a fast pass may already have reported its result by the event: only an offer still waiting becomes "drafting" */
          var cur = OFFERS[String(o.offer)];
          if (!cur || cur.data.state === "offered") setOffer(ctx, { offer: o.offer, state: (r && r.state) || "drafting" });
        }).catch(function (e) {
          draftBtn.disabled = false; laterBtn.disabled = false;
          note.textContent = e && e.status === 409 && (!e.data || e.data.error === "busy" || e.message === "busy") ? "Finish the current task first." : ((e && e.message) || "That did not work.");
        });
      });
      laterBtn.addEventListener("click", function () {
        draftBtn.disabled = true; laterBtn.disabled = true;
        ctx.api("POST", "/api/skills/offer/dismiss", { offer: o.offer }).then(function () { setOffer(ctx, { offer: o.offer, state: "dismissed" }); })
          .catch(function (e) { draftBtn.disabled = false; laterBtn.disabled = false; note.textContent = (e && e.message) || "That did not work."; });
      });
      node.appendChild(h("strong", { text: "Save this as a skill?" }));
      node.appendChild(h("span", { cls: "hint", text: " Trigami can write the steps down so it can reuse them. You approve it before it is used." }));
      node.appendChild(h("div", { cls: "row" }, draftBtn, laterBtn, note));
    } else if (st === "drafting") {
      node.appendChild(h("span", { cls: "hint", attrs: { role: "status" }, text: "Drafting a skill..." }));
    } else if (st === "drafted") {
      var name = cleanText(o.name, 80);
      var link = h("a", { href: "#wisdom", cls: "skill-offer-link", text: "Open it in Wisdom" });
      link.addEventListener("click", function (e) { e.preventDefault(); if (ctx.open) ctx.open(name); });
      node.appendChild(h("span", { text: "Drafted a skill: " + name + " (waiting for your OK) " }));
      node.appendChild(link);
    } else if (st === "no_skill") {
      node.appendChild(h("span", { cls: "hint", text: "No skill drafted: " + cleanText(o.reason, 200) }));
    } else if (st === "refused" || st === "error") {
      node.appendChild(h("span", { cls: "hint", text: "Could not draft a skill: " + cleanText(o.reason, 200) }));
    } else { node.hidden = true; }
  }

  /* One card per call. Several cards of the same offer all follow its state. ctx: { api, h, open(name) }. */
  function offerCard(ctx, o, fresh) {
    if (!o || !o.offer) return null;
    var id = String(o.offer), entry = OFFERS[id];
    if (!entry) entry = OFFERS[id] = { data: {}, nodes: [] };
    /* what an event already told the page is newer than the run summary's first state; a fresh read from the server wins */
    Object.keys(o).forEach(function (k) { if (fresh || !(k in entry.data)) entry.data[k] = o[k]; });
    var node = ctx.h("div", { cls: "panel-sub skill-offer", attrs: { "data-offer": id } });
    entry.nodes.push(node);
    entry.ctx = ctx;
    paintOffer(node, entry, ctx);
    return node;
  }
  /* A state change (the skill_draft event, or a click): every card of that offer is repainted. */
  function setOffer(ctx, o) {
    if (!o || !o.offer) return;
    var id = String(o.offer), entry = OFFERS[id];
    if (!entry) entry = OFFERS[id] = { data: {}, nodes: [] };
    Object.keys(o).forEach(function (k) { entry.data[k] = o[k]; });
    entry.nodes = entry.nodes.filter(function (n) { return document.body.contains(n); });
    entry.nodes.forEach(function (n) { paintOffer(n, entry, ctx || entry.ctx); });
  }

  /* The setting on the Skills tab: when Trigami drafts a skill by itself. */
  function draftSetting(ctx, remote, idp) {
    var h = ctx.h, api = ctx.api;
    var selId = (idp || "") + "skill-draft-mode";   /* build 67: Settings > Wisdom and memory draws it too, with its own ids */
    var sel = h("select", { id: selId, attrs: { "aria-label": "Draft skills after multi-step tasks" } });
    DRAFT_MODES.forEach(function (m) { sel.appendChild(h("option", { value: m[0], text: m[1] })); });
    var note = h("p", { cls: "hint skill-draft-note", attrs: { role: "status" } });
    var last = "on";
    function lock(why) { sel.disabled = true; note.textContent = why; }
    if (remote) lock("Change this at the computer Trigami runs on.");
    api("GET", "/api/skills/settings").then(function (r) { last = (r && r.draft_mode) || "on"; sel.value = last; }).catch(function () { /* stays at On until it can be read */ });
    sel.addEventListener("change", function () {
      var want = sel.value; note.textContent = "";
      api("POST", "/api/skills/settings", { draft_mode: want }).then(function (r) { last = (r && r.draft_mode) || want; sel.value = last; note.textContent = "Saved."; })
        .catch(function (e) {
          sel.value = last;
          if (e && e.status === 403) lock("Change this at the computer Trigami runs on."); else note.textContent = (e && e.message) || "That did not work.";
        });
    });
    return h("div", { cls: "panel-sub skill-setting" },
      h("label", { cls: "lab", for: selId, text: "Draft skills after multi-step tasks" }), sel,
      h("p", { cls: "hint", text: "After a task with several steps, Trigami can write the steps down as a skill. A draft always waits for your OK before it is used." }), note);
  }

  /* build 67 (item B): only a pending skill with no scripts or code, not imported and not drafted from outside content counts. The server checks again. */
  function bulkable(x) {
    return x.status === "pending" && !x.outside && !x.has_code && !(x.code_reasons && x.code_reasons.length) && x.source !== "imported" && x.trust !== "imported" && !x.tainted_origin;
  }

  /* One skill at a time, each with its own hash (the list's, or the live one from the skill's page when the list has none). A skill the
     server refuses (403) or that turned out to hold code is counted as skipped. */
  function approveAllSkills(ctx, list, hooks, reload) {
    var api = ctx.api, fail = hooks.fail;
    var n = list.length;
    return ctx.askConfirm({ title: "Approve " + n + " skill" + (n === 1 ? "" : "s") + "?",
      message: "Approve " + n + " skill" + (n === 1 ? "" : "s") + "? Skills with scripts are not included; open those one at a time.", confirmLabel: "Approve all" }).then(function (ok) {
      if (!ok) return null;
      var done = 0, skipped = 0;
      function line() { return "Approved " + done + "." + (skipped ? " " + skipped + (skipped === 1 ? " was" : " were") + " skipped (open " + (skipped === 1 ? "it" : "them") + " to approve " + (skipped === 1 ? "it" : "them") + " on its own)." : ""); }
      function one(k) {
        if (k >= list.length) return Promise.resolve();
        var x = list[k];
        var getHash = x.hash ? Promise.resolve(x) : api("GET", "/api/skills/" + encodeURIComponent(x.name));
        return getHash.then(function (d) {
          if (!d.hash || d.has_code || (d.code_reasons && d.code_reasons.length) || d.source === "imported" || d.trust === "imported") { skipped++; return null; }
          return api("POST", "/api/skills/approve", { name: x.name, hash: d.hash, bulk: true }).then(function () { done++; });
        }).catch(function (e) {
          if (e && (e.status === 403 || e.status === 409 || e.status === 404)) { skipped++; return null; }
          throw e;
        }).then(function () { return one(k + 1); });
      }
      return one(0).then(function () { hooks.showNote(line()); return reload(); })
        .catch(function (e) { if (done || skipped) hooks.showNote(line()); fail(e); return reload(); });
    });
  }

  /* UI review 6: the waiting skills as a section of the Wisdom page's "Waiting for your OK" tab. Each has "Open to review" (a skill should be
     read first); "Approve all (N)" counts only skills without scripts, not imported and not drafted from outside content. The server checks again.
     data: { skills (the pending ones), canBulk }. hooks: { fail, showNote, refresh(), open(name) }. */
  function waitingRow(ctx, x, hooks) {
    var h = ctx.h;
    var card = h("div", { cls: "panel-sub wisdom-item skill-item", attrs: { "data-skill": x.name } });
    card.appendChild(h("div", { cls: "wisdom-text" }, h("strong", { text: x.name }), h("span", { text: " " + x.description })));
    var mk = marks(x);
    if (mk.length) { var m = h("p", { cls: "skill-marks" }); mk.forEach(function (t) { m.appendChild(h("span", { cls: "chip warn skill-mark", text: t })); m.appendChild(document.createTextNode(" ")); }); card.appendChild(m); }
    var who = x.untrusted ? "Untrusted pack" + (x.pack_id ? " (" + x.pack_id + ")" : "") + ": the publisher is not on your trusted list" : x.source === "imported" || x.trust === "imported" ? "Imported: not trusted" : x.source === "user" ? "You wrote it" : "Drafted by Trigami after a task";
    if (x.tainted_origin) who += " \u00b7 drafted in a task that read outside content";
    card.appendChild(h("p", { cls: "hint", text: who }));
    card.appendChild(h("div", { cls: "row" }, h("button", { type: "button", cls: "btn small primary", text: "Open to review", on: { click: function () { hooks.open(x.name); } } })));
    return card;
  }

  function waitingBlock(ctx, data, hooks) {
    var h = ctx.h, list = data.skills || [];
    var sec = h("div", { cls: "panel wisdom-waiting wisdom-waiting-skills" });
    var plain = list.filter(bulkable);
    var head = h("div", { cls: "row wisdom-sechead skills-approve-all" }, h("h3", { text: "Skills (" + list.length + ")" }), h("span", { cls: "grow" }));
    if (data.canBulk && ctx.askConfirm && plain.length) {
      head.appendChild(h("button", { type: "button", cls: "btn small primary", id: "skills-approve-all", text: "Approve all (" + plain.length + ")", on: { click: function () { approveAllSkills(ctx, plain, hooks, hooks.refresh); } } }));
    }
    sec.appendChild(head);
    sec.appendChild(h("p", { cls: "hint", text: "Open each one and read every file before you approve it." + (data.canBulk && plain.length ? " Skills with scripts are not included in Approve all." : "") }));
    list.forEach(function (x) { sec.appendChild(waitingRow(ctx, x, hooks)); });
    return sec;
  }

  /* ---- the tab ------------------------------------------------------------------------------------------------------------ */
  function paint(box, ctx, hooks) {
    var h = ctx.h, clear = ctx.clear, api = ctx.api;
    var remote = false, items = [], changes = [], canBulk = false, modified = [];
    var q = (hooks.query && hooks.query()) || "";

    function fail(e) { hooks.fail(e); }
    function reload(open) {
      return api("GET", "/api/skills?archived=1").then(function (r) {
        items = (r.skills || []).concat(r.builtin || []); remote = !!r.remote; canBulk = r.can_bulk_skills === true; modified = r.builtin_modified || []; state.count = items.filter(function (x) { return x.status !== "archived" && !x.builtin; }).length;
        if (hooks.setCount) hooks.setCount(state.count);
        return api("GET", "/api/skills/changes").then(function (c) { changes = c.changes || []; });
      }).then(function () { if (open) return openSkill(open); drawList(); }).catch(fail);
    }

    function badge(text, cls) { return h("span", { cls: "chip " + (cls || ""), text: text }); }

    function drawList() {
      clear(box);
      box.appendChild(h("p", { cls: "hint", text: "A skill is a saved how-to the assistant may be offered when a task matches. Its text is advice only. Trigami never runs a skill's scripts by itself, and a skill changes no setting or approval." }));
      box.appendChild(importBar());
      if (modified.length) box.appendChild(h("p", { cls: "status-bad", attrs: { role: "note" }, text: "A built-in skill's files do not match what shipped with Trigami (" + modified.join(", ") + "). It is not used or shown. Reinstall Trigami to get it back." }));
      var shown = items.filter(function (x) { return !q || (x.name + " " + x.description + " " + x.tags).toLowerCase().indexOf(q.toLowerCase()) >= 0; });
      var pend = shown.filter(function (x) { return x.status === "pending"; });
      if (!shown.length) {
        box.appendChild(h("p", { cls: "hint", text: q ? "No skill matches." : "No skills yet. Save one with /skill name: description (then the steps on the next lines), with Save as skill under a finished task, or import one." }));
      }
      if (pend.length) box.appendChild(h("p", { cls: "hint", text: pend.length + " waiting for your OK. Open each one and read every file before you approve it." }));
      var plain = pend.filter(bulkable);
      if (canBulk && ctx.askConfirm && plain.length) {
        box.appendChild(h("div", { cls: "row skills-approve-all" }, h("button", { type: "button", cls: "btn small primary", id: "skills-approve-all", text: "Approve all (" + plain.length + ")", on: { click: function () { approveAll(plain); } } }),
          h("span", { cls: "hint", text: "Skills with scripts are not included." })));
      }
      shown.forEach(function (x) { box.appendChild(row(x)); });
      box.appendChild(newForm());
      box.appendChild(changesBox());
    }

    function approveAll(list) { return approveAllSkills(ctx, list, hooks, reload); }

    function row(x) {
      var card = h("div", { cls: "panel-sub wisdom-item skill-item", attrs: { "data-skill": x.name } });
      var head = h("div", { cls: "wisdom-text" }, h("strong", { text: x.name }), h("span", { text: " " + x.description }));
      card.appendChild(head);
      var mk = marks(x);
      if (mk.length) { var m = h("p", { cls: "skill-marks" }); mk.forEach(function (t) { m.appendChild(badge(t, "warn skill-mark")); m.appendChild(document.createTextNode(" ")); }); card.appendChild(m); }
      card.appendChild(h("p", { cls: "hint", text: metaLine(x) }));
      if (x.findings && x.findings.length) card.appendChild(h("p", { cls: "hint skill-findings", text: "Checks found: " + x.findings.join("; ") }));
      var btns = h("div", { cls: "row" });
      btns.appendChild(h("button", { type: "button", cls: "btn small primary", text: x.status === "pending" ? "Open to review" : "Open", on: { click: function () { openSkill(x.name); } } }));
      if (x.status !== "archived" && !x.builtin) btns.appendChild(h("button", { type: "button", cls: "btn small", text: x.pinned ? "Unpin" : "Pin", attrs: { "aria-pressed": x.pinned ? "true" : "false" }, disabled: remote, on: { click: function () {
        api("POST", "/api/skills/pin", { name: x.name, on: !x.pinned }).then(function () { return reload(); }).catch(fail);
      } } }));
      if (x.status === "archived") btns.appendChild(h("button", { type: "button", cls: "btn small", text: "Restore", disabled: remote, on: { click: function () {
        api("POST", "/api/skills/restore", { name: x.name }).then(function (r) { if (r.message) hooks.showNote(r.message); return reload(); }).catch(fail);
      } } }));
      card.appendChild(btns);
      return card;
    }

    function importBar() {
      var wrap = h("div", { cls: "panel-sub skill-import" });
      var file = h("input", { type: "file", accept: ".zip,application/zip", hidden: true, attrs: { "aria-label": "Choose a skill zip file" } });
      var path = h("input", { type: "text", placeholder: "Or type a folder or zip path on this computer", maxLength: 400, attrs: { "aria-label": "Folder or zip path on this computer" } });
      var go = h("button", { type: "button", cls: "btn small", text: "Import from path", disabled: remote, on: { click: function () {
        if (!path.value.trim()) { fail({ message: "Type the folder or zip path first." }); return; }
        doImport({ path: path.value.trim() });
      } } });
      var pick = h("button", { type: "button", cls: "btn small", text: "Import a zip", disabled: remote, on: { click: function () { file.value = ""; file.click(); } } });
      file.addEventListener("change", function () {
        var f = file.files && file.files[0];
        if (!f) return;
        if (f.size > 4 * 1024 * 1024) { fail({ message: "That zip is over 4 MB, so it cannot be a skill." }); return; }
        f.arrayBuffer().then(function (buf) { return doImport({ zip_b64: b64(buf) }); }).catch(fail);
      });
      function doImport(body) {
        return api("POST", "/api/skills/import", body).then(function (r) { hooks.showNote(r.message || "Imported."); return reload(r.name); }).catch(fail);
      }
      wrap.appendChild(h("div", { cls: "row" }, pick, file, h("span", { cls: "hint", text: "An imported skill arrives waiting and is marked imported. Open it and read every file; it can only be approved at this computer." })));
      wrap.appendChild(h("div", { cls: "row" }, path, go));
      if (remote) wrap.appendChild(h("p", { cls: "hint", text: "Importing, editing and deleting are for this computer's own screen, or from a device on your home network when Settings > Safety > Trust devices on my home network is on." }));
      return wrap;
    }

    function newForm() {
      var det = h("details", { cls: "panel-sub skill-new" }, h("summary", { text: "Write a new skill" }));
      var form = draftForm(ctx, {}, function (r) { hooks.showNote(r.message || "Saved."); return reload(r.name); }, fail);
      det.appendChild(form);
      return det;
    }

    function changesBox() {
      var wrap = h("div", { cls: "skill-changes" });
      if (!changes.length) return wrap;
      wrap.appendChild(h("h3", { text: "Changes Trigami made to skills" }));
      changes.slice(0, 30).forEach(function (c) {
        var card = h("div", { cls: "panel-sub wisdom-item", attrs: { "data-change": String(c.id) } });
        card.appendChild(h("div", { cls: "wisdom-text" }, h("strong", { text: c.name }), h("span", { text: " " + (CHANGE_WORDS[c.kind] || c.kind) })));
        card.appendChild(h("p", { cls: "hint", text: whenText(c.at) + (c.why ? " | " + c.why : "") + (c.undone ? " | undone" : "") }));
        if (!c.undone && c.kind !== "hash-mismatch") card.appendChild(h("div", { cls: "row" }, h("button", { type: "button", cls: "btn small", text: "Undo", disabled: remote, on: { click: function () {
          api("POST", "/api/skills/undo", { id: c.id }).then(function () { return reload(); }).catch(fail);
        } } })));
        wrap.appendChild(card);
      });
      return wrap;
    }

    /* ---- one skill ---- */
    function openSkill(name) {
      return api("GET", "/api/skills/" + encodeURIComponent(name)).then(function (x) { drawDetail(x); }).catch(fail);
    }

    function drawDetail(x) {
      clear(box);
      var back = h("button", { type: "button", cls: "btn small", text: "Back to skills", on: { click: function () { reload(); } } });
      box.appendChild(h("div", { cls: "row skill-back" }, back));
      var card = h("div", { cls: "panel-sub skill-detail", attrs: { "data-skill": x.name } });
      card.appendChild(h("h3", { text: x.name }));
      card.appendChild(h("p", { text: x.description }));
      var mk = marks(x);
      if (mk.length) { var m = h("p", { cls: "skill-marks" }); mk.forEach(function (t) { m.appendChild(badge(t, "warn skill-mark")); m.appendChild(document.createTextNode(" ")); }); card.appendChild(m); }
      card.appendChild(h("p", { cls: "hint", text: metaLine(x) }));
      if (x.builtin) card.appendChild(h("p", { cls: "hint skill-builtin-note", attrs: { role: "note" }, text: "Built in: part of Trigami, so it cannot be edited, retired or deleted. Its template scripts are never run by Trigami; the assistant copies one into your project and runs it like any other command." }));
      if (x.has_code && !x.builtin) {
        card.appendChild(h("p", { cls: "status-bad skill-code-note", attrs: { role: "note" }, text: "Contains scripts or commands: approve only after reading them. Trigami never runs them by itself; if the assistant uses one, it writes it into your project and runs it like any other command, with the usual approval." }));
        if (x.code_reasons && x.code_reasons.length) {
          var ul = h("ul", { cls: "skill-reasons" });
          x.code_reasons.forEach(function (r) { ul.appendChild(h("li", { text: r })); });
          card.appendChild(h("p", { cls: "hint", text: "Why it counts as code:" })); card.appendChild(ul);
        }
      }
      if (x.findings && x.findings.length) {
        var fl = h("ul", { cls: "skill-reasons" });
        x.findings.forEach(function (f) { fl.appendChild(h("li", { text: f })); });
        card.appendChild(h("p", { cls: "hint", text: "Checks found:" })); card.appendChild(fl);
      }
      var viewer = h("pre", { cls: "skill-text", attrs: { tabindex: "0", "aria-label": "File text (shown as plain text)", "aria-live": "polite" } });
      var which = h("p", { cls: "hint skill-which" });
      function show(path) {
        which.textContent = "Showing " + path + " as plain text (nothing in it is run or rendered).";
        viewer.textContent = "Loading...";
        api("GET", "/api/skills/" + encodeURIComponent(x.name) + "/file?path=" + encodeURIComponent(path)).then(function (r) { viewer.textContent = r.text; }).catch(function (e) { viewer.textContent = ""; fail(e); });
      }
      card.appendChild(h("h4", { text: "Files" }));
      var files = h("div", { cls: "skill-files", attrs: { role: "list" } });
      (x.files || []).forEach(function (f) {
        files.appendChild(h("div", { cls: "row skill-file", attrs: { role: "listitem" } },
          h("button", { type: "button", cls: "btn small", text: f.path, on: { click: function () { show(f.path); } } }),
          h("span", { cls: "hint", text: sizeText(f.size) + (f.is_code ? " | code" : "") })));
      });
      card.appendChild(files); card.appendChild(which); card.appendChild(viewer);
      show("SKILL.md");

      var btns = h("div", { cls: "row skill-actions" });
      var approveNote = h("p", { cls: "hint", hidden: true });
      if (x.status === "pending") {
        var needsComputer = remote && (x.has_code || x.source === "imported" || x.trust === "imported");
        var ap = h("button", { type: "button", cls: "btn small primary", text: x.has_code ? "Approve (I have read the scripts)" : remote ? "Approve with my phone" : "Approve",
          disabled: needsComputer, on: { click: function () {
            if (remote) { approveNote.textContent = "Waiting for your phone: tap Approve there (2 minutes)."; approveNote.hidden = false; }
            api("POST", "/api/skills/approve", { name: x.name, hash: x.hash }).then(function () { hooks.showNote(x.name + " is approved."); return reload(x.name); }).catch(function (e) { approveNote.hidden = true; fail(e); });
          } } });
        btns.appendChild(ap);
        if (needsComputer) approveNote.hidden = false, approveNote.textContent = "Approve this at the computer Trigami runs on.";
      }
      if (x.builtin) { card.appendChild(btns); box.appendChild(card); if (hooks.focus) hooks.focus(card); return; }
      if (x.status === "archived") btns.appendChild(h("button", { type: "button", cls: "btn small", text: "Restore", disabled: remote, on: { click: function () {
        api("POST", "/api/skills/restore", { name: x.name }).then(function () { return reload(x.name); }).catch(fail);
      } } }));
      if (x.status !== "archived") {
        btns.appendChild(h("button", { type: "button", cls: "btn small", text: x.pinned ? "Unpin" : "Pin", disabled: remote, on: { click: function () {
          api("POST", "/api/skills/pin", { name: x.name, on: !x.pinned }).then(function () { return reload(x.name); }).catch(fail);
        } } }));
        btns.appendChild(h("button", { type: "button", cls: "btn small", text: "Edit SKILL.md", disabled: remote, on: { click: function () { editor(card, x); } } }));
      }
      if (x.status === "verified" || x.status === "pending") btns.appendChild(h("button", { type: "button", cls: "btn small", text: "Retire", disabled: remote, on: { click: function () {
        api("POST", "/api/skills/retire", { name: x.name }).then(function () { return reload(x.name); }).catch(fail);
      } } }));
      btns.appendChild(h("button", { type: "button", cls: "btn small", text: "Export zip", on: { click: function () {
        fetch("/api/skills/" + encodeURIComponent(x.name) + "/export", { credentials: "same-origin" }).then(function (res) {
          if (!res.ok) throw new Error("The export did not work (" + res.status + ").");
          return res.blob();
        }).then(function (b) { save(x.name + ".zip", b); }).catch(fail);
      } } }));
      var del = h("button", { type: "button", cls: "btn small danger-soft", text: "Delete", disabled: remote });
      del.addEventListener("click", function () {
        if (del.dataset.sure !== "1") { del.dataset.sure = "1"; del.textContent = "Really delete? This cannot be undone"; return; }
        api("POST", "/api/skills/delete", { name: x.name, confirm: true }).then(function () { hooks.showNote(x.name + " was deleted."); return reload(); }).catch(fail);
      });
      btns.appendChild(del);
      card.appendChild(btns); card.appendChild(approveNote);
      box.appendChild(card);
      if (hooks.focus) hooks.focus(card);
    }

    function editor(card, x) {
      var old = card.querySelector(".skill-editor");
      if (old) { old.remove(); return; }
      var desc = h("input", { type: "text", maxLength: 200, attrs: { "aria-label": "Description (one line)" } }); desc.value = x.description;
      var tags = h("input", { type: "text", maxLength: 200, attrs: { "aria-label": "Search words" } }); tags.value = x.tags || "";
      var body = h("textarea", { rows: 12, attrs: { "aria-label": "SKILL.md text" } }); body.value = x.body || "";
      var st = h("p", { cls: "hint", attrs: { role: "status" } });
      var ed = h("div", { cls: "fb-form skill-editor" }, h("strong", { text: "Edit SKILL.md" }), h("label", { text: "Description (one line)" }), desc, h("label", { text: "Search words" }), tags, h("label", { text: "Steps and advice (plain text)" }), body,
        h("p", { cls: "hint", text: "Saved from this computer, a text-only skill stays approved. If it now holds scripts or commands, or it was imported, it waits for Approve again." }),
        h("div", { cls: "row" },
          h("button", { type: "button", cls: "btn small primary", text: "Save", on: { click: function () {
            api("POST", "/api/skills/edit", { name: x.name, description: desc.value, tags: tags.value, body: body.value }).then(function () { return reload(x.name); }).catch(function (e) { st.textContent = (e && e.message) || "That did not save."; });
          } } }),
          h("button", { type: "button", cls: "btn small", text: "Cancel", on: { click: function () { ed.remove(); } } })), st);
      card.appendChild(ed); body.focus();
    }

    var openFirst = state.pendingOpen; state.pendingOpen = "";
    return reload(openFirst || null);
  }

  /* The write-a-skill form. Used by the tab and by "Save as skill" under a finished task. onSaved(result), onFail(error). */
  function draftForm(ctx, init, onSaved, onFail) {
    var h = ctx.h, api = ctx.api;
    var name = h("input", { type: "text", maxLength: 64, placeholder: "short-name-with-hyphens", attrs: { "aria-label": "Skill name" } }); name.value = init.name || "";
    var desc = h("input", { type: "text", maxLength: 200, placeholder: "One line: when this skill helps", attrs: { "aria-label": "Skill description (one line)" } }); desc.value = init.description || "";
    var body = h("textarea", { rows: 8, maxLength: 20000, placeholder: "When to use, steps, how to check", attrs: { "aria-label": "Skill steps (plain text)" } }); body.value = init.body || "";
    var msg = h("p", { cls: "hint", attrs: { role: "status" } });
    var go = h("button", { type: "button", cls: "btn small primary", text: "Save skill", on: { click: function () {
      if (!name.value.trim() || !desc.value.trim() || !body.value.trim()) { msg.textContent = "Give it a name, a one-line description and the steps."; return; }
      go.disabled = true;
      api("POST", "/api/skills/add", { name: name.value, description: desc.value, body: body.value }).then(function (r) { go.disabled = false; msg.textContent = r.message || "Saved."; onSaved(r); })
        .catch(function (e) { go.disabled = false; msg.textContent = (e && e.message) || "That did not save."; if (onFail && !init.inline) onFail(e); });
    } } });
    var form = h("div", { cls: "fb-form skill-form" }, h("label", { text: "Name" }), name, h("label", { text: "Description" }), desc, h("label", { text: "Steps" }), body,
      h("p", { cls: "hint", text: "Plain text only. A skill with commands or files waits for you to click Approve on the Skills tab; nothing in it is ever run by Trigami." }),
      h("div", { cls: "row" }, go), msg);
    form.saveBtn = go; form.cancelSlot = msg;
    return form;
  }

  /* ---- the chat side ---------------------------------------------------------------------------------------------------- */
  /* null: not /skill. Else a promise of {ok, text, open?} (open: the skill's name, to show on the Wisdom screen). Never sent to the model. */
  var SKILL = /^\/skill(?:\s+([\s\S]*))?$/i;
  function slash(api, text) {
    var m = SKILL.exec(String(text || "").trim());
    if (!m) return null;
    var arg = (m[1] || "").trim();
    if (!arg) return Promise.resolve({ ok: false, text: "Write /skill name to open a skill, or /skill name: one-line description and then the steps on the next lines (Shift+Enter) to save one." });
    var first = arg.split("\n", 1)[0];
    if (first.indexOf(":") >= 0) {
      return api("POST", "/api/skills/add", { text: arg }).then(function (r) { return { ok: true, text: r.message || "Saved." }; })
        .catch(function (e) { return { ok: false, text: (e && e.message) || "That did not work." }; });
    }
    var name = arg.split(/\s+/)[0].toLowerCase();
    return api("GET", "/api/skills/" + encodeURIComponent(name)).then(function () { return { ok: true, text: "Opening skill " + name + " on the Wisdom screen.", open: name }; })
      .catch(function (e) { return { ok: false, text: (e && e.message) || "That did not work." }; });
  }

  function slug(task) {
    var s = String(task || "").toLowerCase().replace(/[^a-z0-9]+/g, " ").trim().split(" ").filter(Boolean).slice(0, 5).join("-").slice(0, 40).replace(/-+$/, "");
    return s.length >= 2 ? s : "my-skill";
  }

  /* "Save as skill" under a finished task: a pre-filled form the person edits and saves. info: {task, tools: [names]}. */
  function openDraft(ctx, info, after) {
    var h = ctx.h;
    var old = after.nextSibling;
    if (old && old.classList && old.classList.contains("skill-draft")) { old.remove(); return; }
    var task = String(info && info.task || "").trim();
    var steps = [];
    ((info && info.tools) || []).forEach(function (t) { t = String(t || ""); if (t && steps[steps.length - 1] !== t) steps.push(t); });
    var body = "When to use\n" + (task.slice(0, 600) || "Describe when this helps.") + "\n\nSteps\n"
      + (steps.length ? steps.slice(0, 12).map(function (t, i) { return (i + 1) + ". Use " + t + "."; }).join("\n") : "1. Write the steps here.") + "\n\nHow to check\nSay how you can tell it worked.";
    var desc = task.split(/\n/)[0].replace(/\s+/g, " ").slice(0, 120);
    var form = draftForm(ctx, { name: slug(task), description: desc, body: body, inline: true }, function () {
      clearTimeout(form._t); form._t = setTimeout(function () { if (form.parentNode) form.remove(); }, 6000);
    }, null);
    form.classList.add("skill-draft");
    form.insertBefore(h("strong", { text: "Save as skill" }), form.firstChild);
    form.querySelector(".row").appendChild(h("button", { type: "button", cls: "btn small", text: "Cancel", on: { click: function () { form.remove(); } } }));
    after.parentNode.insertBefore(form, after.nextSibling);
    form.querySelector("input").focus();
  }

  window.TrigamiSkills = {
    paint: paint, slash: slash, openDraft: openDraft, isSlash: function (t) { return SKILL.test(String(t || "").trim()); },
    open: function (name) { state.pendingOpen = String(name || ""); }, wantsOpen: function () { return !!state.pendingOpen; },
    count: function () { return state.count; },
    offerCard: offerCard, setOffer: setOffer, draftSetting: draftSetting, waitingBlock: waitingBlock
  };
})();
