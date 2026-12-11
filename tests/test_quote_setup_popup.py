"""1.85.0 (the user, Dec 11, 2026): "in generate a quote make the number of options selector and the residential commercial selector to popup on
screen and make you confirm what it is before any quoting can be done. you cant click off the popup you have to confirm"."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in, skip  # noqa: E402

m = make_site()
os.environ["OPENAI_API_KEY"] = "test-key-not-used"
app, db = m.app, m.db
owner = sign_in(m)

with app.app_context():
    person = m.Client(first_name="Ann", last_name="Ray"); db.session.add(person); db.session.flush()
    job = m.Job(client=person, title="Office lights", job_number=985, description="Lights.", address_line1="2 Elm St", city="Lititz", state="PA", postal_code="17543")
    db.session.add(job); db.session.commit(); job_id = job.id

page = owner.get("/quoting/generate/%d" % job_id).get_data(as_text=True)
check("data-quote-setup" in page and "Confirm and start quoting" in page, "a new quote opens with the popup")
with app.app_context():
    quote = m.Quote.query.filter_by(job_id=job_id).first(); quote_id = quote.id
    check(m.quote_needs_setup(quote), "and needs it confirmed")

calls = []
m.start_caden = lambda *a, **k: calls.append(a)
r = owner.post("/quoting/generate/%d" % job_id, data=dict(CSRF, message="Six recessed lights"), follow_redirects=True)
check(not calls and m.SETUP_FIRST in r.get_data(as_text=True), "nothing quotes before it is confirmed")
with app.app_context():
    check(not [x for x in db.session.get(m.Quote, quote_id).messages if x.role == "user"], "and the message is not kept")

r = owner.post("/quotes/%d/setup" % quote_id, data=dict(CSRF, kind="", option_count="3"), follow_redirects=True)
with app.app_context():
    check(db.session.get(m.Quote, quote_id).setup_confirmed_at is None, "both must be picked")

owner.post("/quotes/%d/setup" % quote_id, data=dict(CSRF, kind="commercial", option_count="2"))
with app.app_context():
    q = db.session.get(m.Quote, quote_id)
    check(q.kind == "commercial" and q.option_count == 2 and q.setup_confirmed_at is not None, "Confirm keeps the kind and the number as picked")
    check(not m.quote_needs_setup(q), "and quoting may start")
page = owner.get("/quoting/generate/%d" % job_id).get_data(as_text=True)
check("data-quote-setup" not in page, "the popup does not come back")
owner.post("/quoting/generate/%d" % job_id, data=dict(CSRF, message="Six recessed lights"))
check(len(calls) == 1, "now a message goes to Caden")

# a draft that already has options (built before this) never asks
with app.app_context():
    person = m.Client(first_name="Bo", last_name="Fox"); db.session.add(person); db.session.flush()
    job2 = m.Job(client=person, title="Panel", job_number=986, address_line1="3 Elm St", city="Lititz", state="PA", postal_code="17543")
    db.session.add(job2); db.session.flush()
    me = m.User.query.filter_by(username="owner").first()
    q2 = m.Quote(job=job2, created_by_user_id=me.id, status="draft", option_count=1, travel_origin_snapshot="", travel_destination_snapshot="")
    q2.options.append(m.QuoteOption(tier="Recommended", title="Panel", bullets_json="[]", position=0))
    db.session.add(q2); db.session.commit(); job2_id = job2.id
    check(not m.quote_needs_setup(q2), "a draft already built is not asked again")

# the browser: no way off the popup but Confirm
with app.app_context():
    person = m.Client(first_name="Cy", last_name="Lo"); db.session.add(person); db.session.flush()
    job3 = m.Job(client=person, title="Shop", job_number=987, address_line1="4 Elm St", city="Lititz", state="PA", postal_code="17543")
    db.session.add(job3); db.session.commit(); job3_id = job3.id
try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None
if sync_playwright is None:
    skip("browser check: Playwright is not installed")
else:
    import threading
    from werkzeug.serving import make_server
    server = make_server("127.0.0.1", 0, app); port = server.server_port
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d" % port
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.environ.get("PW_CHROMIUM") or None)
            page = browser.new_page()
            page.goto(base + "/login")
            page.fill('input[name="username"]', "owner"); page.fill('input[name="password"]', "a-long-password-1")
            page.click('button[type="submit"]'); page.wait_for_load_state()
            page.goto(base + "/quoting/generate/%d" % job3_id)
            dialog = page.locator("[data-quote-setup]")
            check(page.evaluate("document.querySelector('[data-quote-setup]').matches(':modal')"), "the popup is on screen, over everything")
            page.keyboard.press("Escape")
            check(dialog.is_visible(), "Escape does not close it")
            page.mouse.click(5, 5)
            check(dialog.is_visible(), "clicking off it does not close it")
            page.check('[data-setup-kind][value="commercial"]')
            check(page.input_value("[data-setup-count]") == "1", "Commercial suggests 1 option")
            page.check('[data-setup-kind][value="residential"]')
            check(page.input_value("[data-setup-count]") == "6", "Residential suggests 6")
            page.fill("[data-setup-count]", "4")
            page.click("text=Confirm and start quoting"); page.wait_for_load_state()
            check(page.locator("[data-quote-setup]").count() == 0, "Confirm closes it for good")
            browser.close()
    finally:
        server.shutdown()
    with app.app_context():
        q3 = m.Quote.query.filter_by(job_id=job3_id).first()
        check(q3.kind == "residential" and q3.option_count == 4, "and saves what was picked")
done()
