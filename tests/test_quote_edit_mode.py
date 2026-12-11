"""1.55.0: a draft quote opens with every option already in edit mode (no "Edit this option manually"), every option lists
the Lifetime craftsmanship warranty (never a cost), and the presentation shows no pictures of materials. A warranty the office
typed as a bullet is never listed twice. Browser half: the editor is open and Save this option comes back to that option."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in, skip  # noqa: E402

m = make_site()
app, db = m.app, m.db
owner = sign_in(m)
with app.app_context():
    item = m.PriceItem(name="Halo 6in LED wafer light", lookup_key="halo", unit="ea", price=24, labor_hours_per_unit=0.5, image_path="img/logo-wordmark.png")
    db.session.add(item); db.session.flush()
    person = m.Client(first_name="Kim", last_name="Doe"); db.session.add(person); db.session.flush()
    job = m.Job(client=person, title="Lights", job_number=995, address_line1="9 Oak Ln", city="Lititz", state="PA", postal_code="17543")
    db.session.add(job); db.session.flush()
    owner_user = m.User.query.filter_by(username="owner").first()
    q = m.Quote(job=job, status="draft", title="Lights", option_count=2, created_by_user_id=owner_user.id); db.session.add(q); db.session.flush()
    for t, tier in enumerate(m.quote_tiers(2)):
        option = m.QuoteOption(tier=tier, title="Option %d" % t, description="Words %d" % t, position=t,
                               bullets_json='["New lights", "Lifetime craftsmanship warranty"]' if t else '["New lights"]')
        q.options.append(option)
        option.lines.append(m.QuoteOptionService(price_item=item, service_name=item.name, example_quantity="1 ea", multiplier=2 + t, unit_price=24 + 45,
                                                 material_unit_price=24, labor_hours_per_unit=0.5, labor_rate_snapshot=90, position=0))
    db.session.commit()
    quote_id, job_id, option_ids = q.id, job.id, [o.id for o in q.options]
page = owner.get("/quoting/generate/%d" % job_id).get_data(as_text=True)
check("Edit this option manually" not in page and page.count('class="manual-option-editor is-open"') == 2,
      "every option is already in edit mode: no Edit this option manually")
check(page.count('name="title" value="Option 0"') == 1 and 'name="line_labor_hours[]"' in page and "Save this option" in page,
      "its title, wording and each line's quantity, material and labor are right there to change")
check(page.count("Lifetime craftsmanship warranty") >= 2 and "never a cost" in page.lower(), "every option lists the warranty, never as a cost")
with app.app_context():
    before = [db.session.get(m.QuoteOption, i).total for i in option_ids]
r = owner.post("/quote-options/%d/edit" % option_ids[0], data=dict(CSRF, title="Better lights", description="New words", bullets="Bright new lights",
               **{"line_id[]": "", "line_name[]": "", "line_quantity[]": "", "line_material[]": "", "line_labor_hours[]": ""}))
with app.app_context():
    option = db.session.get(m.QuoteOption, option_ids[0])
    check(r.status_code == 302 and r.headers["Location"].endswith("#option-%d" % option_ids[0]) and option.title == "Better lights",
          "Save this option saves it and comes back to that option")
    check(abs(option.total - before[0]) < 1e-9, "the warranty adds nothing to the price")
    quote = db.session.get(m.Quote, quote_id); quote.status = "confirmed"; db.session.commit()
pres = owner.get("/quotes/%d?view=with-pricing" % quote_id).get_data(as_text=True)
options = pres.split('class="proposal-options"')[1]
check("<img" not in options.split('class="proposal-footer"')[0], "the presentation shows no pictures of materials")
check(options.count("Lifetime craftsmanship warranty") == 2, "each option lists the warranty once, even where it was typed as a bullet")
manual = owner.get("/quotes/%d/manual-edit" % quote_id).get_data(as_text=True)
check("is always listed last" in manual, "the saved-quote editor says the warranty is always listed")

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    skip("Playwright is not installed (browser half)"); done()
import threading  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402

with app.app_context():
    quote = db.session.get(m.Quote, quote_id); quote.status = "draft"; db.session.commit()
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
    page.goto(base + "/quoting/generate/%d" % job_id)
    editor = page.locator("#option-%d .manual-option-editor" % option_ids[1])
    check(editor.locator('input[name="title"]').is_visible(), "the editor is open without a click")
    editor.locator('input[name="title"]').fill("Best lights")
    check(not editor.locator("button", has_text="Save this option").is_visible(), "1.79.0: there is no Save this option to press")
    editor.locator('input[name="title"]').press("Tab")
    page.wait_for_function("() => [...document.querySelectorAll('[data-autosave-said]')].some(e => e.textContent.includes('Saved'))", timeout=8000)
    with app.app_context():
        check(db.session.get(m.QuoteOption, option_ids[1]).title == "Best lights", "typing a title and moving on saves it by itself")
    page.wait_for_function("() => document.querySelector('#option-%d header').textContent.includes('Best lights')" % option_ids[1], timeout=8000)
    check("Best lights" in page.locator("#option-%d header" % option_ids[1]).inner_text(), "and the option's heading follows without a reload")
    check(not errors, "no script errors" + ("" if not errors else ": " + "; ".join(errors)))
    browser.close()
done()
