"""1.86.0 (the user, Dec 12, 2026): "on generate quote when its showing me labor hours for a service line item, i want to be able to edit that number
which i can do now but even though it says it saves it doesnt save". It did save, then any change to the Service's parts priced the line again
from the Service and put its own time back. A labor time typed on a Service line is now kept on that line (`labor_typed_hours`) through part
changes, until it is typed again or "Use the Service's time" lets it go; a swap to another option starts from that option's time."""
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



def form(hours):
    with app.app_context():
        lines = list(db.session.get(m.QuoteOption, option_id).lines)
        return dict(CSRF, title="Gold", description="", bullets="", **{
            "line_id[]": [str(l.id) for l in lines], "line_name[]": [l.service_name for l in lines],
            "line_quantity[]": ["%g" % l.multiplier for l in lines], "line_material[]": ["%g" % (l.material_unit_price or 0) for l in lines],
            "line_labor_hours[]": [("%g" % hours) if l.id == tank_line else "%g" % l.labor_hours_per_unit for l in lines],
            "line_source[]": ["" for _ in lines], "line_markup[]": ["0" for _ in lines]})


def parts(qtys, **extra):
    with app.app_context():
        rows = db.session.get(m.QuoteOptionService, tank_line).part_rows
        data = dict(CSRF, **{"part_name[]": [r["name"] for r in rows], "part_item[]": [str(r["item_id"] or "") for r in rows],
                             "part_base[]": ["%g" % r["base"] for r in rows], "part_qty[]": qtys, "part_unit[]": [r["unit"] for r in rows],
                             "part_price[]": ["%g" % (r["price"] or 0) for r in rows]})
    data.update(extra)
    return data


def labor():
    with app.app_context():
        line = db.session.get(m.QuoteOptionService, tank_line)
        return line.labor_hours_per_unit, line.labor_typed_hours


owner.post("/quote-options/%d/edit" % option_id, data=form(9), headers=AUTO)
check(labor() == (9, 9), "a labor time typed on a Service line is saved and kept as typed")
owner.post("/quotes/lines/%d/parts" % tank_line, data=parts(["1", "2"]), headers=AUTO)
with app.app_context():
    line = db.session.get(m.QuoteOptionService, tank_line)
    check([p.quantity for p in line.parts] == [1, 2], "(a part's quantity changed)")
check(labor()[0] == 9, "changing a part no longer puts the Service's time back")
owner.post("/quote-options/%d/edit" % option_id, data=form(9), headers=AUTO)
check(labor() == (9, 9), "saving the option again keeps it")
r = owner.post("/quotes/lines/%d/parts" % tank_line, data=parts(["1", "2"], reset_labor="1"), headers=AUTO)
check(r.get_json()["ok"] and labor()[1] is None and labor()[0] != 9, "Use the Service's time lets it go (%s hr again)" % labor()[0])
owner.post("/quote-options/%d/edit" % option_id, data=form(8), headers=AUTO)
owner.post("/quotes/lines/%d/option" % tank_line, data=dict(CSRF, service_id=str(dual_id)))
check(labor() == (7, None), "a swap to another option starts from that option's time")
with app.app_context():
    plain = db.session.get(m.QuoteOptionService, pipe_id)
    check(plain.labor_typed_hours is None, "a line that isn't a Service is unchanged (its labor stays as it always was)")

# the browser: type it, change a part, reload: still there
try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None
if sync_playwright is None:
    skip("browser check: Playwright is not installed")
else:
    import threading
    from werkzeug.serving import make_server
    app.config["TESTING"] = False
    server = make_server("127.0.0.1", 0, app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d" % server.server_port
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.environ.get("PW_CHROMIUM") or None)
            page = browser.new_page(viewport={"width": 1366, "height": 900})
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(base + "/login")
            page.fill('input[name="username"]', "owner"); page.fill('input[name="password"]', "a-long-password-1")
            page.click('button[type="submit"]'); page.wait_for_load_state()
            page.goto(base + "/quoting/generate/%d" % job_id)
            sel = '.manual-line-editor > section:has(input[name="line_id[]"][value="%d"]) input[name="%s"]'
            box = page.locator(sel % (tank_line, "line_labor_hours[]"))
            box.fill("11"); box.press("Tab")
            page.wait_for_function("() => document.querySelector('[data-autosave-said]').textContent.includes('Saved')", timeout=8000)
            page.wait_for_timeout(500)
            head = page.locator("#svc-line-%d" % tank_line)
            head.locator("summary").click()
            material_before = page.locator(sel % (tank_line, "line_material[]")).input_value()
            q = head.locator('input[name="part_qty[]"]').first
            q.fill("3"); q.press("Tab")
            page.wait_for_function("(b) => document.querySelector('%s').value !== b" % (sel % (tank_line, "line_material[]")).replace("'", "\\'"),
                                   arg=material_before, timeout=8000)
            check(True, "after a part change the line's Material / unit box follows (so the next save never sends the old one)")
            check(box.input_value() == "11", "and the typed labor time stays in its box")
            check("typed on this quote" in head.locator("tfoot").inner_text() and head.locator("[data-svc-labor-reset]").count() == 1,
                  "the Service says its labor was typed on this quote, with Use the Service's time")
            title = page.locator('input[name="title"]').first
            title.fill(title.input_value() + " "); title.press("Tab")
            page.wait_for_timeout(1500)
            check(labor()[0] == 11, "saving the option afterwards keeps 11 hr (%s)" % labor()[0])
            page.reload(); page.wait_for_load_state()
            check(page.locator(sel % (tank_line, "line_labor_hours[]")).input_value() == "11", "and it is still 11 after a reload")
            check(not errors, "no script errors" + ("" if not errors else ": " + "; ".join(errors[:3])))
            browser.close()
    finally:
        server.shutdown()
done()
