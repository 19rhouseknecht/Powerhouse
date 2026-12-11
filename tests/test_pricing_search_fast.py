"""1.79.1 (the user, Dec 11, 2026: "if i enter a duplicate item name on the pricing sheet it finds it in 3 seconds. yet if i try to search a
name it takes 5 mins. searching an item needs to take 2 seconds"): the Pricing Sheet's search is counted, sorted and paged by the database,
and only the page's rows are loaded, however many items Cooper's catalog put on the sheet."""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import check, done, make_site, sign_in  # noqa: E402
from sqlalchemy import event  # noqa: E402

m = make_site()
app, db = m.app, m.db
owner = sign_in(m)
N = 20000
with app.app_context():
    rows = [dict(name=f"Copper wire THHN {i} ft #12 black", lookup_key=f"catalog wire {i}", category=m.UNCONFIRMED, unit="ft", price=0.5 + i % 7,
                 active=True, notes="Cooper: Wire", specs_json='{"Spec": "' + "x" * 2000 + '"}', cooper_part_number=f"CP-{i}") for i in range(N)]
    db.session.execute(m.PriceItem.__table__.insert(), rows)
    mine = m.PriceItem(name="THHN black wire #12 (our stock)", lookup_key="thhn black wire 12 our stock", category="Wire", unit="ft", price=0.42)
    mine.supplier_parts.append(m.SupplierPartNumber(supplier="Graybar", part_number="GB-77812"))
    other = m.PriceItem(name="200A meter base", lookup_key="200a meter base", category="Meters", unit="ea", price=150)
    db.session.add_all([mine, other]); db.session.commit()
    mine_id = mine.id

loaded = []
event.listen(m.PriceItem, "load", lambda target, context: loaded.append(target.id))
t = time.time()
page = owner.get("/quoting/pricing?q=thhn").get_data(as_text=True)
took = time.time() - t
check(took < 2, "a search of %d items answers in under 2 seconds (%.2f s)" % (N + 2, took))
check(len(loaded) <= m.PRICING_PAGE_SIZE + 5, "only the page's rows are loaded (%d), never every match" % len(loaded))
check(page.index("THHN black wire #12 (our stock)") < page.index("Copper wire THHN 0 ft"), "your own items come before Cooper's catalog")
check("200A meter base" not in page, "an item that doesn't match is left out")
check("{:,}".format(N + 1) in page, "the count says how many matched")

page = owner.get("/quoting/pricing?q=black+thhn+stock").get_data(as_text=True)
check("THHN black wire #12 (our stock)" in page and "Copper wire THHN 1 ft" not in page, "every word typed must match, in any order")
check("THHN black wire" in owner.get("/quoting/pricing?q=GB-77812").get_data(as_text=True), "a supplier's part number finds it")
check("THHN black wire" in owner.get("/quoting/pricing?q=graybar").get_data(as_text=True), "and so does the supplier's name")
check("Copper wire THHN 4321 ft" in owner.get("/quoting/pricing?q=CP-4321").get_data(as_text=True), "and Cooper's part number")

page2 = owner.get("/quoting/pricing?q=thhn&page=2").get_data(as_text=True)
check("THHN black wire #12 (our stock)" not in page2 and "Copper wire THHN" in page2, "page 2 carries on")
page = owner.get("/quoting/pricing").get_data(as_text=True)
check("200A meter base" in page and "Copper wire THHN" not in page, "with no search, Cooper's catalog stays out of the way as before")
page = owner.get("/quoting/pricing?sort=price&direction=desc").get_data(as_text=True)
check(page.index("200A meter base") < page.index("THHN black wire"), "sorting by price, high first, is done by the database")
for sort in ("name", "category", "supplier", "unit", "price", "labor", "usage"):
    r = owner.get("/quoting/pricing?q=wire&sort=%s&direction=desc" % sort)
    check(r.status_code == 200, "sorting a search by %s works" % sort)
r = owner.get("/quoting/pricing?duplicates=1&category=Meters")
check(r.status_code == 200, "Review duplicates still works")

# a page slower than SLOW_SECONDS is written down with what else was running, and listed under Bug Reports
check(m.slow_pages() == [], "a fast page is not written down")
m.SLOW_SECONDS = 0
owner.get("/quoting/pricing?q=thhn")
m.SLOW_SECONDS = 2.0
slow = m.slow_pages()
check(len(slow) >= 1 and slow[0]["path"] == "/quoting/pricing?q=thhn" and slow[0]["user"] == "owner" and "also_running" in slow[0],
      "a slow page is written down: which page, how long, who, what else was running")
page = owner.get("/settings/bug-reports").get_data(as_text=True)
check('id="slow-pages"' in page and "/quoting/pricing?q=thhn" in page, "and listed on Bug Reports under Slow pages")
done()
