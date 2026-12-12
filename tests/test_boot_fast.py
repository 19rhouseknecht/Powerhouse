"""1.86.0 (the user, Dec 11, 2026: "in generate quote and i start typing to search why does it take 2 mins to start showing results",
"when i click use this it should be instant it shouldnt be loading for 2 mins"): every start of the site read EVERY Pricing Sheet item with a
Cooper part number (and its specs), every job, every draft's lines and every Service part, to fix up the few that needed it: about 1 GB and
many seconds per worker once Cooper's catalog was on the sheet, so pages waited while workers started again. A start now reads only the rows
that still need fixing, and still fixes them."""
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import check, done, make_site  # noqa: E402

m = make_site()
app, db = m.app, m.db
site = os.path.dirname(os.path.abspath(m.__file__))

with app.app_context():
    rows = [dict(name="Breaker %d" % i, lookup_key="breaker-%d" % i, unit="ea", price=5, category="General", active=True,
                 specs_json=json.dumps({"Spec": "x" * 200}), cooper_part_number="QO1%05d" % i, labor_hours_per_unit=0.2) for i in range(3000)]
    db.session.execute(m.PriceItem.__table__.insert(), rows); db.session.commit()
    db.session.execute(m.SupplierPartNumber.__table__.insert(), [dict(price_item_id=item_id, supplier="Cooper Electric", part_number=part, created_at=__import__("datetime").datetime(2026, 1, 1))
                                                                 for item_id, part in db.session.query(m.PriceItem.id, m.PriceItem.cooper_part_number).filter(m.PriceItem.name.like("Breaker %"))])
    db.session.commit()
    m.fill_sheet_keys(); db.session.commit()
    # rows a start still has to fix
    lonely = m.PriceItem(name="Lonely part", lookup_key="lonely-part", unit="ea", price=1, cooper_part_number="LONE-123"); db.session.add(lonely)
    person = m.Client(first_name="A", last_name="B"); db.session.add(person); db.session.flush()
    job = m.Job(client=person, title="No number", address_line1="1 Main", city="Sunbury", state="PA", postal_code="17801"); db.session.add(job); db.session.flush()
    db.session.execute(db.text("UPDATE job SET job_number = NULL WHERE id = :i"), {"i": job.id})
    quote = m.Quote(job=job, status="draft", option_count=1, travel_origin_snapshot="", travel_destination_snapshot=""); db.session.add(quote); db.session.flush()
    option = m.QuoteOption(tier="Recommended", title="x", bullets_json="[]", position=0); quote.options.append(option)
    priced = m.PriceItem(name="Old line part", lookup_key="old-line-part", unit="ea", price=12, labor_hours_per_unit=1); db.session.add(priced); db.session.flush()
    line = m.QuoteOptionService(service_name="Old line part", example_quantity="1 ea", multiplier=1, unit_price=0, price_item_id=priced.id, position=0)
    option.lines.append(line); db.session.flush()
    db.session.execute(db.text("UPDATE quote_option_service SET material_unit_price = NULL WHERE id = :i"), {"i": line.id})
    service = m.Service(name="Bridge service", category="General"); db.session.add(service); db.session.flush()
    part = m.ServiceItem(service=service, name="Unlinked wire", quantity=1, unit="ft", unit_price=2); db.session.add(part); db.session.flush()
    if part.pricing_link is not None:
        db.session.delete(part.pricing_link)
    db.session.commit()
    ids = dict(lonely=lonely.id, job=job.id, line=line.id, part=part.id)

probe = r"""
import json, sys
from sqlalchemy import event
from sqlalchemy.orm import Mapper
loaded = {}
event.listen(Mapper, "load", lambda target, context: loaded.__setitem__(type(target).__name__, loaded.get(type(target).__name__, 0) + 1))
import app
print(json.dumps(loaded))
"""
out = subprocess.run([sys.executable, "-c", probe], cwd=site, capture_output=True, text=True, timeout=600)
loaded = json.loads(out.stdout.strip().splitlines()[-1]) if out.returncode == 0 else {}
check(out.returncode == 0, "the site starts" + ("" if out.returncode == 0 else ": " + out.stderr[-400:]))
check(loaded.get("PriceItem", 0) < 50, "a start reads only the Pricing Sheet items still missing their Cooper number row, never all 3000 (%s read)" % loaded.get("PriceItem", 0))
check(loaded.get("SupplierPartNumber", 0) < 50, "nor every item's part numbers (%s read)" % loaded.get("SupplierPartNumber", 0))

with app.app_context():
    db.session.expire_all()
    lonely = db.session.get(m.PriceItem, ids["lonely"])
    check(any(p.part_number == "LONE-123" and "cooper" in p.supplier.lower() for p in lonely.supplier_parts), "an item still missing its Cooper row gets it")
    check(db.session.get(m.Job, ids["job"]).job_number is not None, "a job without a number gets one")
    check(db.session.get(m.QuoteOptionService, ids["line"]).material_unit_price == 12, "a draft's line from before labor-aware lines is filled in")
    check(db.session.get(m.ServiceItem, ids["part"]).pricing_link is not None, "a Service part without a Pricing Sheet link gets one")
done()
