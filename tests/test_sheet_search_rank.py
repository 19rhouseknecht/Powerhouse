"""Searching the Pricing Sheet (Needs a price, the service form, a job's materials): the item whose exact name (or Cooper
part number) was typed comes first however many others share its words; names that start with it come next; an item
without a price is listed (marked, with where to set it) rather than "not found"; words in another order still find it."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import check, done, make_site, sign_in  # noqa: E402

m = make_site()
app, db = m.app, m.db
with app.app_context():
    # Cooper's catalog: hundreds of items sharing the words, alphabetically before the one wanted
    db.session.add_all([m.PriceItem(name="1 x 14/2 NM-B Romex 250ft pack %03d" % i, lookup_key="c%d" % i, unit="ea", price=1, category="Wire") for i in range(400)])
    wanted = m.PriceItem(name="14/2 NM-B Romex 250ft", lookup_key="wanted", unit="roll", price=120, category="Wire", cooper_part_number="28828222")
    unpriced = m.PriceItem(name="Leviton 5601 single pole switch", lookup_key="lev", unit="ea", price=0, category="Devices")
    db.session.add_all([wanted, unpriced]); db.session.commit()
    ids = {"wanted": wanted.id, "unpriced": unpriced.id}
owner = sign_in(m)


def ids_for(q, extra=""):
    return [r["id"] for r in owner.get("/quoting/pricing/find.json?q=%s%s" % (q, extra)).json["results"] if r.get("kind", "").startswith("Pricing Sheet")]


def first(q, extra=""):
    found = ids_for(q, extra)
    return found[0] if found else None


check(first("14/2 NM-B Romex 250ft") == str(ids["wanted"]), "typing an item's exact name puts it first, even with 400 others sharing its words")
check(first("14/2 nm-b romex 250FT") == str(ids["wanted"]), "whatever the capitals")
check(first("28828222") == str(ids["wanted"]), "its Cooper part number finds it too")
check(first("romex 250ft 14/2") == str(ids["wanted"]), "words in another order still find it first")
check(first("14/2 NM-B Romex 250ft", "&items=1&unpriced=1") == str(ids["wanted"]), "the service form's search ranks it first too")
rows = owner.get("/quoting/pricing/find.json?q=Leviton 5601").json["results"]
hit = next((r for r in rows if r["id"] == str(ids["unpriced"])), {})
check(hit.get("no_price") and hit.get("profile", "").endswith("/quoting/pricing/%d/profile" % ids["unpriced"]), "an item without a price is listed, marked, with where to set its price")
check(first("Leviton switch 5601 decora") == str(ids["unpriced"]), "when no item holds every word, the one holding the most is found")
done()
