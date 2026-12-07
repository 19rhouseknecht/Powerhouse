"""1.58.2 — what the office does by hand on a quote never runs through the AI: "Type it in" takes a labor time, a typed labor
time is kept on the Pricing Sheet item for good (never typed again), Mike is asked only when someone presses Ask Mike for
times (never by the page itself), and his call has a time limit with no retries."""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in  # noqa: E402

m = make_site()
app, db = m.app, m.db
owner = sign_in(m)

with app.app_context():
    client = m.Client(first_name="Pat", last_name="Lee", email="pat@example.test"); db.session.add(client); db.session.flush()
    owner_id = m.User.query.filter_by(username="owner").first().id
    made = {}
    for number in (950, 951):
        job = m.Job(client=client, title="Job %d" % number, job_number=number, address_line1="1 Main St", city="Sunbury", state="PA", postal_code="17801")
        db.session.add(job); db.session.flush()
        quote = m.Quote(job=job, status="draft", option_count=1, created_by_user_id=owner_id, travel_origin_snapshot="x",
                        travel_destination_snapshot=job.job_address)
        db.session.add(quote); db.session.flush()
        option = m.QuoteOption(tier=m.quote_tiers(1)[0], title="Scope", bullets_json="[]"); quote.options.append(option)
        option.lines.append(m.QuoteOptionService(service_name="Surge protector, whole home", example_quantity="Pricing pending", multiplier=2, unit_price=0))
        db.session.commit()
        made[number] = (job.id, quote.id)
    rate = m.get_labor_rate()


def key_of(job_id):
    page = owner.get("/quoting/generate/%d" % job_id).get_data(as_text=True)
    return page, re.search(r'name="key_0" value="([^"]*)"', page).group(1)


job_id, quote_id = made[950]
page, key = key_of(job_id)
check('name="typed_labor_0"' in page and "Labor hours per unit" in page, "Type it in has a labor time field")
r = owner.post("/quotes/%d/type-missing" % quote_id, data=dict(CSRF, typed="0", key_0=key, typed_name_0="Whole-home surge protector",
                                                              typed_price_0="180", typed_unit_0="ea", typed_labor_0="1.5", typed_save_0="1"))
check(r.status_code == 302, "Use what I typed saves")
with app.app_context():
    line = db.session.get(m.Quote, quote_id).options[0].lines[0]
    item = m.PriceItem.query.filter_by(name="Whole-home surge protector").one()
    check(line.labor_hours_per_unit == 1.5 and abs(line.unit_price - (180 + 1.5 * rate)) < 1e-6 and not line.is_missing,
          "the line is priced: $180 + 1.5 hr of labor at the company rate")
    check(item.price == 180 and item.labor_hours_per_unit == 1.5, "and the Pricing Sheet item keeps the price and the labor time")

# the next quote that needs the same item: the labor is already there
job_id2, quote_id2 = made[951]
page, key = key_of(job_id2)
owner.post("/quotes/%d/type-missing" % quote_id2, data=dict(CSRF, typed="0", key_0=key, typed_name_0="Whole-home surge protector",
                                                            typed_price_0="180", typed_unit_0="ea", typed_labor_0="", typed_save_0="1"))
with app.app_context():
    line = db.session.get(m.Quote, quote_id2).options[0].lines[0]
    check(line.labor_hours_per_unit == 1.5, "typed again without a labor time: the item's 1.5 hr comes with it, never typed again")
    item_id, line_id, option_id = m.PriceItem.query.filter_by(name="Whole-home surge protector").one().id, line.id, line.option_id

# changing the hours on an option's line keeps the new time on the item too
owner.post("/quote-options/%d/edit" % option_id, data=dict(CSRF, title="Scope", description="", bullets="", **{
    "line_id[]": str(line_id), "line_name[]": "Whole-home surge protector", "line_quantity[]": "2", "line_material[]": "180",
    "line_labor_hours[]": "2", "line_source[]": ""}))
with app.app_context():
    check(db.session.get(m.PriceItem, item_id).labor_hours_per_unit == 2.0, "hours changed on a line are kept on the Pricing Sheet item")
owner.post("/quote-options/%d/edit" % option_id, data=dict(CSRF, title="Scope renamed", description="", bullets="", **{
    "line_id[]": str(line_id), "line_name[]": "Whole-home surge protector", "line_quantity[]": "2", "line_material[]": "180",
    "line_labor_hours[]": "2", "line_source[]": ""}))
with app.app_context():
    check(db.session.get(m.PriceItem, item_id).labor_hours_per_unit == 2.0, "saving the option again leaves it as it is")

# the page never asks Mike by itself; the button does, with a time limit and no retries
with app.app_context():
    zero = m.PriceItem(name="LED wafer light", lookup_key="led-wafer-typed", unit="ea", price=24, labor_hours_per_unit=0)
    db.session.add(zero); db.session.flush()
    q = db.session.get(m.Quote, quote_id2)
    q.options[0].lines.append(m.QuoteOptionService(price_item=zero, service_name=zero.name, example_quantity="1 ea", multiplier=4, unit_price=24,
                                                   material_unit_price=24, labor_hours_per_unit=0, labor_rate_snapshot=rate, position=1))
    db.session.commit()
asked = []


class FakeResponses:
    def create(self, **kwargs):
        asked.append(kwargs)
        raise RuntimeError("no AI in tests")


class FakeOpenAI:
    def __init__(self, **kwargs):
        asked.append({"client": kwargs})
        self.responses = FakeResponses()


m.OpenAI = FakeOpenAI
os.environ["OPENAI_API_KEY"] = "test-key"
page = owner.get("/quoting/generate/%d" % job_id2).get_data(as_text=True)
check("data-labor-ask" in page and "Ask Mike for times" in page and "LED wafer light" in page, "No labor time yet names the part and offers Ask Mike for times")
check("Mike is filling in" not in page and not asked, "opening the page asks Mike nothing")
r = owner.post("/quotes/%d/labor-suggestions" % quote_id2, data=CSRF, headers={"Accept": "application/json"})
call = next((a for a in asked if "timeout" in a), {})
check(r.status_code == 503 and asked and asked[0].get("client", {}).get("max_retries") == 0 and call.get("timeout") == m.MIKE_LABOR_TIMEOUT <= 60,
      "pressing it asks Mike once: at most %s s and no retries, and a failure says so" % m.MIKE_LABOR_TIMEOUT)
os.environ.pop("OPENAI_API_KEY", None)
seen = {}
m._OpenAIClient = lambda **kw: seen.update(kw) or object()
m._limited_openai()
check(seen.get("timeout") == m.AI_DEFAULT_TIMEOUT <= 180 and seen.get("max_retries") == 0, "every AI client has a time limit and no retries by default")
m._limited_openai(timeout=30, max_retries=1)
check(seen.get("timeout") == 30 and seen.get("max_retries") == 1, "a call can still set its own")
done()
