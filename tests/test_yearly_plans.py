"""1.71.0 — Yearly generator maintenance plans (the user's notes, Dec 10, 2026: "Within jobs that will be generator recurring yearly
payment plans can be setup"; and "dont ever do anything automatically like email customer ... always require approval"). A plan never
bills or emails by itself: the office makes each year's charge, presses Send, and marks it paid."""
import json
import os
import sys
from datetime import date, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in  # noqa: E402

m = make_site()
app, db = m.app, m.db
import billing  # noqa: E402

sent = []


class Answer:
    def __init__(self, status, data):
        self.status_code, self._data, self.text = status, data, json.dumps(data)

    def json(self):
        return self._data


def transport(method, url, **kwargs):
    if url == billing.GOOGLE_TOKEN:
        return Answer(200, {"access_token": "ya29.test", "expires_in": 3600})
    if url == billing.GMAIL_SEND:
        import base64
        sent.append(base64.urlsafe_b64decode(kwargs["json"]["raw"]).decode("utf-8", "replace"))
        return Answer(200, {"id": "m"})
    return Answer(404, {})


billing.TRANSPORT = transport
owner = sign_in(m)

check(m.add_months(date(2026, 1, 31), 1) == date(2026, 2, 28), "a month after Jan 31 is Feb 28")
check(m.add_months(date(2026, 12, 10), 12) == date(2027, 12, 10), "twelve months later is the same day next year")
check(m.add_months(date(2028, 2, 29), 12) == date(2029, 2, 28), "Feb 29 a year on is Feb 28")

with app.app_context():
    person = m.Client(first_name="Gen", last_name="Owner", email="gen@example.test", phone="570-555-0110", address_line1="2 Main St",
                      city="Sunbury", state="PA", postal_code="17801")
    db.session.add(person); db.session.flush()
    job = m.Job(client=person, title="Generator", job_number=901, status="completed"); db.session.add(job); db.session.commit()
    job_id = job.id

page = owner.get("/jobs/%d" % job_id).get_data(as_text=True)
check('id="plan"' in page and "Start a yearly plan" in page, "the job page offers a yearly plan")
check("Platinum · $3,397.09 a year" in page and "Bronze · $971.16 a year" in page, "the four plans with their prices")

start = m.pa_today() + timedelta(days=10)
r = owner.post("/jobs/%d/plan" % job_id, data=dict(CSRF, level="Silver", amount="", visits="", started_on=start.isoformat(), notes="Kohler 22kW"))
check(r.status_code == 302, "starting a plan comes back to the job")
with app.app_context():
    plan = m.MaintenancePlan.query.filter_by(job_id=job_id).one()
    check(plan.amount == 1610.09 and plan.visits_per_year == 2 and plan.active, "Silver: its price and 2 visits a year")
    check(plan.next_due == start and plan.charges == [], "nothing is charged until the office makes it")
    check(len(plan.visit_days(2)) == 2 and plan.visit_days(2)[1] == m.add_months(start, 6), "two visits, six months apart")
    plan_id = plan.id
check(sent == [], "starting a plan emails nobody")

board = owner.get("/payments").get_data(as_text=True)
check('id="plan-%d"' % plan_id in board and "Make this year's charge" in board, "a year starting within 30 days shows on Payments")

owner.post("/plans/%d/charge" % plan_id, data=dict(CSRF))
with app.app_context():
    plan = db.session.get(m.MaintenancePlan, plan_id)
    check(len(plan.charges) == 1 and plan.charges[0].status == "due" and plan.charges[0].sent_at is None, "the office made the charge, not sent")
    charge = plan.charges[0]
    check(charge.amount == 1610.09 and charge.period_start == start and charge.period_end == m.add_months(start, 12) - timedelta(days=1), "one year, the plan's price")
    check(charge.number == "901-P1", "numbered by the job")
    check(plan.next_due == m.add_months(start, 12), "the next year starts a year later")
    charge_id = charge.id
check(sent == [], "making the charge emails nobody")
owner.post("/plans/%d/charge" % plan_id, data=dict(CSRF))
with app.app_context():
    check(len(db.session.get(m.MaintenancePlan, plan_id).charges) == 1, "next year is not up yet: it can't be billed early")

board = owner.get("/payments").get_data(as_text=True)
check('id="plan-charge-%d"' % charge_id in board and "not sent yet" in board, "the unpaid charge is on Payments")
check('id="plan-%d"' % plan_id not in board, "the year already billed is not offered again")

# Send: without Gmail nothing leaves.
r = owner.post("/plan-charges/%d/send" % charge_id, data=dict(CSRF))
with app.app_context():
    check(db.session.get(m.PlanCharge, charge_id).sent_at is None and sent == [], "without Gmail nothing is emailed")
    m.put_billing_secret("google_tokens", json.dumps({"access_token": "ya29.test", "refresh_token": "r", "expires_at": 9999999999}), commit=False)
    for key, value in (("google_client_id", "x"), ("gmail_address", "office@powerhouse.test")):
        m.put_billing_setting(key, value, commit=False)
    m.put_billing_secret("google_client_secret", "y", commit=False); db.session.commit()
owner.post("/plan-charges/%d/send" % charge_id, data=dict(CSRF, body="Hi Gen, your Silver plan year is $1,610.09."))
with app.app_context():
    charge = db.session.get(m.PlanCharge, charge_id)
    check(charge.sent_at is not None and charge.sent_to == "gen@example.test", "Send emails it when pressed")
    check(m.PaymentFollowUp.query.filter_by(job_id=job_id, kind="email").count() == 1, "the email is in the job's history")
check(len(sent) == 1 and "Silver plan year" in sent[0], "the words the office saw are what was sent")

owner.post("/plan-charges/%d/paid" % charge_id, data=dict(CSRF, method="check"))
with app.app_context():
    charge = db.session.get(m.PlanCharge, charge_id)
    check(charge.status == "paid" and charge.paid_method == "check", "marked paid by check")
check(owner.post("/plan-charges/%d/paid" % charge_id, data=dict(CSRF, method="check")).status_code == 400, "a paid charge is not paid twice")
board = owner.get("/payments").get_data(as_text=True)
check('id="plan-charge-%d"' % charge_id not in board, "a paid charge leaves Payments")

page = owner.get("/jobs/%d" % job_id).get_data(as_text=True)
check("Silver generator maintenance plan" in page and "901-P1" in page and "Paid check" in page, "the job shows the plan and its charges")

# Change it, then stop it: never deleted.
owner.post("/jobs/%d/plan" % job_id, data=dict(CSRF, level="Gold", amount="", visits="4", started_on=start.isoformat()))
with app.app_context():
    plan = db.session.get(m.MaintenancePlan, plan_id)
    check(plan.level == "Gold" and plan.amount == 2409.89 and plan.visits_per_year == 4, "changing the plan keeps the same plan")
    check(m.MaintenancePlan.query.filter_by(job_id=job_id).count() == 1, "no second plan")
check(owner.post("/jobs/%d/plan" % job_id, data=dict(CSRF, level="Custom", amount="0")).status_code == 302, "a $0 plan is refused")
with app.app_context():
    check(db.session.get(m.MaintenancePlan, plan_id).level == "Gold", "the refused change changed nothing")
owner.post("/plans/%d/stop" % plan_id, data=dict(CSRF))
with app.app_context():
    plan = db.session.get(m.MaintenancePlan, plan_id)
    check(not plan.active and plan.stopped_at and len(plan.charges) == 1, "stopped, kept with its charges")
check(owner.post("/plans/%d/charge" % plan_id, data=dict(CSRF)).status_code == 404, "a stopped plan is never billed")

# Custom, billed at the start.
r = owner.post("/jobs/%d/plan" % job_id, data=dict(CSRF, level="Custom", name="Two generators", amount="1999.50", visits="2", bill_now="1"))
with app.app_context():
    plan = m.MaintenancePlan.query.filter_by(job_id=job_id, active=True).one()
    check(plan.name == "Two generators" and len(plan.charges) == 1 and plan.charges[0].amount == 1999.5, "a custom plan, first year made at once")
    check(plan.charges[0].sent_at is None, "still not emailed")
check(len(sent) == 1, "nothing else was emailed")

done()
