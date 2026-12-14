"""1.64.0 — The manual quote editor adds, duplicates and renames options; Platinum tops only a quote of 6 or more options; the
presentation thanks the client for the opportunity to partner with them (the user, Dec 9, 2026)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in  # noqa: E402

m = make_site()
app, db = m.app, m.db
owner = sign_in(m)

for n in range(1, 6):
    check("Platinum" not in m.quote_tiers(n), "%d option(s): Platinum is never the top tier" % n)
check(m.quote_tiers(3) == ["Economy", "Silver", "Gold"] and m.quote_tiers(6)[-1] == "Platinum", "3 options top out at Gold; 6 at Platinum")

with app.app_context():
    me = m.User.query.filter_by(username="owner").first()
    person = m.Client(first_name="Pat", last_name="Lee"); db.session.add(person); db.session.flush()
    job = m.Job(client=person, title="Panel", job_number=951, address_line1="1 Main St", city="Sunbury", state="PA", postal_code="17801")
    db.session.add(job); db.session.flush()
    quote = m.Quote(job=job, created_by_user_id=me.id, status="confirmed", option_count=2, travel_origin_snapshot="", travel_destination_snapshot="")
    db.session.add(quote); db.session.flush()
    low = m.QuoteOption(tier="Economy", title="Basic panel", bullets_json='["Panel swap"]', position=0); quote.options.append(low)
    top = m.QuoteOption(tier="Gold", title="Better panel", bullets_json='["Panel swap", "Surge protector"]', position=1); quote.options.append(top)
    line = m.QuoteOptionService(service_name="Panel", example_quantity="1 ea", multiplier=1, unit_price=900, material_unit_price=500,
                                labor_hours_per_unit=4, labor_rate_snapshot=100, manual_priced=True, position=0)
    top.lines.append(line)
    line.parts.append(m.QuoteLinePart(name="200A panel", unit="ea", quantity=1, base_quantity=1, unit_price=500))
    db.session.commit()
    ids = {"quote": quote.id, "low": low.id, "top": top.id}


def form(**extra):
    data = dict(CSRF, quote_title="Panel", quote_introduction="")
    with app.app_context():
        for o in db.session.get(m.Quote, ids["quote"]).options:
            data.update({"option_tier_%d" % o.id: o.tier, "option_title_%d" % o.id: o.title, "option_description_%d" % o.id: "",
                         "option_price_%d" % o.id: "%.2f" % o.total, "option_bullets_%d[]" % o.id: o.bullets})
    data.update(extra)
    return data


page = owner.get("/quotes/%d/manual-edit" % ids["quote"]).get_data(as_text=True)
check('name="option_tier_%d"' % ids["top"] in page and 'value="duplicate-%d"' % ids["top"] in page and 'value="add"' in page,
      "the manual editor has each option's name, Duplicate this option and Add an option")

r = owner.post("/quotes/%d/manual-edit" % ids["quote"], data=form(then="duplicate-%d" % ids["top"], **{"option_title_%d" % ids["low"]: "Plain panel"}))
with app.app_context():
    q = db.session.get(m.Quote, ids["quote"])
    opts = sorted(q.options, key=lambda o: o.position)
    copy = opts[2] if len(opts) == 3 else None
    check(r.status_code == 302 and "/manual-edit" in r.headers["Location"] and "#option-" in r.headers["Location"], "Duplicate saves and comes back to the editor at the copy")
    check(opts[0].title == "Plain panel", "the changes on the page were saved before duplicating")
    check(copy is not None and copy.tier == "Gold 2" and copy.title == "Better panel" and copy.bullets == ["Panel swap", "Surge protector"]
          and q.option_count == 3, "the copy sits above Gold, named Gold 2, with its line items")
    check(copy is not None and len(copy.lines) == 1 and len(copy.lines[0].parts) == 1 and abs(copy.total - opts[1].total) < 1e-9, "and its priced lines and parts, at the same price")
    copy_id = copy.id if copy else 0

owner.post("/quotes/%d/manual-edit" % ids["quote"], data=form(**{"option_tier_%d" % copy_id: "Platinum", "option_bullets_%d[]" % copy_id:
                                                                    ["Panel swap", "Surge protector", "Whole-home generator hookup"]}))
with app.app_context():
    c = db.session.get(m.QuoteOption, copy_id)
    check(c.tier == "Platinum" and len(c.bullets) == 3, "an option is renamed (Gold 2 → Platinum) and given another line item")

r = owner.post("/quotes/%d/manual-edit" % ids["quote"], data=form(**{"option_tier_%d" % copy_id: "gold"}))
with app.app_context():
    check(db.session.get(m.QuoteOption, copy_id).tier == "Platinum", "two options can't share a name: nothing is saved")

owner.post("/quotes/%d/manual-edit" % ids["quote"], data=form(then="add"))
with app.app_context():
    q = db.session.get(m.Quote, ids["quote"])
    opts = sorted(q.options, key=lambda o: o.position)
    check(len(opts) == 4 and opts[-1].tier == "New option" and opts[-1].bullets == [] and q.option_count == 4, "Add an option puts an empty one at the top")

page = owner.get("/quotes/%d" % ids["quote"]).get_data(as_text=True)
check("Thank you for the opportunity to partner with you." in page and "opportunity to serve" not in page and "Platinum" in page,
      "the presentation shows the new option names and thanks the client for the opportunity to partner with them")

# drafts of 2 to 5 options still on the old names get the new ones once; a sent quote keeps what the client saw
with app.app_context():
    draft = m.Quote(job_id=db.session.get(m.Quote, ids["quote"]).job_id,
                    status="draft", option_count=3, travel_origin_snapshot="", travel_destination_snapshot="")
    db.session.add(draft); db.session.flush()
    for i, t in enumerate(["Economy", "Gold", "Platinum"]):
        draft.options.append(m.QuoteOption(tier=t, title=t, bullets_json="[]", position=i))
    sent = m.Quote(job_id=draft.job_id, status="confirmed", option_count=3, travel_origin_snapshot="", travel_destination_snapshot="")
    db.session.add(sent); db.session.flush()
    for i, t in enumerate(["Economy", "Gold", "Platinum"]):
        sent.options.append(m.QuoteOption(tier=t, title=t, bullets_json="[]", position=i))
    db.session.commit(); draft_id, sent_id = draft.id, sent.id
    db.session.delete(db.session.get(m.CompanySetting, "tiers_no_platinum_top_once")); db.session.commit()
    m.tier_names_once()
    tiers = lambda qid: [o.tier for o in sorted(db.session.get(m.Quote, qid).options, key=lambda o: o.position)]
    check(tiers(draft_id) == ["Economy", "Silver", "Gold"], "a 3-option draft on the old names becomes Economy, Silver, Gold")
    check(tiers(sent_id) == ["Economy", "Gold", "Platinum"], "a sent quote keeps the names the client saw")
    check(tiers(ids["quote"])[-1] == "New option", "and names typed by hand are never reset")
done()
