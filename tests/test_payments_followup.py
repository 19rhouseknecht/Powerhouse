"""1.70.0 — Getting paid and asking for a review (the user's notes, Dec 10, 2026: "a way to easily see when jobs are awaiting second
payment", "payment options are a checkbox for the technician on site", "If someone doesnt pay - invoice is past due texts, call, mail a
letter. Easily done", "Find a way to ask for a google review"; and "dont ever do anything automatically like email customer ... always
require approval"). Nothing on the Payments page sends by itself: only the Send buttons email."""
import json
import os
import sys
from datetime import datetime, timedelta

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


def make_job(number, invoices, status="active", email="pat@example.test"):
    person = m.Client(first_name="Pat%d" % number, last_name="Lee", email=email, phone="570-555-0102", address_line1="1 Main St", city="Sunbury", state="PA", postal_code="17801")
    db.session.add(person); db.session.flush()
    job = m.Job(client=person, title="Job %d" % number, job_number=number, status=status); db.session.add(job); db.session.flush()
    ag = m.JobAgreement(job=job, token="tok%d" % number, terms_key="33_33_33", approval="verbal", approved_at=datetime.utcnow(), total=sum(a for a, _s, _d in invoices))
    db.session.add(ag); db.session.flush()
    for i, (amount, status_, days) in enumerate(invoices):
        db.session.add(m.JobInvoice(job=job, agreement=ag, number="%d-%d" % (number, i + 1), label="Part %d" % (i + 1), when="approval" if i == 0 else "completion",
                                    when_words="On completion" if i else "On approval", amount=amount, position=i, status=status_,
                                    due_at=datetime.utcnow() - timedelta(days=days) if status_ == "due" else None,
                                    paid_at=datetime.utcnow() if status_ == "paid" else None))
    db.session.commit()
    return job.id


with app.app_context():
    late_id = make_job(801, [(500, "due", 30)])
    fresh_id = make_job(802, [(400, "due", 2)])
    second_id = make_job(803, [(300, "paid", 0), (300, "pending", 0), (300, "pending", 0)])
    done_id = make_job(804, [(900, "paid", 0)], status="completed")
    inv = {i.number: i.id for i in m.JobInvoice.query.all()}

page = owner.get("/payments").get_data(as_text=True)
check(">$</span> Payments</a>" in page and "<h1>Payments</h1>" in page, "Payments is in the sidebar")
late_part = page[page.index('id="past-due"'):page.index('id="second"')]
check("Pat801" in late_part and "due 30 days" in late_part and "Pat802" not in late_part, "past due: only the invoice due longer than 14 days")
check("Pat802" in page[page.index('id="due"'):page.index('id="reviews"')], "a fresh one is under Due")
second_part = page[page.index('id="second"'):page.index('id="due"')]
check("Pat803" in second_part and "803-2" in second_part and "Pat801" not in second_part, "awaiting the next payment: paid once, more to come")
check("Pat804" in page[page.index('id="reviews"'):], "a finished job is offered for a review request")
check(len(sent) == 0, "opening the page sends nothing")
check("Email a reminder" in late_part and "Open in Messages" in late_part and "sms:5705550102?&amp;body=" in late_part and "Print the letter" in late_part and "tel:570-555-0102" in late_part,
      "each past-due invoice offers an email to read first, a text from your phone, a call and a letter")

# the reminder is emailed only when Send is pressed, with the words the person left
with app.app_context():
    m.put_billing_secret("google_tokens", json.dumps({"access_token": "ya29.test", "refresh_token": "r", "expires_at": 9999999999}), commit=False)
    for key, value in (("google_client_id", "x"), ("gmail_address", "office@powerhouse.test")):
        m.put_billing_setting(key, value, commit=False)
    m.put_billing_secret("google_client_secret", "y", commit=False); db.session.commit()
    ready = m.gmail_ready()
if ready:
    owner.post("/payments/%d/remind" % inv["801-1"], data=dict(CSRF, body="Hi Pat, please pay invoice 801-1. Thanks!"))
    check(len(sent) == 1 and "please pay invoice 801-1" in sent[0] and "pat@example.test" in sent[0], "Send emails the words as written, to the client")
    with app.app_context():
        check(m.PaymentFollowUp.query.filter_by(invoice_id=inv["801-1"], kind="email").count() == 1, "and it's in the history")
else:
    check(False, "Gmail set up for the test")
owner.post("/payments/%d/log" % inv["801-1"], data=dict(CSRF, kind="call", note="Said they'd mail it Friday"))
owner.post("/payments/%d/log" % inv["801-1"], data=dict(CSRF, kind="letter"))
with app.app_context():
    kinds = sorted(r.kind for r in m.PaymentFollowUp.query.filter_by(invoice_id=inv["801-1"]))
check(kinds == ["call", "email", "letter"], "calls and letters are noted")
check("Said they&#39;d mail it Friday" in owner.get("/payments").get_data(as_text=True), "the history shows on the invoice")
letter = owner.get("/payments/%d/letter" % inv["801-1"]).get_data(as_text=True)
check("Amount due: $500.00" in letter and "Pat801 Lee" in letter and "1 Main St" in letter and "/c/tok801" in letter, "the letter is ready to print, addressed to the client")
check(owner.post("/payments/%d/log" % inv["801-1"], data=dict(CSRF, kind="fax")).status_code == 400, "only text, call or letter are noted")

# past due after: the office's setting
owner.post("/payments/settings", data=dict(CSRF, past_due_days="1", review_url="https://g.page/r/powerhouse/review"))
page = owner.get("/payments").get_data(as_text=True)
check("Pat802" in page[page.index('id="past-due"'):page.index('id="second"')], "past due after 1 day: the 2-day one is past due now")
check("https://g.page/r/powerhouse/review" in page, "the Google review link is saved and used")
check(owner.post("/payments/settings", data=dict(CSRF, past_due_days="1", review_url="http://bad")).status_code == 302, "a link that isn't https is refused")

# the review request: emailed on Send, or noted
before = len(sent)
owner.post("/payments/review/%d" % done_id, data=dict(CSRF, how="email", body="Thanks Pat! Review us: https://g.page/r/powerhouse/review"))
check(len(sent) == before + 1 and "g.page/r/powerhouse/review" in sent[-1], "the review request is emailed when Send is pressed")
check("Pat804" not in owner.get("/payments").get_data(as_text=True).split('id="reviews"')[1], "and the job leaves the list")

# the technician's tick on the time clock
crew = sign_in(m, "crew", admin=False)
with app.app_context():
    field = m.Role(name="Tech", is_admin=False, view_time=True, view_jobs=False)
    db.session.add(field); db.session.flush()
    tech = m.User.query.filter_by(username="crew").first(); tech.role = field
    clock = m.ClockSession(user=tech); db.session.add(clock); db.session.flush()
    db.session.add(m.JobVisit(job_id=second_id, clock_session_id=clock.id, started_at=datetime.utcnow())); db.session.commit()
clockpage = crew.get("/time-tracking").get_data(as_text=True)
check('id="onsite-pay"' in clockpage and "803-2" in clockpage and "I collected this payment" in clockpage, "the technician on a job sees the next payment with a tick")
crew.post("/time-tracking/collected", data=dict(CSRF, invoice_id=inv["803-2"], method="check"))
with app.app_context():
    check(db.session.get(m.JobInvoice, inv["803-2"]).status == "pending", "without the tick nothing changes")
crew.post("/time-tracking/collected", data=dict(CSRF, invoice_id=inv["803-2"], method="check", collected="1"))
with app.app_context():
    i = db.session.get(m.JobInvoice, inv["803-2"])
    check(i.status == "paid" and i.paid_method == "check" and "crew" in i.paid_note, "ticked: paid by check, collected on site by the tech")
    check(m.PaymentFollowUp.query.filter_by(invoice_id=i.id, kind="onsite").count() == 1, "and the office sees it in the history")
check(len(sent) == before + 1, "nothing was emailed by itself the whole way through")
done()
