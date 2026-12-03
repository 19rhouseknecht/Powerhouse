"""Finished quotes: every price the client sees has the tax folded in (Settings -> Quote pricing, 6% by default, fixed on the
quote when it is confirmed) and the proposal never says "tax"; the proposal opens with Observations (what we found, what we'll
do), written when the quote is confirmed from the site visit (by the AI when connected), editable in Manual edit, shown or
hidden from the toggle beside With / Without pricing. Nothing calls OpenAI."""
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in  # noqa: E402

m = make_site()
app, db = m.app, m.db
m.calculate_estimated_drive_time = lambda a: (20, 10)
with app.app_context():
    check(m.quote_tax_rate() == 6.0, "the tax folded into client prices is 6% unless changed")
    person = m.Client(first_name="Kim", last_name="Doe"); db.session.add(person); db.session.flush()
    job = m.Job(client=person, title="Kitchen lights", job_number=1003, description="Kitchen lights flicker; wants brighter lights.",
                address_line1="9 Oak Ln", city="Lititz", state="PA", postal_code="17543")
    db.session.add(job); db.session.flush()
    db.session.add(m.OnsiteInspection(job=job, observations="Old fluorescent fixtures in the kitchen\nNo surge protection at the panel",
                                      findings_json=json.dumps({"Kitchen": ["Recessed lighting"]}), home_age="1980s"))
    item = m.PriceItem(name="6in LED wafer light", lookup_key="wafer", unit="ea", price=100, labor_hours_per_unit=0)
    db.session.add(item); db.session.flush()
    q = m.Quote(job=job, status="draft", title="Kitchen lighting", option_count=3); db.session.add(q); db.session.flush()
    for t, tier in enumerate(m.quote_tiers(3)):
        option = m.QuoteOption(tier=tier, title="Lights %d" % t, description="New lights.", bullets_json='["New lights"]', position=t); q.options.append(option)
        option.lines.append(m.QuoteOptionService(price_item=item, service_name=item.name, example_quantity="1 ea", multiplier=1 + t,
                                                 unit_price=100, material_unit_price=100, labor_hours_per_unit=0, labor_rate_snapshot=90, position=0))
    db.session.commit(); quote_id, job_id = q.id, job.id
owner = sign_in(m)
with app.app_context():
    db.session.get(m.Quote, quote_id).created_by_user_id = m.User.query.filter_by(username="owner").first().id; db.session.commit()
page = owner.get("/quoting/generate/%d" % job_id).get_data(as_text=True)
check("client sees $106.00" in re.sub(r"<[^>]+>", "", page), "the draft shows the office what the client will see (tax folded in)")
r = owner.post("/quotes/%d/confirm" % quote_id, data=CSRF)
with app.app_context():
    q = db.session.get(m.Quote, quote_id)
    check(q.status == "confirmed" and q.tax_rate_snapshot == 6.0, "confirming fixes the quote's tax rate")
    obs = q.observations
    check(obs and any("fluorescent" in x.lower() for x in obs["found"]) and obs["plan"], "and writes its Observations from the site visit: %s" % obs)
    totals = [o.client_total for o in sorted(q.options, key=lambda o: o.position)]
    check(totals == [106.0, 212.0, 318.0], "each client price is the total with 6%% folded in: %s" % totals)
pres = owner.get("/quotes/%d?view=with-pricing" % quote_id).get_data(as_text=True)
body = pres.split('class="proposal-header"')[1]
check("$106.00" in body and "$318.00" in body and "$100.00" not in body, "Total investment shows the price with the tax folded in")
check(not re.search(r"\btax", body, re.I), "and the proposal never says tax")
check('id="observations"' in body and "What we found" in body and "What we'll do" in body, "the proposal opens with Observations")
check(body.index('id="observations"') < body.index('class="proposal-options"'), "at the top, before the options")
hidden = owner.get("/quotes/%d?view=with-pricing&obs=0" % quote_id).get_data(as_text=True)
check('id="observations"' not in hidden and "＋ Observations" in hidden, "the toggle hides them (and shows them again)")
plain = owner.get("/quotes/%d?view=without-pricing" % quote_id).get_data(as_text=True)
check('id="observations"' in plain and "$106.00" not in plain, "they show without pricing too")

# Manual edit: the observations are edited and saved; the price box is before tax and says what the client sees
with app.test_request_context():
    edit_url = m.url_for("edit_saved_quote", quote_id=quote_id)
page = owner.get(edit_url).get_data(as_text=True)
check('name="observations_found"' in page and "The client sees $106.00" in page, "Manual edit has the Observations and says what the client sees")
with app.app_context():
    q = db.session.get(m.Quote, quote_id)
    form = dict(CSRF, quote_title=q.title, quote_introduction="", observations_found="Lights flicker in the kitchen\nOld fixtures",
                observations_plan="Replace them with slim LED lights")
    for o in q.options:
        form["option_title_%d" % o.id] = o.title; form["option_price_%d" % o.id] = "%.2f" % o.total; form["option_description_%d" % o.id] = o.description
        form["option_bullets_%d[]" % o.id] = o.bullets
owner.post(edit_url, data=form)
with app.app_context():
    check(db.session.get(m.Quote, quote_id).observations == {"found": ["Lights flicker in the kitchen", "Old fixtures"], "plan": ["Replace them with slim LED lights"]},
          "the edited Observations are saved")

# the rate is changed in Settings: new quotes use it, a confirmed one keeps its own
owner.post("/settings/quote-tax", data=dict(CSRF, quote_tax_rate="8"))
with app.app_context():
    check(m.quote_tax_rate() == 8 and db.session.get(m.Quote, quote_id).options[0].client_total == 106.0, "a new rate never changes a confirmed quote's prices")
worker = sign_in(m, "worker", admin=False)
worker.post("/settings/quote-tax", data=dict(CSRF, quote_tax_rate="0"))
with app.app_context():
    check(m.quote_tax_rate() == 8, "an employee cannot change the rate")

# with the AI: Write them for me
class FakeOpenAI:
    def __init__(self, *a, **k):
        self.responses = self

    def create(self, **kw):
        facts = json.loads(kw["input"])
        out = {"found": ["Your kitchen has older fluorescent fixtures (%s home)" % facts["home_age"]], "plan": ["We'll install bright, efficient LED lights"]}
        return type("R", (), {"output_text": json.dumps(out), "model": kw.get("model")})()


m.OpenAI = FakeOpenAI
os.environ["OPENAI_API_KEY"] = "test-key-not-used"
d = owner.post("/quotes/%d/observations/draft" % quote_id, data=CSRF, headers={"Accept": "application/json"}).json
check(d["found"] == ["Your kitchen has older fluorescent fixtures (1980s home)"] and d["plan"], "Write them for me drafts them with the AI from the site visit")
with app.app_context():
    check(db.session.get(m.Quote, quote_id).observations["found"][0] == "Lights flicker in the kitchen", "and saves nothing until Save")
done()
