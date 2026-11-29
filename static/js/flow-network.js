/* Power House Flow -> "Where jobs are": the eight stages as boxes joined by lines, every job a chip in its box.
 * Lines carry moving pulses (busier when the next box has jobs); a job that moved since this browser last looked
 * jumps from its old box to its new one. Read only; refreshed every minute while the tab is open and showing it. */
(function () {
  'use strict';
  var root = document.getElementById('flow-network');
  if (!root) return;
  var app = document.getElementById('flow-app');
  var chart = app.querySelector('[data-flow-chart]'), toolbar = app.querySelector('.flow-toolbar');
  var board = root.querySelector('[data-fn-board]'), svg = root.querySelector('[data-fn-lines]');
  var find = root.querySelector('[data-fn-find]');
  var data = JSON.parse(document.getElementById('flow-network-data').textContent || '{}');
  var SEEN_KEY = 'flow-network-seen', VIEW_KEY = 'flow-view', MAX_CHIPS = 14;
  var NS = 'http://www.w3.org/2000/svg';
  var reduce = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  var timer = null;

  function store(key, value) { try { if (value === undefined) return localStorage.getItem(key); localStorage.setItem(key, value); } catch (e) { return null; } }

  /* ---------- the switch between the flow chart and the network */
  var buttons = app.querySelectorAll('[data-flow-view]');
  function show(view) {
    var net = view === 'network';
    root.hidden = !net; if (chart) chart.hidden = net; if (toolbar) toolbar.hidden = net;
    buttons.forEach(function (b) { b.setAttribute('aria-selected', b.getAttribute('data-flow-view') === view ? 'true' : 'false'); });
    store(VIEW_KEY, view);
    if (net) { draw(true); schedule(); } else { clearTimeout(timer); }
  }
  buttons.forEach(function (b) { b.addEventListener('click', function () { show(b.getAttribute('data-flow-view')); }); });

  /* ---------- chips */
  function chip(job) {
    var a = document.createElement('a');
    a.className = 'fn-chip'; a.href = job.url; a.setAttribute('data-fn-job', job.id);
    a.title = (job.number ? 'Job #' + job.number + ' · ' : '') + job.title + ' · ' + job.status + (job.when ? ' · ' + job.when_said + ' ' + job.when : '');
    var name = document.createElement('strong'); name.textContent = job.client;
    var sub = document.createElement('small'); sub.textContent = (job.number ? '#' + job.number + ' · ' : '') + job.title;
    a.append(name, sub);
    if (job.when) { var when = document.createElement('em'); when.textContent = job.when_said + ' ' + new Date(job.when + 'T12:00:00').toLocaleDateString(undefined, {month: 'short', day: 'numeric'}); a.append(when); }
    return a;
  }

  function fill() {
    var q = (find.value || '').trim().toLowerCase();
    data.stages.forEach(function (stage) {
      var box = board.querySelector('[data-fn-stage="' + stage.key + '"]');
      var list = box.querySelector('[data-fn-chips]');
      var jobs = data.jobs.filter(function (j) { return j.stage === stage.key; });
      box.querySelector('[data-fn-count]').textContent = jobs.length;
      box.classList.toggle('is-empty', !jobs.length);
      list.replaceChildren();
      var shown = q ? jobs.filter(function (j) { return (j.client + ' ' + j.title + ' #' + j.number).toLowerCase().indexOf(q) >= 0; }) : jobs;
      var open = box.classList.contains('is-open');
      shown.slice(0, open || q ? 500 : MAX_CHIPS).forEach(function (j) { list.append(chip(j)); });
      if (!open && !q && shown.length > MAX_CHIPS) {
        var more = document.createElement('button'); more.type = 'button'; more.className = 'fn-more';
        more.textContent = '+ ' + (shown.length - MAX_CHIPS) + ' more';
        more.addEventListener('click', function () { box.classList.add('is-open'); fill(); lines(); });
        list.append(more);
      }
      box.classList.toggle('is-match', !!q && shown.length > 0);
      box.classList.toggle('is-dim', !!q && !shown.length);
    });
    root.querySelector('[data-fn-declined]').textContent = data.declined;
  }

  /* ---------- the lines between the boxes, with pulses moving along them */
  function center(el, side) {
    var b = board.getBoundingClientRect(), r = el.getBoundingClientRect();
    var x = r.left - b.left, y = r.top - b.top;
    if (side === 'right') return [x + r.width, y + r.height / 2];
    if (side === 'left') return [x, y + r.height / 2];
    if (side === 'bottom') return [x + r.width / 2, y + r.height];
    return [x + r.width / 2, y];
  }
  function lines() {
    var boxes = data.stages.map(function (s) { return board.querySelector('[data-fn-stage="' + s.key + '"]'); });
    svg.setAttribute('width', board.scrollWidth); svg.setAttribute('height', board.scrollHeight);
    svg.replaceChildren();
    for (var i = 0; i < boxes.length - 1; i++) {
      var a = boxes[i].getBoundingClientRect(), b = boxes[i + 1].getBoundingClientRect(), d;
      if (Math.abs(a.top - b.top) < 20) {                       // side by side
        var leftToRight = b.left > a.left;
        var p = center(boxes[i], leftToRight ? 'right' : 'left'), q = center(boxes[i + 1], leftToRight ? 'left' : 'right');
        var mx = (p[0] + q[0]) / 2;
        d = 'M' + p[0] + ' ' + p[1] + ' C' + mx + ' ' + p[1] + ' ' + mx + ' ' + q[1] + ' ' + q[0] + ' ' + q[1];
      } else {                                                   // down to the next row
        var s = center(boxes[i], 'bottom'), t = center(boxes[i + 1], 'top'), my = (s[1] + t[1]) / 2;
        d = 'M' + s[0] + ' ' + s[1] + ' C' + s[0] + ' ' + my + ' ' + t[0] + ' ' + my + ' ' + t[0] + ' ' + t[1];
      }
      var busy = data.jobs.some(function (j) { return j.stage === data.stages[i + 1].key; });
      var path = document.createElementNS(NS, 'path');
      path.setAttribute('d', d); path.setAttribute('class', 'fn-line' + (busy ? ' is-busy' : ''));
      path.setAttribute('id', 'fn-line-' + i); path.setAttribute('marker-end', 'url(#fn-arrow)');
      svg.append(path);
      if (!reduce) {
        for (var k = 0; k < (busy ? 2 : 1); k++) {
          var dot = document.createElementNS(NS, 'circle');
          dot.setAttribute('r', busy ? 4 : 3); dot.setAttribute('class', 'fn-pulse' + (busy ? ' is-busy' : ''));
          var move = document.createElementNS(NS, 'animateMotion');
          move.setAttribute('dur', busy ? '2.2s' : '3.6s'); move.setAttribute('repeatCount', 'indefinite');
          move.setAttribute('begin', '-' + (k * 1.1 + i * 0.25) + 's');   // already on its way: never parked in a corner before it starts
          var mp = document.createElementNS(NS, 'mpath'); mp.setAttribute('href', '#fn-line-' + i);
          move.append(mp); dot.append(move); svg.append(dot);
        }
      }
    }
    var defs = document.createElementNS(NS, 'defs');
    defs.innerHTML = '<marker id="fn-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0 0 L10 5 L0 10 z" class="fn-arrow"></path></marker>';
    svg.prepend(defs);
  }

  /* ---------- jobs that moved since this browser last looked jump to their new box */
  function jumps(before) {
    if (!before || reduce) return;
    data.jobs.forEach(function (job) {
      var was = before[job.id];
      if (!was || was === job.stage) return;
      var from = board.querySelector('[data-fn-stage="' + was + '"] [data-fn-chips]');
      var to = board.querySelector('[data-fn-job="' + job.id + '"]');
      if (!from || !to) return;
      var b = board.getBoundingClientRect(), f = from.getBoundingClientRect(), t = to.getBoundingClientRect();
      var ghost = to.cloneNode(true); ghost.classList.add('fn-ghost'); ghost.removeAttribute('href');
      ghost.style.left = (f.left - b.left + 8) + 'px'; ghost.style.top = (f.top - b.top + 4) + 'px'; ghost.style.width = t.width + 'px';
      board.append(ghost); to.classList.add('fn-arriving');
      var dx = t.left - f.left - 8, dy = t.top - f.top - 4;
      var go = ghost.animate([{transform: 'translate(0,0) scale(1)', offset: 0}, {transform: 'translate(' + dx / 2 + 'px,' + (dy / 2 - 60) + 'px) scale(1.08)', offset: 0.5},
                              {transform: 'translate(' + dx + 'px,' + dy + 'px) scale(1)', offset: 1}], {duration: 1100, easing: 'ease-in-out', delay: 400});
      go.onfinish = function () { ghost.remove(); to.classList.remove('fn-arriving'); to.classList.add('fn-moved'); };
    });
  }
  function remember() {
    var now = {}; data.jobs.forEach(function (j) { now[j.id] = j.stage; });
    store(SEEN_KEY, JSON.stringify(now));
  }

  function draw(first) {
    var before = null;
    try { before = JSON.parse(store(SEEN_KEY) || 'null'); } catch (e) { before = null; }
    fill(); lines();
    if (first !== false) jumps(before);
    remember();
  }

  function schedule() {
    clearTimeout(timer);
    timer = setTimeout(function () {
      if (document.hidden || root.hidden) { schedule(); return; }
      fetch(root.getAttribute('data-url'), {headers: {'Accept': 'application/json'}})
        .then(function (r) { return r.json(); })
        .then(function (fresh) { data = fresh; draw(true); })
        .catch(function () {})
        .then(schedule);
    }, 60000);
  }

  find.addEventListener('input', function () { fill(); lines(); });
  window.addEventListener('resize', function () { if (!root.hidden) lines(); });
  var start = new URLSearchParams(location.search).get('view') || store(VIEW_KEY) || 'chart';
  show(start === 'network' ? 'network' : 'chart');
})();
