"""1.107.0 (the user, Dec 22, 2026): the generator site visit asks the office's questions and carries the supplier's placement rules
("this is a whole bunch of information to help the onsite checklist if its a generator ... please make sure this is utilized"), and a
Service has measurements ("when i say 100 feet from generator to propane tank this is the part footage that has to be adjusted in this
service ... there could be multiple measurments like that within 1 service ... a statement thats sent to AI when the quote is being made")."""
import json
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in, skip  # noqa: E402

m = make_site()
app, db = m.app, m.db
owner = sign_in(m)

with app.app_context():
    me = m.User.query.filter_by(username="owner").first().id
    person = m.Client(first_name="Gail", last_name="Gennaro"); db.session.add(person); db.session.flush()
    job = m.Job(client=person, title="Standby generator", description="Whole home standby generator, propane tank out back", job_number=901,
                address_line1="9 Ridge Rd", city="Berwick", state="PA", postal_code="18603", kind="residential", status="new_request")
    db.session.add(job); db.session.flush()
    pipe = m.PriceItem(name="1/2 in. CSST gas pipe", lookup_key="csst-half", unit="ft", price=3.0, labor_hours_per_unit=0.02, category="Gas")
    wire = m.PriceItem(name="6 AWG THHN wire", lookup_key="thhn-6", unit="ft", price=1.0, labor_hours_per_unit=0.01, category="Wire")
    pad = m.PriceItem(name="Generator pad", lookup_key="gen-pad", unit="ea", price=150.0, labor_hours_per_unit=1, category="Generators")
    db.session.add_all([pipe, wire, pad]); db.session.flush()
    svc = m.Service(name="20 kW generator hookup", category="Generators", example_quantity="1 generator", estimated_labor_hours=10,
                    use_calculated_labor=True)
    for pos, (item, qty) in enumerate([(pipe, 30), (wire, 90), (pad, 1)]):     # 30 ft of pipe; wire is 3 runs of 30 ft
        row = m.ServiceItem(name=item.name, quantity=qty, unit=item.unit, unit_price=item.price, position=pos)
        row.pricing_link = m.ServiceItemPricingLink(price_item=item)
        svc.items.append(row)
    db.session.add(svc); db.session.commit()
    job_id, svc_id, pipe_id, wire_id, pad_id = job.id, svc.id, pipe.id, wire.id, pad.id

# ======== the site visit: the office's generator questions ========
page = owner.get("/sales/onsite-checklist/%d" % job_id).get_data(as_text=True)
for words in ["Why did they call Power House?", "How long should it run before they need more propane?", "Whole home or essential circuits?",
              "square footage", "Existing service", "All their appliances", "data plate", "How do they heat their hot water?",
              "Do they have a well?", "Do they have a sewage (ejector) pump?", "Do they have sump pumps in the basement?",
              "Existing propane appliances or tanks", "What size tank?", "Furnace and mechanical air intakes", "10 ft from the exhaust end",
              "Front service access", "Tank to a crawl space opening", "Regulator vent above the ground", "landscape fabric",
              "1,000 lb empty", "37 in. across", "propane-250-500-aboveground.pdf"]:
    check(words in page, "the site visit has: " + words)
check(all(f'data-step="{k}"' in page for k in m.GENERATOR_STEP_KEYS), "four generator steps: why, the home, where it goes, propane")
check(os.path.exists(os.path.join(app.root_path, "static", "docs", "propane-250-500-aboveground.pdf")), "the supplier's guide is on the site")

post = dict(CSRF, gen_sent="1", gen_job="yes", gen_why="Lost power for 4 days last winter", gen_why_us="Neighbor's referral",
            gen_runtime="A week without a delivery", gen_coverage="partial", gen_circuits="Well pump\nFurnace\nFridge", gen_sqft="2,400",
            gen_existing_propane="Propane range on a 100 lb cylinder", gen_service="200 A, Square D", gen_appliances="Range, dryer",
            gen_hvac="Heat pump 3 ton, MCA 18.5 A", gen_hot_water="electric", gen_well="yes", gen_sewage="no", gen_sump="yes",
            gen_distance_ft="5", gen_panel_ft="40", gen_clear_windows="1", gen_clear_doors="1", gen_propane="need", gen_tank_size="500",
            gen_tank_distance_ft="100", gen_driveway="yes", gen_tank_buildings="1", step="gen_fuel")
r = owner.post("/sales/onsite-checklist/%d/save" % job_id, data=post)
check(r.status_code == 302 and r.headers["Location"].endswith("step=gen_fuel"), "the answers save, back on the propane step")
with app.app_context():
    v = m.OnsiteInspection.query.filter_by(job_id=job_id).first()
    g = v.generator
    check(g["circuits"] == "Well pump\nFurnace\nFridge" and g["sqft"] == 2400 and g["hot_water"] == "electric" and g["well"] == "yes"
          and g["sewage"] == "no" and g["sump"] == "yes", "the home's answers are kept")
    check(g["panel_ft"] == 40 and g["clear"] == ["windows", "doors"] and g["tank_size"] == "500" and g["tank_ok"] == ["buildings"]
          and g["driveway"] == "yes", "where it goes and the propane answers are kept")
    said = m.generator_visit_text(g)
    for words in ["partial home (essential circuits)", "40 ft from the generator to the electric panel", "needs a new propane tank (500 gallon)",
                  "100 ft from the generator", "Neighbor's referral", "A week without a delivery", "Well pump", "2,400 sq ft",
                  "Hot water: electric", "a well", "sump pumps", "Generator clearances NOT confirmed: Building vents",
                  "Propane tank placement NOT confirmed: Filling connection", "conduit", "Heat pump 3 ton"]:
        check(words in said, "Caden and the job read: " + words)
    check("Windows;" not in said.split("NOT confirmed:")[1].split(".")[0], "a clearance that was ticked isn't said to be missing")
    dist = m.visit_distances(db.session.get(m.Job, job_id))
    check([(label, feet) for label, feet, _ in dist] == [("Propane tank to the generator", 100), ("Generator to the electric panel / transfer switch", 40), ("Generator to the house", 5)],
          "the site visit's distances, for a Service's measurements")
# whole home: no circuits kept; empty questions aren't kept at all
with app.test_request_context():
    from werkzeug.datastructures import MultiDict
    a = m.generator_answers_from_form(MultiDict(dict(gen_job="yes", gen_coverage="whole", gen_circuits="Fridge", gen_propane="gas",
                                                     gen_tank_size="500", gen_tank_buildings="1")))
check("circuits" not in a and "tank_size" not in a and "tank_ok" not in a and "sqft" not in a, "only what applies and was answered is kept")

# ======== a Service's measurements ========
form = owner.get("/quoting/services/%d/edit" % svc_id).get_data(as_text=True)
check("Measurements" in form and 'name="measures_sent"' in form and 'name="item_measure[]"' in form and "＋ Add a measurement" in form,
      "the Service form has Measurements and a Follows choice on each part")


def save_service(measures, follows, sent=True):
    data = dict(CSRF, name="20 kW generator hookup", category="Generators", example_quantity="1 generator", estimated_labor_hours="10",
                labor_sent="1", use_calculated_labor="1")
    data["item_name[]"] = ["1/2 in. CSST gas pipe", "6 AWG THHN wire", "Generator pad"]
    data["item_quantity[]"] = ["30", "90", "1"]
    data["item_unit[]"] = ["ft", "ft", "ea"]
    data["item_price[]"] = ["3.00", "1.00", "150.00"]
    data["item_price_id[]"] = [str(pipe_id), str(wire_id), str(pad_id)]
    data["item_cooper_part_number[]"] = ["", "", ""]
    data["item_notes[]"] = ["", "", ""]
    data["item_labor[]"] = ["", "", ""]
    if sent:
        data["measures_sent"] = "1"
        data["measure_name[]"] = [n for n, _ in measures]
        data["measure_feet[]"] = [f for _, f in measures]
        data["item_measure[]"] = follows
    return owner.post("/quoting/services/%d/edit" % svc_id, data=data)


r = save_service([("Propane tank to generator", "0")], ["", "", ""])
check(r.status_code == 400 and "how many feet" in r.get_data(as_text=True), "a measurement needs its feet")
r = save_service([("Tank", "30"), ("tank", "40")], ["", "", ""])
check("Two measurements" in r.get_data(as_text=True), "two measurements can't share a name")
r = save_service([("Propane tank to generator", "30"), ("Generator to panel", "30"), ("", "")],
                 ["propane tank to generator", "Generator to panel", "Nothing like that"])
check(r.status_code == 302, "the Service saves with two measurements")
with app.app_context():
    s = db.session.get(m.Service, svc_id)
    check(s.measures == [{"name": "Propane tank to generator", "feet": 30.0}, {"name": "Generator to panel", "feet": 30.0}], "kept on the Service")
    check([i.measure for i in s.items] == ["Propane tank to generator", "Generator to panel", ""], "each part follows its measurement (or none)")
r = save_service([], [], sent=False)
with app.app_context():
    s = db.session.get(m.Service, svc_id)
    check(len(s.measures) == 2 and [i.measure for i in s.items] == ["Propane tank to generator", "Generator to panel", ""],
          "a form without the section keeps them")
    copy = m.copy_service(s, "Hookup copy"); db.session.commit()
    check(copy.measures == s.measures and [i.measure for i in copy.items] == [i.measure for i in s.items], "Duplicate copies them")
detail = owner.get("/quoting/services/%d" % svc_id).get_data(as_text=True)
check("↔ Measurements:" in detail and "Follows Generator to panel" in detail, "the Service page says what follows what")

# ======== on a quote: the site visit's feet, typed feet, Caden's feet ========
with app.app_context():
    q = m.Quote(job_id=job_id, created_by_user_id=me, kind="residential", status="draft", option_count=2, title="Generator options",
                travel_origin_snapshot="", travel_destination_snapshot="", setup_confirmed_at=datetime.utcnow())
    db.session.add(q); db.session.flush()
    for n, tier in enumerate(["Silver", "Gold"]):
        q.options.append(m.QuoteOption(tier=tier, title=tier, bullets_json="[]", position=n))
    db.session.commit()
    quote_id = q.id
    silver_id = q.options[0].id
r = owner.post("/quotes/options/%d/add-service" % silver_id, data=dict(CSRF, service_id=str(svc_id), quantity="1"))
check(r.status_code == 302, "the Service is added to Silver by hand")


def line_now():
    return [l for l in db.session.get(m.QuoteOption, silver_id).lines if l.service_id == svc_id][0]


with app.app_context():
    line = line_now()
    qty = {p.name: p.quantity for p in line.parts}
    check(qty == {"1/2 in. CSST gas pipe": 100, "6 AWG THHN wire": 120, "Generator pad": 1},
          "the site visit's 100 ft of tank and 40 ft of panel set the pipe (30 → 100) and wire (90 → 120); the pad stays")
    check(abs(line.labor_hours_per_unit - (100 * .02 + 120 * .01 + 1)) < 1e-6, "the labor follows the parts")
    check(abs(line.material_unit_price - (100 * 3 + 120 * 1 + 150)) < 1e-6, "and so does the price")
    line_id = line.id
with app.test_request_context():
    url = m.url_for("quote_assistant", job_id=job_id)
page = owner.get(url).get_data(as_text=True)
check("Measurements on this job" in page and "from the site visit" in page and "the Service is built for 30 ft" in page
      and "changes 1/2 in. CSST gas pipe" in page, "the Service line shows each measurement's feet, where they came from and what follows")

# a person changes the feet on the quote
with app.app_context():
    line = line_now()
    rows = line.part_rows
parts = dict(CSRF, measure_sent="1")
parts["part_name[]"] = [p["name"] for p in rows]
parts["part_item[]"] = [str(p["item_id"] or "") for p in rows]
parts["part_base[]"] = ["%g" % p["base"] for p in rows]
parts["part_qty[]"] = ["%g" % p["qty"] for p in rows]
parts["part_unit[]"] = [p["unit"] for p in rows]
parts["part_price[]"] = ["%.2f" % p["price"] for p in rows]
parts["measure_name[]"] = ["Propane tank to generator", "Generator to panel"]
parts["measure_feet[]"] = ["60", "40"]
r = owner.post("/quotes/lines/%d/parts" % line_id, data=parts, headers={"X-Autosave": "1", "Accept": "application/json"})
check(r.status_code == 200 and "60 ft" in r.get_json().get("message", ""), "typing 60 ft saves and says so")
with app.app_context():
    line = line_now()
    check({p.name: p.quantity for p in line.parts}["1/2 in. CSST gas pipe"] == 60, "the pipe follows the typed feet")
    check(m.line_measure_state(line)["by"]["Propane tank to generator"] == "office", "and it is the office's")
    q = db.session.get(m.Quote, quote_id)
    m.put_options_in_price_order(q); db.session.commit()
    check({p.name: p.quantity for p in line_now().parts}["1/2 in. CSST gas pipe"] == 60, "nothing puts the site visit's feet back over it")
r = owner.post("/quotes/lines/%d/parts" % line_id, data=dict(CSRF, reset="1"))
with app.app_context():
    check({p.name: p.quantity for p in line_now().parts}["1/2 in. CSST gas pipe"] == 100,
          "Back to the Service's own parts fills its measurements again from the site visit")

# Caden: he is told about measurements, sees each Service's, and his feet win over the site visit's
SEEN = []


class FakeOpenAI:
    def __init__(self, *a, **k):
        self.responses = self

    def create(self, **kw):
        SEEN.append(kw)
        tiers = json.loads(kw["instructions"].split("REQUIRED_TIERS_IN_ORDER: ")[1].split("\n")[0])
        out = {"ready": True, "message": "Built.", "questions": [], "quote_title": "T", "introduction": "Hi.",
               "options": [{"tier": t, "title": t, "description": "x", "bullets": ["a"], "parts": [],
                            "services": [{"service_id": svc_id, "multiplier": 1,
                                          "measurements": [{"name": "propane tank to generator", "feet": 75}]}]} for t in tiers]}
        return type("R", (), {"output_text": json.dumps(out), "model": kw.get("model")})()


m.OpenAI = FakeOpenAI
with app.app_context():
    q = db.session.get(m.Quote, quote_id)
    plan = m.build_ai_quote_response(q.job, q)
    prompt = SEEN[0]["instructions"]
    check("MEASUREMENTS:" in prompt and '"built_for_feet": 30.0' in prompt and '"Propane tank to generator"' in prompt.split("SERVICE_LIBRARY")[-1],
          "Caden is told how measurements work and sees the Service's")
    check("measurements" in json.dumps(SEEN[0]["text"]["format"]["schema"]), "his answer has a place for the feet")
    m.apply_ai_quote_options(q, plan["options"])
    m.put_options_in_price_order(q); db.session.commit()
    line = [l for o in db.session.get(m.Quote, quote_id).options for l in o.lines if l.service_id == svc_id][0]
    state = m.line_measure_state(line)
    qty = {p.name: p.quantity for p in line.parts}
    check(qty["1/2 in. CSST gas pipe"] == 75 and state["by"]["Propane tank to generator"] == "caden", "Caden's 75 ft sets the pipe")
    check(qty["6 AWG THHN wire"] == 120 and state["by"]["Generator to panel"] == "visit", "the panel run he left out comes from the site visit")
    plain = m.Service(name="Outlet", category="General", example_quantity="1", estimated_labor_hours=1); db.session.add(plain); db.session.commit()
    SEEN.clear()
    m.Service.query.filter_by(id=svc_id).update({"measures_json": ""}); m.Service.query.filter(m.Service.name == "Hookup copy").update({"measures_json": ""})
    db.session.commit()
    try:
        m.build_ai_quote_response(q.job, q)
    except Exception:  # noqa: BLE001 — only the prompt is looked at
        pass
    check("MEASUREMENTS:" not in SEEN[0]["instructions"], "with no Service measured, the rule isn't in his prompt")

# ======== in a browser: the Service form's Follows list keeps up with the names; the site visit's propane step ========
try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None
if sync_playwright is None:
    skip("browser check: Playwright is not installed")
else:
    import threading
    from werkzeug.serving import make_server
    with app.app_context():
        s = db.session.get(m.Service, svc_id)
        s.measures_json = json.dumps([{"name": "Propane tank to generator", "feet": 30}]); s.items[0].measure = "Propane tank to generator"
        db.session.commit()
    server = make_server("127.0.0.1", 0, app); port = server.server_port
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d" % port
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.environ.get("PW_CHROMIUM") or None)
            page = browser.new_page()
            page.goto(base + "/login")
            page.fill('input[name="username"]', "owner"); page.fill('input[name="password"]', "a-long-password-1")
            page.click('button[type="submit"]'); page.wait_for_load_state()
            page.goto(base + "/quoting/services/%d/edit" % svc_id)
            selects = page.locator("[data-item-measure]")
            check(selects.nth(0).input_value() == "Propane tank to generator" and selects.nth(1).input_value() == "", "each part shows what it follows")
            page.click("[data-measure-add]")
            page.locator("[data-measure-name]").nth(1).fill("Generator to panel")
            page.locator('input[name="measure_feet[]"]').nth(1).fill("30")
            options = selects.nth(1).locator("option").all_inner_texts()
            check(options == ["Fixed", "Propane tank to generator", "Generator to panel"], "a new measurement is offered on every part as it is typed")
            selects.nth(1).select_option("Generator to panel")
            page.locator("[data-measure-name]").nth(0).fill("Propane tank to generator!")
            check(selects.nth(1).input_value() == "Generator to panel" and selects.nth(0).input_value() == "Propane tank to generator!",
                  "renaming a measurement: its parts follow the new name, the others keep theirs")
            page.locator("[data-measure-name]").nth(0).fill("Propane tank to generator")
            page.click(".form-actions button.btn-primary"); page.wait_for_load_state()
            with app.app_context():
                s = db.session.get(m.Service, svc_id)
                check([mm["name"] for mm in s.measures] == ["Propane tank to generator", "Generator to panel"]
                      and [i.measure for i in s.items][:2] == ["Propane tank to generator", "Generator to panel"], "saved from the browser")
            page.goto(base + "/sales/onsite-checklist/%d?step=gen_fuel" % job_id)
            check(page.locator("[data-gen-new-tank]").is_visible(), "a job that needs a tank shows the tank's size and placement rules")
            page.check('input[name="gen_propane"][value="has"]')
            check(page.locator("[data-gen-tank]").is_visible() and not page.locator("[data-gen-new-tank]").is_visible(),
                  "a tank they already have: its distance, not the new tank's rules")
            browser.close()
    finally:
        server.shutdown()

done()
