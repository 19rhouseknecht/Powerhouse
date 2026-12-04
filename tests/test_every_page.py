"""1.58.1 — no page on the site answers "Internal Server Error". Every page (every GET address the app has) is opened with
real-looking records: a residential and a commercial quote with options and lines, bid documents and their review, a job
with terms and invoices, a quick quote, services, Pricing Sheet items. Opened by an admin and by a crew member; for every
record id it is opened with an id that exists and with one that doesn't. A page may say "not found" or "not allowed"; it may
never fail. A new page is checked by itself (it is read from the app's own list of addresses)."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in  # noqa: E402

m = make_site()
app, db = m.app, m.db
app.config["PROPAGATE_EXCEPTIONS"] = False          # a failure answers 500, as on the live site
owner = sign_in(m)
crew = sign_in(m, "crew", admin=False)

with app.app_context():
    owner_id = m.User.query.filter_by(username="owner").first().id
    service = m.Service(name="Generator hookup", category="Generators", description="Hook up the generator")
    item = m.PriceItem(name="150A 3-pole breaker", lookup_key="150a-3-pole-breaker-pages", unit="ea", price=400, labor_hours_per_unit=1.5,
                       cooper_part_number="QOB3150", product_url="https://www.cooperelectric.com/p/QOB3150")
    db.session.add_all([service, item]); db.session.flush()
    client = m.Client(first_name="Pat", last_name="Lee", email="pat@example.test", phone="570-555-0100", address_line1="1 Main St",
                      city="Sunbury", state="PA", postal_code="17801", company_name="Lee Holdings")
    db.session.add(client); db.session.flush()
    jobs, quotes = {}, {}
    for number, kind in ((900, "residential"), (901, "commercial")):
        job = m.Job(client=client, title="%s job" % kind.title(), job_number=number, description="200 amp service upgrade and a generator",
                    address_line1="1 Main St", city="Sunbury", state="PA", postal_code="17801", drive_minutes=40, drive_distance_miles=30,
                    status="working_quote")
        db.session.add(job); db.session.flush()
        quote = m.Quote(job=job, status="draft", kind=kind, option_count=1 if kind == "commercial" else 3, title="Options",
                        created_by_user_id=owner_id, travel_origin_snapshot="x", travel_destination_snapshot=job.job_address)
        db.session.add(quote); db.session.flush()
        quote.messages.append(m.QuoteMessage(role="user", content="Upgrade the service"))
        for position, tier in enumerate(m.quote_tiers(quote.option_count)):
            option = m.QuoteOption(tier=tier, title="%s option" % tier, description="Scope", bullets_json='["New panel"]', position=position)
            quote.options.append(option)
            option.lines.append(m.QuoteOptionService(price_item=item, service_name=item.name, example_quantity="1 ea", multiplier=2, unit_price=0,
                                                     material_unit_price=400, labor_hours_per_unit=1.5, labor_rate_snapshot=m.get_labor_rate(), position=0))
            option.lines.append(m.QuoteOptionService(service=service, service_name=service.name, example_quantity="1", multiplier=1, unit_price=900,
                                                     position=1))
            option.lines.append(m.QuoteOptionService(service=None, service_name="Item to price", example_quantity="Pricing pending", multiplier=3,
                                                     unit_price=0, position=2))
        jobs[kind], quotes[kind] = job, quote
    commercial = quotes["commercial"]
    commercial.bid_review_json = json.dumps({"summary": "Package E", "watch_out": [{"kind": "missing", "title": "MTS", "detail": "Not priced", "where": "§10"}],
                                             "lines": [{"name": "4/0 THHN", "quantity": 400, "unit": "ft", "note": ""}], "title": "Package E",
                                             "description": "", "bullets": [], "read_at": "Dec 4", "documents": ["rfq.txt"]})
    db.session.commit()
    ids = {"job_id": jobs["commercial"].id, "quote_id": commercial.id, "client_id": client.id, "service_id": service.id, "item_id": item.id}
    res_ids = dict(ids, job_id=jobs["residential"].id, quote_id=quotes["residential"].id)

# bid documents and a confirmed option with terms and invoices, made the way the office makes them
owner.post("/quotes/%d/documents" % ids["quote_id"], data=dict(CSRF, documents=(__import__("io").BytesIO(b"RFQ Package E\nTwo feeders"), "rfq.txt")),
           content_type="multipart/form-data")
with app.app_context():
    doc = m.QuoteDocument.query.first()
    ids["doc_id"] = doc.id if doc else 1
    agent = m.Agent.query.first() if hasattr(m, "Agent") else None
    if agent is not None:
        ids["agent_id"] = agent.id
    training = m.Training.query.first() if hasattr(m, "Training") else None
    if training is not None:
        ids["training_id"] = training.id

rules = sorted({(r.rule, r.endpoint, tuple(sorted(r.arguments))) for r in app.url_map.iter_rules()
                if "GET" in r.methods and r.endpoint not in ("static", "logout")})          # signing out would end the crawl
check(len(rules) > 60, "the app's own list of pages is read (%d addresses)" % len(rules))

MISSING = {"filename": "nothing-here.png", "token": "not-a-real-token"}


def fill(rule, values):
    url = rule
    for name in __import__("re").findall(r"<(?:[^:<>]+:)?([^<>]+)>", rule):
        url = __import__("re").sub(r"<(?:[^:<>]+:)?%s>" % name, str(values.get(name, MISSING.get(name, 999999))), url)
    return url


failed = []
opened = 0
for rule, endpoint, arguments in rules:
    variants = [ids] if not arguments else [ids, res_ids, {}]          # {}: every id one that doesn't exist
    for who, browser in (("admin", owner), ("crew", crew)):
        for values in variants:
            url = fill(rule, values)
            response = browser.get(url)
            opened += 1
            if response.status_code >= 500:
                failed.append("%s %s (%s) -> %d" % (who, url, endpoint, response.status_code))
            if not arguments:
                break
for line in failed:
    print("      " + line)
check(not failed, "no page fails: %d page opens, %d answered 500" % (opened, len(failed)))
with app.app_context():
    errors = m.server_errors(200)
check(not errors, "and no server error was recorded%s" % ("" if not errors else ": " + "; ".join(e["error"] for e in errors[:5])))

# while a quote is being built (Caden's session holding the database), Caden's heartbeat never waits on it
import time  # noqa: E402
with app.app_context():
    q = db.session.get(m.Quote, ids["quote_id"])
    q.ai_working_since = m.datetime.utcnow()
    q.title = "Being built"
    db.session.flush()                                    # this session now holds SQLite's write lock
    check(m.session_is_writing(), "a session that has flushed is seen holding the write lock")
    m.CADEN_BEAT.quote_id, m.CADEN_BEAT.last = q.id, 0.0
    started = time.monotonic()
    m.caden_beat()
    m.caden_stage("Saving the options")
    check(time.monotonic() - started < 1, "the heartbeat and stage line skip instead of waiting 30 s on their own build's lock")
    m.CADEN_BEAT.quote_id = None
    db.session.rollback()
with app.app_context():
    m.CADEN_BEAT.quote_id, m.CADEN_BEAT.last = ids["quote_id"], 0.0
    check(not m.session_is_writing() and m.side_write("UPDATE quote SET ai_stage = 'x' WHERE id = :i", {"i": ids["quote_id"]}),
          "with nothing held, the heartbeat is written")
    m.CADEN_BEAT.quote_id = None

# a whole commercial build through the page, the way the office does it, is quick and never stalls the database
class Reply:
    def __init__(self, data):
        self.output_text = json.dumps(data)


def fake(client, **args):
    tiers = m.quote_tiers(1)
    return Reply({"ready": True, "message": "Built.", "questions": [], "quote_title": "Package E", "introduction": "",
                  "options": [{"tier": t, "title": "Scope", "description": "d", "bullets": ["a"],
                               "services": [{"service_id": ids["service_id"], "name": "Generator hookup", "quantity": 1}],
                               "parts": [{"name": "150A 3-pole breaker", "quantity": 2, "unit": "ea"}]} for t in tiers]})


m.ask_quote_model, m.OpenAI = fake, (lambda **kw: object())
os.environ["OPENAI_API_KEY"] = "test-key"
warnings = []
real_warning = app.logger.warning
app.logger.warning = lambda message, *a, **k: warnings.append(str(message)) or real_warning(message, *a, **k)
started = time.monotonic()
r = owner.post("/quoting/generate/%d" % ids["job_id"], data=dict(CSRF, message="Build the generator package"))
took = time.monotonic() - started
app.logger.warning = real_warning
os.environ.pop("OPENAI_API_KEY", None)
check(r.status_code == 302 and "/quoting/generate/" in r.headers.get("Location", ""), "Generate quote on a commercial job answers")
check(took < 20 and not [w for w in warnings if "heartbeat" in w], "the build never waits on its own lock (%.1f s)" % took)
page = owner.get("/quoting/generate/%d" % ids["job_id"])
check(page.status_code == 200 and "Generator hookup" in page.get_data(as_text=True), "and the quote page opens with the built option")
done()
