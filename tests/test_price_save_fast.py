"""1.54.1: saving a Pricing Sheet row (name, category, ...) stays quick however big the Cooper catalog is: the duplicate
check reads names and part numbers in two light queries, never every item with its supplier rows."""
import time
from harness import make_site, sign_in, check, done, CSRF

m = make_site()
app, db = m.app, m.db
N = 20000
with app.app_context():
    db.session.bulk_insert_mappings(m.PriceItem, [{"name": f"Catalog item {i} widget", "lookup_key": f"catalog item {i} widget",
                                                   "category": m.UNCONFIRMED if i % 10 else "Devices", "unit": "ea", "price": 1.5,
                                                   "cooper_part_number": f"CP{i}", "active": i != 7} for i in range(N)])
    db.session.commit()
    ids = [r[0] for r in db.session.query(m.PriceItem.id).order_by(m.PriceItem.id).all()]
    db.session.bulk_insert_mappings(m.SupplierPartNumber, [{"price_item_id": i, "supplier": "Graybar", "part_number": f"GB-{n}"} for n, i in enumerate(ids)])
    db.session.commit()
    first, hidden = ids[3], ids[7]
    m.fill_sheet_keys()                     # 1.82.0: rows inserted after start are indexed once (start-up does it for older rows)

    statements = []
    listen = lambda *a, **k: statements.append(1)  # noqa: E731
    from sqlalchemy import event
    event.listen(db.engine, "before_cursor_execute", listen)
    found = m.find_duplicate_price_item("catalog item 12 WIDGET", "", exclude_id=None, include_inactive=False, supplier_parts=[("Graybar", "gb 40")])
    event.remove(db.engine, "before_cursor_execute", listen)
    check(found is not None and found.id == ids[12], "the same name (any case or spacing) is a duplicate, the lowest id first")
    check(len(statements) <= 8, "and it takes a few queries, not one per item (%d)" % len(statements))
    check(m.find_duplicate_price_item("nothing like it", "cp15").id == ids[15], "the same Cooper part number is a duplicate")
    check(m.find_duplicate_price_item("nothing like it", "", supplier_parts=[("graybar", "GB-30")]).id == ids[30], "the same supplier part number is a duplicate")
    check(m.find_duplicate_price_item("nothing like it", "", supplier_parts=[("Cooper Electric", "GB-30")]) is None, "a different supplier is not")
    check(m.find_duplicate_price_item("catalog item 3 widget", "CP3", exclude_id=first) is None, "the row being edited never matches itself")
    check(m.find_duplicate_price_item("catalog item 7 widget", include_inactive=False) is None
          and m.find_duplicate_price_item("catalog item 7 widget").id == hidden, "hidden rows count only when asked")

owner = sign_in(m, "owner", admin=True)
started = time.time()
r = owner.post(f"/quoting/pricing/{first}/edit", data=dict(CSRF, name="Renamed widget", category="Panels", unit="ea", price="2",
               labor_hours_per_unit="0", **{"supplier_name[]": "Graybar", "supplier_part_number[]": "GB-3"}), headers={"X-Requested-With": "fetch"})
took = time.time() - started
with app.app_context():
    item = db.session.get(m.PriceItem, first)
    check(r.status_code == 200 and r.get_json()["ok"] and item.name == "Renamed widget" and item.category == "Panels", "a rename and a new category save")
check(took < 3, "in well under a few seconds with %d items (%.2f s)" % (N, took))
r = owner.post(f"/quoting/pricing/{first}/edit", data=dict(CSRF, name="Catalog item 12 widget", category="Panels", unit="ea", price="2",
               labor_hours_per_unit="0"), headers={"X-Requested-With": "fetch"})
check(r.status_code == 400 and "matches existing item" in r.get_json()["error"], "renaming onto another item's name is still refused")
# sizes with fraction characters are different items ("1 ¼” PVC 90" is not "1" PVC 90")
with app.app_context():
    db.session.add(m.PriceItem(name="1 ¼” PVC 90", lookup_key="1 ¼” pvc 90", category="Conduit", unit="ea", price=3.1))
    other = m.PriceItem(name="1 in PVC 90 elbow", lookup_key="1 in pvc 90 elbow", category="Conduit", unit="ea", price=2.2)
    db.session.add(other); db.session.commit()
    other_id = other.id
    check(m.find_duplicate_price_item('1" PVC 90', include_inactive=False) is None, "1\" PVC 90 is not a duplicate of 1 ¼” PVC 90")
    check(m.find_duplicate_price_item("1-1/4 PVC 90").name == "1 ¼” PVC 90", "while 1-1/4 PVC 90 still is")
r = owner.post(f"/quoting/pricing/{other_id}/edit", data=dict(CSRF, name='1" PVC 90', category="Conduit", unit="ea", price="2.2",
               labor_hours_per_unit="0"), headers={"X-Requested-With": "fetch"})
check(r.status_code == 200 and r.get_json()["ok"], "and renaming an item to 1\" PVC 90 saves (%s)" % r.get_json().get("error"))
done()
