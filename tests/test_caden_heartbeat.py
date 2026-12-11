"""Caden reports in before every AI step, so a build that stopped (the web app restarted under it, for example while an
update was deployed) is noticed within CADEN_QUIET_MINUTES instead of after CADEN_STALE_MINUTES; a slow build that keeps
reporting in is left to finish; "Stop waiting" ends the wait at once. Nothing calls OpenAI."""
import json
import os
import sqlite3
import sys
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in, skip_quote_setup  # noqa: E402

m = make_site()
skip_quote_setup(m)
os.environ["OPENAI_API_KEY"] = "test-key-not-used"
app, db = m.app, m.db
DB_FILE = app.config["SQLALCHEMY_DATABASE_URI"].replace("sqlite:///", "")
with app.app_context():
    person = m.Client(first_name="Kim", last_name="Doe"); db.session.add(person); db.session.flush()
    job = m.Job(client=person, title="Lights", job_number=1001, description="Lights.", address_line1="9 Oak Ln", city="Lititz", state="PA", postal_code="17543")
    wafer = m.PriceItem(name="6in LED wafer light", lookup_key="wafer", unit="ea", price=24, labor_hours_per_unit=0.5)
    db.session.add_all([job, wafer]); db.session.commit(); job_id, wafer_id = job.id, wafer.id
owner = sign_in(m)
url = "/quoting/generate/%d" % job_id
owner.get(url)
with app.app_context():
    q = m.Quote.query.filter_by(job_id=job_id).first(); q.option_count = 3; db.session.commit(); quote_id = q.id

# a build that keeps reporting in
BEATS = []


class FakeOpenAI:
    def __init__(self, *a, **k):
        self.responses = self

    def create(self, **kw):
        con = sqlite3.connect(DB_FILE); BEATS.append(con.execute("SELECT ai_heartbeat FROM quote WHERE id=?", (quote_id,)).fetchone()[0]); con.close()
        name = kw.get("text", {}).get("format", {}).get("name")
        if name != "powerhouse_quote_plan":
            return type("R", (), {"output_text": "{}"})()
        tiers = json.loads(kw["instructions"].split("REQUIRED_TIERS_IN_ORDER: ")[1].split("\n")[0])
        out = {"ready": True, "message": "Built.", "questions": [], "quote_title": "Lights", "introduction": "Hi.", "mike_question": "", "pricing_needed": [],
               "options": [{"tier": t, "title": "L %d" % n, "description": "x", "bullets": ["a", "b %d" % n], "services": [],
                            "items": [{"price_item_id": wafer_id, "quantity": 4 + 2 * n}], "direct_priced_items": [], "missing_services": []} for n, t in enumerate(tiers)]}
        return type("R", (), {"output_text": json.dumps(out), "model": kw.get("model")})()


m.OpenAI = FakeOpenAI
owner.post(url, data=dict(CSRF, message="Lights please."))
check(len(BEATS) >= 1 and all(BEATS), "Caden reports in before every AI step (%d beats)" % len(BEATS))
with app.app_context():
    q = db.session.get(m.Quote, quote_id)
    check(len(q.options) == 3 and q.ai_working_since is None and q.ai_heartbeat is None, "and when he is done the wait is cleared")


def set_times(started, beat):
    with app.app_context():
        q = db.session.get(m.Quote, quote_id)
        q.ai_working_since = datetime.utcnow() - timedelta(minutes=started)
        q.ai_heartbeat = datetime.utcnow() - timedelta(minutes=beat) if beat is not None else None
        db.session.commit()


set_times(10, 1)
check(owner.get("/quotes/%d/caden-status" % quote_id).json["working"], "a 10-minute build that reported in a minute ago is still working")
set_times(8, 7)
check(not owner.get("/quotes/%d/caden-status" % quote_id).json["working"], "a build silent for 7 minutes (the web app restarted under it) is ended")
with app.app_context():
    check("may have stopped" in db.session.get(m.Quote, quote_id).messages[-1].content, "and the chat says to send the message again")
set_times(2, None)
check(owner.get("/quotes/%d/caden-status" % quote_id).json["working"], "a build that just started is working")
page = owner.get(url).get_data(as_text=True)
check("Stop waiting" in page, "the working message has Stop waiting")
owner.post("/quotes/%d/caden-stop" % quote_id, data=CSRF)
with app.app_context():
    q = db.session.get(m.Quote, quote_id)
    check(q.ai_working_since is None and "stopped waiting" in q.messages[-1].content, "Stop waiting ends the wait at once")
# a build that only looked stalled (a long search) still delivers its options when it finishes
SLOW = []
real = FakeOpenAI.create
def slow(self, **kw):
    if kw.get("text", {}).get("format", {}).get("name") == "powerhouse_quote_plan" and not SLOW:
        SLOW.append(1)
        con = sqlite3.connect(DB_FILE)
        con.execute("UPDATE quote SET ai_heartbeat = ?, ai_working_since = ? WHERE id = ?",
                    ((datetime.utcnow() - timedelta(minutes=9)).isoformat(" "), (datetime.utcnow() - timedelta(minutes=9)).isoformat(" "), quote_id))
        con.commit(); con.close()
        with app.app_context():                      # another page decides he stopped (its own session)
            other = db.session.get(m.Quote, quote_id); db.session.refresh(other)
            SLOW.append(m.caden_busy(other))
    return real(self, **kw)
FakeOpenAI.create = slow
with app.app_context():
    for o in list(db.session.get(m.Quote, quote_id).options):
        db.session.delete(o)
    db.session.commit()
m.CADEN_BEAT_EVERY = 0
owner.post(url, data=dict(CSRF, message="Again please."))
FakeOpenAI.create = real
with app.app_context():
    q = db.session.get(m.Quote, quote_id)
    check(SLOW[-1] is False and len(q.options) == 3, "a build the page gave up on, but still working, still writes its options when it finishes")
done()
