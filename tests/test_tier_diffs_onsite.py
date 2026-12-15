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
F = "Turnkey installation of a plug-in surge protector"
with app.app_context():
    me = m.User.query.filter_by(username="owner").first()
    person = m.Client(first_name="Pat", last_name="Lee"); db.session.add(person); db.session.flush()
    job = m.Job(client=person, title="Panel", description="Panel is old", job_number=985, address_line1="1 Main St", city="Sunbury", state="PA", postal_code="17801")
    db.session.add(job); db.session.flush()
    quote = m.Quote(job=job, created_by_user_id=me.id, status="confirmed", option_count=3, travel_origin_snapshot="", travel_destination_snapshot="")
    db.session.add(quote); db.session.flush()
    for pos, (tier, bl) in enumerate([("Economy", [A, F]), ("Silver", [A, B]), ("Gold", [A, B, C, D])]):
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


# ---- what differs from the tier above is worked out from the line items ----
with app.app_context():
    check(opt("Gold").above is None and opt("Silver").above.tier == "Gold" and opt("Economy").above.tier == "Silver", "each option knows the one above it")
    check(opt("Economy").bullet_marks == [(A, False), (F, True)], "Economy's plug-in surge protector is highlighted: Silver doesn't have it")
    check(opt("Economy").left_out == [B], "Economy leaves out Silver's whole-home surge protector")
    check(not any(d for _, d in opt("Silver").bullet_marks) and opt("Silver").left_out == [C, D], "Silver leaves out Gold's outlet and smoke detectors")
    check(not any(d for _, d in opt("Gold").bullet_marks), "the top option highlights nothing")
    check([o.tier for o in m.tier_diffs_due(db.session.get(m.Quote, quote_id))] == ["Economy", "Silver"], "Economy and Silver need a sentence, Gold doesn't")

page = owner.get("/quotes/%d/manual-edit" % quote_id).get_data(as_text=True)
check(page.count("saved-line-row is-new") == 1, "the manual editor highlights the line item the tier above doesn't have")
check("How it differs from Silver" in page and "How it differs from Gold" in page and "Sentence under the top option" not in page,
      "each option has its one-sentence box, named after the option above it; the top option has none")
check("data-tier-diffs=" not in page, "opening the editor asks Caden for nothing")
pres = owner.get("/quotes/%d" % quote_id).get_data(as_text=True)
check("data-tier-diffs=" not in pres, "neither does opening the presentation (old quotes are not rewritten by a page load)")

# ---- save: the presentation asks for the sentences once ----
r = owner.post("/quotes/%d/manual-edit" % quote_id, data=form())
check(r.status_code == 302 and "diffs=1" in r.headers["Location"], "saving goes back to the presentation, asking for the sentences")
pres = owner.get(r.headers["Location"]).get_data(as_text=True)
check('data-tier-diffs="/quotes/%d/tier-differences"' % quote_id in pres, "which the page asks Caden for after it opens")
check(pres.count('class="is-new"') == 1, "the presentation highlights it too")

r = owner.post("/quotes/%d/tier-differences" % quote_id, data=CSRF).get_json()
check(r["how"] == "rules", "without the AI the sentences are written by rules")
check(r["sentences"][str(ids["Economy"])]["text"] == ("Same as Silver, except it leaves out turnkey installation of a whole-home surge protector, "
                                                    "and has turnkey installation of a plug-in surge protector instead."),
      "Economy: compared with Silver, what it leaves out and what it has instead")
check(r["sentences"][str(ids["Silver"])]["text"].startswith("Same as Gold, except it leaves out turnkey installation of an outdoor outlet and complete inspection"),
      "Silver: compared with Gold, what it leaves out")
check(str(ids["Gold"]) not in r["sentences"], "the top option gets none")
with app.app_context():
    check(not m.tier_diffs_due(db.session.get(m.Quote, quote_id)), "nothing is due once written")
pres = owner.get("/quotes/%d?diffs=1" % quote_id).get_data(as_text=True)
check("data-tier-diffs=" not in pres and "Same as Gold, except" in pres, "the presentation shows them and asks again for nothing")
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
        out = [{"id": a["id"], "sentence": ("Same as %s, except it skips the outdoor outlet, the outdoor light and the smoke detector check" % a["above"])} for a in asked]
        if asked and asked[0]["above"] == "Platinum":
            out = [{"id": asked[0]["id"], "sentence": "Saves you $499 compared with Platinum."}]
        return type("R", (), {"output_text": json.dumps({"options": out}), "output": []})()


os.environ["OPENAI_API_KEY"] = "sk-test"
m.OpenAI = FakeOpenAI
E = "Turnkey installation of an outdoor light"
owner.post("/quotes/%d/manual-edit" % quote_id, data=form({"Gold": [A, B, C, D, E]}))
with app.app_context():
    check([o.tier for o in m.tier_diffs_due(db.session.get(m.Quote, quote_id))] == ["Silver"], "changing Gold's line items makes only Silver's sentence due")
r = owner.post("/quotes/%d/tier-differences" % quote_id, data=CSRF).get_json()
check(len(calls) == 1 and calls[0]["text"]["format"]["name"] == "powerhouse_tier_diffs", "Caden is asked once")
sent = json.loads(calls[0]["input"])["options"]
check(len(sent) == 1 and sent[0]["above"] == "Gold" and E in sent[0]["left_out"] and A not in sent[0]["left_out"],
      "he is given the option, the one above it and what it leaves out")
check("never a price" in calls[0]["instructions"] and "never run the option down" in calls[0]["instructions"] and "Same as <above>, except" in calls[0]["instructions"], "and told never to name a price or run the option down")
check(r["how"] == "ai" and r["sentences"][str(ids["Silver"])]["text"] == "Same as Gold, except it skips the outdoor outlet, the outdoor light and the smoke alarm check.",
      "his sentence is kept (with a period)")
with app.app_context():
    check(opt("Silver").tier_diff.get("by") == "ai" and opt("Economy").tier_diff_text.startswith("Same as Silver"), "Economy's sentence was left alone")

# ---- a sentence the office types stays until the line items change ----
MINE = "A solid choice if the outdoor work can wait."
owner.post("/quotes/%d/manual-edit" % quote_id, data=form(diffs={"Silver": MINE}))
with app.app_context():
    check(opt("Silver").tier_diff_text == MINE and opt("Silver").tier_diff.get("by") == "office", "a typed sentence is the office's")
    check(not m.tier_diffs_due(db.session.get(m.Quote, quote_id)), "and Caden doesn't rewrite it")
calls.clear()
check(owner.post("/quotes/%d/tier-differences" % quote_id, data=CSRF).get_json()["sentences"] == {} and not calls, "no AI call when nothing is due")
owner.post("/quotes/%d/manual-edit" % quote_id, data=form({"Gold": [A, B, C, D]}))
with app.app_context():
    check([o.tier for o in m.tier_diffs_due(db.session.get(m.Quote, quote_id))] == ["Silver"], "change Gold's line items and Silver's is due again")
# a sentence with a price in it is never used
with app.app_context():
    g = opt("Gold"); g.tier = "Platinum"; db.session.commit()
r = owner.post("/quotes/%d/tier-differences" % quote_id, data=CSRF).get_json()
check(r["how"] == "ai" and "$" not in r["sentences"][str(ids["Silver"])]["text"] and r["sentences"][str(ids["Silver"])]["text"].startswith("Same as Platinum, except it leaves out"),
      "a sentence naming a price is dropped for the rule-based one")
with app.app_context():
    g = opt("Gold"); g.tier = "Gold"; db.session.commit()
os.environ.pop("OPENAI_API_KEY", None)

# renaming the option above makes the one below due (its sentence names it)
owner.post("/quotes/%d/manual-edit" % quote_id, data=dict(form(), **{"option_tier_%d" % ids["Silver"]: "Better"}))
with app.app_context():
    check("Economy" in [o.tier for o in m.tier_diffs_due(db.session.get(m.Quote, quote_id))], "renaming Silver makes Economy's sentence due")
owner.post("/quotes/%d/tier-differences" % quote_id, data=CSRF)
with app.app_context():
    check(opt("Economy").tier_diff_text.startswith("Same as Better"), "and it is written with the new name")

# the top option: a typed sentence shows
owner.post("/quotes/%d/manual-edit" % quote_id, data=form(diffs={"Gold": "Everything we'd do in our own homes."}))
check("Everything we&#39;d do in our own homes." in owner.get("/quotes/%d" % quote_id).get_data(as_text=True), "a sentence typed on the top option shows too")

# ---- the site visit, step by step ----
page = owner.get("/sales/onsite-checklist/%d" % job_id).get_data(as_text=True)
check(all(s in page for s in ["What does the client want done?", "Why do they want it done?", "The checklist: anything else while we're here",
                              "What could be a challenge?"]), "the site visit has the four steps")
check(page.index("What does the client want done?") < page.index("Why do they want it done?") < page.index("Inspection hotlist") < page.index("What could be a challenge?"),
      "in the user's order: want, why, the checklist, challenges")
check(all('name="%s"' % f in page for f in ["client_wants", "client_why", "challenges", "observations", "client_priorities", "finding", "photos"]),
      "every box is in the one form")
check('name="step" value="generator"' in page, "it starts on step 1: is this a generator job (1.101.0)")
check('name="step" value="more"' in owner.get("/sales/onsite-checklist/%d?step=more" % job_id).get_data(as_text=True), "?step= opens a step")
check('name="step" value="generator"' in owner.get("/sales/onsite-checklist/%d?step=nope" % job_id).get_data(as_text=True), "an unknown step opens step 1")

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
            check(visible() == ["generator"], "one step on screen at a time, starting with is this a generator job")
            check(not page.locator("[data-step-back]").is_visible(), "no Back on step 1")
            page.click("[data-step-next]")
            check(visible() == ["want"], "not a generator job: what they want comes next")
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
                g = opt("Economy"); g.tier_diff_json = None; db.session.commit()
            page.goto(base + "/quotes/%d?diffs=1" % quote_id)
            page.wait_for_function("() => { const p = document.querySelector('[data-tier-diff=\"%d\"]'); return p && !p.hidden && p.textContent.length > 10; }" % ids["Economy"], timeout=8000)
            check(page.locator('[data-tier-diff="%d"]' % ids["Economy"]).inner_text().startswith("Same as Better"), "the presentation fills in the sentence once it's written")
            check(page.locator("li.is-new").count() == 1, "and highlights the line item the tier above doesn't have")
            check(not errors, "no script errors" + (": " + "; ".join(errors) if errors else ""))
            browser.close()
    finally:
        server.shutdown()

done()
