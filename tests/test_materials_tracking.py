"""1.69.0 — Where the materials are (the user's notes, Dec 10, 2026: "Be able to see where everything was ordered from to see if things
are delivered and their estimated delivery date", "Cant schedule until all materials arrive"). Browser half: the schedule box says a
job is waiting on materials and offers Schedule anyway."""
import os
import sys
import threading
from datetime import date, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in, skip  # noqa: E402

m = make_site()
app, db = m.app, m.db
owner = sign_in(m)
with app.app_context():
    person = m.Client(first_name="Pat", last_name="Lee"); db.session.add(person); db.session.flush()
    job = m.Job(client=person, title="Panel upgrade", job_number=701, status="approved", address_line1="1 Main St", city="Sunbury", state="PA", postal_code="17801")
    bare = m.Job(client=person, title="Service call", job_number=702, status="approved", address_line1="2 Main St", city="Sunbury", state="PA", postal_code="17801")
    db.session.add_all([job, bare]); db.session.flush()
    order = m.JobMaterialOrder(job=job); db.session.add(order); db.session.flush()
    for i, name in enumerate(["200A panel", "Breakers", "Wire 2/0"]):
        db.session.add(m.JobMaterialOrderItem(order=order, name=name, quantity=1 + i, unit="ea", unit_price=10, position=i))
    db.session.commit()
    job_id, bare_id = job.id, bare.id
    item_ids = [i.id for i in m.JobMaterialOrderItem.query.order_by(m.JobMaterialOrderItem.position)]
    owner_id = m.User.query.filter_by(username="owner").first().id
    today = m.pa_today()

with app.app_context():
    state = m.job_materials(db.session.get(m.Job, job_id))
check(not state["ready"] and state["words"] == "0 of 3 materials here · 3 not ordered yet", "nothing ordered: not ready, said plainly")
with app.app_context():
    check(m.job_materials(db.session.get(m.Job, bare_id))["ready"], "a job with no material order has nothing to wait for")

page = owner.get("/jobs/%d/materials" % job_id).get_data(as_text=True)
check('id="deliveries"' in page and "Ordered from" in page and "Everything arrived" in page and "Waiting on materials" in page, "the material order has Ordered & delivered")

eta = (today + timedelta(days=3)).isoformat()
owner.post("/jobs/%d/materials/deliveries" % job_id, data=dict(CSRF, all="ordered", all_supplier="Cooper", all_ref="SO-5512", all_ordered=today.isoformat(), all_eta=eta,
           **{"deliv_id[]": [str(i) for i in item_ids], "deliv_supplier[]": ["", "", "Home Depot"], "deliv_ref[]": ["", "", ""], "deliv_ordered[]": ["", "", ""],
              "deliv_eta[]": ["", "", ""], "deliv_tracking[]": ["", "", ""]}))
with app.app_context():
    items = m.JobMaterialOrderItem.query.order_by(m.JobMaterialOrderItem.position).all()
    check([i.supplier for i in items] == ["Cooper", "Cooper", "Home Depot"] and all(i.order_ref == "SO-5512" and i.ordered_at == today for i in items),
          "Mark the rest ordered fills where, the order # and when (a supplier typed on a row stays)")
    check(all(i.eta == today + timedelta(days=3) for i in items), "and when it's expected")

late = (today - timedelta(days=1)).isoformat()
owner.post("/jobs/%d/materials/deliveries" % job_id, data=dict(CSRF, arrived=[str(item_ids[0])], **{
    "deliv_id[]": [str(i) for i in item_ids], "deliv_supplier[]": ["Cooper", "Cooper", "Home Depot"], "deliv_ref[]": ["SO-5512", "SO-5512", "HD-1"],
    "deliv_ordered[]": [today.isoformat()] * 3, "deliv_eta[]": [eta, late, eta], "deliv_tracking[]": ["", "https://track.example/1", ""]}))
with app.app_context():
    items = m.JobMaterialOrderItem.query.order_by(m.JobMaterialOrderItem.position).all()
    check(items[0].arrived_at is not None and items[1].arrived_at is None and items[2].order_ref == "HD-1" and items[1].tracking == "https://track.example/1",
          "each row saves; a ticked one is here")
    state = m.job_materials(db.session.get(m.Job, job_id))
check(state["words"].startswith("1 of 3 materials here · expected by"), "1 of 3 here, with when the rest is expected")

board = owner.get("/materials").get_data(as_text=True)
check("Waiting on materials" in board and "Pat Lee" in board and "Home Depot" in board and "HD-1" in board and "late" in board and "Service call" not in board,
      "Materials lists the jobs still waiting: where from, order #, when expected, what's late")
check(">⛟</span> Materials</a>" in owner.get("/").get_data(as_text=True), "it's in the sidebar")
r = owner.get("/schedule/jobs.json?q=701").get_json()["jobs"][0]
check(r["materials_ready"] is False and "1 of 3" in r["materials"], "the schedule box knows the job is waiting on materials")

# the schedule refuses the work until everything is here, unless Schedule anyway
day = (today + timedelta(days=7)).isoformat()
owner.post("/schedule/assign", data=dict(CSRF, job_id=job_id, date=day, start="07:30", end="16:00", days="1", what="Work", user_ids=[str(owner_id)]))
with app.app_context():
    check(m.JobScheduleVisit.query.filter_by(job_id=job_id).count() == 0, "work can't be scheduled while materials are out")
owner.post("/schedule/assign", data=dict(CSRF, job_id=job_id, date=day, start="07:30", end="09:00", days="1", what="Site review", user_ids=[str(owner_id)]))
with app.app_context():
    check(m.JobScheduleVisit.query.filter_by(job_id=job_id).count() == 1, "anything that isn't the work (a site review) still goes on")
owner.post("/jobs/%d/materials/deliveries" % job_id, data=dict(CSRF, all="arrived", **{"deliv_id[]": [str(i) for i in item_ids],
           "deliv_supplier[]": ["Cooper", "Cooper", "Home Depot"], "deliv_ref[]": ["SO-5512", "SO-5512", "HD-1"], "deliv_ordered[]": [today.isoformat()] * 3,
           "deliv_eta[]": [eta, late, eta], "deliv_tracking[]": ["", "", ""], "arrived": [str(item_ids[0])]}))
with app.app_context():
    check(m.job_materials(db.session.get(m.Job, job_id))["ready"], "Everything arrived marks the rest here")
check("Pat Lee" not in owner.get("/materials").get_data(as_text=True), "and the job leaves Materials")
owner.post("/schedule/assign", data=dict(CSRF, job_id=job_id, date=day, start="07:30", end="16:00", days="1", what="Work", user_ids=[str(owner_id)]))
with app.app_context():
    check(m.JobScheduleVisit.query.filter_by(job_id=job_id).count() == 2 and db.session.get(m.Job, job_id).status == "scheduled", "now the work goes on the calendar")
    it = db.session.get(m.JobMaterialOrderItem, item_ids[1]); it.arrived_at = None; db.session.commit()
owner.post("/schedule/assign", data=dict(CSRF, job_id=job_id, date=day, start="07:30", end="16:00", days="1", what="Work", user_ids=[str(owner_id)], materials_override="1"))
with app.app_context():
    check(m.JobScheduleVisit.query.filter_by(job_id=job_id).count() == 3, "Schedule anyway puts it on even with something still out")
check("materials here" in owner.get("/jobs/%d" % job_id).get_data(as_text=True), "the job page says where the materials are")

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    skip("Playwright is not installed (browser half)"); done()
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
    page.goto(base + "/schedule")
    page.locator("[data-assign-day]").first.click()
    page.fill("[data-assign-search]", "701")
    page.locator(".assign-job", has_text="#701").first.wait_for(timeout=4000)
    page.locator(".assign-job", has_text="#701").first.click()
    check(page.locator("[data-assign-override]").is_visible() and "Waiting on materials" in page.inner_text("[data-assign-materials]"), "picking the job says it's waiting on materials, with Schedule anyway")
    page.select_option("select[name=what]", "Site review")
    check(page.locator("[data-assign-override]").is_hidden(), "a site review doesn't need the materials")
    page.goto(base + "/jobs/%d/materials" % job_id)
    check(page.locator("#deliveries").is_visible(), "the deliveries panel shows on the material order")
    check(not errors, "no script errors" + ("" if not errors else ": " + "; ".join(errors)))
    browser.close()
done()
