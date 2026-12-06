/* Trigami service worker. It exists so a phone can install the console and show notifications.
   It caches nothing and never touches a request: every page and API call goes to the network as before,
   so nothing about the console (or its login) is stored by the worker. */
self.addEventListener("install", function () { self.skipWaiting(); });
self.addEventListener("activate", function (e) { e.waitUntil(self.clients.claim()); });
self.addEventListener("fetch", function () { /* no handler logic: the browser does its normal network fetch */ });
/* Web push (build 44). The payload is tiny JSON {t: title, u: "/#chat=<id>"}. A missing or broken payload still
   shows a generic notice, because a browser requires every push to show something. */
self.addEventListener("push", function (e) {
  var title = "Trigami", u = "/";
  try {
    var d = e.data ? e.data.json() : null;
    if (d && typeof d === "object") {
      if (typeof d.t === "string" && d.t.trim()) { title = d.t.slice(0, 200); }
      if (typeof d.u === "string") { u = d.u; }
    }
  } catch (err) { /* keep the generic title */ }
  e.waitUntil(self.registration.showNotification(title, {
    body: "Open Trigami", data: { u: u }, icon: "/logo-mark-192.png", badge: "/logo-mark-64.png", tag: "trigami-push"
  }));
});
/* Only a same-origin address is ever opened; anything else becomes "/". */
function safeTarget(u) {
  try {
    var url = new URL(String(u || "/"), self.location.origin);
    if (url.origin !== self.location.origin) { return "/"; }
    return url.pathname + url.search + url.hash;
  } catch (err) { return "/"; }
}
/* A tap on a notification only opens or focuses the console. It never answers anything. */
self.addEventListener("notificationclick", function (e) {
  e.notification.close();
  var target = safeTarget(e.notification.data && e.notification.data.u);
  e.waitUntil(self.clients.matchAll({ type: "window", includeUncontrolled: true }).then(function (list) {
    for (var i = 0; i < list.length; i++) {
      var c = list[i];
      if ("focus" in c && new URL(c.url).pathname === "/") {
        return c.focus().then(function (f) { return (f && "navigate" in f) ? f.navigate(target) : f; }).catch(function () { return self.clients.openWindow(target); });
      }
    }
    return self.clients.openWindow(target);
  }));
});
