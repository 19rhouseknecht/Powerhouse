"""1.110.0 (the user, Dec 30, 2026, with a comparison-table mockup): Present a quote has a switch between the options as before and the
options side by side, cheapest on the left, each client line item a row sorted into groups by its words; nothing stored, no AI."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import check, done, make_site, sign_in, skip  # noqa: E402

m = make_site()
app, db = m.app, m.db
owner = sign_in(m)
os.environ.pop("OPENAI_API_KEY", None)

GEN = "Install a 26 kW Kohler standby generator"
ATS = "Install a 200A whole-home automatic transfer switch"
PERMIT = "Permits and inspections"
TIERS = [("Economy", [GEN, ATS, "Set the generator on a preformed pad", "Residential surge protection", PERMIT]),
         ("Bronze", [GEN, ATS, "Set the generator on a custom concrete pad", "Commercial surge protection", "Remote cellular monitoring",
                     "Cold weather kit", PERMIT, "1 year of generator maintenance"]),
         ("Silver", [GEN, ATS, "Set the generator on a custom concrete pad", "Industrial surge protection", "Remote cellular monitoring",
                     "Cold weather kit", PERMIT, "10 year generator and ATS warranty", "3 years of generator maintenance"]),
         ("Gold", [GEN, ATS, "Set the generator on a custom concrete pad", "Industrial surge protection", "Remote cellular monitoring",
                   "Cold weather kit", PERMIT, "10 year generator and ATS warranty", "5 years of generator maintenance",
                   "Lifetime craftsmanship warranty"])]
with app.app_context():
    me = m.User.query.filter_by(username="owner").first()
    person = m.Client(first_name="Pat", last_name="Lee"); db.session.add(person); db.session.flush()
    job = m.Job(client=person, title="Generator", job_number=990, address_line1="1 Main St", city="Sunbury", state="PA", postal_code="17801")
    db.session.add(job); db.session.flush()
    quote = m.Quote(job=job, created_by_user_id=me.id, status="confirmed", option_count=4, travel_origin_snapshot="", travel_destination_snapshot="")
    db.session.add(quote); db.session.flush()
    for pos, (tier, bl) in enumerate(TIERS):
        o = m.QuoteOption(tier=tier, title=tier, bullets_json=json.dumps(bl), position=pos); quote.options.append(o)
        o.lines.append(m.QuoteOptionService(service_name="Generator", example_quantity="1 ea", multiplier=1, unit_price=16000 + pos * 1500,
                                            material_unit_price=9000, labor_hours_per_unit=10, labor_rate_snapshot=100, manual_priced=True, position=0))
    db.session.commit()
    quote_id = quote.id
    data = m.quote_comparison(quote)
    tiers = [o.tier for o in data["options"]]
    rows = {r["label"]: (g["key"], r["cells"]) for g in data["groups"] for r in g["rows"]}

check(tiers == ["Economy", "Bronze", "Silver", "Gold"], "the cheapest option is on the left: %s" % tiers)
with app.app_context():
    GEN, ATS = m.professionalize_scope_bullet(GEN), m.professionalize_scope_bullet(ATS)
check(rows.get(GEN) == ("generator", [True] * 4) and rows.get(ATS, ("",))[0] == "generator", "the generator and transfer switch go together")
pad = next((v for k, v in rows.items() if "pad" in k.lower()), None)
check(pad and pad[1] == ["preformed", "custom concrete", "custom concrete", "custom concrete"],
      "a pad written a few words differently is one row saying each option's own: %s" % (pad,))
surge = next((v for k, v in rows.items() if "surge" in k.lower()), None)
check(surge and surge[0] == "protection" and surge[1] == ["Residential", "Commercial", "Industrial", "Industrial"], "surge protection by level: %s" % (surge,))
check(rows.get("Remote cellular monitoring") == ("protection", [None, True, True, True]), "an option without it says Not included")
upkeep = next((v for k, v in rows.items() if "maintenance" in k.lower()), None)
check(upkeep and upkeep[0] == "warranty" and upkeep[1] == [None, "1 year", "3 years", "5 years"], "maintenance by years: %s" % (upkeep,))
check(rows.get("10 year generator and ATS warranty", ("",))[0] == "warranty", "a generator warranty goes with warranty and upkeep, not the generator")
check(rows.get(PERMIT, ("",))[0] == "permits", "permits get their own group")
check(rows.get("Lifetime craftsmanship warranty") == ("warranty", [True] * 4)
      and sum(1 for k in rows if "craftsmanship" in k.lower()) == 1, "the craftsmanship warranty is one row every option has")
check(m.compare_group("Install a padded cover") == "other" and m.compare_group("Recessed LED lights in the kitchen") == "lighting",
      "groups go by whole words")
with app.app_context():
    check(m.compare_group("Install new 200A main panel") == "service", "a panel is electrical service")

page = owner.get("/quotes/%d" % quote_id).get_data(as_text=True)
check("data-compare" not in page and "proposal-option" in page and 'data-layout="compare"' in page,
      "the page opens on the options as before, with the switch at the top")
page = owner.get("/quotes/%d?layout=compare" % quote_id).get_data(as_text=True)
check("data-compare" in page and "proposal-options" not in page and "Electrical service" not in page and "Generator and transfer switch" in page,
      "Compare side by side draws the table, and only the groups it has")
check("Total investment" in page and "Not included" in page, "with the prices and Not included")
check("layout=compare" in page.split('data-layout="compare"')[0] or "view=without-pricing&amp;layout=compare" in page,
      "the pricing switch keeps the layout")
page = owner.get("/quotes/%d?layout=compare&view=without-pricing" % quote_id).get_data(as_text=True)
check("data-compare" in page and "Total investment" not in page, "without pricing hides the prices in the table too")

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
        skip("no browser (%s)" % str(exc).splitlines()[0][:100]); done()
    page = browser.new_page(viewport={"width": 1300, "height": 900})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(base + "/login"); page.fill("input[name=username]", "owner"); page.fill("input[name=password]", "a-long-password-1"); page.click("form button")
    page.goto(base + "/quotes/%d" % quote_id)
    page.click('[data-layout="compare"]')
    page.wait_for_selector("[data-compare]")
    page.click('.compare-plan[data-compare-col="2"]')
    picked = page.eval_on_selector_all(".is-picked", "els => els.map(e => e.getAttribute('data-compare-col'))")
    check(picked and set(picked) == {"2"} and len(picked) > 5, "tapping an option points out its whole column")
    page.click('.compare-plan[data-compare-col="2"]')
    check(not page.query_selector(".is-picked"), "tapping it again lets go")
    page.click('[data-layout="cards"]')
    page.wait_for_selector(".proposal-option")
    check(not page.query_selector("[data-compare]"), "the switch goes back to the options as before")
    check(not errors, "no script errors: %s" % errors)
    browser.close()
server.shutdown()
done()
