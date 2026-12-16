"""1.103.1 (the user, Dec 16, 2026: "When selecting what a client chose for a job option wise it should not ever tell me the price before
tax. The same price displayed on the quote after tax toward the client is the only price ever"): the job page's option picker, the
selected option, the job's analytics and the job assistant say the option's client price (tax folded in), never its total before tax."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in  # noqa: E402

m = make_site()
app, db = m.app, m.db
owner = sign_in(m)

with app.app_context():
    person = m.Client(first_name="Kim", last_name="Doe", email="kim@example.test"); db.session.add(person); db.session.flush()
    job = m.Job(client=person, title="Panel upgrade", job_number=951, status="awaiting_decision"); db.session.add(job); db.session.flush()
    q = m.Quote(job=job, status="confirmed", title="Panel", option_count=2, tax_rate_snapshot=6.0); db.session.add(q); db.session.flush()
    for t, tier in enumerate(m.quote_tiers(2)):
        option = m.QuoteOption(tier=tier, title="Option %d" % t, description="New panel", bullets_json='["New 200A panel"]', position=t)
        q.options.append(option)
        option.lines.append(m.QuoteOptionService(service_name="Panel work", example_quantity="1", multiplier=1, unit_price=1000 * (t + 1),
                                                 material_unit_price=1000 * (t + 1), labor_hours_per_unit=0, labor_rate_snapshot=90, position=0))
    db.session.commit()
    job_id, option_ids = job.id, [o.id for o in q.options]
    client_prices = [o.client_total for o in q.options]

check(client_prices == [1060.0, 2120.0], "the client prices are the totals with 6%% folded in: %s" % client_prices)
page = owner.get("/jobs/%d" % job_id).get_data(as_text=True)
picker = page.split('class="accepted-option-form"')[1].split("</form>")[0]
check("$1,060.00" in picker and "$2,120.00" in picker, "the option picker shows each option's client price")
check("$1,000.00" not in picker and "$2,000.00" not in picker, "the option picker never shows a price before tax")

owner.post("/jobs/%d/accepted-option" % job_id, data=dict(CSRF, option_id=option_ids[1]))
page = owner.get("/jobs/%d" % job_id).get_data(as_text=True)
summary = page.split('class="accepted-option-summary"')[1].split("</div></div>")[0]
check("$2,120.00" in summary and "$2,000.00" not in summary, "the selected option shows the client's price, never the one before tax")
check("$2,000.00" not in page, "the job page never says the chosen option's price before tax")

with app.app_context():
    money = m.job_money(db.session.get(m.Job, job_id))
check(money["revenue"] == 2120.0, "the job's analytics count the client's price as revenue: %s" % money["revenue"])
a = owner.get("/jobs/%d/analytics" % job_id).get_data(as_text=True)
check("$2,000.00" not in a, "the analytics page never says the price before tax")

done()
