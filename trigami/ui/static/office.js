/* office.js: a plug-in script (build 72, 1.14.0). Settings > Safety > "Open with Office without asking". Everything the server sends reaches
   the page through textContent (the h() helper). Every call is at this computer's own screen only. */
(function (root) {
  "use strict";

  var RULES = [
    "Trigami asks you before it opens a Word, Excel or PowerPoint file with Office or LibreOffice to look at its pages, because a document can make that program reach out to the internet or another computer.",
    "It does not ask for a file the assistant made itself in this task, or for a file inside a folder you list here. Under Braveheart, the choice below decides. Outside Braveheart, Trigami always checks the file first, and a file that does not pass the check is never opened.",
    "Add only folders on this computer that hold files you trust, for example your own Documents\\Reports folder. A folder on another computer, a whole drive, your whole user folder and Trigami's own folders cannot be added."
  ];

  var MODES = [
    ["open_all", "Open all (default)"],
    ["scan_pass", "Open only files that pass the safety check"],
    ["ask", "Always ask"]
  ];
  var OPEN_ALL_NOTE = "A file from the internet could make Office contact a web address when it opens; macros stay off.";

  function render(body, ctx) {
    var h = ctx.h;
    var box = h("section", { cls: "panel", attrs: { "data-setting": "safety.office" } }, h("div", { cls: "panel-head" }, h("h2", { text: "Open with Office without asking" })));
    var info = h("div"), form = h("div");
    box.appendChild(info); box.appendChild(form);
    body.appendChild(box);

    function say(e) { ctx.toast((e && e.message) || "That did not work", true); }

    function paint(st) {
      info.textContent = ""; form.textContent = "";
      var ul = h("ul");
      RULES.forEach(function (t) { ul.appendChild(h("li", { text: t })); });
      info.appendChild(ul);
      var list = (st && st.folders) || [];
      if (!list.length) info.appendChild(h("p", { cls: "hint", text: "No folders yet: Trigami asks about every Word, Excel or PowerPoint file it did not make." }));
      list.forEach(function (f) {
        var row = h("div", { cls: "row" }, h("span", { text: f.path + (f.ok ? "" : " (not in use: " + f.why + ")") }),
          h("button", { type: "button", cls: "btn", text: "Remove", on: { click: function () {
            ctx.api("POST", "/api/office/trusted/remove", { path: f.path }).then(paint).catch(say);
          } } }));
        info.appendChild(row);
      });
      var cur = (st && st.mode) || "open_all";
      form.appendChild(h("p", { text: "Office files under Braveheart" }));
      MODES.forEach(function (m) {
        var r = h("input", { type: "radio" }); r.name = "office-braveheart-mode"; r.value = m[0]; r.checked = cur === m[0];
        r.addEventListener("change", function () {
          ctx.api("POST", "/api/office/mode", { mode: m[0] }).then(function (s) { ctx.toast("Saved."); paint(s); }).catch(say);
        });
        form.appendChild(h("label", { cls: "row" }, r, " " + m[1]));
      });
      if (cur === "open_all") form.appendChild(h("p", { cls: "hint", text: OPEN_ALL_NOTE }));
      var input = h("input", { type: "text", placeholder: "C:\\Users\\you\\Documents\\Reports" });
      form.appendChild(h("label", { cls: "field" }, h("span", { text: "Folder to trust" }), input));
      form.appendChild(h("div", { cls: "row" }, h("button", { type: "button", cls: "btn primary", text: "Add folder", on: { click: function () {
        ctx.api("POST", "/api/office/trusted/add", { path: input.value.trim() }).then(function (s) { ctx.toast("Added."); paint(s); }).catch(say);
      } } })));
    }

    ctx.api("GET", "/api/office/trusted").then(paint).catch(function () {
      info.appendChild(h("p", { cls: "hint", text: "This list can only be changed at this computer's own screen, or from a device on your home network when Settings > Safety > Trust devices on my home network is on." }));
    });
  }

  var api = { render: render, RULES: RULES, MODES: MODES, OPEN_ALL_NOTE: OPEN_ALL_NOTE };

  if (typeof window !== "undefined") {
    var T = root.Trigami = root.Trigami || {};
    ["settingsSections", "cardFooter", "composerMenu", "statusLine"].forEach(function (k) { if (!Array.isArray(T[k])) T[k] = []; });
    T.settingsSections.push({ tab: "safety", id: "office", render: render });
    root.TrigamiOffice = api;
  }
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})(typeof window !== "undefined" ? window : this);
