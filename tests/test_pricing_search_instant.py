"""1.93.0 (the user, Dec 14, 2026: "searching something on the pricing sheet takes hours to load. ive brought this up before ... it should
be INSTANT"). 1.79.1 made the database count, sort and page the search, and its test timed it on a fast disk, where it was quick. On the live
sheet every item carries Cooper's whole spec sheet (about 1 GB), and each search still read every row of it twice (the count, then the page),
from PythonAnywhere's slower disk. Now the page reads only a slim index (name, part number, category, unit, price, labor) and the supplier
numbers' index, and only its 50 rows in full. This test measures what a search reads from the database file, and asks the database's own
plan that no query walks the items' rows."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import check, done, make_site, sign_in, skip  # noqa: E402
from sqlalchemy import event  # noqa: E402

m = make_site()
app, db = m.app, m.db
owner = sign_in(m)
N = 6000
SPEC = '{"Spec": "' + "x" * 6000 + '"}'          # Cooper's details: thousands of characters an item
with app.app_context():
    rows = [dict(name=f"Copper wire THHN {i} ft #12 black", lookup_key=f"catalog wire {i}", category=m.UNCONFIRMED, unit="ft", price=0.5 + i % 7,
                 active=True, notes="Cooper: Wire", specs_json=SPEC, cooper_part_number=f"CP-{i}") for i in range(N)]
    db.session.execute(m.PriceItem.__table__.insert(), rows)
    ids = [r[0] for r in db.session.query(m.PriceItem.id).all()]
    db.session.execute(m.SupplierPartNumber.__table__.insert(), [dict(price_item_id=i, supplier="Cooper Electric", part_number=f"CP-{n}",
                                                                      created_at=m.datetime.utcnow()) for n, i in enumerate(ids)])
    mine = m.PriceItem(name="THHN black wire #12 (our stock)", lookup_key="thhn black wire 12 our stock", category="Wire", unit="ft", price=0.42)
    mine.supplier_parts.append(m.SupplierPartNumber(supplier="Graybar", part_number="GB-77812"))
    other = m.PriceItem(name="200A meter base", lookup_key="200a meter base", category="Meters", unit="ea", price=150, specs_json=SPEC)
    gone = m.PriceItem(name="Old THHN spool", lookup_key="old thhn spool", category="Wire", unit="ft", price=1, active=False)
    db.session.add_all([mine, other, gone]); db.session.commit()
    m.FIND_THREADS = False         # 1.94.0: the quote search's table is filled once, in the background on the live site; filled here
    m.fill_find_rows()             # first, so its one-time read of the sheet isn't counted as this page's
    path = db.engine.url.database
    engine = db.engine
    names = {row[1] for row in db.session.execute(m.text("PRAGMA index_list(price_item)"))}
    check("ix_price_item_find" in names, "the Pricing Sheet's slim index is made at start")
    names = {row[1] for row in db.session.execute(m.text("PRAGMA index_list(supplier_part_number)"))}
    check({"ix_supplier_part_number_find", "ix_supplier_part_number_supplier"} <= names, "and the supplier numbers' indexes")

size = os.path.getsize(path)
statements = []


def keep(conn, cursor, statement, params, context, many):
    statements.append((statement, params))


def read_bytes():
    with open("/proc/self/io") as f:
        return int([line for line in f if line.startswith("rchar")][0].split()[1])


ADDRESSES = ["/quoting/pricing", "/quoting/pricing?q=thhn", "/quoting/pricing?q=black+thhn+stock", "/quoting/pricing?q=GB-77812",
             "/quoting/pricing?q=graybar", "/quoting/pricing?q=CP-4321", "/quoting/pricing?category=" + m.UNCONFIRMED + "&sort=price",
             "/quoting/pricing?q=wire&sort=price&direction=desc", "/quoting/pricing?supplier=Graybar", "/quoting/pricing?unit=ea",
             "/quoting/pricing?q=thhn&page=3", "/quoting/pricing?q=wire&sort=labor", "/quoting/pricing?q=wire&sort=unit",
             "/quoting/pricing?q=wire&sort=category"]
event.listen(engine, "before_cursor_execute", keep)
can_measure = os.path.exists("/proc/self/io")
for address in ADDRESSES:
    statements.clear()
    before = read_bytes() if can_measure else 0
    r = owner.get(address)
    after = read_bytes() if can_measure else 0
    check(r.status_code == 200, "%s opens" % address)
    if can_measure:
        check(after - before < size / 4, "%s reads %.1f MB of a %.1f MB sheet, never the whole of it" % (address, (after - before) / 1e6, size / 1e6))
    walks = []
    with app.app_context():
        for statement, params in statements:
            if "price_item" not in statement or not statement.lstrip().upper().startswith("SELECT"):
                continue
            plan = db.session.connection().exec_driver_sql("EXPLAIN QUERY PLAN " + statement, tuple(params or ())).fetchall()
            for row in plan:
                detail = row[-1]
                if detail.startswith("SCAN") and "COVERING INDEX" not in detail and detail.split()[1:2] in (["price_item"], ["supplier_part_number"]):
                    walks.append(detail)
    check(not walks, "%s never walks the items' rows (%s)" % (address, walks))
event.remove(engine, "before_cursor_execute", keep)
if not can_measure:
    skip("bytes read: /proc/self/io is not on this machine")

# What the page shows is as before
page = owner.get("/quoting/pricing?q=thhn").get_data(as_text=True)
check(page.index("THHN black wire #12 (our stock)") < page.index("Copper wire THHN 0 ft"), "your own items come before Cooper's catalog")
check("200A meter base" not in page and "Old THHN spool" not in page, "an item that doesn't match, or isn't active, is left out")
check("{:,}".format(N + 1) in page, "the count says how many matched")
page = owner.get("/quoting/pricing?q=black+thhn+stock").get_data(as_text=True)
check("THHN black wire #12 (our stock)" in page and "Copper wire THHN 1 ft" not in page, "every word typed must match, in any order")
check("THHN black wire" in owner.get("/quoting/pricing?q=GB-77812").get_data(as_text=True), "a supplier's part number finds it")
check("THHN black wire" in owner.get("/quoting/pricing?q=graybar").get_data(as_text=True), "and so does the supplier's name")
check("Copper wire THHN 4321 ft" in owner.get("/quoting/pricing?q=CP-4321").get_data(as_text=True), "and Cooper's part number")
page = owner.get("/quoting/pricing?supplier=Graybar").get_data(as_text=True)
check("THHN black wire" in page and "200A meter base" not in page, "the supplier filter")
check('value="Graybar"' in page and 'value="Cooper Electric"' in page, "the supplier list names the suppliers of active items")
page = owner.get("/quoting/pricing?sort=price&direction=desc").get_data(as_text=True)
check(page.index("200A meter base") < page.index("THHN black wire"), "sorting by price, high first")
page = owner.get("/quoting/pricing?q=thhn&sort=name").get_data(as_text=True)
first, second = page.find("Copper wire THHN 0 ft"), page.find("Copper wire THHN 1 ft")
check(0 < first < second, "a page's rows keep the order the database sorted them in")
page2 = owner.get("/quoting/pricing?q=thhn&page=2").get_data(as_text=True)
check("THHN black wire #12 (our stock)" not in page2 and "Copper wire THHN" in page2, "page 2 carries on")
check("Copper wire THHN" not in owner.get("/quoting/pricing").get_data(as_text=True), "with no search, Cooper's catalog stays out of the way")
check(owner.get("/quoting/pricing?duplicates=1&category=Meters").status_code == 200, "Review duplicates still works")
done()
