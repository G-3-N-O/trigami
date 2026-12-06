"use strict";
/* 2.0 first run (deep dive S1, S2/U6, S10). Three hooks app.js calls; nothing here runs on its own and nothing contacts a model
   server until the person says Yes.
     TrigamiFirstRun.mountWelcome(el)                 "Look for a model already running on this PC?" -> list -> "Use it"
     TrigamiFirstRun.renderModelUnreachable(card, r)  true when the run could not reach the model (r.error_kind), card filled
     TrigamiFirstRun.showEngineWaking(el, p)          the "Starting the engine, 45 s" line from an engine_waking event
   app.js sets TrigamiFirstRun.openModels and TrigamiFirstRun.onModelAdded; the same moments are also document events
   "trigami:open-models" and "trigami:model-added" ({name}). Plain words, American English. Tests: tests/js/firstrun.test.js. */
(function (root) {
  var MIN_CTX = 16384;

  function doc() { return root.document; }
  function el(tag, cls, text) {
    var n = doc().createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = String(text);
    return n;
  }
  function button(text, cls, fn) {
    var b = el("button", "btn" + (cls ? " " + cls : ""), text);
    b.type = "button";
    b.addEventListener("click", fn);
    return b;
  }
  function clear(n) { while (n && n.firstChild) n.removeChild(n.firstChild); }
  function fire(name, detail) {
    try {
      var d = doc();
      if (d && typeof d.dispatchEvent === "function" && typeof root.CustomEvent === "function") d.dispatchEvent(new root.CustomEvent(name, { detail: detail || {} }));
    } catch (e) { /* an event is a convenience */ }
  }
  function openModels() {
    if (typeof api.openModels === "function") { try { api.openModels(); } catch (e) { /* ignore */ } }
    fire("trigami:open-models");
  }
  function modelAdded(name) {
    if (typeof api.onModelAdded === "function") { try { api.onModelAdded(name); } catch (e) { /* ignore */ } }
    fire("trigami:model-added", { name: name });
  }

  /* fetch JSON; resolves {status, body}. Tests replace api.fetchJson. */
  function fetchJson(url, opts) {
    return root.fetch(url, opts).then(function (r) {
      return r.json().then(function (b) { return { status: r.status, body: b }; }, function () { return { status: r.status, body: {} }; });
    });
  }
  function postJson(url, body) {
    return api.fetchJson(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  }

  /* ---- S1: a model already running on this PC ---- */
  var ENGINES = [["ollama", "Ollama"], ["lmstudio", "LM Studio"]];

  function served(running) {
    var out = [];
    ENGINES.forEach(function (e) {
      var r = running && running[e[0]];
      if (r && r.running) (r.models || []).forEach(function (m) { if (m && m.name) out.push({ source: e[0], engine: e[1], model: m }); });
    });
    return out;
  }

  function mountWelcome(host) {
    if (!host) return;
    clear(host);
    var box = el("div", "firstrun-card");
    box.setAttribute("aria-live", "polite");
    host.appendChild(box);
    ask(box);
  }

  function ask(box) {
    clear(box);
    box.appendChild(el("p", "firstrun-q", "Look for a model already running on this PC?"));
    box.appendChild(el("p", "firstrun-sub", "Trigami asks Ollama and LM Studio on this computer which models they serve. Nothing is downloaded or started."));
    var row = el("div", "firstrun-row");
    row.appendChild(button("Yes, look", "primary", function () { look(box); }));
    row.appendChild(button("Not now", "", function () { clear(box); box.appendChild(el("p", "firstrun-sub", "You can add a model any time under Models.")); }));
    box.appendChild(row);
  }

  function look(box) {
    clear(box);
    box.appendChild(el("p", "firstrun-sub", "Looking..."));
    api.fetchJson("/api/setup/detect?running=1").then(function (r) {
      showFound(box, r && r.status === 200 && r.body ? r.body.running : null);
    }, function () { showFound(box, null); });
  }

  function showFound(box, running) {
    clear(box);
    var list = served(running);
    if (!list.length) {
      box.appendChild(el("p", "firstrun-q", "No running model found on this PC."));
      box.appendChild(el("p", "firstrun-sub", "Start Ollama or LM Studio with a model and look again, or set one up under Models."));
      var row = el("div", "firstrun-row");
      row.appendChild(button("Look again", "", function () { look(box); }));
      row.appendChild(button("Open Models", "primary", openModels));
      box.appendChild(row);
      return;
    }
    box.appendChild(el("p", "firstrun-q", list.length === 1 ? "Found a model you can use:" : "Found models you can use:"));
    var ul = el("ul", "firstrun-list");
    list.forEach(function (it) {
      var li = el("li", "firstrun-item");
      var line = el("div", "firstrun-line");
      line.appendChild(el("span", "firstrun-name", it.model.name));
      line.appendChild(el("span", "firstrun-engine", " (" + it.engine + ")"));
      li.appendChild(line);
      if (it.model.warning) li.appendChild(el("p", "firstrun-warn", it.model.warning));
      var status = el("p", "firstrun-sub");
      li.appendChild(button("Use it", "primary", function () { use(it, status, li, false); }));
      li.appendChild(status);
      ul.appendChild(li);
    });
    box.appendChild(ul);
  }

  function use(it, status, li, replace) {
    var ctx = it.model.suggested_ctx;
    var pick = { source: it.source, model: it.model.name, running: true };
    if (typeof ctx === "number" && ctx >= 1024) pick.ctx = ctx;
    status.textContent = "Adding...";
    var body = { pick: pick, confirmed: true };
    if (replace) body.replace = true;
    postJson("/api/setup/register", body).then(function (r) {
      if (r.status === 200 && r.body && r.body.ok) {
        clear(li);
        li.appendChild(el("p", "firstrun-ok", "Added " + r.body.name + ". You can send your first message."));
        modelAdded(r.body.name);
        return;
      }
      if (r.status === 409) {
        status.textContent = "A model with that name is already in your list. ";
        status.appendChild(button("Replace it", "", function () { use(it, status, li, true); }));
        return;
      }
      status.textContent = (r.body && (r.body.error || r.body.message)) || "Could not add it. Try again under Models.";
    }, function () { status.textContent = "Could not add it. Try again under Models."; });
  }

  /* ---- S2 / U6: the run could not reach the model ---- */
  function renderModelUnreachable(card, info) {
    if (!card || !info || info.error_kind !== "model_unreachable") return false;
    if (Number(info.model_calls) > 0) return false;   /* the model answered earlier in this run: keep the card and its work */
    clear(card);
    card.classList && card.classList.add("firstrun-unreachable");
    var addr = String(info.address || "").trim();
    card.appendChild(el("p", "firstrun-q", "Could not reach the model" + (addr ? " at " + addr : "") + ". Is the engine running?"));
    var row = el("div", "firstrun-row");
    row.appendChild(button("Open Models", "primary", openModels));
    card.appendChild(row);
    return true;
  }

  /* ---- S10: the engine is waking ---- */
  function wakingText(p) {
    var s = Math.max(0, Math.round(Number(p && p.elapsed_s) || 0));
    var t = s >= 60 ? Math.floor(s / 60) + " min " + (s % 60 < 10 ? "0" : "") + (s % 60) + " s" : s + " s";
    var label = (p && typeof p.label === "string" && p.label) ? p.label : "Loading the model";
    return label + ", " + t + ". The first answer after a rest can take a few minutes.";
  }
  var lines = [];   /* [{host, node}] */
  function showEngineWaking(host, p) {
    if (!host) return null;
    var found = null;
    lines.forEach(function (x) { if (x.host === host) found = x; });
    if (!p || p.done) {
      if (found) { try { found.host.removeChild(found.node); } catch (e) { /* already gone */ } lines.splice(lines.indexOf(found), 1); }
      return null;
    }
    if (!found) {
      var n = el("div", "firstrun-waking");
      n.setAttribute("role", "status");
      n.setAttribute("aria-live", "polite");
      host.appendChild(n);
      found = { host: host, node: n };
      lines.push(found);
    }
    found.node.textContent = wakingText(p);
    return found.node;
  }

  var api = {
    mountWelcome: mountWelcome,
    renderModelUnreachable: renderModelUnreachable,
    showEngineWaking: showEngineWaking,
    wakingText: wakingText,
    served: served,
    fetchJson: fetchJson,
    openModels: null,
    onModelAdded: null,
    MIN_CTX: MIN_CTX
  };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  if (root) root.TrigamiFirstRun = api;
})(typeof window !== "undefined" ? window : this);
