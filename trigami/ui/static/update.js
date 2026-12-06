/* Update notice and Settings rows (build 83, 1.19.0). The server (GET /api/update) says whether a newer Trigami is out;
   this file shows the notice below the integrity bar and the "Check for updates" rows in Settings, About.
   Everything the server or trigami.dev supplied (version, notes, messages) is ONLY set with textContent: notes are plain text. */
(function (root) {
  "use strict";

  var DOWNLOAD_PREFIX = "https://trigami.dev/";
  var BUSY_WHY = "A task is running or waiting.";

  function el(doc, tag, cls, text) {
    var n = doc.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined) n.textContent = text;
    return n;
  }

  function mb(n) { return Math.round((Number(n) || 0) / 1048576); }

  function isPhaseActive(phase) {
    return phase === "downloading" || phase === "verifying" || phase === "installing" || phase === "waiting_for_run" || phase === "failed";
  }

  function progressText(st) {
    var p = st.progress || {};
    switch (st.phase) {
      case "downloading": return p.total ? "Downloading: " + mb(p.done) + " of " + mb(p.total) + " MB" : "Downloading...";
      case "verifying": return "Checking the download...";
      case "installing": return "Starting the installer. Trigami will close and open again in about a minute.";
      case "waiting_for_run": return "Trigami will ask you again when the task ends.";
      case "failed": return st.message || "The update was not installed. Nothing was changed.";
      default: return "";
    }
  }

  function lastInstallText(li) {
    if (!li) return "";
    if (li.text) return String(li.text);
    return li.ok ? "Updated to Trigami " + li.to + "." : "The update to " + li.to + " did not finish. You still have " + li.from + ".";
  }

  /* the download link is only ever the fixed trigami.dev page */
  function safeLink(page) {
    return typeof page === "string" && page.indexOf(DOWNLOAD_PREFIX) === 0 ? page : "";
  }

  function failedActions(doc, a, ctx, st) {
    var row = a ? laterSkip(doc, a, ctx, true, st) : el(doc, "div", "up-actions");
    var cb = el(doc, "button", "btn", "Close");
    cb.type = "button";
    cb.addEventListener("click", function () { if (ctx.act) ctx.act("/api/update/dismiss", {}); });
    row.appendChild(cb);
    return row;
  }

  function laterSkip(doc, a, ctx, withInstall, st) {
    var row = el(doc, "div", "up-actions");
    if (withInstall) {
      var ub = el(doc, "button", "btn primary", "Update now");
      ub.type = "button";
      ub.disabled = !(st && st.can_install);
      ub.addEventListener("click", function () { if (ctx.act && !ub.disabled) ctx.act("/api/update/install", { version: a.version, build: a.build }); });
      row.appendChild(ub);
    }
    var lb = el(doc, "button", "btn", "Later");
    lb.type = "button";
    lb.addEventListener("click", function () { if (ctx.act) ctx.act("/api/update/later", {}); });
    row.appendChild(lb);
    var sb = el(doc, "button", "btn", "Skip this version");
    sb.type = "button";
    sb.addEventListener("click", function () { if (ctx.act) ctx.act("/api/update/skip", { version: a.version, build: a.build }); });
    row.appendChild(sb);
    if (withInstall && st && !st.can_install && st.why_not) {
      var wrap = el(doc, "div", "up-why-wrap");
      wrap.appendChild(row);
      wrap.appendChild(el(doc, "p", "hint up-why", String(st.why_not)));
      return wrap;
    }
    return row;
  }

  /* The notice, or null when there is nothing to show.
     ctx: { offerIdle, dismissedAt, message, act(path, body), onDismissInstall(li), onCancelOffer() } */
  function renderNotice(doc, st, ctx) {
    ctx = ctx || {};
    if (!st) return null;
    var a = st.available;
    var phase = st.phase || "idle";
    var active = isPhaseActive(phase);
    var li = st.last_install && String(st.last_install.at || "") !== String(ctx.dismissedAt || "") ? st.last_install : null;
    var showAvail = !!(a && (st.show_notice || active));
    if (!showAvail && !li && !active) return null;

    var box = el(doc, "section", "notice update-notice");
    box.id = "update-notice";
    box.setAttribute("role", "region");
    box.setAttribute("aria-label", "Trigami update");

    if (showAvail) {
      box.appendChild(el(doc, "strong", "", "Trigami " + a.version + " is available"));
      var cur = st.current || {};
      box.appendChild(el(doc, "p", "up-cur", "You have " + (cur.version || "?") + "." + (a.date ? " Released " + a.date + "." : "")));
      if (a.notes) box.appendChild(el(doc, "div", "up-notes", String(a.notes)));

      if (active) {
        box.appendChild(el(doc, "p", "up-progress", progressText(st)));
        if (phase === "failed") box.appendChild(failedActions(doc, a, ctx, st));  // build 83 review: retry, Later, Skip or Close
        if (phase === "downloading" || phase === "waiting_for_run") {
          var cb = el(doc, "button", "btn small", "Cancel");
          cb.type = "button";
          cb.addEventListener("click", function () { if (ctx.act) ctx.act("/api/update/cancel", {}); });
          box.appendChild(cb);
        }
      } else if (a.too_old) {
        var p = el(doc, "p", "up-old");
        var href = safeLink(st.download_page);
        p.appendChild(doc.createTextNode("This version is too old to update from here. Download Trigami " + a.version + " from "));
        if (href) {
          var link = el(doc, "a", "", "trigami.dev");
          link.href = href; link.target = "_blank"; link.rel = "noopener noreferrer";
          p.appendChild(link);
        } else p.appendChild(doc.createTextNode("trigami.dev"));
        p.appendChild(doc.createTextNode("."));
        box.appendChild(p);
        box.appendChild(laterSkip(doc, a, ctx, false, st));
      } else if (ctx.offerIdle || (st.busy && st.why_not === BUSY_WHY)) {
        var row = el(doc, "div", "up-actions");
        var wb = el(doc, "button", "btn primary", "Ask me again when the task ends");
        wb.type = "button";
        wb.addEventListener("click", function () { if (ctx.act) ctx.act("/api/update/install", { version: a.version, build: a.build, when_idle: true }); });
        row.appendChild(wb);
        var xb = el(doc, "button", "btn", "Cancel");
        xb.type = "button";
        xb.addEventListener("click", function () { if (ctx.onCancelOffer) ctx.onCancelOffer(); });
        row.appendChild(xb);
        box.appendChild(row);
      } else {
        if (st.message) box.appendChild(el(doc, "p", "up-progress", String(st.message)));  // e.g. "The task has ended. Press Update now to update."
        box.appendChild(laterSkip(doc, a, ctx, true, st));
      }
    } else if (active) {
      box.appendChild(el(doc, "p", "up-progress", progressText(st)));
      if (phase === "failed") box.appendChild(failedActions(doc, null, ctx, st));
    }

    if (li) {
      box.appendChild(el(doc, "p", "up-last" + (li.ok ? "" : " bad"), lastInstallText(li)));
      var close = el(doc, "button", "btn small", "Close");
      close.type = "button";
      close.addEventListener("click", function () { if (ctx.onDismissInstall) ctx.onDismissInstall(li); });
      box.appendChild(close);
    }
    if (ctx.message) box.appendChild(el(doc, "p", "up-msg", String(ctx.message)));
    return box;
  }

  function whenText(iso) {
    var d = new Date(iso);
    if (isNaN(d.getTime())) return String(iso);
    return d.toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
  }

  function lastCheckLine(st) {
    var lc = st && st.last_check;
    if (!lc || !lc.at || lc.result === "never") return "Not checked yet.";
    return "Last checked " + whenText(lc.at) + ": " + (lc.text || "");
  }

  var HINT = "Once a day Trigami asks trigami.dev whether a newer version is out. Nothing about you or this computer is sent.";

  /* Settings rows (About tab, under the version line). ctx: { setCheck(bool), checkNow(), message } */
  function renderSettings(doc, st, ctx) {
    ctx = ctx || {};
    var wrap = el(doc, "div", "update-settings");
    var label = el(doc, "label", "setting-row");
    label.appendChild(el(doc, "span", "lab", "Check for updates"));
    var sw = el(doc, "span", "switch");
    var cb = el(doc, "input");
    cb.type = "checkbox";
    cb.id = "update-check-switch";
    cb.checked = !!(st && st.enabled);
    cb.setAttribute("aria-label", "Check for updates");
    cb.addEventListener("change", function () { if (ctx.setCheck) ctx.setCheck(!!cb.checked); });
    sw.appendChild(cb);
    sw.appendChild(el(doc, "span", "track"));
    label.appendChild(sw);
    wrap.appendChild(label);
    wrap.appendChild(el(doc, "p", "hint", HINT));
    var row = el(doc, "div", "up-actions");
    var chk = el(doc, "button", "btn", "Check now");
    chk.type = "button";
    chk.addEventListener("click", function () { if (ctx.checkNow) ctx.checkNow(); });
    row.appendChild(chk);
    wrap.appendChild(row);
    wrap.appendChild(el(doc, "p", "hint up-last-check", lastCheckLine(st)));
    if (ctx.message) wrap.appendChild(el(doc, "p", "hint up-msg", String(ctx.message)));
    return wrap;
  }

  var api = { renderNotice: renderNotice, renderSettings: renderSettings, progressText: progressText, lastCheckLine: lastCheckLine, safeLink: safeLink, HINT: HINT };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  if (typeof document === "undefined") return;

  /* ---------- browser wiring ---------- */
  var tokenMeta = document.querySelector('meta[name="sh-token"]');
  var TOKEN = tokenMeta ? tokenMeta.getAttribute("content") : "";
  var DISMISS_KEY = "trigami.update.dismissed";
  var st = null, box = null, timer = null, busy = false, offerIdle = false, message = "", settingsMsg = "", reloadWatch = null;

  function call(method, path, body) {
    var opts = { method: method, credentials: "same-origin", headers: { "Accept": "application/json" } };
    if (method !== "GET") {
      opts.headers["X-Trigami-Token"] = TOKEN;
      if (body !== undefined) { opts.headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(body); }
    }
    return fetch(path, opts).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (j) {
        if (!r.ok) { var e = new Error(j.error || j.message || ("Request failed (" + r.status + ")")); e.status = r.status; e.data = j; throw e; }
        return j;
      });
    });
  }

  function dismissedAt() {
    try { return sessionStorage.getItem(DISMISS_KEY) || localStorage.getItem(DISMISS_KEY) || ""; } catch (e) { return ""; }
  }
  function rememberDismiss(at) {
    try { localStorage.setItem(DISMISS_KEY, String(at || "")); } catch (e) { /* storage may be blocked */ }
    try { sessionStorage.setItem(DISMISS_KEY, String(at || "")); } catch (e) { /* storage may be blocked */ }
  }

  function ensureBox() {
    if (box) return box;
    box = document.createElement("div");
    box.id = "update-notice-host";
    var anchor = document.getElementById("integrity");
    if (anchor && anchor.parentNode) anchor.parentNode.insertBefore(box, anchor.nextSibling);
    else document.body.insertBefore(box, document.body.firstChild);
    return box;
  }

  function fastPoll(s) { return !!s && (s.phase === "downloading" || s.phase === "verifying" || s.phase === "installing" || s.phase === "waiting_for_run" || s.phase === "checking"); }

  function act(path, body) {
    if (busy) return;
    busy = true; message = "";
    call("POST", path, body).then(function (n) {
      busy = false; offerIdle = false; st = n; paint(); schedule();
    }).catch(function (e) {
      busy = false;
      /* a busy refusal: offer to wait for the task to end instead */
      if (e.status === 409 && /install/.test(path) && !(body && body.when_idle) && st && st.busy) offerIdle = true;
      message = e.message || "That did not work.";
      paint();
    });
  }

  function paint() {
    var host = ensureBox();
    host.textContent = "";
    var n = renderNotice(document, st, {
      offerIdle: offerIdle, dismissedAt: dismissedAt(), message: message, act: act,
      onDismissInstall: function (li) { rememberDismiss(li && li.at); paint(); },
      onCancelOffer: function () { offerIdle = false; message = ""; paint(); }
    });
    if (n) host.appendChild(n);
    paintSettings();
    if (st && st.phase === "installing") watchVersion();
  }

  function paintSettings() {
    var host = document.getElementById("update-settings-host");
    if (!host || !st) return;
    host.textContent = "";
    host.appendChild(renderSettings(document, st, {
      message: settingsMsg,
      setCheck: function (on) {
        settingsMsg = "";
        call("PUT", "/api/update/settings", { check: on }).then(function (n) { st = n; paint(); })
          .catch(function (e) { settingsMsg = e.message || "That did not work."; paintSettings(); refresh(); });
      },
      checkNow: function () {
        settingsMsg = "Checking...";
        paintSettings();
        call("POST", "/api/update/check", {}).then(function (n) { settingsMsg = ""; st = n; paint(); schedule(); })
          .catch(function (e) { settingsMsg = e.message || "That did not work."; paintSettings(); });
      }
    }));
  }

  /* once the installer has started the app goes away: wait for the new one and reload when the version changed */
  function watchVersion() {
    if (reloadWatch) return;
    var before = st && st.current ? st.current.version + "+" + st.current.build : "";
    reloadWatch = setInterval(function () {
      call("GET", "/api/about").then(function (a) {
        if (a && a.version && before && (a.version + "+" + a.build) !== before) { clearInterval(reloadWatch); reloadWatch = null; location.reload(); }
      }).catch(function (e) {
        // build 83 review: the restarted app may not know this tab's sign-in; reload once it answers at all
        if (e && (e.status === 401 || e.status === 403)) { clearInterval(reloadWatch); reloadWatch = null; location.reload(); }
      });
    }, 2000);
  }

  function refresh() {
    if (busy) return Promise.resolve();
    return call("GET", "/api/update").then(function (n) { st = n; paint(); schedule(); }).catch(function () { schedule(); });
  }

  function schedule() {
    if (timer) clearTimeout(timer);
    timer = setTimeout(refresh, fastPoll(st) ? 1000 : 60000);
  }

  window.TrigamiUpdate = Object.assign({ refresh: refresh, paintSettings: paintSettings }, api);
  document.addEventListener("DOMContentLoaded", function () { setTimeout(refresh, 2000); });
  if (document.readyState !== "loading") setTimeout(refresh, 2000);
})(typeof window !== "undefined" ? window : this);
