"""1.101.0 (the user, Dec 15, 2026): "Generator flow of questions and then add additional work at the end ... first question is this a generator
job, if no then continue on same track, if yes then whole home or partial home, how far from the house will the generator be, does it need
propane tank, how far for the propane tank from the generator", "On a new quote I should be able to duplicate a quote from another job ...
a pop can say would you like to make this quote a template ... a page on the sidebar called quote templates", "for commercial quotes, there
needs to be check boxes to say if KPN number or COSTARS number in which it would include them in the proposal / quote. Those number are stored
in the settings page"."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in, skip  # noqa: E402

m = make_site()
app, db = m.app, m.db
owner = sign_in(m)

with app.app_context():
    me_id = m.User.query.filter_by(username="owner").first().id
    item = m.PriceItem(name="Gas regulator", lookup_key="gas-regulator", unit="ea", price=45)
    db.session.add(item); db.session.flush()
    svc = m.Service(name="20 kW standby generator install", category="Generators", example_quantity="1", estimated_labor_hours=10)
    svc.items.append(m.ServiceItem(name="Gas regulator", quantity=1, unit="ea", unit_price=45, position=0))
    db.session.add(svc)

    def make_job(first, last, title, number):
        person = m.Client(first_name=first, last_name=last); db.session.add(person); db.session.flush()
        job = m.Job(client=person, title=title, job_number=number, status="new_request", kind="residential", address_line1="1 Main St",
                    city="Sunbury", state="PA", postal_code="17801")
        db.session.add(job); db.session.flush()
        return job

    src_job = make_job("Dana", "Hollow", "Kohler 20 kW whole home", 4101)
    src = m.Quote(job=src_job, created_by_user_id=me_id, kind="residential", status="confirmed", revision=1, option_count=2,
                  title="Kohler 20 kW — Service Options", introduction="Thank you, Dana.", generator_only=True,
                  travel_origin_snapshot="", travel_destination_snapshot="")
    db.session.add(src); db.session.flush()
    for pos, tier in enumerate(["Silver", "Gold"]):
        o = m.QuoteOption(tier=tier, title=tier + " generator", bullets_json=json.dumps(["Kohler 20 kW standby generator"]), position=pos)
        src.options.append(o)
        line = m.QuoteOptionService(service=svc, service_name=svc.name, example_quantity="1", multiplier=1, unit_price=svc.example_total,
                                    material_unit_price=svc.material_total, labor_hours_per_unit=10 + pos, labor_rate_snapshot=100, position=0)
        o.lines.append(line); db.session.flush()
        line.parts.append(m.QuoteLinePart(price_item_id=item.id, name="Gas regulator", quantity=1 + pos, base_quantity=1, unit="ea", unit_price=45, position=0))
    new_job = make_job("Lee", "Park", "Standby generator", 4102)
    db.session.commit()
    src_id, src_job_id, new_job_id = src.id, src_job.id, new_job.id

    def picture(qid):
        q = db.session.get(m.Quote, qid)
        return [(o.tier, o.title, o.bullets_json, [(l.service_name, l.multiplier, l.labor_hours_per_unit, [(p.name, p.quantity) for p in l.parts])
                                                   for l in o.lines]) for o in sorted(q.options, key=lambda o: o.position)]
    before = picture(src_id)

# ======== the site visit's generator questions ========
page = owner.get("/sales/onsite-checklist/%d" % new_job_id).get_data(as_text=True)
check(page.index("Is this a generator job?") < page.index("What does the client want done?"), "the first question is: is this a generator job")
check(all(s in page for s in ["Whole home or essential circuits?", "How far from the house?", "Does it need a propane tank?",
                              "How far will the propane tank be from the generator?"]), "with the generator questions")
r = owner.post("/sales/onsite-checklist/%d/save" % new_job_id, data=dict(CSRF, gen_sent="1", gen_job="yes", gen_coverage="partial",
                                                                         gen_distance_ft="6", gen_propane="need", gen_tank_distance_ft="12",
                                                                         gen_why="Sump pump in the basement", step="gen"))
check(r.status_code == 302 and r.headers["Location"].endswith("step=gen"), "the answers save, back on the generator step")
with app.app_context():
    v = m.OnsiteInspection.query.filter_by(job_id=new_job_id).first()
    check(v.is_generator and v.generator == {"job": "yes", "coverage": "partial", "distance_ft": 6, "propane": "need", "tank_distance_ft": 12,
                                             "why": "Sump pump in the basement"}, "kept on the site visit")
    said = m.generator_visit_text(v.generator)
    check(said == "Generator job: partial home (essential circuits), the generator 6 ft from the house, needs a new propane tank, 12 ft from the generator. Why: Sump pump in the basement. A new tank sits on solid concrete slabs and lintels (a 500 gallon tank's pad is 10 ft by 36 in.), at least 10 ft from buildings, property lines and sources of ignition; the gas line is buried 12 in. (18 in. in conduit under a driveway).",
          "said in one plain sentence")
    check(dict(m._visit_words(db.session.get(m.Job, new_job_id)))["Generator"] == said, "the site tip reads it")
page = owner.get("/sales/onsite-checklist/%d" % new_job_id).get_data(as_text=True)
check('value="partial" checked' in page and 'value="12"' in page and "Sump pump in the basement" in page, "the page shows what was saved")
# natural gas: no tank distance; a post without gen_sent keeps the answers
owner.post("/sales/onsite-checklist/%d/save" % new_job_id, data=dict(CSRF, gen_sent="1", gen_job="yes", gen_coverage="whole", gen_distance_ft="5",
                                                                     gen_propane="gas", gen_tank_distance_ft="40"))
owner.post("/sales/onsite-checklist/%d/save" % new_job_id, data=dict(CSRF, observations="Gas meter on the left side"))
with app.app_context():
    v = m.OnsiteInspection.query.filter_by(job_id=new_job_id).first()
    check(v.generator["propane"] == "gas" and v.generator["tank_distance_ft"] is None and v.generator["coverage"] == "whole",
          "natural gas has no tank distance; an older form leaves the answers alone")
    check(m.generator_visit_text({"job": "no"}) == "", "not a generator job says nothing")

# a new quote on the job starts as Just a generator, and Caden is told the answers
page = owner.get("/quoting/generate/%d" % new_job_id).get_data(as_text=True)
with app.app_context():
    draft = m.Quote.query.filter_by(job_id=new_job_id, status="draft").one()
    draft_id = draft.id
    check(draft.generator_only, "a new quote on a generator job starts as Just a generator")
check('name="generator_only" value="1" checked' in page, "the setup popup has it ticked")
SEEN = []


class FakeOpenAI:
    def __init__(self, *a, **k):
        self.responses = self

    def create(self, **kw):
        SEEN.append(kw["instructions"])
        raise RuntimeError("stop here")


m.OpenAI = FakeOpenAI
with app.app_context():
    q = db.session.get(m.Quote, draft_id)
    try:
        m.build_ai_quote_response(q.job, q)
    except Exception:  # noqa: BLE001 — only the prompt is looked at
        pass
check(SEEN and "Generator job: whole home, the generator 5 ft from the house, natural gas, no propane tank." in SEEN[0], "Caden's build reads the generator answers")

# ======== start from another job's quote ========
check("Or start from another quote" in page and "data-copy-search" in page, "the setup popup offers Or start from another quote")
found = owner.get("/quotes/%d/copy-from/lookup?q=hollow" % draft_id).get_json()["quotes"]
check([q["id"] for q in found] == [src_id] and found[0]["options"] == 2 and found[0]["generator"], "the client's name finds another job's quote")
check([q["id"] for q in owner.get("/quotes/%d/copy-from/lookup?q=4101" % draft_id).get_json()["quotes"]] == [src_id], "so does its job number")
check(owner.get("/quotes/%d/copy-from/lookup?q=nothing-like-it" % draft_id).get_json()["quotes"] == [], "nothing matching is nothing")
r = owner.post("/quotes/%d/copy-from" % draft_id, data=dict(CSRF, source_id=src_id, make_template="1", template_name="  20 kW whole home   generator "))
check(r.status_code == 302, "Copy this quote, and Yes, make it a template")
with app.app_context():
    d = db.session.get(m.Quote, draft_id)
    check(picture(draft_id) == before, "every option, line item and material is copied into the new job's quote")
    check(picture(src_id) == before and db.session.get(m.Quote, src_id).job_id == src_job_id, "the other job's quote is unchanged")
    check(d.setup_confirmed_at is not None and d.generator_only and d.option_count == 2 and not m.quote_needs_setup(d), "its setup comes with it")
    check(all(l.labor_rate_snapshot == d.labor_rate for o in d.options for l in o.lines), "labor is at this quote's rate")
    check("Started from Job #4101" in d.messages[-1].content, "the conversation says where it came from")
    t = m.QuoteTemplate.query.one()
    check(t.name == "20 kW whole home generator" and t.source_quote_id == src_id and t.quote.is_template and t.active, "and the template is made, with its name (1.105.0: as its own copy)")
    template_id = t.id
r = owner.post("/quotes/%d/copy-from" % draft_id, data=dict(CSRF, source_id=src_id, make_template="0"))
with app.app_context():
    check(len(db.session.get(m.Quote, draft_id).options) == 2, "a draft with options is never copied over")

# a third job uses the template
with app.app_context():
    third = make_job("Sam", "Reed", "Generator for the cabin", 4103); db.session.commit(); third_id = third.id
page = owner.get("/quoting/generate/%d" % third_id).get_data(as_text=True)
check("20 kW whole home generator" in page, "the template is offered on another job")
with app.app_context():
    third_draft = m.Quote.query.filter_by(job_id=third_id, status="draft").one().id
owner.post("/quotes/%d/copy-from" % third_draft, data=dict(CSRF, template_id=template_id))
with app.app_context():
    check(picture(third_draft) == before and db.session.get(m.QuoteTemplate, template_id).used_count == 1, "Use this template copies it")

# ======== the Quote templates page ========
page = owner.get("/quotes/templates").get_data(as_text=True)
check("Quote templates" in owner.get("/").get_data(as_text=True) and "20 kW whole home generator" in page and "used 1 time" in page,
      "the sidebar's Quote templates lists it")
owner.post("/quotes/templates/%d/rename" % template_id, data=dict(CSRF, name="14 kW partial home generator quote"))
owner.post("/quotes/templates/%d/active" % template_id, data=dict(CSRF, active="0"))
with app.app_context():
    t = db.session.get(m.QuoteTemplate, template_id)
    check(t.name == "14 kW partial home generator quote" and not t.active, "renamed and taken off the list (kept)")
check("Bring it back" in owner.get("/quotes/templates").get_data(as_text=True), "it waits under Taken off")
owner.post("/quotes/templates/%d/active" % template_id, data=dict(CSRF, active="1"))
page = owner.get("/quotes/%d" % src_id).get_data(as_text=True)
check("❏ Template: 14 kW partial home generator quote" in page, "the quote's page says it is a template")
with app.app_context():
    fourth = make_job("Al", "Rush", "Service upgrade", 4104)
    other = m.Quote(job=fourth, created_by_user_id=me_id, kind="residential", status="confirmed", revision=1, option_count=1, title="Upgrade",
                    travel_origin_snapshot="", travel_destination_snapshot="")
    other.options.append(m.QuoteOption(tier="Gold", title="Gold", bullets_json="[]", position=0))
    db.session.add(other); db.session.commit(); other_id = other.id
owner.post("/quotes/%d/template" % other_id, data=dict(CSRF, template_name="200 A service upgrade"))
with app.app_context():
    check(m.QuoteTemplate.query.filter_by(source_quote_id=other_id).one().name == "200 A service upgrade", "Save as a template on a saved quote's page")

# ======== KPN and COSTARS ========
with app.app_context():
    cjob = make_job("Mia", "Stone", "School panel", 4105)
    cq = m.Quote(job=cjob, created_by_user_id=me_id, kind="commercial", status="confirmed", revision=1, option_count=1, title="School panel",
                 introduction="We are pleased to submit this proposal.", travel_origin_snapshot="", travel_destination_snapshot="")
    cq.options.append(m.QuoteOption(tier="Proposal", title="Panel", bullets_json="[]", position=0))
    db.session.add(cq); db.session.commit(); cq_id, cjob_id = cq.id, cjob.id
    draft_c = m.Quote(job=cjob, created_by_user_id=me_id, kind="commercial", status="draft", revision=2, option_count=1, title="School panel",
                      travel_origin_snapshot="", travel_destination_snapshot="", setup_confirmed_at=m.datetime.utcnow())
    db.session.add(draft_c); db.session.commit()
page = owner.get("/quoting/generate/%d" % cjob_id).get_data(as_text=True)
check('data-contract="kpn"' in page and "add it in Settings" in page, "the proposal panel has the KPN and COSTARS boxes, waiting for Settings")
r = owner.post("/settings/contract-numbers", data=dict(CSRF, kpn_number=" KPN-2024-118 ", costars_number="COSTARS 008-412"))
check(r.status_code == 302 and "KPN-2024-118" in owner.get("/settings").get_data(as_text=True), "the numbers are saved in Settings")
owner.post("/quotes/%d/contracts" % cq_id, data=dict(CSRF, show_kpn="1"))
page = owner.get("/quotes/%d" % cq_id).get_data(as_text=True)
check("KPN number: KPN-2024-118" in page and "COSTARS number" not in page, "a ticked number is on the quote, the other isn't")
with app.app_context():
    check(m.proposal_facts(db.session.get(m.Quote, cq_id))["purchasing_contracts"] == ["KPN number: KPN-2024-118"], "and in what Caden writes the proposal from")
owner.post("/quotes/%d/contracts" % cq_id, data=dict(CSRF, show_kpn="1", show_costars="1"))
check("COSTARS number: COSTARS 008-412" in owner.get("/quotes/%d" % cq_id).get_data(as_text=True), "both can be ticked")
owner.post("/quotes/%d/contracts" % cq_id, data=CSRF)
check("KPN number:" not in owner.get("/quotes/%d" % cq_id).get_data(as_text=True), "unticked, neither is shown")

# ======== in a browser ========
try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None
if sync_playwright is None:
    skip("browser check: Playwright is not installed")
else:
    import threading
    from werkzeug.serving import make_server
    with app.app_context():
        fifth = make_job("Kim", "Vale", "Whole home generator", 4106); db.session.commit(); fifth_id = fifth.id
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
            page.goto(base + "/sales/onsite-checklist/%d" % fifth_id)
            visible = lambda: [s.get_attribute("data-step") for s in page.locator("[data-step]").all() if s.is_visible()]
            tabs = lambda: [a.get_attribute("data-step-go") for a in page.locator("[data-step-go]").all() if a.is_visible()]
            check(visible() == ["generator"] and tabs() == ["generator", "want", "why", "more", "challenge"], "it opens on the generator question")
            page.check('[data-gen-job-pick][value="yes"]')
            check(tabs() == ["generator", "gen", "gen_home", "gen_place", "gen_fuel", "more", "challenge"], "Yes: the generator questions, then the checklist and challenges")
            page.click("[data-step-next]")
            check(visible() == ["gen"] and page.locator('[data-step="gen"] [data-step-num]').text_content() == "Step 2 of 7", "Next goes to the generator questions")
            page.click("[data-step-next]")
            check(visible() == ["gen_home"], "then the home")
            page.check('input[name="gen_coverage"][value="whole"]')
            check(not page.locator("[data-gen-circuits]").is_visible(), "whole home: no essential circuits list")
            page.check('input[name="gen_coverage"][value="partial"]')
            check(page.locator("[data-gen-circuits]").is_visible(), "essential circuits: their list is asked")
            page.check('input[name="gen_coverage"][value="whole"]')
            page.click("[data-step-next]")
            check(visible() == ["gen_place"], "then where it goes"); page.fill('input[name="gen_distance_ft"]', "8")
            page.click("[data-step-next]")
            check(visible() == ["gen_fuel"], "then propane")
            page.check('input[name="gen_propane"][value="gas"]')
            check(not page.locator("[data-gen-tank]").is_visible() and not page.locator("[data-gen-new-tank]").is_visible(), "natural gas hides the tank's distance and rules")
            page.check('input[name="gen_propane"][value="need"]')
            check(page.locator("[data-gen-new-tank]").is_visible(), "a new tank shows its size and placement rules")
            page.fill('input[name="gen_tank_distance_ft"]', "15")
            page.click("[data-step-next]")
            check(visible() == ["more"], "then anything else they want done (the checklist)")
            page.click("text=Save the site visit"); page.wait_for_load_state()
            check(tabs() == ["generator", "gen", "gen_home", "gen_place", "gen_fuel", "more", "challenge"], "saved, it opens on the generator path again")
            with app.app_context():
                v = m.OnsiteInspection.query.filter_by(job_id=fifth_id).first()
                check(v.generator.get("tank_distance_ft") == 15 and v.generator.get("coverage") == "whole", "the browser's answers are saved")
            page.click('[data-step-go="generator"]'); page.check('[data-gen-job-pick][value="no"]')
            check(tabs() == ["generator", "want", "why", "more", "challenge"], "No goes back to the usual track")

            # copy another job's quote from the setup popup, and make it a template
            with app.app_context():
                m.OnsiteInspection.query.filter_by(job_id=fifth_id).delete(); db.session.commit()
            page.goto(base + "/quoting/generate/%d" % fifth_id)
            page.fill("[data-copy-search]", "Hollow")
            page.locator("[data-copy-pick]").first.wait_for(timeout=8000)
            check(page.locator("[data-copy-results] li").count() == 1, "typing finds the other job's quote")
            page.click("[data-copy-pick]")
            check(page.locator("[data-copy-ask]").is_visible() and page.locator("[data-copy-name]").input_value() == "Kohler 20 kW — Service Options",
                  "a popup asks whether to make it a template, named after it")
            page.fill("[data-copy-name]", "Whole home generator, two options")
            page.click("[data-copy-yes]"); page.wait_for_load_state()
            check(page.locator(".draft-option").count() == 2 and page.locator("[data-quote-setup]").count() == 0, "the options are on the new quote, no popup")
            with app.app_context():
                check(m.QuoteTemplate.query.filter_by(name="Whole home generator, two options").count() == 1, "and the template is made")
            page.set_viewport_size({"width": 390, "height": 800})
            page.goto(base + "/quotes/templates")
            check(page.evaluate("document.documentElement.scrollWidth") <= 390, "Quote templates fits a phone")
            check(not errors, "no script errors: %s" % errors)
            browser.close()
    finally:
        server.shutdown()
done()
