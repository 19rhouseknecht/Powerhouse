"""1.105.0 (the user, Dec 21, 2026): "once a job is saved as a template, in the quote templates page i want to be able to edit the quote
without going into that job. it is now a quote template associated with no job"."""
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

    def make_job(first, last, title, number):
        person = m.Client(first_name=first, last_name=last); db.session.add(person); db.session.flush()
        job = m.Job(client=person, title=title, job_number=number, status="quote_scheduled", kind="residential", address_line1="1 Main St",
                    city="Sunbury", state="PA", postal_code="17801")
        db.session.add(job); db.session.flush()
        return job

    src_job = make_job("Dana", "Hollow", "Kohler 20 kW whole home", 5101)
    src = m.Quote(job=src_job, created_by_user_id=me_id, kind="residential", status="confirmed", revision=1, option_count=2,
                  title="Kohler 20 kW — Service Options", introduction="Thank you, Dana.", travel_origin_snapshot="", travel_destination_snapshot="")
    db.session.add(src); db.session.flush()
    for pos, tier in enumerate(["Silver", "Gold"]):
        o = m.QuoteOption(tier=tier, title=tier + " generator", bullets_json=json.dumps(["Kohler 20 kW standby generator"]), position=pos)
        src.options.append(o)
        o.lines.append(m.QuoteOptionService(service_name="Gas regulator", price_item_id=item.id, example_quantity="1", multiplier=1 + pos,
                                            unit_price=45, material_unit_price=45, labor_hours_per_unit=1, labor_rate_snapshot=100, position=0))
    # a template made before 1.105.0: it points at the job's quote itself
    old = m.QuoteTemplate(name="Old style template", quote_id=src.id, created_by_user_id=me_id)
    db.session.add(old)
    db.session.commit()
    src_id, src_job_id, old_id = src.id, src_job.id, old.id

    def picture(qid):
        q = db.session.get(m.Quote, qid)
        return [(o.tier, o.title, o.bullets_json, [(l.service_name, l.multiplier) for l in o.lines]) for o in sorted(q.options, key=lambda o: o.position)]
    before = picture(src_id)

    # ======== at start, an old template gets its own copy ========
    m.templates_own_quotes_once()
    t = db.session.get(m.QuoteTemplate, old_id)
    check(t.source_quote_id == src_id and t.quote_id != src_id and t.quote.is_template, "an older template gets its own copy at start")
    check(picture(t.quote_id) == before and picture(src_id) == before, "the copy has the job's options and lines; the job's quote is unchanged")
    check(t.quote.created_by_user_id is None and t.quote.status == "draft" and t.quote.setup_confirmed_at is not None, "a draft nobody owns")
    copy_id = t.quote_id
    m.templates_own_quotes_once()
    check(m.Quote.query.filter_by(is_template=True).count() == 1, "only once")
    check(m.quote_template_of(db.session.get(m.Quote, src_id)).id == old_id, "the job's quote still knows it is a template")

# ======== a new template is its own copy ========
with app.app_context():
    job2 = make_job("Lee", "Park", "Service upgrade", 5102)
    q2 = m.Quote(job=job2, created_by_user_id=me_id, kind="residential", status="confirmed", revision=1, option_count=1, title="Upgrade",
                 travel_origin_snapshot="", travel_destination_snapshot="")
    q2.options.append(m.QuoteOption(tier="Gold", title="Gold", bullets_json="[]", position=0))
    db.session.add(q2); db.session.commit(); q2_id, job2_id = q2.id, job2.id
owner.post("/quotes/%d/template" % q2_id, data=dict(CSRF, template_name="200 A service upgrade"))
with app.app_context():
    t2 = m.QuoteTemplate.query.filter_by(source_quote_id=q2_id).one()
    check(t2.quote.is_template and t2.quote_id != q2_id and len(t2.quote.options) == 1, "Save as a template makes the template its own copy")
    t2_id, t2_quote = t2.id, t2.quote_id
owner.post("/quotes/%d/template" % q2_id, data=dict(CSRF, template_name="200 A upgrade"))
with app.app_context():
    check(m.QuoteTemplate.query.filter_by(source_quote_id=q2_id).one().quote_id == t2_quote and
          db.session.get(m.QuoteTemplate, t2_id).name == "200 A upgrade", "saving it again only renames it (its edits are kept)")

# ======== it is on no job's page ========
page = owner.get("/jobs/%d" % src_job_id).get_data(as_text=True)
check(page.count('href="/quotes/%d"' % copy_id) == 0 and "/quotes/%d\"" % src_id in page, "the job lists its own quote, never the template's")
page = owner.get("/quoting/generate/%d" % src_job_id).get_data(as_text=True)
with app.app_context():
    mine = m.Quote.query.filter_by(job_id=src_job_id, status="draft", created_by_user_id=me_id).one()
    check(mine.id != copy_id and not mine.is_template, "Generate quote on the job never opens the template's copy")
    found = owner.get("/quotes/%d/copy-from/lookup?q=Hollow" % mine.id).get_json()["quotes"]
    check([q["id"] for q in found] == [], "another job's lookup never lists a template's copy")
    job3 = make_job("Sam", "Reed", "Cabin generator", 5103); db.session.commit(); job3_id = job3.id
owner.get("/quoting/generate/%d" % job3_id)
with app.app_context():
    draft3 = m.Quote.query.filter_by(job_id=job3_id, status="draft").one().id
    found = owner.get("/quotes/%d/copy-from/lookup?q=Hollow" % draft3).get_json()["quotes"]
    check([q["id"] for q in found] == [src_id], "the job's quote is still found, the template's copy is not")

# ======== the Quote templates page edits it ========
page = owner.get("/quotes/templates").get_data(as_text=True)
check('href="/quotes/templates/%d/edit"' % old_id in page and "Edit the template" in page, "Quote templates has Edit the template")
check("tied to no job" in page and "made from Job #5101" in page, "and says it is tied to no job, and where it was made from")
r = owner.get("/quotes/templates/%d/edit" % old_id)
page = r.get_data(as_text=True)
check(r.status_code == 200 and "data-template-editor" in page and "Old style template" in page, "the template opens on its own page")
check("Dana Hollow" not in page and "Back to job" not in page and 'id="caden"' not in page, "with nothing of the job on it (no client, no Caden)")
check("Confirm &amp; save" not in page and "Start over" not in page and "data-quote-setup" not in page, "no confirm, start over or setup popup")
with app.app_context():
    t = db.session.get(m.QuoteTemplate, old_id)
    opt = sorted(t.quote.options, key=lambda o: o.position)[0]
    opt_id, line_id = opt.id, opt.lines[0].id
check('action="/quote-options/%d/edit"' % opt_id in page and "data-autosave" in page, "each option's editor is there, saving by itself")
r = owner.post("/quote-options/%d/edit" % opt_id, data=dict(CSRF, title="Silver generator, 22 kW", description="Template words",
                                                             bullets="Kohler 22 kW standby generator", **{"line_id[]": str(line_id),
                                                             "line_name[]": "Gas regulator", "line_quantity[]": "3", "line_material[]": "45",
                                                             "line_labor_hours[]": "1"}))
check(r.status_code == 302 and r.location.split("#")[0].endswith("/quotes/templates/%d/edit" % old_id), "a save comes back to the template, not the job")
with app.app_context():
    o = db.session.get(m.QuoteOption, opt_id)
    check(o.title == "Silver generator, 22 kW" and o.description == "Template words" and o.lines[0].multiplier == 3, "the template's option and its line changed")
    check(picture(src_id) == before, "the job's quote never changes")
r = owner.post("/quote-options/%d/edit" % opt_id, data=dict(CSRF, title="Silver generator, 22 kW", description="Again", bullets="x"),
               headers={"X-Autosave": "1"})
check(r.status_code == 200 and r.is_json, "the autosave answers in place")
r = owner.post("/quotes/options/%d/add-service" % opt_id, data=dict(CSRF, service_id="0", quantity="1"))
check(r.status_code == 302 and "/quotes/templates/%d/edit" % old_id in r.location, "every editor's answer comes back to the template")

# a job's own quote still goes back to its job
r = owner.post("/quotes/%d/kind" % draft3, data=dict(CSRF, kind="residential"))
check(r.status_code == 302 and "/quoting/generate/%d" % job3_id in r.location, "a job's own quote still comes back to its job")

# using the edited template copies the edits
owner.post("/quotes/%d/copy-from" % draft3, data=dict(CSRF, template_id=old_id))
with app.app_context():
    d = db.session.get(m.Quote, draft3)
    check(any(o.title == "Silver generator, 22 kW" for o in d.options), "a job started from the template gets it as edited")

# ======== deleting the job it came from keeps the template ========
r = owner.post("/jobs/%d/delete" % src_job_id, data=CSRF)
with app.app_context():
    t = db.session.get(m.QuoteTemplate, old_id)
    check(db.session.get(m.Job, src_job_id) is None and t.quote is not None and t.quote.job is not None and len(t.quote.options) == 2,
          "deleting the job it was made from never deletes the template")
check(owner.get("/quotes/templates/%d/edit" % old_id).status_code == 200, "and it still opens")
check("tied to no job" in owner.get("/quotes/templates").get_data(as_text=True), "the list still shows it")

# ======== in a browser: edit a template and stay on it ========
try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None
chrome = os.environ.get("PW_CHROMIUM")
if sync_playwright is None or not chrome or not os.path.exists(chrome):
    skip("the browser half (no Playwright or PW_CHROMIUM)")
else:
    import threading
    from werkzeug.serving import make_server
    server = make_server("127.0.0.1", 0, app, threaded=True)
    port = server.server_port
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=chrome)
            page = browser.new_page()
            base = "http://127.0.0.1:%d" % port
            page.goto(base + "/login")
            page.fill("input[name=username]", "owner"); page.fill("input[name=password]", "a-long-password-1")
            page.click("button[type=submit]"); page.wait_for_load_state()
            page.goto(base + "/quotes/templates")
            page.click("[data-template-row='%d'] [data-template-edit]" % t2_id)
            page.wait_for_selector("[data-template-editor]")
            box = page.locator("form[data-autosave] input[name=title]").first
            box.fill("Gold, 200 A with surge")
            box.press("Tab")
            page.wait_for_function("() => (document.querySelector('[data-autosave-said]') || {}).textContent.indexOf('Saved') >= 0", timeout=15000)
            check("/quotes/templates/%d/edit" % t2_id in page.url, "in a browser: Edit the template opens it and it stays there")
            with app.app_context():
                check(any(o.title == "Gold, 200 A with surge" for o in db.session.get(m.QuoteTemplate, t2_id).quote.options),
                      "in a browser: a change saves by itself onto the template")
                check(all(o.title == "Gold" for o in db.session.get(m.Quote, q2_id).options), "in a browser: the job's quote is untouched")
            if os.environ.get("SHOT"):
                page.set_viewport_size({"width": 1300, "height": 900})
                page.screenshot(path=os.environ["SHOT"], full_page=False)
            browser.close()
    finally:
        server.shutdown()

done()
