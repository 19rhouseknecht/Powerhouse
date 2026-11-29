"""Power House Flow -> "Where jobs are": the eight job stages as boxes joined by lines, every open job a chip (its client)
in its box, plain stage names, finished jobs from the last 30 days, declined ones counted but not shown. Admins only.
Browser half: the switch, the lines with pulses, search, and a job that moved since the last look jumping to its new box."""
import json
import os
import sys
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import check, done, make_site, sign_in, skip  # noqa: E402

m = make_site()
app, db = m.app, m.db
STATUSES = ["new_request", "review_scheduled", "working_quote", "quote_scheduled", "awaiting_decision", "approved", "scheduled", "active", "completed", "declined"]
with app.app_context():
    people = [m.Client(first_name="Client%d" % i, last_name="Lee") for i in range(len(STATUSES) + 1)]
    db.session.add_all(people); db.session.flush()
    for i, status in enumerate(STATUSES):
        db.session.add(m.Job(client=people[i], title="Job %s" % status, job_number=500 + i, status=status))
    old = m.Job(client=people[-1], title="Old finished job", job_number=599, status="completed")
    db.session.add(old); db.session.flush()
    old.updated_at = datetime.utcnow() - timedelta(days=90)
    db.session.commit()
    db.session.execute(db.text("UPDATE job SET updated_at = :t WHERE id = :i"), {"t": datetime.utcnow() - timedelta(days=90), "i": old.id}); db.session.commit()
    job_ids = {j.status: j.id for j in m.Job.query.all() if j.title != "Old finished job"}
owner = sign_in(m)

data = owner.get("/flow/network.json").json
check([s["label"] for s in data["stages"]] == ["New request", "Needs a quote", "Quote meeting set", "Waiting on client", "Approved", "Scheduled", "In progress", "Done"],
      "eight stages, in order, in plain words")
by = {j["id"]: j["stage"] for j in data["jobs"]}
check(by[job_ids["new_request"]] == by[job_ids["review_scheduled"]] == "new" and by[job_ids["working_quote"]] == "quote" and by[job_ids["awaiting_decision"]] == "waiting"
      and by[job_ids["active"]] == "working" and by[job_ids["completed"]] == "done", "every job is in the box for its status")
check(job_ids["declined"] not in by and data["declined"] == 1, "declined jobs are counted, not shown")
check(not any(j["title"] == "Old finished job" for j in data["jobs"]), "finished jobs older than 30 days stay out")
check([s["count"] for s in data["stages"]] == [2, 1, 1, 1, 1, 1, 1, 1], "each box counts its jobs")
page = owner.get("/flow").get_data(as_text=True)
check("◉ Where jobs are" in page and 'data-fn-stage="waiting"' in page and "flow-network.js" in page, "the Flow page has the switch and the network")
worker = sign_in(m, "worker", admin=False)
r = worker.get("/flow/network.json")
check(r.status_code in (302, 403) or not r.is_json, "employees can't see it (admins only, like the Flow page)")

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
    page = browser.new_page(viewport={"width": 1400, "height": 1000})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(base + "/login"); page.fill("input[name=username]", "owner"); page.fill("input[name=password]", "a-long-password-1"); page.click("form button")
    page.goto(base + "/flow")
    check(page.locator("#flow-network").is_hidden(), "the flow chart shows first")
    page.click("[data-flow-view=network]")
    check(page.locator("#flow-network").is_visible() and page.locator("[data-flow-chart]").is_hidden(), "the switch shows the network")
    check(page.locator(".fn-chip").count() == 9 and page.locator('[data-fn-stage="new"] .fn-chip').count() == 2, "every job is a chip in its box")
    check(page.locator(".fn-line").count() == 7 and page.locator(".fn-line.is-busy").count() == 7, "the boxes are joined by seven lines, lit where jobs are")
    check(page.locator(".fn-pulse").count() >= 7, "with pulses moving along them")
    page.fill("[data-fn-find]", "Client4")
    check(page.locator(".fn-chip").count() == 1 and page.locator(".fn-stage.is-match").count() == 1, "search finds a client's job and lights its box")
    page.fill("[data-fn-find]", "")
    with app.app_context():
        job = db.session.get(m.Job, job_ids["awaiting_decision"]); job.status = "approved"; db.session.commit()
    page.reload()
    check(page.locator("#flow-network").is_visible(), "it remembers the network view")
    page.locator(".fn-ghost").first.wait_for(timeout=3000)
    check(page.locator('[data-fn-stage="approved"] [data-fn-job="%d"]' % job_ids["awaiting_decision"]).count() == 1, "a job that moved since the last look is in its new box")
    page.locator('[data-fn-job="%d"].fn-moved' % job_ids["awaiting_decision"]).wait_for(timeout=4000)
    check(page.locator(".fn-ghost").count() == 0, "after jumping there from its old one")
    check(not errors, "no script errors" + ("" if not errors else ": " + "; ".join(errors)))
    browser.close()
done()
