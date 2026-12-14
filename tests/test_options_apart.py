"""1.97.0 (the user, Dec 14, 2026): "Options can never just add 1 thing as you go up ... if i say i want 6 options but when you build it each
option only adds one thing it should prompt you and say hey everything is only different by one item and offer to just reduce the number of
options so that there is at least 2 different things between them or ask you what should be done about the issue"."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in, skip_quote_setup  # noqa: E402

m = make_site()
skip_quote_setup(m)
app, db = m.app, m.db
owner = sign_in(m)
SIX = ["Economy", "Basic", "Bronze", "Silver", "Gold", "Platinum"]
EXTRAS = ["Surge protector", "Whole-home GFCI check", "Smoke detectors", "Outdoor outlet", "EV charger outlet"]

with app.app_context():
    me_id = m.User.query.filter_by(username="owner").first().id
    person = m.Client(first_name="Lee", last_name="Ray"); db.session.add(person); db.session.flush()
    job = m.Job(client=person, title="Service upgrade", job_number=990, address_line1="1 Main St", city="Sunbury", state="PA", postal_code="17801")
    db.session.add(job); db.session.flush()
    q = m.Quote(job=job, created_by_user_id=me_id, kind="residential", status="draft", option_count=6, travel_origin_snapshot="x",
                travel_destination_snapshot=job.job_address)
    db.session.add(q); db.session.flush()
    for t, tier in enumerate(SIX):
        o = m.QuoteOption(tier=tier, title=tier, bullets_json="[]", position=t); q.options.append(o)
        o.lines.append(m.QuoteOptionService(service_name="200A panel", example_quantity="1", multiplier=1, unit_price=0, position=0))
        for k, extra in enumerate(EXTRAS[:t]):                              # each option adds ONE thing over the one below
            o.lines.append(m.QuoteOptionService(service_name=extra, example_quantity="1", multiplier=1, unit_price=0, position=k + 1))
    db.session.commit()
    quote_id, job_id = q.id, job.id
    ids = {o.tier: o.id for o in q.options}

with app.app_context():
    quote = db.session.get(m.Quote, quote_id)
    opts = {o.tier: o for o in quote.options}
    check(m.option_changes(opts["Economy"], opts["Basic"]) == (1, ["+ Surge protector"]), "one item added is one change, said plainly")
    check(m.option_changes(opts["Economy"], opts["Bronze"])[0] == 2, "two items added are two")
    thin = m.options_apart(quote)
    check(len(thin) == 5 and [s["upper"].tier for s in thin] == SIX[1:], "every step of the six is only one thing apart")
    plan = [o.tier for o in m.fewer_options_plan(quote)]
    check(plan == ["Economy", "Bronze", "Platinum"], "keeping fewer: each kept option at least two things above the last, the top kept (%s)" % plan)

page = owner.get("/quoting/generate/%d" % job_id).get_data(as_text=True)
check('id="options-apart"' in page and "Every option is only one thing different from the one below it" in page, "the draft says so")
check("<strong>Basic</strong> vs Economy: + Surge protector" in page, "and what each option adds")
check("Keep 3 options: Economy, Bronze, Platinum" in page and "Removes Basic, Silver, Gold" in page, "it offers to keep fewer options")
check("Ask Caden to make them more different" in page and 'name="message" value="Every option should be at least two things different' in page,
      "or to ask Caden (a message, only when pressed)")
check("Keep them as they are" in page, "or to keep them")
with app.app_context():
    check(len(db.session.get(m.Quote, quote_id).options) == 6, "nothing changes by itself")

# swapped and more of something count once each
with app.app_context():
    quote = db.session.get(m.Quote, quote_id)
    opts = {o.tier: o for o in quote.options}
    basic = opts["Basic"]
    basic.lines[0].service_name = "225A panel"
    db.session.flush()
    count, words = m.option_changes(opts["Economy"], basic)
    check(count == 2 and words == ["200A panel → 225A panel", "+ Surge protector"], "an item swapped for another counts as one change (%s %s)" % (count, words))
    basic.lines[0].service_name = "200A panel"
    basic.lines[0].multiplier = 2
    db.session.flush()
    count, words = m.option_changes(opts["Economy"], basic)
    check(count == 2 and "200A panel ×1 → ×2" in words, "more of an item is a change too (%s)" % words)
    db.session.rollback()

# Keep them as they are: away until the options change
r = owner.post("/quotes/%d/options-apart-ok" % quote_id, data=CSRF)
check(r.status_code == 302 and 'id="options-apart"' not in owner.get("/quoting/generate/%d" % job_id).get_data(as_text=True), "Keep them as they are puts it away")
with app.app_context():
    gold = db.session.get(m.QuoteOption, ids["Gold"])
    gold.lines.append(m.QuoteOptionService(service_name="Panel labels", example_quantity="1", multiplier=1, unit_price=0, position=9))
    db.session.commit()
check('id="options-apart"' in owner.get("/quoting/generate/%d" % job_id).get_data(as_text=True), "it comes back once the options change")

# Keep fewer options
with app.app_context():
    plan_ids = [o.id for o in m.fewer_options_plan(db.session.get(m.Quote, quote_id))]
r = owner.post("/quotes/%d/fewer-options" % quote_id, data=dict(CSRF, keep=[str(i) for i in plan_ids]))
check(r.status_code == 302, "Keep these options")
with app.app_context():
    quote = db.session.get(m.Quote, quote_id)
    rows = sorted(quote.options, key=lambda o: o.position)
    check(len(rows) == len(plan_ids) and quote.option_count == len(rows), "only the kept options are left (%d)" % len(rows))
    check([o.tier for o in rows] == m.TIERS_FOR[len(rows)], "named for the new count: %s" % [o.tier for o in rows])
    check([len(o.lines) for o in rows] == sorted(len(o.lines) for o in rows) and len(rows[-1].lines) == 6, "each keeps its own lines (the top keeps all six of its own)")
    check(not m.options_apart(quote), "and each is at least two things apart now")
    check(any("kept %d options" % len(rows) in msg.content for msg in quote.messages), "Caden is told, so a rework keeps the count")
page = owner.get("/quoting/generate/%d" % job_id).get_data(as_text=True)
check('id="options-apart"' not in page, "the prompt is gone")
r = owner.post("/quotes/%d/fewer-options" % quote_id, data=dict(CSRF, keep=["99999"]))
with app.app_context():
    check(len(db.session.get(m.Quote, quote_id).options) == len(plan_ids), "an option that isn't on the quote is refused, nothing removed")

# Options two things apart, or a quote of one option, are never flagged; a sent quote neither
with app.app_context():
    quote = db.session.get(m.Quote, quote_id)
    check(m.options_apart(quote) == [], "options two things apart: nothing to say")
    quote.status = "confirmed"
    check(m.options_apart(quote) == [], "a sent quote is never flagged")
    db.session.rollback()

# Caden is told the rule when he builds
seen = {}


class FakeOpenAI:
    def __init__(self, *a, **k):
        self.responses = self

    def create(self, **kw):
        seen["instructions"] = kw.get("instructions", "")
        raise RuntimeError("stop here")


m.OpenAI = FakeOpenAI
with app.app_context():
    quote = db.session.get(m.Quote, quote_id)
    os.environ["OPENAI_API_KEY"] = "test"
    try:
        m.build_ai_quote_response(quote.job, quote)
    except Exception:  # noqa: BLE001
        pass
    finally:
        os.environ.pop("OPENAI_API_KEY", None)
check("adds or upgrades at least TWO things over the tier below it" in seen.get("instructions", ""), "Caden's prompt asks for at least two things per tier")
done()
