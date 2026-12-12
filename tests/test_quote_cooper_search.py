"""1.59.0 — staying on the quote page to find a part (the user, Dec 7, 2026: "how can i avoid this process and just stay in the
power house flow quote page the whole time?"). The quote's Find it box reads sizes the way Cooper writes them (16x16x8 finds
"16 in. x 16 in. x 8 in.", never 16x16x6 or 160x16x8), forgives plurals and dashes in part numbers, and shows Cooper's catalog
items already on the Pricing Sheet (Unconfirmed; Use this confirms one). Search Cooper runs Cooper's own search through the
office listener and every product comes back as a Pricing Sheet item to Use. Needs a price has a red Remove · not needed
button per item. The listener half runs against a pretend Cooper; the browser half drives the page."""
import asyncio
import base64
import importlib.util
import os
import re
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, ROOT, check, done, make_site, sign_in, skip  # noqa: E402

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
m = make_site()
app, db = m.app, m.db
owner = sign_in(m)
TOKEN = "listener-token-search"

with app.app_context():
    U = m.UNCONFIRMED
    rows = [("Hoffman enclosure 16 in. x 16 in. x 8 in., gray", "General", "A16168CHNFGY", 389.0),
            ("Hoffman A1616 enclosure 16 x 16 x 6", U, "A16166CHNF", 301.0),
            ("Wiegmann box 160x16x8", U, "W160168", 99.0),
            ("Saginaw SCE-16H1608LP enclosure, 16.00 X 16.00 X 8.00", U, "SCE-16H1608LP", 412.5),
            ("Square D QO 20A single pole breaker", U, "QO120", 9.4),
            ("Junction box 4 in. square", "Boxes", "52151", 2.1)]
    for name, category, part, price in rows:
        db.session.add(m.PriceItem(name=name, lookup_key=m.normalize_item_name(name), category=category, unit="ea", price=price, cooper_part_number=part,
                                   notes="Added from Cooper's catalog · Cooper: Enclosures" if category == U else ""))
    from werkzeug.security import generate_password_hash
    db.session.add(m.CompanySetting(key=m.LOCAL_COOPER_TOKEN_KEY, value=generate_password_hash(TOKEN)))
    client = m.Client(first_name="Pat", last_name="Lee", email="pat@example.test"); db.session.add(client); db.session.flush()
    owner_id = m.User.query.filter_by(username="owner").first().id
    job = m.Job(client=client, title="Panel job", job_number=975, address_line1="1 Main St", city="Sunbury", state="PA", postal_code="17801")
    db.session.add(job); db.session.flush()
    quote = m.Quote(job=job, status="draft", option_count=1, created_by_user_id=owner_id, travel_origin_snapshot=m.get_dispatch_address(),
                    travel_destination_snapshot=job.job_address)
    db.session.add(quote); db.session.flush()
    option = m.QuoteOption(tier=m.quote_tiers(1)[0], title="Scope", bullets_json="[]"); quote.options.append(option)
    for i, part in enumerate(("NEMA 4X enclosure 16x16x8", "Ceiling access panel", "Gutter 6x6x36")):
        option.lines.append(m.QuoteOptionService(service_name=part, example_quantity="Pricing pending", multiplier=1, unit_price=0, position=i))
    db.session.commit()
    job_id, quote_id = job.id, quote.id


def find(q, **extra):
    args = dict(q=q, cooper="1", **extra)
    return owner.get("/quoting/pricing/find.json", query_string=args).get_json()["results"]


def names(results):
    return [r["name"] for r in results]


# ---------------------------------------------------------------- the quote's search
hits = names(find("16x16x8"))
check("Hoffman enclosure 16 in. x 16 in. x 8 in., gray" in hits and "Saginaw SCE-16H1608LP enclosure, 16.00 X 16.00 X 8.00" in hits,
      "16x16x8 finds Cooper's ways of writing it (16 in. x 16 in. x 8 in., 16.00 X 16.00 X 8.00)")
check(not any("16 x 16 x 6" in n or "160x16x8" in n for n in hits), "and never 16x16x6 or 160x16x8")
check(hits[0] == "Hoffman enclosure 16 in. x 16 in. x 8 in., gray", "your confirmed item comes before Cooper's catalog")
check(set(names(find("16 x 16 x 8 enclosures"))) >= {"Hoffman enclosure 16 in. x 16 in. x 8 in., gray"}, "spaces and a plural (\"enclosures\") still find it")
qo = find("QO120")
check(qo and qo[0]["name"] == "Square D QO 20A single pole breaker" and "not confirmed yet" in qo[0]["kind"],
      "a pasted Cooper part number finds an item from Cooper's catalog, marked not confirmed yet")
check(names(find("SCE16H1608LP"))[:1] == ["Saginaw SCE-16H1608LP enclosure, 16.00 X 16.00 X 8.00"], "a part number typed without its dashes is found")
check(not owner.get("/quoting/pricing/find.json?q=QO120").get_json()["results"], "other searches (a job's materials) still leave Cooper's catalog out")
check(names(find("junction boxes")) == ["Junction box 4 in. square"], "\"boxes\" finds \"box\"")

# Use this on a Cooper catalog item prices the line and confirms the item
page = owner.get("/quoting/generate/%d" % job_id).get_data(as_text=True)
keys = re.findall(r'name="key_(\d+)" value="([^"]*)"', page)
key_of = {re.search(r'name="name_%s" value="([^"]*)"' % i, page).group(1): (i, k) for i, k in keys}
i, k = key_of["NEMA 4X enclosure 16x16x8"]
with app.app_context():
    saginaw = m.PriceItem.query.filter_by(cooper_part_number="SCE-16H1608LP").one().id
owner.post("/quotes/%d/use-sheet-item" % quote_id, data=dict(CSRF, pick="%s:%d" % (i, saginaw), **{"key_%s" % i: k}))
with app.app_context():
    line = next(l for l in db.session.get(m.Quote, quote_id).options[0].lines if l.price_item_id == saginaw)
    item = db.session.get(m.PriceItem, saginaw)
    check(line.material_unit_price == 412.5 and item.category != m.UNCONFIRMED, "Use this prices the line and confirms the Cooper item")

# ---------------------------------------------------------------- the red Remove · not needed button
page = owner.get("/quoting/generate/%d" % job_id).get_data(as_text=True)
check('name="remove"' in page and "Remove · not needed" in page and "data-not-needed" not in page and "Remove the ones marked" not in page,
      "each item needing a price has its own Remove · not needed button (no checkbox)")
keys = re.findall(r'name="key_(\d+)" value="([^"]*)"', page)
form = dict(CSRF, count=str(len(keys)), remove=next(i for i, k in keys if "ceiling access" in k))
for i, k in keys:
    form["key_%s" % i] = k
    form["name_%s" % i] = re.search(r'name="name_%s" value="([^"]*)"' % i, page).group(1)
owner.post("/quotes/%d/use-prices" % quote_id, data=form)
with app.app_context():
    left = [l.service_name for l in db.session.get(m.Quote, quote_id).options[0].lines]
    check("Ceiling access panel" not in left and "Gutter 6x6x36" in left, "pressing it removes that one item, nothing else")

# ---------------------------------------------------------------- Search Cooper: the queue and the listener's answer
api = {"Authorization": "Bearer " + TOKEN, "User-Agent": "PowerHouseFlow-LocalCooperUpdater/2.11"}
with app.app_context():
    batch = m.PriceSyncBatch(supplier="cooper"); db.session.add(batch); db.session.flush()
    db.session.add(m.PriceSyncRun(batch=batch, mode="catalog", total=0, limit_items=50)); db.session.commit()
r = owner.post("/quoting/cooper-search", data=dict(CSRF, q="16x16x8 hoffman"))
status_url = r.get_json()["status_url"]
st = owner.get(status_url).get_json()
check(st["status"] == "queued" and st["q"] == "16x16x8 hoffman", "Search Cooper is queued for the office listener")
check(owner.post("/quoting/cooper-search", data=dict(CSRF, q="16X16X8 HOFFMAN")).get_json()["status_url"] == status_url, "asking again for the same words watches the same search")
command = owner.get("/api/local-cooper/commands/next", headers=api).get_json()["command"]
check(command["mode"] == "search" and command["q"] == "16x16x8 hoffman", "the listener gets the search before a catalog run that was waiting")
batch_id = command["id"]
r = owner.post("/api/local-cooper/commands/%d/search" % batch_id, headers=api, json={"finished": False, "skipped": 1, "products": [
    {"part_number": "A16168CHNFGY", "name": "Hoffman enclosure 16x16x8 gray", "source_price": 395.0, "source_quantity": 1, "source_unit": "ea"},
    {"part_number": "A16168CHQRFG", "name": "Hoffman A16168CHQRFG enclosure 16 x 16 x 8, quarter-turn", "source_price": 455.0, "source_quantity": 1,
     "source_unit": "ea", "product_url": "https://www.cooper-electric.com/product/A16168CHQRFG"}]})
reply = r.get_json()
check(r.status_code == 201 and set(reply["items"]) == {"A16168CHNFGY", "A16168CHQRFG"}, "the listener's products come back with their Pricing Sheet ids")
with app.app_context():
    new = m.PriceItem.query.filter_by(cooper_part_number="A16168CHQRFG").one()
    old = m.PriceItem.query.filter_by(cooper_part_number="A16168CHNFGY").one()
    check(new.category == m.UNCONFIRMED and new.price == 455.0 and new.product_url.endswith("A16168CHQRFG"), "a product new to the Pricing Sheet is added (Unconfirmed, Cooper's price and page)")
    check(old.price == 389.0 and m.PriceItem.query.filter_by(cooper_part_number="A16168CHNFGY").count() == 1, "one already there is used as it is: never doubled, its price never changed")
    new_id = new.id
st = owner.get(status_url).get_json()
check(st["status"] == "running" and [r["part"] for r in st["results"]] == ["A16168CHNFGY", "A16168CHQRFG"], "the page sees the products as soon as they arrive")
r = owner.post("/api/local-cooper/commands/%d/image" % batch_id, headers=api, json={"item_id": new_id, "part_number": "A16168CHQRFG", "data": base64.b64encode(PNG).decode()})
owner.post("/api/local-cooper/commands/%d/search" % batch_id, headers=api, json={"finished": True, "products": []})
st = owner.get(status_url).get_json()
check(st["status"] == "complete" and st["results"][1]["image"] and "new to the Pricing Sheet" in st["results"][1]["kind"], "then their pictures, and the search is done")
old_api = dict(api, **{"User-Agent": "PowerHouseFlow-LocalCooperUpdater/2.10"})
owner.post("/quoting/cooper-search", data=dict(CSRF, q="gutter"))
with app.app_context():
    m.PriceSyncRun.query.filter_by(mode="catalog").one().status = "complete"; db.session.commit()
owner.get("/api/local-cooper/commands/next", headers=old_api)
with app.app_context():
    run = m.PriceSyncRun.query.filter_by(mode="search").order_by(m.PriceSyncRun.id.desc()).first()
    check(run.status == "failed" and "v2.11" in run.error_message, "an older listener can't search: the page says to download v2.11")
check(re.search(r'LISTENER_VERSION = "2\.11"', open(os.path.join(ROOT, "tools", "cooper_price_listener.py")).read()), "the listener is v2.11")

# ---------------------------------------------------------------- the listener against a pretend Cooper
try:
    import playwright.async_api  # noqa: F401
    from playwright.sync_api import sync_playwright
except ImportError:
    skip("Playwright is not installed: the listener and the page were not driven")
    done()

from flask import Flask, request, make_response, redirect  # noqa: E402
cooper = Flask("pretend_cooper_search")
CATALOG = {"A16168CHNFGY": ("Hoffman enclosure 16 in. x 16 in. x 8 in., gray", "389.00", "/ea"),
           "A16168CHQRFG": ("Hoffman enclosure 16 in. x 16 in. x 8 in., quarter-turn", "455.00", "/ea"),
           "CALLONLY1": ("Hoffman 16x16x8 stainless, call for price", "", "/ea")}
HEAD = "<html><body>%s</body></html>"


@cooper.route("/")
def home():
    if request.cookies.get("auth"):
        return HEAD % '<a href="/logout">Log Out</a>'
    return HEAD % """<div class="dropdown"><button class="dropdown-toggle" onclick="document.getElementById('f').style.display='block'">Log In</button>
    <form id="f" style="display:none" method="post" action="/login"><input id="UserName" name="UserName"><input id="Password" name="Password" type="password"><button type="submit">Log In</button></form></div>"""


@cooper.route("/login", methods=["POST"])
def login():
    resp = make_response(redirect("/"))
    resp.set_cookie("auth", "1", max_age=3600)
    return resp


@cooper.route("/product/search")
def search():
    q = request.args.get("q", "").lower()
    cards = "".join(f"""<div class="product productCard" data-product-id="{part}"><a href="/product/{part}"><img data-src="/img/{part}.png" src="data:image/gif;base64,R0lGODlhAQABAAAAACw="></a>
        <span data-analytics-description="{name}">{name}</span><span class="pricerPerQty" data-price="{price if request.cookies.get('auth') else ''}"></span><small class="priceUOM">{uom}</small></div>"""
                    for part, (name, price, uom) in CATALOG.items() if "16x16x8" in q or q in name.lower())
    return HEAD % f"""<div id="productSearchResults">{cards}</div>
    <script>setTimeout(() => document.querySelectorAll('.pricerPerQty').forEach(e => e.setAttribute('data-analytics-price', e.dataset.price)), 300)</script>"""


@cooper.route("/img/<part>.png")
def picture(part):
    resp = make_response(PNG); resp.headers["Content-Type"] = "image/png"
    return resp


import logging  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402
logging.getLogger("werkzeug").setLevel(logging.ERROR)
cooper_server = make_server("127.0.0.1", 0, cooper, threaded=True)
threading.Thread(target=cooper_server.serve_forever, daemon=True).start()
os.environ["COOPER_HOME"] = "http://127.0.0.1:%d/" % cooper_server.server_port
os.environ["COOPER_BROWSER_CHANNEL"] = ""
if os.environ.get("PW_CHROMIUM"):
    os.environ["COOPER_BROWSER_PATH"] = os.environ["PW_CHROMIUM"]
spec = importlib.util.spec_from_file_location("cooper_price_listener_search", os.path.join(ROOT, "tools", "cooper_price_listener.py"))
listener = importlib.util.module_from_spec(spec); spec.loader.exec_module(listener)
listener.PROFILE_DIRECTORY = __import__("pathlib").Path(tempfile.mkdtemp(prefix="cooper-profile-"))
sent, pictures = [], []


def send(products, skipped, message, finished):
    sent.append({"products": products, "skipped": skipped, "finished": finished})
    return {"items": {p["part_number"]: n + 1 for n, p in enumerate(products)}}


try:
    found = asyncio.run(listener.search_cooper({"cooper_username": "office", "cooper_password": "secret"}, "16x16x8 hoffman", send,
                                               lambda item_id, part, data: pictures.append(part), headless=True))
except Exception as error:  # noqa: BLE001
    if "xecutable" in str(error):
        skip("no browser to drive the listener (%s)" % str(error).splitlines()[0][:100]); done()
    raise
first = sent[0]
check([p["part_number"] for p in first["products"]] == ["A16168CHNFGY", "A16168CHQRFG"] and first["skipped"] == 1,
      "the listener reads Cooper's results once their prices arrive (one with no price is left out)")
check(first["products"][0]["source_price"] == 389.0 and first["products"][1]["product_url"].endswith("/product/A16168CHQRFG"), "with the price and the product's page")
check(sorted(pictures) == ["A16168CHNFGY", "A16168CHQRFG"] and sent[-1]["finished"], "then sends each picture and says it's finished")
cooper_server.shutdown()

# ---------------------------------------------------------------- the browser: type, Search Cooper, Use this
app.config["TESTING"] = False
with app.app_context():
    user = m.User.query.filter_by(username="owner").first(); user.set_password("a-long-password-1"); db.session.commit()
site = make_server("127.0.0.1", 0, app, threaded=True)
threading.Thread(target=site.serve_forever, daemon=True).start()
base = "http://127.0.0.1:%d" % site.server_port
with sync_playwright() as pw:
    exe = os.environ.get("PW_CHROMIUM") or None
    browser = pw.chromium.launch(executable_path=exe) if exe else pw.chromium.launch()
    page = browser.new_page(viewport={"width": 1280, "height": 900})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(base + "/login"); page.fill("input[name=username]", "owner"); page.fill("input[name=password]", "a-long-password-1"); page.click("form button")
    page.goto(base + "/quoting/generate/%d" % job_id)
    bg = page.locator(".needs-price-remove").first.evaluate("e => getComputedStyle(e).backgroundColor")
    check(bg in ("rgb(220, 38, 38)", "rgb(185, 28, 28)"), "the Remove · not needed button is red (%s)" % bg)
    box = page.locator("[data-sheet-search]").first
    asked = []
    page.on("request", lambda r: asked.append(r.url) if "/quoting/pricing/find.json" in r.url else None)
    box.locator("input").click()
    box.locator("input").press_sequentially("6x6x3 gut", delay=260)          # 1.86.0: typed with pauses: one search at a time, the latest words win
    page.wait_for_timeout(1200)
    check(len(asked) <= 9 and "gut" in (asked[-1] if asked else ""), "typing sends one search at a time and the last one is what was typed (%d asked)" % len(asked))
    check("Search Cooper for “6x6x3 gut”" in page.locator("[data-cooper-search]").first.inner_text(), "and the results shown are for the latest words")
    box.locator("input").fill("6x6x36 gutter")
    page.wait_for_function("() => [...document.querySelectorAll('[data-cooper-search]')].some(b => b.textContent.includes('6x6x36 gutter'))", timeout=5000)
    check("Search Cooper for “6x6x36 gutter”" in page.locator("[data-cooper-search]").first.inner_text(), "typing offers Search Cooper for what was typed")
    page.locator("[data-cooper-search]").first.click()
    page.wait_for_selector(".cooper-search-said", timeout=5000)
    deadline = time.time() + 10
    command = None
    while time.time() < deadline and command is None:        # the office listener picks it up
        command = owner.get("/api/local-cooper/commands/next", headers=api).get_json().get("command")
        time.sleep(0.3)
    check(command and command["mode"] == "search" and command["q"] == "6x6x36 gutter", "the click queues the search for the listener")
    owner.post("/api/local-cooper/commands/%d/search" % command["id"], headers=api, json={"finished": True, "products": [
        {"part_number": "G6636", "name": "Hoffman wireway 6 in. x 6 in. x 36 in.", "source_price": 88.0, "source_quantity": 1, "source_unit": "ea"}]})
    page.wait_for_selector(".cooper-search-results .sheet-pick", timeout=8000)
    page.screenshot(path=os.environ.get("SHOT", os.path.join(tempfile.gettempdir(), "cooper-search.png")), full_page=False)
    check("Hoffman wireway 6 in. x 6 in. x 36 in." in page.locator(".cooper-search-results").inner_text() and "Cooper shows 1" in page.locator(".cooper-search-said").inner_text(),
          "Cooper's product shows on the quote, with Use this")
    page.locator(".cooper-search-results button:has-text('Use this')").first.click()
    page.wait_for_load_state("domcontentloaded")
    with app.app_context():
        line = next(l for l in db.session.get(m.Quote, quote_id).options[0].lines if l.service_name.startswith("Hoffman wireway"))
        check(line.material_unit_price == 88.0 and line.price_item.category != m.UNCONFIRMED, "Use this prices the line from Cooper and keeps the item on the Pricing Sheet")
    check(not errors, "no script errors%s" % ("" if not errors else ": " + "; ".join(errors[:3])))
    browser.close()
site.shutdown()
done()
