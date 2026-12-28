"""Generate quote: the office types how many options it wants (1 to 10) and Caden builds exactly that many, one per tier,
lowest to highest. If he answers with a different number he is sent back to fix it, and whatever still does not fit is filled
in as an option marked to finish (never more, never fewer). Quick quotes take the number too. Nothing calls OpenAI."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in, skip_quote_setup  # noqa: E402

m = make_site()
skip_quote_setup(m)
os.environ["OPENAI_API_KEY"] = "test-key-not-used"
app, db = m.app, m.db
check([len(m.quote_tiers(n)) for n in range(1, 11)] == list(range(1, 11)), "every number from 1 to 10 has its tiers")
check(m.quote_tiers(3) == ["Economy", "Silver", "Gold"] and m.quote_tiers(6) == ["Economy", "Basic", "Bronze", "Silver", "Gold", "Platinum"],
      "3 options top out at Gold, 6 at Platinum (1.64.0)")
check(m.quote_tiers(4) == ["Economy", "Bronze", "Silver", "Gold"] and m.quote_tiers(1) == ["Recommended"] and m.quote_tiers(10)[-1] == "Ultimate",
      "and the others read lowest to highest")
check(m.clean_option_count("25") == 10 and m.clean_option_count("0") == 1 and m.clean_option_count("x", None) is None, "the number is kept between 1 and 10")

with app.app_context():
    wafer = m.PriceItem(name="6in LED wafer light", lookup_key="wafer", unit="ea", price=24, labor_hours_per_unit=0.5)
    person = m.Client(first_name="Kim", last_name="Doe"); db.session.add_all([wafer, person]); db.session.flush()
    job = m.Job(client=person, title="Lights", job_number=997, description="Recessed lights.", address_line1="9 Oak Ln", city="Lititz", state="PA", postal_code="17543")
    db.session.add(job); db.session.commit(); job_id, wafer_id = job.id, wafer.id
PLANS = []


class FakeOpenAI:
    def __init__(self, *a, **k):
        self.responses = self

    def create(self, **kw):
        name = kw.get("text", {}).get("format", {}).get("name")
        if name != "powerhouse_quote_plan":
            return type("R", (), {"output_text": "{}"})()
        tiers = json.loads(kw["instructions"].split("REQUIRED_TIERS_IN_ORDER: ")[1].split("\n")[0])
        PLANS.append((tiers, kw["instructions"], json.dumps(kw.get("input"))))
        give = tiers if len(PLANS) > 1 else ["Economy", "Gold", "Platinum"]          # the first answer ignores the number asked
        out = {"ready": True, "message": "Built.", "questions": [], "quote_title": "Lights", "introduction": "Hi.", "mike_question": "", "pricing_needed": [],
               "options": [{"tier": t, "title": "Lights %d" % n, "description": "x", "bullets": ["Lights", "More %d" % n], "services": [],
                            "items": [{"price_item_id": wafer_id, "quantity": 4 + 2 * n}], "direct_priced_items": [], "missing_services": []} for n, t in enumerate(give)]}
        return type("R", (), {"output_text": json.dumps(out), "model": kw.get("model")})()


m.OpenAI = FakeOpenAI
owner = sign_in(m)
url = "/quoting/generate/%d" % job_id
page = owner.get(url).get_data(as_text=True)
check('name="option_count" min="1" max="10"' in page, "the draft has a box to type how many options")
with app.app_context():
    quote_id = m.Quote.query.filter_by(job_id=job_id).first().id
owner.post("/quotes/%d/option-count" % quote_id, data=dict(CSRF, option_count="4"))
with app.app_context():
    q = db.session.get(m.Quote, quote_id)
    check(q.option_count == 4 and "Build exactly 4 options" in q.messages[-1].content, "typing 4 sets the quote to 4 options")
page = owner.get(url).get_data(as_text=True)
check("Economy · Bronze · Silver · Gold" in page, "and the page names its four tiers")
owner.post(url, data=dict(CSRF, message="Recessed lights in the kitchen."))
check(PLANS[0][0] == ["Economy", "Bronze", "Silver", "Gold"] and "Build EXACTLY 4 options" in PLANS[0][1], "Caden is told to build exactly 4, one per tier")
check(len(PLANS) >= 2 and "4 options" in PLANS[1][2], "when he answers with 3, he is sent back to build all 4")
with app.app_context():
    q = db.session.get(m.Quote, quote_id)
    opts = sorted(q.options, key=lambda o: o.position)
    check([o.tier for o in opts] == ["Economy", "Bronze", "Silver", "Gold"], "the quote has exactly 4 options, lowest to highest")
owner.post("/quotes/%d/option-count" % quote_id, data=dict(CSRF, option_count="2"))
with app.app_context():
    q = db.session.get(m.Quote, quote_id)
    check(q.option_count == 4 and len(q.options) == 4, "1.108.0: a built quote keeps its number of options")
    q.options.clear(); db.session.commit()              # as after Start over: nothing built
owner.post("/quotes/%d/option-count" % quote_id, data=dict(CSRF, option_count="2"))
owner.post(url, data=dict(CSRF, message="Generator hookup and transfer switch; second option adds an SPD and a pad."))
with app.app_context():
    q = db.session.get(m.Quote, quote_id)
    check(q.option_count == 2 and [o.tier for o in sorted(q.options, key=lambda o: o.position)] == ["Economy", "Gold"],
          "2 options: Caden builds exactly 2 (Economy and Gold), never six")
r = owner.post("/quotes/%d/option-count" % quote_id, data=dict(CSRF, option_count="lots"))
with app.app_context():
    check(db.session.get(m.Quote, quote_id).option_count == 2, "a number that isn't one changes nothing")
owner.post("/quoting/quick", data=dict(CSRF, description="Add recessed lights", client_name="Lee", option_count="5"))
with app.app_context():
    lead = m.QuickQuote.query.order_by(m.QuickQuote.id.desc()).first()
    check(lead.option_count == 5, "a quick quote takes the number typed too")
done()
