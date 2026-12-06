"use strict";
/* Pausing the settings Braveheart overrides (Settings > Safety). While Braveheart is on, the controls it replaces are
   disabled and grayed out, with one line above them saying why. The saved values stay in the controls (they are read
   from the settings underneath the overlay), so turning Braveheart off brings them back, and a save never writes the
   overlay. No DOM lookups: callers pass the nodes they built. */
(function (root) {
  var MARK = "data-paused-by";
  var FORM = { select: 1, input: 1, button: 1, textarea: 1 };
  var NOTICE = "Braveheart is on: these settings are paused until you turn it off.";

  function walk(node, fn) {
    if (!node) return;
    fn(node);
    var kids = node.children || [];
    for (var i = 0; i < kids.length; i++) walk(kids[i], fn);
  }
  function hasClass(n, c) { return (" " + (n.className || "") + " ").indexOf(" " + c + " ") >= 0; }

  /* Disable every form control under each node and dim the node. Values and checked states are not touched. */
  function pause(nodes) {
    (nodes || []).forEach(function (top) {
      if (!top) return;
      walk(top, function (n) {
        if (FORM[String(n.tagName || "").toLowerCase()] && !n.disabled) { n.disabled = true; n.setAttribute(MARK, "braveheart"); }
      });
      if (!hasClass(top, "paused")) top.className = ((top.className || "") + " paused").trim();
      top.setAttribute("aria-disabled", "true");
    });
  }
  /* Undo exactly what pause() did, leaving controls that were disabled for another reason alone. */
  function resume(nodes) {
    (nodes || []).forEach(function (top) {
      if (!top) return;
      walk(top, function (n) {
        if (n.getAttribute && n.getAttribute(MARK) === "braveheart") { n.disabled = false; n.removeAttribute(MARK); }
      });
      top.className = (top.className || "").split(" ").filter(function (c) { return c && c !== "paused"; }).join(" ");
      top.removeAttribute("aria-disabled");
    });
  }
  function notice(doc) {
    doc = doc || document;
    var p = doc.createElement("p");
    p.className = "hint paused-note";
    p.setAttribute("role", "status");
    p.textContent = NOTICE;
    return p;
  }

  /* The Braveheart marker (replaces the full-width red banner): a 3 px strip along the top of the window and a "Braveheart on"
     pill in the header whose panel holds the same details and a one-click "Turn Braveheart off". Present for as long as
     Braveheart is on. parts: { strip, pill, panel } (existing nodes); opts: { on, lines, canTurnOff, onTurnOff, doc }.
     The screen-reader text is the same as the old banner: the strip carries the first banner line as hidden text. */
  var BH_HEAD = "BRAVEHEART IS ON: Trigami allows everything except the restrictions you kept";
  function isBraveheartLines(lines) {
    return Array.isArray(lines) && lines.length > 0 && /BRAVEHEART IS ON/.test(String(lines[0]));
  }
  function clearNode(n) { while (n.firstChild) n.removeChild(n.firstChild); }
  function bravebar(parts, opts) {
    var doc = opts.doc || document, on = !!opts.on;
    var lines = (opts.lines || []).filter(Boolean);
    var head = lines.length ? lines[0].replace(/^!+\s*|\s*!+$/g, "") : BH_HEAD;
    parts.strip.hidden = !on; parts.pill.hidden = !on;
    clearNode(parts.strip);
    if (!on) { parts.panel.hidden = true; clearNode(parts.panel); parts.pill.setAttribute("aria-expanded", "false"); return; }
    var sr = doc.createElement("span"); sr.className = "sr-only"; sr.textContent = head;
    parts.strip.appendChild(sr);
    parts.pill.setAttribute("aria-label", head + ". Show details.");
    parts.pill.setAttribute("title", head);
    clearNode(parts.panel);
    var rest = lines.length ? lines : [head];
    rest.forEach(function (l, i) {
      var p = doc.createElement("p"); p.textContent = i === 0 ? head : l; if (i === 0) p.className = "bh-head"; parts.panel.appendChild(p);
    });
    if (opts.canTurnOff) {
      var b = doc.createElement("button"); b.setAttribute("type", "button"); b.className = "btn small deny bh-off"; b.textContent = "Turn Braveheart off";
      b.addEventListener("click", function () { if (opts.onTurnOff) opts.onTurnOff(); });
      parts.panel.appendChild(b);
    } else {
      var n = doc.createElement("p"); n.className = "hint"; n.textContent = "It is on because config.toml says braveheart = true. Remove that line to turn it off."; parts.panel.appendChild(n);
    }
  }

  var api = { pause: pause, resume: resume, notice: notice, NOTICE: NOTICE, bravebar: bravebar, isBraveheartLines: isBraveheartLines };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.TrigamiPause = api;
})(typeof window !== "undefined" ? window : this);
