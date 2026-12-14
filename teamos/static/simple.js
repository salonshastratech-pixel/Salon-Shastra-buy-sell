/* Simple mode lead page: after tapping Call, the "What happened?" box is ready; "Pick a day" shows the date box. */
(function () {
  var call = document.getElementById("call-btn"), box = document.getElementById("after-call");
  if (call && box) call.addEventListener("click", function () {
    setTimeout(function () { box.scrollIntoView({ behavior: "smooth", block: "start" }); box.classList.add("glow"); }, 400);
  });
  var at = document.querySelector(".sm-when-at");
  function sync() {
    var pick = document.querySelector('input[name="when"][value="pick"]');
    if (at) at.hidden = !(pick && pick.checked);
  }
  document.querySelectorAll('input[name="when"]').forEach(function (r) { r.addEventListener("change", sync); });
  if (at) { at.addEventListener("input", function () { var p = document.querySelector('input[name="when"][value="pick"]'); if (p) p.checked = true; }); sync(); }
  // tapping a selected "call again" choice again clears it
  document.querySelectorAll('.sm-when input').forEach(function (r) {
    r.addEventListener("mousedown", function () { r.dataset.was = r.checked ? "1" : ""; });
    r.addEventListener("click", function () { if (r.dataset.was === "1") { r.checked = false; sync(); } });
  });
})();
/* My leads: the "give the ticked leads to" bar shows once a lead is ticked */
(function () {
  var bar = document.getElementById("assign-bar");
  if (!bar) return;
  function sync() { bar.hidden = !document.querySelector('input[name="pick"]:checked'); }
  document.querySelectorAll('input[name="pick"]').forEach(function (c) { c.addEventListener("change", sync); });
  sync();
})();
