"""Generate quote: while Caden builds, a live view in the bottom-right says what he is doing and for how long, step by step,
and the page loads the options when he is done. Browser test (skips without a browser). Nothing calls OpenAI."""
import os
import sys
import threading
import time
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import check, done, make_site, sign_in, skip  # noqa: E402

m = make_site()
app, db = m.app, m.db
m.calculate_estimated_drive_time = lambda a: (20, 10)
with app.app_context():
    person = m.Client(first_name="Kim", last_name="Doe"); db.session.add(person); db.session.flush()
    job = m.Job(client=person, title="Generator", job_number=1005, description="Generator hookup.", address_line1="9 Oak Ln", city="Lititz", state="PA", postal_code="17543")
    db.session.add(job); db.session.commit(); job_id = job.id
owner = sign_in(m)
url = "/quoting/generate/%d" % job_id
owner.get(url)
with app.app_context():
    q = m.Quote.query.filter_by(job_id=job_id).first()
    q.ai_working_since = datetime.utcnow() - timedelta(seconds=12); q.ai_heartbeat = datetime.utcnow(); q.ai_stage = "Building your options with the AI"
    db.session.commit(); quote_id = q.id
status = owner.get("/quotes/%d/caden-status" % quote_id).json
check(status["working"] and status["stage"] == "Building your options with the AI" and status["seconds"] >= 12, "the status says what Caden is doing now")
check(m.STEP_TIMEOUTS["powerhouse_quote_plan"] <= 60, "the one AI step is capped at a minute")

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    skip("Playwright is not installed (browser half)"); done()
from werkzeug.serving import make_server  # noqa: E402

server = make_server("127.0.0.1", 0, app, threaded=True)
threading.Thread(target=server.serve_forever, daemon=True).start()
base = "http://127.0.0.1:%d" % server.server_port
with sync_playwright() as pw:
    try:
        browser = pw.chromium.launch(executable_path=os.environ.get("PW_CHROMIUM") or None)
    except Exception as exc:  # noqa: BLE001
        skip("no browser (%s)" % str(exc).splitlines()[0][:100]); done()
    page = browser.new_page(viewport={"width": 1300, "height": 900})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(base + "/login"); page.fill("input[name=username]", "owner"); page.fill("input[name=password]", "a-long-password-1"); page.click("form button")
    page.goto(base + url)
    live = page.locator(".caden-live")
    live.locator("li", has_text="Building your options with the AI").wait_for(timeout=6000)
    box = live.bounding_box()
    check(box["x"] > 900 and box["y"] > 500, "the live view sits in the bottom-right")
    check("Caden is working" in live.inner_text() and " s" in live.locator("[data-live-time]").inner_text(), "it says he is working, and for how long")
    with app.app_context():
        q = db.session.get(m.Quote, quote_id); q.ai_stage = "Saving the options"; q.ai_heartbeat = datetime.utcnow(); db.session.commit()
    live.locator("li", has_text="Saving the options").wait_for(timeout=6000)
    check(live.locator("li.is-done", has_text="Building your options").count() == 1, "each new step is added, the one before ticked off")
    if os.environ.get("LIVE_SHOT"):
        live.screenshot(path=os.environ["LIVE_SHOT"])
    with app.app_context():
        q = db.session.get(m.Quote, quote_id); q.ai_working_since = None; q.ai_stage = ""; db.session.commit()
    page.wait_for_function("!document.querySelector('.caden-live') || document.querySelector('.caden-live').classList.contains('is-done')", timeout=8000)
    page.wait_for_load_state()
    time.sleep(1)
    check(page.locator(".caden-live:not(.is-done)").count() == 0, "when he is done the page loads the options")
    check(not errors, "no script errors" + ("" if not errors else ": " + "; ".join(errors)))
    browser.close()
done()
