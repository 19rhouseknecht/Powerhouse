"""1.99.0 (the user, Dec 15, 2026): "i want to be able to when manually editing a quote select which things i want highlighted. and the
options should read as if it were gold silver bronze. gold would say nothing, silver would say same as gold except XXXX, and bronze would
say same as silver except XX. tools for services need to have a cost"."""
import json
import os
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in, skip  # noqa: E402

m = make_site()
app, db = m.app, m.db
owner = sign_in(m)
os.environ.pop("OPENAI_API_KEY", None)

A = "Professional replacement of the electrical panel"
B = "Turnkey installation of a whole-home surge protector"
C = "Turnkey installation of an outdoor outlet"
F = "Turnkey installation of a plug-in surge protector"
with app.app_context():
    me = m.User.query.filter_by(username="owner").first()
    person = m.Client(first_name="Pat", last_name="Lee"); db.session.add(person); db.session.flush()
    job = m.Job(client=person, title="Panel", description="Panel is old", job_number=986, address_line1="1 Main St", city="Sunbury", state="PA", postal_code="17801")
    db.session.add(job); db.session.flush()
    quote = m.Quote(job=job, created_by_user_id=me.id, status="confirmed", option_count=3, travel_origin_snapshot="", travel_destination_snapshot="")
    db.session.add(quote); db.session.flush()
    for pos, (tier, bl) in enumerate([("Bronze", [A, F]), ("Silver", [A, B]), ("Gold", [A, B, C])]):
        o = m.QuoteOption(tier=tier, title=tier + " panel", bullets_json=json.dumps(bl), position=pos); quote.options.append(o)
        o.lines.append(m.QuoteOptionService(service_name="Panel", example_quantity="1 ea", multiplier=1, unit_price=900 + pos * 100, material_unit_price=500,
                                            labor_hours_per_unit=4, labor_rate_snapshot=100, manual_priced=True, position=0))
    db.session.commit()
    quote_id = quote.id
    ids = {o.tier: o.id for o in quote.options}


def opt(tier):
    return db.session.get(m.QuoteOption, ids[tier])


def form(ticks=None, sent=True):
    data = dict(CSRF, quote_title="Panel", quote_introduction="")
    if sent:
        data["highlight_sent"] = "1"
    with app.app_context():
        for o in db.session.get(m.Quote, quote_id).options:
            marks = dict(o.bullet_marks)
            data.update({"option_tier_%d" % o.id: o.tier, "option_title_%d" % o.id: o.title, "option_description_%d" % o.id: "",
                         "option_price_%d" % o.id: "%.2f" % o.total, "option_bullets_%d[]" % o.id: list(o.bullets),
                         "option_bullets_hl_%d[]" % o.id: [("1" if b in (ticks or {}).get(o.tier, [b for b in o.bullets if marks[b]]) else "0") for b in o.bullets]})
    return data


# ---- the sentences read down the page: Gold nothing, Silver "Same as Gold, except …", Bronze "Same as Silver, except …" ----
r = owner.post("/quotes/%d/tier-differences" % quote_id, data=CSRF).get_json()
check(str(ids["Gold"]) not in r["sentences"], "Gold says nothing")
check(r["sentences"][str(ids["Silver"])]["text"] == "Same as Gold, except it leaves out turnkey installation of an outdoor outlet.",
      "Silver says the same as Gold, except what it leaves out")
check(r["sentences"][str(ids["Bronze"])]["text"].startswith("Same as Silver, except it leaves out turnkey installation of a whole-home surge protector, and has"),
      "Bronze says the same as Silver, except …")
page = owner.get("/quotes/%d/manual-edit" % quote_id).get_data(as_text=True)
check("Sentence under the top option" not in page and 'name="option_diff_%d"' % ids["Gold"] not in page, "the editor has no sentence box on Gold")
check('placeholder="Same as Gold, except …"' in page, "Silver's box shows how it reads")

# a sentence the office typed under 1.98 is kept; Caden's old ones are reworded
with app.app_context():
    o = opt("Silver"); o.tier_diff_json = json.dumps({"text": "Our own words.", "for": m.tier_diff_signature(o, "above"), "by": "office"})
    b = opt("Bronze"); b.tier_diff_json = json.dumps({"text": "Compared with Silver, old.", "for": m.tier_diff_signature(b, "above"), "by": "ai"})
    db.session.commit()
    check(not m.tier_diff_due(opt("Silver")) and m.tier_diff_due(opt("Bronze")), "the office's own 1.98 sentence stays; Caden's old wording is redone")

# ---- picking what is highlighted ----
with app.app_context():
    check(dict(opt("Bronze").bullet_marks) == {A: False, F: True} and opt("Bronze").highlight_keys is None, "to start, what differs is highlighted")
check(page.count('data-hl checked') == 1 and page.count("data-hl") >= 6 and 'name="highlight_sent"' in page, "each line item has a Highlight tick, the differing ones ticked")
r = owner.post("/quotes/%d/manual-edit" % quote_id, data=form({"Bronze": [A], "Gold": [C, B]}))
check(r.status_code == 302, "saved")
with app.app_context():
    check(dict(opt("Bronze").bullet_marks) == {A: True, F: False}, "Bronze highlights what the office ticked, not what differs")
    check(dict(opt("Gold").bullet_marks) == {A: False, B: True, C: True}, "even the top option can have highlights")
    check(opt("Silver").highlight_json is None, "an option left as it was keeps following its line items")
    check([b for b, d in opt("Bronze").diff_marks if d] == [F], "the sentence still works from what really differs")
pres = owner.get("/quotes/%d" % quote_id).get_data(as_text=True)
check(pres.count('class="is-new"') == 3, "the presentation highlights the office's picks")
page = owner.get("/quotes/%d/manual-edit" % quote_id).get_data(as_text=True)
check("Your own picks." in page, "the editor says these are the office's own picks")
r = owner.post("/quotes/%d/manual-edit" % quote_id, data=form({"Bronze": [F], "Gold": []}))
with app.app_context():
    check(opt("Bronze").highlight_json is None and dict(opt("Bronze").bullet_marks) == {A: False, F: True}, "ticking back what differs follows the line items again")
    check(not any(d for _, d in opt("Gold").bullet_marks) and opt("Gold").highlight_json is None, "Gold with nothing ticked highlights nothing")
data = form({"Bronze": [A]}, sent=False)
owner.post("/quotes/%d/manual-edit" % quote_id, data=data)
with app.app_context():
    check(opt("Bronze").highlight_json is None, "a post without the ticks changes no highlights")

# ---- every tool has a cost ----
with app.app_context():
    lift = m.ToolCatalog(name="Towable lift", lookup_key=m.normalize_item_name("Towable lift"), tool_type="Access Equipment", rental_cost=0)
    meter = m.ToolCatalog(name="Megger", lookup_key=m.normalize_item_name("Megger"), tool_type="Test Equipment", rental_cost=40)
    db.session.add_all([lift, meter]); db.session.commit()
    lift_id, meter_id = lift.id, meter.id
r = owner.post("/settings/tools/%d/edit" % lift_id, data=dict(CSRF, name="Towable lift", tool_type="Access Equipment", rental_cost="125", notes=""))
with app.app_context():
    check(db.session.get(m.ToolCatalog, lift_id).rental_cost == 125, "a tool that isn't a Rental keeps its cost in the Tools library")
lib = owner.get("/settings/tools").get_data(as_text=True)
check("<th>Cost</th>" in lib and "disabled" not in lib, "the library's cost box is open for every type")
svc_form = owner.get("/quoting/services/new").get_data(as_text=True)
check('name="tool_cost[]"' in svc_form and 'name="tool_cost_sent"' in svc_form, "the Service form has a Cost box on each tool")
data = dict(CSRF, name="Lift job", category="General", description="", estimated_labor_hours="2", tool_cost_sent="1",
            **{"tool_name[]": ["Towable lift", "Megger", "Ladder"], "tool_id[]": [str(lift_id), str(meter_id), ""],
               "tool_notes[]": ["", "", ""], "tool_cost[]": ["150", "", "12.5"]})
r = owner.post("/quoting/services/new", data=data)
check(r.status_code == 302, "the Service saves")
with app.app_context():
    service = m.Service.query.filter_by(name="Lift job").first()
    costs = {t.current_name: t.current_cost for t in service.tools}
    check(costs == {"Towable lift": 150, "Megger": 40, "Ladder": 12.5}, "each tool has a cost: typed here, kept, or a new tool's typed cost")
    check(db.session.get(m.ToolCatalog, lift_id).rental_cost == 150, "a cost typed on a Service is the tool's, for every Service")
    check(abs(service.rental_total - 202.5) < 0.001 and abs(service.material_total - 202.5) < 0.001, "the tools' costs are in the Service's price")
    service_id = service.id
detail = owner.get("/quoting/services/%d" % service_id).get_data(as_text=True)
check("Tools &amp; equipment" in detail and "$202.50" in detail, "the Service page shows the tools' cost")
svc_form = owner.get("/quoting/services/%d/edit" % service_id).get_data(as_text=True)
check('value="150.00"' in svc_form and 'value="40.00"' in svc_form, "the edit form shows each tool's cost")
check(m.tool_cost_typed("") is None and m.tool_cost_typed("$1,200") == 1200 and m.tool_cost_typed("-5") == 0 and m.tool_cost_typed("x") is None,
      "a typed cost: blank changes nothing, never below 0")

# ---- in the browser: ticking Highlight ----
try:
    from playwright.sync_api import sync_playwright
except ImportError:
    skip("Playwright is not installed (browser half)")
    done()
with app.app_context():
    user = m.User(username="browser", role=m.Role.query.filter_by(is_admin=True).first())
    user.set_password("a-long-password-1"); db.session.add(user); db.session.commit()
import logging  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402
logging.getLogger("werkzeug").setLevel(logging.ERROR)
server = make_server("127.0.0.1", 0, app, threaded=True)
threading.Thread(target=server.serve_forever, daemon=True).start()
BASE = "http://127.0.0.1:%d" % server.server_port
with sync_playwright() as pw:
    try:
        exe = os.environ.get("PW_CHROMIUM") or None
        browser = pw.chromium.launch(executable_path=exe) if exe else pw.chromium.launch()
    except Exception as exc:  # noqa: BLE001
        skip("no browser to drive (%s)" % str(exc).splitlines()[0][:120])
        done()
    page = browser.new_page(viewport={"width": 1440, "height": 1000})
    page.goto(BASE + "/login"); page.fill("input[name=username]", "browser"); page.fill("input[name=password]", "a-long-password-1"); page.click("form button")
    page.goto(BASE + "/quotes/%d/manual-edit" % quote_id)
    rows = page.locator("#saved-lines-%d .saved-line-row" % ids["Bronze"])
    rows.nth(0).locator("[data-hl]").check()
    check("is-new" in rows.nth(0).get_attribute("class"), "ticking Highlight highlights the row at once")
    rows.nth(1).locator("[data-hl]").uncheck()
    page.click(".add-saved-line[data-option-id='%d']" % ids["Bronze"])
    new_row = rows.nth(2)
    new_row.locator("input").first.fill("Turnkey installation of a smart thermostat")
    new_row.locator("[data-hl]").check()
    page.locator("form.saved-quote-editor button", has_text="Save manual changes").first.click()
    page.wait_for_load_state()
    with app.app_context():
        marks = dict(opt("Bronze").bullet_marks)
        check(marks.get(A) is True and marks.get(F) is False and marks.get("Turnkey installation of a smart thermostat") is True,
              "the ticks are saved: a line added on the page too")
    page.goto(BASE + "/quotes/%d/manual-edit" % quote_id)
    ok = page.locator("#saved-lines-%d .saved-line-row.is-new" % ids["Bronze"]).count() == 2
    check(ok, "and come back ticked")
    page.goto(BASE + "/quoting/services/%d/edit" % service_id)
    tool_rows = page.locator(".tool-row")
    check(tool_rows.nth(0).locator("[data-tool-cost]").input_value() == "150.00", "the tool row shows its cost")
    page.click("[data-add-row='tools']")
    last = page.locator(".tool-row").last
    last.locator(".tool-name-input").fill("Meg")
    page.locator(".tool-suggestions.open button", has_text="Megger").first.dispatch_event("mousedown")
    check(last.locator("[data-tool-cost]").input_value() == "40.00", "picking a tool from the library fills in its cost")
    browser.close()
done()
