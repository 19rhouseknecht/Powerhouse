"""1.84.0 (the user, Dec 11, 2026): "when i saved a quote and am manually editing the presented line items, if i edit a line item that is the
exact same as another line item on 4 options, edit those ones too". 1.84.2: "i think that should be a check box or something because now its
causing some issues": only while "Also change the same line item on the other options" is ticked."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in, skip  # noqa: E402

m = make_site()
app, db = m.app, m.db
owner = sign_in(m)

SAME = "Turnkey installation of a whole-home surge protector"
with app.app_context():
    me = m.User.query.filter_by(username="owner").first()
    person = m.Client(first_name="Pat", last_name="Lee"); db.session.add(person); db.session.flush()
    job = m.Job(client=person, title="Panel", job_number=984, address_line1="1 Main St", city="Sunbury", state="PA", postal_code="17801")
    db.session.add(job); db.session.flush()
    quote = m.Quote(job=job, created_by_user_id=me.id, status="confirmed", option_count=4, travel_origin_snapshot="", travel_destination_snapshot="")
    db.session.add(quote); db.session.flush()
    ids = []
    for pos, tier in enumerate(["Economy", "Silver", "Gold", "Platinum"]):
        bullets = ["Professional replacement of the electrical panel", SAME] if tier != "Economy" else ["Professional replacement of the electrical panel"]
        o = m.QuoteOption(tier=tier, title=tier + " panel", bullets_json=json.dumps(bullets), position=pos); quote.options.append(o)
        o.lines.append(m.QuoteOptionService(service_name="Panel", example_quantity="1 ea", multiplier=1, unit_price=900 + pos * 100, material_unit_price=500,
                                            labor_hours_per_unit=4, labor_rate_snapshot=100, manual_priced=True, position=0))
    db.session.commit()
    quote_id = quote.id
    ids = {o.tier: o.id for o in quote.options}


def form(changes=None, was=True, spread=True):
    data = dict(CSRF, quote_title="Panel", quote_introduction="")
    if spread:
        data["same_line_spread"] = "1"
    with app.app_context():
        for o in db.session.get(m.Quote, quote_id).options:
            lines = list(o.bullets)
            for (tier, n), value in (changes or {}).items():
                if tier == o.tier:
                    lines[n] = value
            data.update({"option_tier_%d" % o.id: o.tier, "option_title_%d" % o.id: o.title, "option_description_%d" % o.id: "",
                         "option_price_%d" % o.id: "%.2f" % o.total, "option_bullets_%d[]" % o.id: lines})
            if was:
                data["option_bullets_was_%d[]" % o.id] = list(o.bullets)
    return data


def bullets():
    with app.app_context():
        return {o.tier: list(o.bullets) for o in db.session.get(m.Quote, quote_id).options}


page = owner.get("/quotes/%d/manual-edit" % quote_id).get_data(as_text=True)
check(page.count('name="option_bullets_was_%d[]"' % ids["Gold"]) == 2, "every line item box carries what it said when the page opened")

check('name="same_line_spread"' in page and 'name="same_line_spread" value="1" data-same-line-spread checked' not in page,
      "the page has the box, not ticked")

# 1.84.2: without the box ticked an edit stays on its own option
ALONE = "Turnkey installation of a surge protector on the Gold option only"
r = owner.post("/quotes/%d/manual-edit" % quote_id, data=form({("Gold", 1): ALONE}, spread=False), follow_redirects=True)
b = bullets()
check(b["Gold"][1] == ALONE and b["Silver"][1] == SAME and b["Platinum"][1] == SAME, "without the box an edit changes only its own option")
check("The same line item was also changed" not in r.get_data(as_text=True), "and nothing says it changed others")
owner.post("/quotes/%d/manual-edit" % quote_id, data=form({("Gold", 1): SAME}, spread=False))
check(bullets()["Gold"][1] == SAME, "(put back)")

NEW = "Turnkey installation of a premium whole-home surge protector"
r = owner.post("/quotes/%d/manual-edit" % quote_id, data=form({("Gold", 1): NEW}), follow_redirects=True)
b = bullets()
check(b["Gold"][1] == NEW and b["Silver"][1] == NEW and b["Platinum"][1] == NEW, "editing a line on one option edits the exact same line on the others")
check(b["Economy"] == ["Professional replacement of the electrical panel"], "an option without that line is untouched")
check(b["Silver"][0] == "Professional replacement of the electrical panel", "and the other lines stay as they were")
check("The same line item was also changed on Silver, Platinum." in r.get_data(as_text=True), "the page says which options followed")

# a line edited on one option and edited differently on another: each keeps what was typed there
OTHER = "Turnkey installation of a surge protector with a 10-year warranty"
owner.post("/quotes/%d/manual-edit" % quote_id, data=form({("Gold", 1): SAME, ("Silver", 1): OTHER}))
b = bullets()
check(b["Gold"][1] == SAME and b["Silver"][1] == OTHER, "two different edits of the same line are each kept as typed")
check(b["Platinum"][1] == NEW, "and an option where it was edited two ways is left alone")

# emptying a line never empties it elsewhere
owner.post("/quotes/%d/manual-edit" % quote_id, data=form({("Economy", 0): ""}))
b = bullets()
check(b["Economy"] == [] and b["Gold"][0] == "Professional replacement of the electrical panel", "removing a line on one option never removes it on the others")

# a post without the boxes' old wording (an older page) saves exactly what was typed
owner.post("/quotes/%d/manual-edit" % quote_id, data=form({("Gold", 0): "Professional replacement of the main electrical panel"}, was=False))
b = bullets()
check(b["Gold"][0] == "Professional replacement of the main electrical panel" and b["Silver"][0] == "Professional replacement of the electrical panel",
      "without the old wording nothing is carried to other options")
check(m.same_line_edits.__doc__ and "exact same" in m.same_line_edits.__doc__, "same_line_edits is the one place this is decided")

# the page follows as it is typed (browser)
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
            page.goto(base + "/quotes/%d/manual-edit" % quote_id)
            plat = page.locator('input[name="option_bullets_%d[]"]' % ids["Platinum"]).nth(0)
            silver = page.locator('input[name="option_bullets_%d[]"]' % ids["Silver"]).nth(0)
            econ = page.locator('input[name="option_bullets_%d[]"]' % ids["Economy"])
            box = page.locator('[data-same-line-spread]')
            check(not box.is_checked(), "the box starts unticked")
            plat.click(); plat.fill("Professional replacement of the 100A electrical panel")
            check(silver.input_value() == "Professional replacement of the electrical panel", "unticked, typing changes only that option")
            plat.fill("Professional replacement of the electrical panel")
            box.check()
            plat.click(); plat.fill("Professional replacement of the 200A electrical panel")
            check(silver.input_value() == "Professional replacement of the 200A electrical panel", "typing a line changes the same line on the other options at once")
            check(econ.count() == 1 and econ.nth(0).input_value() == "", "an option without it is left alone")
            check("Also changing the same line item on Silver" in page.locator('[data-beautify-said="%d"]' % ids["Platinum"]).inner_text(), "and it says so")
            plat.fill("Professional replacement of the 225A electrical panel")
            check(silver.input_value() == "Professional replacement of the 225A electrical panel", "it keeps following while typing")
            box.uncheck()
            check(silver.input_value() == "Professional replacement of the electrical panel", "untick it and the followed lines go back")
            check(plat.input_value() == "Professional replacement of the 225A electrical panel", "while the one typed in keeps its words")
            box.check(); plat.click(); plat.fill("Professional replacement of the 225A electrical panel ")
            plat.fill("Professional replacement of the 225A electrical panel")
            check(silver.input_value() == "Professional replacement of the 225A electrical panel", "tick it again and it follows again")
            page.click('button:has-text("Save manual changes")'); page.wait_for_load_state()
            browser.close()
    finally:
        server.shutdown()
    b = bullets()
    check(b["Silver"][0] == "Professional replacement of the 225A electrical panel" and b["Platinum"][0] == b["Silver"][0], "and it is saved")
done()
