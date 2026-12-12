"""1.90.0 (the user, Dec 12, 2026): "when creating a job or editing one, it should be selected if it is residential or commercial. this way too the
generator section isnt showing a list of options that is from the commercial maintence yearly thing. it would show the residential options. but
also when you click generate a quote for that job it selects residential or commercial based on that job type already selected"."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in  # noqa: E402

m = make_site()
app, db = m.app, m.db
owner = sign_in(m)
with app.app_context():
    kim = m.Client(first_name="Kim", last_name="Doe"); db.session.add(kim); db.session.commit()
    kim_id = kim.id

page = owner.get("/jobs/new").get_data(as_text=True)
check('name="kind" value="residential" required' in page and 'name="kind" value="commercial" required' in page, "the job form asks Residential or Commercial")
form = dict(CSRF, client_id=str(kim_id), title="Generator", description="Standby generator", address_line1="12 Elm St", city="Sunbury",
            state="PA", postal_code="17801", status="new_request", duration_days="1", kind_sent="1")
r = owner.post("/jobs/new", data=form)
check(r.status_code in (200, 400) and "Pick Residential or Commercial" in r.get_data(as_text=True), "a job isn't made without one")
r = owner.post("/jobs/new", data=dict(form, kind="residential"))
with app.app_context():
    job = m.Job.query.filter_by(title="Generator").one(); job_id = job.id
    check(job.kind == "residential", "the job keeps Residential")
r = owner.post("/jobs/%d/edit" % job_id, data=dict(form, kind="commercial"))
with app.app_context():
    check(db.session.get(m.Job, job_id).kind == "commercial", "and editing the job changes it")

# the yearly plans follow the job
page = owner.get("/jobs/%d" % job_id).get_data(as_text=True)
check("Bronze ·" in page and 'label="Residential"' not in page, "a commercial job offers the commercial plans")
owner.post("/jobs/%d/edit" % job_id, data=dict(form, kind="residential"))
page = owner.get("/jobs/%d" % job_id).get_data(as_text=True)
check("Bronze ·" not in page and "No residential plans are set up yet" in page, "a residential job never offers the commercial ones; with none set up it says where")
r = owner.post("/payments/residential-plans", data=dict(CSRF, **{"plan_level[]": ["Essential", "Premier", ""], "plan_amount[]": ["$349", "599.00", ""],
                                                                 "plan_visits[]": ["1", "2", "1"], "plan_what[]": ["One visit a year", "Two visits", ""]}))
with app.app_context():
    check([p["level"] for p in m.residential_plans()] == ["Essential", "Premier"] and m.residential_plans()[0]["amount"] == 349, "residential plans are saved on Payments")
page = owner.get("/payments").get_data(as_text=True)
check('id="residential-plans"' in page and 'value="Premier"' in page, "and shown there to change")
page = owner.get("/jobs/%d" % job_id).get_data(as_text=True)
check("Essential · $349.00 a year" in page and "Bronze ·" not in page, "a residential job offers the residential plans")
r = owner.post("/jobs/%d/plan" % job_id, data=dict(CSRF, level="Bronze", started_on="2026-12-12"))
with app.app_context():
    check(not db.session.get(m.Job, job_id).plans, "a commercial plan can't be started on a residential job")
r = owner.post("/jobs/%d/plan" % job_id, data=dict(CSRF, level="Premier", started_on="2026-12-12"))
with app.app_context():
    plan = db.session.get(m.Job, job_id).plans[0]
    check(plan.amount == 599 and plan.visits_per_year == 2, "a residential plan starts at its price and visits")
r = owner.post("/payments/residential-plans", data=dict(CSRF, **{"plan_level[]": ["Essential"], "plan_amount[]": ["0"], "plan_visits[]": ["1"], "plan_what[]": [""]}))
with app.app_context():
    check(len(m.residential_plans()) == 2, "a plan without a price is refused and nothing changes")

# Generate quote opens on the job's kind
page = owner.get("/quoting/generate/%d" % job_id).get_data(as_text=True)
with app.app_context():
    q = m.Quote.query.filter_by(job_id=job_id).one()
    check(q.kind == "residential" and q.option_count == 6, "a residential job's quote starts residential")
check('value="residential" required checked' in page and "The job is marked <strong>Residential</strong>" in page, "and the setup popup has it picked")
with app.app_context():
    job2 = m.Job(client_id=kim_id, title="Bid", kind="commercial", address_line1="1 Main St", city="Sunbury", state="PA", postal_code="17801", job_number=77)
    job3 = m.Job(client_id=kim_id, title="Unsaid", address_line1="1 Main St", city="Sunbury", state="PA", postal_code="17801", job_number=78)
    db.session.add_all([job2, job3]); db.session.commit()
    job2_id, job3_id = job2.id, job3.id
page = owner.get("/quoting/generate/%d" % job2_id).get_data(as_text=True)
with app.app_context():
    q = m.Quote.query.filter_by(job_id=job2_id).one()
    check(q.kind == "commercial" and q.option_count == 1 and 'value="commercial" required checked' in page, "a commercial job's quote starts commercial, 1 option")
owner.get("/quoting/generate/%d" % job3_id)
with app.app_context():
    q3 = m.Quote.query.filter_by(job_id=job3_id).one(); q3_id = q3.id
owner.post("/quotes/%d/setup" % q3_id, data=dict(CSRF, kind="commercial", option_count="1"))
with app.app_context():
    check(db.session.get(m.Job, job3_id).kind == "commercial", "a job not marked yet takes the kind confirmed on its quote")
    names = [f"Generator maintenance plan — {lvl}" for lvl in ("Bronze", "Silver", "Gold", "Platinum")]
    db.session.add_all([m.Service(name=n, category="Generator maintenance", markets="both") for n in names[:2]])
    db.session.add(m.Service(name="Generator maintenance plan — Gold", category="Generator maintenance", markets="residential"))
    db.session.delete(db.session.get(m.CompanySetting, "maintenance_plans_commercial_once")); db.session.commit()
    m.maintenance_plans_commercial_once()
    plans = m.Service.query.filter(m.Service.name.in_(names[:2])).all()
    check(plans and all(s.markets == "commercial" for s in plans), "the commercial maintenance plan Services are commercial-only (%d)" % len(plans))
    check(m.Service.query.filter_by(name="Generator maintenance plan — Gold").one().markets == "residential", "one somebody set to another market is left as it is")
done()
