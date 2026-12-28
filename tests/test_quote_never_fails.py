"""A quote is always built, and Caden never prices or picks a part. Whatever he sends back (a catalog item or a price he
made up, a service that is gone, the wrong number of tiers, two identical tiers, "not ready" with nothing to ask) the options
are saved with his Services, and every part he lists waits under Needs a price for the office to pick (never matched for it).
Only a question or an unreachable AI service stops a build. Caden is replaced by a script here; nothing calls OpenAI."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import clear_built, CSRF, check, done, make_site, sign_in, skip_quote_setup  # noqa: E402

m = make_site()
skip_quote_setup(m)
os.environ["OPENAI_API_KEY"] = "test-key-not-used"      # after make_site, which clears it; Caden is FakeOpenAI below
app, db = m.app, m.db
SCRIPT, SEEN = [], []


class FakeOpenAI:
    """Each call answers with the next scripted reply (a dict, or an exception to raise)."""
    def __init__(self, *args, **kwargs):
        self.responses = self

    def create(self, **kwargs):
        if kwargs.get("text", {}).get("format", {}).get("name") not in ("powerhouse_quote_plan", "powerhouse_quote_edit"):
            return type("Reply", (), {"output_text": "{}"})()          # the scope, wording and labor steps: nothing to add
        SEEN.append(kwargs)
        reply = SCRIPT.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return type("Reply", (), {"output_text": json.dumps(reply)})()


m.OpenAI = FakeOpenAI


def option(tier, title, bullets, items=(), services=(), direct=(), missing=()):
    return {"tier": tier, "title": title, "description": "What the homeowner gets.", "bullets": list(bullets),
            "services": list(services), "items": list(items), "direct_priced_items": list(direct), "missing_services": list(missing)}


def reply(options, ready=True, pricing=(), questions=(), message="Here are the options."):
    return {"ready": ready, "message": message, "questions": list(questions), "quote_title": "Lighting update — Service Options",
            "introduction": "A few ways to brighten the shop.", "mike_question": "", "options": options, "pricing_needed": list(pricing)}


with app.app_context():
    person = m.Client(first_name="Ann", last_name="Lee")
    db.session.add(person); db.session.flush()
    job = m.Job(client=person, title="Shop lighting", job_number=700, description="Replace old fluorescent fixtures in the shop.",
                address_line1="1 Main St", city="Lancaster", state="PA", postal_code="17601")
    ballast = m.PriceItem(name="LED retrofit kit", lookup_key="led retrofit kit", unit="ea", price=40, labor_hours_per_unit=.5)
    db.session.add_all([job, ballast]); db.session.commit()
    job_id, kit_id = job.id, ballast.id

client = sign_in(m)
client.get("/quoting/generate/%d" % job_id)
with app.app_context():
    quote = m.Quote.query.filter_by(job_id=job_id).first()
    quote.option_count = 3
    db.session.commit()
    quote_id = quote.id
    tiers = m.quote_tiers(3)


def send(text, keep=False):
    if not keep:
        clear_built(m, job_id)
    return client.post("/quoting/generate/%d" % job_id, data=dict(CSRF, message=text), follow_redirects=True).get_data(as_text=True)


def state():
    with app.app_context():
        q = db.session.get(m.Quote, quote_id)
        return {"options": [(o.tier, [(l.service_name, l.multiplier, l.is_missing) for l in o.lines]) for o in q.options],
                "messages": [msg.content for msg in q.messages], "missing": q.has_missing_pricing, "needed": q.pricing_needed}


# 1. parts are listed for the office: a catalog item or a price Caden made up is never used, nothing is matched for him
SCRIPT.append(reply([
    option(tiers[0], "Tube swap", ["Replace tubes"], direct=[{"name": "Tube set", "quantity": 6, "unit": "ea", "material_unit_price": 18.5, "labor_hours_per_unit": .25,
                                                              "create_in_price_sheet": False, "source_message": "x"}],
           missing=[{"name": "LED retrofit kit", "quantity": 6, "unit": "ea"}]),
    option(tiers[1], "LED retrofit", ["Install LED retrofit kits"], items=[{"price_item_id": kit_id, "quantity": 6}],
           missing=[{"name": "LED retrofit kit", "quantity": 8, "unit": "ea"}]),
    option(tiers[2], "New fixtures", ["Install new LED fixtures"], missing=[{"name": "4 ft LED wraparound fixture", "quantity": 6, "unit": "ea"}])]))
page = send("Quote the shop lighting")
st = state()
check(len(st["options"]) == 3 and not any("couldn" in msg.lower() for msg in st["messages"]), "the quote is built, all 3 options")
check(all(not any(name == "Tube set" for name, *_ in lines) for _, lines in st["options"]), "a price Caden made up is never used")
with app.app_context():
    q = db.session.get(m.Quote, quote_id)
    check(not any(l.price_item_id for o in q.options for l in o.lines), "a catalog item Caden named is never used: he does not pick parts")
check(("LED retrofit kit", 6.0, True) in st["options"][0][1] and ("LED retrofit kit", 8.0, True) in st["options"][1][1],
      "every part he lists waits for the office with its quantity, even one that matches the Pricing Sheet exactly")
check(st["missing"] and "not priced from the Pricing Sheet yet" in page, "so the draft shows Needs a price and cannot be confirmed yet")
check('value="kit"' not in page and "Use this" in page, "the office picks each part: likely matches are offered with Use this")
SEEN_PLAN = [k for k in SEEN if k.get("text", {}).get("format", {}).get("name") == "powerhouse_quote_plan"]
check('"material_unit_price"' not in SEEN_PLAN[-1]["instructions"] and '"price_item_id"' not in SEEN_PLAN[-1]["instructions"]
      and "never pick a catalog item" in SEEN_PLAN[-1]["instructions"].lower(), "Caden is never sent the Pricing Sheet, and is told not to pick parts")

# 2. the office picks: Use this on each part
with app.app_context():
    rows = m.pricing_needed_rows(db.session.get(m.Quote, quote_id))
r = client.post("/quoting/pricing/new", data=dict(CSRF, name="4 ft LED wraparound fixture", category="Lighting", unit="ea", price="64", labor_hours_per_unit=".75",
                                                   next="/quoting/generate/%d#needs-price" % job_id))
with app.app_context():
    new_id = m.PriceItem.query.filter_by(name="4 ft LED wraparound fixture").one().id
for i, row in enumerate(rows):
    client.post("/quotes/%d/use-sheet-item" % quote_id, data=dict(CSRF, **{"key_%d" % i: row["key"]}, pick="%d:%s" % (i, new_id if "wraparound" in row["name"] else kit_id)))
st = state()
page = client.get("/quoting/generate/%d" % job_id).get_data(as_text=True)
check(not st["missing"] and "Confirm &amp; save" in page, "once the office picked every part, the quote can be confirmed")

# 3. a service that is gone, a missing tier, two identical tiers: built anyway, with notes
broken = reply([
    option(tiers[0], "Basic", ["Replace tubes"], services=[{"service_id": 9999, "multiplier": 1}]),
    option(tiers[0], "Basic again", ["Replace tubes"], services=[{"service_id": 9999, "multiplier": 1}])])
SCRIPT.extend([broken, broken])          # the app asks Caden to fix it once; he sends the same thing back
send("Try again with fewer options")
st = state()
check(len(st["options"]) == 3 and [t for t, _ in st["options"]] == tiers, "the wrong number of tiers still gives all 3, in order")
check(any("not in the library" in msg for msg in st["messages"]), "a service that is gone is marked to price, and said")
check(any("was not finished" in msg for msg in st["messages"]), "a tier Caden left out is a placeholder to finish, and said")

# 4. "not ready" with nothing to ask: Caden is told to build it, and does
SCRIPT.append(reply([], ready=False))
SCRIPT.append(reply([option(tiers[0], "A", ["Replace tubes"], missing=[{"name": "Tube", "quantity": 1, "unit": "ea"}]),
                     option(tiers[1], "B", ["Install LED retrofit kits"], missing=[{"name": "Kit", "quantity": 3, "unit": "ea"}]),
                     option(tiers[2], "C", ["Install LED retrofit kits throughout"], missing=[{"name": "Kit", "quantity": 6, "unit": "ea"}])]))
send("Just do it")
st = state()
check(len(SEEN[-1]["input"]) and "Build all the options now" in SEEN[-1]["input"][-1]["content"], "a dead-end answer is followed by 'build it now'")
check(len(st["options"]) == 3, "and the options are built")

# 5. a question is still allowed
SCRIPT.append(reply([], ready=False, questions=["Are the fixtures 4 ft or 8 ft?"], message="One quick question first."))
send("Rebuild for the back room", keep=True)        # 1.108.0: on a built quote a message is an edit, never a rebuild
st = state()
check(st["messages"][-1].startswith("One quick question first.") and len(st["options"]) == 3, "Caden can still ask one question; the last draft stays")

# 6. a restatement is not listed twice; Not needed removes an item the quote already covers
SCRIPT.append(reply([
    option(tiers[0], "Dimmers", ["Install dimmers"], missing=[{"name": "LED-compatible dimmer switch (kitchen)", "quantity": 1, "unit": "ea"},
                                                              {"name": "Supply & install LED-compatible dimmer switches", "quantity": 2, "unit": "ea"},
                                                              {"name": "Ceiling access panel", "quantity": 1, "unit": "ea"}]),
    option(tiers[1], "B", ["Install LED kits"], missing=[{"name": "LED-compatible dimmer switch (kitchen)", "quantity": 2, "unit": "ea"}]),
    option(tiers[2], "C", ["Install LED kits throughout"], missing=[{"name": "LED-compatible dimmer switch (kitchen)", "quantity": 3, "unit": "ea"}])]))
send("Add dimmers")
with app.app_context():
    rows = m.pricing_needed_rows(db.session.get(m.Quote, quote_id))
names = [row["name"] for row in rows]
check(sorted(names) == ["Ceiling access panel", "LED-compatible dimmer switch (kitchen)"], "a restatement is not listed twice: %s" % names)
dimmer = names.index("LED-compatible dimmer switch (kitchen)")
client.post("/quotes/%d/use-sheet-item" % quote_id, data=dict(CSRF, **{"key_%d" % dimmer: rows[dimmer]["key"]}, pick="%d:%s" % (dimmer, kit_id)))
panel = 1 - dimmer
client.post("/quotes/%d/use-prices" % quote_id, data=dict(CSRF, count="2", **{"key_%d" % panel: rows[panel]["key"], "name_%d" % panel: rows[panel]["name"], "skip_%d" % panel: "1"}))
st = state()
check(not st["missing"] and not any(name == "Ceiling access panel" for _, lines in st["options"] for name, *_ in lines), "Not needed removes an item the quote already covers; the quote is ready")

# 7. only an unreachable AI service stops a build, and it says so plainly
SCRIPT.append(ConnectionError("network down"))
send("One more change", keep=True)
st = state()
check("nothing changed" in st["messages"][-1] and len(st["options"]) == 3, "an AI outage says so; the draft is untouched")
done()
