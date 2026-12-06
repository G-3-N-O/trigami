/* copy.js (build 76, items 170 and 173): one place for "Copy" on Settings. A plug-in script, loaded before every other script.
   copyText(text) puts text on the clipboard and says whether it worked. It uses navigator.clipboard when the page is a secure context
   (https, or localhost); a page opened over the home network by plain http has no navigator.clipboard, so it falls back to a hidden
   text box that is selected and copied with document.execCommand("copy").
   copyButton(h, text, opts) is a small "Copy" button that says "Copied" for a moment. valueRow(h, text, opts) is a value a person carries
   somewhere else: one selectable piece in a monospace face, with a Copy button, and a link that opens in a new tab when opts.href is set.
   Never use these for the auth token: the token is not shown on Settings and gets no copy button.
   Words reach the page through textContent only. Run by tests/js/copy.test.js. */
(function (root) {
  "use strict";

  function envOf(env) {
    env = env || {};
    var win = env.window || (typeof window !== "undefined" ? window : null);
    var doc = env.document || (win && win.document) || (typeof document !== "undefined" ? document : null);
    return { win: win, doc: doc };
  }

  /* The fallback: select the text in a hidden box and ask the browser to copy the selection. */
  function viaSelection(doc, text) {
    if (!doc || !doc.body || typeof doc.createElement !== "function") return false;
    var ta = null, ok = false, active = null;
    try {
      active = doc.activeElement || null;
      ta = doc.createElement("textarea");
      ta.value = text;
      ta.className = "copy-scratch";
      ta.setAttribute("readonly", "readonly");
      ta.setAttribute("aria-hidden", "true");
      doc.body.appendChild(ta);
      ta.select();
      if (typeof ta.setSelectionRange === "function") ta.setSelectionRange(0, text.length);
      ok = !!(typeof doc.execCommand === "function" && doc.execCommand("copy"));
    } catch (e) { ok = false; }
    try { if (ta && ta.parentNode) ta.parentNode.removeChild(ta); } catch (e2) { /* already gone */ }
    try { if (active && typeof active.focus === "function") active.focus(); } catch (e3) { /* focus is a courtesy */ }
    return ok;
  }

  /* Resolves true when the text is on the clipboard, false when the browser refused. */
  function copyText(text, env) {
    var e = envOf(env), value = String(text == null ? "" : text);
    var nav = e.win && e.win.navigator;
    if (nav && nav.clipboard && typeof nav.clipboard.writeText === "function" && e.win.isSecureContext !== false) {
      try {
        return Promise.resolve(nav.clipboard.writeText(value)).then(function () { return true; }, function () { return viaSelection(e.doc, value); });
      } catch (err) { /* fall through to the selection route */ }
    }
    return Promise.resolve(viaSelection(e.doc, value));
  }

  /* A small "Copy" button. Shows "Copied" for about a second and a half, or "Not copied" when the browser said no. */
  function copyButton(h, text, opts) {
    opts = opts || {};
    var label = opts.label || "Copy", btn;
    var timer = null;
    function flash(msg) {
      btn.textContent = msg;
      if (timer && typeof clearTimeout === "function") clearTimeout(timer);
      if (typeof setTimeout === "function") timer = setTimeout(function () { btn.textContent = label; timer = null; }, 1500);
      if (timer && typeof timer.unref === "function") timer.unref();   /* node tests: do not hold the process open */
    }
    btn = h("button", { type: "button", cls: "btn copy-btn", text: label, attrs: { "aria-label": opts.aria || (opts.label ? opts.label : label + (opts.what ? " " + opts.what : "")), "data-copy": "1" }, on: { click: function () {
      var value = typeof text === "function" ? text() : text;
      copyText(value, opts.env).then(function (ok) {
        flash(ok ? "Copied" : "Not copied");
        if (typeof opts.onResult === "function") opts.onResult(ok);
      });
    } } });
    return btn;
  }

  /* One value to carry elsewhere: [value, Copy]. opts: href (makes the value a link that opens in a new tab), label (a small caption above),
     what (the button's spoken name, for example "the address"), copyLabel (the button's text, default "Copy"), mono (default true). */
  function valueRow(h, text, opts) {
    opts = opts || {};
    var mono = opts.mono !== false;
    var valueCls = "copy-value" + (mono ? " mono" : "");
    var shown = opts.href
      ? h("a", { cls: valueCls, href: opts.href, target: "_blank", rel: "noopener noreferrer", text: String(text) })
      : h("span", { cls: valueCls, text: String(text), attrs: { tabindex: "0" } });
    var line = h("div", { cls: "copy-row" }, shown, copyButton(h, String(text), { what: opts.what, label: opts.copyLabel, env: opts.env }));
    if (!opts.label) return line;
    return h("div", { cls: "copy-block" }, h("span", { cls: "copy-label", text: opts.label }), line);
  }

  var api = { copyText: copyText, copyButton: copyButton, valueRow: valueRow };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.TrigamiCopy = api;
})(typeof window !== "undefined" ? window : this);
