"""1.83.0 (the user, Dec 11, 2026): "i want within a service the total labor hours to be a calculation of all the parts and materials with
their time per whatever ... within a quote if i remove a line item from the service its loweing the amount of hours that service takes.
dont delete the labor hours i have typed for each service just call it like proposed time and the calculated one actual time"."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in, skip  # noqa: E402

m = make_site()
app, db = m.app, m.db
owner = sign_in(m)

with app.app_context():
    me_id = m.User.query.filter_by(username="owner").first().id
    panel = m.PriceItem(name="200A panel", lookup_key="200a panel", category="Panels", unit="ea", price=300, labor_hours_per_unit=3, active=True)
    breaker = m.PriceItem(name="20A breaker", lookup_key="20a breaker", category="Breakers", unit="ea", price=10, labor_hours_per_unit=0.25, active=True)
    tape = m.PriceItem(name="Electrical tape", lookup_key="electrical tape", category="General", unit="ea", price=3, active=True)
    db.session.add_all([panel, breaker, tape]); db.session.flush()
    svc = m.Service(name="Panel swap", category="Panels", example_quantity="1 panel", estimated_labor_hours=8)
    for pos, (item, qty) in enumerate([(panel, 1), (breaker, 8), (tape, 2)]):
        line = m.ServiceItem(name=item.name, quantity=qty, unit="ea", unit_price=item.price, position=pos)
        line.pricing_link = m.ServiceItemPricingLink(price_item=item)
        svc.items.append(line)
    db.session.add(svc); db.session.commit()
    svc_id, panel_id, breaker_id, tape_id = svc.id, panel.id, breaker.id, tape.id

# 1. both times, the proposed one still charged
with app.app_context():
    svc = db.session.get(m.Service, svc_id)
    check(abs(svc.calculated_labor_hours - 5) < 1e-9, "the calculated time is every part's quantity × its labor per unit (3 + 8 × 0.25)")
    check([i.current_name for i in svc.parts_without_labor] == ["Electrical tape"], "parts with no labor time are named")
    check(svc.use_calculated_labor is False and svc.labor_hours == 8, "a Service keeps charging its proposed (typed) time until switched")
    rate = m.get_labor_rate()
    check(abs(svc.labor_total - 8 * rate) < 1e-6, "its labor total is the proposed time")
page = owner.get("/quoting/services/%d" % svc_id).get_data(as_text=True)
check("Proposed 8 hr · Calculated 5 hr" in page and "quotes use the proposed time" in page, "the Service page shows both times and which one quotes use")
check("No labor time on the Pricing Sheet" in page and "Labor 0.25 hr / ea · 2 hr" in page, "and each part's labor time")
form = owner.get("/quoting/services/%d/edit" % svc_id).get_data(as_text=True)
check("Proposed time (hours)" in form and "Quotes use the calculated time" in form and 'name="item_labor[]"' in form, "the form names the proposed time, the switch and a labor box per part")


def post(rows, switch, labor_sent=True, labors=True):
    data = dict(CSRF, name="Panel swap", category="Panels", example_quantity="1 panel", estimated_labor_hours="8")
    data["item_name[]"] = [r[0] for r in rows]
    data["item_quantity[]"] = [r[1] for r in rows]
    data["item_unit[]"] = ["ea" for _ in rows]
    data["item_price[]"] = [r[2] for r in rows]
    data["item_price_id[]"] = [r[3] for r in rows]
    data["item_cooper_part_number[]"] = ["" for _ in rows]
    data["item_notes[]"] = ["" for _ in rows]
    if labors:
        data["item_labor[]"] = [r[4] for r in rows]
    if labor_sent:
        data["labor_sent"] = "1"
    if switch:
        data["use_calculated_labor"] = "1"
    return owner.post("/quoting/services/%d/edit" % svc_id, data=data)


rows = [("200A panel", "1", "300", str(panel_id), "3"), ("20A breaker", "8", "10", str(breaker_id), "0.25"), ("Electrical tape", "2", "3", str(tape_id), "0.1")]
r = post(rows, switch=True)
check(r.status_code == 302, "the form saves")
with app.app_context():
    svc = db.session.get(m.Service, svc_id)
    check(svc.use_calculated_labor is True, "the switch is saved")
    check(db.session.get(m.PriceItem, tape_id).labor_hours_per_unit == 0.1, "a labor time typed on a part is kept on its Pricing Sheet item")
    check(abs(svc.calculated_labor_hours - 5.2) < 1e-9 and abs(svc.labor_hours - 5.2) < 1e-9, "switched on, the Service charges the calculated time")
    check(svc.estimated_labor_hours == 8, "and the proposed time is kept as typed")
r = post([(a, b, c, d, "") for a, b, c, d, _ in rows], switch=True)
with app.app_context():
    check(db.session.get(m.PriceItem, tape_id).labor_hours_per_unit == 0.1, "a blank labor box changes nothing on the sheet")
r = post(rows, switch=False, labor_sent=False)
with app.app_context():
    check(db.session.get(m.Service, svc_id).use_calculated_labor is True, "a form that doesn't show the switch leaves it as it was")
r = post([(a, b, c, d, "x") for a, b, c, d, _ in rows], switch=True)
check(r.status_code == 400 and "must be a number of hours" in r.get_data(as_text=True), "a labor time that isn't a number is refused")
with app.app_context():
    check(len(db.session.get(m.Service, svc_id).items) == 3, "and the Service's parts are untouched")

# 2. a quote: the line's hours follow the parts in calculated mode, and a part taken off takes its time with it
with app.app_context():
    svc = db.session.get(m.Service, svc_id)
    person = m.Client(first_name="Pat", last_name="Lee"); db.session.add(person); db.session.flush()
    job = m.Job(client=person, title="Panel", job_number=983, address_line1="1 Main St", city="Sunbury", state="PA", postal_code="17801")
    db.session.add(job); db.session.flush()
    q = m.Quote(job=job, created_by_user_id=me_id, kind="residential", status="draft", option_count=1, travel_origin_snapshot="", travel_destination_snapshot="")
    db.session.add(q); db.session.flush()
    o = m.QuoteOption(tier="Gold", title="Gold", bullets_json="[]", position=0); q.options.append(o)
    db.session.commit()
    option_id, job_id = o.id, job.id
r = owner.post("/quotes/options/%d/add-service" % option_id, data=dict(CSRF, service_id=str(svc_id), quantity="1"))
with app.app_context():
    line = db.session.get(m.QuoteOption, option_id).lines[0]
    line_id = line.id
    check(abs(line.labor_hours_per_unit - 5.2) < 1e-9, "a Service added to a quote carries its calculated time when switched on")
    parts = [(i.current_name, i.catalog_item.id, i.quantity) for i in line.service.items]
# take the breakers off this quote's copy
data = dict(CSRF, **{"part_item[]": [str(p[1]) for p in parts], "part_name[]": [p[0] for p in parts], "part_base[]": [str(p[2]) for p in parts],
                     "part_qty[]": [str(p[2]) for p in parts], "part_unit[]": ["ea"] * 3, "part_price[]": ["0"] * 3, "part_remove[]": ["1"]})
owner.post("/quotes/lines/%d/parts" % line_id, data=data)
with app.app_context():
    line = db.session.get(m.QuoteOptionService, line_id)
    check(abs(line.labor_hours_per_unit - 3.2) < 1e-9, "removing a part from the quote's Service lowers its hours (5.2 → 3.2)")
    check(db.session.get(m.Service, svc_id).items and len(db.session.get(m.Service, svc_id).items) == 3, "the Service itself keeps its parts")
page = owner.get("/quoting/generate/%d?open_line=%d" % (job_id, line_id)).get_data(as_text=True)
check("calculated from the parts" in page, "the quote's Service line says its time is calculated from the parts")

# 3. switched off: the proposed time as before (plus what changed)
with app.app_context():
    svc = db.session.get(m.Service, svc_id); svc.use_calculated_labor = False; db.session.commit()
    line = db.session.get(m.QuoteOptionService, line_id)
    m.reprice_service_line(line); db.session.commit()
    check(abs(line.labor_hours_per_unit - 8) < 1e-9, "switched off, the line goes back to the proposed time")
    copy = m.copy_service(svc, "Panel swap copy")
    if True:
        svc.use_calculated_labor = True
        copy2 = m.copy_service(svc, "Panel swap copy 2")
        check(copy2.use_calculated_labor is True and copy.use_calculated_labor is False, "a copied Service keeps the switch")
        db.session.rollback()

# 4. the form's calculated time follows the boxes as they are typed (browser)
try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None
if sync_playwright is None:
    skip("browser check: Playwright is not installed")
else:
    import threading
    from werkzeug.serving import make_server
    server = make_server("127.0.0.1", 0, app); port = server.server_port
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d" % port
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.environ.get("PW_CHROMIUM") or None)
            page = browser.new_page()
            page.goto(base + "/login")
            page.fill('input[name="username"]', "owner"); page.fill('input[name="password"]', "a-long-password-1")
            page.click('button[type="submit"]'); page.wait_for_load_state()
            page.goto(base + "/quoting/services/%d/edit" % svc_id)
            hours = page.locator("[data-labor-calc-hours]")
            check(hours.inner_text().strip() == "5.2", "the form shows the calculated time")
            page.locator(".item-labor-input").nth(0).fill("4")
            check(hours.inner_text().strip() == "6.2", "changing a part's labor box updates it at once")
            page.locator('input[name="item_quantity[]"]').nth(1).fill("4")
            check(hours.inner_text().strip() == "5.2", "and so does changing a quantity")
            page.locator(".item-labor-input").nth(2).fill("")
            check("Electrical tape" in page.locator("[data-labor-calc-missing]").inner_text(), "a part without labor is named")
            browser.close()
    finally:
        server.shutdown()
done()
