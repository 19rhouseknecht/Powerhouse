"""1.76.0 — A Service line on a quote looks like a Service (the user, Dec 11, 2026: "when it says its listing a service, that should appear
differently, it should show total cost, and total hour rate for that service and a drop down arrow to show all the parts in that service")."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import check, done, make_site, sign_in, skip  # noqa: E402

m = make_site()
app, db = m.app, m.db
owner = sign_in(m)

with app.app_context():
    me_id = m.User.query.filter_by(username="owner").first().id
    tank = m.Service(name="500 Gallon Propane Tank Install", category="Generators", example_quantity="1 tank", estimated_labor_hours=6)
    tank.items.append(m.ServiceItem(name="500 gallon propane tank", quantity=1, unit="ea", unit_price=1800, position=0))
    tank.items.append(m.ServiceItem(name="Gas regulator", quantity=2, unit="ea", unit_price=45, position=1))
    db.session.add(tank)
    person = m.Client(first_name="Pat", last_name="Lee"); db.session.add(person); db.session.flush()
    job = m.Job(client=person, title="Propane", job_number=974, address_line1="1 Main St", city="Sunbury", state="PA", postal_code="17801")
    db.session.add(job); db.session.flush()
    q = m.Quote(job=job, created_by_user_id=me_id, kind="residential", status="draft", option_count=1, travel_origin_snapshot="", travel_destination_snapshot="")
    db.session.add(q); db.session.flush()
    o = m.QuoteOption(tier="Gold", title="Tank", bullets_json="[]"); q.options.append(o)
    line = m.QuoteOptionService(service=tank, service_name=tank.name, example_quantity=tank.example_quantity, multiplier=2,
                                unit_price=tank.example_total, material_unit_price=tank.material_total, labor_hours_per_unit=6,
                                labor_rate_snapshot=100, position=0)
    part = m.QuoteOptionService(service=None, service_name="Gas pipe 3/4 in", example_quantity="Pricing pending", multiplier=40, unit_price=0, position=1)
    o.lines.extend([line, part]); db.session.commit()
    job_id, line_id, total, labor = job.id, line.id, line.total, line.labor_total
    check(line.labor_hours == 12 and labor == 1200, "fixture: 2 tanks × 6 hr at $100")

page = owner.get("/quoting/generate/%d" % job_id).get_data(as_text=True)
check(page.count('data-svc-line="%d"' % line_id) == 1, "the Service line has its own header in the option editor")
head = page.split('data-svc-line="%d"' % line_id, 1)[1].split("</details>", 1)[0]
check('class="svc-badge">Service<' in head, "marked Service")
check("${:,.2f}".format(total) in head, "with its total")
check("12 labor hr" in head and "$1,200.00 at $100.00/hr" in head, "with its total labor hours and what they come to at the rate")
check("2 parts" in head, "with how many parts")
check("500 gallon propane tank" in head and "Gas regulator" in head, "the parts are listed under the arrow")
check('name="part_qty[]" value="2"' in head and "$180.00" in head, "a part's quantity is per service, its total for every service on the line (2 × 2 regulators)")
check(page.count("svc-badge") == 1, "a part that is not a Service gets no Service header")
check('service-line">' in page or "service-line\"" in page, "the Service line is drawn differently")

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
    page = browser.new_page(viewport={"width": 1400, "height": 1000})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(base + "/login"); page.fill("input[name=username]", "owner"); page.fill("input[name=password]", "a-long-password-1"); page.click("form button")
    page.goto(base + "/quoting/generate/%d" % job_id)
    head = page.locator('[data-svc-line="%d"]' % line_id)
    check(head.locator("summary").is_visible() and head.locator(".svc-line-total").is_visible(), "the total shows without opening anything")
    check(not head.locator(".svc-line-parts").is_visible(), "the parts start folded away")
    head.locator("summary").click()
    check(head.locator(".svc-line-parts").is_visible() and head.locator("tbody tr[data-part-row]").count() == 3, "the arrow opens the parts (and a row to add one)")
    check(not errors, "no script errors (%s)" % errors[:1])
    browser.close()
server.shutdown()
done()
