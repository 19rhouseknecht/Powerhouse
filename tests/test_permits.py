"""1.102.0 — Permits & inspections on a job, kept by area (the user, Dec 16, 2026: "a spot on each job that if it requires a permit or
inspection sort of check boxes ... who that inspector will be, if weve used them before ... whats required of us, how much it will cost.
Just sort of per area so if i fill out the information for a job in berwick, if i do another job in berwick i can see how much that will
cost")."""
import os
import sys
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in, skip  # noqa: E402

m = make_site()
app, db = m.app, m.db
owner = sign_in(m)

key = m.permit_area_key
check(key("Berwick", "PA") == key("berwick borough", "pa") == key("Berwick Boro", "Pennsylvania") == "berwick|pa", "Berwick, Berwick Borough and Berwick Boro are one area")
check(key("Briar Creek Twp", "PA") == key("Briar Creek Township", "PA") != key("Briar Creek", "PA"), "a township is its own area, Twp or Township")
check(key("City of Bloomsburg", "PA") == key("Bloomsburg", "PA"), "\"City of\" is dropped")
check(key("", "PA") == "" and key("  ,", "PA") == "", "no town, no area")
check(m.clean_cost("$1,250") == 1250.0 and m.clean_cost("") is None and m.clean_cost("abc") == "bad" and m.clean_cost("-5") == "bad", "costs are read as typed")

with app.app_context():
    client = m.Client(first_name="Ann", last_name="Berwick", email="ann@example.test")
    db.session.add(client)
    db.session.flush()
    first = m.Job(client=client, title="Panel upgrade", job_number=501, city="Berwick", state="PA")
    second = m.Job(client=client, title="Generator install", job_number=502, city="Berwick Borough", state="PA")
    other = m.Job(client=client, title="Shop lights", job_number=503, city="Bloomsburg", state="PA")
    nocity = m.Job(client=client, title="Somewhere", job_number=504, city="", state="PA")
    db.session.add_all([first, second, other, nocity])
    db.session.commit()
    first_id, second_id, other_id, nocity_id = first.id, second.id, other.id, nocity.id

page = owner.get(f"/jobs/{first_id}").get_data(as_text=True)
check('id="permits"' in page and "Permits &amp; inspections" in page, "a job has a Permits & inspections section")
check("Nothing saved for Berwick yet" in page, "a new area says nothing is saved yet")
check('name="needs_permit"' in page and 'name="needs_inspection"' in page, "check boxes for a permit and an inspection")
check("The job has no city yet" in owner.get(f"/jobs/{nocity_id}").get_data(as_text=True), "a job without a city asks for the town")

r = owner.post(f"/jobs/{first_id}/permits", data=dict(CSRF, needs_permit="1", needs_inspection="1", area="Berwick", state="PA", status="applied",
               permit_number="B-2026-14", permit_cost="$150", inspection_cost="85", inspection_on="2026-12-22", inspector_id="new",
               new_inspector_name="Bob Keller", new_inspector_agency="Code Inspections Inc", new_inspector_phone="570-555-0101",
               new_inspector_notes="Wants the panel schedule filled in", area_sent="1", area_was="berwick|pa",
               area_requirements="Permit before any service change. Rough-in and final inspection.", area_office="Berwick Borough office, 570-555-0100",
               notes="Called them Monday"))
check(r.status_code == 302 and r.headers["Location"].endswith("#permits"), "saving comes back to the section")
with app.app_context():
    p = m.JobPermit.query.filter_by(job_id=first_id).one()
    check(p.needs_permit and p.needs_inspection and p.permit_cost == 150 and p.inspection_cost == 85 and p.total_cost == 235, "the boxes and costs are saved")
    check(p.status == "applied" and p.permit_number == "B-2026-14" and p.inspection_on == date(2026, 12, 22) and p.area_key == "berwick|pa", "status, number, day and area are saved")
    bob = m.Inspector.query.one()
    check(p.inspector_id == bob.id and bob.phone == "570-555-0101" and bob.area_key == "berwick|pa", "a new inspector is made and named on the job")
    area = m.PermitArea.query.filter_by(key="berwick|pa").one()
    check(area.requirements.startswith("Permit before") and "570-555-0100" in area.office, "what Berwick requires is kept on the area")
    bob_id = bob.id

page = owner.get(f"/jobs/{second_id}").get_data(as_text=True)
check("What we know about Berwick Borough" in page and "Permit before any service change" in page, "the next Berwick job shows what Berwick requires")
check("$150.00 last time" in page and "$85.00 last time" in page, "and what the permit and inspection cost last time")
check("#501 Panel upgrade" in page, "and the other job there")
check("Bob Keller" in page and "used on 1 job" in page and "here before" in page, "Bob is offered first: used on 1 job, here before")
check("Nothing saved for" in owner.get(f"/jobs/{other_id}").get_data(as_text=True), "Bloomsburg knows nothing of Berwick")

owner.post(f"/jobs/{second_id}/permits", data=dict(CSRF, needs_permit="1", area="Berwick Borough", state="PA", permit_cost="250",
           inspector_id=str(bob_id), area_sent="1", area_was="berwick|pa", area_requirements="Permit before any service change. Rough-in and final inspection.",
           area_office="Berwick Borough office, 570-555-0100"))
page = owner.get(f"/jobs/{first_id}").get_data(as_text=True)
check("$250.00 last time" in page, "the first job now sees the second's cost")
with app.app_context():
    check(m.Inspector.query.count() == 1 and m.PermitArea.query.count() == 1, "no inspector or area is doubled")

r = owner.post(f"/jobs/{first_id}/permits", data=dict(CSRF, needs_permit="1", area="Berwick", permit_cost="lots", area_sent="1", area_was="berwick|pa"))
with app.app_context():
    check(m.JobPermit.query.filter_by(job_id=first_id).one().permit_cost == 150, "a cost that isn't a number changes nothing")

# The area box shows one area's words: after the area is changed it never writes them onto the new area.
owner.post(f"/jobs/{other_id}/permits", data=dict(CSRF, needs_permit="1", area="Briar Creek Twp", state="PA", area_sent="1", area_was="bloomsburg|pa",
           area_requirements="Bloomsburg's words", area_office=""))
with app.app_context():
    check(m.PermitArea.query.filter_by(key="briar creek township|pa").first() is None, "a changed area never takes the old area's words")
    check(m.JobPermit.query.filter_by(job_id=other_id).one().area_key == "briar creek township|pa", "the job moves to its township")

page = owner.get("/permits").get_data(as_text=True)
check("Berwick" in page and "Briar Creek Twp" in page and "Bob Keller" in page, "the Permits page lists the areas and inspectors")
check("used on 2 jobs" in page, "and how often each inspector was used")
check("#501 Panel upgrade" in page and "#502 Generator install" in page, "and the jobs still waiting on a permit or inspection")
check('href="/permits"' in owner.get("/jobs").get_data(as_text=True), "the sidebar links to Permits")

owner.post("/permits/area", data=dict(CSRF, key="", name="Salem Township", state="PA", requirements="Third-party inspector only", office=""))
owner.post("/permits/inspectors", data=dict(CSRF, name="Pat Ruiz", agency="", phone="", email="", area="Salem Township", state="PA", notes=""))
owner.post(f"/permits/inspectors/{bob_id}", data=dict(CSRF, name="Bob Keller", agency="Code Inspections Inc", phone="570-555-0199", email="", notes="", active="0"))
with app.app_context():
    check(m.PermitArea.query.filter_by(key="salem township|pa").one().requirements == "Third-party inspector only", "an area can be added on the Permits page")
    check(m.Inspector.query.filter_by(name="Pat Ruiz").one().area_key == "salem township|pa", "an inspector can be added there")
    bob = db.session.get(m.Inspector, bob_id)
    check(not bob.active and bob.phone == "570-555-0199" and m.JobPermit.query.filter_by(inspector_id=bob_id).count() == 2, "taking Bob off the list keeps him on his jobs")
page = owner.get(f"/jobs/{first_id}").get_data(as_text=True)
check("Bob Keller" in page, "a job still shows its inspector after they're taken off the list")
check("Bob Keller" not in owner.get(f"/jobs/{nocity_id}").get_data(as_text=True), "other jobs no longer offer him")

# The job page asks a handful of queries for the section, however many jobs an area has.
from sqlalchemy import event  # noqa: E402
with app.app_context():
    for n in range(30):
        job = m.Job(client_id=db.session.get(m.Client, client.id).id, title="More %d" % n, job_number=600 + n, city="Berwick", state="PA")
        db.session.add(job)
        db.session.flush()
        db.session.add(m.JobPermit(job_id=job.id, area="Berwick", state="PA", area_key="berwick|pa", needs_permit=True, permit_cost=100 + n))
    db.session.commit()
count = {"n": 0}
with app.app_context():
    engine = db.engine
event.listen(engine, "before_cursor_execute", lambda *a, **k: count.__setitem__("n", count["n"] + 1))
owner.get(f"/jobs/{second_id}")
check(count["n"] <= 40, "the job page stays quick with 30 jobs in the area (%d queries)" % count["n"])
# ======== in a browser ========
try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None
if sync_playwright is None:
    skip("browser check: Playwright is not installed")
else:
    import threading
    from werkzeug.serving import make_server
    server = make_server("127.0.0.1", 0, app, threaded=True); port = server.server_port
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d" % port
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.environ.get("PW_CHROMIUM") or None)
            page = browser.new_page(viewport={"width": 1366, "height": 800})
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(base + "/login")
            page.fill('input[name="username"]', "owner"); page.fill('input[name="password"]', "a-long-password-1")
            page.click('button[type="submit"]'); page.wait_for_load_state()
            page.goto(base + "/jobs/%d#permits" % nocity_id)
            check(page.locator("#permits details.permit-edit").get_attribute("open") is not None, "a job with nothing saved opens the form")
            check(not page.locator("[data-new-inspector]").is_visible(), "the new inspector's boxes are hidden")
            page.select_option("[data-inspector-pick]", "new")
            check(page.locator("[data-new-inspector]").is_visible(), "picking a new inspector shows their boxes")
            page.check('input[name="needs_inspection"]'); page.fill('input[name="area"]', "Nescopeck")
            page.fill('input[name="new_inspector_name"]', "Lee Ortiz"); page.fill('input[name="inspection_cost"]', "95")
            with page.expect_navigation():
                page.click("#permits form.permit-form button.btn-primary")
            check("Nescopeck" in page.locator("#permits").text_content() and "Lee Ortiz" in page.locator(".permit-now").text_content(), "saved in the browser")
            page.set_viewport_size({"width": 390, "height": 800})
            for path in ("/jobs/%d" % second_id, "/permits"):
                page.goto(base + path)
                check(page.evaluate("document.documentElement.scrollWidth") <= 390, "%s fits a phone" % path)
            check(not errors, "no script errors: %s" % errors)
            browser.close()
    finally:
        server.shutdown()
done()
