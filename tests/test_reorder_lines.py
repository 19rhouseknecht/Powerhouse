"""Manual edit of a saved quote: an option's line items are reordered by dragging their ⋮⋮ handle (mouse or finger) or with
the arrow keys on it, and Save keeps the new order (only that option's). Browser test (skips without a browser)."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import check, done, make_site, sign_in, skip  # noqa: E402

m = make_site()
app, db = m.app, m.db
LINES = ["Turnkey installation of new electrical panel", "Whole-home surge protector", "Electrical permit and township inspection"]
with app.app_context():
    person = m.Client(first_name="Kim", last_name="Doe"); db.session.add(person); db.session.flush()
    job = m.Job(client=person, title="Panel", job_number=1002, address_line1="9 Oak Ln", city="Lititz", state="PA", postal_code="17543")
    db.session.add(job); db.session.flush()
    q = m.Quote(job=job, status="confirmed", title="Panel options", option_count=3); db.session.add(q); db.session.flush()
    for t, tier in enumerate(m.quote_tiers(3)):
        q.options.append(m.QuoteOption(tier=tier, title="Option %d" % t, description="x", position=t, manual_total_override=1000 + t, bullets_json=json.dumps(LINES)))
    db.session.commit(); quote_id = q.id
    top_id = sorted(q.options, key=lambda o: o.position)[-1].id
owner = sign_in(m)
with app.test_request_context():
    edit_url = m.url_for("edit_saved_quote", quote_id=quote_id)
page = owner.get(edit_url).get_data(as_text=True)
check(page.count('<div class="saved-line-row"><button type="button" class="drag-saved-line"') == 9, "every line item has a drag handle")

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
    page = browser.new_page(viewport={"width": 1300, "height": 1100})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(base + "/login"); page.fill("input[name=username]", "owner"); page.fill("input[name=password]", "a-long-password-1"); page.click("form button")
    page.goto(base + edit_url)
    rows = page.locator("#saved-lines-%d .saved-line-row" % top_id)
    def order():
        return rows.locator("input[name^=option_bullets_]:not([type=hidden])").evaluate_all("xs => xs.map(x => x.value)")
    # drag the permit (last) to the top
    rows.nth(0).scroll_into_view_if_needed()
    page.evaluate("window.scrollBy(0, 200)")
    handle = rows.nth(2).locator(".drag-saved-line").bounding_box()
    target = rows.nth(0).bounding_box()
    page.mouse.move(handle["x"] + handle["width"] / 2, handle["y"] + handle["height"] / 2)
    page.mouse.down()
    page.mouse.move(handle["x"] + 10, target["y"] + 5, steps=8)
    page.mouse.up()
    check(order() == [LINES[2], LINES[0], LINES[1]], "dragging the last line to the top moves it there: %s" % order())
    # keyboard: move the surge protector up one
    rows.nth(2).locator(".drag-saved-line").focus()
    page.keyboard.press("ArrowUp")
    check(order() == [LINES[2], LINES[1], LINES[0]], "the arrow keys on the handle move a line too")
    page.click("#saved-lines-%d .add-saved-line, [data-option-id='%d']" % (top_id, top_id))
    check(rows.count() == 4 and rows.nth(3).locator(".drag-saved-line").count() == 1, "a new line item gets a handle too")
    page.click("button:has-text('Save manual changes')")
    page.wait_for_load_state()
    with app.app_context():
        opts = {o.id: json.loads(o.bullets_json) for o in db.session.get(m.Quote, quote_id).options}
        check(opts[top_id] == [LINES[2], LINES[1], LINES[0]], "Save keeps the new order")
        check(all(v == LINES for k, v in opts.items() if k != top_id), "and only that option changed")
    check(not errors, "no script errors" + ("" if not errors else ": " + "; ".join(errors)))
    browser.close()
done()
