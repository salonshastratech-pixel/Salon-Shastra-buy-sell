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
    // quick replies: type "/" + shortcut, pick with the mouse, arrows + Enter, or Tab
    var qrEl = document.getElementById("qr-data"), pop = document.getElementById("qr-pop");
    var qr = qrEl ? JSON.parse(qrEl.textContent || "[]") : [], hits = [], pick = 0;
    var compose = form.closest(".chat-compose");
    function qrClose() { if (pop) { pop.hidden = true; pop.innerHTML = ""; } hits = []; if (compose) compose.classList.remove("qr-on"); }
    function qrUse(i) { var h = hits[i]; if (!h) return; text.value = h.text; qrClose(); grow(); text.focus(); }
    function qrShow() {
      var v = text.value;
      if (!pop || v.charAt(0) !== "/" || v.indexOf("\n") >= 0) { qrClose(); return; }
      var q = v.slice(1).toLowerCase();
      hits = qr.filter(function (r) { return r.shortcut.indexOf(q) === 0; });
      if (!hits.length) { qrClose(); return; }
      pick = Math.min(pick, hits.length - 1);
      pop.innerHTML = "";
      hits.forEach(function (h, i) {
        var b = document.createElement("button"); b.type = "button"; b.className = "qr-item" + (i === pick ? " on" : "");
        var k = document.createElement("strong"); k.textContent = "/" + h.shortcut;
        var t = document.createElement("span"); t.textContent = " " + h.text.slice(0, 90);
        b.appendChild(k); b.appendChild(t);
        b.addEventListener("mousedown", function (e) { e.preventDefault(); qrUse(i); });
        pop.appendChild(b);
      });
      pop.hidden = false;
      if (compose) compose.classList.add("qr-on");   // the list may rise above the reply area
    }
    text.addEventListener("input", function () { pick = 0; qrShow(); });
    var qrBtn = document.getElementById("qr-btn");   // phones: tap ⚡ instead of typing "/"
    if (qrBtn) qrBtn.addEventListener("click", function () {
      if (text.value.charAt(0) !== "/") text.value = "/";
      pick = 0; qrShow(); text.focus();
    });
    text.addEventListener("keydown", function (e) {
      if (hits.length) {
        if (e.key === "ArrowDown") { e.preventDefault(); pick = (pick + 1) % hits.length; qrShow(); return; }
        if (e.key === "ArrowUp") { e.preventDefault(); pick = (pick + hits.length - 1) % hits.length; qrShow(); return; }
        if (e.key === "Enter" || e.key === "Tab") { e.preventDefault(); qrUse(pick); return; }
        if (e.key === "Escape") { qrClose(); return; }
      }
      // Enter sends on a computer; on a phone's on-screen keyboard Enter makes a new line (tap the send button)
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing && !window.matchMedia("(pointer: coarse)").matches) { e.preventDefault(); form.requestSubmit ? form.requestSubmit() : form.submit(); }
    });
    form.addEventListener("submit", function (e) {
      if (!window.fetch || !text.value.trim()) return;
      e.preventDefault();
      var btn = form.querySelector(".send-btn") || form.querySelector("button"); btn.disabled = true; busy = true; say("Sending…");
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
