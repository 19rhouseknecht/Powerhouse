"""1.64.1 — The job board lists one tab from the database (the user, Dec 9, 2026: "clicking on jobs and then switching tabs to quoted jobs
takes forever to load ... this should just be listing out a database table"), and a quote prints with its prices ("the print button
when presenting a quote doesnt show prices on the paper")."""
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import check, done, make_site, sign_in  # noqa: E402

m = make_site()
app, db = m.app, m.db
owner = sign_in(m)
from sqlalchemy import event  # noqa: E402

with app.app_context():
    me = m.User.query.filter_by(username="owner").first()
    number = [5000]

    def job(person, **kw):
        number[0] += 1
        j = m.Job(client=person, title=kw.pop("title", "Job %d" % number[0]), job_number=number[0], **kw)
        db.session.add(j); db.session.flush()
        return j

    pat = m.Client(first_name="Pat", last_name="Lee"); db.session.add(pat); db.session.flush()
    plain = job(pat, title="Plain lead")                                  # in the works
    quoted = job(pat, title="Quoted panel")
    db.session.add(m.Quote(job=quoted, status="confirmed", option_count=1, travel_origin_snapshot="", travel_destination_snapshot=""))
    draft_only = job(pat, title="Draft only")
    db.session.add(m.Quote(job=draft_only, status="draft", option_count=1, travel_origin_snapshot="", travel_destination_snapshot=""))
    jobber_q = job(pat, title="Jobber quote", jobber_quote_status="awaiting_response")
    approved = job(pat, title="Approved", status="approved")
    done_job = job(pat, title="Done", status="completed")
    declined = job(pat, title="Declined", status="declined")
    put_away = job(pat, title="Put away", archived_at=m.datetime.utcnow(), archive_reason="Duplicate job")
    picked = job(pat, title="Picked an option")
    pq = m.Quote(job=picked, status="confirmed", option_count=1, travel_origin_snapshot="", travel_destination_snapshot="")
    db.session.add(pq); db.session.flush()
    opt = m.QuoteOption(tier="Recommended", title="A", bullets_json="[]"); pq.options.append(opt); db.session.flush()
    db.session.add(m.JobMaterialOrder(job_id=picked.id, quote_option_id=opt.id))
    # a big board: many clients, each with many jobs and quotes
    for c in range(60):
        person = m.Client(first_name="Client", last_name=str(c)); db.session.add(person); db.session.flush()
        for k in range(10):
            j = job(person)
            if k % 2:
                q = m.Quote(job=j, status="confirmed", option_count=1, travel_origin_snapshot="", travel_destination_snapshot="", sheet_matches_json="x" * 4000)
                db.session.add(q)
    db.session.commit()
    want = {j.id: j.bucket for j in m.Job.query.all()}
    got = dict(db.session.query(m.Job.id, m.job_bucket_sql()).all())
    check(want == got, "the database's tab for every job is exactly Job.bucket (%d jobs)" % len(want))
    check(got[plain.id] == "in_works" and got[quoted.id] == "quoted" and got[draft_only.id] == "in_works" and got[jobber_q.id] == "quoted"
          and got[approved.id] == "active" and got[picked.id] == "active" and got[done_job.id] == "completed" and got[declined.id] == "completed"
          and got[put_away.id] == "archived", "every rule: no quote, a sent quote, a draft, Jobber's, approved, a picked option, done, declined, archived")
    me_id, quoted_id = me.id, quoted.id
    counts = {b: list(want.values()).count(b) for b in ("in_works", "quoted", "active", "completed", "archived")}

statements = []
with app.app_context():
    engine = db.engine
listen = lambda *a: statements.append(a[2])
event.listen(engine, "before_cursor_execute", listen)
started = time.monotonic()
page = owner.get("/jobs?tab=quoted").get_data(as_text=True)
took = time.monotonic() - started
event.remove(engine, "before_cursor_execute", listen)
check("Quoted panel" in page and "Jobber quote" in page and "Plain lead" not in page and "Draft only" not in page, "Quoted lists only quoted jobs")
check(re.search(r'tab=quoted[^"]*" class="active">Quoted <span>%d</span>' % counts["quoted"], page) is not None
      and "<span>%d</span>" % (sum(counts.values()) - counts["archived"]) in page, "the tabs' counts come from the database")
check(len(statements) <= 15, "opening a tab takes a handful of queries, not one per job (%d)" % len(statements))
check(not any("sheet_matches_json" in s or "jobber_raw" in s for s in statements), "no quote and no Jobber record is loaded to draw the board")
check(took < 3, "and it opens quickly (%.2f s for %d jobs)" % (took, len(want)))
page = owner.get("/jobs?tab=all&q=Pat").get_data(as_text=True)
check("Quoted panel" in page and "Put away" not in page and "Client 3" not in page, "search and All jobs (never the archived) still work")
check("Put away" in owner.get("/jobs?tab=archived").get_data(as_text=True), "the Archived tab lists the archived job")

# printing a quote: the option's name and its price are on the paper
css = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static", "css", "style.css")).read()
hiding = [rule for rule in re.findall(r"@media print\s*\{(.*?)\}\s*(?=\n|@|\.)", css, re.S) if re.search(r"(^|[\s,{])header\s*[,{]", rule)]
check(not hiding, "no print rule hides every <header> (the quote's option name and price sit in one)")
try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None
if sync_playwright is None:
    print("SKIP  print check (Playwright is not installed)")
else:
    from harness import skip  # noqa: E402
    import threading
    from werkzeug.serving import make_server
    with app.app_context():
        q = m.Quote(job_id=quoted_id, created_by_user_id=me_id, status="confirmed", option_count=1, travel_origin_snapshot="", travel_destination_snapshot="")
        db.session.add(q); db.session.flush()
        o = m.QuoteOption(tier="Gold", title="Panel", bullets_json='["New panel"]'); q.options.append(o)
        o.lines.append(m.QuoteOptionService(service_name="Panel", example_quantity="1", multiplier=1, unit_price=1234, material_unit_price=1234,
                                            labor_hours_per_unit=0, labor_rate_snapshot=0, manual_priced=True))
        db.session.commit(); qid = q.id
    server = make_server("127.0.0.1", 0, app); port = server.server_port
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with sync_playwright() as p:
            path = os.environ.get("PW_CHROMIUM")
            browser = p.chromium.launch(executable_path=path) if path else p.chromium.launch()
            page = browser.new_page()
            page.goto("http://127.0.0.1:%d/login" % port)
            page.fill("input[name=username]", "owner"); page.fill("input[name=password]", "a-long-password-1")
            page.click("form button")
            page.goto("http://127.0.0.1:%d/quotes/%d?view=with-pricing" % (port, qid))
            page.emulate_media(media="print")
            price = page.locator(".proposal-price").first
            check(price.is_visible() and "$" in price.inner_text(), "printed with pricing: the option's price is on the paper")
            check(page.locator(".proposal-option header h2").first.is_visible(), "and its name")
            check(not page.locator(".presentation-controls").is_visible(), "the buttons are not printed")
            browser.close()
    except Exception as exc:  # noqa: BLE001
        skip("print check: %s" % exc)
    finally:
        server.shutdown()
done()
