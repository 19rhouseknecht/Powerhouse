"""1.92.0 — The job board in schedule order, today's jobs on the dashboard, the board on an iPhone, and a new job's on-site checklist
first (the user, Dec 14, 2026: "Jobs on the job screen in all tabs should be top down based on when they're scheduled. And jobs scheduled
that day should be on dashboard as well. Also on iPhone screens the jobs extend wayyy past the screen width wise. Also if a job is
created and no quote or anything starting an on site checklist should be at the very top")."""
import os
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import check, done, make_site, sign_in, skip  # noqa: E402

m = make_site()
app, db = m.app, m.db
owner = sign_in(m)
crew = sign_in(m, "crew", admin=False)
D = m.timedelta
with app.app_context():
    field = m.Role(name="Field crew", is_admin=False, view_schedule=True, view_all_schedules=False, view_time=True, view_jobs=True)
    db.session.add(field); db.session.flush()
    m.User.query.filter_by(username="crew").first().role = field
    db.session.commit()
    crew_id = m.User.query.filter_by(username="crew").first().id
    today = m.pa_today()
    at = lambda days, hour=9: m.datetime.combine(today + D(days=days), m.datetime.min.time().replace(hour=hour))      # noqa: E731
    pat = m.Client(first_name="Pat", last_name="Lee"); db.session.add(pat); db.session.flush()
    n = [700]

    def job(title, **kw):
        n[0] += 1
        j = m.Job(client=pat, title=title, job_number=n[0], address_line1="%d Main St" % n[0], city="Sunbury", state="PA", **kw)
        db.session.add(j); db.session.flush()
        return j

    # In the works, made in this order so "newest updated first" would give the opposite of the schedule
    review_in_5 = job("Review in five days", review_at=at(5))
    visit_in_2 = job("Calendar visit in two days")
    db.session.add(m.JobScheduleVisit(job=visit_in_2, title="Site review", start_at=m.local_to_utc(at(2, 10))))
    review_past = job("Reviewed ten days ago", review_at=at(-10))
    review_past_recent = job("Reviewed two days ago", review_at=at(-2))
    nothing = job("Brand new lead")
    review_today = job("Review today", review_at=at(0, 13), assigned_user_id=crew_id)
    present_today = job("Presenting today", quote_presentation_at=at(0, 15))
    # a past review but a presentation coming: sorted by what is coming
    both = job("Reviewed, presenting in a week", review_at=at(-3), quote_presentation_at=at(7))
    # Active: a run of work days that started yesterday is on the schedule today
    running = job("Work running now", status="scheduled", work_start_date=today - D(days=1), duration_days=3, work_start_time="07:30")
    work_in_4 = job("Work in four days", status="approved", work_start_date=today + D(days=4))
    # a done visit never counts
    done_visit = job("Only a finished visit", status="active")
    db.session.add(m.JobScheduleVisit(job=done_visit, title="Work", start_at=m.local_to_utc(at(1)), completed_at=m.datetime.utcnow()))
    # Completed: the most recent first
    old_done = job("Finished last year", status="completed", work_start_date=today - D(days=400))
    new_done = job("Finished last week", status="completed", work_start_date=today - D(days=7))
    undated_done = job("Finished, no day", status="completed")
    finished_today = job("Completed today", status="completed", review_at=at(0, 8))
    put_away = job("Archived today", status="new_request", review_at=at(0, 9), archived_at=m.datetime.utcnow(), archive_reason="Duplicate job")
    db.session.commit()
    ids = {name: j.id for name, j in list(locals().items()) if isinstance(j, m.Job)}


def order(html, titles):
    spots = [(html.find(">" + t + "<"), t) for t in titles]
    missing = [t for pos, t in spots if pos < 0]
    return [t for _, t in sorted(spots)] if not missing else missing


page = owner.get("/jobs?tab=in_works").get_data(as_text=True)
want = ["Review today", "Presenting today", "Calendar visit in two days", "Review in five days", "Reviewed, presenting in a week",
        "Reviewed two days ago", "Reviewed ten days ago", "Brand new lead"]
got = order(page, want)
check(got == want, "In the works: today first, then what is coming soonest first, then days passed (latest first), then no day: %s" % got)
check("Today <em>1:00 PM</em>" in page and "Site review" in page, "a row says the day it is sorted by, with its time and what it is")
check("Calendar visit in two days" in page and "No date set" in page, "a job with no day says so")
check("schedule order" in page, "the board says it is in schedule order")

page = owner.get("/jobs?tab=active").get_data(as_text=True)
got = order(page, ["Work running now", "Work in four days", "Only a finished visit"])
check(got == ["Work running now", "Work in four days", "Only a finished visit"], "Active: a run of work days going on now is today; a done visit never counts: %s" % got)
check("Work day 2/3" in page, "a running job shows which work day today is")

page = owner.get("/jobs?tab=completed").get_data(as_text=True)
got = order(page, ["Completed today", "Finished last week", "Finished last year", "Finished, no day"])
check(got == ["Completed today", "Finished last week", "Finished last year", "Finished, no day"], "Completed: the last day each was scheduled, newest first: %s" % got)
check(str(today.year - 1) in page or (today - D(days=400)).year == today.year, "a day from another year shows its year")

page = owner.get("/jobs?tab=all").get_data(as_text=True)
check(page.find(">Review today<") < page.find(">Work in four days<") < page.find(">Brand new lead<"), "All jobs is in schedule order too")
check(">Archived today<" not in page and ">Archived today<" in owner.get("/jobs?tab=archived").get_data(as_text=True), "archived jobs stay on their own tab")
with app.app_context():
    before = {j.id: j.updated_at for j in m.Job.query.all()}
    owner.get("/jobs?tab=all")
    check(before == {j.id: j.updated_at for j in m.Job.query.all()}, "opening the board changes nothing")

# The board loads its days in a fixed number of queries, however many jobs
from sqlalchemy import event  # noqa: E402
with app.app_context():
    for k in range(60):
        j = m.Job(client_id=m.Client.query.first().id, title="Bulk %d" % k, job_number=2000 + k, review_at=at(k % 9))
        db.session.add(j); db.session.flush()
        db.session.add(m.JobScheduleVisit(job_id=j.id, title="Work", start_at=m.local_to_utc(at(k % 5))))
    db.session.commit()
    statements = []
    hook = lambda *a: statements.append(a[2])       # noqa: E731
    event.listen(db.engine, "before_cursor_execute", hook)
    owner.get("/jobs?tab=all")
    event.remove(db.engine, "before_cursor_execute", hook)
    visit_reads = [s for s in statements if "job_schedule_visit" in s.lower()]
    check(len(visit_reads) <= 4, "the board reads the visits in a fixed number of queries (%d)" % len(visit_reads))

# The dashboard: today's jobs
page = owner.get("/").get_data(as_text=True)
check('id="scheduled-today"' in page, "the dashboard has On the schedule today")
section = page[page.find('id="scheduled-today"'):page.find("</section>", page.find('id="scheduled-today"'))]
check("Review today" in section and "Work running now" in section, "today's site review and a run of work days going on are there")
check("Work day 2/3" in section and "1:00 PM" in section and "7:30 AM" in section, "each says what it is and when")
check(section.find("Work running now") < section.find("Review today"), "earliest first")
check("Presenting today" not in section and "Presenting today" in page, "a presentation is in its own card above, never twice")
check("Archived today" not in section and "Completed today" not in section and "Review in five days" not in section, "only open jobs on today's schedule")
check("Directions" in section and "/jobs/%d" % ids["review_today"] in section, "each opens the job and gives directions")

page = crew.get("/").get_data(as_text=True)
section = page[page.find('id="scheduled-today"'):page.find("</section>", page.find('id="scheduled-today"'))] if 'id="scheduled-today"' in page else ""
check("Review today" in section and "Work running now" not in section and "yours" in section, "a crew member sees only their own day")
with app.app_context():
    m.Job.query.get(ids["review_today"]).review_at = at(1)
    db.session.commit()
page = crew.get("/").get_data(as_text=True)
check('id="scheduled-today"' not in page, "nothing on their day, no section")

# A new job: the on-site checklist first
page = owner.get("/jobs/%d" % ids["nothing"]).get_data(as_text=True)
check('onsite-first' in page and page.find('id="onsite"') < page.find("Requested work"), "a job with nothing done starts with the on-site checklist, at the very top")
check(page.count('id="onsite"') == 1 and "Start here" in page, "once, saying to start there")
first = page[page.find('id="onsite"'):page.find("</section>", page.find('id="onsite"'))]
check("btn-primary" in first and "/sales/onsite-checklist/%d" % ids["nothing"] in first, "Start checklist is the main button")
with app.app_context():
    db.session.add(m.OnsiteInspection(job_id=ids["nothing"]))
    q = m.Quote(job_id=ids["review_past"], status="confirmed", option_count=1, travel_origin_snapshot="", travel_destination_snapshot="")
    empty = m.Quote(job_id=ids["review_past_recent"], status="draft", option_count=6, travel_origin_snapshot="", travel_destination_snapshot="")
    db.session.add_all([q, empty]); db.session.commit()
for name, why, first_expected in [("nothing", "a checklist saved", False), ("review_past", "a saved quote", False),
                                  ("review_past_recent", "only an empty draft (nothing done yet)", True), ("running", "work scheduled", False)]:
    page = owner.get("/jobs/%d" % ids[name]).get_data(as_text=True)
    at_top = "onsite-first" in page
    check(at_top == first_expected and page.count('id="onsite"') == 1,
          "with %s the checklist is %s" % (why, "still first" if first_expected else "back in its usual place"))

# On an iPhone the board, the dashboard and a job fit the screen
try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None
if sync_playwright is None:
    skip("browser checks: Playwright is not installed")
else:
    from werkzeug.serving import make_server
    with app.app_context():
        long_job = m.Job(client_id=m.Client.query.first().id, title="Whole home generator install with automatic transfer switch, surge protection and a new 200 amp panel",
                         job_number=3001, address_line1="12345 Very Long Countryside Road Extension Number Two Hundred And Fifty Apartment Building C",
                         city="Mechanicsburg", state="PA", postal_code="17055", review_at=at(0, 11), description="x")
        db.session.add(long_job); db.session.commit()
    server = make_server("127.0.0.1", 5193, app)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=os.environ.get("PW_CHROMIUM") or None)
            for theme in ("", "dark"):
                with app.app_context():
                    m.User.query.filter_by(username="owner").first().theme = theme
                    db.session.commit()
                look = theme or "modern"
                for device in ("iPhone 13", "iPhone SE"):
                    page = browser.new_page(**p.devices[device])
                    page.goto("http://127.0.0.1:5193/login")
                    page.fill("input[name=username]", "owner"); page.fill("input[name=password]", "a-long-password-1")
                    page.click("button[type=submit]"); page.wait_for_load_state()
                    for path in ("/jobs?tab=in_works", "/jobs?tab=all", "/", "/jobs/%d" % ids["nothing"]):
                        page.goto("http://127.0.0.1:5193" + path)
                        wide = page.evaluate("""() => { const w = document.documentElement.clientWidth;
                            const over = [...document.querySelectorAll('.job-row, .dash-sched-row, .dq-row, .panel, .section-panel')]
                              .filter(e => e.getBoundingClientRect().right > w + 0.5).map(e => e.className);
                            return {scroll: document.documentElement.scrollWidth, w, over}; }""")
                        check(wide["scroll"] <= wide["w"] and not wide["over"], "%s, %s: %s fits the screen (%s)" % (look, device, path, wide))
                    page.goto("http://127.0.0.1:5193/jobs?tab=in_works")
                    seen = page.evaluate("() => { const e = document.querySelector('.job-row .job-next'); const r = e.getBoundingClientRect(); return getComputedStyle(e).display !== 'none' && r.width > 0 && r.right <= document.documentElement.clientWidth; }")
                    check(seen, "%s, %s: each row shows its day on a phone" % (look, device))
                    page.close()
            browser.close()
    finally:
        server.shutdown()

done()
