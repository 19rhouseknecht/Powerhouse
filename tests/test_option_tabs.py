"""1.86.0 (the user, Dec 11, 2026): "when in the autoquoteer editing, on the right side of the screen should be tabs like on a book that say all
the options so you can click on one of those options and it just scroll you to that option"."""
import datetime
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import check, done, make_site, sign_in, skip  # noqa: E402

m = make_site()
app, db = m.app, m.db
owner = sign_in(m)
TIERS = ["Economy", "Silver", "Gold", "Platinum"]
with app.app_context():
    me = m.User.query.filter_by(username="owner").first()
    person = m.Client(first_name="Tab", last_name="Lee"); db.session.add(person); db.session.flush()
    job = m.Job(client=person, title="Panel", job_number=988, address_line1="1 Main St", city="Sunbury", state="PA", postal_code="17801")
    db.session.add(job); db.session.flush()
    quote = m.Quote(job=job, created_by_user_id=me.id, status="draft", option_count=4, travel_origin_snapshot="x",
                    travel_destination_snapshot=job.job_address, setup_confirmed_at=datetime.datetime(2026, 12, 11))
    db.session.add(quote); db.session.flush()
    for pos, tier in enumerate(TIERS):
        o = m.QuoteOption(tier=tier, title=tier + " panel", bullets_json=json.dumps(["Line %d" % k for k in range(12)]), position=pos); quote.options.append(o)
        for k in range(6):
            o.lines.append(m.QuoteOptionService(service_name="%s part %d" % (tier, k), example_quantity="1 ea", multiplier=1, unit_price=50, material_unit_price=40,
                                                labor_hours_per_unit=0.1, labor_rate_snapshot=100, manual_priced=True, position=k))
    db.session.commit()
    job_id = job.id
    ids = {o.tier: o.id for o in quote.options}
    # 1.96.0 (the user, Dec 14, 2026: "Manually editing the quote should show the tabs on the side of the screen of the options to auto scroll
    # to just like doing the quote"): a saved quote, on its own job, for the manual editor
    job2 = m.Job(client=person, title="Generator", job_number=989, address_line1="1 Main St", city="Sunbury", state="PA", postal_code="17801")
    db.session.add(job2); db.session.flush()
    saved = m.Quote(job=job2, created_by_user_id=me.id, status="confirmed", option_count=4, travel_origin_snapshot="x", title="Generator quote",
                    travel_destination_snapshot=job2.job_address, setup_confirmed_at=datetime.datetime(2026, 12, 11))
    db.session.add(saved); db.session.flush()
    for pos, tier in enumerate(TIERS):
        o = m.QuoteOption(tier=tier, title=tier + " generator", bullets_json=json.dumps(["Item %d" % k for k in range(14)]), position=pos); saved.options.append(o)
        o.lines.append(m.QuoteOptionService(service_name="%s generator" % tier, example_quantity="1 ea", multiplier=1, unit_price=5000, material_unit_price=4000,
                                            labor_hours_per_unit=10, labor_rate_snapshot=100, manual_priced=True, position=0))
    db.session.commit()
    saved_id = saved.id
    saved_ids = {o.tier: o.id for o in saved.options}

page_html = owner.get("/quoting/generate/%d" % job_id).get_data(as_text=True)
check("data-option-tabs" in page_html and all('data-option-tab="option-%d"' % ids[t] in page_html for t in TIERS), "the draft has a tab for every option")
manual_html = owner.get("/quotes/%d/manual-edit" % saved_id).get_data(as_text=True)
check("data-option-tabs" in manual_html and all('data-option-tab="option-%d"' % saved_ids[t] in manual_html for t in TIERS),
      "the manual quote editor has a tab for every option too")

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None
if sync_playwright is None:
    skip("browser check: Playwright is not installed")
else:
    import threading
    from werkzeug.serving import make_server
    server = make_server("127.0.0.1", 0, app, threaded=True); port = server.server_port
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d" % port
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.environ.get("PW_CHROMIUM") or None)
            page = browser.new_page(viewport={"width": 1366, "height": 800})
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(base + "/login")
            page.fill('input[name="username"]', "owner"); page.fill('input[name="password"]', "a-long-password-1")
            page.click('button[type="submit"]'); page.wait_for_load_state()
            page.goto(base + "/quoting/generate/%d" % job_id)
            tabs = page.locator("[data-option-tab]")
            check(tabs.count() == 4 and [t.inner_text().strip() for t in tabs.all()] == TIERS, "the tabs name every option, in order")
            box = page.locator("[data-option-tabs]").bounding_box()
            check(box and box["x"] + box["width"] >= 1366 - 2, "they sit on the right edge of the screen")
            check(page.evaluate("getComputedStyle(document.querySelector('[data-option-tabs]')).position") == "fixed", "and stay there while scrolling")
            page.locator('[data-option-tab="option-%d"]' % ids["Platinum"]).click()
            page.wait_for_function("() => Math.abs(document.getElementById('option-%d').getBoundingClientRect().top - 84) < 30" % ids["Platinum"], timeout=5000)
            check(True, "clicking a tab scrolls to that option")
            page.wait_for_timeout(300)
            check("is-here" in (page.locator('[data-option-tab="option-%d"]' % ids["Platinum"]).get_attribute("class") or ""), "and that option's tab is pulled out")
            page.screenshot(path=os.environ.get("SHOT", os.path.join(tempfile.gettempdir(), "option-tabs.png")))
            page.locator('[data-option-tab="option-%d"]' % ids["Economy"]).click()
            page.wait_for_function("() => Math.abs(document.getElementById('option-%d').getBoundingClientRect().top - 84) < 30" % ids["Economy"], timeout=5000)
            check(True, "and back up to another")
            page.goto(base + "/quotes/%d/manual-edit" % saved_id)
            tabs = page.locator("[data-option-tab]")
            check([t.inner_text().strip() for t in tabs.all()] == list(reversed(TIERS)), "manual editor: the tabs follow the page's order (top option first)")
            box = page.locator("[data-option-tabs]").bounding_box()
            check(box and box["x"] + box["width"] >= 1366 - 2, "manual editor: on the right edge")
            page.locator('[data-option-tab="option-%d"]' % saved_ids["Economy"]).click()
            page.wait_for_function("() => Math.abs(document.getElementById('option-%d').getBoundingClientRect().top - 84) < 30" % saved_ids["Economy"], timeout=5000)
            check(True, "manual editor: clicking a tab scrolls to that option")
            page.wait_for_timeout(300)
            check("is-here" in (page.locator('[data-option-tab="option-%d"]' % saved_ids["Economy"]).get_attribute("class") or ""),
                  "manual editor: and that option's tab is pulled out")
            page.fill('input[name="option_tier_%d"]' % saved_ids["Economy"], "Basic")
            check(page.locator('[data-option-tab="option-%d"]' % saved_ids["Economy"]).inner_text().strip() == "Basic", "manual editor: renaming an option renames its tab")
            page.locator('[data-option-tab="option-%d"]' % saved_ids["Platinum"]).click()
            page.wait_for_function("() => Math.abs(document.getElementById('option-%d').getBoundingClientRect().top - 84) < 30" % saved_ids["Platinum"], timeout=5000)
            check(True, "manual editor: and back up to another")
            small = browser.new_page(viewport={"width": 390, "height": 800})
            small.goto(base + "/quoting/generate/%d" % job_id)
            check(not small.locator("[data-option-tabs]").is_visible(), "a phone-sized screen leaves them off (no room)")
            check(not errors, "no script errors" + ("" if not errors else ": " + "; ".join(errors[:3])))
            browser.close()
    finally:
        server.shutdown()
done()
