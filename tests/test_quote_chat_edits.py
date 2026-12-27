"""1.108.0 (the user, Dec 27, 2026): "once the quote is made, if i wanna use the ai to say add an emergency disconnect to all the options, it
should never rebuild the quote all over again. once the quote is made the only way to rebuild it is to start a new version or start over."."""
import json
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in  # noqa: E402

m = make_site()
app, db = m.app, m.db
owner = sign_in(m)
os.environ["OPENAI_API_KEY"] = "test-key"

with app.app_context():
    me = m.User.query.filter_by(username="owner").first().id
    person = m.Client(first_name="Dana", last_name="Diehl"); db.session.add(person); db.session.flush()
    job = m.Job(client=person, title="Panel upgrade", description="200 A panel upgrade", job_number=950, kind="residential")
    db.session.add(job); db.session.flush()
    disc = m.PriceItem(name="60 A non-fused emergency disconnect", lookup_key="disc-60", unit="ea", price=48.0, labor_hours_per_unit=1, category="Disconnects")
    surge = m.Service(name="Whole-home surge protection", category="Panels", example_quantity="1", estimated_labor_hours=1)
    panel = m.Service(name="200 A panel upgrade", category="Panels", example_quantity="1", estimated_labor_hours=10)
    db.session.add_all([disc, surge, panel]); db.session.flush()
    q = m.Quote(job=job, created_by_user_id=me, kind="residential", status="draft", option_count=2, title="Panel options",
                travel_origin_snapshot="", travel_destination_snapshot="", setup_confirmed_at=datetime.utcnow())
    db.session.add(q); db.session.flush()
    for n, tier in enumerate(["Silver", "Gold"]):
        o = m.QuoteOption(tier=tier, title=f"{tier} panel", description="Hand-written by the office", bullets_json=json.dumps(["New 200 A panel", f"{tier} extras"]), position=n)
        o.lines.append(m.QuoteOptionService(service=panel, service_name=panel.name, example_quantity="1", multiplier=1, unit_price=panel.example_total,
                                            material_unit_price=panel.material_total, labor_hours_per_unit=panel.labor_hours, labor_rate_snapshot=m.get_labor_rate(), position=0))
        o.lines.append(m.QuoteOptionService(service_name="Ground rod", example_quantity="1", multiplier=2, unit_price=20, material_unit_price=20,
                                            labor_hours_per_unit=0, labor_rate_snapshot=m.get_labor_rate(), position=1, manual_priced=True))
        q.options.append(o)
    db.session.commit()
    quote_id, job_id, surge_id = q.id, job.id, surge.id
    silver_id, gold_id = [o.id for o in sorted(q.options, key=lambda o: o.position)]
    rod_gold = [l.id for l in db.session.get(m.QuoteOption, gold_id).lines if l.service_name == "Ground rod"][0]

SEEN, ANSWER = [], {}


class FakeOpenAI:
    def __init__(self, *a, **k):
        self.responses = self

    def create(self, **kw):
        SEEN.append(kw)
        name = kw["text"]["format"]["name"]
        if name != "powerhouse_quote_edit":
            raise AssertionError("a built quote must never be rebuilt: asked for " + name)
        return type("R", (), {"output_text": json.dumps(ANSWER), "model": kw.get("model")})()


m.OpenAI = FakeOpenAI
with app.test_request_context():
    page_url = m.url_for("quote_assistant", job_id=job_id)


def picture():
    with app.app_context():
        q = db.session.get(m.Quote, quote_id)
        return {o.tier: (o.title, o.description, sorted((l.service_name, l.multiplier) for l in o.lines)) for o in q.options}


before = picture()
ANSWER.update(message="I added an emergency disconnect to both options.",
              changes=[{"action": "add_part", "option_ids": [silver_id, gold_id], "service_id": 0, "line_id": 0,
                        "name": "60 A non-fused emergency disconnect", "quantity": 1, "text": ""}])
r = owner.post(page_url, data=dict(CSRF, message="add an emergency disconnect to all the options"))
check(r.status_code == 302 and len(SEEN) == 1, "the message goes to Caden once")
check(SEEN[0]["text"]["format"]["name"] == "powerhouse_quote_edit", "as an edit, never a build")
prompt = SEEN[0]["instructions"]
check("ALREADY BUILT" in prompt and str(rod_gold) in prompt and "Whole-home surge protection" in prompt,
      "Caden sees the options with their line ids and the Services library")
after = picture()
for tier in ("Silver", "Gold"):
    check(after[tier][0] == before[tier][0] and after[tier][1] == before[tier][1], f"{tier}: title and description untouched")
    check(set(before[tier][2]) < set(after[tier][2]) and ("60 A non-fused emergency disconnect", 1.0) in after[tier][2]
          and len(after[tier][2]) == len(before[tier][2]) + 1, f"{tier}: everything kept, the disconnect added")
with app.app_context():
    q = db.session.get(m.Quote, quote_id)
    line = [l for l in q.options[0].lines if l.service_name.startswith("60 A")][0]
    check(line.price_item_id is not None and line.material_unit_price == 48.0, "priced from the Pricing Sheet's strong match")
    said = " ".join(msg.content for msg in q.messages[-3:])
    check("Changed:" in said and "Silver" in said and "Gold" in said, "the conversation says what changed")

# other changes: a Service, a quantity, a line off, a client line; one already there is left alone
SEEN.clear()
ANSWER.update(message="Done.", changes=[
    {"action": "add_service", "option_ids": [gold_id], "service_id": surge_id, "line_id": 0, "name": "", "quantity": 1, "text": ""},
    {"action": "set_quantity", "option_ids": [], "service_id": 0, "line_id": rod_gold, "name": "", "quantity": 3, "text": ""},
    {"action": "add_bullet", "option_ids": [gold_id], "service_id": 0, "line_id": 0, "name": "", "quantity": 0, "text": "Surge protection for the whole home"},
    {"action": "remove_bullet", "option_ids": [silver_id], "service_id": 0, "line_id": 0, "name": "", "quantity": 0, "text": "Silver extras"},
    {"action": "add_part", "option_ids": [silver_id], "service_id": 0, "line_id": 0, "name": "60 A non-fused emergency disconnect", "quantity": 1, "text": ""},
    {"action": "remove_line", "option_ids": [], "service_id": 0, "line_id": 999999, "name": "", "quantity": 0, "text": ""}])
owner.post(page_url, data=dict(CSRF, message="gold gets surge protection and 3 ground rods; drop 'Silver extras'"))
with app.app_context():
    q = db.session.get(m.Quote, quote_id)
    silver, gold = db.session.get(m.QuoteOption, silver_id), db.session.get(m.QuoteOption, gold_id)
    check(any(l.service_id == surge_id for l in gold.lines) and not any(l.service_id == surge_id for l in silver.lines), "a Service goes only where asked")
    check([l.multiplier for l in gold.lines if l.service_name == "Ground rod"] == [3], "a quantity changes")
    check("Surge protection for the whole home" in gold.bullets and "Silver extras" not in silver.bullets and "New 200 A panel" in silver.bullets,
          "client lines added and taken out, the rest kept")
    check(sum(1 for l in silver.lines if l.service_name.startswith("60 A")) == 1, "a part already on the option isn't added twice")
    said = " ".join(msg.content for msg in q.messages[-3:])
    check("Left alone:" in said and "already on Silver" in said and "isn't on this quote" in said, "what was left alone is said")

SEEN.clear()
ANSWER.update(message="", changes=[{"action": "remove_line", "option_ids": [], "service_id": 0, "line_id": rod_gold, "name": "", "quantity": 0, "text": ""}])
owner.post(page_url, data=dict(CSRF, message="take the ground rods off gold"))
with app.app_context():
    check(not any(l.service_name == "Ground rod" for l in db.session.get(m.QuoteOption, gold_id).lines)
          and any(l.service_name == "Ground rod" for l in db.session.get(m.QuoteOption, silver_id).lines), "a line comes off only its own option")

# a request Caden can't do as an edit changes nothing
SEEN.clear()
before = picture()
ANSWER.update(message="A built quote is changed one step at a time: start a new version or start over to rebuild it.", changes=[])
owner.post(page_url, data=dict(CSRF, message="rebuild this as 4 options"))
check(picture() == before, "asked to rebuild: nothing changes")

# Rework is refused on a built quote, and its button is gone
SEEN.clear()
r = owner.post("/quotes/%d/rework" % quote_id, data=CSRF, follow_redirects=True)
check(not SEEN and "never rebuilt" in r.get_data(as_text=True), "Rework is refused once the quote has options")
page = owner.get(page_url).get_data(as_text=True)
check("Rework quote with Caden" not in page and "data-no-rebuild" in page and "never rebuilt" in page, "the page says a built quote is changed, not rebuilt")
check('name="lighting"' not in page, "Lighting layout is offered only before the options are built")

# an AI failure changes nothing
class Broken(FakeOpenAI):
    def create(self, **kw):
        raise RuntimeError("down")


m.OpenAI = Broken
before = picture()
owner.post(page_url, data=dict(CSRF, message="add a disconnect"))
with app.app_context():
    check(picture() == before and "nothing changed" in db.session.get(m.Quote, quote_id).messages[-1].content, "an AI failure changes nothing and says so")

# a quote with no options yet still builds as before
with app.app_context():
    job2 = m.Job(client_id=db.session.get(m.Job, job_id).client_id, title="New job", description="Outlets", job_number=951, kind="residential")
    db.session.add(job2); db.session.flush()
    q2 = m.Quote(job=job2, created_by_user_id=me, kind="residential", status="draft", option_count=2, title="",
                 travel_origin_snapshot="", travel_destination_snapshot="", setup_confirmed_at=datetime.utcnow())
    db.session.add(q2); db.session.commit()
    job2_id = job2.id
BUILT = []


class Builder(FakeOpenAI):
    def create(self, **kw):
        BUILT.append(kw["text"]["format"]["name"])
        tiers = json.loads(kw["instructions"].split("REQUIRED_TIERS_IN_ORDER: ")[1].split("\n")[0])
        out = {"ready": True, "message": "Built.", "questions": [], "quote_title": "T", "introduction": "Hi.",
               "options": [{"tier": t, "title": t, "description": "x", "bullets": ["a"], "services": [], "parts": []} for t in tiers]}
        return type("R", (), {"output_text": json.dumps(out), "model": kw.get("model")})()


m.OpenAI = Builder
with app.test_request_context():
    url2 = m.url_for("quote_assistant", job_id=job2_id)
owner.post(url2, data=dict(CSRF, message="quote some outlets"))
check(BUILT and BUILT[0] == "powerhouse_quote_plan", "a quote with no options is still built the usual way")

done()
