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
        li.appendChild(el("span", it.local ? "p-label local-value" : "p-label", it.label));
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

  /* Standalone previews only. No prompt routing, history, network access or code evaluation.
     Use millionths for inputs and an exact integer ratio for each result. */
  var number = "(-?(?:0|[1-9][0-9]{0,8})(?:\\.[0-9]{1,6})?)";
  var math = new RegExp("^(what is |calculate )?" + number +
    "(?: *([-+*/]) *| +(plus|minus|times|divided by) +)" + number + "\\??$", "i");
  var convert = new RegExp("^(convert )?" + number + " ([a-z]+) (?:to|in) ([a-z]+)\\??$", "i");
  var units = {
    mm: ["length", 1000], cm: ["length", 10000], m: ["length", 1000000], km: ["length", 1000000000],
    inch: ["length", 25400], inches: ["length", 25400], ft: ["length", 304800],
    g: ["mass", 1], kg: ["mass", 1000], s: ["time", 1], min: ["time", 60], h: ["time", 3600]
  };
  var unitNames = {
    millimeter: "mm", centimeter: "cm", meter: "m", kilometer: "km", foot: "ft", feet: "ft",
    gram: "g", kilogram: "kg", second: "s", minute: "min", hour: "h"
  };
  function lookup(name) {
    if (Object.prototype.hasOwnProperty.call(units, name)) return units[name];
    if (/^inch(?:es)?$/i.test(name)) return units.inch;
    var word = name.toLowerCase().replace(/s$/, "");
    return Object.prototype.hasOwnProperty.call(unitNames, word) ? units[unitNames[word]] : null;
  }
  function millionths(s) {
    var parts = s.split(".");
    return BigInt(parts[0] + ((parts[1] || "") + "000000").slice(0, 6));
  }
  function exact(n, d, suffix) {
    var scaled = n * BigInt("1000000000000");
    if (!d || scaled % d) return null;   // Never round, even for a repeating decimal.
    var value = scaled / d, negative = value < 0;
    var digits = String(negative ? -value : value).padStart(13, "0");
    var fraction = digits.slice(-12).replace(/0+$/, "");
    return { label: "Local calculator", value: (negative ? "-" : "") + digits.slice(0, -12) +
      (fraction ? "." + fraction : "") + (suffix ? " " + suffix : "") };
  }
  function preview(text, model) {
    if (typeof text !== "string" || text.length > 96 || /[^\x20-\x7e]/.test(text)) return null;
    text = text.trim();
    if (/^(?:(?:what|which) model is selected|which model is selected in trigami)\?$/i.test(text))
      return typeof model === "string" && model ? { label: "Local registry (selected model)", value: model } : null;
    if (typeof BigInt !== "function") return null;
    var numeric = /\.? (?:reply with only the number|answer with the number alone)\.$/i;
    var numberOnly = numeric.test(text);
    if (numberOnly) text = text.replace(numeric, "");
    var m = math.exec(text), scale;
    if (m) {
      if (!m[1] && (m[3] === "-" || m[3] === "/")) return null; // dates, IDs or fractions
      var a = millionths(m[2]), b = millionths(m[5]);
      scale = BigInt(1000000);
      switch ((m[3] || m[4]).toLowerCase()) {
        case "+": case "plus": return exact(a + b, scale);
        case "-": case "minus": return exact(a - b, scale);
        case "*": case "times": return exact(a * b, scale * scale);
        case "/": case "divided by": return exact(a, b);
      }
    }
    m = convert.exec(text);
    if (!m || (!m[1] && (m[3] === "m" || m[3] === "min"))) return null;
    var from = lookup(m[3]), to = lookup(m[4]);
    if (!from || !to || from[0] !== to[0]) return null;
    return exact(millionths(m[2]) * BigInt(from[1]), BigInt(1000000) * BigInt(to[1]), numberOnly ? "" : m[4]);
  }

  /* This controls speculative loading only. A prefix can never supply an answer. */
  function mayPreview(text) {
    if (typeof text !== "string" || text.length > 96 || /[^\x20-\x7e]/.test(text)) return false;
    var q = text.trim().toLowerCase();
    if (/^(?:what is |calculate |convert )?[-0-9]/.test(q)) return true;
    return ["what is ", "calculate ", "convert ", "what model is selected?",
      "which model is selected?", "which model is selected in trigami?"].some(function (s) {
      return s.indexOf(q) === 0;
    });
  }

  var api = { create: create, MAX_SHOWN: MAX_SHOWN, preview: preview, mayPreview: mayPreview };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.TrigamiTopSearch = api;
})(typeof window !== "undefined" ? window : this);
