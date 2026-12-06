// The home page run illustration. No network calls, no storage. Without this script the page shows the finished state.
(function () {
  var run = document.getElementById("run");
  if (!run) return;
  document.documentElement.classList.add("js");

  var steps = [].slice.call(run.querySelectorAll("[data-step]"));
  var card = run.querySelector(".card");
  var clock = run.querySelector(".clock");
  var result = run.querySelector("[data-result]");
  var again = run.querySelector(".again");
  var log = run.querySelector(".audit ul");
  var baseLog = log.innerHTML;
  var still = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  var timers = [];
  var left = 120;

  function later(fn, ms) { timers.push(setTimeout(fn, ms)); }
  function stopAll() { timers.forEach(clearTimeout); timers = []; }
  function show(el) { el.hidden = false; requestAnimationFrame(function () { el.classList.add("on"); }); }
  function fmt(s) { return Math.floor(s / 60) + ":" + ("0" + (s % 60)).slice(-2); }

  function tick() {
    clock.textContent = "No answer in " + fmt(left) + " means deny";
    if (left <= 0) { answer("timeout"); return; }
    left -= 1;
    later(tick, 1000);
  }

  function answer(kind) {
    stopAll();
    card.hidden = true;
    var ok = kind === "allow";
    var text = {
      allow: ["mail_send to dana@example.com", "<b>Evidence:</b> Microsoft 365 accepted the message. Allowed by you."],
      deny: ["mail_send was not run", "<b>Denied by you.</b> Nothing was sent."],
      timeout: ["mail_send was not run", "<b>No answer, so the answer was no.</b> Nothing was sent."]
    }[kind];
    result.querySelector(".tick").className = "tick" + (ok ? "" : " no");
    result.querySelector(".tick").textContent = ok ? "✓" : "✗";
    result.querySelector(".what").textContent = text[0];
    var proof = result.querySelector(".proof");
    proof.className = "proof" + (ok ? "" : " no");
    proof.innerHTML = text[1];
    show(result);
    var li = document.createElement("li");
    li.innerHTML = "14:02:" + (ok ? "31" : "27") + "  mail_send        ask  " +
      (ok ? '<span class="ok">allowed by you</span>' : '<span class="stop">' + (kind === "deny" ? "denied by you" : "denied, no answer") + "</span>");
    log.appendChild(li);
    again.hidden = false;
  }

  function start() {
    stopAll();
    left = 120;
    log.innerHTML = baseLog;
    result.hidden = true; result.classList.remove("on");
    again.hidden = true;
    card.hidden = false;
    steps.forEach(function (el) { el.classList.remove("on"); });
    var gap = still ? 0 : 550;
    steps.forEach(function (el, i) {
      if (el === result) return;
      later(function () { el.classList.add("on"); if (el === card) tick(); }, 300 + i * gap);
    });
  }

  run.querySelector(".allow").addEventListener("click", function () { answer("allow"); });
  run.querySelector(".deny").addEventListener("click", function () { answer("deny"); });
  again.addEventListener("click", start);
  start();
})();
