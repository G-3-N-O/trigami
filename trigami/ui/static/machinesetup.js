/* "Set up a machine" helper and the "turn machines on from other devices" switch (build 61, items 2 and 3).
   app.js hands this file its own small toolkit (api, h, field, ...) so the look matches the rest of the Machines screen.
   The helper never handles a password: the command it shows asks for one on the other machine. */
(function () {
  "use strict";

  var PRESETS = [["look", "Read only"], ["folders", "Read and write"], ["admin", "Administrator"]];

  /* The easy way, as a block the "Add a machine" dialog shows (build 63 preview). ctx.onChange reloads the list;
     ctx.close closes the dialog. */
  function helper(ctx) {
    var h = ctx.h, clear = ctx.clear, api = ctx.api;
    var box = h("div", { attrs: { "data-setting": "machines.setup" } });
    var out = h("div");
    var err = h("p", { cls: "status-bad", attrs: { role: "alert" }, hidden: true });

    function form() {
      clear(out);
      var name = h("input", { type: "text", id: "ms-name", autocomplete: "off", placeholder: "quant" });
      var address = h("input", { type: "text", id: "ms-address", autocomplete: "off", placeholder: "192.168.1.20 or mypc.local" });
      var account = h("input", { type: "text", id: "ms-account", autocomplete: "off", placeholder: "quant" });
      var os = ctx.selectField("That machine runs", "ms-os", [["windows", "Windows"], ["posix", "Mac or Linux"]], "windows");
      var create = ctx.switchRow("Create this account (you type its password on that machine)", false);
      var preset = ctx.selectField("Access", "ms-preset", PRESETS, "look");
      var roots = h("textarea", { id: "ms-roots", rows: 3, placeholder: "One full folder path per line, for example E:\\work" });
      var rootsField = ctx.field("Folders", roots, null, "The assistant's file tools work only inside these folders.");
      var scope = ctx.selectField("File access", "ms-scope", [["folders", "Selected folders"], ["whole", "Whole computer"]], "folders");
      var hint = h("p", { cls: "hint", attrs: { "aria-live": "polite" } });
      function sync() {
        var all = scope.control.value === "whole";
        rootsField.hidden = all;
        hint.textContent = (preset.control.value === "admin"
          ? "Running the setup command adds this account to the computer’s administrators. Trigami checks that access before enabling it. "
          : "") + (all ? "Includes every drive and folder this login can access, including personal files. " : "") +
          (all && preset.control.value === "look" ? "Shell commands and file writes are blocked." :
           "Folder limits apply to file tools. Commands run with the remote account’s rights.");
      }
      scope.control.addEventListener("change", sync);
      preset.control.addEventListener("change", sync); sync();
      var go = h("button", { type: "button", cls: "btn primary", id: "ms-go", text: "Make the command", on: { click: function () {
        go.disabled = true;
        api("POST", "/api/remote/setup", {
          name: name.value.trim(), address: address.value.trim(), account: account.value.trim(), os: os.control.value,
          new_account: create.control.checked, preset: preset.control.value, whole_machine: scope.control.value === "whole",
          roots: scope.control.value === "whole" ? [] : roots.value.split("\n").map(function (x) { return x.trim(); }).filter(Boolean)
        }).then(function (r) { err.hidden = true; result(r); }).catch(function (e) {
          err.textContent = (e && e.message) || "Something went wrong"; err.hidden = false; go.disabled = false;
        });
      } } });
      out.appendChild(h("p", { cls: "hint", text: "Trigami makes its own key for this one machine and gives you one command to paste on it. The command turns on its SSH server if needed, sets up the account and installs the key for that account only. No password is ever typed into Trigami." }));
      out.appendChild(h("div", { cls: "form-grid" },
        ctx.field("Name", name, null, "Lowercase letters, digits and dashes."), ctx.field("Address", address, null, "A name or IP address on your network."),
        os.node, ctx.field("Account", account, null, "A local account name on that machine. Built-in accounts (Administrator, root) are refused."),
        h("div", { cls: "field" }, create.node), preset.node, scope.node, rootsField));
      out.appendChild(hint);
      out.appendChild(err);
      out.appendChild(h("div", { cls: "row" }, go));
    }

    function result(r) {
      clear(out);
      var host = r.host;
      var status = h("span", { cls: "chip muted", text: "Waiting for the command" });
      var pre = h("pre", { cls: "code", id: "ms-command", text: r.command });
      var copy = h("button", { type: "button", cls: "btn", text: "Copy the command", on: { click: function () {
        var done = function () { ctx.toast("Copied. Paste it on the other machine."); };
        if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(r.command).then(done, function () { ctx.toast("Select the text and copy it by hand.", true); });
        else ctx.toast("Select the text and copy it by hand.", true);
      } } });
      var test = h("button", { type: "button", cls: "btn primary", id: "ms-test", text: "Test", on: { click: function () {
        test.disabled = true; test.textContent = "Testing...";
        ctx.test(host).then(function (res) {
          if (res && res.state === "ok") { status.className = "chip ok"; status.textContent = res.message || "Ready"; }
          else { status.className = "chip muted"; status.textContent = "Not trusted"; }
        }).catch(function (e) {
          status.className = "chip bad"; status.textContent = "Not ready";
          err.textContent = (e && e.message) || "Something went wrong"; err.hidden = false;
        }).then(function () { test.disabled = false; test.textContent = "Test"; });
      } } });
      var finish = h("button", { type: "button", cls: "btn", text: "Done", on: { click: function () { ctx.onChange(); if (ctx.close) ctx.close(); else form(); } } });
      out.appendChild(h("p", { text: r.where + " Steps: 1) paste it, 2) answer anything it asks (a password for a new account is typed there), 3) come back and press Test." }));
      out.appendChild(h("p", { cls: "hint", text: "The command is plain text, so you can read what it does before you run it. It is safe to paste again: a second run changes nothing. " + host.name + " stays off until you turn it on." }));
      out.appendChild(pre);
      err.hidden = true;
      out.appendChild(err);
      out.appendChild(h("div", { cls: "row" }, copy, test, status, finish));
    }

    box.appendChild(out);
    form();
    return box;
  }

  function panel(ctx) {
    var h = ctx.h, api = ctx.api;
    var wrap = h("div", { cls: "machine-setup" });

    /* ---- turning machines on from other devices (item 3) ---- */
    var sw = ctx.switchRow("Allow turning machines on from other devices", false, null, "machines.remote_enable");
    var swErr = h("p", { cls: "status-bad", attrs: { role: "alert" }, hidden: true });
    sw.control.disabled = true;
    api("GET", "/api/remote/settings").then(function (s) { sw.control.checked = !!s.allow_remote_enable; sw.control.disabled = false; }).catch(function () {});
    sw.control.addEventListener("change", function () {
      var want = sw.control.checked;
      api("PUT", "/api/remote/settings", { allow_remote_enable: want }).then(function (s) { sw.control.checked = !!s.allow_remote_enable; swErr.hidden = true; })
        .catch(function (e) { sw.control.checked = !want; swErr.textContent = (e && e.message) || "Something went wrong"; swErr.hidden = false; });
    });
    wrap.appendChild(h("div", { cls: "panel-sub" }, sw.node,
      h("p", { cls: "hint", text: "Off by default, and it can only be switched on from this computer's own screen. When it is on, turning a machine on from your phone or another PC also sends a question to your paired phone; the machine turns on only after you tap Approve there (it waits 2 minutes, then stays off). Turning a machine off is always allowed from anywhere." }), swErr));
    return wrap;
  }

  window.TrigamiMachineSetup = { panel: panel, helper: helper };
})();
