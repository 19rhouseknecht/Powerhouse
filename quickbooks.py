"""QuickBooks Online: READ ONLY (1.73.0). Connect once (Intuit's OAuth), then read customers, invoices and payments so the office can
see where Power House and QuickBooks disagree. Nothing here writes to QuickBooks (the user, Dec 10, 2026: "dont ever do anything
automatically ... always require approval for now"): only GET requests to the API, POSTs only to Intuit's token address.

Pure helpers: no database, no Flask. Every call out goes through TRANSPORT (tests replace it).
"""
import base64
import time
from urllib.parse import quote, urlencode

import httpx

AUTHORIZE = "https://appcenter.intuit.com/connect/oauth2"
TOKEN = "https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer"
API = {"production": "https://quickbooks.api.intuit.com", "sandbox": "https://sandbox-quickbooks.api.intuit.com"}
SCOPE = "com.intuit.quickbooks.accounting"
MINOR = "75"
PAGE = 1000            # QuickBooks' largest page
MAX_PAGES = 10         # per kind per read: 10,000 rows
KINDS = ("Customer", "Invoice", "Payment")
TRANSPORT = None       # tests: a function(method, url, **kwargs) -> object with .status_code, .json(), .text


class QuickBooksError(Exception):
    """A refusal from Intuit, in words the office can act on."""


def _call(method, url, **kwargs):
    if TRANSPORT is not None:
        return TRANSPORT(method, url, **kwargs)
    with httpx.Client(timeout=30) as client:
        return client.request(method, url, **kwargs)


def _said(response):
    try:
        data = response.json()
    except ValueError:
        return (response.text or "")[:300]
    if not isinstance(data, dict):
        return str(data)[:300]
    fault = data.get("Fault") or data.get("fault") or {}
    errors = fault.get("Error") or fault.get("error") or []
    if errors:
        return "; ".join(str(e.get("Detail") or e.get("detail") or e.get("Message") or e.get("message") or "") for e in errors)[:300]
    return str(data.get("error_description") or data.get("error") or data)[:300]


def _basic(client_id, client_secret):
    return "Basic " + base64.b64encode(("%s:%s" % (client_id, client_secret)).encode()).decode()


def authorize_url(client_id, redirect_uri, state):
    return AUTHORIZE + "?" + urlencode({"client_id": client_id, "redirect_uri": redirect_uri, "response_type": "code",
                                        "scope": SCOPE, "state": state})


def _tokens(data):
    now = time.time()
    return {"access_token": data.get("access_token", ""), "refresh_token": data.get("refresh_token", ""),
            "expires_at": now + float(data.get("expires_in") or 0) - 60,
            "refresh_expires_at": now + float(data.get("x_refresh_token_expires_in") or 0)}


def exchange(client_id, client_secret, code, redirect_uri):
    """The sign-in's code -> tokens."""
    r = _call("POST", TOKEN, data={"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri},
              headers={"Authorization": _basic(client_id, client_secret), "Accept": "application/json"})
    if r.status_code != 200:
        raise QuickBooksError("QuickBooks did not connect: " + _said(r))
    tokens = _tokens(r.json())
    if not tokens["refresh_token"]:
        raise QuickBooksError("QuickBooks did not give a lasting sign-in. Connect again.")
    return tokens


def access(client_id, client_secret, tokens):
    """A working access token, renewed when it is about to run out. Returns (access_token, tokens). Intuit gives a new refresh
    token with each renewal: save the returned tokens every time."""
    if tokens.get("access_token") and float(tokens.get("expires_at") or 0) > time.time():
        return tokens["access_token"], tokens
    r = _call("POST", TOKEN, data={"grant_type": "refresh_token", "refresh_token": tokens.get("refresh_token", "")},
              headers={"Authorization": _basic(client_id, client_secret), "Accept": "application/json"})
    if r.status_code != 200:
        raise QuickBooksError("QuickBooks' sign-in stopped working (" + _said(r) + "). Connect QuickBooks again in Settings.")
    fresh = _tokens(r.json())
    fresh["refresh_token"] = fresh["refresh_token"] or tokens.get("refresh_token", "")
    return fresh["access_token"], fresh


def _get(access_token, realm, mode, path, params):
    url = "%s/v3/company/%s/%s?%s" % (API.get(mode, API["production"]), quote(str(realm)), path, urlencode(dict(params, minorversion=MINOR)))
    r = _call("GET", url, headers={"Authorization": "Bearer " + access_token, "Accept": "application/json"})
    if r.status_code == 401:
        raise QuickBooksError("QuickBooks refused the sign-in. Connect QuickBooks again in Settings.")
    if r.status_code != 200:
        raise QuickBooksError("QuickBooks answered %d: %s" % (r.status_code, _said(r)))
    return r.json()


def company_name(access_token, realm, mode="production"):
    data = _get(access_token, realm, mode, "companyinfo/%s" % quote(str(realm)), {})
    return ((data.get("CompanyInfo") or {}).get("CompanyName") or "").strip()


def read(access_token, realm, mode="production", kinds=KINDS):
    """Every customer, invoice and payment (up to MAX_PAGES pages each), as QuickBooks gives them. Only SELECT queries."""
    out = {}
    for kind in kinds:
        rows, start = [], 1
        for _page in range(MAX_PAGES):
            data = _get(access_token, realm, mode, "query", {"query": "SELECT * FROM %s STARTPOSITION %d MAXRESULTS %d" % (kind, start, PAGE)})
            got = (data.get("QueryResponse") or {}).get(kind) or []
            rows.extend(got)
            if len(got) < PAGE:
                break
            start += PAGE
        out[kind] = rows
    return out


# ---------------------------------------------------------------- comparing
def _money(value):
    try:
        return round(float(value), 2)
    except (TypeError, ValueError):
        return 0.0


def _name(text):
    return " ".join("".join(ch.lower() if ch.isalnum() else " " for ch in (text or "")).split())


def customers(data):
    """{QuickBooks customer id: {"name", "email"}}"""
    found = {}
    for row in data.get("Customer") or []:
        found[str(row.get("Id"))] = {"name": row.get("DisplayName") or row.get("FullyQualifiedName") or "",
                                     "email": ((row.get("PrimaryEmailAddr") or {}).get("Address") or "").strip().lower()}
    return found


def invoices(data):
    """QuickBooks invoices as plain dicts: id, number, customer (name, email), total, balance, date, due."""
    people = customers(data)
    rows = []
    for row in data.get("Invoice") or []:
        ref = row.get("CustomerRef") or {}
        who = people.get(str(ref.get("value")), {"name": ref.get("name") or "", "email": ""})
        rows.append({"id": str(row.get("Id")), "number": str(row.get("DocNumber") or ""), "customer": who["name"] or ref.get("name") or "",
                     "email": who["email"] or ((row.get("BillEmail") or {}).get("Address") or "").strip().lower(),
                     "total": _money(row.get("TotalAmt")), "balance": _money(row.get("Balance")), "date": row.get("TxnDate") or "",
                     "due": row.get("DueDate") or ""})
    return rows


def match(ours, theirs):
    """Pair each of our invoices ({id, number, name, email, amount, paid}) with a QuickBooks invoice: the same number first, else the
    same customer (email, else name) and the same total. Each QuickBooks invoice is used once. Returns (pairs, ours_alone, theirs_alone)."""
    left = list(theirs)
    pairs, alone = [], []

    def take(test):
        for i, row in enumerate(left):
            if test(row):
                return left.pop(i)
        return None

    for inv in ours:
        found = take(lambda r: inv["number"] and r["number"] == inv["number"])
        if found is None:
            found = take(lambda r: abs(r["total"] - inv["amount"]) < 0.01 and (
                (inv["email"] and r["email"] == inv["email"]) or (_name(r["customer"]) and _name(r["customer"]) == _name(inv["name"]))))
        if found is None:
            alone.append(inv)
        else:
            pairs.append((inv, found))
    return pairs, alone, left
