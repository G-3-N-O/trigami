"use strict";
/* Wake the model early (build 61). When the Chat page is open and visible, or the person starts typing, and the model
   is asleep, ask the GUI server to wake it (POST /api/model/wake) and show the state by the text box. A message sent
   during the wake needs nothing special: the run joins the wake that is already running and goes out when the model is
   ready. Nothing here runs from a timer while the page is hidden, so an open background tab never keeps the model awake.
   Tests: tests/js/wake.test.js. */
(function (root) {
  var POLL_MS = 3000, READY_MS = 6000, RECHECK_MS = 60000, MIN_GAP_MS = 15000;

  function waitText(eta) {
    var s = Math.max(0, Math.round(Number(eta) || 0));
    if (s <= 5) return "Waking the model, almost ready";
    if (s >= 120) return "Waking the model, about " + Math.round(s / 60) + " min";
    return "Waking the model, about " + s + " s";
  }

  /* opts: post() and get() return Promises of {needs_wake, state, eta_s}; isVisible() and isChat() say whether a wake
     may be asked for; setText(text); now(); later(fn, ms) -> handle; cancel(handle). */
  function create(opts) {
    var inflight = false, polling = null, readyTimer = null, state = "", lastPost = -1e12, wasWaking = false;

    function stopPoll() { if (polling !== null) { opts.cancel(polling); polling = null; } }
    /* build 66: the wake finished; the page refreshes the model picker so it stops showing "waking" (opts.onReady is optional) */
    function done() { if (typeof opts.onReady === "function") { try { opts.onReady(); } catch (e) { /* a refresh is a convenience */ } } }
    function apply(r) {
      if (!r || !r.needs_wake) { var was = wasWaking; state = "ready"; wasWaking = false; opts.setText(""); stopPoll(); if (was) done(); return; }
      if (r.state === "waking") {
        state = "waking"; wasWaking = true;
        if (readyTimer !== null) { opts.cancel(readyTimer); readyTimer = null; }
        opts.setText(waitText(r.eta_s));
        if (polling === null && opts.isVisible()) schedulePoll();
        return;
      }
      stopPoll();
      if (r.state === "ready") {
        state = "ready";
        if (wasWaking) {
          wasWaking = false;
          done();
          opts.setText("Ready");
          readyTimer = opts.later(function () { readyTimer = null; opts.setText(""); }, READY_MS);
        } else opts.setText("");
        return;
      }
      state = r.state || "off"; wasWaking = false; opts.setText("");   /* asleep and not waking, or unreachable: say nothing */
    }
    function schedulePoll() {
      polling = opts.later(function () {
        polling = null;
        if (!opts.isVisible()) return;   /* a hidden page stops asking; it asks again when it is shown */
        opts.get().then(apply, function () { state = "off"; });
      }, POLL_MS);
    }
    /* reason: "open" (the Chat page was shown) or "typing". Returns true when a wake request was sent. */
    function poke(reason) {
      if (!opts.isVisible() || !opts.isChat()) return false;
      /* build 69 (item 68): opening the Chat page also warms a running model on the person's own hardware (diag.js sets the hook; the
         server decides whether this model qualifies and allows one warm-up per idle period). Typing does not. */
      if (reason === "open" && typeof root.TrigamiWarmUp === "function") { try { root.TrigamiWarmUp(); } catch (e) { /* a convenience */ } }
      if (inflight) return false;                                    /* at most one wake in flight */
      if (state === "waking") {                                        /* shown again after being hidden: look, do not wake again */
        if (polling === null) schedulePoll();
        return false;
      }
      if (opts.now() - lastPost < MIN_GAP_MS) return false;           /* typing is not a stream of requests */
      if (state === "ready" && opts.now() - lastPost < RECHECK_MS) return false;
      inflight = true; lastPost = opts.now();
      opts.post().then(function (r) { inflight = false; apply(r); }, function () { inflight = false; });
      return true;
    }
    return { poke: poke, apply: apply, stop: stopPoll, state: function () { return state; } };
  }

  var api = { create: create, waitText: waitText, POLL_MS: POLL_MS };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.TrigamiWake = api;
})(typeof window !== "undefined" ? window : this);
