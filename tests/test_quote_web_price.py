"""1.60.0 — Find a price online (the user, Dec 7, 2026: "can the ai just get a price from the internet of a part matching whats typed
in? ... we can save that item", "it should also show a little image of what it found and a link to where its from"). Only when a
person presses it: one AI call with web search (time limit, no retries); the store's page is opened to see the price is on it; the
find is kept on the quote and drawn with its picture and a link; Use this price saves it through Type it in (the item on the
Pricing Sheet with its link and picture). The AI and the store pages are pretend; the browser half drives the page."""
import base64
import json
import os
import re
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in, skip  # noqa: E402

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
m = make_site()
app, db = m.app, m.db
owner = sign_in(m)

with app.app_context():
    client = m.Client(first_name="Pat", last_name="Lee", email="pat@example.test"); db.session.add(client); db.session.flush()
    owner_id = m.User.query.filter_by(username="owner").first().id
    job = m.Job(client=client, title="Pool bonding", job_number=976, description="Bond the pool", address_line1="1 Main St", city="Sunbury", state="PA", postal_code="17801")
    db.session.add(job); db.session.flush()
    quote = m.Quote(job=job, status="draft", option_count=1, created_by_user_id=owner_id, travel_origin_snapshot=m.get_dispatch_address(),
                    travel_destination_snapshot=job.job_address)
    db.session.add(quote); db.session.flush()
    option = m.QuoteOption(tier=m.quote_tiers(1)[0], title="Scope", bullets_json="[]"); quote.options.append(option)
    for i, part in enumerate(("Pool bonding lug, bronze", "Intermatic PS3000 pool timer", "Mystery widget")):
        option.lines.append(m.QuoteOptionService(service_name=part, example_quantity="Pricing pending", multiplier=2, unit_price=0, position=i))
    db.session.commit()
    job_id, quote_id = job.id, quote.id

ANSWERS = {
    "Pool bonding lug": {"found": True, "product_name": "Burndy KC22C bronze pool bonding lug", "price": 12.47, "unit": "each", "store": "Graybar",
                         "url": "https://www.graybar.example/p/kc22c", "image_url": "", "part_number": "KC22C", "note": "Same lug, bronze."},
    "Intermatic": {"found": True, "product_name": "Intermatic PS3000 pool timer", "price": 189.0, "unit": "ea", "store": "Home Depot",
                   "url": "https://www.homedepot.example/p/ps3000", "image_url": "https://images.homedepot.example/ps3000.jpg", "part_number": "PS3000", "note": ""},
    "Mystery": {"found": True, "product_name": "Widget", "price": 5, "unit": "ea", "store": "Somewhere", "url": "https://10.0.0.5/widget",
                "image_url": "", "part_number": "", "note": ""},
}
CALLS = []


class Reply:
    def __init__(self, data):
        self.output_text = json.dumps(data)


class FakeResponses:
    def create(self, **args):
        CALLS.append(args)
        for words, answer in ANSWERS.items():
            if words in args["input"]:
                return Reply(answer)
        return Reply({"found": False, "product_name": "", "price": 0, "unit": "", "store": "", "url": "", "image_url": "", "part_number": "",
                      "note": "No store lists it."})


class FakeOpenAI:
    def __init__(self, **kwargs):
        CALLS.append({"client": kwargs})
        self.responses = FakeResponses()


PAGES = {"https://www.graybar.example/p/kc22c": (200, b'<html><head><meta property="og:image" content="/img/kc22c.png"></head><body>Price $12.47 /ea</body></html>', "text/html"),
         "https://www.homedepot.example/p/ps3000": (403, b"Access denied", "text/html"),
         "https://www.graybar.example/img/kc22c.png": (200, PNG, "image/png"),
         "https://images.homedepot.example/ps3000.jpg": (200, PNG, "image/png")}
FETCHED = []


def transport(url):
    FETCHED.append(url)
    return PAGES.get(url, (404, b"", "text/html"))


m.OpenAI = FakeOpenAI
m.WEB_TRANSPORT = transport

page = owner.get("/quoting/generate/%d" % job_id).get_data(as_text=True)
check("data-web-go>" not in page, "without the AI connection there is no Find a price online button")
os.environ["OPENAI_API_KEY"] = "test-key"
page = owner.get("/quoting/generate/%d" % job_id).get_data(as_text=True)
check(page.count("data-web-go>") == 3 and "Find prices online for all 3" in page and not CALLS, "with it: a button on each item and one for all, and opening the page asks the AI nothing")
keys = dict((re.search(r'name="name_%s" value="([^"]*)"' % i, page).group(1), (i, k)) for i, k in re.findall(r'name="key_(\d+)" value="([^"]*)"', page))


def ask(name):
    return owner.post("/quotes/%d/web-price" % quote_id, data=dict(CSRF, key=keys[name][1], name=name))


r = ask("Pool bonding lug, bronze")
find = r.get_json()
call = next(c for c in CALLS if "input" in c)
check(r.status_code == 200 and find["found"] and find["price"] == 12.47 and find["unit"] == "ea" and find["store"] == "Graybar", "pressing it finds a price, its store and its unit")
check({"type": "web_search"} in call["tools"] and call["timeout"] == m.WEB_PRICE_TIMEOUT <= 120 and CALLS[0]["client"].get("max_retries") == 0,
      "one AI call with web search, a time limit and no retries")
check(find["seen"] is True and find["image"] == "https://www.graybar.example/img/kc22c.png", "the store's page is opened: the price is on it, and its picture is read from the page")
find = ask("Intermatic PS3000 pool timer").get_json()
check(find["found"] and find["seen"] is None and find["image"] == "https://images.homedepot.example/ps3000.jpg", "a store that won't show its page to the site: said, the AI's picture kept")
find = ask("Mystery widget").get_json()
check(not find["found"], "a page at an IP address (or not https) is never offered")
ANSWERS["Mystery"] = {"found": False, "product_name": "", "price": 0, "unit": "", "store": "", "url": "", "image_url": "", "part_number": "", "note": "Nothing sells a mystery widget."}
find = ask("Mystery widget").get_json()
check(not find["found"] and find["note"] == "Nothing sells a mystery widget.", "nothing found says why")
check(not m.public_https("https://localhost/x") and not m.public_https("http://www.example.com") and m.public_https("https://www.zoro.com/p/1"), "only public https pages are opened")

page = owner.get("/quoting/generate/%d" % job_id).get_data(as_text=True)
check("KC22C" in page and "graybar.example/p/kc22c" in page, "the find is kept on the quote: it's still there when the page opens again")


class Broken(FakeResponses):
    def create(self, **args):
        raise TimeoutError("took too long")


m.OpenAI = lambda **kw: type("C", (), {"responses": Broken()})()
r = ask("Mystery widget")
check(r.status_code == 503 and "didn't answer in time" in r.get_json()["error"], "a search that fails or times out says so; nothing is changed")
m.OpenAI = FakeOpenAI

# Use this price goes through Type it in: the item on the Pricing Sheet with its link and picture
i, k = keys["Pool bonding lug, bronze"]
owner.post("/quotes/%d/type-missing" % quote_id, data=dict(CSRF, typed=i, **{"key_%s" % i: k, "typed_name_%s" % i: "Burndy KC22C bronze pool bonding lug",
           "typed_price_%s" % i: "12.47", "typed_unit_%s" % i: "ea", "typed_link_%s" % i: "https://www.graybar.example/p/kc22c",
           "typed_save_%s" % i: "1", "typed_image_%s" % i: "https://www.graybar.example/img/kc22c.png"}))
with app.app_context():
    item = m.PriceItem.query.filter_by(name="Burndy KC22C bronze pool bonding lug").one()
    line = next(l for l in db.session.get(m.Quote, quote_id).options[0].lines if l.price_item_id == item.id)
    check(item.price == 12.47 and item.product_url == "https://www.graybar.example/p/kc22c" and line.source_url == item.product_url,
          "Use this price prices the line and saves the item with its link")
    check(item.image_source == "web" and item.image_path, "and its picture")

# ---------------------------------------------------------------- the browser
try:
    from playwright.sync_api import sync_playwright
except ImportError:
    skip("Playwright is not installed: the page was not driven")
    done()
app.config["TESTING"] = False
with app.app_context():
    user = m.User.query.filter_by(username="owner").first(); user.set_password("a-long-password-1"); db.session.commit()
import logging  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402
logging.getLogger("werkzeug").setLevel(logging.ERROR)
site = make_server("127.0.0.1", 0, app, threaded=True)
threading.Thread(target=site.serve_forever, daemon=True).start()
base = "http://127.0.0.1:%d" % site.server_port
with sync_playwright() as pw:
    exe = os.environ.get("PW_CHROMIUM") or None
    try:
        browser = pw.chromium.launch(executable_path=exe) if exe else pw.chromium.launch()
    except Exception as exc:  # noqa: BLE001
        skip("no browser (%s)" % str(exc).splitlines()[0][:100]); done()
    page = browser.new_page(viewport={"width": 1280, "height": 900})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.route("https://images.homedepot.example/**", lambda route: route.fulfill(status=200, body=PNG, content_type="image/png"))
    page.goto(base + "/login"); page.fill("input[name=username]", "owner"); page.fill("input[name=password]", "a-long-password-1"); page.click("form button")
    page.goto(base + "/quoting/generate/%d" % job_id)
    box = page.locator('[data-web-price][data-name="Intermatic PS3000 pool timer"]')
    check(box.locator(".web-find").count() == 1, "a find kept on the quote is drawn when the page opens")
    box.locator("[data-web-go]").click()
    box.locator(".web-find").wait_for(timeout=8000)
    link = box.locator(".web-find-link")
    check(link.get_attribute("href") == "https://www.homedepot.example/p/ps3000" and link.get_attribute("target") == "_blank"
          and "View it at Home Depot" in link.inner_text(), "it shows a link to the store's page that opens in a new tab")
    check(box.locator(".web-find-pic").count() == 1 and "$189.00 / ea at Home Depot" in box.inner_text(), "with a little picture of what it found and its price")
    if os.environ.get("SHOT"):
        page.screenshot(path=os.environ["SHOT"])
    box.locator("button:has-text('Use this price')").click()
    page.wait_for_load_state("domcontentloaded")
    page.wait_for_timeout(500)
    with app.app_context():
        item = m.PriceItem.query.filter_by(name="Intermatic PS3000 pool timer").first()
        check(item is not None and item.price == 189.0 and item.product_url.endswith("/p/ps3000") and item.image_source == "web",
              "Use this price saves it on the Pricing Sheet with the link and picture, and prices the quote")
    check(not errors, "no script errors%s" % ("" if not errors else ": " + "; ".join(errors[:3])))
    browser.close()
site.shutdown()
os.environ.pop("OPENAI_API_KEY", None)
done()
