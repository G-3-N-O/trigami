/* catalog.js: the "Skill and lesson packs" section in Settings, Wisdom and memory tab (build 69, 1.13.0, item 10).
   A plug-in script, loaded before app.js. It adds itself to window.Trigami.settingsSections. All text goes through textContent (ctx.h);
   nothing from a pack is ever rendered as HTML. Every route behind it is for this computer's own screen only. No network, no scripts run. */
(function (root) {
  "use strict";
  var MAX_UPLOAD = 700000;

  function plural(n, one, many) { return n + " " + (n === 1 ? one : many); }

  function statusLine(h, r) {
    var t = {
      trusted: ["Signed by a publisher you trust: " + r.publisher + ".", "ok"],
      unknown_publisher: ["Signed, but by a publisher you have not trusted (it says it is " + r.claimed_publisher + "). Nobody you know has vouched for it.", "warn"],
      unsigned: ["Not signed. Nobody vouches for who made this pack (it says it is from " + r.claimed_publisher + ").", "warn"],
      invalid: ["This pack did not pass the checks, so it cannot be installed.", "bad"]
    }[r.status] || ["", ""];
    return h("p", { cls: "hint status-" + t[1], text: t[0] });
  }

  function itemRow(h, it) {
    var what;
    if (it.kind === "skill") {
      what = "Skill " + it.name + (it.description ? ": " + it.description : "") + " (" + plural(it.files, "file", "files") + ")";
    } else {
      what = "Lessons: " + plural(it.count, "lesson", "lessons") + (it.refused ? ", " + it.refused + " will be skipped by the safety checks" : "");
    }
    var row = h("li", {}, h("span", { text: what }));
    if (it.kind === "skill" && it.has_code) row.appendChild(h("div", { cls: "hint", text: "Contains scripts or commands. Trigami never runs them by itself. Read them before you approve this skill." }));
    if (!it.ok) row.appendChild(h("div", { cls: "hint", text: "Will not be installed: " + it.why }));
    (it.examples || []).forEach(function (e) { row.appendChild(h("div", { cls: "hint", text: "e.g. " + e })); });
    return row;
  }

  /* A two-step choice inside the page (the settings context has no dialog helper): nothing happens until "Yes" is clicked. */
  function ask(h, holder, message, yesLabel, onYes) {
    holder.textContent = "";
    holder.appendChild(h("p", { text: message }));
    holder.appendChild(h("div", { cls: "row" },
      h("button", { type: "button", cls: "btn primary", text: yesLabel, on: { click: function () { holder.textContent = ""; onYes(); } } }),
      h("button", { type: "button", cls: "btn", text: "Cancel", on: { click: function () { holder.textContent = ""; } } })));
  }

  function render(body, ctx) {
    var h = ctx.h;
    var box = h("section", { cls: "panel", attrs: { "data-setting": "memory.packs" } }, h("div", { cls: "panel-head" }, h("h2", { text: "Skill and lesson packs" })));
    box.appendChild(h("p", { cls: "hint", text: "A pack is a file or folder of skills and lessons that someone made. Trigami checks who signed it and that nothing was changed, then adds everything as WAITING. Nothing is approved for you, and nothing in a pack is ever run. Packs are only read from this computer, never from the internet." }));

    var pathBox = h("input", { type: "text", cls: "input", placeholder: "Paste the full path of a pack file or folder", attrs: { "aria-label": "Path of the pack on this computer" } });
    var fileBox = h("input", { type: "file", hidden: true, attrs: { accept: ".zip", "aria-label": "Choose a small pack file" } });   /* build 76: hidden; a button opens it, like the skill and Wisdom imports */
    var result = h("div"), keysBox = h("div"), packsBox = h("div");
    var current = null;   /* {path|zip_b64} of what was looked at */
    var keyList = [];     /* the trusted publishers last read from the page's state */

    function fail(e) { ctx.toast((e && e.message) || "That did not work", true); }

    function showReport(r) {
      result.textContent = "";
      result.appendChild(h("h3", { text: r.name ? r.name + (r.pack_version ? " " + r.pack_version : "") : "Pack" }));
      result.appendChild(statusLine(h, r));
      (r.problems || []).forEach(function (p) { result.appendChild(h("p", { text: p })); });
      if (r.description) result.appendChild(h("p", { text: r.description }));
      if (r.fingerprint) result.appendChild(h("p", { cls: "hint", text: "Publisher key fingerprint: " + r.fingerprint }));
      if (r.installed) result.appendChild(h("p", { cls: "hint", text: "This pack is already installed. Uninstall it first to install it again." }));
      if (r.items && r.items.length) {
        var ul = h("ul");
        r.items.forEach(function (it) { ul.appendChild(itemRow(h, it)); });
        result.appendChild(ul);
      }
      var row = h("div", { cls: "row" });
      var sure = h("div");
      var canInstall = !r.installed && r.items && r.items.some(function (i) { return i.ok; });
      function doInstall(untrusted) {
        ctx.api("POST", "/api/catalog/install", Object.assign({ manifest_sha256: r.manifest_sha256, untrusted: !!untrusted }, current)).then(function (o) {
          ctx.toast(o.message || "Installed");
          result.textContent = "";
          result.appendChild(h("p", { text: o.message }));
          (o.skipped || []).forEach(function (s) { result.appendChild(h("p", { cls: "hint", text: "Skipped: " + s })); });
          refresh();
        }).catch(fail);
      }
      if (r.status === "trusted" && canInstall) {
        row.appendChild(h("button", { type: "button", cls: "btn primary", text: "Install (everything arrives waiting for your OK)", on: { click: function () { doInstall(false); } } }));
      }
      if ((r.status === "unsigned" || r.status === "unknown_publisher") && canInstall) {
        row.appendChild(h("button", { type: "button", cls: "btn", text: "Install anyway as untrusted", on: { click: function () {
          ask(h, sure, "Nobody you trust vouches for this pack. Everything in it will arrive waiting, and its lessons are tagged untrusted. You must read each item before approving it. Install it anyway?", "Yes, install as untrusted", function () { doInstall(true); });
        } } }));
      }
      if (r.status === "unknown_publisher" && r.public_key) {
        row.appendChild(h("button", { type: "button", cls: "btn", text: "Trust this publisher...", on: { click: function () { trustForm(sure, r); } } }));
      }
      result.appendChild(row);
      result.appendChild(sure);
    }

    /* Trusting a publisher: the person types the name themselves (nothing is filled in for them), and a name that is already on the
       list is shown with the fingerprint that is already trusted next to the new one, so a look-alike cannot slip in. */
    function trustForm(holder, r) {
      holder.textContent = "";
      var same = (keyList || []).filter(function (k) { return k.name.trim().toLowerCase() === String(r.claimed_publisher || "").trim().toLowerCase(); });
      holder.appendChild(h("p", { text: "Trust this publisher? Only do this if you know who they are and this fingerprint matches what they gave you: " + r.fingerprint }));
      if (same.length) {
        holder.appendChild(h("p", { cls: "hint status-warn", text: "You already trust a publisher with this name. The key you trust now: " + same[0].shown + ". The key on this pack: " + r.fingerprint + ". If they are not the same, this pack may not be from who you think." }));
      }
      var nameBox = h("input", { type: "text", cls: "input", placeholder: "Type the publisher's name", attrs: { "aria-label": "Type the publisher's name to trust it" } });
      holder.appendChild(nameBox);
      holder.appendChild(h("div", { cls: "row" },
        h("button", { type: "button", cls: "btn primary", text: "Trust this publisher", on: { click: function () {
          var name = nameBox.value.trim();
          if (!name) { ctx.toast("Type the publisher's name first", true); return; }
          ctx.api("POST", "/api/catalog/keys/add", { name: name, key: r.public_key }).then(function () { holder.textContent = ""; ctx.toast(name + " is now trusted. Look at the pack again."); refresh(); look(current); }).catch(fail);
        } } }),
        h("button", { type: "button", cls: "btn", text: "Cancel", on: { click: function () { holder.textContent = ""; } } })));
    }

    function look(src) {
      current = src;
      ctx.api("POST", "/api/catalog/inspect", src).then(showReport).catch(fail);
    }

    box.appendChild(h("div", { cls: "row" }, pathBox, h("button", { type: "button", cls: "btn", text: "Look at this pack", on: { click: function () {
      var p = pathBox.value.trim();
      if (!p) { ctx.toast("Paste the path of a pack first", true); return; }
      look({ path: p });
    } } })));
    fileBox.addEventListener("change", function () {
      var f = fileBox.files && fileBox.files[0];
      if (!f) return;
      if (f.size > MAX_UPLOAD) { ctx.toast("That file is too big to upload here. Paste its path instead.", true); return; }
      var rd = new FileReader();
      rd.onload = function () {
        var s = String(rd.result || ""), i = s.indexOf(",");
        look({ zip_b64: s.slice(i + 1) });
      };
      rd.readAsDataURL(f);
    });
    box.appendChild(h("div", { cls: "row" }, h("button", { type: "button", cls: "btn", text: "Choose a small pack file", on: { click: function () { fileBox.value = ""; fileBox.click(); } } }), h("span", { cls: "hint", text: "Under 700 KB." }), fileBox));
    box.appendChild(result);

    box.appendChild(h("h3", { text: "Publishers you trust" }));
    box.appendChild(keysBox);
    box.appendChild(h("h3", { text: "Installed packs" }));
    box.appendChild(packsBox);

    function refresh() {
      ctx.api("GET", "/api/catalog/state").then(function (s) {
        keysBox.textContent = "";
        keyList = s.keys || [];
        if (!s.keys.length) keysBox.appendChild(h("p", { cls: "hint", text: "None yet. Trigami does not come with any, and a publisher can only be trusted here, on this computer." }));
        if (s.ignored_keys) keysBox.appendChild(h("p", { cls: "hint", text: plural(s.ignored_keys, "trusted key was", "trusted keys were") + " ignored because the list was changed outside Trigami." }));
        s.keys.forEach(function (k) {
          var r = h("div", { cls: "setting-row" }, h("span", { cls: "lab", text: k.name }), h("span", { cls: "hint", text: k.shown }));
          if (!k.builtin) r.appendChild(h("button", { type: "button", cls: "btn", text: "Stop trusting", on: { click: function () {
            ctx.api("POST", "/api/catalog/keys/remove", { fingerprint: k.fingerprint.replace(/\s/g, "").toLowerCase() }).then(refresh).catch(fail);
          } } }));
          keysBox.appendChild(r);
        });
        packsBox.textContent = "";
        if (!s.packs.length) packsBox.appendChild(h("p", { cls: "hint", text: "No packs installed." }));
        s.packs.forEach(function (p) {
          if (p.changed_outside) {
            packsBox.appendChild(h("div", { cls: "setting-row" }, h("span", { cls: "lab", text: (p.name || "A pack") + ": changed outside Trigami. Its record can no longer be trusted, so nothing is removed for it automatically. Remove its skills and lessons yourself if you do not want them." })));
            return;
          }
          var line = p.name + " " + p.pack_version + " from " + p.publisher + (p.trust === "untrusted" ? " (untrusted)" : "") + ": " +
            (p.uninstalled ? "uninstalled, " : "") + plural(p.waiting, "item waiting", "items waiting") + ", " + plural(p.kept.length, "approved item kept", "approved items kept");
          var r = h("div", { cls: "setting-row" }, h("span", { cls: "lab", text: line }));
          if (!p.uninstalled || p.waiting) r.appendChild(h("button", { type: "button", cls: "btn", text: "Uninstall", on: { click: function () {
            ctx.api("POST", "/api/catalog/uninstall", { pack_id: p.pack_id }).then(function (o) { ctx.toast(o.message); refresh(); }).catch(fail);
          } } }));
          packsBox.appendChild(r);
          if (p.kept.length) packsBox.appendChild(h("p", { cls: "hint", text: "You approved these, so they stay until you remove them yourself: " + p.kept.map(function (k) { return k.label || k.id; }).join(", ") }));
        });
      }).catch(function () { /* the section stays quiet if the list cannot be read */ });
    }
    refresh();
    body.appendChild(box);
  }

  if (typeof window !== "undefined") {
    var T = root.Trigami = root.Trigami || {};
    if (!Array.isArray(T.settingsSections)) T.settingsSections = [];
    T.settingsSections.push({ tab: "memory", id: "catalog", render: render });
  }
  if (typeof module !== "undefined" && module.exports) module.exports = { render: render };
})(typeof window !== "undefined" ? window : this);
