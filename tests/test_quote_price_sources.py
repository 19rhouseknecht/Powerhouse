"""Every quote price comes from the Pricing Sheet or a Service, picked by the office: the parts Caden lists are never priced
for him (not even a clear match), likely matches are offered with "Use this" from confirmed items only (never an Unconfirmed
Cooper catalog item), and Use this prices exactly the part picked. Each line says where its price comes from. Nothing calls OpenAI."""
import json
import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in, skip, skip_quote_setup  # noqa: E402

m = make_site()
skip_quote_setup(m)
os.environ["OPENAI_API_KEY"] = "test-key-not-used"
app, db = m.app, m.db
REPLY = {}


class FakeOpenAI:
    def __init__(self, *a, **k):
        self.responses = self

    def create(self, **kwargs):
        return SimpleNamespace(output_text=json.dumps(REPLY))


m.OpenAI = FakeOpenAI
with app.app_context():
    person = m.Client(first_name="Sam", last_name="Hale"); db.session.add(person); db.session.flush()
    job = m.Job(client=person, title="Kitchen receptacles", job_number=777, description="Update the kitchen receptacles.")
    db.session.add(job)
    gfci20 = m.PriceItem(name="20A GFCI receptacle, white", lookup_key="20a gfci receptacle, white", category="Devices", unit="ea", price=21.0, labor_hours_per_unit=0.4)
    tr15 = m.PriceItem(name="Leviton 15A tamper-resistant duplex receptacle", lookup_key="leviton tr15", category="Unconfirmed", unit="ea", price=1.85, cooper_part_number="TR15W")
    gfci15 = m.PriceItem(name="GFCI receptacle 15A white weather resistant", lookup_key="gfci15", category="Unconfirmed", unit="ea", price=18.0)
    db.session.add_all([gfci20, tr15, gfci15, m.PriceItem(name="Breaker", lookup_key="breaker", category="Panels", unit="ea", price=9)])
    db.session.commit()
    job_id, gfci20_id, tr15_id, gfci15_id = job.id, gfci20.id, tr15.id, gfci15.id
owner = sign_in(m)
owner.get("/quoting/generate/%d" % job_id)
with app.app_context():
    quote = m.Quote.query.filter_by(job_id=job_id).first(); quote.option_count = 3; db.session.commit(); quote_id = quote.id
    tiers = m.quote_tiers(3)


def option(tier, missing):
    return {"tier": tier, "title": "Kitchen receptacles", "description": "Safer outlets.", "bullets": ["Replacement of kitchen receptacles"],
            "services": [], "items": [], "direct_priced_items": [], "missing_services": missing}


missing = [{"name": "20A GFCI receptacle", "quantity": 4, "unit": "ea"}, {"name": "TR15W tamper-resistant receptacle", "quantity": 6, "unit": "ea"},
           {"name": "15A GFCI outlet", "quantity": 2, "unit": "ea"}, {"name": "Whole-home surge protector", "quantity": 1, "unit": "ea"}]
REPLY.update({"ready": True, "message": "Built.", "questions": [], "quote_title": "Kitchen", "introduction": "Hi.", "mike_question": "",
              "options": [option(t, missing) for t in tiers],
              "pricing_needed": [{"name": "Whole-home surge protector", "unit": "ea", "suggested_material_price": 250, "suggested_labor_hours": 1.5, "reason": "Typical price."},
                                 {"name": "20A GFCI receptacle", "unit": "ea", "suggested_material_price": 99, "suggested_labor_hours": 0, "reason": "Guess."}]})
owner.post("/quoting/generate/%d" % job_id, data=dict(CSRF, message="Update the kitchen receptacles."))


def lines():
    with app.app_context():
        q = db.session.get(m.Quote, quote_id)
        return [(l.service_name, l.price_item_id, l.multiplier, l.material_unit_price, l.source_label, l.is_missing) for l in q.options[0].lines]


first = lines()
check(all(row[5] for row in first) and len(first) == 4 and not any(row[1] for row in first),
      "nothing is priced for Caden, not even a clear match: all 4 parts wait for the office to pick")
check(dict((row[0], row[2]) for row in first)["20A GFCI receptacle"] == 4, "with the quantities he listed")

page = owner.get("/quoting/generate/%d" % job_id).get_data(as_text=True)
panel = page.split("needs-price-list")[1].split("</form>")[0]
check("4 items need a price from the Pricing Sheet" in page, "the panel lists all 4")
check("20A GFCI receptacle, white" in panel and "Use this" in panel, "a likely match is offered with Use this")
check("GFCI receptacle 15A white weather resistant" not in panel and "TR15W tamper-resistant" in panel and "Leviton 15A tamper-resistant" not in panel,
      "Unconfirmed (Cooper catalog) items are never offered")
found = owner.get("/quoting/pricing/find.json?q=TR15W").get_json()["results"]
check(not any(r["id"] == str(tr15_id) for r in found), "and the search never shows them either")

# Use this: only that part is priced, from the Pricing Sheet item picked
form = dict(CSRF, count="4")
for index in range(4):
    form[f"key_{index}"] = page.split(f'name="key_{index}" value="')[1].split('"')[0].replace("&#39;", "'").replace("&amp;", "&")
pick_index = [i for i in range(4) if form[f"key_{i}"].startswith("20a gfci")][0]
form["pick"] = f"{pick_index}:{gfci20_id}"
r = owner.post("/quotes/%d/use-sheet-item" % quote_id, data=form)
after = lines()
check(r.status_code == 302 and any(row[1] == gfci20_id and row[3] == 21.0 and row[2] == 4 and row[4] == "Pricing Sheet" for row in after),
      "Use this prices the 20A GFCI from the Pricing Sheet ($21, qty 4), and the line says Pricing Sheet")
check(sorted(row[0] for row in after if row[5]) == ["15A GFCI outlet", "TR15W tamper-resistant receptacle", "Whole-home surge protector"],
      "nothing else changed: the other parts still wait to be picked")

# confirming an Unconfirmed item (on the Pricing Sheet) still works, and then it can be picked
r = owner.post("/quoting/pricing/items/%d/confirm" % tr15_id, data=dict(CSRF, category="Devices", next="/quoting/generate/%d" % job_id))
check(r.status_code == 302 and r.headers["Location"].endswith("/quoting/generate/%d" % job_id), "Confirm it returns to the page it came from")
with app.app_context():
    item = db.session.get(m.PriceItem, tr15_id)
    check(item.category == "Devices" and "Confirmed by owner" in item.notes and item.price == 1.85, "the item is now a normal Pricing Sheet item in Devices, price unchanged")
found = owner.get("/quoting/pricing/find.json?q=TR15W").get_json()["results"]
check(any(r["id"] == str(tr15_id) for r in found), "and once confirmed it can be found and picked")
check(owner.post("/quoting/pricing/items/%d/confirm" % tr15_id, data=dict(CSRF, next="//evil.example")).headers["Location"].endswith("/quoting/pricing"), "a link off the site is never followed")

# a size that differs is never a top match; a confirmed item's Cooper part number matches exactly
with app.app_context():
    with app.test_request_context():
        best = m.sheet_matches("15A GFCI receptacle, white")
        check(not best or best[0][1].id != gfci20_id or best[0][0] < m.SHEET_AUTO_SCORE, "a 15A item never takes the 20A item's place")
        check(m.sheet_matches("Cooper TR15W")[0] == (1.0, db.session.get(m.PriceItem, tr15_id)), "a confirmed item's Cooper part number matches it exactly")

crew = sign_in(m, "crew", admin=False)
with app.app_context():
    role = m.User.query.filter_by(username="crew").first().role; role.view_pricing = False; role.view_quoting = True; db.session.commit()
check(crew.post("/quoting/pricing/items/%d/confirm" % gfci15_id, data=dict(CSRF, category="Devices")).status_code == 403, "confirming needs Pricing Sheet access")

# in a browser: search the Pricing Sheet from the panel and Use this
try:
    from playwright.sync_api import sync_playwright
except ImportError:
    skip("Playwright is not installed (browser half)"); done()
import logging  # noqa: E402
import threading  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402
with app.app_context():
    db.session.add(m.PriceItem(name="Eaton whole-home surge protector CHSPT2ULTRA", lookup_key="spd", category="Panels", unit="ea", price=139, cooper_part_number="CHSPT2ULTRA"))
    db.session.commit()
app.config["TESTING"] = False
logging.getLogger("werkzeug").setLevel(logging.ERROR)
server = make_server("127.0.0.1", 0, app, threaded=True); threading.Thread(target=server.serve_forever, daemon=True).start()
base = "http://127.0.0.1:%d" % server.server_port
with sync_playwright() as pw:
    try:
        browser = pw.chromium.launch(executable_path=os.environ.get("PW_CHROMIUM") or None)
    except Exception as exc:  # noqa: BLE001
        skip("no browser (%s)" % str(exc).splitlines()[0][:100]); done()
    page = browser.new_page()
    page.goto(base + "/login"); page.fill("input[name=username]", "owner"); page.fill("input[name=password]", "a-long-password-1"); page.click("form button")
    page.goto(base + "/quoting/generate/%d" % job_id)
    card = page.locator(".needs-price-card", has_text="Whole-home surge protector")
    card.locator("[data-sheet-search] input").fill("CHSPT2")
    card.locator("[data-results] button", has_text="Use this").first.click()
    page.wait_for_load_state()
    check("Whole-home surge protector is priced from the Pricing Sheet" in page.content() or "is priced from the Pricing Sheet (Eaton" in page.content(),
          "searching by part number and pressing Use this prices it from the Pricing Sheet")
    browser.close()
with app.app_context():
    q = db.session.get(m.Quote, quote_id)
    left = sorted(l.service_name for l in q.options[0].lines if l.is_missing)
    check("Whole-home surge protector" not in left and len(left) == 2, "the surge protector is priced; the other parts still wait for the office (%s)" % left)
done()
