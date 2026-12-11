"""1.84.1 (the user, Dec 11, 2026: "when i click save changes on a service it saves for over 15 minuets ... its when i change the materials
labor time ... it should take 1 second"). Saving a Service must never read the other Services that use the same Pricing Sheet items: every
item used to load all its Service links (and each link its Service part) whenever it was loaded."""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in  # noqa: E402
from sqlalchemy import event  # noqa: E402

m = make_site()
app, db = m.app, m.db
owner = sign_in(m)

with app.app_context():
    items = [m.PriceItem(name="Part %d" % i, lookup_key="part %d" % i, category="General", unit="ea", price=2, labor_hours_per_unit=0.1, active=True)
             for i in range(20)]
    db.session.add_all(items); db.session.flush()
    for s in range(120):                                  # 120 Services sharing the same 20 parts
        svc = m.Service(name="Service %d" % s, category="X", example_quantity="1", estimated_labor_hours=2)
        for p, it in enumerate(items):
            line = m.ServiceItem(name=it.name, quantity=1, unit="ea", unit_price=2, position=p)
            line.pricing_link = m.ServiceItemPricingLink(price_item=it)
            svc.items.append(line)
        db.session.add(svc)
    db.session.commit()
    items_ids = [i.id for i in items]
    svc = m.Service.query.filter_by(name="Service 0").first()
    sid = svc.id
    data = dict(CSRF, name=svc.name, category="X", example_quantity="1", estimated_labor_hours="2", labor_sent="1")
    data["item_name[]"] = [i.current_name for i in svc.items]
    data["item_quantity[]"] = ["1"] * 20; data["item_unit[]"] = ["ea"] * 20; data["item_price[]"] = ["2"] * 20
    data["item_price_id[]"] = [str(i.catalog_item.id) for i in svc.items]
    data["item_cooper_part_number[]"] = [""] * 20; data["item_notes[]"] = [""] * 20
    data["item_labor[]"] = ["0.25"] * 20                  # every part's labor time changed
    total_links = m.ServiceItemPricingLink.query.count()

seen = []
with app.app_context():
    listener = lambda conn, cur, stmt, *a: seen.append(stmt)  # noqa: E731
    event.listen(db.engine, "before_cursor_execute", listener)
started = time.time()
r = owner.post("/quoting/services/%d/edit" % sid, data=data)
took = time.time() - started
with app.app_context():
    event.remove(db.engine, "before_cursor_execute", listener)
check(r.status_code == 302, "the Service saves")
wide = [s for s in seen if s.lstrip().upper().startswith("SELECT") and s.count("?") > 60]
check(not wide, "saving never reads other Services or their parts (%d wide reads)" % len(wide))
check(len(seen) < 160, "a save of 20 parts is a few queries a part, whatever else uses them (%d)" % len(seen))
check(took < 3, "and it takes about a second at most (%.2f s)" % took)
with app.app_context():
    check(all(db.session.get(m.PriceItem, i.id).labor_hours_per_unit == 0.25 for i in m.PriceItem.query.all()), "every part's new labor time is kept")
    check(m.ServiceItemPricingLink.query.count() == total_links, "and no Service lost a link")
    check(abs(db.session.get(m.Service, sid).calculated_labor_hours - 5) < 1e-9, "the Service's calculated time follows (20 × 0.25)")
    other = m.Service.query.filter_by(name="Service 7").first()
    check(len(other.items) == 20 and all(i.catalog_item for i in other.items), "the other Services keep their parts")
with app.app_context():
    from sqlalchemy import inspect
    item = db.session.get(m.PriceItem, items_ids[0])
    check("service_links" not in inspect(item).dict, "loading a Pricing Sheet item never loads every Service part that uses it")
page = owner.get("/quoting/pricing?q=Part 3").get_data(as_text=True)
check("Service 0" in page and "Service 119" in page, "the Pricing Sheet still lists the Services that use an item")
done()
