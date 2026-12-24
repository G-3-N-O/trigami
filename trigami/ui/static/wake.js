"use strict";
/* Wake the model early (build 61). When the Chat page is open and visible, or the person starts typing, and the model
   is asleep, ask the GUI server to wake it (POST /api/model/wake) and show the state by the text box. A message sent
   during the wake needs nothing special: the run joins the wake that is already running and goes out when the model is
   ready. Nothing here runs from a timer while the page is hidden, so an open background tab never keeps the model awake.
   Build 121: picking a model on another computer asks that computer to load it now, and when it cannot (another model is in the
   middle of a job) its words show in the same place.
   Tests: tests/js/wake.test.js. */
(function (root) {
  var POLL_MS = 3000, READY_MS = 6000, RECHECK_MS = 60000, MIN_GAP_MS = 15000, PICK_MS = 700, BUSY_MS = 15000;

  function waitText(eta) {
    var s = Math.max(0, Math.round(Number(eta) || 0));
    if (s <= 5) return "Waking the model, almost ready";
    if (s >= 120) return "Waking the model, about " + Math.round(s / 60) + " min";
    return "Waking the model, about " + s + " s";
  }

  /* opts: post(select) and get() return Promises of {needs_wake, state, eta_s, busy}; isVisible() and isChat() say whether a wake
     may be asked for; picks() (optional) says whether the picked model is on another computer; setText(text); now(); later(fn, ms) ->
     handle; cancel(handle). */
  function create(opts) {
    var inflight = false, polling = null, readyTimer = null, state = "", lastPost = -1e12, wasWaking = false;
    var picking = null, turn = 0;   /* build 121: a pick that waits for the next one, and which model the answers are about */

    function stopPoll() { if (polling !== null) { opts.cancel(polling); polling = null; } }
    /* build 66: the wake finished; the page refreshes the model picker so it stops showing "waking" (opts.onReady is optional) */
    function done() { if (typeof opts.onReady === "function") { try { opts.onReady(); } catch (e) { /* a refresh is a convenience */ } } }
    function apply(r) {
      if (!r || !r.needs_wake) { var was = wasWaking; state = "ready"; wasWaking = false; opts.setText(""); stopPoll(); if (was) done(); return; }
      if (r.state === "waking") {
        state = "waking"; wasWaking = true;
        if (readyTimer !== null) { opts.cancel(readyTimer); readyTimer = null; }
        opts.setText(waitText(r.eta_s));
        if (polling === null && opts.isVisible()) schedulePoll(POLL_MS);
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
      state = r.state || "off"; wasWaking = false;
      opts.setText(r.busy || "");   /* asleep and not waking, or unreachable: say nothing, unless another model is in the way */
      if (r.busy && opts.isVisible()) schedulePoll(BUSY_MS);   /* the words go away when that model is done */
    }
    function schedulePoll(ms) {
      polling = opts.later(function () {
        polling = null;
        if (!opts.isVisible()) return;   /* a hidden page stops asking; it asks again when it is shown */
        var mine = turn;
        opts.get().then(function (r) { if (mine === turn) apply(r); }, function () { if (mine === turn) state = "off"; });
      }, ms);
    }
    function ask(select) {
      var mine = turn;
      inflight = true; lastPost = opts.now();
      opts.post(select).then(function (r) { if (mine === turn) { inflight = false; apply(r); } }, function () { if (mine === turn) inflight = false; });
    }
    /* build 121: the person picked a model. Everything known here was about the one before it; the request goes out once the choice
       stands for a moment, because the arrow keys walk through the list one model at a time. */
    function picked() {
      turn++; inflight = false; state = ""; wasWaking = false;
      stopPoll();
      if (readyTimer !== null) { opts.cancel(readyTimer); readyTimer = null; }
      if (picking !== null) opts.cancel(picking);
      opts.setText("");
      picking = null; lastPost = -1e12;
      if (typeof opts.picks === "function" && !opts.picks()) return false;   /* a model on this computer loads when the person types, as before */
      picking = opts.later(function () { picking = null; ask(true); }, PICK_MS);
      return true;
    }
    /* reason: "open" (the Chat page was shown), "typing", or "select" (the person picked a model). Returns true when a wake request
       was sent or, for a pick, is about to be. */
    function poke(reason) {
      if (reason === "select") return picked();
      if (picking !== null) return false;                             /* the pick asks in a moment */
      if (!opts.isVisible() || !opts.isChat()) return false;
      /* build 69 (item 68): opening the Chat page also warms a running model on the person's own hardware (diag.js sets the hook; the
         server decides whether this model qualifies and allows one warm-up per idle period). Typing does not. */
      if (reason === "open" && typeof root.TrigamiWarmUp === "function") { try { root.TrigamiWarmUp(); } catch (e) { /* a convenience */ } }
      if (inflight) return false;                                    /* at most one wake in flight */
      if (state === "waking") {                                        /* shown again after being hidden: look, do not wake again */
        if (polling === null) schedulePoll(POLL_MS);
        return false;
      }
      if (opts.now() - lastPost < MIN_GAP_MS) return false;           /* typing is not a stream of requests */
      if (state === "ready" && opts.now() - lastPost < RECHECK_MS) return false;
      ask(false);
      return true;
    }
    return { poke: poke, apply: apply, stop: stopPoll, state: function () { return state; } };
  }

  var api = { create: create, waitText: waitText, POLL_MS: POLL_MS };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.TrigamiWake = api;
})(typeof window !== "undefined" ? window : this);
