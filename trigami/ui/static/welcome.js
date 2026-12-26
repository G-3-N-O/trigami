"use strict";
/* The first-run checklist (docs/NEW_USER_WALK.md). One pure function turns the app state into the three
   setup steps and what each one shows, so the welcome window, the empty chat and the tests all read the same
   answer. No DOM here. Plain words only: no profile names, ports or acronyms (ARCHITECTURE 1.18). */
(function (root) {
  var TRY_TASK = "Make a file called hello.txt in this folder that says hello, then show me what is in the folder.";

  /* st: the /api/state snapshot. health: { modelName: true|false } from the tests done in this window. */
  function steps(st, health) {
    st = st || {}; health = health || {};
    var models = st.models || [];
    var name = st.model || "", shown = (st.model_labels && Object.prototype.hasOwnProperty.call(st.model_labels, name) && st.model_labels[name]) || name || "Your model";
    var last = st.last_run;
    var answers = !!name && (health[name] === true || (health[name] !== false && !!last && last.status === "done" && (!last.model || last.model === name)));
    var m;
    if (!models.length) m = { state: "todo", text: "Trigami thinks with a model that runs on this computer or online. It can look at this PC and suggest one that fits.", button: "Find a model for this PC", action: "find" };
    else if (!answers) m = { state: "check", text: shown + " is added. Check that it answers." + (health[name] === false ? " The last check failed; see Models for why." : ""), button: health[name] === false ? "Open Models" : "Check that it answers", action: health[name] === false ? "models" : "test" };
    else m = { state: "done", text: shown + " answers.", button: "Change model", action: "models" };
    m.id = "model"; m.title = "Connect a model";

    var proj = st.project || null;
    var f = proj
      ? { state: "done", text: proj.machine ? (proj.name || "This project") + " works on " + proj.machine + (proj.machine_folder ? " (" + proj.machine_folder + ")" : "") + "." : "Trigami works only inside " + (proj.name || "your project folder") + (st.workspace ? " (" + st.workspace + ")" : "") + ".", button: "Choose a different folder", action: "projects" }
      : { state: "todo", text: "Pick the folder Trigami may read and change. It stays inside that folder.", button: "Choose a folder", action: "projects" };
    f.id = "folder"; f.title = "Choose a project folder";

    var safe = (st.profile || "safe") === "safe" && !st.braveheart && !(st.banner && st.banner.length);
    var s = safe
      ? { state: "done", text: "Safe mode is on: Trigami stays inside your project folder, and asks before it replaces a file or runs anything it cannot tell is harmless.", button: "See safety settings", action: "safety" }
      : { state: "warn", text: "Safety is relaxed: Trigami may act without asking. Turn that off unless you meant it.", button: "Review safety", action: "safety" };
    s.id = "safety"; s.title = "Keep the safe setting";

    var list = [m, f, s];
    return { items: list, ready: m.state === "done" && f.state === "done", allDone: list.every(function (x) { return x.state === "done"; }), tryTask: TRY_TASK };
  }

  var api = { steps: steps, TRY_TASK: TRY_TASK };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.TrigamiWelcome = api;
})(typeof window !== "undefined" ? window : this);
