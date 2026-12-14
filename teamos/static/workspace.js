/* New inbox (switch inbox_workspace_v2): Reply / Team note tabs and the live 24-hour countdown.
   When the free-reply window closes, the free-text box is locked and the approved-template form opens. */
(function () {
  document.querySelectorAll("select.autosubmit").forEach(function (sel) {   // tag filter: no "Show" click needed
    var b = sel.form && sel.form.querySelector(".js-hide"); if (b) b.hidden = true;
    sel.addEventListener("change", function () { sel.form.submit(); });
  });
  var tabs = document.querySelectorAll(".compose-tabs .ctab");
  var reply = document.getElementById("reply-pane"), noteForm = document.getElementById("note-form");
  tabs.forEach(function (b) {
    b.addEventListener("click", function () {
      var isNote = b.dataset.tab === "note";
      tabs.forEach(function (x) { var on = x === b; x.classList.toggle("on", on); x.setAttribute("aria-selected", on ? "true" : "false"); });
      if (reply) reply.hidden = isNote;
      if (noteForm) { noteForm.hidden = !isNote; if (isNote) { var t = noteForm.querySelector("textarea"); if (t) t.focus(); } }
    });
  });

  var win = document.getElementById("win-left");
  if (!win || !win.dataset.ends) return;
  var ends = Date.parse(win.dataset.ends), label = win.querySelector(".win-t");
  function lock() {
    var form = document.getElementById("chat-form");
    if (form) {
      form.querySelectorAll("textarea, button").forEach(function (el) { el.disabled = true; });
      var p = document.createElement("p");
      p.className = "small muted win-closed";
      p.textContent = "🔒 The 24-hour window just closed — WhatsApp now allows only an approved template (below).";
      form.parentNode.insertBefore(p, form);
      form.hidden = true;
    }
    var tpl = document.querySelector(".chat-compose details.disclose");
    if (tpl) tpl.open = true;
    win.className = "badge grey";
    win.textContent = "template only";
  }
  function tick() {
    var left = ends - Date.now();
    if (left <= 0) { lock(); return; }
    var m = Math.floor(left / 60000), h = Math.floor(m / 60);
    if (label) label.textContent = h ? h + "h " + String(m % 60).padStart(2, "0") + "m" : m + "m";
    win.className = "badge " + (left < 3 * 3600000 ? "warn" : "ok");
    setTimeout(tick, 30000);
  }
  tick();
})();
