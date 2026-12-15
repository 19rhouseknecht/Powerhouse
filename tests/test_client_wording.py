"""1.88.0 (the user, Dec 12, 2026): client-facing wording on Pricing Sheet items (one line) and Services (many lines), used on a quote over
Caden's own wording when they say the same thing, and added when a Service / item is put on a quote by hand."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in  # noqa: E402

m = make_site()
app, db = m.app, m.db
owner = sign_in(m)

OURS_SPD = "Professional installation of residential whole home electronics protection system"
check(m.wording_matches("Install whole home SPD", OURS_SPD, "Whole Home SPD Type 2"), "Caden's 'whole home SPD' is the same thing as the office's line")
check(m.wording_matches("Whole-home surge protector installed at the main panel", OURS_SPD, "Whole home surge protective device (SPD)"),
      "and so is a surge protector line")
check(not m.wording_matches("Install a 24 kW whole home generator", OURS_SPD, "Whole Home SPD Type 2"), "a generator line is not (whole home alone isn't enough)")
check(not m.wording_matches("Permit and inspection", OURS_SPD, "Whole Home SPD"), "nor a permit line")

with app.app_context():
    me_id = m.User.query.filter_by(username="owner").first().id
    spd = m.PriceItem(name="Whole Home SPD Type 2", lookup_key="whole-home-spd", unit="ea", price=300, client_line=OURS_SPD)
    breaker = m.PriceItem(name="200A main breaker", lookup_key="200a-main-breaker", unit="ea", price=250)
    db.session.add_all([spd, breaker]); db.session.flush()
    panel = m.Service(name="200A panel upgrade", category="Panels", example_quantity="1", estimated_labor_hours=10,
                      client_lines_json=json.dumps(["Replace the existing electrical panel with a new 200 amp panel", "Coordinate the utility disconnect and reconnect"]))
    panel.items.append(m.ServiceItem(name="200A main breaker", quantity=1, unit="ea", unit_price=250, position=0))
    fan = m.Service(name="Ceiling fan install", category="Fans", example_quantity="1 fan", estimated_labor_hours=1.5,
                    client_lines_json=json.dumps(["Install a customer-supplied ceiling fan on a fan-rated box"]))
    db.session.add_all([panel, fan])
    person = m.Client(first_name="Pat", last_name="Lee"); db.session.add(person); db.session.flush()
    job = m.Job(client=person, title="Panel", job_number=982, address_line1="1 Main St", city="Sunbury", state="PA", postal_code="17801")
    db.session.add(job); db.session.flush()
    q = m.Quote(job=job, created_by_user_id=me_id, kind="residential", status="draft", option_count=2, travel_origin_snapshot="", travel_destination_snapshot="")
    db.session.add(q); db.session.flush()
    o = m.QuoteOption(tier="Gold", title="Gold", position=1, bullets_json=json.dumps(
        ["Upgrade the main panel to 200 amps", "Install whole home SPD", "Whole-home surge protector installed at the main panel", "Permit and inspection"]))
    q.options.append(o)
    o2 = m.QuoteOption(tier="Silver", title="Silver", position=0, bullets_json=json.dumps(["Upgrade the main panel to 200 amps"]))
    q.options.append(o2)
    for opt in (o, o2):
        opt.lines.append(m.QuoteOptionService(service=panel, service_name=panel.name, example_quantity="1", multiplier=1, unit_price=panel.example_total,
                                              material_unit_price=panel.material_total, labor_hours_per_unit=panel.labor_hours, labor_rate_snapshot=100, position=0))
    o.lines.append(m.QuoteOptionService(price_item=spd, service_name=spd.name, example_quantity="1", multiplier=1, unit_price=300, material_unit_price=300, labor_rate_snapshot=100, position=1))
    db.session.flush()
    added = m.apply_client_wording(q)
    bullets = o.bullets
    check(added == 5, "three lines for Gold and two for Silver went in (%s)" % added)
    check(bullets[0] == "Replace the existing electrical panel with a new 200 amp panel", "the Service's line takes the place of Caden's panel line: %s" % bullets)
    check(OURS_SPD in bullets and bullets.count(OURS_SPD) == 1 and not any("surge protector" in b or b == "Install whole home SPD" for b in bullets),
          "the SPD's line replaces both of Caden's SPD lines: %s" % bullets)
    check("Permit and inspection" in bullets and "Coordinate the utility disconnect and reconnect" in bullets, "Caden's other lines stay; a line with no match of Caden's is added")
    o_id, o2_id, q_id, job_id, fan_id = o.id, o2.id, q.id, job.id, fan.id
    # once done, a line the office deletes stays deleted
    o.bullets_json = json.dumps([b for b in o.bullets if b != OURS_SPD]); db.session.flush()
    check(m.apply_client_wording(q) == 0 and OURS_SPD not in o.bullets, "each Service / item goes in once: a line the office took out stays out")
    db.session.commit()

r = owner.post("/quotes/options/%d/add-service" % o2_id, data=dict(CSRF, service_id="s%d" % fan_id, quantity="1"))
with app.app_context():
    check("Install a customer-supplied ceiling fan on a fan-rated box" in db.session.get(m.QuoteOption, o2_id).bullets,
          "a Service added by hand brings its client-facing lines (%s)" % r.status_code)

# the forms
with app.app_context():
    sid = m.Service.query.filter_by(name="200A panel upgrade").first().id
    iid = m.PriceItem.query.filter_by(name="200A main breaker").first().id
page = owner.get("/quoting/services/%d/edit" % sid).get_data(as_text=True)
check("Client-facing wording" in page and "Coordinate the utility disconnect and reconnect" in page, "the Service form has a Client-facing wording section with its lines")
r = owner.post("/quoting/pricing/%d/profile" % iid, data=dict(CSRF, client_line_sent="1", client_line="  New  200 amp main breaker "))
with app.app_context():
    check(db.session.get(m.PriceItem, iid).client_line == "New 200 amp main breaker", "a Pricing Sheet item's wording is saved from its profile")
page = owner.get("/quoting/pricing/%d/profile" % iid).get_data(as_text=True)
check('name="client_line"' in page and "New 200 amp main breaker" in page, "and shown there")

# ---- 1.99.0 (the user, Dec 15, 2026: "when i add a material in a quote that has client facing words it is not adding them in the client
# line item view? why. services also need to do the same thing") ----
with app.app_context():
    plug = m.PriceItem(name="GFCI receptacle 20A", lookup_key="gfci-20a", unit="ea", price=30, client_line="Install a new ground-fault protected outlet")
    std = m.Service(name="Heat pump circuit", category="HVAC", example_quantity="1", estimated_labor_hours=3, option_name="Standard", option_sort=10,
                    client_lines_json=json.dumps(["Run a dedicated circuit for the heat pump"]))
    db.session.add_all([plug, std]); db.session.flush()
    std.option_group_id = std.id
    prem = m.Service(name="Heat pump circuit", category="HVAC", example_quantity="1", estimated_labor_hours=4, option_name="Premium", option_sort=20,
                     option_group_id=std.id, client_lines_json=json.dumps(["Run a dedicated circuit with a weatherproof disconnect"]))
    db.session.add(prem)
    p2 = m.Quote(job_id=job_id, created_by_user_id=me_id, kind="residential", status="draft", option_count=1, travel_origin_snapshot="",
                 travel_destination_snapshot="", setup_confirmed_at=m.datetime.utcnow())
    db.session.add(p2); db.session.flush()
    o3 = m.QuoteOption(tier="Gold", title="Gold", position=0, bullets_json=json.dumps(["Permit and inspection"])); p2.options.append(o3)
    o3.lines.append(m.QuoteOptionService(service=std, service_name=std.name, example_quantity="1", multiplier=1, unit_price=std.example_total,
                                         material_unit_price=std.material_total, labor_hours_per_unit=std.labor_hours, labor_rate_snapshot=100, position=0))
    db.session.commit()
    o3_id, plug_id, prem_id, std_line = o3.id, plug.id, prem.id, o3.lines[0].id
r = owner.post("/quote-options/%d/edit" % o3_id, data=dict(CSRF, title="Gold", description="", bullets="Permit and inspection", new_line_name="GFCI receptacle 20A",
                                                         new_line_item=str(plug_id), new_line_quantity="1", new_line_material="0", new_line_labor_hours="0"),
                headers={"X-Autosave": "1"})
with app.app_context():
    check(r.status_code == 200 and "Install a new ground-fault protected outlet" in db.session.get(m.QuoteOption, o3_id).bullets,
          "a Pricing Sheet item added on the option brings its client-facing words at once: %s" % db.session.get(m.QuoteOption, o3_id).bullets)
owner.post("/quotes/lines/%d/option" % std_line, data=dict(CSRF, service_id=str(prem_id)))
with app.app_context():
    bullets = db.session.get(m.QuoteOption, o3_id).bullets
    check("Run a dedicated circuit with a weatherproof disconnect" in bullets, "swapping a Service line to another option brings that option's words: %s" % bullets)


try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None
if sync_playwright is None:
    from harness import skip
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
            page.goto(base + "/quoting/services/%d/edit" % fan_id)
            page.click("[data-client-add]")
            page.keyboard.type("Balance the fan and test every speed")
            page.keyboard.press("Enter")
            page.keyboard.type("Haul away the old fixture")
            page.locator("[data-client-lines] [data-info-remove]").first.click()
            page.click(".form-actions button[type=submit]"); page.wait_for_load_state()
            with app.app_context():
                saved = db.session.get(m.Service, fan_id).client_lines
            check(saved == ["Balance the fan and test every speed", "Haul away the old fixture"], "the Service form adds and removes client-facing lines: %s" % saved)
            check(not errors, "no script errors" + ("" if not errors else ": " + "; ".join(errors[:3])))
            browser.close()
    finally:
        server.shutdown()
done()
