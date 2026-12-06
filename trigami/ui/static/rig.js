/* Trigami GUI: My rig, the model and engine setup wizard and the Rig Score screens (ARCHITECTURE 1.13, 1.15,
   1.16). Loaded before app.js, which calls TrigamiRig.init(helpers) and then TrigamiRig.render(view, root).
   Same rules as app.js: text only through textContent (h() helper), markup only through DOM calls, the SVG
   through createElementNS, no style attributes. All fit math comes from the server (/api/setup/fit). */
(function () {
  "use strict";
  var C = null;                 /* helpers handed over by app.js */
  var NS = "http://www.w3.org/2000/svg";
  var CTX_STOPS = [4096, 8192, 16384, 32768, 65536, 131072, 262144];
  var R = { catalog: null, ctxIdx: 3, fitTimer: null, poll: null, picked: [] };

  function h() { return C.h.apply(null, arguments); }
  function bytes(n) {
    if (!n && n !== 0) return "?";
    var g = n / 1e9;
    return (g >= 10 ? Math.round(g) : Math.round(g * 10) / 10) + " GB";
  }
  function mem(n) {                 /* RAM and video memory: binary, shown the way the box says it */
    if (!n) return "unknown";
    var g = n / 1073741824;
    return (g >= 10 ? Math.round(g) : Math.round(g * 10) / 10) + " GB";
  }
  function ctxText(n) { return n >= 1024 ? Math.round(n / 1024) + "k" : String(n); }
  function chipFor(fit) { return fit === "gpu" || fit === "offload" || fit === "cpu" ? "ok" : (fit === "ssd" ? "muted" : "bad"); }

  /* ---------------- the picture ---------------- */
  function s(tag, attrs, kids) {
    var n = document.createElementNS(NS, tag);
    Object.keys(attrs || {}).forEach(function (k) { n.setAttribute(k, attrs[k]); });
    (kids || []).forEach(function (k) { n.appendChild(k); });
    return n;
  }

  /* A simple figure: head = model, heart = engine, body and hands = the harness. Decorative (aria-hidden); the
     real controls are the labeled buttons beside and on top of it. */
  function figure() {
    var svg = s("svg", { viewBox: "0 0 240 340", "class": "rig-svg", "aria-hidden": "true", focusable: "false" }, [
      s("g", { "class": "part body", "data-part": "body" }, [
        s("rect", { x: "70", y: "122", width: "100", height: "132", rx: "26" }),
        s("path", { d: "M72 138 L28 196 L44 212 L84 170" }),
        s("path", { d: "M168 138 L212 196 L196 212 L156 170" }),
        s("circle", { cx: "36", cy: "206", r: "13" }),
        s("circle", { cx: "204", cy: "206", r: "13" }),
        s("path", { d: "M96 254 L90 320 M144 254 L150 320" })
      ]),
      s("g", { "class": "part head", "data-part": "head" }, [
        s("circle", { cx: "120", cy: "62", r: "46" }),
        s("path", { d: "M92 62 C92 44 108 40 112 52 C116 40 134 42 134 58 C146 58 148 74 136 78 C134 90 112 92 108 80 C96 80 90 70 92 62 Z", "class": "brain" })
      ]),
      s("g", { "class": "part heart", "data-part": "heart" }, [
        s("path", { d: "M120 206 C86 182 98 150 120 168 C142 150 154 182 120 206 Z" })
      ])
    ]);
    return svg;
  }

  function renderRig(root, opts) {
    C.api("GET", "/api/rig").then(function (rig) {
      C.clear(root);
      var lab = rig.labels || {};
      root.appendChild(C.pageIntro("One picture of what does the work: the model is the head, the engine is the heart, and Trigami is the body and hands. Pick a part to change it."));
      if (rig.first_run || !rig.configured) {
        root.appendChild(h("div", { cls: "panel rig-firstrun" },
          h("h2", { text: "No model is set up yet" }),
          h("p", { text: "Trigami can look at this computer and suggest a model and an engine that suit it. It only reads your hardware; nothing is downloaded or started." }),
          h("div", { cls: "row" }, h("button", { type: "button", cls: "btn primary", text: "Find a model for this PC", on: { click: function () { C.go("find"); } } }),
            h("button", { type: "button", cls: "btn", text: "I will add one by hand", on: { click: function () { C.go("models"); } } }))));
      }
      var parts = [
        { id: "head", title: "Head: the model", text: rig.model.label, hint: "Choose a different model", act: function () { openModelPicker(); } },
        { id: "heart", title: "Heart: the engine", text: rig.engine.label, hint: "Choose a different engine", act: function () { openEnginePicker(); } },
        { id: "body", title: "Body and hands: the harness", text: rig.harness.label, hint: "See the safety settings", act: function () { C.openSettings("safety"); } }
      ];
      var fig = h("div", { cls: "rig-figure", attrs: { role: "group", "aria-label": "Your rig" } });
      fig.appendChild(figure());
      var list = h("div", { cls: "rig-parts" });
      function hot(id) { if (id) fig.setAttribute("data-hot", id); else fig.removeAttribute("data-hot"); }
      parts.forEach(function (p) {
        /* on the picture: a real button for mouse and touch, left out of the tab order because the labeled list has the same buttons */
        fig.appendChild(h("button", { type: "button", cls: "rig-hit " + p.id, tabIndex: -1, attrs: { "aria-hidden": "true", title: p.title }, on: {
          click: p.act, mouseenter: function () { hot(p.id); }, mouseleave: function () { hot(""); } } }));
        list.appendChild(h("button", { type: "button", cls: "rig-part " + p.id, attrs: { "data-part": p.id }, on: {
          click: p.act, focus: function () { hot(p.id); }, blur: function () { hot(""); }, mouseenter: function () { hot(p.id); }, mouseleave: function () { hot(""); } } },
          h("span", { cls: "rig-part-title", text: p.title }),
          h("span", { cls: "rig-part-text", text: p.text }),
          h("span", { cls: "rig-part-hint", text: p.hint })));
      });
      root.appendChild(h("div", { cls: "rig-layout" }, fig, list));

      var scanBox = h("section", { cls: "panel" });
      root.appendChild(scanBox);
      renderSpecCard(scanBox, false);
      var last = h("section", { cls: "panel" });
      root.appendChild(last);
      C.api("GET", "/api/rig/score/history").then(function (r) {
        var run = (r.runs || [])[0];
        last.appendChild(h("div", { cls: "panel-head" }, h("h2", { text: lab.score || "Rig Score" }),
          h("button", { type: "button", cls: "btn small", text: "Open", on: { click: function () { C.go("score"); } } })));
        last.appendChild(run ? h("p", null, h("strong", { text: "Rig Score " + run.rig_score }), ", Brain " + run.brain + ", Speed " + run.speed + " on the last run (" + (run.score_version || "") + ", provisional reference).")
          : h("p", { cls: "hint", text: "Not scored yet. Scoring is optional and only runs when you ask and confirm." }));
      }).catch(function () {});
    }).catch(function (e) { root.appendChild(h("p", { cls: "status-bad", text: e.message })); });
  }

  /* ---------------- hardware card ---------------- */
  function renderSpecCard(box, compact) {
    C.clear(box);
    box.appendChild(h("p", { cls: "hint", text: "Looking at this computer..." }));
    return C.api("GET", "/api/setup/scan").then(function (sc) { drawSpec(box, sc, compact); }).catch(function (e) {
      C.clear(box); box.appendChild(h("p", { cls: "status-bad", text: e.message }));
    });
  }
  function drawSpec(box, sc, compact) {
    C.clear(box);
    var rescan = h("button", { type: "button", cls: "btn small", text: "Scan again", on: { click: function () {
      rescan.disabled = true;
      C.api("POST", "/api/setup/scan", {}).then(function (n) { drawSpec(box, n, compact); R.catalogFit = null; if (R.onRescan) R.onRescan(); }).catch(function (e) { rescan.disabled = false; C.fail(e); });
    } } });
    box.appendChild(h("div", { cls: "panel-head" }, compact ? h("span", { cls: "grow" }) : h("h2", { text: "This computer" }), rescan));
    var dl = h("dl", { cls: "kv spec" });
    function row(k, v) { dl.appendChild(h("dt", { text: k })); dl.appendChild(h("dd", { text: v })); }
    var cpu = sc.cpu || {}, ram = sc.ram || {}, os = sc.os || {};
    row("System", ((os.name || "") + " " + (os.version || "")).trim() || "Unknown");
    row("Processor", (cpu.model || "Unknown") + " (" + (cpu.cores || "?") + " cores, " + (cpu.threads || "?") + " threads; AVX2 " + yn(cpu.avx2) + ", AVX-512 " + yn(cpu.avx512) + ")");
    row("Memory", mem(ram.total) + " total, " + mem(ram.free) + " free right now");
    if (!(sc.gpus || []).length) row("Graphics", "No graphics card found, so models would run on the processor");
    (sc.gpus || []).forEach(function (g) {
      var link = g.pcie_width_max ? "; PCIe up to gen " + (g.pcie_gen_max || "?") + " x" + g.pcie_width_max + (g.pcie_width ? ", now x" + g.pcie_width : "") : "";
      row("Graphics " + (g.index != null ? g.index : ""), g.name + ", " + mem(g.vram_total) + (g.unified ? " (shared with the system)" : "") + link);
    });
    (sc.disks || []).forEach(function (d) {
      row("Drive " + d.drive, mem(d.free) + " free of " + mem(d.total) + " (" + (d.kind === "unknown" ? "type unknown" : d.kind.toUpperCase()) + ")");
    });
    var w = sc.wsl || {};
    if (w.available) row("WSL2", "Available" + (w.memory_cap_bytes ? ", memory limit " + mem(w.memory_cap_bytes) + (w.cap_source === "wslconfig" ? " (from your .wslconfig)" : " (the default: half of your RAM)") : ""));
    else if (os.system === "windows") row("WSL2", "Not found");
    box.appendChild(dl);
    (sc.notes || []).forEach(function (n) { box.appendChild(h("p", { cls: "hint", text: n })); });
    box.appendChild(h("p", { cls: "hint", text: "This is a read-only look at your hardware. It starts no model and no engine, and the result stays on this computer." }));
  }
  function yn(v) { return v ? "yes" : (v === false ? "no" : "unknown"); }

  /* ---------------- the fit list ---------------- */
  function loadCatalog() {
    if (R.catalog) return Promise.resolve(R.catalog);
    return C.api("GET", "/api/setup/catalog").then(function (c) { R.catalog = c; return c; });
  }

  /* Renders the context slider and the live list of models into `box`. opts.engine filters to one engine. */
  function fitList(box, opts) {
    opts = opts || {};
    C.clear(box);
    var out = h("div", { cls: "fit-rows", attrs: { "aria-live": "polite" } });
    var value = h("output", { cls: "ctx-value", text: ctxText(CTX_STOPS[R.ctxIdx]) + " tokens", attrs: { id: "ctx-out" } });
    var slider = h("input", { type: "range", cls: "ctx-slider", id: "ctx-slider", min: 0, max: CTX_STOPS.length - 1, step: 1, value: R.ctxIdx,
      attrs: { "aria-valuetext": ctxText(CTX_STOPS[R.ctxIdx]) + " tokens", "aria-describedby": "ctx-help" } });
    var lab = h("label", { cls: "lab", for: "ctx-slider", text: "How much the model can read at once (context length)" });
    var help = h("p", { cls: "hint", id: "ctx-help", text: "A longer context needs more memory. Slide it and the list below updates." });
    box.appendChild(h("div", { cls: "ctx-box" }, lab, h("div", { cls: "row" }, slider, value), help));
    box.appendChild(out);
    var seq = 0;
    function load() {
      var my = ++seq, ctx = CTX_STOPS[R.ctxIdx];
      Promise.all([loadCatalog(), C.api("GET", "/api/setup/fit?ctx=" + ctx), C.api("GET", "/api/setup/detect").catch(function () { return null; })]).then(function (all) {
        if (my !== seq) return;
        drawRows(out, all[0], all[1], all[2], opts);
      }).catch(function (e) { if (my === seq) { C.clear(out); out.appendChild(h("p", { cls: "status-bad", text: e.message })); } });
    }
    slider.addEventListener("input", function () {
      R.ctxIdx = parseInt(slider.value, 10) || 0;
      var t = ctxText(CTX_STOPS[R.ctxIdx]) + " tokens";
      value.textContent = t; slider.setAttribute("aria-valuetext", t);
      clearTimeout(R.fitTimer); R.fitTimer = setTimeout(load, 120);
    });
    R.onRescan = load;
    load();
  }

  function drawRows(out, cat, fit, found, opts) {
    C.clear(out);
    var models = {}; cat.models.forEach(function (m) { models[m.id] = m; });
    var rows = fit.rows.filter(function (r) { return !opts.engine || models[r.model].engines.indexOf(opts.engine) >= 0; });
    var existing = [];
    if (found) {
      (found.ollama.models || []).forEach(function (m) { existing.push({ kind: "Ollama", source: "ollama", name: m.name, size: m.size_bytes }); });
      (found.lmstudio.models || []).forEach(function (m) { existing.push({ kind: "LM Studio", source: "lmstudio", name: m.name, size: m.size_bytes, file: m.file }); });
      if (!existing.length && (found.ollama.found || found.lmstudio.found)) {
        out.appendChild(h("p", { cls: "hint", text: "Found " + [found.ollama.found ? "Ollama" : "", found.lmstudio.found ? "LM Studio" : ""].filter(Boolean).join(" and ") + ", but no downloaded models were listed. Trigami only reads their folders; it never starts them." }));
      }
    }
    if (existing.length) {
      out.appendChild(h("h3", { cls: "fit-group", text: "Already on this computer (no download needed)" }));
      existing.forEach(function (e) {
        out.appendChild(h("article", { cls: "fit-card existing" },
          h("div", { cls: "panel-head" }, h("h3", { text: e.name }), h("span", { cls: "chip muted", text: e.kind }), h("span", { cls: "hint", text: bytes(e.size) })),
          h("div", { cls: "row" }, h("button", { type: "button", cls: "btn small primary", text: "Register this model", on: { click: function () { registerFlow({ source: e.source, model: e.name }); } } }))));
      });
    }
    var anyFits = rows.some(function (r) { return r.fit === "gpu" || r.fit === "offload" || r.fit === "cpu"; });
    if (!anyFits && C.openPanel) {
      out.appendChild(h("div", { cls: "fit-none", attrs: { role: "note" } },
        h("p", { cls: "fit-warn", text: "Nothing fits this PC well. You can use a model on another computer you own (Models > Use a model on another computer) or a cloud model with an API key (Models > Fallback model)." }),
        h("div", { cls: "row" },
          h("button", { type: "button", cls: "btn small primary", text: "Use a model on another computer", on: { click: function () { C.openPanel("models.pair"); } } }),
          h("button", { type: "button", cls: "btn small", text: "Set up a fallback model", on: { click: function () { C.openPanel("models.fallback"); } } }))));
    }
    out.appendChild(h("h3", { cls: "fit-group", text: opts.engine ? "Models that work with this engine" : "From the catalog, best fit first" }));
    if (!rows.length) out.appendChild(h("p", { cls: "hint", text: "Nothing in the catalog matches." }));
    rows.forEach(function (r) {
      var m = models[r.model], q = m.quants.filter(function (x) { return x.id === r.quant; })[0];
      var pros = q.pros || m.pros, cons = q.cons || m.cons, best = q.best_for || m.best_for;
      var card = h("article", { cls: "fit-card " + r.fit, attrs: { "data-model": m.id, "data-quant": q.id } });
      card.appendChild(h("div", { cls: "panel-head" },
        h("h3", { text: m.name + (m.quants.length > 1 ? " " + q.label : "") }),
        h("span", { cls: "chip " + chipFor(r.fit), text: r.label }),
        m.custom ? h("span", { cls: "chip muted", text: "Your catalog" }) : null));
      card.appendChild(h("p", { cls: "fit-reason", text: String(r.reason || "").replace(/can hold about 0\.0 GB/, "can hold almost nothing") }));
      if (r.speed) card.appendChild(h("p", { cls: "fit-speed", text: "Speed: " + r.speed.text }));
      (r.warnings || []).forEach(function (w) { card.appendChild(h("p", { cls: "fit-warn", text: w })); });
      var info = h("dl", { cls: "kv fit-info" });
      info.appendChild(h("dt", { text: "Good" })); info.appendChild(h("dd", { text: pros }));
      info.appendChild(h("dt", { text: "Not so good" })); info.appendChild(h("dd", { text: cons }));
      info.appendChild(h("dt", { text: "Best for" })); info.appendChild(h("dd", { text: best }));
      if (q.quality) info.appendChild(h("dt", { text: "Quality" })), info.appendChild(h("dd", { text: q.quality.same_top1_vs_q8 + "% of the time it picks the same next word as the full-size (Q8) version" }));
      if (q.note) info.appendChild(h("dt", { text: "Note" })), info.appendChild(h("dd", { text: q.note }));
      info.appendChild(h("dt", { text: "Download" })); info.appendChild(h("dd", { text: (q.size_estimate ? "about " : "") + bytes(q.file_bytes) + (q.size_estimate ? " (estimate)" : "") + ", " + m.license }));
      card.appendChild(info);
      var can = r.fit === "gpu" || r.fit === "offload" || r.fit === "cpu" || r.fit === "ssd";
      card.appendChild(h("div", { cls: "row" },
        h("button", { type: "button", cls: "btn small " + (can ? "primary" : ""), text: "What to download", on: { click: function () { planDialog(m, q, opts.engine || m.engines[0]); } } }),
        h("button", { type: "button", cls: "btn small", text: "Register this model", on: { click: function () { registerFlow({ source: "catalog", model: m.id, quant: q.id, engine: opts.engine || m.engines[0], ctx: fit.ctx }); } } })));
      out.appendChild(card);
    });
    (cat.custom_errors || []).forEach(function (e) { out.appendChild(h("p", { cls: "fit-warn", text: "Skipped a custom catalog entry: " + e })); });
    out.appendChild(h("p", { cls: "hint", text: "Speeds marked estimate come from memory bandwidth and are rough. Lines that say measured were timed on a similar computer." }));
    (cat.measured_notes || []).forEach(function (n) { out.appendChild(h("p", { cls: "hint", text: n.text })); });
  }

  /* ---------------- pickers (head and heart) ---------------- */
  function openModelPicker(opts) {
    var body = h("div", { cls: "picker-body" });
    C.openDialog({ title: "Choose a model", body: body, cls: "wide fit-dialog", foot: h("div", { cls: "dialog-foot" }, h("span", { cls: "hint", text: "Nothing starts or downloads from here." })) });
    fitList(body, opts || {});
  }

  function openEnginePicker() {
    var body = h("div", { cls: "picker-body" }, h("p", { cls: "hint", text: "Looking at this computer..." }));
    C.openDialog({ title: "Choose an engine", body: body, cls: "wide fit-dialog" });
    C.api("GET", "/api/setup/engines").then(function (rec) { C.clear(body); drawEngines(body, rec, true); }).catch(function (e) { C.clear(body); body.appendChild(h("p", { cls: "status-bad", text: e.message })); });
  }

  function drawEngines(box, rec, withModels) {
    rec.engines.forEach(function (e) {
      var card = h("article", { cls: "fit-card engine " + (e.supported ? "" : "blocked"), attrs: { "data-engine": e.id } });
      card.appendChild(h("div", { cls: "panel-head" }, h("h3", { text: e.name }),
        (e.tags || []).map(function (t) { return h("span", { cls: "chip ok", text: t }); }),
        e.supported ? null : h("span", { cls: "chip bad", text: "Not on this PC" })));
      var info = h("dl", { cls: "kv fit-info" });
      info.appendChild(h("dt", { text: "Good" })); info.appendChild(h("dd", { text: e.pros }));
      info.appendChild(h("dt", { text: "Not so good" })); info.appendChild(h("dd", { text: e.cons }));
      info.appendChild(h("dt", { text: "Best for" })); info.appendChild(h("dd", { text: e.best_for }));
      card.appendChild(info);
      if (e.reasons.length) card.appendChild(h("ul", { cls: "reasons" }, e.reasons.map(function (r) { return h("li", { text: r }); })));
      if (e.blockers.length) card.appendChild(h("ul", { cls: "reasons bad" }, e.blockers.map(function (r) { return h("li", { text: r }); })));
      if (withModels && e.supported) card.appendChild(h("div", { cls: "row" }, h("button", { type: "button", cls: "btn small", text: "Show models for " + e.name, on: { click: function () { openModelPicker({ engine: e.id }); } } })));
      box.appendChild(card);
    });
  }

  /* ---------------- guided setup, phase 1 ---------------- */
  function planDialog(m, q, engine) {
    var body = h("div", { cls: "dl-plan" }, h("p", { cls: "hint", text: "Working out what you would need..." }));
    var rec, foot = h("div", { cls: "dialog-foot" });
    rec = C.openDialog({ title: "What you would download", body: body, cls: "wide", foot: foot });
    C.api("POST", "/api/setup/plan", { model: m.id, quant: q.id, engine: engine, ctx: CTX_STOPS[R.ctxIdx] }).then(function (p) {
      C.clear(body); C.clear(foot);
      body.appendChild(h("p", null, "Trigami does not download anything in this version. Here is exactly what you would get, so you can do it yourself."));
      var dl = h("dl", { cls: "kv dl-kv" });
      function row(k, v) { dl.appendChild(h("dt", { text: k })); dl.appendChild(v); }
      row("Name", h("dd", { text: p.model + " (" + p.quant + ")" }));
      row("Engine", h("dd", { text: p.engine }));
      var src = h("dd");
      src.appendChild(document.createTextNode(p.source.name));
      if (p.source.url) { src.appendChild(document.createTextNode(" ")); src.appendChild(h("a", { text: p.source.url, href: p.source.url, target: "_blank", rel: "noopener noreferrer" })); }
      row("Source", src);
      row("Size", h("dd", { text: (p.size_estimate ? "about " : "") + bytes(p.size_bytes) + (p.size_estimate ? " (an estimate; check the page before you download)" : "") }));
      row("License", h("dd", { text: p.license }));
      row("Suggested folder", h("dd", { text: p.suggested_folder }));
      p.drives.forEach(function (d) { row("Drive " + d.drive, h("dd", { text: mem(d.free) + " free, " + (d.enough ? "enough" : "not enough") + (d.kind !== "unknown" ? " (" + d.kind.toUpperCase() + ")" : "") })); });
      body.appendChild(dl);
      p.warnings.forEach(function (w) { body.appendChild(h("p", { cls: "fit-warn", text: w })); });
      var steps = h("ol", { cls: "dl-steps" }, p.steps.map(function (t) { return h("li", { text: t }); }));
      var cmdText = p.commands.join("\n");
      var instr = p.steps.map(function (t, i) { return (i + 1) + ". " + t; }).join("\n") + (cmdText ? "\n\n" + cmdText : "");
      var self = h("div", { cls: "dl-self" }, h("p", { cls: "hint", text: "Copy these instructions, follow them, and come back to register the model." }),
        h("textarea", { cls: "dl-text", readOnly: true, rows: Math.min(14, instr.split("\n").length + 1), value: instr, attrs: { "aria-label": "Instructions to copy" } }));
      self.hidden = true;
      body.appendChild(steps);
      p.commands.forEach(function (c) { body.appendChild(h("div", { cls: "cmd-line" }, h("code", { text: c }), copyButton(c))); });
      body.appendChild(self);
      var mine = h("button", { type: "button", cls: "btn primary", text: "I'll download it myself", on: { click: function () { self.hidden = false; mine.hidden = true; self.querySelector("textarea").focus(); } } });
      foot.appendChild(h("button", { type: "button", cls: "btn", text: "Close", on: { click: function () { C.closeDialog(rec); } } }));
      foot.appendChild(copyButton(instr, "Copy instructions"));
      foot.appendChild(mine);
      foot.appendChild(h("button", { type: "button", cls: "btn", text: "Register this model", on: { click: function () { C.closeDialog(rec); registerFlow({ source: "catalog", model: m.id, quant: q.id, engine: engine, ctx: CTX_STOPS[R.ctxIdx] }); } } }));
    }).catch(function (e) { C.clear(body); body.appendChild(h("p", { cls: "status-bad", text: e.message })); });
  }

  function copyButton(text, label) {
    var b = h("button", { type: "button", cls: "btn small", text: label || "Copy" });
    b.addEventListener("click", function () {
      function ok() { b.textContent = "Copied"; setTimeout(function () { b.textContent = label || "Copy"; }, 1500); }
      if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(text).then(ok, function () { C.toast("Select the text and copy it by hand", true); });
      else C.toast("Select the text and copy it by hand", true);
    });
    return b;
  }

  /* Writes one registry entry, only after the person confirms what will be written. */
  function registerFlow(pick, replace) {
    C.api("POST", "/api/setup/register", { pick: pick, replace: !!replace }).then(function (prev) {
      var keys = Object.keys(prev.entry);
      var dl = h("dl", { cls: "kv" });
      keys.forEach(function (k) { dl.appendChild(h("dt", { text: k })); dl.appendChild(h("dd", { text: String(prev.entry[k]) })); });
      return C.askConfirm({ title: "Add " + prev.name + "?", message: prev.warning, details: dl, confirmLabel: prev.exists ? "Replace it" : "Add this model" }).then(function (yes) {
        if (!yes) return;
        return C.api("POST", "/api/setup/register", { pick: pick, confirmed: true, replace: prev.exists }).then(function (res) {
          C.toast("Added " + res.name + ". Nothing was started.");
          C.refreshState();
          C.go("rig");
        });
      });
    }).catch(C.fail);
  }

  /* ---------------- the wizard (Find a model) ---------------- */
  function renderFind(root) {
    root.appendChild(C.pageIntro("Four steps: look at this computer, pick the program that runs the model, pick a model that fits, then download it yourself. Nothing is downloaded or started for you."));
    var s1 = h("section", { cls: "panel wiz" }, h("h2", { text: "1. This computer" }));
    var spec = h("div"); s1.appendChild(spec);
    var s2 = h("section", { cls: "panel wiz" }, h("h2", { text: "2. An engine" }), h("p", { cls: "hint", text: "The engine is the program that runs the model. The first line is Trigami's pick for this computer; the cards below say why." }));
    var eng = h("div"); s2.appendChild(eng);
    var s3 = h("section", { cls: "panel wiz" }, h("h2", { text: "3. A model" }));
    var picks = h("div", { cls: "starter" }); s3.appendChild(picks);
    var list = h("div"); s3.appendChild(list);
    root.appendChild(s1); root.appendChild(s2); root.appendChild(s3);
    root.appendChild(h("section", { cls: "panel wiz" }, h("h2", { text: "4. Get it and register it" }),
      h("p", { text: "Choose What to download on a model above. It shows the name, the source, the size and the license, and gives you instructions to follow yourself. When the model is on your computer, choose Register this model." }),
      h("p", { cls: "hint", text: "Automatic downloads with checksum checks are planned for a later version." })));
    renderSpecCard(spec, true);
    C.api("GET", "/api/setup/engines").then(function (rec) {
      var top = rec.engines.filter(function (x) { return x.id === rec.recommended; })[0];
      if (top) eng.appendChild(h("p", { cls: "rec-line", attrs: { "data-rec": top.id } }, h("strong", { text: "Start with " + top.name + ". " }), top.reasons[0] || top.best_for,
        rec.easiest && rec.easiest !== rec.recommended ? " For the simplest install instead, choose " + rec.engines.filter(function (x) { return x.id === rec.easiest; })[0].name + "." : ""));
      drawEngines(eng, { engines: rec.engines.slice(0, 3) }, false);
      if (rec.engines.length > 3) eng.appendChild(h("div", { cls: "row" }, h("button", { type: "button", cls: "btn small", text: "See all engines", on: { click: openEnginePicker } })));
    }).catch(function (e) { eng.appendChild(h("p", { cls: "status-bad", text: e.message })); });
    C.api("GET", "/api/setup/picks?ctx=" + CTX_STOPS[R.ctxIdx]).then(function (p) {
      picks.appendChild(h("p", { cls: "hint", text: "Starter picks for: " + p.tier_title }));
      var wrap = h("div", { cls: "cards" });
      p.picks.forEach(function (x) {
        wrap.appendChild(h("div", { cls: "pick-card" }, h("strong", { text: x.title }), h("span", { text: x.name + " " + x.label }),
          h("span", { cls: "chip " + chipFor(x.fit), text: x.label_fit }), h("span", { cls: "hint", text: x.why + (x.speed ? " " + x.speed.text + "." : "") }),
          h("button", { type: "button", cls: "btn small", text: "What to download", on: { click: function () {
            loadCatalog().then(function (cat) {
              var m = cat.models.filter(function (y) { return y.id === x.model; })[0];
              planDialog(m, m.quants.filter(function (y) { return y.id === x.quant; })[0], x.engine);
            });
          } } })));
      });
      picks.appendChild(wrap);
    }).catch(function () {});
    fitList(list, {});
  }

  /* ---------------- Rig Score (v2) ---------------- */
  var TIER_LABEL = { "1": "T1 simple edits", "2": "T2 multi-step edits", "3": "T3 multi-file fixes", "4": "T4 feature and debugging", "LC": "Long context" };
  var SPEED_PART = { decode: "Writing speed", prefill: "Reading speed", ttft: "First word at 8k", cold_start: "Cold start" };

  function num(v, digits) { return v == null ? "not measured" : (digits ? Number(v).toFixed(digits) : String(Math.round(v))); }
  function pct(v) { return v == null ? "" : Math.round(v * 100) + "%"; }

  function bigNumber(label, value, sub, cls) {
    return h("div", { cls: "score-cell " + (cls || "") }, h("span", { cls: "score-label", text: label }),
      h("span", { cls: cls === "head" ? "score-big" : "score-mid", text: value }), h("span", { cls: "score-sub", text: sub || "" }));
  }

  function referenceChips(res) {
    var cal = res.calibration || {};
    var chips = [h("span", { cls: "chip muted", text: res.score_version })];
    chips.push(h("span", { cls: "chip warn", text: (cal.label || "provisional reference, estimated") + " (" + (cal.version || "?") + ")" }));
    chips.push(h("span", { cls: "chip muted", text: res.quick ? "Quick run (1 run)" : (res.summary ? res.summary.runs + " runs, median" : "") }));
    if (res.unstable) chips.push(h("span", { cls: "chip bad", text: "Unstable (spread over 10%)" }));
    if (res.partial) chips.push(h("span", { cls: "chip bad", text: "Partial suite" }));
    var smp = (res.rig || {}).sampling || {};
    if (smp.deterministic === false) chips.push(h("span", { cls: "chip muted", text: "Nondeterministic" }));
    if (res.canceled) chips.push(h("span", { cls: "chip bad", text: "Stopped early" }));
    return h("div", { cls: "chip-row" }, chips);
  }

  function classPanel(view) {
    var box = h("section", { cls: "class-box" });
    if (!view) return box;
    box.appendChild(h("h3", { text: "You vs your class" }));
    if (!view.class) { box.appendChild(h("p", { cls: "hint", text: view.note })); return box; }
    var mem = view.memory_gb ? " (your memory budget: about " + view.memory_gb + " GB of video memory plus RAM)" : "";
    box.appendChild(h("p", { cls: "hint", text: "Class: " + view.label + (view.hosted ? ", hosted models are never mixed into home comparisons" : mem) + "." }));
    if (!view.entries.length) { box.appendChild(h("p", { text: view.note })); return box; }
    var list = h("div", { cls: "class-list" });
    view.entries.forEach(function (e) {
      var vs = e.vs || {};
      function d(k) { return vs[k] == null ? "" : " (you " + (vs[k] >= 0 ? "+" : "") + vs[k] + ")"; }
      list.appendChild(h("div", { cls: "class-entry" },
        h("div", { cls: "row-tight" }, h("strong", { text: e.title }), h("span", { cls: "chip " + (e.basis === "measured" ? "ok" : "muted"), text: e.basis === "measured" ? "measured" : "estimate" })),
        h("p", { cls: "hint", text: e.rig }),
        h("p", { text: "Rig Score " + e.rig_score + d("rig_score") + ", Brain " + e.brain + d("brain") + ", Speed " + e.speed + d("speed") })));
    });
    box.appendChild(list);
    box.appendChild(h("p", { cls: "hint", text: "Reference entries come with Trigami and are not a leaderboard. Nothing is uploaded." }));
    return box;
  }

  function resultCard(res) {
    var card = h("div", { cls: "score-card" });
    if (res.score_version !== (R.version || res.score_version)) {
      card.appendChild(h("p", { cls: "fit-warn", text: "This is an older score version (" + res.score_version + "). It is kept for reading and is never compared with the current version." }));
      card.appendChild(h("p", null, h("strong", { text: String(res.total) }), " out of 1000."));
      return card;
    }
    card.appendChild(referenceChips(res));
    var sum = res.summary || {};
    var rigS = sum.rig_score || {}, brainS = sum.brain || {}, spd = sum.speed || {};
    card.appendChild(h("div", { cls: "score-hero" },
      bigNumber("Rig Score", res.rig_score == null ? "-" : String(res.rig_score), "1000 = the reference rig", "head"),
      bigNumber("Brain", res.brain == null ? "-" : String(res.brain), "out of 100"),
      bigNumber("Speed (your model)", res.speed == null ? "-" : String(res.speed), "100 = the reference rig")));
    var rel = sum.reliability || {};
    var lines = h("ul", { cls: "task-list" });
    lines.appendChild(h("li", null, h("strong", { text: "Reliability " }), res.reliability == null ? "not measured" : res.reliability + " out of 100",
      " (valid tool calls " + pct(rel.format) + ", clean finishes " + pct(rel.clean) + (rel.consistency == null ? ", consistency not measured for a quick run" : ", same result each run " + pct(rel.consistency)) + "). Shown, not added into the Rig Score."));
    if (rigS.n > 1) lines.appendChild(h("li", null, h("strong", { text: "Spread " }), "Rig Score " + Math.round(rigS.low) + " to " + Math.round(rigS.high) + " over " + rigS.n + " runs (" + pct(rigS.spread) + ")."));
    if (brainS.n > 1) lines.appendChild(h("li", null, "Brain " + brainS.low.toFixed(1) + " to " + brainS.high.toFixed(1) + " over " + brainS.n + " runs."));
    var parts = spd.parts || {};
    var partText = Object.keys(parts).map(function (k) { return (SPEED_PART[k] || k) + " " + parts[k].toFixed(2) + "x"; }).join(", ");
    lines.appendChild(h("li", null, h("strong", { text: "Speed parts " }), partText ? partText + " of the reference." : "none measured."));
    Object.keys(spd.omitted || {}).forEach(function (k) { lines.appendChild(h("li", { cls: "hint", text: (SPEED_PART[k] || k) + " left out: " + spd.omitted[k] + "." })); });
    var smp = (res.rig || {}).sampling || {};
    if (smp.tag) lines.appendChild(h("li", { cls: "hint", text: "Sampling: " + smp.tag + "." }));
    var resr = res.resources || {};
    if (resr.vram_used_bytes != null) lines.appendChild(h("li", { cls: "hint", text: "Video memory used: " + mem(resr.vram_used_bytes) + " of " + mem(resr.vram_total_bytes) + " (shown only, not scored)." }));
    card.appendChild(lines);
    card.appendChild(classPanel(res.class_view));
    var more = C.moreFold("Tier results and every task", false);
    var tiers = h("ul", { cls: "task-list" });
    (sum.tiers || []).forEach(function (t) { tiers.appendChild(h("li", { text: (TIER_LABEL[t.tier] || t.tier) + ": " + t.passed + " of " + t.total + " passed (each counts " + t.weight + ")" })); });
    more.appendChild(tiers);
    var tasks = h("ul", { cls: "task-list" });
    var last = (res.runs || [])[(res.runs || []).length - 1] || { tasks: [] };
    last.tasks.forEach(function (t) {
      var tag = t.did_not_fit ? "Does not fit" : (t.passed ? "Passed" : "Missed");
      tasks.appendChild(h("li", null, h("span", { cls: "chip " + (t.did_not_fit ? "muted" : (t.passed ? "ok" : "bad")), text: tag }), " " + t.title + (t.seconds != null ? " (" + t.seconds + " s)" : "")));
    });
    more.appendChild(h("p", { cls: "hint", text: "Tasks of the last run:" }));
    more.appendChild(tasks);
    card.appendChild(more);
    return card;
  }

  function renderScore(root) {
    root.appendChild(C.pageIntro("Trigami's own benchmark. It gives your rig three numbers from public coding tasks: a Rig Score (correct work per time), Brain and Speed. It never runs by itself."));
    var top = h("section", { cls: "panel" }), live = h("div"), hist = h("section", { cls: "panel" }), cmp = h("div"), old = h("section", { cls: "panel" });
    root.appendChild(top); root.appendChild(live); root.appendChild(cmp); root.appendChild(hist); root.appendChild(old);
    R.shownLatest = false;
    C.api("GET", "/api/rig/score").then(function (info) {
      R.version = info.score_version;
      var cal = info.calibration;
      top.appendChild(h("div", { cls: "panel-head" }, h("h2", { text: info.name }), h("span", { cls: "chip muted", text: info.score_version })));
      top.appendChild(h("p", { cls: "hint ref-note" }, h("span", { cls: "chip muted", text: "Estimate" }), " The reference rig is a " + cal.label + " (" + cal.version + "): " + cal.reference_rig.gpu + ", " + cal.reference_rig.ram_gb + " GB RAM, " + cal.reference_rig.engine + ", " + cal.reference_rig.model + " " + cal.reference_rig.quant + ", " + cal.reference_rig.reasoning + ", " + ctxText(cal.reference_rig.context) + " context. Nobody has measured it yet, so every comparison with it is rough."));
      var go = h("button", { type: "button", cls: "btn primary", text: "Score this rig (" + info.default_runs + " runs)", on: { click: function () { startScore(live, hist, cmp, old, false); } } });
      var quick = h("button", { type: "button", cls: "btn", text: "Quick run (1 run)", on: { click: function () { startScore(live, hist, cmp, old, true); } } });
      top.appendChild(h("div", { cls: "row" }, go, quick));
      top.appendChild(h("p", { cls: "hint", text: "You will see how long it should take and confirm before anything starts. It wakes the model and keeps it busy." }));
      var how = C.moreFold("How it is scored", false);
      how.appendChild(h("p", null, h("strong", { text: "Rig Score (headline): " }), info.formula.rig_score));
      var f = h("ul", { cls: "task-list" });
      ["brain", "speed", "reliability"].forEach(function (k) { f.appendChild(h("li", null, h("strong", { text: k.charAt(0).toUpperCase() + k.slice(1) + ": " }), info.formula[k])); });
      how.appendChild(f);
      top.appendChild(how);
      var list = h("ul", { cls: "task-list" }, info.tasks.map(function (t) { return h("li", { text: (TIER_LABEL[String(t.tier)] || t.tier) + " - " + t.title + ": " + t.prompt }); }));
      var more = C.moreFold("The " + info.tasks.length + " public tasks", false); more.appendChild(list); top.appendChild(more);
    }).catch(function (e) { top.appendChild(h("p", { cls: "status-bad", text: e.message })); });
    status(live, hist, cmp, old);
    drawHistory(hist, cmp, old);
  }

  function startScore(live, hist, cmp, old, quick) {
    C.api("POST", "/api/rig/score/run", { quick: quick }).then(function (prev) {
      if (!prev.needs_confirm) return null;
      var det = h("div");
      det.appendChild(h("p", { cls: "hint", text: "Expected time: " + prev.estimates.full.estimate + " for " + prev.estimates.full.runs + " runs, or " + prev.estimates.quick.estimate + " for a quick run (one pass)." }));
      return C.askConfirm({ title: quick ? "Run a quick score?" : "Score this rig?", message: prev.warning, details: det, confirmLabel: quick ? "Start the quick run" : "Start the score" }).then(function (yes) {
        if (!yes) return null;
        return C.api("POST", "/api/rig/score/run", { confirmed: true, quick: quick }).then(function () { status(live, hist, cmp, old); });
      });
    }).catch(C.fail);
  }

  function status(live, hist, cmp, old) {
    clearTimeout(R.poll);
    C.api("GET", "/api/rig/score/status").then(function (st) {
      var active = st.state === "starting" || st.state === "running";
      if (R.scoreActive && !active) C.refreshState();   /* the score held the run slot; let the composer see it is free again */
      R.scoreActive = active;
      C.clear(live);
      if (st.state === "starting" || st.state === "running") {
        live.appendChild(h("section", { cls: "panel", attrs: { role: "status" } }, h("h2", { text: "Scoring..." }), h("p", { text: st.step || "Starting" }),
          h("button", { type: "button", cls: "btn", text: "Stop", on: { click: function () { C.api("POST", "/api/rig/score/cancel", {}).catch(C.fail); } } })));
        R.poll = setTimeout(function () { status(live, hist, cmp, old); }, 1500);
      } else if (st.state === "done" || st.state === "canceled") {
        live.appendChild(h("section", { cls: "panel" }, h("h2", { text: st.state === "done" ? "Result" : "Stopped" }), st.result && st.result.summary ? resultCard(st.result) : null,
          st.state === "done" ? h("p", { cls: "hint", text: "Saved on this computer only, with the full details of this rig." }) : null));
        drawHistory(hist, cmp, old);
      } else if (st.state === "error") {
        live.appendChild(h("section", { cls: "panel" }, h("p", { cls: "status-bad", text: "The score did not finish: " + st.error })));
      }
    }).catch(function () {});
  }

  function drawHistory(box, cmp, old) {
    C.api("GET", "/api/rig/score/history").then(function (r) {
      C.clear(box);
      box.appendChild(h("div", { cls: "panel-head" }, h("h2", { text: "Past scores" })));
      if (!r.runs.length) box.appendChild(h("p", { cls: "hint", text: "No scores yet." }));
      var chosen = [];
      var compareBtn = h("button", { type: "button", cls: "btn small", text: "Compare the two selected", disabled: true });
      var table = h("div", { cls: "hist", attrs: { role: "list" } });
      r.runs.forEach(function (run) {
        var cb = h("input", { type: "checkbox", attrs: { "aria-label": "Select this run to compare" } });
        cb.addEventListener("change", function () {
          if (cb.checked) chosen.push(run.id); else chosen = chosen.filter(function (x) { return x !== run.id; });
          if (chosen.length > 2) { chosen.shift(); }
          table.querySelectorAll("input[type=checkbox]").forEach(function (c, i) { c.checked = chosen.indexOf(r.runs[i].id) >= 0; });
          compareBtn.disabled = chosen.length !== 2;
        });
        table.appendChild(h("div", { cls: "hist-row run-row", attrs: { role: "listitem" } }, cb,
          h("span", { cls: "when", text: run.finished ? new Date(run.finished * 1000).toLocaleString() : "" }),
          h("span", { cls: "what", text: (run.model || "model") + (run.quant ? " " + run.quant : "") + ", " + (run.engine || "engine") + (run.context ? ", " + ctxText(run.context) : "") + (run.quick ? " (quick)" : "") + (run.unstable ? " (unstable)" : "") }),
          h("strong", { text: "Rig " + num(run.rig_score) + " / Brain " + num(run.brain) + " / Speed " + num(run.speed) }),
          h("button", { type: "button", cls: "btn small ghost", text: "View", on: { click: function () { C.api("GET", "/api/rig/score/runs/" + run.id).then(function (res) { C.clear(cmp); cmp.appendChild(h("section", { cls: "panel" }, h("h2", { text: "Saved score" }), resultCard(res))); }).catch(C.fail); } } }),
          h("button", { type: "button", cls: "btn small ghost", text: "Delete", on: { click: function () { C.api("DELETE", "/api/rig/score/runs/" + run.id).then(function () { drawHistory(box, cmp, old); }).catch(C.fail); } } })));
      });
      compareBtn.addEventListener("click", function () {
        C.api("GET", "/api/rig/score/compare?a=" + chosen[0] + "&b=" + chosen[1]).then(function (c) { drawCompare(cmp, c); }).catch(C.fail);
      });
      if (r.runs.length) { box.appendChild(table); box.appendChild(h("div", { cls: "row" }, compareBtn)); }
      drawOld(old, r);
      if (!R.shownLatest && r.runs.length) {
        R.shownLatest = true;
        C.api("GET", "/api/rig/score/runs/" + r.runs[0].id).then(function (res) { if (!cmp.firstChild) cmp.appendChild(h("section", { cls: "panel" }, h("h2", { text: "Latest saved score" }), resultCard(res))); }).catch(function () {});
      }
    }).catch(function () {});
  }

  function drawOld(box, r) {
    C.clear(box);
    var rows = (r.v1_runs || []);
    if (!rows.length) return;
    box.appendChild(h("div", { cls: "panel-head" }, h("h2", { text: "Earlier scores - " + r.v1_version })));
    box.appendChild(h("p", { cls: "hint", text: "These come from the old sample suite and a different formula. They stay readable, but they are never compared with the current scores." }));
    var table = h("div", { cls: "hist", attrs: { role: "list" } });
    rows.forEach(function (run) {
      table.appendChild(h("div", { cls: "hist-row run-row", attrs: { role: "listitem" } },
        h("span", { cls: "when", text: run.finished ? new Date(run.finished * 1000).toLocaleString() : "" }),
        h("span", { cls: "what", text: (run.model || "model") + (run.quant ? " " + run.quant : "") + ", " + (run.engine || "engine") + (run.context ? ", " + ctxText(run.context) : "") }),
        h("strong", { text: String(run.total) + " of 1000" }),
        h("button", { type: "button", cls: "btn small ghost", text: "Delete", on: { click: function () { C.api("DELETE", "/api/rig/score/runs/" + run.id).then(function () { C.api("GET", "/api/rig/score/history").then(function (n) { drawOld(box, n); }); }).catch(C.fail); } } })));
    });
    box.appendChild(table);
  }

  function drawCompare(box, c) {
    C.clear(box);
    var sec = h("section", { cls: "panel compare" }, h("h2", { text: "Compare" }));
    c.differences.forEach(function (d) { sec.appendChild(h("p", { cls: "fit-warn", text: d })); });
    var table = h("table", { cls: "cmp-table" });
    function line(label, a, b, strong) { table.appendChild(h("tr", null, h("th", { scope: "row", text: label }), h(strong ? "th" : "td", { text: a }), h(strong ? "th" : "td", { text: b }))); }
    line("", (c.a.rig.model || "A") + " " + (c.a.rig.engine || ""), (c.b.rig.model || "B") + " " + (c.b.rig.engine || ""), true);
    line("Rig Score", num(c.a.rig_score) + (c.a.quick ? " (quick)" : ""), num(c.b.rig_score) + (c.b.quick ? " (quick)" : ""));
    line("Brain", num(c.a.brain, 1), num(c.b.brain, 1));
    line("Speed (your model)", num(c.a.speed), num(c.b.speed));
    line("Reliability", num(c.a.reliability), num(c.b.reliability));
    sec.appendChild(table);
    box.appendChild(sec);
  }

  /* ---------------- entry points ---------------- */
  window.TrigamiRig = {
    init: function (helpers) { C = helpers; },
    render: function (view, root) {
      C.clear(root);
      if (view === "rig") renderRig(root);
      else if (view === "find") renderFind(root);
      else if (view === "score") renderScore(root);
    },
    openModelPicker: openModelPicker,
    openEnginePicker: openEnginePicker,
    stop: function () { clearTimeout(R.poll); clearTimeout(R.fitTimer); R.onRescan = null; }
  };
})();
