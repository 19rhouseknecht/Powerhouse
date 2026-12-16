"""1.103.0 — A commercial quote is edited beside its document, with the materials listed under it (the user, Dec 16, 2026: "commercial
quote editing should be more like a document preview that takes the scope etc etc all information and creates a document on the right.
and maybe seprately lists materials down below so that we can build a list")."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in, skip  # noqa: E402

os.environ.pop("OPENAI_API_KEY", None)
m = make_site()
app, db = m.app, m.db
owner = sign_in(m)

with app.app_context():
    me = m.User.query.filter_by(username="owner").first()
    person = m.Client(first_name="Dana", last_name="Ray", company_name="Onsemi"); db.session.add(person); db.session.flush()
    job = m.Job(client=person, title="Warehouse lighting retrofit", description="Replace 40 high bays", job_number=981, kind="commercial",
                address_line1="1 Plant Rd", city="Mountain Top", state="PA", postal_code="18707")
    db.session.add(job); db.session.flush()
    wire = m.PriceItem(name="12/2 MC cable", lookup_key="mc12", unit="ft", price=1.25, category="General", cooper_part_number="MC122")
    box = m.PriceItem(name="4in square box", lookup_key="box4", unit="ea", price=3.50, category="General", labor_hours_per_unit=0.25)
    bay = m.PriceItem(name="LED high bay 150W", lookup_key="bay150", unit="ea", price=189, category="General", labor_hours_per_unit=1)
    db.session.add_all([wire, box, bay]); db.session.flush()
    service = m.Service(name="Circuit for a high bay", category="Lighting", estimated_labor_hours=1)
    for k, (item, qty) in enumerate([(wire, 50), (box, 2)]):
        row = m.ServiceItem(name=item.name, quantity=qty, unit=item.unit, unit_price=item.price, position=k)
        row.pricing_link = m.ServiceItemPricingLink(price_item=item)
        service.items.append(row)
    db.session.add(service); db.session.flush()
    quote = m.Quote(job=job, created_by_user_id=me.id, kind="commercial", status="draft", option_count=1, travel_origin_snapshot="",
                    travel_destination_snapshot="", setup_confirmed_at=m.datetime.utcnow(), introduction="Dear Onsemi,\n\nWe propose a retrofit.",
                    scope_of_work="Retrofit the warehouse lighting.\n- Remove 40 metal halide high bays", exclusions_json=json.dumps(["Lift rental"]))
    db.session.add(quote); db.session.flush()
    option = m.QuoteOption(tier="Recommended", title="LED high bay retrofit", description="Replace 40 high bays", bullets_json='["40 LED high bays"]')
    quote.options.append(option)
    option.lines.append(m.QuoteOptionService(service_name="LED high bay 150W", example_quantity="1", multiplier=40, unit_price=289, material_unit_price=189,
                                             labor_hours_per_unit=1, labor_rate_snapshot=100, price_item=bay, position=0))
    option.lines.append(m.QuoteOptionService(service_name="Circuit for a high bay", example_quantity="1", multiplier=4, unit_price=200, service=service,
                                             labor_hours_per_unit=1, labor_rate_snapshot=100, position=1))
    option.lines.append(m.QuoteOptionService(service_name="4in square box", example_quantity="1", multiplier=2, unit_price=3.5, material_unit_price=3.5,
                                             labor_hours_per_unit=0.25, labor_rate_snapshot=100, price_item=box, position=2))
    option.lines.append(m.QuoteOptionService(service_name="Lift rental", example_quantity="Pricing pending", multiplier=1, unit_price=0, position=3))
    db.session.commit()
    ids = {"job": job.id, "quote": quote.id, "option": option.id, "bay": bay.id}

page = owner.get("/quoting/generate/%d" % ids["job"]).get_data(as_text=True)
check("proposal-doc-layout" in page and "data-quote-doc" in page, "a commercial quote's proposal sits beside its document")
doc = page.split("data-quote-doc", 1)[1].split("</aside>", 1)[0]
check("Onsemi" in doc and "Attn: Dana Ray" in doc and "1 Plant Rd" in doc, "the document is prepared for the company, attention the contact, at the job")
check("We propose a retrofit." in doc and "Remove 40 metal halide high bays" in doc and "Lift rental" in doc, "it carries the proposal, the scope of work and the exclusions")
check("LED high bay retrofit" in doc and "Pricing pending" in doc, "and the price (pending while a line has none)")
check('data-live="doc-option-%d"' % ids["option"] in doc, "the price follows the lines as they save")

with app.app_context():
    groups = m.quote_materials(db.session.get(m.Quote, ids["quote"]))
rows = {r["name"]: r for r in groups[0]["rows"]}
check(rows["12/2 MC cable"]["qty"] == 200 and rows["12/2 MC cable"]["unit"] == "ft", "a Service's parts are counted out (50 ft × 4 circuits)")
check(rows["4in square box"]["qty"] == 10 and rows["4in square box"]["cost"] == 35, "the same item on a Service and a line is listed once (8 + 2 boxes)")
check(rows["LED high bay 150W"]["cost"] == 7560 and rows["Lift rental"]["missing"] and rows["Lift rental"]["cost"] is None, "a line is its own row; one with no price says so")
check(groups[0]["total"] == 250 + 35 + 7560 and groups[0]["missing"] == 1, "the list's total is our material cost (no labor)")
check('id="materials-list"' in page and "12/2 MC cable" in page and "needs a price" in page, "the materials list is under the document")
check(page.index('id="materials-list"') > page.index("data-quote-doc"), "below it")

csv = owner.get("/quotes/%d/materials.csv" % ids["quote"])
text = csv.get_data(as_text=True)
check(csv.status_code == 200 and csv.mimetype == "text/csv" and "12/2 MC cable,MC122,200,ft,1.25,250.00" in text, "the list downloads as a spreadsheet")

r = owner.post("/quotes/%d/materials/add" % ids["quote"], data=dict(CSRF, name="Unistrut 10 ft", quantity="6", cost="$32.50", labor="0.5", source="Graybar quote"))
check(r.status_code == 302 and r.headers["Location"].endswith("#materials-list"), "adding a material comes back to the list")
with app.app_context():
    line = m.QuoteOptionService.query.filter_by(service_name="Unistrut 10 ft").one()
    check(line.manual_priced and line.multiplier == 6 and line.material_unit_price == 32.5 and line.source_note == "Graybar quote", "a typed material is priced as typed, with where from")
    check(line.option_id == ids["option"], "on the quote's option")
owner.post("/quotes/%d/materials/add" % ids["quote"], data=dict(CSRF, name="LED high bay 150W", item_id=str(ids["bay"]), quantity="2", cost="", labor=""))
with app.app_context():
    q = db.session.get(m.Quote, ids["quote"])
    added = [l for l in q.options[0].lines if l.price_item_id == ids["bay"] and l.multiplier == 2]
    check(added and added[0].material_unit_price == 189, "a picked Pricing Sheet material is priced from the sheet")
    rows = {r["name"]: r for r in m.quote_materials(q)[0]["rows"]}
    check(rows["LED high bay 150W"]["qty"] == 42, "and the list adds it to the same row")
    check(any("Unistrut" in msg.content for msg in q.messages), "a rework keeps it (the conversation says so)")
bad = owner.post("/quotes/%d/materials/add" % ids["quote"], data=dict(CSRF, name="", quantity="1"))
check(bad.status_code == 302, "a material without a name is refused")

r = owner.post("/quotes/%d/proposal" % ids["quote"], data=dict(CSRF, proposal="New letter.", scope_of_work="- One point", exclusions="Painting"),
               headers={"X-Autosave": "1"})
check(r.status_code == 200 and r.get_json()["ok"], "the proposal saves by itself (a small answer)")
with app.app_context():
    q = db.session.get(m.Quote, ids["quote"])
    check(q.introduction == "New letter." and q.exclusions == ["Painting"], "and is saved")
check(owner.post("/quotes/%d/proposal" % ids["quote"], data=dict(CSRF, proposal="Again.", exclusions="")).status_code == 302, "a plain Save proposal still comes back as before")

with app.app_context():
    res = m.Quote(job_id=ids["job"], created_by_user_id=me.id if False else None, kind="residential", status="draft", option_count=3, travel_origin_snapshot="",
                  travel_destination_snapshot="", setup_confirmed_at=m.datetime.utcnow())
with app.app_context():
    q = db.session.get(m.Quote, ids["quote"]); q.kind = "residential"; db.session.commit()
page = owner.get("/quoting/generate/%d" % ids["job"]).get_data(as_text=True)
check("data-quote-doc" not in page and 'id="materials-list"' not in page, "a residential quote is unchanged")
with app.app_context():
    q = db.session.get(m.Quote, ids["quote"]); q.kind = "commercial"; db.session.commit()

# ======== in a browser ========
try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None
if sync_playwright is None:
    skip("browser check: Playwright is not installed")
else:
    import threading
    from werkzeug.serving import make_server
    server = make_server("127.0.0.1", 0, app, threaded=True); port = server.server_port
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d" % port
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.environ.get("PW_CHROMIUM") or None)
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(base + "/login")
            page.fill('input[name="username"]', "owner"); page.fill('input[name="password"]', "a-long-password-1")
            page.click('button[type="submit"]'); page.wait_for_load_state()
            page.goto(base + "/quoting/generate/%d#proposal" % ids["job"])
            form_box = page.locator("[data-proposal-form]").bounding_box(); doc_box = page.locator("[data-quote-doc]").bounding_box()
            check(doc_box["x"] > form_box["x"] + form_box["width"] - 5, "on a laptop the document is on the right")
            page.fill("[data-proposal-scope]", "Install LED lighting.\n- Hang 40 high bays\n- Test every fixture")
            check(page.locator("[data-doc-scope] li").count() == 2 and page.locator("[data-doc-scope] p").text_content() == "Install LED lighting.",
                  "the scope is drawn in the document as it is typed")
            page.fill("[data-proposal-exclusions]", "Lift rental\nPainting")
            check(page.locator("[data-doc-excl] li").count() == 2, "and the exclusions")
            check(page.locator("[data-doc-state]").text_content() == "Not saved yet", "the document says it is not saved yet")
            page.locator("[data-proposal-text]").click()          # leaving the box saves it
            page.wait_for_function("document.querySelector('[data-doc-state]').textContent === 'Saved'", timeout=10000)
            with app.app_context():
                q = db.session.get(m.Quote, ids["quote"])
                check(q.scope_of_work.startswith("Install LED lighting.") and q.exclusions == ["Lift rental", "Painting"], "leaving the box saves the proposal")
            page.fill("[data-mat-name]", "LED high")
            page.locator("[data-mat-menu] .price-suggestion").first.wait_for(timeout=8000)
            page.locator("[data-mat-menu] .price-suggestion").first.click()
            check(page.locator("[data-mat-cost]").input_value() == "189.00" and page.locator("[data-mat-item]").input_value() == str(ids["bay"]),
                  "the material box suggests Pricing Sheet materials and a pick fills its cost")
            with page.expect_navigation():
                page.click("[data-materials-add] button.btn-primary")
            check("LED high bay 150W" in page.locator("#materials-list").text_content(), "Add it puts it on the list")
            if os.environ.get("SHOT_DIR"):
                page.goto(base + "/quoting/generate/%d" % ids["job"]); page.locator("#proposal").scroll_into_view_if_needed()
                page.screenshot(path=os.path.join(os.environ["SHOT_DIR"], "doc.png"))
                page.locator("#materials-list").screenshot(path=os.path.join(os.environ["SHOT_DIR"], "materials.png"))
            page.set_viewport_size({"width": 390, "height": 800})
            page.goto(base + "/quoting/generate/%d" % ids["job"])
            check(page.evaluate("document.documentElement.scrollWidth") <= 390, "the page fits a phone (the document under the boxes)")
            check(not errors, "no script errors: %s" % errors)
            browser.close()
    finally:
        server.shutdown()
done()
