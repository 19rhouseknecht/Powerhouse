"""1.111.0 (the user, Dec 31, 2026): the setup popup recommends a number of options: one the office wrote outright, else options the
description spells out, else (residential) the site visit's checklist. No AI."""
import json
import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import check, done, make_site, sign_in, skip  # noqa: E402

m = make_site()
app, db = m.app, m.db
owner = sign_in(m)
os.environ.pop("OPENAI_API_KEY", None)

MAXX = ("● Provide options for both 100 amp service replacement and 200 amp service upgrade ○ Pvc 200Amp service upgrade with meter and disconnect "
        "○ Se 200Amp service upgrade with meter and disconnect ○ Pvc 100Amp service upgrade with meter and disconnect ○ Se 100Amp service upgrade "
        "● Service is overhead - Mast is 17 feet ● Include options for main panel replacement for both")
with app.app_context():
    person = m.Client(first_name="Ann", last_name="Ray"); db.session.add(person); db.session.flush()
    jobs = {}
    for n, (desc, kind) in enumerate([("Customer wants three options for a panel swap. 200 amp service.", "residential"),
                                       (MAXX, "residential"),
                                       ("Option 1: basic lights. Option 2: dimmers. Option 3 - smart switches.", "residential"),
                                       ("Kitchen remodel, see the visit.", "residential"),
                                       ("Kitchen remodel, see the visit.", "commercial"),
                                       ("Replace a bad outlet.", "residential")]):
        job = m.Job(client=person, title="Job %d" % n, job_number=800 + n, description=desc, kind=kind, address_line1="2 Elm St", city="Lititz", state="PA")
        db.session.add(job); db.session.flush(); jobs[n] = job.id
    for n in (3, 4):
        db.session.add(m.OnsiteInspection(job_id=jobs[n], findings_json=json.dumps({"Kitchen": ["a", "b", "c", "d", "e"], "Garage": ["f"]}),
                                          top_sellers_json=json.dumps(["g", "h"])))
    db.session.add(m.OnsiteInspection(job_id=jobs[5], client_wants="They said give them 2 choices, nothing fancy."))
    db.session.commit()

    def rec(n):
        job = db.session.get(m.Job, jobs[n])
        return m.recommended_option_count(job, SimpleNamespace(kind=job.kind))

    check(rec(0) and rec(0)[0] == 3 and "asks for 3" in rec(0)[1], "a number written outright wins (three options; 200 amp is no count): %s" % (rec(0),))
    check(rec(1) and rec(1)[0] == 4 and "spells out 4" in rec(1)[1], "four ○ options spelled out are 4: %s" % (rec(1),))
    check(rec(2) and rec(2)[0] == 3, "Option 1 / 2 / 3 are 3: %s" % (rec(2),))
    check(rec(3) and rec(3)[0] == 5 and "site visit ticked 8" in rec(3)[1], "8 things ticked on the visit: the first option plus one per 2 = 5: %s" % (rec(3),))
    check(rec(4) is None, "a commercial quote takes no count from the checklist")
    check(rec(5) and rec(5)[0] == 2 and "site visit asks for 2" in rec(5)[1], "a count the visit's notes say outright: %s" % (rec(5),))
    job = m.Job(client=person, title="Plain", job_number=899, description="Replace a bad outlet.", kind="residential")
    db.session.add(job); db.session.commit()
    check(m.recommended_option_count(job, SimpleNamespace(kind="residential")) is None, "nothing to go on: no recommendation")
    plain_id = job.id

page = owner.get("/quoting/generate/%d" % jobs[1]).get_data(as_text=True)
check("Recommended: 4 options" in page and 'value="4"' in page.split("data-setup-count")[0].rsplit("<input", 1)[-1],
      "the popup says it and has the number picked")
page = owner.get("/quoting/generate/%d" % plain_id).get_data(as_text=True)
check("data-quote-setup" in page and "Recommended:" not in page, "no recommendation line when there is nothing to go on")

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    skip("Playwright is not installed (browser half)"); done()
import threading  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402

server = make_server("127.0.0.1", 0, app, threaded=True)
threading.Thread(target=server.serve_forever, daemon=True).start()
base = "http://127.0.0.1:%d" % server.server_port
with sync_playwright() as pw:
    try:
        browser = pw.chromium.launch(executable_path=os.environ.get("PW_CHROMIUM") or None)
    except Exception as exc:  # noqa: BLE001
        skip("no browser (%s)" % str(exc).splitlines()[0][:100]); done()
    page = browser.new_page(viewport={"width": 1300, "height": 900})
    page.goto(base + "/login"); page.fill("input[name=username]", "owner"); page.fill("input[name=password]", "a-long-password-1"); page.click("form button")
    page.goto(base + "/quoting/generate/%d" % jobs[1])
    check(page.input_value("[data-setup-count]") == "4", "the box opens on the recommended 4")
    page.check("input[data-setup-kind][value=commercial]")
    check(page.input_value("[data-setup-count]") == "1", "commercial still suggests 1")
    page.check("input[data-setup-kind][value=residential]")
    check(page.input_value("[data-setup-count]") == "4", "back to residential goes back to the recommendation, not 6")
    browser.close()
server.shutdown()
done()
