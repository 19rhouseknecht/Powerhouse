"""Only the newest build writes a quote. A build that was retired while it worked (the option count changed, Stop waiting,
or it was ended as stalled) throws its answer away instead of writing its options over the newer request, and never clears
a newer build's wait. Caden's saved prompt no longer says "three or six". Nothing calls OpenAI."""
import json
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in, skip_quote_setup  # noqa: E402

m = make_site()
skip_quote_setup(m)
os.environ["OPENAI_API_KEY"] = "test-key-not-used"
app, db = m.app, m.db
DB_FILE = app.config["SQLALCHEMY_DATABASE_URI"].replace("sqlite:///", "")
with app.app_context():
    caden = m.AiAgent.query.filter(db.func.lower(m.AiAgent.name) == "caden").first()
    check("three or six" not in caden.prompt and "1 to 10" in caden.prompt, "Caden's saved prompt says 1 to 10, not three or six")
    person = m.Client(first_name="Kim", last_name="Doe"); db.session.add(person); db.session.flush()
    job = m.Job(client=person, title="Generator", job_number=1004, description="Generator hookup.", address_line1="9 Oak Ln", city="Lititz", state="PA", postal_code="17543")
    item = m.PriceItem(name="Transfer switch", lookup_key="ts", unit="ea", price=400)
    db.session.add_all([job, item]); db.session.commit(); job_id, item_id = job.id, item.id
owner = sign_in(m)
url = "/quoting/generate/%d" % job_id
owner.get(url)
with app.app_context():
    quote_id = m.Quote.query.filter_by(job_id=job_id).first().id
DURING = []


class FakeOpenAI:
    def __init__(self, *a, **k):
        self.responses = self

    def create(self, **kw):
        name = kw.get("text", {}).get("format", {}).get("name")
        if name != "powerhouse_quote_plan":
            return type("R", (), {"output_text": "{}"})()
        if DURING:                                         # meanwhile, on another page: the office sets 2 options
            con = sqlite3.connect(DB_FILE); con.execute(DURING.pop(0), (quote_id,)); con.commit(); con.close()
        tiers = json.loads(kw["instructions"].split("REQUIRED_TIERS_IN_ORDER: ")[1].split("\n")[0])
        out = {"ready": True, "message": "Built %d." % len(tiers), "questions": [], "quote_title": "Gen", "introduction": "Hi.", "mike_question": "", "pricing_needed": [],
               "options": [{"tier": t, "title": "G %d" % n, "description": "x", "bullets": ["a", "b %d" % n], "services": [],
                            "items": [{"price_item_id": item_id, "quantity": 1 + n}], "direct_priced_items": [], "missing_services": []} for n, t in enumerate(tiers)]}
        return type("R", (), {"output_text": json.dumps(out), "model": kw.get("model")})()


m.OpenAI = FakeOpenAI
# a 6-option build is running when the office changes the count to 2 (that retires the running build)
DURING.append("UPDATE quote SET option_count = 2, ai_run = 'newer', ai_working_since = NULL, ai_heartbeat = NULL WHERE id = ?")
owner.post(url, data=dict(CSRF, message="Generator hookup, transfer switch."))
with app.app_context():
    q = db.session.get(m.Quote, quote_id)
    check(q.option_count == 2 and len(q.options) == 0 and not any(x.content.startswith("Built 6") for x in q.messages),
          "a build retired while it worked writes nothing: no 6 options over the 2 asked for")
# the next build is for 2
owner.post(url, data=dict(CSRF, message="Two options please."))
with app.app_context():
    q = db.session.get(m.Quote, quote_id)
    check([o.tier for o in sorted(q.options, key=lambda o: o.position)] == ["Economy", "Gold"] and any(x.content.startswith("Built 2") for x in q.messages),
          "the next build writes exactly the 2 options asked for")
# the option-count page retires a running build itself
with app.app_context():
    q = db.session.get(m.Quote, quote_id); q.options.clear()     # 1.108.0: only a draft with nothing built changes its count
    q.ai_working_since = m.datetime.utcnow(); q.ai_run = "running"; db.session.commit()
owner.post("/quotes/%d/option-count" % quote_id, data=dict(CSRF, option_count="3"))
with app.app_context():
    q = db.session.get(m.Quote, quote_id)
    check(q.option_count == 3 and q.ai_run != "running" and q.ai_working_since is None, "changing the count retires the build that is running")
    q.ai_working_since = m.datetime.utcnow(); q.ai_run = "running2"; db.session.commit()
owner.post("/quotes/%d/caden-stop" % quote_id, data=CSRF)
with app.app_context():
    check(db.session.get(m.Quote, quote_id).ai_run != "running2", "Stop waiting retires it too")
# a retired build finishing never clears a newer build's wait
with app.app_context():
    q = db.session.get(m.Quote, quote_id); q.ai_working_since = m.datetime.utcnow(); q.ai_run = "newest"; db.session.commit()
    m._caden_worker(quote_id, lambda job, quote: (_ for _ in ()).throw(m.CadenRetired()), run="old")
    q = db.session.get(m.Quote, quote_id)
    check(q.ai_working_since is not None and q.ai_run == "newest", "a retired build that ends never clears the newer build's wait")
done()
