/* undo.js (build 69, package B3): a plug-in script, loaded before app.js. It adds itself to the registries on window.Trigami.
   Under the newest end-of-run card, when the run changed files in this project folder: an "Undo" button, and a small list of the
   changes with "Show what changed" (a diff), "Undo one file", and a box "also undo my later changes".
   Files on other machines and files outside the project are not covered, and the page says so. Text only reaches the page through
   textContent. Local screen only: the server refuses these calls from another device. */
(function (root) {
  "use strict";

  function el(doc, tag, cls, text) {
    var n = doc.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = String(text);
    return n;
  }

  function isLastCard(node) {
    var n = node && node.nextElementSibling, cls = node && node.className;
    while (n) {
      if (cls && n.className === cls) return false;
      n = n.nextElementSibling;
    }
    return true;
  }

  var KIND = { created: "new file", deleted: "deleted", changed: "changed" };
  function kindWords(k) { return KIND[k] || k; }

  function summary(files) {
    var n = files.length;
    return n === 1 ? "1 file changed in this task." : n + " files changed in this task.";
  }

  function resultWords(r) {
    var parts = [];
    var done = ((r.restored || []).length) + ((r.removed || []).length);
    if (done) parts.push(done === 1 ? "1 file put back." : done + " files put back.");
    if ((r.kept || []).length) parts.push((r.kept.length === 1 ? "1 file you changed afterwards was kept." : r.kept.length + " files you changed afterwards were kept."));
    if ((r.skipped || []).length) parts.push(r.skipped.length === 1 ? "1 file could not be undone." : r.skipped.length + " files could not be undone.");
    if (!parts.length) parts.push("Nothing needed undoing.");
    return parts.join(" ");
  }

  /* The panel: info is the answer of GET /api/undo/last. ctx.api(method, path, body) returns a promise. */
  function build(doc, info, ctx) {
    var box = el(doc, "div", "undo-box");
    box.setAttribute("role", "group");
    box.setAttribute("aria-label", "undo this run's file changes");
    var line = el(doc, "p", "hint undo-line", summary(info.files));
    box.appendChild(line);
    var row = el(doc, "div", "undo-buttons");
    var undoBtn = el(doc, "button", "btn small", "Undo this run");
    undoBtn.type = "button";
    var showBtn = el(doc, "button", "btn small", "Show what changed");
    showBtn.type = "button";
    row.appendChild(undoBtn);
    row.appendChild(showBtn);
    box.appendChild(row);
    var later = el(doc, "label", "hint undo-later");
    var cb = el(doc, "input");
    cb.type = "checkbox";
    later.appendChild(cb);
    later.appendChild(doc.createTextNode(" Also undo my later changes"));
    box.appendChild(later);
    var list = el(doc, "ul", "undo-files");
    list.hidden = true;
    box.appendChild(list);
    var note = el(doc, "p", "hint undo-note", String(info.note || ""));
    box.appendChild(note);

    function say(t) { line.textContent = t; }
    function also() { return !!cb.checked; }

    function fail(e) { say("Could not undo that: " + String((e && e.message) || "try again") + "."); undoBtn.disabled = false; }

    undoBtn.addEventListener("click", function () {
      undoBtn.disabled = true;
      ctx.api("POST", "/api/undo/run", { run: info.run, also_later: also() }).then(function (r) {
        say(resultWords(r || {}) + (r && r.undo_run ? " Press Undo again below to bring the changes back." : ""));
        list.hidden = true;
        if (r && r.undo_run) {
          undoBtn.textContent = "Bring the changes back";
          undoBtn.onclick = null;
          var redo = r.undo_run;
          var again = undoBtn.cloneNode(true);
          undoBtn.parentNode.replaceChild(again, undoBtn);
          again.disabled = false;
          again.addEventListener("click", function () {
            again.disabled = true;
            ctx.api("POST", "/api/undo/run", { run: redo, also_later: also() }).then(function (r2) {
              say(resultWords(r2 || {}));
              again.remove();
            }).catch(function (e) { fail(e); again.disabled = false; });
          });
        }
      }).catch(fail);
    });

    showBtn.addEventListener("click", function () {
      if (!list.hidden) { list.hidden = true; return; }
      list.textContent = "";
      list.hidden = false;
      info.files.forEach(function (f) {
        var li = el(doc, "li", "undo-file");
        li.appendChild(el(doc, "span", "undo-name", f.path + " (" + kindWords(f.kind) + ")" + (f.later ? ", changed again since" : "")));
        var d = el(doc, "button", "btn small", "Show");
        d.type = "button";
        var pre = el(doc, "pre", "undo-diff");
        pre.hidden = true;
        d.addEventListener("click", function () {
          if (!pre.hidden) { pre.hidden = true; return; }
          ctx.api("GET", "/api/undo/diff?run=" + encodeURIComponent(info.run) + "&path=" + encodeURIComponent(f.path)).then(function (r) {
            var one = (r && r.files && r.files[0]) || null;
            pre.textContent = one ? one.diff : "(no difference)";
            pre.hidden = false;
          }).catch(function () { pre.textContent = "Could not read the difference."; pre.hidden = false; });
        });
        li.appendChild(d);
        if (f.undoable) {
          var u = el(doc, "button", "btn small", "Undo one file");
          u.type = "button";
          u.addEventListener("click", function () {
            u.disabled = true;
            ctx.api("POST", "/api/undo/file", { run: info.run, path: f.path, also_later: also() }).then(function (r) {
              say(resultWords(r || {}));
              li.remove();
            }).catch(function (e) { fail(e); u.disabled = false; });
          });
          li.appendChild(u);
        } else {
          li.appendChild(el(doc, "span", "hint", " (cannot be undone: too large to save)"));
        }
        li.appendChild(pre);
        list.appendChild(li);
      });
    });
    return box;
  }

  function cardFooter(node, card, ctx) {
    var state = card && card.state;
    if (!node || !ctx || typeof ctx.api !== "function" || state === "running") return;
    var doc = root.document;
    ctx.api("GET", "/api/undo/last").then(function (info) {
      var files = (info && info.files) || [];
      if (!files.length || !isLastCard(node) || (node.querySelector && node.querySelector(".undo-box"))) return;
      node.appendChild(build(doc, info, ctx));
    }).catch(function () { /* the buttons are a convenience */ });
  }

  function register(T) {
    if (!Array.isArray(T.cardFooter)) T.cardFooter = [];
    T.cardFooter.push(cardFooter);
  }

  var api = { build: build, cardFooter: cardFooter, summary: summary, resultWords: resultWords, register: register };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else { register(root.Trigami = root.Trigami || {}); root.TrigamiUndo = api; }
})(typeof window !== "undefined" ? window : this);
