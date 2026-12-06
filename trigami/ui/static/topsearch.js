"use strict";
/* The inline search field in the top bar (build 36). Type right there; the results drop down under the field.
   No modal. Ctrl+K focuses the field. This module is only the behavior: the items and the matching come from the
   page (app.js builds them from the same list the old popup used), so the tests can drive it with a fake DOM. */
(function (root) {
  var MAX_SHOWN = 12;

  /* opts: { input, list, doc, items: () => [{group,label,hint,run}], match: (items, q) => items, run: (item) => void } */
  function create(opts) {
    var input = opts.input, list = opts.list, doc = opts.doc;
    var shown = [], sel = 0, open = false;

    function el(tag, cls, text) { var n = doc.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; }
    function clearList() { while (list.firstChild) list.removeChild(list.firstChild); }

    function setOpen(on) {
      open = !!on;
      list.hidden = !open;
      input.setAttribute("aria-expanded", open ? "true" : "false");
      if (!open) input.removeAttribute("aria-activedescendant");
    }

    function mark() {
      var kids = list.children || [];
      var idx = 0;
      for (var i = 0; i < kids.length; i++) {
        var li = kids[i];
        if (li.getAttribute("role") !== "option") continue;
        var on = idx === sel;
        li.setAttribute("aria-selected", on ? "true" : "false");
        if (on) {
          input.setAttribute("aria-activedescendant", li.id || "");
          if (li.scrollIntoView) li.scrollIntoView({ block: "nearest" });
        }
        idx++;
      }
    }

    function draw() {
      clearList();
      var q = String(input.value || "");
      var all = opts.match(opts.items(), q);
      shown = all.slice(0, MAX_SHOWN);
      if (sel >= shown.length) sel = Math.max(0, shown.length - 1);
      if (!shown.length) {
        var none = el("li", "palette-empty", "Nothing matches. Try a simpler word, such as safety, theme or model.");
        none.setAttribute("role", "presentation");
        list.appendChild(none);
        setOpen(true);
        return;
      }
      var searching = q.trim() !== "", lastGroup = "";
      shown.forEach(function (it, i) {
        if (!searching && it.group !== lastGroup) {
          lastGroup = it.group;
          var g = el("li", "palette-group", it.group);
          g.setAttribute("role", "presentation");
          list.appendChild(g);
        }
        var li = el("li", "palette-item");
        li.id = "tsr-" + i;
        li.setAttribute("role", "option");
        li.setAttribute("aria-selected", i === sel ? "true" : "false");
        if (searching) li.appendChild(el("span", "p-hint", it.group));
        li.appendChild(el("span", "p-label", it.label));
        if (it.hint) li.appendChild(el("span", "p-hint", it.hint));
        li.addEventListener("mousedown", function (e) { if (e && e.preventDefault) e.preventDefault(); choose(i); });
        li.addEventListener("mousemove", function () { if (sel !== i) { sel = i; mark(); } });
        list.appendChild(li);
      });
      setOpen(true);
      mark();
    }

    function close() { setOpen(false); }

    function choose(i) {
      var it = shown[i];
      if (!it) return;
      input.value = "";
      close();
      if (input.blur) input.blur();
      opts.run(it);
    }

    input.addEventListener("input", function () { sel = 0; draw(); });
    input.addEventListener("focus", function () { sel = 0; draw(); });
    input.addEventListener("blur", function () { close(); });
    input.addEventListener("keydown", function (e) {
      if (e.key === "ArrowDown") {
        if (e.preventDefault) e.preventDefault();
        if (!open) draw(); else if (shown.length) { sel = (sel + 1) % shown.length; mark(); }
      } else if (e.key === "ArrowUp") {
        if (e.preventDefault) e.preventDefault();
        if (open && shown.length) { sel = (sel - 1 + shown.length) % shown.length; mark(); }
      } else if (e.key === "Enter") {
        if (e.preventDefault) e.preventDefault();
        if (open) choose(sel);
      } else if (e.key === "Escape") {
        if (open || input.value) { if (e.preventDefault) e.preventDefault(); if (e.stopPropagation) e.stopPropagation(); }
        input.value = "";
        close();
        if (input.blur) input.blur();
      }
    });

    setOpen(false);
    return {
      focus: function () { if (input.focus) input.focus(); if (input.select) input.select(); },
      close: close,
      isOpen: function () { return open; },
      redraw: function () { if (open) draw(); }
    };
  }

  var api = { create: create, MAX_SHOWN: MAX_SHOWN };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.TrigamiTopSearch = api;
})(typeof window !== "undefined" ? window : this);
