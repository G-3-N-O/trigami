/* "Changed outside Trigami" (build 66, 1.12.1): a banner and a list for items that something other than Trigami added or changed
   (a lesson, a skill, a note, a picture, a camera, a setting, a model's own-hardware flag, a machine that was switched on).
   Those items are not used until you say so. This is a tripwire for ordinary tampering, not a guarantee (see Help).
   Everything shown comes from files and databases that may have been written by a stranger, so it is ONLY set with textContent. */
(function () {
  "use strict";

  var tokenMeta = document.querySelector('meta[name="sh-token"]');
  var TOKEN = tokenMeta ? tokenMeta.getAttribute("content") : "";
  var box = null, timer = null, busy = false;

  function api(method, path, body) {
    var opts = { method: method, credentials: "same-origin", headers: { "Accept": "application/json" } };
    if (method !== "GET") {
      opts.headers["X-Trigami-Token"] = TOKEN;
      if (body !== undefined) { opts.headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(body); }
    }
    return fetch(path, opts).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (j) {
        if (!r.ok) { var e = new Error(j.error || ("Request failed (" + r.status + ")")); e.status = r.status; e.data = j; throw e; }
        return j;
      });
    });
  }

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined) n.textContent = text;
    return n;
  }

  function button(label, fn) {
    var b = el("button", "btn", label);
    b.type = "button";
    b.addEventListener("click", function () { if (!busy) fn(b); });
    return b;
  }

  function ensureBox() {
    if (box) return box;
    box = el("section", "notice");
    box.id = "tripwire-banner";
    box.setAttribute("role", "alert");
    box.hidden = true;
    /* the page is one column of full-height parts: a tall banner must scroll inside itself (a phone showed 322 px of it and squeezed the chat to nothing) */
    box.style.cssText = "margin:8px 16px;padding:10px 12px;border:1px solid var(--warn, #b7791f);border-radius:8px;flex:none;max-height:30vh;overflow-y:auto;box-sizing:border-box;";
    var anchor = document.getElementById("integrity");
    if (anchor && anchor.parentNode) anchor.parentNode.insertBefore(box, anchor.nextSibling);
    else document.body.insertBefore(box, document.body.firstChild);
    return box;
  }

  function say(msg) {
    var m = box && box.querySelector(".tw-msg");
    if (m) m.textContent = msg;
  }

  function act(path, body, done) {
    busy = true;
    api("POST", path, body).then(function (n) { busy = false; paint(n); if (done) done(); }).catch(function (e) {
      busy = false;
      say(e.message || "That did not work.");
      var m = box && box.querySelector(".tw-msg");   /* a refusal that needs the phone sends `goto`: one button that opens that Settings tab */
      var g = e && e.data && typeof e.data.goto === "string" ? e.data.goto : "";
      if (m && g === "phone" && window.TrigamiOpenSettings) {
        var b = el("button", "btn small", "Open Phone and alerts");
        b.type = "button";
        b.addEventListener("click", function () { window.TrigamiOpenSettings("phone"); });
        m.appendChild(document.createTextNode(" "));
        m.appendChild(b);
      }
    });
  }

  function paint(n) {
    var b = ensureBox();
    b.textContent = "";
    if (!n || !n.count) { b.hidden = true; return; }
    b.hidden = false;
    b.appendChild(el("strong", "", "Changed outside Trigami"));
    b.appendChild(el("p", "", "Something other than Trigami added or changed the items below. They are not used until you say so. " +
      "This is a tripwire for ordinary tampering, not a guarantee."));
    if (n.ledger === "broken" && !n.unreadable) {
      b.appendChild(el("p", "", "The record Trigami keeps of what it saved does not hold together (it was changed or cut short), so nothing is trusted until you say so."));
    }
    if (n.unreadable) {
      b.appendChild(el("p", "", "The record Trigami keeps of what it saved could not be read, so nothing is trusted until you say so."));
    }
    if (n.restore) {
      var r = el("div", "tw-restore");
      r.appendChild(el("p", "", n.unreadable ? "Start the record again from what is here?" : "This looks restored from a backup. Trust it?"));
      r.appendChild(button("Yes, trust it", function () { act("/api/tripwire/trust-restore", { what: "restore" }); }));
      b.appendChild(r);
    }
    if (n.older && n.older.length) {
      var o = el("div", "tw-older");
      o.appendChild(el("p", "", "Changes were made while an older Trigami version ran (" + n.older.length + " item" + (n.older.length === 1 ? "" : "s") + "). Trust them?"));
      var ul = el("ul");
      n.older.forEach(function (i) {
        var li = el("li", "", i.text || i.id);
        li.appendChild(document.createTextNode(" "));
        li.appendChild(button("Delete", function () { act("/api/tripwire/delete", { id: i.id, hash: i.hash }); }));
        ul.appendChild(li);
      });
      o.appendChild(ul);
      o.appendChild(button("Yes, trust them", function () {
        act("/api/tripwire/trust-restore", { what: "older", items: n.older.map(function (i) { return { id: i.id, hash: i.hash }; }) });
      }));
      b.appendChild(o);
    }
    if (n.items && n.items.length) {
      var list = el("ul", "tw-items");
      n.items.forEach(function (i) {
        var li = el("li");
        li.appendChild(el("span", "", (i.why === "new" ? "Added: " : i.why === "removed" ? "Removed: " : "Changed: ") + (i.text || i.id)));
        li.appendChild(document.createTextNode(" "));
        li.appendChild(button("Approve", function () { act("/api/tripwire/approve", { id: i.id, hash: i.hash || "" }); }));
        li.appendChild(document.createTextNode(" "));
        li.appendChild(button("Delete", function () { act("/api/tripwire/delete", { id: i.id, hash: i.hash || "" }); }));
        if (i.local_only) li.appendChild(el("small", "", " (this computer's own screen only)"));
        list.appendChild(li);
      });
      b.appendChild(list);
    }
    if (n.store === false) b.appendChild(el("p", "", "This computer has no operating system secret store, so the record is kept in Trigami's database only (weaker)."));
    var link = el("a", "", "About this");
    link.href = "#help/tripwire";
    b.appendChild(link);
    b.appendChild(el("p", "tw-msg"));
  }

  function refresh() {
    if (busy) return;
    api("GET", "/api/tripwire").then(paint).catch(function () { /* quiet: the banner is only an extra */ });
  }

  window.TrigamiTripwire = { refresh: refresh };
  document.addEventListener("DOMContentLoaded", function () {
    setTimeout(refresh, 1500);
    timer = setInterval(refresh, 60000);
  });
  if (document.readyState !== "loading") { setTimeout(refresh, 1500); if (!timer) timer = setInterval(refresh, 60000); }
})();
