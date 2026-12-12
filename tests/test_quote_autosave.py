"""1.79.0 (the user, Dec 11, 2026): "you should have to click save this option when you keep doing manual changes on generate quote. just
always save after something is done. remove this line should be a button not a check box", and "if a service has 2 options on it dont show
it as 2 services - its one service for example 500 gallon propane tank installation, and then it has 2 options single regulator or dual
regulator. the options are visible once youre inside the service." """
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in, skip  # noqa: E402

m = make_site()
app, db = m.app, m.db
owner = sign_in(m)
AUTO = {"X-Autosave": "1", "Accept": "application/json"}

with app.app_context():
    me_id = m.User.query.filter_by(username="owner").first().id
    tank = m.Service(name="500 gallon propane tank installation", category="Generators", example_quantity="1 tank", estimated_labor_hours=6,
                     option_name="Single regulator", option_sort=10)
    tank.items.append(m.ServiceItem(name="500 gallon propane tank", quantity=1, unit="ea", unit_price=1800, position=0))
    tank.items.append(m.ServiceItem(name="Gas regulator", quantity=1, unit="ea", unit_price=45, position=1))
    db.session.add(tank); db.session.flush()
    tank.option_group_id = tank.id
    dual = m.Service(name="500 gallon propane tank installation — Dual regulator", category="Generators", example_quantity="1 tank",
                     estimated_labor_hours=7, option_group_id=tank.id, option_name="Dual regulator", option_sort=20)
    dual.items.append(m.ServiceItem(name="Gas regulator", quantity=2, unit="ea", unit_price=45, position=0))
    fan = m.Service(name="Ceiling fan install", category="Fans", example_quantity="1 fan", estimated_labor_hours=1.5)
    db.session.add_all([dual, fan])
    person = m.Client(first_name="Pat", last_name="Lee"); db.session.add(person); db.session.flush()
    job = m.Job(client=person, title="Propane", job_number=979, address_line1="1 Main St", city="Sunbury", state="PA", postal_code="17801")
    db.session.add(job); db.session.flush()
    q = m.Quote(job=job, created_by_user_id=me_id, kind="residential", status="draft", option_count=1, travel_origin_snapshot="", travel_destination_snapshot="")
    db.session.add(q); db.session.flush()
    o = m.QuoteOption(tier="Gold", title="Gold", bullets_json="[]", position=0); q.options.append(o)
    pipe = m.QuoteOptionService(service_name="Gas pipe", example_quantity="1 ft", multiplier=40, unit_price=105, material_unit_price=5,
                                labor_hours_per_unit=1, labor_rate_snapshot=100, manual_priced=True, position=0)
    trench = m.QuoteOptionService(service_name="Trenching", example_quantity="1 ft", multiplier=1, unit_price=300, material_unit_price=0,
                                  labor_hours_per_unit=3, labor_rate_snapshot=100, manual_priced=True, position=1)
    o.lines.extend([pipe, trench])
    o.lines.append(m.QuoteOptionService(service=tank, service_name=tank.name, example_quantity="1 tank", multiplier=1, unit_price=tank.example_total,
                                        material_unit_price=tank.material_total, labor_hours_per_unit=6, labor_rate_snapshot=100, position=2))
    db.session.commit()
    job_id, quote_id, option_id = job.id, q.id, o.id
    tank_id, dual_id, fan_id, pipe_id, trench_id = tank.id, dual.id, fan.id, pipe.id, trench.id
    tank_line = [l.id for l in o.lines if l.service_id][0]


def form(**changes):
    with app.app_context():
        lines = list(db.session.get(m.QuoteOption, option_id).lines)
        data = {"title": "Gold", "description": "", "bullets": "",
                "line_id[]": [str(l.id) for l in lines], "line_name[]": [l.service_name for l in lines],
                "line_quantity[]": ["%g" % l.multiplier for l in lines], "line_material[]": ["%g" % (l.material_unit_price or 0) for l in lines],
                "line_labor_hours[]": ["%g" % l.labor_hours_per_unit for l in lines], "line_source[]": ["" for _ in lines],
                "line_markup[]": ["0" for _ in lines]}
        for key, value in changes.items():
            if callable(value):
                data[key] = value(lines, data[key])
            else:
                data[key] = value
    return dict(CSRF, **data)


# 1. the server answers a save made by itself with a few words, never a flash for the next page
def qty(lines, old):
    return ["50" if l.id == pipe_id else v for l, v in zip(lines, old)]


r = owner.post("/quote-options/%d/edit" % option_id, data=form(**{"line_quantity[]": qty}), headers=AUTO)
check(r.status_code == 200 and r.get_json()["ok"] is True, "a save by itself gets a small answer")
with app.app_context():
    check(db.session.get(m.QuoteOptionService, pipe_id).multiplier == 50, "and the change is saved")
    said = [msg.content for msg in db.session.get(m.Quote, quote_id).messages]
for _ in range(3):
    owner.post("/quote-options/%d/edit" % option_id, data=form(), headers=AUTO)
with app.app_context():
    check(len(db.session.get(m.Quote, quote_id).messages) == len(said), "saving again and again notes the edit once, not every time")
r = owner.post("/quote-options/%d/edit" % option_id, data=form(**{"line_quantity[]": lambda lines, old: ["-1" for _ in old]}), headers=AUTO)
check(r.status_code == 400 and "greater than zero" in r.get_json()["error"], "a bad figure is refused with the reason")
with app.app_context():
    check(db.session.get(m.QuoteOptionService, pipe_id).multiplier == 50, "and nothing changes")
page = owner.get("/quoting/generate/%d" % job_id).get_data(as_text=True)
check("greater than zero" not in page, "no message is left over for the next page")
r = owner.post("/quote-options/%d/edit" % option_id, data=form(title=""), headers=AUTO)
check(r.status_code == 400 and r.get_json()["error"] == "The option title is required.", "an emptied title is refused, not saved")

# 2. Remove this line is a button (its own name and value), not a tick box
check('type="checkbox" name="delete_line_ids"' not in page and 'name="delete_line_ids" value="%d"' % trench_id in page
      and "✕ Remove this line" in page, "Remove this line is a button")
check('data-autosave' in page and 'data-autosave-said' in page, "the option's form saves by itself")
check('type="checkbox" name="part_remove[]"' not in page and 'name="part_remove[]" value="0"' in page, "a Service's part is removed with a button too")
r = owner.post("/quote-options/%d/edit" % option_id, data=dict(form(), delete_line_ids=str(trench_id)), headers=AUTO)
with app.app_context():
    check(r.get_json()["ok"] and db.session.get(m.QuoteOptionService, trench_id) is None, "pressing it takes the line off")

# 3. a Service's parts save by themselves too
r = owner.post("/quotes/lines/%d/parts" % tank_line, headers=AUTO, data=dict(CSRF, **{
    "part_name[]": ["500 gallon propane tank", "Gas regulator"], "part_item[]": ["", ""], "part_base[]": ["1", "1"],
    "part_qty[]": ["1", "3"], "part_unit[]": ["ea", "ea"], "part_price[]": ["1800", "45"]}))
check(r.status_code == 200 and r.get_json()["ok"], "a Service's parts are saved with a small answer")
with app.app_context():
    check([p.quantity for p in db.session.get(m.QuoteOptionService, tank_line).parts] == [1, 3], "and kept for this quote")

# 4. the Services library lists a Service with options once
lib = owner.get("/quoting/services").get_data(as_text=True)
check(lib.count("500 gallon propane tank installation") == 1 and "Dual regulator" not in lib, "a Service with two options is one card in the library")
check("2 options" in lib and 'href="/quoting/services/%d"' % tank_id in lib and 'href="/quoting/services/%d"' % dual_id not in lib,
      "it says it has 2 options and opens the Service")
check("Ceiling fan install" in lib and lib.count("options</i>") == 1, "a Service without options is listed as before")
lib = owner.get("/quoting/services?q=Dual").get_data(as_text=True)
check(lib.count("500 gallon propane tank installation") == 1 and 'href="/quoting/services/%d"' % dual_id in lib,
      "a search that finds only one option still shows it once, under the Service's name")
detail = owner.get("/quoting/services/%d" % tank_id).get_data(as_text=True)
check("Single regulator" in detail and "Dual regulator" in detail, "inside the Service its options are there to swap between")

# 5. in the browser: no Save button to press; changes save as they are made
try:
    from playwright.sync_api import sync_playwright
except ImportError:
    skip("Playwright is not installed (browser half)"); done()
import threading  # noqa: E402

from werkzeug.serving import make_server  # noqa: E402

server = make_server("127.0.0.1", 0, app, threaded=True)
threading.Thread(target=server.serve_forever, daemon=True).start()
base = "http://127.0.0.1:%d" % server.server_port
SAVED = "() => document.querySelector('#option-%d [data-autosave-said]').textContent.includes('Saved')" % option_id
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
    editor = page.locator("#option-%d" % option_id)
    check(not editor.locator("button", has_text="Save this option").is_visible() and "save by themselves" in editor.locator("[data-autosave-said]").inner_text(),
          "there is no Save this option to press; the page says changes save by themselves")
    page.evaluate("window.__stay = 1")
    total_before = editor.locator("[data-opt-total]").inner_text()
    pipe_qty = editor.locator('.manual-line-editor > section:has(input[name="line_id[]"][value="%d"]) input[name="line_quantity[]"]' % pipe_id)
    pipe_qty.fill("60"); pipe_qty.press("Tab")
    page.wait_for_function(SAVED, timeout=8000)
    with app.app_context():
        check(db.session.get(m.QuoteOptionService, pipe_id).multiplier == 60, "changing a quantity and moving on saves it")
    page.wait_for_function("(b) => document.querySelector('#option-%d [data-opt-total]').textContent !== b" % option_id, arg=total_before, timeout=8000)
    check(page.evaluate("window.__stay") == 1, "the option's total follows in place, without reloading the page")
    check(page.evaluate("document.activeElement && document.activeElement.name") == "line_material[]", "and the next field keeps its focus")
    new = editor.locator("[data-new-line]")
    new.locator("[data-new-name]").fill("Bollard post")
    new.locator('input[name="new_line_quantity"]').fill("2")
    page.locator("h1").first.click()                                   # leaving the new line adds it
    page.wait_for_load_state()
    page.wait_for_function("() => document.body.textContent.includes('Bollard post') && !document.querySelector('[data-new-name]').value", timeout=8000)
    with app.app_context():
        added = [l for l in db.session.get(m.QuoteOption, option_id).lines if l.service_name == "Bollard post"]
        check(len(added) == 1 and added[0].multiplier == 2, "a new line is added once its row is left")
        bollard = added[0].id
    page.once("dialog", lambda d: d.accept())
    page.locator('#option-%d button[name="delete_line_ids"][value="%d"]' % (option_id, bollard)).click()
    page.wait_for_function("() => !document.querySelector('[name=\"delete_line_ids\"][value=\"%d\"]')" % bollard, timeout=8000)
    with app.app_context():
        check(db.session.get(m.QuoteOptionService, bollard) is None, "✕ Remove this line asks, then takes it off")
    page.once("dialog", lambda d: d.dismiss())
    page.locator('#option-%d button[name="delete_line_ids"][value="%d"]' % (option_id, pipe_id)).click()
    page.wait_for_timeout(400)
    with app.app_context():
        check(db.session.get(m.QuoteOptionService, pipe_id) is not None, "saying no keeps the line")
    head = page.locator("#svc-line-%d" % tank_line)
    head.locator("summary").first.click()
    check(not head.locator("button", has_text="Save parts for this quote").is_visible(), "a Service's parts have no Save button to press either")
    qbox = head.locator('input[name="part_qty[]"]').nth(1)
    qbox.fill("4"); qbox.press("Tab")
    page.wait_for_function(SAVED, timeout=8000)
    page.wait_for_function("() => document.querySelector('#svc-line-%d summary').textContent.includes('$')" % tank_line, timeout=8000)
    with app.app_context():
        check([p.quantity for p in db.session.get(m.QuoteOptionService, tank_line).parts][1:2] == [4], "a part's quantity saves by itself")
    check(head.get_attribute("open") is not None, "and its arrow stays open")
    # 1.86.0 (the user: "when i remove something from a service it shouldnt refresh the page and take me back to the top and close the service")
    with app.app_context():
        parts_before = [p.name for p in db.session.get(m.QuoteOptionService, tank_line).parts]
    page.evaluate("window.__stay = 2")
    head.locator(".svc-part-remove").first.scroll_into_view_if_needed()
    y_before = page.evaluate("window.scrollY")
    page.once("dialog", lambda d: d.accept())
    head.locator(".svc-part-remove").first.click()
    page.wait_for_function(SAVED, timeout=8000)
    page.wait_for_timeout(600)
    with app.app_context():
        parts_after = [p.name for p in db.session.get(m.QuoteOptionService, tank_line).parts]
    check(parts_after == parts_before[1:], "✕ Remove takes that part off this quote's Service (%s → %s)" % (parts_before, parts_after))
    check(page.evaluate("window.__stay") == 2, "without reloading the page")
    check(head.get_attribute("open") is not None and abs(page.evaluate("window.scrollY") - y_before) < 5, "the Service stays open and the page stays where it was")
    check(head.locator("tr[data-part-row]:not(.svc-row-new)").count() == len(parts_after) and
          [b.get_attribute("value") for b in head.locator(".svc-part-remove").all()] == [str(i) for i in range(len(parts_after))],
          "the rows left are numbered again, so the next Remove takes the right one")
    page.once("dialog", lambda d: d.accept())
    head.locator(".svc-part-remove").last.click()
    page.wait_for_function(SAVED, timeout=8000); page.wait_for_timeout(600)
    with app.app_context():
        check([p.name for p in db.session.get(m.QuoteOptionService, tank_line).parts] == parts_after[:-1], "and a second Remove takes the right part too")
    if os.environ.get("SHOT"):
        page.screenshot(path=os.environ["SHOT"], full_page=False)
    check(not errors, "no script errors" + ("" if not errors else ": " + "; ".join(errors[:3])))
    browser.close()
server.shutdown()
done()
