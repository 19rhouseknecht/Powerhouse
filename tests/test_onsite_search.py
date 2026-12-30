"""1.109.0 (the user, Dec 30, 2026): "can you make on site checklist page have a search bar". Typing filters the jobs listed at once; Enter
searches every open job (number, title, client, company, street, town), never a completed, declined or archived one."""
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import check, done, make_site, sign_in, skip  # noqa: E402

m = make_site()
app, db = m.app, m.db
owner = sign_in(m)

with app.app_context():
    a = m.Client(first_name="Dana", last_name="Diehl", company_name="Diehl Farms"); b = m.Client(first_name="Sam", last_name="Ortiz")
    db.session.add_all([a, b]); db.session.flush()
    jobs = [m.Job(client=a, title="Whole home generator", job_number=701, status="new_request", address_line1="12 Mill Rd", city="Berwick"),
            m.Job(client=b, title="Panel upgrade", job_number=702, status="new_request", address_line1="4 Oak St", city="Danville"),
            m.Job(client=b, title="Hot tub circuit", job_number=703, status="completed"),
            m.Job(client=a, title="Barn lighting", job_number=704, status="new_request", archived_at=datetime.utcnow(), archive_reason="x")]
    db.session.add_all(jobs); db.session.commit()

page = owner.get("/sales/onsite-checklist").get_data(as_text=True)
check("data-onsite-search" in page and 'name="q"' in page, "the on-site checklist page has a search bar")
check("#701" in page and "#702" in page, "it still lists the jobs waiting for a visit")


def found(q):
    text = owner.get("/sales/onsite-checklist?q=" + q).get_data(as_text=True)
    return [n for n in ("#701", "#702", "#703", "#704") if n in text]


check(found("diehl") == ["#701"], "by the client's name (an archived job of theirs is left out)")
check(found("Diehl%20Farms") == ["#701"], "by the company")
check(found("702") == ["#702"] and found("%23702") == ["#702"], "by the job number, with or without #")
check(found("oak") == ["#702"] and found("berwick") == ["#701"], "by the street and the town")
check(found("generator") == ["#701"], "by the title")
check(found("hot%20tub") == [], "never a completed job")
check("No open job matches" in owner.get("/sales/onsite-checklist?q=zzzz").get_data(as_text=True), "says when nothing matches")

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    skip("Playwright is not installed (browser half)"); done()
import threading  # noqa: E402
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
    page.goto(base + "/sales/onsite-checklist")
    visible = lambda: [r for r in page.query_selector_all("[data-onsite-text]") if r.is_visible()]
    check(len(visible()) == 2, "both waiting jobs show before typing")
    page.fill("[data-onsite-search]", "danv")
    check(len(visible()) == 1 and "#702" in visible()[0].inner_text(), "typing filters the list at once")
    page.fill("[data-onsite-search]", "nobody here")
    check(not visible() and page.is_visible("[data-onsite-none]"), "and says to press Enter when nothing in the list matches")
    page.fill("[data-onsite-search]", "")
    check(len(visible()) == 2, "clearing the box shows them all again")
    check(not errors, "no script errors: %s" % errors)
    browser.close()
server.shutdown()
done()
