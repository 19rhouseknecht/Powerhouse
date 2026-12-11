"""1.77.0 (the user, Dec 11, 2026): "keep all services even the ones i manually add at the top of the option. also when i say list whats in
the service i want to be able to edit all the items in the service which only edits it for the quote not the actual service. also i want
to be able to remove an option during the quote editing." """
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in, skip  # noqa: E402

m = make_site()
app, db = m.app, m.db
owner = sign_in(m)

with app.app_context():
    me_id = m.User.query.filter_by(username="owner").first().id
    tank = m.Service(name="500 Gallon Propane Tank Install", category="Generators", example_quantity="1 tank", estimated_labor_hours=6)
    tank.items.append(m.ServiceItem(name="500 gallon propane tank", quantity=1, unit="ea", unit_price=1800, position=0))
    tank.items.append(m.ServiceItem(name="Gas regulator", quantity=2, unit="ea", unit_price=45, position=1))
    fan = m.Service(name="Ceiling fan install", category="Fans", example_quantity="1 fan", estimated_labor_hours=1.5)
    fan.items.append(m.ServiceItem(name="Fan brace box", quantity=1, unit="ea", unit_price=20, position=0))
    db.session.add_all([tank, fan])
    person = m.Client(first_name="Pat", last_name="Lee"); db.session.add(person); db.session.flush()
    job = m.Job(client=person, title="Propane", job_number=975, address_line1="1 Main St", city="Sunbury", state="PA", postal_code="17801")
    db.session.add(job); db.session.flush()
    q = m.Quote(job=job, created_by_user_id=me_id, kind="residential", status="draft", option_count=3, travel_origin_snapshot="", travel_destination_snapshot="")
    db.session.add(q); db.session.flush()
    for t, tier in enumerate(["Economy", "Silver", "Gold"]):
        o = m.QuoteOption(tier=tier, title=tier, bullets_json="[]", position=t); q.options.append(o)
        o.lines.append(m.QuoteOptionService(service_name="Gas pipe 3/4 in", example_quantity="Pricing pending", multiplier=40, unit_price=0, position=0))
        o.lines.append(m.QuoteOptionService(service_name="Trenching", example_quantity="Pricing pending", multiplier=1, unit_price=0, position=1))
        o.lines.append(m.QuoteOptionService(service=tank, service_name=tank.name, example_quantity=tank.example_quantity, multiplier=1,
                                            unit_price=tank.example_total, material_unit_price=tank.material_total, labor_hours_per_unit=6,
                                            labor_rate_snapshot=100, position=2))
    db.session.commit()
    quote_id, job_id, tank_id, fan_id = q.id, job.id, tank.id, fan.id
    gold_id = [o.id for o in q.options if o.tier == "Gold"][0]
    economy_id = [o.id for o in q.options if o.tier == "Economy"][0]

# 1. Services first in the option, whatever order they were added in
with app.app_context():
    gold = db.session.get(m.QuoteOption, gold_id)
    check([l.service_name for l in gold.lines] == ["500 Gallon Propane Tank Install", "Gas pipe 3/4 in", "Trenching"], "the Service line is at the top of the option")
    gold.lines.append(m.QuoteOptionService(service=db.session.get(m.Service, fan_id), service_name="Ceiling fan install", example_quantity="1 fan",
                                           multiplier=2, unit_price=50, material_unit_price=20, labor_hours_per_unit=1.5, labor_rate_snapshot=100,
                                           position=len(gold.lines)))
    db.session.commit()
with app.app_context():
    names = [l.service_name for l in db.session.get(m.QuoteOption, gold_id).lines]
    check(names[:2] == ["500 Gallon Propane Tank Install", "Ceiling fan install"] and names[2:] == ["Gas pipe 3/4 in", "Trenching"],
          "a Service added by hand later joins the Services at the top")
page = owner.get("/quoting/generate/%d" % job_id).get_data(as_text=True)
gold_part = page.split('id="option-%d"' % gold_id, 1)[1] if 'id="option-%d"' % gold_id in page else page
check(gold_part.find("Ceiling fan install") < gold_part.find("Gas pipe 3/4 in") and gold_part.find("500 Gallon Propane Tank Install") < gold_part.find("Gas pipe 3/4 in"),
      "the draft page draws the Services first")

# 2. a Service's parts are edited under its arrow, for this quote only
with app.app_context():
    line_id = [l.id for l in db.session.get(m.QuoteOption, gold_id).lines if l.service_id == tank_id][0]
check('form="svc-parts-form-%d" name="part_name[]"' % line_id in page and 'id="svc-parts-form-%d"' % line_id in page, "the parts under the arrow are fields of their own form")
check(page.count('<form id="svc-parts-form-%d"' % line_id) == 1, "that form is drawn once, outside the option's form")
r = owner.post("/quotes/lines/%d/parts" % line_id, data=dict(CSRF, **{
    "part_item[]": ["", ""], "part_name[]": ["1000 gallon propane tank", "Gas regulator"], "part_base[]": ["1", "2"],
    "part_qty[]": ["1", "3"], "part_unit[]": ["ea", "ea"], "part_price[]": ["2600", "45"], "new_name": "Tank pad", "new_qty": "1", "new_price": "150"}))
check(r.status_code == 302 and "open_line=%d" % line_id in r.headers["Location"] and r.headers["Location"].endswith("#svc-line-%d" % line_id),
      "saving comes back to the Service line, opened")
with app.app_context():
    line = db.session.get(m.QuoteOptionService, line_id)
    check([(p.name, p.quantity, p.unit_price) for p in line.parts] == [("1000 gallon propane tank", 1, 2600), ("Gas regulator", 3, 45), ("Tank pad", 1, 150)],
          "every part can be changed, and one added")
    check(abs(line.material_unit_price - (2600 + 135 + 150)) < 1e-6, "the line is priced from them")
    tank = db.session.get(m.Service, tank_id)
    check([(i.current_name, i.quantity) for i in tank.items] == [("500 gallon propane tank", 1), ("Gas regulator", 2)], "the Service itself is unchanged")
page = owner.get(r.headers["Location"]).get_data(as_text=True)
check('id="svc-line-%d" data-svc-line="%d" open' % (line_id, line_id) in page, "and the arrow is open on the way back")
check("changed for this quote" in page, "it says the parts were changed for this quote")

# 4. Add another manual line: a Pricing Sheet material picked under the name, or anything typed
with app.app_context():
    pad = m.PriceItem(name="Propane tank concrete pad", lookup_key="propanepad", category="Gas", unit="ea", price=210, labor_hours_per_unit=2, active=True)
    db.session.add(pad); db.session.commit(); pad_id = pad.id
r = owner.get("/quoting/pricing/find.json?items=1&q=concrete+pad")
rows = (r.get_json() or {}).get("results") or []
check(any(x["id"] == str(pad_id) and x["labor"] == 2 for x in rows), "the search under the name finds Pricing Sheet materials (with their labor)")
page = owner.get("/quoting/generate/%d" % job_id).get_data(as_text=True)
check('name="new_line_item"' in page and "data-new-menu" in page, "Add another manual line has the Pricing Sheet picker")
owner.post("/quote-options/%d/edit" % gold_id, data=dict(CSRF, title="Gold", new_line_name="Propane tank concrete pad",
           new_line_item=str(pad_id), new_line_quantity="1", new_line_material="210.00", new_line_labor_hours="2"))
with app.app_context():
    lines = [l for l in db.session.get(m.QuoteOption, gold_id).lines if l.service_name == "Propane tank concrete pad"]
    check(lines and lines[0].price_item_id == pad_id and not lines[0].is_missing and lines[0].material_unit_price == 210 and lines[0].labor_hours_per_unit == 2,
          "a picked material is priced from the Pricing Sheet")
# 3. removing an option
r = owner.post("/quotes/options/%d/remove" % economy_id, data=CSRF)
with app.app_context():
    q = db.session.get(m.Quote, quote_id)
    check([o.tier for o in sorted(q.options, key=lambda o: o.position)] == ["Silver", "Gold"] and q.option_count == 2, "the draft's option is removed and the rest renumbered")
    check([o.position for o in sorted(q.options, key=lambda o: o.position)] == [0, 1], "positions run from 0 again")
    check(db.session.get(m.QuoteOption, economy_id) is None, "it is gone with its lines")
page = owner.get("/quoting/generate/%d" % job_id).get_data(as_text=True)
check(page.count("Remove this option</button>") == 2, "each option has Remove this option while there are two or more")
with app.app_context():
    silver_id = [o.id for o in db.session.get(m.Quote, quote_id).options if o.tier == "Silver"][0]
    db.session.add(m.JobAgreement(job_id=job_id, quote_option_id=gold_id, token="t-1977")); db.session.commit()
owner.post("/quotes/options/%d/remove" % gold_id, data=CSRF)
with app.app_context():
    check(db.session.get(m.QuoteOption, gold_id) is not None, "an option the client's agreement is on is never removed")
    m.JobAgreement.query.filter_by(token="t-1977").delete(); db.session.commit()
owner.post("/quotes/options/%d/remove" % silver_id, data=CSRF)
r = owner.post("/quotes/options/%d/remove" % gold_id, data=CSRF)
with app.app_context():
    q = db.session.get(m.Quote, quote_id)
    check([o.tier for o in q.options] == ["Gold"], "the last option is never removed")
page = owner.get("/quoting/generate/%d" % job_id).get_data(as_text=True)
check("Remove this option</button>" not in page, "and its button is gone")

# the manual editor of a sent quote removes one too
with app.app_context():
    q = db.session.get(m.Quote, quote_id)
    m.duplicate_quote_option(q.options[0]); q.status = "confirmed"; q.title = q.title or "Propane"; db.session.commit()
    ids = [o.id for o in sorted(q.options, key=lambda o: o.position)]
page = owner.get("/quotes/%d/manual-edit" % quote_id).get_data(as_text=True)
check('value="remove-%d"' % ids[0] in page, "the manual editor has Remove this option")
form = {"csrf_token": CSRF["csrf_token"], "then": "remove-%d" % ids[1], "quote_title": "Propane"}
with app.app_context():
    for o in db.session.get(m.Quote, quote_id).options:
        form["option_tier_%d" % o.id] = o.tier; form["option_title_%d" % o.id] = o.title or o.tier
        form["option_price_%d" % o.id] = "%.2f" % o.total
r = owner.post("/quotes/%d/manual-edit" % quote_id, data=form)
with app.app_context():
    q = db.session.get(m.Quote, quote_id)
    check(r.status_code == 302 and [o.id for o in q.options] == [ids[0]] and q.option_count == 1, "it saves and removes that option")

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    skip("Playwright is not installed (browser half)"); done()
import threading  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402

with app.app_context():
    q = db.session.get(m.Quote, quote_id); q.status = "draft"
    m.duplicate_quote_option(q.options[0]); db.session.commit()
    line_id = [l.id for l in sorted(q.options, key=lambda o: o.position)[0].lines if l.service_id == tank_id][0]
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
    page.goto(base + "/quoting/generate/%d" % job_id)
    head = page.locator("#svc-line-%d" % line_id)
    head.locator("summary").first.click()
    head.locator('input[name="part_qty[]"]').nth(1).fill("5")
    head.locator('input[name="part_qty[]"]').nth(1).press("Tab")      # 1.79.0: saved by itself
    page.wait_for_function("() => [...document.querySelectorAll('[data-autosave-said]')].some(e => e.textContent.includes('Saved'))", timeout=8000)
    with app.app_context():
        line = db.session.get(m.QuoteOptionService, line_id)
        check([p.quantity for p in line.parts][1:2] == [5], "a quantity typed under the arrow is saved for this quote")
    check(page.locator("#svc-line-%d" % line_id).get_attribute("open") is not None, "the arrow is still open after saving")
    box = page.locator("[data-new-line]").first
    box.locator("[data-new-name]").fill("concrete pad")
    box.locator("[data-new-menu] .price-suggestion").first.wait_for(timeout=5000)
    check(box.locator("[data-new-menu] .price-suggestion").count() >= 2 and "Propane tank concrete pad" in box.locator("[data-new-menu]").inner_text()
          and "as typed" in box.locator("[data-new-menu]").inner_text(), "typing a new line shows Pricing Sheet materials below it, and a way to keep what was typed")
    box.locator("[data-new-menu] .price-suggestion").first.dispatch_event("mousedown")
    check(box.locator("[data-new-item]").input_value() == str(pad_id) and box.locator("[data-new-material]").input_value() == "210.00"
          and box.locator("[data-new-labor]").input_value() == "2", "picking one fills its price and labor")
    box.locator("[data-new-name]").fill("Hand-dug trench by the owner")
    check(box.locator("[data-new-item]").input_value() == "" and "Not on the Pricing Sheet" in box.locator("[data-new-said]").inner_text(),
          "typing something else is fine: it is added as typed")
    box.locator("[data-new-name]").fill("")                       # (leaving a typed new line would add it)
    with app.app_context():
        q = db.session.get(m.Quote, quote_id); before = len(q.options)
    page.once("dialog", lambda d: d.accept())
    page.locator(".remove-option-btn").first.click()
    page.wait_for_load_state()
    with app.app_context():
        check(len(db.session.get(m.Quote, quote_id).options) == before - 1, "Remove this option asks, then removes it")
    check(not errors, "no script errors (%s)" % errors[:1])
    browser.close()
server.shutdown()
done()
