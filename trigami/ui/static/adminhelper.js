/* Trigami GUI: the "Admin helper" row in Settings, Advanced (build 38a, item 4d).
   Loaded before app.js, which calls TrigamiAdminHelper.init(helpers) and appends TrigamiAdminHelper.row() under
   "Install new tools for". Same rules as app.js: text only through textContent (the h() helper), no style attributes.
   The server decides everything (/api/adminhelper); this file shows the status and posts Install or Remove after the
   person confirmed. Installing or removing opens one Windows prompt on this PC's screen. */
(function (root) {
  "use strict";
  var C = null;
  var timer = null;

  var LABEL = "Admin helper";
  var HINT = "Lets Trigami install a short list of tools for everyone on this PC after you click, without a Windows prompt each time. Installing or removing it asks Windows once.";

  function init(helpers) { C = helpers; }

  function stateText(r) {
    if (!r.supported) return "Windows only.";
    if (r.busy === "install") return "Installing. Answer the Windows prompt on this PC's screen.";
    if (r.busy === "remove") return "Removing. Answer the Windows prompt on this PC's screen.";
    var s = r.status || {};
    if (!s.installed && r.pro === false) return r.pro_message || "The admin helper is a Pro feature. See Settings > About.";
    if (!s.installed) return r.available ? "Not installed." : "Not installed. This copy of Trigami does not include the helper program.";
    if (!s.running) return "Installed" + (s.version ? " (version " + s.version + ")" : "") + ", but not running.";
    if (!s.mine) return "Installed for another Windows account. Remove it, then install it again for this account.";
    return "Installed and ready" + (s.version ? " (version " + s.version + ")" : "") + ".";
  }

  function row() {
    var box = C.h("div", { cls: "field", attrs: { "data-adminhelper": "1" } });
    var status = C.h("p", { cls: "hint", text: "Checking..." });
    var last = C.h("p", { cls: "hint" });
    var btn = C.h("button", { type: "button", cls: "btn", text: "Install" });
    box.appendChild(C.h("h4", { cls: "sub-h", text: LABEL }));   /* build 76: a sub-heading with space above it */
    box.appendChild(C.h("div", { cls: "row" }, btn));
    box.appendChild(status);
    box.appendChild(last);
    box.appendChild(C.h("p", { cls: "hint", text: HINT }));
    var mode = "install";

    function paint(r) {
      status.textContent = stateText(r);
      var s = r.status || {};
      mode = s.installed ? "remove" : "install";
      btn.textContent = mode === "install" ? "Install" : "Remove";
      btn.disabled = !r.supported || !!r.busy || (mode === "install" && !r.available);
      last.textContent = r.last && !r.busy ? (r.last.ok ? "" : "Not done: " + r.last.message) : "";
      if (r.busy) schedule(); else if (timer) { clearTimeout(timer); timer = null; }
    }
    function schedule() {
      if (timer) clearTimeout(timer);
      timer = setTimeout(refresh, 1500);
    }
    function refresh(first) {
      timer = null;
      if (!first && !box.isConnected) return;  /* the screen was closed: stop polling (the first call runs before the row is attached) */
      return C.api("GET", "/api/adminhelper").then(paint).catch(function (e) { status.textContent = e.message; });
    }
    btn.addEventListener("click", function () {
      var install = mode === "install";
      C.askConfirm({
        title: install ? "Install the admin helper?" : "Remove the admin helper?",
        message: install
          ? "Windows will ask for administrator approval once. After that, Trigami can install a short, fixed list of tools (the .NET SDK, Node.js, Git and Inno Setup) for everyone on this PC when you click Install with the admin helper on a card. Each installer is downloaded from its official site and checked against a saved fingerprint and its signature first. You can remove the helper here at any time."
          : "Windows will ask for administrator approval once. This stops and deletes the helper. Tools it already installed stay.",
        confirmLabel: "Continue"
      }).then(function (ok) {
        if (!ok) return;
        btn.disabled = true;
        C.api("POST", "/api/adminhelper/" + mode, { confirmed: true }).then(function () { return refresh(true); }).catch(function (e) { C.fail(e); refresh(); });
      });
    });
    refresh(true);
    return box;
  }

  var api = { init: init, row: row, stateText: stateText, LABEL: LABEL, HINT: HINT };
  root.TrigamiAdminHelper = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;  /* node tests */
})(typeof window !== "undefined" ? window : this);
