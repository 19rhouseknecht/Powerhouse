"""1.56.0: a job can be archived with a reason (Customer didn't want it…). It moves to the Archived tab on Jobs and out of every
open list (the job board's other tabs, the quote job picker, the site-visit checklist); nothing about it is deleted, its status
never changes, and Bring it back puts it where it was with the reason kept in its notes. Browser half: archive from the job page."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in, skip  # noqa: E402

m = make_site()
app, db = m.app, m.db
owner = sign_in(m)
with app.app_context():
    person = m.Client(first_name="Kim", last_name="Doe"); db.session.add(person); db.session.flush()
    gone = m.Job(client=person, title="Hot tub circuit", job_number=901, status="new_request")
    kept = m.Job(client=person, title="Panel upgrade", job_number=902, status="new_request")
    db.session.add_all([gone, kept]); db.session.commit()
    gone_id, kept_id = gone.id, kept.id

r = owner.post("/jobs/%d/archive" % gone_id, data=dict(CSRF, reason="", details=""))
with app.app_context():
    check(r.status_code == 302 and db.session.get(m.Job, gone_id).archived_at is None, "a job is never archived without a reason")
r = owner.post("/jobs/%d/archive" % gone_id, data=dict(CSRF, reason="Customer didn't want it", details="Going to wait until spring"))
with app.app_context():
    job = db.session.get(m.Job, gone_id)
    check(r.status_code == 302 and "tab=archived" in r.headers["Location"] and job.archived_at is not None
          and job.archive_reason == "Customer didn't want it — Going to wait until spring" and job.status == "new_request" and job.bucket == "archived",
          "archived with its reason; its status is unchanged")
    check(job.archived_by is not None and job.archived_by.username == "owner", "it remembers who archived it")

def rows(url):
    page = owner.get(url).get_data(as_text=True)
    return page.split('class="job-tabs"')[1]          # the tabs and the job list (never the flash messages above them)


board = rows("/jobs?tab=in_works")
check("Panel upgrade" in board and "Hot tub circuit" not in board, "it leaves the In the works tab")
check("Hot tub circuit" not in rows("/jobs?tab=all"), "and All jobs (open and done, not archived)")
tab = rows("/jobs?tab=archived")
check(">Archived <span>1</span>" in tab and "Hot tub circuit" in tab and "Going to wait until spring" in tab and "Panel upgrade" not in tab,
      "the Archived tab lists it with why")
check("Hot tub circuit" not in owner.get("/quoting/generate").get_data(as_text=True), "it is not offered for a new quote")
check("Hot tub circuit" not in owner.get("/sales/onsite-checklist").get_data(as_text=True), "or a site visit")
detail = owner.get("/jobs/%d" % gone_id).get_data(as_text=True)
check("Archived" in detail and "Bring it back" in detail and "Archive this job" not in detail, "its page says it is archived and offers Bring it back")
check("Archive this job" in owner.get("/jobs/%d" % kept_id).get_data(as_text=True), "an open job offers Archive this job")

r = owner.post("/jobs/%d/unarchive" % gone_id, data=CSRF)
with app.app_context():
    job = db.session.get(m.Job, gone_id)
    check(r.status_code == 302 and job.archived_at is None and job.bucket == "in_works" and "Customer didn't want it" in job.internal_notes,
          "Bring it back puts it where it was, and the reason stays in its notes")
check("Hot tub circuit" in rows("/jobs?tab=in_works"), "it is on the job board again")

crew = sign_in(m, "crew", admin=False)
with app.app_context():
    role = m.User.query.filter_by(username="crew").first().role; role.view_jobs = False; db.session.commit()
check(crew.post("/jobs/%d/archive" % kept_id, data=dict(CSRF, reason="Duplicate job")).status_code in (302, 403), "archiving needs Jobs access")
with app.app_context():
    check(db.session.get(m.Job, kept_id).archived_at is None, "and nothing changed")

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    skip("Playwright is not installed (browser half)"); done()
import threading  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402

server = make_server("127.0.0.1", 0, app, threaded=True)
threading.Thread(target=server.serve_forever, daemon=True).start()
base = "http://127.0.0.1:%d" % server.server_port
with sync_playwright() as pw:
    try:
        browser = pw.chromium.launch(executable_path=os.environ.get("PW_CHROMIUM") or None)
    except Exception as exc:  # noqa: BLE001
        skip("no browser (%s)" % str(exc).splitlines()[0][:100]); done()
    page = browser.new_page(viewport={"width": 1300, "height": 900})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(base + "/login"); page.fill("input[name=username]", "owner"); page.fill("input[name=password]", "a-long-password-1"); page.click("form button")
    page.goto(base + "/jobs/%d" % kept_id)
    page.locator(".archive-job > summary").click()
    page.select_option(".archive-job select[name=reason]", "Customer didn't want it")
    page.locator(".archive-job button", has_text="Archive it").click()
    page.wait_for_load_state()
    check("tab=archived" in page.url and page.locator(".job-row", has_text="Panel upgrade").count() == 1, "archive from the job page lands on the Archived tab")
    check(not errors, "no script errors" + ("" if not errors else ": " + "; ".join(errors)))
    browser.close()
done()
