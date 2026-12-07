"""1.58.4 (beside test_quote_page_speed.py) — a quote opens from the database at once, however big the Pricing Sheet is. The page never waits on the search for
"likely matches" (at most MATCHES_PAGE_SECONDS); the matches it did not wait for are asked for by the open page a few seconds at
a time (/quotes/<id>/likely-matches) and kept on the quote, so the next open searches nothing. The full Services list is drawn
once, not once per unpriced item. The browser half checks the page asks for the rest and shows them."""
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in, skip  # noqa: E402

m = make_site()
app, db = m.app, m.db
owner = sign_in(m)
PARTS = ["breaker", "receptacle", "switch", "conduit", "wire", "fitting", "panel", "light", "box", "clamp", "strap", "lug"]

with app.app_context():
    for i, part in enumerate(PARTS):
        db.session.add(m.PriceItem(name="Square D %s model %d" % (part, i), lookup_key="speed-%d" % i, unit="ea", price=10 + i, labor_hours_per_unit=0.2))
    for i in range(40):
        db.session.add(m.Service(name="Service number %d" % i, category="General", description="x"))
    client = m.Client(first_name="Pat", last_name="Lee", email="pat@example.test"); db.session.add(client); db.session.flush()
    owner_id = m.User.query.filter_by(username="owner").first().id
    job = m.Job(client=client, title="Speed job", job_number=990, address_line1="1 Main St", city="Sunbury", state="PA", postal_code="17801")
    db.session.add(job); db.session.flush()
    quote = m.Quote(job=job, status="draft", option_count=1, created_by_user_id=owner_id, travel_origin_snapshot=m.get_dispatch_address(),
                    travel_destination_snapshot=job.job_address)
    db.session.add(quote); db.session.flush()
    option = m.QuoteOption(tier=m.quote_tiers(1)[0], title="Scope", bullets_json="[]"); quote.options.append(option)
    for i, part in enumerate(PARTS):
        option.lines.append(m.QuoteOptionService(service_name="Square D %s" % part, example_quantity="Pricing pending", multiplier=1, unit_price=0, position=i))
    db.session.commit()
    job_id, quote_id = job.id, quote.id

real_matches, searched = m.sheet_matches, []


def slow_matches(name, limit=3):            # a Pricing Sheet the size of Cooper's catalog on a slow server
    searched.append(name)
    time.sleep(0.4)
    return real_matches(name, limit)


m.sheet_matches = slow_matches
started = time.monotonic()
page = owner.get("/quoting/generate/%d" % job_id).get_data(as_text=True)
took = time.monotonic() - started
check(took < m.MATCHES_PAGE_SECONDS + 1.5 and len(searched) < len(PARTS), "the quote opens without waiting on every search (%.1f s, %d of %d searched)" % (took, len(searched), len(PARTS)))
check("Looking for likely matches on the Pricing Sheet" in page and 'data-matches-url="' in page, "the items not searched yet say so, and the page will ask for them")
check(page.count("Service number 7 ·") == 1, "the full Services list is on the page once, not once per item")

asks = 0
while True:
    r = owner.post("/quotes/%d/likely-matches" % quote_id, data=CSRF)
    asks += 1
    if r.status_code != 200 or not r.get_json()["left"] or asks > 20:
        break
check(r.status_code == 200 and r.get_json()["left"] == 0, "the page's asks find the rest (%d asks)" % asks)
check(sorted(set(searched)) == sorted("Square D %s" % p for p in PARTS), "every item was searched once")

searched.clear()
started = time.monotonic()
page = owner.get("/quoting/generate/%d" % job_id).get_data(as_text=True)
took = time.monotonic() - started
check(not searched and took < 1.5, "opening it again searches nothing: the matches are kept on the quote (%.2f s)" % took)
check("Looking for likely matches" not in page and 'data-matches-url="' not in page and "Square D breaker model 0" in page, "and shows them")

# a match kept on the quote that is no longer on the Pricing Sheet is not offered
with app.app_context():
    m.PriceItem.query.filter_by(lookup_key="speed-0").one().active = False
    db.session.commit()
page = owner.get("/quoting/generate/%d" % job_id).get_data(as_text=True)
check("Square D breaker model 0" not in page.split('id="needs-price"')[1].split("</section>")[0], "an item taken off the Pricing Sheet is not offered from the kept matches")

# an item priced drops off the kept matches; kept matches go stale after MATCHES_KEEP_HOURS
with app.app_context():
    q = db.session.get(m.Quote, quote_id)
    kept = m.kept_sheet_matches(q)
    check(len(kept) == len(PARTS), "the quote keeps one entry per unpriced item")
    q.sheet_matches_json = m.json.dumps({k: dict(v, at=v["at"] - m.MATCHES_KEEP_HOURS * 3600 - 1) for k, v in kept.items()})
    db.session.commit()
    check(not m.kept_sheet_matches(db.session.get(m.Quote, quote_id)), "kept matches older than %d hours are looked for again" % m.MATCHES_KEEP_HOURS)
m.sheet_matches = real_matches

# the browser half: the page asks for the rest by itself and shows them
try:
    from playwright.sync_api import sync_playwright
except ImportError:
    skip("Playwright is not installed: the browser half")
    done()

with app.app_context():
    q = db.session.get(m.Quote, quote_id)
    q.sheet_matches_json = ""
    m.PriceItem.query.filter_by(lookup_key="speed-0").one().active = True
    db.session.commit()
m.sheet_matches = slow_matches
app.config["TESTING"] = False
import logging  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402
logging.getLogger("werkzeug").setLevel(logging.ERROR)
server = make_server("127.0.0.1", 0, app, threaded=True)
threading.Thread(target=server.serve_forever, daemon=True).start()
BASE = "http://127.0.0.1:%d" % server.server_port
with app.app_context():
    user = m.User.query.filter_by(username="owner").first()
    user.set_password("a-long-password-1"); db.session.commit()

with sync_playwright() as pw:
    try:
        exe = os.environ.get("PW_CHROMIUM") or None
        browser = pw.chromium.launch(executable_path=exe) if exe else pw.chromium.launch()
    except Exception as exc:  # noqa: BLE001
        skip("no browser to drive (%s)" % str(exc).splitlines()[0][:120])
        done()
    pg = browser.new_page(viewport={"width": 1280, "height": 900})
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.goto(BASE + "/login")
    pg.fill("input[name=username]", "owner"); pg.fill("input[name=password]", "a-long-password-1"); pg.click("form button")
    started = time.monotonic()
    pg.goto(BASE + "/quoting/generate/%d" % job_id)
    check(time.monotonic() - started < 4 and pg.locator("[data-matches-pending]").count() > 0, "in the browser the quote opens at once, still looking for some matches")
    pg.wait_for_function("!document.querySelector('[data-matches-pending]')", timeout=30000)
    check(pg.locator(".sheet-pick").count() >= len(PARTS), "the page asked for the rest by itself and shows every likely match")
    card = pg.locator(".missing-service-card").first
    card.locator("summary").click()
    try:
        pg.wait_for_function("document.querySelector('.missing-service-card select[name=service_id]').options.length > 40", timeout=3000)
    except Exception:  # noqa: BLE001
        pass
    count = card.locator("select[name=service_id] option").count()
    check(count >= 41, "a repair form's Services list is filled from the page's one copy when it opens (%d choices)" % count)
    check(not errors, "no script errors%s" % ("" if not errors else ": " + "; ".join(errors[:3])))
    browser.close()
server.shutdown()
m.sheet_matches = real_matches
done()
