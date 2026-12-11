"""1.74.0 — A Service's options (the user, Dec 11, 2026: "each service should have options that you should be able to swap between or
duplicate an option to a second option that would have slightly different parts. and then each option gets a sort order ir 10 20 30 so
that the auto quoter would know that one is more premium than the other")."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in  # noqa: E402

m = make_site()
app, db = m.app, m.db
owner = sign_in(m)

with app.app_context():
    me_id = m.User.query.filter_by(username="owner").first().id
    panel = m.Service(name="200A panel upgrade", category="Service Upgrades", example_quantity="1 panel", estimated_labor_hours=8)
    panel.items.append(m.ServiceItem(name="200A load center", quantity=1, unit="ea", unit_price=300, position=0))
    panel.items.append(m.ServiceItem(name="Breakers", quantity=10, unit="ea", unit_price=10, position=1))
    other = m.Service(name="Ceiling fan install", category="Fans", example_quantity="1 fan")
    db.session.add_all([panel, other]); db.session.commit()
    panel_id, other_id = panel.id, other.id
    check(panel.option_group_id is None and m.service_options(panel) == [panel], "a Service starts with no other options")

page = owner.get("/quoting/services/%d" % panel_id).get_data(as_text=True)
check('id="options"' in page and "New option from this one" in page, "the service page offers a new option")

r = owner.post("/quoting/services/%d/new-option" % panel_id, data=dict(CSRF, option_name="Premium"))
check(r.status_code == 302 and "/edit" in r.headers["Location"], "a new option opens in the editor")
with app.app_context():
    panel = db.session.get(m.Service, panel_id)
    opts = m.service_options(panel)
    check(len(opts) == 2 and opts[0].id == panel_id, "two options, the first one first")
    premium = opts[1]
    check(panel.option_group_id == panel_id and premium.option_group_id == panel_id, "both share the first Service's group")
    check(panel.option_name == "Standard" and panel.option_sort == 10, "the first option is Standard, sort 10")
    check(premium.option_name == "Premium" and premium.option_sort == 20, "the copy is Premium, sort 20")
    check(premium.name == "200A panel upgrade — Premium", "named after the service and the option")
    check([(i.name, i.quantity) for i in premium.items] == [("200A load center", 1), ("Breakers", 10)] and premium.estimated_labor_hours == 8,
          "it starts with the same parts and labor")
    premium_id = premium.id

check(owner.post("/quoting/services/%d/new-option" % panel_id, data=dict(CSRF, option_name="premium")).status_code == 302, "a taken name is refused")
with app.app_context():
    check(len(m.service_options(db.session.get(m.Service, panel_id))) == 2, "no third option made")

# change the premium option's parts and its sort through the editor
with app.app_context():
    premium = db.session.get(m.Service, premium_id)
    form = dict(CSRF, name=premium.name, category=premium.category, description="", example_quantity="1 panel", estimated_labor_hours="9",
                option_sent="1", option_name="Premium", option_sort="30")
form["item_name[]"] = ["225A load center", "Breakers", "Whole-home surge protector"]
form["item_quantity[]"] = ["1", "10", "1"]
form["item_unit[]"] = ["ea", "ea", "ea"]
form["item_price[]"] = ["450", "10", "180"]
form["item_cooper_part_number[]"] = ["", "", ""]
form["item_notes[]"] = ["", "", ""]
form["item_price_id[]"] = ["", "", ""]
r = owner.post("/quoting/services/%d/edit" % premium_id, data=form)
check(r.status_code == 302, "the option saves")
with app.app_context():
    premium = db.session.get(m.Service, premium_id)
    check(premium.option_sort == 30 and len(premium.items) == 3, "its own parts and sort order 30")
    check(len(db.session.get(m.Service, panel_id).items) == 2, "the Standard option is unchanged")
bad = dict(form, option_sort="-5")
check(owner.post("/quoting/services/%d/edit" % premium_id, data=bad).status_code == 400, "a sort below 0 is refused")
bad = dict(form, option_name="Standard")
check(owner.post("/quoting/services/%d/edit" % premium_id, data=bad).status_code == 400, "two options can't share a name")

page = owner.get("/quoting/services/%d" % premium_id).get_data(as_text=True)
check("option-tab is-current" in page and "Standard" in page and "sort 30" in page, "the page lets you swap between the options")
lib = owner.get("/quoting/services").get_data(as_text=True)
check("Premium · 30" not in lib and lib.count("options</i>") == 1, "1.79.0: the library shows the Service once, saying how many options it has")

# a plain Duplicate is still a Service of its own
owner.post("/quoting/services/%d/duplicate" % panel_id, data=CSRF)
with app.app_context():
    dup = m.Service.query.filter(m.Service.name.like("200A panel upgrade (copy%")).one()
    check(dup.option_group_id is None, "Duplicate makes a separate Service, not an option")

# Caden: told about the options, and a higher tier never gets a lower option
with app.app_context():
    told = []

    class Stop(Exception):
        pass

    person = m.Client(first_name="Pat", last_name="Lee"); db.session.add(person); db.session.flush()
    job = m.Job(client=person, title="Panel", job_number=971, address_line1="1 Main St", city="Sunbury", state="PA", postal_code="17801")
    db.session.add(job); db.session.flush()
    q = m.Quote(job=job, created_by_user_id=me_id, kind="residential", status="draft", option_count=3, travel_origin_snapshot="", travel_destination_snapshot="")
    db.session.add(q); db.session.commit()
    saved = m.OpenAI, m.ask_quote_model
    m.OpenAI = lambda *a, **k: object()
    m.ask_quote_model = lambda client, **kw: told.append(kw.get("instructions")) or (_ for _ in ()).throw(Stop())
    try:
        m.build_ai_quote_response(q.job, q)
    except Stop:
        pass
    finally:
        m.OpenAI, m.ask_quote_model = saved
    library = json.loads(told[0].split("SERVICE_LIBRARY:", 1)[1])
    rows = {r["service_id"]: r for r in library}
    check(rows[panel_id]["option_sort"] == 10 and rows[premium_id]["option_sort"] == 30 and rows[panel_id]["option_group"] == rows[premium_id]["option_group"],
          "Caden sees each option's group and sort")
    check("option_group" not in rows[other_id], "a Service without options is listed as before")
    check("more premium" in told[0], "and is told a higher sort is more premium")

    tiers = ["Economy", "Silver", "Gold"]
    plan = {"options": [{"tier": "Economy", "services": [{"service_id": premium_id, "multiplier": 1}]},
                        {"tier": "Silver", "services": [{"service_id": panel_id, "multiplier": 1}, {"service_id": other_id, "multiplier": 1}]},
                        {"tier": "Gold", "services": [{"service_id": premium_id, "multiplier": 1}]}]}
    said = m.order_service_options(plan, tiers)
    check([o["services"][0]["service_id"] for o in plan["options"]] == [premium_id, premium_id, premium_id], "Silver is raised to the option Economy used")
    check(len(said) == 1 and "Silver" in said[0], "and the change is said")
    plan = {"options": [{"tier": "Economy", "services": [{"service_id": panel_id, "multiplier": 1}]},
                        {"tier": "Gold", "services": [{"service_id": premium_id, "multiplier": 1}]}]}
    check(m.order_service_options(plan, ["Economy", "Gold"]) == [] and plan["options"][1]["services"][0]["service_id"] == premium_id, "a plan in order is left alone")

    # a quote line swaps between the options
    o = m.QuoteOption(tier="Gold", title="Panel", bullets_json="[]"); q.options.append(o); db.session.flush()
    std = db.session.get(m.Service, panel_id)
    line = m.QuoteOptionService(service=std, service_name=std.name, example_quantity=std.example_quantity, multiplier=1, unit_price=std.example_total,
                                material_unit_price=std.material_total, labor_hours_per_unit=8, labor_rate_snapshot=m.get_labor_rate(), position=0)
    o.lines.append(line); db.session.commit()
    line_id, std_total = line.id, std.material_total

with app.app_context():
    job_id = m.Quote.query.order_by(m.Quote.id.desc()).first().job_id
page = owner.get("/quoting/generate/%d" % job_id).get_data(as_text=True)
check('action="/quotes/lines/%d/option"' % line_id in page and "Premium · 30" in page, "the quote line offers the other options")
owner.post("/quotes/lines/%d/option" % line_id, data=dict(CSRF, service_id=str(premium_id)))
with app.app_context():
    line = db.session.get(m.QuoteOptionService, line_id)
    check(line.service_id == premium_id and line.service_name == "200A panel upgrade — Premium", "swapped to Premium")
    check(round(line.material_unit_price, 2) == round(line.service.material_total, 2) and len(line.service.items) == 3 and line.labor_hours_per_unit == 9, "priced from the Premium option's parts and labor")
owner.post("/quotes/lines/%d/option" % line_id, data=dict(CSRF, service_id=str(other_id)))
with app.app_context():
    check(db.session.get(m.QuoteOptionService, line_id).service_id == premium_id, "a Service outside the options is refused")

# take one out: it stays a Service of its own, nothing deleted
owner.post("/quoting/services/%d/leave-options" % premium_id, data=CSRF)
with app.app_context():
    check(db.session.get(m.Service, premium_id).option_group_id is None and db.session.get(m.Service, panel_id).option_group_id is None,
          "taken out: both are Services of their own again")
    check(m.Service.query.count() == 4, "nothing was deleted")

done()
