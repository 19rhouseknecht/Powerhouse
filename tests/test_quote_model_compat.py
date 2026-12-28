"""A newer quote model (picked on Settings -> AI models) that refuses parts of the request must never break Generate quote:
the answer format sent is the portable one (no limits like "more than 0" or "at least 2"), a model that refuses the
reasoning setting is asked again without it, and only then OPENAI_MODEL; a schema refusal that mentions "context" is not
mistaken for a quote that is too big. Settings shows what refused and OpenAI's own words. Nothing calls OpenAI."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import clear_built, CSRF, check, done, make_site, sign_in, skip_quote_setup  # noqa: E402

m = make_site()
skip_quote_setup(m)
os.environ["OPENAI_API_KEY"] = "test-key-not-used"
app, db = m.app, m.db
CALLS = []


class BadRequestError(Exception):
    pass


with app.app_context():
    person = m.Client(first_name="Kim", last_name="Doe"); db.session.add(person); db.session.flush()
    job = m.Job(client=person, title="Lights", job_number=992, description="Add 6 recessed lights.", address_line1="9 Oak Ln", city="Lititz", state="PA", postal_code="17543")
    wafer = m.PriceItem(name="6in LED wafer light", lookup_key="wafer", unit="ea", price=24, labor_hours_per_unit=0.5)
    db.session.add_all([job, wafer]); db.session.commit()
    job_id, wafer_id = job.id, wafer.id
    m.set_company_setting("quote_model", "gpt-6-luna")
MODE = {"refuse_schema": True, "refuse_reasoning": True}


def has_limits(node):
    if isinstance(node, dict):
        return any(k in m.SCHEMA_LIMIT_KEYS for k in node) or any(has_limits(v) for v in node.values())
    if isinstance(node, list):
        return any(has_limits(v) for v in node)
    return False


class FakeOpenAI:
    def __init__(self, *a, **k):
        self.responses = self

    def create(self, **kw):
        name = kw.get("text", {}).get("format", {}).get("name")
        CALLS.append((name, kw.get("model"), "reasoning" in kw, has_limits(kw.get("text", {}).get("format", {}).get("schema"))))
        if kw.get("model") == "gpt-6-luna":
            if MODE["refuse_schema"] and has_limits(kw["text"]["format"]["schema"]):
                raise BadRequestError("Invalid schema for response_format 'x': In context=('properties', 'quantity'), 'exclusiveMinimum' is not permitted.")
            if MODE["refuse_reasoning"] and "reasoning" in kw:
                raise BadRequestError("Unsupported value: 'reasoning.effort' does not support 'medium' with this model.")
        if name == "powerhouse_quote_plan":
            tiers = json.loads(kw["instructions"].split("REQUIRED_TIERS_IN_ORDER: ")[1].split("\n")[0])
            out = {"ready": True, "message": "Built.", "questions": [], "quote_title": "Lights", "introduction": "Hi.", "mike_question": "", "pricing_needed": [],
                   "options": [{"tier": t, "title": "Lights %d" % n, "description": "x", "bullets": ["Lights", "More %d" % n], "services": [],
                                "items": [{"price_item_id": wafer_id, "quantity": 6 + 2 * n}], "direct_priced_items": [], "missing_services": []} for n, t in enumerate(tiers)]}
        elif name == "powerhouse_peer_review":
            out = {"approved": True, "summary": "Fine.", "findings": []}
        else:
            out = {}
        return type("Reply", (), {"output_text": json.dumps(out), "model": kw.get("model")})()


m.OpenAI = FakeOpenAI
check(not has_limits(m.portable_schema({"type": "object", "properties": {"q": {"type": "number", "exclusiveMinimum": 0}, "b": {"type": "array", "minItems": 2, "items": {"type": "string"}}}})),
      "the portable answer format has no limits a model could refuse")
check(not m._too_big(BadRequestError("Invalid schema for response_format 'x': In context=('properties',), 'minItems' is not permitted."))
      and m._too_big(BadRequestError("This model's maximum context length is 400000 tokens")), "a schema refusal is not mistaken for a quote that is too big")
owner = sign_in(m)
url = "/quoting/generate/%d" % job_id
owner.get(url)
with app.app_context():
    q = m.Quote.query.filter_by(job_id=job_id).first(); q.option_count = 3; db.session.commit(); quote_id = q.id
owner.post(url, data=dict(CSRF, message="Add 6 recessed lights."))
with app.app_context():
    q = db.session.get(m.Quote, quote_id)
    check(len(q.options) == 3, "the quote is built with the new model")
check(not any(limits for _n, _m, _r, limits in CALLS), "every request sent the portable answer format")
plan_calls = [(mdl, r) for n, mdl, r, _l in CALLS if n == "powerhouse_quote_plan"]
check(plan_calls[:2] == [("gpt-6-luna", True), ("gpt-6-luna", False)], "a model that refuses the reasoning setting is asked again without it, still the chosen model: %s" % plan_calls[:2])
page = owner.get("/settings").get_data(as_text=True)
check("data-model-used>gpt-6-luna<" in page and "gpt-6-luna (with reasoning) refused" in page and "reasoning.effort" in page,
      "Settings shows the new model answered, and what it refused first in OpenAI's words")

# a model that refuses everything: OPENAI_MODEL answers, and Settings says so
CALLS.clear()
MODE["refuse_reasoning"] = False
real = FakeOpenAI.create
FakeOpenAI.create = lambda self, **kw: (_ for _ in ()).throw(BadRequestError("The model `gpt-6-luna` is not available for this request.")) if kw.get("model") == "gpt-6-luna" else real(self, **kw)
clear_built(m, job_id); owner.post(url, data=dict(CSRF, message="Again please."))
FakeOpenAI.create = real
with app.app_context():
    q = db.session.get(m.Quote, quote_id)
    check(len(q.options) == 3 and q.messages[-1].role == "assistant" and "went wrong" not in q.messages[-1].content, "when the new model refuses, OPENAI_MODEL builds the quote")
page = owner.get("/settings").get_data(as_text=True)
check("fell back to gpt-5-mini" in page and "is not available for this request" in page, "and Settings says it fell back, and why")

# the chat names OpenAI's words when every try is refused
check(m.describe_ai_error(BadRequestError("Invalid value for 'input'.")) == "OpenAI refused the request: Invalid value for 'input'.", "a refusal is explained in OpenAI's own words")
done()
