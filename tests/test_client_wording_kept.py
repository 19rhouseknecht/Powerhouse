"""1.105.1 (the user, Dec 21, 2026): "when i add things in the autoquoter manually like a service or an item to an option with client facing
wording it isnt adding that to the client facing text for the quote?" It was added, then a save sent before the page caught up (another box
changed while the line was being added; live saves take seconds) put the old bullets back over it, and added the line a second time."""
import json
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in, skip, skip_quote_setup  # noqa: E402

m = make_site()
app, db = m.app, m.db
skip_quote_setup(m)
owner = sign_in(m)
WORDS = "Install a new ground-fault protected outlet"
FAN = "Install a customer-supplied ceiling fan on a fan-rated box"

with app.app_context():
    me = m.User.query.filter_by(username="owner").first().id
    plug = m.PriceItem(name="GFCI receptacle 20A", lookup_key="gfci-20a", unit="ea", price=30, client_line=WORDS)
    fan = m.Service(name="Ceiling fan install", category="Fans", example_quantity="1 fan", estimated_labor_hours=1.5, client_lines_json=json.dumps([FAN]))
    db.session.add_all([plug, fan])
    c = m.Client(first_name="Pat", last_name="Lee"); db.session.add(c); db.session.flush()
    job = m.Job(client=c, title="Panel", job_number=982, address_line1="1 Main St", city="Sunbury", state="PA", postal_code="17801", kind="residential")
    db.session.add(job); db.session.flush()
    q = m.Quote(job=job, created_by_user_id=me, kind="residential", status="draft", option_count=2, travel_origin_snapshot="",
                travel_destination_snapshot="", setup_confirmed_at=m.datetime.utcnow(), travel_minutes_snapshot=0, travel_cost_snapshot=0)
    db.session.add(q); db.session.flush()
    for pos, t in enumerate(["Silver", "Gold"]):
        o = m.QuoteOption(tier=t, title=t, position=pos, bullets_json=json.dumps(["Permit and inspection"])); q.options.append(o)
        o.lines.append(m.QuoteOptionService(service_name="Wire", example_quantity="1", multiplier=1, unit_price=10, material_unit_price=10,
                                            labor_rate_snapshot=100, position=0))
    db.session.commit()
    job_id, plug_id, fan_id = job.id, plug.id, fan.id
    oids = [o.id for o in sorted(q.options, key=lambda o: o.position)]
    wire = {o.id: o.lines[0].id for o in q.options}


def bullets(i):
    with app.app_context():
        db.session.expire_all()
        return db.session.get(m.QuoteOption, oids[i]).bullets


def lines(i):
    with app.app_context():
        db.session.expire_all()
        return [l.service_name for l in db.session.get(m.QuoteOption, oids[i]).lines]


def post(i, **form):
    base = dict(CSRF, title="Gold", description="", **{"line_id[]": str(wire[oids[i]]), "line_name[]": "Wire", "line_quantity[]": "1",
                                                        "line_material[]": "10", "line_labor_hours[]": "0"})
    base.update(form)
    return owner.post("/quote-options/%d/edit" % oids[i], data=base, headers={"X-Autosave": "1"})


# ======== a save that left the bullets box alone keeps the wording just added ========
drawn = json.dumps(["Permit and inspection"])
post(1, bullets="Permit and inspection", bullets_was=drawn, new_line_name="GFCI receptacle 20A", new_line_item=str(plug_id), new_line_quantity="1",
     new_line_material="30", new_line_labor_hours="0")
check(bullets(1) == ["Permit and inspection", WORDS], "adding an item with wording puts its wording in: %s" % bullets(1))
post(1, description="Quick words", bullets="Permit and inspection", bullets_was=drawn)      # the old page's next save
check(bullets(1) == ["Permit and inspection", WORDS], "a save from the page before it caught up never takes the wording out: %s" % bullets(1))
post(1, bullets="Permit and inspection\nCheck every outlet", bullets_was=drawn)
check(bullets(1) == ["Permit and inspection", "Check every outlet", WORDS], "a bullets box changed on that page keeps the office's change and the wording: %s" % bullets(1))
now = json.dumps(bullets(1))
post(1, bullets="Permit and inspection\nCheck every outlet", bullets_was=now)
check(bullets(1) == ["Permit and inspection", "Check every outlet"], "a line the office takes out of the box it saw stays out: %s" % bullets(1))
post(1, bullets="Only this")
check(bullets(1) == ["Only this"], "a post without bullets_was sets them as typed, as before")

# ======== taking the item off and adding it again brings its wording again ========
with app.app_context():
    gfci_line = [l.id for l in db.session.get(m.QuoteOption, oids[1]).lines if l.price_item_id == plug_id][0]
post(1, bullets="Only this", bullets_was=json.dumps(["Only this"]), delete_line_ids=str(gfci_line),
     **{"line_id[]": [str(wire[oids[1]]), str(gfci_line)], "line_name[]": ["Wire", "GFCI receptacle 20A"], "line_quantity[]": ["1", "1"],
        "line_material[]": ["10", "30"], "line_labor_hours[]": ["0", "0"]})
with app.app_context():
    state = db.session.get(m.QuoteOption, oids[1]).client_wording
check("GFCI receptacle 20A" not in lines(1) and state["sources"] == [] and WORDS not in state["lines"], "removing the item forgets it gave its wording")
post(1, bullets="Only this", bullets_was=json.dumps(["Only this"]), new_line_name="GFCI receptacle 20A", new_line_item=str(plug_id),
     new_line_quantity="1", new_line_material="30", new_line_labor_hours="0")
check(bullets(1) == ["Only this", WORDS], "adding it again brings its wording again: %s" % bullets(1))
page = owner.get("/quoting/generate/%d" % job_id).get_data(as_text=True)
check('name="bullets_was"' in page, "the option's form carries the bullets as drawn")

# ======== in a browser, with slow saves like the live site ========
try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None
chrome = os.environ.get("PW_CHROMIUM")
if sync_playwright is None or not chrome or not os.path.exists(chrome):
    skip("the browser half (no Playwright or PW_CHROMIUM)")
else:
    from werkzeug.serving import make_server

    def slow_like_live(environ, start_response):       # a save takes a while, as on the live site
        if environ.get("REQUEST_METHOD") == "POST" and "/quote-options/" in environ.get("PATH_INFO", ""):
            time.sleep(1.5)
        return app.wsgi_app(environ, start_response)
    with app.app_context():
        o = db.session.get(m.QuoteOption, oids[0])
        o.bullets_json = json.dumps(["Permit and inspection"]); db.session.commit()
    server = make_server("127.0.0.1", 0, slow_like_live, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d" % server.server_port
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=chrome)
            page = browser.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(base + "/login")
            page.fill("input[name=username]", "owner"); page.fill("input[name=password]", "a-long-password-1")
            page.click("button[type=submit]"); page.wait_for_load_state()
            page.goto(base + "/quoting/generate/%d" % job_id)
            art = page.locator("#option-%d" % oids[0])
            art.locator("[data-new-name]").fill("GFCI")
            art.locator("[data-new-menu] >> text=GFCI receptacle 20A").first.click()
            box = art.locator("textarea[name=description]")
            box.click(); box.fill("Quick words"); box.press("Tab")              # another box changed while the line is being added
            page.wait_for_function("() => document.querySelector('#option-%d textarea[name=bullets]').value.indexOf('ground-fault') >= 0" % oids[0], timeout=20000)
            check(bullets(0) == ["Permit and inspection", WORDS], "in a browser: the wording stays when another box is changed during the save: %s" % bullets(0))
            check(lines(0).count("GFCI receptacle 20A") == 1, "in a browser: and the item is added once: %s" % lines(0))
            with app.app_context():
                check(db.session.get(m.QuoteOption, oids[0]).description == "Quick words", "in a browser: the other box's change is saved too")
            check(not errors, "in a browser: no script errors" + ("" if not errors else ": " + "; ".join(errors[:3])))
            browser.close()
    finally:
        server.shutdown()

done()
