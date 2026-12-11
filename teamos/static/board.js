// My Day board: drag a card to Today / Tomorrow / Later / Done; "✓ Done" asks one line of what happened.
// Works without this script too (each card has a "Move…" menu and links), so nothing depends on it.
(function () {
  var board = document.querySelector('[data-board]');
  if (!board) return;
  var dlg = document.querySelector('[data-done-dialog]');
  var form = document.querySelector('[data-done-form]');
  var errEl = document.querySelector('[data-done-err]');
  var dragging = null, pending = null;

  function token() { var m = document.querySelector('[name=csrf_token]'); return m ? m.value : ''; }

  function send(body) {
    return fetch('/board/move', {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': token() },
      body: JSON.stringify(body)
    }).then(function (r) { return r.json().then(function (j) { j.status = r.status; return j; }); });
  }

  function count() {
    board.querySelectorAll('.kb-col').forEach(function (col) {
      var n = col.querySelectorAll('.kb-card').length;
      col.querySelector('.kb-n').textContent = n + (parseInt(col.dataset.more, 10) || 0);
      var empty = col.querySelector('.kb-empty');
      if (empty) empty.hidden = n > 0;
    });
  }

  function place(card, colKey) {
    var col = board.querySelector('[data-col="' + colKey + '"] .kb-list');
    if (!col) return;
    if (colKey === 'done') {
      card.classList.add('is-done');
      card.removeAttribute('draggable');
      var a = card.querySelector('.kb-actions'); if (a) a.remove();
      col.insertBefore(card, col.firstChild);
    } else {
      col.insertBefore(card, col.firstChild);
      var sel = card.querySelector('.kb-move select');
      if (sel) sel.value = '';
    }
    card.classList.add('kb-flash');
    setTimeout(function () { card.classList.remove('kb-flash'); }, 900);
    count();
  }

  function toast(msg, bad) {
    var t = document.createElement('div');
    t.className = 'kb-toast' + (bad ? ' bad' : '');
    t.textContent = msg;
    document.body.appendChild(t);
    setTimeout(function () { t.remove(); }, 3500);
  }

  function move(card, to) {
    if (to === 'done') {
      if (card.dataset.type !== 'task') { toast('Log the call on the record — it sets the next follow-up.', true); return; }
      askDone(card); return;
    }
    send({ type: card.dataset.type, id: card.dataset.id, to: to }).then(function (j) {
      if (j.ok) place(card, j.column); else toast(j.error || 'Could not move it.', true);
    }).catch(function () { toast('No connection — try again.', true); });
  }

  function askDone(card) {
    pending = card;
    form.reset();
    errEl.hidden = true;
    form.querySelector('.kb-next').classList.remove('need');
    var t = card.querySelector('.kb-title');
    document.querySelector('[data-done-title]').textContent = (t ? t.textContent : '') +
      (card.querySelector('.kb-name') ? ' — ' + card.querySelector('.kb-name').textContent : '');
    if (dlg.showModal) dlg.showModal(); else dlg.setAttribute('open', '');
    form.querySelector('[name=outcome]').focus();
  }

  if (form) {
    form.addEventListener('click', function (e) {
      var q = e.target.closest('[data-quick]');
      if (q) { form.outcome.value = q.dataset.quick; return; }
      var w = e.target.closest('[data-when]');
      if (w) {
        var d = new Date();
        d.setDate(d.getDate() + ({ tomorrow: 1, '3days': 3, week: 7 })[w.dataset.when]);
        d.setHours(10, 30, 0, 0);
        var pad = function (n) { return (n < 10 ? '0' : '') + n; };
        form.next_due.value = d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate()) + 'T10:30';
        if (!form.next_title.value) form.next_title.value = 'Follow up';
      }
    });
    form.addEventListener('submit', function (e) {
      var btn = e.submitter;
      if (btn && btn.value === 'cancel') { pending = null; return; }
      e.preventDefault();
      if (!pending) return;
      var card = pending;
      send({ type: 'task', id: card.dataset.id, to: 'done', outcome: form.outcome.value,
             next_title: form.next_title.value, next_due: form.next_due.value }).then(function (j) {
        if (j.ok) { dlg.close(); pending = null; place(card, 'done'); toast('Done. Nice work.'); return; }
        errEl.textContent = j.error || 'Could not save.';
        errEl.hidden = false;
        if (j.need_next) form.querySelector('.kb-next').classList.add('need');
      }).catch(function () { errEl.textContent = 'No connection — try again.'; errEl.hidden = false; });
    });
  }

  board.addEventListener('click', function (e) {
    var b = e.target.closest('[data-done]');
    if (b) { e.preventDefault(); askDone(b.closest('.kb-card')); }
  });
  // the "Move…" menu: handled here (no page reload) when the script runs
  board.querySelectorAll('.kb-move select').forEach(function (sel) {
    sel.addEventListener('change', function () {
      if (sel.value) move(sel.closest('.kb-card'), sel.value);
    });
  });

  board.addEventListener('dragstart', function (e) {
    var card = e.target.closest('.kb-card[draggable]');
    if (!card) return;
    dragging = card;
    card.classList.add('dragging');
    e.dataTransfer.effectAllowed = 'move';
    e.dataTransfer.setData('text/plain', card.dataset.key);
  });
  board.addEventListener('dragend', function () {
    if (dragging) dragging.classList.remove('dragging');
    dragging = null;
    board.querySelectorAll('.drop-on').forEach(function (c) { c.classList.remove('drop-on'); });
  });
  board.querySelectorAll('[data-drop]').forEach(function (col) {
    col.addEventListener('dragover', function (e) {
      if (!dragging) return;
      e.preventDefault();
      col.classList.add('drop-on');
    });
    col.addEventListener('dragleave', function (e) {
      if (!col.contains(e.relatedTarget)) col.classList.remove('drop-on');
    });
    col.addEventListener('drop', function (e) {
      e.preventDefault();
      col.classList.remove('drop-on');
      if (dragging && dragging.closest('.kb-col') !== col) move(dragging, col.dataset.col);
    });
  });
})();
