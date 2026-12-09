"""1.62.0 — Take a call (the user, Dec 9, 2026: "a sidebar page for our crm who takes calls all day. she can quickly type a client
name or select one. enter an address have it show a live map and how far away it is, and be able to enter a description ... this
would make a client and a job under that client. it all has to be on one page that isnt scrollable"). The map service, Photon and
Google are pretend; the browser half drives the page at a laptop's size and checks nothing scrolls."""
import json
import os
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in, skip  # noqa: E402

m = make_site()
app, db = m.app, m.db
owner = sign_in(m)
LOOKUPS = []


def geocode(address):
    LOOKUPS.append(address)
    return 40.86, -76.80                      # the shop


m.geocode_us_address = geocode
with app.app_context():
    kim = m.Client(first_name="Kim", last_name="Doe", phone="570-555-0101", email="kim@example.test", address_line1="9 Oak Ln", city="Lititz",
                   state="PA", postal_code="17543")
    db.session.add(kim); db.session.commit(); kim_id = kim.id

page = owner.get("/calls").get_data(as_text=True)
check(page.count('href="/calls"') == 1 and "Take a call" in page, "Take a call is in the sidebar")
check('name="client_name"' in page and 'name="address_line1"' in page and 'name="description"' in page and "data-call-map" in page,
      "one page: who's calling, where, what about, and the map")
check(not LOOKUPS, "opening the page asks no map service")

# how far: the shop is looked up once and kept
r = owner.post("/calls/distance", data=dict(CSRF, lat="40.96", lon="-76.80"))
d = r.get_json()
check(r.status_code == 200 and 8 < d["miles"] < 9 and d["minutes"] in (11, 12), "a picked address says how far it is from the shop (%s mi, %s min)" % (d.get("miles"), d.get("minutes")))
owner.post("/calls/distance", data=dict(CSRF, lat="41.0", lon="-76.8"))
check(len(LOOKUPS) == 1, "the shop's place is looked up once, then kept")
check(owner.post("/calls/distance", data=dict(CSRF)).status_code == 400, "no place, no answer")

# a new caller: a client and a job under them
r = owner.post("/calls", data=dict(CSRF, client_name="Sam  Rivera", phone="570-555-0199", email="", address_line1="12 River Rd", city="Sunbury",
                                   state="PA", postal_code="17801", lat="40.96", lon="-76.80", title="",
                                   description="Half the outlets in the kitchen stopped working this morning.\nHas a 100A panel."))
with app.app_context():
    sam = m.Client.query.filter_by(last_name="Rivera").one()
    job = m.Job.query.filter_by(client_id=sam.id).one()
    check(r.status_code == 302 and "made=%d" % job.id in r.headers["Location"], "saving goes back to a clear page for the next call")
    check(sam.first_name == "Sam" and sam.phone == "570-555-0199" and sam.address_line1 == "12 River Rd" and sam.lead_source == "Phone call",
          "a new caller becomes a client, with their phone and address")
    check(job.title == "Half the outlets in the kitchen stopped working this morning." and "100A panel" in job.description and job.status == "new_request"
          and job.job_number and job.city == "Sunbury", "and a job under them: the description's first line is its title")
    check(job.drive_distance_miles and 8 < job.drive_distance_miles < 9 and job.drive_minutes, "the job keeps how far it is")
    job_id = job.id
page = owner.get("/calls?made=%d" % job_id).get_data(as_text=True)
check("Saved Sam Rivera" in page and "/jobs/%d" % job_id in page, "the next call's page says what was saved, with a link to the job")

# an existing caller picked from the list: no second client
r = owner.post("/calls", data=dict(CSRF, client_id=str(kim_id), client_name="Kim Doe", phone="", address_line1="200 Hill St", city="Lititz",
                                   state="PA", postal_code="17543", title="Generator quote", description="Wants a whole-home generator."))
with app.app_context():
    check(m.Client.query.filter_by(last_name="Doe").count() == 1, "a picked client is used, never made again")
    job = m.Job.query.filter_by(title="Generator quote").one()
    check(job.client_id == kim_id and job.address_line1 == "200 Hill St" and db.session.get(m.Client, kim_id).address_line1 == "9 Oak Ln",
          "the job is at the address typed; the client's own address stays")
    check(job.drive_minutes is None, "without a point on the map the distance is left for the quote to work out")

for bad, said in ((dict(client_name="", address_line1="1 A St", city="X", description="d"), "the caller"),
                  (dict(client_name="Al", address_line1="", city="X", description="d"), "street address"),
                  (dict(client_name="Al", address_line1="1 A St", city="X", description="", title=""), "calling about")):
    r = owner.post("/calls", data=dict(CSRF, **bad))
    check(r.status_code == 400 and said in r.get_data(as_text=True) and 'value="%s"' % bad["client_name"] in r.get_data(as_text=True),
          "missing %s: said, and what was typed stays" % said)
with app.app_context():
    check(m.Client.query.count() == 2, "nothing is saved from a call that isn't finished")

# ---------------------------------------------------------------- the browser
try:
    from playwright.sync_api import sync_playwright
except ImportError:
    skip("Playwright is not installed: the page was not driven")
    done()
app.config["TESTING"] = False
import logging  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402
logging.getLogger("werkzeug").setLevel(logging.ERROR)
site = make_server("127.0.0.1", 0, app, threaded=True)
threading.Thread(target=site.serve_forever, daemon=True).start()
base = "http://127.0.0.1:%d" % site.server_port
PHOTON = {"type": "FeatureCollection", "features": [
    {"geometry": {"type": "Point", "coordinates": [-76.79, 40.95]},
     "properties": {"countrycode": "US", "housenumber": "45", "street": "Market St", "city": "Sunbury", "state": "Pennsylvania", "postcode": "17801", "type": "house"}}]}
MAPS = []
with sync_playwright() as pw:
    exe = os.environ.get("PW_CHROMIUM") or None
    try:
        browser = pw.chromium.launch(executable_path=exe) if exe else pw.chromium.launch()
    except Exception as exc:  # noqa: BLE001
        skip("no browser (%s)" % str(exc).splitlines()[0][:100]); done()
    for size in ({"width": 1366, "height": 768}, {"width": 1280, "height": 720}):
        page = browser.new_page(viewport=size)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.route("https://photon.komoot.io/**", lambda route: route.fulfill(status=200, body=json.dumps(PHOTON), content_type="application/json"))
        page.route("https://www.google.com/maps**", lambda route: (MAPS.append(route.request.url), route.fulfill(status=200, body="<html><body>map</body></html>", content_type="text/html")))
        page.goto(base + "/login"); page.fill("input[name=username]", "owner"); page.fill("input[name=password]", "a-long-password-1"); page.click("form button")
        page.goto(base + "/calls")
        fits = page.evaluate("() => document.documentElement.scrollHeight <= window.innerHeight + 1 && document.querySelector('.call-desk').getBoundingClientRect().bottom <= window.innerHeight")
        check(fits, "at %dx%d the whole page fits on the screen: nothing to scroll" % (size["width"], size["height"]))
        page.close()
    page = browser.new_page(viewport={"width": 1366, "height": 768})
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.route("https://photon.komoot.io/**", lambda route: route.fulfill(status=200, body=json.dumps(PHOTON), content_type="application/json"))
    page.route("https://www.google.com/maps**", lambda route: (MAPS.append(route.request.url), route.fulfill(status=200, body="<html><body>map</body></html>", content_type="text/html")))
    page.goto(base + "/login"); page.fill("input[name=username]", "owner"); page.fill("input[name=password]", "a-long-password-1"); page.click("form button")
    page.goto(base + "/calls")
    check(page.evaluate("document.activeElement.id") == "call-name", "the name box is ready to type in")
    page.locator("#call-name").press_sequentially("Kim", delay=30)
    page.locator("#call-name-list .pick-option").first.wait_for(timeout=5000)
    page.locator("#call-name").press("Enter")
    check(page.input_value("[data-call-client]") == str(kim_id) and page.input_value("[data-call-phone]") == "570-555-0101"
          and "Existing client" in page.inner_text("[data-call-who]"), "typing a name finds the client; Enter picks them and fills their phone")
    page.wait_for_function("document.querySelector('[data-call-map]').src.includes('9%20Oak%20Ln')", timeout=5000)
    check(True, "their address on file shows on the map at once")
    page.fill("#call-street", "")
    page.locator("#call-street").press_sequentially("45 Market", delay=30)
    page.locator("#call-street-list .pick-option").first.wait_for(timeout=5000)
    page.locator("#call-street-list .pick-option").first.dispatch_event("mousedown")
    check(page.input_value("[data-call-city]") == "Sunbury" and page.input_value("[data-call-postal]") == "17801" and page.input_value("[data-call-lat]") == "40.95",
          "picking a suggested address fills the city, ZIP and its place")
    page.wait_for_function("document.querySelector('[data-call-distance]').textContent.includes('mi from the shop')", timeout=5000)
    check("min drive" in page.inner_text("[data-call-distance]") and "45%20Market%20St" in page.get_attribute("[data-call-map]", "src"),
          "the map moves to it and says how far it is and how long the drive is")
    page.fill("textarea[name=description]", "Breaker keeps tripping in the garage.")
    if os.environ.get("SHOT"):
        page.screenshot(path=os.environ["SHOT"])
    page.click("button:has-text('Save the client')")
    page.wait_for_url("**/calls?made=*", timeout=8000)
    with app.app_context():
        job = m.Job.query.filter_by(title="Breaker keeps tripping in the garage.").one()
        check(job.client_id == kim_id and job.address_line1 == "45 Market St" and job.drive_distance_miles, "Save makes the job under the picked client, with the distance")
    check(page.input_value("#call-name") == "" and "Saved Kim Doe" in page.content(), "and the page is clear for the next call")
    page.fill("#call-name", "Someone"); page.click("[data-call-clear]")
    check(page.input_value("#call-name") == "" and page.input_value("[data-call-state]") == "PA", "Clear empties everything")
    check(not errors, "no script errors%s" % ("" if not errors else ": " + "; ".join(errors[:3])))
    browser.close()
site.shutdown()
done()
