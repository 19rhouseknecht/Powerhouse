"""1.72.0 — Jobber on a timer (read only) and Send to Jobber only when a person presses it (the user, Dec 10, 2026: "dont ever do
anything automatically like email customer or write to jobber. always require approval for now")."""
import json
import os
import sys
import time
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in  # noqa: E402

m = make_site()
import jobber as jb  # noqa: E402

app, db = m.app, m.db
calls = []
ANSWER = {"user_errors": []}
INPUTS = {"ClientEditInput": ["firstName", "lastName", "companyName", "billingAddress", "emailsToEdit"],
          "AddressAttributes": ["street1", "street2", "city", "province", "postalCode", "country"]}
INPUT_TYPES = {"billingAddress": "AddressAttributes"}


def transport(method, url, headers, body):
    payload = json.loads(body or b"{}")
    query, variables = payload.get("query", ""), payload.get("variables") or {}
    calls.append((query, variables))
    if "inputFields" in query:
        name = variables["n"]
        fields = [{"name": f, "type": {"kind": "INPUT_OBJECT" if f in INPUT_TYPES else "SCALAR", "name": INPUT_TYPES.get(f, "String"),
                                        "ofType": None}} for f in INPUTS.get(name, [])]
        return 200, json.dumps({"data": {"__type": {"name": name, "kind": "INPUT_OBJECT", "inputFields": fields}}}).encode()
    if "__type" in query:
        fields = [{"name": "clientEdit", "type": {"kind": "OBJECT", "name": "ClientEditPayload", "ofType": None}}] if variables["n"] == "Mutation" else []
        return 200, json.dumps({"data": {"__type": {"name": variables["n"], "kind": "OBJECT", "fields": fields}}}).encode()
    if "clientEdit(" in query:
        errors = [{"message": w, "path": []} for w in ANSWER["user_errors"]]
        return 200, json.dumps({"data": {"clientEdit": {"client": None if errors else {"id": variables["id"]}, "userErrors": errors}}}).encode()
    return 404, b"{}"


jb.TRANSPORT = transport
owner = sign_in(m)

# ---- jobber.py on its own: only the fields this API takes are sent
session = jb.Session("id", "secret", {"access_token": "a", "refresh_token": "r", "expires_at": time.time() + 3600})
sent = jb.client_edit(session, "Z2lk", {"firstName": "Pat", "email": "x@y.z", "billingAddress": {"street1": "9 Elm", "zip": "1"}})
check(sent == {"firstName": "Pat", "billingAddress": {"street1": "9 Elm"}}, "only Jobber's own input fields are sent")
check(any("clientEdit(" in q and v["id"] == "Z2lk" for q, v in calls), "one clientEdit for that client")
ANSWER["user_errors"] = ["Not allowed"]
try:
    jb.client_edit(session, "Z2lk", {"firstName": "Pat"})
    check(False, "a refusal raises")
except jb.JobberError as exc:
    check("Not allowed" in str(exc), "Jobber's refusal is said in its own words")
ANSWER["user_errors"] = []
try:
    jb.client_edit(session, "Z2lk", {"email": "x@y.z"})
    check(False, "nothing sendable raises")
except jb.JobberError as exc:
    check("yourself" in str(exc), "what the API can't take is left to the office")

# ---- the site
with app.app_context():
    m.put_jobber_setting("client_id", "id", commit=False)
    m.put_jobber_secret("client_secret", "secret", commit=False)
    m.put_jobber_secret("tokens", json.dumps({"access_token": "a", "refresh_token": "r", "expires_at": time.time() + 3600}), commit=False)
    synced = datetime.utcnow() - timedelta(days=1)
    pat = m.Client(first_name="Pat", last_name="Lee", email="pat@new.test", phone="570-555-0101", address_line1="9 Elm St", city="Sunbury",
                   state="PA", postal_code="17801", jobber_id="Z2lk", jobber_synced_at=synced)
    sam = m.Client(first_name="Sam", last_name="Ray", email="sam@x.test", address_line1="1 Oak", city="Milton", state="PA", postal_code="17847",
                   jobber_id="Z2sam", jobber_synced_at=synced)
    db.session.add_all([pat, sam]); db.session.commit()
    pat_id, sam_id = pat.id, sam.id
    # sam: edited after the pull? make his updated_at equal to the sync, so he is not listed
    db.session.execute(db.text("UPDATE client SET updated_at = jobber_synced_at WHERE id = :i"), {"i": sam_id}); db.session.commit()
    os.makedirs(m.JOBBER_DIR, exist_ok=True)
    path = os.path.join(m.JOBBER_DIR, "pull-test.json")
    with open(path, "w") as handle:
        json.dump({"clients": [
            {"id": "Z2lk", "firstName": "Pat", "lastName": "Leigh", "emails": [{"address": "pat@old.test", "primary": True}],
             "phones": [{"number": "570-555-0101", "primary": True}],
             "billingAddress": {"street1": "4 Main St", "city": "Sunbury", "province": "PA", "postalCode": "17801"}, "jobberWebUri": "https://jobber/pat"},
            {"id": "Z2sam", "firstName": "Sam", "lastName": "Roy", "billingAddress": {"street1": "1 Oak"}}]}, handle)
    m.put_jobber_setting("pull", {"status": "done", "file": path, "finished_at": "2026-12-10T12:00:00", "by": "owner", "counts": {}, "log": []})
    changes = m.jobber_changes(m.jobber_pulled())
    check([c["client"].id for c in changes] == [pat_id], "only a client changed here since the pull is listed")
    pat_change = changes[0]
    check(pat_change["send"] == {"lastName": "Lee", "billingAddress": {"street1": "9 Elm St", "street2": "", "city": "Sunbury", "province": "PA",
                                                                       "postalCode": "17801"}}, "the name and the whole address are what would be sent")
    check(pat_change["by_hand"] == [("Email", "pat@new.test", "pat@old.test")], "the email is left to change in Jobber by hand")

calls.clear()
page = owner.get("/settings/jobber").get_data(as_text=True)
check('id="changes"' in page and "Send to Jobber" in page and "Leigh" in page, "Changes for Jobber lists Pat with Jobber's words")
check(not any("clientEdit(" in q for q, _v in calls), "opening the page writes nothing to Jobber")

r = owner.post("/settings/jobber/send/%d" % pat_id, data=dict(CSRF))
check(r.status_code == 302 and not any("clientEdit(" in q for q, _v in calls), "without the tick nothing is sent")
owner.post("/settings/jobber/send/%d" % pat_id, data=dict(CSRF, confirm="1"))
edits = [v for q, v in calls if "clientEdit(" in q]
check(len(edits) == 1 and edits[0]["input"]["lastName"] == "Lee" and edits[0]["input"]["billingAddress"]["street1"] == "9 Elm St",
      "pressed and ticked: one clientEdit with the changes")
with app.app_context():
    w = m.JobberWrite.query.one()
    check(w.status == "sent" and w.client_id == pat_id and w.by_user_id is not None, "the write is kept with who sent it")
    check(m.jobber_changes(m.jobber_pulled()) == [], "a sent client leaves the list")
page = owner.get("/settings/jobber").get_data(as_text=True)
check("Sent to Jobber (1)" in page, "the page shows what was sent")

# Keep it here only
with app.app_context():
    sam = db.session.get(m.Client, sam_id); sam.last_name = "Ray-Smith"; db.session.commit()
    check([c["client"].id for c in m.jobber_changes(m.jobber_pulled())] == [sam_id], "Sam's edit here is listed")
calls.clear()
owner.post("/settings/jobber/keep/%d" % sam_id, data=dict(CSRF))
with app.app_context():
    check(m.jobber_changes(m.jobber_pulled()) == [], "Keep it here only takes it off the list")
check(calls == [], "and never calls Jobber")

# A refusal is kept and said
with app.app_context():
    sam = db.session.get(m.Client, sam_id); sam.first_name = "Samuel"; db.session.commit()
ANSWER["user_errors"] = ["Missing scope write_clients"]
owner.post("/settings/jobber/send/%d" % sam_id, data=dict(CSRF, confirm="1"))
with app.app_context():
    w = m.JobberWrite.query.filter_by(client_id=sam_id).one()
    check(w.status == "failed" and "write_clients" in w.error, "a refusal is kept with Jobber's words")
    check([c["client"].id for c in m.jobber_changes(m.jobber_pulled())] == [sam_id], "a refused change stays on the list")
ANSWER["user_errors"] = []

# ---- the timer: read only, off by default
started = []
calls.clear()
m.threading.Thread = lambda target, args=(), daemon=None: type("T", (), {"start": lambda self: started.append(args)})()
with app.app_context():
    check(m.jobber_auto_hours() == 0 and not m.jobber_auto_start(), "off by default: nothing starts")
owner.post("/settings/jobber/auto", data=dict(CSRF, auto_hours="2"))
with app.app_context():
    check(m.jobber_auto_hours() == 2, "every 2 hours saved")
    check(m.jobber_auto_start() and started and started[-1][1] is True, "due: an Update from Jobber starts (read and bring over)")
    check("Automatic" in started[-1][0], "it says it was automatic")
    m.put_jobber_setting("pull", {"status": "done", "file": path, "finished_at": "2026-12-10T12:00:00", "by": "owner", "counts": {}, "log": []})
    check(not m.jobber_auto_start(), "not again until 2 hours have passed")
    check(m.jobber_auto_start(datetime.utcnow() + timedelta(hours=2, minutes=1)), "two hours later it runs again")
check(owner.post("/settings/jobber/auto", data=dict(CSRF, auto_hours="3")).status_code == 400, "only the offered choices")
check(not any("clientEdit(" in q for q, _v in calls), "the timer never writes to Jobber")

done()
