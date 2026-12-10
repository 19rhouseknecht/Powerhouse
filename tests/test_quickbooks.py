"""1.73.0 — QuickBooks, read only: connect, read customers/invoices/payments, and compare with Power House's invoices and plan charges.
Nothing is ever written to QuickBooks (the user, Dec 10, 2026: "dont ever do anything automatically ... always require approval for now")."""
import json
import os
import sys
from datetime import date, datetime
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in  # noqa: E402

m = make_site()
app, db = m.app, m.db
import quickbooks as qbo  # noqa: E402

calls = []


class Answer:
    def __init__(self, status, data):
        self.status_code, self._data, self.text = status, data, json.dumps(data)

    def json(self):
        return self._data


QB = {
    "Customer": [{"Id": "1", "DisplayName": "Pat Lee", "PrimaryEmailAddr": {"Address": "PAT@example.test"}},
                 {"Id": "2", "DisplayName": "Sam Ray"}, {"Id": "3", "DisplayName": "Other Co"}],
    "Invoice": [{"Id": "10", "DocNumber": "701-1", "CustomerRef": {"value": "1"}, "TotalAmt": 500, "Balance": 500},      # paid here, open there
                {"Id": "11", "DocNumber": "Q-88", "CustomerRef": {"value": "1"}, "TotalAmt": 250, "Balance": 0},       # pairs by customer + total
                {"Id": "12", "DocNumber": "", "CustomerRef": {"value": "2"}, "TotalAmt": 1610.09, "Balance": 0},        # Sam's plan, agrees
                {"Id": "13", "DocNumber": "X-1", "CustomerRef": {"value": "3"}, "TotalAmt": 75, "Balance": 75, "DueDate": "2026-12-01"}],
    "Payment": [{"Id": "20", "TotalAmt": 250}],
}


def transport(method, url, **kwargs):
    calls.append((method, url))
    if url == qbo.TOKEN:
        form = kwargs.get("data") or {}
        check(kwargs["headers"]["Authorization"].startswith("Basic "), "the token call uses the app's keys")
        if form.get("grant_type") == "authorization_code":
            return Answer(200, {"access_token": "at1", "refresh_token": "rt1", "expires_in": 3600, "x_refresh_token_expires_in": 8726400})
        return Answer(200, {"access_token": "at2", "refresh_token": "rt2", "expires_in": 3600})
    parts = urlparse(url)
    if "/companyinfo/" in parts.path:
        return Answer(200, {"CompanyInfo": {"CompanyName": "Power House Electrical"}})
    if parts.path.endswith("/query"):
        query = parse_qs(parts.query)["query"][0]
        check(query.startswith("SELECT * FROM "), "only SELECT queries")
        kind = query.split()[3]
        return Answer(200, {"QueryResponse": {kind: QB.get(kind, [])}})
    return Answer(404, {})


qbo.TRANSPORT = transport
owner = sign_in(m)

# ---- the helpers on their own
url = qbo.authorize_url("cid", "https://x/cb", "st")
check("scope=com.intuit.quickbooks.accounting" in url and "state=st" in url, "the sign-in asks only for the accounting scope")
pairs, ours_alone, theirs_alone = qbo.match(
    [{"number": "A-1", "name": "Jo Smith", "email": "", "amount": 10.0}, {"number": "", "name": "jo  smith", "email": "", "amount": 20.0}],
    [{"number": "A-1", "customer": "Someone", "email": "", "total": 99.0, "balance": 0}, {"number": "", "customer": "Jo Smith", "email": "", "total": 20.0, "balance": 0}])
check(len(pairs) == 2 and not ours_alone and not theirs_alone, "paired by number first, else by name and total")

page = owner.get("/settings/quickbooks").get_data(as_text=True)
check("Connect QuickBooks" in page and "Nothing is ever written to QuickBooks" in page, "the page says it only reads")
check("QuickBooks" in owner.get("/settings").get_data(as_text=True), "Settings shows QuickBooks")

r = owner.post("/settings/quickbooks/keys", data=dict(CSRF, client_id=" cid ", client_secret="csecret", mode="production"))
check(r.status_code == 302 and r.headers["Location"].startswith(qbo.AUTHORIZE), "Connect goes to Intuit's sign-in")
state = parse_qs(urlparse(r.headers["Location"]).query)["state"][0]
check(owner.get("/settings/quickbooks/callback?state=wrong&code=c&realmId=123").status_code == 302 and not calls, "a stale sign-in is refused")
r = owner.post("/settings/quickbooks/keys", data=dict(CSRF, client_id="cid", client_secret="", mode="production"))
state = parse_qs(urlparse(r.headers["Location"]).query)["state"][0]
owner.get("/settings/quickbooks/callback?state=%s&code=c&realmId=123" % state)
with app.app_context():
    check(m.qb_ready() and m.billing_setting("qb_realm") == "123", "connected to the picked company")
    check(m.billing_setting("qb_company") == "Power House Electrical", "the company's name is kept")
    check("rt1" not in (m.billing_setting("qb_tokens") or "") and json.loads(m.billing_secret("qb_tokens"))["refresh_token"] == "rt1", "the sign-in is stored encrypted")

# Power House's side
with app.app_context():
    pat = m.Client(first_name="Pat", last_name="Lee", email="pat@example.test", address_line1="1 Main", city="Sunbury", state="PA", postal_code="17801")
    sam = m.Client(first_name="Sam", last_name="Ray", email="", address_line1="2 Main", city="Sunbury", state="PA", postal_code="17801")
    db.session.add_all([pat, sam]); db.session.flush()
    job = m.Job(client=pat, title="Panel", job_number=701, status="active"); gen = m.Job(client=sam, title="Generator", job_number=702, status="completed")
    db.session.add_all([job, gen]); db.session.flush()
    ag = m.JobAgreement(job=job, token="qbtok", terms_key="50_50", approval="verbal", approved_at=datetime.utcnow(), total=750)
    db.session.add(ag); db.session.flush()
    db.session.add_all([
        m.JobInvoice(job=job, agreement=ag, number="701-1", label="Deposit", when="approval", amount=500, position=0, status="paid", paid_at=datetime.utcnow()),
        m.JobInvoice(job=job, agreement=ag, number="701-2", label="Final", when="completion", amount=250, position=1, status="due"),
        m.JobInvoice(job=job, agreement=ag, number="701-3", label="Extra", when="completion", amount=40, position=2, status="due"),
        m.JobInvoice(job=job, agreement=ag, number="701-4", label="Later", when="completion", amount=40, position=3, status="pending")])
    plan = m.MaintenancePlan(job=gen, level="Silver", name="Silver generator maintenance plan", amount=1610.09, visits_per_year=2,
                             started_on=date(2026, 1, 1), next_due=date(2027, 1, 1))
    db.session.add(plan); db.session.flush()
    db.session.add(m.PlanCharge(plan=plan, job_id=gen.id, number="702-P1", period_start=date(2026, 1, 1), period_end=date(2026, 12, 31),
                                amount=1610.09, status="paid"))
    db.session.commit()

calls.clear()
r = owner.post("/settings/quickbooks/read", data=dict(CSRF))
check(r.status_code == 302, "Read QuickBooks now comes back to the page")
check(all(method == "GET" for method, u in calls if u != qbo.TOKEN), "reading QuickBooks is only GETs")
check(not any(method in ("PUT", "PATCH", "DELETE") for method, _u in calls), "never a write")
with app.app_context():
    state, data = m.qb_last_read()
    check(state["counts"] == {"Customer": 3, "Invoice": 4, "Payment": 1}, "what was read is counted")
    compare = m.qb_compare(data)
    check([o["number"] for o, _t in compare["paid_here"]] == ["701-1"], "paid here, still open in QuickBooks")
    check([o["number"] for o, _t in compare["paid_there"]] == ["701-2"], "paid in QuickBooks, not here (paired by customer and total)")
    check([o["number"] for o in compare["missing"]] == ["701-3"], "an invoice QuickBooks doesn't have (pending ones are not compared)")
    check([t["number"] for t in compare["theirs_open"]] == ["X-1"], "open in QuickBooks, not found here")
    check(compare["agree"] == 1, "Sam's plan charge agrees")
    inv = m.JobInvoice.query.filter_by(number="701-2").one()
    check(inv.status == "due", "comparing never marks anything paid by itself")

page = owner.get("/settings/quickbooks").get_data(as_text=True)
check('id="compare"' in page and "701-1" in page and "X-1" in page and "still owes $500.00" in page, "the page shows where they disagree")

owner.post("/settings/quickbooks/disconnect", data=dict(CSRF))
with app.app_context():
    check(not m.qb_ready(), "disconnected")
check("701-1" in owner.get("/settings/quickbooks").get_data(as_text=True), "the last read stays on the page")

done()
