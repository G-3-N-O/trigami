/* graph.js: a plug-in script (build 72, feature D). Settings > Connections > "Microsoft 365 (OneDrive, SharePoint, Excel)".
   Off until the person signs in. Everything the server sends reaches the page through textContent (the h() helper). Every call is at
   this computer's own screen only. The page never receives a token or the device code: only the short user code to type at Microsoft. */
(function (root) {
  "use strict";

  var RULES = [
    "It is off until you type your own app registration's client ID here and sign in. Trigami ships no client ID.",
    "You sign in on Microsoft's own page with a short code. Trigami never sees your password; the sign-in is kept in this computer's secure store (Windows Credential Manager), never in a file.",
    "The assistant can read files, folders and Excel cells you can open. It can write only inside the one folder you choose below.",
    "Whether a write asks you first depends on the safety profile: the normal profile asks for every write; the trusted-machine profile and Braveheart do not ask for a write inside that folder. In every profile it asks after the assistant has read a page in your own browser.",
    "There is no delete, move or rename tool. The one share tool makes a link for people in your organization, and always asks you first.",
    "Mail, calendar and Teams are off until you turn each on below. The assistant never sends, replies, forwards, invites, cancels or posts without showing you the full text and getting your OK, in every safety profile. While Braveheart is on it does not do them at all. There are no inbox rules, auto-replies or mailbox settings.",
    "What it reads from your mail, calendar and Teams is other people's text. Trigami labels it as data, and nothing written in it can send anything.",
    "What it reads from Microsoft 365 goes to the model you are using, like a file the assistant reads: with a cloud model it is sent to that cloud. Private mode, the helper-model fallback and the advisor treat it exactly like the content of any other file the assistant reads.",
    "Why the permissions end in .All: Microsoft names files other people shared with you, and SharePoint libraries, only under Files.Read.All (or Files.ReadWrite.All once you pick a write folder). Trigami asks for the narrowest set your settings need, and it can never open anything your own account cannot. A personal Microsoft account can grant the same permissions."
  ];

  /* build 76: the shared Copy helper (copy.js, loaded first in the page; required directly under node) */
  function copier() { return (typeof module !== "undefined" && module.exports && typeof require === "function") ? require("./copy.js") : root.TrigamiCopy; }

  function stateLine(st) {
    if (!st) return "";
    if (!st.secure_store) return "This computer has no secure store for the sign-in, so Microsoft 365 cannot be connected here.";
    if (st.settings_problem) return st.settings_problem;
    if (st.connected) return "Signed in" + (st.account ? " as " + st.account : "") + (st.reconnect_needed ? ". Your settings need a permission that was not granted: sign in again." : ".");
    var f = st.flow || {};
    if (f.state === "waiting") return "Waiting for you to enter the code at Microsoft.";
    if (f.message) return f.message;
    return "Not signed in. The assistant has no Microsoft 365 tools.";
  }

  function render(body, ctx) {
    var h = ctx.h;
    var box = h("section", { cls: "panel", attrs: { "data-setting": "connections.graph" } }, h("div", { cls: "panel-head" }, h("h2", { text: "Microsoft 365 (OneDrive, SharePoint, Excel)" })));
    var info = h("div"), form = h("div");
    box.appendChild(info); box.appendChild(form);
    body.appendChild(box);
    var timer = null;

    function say(e) { ctx.toast((e && e.message) || "That did not work", true); }
    function clear() { info.textContent = ""; form.textContent = ""; }
    function field(label, input, hint) { return h("label", { cls: "field" }, h("span", { text: label }), input, hint ? h("span", { cls: "hint", text: hint }) : null); }
    function switchLine(box, text) { return h("label", { cls: "switch-line" }, box, h("span", { text: text })); }
    function poll(st) {
      if (timer) { clearTimeout(timer); timer = null; }
      if (st && st.flow && st.flow.state === "waiting") timer = setTimeout(load, 3000);
    }

    function load() {
      return ctx.api("GET", "/api/graph/status").then(paint).catch(function () {
        clear();
        info.appendChild(h("p", { cls: "hint", text: "Microsoft 365 can only be managed at this computer's own screen, or from a device on your home network when Settings > Safety > Trust devices on my home network is on." }));
      });
    }

    function paint(st) {
      clear();
      var s = st.settings || {};
      info.appendChild(h("p", { text: stateLine(st) }));
      var ul = h("ul");
      RULES.forEach(function (t) { ul.appendChild(h("li", { text: t })); });
      info.appendChild(ul);
      var f = st.flow || {};
      if (f.state === "waiting") {
        /* build 76 (item 170): the sign-in address and the code are two pieces, each selectable and each with a Copy button; the address is a link */
        var CP = copier(), uri = String(f.verification_uri || ""), isLink = /^https:\/\//i.test(uri);
        info.appendChild(h("p", { text: "Open this address at Microsoft, then enter the code:" }));
        info.appendChild(CP.valueRow(h, uri, { label: "Address", what: "the sign-in address", href: isLink ? uri : null }));
        info.appendChild(CP.valueRow(h, String(f.user_code || ""), { label: "Code", what: "the sign-in code" }));
        form.appendChild(h("div", { cls: "row" }, h("button", { type: "button", cls: "btn", text: "Cancel sign-in", on: { click: function () {
          ctx.api("POST", "/api/graph/cancel", {}).then(load).catch(say);
        } } })));
        poll(st);
        return;
      }
      var cid = h("input", { type: "text", value: s.client_id || "", placeholder: "00000000-0000-0000-0000-000000000000" });
      cid.className = "mono";
      var tenant = h("input", { type: "text", value: s.tenant || "organizations" });
      var sp = h("input", { type: "checkbox" }); sp.checked = !!s.sharepoint;
      var fw = h("input", { type: "checkbox" }); fw.checked = !!s.full_write;
      var ack = h("input", { type: "checkbox" });
      function level(cur) {
        var sel = h("select");
        [["", "Off"], ["read", "Read only"], ["full", "Full: read, draft and ask me before sending"]].forEach(function (p) { var o = h("option", { text: p[1] }); o.value = p[0]; sel.appendChild(o); });
        sel.value = cur || "";
        return sel;
      }
      var mailSel = level(s.mail), calSel = level(s.calendar), teamsSel = level(s.teams);
      form.appendChild(field("Application (client) ID", cid, "From your own app registration in Microsoft Entra."));
      form.appendChild(field("Tenant", tenant, "Paste your tenant ID (or a verified domain). A single-tenant app registration does not accept organizations or common."));
      form.appendChild(switchLine(sp, "Also use SharePoint sites"));
      form.appendChild(switchLine(fw, "Full write: allow writing anywhere I can open (the safety profile decides whether each write asks)"));
      form.appendChild(switchLine(ack, "I understand full write lifts the write-folder limit, and that Full for mail, calendar or Teams lets the assistant send after I approve."));
      form.appendChild(field("Outlook mail", mailSel, "Every send, reply and forward shows the full text and waits for your OK."));
      form.appendChild(field("Outlook calendar", calSel, "Inviting people or changing or canceling an event asks you first."));
      form.appendChild(field("Teams", teamsSel, "Reading channel messages needs your Microsoft 365 administrator's consent. Every post asks you first."));
      form.appendChild(h("div", { cls: "row" }, h("button", { type: "button", cls: "btn primary", text: "Save", on: { click: function () {
        ctx.api("PUT", "/api/graph/settings", { client_id: cid.value.trim(), tenant: tenant.value.trim(), sharepoint: sp.checked, full_write: fw.checked, mail: mailSel.value, calendar: calSel.value, teams: teamsSel.value, understood: ack.checked })
          .then(function () { ctx.toast("Saved. Changed permissions need you to sign in again."); return load(); }).catch(say);
      } } })));
      var wf = s.write_folder;
      if (wf && wf.path) form.appendChild(copier().valueRow(h, String(wf.path), { label: "Write folder", what: "the write folder path" }));
      else form.appendChild(h("p", { text: "Write folder: " + (wf ? "(chosen folder)" : "none (no write tools are offered)") }));
      if (st.connected) {
        var where = h("select");
        [["onedrive", "OneDrive"], ["sharepoint", "SharePoint"]].forEach(function (p) { var o = h("option", { text: p[1] }); o.value = p[0]; where.appendChild(o); });
        var site = h("input", { type: "text", placeholder: "contoso.sharepoint.com:/sites/Team (SharePoint only)" });
        var path = h("input", { type: "text", placeholder: "/Documents/Trigami" });
        form.appendChild(field("Folder in", where));
        form.appendChild(field("Site", site));
        form.appendChild(field("Folder path", path, "Looked up at Microsoft when you press the button."));
        form.appendChild(h("div", { cls: "row" }, h("button", { type: "button", cls: "btn", text: "Use this write folder", on: { click: function () {
          ctx.api("PUT", "/api/graph/write_folder", { where: where.value, site: site.value.trim(), path: path.value.trim() })
            .then(function () { ctx.toast("Write folder set. Sign in again if the permissions changed."); return load(); }).catch(say);
        } } }), h("button", { type: "button", cls: "btn", text: "Clear the write folder", on: { click: function () {
          ctx.api("PUT", "/api/graph/write_folder", { clear: true }).then(function () { ctx.toast("Write folder cleared."); return load(); }).catch(say);
        } } })));
      }
      var row = h("div", { cls: "row" });
      row.appendChild(h("button", { type: "button", cls: "btn primary", text: st.connected ? "Sign in again" : "Connect", on: { click: function () {
        ctx.api("POST", "/api/graph/connect", {}).then(load).catch(say);
      } } }));
      if (st.connected) {
        row.appendChild(h("button", { type: "button", cls: "btn", text: "Disconnect", on: { click: function () {
          ctx.api("POST", "/api/graph/disconnect", {}).then(function () { ctx.toast("Disconnected. The stored sign-in was deleted."); return load(); }).catch(say);
        } } }));
      }
      form.appendChild(row);
    }

    load();
  }

  var api = { render: render, RULES: RULES, stateLine: stateLine };

  if (typeof window !== "undefined") {
    var T = root.Trigami = root.Trigami || {};
    ["settingsSections", "cardFooter", "composerMenu", "statusLine"].forEach(function (k) { if (!Array.isArray(T[k])) T[k] = []; });
    T.settingsSections.push({ tab: "connections", id: "graph", render: render });
    root.TrigamiGraph = api;
  }
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})(typeof window !== "undefined" ? window : this);
