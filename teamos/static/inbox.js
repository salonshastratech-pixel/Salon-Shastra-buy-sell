/* WhatsApp inbox panel: keeps the chat at the bottom, sends without leaving the page,
   and brings in new messages and the chat list every few seconds. */
(function () {
  var panel = document.getElementById("chat-panel");
  if (!panel) return;
  var scroll = document.getElementById("chat-scroll");
  var list = document.getElementById("chat-list");
  var form = document.getElementById("chat-form");
  var text = document.getElementById("chat-text");
  var note = document.getElementById("chat-note");
  var search = document.getElementById("chat-search");
  var pollUrl = panel.dataset.pollUrl, listUrl = panel.dataset.listUrl;
  var last = +(panel.dataset.last || 0), day = panel.dataset.lastDay || "";
  var busy = false;

  function nearBottom() { return !scroll || scroll.scrollHeight - scroll.scrollTop - scroll.clientHeight < 120; }
  function toBottom() { if (scroll) scroll.scrollTop = scroll.scrollHeight; }
  toBottom();
  var on = list && list.querySelector(".chat-item.on");
  if (on && on.scrollIntoView) on.scrollIntoView({ block: "nearest" });

  function say(msg, bad) { if (!note) return; note.textContent = msg || ""; note.className = "chat-note small " + (bad ? "bad" : "ok"); }

  function filter() {
    if (!search || !list) return;
    var q = search.value.trim().toLowerCase();
    list.querySelectorAll(".chat-item").forEach(function (li) {
      li.style.display = !q || li.textContent.toLowerCase().indexOf(q) >= 0 ? "" : "none";
    });
  }
  if (search) search.addEventListener("input", filter);

  function pollChat() {
    if (!pollUrl || busy) return Promise.resolve();
    var u = pollUrl + "?after=" + last + "&day=" + encodeURIComponent(day);
    return fetch(u, { credentials: "same-origin" }).then(function (r) { return r.ok ? r.json() : null; }).then(function (d) {
      if (!d) return;
      if (d.html) {
        var stay = nearBottom();
        var empty = scroll.querySelector(".empty"); if (empty) empty.remove();
        scroll.insertAdjacentHTML("beforeend", d.html);
        last = d.last; day = d.day;
        if (stay) toBottom();
      }
      Object.keys(d.status || {}).forEach(function (id) {
        var b = scroll.querySelector('[data-mid="' + id + '"] .tick'), st = d.status[id];
        if (b && b.textContent !== st.t) { b.textContent = st.t; b.title = st.title; b.className = "tick st-" + st.s; }
      });
    }).catch(function () {});
  }

  function pollList() {
    if (!listUrl || !list) return;
    fetch(listUrl, { credentials: "same-origin" }).then(function (r) { return r.ok ? r.json() : null; }).then(function (d) {
      if (!d || !d.html) return;
      var top = list.scrollTop;
      list.innerHTML = d.html; list.scrollTop = top; filter();
    }).catch(function () {});
  }

  if (form && text) {
    function grow() { text.style.height = "auto"; text.style.height = Math.min(text.scrollHeight, 160) + "px"; }
    text.addEventListener("input", grow);
    text.addEventListener("keydown", function (e) {
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); form.requestSubmit ? form.requestSubmit() : form.submit(); }
    });
    form.addEventListener("submit", function (e) {
      if (!window.fetch || !text.value.trim()) return;
      e.preventDefault();
      var btn = form.querySelector("button"); btn.disabled = true; busy = true; say("Sending…");
      fetch(form.action, { method: "POST", body: new FormData(form), credentials: "same-origin",
                           headers: { "X-Requested-With": "fetch" } })
        .then(function (r) { return r.json(); })
        .then(function (d) {
          say(d.message, !d.ok);
          if (d.ok) { text.value = ""; grow(); }
        })
        .catch(function () { say("Couldn't reach TeamOS — check your connection and try again.", true); })
        .then(function () { btn.disabled = false; busy = false; text.focus(); return pollChat(); })
        .then(toBottom);
    });
  }

  setInterval(function () { if (!document.hidden) pollChat(); }, 4000);
  setInterval(function () { if (!document.hidden) pollList(); }, 15000);
  document.addEventListener("visibilitychange", function () { if (!document.hidden) { pollChat(); pollList(); } });
})();
