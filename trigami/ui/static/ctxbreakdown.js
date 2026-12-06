"use strict";
/* The context breakdown (build 61): click or tap the context bar to see what fills the model's memory, in tokens and
   percent, with a "Compact now" button. The numbers come from the `context_pct` event (`parts`); nothing is computed
   here beyond percentages. Tests: tests/js/ctxbreakdown.test.js. */
(function (root) {
  var ROWS = [
    ["instructions", "Instructions", "Trigami's rules for the model"],
    ["tools", "Tools", "What the model can use"],
    ["notes", "Project notes", "Memory and instruction files"],
    ["conversation", "Conversation", "Your messages and the replies"],
    ["tool_results", "Tool results", "Pages, files and command output"],
    ["buffer", "Compaction buffer", "Kept free so older steps can be summarized"],
    ["free", "Free", "Room left before compaction"]
  ];

  function fmt(n) { return Math.round(n).toLocaleString("en-US"); }
  function fmtPct(p) { if (p > 0 && p < 0.05) return "<0.1%"; return (p >= 10 ? Math.round(p) : Math.round(p * 10) / 10) + "%"; }

  /* d: the context_pct event. null when there is no breakdown (an older agent, or no window to measure against).
     st: { running, pending } from the page. */
  function view(d, st) {
    st = st || {};
    if (!d || typeof d !== "object" || !d.parts || typeof d.parts !== "object") return null;
    var win = Number(d.window);
    if (!isFinite(win) || win <= 0) return null;
    var rows = [], sum = 0;
    ROWS.forEach(function (r) {
      var t = Number(d.parts[r[0]]);
      if (!isFinite(t) || t < 0) t = 0;
      sum += t;
      rows.push({ key: r[0], label: r[1], tip: r[2], tokens: t, pct: t * 100 / win });
    });
    var used = Number(d.used);
    var hint = "", can = false;
    if (!st.running) hint = "Nothing to compact between tasks: each new task starts from a short summary of the chat.";
    else if (st.pending) hint = "Compacting at the next step.";
    else if (d.can_compact === false) hint = "Nothing to compact yet.";
    else can = true;
    return { rows: rows, total: win, sum: sum, used: isFinite(used) ? used : null, pct: isFinite(Number(d.pct)) ? Number(d.pct) : null,
             canCompact: can, hint: hint, pending: !!st.pending };
  }

  function el(doc, tag, cls, text) {
    var n = doc.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }

  /* Rebuild the panel body from a view. onCompact() is called by the button. */
  function render(panel, v, onCompact, doc) {
    doc = doc || (typeof document !== "undefined" ? document : null);
    panel.textContent = "";
    if (!v) {
      panel.appendChild(el(doc, "p", "ctx-empty", "The breakdown appears once a task has started."));
      return panel;
    }
    var head = el(doc, "div", "ctx-head");
    head.appendChild(el(doc, "strong", null, "What fills the model's memory"));
    head.appendChild(el(doc, "span", "ctx-total", (v.used != null ? fmt(v.used) + " used of " : "") + fmt(v.total) + " tokens"));
    panel.appendChild(head);
    var list = el(doc, "ul", "ctx-rows");
    v.rows.forEach(function (r) {
      var li = el(doc, "li", "ctx-row ctx-" + r.key);
      li.setAttribute("data-part", r.key);
      var sw = el(doc, "span", "ctx-swatch");
      sw.setAttribute("aria-hidden", "true");
      li.appendChild(sw);
      var name = el(doc, "span", "ctx-name", r.label);
      name.setAttribute("title", r.tip);
      li.appendChild(name);
      li.appendChild(el(doc, "span", "ctx-tok", fmt(r.tokens)));
      li.appendChild(el(doc, "span", "ctx-pct", fmtPct(r.pct)));
      list.appendChild(li);
    });
    panel.appendChild(list);
    var foot = el(doc, "div", "ctx-foot");
    var btn = el(doc, "button", "ctx-compact", v.pending ? "Compacting..." : "Compact now");
    btn.setAttribute("type", "button");
    btn.setAttribute("data-action", "compact");
    if (!v.canCompact) btn.disabled = true;
    if (onCompact) btn.addEventListener("click", function () { if (!btn.disabled) { btn.disabled = true; onCompact(); } });
    foot.appendChild(btn);
    if (v.hint) foot.appendChild(el(doc, "span", "ctx-hint", v.hint));
    panel.appendChild(foot);
    return panel;
  }

  /* "Summarized older steps to make room" plus the before and after sizes when the agent measured them. */
  function compactNote(base, d) {
    var b = d && Number(d.tokens_before), a = d && Number(d.tokens_after);
    if (!(b > 0) || !isFinite(a)) return base;
    return base + " (about " + fmt(b) + " tokens before, " + fmt(a) + " after)";
  }

  /* The page side: a panel opened by clicking or tapping the context bar. opts: { getEvent(), getState() -> {running},
     compact() -> Promise }. Returns { refresh, pending(bool), toggle, close }. */
  function mount(opts, doc) {
    doc = doc || document;
    var panel = null, open = false, pending = false, lastSig = null;
    function build() {
      panel = el(doc, "div", "ctx-panel");
      panel.id = "ctx-panel";
      panel.setAttribute("role", "dialog");
      panel.setAttribute("aria-label", "Context breakdown");
      panel.hidden = true;
      doc.body.appendChild(panel);
    }
    function refresh(force) {
      if (!panel) return;
      panel.hidden = !open;
      if (!open) { lastSig = null; return; }
      var st = opts.getState() || {};
      var v = view(opts.getEvent(), { running: !!st.running, pending: pending });
      var sig = JSON.stringify(v);
      if (sig === lastSig && !force) return;
      lastSig = sig;
      render(panel, v, function () {
        pending = true;
        Promise.resolve(opts.compact()).then(function () { refresh(true); }, function () { pending = false; refresh(true); });
        refresh(true);
      }, doc);
    }
    function toggle() { if (!panel) build(); open = !open; refresh(true); }
    function close() { open = false; refresh(true); }
    if (doc.addEventListener) {
      doc.addEventListener("click", function (e) {
        var t = e.target, inMeter = false, inPanel = false;
        while (t && t !== doc) {
          if (t.getAttribute && t.getAttribute("data-meter") === "context") inMeter = true;
          if (t === panel) inPanel = true;
          t = t.parentNode;
        }
        if (inMeter) toggle(); else if (open && !inPanel) close();
      });
      doc.addEventListener("keydown", function (e) {
        var t = e.target;
        if (e.key === "Escape" && open) { close(); return; }
        if ((e.key === "Enter" || e.key === " ") && t && t.getAttribute && t.getAttribute("data-meter") === "context") { e.preventDefault(); toggle(); }
      });
    }
    return { refresh: refresh, toggle: toggle, close: close, setPending: function (b) { pending = !!b; refresh(true); } };
  }

  var api = { mount: mount, view: view, render: render, compactNote: compactNote, ROWS: ROWS, fmtPct: fmtPct };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.TrigamiCtx = api;
})(typeof window !== "undefined" ? window : this);
