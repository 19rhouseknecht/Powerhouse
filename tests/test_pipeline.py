"""1.68.0 — The Pipeline (the user, Dec 10, 2026, after the meeting with the head of Power House: "power house flow - pipeline new
name. Remove the initial flow chart ... leaving only the work flow (pipeline). Just show the pipeline from new request to quote
approved", "Dragging things around pipeline board would actually update the job itself", "After the assessment then the electrician
clocked into that job should schedule the visit for the quote"). Browser half: dragging a card moves the job."""
import os
import sys
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import check, done, make_site, sign_in, skip  # noqa: E402

m = make_site()
app, db = m.app, m.db
owner = sign_in(m)
STATUSES = ["new_request", "review_scheduled", "working_quote", "quote_scheduled", "awaiting_decision", "approved", "scheduled", "active", "completed", "declined"]
with app.app_context():
    people = [m.Client(first_name="Client%d" % i, last_name="Lee") for i in range(len(STATUSES) + 2)]
    db.session.add_all(people); db.session.flush()
    for i, status in enumerate(STATUSES):
        db.session.add(m.Job(client=people[i], title="Job %s" % status, job_number=500 + i, status=status))
    db.session.add(m.Job(client=people[-2], title="Archived lead", job_number=598, status="new_request", archived_at=datetime.utcnow(), archive_reason="Duplicate job"))
    old = m.Job(client=people[-1], title="Old approved", job_number=599, status="approved")
    db.session.add(old); db.session.commit()
    db.session.execute(db.text("UPDATE job SET updated_at = :t WHERE id = :i"), {"t": datetime.utcnow() - timedelta(days=60), "i": old.id}); db.session.commit()
    ids = {j.status: j.id for j in m.Job.query.filter(m.Job.job_number < 590).all()}

data = owner.get("/pipeline/jobs.json").json
check([s["label"] for s in data["stages"]] == ["New request", "Assessment scheduled", "Assessment done — needs a quote", "Quote ready — return day set",
                                               "Presented — waiting on client", "Quote approved"], "six stages, new request to quote approved, in the user's words")
shown = {j["id"]: j["status"] for j in data["jobs"]}
check(set(shown.values()) == set(STATUSES[:6]) and len(shown) == 6, "one card for each job from new request to approved; scheduled, active, done, declined stay off")
check(not any(j["title"] in ("Archived lead", "Old approved") for j in data["jobs"]), "archived jobs and approvals older than 30 days stay off")
page = owner.get("/pipeline").get_data(as_text=True)
check("<h1>Pipeline</h1>" in page and "pipeline.js" in page and "flow.js" not in page and "Flow chart" not in page, "the Pipeline page, no flow chart")
check(owner.get("/flow").status_code == 302 and "/pipeline" in owner.get("/flow").headers["Location"], "the old /flow address comes here")
menu = owner.get("/").get_data(as_text=True)
check(">⇶</span> Pipeline</a>" in menu and "Power House Flow" not in menu, "the sidebar says Pipeline")

with owner.session_transaction() as s:
    token = s["csrf_token"]
H = {"X-CSRF-Token": token}
r = owner.post("/pipeline/move", json={"job_id": ids["new_request"], "status": "review_scheduled", "when": "2026-12-15T09:30"}, headers=H)
check(r.status_code == 200 and r.json["ok"] and r.json["job"]["status"] == "review_scheduled", "a move answers with the card in its new stage")
with app.app_context():
    j = db.session.get(m.Job, ids["new_request"])
    check(j.status == "review_scheduled" and j.review_at == datetime(2026, 12, 15, 9, 30), "the job itself changed: status and the assessment day")
check(owner.post("/pipeline/move", json={"job_id": ids["new_request"], "status": "completed"}, headers=H).status_code == 400, "only pipeline stages")
check(owner.post("/pipeline/move", json={"job_id": ids["scheduled"], "status": "approved"}, headers=H).status_code == 409, "a job past the pipeline is not pulled back")
check(owner.post("/pipeline/move", json={"job_id": ids["working_quote"], "status": "approved"}).status_code == 400, "a move without the CSRF token is refused")
r = owner.post("/pipeline/move", json={"job_id": ids["working_quote"], "status": "quote_scheduled", "when": "2026-12-20T14:00"}, headers=H)
with app.app_context():
    j = db.session.get(m.Job, ids["working_quote"])
    check(j.status == "quote_scheduled" and j.quote_presentation_at == datetime(2026, 12, 20, 14, 0), "Quote ready takes the day to go back")
crew = sign_in(m, "crew", admin=False)
with app.app_context():
    can = m.User.query.filter_by(username="crew").first().can("view_jobs")
check((crew.get("/pipeline").status_code == 200) == can, "the Pipeline follows the Jobs permission")

# the time clock: stopping the assessment visit moves the job to "needs a quote" and asks for the return day
with app.app_context():
    me = m.User.query.filter_by(username="owner").first()
    jid = ids["review_scheduled"]
    clock = m.ClockSession(user=me); db.session.add(clock); db.session.flush()
    db.session.add(m.JobVisit(job_id=jid, clock_session_id=clock.id, started_at=datetime.utcnow() - timedelta(hours=1))); db.session.commit()
r = owner.post("/time-tracking/visits/stop", data={"csrf_token": token}) if any(rule.rule == "/time-tracking/visits/stop" for rule in app.url_map.iter_rules()) else None
if r is None:
    rule = [x.rule for x in app.url_map.iter_rules() if x.endpoint == "stop_job_visit"][0]
    r = owner.post(rule, data={"csrf_token": token})
check(r.status_code == 302 and "return_day=%d" % jid in r.headers["Location"], "stopping the assessment visit asks for the day to go back")
with app.app_context():
    check(db.session.get(m.Job, jid).status == "working_quote", "and the job is now Assessment done — needs a quote")
page = owner.get("/time-tracking?return_day=%d" % jid).get_data(as_text=True)
check("When are you going back with the quote?" in page and 'id="return-day"' in page, "the time clock shows the return-day box")
r = owner.post("/time-tracking/return-day/%d" % jid, data={"csrf_token": token, "when": "2026-12-22T10:00"})
with app.app_context():
    check(db.session.get(m.Job, jid).quote_presentation_at == datetime(2026, 12, 22, 10, 0), "the return day is kept on the job")
check(owner.post("/time-tracking/return-day/%d" % ids["active"], data={"csrf_token": token, "when": "2026-12-22T10:00"}).status_code == 404,
      "only a job waiting on its quote takes a return day")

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
    page = browser.new_page(viewport={"width": 1500, "height": 1000})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(base + "/login"); page.fill("input[name=username]", "owner"); page.fill("input[name=password]", "a-long-password-1"); page.click("form button")
    page.goto(base + "/pipeline")
    check(page.locator(".pl-col").count() == 6 and page.locator(".pl-card").count() == 6, "six columns, a card per job")
    card = page.locator('[data-pl-job="%d"]' % ids["awaiting_decision"])
    card.drag_to(page.locator('[data-pl-stage="approved"]'))
    page.locator('[data-pl-stage="approved"] [data-pl-job="%d"]' % ids["awaiting_decision"]).wait_for(timeout=4000)
    page.wait_for_function("document.querySelector('[data-pl-said]').textContent.indexOf('is now') >= 0", timeout=4000)
    with app.app_context():
        check(db.session.get(m.Job, ids["awaiting_decision"]).status == "approved", "dragging a card to Quote approved approves the job")
    card = page.locator('[data-pl-job="%d"]' % ids["approved"])
    card.drag_to(page.locator('[data-pl-stage="working_quote"]'))
    check(page.locator("[data-pl-when]").is_visible(), "a column with a day asks for it")
    page.fill("[data-pl-when-input]", "2026-12-28T08:30")
    page.click("[data-pl-when] button[value=set]")
    page.wait_for_function("document.querySelector('[data-pl-said]').textContent.indexOf('needs a quote') >= 0", timeout=4000)
    with app.app_context():
        j = db.session.get(m.Job, ids["approved"])
        check(j.status == "working_quote" and j.quote_presentation_at == datetime(2026, 12, 28, 8, 30), "and keeps it on the job")
    check(page.locator(".pl-move").count() == 0, "no Move to list: a card moves by dragging")
    page.locator('[data-pl-job="%d"]' % ids["new_request"]).drag_to(page.locator('[data-pl-stage="approved"]'))
    page.wait_for_function("document.querySelector('[data-pl-said]').textContent.indexOf('#500 is now') >= 0", timeout=4000)
    with app.app_context():
        check(db.session.get(m.Job, ids["new_request"]).status == "approved", "dragging a new request to Quote approved moves it")
    page.fill("[data-pl-find]", "Client4")
    check(page.locator(".pl-card").count() == 1, "search finds a client's card")
    phone = browser.new_page(viewport={"width": 390, "height": 800})
    phone.goto(base + "/login"); phone.fill("input[name=username]", "owner"); phone.fill("input[name=password]", "a-long-password-1"); phone.click("form button")
    phone.goto(base + "/pipeline")
    wide = phone.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
    check(wide, "on a phone the board scrolls inside itself, not the page")
    check(not errors, "no script errors" + ("" if not errors else ": " + "; ".join(errors)))
    browser.close()
done()
