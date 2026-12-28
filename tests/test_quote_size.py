"""A big Pricing Sheet (Cooper's catalog moved into categories) never makes a quote too big for OpenAI: Caden is sent only the
items that match the job (or the parts list), loaded in one query, and every request is kept under the size limit. Settings ->
AI models lists the last quote's steps with their time. Nothing calls OpenAI."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import clear_built, CSRF, check, done, make_site, sign_in, skip_quote_setup  # noqa: E402

m = make_site()
skip_quote_setup(m)
os.environ["OPENAI_API_KEY"] = "test-key-not-used"
app, db = m.app, m.db
SENT = []
with app.app_context():
    filler = "x" * 400
    db.session.add_all([m.PriceItem(name="Breaker %d %s" % (i, filler), lookup_key="b%d" % i, unit="ea", price=10, category="Breakers") for i in range(6000)])
    db.session.add_all([m.PriceItem(name="6in LED wafer light style %d %s" % (i, filler), lookup_key="w%d" % i, unit="ea", price=20, category="Lighting") for i in range(2000)])
    person = m.Client(first_name="Kim", last_name="Doe"); db.session.add(person); db.session.flush()
    job = m.Job(client=person, title="Lights", job_number=993, description="Add 6 recessed LED wafer lights.", address_line1="9 Oak Ln", city="Lititz", state="PA", postal_code="17543")
    db.session.add(job); db.session.commit(); job_id = job.id
    wafer_id = m.PriceItem.query.filter(m.PriceItem.name.like("6in LED wafer light style 0 %")).first().id


class FakeOpenAI:
    def __init__(self, *a, **k):
        self.responses = self

    def create(self, **kw):
        name = kw.get("text", {}).get("format", {}).get("name")
        SENT.append((name, len(kw.get("instructions", ""))))
        if name == "powerhouse_job_scope":
            raise RuntimeError("timed out")                      # the first step fails: the fallback must stay small
        if name == "powerhouse_quote_plan":
            tiers = json.loads(kw["instructions"].split("REQUIRED_TIERS_IN_ORDER: ")[1].split("\n")[0])
            out = {"ready": True, "message": "Built.", "questions": [], "quote_title": "Lights", "introduction": "Hi.", "mike_question": "", "pricing_needed": [],
                   "options": [{"tier": t, "title": "Lights %d" % n, "description": "x", "bullets": ["Lights", "More %d" % n], "services": [],
                                "items": [{"price_item_id": wafer_id, "quantity": 6 + 2 * n}], "direct_priced_items": [], "missing_services": []} for n, t in enumerate(tiers)]}
        else:
            out = {"approved": True, "summary": "Fine.", "findings": []} if name == "powerhouse_peer_review" else {}
        return type("Reply", (), {"output_text": json.dumps(out), "model": kw.get("model")})()


m.OpenAI = FakeOpenAI
owner = sign_in(m)
url = "/quoting/generate/%d" % job_id
owner.get(url)
with app.app_context():
    q = m.Quote.query.filter_by(job_id=job_id).first(); q.option_count = 3; db.session.commit(); quote_id = q.id
owner.post(url, data=dict(CSRF, message="Add 6 recessed LED wafer lights."))
plan = [size for name, size in SENT if name == "powerhouse_quote_plan"]
check(plan and max(size for _n, size in SENT) < 60000, "with 8,000 items on the sheet the request stays small: no Pricing Sheet items are sent (%d characters)" % max(s for _n, s in SENT))
with app.app_context():
    q = db.session.get(m.Quote, quote_id)
    check(len(q.options) == 3, "and the quote is built")
rows = [{"price_item_id": i, "name": "row %d %s" % (i, "y" * 500)} for i in range(5000)]
big = "start " + json.dumps(rows) + " end"
fitted = m.fit_instructions(big, rows, [])
check(len(big) > m.QUOTE_INSTRUCTIONS_MAX and len(fitted) <= m.QUOTE_INSTRUCTIONS_MAX and fitted.startswith("start [") and fitted.endswith(" end"),
      "an oversized request is trimmed to fit, best matches kept")
page = owner.get("/settings").get_data(as_text=True)
check("data-ai-steps" in page and "Pricing the options" in page and "Parts list (scope)" not in page,
      "Settings lists the last quote's steps and their time (one AI step now: no parts list, no review)")

# Mike's labor question during a quote: never the whole sheet (Cooper's Unconfirmed catalog included)
with app.app_context():
    db.session.add_all([m.PriceItem(name="Cooper catalog item %d %s" % (i, "z" * 400), lookup_key="u%d" % i, unit="ea", price=5, category=m.UNCONFIRMED) for i in range(20000)])
    db.session.commit()
    SENT.clear()
    m.OpenAI = lambda *a, **k: type("C", (), {"responses": type("R", (), {"create": staticmethod(lambda **kw: SENT.append(("mike", len(kw["instructions"]))) or type("X", (), {"output_text": "About 0.5 hr each."})())})()})()
    answer = m.ask_mike_labor_question(m.AiAgent(name="Mike", role="labor", identity="x"), "How long to install 6 LED wafer lights?")
    check(answer == "About 0.5 hr each." and SENT[0][1] < m.QUOTE_INSTRUCTIONS_MAX,
          "Mike's labor question carries only the related labor (with 28,000 items on the sheet: %d characters)" % SENT[0][1])

# a Mike question that fails never stops the quote; a build over its budget skips the optional steps and still delivers
m.OpenAI = FakeOpenAI
real = FakeOpenAI.create
def with_mike(self, **kw):
    out = real(self, **kw)
    if kw.get("text", {}).get("format", {}).get("name") == "powerhouse_quote_plan" and "MIKE LABOR CONSULTATION" not in json.dumps(kw.get("input")):
        data = json.loads(out.output_text); data["mike_question"] = "How long is a wafer light?"; out.output_text = json.dumps(data)
    return out
FakeOpenAI.create = with_mike
broken_mike = m.ask_mike_labor_question
m.ask_mike_labor_question = lambda mike, q: (_ for _ in ()).throw(RuntimeError("string too long"))
budget = m.QUOTE_BUDGET_SECONDS
m.QUOTE_BUDGET_SECONDS = 0
SENT.clear()
clear_built(m, job_id); owner.post(url, data=dict(CSRF, message="Make it 8 lights."))
m.QUOTE_BUDGET_SECONDS = budget; m.ask_mike_labor_question = broken_mike; FakeOpenAI.create = real
with app.app_context():
    q = db.session.get(m.Quote, quote_id)
    check(len(q.options) == 3 and not any("couldn" in x.content for x in q.messages[-3:]), "a failed Mike question doesn't stop the quote")
names = [n for n, _s in SENT]
check("powerhouse_peer_review" not in names and "powerhouse_client_wording" not in names and "powerhouse_quote_plan" in names,
      "past its time budget the quote skips the optional steps (review, wording) and is still delivered")
done()
