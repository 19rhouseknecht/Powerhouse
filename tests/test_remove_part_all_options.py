"""1.87.0 (the user, Dec 12, 2026): "on generate a quote, within a service when editing the materials, i want an additional option from remove
this item, and it should be remove this item from all options meaning every option that has that service in it gets that item removed"."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in, skip  # noqa: E402

m = make_site()
app, db = m.app, m.db
owner = sign_in(m)
AUTO = {"X-Autosave": "1", "Accept": "application/json"}

with app.app_context():
    me_id = m.User.query.filter_by(username="owner").first().id
    regulator = m.PriceItem(name="Gas regulator", lookup_key="gas-regulator", unit="ea", price=45, labor_hours_per_unit=0.5)
    tank_item = m.PriceItem(name="500 gallon propane tank", lookup_key="500-gallon-propane-tank", unit="ea", price=1800, labor_hours_per_unit=2)
    db.session.add_all([regulator, tank_item]); db.session.flush()
    tank = m.Service(name="Propane tank installation", category="Generators", example_quantity="1 tank", estimated_labor_hours=6, option_name="Single regulator", option_sort=10)
    tank.items.append(m.ServiceItem(name="500 gallon propane tank", quantity=1, unit="ea", unit_price=1800, position=0))
    tank.items.append(m.ServiceItem(name="Gas regulator", quantity=1, unit="ea", unit_price=45, position=1))
    db.session.add(tank); db.session.flush()
    tank.option_group_id = tank.id
    dual = m.Service(name="Propane tank installation — Dual regulator", category="Generators", example_quantity="1 tank", estimated_labor_hours=7,
                     option_group_id=tank.id, option_name="Dual regulator", option_sort=20)
    dual.items.append(m.ServiceItem(name="500 gallon propane tank", quantity=1, unit="ea", unit_price=1800, position=0))
    dual.items.append(m.ServiceItem(name="Gas regulator", quantity=2, unit="ea", unit_price=45, position=1))
    fan = m.Service(name="Ceiling fan install", category="Fans", example_quantity="1 fan", estimated_labor_hours=1.5)
    fan.items.append(m.ServiceItem(name="Gas regulator", quantity=1, unit="ea", unit_price=45, position=0))   # same part, other Service
    fan.items.append(m.ServiceItem(name="Fan box", quantity=1, unit="ea", unit_price=20, position=1))
    db.session.add_all([dual, fan])
    person = m.Client(first_name="Pat", last_name="Lee"); db.session.add(person); db.session.flush()
    job = m.Job(client=person, title="Propane", job_number=981, address_line1="1 Main St", city="Sunbury", state="PA", postal_code="17801")
    db.session.add(job); db.session.flush()
    q = m.Quote(job=job, created_by_user_id=me_id, kind="residential", status="draft", option_count=4, travel_origin_snapshot="", travel_destination_snapshot="")
    db.session.add(q); db.session.flush()
    lines = {}
    for pos, (tier, svc) in enumerate([("Economy", fan), ("Silver", tank), ("Gold", tank), ("Platinum", dual)]):
        o = m.QuoteOption(tier=tier, title=tier, bullets_json="[]", position=pos); q.options.append(o)
        line = m.QuoteOptionService(service=svc, service_name=svc.name, example_quantity=svc.example_quantity, multiplier=1, unit_price=svc.example_total,
                                    material_unit_price=svc.material_total, labor_hours_per_unit=svc.labor_hours, labor_rate_snapshot=100, position=0)
        o.lines.append(line)
        db.session.flush(); lines[tier] = line.id
    db.session.commit()
    job_id, quote_id = job.id, q.id
    tank_id, dual_id = tank.id, dual.id


def names(tier):
    with app.app_context():
        return [r["name"] for r in db.session.get(m.QuoteOptionService, lines[tier]).part_rows]


page = owner.get("/quoting/generate/%d" % job_id).get_data(as_text=True)
check(page.count("✕ Remove from all options") == 3 * 2, "every part of a Service that other options have offers Remove from all options")
check('data-remove-all="/quotes/lines/%d/parts/remove-all"' % lines["Economy"] not in page, "a Service no other option has doesn't")

r = owner.post("/quotes/lines/%d/parts/remove-all" % lines["Silver"], data=dict(CSRF, part="1"), headers=AUTO)
check(r.status_code == 200 and r.get_json()["ok"], "removing a part from all options answers ok")
check(names("Silver") == ["500 gallon propane tank"] and names("Gold") == ["500 gallon propane tank"], "it comes off this option and every other with the Service")
check(names("Platinum") == ["500 gallon propane tank"], "and off another option of the same Service")
check(names("Economy") == ["Gas regulator", "Fan box"], "a different Service with the same part keeps it")
with app.app_context():
    check([i.name for i in db.session.get(m.Service, tank_id).items] == ["500 gallon propane tank", "Gas regulator"], "the Service itself is unchanged")
    gold = db.session.get(m.QuoteOptionService, lines["Gold"])
    check(abs(gold.material_unit_price - 1800) < 0.01, "each line is priced again without it (%s)" % gold.material_unit_price)
    said = [msg.content for msg in db.session.get(m.Quote, quote_id).messages]
    check(any("Removed Gas regulator" in s and "Silver, Gold, Platinum" in s for s in said), "the quote's messages say where it came off")

r = owner.post("/quotes/lines/%d/parts/remove-all" % lines["Silver"], data=dict(CSRF, part="0"), headers=AUTO)
check(r.status_code == 400 and "only part left" in r.get_json()["error"] and names("Gold") == ["500 gallon propane tank"],
      "a line's last part is never taken (the line itself is removed instead)")
r = owner.post("/quotes/lines/%d/parts/remove-all" % lines["Silver"], data=dict(CSRF, part="9"), headers=AUTO)
check(r.status_code == 400, "a part that isn't there is refused")

# the browser
with app.app_context():
    for tier in ("Silver", "Gold", "Platinum"):
        held = db.session.get(m.QuoteOptionService, lines[tier])
        held.parts.clear()
        m.reprice_service_line(held)
    db.session.commit()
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
            page.goto(base + "/quoting/generate/%d" % job_id)
            head = page.locator("#svc-line-%d" % lines["Gold"])
            head.locator("summary").click()
            button = head.locator("[data-remove-all]").nth(1)
            button.scroll_into_view_if_needed()
            y = page.evaluate("window.scrollY")
            page.once("dialog", lambda d: d.accept())
            button.click()
            page.wait_for_function("() => !document.querySelector('#svc-line-%d [data-remove-all-name=\"Gas regulator\"]')" % lines["Gold"], timeout=8000)
            page.wait_for_timeout(500)
            check(names("Silver") == names("Gold") == names("Platinum") == ["500 gallon propane tank"], "the button takes it off every option with the Service")
            check(page.locator("#svc-line-%d" % lines["Gold"]).get_attribute("open") is not None and abs(page.evaluate("window.scrollY") - y) < 40,
                  "and the page comes back where it was, with the Service still open")
            check(not errors, "no script errors" + ("" if not errors else ": " + "; ".join(errors[:3])))
            browser.close()
    finally:
        server.shutdown()
done()
