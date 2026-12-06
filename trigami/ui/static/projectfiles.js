/* projectfiles.js: a plug-in script, loaded before app.js (build 69, package B7). Two things:
   1. Typing "@" in the task box shows a small popup of the project's files and folders; picking one completes the name.
   2. Under the task box, a chip row says what each @ reference in the message will add (file, folder or git diff, how much, or why not).
   3. Settings > General: "Read the project's instruction files" (on by default) and which files it looks for.
   Every word from the server reaches the page through textContent. A broken request just shows nothing. */
(function (root) {
  "use strict";

  /* The @ word right before the caret: {start, query} or null. An @ inside a word (an e-mail address) is not one. */
  function atWord(text, caret) {
    text = String(text || "");
    var pos = typeof caret === "number" ? caret : text.length;
    var i = pos - 1;
    while (i >= 0 && /[\w./\\-]/.test(text.charAt(i))) i--;
    if (i < 0 || text.charAt(i) !== "@") return null;
    if (i > 0 && /[\w@/.\\:-]/.test(text.charAt(i - 1))) return null;
    return { start: i, query: text.slice(i + 1, pos) };
  }

  /* The text after choosing a row: the @word is replaced by "@path " and the caret goes after it. */
  function complete(text, caret, path) {
    var w = atWord(text, caret);
    if (!w) return { text: text, caret: caret };
    var before = text.slice(0, w.start), after = text.slice(typeof caret === "number" ? caret : text.length);
    var ins = "@" + path + (/^\s/.test(after) ? "" : " ");
    return { text: before + ins + after, caret: (before + ins).length };
  }

  function chipText(c) {
    if (c.refused) return "@" + c.token + ": not added (" + c.refused + ")";
    var what = c.kind === "diff" ? "git diff" : c.kind === "folder" ? "folder " + c.path : c.path;
    return "@" + c.token + " adds " + what + " (" + c.chars + " characters" + (c.cut ? ", cut" : "") + ")";
  }

  function settingsText(view) {
    if (!view) return "";
    if (!view.instructions) return "Off. The project's instruction files are not read.";
    var n = (view.found || []).length;
    return n ? "On. Found here: " + view.found.map(function (f) { return f.name; }).join(", ") + "." : "On. None of the files were found in this project.";
  }

  function renderSettings(body, ctx) {
    var h = ctx.h;
    var box = h("section", { cls: "panel", attrs: { "data-setting": "general.projectfiles" } }, h("div", { cls: "panel-head" }, h("h2", { text: "Project instruction files" })));
    box.appendChild(h("p", { cls: "hint", text: "When on, Trigami reads AGENTS.md, CLAUDE.md, .cursorrules and .github/copilot-instructions.md from the project folder at the start of a task and treats them as advice only. They can never change Trigami's safety rules, approvals, Braveheart or tools. Files over 64 KB are skipped, and only the first part of long files is used. Nothing outside the project folder is read." }));
    var line = h("p"), row = h("div", { cls: "row" });
    box.appendChild(line); box.appendChild(row);
    body.appendChild(box);
    var view = null;
    function paint() {
      line.textContent = settingsText(view);
      row.textContent = "";
      if (view && (view.skipped || []).length) view.skipped.forEach(function (s) { row.appendChild(h("p", { cls: "hint", text: s.name + " is not read: " + s.why + "." })); });
      var on = h("input", { type: "checkbox", checked: !!(view && view.instructions) });
      on.addEventListener("change", function () {
        ctx.api("PUT", "/api/projectfiles/settings", { instructions: on.checked }).then(function () { return load(); })
          .catch(function (e) { ctx.toast((e && e.message) || "That did not work", true); return load(); });
      });
      row.appendChild(h("label", null, on, " Read the project's instruction files"));
    }
    function load() {
      return ctx.api("GET", "/api/projectfiles/settings").then(function (v) { view = v; paint(); })
        .catch(function () { line.textContent = "Could not read the setting."; });
    }
    load();
  }

  /* ---- the composer: popup and chips (browser only) ---- */
  function token() { return (document.querySelector('meta[name="sh-token"]') || {}).content || ""; }
  function call(method, path, body) {
    var opts = { method: method, headers: { "Accept": "application/json" }, credentials: "same-origin" };
    if (method !== "GET") { opts.headers["X-Trigami-Token"] = token(); opts.headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(body || {}); }
    return fetch(path, opts).then(function (r) { return r.ok ? r.json() : Promise.reject(new Error("failed")); });
  }

  function attach(doc) {
    var area = doc.getElementById("task-input");
    if (!area || area.getAttribute("data-pf")) return;
    area.setAttribute("data-pf", "1");
    var pop = doc.createElement("div"), chipsBox = doc.createElement("div");
    pop.setAttribute("role", "listbox"); pop.setAttribute("aria-label", "Project files");
    pop.hidden = true; pop.style.cssText = "border:1px solid #888;background:Canvas;color:CanvasText;max-height:12em;overflow:auto;font-size:0.9em;margin:2px 0;";
    chipsBox.style.cssText = "font-size:0.85em;opacity:0.85;";
    area.parentNode.insertBefore(pop, area.nextSibling);
    area.parentNode.insertBefore(chipsBox, pop.nextSibling);
    var seq = 0, timer = null, chipTimer = null, rows = [], sel = 0;

    function hidePop() { pop.hidden = true; pop.textContent = ""; rows = []; }
    function pick(i) {
      var r = rows[i]; if (!r) return;
      var out = complete(area.value, area.selectionStart, r.path + (r.kind === "folder" ? "/" : ""));
      area.value = out.text; area.setSelectionRange(out.caret, out.caret); hidePop(); area.focus(); updateChips();
    }
    function paintPop() {
      pop.textContent = "";
      rows.forEach(function (r, i) {
        var d = doc.createElement("div");
        d.setAttribute("role", "option"); d.style.cssText = "padding:2px 8px;cursor:pointer;" + (i === sel ? "background:Highlight;color:HighlightText;" : "");
        d.textContent = (r.kind === "folder" ? "[folder] " : "") + r.path;
        d.addEventListener("mousedown", function (ev) { ev.preventDefault(); pick(i); });
        pop.appendChild(d);
      });
      pop.hidden = !rows.length;
    }
    function updatePop() {
      var w = atWord(area.value, area.selectionStart);
      if (!w) { hidePop(); return; }
      var mine = ++seq;
      call("GET", "/api/projectfiles/list?q=" + encodeURIComponent(w.query) + "&limit=12").then(function (v) {
        if (mine !== seq) return;
        rows = (v && v.items) || []; sel = 0; paintPop();
      }).catch(function () { hidePop(); });
    }
    function updateChips() {
      if (!/@[\w.]/.test(area.value)) { chipsBox.textContent = ""; return; }
      call("POST", "/api/projectfiles/resolve", { text: area.value }).then(function (v) {
        chipsBox.textContent = "";
        ((v && v.chips) || []).forEach(function (c) {
          var s = doc.createElement("div"); s.textContent = chipText(c); chipsBox.appendChild(s);
        });
      }).catch(function () { chipsBox.textContent = ""; });
    }
    area.addEventListener("input", function () {
      clearTimeout(timer); timer = setTimeout(updatePop, 120);
      clearTimeout(chipTimer); chipTimer = setTimeout(updateChips, 400);
    });
    area.addEventListener("keydown", function (ev) {
      if (pop.hidden || !rows.length) return;
      if (ev.key === "ArrowDown") { sel = (sel + 1) % rows.length; paintPop(); ev.preventDefault(); }
      else if (ev.key === "ArrowUp") { sel = (sel + rows.length - 1) % rows.length; paintPop(); ev.preventDefault(); }
      else if (ev.key === "Tab" || (ev.key === "Enter" && !ev.ctrlKey && !ev.metaKey)) { pick(sel); ev.preventDefault(); }
      else if (ev.key === "Escape") { hidePop(); ev.preventDefault(); }
    });
    area.addEventListener("blur", function () { setTimeout(hidePop, 150); });
  }

  var api = { atWord: atWord, complete: complete, chipText: chipText, settingsText: settingsText, renderSettings: renderSettings, attach: attach };

  if (typeof window !== "undefined") {
    var T = root.Trigami = root.Trigami || {};
    ["settingsSections", "cardFooter", "composerMenu", "statusLine"].forEach(function (k) { if (!Array.isArray(T[k])) T[k] = []; });
    T.settingsSections.push({ tab: "general", id: "projectfiles", render: renderSettings });
    root.TrigamiProjectFiles = api;
    if (typeof document !== "undefined") {
      if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", function () { attach(document); });
      else attach(document);
    }
  }
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})(typeof window !== "undefined" ? window : this);
