"""1.104.0 — Cooper's part numbers for what needs a price (the user, Dec 21, 2026: "when generating a quote residental, to make it go
quicker ... search online and just search cooper electric with the ai and get a part number and the since we have that part number in
our database pull it for a suggested use this item. this shouldnt take much time and or damage really anything"). ONE AI call with web
search on Cooper Electric's site for every unpriced item, after a residential build or when pressed; the part numbers are matched on the
Pricing Sheet by part key and offered as Suggested with Use this; nothing is priced or changed until a person presses it. The AI is
pretend; the browser half presses the button."""
import json
import os
import re
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in, skip  # noqa: E402

m = make_site()
app, db = m.app, m.db
owner = sign_in(m)

with app.app_context():
    client = m.Client(first_name="Pat", last_name="Lee", email="pat@example.test"); db.session.add(client); db.session.flush()
    owner_id = m.User.query.filter_by(username="owner").first().id
    job = m.Job(client=client, title="Panel and plugs", job_number=981, description="New panel and outlets", kind="residential",
                address_line1="1 Main St", city="Sunbury", state="PA", postal_code="17801")
    db.session.add(job); db.session.flush()
    quote = m.Quote(job=job, status="draft", kind="residential", option_count=1, created_by_user_id=owner_id, setup_confirmed_at=m.datetime.utcnow())
    db.session.add(quote); db.session.flush()
    option = m.QuoteOption(tier=m.quote_tiers(1)[0], title="Scope", bullets_json="[]"); quote.options.append(option)
    for i, part in enumerate(("20 amp single pole breaker", "Tamper resistant duplex outlet 15A white", "Mystery widget")):
        option.lines.append(m.QuoteOptionService(service_name=part, example_quantity="Pricing pending", multiplier=3, unit_price=0, position=i))
    breaker = m.PriceItem(name="Square D QO 20A 1P breaker", lookup_key="sqd-qo-20a", category="Breakers", unit="ea", price=11.25, labor_hours_per_unit=0.25,
                          cooper_part_number="QO120", active=True)
    outlet = m.PriceItem(name="Leviton TR duplex receptacle 15A WH", lookup_key="lev-tr-15a", category=m.UNCONFIRMED, unit="ea", price=2.10, active=True)
    db.session.add_all([breaker, outlet]); db.session.flush()
    db.session.add(m.SupplierPartNumber(price_item_id=outlet.id, supplier="Leviton", part_number="T5320-W"))
    db.session.commit()
    job_id, quote_id, breaker_id, outlet_id, line_ids = job.id, quote.id, breaker.id, outlet.id, [l.id for l in option.lines]

ANSWER = {"20 amp": {"found": True, "product_name": "Square D QO120 20A 1-pole breaker", "cooper_number": "QO-120", "maker": "Square D",
                     "maker_part_number": "QO120", "url": "https://www.cooper-electric.com/p/qo120", "note": "Exact."},
          "Tamper": {"found": True, "product_name": "Leviton T5320-W", "cooper_number": "LEV T5320W", "maker": "Leviton",
                     "maker_part_number": "T5320-W", "url": "https://evil.example/p", "note": "Same outlet."},
          "Mystery": {"found": False, "product_name": "", "cooper_number": "", "maker": "", "maker_part_number": "", "url": "", "note": "Nothing fits."}}
CALLS, RAISE = [], []


class Reply:
    def __init__(self, data):
        self.output_text = json.dumps(data)


class FakeResponses:
    def create(self, **args):
        CALLS.append(args)
        if RAISE:
            raise RAISE.pop(0)
        if args["text"]["format"]["name"] != "powerhouse_cooper_parts":
            return Reply({})
        items = []
        for line in args["input"].split("\n"):
            bits = [b.strip() for b in line.split("|")]
            if len(bits) == 3 and bits[0] != "key":
                answer = next((a for words, a in ANSWER.items() if words in bits[1]), None)
                if answer:
                    items.append(dict(answer, key=bits[0]))
        return Reply({"items": items})


class FakeOpenAI:
    def __init__(self, **kwargs):
        CALLS.append({"client": kwargs})
        self.responses = FakeResponses()


m.OpenAI = FakeOpenAI
page = owner.get("/quoting/generate/%d" % job_id).get_data(as_text=True)
check("data-cooper-lookup-go>" not in page, "without the AI connection there is no Look up Cooper part numbers button")
os.environ["OPENAI_API_KEY"] = "test-key"
page = owner.get("/quoting/generate/%d" % job_id).get_data(as_text=True)
check("data-cooper-lookup-go>" in page and "Look up Cooper part numbers" in page and not CALLS,
      "with it there's a button, and opening the page asks the AI nothing")

app.config["COOPER_PARTS_SYNC"] = True
r = owner.post("/quotes/%d/cooper-parts" % quote_id, data=dict(CSRF))
check(r.status_code == 200 and r.get_json()["state"] == "done" and r.get_json()["found"] == 2, "pressing it looks them up: %s" % r.get_json())
asks = [c for c in CALLS if "input" in c]
check(len(asks) == 1 and asks[0]["tools"] == [{"type": "web_search", "filters": {"allowed_domains": ["cooper-electric.com"]}}]
      and asks[0]["timeout"] == m.COOPER_PARTS_TIMEOUT and next(c for c in CALLS if "client" in c)["client"].get("max_retries") == 0,
      "ONE AI call for every item, its web search kept to Cooper Electric's site, a time limit and no retries")
check(all(name in asks[0]["input"] for name in ("20 amp single pole breaker", "Tamper resistant duplex outlet 15A white", "Mystery widget")),
      "every item that needs a price is asked about")

page = owner.get("/quoting/generate/%d" % job_id).get_data(as_text=True)
cards = {re.search(r"<strong>([^<]+)</strong>", c).group(1): c for c in page.split('<div class="needs-price-card">')[1:]}
breaker_card, outlet_card, mystery_card = (cards["20 amp single pole breaker"], cards["Tamper resistant duplex outlet 15A white"], cards["Mystery widget"])
check("Suggested" in breaker_card and "Square D QO 20A 1P breaker" in breaker_card and ':%d"' % breaker_id in breaker_card.split("cooper-part-picks")[1],
      "Cooper's number (QO-120, with or without the dash) finds the Pricing Sheet item: Suggested, with Use this")
check("View it on Cooper" in breaker_card and "https://www.cooper-electric.com/p/qo120" in breaker_card, "with a link to Cooper's own page")
check(":%d\"" % outlet_id in outlet_card.split("cooper-part-picks")[1] and "Unconfirmed" in outlet_card and "evil.example" not in outlet_card,
      "the maker's number on a supplier part number finds Cooper's Unconfirmed item too; a page not on Cooper's site is never linked")
check("Suggested" not in mystery_card and "Nothing fits." in mystery_card, "nothing found says why")
with app.app_context():
    lines = [db.session.get(m.QuoteOptionService, i) for i in line_ids]
    check(all(l.is_missing for l in lines) and db.session.get(m.PriceItem, outlet_id).category == m.UNCONFIRMED,
          "looking them up prices nothing and confirms nothing")

# a part number not on the sheet yet is offered as a search; once an item with that number is added, it's Suggested
ANSWER["Mystery"] = {"found": True, "product_name": "Widget 9000", "cooper_number": "WID-9000", "maker": "Acme", "maker_part_number": "",
                     "url": "https://cooper-electric.com/p/wid", "note": ""}
owner.post("/quotes/%d/cooper-parts" % quote_id, data=dict(CSRF))
page = owner.get("/quoting/generate/%d" % job_id).get_data(as_text=True)
check('data-cooper-find="WID-9000"' in page and "isn't on the Pricing Sheet yet" in page, "a part number not on the sheet: Find #WID-9000 (the search box, with Search Cooper)")
with app.app_context():
    widget = m.PriceItem(name="Acme widget 9000", lookup_key="acme-widget-9000", category="General", unit="ea", price=4.0, cooper_part_number="WID9000", active=True)
    db.session.add(widget); db.session.commit(); widget_id = widget.id
page = owner.get("/quoting/generate/%d" % job_id).get_data(as_text=True)
check(":%d\"" % widget_id in page and 'data-cooper-find="WID-9000"' not in page, "an item added later with that number is Suggested the next time the page opens")

# Use this prices it from the Pricing Sheet
keys = dict((re.search(r'name="name_%s" value="([^"]*)"' % i, page).group(1), (i, k)) for i, k in re.findall(r'name="key_(\d+)" value="([^"]*)"', page))
i, key = keys["20 amp single pole breaker"]
with app.test_request_context():
    use_url = m.url_for("use_sheet_item", quote_id=quote_id)
owner.post(use_url, data=dict(CSRF, pick="%s:%d" % (i, breaker_id), **{"key_%s" % i: key}))
with app.app_context():
    line = db.session.get(m.QuoteOptionService, line_ids[0])
    check(not line.is_missing and line.price_item_id == breaker_id and line.material_unit_price == 11.25, "Use this prices it from the Pricing Sheet item")

# a failure says so
RAISE.append(RuntimeError("Looking up Cooper's part numbers needs the AI connection (Settings → AI)."))
r = owner.post("/quotes/%d/cooper-parts" % quote_id, data=dict(CSRF)).get_json()
check(r["state"] == "failed" and "AI connection" in r["error"], "a lookup that fails says so: %s" % r)
RAISE.append(Exception("400: web_search filters are not supported for this model"))
r = owner.post("/quotes/%d/cooper-parts" % quote_id, data=dict(CSRF)).get_json()
last = [c for c in CALLS if "input" in c][-1]
check(r["state"] == "done" and last["tools"] == [{"type": "web_search"}], "a model that can't keep the search to one site searches once more, told to use Cooper's")

# after a residential build it runs by itself (in its own thread live; here in the request)
with app.app_context():
    q = db.session.get(m.Quote, quote_id); q.cooper_parts_json = ""; db.session.commit()
before = len([c for c in CALLS if "input" in c])


def built(job, quote):
    m.after_caden_build(quote, {})
    db.session.commit()


with app.test_request_context():
    m.start_caden(db.session.get(m.Quote, quote_id), built)
with app.app_context():
    state = m.quote_cooper_parts(db.session.get(m.Quote, quote_id))["state"]
check(state == "done" and len([c for c in CALLS if "input" in c]) == before + 1, "a residential build looks up Cooper's part numbers once it's done (%s)" % state)
with app.app_context():
    q = db.session.get(m.Quote, quote_id); q.cooper_parts_json = ""; q.kind = "commercial"; db.session.commit()
with app.test_request_context():
    m.start_caden(db.session.get(m.Quote, quote_id), built)
with app.app_context():
    q = db.session.get(m.Quote, quote_id)
    check(m.quote_cooper_parts(q)["state"] == "" and len([c for c in CALLS if "input" in c]) == before + 1, "a commercial build doesn't")
    q.kind = "residential"; db.session.commit()
app.config["COOPER_PARTS_SYNC"] = False
with app.test_request_context():
    m.start_caden(db.session.get(m.Quote, quote_id), built)
with app.app_context():
    check(m.quote_cooper_parts(db.session.get(m.Quote, quote_id))["state"] == "", "other tests (Caden answered in the request) never start it")

# a lookup still running: the page says so and asks how it's going (a GET, cheap)
with app.app_context():
    q = db.session.get(m.Quote, quote_id); q.cooper_parts_json = json.dumps({"state": "working", "at": m.time.time(), "parts": {}}); db.session.commit()
page = owner.get("/quoting/generate/%d" % job_id).get_data(as_text=True)
check('data-state="working"' in page and "Looking up Cooper Electric" in page and "data-cooper-lookup-go>" not in page, "while it runs the page says so")
check(owner.get("/quotes/%d/cooper-parts" % quote_id).get_json()["state"] == "working", "and the page's ask reads where it is")
with app.app_context():
    q = db.session.get(m.Quote, quote_id); q.cooper_parts_json = json.dumps({"state": "working", "at": m.time.time() - 3600, "parts": {}}); db.session.commit()
check(owner.get("/quotes/%d/cooper-parts" % quote_id).get_json()["state"] == "failed", "one that never finished reads failed (it can be pressed again)")

# browser: press the button, the page comes back with the suggestion
app.config["COOPER_PARTS_SYNC"] = True
with app.app_context():
    q = db.session.get(m.Quote, quote_id); q.cooper_parts_json = ""; db.session.commit()
try:
    from playwright.sync_api import sync_playwright
except ImportError:
    skip("playwright is not installed"); os.environ.pop("OPENAI_API_KEY", None); done()
from werkzeug.serving import make_server  # noqa: E402

site = make_server("127.0.0.1", 0, app, threaded=True)
threading.Thread(target=site.serve_forever, daemon=True).start()
base = "http://127.0.0.1:%d" % site.server_port
with sync_playwright() as pw:
    exe = os.environ.get("PW_CHROMIUM") or None
    try:
        browser = pw.chromium.launch(executable_path=exe) if exe else pw.chromium.launch()
    except Exception as exc:  # noqa: BLE001
        skip("no browser (%s)" % str(exc).splitlines()[0][:100]); site.shutdown(); os.environ.pop("OPENAI_API_KEY", None); done()
    page = browser.new_page(viewport={"width": 1280, "height": 900})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(base + "/login"); page.fill("input[name=username]", "owner"); page.fill("input[name=password]", "a-long-password-1"); page.click("form button")
    page.goto(base + "/quoting/generate/%d" % job_id)
    check(page.locator(".cooper-suggested").count() == 0, "before the lookup nothing is Suggested")
    page.click("[data-cooper-lookup-go]")
    page.wait_for_selector(".cooper-suggested", timeout=20000)
    page.wait_for_load_state("domcontentloaded")
    check(page.locator(".cooper-suggested").count() >= 1 and page.locator(".cooper-suggested button:has-text('Use this')").count() >= 1,
          "pressing Look up Cooper part numbers brings the page back with Suggested items and Use this")
    finder = page.locator("[data-cooper-find]")
    if finder.count():
        finder.first.click()
        check(page.locator(".needs-price-card [data-sheet-search] input[type=search]").evaluate_all("els => els.some(e => e.value)"),
              "Find #… puts the part number in that item's search box")
    width = page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
    check(width, "nothing is wider than the screen")
    if os.environ.get("SHOT"):
        page.locator("#needs-price").screenshot(path=os.environ["SHOT"])
    check(not errors, "no script errors%s" % ("" if not errors else ": " + "; ".join(errors[:3])))
    browser.close()
site.shutdown()
os.environ.pop("OPENAI_API_KEY", None)
done()
