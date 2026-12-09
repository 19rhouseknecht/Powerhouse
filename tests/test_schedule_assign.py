"""1.63.0 — Scheduling and the time clock, simple (the user, Dec 9, 2026: "from the schedule page you should be able to click on a
day on the calander and select a job to assign it ... make it simple and functional. the job you select for cloking in to a visit
should only be your jobs assigned to you for the day"). Browser half: click a day, pick a job and who, save; the time clock lists
only today's jobs for the person, with a Start visit on each."""
import json
import os
import sys
import threading
from datetime import datetime, timedelta  # noqa: F401

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in, skip  # noqa: E402

m = make_site()
app, db = m.app, m.db
owner = sign_in(m)
crew = sign_in(m, "crew", admin=False)
with app.app_context():
    field = m.Role(name="Field crew", is_admin=False, view_schedule=True, view_all_schedules=False, view_time=True, view_jobs=True)
    db.session.add(field); db.session.flush()
    m.User.query.filter_by(username="crew").first().role = field
    db.session.commit()
    owner_id = m.User.query.filter_by(username="owner").first().id
    crew_id = m.User.query.filter_by(username="crew").first().id
    today = m.pa_today()
    person = m.Client(first_name="Pat", last_name="Lee", phone="570-555-0102"); db.session.add(person); db.session.flush()
    panel = m.Job(client=person, title="Panel upgrade", job_number=901, address_line1="1 Main St", city="Sunbury", state="PA", postal_code="17801", status="approved")
    outlets = m.Job(client=person, title="Kitchen outlets", job_number=902, address_line1="2 Main St", city="Sunbury", state="PA", postal_code="17801")
    other = m.Job(client=person, title="Someone else's job", job_number=903, address_line1="3 Main St", city="Sunbury", state="PA", postal_code="17801")
    done_job = m.Job(client=person, title="Finished job", job_number=904, address_line1="4 Main St", city="Sunbury", state="PA", postal_code="17801", status="completed")
    db.session.add_all([panel, outlets, other, done_job]); db.session.commit()
    ids = {"panel": panel.id, "outlets": outlets.id, "other": other.id, "done": done_job.id}

# ---------------------------------------------------------------- the schedule
page = owner.get("/schedule").get_data(as_text=True)
check("data-assign-day=\"%s\"" % today.isoformat() in page and "data-assign-dialog" in page, "every day on the calendar has a ＋ to schedule a job on it")
check("data-assign-day" not in crew.get("/schedule").get_data(as_text=True), "the crew sees their schedule without it")
waiting = owner.get("/schedule/jobs.json").get_json()["jobs"]
check(waiting[0]["id"] == ids["panel"] and ids["done"] not in [j["id"] for j in waiting], "the box opens on jobs waiting to be scheduled (approved first), never a finished one")
found = owner.get("/schedule/jobs.json?q=902").get_json()["jobs"]
check([j["id"] for j in found] == [ids["outlets"]] and owner.get("/schedule/jobs.json?q=kitchen").get_json()["jobs"][0]["id"] == ids["outlets"],
      "typing finds a job by its number or its title")
check(crew.get("/schedule/jobs.json").status_code == 403, "only the office schedules")

monday = today + timedelta(days=(7 - today.weekday()) % 7 or 7)            # the next Monday
friday = monday + timedelta(days=4)
r = owner.post("/schedule/assign", data=dict(CSRF, job_id=ids["panel"], date=friday.isoformat(), start="07:30", end="16:00", days="2", what="Work",
                                             user_ids=[str(crew_id)], view="month"))
with app.app_context():
    visits = m.JobScheduleVisit.query.filter_by(job_id=ids["panel"]).order_by(m.JobScheduleVisit.start_at).all()
    days = [m.to_local(v.start_at) for v in visits]
    check(r.status_code == 302 and len(visits) == 2 and days[0].date() == friday and days[1].date() == friday + timedelta(days=3),
          "two working days from a Friday: Friday and Monday (the weekend is skipped)")
    check(days[0].strftime("%H:%M") == "07:30" and m.to_local(visits[0].end_at).strftime("%H:%M") == "16:00" and visits[0].user_ids == [crew_id]
          and visits[0].people == ["crew"], "at the times picked, in Pennsylvania's time, with who's going")
    job = db.session.get(m.Job, ids["panel"])
    check(job.assigned_user_id == crew_id and job.status == "scheduled", "the job is assigned to them and an approved job becomes Work scheduled")
page = owner.get("/schedule?date=%s" % friday.isoformat()).get_data(as_text=True)
check("7:30 AM–4:00 PM · crew" in page and "Work · day 1/2" in page, "the calendar shows it on the day, with the time and the crew")
check(crew.get("/schedule?date=%s" % friday.isoformat()).get_data(as_text=True).count("Panel upgrade") >= 1, "and on the crew's own schedule")
for bad, said in ((dict(user_ids=[]), "who"), (dict(start="16:00", end="08:00"), "end time"), (dict(job_id=ids["done"]), "open job"), (dict(start="7am"), "times")):
    form = dict(CSRF, job_id=ids["outlets"], date=monday.isoformat(), start="08:00", end="12:00", days="1", what="Service call", user_ids=[str(crew_id)])
    form.update(bad)
    r = owner.post("/schedule/assign", data=form, follow_redirects=True)
    check(said in r.get_data(as_text=True), "refused and said: %s" % said)
with app.app_context():
    check(m.JobScheduleVisit.query.filter_by(job_id=ids["outlets"]).count() == 0, "nothing is scheduled from a refused one")
    visit_id = visits[1].id
r = owner.post("/schedule/visits/%d/remove" % visit_id, data=dict(CSRF, view="month", date=friday.isoformat()))
with app.app_context():
    check(db.session.get(m.JobScheduleVisit, visit_id) is None and m.JobScheduleVisit.query.filter_by(job_id=ids["panel"]).count() == 1,
          "a day can be taken off the schedule")
    jobber = m.JobScheduleVisit(job_id=ids["other"], jobber_id="V9", title="From Jobber", start_at=m.local_to_utc(datetime.combine(friday, datetime.min.time()) + timedelta(hours=9)), end_at=None,
                                user_ids_json=json.dumps([owner_id]))
    db.session.add(jobber); db.session.commit(); jobber_id = jobber.id
owner.post("/schedule/visits/%d/remove" % jobber_id, data=dict(CSRF))
with app.app_context():
    check(db.session.get(m.JobScheduleVisit, jobber_id) is not None, "a visit from Jobber stays (it's changed in Jobber)")
    db.session.delete(db.session.get(m.JobScheduleVisit, jobber_id)); db.session.commit()

# ---------------------------------------------------------------- the time clock: only your jobs today
owner.post("/schedule/assign", data=dict(CSRF, job_id=ids["outlets"], date=today.isoformat(), start="08:00", end="12:00", days="1", what="Service call",
                                         user_ids=[str(crew_id)]))
owner.post("/schedule/assign", data=dict(CSRF, job_id=ids["other"], date=today.isoformat(), start="13:00", end="15:00", days="1", what="Work",
                                         user_ids=[str(owner_id)]))
page = crew.get("/time-tracking").get_data(as_text=True)
check("Kitchen outlets" in page and "Someone else" not in page and "Panel upgrade" not in page and '<select name="job_id" required' not in page,
      "the time clock lists only the crew member's own jobs today; no list of every job")
check("8:00 AM–12:00 PM · Service call" in page and "Clock in first" in page, "each with its time and what it is; Start visit needs clocking in first")
crew.post("/time-tracking/clock-in", data=CSRF)
page = crew.get("/time-tracking").get_data(as_text=True)
check(page.count('type="hidden" name="job_id"') == 1 and "Start visit" in page, "clocked in: Start visit on today's job")
r = crew.post("/time-tracking/start-visit", data=dict(CSRF, job_id=ids["other"]), follow_redirects=True)
with app.app_context():
    check(m.JobVisit.query.count() == 0 and "only on a job on your schedule today" in r.get_data(as_text=True), "a job that isn't theirs today is refused")
crew.post("/time-tracking/start-visit", data=dict(CSRF, job_id=ids["outlets"]))
with app.app_context():
    visit = m.JobVisit.query.one()
    check(visit.job_id == ids["outlets"] and visit.ended_at is None, "their job today starts a visit")
page = crew.get("/time-tracking").get_data(as_text=True)
check("Stop visit" in page and "on <b>Kitchen outlets</b>" in page, "the running visit says so, with Stop visit")
with app.app_context():
    clock = m.ClockSession.query.one()
    shown = m.to_local(clock.clock_in).strftime("%-I:%M %p")
check("Since %s" % shown in page, "the clock-in time is Pennsylvania's (%s)" % shown)
with app.app_context():
    names = [j.title for j in m.todays_jobs(db.session.get(m.User, crew_id))]
    check(names == ["Kitchen outlets"], "Upload expense suggests the same job")
crew.post("/time-tracking/clock-out", data=CSRF)
with app.app_context():
    check(m.JobVisit.query.one().ended_at is not None, "clocking out stops the visit")

# ---------------------------------------------------------------- the browser
try:
    from playwright.sync_api import sync_playwright
except ImportError:
    skip("Playwright is not installed: the pages were not driven")
    done()
app.config["TESTING"] = False
import logging  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402
logging.getLogger("werkzeug").setLevel(logging.ERROR)
site = make_server("127.0.0.1", 0, app, threaded=True)
threading.Thread(target=site.serve_forever, daemon=True).start()
base = "http://127.0.0.1:%d" % site.server_port
with sync_playwright() as pw:
    exe = os.environ.get("PW_CHROMIUM") or None
    try:
        browser = pw.chromium.launch(executable_path=exe) if exe else pw.chromium.launch()
    except Exception as exc:  # noqa: BLE001
        skip("no browser (%s)" % str(exc).splitlines()[0][:100]); done()
    page = browser.new_page(viewport={"width": 1366, "height": 900})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(base + "/login"); page.fill("input[name=username]", "owner"); page.fill("input[name=password]", "a-long-password-1"); page.click("form button")
    page.goto(base + "/schedule?date=%s" % monday.isoformat())
    page.locator('.calendar [data-assign-day="%s"]' % monday.isoformat()).click()
    dialog = page.locator("[data-assign-dialog]")
    check(dialog.is_visible() and monday.strftime("%B") in dialog.locator("[data-assign-title]").inner_text(), "clicking a day's ＋ opens Schedule a job for that day")
    dialog.locator(".assign-job").first.wait_for(timeout=5000)
    check(dialog.locator("[data-assign-save]").is_disabled(), "Save waits for a job and who's going")
    dialog.locator("[data-assign-search]").fill("kitchen")
    page.wait_for_function("document.querySelectorAll('.assign-job').length === 1", timeout=5000)
    dialog.locator(".assign-job").first.click()
    dialog.locator("[data-assign-person][value='%d']" % crew_id).check()
    dialog.locator("select[name=what]").select_option("Service call")
    dialog.locator("input[name=start]").fill("09:00")
    dialog.locator("[data-assign-save]").click()
    page.wait_for_load_state("domcontentloaded")
    with app.app_context():
        v = m.JobScheduleVisit.query.filter_by(job_id=ids["outlets"]).order_by(m.JobScheduleVisit.id.desc()).first()
        check(m.to_local(v.start_at).date() == monday and m.to_local(v.start_at).strftime("%H:%M") == "09:00" and v.user_ids == [crew_id] and v.title == "Service call",
              "picking a job and who, then Put it on the schedule, schedules it")
    check("Service call" in page.locator(".calendar").inner_text(), "and it's on the calendar")
    page.locator('.calendar .calendar-day:has([data-assign-day="%s"])' % (monday + timedelta(days=1)).isoformat()).click(position={"x": 60, "y": 90})
    check(dialog.is_visible(), "clicking an empty spot on a day opens it too")
    if os.environ.get("SHOT"):
        page.screenshot(path=os.environ["SHOT"])
    page.keyboard.press("Escape")
    page2 = browser.new_page(viewport={"width": 1280, "height": 900})
    page2.on("pageerror", lambda e: errors.append(str(e)))
    page2.goto(base + "/login"); page2.fill("input[name=username]", "crew"); page2.fill("input[name=password]", "a-long-password-1"); page2.click("form button")
    page2.goto(base + "/time-tracking")
    page2.click("button:has-text('Clock in')")
    page2.wait_for_load_state("domcontentloaded")
    page2.locator('[data-today-job="%d"] button:has-text("Start visit")' % ids["outlets"]).click()
    page2.wait_for_load_state("domcontentloaded")
    check(page2.locator('[data-today-job="%d"] button:has-text("Stop visit")' % ids["outlets"]).count() == 1, "the crew starts a visit with one tap on today's job")
    if os.environ.get("SHOT2"):
        page2.screenshot(path=os.environ["SHOT2"])
    check(not errors, "no script errors%s" % ("" if not errors else ": " + "; ".join(errors[:3])))
    browser.close()
site.shutdown()
done()
