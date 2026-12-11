"""1.80.0 (the user, Dec 11, 2026): "i want the ability on a quote that i have saved to be able to give "store in memory" button so that our
ai can see what was described, what was produced, how the final client facing wording looks, etc to help fix future quotes generated"."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in  # noqa: E402

m = make_site()
app, db = m.app, m.db
owner = sign_in(m)


def make_quote(title, request, status="confirmed", kind="residential", lines=(), said=""):
    with app.app_context():
        me = m.User.query.filter_by(username="owner").first().id
        person = m.Client(first_name="Pat", last_name=title[:10]); db.session.add(person); db.session.flush()
        job = m.Job(client=person, title=title, description=request, job_number=900 + m.Job.query.count(), address_line1="1 Main St",
                    city="Sunbury", state="PA", postal_code="17801")
        db.session.add(job); db.session.flush()
        q = m.Quote(job=job, created_by_user_id=me, kind=kind, status=status, option_count=2, title=title + " — options",
                    travel_origin_snapshot="", travel_destination_snapshot="")
        db.session.add(q); db.session.flush()
        for n, tier in enumerate(["Economy", "Gold"]):
            o = m.QuoteOption(tier=tier, title=f"{tier} tank set", description=f"The {tier.lower()} way to fuel your generator.",
                              bullets_json=json.dumps([f"{tier} bullet one", "Permit and inspection"]), position=n)
            q.options.append(o)
            for k, (name, qty) in enumerate(lines):
                o.lines.append(m.QuoteOptionService(service_name=name, example_quantity="1", multiplier=qty + n, unit_price=777.77,
                                                    material_unit_price=700, labor_hours_per_unit=1, labor_rate_snapshot=77.77, position=k))
        if said:
            q.messages.append(m.QuoteMessage(role="user", content=said))
        q.messages.append(m.QuoteMessage(role="user", content='Manual option edit: Gold is now titled "x"'))
        db.session.commit()
        return job.id, q.id


job_a, quote_a = make_quote("500 gallon propane tank", "Install a 500 gallon propane tank for the new Kohler generator",
                            lines=[("500 gallon propane tank", 1), ("Propane regulator", 2)], said="Dual regulator please, the tank sits 40 feet from the house")
page = owner.get("/quotes/%d" % quote_a).get_data(as_text=True)
check("Store in memory" in page and "/quotes/%d/memory" % quote_a in page, "a saved quote has Store in memory")
r = owner.post("/quotes/%d/memory" % quote_a, data=dict(CSRF, note="Always quote the dual regulator on a 500 gallon tank"))
check(r.status_code == 302, "pressing it stores the quote")
with app.app_context():
    rows = m.QuoteMemory.query.filter_by(quote_id=quote_a).all()
    check(len(rows) == 1 and rows[0].active, "one memory for the quote")
    row = rows[0]
    check("Install a 500 gallon propane tank" in row.request and "Dual regulator please" in row.request and "Manual option edit" not in row.request,
          "it keeps what was described (the request and what the office said), not the editor's notes")
    check("Gold — Gold tank set" in row.produced and "3 × Propane regulator" in row.produced, "what was built: each option and its lines")
    check("The gold way to fuel your generator." in row.wording and "• Gold bullet one" in row.wording, "how the client's wording reads")
    check("777" not in row.produced + row.wording + row.request and "$" not in row.produced + row.wording, "never a price")
    check(row.note == "Always quote the dual regulator on a 500 gallon tank", "and the office's note")
page = owner.get("/quotes/%d" % quote_a).get_data(as_text=True)
check("In Caden" in page and "Store it again" in page and "Stop using it as an example" in page, "the quote says it is in Caden's memory")
owner.post("/quotes/%d/memory" % quote_a, data=dict(CSRF, note="Keep the bullets short"))
with app.app_context():
    rows = m.QuoteMemory.query.filter_by(quote_id=quote_a).all()
    check(len(rows) == 1 and rows[0].note == "Keep the bullets short", "storing it again updates it, never a second copy")

# Caden sees the stored quotes most like the job he is building, no others
job_b, quote_b = make_quote("Propane tank for generator", "Need a 500 gallon propane tank set for a Kohler generator", status="draft")
job_c, quote_c = make_quote("Kitchen lights", "Six recessed lights in the kitchen with a dimmer", status="draft")
job_d, quote_d = make_quote("Plant tank", "500 gallon propane tank for the shop heater", status="draft", kind="commercial")
SEEN = []


class FakeOpenAI:
    def __init__(self, *a, **k):
        self.responses = self

    def create(self, **kw):
        SEEN.append(kw["instructions"])
        tiers = json.loads(kw["instructions"].split("REQUIRED_TIERS_IN_ORDER: ")[1].split("\n")[0])
        out = {"ready": True, "message": "Built.", "questions": [], "quote_title": "T", "introduction": "Hi.", "mike_question": "", "pricing_needed": [],
               "options": [{"tier": t, "title": t, "description": "x", "bullets": ["a"], "services": [], "parts": []} for t in tiers]}
        return type("R", (), {"output_text": json.dumps(out), "model": kw.get("model")})()


m.OpenAI = FakeOpenAI
with app.app_context():
    calls = []
    for quote_id in (quote_b, quote_c, quote_d):
        q = db.session.get(m.Quote, quote_id)
        try:
            m.build_ai_quote_response(q.job, q)
        except Exception as exc:  # noqa: BLE001 — only the prompt is looked at here
            calls.append(str(exc))
check(len(SEEN) >= 3, "Caden was asked three times (%s)" % calls[:1])
check("QUOTES THE OFFICE STORED IN MEMORY" in SEEN[0] and "Keep the bullets short" in SEEN[0] and "Gold tank set" in SEEN[0],
      "a job like a stored quote shows Caden that quote and the office's note")
check("777" not in SEEN[0].split("QUOTES THE OFFICE STORED IN MEMORY")[1].split("SERVICE_LIBRARY")[0], "never its prices")
check("STORED IN MEMORY" not in SEEN[1], "an unlike job (kitchen lights) gets none")
check("STORED IN MEMORY" not in SEEN[2], "a commercial quote never gets a residential one")
check(len(SEEN) == 3, "storing and reading memory adds no AI call")

# forgetting keeps the row; a draft can't be stored
owner.post("/quotes/%d/memory/forget" % quote_a, data=CSRF)
with app.app_context():
    row = m.QuoteMemory.query.filter_by(quote_id=quote_a).first()
    check(row is not None and not row.active, "Stop using it keeps the memory but Caden no longer sees it")
    q = db.session.get(m.Quote, quote_b)
    check(m.quote_memories_for(q.job, q) == [], "and it is no longer picked")
owner.post("/quotes/%d/memory" % quote_b, data=CSRF)
with app.app_context():
    check(m.QuoteMemory.query.filter_by(quote_id=quote_b).first() is None, "a draft can't be stored in memory")
done()
