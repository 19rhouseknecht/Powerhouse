"""1.65.0 — A Service is Residential, Commercial or both (toggles at the top of the Service form), and a quote only pulls the Services
of its own kind (the user, Dec 10, 2026: "if doing a residential quote only can pull residential services and commercial commercial")."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in  # noqa: E402

m = make_site()
app, db = m.app, m.db
owner = sign_in(m)

with app.app_context():
    me = m.User.query.filter_by(username="owner").first()
    home = m.Service(name="Ceiling fan install", category="Fans", example_quantity="1 fan", markets="residential")
    shop = m.Service(name="Ceiling high bay install", category="Lighting", example_quantity="1 fixture", markets="commercial")
    either = m.Service(name="Ceiling box replace", category="Boxes", example_quantity="1 box")
    db.session.add_all([home, shop, either]); db.session.flush()
    check(either.markets == "both", "a Service is for both until someone says otherwise (every Service made before 1.65.0 too)")
    person = m.Client(first_name="Pat", last_name="Lee"); db.session.add(person); db.session.flush()
    job = m.Job(client=person, title="Ceiling", job_number=961, address_line1="1 Main St", city="Sunbury", state="PA", postal_code="17801")
    db.session.add(job); db.session.flush()
    quotes = {}
    for kind in ("residential", "commercial"):
        q = m.Quote(job=job, created_by_user_id=me.id, kind=kind, status="draft", option_count=1, travel_origin_snapshot="", travel_destination_snapshot="")
        db.session.add(q); db.session.flush()
        o = m.QuoteOption(tier="Recommended", title="Ceiling", bullets_json="[]"); q.options.append(o)
        o.lines.append(m.QuoteOptionService(service_name="Ceiling install", example_quantity="1", multiplier=1, unit_price=0, position=0))
        db.session.flush()
        quotes[kind] = (q.id, o.id)
    db.session.commit()
    ids = {"home": home.id, "shop": shop.id, "either": either.id, "job": job.id}
    names = lambda kind: {s.name for s in m.services_for(kind).all()}
    check(names("residential") == {"Ceiling fan install", "Ceiling box replace"}, "a residential quote's Services: residential ones and those for both")
    check(names("commercial") == {"Ceiling high bay install", "Ceiling box replace"}, "a commercial quote's Services: commercial ones and those for both")
    for kind, other in (("residential", "Ceiling high bay install"), ("commercial", "Ceiling fan install")):
        q = db.session.get(m.Quote, quotes[kind][0])
        groups = m.build_missing_quote_groups(q)
        offered = {s.name for g in groups for s in g["suggested_services"] + g["other_services"]}
        check(groups and other not in offered and "Ceiling box replace" in offered, "Needs a price on a %s quote never offers %s" % (kind, other))

# the quote page's searches
for kind, other in (("residential", "high bay"), ("commercial", "fan install")):
    found = owner.get("/quoting/pricing/find.json?q=ceiling&services=1&market=" + kind).get_json()["results"]
    check(found and not any(other in r["name"] for r in found), "searching Services on a %s quote never finds a %s one" % (kind, other))
page = owner.get("/quoting/generate/%d" % ids["job"]).get_data(as_text=True)
check("market=" in page, "the quote page's searches say which kind of quote it is")
check(len(owner.get("/quoting/pricing/find.json?q=ceiling&services=1").get_json()["results"]) == 3, "without a quote's kind every Service is found")

# adding a Service of the other kind is refused; the right kind is added
r = owner.post("/quotes/options/%d/add-service" % quotes["residential"][1], data=dict(CSRF, service_id="s%d" % ids["shop"], quantity="1"))
with app.app_context():
    check(len(db.session.get(m.QuoteOption, quotes["residential"][1]).lines) == 1, "a commercial Service can't be added to a residential quote")
owner.post("/quotes/options/%d/add-service" % quotes["commercial"][1], data=dict(CSRF, service_id="s%d" % ids["shop"], quantity="1"))
with app.app_context():
    check(len(db.session.get(m.QuoteOption, quotes["commercial"][1]).lines) == 2, "and is added to a commercial one")

# Caden only hears of the quote's own Services
with app.app_context():
    told = []

    class FakeResponses:
        def create(self, **kw):
            told.append(kw.get("input") or "")
            raise RuntimeError("stop here")

    class FakeClient:
        responses = FakeResponses()

    q = db.session.get(m.Quote, quotes["residential"][0])
    saved = m.OpenAI, m.ask_quote_model
    m.OpenAI = lambda *a, **k: FakeClient()
    m.ask_quote_model = lambda client, **kw: told.append([kw.get("input"), kw.get("instructions")]) or (_ for _ in ()).throw(RuntimeError("stop here"))
    try:
        m.build_ai_quote_response(q.job, q)
    except Exception:  # noqa: BLE001
        pass
    finally:
        m.OpenAI, m.ask_quote_model = saved
    said = json.dumps(told)
    check(told and "Ceiling fan install" in said and "Ceiling high bay install" not in said, "Caden is shown only the residential quote's Services")

# the Service form's toggles
edit = owner.get("/quoting/services/%d/edit" % ids["either"]).get_data(as_text=True)
check('name="market_residential"' in edit and 'name="market_commercial"' in edit and edit.count("checked") >= 2, "the Service form has both toggles at the top, on for both")


def save(**marks):
    with app.app_context():
        svc = db.session.get(m.Service, ids["either"])
        form = {"name": svc.name, "category": svc.category, "description": "", "example_quantity": "1 box", "estimated_labor_hours": "1",
                "item_name[]": [""], "item_quantity[]": [""], "item_unit[]": ["ea"], "item_price[]": [""], "item_notes[]": [""],
                "item_cooper_part_number[]": [""], "item_price_id[]": [""], "markets_sent": "1"}
    form.update(marks)
    return owner.post("/quoting/services/%d/edit" % ids["either"], data=dict(CSRF, **form))


save(market_commercial="1")
with app.app_context():
    check(db.session.get(m.Service, ids["either"]).markets == "commercial", "Commercial alone: a commercial Service")
save(market_commercial="1", market_residential="1")
with app.app_context():
    check(db.session.get(m.Service, ids["either"]).markets == "both", "both toggles: both")
r = save()
with app.app_context():
    check(db.session.get(m.Service, ids["either"]).markets == "both" and "Pick Residential, Commercial or both" in r.get_data(as_text=True),
          "neither: nothing is saved and the form says to pick one")
lib = owner.get("/quoting/services?market=commercial").get_data(as_text=True)
check("Ceiling high bay install" in lib and "Ceiling fan install" not in lib and "market-badge" not in lib, "the Service library filters by Residential / Commercial (the tab says which; no bubble on each card)")
done()
