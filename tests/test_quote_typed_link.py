"""1.58.3 — "Type it in" takes where to get the item (a link, or a few words): it is kept with the line's price and on the
Pricing Sheet item, so the next quote that uses the item knows where it came from."""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in  # noqa: E402

m = make_site()
app, db = m.app, m.db
owner = sign_in(m)
LINK = "https://www.homedepot.example/p/surge-protector-123"

with app.app_context():
    client = m.Client(first_name="Pat", last_name="Lee", email="pat@example.test"); db.session.add(client); db.session.flush()
    owner_id = m.User.query.filter_by(username="owner").first().id
    made = []
    for number, part in ((970, "Whole home surge protector"), (971, "Whole home surge protector"), (972, "Pole light photocell")):
        job = m.Job(client=client, title="Job %d" % number, job_number=number, address_line1="1 Main St", city="Sunbury", state="PA", postal_code="17801")
        db.session.add(job); db.session.flush()
        quote = m.Quote(job=job, status="draft", option_count=1, created_by_user_id=owner_id, travel_origin_snapshot="x",
                        travel_destination_snapshot=job.job_address)
        db.session.add(quote); db.session.flush()
        option = m.QuoteOption(tier=m.quote_tiers(1)[0], title="Scope", bullets_json="[]"); quote.options.append(option)
        option.lines.append(m.QuoteOptionService(service_name=part, example_quantity="Pricing pending", multiplier=1, unit_price=0))
        db.session.commit()
        made.append((job.id, quote.id))


def typed(job_id, quote_id, **fields):
    page = owner.get("/quoting/generate/%d" % job_id).get_data(as_text=True)
    key = re.search(r'name="key_0" value="([^"]*)"', page).group(1)
    data = dict(CSRF, typed="0", key_0=key, typed_unit_0="ea", typed_save_0="1")
    data.update({k + "_0": v for k, v in fields.items()})
    owner.post("/quotes/%d/type-missing" % quote_id, data=data)
    return page


page = typed(*made[0], typed_name="Whole home surge protector", typed_price="180", typed_link=LINK)
check('name="typed_link_0"' in page and "Where to get it" in page, "Type it in has an optional Where to get it field")
with app.app_context():
    line = db.session.get(m.Quote, made[0][1]).options[0].lines[0]
    item = m.PriceItem.query.filter_by(name="Whole home surge protector").one()
    check(line.source_url == LINK and line.source_price == 180 and line.source_at is not None, "the link is kept with the line's price and the day")
    check(item.product_url == LINK, "and on the Pricing Sheet item")
page = owner.get("/quoting/generate/%d" % made[0][0]).get_data(as_text=True)
check('href="%s"' % LINK in page and "www.homedepot.example ↗" in page, "the quote shows where it came from, as a link")

# the next quote that uses the item: the link comes with it
typed(*made[1], typed_name="Whole home surge protector", typed_price="180")
with app.app_context():
    line = db.session.get(m.Quote, made[1][1]).options[0].lines[0]
    check(line.source_url == LINK, "typed again without a link: the item's link comes with it")
    item_id = m.PriceItem.query.filter_by(name="Whole home surge protector").one().id
profile = owner.get("/quoting/pricing/%d/profile" % item_id).get_data(as_text=True)
check(LINK in profile and "Where to get it: www.homedepot.example" in profile, "the Pricing Sheet item's page shows where to get it")

# a few words instead of a link
typed(*made[2], typed_name="Pole light photocell", typed_price="22", typed_link="Graybar counter, ask for Jim")
with app.app_context():
    line = db.session.get(m.Quote, made[2][1]).options[0].lines[0]
    item = m.PriceItem.query.filter_by(name="Pole light photocell").one()
    check(line.source_note == "Graybar counter, ask for Jim" and not line.source_url, "a few words are kept as a note with the price")
    check("Where to get it: Graybar counter, ask for Jim" in item.notes and not item.product_url, "and in the item's notes")
done()
