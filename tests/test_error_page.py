"""1.98.2 (the user, Dec 15, 2026: "Something went wrong ... It has been recorded for the office", "i get it every 30 seconds any page"):
the error page always tells an admin what broke, even when the error file can't be written; a full disk is said plainly to everyone."""
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import CSRF, check, done, make_site, sign_in  # noqa: E402

m = make_site()
app = m.app


@app.route("/test-only/boom", methods=["POST"])
def test_boom():
    raise RuntimeError("the boom words")


@app.route("/test-only/full", methods=["POST"])
def test_full():
    raise sqlite3.OperationalError("database or disk is full")


app.config["TESTING"] = False
app.config["PROPAGATE_EXCEPTIONS"] = False
admin = sign_in(m)
crew = sign_in(m, "crew", admin=False)

r = admin.post("/test-only/boom", data=CSRF)
page = r.get_data(as_text=True)
check(r.status_code == 500 and "the boom words" in page and "Server errors" in page, "an admin reads what broke, and where it is listed")
check(any("the boom words" in e["error"] for e in m.server_errors()), "it is written to Server errors")
page = crew.post("/test-only/boom", data=CSRF).get_data(as_text=True)
check("the boom words" not in page and "recorded for the office" in page, "anyone else is told it was recorded, without the words")

real = m.server_errors_path
blocked = os.path.join(os.path.dirname(real()), "server-errors-blocked")
os.makedirs(blocked, exist_ok=True)                       # a folder where the file should be: writing it fails, like a full disk
m.server_errors_path = lambda: blocked
app.view_functions  # noqa: B018
r = admin.post("/test-only/boom", data=CSRF)
page = r.get_data(as_text=True)
check(r.status_code == 500 and "the boom words" in page and "could not be written" in page,
      "the file can't be written: an admin still reads what broke, and that it wasn't written down")
page = crew.post("/test-only/boom", data=CSRF).get_data(as_text=True)
check("could not be written down" in page and "recorded for the office" not in page, "anyone else isn't told it was recorded when it wasn't")

page = crew.post("/test-only/full", data=CSRF).get_data(as_text=True)
check("disk is full" in page and "database or disk is full" not in page, "a full disk is said plainly to everyone")
page = admin.post("/test-only/full", data=CSRF).get_data(as_text=True)
check("disk is full" in page and "database or disk is full" in page, "and an admin also reads the database's own words")
r = admin.post("/test-only/full", data=CSRF, headers={"Accept": "application/json"})
check(r.status_code == 500 and r.is_json and "disk is full" in r.get_json()["error"], "a JSON request is told the disk is full")
check(m.is_disk_full(OSError(28, "No space left on device")) and not m.is_disk_full(RuntimeError("x")), "a full disk is told from its errno too")
m.server_errors_path = real
done()
