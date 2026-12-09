"""1.63.1 — An option's total follows its lines after a quote is reopened (the user, Dec 9, 2026: "when i reopen a quote in the auto
quoter and change some labor hour info the final number for that option doesnt change"). The saved quote's editor used to keep
every option's price box as a typed price, even unchanged, which froze the total for good. Now a typed price is kept only when it
differs from the lines, and only while the lines still add up to what they did then."""
import os

import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in  # noqa: E402

m = make_site()
app, db = m.app, m.db
owner = sign_in(m)
with app.app_context():
    person = m.Client(first_name="Pat", last_name="Lee"); db.session.add(person); db.session.flush()
    job = m.Job(client=person, title="Lights", job_number=950, address_line1="1 Main St", city="Sunbury", state="PA", postal_code="17801")
    db.session.add(job); db.session.flush()
    admin = m.User.query.filter_by(username="owner").first()
    quote = m.Quote(job=job, created_by_user_id=admin.id, status="confirmed", option_count=1, travel_origin_snapshot="", travel_destination_snapshot="")
    db.session.add(quote); db.session.flush()
    option = m.QuoteOption(tier=m.quote_tiers(1)[0], title="Lights", bullets_json="[]"); quote.options.append(option)
    option.lines.append(m.QuoteOptionService(service_name="LED wafer", example_quantity="1 ea", multiplier=2, unit_price=150, material_unit_price=50,
                                             labor_hours_per_unit=1, labor_rate_snapshot=100, manual_priced=True, position=0))
    db.session.commit()
    ids = {"job": job.id, "quote": quote.id, "option": option.id, "line": option.lines[0].id}


def save_manual(price):
    return owner.post("/quotes/%d/manual-edit" % ids["quote"], data=dict(CSRF, quote_title="Lights", quote_introduction="",
                      **{"option_title_%d" % ids["option"]: "Lights", "option_description_%d" % ids["option"]: "",
                         "option_price_%d" % ids["option"]: price, "option_bullets_%d[]" % ids["option"]: ["New lights"]}))


def option():
    db.session.expire_all()
    return db.session.get(m.QuoteOption, ids["option"])


save_manual("300.00")
with app.app_context():
    check(option().manual_total_override is None and option().total == 300, "saving the saved quote with the price as it was keeps no typed price")
save_manual("280")
with app.app_context():
    check(option().total == 280 and option().price_typed, "a price typed on the saved quote is the option's price")
owner.post("/quotes/%d/reopen" % ids["quote"], data=CSRF)
page = owner.get("/quoting/generate/%d" % ids["job"]).get_data(as_text=True)
check("typed by hand: <b>$280.00</b>" in page and "add up to <b>$300.00</b>" in page, "the reopened draft says the price was typed, and what the lines add up to")
owner.post("/quote-options/%d/edit" % ids["option"], data=dict(CSRF, title="Lights", description="", bullets="New lights", **{
    "line_id[]": [str(ids["line"])], "line_name[]": ["LED wafer"], "line_quantity[]": ["2"], "line_material[]": ["50"], "line_labor_hours[]": ["0.5"],
    "line_source[]": [""], "line_markup[]": [""]}))
with app.app_context():
    after = round(2 * (50 + 0.5 * option().lines[0].labor_rate_snapshot), 2)
    check(abs(option().total - after) < 1e-6 and not option().price_typed, "change a line's labor and the option's total follows the lines")
page = owner.get("/quoting/generate/%d" % ids["job"]).get_data(as_text=True)
check("typed-price-note" not in page and "${:,.2f}".format(after) in page, "and the draft shows the new total")
with app.app_context():
    o = option(); o.manual_total_override = 999; o.manual_total_base = o.lines_total; db.session.commit()
owner.post("/quote-options/%d/lines-price" % ids["option"], data=CSRF)
with app.app_context():
    check(option().manual_total_override is None and abs(option().total - after) < 1e-6, "Use the lines' total drops a typed price")

# prices typed before 1.63.1 (no base): a reopened draft's goes; a sent quote's stays unless it equals the lines
with app.app_context():
    o = option(); o.manual_total_override = 175; o.manual_total_base = None
    sent = m.Quote(job_id=ids["job"], status="confirmed", option_count=2, travel_origin_snapshot="", travel_destination_snapshot="")
    db.session.add(sent); db.session.flush()
    kept = m.QuoteOption(tier="Gold", title="A", bullets_json="[]", manual_total_override=500); sent.options.append(kept)
    same = m.QuoteOption(tier="Silver", title="B", bullets_json="[]", manual_total_override=0); sent.options.append(same)
    db.session.commit(); kept_id, same_id = kept.id, same.id
    db.session.delete(db.session.get(m.CompanySetting, "typed_price_base_once")); db.session.commit()
    m.typed_price_base_once()
    check(option().manual_total_override is None and abs(option().total - after) < 1e-6, "an old typed price on a reopened draft goes: its lines lead")
    k = db.session.get(m.QuoteOption, kept_id)
    check(k.total == 500 and k.manual_total_base == 0, "an old typed price on a sent quote stays exactly as the client saw it")
    check(db.session.get(m.QuoteOption, same_id).manual_total_override is None, "one that only repeated the lines' total was never typed: dropped")
done()
