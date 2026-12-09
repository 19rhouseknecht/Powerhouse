/* The job form's two type-ahead boxes (1.58.1):
   - Client: types into a search box, asks /clients/lookup, a pick sets the hidden client_id (and its address);
   - Street address: suggestions from Photon (OpenStreetMap's free address search, called from the browser),
     a pick fills street, city, state and ZIP. Nothing here is required: typing an address by hand still works. */
(function () {
  "use strict";

  var STATES = {alabama: "AL", alaska: "AK", arizona: "AZ", arkansas: "AR", california: "CA", colorado: "CO", connecticut: "CT",
    delaware: "DE", "district of columbia": "DC", florida: "FL", georgia: "GA", hawaii: "HI", idaho: "ID", illinois: "IL", indiana: "IN",
    iowa: "IA", kansas: "KS", kentucky: "KY", louisiana: "LA", maine: "ME", maryland: "MD", massachusetts: "MA", michigan: "MI",
    minnesota: "MN", mississippi: "MS", missouri: "MO", montana: "MT", nebraska: "NE", nevada: "NV", "new hampshire": "NH",
    "new jersey": "NJ", "new mexico": "NM", "new york": "NY", "north carolina": "NC", "north dakota": "ND", ohio: "OH", oklahoma: "OK",
    oregon: "OR", pennsylvania: "PA", "rhode island": "RI", "south carolina": "SC", "south dakota": "SD", tennessee: "TN", texas: "TX",
    utah: "UT", vermont: "VT", virginia: "VA", washington: "WA", "west virginia": "WV", wisconsin: "WI", wyoming: "WY"};

  /* One type-ahead list under an input: fetch(text) -> Promise of [{label, detail, value}], pick(value). */
  function typeahead(input, list, fetchFor, pick, opts) {
    opts = opts || {};
    var timer = null, asked = 0, items = [], active = -1;
    function close() { list.hidden = true; list.replaceChildren(); items = []; active = -1; input.setAttribute("aria-expanded", "false"); }
    function mark(i) {
      active = i;
      Array.prototype.forEach.call(list.children, function (li, n) { li.classList.toggle("is-active", n === i); li.setAttribute("aria-selected", n === i ? "true" : "false"); });
      if (i >= 0 && list.children[i]) { input.setAttribute("aria-activedescendant", list.children[i].id); list.children[i].scrollIntoView({block: "nearest"}); }
    }
    function choose(i) { var item = items[i]; if (!item) return; close(); pick(item.value); }
    function show(found, said) {
      list.replaceChildren(); items = found; active = -1;
      if (!found.length) {
        if (!said) { close(); return; }
        var none = document.createElement("li"); none.className = "pick-empty"; none.textContent = said; list.append(none);
      }
      found.forEach(function (item, i) {
        var li = document.createElement("li"); li.id = list.id + "-" + i; li.setAttribute("role", "option"); li.className = "pick-option";
        var b = document.createElement("b"); b.textContent = item.label; li.append(b);
        if (item.detail) { var small = document.createElement("small"); small.textContent = item.detail; li.append(small); }
        li.addEventListener("mousedown", function (event) { event.preventDefault(); choose(i); });
        list.append(li);
      });
      list.hidden = false; input.setAttribute("aria-expanded", "true");
    }
    input.addEventListener("input", function () {
      if (opts.onType) opts.onType();
      clearTimeout(timer);
      var text = input.value.trim();
      if (text.length < (opts.min || 2)) { close(); return; }
      timer = setTimeout(function () {
        var mine = ++asked;
        fetchFor(text).then(function (found) { if (mine === asked && document.activeElement === input) show(found, opts.none); })
          .catch(function () { if (mine === asked) close(); });
      }, opts.wait || 250);
    });
    input.addEventListener("keydown", function (event) {
      if (list.hidden || !items.length) return;
      if (event.key === "ArrowDown") { event.preventDefault(); mark(Math.min(active + 1, items.length - 1)); }
      else if (event.key === "ArrowUp") { event.preventDefault(); mark(Math.max(active - 1, 0)); }
      else if (event.key === "Enter") { if (active >= 0 || items.length === 1) { event.preventDefault(); choose(active >= 0 ? active : 0); } }
      else if (event.key === "Escape") { close(); }
    });
    input.addEventListener("blur", function () { setTimeout(close, 150); });
  }

  window.PHPick = {typeahead: typeahead, STATES: STATES};      // the Take a call page uses the same lists (1.62.0)

  /* ---- Client ---- */
  var clientBox = document.querySelector("[data-client-pick]");
  if (clientBox) {
    var hidden = clientBox.querySelector('input[name="client_id"]'), search = clientBox.querySelector(".pick-input");
    var clientList = clientBox.querySelector(".pick-list"), note = clientBox.querySelector("[data-pick-note]");
    var picked = search.value;
    var KEYS = ["line1", "line2", "city", "state", "postal"];
    typeahead(search, clientList, function (text) {
      return fetch(clientBox.getAttribute("data-lookup") + "?q=" + encodeURIComponent(text), {headers: {"Accept": "application/json"}, credentials: "same-origin"})
        .then(function (r) { if (!r.ok) throw new Error(r.status); return r.json(); })
        .then(function (data) {
          return (data.clients || []).map(function (c) {
            return {label: c.name, detail: [c.address, c.phone, c.email].filter(Boolean).join(" · "), value: c};
          });
        });
    }, function (c) {
      hidden.value = c.id; search.value = picked = c.name;
      KEYS.forEach(function (key) { hidden.dataset[key] = c[key] || ""; });
      note.textContent = c.address || "No primary address on file";
      search.setCustomValidity("");
      hidden.dispatchEvent(new CustomEvent("client:picked", {bubbles: true}));
    }, {none: "No client matches. Check the spelling, or add them as a new client.", onType: function () {
      if (hidden.value && search.value !== picked) { hidden.value = ""; KEYS.forEach(function (key) { delete hidden.dataset[key]; }); note.textContent = "Pick the client from the list."; }
    }});
    /* the browser's own check: empty is "required"; typed but not picked from the list is not a client yet */
    function judge() { search.setCustomValidity(search.value.trim() && !hidden.value ? "Pick the client from the list as you type." : ""); }
    search.addEventListener("input", judge);
    hidden.addEventListener("client:picked", judge);
    judge();
  }

  /* ---- Street address ---- */
  var addressBox = document.querySelector("[data-address-pick]");
  if (addressBox) {
    var line1 = addressBox.querySelector(".pick-input"), addressList = addressBox.querySelector(".pick-list");
    var url = addressBox.getAttribute("data-suggest-url");
    function set(id, value) { var f = document.getElementById(id); if (f && value != null) { f.value = value; f.dispatchEvent(new Event("change", {bubbles: true})); } }
    typeahead(line1, addressList, function (text) {
      var number = (text.match(/^\s*(\d+[A-Za-z]?)\s/) || [])[1] || "";
      var q = url + "?limit=6&lang=en&lat=40.86&lon=-76.8&q=" + encodeURIComponent(text);   // nearer Power House first
      return fetch(q, {headers: {"Accept": "application/json"}}).then(function (r) { if (!r.ok) throw new Error(r.status); return r.json(); })
        .then(function (data) {
          var seen = {};
          return (data.features || []).map(function (f) { return f.properties || {}; })
            .filter(function (p) { return (p.countrycode || "").toUpperCase() === "US" && (p.street || p.type === "street"); })
            .map(function (p) {
              var street = p.street || p.name;
              var house = p.housenumber || (p.street ? "" : number);
              var state = STATES[(p.state || "").toLowerCase()] || p.state || "";
              var city = p.city || p.town || p.village || p.district || p.county || "";
              var lineOne = (house ? house + " " : "") + street;
              var detail = [city, [state, p.postcode].filter(Boolean).join(" ")].filter(Boolean).join(", ");
              return {label: lineOne, detail: (p.street && p.name && p.name !== street ? p.name + " · " : "") + detail,
                      value: {line1: lineOne, city: city, state: state, postal: p.postcode || ""}};
            })
            .filter(function (item) { var key = item.label + "|" + item.detail; if (seen[key]) return false; seen[key] = true; return true; });
        });
    }, function (a) {
      set("job-address-line1", a.line1); set("job-city", a.city); set("job-state", a.state);
      if (a.postal) set("job-postal", a.postal);
    }, {min: 4, wait: 300});
  }
})();
