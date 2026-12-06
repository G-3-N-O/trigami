/* Trigami GUI: the choice cards (the Windows admin prompt, the admin helper, a saved login, ...) and the waiting line (build 38a).
   Loaded before app.js, which calls TrigamiAdmin.init(helpers). A confirm whose payload has `choices` (always a locked rule:
   admin.prompt, admin.helper, vault.fill, desktop.act, ...) is drawn here with one button per choice instead of Allow and Deny;
   there is no "don't ask again" tick and no "allow all" button, because the server never lets those answer these cards. The heading
   is the payload's own `title` when the server sends one, else it comes from the rule (see heading()). Text only through textContent (the
   h() helper), no style attributes. All decisions are made on the server; this file only shows the card and posts the
   id of the button that was pressed. */
(function (root) {
  "use strict";
  var C = null;
  var waitMsg = null;

  function init(helpers) { C = helpers; }

  var NEUTRAL = "This needs your answer";
  var HEADINGS = {
    "admin.prompt": "Windows will ask for administrator approval",
    "admin.helper": "Install with the admin helper",
    "vault.fill": "Sign in with a saved login?",
    "vault.after": "Sign in with a saved login?",
    "desktop.act": "Use a program on this computer?"
  };

  /* The card's heading: a title sent in the payload wins, then the rule's own heading, else a neutral one (never the Windows wording). */
  function heading(c) {
    var t = c && typeof c.title === "string" ? c.title.trim() : "";
    if (t) return t;
    var r = c && c.rule;
    return typeof r === "string" && Object.prototype.hasOwnProperty.call(HEADINGS, r) ? HEADINGS[r] : NEUTRAL;
  }

  /* The card. `send(q, choiceId, buttons)` posts the answer (app.js owns the request). */
  function card(q, active, send) {
    var c = q.c;
    var box = C.h("div", { cls: "confirm admin-prompt", attrs: { "data-confirm": c.id } });
    box.appendChild(C.h("h3", { text: heading(c) }));
    box.appendChild(C.h("p", { text: String(c.reason || "") }));
    if (c.args_text) box.appendChild(C.h("pre", { cls: "out args", text: C.clip(c.args_text, 600) }));
    box.appendChild(C.h("p", { cls: "hint", text: "This question is never answered automatically, not even in Braveheart." }));
    var buttons = [];
    var row = C.h("div", { cls: "confirm-actions" });
    (c.choices || []).forEach(function (ch, i) {
      var b = C.h("button", { type: "button", cls: "btn" + (i === 0 ? " primary" : ""), text: String(ch.label || ch.id), attrs: { "data-choice": String(ch.id) }, on: { click: function () {
        buttons.forEach(function (x) { x.disabled = true; });
        send(q, String(ch.id), buttons);
      } } });
      buttons.push(b);
      row.appendChild(b);
    });
    var cd = C.h("span", { cls: "countdown", attrs: { "data-expires": String(q.expiresAt) } });
    row.appendChild(cd);
    box.appendChild(row);
    box._deny = buttons[buttons.length - 1] || null;  /* app.js focuses this when the card opens in a dialog */
    box._allow = buttons[0] || null;
    return box;
  }

  /* "admin_wait": a command is waiting for a Windows admin prompt. One line in the chat while it lasts. */
  function wait(p) {
    var on = !!(p && p.active);
    if (on) {
      if (waitMsg && waitMsg.parentNode) return;
      waitMsg = C.addMsg("system admin-wait", "Waiting for a Windows admin prompt. Answer it on this PC's screen; the command cannot go on until then.");
      if (waitMsg) waitMsg.setAttribute("aria-live", "polite");
    } else if (waitMsg) {
      if (waitMsg.parentNode) waitMsg.remove();
      waitMsg = null;
    }
  }

  function waiting() { return !!(waitMsg && waitMsg.parentNode); }

  var api = { init: init, heading: heading, card: card, wait: wait, waiting: waiting };
  root.TrigamiAdmin = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;  /* node tests */
})(typeof window !== "undefined" ? window : this);
