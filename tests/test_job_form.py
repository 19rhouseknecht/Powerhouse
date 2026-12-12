"""1.58.1 — making a job: the form never loads every client (a search box instead), the street address suggests
addresses as it is typed, and a page that fails writes down why for the admins (Bug Reports -> Server errors).
The browser half is skipped where no browser is installed (PW_CHROMIUM may name one)."""
import json
import os
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in, skip  # noqa: E402

m = make_site()
app, db = m.app, m.db
owner = sign_in(m)

with app.app_context():
    people = [m.Client(first_name="Kim", last_name="Doe", email="kim@x.test", phone="(570) 555-0101", address_line1="12 Elm St",
                       city="Sunbury", state="PA", postal_code="17801"),
              m.Client(first_name="Ann", last_name="Kimball", email="ann@x.test", company_name="Kimball Farms"),
              m.Client(first_name="Bob", last_name="Stone", email="bob@x.test", phone="570-555-0199")]
    people += [m.Client(first_name="Pat%d" % i, last_name="Many", email="p%d@x.test" % i) for i in range(30)]
    db.session.add_all(people); db.session.commit()
    kim_id, ann_id, bob_id = people[0].id, people[1].id, people[2].id

# ---- the form names one client, never the whole list ----
page = owner.get("/jobs/new").get_data(as_text=True)
check("Pat7" not in page and "Kim Doe" not in page, "the new-job form does not list every client")
check('name="client_id"' in page and 'id="job-client-search"' in page, "it has a client search box and the hidden client id")
page = owner.get("/jobs/new?client_id=%d" % kim_id).get_data(as_text=True)
check("Kim Doe" in page and 'value="%d"' % kim_id in page and 'data-line1="12 Elm St"' in page, "?client_id= starts with that client picked, address ready")
check("Pat7" not in page, "…and still no one else")

# ---- the lookup ----
def lookup(q):
    return owner.get("/clients/lookup?q=" + q).get_json()["clients"]

found = lookup("kim")
check([c["name"] for c in found][:2] == ["Kim Doe", "Ann Kimball (Kimball Farms)"], "kim finds Kim Doe first, then Kimball")
check(found[0]["line1"] == "12 Elm St" and found[0]["city"] == "Sunbury" and found[0]["postal"] == "17801", "a match carries its address")
check([c["id"] for c in lookup("kimball+farms")] == [ann_id], "the company name is searched")
check([c["id"] for c in lookup("5550199")] == [bob_id], "a phone number is found without its dashes")
check([c["id"] for c in lookup("kim+doe")] == [kim_id], "every word has to match")
check(len(lookup("many")) == 12, "at most 12 come back")
check(lookup("") == [] and lookup("zzzz") == [], "nothing typed or nothing matching gives an empty list")
with app.app_context():
    crew = m.Role.query.filter_by(name="Crew").first() or m.Role(name="Crew", is_admin=False)
    crew.view_jobs = False; db.session.add(crew); db.session.commit()
installer = sign_in(m, "installer", admin=False)
with app.app_context():
    u = m.User.query.filter_by(username="installer").first(); u.role.view_jobs = False; db.session.commit()
r = installer.get("/clients/lookup?q=kim")
check(r.status_code in (302, 403), "somebody without Jobs can't search clients there")

# ---- making and editing a job ----
form = dict(CSRF, client_id=str(kim_id), title="Panel swap", description="200A", address_line1="12 Elm St", city="Sunbury",
            state="PA", postal_code="17801", status="new_request", duration_days="1")
r = owner.post("/jobs/new", data=form)
check(r.status_code == 302 and "/jobs/" in r.headers["Location"], "Create job saves and opens the job")
with app.app_context():
    job = m.Job.query.filter_by(title="Panel swap").one()
    job_id, number = job.id, job.job_number
    check(job.client_id == kim_id, "the picked client is the job's")
check(owner.get("/jobs/%d" % job_id).status_code == 200, "the new job's page opens")
r = owner.post("/jobs/new", data=dict(form, client_id=""))
body = r.get_data(as_text=True)
check(r.status_code == 400 and "Select a client." in body, "no client picked: it says so")
r = owner.post("/jobs/new", data=dict(form, title=""))
body = r.get_data(as_text=True)
check(r.status_code == 400 and "Kim Doe" in body and 'value="%d"' % kim_id in body, "a form sent back keeps the picked client")
page = owner.get("/jobs/%d/edit" % job_id).get_data(as_text=True)
check("Kim Doe" in page and "Pat7" not in page, "editing shows the job's client and no list")
r = owner.post("/jobs/%d/edit" % job_id, data=dict(form, client_id=str(bob_id), title="Panel swap"))
with app.app_context():
    check(r.status_code == 302 and db.session.get(m.Job, job_id).client_id == bob_id, "editing can move the job to another client")

# ---- a server error is written down for the admins ----
app.config["PROPAGATE_EXCEPTIONS"] = False
real = app.view_functions["jobs"]
def boom():
    raise RuntimeError("the test broke the jobs page")
app.view_functions["jobs"] = boom
r = owner.get("/jobs?tab=all")
body = r.get_data(as_text=True)
check(r.status_code == 500 and "Something went wrong" in body, "a failing page says so in plain words")
check("the test broke the jobs page" in body, "an admin sees what went wrong")
r2 = installer.get("/jobs")
check(r2.status_code in (302, 403, 500) and "the test broke" not in r2.get_data(as_text=True), "somebody else is not shown the error's words")
r = owner.get("/jobs", headers={"Accept": "application/json", "X-Requested-With": "fetch"})
check(r.status_code == 500 and "RuntimeError" in (r.get_json() or {}).get("error", ""), "a fetch still gets its JSON answer")
app.view_functions["jobs"] = real
with app.app_context():
    entries = m.server_errors()
check(entries and entries[0]["path"].startswith("/jobs") and entries[0]["user"] == "owner" and "RuntimeError" in entries[0]["error"]
      and "boom" in entries[0]["trace"], "it is recorded: page, person, error and traceback")
page = owner.get("/settings/bug-reports").get_data(as_text=True)
check("Server errors" in page and "the test broke the jobs page" in page, "Bug Reports lists the server errors")
with app.app_context():
    path = m.server_errors_path()
with open(path, "a", encoding="utf-8") as handle:
    for i in range(m.SERVER_ERRORS_KEEP * 2 + 5):
        handle.write(json.dumps({"at": "x", "error": "old %d" % i}) + "\n")
app.view_functions["jobs"] = boom
owner.get("/jobs")
app.view_functions["jobs"] = real
with open(path, encoding="utf-8") as handle:
    check(len(handle.readlines()) <= m.SERVER_ERRORS_KEEP * 2, "only the newest are kept")
app.config["PROPAGATE_EXCEPTIONS"] = None

# ---- in a real browser ----
try:
    from playwright.sync_api import sync_playwright
except ImportError:
    skip("Playwright is not installed: browser checks")
    done()

app.config["TESTING"] = False
with app.app_context():
    user = m.User(username="office", role=m.Role.query.filter_by(is_admin=True).first())
    user.set_password("a-long-password-1"); db.session.add(user); db.session.commit()
import logging  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402
logging.getLogger("werkzeug").setLevel(logging.ERROR)
server = make_server("127.0.0.1", 0, app, threaded=True)
threading.Thread(target=server.serve_forever, daemon=True).start()
BASE = "http://127.0.0.1:%d" % server.server_port

PHOTON = {"features": [
    {"properties": {"type": "street", "name": "Old Reading Road", "city": "Shamokin Township", "state": "Pennsylvania", "postcode": "17860", "countrycode": "US"}},
    {"properties": {"type": "house", "housenumber": "440", "street": "Market Street", "name": "Sunbury Police", "city": "Sunbury", "state": "Pennsylvania", "postcode": "17801", "countrycode": "US"}},
    {"properties": {"type": "street", "name": "Old Reading Road", "city": "Toronto", "state": "Ontario", "countrycode": "CA"}}]}

with sync_playwright() as pw:
    try:
        exe = os.environ.get("PW_CHROMIUM") or None
        browser = pw.chromium.launch(executable_path=exe) if exe else pw.chromium.launch()
    except Exception as exc:  # noqa: BLE001
        skip("no browser to drive (%s)" % str(exc).splitlines()[0][:120])
        done()
    asked = []
    for width, label in ((1280, "desktop"), (390, "phone")):
        ctx = browser.new_context(viewport={"width": width, "height": 900})
        ctx.route("https://photon.komoot.io/**", lambda route: (asked.append(route.request.url), route.fulfill(
            status=200, content_type="application/json", headers={"Access-Control-Allow-Origin": "*"}, body=json.dumps(PHOTON))))
        page = ctx.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(BASE + "/login")
        page.fill("input[name=username]", "office"); page.fill("input[name=password]", "a-long-password-1")
        page.click("form button")
        page.goto(BASE + "/jobs/new")
        page.fill("input[name=title]", "Generator hookup (%s)" % label)
        page.check("input[name=kind][value=residential]")
        page.fill("textarea[name=description]", "Hook up a generator")
        page.click("form .form-actions .btn-primary")
        check(page.url.endswith("/jobs/new") and page.evaluate("document.activeElement.id") == "job-client-search",
              "%s: Create job without a client points at the search box" % label)
        page.type("#job-client-search", "kim", delay=30)
        page.wait_for_selector("#job-client-options .pick-option")
        names = page.locator("#job-client-options .pick-option b").all_text_contents()
        check(names[:2] == ["Kim Doe", "Ann Kimball (Kimball Farms)"], "%s: typing kim lists the matching clients" % label)
        page.keyboard.press("ArrowDown"); page.keyboard.press("Enter")
        check(page.input_value("#job-client") == str(kim_id) and page.input_value("#job-client-search") == "Kim Doe", "%s: the arrow keys and Enter pick one" % label)
        check(page.input_value("#job-address-line1") == "12 Elm St" and page.input_value("#job-postal") == "17801", "%s: a picked client's address fills an empty work address" % label)
        page.fill("#job-client-search", "Kim Do")
        page.dispatch_event("#job-client-search", "input")
        check(page.input_value("#job-client") == "", "%s: changing the name after picking un-picks it" % label)
        page.fill("#job-client-search", "")
        page.type("#job-client-search", "zzz", delay=20)
        page.wait_for_selector("#job-client-options .pick-empty")
        check("No client matches" in page.text_content("#job-client-options"), "%s: no match says so" % label)
        page.fill("#job-client-search", "")
        page.type("#job-client-search", "stone", delay=30)
        page.wait_for_selector("#job-client-options .pick-option")
        page.click("#job-client-options .pick-option")
        check(page.input_value("#job-client") == str(bob_id), "%s: a click picks a client" % label)
        check("12 Elm St" == page.input_value("#job-address-line1"), "%s: an address already typed is left alone" % label)

        page.fill("#job-address-line1", "")
        page.type("#job-address-line1", "1385 Old Reading", delay=30)
        page.wait_for_selector("#job-address-options .pick-option")
        options = page.locator("#job-address-options .pick-option b").all_text_contents()
        check(options == ["1385 Old Reading Road", "440 Market Street"], "%s: address suggestions as you type, US only, the typed house number kept" % label)
        check(asked and "lat=40.86" in asked[-1] and "q=1385%20Old%20Reading" in asked[-1], "%s: it asks near Power House" % label)
        page.click("#job-address-options .pick-option >> nth=0")
        check([page.input_value(s) for s in ("#job-address-line1", "#job-city", "#job-state", "#job-postal")]
              == ["1385 Old Reading Road", "Shamokin Township", "PA", "17860"], "%s: a pick fills street, city, state and ZIP" % label)
        if width < 500:
            wide = page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
            check(wide, "%s: nothing runs off the screen" % label)
        page.click("form .form-actions .btn-primary")
        page.wait_for_url("**/jobs/*")
        with app.app_context():
            job = m.Job.query.filter_by(title="Generator hookup (%s)" % label).first()
            check(job is not None and job.client_id == bob_id and job.postal_code == "17860", "%s: Create job saves it with the picked client and address" % label)
        check(not errors, "%s: no script errors (%s)" % (label, "; ".join(errors)[:200]))
        ctx.close()
    browser.close()
done()
