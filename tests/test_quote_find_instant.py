"""1.94.0 (the user, Dec 14, 2026: "when searching for pricing sheet items on generate quote where it wants me to fill it in. that search
takes half an hour for any items to appear. this needs to be instant"). The quote's Find it box (find_pricing_items) searched every item's
name, part number, category and Cooper's specs with LIKE: every search read every row of the sheet, Cooper's spec sheets included (about
1 GB live). It now searches price_item_find, a small full-text table kept by the ORM. This test measures what a search reads from the
database file, asks the database's plan that no query walks the items' rows, and checks the answers are the ones the old search gave."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import check, done, make_site, sign_in, skip  # noqa: E402
from sqlalchemy import event  # noqa: E402

m = make_site()
m.FIND_THREADS = False                      # the test fills by hand; the live site fills in the background
app, db = m.app, m.db
owner = sign_in(m)
N = 6000
SPEC = '{"Spec": "' + "x" * 6000 + '"}'     # Cooper's details: thousands of characters an item
with app.app_context():
    kind = m.find_table_kind()
    check(kind in ("fts", "plain"), "the search table is made at start (%s)" % kind)
    rows = [dict(name=f"Copper wire THHN {i} ft #12 black", lookup_key=f"catalog wire {i}", category=m.UNCONFIRMED, unit="ft", price=0.5 + i % 7,
                 active=True, notes="Cooper: Wire", specs_json=SPEC, cooper_part_number=f"CP-{i}") for i in range(N)]
    db.session.execute(m.PriceItem.__table__.insert(), rows)
    ids = [r[0] for r in db.session.query(m.PriceItem.id).all()]
    db.session.execute(m.SupplierPartNumber.__table__.insert(), [dict(price_item_id=i, supplier="Cooper Electric", part_number=f"CP-{n}",
                                                                      created_at=m.datetime.utcnow()) for n, i in enumerate(ids)])
    db.session.commit()


def find(q, extra="&cooper=1"):
    r = owner.get("/quoting/pricing/find.json?q=" + q + extra)
    assert r.status_code == 200, r.status_code
    return [row for row in r.get_json()["results"] if row["kind"] != "Service"]


# Before the table is filled (the first minutes of this build on the live sheet), the search still answers, the old way
m.FIND_SYNC_GAP = 100
names = [row["name"] for row in find("thhn+5")]
check(any("THHN 5 ft" in n for n in names), "before the table is filled, a search still answers (the old way)")
m.FIND_SYNC_GAP = 2000
with app.app_context():
    check(m.find_still_to_fill() > 0, "and the table knows it is still to be filled")
    m.fill_find_rows()
    check(m.find_still_to_fill() == 0, "filled, a batch at a time")

    junction = m.PriceItem(name="Junction box NEMA 4X", lookup_key="junction box nema 4x", category="Boxes", unit="ea", price=212,
                           specs_json='{"Dimensions": "16.00 in. x 16.00 in. x 8.00 in.", "Material": "Fiberglass"}')
    shallow = m.PriceItem(name="Junction box NEMA 1", lookup_key="junction box nema 1", category="Boxes", unit="ea", price=99,
                          specs_json='{"Dimensions": "16 x 16 x 6"}')
    wide = m.PriceItem(name="Junction box 160x16x8 trough", lookup_key="junction box 160x16x8 trough", category="Boxes", unit="ea", price=99)
    enclosure = m.PriceItem(name="Enclosure 12x12x6 steel", lookup_key="enclosure 12x12x6 steel", category="Boxes", unit="ea", price=80)
    mine = m.PriceItem(name="THHN black wire #12 (our stock)", lookup_key="thhn black wire 12 our stock", category="Wire", unit="ft", price=0.42)
    mine.supplier_parts.append(m.SupplierPartNumber(supplier="Graybar", part_number="GB-77812"))
    meter = m.PriceItem(name="200A meter base", lookup_key="200a meter base", category="Meters", unit="ea", price=150, specs_json=SPEC,
                        cooper_part_number="U5934-XL-200")
    gone = m.PriceItem(name="Old THHN spool", lookup_key="old thhn spool", category="Wire", unit="ft", price=1, active=False)
    db.session.add_all([junction, shallow, wide, enclosure, mine, meter, gone]); db.session.commit()
    mine_id, meter_id, junction_id = mine.id, meter.id, junction.id
    path = db.engine.url.database
    engine = db.engine

size = os.path.getsize(path)
statements = []


def keep(conn, cursor, statement, params, context, many):
    statements.append((statement, params))


def read_bytes():
    with open("/proc/self/io") as f:
        return int([line for line in f if line.startswith("rchar")][0].split()[1])


ADDRESSES = ["thhn", "black+thhn+stock", "GB-77812", "gb77812", "CP-4321", "cp4321", "U5934XL200", "16x16x8+box", "16+x+16+x+8",
             "enclosures", "copper+wire+12", "nothing+like+it", "zz", "thhn&items=1", "thhn&cooper=0"]
event.listen(engine, "before_cursor_execute", keep)
can_measure = os.path.exists("/proc/self/io")
for address in ADDRESSES:
    statements.clear()
    before = read_bytes() if can_measure else 0
    r = owner.get("/quoting/pricing/find.json?q=" + address + ("" if "&" in address else "&cooper=1"))
    after = read_bytes() if can_measure else 0
    check(r.status_code == 200, "Find it: %s answers" % address)
    if can_measure:
        check(after - before < size / 4, "Find it: %s reads %.1f MB of a %.1f MB sheet, never the whole of it" % (address, (after - before) / 1e6, size / 1e6))
    walks = []
    with app.app_context():
        for statement, params in statements:
            if not statement.lstrip().upper().startswith("SELECT"):
                continue
            if isinstance(params, dict) or not isinstance(params, (tuple, list)):
                continue
            plan = db.session.connection().exec_driver_sql("EXPLAIN QUERY PLAN " + statement, tuple(params or ())).fetchall()
            for row in plan:
                detail = row[-1]
                if detail.startswith("SCAN") and "COVERING INDEX" not in detail and detail.split()[1:2] in (["price_item"], ["supplier_part_number"]):
                    walks.append(detail)
    check(not walks, "Find it: %s never walks the items' rows (%s)" % (address, walks))
event.remove(engine, "before_cursor_execute", keep)
if not can_measure:
    skip("bytes read: /proc/self/io is not on this machine")

# The answers are the ones the old search gave
names = [row["name"] for row in find("thhn")]
check(names and names[0] == "THHN black wire #12 (our stock)", "a confirmed item comes before Cooper's catalog")
check("Old THHN spool" not in names, "an item that isn't active is left out")
check(len(names) == 20, "twenty at most")
names = [row["name"] for row in find("black+thhn+stock")]
check(names == ["THHN black wire #12 (our stock)"], "every word typed must match, in any order")
check([row["name"] for row in find("GB-77812")][:1] == ["THHN black wire #12 (our stock)"], "a supplier's part number finds it")
check([row["name"] for row in find("gb77812")][:1] == ["THHN black wire #12 (our stock)"], "with or without the dash")
check([row["name"] for row in find("CP-4321")][:1] == ["Copper wire THHN 4321 ft #12 black"], "Cooper's part number, exact one first")
check([row["name"] for row in find("cp4321")][:1] == ["Copper wire THHN 4321 ft #12 black"], "Cooper's part number without its dash")
check([row["name"] for row in find("U5934XL200")][:1] == ["200A meter base"], "a part number typed without dashes")
names = [row["name"] for row in find("16x16x8+box")]
check(names == ["Junction box NEMA 4X"], "a size in Cooper's specs (16.00 in. x 16.00 in. x 8.00 in.), never 16x16x6 or 160x16x8: %s" % names)
check([row["name"] for row in find("16+x+16+x+8")] == ["Junction box NEMA 4X"], "the size typed with spaces")
check("Enclosure 12x12x6 steel" in [row["name"] for row in find("enclosures")], "a plural finds the item")
check(find("nothing+like+it") == [], "nothing matching, nothing shown")
names = [row["name"] for row in find("copper+wire+fiberglass")]
check(names and "Copper wire" in names[0], "no item holds every word: the ones holding the most of them")
check([row["name"] for row in find("meter+base")][:1] == ["200A meter base"], "an exact-ish name comes first")
check(all(row["kind"] == "Pricing Sheet" for row in find("thhn", "")), "without cooper=1, Cooper's Unconfirmed catalog stays out")
first = find("200a+meter+base")[0]
check(first["id"] == str(meter_id) and first["part"] == "U5934-XL-200" and first["price"] == 150 and first["unit"] == "ea", "a row carries its price, unit and part")

# Kept as it is saved
with app.app_context():
    item = db.session.get(m.PriceItem, meter_id)
    item.name = "320A meter socket"
    db.session.commit()
check([row["name"] for row in find("meter+socket")][:1] == ["320A meter socket"], "a renamed item is found by its new name at once")
check(find("200a+meter+base") == [] or find("200a+meter+base")[0]["name"] != "200A meter base", "and not by its old one")
with app.app_context():
    db.session.add(m.SupplierPartNumber(price_item_id=meter_id, supplier="Rexel", part_number="RX-55120"))
    db.session.commit()
check([row["name"] for row in find("RX-55120")][:1] == ["320A meter socket"], "a supplier part number added is found at once")
with app.app_context():
    db.session.get(m.PriceItem, junction_id).active = False
    db.session.commit()
check(find("16x16x8") == [], "an item taken off the sheet is gone at once")
with app.app_context():
    fresh = m.PriceItem(name="Surge protector whole home", lookup_key="surge protector whole home", category="Surge", unit="ea", price=300)
    db.session.add(fresh); db.session.commit()
    catalog = db.session.query(m.PriceItem).filter_by(name="Copper wire THHN 77 ft #12 black").one()
    catalog.category = "Wire"
    db.session.commit()
check([row["name"] for row in find("surge+protector")][:1] == ["Surge protector whole home"], "a new item is found at once")
check("Copper wire THHN 77 ft #12 black" in [row["name"] for row in find("thhn+77", "")], "a confirmed Cooper item shows without cooper=1 at once")
with app.app_context():
    db.session.delete(db.session.get(m.PriceItem, mine_id)); db.session.commit()
check("THHN black wire #12 (our stock)" not in [row["name"] for row in find("thhn")], "a deleted item is gone")

# Rows the hook never saw: a bulk insert, and an item changed while an older build ran
with app.app_context():
    db.session.execute(m.PriceItem.__table__.insert(), [dict(name="Ground rod 8 ft copper bonded", lookup_key="ground rod 8 ft", category="Grounding",
                                                             unit="ea", price=22, active=True, notes="")])
    db.session.commit()
check([row["name"] for row in find("ground+rod")][:1] == ["Ground rod 8 ft copper bonded"], "an item added without the ORM is filled by the next search")
with app.app_context():
    since = m.datetime.utcnow() - m.timedelta(seconds=5)
    db.session.execute(m.text("UPDATE price_item SET name = 'Ground rod 10 ft', updated_at = :now WHERE name = 'Ground rod 8 ft copper bonded'"),
                       {"now": m.datetime.utcnow()})
    m._put_setting_text("price_find_stale_from", since.isoformat(timespec="seconds"))
    db.session.commit()
    m.fill_find_rows()
    check(m._setting_text("price_find_stale_from") == "", "the refresh after an older build ran finishes")
check([row["name"] for row in find("ground+rod")][:1] == ["Ground rod 10 ft"], "and an item changed then is found as it is now")

# Moving items to a category in bulk keeps the search right
with app.app_context():
    surge_id = db.session.query(m.PriceItem.id).filter_by(name="Surge protector whole home").scalar()
r = owner.post("/quoting/pricing/move-selected", data={"csrf_token": "test-token", "category": m.UNCONFIRMED, "item_ids": str(surge_id)})
check(r.status_code in (302, 303), "move to a category")
check(find("surge+protector", "") == [], "an item moved to Unconfirmed leaves the confirmed search at once")
done()
