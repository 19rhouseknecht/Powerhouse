/* The schedule (1.63.0): click a day's ＋ (or an empty spot on the day) to put a job on it.
   The box lists jobs waiting to be scheduled; typing searches every open job (/schedule/jobs.json). Pick a job, what it is,
   the times, how many working days, and who's going. The job's assigned person is ticked for you. */
(function () {
  "use strict";
  var dialog = document.querySelector("[data-assign-dialog]");
  if (!dialog) return;
  var form = dialog.querySelector("form"), search = dialog.querySelector("[data-assign-search]"), list = dialog.querySelector("[data-assign-jobs]");
  var jobInput = dialog.querySelector("[data-assign-job]"), dateInput = dialog.querySelector("[data-assign-date]"), title = dialog.querySelector("[data-assign-title]");
  var save = dialog.querySelector("[data-assign-save]"), said = dialog.querySelector("[data-assign-said]");
  var people = Array.prototype.slice.call(dialog.querySelectorAll("[data-assign-person]"));
  var timer = null, asked = 0;
  var matLine = dialog.querySelector("[data-assign-materials]"), override = dialog.querySelector("[data-assign-override]");
  var what = form.querySelector("select[name=what]"), picked = null;

  function materials() {                     // 1.69.0: work waits for the materials, unless "Schedule anyway" is ticked
    var waiting = picked && picked.materials_ready === false && (!what || what.value === "Work");
    matLine.hidden = override.hidden = !waiting;
    matLine.textContent = waiting ? "Waiting on materials: " + picked.materials + "." : "";
    if (!waiting) override.querySelector("input").checked = false;
  }
  if (what) what.addEventListener("change", materials);

  function ready() {
    var who = people.some(function (p) { return p.checked; });
    save.disabled = !(jobInput.value && who);
    said.textContent = !jobInput.value ? "Pick a job." : (!who ? "Tick who's going." : "");
  }
  function draw(jobs) {
    list.replaceChildren();
    if (!jobs.length) { var none = document.createElement("li"); none.className = "assign-none"; none.textContent = "No open job matches."; list.append(none); return; }
    jobs.forEach(function (j) {
      var li = document.createElement("li"), b = document.createElement("button");
      b.type = "button"; b.className = "assign-job"; b.setAttribute("role", "option"); b.dataset.id = j.id;
      var strong = document.createElement("strong"); strong.textContent = "#" + j.number + " · " + j.client;
      var span = document.createElement("span"); span.textContent = j.title;
      var small = document.createElement("small"); small.textContent = [j.status, j.materials, j.address].filter(Boolean).join(" · ");
      b.append(strong, span, small);
      b.addEventListener("click", function () {
        jobInput.value = j.id; picked = j; materials();
        list.querySelectorAll(".assign-job").forEach(function (x) { x.classList.toggle("is-picked", x === b); x.setAttribute("aria-selected", x === b ? "true" : "false"); });
        if (j.assigned && !people.some(function (p) { return p.checked; })) people.forEach(function (p) { p.checked = String(p.value) === String(j.assigned); });
        ready();
      });
      if (String(j.id) === jobInput.value) b.classList.add("is-picked");
      li.append(b); list.append(li);
    });
  }
  function find() {
    var mine = ++asked;
    fetch(form.getAttribute("data-jobs-url") + "?q=" + encodeURIComponent(search.value.trim()), {credentials: "same-origin", headers: {"Accept": "application/json"}})
      .then(function (r) { if (!r.ok) throw new Error(r.status); return r.json(); })
      .then(function (data) { if (mine === asked) draw(data.jobs || []); })
      .catch(function () { if (mine === asked) { list.replaceChildren(); said.textContent = "Couldn't load the jobs. Refresh the page and try again."; } });
  }
  function open(day, label) {
    dateInput.value = day; title.textContent = label;
    jobInput.value = ""; search.value = ""; picked = null; materials(); people.forEach(function (p) { p.checked = false; });
    ready(); find();
    if (dialog.showModal) dialog.showModal(); else dialog.setAttribute("open", "");
    search.focus();
  }
  document.addEventListener("click", function (event) {
    var button = event.target.closest("[data-assign-day]");
    if (button) { open(button.getAttribute("data-assign-day"), button.getAttribute("data-assign-label")); return; }
    var cell = event.target.closest(".calendar-day");                 // an empty spot on a day works too
    if (cell && !event.target.closest("a, form, button")) {
      var add = cell.querySelector("[data-assign-day]");
      if (add) open(add.getAttribute("data-assign-day"), add.getAttribute("data-assign-label"));
    }
  });
  search.addEventListener("input", function () { clearTimeout(timer); timer = setTimeout(find, 200); });
  search.addEventListener("keydown", function (event) { if (event.key === "Enter") { event.preventDefault(); var first = list.querySelector(".assign-job"); if (first) first.click(); } });
  people.forEach(function (p) { p.addEventListener("change", ready); });
  dialog.querySelector("[data-assign-close]").addEventListener("click", function () { dialog.close ? dialog.close() : dialog.removeAttribute("open"); });
  dialog.addEventListener("click", function (event) { if (event.target === dialog && dialog.close) dialog.close(); });     // a click outside the box
  document.querySelectorAll("[data-confirm-remove]").forEach(function (f) {
    f.addEventListener("submit", function (event) { if (!window.confirm(f.getAttribute("data-confirm-remove"))) event.preventDefault(); });
  });
})();
