"""1.100.0 (the user, Dec 15, 2026): "on the quote page you should be able to select a check box that this quote is just a generator. it should
then know to only really focus on building options on generator stuff. i guesss the important thing is to really use the marked reviewed quotes
as guides for options etc"."""
import json
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in  # noqa: E402

m = make_site()
app, db = m.app, m.db
owner = sign_in(m)


def make_quote(title, request, status="confirmed", generator=False, reviewed=False):
    with app.app_context():
        me = m.User.query.filter_by(username="owner").first().id
        person = m.Client(first_name="Pat", last_name=title[:10]); db.session.add(person); db.session.flush()
        job = m.Job(client=person, title=title, description=request, job_number=700 + m.Job.query.count(), address_line1="1 Main St",
                    city="Sunbury", state="PA", postal_code="17801", kind="residential")
        db.session.add(job); db.session.flush()
        q = m.Quote(job=job, created_by_user_id=me, kind="residential", status=status, option_count=2, title=title + " options",
                    travel_origin_snapshot="", travel_destination_snapshot="", generator_only=generator, setup_confirmed_at=datetime.utcnow(),
                    reviewed_at=datetime.utcnow() if reviewed else None)
        db.session.add(q); db.session.flush()
        for n, tier in enumerate(["Silver", "Gold"]):
            q.options.append(m.QuoteOption(tier=tier, title=f"{tier} {title}", bullets_json=json.dumps([f"{tier} line for {title}"]), position=n))
        db.session.commit()
        ids = job.id, q.id
    if status == "confirmed":
        owner.post("/quotes/%d/memory" % ids[1], data=dict(CSRF, note=""))
    return ids


with app.app_context():
    gen = m.Service(name="20 kW standby generator install", category="Generators", example_quantity="1", estimated_labor_hours=12)
    ats = m.Service(name="Automatic transfer switch", category="Generators", example_quantity="1", estimated_labor_hours=4)
    lights = m.Service(name="Recessed light", category="Lighting", example_quantity="1 light", estimated_labor_hours=1)
    spd = m.Service(name="Whole-home surge protection", category="Panels", example_quantity="1", estimated_labor_hours=1)
    db.session.add_all([gen, ats, lights, spd]); db.session.commit()

# stored quotes: two generator ones (one reviewed), a reviewed lights one, a plain panel one sharing many words
make_quote("Kohler 20kW standby", "Kohler 20 kW standby generator with automatic transfer switch", generator=True)
make_quote("Generac backup", "Generac generator for backup power", reviewed=True)
make_quote("Kitchen lights", "Six recessed lights with dimmer", reviewed=True)
make_quote("Panel and lights house", "New panel upgrade with lights and outlets for the house", reviewed=False)
job_d, draft = make_quote("Generator for the house", "Generator for the house, panel is old and lights flicker", status="draft")

# ---- the box ----
r = owner.post("/quotes/%d/generator" % draft, data=dict(CSRF, generator_only="1"))
check(r.status_code == 302, "Just a generator is ticked")
with app.app_context():
    q = db.session.get(m.Quote, draft)
    check(q.generator_only and "just a generator" in q.messages[-1].content, "the quote is generator-only and the conversation says so")
with app.test_request_context():
    assistant_url = m.url_for("quote_assistant", job_id=job_d)
page = owner.get(assistant_url).get_data(as_text=True)
check("Just a generator" in page and "data-generator-only" in page and 'checked onchange' in page.replace("checked  onchange", "checked onchange"),
      "the quote page shows the box, ticked")

# ---- what Caden is given ----
SEEN = []


class FakeOpenAI:
    def __init__(self, *a, **k):
        self.responses = self

    def create(self, **kw):
        SEEN.append(kw["instructions"])
        tiers = json.loads(kw["instructions"].split("REQUIRED_TIERS_IN_ORDER: ")[1].split("\n")[0])
        out = {"ready": True, "message": "Built.", "questions": [], "quote_title": "T", "introduction": "Hi.",
               "options": [{"tier": t, "title": t, "description": "x", "bullets": ["a"], "services": [], "parts": []} for t in tiers]}
        return type("R", (), {"output_text": json.dumps(out), "model": kw.get("model")})()


m.OpenAI = FakeOpenAI
with app.app_context():
    q = db.session.get(m.Quote, draft)
    try:
        m.build_ai_quote_response(q.job, q)
    except Exception:  # noqa: BLE001 — only the prompt is looked at
        pass
prompt = SEEN[0]
library = prompt.split("SERVICE_LIBRARY")[-1]
check("THIS QUOTE IS JUST A GENERATOR" in prompt, "Caden is told this quote is just a generator")
check("standby generator install" in library and "Automatic transfer switch" in library and "Recessed light" not in library and "surge" not in library,
      "and sees only the generator Services")
memory = prompt.split("QUOTES THE OFFICE STORED IN MEMORY")[1].rsplit("SERVICE_LIBRARY", 1)[0]
check("Generac backup" in memory and "Kohler 20kW standby" in memory, "he sees the stored generator quotes")
check(memory.index("Generac backup") < memory.index("Kohler 20kW standby"), "the reviewed one first")
check("REVIEWED BY THE OFFICE" in memory.split("Generac backup")[0][-80:], "labelled as reviewed by the office")
check("Kitchen lights" not in memory, "not a lights quote")

# unticked: the whole library again, and memory as before (by words; reviewed counts more)
owner.post("/quotes/%d/generator" % draft, data=dict(CSRF, generator_only="0"))
with app.app_context():
    q = db.session.get(m.Quote, draft)
    check(not q.generator_only and "no longer just a generator" in q.messages[-1].content, "unticking it says so")
    SEEN.clear()
    try:
        m.build_ai_quote_response(q.job, q)
    except Exception:  # noqa: BLE001
        pass
    check("JUST A GENERATOR" not in SEEN[0] and "Recessed light" in SEEN[0].split("SERVICE_LIBRARY")[-1], "unticked, Caden quotes with every Service")
    rows = m.quote_memories_for(q.job, q)
    check([r.title for r in rows] == ["Panel and lights house options"], "unticked, the stored quotes are picked by shared words as before")
make_quote("Panel lights reviewed", "New panel upgrade with lights and outlets for the house", reviewed=True)
with app.app_context():
    q = db.session.get(m.Quote, draft)
    rows = m.quote_memories_for(q.job, q)
    check(len(rows) == 2 and rows[0].reviewed and rows[0].title.startswith("Panel lights reviewed"), "a reviewed quote ranks above one not reviewed")

# the popup takes it too
with app.app_context():
    me = m.User.query.filter_by(username="owner").first().id
    q2 = m.Quote(job_id=job_d, created_by_user_id=me, kind="residential", status="draft", option_count=3, travel_origin_snapshot="", travel_destination_snapshot="")
    db.session.add(q2); db.session.commit(); q2_id = q2.id
owner.post("/quotes/%d/setup" % q2_id, data=dict(CSRF, kind="residential", option_count="3", generator_sent="1", generator_only="1"))
with app.app_context():
    check(db.session.get(m.Quote, q2_id).generator_only, "the setup popup's Just a generator box ticks it")
check(m.generator_text_words("Kohler 20kW") and m.generator_text_words("automatic transfer switch") and not m.generator_text_words("Kitchen lights")
      and not m.generator_text_words("stats"), "generator words are found as words")
done()
