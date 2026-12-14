"""1.91.0 (the user, Dec 14, 2026): "Add a way to see recently quoted and add a "reviewed" option for quotes so that in the dashboard saved quotes can
be shown as needing reviewed. Reviewed quotes that need scheduled go on a separate spot as well. All quotes marked reviewed automatically get stored in
memory to help build the next quotes. And if there is any quotes being presented scheduled that day they show up individually on the dashboard"."""
import os
import sys
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in, skip  # noqa: E402

m = make_site()
app, db = m.app, m.db
owner = sign_in(m)

with app.app_context():
    me_id = m.User.query.filter_by(username="owner").first().id
    today = m.pa_today()
    ids = {}

    def job_with_quote(name, status="quote_scheduled", presenting=None, confirmed_days_ago=1, revision=1, job=None):
        if job is None:
            person = m.Client(first_name=name, last_name="Client"); db.session.add(person); db.session.flush()
            job = m.Job(client=person, title=name + " panel", status=status, job_number=len(ids) + 900, quote_presentation_at=presenting,
                        address_line1="1 Main St", city="Sunbury", state="PA", postal_code="17801")
            db.session.add(job); db.session.flush()
        q = m.Quote(job=job, created_by_user_id=me_id, status="confirmed", revision=revision, confirmed_at=datetime.utcnow() - timedelta(days=confirmed_days_ago),
                    title=name + " — Service Options", travel_origin_snapshot="", travel_destination_snapshot="")
        q.options.append(m.QuoteOption(tier="Gold", title="Gold", bullets_json='["Install a 200 amp panel"]', position=0))
        q.messages.append(m.QuoteMessage(role="user", content="Swap the panel for " + name))
        db.session.add(q); db.session.flush()
        ids[name] = (job.id, q.id)
        return job, q

    job_with_quote("Avery", status="working_quote")
    job_with_quote("Blake", status="awaiting_decision", presenting=datetime.combine(today - timedelta(days=2), datetime.min.time()) + timedelta(hours=10))
    olderjob, _ = job_with_quote("Casey", status="working_quote")
    job_with_quote("Casey2", job=olderjob, revision=2)           # Casey's version 2: version 1 is older
    job_with_quote("Drew", status="completed")                     # done jobs never need review
    job_with_quote("Emery", status="quote_scheduled", presenting=datetime.combine(today, datetime.min.time()) + timedelta(hours=14, minutes=30))
    job_with_quote("Finley", status="quote_scheduled", presenting=datetime.combine(today + timedelta(days=3), datetime.min.time()) + timedelta(hours=9))
    db.session.commit()

page = owner.get("/").get_data(as_text=True)
review = page.split('id="needs-review"')[1].split('id="needs-scheduling"')[0]
check(all(n + " Client" in review for n in ("Avery", "Blake", "Emery", "Finley")), "saved quotes on jobs still being quoted show as needing review")
check("Drew Client" not in review, "a finished job's quote doesn't")
check(review.count("Casey Client") == 1 and "version 2" in review and "version 1" not in review.split("Casey Client")[1].split("</article>")[0],
      "only a job's newest version is listed")
today_part = page.split("Presenting a quote today")[1].split('id="needs-review"')[0]
check("Emery Client" in today_part and "2:30 PM" in today_part and "Present version 1" in today_part and "Finley Client" not in today_part,
      "today's presentation is on the dashboard on its own, with its time and a way to present it")

# Mark reviewed: stored in Caden's memory
avery_q = ids["Avery"][1]
r = owner.post("/quotes/%d/reviewed" % avery_q, data=dict(CSRF, back="/#needs-review"))
check(r.status_code == 302 and r.headers["Location"].endswith("/#needs-review"), "Mark reviewed comes back to the dashboard")
with app.app_context():
    q = db.session.get(m.Quote, avery_q)
    memory = m.QuoteMemory.query.filter_by(quote_id=avery_q).first()
    check(q.reviewed_at and q.reviewed_by_user_id == me_id, "the quote is marked reviewed, by whom")
    check(memory is not None and memory.active and "Swap the panel for Avery" in memory.request and "200 amp panel" in memory.wording,
          "and stored in Caden's memory")
for name in ("Blake", "Emery", "Finley"):
    owner.post("/quotes/%d/reviewed" % ids[name][1], data=CSRF)
page = owner.get("/").get_data(as_text=True)
review = page.split('id="needs-review"')[1].split('id="needs-scheduling"')[0]
sched = page.split('id="needs-scheduling"')[1]
check("Avery Client" not in review and "Avery Client" in sched, "a reviewed quote with no day to present it moves to Needs a day to present")
check("Blake Client" not in sched, "one already presented (waiting on the client) doesn't need a day")
check("Emery Client" not in sched and "Finley Client" not in sched, "nor one presented today or with a day ahead")

r = owner.post("/quotes/%d/presentation-day" % avery_q, data=dict(CSRF, when=(today + timedelta(days=1)).isoformat() + "T15:00", back="/#needs-scheduling"))
with app.app_context():
    job = db.session.get(m.Job, ids["Avery"][0])
    check(job.quote_presentation_at == datetime.combine(today + timedelta(days=1), datetime.min.time()) + timedelta(hours=15) and job.status == "quote_scheduled",
          "Set the day books it and the job moves to Quote ready")
check("Avery Client" not in owner.get("/").get_data(as_text=True).split('id="needs-scheduling"')[1], "and it leaves the list")

page = owner.get("/quotes/recent").get_data(as_text=True)
check(all(n + " Client" in page for n in ("Avery", "Blake", "Casey", "Drew", "Emery")) and "reviewed" in page and "by owner" in page, "Recently quoted lists the saved quotes, who reviewed them")
page = owner.get("/quotes/recent?show=review").get_data(as_text=True)
check("Drew Client" in page and "Avery Client" not in page, "and filters to the ones needing review")
page = owner.get("/quotes/%d" % ids["Drew"][1]).get_data(as_text=True)
check("✓ Mark reviewed" in page, "the presented quote has Mark reviewed")
owner.post("/quotes/%d/unreviewed" % avery_q, data=CSRF)
with app.app_context():
    check(db.session.get(m.Quote, avery_q).reviewed_at is None and m.QuoteMemory.query.filter_by(quote_id=avery_q).first().active,
          "taking the mark off asks for a review again; it stays in memory")

with app.app_context():
    crew = sign_in(m, "crewman", admin=False)
    u = m.User.query.filter_by(username="crewman").first(); u.role.view_quoting = False; db.session.commit()
check("Needs review" not in crew.get("/").get_data(as_text=True), "somebody without quoting doesn't see the quotes on the dashboard")

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None
if sync_playwright is None:
    skip("browser check: Playwright is not installed")
else:
    import threading
    from werkzeug.serving import make_server
    app.config["TESTING"] = False
    server = make_server("127.0.0.1", 0, app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d" % server.server_port
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.environ.get("PW_CHROMIUM") or None)
            for label, size in (("desktop", {"width": 1366, "height": 900}), ("phone", {"width": 390, "height": 844})):
                page = browser.new_page(viewport=size)
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.goto(base + "/login")
                page.fill('input[name="username"]', "owner"); page.fill('input[name="password"]', "a-long-password-1")
                page.click('button[type="submit"]'); page.wait_for_load_state()
                page.goto(base + "/")
                wide = page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
                check(wide, "%s: the dashboard fits the screen" % label)
                if label == "desktop":
                    page.goto(base + "/quotes/recent?show=review")
                    page.click("#dq-%d [data-mark-reviewed]" % ids["Drew"][1]); page.wait_for_load_state()
                    with app.app_context():
                        check(db.session.get(m.Quote, ids["Drew"][1]).reviewed_at is not None, "Mark reviewed works from Recently quoted")
                check(not errors, "%s: no script errors" % label)
                page.close()
            browser.close()
    finally:
        server.shutdown()
done()
