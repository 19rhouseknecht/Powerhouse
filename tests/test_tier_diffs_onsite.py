"""1.98.0 (the user, Dec 14, 2026):
"Within manual editing of a quote Add descriptions one sentence within the option highlighting the differences from the tier above it.
Highlight the differences in the list. AI should do this after manual changes are saved."
"On site checklist needs to be a step by step process, what does the client want done. Why do they want it done, Move to checklist for
additional things / help build options, what did you observe about what the client wanted that will maybe be a challenge"."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in, skip  # noqa: E402

m = make_site()
app, db = m.app, m.db
owner = sign_in(m)
os.environ.pop("OPENAI_API_KEY", None)

A = "Professional replacement of the electrical panel"
B = "Turnkey installation of a whole-home surge protector"
C = "Turnkey installation of an outdoor outlet"
D = "Complete inspection and testing of the smoke detectors"
with app.app_context():
    me = m.User.query.filter_by(username="owner").first()
    person = m.Client(first_name="Pat", last_name="Lee"); db.session.add(person); db.session.flush()
    job = m.Job(client=person, title="Panel", description="Panel is old", job_number=985, address_line1="1 Main St", city="Sunbury", state="PA", postal_code="17801")
    db.session.add(job); db.session.flush()
    quote = m.Quote(job=job, created_by_user_id=me.id, status="confirmed", option_count=3, travel_origin_snapshot="", travel_destination_snapshot="")
    db.session.add(quote); db.session.flush()
    for pos, (tier, bl) in enumerate([("Economy", [A]), ("Silver", [A, B]), ("Gold", [A, B, C, D])]):
        o = m.QuoteOption(tier=tier, title=tier + " panel", bullets_json=json.dumps(bl), position=pos); quote.options.append(o)
        o.lines.append(m.QuoteOptionService(service_name="Panel", example_quantity="1 ea", multiplier=1, unit_price=900 + pos * 100, material_unit_price=500,
                                            labor_hours_per_unit=4, labor_rate_snapshot=100, manual_priced=True, position=0))
    db.session.commit()
    quote_id, job_id = quote.id, job.id
    ids = {o.tier: o.id for o in quote.options}


def opt(tier):
    return db.session.get(m.QuoteOption, ids[tier])


def form(changes=None, diffs=None):
    data = dict(CSRF, quote_title="Panel", quote_introduction="")
    with app.app_context():
        for o in db.session.get(m.Quote, quote_id).options:
            lines = (changes or {}).get(o.tier, list(o.bullets))
            data.update({"option_tier_%d" % o.id: o.tier, "option_title_%d" % o.id: o.title, "option_description_%d" % o.id: "",
                         "option_price_%d" % o.id: "%.2f" % o.total, "option_bullets_%d[]" % o.id: lines,
                         "option_diff_%d" % o.id: (diffs or {}).get(o.tier, o.tier_diff_text), "option_diff_was_%d" % o.id: o.tier_diff_text})
    return data


# ---- what's new is worked out from the line items ----
with app.app_context():
    check(opt("Economy").below is None and opt("Silver").below.tier == "Economy" and opt("Gold").below.tier == "Silver", "each option knows the one below it")
    check(opt("Silver").bullet_marks == [(A, False), (B, True)], "Silver's surge protector is new over Economy, the panel is not")
    check([new for _, new in opt("Gold").bullet_marks] == [False, False, True, True], "Gold's outlet and smoke detectors are new over Silver")
    check(not any(new for _, new in opt("Economy").bullet_marks), "the lowest option highlights nothing")
    check([o.tier for o in m.tier_diffs_due(db.session.get(m.Quote, quote_id))] == ["Silver", "Gold"], "Silver and Gold need a sentence, Economy doesn't")

page = owner.get("/quotes/%d/manual-edit" % quote_id).get_data(as_text=True)
check(page.count("saved-line-row is-new") == 3, "the manual editor highlights the three line items the tier below doesn't have")
check("What's different from Economy" in page and "What's different from Silver" in page and "One sentence about this option" in page,
      "each option has its one-sentence box, named after the option below it")
check("data-tier-diffs=" not in page, "opening the editor asks Caden for nothing")
pres = owner.get("/quotes/%d" % quote_id).get_data(as_text=True)
check("data-tier-diffs=" not in pres, "neither does opening the presentation (old quotes are not rewritten by a page load)")

# ---- save: the presentation asks for the sentences once ----
r = owner.post("/quotes/%d/manual-edit" % quote_id, data=form())
check(r.status_code == 302 and "diffs=1" in r.headers["Location"], "saving goes back to the presentation, asking for the sentences")
pres = owner.get(r.headers["Location"]).get_data(as_text=True)
check('data-tier-diffs="/quotes/%d/tier-differences"' % quote_id in pres, "which the page asks Caden for after it opens")
check(pres.count('class="is-new"') == 3, "the presentation highlights the new line items too")

r = owner.post("/quotes/%d/tier-differences" % quote_id, data=CSRF).get_json()
check(r["how"] == "rules", "without the AI the sentences are written by rules")
check(r["sentences"][str(ids["Silver"])]["text"] == "Everything in Economy, plus turnkey installation of a whole-home surge protector.",
      "Silver: everything in Economy, plus the surge protector")
check(r["sentences"][str(ids["Gold"])]["text"].startswith("Everything in Silver, plus turnkey installation of an outdoor outlet and complete inspection"),
      "Gold: everything in Silver, plus the outlet and the smoke detectors")
check(str(ids["Economy"]) not in r["sentences"], "the lowest option gets none")
with app.app_context():
    check(not m.tier_diffs_due(db.session.get(m.Quote, quote_id)), "nothing is due once written")
pres = owner.get("/quotes/%d?diffs=1" % quote_id).get_data(as_text=True)
check("data-tier-diffs=" not in pres and "Everything in Economy, plus" in pres, "the presentation shows them and asks again for nothing")
check(owner.post("/quotes/%d/tier-differences" % quote_id, data=CSRF).get_json()["sentences"] == {}, "asking again writes nothing")
check(owner.post("/quotes/%d/tier-differences" % quote_id, data={}).status_code == 400, "the ask needs the form's token")

# ---- with the AI: one call for what changed ----
calls = []


class FakeOpenAI:
    def __init__(self, *a, **k):
        self.responses = self

    def create(self, **kw):
        calls.append(kw)
        asked = json.loads(kw["input"])["options"]
        out = [{"id": a["id"], "sentence": ("Everything in %s, plus a weatherproof outdoor outlet and an outdoor light" % a["below"])} for a in asked]
        if asked and asked[0]["tier"] == "Platinum":
            out = [{"id": asked[0]["id"], "sentence": "Adds everything for only $499 more."}]
        return type("R", (), {"output_text": json.dumps({"options": out}), "output": []})()


os.environ["OPENAI_API_KEY"] = "sk-test"
m.OpenAI = FakeOpenAI
E = "Turnkey installation of an outdoor light"
owner.post("/quotes/%d/manual-edit" % quote_id, data=form({"Gold": [A, B, C, D, E]}))
with app.app_context():
    check([o.tier for o in m.tier_diffs_due(db.session.get(m.Quote, quote_id))] == ["Gold"], "changing Gold's line items makes only Gold's sentence due")
r = owner.post("/quotes/%d/tier-differences" % quote_id, data=CSRF).get_json()
check(len(calls) == 1 and calls[0]["text"]["format"]["name"] == "powerhouse_tier_diffs", "Caden is asked once")
sent = json.loads(calls[0]["input"])["options"]
check(len(sent) == 1 and sent[0]["below"] == "Silver" and E in sent[0]["new"] and A not in sent[0]["new"], "he is given the option, the one below it and what's new")
check("$" not in calls[0]["instructions"] or "never a price" in calls[0]["instructions"], "and told never to name a price")
check(r["how"] == "ai" and r["sentences"][str(ids["Gold"])]["text"] == "Everything in Silver, plus a weatherproof outdoor outlet and an outdoor light.",
      "his sentence is kept (with a period)")
with app.app_context():
    check(opt("Gold").tier_diff.get("by") == "ai" and opt("Silver").tier_diff_text.startswith("Everything in Economy"), "Silver's sentence was left alone")

# ---- a sentence the office types stays until the line items change ----
MINE = "Our most complete option for an older home."
owner.post("/quotes/%d/manual-edit" % quote_id, data=form(diffs={"Gold": MINE}))
with app.app_context():
    check(opt("Gold").tier_diff_text == MINE and opt("Gold").tier_diff.get("by") == "office", "a typed sentence is the office's")
    check(not m.tier_diffs_due(db.session.get(m.Quote, quote_id)), "and Caden doesn't rewrite it")
calls.clear()
check(owner.post("/quotes/%d/tier-differences" % quote_id, data=CSRF).get_json()["sentences"] == {} and not calls, "no AI call when nothing is due")
owner.post("/quotes/%d/manual-edit" % quote_id, data=form({"Gold": [A, B, C, D]}))
with app.app_context():
    check([o.tier for o in m.tier_diffs_due(db.session.get(m.Quote, quote_id))] == ["Gold"], "change Gold's line items and it is due again")
# a sentence with a price in it is never used
with app.app_context():
    g = opt("Gold"); g.tier = "Platinum"; db.session.commit()
r = owner.post("/quotes/%d/tier-differences" % quote_id, data=CSRF).get_json()
check(r["how"] == "ai" and "$" not in r["sentences"][str(ids["Gold"])]["text"] and r["sentences"][str(ids["Gold"])]["text"].startswith("Everything in Silver"),
      "a sentence naming a price is dropped for the rule-based one")
with app.app_context():
    g = opt("Gold"); g.tier = "Gold"; db.session.commit()
os.environ.pop("OPENAI_API_KEY", None)

# renaming the option below makes the one above due (its sentence names it)
owner.post("/quotes/%d/manual-edit" % quote_id, data=dict(form(), **{"option_tier_%d" % ids["Economy"]: "Basic"}))
with app.app_context():
    check("Silver" in [o.tier for o in m.tier_diffs_due(db.session.get(m.Quote, quote_id))], "renaming Economy makes Silver's sentence due")
owner.post("/quotes/%d/tier-differences" % quote_id, data=CSRF)
with app.app_context():
    check(opt("Silver").tier_diff_text.startswith("Everything in Basic"), "and it is written with the new name")

# the lowest option: a typed sentence shows
owner.post("/quotes/%d/manual-edit" % quote_id, data=form(diffs={"Basic": "The safe, simple fix."}))
check("The safe, simple fix." in owner.get("/quotes/%d" % quote_id).get_data(as_text=True), "a sentence typed on the lowest option shows too")

# ---- the site visit, step by step ----
page = owner.get("/sales/onsite-checklist/%d" % job_id).get_data(as_text=True)
check(all(s in page for s in ["What does the client want done?", "Why do they want it done?", "The checklist: anything else while we're here",
                              "What could be a challenge?"]), "the site visit has the four steps")
check(page.index("What does the client want done?") < page.index("Why do they want it done?") < page.index("Inspection hotlist") < page.index("What could be a challenge?"),
      "in the user's order: want, why, the checklist, challenges")
check(all('name="%s"' % f in page for f in ["client_wants", "client_why", "challenges", "observations", "client_priorities", "finding", "photos"]),
      "every box is in the one form")
check('name="step" value="want"' in page, "it starts on step 1")
check('name="step" value="more"' in owner.get("/sales/onsite-checklist/%d?step=more" % job_id).get_data(as_text=True), "?step= opens a step")
check('name="step" value="want"' in owner.get("/sales/onsite-checklist/%d?step=nope" % job_id).get_data(as_text=True), "an unknown step opens step 1")

visit = dict(CSRF, client_wants="A 50 amp outlet in the garage for a car charger", client_why="New electric car next month",
             challenges="Panel is full; garage is 80 ft from the panel through a finished basement", observations="200 A panel, 1998",
             client_priorities="Done before the car comes", home_age="newer", step="why",
             finding=["Basement / Storage / Utility::11"])
r = owner.post("/sales/onsite-checklist/%d/save" % job_id, data=visit)
check(r.status_code == 302 and r.headers["Location"].endswith("step=why"), "saving comes back to the step you were on")
with app.app_context():
    v = m.OnsiteInspection.query.filter_by(job_id=job_id).first()
    check(v.client_wants.startswith("A 50 amp") and v.client_why == "New electric car next month" and v.challenges.startswith("Panel is full"),
          "what they want, why and the challenges are saved")
    check(v.checked_count == 1 and v.observations == "200 A panel, 1998", "with the checklist and what was observed")
    facts = m.observation_facts(db.session.get(m.Quote, quote_id))
    check(facts["client_wants"].startswith("A 50 amp") and facts["challenges"].startswith("Panel is full"), "Caden's Observations are written from them")
    words = dict(m._visit_words(db.session.get(m.Job, job_id)))
    check(words["Why"] == "New electric car next month", "and the site tip reads them")
    title, request_text, *_ = m.quote_memory_parts(db.session.get(m.Quote, quote_id))
    check("Panel is full" in request_text and "50 amp outlet" in request_text, "a stored quote's memory keeps them as the site visit")
page = owner.get("/sales/onsite-checklist/%d" % job_id).get_data(as_text=True)
check("New electric car next month" in page and "Panel is full; garage is 80 ft" in page, "the page shows what was saved")
# an older form (without the new boxes) leaves them alone
owner.post("/sales/onsite-checklist/%d/save" % job_id, data=dict(CSRF, observations="200 A panel, 1998", home_age="newer"))
with app.app_context():
    v = m.OnsiteInspection.query.filter_by(job_id=job_id).first()
    check(v.client_why == "New electric car next month", "a post without the new boxes keeps them")

# ---- in a browser ----
try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None
if sync_playwright is None:
    skip("browser check: Playwright is not installed")
else:
    import threading
    from werkzeug.serving import make_server
    server = make_server("127.0.0.1", 0, app, threaded=True); port = server.server_port
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d" % port
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.environ.get("PW_CHROMIUM") or None)
            page = browser.new_page(viewport={"width": 1366, "height": 800})
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(base + "/login")
            page.fill('input[name="username"]', "owner"); page.fill('input[name="password"]', "a-long-password-1")
            page.click('button[type="submit"]'); page.wait_for_load_state()
            page.goto(base + "/sales/onsite-checklist/%d" % job_id)
            visible = lambda: [s.get_attribute("data-step") for s in page.locator("[data-step]").all() if s.is_visible()]
            check(visible() == ["want"], "one step on screen at a time, starting with what they want")
            check(not page.locator("[data-step-back]").is_visible(), "no Back on step 1")
            page.click("[data-step-next]")
            check(visible() == ["why"] and page.locator('[data-step-field]').input_value() == "why", "Next goes to why they want it")
            page.click("[data-step-next]"); page.click("[data-step-next]")
            check(visible() == ["challenge"] and not page.locator("[data-step-next]").is_visible(), "the last step is the challenges, with no Next")
            page.click('[data-step-go="more"]')
            check(visible() == ["more"] and "is-here" in page.locator('[data-step-go="more"]').get_attribute("class"), "a step's tab opens it")
            page.evaluate("document.querySelector('textarea[name=challenges]').value = 'Long run through a finished ceiling'")
            page.click("text=Save the site visit"); page.wait_for_load_state()
            check(visible() == ["more"], "saving comes back on the same step")
            with app.app_context():
                check(m.OnsiteInspection.query.filter_by(job_id=job_id).first().challenges == "Long run through a finished ceiling",
                      "a box on a hidden step is still saved")
            page.set_viewport_size({"width": 390, "height": 800})
            page.reload()
            check(page.evaluate("document.documentElement.scrollWidth") <= 390, "the steps fit a phone")

            # the presentation fills the sentences in after a save
            page.set_viewport_size({"width": 1366, "height": 800})
            with app.app_context():
                g = opt("Gold"); g.tier_diff_json = None; db.session.commit()
            page.goto(base + "/quotes/%d?diffs=1" % quote_id)
            page.wait_for_function("() => { const p = document.querySelector('[data-tier-diff=\"%d\"]'); return p && !p.hidden && p.textContent.length > 10; }" % ids["Gold"], timeout=8000)
            check(page.locator('[data-tier-diff="%d"]' % ids["Gold"]).inner_text().startswith("Everything in Silver"), "the presentation fills in the sentence once it's written")
            check(page.locator("li.is-new").count() >= 3, "and highlights the new line items")
            check(not errors, "no script errors" + (": " + "; ".join(errors) if errors else ""))
            browser.close()
    finally:
        server.shutdown()

done()
