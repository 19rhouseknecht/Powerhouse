"""1.89.0 (the user, Dec 12, 2026): "within the presented quote or on the job itself start a second version of the quote, or third etc. and then
if there is a newer version and you happen to click on an old one to present a little popup says YOU ARE ENTERING AN OLDER VERSION OF THE QUOTE
do you want to continue? any new version of a quote does not edit or alter anything of an old quote from that job"."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in, skip  # noqa: E402

m = make_site()
app, db = m.app, m.db
owner = sign_in(m)
OLDER = "YOU ARE ENTERING AN OLDER VERSION OF THE QUOTE"

with app.app_context():
    me_id = m.User.query.filter_by(username="owner").first().id
    item = m.PriceItem(name="Gas regulator", lookup_key="gas-regulator", unit="ea", price=45)
    db.session.add(item); db.session.flush()
    svc = m.Service(name="Propane tank installation", category="Generators", example_quantity="1 tank", estimated_labor_hours=6)
    svc.items.append(m.ServiceItem(name="Gas regulator", quantity=1, unit="ea", unit_price=45, position=0))
    db.session.add(svc)
    person = m.Client(first_name="Pat", last_name="Lee"); db.session.add(person); db.session.flush()
    job = m.Job(client=person, title="Propane", job_number=983, status="awaiting_decision", address_line1="1 Main St", city="Sunbury", state="PA", postal_code="17801")
    db.session.add(job); db.session.flush()
    q1 = m.Quote(job=job, created_by_user_id=me_id, kind="residential", status="confirmed", revision=1, option_count=2, title="Propane — Service Options",
                 introduction="Thank you.", scope_of_work="- Set the tank", travel_origin_snapshot="", travel_destination_snapshot="")
    db.session.add(q1); db.session.flush()
    for pos, tier in enumerate(["Silver", "Gold"]):
        o = m.QuoteOption(tier=tier, title=tier + " tank", bullets_json=json.dumps(["Set a 500 gallon tank"]), position=pos)
        q1.options.append(o)
        line = m.QuoteOptionService(service=svc, service_name=svc.name, example_quantity="1", multiplier=1 + pos, unit_price=svc.example_total,
                                    material_unit_price=svc.material_total, labor_hours_per_unit=6, labor_rate_snapshot=100, position=0)
        o.lines.append(line); db.session.flush()
        line.parts.append(m.QuoteLinePart(price_item_id=item.id, name="Gas regulator", quantity=2, base_quantity=1, unit="ea", unit_price=45, position=0))
    db.session.commit()
    job_id, q1_id = job.id, q1.id

    def picture(qid):
        q = db.session.get(m.Quote, qid)
        return (q.status, q.revision, q.title, q.introduction, q.scope_of_work,
                [(o.tier, o.title, o.bullets_json, o.position, [(l.service_name, l.multiplier, l.labor_hours_per_unit, [(p.name, p.quantity) for p in l.parts]) for l in o.lines])
                 for o in q.options])
    before = picture(q1_id)

page = owner.get("/quotes/%d" % q1_id).get_data(as_text=True)
check(OLDER not in page and "Start a new version" in page, "the newest version opens without the popup and offers ＋ Start a new version")
page = owner.get("/jobs/%d" % job_id).get_data(as_text=True)
check("＋ New version" in page and "newest" in page, "the job's Quotes offers ＋ New version and marks the newest")

r = owner.post("/quotes/%d/new-version" % q1_id, data=CSRF)
check(r.status_code == 302 and r.headers["Location"].endswith("/quoting/generate/%d" % job_id), "a new version opens in Generate quote")
with app.app_context():
    q2 = m.Quote.query.filter(m.Quote.job_id == job_id, m.Quote.id != q1_id).one()
    q2_id = q2.id
    check(q2.status == "draft" and q2.revision == 2 and q2.from_quote_id == q1_id, "it is version 2, a draft, started from version 1")
    after = picture(q2_id)
    check(after[2:] == before[2:], "with version 1's wording, options, lines and their parts copied")
    check(picture(q1_id) == before, "and version 1 is unchanged")
    check(db.session.get(m.Job, job_id).status == "working_quote", "the job goes back to working on a quote")
    # change everything on version 2
    o = q2.options[0]; o.title = "Changed"; o.bullets_json = "[]"; o.lines[0].multiplier = 9; o.lines[0].parts[0].quantity = 7
    q2.introduction = "New words"; db.session.delete(q2.options[1]); db.session.commit()
    check(picture(q1_id) == before, "changing or removing anything on version 2 never touches version 1")

page = owner.get("/quoting/generate/%d" % job_id).get_data(as_text=True)
check("Quote version 2, started from version 1" in page, "Generate quote opens version 2 and says where it came from")
r = owner.post("/quotes/%d/new-version" % q1_id, data=CSRF, follow_redirects=True)
with app.app_context():
    check(m.Quote.query.filter_by(job_id=job_id).count() == 2 and "still being worked on" in r.get_data(as_text=True),
          "another new version waits while version 2 is being worked on")
page = owner.get("/quotes/%d" % q1_id).get_data(as_text=True)
check(OLDER in page and "version 2 (being worked on in Generate quote)" in page, "version 1 now opens with the older-version popup")

with app.app_context():
    q2 = db.session.get(m.Quote, q2_id); q2.status = "confirmed"; db.session.commit()
page = owner.get("/quotes/%d/manual-edit" % q1_id).get_data(as_text=True)
check(OLDER in page and "/quotes/%d" % q2_id in page, "the manual editor of version 1 asks too, with a way to open version 2")
check(OLDER not in owner.get("/quotes/%d" % q2_id).get_data(as_text=True), "version 2 doesn't ask")
owner.get("/quoting/generate/%d" % job_id)              # opening Generate quote makes an empty draft: not a newer version
with app.app_context():
    empty = m.Quote.query.filter_by(job_id=job_id, status="draft").one()
    check(empty.revision == 3, "the next draft is numbered 3 (%s)" % empty.revision)
check(OLDER not in owner.get("/quotes/%d" % q2_id).get_data(as_text=True), "an empty draft doesn't make version 2 older")
r = owner.post("/quotes/%d/new-version" % q2_id, data=CSRF)
with app.app_context():
    newest = m.Quote.query.filter_by(job_id=job_id).order_by(m.Quote.revision.desc()).first()
    check(newest.revision == 4 and newest.from_quote_id == q2_id, "a new version is always numbered after every other (%s)" % newest.revision)
    newest.status = "confirmed"; db.session.commit()
    q4_id = newest.id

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
            page = browser.new_page(viewport={"width": 1366, "height": 900})
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(base + "/login")
            page.fill('input[name="username"]', "owner"); page.fill('input[name="password"]', "a-long-password-1")
            page.click('button[type="submit"]'); page.wait_for_load_state()
            page.goto(base + "/jobs/%d" % job_id)
            page.click('.quote-history-row a[href="/quotes/%d"]' % q1_id); page.wait_for_load_state()
            dialog = page.locator("dialog[data-older-version]")
            check(dialog.is_visible() and page.evaluate("document.querySelector('dialog[data-older-version]').matches(':modal')"), "clicking an old version shows the popup over the page")
            page.keyboard.press("Escape"); page.mouse.click(5, 5)
            check(dialog.is_visible(), "it can't be clicked or escaped away")
            page.click("[data-older-continue]")
            check(not dialog.is_visible() and "/quotes/%d" % q1_id in page.url, "Yes, continue stays on the old version")
            page.click(".presentation-tabs a:has-text('Without pricing')"); page.wait_for_load_state()
            check(not page.locator("dialog[data-older-version]").is_visible(), "moving between the old version's own views doesn't ask again")
            page.goto(base + "/jobs/%d" % job_id)
            page.click('.quote-history-row a[href="/quotes/%d"]' % q1_id); page.wait_for_load_state()
            page.click("[data-older-newest]"); page.wait_for_load_state()
            check(page.url.endswith("/quotes/%d" % q4_id), "No opens the newest version (%s)" % page.url)
            check(not errors, "no script errors" + ("" if not errors else ": " + "; ".join(errors[:3])))
            browser.close()
    finally:
        server.shutdown()
done()
