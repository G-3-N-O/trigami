/* offers.js (build 69, package A7, item 77): a plug-in script, loaded before app.js. It adds itself to the registries on window.Trigami.
   1. Under an end-of-run card: when the last answer ends with an offer or a question, up to two buttons ("Yes, prune the 151 originals",
      "No, keep them"). A press sends that text as the next message in the same chat.
   2. In the composer's "+" menu: "Check with me first" (the next task asks before it deletes, overwrites or moves anything).
   Text only reaches the page through textContent. Run by tests/js/offers.test.js. */
(function (root) {
  "use strict";

  var CHECK_LABEL = "Check with me first";

  function el(doc, tag, cls, text) {
    var n = doc.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = String(text);
    return n;
  }

  /* Is this node the last run card in its parent? Offers belong to the newest answer only. */
  function isLastCard(node) {
    var n = node && node.nextElementSibling, cls = node && node.className;
    while (n) {
      if (cls && n.className === cls) return false;
      n = n.nextElementSibling;
    }
    return true;
  }

  /* The box with the question and its buttons. onPick(answerText, box) is called once; the buttons are off after a press. */
  function buildOffer(doc, offer, onPick) {
    var box = el(doc, "div", "offer-box");
    box.setAttribute("role", "group");
    box.setAttribute("aria-label", "Your answer is needed");
    box.appendChild(el(doc, "p", "offer-q", String(offer.question || "")));
    var buttons = (offer.buttons || []).filter(function (b) { return b && typeof b.label === "string" && b.label && typeof b.answer === "string" && b.answer; }).slice(0, 2);
    if (!buttons.length) {
      box.appendChild(el(doc, "p", "hint offer-hint", "Type your answer in the box below."));
      return box;
    }
    var row = el(doc, "div", "offer-buttons"), made = [];
    buttons.forEach(function (b, i) {
      var btn = el(doc, "button", "btn small" + (i === 0 ? " primary" : ""), b.label);
      btn.type = "button";
      btn.addEventListener("click", function () {
        made.forEach(function (x) { x.disabled = true; });
        var ok = onPick(b.answer, box);
        if (ok === false) made.forEach(function (x) { x.disabled = false; });
      });
      made.push(btn);
      row.appendChild(btn);
    });
    box.appendChild(row);
    return box;
  }

  /* Send `text` as the next message of this chat: the page's own send (ctx.send) when it has one, else through the message box. */
  function sendAnswer(ctx, doc, text) {
    if (typeof ctx.send === "function") { ctx.send(text); return true; }
    var box = doc.getElementById && doc.getElementById("task-input"), btn = doc.getElementById && doc.getElementById("btn-send");
    if (!box || !btn) { if (ctx.toast) ctx.toast("Type your answer in the message box."); return false; }
    if (String(box.value || "").trim()) { if (ctx.toast) ctx.toast("Clear the message box first, then press the button again."); return false; }
    box.value = text;
    try { box.dispatchEvent(new root.Event("input", { bubbles: true })); } catch (e) { /* not needed */ }
    btn.click();
    return true;
  }

  /* Launch build (S3/U5): what Enter does in the message box. Enter sends, Shift+Enter adds a line, Ctrl/Cmd+Enter still sends.
     Never while an input method is composing (Japanese, Chinese, Korean), and never when another handler already took the key.
     On a touch-only screen (a phone keyboard has no Shift) Enter adds a line and the Send button sends. */
  function enterSends(e, touchOnly) {
    if (!e || e.key !== "Enter" || e.defaultPrevented || e.isComposing || e.keyCode === 229) return false;
    if (e.ctrlKey || e.metaKey) return true;
    if (e.shiftKey || e.altKey || touchOnly) return false;
    return true;
  }

  function cardFooter(node, card, ctx) {
    var state = card && card.state;
    if (!node || !ctx || typeof ctx.api !== "function" || (state !== "finished" && state !== "needs_you")) return;
    var doc = root.document;
    ctx.api("GET", "/api/offers").then(function (r) {
      var offer = r && r.offer;
      if (!offer || !isLastCard(node) || node.querySelector && node.querySelector(".offer-box")) return;
      var box = buildOffer(doc, offer, function (answer, b) {
        var sent = sendAnswer(ctx, doc, answer);
        if (sent !== false) {
          var done = el(doc, "p", "hint offer-sent", "Sent: " + answer);
          var row = b.querySelector && b.querySelector(".offer-buttons");
          if (row && row.parentNode) row.parentNode.replaceChild(done, row); else b.appendChild(done);
        }
        return sent;
      });
      node.appendChild(box);
    }).catch(function () { /* the buttons are a convenience */ });
  }

  /* "Check with me first": one switch for the next task. The label shows the state after the first press (the page does not read it earlier). */
  var menuItem = {
    id: "check-first",
    label: CHECK_LABEL,
    onClick: function (ctx) {
      ctx.api("GET", "/api/offers/check-first").then(function (r) {
        return ctx.api("PUT", "/api/offers/check-first", { on: !(r && r.on) });
      }).then(function (r) {
        var on = !!(r && r.on);
        menuItem.label = CHECK_LABEL + (on ? " (on for the next task)" : "");
        if (root.Trigami && typeof root.Trigami.refresh === "function") root.Trigami.refresh();
        if (ctx.toast) ctx.toast(on ? "On: the next task asks before it deletes, overwrites or moves anything." : "Off: the next task works as usual.");
      }).catch(function () { if (ctx.toast) ctx.toast("Could not change that. Try again."); });
    }
  };

  function register(T) {
    ["cardFooter", "composerMenu"].forEach(function (k) { if (!Array.isArray(T[k])) T[k] = []; });
    T.cardFooter.push(cardFooter);
    T.composerMenu.push(menuItem);
  }

  var api = { enterSends: enterSends, buildOffer: buildOffer, isLastCard: isLastCard, sendAnswer: sendAnswer, cardFooter: cardFooter, menuItem: menuItem, register: register, CHECK_LABEL: CHECK_LABEL };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else { register(root.Trigami = root.Trigami || {}); root.TrigamiOffers = api; }
})(typeof window !== "undefined" ? window : this);
