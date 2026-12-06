// Thanks page: shows the Stripe checkout session code so it can be pasted into Trigami if the email does not arrive.
// The code works like a license key. It is never sent anywhere from this page and is written with textContent only.
(function () {
  var box = document.getElementById("code-box");
  var out = document.getElementById("code");
  var copy = document.getElementById("copy");
  var said = document.getElementById("copied");
  if (!box || !out || !copy) return;

  var id = null;
  try { id = new URLSearchParams(window.location.search).get("session_id"); } catch (e) { id = null; }
  if (typeof id !== "string" || !/^cs_(live|test)_[A-Za-z0-9]{10,250}$/.test(id)) return;

  out.textContent = id;
  box.hidden = false;

  function selectCode() {
    var range = document.createRange();
    range.selectNodeContents(out);
    var sel = window.getSelection();
    sel.removeAllRanges();
    sel.addRange(range);
  }
  out.addEventListener("click", selectCode);
  out.addEventListener("focus", selectCode);

  copy.addEventListener("click", function () {
    function done() { said.textContent = "Copied."; }
    function manual() { selectCode(); said.textContent = "Press Ctrl+C to copy."; }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(id).then(done, manual);
    } else {
      manual();
    }
  });
})();
