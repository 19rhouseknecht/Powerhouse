"""The client presentation reads the same in both looks: black text on a light page (Modern's generated colors leave it
alone), each price says "Total investment:", no pictures of materials appear (1.55.0) and every option lists the lifetime
craftsmanship warranty. Browser half: the text really is dark in Modern and in Dark."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import check, done, make_site, sign_in, skip  # noqa: E402

m = make_site()
app, db = m.app, m.db
css = open(os.path.join(app.static_folder, "css", "modern-colors.css")).read()
check("client-presentation" not in css and ".proposal-option" not in css and ".proposal-header" not in css,
      "Modern's generated colors never flip the client presentation")
folder = os.path.join(app.static_folder, "uploads", "services")
os.makedirs(folder, exist_ok=True)
with open(os.path.join(folder, "dddddddddddddddd-drawing.png"), "wb") as handle:
    handle.write(b"\x89PNG\r\n\x1a\n")
with app.app_context():
    item = m.PriceItem(name="Halo 6in LED wafer light", lookup_key="halo", unit="ea", price=24, image_path="img/logo-wordmark.png")
    part = m.PriceItem(name="200A meter base", lookup_key="meter", unit="ea", price=120, image_path="img/badge-icon.png")
    db.session.add_all([item, part]); db.session.flush()
    service = m.Service(name="Panel upgrade", example_quantity="1 panel", estimated_labor_hours=8, drawing_filename="dddddddddddddddd-drawing.png")
    db.session.add(service); db.session.flush()
    row = m.ServiceItem(service_id=service.id, name=part.name, quantity=1, unit="ea", unit_price=120)
    row.pricing_link = m.ServiceItemPricingLink(price_item=part); db.session.add(row)
    person = m.Client(first_name="Kim", last_name="Doe"); db.session.add(person); db.session.flush()
    job = m.Job(client=person, title="Panel", job_number=996, address_line1="9 Oak Ln", city="Lititz", state="PA", postal_code="17543")
    db.session.add(job); db.session.flush()
    q = m.Quote(job=job, status="confirmed", title="Panel options", option_count=3, introduction="A few ways to do it.",
                observations_json='{"found": ["The panel is full"], "plan": ["We will put in a bigger panel"]}'); db.session.add(q); db.session.flush()
    for t, tier in enumerate(m.quote_tiers(3)):
        option = m.QuoteOption(tier=tier, title="Option %d" % t, description="", bullets_json='["New panel"]', position=t); q.options.append(option)
        option.lines.append(m.QuoteOptionService(service=service, service_name=service.name, example_quantity="1 panel", multiplier=1, unit_price=1000,
                                                 material_unit_price=200, labor_hours_per_unit=8, labor_rate_snapshot=100, position=0))
        option.lines.append(m.QuoteOptionService(price_item=item, service_name=item.name, example_quantity="1 ea", multiplier=1 + t, unit_price=24,
                                                 material_unit_price=24, labor_hours_per_unit=0, labor_rate_snapshot=100, position=1))
    db.session.commit(); quote_id = q.id
owner = sign_in(m)
page = owner.get("/quotes/%d?view=with-pricing" % quote_id).get_data(as_text=True)
check(page.count("Total investment:") == 3, "every option's price says Total investment:")
options = page.split('class="proposal-options"')[1].split('class="proposal-footer"')[0]
check("logo-wordmark.png" not in options and "dddddddddddddddd-drawing" not in options and "badge-icon.png" not in options and "<img" not in options,
      "no pictures of materials at all (1.55.0): not a Pricing Sheet item's, not a Service's drawing or its parts")
check(options.count("Lifetime craftsmanship warranty") == 3 and options.count('class="warranty-line"') == 3,
      "every option lists Lifetime craftsmanship warranty, once")
plain = owner.get("/quotes/%d?view=without-pricing" % quote_id).get_data(as_text=True)
check("Total investment:" not in plain, "without pricing, no price at all")

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    skip("Playwright is not installed (browser half)"); done()
import threading  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402

server = make_server("127.0.0.1", 0, app, threaded=True)
threading.Thread(target=server.serve_forever, daemon=True).start()
base = "http://127.0.0.1:%d" % server.server_port
DARKNESS = """el => { const c = getComputedStyle(el).color.match(/\\d+/g).map(Number); return (c[0] + c[1] + c[2]) / 3; }"""
with sync_playwright() as pw:
    try:
        browser = pw.chromium.launch(executable_path=os.environ.get("PW_CHROMIUM") or None)
    except Exception as exc:  # noqa: BLE001
        skip("no browser (%s)" % str(exc).splitlines()[0][:100]); done()
    page = browser.new_page(viewport={"width": 1200, "height": 900})
    page.goto(base + "/login"); page.fill("input[name=username]", "owner"); page.fill("input[name=password]", "a-long-password-1"); page.click("form button")
    for look in ("", "dark"):
        with app.app_context():
            user = m.User.query.filter_by(username="owner").first(); user.theme = look; db.session.commit()
        page.goto(base + "/quotes/%d?view=with-pricing" % quote_id)
        name = look or "modern"
        check(page.evaluate("document.documentElement.dataset.theme || ''") in (name, "" if name == "modern" else name, name), "the page is in the %s look" % name)
        levels = [page.locator(sel).first.evaluate(DARKNESS) for sel in (".proposal-intro h1", ".proposal-option li", ".proposal-price", ".proposal-intro p", ".proposal-observations li")]
        check(max(levels) < 70, "%s look: the title, bullets, price and intro are black-ish text (%s)" % (name, [round(v) for v in levels]))
        if os.environ.get("PRES_SHOT"):
            page.screenshot(path=os.environ["PRES_SHOT"].replace(".png", "-%s.png" % name), full_page=True)
    browser.close()
done()
