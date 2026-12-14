"use strict";
/* The speed gauge and the context meter (Chat run status and the job view). Pure state plus a small renderer:
   no network, no markup strings (text only through textContent, attributes through setAttribute). The numbers come
   from events the page already gets: `delta` (streamed text), `timing` (the server's own tokens per second when it
   reports one) and `context_pct` (how full the window is, from the agent). Nothing here does money or policy math. */
(function (root) {
  var CHARS_PER_TOKEN = 4;           // the estimate when the server sends no token counts
  var MIN_MS = 1000;                 // do not show a speed from less than this much streaming (build 85: was 750)
  var MIN_TOKENS = 32;               // ...or from fewer tokens than this (a handful of tokens over a few milliseconds is noise)
  var MAX_RATE = 1500;               // a local model is not believed above this (build 85, item 238)
  var COMPACT_NOTE = "Summarized older steps to make room";

  function fmtRate(r) { return r < 10 ? r.toFixed(1) : String(Math.round(r)); }

  /* One gauge per page. start() at the beginning of each model reply (or run), delta() per streamed piece,
     timing() with the server's figure, end() when the reply is complete. */
  function createGauge() {
    var cur = { at: null, chars: 0, exact: null };
    var last = null;   // { rate, exact } of the last finished reply
    /* Long enough and big enough to give a number; the estimate also stays under MAX_RATE. Otherwise no number is shown and the last
       reliable one stays. */
    function measurable(now) {
      var secs = (now - cur.at) / 1000, tokens = cur.chars / CHARS_PER_TOKEN;
      return secs * 1000 >= MIN_MS && tokens >= MIN_TOKENS && tokens / secs <= MAX_RATE;
    }
    function reset() { cur = { at: null, chars: 0, exact: null }; }
    return {
      start: function () { reset(); },
      delta: function (chars, now) {
        chars = Number(chars) || 0;
        if (chars <= 0) return;
        if (cur.at === null) cur.at = now;
        cur.chars += chars;
      },
      /* approx: the page's own clock contradicted the server's figure (build 74), so it is shown as "about". */
      timing: function (tokPerSec, approx) {
        var r = Number(tokPerSec);
        if (isFinite(r) && r > 0 && r <= MAX_RATE) { cur.exact = r; cur.approx = !!approx; }
      },
      end: function (now) {
        if (cur.exact) last = { rate: cur.exact, exact: !cur.approx };
        else if (cur.at !== null && measurable(now)) last = { rate: (cur.chars / CHARS_PER_TOKEN) / ((now - cur.at) / 1000), exact: false };
        reset();
      },
      /* { live, rate, exact } while a reply is streaming and long enough to measure; otherwise the last reply's average. */
      view: function (now) {
        if (cur.at !== null && cur.chars) {
          if (measurable(now)) return { live: true, rate: (cur.chars / CHARS_PER_TOKEN) / ((now - cur.at) / 1000), exact: false };
          return { live: true, rate: null, exact: false };
        }
        if (last) return { live: false, rate: last.rate, exact: last.exact };
        return null;
      }
    };
  }

  function gaugeText(v) {
    if (!v) return "";
    if (v.live) return v.rate == null ? "Writing..." : "Writing about " + fmtRate(v.rate) + " tok/s";
    return "Last reply " + (v.exact ? "" : "about ") + fmtRate(v.rate) + " tok/s";
  }
  function gaugeTip(v) {
    if (!v) return "";
    return v.exact ? "Tokens per second, as the model server reported it." : "Tokens per second, estimated from the text that has arrived (about 4 characters per token).";
  }

  /* d: the context_pct event { pct, used, window, compact_at }. null when there is no window to measure against. */
  function contextView(d) {
    if (!d || typeof d !== "object") return null;
    var win = Number(d.window);
    if (!isFinite(win) || win <= 0) return null;
    var used = Number(d.used);
    var pct = isFinite(Number(d.pct)) ? Number(d.pct) : (isFinite(used) ? used * 100 / win : NaN);
    if (!isFinite(pct)) return null;
    pct = Math.max(0, Math.min(100, pct));
    var at = Number(d.compact_at);
    var hasAt = isFinite(at) && at > 0;
    var tip = (isFinite(used) ? Math.round(used).toLocaleString("en-US") + " of " : "") + Math.round(win).toLocaleString("en-US") + " tokens of the model's memory. "
      + (hasAt ? "At " + Math.round(at) + "% Trigami summarizes older turns and keeps going." : "When it fills up, Trigami summarizes older turns and keeps going.");
    return { pct: pct, tip: tip, near: hasAt && pct >= at };
  }

  /* ---- build 81 (1.18.0): the one progress line on the chat screen ----
     "Step 142 of 150 · Files: 10 changed, 121.0 KB (+25.0 KB in the last 5 min) · Last reply 41 tok/s · Context 40% · Project 4.2M tokens".
     The page keeps these as separate parts (each is its own clickable thing); the functions below decide what each part says and which
     parts get a "·" after them, so a missing part never leaves a dangling separator. */
  var DEFAULT_WRAP = 2;   // the agent's WRAP_UP_STEPS: the "wrap up now" note goes out when limit - step is below this
  var SEPARATOR = "·";

  function whole(n) { n = Number(n); return isFinite(n) && n >= 1 && n === Math.floor(n) ? n : 0; }

  /* The step counter, or null when the numbers are not known. near: the agent's own test for "wrap up now" (limit - step < wrap), so the
     color changes exactly when the model is told the budget is nearly gone. `sr` is the sentence a screen reader gets. */
  function stepView(step, limit, wrap) {
    var s = whole(step), l = whole(limit);
    if (!s || !l) return null;
    var w = Number(wrap);
    w = isFinite(w) && w >= 1 ? Math.floor(w) : DEFAULT_WRAP;
    var near = l - s < w;
    return { step: s, limit: l, text: "Step " + s + " of " + l, near: near,
             sr: "Step " + s + " of " + l + ", the run's current limit" + (near ? ". The limit is close." : "."),
             tip: "Model calls used so far, and the limit this task runs under. The limit goes up by itself while the work shows real progress." };
  }

  /* vis: one boolean per part, in order. Returns, per part, whether a separator follows it: the part is shown and a later part is too. */
  function separators(vis) {
    var out = [], later = false;
    for (var i = vis.length - 1; i >= 0; i--) { out[i] = !!vis[i] && later; if (vis[i]) later = true; }
    return out;
  }

  /* The whole line as plain text (what the parts add up to). Empty or missing parts are left out. */
  function joinParts(parts) {
    return (parts || []).filter(function (p) { return typeof p === "string" && p.trim() !== ""; }).join(" " + SEPARATOR + " ");
  }

  function el(doc, tag, cls, text) {
    var n = doc.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }

  /* Keep the context button mounted while text streams so keyboard focus survives. */
  var mounted = new WeakMap();
  function render(host, gv, cv, doc) {
    doc = doc || (typeof document !== "undefined" ? document : null);
    var nodes = mounted.get(host);
    if (!nodes) { nodes = {}; mounted.set(host, nodes); }
    var text = gaugeText(gv);
    if (text) {
      var g = nodes.speed, cls = "meter-gauge" + (gv.live ? " live" : "") + (cv ? " has-next" : "");
      if (!g) {
        g = nodes.speed = el(doc, "span");
        g.setAttribute("data-meter", "speed");
        host.insertBefore(g, host.firstChild);
      }
      if (g.textContent !== text) g.textContent = text;
      if (g.className !== cls) g.className = cls;
      if (g.getAttribute("title") !== gaugeTip(gv)) g.setAttribute("title", gaugeTip(gv));
    } else if (nodes.speed) {
      host.removeChild(nodes.speed);
      nodes.speed = null;
    }
    if (cv && !nodes.context) {
      var c = nodes.context = el(doc, "span");
      c.setAttribute("data-meter", "context");
      c.setAttribute("role", "button");
      c.setAttribute("tabindex", "0");
      c.setAttribute("aria-haspopup", "dialog");
      var bar = nodes.bar = el(doc, "span", "meter-bar");
      bar.setAttribute("role", "progressbar");
      bar.setAttribute("aria-valuemin", "0"); bar.setAttribute("aria-valuemax", "100");
      bar.setAttribute("aria-label", "Context used");
      var fill = nodes.fill = el(doc, "span", "meter-fill");
      if (!fill.style) fill.style = {};
      bar.appendChild(fill);
      c.appendChild(el(doc, "span", "meter-label", "Context"));
      c.appendChild(bar);
      nodes.label = c.appendChild(el(doc, "span", "meter-pct"));
      host.appendChild(c);
    }
    if (cv) {
      var prev = nodes.view;
      if (!prev || prev.tip !== cv.tip) nodes.context.setAttribute("title", cv.tip + " Click for the breakdown.");
      if (!prev || prev.near !== cv.near) nodes.context.className = "meter-ctx" + (cv.near ? " near" : "");
      if (!prev || prev.pct !== cv.pct) {
        var pct = String(Math.round(cv.pct));
        nodes.bar.setAttribute("aria-valuenow", pct);
        nodes.fill.setAttribute("data-pct", pct);
        nodes.fill.style.width = cv.pct + "%";
        nodes.label.textContent = pct + "%";
      }
      nodes.view = cv;
    } else if (nodes.context) {
      host.removeChild(nodes.context);
      nodes.context = nodes.view = nodes.bar = nodes.fill = nodes.label = null;
    }
    var hide = !text && !cv;
    if (host.hidden !== hide) host.hidden = hide;
    return host;
  }

  var api = { createGauge: createGauge, gaugeText: gaugeText, contextView: contextView, render: render, stepView: stepView, separators: separators, joinParts: joinParts, DEFAULT_WRAP: DEFAULT_WRAP, COMPACT_NOTE: COMPACT_NOTE, CHARS_PER_TOKEN: CHARS_PER_TOKEN, MIN_MS: MIN_MS };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.TrigamiMeters = api;
})(typeof window !== "undefined" ? window : this);
