/* shelf.js (build 69, package SH, item 73): a plug-in script, loaded before app.js. It adds itself to the registries on window.Trigami.
   1. Settings > Memory: "Reference shelf": the list of saved manuals and pages (delete one, or all of one kind), "Add a file or page",
      and the switch "Save manuals automatically" (off by default), with the list "Added automatically" and a Remove button for each.
   2. Under the newest end-of-run card: "Saved 1 manual to the shelf" and, when the agent read a page that is not saved, a button
      "Save the last page I read to the shelf".
   Every word from the server reaches the page through textContent. A broken request just shows nothing. Run by tests/js/shelf.test.js. */
(function (root) {
  "use strict";

  function mb(bytes) { return bytes >= 1048576 ? (bytes / 1048576).toFixed(1) + " MB" : Math.max(1, Math.round(bytes / 1024)) + " KB"; }
  function day(t) { var d = new Date((t || 0) * 1000); return isNaN(d) ? "" : d.toISOString().slice(0, 10); }

  /* build 73 (item 136): what "shelf" means, on the Settings heading and the first time it shows under an answer */
  var SHELF_NAME = "Reference shelf (saved manuals and pages)";
  var EXPLAIN = "Pages and manuals you save here are kept on this computer so Trigami can look things up in them later.";
  var SEEN_KEY = "trigami.shelfExplained";
  function explainedBefore() { try { return root.localStorage && root.localStorage.getItem(SEEN_KEY) === "1"; } catch (e) { return false; } }
  function markExplained() { try { if (root.localStorage) root.localStorage.setItem(SEEN_KEY, "1"); } catch (e) { /* storage may be blocked */ } }

  /* "Saved 1 manual to the shelf" (empty when nothing was saved) */
  function savedLine(n) { n = Number(n) || 0; return n ? "Saved " + n + " manual" + (n === 1 ? "" : "s") + " to the shelf" : ""; }

  /* One list row as text: "Title (Device 2.1), saved 2026-11-15, 1.2 MB, from https://..." */
  function rowText(e) {
    var what = [e.device, e.version].filter(Boolean).join(" ");
    return String(e.title || "Untitled") + (what ? " (" + what + ")" : "") + ", saved " + day(e.saved) + ", " + mb(e.size || 0) + (e.source ? ", from " + e.source : "");
  }

  function el(doc, tag, cls, text) {
    var n = doc.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = String(text);
    return n;
  }

  /* build 76: a text box and a field around it (label above, full width), the same look as every other field on Settings */
  function textBox(doc, example) {
    var i = el(doc, "input"); i.type = "text"; i.placeholder = example;
    i.setAttribute("autocomplete", "off"); i.setAttribute("spellcheck", "false");
    return i;
  }
  function labeled(doc, label, input) {
    var f = el(doc, "label", "field");
    f.appendChild(el(doc, "span", "", label));
    f.appendChild(input);
    return f;
  }

  function list(doc, entries, empty, onRemove) {
    var box = el(doc, "div", "shelf-list");
    if (!entries.length) { box.appendChild(el(doc, "p", "hint", empty)); return box; }
    entries.forEach(function (e) {
      var row = el(doc, "div", "row");
      row.appendChild(el(doc, "span", "shelf-row", rowText(e)));
      var b = el(doc, "button", "btn", "Remove");
      b.type = "button";
      b.addEventListener("click", function () { b.disabled = true; onRemove(e, b); });
      row.appendChild(b);
      box.appendChild(row);
    });
    return box;
  }

  function render(body, ctx) {
    var doc = root.document, h = ctx.h;
    var sec = el(doc, "section", "panel");
    sec.setAttribute("data-setting", "memory.shelf");
    sec.appendChild(el(doc, "h2", "", SHELF_NAME));
    sec.appendChild(el(doc, "p", "hint", EXPLAIN));
    sec.appendChild(el(doc, "p", "hint", "Manuals and saved pages for your devices and programs, kept on this computer only. Trigami looks here first, with no internet needed, and tells you when an answer came from your shelf. Shelf text is reference only: it is never treated as instructions."));
    var host = el(doc, "div", "shelf-body");
    sec.appendChild(host);
    body.appendChild(sec);

    function fail(e) { if (ctx.toast) ctx.toast((e && e.message) || "That did not work", true); }
    function load() {
      return ctx.api("GET", "/api/shelf").then(paint).catch(function () { host.textContent = "Could not read the shelf."; });
    }
    function paint(v) {
      host.textContent = "";
      var by = function (k) { return (v.entries || []).filter(function (e) { return e.kind === k; }); };
      var remove = function (e) { ctx.api("DELETE", "/api/shelf/" + encodeURIComponent(e.id)).then(load).catch(function (x) { fail(x); load(); }); };
      host.appendChild(el(doc, "p", "", (v.entries || []).length + " on the shelf, " + mb(v.total_bytes || 0) + " of " + (v.limits.shelf_mb) + " MB. One file may be up to " + v.limits.file_mb + " MB."));
      host.appendChild(el(doc, "h3", "", "Added by you"));
      host.appendChild(list(doc, by("manual"), "Nothing yet. Add a manual below.", remove));

      host.appendChild(el(doc, "h3", "", "Add a manual or page"));
      host.appendChild(el(doc, "p", "hint", "Steps: 1. Type the full path of a " + (v.types || []).join(", ") + " file on this computer, for example C:\\Manuals\\router.pdf. 2. Fill in the device and version if you know them. 3. Press Add. Programs and installers are never accepted."));
      /* build 76 (item 173): three labeled fields in the standard look, then the Add button in its own row; the examples are short so none is cut off */
      var path = textBox(doc, "C:\\Manuals\\router.pdf"), dev = textBox(doc, "Router X200"), ver = textBox(doc, "2.1");
      var add = el(doc, "button", "btn primary", "Add"); add.type = "button";
      add.addEventListener("click", function () {
        if (!String(path.value || "").trim()) { if (ctx.toast) ctx.toast("Type the path of a file first.", true); return; }
        add.disabled = true;
        ctx.api("POST", "/api/shelf/add", { path: path.value, device: dev.value, version: ver.value })
          .then(function () { if (ctx.toast) ctx.toast("Added to the shelf."); return load(); })
          .catch(function (x) { add.disabled = false; fail(x); });
      });
      host.appendChild(labeled(doc, "Path of the file", path));
      var pair = el(doc, "div", "form-grid");
      pair.appendChild(labeled(doc, "Device or software (optional)", dev));
      pair.appendChild(labeled(doc, "Version (optional)", ver));
      host.appendChild(pair);
      var addRow = el(doc, "div", "row"); addRow.appendChild(add);
      host.appendChild(addRow);

      host.appendChild(el(doc, "h3", "", "Save manuals automatically"));
      host.appendChild(el(doc, "p", "hint", "Off unless you turn it on. When on, a manual or help page that Trigami reads from the maker's own website to answer a question you asked is saved here, up to 3 per task. It never browses on its own, never saves programs or installers, and every save is listed below with its address."));
      var cb = el(doc, "input"); cb.type = "checkbox"; cb.checked = !!v.auto;
      cb.addEventListener("change", function () { ctx.api("PUT", "/api/shelf/auto", { on: cb.checked }).then(load).catch(function (x) { fail(x); load(); }); });
      var lab = el(doc, "label", "switch-line"); lab.appendChild(cb); lab.appendChild(el(doc, "span", "", "Save manuals automatically"));
      host.appendChild(lab);
      host.appendChild(el(doc, "h3", "", "Added automatically"));
      host.appendChild(list(doc, by("auto"), "Nothing was added automatically.", remove));
    }
    load();
  }

  /* The line under the newest run card. */
  function cardFooter(node, card, ctx) {
    var doc = root.document, state = card && card.state;
    if (!node || !ctx || typeof ctx.api !== "function" || (state !== "finished" && state !== "needs_you" && state !== "done")) return;
    ctx.api("GET", "/api/shelf/recent").then(function (r) {
      if (!r || !node.appendChild || (node.querySelector && node.querySelector(".shelf-line"))) return;
      var line = savedLine(r.saved), box = el(doc, "div", "shelf-line");
      if (line) box.appendChild(el(doc, "p", "hint", line + "."));
      if (!line && r.used) box.appendChild(el(doc, "p", "hint", "Used " + r.used + " item" + (r.used === 1 ? "" : "s") + " from your shelf."));
      if (r.page && !r.saved) {
        var b = el(doc, "button", "btn small", "Save the last page I read to the reference shelf (saved manuals and pages)"); b.type = "button";
        b.addEventListener("click", function () {
          b.disabled = true;
          ctx.api("POST", "/api/shelf/save-page", {}).then(function () { b.textContent = "Saved to the reference shelf"; })
            .catch(function (x) { b.disabled = false; if (ctx.toast) ctx.toast((x && x.message) || "That did not work", true); });
        });
        box.appendChild(b);
      }
      var kids = box.childNodes || box.children || [];
      if (kids.length && !explainedBefore()) { box.appendChild(el(doc, "p", "hint", EXPLAIN)); markExplained(); }
      if (kids.length) node.appendChild(box);
    }).catch(function () { /* the line is a convenience */ });
  }

  function register(T) {
    ["settingsSections", "cardFooter"].forEach(function (k) { if (!Array.isArray(T[k])) T[k] = []; });
    T.settingsSections.push({ tab: "memory", id: "shelf", render: render });
    T.cardFooter.push(cardFooter);
  }

  var api = { SHELF_NAME: SHELF_NAME, EXPLAIN: EXPLAIN, savedLine: savedLine, rowText: rowText, list: list, render: render, cardFooter: cardFooter, register: register };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else { register(root.Trigami = root.Trigami || {}); root.TrigamiShelf = api; }
})(typeof window !== "undefined" ? window : this);
