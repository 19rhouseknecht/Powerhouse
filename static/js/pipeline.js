/* The Pipeline (1.68.0): one column per stage, every job a card. Dropping a card in another column (or picking a stage in its
 * "Move to") posts /pipeline/move, which changes the job itself. A column that carries a day (the assessment, the day to go back
 * with the quote) asks for it first; it can be skipped. Refreshed every minute while the tab is showing. */
(function () {
  'use strict';
  var root = document.getElementById('pipeline');
  if (!root) return;
  var board = root.querySelector('[data-pl-board]'), find = root.querySelector('[data-pl-find]'), said = root.querySelector('[data-pl-said]');
  var dialog = root.querySelector('[data-pl-when]');
  var data = JSON.parse(document.getElementById('pipeline-data').textContent || '{}');
  var ASK = {review_scheduled: 'When is the assessment?', working_quote: 'When are you going back with the quote?', quote_scheduled: 'When are you going back with the quote?'};
  var dragging = null, timer = null, busy = false;

  function label(key) { for (var i = 0; i < data.stages.length; i++) if (data.stages[i].key === key) return data.stages[i].label; return key; }
  function say(text, bad) { said.textContent = text || ''; said.classList.toggle('is-bad', !!bad); }

  function card(job) {
    var el = document.createElement('article');
    el.className = 'pl-card'; el.draggable = true; el.setAttribute('data-pl-job', job.id);
    var a = document.createElement('a'); a.href = job.url; a.className = 'pl-client'; a.textContent = job.client;
    var sub = document.createElement('small'); sub.textContent = (job.number ? '#' + job.number + ' · ' : '') + job.title;
    el.append(a, sub);
    if (job.when_text) { var w = document.createElement('em'); w.textContent = job.when_said + ' ' + job.when_text; el.append(w); }
    if (job.materials) { var mat = document.createElement('span'); mat.className = 'pl-mat' + (job.materials_ready ? ' is-ready' : ''); mat.textContent = job.materials; el.append(mat); }
    if (job.who) { var who = document.createElement('span'); who.className = 'pl-who'; who.textContent = job.who; el.append(who); }
    var move = document.createElement('select'); move.className = 'pl-move'; move.setAttribute('aria-label', 'Move job #' + job.number + ' to');
    var first = document.createElement('option'); first.value = ''; first.textContent = 'Move to…'; move.append(first);
    data.stages.forEach(function (s) { if (s.key !== job.status) { var o = document.createElement('option'); o.value = s.key; o.textContent = s.label; move.append(o); } });
    move.addEventListener('change', function () { if (move.value) ask(job, move.value); move.value = ''; });
    el.append(move);
    el.addEventListener('dragstart', function (e) { dragging = job; el.classList.add('is-dragging'); e.dataTransfer.effectAllowed = 'move'; e.dataTransfer.setData('text/plain', String(job.id)); });
    el.addEventListener('dragend', function () { dragging = null; el.classList.remove('is-dragging'); board.querySelectorAll('.is-over').forEach(function (c) { c.classList.remove('is-over'); }); });
    return el;
  }

  function fill() {
    var q = (find.value || '').trim().toLowerCase();
    data.stages.forEach(function (stage) {
      var col = board.querySelector('[data-pl-stage="' + stage.key + '"]');
      var list = col.querySelector('[data-pl-cards]');
      var jobs = data.jobs.filter(function (j) { return j.status === stage.key; });
      col.querySelector('[data-pl-count]').textContent = jobs.length;
      var shown = q ? jobs.filter(function (j) { return (j.client + ' ' + j.title + ' #' + j.number).toLowerCase().indexOf(q) >= 0; }) : jobs;
      list.replaceChildren.apply(list, shown.map(card));
      col.classList.toggle('is-empty', !jobs.length);
    });
  }

  function ask(job, status) {
    if (status === job.status) return;
    if (!ASK[status] || !dialog || !dialog.showModal) { move(job, status, ''); return; }
    var input = dialog.querySelector('[data-pl-when-input]');
    dialog.querySelector('[data-pl-when-title]').textContent = ASK[status];
    dialog.querySelector('[data-pl-when-job]').textContent = job.client + ' · #' + job.number + ' → ' + label(status);
    input.value = job.when ? job.when.slice(0, 16) : '';
    dialog.returnValue = '';
    dialog.onclose = function () {
      if (dialog.returnValue === 'set') move(job, status, input.value);
      else if (dialog.returnValue === 'skip') move(job, status, '');
    };
    dialog.showModal();
  }

  function move(job, status, when) {
    var was = job.status;
    job.status = status; fill(); say('Moving #' + job.number + '…');
    busy = true;
    fetch(root.getAttribute('data-move'), {method: 'POST', credentials: 'same-origin',
      headers: {'Content-Type': 'application/json', 'X-CSRF-Token': root.getAttribute('data-csrf')},
      body: JSON.stringify({job_id: job.id, status: status, when: when || ''})})
      .then(function (r) { return r.json().then(function (b) { return {ok: r.ok, body: b}; }); })
      .then(function (res) {
        busy = false;
        if (!res.ok || !res.body.ok) { job.status = was; fill(); say((res.body && res.body.said) || 'That move did not save.', true); return; }
        for (var i = 0; i < data.jobs.length; i++) if (data.jobs[i].id === job.id) data.jobs[i] = res.body.job;
        fill(); say(res.body.said);
      })
      .catch(function () { busy = false; job.status = was; fill(); say('No connection: the move did not save.', true); });
  }

  board.querySelectorAll('[data-pl-stage]').forEach(function (col) {
    col.addEventListener('dragover', function (e) { if (dragging) { e.preventDefault(); col.classList.add('is-over'); } });
    col.addEventListener('dragleave', function (e) { if (!col.contains(e.relatedTarget)) col.classList.remove('is-over'); });
    col.addEventListener('drop', function (e) {
      e.preventDefault(); col.classList.remove('is-over');
      if (dragging) ask(dragging, col.getAttribute('data-pl-stage'));
    });
  });
  find.addEventListener('input', fill);

  function refresh() {
    clearTimeout(timer);
    timer = setTimeout(function () {
      if (document.hidden || busy || dragging || (dialog && dialog.open)) { refresh(); return; }
      fetch(root.getAttribute('data-url'), {credentials: 'same-origin'}).then(function (r) { return r.ok ? r.json() : null; })
        .then(function (fresh) { if (fresh && !busy && !dragging) { data = fresh; fill(); } refresh(); }).catch(refresh);
    }, 60000);
  }
  fill(); refresh();
}());
