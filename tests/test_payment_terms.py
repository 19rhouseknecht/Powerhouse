"""1.57.0: payment terms on the accepted option, invoices and what a client owes, the client's link (approve, pay by check or
card), Gmail and Stripe in Settings (never the real services: billing.TRANSPORT answers), and Residential / Commercial on
Generate Quote. Browser half: the client approves and picks Pay by check; the job page copies the link."""
import hashlib
import hmac
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in, skip  # noqa: E402

m = make_site()
app, db = m.app, m.db
import billing  # noqa: E402

# the cents always add up
rows = billing.schedule("33_33_33", 1000, "the rough-in inspection")
check([r["amount"] for r in rows] == [333.33, 333.33, 333.34] and rows[1]["label"] == "At the rough-in inspection (33%)",
      "33/33/33 splits to the cent and names the milestone")
check([r["amount"] for r in billing.schedule("50_50", 1234.57)] == [617.28, 617.29], "50/50 adds up to the cent")
check([r["when"] for r in billing.schedule("finance_6", 500)] == ["approval"] and billing.terms_label("finance_6") == "6 months interest-free financing",
      "financing is one amount")

# pretend Google and Stripe
sent, stripe_calls = [], []


class Answer:
    def __init__(self, status, data):
        self.status_code, self._data, self.text = status, data, json.dumps(data)

    def json(self):
        return self._data


def transport(method, url, **kwargs):
    if url == billing.GOOGLE_TOKEN:
        return Answer(200, {"access_token": "ya29.test", "expires_in": 3600, "refresh_token": "1//refresh"})
    if url == billing.GOOGLE_USERINFO:
        return Answer(200, {"email": "office@powerhouse.test"})
    if url == billing.GMAIL_SEND:
        import base64
        sent.append(base64.urlsafe_b64decode(kwargs["json"]["raw"]).decode("utf-8", "replace"))
        return Answer(200, {"id": "msg%d" % len(sent)})
    if url.startswith(billing.STRIPE_API):
        stripe_calls.append((method, url, kwargs.get("data")))
        if url.endswith("/account"):
            return Answer(200, {"settings": {"dashboard": {"display_name": "Power House"}}})
        if url.endswith("/checkout/sessions"):
            return Answer(200, {"id": "cs_test_1", "url": "https://checkout.stripe.test/pay/cs_test_1"})
        if "/checkout/sessions/" in url:
            return Answer(200, {"id": "cs_test_1", "payment_status": "paid", "metadata": {"invoice_id": kwargs.get("_invoice", stripe_calls[-2][2]["metadata[invoice_id]"] if len(stripe_calls) > 1 else "")}})
    return Answer(404, {"error": {"message": "not here"}})


billing.TRANSPORT = transport
owner = sign_in(m)

with app.app_context():
    person = m.Client(first_name="Kim", last_name="Doe", email="kim@example.test"); db.session.add(person); db.session.flush()
    job = m.Job(client=person, title="Panel upgrade", job_number=950, status="awaiting_decision"); db.session.add(job); db.session.flush()
    q = m.Quote(job=job, status="confirmed", title="Panel", option_count=2, tax_rate_snapshot=6.0); db.session.add(q); db.session.flush()
    for t, tier in enumerate(m.quote_tiers(2)):
        option = m.QuoteOption(tier=tier, title="Option %d" % t, description="New panel", bullets_json='["New 200A panel"]', position=t)
        q.options.append(option)
        option.lines.append(m.QuoteOptionService(service_name="Panel work", example_quantity="1", multiplier=1, unit_price=1000 * (t + 1),
                                                 material_unit_price=1000 * (t + 1), labor_hours_per_unit=0, labor_rate_snapshot=90, position=0))
    db.session.commit()
    job_id, option_ids = job.id, [o.id for o in q.options]

# Gmail is not connected yet: the link is made, and the office is told to send it themselves
owner.post("/jobs/%d/accepted-option" % job_id, data=dict(CSRF, option_id=option_ids[1]))
page = owner.get("/jobs/%d" % job_id).get_data(as_text=True)
check('id="terms"' in page and "6 months interest-free financing" in page and "Verbally" in page, "the job page offers payment terms and how they approved")
r = owner.post("/jobs/%d/terms" % job_id, data=dict(CSRF, terms_key="33_33_33", approval="consent", milestone=""))
with app.app_context():
    check(db.session.get(m.Job, job_id).agreement is None, "33/33/33 needs the milestone typed")
r = owner.post("/jobs/%d/terms" % job_id, data=dict(CSRF, terms_key="33_33_33", approval="consent", milestone="the rough-in inspection",
               notes="We start the week of the 14th.", **{"extra_text[]": ["Move the thermostat wire", "Haul away the old panel", ""],
                                                          "extra_amount[]": ["150", "0", "0"]}))
with app.app_context():
    ag = db.session.get(m.Job, job_id).agreement
    check(ag is not None and ag.option_total == 2120.0 and ag.total == 2270.0 and len(ag.extras) == 2 and not ag.is_approved and not ag.invoices,
          "saved: the option's client price (tax folded in) plus the extra lines; nothing is invoiced before they approve")
    check(not ag.link_sent_at and not sent, "saving the terms emails nothing")
    token = ag.token

# connect Gmail and Stripe in Settings
settings = owner.get("/settings").get_data(as_text=True)
check('id="billing"' in settings and "Connect Gmail" in settings and "/settings/billing/google/callback" in settings, "Settings has Invoices & payments with the redirect address")
r = owner.post("/settings/billing/google", data=dict(CSRF, client_id="123.apps.googleusercontent.com", client_secret="GOCSPX-secret"))
check(r.status_code == 302 and r.headers["Location"].startswith(billing.GOOGLE_AUTH) and "gmail.send" in r.headers["Location"], "Connect Gmail goes to Google's sign-in, asking to send email")
with owner.session_transaction() as s:
    state = s["google_state"]
r = owner.get("/settings/billing/google/callback?state=%s&code=abc" % state)
with app.app_context():
    check(m.gmail_ready() and m.billing_setting("gmail_address") == "office@powerhouse.test" and "1//refresh" not in m.billing_setting("google_tokens"),
          "Gmail is connected (the sign-in is stored encrypted)")
r = owner.post("/settings/billing/stripe", data=dict(CSRF, secret_key="pk_test_wrong"))
with app.app_context():
    check(not m.stripe_ready(), "a key that is not a secret key is refused")
owner.post("/settings/billing/stripe", data=dict(CSRF, secret_key="sk_test_123", webhook_secret="whsec_abc"))
with app.app_context():
    check(m.stripe_ready() and m.billing_setting("stripe_mode") == "test", "Stripe is set up (test mode)")
crew = sign_in(m, "crew", admin=False)
check(crew.post("/settings/billing/stripe", data=dict(CSRF, secret_key="sk_test_999")).status_code == 403, "only admins change Gmail or Stripe")

# saving never emails (the user, Dec 10, 2026: "dont ever do anything automatically like email customer"); the office presses the button
owner.post("/jobs/%d/terms" % job_id, data=dict(CSRF, terms_key="33_33_33", approval="consent", milestone="the rough-in inspection",
           notes="We start the week of the 14th.", **{"extra_text[]": ["Move the thermostat wire", "Haul away the old panel"], "extra_amount[]": ["150", "0"]}))
check(len(sent) == 0 and "Email the approval link to kim@example.test" in owner.get("/jobs/%d" % job_id).get_data(as_text=True), "saving the terms emails nothing; the job offers Email the approval link")
owner.post("/jobs/%d/approval-link/send" % job_id, data=CSRF)
check(len(sent) == 1 and "To: kim@example.test" in sent[0] and "/c/%s" % token in sent[0] and "approve" in sent[0].lower(), "the approval link is emailed to the client")

# the client's link (signed out)
visitor = app.test_client()
with visitor.session_transaction() as s:
    s["csrf_token"] = CSRF["csrf_token"]
view = visitor.get("/c/%s" % token).get_data(as_text=True)
check("Option 1" in view and "Move the thermostat wire" in view and "$150.00" in view and "Included" in view and "$2,270.00" in view
      and "Lifetime craftsmanship warranty" in view and "We start the week of the 14th." in view, "the client sees the option, the extra lines, the total and the notes")
check("33% down, 33% at the rough-in inspection, 33% on completion" in view and "$756.67" in view and ">Approve<" in view and "Pay by" not in view,
      "the terms with each amount, and Approve; no paying before approving")
check("Panel work" not in view and "labor" not in view.lower(), "never the office's lines or labor")
check(visitor.get("/c/not-a-real-token").status_code == 404, "a wrong link is not found")
visitor.post("/c/%s/approve" % token, data=dict(CSRF, name="", agree="1"))
with app.app_context():
    check(not db.session.get(m.Job, job_id).agreement.is_approved, "approving needs their name")
r = visitor.post("/c/%s/approve" % token, data=dict(CSRF, name="Kim Doe", agree="1"))
with app.app_context():
    job = db.session.get(m.Job, job_id)
    invs = job.agreement.live_invoices
    check(r.status_code == 302 and job.agreement.approved_name == "Kim Doe" and job.status == "approved", "the client approves with their name")
    check([(i.amount, i.status) for i in invs] == [(756.67, "due"), (756.67, "pending"), (756.66, "pending")] and invs[0].number == "950-1",
          "the invoices are made: the deposit is due, the rest wait")
    check(job.balance_due == 756.67 and job.balance_left == 2270.0 and job.client.balance_due == 756.67, "it is known what they owe now and in all")
    deposit_id, middle_id, last_id = [i.id for i in invs]
check(len(sent) == 1, "the deposit invoice is NOT emailed by itself")
owner.post("/jobs/%d/invoices/%d/send" % (job_id, deposit_id), data=CSRF)
check(len(sent) == 2 and "Invoice 950-1" in sent[1] and "$756.67" in sent[1], "the office's Send it emails it")
view = visitor.get("/c/%s" % token).get_data(as_text=True)
check("Approved by Kim Doe" in view and "Invoice 950-1: $756.67" in view and "Pay by credit card" in view and "Pay by check" in view,
      "after approving, the client sees the invoice and both ways to pay")
board = owner.get("/jobs?tab=active").get_data(as_text=True)
check("Owes $756.67" in board, "the job board shows what the client owes")
check("Owes <b>$756.67</b>" in owner.get("/clients/%d" % job.client_id).get_data(as_text=True), "and so does the client's page")

# check: they say they are paying by check; the office marks it paid
visitor.post("/c/%s/invoices/%d/check" % (token, deposit_id), data=CSRF)
with app.app_context():
    check(db.session.get(m.JobInvoice, deposit_id).check_promised_at is not None, "Pay by check is noted (the office sees it)")
check("Make your check payable to" in visitor.get("/c/%s" % token).get_data(as_text=True), "and the client is told how")
owner.post("/jobs/%d/invoices/%d/paid" % (job_id, deposit_id), data=dict(CSRF, method="check"))
with app.app_context():
    check(db.session.get(m.JobInvoice, deposit_id).status == "paid" and db.session.get(m.Job, job_id).balance_due == 0, "the office marks the check paid")
r = owner.post("/jobs/%d/terms" % job_id, data=dict(CSRF, terms_key="50_50", approval="consent"))
with app.app_context():
    check(db.session.get(m.Job, job_id).agreement.terms_key == "33_33_33", "once a payment is in, the terms no longer change")

# the milestone invoice is sent by the office; the card payment is checked with Stripe
owner.post("/jobs/%d/invoices/%d/send" % (job_id, middle_id), data=CSRF)
with app.app_context():
    check(db.session.get(m.JobInvoice, middle_id).status == "due" and "Invoice 950-2" in sent[-1], "Send it now makes the milestone invoice due and emails it")
r = visitor.post("/c/%s/invoices/%d/card" % (token, middle_id), data=CSRF)
check(r.status_code == 302 and r.headers["Location"] == "https://checkout.stripe.test/pay/cs_test_1", "Pay by credit card goes to Stripe")
form = stripe_calls[-1][2]
check(form["line_items[0][price_data][unit_amount]"] == "75667" and form["metadata[invoice_id]"] == str(middle_id) and form["customer_email"] == "kim@example.test",
      "for exactly that invoice's amount")
visitor.get("/c/%s/invoices/%d/card-done?session_id=cs_wrong" % (token, middle_id))
with app.app_context():
    check(db.session.get(m.JobInvoice, middle_id).status == "due", "a made-up return address pays nothing")
visitor.get("/c/%s/invoices/%d/card-done?session_id=cs_test_1" % (token, middle_id))
with app.app_context():
    inv = db.session.get(m.JobInvoice, middle_id)
    check(inv.status == "paid" and inv.paid_method == "card", "back from Stripe, Stripe is asked and the invoice is paid")

# the webhook: only Stripe's signature counts
with app.app_context():
    inv = db.session.get(m.JobInvoice, last_id); inv.status = "due"; inv.stripe_session_id = "cs_hook"; db.session.commit()
payload = json.dumps({"type": "checkout.session.completed", "data": {"object": {"id": "cs_hook", "payment_status": "paid", "metadata": {"invoice_id": str(last_id)}}}}).encode()
check(visitor.post("/stripe/webhook", data=payload, headers={"Stripe-Signature": "t=%d,v1=bad" % time.time()}).status_code == 400, "an unsigned webhook is refused")
stamp = int(time.time())
sig = hmac.new(b"whsec_abc", f"{stamp}.".encode() + payload, hashlib.sha256).hexdigest()
check(visitor.post("/stripe/webhook", data=payload, headers={"Stripe-Signature": "t=%d,v1=%s" % (stamp, sig)}).status_code == 200, "Stripe's signed webhook is taken")
with app.app_context():
    check(db.session.get(m.JobInvoice, last_id).status == "paid" and db.session.get(m.Job, job_id).balance_left == 0, "and the last invoice is paid: nothing left")
check("Paid in full" in visitor.get("/c/%s" % token).get_data(as_text=True), "the client sees Paid in full")

# verbal approval: no approving again; on completion the last invoice goes out by itself
with app.app_context():
    other = m.Job(client_id=db.session.get(m.Job, job_id).client_id, title="EV charger", job_number=951, status="awaiting_decision"); db.session.add(other); db.session.flush()
    q2 = m.Quote(job=other, status="confirmed", title="EV", option_count=1, tax_rate_snapshot=0); db.session.add(q2); db.session.flush()
    o2 = m.QuoteOption(tier="Recommended", title="Charger", description="", bullets_json="[]", position=0); q2.options.append(o2)
    o2.lines.append(m.QuoteOptionService(service_name="Charger", example_quantity="1", multiplier=1, unit_price=900, material_unit_price=900, labor_hours_per_unit=0, labor_rate_snapshot=90, position=0))
    db.session.commit(); other_id, o2_id = other.id, o2.id
owner.post("/jobs/%d/accepted-option" % other_id, data=dict(CSRF, option_id=o2_id))
before = len(sent)
owner.post("/jobs/%d/terms" % other_id, data=dict(CSRF, terms_key="50_50", approval="verbal"))
with app.app_context():
    ag2 = db.session.get(m.Job, other_id).agreement
    check(ag2.is_approved and [(i.amount, i.status) for i in ag2.live_invoices] == [(450.0, "due"), (450.0, "pending")], "verbal: approved now, the deposit is due")
    token2 = ag2.token
check(len(sent) == before, "and its invoice is not emailed by itself")
view = visitor.get("/c/%s" % token2).get_data(as_text=True)
check("You approved this" in view and ">Approve<" not in view, "the link just shows what they chose: no approving again")
with app.app_context(), app.test_request_context():
    job2 = db.session.get(m.Job, other_id); job2.status = "completed"
    notes = m.invoices_on_completion(job2); db.session.commit()
    check(job2.invoices[1].status == "due" and "Nothing was emailed" in notes[0], "when the job is completed, the on-completion invoice is due, not emailed")
check(len(sent) == before, "(no email went out)")

# changing the terms before anything is paid voids the old invoices (never deletes them)
owner.post("/jobs/%d/terms" % other_id, data=dict(CSRF, terms_key="full_completion", approval="verbal"))
with app.app_context():
    ag2 = db.session.get(m.Job, other_id).agreement
    check([i.status for i in ag2.invoices][:2] == ["void", "void"] and [(i.amount, i.status) for i in ag2.live_invoices] == [(900.0, "pending")],
          "new terms void the unpaid invoices and make new ones")

# Residential / Commercial
with app.app_context():
    third = m.Job(client_id=db.session.get(m.Job, job_id).client_id, title="Warehouse lights", job_number=952); db.session.add(third); db.session.flush()
    draft = m.Quote(job=third, status="draft", title="", option_count=6, created_by_user_id=m.User.query.filter_by(username="owner").first().id)
    db.session.add(draft); db.session.commit(); draft_id, third_id = draft.id, third.id
page = owner.get("/quoting/generate/%d" % third_id).get_data(as_text=True)
check('class="quote-kind-switch"' in page and ">Residential<" in page and ">Commercial<" in page, "Generate Quote has Residential / Commercial at the top")
owner.post("/quotes/%d/kind" % draft_id, data=dict(CSRF, kind="commercial"))
with app.app_context():
    d = db.session.get(m.Quote, draft_id)
    check(d.kind == "commercial" and d.option_count == 1, "Commercial is 1 option")
    seen = {}

    class Reply:
        output_text = json.dumps({"ready": True, "message": "ok", "questions": [], "quote_title": "Lights", "introduction": "",
                                  "options": [{"tier": "Recommended", "title": "LED high bays", "description": "x", "bullets": [], "services": [], "parts": []}]})
    real_ask, real_openai = m.ask_quote_model, m.OpenAI
    m.ask_quote_model = lambda client, **args: seen.update(args) or Reply()
    m.OpenAI = lambda **kw: object()
    try:
        m.build_ai_quote_response(d.job, d)
    finally:
        m.ask_quote_model, m.OpenAI = real_ask, real_openai
    check("THIS IS A COMMERCIAL QUOTE" in seen["instructions"] and "no fluff" in seen["instructions"] and "REQUIRED_TIERS_IN_ORDER: [\"Recommended\"]" in seen["instructions"],
          "Caden is told: one option, plain scope, no fluff")
owner.post("/quotes/%d/kind" % draft_id, data=dict(CSRF, kind="residential"))
with app.app_context():
    check(db.session.get(m.Quote, draft_id).option_count == 6, "back to Residential: the usual options")

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    skip("Playwright is not installed (browser half)"); done()
import threading  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402

with app.app_context():
    fourth = m.Job(client_id=db.session.get(m.Job, job_id).client_id, title="Hot tub", job_number=953, status="awaiting_decision"); db.session.add(fourth); db.session.flush()
    q4 = m.Quote(job=fourth, status="confirmed", title="Tub", option_count=1, tax_rate_snapshot=0); db.session.add(q4); db.session.flush()
    o4 = m.QuoteOption(tier="Recommended", title="Hot tub circuit", description="", bullets_json='["50A circuit"]', position=0); q4.options.append(o4)
    o4.lines.append(m.QuoteOptionService(service_name="Circuit", example_quantity="1", multiplier=1, unit_price=800, material_unit_price=800, labor_hours_per_unit=0, labor_rate_snapshot=90, position=0))
    db.session.commit(); fourth_id, o4_id = fourth.id, o4.id
owner.post("/jobs/%d/accepted-option" % fourth_id, data=dict(CSRF, option_id=o4_id))
owner.post("/jobs/%d/terms" % fourth_id, data=dict(CSRF, terms_key="50_50", approval="consent"))
with app.app_context():
    token4 = db.session.get(m.Job, fourth_id).agreement.token
server = make_server("127.0.0.1", 0, app, threaded=True)
threading.Thread(target=server.serve_forever, daemon=True).start()
base = "http://127.0.0.1:%d" % server.server_port
with sync_playwright() as pw:
    try:
        browser = pw.chromium.launch(executable_path=os.environ.get("PW_CHROMIUM") or None)
    except Exception as exc:  # noqa: BLE001
        skip("no browser (%s)" % str(exc).splitlines()[0][:100]); done()
    client_page = browser.new_page(viewport={"width": 390, "height": 844})
    errors = []
    client_page.on("pageerror", lambda e: errors.append(str(e)))
    client_page.goto(base + "/c/%s" % token4)
    client_page.fill("input[name=name]", "Kim Doe"); client_page.check("input[name=agree]"); client_page.click("button:has-text('Approve')")
    client_page.wait_for_load_state()
    check("Thank you! Your quote is approved." in client_page.content() and client_page.locator("button:has-text('Pay by credit card')").count() == 1,
          "in a browser, the client approves and sees how to pay")
    client_page.click("button:has-text('Pay by check')"); client_page.wait_for_load_state()
    check("Make your check payable to" in client_page.content(), "Pay by check tells them how")
    office = browser.new_page(viewport={"width": 1300, "height": 900}, permissions=None)
    office.on("pageerror", lambda e: errors.append(str(e)))
    office.goto(base + "/login"); office.fill("input[name=username]", "owner"); office.fill("input[name=password]", "a-long-password-1"); office.click("form button")
    office.goto(base + "/jobs/%d#terms" % fourth_id)
    check("the client said they are paying by check" in office.content() and office.locator("[data-copy-source]").input_value().endswith("/c/%s" % token4),
          "the job page shows the link to copy and that they are paying by check")
    office.click("[data-copy-link]")
    office.wait_for_function("document.querySelector('[data-copy-link]').textContent.indexOf('Copied') >= 0", timeout=5000)
    check(True, "Copy link copies it")
    check(not errors, "no script errors" + ("" if not errors else ": " + "; ".join(errors)))
    browser.close()
done()
