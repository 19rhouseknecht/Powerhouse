"""1.108.0 (the user, Dec 27, 2026): a generator quote whose request spelled out options 1-3 came back with the transfer switch left off, option 2
cheaper than option 1, and the tiers swapped by the app. "fix what you need to so that something like this cant happen". Caden accounts for
every thing the office named; the app puts back what an option it builds on has (never what was swapped out), adds a named thing no line
covers, says what Caden added that wasn't asked, and never reorders or renames the options by itself. A built quote's option count stays."""
import json
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in  # noqa: E402

m = make_site()
app, db = m.app, m.db
owner = sign_in(m)
os.environ["OPENAI_API_KEY"] = "test-key"
REQUEST = ("option 1 is 20kw generator, 350 gallon propane tank, custom concrete pad, and whole home transfer switch service. option 2 is the same "
           "as option one but add a residential SPD and cold weather kit, and cellular kit option 3 is same as option 2 but with 10 year warrenty, 500 gallon propane tank")

with app.app_context():
    me = m.User.query.filter_by(username="owner").first().id
    person = m.Client(first_name="Tim", last_name="Snyder"); db.session.add(person); db.session.flush()
    job = m.Job(client=person, title="Whole home generator", description=REQUEST, job_number=960, kind="residential")
    db.session.add(job); db.session.flush()
    def svc(name, hours):
        s = m.Service(name=name, category="Generators", example_quantity="1", estimated_labor_hours=hours); db.session.add(s); db.session.flush(); return s
    t350, ats, cold, cell = svc("350 Gallon Propane Tank Installation", 4), svc("Whole Home Automatic Transfer Switch", 3), svc("Generator Cold Weather Kit", 0.5), svc("Generator Cellular Kit", 0)
    t500 = svc("500 Gallon Propane Tank Installation", 5)
    t350.option_group_id = t350.id; t500.option_group_id = t350.id; t350.option_sort = 10; t500.option_sort = 20
    db.session.add_all([m.PriceItem(name="Kohler 20RCA 20kW generator", lookup_key="k20", unit="ea", price=5938.11, labor_hours_per_unit=4, category="Generators"),
                        m.PriceItem(name="Custom concrete pad", lookup_key="pad", unit="ea", price=1000, labor_hours_per_unit=2, category="Generators"),
                        m.PriceItem(name="10 Year Generator Warranty", lookup_key="w10", unit="ea", price=1500, labor_hours_per_unit=0, category="Generators"),
                        m.PriceItem(name="Residential SPD", lookup_key="spd", unit="ea", price=95.43, labor_hours_per_unit=0.5, category="Surge")])
    q = m.Quote(job=job, created_by_user_id=me, kind="residential", status="draft", option_count=3, title="",
                travel_origin_snapshot="", travel_destination_snapshot="", setup_confirmed_at=datetime.utcnow())
    db.session.add(q); db.session.commit()
    ids = dict(t350=t350.id, ats=ats.id, cold=cold.id, cell=cell.id, t500=t500.id)
    quote_id, job_id = q.id, job.id


def S(key):
    return {"service_id": ids[key], "multiplier": 1, "measurements": []}


def P(name):
    return {"name": name, "quantity": 1, "unit": "ea"}


SEEN = []


class Fake:
    def __init__(self, *a, **k):
        self.responses = self

    def create(self, **kw):
        SEEN.append(kw)
        tiers = json.loads(kw["instructions"].split("REQUIRED_TIERS_IN_ORDER: ")[1].split("\n")[0])
        gen, pad = P("Kohler 20RCA 20kW generator"), P("Custom concrete pad")
        opts = [  # what went wrong on the real quote: the transfer switch left off options 1 and 2, option 2 missing option 1's tank
            {"services": [S("t350")], "parts": [gen, pad], "builds_on": 0, "replaced": [], "extras": [{"what": "200A emergency disconnect", "why": "first responder disconnect"}],
             "office_items": [{"asked": "20kw generator", "covered_by": "Kohler 20RCA 20kW generator"}, {"asked": "350 gallon propane tank", "covered_by": "350 Gallon Propane Tank Installation"},
                              {"asked": "custom concrete pad", "covered_by": "Custom concrete pad"}, {"asked": "whole home transfer switch service", "covered_by": ""}]},
            {"services": [S("cold"), S("cell")], "parts": [gen, pad, P("Residential SPD")], "builds_on": 1, "replaced": [], "extras": [], "office_items": []},
            {"services": [S("t500"), S("ats"), S("cold"), S("cell")], "parts": [gen, pad, P("Residential SPD"), P("10 Year Generator Warranty")],
             "builds_on": 2, "replaced": ["350 Gallon Propane Tank Installation"], "extras": [], "office_items": []}]
        out = {"ready": True, "message": "Built your three options.", "questions": [], "quote_title": "Generator", "introduction": "", "office_spelled_options": True,
               "options": [dict(o, tier=t, title=f"Option {i + 1}", description="x", bullets=["a"]) for i, (o, t) in enumerate(zip(opts, tiers))]}
        return type("R", (), {"output_text": json.dumps(out), "model": kw.get("model")})()


m.OpenAI = Fake
with app.test_request_context():
    url = m.url_for("quote_assistant", job_id=job_id)
owner.post(url, data=dict(CSRF, message="build it"))
prompt = SEEN[0]["instructions"]
check("WHEN THE OFFICE SPELLS OUT THE OPTIONS" in prompt and "builds_on" in prompt, "Caden is told to build exactly the options the office spelled out")
schema = SEEN[0]["text"]["format"]["schema"]
check("office_spelled_options" in schema["required"] and "office_items" in schema["properties"]["options"]["items"]["required"], "and to account for every named thing")

with app.app_context():
    q = db.session.get(m.Quote, quote_id)
    opts = sorted(q.options, key=lambda o: o.position)
    names = [{l.service_name for l in o.lines} for o in opts]
    check([o.title for o in opts] == ["Option 1", "Option 2", "Option 3"] and [o.tier for o in opts] == m.quote_tiers(3), "options stay in the office's order and tiers")
    check("Whole Home Automatic Transfer Switch" in names[0], "option 1 gets the transfer switch Caden left off")
    check({"Whole Home Automatic Transfer Switch", "350 Gallon Propane Tank Installation", "Kohler 20RCA 20kW generator", "Custom concrete pad"} <= names[1]
          and {"Generator Cold Weather Kit", "Generator Cellular Kit", "Residential SPD"} <= names[1], "option 2 has everything option 1 has, plus its own")
    check("500 Gallon Propane Tank Installation" in names[2] and "350 Gallon Propane Tank Installation" not in names[2] and "10 Year Generator Warranty" in names[2],
          "option 3: the 500 gallon tank replaces the 350, never both")
    check(sum(1 for o in opts for l in o.lines if l.service_name == "Whole Home Automatic Transfer Switch") == 3, "no line added twice")
    talk = " ".join(msg.content for msg in q.messages if msg.role == "assistant")
    check("wasn't on it, so it was added" in talk and "Whole Home Automatic Transfer Switch" in talk, "the conversation says what was added")
    check("Not in your list" in talk and "200A emergency disconnect" in talk, "and what Caden added that wasn't asked")
    # a later change makes a higher option cost less: nothing moves or gets renamed; the page warns
    items = {i.name: i for i in m.PriceItem.query.all()}
    for o in opts:                                  # the office picks each part's Pricing Sheet item (Needs a price)
        for l in o.lines:
            if l.is_missing and l.service_name in items:
                m.price_line_from_item(l, items[l.service_name])
    db.session.flush()
    cheap = [l for l in opts[0].lines if l.service_name.startswith("Kohler")][0]
    cheap.multiplier = 20
    db.session.flush()
    m.put_options_in_price_order(q)
    db.session.commit()
    after = sorted(db.session.get(m.Quote, quote_id).options, key=lambda o: o.position)
    check([o.title for o in after] == ["Option 1", "Option 2", "Option 3"] and [o.tier for o in after] == m.quote_tiers(3), "a later change never reorders or renames the options")
check('id="tier-order"' in owner.get(url).get_data(as_text=True), "the draft warns instead, and a person can put them in price order")

# a built quote's number of options stays
r = owner.post("/quotes/%d/option-count" % quote_id, data=dict(CSRF, option_count="5"), follow_redirects=True)
with app.app_context():
    q = db.session.get(m.Quote, quote_id)
    check(q.option_count == 3 and len(q.options) == 3 and "number of options stays" in r.get_data(as_text=True), "the option count can't clear a built quote")
owner.post("/quotes/%d/kind" % quote_id, data=dict(CSRF, kind="commercial"))
with app.app_context():
    q = db.session.get(m.Quote, quote_id)
    check(len(q.options) == 3 and q.option_count == 3, "switching to commercial keeps a built quote's options")
page = owner.get(url).get_data(as_text=True)
check('name="option_count"' not in page and "options are built" in page, "the page says the number of options is set once built")
done()
