"""1.75.0 — A generator Service changes size: 14 · 20 · 26 kW (the user, Dec 11, 2026: "if the service is generator related to be able
to change or swap materials from 14kw to 20kw to 26kw"). The parts that say a size and the generator's breaker are swapped to the new
size's Pricing Sheet items; anything not on the Pricing Sheet is kept and named."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in  # noqa: E402

m = make_site()
app, db = m.app, m.db
owner = sign_in(m)

check(m.name_kw("Kohler 20RCA home standby generator") == 20 and m.name_kw("Generator pad for 26 kW") == 26 and m.name_kw("100A 2-pole breaker") is None,
      "a part's size is read from 20RCA or 26 kW")
check(m.resize_name("Kohler 14RCA 14 kW generator", 26) == "Kohler 26RCA 26 kW generator", "the name for another size")
check(m.resize_name("70A 2-pole breaker", 20, 70, 100) == "100A 2-pole breaker" and m.resize_name("70A 2-pole breaker", 20) == "70A 2-pole breaker",
      "the generator's breaker follows the size only when it is that size's breaker")


def item(name, price, labor=0):
    row = m.PriceItem(name=name, lookup_key=m.canonical_item_name(name), price=price, labor_hours_per_unit=labor, unit="ea")
    db.session.add(row); db.session.flush()
    return row


with app.app_context():
    me_id = m.User.query.filter_by(username="owner").first().id
    g14, g20, g26 = item("Kohler 14RCA 14 kW generator", 4800, 6), item("Kohler 20RCA 20 kW generator", 6200, 6), item("Kohler 26RCA 26 kW generator", 7400, 7)
    b70, b100 = item("70A 2-pole breaker", 40), item("100A 2-pole breaker", 60)
    pad14, pad = item("Generator pad 14 kW", 150), item("Whip and fittings", 25)
    svc = m.Service(name="Kohler 14 kW generator install", category="Generators", example_quantity="1 generator", estimated_labor_hours=10)
    for pos, (row, qty) in enumerate(((g14, 1), (b70, 1), (pad14, 1), (pad, 2))):
        line = m.ServiceItem(name=row.name, quantity=qty, unit="ea", unit_price=row.price, position=pos)
        line.pricing_link = m.ServiceItemPricingLink(price_item_id=row.id)
        svc.items.append(line)
    fan = m.Service(name="Ceiling fan install", category="Fans", example_quantity="1 fan")
    db.session.add_all([svc, fan]); db.session.commit()
    ids = {"svc": svc.id, "fan": fan.id, "g20": g20.id, "g26": g26.id, "b100": b100.id}
    check(m.is_generator_service(svc) and not m.is_generator_service(fan), "a generator Service is known by parts that say a size")
    plan = m.Service(name="Generator maintenance — Gold", category="Generator maintenance"); db.session.add(plan); db.session.flush()
    check(not m.is_generator_service(plan), "a maintenance plan (no sized parts) gets no size switch")

    person = m.Client(first_name="Gen", last_name="Owner"); db.session.add(person); db.session.flush()
    job = m.Job(client=person, title="Generator", job_number=981, address_line1="1 Main St", city="Sunbury", state="PA", postal_code="17801")
    db.session.add(job); db.session.flush()
    q = m.Quote(job=job, created_by_user_id=me_id, kind="residential", status="draft", option_count=1, travel_origin_snapshot="", travel_destination_snapshot="")
    db.session.add(q); db.session.flush()
    o = m.QuoteOption(tier="Gold", title="Generator", bullets_json="[]"); q.options.append(o); db.session.flush()
    line = m.QuoteOptionService(service=svc, service_name=svc.name, example_quantity=svc.example_quantity, multiplier=1, unit_price=svc.example_total,
                                material_unit_price=svc.material_total, labor_hours_per_unit=10, labor_rate_snapshot=m.get_labor_rate(), position=0)
    o.lines.append(line); db.session.commit()
    line_id, job_id = line.id, job.id

page = owner.get("/quoting/generate/%d" % job_id).get_data(as_text=True)
check('action="/quotes/lines/%d/generator-size"' % line_id in page and "26 kW</button>" in page, "the generator line offers 14 · 20 · 26 kW")

owner.post("/quotes/lines/%d/generator-size" % line_id, data=dict(CSRF, kw="20"))
with app.app_context():
    line = db.session.get(m.QuoteOptionService, line_id)
    names = [p.name for p in line.parts]
    check(names == ["Kohler 20RCA 20 kW generator", "100A 2-pole breaker", "Generator pad 14 kW", "Whip and fittings"],
          "20 kW: the generator and its breaker swapped, the pad with no 20 kW item kept, the rest untouched")
    check(line.parts[3].quantity == 2, "quantities are kept")
    check(round(line.material_unit_price, 2) == 6200 + 60 + 150 + 50, "priced from the new parts")
    check(line.service_id == ids["svc"], "the Service itself is unchanged")
    said = line.option.quote.messages[-1].content
check("Generator pad 14 kW" in owner.get("/quoting/generate/%d" % job_id).get_data(as_text=True), "the kept part is still on the line")
with app.app_context():
    msgs = " ".join(mm.content for mm in db.session.get(m.QuoteOptionService, line_id).option.quote.messages)
    check("Not found for 20 kW" in msgs and "Generator pad 14 kW" in msgs, "and the quote says which part wasn't found")

owner.post("/quotes/lines/%d/generator-size" % line_id, data=dict(CSRF, kw="26"))
with app.app_context():
    line = db.session.get(m.QuoteOptionService, line_id)
    check(line.parts[0].name == "Kohler 26RCA 26 kW generator" and line.parts[1].name == "100A 2-pole breaker",
          "26 kW from 20: the generator swapped; no 125A breaker on the sheet, the 100A is kept")
check(owner.post("/quotes/lines/%d/generator-size" % line_id, data=dict(CSRF, kw="30")).status_code == 302, "only 14, 20 or 26")

# the service page makes a size as an option
page = owner.get("/quoting/services/%d" % ids["svc"]).get_data(as_text=True)
check("Make the 20 kW size" in page and "Make the 14 kW size" not in page, "the service page offers the other sizes")
check("Make the" not in owner.get("/quoting/services/%d" % ids["fan"]).get_data(as_text=True), "not on a Service that isn't a generator")
r = owner.post("/quoting/services/%d/generator-size" % ids["svc"], data=dict(CSRF, kw="26"))
with app.app_context():
    svc = db.session.get(m.Service, ids["svc"])
    opts = m.service_options(svc)
    check([(o.option_name, o.option_sort) for o in opts] == [("14 kW", 140), ("26 kW", 260)], "the 14 kW and 26 kW sizes, sorted by size")
    big = opts[1]
    check(big.name == "Kohler 26 kW generator install", "named for its size")
    check([i.current_name for i in big.items][:1] == ["Kohler 26RCA 26 kW generator"] and big.items[0].pricing_link.price_item_id == ids["g26"],
          "its generator is the 26 kW Pricing Sheet item")
    check([i.current_name for i in svc.items][0] == "Kohler 14RCA 14 kW generator", "the 14 kW Service is unchanged")
    big_id = big.id
check(owner.post("/quoting/services/%d/generator-size" % ids["svc"], data=dict(CSRF, kw="26")).status_code == 302, "a size it has is not made twice")
with app.app_context():
    check(len(m.service_options(db.session.get(m.Service, ids["svc"]))) == 2, "still two")

# now that the Service has a 26 kW option, the quote line's 26 kW swaps to it
owner.post("/quotes/lines/%d/generator-size" % line_id, data=dict(CSRF, kw="26"))
with app.app_context():
    line = db.session.get(m.QuoteOptionService, line_id)
    check(line.service_id == big_id and not line.parts, "with a 26 kW option the line becomes that option")

done()
