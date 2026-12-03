"""Generate quote: a line's quantity changes right on the draft (a Panel upgrade x1 -> x2): the line is charged for it, the
options stay in price order, only drafts can change, and nothing below 1 is taken. Browser half: type 2, the Update button
shows, and the line is re-priced."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in, skip  # noqa: E402

m = make_site()
app, db = m.app, m.db
with app.app_context():
    m.set_company_setting("labor_rate", 100)
    breaker = m.PriceItem(name="200A main breaker", lookup_key="main", unit="ea", price=200)
    db.session.add(breaker); db.session.flush()
    service = m.Service(name="Panel upgrade", example_quantity="1 panel", estimated_labor_hours=8)
    db.session.add(service); db.session.flush()
    row = m.ServiceItem(service_id=service.id, name=breaker.name, quantity=1, unit="ea", unit_price=200)
    row.pricing_link = m.ServiceItemPricingLink(price_item=breaker); db.session.add(row)
    person = m.Client(first_name="Kim", last_name="Doe"); db.session.add(person); db.session.flush()
    job = m.Job(client=person, title="Panel", job_number=995, address_line1="9 Oak Ln", city="Lititz", state="PA", postal_code="17543")
    db.session.add(job); db.session.commit(); job_id, service_id = job.id, service.id
m.calculate_estimated_drive_time = lambda a: (20, 10)
owner = sign_in(m)
url = "/quoting/generate/%d" % job_id
owner.get(url)
with app.app_context():
    q = m.Quote.query.filter_by(job_id=job_id).first(); q.option_count = 3
    service = db.session.get(m.Service, service_id)
    for t, tier in enumerate(m.quote_tiers(3)):
        option = m.QuoteOption(tier=tier, title="Option %d" % t, description="", position=t); q.options.append(option)
        option.lines.append(m.QuoteOptionService(service=service, service_name=service.name, example_quantity=service.example_quantity, multiplier=1 + t,
                                                 unit_price=service.example_total, material_unit_price=service.material_total,
                                                 labor_hours_per_unit=8, labor_rate_snapshot=100, position=0))
    db.session.commit()
    quote_id = q.id
    line_id = q.options[0].lines[0].id
    one = q.options[0].lines[0].total
page = owner.get(url).get_data(as_text=True)
check('id="line-%d"' % line_id in page and 'name="quantity"' in page and "data-line-qty" in page, "every line on the draft has its quantity box")
owner.post("/quotes/lines/%d/quantity" % line_id, data=dict(CSRF, quantity="2"))
with app.app_context():
    line = db.session.get(m.QuoteOptionService, line_id)
    check(line.multiplier == 2 and abs(line.total - 2 * one) < 1e-6 and line.manually_edited, "Panel upgrade x1 -> x2: the line is charged for two")
    opts = sorted(db.session.get(m.Quote, quote_id).options, key=lambda o: o.position)
    check(all(a.total <= b.total for a, b in zip(opts, opts[1:])), "and the options stay in price order")
r = owner.post("/quotes/lines/%d/quantity" % line_id, data=dict(CSRF, quantity="0"))
with app.app_context():
    check(db.session.get(m.QuoteOptionService, line_id).multiplier == 2, "a quantity of 0 is refused (remove a line in Edit this option)")
with app.app_context():
    db.session.get(m.Quote, quote_id).status = "confirmed"; db.session.commit()
owner.post("/quotes/lines/%d/quantity" % line_id, data=dict(CSRF, quantity="5"))
with app.app_context():
    check(db.session.get(m.QuoteOptionService, line_id).multiplier == 2, "a confirmed quote is not changed here")
    db.session.get(m.Quote, quote_id).status = "draft"; db.session.commit()

# + Add a service to an option
with app.app_context():
    other = m.Service(name="Whole-home surge protection", example_quantity="1 job", estimated_labor_hours=1)
    db.session.add(other); db.session.commit(); other_id = other.id
    option_id = sorted(db.session.get(m.Quote, quote_id).options, key=lambda o: o.position)[1].id
found = owner.get("/quoting/pricing/find.json?services=1&q=surge").json["results"]
check([r["id"] for r in found] == ["s%d" % other_id] and found[0]["kind"] == "Service", "the service search lists services only")
page = owner.get(url).get_data(as_text=True)
check("＋ Add a service" in page and 'id="option-%d"' % option_id in page, "every option has + Add a service")
owner.post("/quotes/options/%d/add-service" % option_id, data=dict(CSRF, service_id="s%d" % other_id, quantity="2"))
with app.app_context():
    option = db.session.get(m.QuoteOption, option_id)
    added = [l for l in option.lines if l.service_id == other_id]
    service = db.session.get(m.Service, other_id)
    check(len(added) == 1 and added[0].multiplier == 2 and abs(added[0].total - 2 * service.example_total) < 1e-6 and added[0].manually_edited,
          "a service is added to that option, how many asked, priced from the Service")
    check(all(not any(l.service_id == other_id for l in o.lines) for o in db.session.get(m.Quote, quote_id).options if o.id != option_id), "only to that option")
owner.post("/quotes/options/%d/add-service" % option_id, data=dict(CSRF, service_id="", quantity="1"))
with app.app_context():
    check(len([l for l in db.session.get(m.QuoteOption, option_id).lines if l.service_id == other_id]) == 1, "nothing is added without a picked service")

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
    page.goto(base + url)
    page.locator("#line-%d" % line_id).locator("xpath=ancestor::details[contains(@class,'price-detail')]/summary").click()      # drafts open in edit mode; the price list is folded
    form = page.locator("#line-%d .line-qty-form" % line_id)
    check(form.locator("[data-line-qty-go]").is_hidden(), "the Update button waits until the number changes")
    form.locator("[data-line-qty]").fill("3")
    check(form.locator("[data-line-qty-go]").is_visible(), "and shows once it does")
    form.locator("[data-line-qty]").press("Enter")
    page.wait_for_load_state()
    page.locator("#line-%d" % line_id).wait_for(timeout=8000)
    with app.app_context():
        check(db.session.get(m.QuoteOptionService, line_id).multiplier == 3, "Enter saves it")
    page.locator("#line-%d" % line_id).locator("xpath=ancestor::details[contains(@class,'price-detail')]/summary").click()
    check(page.locator("#line-%d [data-line-qty]" % line_id).input_value() == "3", "and the draft shows the new quantity")
    card = page.locator("#option-%d" % option_id)
    card.locator(".add-service > summary").click()
    card.locator("[data-service-find]").fill("surge")
    card.locator("[data-service-menu] .price-suggestion").first.wait_for(timeout=5000)
    check(card.locator("[data-service-add]").is_disabled(), "Add waits until a service is picked")
    card.locator("[data-service-menu] .price-suggestion").first.dispatch_event("mousedown")
    card.locator(".add-service-form input[name=quantity]").fill("3")
    card.locator("[data-service-add]").click()
    page.wait_for_load_state()
    page.locator("#option-%d" % option_id).wait_for(timeout=8000)
    with app.app_context():
        check(sorted(l.multiplier for l in db.session.get(m.QuoteOption, option_id).lines if l.service_id == other_id) == [2, 3], "picking a service and Add puts it on the option")
    if os.environ.get("QTY_SHOT"):
        page.locator(".draft-option").first.screenshot(path=os.environ["QTY_SHOT"])
    check(not errors, "no script errors" + ("" if not errors else ": " + "; ".join(errors)))
    browser.close()
done()
