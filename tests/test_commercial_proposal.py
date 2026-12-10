"""1.66.0 — A commercial quote's proposal, written with Caden from the job, and its Exclusions (the user, Dec 10, 2026: "In generate
commercial quote there needs to be an ability for writing a proposal with the ai based on the job, a section for exclusions")."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in  # noqa: E402

os.environ.pop("OPENAI_API_KEY", None)
m = make_site()
app, db = m.app, m.db
owner = sign_in(m)

with app.app_context():
    me = m.User.query.filter_by(username="owner").first()
    person = m.Client(first_name="Dana", last_name="Ray", company_name="Onsemi"); db.session.add(person); db.session.flush()
    job = m.Job(client=person, title="Warehouse lighting retrofit", description="Replace 40 metal halide high bays with LED", job_number=971,
                address_line1="1 Plant Rd", city="Mountain Top", state="PA", postal_code="18707")
    db.session.add(job); db.session.flush()
    quote = m.Quote(job=job, created_by_user_id=me.id, kind="commercial", status="draft", option_count=1, travel_origin_snapshot="", travel_destination_snapshot="",
                    bid_review_json=json.dumps({"summary": "Lighting retrofit", "watch_out": [{"kind": "exclude", "title": "Lift rental by owner", "detail": "Owner supplies lifts"}], "lines": []}))
    db.session.add(quote); db.session.flush()
    option = m.QuoteOption(tier="Recommended", title="LED high bay retrofit", description="Replace 40 high bays with LED", bullets_json='["40 LED high bays"]')
    quote.options.append(option)
    option.lines.append(m.QuoteOptionService(service_name="LED high bay", example_quantity="1", multiplier=40, unit_price=300, material_unit_price=200,
                                             labor_hours_per_unit=1, labor_rate_snapshot=100, manual_priced=True))
    db.session.commit()
    ids = {"job": job.id, "quote": quote.id}

page = owner.get("/quoting/generate/%d" % ids["job"]).get_data(as_text=True)
check('id="proposal"' in page and "data-proposal-write" in page and 'name="exclusions"' in page, "a commercial quote has a Proposal section with Write it with Caden and Exclusions")

d = owner.post("/quotes/%d/proposal/write" % ids["quote"], data=CSRF).get_json()
check(d["how"] == "rules" and "Onsemi" in d["proposal"] and "Warehouse lighting retrofit" in d["proposal"] and "$" not in d["proposal"],
      "without the AI the proposal is written from the job (for the company, the project), never a price")
check(d["exclusions"][0] == "Lift rental by owner" and len(d["exclusions"]) > 3, "and its exclusions start with what the bid documents said to exclude")
with app.app_context():
    check(not db.session.get(m.Quote, ids["quote"]).exclusions, "writing it saves nothing")

with app.app_context():
    asked = []

    def fake(client, **kw):
        asked.append(kw)
        class R:
            output_text = json.dumps({"proposal": "Power House is pleased to propose.\n\nWe will retrofit the warehouse lighting.",
                                      "exclusions": ["Lift rental.", " Patching and painting ", ""]})
        return R()
    saved = m.ask_quote_model, m.OpenAI
    m.ask_quote_model, m.OpenAI = fake, (lambda *a, **k: object())
    os.environ["OPENAI_API_KEY"] = "sk-test"
    try:
        got = m.write_proposal(db.session.get(m.Quote, ids["quote"]))
    finally:
        m.ask_quote_model, m.OpenAI = saved
        os.environ.pop("OPENAI_API_KEY", None)
    facts = json.loads(asked[0]["input"]) if asked else {}
    check(got["how"] == "ai" and got["exclusions"] == ["Lift rental", "Patching and painting"], "with the AI: its proposal, and tidy exclusions")
    check(facts.get("company") == "Onsemi" and "40 × LED high bay" in facts.get("lines", []) and "300" not in json.dumps(facts.get("lines")),
          "Caden is given the job, the company and the scope's lines, never their prices")

owner.post("/quotes/%d/proposal" % ids["quote"], data=dict(CSRF, proposal="Dear Onsemi,\n\nWe propose to retrofit 40 high bays.",
                                                           exclusions="Lift rental\n\n - Patching and painting\nWork after hours"))
with app.app_context():
    q = db.session.get(m.Quote, ids["quote"])
    check(q.introduction.startswith("Dear Onsemi") and q.exclusions == ["Lift rental", "Patching and painting", "Work after hours"] and q.proposal_saved_at,
          "Save proposal keeps the proposal and its exclusions (one per line, blanks dropped)")
    q.status = "confirmed"; db.session.commit()

pres = owner.get("/quotes/%d?view=with-pricing" % ids["quote"]).get_data(as_text=True)
check("<p>Dear Onsemi,</p>" in pres and "<p>We propose to retrofit 40 high bays.</p>" in pres, "the presentation shows the proposal, paragraph by paragraph")
check('id="exclusions"' in pres and "<li>Work after hours</li>" in pres, "and its Exclusions")

edit = owner.get("/quotes/%d/manual-edit" % ids["quote"]).get_data(as_text=True)
check('name="quote_exclusions"' in edit and "Patching and painting" in edit, "the manual editor has the Exclusions too")
with app.app_context():
    o = db.session.get(m.Quote, ids["quote"]).options[0]
    form = dict(CSRF, quote_title="Lighting", quote_introduction="Short proposal", quote_exclusions="Only this",
                **{"option_tier_%d" % o.id: o.tier, "option_title_%d" % o.id: o.title, "option_description_%d" % o.id: "",
                   "option_price_%d" % o.id: "%.2f" % o.total, "option_bullets_%d[]" % o.id: o.bullets})
owner.post("/quotes/%d/manual-edit" % ids["quote"], data=form)
with app.app_context():
    check(db.session.get(m.Quote, ids["quote"]).exclusions == ["Only this"], "and saves them")
done()
