"""1.95.0 (the user, Dec 14, 2026): "Sometimes when the generate quote gives things that need a pricing sheet item it should really be a couple
things, you should be able to split it into 2" · "Update a line item on all quote options if need be like price or labor, so when editing a line
item it should ask if you wanna update all options with this line item" · "Be able to in generate quote add an item to all options"."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in, skip  # noqa: E402

m = make_site()
app, db = m.app, m.db
owner = sign_in(m)

with app.app_context():
    me_id = m.User.query.filter_by(username="owner").first().id
    panel = m.PriceItem(name="Square D 200A main breaker panel", lookup_key="sqd200panel", category="Panels", unit="ea", price=420, labor_hours_per_unit=6, active=True)
    breaker = m.PriceItem(name="Square D 20A breaker", lookup_key="sqd20breaker", category="Breakers", unit="ea", price=12, labor_hours_per_unit=0.25, active=True)
    db.session.add_all([panel, breaker])
    person = m.Client(first_name="Sam", last_name="Fox"); db.session.add(person); db.session.flush()
    job = m.Job(client=person, title="Panel swap", job_number=981, address_line1="1 Main St", city="Sunbury", state="PA", postal_code="17801")
    db.session.add(job); db.session.flush()
    q = m.Quote(job=job, created_by_user_id=me_id, kind="residential", status="draft", option_count=3, travel_origin_snapshot="", travel_destination_snapshot="")
    db.session.add(q); db.session.flush()
    for t, tier in enumerate(["Economy", "Silver", "Gold"]):
        o = m.QuoteOption(tier=tier, title=tier, bullets_json="[]", position=t); q.options.append(o)
        o.lines.append(m.QuoteOptionService(service_name="Wire run 12/2", example_quantity="Pricing pending", multiplier=50, unit_price=0, position=0))
        o.lines.append(m.QuoteOptionService(service_name="Panel with breakers", example_quantity="Pricing pending", multiplier=t + 1, unit_price=0, position=1,
                                            markup_pct=10))
        o.lines.append(m.QuoteOptionService(service_name="Trenching", example_quantity="Pricing pending", multiplier=1, unit_price=0, position=2))
        line = m.QuoteOptionService(service_name=panel.name, example_quantity="1", multiplier=1, unit_price=0, position=3)
        o.lines.append(line)
        m.price_line_from_item(line, panel)
    db.session.commit()
    quote_id, job_id, panel_id, breaker_id = q.id, job.id, panel.id, breaker.id
    option_ids = {o.tier: o.id for o in q.options}


def lines(tier):
    with app.app_context():
        return [(l.service_name, l.multiplier, l.is_missing, l.markup_pct, l.position) for l in
                sorted(db.session.get(m.QuoteOption, option_ids[tier]).lines, key=lambda l: l.position)]


# 1. Split a Needs a price item into a couple of things, on every option that has it
page = owner.get("/quoting/generate/%d" % job_id).get_data(as_text=True)
check("Really a couple of things? Split it" in page, "every Needs a price item offers Split it")
rows = page.split('class="needs-price-card"')
index = next(i - 1 for i, row in enumerate(rows) if i and "<strong>Panel with breakers</strong>" in row)
check('name="split_name_%d"' % index in page and 'name="split" value="%d"' % index in page, "with its own rows and button in the panel's form")
key = m.normalize_item_name("Panel with breakers")
form = dict(CSRF, count="3", split=str(index), **{"key_%d" % index: key, "name_%d" % index: "Panel with breakers"})
r = owner.post("/quotes/%d/split-missing" % quote_id, data=dict(form, **{"split_name_%d" % index: ["200A main panel", "", ""], "split_per_%d" % index: ["1", "1", "1"]}))
check(r.status_code == 302 and lines("Gold")[1][0] == "Panel with breakers", "one item typed is not a split: nothing changes")
r = owner.post("/quotes/%d/split-missing" % quote_id, data=dict(form, **{"split_name_%d" % index: ["200A main panel", "20A breaker", "  "], "split_per_%d" % index: ["1", "-2", "1"]}))
check(lines("Gold")[1][0] == "Panel with breakers", "a negative count is refused")
r = owner.post("/quotes/%d/split-missing" % quote_id, data=dict(form, **{"split_name_%d" % index: ["200A main panel", "20A breaker", ""], "split_per_%d" % index: ["1", "8", ""]}))
check(r.status_code == 302 and r.headers["Location"].endswith("#needs-price"), "Split it comes back to Needs a price")
gold, economy = lines("Gold"), lines("Economy")
check([row[0] for row in gold] == ["Wire run 12/2", "200A main panel", "20A breaker", "Trenching", "Square D 200A main breaker panel"],
      "Gold: the item is replaced, in its place, by the two typed (%s)" % [row[0] for row in gold])
check(gold[1][1] == 3 and gold[2][1] == 24 and economy[1][1] == 1 and economy[2][1] == 8,
      "each option's quantity is multiplied by how many go with one (Gold had 3: 3 panels, 24 breakers; Economy 1 and 8)")
check(gold[1][2] and gold[2][2], "each still needs a price (nothing priced by itself)")
check(gold[1][3] == 10 and gold[2][3] == 10, "the mark-up goes with them")
check([row[4] for row in gold] == [0, 1, 2, 3, 4], "the option's lines are numbered again")
check("Panel with breakers" not in [row[0] for row in lines("Silver")], "on every option that had it")
page = owner.get("/quoting/generate/%d" % job_id).get_data(as_text=True)
check("<strong>200A main panel</strong>" in page and "<strong>20A breaker</strong>" in page, "Needs a price lists each part on its own")
with app.app_context():
    check(any("Split Panel with breakers into 200A main panel, 20A breaker (×8 each)" in msg.content for msg in db.session.get(m.Quote, quote_id).messages),
          "the quote's messages say what was split")
    check(m.PriceItem.query.count() == 2, "nothing is added to the Pricing Sheet")

# 2. A line changed on one option: Update all options changes the same line item on the others (only when pressed)
with app.app_context():
    gold_panel = [l for l in db.session.get(m.QuoteOption, option_ids["Gold"]).lines if l.price_item_id == panel_id][0]
    gold_wire = [l for l in db.session.get(m.QuoteOption, option_ids["Gold"]).lines if l.service_name == "Wire run 12/2"][0]
    check(gold_panel.same_elsewhere_tiers == ["Economy", "Silver"], "a Pricing Sheet line knows it is on the other options too")
    check(gold_wire.same_elsewhere_tiers == ["Economy", "Silver"], "and so does a line by its name")
    gp, gw = gold_panel.id, gold_wire.id
page = owner.get("/quoting/generate/%d" % job_id).get_data(as_text=True)
check('data-same="Economy, Silver" data-same-url="/quotes/lines/%d/to-all-options"' % gp in page, "the page knows where else the line is")
r = owner.post("/quotes/lines/%d/to-all-options" % gp, data=dict(CSRF, field="labor", value="7.5"), headers={"X-Autosave": "1"})
check(r.status_code == 200 and r.get_json()["ok"] and "Gold, Economy, Silver" in r.get_json()["message"],
      "Update all options answers what it changed: %s" % r.get_json())
with app.app_context():
    all_panels = m.QuoteOptionService.query.filter_by(price_item_id=panel_id).all()
    check(len(all_panels) == 3 and all(abs(l.labor_hours_per_unit - 7.5) < 1e-9 for l in all_panels), "the labor time is on every option's same line")
    check(all(abs(l.unit_price - (420 + 7.5 * l.labor_rate_snapshot)) < 1e-6 for l in all_panels), "and each is priced again")
    check(all(l.multiplier == 1 for l in all_panels), "nothing else changed")
owner.post("/quotes/lines/%d/to-all-options" % gp, data=dict(CSRF, field="material", value="455"), headers={"X-Autosave": "1"})
with app.app_context():
    check(all(abs(l.material_unit_price - 455) < 1e-9 for l in m.QuoteOptionService.query.filter_by(price_item_id=panel_id)), "a material price the same way")
    check(db.session.get(m.PriceItem, panel_id).price == 420, "the Pricing Sheet item's price is never changed by it")
# a rename travels by the old name (the page sends it)
with app.app_context():
    db.session.get(m.QuoteOptionService, gw).service_name = "12/2 Romex run"; db.session.commit()
r = owner.post("/quotes/lines/%d/to-all-options" % gw, data=dict(CSRF, field="name", value="12/2 Romex run", was_name="Wire run 12/2"), headers={"X-Autosave": "1"})
check(r.get_json()["ok"] and all(row[0] != "Wire run 12/2" for t in ("Economy", "Silver", "Gold") for row in lines(t))
      and sum(row[0] == "12/2 Romex run" for t in ("Economy", "Silver", "Gold") for row in lines(t)) == 3, "a new name goes to every option's same line")
r = owner.post("/quotes/lines/%d/to-all-options" % gw, data=dict(CSRF, field="quantity", value="0"), headers={"X-Autosave": "1"})
check(r.status_code == 400 and lines("Economy")[0][1] == 50, "a quantity of 0 is refused and nothing changes")
r = owner.post("/quotes/lines/%d/to-all-options" % gw, data=dict(CSRF, field="price_item_id", value="1"), headers={"X-Autosave": "1"})
check(r.status_code == 400, "only a line's own figures can be sent")
r = owner.post("/quotes/lines/%d/to-all-options" % gw, data=dict(CSRF, field="quantity", value="65"), headers={"X-Autosave": "1"})
check([lines(t)[0][1] for t in ("Economy", "Silver", "Gold")] == [65, 65, 65], "a quantity too, when asked")

# 3. Add another manual line, ticked: on every option
page = owner.get("/quoting/generate/%d" % job_id).get_data(as_text=True)
check(page.count('name="new_line_all"') == 3 and "Add it to every option (Economy, Silver, Gold)" in page, "each option's new line can go on every option")
silver = option_ids["Silver"]
with app.app_context():
    s = db.session.get(m.QuoteOption, silver)
    keep = {"line_id[]": [str(l.id) for l in s.lines], "line_name[]": [l.service_name for l in s.lines], "line_quantity[]": ["%g" % l.multiplier for l in s.lines],
            "line_material[]": ["%.2f" % (l.material_unit_price if l.material_unit_price is not None else l.unit_price) for l in s.lines],
            "line_labor_hours[]": ["%g" % l.labor_hours_per_unit for l in s.lines], "line_markup[]": ["%g" % (l.markup_pct or 0) for l in s.lines],
            "line_source[]": ["" for l in s.lines]}
r = owner.post("/quote-options/%d/edit" % silver, data=dict(CSRF, title="Silver", description="", bullets="", new_line_name="Square D 20A breaker",
                                                             new_line_item=str(breaker_id), new_line_quantity="4", new_line_material="12", new_line_labor_hours="0.25",
                                                             new_line_markup="", new_line_all="1", **keep), headers={"X-Autosave": "1"})
check(r.status_code == 200 and r.get_json()["ok"], "saving the option with the box ticked")
with app.app_context():
    added = m.QuoteOptionService.query.filter_by(price_item_id=breaker_id).all()
    check(sorted(l.option.tier for l in added) == ["Economy", "Gold", "Silver"], "the line is on every option")
    check(all(l.multiplier == 4 and abs(l.material_unit_price - 12) < 1e-9 and not l.is_missing for l in added), "priced from the Pricing Sheet item, the same quantity")
r = owner.post("/quote-options/%d/edit" % silver, data=dict(CSRF, title="Silver", description="", bullets="", new_line_name="Surge protector",
                                                             new_line_quantity="1", new_line_material="0", new_line_labor_hours="0", new_line_markup="", **keep),
               headers={"X-Autosave": "1"})
with app.app_context():
    surge = m.QuoteOptionService.query.filter_by(service_name="Surge protector").all()
    check([l.option.tier for l in surge] == ["Silver"], "not ticked, only this option gets it, as before")

# 4. In the browser: editing a line that is on other options asks, and Update all options does it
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
        skip("no browser (%s)" % str(exc).splitlines()[0][:100]); server.shutdown(); done()
    page = browser.new_page(viewport={"width": 1400, "height": 1000})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(base + "/login"); page.fill("input[name=username]", "owner"); page.fill("input[name=password]", "a-long-password-1"); page.click("form button")
    page.goto(base + "/quoting/generate/%d" % job_id)
    gold_editor = page.locator("#option-%d" % option_ids["Gold"])
    section = gold_editor.locator('.manual-line-editor > section:has(input[name="line_id[]"][value="%d"])' % gp)
    ask = section.locator("[data-same-ask]")
    check(ask.count() == 1 and not ask.is_visible(), "nothing is asked before a change")
    labor = section.locator('input[name="line_labor_hours[]"]')
    labor.fill("9"); labor.press("Tab")
    page.wait_for_function("() => document.querySelector('#option-%d [data-autosave-said]').textContent.includes('Saved')" % option_ids["Gold"], timeout=8000)
    check(ask.is_visible() and "Also change the labor hours of this line item on Economy, Silver?" in ask.inner_text(), "after a change it asks about the other options")
    with app.app_context():
        hours = sorted((l.option.tier, l.labor_hours_per_unit) for l in m.QuoteOptionService.query.filter_by(price_item_id=panel_id))
    check(hours == [("Economy", 7.5), ("Gold", 9), ("Silver", 7.5)], "only this option is saved until asked: %s" % hours)
    page.evaluate("window.__stay = 1")
    ask.locator("[data-same-yes]").click()
    page.wait_for_function("() => window.__stay !== 1", timeout=8000)
    page.wait_for_load_state()
    with app.app_context():
        hours = sorted((l.option.tier, l.labor_hours_per_unit) for l in m.QuoteOptionService.query.filter_by(price_item_id=panel_id))
    check(hours == [("Economy", 9), ("Gold", 9), ("Silver", 9)], "Update all options puts it on every option, and the page comes back: %s" % hours)
    section = page.locator("#option-%d" % option_ids["Gold"]).locator('.manual-line-editor > section:has(input[name="line_id[]"][value="%d"])' % gp)
    mat = section.locator('input[name="line_material[]"]')
    mat.fill("470"); mat.press("Tab")
    page.wait_for_function("() => document.querySelector('#option-%d [data-autosave-said]').textContent.includes('Saved')" % option_ids["Gold"], timeout=8000)
    section.locator("[data-same-no]").click()
    check(not section.locator("[data-same-ask]").is_visible(), "Just this one puts the question away")
    with app.app_context():
        prices = sorted((l.option.tier, l.material_unit_price) for l in m.QuoteOptionService.query.filter_by(price_item_id=panel_id))
    check(prices == [("Economy", 455), ("Gold", 470), ("Silver", 455)], "and the other options keep theirs: %s" % prices)
    page.set_viewport_size({"width": 390, "height": 844})
    width = page.evaluate("document.documentElement.scrollWidth")
    check(width <= 392, "the page still fits a phone (%s px)" % width)
    check(not errors, "no script errors (%s)" % errors)
    browser.close()
server.shutdown()
done()
