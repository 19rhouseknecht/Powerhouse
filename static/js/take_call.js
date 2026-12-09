/* Take a call (1.62.0): one screen for the person on the phone.
   - Name: type to find a client (/clients/lookup); a pick fills phone, email and their address; typing past a pick makes a new client.
   - Street: suggestions from Photon (OpenStreetMap, from the browser); a pick fills city, state, ZIP and the map's point.
     An address typed by hand is looked up once it's whole, so the map and the distance still come.
   - The map is a Google Maps embed of the address; the distance from the shop comes from /calls/distance. */
(function () {
  "use strict";
  var desk = document.querySelector("[data-call-desk]");
  if (!desk || !window.PHPick) return;
  var typeahead = window.PHPick.typeahead, STATES = window.PHPick.STATES;
  function $(sel) { return desk.querySelector(sel); }
  var clientId = $("[data-call-client]"), who = $("[data-call-who]"), name = $("#call-name");
  var street = $("#call-street"), city = $("[data-call-city]"), state = $("[data-call-state]"), postal = $("[data-call-postal]"), line2 = $("[data-call-line2]");
  var phone = $("[data-call-phone]"), email = $("[data-call-email]"), lat = $("[data-call-lat]"), lon = $("[data-call-lon]");
  var map = $("[data-call-map]"), mapEmpty = $("[data-call-map-empty]"), distance = $("[data-call-distance]");
  var suggest = desk.getAttribute("data-suggest-url"), token = desk.querySelector('input[name="csrf_token"]').value;
  var picked = clientId.value ? name.value : null;

  function sayWho() { who.textContent = clientId.value ? "Existing client" : (name.value.trim() ? "New client" : ""); who.classList.toggle("is-existing", !!clientId.value); }

  /* ---- who's calling ---- */
  typeahead(name, $("#call-name-list"), function (text) {
    return fetch(desk.getAttribute("data-lookup") + "?q=" + encodeURIComponent(text), {headers: {"Accept": "application/json"}, credentials: "same-origin"})
      .then(function (r) { if (!r.ok) throw new Error(r.status); return r.json(); })
      .then(function (data) {
        return (data.clients || []).map(function (c) { return {label: c.name, detail: [c.address, c.phone, c.email].filter(Boolean).join(" · "), value: c}; });
      });
  }, function (c) {
    clientId.value = c.id; name.value = picked = c.name;
    if (c.phone) phone.value = c.phone;
    if (c.email) email.value = c.email;
    if (c.line1) { street.value = c.line1; line2.value = c.line2 || ""; city.value = c.city || ""; state.value = c.state || "PA"; postal.value = c.postal || ""; lat.value = lon.value = ""; placeChanged(); }
    sayWho(); street.focus();
  }, {none: "", onType: function () {
    if (clientId.value && name.value !== picked) { clientId.value = ""; picked = null; }
    sayWho();
  }});

  /* ---- where ---- */
  function photon(text, limit) {
    return fetch(suggest + "?limit=" + limit + "&lang=en&lat=40.86&lon=-76.8&q=" + encodeURIComponent(text), {headers: {"Accept": "application/json"}})
      .then(function (r) { if (!r.ok) throw new Error(r.status); return r.json(); })
      .then(function (data) { return (data.features || []).filter(function (f) { return ((f.properties || {}).countrycode || "").toUpperCase() === "US"; }); });
  }
  function place(f, number) {
    var p = f.properties || {}, c = (f.geometry || {}).coordinates || [];
    var road = p.street || p.name, house = p.housenumber || (p.street ? "" : number);
    return {line1: (house ? house + " " : "") + road, city: p.city || p.town || p.village || p.district || p.county || "",
            state: STATES[(p.state || "").toLowerCase()] || p.state || "", postal: p.postcode || "", lon: c[0], lat: c[1],
            named: p.street && p.name && p.name !== road ? p.name : ""};
  }
  typeahead(street, $("#call-street-list"), function (text) {
    var number = (text.match(/^\s*(\d+[A-Za-z]?)\s/) || [])[1] || "", seen = {};
    return photon(text, 6).then(function (found) {
      return found.filter(function (f) { var p = f.properties || {}; return p.street || p.type === "street"; }).map(function (f) {
        var a = place(f, number), detail = [a.city, [a.state, a.postal].filter(Boolean).join(" ")].filter(Boolean).join(", ");
        return {label: a.line1, detail: (a.named ? a.named + " · " : "") + detail, value: a};
      }).filter(function (item) { var key = item.label + "|" + item.detail; if (seen[key]) return false; seen[key] = true; return true; });
    });
  }, function (a) {
    street.value = a.line1; city.value = a.city; if (a.state) state.value = a.state; if (a.postal) postal.value = a.postal;
    lat.value = a.lat != null ? a.lat : ""; lon.value = a.lon != null ? a.lon : "";
    placeChanged(true);
    desk.querySelector('input[name="title"]').focus();
  }, {min: 4, wait: 300});

  function address() {
    return [street.value.trim(), line2.value.trim(), city.value.trim(), [state.value.trim(), postal.value.trim()].filter(Boolean).join(" ")].filter(Boolean).join(", ");
  }
  var shown = "", measured = "", timer = null, asked = 0;
  function showMap() {
    var where = address();
    if (!street.value.trim() || !city.value.trim()) { map.removeAttribute("src"); map.classList.remove("is-on"); mapEmpty.hidden = false; distance.hidden = true; shown = ""; return; }
    if (where === shown) return;
    shown = where;
    map.src = "https://www.google.com/maps?q=" + encodeURIComponent(where) + "&z=14&output=embed";
    map.classList.add("is-on"); mapEmpty.hidden = true;
  }
  function say(text, bad) { distance.hidden = false; distance.textContent = text; distance.classList.toggle("is-bad", !!bad); }
  function measure() {
    var key = lat.value + "," + lon.value;
    if (!lat.value || !lon.value || key === measured) return;
    measured = key;
    var body = new URLSearchParams({csrf_token: token, lat: lat.value, lon: lon.value}), mine = ++asked;
    say("Measuring the drive…");
    fetch(desk.getAttribute("data-distance-url"), {method: "POST", body: body, credentials: "same-origin", headers: {"Accept": "application/json"}})
      .then(function (r) { return r.json().catch(function () { return {error: "The site didn't answer (" + r.status + ")."}; }); })
      .then(function (data) {
        if (mine !== asked) return;
        if (data.error) { measured = ""; say(data.error, true); return; }
        var h = Math.floor(data.minutes / 60), m = data.minutes % 60;
        say(data.miles + " mi from the shop · about " + (h ? h + " hr " + (m ? m + " min" : "") : m + " min") + " drive");
      })
      .catch(function () { if (mine === asked) { measured = ""; say("Couldn't measure the distance right now.", true); } });
  }
  /* an address typed by hand (or a client's address on file) is found on the map once it's whole */
  function locate() {
    if (lat.value && lon.value) { measure(); return; }
    if (!street.value.trim() || !city.value.trim()) return;
    var mine = ++asked, where = address();
    photon(where, 1).then(function (found) {
      if (mine !== asked || where !== address() || !found.length) return;
      var c = (found[0].geometry || {}).coordinates || [];
      if (c.length === 2) { lon.value = c[0]; lat.value = c[1]; measure(); }
    }).catch(function () {});
  }
  function placeChanged(fromPick) {
    showMap();
    clearTimeout(timer);
    timer = setTimeout(locate, fromPick ? 0 : 700);
  }
  [street, line2, city, state, postal].forEach(function (input) {
    input.addEventListener("input", function () { lat.value = lon.value = ""; measured = ""; distance.hidden = true; clearTimeout(timer); timer = setTimeout(function () { showMap(); locate(); }, 700); });
  });

  $("[data-call-clear]").addEventListener("click", function () {
    desk.querySelectorAll("input:not([type=hidden]), textarea").forEach(function (f) { f.value = f.name === "state" ? "PA" : ""; });
    clientId.value = lat.value = lon.value = ""; picked = null; measured = shown = "";
    sayWho(); showMap(); name.focus();
  });
  sayWho();
  if (street.value.trim()) placeChanged(true);
})();
