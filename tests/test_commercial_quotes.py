"""1.58.0: commercial quotes the way the office bids them: upload the bid documents, Caden says what to look out for and the line
items, Cooper prices what it can, every price keeps where it came from; the commercial rate sheet prices the labor and travel;
the generator maintenance plans are Services; the golden rule: a service upgrade's top option has a whole-home transfer switch.
No real AI is called (ask_quote_model is replaced). Browser half: the rate switch and the bid panel."""
import io
import json
import os
import sys
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in, skip  # noqa: E402

m = make_site()
app, db = m.app, m.db
owner = sign_in(m)

# the generator maintenance plans are Services, once (a brand-new empty install gets them once it has a Services library)
with app.app_context():
    check(m.Service.query.count() == 0, "an empty install is left empty")
    db.session.add(m.Service(name="Panel swap")); db.session.commit()
    m.maintenance_plans_once()
    plans = {s.name: s for s in m.Service.query.filter_by(category="Generator maintenance").all()}
    check(sorted(round(s.example_total, 2) for s in plans.values()) == [971.16, 1610.09, 2409.89, 3397.09],
          "the four maintenance plans are Services at their yearly prices")
    bronze = plans.get("Generator maintenance plan — Bronze")
    check(bronze is not None and "One scheduled maintenance visit a year" in bronze.description and "infrared scans" in bronze.description
          and bronze.example_quantity == "1 year", "each plan says what it includes and what every visit does")
    m.db.session.delete(bronze); m.db.session.commit()
    m.maintenance_plans_once()
    check(m.Service.query.filter_by(name="Generator maintenance plan — Bronze").first() is None, "a plan removed by the office is never added again")

# the rate sheet in Settings
page = owner.get("/settings").get_data(as_text=True)
check('id="commercial-rates"' in page and 'value="125.00"' in page and 'value="187.50"' in page and 'value="250.00"' in page,
      "Settings has the commercial rate sheet ($125 standard, $187.50, $250)")
crew = sign_in(m, "crew", admin=False)
check(crew.post("/settings/commercial-rates", data=dict(CSRF, rate_standard="1")).status_code == 403, "only admins change the rate sheet")

with app.app_context():
    person = m.Client(first_name="Pat", last_name="Lee", email="pat@example.test"); db.session.add(person); db.session.flush()
    job = m.Job(client=person, title="Penthouse generator, Package E", job_number=960, description="Electrical package for the penthouse generator",
                address_line1="1 Main St", city="Mountain Top", state="PA", drive_minutes_override=50, drive_distance_miles=30)
    db.session.add(job); db.session.flush()
    owner_id = m.User.query.filter_by(username="owner").first().id
    quote = m.Quote(job=job, status="draft", kind="commercial", option_count=1, title="", created_by_user_id=owner_id, travel_origin_snapshot="x", travel_destination_snapshot="1 Main St Mountain Top, PA")
    db.session.add(quote); db.session.flush()
    option = m.QuoteOption(tier=m.quote_tiers(1)[0], title="Scope", description="", bullets_json="[]", position=0); quote.options.append(option)
    breaker = m.PriceItem(name="150A 3-pole breaker", lookup_key="150a-3-pole-breaker-test", unit="ea", price=400, labor_hours_per_unit=1.5,
                          cooper_part_number="QOB3150", product_url="https://www.cooperelectric.com/p/QOB3150")
    db.session.add(breaker); db.session.flush()
    option.lines.append(m.QuoteOptionService(price_item=breaker, service_name=breaker.name, example_quantity="1 ea", multiplier=2, unit_price=0,
                                             material_unit_price=400, labor_hours_per_unit=1.5, labor_rate_snapshot=m.get_labor_rate(), position=0))
    db.session.commit()
    line = option.lines[0]
    check(line.labor_rate_snapshot == 125.0 and line.unit_price == 400 + 1.5 * 125, "a commercial line's labor is at the rate sheet's $125, however it was added")
    check(line.source_note == "Cooper QOB3150" and line.source_url.endswith("QOB3150") and line.source_price == 400 and line.source_at,
          "and it keeps where its price came from: Cooper's part, page, price and day")
    quote_id, job_id, option_id, breaker_id = quote.id, job.id, option.id, breaker.id

    # a residential quote keeps the company rate
    other = m.Job(client=person, title="Kitchen lights", job_number=961); db.session.add(other); db.session.flush()
    rq = m.Quote(job=other, status="draft", kind="residential", option_count=1); db.session.add(rq); db.session.flush()
    ro = m.QuoteOption(tier="Recommended", title="x", bullets_json="[]"); rq.options.append(ro)
    ro.lines.append(m.QuoteOptionService(price_item=breaker, service_name="x", multiplier=1, unit_price=0, material_unit_price=400,
                                         labor_hours_per_unit=1, labor_rate_snapshot=m.get_labor_rate()))
    db.session.commit()
    check(ro.lines[0].labor_rate_snapshot == m.get_labor_rate() != 125.0, "a residential quote keeps the company labor rate")

# the rate on a commercial quote, and travel by distance
owner.post(f"/quotes/{quote_id}/rate", data=dict(CSRF, rate_key="saturday"))
with app.app_context():
    q = db.session.get(m.Quote, quote_id)
    check(q.rate_key == "saturday" and q.options[0].lines[0].labor_rate_snapshot == 187.5, "Saturday: every line's labor goes to $187.50")
    check(q.travel_cost_snapshot == 50.0 and q.options[0].labor_hours == 3.0, "30 miles: the flat $50 travel fee (no drive time added as labor hours)")
    check(m.commercial_travel_fee(10) == 0 and m.commercial_travel_fee(70) == 175 and m.commercial_travel_fee(90) is None, "the travel bands from the rate sheet")
owner.post("/settings/commercial-rates", data=dict(CSRF, rate_standard="130", rate_saturday="195", rate_emergency="195", rate_sunday="260",
                                                   miles_0="25", fee_0="0", miles_1="45", fee_1="60", miles_2="65", fee_2="110", miles_3="85", fee_3="180"))
with app.app_context():
    check(m.commercial_rates()["rates"]["standard"] == 130 and m.commercial_travel_fee(30) == 60, "the rate sheet saves")
owner.post(f"/quotes/{quote_id}/rate", data=dict(CSRF, rate_key="standard"))
with app.app_context():
    check(db.session.get(m.Quote, quote_id).options[0].lines[0].labor_rate_snapshot == 130, "and the quote follows it")

page = owner.get(f"/quoting/generate/{job_id}").get_data(as_text=True)
check('id="commercial"' in page and "Bid documents" in page and "Saturday: $195.00/hr per tech" in page and "30 miles · $60.00 flat per dispatch" in page,
      "the commercial quote page has the bid panel, the rate choice and the travel fee")
check('Cooper QOB3150 ↗' in page and "cooperelectric.com/p/QOB3150" in page, "each line shows where its price came from, with the link")

# bid documents
docx = io.BytesIO()
with zipfile.ZipFile(docx, "w") as z:
    z.writestr("word/document.xml", '<w:document><w:body><w:p><w:r><w:t>Section 10: provide a manual transfer switch for the exhaust fan &amp; louvers.</w:t></w:r></w:p></w:body></w:document>')
docx.seek(0)
r = owner.post(f"/quotes/{quote_id}/documents", content_type="multipart/form-data", data=dict(CSRF, documents=[
    (io.BytesIO(b"RFQ Package E. Two 150A feeders to the existing disconnects. Battery charger and block heater circuits."), "rfq.txt"),
    (docx, "scope.docx"), (io.BytesIO(b"MZ"), "virus.exe")]))
with app.app_context():
    docs = db.session.get(m.Quote, quote_id).bid_documents
    check([d.original_name for d in docs] == ["rfq.txt", "scope.docx"], "PDF, Word and text documents upload; anything else is refused")
    check("manual transfer switch for the exhaust fan & louvers" in docs[1].extracted_text, "a Word document's text is read")
    check(not docs[0].stored_name.startswith("static") and os.path.exists(os.path.join(m.bid_doc_dir(), docs[0].stored_name)), "kept outside the public files")
    doc_id = docs[0].id
check(owner.get(f"/quotes/{quote_id}/documents/{doc_id}").get_data() .startswith(b"RFQ Package E"), "the office can open a document")
check(app.test_client().get(f"/quotes/{quote_id}/documents/{doc_id}").status_code in (302, 401), "nobody signed out can")

seen = {}


class Reply:
    def __init__(self, data):
        self.output_text = json.dumps(data)


REVIEW = {"summary": "Package E, the electrical package for a penthouse generator.",
          "watch_out": [{"kind": "missing", "title": "Manual transfer switch for the exhaust fan", "detail": "Section 10 asks for it; the draft does not price it.", "where": "scope.docx §10"},
                        {"kind": "exclude", "title": "Arc-flash study", "detail": "State it as excluded.", "where": ""}],
          "lines": [{"name": "150A 3-pole breaker", "quantity": 2, "unit": "ea", "note": "one per feeder"},
                    {"name": "4/0 copper THHN", "quantity": 400, "unit": "ft", "note": "estimated"},
                    {"name": "Battery-backed emergency light", "quantity": 1, "unit": "ea", "note": ""}],
          "title": "Generator connection, Package E", "description": "Connect the generator to the two existing disconnects.",
          "bullets": ["150 A feeders to existing disconnects", "Generator start controls to the ATSs"]}
real_ask, real_openai = m.ask_quote_model, m.OpenAI
m.OpenAI = lambda **kw: object()
os.environ.setdefault("OPENAI_API_KEY", "test-key")
m.ask_quote_model = lambda client, **args: seen.update(args) or Reply(REVIEW)
r = owner.post(f"/quotes/{quote_id}/bid-review", data=CSRF)
check("Two 150A feeders" in seen["input"] and "manual transfer switch" in seen["input"] and "THIS IS A COMMERCIAL QUOTE" in seen["instructions"]
      and "2 x 150A 3-pole breaker" in seen["instructions"], "Caden reads every document, knows what the quote already has, and writes commercially")
with app.app_context():
    review = db.session.get(m.Quote, quote_id).bid_review
    check(review and len(review["watch_out"]) == 2 and review["documents"] == ["rfq.txt", "scope.docx"], "what he found is kept on the quote")
page = owner.get(f"/quoting/generate/{job_id}").get_data(as_text=True)
check("What to look out for" in page and "Missing from the scope" in page and "Manual transfer switch for the exhaust fan" in page and "scope.docx §10" in page
      and "Exclude it" in page and "4/0 copper THHN" in page, "the page lists what to look out for and the line items")

# add the ticked lines (not the breaker already there, not the light); Cooper prices what it can
with app.app_context():
    db.session.add(m.PriceItem(name="4/0 copper THHN", lookup_key="4-0-copper-thhn-test", unit="ft", price=6.5, labor_hours_per_unit=0.01,
                               cooper_part_number="THHN40", product_url="https://www.cooperelectric.com/p/THHN40"))
    db.session.commit()
r = owner.post(f"/quotes/{quote_id}/bid-review/use", data=dict(CSRF, line=["0", "1"], use_scope="1"))
with app.app_context():
    q = db.session.get(m.Quote, quote_id)
    names = [l.service_name for l in q.options[0].lines]
    wire = [l for l in q.options[0].lines if l.service_name == "4/0 copper THHN"]
    check(names.count("150A 3-pole breaker") == 1 and "Battery-backed emergency light" not in names, "only the ticked lines are added, never twice")
    check(wire and wire[0].price_item_id and wire[0].multiplier == 400 and wire[0].source_note == "Cooper THHN40" and wire[0].labor_rate_snapshot == 130,
          "a line Cooper has is priced from it, with its page, at the commercial rate")
    check(q.options[0].title == "Generator connection, Package E" and q.options[0].bullets[0] == "150 A feeders to existing disconnects", "its scope wording is used when ticked")

# a line priced by hand: the typed price counts on a commercial quote, with where it came from
r = owner.post(f"/quote-options/{option_id}/edit", data=dict(CSRF, title="Generator connection, Package E", description="x", bullets="a",
               new_line_name="Exhaust fan manual transfer switch", new_line_quantity="1", new_line_material="850", new_line_labor_hours="4",
               new_line_source="Graybar quote 11/30"))
check(r.status_code == 302, "the option saves")
with app.app_context():
    q = db.session.get(m.Quote, quote_id)
    typed = [l for l in q.options[0].lines if l.service_name == "Exhaust fan manual transfer switch"][0]
    check(not typed.is_missing and typed.total == 850 + 4 * 130 and typed.source_note == "Graybar quote 11/30" and typed.source_price == 850,
          "a typed commercial price prices the line and keeps its note")
    ids = [str(l.id) for l in q.options[0].lines]
    form = dict(CSRF, title="Generator connection, Package E", description="x", bullets="a")
    form.update({"line_id[]": ids, "line_name[]": [l.service_name for l in q.options[0].lines], "line_quantity[]": ["%g" % l.multiplier for l in q.options[0].lines],
                 "line_material[]": ["%.2f" % (l.material_unit_price or 0) for l in q.options[0].lines], "line_labor_hours[]": ["%g" % l.labor_hours_per_unit for l in q.options[0].lines],
                 "line_source[]": [("https://supplier.example/quote/77" if l.id == typed.id else (l.source_url or l.source_note)) for l in q.options[0].lines]})
owner.post(f"/quote-options/{option_id}/edit", data=form)
with app.app_context():
    q = db.session.get(m.Quote, quote_id)
    typed = [l for l in q.options[0].lines if l.service_name == "Exhaust fan manual transfer switch"][0]
    wire = [l for l in q.options[0].lines if l.service_name == "4/0 copper THHN"][0]
    check(typed.source_url == "https://supplier.example/quote/77" and typed.source_note == "", "a pasted link is kept as the source")
    check(wire.source_note == "Cooper THHN40", "an untouched source stays as it was")
page = owner.get(f"/quoting/generate/{job_id}").get_data(as_text=True)
check("supplier.example ↗" in page and "Graybar" not in page, "the draft shows the link")

# Caden's build for a commercial quote carries the documents; no golden rule there
m.ask_quote_model = lambda client, **args: seen.update(args) or Reply({"ready": True, "message": "ok", "questions": [], "quote_title": "x", "introduction": "",
                                                                       "options": [{"tier": m.quote_tiers(1)[0], "title": "Service upgrade", "description": "",
                                                                                    "bullets": [], "services": [], "parts": []}]})
with app.app_context():
    q = db.session.get(m.Quote, quote_id)
    m.build_ai_quote_response(q.job, q)
    check("BID DOCUMENTS" in seen["instructions"] and "Two 150A feeders" in seen["instructions"] and "Manual transfer switch for the exhaust fan" in seen["instructions"]
          and "GOLDEN RULES" not in seen["instructions"], "a commercial build reads the bid documents and what to look out for")

# the golden rule: a residential service upgrade's top option has a whole-home transfer switch
with app.app_context():
    upgrade = m.Job(client_id=db.session.get(m.Job, job_id).client_id, title="200 amp service upgrade", job_number=962, description="Old 100A panel")
    db.session.add(upgrade); db.session.flush()
    uq = m.Quote(job=upgrade, status="draft", kind="residential", option_count=3); db.session.add(uq); db.session.commit()
    tiers = m.quote_tiers(3)
    m.ask_quote_model = lambda client, **args: seen.update(args) or Reply({"ready": True, "message": "Built.", "questions": [], "quote_title": "x", "introduction": "",
        "options": [{"tier": t, "title": f"{t} service", "description": "", "bullets": ["New 200A panel"], "services": [],
                     "parts": [{"name": "200A panel", "quantity": 1, "unit": "ea"}]} for t in tiers]})
    result = m.build_ai_quote_response(upgrade, uq)
    top, lower = result["options"][-1], result["options"][0]
    check("GOLDEN RULES" in seen["instructions"] and "whole-home automatic transfer switch" in seen["instructions"], "Caden is told the golden rule")
    check(any("transfer switch" in p["name"].lower() for p in top["missing_services"]) and "Whole-home automatic transfer switch" in top["bullets"]
          and not any("transfer switch" in p["name"].lower() for p in lower["missing_services"]) and "Golden rule" in result["message"],
          "and when he leaves it out, the top option gets it (only the top one)")
    m.ask_quote_model = lambda client, **args: Reply({"ready": True, "message": "Built.", "questions": [], "quote_title": "x", "introduction": "",
        "options": [{"tier": t, "title": t, "description": "", "bullets": [], "services": [], "parts": [{"name": "200A whole-home automatic transfer switch", "quantity": 1, "unit": "ea"}]} for t in tiers]})
    result = m.build_ai_quote_response(upgrade, uq)
    check(sum("transfer switch" in p["name"].lower() for p in result["options"][-1]["missing_services"]) == 1, "never added twice")
    lights = m.Job(client_id=upgrade.client_id, title="Kitchen lights", job_number=963, description="Six recessed lights")
    db.session.add(lights); db.session.flush()
    lq = m.Quote(job=lights, status="draft", kind="residential", option_count=3); db.session.add(lq); db.session.commit()
    check(m.apply_golden_rules(lights, lq, {"options": [{"tier": t, "missing_services": [], "bullets": []} for t in tiers]}) == [], "a job that isn't a service upgrade is left alone")
    check(m.is_service_upgrade(m.Job(title="Upgrade the electrical service to 200A"), m.Quote()) and not m.is_service_upgrade(m.Job(title="Panel labeling"), m.Quote()),
          "service upgrades are recognised from the job's words")
m.ask_quote_model, m.OpenAI = real_ask, real_openai

# a document taken off the quote is kept, just no longer read
owner.post(f"/quotes/{quote_id}/documents/{doc_id}/remove", data=CSRF)
with app.app_context():
    q = db.session.get(m.Quote, quote_id)
    check([d.original_name for d in q.bid_documents] == ["scope.docx"] and len(q.documents) == 2, "Remove takes it off the quote (kept, never deleted)")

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
    page.goto(base + f"/quoting/generate/{job_id}#commercial")
    check(page.locator("#commercial .watch-list li").count() == 2, "in a browser, the bid panel lists what to look out for")
    with page.expect_navigation():
        page.select_option("#commercial select[name=rate_key]", "emergency")
    page.wait_for_load_state()
    check(page.locator("#commercial select[name=rate_key]").input_value() == "emergency", "picking a rate saves it at once")
    with app.app_context():
        check(db.session.get(m.Quote, quote_id).options[0].lines[0].labor_rate_snapshot == 195, "and the lines follow it")
    check(not errors, "no script errors" + ("" if not errors else ": " + "; ".join(errors)))
    browser.close()
done()
