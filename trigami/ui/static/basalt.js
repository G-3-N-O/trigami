/* Trigami GUI: "Run Qwen3.8-Flash-Next on this PC with Basalt" and "Recommended models" (build 38a).
   Loaded before app.js, which calls TrigamiBasalt.init(helpers) and then TrigamiBasalt.render(root) on the Models
   screen. Same rules as app.js: text only through textContent (the h() helper), no style attributes (the progress bar is a
   <progress> element). All detection, planning and downloading happens on the server (/api/basalt, /api/setup/recommended);
   nothing is decided here. */
(function (root) {
  "use strict";
  var C = null;
  var timer = null;

  function h() { return C.h.apply(null, arguments); }
  function gb(n) { return n || n === 0 ? (n / 1e9 >= 10 ? Math.round(n / 1e9) : Math.round(n / 1e8) / 10) + " GB" : "?"; }
  function gib(n) { return n || n === 0 ? Math.round(n / 1073741824) + " GB" : "unknown"; }
  function dur(s) {
    if (s == null) return "";
    if (s < 90) return s + " s";
    if (s < 5400) return Math.round(s / 60) + " min";
    return Math.round(s / 360) / 10 + " h";
  }

  function init(helpers) { C = helpers; }

  /* ---- Basalt panel ---- */
  function fieldRow(label, input, hint) {
    return h("div", { cls: "field" }, h("label", { text: label, attrs: input.id ? { "for": input.id } : {} }), input, hint ? h("p", { cls: "hint", text: hint }) : null);
  }

  function renderBasalt(box, state) {
    state = state || { dir: "", target: "" };
    C.clear(box);
    box.appendChild(h("div", { cls: "panel-head" }, h("h2", { text: "Run Qwen3.8-Flash-Next on this PC with Basalt" })));
    box.appendChild(h("p", { cls: "hint", text: "Looking at this computer..." }));
    /* The first look is light (no programs run, nothing is asked of NVIDIA); "Check again" and Start do the full check. */
    var q = "?basalt_dir=" + encodeURIComponent(state.dir || "") + "&target=" + encodeURIComponent(state.target || "") + (state.full ? "&full=1" : "");
    return C.api("GET", "/api/basalt" + q).then(function (r) { draw(box, r, state); }).catch(function (e) {
      C.clear(box);
      box.appendChild(h("p", { cls: "status-bad", text: e.message }));
    });
  }

  function draw(box, r, state) {
    var plan = r.plan, v = plan.verdict, prog = r.progress || {};
    C.clear(box);
    box.appendChild(h("div", { cls: "panel-head" }, h("h2", { text: "Run Qwen3.8-Flash-Next on this PC with Basalt" })));
    box.appendChild(h("p", { cls: v.ok ? "status-ok" : "status-bad", text: v.headline }));
    (v.reasons || []).forEach(function (t) { box.appendChild(h("p", { cls: "hint", text: t })); });
    (v.notes || []).forEach(function (t) { box.appendChild(h("p", { cls: "hint", text: t })); });
    if (!v.ok) {
      box.appendChild(h("p", { text: "Ollama and LM Studio run smaller models well on almost any computer. See Recommended models below for ones that suit this PC." }));
      return;
    }
    var dl = h("dl", { cls: "kv spec" });
    function row(k, val) { dl.appendChild(h("dt", { text: k })); dl.appendChild(h("dd", { text: val })); }
    (v.cards || []).forEach(function (c) { row("Card " + c.index, c.name + ", " + gib(c.vram) + ", driver " + v.driver); });
    row("Model file", plan.pack.name + ", " + gb(plan.pack.size));
    row("Saved to", plan.target || "No drive has room");
    row("Engine", plan.engine.kind === "local" ? (plan.engine.dir ? plan.engine.dir : "A Basalt build folder is needed (below)") : "Downloaded");
    row("CUDA 13 libraries", plan.cuda.found ? "Found in " + plan.cuda.found : plan.cuda.deferred ? "Not found on this PC; they are downloaded from NVIDIA (checked when you press Check again or Start)" : "Will be downloaded from NVIDIA (" + (plan.cuda.download || []).map(function (c) { return gb(c.size); }).join(" + ") + ")");
    row("Python", plan.python.found ? plan.python.found.version + " at " + plan.python.found.path : plan.python.deferred ? "Checked when you press Check again or Start" : "Not found");
    row("Engine port", plan.port + " (this PC only)");
    (plan.disk || []).forEach(function (d) { row("Drive " + d.drive, "needs about " + gib(d.need) + ", " + (d.free != null ? gib(d.free) + " free" : "free space unknown")); });
    box.appendChild(dl);
    box.appendChild(h("p", { cls: "hint", text: "It starts when you first use the model and stops after " + plan.wake.idle_minutes + " idle minutes. Everything is installed for your user only; no administrator rights are used." }));

    var running = r.running;
    var dirIn = h("input", { type: "text", value: state.dir || "", id: "basalt-dir", attrs: { placeholder: "C:\\Basalt" }, disabled: running });
    var tgtIn = h("input", { type: "text", value: state.target || "", id: "basalt-target", attrs: { placeholder: plan.target || "" }, disabled: running });
    if (plan.engine.kind === "local") {
      box.appendChild(fieldRow("Basalt build folder", dirIn, "Basalt publishes no ready-made Windows program yet. Point Trigami at a folder where you built Basalt (it holds bin\\basalt.exe, serve and requirements.txt). Basalt runs from the folder it was built in."));
      if (plan.engine.check && plan.engine.dir) (plan.engine.check.problems || []).forEach(function (t) { box.appendChild(h("p", { cls: "status-bad", text: t })); });
    }
    box.appendChild(fieldRow("Folder for the model file (optional)", tgtIn, "Leave empty to use the fastest drive with room."));
    var recheck = h("button", { type: "button", cls: "btn small", text: "Check again", disabled: running, on: { click: function () {
      state.dir = dirIn.value.trim(); state.target = tgtIn.value.trim(); state.full = true; renderBasalt(box, state);
    } } });
    box.appendChild(h("div", { cls: "row" }, recheck));
    (plan.problems || []).forEach(function (t) { box.appendChild(h("p", { cls: "status-bad", text: t })); });

    /* progress */
    var bar = h("progress", { max: 100, value: prog.total ? Math.round(100 * prog.done / prog.total) : 0, attrs: { "aria-label": "Setup progress" } });
    var status = h("p", { attrs: { "aria-live": "polite" }, text: progressText(prog) });
    if (running || (prog.state && prog.state !== "idle")) {
      box.appendChild(h("div", { cls: "row" }, bar));
      box.appendChild(status);
      if (prog.state === "error") box.appendChild(h("p", { cls: "status-bad", text: prog.error }));
      if (prog.log && prog.log.length && prog.state !== "done") box.appendChild(h("pre", { cls: "hint", text: prog.log.slice(-6).join("\n") }));
    }
    var actions = h("div", { cls: "row" });
    var canGo = plan.ready !== false && !running;  /* null: the light look found no problem; Start checks the rest */
    var label = prog.state === "canceled" || prog.state === "error" ? "Resume" : "Start";
    if (prog.state === "done") {
      actions.appendChild(h("p", { cls: "status-ok", text: "Done. The model " + (r.model_name || "") + " is in your list. Choose it under Models; Basalt starts on the first message." }));
    } else if (running) {
      actions.appendChild(h("button", { type: "button", cls: "btn deny", text: "Cancel", on: { click: function () {
        C.api("POST", "/api/basalt/cancel", {}).then(function () { renderBasalt(box, state); }).catch(C.fail);
      } } }));
    } else {
      actions.appendChild(h("button", { type: "button", cls: "btn primary", text: label, disabled: !canGo, on: { click: function () {
        state.dir = dirIn.value.trim(); state.target = tgtIn.value.trim();
        start(box, state, false);
      } } }));
    }
    box.appendChild(actions);
    if (running) poll(box, state, bar, status);
  }

  function progressText(p) {
    if (!p || p.state === "idle") return "";
    if (p.state === "canceled") return p.text;
    if (p.state === "done") return "Finished.";
    var t = p.text || "";
    if (p.total) {
      t += " - " + gb(p.done) + " of " + gb(p.total) + (p.rate ? " at " + gb(p.rate) + "/s" : "") + (p.eta_s != null ? ", about " + dur(p.eta_s) + " left" : "");
    }
    return t;
  }

  function start(box, state, confirmed) {
    return C.api("POST", "/api/basalt/start", { basalt_dir: state.dir, target: state.target, confirmed: confirmed }).then(function (r) {
      if (r.needs_confirm) {
        return C.askConfirm({ title: "Set up Basalt on this PC?", message: r.warning + "\n\nLicenses:\n- " + (r.licenses || []).join("\n- "), confirmLabel: "Accept and start" }).then(function (ok) {
          if (ok) return start(box, state, true);
        });
      }
      renderBasalt(box, state);
    }).catch(C.fail);
  }

  /* While it runs, only the progress is asked for (cheap); when it stops, the whole section is drawn again. */
  function poll(box, state, bar, status) {
    if (timer) clearTimeout(timer);
    timer = setTimeout(function () {
      if (!box.isConnected) { timer = null; return; }
      C.api("GET", "/api/basalt?progress=1").then(function (r) {
        if (!r.running) { renderBasalt(box, state); return; }
        var p = r.progress || {};
        bar.value = p.total ? Math.round(100 * p.done / p.total) : 0;
        status.textContent = progressText(p);
        poll(box, state, bar, status);
      }).catch(function () { poll(box, state, bar, status); });
    }, 1500);
  }

  /* ---- Recommended models ---- */
  function renderRecommended(box) {
    C.clear(box);
    return C.api("GET", "/api/setup/recommended").then(function (r) {
      box.appendChild(h("div", { cls: "panel-head" }, h("h2", { text: "Recommended models" })));
      box.appendChild(h("p", { cls: "hint", text: r.note + " These are starting points, not rankings." }));
      r.tiers.forEach(function (t) {
        var rows = r.models.filter(function (m) { return m.tier === t.id; });
        if (!rows.length) return;
        var here = rows.some(function (m) { return m.match; });
        box.appendChild(h("h3", { text: t.label + (here ? " (matches this PC)" : "") }));
        rows.forEach(function (m) {
          var line = h("div", { cls: "list-item" + (m.match ? " current" : "") },
            h("span", { cls: "name", text: m.name }),
            h("span", { cls: "chip muted", text: "provisional" }),
            m.advanced ? h("span", { cls: "chip muted", text: "advanced" }) : null,   /* launch build (T1): the Basalt tier is for advanced setups */
            m.match ? h("span", { cls: "chip ok", text: "fits this PC" }) : null,
            h("span", { cls: "sub", text: m.why }));
          box.appendChild(line);
          if (m.engine === "ollama") {
            box.appendChild(h("p", { cls: "hint" }, "Ollama: ", h("code", { text: m.ollama_pull }), "   LM Studio: search for ", h("code", { text: m.lmstudio_search })));
          } else {
            box.appendChild(h("p", { cls: "hint", text: "About " + m.size_gb + " GB. Use the Basalt section above to set it up." + (r.basalt_fits ? "" : " This PC does not meet its needs.") }));
          }
        });
      });
    }).catch(function (e) { box.appendChild(h("p", { cls: "status-bad", text: e.message })); });
  }

  /* The Models screen calls this: both sections, below the model list. */
  function render(parent) {
    var basalt = h("section", { cls: "panel", id: "basalt-setup" });
    var rec = h("section", { cls: "panel", id: "recommended-models" });
    parent.appendChild(basalt);
    parent.appendChild(rec);
    renderBasalt(basalt, null);
    renderRecommended(rec);
  }

  /* A one-line suggestion for the first-run panels: shown only when this PC can run Basalt. */
  function suggest(parent) {
    var slot = h("div");
    parent.appendChild(slot);
    C.api("GET", "/api/setup/recommended").then(function (r) {
      if (!r.basalt_fits) return;
      slot.appendChild(h("p", { cls: "hint" }, "This PC has the graphics hardware for Qwen3.8-Flash-Next with Basalt. ",
        h("a", { href: "#basalt-setup", text: "See the Basalt section on Models", on: { click: function (e) {
          e.preventDefault();
          if (C.go) C.go("models");
          setTimeout(function () { var s = document.getElementById("basalt-setup"); if (s) s.scrollIntoView(); }, 300);
        } } })));
    }).catch(function () {});
  }

  var api = { init: init, render: render, suggest: suggest, progressText: progressText };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.TrigamiBasalt = api;
})(typeof window !== "undefined" ? window : this);
