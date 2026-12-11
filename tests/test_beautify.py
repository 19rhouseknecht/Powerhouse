"""Manual edit of a saved quote -> ✨ Beautify: an option's line items, as typed on the page, rewritten in the proposal's
professional wording ("Turnkey installation of …", "Detailed upgrade of …"): same number and order, nothing saved until Save.
Without the AI (or when it answers with a different number) the rule-based clean-up is used. Browser half: the button
fills the boxes; Save keeps them. Nothing calls OpenAI."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in, skip  # noqa: E402

m = make_site()
app, db = m.app, m.db
with app.app_context():
    person = m.Client(first_name="Kim", last_name="Doe"); db.session.add(person); db.session.flush()
    job = m.Job(client=person, title="Panel", job_number=999, address_line1="9 Oak Ln", city="Lititz", state="PA", postal_code="17543")
    db.session.add(job); db.session.flush()
    q = m.Quote(job=job, status="confirmed", title="Panel options", option_count=3); db.session.add(q); db.session.flush()
    for t, tier in enumerate(m.quote_tiers(3)):
        q.options.append(m.QuoteOption(tier=tier, title="Option %d" % t, description="New panel.", position=t,
                                       bullets_json=json.dumps(["add new 200 amp panel", "gfci outlets in kitchen", "Permit"])))
    db.session.commit(); quote_id = q.id
owner = sign_in(m)
LINES = ["add new 200 amp panel", "gfci outlets in kitchen", "Permit"]

# without the AI: the rule-based clean-up
r = owner.post("/quotes/%d/beautify" % quote_id, data=dict(CSRF, **{"lines[]": LINES, "tier": "Gold"}), headers={"Accept": "application/json"})
check(r.json["how"] == "rules" and len(r.json["lines"]) == 3 and r.json["lines"][0].startswith("Turnkey installation of")
      and "water-protection" in r.json["lines"][1].lower(), "without the AI, Beautify still tidies them by the rules: %s" % r.json["lines"])

SEEN = []


class FakeOpenAI:
    def __init__(self, *a, **k):
        self.responses = self

    def create(self, **kw):
        SEEN.append(kw)
        lines = json.loads(kw["input"])["lines"]
        out = {"lines": ["Detailed upgrade to a new 200-amp electrical panel", "Turnkey installation of water-protection receptacles in the kitchen",
                         "Electrical permit and township inspection"]} if len(lines) == 3 else {"lines": ["only one"]}
        return type("R", (), {"output_text": json.dumps(out), "model": kw.get("model")})()


m.OpenAI = FakeOpenAI
os.environ["OPENAI_API_KEY"] = "test-key-not-used"
r = owner.post("/quotes/%d/beautify" % quote_id, data=dict(CSRF, **{"lines[]": LINES, "tier": "Gold", "title": "Panel upgrade"}), headers={"Accept": "application/json"})
check(r.json["how"] == "ai" and r.json["lines"][0] == "Detailed upgrade to a new 200-amp electrical panel" and len(r.json["lines"]) == 3,
      "with the AI, each line is rewritten professionally, same number and order")
check("Turnkey installation of" in SEEN[-1]["instructions"] and "Detailed" in SEEN[-1]["instructions"] and "Panel upgrade" in SEEN[-1]["instructions"],
      "the AI is given the scope phrases and what the option is")
r = owner.post("/quotes/%d/beautify" % quote_id, data=dict(CSRF, **{"lines[]": LINES[:2]}), headers={"Accept": "application/json"})
check(r.json["how"] == "rules" and len(r.json["lines"]) == 2, "an AI answer with a different number of lines is never used")
with app.app_context():
    check(json.loads(db.session.get(m.Quote, quote_id).options[0].bullets_json) == LINES, "Beautify saves nothing by itself")

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    skip("Playwright is not installed (browser half)"); done()
import threading  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402

with app.test_request_context():
    edit_url = m.url_for("edit_saved_quote", quote_id=quote_id)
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
    page.goto(base + edit_url)
    check(page.locator("[data-beautify]").count() == 3 and page.locator("[data-beautify-all]").count() == 1, "each option has ✨ Beautify, and there is Beautify all")
    page.click("[data-beautify-all]")
    page.locator(".saved-line-row input.just-beautified").first.wait_for(timeout=8000)
    page.wait_for_function("document.querySelectorAll('.saved-line-row input.just-beautified').length === 9", timeout=8000)
    values = page.locator(".saved-line-row input:not([type=hidden])").evaluate_all("xs => xs.map(x => x.value)")
    check(values.count("Detailed upgrade to a new 200-amp electrical panel") == 3, "Beautify all rewrites every option's line items on the page")
    page.click("button:has-text('Save manual changes')")
    page.wait_for_load_state()
    with app.app_context():
        saved = json.loads(sorted(db.session.get(m.Quote, quote_id).options, key=lambda o: o.position)[0].bullets_json)
        check(saved[0] == "Detailed upgrade to a new 200-amp electrical panel", "and Save keeps them")
    check(not errors, "no script errors" + ("" if not errors else ": " + "; ".join(errors)))
    browser.close()
done()
