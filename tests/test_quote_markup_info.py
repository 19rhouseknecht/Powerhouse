"""1.61.0 — A mark-up % on each quote line (the user, Dec 7, 2026: "a mark up percentage which would only apply to the part cost
* quantity. it would not mark up the labor time"), and information lines on Services ("things that dont really have any cost but
are more so information which also then helps the quoter list more information out"): no cost, listed on every quote that uses
the Service and for the client. Browser half: the Service form adds and removes information lines; the option editor takes a
mark-up."""
import json
import os
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in, skip  # noqa: E402

m = make_site()
app, db = m.app, m.db
owner = sign_in(m)
with app.app_context():
    m.set_company_setting("labor_rate", 100)
    lug = m.PriceItem(name="Bronze bonding lug", lookup_key="lug", unit="ea", price=10, labor_hours_per_unit=0.5)
    db.session.add(lug); db.session.flush()
    service = m.Service(name="Pool bonding", example_quantity="1 pool", estimated_labor_hours=2)
    db.session.add(service); db.session.flush()
    row = m.ServiceItem(service_id=service.id, name=lug.name, quantity=4, unit="ea", unit_price=10, position=0)
    row.pricing_link = m.ServiceItemPricingLink(price_item=lug); db.session.add(row)
    person = m.Client(first_name="Pat", last_name="Lee"); db.session.add(person); db.session.flush()
    job = m.Job(client=person, title="Pool", job_number=977, address_line1="1 Main St", city="Sunbury", state="PA", postal_code="17801")
    db.session.add(job); db.session.flush()
    quote = m.Quote(job=job, status="draft", option_count=1, created_by_user_id=m.User.query.filter_by(username="owner").first().id,
                    travel_origin_snapshot=m.get_dispatch_address(), travel_destination_snapshot=job.job_address)
    db.session.add(quote); db.session.flush()
    option = m.QuoteOption(tier=m.quote_tiers(1)[0], title="Scope", bullets_json=json.dumps(["Bond the pool"])); quote.options.append(option)
    option.lines.append(m.QuoteOptionService(price_item=lug, service_name=lug.name, example_quantity="1 ea", multiplier=3, unit_price=10 + 0.5 * 100,
                                             material_unit_price=10, labor_hours_per_unit=0.5, labor_rate_snapshot=100, position=0))
    option.lines.append(m.QuoteOptionService(service=service, service_name=service.name, example_quantity="1 pool", multiplier=1,
                                             unit_price=service.example_total, material_unit_price=service.material_total,
                                             labor_hours_per_unit=2, labor_rate_snapshot=100, position=1))
    db.session.commit()
    ids = {"service": service.id, "job": job.id, "quote": quote.id, "option": option.id, "lug_line": [l for l in option.lines if not l.service_id][0].id, "svc_line": [l for l in option.lines if l.service_id][0].id}
    before = option.total

# ---------------------------------------------------------------- mark-up: parts × quantity only
page = owner.get("/quoting/generate/%d" % ids["job"]).get_data(as_text=True)
check(page.count('name="line_markup[]"') == 2 and 'name="new_line_markup"' in page, "every line in the option editor has a mark-up %, and so does a new line")


def save(markups, **extra):
    with app.app_context():
        option = db.session.get(m.QuoteOption, ids["option"])
        lines = sorted(option.lines, key=lambda l: l.position)   # 1.77.0: Service lines are listed first; the markups here follow position
        form = {"line_id[]": [str(l.id) for l in lines], "line_name[]": [l.service_name for l in lines],
                "line_quantity[]": ["%g" % l.multiplier for l in lines],
                "line_material[]": ["%g" % (l.material_unit_price or 0) for l in lines], "line_labor_hours[]": ["%g" % l.labor_hours_per_unit for l in lines],
                "line_source[]": ["" for l in lines], "line_markup[]": markups}
    return owner.post("/quote-options/%d/edit" % ids["option"], data=dict(CSRF, title="Scope", description="", bullets="Bond the pool", **form, **extra))


r = save(["20", ""])
with app.app_context():
    option = db.session.get(m.QuoteOption, ids["option"])
    line = db.session.get(m.QuoteOptionService, ids["lug_line"])
    check(r.status_code == 302 and line.markup_pct == 20, "a mark-up typed on a line is saved")
    check(abs(line.part_cost - 30) < 1e-9 and abs(line.markup_amount - 6) < 1e-9 and abs(line.material_total - 36) < 1e-9,
          "it marks up the part cost × quantity: 3 × $10 + 20% = $36")
    check(abs(line.labor_total - 150) < 1e-9 and abs(line.total - 186) < 1e-9, "labor is never marked up: 1.5 hr × $100 stays $150")
    check(abs(option.total - (before + 6)) < 1e-9 and abs(option.material_total - (before - 150 - 200 + 6)) < 1e-6,
          "the option's total and materials grow by the mark-up alone")
page = owner.get("/quoting/generate/%d" % ids["job"]).get_data(as_text=True)
check("20% mark-up $6.00" in page and "parts $30.00" in page and "3 × $62.00" in page, "the draft says the part cost, the mark-up and the line's unit price with it")
r = save(["-5", ""])
with app.app_context():
    check(db.session.get(m.QuoteOptionService, ids["lug_line"]).markup_pct == 20, "a negative mark-up is refused and nothing changes")
r = save(["abc", ""])
with app.app_context():
    check(db.session.get(m.QuoteOptionService, ids["lug_line"]).markup_pct == 20, "so is one that isn't a number")
save(["", ""], new_line_name="Pool timer", new_line_quantity="1", new_line_material="0", new_line_labor_hours="0", new_line_markup="15")
with app.app_context():
    check(db.session.get(m.QuoteOptionService, ids["lug_line"]).markup_pct == 0, "an emptied mark-up is none")
    added = m.QuoteOptionService.query.filter_by(service_name="Pool timer").one()
    check(added.markup_pct == 15, "a new line keeps the mark-up typed with it")
    save(["25", "10"])
    svc_line = db.session.get(m.QuoteOptionService, ids["svc_line"])
    db.session.refresh(svc_line)
    check(abs(svc_line.markup_amount - 4) < 1e-9 and abs(svc_line.labor_total - 200) < 1e-9, "a Service line marks up its parts ($40 + 10%), not its labor")
    manual = m.QuoteOptionService(service_name="Old line", multiplier=2, unit_price=50, material_unit_price=None, markup_pct=10, manual_priced=True)
    check(abs(manual.total - 110) < 1e-9, "an older line with one price is marked up on that price")

# ---------------------------------------------------------------- information lines on a Service
with app.app_context():
    svc = db.session.get(m.Service, ids["service"])
    form = {"name": svc.name, "category": "Pools", "description": "", "example_quantity": "1 pool", "estimated_labor_hours": "2",
            "item_name[]": ["Bronze bonding lug"], "item_quantity[]": ["4"], "item_unit[]": ["ea"], "item_price[]": ["10"], "item_notes[]": [""],
            "item_cooper_part_number[]": [""], "item_price_id[]": [str(svc.items[0].catalog_item.id)], "steps_sent": "1", "info_sent": "1",
            "info_line[]": ["Permit and inspection included", "  ", "Bond the pool", "Pool must be drained first"]}
r = owner.post("/quoting/services/%d/edit" % ids["service"], data=dict(CSRF, **form))
with app.app_context():
    svc = db.session.get(m.Service, ids["service"])
    check(r.status_code == 302 and svc.info_lines == ["Permit and inspection included", "Bond the pool", "Pool must be drained first"],
          "a Service keeps its information lines (blank ones dropped)")
    check(abs(svc.example_total - (40 + 200)) < 1e-9, "they cost nothing")
    option = db.session.get(m.QuoteOption, ids["option"])
    total = option.total
    check(option.info_lines == ["Permit and inspection included", "Pool must be drained first"], "a quote that uses the Service lists them, never one its bullets already say")
detail = owner.get("/quoting/services/%d" % ids["service"]).get_data(as_text=True)
check("Information lines" in detail and "Pool must be drained first" in detail, "the Service's page shows them")
edit = owner.get("/quoting/services/%d/edit" % ids["service"]).get_data(as_text=True)
check(edit.count('name="info_line[]"') == 3, "the Service form shows them to change")
page = owner.get("/quoting/generate/%d" % ids["job"]).get_data(as_text=True)
check(page.count("ℹ Permit and inspection included") == 2 and "Information from Pool bonding" in page, "the draft lists them under the option with where they came from")
r = owner.post("/quoting/services/%d/edit" % ids["service"], data=dict(CSRF, **{k: v for k, v in form.items() if not k.startswith("info")}))
with app.app_context():
    check(len(db.session.get(m.Service, ids["service"]).info_lines) == 3, "a form that doesn't send them leaves them as they were")
    quote = db.session.get(m.Quote, ids["quote"]); quote.status = "confirmed"; db.session.commit()
    check(abs(db.session.get(m.QuoteOption, ids["option"]).total - total) < 1e-9, "the price doesn't move")
pres = owner.get("/quotes/%d?view=with-pricing" % ids["quote"]).get_data(as_text=True)
check('<li class="info-line">Pool must be drained first</li>' in pres and pres.count("Bond the pool") == 1, "the client's proposal lists them under the option, once")
r = owner.post("/quoting/services/%d/duplicate" % ids["service"], data=CSRF)
with app.app_context():
    copy = m.Service.query.filter(m.Service.id != ids["service"]).first()
    check(copy is not None and copy.info_lines == db.session.get(m.Service, ids["service"]).info_lines, "a duplicated Service keeps its information lines")

# ---------------------------------------------------------------- the browser
try:
    from playwright.sync_api import sync_playwright
except ImportError:
    skip("Playwright is not installed: the pages were not driven")
    done()
app.config["TESTING"] = False
with app.app_context():
    quote = db.session.get(m.Quote, ids["quote"]); quote.status = "draft"; db.session.commit()
import logging  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402
logging.getLogger("werkzeug").setLevel(logging.ERROR)
site = make_server("127.0.0.1", 0, app, threaded=True)
threading.Thread(target=site.serve_forever, daemon=True).start()
base = "http://127.0.0.1:%d" % site.server_port
with sync_playwright() as pw:
    exe = os.environ.get("PW_CHROMIUM") or None
    try:
        browser = pw.chromium.launch(executable_path=exe) if exe else pw.chromium.launch()
    except Exception as exc:  # noqa: BLE001
        skip("no browser (%s)" % str(exc).splitlines()[0][:100]); done()
    page = browser.new_page(viewport={"width": 1280, "height": 900})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(base + "/login"); page.fill("input[name=username]", "owner"); page.fill("input[name=password]", "a-long-password-1"); page.click("form button")
    page.goto(base + "/quoting/services/%d/edit" % ids["service"])
    page.click("[data-info-add]")
    page.locator('input[name="info_line[]"]').last.fill("Includes a bonding test")
    page.locator(".info-line-row", has_text="").filter(has=page.locator('input[value="Bond the pool"]')).locator("[data-info-remove]").click()
    check(page.locator('input[name="info_line[]"]').count() == 3, "Add an information line adds a row; ✕ takes one away")
    page.click("form.service-form button[type=submit]")
    page.wait_for_load_state("domcontentloaded")
    with app.app_context():
        check(db.session.get(m.Service, ids["service"]).info_lines == ["Permit and inspection included", "Pool must be drained first", "Includes a bonding test"],
              "the Service saves them as the form shows them")
    page.goto(base + "/quoting/generate/%d" % ids["job"])
    box = page.locator('[data-line-markup="%d"]' % ids["lug_line"])
    box.fill("50")
    box.press("Tab")                                                  # 1.79.0: saved by itself
    page.wait_for_function("() => [...document.querySelectorAll('[data-autosave-said]')].some(e => e.textContent.includes('Saved'))", timeout=8000)
    page.wait_for_function("() => document.body.textContent.includes('50% mark-up $15.00')", timeout=8000)
    with app.app_context():
        line = db.session.get(m.QuoteOptionService, ids["lug_line"])
        check(line.markup_pct == 50 and abs(line.markup_amount - 15) < 1e-9, "a mark-up typed on the draft saves by itself")
    check("50% mark-up $15.00" in page.content(), "and the draft shows it")
    if os.environ.get("SHOT"):
        page.screenshot(path=os.environ["SHOT"], full_page=True)
    check(not errors, "no script errors%s" % ("" if not errors else ": " + "; ".join(errors[:3])))
    browser.close()
site.shutdown()
done()
