/* schedule.js: a plug-in script, loaded before app.js (build 69, package B1). Settings > Advanced > "Scheduled tasks".
   Plain words only. Everything that comes from the server reaches the page through textContent (the h() helper). */
(function (root) {
  "use strict";

  var KINDS = [["daily", "Every day"], ["weekdays", "Every weekday (Monday to Friday)"], ["weekly", "Every week"], ["every_hours", "Every few hours"], ["once", "Once"]];

  /* what the switch row says and why a control is grayed out */
  function reasonOff(view) {
    if (!view) return "";
    if (!view.local) return "Schedules can only be changed on the computer itself, not from a phone or another device.";
    if (view.run_active) return "A scheduled task is running right now. Wait until it is done to change schedules.";
    return "";
  }

  function statusLine(view) {
    var s = (view && view.settings) || {};
    if (!s.on) return "Off. Nothing runs by itself.";
    if (s.paused) return "On, but all schedules are paused.";
    return "On. " + (view.items || []).filter(function (i) { return !i.paused; }).length + " schedule(s) will run while Trigami is open.";
  }

  function whenBody(kind, f) {
    var w = { kind: kind };
    if (kind === "every_hours") w.hours = parseInt(f.hours, 10);
    else if (kind === "once") w.at = String(f.date || "").trim() + " " + String(f.time || "").trim();
    else { w.time = String(f.time || "").trim(); if (kind === "weekly") w.day = parseInt(f.day, 10); }
    return w;
  }

  function resultText(r) {
    if (!r || !r.text) return "Has not run yet.";
    return r.text + (r.at ? " (" + r.at + ")" : "");
  }

  function render(body, ctx) {
    var h = ctx.h;
    var box = h("section", { cls: "panel", attrs: { "data-setting": "advanced.schedules" } }, h("div", { cls: "panel-head" }, h("h2", { text: "Scheduled tasks" })));
    var info = h("div"), list = h("div"), form = h("div");
    box.appendChild(h("p", { cls: "hint", text: "A scheduled task is a task you write once and Trigami starts for you, on its own, at the times you choose. Each run opens its own chat and uses the same rules and the same approval questions as a task you type yourself. Schedules only run while Trigami is running. If it is closed at the time, the task runs once the next time you open it." }));
    box.appendChild(info); box.appendChild(list); box.appendChild(form);
    body.appendChild(box);
    var view = null;

    function reload() {
      return ctx.api("GET", "/api/schedules").then(function (v) { view = v; paint(); }).catch(function () { info.textContent = ""; info.appendChild(h("p", { cls: "hint", text: "Could not read the schedules." })); });
    }
    function act(method, path, data, okText) {
      return ctx.api(method, path, data).then(function () { if (okText) ctx.toast(okText); return reload(); })
        .catch(function (e) { ctx.toast((e && e.message) || "That did not work", true); return reload(); });
    }

    function paint() {
      info.textContent = ""; list.textContent = ""; form.textContent = "";
      var s = view.settings, why = reasonOff(view);
      info.appendChild(h("p", { text: statusLine(view) }));
      if (why) info.appendChild(h("p", { cls: "hint", text: why }));
      if (!s.on) {
        var ack = h("input", { type: "checkbox" });
        var turnOn = h("button", { type: "button", cls: "btn primary", text: "Turn schedules on", on: { click: function () { act("PUT", "/api/schedule-settings", { on: true, understood: true }, "Schedules are on"); } } });
        turnOn.disabled = true;
        ack.addEventListener("change", function () { turnOn.disabled = !ack.checked || !view.local; });
        info.appendChild(h("ol", {}, h("li", { text: "Read the notice below." }), h("li", { text: "Turn on the switch to say you understand it." }), h("li", { text: "Press Turn schedules on. Then add your first schedule." })));
        if (view.braveheart_warning) info.appendChild(h("p", { cls: "notice warn", text: view.braveheart_warning }));
        info.appendChild(h("p", { cls: "hint", text: "Without Braveheart, a question that nobody answers in time counts as No, so the task goes on without that step. You are only asked while Trigami is open." }));
        info.appendChild(h("label", { cls: "setting-row" }, ack, h("span", { text: " I understand that a scheduled task runs the way a task I type would." })));
        info.appendChild(h("div", { cls: "row" }, turnOn));
        if (!view.local) info.appendChild(h("p", { cls: "hint", text: "Turning this on only works at the computer itself." }));
        return;
      }
      var pause = h("input", { type: "checkbox" }); pause.checked = !!s.paused; pause.disabled = !!why;
      pause.addEventListener("change", function () { act("PUT", "/api/schedule-settings", { paused: pause.checked }); });
      info.appendChild(h("div", { cls: "setting-row" }, h("span", { cls: "lab", text: "Pause all schedules" }), h("label", { cls: "switch" }, pause, h("span", { cls: "track" }), h("span", { cls: "sr-only", text: "Pause all schedules" }))));
      var model = h("input", { type: "checkbox" }); model.checked = !!s.model_may_add; model.disabled = !!why;
      model.addEventListener("change", function () { act("PUT", "/api/schedule-settings", { model_may_add: model.checked }); });
      info.appendChild(h("div", { cls: "setting-row" }, h("span", { cls: "lab", text: "Let Trigami suggest schedules" }), h("label", { cls: "switch" }, model, h("span", { cls: "track" }), h("span", { cls: "sr-only", text: "Let Trigami suggest schedules" }))));
      info.appendChild(h("p", { cls: "hint", text: "Off by default. When on, Trigami may add a schedule while it works for you, but it is saved paused. It only starts running after you read it and resume it here. A task that a schedule started can never add, change or delete schedules." }));
      if (view.braveheart_warning) info.appendChild(h("p", { cls: "notice warn", text: view.braveheart_warning }));
      var off = h("button", { type: "button", cls: "btn", text: "Turn schedules off", on: { click: function () { act("PUT", "/api/schedule-settings", { on: false }, "Schedules are off"); } } });
      off.disabled = !!why;
      info.appendChild(h("div", { cls: "row" }, off));

      var rows = view.items || [];
      if (!rows.length) list.appendChild(h("p", { cls: "hint", text: "No schedules yet." }));
      rows.forEach(function (it) {
        var run = h("button", { type: "button", cls: "btn small", text: "Run now", on: { click: function () { act("POST", "/api/schedules/" + encodeURIComponent(it.id) + "/run", {}, "Started"); } } });
        var tog = h("button", { type: "button", cls: "btn small", text: it.paused ? "Resume" : "Pause", on: { click: function () { act("PUT", "/api/schedules/" + encodeURIComponent(it.id), { paused: !it.paused }); } } });
        var del = h("button", { type: "button", cls: "btn small", text: "Delete", on: { click: function () { act("DELETE", "/api/schedules/" + encodeURIComponent(it.id), null, "Deleted"); } } });
        [run, tog, del].forEach(function (b) { b.disabled = !!why; });
        var made = it.by === "model" ? " Trigami suggested this one." : "";
        list.appendChild(h("div", { cls: "setting-row", attrs: { "data-schedule": it.id } },
          h("span", { cls: "lab" }, h("strong", { text: it.name }), h("span", { cls: "hint", text: " " + it.when_text + (it.paused ? ". Paused." : ". Next: " + (it.next_run || "none") + ".") + made }),
            h("span", { cls: "hint", text: " Last: " + resultText(it.last_result) })), run, tog, del));
      });

      /* the add form */
      var name = h("input", { type: "text", attrs: { placeholder: "Name, for example Morning summary", "aria-label": "Name" } });
      var task = h("textarea", { attrs: { rows: "3", placeholder: "The task, as you would type it in a chat", "aria-label": "Task" } });
      var kind = h("select", { attrs: { "aria-label": "How often" } }); KINDS.forEach(function (k) { kind.appendChild(h("option", { text: k[1], attrs: { value: k[0] } })); });
      var time = h("input", { type: "text", value: "09:00", attrs: { "aria-label": "Time of day, 24-hour", size: "6" } });
      var day = h("select", { attrs: { "aria-label": "Day of the week" } }); (view.days || []).forEach(function (d, i) { day.appendChild(h("option", { text: d, attrs: { value: String(i) } })); });
      var hours = h("input", { type: "number", value: "6", attrs: { min: "1", max: "168", "aria-label": "Every how many hours" } });
      var date = h("input", { type: "text", attrs: { placeholder: "2026-12-01", "aria-label": "Date", size: "11" } });
      var parts = h("div", { cls: "row" });
      function parts2() {
        parts.textContent = ""; var k = kind.value;
        if (k === "weekly") parts.appendChild(day);
        if (k === "once") parts.appendChild(date);
        if (k === "every_hours") parts.appendChild(h("span", { text: "Every " })), parts.appendChild(hours), parts.appendChild(h("span", { text: " hours" }));
        else { parts.appendChild(h("span", { text: " at " })); parts.appendChild(time); parts.appendChild(h("span", { cls: "hint", text: " (24-hour, like 17:30)" })); }
      }
      kind.addEventListener("change", parts2); parts2();
      var add = h("button", { type: "button", cls: "btn primary", text: "Add schedule", on: { click: function () {
        act("POST", "/api/schedules", { name: name.value, task: task.value, when: whenBody(kind.value, { time: time.value, day: day.value, hours: hours.value, date: date.value }) }, "Schedule added")
          .then(function () { name.value = ""; task.value = ""; });
      } } });
      [name, task, kind, time, day, hours, date, add].forEach(function (c) { c.disabled = !!why; });
      form.appendChild(h("h3", { text: "Add a schedule" }));
      form.appendChild(h("ol", {}, h("li", { text: "Give it a name." }), h("li", { text: "Write the task." }), h("li", { text: "Choose when it runs, then press Add schedule." })));
      form.appendChild(name); form.appendChild(task); form.appendChild(kind); form.appendChild(parts); form.appendChild(h("div", { cls: "row" }, add));
      if (why) form.appendChild(h("p", { cls: "hint", text: why }));
    }
    reload();
  }

  var api = { reasonOff: reasonOff, statusLine: statusLine, whenBody: whenBody, resultText: resultText, render: render, KINDS: KINDS };

  if (typeof window !== "undefined") {
    var T = root.Trigami = root.Trigami || {};
    ["settingsSections", "cardFooter", "composerMenu", "statusLine"].forEach(function (k) { if (!Array.isArray(T[k])) T[k] = []; });
    T.settingsSections.push({ tab: "advanced", id: "schedule", render: render });
    root.TrigamiSchedule = api;
  }
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})(typeof window !== "undefined" ? window : this);
