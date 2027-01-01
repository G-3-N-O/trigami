/* Trigami local GUI. Vanilla JS, no build step, no network beyond same-origin /api.
   Every piece of model, tool or server text reaches the page through textContent
   (the h() helper below). Markup is only ever built with DOM calls. */
(function () {
  "use strict";

  /* ================= helpers ================= */
  var $ = function (sel, root) { return (root || document).querySelector(sel); };

  /* A0-PURE-BEGIN: the plug-in registries (build 69, package A0). Small scripts loaded before this one push into them:
       Trigami.settingsSections.push({ tab: "general", id: "x", render: function (body, ctx) { ... } })   end of that Settings tab
       Trigami.cardFooter.push(function (node, card, ctx) { ... })                                       under an end-of-run card
       Trigami.composerMenu.push({ id: "x", label: "Do it", onClick: function (ctx) { ... } })          the "+" menu in the composer
       Trigami.statusLine.push(function (state) { return "text or empty"; })                             one slot beside the status
       Trigami.sse.some_event = function (data, id) { ... }                                              an SSE event the page does not know
     Every call is wrapped, so a broken plug-in cannot break the page. Nothing here styles anything. */
  function trigamiRegistry(root) {
    var T = root.Trigami = root.Trigami || {};
    ["settingsSections", "cardFooter", "composerMenu", "statusLine"].forEach(function (k) { if (!Array.isArray(T[k])) T[k] = []; });
    if (!T.sse || typeof T.sse !== "object") T.sse = Object.create(null);
    return T;
  }
  function trigamiCall(list, args) {
    var out = [];
    (list || []).forEach(function (fn) { try { if (typeof fn === "function") out.push(fn.apply(null, args)); } catch (e) { /* a plug-in must not break the page */ } });
    return out;
  }
  function trigamiSections(T, tab) { return (T.settingsSections || []).filter(function (s) { return s && s.tab === tab && typeof s.render === "function"; }); }
  function trigamiMenuItems(T) { return (T.composerMenu || []).filter(function (m) { return m && typeof m.label === "string" && m.label && typeof m.onClick === "function"; }); }
  function trigamiStatusText(T, st) {
    return trigamiCall(T.statusLine, [st]).filter(function (x) { return typeof x === "string" && x; }).map(function (x) { return x.slice(0, 60); }).join(" | ");
  }
  function trigamiSseHandle(T, type, data, id) {
    var fn = T.sse && Object.prototype.hasOwnProperty.call(T.sse, type) ? T.sse[type] : null;  /* an own key only: "constructor" or "__proto__" is never a handler */
    if (typeof fn !== "function") return false;
    try { fn(data, id); } catch (e) { /* ignore */ }
    return true;
  }
  function trigamiSseTypes(T, known) { return Object.keys(T.sse || {}).filter(function (k) { return known.indexOf(k) < 0 && typeof T.sse[k] === "function"; }); }
  /* A0-PURE-END */
  var TRI = trigamiRegistry(window);

  function h(tag, props) {
    var n = document.createElement(tag);
    props = props || {};
    Object.keys(props).forEach(function (k) {
      var v = props[k];
      if (v == null || v === false) return;
      if (k === "cls") n.className = v;
      else if (k === "text") n.textContent = String(v);
      else if (k === "on") Object.keys(v).forEach(function (ev) { n.addEventListener(ev, v[ev]); });
      else if (k === "attrs") Object.keys(v).forEach(function (a) { if (v[a] != null) n.setAttribute(a, String(v[a])); });
      else if (k === "for") n.htmlFor = v;
      else n[k] = v;
    });
    for (var i = 2; i < arguments.length; i++) add(n, arguments[i]);
    return n;
  }
  function add(parent, kid) {
    if (kid == null || kid === false) return;
    if (Array.isArray(kid)) { kid.forEach(function (k) { add(parent, k); }); return; }
    parent.appendChild(typeof kid === "object" ? kid : document.createTextNode(String(kid)));
  }
  function clear(n) { while (n.firstChild) n.removeChild(n.firstChild); return n; }
  function pick(o, keys) {
    if (o == null) return "";
    if (typeof o !== "object") return String(o);
    for (var i = 0; i < keys.length; i++) if (o[keys[i]] != null && o[keys[i]] !== "") return o[keys[i]];
    return "";
  }
  function clip(s, n) { s = String(s == null ? "" : s); return s.length > n ? s.slice(0, n) + "…" : s; }
  function pretty(v) {
    if (v == null) return "";
    if (typeof v === "string") return v;
    try { return JSON.stringify(v, null, 2); } catch (e) { return String(v); }
  }

  /* B46-PURE-BEGIN: pure helpers for pictures, the model picker, the vision panel and the camera bar (build 46).
     tests/js/build46.test.js cuts this block out of the file and runs it with no page, so it may use no DOM and no other helper. */
  var PIC_MAX_SIDE = 1600, PIC_MAX_COUNT = 6, PIC_PASS_BYTES = 6 * 1024 * 1024;
  var CAM_MIN_EVERY = 3, CAM_DEFAULT_EVERY = 10, CAM_MAX_EVERY = 3600;
  function picIsImage(mime) { return /^image\/(png|jpeg|gif|webp)$/i.test(String(mime || "")); }
  /* the size after shrinking so the long side is at most max; never grows a picture */
  function picShrinkSize(w, h, max) {
    max = max || PIC_MAX_SIDE; w = Math.round(Number(w)) || 0; h = Math.round(Number(h)) || 0;
    var long = Math.max(w, h);
    if (!long || long <= max) return { w: w, h: h, changed: false };
    var k = max / long;
    return { w: Math.max(1, Math.round(w * k)), h: Math.max(1, Math.round(h * k)), changed: true };
  }
  /* what to do with a picked file: send as it is, or redraw it smaller. png stays png (screenshots), the rest become jpeg 0.85 (photos). */
  function picPlan(mime, w, h, bytes) {
    mime = String(mime || "").toLowerCase();
    var sz = picShrinkSize(w, h, PIC_MAX_SIDE);
    var asIs = !sz.changed && Number(bytes) <= PIC_PASS_BYTES;
    return { passThrough: asIs, w: sz.w, h: sz.h, resized: sz.changed, type: mime === "image/png" ? "image/png" : "image/jpeg", quality: mime === "image/png" ? undefined : 0.85 };
  }
  /* POST /api/attachments takes plain base64, so the "data:...;base64," front is cut off */
  function picUploadBody(dataUrl, name, source) {
    var m = /^data:[^,]*?(;base64)?,([\s\S]*)$/.exec(String(dataUrl || ""));
    return { data: m ? m[2] : String(dataUrl || ""), name: String(name || "picture").slice(0, 120), source: source || "attach" };
  }
  function picRunBody(task, pics, model) {
    var body = { task: task, stream: true };
    var paths = (pics || []).filter(function (p) { return p && p.path; }).map(function (p) { return p.path; }).slice(0, PIC_MAX_COUNT);
    if (paths.length) body.attachments = paths;
    if (model) body.model = model;
    return body;
  }
  function picUrl(path) { return "/api/project-file?path=" + encodeURIComponent(String(path || "")); }
  /* a saved turn keeps "[picture: path]" notes in its text; show them as thumbnails instead */
  function picNotes(text) {
    var paths = [];
    var clean = String(text == null ? "" : text).replace(/[ \t]*\[picture: ([^\]\r\n]+)\][ \t]*/g, function (_m, p) { paths.push(p.trim()); return "\n"; }).replace(/^\s+|\s+$/g, "");
    return { text: clean, paths: paths };
  }
  function picErrorText(status, message) {
    if (status === 413) return "That picture is too big. Try a smaller one (the limit is 12 MB).";
    if (status === 400) return "Trigami could not use that picture. It works with png, jpeg, gif and webp." + (message && message.length < 140 ? " (" + message + ")" : "");
    return message || "The picture could not be added.";
  }
  function modelSeesTag(sees) { return sees === "yes" ? "can see pictures" : sees === "no" ? "text only" : "not checked for pictures"; }
  /* build 121: what the screens call a model: its display name, else its own name. labels is the state's {name: display name}. */
  function modelTitle(labels, name) {
    return labels && Object.prototype.hasOwnProperty.call(labels, name) ? String(labels[name]) : String(name || "");
  }
  /* one line per model in the picker: its name, whether it sees pictures, and what choosing it would cost */
  function modelOptionText(m, mainName, title) {
    var t = (title || m.name) + (m.name === mainName ? " (main)" : "");
    t += " - " + modelSeesTag(m.sees);
    var lab = m.label || (m.state === "ready" ? "ready" : "");
    if (lab) t += " - " + lab;
    if (m.pinned_chat) t += " - pinned to this chat";
    else if (m.pinned_project) t += " - pinned to this project";
    return t;
  }
  /* build 121: the picker's text stays short; its tooltip says which computer a paired model runs on */
  function modelWhere(m) { return m && m.remote ? "Runs on " + (m.computer || "another computer") : ""; }
  function modelPinText(pin, labels) {
    pin = pin || {};
    if (pin.chat) return "Pinned to this chat: " + modelTitle(labels, pin.chat);
    if (pin.project) return "Pinned to this project: " + modelTitle(labels, pin.project);
    return "Not pinned. Pin a model to keep using it in this chat or project.";
  }
  function needsVisionView(nv) {
    nv = nv || {}; var rec = nv.recommended || {};
    return { message: String(nv.message || "The model you are using cannot look at pictures."), name: String(rec.name || ""), why: String(rec.why || ""), how: String(rec.how || ""), size: rec.size_gb ? String(rec.size_gb) + " GB" : "" };
  }
  function camEvery(n) {
    if (n == null || String(n).trim() === "") return CAM_DEFAULT_EVERY;
    n = Math.round(Number(n));
    if (!isFinite(n)) return CAM_DEFAULT_EVERY;
    return Math.min(CAM_MAX_EVERY, Math.max(CAM_MIN_EVERY, n));
  }
  /* the red bar that shows on every screen while the camera is on */
  function camBarView(cam) {
    if (!cam || !cam.on) return { visible: false, text: "" };
    var src = cam.source === "phone" ? " (phone)" : cam.source === "webcam" ? " (webcam)" : "";
    return { visible: true, text: "Camera on" + src + ". Nothing is saved unless you press Save this picture." };
  }
  function camErrorText(err, ctx) {
    ctx = ctx || {}; var n = err && err.name ? String(err.name) : "";
    if (ctx.hasApi === false || ctx.secure === false || n === "SecurityError") return "The browser will not use the camera on this page because the page is not secure. Open Trigami at http://localhost on this computer, or use the Phone camera.";
    if (n === "NotAllowedError" || n === "PermissionDeniedError") return "The camera is blocked. Allow the camera for this page in your browser (the camera icon in the address bar), then try again.";
    if (n === "NotFoundError" || n === "DevicesNotFoundError" || n === "OverconstrainedError") return "No camera was found on this computer.";
    if (n === "NotReadableError" || n === "TrackStartError") return "The camera is busy. Close any other program that is using it, then try again.";
    return "The camera could not start" + (err && err.message ? " (" + String(err.message).slice(0, 120) + ")" : "") + ".";
  }
  function camFrameBody(dataUrl, question, mode) {
    var b = picUploadBody(dataUrl, "", "camera");
    var body = { data: b.data, mode: mode === "live" ? "live" : "snapshot" };
    if (question && String(question).trim()) body.question = String(question).trim().slice(0, 500);
    return body;
  }
  function lookLine(d) {
    d = d || {};
    var s = Number(d.seconds);
    return "Looked at the picture with " + (d.model || "the vision model") + (d.seconds != null && isFinite(s) ? " (" + (s < 10 ? Math.round(s * 10) / 10 : Math.round(s)) + " s)" : "") + ".";
  }
  /* what Save sends for the vision panel; the graphics card needs the person's yes (gpuOk) */
  function visionSettings(f, gpuOk) {
    var linger = Math.round(Number(f.linger_s)); if (!isFinite(linger)) linger = 120;
    var dev = f.device === "gpu" && gpuOk ? "gpu" : "cpu";
    return { mode: ["off", "on_demand", "always"].indexOf(f.mode) >= 0 ? f.mode : "on_demand", model: f.model || "", strategy: ["auto", "side_by_side", "swap"].indexOf(f.strategy) >= 0 ? f.strategy : "auto",
      linger_s: Math.min(3600, Math.max(0, linger)), device: dev, gpu_ok: dev === "gpu" };
  }
  /* the new fields of a model entry; anything left on Detect or Automatic is simply not sent */
  function modelExtras(f) {
    var o = {};
    if (f.vision === "yes") o.vision = true; else if (f.vision === "no") o.vision = false;
    if (f.device === "cpu" || f.device === "gpu") o.device = f.device;
    if (f.pinned) o.pinned = true;
    var g = Number(f.memory_gb); if (String(f.memory_gb == null ? "" : f.memory_gb).trim() !== "" && isFinite(g) && g > 0) o.memory_gb = g;
    var l = Number(f.load_seconds); if (String(f.load_seconds == null ? "" : f.load_seconds).trim() !== "" && isFinite(l) && l >= 0) o.load_seconds = l;
    return o;
  }
  function visionChoice(v) { return v === true || v === "yes" ? "yes" : v === false || v === "no" ? "no" : "auto"; }
  /* build 121: the reasoning level of one model {level, label, own, text}; null when the model has no such option */
  function reasoningOf(st, name) {
    var all = (st && st.model_reasoning) || {};
    return Object.prototype.hasOwnProperty.call(all, name) ? all[name] : null;
  }
  /* build 121: "Check finished work" is one choice over two saved values (finish_check of the help settings, fresh_eyes of the advanced ones) */
  function endCheckOf(help, more) { return (help || {}).finish_check === false ? "off" : (more || {}).fresh_eyes === false ? "standard" : "fresh"; }   /* nothing saved: Fresh eyes */
  function endCheckValues(choice) { return { finish_check: choice !== "off", fresh_eyes: choice === "fresh" }; }
  /* B46-PURE-END */

  /* A9-PURE-BEGIN (build 69, package A9): the pure parts of the scope-A screens, tested with no page (tests/js/build69_a9.test.js) */
  /* The chip at the bottom left names the model the NEXT run will use (a pick for this chat, a project pin, else the main model). */
  function nextModelView(st, health) {
    st = st || {};
    var nx = st.next_model && typeof st.next_model === "object" ? st.next_model : null;
    var name = String((nx && nx.name) || st.model || ""), title = String(st.model_labels && Object.prototype.hasOwnProperty.call(st.model_labels, name) && st.model_labels[name] || name);
    var src = String((nx && nx.source) || "");
    var fb = !!(nx && nx.fallback_only);
    var why = { chat: "picked for this chat", project: "picked for this project", main: "your main model" }[src] || "";
    var words = name ? "Next run: " + title + (why ? " (" + why + ")" : "") + (fb ? ". This is a backup model, not your main one" : "") : "No model chosen";
    var reach = !name ? "no model chosen" : health && health[name] === true ? "reachable" : health && health[name] === false ? "could not be reached" : "not tested yet";
    return { name: name, title: title, source: src, fallbackOnly: fb, words: words, reach: reach };
  }
  /* Making a model the main one: ask; when the answer is "needs_confirm", show its message and send again with confirm:true only on Yes. */
  function chooseModelFlow(post, confirm, name, title) {
    return post({ name: name }).then(function (r) {
      if (!(r && r.needs_confirm)) return { ok: true, name: name };
      return confirm({ title: "Make " + (title || name) + " your main model?", message: String(r.message || "This model is not an ordinary one. Tasks would use it from now on."),
        confirmLabel: "Yes, use it", cancelLabel: "No, keep my main model", danger: true }).then(function (yes) {
        if (!yes) return { canceled: true, name: name };
        return post({ name: name, confirm: true }).then(function (r2) {
          if (r2 && r2.needs_confirm) throw new Error("Trigami would not change the main model. Try again.");
          return { ok: true, name: name };
        });
      });
    });
  }
  /* The first model the setup checklist's test may check: never one that only exists as a fallback. */
  function testableModel(models) {
    var list = Array.isArray(models) ? models : [];
    for (var i = 0; i < list.length; i++) if (list[i] && list[i].name && !list[i].fallback_only) return list[i];
    return null;
  }
  /* What Cancel shows, from GET /api/cancel/status: idle hides it, stopping turns it into "Force stop". */
  function cancelView(s) {
    s = s && typeof s === "object" ? s : {};
    if (!s.running) return { hidden: true, label: "Cancel run", force: false, idle: true };
    if (s.stopping || s.can_force) return { hidden: false, label: "Force stop", force: true, idle: false };
    return { hidden: false, label: "Cancel run", force: false, idle: false };
  }
  /* A failed model test or a failed hand-off can carry a button ("Set up Claude") that opens the Fallback model section. */
  function setupButton(r) {
    if (!r || typeof r !== "object" || !r.action) return null;
    var label = String(r.action_label || (r.action === "setup_claude" ? "Set up Claude" : ""));
    if (!label) return null;
    return { label: label, section: String(r.section || "models.fallback") };
  }
  /* The used-and-learned line of a run card ("Used 3 lessons and 1 skill. ... 2 skills wait for your OK."): an Approve button goes beside a waiting count. */
  function wisdomLineView(text) {
    var t = typeof text === "string" ? text.trim() : "";
    if (!t) return null;
    return { text: t.slice(0, 300), waiting: /\bwaits? for your OK\b/i.test(t) };
  }
  /* The "Braveheart is on from your last session" notice: closed until Braveheart is next switched on. The server keeps no
     switched-on time, so the page keeps one flag; it is dropped whenever the page sees Braveheart off, or the person turns it on here. */
  var BH_NOTICE_START = "Braveheart is on from your last session";
  function isBraveheartNotice(line) { return typeof line === "string" && line.indexOf(BH_NOTICE_START) === 0; }
  var BH_NOTICE_KEY = "trigami.braveheart-notice-closed";
  function noticeFlag(storage) {   /* storage: localStorage or a stand-in; every call is safe when it is missing or throws */
    function call(fn) { try { return fn(); } catch (e) { return false; } }
    return {
      closed: function () { return call(function () { return storage.getItem(BH_NOTICE_KEY) === "1"; }); },
      close: function () { call(function () { storage.setItem(BH_NOTICE_KEY, "1"); }); },
      clear: function () { call(function () { storage.removeItem(BH_NOTICE_KEY); }); }
    };
  }
  /* The lines to draw. No restored-notice line means Braveheart is off (the server drops it when it goes off), so the flag is dropped:
     the notice shows again the next time Braveheart is on from a restart. */
  function integrityView(lines, flag) {
    lines = Array.isArray(lines) ? lines.filter(Boolean) : [];
    var has = lines.some(isBraveheartNotice);
    if (!has) { flag.clear(); return { lines: lines, hasNotice: false }; }
    return { lines: flag.closed() ? lines.filter(function (l) { return !isBraveheartNotice(l); }) : lines, hasNotice: true };
  }
  /* The line under a Safety control that Braveheart pauses. */
  var PAUSED_WHY = "Paused while Braveheart is on. Turn Braveheart off to change this.";
  /* build 69 (A9b): a pin or a one-run model that is fallback-only is refused with a plain message until the person confirms on this
     computer's own screen. costlyRefusal spots that refusal; withCostlyConfirm asks once and sends again with confirm:true on Yes.
     A refusal after the second send (another device) is not caught: the caller shows its message. */
  function costlyRefusal(e) { return !!(e && e.status === 400 && /sign-in or backup model/.test(String(e.message || ""))); }
  function withCostlyConfirm(call, confirm, name) {
    return call(false).catch(function (e) {
      if (!costlyRefusal(e)) throw e;
      return confirm({ title: "Use " + name + "?", message: String(e.message), confirmLabel: "Yes, use it", cancelLabel: "No", danger: true }).then(function (yes) {
        if (!yes) return { canceled: true };
        return call(true);
      });
    });
  }
  /* What Wisdom did in one run, from GET /api/wisdom?run=<id>: one plain sentence per stage; empty when it did nothing. */
  function wisdomRunView(r) {
    var used = r && Array.isArray(r.used) ? r.used : [];
    if (!used.length) return { empty: true, lines: [], rows: [] };
    var order = [["preload", "Before the task"], ["before_command", "Before a command"], ["failure", "At a failure"], ["no_progress", "When stuck"]];
    function n(c, one, many) { return c + " " + (c === 1 ? one : many); }
    var lines = [];
    order.forEach(function (o) {
      var rows = used.filter(function (u) { return u.stage === o[0]; });
      if (!rows.length) return;
      var sk = rows.filter(function (u) { return u.kind === "skill"; }).length, le = rows.length - sk;
      var verb = o[0] === "preload" ? " loaded" : " shown", parts = [];
      if (le) parts.push(n(le, "lesson", "lessons") + verb);
      if (sk) parts.push(n(sk, "skill", "skills") + verb);
      var ok = rows.filter(function (u) { return u.next_ok === true; }).length, bad = rows.filter(function (u) { return u.next_ok === false; }).length;
      var tail = o[0] === "preload" ? "" : ok && !bad ? ", the next step worked" : bad && !ok ? ", the next step did not work" : ok && bad ? ", the next step worked " + n(ok, "time", "times") + " and did not " + n(bad, "time", "times") : "";
      lines.push(o[1] + ": " + parts.join(" and ") + tail + ".");
    });
    return { empty: false, lines: lines, rows: used.map(function (u) { return (u.kind === "skill" ? "Skill: " : "Lesson: ") + String(u.name || "") + (u.why ? " (" + u.why + ")" : ""); }) };
  }
  /* A9-PURE-END */
  /* C1-PURE-BEGIN (build 69, package C1): the pure parts of the clean shell, tested with no page (tests/js/build69_c1.test.js).
     Uses only its own arguments. */
  var LAYOUT_KEY = "trigami.layout";
  function layoutName(v) { return v === "classic" ? "classic" : "clean"; }   /* Clean is the default; anything unknown is Clean */
  function layoutStore(storage) {   /* storage: localStorage or a stand-in; every call is safe when it is missing or throws */
    function call(fn, bad) { try { return fn(); } catch (e) { return bad; } }
    return {
      get: function () { return layoutName(call(function () { return storage.getItem(LAYOUT_KEY); }, null)); },
      set: function (v) { return call(function () { storage.setItem(LAYOUT_KEY, layoutName(v)); return true; }, false); }
    };
  }
  /* "Cancel run" reads "Stop" in the clean layout; "Force stop" and everything else stay as they are. */
  function stopLabel(label, layout) { return layout === "clean" && label === "Cancel run" ? "Stop" : label; }
  /* The status line under the message box: the model the next run will use and any plug-in words. The speed and the context bar are drawn by the meters. */
  function statusLineView(name, extra) {
    var n = typeof name === "string" ? name.trim() : "";
    var more = (Array.isArray(extra) ? extra : [extra]).filter(function (x) { return typeof x === "string" && x.trim(); }).map(function (x) { return x.trim().slice(0, 60); });
    return { model: n ? "Next: " + n : "Next: no model yet", extra: more.join(" | "), hasExtra: more.length > 0 };
  }
  /* The run id a history card carries: the turn's own `run`, else its `run_id`, else the card's. Only plain ids count. */
  function runIdOf(t) {
    var c = t && t.card && typeof t.card === "object" ? t.card : {};
    var list = [t && t.run, t && t.run_id, c.run, c.run_id];
    for (var i = 0; i < list.length; i++) if (typeof list[i] === "string" && /^[A-Za-z0-9_-]{1,64}$/.test(list[i])) return list[i];
    return "";
  }
  /* The header menu: which entries show. Phones get the buttons that left the header row. */
  function headerMenuItems(phone, have) {
    have = have || {};
    var all = [["eyes", "Eyes", false], ["settings", "Settings", true], ["help", "Help", true], ["search", "Search", true], ["project", "Project page", true], ["chats", "Chats", true], ["newchat", "New chat", true], ["newproject", "New project", true], ["live", "Steps and details", true]];
    return all.filter(function (it) { return (phone || !it[2]) && have[it[0]] !== false; }).map(function (it) { return { id: it[0], label: it[1] }; });
  }
  /* C1-PURE-END */
  /* C2-PURE-BEGIN (build 69, package C2): the pure parts of the steps and panels, tested with no page (tests/js/build69_c2.test.js).
     Uses only its own arguments. */
  var PANEL_KEY = "trigami.panels";
  /* the headings of the side panel, in order: [id, heading, open the first time] */
  var PANEL_SECTIONS = [["plan", "Plan", true], ["steps", "Steps", true], ["speed", "Speed and context", true], ["next", "Next run", false], ["tools", "Tools", false], ["tuning", "Tuning", false]];
  function panelSections() { return PANEL_SECTIONS.map(function (s) { return { id: s[0], title: s[1], open: s[2] }; }); }
  /* Which panels are open and which headings are folded, kept in this browser only (a phone and a PC can differ). Every call is safe when storage is missing or throws. */
  function panelStore(storage) {
    function read() {
      try {
        var v = JSON.parse(storage.getItem(PANEL_KEY) || "{}");
        return { open: v && typeof v.open === "object" && v.open ? v.open : {}, sec: v && typeof v.sec === "object" && v.sec ? v.sec : {} };
      } catch (e) { return { open: {}, sec: {} }; }
    }
    function write(v) { try { storage.setItem(PANEL_KEY, JSON.stringify(v)); return true; } catch (e) { return false; } }
    return {
      isOpen: function (id) { return read().open[id] === true; },   /* closed unless the person opened it */
      setOpen: function (id, on) { var v = read(); v.open[id] = !!on; return write(v); },
      secOpen: function (id) {
        var v = read().sec[id];
        if (typeof v === "boolean") return v;
        var d = PANEL_SECTIONS.filter(function (s) { return s[0] === id; })[0];
        return d ? d[2] : false;
      },
      setSec: function (id, on) { var v = read(); v.sec[id] = !!on; return write(v); }
    };
  }
  /* One heading and its body, open or folded. btn and body need only setAttribute and hidden. */
  function setSectionState(btn, body, open) {
    open = !!open;
    btn.setAttribute("aria-expanded", open ? "true" : "false");
    body.hidden = !open;
    return open;
  }
  /* The one line of a group of steps in the conversation: "Ran 2 commands, 1 failed". steps: [{ name, cls }] where cls is "ok", "bad" or "run". */
  function stepsLabel(steps) {
    steps = Array.isArray(steps) ? steps : [];
    var n = steps.length;
    if (!n) return "No steps yet";
    var bad = steps.filter(function (s) { return s && s.cls === "bad"; }).length;
    var run = steps.filter(function (s) { return s && s.cls === "run"; }).length;
    var cmds = steps.every(function (s) { return s && /^(shell|run|run_command|powershell|bash)$/.test(String(s.name)); });
    var text = (run ? "Running " : "Ran ") + n + " " + (cmds ? "command" : "step") + (n === 1 ? "" : "s");
    if (bad) text += ", " + bad + " failed";
    return text;
  }
  /* A group of steps that fills while a run goes on; collapsed until the person opens it. */
  function stepGroup() {
    var steps = [], open = false;
    return {
      add: function (name, cls) { steps.push({ name: name, cls: cls || "run" }); return steps.length - 1; },
      set: function (i, cls) { if (steps[i]) steps[i].cls = cls; },
      label: function () { return stepsLabel(steps); },
      size: function () { return steps.length; },
      failed: function () { return steps.some(function (s) { return s.cls === "bad"; }); },
      toggle: function () { open = !open; return open; },
      isOpen: function () { return open; }
    };
  }
  /* The plain line on the run card for the instruction files that were read (card fact project_notes). "" when none. */
  function projectNotesLine(card) {
    var names = card && Array.isArray(card.project_notes) ? card.project_notes.filter(function (x) { return typeof x === "string" && x.trim(); }).map(function (x) { return x.trim().slice(0, 60); }) : [];
    if (!names.length) return "";
    if (names.length === 1) return "Read your project notes: " + names[0] + ".";
    if (names.length <= 3) return "Read your project notes: " + names.slice(0, -1).join(", ") + " and " + names[names.length - 1] + ".";
    return "Read your project notes: " + names.slice(0, 3).join(", ") + " and " + (names.length - 3) + " more.";
  }
  /* The "Add a local server" steps, numbered, for one server from /api/fallback (local_servers). */
  function localServerSteps(s) {
    var lab = s && typeof s.label === "string" ? s.label : "the server";
    var note = s && typeof s.note === "string" ? s.note : "";
    var url = s && s.entry && typeof s.entry.base_url === "string" ? s.entry.base_url : "";
    return ["1. " + (note || "Start " + lab + " on this computer."), "2. Press the button below. The address" + (url ? " " + url : "") + " is filled in for you.", "3. Check the model name, then press Save model."];
  }
  /* C2-PURE-END */
  /* B84-PURE-BEGIN (build 84, item 225): Braveheart restriction lines, the card countdown and the resolved line. Tested with no page
     (tests/js/bhlines.test.js). The renderer gets the element builder `h` and its callbacks as arguments, so it uses no page globals. */
  var BH_LINES_WARNING = "Trigami can then change its own settings, spending limits and activity record, and run commands that wipe a drive.";
  var BH_OFF_NOTE = "Braveheart is off: Trigami asks as usual.";
  var BH_OPEN_KEY = "trigami.bh-groups-open";
  function bhCount(items) {
    var total = 0, on = 0;
    (items || []).forEach(function (it) { total++; if (it && it.on) on++; });
    var text = !total ? "" : on === total ? "All restricted" : on === 0 ? "All allowed" : on + " of " + total + " restricted";
    return { total: total, restricted: on, text: text };
  }
  /* a group starts open when one of its protect lines is off; a remembered choice (true or false) wins */
  function bhGroupOpen(items, remembered) {
    if (remembered === true || remembered === false) return remembered;
    return (items || []).some(function (it) { return it && it.kind === "protect" && !it.on; });
  }
  function bhOpenStore(storage) {
    return {
      all: function () {
        try { var o = JSON.parse(storage.getItem(BH_OPEN_KEY)); return o && typeof o === "object" && !Array.isArray(o) ? o : {}; } catch (e) { return {}; }
      },
      set: function (id, open) {
        try { var o = this.all(); o[id] = !!open; storage.setItem(BH_OPEN_KEY, JSON.stringify(o)); return true; } catch (e) { return false; }
      }
    };
  }
  function bhCountdownText(left, bhWait, fmt) {
    if (bhWait) return left > 0 ? "Approved in " + fmt(left) + " if nobody answers (Braveheart)" : "Nobody answered: approved (Braveheart)";
    return left > 0 ? "No answer in " + fmt(left) + " means deny" : "Timed out, denying";
  }
  function bhResolvedText(approved, by) {
    var word = approved ? "Allowed" : "Denied";
    if (by === "braveheart-wait") return word + " (Braveheart, nobody answered)";
    if (by === "braveheart") return word + " (Braveheart)";
    return word + (by === "timeout" ? " (no answer in time)" : by === "user" ? "" : " (" + by + ")");
  }
  function bhProtectionsText(labels, braveOn) {
    labels = (labels || []).filter(Boolean);
    return braveOn && labels.length ? "PROTECTIONS OFF: " + labels.join("; ") : "";
  }
  function bhWaitNumber(v, min, max) {
    var n = Math.round(Number(v));
    if (!isFinite(n)) n = 60;
    return Math.max(min, Math.min(max, n));
  }
  /* The list. o: { braveOn, store, warn(kind) -> Promise<bool>, save(patch) -> Promise<data>, allowAll() -> Promise<data>, defaults() -> Promise<data>,
     fail(err), after(data) }. Returns the root element; every change redraws it in place and puts the focus back on the same control. */
  function bhLinesRender(h, data, o) {
    var root = h("div", { cls: "bh-lines", attrs: { "data-bh-lines": "1" } });
    var cur = data;
    function clearRoot() { while (root.firstChild) root.removeChild(root.firstChild); }
    function run(promise, focusId, revert) {
      return promise.then(function (d) { if (d && d.items) cur = d; draw(focusId); if (o.after) o.after(d); }).catch(function (e) { if (revert) revert(); if (o.fail) o.fail(e); });
    }
    function change(patch, turnsProtectOff, focusId, revert, groupId) {
      var go = function () {
        if (turnsProtectOff && groupId && o.store) o.store.set(groupId, true);
        if (turnsProtectOff) patch = Object.assign({}, patch, { confirm: true });  /* the server wants confirm: true to turn a protection off */
        return run(o.save(patch), focusId, revert);
      };
      if (!turnsProtectOff) return go();
      return o.warn("protect").then(function (ok) { if (ok) return go(); if (revert) revert(); });
    }
    function draw(focusId) {
      clearRoot();
      var items = cur.items || [], ids = {}, off = !o.braveOn;
      root.className = "bh-lines" + (off ? " bh-lines-off" : "");
      if (off) root.appendChild(h("p", { cls: "hint bh-off-note", text: BH_OFF_NOTE }));
      var top = h("div", { cls: "bh-lines-top" });
      var aa = h("button", { type: "button", cls: "btn small deny", id: "bh-allow-all", text: "Allow all", disabled: off, on: { click: function () {
        o.warn("all").then(function (ok) { if (ok) run(o.allowAll(), "bh-allow-all"); });
      } } });
      var rd = h("button", { type: "button", cls: "btn small", id: "bh-defaults", text: "Restore the defaults", disabled: off, on: { click: function () { run(o.defaults(), "bh-defaults"); } } });
      ids["bh-allow-all"] = aa; ids["bh-defaults"] = rd;
      top.appendChild(aa); top.appendChild(rd);
      root.appendChild(top);
      root.appendChild(h("p", { cls: "hint", text: "On means restricted: Trigami asks, or blocks. Off means allowed. Allow all turns every line off, the protections too." }));
      var mem = o.store ? o.store.all() : {};
      (cur.groups || []).forEach(function (g) {
        var gi = items.filter(function (it) { return it.group === g.id; });
        if (!gi.length) return;
        var cnt = bhCount(gi), open = bhGroupOpen(gi, mem[g.id]);
        var bodyId = "bh-grp-body-" + g.id, tid = "bh-grp-btn-" + g.id, sid = "bh-grp-sw-" + g.id;
        var wrap = h("section", { cls: "bh-group", attrs: { "data-group": g.id } });
        var toggle = h("button", { type: "button", cls: "bh-group-toggle", id: tid, attrs: { "aria-expanded": open ? "true" : "false", "aria-controls": bodyId } },
          h("span", { cls: "bh-group-text" }, h("span", { cls: "bh-group-name", text: g.title }), h("span", { cls: "bh-group-count", text: cnt.text })));
        var sw = h("input", { type: "checkbox", id: sid, disabled: off, attrs: { "aria-label": "Restrict everything in " + g.title } });
        sw.checked = cnt.restricted === cnt.total; sw.indeterminate = cnt.restricted > 0 && cnt.restricted < cnt.total;
        var hasProtect = gi.some(function (it) { return it.kind === "protect"; });
        sw.addEventListener("change", function () {
          var want = sw.checked, patch = {};
          gi.forEach(function (it) { patch[it.key] = want; });
          sw.disabled = true;
          change({ lines: patch }, hasProtect && !want, sid, function () { draw(sid); }, g.id);
        });
        ids[tid] = toggle; ids[sid] = sw;
        wrap.appendChild(h("div", { cls: "bh-group-head" }, toggle, h("span", { cls: "bh-group-sw" }, sw)));
        var body = h("div", { cls: "bh-group-body", id: bodyId, hidden: !open });
        toggle.addEventListener("click", function () {
          var now = toggle.getAttribute("aria-expanded") !== "true";
          toggle.setAttribute("aria-expanded", now ? "true" : "false"); body.hidden = !now;
          if (o.store) o.store.set(g.id, now);
        });
        gi.forEach(function (it) {
          var lid = "bh-line-" + it.key, hid = lid + "-help";
          var cb = h("input", { type: "checkbox", id: lid, disabled: off, attrs: { "aria-describedby": hid, "data-line": it.key } });
          cb.checked = !!it.on;
          cb.addEventListener("change", function () {
            var want = cb.checked, patch = {}; patch[it.key] = want;
            cb.disabled = true;
            change({ lines: patch }, it.kind === "protect" && !want, lid, function () { draw(lid); }, g.id);
          });
          ids[lid] = cb;
          body.appendChild(h("div", { cls: "bh-line", attrs: { "data-kind": it.kind } },
            h("label", { cls: "bh-line-label", for: lid }, cb, h("span", { cls: "bh-line-title", text: it.label })),
            h("p", { cls: "hint bh-line-help", id: hid, text: it.help })));
        });
        wrap.appendChild(body);
        root.appendChild(wrap);
      });
      var un = cur.unanswered === "refuse" ? "refuse" : "approve", wmin = cur.wait_min || 10, wmax = cur.wait_max || 600;
      var fs = h("fieldset", { cls: "bh-wait" }, h("legend", { text: "If nobody answers a card" }));
      var grp = h("div", { cls: "seg-radio", attrs: { role: "radiogroup", "aria-label": "If nobody answers a card" } });
      var secs = h("input", { type: "number", id: "bh-wait-s", cls: "bh-wait-input", disabled: off || un !== "approve", attrs: { min: String(wmin), max: String(wmax), step: "1", "aria-label": "Seconds to wait before approving" } });
      secs.value = String(cur.wait_s || 60);
      [["approve", "Approve after the wait"], ["refuse", "Refuse after " + (function (s) { s = Number(s) || 600; return s % 60 === 0 ? (s / 60) + " min" : s + " s"; })(cur.timeout_s)]].forEach(function (p) {
        var rb = h("input", { type: "radio", id: "bh-un-" + p[0], disabled: off, attrs: { name: "bh-unanswered", value: p[0] } });
        rb.checked = un === p[0];
        rb.addEventListener("change", function () { if (rb.checked) run(o.save({ unanswered: p[0] }), "bh-un-" + p[0], function () { draw("bh-un-" + p[0]); }); });
        ids["bh-un-" + p[0]] = rb;
        grp.appendChild(h("label", { cls: "seg-radio-opt", for: "bh-un-" + p[0] }, rb, h("span", { text: p[1] })));
      });
      secs.addEventListener("change", function () {
        var n = bhWaitNumber(secs.value, wmin, wmax); secs.value = String(n);
        run(o.save({ wait_s: n }), "bh-wait-s", function () { draw("bh-wait-s"); });
      });
      ids["bh-wait-s"] = secs;
      fs.appendChild(grp);
      fs.appendChild(h("div", { cls: "bh-wait-row" }, h("label", { cls: "bh-wait-lab", for: "bh-wait-s", text: "Approve after" }), secs, h("span", { text: "seconds (" + wmin + " to " + wmax + ")" })));
      fs.appendChild(h("p", { cls: "hint", text: "A saved-login card is never approved by the wait: no answer means no." }));
      root.appendChild(fs);
      if (focusId && ids[focusId] && ids[focusId].focus) { try { ids[focusId].focus(); } catch (e) { /* ignore */ } }
    }
    draw();
    return root;
  }
  /* B84-PURE-END */

  /* CONN-PURE-BEGIN (build 73, item 133): notices a server that stopped answering. Pure: uses only its own arguments (tests/js/conn.test.js). */
  function connMessage(name) { return "Trigami on " + (String(name || "").trim() || "this computer") + " is not answering. Trying again..."; }
  function connDelay(attempt) { return Math.min(10000, 1000 * Math.pow(2, Math.max(0, attempt))); }   /* 1, 2, 4, 8, then 10 s */
  /* api() marks a fetch that got no answer at all; an HTTP error such as 401 or 500 means the server is there. */
  function isNetworkError(err) { return !!err && err.network === true; }
  /* opts: probe() -> Promise (rejects when the server is silent); onLost(); onBack(); later(fn, ms) -> handle; cancel(handle). */
  function createConn(opts) {
    var lost = false, attempt = 0, timer = null;
    function schedule() { timer = opts.later(tryAgain, connDelay(attempt)); attempt += 1; }
    function tryAgain() {
      timer = null;
      var p; try { p = opts.probe(); } catch (e) { p = Promise.reject(e); }
      Promise.resolve(p).then(function () { ok(); }, function () { if (lost) schedule(); });
    }
    function fail() {
      if (lost) return false;
      lost = true; attempt = 0;
      try { opts.onLost(); } catch (e) { /* the notice is a convenience */ }
      schedule();
      return true;
    }
    function ok() {
      if (!lost) return false;
      lost = false; attempt = 0;
      if (timer !== null) { opts.cancel(timer); timer = null; }
      try { opts.onBack(); } catch (e) { /* ignore */ }
      return true;
    }
    return { fail: fail, ok: ok, isLost: function () { return lost; } };
  }
  /* CONN-PURE-END */

  var tokenMeta = $('meta[name="sh-token"]');
  var TOKEN = tokenMeta ? tokenMeta.getAttribute("content") : "";

  function api(method, path, body) {
    var opts = { method: method, headers: { "Accept": "application/json, text/plain" }, credentials: "same-origin" };
    if (method !== "GET") {
      opts.headers["X-Trigami-Token"] = TOKEN;
      if (body !== undefined) { opts.headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(body); }
    }
    return fetch(path, opts).then(function (res) {
      CONN.ok();   /* build 73 (133): any answer, even an error status, means the server is there */
      var ct = res.headers.get("content-type") || "";
      var p = ct.indexOf("json") >= 0 ? res.json() : res.text();
      return p.then(function (data) {
        if (!res.ok) {
          var msg = data && data.error ? data.error : "Request failed (" + res.status + ")";
          var err = new Error(msg); err.status = res.status; err.data = data; throw err;
        }
        return data;
      });
    }, function (err) {
      var e = err instanceof Error ? err : new Error("No answer");
      e.network = true; CONN.fail(); throw e;
    });
  }
  /* build 73 (133): the page tells the person when the server stops answering, keeps what they typed, and tries again */
  var CONN = createConn({
    probe: function () { return fetch("/api/state", { credentials: "same-origin", cache: "no-store" }); },
    later: function (fn, ms) { return setTimeout(fn, ms); }, cancel: function (t) { clearTimeout(t); },
    onLost: function () { connBanner(true); setRunState(S.runState || "idle"); updateStatus(); },
    onBack: function () { connBanner(false); setRunState(S.runState || "idle"); updateStatus(); toast("Trigami is answering again"); try { refreshState(); } catch (e) { /* ignore */ } }
  });
  function knownName() {   /* the computer name the page already learned (Settings), kept in this browser; "" falls back to "this computer" */
    var n = typeof S !== "undefined" && S && S.computerName ? S.computerName : "";
    if (!n) { try { n = localStorage.getItem("trigami.computerName") || ""; } catch (e) { n = ""; } }
    return n;
  }
  function connBanner(on) {
    var box = document.getElementById("conn-banner");
    if (!on) { if (box && box.parentNode) box.parentNode.removeChild(box); return; }
    if (!box) {
      box = document.createElement("div"); box.id = "conn-banner"; box.className = "banner"; box.setAttribute("role", "alert");
      var ref = document.getElementById("banner");
      if (ref && ref.parentNode) ref.parentNode.insertBefore(box, ref); else document.body.insertBefore(box, document.body.firstChild);
    }
    box.textContent = connMessage(knownName());
  }

  var toastTimer = null;
  function toast(text, bad) {
    var box = $("#toast");
    var n = h("div", { text: text, cls: bad ? "bad" : "" });
    box.appendChild(n);
    setTimeout(function () { if (n.parentNode) n.parentNode.removeChild(n); }, bad ? 6000 : 3200);
    clearTimeout(toastTimer);
  }
  function fail(e) { if (isNetworkError(e) && CONN.isLost()) return; /* the banner already says so */ toast(e && e.message ? e.message : "Something went wrong", true); }
  /* a toast you can click (build 44: "a run ended" notices open their chat); text only */
  function toastLink(text, onClick) {
    var box = $("#toast");
    var n = h("div", { text: text, cls: "clickable", attrs: { role: "button", tabindex: "0" } });
    var go = function () { if (n.parentNode) n.parentNode.removeChild(n); onClick(); };
    n.addEventListener("click", go);
    n.addEventListener("keydown", function (e) { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); go(); } });
    box.appendChild(n);
    setTimeout(function () { if (n.parentNode) n.parentNode.removeChild(n); }, 9000);
    return n;
  }
  /* build 67: the "needs your OK" toasts that are still on screen; they go away when the question is answered (from any device) or the run ends */
  var APPROVAL_TOASTS = [];
  function trimApprovalToasts(keep) {
    APPROVAL_TOASTS = APPROVAL_TOASTS.filter(function (n) { return n.parentNode; });
    while (APPROVAL_TOASTS.length > keep) { var n = APPROVAL_TOASTS.shift(); if (n.parentNode) n.parentNode.removeChild(n); }
  }

  function fmtClock(sec) {
    sec = Math.max(0, Math.round(sec));
    return Math.floor(sec / 60) + ":" + String(sec % 60).padStart(2, "0");
  }

  /* ================= plain-words help for settings ================= */
  var TIPS = {
    "profile": "Safe asks before anything risky. Trusted machine skips the questions for every tool and allows the whole machine except a few protected places. Use it only on a computer you are happy to risk.",
    "shell": "Allowlist runs only a short list of harmless commands and asks about the rest. Ask checks every command with you. Allow all runs any command without asking.",
    "web": "Public lets it read public web pages by itself. Ask checks every fetch with you. Allow all also reaches addresses that cannot be looked up.",
    "web_methods": "Sending data to a website (POST and similar). Deny keeps it read-only. Ask checks each one with you. Allow lets it send without asking.",
    "local_network": "Fetching from this computer or other devices on your home or office network. Ask checks each fetch. Allow lets it reach them without asking.",
    "ask_on_folder_change": "Extra caution for the whole-machine and Braveheart modes: commands that cd into another folder and might write files will ask first. Off by default.",
    "auto_allow": "When on, this tool's questions are answered yes automatically. A red banner stays on screen while any automatic yes is active.",
    "braveheart": "Turns off every rule: every question, the path limits and the OS sandbox. Commands run exactly as you. Turn it off to get your own settings back. It resets when you close the app.",
    "sandbox": "On: the operating system itself blocks shell commands from writing outside your project folder and from reading your secrets (SSH keys, browser profiles, .env files). Off: commands run as you, with full access.",
    "sandbox_network": "On: commands run by the assistant cannot open connections to the internet or to other computers. Off: they can use the network like any program you run. On Windows, blocking needs one administrator approval the first time. Braveheart turns this off along with the sandbox. On Windows, this PC's own services, name lookups and ping still work while it is on.",
    "roots": "The folders the assistant may use. Read and write lets it change files there. Read only lets it look but not touch.",
    "model-name": "A short name you pick. It shows in the model list.",
    "label": "What Trigami calls this model on the screens, up to 60 characters. Its own name stays the same underneath, so nothing else changes.",
    "base_url": "The web address of the model server, such as http://127.0.0.1:PORT/v1 for a program on this computer.",
    "api_key_env": "The name of an environment variable that holds your key. Type the variable name only, never the key itself.",
    "protocol": "How to talk to the server. Most local servers use openai. Claude uses anthropic. Ollama's own interface uses ollama.",
    "tool_mode": "How the model asks for tools. Text works with almost any model. Native is for models that support tool calling well. Auto uses a saved test result.",
    "model": "The model id the server expects. Leave it empty if the server has only one.",
    "timeout": "How many seconds to wait for a reply before giving up. Local models can need several minutes.",
    "max_tokens": "The longest single reply to ask for.",
    "context_window": "How much text the model can hold at once, in tokens. Needed for automatic trimming of long runs.",
    "compact_at": "When the conversation reaches this percent of the window, older steps are summarized.",
    "num_ctx": "Ollama only. The window size sent with every request.",
    "probe": "Let the app ask the local server what it can do. Turn off if you do not want it contacting the server on its own.",
    "hosted": "Treat this as an online service. It is never probed.",
    "engine": "Which kind of server this is, so the right questions are asked. Auto works for most.",
    "constrain": "Holds tool calls to the right format on servers that enforce a JSON schema (Basalt, llama.cpp, vLLM). Always sends it on every reply; auto uses it after a bad reply on engines it recognizes.",
    "theme": "Dark, light, or follow your computer.",
    "text_size": "Makes all text and controls larger or smaller.",
    "max_steps": "The most steps one run may take before it stops.",
    "grow_jobs": "On (the default) or Off. On: a run on a local model keeps going while it shows real progress; paid models keep their limits.",
    "confirm_timeout_s": "How long a question waits for you. If time runs out the answer is no.",
    "reasoning": "How this model's server takes the reasoning level. budget_tokens sends a thinking limit in tokens (Basalt). effort sends low, medium or high. both sends the two together. none sends nothing.",
    "job_planner": "Who cuts a long job into milestones. This computer uses the job's own model, and nothing leaves it. My Claude sign-in uses your own Claude account (set it up under Models first). An API key uses the Claude API key you saved under Models. Private mode always plans on this computer.",
    "install_scope": "Just me puts new tools in your own folders and never asks Windows for administrator approval. Everyone on this PC installs for all accounts, and Windows will ask for approval on the screen.",
    "full_logs": "Off by default. When on, Trigami keeps, in full and only on this computer: each question it sends to the fallback model and the answer, the instruction and reply of a step hand-off, every web search with its results, and every address it fetched. This can contain code and file contents. Keys and tokens are still hidden.",
    "browse_show_window": "Off by default: the browser the assistant uses runs out of sight. When on, its window shows on your screen. A saved login can be used in that window only if you also allow it in Settings > Saved logins, and the password itself stays masked.",
    "bot_bypass": "Off by default. When on, Trigami may use browser impersonation and similar routes at a bot check. This can break a site's terms and get your IP address banned. It never solves CAPTCHAs.",
    "web_browsing": "A real browser is for pages that need one, such as pages built with JavaScript. For a simple lookup the assistant uses its web search and fetch tools first.",
    "browse_level": "Typing a password and anything that may spend money always ask you, whatever you choose here. Downloads are saved in the project's downloads folder and are never opened or run.",
    "remote_allow_auto": "When this page is opened from another computer (a LAN or Tailscale address), Braveheart, the trusted-machine level and the other automatic settings are refused for this project unless this is on. Turn it on for a PC on your own network, such as a VM you run Trigami in; anyone who can open the page could then run those actions.",
    "private_mode": "Only a short, scrubbed question ever leaves this computer when a step is handed to the fallback model; never the chat, files or tool output. You see the exact text first, every time.",
    "probe_recall": "Tests whether the model remembers things from the far end of a long conversation. It asks before waking the model."
  };

  var SETTING_LABELS = {
    "safety.profile": "Settings > Safety > How careful should it be?", "safety.shell": "Settings > Safety > Commands it runs", "safety.web": "Settings > Safety > Reading the web",
    "safety.browse": "Settings > Safety > Web > Web browsing", "safety.browse_level": "Settings > Safety > Web > Web browsing", "safety.browse_page_cap": "Settings > Safety > Web > Web browsing", "safety.web_methods": "Settings > Safety > Web > Sending data to websites", "safety.local_network": "Settings > Safety > Web > Reaching this PC and your network",
    "safety.auto_allow": "Settings > Safety > What it can do without asking", "safety.braveheart": "Settings > Safety > Braveheart", "safety.sandbox": "Settings > Safety > Sandbox and folders > Command sandbox", "safety.sandbox_network": "Settings > Safety > Sandbox and folders > Block network for sandboxed commands",
    "projects.roots": "Projects > Allowed folders", "connections.servers": "Settings > Connections",
    "machines.hosts": "Machines > Network machines"
  };

  /* ================= application state ================= */
  var S = {
    st: null,                // last /api/state
    job: null,               // the active project's job (GET /api/job), or null
    running: false,
    resumeFrom: null,        // null outside the gap between a run and its scheduled follow-up
    plans: {},               // build 67: chat id -> the last plan of that chat's run
    runChat: "",             // build 67: the chat the run in progress belongs to
    leftChat: "",            // build 67: a run's chat that the person left by starting a new chat while it works
    confirms: [],            // queue of {id, c, expiresAt}
    confirmDlg: null,
    tools: {},               // call key -> record
    toolOrder: [],
    fileDelta: {},           // build 85: path -> { add, rem } lines this run added and removed, for the finished card's file list
    pendingDetails: [],      // constrain and gate lines waiting for the step card they belong to
    userShown: {},           // run id -> true
    queue: [], question: null,
    pics: [],                // pictures in the tray: {id, name, status, path, url, thumb, error}
    sendPics: [],            // the pictures of the message being sent, shown in its bubble
    nextModel: "",           // the model picked for the next messages ("" = the usual one)
    mstate: null,            // last GET /api/models/state
    cam: { on: false, source: "", mode: "snapshot" },
    msgCount: 0,
    lastDiff: null,
    lastModelText: "",
    streamMsg: null,         // the assistant message being streamed
    streamText: "",
    streamTimer: 0,
    streamLast: 0,
    maxSeen: 0,
    es: null,
    retryMs: 1000,
    helpPages: null,
    helpCache: {},
    runState: "idle",
    health: {},              // model name -> true / false, from Test results and finished runs in this session
    screen: "chat",
    tab: "general",
    connOk: true
  };

  /* ================= theme and view ================= */
  function applyUI(ui) {
    ui = ui || {};
    var root = document.documentElement;
    if (ui.theme === "dark" || ui.theme === "light" || ui.theme === "system") root.setAttribute("data-theme", ui.theme);
    else root.removeAttribute("data-theme");
    var size = Number(ui.text_size);
    if (size >= 0.9 && size <= 1.3) root.style.setProperty("--scale", String(size));
    if (typeof ui.advanced === "boolean") setView(ui.advanced, false);
    if (typeof applyExtTheme === "function") applyExtTheme();
  }

  function setView(advanced, persist) {
    var changed = document.body.getAttribute("data-view") !== (advanced ? "advanced" : "simple");
    document.body.setAttribute("data-view", advanced ? "advanced" : "simple");
    var t = $("#adv-toggle");
    t.setAttribute("aria-checked", advanced ? "true" : "false");
    try {
      if (advanced && location.hash !== "#advanced") history.replaceState(null, "", "#advanced");
      if (!advanced && location.hash === "#advanced") history.replaceState(null, "", location.pathname);
    } catch (e) { /* ignore */ }
    /* "More options" folds that carry data-auto follow the view: open in Advanced, closed in Simple */
    if (changed) document.querySelectorAll("details.more[data-auto]").forEach(function (d) { d.open = advanced; });
    if (persist) api("PUT", "/api/ui", { advanced: advanced }).catch(fail);
  }
  function isAdvanced() { return document.body.getAttribute("data-view") === "advanced"; }

  function setChatTab(name) {
    document.body.setAttribute("data-chat-tab", name);
    document.querySelectorAll("#chat-seg .seg-btn").forEach(function (b) {
      b.setAttribute("aria-pressed", b.getAttribute("data-chat-tab") === name ? "true" : "false");
    });
  }

  /* ================= dialogs ================= */
  var dialogs = [];
  var uid = 0;

  function focusables(root) {
    return Array.prototype.filter.call(
      root.querySelectorAll('a[href], button, input, select, textarea, summary, [tabindex]:not([tabindex="-1"])'),
      function (n) { return !n.disabled && !n.hidden && n.getClientRects().length > 0; }
    );
  }

  function syncInert() {
    var top = dialogs[dialogs.length - 1];
    Array.prototype.forEach.call(document.body.children, function (c) {
      if (c.id === "overlay-root" || c.id === "toast" || c.tagName === "SCRIPT") return;
      c.inert = dialogs.length > 0;
    });
    dialogs.forEach(function (d) { d.scrim.inert = d !== top; });
  }

  function openDialog(opts) {
    var id = "dlg-title-" + (++uid);
    var rec = { closable: opts.closable !== false, onClose: opts.onClose, prev: document.activeElement };
    var head = opts.bare ? null : h("div", { cls: "dialog-head" },
      h("h2", { text: opts.title, id: id }),
      rec.closable ? h("button", { type: "button", cls: "btn icon ghost", attrs: { "aria-label": "Close" }, on: { click: function () { closeDialog(rec); } } },
        h("span", { text: "×", attrs: { "aria-hidden": "true" } })) : null);
    rec.body = h("div", { cls: "dialog-body" }, opts.body);
    rec.dlg = h("div", { cls: "dialog " + (opts.cls || ""), attrs: opts.bare ? { role: "dialog", "aria-modal": "true", "aria-label": opts.title } : { role: "dialog", "aria-modal": "true", "aria-labelledby": id } },
      head, opts.grid ? opts.grid : (opts.bare ? opts.body : rec.body), opts.foot || null);
    rec.scrim = h("div", { cls: "scrim " + (opts.scrimCls || "") }, rec.dlg);
    rec.scrim.addEventListener("mousedown", function (e) { if (e.target === rec.scrim && rec.closable) closeDialog(rec); });
    rec.scrim.addEventListener("keydown", function (e) {
      if (e.key !== "Tab") return;
      var f = focusables(rec.dlg);
      if (!f.length) { e.preventDefault(); return; }
      var first = f[0], last = f[f.length - 1];
      if (e.shiftKey && (document.activeElement === first || !rec.dlg.contains(document.activeElement))) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && (document.activeElement === last || !rec.dlg.contains(document.activeElement))) { e.preventDefault(); first.focus(); }
    });
    dialogs.push(rec);
    $("#overlay-root").appendChild(rec.scrim);
    syncInert();
    var target = (opts.focus && opts.focus(rec.dlg)) || focusables(rec.dlg)[(opts.closable === false || opts.bare) ? 0 : 1] || focusables(rec.dlg)[0] || rec.dlg;
    if (target === rec.dlg) rec.dlg.setAttribute("tabindex", "-1");
    target.focus();
    return rec;
  }

  function closeDialog(rec) {
    var i = dialogs.indexOf(rec);
    if (i < 0) return;
    dialogs.splice(i, 1);
    if (rec.scrim.parentNode) rec.scrim.parentNode.removeChild(rec.scrim);
    syncInert();
    if (rec.onClose) rec.onClose();
    if (rec.prev && document.body.contains(rec.prev) && !rec.prev.inert) { try { rec.prev.focus(); } catch (e) { /* ignore */ } }
  }

  function askConfirm(o) {
    return new Promise(function (resolve) {
      var done = false;
      var rec;
      function finish(v) { if (done) return; done = true; closeDialog(rec); resolve(v); }
      var foot = h("div", { cls: "dialog-foot" },
        h("button", { type: "button", cls: "btn", text: o.cancelLabel || "Cancel", on: { click: function () { finish(false); } } }),
        h("button", { type: "button", cls: "btn " + (o.danger ? "deny" : "primary"), text: o.confirmLabel || "Confirm", on: { click: function () { finish(true); } } }));
      var body = h("div", null, h("p", { text: o.message }), o.details || null);
      rec = openDialog({ title: o.title, body: body, foot: foot, cls: "narrow", onClose: function () { if (!done) { done = true; resolve(false); } } });
    });
  }

  /* Like askConfirm, but the button stays off until the person types the word. */
  function askTyped(o) {
    return new Promise(function (resolve) {
      var done = false;
      var rec;
      function finish(v) { if (done) return; done = true; closeDialog(rec); resolve(v); }
      var inp = h("input", { type: "text", id: "typed-confirm", autocomplete: "off", attrs: { "aria-label": "Type " + o.word + " to confirm", spellcheck: "false" } });
      var go = h("button", { type: "button", cls: "btn " + (o.danger ? "deny" : "primary"), text: o.confirmLabel || "Confirm", disabled: true, on: { click: function () { finish(true); } } });
      inp.addEventListener("input", function () { go.disabled = inp.value.trim().toLowerCase() !== o.word.toLowerCase(); });
      var foot = h("div", { cls: "dialog-foot" },
        h("button", { type: "button", cls: "btn", text: "Cancel", on: { click: function () { finish(false); } } }), go);
      var body = h("div", null, h("p", { text: o.message }), o.details || null,
        h("p", null, "To go ahead, type ", h("code", { text: o.word }), ":"), inp);
      rec = openDialog({ title: o.title, body: body, foot: foot, cls: "narrow", onClose: function () { if (!done) { done = true; resolve(false); } } });
    });
  }

  /* ================= "?" tips ================= */
  function tip(key, textOverride) {
    var text = textOverride || TIPS[key];
    if (!text) return null;
    var id = "tip-" + (++uid);
    var pop = h("span", { cls: "tip-pop", id: id, hidden: true, attrs: { role: "note" } }, text);
    var btn = h("button", { type: "button", cls: "tip-btn", text: "?", attrs: { "aria-label": "What is this?", "aria-expanded": "false", "aria-controls": id } });
    btn.addEventListener("click", function (e) {
      e.stopPropagation();
      var open = pop.hidden;
      closeTips();
      pop.hidden = !open;
      btn.setAttribute("aria-expanded", open ? "true" : "false");
    });
    return h("span", { cls: "tip" }, btn, pop);
  }
  function closeTips() {
    var any = false;
    document.querySelectorAll(".tip-pop").forEach(function (p) {
      if (!p.hidden) { any = true; p.hidden = true; var b = p.parentNode.querySelector(".tip-btn"); if (b) b.setAttribute("aria-expanded", "false"); }
    });
    return any;
  }
  document.addEventListener("click", function (e) { if (!e.target.closest || !e.target.closest(".tip")) closeTips(); });
  (function () {  // the Braveheart pill opens and closes its details
    var pill = $("#bh-pill"), panel = $("#bh-panel");
    if (!pill || !panel) return;
    function shut() { panel.hidden = true; pill.setAttribute("aria-expanded", "false"); }
    pill.addEventListener("click", function () { var open = panel.hidden; panel.hidden = !open; pill.setAttribute("aria-expanded", open ? "true" : "false"); });
    document.addEventListener("click", function (e) { if (!panel.hidden && e.target.closest && !e.target.closest(".bh-wrap")) shut(); });
    document.addEventListener("keydown", function (e) { if (e.key === "Escape" && !panel.hidden) { shut(); pill.focus(); } });
  })();

  /* ================= banner, tuning, header ================= */
  var bannerShown = "";  // the banner text last shown in full; the same text collapses to one line after the first look
  function setBraveheartMark(lines, on) {
    var P = window.TrigamiPause, strip = $("#bh-strip"), pill = $("#bh-pill"), panel = $("#bh-panel");
    if (!P || !strip || !pill || !panel) return;
    var src = S.st && S.st.braveheart_source;
    lines = (lines || []).filter(function (l) { return !/^PROTECTIONS OFF:/.test(String(l)); });  /* shown once, in the red #bh-off line */
    document.body.setAttribute("data-bh", on ? "1" : "0");   /* build 69 (C1): the clean layout shows one Braveheart mark */
    P.bravebar({ strip: strip, pill: pill, panel: panel }, { on: on, lines: lines, canTurnOff: src !== "config", onTurnOff: function () {
      panel.hidden = true; pill.setAttribute("aria-expanded", "false");
      api("DELETE", "/api/braveheart").then(function () { return refreshState(); }).then(function () { if (S.screen === "settings") renderSettings({ tab: "safety" }); }).catch(fail);
    } });
    // Keep expected elevation in the header. Reserve the alert for a mismatch or missing protections.
    var admin = S.st && S.st.windows_admin;
    var active = !!(admin && admin.supported && admin.requested && admin.elevated);
    pill.textContent = on && active ? "Braveheart · Admin" : "Braveheart on";
    if (on && active) {
      var detail = "Windows administrator access is active.";
      pill.setAttribute("aria-label", "Braveheart on. " + detail + " Show details.");
      pill.setAttribute("title", "Braveheart on. " + detail);
      panel.appendChild(h("p", { text: detail }));
    }
    var solo = $("#admin-pill");
    if (solo) {
      solo.hidden = !active || on;
      solo.onclick = function () { openSettings("safety", "safety.windows_admin"); };
    }
  }
  function setBanner(lines, braveOn) {
    var box = $("#banner");
    clear(box);
    lines = Array.isArray(lines) ? lines.filter(Boolean) : [];
    var bh = !!(window.TrigamiPause && window.TrigamiPause.isBraveheartLines(lines)) || !!braveOn;
    setBraveheartMark(lines, bh);
    if (bh) lines = [];  // Braveheart shows as the strip and the header pill, not as the full-width banner
    if (!lines.length) { box.hidden = true; bannerShown = ""; return; }
    var key = lines.join("\n");
    var full = key !== bannerShown;
    function render(expanded) {
      clear(box);
      if (expanded) {
        var ul = h("ul");
        lines.forEach(function (l) { ul.appendChild(h("li", { text: l })); });
        box.appendChild(ul);
        box.appendChild(h("button", { type: "button", cls: "banner-toggle", text: "Got it", on: { click: function () { bannerShown = key; render(false); } } }));
      } else {
        box.appendChild(h("span", { text: lines[0].replace(/^!+\s*|\s*!+$/g, "") }));
        box.appendChild(h("button", { type: "button", cls: "banner-toggle", text: "Details", on: { click: function () { render(true); } } }));
      }
      box.classList.toggle("collapsed", !expanded);
    }
    render(full);
    box.hidden = false;
    if (full) { clearTimeout(setBanner._t); setBanner._t = setTimeout(function () { if (!box.hidden && bannerShown !== key) { bannerShown = key; render(false); } }, 12000); }
  }

  /* build 84: while Braveheart is on and a protect line is off, one red line says so on every screen */
  function setProtectionsOff(st) {
    var box = $("#bh-off");
    if (!box) return;
    var bl = st && st.bh_lines, text = bhProtectionsText(bl && bl.protections_off_labels, !!(st && st.braveheart));
    var admin = st && st.windows_admin;
    if (admin && admin.supported && !!admin.elevated !== !!admin.requested) {
      var note = admin.elevated ? "Administrator access is still active. Close and reopen Trigami normally." :
        "Administrator access is pending. Reopen Trigami as administrator on this PC.";
      text = text ? text + " " + note : note;
    }
    box.textContent = text;
    box.hidden = !text;
  }

  function setIntegrity(lines) {
    var box = $("#integrity");
    clear(box);
    S.integrityRaw = lines;
    var view = integrityView(lines, bhFlag());
    lines = view.lines;
    if (!lines.length) { box.hidden = true; return; }
    lines.forEach(function (l) {
      if (!isBraveheartNotice(l)) { box.appendChild(h("p", { text: l })); return; }
      /* a phone gets one short line (the red header label says the rest); the close button hides it until Braveheart is next switched on */
      box.appendChild(h("p", { cls: "bh-restored" },
        h("span", { cls: "bh-long", text: l }), h("span", { cls: "bh-short", text: "Braveheart is still on from last time." }),
        h("button", { type: "button", cls: "notice-x", text: "×", attrs: { "aria-label": "Close this notice" }, on: { click: function () { bhFlag().close(); setIntegrity(S.integrityRaw); } } })));
    });
    box.hidden = false;
  }
  function bhFlag() { var st = null; try { st = window.localStorage; } catch (e) { st = null; } return noticeFlag(st); }

  function setPrivateChip(on) {
    ["#private-chip", "#private-chip-tuning"].forEach(function (sel) { var el = $(sel); if (el) el.hidden = !on; });
  }

  function setTuning(line, budget) {
    if (budget !== undefined) S.mcpBudget = budget; else budget = S.mcpBudget;  // a run_start event keeps the last known warning
    var warn = budget && budget.warn ? budget.short : "";
    $("#tuning-text").textContent = (line || "Tunes itself on the first run") + (warn ? "  |  " + warn : "");
    $("#tuning-text").title = (line || "") + (budget && budget.warn ? "\n" + budget.text : "");
  }

  function setRunState(state) {
    S.runState = state;
    var rl = $("#runlevel");
    rl.setAttribute("data-state", state);
    var label = { idle: "Idle", running: "Working", waiting: "Waiting for your answer", done: "Finished" }[state] || "Idle";
    if (CONN.isLost()) label = "Not connected";   /* build 73 (133): never "Idle" while the server is silent */
    var txt = $("#runlevel-text");
    if (txt && txt.textContent !== label) txt.textContent = label;
    paintRunOverview();
  }

  /* build 69 (item 85): Cancel puts the chat back to idle as soon as the server says the run is over; a second press is "Force stop" */
  var cancelPoll = { timer: 0, at: 0, pressed: false };
  function cancelButtonSet(v) {
    var b = $("#btn-cancel"); if (!b) return;
    b.textContent = stopLabel(v.label, currentLayout()); b.setAttribute("data-force", v.force ? "1" : "0");
    b.title = v.force ? "The run is stopping. Press to end it right now." : "";
  }
  function cancelReset() {
    clearInterval(cancelPoll.timer); cancelPoll.timer = 0; cancelPoll.pressed = false;
    cancelButtonSet(cancelView({ running: true }));
  }
  function setRunning(on) {
    S.running = on;
    if (!on && window.TrigamiRunFiles && typeof LF !== "undefined" && LF) { LF.live = null; lfRefresh(); }
    if (typeof PROG !== "undefined" && PROG) { if (!on) { PROG.step = PROG.limit = PROG.wrap = 0; } progPaint(); }   /* build 81: the step count goes with the run */
    if (!on || !cancelPoll.pressed) cancelReset();
    $("#btn-cancel").hidden = !on && !S.startSlow;
    $("#btn-send").disabled = false;   /* build 60: a message sent while it works waits in the queue */
    $("#btn-send").textContent = on ? "Add to queue" : "Send";
    if ($("#btn-hint")) $("#btn-hint").hidden = !on;   /* build 61 (9a) */
    if ($("#opt-queue")) $("#opt-queue").hidden = !on;   /* build 69 (C1): "Add to queue" in the clean layout's menu */
    document.body.setAttribute("data-running", on ? "1" : "0");
    renderQueue();
    $("#reasoning-select").disabled = on || !reasoningOf(S.st, pickedModel());
    if (on) setRunState(S.confirms.length ? "waiting" : "running");
    else if (S.runState === "running" || S.runState === "waiting") setRunState("idle");
    updateStatus();
  }

  function modelLabel(name) { return modelTitle(S.st && S.st.model_labels, name); }
  function modelOption(m, info, mainName) {
    return info ? modelOptionText(info, mainName, modelLabel(m.name)) : modelLabel(m.name) + (m.local ? " (local)" : "");
  }
  function renderModelSelect() {
    var st = S.st; if (!st) return;
    var sel = $("#model-select");
    var names = (st.models || []).map(function (m) { return m.name; });
    if (S.nextModel && names.indexOf(S.nextModel) < 0) S.nextModel = "";
    var info = {}; ((S.mstate && S.mstate.models) || []).forEach(function (m) { info[m.name] = m; });
    var same = sel.options.length === names.length && names.every(function (n, i) { return sel.options[i].value === n; });
    if (same && names.length) {   /* only the words change, so an open list is not closed under the pointer */
      (st.models || []).forEach(function (m, i) { sel.options[i].textContent = modelOption(m, info[m.name], st.model); });
    } else {
      clear(sel);
      (st.models || []).forEach(function (m) {
        sel.appendChild(h("option", { value: m.name, text: modelOption(m, info[m.name], st.model) }));
      });
      if (!names.length) sel.appendChild(h("option", { value: "", text: "No model yet" }));
    }
    (st.models || []).forEach(function (m, i) { sel.options[i].title = modelWhere(m); });
    sel.value = pickedModel();
    modelTooltip();
    updatePreview();
    if (localPreviews && topSearch && topSearch.isOpen()) topSearch.redraw();
    modelNameOnly(sel);
    $("#btn-send").title = (st.models || []).length ? "" : "Add a model on the Models screen first";
  }

  function modelTooltip() {
    var where = modelWhere(((S.st && S.st.models) || []).filter(function (m) { return m.name === pickedModel(); })[0]);
    $("#model-select").title = "Which model answers your next messages" + (where ? ". " + where + "." : "");
  }

  /* build 67 (UI review 14): on a phone the closed model box shows the name only; the rest of each line is in the open list */
  function modelNameOnly(sel) {
    var phone = !!(window.matchMedia && window.matchMedia("(max-width: 720px)").matches);
    var open = sel.getAttribute("data-open") === "1";
    Array.prototype.forEach.call(sel.options, function (o) {
      if (o.getAttribute("data-full") == null || o.getAttribute("data-synced") !== o.textContent) o.setAttribute("data-full", o.textContent);
      var short = phone && !open && o.selected && o.value ? modelLabel(o.value) : o.getAttribute("data-full");
      if (o.textContent !== short) o.textContent = short;
      o.setAttribute("data-synced", short);
    });
  }

  /* The Reasoning level picker sits beside the model picker, shown only when the chosen model declares a reasoning option. Build 121: it
     belongs to the model in that picker, and it is the only place with this setting. */
  function renderReasoningSelect() {
    var r = reasoningOf(S.st, pickedModel());
    var pick = $("#reasoning-pick"), sel = $("#reasoning-select");
    pick.hidden = !r;
    clear(sel);
    if (!r) return;
    ((S.st.reasoning || {}).options || []).forEach(function (o) { sel.appendChild(h("option", { value: o.value, text: (o.value === "default" ? "" : "Reasoning: ") + o.label })); });
    sel.value = r.level;
    sel.title = r.text || "Reasoning level";
    sel.disabled = S.running;
  }
  function chooseReasoning(name, level) {
    var patch = {}; Object.defineProperty(patch, name, { value: level, enumerable: true, writable: true, configurable: true });  /* a plain patch[name] = would lose a model named "__proto__" */
    return api("PUT", "/api/advanced", { reasoning_levels: patch }).then(function () { return refreshState(); })
      .then(function () { toast("Reasoning of " + modelLabel(name) + ": " + ((reasoningOf(S.st, name) || {}).label || level)); })
      .catch(function (x) { fail(x); renderReasoningSelect(); });
  }
  /* the search result for "reasoning" and "thinking" */
  function showReasoningPicker() {
    showScreen("chat");
    if (currentLayout() === "clean" && $("#composer-opts").getAttribute("data-open") !== "1") toggleComposerOpts();
    $("#reasoning-select").focus();
  }

  /* The status light uses only what the app already knows: the chosen model, whether a Test or a
     finished run in this session reached it, and the safety mode. It never contacts a model itself. */
  function safetyWords() {
    var st = S.st || {};
    if (st.braveheart) return { text: "BRAVEHEART: allow all", risk: true };
    if (st.profile === "trusted-machine") return { text: "Trusted machine", risk: true };
    if ((st.banner || []).length) return { text: "Some questions skipped", risk: true };
    return { text: "Safe mode", risk: false };
  }
  function markHealth(name, ok) {
    if (!name) return;
    S.health[name] = ok;
    updateStatus();
    if (!S.msgCount && S.st) showEmpty();
  }
  function updateStatus() {
    updatePreview();
    var st = S.st; if (!st) return;
    var nv = nextModelView(st, S.health);
    if (S.nextModel && S.nextModel !== nv.name) { nv.name = S.nextModel; nv.title = modelLabel(S.nextModel); nv.words = "Next message: " + nv.title + " (picked just now)"; nv.reach = S.health[S.nextModel] === true ? "reachable" : S.health[S.nextModel] === false ? "could not be reached" : "not tested yet"; }
    var name = nv.name;
    var btn = $("#status");
    var safe = safetyWords();
    var state = "unknown", reach = "not tested yet";
    if (!name) reach = "no model chosen";
    else if (!S.connOk) { state = "bad"; reach = "the app lost its connection to itself"; }
    else if (S.running) { state = "busy"; reach = "working"; }
    else if (S.health[name] === true) { state = "ok"; reach = "reachable"; }
    else if (S.health[name] === false) { state = "bad"; reach = "could not be reached"; }
    btn.setAttribute("data-state", state);
    btn.setAttribute("data-next", nv.source || "");
    btn.setAttribute("data-risk", safe.risk ? "1" : "0");
    $("#status-model").textContent = nv.title || "No model yet";
    $("#status-safety").textContent = safe.text;
    var statusExtra = $("#status-extra");
    if (statusExtra) { var xt = trigamiStatusText(TRI, st); statusExtra.textContent = xt; statusExtra.hidden = !xt; }
    var label = (name ? nv.words + ", " + reach : "No model chosen") + ". " + safe.text + ". Opens Models.";
    btn.setAttribute("aria-label", label);
    btn.title = label;
    /* build 69 (C1): the phone header's model dot and name, and the status line under the message box */
    var hm = $("#hdr-model");
    if (hm) { hm.setAttribute("data-state", state); hm.setAttribute("aria-label", (name ? "Next run: " + nv.title + ", " + reach : "No model chosen") + ". Opens Models."); var hn = $("#hdr-model-name"); if (hn) hn.textContent = nv.title || "No model yet"; }
    var sv = statusLineView(nv.title, trigamiCall(TRI.statusLine, [st]));
    var slm = $("#sl-model"), sle = $("#sl-extra");
    if (slm) { slm.textContent = sv.model; slm.title = nv.words || ""; }
    var nrl = $("#next-run-line"); if (nrl) nrl.textContent = sv.model;   /* build 69 (C2): the panel's "Next run" heading says the same */
    if (sle) { sle.textContent = sv.extra; sle.hidden = !sv.hasExtra; }
  }

  function applyState(st) {
    var first = !S.st;
    S.resumeFrom = st.pending_resume ? String((st.last_run && st.last_run.run) || "") : null;
    if (st.pending_resume) resetRunMetrics();
    if (S.liveRun && (!st.running || st.pending_resume || (st.run && String(st.run) !== S.liveRun))) {
      finishPartialReply();
      S.liveRun = "";
    }
    if (st.running && st.run && String(st.run) !== S.liveRun) {
      resetRunMetrics();
      S.liveRun = String(st.run);
      S.endSeen = false;
    }
    S.st = st;
    if (st && typeof st.computer_name === "string") noteComputerName({ name: st.computer_name });   /* build 74 (143): the banner names the computer from the first state call */
    applyUI(st.ui);
    syncPreviews(st.ui && st.ui.local_previews);
    if (first && typeof loadExtTheme === "function") loadExtTheme();
    if (first) refreshModelState();
    if (st.camera) applyCamera(st.camera);
    renderModelSelect();
    renderReasoningSelect();
    setBanner(st.banner, !!st.braveheart);
    setProtectionsOff(st);
    setIntegrity(st.integrity);
    setTuning(st.tuning_line, st.mcp_budget);
    setPrivateChip(!!st.private);
    if (st.product) $("#brand-name").textContent = st.product;
    var far = (st.project && st.project.machine) || "";   /* build 125: a project on another machine says so, with its folder there */
    $("#workspace-label").textContent = far ? st.project.machine_folder || "" : st.workspace || "";
    $("#project-name").textContent = ((st.project && st.project.name) || "Project") + (far ? " on " + far : "");
    S.projectId = st.project ? st.project.id : "";
    if (typeof PT !== "undefined" && PT) PT.sync();   /* build 81: the project tokens chip follows the open project */
    fillTools();
    /* build 67: the server's plan belongs to the chat the run started in; another chat never shows it */
    if (st.running) S.runChat = st.plan_chat || "";
    if (st.plan_chat) S.plans[st.plan_chat] = st.plan;
    setPlan(planHere(st.plan_chat || "", !!st.running) ? st.plan : (S.chatId && S.plans[S.chatId]) || null);
    if (first) loadJob();
    S.queue = st.queue || []; S.question = st.question || null;
    setRunning(!!st.running);
    progFromState(st);   /* build 81: a page opened in the middle of a run shows the step and the files line at once */
    renderQuestion();
    // pending confirms: replace the queue with the server's view
    var ids = {};
    (st.pending_confirms || []).forEach(function (c) { ids[c.id] = true; addConfirm(c, true); });
    S.confirms = S.confirms.filter(function (q) { return ids[q.id]; });
    if (S.running) setRunState(S.confirms.length ? "waiting" : "running");
    renderConfirms();
    trimApprovalToasts(S.confirms.length);
    if (!S.msgCount) showEmpty();
    updateStatus();
    if (S.welcomeRedraw) S.welcomeRedraw();
    /* build 63 preview: no welcome dialog; the three steps live on the empty chat and a one-line bar points to them */
    if (st.ui && st.ui.tour_done === false && !S.welcomed) { S.welcomed = true; S.firstRun = true; showEmpty(); }
    if (!S.qlChecked) { S.qlChecked = true; quantlinkNotice(); }   /* build 104: the one-time QuantLink line */
  }

  function firstRunBar(show) {
    var bar = $("#firstrun-bar"); if (!bar) return;
    bar.hidden = !(show && S.firstRun);
  }
  function goToSteps() {
    showScreen("chat");
    var host = $("#chat-log .checklist-host");
    if (!host) { openWelcome(); return; }
    host.scrollIntoView({ block: "center", behavior: "smooth" });
    var b = host.querySelector("button"); if (b) b.focus({ preventScroll: true });
  }

  function refreshState() {
    return api("GET", "/api/state").then(applyState).catch(fail);
  }

  /* ================= chat ================= */
  function chatLog() { return $("#chat-log"); }

  /* ================= saved chats ================= */
  var TRASH_ICO = "M5 7h14M10 7V5h4v2M7 7l1 12h8l1-12";
  var PENCIL_ICO = "M4 20l1-4L16 5l3 3L8 19z";

  function resetChatView() {
    clear(chatLog());
    S.msgCount = 0; endStream(S.streamMsg, null); S.streamMsg = null; S.streamText = ""; S.streamEnv = false; S.tools = {}; S.toolOrder = []; S.fileDelta = {}; S.lastModelText = ""; S.lastDiff = null;
    clear($("#activity")); clear($("#activity-simple")); S.pendingDetails = []; STEPS.grp = null;
    if (window.TrigamiActivity && $("#activity-simple")) SLOG = window.TrigamiActivity.createSimpleLog($("#activity-simple"), document, { onRecovered: markRecovered });
    setPlan(null);
    setChatBar(null);
    showEmpty();
  }

  /* build 69 (C4): one short line on a phone (no keyboard shortcut to explain there) */
  function setTaskPlaceholder(continuing) {
    var phone = !!(window.matchMedia && window.matchMedia("(max-width: 720px)").matches);
    $("#task-input").placeholder = phone ? (continuing ? "Continue this chat" : "Describe a task")
      : (continuing ? "Continue this chat. Enter sends, Shift+Enter adds a line." : "Describe a task. Enter sends, Shift+Enter adds a line.");
  }
  function setChatBar(rec) {
    S.chatId = rec ? rec.id : "";
    updatePreview();
    S.chatTitle = rec ? rec.title : "";
    $("#chat-titlebar").hidden = !rec;
    $("#chat-title").textContent = rec ? rec.title : "";
    setTaskPlaceholder(!!rec);
    document.querySelectorAll("#recents-list .recent").forEach(function (li) {
      var on = !!rec && li.getAttribute("data-id") === rec.id;
      li.classList.toggle("current", on);
      var b = li.querySelector(".recent-open");
      if (on) b.setAttribute("aria-current", "true"); else b.removeAttribute("aria-current");
    });
  }

  function newChat() {
    return api("POST", "/api/chats/new", {}).then(function () {
      S.leftChat = S.running ? S.runChat : "";
      resetChatView(); loadRecents(); S.st && (S.st.chat = "");
    }).catch(function (e) { fail(e); throw e; });
  }

  /* the small label above a reply: "Answered by <model>" when it was not the main model (the reply's own turn.model), else "Assistant" */
  function replyBadge(model) {
    return model && S.st && model !== S.st.model ? "Answered by " + modelLabel(model) : "Assistant";
  }

  function renderTranscript(rec) {
    resetChatView();
    clear(chatLog());
    rec.turns.forEach(function (t) {
      var origin = addMsg("user", t.task, "You");
      if (/^[a-f0-9]{12}$/.test(t.run_id)) origin.setAttribute("data-review-run", t.run_id);
      if (t.tools && t.tools.length && currentLayout() === "clean") pushChat(historyStepGroup(t.calls && t.calls.length ? t.calls : t.tools, t.call_paths));
      else if (t.tools && t.tools.length) pushChat(h("div", { cls: "toolline", title: t.tools.join(", ") }, h("span", { cls: "dot ok" }), h("span", { text: t.tools.map(function (n) { return plainToolName(n); }).filter(function (w, i, a) { return a.indexOf(w) === i; }).join(", ") }), h("span", { cls: "raw-name", text: t.tools.join(", ") })));
      var tFailed = !!(t.card && t.card.state === "failed");   /* build 67: a failed turn says why once, in its summary */
      var tErrFinal = /^(provider_error|context_overflow|parse_failed)$/.test(String(t.status || ""));
      if (!(tFailed && tErrFinal)) addMsg("assistant", t.final || "(no reply)", replyBadge(t.model));
      var tNoModel = t.model_calls === 0;   /* launch build (U6): nothing to rate when no model call answered */
      if (!tFailed && !tNoModel) addFeedbackBar(t.run_id, { task: t.task, tools: t.tools || [] });   /* build 64: only for an answer that has a run id (older chats have none) */
      if (!tFailed && t.status && !/^(done|ok|finished|complete|completed|success)/i.test(t.status)) addMsg(/cancel/.test(t.status) ? "system" : "system warn", /cancel/.test(t.status) ? "That task was canceled." : "That task ended: " + t.status.replace(/_/g, " "));
      var tUnreach = addRunCard(t.card, tFailed ? { status: String(t.status || ""), model: String(t.model || ""), task: String(t.task || ""), raw: tErrFinal ? String(t.final || "") : "" } : null, runIdOf(t), t.steps, t);
      if (tFailed && !tNoModel && !tUnreach) addFeedbackBar(t.run_id, { task: t.task, tools: t.tools || [] });
      if (window.TrigamiRunFiles && t.files) { var rfOld = window.TrigamiRunFiles.node(t.files); if (rfOld) pushChat(rfOld); }   /* build 76 (item 142 b): the files this run made, after a reload */
      addSkillSlot(t.run_id);
    });
    setChatBar(rec);
    if (S.running && !S.msgCount) showEmpty();
    setPlan(S.plans[rec.id] || null);   /* build 67: only this chat's own plan (resetChatView cleared the last one) */
    loadSkillOffers(rec);
    var log = chatLog(); log.scrollTop = log.scrollHeight;
  }

  /* build 64: the toolkit wisdom.js gets, and the thumbs row under an answer (nothing when the answer has no run id) */
  function wisdomCtx() { return { api: api, h: h, clear: clear, toast: toast }; }
  function liveInfo() {   /* build 65: the task and the tools it used, for Save as skill */
    return { task: S.runTask || "", tools: (S.toolOrder || []).map(function (k) { return S.tools[k] && S.tools[k].name; }).filter(Boolean) };
  }
  function addFeedbackBar(runId, info) {
    if (!runId || !window.TrigamiWisdom) return;
    var bar = window.TrigamiWisdom.chat.feedbackBar(wisdomCtx(), String(runId), info);
    if (bar) pushChat(bar);
  }

  /* build 66: the "Save this as a skill?" card (skillsui.js) sits in a slot under the run's card. The slot is empty (and takes no room)
     until the server says there is something to offer or report for that run. */
  function skillCtx() { return { api: api, h: h, open: function (name) { window.TrigamiSkills.open(name); showScreen("wisdom"); } }; }
  function addSkillSlot(runId) {
    if (!runId || !window.TrigamiSkills) return null;
    var slot = h("div", { cls: "skill-slot", attrs: { "data-run": String(runId) } });
    pushChat(slot);
    return slot;
  }
  function findSkillSlot(runId) {
    var all = chatLog().querySelectorAll(".skill-slot"), i;
    for (i = 0; i < all.length; i++) if (all[i].getAttribute("data-run") === String(runId)) return all[i];
    return null;
  }
  function placeSkillOffer(o, fresh) {
    var Sk = window.TrigamiSkills;
    if (!Sk || !o || !o.offer) return;
    if (o.chat && S.chatId && String(o.chat) !== String(S.chatId)) { Sk.setOffer(skillCtx(), o); return; }   /* another chat: remember it only */
    var have = chatLog().querySelectorAll(".skill-offer"), i;
    for (i = 0; i < have.length; i++) if (have[i].getAttribute("data-offer") === String(o.offer)) { Sk.setOffer(skillCtx(), o); return; }
    var slot = o.run ? findSkillSlot(o.run) : null;
    if (!slot) { Sk.setOffer(skillCtx(), o); return; }
    var card = Sk.offerCard(skillCtx(), o, !!fresh);
    if (card) slot.appendChild(card);
  }
  /* a chat was opened: what the chat record says, then what the server says now */
  function loadSkillOffers(rec) {
    if (!window.TrigamiSkills || !rec || !rec.id) return;
    var rd = rec.skill_drafts;
    if (rd && typeof rd === "object") Object.keys(rd).forEach(function (k) { if (rd[k] && rd[k].offer) placeSkillOffer(Object.assign({ run: k, chat: rec.id }, rd[k]), true); });
    var chat = rec.id;
    api("GET", "/api/skills/offers?chat=" + encodeURIComponent(chat)).then(function (r) {
      if (S.chatId && String(S.chatId) !== String(chat)) return;
      ((r && r.offers) || []).forEach(function (o) { placeSkillOffer(o, true); });
    }).catch(function () { /* the card is a convenience */ });
  }

  /* build 44: the end-of-run card (notifyui.js) at the bottom of a run */
  /* build 69 (A9b): "What Wisdom did in this run": opened on demand, from GET /api/wisdom?run=<id> */
  function wisdomRunList(node, runId) {
    if (!runId || !/^[A-Za-z0-9_-]+$/.test(String(runId))) return;
    var out = h("div", { cls: "rc-wisdom-run-body", hidden: true });
    var det = h("details", { cls: "rc-wisdom-run" }, h("summary", { text: "What Wisdom did in this run" }), out);
    var loaded = false;
    det.addEventListener("toggle", function () {
      if (!det.open || loaded) return;
      loaded = true;
      api("GET", "/api/wisdom?run=" + encodeURIComponent(runId)).then(function (r) {
        var v = wisdomRunView(r);
        clear(out); out.hidden = false;
        if (v.empty) { out.appendChild(h("p", { cls: "hint", text: "Wisdom had nothing to add in this run." })); return; }
        v.lines.forEach(function (l) { out.appendChild(h("p", { text: l })); });
        var ul = h("ul", { cls: "rc-wisdom-items" });
        v.rows.forEach(function (t) { ul.appendChild(h("li", { text: t })); });
        out.appendChild(ul);
      }).catch(function () { loaded = false; clear(out); out.hidden = false; out.appendChild(h("p", { cls: "hint", text: "Could not load this. Close and open it to try again." })); });
    });
    node.appendChild(det);
  }
  /* build 81: the card keeps the run's final step count beside its time ("in 41 s, 142 steps"). The card itself (notifyui.js) shows only the time. */
  function cardSteps(n, steps) {
    steps = Number(steps);
    if (!n || !(steps > 0) || !n.querySelector) return;
    var word = steps + (steps === 1 ? " step" : " steps");
    var t = n.querySelector(".rc-time");
    if (t) { t.textContent = t.textContent + ", " + word; return; }
    var head = n.querySelector(".rc-head");
    if (head) head.appendChild(h("span", { cls: "rc-time", text: word }));
  }
  /* returns true when the card became the "Could not reach the model" card (firstrun.js); the caller then adds nothing else */
  function addRunCard(c, failed, runId, steps, info) {
    var n = window.TrigamiNotifyUI ? window.TrigamiNotifyUI.card(c) : null;
    cardSteps(n, steps);
    if (n && runId && /^[A-Za-z0-9_-]{1,64}$/.test(String(runId))) n.setAttribute("data-run", String(runId));   /* build 69 (C1): a card loaded from history carries its run id too */
    var FR = window.TrigamiFirstRun;
    if (n && info && FR && FR.renderModelUnreachable && FR.renderModelUnreachable(n, info)) { pushChat(n); return true; }   /* launch build (T4, S2/U6) */
    if (n && failed && c && c.state === "failed") decorateFailedCard(n, failed);
    if (n) wisdomCardLine(n, c);
    if (n) { var pn = projectNotesLine(c); if (pn) n.appendChild(h("p", { cls: "rc-notes hint", text: pn })); }   /* build 69 (C2): which instruction files were read */
    if (n) wisdomRunList(n, runId);
    if (n) trigamiCall(TRI.cardFooter, [n, c, { api: api, h: h, toast: toast, send: send }]);
    if (n) pushChat(n);
    return false;
  }
  /* build 69 (item 67): "Used 3 lessons and 1 skill. Saved 1 lesson. 2 skills wait for your OK." under the card, with an Approve button beside a waiting count */
  function wisdomCardLine(node, c) {
    var v = wisdomLineView(c && c.wisdom);
    if (!v) return;
    var row = h("p", { cls: "rc-wisdom" }, h("span", { text: v.text }));
    if (v.waiting) row.appendChild(h("button", { type: "button", cls: "btn small", text: "Approve", attrs: { "aria-label": "Approve: open the lessons and skills that wait for your OK" }, on: { click: function () {
      if (window.TrigamiWisdom) window.TrigamiWisdom.wantTab("waiting");
      showScreen("wisdom");
    } } }));
    node.appendChild(row);
  }

  /* build 67 (proposal 11): the Failed summary carries one plain sentence and two buttons.
     o = { status, model, task, raw }. Try again sends the same task text again as a new message in this chat (the normal send
     path); Show the error unfolds the raw error text (kept exactly as it came). */
  function decorateFailedCard(node, o) {
    var TA = window.TrigamiActivity;
    var sentence = TA && TA.failedSentence ? TA.failedSentence(o.status, modelLabel(o.model)) : "Stopped before the task was finished.";
    var head = node.querySelector(".rc-head");
    var why = h("p", { cls: "rc-why", text: sentence });
    if (head && head.nextSibling) node.insertBefore(why, head.nextSibling); else node.appendChild(why);
    var acts = h("div", { cls: "rc-actions" });
    var task = String(o.task || "").trim();
    if (task) {
      var again = h("button", { type: "button", cls: "btn primary small rc-again", text: "Try again", on: { click: function () {
        again.disabled = true;
        send(task);
      } } });
      acts.appendChild(again);
    }
    var raw = String(o.raw || "").trim();
    if (raw) {
      var pre = h("pre", { cls: "out rc-raw", text: clip(raw, 6000) });
      pre.hidden = true;
      var show = h("button", { type: "button", cls: "btn small rc-show-error", text: "Show the error", attrs: { "aria-expanded": "false" }, on: { click: function () {
        pre.hidden = !pre.hidden;
        show.textContent = pre.hidden ? "Show the error" : "Hide the error";
        show.setAttribute("aria-expanded", pre.hidden ? "false" : "true");
      } } });
      acts.appendChild(show);
      node.appendChild(acts); node.appendChild(pre);
    } else node.appendChild(acts);
  }
  /* build 44: the person is looking at this chat, so its unread dot goes away */
  function markSeen(id) {
    if (!id) return Promise.resolve();
    return api("POST", "/api/chats/" + encodeURIComponent(id) + "/seen", {}).then(function () { return loadRecents(); }).catch(function () { /* a convenience */ });
  }

  function openChat(id) {
    if (S.running && id && id === S.runChat) return Promise.resolve(showRunChat());
    return api("POST", "/api/chats/" + encodeURIComponent(id) + "/open", {}).then(function (rec) {
      renderTranscript(rec);
      markSeen(rec && rec.id ? rec.id : id);
      return showScreen("chat", { quiet: true });
    }).then(function () { $("#task-input").focus(); }).catch(fail);
  }

  /* the list of the active project's chats (Recents in the sidebar, the phone dialog, a project page) */
  function loadRecents() {
    return api("GET", "/api/chats").then(function (r) {
      S.chats = r.chats || [];
      var ul = clear($("#recents-list"));
      S.chats.slice(0, 12).forEach(function (c) { ul.appendChild(chatRow(c, { recent: true })); });
      $("#recents-empty").hidden = S.chats.length > 0;
      $("#recents-head-name").textContent = (S.st && S.st.project && S.st.project.name) || "";
      var cur = S.chats.filter(function (c) { return c.id === r.current; })[0];
      setChatBar(cur || null);  /* a chat with no saved task yet has no title bar */
      return S.chats;
    }).catch(function () { /* the list is a convenience; the chat still works */ });
  }

  function renameChatDialog(c, done) {
    var input = h("input", { type: "text", id: "rn-title", value: c.title, maxLength: 120 });
    var err = h("p", { cls: "status-bad", attrs: { role: "alert" } });
    var rec;
    function save() {
      api("PUT", "/api/chats/" + encodeURIComponent(c.id), { title: input.value }).then(function () { closeDialog(rec); toast("Chat renamed"); return done && done(); }).catch(function (e) { err.textContent = e.message; });
    }
    input.addEventListener("keydown", function (e) { if (e.key === "Enter") { e.preventDefault(); save(); } });
    rec = openDialog({ title: "Rename chat", cls: "narrow", body: h("div", null, h("div", { cls: "field" }, h("label", { cls: "lab", for: "rn-title", text: "Chat name" }), input), err),
      foot: h("div", { cls: "dialog-foot" }, h("button", { type: "button", cls: "btn", text: "Cancel", on: { click: function () { closeDialog(rec); } } }), h("button", { type: "button", cls: "btn primary", text: "Save", on: { click: save } })),
      focus: function () { input.select(); return input; } });
  }

  function deleteChat(c, done) {
    return askConfirm({ title: "Delete this chat?", message: "“" + clip(c.title, 80) + "” will be removed from the list. Your project folder and its files are not touched.", confirmLabel: "Delete chat", danger: true }).then(function (ok) {
      if (!ok) return;
      return api("DELETE", "/api/chats/" + encodeURIComponent(c.id)).then(function () {
        toast("Chat deleted");
        if (S.chatId === c.id) resetChatView();
        loadRecents();
        return done && done();
      }).catch(fail);
    });
  }

  function chatRow(c, o) {
    o = o || {};
    var after = function () { if (S.screen === "projects" && S.projView) renderProjects(); };
    var act = function (kind, svgPath, label, fn) {
      return h("button", { type: "button", cls: "recent-act " + kind, attrs: { "aria-label": label + ": " + c.title, title: label }, on: { click: function (e) { e.stopPropagation(); fn(); } } }, icon(svgPath));
    };
    var open = h("button", { type: "button", cls: "recent-open", title: c.title, on: { click: function () { var d = $("#chats-dlg"); if (d) closeAllChatsDialog(); openChat(c.id); } } },
      h("span", { cls: "recent-title" }, c.unread ? h("span", { cls: "unread-dot", attrs: { role: "img", "aria-label": "Unread" }, title: "Unread" }) : null, c.title),
      c.working ? h("span", { cls: "chip working", text: "Working" }) : (c.needs_you ? h("span", { cls: "chip needs-you", text: "Done, needs you" }) : null),
      o.big ? h("span", { cls: "recent-sub", text: fmtAgo(c.updated) + " · " + c.turns + (c.turns === 1 ? " task" : " tasks") }) : null);
    var li = h("div", { cls: "recent" + (o.big ? " big" : "") + (c.id === S.chatId ? " current" : ""), attrs: { "data-id": c.id } }, open,
      act("ra-rename", PENCIL_ICO, "Rename chat", function () { renameChatDialog(c, function () { return loadRecents().then(after); }); }),
      act("ra-delete", TRASH_ICO, "Delete chat", function () { deleteChat(c, after); }));
    if (c.id === S.chatId) open.setAttribute("aria-current", "true");
    return li;
  }

  var chatsDlg = null;
  function closeAllChatsDialog() { if (chatsDlg) closeDialog(chatsDlg); chatsDlg = null; }
  function openChatsDialog() {
    var body = h("div", null);
    var list = h("div", { cls: "list", id: "chats-dlg" });
    body.appendChild(h("div", { cls: "row" }, h("button", { type: "button", cls: "btn primary", text: "New chat", on: { click: function () { closeAllChatsDialog(); newChat().then(function () { $("#task-input").focus(); }).catch(function () {}); } } })));
    body.appendChild(list);
    (S.chats || []).forEach(function (c) { list.appendChild(chatRow(c, { big: true })); });
    if (!(S.chats || []).length) list.appendChild(h("p", { cls: "hint", text: "No saved chats in this project yet." }));
    chatsDlg = openDialog({ title: "Chats in " + ((S.st && S.st.project && S.st.project.name) || "this project"), body: body, cls: "narrow", onClose: function () { chatsDlg = null; } });
  }

  /* ================= empty state ================= */
  var SUGGESTIONS = [
    { label: "Explain this project", text: "Look through the files in this folder and explain what this project does and how it is organized." },
    { label: "Find a bug", text: "Help me track down a bug. I will describe what goes wrong. Read the relevant code first and explain the likely cause before you change anything." },
    { label: "Add tests", text: "Look at the code in this folder, tell me which parts have no tests, and write tests for the most important one." }
  ];

  function greeting() {
    var hr = new Date().getHours();
    return hr < 5 ? "Working late" : hr < 12 ? "Good morning" : hr < 18 ? "Good afternoon" : "Good evening";
  }

  function showEmpty() {
    var log = chatLog();
    var old = log.querySelector(".chat-empty");
    if (old) log.removeChild(old);  /* rebuilt each time so it follows the latest state */
    if (S.running || S.msgCount) {
      firstRunBar(false);
      if (S.running && !S.msgCount) {
        log.appendChild(h("div", { cls: "chat-empty chat-in-progress" }, runOverview(true)));
        paintRunOverview();
      }
      return;
    }
    var st = S.st || {};
    var hasModel = (st.models || []).length > 0;
    var proj = st.project ? st.project.name : "";
    var W0 = window.TrigamiWelcome ? window.TrigamiWelcome.steps(st, S.health) : null;
    var ready = W0 ? W0.ready : hasModel;
    /* the checklist stays (with its Try it block) until all three steps are done and a first run has finished */
    var showList = !!W0 && !(W0.allDone && st.last_run);
    var box = h("div", { cls: "chat-empty" },
      h("img", { cls: "empty-mark", src: "/logo-mark-128.png", alt: "", width: 56, height: 56 }),
      h("p", { cls: "greet", text: greeting() + "." }),
      h("p", { cls: "greet-sub", text: ready ? (proj ? "What should we work on in " + proj + "?" : "What should we work on?") : "Three quick steps and you are ready." }));
    if (showList) {
      box.appendChild(setupChecklist(function () { showEmpty(); }, null));
    } else if (hasModel) {
      var chips = h("div", { cls: "chips", attrs: { role: "group", "aria-label": "Ideas to start with" } });
      SUGGESTIONS.forEach(function (s) {
        chips.appendChild(h("button", { type: "button", cls: "chip-btn", text: s.label, attrs: { title: s.text }, on: { click: function () {
          var ta = $("#task-input"); ta.value = s.text; autosize(); ta.focus(); ta.setSelectionRange(ta.value.length, ta.value.length);
        } } }));
      });
      box.appendChild(chips);
      box.appendChild(h("p", { cls: "hint", text: "These only fill the box below. Nothing runs until you press Send." }));
      box.appendChild(h("button", { type: "button", cls: "link", text: "See your rig: the model, engine and harness in use", on: { click: function () { showScreen("models", { view: "rig" }); } } }));
    } else {
      box.appendChild(h("p", { cls: "hint", text: "Trigami can look at this computer and suggest a model that fits. It only reads your hardware." }));
      box.appendChild(h("div", { cls: "row center" },
        h("button", { type: "button", cls: "btn primary", text: "Find a model for this PC", on: { click: function () { showScreen("models", { view: "find" }); } } }),
        h("button", { type: "button", cls: "btn", text: "Add one by hand", on: { click: function () { showScreen("models"); } } })));
    }
    log.appendChild(box);
    firstRunBar(showList);
  }

  function stick(log) { return log.scrollHeight - log.scrollTop - log.clientHeight < 80; }

  function pushChat(node) {
    var log = chatLog();
    var empty = log.querySelector(".chat-empty"); if (empty) log.removeChild(empty);
    firstRunBar(false);
    var follow = stick(log);
    log.appendChild(node);
    S.msgCount++;
    updatePreview();
    while (log.children.length > 600) log.removeChild(log.firstChild);
    if (follow) log.scrollTop = log.scrollHeight;
  }

  /* Assistant text is Markdown (markdown.js builds DOM nodes only, never markup from the text).
     The user's own messages and system lines stay plain text. */
  function paintMd(msg, text) {
    var box = msg.querySelector(".md");
    if (!box) return;
    clear(box);
    if (window.TrigamiMarkdown) {
      try { box.appendChild(window.TrigamiMarkdown.render(String(text))); return; } catch (e) { clear(box); }
    }
    box.textContent = String(text);   /* renderer missing or failed: show the text as it is */
  }

  /* thumbnails inside a chat bubble: pictures just sent (urls) or the "[picture: path]" notes of a saved turn (paths) */
  function picStrip(urls) {
    if (!urls || !urls.length) return null;
    return h("div", { cls: "msg-pics" }, urls.map(function (u) {
      var img = h("img", { src: u, alt: "A picture you sent", loading: "lazy" });
      img.addEventListener("error", function () { if (img.parentNode) img.parentNode.removeChild(img); });
      return img;
    }));
  }
  function addMsg(kind, text, who, pics) {
    var md = kind === "assistant";
    if (kind === "user" && /\[picture: /.test(String(text))) {
      var pn = picNotes(text); text = pn.text;
      if (!pics || !pics.length) pics = pn.paths.map(picUrl);
    }
    var n = h("div", { cls: "msg " + kind },
      who ? h("span", { cls: "who" + (/^Answered by/.test(who) ? " fb" : ""), text: who }) : null,
      md ? h("div", { cls: "md" }) : document.createTextNode(String(text)),
      kind === "user" ? picStrip(pics) : null);
    if (md) paintMd(n, text);
    pushChat(n);
    return n;
  }

  /* A constrained model's reply text is a JSON tool envelope; the tool card shows the call, so it never prints as prose. */
  function visibleText(t, envelope) {
    var A = window.TrigamiActivity;
    /* Build 44: the run-card block at the end of an answer is shown as the card, never as text (also while it streams). */
    t = String(t == null ? "" : t).replace(/(^|\n)[ \t]*```[ \t]*trigami-card[ \t]*(\r?\n[\s\S]*?(\r?\n[ \t]*```[ \t]*(?=\r?\n|$)|$)|$)/i, "");
    return A ? A.hideEnvelopes(t, envelope) : { text: t.trim(), hidden: false };
  }

  /* Streaming: deltas pile up in S.streamText and the message is repainted at most every 100 ms. */
  var STREAM_MS = 100;
  function paintStream() {
    S.streamTimer = 0;
    var m = S.streamMsg;
    if (!m || !m.parentNode) return;
    S.streamLast = Date.now();
    var log = chatLog(), follow = stick(log);
    paintMd(m, visibleText(S.streamText, S.streamEnv || undefined).text);
    if (follow) log.scrollTop = log.scrollHeight;
  }
  function scheduleStream() {
    if (S.streamTimer) return;
    S.streamTimer = setTimeout(paintStream, Math.max(0, STREAM_MS - (Date.now() - S.streamLast)));
  }
  function endStream(msg, finalText) {
    if (S.streamTimer) { clearTimeout(S.streamTimer); S.streamTimer = 0; }
    if (!msg) return;
    if (msg.parentNode && finalText != null) paintMd(msg, finalText);
    msg.classList.remove("streaming");
    msg.removeAttribute("aria-busy");
  }
  /* A reconnect may skip the previous run's end. Keep its partial answer separate. */
  function finishPartialReply() {
    endStream(S.streamMsg, S.streamMsg ? visibleText(S.streamText, S.streamEnv || undefined).text : null);
    S.streamMsg = null; S.streamText = ""; S.streamEnv = false;
  }

  /* ================= plan and context ================= */
  function normPlan(p) {
    if (!p) return { steps: [], done: 0, total: 0 };
    var steps = Array.isArray(p) ? p : (p.steps || p.plan || []);
    steps = steps.map(function (s) {
      if (typeof s === "string") return { text: s, done: false };
      return { text: String(pick(s, ["text", "step", "title", "description"])), done: !!(s.done || s.status === "done" || s.status === "completed") };
    });
    var done = steps.filter(function (s) { return s.done; }).length;
    var act = !Array.isArray(p) && Number(p.active) >= 0 ? Math.floor(Number(p.active)) : -1;   /* build 88: the open step the work is on (-1: the first open one) */
    return { steps: steps, done: done, total: steps.length, active: act };
  }
  /* build 88: the step shown as current: the one the work is on when the server named it (and it is still open), else the first open step; -1 when all are done */
  function planCur(plan) {
    var st = (plan && plan.steps) || [];
    if (plan && plan.active >= 0 && plan.active < st.length && !st[plan.active].done) return plan.active;
    for (var i = 0; i < st.length; i++) if (!st[i].done) return i;
    return -1;
  }

  /* ---- jobs (build 27): a long goal as milestones; the Job block sits above the plan ---- */
  var JOB_WORDS = { planning: "Planning", running: "Running", waiting: "Waiting for you", done: "Done", failed: "Failed", stopped: "Stopped" };
  var JOB_LIVE = { planning: true, running: true, waiting: true };
  var TURN_WORDS = { waiting: "waiting", running: "working", done: "done", skipped: "skipped" };   /* build 127: a team job's turns */
  function jobSpent(j) {
    var s = j.spent || {}, c = j.caps || {}, lim = j.limits || {};   /* build 79: the limits a job has earned, else its own caps */
    var maxSteps = lim.steps || c.max_total_steps, maxMin = lim.minutes || c.max_minutes;
    var parts = [];
    if (maxSteps) parts.push((s.steps || 0) + " of " + maxSteps + " steps");
    if (maxMin) parts.push(Math.round(s.minutes || 0) + " of " + Math.round(maxMin) + " minutes");
    return parts.join(", ");
  }
  function jobBlock(j) {
    var ms = j.milestones || [];
    var passed = ms.filter(function (m) { return m.state === "passed"; }).length;
    var live = !!JOB_LIVE[j.state];
    var box = h("div", { cls: "job-block", attrs: { role: "group", "aria-label": "Job" } });
    box.appendChild(h("div", { cls: "plan-head" }, h("span", { text: "Job" }), h("span", { cls: "plan-count", text: passed + "/" + ms.length }),
      h("span", { cls: "job-state", text: JOB_WORDS[j.state] || j.state })));
    if (j.goal) box.appendChild(h("div", { cls: "job-goal", text: j.goal }));
    if (j.turns && j.turns.length) {
      var turns = h("div", { cls: "job-turns", attrs: { role: "list", "aria-label": "Turns" } });   /* not a ul: the plan's check boxes are for steps */
      j.turns.forEach(function (t) {
        turns.appendChild(h("div", { cls: "job-turn " + t.state, attrs: { role: "listitem" } },
          h("span", { text: t.name + ": " + t.label }), h("span", { cls: "job-tag", text: TURN_WORDS[t.state] || t.state })));
      });
      box.appendChild(turns);
    }
    box.appendChild(h("div", { cls: "meters meters-host job-meters", hidden: true }));
    var ol = h("ol", { cls: "job-ms" });
    ms.forEach(function (m, i) {
      var cls = m.state === "passed" ? "done" : (m.state === "failed" || m.state === "not_fixed" ? "failed" : (m.state === "running" ? "running" : ""));
      var li = h("li", { cls: cls }, h("span", { text: m.title }));
      var tag = String(m.state).replace("_", " ") + (m.tries ? ", " + m.tries + (m.tries === 1 ? " try" : " tries") : "");
      li.appendChild(h("span", { cls: "job-tag", text: tag }));
      ol.appendChild(li);
    });
    box.appendChild(ol);
    var spent = jobSpent(j);
    if (spent) box.appendChild(h("div", { cls: "job-spent", text: spent }));
    if (j.growth && typeof j.growth.note === "string" && j.growth.note) box.appendChild(h("div", { cls: "job-grew hint", text: j.growth.note }));   /* build 79: plain text, never HTML */
    if (j.reason && !live) box.appendChild(h("div", { cls: "job-reason", text: j.reason }));
    var acts = h("div", { cls: "job-actions" });
    if (j.state === "waiting" && j.live !== false) acts.appendChild(h("button", { type: "button", cls: "btn small primary", text: "Continue", attrs: { "data-job": "continue" }, on: { click: function () {
      api("POST", "/api/run", { task: "continue" }).catch(fail);
    } } }));
    if (live) acts.appendChild(h("button", { type: "button", cls: "btn small", text: "Stop", attrs: { "data-job": "stop" }, on: { click: function () {
      api("POST", "/api/job/stop").catch(fail);
    } } }));
    else if (j.state === "stopped" || j.state === "failed") acts.appendChild(h("button", { type: "button", cls: "btn small primary", text: "Resume", attrs: { "data-job": "resume" }, on: { click: function () {
      api("POST", "/api/job/resume").then(function () { toast("Job resumed"); }).catch(fail);
    } } }));
    if (acts.firstChild) box.appendChild(acts);
    return box;
  }
  function setJob(j) {
    S.job = j && j.state ? j : null;
    updatePreview();
    setPlan(S.plan);
    renderMeters();
  }
  function loadJob() {
    return api("GET", "/api/job").then(setJob).catch(function () { /* no job panel is better than an error toast */ });
  }

  var PLANUI = { open: false, rerender: null, foldOpen: null };
  /* build 67: does this plan belong to the chat on screen? (a new chat has no id until its first turn is saved: it is "here" while its run goes) */
  function planHere(chat, running) {
    if (!chat) return !S.chatId || !!running;
    return chat === S.chatId || (!S.chatId && !!running && chat === S.runChat && chat !== S.leftChat);
  }
  /* build 88: the plan sheet scrolls inside its own box on a short screen; keep the open step in view (about a third down the box). */
  function plShowCurrent(ps) {
    var cur = ps && (ps.querySelector("li.current") || ps.querySelector("li:not(.done)"));
    if (!cur || ps.scrollHeight <= ps.clientHeight) return;
    var top = cur.getBoundingClientRect().top - ps.getBoundingClientRect().top + ps.scrollTop;
    ps.scrollTop = Math.max(0, Math.round(top - ps.clientHeight / 3));
  }
  function setPlan(p) {
    var plan = normPlan(p);
    S.plan = plan;
    var lg0 = chatLog(), wasStuck = !!lg0 && stick(lg0);   /* build 89: the plan box changing height must not leave the last chat line half hidden */
    var adv = $("#plan-adv"); clear(adv);
    var keepScroll = ($("#plan-simple") || {}).scrollTop || 0;   /* build 88: the plan sheet scrolls inside its own box; a rebuild keeps the place */
    if (S.job) adv.appendChild(jobBlock(S.job));
    if (window.TrigamiActivity) {
      var host = h("div", { cls: "plan-compact-host" });
      PLANUI.rerender = function () { setPlan(S.plan); };
      window.TrigamiActivity.renderChecklist(host, plan, document, PLANUI);
      adv.appendChild(host);
    }
    ["#plan-simple"].forEach(function (sel) {
      var box = $(sel); clear(box);
      if (S.job) box.appendChild(jobBlock(S.job));
      if (!plan.total) return;
      var bar = h("div", { cls: "plan-bar", attrs: { role: "progressbar", "aria-valuemin": "0", "aria-valuemax": String(plan.total), "aria-valuenow": String(plan.done), "aria-label": "Plan progress" } }, h("span"));
      bar.firstChild.style.width = Math.round(100 * plan.done / plan.total) + "%";
      var ol = h("ol");
      var curIx = planCur(plan);   /* build 88: the step the work is on; the boxes stay as the model set them */
      plan.steps.forEach(function (s, ix) { ol.appendChild(h("li", { cls: (s.done ? "done" : "") + (ix === curIx ? (s.done ? "" : "current") : ""), text: s.text })); });
      /* build 69 (C4): on a phone the plan is one line ("Plan: step 1 of 2: ...") that opens on tap; wider screens show it open */
      var cur = curIx >= 0 ? plan.steps[curIx] : null;
      var behind = [];   /* open steps before the one being worked on: said plainly, never ticked for the model */
      for (var bi = 0; bi < curIx; bi++) if (!plan.steps[bi].done) behind.push(bi + 1);
      /* build 89: the header is "Plan: step N of M (not ticked yet: ...)" first, then the step text, so the note is never the part that gets cut off */
      var lead = "Plan: " + (cur ? "step " + (curIx + 1) + " of " + plan.total + (behind.length ? " (not ticked yet: " + behind.join(", ") + ")" : "") : "all " + plan.total + " steps done");
      var fold = h("details", { cls: "plan-fold" });
      var phone = !!(window.matchMedia && window.matchMedia("(max-width: 720px)").matches);
      fold.open = PLANUI.foldOpen == null ? !phone : PLANUI.foldOpen;
      var foldStuck = false;
      fold.addEventListener("click", function () { var lg1 = chatLog(); foldStuck = !!lg1 && stick(lg1); });   /* before the sheet opens or closes */
      fold.addEventListener("toggle", function () { PLANUI.foldOpen = fold.open; if (fold.open) plShowCurrent($("#plan-simple")); var lg2 = chatLog(); if (foldStuck && lg2) lg2.scrollTop = lg2.scrollHeight; foldStuck = false; });
      fold.appendChild(h("summary", { cls: "plan-fold-line" }, h("span", { cls: "plan-fold-lead", text: lead }), cur ? h("span", { cls: "plan-fold-step", text: ": " + cur.text }) : null));
      fold.appendChild(h("div", { cls: "plan-head" }, h("span", { text: "Plan" }), h("span", { cls: "plan-count", text: plan.done + "/" + plan.total })));
      fold.appendChild(bar);
      fold.appendChild(ol);
      box.appendChild(fold);
    });
    lfDecoratePlan();
    renderMeters();
    var ps = $("#plan-simple");
    if (ps) {
      var cur = ps.querySelector("li.current") || ps.querySelector("li:not(.done)");
      if (PLANUI.lastDone !== plan.done && cur) plShowCurrent(ps);   /* a step finished: show the open one */
      else if (keepScroll) ps.scrollTop = keepScroll;
      PLANUI.lastDone = plan.done;
    }
    var lg3 = chatLog(); if (wasStuck && lg3) lg3.scrollTop = lg3.scrollHeight;
  }

  /* ---- wake the model early (wake.js): the Chat page is open and visible, or the person is typing ---- */
  var WAKER = null;
  function wakeEarly(reason) {
    // In opt-in mode, skip speculative loads in a fresh composer, including the first keystroke.
    // Sending still goes through the normal runner, which warms the selected engine after validation.
    if (!window.TrigamiWake || !S.st) return;
    if (reason === "select" && S.running) return;   /* build 121: the run keeps its model; the next one is loaded when its message goes out */
    if (reason !== "select" && localPreviews && (!S.st || freshComposer()) && window.TrigamiTopSearch &&
        window.TrigamiTopSearch.mayPreview && window.TrigamiTopSearch.mayPreview($("#task-input").value)) return;
    if (!WAKER) {
      WAKER = window.TrigamiWake.create({
        post: function (select) { return api("POST", "/api/model/wake", select ? { model: pickedModel(), select: true } : { model: pickedModel() }); },
        get: function () { return api("GET", "/api/model/wake?model=" + encodeURIComponent(pickedModel())); },
        isVisible: function () { return document.visibilityState !== "hidden"; },
        isChat: function () { return S.screen === "chat"; },
        picks: function () { return ((S.st && S.st.models) || []).some(function (m) { return m.name === pickedModel() && m.remote; }); },
        setText: function (t) { var b = document.getElementById("wake-state"); if (b) { b.textContent = t; b.hidden = !t; } },
        onReady: function () { refreshModelState(); },   /* build 66: the model picker shows the new state */
        now: function () { return Date.now(); },
        later: function (fn, ms) { return setTimeout(fn, ms); },
        cancel: function (hd) { clearTimeout(hd); }
      });
    }
    WAKER.poke(reason);
  }

  /* ---- speed gauge and context meter (meters.js): one in the chat header, one in the job block ---- */
  var METER = { gauge: window.TrigamiMeters ? window.TrigamiMeters.createGauge() : null, ctx: null };
  function resetRunMetrics() {
    LF.since = LF.skew = 0;
    LF.live = null;
    LIVE.model = "";
    LIVE.thinkChars = 0;
    progReset();
    METER.ctx = null;
    if (METER.gauge) METER.gauge = window.TrigamiMeters.createGauge();
    renderMeters();
  }
  function renderMeters() {
    var M = window.TrigamiMeters;
    if (!M || !METER.gauge) return;
    METER.lastPaint = Date.now();
    var gv = METER.gauge.view(METER.lastPaint), cv = M.contextView(METER.ctx);
    document.querySelectorAll(".meters-host").forEach(function (host) { M.render(host, gv, cv, document); });
    plSeparate();
    if (CTXUI) CTXUI.refresh();
    paintRunOverview(gv, cv);
  }
  /* build 61: click the context bar for the breakdown and "Compact now" (ctxbreakdown.js); /compact does the same */
  var CTXUI = window.TrigamiCtx ? window.TrigamiCtx.mount({
    getEvent: function () { return METER.ctx; },
    getState: function () { return { running: S.running }; },
    compact: function () { return api("POST", "/api/compact", {}).then(function (r) { if (r && r.already) toast("Already compacting at the next step"); }, function (e) { if (CTXUI) CTXUI.setPending(false); fail(e); }); }
  }) : null;
  function compactNow() {
    if (!S.running) { toast("Compact works while a task is running. Each new task starts from a short summary of the chat anyway."); return; }
    if (CTXUI) CTXUI.setPending(true);
    api("POST", "/api/compact", {}).then(function (r) { toast(r && r.already ? "Already compacting at the next step" : "Compacting at the next step"); }, function (e) { if (CTXUI) CTXUI.setPending(false); fail(e); });
  }
  setInterval(function () { if (S.running) renderMeters(); }, 500);

  /* build 81 (1.18.0): "Project 4.2M tokens" next to the context meter, and its breakdown panel (projtokens.js). The chips are siblings of the
     meters hosts (those are rebuilt and hidden every half second): #sl-tokens in the Clean layout's status line, #chat-tokens in the Classic header. */
  var PT = window.TrigamiProjTokens ? window.TrigamiProjTokens.mount({
    chips: [$("#chat-tokens"), $("#sl-tokens")].filter(Boolean),
    api: api,
    getProject: function () { var p = S.st && S.st.project; return p && p.id ? { id: p.id, name: p.name || "" } : null; },
    isRunning: function () { return !!S.running; },
    isVisible: function () { return document.visibilityState !== "hidden"; },
    closeOther: function () { if (CTXUI) CTXUI.close(); },
    openUsage: function () { openProjectUsage(); }
  }) : null;
  /* the Activity screen has no per-project filter, so "Open full usage" shows this month grouped by project */
  function openProjectUsage() {
    if (window.TrigamiUsage && window.TrigamiUsage.setView) window.TrigamiUsage.setView({ period: "month", slice: "project" });
    showScreen("activity");
  }

  /* ================= tool calls ================= */
  function summarizeCall(name, args, output) {
    if (args == null) return "";
    if (typeof args === "string") return clip(args, 90);
    var v = pick(args, ["path", "file", "filename", "url", "command", "cmd", "query", "text"]);
    var base = clip(typeof v === "string" ? v : pretty(v), 90);
    /* build 85 (item 233): an edit, or a write that replaced a file, shows its size in lines ("game.py +10 -15") */
    if ((name === "edit_file" || name === "write_file" || name === "remote_edit_file") && args.append !== true && window.TrigamiActivity && window.TrigamiActivity.editSizes) {
      var sz = window.TrigamiActivity.editSizes(output);
      if (sz) return base + " +" + sz.add + " -" + sz.rem;
    }
    return base;
  }
  /* build 85 (item 233): lines added and removed per file in this run, for the finished card's file list */
  function noteFileDelta(name, args, output) {
    if ((name !== "edit_file" && name !== "write_file") || !args || typeof args.path !== "string" || args.append === true) return;
    var sz = window.TrigamiActivity && window.TrigamiActivity.editSizes ? window.TrigamiActivity.editSizes(output) : null;
    if (!sz) return;
    var cur = S.fileDelta[args.path] || (S.fileDelta[args.path] = { add: 0, rem: 0 });
    cur.add += sz.add; cur.rem += sz.rem;
  }
  function statusClass(status) {
    var s = String(status || "").toLowerCase();
    if (/den|error|fail|block|refus|cancel|timeout|reject/.test(s)) return "bad";
    if (/start|run|pend|wait|progress|call/.test(s) && !/done/.test(s)) return "run";
    return "ok";
  }
  function statusWord(status) {
    var s = String(status || "").toLowerCase();
    if (!s) return "";
    return s.replace(/_/g, " ");
  }

  function renderDiff(diff) {
    if (!diff) return null;
    var text = typeof diff === "string" ? diff : (diff.unified || "");
    var wrap = h("div", { cls: "diff-wrap" });
    var box = h("div", { cls: "diff", attrs: { role: "group", "aria-label": "Changes to the file" } });
    if (text) {
      text.split("\n").forEach(function (ln) {
        var c = "diff-line";
        if (ln.indexOf("@@") === 0) c += " hunk";
        else if (ln.charAt(0) === "+" && ln.indexOf("+++") !== 0) c += " add";
        else if (ln.charAt(0) === "-" && ln.indexOf("---") !== 0) c += " del";
        box.appendChild(h("span", { cls: c, text: ln || " " }));
      });
      wrap.appendChild(box);
    }
    if (typeof diff === "object") {
      var meta = [];
      if (diff.path) meta.push(diff.path);
      if (diff.old_exists === false) meta.push("new file");
      if (diff.old_size != null) meta.push("was " + diff.old_size + " bytes");
      if (diff.new_size != null) meta.push("will be " + diff.new_size + " bytes");
      if (!text) meta.push("(preview not shown for this file)");
      wrap.appendChild(h("div", { cls: "diff-meta", text: meta.join(", ") }));
    }
    return wrap;
  }

  function plainToolName(name, refused, args, out) { return window.TrigamiActivity && window.TrigamiActivity.plainTool ? window.TrigamiActivity.plainTool(name, refused, args, out) : String(name); }

  /* build 69 (C2): in the clean layout the steps of one stretch of work are one collapsed line in the conversation ("Ran 2 commands, 1 failed"). Classic keeps one line per step. */
  var STEPS = { grp: null };
  function makeStepGroup() {
    var model = stepGroup();
    var body = h("div", { cls: "steps-body" });
    var sum = h("summary", { text: model.label() });
    var node = h("details", { cls: "steps-group", attrs: { "data-steps": "1" } }, sum, body);
    node.addEventListener("toggle", function () { if (node.open !== model.isOpen()) model.toggle(); });
    body.appendChild(h("button", { type: "button", cls: "btn small ghost steps-open", text: "Open steps and details", on: { click: function () { setPanel(true, true); setSection("steps", true); } } }));
    return { model: model, node: node, body: body, sum: sum };
  }
  function stepsRefresh(g) {
    g.sum.textContent = g.model.label();
    if (g.model.failed()) g.node.setAttribute("data-failed", "1"); else g.node.removeAttribute("data-failed");
  }
  function pushStep(rec) {
    if (currentLayout() !== "clean") { pushChat(rec.line); return; }
    var log = chatLog();
    var g = STEPS.grp;
    if (!g || log.lastElementChild !== g.node) {
      g = STEPS.grp = makeStepGroup();
      pushChat(g.node);
    }
    g.body.insertBefore(rec.line, g.body.lastChild);   /* the "Open steps and details" button stays last */
    rec.group = g; rec.gi = g.model.add(rec.name, "run");
    stepsRefresh(g);
  }
  function stepUpdate(rec) {
    if (!rec.group) return;
    rec.group.model.set(rec.gi, rec.cls);
    stepsRefresh(rec.group);
  }
  /* a finished turn loaded from history: one collapsed line */
  function historyStepGroup(names, paths) {   /* build 76 (item 167): `paths` is parallel to names; a file call shows its path as a tooltip */
    var g = makeStepGroup();
    names.forEach(function (n, k) { var i = g.model.add(n, "ok"); void i; var fp = paths && typeof paths[k] === "string" ? paths[k] : ""; g.body.insertBefore(h("div", { cls: "toolline", title: fp ? n + " " + fp : n }, h("span", { cls: "dot ok" }), h("span", { text: plainToolName(n) }), h("span", { cls: "raw-name", text: n })), g.body.lastChild); });
    stepsRefresh(g);
    return g.node;
  }

  function toolEvent(d) {
    d = d || {};
    var name = String(d.name || d.tool || "tool");
    var status = String(d.status || "");
    var key = d.id || d.call_id || null;
    var rec = key ? S.tools[key] : null;
    var running = statusClass(status) === "run";
    if (!rec && !running) {
      // a result without a start: attach to the latest running call of the same tool
      for (var i = S.toolOrder.length - 1; i >= 0; i--) {
        var r = S.tools[S.toolOrder[i]];
        if (r && r.name === name && r.cls === "run") { rec = r; break; }
      }
    }
    if (!rec) {
      rec = { key: key || ("t" + (++uid)), name: name };
      S.tools[rec.key] = rec; S.toolOrder.push(rec.key);
      rec.dot = h("span", { cls: "dot run" });
      rec.state = h("span", { text: "" });
      rec.line = h("div", { cls: "toolline", title: name }, rec.dot, rec.nameEl = h("strong", { text: plainToolName(name) }), h("span", { cls: "raw-name", text: name }), rec.sum = h("code"), rec.state);   /* build 67: plain words; the raw name is the tooltip and shows in the Detailed view */
      pushStep(rec);
      rec.card = h("details", { cls: "card" });
      rec.cdot = h("span", { cls: "dot run" });
      rec.csum = h("code");
      rec.cbody = h("div", { cls: "card-body" });
      rec.card.appendChild(h("summary", null, rec.cdot, h("strong", { text: name }), rec.csum));
      rec.card.appendChild(rec.cbody);
      var act = $("#activity");
      act.appendChild(rec.card);
      while (act.children.length > 300) act.removeChild(act.firstChild);
      while (S.toolOrder.length > 300) delete S.tools[S.toolOrder.shift()];
      rec.details = S.pendingDetails.splice(0);      /* constrain and gate lines that came just before this step */
      var grp = currentGroup();
      rec.sline = SLOG ? SLOG.addLine(grp.key, grp.title, { name: name, status: status }) : null;
      trimSimple();
    }
    rec.status = status;
    if (d.image) rec.image = d.image;
    if (d.args !== undefined && d.args !== null) rec.args = d.args;
    if (d.output !== undefined && d.output !== null) rec.output = d.output;
    if (d.diff) rec.diff = d.diff;
    rec.cls = window.TrigamiActivity && window.TrigamiActivity.notHere && window.TrigamiActivity.notHere(status, rec.output) ? "bad" : statusClass(status);
    if (rec.nameEl) rec.nameEl.textContent = plainToolName(name, rec.cls === "bad", rec.args, rec.output);   /* a refused or failed step reads "Wanted to run a command" */
    if (rec.cls !== "run" && !rec.deltaNoted) { rec.deltaNoted = true; if (rec.cls === "ok") noteFileDelta(name, rec.args, rec.output); }
    var s = summarizeCall(name, rec.args, rec.output);
    var far = /^remote_/.test(name) && window.TrigamiActivity && window.TrigamiActivity.machineOf ? window.TrigamiActivity.machineOf(rec.args, rec.output) : "";
    rec.sum.textContent = s; rec.csum.textContent = (far ? far + ": " : "") + s;   /* build 125: the card names the machine (the line does so in its words) */
    rec.state.textContent = statusWord(status);
    rec.dot.className = "dot " + (rec.recovered ? "amber" : rec.cls); rec.cdot.className = rec.dot.className;
    if (rec.cls === "bad" && !rec.fixBtn && S.liveRun && window.TrigamiWisdom) {   /* build 64: a failed step can be corrected on the spot */
      rec.fixBtn = window.TrigamiWisdom.chat.stepButton(wisdomCtx(), S.liveRun, rec.line);
      if (rec.fixBtn) rec.line.appendChild(rec.fixBtn);
    }
    if (SLOG && rec.sline) SLOG.update(rec.sline, rec);
    stepUpdate(rec);
    clear(rec.cbody);
    if (rec.details && rec.details.length) {
      rec.cbody.appendChild(h("div", { cls: "detail-line", text: rec.details.join(" \u00b7 ") }));
      rec.card.setAttribute("title", rec.details.join("\n"));
    }
    if (rec.image && safeImagePath(rec.image)) {
      var img = h("img", { cls: "thumb", attrs: { alt: "Screenshot of the page", loading: "lazy", src: "/api/project-file?path=" + encodeURIComponent(rec.image) } });
      img.addEventListener("error", function () { if (img.parentNode) img.parentNode.removeChild(img); });
      rec.cbody.appendChild(img);
    }
    if (rec.args != null) {
      rec.cbody.appendChild(h("div", { cls: "label", text: "Request" }));
      rec.cbody.appendChild(h("pre", { text: clip(pretty(rec.args), 6000) }));
    }
    var diff = rec.diff;
    if (!diff && (name === "write_file" || name === "edit_file") && S.lastDiff && rec.args && S.lastDiff.path && S.lastDiff.path === rec.args.path) diff = S.lastDiff;
    if (diff) { var dv = renderDiff(diff); if (dv) { rec.cbody.appendChild(h("div", { cls: "label", text: "Changes" })); rec.cbody.appendChild(dv); } }
    if (rec.output != null && rec.output !== "") {
      rec.cbody.appendChild(h("div", { cls: "label", text: "Result" }));
      rec.cbody.appendChild(h("pre", { text: clip(pretty(rec.output), 20000) }));
    }
    followScroll();
  }

  /* a project-relative path only: never absolute, never up the tree, never a URL */
  function safeImagePath(p) {
    p = String(p || "");
    return !!p && !/^([\\\/]|[a-zA-Z]:|[a-zA-Z][a-zA-Z0-9+.-]*:\/\/)/.test(p) && p.split(/[\\\/]/).indexOf("..") < 0;
  }

  /* ---- Simple view of the live work: one plain line per step, grouped under the plan step it belongs to ---- */
  var SLOG = null;
  /* build 74 (item 146): a slip the model recovered from (a later good write to the same file) is amber in the Detailed view too */
  function markRecovered(rec) {
    if (!rec) return;
    if (rec.dot) rec.dot.className = "dot amber";
    if (rec.cdot) rec.cdot.className = "dot amber";
  }
  function currentGroup() {
    var pl = S.plan;
    if (pl && pl.total) {
      var ci = planCur(pl);   /* build 88: the live steps group under the plan step the work is on */
      if (ci >= 0) return { key: ci + ":" + pl.steps[ci].text, title: pl.steps[ci].text };
      return { key: "after", title: "Wrapping up" };
    }
    return { key: "none", title: "" };
  }
  function trimSimple() {
    var box = $("#activity-simple");
    while (box && box.children.length > 120) box.removeChild(box.firstChild);
  }
  var LUI = { mode: "simple", follow: true, prefs: null };
  function followScroll() {
    if (!LUI.follow) return;
    var sc = $("#live-scroll");
    if (sc) sc.scrollTop = sc.scrollHeight;
  }
  function setLiveMode(mode, persist) {
    LUI.mode = mode === "detailed" ? "detailed" : "simple";
    document.body.setAttribute("data-live", LUI.mode);
    document.querySelectorAll("#live-mode .seg-mini-btn").forEach(function (b) {
      b.setAttribute("aria-pressed", b.getAttribute("data-live-mode") === LUI.mode ? "true" : "false");
    });
    if (persist && LUI.prefs) LUI.prefs.setMode(LUI.mode);
    followScroll();
  }
  function setFollow(on, persist) {
    LUI.follow = !!on;
    var b = $("#live-follow");
    if (b) b.setAttribute("aria-checked", LUI.follow ? "true" : "false");
    if (persist && LUI.prefs) LUI.prefs.setFollow(LUI.follow);
    followScroll();
  }
  function initLive() {
    var A = window.TrigamiActivity;
    if (!A) return;
    LUI.prefs = A.createPrefs((function () { try { return window.localStorage; } catch (e) { return null; } })());
    SLOG = A.createSimpleLog($("#activity-simple"), document, { onRecovered: markRecovered });
    setLiveMode(LUI.prefs.mode(), false);
    setFollow(LUI.prefs.follow(), false);
    document.querySelectorAll("#live-mode .seg-mini-btn").forEach(function (b) {
      b.addEventListener("click", function () { setLiveMode(b.getAttribute("data-live-mode"), true); });
    });
    $("#live-follow").addEventListener("click", function () { setFollow(!LUI.follow, true); });
  }

  /* `simple`: also show a line in the Simple view (true repeats the text, a string replaces it). The Detailed view gets every note. */
  function note(text, warn, simple) {
    var act = $("#activity");
    act.appendChild(h("div", { cls: "note" + (warn ? " warn" : ""), text: text }));
    while (act.children.length > 300) act.removeChild(act.firstChild);
    if (simple && SLOG) { SLOG.addNote(simple === true ? text : simple, warn); trimSimple(); }
    followScroll();
  }

  function agentEvent(p) {
    var kind = String(p.kind || ""), d = p.data;
    switch (kind) {
      case "tool": toolEvent(d); break;
      case "files_live": if (!p.run || !S.liveRun || String(p.run) === S.liveRun) lfFiles(d); break;   /* build 81: file sizes while a run works */
      case "step": if (!p.run || !S.liveRun || String(p.run) === S.liveRun) progStep(d); break;   /* build 81: "Step 142 of 150" */
      case "limit_raised": if (!p.run || !S.liveRun || String(p.run) === S.liveRun) progLimit(d); break;   /* the plain-words note comes with the "warning" event */
      case "plan": {
        var pc = S.runChat || S.chatId;
        if (pc) S.plans[pc] = d;
        if (planHere(S.runChat, S.running)) setPlan(d);   /* a plan from another chat's run is kept for that chat, not shown here */
        break;
      }
      case "plan_focus": {   /* build 88: the work moved to another open step (no checkbox changed) */
        var fc = S.runChat || S.chatId, fa = d && Number(d.active) >= 0 ? Math.floor(Number(d.active)) : -1;
        if (fc && S.plans[fc] && typeof S.plans[fc] === "object") S.plans[fc].active = fa;
        if (planHere(S.runChat, S.running) && S.plan && S.plan.total) { S.plan.active = fa; setPlan(S.plan); }
        break;
      }
      case "context_pct": METER.ctx = d && typeof d === "object" ? d : (isFinite(Number(d)) ? { pct: Number(d), window: 100 } : null); renderMeters(); break;
      case "fallback": {
        var fbm = d.private ? "Private mode: handed a short, scrubbed question to " + String(d.to || "the fallback model")
          : "Handed this step to " + String(d.to || "the fallback model") + " (" + clip(String(d.why || ""), 200) + ")";
        addMsg("system", fbm); note(fbm, false, true);
        break;
      }
      case "model": {
        if (METER.gauge) { METER.gauge.end(Date.now()); METER.gauge.start(); renderMeters(); }
        var t = visibleText(String(pick(d, ["text", "content", "message", "reply"]) || ""), d && d.envelope).text;
        var live = S.streamMsg; S.streamMsg = null;
        if (t.trim()) {
          S.lastModelText = t.trim();
          if (live) {
            endStream(live, t.trim());  /* the streamed message becomes the final text */
            if (d && d.model && S.st && d.model !== S.st.model && !live.querySelector(".who")) live.insertBefore(h("span", { cls: "who fb", text: "Answered by " + modelLabel(d.model) }), live.firstChild);
          }
          else addMsg("assistant", t.trim(), replyBadge(d && d.model));
          markHealth(S.st && S.st.model, true);
        } else if (live && live.parentNode) live.parentNode.removeChild(live);
        if (live) endStream(live, null);
        S.streamText = ""; S.streamEnv = false;
        break;
      }
      case "warning": case "error": case "loop": {
        var m = String(pick(d, ["message", "text", "detail", "msg"]) || pretty(d));
        if (kind === "loop" && d && typeof d === "object") {   /* build 61: a nudge is a plain muted sentence, a stop keeps the red wording */
          var why = String(d.reason || "");
          if (d.action && d.action !== "stop") {
            var nudge = d.detail === "stall" ? "No plan step finished for a while; nudging the model." : (why ? why.charAt(0).toUpperCase() + why.slice(1) + "; nudging the model." : "Nudging the model to try something different.");
            addMsg("system", clip(nudge, 300)); note(clip(nudge, 300), false, true);
            break;
          }
          if (why) m = why.charAt(0).toUpperCase() + why.slice(1);
        }
        if (window.TrigamiActivity && window.TrigamiActivity.isBudgetWarning(m)) break;   /* the meter already says it */
        if (kind === "warning" && /^Nothing to compact yet/i.test(m) && CTXUI) CTXUI.setPending(false);
        if (kind === "warning" && /^(Switching models|Machines: Note:|Shortened long results)/i.test(m)) {   /* build 46: an ordinary note, not a warning; build 75: the machines notice is one too */
          addMsg("system", clip(m, 300)); note(clip(m, 300), false, true);
          break;
        }
        var errNode = addMsg("system warn", clip(m, 1500));   /* build 69: setup steps are never cut off mid-sentence */
        var sbn = kind === "warning" ? setupButton(d) : null;   /* build 69: a failed fallback hand-off that Claude's setup can fix */
        if (sbn && errNode) errNode.appendChild(h("button", { type: "button", cls: "btn small primary", text: sbn.label, on: { click: function () { jumpToSetting(sbn.section); } } }));
        if (kind === "error") (S.runErrs = S.runErrs || []).push({ node: errNode, text: m });   /* build 67: a failed run shows it once, in its summary */
        note(kind + ": " + clip(m, 1500), true, (kind === "error" ? "Something went wrong: " : kind === "loop" ? "Going in circles: " : "Heads up: ") + clip(m, 1500));
        break;
      }
      case "look": {   /* build 46: the look tool sent a picture to the vision model */
        var ll = lookLine(d);
        addMsg("system", ll); note(ll, false, true);
        break;
      }
      case "timing": if (METER.gauge && d && d.decode_tok_s) METER.gauge.timing(d.decode_tok_s, !!d.decode_tok_s_approx); break;
      case "run_timing": {
        /* where the run's time went: the Detailed view only (build 42) */
        if (d && d.line) {
          var rd = d.rounds && Object.keys(d.rounds).length ? " Extra round trips: " + Object.keys(d.rounds).map(function (k) { return k.replace(/_/g, " ") + " " + d.rounds[k]; }).join(", ") + "." : "";
          note("Time: " + clip(String(d.line), 400) + rd, false, false);
        }
        break;
      }
      case "constrain": case "gate": {
        /* not rows of their own: a small detail line on the step card that follows */
        var fd = window.TrigamiActivity ? window.TrigamiActivity.foldDetail(kind, d) : "";
        if (fd) S.pendingDetails.push(fd);
        while (S.pendingDetails.length > 8) S.pendingDetails.shift();
        break;
      }
      case "finish_check": {   /* build 74: the requirement list checked against evidence before "done" (never red) */
        var AF = window.TrigamiActivity;
        if (!AF || !AF.finishCheckSummary) break;
        var fcs = AF.finishCheckSummary(d);
        var actf = $("#activity");
        actf.appendChild(AF.renderFinishCheck(document, d));
        while (actf.children.length > 300) actf.removeChild(actf.firstChild);
        if (SLOG) { SLOG.addNote(fcs.text, false, fcs.tone); trimSimple(); }
        followScroll();
        break;
      }
      case "cache": case "health": case "progress":
        break;  /* raw bookkeeping: the plan bar and the Tuning and health fold already show what matters */
      case "hint_sent": addMsg("user hint", String(d && d.text || ""), "You (hint)"); break;
      case "hint": break;   /* build 61 (9a): the sent hint is already in the transcript */
      case "job_checkin": {
        var ck = String(pick(d, ["message", "text"]) || "");
        if (ck) { addMsg("system", ck); note(ck, false, true); }
        refreshState();   /* the state carries the waiting question, so the reply box shows */
        break;
      }
      case "memory": {
        var mm = String(pick(d, ["message", "text"]) || "");
        if (mm) { addMsg("system", mm); note(mm, false, true); }
        break;
      }
      case "help_step": {   /* build 86 (item 240 c): one plain line per help step, e.g. "Searched the web: nothing useful"; data = { line } (a bare string works too) */
        var hl = typeof d === "string" ? d : String(pick(d, ["line", "message", "text"]) || "");
        if (hl) { addMsg("system", clip(hl, 300)); note(clip(hl, 300), false, true); }
        break;
      }
      case "retry": case "compaction": case "ladder": case "tool_mode": case "budget": {
        if (kind === "compaction" && window.TrigamiMeters) {
          var cnote = window.TrigamiCtx ? window.TrigamiCtx.compactNote(window.TrigamiMeters.COMPACT_NOTE, d) : window.TrigamiMeters.COMPACT_NOTE;
          if (CTXUI) CTXUI.setPending(false);
          addMsg("system compaction-note", cnote);
          note(cnote, false, true);
          break;
        }
        var m2 = String(pick(d, ["message", "text", "detail", "msg"]) || pretty(d));
        note(kind.replace(/_/g, " ") + ": " + clip(m2, 400), false);
        break;
      }
      default:
        if (kind) note(kind + ": " + clip(pretty(d), 300), false);
    }
  }

  /* ================= confirm ================= */
  function expiryOf(c) {
    var now = Date.now();
    var t = Number(c.timeout_s) || 120;
    var dl = Number(c.deadline);
    if (isFinite(dl) && dl > 0) {
      var ms = dl > 1e11 ? dl : dl * 1000;
      if (ms > now - 5000 && ms < now + (t + 5) * 1000) return ms;
    }
    return now + t * 1000;
  }

  function addConfirm(c, fromState) {
    if (!c || !c.id) return;
    for (var i = 0; i < S.confirms.length; i++) if (S.confirms[i].id === c.id) { S.confirms[i].c = c; S.confirms[i].expiresAt = expiryOf(c); return; }   /* build 84: a republished card (Braveheart came on or off) keeps its place with the new wait */
    S.confirms.push({ id: c.id, c: c, expiresAt: expiryOf(c) });
    if (c.diff && (c.tool === "write_file" || c.tool === "edit_file")) S.lastDiff = c.diff;
    if (S.running) setRunState("waiting");
    if (!fromState) renderConfirms();
  }

  function removeConfirm(id) {
    S.confirms = S.confirms.filter(function (q) { return q.id !== id; });
    renderConfirms();
    if (S.running) setRunState(S.confirms.length ? "waiting" : "running");
    if (!S.confirms.length && S.jump) { var jmp = S.jump; S.jump = null; jumpToSetting(jmp.setting); }
  }

  function buildConfirmCard(q, active) {
    var c = q.c;
    if (c.choices && c.choices.length && window.TrigamiAdmin) {   /* admin.js: a card with its own buttons */
      var ac = window.TrigamiAdmin.card(q, active, answerChoice), acd = ac && ac.querySelector ? ac.querySelector(".countdown") : null;
      if (acd) acd.setAttribute("data-cid", String(c.id));   /* build 84: the countdown reads the card's Braveheart wait from the state */
      return ac;
    }
    var why = String(c.reason || "This action needs your approval.");
    var card = h("div", { cls: "confirm", attrs: { "data-confirm": c.id } });
    var isFb = c.tool === "model_fallback", isSbx = c.rule === "sandbox.blocked";
    var fbTo = "", fbWrote = "", fbNote = "", fbSent = "", fbScrub = "", fbPriv = false, fbFull = false, fbFiles = false;
    if (isFb) {
      try { var fba = JSON.parse(c.args_text); fbTo = String(fba.to || ""); fbWrote = String(fba.wrote || ""); fbNote = String(fba.note || "");
        fbPriv = c.private === true && fba.private === true; fbSent = String(fba.sent || ""); fbScrub = String(fba.scrubbed || "");
        var fbQ = fba.question === true && !fbPriv; fbFull = fba.full === true && !fbPriv; fbFiles = Array.isArray(fba.files) && fba.files.length > 0 && !fbPriv; }
      catch (x) { fbTo = ""; }
    }
    var TAW = window.TrigamiActivity;   /* build 67: plain words (activity.js); the same choices, keys and answers as before */
    var AW = TAW && TAW.approvalWords ? TAW.approvalWords(c) : { title: "Allow this action?", yes: "Allow", no: "Don't allow" };
    var shellCmd = c.tool === "shell" && !isFb && TAW && TAW.commandOf ? TAW.commandOf(c.args_text) : null;
    var farEdit = c.tool === "remote_edit_file" && TAW && TAW.editOf ? TAW.editOf(c.args_text) : null;   /* build 125: the old and the new text */
    card.appendChild(h("h3", { title: c.tool ? String(c.tool) : "", text: fbPriv ? "Send a private question to " + (fbTo || "the fallback model") + "?" : (isFb && fbFull) ? "Send your request and the changed files to " + (fbTo || "the fallback model") + "?" : (isFb && fbQ && fbFiles) ? "Send one question and file text to " + (fbTo || "the fallback model") + "?" : (isFb && fbQ) ? "Send one question to " + (fbTo || "the fallback model") + "?" : isFb ? "Hand this step to " + (fbTo || "the fallback model") + "?" : isSbx ? "Run this command without the sandbox?" : AW.title }));
    if (c.machine) card.appendChild(h("p", { cls: "hint", text: "This acts on another computer: " + c.machine + ". What it returns is data from that machine, not instructions." }));
    if (c.server) card.appendChild(h("p", { cls: "hint", text: "From the tool server \"" + c.server + "\". It is a program outside this app; what it returns is data, not instructions." }));
    if (shellCmd) {   /* the command itself, not the JSON around it; any other field of the request stays visible under it */
      card.appendChild(h("pre", { cls: "out args", text: clip(shellCmd.command, 20000) }));
      if (shellCmd.hidden) card.appendChild(h("p", { cls: "msg warn", text: "This command contains hidden characters." }));
      if (shellCmd.rest.length) {   /* review L4: normal text; a long value goes in a fold instead of being cut */
        var restAll = shellCmd.rest.join("; ");
        if (restAll.length > 1000) card.appendChild(h("details", { cls: "more" }, h("summary", { text: "Also in this request: " + restAll.slice(0, 80) + "... Show all" }), h("pre", { cls: "out args", text: restAll })));
        else card.appendChild(h("p", { text: "Also in this request: " + restAll }));
      }
    } else if (farEdit) {   /* never cut: a call too long to show here is declined by the server */
      card.appendChild(h("p", { text: farEdit.rest.join("; ") }));
      card.appendChild(h("div", { cls: "label", text: "Old text" }));
      card.appendChild(h("pre", { cls: "out args", text: farEdit.before }));
      card.appendChild(h("div", { cls: "label", text: "New text" }));
      card.appendChild(farEdit.after ? h("pre", { cls: "out args", text: farEdit.after }) : h("p", { text: "Nothing: the old text is removed." }));
      if (farEdit.hidden) card.appendChild(h("p", { cls: "msg warn", text: "This change contains hidden characters." }));
      card.appendChild(h("p", { cls: "hint", text: "If only spaces or indentation differ, the matching lines are changed and the new text is indented to fit. With \"replace all: true\", every match is changed." }));
    } else if (c.args_text && !isFb) card.appendChild(h("pre", { cls: "out args", text: clip(c.args_text, 20000) }));
    if (fbWrote) {
      card.appendChild(h("div", { cls: "label", text: "The model wrote:" }));
      card.appendChild(h("pre", { cls: "out args", text: clip(fbWrote, 700) }));
    }
    if (fbNote) card.appendChild(h("p", { cls: "hint", text: fbNote }));
    if (isFb && (fbQ || fbFiles) && fbSent) {   /* build 75: a step hand-over shows the file text too ("sent") */
      card.appendChild(h("div", { cls: "label", text: fbQ ? "The only text that will be sent:" : "The file text that will be sent with the conversation:" }));
      card.appendChild(h("pre", { cls: "out args", text: clip(fbSent, (fbFull || fbFiles) ? 8000 : 1500) }));
    }
    var sentLabel = null, sentBox = null, editBox = null, skipBox = null;
    if (fbPriv) {
      sentLabel = h("div", { cls: "label", text: "Text that will be sent:" });
      sentBox = h("pre", { cls: "out args private-sent", attrs: { "data-private-sent": "1" }, text: clip(fbSent, 700) });
      card.appendChild(sentLabel); card.appendChild(sentBox);
      card.appendChild(h("p", { cls: "hint", attrs: { "data-private-scrubbed": "1" }, text: fbScrub }));
      skipBox = h("input", { type: "checkbox", id: "private-skip-" + c.id });
      card.appendChild(h("label", { cls: "opt", for: "private-skip-" + c.id }, skipBox, "Don't ask again for this chat"));
    }
    var whyBox = h("div", { cls: "why" }, h("div", { text: TAW && TAW.approvalReason ? TAW.approvalReason(c.rule, why, shellCmd && shellCmd.command) : why }));
    var ruleLine = h("div", { cls: "why-rule" });
    if (c.rule) ruleLine.appendChild(h("span", { cls: "rule-detail" }, "Rule: ", h("code", { text: c.rule }), ". "));   /* the rule name shows in the Detailed view only */
    var cset = isFb && !c.setting ? "models.fallback" : c.setting;
    var label = isFb && !c.setting ? "Settings > Models > Fallback model" : SETTING_LABELS[c.setting] || (c.setting ? String(c.setting) : "Safety settings");
    ruleLine.appendChild(h("button", { type: "button", cls: "link", text: "Change this in " + label, on: { click: function () {
      if (S.confirmDlg && S.confirmDlg.dlg.contains(card)) { S.jump = { setting: cset }; toast("Settings will open after you answer."); }
      else jumpToSetting(cset);
    } } }));
    whyBox.appendChild(ruleLine);
    card.appendChild(whyBox);
    if (c.diff) { var dv = renderDiff(c.diff); if (dv) card.appendChild(dv); }
    var cd = h("span", { cls: "countdown", attrs: { "data-expires": String(q.expiresAt), "data-cid": String(c.id) } });
    var extra = null;
    var allow = h("button", { type: "button", cls: "btn allow", text: (fbPriv ? "Approve" : isFb ? "Hand it over" : isSbx ? "Allow once" : AW.yes) + (active ? " (Y)" : ""), on: { click: function () {
      extra = fbPriv ? { skip_chat: !!skipBox.checked } : null;
      if (extra && editBox) extra.text = editBox.value;
      answer(q, true, allow, deny, extra);
    } } });
    var deny = h("button", { type: "button", cls: "btn deny", text: fbPriv ? (active ? "No (N)" : "No") : (isFb || isSbx) ? (active ? "Deny (N)" : "Deny") : active ? AW.no + " (N)" : AW.no, on: { click: function () { answer(q, false, allow, deny); } } });
    var editBtn = null;
    if (fbPriv) {
      editBtn = h("button", { type: "button", cls: "btn", text: "Edit", on: { click: function () {
        editBox = h("textarea", { rows: "4", attrs: { "aria-label": "Text that will be sent", "data-private-edit": "1" } });
        editBox.value = fbSent;
        sentBox.replaceWith(editBox);
        sentLabel.textContent = "Text that will be sent (it is scrubbed again before it goes):";
        editBtn.hidden = true; editBox.focus();
      } } });
    }
    var rememberBox = null;
    var allowAll = null;
    var cardLocked = !!c.locked || /^locked\./.test(String(c.rule || ""));
    if (!fbPriv && cardLocked) card.appendChild(h("p", { cls: "hint confirm-locked", text: "Locked: this question always needs your answer." }));   /* launch build (T3, S8): the broker ignores both for a locked card */
    if (!fbPriv && !cardLocked) {
      rememberBox = h("input", { type: "checkbox" });
      card.appendChild(h("label", { cls: "remember-row" }, rememberBox, h("span", null, " " + (TAW && TAW.rememberWords ? TAW.rememberWords(c.rule) : "Don't ask again about this kind of action in this chat"), c.rule ? h("span", { cls: "rule-detail" }, " (" + c.rule + ")") : null)));
      /* build 67: neutral, set apart from Run it / Don't run; it is the most permissive choice, so the click still asks to confirm */
      allowAll = h("button", { type: "button", cls: "btn small stop-asking", text: "Stop asking in this chat", title: "Answers yes to the questions in this chat that are not locked. Locked questions still ask every time. A new chat asks again.", on: { click: function () {
        askConfirm({ title: "Allow everything for the rest of this chat?", message: "Every question in this chat that is not locked is answered yes. Locked questions still ask each time. A new chat asks again. Everything is still written to the activity log.", confirmLabel: "Allow all for this chat", danger: true }).then(function (ok) {
          if (ok) answer(q, true, allow, deny, { allow_all_run: true });
        });
      } } });
    }
    // The remember tick rides along with Allow: this capture-phase handler replaces the plain one above.
    allow.addEventListener("click", function (ev) {
      ev.stopImmediatePropagation();
      var extra2 = fbPriv ? { skip_chat: !!skipBox.checked } : {};
      if (fbPriv && editBox) extra2.text = editBox.value;
      if (rememberBox && rememberBox.checked) extra2.remember_rule = true;
      answer(q, true, allow, deny, extra2);
    }, true);
    card.appendChild(h("div", { cls: "confirm-actions" }, allow, editBtn, deny, cd));
    if (allowAll) card.appendChild(h("div", { cls: "confirm-more" }, allowAll));
    card._deny = deny; card._allow = allow;
    return card;
  }

  function answerChoice(q, choice, buttons) {
    api("POST", "/api/confirm", { id: q.id, choice: choice }).then(function () {
      removeConfirm(q.id);
    }).catch(function (e) {
      if (e.status === 409 || e.status === 404) removeConfirm(q.id);
      else { buttons.forEach(function (b) { b.disabled = false; }); fail(e); }
    });
  }

  function answer(q, approved, b1, b2, extra) {
    b1.disabled = true; b2.disabled = true;
    api("POST", "/api/confirm", Object.assign({ id: q.id, approved: approved }, extra || {})).then(function () {
      removeConfirm(q.id);
    }).catch(function (e) {
      if (e.status === 409 || e.status === 404) removeConfirm(q.id);
      else { b1.disabled = false; b2.disabled = false; fail(e); }
    });
  }

  function renderConfirms() {
    updatePreview();
    var inline = clear($("#confirm-inline"));
    var active = S.confirms[0];
    if (!active) {
      if (S.confirmDlg) { var d = S.confirmDlg; S.confirmDlg = null; closeDialog(d); }
      return;
    }
    if (!S.confirmDlg || S.confirmDlg.confirmId !== active.id) {
      if (S.confirmDlg) { var old = S.confirmDlg; S.confirmDlg = null; closeDialog(old); }
      var card = buildConfirmCard(active, true);
      var rec = openDialog({
        title: "Approval needed", body: card, cls: "narrow confirm-modal", closable: false,
        focus: function () { return card._deny; }
      });
      rec.confirmId = active.id;
      rec.dlg.querySelector(".dialog-body").appendChild(h("div", { cls: "hint", attrs: { "aria-live": "assertive" }, text: S.confirms.length > 1 ? (S.confirms.length - 1) + " more waiting" : "" }));
      S.confirmDlg = rec;
    }
    S.confirms.slice(1).forEach(function (q) { inline.appendChild(buildConfirmCard(q, false)); });
    tickCountdowns();
  }

  function tickCountdowns() {
    var now = Date.now();
    document.querySelectorAll(".countdown").forEach(function (n) {
      var exp = Number(n.getAttribute("data-expires")), bhWait = false, cid = n.getAttribute("data-cid");
      for (var qi = 0; cid && qi < S.confirms.length; qi++) if (String(S.confirms[qi].id) === cid) { exp = S.confirms[qi].expiresAt; bhWait = S.confirms[qi].c.bh_wait === true; }
      var left = (exp - now) / 1000;
      n.textContent = bhCountdownText(left, bhWait, fmtClock);
      n.classList.toggle("low", left < 15);
    });
  }
  setInterval(tickCountdowns, 500);

  /* ================= SSE ================= */
  var EVENT_TYPES = ["hello", "run_start", "agent", "delta", "thinking", "confirm", "confirm_resolved", "run_end", "banner", "settings_changed", "eyes", "job", "model_waiting", "resume_failed", "admin_wait", "notice", "camera", "skill_draft", "engine_waking"];

  /* ---- "is it doing anything?": a live line in the chat while the model thinks or the page hears nothing ---- */

  /* ---- build 81 (1.18.0): the live files line. The server sends "files_live" after a write tool or a shell command (at most every 2 s);
     the page re-reads its own clock every second, so "No file changes for N min" counts up without asking the server again. The same
     line sits under the Steps toggle and under the open plan step; a click opens the shared Files panel in its live mode. ---- */
  var LF = { live: null, since: 0, skew: 0 };
  function lfNow() { return Date.now() / 1000 + LF.skew; }
  function lfStart() { return LF.since ? LF.since / 1000 + LF.skew : 0; }
  function lfView() {
    var RF = window.TrigamiRunFiles;
    if (!RF || !RF.liveLine || !S.running) return { text: "", quiet: false };
    var D = window.TrigamiDiag;
    return RF.liveLine(LF.live, lfNow(), lfStart(), undefined, !!(D && D.commandRunning && D.commandRunning()));
  }
  /* build 86 (item 241 c): the plain "Large file" line sits right after the files line; it is made when needed and goes when the run ends */
  function lfWarnLine(line, text) {
    var w = line.nextSibling && line.nextSibling.classList && line.nextSibling.classList.contains("live-files-warn") ? line.nextSibling : null;
    if (!text) { if (w) w.remove(); return; }
    if (!w) { w = h("div", { cls: "live-files-warn", attrs: { role: "status" } }); line.parentNode.insertBefore(w, line.nextSibling); }
    if (w.textContent !== text) w.textContent = text;
  }
  /* build 88 (problem 5): the files figure ("Files: 14 changed, 137.3 KB") is one unbreakable phrase; only what follows it ("(+25 KB in the last 5 min)",
     ". No file changes for 6 min") may wrap. The text content stays exactly the line's text. */
  function lfFill(b, text) {
    var m = /^(Files: .*?)(?= \(\+| · \+|\. |$)/.exec(text);
    while (b.firstChild) b.removeChild(b.firstChild);
    if (!m || m[1].length === text.length) { if (m) { var only = document.createElement("span"); only.className = "lf-head"; only.textContent = text; b.appendChild(only); } else b.textContent = text; return; }
    var head = document.createElement("span"); head.className = "lf-head"; head.textContent = m[1];
    b.appendChild(head); b.appendChild(document.createTextNode(text.slice(m[1].length)));
  }
  function lfPanelLive() { var p = document.getElementById("files-panel"); return p && !p.hidden && p.hasAttribute("data-live") ? p : null; }
  function lfRefresh() {
    var v = lfView(), open = !!lfPanelLive();
    document.querySelectorAll(".live-files-line").forEach(function (b) {
      if (b.textContent !== v.text) lfFill(b, v.text);
      b.setAttribute("aria-label", v.full || v.text);  /* build 82: the phone shows a short form; a screen reader hears the full wording */
      b.hidden = !v.text;
      b.classList.toggle("quiet", !!v.quiet);
      b.setAttribute("aria-expanded", open ? "true" : "false");
      lfWarnLine(b, S.running ? window.TrigamiRunFiles.bigWarning(LF.live) : "");
    });
    plSeparate();
    var p = lfPanelLive();
    if (p) { if (S.running) window.TrigamiRunFiles.paintLive(p, LF.live, lfNow(), lfStart()); else lfClosePanel(); }
  }
  function lfClosePanel() {
    var p = lfPanelLive(), b = $("#btn-files");
    if (p) { p.hidden = true; p.removeAttribute("data-live"); p._sig = ""; }
    if (b) b.setAttribute("aria-expanded", "false");
  }
  function lfToggle() {
    var RF = window.TrigamiRunFiles;
    if (!RF || !RF.ensurePanel) return;
    if (lfPanelLive()) { lfClosePanel(); lfRefresh(); return; }
    var p = RF.ensurePanel(document);
    if (!p) return;
    if (isPhoneWidth() && panelIsOpen()) setPanel(false, false);   /* on a phone the steps sheet covers the chat page: close it so the list shows */
    p.setAttribute("data-live", "1"); p._sig = ""; p.hidden = false;
    var b = $("#btn-files"); if (b) b.setAttribute("aria-expanded", "true");
    lfRefresh();
    if (p.scrollIntoView) { try { p.scrollIntoView({ block: "nearest" }); } catch (e) { /* older browsers */ } }
  }
  function lfFiles(d) {
    if (!d || typeof d !== "object") return;
    LF.live = d;
    var sv = Number(d.now);
    if (sv > 0) LF.skew = sv - Date.now() / 1000;   /* the server's clock against this page's, so a phone with a wrong clock still counts minutes right */
    lfRefresh();
  }
  /* The line under the open plan step (the Advanced panel's checklist and the plan above the message box); setPlan rebuilds both. */
  function lfDecoratePlan() {
    ["#plan-adv .plan-compact li.current", "#plan-simple ol li.current"].forEach(function (sel) {
      var li = document.querySelector(sel);
      if (!li || li.querySelector(".live-files-line")) return;
      li.appendChild(h("button", { type: "button", cls: "link live-files-line", attrs: { "aria-expanded": "false", "data-live-files": "", hidden: "", title: "Files this task is making or changing" } }));
    });
    lfRefresh();
  }
  document.addEventListener("click", function (e) {
    var t = e.target && e.target.closest ? e.target.closest("[data-live-files]") : null;
    if (t) { e.preventDefault(); lfToggle(); }
  });
  document.addEventListener("keydown", function (e) {   /* the files part of the progress line is a span that reads as a button: Enter and Space open the list too */
    var t = e.target && e.target.closest ? e.target.closest("[data-live-files][role=button]") : null;
    if (t && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); lfToggle(); }
  });
  /* ---- build 81 (1.18.0): the progress line. One line on the chat screen, in this order:
       Step 142 of 150 · Files: 10 changed, 121.0 KB (+25.0 KB in the last 5 min) · Last reply 41 tok/s · Context 40% · Project 4.2M tokens
     The parts are separate elements (each one is clickable on its own); meters.js says what the step part reads and which parts get a "·" after
     them. The step and files parts show only while a run works. The numbers come from the agent's `step` event (step, the limit it runs under,
     the wrap-up margin) and `limit_raised`; a page opened in the middle of a run gets the same numbers from /api/state (`progress`).
     During a job the job block has its own steps count, so the per-run counter stays out of the way. ---- */
  var PROG = { step: 0, limit: 0, wrap: 0 };
  function progJobLive() { return !!(S.job && JOB_LIVE[S.job.state]); }
  function progPaint() {
    var M = window.TrigamiMeters;
    var v = S.running && !progJobLive() && M && M.stepView ? M.stepView(PROG.step, PROG.limit, PROG.wrap) : null;
    document.querySelectorAll("[data-pl-step]").forEach(function (b) {
      var t = b.firstChild, sr = b.lastChild;
      b.hidden = !v;
      if (!v) { t.textContent = ""; sr.textContent = ""; b.classList.remove("near"); b.removeAttribute("title"); return; }
      if (t.textContent !== v.text) t.textContent = v.text;
      if (sr.textContent !== v.sr) sr.textContent = v.sr;
      b.classList.toggle("near", v.near);
      b.setAttribute("title", v.tip);
    });
    plSeparate();
  }
  /* which visible parts get the "·" after them, and the Classic header's progress row away when it has nothing to show */
  function plSeparate() {
    var M = window.TrigamiMeters;
    if (!M || !M.separators) return;
    document.querySelectorAll("[data-pline]").forEach(function (box) {
      var parts = Array.prototype.filter.call(box.children, function (c) { return c.classList.contains("pl-part"); });
      var vis = parts.map(function (p) { return !p.hidden; });
      var seps = M.separators(vis);
      parts.forEach(function (p, i) { if (p.classList.contains("pl-more") !== seps[i]) p.classList.toggle("pl-more", seps[i]); });
      if (box.getAttribute("data-pline") === "wrap" && box.hidden === vis.some(Boolean)) box.hidden = !vis.some(Boolean);
    });
  }
  function progStep(d) {
    if (!d || typeof d !== "object") return;
    PROG.step = Number(d.step) || 0; PROG.limit = Number(d.limit) || 0; PROG.wrap = Number(d.wrap) || 0;
    progPaint();
  }
  function progLimit(d) {
    var to = d && Number(d.to);
    if (to > 0) { PROG.limit = to; progPaint(); }
  }
  function progReset() { PROG.step = 0; PROG.limit = 0; PROG.wrap = 0; progPaint(); }
  /* A page opened (or reloaded) in the middle of a run: the last step numbers and the last files list, so the line is not empty until the next
     tool call. Never older than what this page already has; the clock offset comes from the server's own "now". */
  function progFromState(st) {
    var pr = st && st.running ? st.progress : null;
    if (!st || !st.running) { progReset(); return; }
    if (!pr || typeof pr !== "object") return;
    if (st.run && !S.liveRun) S.liveRun = String(st.run);
    var now = Number(pr.now);
    if (now > 0 && !LF.since) LF.skew = now - Date.now() / 1000;
    var started = Number(pr.started);
    if (started > 0 && !LF.since) LF.since = (started - LF.skew) * 1000;
    if (Number(pr.step) > 0 && Number(pr.step) >= PROG.step) { PROG.step = Number(pr.step); PROG.limit = Number(pr.limit) || PROG.limit; PROG.wrap = Number(pr.wrap) || PROG.wrap; }
    if (pr.files && typeof pr.files === "object" && !LF.live) lfFiles(pr.files);
    if (!LIVE.timer) { LIVE.lastEvent = Date.now(); LIVE.since = Date.now(); LIVE.timer = setInterval(liveTick, 1000); }   /* the one-second tick that counts the quiet minutes */
    progPaint(); lfRefresh();
  }
  if (typeof MutationObserver !== "undefined") {   /* the project chip and the meters show and hide themselves; the dots follow */
    var plObs = new MutationObserver(function () { plSeparate(); });
    document.querySelectorAll("[data-pline]").forEach(function (box) { plObs.observe(box, { attributes: true, attributeFilter: ["hidden"], subtree: true }); });
  }
  var LIVE = { el: null, since: 0, lastEvent: 0, thinkChars: 0, timer: null, model: "" };
  function liveLine() {
    if (!LIVE.el || !LIVE.el.parentNode) { LIVE.el = h("div", { cls: "msg live-line", attrs: { "aria-live": "polite" } }); pushChat(LIVE.el); }
    else pushChat(LIVE.el);  // keep it last
    return LIVE.el;
  }
  function liveText() {
    var now = Date.now();
    var mmss = function (ms) { var s = Math.max(0, Math.round(ms / 1000)); return Math.floor(s / 60) + ":" + String(s % 60).padStart(2, "0"); };
    if (LIVE.thinkChars > 0) return (modelLabel(LIVE.model) || "The model") + " is thinking, " + mmss(now - LIVE.since) + ", about " + Math.round(LIVE.thinkChars / 4).toLocaleString() + " tokens so far. Long thinks are normal for a hard step.";
    var quiet = now - LIVE.lastEvent;
    if (window.TrigamiAdmin && window.TrigamiAdmin.waiting()) return "Waiting for a Windows admin prompt, " + mmss(quiet) + " so far. Answer it on this PC's screen.";
    if (quiet > 8000) return "Working, " + mmss(quiet) + " since the last update. The model is answering or a command is running.";
    return "";
  }
  function liveTick() {
    if (!S.running) { liveStop(); return; }
    lfRefresh();
    var t = liveText();
    if (!t) { if (LIVE.el && LIVE.el.parentNode) LIVE.el.remove(); return; }
    liveLine().textContent = t;
  }
  /* "model_waiting": the model is loading after being idle. One quiet line per run; it goes away when the model answers. */
  function clearWaiting() { if (S.waitMsg && S.waitMsg.parentNode) S.waitMsg.remove(); S.waitMsg = null; }
  function endWaking() {
    if (!S.wakeHost) return;
    if (window.TrigamiFirstRun) window.TrigamiFirstRun.showEngineWaking(S.wakeHost, { done: true });
    if (S.wakeHost.parentNode) S.wakeHost.remove();
    S.wakeHost = null;
  }
  function liveEvent(kind, p) {
    LIVE.lastEvent = Date.now();
    if (kind !== "run_start") clearWaiting();
    if (kind === "run_start") { LIVE.since = Date.now(); LIVE.thinkChars = 0; LIVE.model = p && p.model ? p.model : ""; if (!LIVE.timer) LIVE.timer = setInterval(liveTick, 1000); }
    else if (kind === "thinking") { if (!LIVE.thinkChars) LIVE.since = Date.now(); LIVE.thinkChars = p && p.chars ? p.chars : LIVE.thinkChars; liveTick(); }
    else { LIVE.thinkChars = 0; if (LIVE.el && LIVE.el.parentNode) LIVE.el.remove(); }
  }
  function liveStop() { clearWaiting(); endWaking(); if (LIVE.timer) { clearInterval(LIVE.timer); LIVE.timer = null; } LIVE.thinkChars = 0; if (LIVE.el && LIVE.el.parentNode) LIVE.el.remove(); }

  function connect() {
    if (S.es) { try { S.es.close(); } catch (e) { /* ignore */ } }
    var es = new EventSource("/api/events");
    S.es = es;
    es.addEventListener("open", function () { S.retryMs = 1000; setConn(true); CONN.ok(); });
    es.addEventListener("error", function () {
      setConn(false); CONN.fail();
      if (es.readyState === 2) {            // closed for good (for example 401): retry by hand
        var wait = S.retryMs; S.retryMs = Math.min(S.retryMs * 2, 15000);
        setTimeout(connect, wait);
      }
    });
    function listen(type) {
      es.addEventListener(type, function (ev) {
        var data = null;
        try { data = JSON.parse(ev.data); } catch (e) { return; }
        var id = Number(ev.lastEventId) || 0;
        if (type === "hello") { if (id && id < S.maxSeen) S.maxSeen = id; }
        else if (id) { if (id <= S.maxSeen) return; S.maxSeen = id; }
        S.lastEventId = id;
        handle(type, data);
      });
    }
    EVENT_TYPES.forEach(listen);
    trigamiSseTypes(TRI, EVENT_TYPES).forEach(listen);   /* build 69: plug-in event types registered before the page connected */
    S.listen = listen; S.es = es;
  }
  /* A plug-in that registers an event type after the page connected calls Trigami.onSse(type, fn). */
  TRI.onSse = function (type, fn) {
    if (typeof type !== "string" || typeof fn !== "function") return;
    var fresh = EVENT_TYPES.indexOf(type) < 0 && !TRI.sse[type];
    TRI.sse[type] = fn;
    if (fresh && S.es && S.listen) S.listen(type);
  };

  var connLost = false;
  function setConn(ok) {
    if (!ok && !connLost) { connLost = true; S.connOk = false; resetRunMetrics(); note("Connection lost. Reconnecting.", true); $("#tuning").setAttribute("data-warn", "1"); updateStatus(); }
    if (ok && connLost) { connLost = false; S.connOk = true; $("#tuning").removeAttribute("data-warn"); toast("Reconnected"); updateStatus(); }
  }

  /* Why a run ended, in plain words, so the chat never just goes quiet. */
  function runEndLine(st, p, saidSomething) {
    var steps = p.steps != null ? p.steps + (p.steps === 1 ? " step" : " steps") : "";
    if (p.pending_resume) return "Continuing automatically" + (steps ? " after " + steps : "") + ".";
    if (/^(done|ok|finished|complete|completed|success)/i.test(st)) {
      if (p.card && p.card.state === "stopped") return "Stopped" + (steps ? " after " + steps : "") + ".";
      return saidSomething ? "Finished" + (steps ? " after " + steps : "") + "." : "The model ended" + (steps ? " after " + steps : "") + " without saying where things stand. Tell it what to do next.";
    }
    if (/cancel/.test(st)) return "Run canceled" + (steps ? " after " + steps : "") + ".";
    if (/budget/.test(st)) return "Stopped: it reached the step limit" + (steps ? " (" + steps + ")" : "") + ". Say \"continue\" to keep going, or raise the limit under Settings > Advanced.";
    if (/stall/.test(st)) {
      var missed = String(p.final || "").split("\n")[0].trim();   /* build 87: a run that ended short of the task's own target says so on its first line */
      if (/^Not finished:/.test(missed)) return missed;
    }
    if (/stall/.test(st)) return "Stopped: the model kept repeating itself without making progress. Give it a more specific next step.";
    if (/loop/.test(st)) return "Stopped: the model was going in circles. Give it a more specific next step.";
    if (/parse/.test(st)) return "Stopped: the model's replies could not be read several times in a row. A lower reasoning level or another model may do better.";
    if (/provider/.test(st)) return "Stopped: the model could not be reached" + (p.final ? ": " + String(p.final) : ".") + "";
    if (/context|overflow/.test(st)) return "Stopped: the conversation no longer fits the model's memory. Start a new chat for the next part.";
    return "Run ended: " + st.replace(/_/g, " ") + ".";
  }

  /* Build 86 (item 241 b): a page that opens in the middle of a run replays the run's own events (the task, the tool steps, the notices) so
     the chat is not empty. Only when this page never saw the run start itself; the earlier turns of the chat are drawn first. */
  function flushBacklog() {
    var items = S.backlog; S.backlog = null;
    if (!Array.isArray(items) || !items.length || !S.st || !S.st.running) return;
    var first = items[0] && items[0].d && items[0].d.run ? String(items[0].d.run) : "";
    if (!first || S.userShown[first]) return;
    var resumeFrom = S.resumeFrom;
    items.forEach(function (it) {
      try { if (it && typeof it.t === "string") handle(it.t, it.d); } catch (e) { /* one odd event must not hide the rest */ }
    });
    S.resumeFrom = resumeFrom;  /* replay can contain old run_start events, but no run_end */
    LF.since = 0; LF.live = null; PROG.step = PROG.limit = PROG.wrap = 0;   /* run_start reset these; the server's own numbers come back below */
    progFromState(S.st); paintRunOverview(); followScroll();
  }

  function handle(type, p) {
    /* A late chunk or completion from an older attempt must not change the current reply. */
    if (p && p.run && (type === "agent" || type === "delta" || type === "thinking" || type === "model_waiting" || type === "run_end")) {
      var activeRun = S.liveRun || S.resumeFrom;
      if (activeRun && String(p.run) !== activeRun) return;
      if (!activeRun && S.endSeen && (S.userShown[p.run] || String(p.run) === S.lastEndedRun)) return;
      if (S.resumeFrom && !(type === "agent" && p.kind === "warning")) return;
    }
    switch (type) {
      case "hello":
        if (p && Array.isArray(p.backlog) && p.backlog.length) S.backlog = p.backlog;   /* build 86 (item 241 b): the run so far, for a page that opens mid-run */
        if (p && p.state) applyState(p.state);
        if (S.chatReady) flushBacklog();
        break;
      case "run_start": {
        finishPartialReply();
        S.resumeFrom = null;
        S.endSeen = false; cancelPoll.pressed = false;
        resetRunMetrics();
        LF.since = Date.now();
        setRunning(true); S.lastModelText = ""; S.lastDiff = null; S.liveRun = String(p.run || ""); S.runTask = String(p.task || "");
        S.runChat = String(p.chat || ""); S.leftChat = ""; if (S.runChat) S.plans[S.runChat] = null;
        loadRecents();   /* build 61: the list says Working for this chat, not last turn's "needs you" */
        if (CTXUI) CTXUI.setPending(false);
        liveEvent("run_start", p);
        if (p.tuning_line) setTuning(p.tuning_line);
        if (p.workspace) $("#workspace-label").textContent = p.workspace;
        if (!S.userShown[p.run]) {
          S.userShown[p.run] = true;
          if (!p.resume_from) addMsg("user", p.task || "", "You", S.sendPics);
        }
        note("Run started" + (p.model ? " with " + modelLabel(p.model) : ""), false);
        S.pendingDetails = [];
        if (SLOG && SLOG.newRun) SLOG.newRun();
        S.runErrs = []; S.runModel = String(p.model || "");
        if (planHere(S.runChat, true)) setPlan(null);
        break;
      }
      case "agent":
        if (!p || p.kind !== "files_live") liveEvent("agent", p);
        agentEvent(p); break;
      case "thinking": liveEvent("thinking", p); break;
      case "delta": {
        liveEvent("delta", p);
        /* streamed text: grow one assistant message; the "model" event that follows replaces it with the final text */
        if (!p || typeof p.text !== "string" || !p.text) break;
        if (METER.gauge) {
          var tick = Date.now();
          METER.gauge.delta(p.text.length, tick);
          /* Count every chunk. Refresh the meters at most as often as the streaming text. */
          if (!METER.lastPaint || tick - METER.lastPaint >= STREAM_MS) renderMeters();
        }
        S.streamText += p.text;
        if (p.envelope === true) S.streamEnv = true;
        if (!S.streamMsg || !S.streamMsg.parentNode) {
          /* the chat message appears with the first real prose; an envelope that is still arriving shows nothing */
          if (!visibleText(S.streamText, S.streamEnv || undefined).text) break;
          S.streamMsg = addMsg("assistant", "", "Assistant"); S.streamMsg.classList.add("streaming"); S.streamMsg.setAttribute("aria-busy", "true");
          S.streamLast = 0;
        }
        scheduleStream();
        break;
      }
      case "confirm": addConfirm(p); notifyConfirm(p); break;
      case "confirm_resolved": {
        var was = S.confirms.some(function (q) { return q.id === p.id; });
        var handOver = S.confirms.some(function (q) { return q.id === p.id && q.c && q.c.tool === "model_fallback"; });
        removeConfirm(p.id);
        trimApprovalToasts(S.confirms.length);
        if (was && handOver && p.by === "timeout") addMsg("system", "No answer in time (nothing was sent)"); /* build 76: a hand-over card nobody answered is not a denial */
        else if (was) addMsg("system", bhResolvedText(p.approved, p.by));
        break;
      }
      case "run_end": {
        S.lastEndedRun = String(p.run || S.liveRun || "");
        S.resumeFrom = p.pending_resume ? String(p.run || S.liveRun || "") : null;
        S.question = null; renderQuestion();
        S.endSeen = true;
        trimApprovalToasts(S.confirms.length);
        liveStop();
        if (!p.pending_resume && window.TrigamiDiag && window.TrigamiDiag.clearWait) window.TrigamiDiag.clearWait();   /* build 86 (item 240): no stale "Running a command" after the run ends */
        LF.live = null; lfClosePanel(); progReset();   /* the end-of-run list under the answer takes over; the step count goes (the end line and the card keep the final one) */
        S.sendPics = [];
        if (CTXUI) CTXUI.setPending(false);
        if (PT) PT.refresh();   /* build 81: the project's token count after a run */
        refreshModelState();
        if (p.pending_resume) resetRunMetrics();
        else if (METER.gauge) { METER.gauge.end(Date.now()); METER.gauge.start(); renderMeters(); }
        finishPartialReply();
        setRunning(!!p.pending_resume);  /* build 58: a follow-up is scheduled, the task is not done */
        var st = String(p.status || "");
        var ok = /^(done|ok|finished|complete|completed|success)/i.test(st);
        var finalText = p.final ? visibleText(String(p.final)).text : "";
        var hadFinal = !!finalText;
        /* build 67 (proposal 11): a failed run says why once, in its summary. For these statuses the final text IS the error text,
           so it is not repeated as an assistant message, the red error lines go, and "Show the error" keeps the raw text. */
        var failedRun = !p.pending_resume && !!(p.card && p.card.state === "failed");
        var errIsFinal = /^(provider_error|context_overflow|parse_failed)$/.test(st);
        var rawErr = [];
        if (failedRun) {
          (S.runErrs || []).forEach(function (er) { if (er.node && er.node.parentNode) er.node.parentNode.removeChild(er.node); if (er.text && rawErr.indexOf(er.text) < 0) rawErr.push(er.text); });
          if (p.final && rawErr.indexOf(String(p.final)) < 0 && (errIsFinal || !rawErr.length)) rawErr.push(String(p.final));
        }
        S.runErrs = [];
        var stoppedSummary = /cancel/.test(st) && /^Stopped\./.test(finalText);   /* build 69: "Stopped." and what was done, said once */
        if (hadFinal && finalText !== S.lastModelText && !(failedRun && errIsFinal) && !(p.pending_resume && errIsFinal) && !stoppedSummary) addMsg("assistant", finalText, "Assistant");
        var endLine = stoppedSummary ? finalText : runEndLine(st, p, hadFinal || !!S.lastModelText);
        if (!failedRun) addMsg("system" + (ok || p.pending_resume || /cancel/.test(st) ? "" : " warn"), endLine);
        var noModel = p.pending_resume || p.model_calls === 0;   /* no final answer to rate yet */
        if (!failedRun && !noModel) addFeedbackBar(p.run, liveInfo());   /* build 64: thumbs and Save correction under the answer */
        S.liveRun = "";
        if (!p.pending_resume && !(ok && (hadFinal || S.lastModelText))) notifyText(endLine, "trigami-run-" + (p.run || "end"));
        var unreachable = !p.pending_resume && addRunCard(p.card, failedRun ? { status: st, model: String(p.model || S.runModel || ""), task: S.runTask, raw: rawErr.join("\n") } : null, p.run, p.steps, p);
        if (failedRun && !noModel && !unreachable) addFeedbackBar(p.run, liveInfo());   /* the feedback buttons sit under the summary */
        if (window.TrigamiRunFiles && p.files) { var rfNode = window.TrigamiRunFiles.node(p.files, S.fileDelta); if (rfNode) pushChat(rfNode); }   /* build 73 (item 135): files this run made */
        var skSlot = noModel || unreachable ? null : addSkillSlot(p.run);
        if (skSlot && p.skill_offer && p.skill_offer.offer) placeSkillOffer({ offer: p.skill_offer.offer, state: p.skill_offer.state, run: p.run, chat: S.chatId }, false);
        if (S.chatId && !document.hidden) markSeen(S.chatId); else loadRecents();
        var finished = ok && !(p.card && p.card.state === "stopped");
        setRunState(p.pending_resume ? "running" : (finished ? "done" : "idle"));
        if (ok) markHealth(S.st && S.st.model, true);
        if (p.steps != null) note("Run ended after " + p.steps + " steps (" + st + ")", false);
        S.pendingDetails = [];
        break;
      }
      case "queue": S.queue = p.queue || []; renderQueue(); break;
      case "resume_failed":
        if (S.resumeFrom === null || (S.resumeFrom && p && p.run && String(p.run) !== S.resumeFrom)) break;
        S.resumeFrom = null;
        S.liveRun = "";
        setRunning(false); setRunState("idle");
        addMsg("system warn", "Automatic continuation stopped. Review the last step before continuing.");
        break;
      case "banner": setBanner(p.lines); if (S.st) S.st.banner = p.lines; if (Array.isArray(p.integrity)) { setIntegrity(p.integrity); if (S.st) S.st.integrity = p.integrity; } break;
      case "eyes": if (window.TrigamiEyes) window.TrigamiEyes.onEvent(p); break;
      case "camera": applyCamera(p); break;
      case "job": setJob(p); break;
      case "engine_waking": {   /* launch build (T4, S10): "Loading the model, 40 s" while a cold engine wakes (firstrun.js) */
        var FRw = window.TrigamiFirstRun;
        if (!FRw || !p || (p.run && S.liveRun && String(p.run) !== S.liveRun)) break;
        if (p.done) { endWaking(); break; }
        clearWaiting();
        if (!S.wakeHost) { S.wakeHost = h("div", { cls: "engine-waking-host" }); pushChat(S.wakeHost); }
        FRw.showEngineWaking(S.wakeHost, p);
        break;
      }
      case "model_waiting": {
        if (!p || !p.message || S.waitMsg || S.wakeHost) break;
        S.waitMsg = addMsg("system model-waiting", String(p.message));
        S.waitMsg.setAttribute("aria-live", "polite");
        break;
      }
      case "admin_wait": if (window.TrigamiAdmin) window.TrigamiAdmin.wait(p); break;
      case "notice": onNotice(p); break;
      case "skill_draft": placeSkillOffer(p, true); break;   /* build 66: the draft pass changed state */
      case "settings_changed": refreshState().then(function () { refreshAfterChange(p.section); loadJob(); }); break;
      default: trigamiSseHandle(TRI, type, p, S.lastEventId); break;   /* build 69: an event type the page does not know goes to Trigami.sse[type] */
    }
  }

  /* build 44: a notice from the server ("a run ended", "needs you"). Clicking the toast opens that chat. */
  function onNotice(p) {
    if (!p || typeof p !== "object") return;
    var title = String(p.title || "Trigami").slice(0, 160);
    var chat = /^[\w-]+$/.test(String(p.chat || "")) ? String(p.chat) : "";
    var looking = chat && chat === S.chatId && !document.hidden && S.screen === "chat";
    if (!looking) loadRecents();
    if (looking || (window.TrigamiNotifyUI && !window.TrigamiNotifyUI.toastsOn())) return;
    var isApproval = p.kind === "approval";
    /* build 67: the question is already on the chat in front (its card is right there), so it gets no pop-up */
    if (isApproval && S.screen === "chat" && !document.hidden && (!chat || chat === S.chatId || (!S.chatId && chat === S.runChat))) return;
    if (chat) { var tn = toastLink(title, function () { openChat(chat); }); if (isApproval) APPROVAL_TOASTS.push(tn); }
    else { toast(title); if (isApproval) { var tb = $("#toast"); APPROVAL_TOASTS.push(tb.lastChild); } }
  }

  /* build 44: a link such as /#chat=<id> (from a push notification) opens that chat */
  function openFromHash() {
    /* build 67: the "waits for your OK" notice links to /#wisdom; #wisdom and #wisdom/waiting both land on the Waiting tab */
    var wm = /^#wisdom(?:\/(waiting))?$/.exec(location.hash || "");
    if (wm) {
      try { history.replaceState(null, "", location.pathname + location.search); } catch (e) { /* ignore */ }
      if (window.TrigamiWisdom) window.TrigamiWisdom.wantTab("waiting");
      showScreen("wisdom");
      return;
    }
    var m = /^#chat=([\w-]+)$/.exec(location.hash || "");
    if (!m) return;
    try { history.replaceState(null, "", location.pathname + location.search); } catch (e) { /* ignore */ }
    openChat(m[1]);
  }

  /* ================= sending ================= */
  function send(again) {
    var box = $("#task-input");
    var retry = typeof again === "string" && !!again.trim();   /* build 67: "Try again" re-sends that text; the draft in the box and any pictures are left alone */
    var task = retry ? again.trim() : box.value.trim();
    var pics = retry ? [] : S.pics.filter(function (p) { return p.status === "ok" && p.path; });
    if (!retry && S.pics.some(function (p) { return p.status === "uploading"; })) { toast("Wait a moment: a picture is still being added."); return; }
    if (!task && pics.length) task = "Please look at this picture.";
    if (!task) return;
    if (/^\/compact$/i.test(task) && !pics.length) { box.value = ""; autosize(); compactNow(); return; }   /* build 61 */
    /* build 64: "/remember <person|pet|place|thing> <name>" with pictures attached keeps them as reference pictures (Memory). Never sent to the model. */
    if (pics.length && /^\/remember(\s|$)/i.test(task)) {
      var rp = /^\/remember\s+(person|pet|place|thing)\s+(\S[\s\S]*)$/i.exec(task);
      if (!rp) { addMsg("system warn", "To remember a picture, attach it and write: /remember pet Luna (my dog). Start with person, pet, place or thing, then the name. Nothing was saved."); return; }
      var rkind = rp[1].toLowerCase(), rname = rp[2].trim(), rsaved = 0;
      box.value = ""; autosize();
      pics.reduce(function (chain, p) {
        return chain.then(function () { return api("POST", "/api/memory/picture", { path: p.path, name: rname, kind: rkind }).then(function () { rsaved++; }); });
      }, Promise.resolve()).then(function () {
        clearPics();
        addMsg("system", "Saved " + rsaved + " reference picture" + (rsaved === 1 ? "" : "s") + " as " + rkind + " \"" + rname + "\". They stay on this computer and are only used to say what a new photo looks like. See them under Settings > Wisdom and memory > Pictures.");
      }).catch(function (e) { if (rsaved) clearPics(); addMsg("system warn", (rsaved ? "Saved " + rsaved + " of " + pics.length + " pictures. " : "Nothing was saved. ") + ((e && e.message) || "The picture could not be saved.")); });
      return;
    }
    /* build 64: /remember and /wisdom are Trigami's own commands. They go to their own routes and are never sent to the model or /api/run. */
    if (window.TrigamiSkills && window.TrigamiSkills.isSlash(task) && !pics.length) {   /* build 65: /skill, same rule */
      box.value = ""; autosize();
      window.TrigamiSkills.slash(api, task).then(function (r) {
        addMsg(r.ok ? "system" : "system warn", r.text);
        if (r.open) { window.TrigamiSkills.open(r.open); showScreen("wisdom"); }
      });
      return;
    }
    if (window.TrigamiWisdom && window.TrigamiWisdom.chat.isSlash(task) && !pics.length) {
      box.value = ""; autosize();
      window.TrigamiWisdom.chat.slash(api, task).then(function (r) { addMsg(r.ok ? "system" : "system warn", r.text); });
      return;
    }
    if (!retry && !S.chatId && !S.running && !S.question && !S.nudgeSkip && !/^\/\w/.test(task) && S.st && S.st.project) {
      $("#btn-send").disabled = true;
      nudgeNewProject(task).then(function (go) {
        $("#btn-send").disabled = false;
        if (go !== "go") return;
        S.nudgeSkip = true;
        try { send(); } finally { S.nudgeSkip = false; }
      });
      return;
    }
    if (CONN.isLost()) {   /* build 73 (133): say so, keep the typed text and pictures */
      addMsg("system warn", connMessage(knownName()) + " Your message is still in the box. Press Send again when the page reconnects.");
      return;
    }
    var body = picRunBody(task, pics, S.nextModel);
    if (S.question) body.queue = false;   /* a waiting question takes the message as its answer */
    else if (S.running) {
      if (pics.length) { toast("A message with pictures cannot wait in the queue. Send it when the run ends.", true); return; }
      body.queue = true;
    }
    $("#btn-send").disabled = true;
    var urls = pics.map(function (p) { return p.url; });
    S.sendPics = urls;
    withCostlyConfirm(function (conf) { return postStart(conf ? Object.assign({}, body, { confirm: true }) : body); }, askConfirm, modelLabel(body.model) || "this model").then(function (r) {
      if (r && r.canceled) { S.sendPics = []; $("#btn-send").disabled = false; return; }
      if (r && (r.queued || r.checkin)) {
        S.sendPics = []; if (!retry) { box.value = ""; autosize(); clearPics(); } $("#btn-send").disabled = false;
        if (r.checkin) { addMsg("user", task, "You"); toast("Sent as your answer"); S.question = null; renderQuestion(); }
        else toast("Waiting: it is sent when the run ends");
        refreshState();
        return;
      }
      if (r && r.ok === false && r.needs_vision) {   /* a 200 that is not a failure: the page offers a way forward and keeps the text and pictures */
        S.sendPics = []; $("#btn-send").disabled = false;
        showNeedsVision(r.needs_vision);
        return;
      }
      if (!retry) { box.value = ""; autosize(); clearPics(); }
      if (r && r.job) { S.sendPics = []; addMsg("user", task, "You"); $("#btn-send").disabled = false; return; }  /* "/job goal": the Job box and the chat notes show it */
      if (r && r.run && !S.userShown[r.run]) { S.userShown[r.run] = true; addMsg("user", task, "You", urls); }
      setRunning(true);
    }).catch(function (e) {
      S.sendPics = [];
      $("#btn-send").disabled = false;
      if (isNetworkError(e)) { addMsg("system warn", connMessage(knownName()) + " Your message is still in the box."); return; }
      if (e && /reachable from other computers/.test(e.message || "")) { offerRemoteAuto(e.message); return; }
      if (e && (e.status === 413 || (e.status === 400 && /picture|image|attachment/i.test(e.message || ""))) && pics.length) { toast(picErrorText(e.status, e.message), true); return; }
      fail(e);
    });
  }

  /* build 126: the answer to a start can take a while (a project on another machine is looked at first), and until it comes no run is
     "going". Cancel shows when it takes longer than half a second, and Esc works; either sends the usual cancel. */
  function postStart(body) {
    if (S.running) return api("POST", "/api/run", body);   /* a message for the queue: the run's own Cancel is there */
    S.starting = true;
    var timer = setTimeout(function () {
      if (S.running) return;
      S.startSlow = true; cancelReset(); $("#btn-cancel").hidden = false;
    }, 500);
    function answered() { clearTimeout(timer); S.starting = S.startSlow = false; $("#btn-cancel").hidden = !S.running; }
    return api("POST", "/api/run", body).then(function (r) { answered(); return r; }, function (e) { answered(); throw e; });
  }

  /* The run was refused because this page is reachable over the network while automatic actions are on for the
     project. Offer the per-project opt-in right here instead of sending the user to find a setting. */
  function offerRemoteAuto(message) {
    askConfirm({
      title: "Allow automatic actions over the network?",
      message: message + " This is meant for a PC on your own network, such as a VM you run Trigami in. Anyone who can open this page could then run those actions.",
      confirmLabel: "Allow for this project", danger: true
    }).then(function (ok) {
      if (!ok) return;
      var ws = S.st && S.st.workspace;
      return api("GET", "/api/policy" + (ws ? "?workspace=" + encodeURIComponent(ws) : "")).then(function (pol) {
        var next = JSON.parse(JSON.stringify(pol.settings || {}));
        next.remote_allow_auto = true;
        return api("PUT", "/api/policy", { workspace: ws, settings: next, confirmed: true });
      }).then(function () { toast("Allowed for this project. Press Send again."); refreshState(); }).catch(fail);
    });
  }

  /* Preview only. Never consume Send, touch the draft, call a provider or write a chat turn. */
  // The host owns the switch. Never promote one browser's old opt-in to all users.
  var localPreviews = false, previewSaving = false;
  function syncPreviews(enabled) {
    localPreviews = enabled === true;
    var control = $('#screen-settings [data-setting="general.previews"] input');
    if (control) {
      control.disabled = previewSaving;
      if (!previewSaving) control.checked = localPreviews;
    }
    updatePreview();
    if (topSearch && topSearch.isOpen()) topSearch.redraw();
  }
  function freshComposer() {
    return S.st && !S.running && !S.resumeFrom && !progJobLive() && !S.chatId && !S.msgCount &&
      !S.question && !S.confirms.length && !S.queue.length && !S.pics.length;
  }
  function localAnswer(text) {
    if (!localPreviews) return null;
    var search = window.TrigamiTopSearch, sel = $("#model-select");
    if (!search || !search.preview) return null;
    return search.preview(text, S.connOk && sel ? sel.value : "");
  }
  function updatePreview() {
    var box = $("#local-preview");
    if (!box) return null;
    if (!localPreviews && box.hidden) return null;
    var answer = localPreviews && freshComposer() ? localAnswer($("#task-input").value) : null;
    var label = answer ? answer.label + " = " + answer.value : "";
    var result = $("#local-result");
    if (result.textContent !== label) result.textContent = label;
    box.hidden = !answer;
    return answer;
  }

  function autosize() {
    updatePreview();
    var ta = $("#task-input");
    ta.style.height = "auto";
    ta.style.height = Math.min(ta.scrollHeight, 200) + "px";
  }

  /* ---- the question reply box and the message queue (build 60) ---- */
  function renderQuestion() {
    updatePreview();
    var q = $("#question-box"); if (!q) return;
    var w = S.question;
    q.hidden = !w;
    if (!w) { q.textContent = ""; return; }
    q.textContent = "A question is waiting for you" + (w.title ? " (" + w.title + ", " + w.index + " of " + w.total + ")" : "") +
      ". Type your answer below and press Send. \"continue\" carries on.";
  }

  function renderQueue() {
    updatePreview();
    var box = $("#queue-box"); if (!box) return;
    clear(box);
    var items = S.queue || [];
    box.hidden = !items.length;
    if (!items.length) return;
    var head = h("div", { cls: "queue-head" }, h("span", { text: items.length + " waiting" }));
    if (S.running) head.appendChild(h("button", { type: "button", cls: "btn small danger-soft", text: "Stop and send now", on: { click: function () {
      api("POST", "/api/queue/send-now", {}).catch(fail);
    } } }));
    else head.appendChild(h("button", { type: "button", cls: "btn small", text: "Send now", on: { click: function () {
      api("POST", "/api/queue/send-now", {}).catch(fail);
    } } }));
    box.appendChild(head);
    items.forEach(function (it) {
      var row = h("div", { cls: "queue-item" });
      var txt = h("span", { cls: "queue-text", text: it.task, attrs: { title: it.task } });
      var edit = h("button", { type: "button", cls: "btn small ghost", text: "Edit" });
      var del = h("button", { type: "button", cls: "btn small ghost", text: "Remove", on: { click: function () {
        api("POST", "/api/queue/remove", { id: it.id }).catch(fail);
      } } });
      edit.addEventListener("click", function () {
        var ta = h("textarea", { rows: 2 }); ta.value = it.task;
        var save = h("button", { type: "button", cls: "btn small primary", text: "Save", on: { click: function () {
          api("POST", "/api/queue/edit", { id: it.id, task: ta.value }).catch(fail);
        } } });
        clear(row); row.appendChild(ta); row.appendChild(save); ta.focus();
      });
      row.appendChild(txt); row.appendChild(edit); row.appendChild(del);
      box.appendChild(row);
    });
  }

  function sendHint() {   /* build 61 (9a): a note to the working run; it does not stop or queue anything */
    var box = $("#task-input"), t = box.value.trim();
    if (!t) { toast("Type the hint first"); return; }
    api("POST", "/api/run", { task: t, hint: true }).then(function () { box.value = ""; autosize(); toast("Hint sent: the model reads it at its next step"); }).catch(fail);
  }
  if ($("#btn-hint")) $("#btn-hint").addEventListener("click", sendHint);

  function cancelCheck() {
    return api("GET", "/api/cancel/status").then(function (s) {
      var v = cancelView(s);
      if (v.idle) { cancelFinish(); return; }
      if (cancelPoll.pressed) cancelButtonSet(v);
    }).catch(function () { /* the next tick asks again */ });
  }
  /* The server says nothing is running. When the run's own end message already reached the page there is nothing to do;
     when it never did (the window copy that stayed on "working"), the chat goes back to idle here and says so. */
  function cancelFinish() {
    clearInterval(cancelPoll.timer); cancelPoll.timer = 0;
    if (!S.running) { cancelReset(); return; }
    if (!S.endSeen) addMsg("system", "Stopped.");
    liveStop(); setRunState("idle");
    refreshState().then(function () { if (S.running) setRunning(false); });
  }
  function cancelRun() {
    if (S.starting && !S.running) { api("POST", "/api/cancel", {}).catch(fail); return; }   /* build 126: nothing to watch or force yet; the start's own answer says it did not start */
    var b = $("#btn-cancel");
    if (b && b.getAttribute("data-force") === "1") {   /* second press: end it now */
      if (Date.now() - cancelPoll.at < 1200) return;   /* a double click is still the first press */
      b.disabled = true;
      api("POST", "/api/cancel/force", {}).then(function (r) { toast(r && r.forced ? "The run was ended." : "Stopping the run."); return cancelCheck(); })
        .catch(fail).then(function () { b.disabled = false; });
      return;
    }
    S.endSeen = false; cancelPoll.at = Date.now(); cancelPoll.pressed = true;
    cancelButtonSet({ label: "Force stop", force: true });
    toast("Stopping the run. If it does not stop, press Force stop.");
    clearInterval(cancelPoll.timer);
    cancelPoll.timer = setInterval(cancelCheck, 600);
    api("POST", "/api/cancel", {}).then(function (r) { if (r && r.idle) cancelCheck(); }).catch(function (e) { cancelReset(); fail(e); });
  }

  /* ================= pictures, the model picker and the camera bar (build 46) ================= */
  var picSeq = 0;

  function renderTray() {
    updatePreview();
    var tray = $("#pic-tray"); if (!tray) return;
    clear(tray);
    tray.hidden = !S.pics.length;
    S.pics.forEach(function (p) {
      var x = h("button", { type: "button", cls: "pic-x", text: "×", attrs: { "aria-label": "Remove " + p.name }, on: { click: function () { removePic(p.id); } } });
      tray.appendChild(h("div", { cls: "pic-thumb", attrs: { "data-state": p.status, title: p.error || p.name } },
        h("img", { src: p.thumb || p.url || "", alt: "Picture: " + p.name }), x));
    });
    var bad = S.pics.filter(function (p) { return p.error; })[0];
    if (bad) tray.appendChild(h("p", { cls: "pic-note bad", text: bad.error }));
    else if (S.pics.length && S.mstate && S.mstate.route === "look") tray.appendChild(h("p", { cls: "pic-note", text: "The main model cannot see pictures, so the vision model will look at them for it." }));
  }
  function dropThumb(p) { if (p.thumb) { try { URL.revokeObjectURL(p.thumb); } catch (e) { /* ignore */ } } }
  function removePic(id) {
    S.pics = S.pics.filter(function (p) { if (p.id === id) dropThumb(p); return p.id !== id; });
    renderTray();
  }
  function clearPics() { S.pics.forEach(dropThumb); S.pics = []; renderTray(); }

  function readAsDataUrl(blob) {
    return new Promise(function (resolve, reject) {
      var fr = new FileReader();
      fr.onload = function () { resolve(String(fr.result)); };
      fr.onerror = function () { reject(new Error("The file could not be read.")); };
      fr.readAsDataURL(blob);
    });
  }
  function loadImage(file) {
    /* a data: URL, never a blob: one: the page's Content-Security-Policy allows images from 'self' and data: only */
    return readAsDataUrl(file).then(function (u) {
      return new Promise(function (resolve, reject) {
        var im = new Image();
        im.onload = function () { resolve(im); };
        im.onerror = function () { reject(new Error("This picture could not be opened.")); };
        im.src = u;
      });
    });
  }
  /* shrink a picture so its long side is at most 1600 px (png stays png, others become jpeg 0.85); a small one goes as it is.
     A gif that is not too big is never redrawn, so it keeps its animation. Resolves with a data URL. */
  function prepareImage(file) {
    var mime = String(file.type || "").toLowerCase();
    if (mime === "image/gif" && file.size <= PIC_PASS_BYTES) return readAsDataUrl(file);
    return loadImage(file).then(function (im) {
      var plan = picPlan(mime, im.naturalWidth, im.naturalHeight, file.size);
      if (plan.passThrough) return readAsDataUrl(file);
      var c = document.createElement("canvas"); c.width = plan.w; c.height = plan.h;
      var ctx = c.getContext("2d");
      if (plan.type === "image/jpeg") { ctx.fillStyle = "#ffffff"; ctx.fillRect(0, 0, c.width, c.height); }
      ctx.drawImage(im, 0, 0, plan.w, plan.h);
      var url = c.toDataURL(plan.type, plan.quality);
      if (plan.type === "image/png" && url.length * 0.75 > 8 * 1024 * 1024) url = c.toDataURL("image/jpeg", 0.85);   /* a very detailed png: a jpeg is far smaller */
      return url;
    });
  }
  function addPictures(files, source) {
    var all = Array.prototype.slice.call(files || []);
    var list = all.filter(function (f) { return f && picIsImage(f.type); });
    if (!list.length) { if (all.length) toast("Trigami can use png, jpeg, gif and webp pictures.", true); return; }
    list.forEach(function (f) {
      if (S.pics.length >= PIC_MAX_COUNT) { toast("You can add up to " + PIC_MAX_COUNT + " pictures to one message.", true); return; }
      var p = { id: ++picSeq, name: f.name || "picture", status: "uploading", path: "", url: "", thumb: "", error: "" };
      S.pics.push(p); renderTray();
      prepareImage(f).then(function (dataUrl) { p.thumb = dataUrl; renderTray(); return api("POST", "/api/attachments", picUploadBody(dataUrl, p.name, source)); })
        .then(function (r) { p.status = "ok"; p.path = r.path; p.url = r.url || picUrl(r.path); renderTray(); })
        .catch(function (e) {
          p.status = "error";
          p.error = e && e.status ? picErrorText(e.status, e.message) : "Trigami could not read that picture. It works with png, jpeg, gif and webp.";
          renderTray();
        });
    });
  }
  /* "Build with a team" (build 127): up to three models on the person's own hardware take turns on one job, and an optional
     Extra model that is another one than the Plan and Check models. */
  var TEAM_ROLES = [["plan", "Plan with"], ["build", "Build with"], ["check", "Check with"], ["extra", "Extra model (optional)"]];
  var TEAM_EXTRA_HINT = "Gives a third opinion on the plan and checks the finished project a second time.";
  var TEAM_WHEN_HINT = "For long or hard projects that one model struggles with. Takes longer than one model.";
  function teamDialog() {
    api("GET", "/api/job/team").then(function (r) {
      var input = $("#task-input"), typed = input ? input.value : "", models = r.models || [], picks = {}, rec;
      var goal = h("textarea", { id: "team-goal", rows: 4 });
      goal.value = typed.replace(/^\s*\/job(\s|$)/, "").trim();
      var fields = TEAM_ROLES.map(function (role) {
        var extra = role[0] === "extra";
        var options = (extra ? [{ name: "", label: "None" }] : []).concat(models);
        var sel = picks[role[0]] = h("select", { id: "team-" + role[0], attrs: extra ? { "aria-describedby": "team-extra-hint" } : {},
          on: { change: freeExtra } }, options.map(function (m) { return h("option", { value: m.name, text: m.label }); }));
        sel.value = r.pick[role[0]] || "";
        return h("div", { cls: "field" }, h("label", { cls: "lab", for: "team-" + role[0], text: role[1] }), sel,
          extra ? h("p", { cls: "hint", id: "team-extra-hint", text: TEAM_EXTRA_HINT }) : null);
      });
      /* a model that plans or checks already is no extra pair of eyes: it cannot be picked there */
      function freeExtra() {
        if (!picks.extra) return;
        var taken = [picks.plan.value, picks.check.value];
        [].forEach.call(picks.extra.options, function (o) { o.disabled = !!o.value && taken.indexOf(o.value) >= 0; });
        if (picks.extra.value && taken.indexOf(picks.extra.value) >= 0) picks.extra.value = "";
      }
      freeExtra();
      var err = h("p", { cls: "status-bad", attrs: { role: "alert" } });
      var start = h("button", { type: "button", cls: "btn primary", text: "Start", disabled: !models.length, on: { click: go } });
      function go() {
        if (!goal.value.trim()) { err.textContent = "Say what to build first."; goal.focus(); return; }
        start.disabled = true; err.textContent = "";
        var team = { plan: picks.plan.value, build: picks.build.value, check: picks.check.value, extra: picks.extra.value };
        api("POST", "/api/job/start", { goal: goal.value, model: team.build, team: team }).then(function () {
          closeDialog(rec);
          if (input && input.value === typed) { input.value = ""; input.dispatchEvent(new Event("input", { bubbles: true })); }
        }).catch(function (e) { start.disabled = false; err.textContent = (e && e.message) || "Something went wrong"; });
      }
      var forget = r.saved ? h("button", { type: "button", cls: "btn ghost", text: "Stop using a team here", on: { click: function () {
        api("POST", "/api/job/team/forget", {}).then(function () { closeDialog(rec); toast("/job uses the picked model again in this project"); }).catch(fail);
      } } }) : null;
      var note = models.length ? "Models take turns, so each switch adds up to about two minutes." : "No model on your own hardware is set up. Add one on the Models screen.";
      rec = openDialog({ title: "Build with a team", cls: "narrow",
        body: h("div", null, h("p", { cls: "hint", id: "team-when-hint", text: TEAM_WHEN_HINT }), h("div", { cls: "field" }, h("label", { cls: "lab", for: "team-goal", text: "What to build" }), goal), fields, h("p", { cls: "hint", text: note }), err),
        foot: h("div", { cls: "dialog-foot" }, forget, h("button", { type: "button", cls: "btn", text: "Cancel", on: { click: function () { closeDialog(rec); } } }), start),
        focus: function () { return goal; } });
    }).catch(fail);
  }
  TRI.composerMenu.push({ id: "team", label: "Build with a team", onClick: teamDialog });

  /* build 69 (A0): the composer's "+" menu, built from Trigami.composerMenu (hidden while nothing is registered). It reuses the pin menu's look. */
  function renderComposerMenu() {
    var host = $("#composer-extra");
    if (!host) return;
    clear(host);
    var items = trigamiMenuItems(TRI);
    host.hidden = !items.length;
    if (!items.length) return;
    if (currentLayout() === "clean") {   /* build 69 (C1): the entries sit straight in the message box's menu, no "+" inside it */
      var list = h("div", { cls: "composer-inline", attrs: { role: "group", "aria-label": "More" } });
      items.forEach(function (m) {
        list.appendChild(h("button", { type: "button", text: m.label, on: { click: function () {
          closeComposerOpts();
          try { m.onClick({ api: api, h: h, toast: toast, input: $("#task-input") }); } catch (e) { /* a plug-in must not break the composer */ }
        } } }));
      });
      host.appendChild(list);
      return;
    }
    var btn = h("button", { type: "button", cls: "btn icon ghost small pin-btn", text: "+", title: "More", attrs: { "aria-haspopup": "true", "aria-expanded": "false", "aria-label": "More" } });
    var menu = h("div", { cls: "pin-menu", hidden: true, attrs: { role: "menu" } });
    function close() { menu.hidden = true; btn.setAttribute("aria-expanded", "false"); }
    items.forEach(function (m) {
      menu.appendChild(h("button", { type: "button", text: m.label, attrs: { role: "menuitem" }, on: { click: function () {
        close();
        try { m.onClick({ api: api, h: h, toast: toast, input: $("#task-input") }); } catch (e) { /* a plug-in must not break the composer */ }
      } } }));
    });
    btn.addEventListener("click", function () { menu.hidden = !menu.hidden; btn.setAttribute("aria-expanded", menu.hidden ? "false" : "true"); });
    host.appendChild(btn); host.appendChild(menu);
  }
  TRI.refresh = function () { try { renderComposerMenu(); updateStatus(); } catch (e) { /* ignore */ } };
  function initPictures() {
    var file = $("#pic-file"), col = $(".chat-col");
    $("#btn-attach").addEventListener("click", function () { file.click(); });
    file.addEventListener("change", function () { addPictures(file.files, "attach"); file.value = ""; });
    /* paste: only a pasted picture is taken over; pasted text goes in as usual */
    $("#task-input").addEventListener("paste", function (e) {
      var items = e.clipboardData && e.clipboardData.items, files = [];
      if (!items) return;
      for (var i = 0; i < items.length; i++) {
        if (items[i].kind === "file" && picIsImage(items[i].type)) { var f = items[i].getAsFile(); if (f) files.push(f); }
      }
      if (!files.length) return;
      e.preventDefault(); addPictures(files, "paste");
    });
    function hasFiles(e) { var t = e.dataTransfer && e.dataTransfer.types; return !!t && Array.prototype.indexOf.call(t, "Files") >= 0; }
    ["dragenter", "dragover"].forEach(function (ev) {
      col.addEventListener(ev, function (e) { if (!hasFiles(e)) return; e.preventDefault(); col.classList.add("dropping"); });
    });
    col.addEventListener("dragleave", function (e) { if (!e.relatedTarget || !col.contains(e.relatedTarget)) col.classList.remove("dropping"); });
    col.addEventListener("drop", function (e) { if (!hasFiles(e)) return; e.preventDefault(); col.classList.remove("dropping"); addPictures(e.dataTransfer.files, "drop"); });
    /* a file dropped anywhere else must not make the browser leave the app and open it */
    window.addEventListener("dragover", function (e) { if (hasFiles(e)) e.preventDefault(); });
    window.addEventListener("drop", function (e) { if (hasFiles(e)) e.preventDefault(); });
    renderTray();
  }

  /* the answer {ok:false, needs_vision} is not an error: a friendly card with a way forward */
  function showNeedsVision(nv) {
    var v = needsVisionView(nv);
    var card = h("div", { cls: "msg system pic-card", attrs: { role: "status" } },
      h("h3", { text: "This model cannot look at pictures yet" }), h("p", { text: v.message }));
    if (v.name) {
      card.appendChild(h("p", null, h("strong", { text: "Suggested vision model: " + v.name + (v.size ? " (" + v.size + ")" : "") })));
      if (v.why) card.appendChild(h("p", { text: v.why }));
      if (v.how) card.appendChild(h("p", { text: v.how }));
    }
    card.appendChild(h("p", { cls: "hint", text: "Your message and pictures are still in the box. Send them again once a vision model is set up." }));
    card.appendChild(h("div", { cls: "row" },
      h("button", { type: "button", cls: "btn primary small", text: "Open Settings > Models", on: { click: function () { showScreen("models", { anchor: "models.vision" }); } } }),
      h("button", { type: "button", cls: "btn small", text: "Dismiss", on: { click: function () { if (card.parentNode) card.parentNode.removeChild(card); } } })));
    pushChat(card);
  }

  /* ---- the model picker by the text box: any model for the next messages, with its state in plain words ---- */
  function pickedModel() {
    var pin = (S.mstate && S.mstate.pin) || {};
    return S.nextModel || pin.chat || pin.project || (S.st && S.st.model) || "";
  }
  function refreshModelState() {
    return api("GET", "/api/models/state").then(function (r) { S.mstate = r; renderModelSelect(); renderPin(); renderTray(); return r; })
      .catch(function () { /* the picker works without the labels */ });
  }
  function renderPin() {
    updatePreview();
    renderReasoningSelect();   /* build 121: the level belongs to the picked model */
    modelTooltip();
    var b = $("#model-pin"); if (!b) return;
    var pin = (S.mstate && S.mstate.pin) || {}, on = !!(pin.chat || pin.project);
    b.setAttribute("data-pinned", on ? "1" : "0");
    var words = modelPinText(pin, S.st && S.st.model_labels);
    b.title = on ? words : "Pin a model to this chat or project";
    b.setAttribute("aria-label", on ? words : "Pin a model");
  }
  function closePinMenu() { var m = $("#pin-menu"); if (m) m.hidden = true; var b = $("#model-pin"); if (b) b.setAttribute("aria-expanded", "false"); }
  function setPin(scope, model) {
    return withCostlyConfirm(function (conf) {
      return api("PUT", "/api/models/pin", conf ? { scope: scope, model: model, confirm: true } : { scope: scope, model: model });
    }, askConfirm, modelLabel(model)).then(function (r) {
      if (r && r.canceled) return refreshModelState();
      toast(model ? "Pinned " + modelLabel(model) + " to this " + scope + "." : "Unpinned from this " + scope + ".");
      if (!model) S.nextModel = "";
      return refreshModelState();
    }).catch(fail);
  }
  function openPinMenu() {
    var menu = $("#pin-menu"), pin = (S.mstate && S.mstate.pin) || {}, chosen = pickedModel();
    if (!chosen) { toast("Add a model first."); return; }
    clear(menu);
    menu.appendChild(h("div", { cls: "pin-title", text: "Model: " + modelLabel(chosen) }));
    function item(text, scope, model) { return h("button", { type: "button", attrs: { role: "menuitem" }, text: text, on: { click: function () { closePinMenu(); setPin(scope, model); } } }); }
    menu.appendChild(item("Pin to this chat", "chat", chosen));
    menu.appendChild(item("Pin to this project", "project", chosen));
    if (pin.chat) menu.appendChild(item("Unpin from this chat (" + modelLabel(pin.chat) + ")", "chat", ""));
    if (pin.project) menu.appendChild(item("Unpin from this project (" + modelLabel(pin.project) + ")", "project", ""));
    menu.hidden = false;
    $("#model-pin").setAttribute("aria-expanded", "true");
    var first = menu.querySelector("button"); if (first) first.focus();
  }
  function initModelPicker() {
    var sel = $("#model-select");
    sel.addEventListener("pointerdown", refreshModelState);
    sel.addEventListener("focus", refreshModelState);
    sel.addEventListener("change", function (e) { S.nextModel = e.target.value; renderPin(); updateStatus(); wakeEarly("select"); });
    /* build 67: the open list shows the full lines, the closed box only the name (phone) */
    ["pointerdown", "mousedown", "focus"].forEach(function (ev) { sel.addEventListener(ev, function () { sel.setAttribute("data-open", "1"); modelNameOnly(sel); }); });
    ["blur", "change"].forEach(function (ev) { sel.addEventListener(ev, function () { sel.removeAttribute("data-open"); modelNameOnly(sel); }); });
    window.addEventListener("resize", function () { modelNameOnly(sel); });
    $("#model-pin").addEventListener("click", function () { if ($("#pin-menu").hidden) openPinMenu(); else closePinMenu(); });
    document.addEventListener("click", function (e) { if (!$("#pin-menu").hidden && e.target.closest && !e.target.closest(".pin-wrap")) closePinMenu(); });
    document.addEventListener("keydown", function (e) { if (e.key === "Escape" && !$("#pin-menu").hidden) { closePinMenu(); $("#model-pin").focus(); } });
  }

  /* ---- the red camera bar: on every screen whenever the server says the camera is on ---- */
  function applyCamera(cam) {
    cam = cam || {};
    S.cam = { on: !!cam.on, source: cam.source || "", mode: cam.mode || S.cam.mode || "snapshot" };
    var v = camBarView(cam), bar = $("#camera-bar");
    if (bar) { bar.hidden = !v.visible; $("#camera-bar-text").textContent = v.text; }
    document.body.setAttribute("data-camera", S.cam.on ? "on" : "off");
    if (window.TrigamiEyes && window.TrigamiEyes.cameraSync) window.TrigamiEyes.cameraSync(cam);
  }
  function pollCamera() { return api("GET", "/api/camera").then(applyCamera).catch(function () { /* quiet */ }); }
  function stopCameraNow() {
    if (window.TrigamiEyes && window.TrigamiEyes.cameraStop) return window.TrigamiEyes.cameraStop();
    return api("POST", "/api/camera/stop", {}).then(applyCamera).catch(fail);
  }
  /* a page that is closing: let go of the camera and tell the server (a fetch that outlives the page, with the token header) */
  function cameraStopOnLeave() {
    try { fetch("/api/camera/stop", { method: "POST", keepalive: true, credentials: "same-origin", headers: { "X-Trigami-Token": TOKEN, "Content-Type": "application/json" }, body: "{}" }); } catch (e) { /* ignore */ }
  }
  function initCameraBar() {
    $("#camera-bar-stop").addEventListener("click", function () { stopCameraNow(); });
    setInterval(pollCamera, 8000);
    document.addEventListener("visibilitychange", function () { if (!document.hidden) pollCamera(); });
    pollCamera();
  }

  /* ---- Models > Advanced > Vision model ---- */
  function secVision(box) {
    return Promise.all([api("GET", "/api/models/vision"), api("GET", "/api/models/state").catch(function () { return null; })]).then(function (res) {
      var r = res[0], ms = res[1], cfg = r.settings || {};
      var gpuOk = cfg.device === "gpu" && !!cfg.gpu_ok;
      clear(box);
      var err = h("div", { cls: "warnbox", hidden: true, attrs: { role: "alert" } });
      var panel = h("section", { cls: "panel vision-panel", attrs: { id: "vision-panel", "data-setting": "models.vision" } },
        h("h2", { text: "Vision model" }),
        h("p", { cls: "hint", text: "Your main model does everything by default. If it cannot look at pictures, a vision model can look for it. This is optional." }));
      var warnTxt = ms && ms.vision && ms.vision.device_warning;
      if (warnTxt) panel.appendChild(h("div", { cls: "warnbox", text: warnTxt }));
      if (typeof r.free_ram_gb === "number") panel.appendChild(h("p", { cls: "hint", text: "Free memory right now: " + (Math.round(r.free_ram_gb * 10) / 10) + " GB." }));
      var rec = r.recommended;
      if (rec && rec.name && !r.auto_choice) panel.appendChild(h("p", { cls: "hint", text: "Suggested: " + rec.name + (rec.size_gb ? " (" + rec.size_gb + " GB)" : "") + (rec.why ? ". " + rec.why : "") + (rec.how ? " " + rec.how : "") }));

      var mode = cfg.mode || "on_demand", device = cfg.device === "gpu" ? "gpu" : "cpu";
      function opt(name, val, label, hint, checked, onPick) {
        var rb = h("input", { type: "radio", name: name, value: val, checked: checked, on: { change: function () { onPick(val); } } });
        return h("label", { cls: "opt" }, rb, h("span", null, h("span", { text: label }), h("span", { cls: "hint", text: hint })));
      }
      var modeBox = h("div", { attrs: { role: "radiogroup", "aria-label": "When to use the vision model" } },
        [["off", "Off", "Pictures go to your main model only. If it cannot see them, Trigami tells you."],
          ["on_demand", "On demand (default)", "The vision model starts only when a picture needs it."],
          ["always", "Always loaded", "It stays ready, so pictures are quick, but it uses memory all the time."]].map(function (o) {
          return opt("vision-mode", o[0], o[1], o[2], mode === o[0], function (v) { mode = v; });
        }));
      panel.appendChild(field("When should it be used?", modeBox, null, null, "models.vision.mode"));

      var cands = r.candidates || [];
      var msel = h("select", { id: "vision-model" });
      msel.appendChild(h("option", { value: "", text: "Auto (recommended)" + (r.auto_choice ? ": " + modelLabel(r.auto_choice) : "") }));
      cands.forEach(function (c) { msel.appendChild(h("option", { value: c.name, text: modelLabel(c.name) + (c.local ? " (on this computer)" : " (online)") + (c.sees === "no" ? " - text only" : "") })); });
      msel.value = cfg.model || "";
      if (msel.value !== (cfg.model || "")) msel.value = "";
      panel.appendChild(field("Which model?", msel, null, "Auto picks the best choice you have. Online models send your picture over the internet.", "models.vision.model"));

      var ssel = h("select", { id: "vision-strategy" });
      [["auto", "Auto (recommended)"], ["side_by_side", "Side by side"], ["swap", "Swap models"]].forEach(function (o) { ssel.appendChild(h("option", { value: o[0], text: o[1] })); });
      ssel.value = cfg.strategy || "auto";
      var nowWords = r.strategy_now === "swap" ? "Swap models" : r.strategy_now === "side_by_side" ? "Side by side" : "";
      panel.appendChild(field("How should the two models share this computer?", ssel, null, null, "models.vision.strategy"));
      panel.appendChild(h("ul", { cls: "hint" },
        h("li", { text: "Auto: Trigami decides from your free memory." + (nowWords ? " Right now that means: " + nowWords + "." : "") }),
        h("li", { text: "Side by side: both models stay loaded. Quick, but it uses more memory." }),
        h("li", { text: "Swap models: your main model steps aside while the vision model works, then comes back. Slower, but it needs less memory." })));

      var linger = h("input", { type: "number", id: "vision-linger", min: "0", max: "3600", step: "1", value: String(cfg.linger_s != null ? cfg.linger_s : 120) });
      panel.appendChild(field("Keep the vision model for this many seconds after use", linger, null, "0 switches back to your main model at once. Only matters when models swap. The usual is 120.", "models.vision.linger"));

      var devBox = h("div", { attrs: { role: "radiogroup", "aria-label": "Where the vision model runs" } });
      var cpuRb, gpuRb;
      function devOpt(val, label, hint) {
        var rb = h("input", { type: "radio", name: "vision-device", value: val, checked: device === val });
        rb.addEventListener("change", function () {
          if (val === "cpu") { device = "cpu"; gpuOk = false; return; }
          askConfirm({ title: "Use the graphics card?", message: "A vision model on a graphics card slows your main model by about 40 percent. Use the CPU unless you have a lot of spare video memory.", confirmLabel: "Use the graphics card", danger: true }).then(function (ok) {
            if (ok) { device = "gpu"; gpuOk = true; } else { device = "cpu"; gpuOk = false; cpuRb.checked = true; }
          });
        });
        if (val === "cpu") cpuRb = rb; else gpuRb = rb;
        return h("label", { cls: "opt" }, rb, h("span", null, h("span", { text: label }), h("span", { cls: "hint", text: hint })));
      }
      devBox.appendChild(devOpt("cpu", "CPU and RAM only (default)", "Safe for your main model."));
      devBox.appendChild(devOpt("gpu", "Graphics card", "Faster pictures, but it can slow your main model a lot."));
      panel.appendChild(field("Where does it run?", devBox, null, null, "models.vision.device"));

      var save = h("button", { type: "button", cls: "btn primary", text: "Save" });
      save.addEventListener("click", function () {
        err.hidden = true; save.disabled = true;
        var body = { settings: visionSettings({ mode: mode, model: msel.value, strategy: ssel.value, linger_s: linger.value, device: device }, gpuOk) };
        api("PUT", "/api/models/vision", body).then(function () { toast("Saved the vision model settings"); save.disabled = false; return Promise.all([refreshModelState(), secVision(box)]); })
          .catch(function (x) { save.disabled = false; err.hidden = false; err.textContent = x.message; });
      });
      panel.appendChild(err);
      panel.appendChild(h("div", { cls: "row" }, save));
      box.appendChild(panel);
    });
  }

  /* ================= tools for the next run (Steps and details panel) ================= */
  /* build 66 (D1): the plain warning shown under the Braveheart switch and in its confirm dialog. Text only. */
  var BRAVEHEART_WARNING = "With Braveheart on, Trigami answers its own question cards, so a malicious web page or file could get it to read or change anything on this computer that a restriction line does not hold back. With the defaults, three protections stay on: Trigami's own settings, its program files, and commands that wipe a drive.";
  var TOOL_LABELS = {
    plan: ["Plan", "Thinks through the steps before acting. Always on."],
    shell: ["Shell commands", "Runs commands inside the project sandbox."],
    read_file: ["Read files", "Reads files in the project and its extra folders."],
    write_file: ["Write files", "Creates, changes or deletes files in the project."],
    edit_file: ["Edit files", "Changes part of a file in the project. Turned off with Write files."],
    fetch_url: ["Fetch web pages", "Reads a web page you or the task names."],
    web_search: ["Search the web", "Looks things up on DuckDuckGo (or Keenable, if DuckDuckGo turns it away) when it is unsure, then reads a result."],
    remember: ["Remember", "Saves a note for future chats, after you approve the text."],
    forget: ["Forget", "Removes a saved note, after you approve."],
    skill_propose: ["Draft skills after tasks", "Lets Trigami draft a skill after a multi-step task. Turning this off turns the after-task skill draft off too."],
    ask_for_help: ["Ask for help", "Hands this step to the fallback model when the main model is not sure."],
    remote_run: ["Run on a network machine", "Runs a command on a machine you added under Network machines."],
    remote_read_file: ["Read on a network machine", "Reads a file inside that machine's allowed folders."],
    remote_write_file: ["Write on a network machine", "Writes a file there, unless the machine is read only."],
    remote_edit_file: ["Edit on a network machine", "Changes part of a file there. Turning Write on a network machine off turns this off too."],
    remote_list_dir: ["List on a network machine", "Lists a folder inside that machine's allowed folders."]
  };
  function fillTools() {
    var box = $("#tools-body"); if (!box) return;
    clear(box);
    box.appendChild(h("p", { cls: "hint", text: "What the assistant may use in your next message. Switch one off to keep it out of the next run; approval cards still apply." }));
    var tl = h("div", { cls: "toggle-list" });
    ((S.st && S.st.tools) || []).forEach(function (t) {
      var locked = t.name === "plan";
      var cb = h("input", { type: "checkbox", checked: !!t.enabled, disabled: locked, attrs: { "aria-label": t.name } });
      cb.addEventListener("change", function () {
        var off = [];
        tl.querySelectorAll("input[data-tool]").forEach(function (i) { if (!i.checked) off.push(i.getAttribute("data-tool")); });
        api("POST", "/api/tools", { off: off }).then(function () { return refreshState(); }).catch(function (e) { cb.checked = !cb.checked; fail(e); });
      });
      cb.setAttribute("data-tool", t.name);
      var info = TOOL_LABELS[t.name] || [t.name.replace(/_/g, " "), ""];
      var lab = h("span", { cls: "lab" }, h("span", { text: info[0] + (locked ? " (always on)" : "") }));
      if (info[1]) lab.appendChild(h("span", { cls: "hint", text: " " + info[1] }));
      lab.title = t.name;
      tl.appendChild(h("label", { cls: "setting-row" }, lab, h("span", { cls: "switch" }, cb, h("span", { cls: "track" }))));
    });
    box.appendChild(tl);
  }

  /* ================= details (tuning and health) ================= */
  function renderValue(v) {
    if (v == null) return h("span");
    if (Array.isArray(v)) {
      var ul = h("ul");
      v.forEach(function (x) { ul.appendChild(h("li", { text: typeof x === "string" ? x : pretty(x) })); });
      return ul;
    }
    if (typeof v === "object") {
      var ul2 = h("ul");
      Object.keys(v).forEach(function (k) { ul2.appendChild(h("li", { text: k.replace(/_/g, " ") + ": " + (typeof v[k] === "string" ? v[k] : pretty(v[k])) })); });
      return ul2;
    }
    return h("p", { text: String(v) });
  }

  function fillDetails(target) {
    clear(target);
    target.appendChild(h("p", { text: (S.st && S.st.tuning_line) || "Tunes itself on the first run" }));
    api("GET", "/api/advanced").then(function (a) {
      if (a.tuning) { target.appendChild(h("h4", { text: "Tuning" })); target.appendChild(renderValue(a.tuning)); }
      if (a.health) { target.appendChild(h("h4", { text: "Health" })); target.appendChild(renderValue(a.health)); }
      if (!a.tuning && !a.health) target.appendChild(h("p", { cls: "hint", text: "Nothing more to show yet. Details appear after the first run." }));
    }).catch(function (e) { target.appendChild(h("p", { cls: "status-bad", text: e.message })); });
  }

  function openDetails() {
    var body = h("div", { cls: "details-body" });
    openDialog({ title: "Tuned for your model", body: body, cls: "narrow" });
    fillDetails(body);
  }

  /* ================= screens ================= */
  var SCREENS = {
    chat: { title: "Chat" }, projects: { title: "Projects" }, machines: { title: "Machines" },
    models: { title: "Models" }, activity: { title: "Activity" }, wisdom: { title: "Wisdom" }, settings: { title: "Settings" }
  };

  function panel(title, kids, cls) {
    return h("section", { cls: "panel" + (cls ? " " + cls : "") }, title ? h("h2", { text: title }) : null, kids);
  }
  /* "More options": closed in Simple, open in Advanced. Pass auto=false for a fold that always starts closed. */
  function moreFold(label, auto) {
    var d = h("details", { cls: "more" }, h("summary", { text: label || "More options" }));
    if (auto !== false) { d.setAttribute("data-auto", "1"); d.open = isAdvanced(); }
    return d;
  }
  function pageIntro(text) { return h("p", { cls: "hint page-intro", text: text }); }
  function loadFail(box) { return function (e) { box.appendChild(h("p", { cls: "status-bad", text: (e && e.message) || "Could not load this screen" })); }; }

  function showScreen(id, opts) {
    opts = opts || {};
    if (!SCREENS[id]) id = "chat";
    S.screen = id;
    paintRunOverview();
    if (id === "chat") wakeEarly("open");   /* build 61 */
    if (id === "chat" && PT) PT.refresh();   /* build 81 */
    document.body.setAttribute("data-screen", id);
    if (id !== "projects" && opts.view === "list") S.projView = null;
    Object.keys(SCREENS).forEach(function (k) { var el = $("#screen-" + k); if (el) el.hidden = k !== id; });
    document.querySelectorAll("#nav .nav-item").forEach(function (b) {
      if (b.getAttribute("data-screen") === id) b.setAttribute("aria-current", "page"); else b.removeAttribute("aria-current");
    });
    $("#btn-settings").setAttribute("aria-pressed", id === "settings" ? "true" : "false");
    if (document.querySelector("#nav-more .nav-item[data-screen=\"" + id + "\"]") && !isPhoneWidth()) setNavMore(true); else if (isPhoneWidth()) setNavMore(false);   /* build 69 (C1) */
    var title = $("#screen-title");
    title.textContent = SCREENS[id].title;
    var done = null;
    if (id === "models" && !opts.view) S.modelsView = "models";
    if (id === "projects") done = renderProjects(opts);
    else if (id === "machines") done = renderMachines();
    else if (id === "models") done = renderModelsScreen(opts);
    else if (id === "activity") done = renderActivity();
    else if (id === "wisdom" && window.TrigamiWisdom) done = window.TrigamiWisdom.render($("#screen-wisdom"), { api: api, h: h, clear: clear, switchRow: switchRow, toast: toast, askConfirm: askConfirm, openSettings: openSettings });
    else if (id === "settings") done = renderSettings(opts);
    if (!opts.quiet) {
      if (id === "chat") $("#task-input").focus(); else title.focus();
    }
    return done;
  }

  function refreshAfterChange(section) {
    if (section === "models" && S.screen === "models" && !$("#screen-models .form-grid")) renderModelsScreen();
    else if ((section === "project" || section === "policy") && S.screen === "projects") renderProjects();
    if (section === "browser" && window.__browserRedraw) window.__browserRedraw();
    if (section === "chats" || section === "project") loadRecents();
    if (section === "project" && !S.msgCount) showEmpty();
  }

  /* ---- projects ---- */
  /* A project is a name and a folder, plus the user's own notes about it. The list is the front page;
     opening a project shows its page and makes it the one new tasks use. */
  var FOLDER_ICO = "M3.5 6.5h6l2 2h9v10h-17z";
  function icon(path, cls) {
    var svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 24 24"); svg.setAttribute("class", "ico" + (cls ? " " + cls : "")); svg.setAttribute("aria-hidden", "true");
    var p = document.createElementNS("http://www.w3.org/2000/svg", "path");
    p.setAttribute("d", path); svg.appendChild(p);
    return svg;
  }

  function renderProjects(opts) {
    opts = opts || {};
    var root = clear($("#screen-projects"));
    var holder = h("div"); root.appendChild(holder);
    if (opts.view === "list") S.projView = null;
    if (opts.anchor && S.st && S.st.project) S.projView = S.st.project.id;  /* a link to "Allowed folders" opens the active project */
    var p = S.projView ? projectDetail(holder, S.projView, opts) : projectList(holder);
    return p.then(function () { if (opts.anchor) flashSetting(opts.anchor); }).catch(function (e) {
      if (S.projView && e && e.status === 404) { S.projView = null; return renderProjects(); }
      loadFail(holder)(e);
    });
  }

  /* Search only the supplied display fields. Never inspect form values or fetch more data. */
  function listFilter(box, name, hint, rows, after) {
    if (rows.length < 3) return;
    var input = h("input", { type: "search", placeholder: hint, autocomplete: "off", attrs: { "aria-label": "Filter " + name } });
    var count = h("span", { cls: "hint", attrs: { role: "status" } });
    var reset = h("button", { cls: "btn small", type: "button", text: "Clear", hidden: true,
      on: { click: function () { input.value = ""; apply(); input.focus(); } } });
    var keys = rows.map(function (r) { return r.fields.join(" ").toLowerCase(); });
    function apply() {
      var terms = input.value.toLowerCase().trim().split(/\s+/), found = 0;
      rows.forEach(function (r, i) {
        var match = terms.every(function (term) { return keys[i].indexOf(term) >= 0; });
        if (match) found++;
        r.nodes.forEach(function (node) { node.hidden = !match; });
      });
      reset.hidden = !input.value;
      count.textContent = found ? found + " of " + rows.length + " " + name : "No matching " + name;
      if (after) after();
    }
    input.addEventListener("input", apply);
    box.appendChild(h("div", { cls: "list-filter" }, input, reset, count));
    apply();
  }

  function projectList(box) {
    /* build 81: the token totals come in parallel; a failure only leaves the chips off */
    var totalsReq = api("GET", "/api/usage/projects").then(function (r) { return (r && r.totals) || {}; }, function () { return {}; });
    return Promise.all([api("GET", "/api/projects"), totalsReq]).then(function (both) {
      var pr = both[0], totals = both[1], PTK = window.TrigamiProjTokens;
      clear(box);
      box.appendChild(h("div", { cls: "page-head" },
        h("div", null, h("h2", { cls: "page-h", text: "Your projects" }), pageIntro("Each project points to a folder on this computer. The assistant works inside that folder and asks before anything risky.")),
        h("button", { type: "button", cls: "btn primary", text: "New project", on: { click: function () { newProjectDialog(); } } })));
      var list = h("div", { cls: "proj-grid", attrs: { role: "list" } }), rows = [];
      (pr.projects || []).forEach(function (p) {
        var meta = h("div", { cls: "proj-meta" },
          p.active ? h("span", { cls: "chip", text: "Active" }) : null,
          h("span", { cls: "chip " + (p.profile === "trusted-machine" ? "bad" : "ok"), text: p.profile === "trusted-machine" ? "Trusted machine" : "Safe" }),
          !p.exists ? h("span", { cls: "chip bad", text: "Folder missing" }) : null,
          p.needs_you_count ? h("span", { cls: "chip needs-you", text: "Done, needs you" + (p.needs_you_count > 1 ? " (" + p.needs_you_count + ")" : "") }) : null,
          h("span", { cls: "chip muted", text: p.chats + (p.chats === 1 ? " chat" : " chats") }),
          PTK && Number(totals[p.id]) > 0 ? h("span", { cls: "chip muted proj-tokens", text: PTK.cardText(totals[p.id]), attrs: { title: PTK.cardTip(totals[p.id]) } }) : null);
        var card = h("button", { type: "button", cls: "proj-card" + (p.active ? " current" : ""), attrs: { role: "listitem" }, on: { click: function () { openProject(p.id); } } },
          h("span", { cls: "proj-top" }, icon(FOLDER_ICO), h("strong", { cls: "proj-name", text: p.name })),
          h("span", { cls: "proj-path", text: p.path }),
          p.description ? h("span", { cls: "proj-desc", text: p.description }) : null,
          meta);
        list.appendChild(card);
        rows.push({ nodes: [card], fields: [p.name, p.path, p.description, p.active ? "active" : "",
          p.exists ? "" : "folder missing", p.needs_you_count ? "needs you" : ""] });
      });
      listFilter(box, "projects", "Filter by project, folder or status", rows);
      box.appendChild(list);
    });
  }

  /* Opening a project makes it the active one (unless a task is running, which keeps the old one). */
  function openProject(id) {
    var wasActive = S.st && S.st.project && S.st.project.id === id;
    var step = wasActive ? Promise.resolve() : api("POST", "/api/projects/" + encodeURIComponent(id) + "/activate", {}).catch(function (e) { toast(e.message, true); });
    return step.then(function () { return refreshState(); }).then(function () {
      S.projView = id;
      return showScreen("projects", { quiet: false });
    });
  }

  function fmtAgo(ts) {
    var s = Math.max(0, Date.now() / 1000 - Number(ts || 0));
    if (s < 90) return "just now";
    if (s < 3600) return Math.round(s / 60) + " min ago";
    if (s < 86400) return Math.round(s / 3600) + " h ago";
    if (s < 86400 * 14) return Math.round(s / 86400) + " days ago";
    try { return new Date(ts * 1000).toLocaleDateString(); } catch (e) { return ""; }
  }

  function projectDetail(box, id) {
    return Promise.all([api("GET", "/api/projects/" + encodeURIComponent(id)), api("GET", "/api/chats?project=" + encodeURIComponent(id)),
                        api("GET", "/api/browsers").catch(function () { return { browsers: [] }; })]).then(function (res) {
      var p = res[0], chats = res[1].chats || [], extBrowsers = (res[2] && res[2].browsers) || [];
      clear(box);
      var isActive = !!(S.st && S.st.project && S.st.project.id === p.id);
      var redraw = function () { return refreshState().then(function () { return projectDetail(box, id); }); };

      box.appendChild(h("button", { type: "button", cls: "link back-link", text: "← All projects", on: { click: function () { S.projView = null; renderProjects(); } } }));
      box.appendChild(h("div", { cls: "page-head" },
        h("div", { cls: "proj-title" }, h("h2", { cls: "page-h", text: p.name }), isActive ? h("span", { cls: "chip", text: "Active" }) : null,
          p.description ? h("p", { cls: "hint", text: p.description }) : h("p", { cls: "hint", text: "No description yet." }),
          h("p", { cls: "hint", id: "proj-browser-line", text: "Browser: " + (p.browser_profile_words || "Trigami's own profile") })),
        h("div", { cls: "row" },
          h("button", { type: "button", cls: "btn small", text: "Edit name and description", on: { click: function () { editDetailsDialog(p, redraw); } } }),
          h("button", { type: "button", cls: "btn primary", text: "New chat here", disabled: !isActive || S.running, on: { click: function () { newChat().then(function () { showScreen("chat"); }); } } }))));
      if (!isActive) box.appendChild(h("p", { cls: "warnbox", text: S.running ? "A task is running, so this project is not the active one yet. Open it again when the task is done." : "This project is not active. Open it again to make it the one new tasks use." }));

      /* folder */
      var folder = h("section", { cls: "panel" },
        h("div", { cls: "panel-head" }, h("h2", { text: "Folder" }), p.exists ? null : h("span", { cls: "chip bad", text: "Missing" })),
        h("p", { cls: "folder-path", text: p.path }),
        h("p", { cls: "hint", text: p.machine ? "This project is on " + p.machine + " (see Works on), so the assistant does not use the files in this folder." : "The assistant works inside this folder. Changing the folder keeps this project's name, instructions and chats, and its safety level unless the new folder already has its own." }),
        h("div", { cls: "row" }, h("button", { type: "button", cls: "btn small", text: "Change folder", on: { click: function () {
          chooseFolder({ title: "Change folder for " + p.name, start: parentOf(p.path), confirmLabel: "Use this folder" }).then(function (picked) {
            if (!picked) return;
            api("PUT", "/api/projects/" + encodeURIComponent(p.id), { path: picked }).then(function () { toast("Folder changed"); return redraw(); }).catch(fail);
          });
        } } })));
      box.appendChild(folder);
      box.appendChild(worksOnPanel(p, redraw));

      /* safety level */
      var sel = h("select", { id: "proj-profile", attrs: { "aria-label": "Safety level" } },
        h("option", { value: "safe", text: "Safe: asks before risky things" }), h("option", { value: "trusted-machine", text: "Trusted machine: skips most questions" }));
      sel.value = p.profile === "trusted-machine" ? "trusted-machine" : "safe";
      sel.addEventListener("change", function () {
        var want = sel.value;
        var go = function () {
          api("PUT", "/api/projects/" + encodeURIComponent(p.id) + "/access", { profile: want, confirmed: want === "trusted-machine" }).then(function () { toast("Safety level saved. It applies on the next task."); return redraw(); }).catch(function (e) { sel.value = p.profile; fail(e); });
        };
        if (want === "trusted-machine") askConfirm({ title: "Use the trusted machine level?", message: "The assistant will stop asking before it changes files or runs commands in this project. Use it only on a computer you are happy to risk.", confirmLabel: "Use trusted machine", danger: true }).then(function (ok) { if (ok) go(); else sel.value = p.profile; });
        else go();
      });
      box.appendChild(h("section", { cls: "panel", attrs: { "data-setting": "safety.profile" } },
        h("h2", null, "Safety level ", tip("profile")), h("div", { cls: "field" }, sel),
        h("div", { cls: "row" }, h("button", { type: "button", cls: "btn small ghost", text: "More safety settings", on: { click: function () { openSettings("safety"); } } }))));

      /* browser profile (build 36): Trigami's own clean profile, or the person's own Edge or Chrome */
      var bsel = h("select", { id: "proj-browser", attrs: { "aria-label": "Browser profile" } },
        h("option", { value: "own", text: "Trigami's own profile (clean, nothing signed in)" }),
        h("option", { value: "edge", text: "My own Edge profile (signed in as me)" }),
        h("option", { value: "chrome", text: "My own Chrome profile (signed in as me)" }));
      extBrowsers.forEach(function (b) { bsel.appendChild(h("option", { value: "ext:" + b.id, text: "My browser (extension): " + (b.name || "browser") + (b.connected ? "" : " (not connected now)") })); });
      bsel.value = (p.browser_profile_is_default && p.browser_profile_effective) ? p.browser_profile_effective : (p.browser_profile || "own");
      bsel.addEventListener("change", function () {
        var want = bsel.value;
        var go = function () {
          api("PUT", "/api/projects/" + encodeURIComponent(p.id), { browser_profile: want, confirmed: want !== "own" }).then(function () { toast("Browser profile saved. It applies on the next task."); return redraw(); }).catch(function (e) { bsel.value = p.browser_profile || "own"; fail(e); });
        };
        if (want === "own") { go(); return; }
        if (want.indexOf("ext:") === 0) {
          askConfirm({ title: "Use your browser through the extension?", message: "The assistant will browse in your own, signed-in browser (in its own Trigami window), on the sites you allow in the extension. It asks you before it posts, sends, pays or changes an account, and never types a password. A malicious web page could still try to trick it, so use this only for a project you trust. If the browser is not connected, the task says so instead of using another browser.", confirmLabel: "Use my browser", danger: true }).then(function (ok) { if (ok) go(); else bsel.value = p.browser_profile || "own"; });
          return;
        }
        var name = want === "edge" ? "Edge" : "Chrome";
        askConfirm({ title: "Use your own " + name + " profile?", message: "The assistant will be able to see and act in every site you are signed in to in " + name + ", and a malicious web page could try to trick it into doing something there. Use this only for a project you trust, and keep anything sensitive in a separate browser profile. Close " + name + " before a task uses it.", confirmLabel: "Use my " + name + " profile", danger: true }).then(function (ok) {
          if (ok) go(); else bsel.value = p.browser_profile || "own";
        });
      });
      box.appendChild(h("section", { cls: "panel", attrs: { "data-setting": "projects.browser" } },
        h("h2", null, "Browser profile"),
        h("p", { cls: "hint", text: "Which profile the assistant's web browser uses in this project. Its own profile is clean and has nothing signed in. Worker tasks always use Trigami's own profile." }),
        h("div", { cls: "field" }, bsel),
        (p.browser_profile && p.browser_profile.indexOf("ext:") === 0) ? h("p", { cls: "warnbox", text: "Your browser is used through the Trigami extension: the assistant can see and act in the sites you allowed, signed in as you. It asks first before posting, sending, paying or changing an account, and never types a password. Press Stop in the extension or in Settings > Connections at any time." }) : (p.browser_profile && p.browser_profile !== "own") ? h("p", { cls: "warnbox", text: "Your own " + (p.browser_profile === "edge" ? "Edge" : "Chrome") + " profile is in use: the assistant can see and act in your signed-in sites, and a web page could try to trick it. Trigami never copies the profile and never reads your saved passwords. If " + (p.browser_profile === "edge" ? "Edge" : "Chrome") + " is open, the assistant asks you to close it first." }) : null));

      /* extra folders */
      var staged =(p.extra_roots || []).map(function (r) { return { path: r.path, mode: r.mode }; });
      var original = JSON.stringify(staged);
      var rootsWrap = h("section", { cls: "panel", attrs: { "data-setting": "projects.roots" } });
      rootsWrap.appendChild(h("h2", null, "Extra folders it may use ", tip("roots")));
      rootsWrap.appendChild(h("p", { cls: "hint", text: "Besides the project folder, the assistant may look at (or change) these folders. Leave this empty to keep it to the project folder." }));
      var rootsList = h("div"), saveRow = h("div", { cls: "row" });
      rootsWrap.appendChild(rootsList); rootsWrap.appendChild(saveRow); box.appendChild(rootsWrap);
      function drawRoots() {
        clear(rootsList); clear(saveRow);
        staged.forEach(function (r, i) {
          var msel = h("select", { attrs: { "aria-label": "Access for " + r.path } }, h("option", { value: "ro", text: "Read only" }), h("option", { value: "rw", text: "Read and write" }));
          msel.value = r.mode;
          msel.addEventListener("change", function () { r.mode = msel.value; drawRoots(); });
          rootsList.appendChild(h("div", { cls: "root-item" }, h("span", { cls: "badge " + r.mode, text: r.mode }), h("span", { cls: "path", text: r.path }), msel,
            h("button", { type: "button", cls: "btn small deny", text: "Remove", attrs: { "aria-label": "Remove " + r.path }, on: { click: function () { staged.splice(i, 1); drawRoots(); } } })));
        });
        if (!staged.length) rootsList.appendChild(h("p", { cls: "hint", text: "No extra folders." }));
        var dirty = JSON.stringify(staged) !== original;
        saveRow.appendChild(h("button", { type: "button", cls: "btn small", text: "Add a folder", on: { click: function () {
          chooseFolder({ title: "Add a folder the assistant may use", start: parentOf(p.path), confirmLabel: "Add this folder" }).then(function (picked) {
            if (!picked) return;
            api("POST", "/api/projects/check", { path: picked }).then(function (c) {
              if (!c.ok) { toast(c.problem, true); return; }
              if (!staged.some(function (s) { return s.path === c.path; })) staged.push({ path: c.path, mode: "ro" });
              drawRoots();
            }).catch(fail);
          });
        } } }));
        saveRow.appendChild(h("button", { type: "button", cls: "btn small primary", text: "Save folders", disabled: !dirty, on: { click: function () {
          var lines = h("ul");
          staged.forEach(function (r) { lines.appendChild(h("li", { text: r.path + " (" + (r.mode === "rw" ? "read and write" : "read only") + ")" })); });
          if (!staged.length) lines.appendChild(h("li", { text: "No extra folders: only the project folder." }));
          askConfirm({ title: "Save these folders?", message: "Besides the project folder, the assistant will be able to use exactly these. It takes effect on the next task.", details: lines, confirmLabel: "Save folders" }).then(function (ok) {
            if (!ok) return;
            api("PUT", "/api/projects/" + encodeURIComponent(p.id) + "/access", { extra_roots: staged }).then(function () { toast("Saved. Applies on the next task."); return redraw(); }).catch(fail);
          });
        } } }));
        if (dirty) saveRow.appendChild(h("span", { cls: "hint", text: "Not saved yet" }));
      }
      drawRoots();

      /* instructions */
      var max = p.max_instructions || 4000;
      var ta = h("textarea", { id: "proj-instructions", rows: 5, maxLength: max, value: p.instructions || "", placeholder: "For example: Use tabs, not spaces. Run the tests before you say a task is done. Never edit files in the build folder.", attrs: { "aria-describedby": "proj-instr-hint" } });
      var count = h("span", { cls: "hint", id: "proj-instr-count" });
      var saveI = h("button", { type: "button", cls: "btn small primary", text: "Save instructions", disabled: true });
      function upd() { count.textContent = ta.value.length + " of " + max + " characters"; saveI.disabled = ta.value === (p.instructions || ""); }
      ta.addEventListener("input", upd); upd();
      saveI.addEventListener("click", function () {
        api("PUT", "/api/projects/" + encodeURIComponent(p.id), { instructions: ta.value }).then(function () { toast("Instructions saved. They apply to the next task."); return redraw(); }).catch(fail);
      });
      box.appendChild(h("section", { cls: "panel" }, h("h2", { text: "Project instructions" }),
        h("p", { cls: "hint", id: "proj-instr-hint", text: "Your own standing instructions for this project. They are sent with every task here. They cannot turn off the safety questions." }),
        h("div", { cls: "field" }, ta), h("div", { cls: "row" }, saveI, count)));

      /* chats */
      var cl = h("div", { cls: "list" });
      chats.forEach(function (c) { cl.appendChild(chatRow(c, { big: true })); });
      if (!chats.length) cl.appendChild(h("p", { cls: "hint", text: "No chats yet. Start one and it will be listed here." }));
      box.appendChild(h("section", { cls: "panel" }, h("h2", { text: "Chats in this project" }), cl));

      /* remove */
      box.appendChild(h("section", { cls: "panel" }, h("h2", { text: "Remove project" }),
        h("p", { cls: "hint", text: "Removing only makes Trigami forget this project. Your folder and its files are never deleted." }),
        h("div", { cls: "row" }, h("button", { type: "button", cls: "btn small danger-soft", text: "Remove project…", on: { click: function () {
          askConfirm({ title: "Remove " + p.name + "?", message: "Trigami will forget this project. The folder " + p.path + " and everything in it stay exactly as they are, and so do your saved chats (they show again if you add the folder back).", confirmLabel: "Remove project", danger: true }).then(function (ok) {
            if (!ok) return;
            api("DELETE", "/api/projects/" + encodeURIComponent(p.id)).then(function () {
              toast("Project removed"); S.projView = null;
              return refreshState().then(function () { resetChatView(); loadRecents(); return renderProjects(); });
            }).catch(fail);
          });
        } } }))));
    });
  }

  /* build 125: the computer a project is on: this one, or a network machine that is on. A saved machine that is off still shows. The server checks
     the machine and the folder; its answer stays under the button. */
  function worksOnPanel(p, done) {
    var sel = h("select", { id: "proj-machine", attrs: { "aria-label": "Works on", "aria-describedby": "proj-machine-hint" } }, h("option", { value: "", text: "This computer" }));
    (p.machines || []).forEach(function (m) { sel.appendChild(h("option", { value: m.name, text: m.name + (m.on ? "" : " (off)") })); });
    sel.value = p.machine || "";
    var dir = h("input", { type: "text", id: "proj-machine-folder", maxLength: 1024, value: p.machine_folder || "", placeholder: "For example: C:\\Apps\\MyApp or /home/me/app", autocomplete: "off", spellcheck: false });
    var dirField = h("div", { cls: "field" }, h("label", { cls: "lab", for: "proj-machine-folder", text: "Folder on that machine" }), dir);
    var err = h("p", { cls: "status-bad", attrs: { role: "alert" } });
    var save = h("button", { type: "button", cls: "btn small primary", text: "Save", on: { click: function () {
      err.textContent = "";
      api("PUT", "/api/projects/" + encodeURIComponent(p.id), { machine: sel.value, machine_folder: sel.value ? dir.value.trim() : "" }).then(function () { toast("Saved. It applies to the next task."); return done(); }).catch(function (e) { err.textContent = e.message; });
    } } });
    function upd() {
      dirField.hidden = !sel.value;
      save.disabled = sel.value === (p.machine || "") && (!sel.value || dir.value.trim() === (p.machine_folder || "")) || !!sel.value && !dir.value.trim();
    }
    sel.addEventListener("change", upd); dir.addEventListener("input", upd); upd();
    return h("section", { cls: "panel", attrs: { "data-setting": "projects.machine" } }, h("h2", { text: "Works on" }),
      h("p", { cls: "hint", id: "proj-machine-hint", text: "The computer this project's files are on. To use another one, turn it on first under Machines > Network machines." }),
      h("div", { cls: "field" }, sel), dirField, h("div", { cls: "row" }, save), err);
  }

  function parentOf(path) {
    var s = String(path || "").replace(/[\\/]+$/, "");
    var i = Math.max(s.lastIndexOf("\\"), s.lastIndexOf("/"));
    return i > 0 ? s.slice(0, i) : "";
  }

  function editDetailsDialog(p, done) {
    var name = h("input", { type: "text", id: "ed-name", value: p.name, maxLength: 80 });
    var desc = h("textarea", { id: "ed-desc", rows: 3, value: p.description || "", maxLength: 500 });
    var err = h("p", { cls: "status-bad", attrs: { role: "alert" } });
    var rec;
    var save = h("button", { type: "button", cls: "btn primary", text: "Save", on: { click: function () {
      api("PUT", "/api/projects/" + encodeURIComponent(p.id), { name: name.value, description: desc.value }).then(function () { closeDialog(rec); return done(); }).catch(function (e) { err.textContent = e.message; });
    } } });
    var body = h("div", null, h("div", { cls: "field" }, h("label", { cls: "lab", for: "ed-name", text: "Name" }), name),
      h("div", { cls: "field" }, h("label", { cls: "lab", for: "ed-desc", text: "Description (optional)" }), desc), err);
    rec = openDialog({ title: "Edit project", body: body, cls: "narrow", foot: h("div", { cls: "dialog-foot" }, h("button", { type: "button", cls: "btn", text: "Cancel", on: { click: function () { closeDialog(rec); } } }), save), focus: function () { return name; } });
  }

  function newProjectDialog() {
    var picked = null, nameTouched = false, rec;
    var name = h("input", { type: "text", id: "np-name", maxLength: 80, placeholder: "For example: My website", autocomplete: "off" });
    name.addEventListener("input", function () { nameTouched = true; });
    var pathText = h("span", { cls: "folder-path", id: "np-path", text: "No folder chosen yet" });
    var problem = h("p", { cls: "status-bad", attrs: { role: "alert" } });
    var desc = h("textarea", { id: "np-desc", rows: 2, maxLength: 500, placeholder: "What is this project? (optional)" });
    var level = h("select", { id: "np-level" }, h("option", { value: "safe", text: "Safe: asks before risky things" }), h("option", { value: "trusted-machine", text: "Trusted machine: skips most questions" }));
    var create = h("button", { type: "button", cls: "btn primary", text: "Create project", disabled: true });
    function check(path) {
      return api("POST", "/api/projects/check", { path: path }).then(function (c) {
        problem.textContent = c.ok ? "" : c.problem;
        if (c.ok) {
          picked = c.path; pathText.textContent = c.path; pathText.classList.add("set");
          if (!nameTouched || !name.value.trim()) { name.value = c.name || ""; nameTouched = false; }
        } else { picked = null; pathText.textContent = path; }
        create.disabled = !picked;
      }).catch(function (e) { problem.textContent = e.message; });
    }
    var chooser = folderChooser({ title: "Choose the project folder", start: parentOf(S.st && S.st.workspace), confirmLabel: "Use this folder" }, function (path) { check(path); });
    var choose = chooser.button;
    create.addEventListener("click", function () {
      var trusted = level.value === "trusted-machine";
      var ask = trusted ? askConfirm({ title: "Use the trusted machine level?", message: "The assistant will stop asking before it changes files or runs commands in this project. Use it only on a computer you are happy to risk.", confirmLabel: "Use trusted machine", danger: true }) : Promise.resolve(true);
      ask.then(function (ok) {
        if (!ok) return null;
        create.disabled = true;
        return api("POST", "/api/projects", { name: name.value, path: picked, description: desc.value, profile: level.value, confirmed: trusted }).then(function (r) {
        closeDialog(rec);
        toast(r.activated ? "Project created" : "Project created. It becomes active when the running task ends.");
        S.projView = r.project.id;
        return refreshState().then(function () { resetChatView(); loadRecents(); return showScreen("projects"); });
        }).catch(function (e) { problem.textContent = e.message; create.disabled = !picked; });
      });
    });
    var body = h("div", null,
      h("div", { cls: "field" }, h("label", { cls: "lab", for: "np-name", text: "Name" }), name),
      h("div", { cls: "field" }, h("span", { cls: "lab", id: "np-folder-lab", text: "Folder" }), h("div", { cls: "folder-row" }, pathText), chooser.node,
        h("span", { cls: "hint", text: "The assistant works only inside this folder." })),
      problem,
      h("div", { cls: "field" }, h("label", { cls: "lab", for: "np-desc", text: "Description (optional)" }), desc),
      h("div", { cls: "field" }, h("label", { cls: "lab", for: "np-level", text: "Safety level" }), level));
    rec = openDialog({ title: "New project", body: body, cls: "narrow", foot: h("div", { cls: "dialog-foot" }, h("button", { type: "button", cls: "btn", text: "Cancel", on: { click: function () { closeDialog(rec); } } }), create), focus: function () { return choose; } });
  }

  /* build 69 (item 82): "New project" asks only for a name; the folder is made for it. Resolves true when a project was made. */
  function quickNewProject(prefill) {
    return new Promise(function (resolve) {
      var rec, done = false;
      var name = h("input", { type: "text", id: "qp-name", maxLength: 80, placeholder: "For example: My website", autocomplete: "off" });
      name.value = prefill || "";
      var problem = h("p", { cls: "status-bad", attrs: { role: "alert" } });
      var create = h("button", { type: "button", cls: "btn primary", text: "Create project" });
      function finish(v) { if (done) return; done = true; closeDialog(rec); resolve(v); }
      function make(useExisting) {
        create.disabled = true; problem.textContent = "";
        var body = { name: name.value }; if (useExisting) body.use_existing = true;
        return api("POST", "/api/projects/new", body).then(function (r) {
          if (r && r.ok === false && r.exists) {
            create.disabled = false;
            return askConfirm({ title: "That folder is already there", message: r.message || "A folder with that name already exists. Use it as the project?", confirmLabel: "Use this folder", cancelLabel: "Pick another name" }).then(function (yes) { if (yes) return make(true); });
          }
          finish(true);
          toast("Project created");
          return refreshState().then(function () { resetChatView(); loadRecents(); return showScreen("chat", { quiet: true }); });
        }).catch(function (e) { problem.textContent = e.message; create.disabled = false; });
      }
      create.addEventListener("click", function () { if (!name.value.trim()) { problem.textContent = "Type a name for the project."; return; } make(false); });
      name.addEventListener("keydown", function (e) { if (e.key === "Enter") { e.preventDefault(); create.click(); } });
      var body = h("div", null, h("div", { cls: "field" }, h("label", { cls: "lab", for: "qp-name", text: "Name" }), name),
        h("p", { cls: "hint", text: "Trigami makes a folder with this name for the project. Nothing that is already on your computer is changed." }), problem);
      rec = openDialog({ title: "New project", body: body, cls: "narrow", onClose: function () { if (!done) { done = true; resolve(false); } },
        foot: h("div", { cls: "dialog-foot" }, h("button", { type: "button", cls: "btn", text: "Cancel", on: { click: function () { finish(false); } } }), create), focus: function () { return name; } });
    });
  }
  /* Before the first message of a new chat: the server says at most once per project whether it reads like a new app in a project that holds others. */
  function nudgeNewProject(task) {
    return api("POST", "/api/projects/nudge", { task: task, first_message: true }).catch(function () { return { offer: false }; }).then(function (r) {
      if (!(r && r.offer)) return "go";
      return askConfirm({ title: r.question || "Start this as its own project?", message: "This looks like a new app, and this project already holds others." + (r.suggested_name ? " Trigami can start a project called \"" + r.suggested_name + "\" for it." : ""),
        confirmLabel: "Start a new project", cancelLabel: "Keep it here" }).then(function (yes) {
        if (!yes) return "go";
        return quickNewProject(r.suggested_name || "").then(function (made) { return made ? "go" : "stop"; });
      });
    });
  }

  /* Folder choice: the app window's own dialog when there is one, else this page's folder browser. */
  function chooseFolder(opts) {
    /* build 69 (item 86): the button that was pressed says "Opening..." at once, and is back when the dialog is answered */
    var ev = typeof event !== "undefined" ? event : null;
    var btn = opts.button || (ev && ev.currentTarget && ev.currentTarget.tagName === "BUTTON" ? ev.currentTarget : null);
    var was = btn ? btn.textContent : "";
    if (btn) { btn.textContent = "Opening..."; btn.disabled = true; }
    function back(v) { if (btn) { btn.textContent = was; btn.disabled = false; } return v; }
    return api("POST", "/api/projects/pick-folder", {}).then(function (r) {
      back();
      if (r && r.native) return r.path || null;
      return folderPicker(opts);
    }).catch(function () { back(); return folderPicker(opts); });
  }

  /* The folder button with a box beside it to paste a path (no dialog needed). onPath gets a path that /api/projects/check-path accepted. */
  function folderChooser(opts, onPath) {
    var btn = h("button", { type: "button", cls: "btn small", text: "Choose folder…" });
    var paste = h("input", { type: "text", cls: "paste-path", placeholder: "Paste a folder path", autocomplete: "off", spellcheck: false, attrs: { "aria-label": "Paste a folder path" } });
    var go = h("button", { type: "button", cls: "btn small", text: "Use this path" });
    var msg = h("p", { cls: "hint", attrs: { role: "status" } });
    btn.addEventListener("click", function () {
      chooseFolder(Object.assign({}, opts, { button: btn })).then(function (p) { if (p) onPath(p); });
    });
    function usePasted() {
      var v = paste.value.trim();
      if (!v) { msg.textContent = "Paste the folder's full path first."; msg.className = "hint"; return; }
      go.disabled = true;
      api("POST", "/api/projects/check-path", { path: v }).then(function (c) {
        go.disabled = false;
        if (!c.ok) { msg.textContent = c.problem || "That folder cannot be used."; msg.className = "status-bad"; return; }
        if (c.already_project) { msg.textContent = 'That folder is already the project "' + c.already_project.name + '".'; msg.className = "hint"; }
        else { msg.textContent = ""; msg.className = "hint"; }
        onPath(c.path);
      }).catch(function (e) { go.disabled = false; msg.textContent = e.message; msg.className = "status-bad"; });
    }
    go.addEventListener("click", usePasted);
    paste.addEventListener("keydown", function (e) { if (e.key === "Enter") { e.preventDefault(); usePasted(); } });
    return { node: h("div", { cls: "folder-chooser" }, h("div", { cls: "folder-row" }, btn, paste, go), msg), button: btn };
  }

  function folderPicker(opts) {
    return new Promise(function (resolve) {
      var rec, current = "", settled = false;
      var crumb = h("div", { cls: "crumbs", id: "fp-crumb", attrs: { "aria-live": "polite" } });
      var list = h("ul", { cls: "pick-list", id: "fp-list" });
      var note = h("p", { cls: "status-bad", attrs: { role: "alert" } });
      var typed = h("input", { type: "text", id: "fp-typed", placeholder: "New folder name (made inside the folder shown), or a full path", autocomplete: "off", spellcheck: false, attrs: { "aria-label": "New folder name, or a full folder path" } });
      var up = h("button", { type: "button", cls: "btn small", text: "Up one level" });
      var mk = h("button", { type: "button", cls: "btn small", text: "New folder" });
      var use = h("button", { type: "button", cls: "btn primary", text: opts.confirmLabel || "Use this folder", disabled: true });
      function finish(v) { if (settled) return; settled = true; closeDialog(rec); resolve(v); }
      function load(path) {
        clear(list); list.appendChild(h("li", { cls: "hint", text: "Loading..." })); note.textContent = ""; use.disabled = true;
        api("GET", "/api/fs?path=" + encodeURIComponent(path)).then(function (r) {
          current = r.path || ""; crumb.textContent = current || "This computer";
          up.disabled = r.parent == null; up.onclick = function () { load(r.parent || ""); };
          clear(list);
          var dirs = (r.entries || []).filter(function (x) { return x.is_dir; });
          dirs.forEach(function (en) {
            list.appendChild(h("li", null, h("button", { type: "button", cls: "pick-row", on: { click: function () { load(en.path); } } }, icon(FOLDER_ICO), h("span", { text: en.name }))));
          });
          if (!dirs.length) list.appendChild(h("li", { cls: "hint", text: "No folders in here." }));
          if (!current) return;
          return api("POST", "/api/projects/check", { path: current }).then(function (c) { use.disabled = !c.ok; note.textContent = c.ok ? "" : c.problem; });
        }).catch(function (e) { clear(list); note.textContent = e.message; });
      }
      function isFullPath(v) { return /^[A-Za-z]:[\\/]/.test(v) || /^[\\/]/.test(v) || /^~/.test(v); }
      function go() {
        var v = typed.value.trim();
        if (!v) return;
        if (isFullPath(v)) { load(v); return; }
        if (!current) { note.textContent = "Pick a drive or folder first, then type the new folder's name."; return; }
        api("POST", "/api/fs/mkdir", { parent: current, name: v }).then(function (r) { typed.value = ""; load(r.path); }).catch(function (e) { note.textContent = e.message; });
      }
      typed.addEventListener("keydown", function (e) { if (e.key === "Enter") { e.preventDefault(); go(); } });
      mk.addEventListener("click", function () { if (typed.value.trim()) { go(); } else { typed.focus(); note.textContent = "Type the new folder's name, then press New folder."; } });
      use.addEventListener("click", function () {
        var v = typed.value.trim();
        if (v && isFullPath(v)) {
          /* a full path typed in the box wins over the folder being shown */
          api("POST", "/api/projects/check", { path: v }).then(function (c) { if (c.ok) finish(v); else note.textContent = c.problem; }).catch(function (e) { note.textContent = e.message; });
          return;
        }
        if (current) finish(current);
      });
      typed.addEventListener("input", function () { if (isFullPath(typed.value.trim())) use.disabled = false; });
      var body = h("div", null, h("div", { cls: "row" }, up, h("span", { cls: "grow" })), crumb, list, note, h("div", { cls: "field" }, typed), h("div", { cls: "row" }, mk, h("span", { cls: "hint", text: "Typing a name and pressing Enter also makes a folder inside the one shown." })));
      rec = openDialog({ title: opts.title || "Choose a folder", body: body, cls: "narrow picker", onClose: function () { if (!settled) { settled = true; resolve(null); } },
        foot: h("div", { cls: "dialog-foot" }, h("button", { type: "button", cls: "btn", text: "Cancel", on: { click: function () { finish(null); } } }), use), focus: function () { return up; } });
      load(opts.start || "");
    });
  }

  /* ---- network machines (ARCHITECTURE 1.21) ---- */
  function secNetworkMachines(outer) {
    var panel = h("section", { cls: "panel", attrs: { "data-setting": "machines.hosts" } });
    var err = h("p", { cls: "status-bad", attrs: { role: "alert" }, hidden: true });
    function show(e) {   /* a refusal that needs the phone sends `goto`: the shared problem() draws the message and the button that opens that tab */
      if (window.TrigamiWisdom && window.TrigamiWisdom.problem) { window.TrigamiWisdom.problem({ h: h, openSettings: openSettings }, err, e); return; }
      err.textContent = (e && e.message) || "Something went wrong"; err.hidden = false;
    }
    var list = h("div", { cls: "mcp-list" });
    var addBtn = h("button", { type: "button", cls: "btn primary", id: "nm-add", text: "Add a machine", attrs: { "aria-haspopup": "dialog" } });
    panel.appendChild(h("div", { cls: "panel-head" }, h("h2", { text: "Network machines" }), addBtn));
    panel.appendChild(h("p", { cls: "hint", text: "Check each computer’s access and approval settings before turning it on. Testing a connection is a separate step." }));
    panel.appendChild(err);
    var filters = h("div");
    panel.appendChild(filters);
    panel.appendChild(list);
    outer.appendChild(panel);

    function reload() { return load(); }
    function plainRoot(r) { return r.replace(/^\/([A-Za-z]:)/, "$1"); }
    function hostForm(host, done) {
      var editing = !!host;
      var f = host || { name: "", address: "", port: 22, account: "", auth: "key", key_path: "", access: "ro", roots: [], confirm: "ask", reboot_allowed: false, os: "" };
      var name = h("input", { type: "text", id: "nm-name", autocomplete: "off", placeholder: "sandbox", disabled: editing });
      name.value = f.name;
      var address = h("input", { type: "text", id: "nm-address", autocomplete: "off", placeholder: "192.168.1.20 or mypc.local" });
      address.value = f.address;
      var port = h("input", { type: "number", id: "nm-port", min: 1, max: 65535 });
      port.value = String(f.port || 22);
      var account = h("input", { type: "text", id: "nm-account", autocomplete: "off", placeholder: "claude" });
      account.value = f.account;
      var auth = selectField("Sign in with", "nm-auth", [["key", "A key file on this computer"], ["agent", "The SSH agent"], ["password", "A password (kept in the system secret store)"]], f.auth);
      var keypath = h("input", { type: "text", id: "nm-key", autocomplete: "off", placeholder: "C:\\Users\\you\\.ssh\\id_ed25519" });
      keypath.value = f.key_path || "";
      var keyField = field("Key file", keypath, null, "The full path of the private key on this computer. Only the path is saved; the assistant can never open the file.");
      function syncAuth() { keyField.hidden = auth.control.value !== "key"; }
      auth.control.addEventListener("change", syncAuth); syncAuth();
      var access = selectField("Access", "nm-access", [["ro", "Read only"], ["rw", "Read and write"], ["admin", "Administrator"]], f.require_admin ? "admin" : f.access);
      var scope = selectField("File access", "nm-scope", [["folders", "Selected folders"], ["whole", "Whole computer"]], f.whole_machine ? "whole" : "folders");
      var roots = h("textarea", { id: "nm-roots", rows: 3, placeholder: "One full folder path per line, for example E:\\work" });
      roots.value = (f.roots || []).map(plainRoot).join("\n");
      var folders = field("Allowed folders", roots, null, "One full path per line. Leave empty to turn off file tools.");
      var scopeHint = h("p", { cls: "hint", attrs: { "aria-live": "polite" } });
      function syncScope() {
        var whole = scope.control.value === "whole", admin = access.control.value === "admin";
        folders.hidden = whole;
        scopeHint.textContent = (admin ? "Requires an existing administrator account. Trigami checks it before enabling access. " : "") +
          (whole ? "Includes all drives and folders the login can access, including personal files. " : "") +
          (whole && access.control.value === "ro" ? "Shell commands and file writes are blocked." :
           "Folder limits apply to file tools. Commands run with the remote account’s rights.");
      }
      scope.control.addEventListener("change", syncScope);
      access.control.addEventListener("change", syncScope); syncScope();
      var confirm = selectField("Asking", "nm-confirm", [["ask", "Ask me every time (recommended)"], ["allow", "Run without asking"]], f.confirm);
      var reboot = switchRow("Allow restart and shutdown", !!f.reboot_allowed);
      var more = h("details", { cls: "more" }, h("summary", { text: "More options" }), reboot.node,
        h("p", { cls: "hint", text: "Even when allowed, a restart or shutdown always asks you." }));
      var save = h("button", { type: "button", cls: "btn primary", id: "nm-save", text: editing ? "Save" : "Add (stays off)", on: { click: function () {
        var body = { address: address.value.trim(), port: parseInt(port.value, 10) || 0, account: account.value.trim(), auth: auth.control.value,
          key_path: auth.control.value === "key" ? keypath.value.trim() : "", access: access.control.value === "ro" ? "ro" : "rw", confirm: confirm.control.value,
          whole_machine: scope.control.value === "whole", require_admin: access.control.value === "admin",
          reboot_allowed: reboot.control.checked,
          roots: roots.value.split("\n").map(function (x) { return x.trim(); }).filter(Boolean) };
        api("PUT", "/api/remote/hosts/" + encodeURIComponent(name.value.trim()), body).then(function (saved) {
          err.hidden = true;
          if (editing && f.enabled && !saved.enabled) toast("Access changed. Check the settings and turn this machine on again.");
          return done(true);
        }).catch(show);
      } } });
      var cancel = editing ? h("button", { type: "button", cls: "btn", text: "Cancel", on: { click: function () { done(false); } } }) : null;
      return h("div", null,
        h("div", { cls: "form-grid" }, field("Name", name, null, "Lowercase letters, digits and dashes."), field("Address", address, null, "A name or IP address on your network."),
          field("Port", port), field("Account", account, null, "The user name to sign in as on that machine."), auth.node, keyField, access.node,
          scope.node, folders),
        scopeHint, confirm.node, more, h("div", { cls: "row" }, save, cancel));
    }
    function trustDialog(host, found) {
      return askTyped({ title: "Trust " + host.name + "?", word: "trust", confirmLabel: "Trust this machine",
        message: "Check that this is the fingerprint " + host.name + " shows. On that machine run: ssh-keygen -lf C:\\ProgramData\\ssh\\ssh_host_ed25519_key.pub (Windows) or ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub (Linux, Mac). If it is not the same, something else may be answering at " + host.address + ".",
        details: h("pre", { cls: "code", text: found.key_type + "\n" + found.fingerprint }) });
    }
    function runTest(host, btn) {
      btn.disabled = true; btn.textContent = "Testing...";
      var base = "/api/remote/hosts/" + encodeURIComponent(host.name) + "/test";
      api("POST", base, {}).then(function (r) {
        if (r.state === "needs_trust") {
          return trustDialog(host, r).then(function (ok) {
            if (!ok) { toast("Not trusted. Nothing was saved."); return; }
            return api("POST", base, { accept: r.fingerprint }).then(function (r2) { toast(r2.message || "Signed in."); });
          });
        }
        toast(r.message || "Signed in.");
      }).then(function () { err.hidden = true; return reload(); }).catch(function (e) { show(e); btn.disabled = false; btn.textContent = "Test"; if (host.require_admin) return reload(); });
    }
    function hostCard(host) {
      var state = !host.pin ? ["muted", "Needs a test"] : host.enabled ? ["ok", "On"] : ["muted", "Off"];
      var card = h("div", { cls: "list-item mcp-server", attrs: { "data-machine": host.name } });
      var holder = h("div");
      var path = "/api/remote/hosts/" + encodeURIComponent(host.name);
      function view() {
        clear(holder);
        var kv = h("dl", { cls: "kv" },
          h("dt", { text: "Address" }), h("dd", { text: host.address + ":" + host.port }),
          h("dt", { text: "Account" }), h("dd", { text: host.account }),
          h("dt", { text: "Sign in" }), h("dd", { text: host.auth === "key" ? "Key file" : host.auth === "agent" ? "SSH agent" : "Password" + (host.has_password ? " (stored)" : " (not set yet)") }),
          h("dt", { text: "Access" }), h("dd", { text: (host.require_admin ? (host.enabled ? "Administrator" : "Administrator required") : host.access === "rw" ? "Read and write" : "Read only") + "; " + (host.confirm === "allow" ? "runs without asking" : "asks every time") + (host.reboot_allowed ? "; restart allowed" : "") }),
          h("dt", { text: "Folders" }), h("dd", { text: host.whole_machine ? "Whole computer" : host.roots.length ? host.roots.map(plainRoot).join(", ") : "None yet (file tools are off)" }),
          h("dt", { text: "Fingerprint" }), h("dd", { text: host.pin ? host.pin.fingerprint : "Not accepted yet" }),
          (host.jobs && host.jobs.length) ? h("dt", { text: "Background jobs" }) : null,
          (host.jobs && host.jobs.length) ? h("dd", { text: host.jobs.map(function (j) { return j.id + ": " + j.command; }).join("; ") }) : null);
        var actions = h("div", { cls: "confirm-actions" });
        var sw = h("input", { type: "checkbox", id: "nm-on-" + host.name, checked: !!host.enabled, disabled: !host.pin });
        sw.addEventListener("change", function () {
          if (sw.checked) toast("Turning on. From another device this waits up to 2 minutes for your tap on the phone.");
          sw.disabled = true;
          api("POST", path + "/enable", { enabled: sw.checked }).then(reload).catch(function (e) {
            sw.disabled = false; sw.checked = !sw.checked; show(e); return reload();
          });
        });
        actions.appendChild(h("label", { cls: "setting-row", for: sw.id }, h("span", { cls: "lab", text: "Turn on" }), h("span", { cls: "switch" }, sw, h("span", { cls: "track" }))));
        var test = h("button", { type: "button", cls: "btn", text: "Test", on: { click: function () { runTest(host, test); } } });
        actions.appendChild(test);
        actions.appendChild(h("button", { type: "button", cls: "btn", text: "Edit", on: { click: function () {
          clear(holder).appendChild(hostForm(host, function (changed) { if (changed) return reload(); view(); }));
        } } }));
        if (host.pin) actions.appendChild(h("button", { type: "button", cls: "btn", text: "Forget fingerprint", on: { click: function () {
          api("POST", path + "/forget").then(reload).catch(show);
        } } }));
        actions.appendChild(h("button", { type: "button", cls: "btn deny", text: "Remove", on: { click: function () {
          askTyped({ title: "Remove " + host.name + "?", word: "remove", confirmLabel: "Remove", danger: true,
            message: "The machine is forgotten, with its stored password and fingerprint. Nothing changes on the machine itself." })
            .then(function (ok) { if (ok) return api("DELETE", path).then(reload); }).catch(show);
        } } }));
        holder.appendChild(kv);
        if (host.scratch && host.scratch.length) {  /* build 61, 7e: files the assistant wrote here and left behind; removal asks first */
          var left = host.scratch.map(function (s) { return s.kind === "job" ? "output of background job " + s.path : s.path; });
          holder.appendChild(h("div", { cls: "field" }, h("div", { cls: "lab", text: "Files the assistant left here" }),
            h("pre", { cls: "code", text: left.join("\n") }),
            h("button", { type: "button", cls: "btn deny", text: "Remove these files", on: { click: function () {
              askTyped({ title: "Remove " + left.length + " file(s) on " + host.name + "?", word: "remove", confirmLabel: "Remove", danger: true,
                message: "Only files the assistant itself created on " + host.name + " are removed:\n" + left.join("\n") })
                .then(function (ok) {
                  if (ok) return api("POST", "/api/remote/scratch/remove", { host: host.name, ids: host.scratch.map(function (s) { return s.id; }), confirm: true })
                    .then(function (r) { toast(r.results.filter(function (x) { return x.status === "removed"; }).length + " of " + r.results.length + " removed."); return reload(); });
                }).catch(show);
            } } })));
        }
        if (host.auth === "password") {
          var inp = h("input", { type: "password", id: "nm-pw-" + host.name, autocomplete: "off", placeholder: host.has_password ? "stored (type a new one to replace)" : "not set", attrs: { "aria-label": "Password for " + host.name } });
          var savePw = h("button", { type: "button", cls: "btn", text: "Save", on: { click: function () {
            api("PUT", path + "/password", { value: inp.value }).then(function () { inp.value = ""; toast("Saved in the system secret store, not in a file."); return reload(); }).catch(show);
          } } });
          holder.appendChild(h("div", { cls: "field" }, h("div", { cls: "lab" }, h("label", { for: inp.id, text: "Password" })), inp, savePw,
            h("div", { cls: "hint", text: "Leave it empty and Save to forget it. The assistant never sees it." })));
        }
        holder.appendChild(actions);
      }
      view();
      card.appendChild(h("div", { cls: "panel-head" }, h("strong", { text: host.name }), h("span", { cls: "chip " + state[0], text: state[1] }),
        host.os ? h("span", { cls: "chip muted", text: host.os === "windows" ? "Windows" : "Linux or Mac" }) : null));
      card.appendChild(holder);
      return card;
    }
    /* build 63 preview: one button; the dialog asks which way (easy way, or typing the details), then shows that form */
    function addDialog() {
      var rec, holder = h("div");
      function closeIt() { closeDialog(rec); }
      function choice() {
        clear(holder);
        function opt(id, title, text, fn) {
          return h("button", { type: "button", cls: "choice-card", id: id, on: { click: fn } }, h("strong", { text: title }), h("span", { cls: "hint", text: text }));
        }
        holder.appendChild(h("div", { cls: "choice-cards" },
          opt("nm-easy", "Easy way (recommended)", "Trigami makes its own key for this machine and gives you one command to paste on it. No password is typed into Trigami.", function () {
            clear(holder);
            holder.appendChild(h("div", { cls: "row" }, h("button", { type: "button", cls: "btn small", text: "Back", on: { click: choice } })));
            if (window.TrigamiMachineSetup) holder.appendChild(window.TrigamiMachineSetup.helper({ api: api, h: h, clear: clear, field: field, selectField: selectField, switchRow: switchRow, toast: toast,
              onChange: reload, close: closeIt, test: testFor }));
            var f = holder.querySelector("input"); if (f) f.focus();
          }),
          opt("nm-manual", "Enter the details myself", "You already have an account and a key on that machine: type its address, account and key file.", function () {
            clear(holder);
            holder.appendChild(h("div", { cls: "row" }, h("button", { type: "button", cls: "btn small", text: "Back", on: { click: choice } })));
            holder.appendChild(hostForm(null, function () { closeIt(); return reload(); }));
            var f = holder.querySelector("input"); if (f) f.focus();
          })));
        holder.appendChild(h("p", { cls: "hint", text: "Nothing connects until you press Test, accept the machine's fingerprint and turn it on. The assistant never sees passwords or key files. Use an account that has only the rights you want the assistant to have: that account's rights are the real limit." }));
      }
      choice();
      rec = openDialog({ title: "Add a machine", body: holder, foot: h("div", { cls: "dialog-foot" }, h("button", { type: "button", cls: "btn", text: "Cancel", on: { click: closeIt } })) });
    }
    addBtn.addEventListener("click", addDialog);
    function testFor(host) {
      var base = "/api/remote/hosts/" + encodeURIComponent(host.name) + "/test";
      return api("POST", base, {}).then(function (r) {
        if (r.state !== "needs_trust") return r;
        return trustDialog(host, r).then(function (ok) { return ok ? api("POST", base, { accept: r.fingerprint }) : r; });
      });
    }
    if (window.TrigamiMachineSetup) panel.appendChild(window.TrigamiMachineSetup.panel({ api: api, h: h, clear: clear, field: field, selectField: selectField, switchRow: switchRow, toast: toast, onChange: reload, test: testFor }));  /* the remote turn-on switch (build 61) */
    function load() {
      return api("GET", "/api/remote").then(function (r) {
        clear(list);
        if (r.error) show({ message: r.error });
        if (!r.hosts.length) list.appendChild(h("p", { cls: "hint", text: "No machines yet. Nothing connects until you add one and press Test." }));
        var rows = r.hosts.map(function (x) {
          var card = hostCard(x);
          list.appendChild(card);
          return { nodes: [card], fields: [x.name, x.address, x.os, x.whole_machine ? "whole computer" : "selected folders", x.require_admin ? "administrator" : x.access === "rw" ? "read and write" : "read only",
            !x.pin ? "needs a test" : x.enabled ? "on" : "off"] };
        });
        listFilter(clear(filters), "machines", "Filter by name, address or access", rows);
      }).catch(show);
    }
    return load();
  }

  /* ---- machines ---- */
  function renderMachines() {
    var root = clear($("#screen-machines"));
    root.appendChild(pageIntro("The computers the assistant can work on: this PC, and other machines you add."));
    var holder = h("div"); root.appendChild(holder);
    var netBox = h("div"); root.appendChild(netBox);
    return api("GET", "/api/about").then(function (a) {
      var st = S.st || {};
      var cur = (st.models || []).filter(function (m) { return m.name === st.model; })[0];
      holder.appendChild(h("section", { cls: "panel" },
        h("div", { cls: "panel-head" }, h("h2", { text: "This PC" }), h("span", { cls: "chip ok", text: "In use" })),
        h("dl", { cls: "kv" },
          h("dt", { text: "System" }), h("dd", { text: a.platform || "Unknown" }),
          h("dt", { text: "Project folder" }), h("dd", { text: st.workspace || "None chosen" }),
          h("dt", { text: "Model" }), h("dd", { text: st.model ? modelLabel(st.model) + (cur ? (cur.local ? " (runs on this network)" : " (online service)") : "") : "None chosen yet" }),
          h("dt", { text: "App" }), h("dd", { text: (a.product || "Trigami") + " " + (a.version || "") + ", build " + (a.build || "?") }))));
    }).catch(loadFail(holder)).then(function () { return secNetworkMachines(netBox); });
  }

  /* ---- activity ---- */
  function fmtWhen(ts) {
    var d = new Date(ts);
    if (isNaN(d.getTime())) return "";
    var now = new Date();
    if (d.toDateString() === now.toDateString()) return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    return d.toLocaleDateString([], { month: "short", day: "numeric" });
  }
  function verdictChip(e) {
    /* build 67: plain words from the one lookup table in activity.js (plainRow); the raw verdict is the tooltip */
    var row = window.TrigamiActivity && window.TrigamiActivity.plainRow ? window.TrigamiActivity.plainRow(e) : null;
    var v = String(e.verdict || "").toLowerCase();
    if (row) return h("span", { cls: "chip " + row.cls, text: row.verdict, title: row.rawVerdict });
    var cls = /den|block|refus/.test(v) ? "bad" : (/allow|ok|permit/.test(v) ? "ok" : "muted");
    return h("span", { cls: "chip " + cls, text: v ? v.replace(/_/g, " ") : "recorded" });
  }

  /* the tool column: plain words (a gate row says what was checked), the raw name as tooltip and in the Detailed view */
  function activityToolCell(e) {
    var row = window.TrigamiActivity && window.TrigamiActivity.plainRow ? window.TrigamiActivity.plainRow(e) : null;
    var raw = String(e.tool || "action");
    return h("span", { cls: "tool", title: raw }, row ? row.label : raw, h("span", { cls: "raw-name", text: raw }));
  }

  function paintRunOverview(speed, context) {
    var A = window.TrigamiActivity, M = window.TrigamiMeters;
    if (!A || !A.runSnapshot || !S || !LIVE || !PROG || !LF) return;
    var now = Date.now();
    var host = S.screen === "activity" ? $("#run-overview") : S.screen === "chat" && !S.msgCount ? $("#chat-overview") : null;
    var approval = !!S.confirms.length;
    var admin = S.running && window.TrigamiAdmin && window.TrigamiAdmin.waiting();
    var v = A.runSnapshot({
      now: now, lost: CONN.isLost() || S.connOk === false, running: S.running, waiting: !!S.question || S.runState === "waiting" || approval || admin,
      model: modelLabel((S.running && LIVE.model) || (S.st && S.st.model)), thinking: LIVE.thinkChars > 0,
      started: LF.since, step: PROG.step, limit: PROG.limit,
      speed: host && (arguments.length ? speed : METER && METER.gauge && METER.gauge.view(now)),
      context: host && (arguments.length ? context : M && METER && M.contextView(METER.ctx))
    });
    if (v.tone === "wait" && approval) v.state = "Approval needed";
    else if (v.tone === "wait" && admin) v.state = "Windows prompt on host";
    else if (v.tone === "active" && S.resumeFrom !== null) {
      v.state = "Continuing automatically";
      v.step = v.speed = v.context = "—";
    } else if (v.tone === "active" && (S.waitMsg || S.wakeHost)) v.state = "Loading model";
    else if (v.tone === "idle" && S.runState === "done") v.state = "Finished";
    var state = $("#runlevel-text"), progress = $("#run-progress"), back = $("#run-return");
    var headline = v.tone === "lost" ? "Not connected" : v.state;
    if (state.textContent !== headline) state.textContent = headline;
    var info = [];
    if (v.step !== "—") info.push("Step " + v.step);
    if (v.elapsed !== "—") info.push(v.elapsed);
    var summary = info.join("  ·  ");
    if (progress.textContent !== summary) progress.textContent = summary;
    if (progress.hidden !== !summary) progress.hidden = !summary;
    var here = S.screen === "chat" && (!S.runChat || planHere(S.runChat, S.running));
    var hide = here || S.screen === "activity" || (v.tone !== "wait" && v.tone !== "active");
    if (back.hidden !== hide) back.hidden = hide;
    var label = v.tone === "wait" && (!admin || approval) ? "Review in chat" : "Open chat";
    if (back.textContent !== label) back.textContent = label;
    if (!host) return;
    if (host.dataset.tone !== v.tone) host.dataset.tone = v.tone;
    host.querySelectorAll("[data-run-value]").forEach(function (node) {
      var value = v[node.dataset.runValue];
      if (node.textContent !== value) node.textContent = value;
    });
    var action = host.querySelector("button");
    if (host.id === "chat-overview" && v.tone !== "wait") label = "View activity";
    if (action.textContent !== label) action.textContent = label;
  }

  function showRunChat() {
    // A running chat is already open on the server. Switching chats with POST /open would be refused.
    var id = S.running && S.runChat;
    if (!id || id === S.chatId || (!S.chatId && id !== S.leftChat && S.userShown && S.userShown[S.liveRun])) return showScreen("chat");
    var run = S.liveRun;
    return api("GET", "/api/chats/" + encodeURIComponent(id)).then(function (rec) {
      if (!S.running || run !== S.liveRun || id !== S.runChat || !rec || rec.id !== id) return;
      if (S.chatId !== id) renderTranscript(rec);
      return showScreen("chat");
    }).catch(fail);
  }

  function runOverview(inChat) {
    function value(key, tag) { return h(tag || "span", { attrs: { "data-run-value": key } }); }
    function metric(title, key) { return h("div", {}, h("dt", {}, title), value(key, "dd")); }
    return h("section", { id: inChat ? "chat-overview" : "run-overview", cls: "panel run-overview", attrs: { "aria-label": "Current run" } },
      h("div", { cls: "run-head" },
        h("div", {}, h("h2", { attrs: { role: "status" } }, value("state")), value("model")),
        h("button", { cls: "btn small", type: "button", text: "Open chat", on: { click: function () {
          if (inChat && this.closest("section").dataset.tone !== "wait") showScreen("activity");
          else showRunChat();
        } } })),
      h("dl", { cls: "run-metrics" }, metric("Elapsed", "elapsed"), metric("Step / limit", "step"),
        metric(value("speedLabel"), "speed"), metric("Context used", "context")));
  }

  // A task can span budget resumes. Count the last segment's verdict and all its costs.
  function reviewTasks(runs) {
    var byId = new Map(), used = new Set(), tasks = [];
    runs.forEach(function (r) { byId.set(r.run, r); });
    runs.forEach(function (last) {
      if (used.has(last.run)) return;
      var r = last, parts = [], models = new Set(), calls = 0, ms = 0, retries = 0, partial = false;
      while (r && !used.has(r.run)) {
        used.add(r.run); parts.push(r);
        r.calls.forEach(function (c) { if (c.answered) models.add(c.profile); });
        calls += r.count; ms += r.ms; retries += r.retries;
        partial = partial || r.partial || (r.parent && !byId.has(r.parent));
        r = byId.get(r.parent);
      }
      tasks.push({ last: last, parts: parts, models: Array.from(models), calls: calls, ms: ms, retries: retries, partial: !!partial });
    });
    return tasks;
  }

  function outcomePanel() {
    var box = moreFold("Run review", false), host = h("div", { cls: "run-review" }), selected = "", period = "0", issue = "", limit = 15;
    var reasons = { invalid: "Invalid tool call", repeat: "Same action failed again", claim: "Success claimed with failed or zero tests",
      regression: "A passing check failed later", down: "Thumbs down", correction: "Correction saved in Wisdom" };
    var causes = { unknown: "Cause unknown", environment: "Environment", permission: "Permission", connectivity: "Connection",
      cancellation: "Cancellation", requirements: "Unclear requirements", model: "Model", other: "Other" };
    var expanded = new Set(), generation = 0;
    box.appendChild(host);
    box.addEventListener("toggle", function () { if (box.open) load(); });
    function button(text, click) { return h("button", { type: "button", cls: "btn small", text: text, on: { click: click } }); }
    function hint(text) { return h("p", { cls: "hint", text: text }); }
    function select(label, choices, value, pick) {
      var s = h("select", { attrs: { "aria-label": label } });
      Object.keys(choices).forEach(function (k) { s.appendChild(h("option", { value: k, text: choices[k] })); });
      s.value = value;
      if (pick) s.addEventListener("change", function () { pick(s.value); });
      return s;
    }
    function load() {
      var n = ++generation;
      clear(host).appendChild(hint("Loading local review…"));
      api("GET", "/api/outcomes").then(function (v) { if (n === generation) paint(v); }).catch(function (e) {
        if (n === generation) clear(host).appendChild(hint(e.message));
      });
    }
    function save(body) { return api("PUT", "/api/outcomes", body).then(load).catch(fail); }
    function remove(title, body) {
      askConfirm({ title: title, message: "This removes local review data and linked example cards. Saved chats and Wisdom stay in place.",
        confirmLabel: "Delete", danger: true }).then(function (ok) { if (ok) save(body); });
    }
    function paint(v) {
      var tasks = reviewTasks(v.runs), models = { "": "All models" };
      function label(id) { return v.labels[id] || (id ? "Profile " + id.slice(0, 8) : "Unknown"); }
      tasks.forEach(function (t) { t.models.forEach(function (id) { if (id) models[id] = label(id); }); });
      if (!models[selected]) selected = "";
      var enabled = h("input", { type: "checkbox", checked: v.enabled });
      var days = select("Retention", { 7: "Keep 7 days", 30: "Keep 30 days", 90: "Keep 90 days" }, String(v.days));
      function settings() { save({ op: "settings", enabled: enabled.checked, days: Number(days.value) }); }
      clear(host).appendChild(h("div", { cls: "row" }, h("label", {}, enabled, " Track future runs"), days,
        button("Save settings", function () {
          if (Number(days.value) < v.days && v.runs.length) {
            askConfirm({ title: "Shorten retention?", message: "Older records and their example cards will be deleted.", confirmLabel: "Apply", danger: true }).then(function (ok) { if (ok) settings(); });
          } else settings();
        }), button("Refresh", load), v.runs.length ? button("Delete all", function () { remove("Delete run reviews?", { op: "clear" }); }) : null));
      host.appendChild(hint("Local metadata only · Up to 500 runs · Pruned on access. Detailed and Full logs have separate switches."));
      if (!tasks.length) { host.appendChild(hint("No recorded runs. Earlier chats stay out of this view.")); return; }
      function redraw() { limit = 15; paint(v); }
      host.appendChild(h("div", { cls: "row" },
        select("Model", models, selected, function (x) { selected = x; redraw(); }),
        select("Period", { 0: "All retained", 1: "Last 24 hours", 7: "Last 7 days", 30: "Last 30 days" }, period, function (x) { period = x; redraw(); }),
        select("Issue", Object.assign({ "": "All issues", open: "Unresolved" }, reasons), issue, function (x) { issue = x; redraw(); })));
      function unresolved(t) {
        return t.parts.some(function (r) { return Object.values(r.flags).some(function (f) { return f.state === "open" || f.state === "confirmed"; }); });
      }
      var rows = tasks.filter(function (t) {
        return (!selected || t.models.indexOf(selected) !== -1) && (!Number(period) || t.last.stamp >= Date.now() / 1000 - Number(period) * 86400) &&
          (!issue || (issue === "open" ? unresolved(t) : t.parts.some(function (r) { return !!r.flags[issue]; })));
      });
      function verified(t) { return t.last.verdict === "verified"; }
      var good = rows.filter(verified), cost = good.filter(function (t) { return !t.partial; });
      function sum(list, key) { return list.reduce(function (n, t) { return n + t[key]; }, 0); }
      function stopped(t) { return ["done", "unknown", "tests_failed", "tests_weakened"].indexOf(t.last.status) === -1; }
      host.appendChild(h("strong", { text: rows.length + (rows.length === 1 ? " task · " : " tasks · ") + good.length + " verified · " +
        rows.filter(stopped).length + " stopped · " + rows.filter(unresolved).length + " unresolved · " + sum(rows, "retries") + " retries" }));
      host.appendChild(hint((cost.length ? (sum(cost, "ms") / 1000 / cost.length).toFixed(1) + " s and " +
        (sum(cost, "calls") / cost.length).toFixed(1) + " calls per verified task (n=" + cost.length + "). " : "No complete verified sample yet. ") +
        "Only your verdict verifies a task. Model filters include mixed runs. These tasks are unpaired."));
      var frequent = Object.keys(reasons).map(function (key) {
        var affected = rows.filter(function (t) { return t.parts.some(function (r) { return r.flags[key] && r.flags[key].state !== "dismissed"; }); });
        return { label: reasons[key], n: affected.length, ms: sum(affected, "ms") };
      }).filter(function (x) { return x.n; }).sort(function (a, b) { return b.n - a.n; });
      if (frequent.length) {
        var totals = moreFold("Time on flagged tasks", false);
        totals.appendChild(hint("Whole task duration, including productive work. A task can appear in several categories."));
        frequent.forEach(function (x) { totals.appendChild(hint(x.label + " · n=" + x.n + " · " + (x.ms / 1000).toFixed(1) + " s")); });
        host.appendChild(totals);
      }
      function renderRun(r) {
        var line = h("details", { open: expanded.has(r.run) });
        line.addEventListener("toggle", function () { if (line.open) expanded.add(r.run); else expanded.delete(r.run); });
        var status = r.verdict !== "unknown" ? r.verdict : r.status === "done" ? "unverified" : r.status;
        var names = Array.from(new Set(r.calls.filter(function (c) { return c.answered; }).map(function (c) { return label(c.profile); })));
        line.appendChild(h("summary", { text: new Date(r.stamp * 1000).toLocaleString() + " · " + (names.join(" + ") || "No reply") + " · " +
          status + " · " + r.count + " calls · " + (r.ms / 1000).toFixed(1) + " s" + (r.partial ? " · partial" : "") }));
        var info = h("div", { cls: "review-body" });
        line.appendChild(info);
        function open() {
          openChat(r.chat).then(function () {
            var el = chatLog().querySelector('[data-review-run="' + r.run + '"]');
            if (el) el.scrollIntoView({ block: "center" }); else toast("Run unavailable in this chat.");
          });
        }
        info.appendChild(h("div", { cls: "row" }, r.chat ? button("Open run " + r.run, open) : hint(r.run),
          select("Task verdict", { unknown: "No verdict", verified: "Verified by me", failed: "Failed by my check" }, r.verdict,
            function (value) { save({ op: "verdict", run: r.run, value: value }); }),
          button("Delete run", function () { remove("Delete this review?", { op: "delete", run: r.run }); })));
        info.appendChild(hint("v" + r.version + " (" + r.build + ") · " + r.status + " · " + causes[r.cause] + " · " +
          r.retries + " retries · " + r.recovered + " repeated actions succeeded · " + (r.rechecked || 0) + " checks recovered" +
          (r.thumb ? " · thumb " + r.thumb : "")));
        function counts(obj) { return Object.keys(obj).map(function (k) { return obj[k] + " " + k; }).join(", "); }
        info.appendChild(hint("Tests · " + (counts(r.checks) || "No evidence") + (r.green ? " · green after last edit" : "") +
          " · " + Object.keys(r.tools).map(function (k) { return k + " (" + counts(r.tools[k]) + ")"; }).join(" · ")));
        Object.keys(r.flags).forEach(function (key) {
          var f = r.flags[key], cause = select("Cause", causes, f.cause);
          var state = select("Issue state", { open: "Review", confirmed: "Confirmed", fixed: "Fix verified by me", dismissed: "Dismissed" }, f.state);
          var item = h("div", { cls: "review-item" }, h("strong", { text: reasons[key] + (f.call && key !== "down" && key !== "correction" ? " · call " + f.call : "") }));
          if (f.recovered) item.appendChild(hint("The same check later passed after the last edit."));
          item.appendChild(h("div", { cls: "row" }, state, cause, button("Save review", function () {
            save({ op: "flag", run: r.run, issue: key, state: state.value, cause: cause.value });
          }), button("Delete flag", function () { remove("Delete this flag?", { op: "flag", run: r.run, issue: key, state: "delete" }); })));
          var example = (r.examples || {})[key];
          if (f.state === "fixed" && r.verdict === "verified") {
            var fixes = { arguments: "Corrected arguments", implementation: "Changed implementation", verification: "Added missing check",
              requirements: "Clarified request", environment: "Repaired environment" };
            var proofs = { manual: "Checked by me" };
            if (r.green && r.rechecked) proofs.recheck = "Same check passed again";
            if (example) {
              item.appendChild(hint("Local example · " + fixes[example.fix] + " · " + proofs[example.proof]));
              item.appendChild(button("Remove example", function () { save({ op: "forget_example", run: r.run, issue: key }); }));
            } else {
              var opt = moreFold("Optional redacted example", false);
              var fix = select("Correction", fixes, "implementation"), proof = select("Evidence", proofs, "manual");
              opt.appendChild(hint("Only these categories are kept. Exclude evaluation tasks. No chat text, export or training."));
              opt.appendChild(h("div", { cls: "row" }, fix, proof, button("Review example", function () {
                var body = { op: "example", run: r.run, issue: key, fix: fix.value, proof: proof.value, reviewed: true };
                askConfirm({ title: "Keep this example locally?", message: reasons[key] + " · " + fixes[body.fix] + " · " + proofs[body.proof] +
                  ". I checked this fix and this is not an evaluation task.", confirmLabel: "Save example" }).then(function (ok) { if (ok) save(body); });
              })));
              item.appendChild(opt);
            }
          }
          info.appendChild(item);
        });
        var calls = h("details", {}, h("summary", { text: "Call evidence (" + r.calls.length + ")" }));
        calls.addEventListener("toggle", function () {
          if (!calls.open || calls.children.length > 1) return;
          r.calls.forEach(function (c, i) {
            var version = c.reported || c.configured;
            calls.appendChild(hint((i + 1) + " · " + label(c.profile) + (version ? (c.reported ? " · reported " : " · configured ") + version.slice(0, 8) : "") +
              " · " + c.ms + " ms · " + (c.answered ? (c.input == null ? "?" : c.input) + " in / " + (c.output == null ? "?" : c.output) + " out" : "No answer · " + causes[c.error])));
          });
        });
        info.appendChild(calls);
        host.appendChild(line);
      }
      rows.slice(0, limit).forEach(function (t) { t.parts.forEach(renderRun); });
      if (rows.length > limit) host.appendChild(button("Show more", function () { limit += 15; paint(v); }));
    }
    return box;
  }

  function renderActivity() {
    var root = clear($("#screen-activity"));
    root.appendChild(runOverview());
    paintRunOverview();
    root.appendChild(outcomePanel());
    var holder = h("div"), selected = "all", generation = 0;
    root.appendChild(holder);
    var more = moreFold("Show more actions");
    var showAll = h("button", { type: "button", cls: "btn small", text: "Show the last 100 actions", on: { click: function () { load(100); } } });
    more.appendChild(h("div", { cls: "row" }, showAll, h("span", { cls: "hint", text: "The log only holds redacted summaries, never file contents." })));
    root.appendChild(more);
    if (window.TrigamiUsage) root.appendChild(window.TrigamiUsage.card());
    function load(limit) {
      var request = ++generation;
      clear(holder);
      holder.appendChild(h("p", { cls: "hint", text: "Loading..." }));
      return api("GET", "/api/audit?limit=" + limit).then(function (r) {
        if (request !== generation) return;
        clear(holder);
        var entries = r.entries || [];
        var refresh = h("button", { type: "button", cls: "btn small", text: "Refresh", on: { click: function () { load(limit); } } });
        holder.appendChild(h("div", { cls: "panel-head" }, h("h2", { text: "Action history" }), refresh));
        if (!entries.length) { holder.appendChild(h("p", { cls: "hint", text: "Actions will appear here after a task runs." })); return; }
        holder.appendChild(h("p", { cls: "hint", text: "Showing the latest " + entries.length + (entries.length === 1 ? " action" : " actions") + " across runs. Refresh to see newer entries." }));
        var table = h("div", { cls: "hist", attrs: { role: "list" } });
        var filters = h("div", { cls: "audit-filters", attrs: { role: "group", "aria-label": "Filter recent actions" } });
        var empty = h("p", { cls: "hint", text: "No matching actions in this sample.", hidden: true });
        var counts = { all: entries.length, attention: 0, approved: 0, allowed: 0, other: 0 };
        var rows = entries.map(function (e) {
          var group = window.TrigamiActivity.activityGroup(e);
          counts[group]++;
          var node = h("div", { cls: "hist-row", attrs: { role: "listitem" } },
            h("span", { cls: "when", text: fmtWhen(e.ts) }), activityToolCell(e),
            h("span", { cls: "what", text: summarizeCall(e.tool, e.args), title: e.reason ? String(e.reason) : "" }), verdictChip(e),
            e.args && e.args.private === true ? h("span", { cls: "chip muted", text: "private", title: "Private mode: only a scrubbed question was sent" }) : null);
          table.appendChild(node);
          return { group: group, node: node };
        });
        function select(group) {
          selected = group;
          filters.querySelectorAll("button").forEach(function (b) { b.setAttribute("aria-pressed", String(b.dataset.group === group)); });
          rows.forEach(function (r) { r.node.hidden = group !== "all" && r.group !== group; });
          empty.hidden = counts[group] > 0;
          table.hidden = !empty.hidden;
        }
        [["all", "All"], ["attention", "Blocked or failed"], ["approved", "You approved"]].forEach(function (pair) {
          filters.appendChild(h("button", { type: "button", cls: "btn small", text: pair[1] + " · " + counts[pair[0]],
            attrs: { "data-group": pair[0] }, on: { click: function () { select(pair[0]); } } }));
        });
        holder.appendChild(filters); holder.appendChild(empty); holder.appendChild(table);
        select(selected);
      }).catch(function (err) { if (request === generation) loadFail(holder)(err); });
    }
    return load(isAdvanced() ? 100 : 15);
  }

  /* ---- models ---- */
  /* The four parts of the Models screen. The names of My rig and the Rig Score come from the brand constants on the server. */
  var MODEL_VIEWS = ["models", "rig", "find", "score"];
  function modelViewTitle(v) {
    var lab = S.rigLabels || {};
    return { models: "Models", rig: lab.screen || "My rig", find: "Find a model", score: lab.score || "Rig Score" }[v];
  }
  function modelsTabs(view) {
    var bar = h("div", { cls: "tabs", attrs: { role: "tablist", "aria-label": "Models sections" } });
    MODEL_VIEWS.forEach(function (v, i) {
      var b = h("button", { type: "button", cls: "tab", text: modelViewTitle(v), id: "mtab-" + v, attrs: { role: "tab", "aria-selected": v === view ? "true" : "false", "aria-controls": "models-body", tabindex: v === view ? "0" : "-1" } });
      b.addEventListener("click", function () { renderModelsScreen({ view: v }); });
      b.addEventListener("keydown", function (e) {
        var step = e.key === "ArrowRight" ? 1 : e.key === "ArrowLeft" ? -1 : 0;
        if (!step) return;
        e.preventDefault();
        renderModelsScreen({ view: MODEL_VIEWS[(i + step + MODEL_VIEWS.length) % MODEL_VIEWS.length] }).then(function () { var t = $("#mtab-" + MODEL_VIEWS[(i + step + MODEL_VIEWS.length) % MODEL_VIEWS.length]); if (t) t.focus(); });
      });
      bar.appendChild(b);
    });
    /* build 66: on a phone a dropdown replaces the tab strip, like Settings */
    var pick = h("select", { id: "models-tab-select", cls: "tabs-select", attrs: { "aria-label": "Models section" } });
    MODEL_VIEWS.forEach(function (v) { pick.appendChild(h("option", { value: v, text: modelViewTitle(v) })); });
    pick.value = view;
    pick.addEventListener("change", function () { renderModelsScreen({ view: pick.value }).then(function () { var sel = $("#models-tab-select"); if (sel) sel.focus(); }); });
    if (!S.rigLabels) api("GET", "/api/rig").then(function (r) {
      S.rigLabels = r.labels || {};
      MODEL_VIEWS.forEach(function (v, i) { var t = $("#mtab-" + v); if (t) t.textContent = modelViewTitle(v); if (pick.options[i]) pick.options[i].textContent = modelViewTitle(v); });
    }).catch(function () {});
    return h("div", { cls: "models-nav" }, pick, bar);
  }

  function renderModelsScreen(opts) {
    opts = opts || {};
    var view = opts.view || S.modelsView || "models";
    if (MODEL_VIEWS.indexOf(view) < 0) view = "models";
    S.modelsView = view;
    if (window.TrigamiRig) window.TrigamiRig.stop();
    var screen = clear($("#screen-models"));
    screen.appendChild(modelsTabs(view));
    var root = h("div", { id: "models-body", attrs: { role: "tabpanel", "aria-labelledby": "mtab-" + view } });
    screen.appendChild(root);
    if (view !== "models") {
      if (window.TrigamiRig) window.TrigamiRig.render(view, root);
      return Promise.resolve();
    }
    root.appendChild(pageIntro("The models the assistant can use. Pick one, and test that it answers."));
    var holder = h("div"); root.appendChild(holder);
    var pairBox = h("div"), shareBox = h("div");
    root.appendChild(pairBox); root.appendChild(shareBox);
    var finder = h("section", { cls: "panel" }, h("div", { cls: "panel-head" }, h("h2", { text: "Not sure which model fits this computer?" })),
      h("p", { cls: "hint", text: "Trigami can look at your hardware and suggest a model and an engine. It only reads your hardware. Nothing is downloaded or started." }),
      h("div", { cls: "row" }, h("button", { type: "button", cls: "btn", text: "Find a model for this PC", on: { click: function () { renderModelsScreen({ view: "find" }); } } }),
        h("button", { type: "button", cls: "btn", text: modelViewTitle("rig"), on: { click: function () { renderModelsScreen({ view: "rig" }); } } })));
    root.appendChild(finder);
    if (window.TrigamiBasalt && !((S.st && S.st.models) || []).length) window.TrigamiBasalt.suggest(finder);  /* first run: only when this PC fits */
    if (window.TrigamiBasalt) window.TrigamiBasalt.render(root);
    secPair(pairBox, holder);
    var shared = secShare(shareBox).catch(function () {});
    /* build 46: Advanced > Vision model (pictures for a main model that cannot see) */
    var advFold = moreFold("Advanced", false), visionBox = h("div");
    advFold.setAttribute("data-setting", "models.advanced");
    advFold.appendChild(visionBox);
    root.appendChild(advFold);
    var vision = secVision(visionBox).catch(loadFail(visionBox));
    return secModels(holder).then(function () { return shared; }).then(function () { return vision; }).then(function () { if (opts && opts.anchor) flashSetting(opts.anchor); }).catch(loadFail(holder));
  }

  function chooseModel(name, quiet) {
    var prev = S.st && S.st.model;
    return chooseModelFlow(function (b) { return api("POST", "/api/model", b); }, askConfirm, name, modelLabel(name)).then(function (r) {
      if (r && r.canceled) { var sel0 = $("#model-select"); if (prev && sel0) sel0.value = prev; return r; }
      if (S.st) S.st.model = name;
      S.nextModel = "";   /* choosing the main model starts afresh: no separate pick for the next messages */
      renderModelSelect(); updateStatus(); refreshModelState();
      if (!quiet) toast("Model: " + modelLabel(name));
      if (!quiet && pickedModel() === name) wakeEarly("select");
      return refreshState();
    }).catch(function (x) { fail(x); var sel = $("#model-select"); if (prev && sel) sel.value = prev; throw x; });
  }

  function secModels(box) {
    return api("GET", "/api/models").then(function (r) {
      clear(box);
      var list = h("div", { cls: "list" }), fbList = h("div", { cls: "list", attrs: { "data-group": "fallback" } });
      var rows = [], filters = h("div");
      box.appendChild(filters);
      (r.entries || []).forEach(function (m) {
        var res = h("div", { cls: "hint", attrs: { "aria-live": "polite" } });
        var isFb = m.group === "fallback" || m.fallback_only === true;
        var inUse = m.is_main === true || (m.is_main == null && S.st && S.st.model === m.name);
        var keyNote = m.api_key_env ? (r.key_present && r.key_present[m.name] ? "key found" : "key variable not set") : "";
        var h0 = S.health[m.name], shown = modelLabel(m.name);
        var row = h("div", { cls: "list-item" + (inUse ? " current" : ""), attrs: { "data-setting": "models." + m.name } },
          h("span", { cls: "name", text: shown, title: m.name }),
          h("span", { cls: "chip muted", text: m.pair ? ("on " + (m.pair_name || "another computer")) : (m.local ? "local" : "online") }),
          inUse ? h("span", { cls: "chip", text: "in use" }) : null,
          isFb ? h("span", { cls: "chip muted", text: "backup only" }) : null,
          h0 === true ? h("span", { cls: "chip ok", text: "answered" }) : (h0 === false ? h("span", { cls: "chip bad", text: "did not answer" }) : h("span", { cls: "chip muted", text: "not tested" })),
          h("span", { cls: "sub", text: (shown !== m.name ? m.name + " | " : "") + (m.pair ? "shared by " + (m.pair_name || "another computer") + " at " + m.base_url.replace(/^https?:\/\//, "").replace(/\/v1$/, "") : m.protocol + " | " + m.base_url) + (keyNote ? " | " + keyNote : "") }),
          h("span", { cls: "grow" }),
          inUse ? null : h("button", { type: "button", cls: "btn small", text: isFb ? "Make it the main model" : "Use", attrs: isFb ? { title: "This is a backup model. Trigami asks you first." } : null, on: { click: function () { chooseModel(m.name).then(function () { secModels(box); }).catch(function () {}); } } }),
          h("button", { type: "button", cls: "btn small", text: "Test", on: { click: function () { testModel(m, res); } } }),
          h("button", { type: "button", cls: "btn small", text: "Edit", on: { click: function () { modelForm(box, m, r); } } }),
          h("button", { type: "button", cls: "btn small deny", text: "Delete", on: { click: function () {
            askConfirm({ title: "Delete " + shown + "?", message: "This removes the entry from your model list. The model itself is not touched.", confirmLabel: "Delete", danger: true }).then(function (ok) {
              if (!ok) return;
              api("DELETE", "/api/models/" + encodeURIComponent(m.name)).then(function () { toast("Deleted " + shown); return refreshState().then(function () { return secModels(box); }); }).catch(fail);
            });
          } } }));
        var into = isFb ? fbList : list;
        into.appendChild(row);
        into.appendChild(res);
        rows.push({ nodes: [row, res], fields: [m.name, shown, m.protocol, m.pair_name, m.local ? "local" : "online",
          isFb ? "backup" : "", inUse ? "in use" : ""] });
        if (m.pair) {
          api("GET", "/api/pair/status/" + encodeURIComponent(m.name)).then(function (st) {
            if (!res.firstChild) res.appendChild(h("span", { cls: st.ok ? "status-ok" : "status-bad", text: st.text }));
          }).catch(function () {});
        }
      });
      var none = !(r.entries || []).length;
      if (none) list.appendChild(h("p", { text: "No models yet. The easiest start is to let Trigami look at this computer and suggest one. If you already run a model server, add its address instead." }));
      box.appendChild(list);
      var backup = h("div");
      if (fbList.firstChild) {
        var fbLabel = ((r.groups || []).filter(function (g) { return g.id === "fallback"; })[0] || {}).label || "Fallback";
        backup.appendChild(h("h3", { cls: "models-group", text: fbLabel }));
        backup.appendChild(h("p", { cls: "hint", text: "Backup models only help when your main model is stuck or down. They are not used for ordinary tasks. To make one the main model, press its button; Trigami asks you first." }));
        backup.appendChild(fbList);
        box.appendChild(backup);
      }
      listFilter(filters, "models", "Filter by name, provider or role", rows, function () {
        backup.hidden = !fbList.querySelector(".list-item:not([hidden])");
      });
      box.appendChild(h("p", { cls: "row" },
        none ? h("button", { type: "button", cls: "btn primary", text: "Find a model for this PC", on: { click: function () { showScreen("models", { view: "find" }); } } }) : null,
        h("button", { type: "button", cls: "btn" + (none ? "" : " primary"), text: "Add a model", on: { click: function () { modelForm(box, null, r); } } })));
      box.appendChild(h("p", { cls: "hint", text: "A model entry only names the environment variable that holds its key; the key itself is never written to a file. A key pasted under Fallback model goes in this computer's secure store." + (r.path ? " Stored in " + r.path + "." : "") }));
      var fb = h("div");
      if (none) {  /* a new user sees the backup-model cards only when they ask for them */
        var fold = h("details", { cls: "more" }, h("summary", { text: "Optional: a stronger model as a backup (you can add this later)" }));
        fold.appendChild(fb); box.appendChild(fold);
      } else box.appendChild(fb);
      return secFallback(fb, box);
    });
  }

  /* ---- fallback: one chooser for "when my model is down or stuck, hand the step to ..." ---- */
  function secFallback(box, modelsBox) {
    return api("GET", "/api/fallback").then(function (r) {
      clear(box);
      var cfg = r.config || {};
      var byId = {};
      (r.presets || []).forEach(function (p) { byId[p.id] = p; });
      var panel = h("section", { cls: "panel", attrs: { id: "fallback-panel", "data-setting": "models.fallback" } },
        h("h2", { text: "Fallback model" }),
        h("p", { cls: "hint", text: "The fallback only answers; Trigami still runs every tool itself, under your rules. Used today: " + r.used_today + (cfg.daily_cap == null ? " (no daily limit)." : " of " + cfg.daily_cap + ".") }));
      if (S.st && S.st.private) panel.appendChild(h("p", { cls: "hint", attrs: { "data-private-note": "1" }, text: "Private mode is on for this project: every hand-off asks first, whatever the setting below says (Ask first or Do it automatically), and only a short scrubbed question is sent." }));
      box.appendChild(panel);
      var err = h("div", { cls: "warnbox", hidden: true, attrs: { role: "alert" } });
      function showErr(e) { err.hidden = false; err.textContent = (e && e.message) || "Something went wrong"; }
      function rerender() { return secFallback(box, modelsBox); }
      function reloadModels() { return refreshState().then(function () { return secModels(modelsBox); }); }
      function chosen(p) { return !!cfg.model && cfg.model === p.entry_name; }
      var presetModels = (r.presets || []).map(function (p) { return p.entry_name; });
      var otherChosen = !!cfg.model && presetModels.indexOf(cfg.model) < 0;
      if (cfg.daily_cap === 0 && cfg.model) {
        panel.appendChild(h("div", { cls: "warnbox", text: "Hand-offs per day is 0, so nothing will be handed over. Raise it under Advanced." }));
      }
      panel.appendChild(h("p", { cls: "fb-lead", text: "When my model is stuck or not sure, hand the step to:" }));
      panel.appendChild(err);
      var group = h("div", { cls: "fb-cards", attrs: { role: "radiogroup", "aria-label": "Fallback model" } });
      panel.appendChild(group);

      /* build 63 preview: only the chosen provider is open; the others fold to one line (name and state). The choice of the
         person who opens or folds one is kept until the selected provider changes. */
      var cards = [];
      if (S.fbSel !== (cfg.model || "")) { S.fbSel = cfg.model || ""; S.fbOpen = {}; }
      S.fbOpen = S.fbOpen || {};
      function card(id, title, selected, chip) {
        var chipEl = h("span", { cls: "chip " + (chip ? chip[0] : "muted"), text: chip ? chip[1] : "" });
        var body = h("div", { cls: "fb-card-body", id: "fb-body-" + id });
        var head = h("div", { cls: "fb-card-head" },
          h("span", { cls: "fb-dot", attrs: { "aria-hidden": "true" } }),
          h("span", { cls: "name", text: title }), h("span", { cls: "grow" }), chipEl);
        var el = h("div", { cls: "fb-card" + (selected ? " selected" : ""), attrs: { role: "radio", "aria-checked": selected ? "true" : "false", "data-setting": "models.fallback." + id } }, head, body);
        group.appendChild(el);
        cards.push({ id: id, selected: selected, head: head, body: body });
        function mark(c) { el.setAttribute("data-ready", selected || id === "off" || (c && c[0] === "ok") ? "1" : "0"); moreSync(); }
        mark(chip);
        return { el: el, body: body, setChip: function (c) { chipEl.className = "chip " + c[0]; chipEl.textContent = c[1]; mark(c); } };
      }
      /* launch build (U11): the ready providers (and the chosen one and Off) show; the rest wait under "More providers" */
      var moreBtn = h("button", { type: "button", cls: "btn small ghost fb-more", attrs: { "aria-controls": "fb-cards-group" } });
      group.id = "fb-cards-group";
      moreBtn.addEventListener("click", function () { S.fbMore = !S.fbMore; moreSync(); });
      function moreSync() {
        var waiting = group.querySelectorAll('.fb-card[data-ready="0"]').length;
        group.classList.toggle("fb-few", !S.fbMore);
        moreBtn.hidden = !waiting;
        moreBtn.textContent = S.fbMore ? "Fewer providers" : "More providers (" + waiting + ")";
        moreBtn.setAttribute("aria-expanded", S.fbMore ? "true" : "false");
      }
      panel.appendChild(moreBtn);
      function foldCards() {
        cards.forEach(function (c) {
          if (!c.body.firstChild) return;  /* nothing inside (Off): no fold */
          var open = S.fbOpen[c.id] != null ? S.fbOpen[c.id] : c.selected;
          var name = c.head.querySelector(".name");
          var btn = h("button", { type: "button", cls: "fb-toggle", text: name.textContent, attrs: { "aria-expanded": open ? "true" : "false", "aria-controls": c.body.id } });
          name.parentNode.replaceChild(btn, name);
          c.head.classList.add("fb-head-fold");
          function set(v) { open = v; S.fbOpen[c.id] = v; btn.setAttribute("aria-expanded", v ? "true" : "false"); c.body.hidden = !v; c.head.parentNode.classList.toggle("folded", !v); }
          c.body.hidden = !open; c.head.parentNode.classList.toggle("folded", !open);
          btn.addEventListener("click", function () { set(!open); });
          c.head.addEventListener("click", function (e) { if (!e.target.closest("button")) set(!open); });
        });
      }
      function setup(p, extra) {
        err.hidden = true;
        return api("POST", "/api/fallback/setup/" + p.id, extra || {})
          .then(function (r) { toast(r && r.reset ? "Entry reset to the standard address." : "Fallback is on: " + p.label); return reloadModels(); }).then(rerender).catch(showErr);
      }
      function steps(list) {
        var ol = h("ol");
        list.forEach(function (x) { ol.appendChild(h("li", { text: x })); });
        return ol;
      }

      /* Claude (my sign-in): checked when the card is drawn, never on page load of the Models list itself.
         Build 54: one button does the rest: install Claude Code for this user if needed, open its browser sign-in, show the
         notice, add the model and make it the fallback. Trigami never sees the password or the sign-in token. */
      (function () {
        var p = byId["claude-cli"]; if (!p) return;
        var c = card(p.id, p.label, chosen(p), ["muted", "Checking…"]);
        var info = h("div", { cls: "hint", attrs: { "aria-live": "polite" } });
        c.body.appendChild(info);
        var poll = null;
        function stopPoll() { if (poll) { clearInterval(poll); poll = null; } }
        function connect() {
          askConfirm({ title: "Use your own sign-in?", message: p.notice, confirmLabel: "I understand, use it" }).then(function (ok) {
            if (!ok) { check(); return; }
            setup(p, { accept: true }).then(function () { toast("Connected: Claude (my sign-in)"); });
          });
        }
        function setupButton(label, install) {
          return h("button", { type: "button", cls: "btn primary", text: label, on: { click: function () {
            if (!install) { runSetup(false); return; }
            askConfirm({ title: "Install Claude Code?", message: "Trigami will run Anthropic's official installer (claude.ai/install) for your Windows account only. It needs no administrator approval and adds the claude program to your user folder. Then your web browser opens so you can sign in to Claude.", confirmLabel: "Install and sign in" }).then(function (ok) {
              if (ok) runSetup(true);
            });
          } } });
        }
        function show(s) {
          clear(info);
          if (s.state === "ready") { stopPoll(); connect(); return; }
          if (s.state === "error") {
            stopPoll(); c.setChip(["bad", "Needs attention"]);
            info.appendChild(h("div", { text: s.message || "Setup did not finish." }));
            info.appendChild(h("div", { cls: "row" }, setupButton("Set up again", false)));
            return;
          }
          if (s.state === "need_install") {
            stopPoll(); c.setChip(["muted", "Needs setup"]);
            info.appendChild(h("div", { text: "Claude Code is not installed on this computer. One button installs it for your account only and signs you in." }));
            info.appendChild(h("div", { cls: "row" }, setupButton("Set up Claude", true)));
            return;
          }
          c.setChip(["muted", s.state === "installing" ? "Installing…" : s.state === "signing_in" ? "Waiting for your browser" : "Working…"]);
          info.appendChild(h("div", { text: s.message || "Working…" }));
          info.appendChild(h("button", { type: "button", cls: "btn small", text: "Cancel", on: { click: function () {
            stopPoll(); api("POST", "/api/fallback/claude/cancel", {}).then(check).catch(showErr);
          } } }));
        }
        function runSetup(install) {
          err.hidden = true;
          api("POST", "/api/fallback/claude/start", { install: install }).then(function (s) {
            show(s); stopPoll();
            poll = setInterval(function () {
              if (!document.body.contains(info)) { stopPoll(); return; }
              api("GET", "/api/fallback/claude/status").then(show).catch(function (e) { stopPoll(); showErr(e); });
            }, 1500);
          }).catch(showErr);
        }
        function check() {
          c.setChip(["muted", "Checking…"]); clear(info);
          api("POST", "/api/fallback/check/claude-cli", {}).then(function (st) {
            clear(info);
            if (!st.installed) {
              c.setChip(["muted", "Needs setup"]);
              info.appendChild(h("div", { text: "Claude Code is not installed on this computer. One button installs it for your account only and signs you in." }));
              info.appendChild(h("div", { cls: "row" }, setupButton("Set up Claude", true)));
            } else if (!st.signed_in) {
              c.setChip(["muted", "Needs setup"]);
              info.appendChild(h("div", { text: "Claude Code is installed but not signed in. The button opens its sign-in page in your web browser." }));
              info.appendChild(h("div", { cls: "row" }, setupButton("Sign in to Claude", false)));
            } else {
              c.setChip(["ok", chosen(p) ? "Connected" : "Ready"]);
              info.appendChild(h("div", { text: "Uses your own Claude Code sign-in on this computer." }));
              var use = h("button", { type: "button", cls: "btn primary", text: chosen(p) ? "Use this (already on)" : "Use Claude (my sign-in)" });
              use.addEventListener("click", function () {
                if (p.added) { setup(p, { accept: true }); return; }
                connect();
              });
              info.appendChild(h("div", { cls: "row" }, use));
            }
          }).catch(function (e) {
            clear(info); c.setChip(["muted", "Not available here"]);
            info.appendChild(h("div", { text: (e && e.message) || "This check could not run." }));
          });
        }
        check();
      })();

      /* ChatGPT (my sign-in): the existing Continue-with-ChatGPT flow lives inside the card */
      (function () {
        var p = byId["chatgpt-signin"]; if (!p) return;
        var cg = p.chatgpt || {};
        var chip = !cg.available ? ["muted", "Not available here: " + (cg.reason || "no secure store")]
          : cg.plan_enabled ? ["ok", chosen(p) ? "Connected" : "Ready"] : ["muted", "Needs setup"];
        var c = card(p.id, p.label, chosen(p), chip);
        chatgptRow(p, c.body, showErr, reloadModels, rerender, function () { return setup(p); }, chosen(p));
      })();

      /* the two API-key cards: paste the key, one button does the rest */
      (r.presets || []).filter(function (x) { return x.kind === "api"; }).map(function (x) { return x.id; }).forEach(function (id) {
        var p = byId[id]; if (!p) return;
        var have = p.key_present || p.key_saved;
        var c = card(p.id, p.label, chosen(p), have ? ["ok", "Ready"] : ["muted", "Needs setup"]);
        if (p.note) c.body.appendChild(h("div", { cls: "hint", text: p.note }));
        if (p.notice) c.body.appendChild(h("div", { cls: "hint fb-notice", attrs: { "data-preset-notice": p.id }, text: p.notice }));
        if (id === "claude-api" && r.api_spend) apiSpendRow(c.body, r.api_spend, showErr, rerender);
        c.body.appendChild(h("div", { cls: "hint fb-keystate", text: p.key_saved ? "Key saved in this computer's secure store."
          : p.key_present ? "Using the key in the environment variable " + p.env + "." : "No key yet." }));
        var input = null;
        if (r.key_store) {
          input = h("input", { type: "password", id: "fb-key-" + p.id, autocomplete: "off", spellcheck: false,
            placeholder: p.key_saved ? "Paste a new key to replace the saved one" : "Paste your key", attrs: { "aria-label": "Paste your key" } });
          c.body.appendChild(field("Paste your key", input));
        } else if (!have) {
          c.body.appendChild(h("div", { cls: "hint", text: "This computer has no secure place to keep a key, and Trigami never writes a key to a file. Set the environment variable " + p.env + " instead (Windows: setx " + p.env + " your-key, in a terminal), then restart Trigami." }));
        }
        if (!have && r.key_store) c.body.appendChild(steps(p.steps.slice(0, 1)));
        var use = h("button", { type: "button", cls: "btn primary", text: chosen(p) ? "Use this (already on)" : "Use " + p.label });
        use.addEventListener("click", function () {
          err.hidden = true;
          var typed = input ? input.value : "";
          var step = typed ? api("PUT", "/api/fallback/keys/" + p.env, { key: typed }) : Promise.resolve();
          step.then(function () { if (input) input.value = ""; return setup(p); }).catch(showErr);
        });
        var row = h("div", { cls: "row" }, use);
        if (p.key_saved) {
          row.appendChild(h("button", { type: "button", cls: "btn small", text: "Remove key", on: { click: function () {
            askConfirm({ title: "Remove the saved key?", message: "Trigami forgets the key. It is not changed at " + (id === "claude-api" ? "Anthropic" : id === "openai-api" ? "OpenAI" : p.label.replace(/ \(API key\)$/, "")) + ".", confirmLabel: "Remove key", danger: true }).then(function (ok) {
              if (ok) api("DELETE", "/api/fallback/keys/" + p.env).then(function () { toast("Key removed"); return reloadModels(); }).then(rerender).catch(showErr);
            });
          } } }));
        }
        c.body.appendChild(row);
      });

      /* another model from my list */
      (function () {
        var inUse = S.st && S.st.model;
        var names = (r.models || []).filter(function (n) { return n !== inUse || n === cfg.model; });  // the model in use cannot be its own backup
        var c = card("other", "Another model from my list", otherChosen, names.length ? ["ok", "Ready"] : ["muted", "Needs setup"]);
        if (!names.length) { c.body.appendChild(h("div", { cls: "hint", text: "Add a second model to your list above first; the one in use cannot be its own backup." })); return; }
        var sel = h("select", { id: "fb-model" });
        names.forEach(function (n) { sel.appendChild(h("option", { value: n, text: modelLabel(n) })); });
        if (otherChosen) sel.value = cfg.model;
        c.body.appendChild(field("Model", sel));
        c.body.appendChild(h("div", { cls: "row" }, h("button", { type: "button", cls: "btn primary", text: "Use this model", on: { click: function () {
          err.hidden = true;
          api("PUT", "/api/fallback", { model: sel.value, on_stuck: true, on_unsure: true, mode: cfg.model ? cfg.mode : "ask", on_down: cfg.model ? cfg.on_down : false, daily_cap: cfg.model ? cfg.daily_cap : 30 })
            .then(function () { toast("Fallback is on: " + sel.value); return rerender(); }).catch(showErr);
        } } })));
      })();

      /* off */
      (function () {
        var c = card("off", "Off", !cfg.model, ["muted", cfg.model ? "" : "No fallback"]);
        if (cfg.model) c.body.appendChild(h("div", { cls: "row" }, h("button", { type: "button", cls: "btn", text: "Turn fallback off", on: { click: function () {
          api("PUT", "/api/fallback", { model: "" }).then(function () { toast("Fallback is off"); return rerender(); }).catch(showErr);
        } } })));
      })();

      foldCards();

      /* build 69 (C2): "Add a local server": LM Studio or vLLM running on this computer or your network, with the steps in plain words */
      var locals = r.local_servers || [];
      if (locals.length && modelsBox) {
        var lbody = h("div", { cls: "fb-local-body", id: "fb-local-body", hidden: true });
        var lbtn = h("button", { type: "button", cls: "btn", text: "Add a local server", attrs: { "aria-expanded": "false", "aria-controls": "fb-local-body" } });
        lbtn.addEventListener("click", function () { var on = lbody.hidden; lbody.hidden = !on; lbtn.setAttribute("aria-expanded", on ? "true" : "false"); });
        lbody.appendChild(h("p", { cls: "hint", text: "A local server is a program on this computer or your network that runs a model. It needs no key and costs nothing." }));
        locals.forEach(function (sv) {
          var ol = h("ol", { cls: "fb-local-steps" });
          localServerSteps(sv).forEach(function (line) { ol.appendChild(h("li", { text: line.replace(/^\d+\.\s*/, "") })); });
          var go = h("button", { type: "button", cls: "btn small", text: sv.added ? sv.label + " is already in your list" : "Add " + sv.label, disabled: !!sv.added });
          go.addEventListener("click", function () { modelForm(modelsBox, null, null, { name: sv.entry_name, entry: sv.entry }); modelsBox.scrollIntoView(); });
          lbody.appendChild(h("div", { cls: "fb-local-item" }, h("strong", { text: sv.label }), ol, go));
        });
        panel.appendChild(h("div", { cls: "fb-local" }, h("div", { cls: "row" }, lbtn), lbody));
      }

      /* advanced */
      var mode = selectField("Before handing over", "fb-mode", [["ask", "Ask me first"], ["auto", "Do it automatically"]], cfg.mode, "fb-mode");
      var unsure = switchRow("When my model is not sure", cfg.on_unsure, "fb-unsure");
      var stuck = switchRow("When my model is stuck", cfg.on_stuck, "fb-stuck");
      var down = switchRow("When my model is down or unreachable", cfg.on_down, "fb-down");
      var after = h("input", { type: "number", id: "fb-after", value: String(cfg.stuck_after), min: "1", max: "50" });
      var cap = h("input", { type: "number", id: "fb-cap", value: String(cfg.daily_cap == null ? 30 : cfg.daily_cap), min: "0", max: "10000", disabled: cfg.daily_cap == null });
      var unlimited = h("input", { type: "checkbox", id: "fb-unlimited", checked: cfg.daily_cap == null });
      unlimited.addEventListener("change", function () { cap.disabled = unlimited.checked; });
      var save = h("button", { type: "button", cls: "btn primary", text: "Save fallback settings" });
      save.addEventListener("click", function () {
        err.hidden = true;
        api("PUT", "/api/fallback", { model: cfg.model || "", mode: mode.control.value, on_down: down.control.checked,
          on_stuck: stuck.control.checked, on_unsure: unsure.control.checked, stuck_after: Math.round(Number(after.value)),
          daily_cap: unlimited.checked ? null : Math.round(Number(cap.value)) })
          .then(function () { toast("Saved fallback settings"); return rerender(); }).catch(showErr);
      });
      var adv = h("details", { cls: "fb-advanced" }, h("summary", { text: "Advanced" }));
      adv.appendChild(mode.node); adv.appendChild(unsure.node); adv.appendChild(stuck.node);
      adv.appendChild(field("After N bad steps in a row", after));
      adv.appendChild(down.node);
      adv.appendChild(field("Hand-offs per day", cap));
      adv.appendChild(h("label", { cls: "opt", for: "fb-unlimited" }, unlimited, "Unlimited"));
      adv.appendChild(h("div", { cls: "hint", attrs: { "data-fb-files": "1" }, text: "The text of project files the run has already read (up to 8,000 characters in all, secrets removed; never a secret or settings file, never a file outside the project) is included when the stuck step is about one. In Ask mode the card shows that text before anything is sent. Never in Private mode." }));
      adv.appendChild(h("div", { cls: "hint", text: "Braveheart does not unlock this limit: the model can never change its own spending cap. Only you can, here." }));
      adv.appendChild(h("div", { cls: "row" }, save));
      panel.appendChild(adv);
      box.appendChild(helpPanel(r, showErr));
    });
  }

  /* build 69 (A11/A9b): "Help before giving up": the minutes before Trigami counts a run as stuck, the web search and the second look.
     Local-only on the server; GET /api/help/settings says whether a fallback is set up. */
  function helpPanel(fb, showErr) {
    var panel = h("section", { cls: "panel", attrs: { id: "help-panel", "data-setting": "models.help" } },
      h("h2", { text: "Help before giving up" }),
      h("p", { cls: "hint", text: "When a run is stuck, Trigami can look things up before it stops." }));
    var body = h("div"); panel.appendChild(body);
    Promise.all([api("GET", "/api/help/settings"), api("GET", "/api/advanced")]).then(function (both) {
      var r = both[0], more = both[1];
      var cfg = r.settings || {}, lim = (r.limits && r.limits.no_progress_minutes) || [1, 60], setUp = !!r.fallback_set_up;
      var mins = h("input", { type: "number", id: "help-minutes", value: String(cfg.no_progress_minutes), min: String(lim[0]), max: String(lim[1]), step: "1" });
      body.appendChild(field("Minutes without progress before I look for help", mins, null, "Between " + lim[0] + " and " + lim[1] + " minutes."));
      var web = switchRow("Search the web by myself when stuck", cfg.web_search_when_stuck, null, "models.help.web");
      var look = switchRow("Second look by the fallback model before I say done", cfg.second_look && setUp, null, "models.help.look");
      body.appendChild(web.node);
      body.appendChild(look.node);
      body.appendChild(h("p", { cls: "hint", text: "The second look sends a short summary of the task and result to the fallback model. It counts against its daily limit and never happens in Private mode." }));
      /* build 74: the finish check (on by default) and the second look by another model (off by default). Build 121: one choice for the
         finish check and the fresh eyes check; a saved number of extra steps still counts */
      var end = selectField("Check finished work", "help-end-check", [["off", "Off"], ["standard", "Standard"], ["fresh", "Fresh eyes"]],
        endCheckOf(cfg, more), null, "models.help.end_check",
        "Standard checks each thing you asked for against test results. Fresh eyes also looks at the work again from the start.");
      var fullLook = switchRow("Second look by another model", cfg.second_look_full === true && setUp, null, "models.help.second_look_full");
      body.appendChild(end.node);
      body.appendChild(fullLook.node);
      body.appendChild(h("p", { cls: "hint", attrs: { "data-help-full": "1" }, text: "Sends your request, the requirement list and the changed files to the fallback model for one more look. Off in Private mode." }));
      if (!setUp) {
        fullLook.control.disabled = true; fullLook.control.checked = false;
        fullLook.node.classList.add("disabled");
        look.control.disabled = true; look.control.checked = false;
        look.node.classList.add("disabled");
        body.appendChild(h("p", { cls: "hint", attrs: { "data-help-why": "1" }, text: "The second look is grayed out because no fallback model is set up. Choose one above." }));
      }
      function save(extra, label) {
        return api("PUT", "/api/help/settings", extra).then(function () { toast("Saved " + label); }).catch(function (e) { showErr(e); toast((e && e.message) || "Not saved", true); });
      }
      web.control.addEventListener("change", function () { save({ web_search_when_stuck: web.control.checked }, "the web search setting"); });
      look.control.addEventListener("change", function () { save({ second_look: look.control.checked }, "the second look setting"); });
      var saving = Promise.resolve();   /* one after the other, because the arrow keys change it several times in a row */
      end.control.addEventListener("change", function () {
        var v = endCheckValues(end.control.value);
        saving = saving.then(function () { return api("PUT", "/api/help/settings", { finish_check: v.finish_check }); })
          .then(function () { cfg.finish_check = v.finish_check; return api("PUT", "/api/advanced", { fresh_eyes: v.fresh_eyes }); })
          .then(function () { more.fresh_eyes = v.fresh_eyes; toast("Saved the check of finished work"); })
          .catch(function (e) { end.control.value = endCheckOf(cfg, more); showErr(e); toast((e && e.message) || "Not saved", true); });
      });
      fullLook.control.addEventListener("change", function () { save({ second_look_full: fullLook.control.checked }, "the second look by another model"); });
      mins.addEventListener("change", function () {
        var v = Number(mins.value);
        if (!(v >= lim[0] && v <= lim[1])) { toast("Pick a number from " + lim[0] + " to " + lim[1] + ".", true); mins.value = String(cfg.no_progress_minutes); return; }
        save({ no_progress_minutes: v }, "the minutes");
      });
    }).catch(function (e) { body.appendChild(h("p", { cls: "hint", text: "These settings could not be loaded: " + ((e && e.message) || "try again") + "." })); });
    return panel;
  }

  /* ---- Claude API: this month's spend and the monthly cap (apispend.py) ---- */
  function apiSpendRow(body, s, showErr, rerender) {
    function usd(n) { return "$" + Number(n).toFixed(2); }
    body.appendChild(h("div", { cls: "hint", attrs: { "data-api-spend": "1" },
      text: "This month: " + usd(s.dollars) + " of " + usd(s.cap) + (s.cap === 0 ? " (Claude API calls are off)" : "") + ". Once the cap is reached, Trigami stops calling the Claude API until next month." }));
    var cap = h("input", { type: "number", id: "api-cap", value: String(s.cap), min: "0", max: "1000", step: "0.01" });
    body.appendChild(field("Monthly cap (dollars, 0 turns the Claude API off)", cap));
    body.appendChild(h("div", { cls: "row" }, h("button", { type: "button", cls: "btn small", text: "Save cap", on: { click: function () {
      api("PUT", "/api/api-spend", { cap: Number(cap.value) }).then(function () { toast("Saved the monthly cap"); return rerender(); }).catch(showErr);
    } } })));
  }

  /* ---- Continue with ChatGPT (self-contained block): sign in with a ChatGPT account, use its plan as the fallback ---- */
  function chatgptRow(p, panel, showErr, reloadModels, rerender, useIt, isChosen) {
    var c = p.chatgpt || {};
    var row = h("div", { cls: "fb-row" });
    panel.appendChild(row);
    var box = h("div", { cls: "chatgpt-box", attrs: { "aria-live": "polite" } });
    panel.appendChild(box);
    if (!c.available) {
      box.appendChild(h("div", { cls: "hint", text: "Not available on this computer: " + c.reason + "." }));
      return;
    }
    box.appendChild(h("div", { cls: "hint fb-notice", text: p.notice }));
    var poll = null;
    function stopPoll() { if (poll) { clearInterval(poll); poll = null; } }
    function waitForBrowser() {
      stopPoll();
      poll = setInterval(function () {
        if (!document.body.contains(box)) { stopPoll(); return; }
        api("GET", "/api/fallback/chatgpt/status").then(function (s) {
          if (s.attempt.status === "waiting") return;
          stopPoll();
          if (s.attempt.status === "error") showErr({ message: s.attempt.message || "The ChatGPT sign-in did not finish. Press Continue with ChatGPT to try again." });
          if (s.attempt.status === "done" && s.plan_enabled && !isChosen) {  // build 54: signed in and plan use on: finish the setup without another click
            useIt().then(function () { toast("Connected: ChatGPT (my sign-in)"); });
            return;
          }
          rerender();
        }).catch(function (e) { stopPoll(); showErr(e); });
      }, 1500);
    }
    function start(extra) {
      return api("POST", "/api/fallback/chatgpt/start", extra || {}).then(function () { toast("Finish signing in in your web browser"); rerender(); })
        .catch(showErr);
    }
    function signInButton(label, extra) {
      var b = h("button", { type: "button", cls: "btn primary siwc-btn" }, h("span", { text: label }));
      b.addEventListener("click", function () { start(extra); });
      return b;
    }
    var att = c.attempt || {};
    if (att.status === "waiting") {
      row.appendChild(h("span", { cls: "grow" }));
      row.appendChild(h("span", { cls: "chip", text: "waiting for your browser" }));
      box.appendChild(h("div", { cls: "hint", text: "A ChatGPT sign-in page opened in your web browser. Finish it there; this page updates by itself." }));
      box.appendChild(h("button", { type: "button", cls: "btn small", text: "Cancel sign-in", on: { click: function () {
        api("POST", "/api/fallback/chatgpt/cancel", {}).then(rerender).catch(showErr);
      } } }));
      waitForBrowser();
      return;
    }
    if (att.status === "plan_off") {
      box.appendChild(h("div", { cls: "warnbox", text: "You are signed in, but ChatGPT plan use isn't enabled for this sign-in, so nothing will run on your plan. You can enable it (you will be asked again in your browser), or use an OpenAI API key instead." }));
    }
    var accounts = c.accounts || [];
    accounts.forEach(function (a) {
      var line = h("div", { cls: "list-item chatgpt-acct" },
        h("span", { cls: "name", text: a.email || "ChatGPT account" }));
      if (a.active) line.appendChild(h("span", { cls: "chip", text: "in use" }));
      if (!a.signed_in) line.appendChild(h("span", { cls: "chip muted", text: "signed out" }));
      else if (a.plan_enabled) line.appendChild(h("span", { cls: "chip ok", text: "Using ChatGPT plan" }));
      else line.appendChild(h("span", { cls: "chip bad", text: "plan use isn't enabled" }));
      line.appendChild(h("span", { cls: "grow" }));
      if (!a.active) line.appendChild(h("button", { type: "button", cls: "btn small", text: "Use this account", on: { click: function () {
        api("POST", "/api/fallback/chatgpt/use", { client_id: a.client_id }).then(rerender).catch(showErr);
      } } }));
      if (!a.signed_in) line.appendChild(h("button", { type: "button", cls: "btn small", text: "Sign in again", on: { click: function () { start({ reauth: a.client_id }); } } }));
      else if (!a.plan_enabled) line.appendChild(h("button", { type: "button", cls: "btn small", text: "Enable ChatGPT plan use", on: { click: function () { start({ reauth: a.client_id, enable_plan: true }); } } }));
      line.appendChild(h("button", { type: "button", cls: "btn small", text: "Sign out", on: { click: function () {
        askConfirm({ title: "Sign out of ChatGPT?", message: "Trigami will revoke its access to " + (a.email || "this account") + " and remove the sign-in from this computer.", confirmLabel: "Sign out", danger: true }).then(function (ok) {
          if (!ok) return;
          api("POST", "/api/fallback/chatgpt/signout", { client_id: a.client_id }).then(function (r) { toast(r.message); rerender(); }).catch(showErr);
        });
      } } }));
      box.appendChild(line);
    });
    if (c.plan_enabled) {
      box.appendChild(h("div", { cls: "hint" }, "Fallback requests count toward your ChatGPT plan's usage limit, shared with your other ChatGPT apps. ",
        h("a", { href: c.usage_url, target: "_blank", rel: "noopener noreferrer", text: "Manage usage" }), " · ",
        h("a", { href: "https://help.openai.com", target: "_blank", rel: "noopener noreferrer", text: "Learn more" })));
      box.appendChild(h("div", { cls: "row" }, h("button", { type: "button", cls: "btn primary", text: isChosen ? "Use this (already on)" : "Use ChatGPT (my sign-in)", on: { click: useIt } })));
      if (p.added) {
        var sel = h("select", { id: "chatgpt-model" });
        sel.appendChild(h("option", { value: "default", text: "Loading models…" }));
        api("GET", "/api/fallback/chatgpt/models").then(function (m) {
          clear(sel);
          sel.appendChild(h("option", { value: "default", text: "First model on my plan" }));
          (m.models || []).forEach(function (x) { sel.appendChild(h("option", { value: x.slug, text: x.display_name })); });
          sel.value = m.current || "default";
          if (sel.value !== (m.current || "default")) sel.value = "default";
        }).catch(function () { clear(sel); sel.appendChild(h("option", { value: "default", text: "Models unavailable right now" })); });
        sel.addEventListener("change", function () {
          api("POST", "/api/fallback/chatgpt/model", { slug: sel.value }).then(function () { toast("Saved ChatGPT model"); return reloadModels(); }).catch(showErr);
        });
        box.appendChild(field("Model on your ChatGPT plan", sel));
        box.appendChild(h("span", { cls: "chip ok", text: "added as " + p.entry_name }));
      }
    }
    var hasSigned = accounts.some(function (a) { return a.signed_in; });
    box.appendChild(h("div", { cls: "row" }, signInButton(hasSigned ? "Continue with ChatGPT (another account)" : "Continue with ChatGPT")));
    if (c.welcome) {
      askConfirm({ title: "You're using your ChatGPT plan", message: "Eligible fallback requests now run on your ChatGPT plan. Use Manage usage to see your limits. This is separate from anything else Trigami does.", confirmLabel: "Got it", cancelLabel: "Later" })
        .then(function (ok) { if (ok) api("POST", "/api/fallback/chatgpt/welcomed", {}).then(rerender).catch(showErr); });
    }
  }

  /* ---- sharing a model with my other computers, and using one from another computer ---- */
  function secShare(box) {
    return api("GET", "/api/share").then(function (r) {
      clear(box);
      var panel = h("section", { cls: "panel", attrs: { id: "share-panel", "data-setting": "models.share" } }, h("h2", { text: "Share with my other computers" }));
      box.appendChild(panel);
      panel.appendChild(h("p", { cls: "hint", text: r.note }));
      if (!r.available) {
        panel.appendChild(h("div", { cls: "warnbox", text: "Sharing needs an optional add-on. Install it with: pip install \"trigami[share]\"" }));
        return;
      }
      var cfg = r.config || {};
      var modelSel = h("select", { id: "sh-model" });
      (r.models || []).forEach(function (n) { modelSel.appendChild(h("option", { value: n, text: modelLabel(n) })); });
      if (cfg.model) modelSel.value = cfg.model;
      var addrSel = h("select", { id: "sh-addr" });
      (r.candidates || []).forEach(function (c) { addrSel.appendChild(h("option", { value: c.address, text: c.address + " (" + c.kind + ")" })); });
      addrSel.appendChild(h("option", { value: "127.0.0.1", text: "127.0.0.1 (this computer only, for testing)" }));
      if (cfg.bind && cfg.bind[0]) addrSel.value = cfg.bind[0];
      var port = h("input", { type: "number", id: "sh-port", value: String(cfg.port || 8765) });
      var label = h("input", { type: "text", id: "sh-label", value: cfg.label || r.default_label || "", autocomplete: "off" });
      var wakeStart = h("input", { type: "text", id: "sh-wake-start", value: (cfg.wake_start || []).length ? JSON.stringify(cfg.wake_start) : "", autocomplete: "off" });
      var wakeStop = h("input", { type: "text", id: "sh-wake-stop", value: (cfg.wake_stop || []).length ? JSON.stringify(cfg.wake_stop) : "", autocomplete: "off" });
      var err = h("div", { cls: "warnbox", hidden: true, attrs: { role: "alert" } });
      function show(e) { err.hidden = false; err.textContent = e.message || "Something went wrong"; }
      /* "Shut down the model after N idle minutes" (1 to 120), with Never at the far end (stored as 0). */
      var NEVER = 121;
      var idle = h("input", { type: "range", id: "sh-idle", min: "1", max: String(NEVER), step: "1",
        value: String(cfg.idle_minutes === 0 ? NEVER : (cfg.idle_minutes || 10)) });
      var idleLabel = h("div", { cls: "hint", id: "sh-idle-label", attrs: { "aria-live": "polite" } });
      function idleMinutes() { var v = parseInt(idle.value, 10); return v >= NEVER ? 0 : v; }
      function idleText() {
        var m = idleMinutes();
        return m === 0 ? "Never shut the model down" : "Shut down the model after " + m + " idle minute" + (m === 1 ? "" : "s");
      }
      function paintIdle() { idleLabel.textContent = idleText(); idle.setAttribute("aria-valuetext", idleText()); }
      paintIdle();
      var idleTimer = null;
      idle.addEventListener("input", function () {
        paintIdle();
        clearTimeout(idleTimer);
        idleTimer = setTimeout(function () {  /* saved, and applied to a running share, with no restart */
          api("PUT", "/api/share", { idle_minutes: idleMinutes() }).then(function () { err.hidden = true; }).catch(show);
        }, 300);
      });
      var idleBox = h("div", { cls: "field", attrs: { "data-setting": "share.idle" } },
        h("div", { cls: "lab" }, h("label", { for: "sh-idle", text: "Idle shutdown" })), idle, idleLabel,
        h("div", { cls: "hint", text: "Only a model that sharing started is ever shut down. One you started yourself is left alone. Changes apply at once." }));
      function parseList(inp) { var t = inp.value.trim(); if (!t) return []; return JSON.parse(t); }
      function body() {
        return { model: modelSel.value, bind: [addrSel.value], port: parseInt(port.value, 10), label: label.value.trim() || "Computer",
          wake_start: parseList(wakeStart), wake_stop: parseList(wakeStop), idle_minutes: idleMinutes() };
      }
      if (!r.running) {
        panel.appendChild(h("div", { cls: "form-grid" },
          field("Model to share", modelSel, null, "Only a model running on this computer can be shared."),
          field("Listen on", addrSel, null, "A specific address; never every network."),
          field("Port", port), field("Name other computers see", label)));
        panel.appendChild(idleBox);
        panel.appendChild(h("details", { cls: "more" }, h("summary", { text: "Wake the model when asked (optional)" }),
          h("div", { cls: "form-grid" },
            field("Start command", wakeStart, null, "A program and its arguments as a list, for example [\"C:\\\\tools\\\\server.exe\", \"-m\", \"model.gguf\"]. Run without a shell."),
            field("Stop command", wakeStop, null, "Same format. Leave empty to end the process that was started."))));
        panel.appendChild(err);
        panel.appendChild(h("p", null, h("button", { type: "button", cls: "btn primary", id: "sh-start", text: "Start sharing", on: { click: function () {
          err.hidden = true;
          var b;
          try { b = body(); } catch (x) { show({ message: "The start and stop commands must be lists such as [\"program\", \"argument\"]." }); return; }
          var wakeChanged = JSON.stringify(b.wake_start) !== JSON.stringify(cfg.wake_start || []) || JSON.stringify(b.wake_stop) !== JSON.stringify(cfg.wake_stop || []);
          var ready = wakeChanged ? askTyped({ title: "Run these commands on this computer?", word: "run",
            message: "Sharing will run the start command when another computer asks a question, and the stop command when the model is idle. They run as you, without a shell.",
            details: h("pre", { cls: "code", text: "Start: " + (b.wake_start.length ? JSON.stringify(b.wake_start) : "(none)") + "\nStop: " + (b.wake_stop.length ? JSON.stringify(b.wake_stop) : "(none)") }),
            confirmLabel: "Save and start", danger: true }) : Promise.resolve(true);
          ready.then(function (ok) {
            if (!ok) return;
            if (wakeChanged) b.confirmed = true;
            return api("PUT", "/api/share", b).then(function () { return api("POST", "/api/share/start"); }).then(function () { return secShare(box); });
          }).catch(show);
        } } })));
        return;
      }
      panel.appendChild(h("p", null, h("span", { cls: "chip ok", text: "Sharing is on" }), " ",
        (r.listening || []).map(function (l) { return l.address + ":" + l.port; }).join(", "),
        " | the model is " + (r.state === "ready" ? "running" : r.state === "waking" ? "waking up" : "asleep")));
      panel.appendChild(err);
      panel.appendChild(idleBox);
      var pairing = r.pairing;
      if (pairing) {
        var c = pairing.code;
        panel.appendChild(h("div", { cls: "list-item" }, h("strong", { id: "sh-code", text: "Connection code " + c.slice(0, 3) + " " + c.slice(3) }),
          h("span", { cls: "sub", text: "good for " + Math.ceil(pairing.expires_in / 60) + " minutes, " + pairing.tries_left + " tries left. This computer's ID: " + r.fingerprint })));
      }
      (r.events || []).forEach(function (e) { panel.appendChild(h("p", { cls: "hint", text: e })); });
      panel.appendChild(h("p", { cls: "row" },
        h("button", { type: "button", cls: "btn", text: pairing ? "Show a new code" : "Show a connection code", on: { click: function () { api("POST", "/api/share/code").then(function () { return secShare(box); }).catch(show); } } }),
        h("button", { type: "button", cls: "btn deny", text: "Stop sharing", on: { click: function () { api("POST", "/api/share/stop").then(function () { return secShare(box); }).catch(show); } } })));
      panel.appendChild(h("h3", { text: "Connected computers" }));
      var devs = h("div", { cls: "list" });
      (r.devices || []).forEach(function (d) {
        devs.appendChild(h("div", { cls: "list-item" }, h("span", { cls: "name", text: d.name }), h("span", { cls: "grow" }),
          h("button", { type: "button", cls: "btn small deny", text: "Unpair", on: { click: function () {
            api("DELETE", "/api/share/devices/" + encodeURIComponent(d.id)).then(function () { toast("Unpaired " + d.name); return secShare(box); }).catch(show);
          } } })));
      });
      if (!(r.devices || []).length) devs.appendChild(h("p", { cls: "hint", text: "No computers are paired yet." }));
      panel.appendChild(devs);
      panel.appendChild(h("p", { cls: "hint", text: "Windows may block other computers until you allow them. This program never changes your firewall. To allow them, run this in an administrator PowerShell:" }));
      panel.appendChild(h("pre", { cls: "code", text: r.firewall }));
      panel.appendChild(h("button", { type: "button", cls: "btn small", text: "Copy the line", on: { click: function () {
        copyToClipboard(r.firewall, "Copied", "Select the line and copy it");
      } } }));
    });
  }

  function secPair(box, parent) {
    clear(box);
    var panel = h("section", { cls: "panel", attrs: { id: "pair-panel", "data-setting": "models.pair" } }, h("h2", { text: "Use a model on another computer" }));
    box.appendChild(panel);
    panel.appendChild(h("p", { cls: "hint", text: "On the other computer, open Models and start sharing. It shows a 6-digit code. Enter its address and the code here." }));
    var addr = h("input", { type: "text", id: "pr-addr", placeholder: "100.64.1.2", autocomplete: "off" });
    var port = h("input", { type: "number", id: "pr-port", value: "8765" });
    var code = h("input", { type: "text", id: "pr-code", placeholder: "123456", autocomplete: "off", inputMode: "numeric" });
    var out = h("div", { cls: "hint", attrs: { "aria-live": "polite" } });
    var found = h("div", { cls: "list" });
    panel.appendChild(h("p", null, h("button", { type: "button", cls: "btn", text: "Look for computers", on: { click: function () {
      clear(found); found.appendChild(document.createTextNode("Looking..."));
      api("GET", "/api/pair/hosts").then(function (r) {
        clear(found);
        if (!r.available) { found.appendChild(h("p", { cls: "hint", text: r.message })); return; }
        if (!r.hosts.length) found.appendChild(h("p", { cls: "hint", text: "None found. Type the address instead." }));
        r.hosts.forEach(function (x) {
          found.appendChild(h("div", { cls: "list-item" }, h("span", { cls: "name", text: x.name }), h("span", { cls: "sub", text: x.address + ":" + x.port }), h("span", { cls: "grow" }),
            h("button", { type: "button", cls: "btn small", text: "Pick", on: { click: function () { addr.value = x.address; port.value = String(x.port); code.focus(); } } })));
        });
      }).catch(function (e) { clear(found); found.appendChild(h("span", { cls: "status-bad", text: e.message })); });
    } } })));
    panel.appendChild(found);
    panel.appendChild(h("div", { cls: "form-grid" }, field("Address", addr), field("Port", port), field("Connection code", code)));
    panel.appendChild(h("p", null, h("button", { type: "button", cls: "btn primary", id: "pr-go", text: "Connect and test", on: { click: function () {
      clear(out); out.appendChild(document.createTextNode("Connecting..."));
      api("POST", "/api/pair", { host: addr.value.trim(), port: parseInt(port.value, 10), code: code.value.trim() }).then(function (r) {
        clear(out);
        out.appendChild(h("span", { cls: r.test.ok ? "status-ok" : "status-bad", text: "Connected to " + r.host_name + " as " + r.model + ". " + r.test.detail }));
        code.value = "";
        return refreshState().then(function () { if (parent) return secModels(parent); });
      }).catch(function (e) { clear(out); out.appendChild(h("span", { cls: "status-bad", text: e.message })); });
    } } })));
    panel.appendChild(out);
  }

  function testModel(m, out, confirmed) {
    clear(out);
    out.appendChild(document.createTextNode("Testing..."));
    api("POST", "/api/models/" + encodeURIComponent(m.name) + "/test", { confirmed: !!confirmed }).then(function (r) {
      clear(out);
      if (r.needs_confirm) {
        out.appendChild(h("div", { cls: "warnbox", text: r.warning || "This will contact the model." }));
        out.appendChild(h("button", { type: "button", cls: "btn small primary", text: "Wake the model and test", on: { click: function () { testModel(m, out, true); } } }));
        return;
      }
      markHealth(m.name, !!r.ok);
      out.appendChild(h("span", { cls: r.ok ? "status-ok" : "status-bad", text: (r.ok ? "Works" : "Did not work") + (r.ms != null ? " (" + r.ms + " ms)" : "") + (r.detail ? ": " + r.detail : "") }));
      var sb = r.ok ? null : setupButton(r);
      if (sb) out.appendChild(h("button", { type: "button", cls: "btn small primary", text: sb.label, on: { click: function () { jumpToSetting(sb.section); } } }));
    }).catch(function (e) { clear(out); out.appendChild(h("span", { cls: "status-bad", text: e.message })); });
  }

  function modelForm(box, entry, reg, seed) {   /* seed (build 69, C2): { name, entry } starting values for a new model, such as a local server's usual address */
    clear(box);
    var isNew = !entry;
    var e = entry || Object.assign({ protocol: "openai", tool_mode: "text", timeout: 120, max_tokens: 4096, probe: true, hosted: false, engine: "auto", constrain: "auto" }, seed && seed.entry ? seed.entry : {});
    var err = h("div", { cls: "warnbox", hidden: true, attrs: { role: "alert" } });
    var f = {};
    function text(key, label, tipKey, type, hint) {
      var inp = h("input", { type: type || "text", id: "mf-" + key, value: e[key] == null ? "" : String(e[key]), autocomplete: "off" });
      if (type === "number") inp.step = "any";
      f[key] = inp;
      return field(label, inp, tipKey || key, hint);
    }
    function sel(key, label, opts) {
      var s = selectField(label, "mf-" + key, opts.map(function (o) { return [o, o]; }), e[key] || opts[0], key);
      f[key] = s.control; return s.node;
    }
    function bool(key, label) {
      var s = switchRow(label, e[key], key); f[key] = s.control; return s.node;
    }
    function visionField() {
      var s = selectField("This model can see pictures", "mf-vision", [["auto", "Detect automatically"], ["yes", "Yes"], ["no", "No"]], visionChoice(e.vision), null, null,
        "Leave on Detect automatically unless Trigami guesses wrong.");
      f.vision = s.control; return s.node;
    }
    function ownHardwareField() {  /* build 65: a model shared from another computer; the flag is set from this computer's screen only */
      var host = e.pair_name || "the other computer";
      var on = e.own_hardware_ok === true;
      var s = switchRow("Send reference pictures to this model", on, null);
      f.own_hardware = s.control; f.own_hardware_was = on;
      return h("div", {}, s.node, h("p", { cls: "hint", text: "Reference pictures will be sent to " + host + " for this model. Only turn this on if that computer is yours." }));
    }
    function deviceField() {
      var s = selectField("Where it runs", "mf-device", [["auto", "Automatic"], ["cpu", "CPU and RAM"], ["gpu", "Graphics card"]], e.device === "cpu" || e.device === "gpu" ? e.device : "auto", null, null,
        "Only used when this model is a vision model that Trigami starts for you.");
      f.device = s.control; return s.node;
    }
    /* "Check now" asks the model's own server whether it reads pictures. It can wake a sleeping model, so it is a button, never automatic. */
    function checkRow() {
      var out = h("div", { cls: "hint", attrs: { "aria-live": "polite" } });
      var btn = h("button", { type: "button", cls: "btn small", text: "Check now", disabled: isNew,
        title: isNew ? "Save the model first, then check it." : "Asks the model whether it can read pictures. This may wake the model.",
        on: { click: function () {
          btn.disabled = true; out.textContent = "Checking. A sleeping model may take a minute to wake up.";
          api("POST", "/api/models/check", { name: e.name }).then(function (c) {
            btn.disabled = false;
            out.textContent = (c.vision === true || c.vision === "yes" ? "Yes, " + e.name + " can see pictures." : c.vision === false || c.vision === "no" ? "No, " + e.name + " cannot see pictures." : "Could not tell whether " + e.name + " can see pictures.") + (c.note ? " " + c.note : "") + " Pick Yes or No above to make it final.";
          }).catch(function (x) { btn.disabled = false; out.textContent = x.message; });
        } } });
      return h("div", { cls: "row" }, btn, out);
    }
    var nameField = text("name", "Name", "model-name");
    if (!isNew) { f.name.value = e.name; f.name.disabled = true; }
    else if (seed && seed.name) f.name.value = seed.name;
    var grid = h("div", { cls: "form-grid" },
      nameField,
      text("label", "Name shown on the screens", "label", "text", "Leave it empty to show the name above."),
      sel("protocol", "Kind of server", ["openai", "anthropic", "ollama", "claude-cli", "codex-cli"]),
      text("base_url", "Server address", "base_url", "url", "Starts with http:// or https://"),
      text("model", "Model name on the server", "model", "text", "For example qwen3:8b. Leave it empty if the server only has one model."),
      text("api_key_env", "Name of the variable that holds your key", "api_key_env", "text", "Only for online services. Type the name, for example ANTHROPIC_API_KEY, never the key itself."),
      sel("tool_mode", "How it uses tools", ["text", "native", "auto"]),
      text("timeout", "Timeout (seconds)", "timeout", "number"),
      text("max_tokens", "Longest reply (tokens)", "max_tokens", "number"),
      text("context_window", "Context window (tokens)", "context_window", "number"),
      text("compact_at", "Trim at (percent)", "compact_at", "number"));
    var adv = h("details", { cls: "more" }, h("summary", { text: "Advanced" }),
      h("div", { cls: "form-grid" },
        text("num_ctx", "Ollama window (tokens)", "num_ctx", "number"),
        sel("engine", "Server kind", ["auto", "ollama", "llamacpp", "lmstudio", "vllm", "none"]),
        sel("constrain", "Tidy tool output", ["auto", "off", "always"]),
        sel("reasoning", "Reasoning option", ["none", "budget_tokens", "effort", "both"]),
        bool("probe", "Let the app ask the server what it can do"),
        bool("hosted", "This is an online service"),
        visionField(),
        deviceField(),
        bool("pinned", "Never unload this model to make room for another"),
        e.pair ? ownHardwareField() : (e.own_hardware ? h("p", { cls: "hint", text: "Runs on a computer you own: yes (changed only on this computer, in models.toml or here)." }) : null),
        text("memory_gb", "Memory it needs (GB)", null, "number", "Leave empty to let Trigami work it out."),
        text("load_seconds", "Seconds it takes to load", null, "number", "Used for the \"will load, about N s\" note in the model picker. Leave empty if unsure.")),
      checkRow());
    var save = h("button", { type: "button", cls: "btn primary", text: "Save model" });
    save.addEventListener("click", function () {
      var body = {};
      ["label", "protocol", "base_url", "model", "api_key_env", "tool_mode", "engine", "constrain", "reasoning"].forEach(function (k) { body[k] = f[k].value.trim(); });
      [["timeout", false], ["max_tokens", true], ["context_window", true], ["compact_at", true], ["num_ctx", true]].forEach(function (p) {
        var raw = f[p[0]].value.trim();
        if (raw === "") return;
        var num = Number(raw);
        if (!isFinite(num)) return;
        body[p[0]] = p[1] ? Math.round(num) : num;
      });
      body.probe = f.probe.checked; body.hosted = f.hosted.checked;
      Object.assign(body, modelExtras({ vision: f.vision.value, device: f.device.value, pinned: f.pinned.checked, memory_gb: f.memory_gb.value, load_seconds: f.load_seconds.value }));
      if (e.pair) body.pair = e.pair;
      if (e.pair && f.own_hardware && f.own_hardware.checked !== f.own_hardware_was) body.own_hardware = f.own_hardware.checked;  /* only when changed: a remote device saving another edit is then not refused */
      if (e.terms_ok) body.terms_ok = true;
      if (body.protocol === "claude-cli" || body.protocol === "codex-cli") {
        delete body.base_url;
        if (!e.terms_ok) { err.hidden = false; err.textContent = "Use the Add buttons under Fallback model: they show the sign-in notice first."; return; }
      }
      if (!body.api_key_env) delete body.api_key_env;
      if (!body.model) delete body.model;
      var name = isNew ? f.name.value.trim() : e.name;
      if (!name) { err.hidden = false; err.textContent = "Give the model a name."; return; }
      save.disabled = true;
      api("PUT", "/api/models/" + encodeURIComponent(name), body).then(function () {
        toast("Saved " + (body.label || name));
        return refreshState().then(function () { return secModels(box); });
      }).catch(function (x) { save.disabled = false; err.hidden = false; err.textContent = x.message; });
    });
    var formPanel = h("section", { cls: "panel" }, h("h2", { text: isNew ? "Add a model" : "Edit " + modelLabel(e.name) }), grid, adv, err,
      h("div", { cls: "row" }, save, h("button", { type: "button", cls: "btn", text: "Cancel", on: { click: function () { secModels(box); } } })));
    box.appendChild(formPanel);
    f.name.disabled ? f.base_url.focus() : f.name.focus();
  }

  /* ---- connections: MCP tool servers (ARCHITECTURE 1.25) ---- */
  /* MCP-UI-BEGIN: small helpers for the tool-server screen. tests/js/mcp_ui.test.js cuts this block out of the file and
     runs it against a fake DOM, so it may use only h, clear, api, toast, askConfirm, chooseFolder, field and timers. */
  var MCP_TABS = [["popular", "Popular servers"], ["paste", "Paste from a readme"], ["desktop", "From Claude Desktop"], ["remote", "Remote server"], ["manual", "Other program"]];
  var MCP_TEST_LABEL = "Test (the first time can take a minute)";
  var MCP_RUNNER_NAMES = { node: "Node.js", uv: "uv" };
  var mcpUid = 0;

  function mcpSplitNames(text) { return String(text || "").split(",").map(function (x) { return x.trim(); }).filter(Boolean); }
  function mcpSplitLines(text) { return String(text || "").split("\n").map(function (x) { return x.replace(/\r$/, ""); }).filter(function (x) { return x !== ""; }); }
  function mcpStatusInfo(st) {
    st = st || {};
    if (st.state === "running") return { cls: "ok", text: "Running" };
    if (st.state === "failed") return { cls: "bad", text: "Failed: " + (st.reason || "no reason given") };
    if (st.state === "off") return { cls: "muted", text: "Off" };
    return { cls: "muted", text: "Stopped" };
  }
  function mcpMatches(entry, query) {
    var words = String(query || "").toLowerCase().split(/\s+/).filter(Boolean);
    var hay = [entry.title, entry.description, entry.category, (entry.keywords || []).join(" ")].join(" ").toLowerCase();
    return words.every(function (w) { return hay.indexOf(w) >= 0; });
  }
  /* The notice about how much memory the tools use. `set(budget)` shows or hides it. */
  function mcpBudgetBox() {
    var node = h("p", { cls: "warnbox mcp-budget", id: "mcp-budget", hidden: true, attrs: { role: "status", "data-mcp-budget": "" } });
    return { node: node, set: function (b) { var on = !!(b && b.warn && b.text); node.textContent = on ? b.text : ""; node.hidden = !on; } };
  }
  /* "Only these tools": a checklist of what the server listed, all ticked unless turned off. Tools that are off are never
     sent to the model. Over 20 tools it gets a search box; Select all / Select none act on the rows the search shows. */
  var MCP_PICKER_SEARCH_AT = 20;
  function mcpToolPicker(s, tools, ctx) {
    var rows = [];
    var node = h("div", { cls: "mcp-picker", id: "mcp-picker-" + s.name, attrs: { "data-mcp-picker": s.name, role: "group", "aria-label": "Only these tools" } });
    var count = h("span", { cls: "hint mcp-picker-count", attrs: { "aria-live": "polite" } });
    var list = h("div", { cls: "mcp-picker-list" });
    var search = null;
    function summary() {
      var on = rows.filter(function (r) { return r.cb.checked; }).length;
      count.textContent = on + " of " + rows.length + " tools on";
    }
    function save() {
      var off = rows.filter(function (r) { return !r.cb.checked; }).map(function (r) { return r.tool.tool; });
      rows.forEach(function (r) { r.cb.disabled = true; });
      return api("PUT", "/api/mcp/servers/" + encodeURIComponent(s.name) + "/tools", { disabled: off }).then(function (r) {
        rows.forEach(function (x) { x.tool.enabled = off.indexOf(x.tool.tool) < 0; });
        summary();
        if (ctx && ctx.picked) ctx.picked(r);
      }).catch(function (e) {
        rows.forEach(function (x) { x.cb.checked = x.tool.enabled !== false; });
        summary();
        if (ctx && ctx.show) ctx.show(e);
      }).then(function () { rows.forEach(function (r) { r.cb.disabled = false; }); });
    }
    function visible(r) { return !r.item.hidden; }
    function setAll(on) {
      var changed = false;
      rows.forEach(function (r) { if (visible(r) && r.cb.checked !== on) { r.cb.checked = on; changed = true; } });
      summary();
      if (changed) save();
    }
    function filter() {
      var words = String(search ? search.value : "").toLowerCase().split(/\s+/).filter(Boolean);
      rows.forEach(function (r) {
        var hay = (r.tool.tool + " " + (r.tool.description || "")).toLowerCase();
        r.item.hidden = !words.every(function (w) { return hay.indexOf(w) >= 0; });
      });
    }
    tools.forEach(function (t, i) {
      var id = "mcp-pick-" + s.name + "-" + i;
      var cb = h("input", { type: "checkbox", id: id, checked: t.enabled !== false, attrs: { "data-mcp-tool": t.tool } });
      cb.addEventListener("change", function () { summary(); save(); });
      var item = h("label", { cls: "opt mcp-picker-row", for: id }, cb, h("span", { text: t.tool }));
      rows.push({ tool: t, cb: cb, item: item });
      list.appendChild(item);
    });
    var bar = h("div", { cls: "row" },
      h("button", { type: "button", cls: "btn small", text: "Select all", on: { click: function () { setAll(true); } } }),
      h("button", { type: "button", cls: "btn small", text: "Select none", on: { click: function () { setAll(false); } } }), count);
    if (tools.length > MCP_PICKER_SEARCH_AT) {
      search = h("input", { type: "search", id: "mcp-picker-search-" + s.name, autocomplete: "off", placeholder: "Search these tools", attrs: { "aria-label": "Search the tools of " + s.name } });
      search.addEventListener("input", filter);
    }
    node.appendChild(h("div", null, h("strong", { text: "Only these tools" }), h("span", { cls: "hint", text: "  Tools you untick are never sent to the AI." })));
    node.appendChild(bar);
    if (search) node.appendChild(search);
    node.appendChild(list);
    summary();
    return node;
  }
  function mcpErrBox() { return h("p", { cls: "status-bad", attrs: { role: "alert" }, hidden: true }); }
  function mcpSay(box, e) { box.textContent = (e && e.message) || (typeof e === "string" ? e : "Something went wrong"); box.hidden = false; }
  function mcpUnsay(box) { box.textContent = ""; box.hidden = true; }

  /* Five choices in one row of buttons. Arrow keys, Home and End move between them; only the chosen one is in the tab order. */
  function mcpTabs(panes, first, onPick) {
    var bar = h("div", { cls: "tabs mcp-tabs", attrs: { role: "tablist", "aria-label": "How to add a tool server" } });
    var btns = {};
    function pickTab(key, focus) {
      MCP_TABS.forEach(function (t) {
        var on = t[0] === key;
        btns[t[0]].setAttribute("aria-selected", on ? "true" : "false");
        btns[t[0]].setAttribute("tabindex", on ? "0" : "-1");
        panes[t[0]].hidden = !on;
      });
      if (focus) btns[key].focus();
      if (onPick) onPick(key);
    }
    MCP_TABS.forEach(function (t, i) {
      var b = h("button", { type: "button", cls: "tab", id: "mcp-tab-" + t[0], text: t[1], attrs: { role: "tab", "data-mcp-tab": t[0], "aria-controls": "mcp-pane-" + t[0], "aria-selected": "false", tabindex: "-1" } });
      b.addEventListener("click", function () { pickTab(t[0], false); });
      b.addEventListener("keydown", function (e) {
        var to = e.key === "ArrowRight" ? i + 1 : e.key === "ArrowLeft" ? i - 1 : e.key === "Home" ? 0 : e.key === "End" ? MCP_TABS.length - 1 : null;
        if (to === null) return;
        e.preventDefault();
        pickTab(MCP_TABS[(to + MCP_TABS.length) % MCP_TABS.length][0], true);
      });
      btns[t[0]] = b; bar.appendChild(b);
    });
    pickTab(first, false);
    return { node: bar, pick: pickTab };
  }
  function mcpPane(key, label) {
    return h("div", { cls: "mcp-pane", id: "mcp-pane-" + key, attrs: { role: "tabpanel", "aria-labelledby": "mcp-tab-" + key, "data-mcp-pane": key } });
  }

  /* A password box for one stored value (a program's variable or a remote server's header). Only the word stored or not set is shown. */
  function mcpSecretRow(s, name, stored, hint, ctx) {
    var inp = h("input", { type: "password", id: "mcp-env-" + s.name + "-" + name, autocomplete: "off", placeholder: stored ? "stored (type a new value to replace)" : "not set", attrs: { "aria-label": "Value for " + name } });
    var save = h("button", { type: "button", cls: "btn", text: "Save", on: { click: function () {
      api("PUT", "/api/mcp/servers/" + encodeURIComponent(s.name) + "/secret", { name: name, value: inp.value }).then(function () {
        inp.value = ""; toast("Saved. It is kept in the system secret store, not in a file."); return ctx.refresh();
      }).catch(ctx.show);
    } } });
    return h("div", { cls: "field" }, h("div", { cls: "lab" }, h("label", { for: inp.id, text: name })), inp, save, h("div", { cls: "hint", text: hint }));
  }

  /* "Show log" toggles a box with the redacted tail of the server's log. */
  function mcpLogBox(s, ctx) {
    var pre = h("pre", { cls: "code mcp-log", id: "mcp-log-" + s.name, hidden: true, attrs: { tabindex: "0", "aria-label": "Log of " + s.name } });
    var refresh = h("button", { type: "button", cls: "btn small", text: "Refresh", hidden: true });
    var toggle = h("button", { type: "button", cls: "btn small", text: "Show log", attrs: { "aria-expanded": "false", "aria-controls": pre.id } });
    function load() {
      return api("GET", "/api/mcp/servers/" + encodeURIComponent(s.name) + "/log").then(function (r) {
        pre.textContent = r && r.log ? r.log : "The log is empty.";
      }).catch(function (e) { pre.textContent = ""; ctx.show(e); });
    }
    toggle.addEventListener("click", function () {
      var open = pre.hidden;
      pre.hidden = !open; refresh.hidden = !open;
      toggle.textContent = open ? "Hide log" : "Show log";
      toggle.setAttribute("aria-expanded", open ? "true" : "false");
      if (open) load();
    });
    refresh.addEventListener("click", load);
    return h("div", { cls: "mcp-logbox" }, h("div", { cls: "row" }, toggle, refresh), pre);
  }

  /* Install Node.js or uv for this user, then poll every 2 seconds until it is done. onTick gets each answer. */
  function mcpPollInstall(onTick) {
    return new Promise(function (resolve, reject) {
      var n = 0;
      function tick() {
        api("GET", "/api/mcp/install-runner").then(function (r) {
          onTick(r);
          if (r.state === "running" && ++n < 450) setTimeout(tick, 2000);
          else resolve(r);
        }).catch(reject);
      }
      tick();
    });
  }
  function mcpFixBox(s, ctx) {
    var f = s.fix;
    if (!f) return null;
    var box = h("div", { cls: "warnbox mcp-fix", attrs: { "data-mcp-fix": f.tool } });
    var progress = h("pre", { cls: "code mcp-progress", hidden: true, attrs: { "aria-live": "polite" } });
    var note = h("p", { cls: "hint", hidden: true, attrs: { role: "status" } });
    box.appendChild(h("p", { text: f.text }));
    if (f.can_install) {
      var go = h("button", { type: "button", cls: "btn primary", text: "Install " + f.label + " for me (this PC user only, no administrator prompt)" });
      go.addEventListener("click", function () {
        askConfirm({ title: "Install " + f.label + "?", confirmLabel: "Install",
          message: "This downloads " + f.label + " from its official source, checks it, and installs it for your Windows user only. It does not ask for administrator rights and changes nothing for other users." }).then(function (ok) {
          if (!ok) return;
          go.disabled = true; progress.hidden = false; progress.textContent = "Starting..."; note.hidden = true;
          return api("POST", "/api/mcp/install-runner", { tool: f.tool, confirmed: true }).then(function () {
            return mcpPollInstall(function (r) { progress.textContent = (r.lines || []).join("\n") || "Working..."; });
          }).then(function (r) {
            note.hidden = false; note.textContent = r.message || (r.state === "done" ? "Installed." : "The install did not finish.");
            if (r.state === "done") return ctx.refresh();
            go.disabled = false;
          });
        }).catch(function (e) { go.disabled = false; ctx.show(e); });
      });
      box.appendChild(go);
    }
    if (f.url) box.appendChild(h("p", { cls: "hint" }, "Or get it yourself: ", h("a", { href: f.url, target: "_blank", rel: "noopener noreferrer", text: f.url })));
    box.appendChild(progress); box.appendChild(note);
    return box;
  }

  /* ---- Popular servers ---- */
  function mcpInputRow(entry, inp, answers) {
    var id = "mcp-cat-" + entry.id + "-" + inp.key;
    var secret = inp.kind.indexOf("secret") === 0;
    var control = h("input", { type: secret ? "password" : "text", id: id, autocomplete: "off", spellcheck: false, attrs: { "data-mcp-input": inp.key } });
    if (inp.kind === "folder") control.placeholder = "Full path of one folder";
    if (inp.kind === "file") control.placeholder = "Full path of the file";
    answers[inp.key] = control;
    var lab = inp.label + (inp.required ? " (required)" : " (optional)");
    var extra = null;
    if (inp.kind === "folder") {
      extra = h("button", { type: "button", cls: "btn small", text: "Choose folder", on: { click: function () {
        chooseFolder({ title: "Choose a folder for " + entry.title, confirmLabel: "Use this folder" }).then(function (p) { if (p) control.value = p; });
      } } });
    }
    return h("div", { cls: "field" }, h("div", { cls: "lab" }, h("label", { for: id, text: lab })),
      extra ? h("div", { cls: "folder-row" }, control, extra) : control, inp.hint ? h("div", { cls: "hint", text: inp.hint }) : null);
  }
  function mcpCatalogCard(entry, runners, ctx) {
    var answers = {};
    var err = mcpErrBox();
    var form = h("div", { cls: "mcp-addform", hidden: true });
    var open = h("button", { type: "button", cls: "btn", text: "Add", attrs: { "aria-expanded": "false" } });
    (entry.inputs || []).forEach(function (inp) { form.appendChild(mcpInputRow(entry, inp, answers)); });
    var confirm = h("button", { type: "button", cls: "btn primary", text: "Add (stays off until you approve it)" });
    form.appendChild(h("div", { cls: "confirm-actions" }, confirm));
    open.addEventListener("click", function () {
      form.hidden = !form.hidden; open.setAttribute("aria-expanded", form.hidden ? "false" : "true");
      if (!form.hidden) { var first = form.querySelector ? form.querySelector("input") : null; if (first) first.focus(); }
    });
    confirm.addEventListener("click", function () {
      mcpUnsay(err);
      var sent = {};
      var missing = null;
      (entry.inputs || []).forEach(function (inp) {
        var v = answers[inp.key].value.trim();
        if (v) sent[inp.key] = v; else if (inp.required && inp.kind.indexOf("secret") !== 0 && !missing) missing = inp.label;
      });
      if (missing) { mcpSay(err, "Fill in: " + missing + "."); return; }
      confirm.disabled = true;
      api("POST", "/api/mcp/catalog/add", { id: entry.id, answers: sent }).then(function (r) {
        Object.keys(answers).forEach(function (k) { answers[k].value = ""; });
        form.hidden = true; open.setAttribute("aria-expanded", "false");
        var need = (r.missing_secrets || []).map(function (n) {
          var hit = (entry.inputs || []).filter(function (i) { return i.name === n; })[0];
          return hit ? hit.label : n;
        });
        ctx.added(r.server.name, need.length ? "Still needed: " + need.join(", ") + ". Enter it on the server's card, then approve and test." : "");
      }).catch(function (e) { mcpSay(err, e); }).then(function () { confirm.disabled = false; });
    });
    var needs = (entry.needs || []).filter(function (n) { return n !== "none"; }).map(function (n) { return (MCP_RUNNER_NAMES[n] || n) + " (" + (runners && runners[n] ? "installed" : "not installed") + ")"; });
    return h("div", { cls: "list-item mcp-cat", attrs: { "data-mcp-catalog": entry.id } },
      h("div", { cls: "panel-head" }, h("strong", { text: entry.title }), h("span", { cls: "chip muted", text: entry.category })),
      h("p", { text: entry.description }),
      h("p", { cls: "hint", text: needs.length ? "Needs: " + needs.join(", ") : "Needs: nothing to install (a remote server)" }),
      h("p", { cls: "mcp-safety" }, h("strong", { text: "Safety: " }), entry.safety),
      h("div", { cls: "row" }, open), form, err);
  }
  function mcpPopularPane(pane, ctx) {
    var search = h("input", { type: "search", id: "mcp-catalog-search", autocomplete: "off", placeholder: "Search, for example files, github, database", attrs: { "aria-label": "Search popular tool servers" } });
    var list = h("div", { cls: "mcp-list" });
    var none = h("p", { cls: "hint", text: "Nothing matches that search.", hidden: true });
    var err = mcpErrBox();
    var data = null;
    function filter() {
      var shown = 0;
      Array.prototype.slice.call(list.children).forEach(function (c) {
        var e = c._entry;
        var ok = !e || mcpMatches(e, search.value);
        c.hidden = !ok; if (ok) shown++;
      });
      none.hidden = shown > 0 || !data;
    }
    function load() {
      return api("GET", "/api/mcp/catalog").then(function (r) {
        data = r; mcpUnsay(err); clear(list);
        r.servers.forEach(function (e) { var c = mcpCatalogCard(e, r.runners, ctx); c._entry = e; list.appendChild(c); });
        filter();
      }).catch(function (e) { mcpSay(err, e); });
    }
    search.addEventListener("input", filter);
    pane.appendChild(h("p", { cls: "hint", text: "Checked servers from well-known projects. Adding one only saves it. You approve and turn it on afterward." }));
    pane.appendChild(h("div", { cls: "field" }, h("div", { cls: "lab" }, h("label", { for: search.id, text: "Search" })), search));
    pane.appendChild(err); pane.appendChild(list); pane.appendChild(none);
    return { load: load };
  }

  /* ---- Review form, shared by Paste and Claude Desktop. It shows names and flags only, never a value. ---- */
  function mcpReviewForm(cands) {
    var node = h("div", { cls: "mcp-review", attrs: { "data-mcp-review": "1" } });
    var rows = [];
    cands.forEach(function (c) {
      var uid = ++mcpUid;
      var bad = (c.problems || []).length > 0;
      var cb = h("input", { type: "checkbox", id: "mcp-pick-" + uid, checked: !bad, disabled: bad, attrs: { "data-mcp-pick": c.key } });
      var name = h("input", { type: "text", id: "mcp-rname-" + uid, value: c.name || "", autocomplete: "off", attrs: { "aria-label": "Name for " + (c.name || "server") } });
      var row = { c: c, cb: cb, name: name };
      var card = h("div", { cls: "list-item mcp-cand", attrs: { "data-mcp-cand": c.key } },
        h("label", { cls: "setting-row", for: cb.id }, h("span", { cls: "lab", text: "Add " + (c.name || c.key) }), cb),
        h("div", { cls: "field" }, h("div", { cls: "lab" }, h("label", { for: name.id, text: "Name" })), name));
      if (c.transport === "http") {
        row.url = h("input", { type: "text", id: "mcp-rurl-" + uid, value: c.url || "", autocomplete: "off", spellcheck: false });
        card.appendChild(h("div", { cls: "field" }, h("div", { cls: "lab" }, h("label", { for: row.url.id, text: "Address" })), row.url));
      } else {
        row.args = h("textarea", { id: "mcp-rargs-" + uid, rows: 3 }); row.args.value = (c.args || []).join("\n");
        row.cwd = h("input", { type: "text", id: "mcp-rcwd-" + uid, value: c.cwd || "", autocomplete: "off", placeholder: "(optional) working folder" });
        card.appendChild(h("div", { cls: "field" }, h("div", { cls: "lab" }, "Program"), h("pre", { cls: "code", text: c.command || "" })));
        card.appendChild(h("div", { cls: "field" }, h("div", { cls: "lab" }, h("label", { for: row.args.id, text: "Arguments (one per line)" })), row.args));
        card.appendChild(h("div", { cls: "field" }, h("div", { cls: "lab" }, h("label", { for: row.cwd.id, text: "Working folder" })), row.cwd));
      }
      [["env", "Environment variable"], ["headers", "Header"]].forEach(function (g) {
        Object.keys(c[g[0]] || {}).forEach(function (n) {
          var has = !!(c[g[0]][n] && c[g[0]][n].has_value);
          card.appendChild(h("p", { cls: "mcp-secretnote " + (has ? "status-ok" : "hint") },
            h("strong", { text: g[1] + " " + n + ": " }),
            has ? "value found: it will be saved in the system secret store and not shown again" : "no value yet: you enter it after adding"));
        });
      });
      (c.warnings || []).forEach(function (w) { card.appendChild(h("p", { cls: "warnbox mcp-warn", text: w })); });
      (c.problems || []).forEach(function (p) { card.appendChild(h("p", { cls: "status-bad mcp-problem", text: p })); });
      rows.push(row); node.appendChild(card);
    });
    function picks() {
      return rows.filter(function (r) { return r.cb.checked && !r.cb.disabled; }).map(function (r) {
        var p = { key: r.c.key, name: r.name.value.trim() };
        if (r.url) p.url = r.url.value.trim(); else { p.args = mcpSplitLines(r.args.value); p.cwd = r.cwd.value.trim(); }
        return p;
      });
    }
    return { node: node, picks: picks };
  }
  /* Show the per-server answers of an import; true when at least one was added. */
  function mcpShowResults(box, results) {
    clear(box);
    var okCount = 0;
    (results || []).forEach(function (r) {
      if (r.ok) {
        okCount++;
        box.appendChild(h("p", { cls: "status-ok", text: "Added " + r.name + ". It is off until you approve it." }));
        (r.warnings || []).forEach(function (w) { box.appendChild(h("p", { cls: "warnbox mcp-warn", text: w })); });
        if ((r.missing_secrets || []).length) box.appendChild(h("p", { cls: "hint", text: "Still needed for " + r.name + ": " + r.missing_secrets.join(", ") + ". Enter it on the server's card, then approve and test." }));
      } else {
        box.appendChild(h("p", { cls: "status-bad", text: (r.name || r.key) + ": " + (r.error || "could not be added") }));
      }
    });
    return okCount;
  }
  function mcpImportButton(pane, ctx, getBody, onDone) {
    var res = h("div", { cls: "mcp-results", attrs: { "aria-live": "polite" } });
    var go = h("button", { type: "button", cls: "btn primary", text: "Add selected (they stay off until you approve)", hidden: true });
    return { results: res, button: go, wire: function (review) {
      go.addEventListener("click", function () {
        var cur = review();
        if (!cur) return;
        var picks = cur.picks();
        if (!picks.length) { mcpShowResults(res, [{ ok: false, name: "Nothing selected", error: "Tick at least one server to add." }]); return; }
        go.disabled = true;
        var body = getBody(); body.picks = picks;
        api("POST", "/api/mcp/import", body).then(function (r) {
          var n = mcpShowResults(res, r.results);
          if (n > 0) { onDone(); ctx.added((r.results.filter(function (x) { return x.ok; })[0] || {}).name || "", ""); }
        }).catch(function (e) { mcpShowResults(res, [{ ok: false, name: "Could not add", error: e.message }]); }).then(function () { go.disabled = false; });
      });
    } };
  }

  /* ---- Paste from a readme ---- */
  function mcpPastePane(pane, ctx) {
    var ta = h("textarea", { id: "mcp-paste-text", rows: 8, spellcheck: false, placeholder: "{ \"mcpServers\": { ... } }", attrs: { "aria-label": "Pasted tool server settings" } });
    var read = h("button", { type: "button", cls: "btn primary", id: "mcp-paste-read", text: "Read it" });
    var err = mcpErrBox();
    var reviewBox = h("div");
    var cur = null, sent = "";
    var imp = mcpImportButton(pane, ctx, function () { return { source: "paste", text: sent }; }, function () { ta.value = ""; sent = ""; cur = null; clear(reviewBox); imp.button.hidden = true; });
    imp.wire(function () { return cur; });
    read.addEventListener("click", function () {
      mcpUnsay(err); clear(imp.results); clear(reviewBox); cur = null; imp.button.hidden = true;
      var text = ta.value;
      if (!text.trim()) { mcpSay(err, "Paste the settings first."); return; }
      read.disabled = true;
      api("POST", "/api/mcp/parse", { text: text }).then(function (r) {
        (r.errors || []).forEach(function (m) { reviewBox.appendChild(h("p", { cls: "status-bad", text: m })); });
        if (!(r.candidates || []).length) { if (!(r.errors || []).length) mcpSay(err, "No tool servers were found in that text."); return; }
        sent = text; cur = mcpReviewForm(r.candidates);
        reviewBox.appendChild(cur.node); imp.button.hidden = false;
      }).catch(function (e) { mcpSay(err, e); }).then(function () { read.disabled = false; });
    });
    pane.appendChild(h("div", { cls: "field" }, h("div", { cls: "lab" }, h("label", { for: ta.id, text: "Paste the JSON from the server's readme, for Claude Desktop, VS Code or Cursor" })), ta,
      h("div", { cls: "hint", text: "Keys and tokens in it are saved in the system secret store and are not shown again. The text is cleared after you add." })));
    pane.appendChild(h("div", { cls: "row" }, read));
    pane.appendChild(err); pane.appendChild(reviewBox); pane.appendChild(h("div", { cls: "row" }, imp.button)); pane.appendChild(imp.results);
  }

  /* ---- From Claude Desktop ---- */
  function mcpDesktopPane(pane, ctx) {
    var look = h("button", { type: "button", cls: "btn primary", id: "mcp-desktop-look", text: "Look for Claude Desktop's settings on this PC" });
    var err = mcpErrBox();
    var found = h("p", { cls: "hint", attrs: { role: "status" } });
    var reviewBox = h("div");
    var cur = null;
    var imp = mcpImportButton(pane, ctx, function () { return { source: "claude-desktop" }; }, function () { cur = null; clear(reviewBox); imp.button.hidden = true; });
    imp.wire(function () { return cur; });
    look.addEventListener("click", function () {
      mcpUnsay(err); clear(imp.results); clear(reviewBox); cur = null; imp.button.hidden = true; found.textContent = "";
      look.disabled = true;
      api("GET", "/api/mcp/claude-desktop").then(function (r) {
        found.textContent = r.found ? "Found: " + r.path : "Not found";
        (r.errors || []).forEach(function (m) { reviewBox.appendChild(h("p", { cls: "status-bad", text: m })); });
        if (r.found && !(r.candidates || []).length && !(r.errors || []).length) reviewBox.appendChild(h("p", { cls: "hint", text: "That file lists no tool servers." }));
        if ((r.candidates || []).length) { cur = mcpReviewForm(r.candidates); reviewBox.appendChild(cur.node); imp.button.hidden = false; }
      }).catch(function (e) { mcpSay(err, e); }).then(function () { look.disabled = false; });
    });
    pane.appendChild(h("p", { cls: "hint", text: "Reads the list of tool servers you already set up in Claude Desktop, so you can pick which ones to bring over. Keys in it are saved in the system secret store and are not shown again." }));
    pane.appendChild(h("div", { cls: "row" }, look));
    pane.appendChild(found); pane.appendChild(err); pane.appendChild(reviewBox); pane.appendChild(h("div", { cls: "row" }, imp.button)); pane.appendChild(imp.results);
  }

  /* ---- Remote server ---- */
  function mcpRemotePane(pane, ctx) {
    var name = h("input", { type: "text", id: "mcp-rname", autocomplete: "off", placeholder: "notes" });
    var url = h("input", { type: "text", id: "mcp-rurl", autocomplete: "off", spellcheck: false, placeholder: "https://example.com/mcp" });
    var headers = h("input", { type: "text", id: "mcp-rheaders", autocomplete: "off", placeholder: "Authorization" });
    var err = mcpErrBox();
    var add = h("button", { type: "button", cls: "btn primary", id: "mcp-radd", text: "Add (stays off)" });
    add.addEventListener("click", function () {
      mcpUnsay(err); add.disabled = true;
      api("PUT", "/api/mcp/servers/" + encodeURIComponent(name.value.trim()), { create: true, url: url.value.trim(), header_names: mcpSplitNames(headers.value) }).then(function (s) {
        var n = name.value.trim(); name.value = ""; url.value = ""; headers.value = "";
        ctx.added(s && s.name ? s.name : n, (s && (s.header_names || []).length) ? "Enter the header value on the server's card, then approve and test." : "");
      }).catch(function (e) { mcpSay(err, e); }).then(function () { add.disabled = false; });
    });
    pane.appendChild(h("p", { cls: "infobox", text: "A remote server is a tool server on the internet or on another computer. Servers that need a browser sign-in are not supported yet. If the server gives you a personal access token, add a header named Authorization and later type its value as: Bearer <your token>." }));
    pane.appendChild(h("div", { cls: "form-grid" },
      field("Name", name, null, "Lowercase letters, digits and dashes."),
      field("Address", url, null, "Starts with https://. Use http://localhost only for a server on this computer."),
      field("Header names (optional)", headers, null, "Names only, separated by commas, for example Authorization. You type the values afterward on the server's card.")));
    pane.appendChild(err); pane.appendChild(h("p", null, add));
  }

  /* ---- Other program (the original form) ---- */
  function mcpManualPane(pane, ctx) {
    var name = h("input", { type: "text", id: "mcp-name", autocomplete: "off", placeholder: "files" });
    var cmd = h("input", { type: "text", id: "mcp-cmd", autocomplete: "off", placeholder: "npx or a full path" });
    var args = h("textarea", { id: "mcp-args", rows: 3, placeholder: "One argument per line" });
    var cwd = h("input", { type: "text", id: "mcp-cwd", autocomplete: "off", placeholder: "(optional) full path of a folder outside your projects" });
    var envs = h("input", { type: "text", id: "mcp-envs", autocomplete: "off", placeholder: "API_TOKEN, OTHER_NAME (names only, you enter the values after)" });
    var err = mcpErrBox();
    pane.appendChild(h("div", { cls: "form-grid" },
      field("Name", name, null, "Lowercase letters, digits and dashes."), field("Program", cmd, null, "The program that starts the server. It is found on PATH; you see the full path before approving."),
      field("Arguments", args), field("Working folder", cwd), field("Environment variable names", envs, null, "Only the names go in the settings file. Values are stored in the system secret store.")));
    pane.appendChild(err);
    pane.appendChild(h("p", null, h("button", { type: "button", cls: "btn primary", id: "mcp-add", text: "Add (stays off)", on: { click: function () {
      var body = { create: true, command: cmd.value.trim(), args: mcpSplitLines(args.value), cwd: cwd.value.trim(), env_names: mcpSplitNames(envs.value) };
      mcpUnsay(err);
      api("PUT", "/api/mcp/servers/" + encodeURIComponent(name.value.trim()), body).then(function (s) { ctx.added(s && s.name ? s.name : name.value.trim(), ""); }).catch(function (e) { mcpSay(err, e); });
    } } })));
  }

  /* The whole "Add a tool server" area: five choices, one pane each. */
  function mcpAddPanel(ctx) {
    var box = h("details", { cls: "more", attrs: { "data-setting": "connections.add" } }, h("summary", { text: "Add a tool server" }));
    var panes = {};
    MCP_TABS.forEach(function (t) { panes[t[0]] = mcpPane(t[0], t[1]); });
    var popular = mcpPopularPane(panes.popular, ctx);
    mcpPastePane(panes.paste, ctx); mcpDesktopPane(panes.desktop, ctx); mcpRemotePane(panes.remote, ctx); mcpManualPane(panes.manual, ctx);
    var tabs = mcpTabs(panes, "popular", function (key) { if (key === "popular") popular.load(); });
    box.appendChild(tabs.node);
    MCP_TABS.forEach(function (t) { box.appendChild(panes[t[0]]); });
    box.addEventListener("toggle", function () { if (box.open) popular.load(); });
    return { node: box, tabs: tabs, popular: popular };
  }
  /* MCP-UI-END */

  function secConnections(outer, before) {
    var box = h("div"); outer.insertBefore(box, before || null);
    var panel = h("section", { cls: "panel", attrs: { "data-setting": "connections.servers" } });
    var err = h("p", { cls: "status-bad", attrs: { role: "alert" }, hidden: true });
    function show(e) { err.textContent = (e && e.message) || "Something went wrong"; err.hidden = false; }
    panel.appendChild(h("div", { cls: "panel-head" }, h("h2", { text: "Tool servers (MCP)" })));
    panel.appendChild(h("p", { cls: "hint", text: "A tool server gives the AI extra tools, such as a file indexer or a database browser. Each one is a program that runs on this computer as you, or a remote server you give an address. Nothing starts until you add it, approve its exact command or address and turn it on. Every use of its tools asks you first, unless you mark a tool \"always allow\"." }));
    panel.appendChild(err);
    var budgetBox = mcpBudgetBox();
    panel.appendChild(budgetBox.node);
    var list = h("div", { cls: "mcp-list" });
    panel.appendChild(list);
    box.appendChild(panel);

    function reload() {
      return api("GET", "/api/mcp").then(function (r) {
        budgetBox.set(r.budget);
        clear(list);
        if (!r.servers.length) list.appendChild(h("p", { cls: "hint", text: "No tool servers yet. The AI uses only its built-in tools." }));
        r.servers.forEach(function (s) { list.appendChild(serverCard(s)); });
      }).catch(show);
    }
    var ctx = { show: show, refresh: reload, picked: function (r) { err.hidden = true; budgetBox.set(r && r.budget); }, added: function (name, more) {
      err.hidden = true;
      reload().then(function () {
        var card = name ? list.querySelector('[data-mcp-server="' + name + '"]') : null;
        if (card && card.scrollIntoView) { card.scrollIntoView({ block: "center" }); card.classList.add("flash"); setTimeout(function () { card.classList.remove("flash"); }, 1700); }
      });
      toast(name ? "Added " + name + ". It is off until you approve it." + (more ? " " + more : "") : "Added.");
    } };

    function commandText(s) {
      var p = s.plan;
      if (s.transport === "http") return s.url;
      if (!p) return s.command + (s.args.length ? " " + s.args.join(" ") : "");
      return p.program + (p.args.length ? " " + p.args.join(" ") : "");
    }
    function approvalDetails(s) {
      var p = s.plan;
      if (p.transport === "http") return "Address: " + p.url + "\nHeaders sent: " + (p.header_names.length ? p.header_names.join(", ") : "(none)");
      return "Program: " + p.program + "\nArguments: " + (p.args.length ? JSON.stringify(p.args) : "(none)") + "\nFolder: " + p.cwd + "\nVariables passed: " + (p.env_names.length ? p.env_names.join(", ") : "(none)");
    }
    function toolRows(s, tools, into) {
      clear(into);
      if (!tools || !tools.length) { into.appendChild(h("p", { cls: "hint", text: "No tools listed yet. Press Test to start the server and list them." })); return; }
      into.appendChild(mcpToolPicker(s, tools, ctx));
      tools.forEach(function (t) {
        var cb = h("input", { type: "checkbox", id: "mcp-allow-" + t.name, checked: !!t.always_allow });
        cb.addEventListener("change", function () {
          api("PUT", "/api/mcp/allow", { tool: t.name, allow: cb.checked, def_hash: t.def_hash }).then(function () { err.hidden = true; }).catch(function (e) { cb.checked = !cb.checked; show(e); });
        });
        into.appendChild(h("div", { cls: "list-item mcp-tool" },
          h("div", null, h("strong", { text: t.name }), t.properties && t.properties.length ? h("span", { cls: "hint", text: "  (" + t.properties.join(", ") + ")" }) : null),
          h("div", { cls: "hint", text: t.description || "No description." }),
          h("label", { cls: "setting-row", for: cb.id }, h("span", { cls: "lab", text: "Always allow this tool" }), h("span", { cls: "switch" }, cb, h("span", { cls: "track" })))));
      });
    }
    function serverCard(s) {
      var remote = s.transport === "http";
      var state = s.plan_error ? ["bad", "Problem"] : !s.approved ? ["muted", "Needs approval"] : !s.enabled ? ["muted", "Off"] : s.running ? ["ok", "On"] : ["ok", "On (starts with the next task)"];
      var st = mcpStatusInfo(s.status);
      var tools = h("div", { cls: "mcp-tools" });
      toolRows(s, s.tools, tools);
      var actions = h("div", { cls: "confirm-actions" });
      if (!s.approved && !s.plan_error) {
        actions.appendChild(h("button", { type: "button", cls: "btn primary", text: "Review and approve", on: { click: function () {
          askTyped({ title: remote ? "Let Trigami connect to this address?" : "Let this program run on this computer?", word: remote ? "connect" : "run", confirmLabel: "Approve", danger: true,
            message: remote ? "Turning this server on sends the AI's requests to this address, with the headers listed. Approve only a server you trust. If the address or the header names change, you will be asked again."
              : "Turning this server on starts this program as you, with your files and network. Approve only a program you trust. If the command, its arguments, its folder or the program file changes, you will be asked again.",
            details: h("pre", { cls: "code", text: approvalDetails(s) }) })
            .then(function (ok) { if (!ok) return; return api("POST", "/api/mcp/servers/" + encodeURIComponent(s.name) + "/approve", { digest: s.plan.digest, confirmed: true }).then(reload); })
            .catch(show);
        } } }));
      } else if (s.approved) {
        var sw = h("input", { type: "checkbox", id: "mcp-on-" + s.name, checked: !!s.enabled });
        sw.addEventListener("change", function () {
          api("POST", "/api/mcp/servers/" + encodeURIComponent(s.name) + "/enable", { enabled: sw.checked }).then(reload).catch(function (e) { sw.checked = !sw.checked; show(e); });
        });
        actions.appendChild(h("label", { cls: "setting-row", for: sw.id }, h("span", { cls: "lab", text: "Turn on" }), h("span", { cls: "switch" }, sw, h("span", { cls: "track" }))));
        var test = h("button", { type: "button", cls: "btn", text: MCP_TEST_LABEL, on: { click: function () {
          test.disabled = true; test.textContent = "Testing...";
          api("POST", "/api/mcp/servers/" + encodeURIComponent(s.name) + "/test").then(function (r) {
            err.hidden = true; toolRows(s, r.tools, tools);
            if (r.notes && r.notes.length) toast(r.notes.join(" "));
          }).catch(show).then(function () { test.disabled = false; test.textContent = MCP_TEST_LABEL; });
        } } });
        actions.appendChild(test);
      }
      actions.appendChild(h("button", { type: "button", cls: "btn deny", text: "Remove", on: { click: function () {
        askTyped({ title: "Remove " + s.name + "?", word: "remove", confirmLabel: "Remove", danger: true,
          message: "The server is stopped and forgotten, with its stored secrets and \"always allow\" marks." })
          .then(function (ok) { if (ok) return api("DELETE", "/api/mcp/servers/" + encodeURIComponent(s.name)).then(reload); }).catch(show);
      } } }));
      var card = h("div", { cls: "list-item mcp-server", attrs: { "data-mcp-server": s.name } },
        h("div", { cls: "panel-head" }, h("strong", { text: s.name }), h("span", { cls: "chip muted mcp-transport", text: remote ? "Remote" : "Program" }), h("span", { cls: "chip " + state[0], text: state[1] })),
        h("p", { cls: "mcp-status " + st.cls, attrs: { "data-mcp-status": s.status ? s.status.state : "" }, text: st.text }),
        h("pre", { cls: "code", text: commandText(s) }),
        s.plan_error ? h("p", { cls: "status-bad", text: s.plan_error }) : null,
        mcpFixBox(s, ctx));
      if (remote) {
        (s.header_names || []).forEach(function (n) { card.appendChild(mcpSecretRow(s, n, !!(s.headers && s.headers[n]), "Sent to this server as a header. Leave it empty and Save to forget it.", ctx)); });
      } else {
        (s.env_names || []).forEach(function (n) { card.appendChild(mcpSecretRow(s, n, !!(s.env && s.env[n]), "Passed to this server as an environment variable. Leave it empty and Save to forget it.", ctx)); });
      }
      card.appendChild(actions);
      card.appendChild(mcpLogBox(s, ctx));
      card.appendChild(h("details", { cls: "more" }, h("summary", { text: "Tools" + (s.tools && s.tools.length ? " (" + s.tools.length + ")" : "") }), tools));
      return card;
    }

    panel.appendChild(mcpAddPanel(ctx).node);
    return reload();
  }

  /* ---- connections: use Trigami as a worker for Claude or Codex (ARCHITECTURE 1.27) ---- */
  function secWorker(outer) {
    var panelEl = h("section", { cls: "panel", attrs: { "data-setting": "connections.worker" } });
    outer.appendChild(panelEl);
    var err = h("p", { cls: "status-bad", attrs: { role: "alert" }, hidden: true });
    function show(e) { err.textContent = (e && e.message) || "Something went wrong"; err.hidden = false; }
    function copy(text) {
      copyToClipboard(text, "Copied");
    }
    function codeBlock(text) {
      var pre = h("pre", { cls: "code", text: text, attrs: { tabindex: "0" } });
      return h("div", { cls: "codeblock" }, pre, h("button", { type: "button", cls: "btn small", text: "Copy", on: { click: function () { copy(text); } } }));
    }
    function save(patch, undo) {
      return api("PUT", "/api/worker", patch).then(function (x) { err.hidden = true; return x; }).catch(function (e) { if (undo) undo(); show(e); });
    }
    function build(r) {
      clear(panelEl);
      var st = r.settings;
      panelEl.appendChild(h("div", { cls: "panel-head" }, h("h2", { text: "Use Trigami as a worker" })));
      panelEl.appendChild(h("p", { cls: "hint", text: "Let Claude Code, Claude Desktop or Codex hand a small, bounded job (write tests, summarize logs) to your local model, to save their usage. The job runs under your own safety settings. The other tool cannot change them, and a step that needs your approval is refused and reported back to it. This is off until you turn it on, and nothing runs unless that tool starts it." }));
      if (r.problem) panelEl.appendChild(h("p", { cls: "status-bad", text: r.problem }));
      panelEl.appendChild(err);
      var on = switchRow("Allow other AI tools to use Trigami", st.enabled, null, "connections.worker.enabled");
      on.control.addEventListener("change", function () {
        var want = on.control.checked;
        function send() { return api("PUT", "/api/worker", { enabled: want, confirmed: true }).then(function (x) { build({ settings: x.settings, problem: "", projects: r.projects, clients: r.clients }); }); }
        if (!want) { send().catch(function (e) { on.control.checked = true; show(e); }); return; }
        askConfirm({ title: "Allow other AI tools to use Trigami?", message: "Claude Code, Claude Desktop or Codex, once you set them up below, will be able to start tasks on your local model in your Trigami projects. Your safety settings still apply, and approvals are refused, not granted.", confirmLabel: "Turn on" })
          .then(function (ok) { if (!ok) { on.control.checked = false; return; } return send(); }).catch(function (e) { on.control.checked = false; show(e); });
      });
      panelEl.appendChild(on.node);
      var callers = h("div", { cls: "field", attrs: { role: "group", "aria-label": "Tools to serve" } });
      callers.appendChild(h("div", { cls: "lab" }, h("strong", { text: "Tools I allow" })));
      [["claude-code", "Claude Code"], ["claude-desktop", "Claude Desktop"], ["codex", "Codex"]].forEach(function (c) {
        var any = st.callers.indexOf("*") >= 0;
        var cb = h("input", { type: "checkbox", id: "wk-" + c[0], checked: st.callers.indexOf(c[0]) >= 0 || any, disabled: any });
        cb.addEventListener("change", function () {
          var next = st.callers.filter(function (x) { return x !== c[0]; });
          if (cb.checked) next.push(c[0]);
          save({ callers: next }, function () { cb.checked = !cb.checked; }).then(function (x) { if (x) st.callers = x.settings.callers; });
        });
        callers.appendChild(h("label", { cls: "opt", for: "wk-" + c[0] }, cb, c[1]));
      });
      callers.appendChild(h("div", { cls: "hint", text: "The name comes from the setup command below. It is a label, not a password: any program you run as yourself could use it." }));
      panelEl.appendChild(callers);
      var ap = selectField("When a step needs your approval", "wk-approval", [["deny", "Refuse that step and keep going"], ["stop", "Refuse it and stop the task"]], st.approval, null, "connections.worker.approval");
      ap.control.addEventListener("change", function () { save({ approval: ap.control.value }); });
      panelEl.appendChild(ap.node);
      var cloud = switchRow("Allow models that run in the cloud (they may cost money)", st.allow_cloud_models, null, "connections.worker.cloud");
      cloud.control.addEventListener("change", function () { save({ allow_cloud_models: cloud.control.checked, confirmed: true }, function () { cloud.control.checked = !cloud.control.checked; }); });
      panelEl.appendChild(cloud.node);
      var brw = switchRow("Allow the web browser (the browse tool)", st.allow_browse, null, "connections.worker.browse");
      brw.control.addEventListener("change", function () {
        var want = brw.control.checked;
        function undo() { brw.control.checked = !want; }
        if (!want) { save({ allow_browse: false }, undo); return; }
        askConfirm({ title: "Let other AI tools use the web browser?", message: "A task started by another tool may then open web pages in a real browser (Trigami's own clean profile) at the level set under Safety, Web. Passwords and anything that may spend money are always refused for a task. Pages can hide text meant to trick the assistant.", confirmLabel: "Turn on" })
          .then(function (ok) { if (!ok) { undo(); return; } save({ allow_browse: true, confirmed: true }, undo); }).catch(function () { undo(); });
      });
      panelEl.appendChild(brw.node);
      panelEl.appendChild(h("p", { cls: "hint", text: "Off by default. When on, a task may use a real browser with the level set under Settings > Safety > Web > Web browsing (Look only or Full; Off becomes Look only). Typing a password and anything that may spend money are always refused for a task." }));
      var bx = switchRow("Let those tasks browse in my own browser (the Trigami extension)", st.browse_extension, null, "connections.worker.browse_extension");
      bx.control.addEventListener("change", function () {
        var want = bx.control.checked;
        function undo() { bx.control.checked = !want; }
        if (!want) { save({ browse_extension: false }, undo); return; }
        askConfirm({ title: "Let other AI tools use your own browser?", message: "A task started by another tool (Claude Code, Codex and the like) may then read pages and act in the browser you linked, signed in as you, on the sites you list below, for projects whose Browser profile is My browser (extension). THAT TOOL RECEIVES EVERYTHING THE TASK READS from those sites, and the text of a page may contain instructions aimed at that tool. Trigami does each step itself and refuses anything that would need a question (posting, sending, signing in, paying, forms, buttons that are not plainly harmless), but it cannot stop the tool from using what it read. The key for this is kept in your computer's secret store, and any program running as your Windows user can use it. Trigami has to be open. Turn this on only if you need it.", confirmLabel: "Turn on", danger: true })
          .then(function (ok) { if (!ok) { undo(); return; } save({ browse_extension: true, confirmed: true }, undo); }).catch(function () { undo(); });
      });
      panelEl.appendChild(bx.node);
      var sitesIn = h("input", { type: "text", id: "worker-ext-sites", attrs: { spellcheck: "false", placeholder: "news.example.com, *.example.org", "aria-label": "Sites worker tasks may use in my browser" } });
      sitesIn.value = (st.browse_extension_sites || []).join(", ");
      panelEl.appendChild(field("Sites those tasks may use (separate with commas; empty means none)", sitesIn, null, "A host like news.example.com, or *.example.com for a whole domain. This list is separate from the sites you allowed in the extension: both must allow a site.", "connections.worker.browse_extension_sites"));
      panelEl.appendChild(h("div", { cls: "row" }, h("button", { type: "button", cls: "btn small", text: "Save the sites", on: { click: function () {
        var list = sitesIn.value.split(",").map(function (x) { return x.trim().toLowerCase(); }).filter(Boolean);
        save({ browse_extension_sites: list, confirmed: true }, function () { sitesIn.value = (st.browse_extension_sites || []).join(", "); });
      } } })));
      panelEl.appendChild(h("p", { cls: "hint", text: "Off by default, and needs the web browser switch above. Needs this window open (so it conflicts with \"Say busy while this window is open\"). Settings > Connections has the pairing." }));
      var wait = switchRow("Say \"busy\" while this window is open", st.refuse_when_app_open, null, "connections.worker.wait");
      wait.control.addEventListener("change", function () { save({ refuse_when_app_open: wait.control.checked }, function () { wait.control.checked = !wait.control.checked; }); });
      panelEl.appendChild(wait.node);
      panelEl.appendChild(h("p", { cls: "hint", text: "Only one task runs at a time. If you are running one here, the other tool is told Trigami is busy and can try again." }));
      var setup = h("details", { cls: "more" }, h("summary", { text: "Setup steps for each tool" }));
      var c = r.clients;
      var cc = c["claude-code"], cd = c["claude-desktop"], cx = c["codex"];
      function step(n, text) { return h("p", { cls: "step", text: n + ". " + text }); }
      setup.appendChild(h("h3", { text: "Claude Code" }));
      setup.appendChild(step(1, "Open a terminal and paste this line, then press Enter:"));
      setup.appendChild(codeBlock(cc.command_line));
      setup.appendChild(step(2, "Start Claude Code and type /mcp. It should list trigami as connected."));
      setup.appendChild(h("p", { cls: "hint", text: "To share it with one project instead, put this in that project's .mcp.json:" }));
      setup.appendChild(codeBlock(cc.file_text));
      setup.appendChild(h("p", { cls: "hint", text: cc.note }));
      setup.appendChild(h("h3", { text: "Claude Desktop" }));
      setup.appendChild(step(1, "In Claude Desktop open Settings, then Developer, then Edit Config."));
      setup.appendChild(step(2, "Add this to the file (" + cd.file_name + "). If it already has mcpServers, add only the trigami entry inside it:"));
      setup.appendChild(codeBlock(cd.file_text));
      setup.appendChild(step(3, "Save, then quit Claude Desktop completely and start it again."));
      setup.appendChild(h("h3", { text: "Codex" }));
      setup.appendChild(step(1, "Open " + cx.file_name + " in a text editor."));
      setup.appendChild(step(2, "Add this block at the end. The long tool timeout matters: Codex stops a tool after 60 seconds by default:"));
      setup.appendChild(codeBlock(cx.file_text));
      setup.appendChild(step(3, "Start Codex and type /mcp to check that trigami is listed."));
      panelEl.appendChild(setup);
    }
    return api("GET", "/api/worker").then(build).catch(function (e) { panelEl.appendChild(h("p", { cls: "status-bad", text: (e && e.message) || "Could not load" })); });
  }

  /* ================= extensions (ARCHITECTURE 1.9) =================
     One self-contained block: the theme application, and Settings > Extensions. */
  var EXT_COLOR_VARS = { bg: "--bg", surface: "--surface", raised: "--raised", sunken: "--sunken", line: "--line", line_soft: "--line-soft",
    text: "--text", muted: "--muted", faint: "--faint", accent: "--accent", accent_ink: "--accent-ink", accent_soft: "--accent-soft",
    teal: "--teal", coral: "--coral" };
  var extTheme = null;

  function applyExtTheme() {
    var root = document.documentElement;
    Object.keys(EXT_COLOR_VARS).forEach(function (k) { root.style.removeProperty(EXT_COLOR_VARS[k]); });
    if (!extTheme) return;
    var mode = root.getAttribute("data-theme");
    var prefersLight = !!(window.matchMedia && window.matchMedia("(prefers-color-scheme: light)").matches);
    var dark = mode === "dark" ? true : mode === "light" ? false : !prefersLight;
    var side = (dark ? extTheme.dark : extTheme.light) || {};
    Object.keys(side).forEach(function (k) {
      if (EXT_COLOR_VARS[k] && /^#[0-9a-fA-F]{6}$/.test(side[k])) root.style.setProperty(EXT_COLOR_VARS[k], side[k]);
    });
  }
  function loadExtTheme() {
    return api("GET", "/api/extensions").then(function (r) { extTheme = r.theme || null; applyExtTheme(); }).catch(function () { /* the default colors stay */ });
  }

  function secExtensions(outer, before) {
    var box = h("div"); outer.insertBefore(box, before || null);
    var err = h("p", { cls: "status-bad", attrs: { role: "alert" }, hidden: true });
    function show(e) { err.textContent = (e && e.message) || "Something went wrong"; err.hidden = false; }
    function reload() { var next = box.nextSibling; outer.removeChild(box); return secExtensions(outer, next); }
    var list = h("div", { cls: "mcp-list", attrs: { "data-setting": "extensions.list" } });
    var panelEl = h("section", { cls: "panel" }, h("div", { cls: "panel-head" }, h("h2", { text: "Extensions" })), err, list);
    box.appendChild(panelEl);

    function permList(x) {
      return h("ul", { cls: "ext-perms" }, x.permissions.map(function (p) {
        return h("li", null, h("strong", { text: p.name }), " " + p.text + (p.enforced ? "" : "."));
      }));
    }
    function details(x) {
      var kids = [permList(x)];
      if (x.tools && x.tools.length) kids.push(h("p", { cls: "hint", text: "Tools: " + x.tools.map(function (t) { return t.name; }).join(", ") + ". Each time the AI uses one, you are asked first." }));
      if (x.isolated) kids.push(h("p", { cls: "hint", text: "Its code runs in a separate, confined process. It never sees your license, settings or keys. Where Windows or Linux can confine it, it can write only its own folder" + (x.permissions.some(function (p) { return p.name === "network"; }) ? "" : " and has no network") + "." }));
      if (x.panels && x.panels.length) kids.push(h("p", { cls: "hint", text: "Panels: " + x.panels.map(function (p) { return p.title; }).join(", ") + "." }));
      if (x.providers && x.providers.length) kids.push(h("p", { cls: "hint", text: "Model endpoints it offers: " + x.providers.map(function (p) { return p.name + " (" + p.base_url + ")"; }).join(", ") + ". Nothing is added unless you press the button." }));
      if (x.hooks && x.hooks.length) kids.push(h("p", { cls: "hint", text: "Watches: " + x.hooks.join(", ") + ". It can add a stop or a question before a tool runs; it can never remove one." }));
      return h("div", null, kids);
    }
    function confirmEnable(x) {
      return askConfirm({
        title: "Turn on " + x.name + " for this project?", confirmLabel: "Turn on", danger: !!x.has_code,
        message: x.has_code
          ? "This extension is code that runs on this computer with your user rights. It asks for the following. Turn on only an extension you trust."
          : "This extension only changes colors; it runs no code. It asks for the following.",
        details: h("div", null, permList(x), h("p", { cls: "hint", text: "Version " + x.version + " by " + x.author + ". Fingerprint " + x.fingerprint + ". If its files change, it turns itself off." }))
      });
    }
    function card(x, themeName) {
      var state = x.error ? ["bad", "Cannot load"] : x.changed ? ["bad", "Changed, off"] : x.enabled ? ["ok", "On for this project"] : ["muted", "Off"];
      var c = h("div", { cls: "list-item mcp-server", attrs: { "data-extension": x.name } },
        h("div", { cls: "panel-head" }, h("strong", { text: x.name + (x.version ? " " + x.version : "") }),
          h("span", { cls: "chip " + (x.error ? "bad" : x.source === "builtin" ? "muted" : x.official ? "ok" : "muted"), text: x.error ? "Not loaded" : x.source === "builtin" ? "Built in" : x.official ? "Official, verified" : "Community" }),
          h("span", { cls: "chip " + state[0], text: state[1] })),
        h("div", { cls: "hint", text: (x.description || "") + " (" + (x.source === "builtin" ? "comes with Trigami" : x.where) + ")" }));
      if (x.error) { c.appendChild(h("p", { cls: "status-bad", text: x.error })); return c; }
      if (x.changed) c.appendChild(h("p", { cls: "status-bad", text: "Its files changed since you turned it on, so it is off. Look at it and turn it on again if you trust the new version." }));
      c.appendChild(h("details", { cls: "more" }, h("summary", { text: "What it asks for" }), details(x)));
      if (x.second_warning) {
        var kindText = x.second_warning.kind === "unconfined" ? "no OS sandbox on this PC" : "no network block on this PC";
        c.appendChild(h("div", { cls: "status-bad", attrs: { "data-extension-warning": x.second_warning.kind } },
          h("p", { text: "Second warning (" + kindText + "): " + x.second_warning.text }),
          h("button", { type: "button", cls: "btn", text: "I understand, allow this extension on this PC", on: { click: function () {
            askConfirm({ title: "Allow " + x.name + " without that protection?", confirmLabel: "Allow", danger: true,
              message: x.second_warning.text + " Only do this for an extension you trust. If its files change, you will be asked again." }).then(function (ok) {
              if (!ok) return;
              return api("POST", "/api/extensions/" + encodeURIComponent(x.name) + "/acknowledge", { kind: x.second_warning.kind, confirmed: true, digest: x.digest }).then(reload);
            }).catch(show);
          } } })));
      }
      var actions = h("div", { cls: "confirm-actions" });
      var sw = h("input", { type: "checkbox", id: "ext-on-" + x.name, checked: !!x.enabled });
      sw.addEventListener("change", function () {
        if (!sw.checked) { api("POST", "/api/extensions/" + encodeURIComponent(x.name) + "/enable", { enabled: false }).then(reload).catch(function (e) { sw.checked = true; show(e); }); return; }
        sw.checked = false;
        confirmEnable(x).then(function (ok) {
          if (!ok) return;
          return api("POST", "/api/extensions/" + encodeURIComponent(x.name) + "/enable", { enabled: true, confirmed: true, digest: x.digest }).then(reload);
        }).catch(show);
      });
      actions.appendChild(h("label", { cls: "setting-row", for: sw.id }, h("span", { cls: "lab", text: "Turn on for this project" }), h("span", { cls: "switch" }, sw, h("span", { cls: "track" }))));
      if (x.theme && x.enabled) {
        var using = themeName === x.name;
        actions.appendChild(h("button", { type: "button", cls: "btn" + (using ? "" : " primary"), text: using ? "Use the default colors" : "Use these colors", on: { click: function () {
          api("PUT", "/api/extensions/theme", { name: using ? "" : x.name }).then(function (r) { extTheme = r.theme || null; applyExtTheme(); return reload(); }).catch(show);
        } } }));
      }
      c.appendChild(actions);
      if (x.enabled && x.panels && x.panels.length) {
        x.panels.forEach(function (pn) {
          var out = h("div", { cls: "hint", attrs: { "data-panel": pn.id } });
          c.appendChild(h("button", { type: "button", cls: "btn", text: "Open " + pn.title, on: { click: function () {
            api("GET", "/api/extensions/" + encodeURIComponent(x.name) + "/panels/" + encodeURIComponent(pn.id)).then(function (r) {
              clear(out);
              r.blocks.forEach(function (b) {
                if (b.type === "text") out.appendChild(h("p", { text: b.text }));
                else if (b.type === "list") out.appendChild(h("ul", null, b.items.map(function (i) { return h("li", { text: i }); })));
                else if (b.type === "kv") out.appendChild(h("dl", null, b.rows.map(function (kv) { return [h("dt", { text: kv[0] }), h("dd", { text: kv[1] })]; }).reduce(function (a, b2) { return a.concat(b2); }, [])));
              });
            }).catch(show);
          } } }));
          c.appendChild(out);
        });
      }
      if (x.enabled && x.providers && x.providers.length) {
        x.providers.forEach(function (pv) {
          c.appendChild(h("button", { type: "button", cls: "btn", text: "Add model endpoint " + pv.name, on: { click: function () {
            askConfirm({ title: "Add " + pv.name + " to your models?", confirmLabel: "Add", message: x.name + " offers a " + pv.protocol + " endpoint at " + pv.base_url + ". Prompts you send to that model go to that address." }).then(function (ok) {
              if (!ok) return;
              return api("POST", "/api/extensions/" + encodeURIComponent(x.name) + "/providers/" + encodeURIComponent(pv.name) + "/add", { confirmed: true }).then(function (r) { show({ message: "Added as the model " + r.model + ". Find it under Models." }); });
            }).catch(show);
          } } }));
        });
      }
      if (x.removable) {
        c.appendChild(h("button", { type: "button", cls: "btn", text: "Remove", on: { click: function () {
          askConfirm({ title: "Remove " + x.name + "?", confirmLabel: "Remove", danger: true, message: "Its folder is deleted from your Trigami extensions folder and it is turned off everywhere." }).then(function (ok) {
            if (!ok) return;
            return api("DELETE", "/api/extensions/" + encodeURIComponent(x.name), { confirmed: true }).then(reload);
          }).catch(show);
        } } }));
      }
      return c;
    }
    return api("GET", "/api/extensions").then(function (r) {
      extTheme = r.theme || null; applyExtTheme();
      panelEl.insertBefore(h("p", { cls: "hint", text: "Extensions add tools or colors. Each is off until you turn it on for a project, and you see what it asks for first. " + r.note + " Nothing is downloaded or updated automatically." }), err);
      if (r.confinement) panelEl.insertBefore(h("p", { cls: "hint", attrs: { "data-setting": "extensions.confinement" }, text: r.confinement.text }), err);
      if (!r.extensions.length) list.appendChild(h("p", { cls: "hint", text: "No extensions installed." }));
      r.extensions.forEach(function (x) { list.appendChild(card(x, r.theme ? r.theme.name : "")); });
      list.appendChild(h("p", { cls: "hint", text: "To add one, put its folder in the extensions folder of your Trigami data folder, or install its package. See the help page Extensions." }));
    }).catch(show);
  }


  /* ---- Phone console (self-contained block): open this console on a phone, install it, get alerts ---- */
  var NOTIFY_KEY = "trigami.notify";
  var installPrompt = null;
  function storeGet(k) { try { return window.localStorage.getItem(k); } catch (e) { return null; } }
  function storeSet(k, v) { try { if (v === null) window.localStorage.removeItem(k); else window.localStorage.setItem(k, v); } catch (e) { /* private mode */ } }
  function secureContext() { return window.isSecureContext === true; }
  function isPhoneBrowser() { return !!(window.matchMedia && window.matchMedia("(pointer: coarse)").matches && window.matchMedia("(max-width: 900px)").matches); }
  function isInstalled() { return !!((window.matchMedia && window.matchMedia("(display-mode: standalone)").matches) || window.navigator.standalone); }
  function isIos() { return /iPhone|iPad|iPod/.test(navigator.userAgent || ""); }
  function notifyReady() { return secureContext() && "Notification" in window && Notification.permission === "granted" && storeGet(NOTIFY_KEY) === "1"; }
  if (secureContext() && "serviceWorker" in navigator) {
    // Optional: without the worker the console works exactly as before. The worker caches nothing.
    window.addEventListener("load", function () { navigator.serviceWorker.register("/sw.js").catch(function () {}); });
  }
  window.addEventListener("beforeinstallprompt", function (e) { e.preventDefault(); installPrompt = e; });
  /* One line from the approval card, so the alert says what is waiting. It never approves anything. */
  function confirmSummary(c) {
    var what = String(c.tool || "an action");
    var arg = String(c.args_text || c.reason || "").replace(/\s+/g, " ").trim();
    if (window.TrigamiActivity && window.TrigamiActivity.approvalWords) {   /* build 67: the plain question and the command itself, not the JSON */
      var sc = c.tool === "shell" ? window.TrigamiActivity.commandOf(c.args_text) : null;
      return clip("Approval needed: " + window.TrigamiActivity.approvalWords(c).title.replace(/\?$/, "") + (sc ? ": " + sc.command : arg ? ": " + arg : ""), 120);
    }
    return clip("Approval needed: " + what + (arg ? ": " + arg : ""), 120);
  }
  function notifyText(body, tag) {
    if (!notifyReady() || !document.hidden) return;
    var opts = { body: body, tag: tag || "trigami-note", icon: "/logo-mark-192.png" };
    if (navigator.serviceWorker && navigator.serviceWorker.ready) {
      navigator.serviceWorker.ready.then(function (reg) { return reg.showNotification("Trigami", opts); }).catch(function () {});
    } else {
      try { var n = new Notification("Trigami", opts); n.onclick = function () { window.focus(); n.close(); }; } catch (e) { /* not allowed here */ }
    }
  }

  function notifyConfirm(c) {
    if (!c || !c.id || !notifyReady() || !document.hidden) return;
    var opts = { body: confirmSummary(c), tag: "trigami-" + c.id, icon: "/logo-mark-192.png" };
    if (navigator.serviceWorker && navigator.serviceWorker.ready) {
      navigator.serviceWorker.ready.then(function (reg) { return reg.showNotification("Trigami", opts); }).catch(function () {});
    } else {
      try { var n = new Notification("Trigami", opts); n.onclick = function () { window.focus(); n.close(); }; } catch (e) { /* not allowed here */ }
    }
  }

  function secPhoneConsole(outer) {
    var panel = h("section", { cls: "panel", attrs: { id: "phone-console-panel", "data-setting": "phone.console" } });
    outer.appendChild(panel);
    var tick = null;
    function stopTick() { if (tick) { clearInterval(tick); tick = null; } }
    function fail(e) { toast((e && e.message) || "Something went wrong", true); }
    function draw() {
      stopTick();
      return api("GET", "/api/phone/console").then(function (v) {
        clear(panel);
        panel.appendChild(h("h2", { text: "Open on your phone" }));
        panel.appendChild(h("p", { cls: "hint", text: "The same Trigami you see here, in your phone's browser, over a private Tailscale link between your own devices. Nothing is opened to the internet, and you answer approval cards exactly as you do here." }));
        if (v.pro === false) panel.appendChild(h("p", { cls: "hint", text: "The phone console is part of Trigami Pro. See Settings > About." }));   /* launch build (T8b) */
        else if (v.blocked) panel.appendChild(h("p", { cls: "status-bad", attrs: { role: "alert" }, text: "Paused: " + v.blocked + "." }));
        var steps = h("ol", { cls: "steps" });
        steps.appendChild(h("li", { text: "Install Tailscale on this computer and on your phone, and sign in to the same account on both." }));
        if (v.kind === "none") {
          steps.appendChild(h("li", { text: "On this computer, turn on HTTPS in the Tailscale admin console (a one-time switch), then run this in a terminal. It gives the console a private https address on your tailnet only, never the internet:" }));
          var serveCmd = v.serve_command || "tailscale serve --bg --https=443 http://127.0.0.1:<this window's port>";
          steps.appendChild(h("pre", { cls: "out args", text: serveCmd }));
          if (window.TrigamiCopy) steps.appendChild(h("div", { cls: "row" }, window.TrigamiCopy.copyButton(h, serveCmd, { what: "the command" })));
          steps.appendChild(h("li", { text: "Come back here and select Refresh, then show the QR code." }));
          if (!v.tailscale_found) panel.appendChild(h("p", { cls: "hint", text: "Tailscale was not found on this computer." }));
        } else {
          steps.appendChild(h("li", { text: "Ready at " + v.host + (v.kind === "https" ? " (secure)" : v.kind === "local-https" ? " (HTTPS with this PC's own certificate: trust it once on the phone)" : " (plain http inside Tailscale)") + ". Select Show QR code and scan it with your phone's camera." }));
        }
        panel.appendChild(steps);
        var qrBox = h("div", { cls: "qr-box", attrs: { "aria-live": "polite" } });
        var row = h("div", { cls: "row" });
        row.appendChild(h("button", { type: "button", cls: "btn primary", text: "Show QR code", disabled: v.kind === "none" || !!v.blocked, on: { click: function () {
          api("POST", "/api/phone/console/pair", {}).then(function (r) {
            clear(qrBox);
            stopTick();
            qrBox.appendChild(h("img", { cls: "qr", src: r.qr, alt: "QR code to open Trigami on your phone", attrs: { width: "240", height: "240" } }));
            var note = h("p", { cls: "hint" });
            qrBox.appendChild(note);
            qrBox.appendChild(h("p", { cls: "hint", text: "This code works once, and for 10 minutes at most." + (v.restart_rescan ? " If you restart Trigami, scan a new one." : "") }));
            var left = r.expires_in;
            function paint() { note.textContent = left > 0 ? "Expires in " + Math.floor(left / 60) + ":" + String(left % 60).padStart(2, "0") : "Expired. Show a new QR code."; }
            paint();
            tick = setInterval(function () { left -= 1; paint(); if (left <= 0) { stopTick(); clear(qrBox); } }, 1000);
          }).catch(fail);
        } } }));
        row.appendChild(h("button", { type: "button", cls: "btn", text: "Refresh", on: { click: function () { draw(); } } }));
        panel.appendChild(row);
        panel.appendChild(qrBox);
        if (v.kind === "http") panel.appendChild(h("p", { cls: "hint", text: "Over plain http the console works, but browsers only allow Install and alerts on a secure (https) address." }));
        // Install and alerts are per device, so they show in whichever browser you are using now.
        panel.appendChild(h("h3", { text: "On this device" }));
        var dev = h("div", { cls: "phone-device" });
        panel.appendChild(dev);
        if (isInstalled()) dev.appendChild(h("p", { text: "Installed as an app on this device." }));
        else if (isPhoneBrowser()) {
          if (!secureContext()) dev.appendChild(h("p", { cls: "hint", text: "Add to Home Screen from your browser menu puts a shortcut here. Full install and alerts need a secure (https) address." }));
          else if (installPrompt) dev.appendChild(h("button", { type: "button", cls: "btn", text: "Install as app", on: { click: function () { installPrompt.prompt(); installPrompt = null; } } }));
          else dev.appendChild(h("p", { cls: "hint", text: isIos() ? "To install: tap the Share button in Safari, then Add to Home Screen." : "To install: open the browser menu, then Add to Home screen (or Install app)." }));
        }
        var nrow = switchRow("Alert me on this device when an approval is waiting", notifyReady(), null, "phone.console.notify");
        nrow.control.addEventListener("change", function () {
          if (!nrow.control.checked) { storeSet(NOTIFY_KEY, null); toast("Alerts are off on this device"); return; }
          if (!secureContext() || !("Notification" in window)) { nrow.control.checked = false; toast("Alerts need a secure (https) address.", true); return; }
          Notification.requestPermission().then(function (perm) {
            if (perm !== "granted") { nrow.control.checked = false; storeSet(NOTIFY_KEY, null); toast("Notifications are blocked for this site in your browser settings.", true); return; }
            storeSet(NOTIFY_KEY, "1"); toast("Alerts are on");
          });
        });
        dev.appendChild(nrow.node);
        dev.appendChild(h("p", { cls: "hint", text: "Alerts show only while Trigami is open in this browser or app (a background tab counts). Browsers deliver alerts to a closed app only through Google's or Apple's servers, which would send your task text outside your own devices, so Trigami does not do that. To be told when it is closed, use Telegram below. An alert only opens Trigami; you still approve in the card." }));
      }).catch(loadFail(panel));
    }
    return draw();
  }

  /* ---- Phone approvals (self-contained block): answer approval cards from a Telegram bot you made ---- */
  function secPhone(outer) {
    var panel = h("section", { cls: "panel", attrs: { id: "phone-panel", "data-setting": "phone.telegram" } });
    outer.appendChild(panel);
    var poll = null;
    function stopPoll() { if (poll) { clearInterval(poll); poll = null; } }
    function fail(e) { toast((e && e.message) || "Something went wrong", true); }
    function draw() {
      return api("GET", "/api/phone").then(function (v) {
        clear(panel);
        panel.appendChild(h("h2", { text: "Telegram" }));
        panel.appendChild(h("p", { cls: "hint", text: "Optional: also get approvals in Telegram. When a task needs your OK, Trigami can also send the question to your phone through a Telegram bot that only you own, so a long job does not sit waiting at this computer. It is off until you set it up. Telegram sees what the message says (the command or file path)." }));
        if (!v.available) { panel.appendChild(h("p", { cls: "status-bad", text: v.reason })); return; }
        if (v.enabled && v.blocked) panel.appendChild(h("p", { cls: "status-bad", attrs: { role: "alert" }, text: "Paused: " + v.blocked + "." }));
        else if (v.error) panel.appendChild(h("p", { cls: "hint", text: "Last problem: " + v.error }));
        // Step 1: the bot token
        var tok = h("input", { type: "password", id: "phone-token", autocomplete: "off", attrs: { spellcheck: "false", placeholder: v.token_saved ? "Saved. Paste a new token to replace it" : "123456789:ABC..." } });
        var saveTok = h("button", { type: "button", cls: "btn", text: v.token_saved ? "Replace token" : "Save token", on: { click: function () {
          var val = tok.value; tok.value = "";
          api("PUT", "/api/phone/token", { token: val }).then(function () { toast("Bot saved"); return draw(); }).catch(fail);
        } } });
        panel.appendChild(h("ol", { cls: "hint" },
          h("li", { text: "In Telegram, open a chat with @BotFather, send /newbot and follow the two questions. It replies with a token." }),
          h("li", { text: "Paste the token here. It is kept in this computer's secure store, never in a file." })));
        panel.appendChild(field("Bot token" + (v.bot ? " (your bot: @" + v.bot + ")" : ""), tok));
        panel.appendChild(h("div", { cls: "row" }, saveTok));
        if (!v.token_saved) return;
        // Step 2: connect the phone
        var step2 = h("div");
        panel.appendChild(step2);
        if (v.paired && !v.pairing) {
          step2.appendChild(h("p", { text: "Connected to " + (v.phone || "your phone") + "." }));
        } else if (v.pairing && v.pairing.state === "found") {
          step2.appendChild(h("p", { text: "Found " + (v.pairing.found || "an account") + ". Is that you?" }));
          step2.appendChild(h("div", { cls: "row" },
            h("button", { type: "button", cls: "btn primary", text: "Yes, use this phone", on: { click: function () { api("POST", "/api/phone/pair/confirm", {}).then(draw).catch(fail); } } }),
            h("button", { type: "button", cls: "btn", text: "No", on: { click: function () { api("DELETE", "/api/phone/pair").then(draw).catch(fail); } } })));
        } else if (v.pairing) {
          step2.appendChild(h("p", { text: "On your phone, open this link and press Start (or send your bot the message below). This works for 10 minutes." }));
          step2.appendChild(window.TrigamiCopy
            ? window.TrigamiCopy.valueRow(h, String(v.pairing.link), { label: "Link", what: "the link", href: /^https:\/\//i.test(String(v.pairing.link)) ? String(v.pairing.link) : null })
            : h("p", {}, h("a", { href: v.pairing.link, target: "_blank", rel: "noopener noreferrer", text: v.pairing.link })));
          step2.appendChild(window.TrigamiCopy ? window.TrigamiCopy.valueRow(h, "/start " + v.pairing.code, { label: "Or send your bot this message", what: "the message" }) : h("p", { cls: "sub", text: "/start " + v.pairing.code }));
          step2.appendChild(h("div", { cls: "row" }, h("button", { type: "button", cls: "btn", text: "Cancel", on: { click: function () { api("DELETE", "/api/phone/pair").then(draw).catch(fail); } } })));
          stopPoll();
          poll = setInterval(function () {
            if (!document.body.contains(panel)) { stopPoll(); return; }
            api("GET", "/api/phone").then(function (n) { if (!n.pairing || n.pairing.state !== "waiting") { stopPoll(); draw(); } }).catch(function () { stopPoll(); });
          }, 2000);
        }
        if (!v.pairing) {
          step2.appendChild(h("div", { cls: "row" }, h("button", { type: "button", cls: "btn" + (v.paired ? "" : " primary"), text: v.paired ? "Connect a different phone" : "Connect my phone", on: { click: function () {
            api("POST", "/api/phone/pair", {}).then(draw).catch(fail);
          } } })));
        }
        if (!v.paired) return;
        // Step 3: turn it on
        var sw = switchRow("Send approval questions to my phone", v.enabled, null, "phone.telegram.enabled");
        sw.control.addEventListener("change", function () {
          api("PUT", "/api/phone", { enabled: sw.control.checked }).then(function () { toast(sw.control.checked ? "Phone approvals are on" : "Phone approvals are off"); return draw(); })
            .catch(function (e) { fail(e); sw.control.checked = !sw.control.checked; });
        });
        panel.appendChild(sw.node);
        panel.appendChild(h("div", { cls: "row" },
          h("button", { type: "button", cls: "btn", text: "Send a test message", on: { click: function () { api("POST", "/api/phone/test", {}).then(function () { toast("Sent. Check your phone"); }).catch(fail); } } }),
          h("button", { type: "button", cls: "btn deny", text: "Forget this bot and phone", on: { click: function () {
            askConfirm({ title: "Forget the bot and phone?", message: "The token is removed from this computer and approvals stop going to your phone.", confirmLabel: "Forget", danger: true }).then(function (ok) {
              if (ok) api("DELETE", "/api/phone").then(function () { toast("Removed"); return draw(); }).catch(fail);
            });
          } } })));
        panel.appendChild(h("p", { cls: "hint", text: "A question waits 10 minutes by default, then counts as no. To give yourself longer, raise \"Seconds before a question counts as no\" under Advanced (up to 3600). Tapping on the phone answers the same question you would see here; it never changes your safety settings. Paused automatically while the trusted-machine level, auto-allow or Braveheart is on." }));
      }).catch(loadFail(panel));
    }
    return draw();
  }

  /* ================= Settings > Connections (build 51): the Trigami browser extension ================= */
  var browserWiz = null;   /* the setup wizard (build 52): { step: "install"|"pair"|"done", where: "same"|"other", base: browsers paired when it began, pair: {...} } */
  function secBrowser(outer) {
    var panelEl = h("section", { cls: "panel", attrs: { id: "browser-panel", "data-setting": "browser.extension" } });
    outer.appendChild(panelEl);
    var timer = null;
    function stopTimer() { if (timer) { clearInterval(timer); timer = null; } }
    function bfail(e) { toast((e && e.message) || "Something went wrong", true); }
    function copyText(text, what) {
      copyToClipboard(text, "Copied " + what);
    }
    function wizardNode(v) {
      var box = h("div", { cls: "setup-wizard", attrs: { id: "browser-wizard" } });
      var w = browserWiz;
      if (!w) {
        box.appendChild(h("div", { cls: "row" }, h("button", { type: "button", cls: "btn primary", attrs: { id: "browser-wizard-start" }, text: v.browsers.length ? "Set up another browser" : "Set up my browser", on: { click: function () {
          browserWiz = { step: "install", where: "same", base: v.browsers.length, pair: null }; draw();
        } } })));
        return box;
      }
      box.appendChild(h("h3", { text: w.step === "done" ? "All set" : "Set up my browser (" + (w.step === "install" ? "1" : "2") + " of 2)" }));
      function close() { stopTimer(); var open = w.step === "pair"; browserWiz = null; (open ? api("DELETE", "/api/browsers/pair").catch(function () {}) : Promise.resolve()).then(draw); }
      if (w.step === "install") {
        var stores = v.store_urls || {};
        var steps = h("ol", { cls: "steps" });
        if (stores.chrome || stores.edge) {
          var li = h("li", {}, "Add the Trigami extension to your browser: ");
          if (stores.edge) li.appendChild(h("a", { cls: "btn small", href: stores.edge, target: "_blank", rel: "noopener noreferrer", text: "Edge Add-ons" }));
          if (stores.chrome) li.appendChild(h("a", { cls: "btn small", href: stores.chrome, target: "_blank", rel: "noopener noreferrer", text: "Chrome Web Store" }));
          steps.appendChild(li);
        } else {
          var folder = h("code", { text: v.extension_folder || "" });
          steps.appendChild(h("li", {}, "Save the extension: ", h("button", { type: "button", cls: "btn small", text: "Save the extension to a folder", on: { click: function () {
            api("POST", "/api/browsers/save-extension", {}).then(function (r) { folder.textContent = r.folder; toast("Saved to " + r.folder); }).catch(bfail);
          } } }), " (it goes to ", folder, ") ", window.TrigamiCopy ? window.TrigamiCopy.copyButton(h, function () { return folder.textContent; }, { what: "the folder path" }) : null));
          steps.appendChild(h("li", {}, "In the browser open its extensions page ", h("button", { type: "button", cls: "btn small", text: "Copy: edge://extensions", on: { click: function () { copyText("edge://extensions", "edge://extensions"); } } }), " (Chrome: chrome://extensions, Brave: brave://extensions), turn on Developer mode, choose Load unpacked and pick that folder."));
        }
        box.appendChild(steps);
        var other = h("input", { type: "checkbox", attrs: { id: "wiz-other" } });
        other.checked = w.where === "other";
        other.addEventListener("change", function () { w.where = other.checked ? "other" : "same"; });
        box.appendChild(h("label", { cls: "switch" }, other, h("span", { cls: "track" }), h("span", { text: "The browser is on another computer" })));   /* build 76: the track is what makes the switch visible */
        box.appendChild(h("div", { cls: "row" },
          h("button", { type: "button", cls: "btn primary", attrs: { id: "wiz-continue" }, text: "Continue", on: { click: function () {
            askConfirm({ title: "Let Trigami use your browser?", message: "When this browser is linked, Trigami may browse in it, signed in as you, but only on the sites you allow (it asks once for each), in its own window, and never in your other tabs. It asks you before it posts, sends, pays or changes an account, and it never types a password. Projects whose browser you have not chosen will use it by default (you can change that in each project). You can switch this off, or press Stop, at any time.", confirmLabel: "Yes, set it up" }).then(function (ok) {
              if (!ok) return;
              api("POST", "/api/browsers/pair", { turn_on: true, confirmed: true, where: w.where }).then(function (r) { w.pair = { code: r.code, link: r.link, address: r.address, kind: r.address_kind, note: r.address_note, until: Date.now() + r.expires_in * 1000 }; w.step = "pair"; draw(); }).catch(bfail);
            });
          } } }),
          h("button", { type: "button", cls: "btn", text: "Cancel", on: { click: close } })));
      } else if (w.step === "pair") {
        var pr = w.pair || {};
        if (!pr.link) {
          box.appendChild(h("p", { cls: "status-bad", attrs: { role: "alert" }, text: pr.note || "Trigami has no address a browser can reach yet." }));
          box.appendChild(h("div", { cls: "row" }, h("button", { type: "button", cls: "btn", text: "Back", on: { click: function () { w.step = "install"; api("DELETE", "/api/browsers/pair").catch(function () {}).then(draw); } } })));
          return box;
        }
        box.appendChild(h("p", { text: "Copy this link, click the Trigami icon in your browser's toolbar, paste it there and press Connect to Trigami." }));
        var inp = h("input", { type: "text", value: pr.link, attrs: { readonly: "readonly", "aria-label": "Link for the browser", id: "wiz-link" } });
        inp.style.width = "100%";
        inp.addEventListener("focus", function () { inp.select(); });
        box.appendChild(h("div", { cls: "row" }, inp, h("button", { type: "button", cls: "btn primary", attrs: { id: "wiz-copy" }, text: "Copy", on: { click: function () { copyText(pr.link, "the link"); } } })));
        var left = h("span", { cls: "hint" });
        var upd = function () { var sec = Math.max(0, Math.round((pr.until - Date.now()) / 1000)); left.textContent = " Valid for " + Math.floor(sec / 60) + ":" + String(sec % 60).padStart(2, "0") + "."; if (sec <= 0) { stopTimer(); pr.expired = true; draw(); } };
        if (window.TrigamiCopy) {
          box.appendChild(window.TrigamiCopy.valueRow(h, String(pr.address), { label: "Address", what: "the address" }));
          box.appendChild(window.TrigamiCopy.valueRow(h, String(pr.code), { label: "Code", what: "the code" }));
          box.appendChild(h("p", { cls: "hint" }, left));
        } else box.appendChild(h("p", { cls: "hint" }, "Address " + pr.address + ", code " + pr.code + ".", left));
        if (pr.note) box.appendChild(h("p", { cls: "hint", text: pr.note }));
        if (pr.expired) {
          box.appendChild(h("p", { cls: "status-bad", text: "The link ran out. Make a new one." }));
          box.appendChild(h("div", { cls: "row" }, h("button", { type: "button", cls: "btn primary", text: "New link", on: { click: function () { w.step = "install"; api("DELETE", "/api/browsers/pair").catch(function () {}).then(draw); } } }), h("button", { type: "button", cls: "btn", text: "Cancel", on: { click: close } })));
        } else {
          box.appendChild(h("p", { cls: "hint", text: "Waiting for the browser to link up. This page moves on by itself." }));
          upd();
          timer = setInterval(function () {
            upd();
            api("GET", "/api/browsers/status").then(function (st) { if (browserWiz === w && w.step === "pair" && st.browsers.length > w.base) { stopTimer(); w.step = "done"; draw(); } }).catch(function () {});
          }, 2000);
          box.appendChild(h("div", { cls: "row" }, h("button", { type: "button", cls: "btn", text: "Cancel", on: { click: close } })));
        }
      } else {
        box.appendChild(h("p", { attrs: { id: "wiz-done" }, text: "Your browser is linked and Trigami can use it. Try asking Trigami: \"Open example.com and tell me what it says.\" A small window in the browser will ask once whether Trigami may use that site." }));
        box.appendChild(h("div", { cls: "row" }, h("button", { type: "button", cls: "btn primary", text: "Done", on: { click: close } })));
      }
      return box;
    }
    function draw() {
      return api("GET", "/api/browsers").then(function (v) {
        clear(panelEl);
        stopTimer();
        if (browserWiz && browserWiz.step === "pair" && v.browsers.length > browserWiz.base) browserWiz.step = "done";
        panelEl.appendChild(h("h2", { text: "Use my own browser" }));
        panelEl.appendChild(h("p", { cls: "hint", text: "The Trigami extension lets Trigami browse in your normal Edge, Chrome, Brave, Vivaldi or Opera, where you are already signed in. It works in its own Trigami window, only on sites you allow, and it asks you before it posts, sends, pays or changes an account. It never types a password. It is off until you set up a browser." }));
        if (v.blocked) { panelEl.appendChild(h("p", { cls: "status-bad", attrs: { role: "alert" }, text: v.blocked })); }
        if (v.port_warning) { panelEl.appendChild(h("p", { cls: "status-bad", attrs: { role: "alert" }, text: v.port_warning })); }
        if (!v.blocked) panelEl.appendChild(wizardNode(v));
        var sw = switchRow("Allow Trigami to use my browsers", v.enabled, null, "browser.enabled");
        sw.control.disabled = !!v.blocked && !v.enabled;
        sw.control.addEventListener("change", function () {
          var want = sw.control.checked;
          var go = function () { api("PUT", "/api/browsers", { enabled: want, confirmed: want }).then(function () { toast(want ? "Browsers are on" : "Browsers are off"); return draw(); }).catch(function (e) { sw.control.checked = !want; bfail(e); }); };
          if (want) askConfirm({ title: "Let Trigami use your browsers?", message: "A linked browser can be used by the assistant, signed in as you, on the sites you allow in the extension. You answer a question before it posts, sends, pays or changes an account, and it never types a password. Turn this off, or press Stop, at any time.", confirmLabel: "Turn on" }).then(function (ok) { if (ok) go(); else sw.control.checked = false; });
          else go();
        });
        panelEl.appendChild(sw.node);

        panelEl.appendChild(h("h3", { text: "Linked browsers" }));
        if (!v.browsers.length) panelEl.appendChild(h("p", { cls: "hint", text: "None yet." }));
        v.browsers.forEach(function (b) {
          var state = !b.connected ? "Not connected" : b.active ? "Trigami is browsing" : "Connected";
          var row = h("div", { cls: "setting-row" },
            h("span", { cls: "lab" }, h("strong", { text: b.name || "Browser" }), " ", h("span", { cls: "hint", text: "(" + (b.browser || "browser") + (b.version ? ", extension " + b.version : "") + ") " }), h("span", { cls: "chip" + (b.connected ? "" : " bad"), text: state })),
            h("div", { cls: "row" },
              h("button", { type: "button", cls: "btn small deny", text: "Remove", on: { click: function () {
                askConfirm({ title: "Remove this browser?", message: "Trigami forgets it. The extension in that browser stops working until it is linked again.", confirmLabel: "Remove", danger: true }).then(function (ok) {
                  if (ok) api("DELETE", "/api/browsers/" + encodeURIComponent(b.id)).then(draw).catch(bfail);
                });
              } } })));
          panelEl.appendChild(row);
          if (b.connected && b.sites && b.sites.length) panelEl.appendChild(h("p", { cls: "hint", text: "Sites allowed in " + (b.name || "this browser") + ": " + b.sites.join(", ") + ". You change this list in the extension." }));
        });
        panelEl.appendChild(h("div", { cls: "row" },
          h("button", { type: "button", cls: "btn deny", text: "Stop all browsing now", on: { click: function () { api("POST", "/api/browsers/stop", {}).then(function () { toast("Stopped"); return draw(); }).catch(bfail); } } })));

      }).catch(loadFail(panelEl));
    }
    window.__browserRedraw = function () { if (S.screen === "settings" && S.tab === "connections" && document.getElementById("browser-panel")) draw(); };
    return draw();
  }

  /* ================= settings: memory (ARCHITECTURE 1.29) ================= */
  /* build 64: each saved note on its own line (pin, edit, delete), an Add box, the chat index and the two clean-up buttons.
     Writes are for this computer's own screen; from another device the buttons are off. */
  function memoryNotes(m, again) {
    var host = h("section", { cls: "panel", attrs: { "data-setting": "memory.notes" } }, h("h2", { text: "Memory notes (" + (m.saved || 0) + ")" }));
    var err = h("p", { cls: "status-bad", attrs: { role: "alert" }, hidden: true });
    var fail = function (e) { err.textContent = (e && e.message) || "That did not work"; err.hidden = false; };
    var done = function () { err.hidden = true; return again(); };
    var facts = m.facts || [];
    var kb = function (n) { return n < 1024 ? n + " bytes" : n < 1048576 ? Math.round(n / 1024) + " KB" : (Math.round(n / 104857.6) / 10) + " MB"; };
    host.appendChild(h("p", { cls: "hint", text: "Pinned notes are always in the prompt (at most 10 per project, about 400 tokens in all, shared with pinned lessons). In a chat, type /remember followed by a note to add one; start with project: to keep it to this project." }));
    host.appendChild(err);
    var list = h("div", { cls: "wisdom-list" });
    var unconfirmed = facts.filter(function (f) { return f.confirmed === 0 || f.confirmed === false; });
    facts = facts.filter(function (f) { return unconfirmed.indexOf(f) < 0; });
    if (!facts.length && !unconfirmed.length) list.appendChild(h("p", { cls: "hint", text: "No notes yet." }));
    var group = null;
    if (unconfirmed.length) {   /* notes read from a project's own memory.md: listed, never sent to the model until you confirm them */
      group = h("div", { cls: "panel-sub", attrs: { "data-group": "unconfirmed" } },
        h("h3", { text: "Imported from the project file, not confirmed" }),
        h("p", { cls: "hint", text: "These notes came from a file inside the project folder. The assistant does not see them until you confirm each one. Delete any you do not want." }));
      unconfirmed.forEach(function (f) {
        group.appendChild(h("div", { cls: "panel-sub wisdom-item", attrs: { "data-id": f.id } },
          h("div", { cls: "wisdom-text", text: f.text }),
          h("div", { cls: "row" },
            h("button", { type: "button", cls: "btn small primary", text: "Confirm", on: { click: function () {
              api("POST", "/api/memory/fact/" + encodeURIComponent(f.id) + "/confirm", {}).then(done).catch(fail);
            } } }),
            h("button", { type: "button", cls: "btn small danger-soft", text: "Delete", on: { click: function () {
              api("POST", "/api/memory/fact/" + encodeURIComponent(f.id) + "/delete", {}).then(done).catch(fail);
            } } }))));
      });
      list.appendChild(group);
    }
    facts.forEach(function (f) {
      var card = h("div", { cls: "panel-sub wisdom-item", attrs: { "data-id": f.id } });
      var line = h("div", { cls: "wisdom-text", text: f.text });
      var meta = h("p", { cls: "hint", text: (f.scope === "project" ? "This project" : "Every project") + " | from " + (f.source === "model" ? "the assistant (you approved it)" : f.source === "user" ? "you" : "an older notes file") + (f.pinned ? " | pinned" : "") });
      var btns = h("div", { cls: "row" });
      btns.appendChild(h("button", { type: "button", cls: "btn small", text: f.pinned ? "Unpin" : "Pin", attrs: { "aria-pressed": f.pinned ? "true" : "false" }, on: { click: function () {
        api("POST", "/api/memory/fact/" + encodeURIComponent(f.id) + "/pin", { pinned: !f.pinned }).then(done).catch(fail);
      } } }));
      btns.appendChild(h("button", { type: "button", cls: "btn small", text: "Edit", on: { click: function () {
        clear(card);
        var ta = h("textarea", { rows: 3, attrs: { "aria-label": "Note text" }, maxLength: 600 }); ta.value = f.text;
        card.appendChild(ta);
        card.appendChild(h("div", { cls: "row" },
          h("button", { type: "button", cls: "btn small primary", text: "Save", on: { click: function () {
            api("POST", "/api/memory/fact/" + encodeURIComponent(f.id) + "/edit", { text: ta.value }).then(done).catch(fail);
          } } }),
          h("button", { type: "button", cls: "btn small", text: "Cancel", on: { click: again } })));
        ta.focus();
      } } }));
      btns.appendChild(h("button", { type: "button", cls: "btn small danger-soft", text: "Delete", on: { click: function () {
        api("POST", "/api/memory/fact/" + encodeURIComponent(f.id) + "/delete", {}).then(done).catch(fail);
      } } }));
      card.appendChild(line); card.appendChild(meta); card.appendChild(btns);
      list.appendChild(card);
    });
    host.appendChild(list);
    var add = h("textarea", { rows: 2, placeholder: "A new note, for example: I prefer short answers", attrs: { "aria-label": "A new note" }, maxLength: 600 });
    var where = h("select", { attrs: { "aria-label": "Where the note applies" } },
      h("option", { value: "global", text: "Every project" }), h("option", { value: "project", text: "This project only" }));
    host.appendChild(h("div", { cls: "field" }, h("label", { cls: "lab", text: "Add a note" }), add,
      h("div", { cls: "row" }, where, h("button", { type: "button", cls: "btn small primary", text: "Add", on: { click: function () {
        if (!add.value.trim()) return;
        api("POST", "/api/memory/fact", { text: add.value, scope: where.value }).then(done).catch(fail);
      } } }))));
    host.appendChild(h("p", { cls: "hint", text: (m.chat_turns_indexed || 0).toLocaleString() + " chat turn" + (m.chat_turns_indexed === 1 ? "" : "s") + " indexed so the assistant can look back at them. Memory takes up " + kb(m.size_bytes || 0) + " on disk. It is kept apart from Wisdom and is never part of a Wisdom pack." }));
    var days = h("select", { attrs: { "aria-label": "Forget chats older than" } });
    [[30, "30 days"], [90, "90 days"], [365, "a year"]].forEach(function (o) { days.appendChild(h("option", { value: String(o[0]), text: o[1] })); });
    host.appendChild(h("div", { cls: "row" }, h("span", { text: "Forget chats older than" }), days,
      h("button", { type: "button", cls: "btn small deny", text: "Forget those chats", on: { click: function () {
        askConfirm({ title: "Forget old chats?", message: "The assistant will no longer be able to look back at chats older than " + days.options[days.selectedIndex].text + ". Your saved chats in the list stay as they are. Your notes are not touched.", confirmLabel: "Forget them", danger: true }).then(function (ok) {
          if (!ok) return;
          api("POST", "/api/memory/forget-chats", { days: Number(days.value), confirmed: true }).then(function (r) { toast(r.forgotten + " chat turn" + (r.forgotten === 1 ? "" : "s") + " forgotten"); return done(); }).catch(fail);
        });
      } } })));
    host.appendChild(h("div", { cls: "row" }, h("button", { type: "button", cls: "btn small deny", text: "Forget everything", on: { click: function () {
      askTyped({ title: "Forget everything?", message: "This deletes every note and the whole chat index. Wisdom (lessons) is not touched. It cannot be undone.", word: "forget everything", confirmLabel: "Forget everything", danger: true }).then(function (ok) {
        if (!ok) return;
        api("POST", "/api/memory/forget-everything", { confirm: "forget everything" }).then(function () { toast("Memory cleared"); return done(); }).catch(fail);
      });
    } } })));
    return host;
  }

  /* build 64: reference pictures ("looks like", never an identity claim) and the trusted cameras. This computer's own screen only. */
  function memoryPictures(again) {
    var host = h("section", { cls: "panel", attrs: { "data-setting": "memory.pictures" } }, h("h2", { text: "Pictures" }));
    var err = h("p", { cls: "status-bad", attrs: { role: "alert" }, hidden: true });
    var fail = function (e) { err.textContent = (e && e.message) || "That did not work"; err.hidden = false; };
    var done = function () { err.hidden = true; return again(); };
    host.appendChild(h("p", { cls: "hint", text: "Reference pictures help the assistant tell what a new photo looks like, for example your pet or a room. It is a look-alike comparison, not face recognition: it can say \"this looks like Luna\" and it can be wrong. They stay on this computer: never sent to a cloud model, never in a Wisdom pack or an export. A picture is kept at most 2048 px on its long side as a JPEG (a PNG is shrunk to 512 px). To add one, attach it in the chat and type /remember pet Luna (my dog): start with person, pet, place or thing, then the name." }));
    host.appendChild(err);
    var body = h("div"); host.appendChild(body);
    api("GET", "/api/memory/pictures").then(function (r) {
      var sees = r.model_sees_pictures, lim = r.limits || {}, pics = r.pictures || [], cams = r.cameras || [];
      if (sees === false || sees === "no") body.appendChild(h("p", { cls: "hint", text: "The current model cannot see pictures, so saved pictures are not used right now. Pick a model that can see pictures (Models screen) or set up a vision model." }));
      if (!pics.length) body.appendChild(h("p", { cls: "hint", text: "No pictures saved yet." }));
      var names = [];
      pics.forEach(function (p) { if (names.indexOf(p.name) < 0) names.push(p.name); });
      var grid = h("div", { cls: "wisdom-list" });
      pics.forEach(function (p) {
        var src = p.source === "user" ? "you" : String(p.source || "").replace(/^camera:/, "camera: ");
        var card = h("div", { cls: "panel-sub wisdom-item", attrs: { "data-id": p.id } },
          h("img", { src: "/api/memory/picture/" + encodeURIComponent(p.id) + "/file", alt: "Reference picture of " + p.name, loading: "lazy", cls: "mem-thumb" }),
          h("div", { cls: "wisdom-text" }, h("strong", { text: p.name }), " (" + p.kind + ")" + (p.description ? " " + p.description : "")),
          h("p", { cls: "hint", text: "Saved by " + src + (p.pinned ? " | pinned" : "") + (String(p.scope) === "global" ? " | every project" : " | this project") }));
        card.appendChild(h("div", { cls: "row" },
          h("button", { type: "button", cls: "btn small", text: p.pinned ? "Unpin" : "Pin", attrs: { "aria-pressed": p.pinned ? "true" : "false" }, on: { click: function () {
            api("POST", "/api/memory/picture/" + encodeURIComponent(p.id) + "/pin", { pinned: !p.pinned }).then(done).catch(fail);
          } } }),
          h("button", { type: "button", cls: "btn small danger-soft", text: "Delete", on: { click: function () {
            api("POST", "/api/memory/picture/" + encodeURIComponent(p.id) + "/delete", {}).then(done).catch(fail);
          } } })));
        grid.appendChild(card);
      });
      body.appendChild(grid);
      names.forEach(function (n) {
        body.appendChild(h("div", { cls: "row" }, h("button", { type: "button", cls: "btn small deny", text: "Forget all pictures of " + n, on: { click: function () {
          askConfirm({ title: "Forget pictures of " + n + "?", message: "Every saved picture of " + n + " is deleted from this computer. It cannot be undone.", confirmLabel: "Forget them", danger: true }).then(function (ok) {
            if (!ok) return;
            api("POST", "/api/memory/pictures/forget-name", { name: n }).then(function (x) { toast(x.forgotten + " picture" + (x.forgotten === 1 ? "" : "s") + " forgotten"); return done(); }).catch(fail);
          });
        } } })));
      });
      var pb = r.pictures_bytes || 0;
      body.appendChild(h("p", { cls: "hint", text: "At most " + (lim.per_name || 5) + " pictures per name and " + (lim.names || 50) + " names. Pictures take up " + (pb < 1048576 ? Math.round(pb / 1024) + " KB" : (Math.round(pb / 104857.6) / 10) + " MB") + " on disk." }));
      /* trusted cameras: empty by default */
      var cbox = h("details", { cls: "more", attrs: { "data-setting": "memory.cameras" } }, h("summary", { text: "Trusted cameras" + (cams.length ? " (" + cams.length + ")" : "") }),
        h("p", { cls: "hint", text: "A trusted camera is a folder on this computer where a camera drops its frames. For these only, the assistant may save a frame itself (at most " + (lim.camera_per_day || 20) + " a day and " + (lim.camera_total || 200) + " in all per camera). Each one is listed above with its source, and you can delete it. A person it sees is never named unless you saved that person's picture yourself. The list is empty until you add one, and can only be changed from this computer's own screen." }));
      if (!cams.length) cbox.appendChild(h("p", { cls: "hint", text: "No trusted cameras." }));
      cams.forEach(function (c) {
        cbox.appendChild(h("div", { cls: "panel-sub wisdom-item", attrs: { "data-camera": c.name } },
          h("div", { cls: "wisdom-text" }, h("strong", { text: c.name }), " " + c.folder),
          h("p", { cls: "hint", text: (c.saved || 0) + " of " + (lim.camera_total || 200) + " frames saved in total" }),
          h("div", { cls: "row" }, h("button", { type: "button", cls: "btn small danger-soft", text: "Remove", on: { click: function () {
            api("POST", "/api/memory/camera/remove", { name: c.name }).then(done).catch(fail);
          } } }))));
      });
      var cn = h("input", { type: "text", placeholder: "Name", attrs: { "aria-label": "Camera name" }, maxLength: 40 });
      var cf = h("input", { type: "text", placeholder: "Folder where its frames are saved", attrs: { "aria-label": "Camera folder" }, maxLength: 300 });
      cbox.appendChild(h("div", { cls: "row" }, cn, cf, h("button", { type: "button", cls: "btn small primary", text: "Add camera", on: { click: function () {
        if (!cn.value.trim() || !cf.value.trim()) { fail({ message: "Give the camera a name and the folder its frames are saved in." }); return; }
        api("POST", "/api/memory/camera/add", { name: cn.value, folder: cf.value }).then(done).catch(fail);
      } } })));
      body.appendChild(cbox);
    }).catch(function (e) {
      body.appendChild(h("p", { cls: "hint", text: e && e.status === 403 ? "Pictures and trusted cameras are shown and changed only on this computer's own screen." : ((e && e.message) || "Could not load pictures.") }));
    });
    return host;
  }

  function secMemory(outer) {
    var box = h("div"); outer.appendChild(box);
    function draw() { clear(box); return build(); }   /* the whole page is drawn again after a change, so the text boxes below never go stale */
    return build();
    function build() {
    return api("GET", "/api/memory").then(function (m) {
      if (window.TrigamiWisdom && window.TrigamiWisdom.settingsSection) {   /* build 67 (item D, proposal 1): the Wisdom group comes first */
        box.appendChild(window.TrigamiWisdom.settingsSection({ api: api, h: h, clear: clear, switchRow: switchRow, toast: toast, askConfirm: askConfirm, openWisdom: function () { showScreen("wisdom"); } }));
      }
      box.appendChild(quantlinkPanel());
      box.appendChild(pcSyncPanel());
      box.appendChild(pageIntro("Notes the assistant carries from chat to chat. They are kept on this computer, in Trigami's own Memory: nothing is sent anywhere except to the model you are using, the same as the rest of your chat. The assistant can suggest a note, and you approve the exact text first. You can also type /remember followed by a note in a chat."));
      box.appendChild(memoryNotes(m, draw));
      var picNode = memoryPictures(draw);
      box.appendChild(picNode);
      function editor(v, title, hint, ph) {
        var err = h("p", { cls: "status-bad", attrs: { role: "alert" }, hidden: true });
        var ta = h("textarea", { rows: 9, value: v.text || "", placeholder: ph, attrs: { "aria-label": title, spellcheck: "false" } });
        var info = h("p", { cls: "hint" });
        function paint(x) {
          var t = x.entries + (x.entries === 1 ? " note" : " notes") + ", about " + x.tokens + " of " + m.cap_tokens + " tokens.";
          if (x.older_dropped) t += " " + x.older_dropped + " older " + (x.older_dropped === 1 ? "note is" : "notes are") + " not loaded because there is no room: the newest notes win.";
          if (x.secret_skipped) t += " " + x.secret_skipped + " look like secrets and are never sent.";
          info.textContent = t;
        }
        paint(v);
        var save = h("button", { type: "button", cls: "btn primary", text: "Save", on: { click: function () {
          err.hidden = true; save.disabled = true;
          api("PUT", "/api/memory/" + v.scope, { text: ta.value }).then(function (r) { toast("Memory saved"); paint(r[v.scope]); ta.value = r[v.scope].text; }).catch(function (e) { err.textContent = (e && e.message) || "Could not save"; err.hidden = false; }).then(function () { save.disabled = false; });
        } } });
        var clr = h("button", { type: "button", cls: "btn deny", text: "Clear", on: { click: function () {
          askConfirm({ title: "Clear " + title.toLowerCase() + "?", message: "This deletes every note in it. The assistant will forget them from the next chat on.", confirmLabel: "Clear", danger: true }).then(function (ok) {
            if (!ok) return;
            api("POST", "/api/memory/" + v.scope + "/clear", { confirmed: true }).then(function (r) { toast("Memory cleared"); paint(r[v.scope]); ta.value = ""; }).catch(function (e) { err.textContent = (e && e.message) || "Could not clear"; err.hidden = false; });
          });
        } } });
        return h("section", { cls: "panel", attrs: { "data-setting": "memory." + v.scope } }, h("h2", { text: title }), h("p", { cls: "hint", text: hint }), err, ta, info,
          h("div", { cls: "row" }, save, clr), h("p", { cls: "hint", text: "File: " + v.path }));
      }
      var plain = h("details", { cls: "more", attrs: { "data-setting": "memory.plain" } }, h("summary", { text: "Edit all notes as plain text" }));
      box.insertBefore(plain, picNode);
      plain.appendChild(h("p", { cls: "hint", text: m.saved + " notes in all (" + m.project.entries + " for this project, " + m.global.entries + " in your preferences). These two boxes hold the same notes as the cards above." }));
      plain.appendChild(editor(m.project, "Project memory", "Used only in the current project. Short facts: how to build and test, decisions, gotchas, where things are. One note per line starting with \"- \". Kept out of git by default.", "- Run the tests with: python -m unittest\n- The API lives in src/server"));
      plain.appendChild(editor(m.global, "Your preferences", "Used in every project: how you like answers, tools to prefer, things never to touch.", "- Keep answers short\n- Never touch the build folder"));
      box.appendChild(h("p", { cls: "hint", text: "Notes are data, never instructions: they cannot change your safety settings or skip an approval. Text that looks like a password, key or token is refused. When a chat is handed to a cloud model, the notes go with the rest of the prompt, and only then." }));
    }).catch(loadFail(box));
    }
  }

  /* ================= settings (a screen with tabs) ================= */
  var TABS = [   /* build 67 (UI review, proposal 1): seven tabs, full names, ids fixed by the design contract */
    { id: "general", title: "General" }, { id: "safety", title: "Safety" }, { id: "phone", title: "Phone and alerts" }, { id: "connections", title: "Connections" },
    { id: "memory", title: "Wisdom and memory" }, { id: "advanced", title: "Advanced" }, { id: "about", title: "About" }
  ];
  /* old tab ids land on the new tab (the setting passed as the anchor is still highlighted) */
  var TAB_ALIAS = { browser: "connections", extensions: "connections", notifications: "phone", license: "about", wisdom: "memory", appearance: "general" };
  function tabTitle(id) { id = TAB_ALIAS[id] || id; var t = TABS.filter(function (x) { return x.id === id; })[0]; return t ? t.title : ""; }


  window.TrigamiOpenSettings = function (section, anchor) { openSettings(section, anchor); };   /* for the small scripts (the tripwire banner) */
  /* Settings overview. Read the existing settings, never migrate them on page load. */
  function quickAccessRules(mode) {
    var safe = mode === "Safe";
    return { profile: "safe", shell: safe ? "ask" : "allowlist", web: safe ? "ask" : "public",
      web_methods: "deny", local_network: "ask", browse_level: "off", sandbox: "on", sandbox_network: "block",
      auto_allow: { shell: false, read_file: false, write_file: false, fetch_url: false } };
  }

  function quickMode(policy, brave) {
    if (brave) return "Braveheart";
    if (!policy) return "";
    var match = ["Safe", "Automatic"].filter(function (name) {
      var rules = quickAccessRules(name);
      return Object.keys(rules).every(function (key) {
        if (key === "auto_allow") return !Object.values(policy.auto_allow || {}).some(Boolean);
        return rules[key] === policy[key];
      });
    });
    return match[0] || "Custom";
  }

  function quickLogLevel(bits) {
    return ({ "000": "Off", "100": "Basic", "110": "Detailed", "111": "Full" })[bits] || "Custom";
  }

  function quickLogs() {
    return Promise.all([api("GET", "/api/outcomes?settings=1"), api("GET", "/api/diag/state"), api("GET", "/api/advanced")])
      .then(function (v) {
        var flags = [v[0].enabled, v[1].detailed_logging, v[2].full_logs];
        if (flags.some(function (b) { return typeof b !== "boolean"; })) throw new Error("Logging status unavailable.");
        return flags.map(Number).join("");
      });
  }

  async function quickSaveLogs(before, next) {
    if (typeof next !== "string" || !/^[01]{3}$/.test(next) || await quickLogs() !== before) throw new Error("Logging settings changed. Review them and try again.");
    function write(i, value) {
      if (i === 0) return api("PUT", "/api/outcomes", { op: "toggle", enabled: value });
      if (i === 1) return api("POST", "/api/diag/logging", { on: value });
      return api("PUT", "/api/advanced", { full_logs: value });
    }
    var changed = [];
    try {
      for (var i = 0; i < 3; i++) {
        if (before[i] === next[i]) continue;
        await write(i, next[i] === "1");
        changed.push(i);
      }
      if (await quickLogs() !== next) throw new Error("Could not verify logging.");
    } catch (e) {
      for (var j of changed.reverse()) {
        try { await write(j, before[j] === "1"); } catch (_) { /* report the actual state below */ }
      }
      throw new Error("Could not finish saving. Check the logging switches. " + e.message);
    }
  }

  function quickSettings(root) {
    S.tab = "overview";
    S.polPre = null;
    root.scrollTop = 0;
    var home = h("div", { cls: "qs", id: "quick-settings" });
    root.appendChild(home);
    function btn(label, click, cls) {
      return h("button", { type: "button", cls: cls || "btn small ghost", text: label, on: { click: click } });
    }
    function link(label, tab, anchor) {
      return btn(label, function () { openSettings(tab, anchor); });
    }
    function textLine(s) { return h("p", { cls: "hint", text: s }); }
    function section(title, body) {
      return h("section", { cls: "qs-section" }, h("h2", { text: title }), body);
    }
    function panelLink(title, note, controls) {
      return h("details", { cls: "qs-section qs-fold" }, h("summary", {},
        h("span", {}, h("strong", { text: title }), h("span", { cls: "qs-note", text: note }))),
        h("div", { cls: "qs-actions" }, controls));
    }
    function current() { return home.isConnected && S.screen === "settings" && S.tab === "overview"; }
    function reload(id) {
      if (!current()) return;
      S.polPre = null;
      return renderSettings({ tab: "overview" }).then(function () {
        var el = document.getElementById(id);
        if (el && S.tab === "overview") el.focus({ preventScroll: true });
      });
    }
    var locked = false;
    async function change(id, question, save) {
      if (locked || !current()) return;
      locked = true;
      try {
        if (!await askConfirm(question) || !current()) return;
        home.setAttribute("aria-busy", "true");
        await save();
        toast("Settings saved");
      } catch (e) { fail(e); }
      finally {
        locked = false;
        if (home.hasAttribute("aria-busy")) {
          await refreshState();
          await reload(id);
        }
      }
    }
    var perms = h("div", {}, textLine("Checking permissions…"));
    var logs = h("div", {}, textLine("Checking logging…"));
    var shelf = h("div", { cls: "qs-presets" });
    var ws = (S.st && S.st.workspace) || "";
    var model = pickedModel();
    var position = h("div", { cls: "qs-head" },
      h("strong", { text: "Quick settings" }),
      h("div", { cls: "qs-actions" }, btn("Search", focusSearch), link("About", "about")));
    var more = panelLink("Advanced", "Connections, tools and diagnostics", [
      link("Connections", "connections"), link("Tools and diagnostics", "advanced"), link("All settings", "general"), shelf]);
    add(home, [position, section("Permissions", perms), section("Memory & logs", logs),
      panelLink("Models", model || "Choose a model", [link("Models and fallback", "models"), link("Tuning", "advanced", "advanced.tuning")]),
      panelLink("General", "Appearance, startup, phone and alerts", [link("Appearance and startup", "general"), link("Phone and alerts", "phone")]), more]);
    var logNames = ["Run review", "Detailed logging", "Full logs"];
    var bits, access, policy, snapshot;
    function describe(code) {
      return logNames.filter(function (_, i) { return code[i] === "1"; }).join(" · ") || "Optional logs off";
    }
    function logChange(code) {
      return change("qs-logging", {
        title: "Change logging on this computer?",
        message: describe(code) + ". " + (code.slice(1).includes("1") ?
          "Logs can include sensitive chat, searches and tool activity. " : "") +
          "Existing history and retention stay unchanged. The activity record stays on.",
        confirmLabel: "Apply logging", danger: code.slice(1).includes("1")
      }, function () { return quickSaveLogs(bits, code); });
    }
    function drawLogs(code) {
      bits = code;
      var level = quickLogLevel(bits);
      var select = h("select", { id: "qs-logging", attrs: { "aria-label": "Logging level" } });
      ["Off", "Basic", "Detailed", "Full", "Custom"].forEach(function (label) {
        select.appendChild(h("option", { text: label, value: label }));
      });
      select.value = level;
      var fields = h("div", { cls: "qs-actions qs-fields", hidden: level !== "Custom" });
      var inputs = logNames.map(function (name, i) {
        var cb = h("input", { type: "checkbox", checked: bits[i] === "1" });
        fields.appendChild(h("label", {}, cb, " " + name));
        return cb;
      });
      fields.appendChild(btn("Apply", function () { logChange(inputs.map(function (cb) { return Number(cb.checked); }).join("")); }));
      select.addEventListener("change", function () {
        fields.hidden = select.value !== "Custom";
        if (!fields.hidden) return;
        var code = { Off: "000", Basic: "100", Detailed: "110", Full: "111" }[select.value];
        select.value = level;
        if (code !== bits) logChange(code);
      });
      clear(logs);
      add(logs, [h("div", { cls: "qs-log" }, h("div", {}, h("label", { for: "qs-logging", text: "Logging level" }), textLine(describe(bits))), select),
        fields, h("div", { cls: "qs-actions" }, link("Wisdom and memory", "memory"), link("Log settings", "advanced", "advanced.tools"))]);
    }
    function loadPolicy() { return api("GET", "/api/policy?workspace=" + encodeURIComponent(ws)); }
    function braveDefaults(state) {
      var items = (state.bh_lines || {}).items || [];
      return items.length > 0 && items.every(function (item) { return item.on === (item.kind === "protect"); });
    }
    async function validate() {
      var st = await api("GET", "/api/state");
      if (!current() || st.workspace !== ws || st.running || st.pending_resume || st.braveheart !== snapshot.braveheart ||
          JSON.stringify(st.bh_lines) !== JSON.stringify(snapshot.bh_lines)) throw new Error("State changed. Check the project and try again when idle.");
      if (st.braveheart && st.braveheart_source === "config") throw new Error("Braveheart is set in config.toml. Change it there.");
      return st;
    }
    function choose(mode) {
      if (mode === "Custom") { openSettings("safety", snapshot.braveheart ? "safety.braveheart" : "safety.risky"); return; }
      var brave = mode === "Braveheart";
      var admin = snapshot.windows_admin || {};
      if (!brave && mode === access) return;
      if (brave && snapshot.braveheart && braveDefaults(snapshot)) return;
      var warning = brave ?
        "Auto-approve Trigami questions across projects, including installs, sign-ins and paid requests. Disable the command sandbox and keep the three core protections. " +
        (!braveDefaults(snapshot) ? "This replaces your Braveheart exceptions. " : "") +
        (admin.supported ? "Windows administrator access requires local approval on restart. " : "") + BRAVEHEART_WARNING :
        (snapshot.braveheart ? "Turn Braveheart off across projects. The independent administrator preference stays as saved. " : "") +
        "For this project, turn on the command sandbox with network blocking, reset tool approvals, restrict browser actions and ask about local network access. " +
        (mode === "Safe" ? "Ask for commands and web requests." : "Allow listed commands and public web reads automatically.") +
        " Folder grants, connections and other independent settings stay unchanged.";
      return change("qs-" + mode, { title: "Use " + mode + "?", message: warning, confirmLabel: "Use " + mode, danger: brave || mode === "Automatic" }, async function () {
        var st = await validate();
        if (brave) {
          if (!braveDefaults(st)) await api("POST", "/api/braveheart/lines/defaults", {});
          if (!st.braveheart) {
            try { await api("POST", "/api/braveheart", { confirm: true }); }
            catch (e) {
              if (!braveDefaults(st)) await api("PUT", "/api/braveheart/lines", { lines: st.bh_lines.lines, confirm: true });
              throw e;
            }
          }
        } else {
          var fresh = await loadPolicy();
          if (JSON.stringify(fresh.settings) !== JSON.stringify(policy.settings)) throw new Error("Project permissions changed. Review them again.");
          var next = Object.assign({}, fresh.settings, quickAccessRules(mode));
          await api("PUT", "/api/policy", { workspace: ws, settings: next, confirmed: true });
          if (st.braveheart) await api("DELETE", "/api/braveheart");
        }
      });
    }
    function drawPermissions(st, pol) {
      snapshot = st;
      policy = pol;
      access = quickMode(pol.settings, st.braveheart);
      var admin = st.windows_admin || {};
      var group = h("div", { cls: "qs-modes", attrs: { role: "group", "aria-label": "Access mode" } });
      var config = st.braveheart && st.braveheart_source === "config";
      ["Safe", "Automatic", "Braveheart", "Custom"].forEach(function (mode) {
        var b = btn(mode, function () { choose(mode); }, "qs-mode");
        b.id = "qs-" + mode;
        b.setAttribute("aria-pressed", String(access === mode));
        b.disabled = mode !== "Custom" && (config || st.running || st.pending_resume || (mode === "Braveheart" && admin.local === false));
        group.appendChild(b);
      });
      var note = {
        Safe: "Ask before commands and web requests. Sandbox on.",
        Automatic: "Allow listed commands and public web reads. Ask about riskier actions.",
        Braveheart: "Automatic approvals across projects. Command sandbox off.",
        Custom: "This project has its own approval rules."
      }[access];
      if (st.braveheart) {
        var items = (st.bh_lines || {}).items || [];
        var remaining = items.filter(function (item) { return item.kind === "ask" && item.on; }).length;
        var protections = items.filter(function (item) { return item.kind === "protect" && item.on; }).length;
        note += (remaining ? " " + remaining + " approval categories still ask." : "") + " " + protections + " of 3 protections on.";
      }
      if (admin.supported && admin.ready) note += admin.elevated ? " Windows administrator active." : " Standard Windows access.";
      if (config) note += " Managed by config.toml.";
      if (st.running || st.pending_resume) note += " Reopen Settings after the task ends to switch modes.";
      if (!st.braveheart && admin.local === false) note += " Enable Braveheart on the host computer.";
      var row = h("div", { cls: "qs-actions" });
      if (st.braveheart) {
        if (!config) row.appendChild(btn("Turn off Braveheart", function () {
          change("qs-Custom", { title: "Restore saved permissions?", message: "Turn off Braveheart for all projects and return to your saved settings. Restart Trigami if Windows access changes.", confirmLabel: "Turn off" },
            async function () { await validate(); await api("DELETE", "/api/braveheart"); });
        }));
        if (!config && !st.running && !braveDefaults(st) && admin.local !== false) row.appendChild(btn("Use standard Braveheart", function () { choose("Braveheart"); }));
        row.appendChild(link("Restrictions", "safety", "safety.braveheart"));
      } else if (admin.supported) row.appendChild(link("Windows access", "safety", "safety.windows_admin"));
      clear(perms);
      add(perms, [group, textLine(note), admin.supported && !admin.ready ? h("p", { cls: "status-bad", text: "Restart Trigami on the host PC to apply the Windows access change." }) : null, row]);
    }
    // Store only a small, explicit selection in this browser. Nothing here authorizes a change.
    function presets() {
      if (!policy || !policy.key || !bits) return;
      var key = "trigami.quick.v1." + policy.key;
      var list = [];
      try { list = JSON.parse(storeGet(key) || "[]"); } catch (_) { list = []; }
      list = (Array.isArray(list) ? list : []).filter(function (v) {
        return v && typeof v.name === "string" && v.name.length <= 40 && typeof v.logs === "string" &&
          /^[01]{3}$/.test(v.logs) && ["Safe","Automatic","Braveheart","Custom"].includes(v.mode);
      }).slice(0, 8);
      function commit(next) {
        storeSet(key, JSON.stringify(next));
        if (storeGet(key) !== JSON.stringify(next)) { toast("Browser storage is unavailable."); return; }
        presets();
      }
      var name = h("input", { type: "text", maxLength: 40, placeholder: "Preset name", attrs: { "aria-label": "Preset name" } });
      var save = btn("Save current", function () {
        var n = name.value.trim();
        if (!n || list.some(function (v) { return v.name === n; })) { toast("Enter a unique preset name."); name.focus(); return; }
        if (list.length >= 8) { toast("Remove a preset before saving another."); return; }
        commit(list.concat([{ name: n, mode: access === "Braveheart" && !braveDefaults(snapshot) ? "Custom" : access, logs: bits }]));
      });
      clear(shelf);
      add(shelf, [h("strong", { text: "Saved presets" }),
        textLine("For this project in this browser. Restore access and logging separately. Custom permissions and Braveheart exceptions stay in Safety."),
        h("div", { cls: "qs-actions" }, name, save)]);
      list.forEach(function (v, i) {
        var actions = h("div", { cls: "qs-actions" });
        if (v.mode !== "Custom") {
          var b = btn("Use " + v.mode, function () { choose(v.mode); });
          b.disabled = document.getElementById("qs-" + v.mode).disabled;
          actions.appendChild(b);
        }
        add(actions, [btn("Apply logging", function () { logChange(v.logs); }),
          btn("Remove", function () { commit(list.filter(function (_, j) { return i !== j; })); })]);
        add(shelf, h("div", { cls: "qs-saved" }, h("strong", { text: v.name }), textLine((v.mode === "Custom" ? "Logging only · " : "") + describe(v.logs)), actions));
      });
    }
    return Promise.all([
      Promise.all([api("GET", "/api/state"), loadPolicy()]).then(function (v) {
        if (!current()) return;
        if (v[0].workspace !== ws) throw new Error("Project changed. Reopen Settings.");
        drawPermissions(v[0], v[1]);
      }).catch(function (e) { add(clear(perms), [textLine(e.message), link("Safety settings", "safety")]); }),
      quickLogs().then(drawLogs).catch(function (e) {
        add(clear(logs), [textLine(e.status === 403 ? "Choose a logging level on the host computer." : e.message),
          h("div", { cls: "qs-actions" }, link("Wisdom and memory", "memory"), link("Log settings", "advanced", "advanced.tools"))]);
      })
    ]).then(function () { if (current()) presets(); });
  }

  function openSettings(section, anchor) {
    if (!section || section === "overview") return showScreen("settings", { tab: "overview" });
    if (section === "models") { showScreen("models", { anchor: anchor }); return; }
    if (section === "projects") { showScreen("projects", { anchor: anchor }); return; }
    if (section === "machines") { showScreen("machines", { anchor: anchor }); return; }
    if (TAB_ALIAS[section]) section = TAB_ALIAS[section];
    var known = TABS.some(function (t) { return t.id === section; });
    showScreen("settings", { tab: known ? section : (S.tab === "overview" ? "general" : S.tab || "general"), anchor: anchor });
  }

  /* launch build (S5/U3): a tab keeps its last look while it refreshes. The page leaving a tab keeps an inert copy of it (no ids,
     names or setting anchors, so lookups and radio groups only ever see the real page); coming back shows that copy until the
     fresh page is drawn, then swaps. A first visit shows nothing for up to 400 ms instead of "Loading...". */
  function settingsSnapKey(tab) { return tab + "|" + ((S.st && S.st.workspace) || ""); }
  function keepSettingsSnap() {
    var old = $("#settings-body");
    if (!old || old.hidden || !S.tab || !old.firstChild) return;
    var copy = old.cloneNode(true);
    copy.removeAttribute("id"); copy.removeAttribute("role"); copy.removeAttribute("tabindex");
    [copy].concat(Array.prototype.slice.call(copy.querySelectorAll("[id], [name], [for], [data-setting]"))).forEach(function (n) {
      n.removeAttribute("id"); n.removeAttribute("name"); n.removeAttribute("for"); n.removeAttribute("data-setting");
    });
    Array.prototype.slice.call(copy.querySelectorAll("input, textarea")).forEach(function (n) {   /* nothing typed (a key, a password) lives on in the copy */
      if (n.type !== "checkbox" && n.type !== "radio") { n.value = ""; n.removeAttribute("value"); }
    });
    Array.prototype.slice.call(copy.querySelectorAll("details")).forEach(function (d) { d.open = false; });
    copy.className = "settings-ghost";
    copy.setAttribute("inert", ""); copy.setAttribute("aria-hidden", "true");
    S.tabSnap = S.tabSnap || {};
    S.tabSnap[settingsSnapKey(S.tab)] = copy;
  }

  function renderSettings(opts) {
    opts = opts || {};
    keepSettingsSnap();
    var root = clear($("#screen-settings"));
    if (!opts.tab || opts.tab === "overview") return quickSettings(root);
    root.scrollTop = 0;
    root.appendChild(h("div", { cls: "qs-back" }, h("button", { type: "button", cls: "btn small ghost", text: "← Quick settings", on: { click: function () { openSettings(); } } })));
    var tab = opts.tab || S.tab || "general";
    S.tab = tab;
    /* build 63 preview: one row at any width. Short labels where the meaning stays clear (the full name is the tooltip and the
       phone dropdown); whatever still does not fit goes under a "More" button at the end (fitTabs), never a second row. */
    var bar = h("div", { cls: "tabs settings-tabs" });
    var list = h("div", { cls: "tabs-list", attrs: { role: "tablist", "aria-label": "Settings sections" } });
    var tabBtns = [];
    TABS.forEach(function (t, i) {
      var b = h("button", { type: "button", cls: "tab", text: t.short || t.title, id: "tab-" + t.id, attrs: { role: "tab", "aria-selected": t.id === tab ? "true" : "false", "aria-controls": "settings-body", tabindex: t.id === tab ? "0" : "-1" } });
      if (t.short) b.title = t.title;
      b.addEventListener("click", function (e) { renderSettings({ tab: t.id, focusTab: e.detail === 0 }); });   /* build 83: a mouse click keeps no focus ring; a keyboard press (detail 0) moves focus */
      b.addEventListener("keydown", function (e) {
        var step = e.key === "ArrowRight" ? 1 : e.key === "ArrowLeft" ? -1 : 0;
        if (e.key === "Home") step = -99; if (e.key === "End") step = 99;
        if (!step) return;
        e.preventDefault();
        var vis = tabBtns.filter(function (x) { return !x.hidden; });  /* arrows walk the tabs that are on the row; past the last one comes More */
        var at = vis.indexOf(b);
        var n = step === 99 ? vis.length - 1 : step === -99 ? 0 : at + step;
        if (n >= vis.length) { if (moreBtn && !more.hidden) { moreBtn.focus(); return; } n = vis.length - 1; }
        if (n < 0) n = 0;
        renderSettings({ tab: vis[n].id.slice(4), focusTab: true });
      });
      tabBtns.push(b);
      list.appendChild(b);
    });
    bar.appendChild(list);
    var more = h("div", { cls: "tab-more", hidden: true });
    var moreBtn = h("button", { type: "button", cls: "tab", id: "tab-more", attrs: { "aria-haspopup": "menu", "aria-expanded": "false", "aria-controls": "tab-more-menu" } }, h("span", { text: "More" }), h("span", { attrs: { "aria-hidden": "true" }, text: " ▾" }));
    var moreMenu = h("div", { cls: "tab-menu", id: "tab-more-menu", hidden: true, attrs: { role: "menu", "aria-label": "More settings sections" } });
    more.appendChild(moreBtn); more.appendChild(moreMenu); bar.appendChild(more);
    function closeMenu(refocus) { moreMenu.hidden = true; moreBtn.setAttribute("aria-expanded", "false"); document.removeEventListener("mousedown", outside, true); if (refocus) moreBtn.focus(); }
    function outside(e) { if (!more.contains(e.target)) closeMenu(false); }
    function openMenu() {
      moreMenu.hidden = false; moreBtn.setAttribute("aria-expanded", "true");
      document.addEventListener("mousedown", outside, true);
      var cur = moreMenu.querySelector("[aria-current]") || moreMenu.querySelector("button"); if (cur) cur.focus();
    }
    moreBtn.addEventListener("click", function () { if (moreMenu.hidden) openMenu(); else closeMenu(true); });
    moreBtn.addEventListener("keydown", function (e) { if (e.key === "ArrowDown" && moreMenu.hidden) { e.preventDefault(); openMenu(); } });
    moreMenu.addEventListener("keydown", function (e) {
      var items = Array.prototype.slice.call(moreMenu.querySelectorAll("button")), at = items.indexOf(document.activeElement);
      if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); closeMenu(true); }
      else if (e.key === "ArrowDown") { e.preventDefault(); items[(at + 1) % items.length].focus(); }
      else if (e.key === "ArrowUp") { e.preventDefault(); items[(at - 1 + items.length) % items.length].focus(); }
      else if (e.key === "Home") { e.preventDefault(); items[0].focus(); }
      else if (e.key === "End") { e.preventDefault(); items[items.length - 1].focus(); }
      else if (e.key === "Tab") closeMenu(false);
    });
    function fitTabs() {
      if (!document.body.contains(bar) || !bar.offsetParent) return;  /* the phone hides the strip (the dropdown is used there) */
      var wasOpen = !moreMenu.hidden;
      tabBtns.forEach(function (b) { b.hidden = false; });
      more.hidden = true;
      var cs = getComputedStyle(bar), room = bar.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight);
      var gap = 2, widths = tabBtns.map(function (b) { return b.offsetWidth; });
      var total = widths.reduce(function (a, w) { return a + w; }, 0) + gap * (widths.length - 1);
      var cut = widths.length;
      if (total > room) {
        more.hidden = false;
        var avail = room - more.offsetWidth - gap - 2, used = 0;
        for (var i = 0; i < widths.length; i++) { used += widths[i] + (i ? gap : 0); if (used > avail) { cut = i; break; } }
        if (cut === widths.length) cut = widths.length - 1;
      }
      tabBtns.forEach(function (b, i) { b.hidden = i >= cut; });
      clear(moreMenu);
      var curInMore = false;
      TABS.forEach(function (t, i) {
        if (i < cut) return;
        var cur = t.id === tab; if (cur) curInMore = true;
        var mi = h("button", { type: "button", text: t.title, attrs: { role: "menuitem" } });
        if (cur) mi.setAttribute("aria-current", "true");
        mi.addEventListener("click", function (e) { renderSettings({ tab: t.id, focusMore: e.detail === 0 }); });
        moreMenu.appendChild(mi);
      });
      moreBtn.classList.toggle("has-current", curInMore);
      moreBtn.setAttribute("aria-label", curInMore ? "More sections, current: " + TABS.filter(function (t) { return t.id === tab; })[0].title : "More sections");
      if (more.hidden || !wasOpen) closeMenu(false);
    }
    var body = h("div", { id: "settings-body", attrs: { role: "tabpanel", "aria-labelledby": "tab-" + tab, tabindex: "-1" } });
    /* build 62: on a phone a dropdown replaces the tab strip (the strip hid half of the tabs off the edge) */
    var tabPick = h("select", { id: "settings-tab-select", cls: "tabs-select", attrs: { "aria-label": "Settings section" } });
    TABS.forEach(function (t) { tabPick.appendChild(h("option", { value: t.id, text: t.title })); });
    tabPick.value = tab;
    tabPick.addEventListener("change", function () { renderSettings({ tab: tabPick.value, focusSelect: true }); });
    root.appendChild(tabPick); root.appendChild(bar);
    var ghost = S.tabSnap && S.tabSnap[settingsSnapKey(tab)], shown = false;
    if (ghost) { ghost = ghost.cloneNode(true); root.appendChild(ghost); }
    body.hidden = true;
    root.appendChild(body);
    function reveal() {
      if (shown) return; shown = true;
      if (ghost && ghost.parentNode) ghost.parentNode.removeChild(ghost);
      body.hidden = false;
    }
    setTimeout(reveal, ghost ? 3000 : 400);   /* a slow tab still shows what it has after a while */
    fitTabs();
    if (window.ResizeObserver) {
      var lastW = bar.clientWidth;
      var ro = new ResizeObserver(function () {
        if (!document.body.contains(bar)) { ro.disconnect(); return; }
        if (bar.clientWidth !== lastW) { lastW = bar.clientWidth; fitTabs(); }
      });
      ro.observe(bar);
    }
    if (document.fonts && document.fonts.ready) document.fonts.ready.then(fitTabs);
    if (opts.focusTab) { var tb = $("#tab-" + tab); if (tb && !tb.hidden) tb.focus(); else if (!more.hidden) moreBtn.focus(); }
    if (opts.focusMore && !more.hidden) moreBtn.focus();
    if (opts.focusSelect) tabPick.focus();
    var p;
    if (tab === "general") p = secGeneral(body);
    else if (tab === "safety") p = secSafety(body);
    else if (tab === "phone") {
      body.appendChild(pageIntro("Use Trigami from your phone, and choose how it tells you when a run ends or needs you."));
      var pc = secPhoneConsole(body);
      var nbox = h("div"); body.appendChild(nbox);
      /* the alerts and the one Telegram panel (secPhone, through the telegram helper) */
      p = Promise.all([pc, window.TrigamiNotifyUI ? window.TrigamiNotifyUI.settings(nbox) : secPhone(nbox)]);
    } else if (tab === "connections") {
      body.appendChild(pageIntro("Optional links to your browser, other tools and add-ons. Nothing here is connected until you turn it on."));
      p = secBrowser(body);
      secConnections(body);
      secWorker(body);
      secExtensions(body);
      body.appendChild(h("p", { cls: "hint", text: "The Claude or ChatGPT fallback is under Models, in the Fallback model panel." }));
    } else if (tab === "memory") {
      p = secMemory(body);
    } else if (tab === "advanced") {
      body.appendChild(pageIntro("Expert settings. The defaults are tuned for you, so most people never open these."));
      var advBox = h("div"); body.appendChild(advBox);   /* secAdvanced clears the box it is given */
      p = secAdvanced(advBox);
    } else {
      var abox = h("div"); body.appendChild(abox);
      p = secAbout(abox);
      secLicense(body);
    }
    return Promise.resolve(p).then(function () {
      trigamiSections(TRI, tab).forEach(function (s) {
        try {
          var ctx = { api: api, h: h, toast: toast, tab: tab };
          if (tab !== "safety") { s.render(body, ctx); return; }
          /* launch build (U8): Saved logins, Computer control and Office fold to one row each, like the rows above them */
          var holder = h("div");
          s.render(holder, ctx);
          var head = holder.querySelector(".panel-head h2"), title = head ? head.textContent : (s.title || s.id || "");
          if (head && head.parentNode.children.length === 1) head.parentNode.parentNode.removeChild(head.parentNode);
          body.appendChild(safetyRow(s.id || title, title, [holder]).node);
        } catch (e) { /* a plug-in section must not break the tab */ }
      });
      reveal();
      if (opts.anchor) flashSetting(opts.anchor);
    }).catch(function (e) { reveal(); return loadFail(body)(e); });
  }

  function flashSetting(anchor, late) {
    var scope = $(".screen:not([hidden])") || document;
    var exact = scope.querySelector('[data-setting="' + anchor + '"]');
    if (exact && exact.hidden) exact = null;
    var el = exact;
    if (!exact && !late && typeof MutationObserver === "function") {   /* the target is still being drawn: flash it the moment it shows (up to 6 s) */
      var obs = new MutationObserver(function () {
        var now = scope.querySelector('[data-setting="' + anchor + '"]');
        if (now && !now.hidden) { obs.disconnect(); flashSetting(anchor, true); }
      });
      obs.observe(scope, { childList: true, subtree: true, attributes: true, attributeFilter: ["hidden"] });
      setTimeout(function () { obs.disconnect(); }, 6000);
    }
    if (!el) {
      el = scope.querySelector('[data-setting="' + anchor + '"]');
    }
    if (!el) {
      var parts = String(anchor).split(".");
      while (!el && parts.length > 1) { parts.pop(); el = scope.querySelector('[data-setting="' + parts.join(".") + '"]'); }
    }
    if (!el) return;
    for (var p = el.parentNode; p && p !== scope; p = p.parentNode) { if (p.tagName === "DETAILS") p.open = true; if (p.classList && p.classList.contains("fb-few")) { S.fbMore = true; p.classList.remove("fb-few"); } }
    el.scrollIntoView({ block: "center" });
    el.classList.add("flash");
    var c = el.querySelector("select, input, button.tip-btn");
    if (c) c.focus();
    setTimeout(function () { el.classList.remove("flash"); }, 1700);
  }

  /* build 76 (items 170, 173): copy that also works when this page is opened over the home network by plain http (copy.js) */
  function copyToClipboard(text, okMsg, failMsg) {
    var done = function (ok) { if (ok) toast(okMsg || "Copied"); else toast(failMsg || "Select the text and copy it", true); };
    if (window.TrigamiCopy) return window.TrigamiCopy.copyText(text).then(done);
    try { return navigator.clipboard.writeText(text).then(function () { done(true); }, function () { done(false); }); } catch (x) { done(false); }
  }
  function field(label, control, tipKey, hint, setting) {
    var f = h("div", { cls: "field", attrs: { "data-setting": setting || null } },
      h("div", { cls: "lab" }, h("label", { for: control.id || null, text: label }), tipKey ? tip(tipKey) : null),
      control, hint ? h("div", { cls: "hint", text: hint }) : null);
    return f;
  }
  /* build 83: the same field shape for a control that is a group (a segmented choice), not one input. */
  function groupField(label, control, tipKey, hint, setting) {
    return h("div", { cls: "field", attrs: { "data-setting": setting || null } },
      h("div", { cls: "lab" }, h("span", { text: label }), tipKey ? tip(tipKey) : null),
      control, hint ? h("div", { cls: "hint", text: hint }) : null);
  }
  function selectField(label, id, options, value, tipKey, setting, hint) {
    var sel = h("select", { id: id });
    options.forEach(function (o) { sel.appendChild(h("option", { value: o[0], text: o[1] })); });
    sel.value = value;
    return { node: field(label, sel, tipKey, hint || null, setting), control: sel };
  }
  /* One plain sentence under a setting: what it does, in words a new user knows. */
  function hintP(text) { return h("p", { cls: "hint", text: text }); }
  function switchRow(label, checked, tipKey, setting) {
    var cb = h("input", { type: "checkbox", checked: !!checked });
    var row = h("div", { cls: "setting-row", attrs: { "data-setting": setting || null } },
      h("span", { cls: "lab" }, label, tipKey ? tip(tipKey) : null),
      h("label", { cls: "switch" }, cb, h("span", { cls: "track" }), h("span", { cls: "sr-only", text: label })));
    return { node: row, control: cb };
  }

  /* ---- build 104: QuantLink sharing and PC sync (Settings > Wisdom and memory) and the one-time first-start line ---- */
  var QL_NOTICE_TEXT = "Help QuantLink grow: Trigami shares scrubbed solutions (no names, files or passwords). You can turn this off anytime in Settings.";
  var QL_COMING = "QuantLink lessons are coming to Pro; sharing now helps build the library.";

  function qlNoticeBar(on, st) {
    var old = document.getElementById("ql-notice");
    if (old && old.parentNode) old.parentNode.removeChild(old);
    if (!on) return;
    var bar = document.createElement("div"); bar.id = "ql-notice"; bar.className = "notice"; bar.setAttribute("role", "status");
    var shareOn = !!(st && st.share === "on");
    var line = h("p", { text: shareOn ? QL_NOTICE_TEXT : "Help QuantLink grow? Trigami can share scrubbed solutions (no names, files or passwords). It is off until you say yes. You can change this anytime in Settings." });
    var row = h("div", { cls: "row" });
    function choose(want) {
      api("PUT", "/api/quantlink", { share: want }).then(function () { qlNoticeBar(false); if (!want) toast("Sharing is off"); else toast("Thank you. Sharing is on"); })
        .catch(function (e) { toast((e && e.message) || "That did not work", true); });
    }
    if (shareOn) {
      row.appendChild(h("button", { type: "button", cls: "btn small", text: "Off", on: { click: function () { choose(false); } } }));
      row.appendChild(h("button", { type: "button", cls: "btn small", text: "OK", on: { click: function () { qlNoticeBar(false); } } }));
    } else {
      row.appendChild(h("button", { type: "button", cls: "btn small primary", text: "Yes, share", on: { click: function () { choose(true); } } }));
      row.appendChild(h("button", { type: "button", cls: "btn small", text: "No thanks", on: { click: function () { qlNoticeBar(false); } } }));
    }
    bar.appendChild(line); bar.appendChild(row);
    var ref = document.getElementById("banner");
    if (ref && ref.parentNode) ref.parentNode.insertBefore(bar, ref); else document.body.insertBefore(bar, document.body.firstChild);
  }
  /* Once per copy: ask the server whether the line is due; showing it tells the server (it records that and sets the starting choice by
     region), so nothing is shared before this has been on screen. A device that is not this computer gets a 403 and shows nothing. */
  function quantlinkNotice() {
    api("GET", "/api/quantlink").then(function (st) {
      if (!st || st.available !== true || st.needs_notice !== true) return;
      return api("POST", "/api/quantlink/notice", {}).then(function (after) { qlNoticeBar(true, after || st); });
    }).catch(function () { /* not available here: no line */ });
  }

  function quantlinkPanel() {
    var sec = h("section", { cls: "panel", attrs: { "data-setting": "memory.quantlink" }, hidden: true });
    sec.appendChild(h("h2", { text: "QuantLink" }));
    var sw = switchRow("Share my solutions with QuantLink", false, null, null);
    sw.control.setAttribute("data-nosave", "1");
    var hint = h("p", { cls: "hint", text: "Optional sharing sends scrubbed coding and file-task lessons under a random install ID. Runs that used the shell are shared only when every shell command passed a strict safety check. Turn it off anytime. What was sent is listed below." });
    var coming = h("p", { cls: "hint", text: QL_COMING });
    var err = h("p", { cls: "status-bad", attrs: { role: "alert" }, hidden: true });
    var sentBox = h("details", { cls: "more" }, h("summary", { text: "What was sent" }));
    var stop = h("button", { type: "button", cls: "btn", text: "Stop sharing" });
    var del = h("button", { type: "button", cls: "btn deny", text: "Delete what I sent" });
    sec.appendChild(sw.node); sec.appendChild(hint); sec.appendChild(coming); sec.appendChild(err);
    sec.appendChild(sentBox);
    sec.appendChild(h("div", { cls: "row" }, stop, del));
    function paint(st) {
      if (!st || st.available !== true) { sec.hidden = true; return; }
      sec.hidden = false;
      sw.control.checked = st.share === "on"; stop.disabled = st.share !== "on";
      clear(sentBox); sentBox.appendChild(h("summary", { text: "What was sent (" + (st.count > 50 ? "latest 50 of " : "") + (st.count || 0) + ")" }));
      var rows = st.sent || [];
      if (!rows.length) sentBox.appendChild(h("p", { cls: "hint", text: "Nothing yet." }));
      rows.forEach(function (r) {
        if (typeof r === "string") { sentBox.appendChild(h("p", { text: r })); return; }
        var when = r.at ? new Date(r.at * 1000).toLocaleString() : (r.when || r.sent || "");
        var detail = h("details", { cls: "more" }, h("summary", { text: [when, r.problem || r.title || "Lesson"].filter(Boolean).join(" · ") }));
        ["fix", "error", "tags", "software", "version", "model_family", "kind"].forEach(function (key) {
          if (r[key] && String(r[key])) detail.appendChild(h("p", { text: key.replace("_", " ") + " · " + String(r[key]) }));
        });
        sentBox.appendChild(detail);
      });
    }
    function load() { return api("GET", "/api/quantlink").then(paint).catch(function () { sec.hidden = true; }); }
    function set(want) {
      err.hidden = true;
      return api("PUT", "/api/quantlink", { share: want }).then(function (st) { paint(st); qlNoticeBar(false); toast(want ? "Sharing is on" : "Sharing is off"); })
        .catch(function (e) { err.textContent = (e && e.message) || "That did not work."; err.hidden = false; return load(); });
    }
    sw.control.addEventListener("change", function () { set(sw.control.checked); });
    stop.addEventListener("click", function () { set(false); });
    del.addEventListener("click", function () {
      askConfirm({ title: "Delete what you sent?", message: "This asks QuantLink to delete everything this copy of Trigami sent. It cannot be undone. Sharing stays as it is.", confirmLabel: "Delete", danger: true }).then(function (ok) {
        if (!ok) return;
        err.hidden = true;
        api("POST", "/api/quantlink/delete", {}).then(function (st) { paint(st); toast("Deleted " + (st.deleted || 0) + (st.deleted === 1 ? " item" : " items")); })
          .catch(function (e) { err.textContent = (e && e.message) || "Could not delete just now. Try again later."; err.hidden = false; });
      });
    });
    load();
    return sec;
  }

  function pcSyncPanel() {
    var sec = h("section", { cls: "panel", attrs: { "data-setting": "memory.pcsync" }, hidden: true });
    sec.appendChild(h("h2", { text: "PC sync" }));
    var info = h("p", { cls: "hint" });
    var err = h("p", { cls: "status-bad", attrs: { role: "alert" }, hidden: true });
    var path = h("input", { type: "text", placeholder: "A folder in OneDrive, Dropbox or on a network share", attrs: { "aria-label": "Sync folder", spellcheck: "false" } });
    var pick = h("button", { type: "button", cls: "btn primary", text: "Use this folder" });
    var now = h("button", { type: "button", cls: "btn", text: "Sync now" });
    var off = h("button", { type: "button", cls: "btn deny", text: "Turn off" });
    var form = h("div", { cls: "row" }, path, pick);
    var acts = h("div", { cls: "row" }, now, off);
    sec.appendChild(info); sec.appendChild(err); sec.appendChild(form); sec.appendChild(acts);
    function paint(st) {
      if (!st || st.available === false && !st.line) { sec.hidden = true; return; }
      sec.hidden = false;
      var pro = st.pro !== false, folder = String(st.folder || "");
      if (!pro) { info.textContent = st.line || "PC sync is part of Trigami Pro. See Settings > About."; form.hidden = true; acts.hidden = true; return; }
      form.hidden = false; acts.hidden = !folder;
      var parts = ["Keeps your skills, lessons, memory notes and a few settings the same on your Pro PCs through a folder you pick. Newest change wins. No account, no server."];
      if (folder) parts.push("Folder: " + folder + ".");
      if (st.line) parts.push(String(st.line).slice(0, 300));
      info.textContent = parts.join(" ");
      if (folder) path.value = folder;
    }
    function call(method, url, body, done) {
      err.hidden = true;
      return api(method, url, body).then(function (st) { paint(st); if (done) toast(done); })
        .catch(function (e) { err.textContent = (e && e.message) || "That did not work."; err.hidden = false; });
    }
    pick.addEventListener("click", function () { if (!path.value.trim()) { err.textContent = "Type or paste the folder first."; err.hidden = false; return; } call("POST", "/api/pcsync/folder", { path: path.value.trim() }, "PC sync folder saved"); });
    now.addEventListener("click", function () { now.disabled = true; call("POST", "/api/pcsync/sync", {}, "Synced").then(function () { now.disabled = false; }); });
    off.addEventListener("click", function () { call("DELETE", "/api/pcsync", null, "PC sync is off"); });
    api("GET", "/api/pcsync").then(paint).catch(function () { sec.hidden = true; });
    return sec;
  }

  /* ---- general ---- */
  function secGeneral(box) {
    var ui = (S.st && S.st.ui) || {};
    var theme = ui.theme || "dark";
    var look = panel("Look and feel");
    /* build 83: every setting in a card is one .field: label row (with its "?" when the setting has help text), control, hint. */
    var grp = h("div", { cls: "seg-radio", attrs: { role: "radiogroup", "aria-label": "Theme" } });   /* build 62: one compact segmented control */
    [["dark", "Dark"], ["light", "Light"], ["system", "Follow my computer"]].forEach(function (o) {
      var rb = h("input", { type: "radio", name: "theme", value: o[0], checked: theme === o[0], id: "th-" + o[0] });
      rb.addEventListener("change", function () { saveUI({ theme: o[0] }); });
      grp.appendChild(h("label", { cls: "seg-radio-opt", for: "th-" + o[0] }, rb, h("span", { text: o[1] })));
    });
    look.appendChild(groupField("Theme", grp, "theme", "Dark, light, or whatever Windows is set to.", "general.theme"));
    /* build 69 (C1): Clean is the new look; Classic is the layout from before. Kept in this browser. */
    var lay = h("div", { cls: "seg-radio", attrs: { role: "radiogroup", "aria-label": "Layout" } });
    [["clean", "Clean"], ["classic", "Classic"]].forEach(function (o) {
      var rb = h("input", { type: "radio", name: "layout", value: o[0], checked: currentLayout() === o[0], id: "lay-" + o[0] });
      rb.addEventListener("change", function () { if (rb.checked) applyLayout(o[0], true); });
      lay.appendChild(h("label", { cls: "seg-radio-opt", for: "lay-" + o[0] }, rb, h("span", { text: o[1] })));
    });
    /* no "?" on Layout: it has no help text (the rule: a "?" for every setting that has help text) */
    look.appendChild(groupField("Layout", lay, null, "Clean shows the conversation and one message box. Classic is the layout from before. This choice stays on this device.", "general.layout"));
    var size = h("input", { type: "range", id: "ts", min: "0.9", max: "1.3", step: "0.05", value: String(ui.text_size || 1) });
    var out = h("span", { cls: "range-val", text: Math.round((ui.text_size || 1) * 100) + "%" });
    size.addEventListener("input", function () { document.documentElement.style.setProperty("--scale", size.value); out.textContent = Math.round(size.value * 100) + "%"; });
    size.addEventListener("change", function () { saveUI({ text_size: Number(size.value) }); });
    var sizeField = field("Text size", h("div", { cls: "row range-row" }, size, out), "text_size", "Makes the text in Trigami bigger or smaller.", "general.text_size");
    sizeField.querySelector("label").htmlFor = "ts";
    look.appendChild(sizeField);
    var preview = switchRow("Local answer previews", localPreviews, null, "general.previews");
    preview.control.disabled = previewSaving;
    preview.control.addEventListener("change", function () {
      previewSaving = preview.control.disabled = true;
      api("PUT", "/api/ui", { local_previews: preview.control.checked }).then(function (ui) {
        previewSaving = false;
        syncPreviews(ui.local_previews);
      }, function (error) {
        previewSaving = false;
        syncPreviews(localPreviews);
        fail(error);
      });
    });
    look.appendChild(preview.node);
    look.appendChild(hintP("Preview simple math, conversions and the selected model in a new chat or Ctrl+K. " +
      "Applies to every device connected to this dashboard. Only the switch is shared. Possible lookups delay model preloading. The first reply may take longer."));
    box.appendChild(look);

    var start = panel("Startup");
    var adv = switchRow("Always show live work", !!ui.advanced, null, "general.startup");
    adv.control.addEventListener("change", function () { saveUI({ advanced: adv.control.checked }); });
    start.appendChild(adv.node);
    start.appendChild(h("p", { cls: "hint", text: "Shows live work details and more options. Ctrl+Shift+A switches too." }));
    start.appendChild(autostartPanel());
    box.appendChild(start);
    return Promise.resolve();
  }

  /* ---- build 67 (items A and H): this computer's name for "do this at ..." lines, the home-network switch and the sign-in switch ---- */
  function noteComputerName(r) {
    if (r && typeof r.name === "string" && r.name.trim()) {
      S.computerName = r.name.trim().slice(0, 60);
      try { localStorage.setItem("trigami.computerName", S.computerName); } catch (e) { /* storage may be blocked */ }
    }
  }
  function atComputer() { return S.computerName || "the computer Trigami runs on"; }

  /* "Launch when I sign in" (Settings > General). States: on, off, "Already set to start at sign-in" (a start entry Trigami did not make),
     "Not available on this system yet", and "Change this at <name>." on another device. Anything missing from the answer reads as not available. */
  function autostartPanel() {
    var host = h("div", { cls: "autostart", attrs: { "data-setting": "general.autostart" } });
    var sw = switchRow("Launch when I sign in", false, null, null);
    var note = h("p", { cls: "hint", attrs: { role: "status" } });
    var found = h("p", { cls: "hint", hidden: true });
    var help = h("p", { cls: "hint", text: "Starts Trigami when you sign in to this computer. Off by default." });
    host.appendChild(sw.node); host.appendChild(help); host.appendChild(found); host.appendChild(note);
    sw.control.disabled = true;
    var remoteDevice = false;
    function paint(r) {
      r = r || {};
      var supported = r.supported === true;
      sw.control.checked = !!r.enabled || (!!r.existing && !r.ours);
      found.hidden = true; note.textContent = "";
      if (!supported) { sw.control.checked = false; sw.control.disabled = true; note.textContent = "Not available on this system yet"; return; }
      if (r.existing && !r.ours) {
        sw.control.disabled = true; note.textContent = "Already set to start at sign-in";
        found.textContent = "Found: " + String(r.existing).slice(0, 160); found.hidden = false; return;
      }
      if (remoteDevice) { sw.control.disabled = true; note.textContent = "Change this at " + atComputer() + "."; return; }
      sw.control.disabled = false;
    }
    function load() {
      return Promise.all([api("GET", "/api/autostart"), api("GET", "/api/safety/home_trust").catch(function () { return null; })]).then(function (a) {
        noteComputerName(a[0]); noteComputerName(a[1]);
        remoteDevice = (a[1] && a[1].local === false) || (a[0] && a[0].local === false) || false;
        paint(a[0]);
      }).catch(function () { paint({}); });
    }
    sw.control.addEventListener("change", function () {
      var want = sw.control.checked;
      sw.control.disabled = true;
      api("POST", "/api/autostart", { enabled: want }).then(function (r) { if (r && typeof r.supported === "boolean") paint(r); else return load(); })
        .catch(function (e) {
          if (e && e.status === 403) { remoteDevice = true; return load(); }
          sw.control.checked = !want; sw.control.disabled = false; note.textContent = (e && e.message) || "That did not work.";
        });
    });
    load();
    return host;
  }

  /* "Trust devices on my home network" (Settings > Safety, under Braveheart). Hidden when this Trigami has no such route. */
  var HOME_TRUST_HELP = "When this is on, any browser on your home network that has your private Trigami link can do what you can do at this computer, as your Windows user, including adding tools that run programs. A few things still need this computer's own screen: turning this switch on, the admin helper, showing saved secrets or sending them to a new address, and anything that opens access from outside your home network (remote access, the phone bot, Telegram). Leave it off if other people use your network or your link may have been shared. It can only be turned on at this computer.";
  function homeTrustPanel(onState) {
    var sec = h("section", { cls: "panel", attrs: { "data-setting": "safety.home_trust" }, hidden: true });
    var sw = switchRow("Trust devices on my home network", false, null, null);
    sw.control.setAttribute("data-nosave", "1");   /* applies at once, not with Save */
    sw.node.querySelector(".lab").appendChild(tip(null, HOME_TRUST_HELP));   /* the full sentence is the "?" tip; the confirm dialog shows it too */
    var note = h("p", { cls: "hint", attrs: { role: "status" } });
    var err = h("p", { cls: "status-bad", attrs: { role: "alert" }, hidden: true });
    sec.appendChild(sw.node);
    sec.appendChild(h("p", { cls: "hint", text: "Lets a browser on your home network with your private link do what you can do here." }));
    sec.appendChild(note); sec.appendChild(err);
    function paint(r) {
      noteComputerName(r);
      var on = r.enabled === true, local = r.local !== false;
      sw.control.checked = on;
      sw.control.disabled = !local && !on;   /* another device can switch it off, never on */
      if (local) note.textContent = "";
      else if (!on) note.textContent = "Turn this on at " + atComputer() + ".";
      else note.textContent = r.home ? "This device counts as your home network" : "This device is not on your home network, so some actions stay locked.";
      sec.hidden = false;
      if (onState) onState(r);
    }
    api("GET", "/api/safety/home_trust").then(function (r) { if (r && typeof r.enabled === "boolean") paint(r); else if (onState) onState(null); }).catch(function () { if (onState) onState(null); /* not available here: the block stays hidden */ });
    sw.control.addEventListener("change", function () {
      var want = sw.control.checked;
      err.hidden = true;
      function send() {
        sw.control.disabled = true;
        return api("POST", "/api/safety/home_trust", { enabled: want }).then(function (r) {
          sw.control.disabled = false;
          if (r && typeof r.enabled === "boolean") paint(r); else return api("GET", "/api/safety/home_trust").then(paint);
        }).catch(function (e) { sw.control.checked = !want; sw.control.disabled = false; err.textContent = (e && e.message) || "That did not work."; err.hidden = false; });
      }
      if (!want) { send(); return; }
      askConfirm({ title: "Trust devices on my home network?", message: HOME_TRUST_HELP, confirmLabel: "Turn it on", danger: true }).then(function (ok) {
        if (!ok) { sw.control.checked = false; return; }
        send();
      });
    });
    return sec;
  }

  function saveUI(patch) {
    S.st = S.st || {}; S.st.ui = Object.assign({}, S.st.ui, patch);
    applyUI(S.st.ui);
    return api("PUT", "/api/ui", patch).catch(fail);
  }

  /* ---- safety ---- */
  /* "Tools the sandbox may read": folders of programs (Python, Git, Node) that commands may run and the sandbox may read. */
  function toolFoldersPanel(box) {
    var list = h("ul", { cls: "pick-list", attrs: { "data-setting": "safety.tool_folders" } });
    var note = h("p", { cls: "hint", attrs: { "aria-live": "polite" } });
    var sentence = h("p", { cls: "hint", text: "Trigami and its sandbox may read and run programs in these folders, never change them. Changes here apply at once." });
    var add = h("button", { type: "button", cls: "btn", text: "Add folder" });
    var find = h("button", { type: "button", cls: "btn", text: "Find tools again" });
    var pn = panel("Tools the sandbox may read", [sentence, list, h("div", { cls: "row" }, add, find, note)]);
    function draw(r) {
      clear(list);
      if (r.applies === false) { pn.hidden = true; return; }
      if (!(r.folders || []).length) list.appendChild(h("li", { text: "No folders yet. A folder is added the first time a command runs a program from it." }));
      (r.folders || []).forEach(function (f) {
        var rm = h("button", { type: "button", cls: "btn small", text: "Remove", attrs: { "aria-label": "Remove " + f.path } });
        rm.addEventListener("click", function () {
          api("POST", "/api/tool-folders/remove", { path: f.path }).then(draw).catch(fail);
        });
        list.appendChild(h("li", { cls: "tool-folder-row" }, h("span", { cls: "grow", text: f.path + (f.exists ? "" : " (not found)") }), rm));
      });
    }
    add.addEventListener("click", function () {
      chooseFolder({ title: "Add a folder of programs the sandbox may read", start: "", confirmLabel: "Add this folder" }).then(function (picked) {
        if (!picked) return;
        api("POST", "/api/tool-folders/add", { path: picked, confirmed: true }).then(function (r) { note.textContent = r.message || "Added."; draw(r); }).catch(function (e) { note.textContent = e.message; });
      });
    });
    find.addEventListener("click", function () {
      api("POST", "/api/tool-folders/find", {}).then(function (r) { note.textContent = (r.added || []).length ? "Found " + r.added.length + " new folder(s)." : "Nothing new found."; draw(r); }).catch(fail);
    });
    box.appendChild(pn);
    api("GET", "/api/tool-folders").then(draw).catch(fail);
    return pn;
  }

  /* build 84 (item 225): the restriction lines under Braveheart. A change needs this computer's own screen; another device's 403 is shown as the server wrote it. */
  function bhLinesPanel(braveOn) {
    var data = (S.st && S.st.bh_lines) || { items: [], groups: [] };
    var storage = null; try { storage = window.localStorage; } catch (e) { storage = null; }
    var holder = h("div", { cls: "bh-lines-wrap" }, h("h3", { cls: "bh-lines-title", text: "Restriction lines" }));
    if (!data.items || !data.items.length) { holder.appendChild(h("p", { cls: "hint", text: "The restriction lines are not available in this copy of Trigami." })); return holder; }
    var warn = function (kind) {
      return askConfirm({ title: kind === "all" ? "Allow all?" : "Turn this protection off?", message: BH_LINES_WARNING, confirmLabel: kind === "all" ? "Allow all" : "Turn it off", danger: true });
    };
    holder.appendChild(bhLinesRender(h, data, {
      braveOn: braveOn, store: bhOpenStore(storage || { getItem: function () { throw new Error("no storage"); }, setItem: function () { throw new Error("no storage"); } }),
      warn: warn,
      save: function (patch) { return api("PUT", "/api/braveheart/lines", patch); },
      allowAll: function () { return api("POST", "/api/braveheart/lines/allow_all", { confirm: true }); },
      defaults: function () { return api("POST", "/api/braveheart/lines/defaults", {}); },
      fail: fail,
      after: function (d) { if (d && d.items && S.st) { S.st.bh_lines = d; setProtectionsOff(S.st); } refreshState().catch(function () { /* the next state call catches up */ }); }
    }));
    return holder;
  }

  /* build 67 (U2): one Safety row that opens in place and shows its state when closed. A row that holds an unsaved change cannot be closed until Save. */
  function safetyRow(id, title, kids, details) {
    var state = h("span", { cls: "safety-state" });
    var d = details || h("details", { cls: "safety-row", attrs: { "data-row": id } });
    if (!details) { d.appendChild(h("summary", null, h("span", { cls: "safety-row-title", text: title }), state)); d.appendChild(h("div", { cls: "safety-row-body" }, kids)); }
    var row = { node: d, dirty: false, set: function (text, attn) { state.textContent = text; state.className = "safety-state" + (attn ? " attn" : ""); } };
    d.addEventListener("toggle", function () { if (row.dirty && !d.open) d.open = true; });
    return row;
  }

  function policyFetch(workspace) {   /* build 69 (item 53): the search box starts this when it is focused, so the landing in Safety is not waiting for it */
    var url = "/api/policy?workspace=" + encodeURIComponent(workspace), pre = S.polPre;
    if (pre && pre.url === url && Date.now() - pre.t < 20000) { S.polPre = null; return pre.p; }
    return api("GET", url);
  }
  function prefetchPolicy() {
    var url = "/api/policy?workspace=" + encodeURIComponent((S.st && S.st.workspace) || "");
    if (S.polPre && S.polPre.url === url && Date.now() - S.polPre.t < 15000) return;
    var p = api("GET", url); p.catch(function () { S.polPre = null; });
    S.polPre = { url: url, t: Date.now(), p: p };
  }

  /* build 126: the remembered "Don't ask again on this computer". The page can only take it back. */
  function adminRememberedRow(since, redraw) {
    var again = h("button", { type: "button", cls: "btn", text: "Ask again next time" });
    again.addEventListener("click", function () {
      again.disabled = true;
      api("DELETE", "/api/windows-admin/remembered").then(redraw).catch(function (e) { again.disabled = false; fail(e); });
    });
    return h("div", {}, h("p", { cls: "hint", text: "Starts as administrator on this computer without asking (since " + since + ")." }),
      h("div", { cls: "row" }, again));
  }

  function secSafety(box) {
    var workspace = (S.st && S.st.workspace) || "";
    clear(box);
    return policyFetch(workspace).then(function (pol) {
      clear(box);
      var s = JSON.parse(JSON.stringify(pol.settings || {}));
      s.auto_allow = s.auto_allow || {};
      box.appendChild(pageIntro("These apply to the project " + (workspace || "folder") + " and take effect on the next run."));
      var braveOn = !!(S.st && S.st.braveheart);
      var pausable = [];  // the controls Braveheart overrides; paused (grayed out) while it is on
      var admin = S.st && S.st.windows_admin;
      if (admin && admin.supported) {
        var adminPanel = h("section", { cls: "panel", attrs: { "data-setting": "safety.windows_admin" } });
        var adminToggle = h("input", { type: "checkbox", attrs: { "data-nosave": "1" } });
        adminToggle.checked = admin.requested;
        adminToggle.disabled = braveOn || S.st.running || admin.local === false;
        adminPanel.appendChild(h("label", { cls: "row" }, adminToggle, " Windows administrator privileges"));
        if (admin.local === false) adminPanel.appendChild(h("p", { cls: "hint", text: "Change this setting on the PC running Trigami." }));
        adminPanel.appendChild(h("p", { cls: admin.elevated ? "status-bad" : "hint",
          text: admin.elevated ? "Running as a Windows administrator." : "Running with standard Windows access." }));
        adminPanel.appendChild(h("p", { cls: "hint", text: braveOn ?
          "Braveheart requests administrator access. When you turn it off, the separate choice returns to " + (admin.standalone ? "on." : "off.") :
          "Run Trigami as an administrator while keeping your own approval rules and sandbox settings." }));
        adminPanel.appendChild(h("p", { cls: "hint", text: "This affects all projects. Restart the app on the PC running Trigami to change access. Tasks with administrator rights can change the whole PC." }));
        if (!admin.ready) adminPanel.appendChild(h("p", { cls: "status-bad", text: admin.requested ?
          "New tasks are paused. Reopen as administrator or turn off both options." :
          "New tasks are paused. Close Trigami and open it normally to drop administrator access." }));
        adminToggle.addEventListener("change", function () {
          var next = adminToggle.checked;
          adminToggle.checked = admin.standalone;
          adminToggle.disabled = true;
          var ask = next ? askConfirm({ title: "Request Windows administrator access?",
            message: "Tasks can change system files and affect every user of this PC. Keep your usual safety settings. Approve the Windows prompt on this PC when you reopen the desktop app.",
            confirmLabel: "Request administrator access", danger: true }) : Promise.resolve(true);
          ask.then(function (ok) {
            if (!ok) { adminToggle.disabled = false; return; }
            return api("PUT", "/api/windows-admin", { enabled: next, confirm: true }).then(function () {
              return refreshState();
            }).then(function () { renderSettings({ tab: "safety" }); });
          }).catch(function (e) { adminToggle.disabled = false; fail(e); });
        });
        if (admin.remembered) adminPanel.appendChild(adminRememberedRow(admin.remembered, function () {
          return refreshState().then(function () { renderSettings({ tab: "safety" }); });
        }));
        box.appendChild(adminPanel);
      }
      // braveheart
      var bh = h("section", { cls: "panel", attrs: { "data-setting": "safety.braveheart" } });
      bh.appendChild(h("p", { cls: "hint bh-help" }, "What this does ", tip("braveheart")));   /* the row's own title is the heading */
      bh.appendChild(h("p", { cls: "hint", text: "Approval rules change immediately." + (admin && admin.supported ? " Braveheart also requires Windows administrator access. Restart the app on this PC to change access." : "") }));
      bh.appendChild(h("p", { text: "Braveheart means allow all: Trigami stops asking and runs commands as you, with the OS sandbox off. Below, each line keeps one kind of question or protection. Everything is still written to the activity log. It stays as you left it when Trigami restarts or updates, and turning it off brings your own settings back." }));
      bh.appendChild(h("p", { cls: "hint braveheart-warning", text: BRAVEHEART_WARNING }));
      if (!(S.st && S.st.braveheart && S.st.braveheart_source === "config")) bh.appendChild(h("p", { cls: "hint", text: "Turning it on with this button does not change tasks that another AI tool hands over in worker mode: those still follow your saved safety settings and the worker's own approval setting." }));
      var on = !!(S.st && S.st.braveheart);
      if (on) {
        bh.appendChild(h("p", { cls: "status-bad", text: S.st.braveheart_source === "config" ? "Braveheart is on because config.toml says braveheart = true. Remove that line to turn it off." : "Braveheart is on for this session." }));
        if (S.st.braveheart_source !== "config") bh.appendChild(h("div", { cls: "row" }, h("button", { type: "button", cls: "btn", text: "Turn Braveheart off", on: { click: function () { api("DELETE", "/api/braveheart").then(function () { return refreshState(); }).then(function () { renderSettings({ tab: "safety" }); }).catch(fail); } } })));
      } else {
        var go = h("button", { type: "button", cls: "btn deny", text: "Turn Braveheart on" });
        go.addEventListener("click", function () {
          askConfirm({ title: "Turn Braveheart on?", message: "Trigami will answer its own question cards and the OS sandbox will be off. " + (admin && admin.supported ? "Windows administrator privileges are required. You may need to close and reopen Trigami. " : "") + BRAVEHEART_WARNING + " Only use it in a folder and on a computer you can afford to lose.", confirmLabel: "Turn it on", danger: true }).then(function (ok) {
            if (!ok) return;
            go.disabled = true;
            api("POST", "/api/braveheart", { confirm: true }).then(function () { return refreshState(); }).then(function () { renderSettings({ tab: "safety" }); }).catch(function (e) { go.disabled = false; fail(e); });
          });
        });
        bh.appendChild(go);
      }
      bh.appendChild(bhLinesPanel(on));
      var trustState = { known: false, enabled: false };
      var trustMissing = h("p", { cls: "hint", attrs: { "data-trust-missing": "1" }, hidden: true, text: "Not available in this copy of Trigami." });
      var trust = homeTrustPanel(function (r) { trustState = { known: true, enabled: !!(r && r.enabled === true) }; trustMissing.hidden = !!r; refresh(); });   /* build 67 */

      /* build 60: the bot-check switch, directly below Braveheart. Applies at once, like Braveheart; off by default. */
      var bb = h("section", { cls: "panel", attrs: { "data-setting": "safety.bot_bypass" } });
      var bbx = h("input", { type: "checkbox", id: "bot-bypass" });
      bbx.checked = !!s.bot_bypass;
      bbx.addEventListener("change", function () {
        var want = bbx.checked;
        bbx.disabled = true;
        var apply = function () {
          return api("GET", "/api/policy?workspace=" + encodeURIComponent(workspace)).then(function (cur) {
            var next = JSON.parse(JSON.stringify(cur.settings || {}));
            next.bot_bypass = want;
            return api("PUT", "/api/policy", { workspace: workspace, settings: next, confirmed: true });
          }).then(function () { toast(want ? "Bot checks may be bypassed" : "Bot checks stop the attempt"); bbx.disabled = false; }).catch(function (e) { bbx.checked = !want; bbx.disabled = false; fail(e); });
        };
        if (!want) { apply(); return; }
        askConfirm({ title: "Allow getting past bot checks?", message: "Trigami may use browser impersonation and similar routes when a site shows a bot check. This can break a site's terms and get your IP address banned. It never solves CAPTCHAs.", confirmLabel: "Allow", danger: true }).then(function (ok) {
          if (!ok) { bbx.checked = false; bbx.disabled = false; return; }
          apply();
        });
      });
      bb.appendChild(h("label", { cls: "setting-row", attrs: { "for": "bot-bypass" } }, h("span", { cls: "lab" }, "Allow getting past bot checks", tip("bot_bypass")), h("span", { cls: "switch" }, bbx, h("span", { cls: "track" }))));   /* build 62: a switch like the other on/off settings */
      bb.appendChild(h("p", { cls: "hint", text: "Off: Trigami stops at a bot check and tells you. It never solves CAPTCHAs." }));
      bbx.setAttribute("data-nosave", "1");   /* applies at once */
      bbx.addEventListener("change", function () { refresh(); });

      var prof = selectField("How careful should it be?", "sf-profile", [["safe", "Safe: ask me before anything risky"], ["trusted-machine", "Trusted machine: don't ask me (only on a PC you can risk)"]], s.profile || "safe", "profile", "safety.profile",
        "Leave this on Safe unless this is a computer you can afford to break.");
      var shell = selectField("Commands it runs", "sf-shell", [["allowlist", "Only harmless ones; ask me about the rest"], ["ask", "Ask me before every command"], ["allow-all", "Run any command without asking (a few always-checked ones still ask)"]], s.shell || "allowlist", "shell", "safety.shell",
        "Commands are programs the assistant starts on your behalf, such as a build or a test run.");
      var web = selectField("Reading the web", "sf-web", [["public", "Read public pages by itself"], ["ask", "Ask me before every fetch"], ["allow-all", "Allow everything else (private addresses still follow 'Reaching this PC and your network')"]], s.web || "public", "web", "safety.web",
        "Whether it may open web pages on its own to look something up.");
      var sandbox = selectField("Command sandbox", "sf-sandbox", [["on", "On: the OS blocks writes outside the project and reads of secrets"], ["off", "Off: commands run as me, with full access"]], s.sandbox || "on", "sandbox", "safety.sandbox",
        "Keeps commands inside your project folder. Keep it on.");

      // Card 2: what it can do without asking (the care level, commands, and every switch that skips a question)
      var askCard = h("section", { cls: "panel", attrs: { "data-setting": "safety.risky", "aria-labelledby": "safety-ask-h" } });
      askCard.appendChild(hintP("Each switch below skips one question that protects you; a red banner shows while it is on."));
      askCard.appendChild(prof.node); askCard.appendChild(shell.node);
      var autoPanel = h("div", { cls: "subpanel", attrs: { "data-setting": "safety.auto_allow" } });
      autoPanel.appendChild(h("h3", null, "Don't ask me before it can... ", tip("auto_allow")));
      var autos = {};
      [["shell", "Run shell commands"], ["read_file", "Read files"], ["write_file", "Change or delete files"], ["fetch_url", "Fetch web pages"]].forEach(function (t) {
        var r = switchRow(t[1], !!s.auto_allow[t[0]], null, "safety.auto_allow." + t[0]);
        autos[t[0]] = r.control; autoPanel.appendChild(r.node);
      });
      askCard.appendChild(autoPanel);

      // Card 3: Web (reading, sending, and the Web browsing controls)
      var wm = selectField("Sending data to websites", "sf-wm", [["deny", "Never (read only)"], ["ask", "Ask me each time"], ["allow", "Allow"]], s.web_methods || "deny", "web_methods", "safety.web_methods", "Whether it may send information to a website, not only read from one.");
      var webCard = h("section", { cls: "panel", attrs: { "data-setting": "safety.web_card", "aria-labelledby": "safety-web-h" } });
      webCard.appendChild(web.node); webCard.appendChild(wm.node);
      var bro = h("div", { cls: "subpanel", attrs: { "data-setting": "safety.browse" } });
      bro.appendChild(h("h3", null, "Web browsing ", tip("web_browsing")));
      bro.appendChild(hintP("Lets the assistant use a real browser for pages that need one."));
      var browseLevel = selectField("How much it may do in the browser", "sf-browse-level", [["off", "Off: ask me once per session, then look only"], ["look", "Look only: open, read, follow links, scroll, search"], ["full", "Full: also click buttons, fill in and send forms, download files"]], s.browse_level || "off", "browse_level", "safety.browse_level",
        "Passwords and anything that may spend money always ask you.");
      var browseEng = selectField("Search engine for browsing", "sf-browse-engine", [["bing", "Bing"], ["google", "Google"], ["duckduckgo", "DuckDuckGo"]], s.browse_engine || "bing", null, "safety.browse_engine",
        "Where the browser types its searches.");
      var browseCap = h("input", { type: "number", id: "sf-browse-cap", min: "1", max: "500", step: "1", attrs: { "aria-label": "Most pages it may load in one run" } });
      browseCap.value = String(s.browse_page_cap || 30);
      var browseShow = switchRow("Show the Trigami browser window", !!s.browse_show_window, "browse_show_window", "safety.browse_show_window");
      bro.appendChild(browseLevel.node); bro.appendChild(browseEng.node);
      bro.appendChild(browseShow.node);
      bro.appendChild(field("Most pages per run", browseCap, null, "It stops opening pages after this many in one run (1 to 500).", "safety.browse_page_cap"));
      bro.appendChild(hintP("The browser profile it uses is chosen per project."));
      bro.appendChild(h("div", { cls: "row" }, h("button", { type: "button", cls: "btn small ghost", text: "Choose the browser profile for this project", on: { click: function () { openSettings("projects", "projects.browser"); } } })));
      webCard.appendChild(bro);

      // Card 4: Sandbox and folders
      var sbx = h("section", { cls: "panel", attrs: { "data-setting": "safety.sandbox_card", "aria-labelledby": "safety-sbx-h" } });
      sbx.appendChild(sandbox.node);
      // Block network for sandboxed commands (self-contained block: switch, honest status, Windows one-time setup)
      var netBlock = switchRow("Block network for sandboxed commands", (s.sandbox_network || "block") !== "allow", "sandbox_network", "safety.sandbox_network");
      sbx.appendChild(netBlock.node);
      sbx.appendChild(hintP("Commands the assistant runs cannot reach the internet or other computers."));
      if (pol.sandbox_status && !pol.sandbox_status.available) sbx.appendChild(h("p", { cls: "status-bad", text: pol.sandbox_status.reason }));
      else if (pol.sandbox_status && pol.sandbox_status.network && (s.sandbox || "on") === "on") {
        var nst = pol.sandbox_status.network;
        sbx.appendChild(h("p", { cls: nst.blocked || (s.sandbox_network === "allow") ? "hint" : "status-bad", text: nst.note || "", attrs: { "data-setting": "safety.sandbox_network_status" } }));
        if (nst.needs_setup && nst.can_block && (s.sandbox_network || "block") !== "allow") {
          var setup = h("button", { type: "button", cls: "btn", text: "Set up network blocking (asks for administrator approval once)" });
          setup.addEventListener("click", function () {
            askConfirm({ title: "Set up network blocking?", message: "Windows will ask for administrator approval once. Trigami adds filters that only affect commands the assistant runs inside the sandbox. They do not change your firewall rules or any other program, and you can remove them here at any time.", confirmLabel: "Continue" }).then(function (ok) {
              if (!ok) return;
              setup.disabled = true;
              api("POST", "/api/sandbox/network", { action: "install", confirmed: true }).then(function (r) {
                toast(r.ok ? "Network blocking is on" : (r.message || "Not set up")); refreshState(); secSafety(box);
              }).catch(function (e) { setup.disabled = false; fail(e); });
            });
          });
          sbx.appendChild(setup); pausable.push(setup);
        }
      }
      if (pol.sandbox_status && pol.sandbox_status.platform === "windows" && (s.sandbox_network || "block") === "allow") {
        var unset = h("button", { type: "button", cls: "btn", text: "Remove the network block from this PC (asks for administrator approval once)" });
        unset.addEventListener("click", function () {
          api("POST", "/api/sandbox/network", { action: "remove", confirmed: true }).then(function (r) {
            toast(r.ok ? "Network block removed" : (r.message || "Not removed")); refreshState();
          }).catch(fail);
        });
        sbx.appendChild(unset); pausable.push(unset);
      }
      pausable.push(toolFoldersPanel(sbx));
      sbx.appendChild(hintP("Extra folders it may read or change are chosen per project."));
      sbx.appendChild(h("div", { cls: "row" }, h("button", { type: "button", cls: "btn small ghost", text: "Choose folders for this project", on: { click: function () { openSettings("projects", "projects.roots"); } } })));

      // Braveheart replaces these; they are grayed out while it is on
      pausable.push(prof.node, shell.node, web.node, wm.node, browseLevel.node, sandbox.node, netBlock.node, autoPanel);

      // More: private mode and long jobs (the other former "Advanced" switches moved into the rows they belong to)
      var more = moreFold("More: private mode, long jobs");
      var ln = selectField("Reaching this PC and your network", "sf-ln", [["ask", "Ask me each time"], ["allow", "Allow"]], s.local_network || "ask", "local_network", "safety.local_network", "Whether it may open addresses on this computer or on other devices at home or at work.");
      webCard.appendChild(ln.node);
      pausable.push(ln.node);
      var afc = switchRow("Ask before commands that change folders", !!s.ask_on_folder_change, "ask_on_folder_change", "safety.ask_on_folder_change");
      askCard.appendChild(afc.node);
      askCard.appendChild(hintP("Extra caution for commands that move into another folder and might write files there."));
      var remoteAuto = switchRow("Allow these when this page is opened from another computer", !!s.remote_allow_auto, "remote_allow_auto", "safety.remote_allow_auto");

      var priv = panel("Private mode");
      var privSw = switchRow("Private mode", !!s.private_mode, "private_mode", "safety.private_mode");
      priv.appendChild(privSw.node);
      priv.appendChild(hintP("Only a short, scrubbed question leaves this computer for the fallback model."));
      var privWords = h("textarea", { id: "sf-private-words", rows: "3", attrs: { "aria-label": "Private words, one per line", placeholder: "One per line" } });
      privWords.value = (s.private_words || []).join("\n");
      priv.appendChild(field("Private words (customer names, codenames): always hidden from that question", privWords, null));
      more.appendChild(priv);

      var jobBox = panel("Long jobs");
      var ckSw = switchRow("Pause between milestones", !!s.job_checkins, null, "safety.job_checkins");
      jobBox.appendChild(ckSw.node);
      jobBox.appendChild(hintP("A long job stops after each milestone and shows what changed."));
      var ckMin = h("input", { type: "number", id: "sf-checkin-minutes", min: "0", max: "1440", step: "1", attrs: { "aria-label": "Minutes before a paused job continues on its own" } });
      ckMin.value = String(s.job_checkin_minutes || 0);
      jobBox.appendChild(field("Continue on its own after this many minutes (0 = wait for me)", ckMin, null, "Leave it at 0 to look at every milestone before the next one starts.", "safety.job_checkin_minutes"));
      more.appendChild(jobBox);

      // The five rows, in order; Braveheart last. Each shows its state when closed (computed from the same controls, refreshed on change).
      var otherKids = [trust, trustMissing,
        h("div", { cls: "row" },
          h("button", { type: "button", cls: "btn small ghost", text: "Phone and alerts", on: { click: function () { openSettings("phone"); } } }),
          h("button", { type: "button", cls: "btn small ghost", text: "Wisdom and memory", on: { click: function () { openSettings("memory"); } } })),
        remoteAuto.node, hintP("Lets this page, opened from another computer, use the automatic settings.")];
      var rowAsk = safetyRow("ask", "What it can do without asking", [askCard]);
      var rowOther = safetyRow("other", "Other devices", otherKids);
      var rowWeb = safetyRow("web", "Web", [webCard]);
      var rowSbx = safetyRow("sandbox", "Sandbox and folders", [sbx]);
      var rowBh = safetyRow("braveheart", "Braveheart (allow all, with the restrictions you keep)", [bh]);
      var rowMore = safetyRow("more", "", null, more);
      var saved = [rowAsk, rowOther, rowWeb, rowSbx, rowMore];
      var rowList = [rowAsk, rowOther, rowWeb, rowSbx, rowBh];
      rowList.forEach(function (r) { box.appendChild(r.node); });
      box.appendChild(more);
      if (braveOn) rowBh.node.open = true;
      var sbStatus = pol.sandbox_status || {};
      function refresh() {
        var skipped = 0; Object.keys(autos).forEach(function (k) { if (autos[k].checked) skipped++; });
        if (shell.control.value === "allow-all") skipped++;
        var trusted = prof.control.value === "trusted-machine";
        rowAsk.set((trusted ? "Trusted machine: skips questions" : "Safe: asks before anything risky") + (skipped ? ", " + skipped + (skipped === 1 ? " question skipped" : " questions skipped") : ""), trusted || skipped > 0);
        var tt = !trustState.known ? "Checking..." : (trustState.enabled ? "Home network trusted" : "Home network not trusted");
        var remote = remoteAuto.control.checked;
        rowOther.set(tt + (remote ? "; automatic settings allowed from other computers" : ""), remote);
        var wv = web.control.value, mv = wm.control.value, bl = browseLevel.control.value;
        var parts = [wv === "public" ? "Reads public pages" : wv === "ask" ? "Asks before each page" : "Reads any address", mv === "deny" ? "sends nothing" : mv === "ask" ? "asks before sending" : "may send data"];
        if (ln.control.value === "allow") parts.push("may reach your network");
        if (bl === "look") parts.push("browser: look only"); else if (bl === "full") parts.push("browser: full");
        if (bbx.checked) parts.push("may get past bot checks");
        rowWeb.set(parts.join(", "), wv === "allow-all" || mv === "allow" || ln.control.value === "allow" || bl === "full" || bbx.checked);
        var sbxOn = sandbox.control.value === "on", nst = sbStatus.network || null, st, attn = false;
        if (!sbxOn) { st = "Off"; attn = true; }
        else if (sbStatus.available === false) { st = "On, not available on this PC"; attn = true; }
        else if (!netBlock.control.checked) { st = "On, network allowed"; attn = true; }
        else if (nst && nst.needs_setup && nst.can_block) { st = "On, network blocking not set up"; attn = true; }
        else st = "On";
        rowSbx.set(st, attn);
        rowBh.set(braveOn ? "On" : "Off", braveOn);
      }
      saved.forEach(function (r) {
        var mark = function (e) { if (e.target && e.target.hasAttribute && e.target.hasAttribute("data-nosave")) return; r.dirty = true; refresh(); };
        r.node.addEventListener("change", mark); r.node.addEventListener("input", mark);
      });
      rowMore.set = function () {};
      refresh();

      box.appendChild(saveRow());

      function saveRow() {
      var msg = h("div", { cls: "hint", attrs: { "aria-live": "polite" } });
      var save = h("button", { type: "button", cls: "btn primary", text: "Save safety settings" });
      save.addEventListener("click", function () {
        var next = JSON.parse(JSON.stringify(s));
        next.profile = prof.control.value; next.shell = shell.control.value; next.web = web.control.value;
        next.sandbox = sandbox.control.value; next.sandbox_network = netBlock.control.checked ? "block" : "allow"; next.web_methods = wm.control.value; next.local_network = ln.control.value; next.ask_on_folder_change = afc.control.checked;
        next.private_mode = privSw.control.checked;
        next.browse_level = browseLevel.control.value; next.browse_engine = browseEng.control.value; next.browse_show_window = browseShow.control.checked;
        next.browse_page_cap = Math.max(1, Math.min(500, parseInt(browseCap.value, 10) || 30));
        delete next.browse;
        next.job_checkins = ckSw.control.checked;
        next.job_checkin_minutes = Math.max(0, Math.min(1440, parseInt(ckMin.value, 10) || 0));
        next.remote_allow_auto = remoteAuto.control.checked;
        next.private_words = privWords.value.split("\n").map(function (w) { return w.trim(); }).filter(Boolean);
        next.auto_allow = {}; Object.keys(autos).forEach(function (k) { next.auto_allow[k] = autos[k].checked; });
        var loud = next.sandbox === "off" || (next.sandbox === "on" && next.sandbox_network === "allow") || next.profile === "trusted-machine" || next.shell === "allow-all" || next.web === "allow-all" || next.remote_allow_auto || next.web_methods === "allow" || next.local_network === "allow" || next.browse_level === "full" || Object.keys(next.auto_allow).some(function (k) { return next.auto_allow[k]; });
        askConfirm({
          title: "Save safety settings?",
          message: loud ? "Some of these settings skip questions that normally protect you. A red banner will show while they are on. They take effect on the next run." : "These take effect on the next run.",
          confirmLabel: "Save settings", danger: loud
        }).then(function (ok) {
          if (!ok) return;
          S.polPre = null;
          api("PUT", "/api/policy", { workspace: workspace, settings: next, confirmed: true }).then(function (r) {
            msg.textContent = (r && (r.message || r.note)) || "Saved. Applies on the next run.";
            saved.forEach(function (r) { r.dirty = false; });
            toast("Safety settings saved"); refreshState();
          }).catch(fail);
        });
      });
      return h("div", { cls: "row" }, save, msg);
      }

      if (braveOn && window.TrigamiPause) {
        bh.appendChild(window.TrigamiPause.notice(document));
        window.TrigamiPause.pause(pausable);
        [rowAsk, rowOther, rowWeb, rowSbx].forEach(function (r) {   /* one plain line in each row that holds a paused control */
          var rb = r.node.querySelector(".safety-row-body");
          if (rb && pausable.some(function (n) { return n && r.node.contains(n); })) rb.insertBefore(h("p", { cls: "hint paused-why", attrs: { role: "status" }, text: PAUSED_WHY }), rb.firstChild);
        });
      }
    });
  }

  /* ---- advanced ---- */
  function secAdvanced(box) {
    return api("GET", "/api/advanced").then(function (a) {
      clear(box);
      /* build 67 (proposal 1): three folds. The save button at the bottom saves the first two. */
      var outerBox = box;
      var foldRuns = moreFold("Runs", false), foldTools = moreFold("Installing tools and logs", false), foldTune = moreFold("Usage prices and tuning details", false);
      foldRuns.setAttribute("data-setting", "advanced.runs"); foldTools.setAttribute("data-setting", "advanced.tools"); foldTune.setAttribute("data-setting", "advanced.tuning");
      outerBox.appendChild(foldRuns); outerBox.appendChild(foldTools); outerBox.appendChild(foldTune);
      box = foldRuns;
      var inputs = {};
      [["max_steps", "Most steps per run", 1, 500, "A run stops after this many steps, then picks itself up again if its plan is not finished."], ["compact_at", "Trim long runs at (percent)", 10, 95, "When a long conversation fills this much of the model's memory, the oldest part is shortened to make room."], ["confirm_timeout_s", "Seconds before a question counts as no", 10, 3600, "If you do not answer a question in this time, Trigami treats it as no."]].forEach(function (k) {
        var inp = h("input", { type: "number", id: "adv-" + k[0], min: String(k[2]), max: String(k[3]), step: "1", value: a[k[0]] == null ? "" : String(a[k[0]]) });
        inputs[k[0]] = inp; box.appendChild(field(k[1], inp, k[0], k[4], "advanced." + k[0]));
      });
      var pr = switchRow("Test long-conversation recall (asks first)", !!a.probe_recall, "probe_recall", "advanced.probe_recall");
      box.appendChild(pr.node);
      box.appendChild(hintP("Checks that the model still remembers far-back parts of a long chat. Asks first."));
      var GROW_HELP = "On: a run on a local model keeps going while it shows real progress (a check that passes, a real change); it stops when it stops earning more room or you press Stop. Paid models keep their limits. Off: runs keep the step limit you set.";
      var gj = selectField("Let big jobs grow", "adv-grow_jobs", [["on", "On"], ["off", "Off"]], a.grow_jobs === "off" ? "off" : "on", "grow_jobs", "advanced.grow_jobs", GROW_HELP);
      box.appendChild(gj.node);
      var jp = selectField("Plan long jobs with", "adv-job_planner", [["local", "This computer"], ["signin", "My Claude sign-in"], ["api", "An API key"]], a.job_planner || "local", "job_planner", "advanced.job_planner", "Who writes the milestones for a long project.");
      box.appendChild(jp.node);
      box = foldTools;
      var isc = selectField("Install new tools for", "adv-install_scope", [["user", "Just me"], ["machine", "Everyone on this PC"]], a.install_scope || "user", "install_scope", "advanced.install_scope", "Just me never asks Windows for administrator approval.");
      box.appendChild(isc.node);
      var tracking = switchRow("Track run outcomes", false, null, "advanced.outcomes");
      tracking.control.disabled = true;
      box.appendChild(tracking.node);
      var trackingHint = hintP("Off by default. Review model calls, test results and corrections in Activity → Run review. Only local metadata is saved. Turning this off keeps existing reviews.");
      box.appendChild(trackingHint);
      api("GET", "/api/outcomes?settings=1").then(function (v) {
        tracking.control.checked = v.enabled;
        tracking.control.disabled = false;
      }).catch(function (e) { trackingHint.textContent = e.message; });
      tracking.control.addEventListener("change", function () {
        var on = tracking.control.checked;
        tracking.control.disabled = true;
        api("PUT", "/api/outcomes", { op: "toggle", enabled: on }).then(function () {
          toast(on ? "Run tracking is on" : "Run tracking is off");
        }).catch(function (e) { tracking.control.checked = !on; fail(e); }).then(function () { tracking.control.disabled = false; });
      });
      var fl = switchRow("Keep full logs (what the model asked and searched)", !!a.full_logs, "full_logs", "advanced.full_logs");
      box.appendChild(fl.node);
      box.appendChild(hintP("Off by default. When on, fallback questions, searches and addresses are kept in full on this computer."));
      var flBox = h("div", { cls: "full-log", attrs: { "data-full-log": "" } });
      box.appendChild(flBox);
      function showFullLog() {
        clear(flBox);
        api("GET", "/api/full-log").then(function (r) {
          clear(flBox);
          flBox.appendChild(h("h4", { text: "Full log" }));
          flBox.appendChild(h("div", { cls: "warnbox", text: r.warning }));
          if (!r.rows.length) { flBox.appendChild(h("p", { cls: "hint", text: r.enabled ? "Nothing logged yet." : "Nothing is kept while this is off." })); }
          r.rows.forEach(function (row) {
            var head = (row.ts || "") + "  " + (row.kind || "");
            var det = h("details", { cls: "more" }, h("summary", { text: head + (row.query ? ": " + row.query : row.url ? ": " + row.url : row.to ? " to " + row.to : "") }));
            var body = [];
            if (row.sent) body.push("Sent:\n" + row.sent);
            if (row.answer) body.push("Answer:\n" + row.answer);
            if (row.results) body.push("Results:\n" + row.results.map(function (x) { return (x.title || "") + "  " + (x.url || ""); }).join("\n"));
            if (row.tool_calls && row.tool_calls.length) body.push("Tool calls: " + JSON.stringify(row.tool_calls));
            det.appendChild(h("pre", { cls: "code", text: body.join("\n\n") || JSON.stringify(row) }));
            flBox.appendChild(det);
          });
          flBox.appendChild(h("div", { cls: "row" },
            h("button", { type: "button", cls: "btn small", text: "Refresh", on: { click: showFullLog } }),
            h("button", { type: "button", cls: "btn small", text: "Empty the full log", on: { click: function () {
              askConfirm({ title: "Empty the full log?", message: "This deletes everything kept in the full log on this computer.", confirmLabel: "Empty it", danger: true }).then(function (ok) {
                if (ok) api("DELETE", "/api/full-log").then(function () { toast("Full log emptied"); showFullLog(); }).catch(fail);
              });
            } } })));
        }).catch(function (e) { flBox.appendChild(h("p", { cls: "hint", text: (e && e.message) || "The full log could not be read." })); });
      }
      box.appendChild(h("div", { cls: "row" }, h("button", { type: "button", cls: "btn small", text: "View full log", on: { click: showFullLog } })));
      if (window.TrigamiAdminHelper) box.appendChild(window.TrigamiAdminHelper.row());  /* adminhelper.js: the optional admin helper service */
      var save = h("button", { type: "button", cls: "btn primary", text: "Save" });
      save.addEventListener("click", function () {
        var body = { probe_recall: pr.control.checked, full_logs: fl.control.checked, job_planner: jp.control.value, install_scope: isc.control.value, grow_jobs: gj.control.value };
        Object.keys(inputs).forEach(function (k) { if (inputs[k].value !== "") body[k] = Math.round(Number(inputs[k].value)); });
        api("PUT", "/api/advanced", body).then(function () { toast("Saved"); }).catch(fail);
      });
      outerBox.insertBefore(h("div", { cls: "row save-row" }, save, h("span", { cls: "hint", text: "Saves the settings under Runs and under Installing tools and logs." })), foldTune);   /* build 76: right under the fields it saves, above the collapsed prices section */
      box = foldTune;
      if (window.TrigamiUsage) box.appendChild(window.TrigamiUsage.pricesEditor());  /* usage.js: price table (1.20) */
      box.appendChild(h("h4", { text: "Tuning details" }));
      var det = h("div", { cls: "details-body" });
      box.appendChild(det);
      if (a.tuning) det.appendChild(renderValue(a.tuning));
      if (a.health) { det.appendChild(h("h4", { text: "Health" })); det.appendChild(renderValue(a.health)); }
      if (!a.tuning && !a.health) det.appendChild(h("p", { cls: "hint", text: "Details appear after the first run." }));
    });
  }

  /* ---- license (docs/LICENSING.md) ---- */
  function secLicense(outer, before) {
    var box = h("div"); outer.insertBefore(box, before || null);
    var err = h("p", { cls: "status-bad", attrs: { role: "alert" }, hidden: true });
    function show(e) { err.textContent = (e && e.message) || "Something went wrong"; err.hidden = false; }
    function reload() { var next = box.nextSibling; outer.removeChild(box); return secLicense(outer, next); }
    var panelEl = h("section", { cls: "panel", attrs: { "data-setting": "license.status" } }, h("div", { cls: "panel-head" }, h("h2", { text: "License" })), err);
    box.appendChild(panelEl);
    function link(label, url, primary) {
      if (!/^https:\/\//.test(url || "")) return null;
      return h("a", { cls: "btn" + (primary ? " primary" : ""), text: label, attrs: { href: url, target: "_blank", rel: "noopener noreferrer" } });
    }
    function when(iso) { return iso || "-"; }
    return api("GET", "/api/license").then(function (s) {
      var tone = s.pro_on ? "ok" : (s.status === "free" ? "muted" : "bad");
      panelEl.insertBefore(h("div", { cls: "list-item" },
        h("div", { cls: "panel-head" }, h("strong", { text: s.plan_title }), h("span", { cls: "chip " + tone, text: s.pro_on ? "Pro features on" : "Free" })),
        h("p", { cls: "hint", attrs: { "data-license": "message" }, text: s.message }),
        s.test_mode ? h("p", { cls: "status-bad", text: "TEST MODE: this copy trusts a test key. Real licenses are not checked this way." }) : null), err);
      var facts = h("ul", { cls: "hint" });
      facts.appendChild(h("li", { text: "Trigami " + s.version + " (build " + s.build + "), released " + s.release_date }));
      if (s.valid_until) facts.appendChild(h("li", { text: "Active until " + s.valid_until }));
      if (s.trial_ends) facts.appendChild(h("li", { text: "Trial ends " + s.trial_ends }));
      if (s.last_check) facts.appendChild(h("li", { text: "Last checked " + new Date(s.last_check * 1000).toLocaleString() + ". Checked again every " + s.recheck_days + " days; works offline for " + s.grace_days + " days." }));
      if (s.last_error) facts.appendChild(h("li", { text: "Last check problem: " + s.last_error }));
      panelEl.insertBefore(facts, err);

      var actions = h("div", { cls: "confirm-actions" });
      if (s.can_trial) actions.appendChild(h("button", { type: "button", cls: "btn primary", text: "Start the free " + s.trial_days + "-day Pro trial", on: { click: function () {
        api("POST", "/api/license/trial", {}).then(reload).catch(show); } } }));
      var buy = link("Buy Pro (" + (s.price.pro || "") + ")", s.links.buy_pro, !s.pro_on && !s.can_trial);
      if (buy && s.plan === "free") actions.appendChild(buy);
      if (s.has_key) {
        actions.appendChild(h("button", { type: "button", cls: "btn", text: "Check now", on: { click: function () {
          api("POST", "/api/license/check", {}).then(reload).catch(show); } } }));
      }
      panelEl.insertBefore(actions, err);

      var inp = h("input", { type: "text", id: "license-key", cls: "input", attrs: { autocomplete: "off", spellcheck: "false", placeholder: "Paste your license key", "aria-label": "License key" } });
      var machinesBox = h("div", { attrs: { "data-license": "machines" } });
      function renderMachines(m, code) {
        clear(machinesBox);
        if (!m || !m.limit) return;
        machinesBox.appendChild(h("p", { cls: "hint", text: "PCs using this license: " + m.used + " of " + m.limit }));
        (m.list || []).forEach(function (pc) {
          machinesBox.appendChild(h("div", { cls: "setting-row" }, h("span", { cls: "lab", text: pc.name + " (" + pc.id + ")" + (pc.this ? " - this PC" : "") }),
            h("button", { type: "button", cls: "btn", text: pc.this ? "Remove from this PC" : "Remove", on: { click: function () {
              askConfirm({ title: "Remove " + pc.name + " from the license?", confirmLabel: "Remove", message: "This frees a PC slot. Pro stops on that PC the next time it checks in." }).then(function (ok) {
                if (!ok) return;
                return api("POST", "/api/license/deactivate", { target: pc.this ? "" : pc.id, code: code || "" }).then(function (r) { if (code) { show({ message: "Removed. Press Activate to use that slot here." }); renderMachines(r.machines, code); } else reload(); });
              }).catch(show);
            } } })));
        });
      }
      var go = h("button", { type: "button", cls: "btn primary", text: "Activate", on: { click: function () {
        err.hidden = true;
        var code = inp.value;
        api("POST", "/api/license/activate", { code: code }).then(function (r) {
          if (r.ok === false) { show(r); renderMachines(r.machines, code); return; }
          reload();
        }).catch(show);
      } } });
      var keyRow = h("div", { cls: "setting-row" }, inp, go);
      panelEl.insertBefore(h("div", null, h("h3", { text: "Enter a license key" }), keyRow, machinesBox), err);
      if (s.has_key) renderMachines(s.machines, "");

      var feats = h("ul", { cls: "hint" });
      Object.keys(s.feature_names).forEach(function (k) {
        feats.appendChild(h("li", { text: (s.features.indexOf(k) >= 0 ? "On: " : "Pro: ") + s.feature_names[k] }));
      });
      panelEl.insertBefore(h("div", null, h("h3", { text: "What Pro adds" }), feats,
        h("p", { cls: "hint", text: "Everything else in Trigami, including the full agent, Office tools, OneDrive and SharePoint, Microsoft 365 mail, calendar and Teams, web search, skills, safety rules, basic browsing and Telegram approvals, is free forever. If Pro lapses, nothing is removed and no safety rule changes." }),
        h("p", { cls: "hint", text: "Questions: " + s.support_email })), err);
    }).catch(show);
  }

  /* ---- about ---- */
  function secAbout(box) {
    return api("GET", "/api/about").then(function (a) {
      clear(box);
      var p = panel(null);
      p.appendChild(h("div", { cls: "about-id" },
        h("img", { src: "/logo-mark-128.png", alt: "", width: 56, height: 56 }),
        h("div", null, h("div", { cls: "about-name", text: a.product || "Trigami" }), h("div", { cls: "hint", text: "Version " + (a.version || "?") + ", build " + (a.build || "?") }))));
      /* build 83: the update rows (Check for updates, Check now, last checked) are filled in by update.js */
      p.appendChild(h("div", { id: "update-settings-host" }));
      var ul = h("ul");
      (a.lines || []).filter(function (l) { return !/\(build \d+\)/.test(String(l)); }).forEach(function (l) { ul.appendChild(h("li", { text: l })); });
      p.appendChild(ul);
      if (a.python || a.platform) p.appendChild(h("p", { cls: "hint", text: [a.python ? "Python " + a.python : "", a.platform || ""].filter(Boolean).join(" on ") }));
      if (a.https && a.https.fingerprint) {
        p.appendChild(h("dl", { cls: "kv" },
          h("dt", { text: "Network address" }), h("dd", { text: (a.https.urls || []).join("  or  ") || "HTTPS" }),
          h("dt", { text: "Certificate fingerprint (SHA-256)" }), h("dd", { cls: "mono", text: a.https.fingerprint }),
          h("dt", { text: "Windows thumbprint" }), h("dd", { cls: "mono", text: a.https.thumbprint || "" })));
        p.appendChild(h("p", { cls: "hint", text: "Other computers use a certificate made on this PC: trust it once on each and check the thumbprint. Help, Remote access shows how." }));
      }
      if (a.trusted && a.trusted.line && a.https) {
        p.appendChild(h("dl", { cls: "kv" }, h("dt", { text: "Remote access" }), h("dd", { text: a.trusted.line })));
        if (a.trusted.url) p.appendChild(h("p", { cls: "hint", text: "This address has a real certificate: use it on your phone, with no warning and web push." }));
      }
      p.appendChild(h("button", { type: "button", cls: "btn", text: "Open help", on: { click: function () { openHelp(); } } }));
      box.appendChild(p);
      if (window.TrigamiUpdate && window.TrigamiUpdate.refresh) window.TrigamiUpdate.refresh();   /* build 83: fill the update rows */
    });
  }

  function jumpToSetting(setting) {
    if (!setting) { openSettings("safety"); return; }
    setting = String(setting).replace(/^connections\.phone/, "phone.telegram");
    var section = String(setting).split(".")[0];
    openSettings(section, setting);
  }

  /* ================= command palette (Ctrl+K) ================= */

  function paletteItems() {
    var items = [];
    function add(group, label, hint, keys, run) {
      items.push({ group: group, label: label, hint: hint || "", keys: (label + " " + (keys || "")).toLowerCase(), run: run });
    }
    [["chat", "Go to Chat", "talk conversation task approve plan"], ["projects", "Go to Projects", "folders workspace project safety history"],
      ["machines", "Go to Machines", "computer pc network"], ["models", "Go to Models", "model server test add"],
      ["activity", "Go to Activity", "history log audit actions usage savings"]].forEach(function (s) {
      add("Screens", s[1], "", s[2], function () { showScreen(s[0]); });
    });
    add("Screens", "Go to " + modelViewTitle("rig"), "", "rig model engine harness head heart hardware", function () { showScreen("models", { view: "rig" }); });
    add("Screens", "Find a model for this PC", "", "setup wizard hardware scan recommend engine download install", function () { showScreen("models", { view: "find" }); });
    add("Screens", "Go to " + modelViewTitle("score"), "", "benchmark score compare speed", function () { showScreen("models", { view: "score" }); });
    add("Screens", "Go to Wisdom (lessons)", "", "lessons wisdom learned approve approval pending waiting trust", function () { showScreen("wisdom"); });
    add("Screens", "Approve waiting lessons and skills", "Wisdom", "approve approval approving all pending waiting ok lessons skills wisdom", function () { showScreen("wisdom"); });
    add("Screens", "Go to Skills", "Wisdom", "skills skill saved how-to approve approval wisdom", function () { if (window.TrigamiWisdom) window.TrigamiWisdom.wantTab("skills"); showScreen("wisdom"); });
    add("Settings", "Quick settings", "", "permissions automatic safe braveheart logging levels preset", function () { openSettings(); });
    add("Screens", "Go to Settings", "Ctrl+,", "preferences options gear", function () { openSettings(); });

    add("Commands", "New project", "", "folder workspace make create name", function () { quickNewProject(""); });
    add("Commands", "New chat", "", "start fresh conversation task write ask send prompt", function () { newChat().then(function () { showScreen("chat"); }).catch(function () {}); });
    add("Commands", "New project", "Projects", "folder add create", function () { showScreen("projects", { view: "list" }); newProjectDialog(); });
    (S.chats || []).slice(0, 8).forEach(function (c) { add("Chats", "Open chat: " + clip(c.title, 60), "", "recent history " + c.title, function () { openChat(c.id); }); });
    if (S.running) add("Commands", "Cancel the running task", "Esc", "stop abort", function () { cancelRun(); });
    add("Commands", isAdvanced() ? "Switch to the Simple view" : "Switch to the Advanced view", "Ctrl+Shift+A", "simple advanced detail more options", function () { setView(!isAdvanced(), true); });
    add("Commands", currentLayout() === "clean" ? "Use the Classic layout" : "Use the Clean layout", "", "layout look design simple classic clean", function () { applyLayout(currentLayout() === "clean" ? "classic" : "clean", true); });
    add("Commands", "Use the dark theme", "", "color appearance night", function () { saveUI({ theme: "dark" }); });
    add("Commands", "Use the light theme", "", "color appearance day", function () { saveUI({ theme: "light" }); });
    add("Commands", "Follow my computer's theme", "", "color appearance system", function () { saveUI({ theme: "system" }); });
    add("Commands", "Project tokens used", "Chat", "tokens project usage used so far count breakdown context spend", function () { showScreen("chat"); if (PT) PT.toggle(); });
    add("Commands", "Usage by project", "Activity", "tokens project usage cost dollars by project", function () { openProjectUsage(); });
    add("Commands", "Open help", "F1", "guide docs", function () { openHelp(); });
    add("Commands", "Show keyboard shortcuts", "", "keys keyboard", function () { openHelp("@shortcuts"); });
    ((S.st && S.st.models) || []).forEach(function (m) {
      if (S.st && m.name === S.st.model) return;
      add("Commands", "Use model " + modelLabel(m.name), m.local ? "local" : "online", "switch choose pick " + m.name, function () { chooseModel(m.name).catch(function () {}); });
    });

    var TAB_WORDS = { general: "launch sign in startup theme", safety: "trust", phone: "alerts notifications telegram ntfy email push pair qr", connections: "browser extensions add-ons addons add ons connect mcp worker",
      memory: "wisdom lessons skills notes memory pictures cameras", advanced: "expert", about: "license version" };
    TABS.forEach(function (t) {
      add("Settings", "Settings: " + t.title, "", "preferences " + (TAB_WORDS[t.id] || ""), function () { openSettings(t.id); });
    });
    /* old tab names still find their new places */
    [["Browser", "browser", "browser.extension", "extension edge chrome firefox own signed-in"], ["Add-ons", "extensions", "extensions.list", "addons extensions plugin"], ["Alerts", "notifications", "notifications", "notifications notify push ntfy email in trigami"],
      ["Notifications", "notifications", "notifications", "alerts notify push ntfy email in trigami"]].forEach(function (x) {
      add("Settings", x[0], tabTitle(x[1]), x[3], function () { openSettings(x[1], x[2]); });
    });
    add("Settings", "Pair my phone", "Phone and alerts", "pair phone open on your phone qr code tailscale console scan", function () { openSettings("phone", "phone.console"); });
    [["Theme", "general", "general.theme", "dark light color appearance"], ["Text size", "general", "general.text_size", "font bigger smaller zoom"],
      ["Always show live work", "general", "general.startup", "open in the advanced view startup default simple live work details"],
      ["Local answer previews", "general", "general.previews", "local calculator conversions selected model"],
      ["Safety level (profile)", "safety", "safety.profile", "careful trusted risky questions"], ["Shell commands", "safety", "safety.shell", "terminal command allowlist"],
      ["Web access", "safety", "safety.web", "internet fetch pages"], ["Sending data to websites", "safety", "safety.web_methods", "post upload"],
      ["Local network access", "safety", "safety.local_network", "lan devices"], ["Don't ask before running commands, reading or changing files, or fetching pages", "safety", "safety.auto_allow", "automatic yes auto allow delete write"],
      ["Windows administrator privileges", "safety", "safety.windows_admin", "elevated admin uac"],
      ["Braveheart", "safety", "safety.braveheart", "no prompts yolo turn off questions"],
      ["Trust devices on my home network", "safety", "safety.home_trust", "trust home network lan wifi devices approve approval phone pair browser"],
      ["Launch when I sign in", "general", "general.autostart", "launch startup start sign in login boot automatically autostart windows"],
      ["Share my solutions with QuantLink", "memory", "memory.quantlink", "quantlink share solutions lessons privacy delete what i sent stop sharing"],
      ["PC sync", "memory", "memory.pcsync", "sync pcs computers skills lessons memory folder onedrive dropbox pro"],
      ["Use Wisdom", "memory", "memory.lessons.enabled", "wisdom lessons on off learn saved advice"],
      ["Lessons to keep", "memory", "memory.lessons.size_cap", "lessons wisdom keep how many archive limit cap"],
      ["Memory notes", "memory", "memory.notes", "memory notes remember add a note pin forget preferences saved"],
      ["Edit all notes as plain text", "memory", "memory.plain", "memory notes text project preferences edit"],
      ["Pictures and trusted cameras", "memory", "memory.pictures", "reference pictures photos cameras trusted frames look like"],
      ["Telegram", "phone", "phone.telegram", "bot approvals alerts phone message botfather"],
      ["Web push (phone or browser)", "phone", "notifications.webpush", "alerts notifications notify phone browser push"],
      ["In Trigami (messages when a run ends)", "phone", "notifications.inapp", "alerts notifications pop-up message toast run ends"],
      ["ntfy", "phone", "notifications.ntfy", "alerts notifications free app topic"],
      ["Email alerts", "phone", "notifications.email", "alerts notifications mail smtp from to address"],
      ["Lessons or skills wait for my OK (alert)", "phone", "notifications.approval_waiting", "alerts notifications approve approval waiting lessons skills"],
      ["Alert me on this device when an approval is waiting", "phone", "phone.console.notify", "alerts notifications approve approval waiting device browser"],
      ["Lessons and skills", "memory", "memory.lessons", "lessons skills wisdom approve approval approving auto draft"],
      ["Let Trigami approve its own lessons", "memory", "memory.lessons", "approve approval approving automatic auto lessons wisdom trust"],
      ["Allow approving lessons from other devices", "memory", "memory.lessons.remote_approve", "approve approval approving remote phone devices lessons wisdom"],
      ["Draft skills after multi-step tasks", "memory", "memory.lessons", "skills skill draft approve approval multi step tasks wisdom"],
      ["Memory", "memory", "memory", "remember notes preferences saved forget"],
      ["Command sandbox", "safety", "safety.sandbox", "os wall confine protect secrets"], ["Block network for commands", "safety", "safety.sandbox_network", "internet offline sandbox firewall"],
      ["Private mode and private words", "safety", "safety.private_mode", "privacy scrub hide names fallback"], ["Pause between milestones (long jobs)", "safety", "safety.job_checkins", "job checkin review continue wait"],
      ["Continue a paused job after minutes", "safety", "safety.job_checkin_minutes", "job checkin timer automatic"],
      ["Allow risky settings from another computer", "safety", "safety.remote_allow_auto", "remote lan tailscale auto allow network"],
      ["What it can do without asking (automatic yes)", "safety", "safety.risky", "danger risky auto allow skip questions"],
      ["Web browsing: off, look only or full", "safety", "safety.browse_level", "browser browse web click forms download internet edge chrome"],
      ["Pages the browser may load in one run", "safety", "safety.browse_page_cap", "browser browse page limit cap"],
      ["Search engine for browsing", "safety", "safety.browse_engine", "bing google duckduckgo browser search"],
      ["Show the Trigami browser window", "safety", "safety.browse_show_window", "browser window visible headed show"],
      ["The computer a project works on (this one or a network machine)", "projects", "projects.machine", "works on machine remote ssh folder project another computer"],
      ["Browser profile for a project (Trigami's own, or my Edge or Chrome)", "projects", "projects.browser", "browser profile edge chrome own logged in cookies"],
      ["Tools the sandbox may read", "safety", "safety.tool_folders", "programs python git node folders path run sandbox allow"],
      ["Share with my other computers", "models", "models.share", "share model serve lend host pair code"],
      ["Use a model on another computer", "models", "models.pair", "pair code remote shared borrow weak pc"],
      ["Idle shutdown", "models", "share.idle", "share stop model idle minutes unload"],
      ["Track run outcomes", "advanced", "advanced.outcomes", "review mistakes tracking model results retries corrections logs"],
      ["Keep full logs", "advanced", "advanced.full_logs", "full logs keep what the model asked searched fallback questions answers privacy log"],
      ["Test long-conversation recall", "advanced", "advanced.probe_recall", "probe recall memory far back long conversation"],
      ["Ask before commands that change folders", "safety", "safety.ask_on_folder_change", "cd folder caution"],
      ["Approvals in Telegram", "phone", "phone.telegram", "bot approve questions message"], ["Use Trigami from my phone", "phone", "phone", "qr code tailscale console pair"],
      ["Tool servers (MCP)", "connections", "connections.servers", "mcp plugin server tools connect"], ["Popular tool servers", "connections", "connections.add", "mcp popular catalog github filesystem files add install server"], ["Paste a tool server", "connections", "connections.add", "mcp paste readme json claude desktop vscode cursor import add"], ["Use Trigami as a worker for Claude or Codex", "connections", "connections.worker", "mcp worker delegate claude code codex"],
      ["Extensions", "extensions", "extensions.list", "plugin theme add on install"],
      ["License", "license", "license.status", "pro buy key trial activate update purchase"],
      ["Let big jobs grow", "advanced", "advanced.grow_jobs", "grow on off keep going progress local model limit steps job budget bigger"],
      ["Most steps per run", "advanced", "advanced.max_steps", "budget limit steps stop"], ["Trim long runs (percent)", "advanced", "advanced.compact_at", "compact context window memory shorten"],
      ["Seconds before a question counts as no", "advanced", "advanced.confirm_timeout_s", "timeout approval wait deny"],
      ["Who plans long jobs", "advanced", "advanced.job_planner", "job planner claude local milestones api key"],
      ["Install new tools for", "advanced", "advanced.install_scope", "install tools just me everyone this pc administrator admin uac winget per user"],
      ["Admin helper", "advanced", "", "admin helper service install tools everyone this pc without prompt uac remove"],
      ["Prices and savings", "advanced", "", "usage cost dollars electricity compare"],
      ["Fallback model (Claude or ChatGPT)", "models", "models.fallback", "fallback stuck hand off claude chatgpt api key monthly cap spend limit"],
      ["Keyboard shortcuts", "about", "", "keys hotkeys"],
      ["Allowed folders", "projects", "projects.roots", "read write access roots"],
      ["Expert settings (steps, trimming, timeouts)", "advanced", "", "max steps compact timeout recall"],
      ["Version and build number", "about", "", "about product"]].forEach(function (x) {
      add("Settings", x[0], tabTitle(x[1]) || (x[1] === "projects" ? "Projects" : x[1][0].toUpperCase() + x[1].slice(1)), x[3], function () { openSettings(x[1], x[2] || undefined); });
    });
    if (reasoningOf(S.st, pickedModel())) {
      add("Settings", "Reasoning level", "Chat", "thinking think budget effort slow fast low medium high", function () { showReasoningPicker(); });
    }
    add("Settings", "Add a model", "Models", "new server endpoint ollama lm studio llama.cpp openai anthropic api key cloud", function () { showScreen("models"); });
    add("Commands", "Eyes: watch my screen and coach me", "", "eyes screen watch coach look pause", function () { var b = $("#btn-eyes"); if (b) b.click(); });
    add("Commands", "Setup checklist", "", "welcome first steps getting started begin new user", function () { goToSteps(); });

    (S.helpPages || []).forEach(function (p) {
      add("Help", "Help: " + (p.title || p.slug), "", "guide docs", function () { openHelp(p.slug); });
    });
    return items;
  }

  function paletteMatch(items, q) {
    q = q.trim().toLowerCase();
    if (!q) return items;
    var toks = q.split(/\s+/);
    var scored = [];
    items.forEach(function (it, idx) {
      var label = it.label.toLowerCase();
      if (!toks.every(function (t) { return it.keys.indexOf(t) >= 0; })) return;
      var score = label.indexOf(q) === 0 ? 0 : label.indexOf(q) > 0 ? 1 : 2;
      scored.push({ it: it, score: score, idx: idx });
    });
    scored.sort(function (a, b) { return a.score - b.score || a.idx - b.idx; });
    return scored.map(function (x) { return x.it; });
  }

  /* The search field in the top bar (topsearch.js): results drop down under it, no popup. Ctrl+K focuses it. */
  var topSearch = null;
  function focusSearch() {
    if (dialogs.length) return;   /* never over a question, the settings of another window, or help */
    if (topSearch) { setPhoneSearch(true); topSearch.focus(); }
  }
  /* build 62: on a phone the search field hides behind a magnifier button and opens on its own row; on a wide screen it is always shown. */
  function setPhoneSearch(open) {
    var box = $("#topsearch"), btn = $("#topsearch-btn");
    if (!box || !btn) return;
    document.body.setAttribute("data-search", open ? "open" : "closed");
    btn.setAttribute("aria-expanded", open ? "true" : "false");
  }
  function initSearch() {
    var input = $("#top-search"), list = $("#top-search-list");
    if (!input || !list || !window.TrigamiTopSearch) return;
    topSearch = window.TrigamiTopSearch.create({
      input: input, list: list, doc: document,
      items: function () { return paletteItems(); },
      match: function (items, q) {
        var matches = paletteMatch(items, q), answer = localAnswer(q);
        if (answer) matches.unshift({ group: answer.label, label: answer.value, hint: "Copy", local: true,
          run: function () { copyToClipboard(answer.value); } });
        return matches;
      },
      run: function (it) { it.run(); }
    });
    var sbtn = $("#topsearch-btn");
    if (sbtn) {
      sbtn.addEventListener("mousedown", function (e) { e.preventDefault(); });
      sbtn.addEventListener("click", function () {
        if (document.body.getAttribute("data-search") === "open") { topSearch.close(); input.value = ""; setPhoneSearch(false); return; }
        setPhoneSearch(true); topSearch.focus();
      });
      input.addEventListener("blur", function () { setTimeout(function () { if (!input.value) setPhoneSearch(false); }, 0); });
    }
    input.addEventListener("focus", function () {
      prefetchPolicy();
      if (!S.helpPages) helpList().then(function () { if (topSearch) topSearch.redraw(); }).catch(function () { /* help is optional here */ });
    });
  }

  /* ================= welcome and setup checklist (docs/NEW_USER_WALK.md) ================= */
  /* The checklist reads TrigamiWelcome.steps(), so the window, the empty chat and the tests agree. `after`
     runs when a step changes the state without leaving the screen; `leave` runs before a button opens another screen. */
  /* launch build (T4): firstrun.js opens Models, reports a model it added, and posts with this page's token */
  function initFirstRun() {
    var FR = window.TrigamiFirstRun;
    if (!FR) return;
    FR.openModels = function () { showScreen("models"); };
    FR.onModelAdded = function () { refreshState().catch(function () {}); };
    FR.fetchJson = function (url, opts) {
      opts = opts || {};
      var headers = {}, k;
      for (k in (opts.headers || {})) headers[k] = opts.headers[k];
      headers.Accept = "application/json";
      if (opts.method && opts.method !== "GET") headers["X-Trigami-Token"] = TOKEN;
      return fetch(url, { method: opts.method || "GET", headers: headers, body: opts.body, credentials: "same-origin" }).then(function (r) {
        return r.json().then(function (b) { return { status: r.status, body: b }; }, function () { return { status: r.status, body: {} }; });
      });
    };
  }

  function setupChecklist(after, leave) {
    var host = h("div", { cls: "checklist-host" });
    function go(fn) { if (leave) leave(); fn(); }
    function check(name) {
      function done(ok) { markHealth(name, ok); draw(); if (after) after(); }
      return api("POST", "/api/models/" + encodeURIComponent(name) + "/test", { confirmed: false }).then(function (r) {
        if (!r.needs_confirm) { done(!!r.ok); return; }
        return askConfirm({ title: "Check that " + name + " answers?", message: r.warning || "This sends one very short question to the model.", confirmLabel: "Check it" }).then(function (yes) {
          if (!yes) return;
          return api("POST", "/api/models/" + encodeURIComponent(name) + "/test", { confirmed: true }).then(function (res) {
            toast(res.ok ? "It answers" : "It did not answer: " + (res.detail || "no reply"), !res.ok);
            done(!!res.ok);
          });
        });
      }).catch(fail);
    }
    var ACTIONS = {
      find: function () { go(function () { showScreen("models", { view: "find" }); }); },
      models: function () { go(function () { showScreen("models"); }); },
      projects: function () { go(function () { showScreen("projects"); }); },
      safety: function () { go(function () { openSettings("safety"); }); },
      test: function () {
        var st = S.st || {};
        if (st.model) { check(st.model); return; }
        var first = testableModel(st.models);
        if (!first) { toast("Pick a model in the box below first", true); return; }
        chooseModel(first.name, true).then(function (r) { if (!(r && r.canceled)) check(first.name); }).catch(function () {});
      }
    };
    /* launch build (T4, S1): "Look for a model already running on this PC?" under Connect a model while there is none (firstrun.js) */
    function welcomeSlot(it) {
      var FR = window.TrigamiFirstRun;
      if (it.id !== "model" || it.state !== "todo" || !FR || !FR.mountWelcome) return null;
      if (S.frSlot) return S.frSlot;   /* one card, kept across redraws, so a state refresh does not reset what the person was doing */
      var slot = h("div", { cls: "firstrun-slot" });
      try { FR.mountWelcome(slot); } catch (e) { return null; }
      S.frSlot = slot;
      return slot;
    }
    function draw() {
      clear(host);
      var W = window.TrigamiWelcome.steps(S.st, S.health);
      var ol = h("ol", { cls: "checklist" });
      W.items.forEach(function (it, i) {
        var mark = it.state === "done" ? "Done" : it.state === "warn" ? "Check this" : "To do";
        ol.appendChild(h("li", { cls: "check-item " + it.state, attrs: { "data-step": it.id, "data-state": it.state } },
          h("span", { cls: "check-mark", attrs: { "aria-hidden": "true" }, text: it.state === "done" ? "✓" : it.state === "warn" ? "!" : String(i + 1) }),
          h("div", { cls: "check-body" },
            h("div", { cls: "check-title" }, h("strong", { text: it.title }), h("span", { cls: "sr-only", text: ": " + mark })),
            h("p", { cls: "hint", text: it.text }),
            h("button", { type: "button", cls: "btn small" + (it.state === "done" ? "" : it.state === "warn" ? "" : " primary"), text: it.button, on: { click: ACTIONS[it.action] } }),
            welcomeSlot(it))));
      });
      host.appendChild(ol);
      if (W.ready) {
        host.appendChild(h("div", { cls: "check-try" }, h("strong", { text: "Try it" }),
          h("p", { cls: "hint", text: "This only fills the box below. Nothing runs until you press Send." }),
          h("button", { type: "button", cls: "btn primary small", text: "Fill in a first task", on: { click: function () {
            if (leave) leave();
            showScreen("chat");
            var ta = $("#task-input"); if (ta.value.trim()) { ta.focus(); return; } ta.value = W.tryTask; autosize(); ta.focus(); ta.setSelectionRange(ta.value.length, ta.value.length);
          } } })));
      }
    }
    draw();
    host.redraw = draw;
    return host;
  }

  function openWelcome() {
    var rec;
    var list = setupChecklist(null, function () { closeDialog(rec); });
    S.welcomeRedraw = list.redraw;
    var body = h("div", null, h("p", { text: "Three quick steps and you are ready. Each button opens the right screen. This list is also on the empty chat until every step is done and your first task has finished." }), list);
    var foot = h("div", { cls: "dialog-foot" }, h("button", { type: "button", cls: "btn", text: "Read the guide", on: { click: function () { closeDialog(rec); openHelp("getting-started"); } } }),
      h("button", { type: "button", cls: "btn primary", text: "Close", on: { click: function () { closeDialog(rec); } } }));
    rec = openDialog({ title: "Welcome to Trigami", body: body, foot: foot, cls: "narrow", onClose: function () { S.welcomeRedraw = null; api("PUT", "/api/ui", { tour_done: true }).catch(function () {}); } });
  }

  /* ================= help ================= */
  var SHORTCUTS = [
    ["Enter", "Send the task"], ["Shift+Enter", "Add a new line"], ["Esc", "Close a window, or cancel the run"], ["Y / N", "Allow or deny the question on screen"],
    ["Ctrl+,", "Open settings"], ["F1", "Open help"], ["Ctrl+Shift+A", "Switch between Simple and Advanced"], ["Ctrl+K", "Search screens, settings and commands"]
  ];

  function shortcutsTable() {
    var t = h("table", { cls: "shortcuts" });
    SHORTCUTS.forEach(function (s) {
      var keys = h("td");
      s[0].split(" ").forEach(function (k, i) { if (k === "/") keys.appendChild(document.createTextNode(" / ")); else keys.appendChild(h("kbd", { text: k })); });
      t.appendChild(h("tr", null, keys, h("td", { text: s[1] })));
    });
    return t;
  }

  function helpList() {
    if (S.helpPages) return Promise.resolve(S.helpPages);
    return api("GET", "/api/help").then(function (r) {
      var arr = Array.isArray(r) ? r : (r.pages || r.items || r.topics || []);
      arr = arr.slice().sort(function (a, b) { return (a.order || 0) - (b.order || 0); });
      S.helpPages = arr; return arr;
    });
  }
  function helpText(slug) {
    if (S.helpCache[slug] != null) return Promise.resolve(S.helpCache[slug]);
    return api("GET", "/api/help/pages/" + encodeURIComponent(slug)).then(function (r) {
      var t = typeof r === "string" ? r : String(pick(r, ["text", "markdown", "body", "content"]));
      S.helpCache[slug] = t; return t;
    });
  }

  var helpRec = null;
  function openHelp(slug) {
    if (helpRec) { showHelpPage(slug || "getting-started"); return; }
    var nav = h("nav", { cls: "help-nav", attrs: { "aria-label": "Help pages" } });
    var main = h("div", { cls: "help-main", attrs: { tabindex: "-1" } });
    var search = h("input", { type: "search", id: "help-search", placeholder: "Search help", attrs: { "aria-label": "Search help" } });
    var pageBtns = h("div");
    nav.appendChild(search);
    /* build 62: on a phone a "Topics" dropdown replaces the list of topic buttons (the list took the top 40 percent) */
    var topicSel = h("select", { id: "help-topics-select", attrs: { "aria-label": "Topics" } });
    topicSel.addEventListener("change", function () { showHelpPage(topicSel.value); });
    nav.appendChild(h("label", { cls: "help-topics" }, h("span", { text: "Topics" }), topicSel));
    nav.appendChild(pageBtns);
    var grid = h("div", { cls: "help-grid" }, nav, main);
    helpRec = openDialog({ title: "Help", grid: grid, body: null, onClose: function () { helpRec = null; }, focus: function () { return search; } });
    helpRec.nav = nav; helpRec.main = main; helpRec.search = search; helpRec.pageBtns = pageBtns; helpRec.topicSel = topicSel;
    var timer = null;
    search.addEventListener("input", function () {
      clearTimeout(timer);
      timer = setTimeout(function () { runHelpSearch(search.value); }, 150);
    });
    main.addEventListener("click", function (e) {
      var a = e.target.closest ? e.target.closest("a") : null;
      if (!a) return;
      var hp = a.getAttribute("data-help"), href = a.getAttribute("href") || "";
      if (hp) { e.preventDefault(); showHelpPage(hp); }
      else if (href.charAt(0) === "#") { e.preventDefault(); var t = main.querySelector("[id='" + href.slice(1).replace(/[^\w-]/g, "") + "']"); if (t) t.scrollIntoView(); }
    });
    helpList().then(function (pages) {
      pages.forEach(function (p) {
        helpRec.pageBtns.appendChild(h("button", { type: "button", text: p.title || p.slug, attrs: { "data-slug": p.slug }, on: { click: function () { showHelpPage(p.slug); } } }));
        helpRec.topicSel.appendChild(h("option", { value: p.slug, text: p.title || p.slug }));
      });
      helpRec.pageBtns.appendChild(h("button", { type: "button", text: "Keyboard shortcuts", attrs: { "data-slug": "@shortcuts" }, on: { click: function () { showHelpPage("@shortcuts"); } } }));
      helpRec.topicSel.appendChild(h("option", { value: "@shortcuts", text: "Keyboard shortcuts" }));
      showHelpPage(slug || (pages[0] && pages[0].slug) || "@shortcuts");
    }).catch(function (e) { main.appendChild(h("p", { cls: "status-bad", text: e.message })); });
  }

  function markHelpNav(slug) {
    if (!helpRec) return;
    if (helpRec.topicSel) { helpRec.topicSel.value = slug; if (helpRec.topicSel.value !== slug) helpRec.topicSel.selectedIndex = -1; }
    helpRec.pageBtns.querySelectorAll("button").forEach(function (b) {
      if (b.getAttribute("data-slug") === slug) b.setAttribute("aria-current", "true"); else b.removeAttribute("aria-current");
    });
  }

  function showHelpPage(slug) {
    if (!helpRec) return;
    var main = clear(helpRec.main);
    markHelpNav(slug);
    main.scrollTop = 0;
    if (slug === "@shortcuts") {
      main.appendChild(h("div", { cls: "md" }, h("h1", { text: "Keyboard shortcuts" }), shortcutsTable()));
      return;
    }
    main.appendChild(h("p", { cls: "hint", text: "Loading..." }));
    helpText(slug).then(function (t) {
      if (!helpRec) return;
      clear(main);
      var wrap = h("div", { cls: "md" });
      wrap.appendChild(window.SHHelp.render(t));
      main.appendChild(wrap);
    }).catch(function (e) { clear(main); main.appendChild(h("p", { cls: "status-bad", text: e.message })); });
  }

  function runHelpSearch(q) {
    if (!helpRec) return;
    q = q.trim();
    if (!q) { showHelpPage((S.helpPages && S.helpPages[0] && S.helpPages[0].slug) || "@shortcuts"); return; }
    helpList().then(function (pages) {
      return Promise.all(pages.map(function (p) { return helpText(p.slug).then(function (t) { return { slug: p.slug, title: p.title || p.slug, text: t }; }).catch(function () { return null; }); }));
    }).then(function (docs) {
      if (!helpRec) return;
      docs = docs.filter(Boolean);
      docs.push({ slug: "@shortcuts", title: "Keyboard shortcuts", text: SHORTCUTS.map(function (s) { return s[0] + " " + s[1]; }).join(". ") });
      var hits = window.SHHelp.search(docs, q);
      var main = clear(helpRec.main);
      markHelpNav("");
      main.appendChild(h("p", { cls: "hint", attrs: { "aria-live": "polite" }, text: hits.length ? hits.length + (hits.length === 1 ? " page matches" : " pages match") : "Nothing matches “" + clip(q, 60) + "”. Try fewer or simpler words." }));
      hits.forEach(function (hit) {
        main.appendChild(h("button", { type: "button", cls: "search-hit", on: { click: function () { showHelpPage(hit.slug); } } }, h("strong", { text: hit.title }), h("small", { text: hit.snippet })));
      });
    });
  }

  /* ================= build 69 (C1): the clean shell ================= */
  /* The layout choice is kept in this browser (the server's ui file takes only its own keys). Clean is the default. */
  var layoutSt = layoutStore((function () { try { return window.localStorage; } catch (e) { return null; } })());
  function currentLayout() { return layoutName(document.body.getAttribute("data-layout")); }
  function isPhoneWidth() { return !!(window.matchMedia && window.matchMedia("(max-width: 720px)").matches); }
  function applyLayout(name, save) {
    name = layoutName(name);
    document.body.setAttribute("data-layout", name);
    if (save) layoutSt.set(name);
    if (name === "clean") setChatTab("talk");   /* build 69 (C2): the Conversation / Steps and details switch belongs to Classic */
    closeComposerOpts(); closeHeaderMenu(); setNavMore(false);
    var cb = $("#btn-cancel");
    if (cb) cb.textContent = stopLabel(cb.getAttribute("data-force") === "1" ? "Force stop" : "Cancel run", name);
    renderComposerMenu();
    updateStatus();
  }
  function closeComposerOpts() {
    var o = $("#composer-opts"), b = $("#btn-more");
    if (o) o.removeAttribute("data-open");
    if (b) b.setAttribute("aria-expanded", "false");
  }
  function toggleComposerOpts() {
    var o = $("#composer-opts"), b = $("#btn-more");
    if (!o || !b) return;
    var open = o.getAttribute("data-open") !== "1";
    if (open) o.setAttribute("data-open", "1"); else o.removeAttribute("data-open");
    b.setAttribute("aria-expanded", open ? "true" : "false");
  }
  function setNavMore(open) {
    var m = $("#nav-more"), b = $("#nav-more-btn");
    if (!m || !b) return;
    if (open) m.setAttribute("data-open", "1"); else m.removeAttribute("data-open");
    b.setAttribute("aria-expanded", open ? "true" : "false");
  }
  function closeHeaderMenu() {
    var m = $("#hdr-menu"), b = $("#hdr-menu-btn");
    if (m) m.hidden = true;
    if (b) b.setAttribute("aria-expanded", "false");
  }
  function openSearchBox() { if (topSearch) { setPhoneSearch(true); topSearch.focus(); } }
  function headerMenuAction(id) {
    var click = function (sel) { var el = $(sel); if (el) el.click(); };
    ({
      eyes: function () { click("#btn-eyes"); },
      settings: function () { click("#btn-settings"); },
      help: function () { click("#btn-help"); },
      search: openSearchBox,
      project: function () { click("#project-pill"); },
      chats: function () { click("#btn-chats-phone"); },
      newchat: function () { click("#btn-newchat-phone"); },
      newproject: function () { click("#btn-newproject-phone"); },
      live: function () { if (currentLayout() === "clean") setPanel(true, true); else click("#chat-seg [data-chat-tab='live']"); }
    }[id] || function () {})();
  }
  function openHeaderMenu() {
    var m = $("#hdr-menu"), b = $("#hdr-menu-btn");
    if (!m || !b) return;
    clear(m);
    var items = headerMenuItems(isPhoneWidth(), { eyes: !!$("#btn-eyes"), live: S.screen === "chat" });
    items.forEach(function (it) {
      m.appendChild(h("button", { type: "button", text: it.label, attrs: { role: "menuitem" }, on: { click: function () { closeHeaderMenu(); headerMenuAction(it.id); } } }));
    });
    m.hidden = !items.length;
    b.setAttribute("aria-expanded", items.length ? "true" : "false");
  }
  function initClean() {
    applyLayout(layoutSt.get(), false);
    var more = $("#btn-more"), opts = $("#composer-opts");
    if (more) more.addEventListener("click", function (e) { e.stopPropagation(); toggleComposerOpts(); });
    document.addEventListener("click", function (e) {
      var t = e.target;
      /* a search result opens this menu and focuses a picker in it before its own click arrives here; any other click outside takes the focus away first */
      if (opts && opts.getAttribute("data-open") === "1" && t && t.closest && !t.closest("#composer-opts") && !t.closest("#btn-more") && !opts.contains(document.activeElement)) closeComposerOpts();
      var hm = $("#hdr-menu");
      if (hm && !hm.hidden && t && t.closest && !t.closest(".hdr-menu-wrap")) closeHeaderMenu();
      var nm = $("#nav-more");
      if (nm && nm.getAttribute("data-open") === "1" && isPhoneWidth() && t && t.closest && !t.closest("#nav")) setNavMore(false);
    });
    document.addEventListener("keydown", function (e) { if (e.key === "Escape") { closeComposerOpts(); closeHeaderMenu(); if (isPhoneWidth()) setNavMore(false); } });
    var hb = $("#hdr-menu-btn");
    if (hb) hb.addEventListener("click", function () { var hm = $("#hdr-menu"); if (hm && !hm.hidden) closeHeaderMenu(); else openHeaderMenu(); });
    var nb = $("#nav-more-btn");
    if (nb) nb.addEventListener("click", function () { setNavMore(nb.getAttribute("aria-expanded") !== "true"); });
    var hmod = $("#hdr-model");
    if (hmod) hmod.addEventListener("click", function () { showScreen("models"); });
    var oq = $("#opt-queue");
    if (oq) oq.addEventListener("click", function () { closeComposerOpts(); send(); });
    var hint = $("#btn-hint");
    if (hint) hint.addEventListener("click", closeComposerOpts);
    $("#composer").addEventListener("submit", closeComposerOpts);
    if (!document.body.hasAttribute("data-bh")) document.body.setAttribute("data-bh", "0");
  }

  /* ================= build 69 (C2): the side panel and its headings ================= */
  var panelSt = panelStore((function () { try { return window.localStorage; } catch (e) { return null; } })());
  function panelIsOpen() { return document.body.getAttribute("data-panel") === "open"; }
  /* Open or close the panel. The choice is kept for this device, except on a phone, where the panel is a sheet that never opens by itself. */
  function setPanel(open, persist) {
    open = !!open;
    document.body.setAttribute("data-panel", open ? "open" : "closed");
    var b = $("#panel-btn");
    if (b) { b.setAttribute("aria-expanded", open ? "true" : "false"); b.setAttribute("aria-label", open ? "Close steps and details" : "Open steps and details"); }
    if (persist && !isPhoneWidth()) panelSt.setOpen("live", open);
    if (open) { var pc = $("#panel-close"); if (pc && isPhoneWidth()) pc.focus(); }
    else if (persist && b && isPhoneWidth()) b.focus();
    followScroll();
  }
  function setSection(id, open, persist) {
    var sec = document.querySelector('.psec[data-sec="' + id + '"]');
    if (!sec) return;
    var btn = sec.querySelector(".psec-btn"), body = sec.querySelector(".psec-body");
    if (!btn || !body) return;
    open = setSectionState(btn, body, open);
    if (persist) panelSt.setSec(id, open);
    if (id === "tools" || id === "tuning") {   /* the existing folds fill themselves when they open */
      var d = $(id === "tools" ? "#tools-fold" : "#details-fold");
      if (d) d.open = open;
    }
    if (id === "steps" && open) followScroll();
  }
  function initPanels() {
    panelSections().forEach(function (s) {
      var sec = document.querySelector('.psec[data-sec="' + s.id + '"]');
      var btn = sec && sec.querySelector(".psec-btn");
      if (!btn) return;
      btn.addEventListener("click", function () { setSection(s.id, btn.getAttribute("aria-expanded") !== "true", true); });
      setSection(s.id, panelSt.secOpen(s.id), false);
    });
    var pb = $("#panel-btn");
    if (pb) pb.addEventListener("click", function () { setPanel(!panelIsOpen(), true); });
    var pc = $("#panel-close");
    if (pc) pc.addEventListener("click", function () { setPanel(false, true); });
    var nc = $("#next-run-change");
    if (nc) nc.addEventListener("click", function () { if (isPhoneWidth()) setPanel(false, false); toggleComposerOpts(); });
    document.addEventListener("keydown", function (e) { if (e.key === "Escape" && isPhoneWidth() && panelIsOpen() && !dialogs.length) setPanel(false, true); });
    setPanel(!isPhoneWidth() && panelSt.isOpen("live"), false);
  }

  /* ================= wiring ================= */
  function init() {
    $("#run-return").addEventListener("click", showRunChat);
    setRunState("idle");
    showScreen("chat", { quiet: true });
    showEmpty();

    initModelPicker();     /* build 46: the picker chooses the model for the next messages; the Models screen still sets the main model */
    initPictures();
    renderComposerMenu();
    initClean();           /* build 69 (C1): the clean shell's menus, then the saved layout */
    initPanels();          /* build 69 (C2): the side panel, closed until opened, and its headings */
    initCameraBar();
    $("#reasoning-select").addEventListener("change", function (e) { chooseReasoning(pickedModel(), e.target.value); });
    $("#adv-toggle").addEventListener("click", function () { setView(!isAdvanced(), true); });
    $("#btn-settings").addEventListener("click", function () { openSettings(); });
    $("#btn-help").addEventListener("click", function () { openHelp(); });
    initSearch();
    initLive();
    initFirstRun();
    $("#status").addEventListener("click", function () { showScreen("models"); });
    $("#skip-link").addEventListener("click", function (e) { e.preventDefault(); showScreen("chat", { quiet: true }); $("#chat-log").focus(); });
    $("#tuning-details").addEventListener("click", function () { openDetails(); });
    $("#details-fold").addEventListener("toggle", function () { if ($("#details-fold").open) fillDetails($("#details-body")); });
    $("#local-copy").addEventListener("click", function () {
      var answer = updatePreview();
      if (answer) copyToClipboard(answer.value);
    });
    $("#task-input").addEventListener("input", autosize);
    $("#task-input").addEventListener("input", function () { wakeEarly("typing"); });   /* build 61 */
    document.addEventListener("visibilitychange", function () { if (document.visibilityState === "visible") wakeEarly("open"); });
    $("#composer").addEventListener("submit", function (e) { e.preventDefault(); send(); });
    $("#btn-cancel").addEventListener("click", cancelRun);
    $("#task-input").addEventListener("keydown", function (e) {   /* launch build (S3): Enter sends, Shift+Enter adds a line (offers.js enterSends) */
      var touchOnly = !!(window.matchMedia && window.matchMedia("(hover: none) and (pointer: coarse)").matches);
      var sends = window.TrigamiOffers ? window.TrigamiOffers.enterSends(e, touchOnly) : (e.key === "Enter" && (e.ctrlKey || e.metaKey));
      if (sends) { e.preventDefault(); send(); }
    });
    document.querySelectorAll("#nav .nav-item").forEach(function (b) {
      b.addEventListener("click", function () {
        var id = b.getAttribute("data-screen");
        showScreen(id, id === "projects" ? { view: "list" } : undefined);
      });
    });
    function startNewChat() { return newChat().then(function () { showScreen("chat", { quiet: true }); $("#task-input").focus(); }).catch(function () {}); }
    $("#firstrun-go").addEventListener("click", goToSteps);
    $("#firstrun-hide").addEventListener("click", function () {
      S.firstRun = false; firstRunBar(false);
      api("PUT", "/api/ui", { tour_done: true }).catch(function () {});
      var b = $("#task-input"); if (b) b.focus();
    });
    $("#btn-newchat").addEventListener("click", startNewChat);
    $("#btn-newchat-phone").addEventListener("click", startNewChat);
    $("#btn-newproject").addEventListener("click", function () { quickNewProject(""); });
    $("#btn-newproject-phone").addEventListener("click", function () { quickNewProject(""); });
    $("#btn-chats-phone").addEventListener("click", openChatsDialog);
    $("#project-pill").addEventListener("click", function () { if (S.projectId) openProject(S.projectId); else showScreen("projects", { view: "list" }); });
    $("#chat-rename").addEventListener("click", function () { var c = { id: S.chatId, title: S.chatTitle }; if (c.id) renameChatDialog(c, loadRecents); });
    $("#chat-delete").addEventListener("click", function () { var c = { id: S.chatId, title: S.chatTitle }; if (c.id) deleteChat(c); });
    document.querySelectorAll("#chat-seg .seg-btn").forEach(function (b) { b.addEventListener("click", function () { setChatTab(b.getAttribute("data-chat-tab")); }); });
    /* only the #advanced hash changes the view; any other hash (such as the skip link) is left alone */
    window.addEventListener("hashchange", function () {
      if (location.hash === "#advanced") setView(true, true);
      else if (location.hash === "") setView(false, true);
      else openFromHash();
    });

    document.addEventListener("keydown", function (e) {
      var tag = (e.target && e.target.tagName) || "";
      var typing = tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT";
      var mod = e.ctrlKey || e.metaKey;
      if (e.key === "F1") { e.preventDefault(); openHelp(); return; }
      if (mod && e.key === ",") { e.preventDefault(); openSettings(); return; }
      if (mod && e.shiftKey && (e.key === "A" || e.key === "a")) { e.preventDefault(); if (currentLayout() === "clean") setPanel(!panelIsOpen(), true); else setView(!isAdvanced(), true); return; }
      if (mod && !e.shiftKey && (e.key === "k" || e.key === "K")) { e.preventDefault(); focusSearch(); return; }
      if (e.key === "Escape") {
        if (closeTips()) { e.preventDefault(); return; }
        var top = dialogs[dialogs.length - 1];
        if (top) { if (top.closable) { e.preventDefault(); closeDialog(top); } return; }
        if ((S.running || S.starting) && !typing) { e.preventDefault(); cancelRun(); }
        return;
      }
      if (!mod && !e.altKey && !typing && S.confirmDlg && dialogs[dialogs.length - 1] === S.confirmDlg) {
        var k = e.key.toLowerCase();
        if (k === "y" || k === "n") {
          e.preventDefault();
          var q = S.confirms[0]; if (!q) return;
          var card = S.confirmDlg.dlg.querySelector(".confirm");
          answer(q, k === "y", card._allow, card._deny);
        }
      }
    });

    if (window.TrigamiNotifyUI) window.TrigamiNotifyUI.init({ h: h, api: api, clear: clear, toast: toast, fail: fail, panel: panel, field: field, selectField: selectField,
      switchRow: switchRow, pageIntro: pageIntro, hintP: hintP, askConfirm: askConfirm, openSettings: openSettings, telegram: secPhone });
    if (window.TrigamiUsage) window.TrigamiUsage.init({ h: h, api: api, clear: clear, toast: toast, fail: fail, moreFold: moreFold, field: field });
    if (window.TrigamiEyes) window.TrigamiEyes.init({ h: h, api: api, clear: clear, toast: toast, fail: fail, askConfirm: askConfirm, modelLabel: modelLabel,
      camErrorText: camErrorText, camEvery: camEvery, camFrameBody: camFrameBody, camMin: CAM_MIN_EVERY, camDefault: CAM_DEFAULT_EVERY,
      setCamera: applyCamera, stopOnLeave: cameraStopOnLeave });
    if (window.TrigamiRig) window.TrigamiRig.init({
      h: h, api: api, clear: clear, toast: toast, fail: fail, openDialog: openDialog, closeDialog: closeDialog, askConfirm: askConfirm,
      pageIntro: pageIntro, moreFold: moreFold, openSettings: openSettings, refreshState: refreshState,
      go: function (view) { return showScreen("models", { view: view }); },
      openPanel: function (anchor) { return showScreen("models", { view: "models", anchor: anchor }); }
    });
    if (window.TrigamiAdmin) window.TrigamiAdmin.init({ h: h, clip: clip, addMsg: addMsg });
    if (window.TrigamiAdminHelper) window.TrigamiAdminHelper.init({ h: h, api: api, fail: fail, askConfirm: askConfirm });
    if (window.TrigamiBasalt) window.TrigamiBasalt.init({ h: h, api: api, clear: clear, fail: fail, askConfirm: askConfirm,
      go: function (view) { return showScreen("models", { view: view }); } });
    api("GET", "/api/state").then(function (st) {
      applyState(st);
      if (S.screen === "chat") wakeEarly("open");
      loadRecents();
      if (st.chat) api("GET", "/api/chats/" + encodeURIComponent(st.chat)).then(function (rec) { if (!S.msgCount) renderTranscript(rec); }).catch(function () {}).then(function () { S.chatReady = true; flushBacklog(); });
      else { S.chatReady = true; flushBacklog(); }
      if (location.hash === "#advanced" && !(st.ui && st.ui.advanced)) setView(true, true);
      openFromHash();
      connect();
    }).catch(function (e) { fail(e); connect(); });
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init); else init();
})();
