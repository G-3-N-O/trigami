/* The standalone "Notify me" page (/notify). It registers the service worker, asks the browser for permission,
   subscribes this device to Trigami's push key and hands the subscription to Trigami. Nothing else. */
(function () {
  "use strict";
  var $ = function (id) { return document.getElementById(id); };
  var token = (document.querySelector('meta[name="sh-token"]') || {}).content || "";
  var msg = $("msg"), go = $("go");

  function say(t) { msg.textContent = t; }
  function api(method, path, body) {
    var opts = { method: method, credentials: "same-origin", headers: { "X-Trigami-Token": token } };
    if (body !== undefined) { opts.headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(body); }
    return fetch(path, opts).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (j) {
        if (!r.ok) { throw new Error(j.error || ("Error " + r.status)); }
        return j;
      });
    });
  }
  function keyBytes(b64) {
    var pad = "=".repeat((4 - b64.length % 4) % 4);
    var raw = atob((b64 + pad).replace(/-/g, "+").replace(/_/g, "/"));
    var out = new Uint8Array(raw.length);
    for (var i = 0; i < raw.length; i++) { out[i] = raw.charCodeAt(i); }
    return out;
  }
  function showList(devices) {
    var ul = $("list");
    ul.textContent = "";
    (devices || []).forEach(function (d) {
      var li = document.createElement("li");
      li.textContent = d.label;
      var b = document.createElement("button");
      b.type = "button";
      b.textContent = "Remove";
      b.addEventListener("click", function () {
        api("DELETE", "/api/notify/devices/" + d.id).then(function (j) { showList(j.devices); say("Removed."); })
          .catch(function (e) { say(e.message); });
      });
      li.appendChild(b);
      ul.appendChild(li);
    });
  }

  var ios = /iPad|iPhone|iPod/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
  var standalone = window.navigator.standalone === true || (window.matchMedia && window.matchMedia("(display-mode: standalone)").matches);
  if (ios && !standalone) { $("ios").hidden = false; }
  $("label").value = ios ? "My iPhone" : "My browser";

  var supported = "serviceWorker" in navigator && "PushManager" in window && "Notification" in window && window.isSecureContext;
  if (!supported) {
    go.disabled = true;
    say(ios && !standalone ? "Add Trigami to your Home Screen first (see above)."
      : "This browser cannot show notifications here. Notifications need a secure (https) address.");
  }
  api("GET", "/api/notify/devices").then(function (j) {
    showList(j.devices);
    var t = j.trusted_url;
    if (t && location.origin !== t && !supported) {
      var a = document.createElement("a");
      a.href = t + "/notify";
      a.textContent = t + "/notify";
      msg.textContent = "Notifications need the trusted address. Open this page there: ";
      msg.appendChild(a);
    }
  }).catch(function () {});

  go.addEventListener("click", function () {
    go.disabled = true;
    say("Asking your browser...");
    var reg;
    Notification.requestPermission().then(function (perm) {
      if (perm !== "granted") { throw new Error("Notifications were not allowed. You can allow them in this browser's site settings."); }
      return navigator.serviceWorker.register("/sw.js");
    }).then(function () { return navigator.serviceWorker.ready; })
      .then(function (r) { reg = r; return api("GET", "/api/notify/vapid"); })
      .then(function (k) { return reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: keyBytes(k.key) }); })
      .then(function (sub) {
        var j = sub.toJSON();
        return api("POST", "/api/notify/devices", { endpoint: j.endpoint, keys: j.keys, label: $("label").value });
      })
      .then(function (j) { showList(j.devices); say("Done. This device will get Trigami notifications."); })
      .catch(function (e) { say(e.message || "That did not work."); })
      .then(function () { go.disabled = false; });
  });
})();
