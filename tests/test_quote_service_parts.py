"""Generate quote: a Service line shows the service's drawing as its picture; its parts drop down under it, and on this quote
they can be swapped for other Pricing Sheet items, changed in quantity, removed or added (the Service itself never changes,
the line is re-priced, and the material order follows); "Back to the service's parts" undoes it. Needs a price -> "Type it in":
a name, a quantity and an optional price. Browser half: swap a part by searching. Nothing calls OpenAI."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in, skip  # noqa: E402

m = make_site()
app, db = m.app, m.db
folder = os.path.join(app.static_folder, "uploads", "services")
os.makedirs(folder, exist_ok=True)
with open(os.path.join(folder, "cccccccccccccccc-drawing.png"), "wb") as handle:
    handle.write(b"\x89PNG\r\n\x1a\n")
with app.app_context():
    m.set_company_setting("labor_rate", 100)
    meter = m.PriceItem(name="200A meter base", lookup_key="meter", unit="ea", price=120, labor_hours_per_unit=1, image_path="img/logo-wordmark.png")
    meter320 = m.PriceItem(name="320A meter base", lookup_key="meter320", unit="ea", price=300, labor_hours_per_unit=1.5)
    ser = m.PriceItem(name="2/0 aluminum SER", lookup_key="ser", unit="ft", price=4, labor_hours_per_unit=0.05)
    rod = m.PriceItem(name="Ground rod 8ft", lookup_key="rod", unit="ea", price=15, labor_hours_per_unit=0.5)
    db.session.add_all([meter, meter320, ser, rod]); db.session.flush()
    service = m.Service(name="200A Service — Overhead", example_quantity="1 service", estimated_labor_hours=10, drawing_filename="cccccccccccccccc-drawing.png")
    db.session.add(service); db.session.flush()
    for position, (item, qty) in enumerate(((meter, 1), (ser, 25))):
        row = m.ServiceItem(service_id=service.id, name=item.name, quantity=qty, unit=item.unit, unit_price=item.price, position=position)
        row.pricing_link = m.ServiceItemPricingLink(price_item=item); db.session.add(row)
    person = m.Client(first_name="Kim", last_name="Doe"); db.session.add(person); db.session.flush()
    job = m.Job(client=person, title="Service upgrade", job_number=994, address_line1="9 Oak Ln", city="Lititz", state="PA", postal_code="17543")
    db.session.add(job); db.session.commit()
    ids = {"meter": meter.id, "meter320": meter320.id, "ser": ser.id, "rod": rod.id}; service_id, job_id = service.id, job.id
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
                                                 labor_hours_per_unit=service.estimated_labor_hours, labor_rate_snapshot=100, position=0))
        option.lines.append(m.QuoteOptionService(service_name="Whole-home surge protector", example_quantity="Pricing pending", multiplier=1, unit_price=0, position=1))
    db.session.commit()
    quote_id = q.id
    line_id = q.options[0].lines[0].id
    check(q.options[0].lines[0].pictures == [("200A Service — Overhead", "uploads/services/cccccccccccccccc-drawing.png")], "a Service line's picture is the service's drawing")

page = owner.get(url).get_data(as_text=True)
check('src="/static/uploads/services/cccccccccccccccc-drawing.png"' in page, "the draft shows the drawing beside the service")
check('id="svc-line-%d"' % line_id in page and "2 parts" in page and 'value="2/0 aluminum SER"' in page and 'form="svc-parts-form-%d"' % line_id in page
      and 'id="svc-parts-form-%d"' % line_id in page, "the service's parts drop down under its arrow, ready to edit (1.77.0)")

# swap the 200A meter for the 320A, 25 -> 40 ft of SER, add 2 ground rods
r = owner.post("/quotes/lines/%d/parts" % line_id, data=dict(CSRF, **{
    "part_item[]": [str(ids["meter320"]), str(ids["ser"])], "part_name[]": ["320A meter base", "2/0 aluminum SER"], "part_base[]": ["1", "25"],
    "part_qty[]": ["1", "40"], "part_unit[]": ["ea", "ft"], "part_price[]": ["300", "4"], "new_item": str(ids["rod"]), "new_name": "Ground rod 8ft", "new_qty": "2"}))
with app.app_context():
    line = db.session.get(m.QuoteOptionService, line_id)
    labor = 10 + (40 - 25) * 0.05 + 2 * 0.5 + 0 * 1.5
    check([(p.name, p.quantity) for p in line.parts] == [("320A meter base", 1), ("2/0 aluminum SER", 40), ("Ground rod 8ft", 2)],
          "a part is swapped, a quantity raised and a part added, on this quote")
    check(abs(line.material_unit_price - (300 + 40 * 4 + 2 * 15)) < 1e-6 and abs(line.labor_hours_per_unit - labor) < 1e-6
          and abs(line.total - (300 + 160 + 30 + labor * 100)) < 1e-6, "the line is re-priced from its parts (labor for what changed)")
    check(line.manually_edited, "and it counts as a manual edit")
    service = db.session.get(m.Service, service_id)
    check([(i.current_name, i.quantity) for i in service.items] == [("200A meter base", 1), ("2/0 aluminum SER", 25)], "the Service itself never changes")
    other = db.session.get(m.Quote, quote_id).options[1].lines[0]
    check(not other.parts and abs(other.material_unit_price - service.material_total) < 1e-6, "other options keep the service as it is")
page = owner.get(url).get_data(as_text=True)
check("changed for this quote" in page and "Back to the Service's own parts" in page, "the draft says the parts were changed, with a way back")
owner.post("/quotes/lines/%d/parts" % line_id, data=dict(CSRF, reset="1"))
with app.app_context():
    line = db.session.get(m.QuoteOptionService, line_id)
    check(not line.parts and abs(line.material_unit_price - (120 + 25 * 4)) < 1e-6 and line.labor_hours_per_unit == 10, "Back to the service's parts undoes it")

# Needs a price -> Type it in
rows = None
with app.app_context():
    rows = m.pricing_needed_rows(db.session.get(m.Quote, quote_id))
key = rows[0]["key"]
page = owner.get(url).get_data(as_text=True)
check("Can't find it? Type it in" in page and 'name="typed_price_0"' in page, "Needs a price can take a typed-in item")
owner.post("/quotes/%d/type-missing" % quote_id, data=dict(CSRF, typed="0", key_0=key, typed_name_0="Siemens whole-home surge protector", typed_qty_0="", typed_unit_0="ea", typed_price_0=""))
with app.app_context():
    lines = [o.lines[1] for o in db.session.get(m.Quote, quote_id).options]
    check(all(l.service_name == "Siemens whole-home surge protector" and l.is_missing for l in lines), "without a price it keeps the new name and still needs a price")
with app.app_context():
    key = m.pricing_needed_rows(db.session.get(m.Quote, quote_id))[0]["key"]
owner.post("/quotes/%d/type-missing" % quote_id, data=dict(CSRF, typed="0", key_0=key, typed_name_0="Siemens whole-home surge protector", typed_qty_0="1",
                                                           typed_unit_0="ea", typed_price_0="189.50", typed_save_0="1"))
with app.app_context():
    item = m.PriceItem.query.filter_by(name="Siemens whole-home surge protector").first()
    lines = [o.lines[1] for o in db.session.get(m.Quote, quote_id).options]
    check(item is not None and item.price == 189.5 and item.category == "Added on quotes", "with a price (ticked) it is added to the Pricing Sheet")
    check(all(l.price_item_id == item.id and not l.is_missing and l.multiplier == 1 for l in lines), "and every option's line is priced from it")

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
    box = page.locator("#svc-line-%d" % line_id)
    box.locator("summary").first.click()                          # 1.77.0: the arrow on the Service line in the option editor
    first = box.locator("[data-part-row]").first
    first.locator("[data-part-name]").fill("320A")
    first.locator(".price-suggestion").first.wait_for(timeout=5000)
    first.locator(".price-suggestion").first.dispatch_event("mousedown")
    check(first.locator("[data-part-item]").input_value() == str(ids["meter320"]) and first.locator("[data-part-price]").input_value() == "300.00",
          "typing over a part's name and picking swaps it for another Pricing Sheet item")
    first.locator("[data-part-name]").press("Tab")                 # 1.79.0: leaving the field saves it
    page.wait_for_function("() => [...document.querySelectorAll('[data-autosave-said]')].some(e => e.textContent.includes('Saved'))", timeout=8000)
    with app.app_context():
        line = db.session.get(m.QuoteOptionService, line_id)
        check([p.name for p in line.parts][:1] == ["320A meter base"], "and saving keeps it on this quote")
    if os.environ.get("PARTS_SHOT"):
        page.goto(base + url); page.locator("#svc-line-%d summary" % line_id).first.click()
        page.locator("#svc-line-%d" % line_id).locator("xpath=..").screenshot(path=os.environ["PARTS_SHOT"])
    check(not errors, "no script errors" + ("" if not errors else ": " + "; ".join(errors)))
    browser.close()
done()
