"""1.81.0 (the user, Dec 11, 2026): "when adding items in a service on the services page, if they dont exist in the pricing sheet they should
be added, that is like the only spot where a manual enry can just be added straight to the pricing sheet"."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in  # noqa: E402

m = make_site()
app, db = m.app, m.db
owner = sign_in(m)

with app.app_context():
    meter = m.PriceItem(name="200A meter base", lookup_key="200a meter base", category="Meters", unit="ea", price=150)
    catalog = m.PriceItem(name="Propane regulator 2-stage", lookup_key="propane regulator 2 stage", category=m.UNCONFIRMED, unit="ea", price=60,
                          notes="Cooper: Gas")
    db.session.add_all([meter, catalog]); db.session.commit()
    meter_id, catalog_id = meter.id, catalog.id


def post(url, rows, name="Tank install"):
    data = dict(CSRF, name=name, category="Generators", example_quantity="1 tank", estimated_labor_hours="4")
    data["item_name[]"] = [r[0] for r in rows]
    data["item_quantity[]"] = [r[1] for r in rows]
    data["item_unit[]"] = [r[2] for r in rows]
    data["item_price[]"] = [r[3] for r in rows]
    data["item_price_id[]"] = [r[4] for r in rows]
    data["item_cooper_part_number[]"] = ["" for _ in rows]
    data["item_notes[]"] = ["" for _ in rows]
    return owner.post(url, data=data, follow_redirects=True)


r = post("/quoting/services/new", [("Concrete tank pad 3x5", "1", "ea", "185.50", ""), ("200A meter base", "1", "ea", "150", str(meter_id)),
                                   ("Propane regulator 2-stage", "2", "ea", "64", ""), ("Gas sealant", "1", "ea", "", "")])
page = r.get_data(as_text=True)
with app.app_context():
    pad = m.PriceItem.query.filter_by(name="Concrete tank pad 3x5").first()
    check(pad is not None and pad.active and pad.price == 185.5 and pad.category == "General" and pad.unit == "ea",
          "a part typed on a Service that isn't on the Pricing Sheet is added to it, with the price typed")
    check("Added from the Service Tank install" in pad.notes, "and the sheet says where it came from")
    service = m.Service.query.filter_by(name="Tank install").first()
    linked = {i.current_name: i for i in service.items}
    check(set(linked) == {"Concrete tank pad 3x5", "200A meter base", "Propane regulator 2-stage", "Gas sealant"}, "every part is on the Service")
    check(linked["Concrete tank pad 3x5"].unit_price == 185.5, "the Service's line carries its price")
    check(m.PriceItem.query.filter_by(name="200A meter base").count() == 1, "a part picked from the sheet is never added twice")
    reg = db.session.get(m.PriceItem, catalog_id)
    check(reg.category != m.UNCONFIRMED and reg.price == 64 and m.PriceItem.query.filter_by(name="Propane regulator 2-stage").count() == 1,
          "a part matching one of Cooper's unconfirmed catalog items confirms that item instead of adding another")
    sealant = m.PriceItem.query.filter_by(name="Gas sealant").first()
    check(sealant is not None and sealant.price == 0, "a part typed without a price is added at $0")
check("Added to the Pricing Sheet: Concrete tank pad 3x5 at $185.50; Gas sealant (no price yet" in page, "the page says what was added to the Pricing Sheet")
check("Confirmed on the Pricing Sheet (from Cooper" in page and "Propane regulator 2-stage" in page, "and what was confirmed there")

# a row renamed from a picked item, with the old item's price still in the box, never passes that price to the new item
with app.app_context():
    service_id = m.Service.query.filter_by(name="Tank install").first().id
r = post("/quoting/services/%d/edit" % service_id, [("320A meter base", "1", "ea", "150", str(meter_id))])
with app.app_context():
    new = m.PriceItem.query.filter_by(name="320A meter base").first()
    check(new is not None and new.price == 0, "renaming a picked part keeps the old part's price off the new one")
    check(db.session.get(m.PriceItem, meter_id).price == 150 and db.session.get(m.PriceItem, meter_id).name == "200A meter base", "and the old part is untouched")
r = post("/quoting/services/%d/edit" % service_id, [("400A meter base", "1", "ea", "410", str(meter_id))])
with app.app_context():
    check(m.PriceItem.query.filter_by(name="400A meter base").first().price == 410, "a new price typed with the new name is kept")
done()
