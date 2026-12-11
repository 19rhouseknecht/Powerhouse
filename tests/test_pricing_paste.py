"""1.82.0 (the user, Dec 11, 2026: "adding a new pricing sheet item should be instant not take forever. also add a little chat bot for bulk
adding where i can paste a bunch of materials and prices and it goes to a review the proposed and adds them").
1) The duplicate check looks up indexed keys instead of reading every item, so adding one is instant however big the sheet is.
2) Paste a list -> proposed rows (the AI when there is one, else the rules) -> a review -> only the ticked rows are added; nothing before."""
import json
import os
import re
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in, skip  # noqa: E402

m = make_site()
app, db = m.app, m.db
owner = sign_in(m)
N = 60000
with app.app_context():
    db.session.execute(m.PriceItem.__table__.insert(), [dict(name=f"Catalog wire {i} ft", lookup_key=f"catalog wire {i} ft", category=m.UNCONFIRMED,
                       unit="ft", price=1, active=True, notes="Cooper: Wire", cooper_part_number=f"CW-{i}") for i in range(N)])
    db.session.execute(m.SupplierPartNumber.__table__.insert(), [dict(price_item_id=i + 1, supplier="Cooper Electric", part_number=f"CW-{i}")
                                                                 for i in range(N)])
    mine = m.PriceItem(name="200A meter base", lookup_key="200a meter base", category="Meters", unit="ea", price=150)
    mine.supplier_parts.append(m.SupplierPartNumber(supplier="Graybar", part_number="GB-200-MB"))
    hidden = m.PriceItem(name="Old fitting", lookup_key="old fitting", category="General", unit="ea", price=2, active=False)
    db.session.add_all([mine, hidden]); db.session.commit()
    check(m.fill_sheet_keys() == 2 * N, "keys are filled for rows written without the flush hook (a bulk insert, older rows)")
    check(m.fill_sheet_keys() == 0, "and only once")
    mine_id, hidden_id = mine.id, hidden.id
    check(db.session.get(m.PriceItem, mine_id).dup_key == "200a meter base", "an item added through the app gets its key on save")


def add(name, **extra):
    return owner.post("/quoting/pricing/new", data=dict(CSRF, name=name, price="5", unit="ea", category="General", **extra))


t = time.time(); add("Brand new widget"); took = time.time() - t
check(took < 0.5, "adding an item to a sheet of %d is instant (%.3f s)" % (N, took))
with app.app_context():
    check(m.PriceItem.query.filter_by(name="Brand new widget").count() == 1, "and it is added")
    add("brand  NEW widget!")
    check(m.PriceItem.query.filter(m.PriceItem.name.ilike("brand%new widget%")).count() == 1, "the same name written differently is still a duplicate")
    add("Something else", **{"supplier_name[]": "Cooper Electric", "supplier_part_number[]": "cw 4321"})
    check(m.PriceItem.query.filter_by(name="Something else").count() == 0, "a part number already on the sheet (any dashes) is a duplicate")
    add("Graybar thing", **{"supplier_name[]": "Graybar", "supplier_part_number[]": "GB200MB"})
    check(m.PriceItem.query.filter_by(name="Graybar thing").count() == 0, "so is another supplier's part number")
    add("1 ¼” PVC 90"); add('1" PVC 90')
    check(m.PriceItem.query.filter(m.PriceItem.name.like("%PVC 90")).count() == 2, "a fraction keeps its numbers: 1 ¼ and 1 are different items")
    add("Old fitting")
    check(db.session.get(m.PriceItem, hidden_id).active and db.session.get(m.PriceItem, hidden_id).price == 5, "a hidden item of that name comes back, as before")
    r = owner.post(f"/quoting/pricing/{mine_id}/edit", data=dict(CSRF, name="200A meter base", price="160", unit="ea", category="Meters",
                   **{"supplier_name[]": "Graybar", "supplier_part_number[]": "GB-200-MB"}))
    check(db.session.get(m.PriceItem, mine_id).price == 160, "editing an item is not blocked by its own name or part number")
    owner.post(f"/quoting/pricing/{mine_id}/edit", data=dict(CSRF, name="Catalog wire 7 ft", price="160", unit="ea", category="Meters"))
    check(db.session.get(m.PriceItem, mine_id).name == "200A meter base", "renaming onto another item's name is refused")
    owner.post(f"/quoting/pricing/{mine_id}/edit", data=dict(CSRF, name="200 amp meter base", price="160", unit="ea", category="Meters"))
    check(db.session.get(m.PriceItem, mine_id).dup_key == "200 amp meter base", "a rename updates the key")

# ---- the paste bot, without the AI: the rules read the list
os.environ.pop("OPENAI_API_KEY", None)
listing = """Quote from Graybar
1/2" EMT conduit 10 ft — $6.48
12/2 Romex 250 ft roll  $118.50
200 amp meter base  $171.00
Catalog wire 9 ft  1.00 ft
Catalog wire 10 ft  1.25 /ft
Square D QO120 breaker - $9.87
Mystery part
1/2" EMT conduit 10 ft  $6.00
Subtotal $306.85
Sales tax  18.41"""
with app.app_context():
    before = m.PriceItem.query.count()
r = owner.post("/quoting/pricing/paste", data=dict(CSRF, message=listing))
check(r.status_code == 302 and "/quoting/pricing/paste/" in r.headers["Location"], "Read my list goes to the review")
token = r.headers["Location"].rstrip("/").split("/")[-1]
with app.app_context():
    check(m.PriceItem.query.count() == before, "nothing is added to the Pricing Sheet by reading a list")
page = owner.get(f"/quoting/pricing/paste/{token}").get_data(as_text=True)
check("Subtotal" not in page.split("paste-table")[1] and "Sales tax" not in page.split("paste-table")[1], "totals and tax are left out")
check(page.count("data-paste-row") == 9, "every line with words is a proposed row (%d)" % page.count("data-paste-row"))
check(re.search(r'name="row_take_0" value="1"\s+aria', page) is not None, "a line without a price (a heading) is not ticked")
check("New item" in page and "Update price" in page and "Already on the sheet" in page and "No price" in page and "Listed twice" in page,
      "each row says what Add would do: new, update price, already there, no price, listed twice")
check("$160.00 → $171.00" in page, "a price change shows the old and new price")
check("adding confirms it" in page, "one of Cooper's unconfirmed items says adding confirms it")
check('value="roll"' not in page or "selected>roll" in page, "a roll's price is kept for the roll")
rows = re.findall(r'name="row_name_(\d+)" value="([^"]*)"', page)
names = {name.replace("&#34;", '"'): int(i) for i, name in rows}
form = dict(CSRF, rows_sent="1", row_count=str(len(rows)), token=token)
for i, name in rows:
    i = int(i)
    form[f"row_name_{i}"] = name.replace("&#34;", '"')
    price = re.search(r'name="row_price_%d" value="([^"]*)"' % i, page).group(1)
    form[f"row_price_{i}"] = price
    form[f"row_unit_{i}"] = "ft" if "Catalog" in name else ("roll" if "Romex" in name else "ea")
    if re.search(r'name="row_take_%d" value="1" checked' % i, page):
        form[f"row_take_{i}"] = "1"
form.pop(f"row_take_{names['Square D QO120 breaker']}", None)                 # unticked: left out
form[f"row_price_{names['Mystery part']}"] = "4.10"; form[f"row_take_{names['Mystery part']}"] = "1"   # a price typed in the review
form[f"row_category_{names['Mystery part']}"] = "Odds"
form[f"row_take_{names['Catalog wire 9 ft']}"] = "1"
r = owner.post(f"/quoting/pricing/paste/{token}/apply", data=form, follow_redirects=True)
said = r.get_data(as_text=True)
check("From your list:" in said and "3 items added" in said and "2 prices updated" in said, "Add says what it did (3 added, 2 prices): " + re.sub(r"\s+", " ", said[said.find("From your list"):][:200]))
with app.app_context():
    emt = m.PriceItem.query.filter_by(name='1/2" EMT conduit 10 ft').all()
    check(len(emt) == 1 and emt[0].price == 6.48 and "pasted list" in emt[0].notes, "a new item is added once with the first price, noted where from")
    romex = m.PriceItem.query.filter_by(name="12/2 Romex 250 ft roll").one()
    check(romex.unit == "roll" and romex.price == 118.5, "with its unit")
    check(m.PriceItem.query.filter_by(name="Square D QO120 breaker").count() == 0, "an unticked row is not added")
    mystery = m.PriceItem.query.filter_by(name="Mystery part").one()
    check(mystery.price == 4.10 and mystery.category == "Odds", "a price and category typed in the review are used")
    check(db.session.get(m.PriceItem, mine_id).price == 171 and db.session.get(m.PriceItem, mine_id).name == "200 amp meter base",
          "an item already on the sheet gets only its new price (its name is kept)")
    w10 = m.PriceItem.query.filter_by(name="Catalog wire 10 ft").one()
    check(w10.price == 1.25 and w10.category != m.UNCONFIRMED, "a Cooper unconfirmed item gets the price and is confirmed")
    w9 = m.PriceItem.query.filter_by(name="Catalog wire 9 ft").one()
    check(w9.price == 1 and w9.category != m.UNCONFIRMED, "ticking one already at that price only confirms it")
    count = m.PriceItem.query.count()
r = owner.post(f"/quoting/pricing/paste/{token}/apply", data=form, follow_redirects=True)
with app.app_context():
    check("already added" in r.get_data(as_text=True) and m.PriceItem.query.count() == count, "a list is added only once")
check(owner.get("/quoting/pricing/paste/" + "0" * 24).status_code == 404, "a list that isn't there is a 404")
check('id="paste"' in owner.get("/quoting/pricing").get_data(as_text=True), "the Pricing Sheet has the paste box")

# ---- with the AI: one call per message, given the rows as the person left them; it never adds anything itself
calls = []


def fake(client, **kw):
    calls.append(kw)
    sent = json.loads(kw["input"])
    if not sent["current_rows"]:
        rows = [{"name": "3/4 EMT strap", "price": 0.31, "unit": "ea", "category": "Conduit", "supplier": "", "part_number": "", "labor_hours": None},
                {"name": "Wire nut red", "price": None, "unit": "box", "category": "General", "supplier": "", "part_number": "", "labor_hours": None}]
        reply = "Two items. The wire nuts have no price."
    else:
        rows = [dict(r, part_number=r["part"], labor_hours=r["labor"], category="Fittings") for r in sent["current_rows"]]
        reply = "Made them all Fittings."

    class R:
        output_text = json.dumps({"reply": reply, "rows": rows})
    return R()


saved = m.ask_quote_model, m.OpenAI
m.ask_quote_model, m.OpenAI = fake, (lambda *a, **k: object())
os.environ["OPENAI_API_KEY"] = "test"
try:
    r = owner.post("/quoting/pricing/paste", data=dict(CSRF, message="3/4 emt straps .31 each and red wire nuts"))
    token2 = r.headers["Location"].rstrip("/").split("/")[-1]
    page = owner.get(f"/quoting/pricing/paste/{token2}").get_data(as_text=True)
    check(len(calls) == 1 and calls[0]["text"]["format"]["name"] == "powerhouse_paste_items", "one AI call reads the paste")
    check("Two items. The wire nuts have no price." in page and "3/4 EMT strap" in page, "its reply is in the chat and its rows in the review")
    check("Pricing Sheet" not in calls[0]["instructions"] or "existing_categories" in calls[0]["input"], "it is given the sheet's categories, never the sheet")
    with app.app_context():
        check(m.PriceItem.query.filter_by(name="3/4 EMT strap").count() == 0, "nothing is added by the bot")
    form2 = dict(CSRF, rows_sent="1", row_count="2", token=token2, message="make them all fittings",
                 row_name_0="3/4 EMT strap (typed over)", row_price_0="0.35", row_unit_0="ea", row_name_1="Wire nut red", row_price_1="", row_unit_1="box")
    owner.post("/quoting/pricing/paste", data=form2)
    sent = json.loads(calls[1]["input"])
    check(sent["current_rows"][0]["name"] == "3/4 EMT strap (typed over)" and sent["current_rows"][0]["price"] == 0.35,
          "a message sends the rows as the person left them in the table")
    page = owner.get(f"/quoting/pricing/paste/{token2}").get_data(as_text=True)
    check("Made them all Fittings." in page and page.count('value="Fittings"') == 2, "and the bot's change comes back for review")
    check(page.count("paste-bubble") == 4, "the chat keeps the whole conversation")
finally:
    m.ask_quote_model, m.OpenAI = saved
    os.environ.pop("OPENAI_API_KEY", None)

# ---- the browser: paste, review, untick, add
try:
    from playwright.sync_api import sync_playwright
except ImportError:
    skip("Playwright is not installed"); done()
import logging  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402
app.config["TESTING"] = False
logging.getLogger("werkzeug").setLevel(logging.ERROR)
server = make_server("127.0.0.1", 0, app, threaded=True); threading.Thread(target=server.serve_forever, daemon=True).start()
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
    page.goto(base + "/quoting/pricing")
    page.click("#paste summary")
    page.fill("#paste textarea", "Ground rod 8 ft  $14.20\nGround rod clamp  $2.15\nPull string  $9.99")
    page.click("#paste button[type=submit]")
    page.wait_for_selector("[data-paste-row]")
    check(page.locator("[data-paste-row]").count() == 3, "browser: the review lists the pasted rows")
    page.locator("[data-paste-row]").nth(2).locator("input[type=checkbox]").first.uncheck()
    page.locator("[data-paste-row]").nth(1).locator("input[name^=row_price_]").fill("2.50")
    page.click("button:has-text('Add the ticked rows')")
    page.wait_for_selector("text=From your list:")
    check(page.locator("text=2 items added").count() >= 1, "browser: Add adds the ticked rows and says so")
    with app.app_context():
        check(m.PriceItem.query.filter_by(name="Ground rod clamp").one().price == 2.5, "browser: a price changed in the review is used")
        check(m.PriceItem.query.filter_by(name="Pull string").count() == 0, "browser: the unticked row is not added")
    check(not errors, "browser: no script errors (%s)" % errors[:1])
    browser.close()
server.shutdown()
done()
